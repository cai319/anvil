#!/usr/bin/env python3
"""#468: execution baseline capture for scheduler / context / API / audit.

Measures deterministic baselines on a deterministic seed database:

* scheduler tick duration (p50/p95) and SQL query count per tick;
* context assembly duration, SQL query count and rendered packet size;
* key read API latency through the real ASGI app (including the read-only
  invariant audit endpoint);
* the invariant audit service duration and query count.

The report is written to ``scripts/benchmarks/results/execution-baseline.json``
by default. Use ``--compare-baseline`` to compare a fresh run against a saved
snapshot (ratio above ``1 + tolerance`` is a regression).

Usage::

    cd dev
    python -m scripts.benchmarks.execution_baseline \
        --output scripts/benchmarks/results/execution-baseline.json
    python -m scripts.benchmarks.execution_baseline \
        --compare-baseline scripts/benchmarks/results/execution-baseline.json
"""
from __future__ import annotations

import argparse
import json
import math
import platform
import shutil
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from anvil import config
from anvil.db import open_conn
from anvil.scheduler import Scheduler

from . import seed as seed_mod

DEV_ROOT = Path(__file__).resolve().parents[2]
BASELINE_PATH = (
    DEV_ROOT / "scripts" / "benchmarks" / "results"
    / "execution-baseline.json"
)

DEFAULT_RUNS = 20
DEFAULT_STEPS = 80
DEFAULT_SAMPLES = 3
DEFAULT_WARMUP = 1

READ_ENDPOINTS = (
    ("GET /api/v1/tasks", "/api/v1/tasks"),
    ("GET /api/v1/tasks/{id}", "/api/v1/tasks/{task_id}"),
    ("GET /api/v1/runs", "/api/v1/runs"),
    ("GET /api/v1/workflows/{wid}/slices",
     "/api/v1/workflows/{workflow_id}/slices"),
    ("GET /api/v1/system/invariants", "/api/v1/system/invariants"),
)

COMPARE_METRICS: tuple[tuple[str, str, str], ...] = (
    ("scheduler_tick", "tick", "p95_ms"),
    ("scheduler_tick", "queries", "mean"),
    ("context_assembly", "duration", "p95_ms"),
    ("context_assembly", "queries", "mean"),
    ("read_apis", "overall", "p95_ms"),
    ("invariant_audit", "duration", "p95_ms"),
    ("invariant_audit", "queries", "mean"),
)


class _BenchOrchestrator:
    """No-op orchestrator: records pump calls without spawning processes."""

    def __init__(self) -> None:
        self.pumps: list[tuple[str, str, dict]] = []

    def pump(self, db_path: str, run_id: str, event: str,
             payload: dict | None = None) -> None:
        self.pumps.append((run_id, event, payload or {}))

    def resume_review(self, db_path: str, run_id: str, approve: bool) -> bool:
        return False


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(float(value) for value in values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * (p / 100.0)
    lower = int(math.floor(rank))
    upper = int(math.ceil(rank))
    if lower == upper:
        return ordered[lower]
    weight = rank - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def summarize_ms(samples: list[float]) -> dict:
    values = [float(value) for value in samples]
    if not values:
        return {
            "count": 0, "min_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0,
            "max_ms": 0.0, "mean_ms": 0.0,
        }
    return {
        "count": len(values),
        "min_ms": min(values),
        "p50_ms": percentile(values, 50),
        "p95_ms": percentile(values, 95),
        "max_ms": max(values),
        "mean_ms": sum(values) / len(values),
    }


def summarize_counts(samples: list[int | float]) -> dict:
    values = [float(value) for value in samples]
    if not values:
        return {
            "count": 0, "min": 0.0, "p50": 0.0, "p95": 0.0,
            "max": 0.0, "mean": 0.0,
        }
    return {
        "count": len(values),
        "min": min(values),
        "p50": percentile(values, 50),
        "p95": percentile(values, 95),
        "max": max(values),
        "mean": sum(values) / len(values),
    }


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


class _QueryTrace:
    """Counts SQL statements executed on one SQLite connection."""

    def __init__(self, conn) -> None:
        self.conn = conn
        self.count = 0
        conn.set_trace_callback(self._on_sql)

    def _on_sql(self, _sql: str) -> None:
        self.count += 1

    def reset(self) -> None:
        self.count = 0


def benchmark_scheduler_tick(seed_db: str | Path, *, samples: int,
                             warmup: int,
                             workdir: str | Path | None = None) -> dict:
    if samples <= 0:
        raise ValueError("samples must be positive")
    import anvil.scheduler as scheduler_mod

    original_open_conn = scheduler_mod.open_conn
    timings: list[float] = []
    queries: list[int] = []
    phase_timings: dict[str, list[float]] = {}

    with _workdir(workdir, "anvil-exec-tick-") as tmp:
        for index in range(warmup + samples):
            copy_path = _fresh_copy(seed_db, tmp, f"tick-{index}.db")
            counters: dict[str, int] = {"n": 0}

            def traced_open(path, _counters=counters, **kwargs):
                conn = original_open_conn(path, **kwargs)
                conn.set_trace_callback(
                    lambda _sql, _c=_counters: _c.__setitem__(
                        "n", _c["n"] + 1))
                return conn

            sched = Scheduler(str(copy_path), _BenchOrchestrator())
            elapsed_ms = 0.0
            try:
                with patch.object(config, "BACKUP_ENABLED", False), patch.object(
                        scheduler_mod, "open_conn", traced_open):
                    started = time.perf_counter()
                    sched.tick_once()
                    elapsed_ms = (time.perf_counter() - started) * 1000.0
            finally:
                _remove_copy(copy_path)
            if index < warmup:
                continue
            timings.append(elapsed_ms)
            queries.append(counters["n"])
            for name, value in sched.last_phase_timings_ms.items():
                phase_timings.setdefault(name, []).append(value)
    return {
        "tick": summarize_ms(timings),
        "queries": summarize_counts(queries),
        "phases": {
            name: summarize_ms(values)
            for name, values in sorted(phase_timings.items())
        },
    }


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


def benchmark_context_assembly(seed_db: str | Path, *, samples: int,
                               warmup: int,
                               workdir: str | Path | None = None) -> dict:
    if samples <= 0:
        raise ValueError("samples must be positive")
    from anvil.services import context_assembler

    timings: list[float] = []
    queries: list[int] = []
    chars: list[int] = []
    with _workdir(workdir, "anvil-exec-context-") as tmp:
        copy_path = _fresh_copy(seed_db, tmp, "context.db")
        isolated = tmp / "data"
        (isolated / "agents").mkdir(parents=True, exist_ok=True)
        (isolated / "repos").mkdir(parents=True, exist_ok=True)
        try:
            with patch.multiple(
                    config,
                    DATA_DIR=isolated,
                    AGENTS_DIR=isolated / "agents",
                    REPOS_DIR=isolated / "repos",
                    TASK_WORKSPACES_DIR=isolated / "task-workspaces",
                    KNOWLEDGE_REPOS_DIR=isolated / "knowledge-repos",
                    CHANNELS_DIR=isolated / "channels"):
                conn = open_conn(str(copy_path))
                try:
                    task_id, role = _pick_context_target(conn)
                    trace = _QueryTrace(conn)
                    for index in range(warmup + samples):
                        trace.reset()
                        started = time.perf_counter()
                        packet = context_assembler.build_wake_packet(
                            conn, run_id=None, role=role, task_id=task_id,
                            stage="planning")
                        elapsed_ms = (
                            time.perf_counter() - started) * 1000.0
                        if index < warmup:
                            continue
                        timings.append(elapsed_ms)
                        queries.append(trace.count)
                        chars.append(len(packet.render()))
                finally:
                    conn.close()
        finally:
            _remove_copy(copy_path)
    return {
        "duration": summarize_ms(timings),
        "queries": summarize_counts(queries),
        "chars": {
            "min": min(chars) if chars else 0,
            "max": max(chars) if chars else 0,
            "last": chars[-1] if chars else 0,
        },
        "target": {"task_id": task_id, "role": role},
    }


def benchmark_invariant_audit(seed_db: str | Path, *, samples: int,
                              warmup: int,
                              workdir: str | Path | None = None) -> dict:
    if samples <= 0:
        raise ValueError("samples must be positive")
    from anvil.services import invariant_audit

    timings: list[float] = []
    queries: list[int] = []
    last: dict = {}
    with _workdir(workdir, "anvil-exec-audit-") as tmp:
        copy_path = _fresh_copy(seed_db, tmp, "audit.db")
        try:
            conn = open_conn(str(copy_path))
            try:
                trace = _QueryTrace(conn)
                for index in range(warmup + samples):
                    trace.reset()
                    started = time.perf_counter()
                    report = invariant_audit.audit(
                        conn, now="2026-01-01T00:00:00+00:00")
                    elapsed_ms = (
                        time.perf_counter() - started) * 1000.0
                    if index < warmup:
                        continue
                    timings.append(elapsed_ms)
                    queries.append(trace.count)
                    last = report
            finally:
                conn.close()
        finally:
            _remove_copy(copy_path)
    return {
        "duration": summarize_ms(timings),
        "queries": summarize_counts(queries),
        "ok": bool(last.get("ok", False)),
        "total": int(last.get("total", 0)),
    }


def _sample_ids(db_path: Path) -> tuple[str, str]:
    conn = open_conn(str(db_path))
    try:
        task_row = conn.execute(
            "SELECT id FROM tasks ORDER BY id LIMIT 1").fetchone()
        workflow_row = conn.execute(
            "SELECT id FROM workflows ORDER BY id LIMIT 1").fetchone()
    finally:
        conn.close()
    if task_row is None or workflow_row is None:
        raise RuntimeError("seed database has no task/workflow rows")
    return str(task_row[0]), str(workflow_row[0])


def benchmark_read_apis(seed_db: str | Path, *, samples: int, warmup: int,
                        workdir: str | Path | None = None) -> dict:
    if samples <= 0:
        raise ValueError("samples must be positive")
    from fastapi.testclient import TestClient

    per_endpoint: dict[str, list[float]] = {
        label: [] for label, _ in READ_ENDPOINTS}
    with _workdir(workdir, "anvil-exec-apis-") as tmp:
        copy_path = _fresh_copy(seed_db, tmp, "api.db")
        task_id, workflow_id = _sample_ids(copy_path)
        isolated = tmp / "isolated-data"
        (isolated / "agents").mkdir(parents=True, exist_ok=True)
        try:
            with patch.multiple(
                    config,
                    DATA_DIR=isolated,
                    SQLITE_PATH=isolated / "anvil.db",
                    GRAPH_DB_PATH=isolated / "anvil-graph.db",
                    AGENTS_DIR=isolated / "agents",
                    REPOS_DIR=isolated / "repos",
                    LOG_DIR=isolated / "log",
                    TASK_WORKSPACES_DIR=isolated / "task-workspaces",
                    KNOWLEDGE_REPOS_DIR=isolated / "knowledge-repos",
                    CHANNELS_DIR=isolated / "channels"):
                from anvil.main import create_app

                app = create_app({
                    "db_url": f"sqlite+aiosqlite:///{copy_path}",
                    "test_auth": True,
                })
                with TestClient(app) as client:
                    def _hit(label: str, path: str) -> None:
                        started = time.perf_counter()
                        response = client.get(path)
                        elapsed_ms = (
                            time.perf_counter() - started) * 1000.0
                        if response.status_code != 200:
                            raise RuntimeError(
                                f"GET {path} returned {response.status_code}: "
                                f"{response.text[:200]}")
                        per_endpoint[label].append(elapsed_ms)

                    for _ in range(warmup):
                        for label, template in READ_ENDPOINTS:
                            _hit(label, template.format(
                                task_id=task_id, workflow_id=workflow_id))
                    for _ in range(samples):
                        for label, template in READ_ENDPOINTS:
                            _hit(label, template.format(
                                task_id=task_id, workflow_id=workflow_id))
        finally:
            _remove_copy(copy_path)
    overall = [
        value for values in per_endpoint.values() for value in values]
    return {
        "apis": {
            label: summarize_ms(values)
            for label, values in per_endpoint.items()
        },
        "overall": summarize_ms(overall),
    }


def _metric(report: dict, path: tuple[str, str, str]) -> float | None:
    current = report
    for key in path:
        if not isinstance(current, dict) or key not in current:
            return None
        current = current[key]
    try:
        return float(current)
    except (TypeError, ValueError):
        return None


def compare_baseline(current: dict, baseline: dict, *,
                     tolerance: float = 0.5) -> dict:
    """Compare current metrics with a saved baseline.

    A metric regresses when it exceeds ``baseline * (1 + tolerance)``. A
    non-positive baseline regresses when the current value is positive.
    """
    if tolerance < 0:
        raise ValueError("tolerance must be non-negative")
    allowed = 1.0 + float(tolerance)
    deltas: dict[str, float | None] = {}
    regressions: list[str] = []
    current_values: dict[str, float] = {}
    baseline_values: dict[str, float] = {}
    for path in COMPARE_METRICS:
        name = ".".join(path)
        current_value = _metric(current, path)
        baseline_value = _metric(baseline, path)
        if current_value is None or baseline_value is None:
            continue
        current_values[name] = current_value
        baseline_values[name] = baseline_value
        if baseline_value <= 0:
            deltas[name] = None
            if current_value > 0:
                regressions.append(name)
            continue
        ratio = current_value / baseline_value
        deltas[name] = ratio
        if ratio > allowed:
            regressions.append(name)
    return {
        "ok": not regressions,
        "tolerance": tolerance,
        "deltas": deltas,
        "regressions": regressions,
        "current": current_values,
        "baseline": baseline_values,
    }


def run_baseline(*, seed_runs: int = DEFAULT_RUNS,
                 seed_steps: int = DEFAULT_STEPS,
                 samples: int = DEFAULT_SAMPLES,
                 warmup: int = DEFAULT_WARMUP,
                 workdir: str | Path | None = None) -> dict:
    with _workdir(workdir, "anvil-exec-baseline-") as root:
        seed_db = root / "seed.db"
        manifest = seed_mod.build_seed_db(
            seed_db, runs=seed_runs, steps=seed_steps, force=True)
        report = {
            "meta": {
                "ticket": 468,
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
            "scheduler_tick": benchmark_scheduler_tick(
                seed_db, samples=samples, warmup=warmup,
                workdir=root / "tick"),
            "context_assembly": benchmark_context_assembly(
                seed_db, samples=samples, warmup=warmup,
                workdir=root / "context"),
            "read_apis": benchmark_read_apis(
                seed_db, samples=samples, warmup=warmup,
                workdir=root / "apis"),
            "invariant_audit": benchmark_invariant_audit(
                seed_db, samples=samples, warmup=warmup,
                workdir=root / "audit"),
        }
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Capture the #468 execution baseline snapshot.")
    parser.add_argument(
        "--output", default=str(BASELINE_PATH),
        help="output JSON path; use '-' for stdout "
             f"(default {BASELINE_PATH})")
    parser.add_argument("--workdir", type=Path,
                        help="keep intermediate seed/copy files under this dir")
    parser.add_argument("--runs", type=int, default=DEFAULT_RUNS)
    parser.add_argument("--steps", type=int, default=DEFAULT_STEPS)
    parser.add_argument("--samples", type=int, default=DEFAULT_SAMPLES)
    parser.add_argument("--warmup", type=int, default=DEFAULT_WARMUP)
    parser.add_argument(
        "--compare-baseline", type=Path,
        help="compare the fresh report with an existing baseline JSON")
    parser.add_argument("--tolerance", type=float, default=0.5)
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
        print(f"wrote execution baseline: {target}")
        print(
            "scheduler_tick p95_ms="
            f"{report['scheduler_tick']['tick']['p95_ms']:.2f} "
            "queries_mean="
            f"{report['scheduler_tick']['queries']['mean']:.1f}")
        print(
            "context_assembly p95_ms="
            f"{report['context_assembly']['duration']['p95_ms']:.2f} "
            "queries_mean="
            f"{report['context_assembly']['queries']['mean']:.1f}")
        print(
            "read_apis p95_ms="
            f"{report['read_apis']['overall']['p95_ms']:.2f}")

    if args.compare_baseline is not None:
        baseline = json.loads(
            args.compare_baseline.read_text(encoding="utf-8"))
        compared = compare_baseline(
            report, baseline, tolerance=args.tolerance)
        print(json.dumps(compared, ensure_ascii=False, indent=2, sort_keys=True))
        if not compared["ok"]:
            print(
                "baseline regression: " + ", ".join(compared["regressions"]),
                file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
