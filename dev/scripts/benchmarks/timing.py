#!/usr/bin/env python3
"""Timing harness for the v1.70 M0 performance baseline.

Measures, as JSON-serialisable summaries:

* ``scheduler_tick`` — wall time of ``Scheduler.tick_once`` on a fresh copy of
  the seed DB, plus per-phase p95 from the scheduler instrumentation;
* ``read_apis`` — ``/tasks``, ``/tasks/{id}``, ``/runs`` and
  ``/workflows/{id}/slices`` through the real ASGI app;
* ``wake_delivery`` — enqueue → scheduler delivery of a wake request (DB +
  dispatch only; excludes model inference and the daemon stdin write).

Each sample for tick/wake runs against a fresh copy of the seed DB so ticks do
not accumulate mutations and every sample sees the same logical state.

Usage:
    cd dev
    python -m scripts.benchmarks.seed --output /tmp/seed.db --force
    python -m scripts.benchmarks.timing --seed-db /tmp/seed.db \
        --samples 20 --output /tmp/bench.json
"""
from __future__ import annotations

import argparse
import json
import math
import platform
import shutil
import sqlite3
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

# Acceptance thresholds from docs/v1.70-optimization-plan.md §2.3.
THRESHOLDS = {
    "scheduler_tick_p95_ms": 50.0,
    "read_api_p95_ms": 100.0,
    "wake_delivery_p95_ms": 1000.0,
}

READ_ENDPOINTS = (
    ("/api/v1/tasks", "/api/v1/tasks"),
    ("/api/v1/tasks/{id}", "/api/v1/tasks/{task_id}"),
    ("/api/v1/runs", "/api/v1/runs"),
    ("/api/v1/workflows/{id}/slices", "/api/v1/workflows/{workflow_id}/slices"),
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
    """Linear-interpolated percentile (``p`` in 0..100)."""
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


def summarize(samples: list[float]) -> dict:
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


def benchmark_scheduler_tick(seed_db: str | Path, *, samples: int = 20,
                             warmup: int = 2,
                             workdir: str | Path | None = None) -> dict:
    """Time ``tick_once`` and every scheduler phase on fresh seed copies."""
    if samples <= 0:
        raise ValueError("samples must be positive")
    timings: list[float] = []
    phase_timings: dict[str, list[float]] = {}
    with _workdir(workdir, "anvil-bench-tick-") as tmp:
        for index in range(warmup + samples):
            copy_path = _fresh_copy(seed_db, tmp, f"tick-{index}.db")
            sched = Scheduler(str(copy_path), _BenchOrchestrator())
            elapsed_ms = 0.0
            try:
                with patch.object(config, "BACKUP_ENABLED", False):
                    started = time.perf_counter()
                    sched.tick_once()
                    elapsed_ms = (time.perf_counter() - started) * 1000.0
            finally:
                _remove_copy(copy_path)
            if index < warmup:
                continue
            timings.append(elapsed_ms)
            for name, value in sched.last_phase_timings_ms.items():
                phase_timings.setdefault(name, []).append(value)
    return {
        "tick": summarize(timings),
        "phases": {
            name: summarize(values)
            for name, values in sorted(phase_timings.items())
        },
    }


def _sample_ids(db_path: Path) -> tuple[str, str]:
    conn = sqlite3.connect(str(db_path))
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


def benchmark_read_apis(seed_db: str | Path, *, samples: int = 20,
                        warmup: int = 2,
                        workdir: str | Path | None = None) -> dict:
    """Time key read endpoints through the real ASGI app + TestClient."""
    if samples <= 0:
        raise ValueError("samples must be positive")
    from fastapi.testclient import TestClient

    with _workdir(workdir, "anvil-bench-apis-") as tmp:
        copy_path = _fresh_copy(seed_db, tmp, "api.db")
        task_id, workflow_id = _sample_ids(copy_path)
        # Importing anvil.main builds a module-level app, and create_app writes
        # role home fixtures. Redirect config data paths to the benchmark
        # workdir so benchmarks never touch the developer's real ./data.
        isolated = tmp / "isolated-data"
        isolated.mkdir(parents=True, exist_ok=True)
        per_endpoint: dict[str, list[float]] = {
            label: [] for label, _ in READ_ENDPOINTS}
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
                        elapsed_ms = (time.perf_counter() - started) * 1000.0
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
    overall = [value for values in per_endpoint.values() for value in values]
    return {
        "apis": {
            label: summarize(values)
            for label, values in per_endpoint.items()
        },
        "overall": summarize(overall),
    }


def _seed_wake_target(conn: sqlite3.Connection) -> dict:
    """Insert a suspended run whose step is waiting, ready for a wake request."""
    stamp = "2026-01-01T00:00:00+00:00"
    conn.execute(
        "INSERT INTO tasks (id, title, status, scope_paths_json, "
        "acceptance_json, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
        ("bench-wake-task", "wake benchmark", "in_progress", "[]", "[]",
         stamp, stamp))
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?)",
        ("bench-wake-wf", "bench-wake-task",
         '{"steps":[{"id":"S1","title":"wake","role":"bench-role-00"}]}',
         "running", stamp, stamp))
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "status, run_id, started_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
        ("bench-wake-wf", "S1", "wake", "bench-role-00", "running",
         "bench-wake-run", stamp, stamp))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, suspend_kind, "
        "started_at, step_id, workflow_id, timeout_seconds) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        ("bench-wake-run", "bench-role-00", "bench-wake-task", "suspended",
         "idle", stamp, "S1", "bench-wake-wf", 3600))
    conn.commit()
    return {
        "task_id": "bench-wake-task",
        "workflow_id": "bench-wake-wf",
        "step_id": "S1",
        "role_slug": "bench-role-00",
    }


def benchmark_wake_delivery(seed_db: str | Path, *, samples: int = 20,
                            warmup: int = 2,
                            workdir: str | Path | None = None) -> dict:
    """Time enqueue + scheduler delivery of a wake request (no model inference)."""
    if samples <= 0:
        raise ValueError("samples must be positive")
    from anvil.services import wake as wake_service

    timings: list[float] = []
    delivered = 0
    with _workdir(workdir, "anvil-bench-wake-") as tmp:
        copy_path = _fresh_copy(seed_db, tmp, "wake.db")
        conn = open_conn(str(copy_path))
        try:
            target = _seed_wake_target(conn)
            orchestrator = _BenchOrchestrator()
            sched = Scheduler(str(copy_path), orchestrator)
            for index in range(warmup + samples):
                req_id = wake_service.enqueue(
                    conn,
                    task_id=target["task_id"],
                    role_slug=target["role_slug"],
                    workflow_id=target["workflow_id"],
                    step_id=target["step_id"],
                    reason=f"bench.wake.{index}",
                    note=f"benchmark wake {index}",
                )
                conn.commit()
                started = time.perf_counter()
                sched._flush_wake_requests(conn)
                elapsed_ms = (time.perf_counter() - started) * 1000.0
                row = conn.execute(
                    "SELECT status FROM wake_requests WHERE id=?",
                    (req_id,)).fetchone()
                if row is None or row["status"] != "done":
                    raise RuntimeError(
                        f"wake request {req_id} was not delivered: "
                        f"{dict(row) if row else None}")
                if index < warmup:
                    continue
                timings.append(elapsed_ms)
                delivered += 1
        finally:
            conn.close()
            _remove_copy(copy_path)
    return {
        "wake_delivery": summarize(timings),
        "delivered": delivered,
    }


def _gate(report: dict) -> dict:
    return {
        "scheduler_tick": (
            report["scheduler_tick"]["tick"]["p95_ms"]
            < THRESHOLDS["scheduler_tick_p95_ms"]),
        "read_apis": (
            report["read_apis"]["overall"]["p95_ms"]
            < THRESHOLDS["read_api_p95_ms"]),
        "wake_delivery": (
            report["wake_delivery"]["wake_delivery"]["p95_ms"]
            < THRESHOLDS["wake_delivery_p95_ms"]),
    }


def run_benchmarks(seed_db: str | Path, *, samples: int = 20,
                   warmup: int = 2,
                   workdir: str | Path | None = None) -> dict:
    """Run all M0 timing measurements and attach thresholds / gate results."""
    seed_path = Path(seed_db)
    counts = seed_mod.table_counts(seed_path)
    root = Path(workdir) if workdir is not None else None
    if root is not None:
        tick_dir, api_dir, wake_dir = root / "tick", root / "apis", root / "wake"
    else:
        tick_dir = api_dir = wake_dir = None
    report = {
        "meta": {
            "generated_at": time.strftime(
                "%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "python": platform.python_version(),
            "platform": platform.platform(),
            "samples": samples,
            "warmup": warmup,
            "phase_warn_ms": getattr(config, "SCHEDULER_PHASE_WARN_MS", None),
            "seed": {
                "db_path": str(seed_path),
                "digest": seed_mod.content_digest(seed_path),
                "counts": counts,
                "runs": counts["runs"],
                "steps": counts["workflow_steps"],
            },
        },
        "scheduler_tick": benchmark_scheduler_tick(
            seed_path, samples=samples, warmup=warmup, workdir=tick_dir),
        "read_apis": benchmark_read_apis(
            seed_path, samples=samples, warmup=warmup, workdir=api_dir),
        "wake_delivery": benchmark_wake_delivery(
            seed_path, samples=samples, warmup=warmup, workdir=wake_dir),
        "thresholds": dict(THRESHOLDS),
    }
    report["gate"] = _gate(report)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the v1.70 M0 timing benchmarks.")
    parser.add_argument("--seed-db", required=True, type=Path,
                        help="seed database produced by scripts.benchmarks.seed")
    parser.add_argument("--samples", type=int, default=20)
    parser.add_argument("--warmup", type=int, default=2)
    parser.add_argument("--output", type=Path,
                        help="write the JSON report here (default: stdout)")
    parser.add_argument("--workdir", type=Path,
                        help="keep per-sample DB copies under this directory")
    args = parser.parse_args(argv)

    report = run_benchmarks(
        args.seed_db, samples=args.samples, warmup=args.warmup,
        workdir=args.workdir)
    encoded = json.dumps(report, indent=2, sort_keys=True)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded + "\n", encoding="utf-8")
        print(f"wrote benchmark report: {args.output}")
    else:
        print(encoded)
    failed = [name for name, ok in report["gate"].items() if not ok]
    if failed:
        print(f"gate failed: {', '.join(failed)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
