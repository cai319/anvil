#!/usr/bin/env python3
"""#491: observability/SLO baseline capture, comparison and alerts.

Runs a deterministic seed database through one scheduler tick and one Context
Packet delivery per sample, then records the ``slo_metrics`` baseline numbers
(scheduler tick p95/failures, recovery success rate/MTTR, lease, human wait,
Context Packet p95/size/tokens, queue depth/wait, frontend chain) and the
runtime threshold alerts.

Usage::

    cd dev
    python -m scripts.benchmarks.slo_baseline \
        --output scripts/benchmarks/results/slo-baseline.json
    python -m scripts.benchmarks.slo_baseline \
        --compare-baseline scripts/benchmarks/results/slo-baseline.json
"""
from __future__ import annotations

import argparse
import json
import platform
import shutil
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from anvil import config, slo_metrics
from anvil.db import open_conn
from anvil.scheduler import Scheduler
from anvil.services import context_delivery

from . import seed as seed_mod

DEV_ROOT = Path(__file__).resolve().parents[2]
BASELINE_PATH = (
    DEV_ROOT / "scripts" / "benchmarks" / "results" / "slo-baseline.json"
)

DEFAULT_RUNS = 20
DEFAULT_STEPS = 80
DEFAULT_SAMPLES = 3
DEFAULT_WARMUP = 1


class _BenchOrchestrator:
    """No-op orchestrator: records pump calls without spawning processes."""

    def __init__(self) -> None:
        self.pumps: list[tuple[str, str, dict]] = []

    def pump(self, db_path: str, run_id: str, event: str,
             payload: dict | None = None) -> None:
        self.pumps.append((run_id, event, payload or {}))

    def resume_review(self, db_path: str, run_id: str, approve: bool) -> bool:
        return False


@contextmanager
def _workdir(workdir: str | Path | None, prefix: str):
    if workdir is not None:
        path = Path(workdir)
        path.mkdir(parents=True, exist_ok=True)
        yield path
        return
    with tempfile.TemporaryDirectory(prefix=prefix) as tmp:
        yield Path(tmp)


def _fresh_copy(source: str | Path, workdir: Path, name: str) -> Path:
    workdir.mkdir(parents=True, exist_ok=True)
    source = Path(source)
    target = workdir / name
    for suffix in ("", "-wal", "-shm"):
        src = Path(f"{source}{suffix}")
        if src.exists():
            shutil.copy2(src, f"{target}{suffix}")
    return target


def _remove_copy(path: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        try:
            Path(f"{path}{suffix}").unlink()
        except FileNotFoundError:
            pass


def _pick_context_target(conn) -> tuple[str, str]:
    row = conn.execute(
        "SELECT id, assignee FROM tasks WHERE status='in_progress' "
        "AND assignee IS NOT NULL ORDER BY id LIMIT 1").fetchone()
    if row is None:
        row = conn.execute(
            "SELECT id, assignee FROM tasks ORDER BY id LIMIT 1").fetchone()
    if row is None:
        raise RuntimeError("seed database has no task rows")
    task_id = str(row["id"])
    role = row["assignee"]
    if not role:
        role_row = conn.execute(
            "SELECT slug FROM roles ORDER BY slug LIMIT 1").fetchone()
        role = str(role_row["slug"]) if role_row is not None else ""
    if not role:
        raise RuntimeError("seed database has no role rows")
    return task_id, str(role)


def _exercise_context_delivery(seed_db: Path, workdir: Path, index: int) -> None:
    copy_path = _fresh_copy(seed_db, workdir, f"context-{index}.db")
    isolated = workdir / f"context-data-{index}"
    for name in ("agents", "repos", "task-workspaces", "knowledge-repos",
                 "channels", "log"):
        (isolated / name).mkdir(parents=True, exist_ok=True)
    try:
        with patch.multiple(
                config,
                DATA_DIR=isolated,
                AGENTS_DIR=isolated / "agents",
                REPOS_DIR=isolated / "repos",
                TASK_WORKSPACES_DIR=isolated / "task-workspaces",
                KNOWLEDGE_REPOS_DIR=isolated / "knowledge-repos",
                CHANNELS_DIR=isolated / "channels",
                LOG_DIR=isolated / "log"):
            conn = open_conn(str(copy_path))
            try:
                task_id, role = _pick_context_target(conn)
                context_delivery.ContextDelivery().build(
                    conn,
                    context_delivery.ContextDeliveryRequest(
                        role=role, task_id=task_id, cic_pending=True))
            finally:
                conn.close()
    finally:
        _remove_copy(copy_path)


def run_baseline(*, seed_runs: int = DEFAULT_RUNS,
                 seed_steps: int = DEFAULT_STEPS,
                 samples: int = DEFAULT_SAMPLES,
                 warmup: int = DEFAULT_WARMUP,
                 workdir: str | Path | None = None) -> dict:
    if samples <= 0:
        raise ValueError("samples must be positive")
    slo_metrics.reset()
    with _workdir(workdir, "anvil-slo-baseline-") as root:
        seed_db = root / "seed.db"
        manifest = seed_mod.build_seed_db(
            seed_db, runs=seed_runs, steps=seed_steps, force=True)
        tick_dir = root / "tick"
        ctx_dir = root / "context"
        for index in range(warmup + samples):
            copy_path = _fresh_copy(seed_db, tick_dir, f"tick-{index}.db")
            try:
                sched = Scheduler(str(copy_path), _BenchOrchestrator())
                with patch.object(config, "BACKUP_ENABLED", False):
                    sched.tick_once()
            finally:
                _remove_copy(copy_path)
            _exercise_context_delivery(seed_db, ctx_dir, index)
        conn = open_conn(str(seed_db))
        try:
            snapshot = slo_metrics.snapshot(conn=conn)
        finally:
            conn.close()
    return {
        "meta": {
            "ticket": 491,
            "schema_version": 1,
            "generated_at": time.strftime(
                "%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "python": platform.python_version(),
            "platform": platform.platform(),
            "samples": samples,
            "warmup": warmup,
            "seed": {
                "runs": manifest["runs"],
                "steps": manifest["steps"],
                "digest": manifest["digest"],
            },
        },
        "metrics": slo_metrics.extract_baseline_metrics(snapshot),
        "thresholds": snapshot["thresholds"],
        "alerts": snapshot["alerts"],
    }


def compare_baseline(current: dict, baseline: dict, *,
                     tolerance: float = 0.5) -> dict:
    """Compare flattened SLO metrics with a saved baseline report."""
    current_metrics = (current.get("metrics")
                       if isinstance(current, dict)
                       and isinstance(current.get("metrics"), dict) else current)
    baseline_metrics = (baseline.get("metrics")
                        if isinstance(baseline, dict)
                        and isinstance(baseline.get("metrics"), dict) else baseline)
    return slo_metrics.compare_baseline(
        current_metrics, baseline_metrics, tolerance=tolerance)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Capture the #491 observability/SLO baseline snapshot.")
    parser.add_argument("--output", default=str(BASELINE_PATH))
    parser.add_argument("--workdir", type=Path)
    parser.add_argument("--runs", type=int, default=DEFAULT_RUNS)
    parser.add_argument("--steps", type=int, default=DEFAULT_STEPS)
    parser.add_argument("--samples", type=int, default=DEFAULT_SAMPLES)
    parser.add_argument("--warmup", type=int, default=DEFAULT_WARMUP)
    parser.add_argument("--compare-baseline", type=Path)
    parser.add_argument("--tolerance", type=float, default=0.5)
    parser.add_argument("--fail-on-alerts", action="store_true")
    args = parser.parse_args(argv)

    report = run_baseline(
        seed_runs=args.runs, seed_steps=args.steps, samples=args.samples,
        warmup=args.warmup, workdir=args.workdir)
    encoded = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    if args.output == "-":
        print(encoded)
    else:
        target = Path(args.output)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(encoded + "\n", encoding="utf-8")
        print(f"wrote SLO baseline: {target}")
        metrics = report["metrics"]
        print(
            "scheduler_tick_p95_ms="
            f"{metrics['scheduler_tick_p95_ms']:.2f} "
            "context_packet_p95_ms="
            f"{metrics['context_packet_p95_ms']:.2f} "
            "context_packet_avg_tokens="
            f"{metrics['context_packet_avg_tokens']:.1f}")
    if report["alerts"]:
        print(json.dumps(report["alerts"], ensure_ascii=False, indent=2,
                         sort_keys=True), file=sys.stderr)

    if args.compare_baseline is not None:
        baseline = json.loads(
            args.compare_baseline.read_text(encoding="utf-8"))
        compared = compare_baseline(
            report, baseline, tolerance=args.tolerance)
        print(json.dumps(compared, ensure_ascii=False, indent=2, sort_keys=True))
        if not compared["ok"]:
            print("SLO baseline regression: " + ", ".join(compared["regressions"]),
                  file=sys.stderr)
            return 1
    critical = [
        alert for alert in report["alerts"]
        if alert.get("severity") == "critical"]
    if critical or (args.fail_on_alerts and report["alerts"]):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
