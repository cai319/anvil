#!/usr/bin/env python3
"""Cross-task lifecycle-lock baseline benchmark (#185, v1.71).

Measures the cost of the workflow lifecycle lock
(``workflow_common.workflow_lifecycle_lock``) when N unrelated tasks advance
concurrently. The in-process lock scope is configurable
(``ANVIL_WORKFLOW_LOCK_SCOPE``, default ``task``): ``task`` uses a per-task
``RLock`` registry so unrelated tasks run in parallel, while ``global`` keeps
v1.70's single process-wide ``RLock`` as a rollback path; both share the
per-task DB lease. ``--lock-scope`` selects the scope explicitly so the global
and task baselines are reproducible from one command.

The harness builds a deterministic seed database with N tasks. Every task has
its own role (so tasks never contend on a role) and a fixed sequential chain of
``--steps-per-task`` workflow steps. Each benchmark tick advances every still
running workflow on its own connection through a bounded worker pool, then
simulates agent completion by marking the started step ``approved`` and its run
``completed``. No agent process or model call is made.

``advance`` is non-blocking: when the lifecycle lock (global, or the task's own
lock under ``task`` scope) is held it reports ``busy``.
Workers retry until granted so the metric is the lock's serialized critical
path, not a skip race. The pool is bounded (``--workers``, default 4) because
oversubscribing busy-wait threads inflates the measurement with GIL convoy
overhead rather than lock time. The seed also raises the runtime/system
parallel gates so governance limits do not mask the lock.

Reported baseline numbers:

* ``result.total_completion_ms`` — wall time until all N workflows are done;
* ``result.tick_cost`` — mean / median / p95 / max cost of one tick's advance
  batch (the lock-serialised critical path);
* ``result.tasks_advanced_per_tick`` — per-tick count of tasks that started a
  step, with mean / min / max.

The exact command and configuration are embedded in the report and printed.

Usage (from ``dev/``)::

    python -m scripts.benchmarks.lock_benchmark
    python -m scripts.benchmarks.lock_benchmark \
        --lock-scope global --tasks 24 --steps-per-task 6 \
        --tick-interval-ms 0 --output /tmp/lock-global.json
    python -m scripts.benchmarks.lock_benchmark \
        --lock-scope task --tasks 24 --steps-per-task 6 \
        --tick-interval-ms 0 --output /tmp/lock-task.json

The default run is bounded to a few seconds and never binds a port or touches
the developer's real ``data/`` directory.
"""
from __future__ import annotations

import argparse
import json
import platform
import sqlite3
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from anvil import config
from anvil.db import connect, open_conn
from anvil.services import governance
from anvil.services import leases, runs as runs_service
from anvil.services import workflow as workflow_service
from anvil.services import workflow_common
from anvil.util import now_iso

from . import seed as seed_mod
from .timing import summarize

DEFAULT_TASKS = 24
DEFAULT_STEPS_PER_TASK = 6
DEFAULT_TICK_INTERVAL_MS = 0
DEFAULT_WORKERS = 4
DEFAULT_SEED = 185

BASE_TS = datetime(2026, 1, 1, tzinfo=timezone.utc)
ROLE_RUNTIME = "lock-bench-runtime"
LOCK_DIGEST_TABLES = ("roles", "tasks", "workflows", "workflow_steps")


def _ts(seconds: int) -> str:
    return (BASE_TS + timedelta(seconds=int(seconds))).isoformat()


def _role_slug(index: int) -> str:
    return f"lock-bench-role-{index:04d}"


def _task_id(index: int) -> str:
    return f"lock-bench-task-{index:04d}"


def _workflow_id(index: int) -> str:
    return f"lock-bench-wf-{index:04d}"


def _role_definition(index: int) -> str:
    definition = {
        "runtime": {"id": ROLE_RUNTIME},
        "workspace": {"home": f"agents/{_role_slug(index)}/", "repos": []},
        "tools": {},
        "concurrency": {"max_parallel": 1},
    }
    return json.dumps(definition, sort_keys=True)


def _workflow_definition(index: int, steps_per_task: int) -> str:
    role = _role_slug(index)
    steps = [
        {
            "id": f"S{step_no}",
            "title": f"Bench step {step_no} of task {index:04d}",
            "role": role,
        }
        for step_no in range(1, steps_per_task + 1)
    ]
    return json.dumps({"schema_version": 2, "steps": steps}, sort_keys=True)


def _remove_db_files(path: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        try:
            Path(f"{path}{suffix}").unlink()
        except FileNotFoundError:
            pass


def build_lock_seed_db(db_path: str | Path, *, tasks: int = DEFAULT_TASKS,
                       steps_per_task: int = DEFAULT_STEPS_PER_TASK,
                       seed: int = DEFAULT_SEED,
                       force: bool = False) -> dict:
    """Build a deterministic DB of ``tasks`` independent running workflows.

    Each task owns a distinct role and a sequential chain of ``steps_per_task``
    pending steps. Content is fully determined by ``(tasks, steps_per_task)``;
    the same arguments produce the same logical digest.
    """
    if tasks <= 0:
        raise ValueError("tasks must be positive")
    if steps_per_task <= 0:
        raise ValueError("steps_per_task must be positive")
    target = Path(db_path)
    if target.exists():
        if not force:
            raise FileExistsError(
                f"{target} already exists; pass force=True/--force to rebuild")
        _remove_db_files(target)
    target.parent.mkdir(parents=True, exist_ok=True)

    conn = connect(str(target))
    try:
        conn.execute(
            "INSERT INTO runtimes (id, display_name, executable_path, "
            "detected_version, status, capabilities, enabled) "
            "VALUES (?,?,?,?,?,?,?)",
            (ROLE_RUNTIME, "Lock Bench Runtime", "/bin/true", "0.0.0",
             "ready", "{}", 1))
        conn.executemany(
            "INSERT INTO roles (slug, display_name, avatar_color, avatar, "
            "home_path, definition_json, created_at, updated_at, enabled) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            [
                (
                    _role_slug(index),
                    f"Lock Bench Role {index:04d}",
                    None,
                    None,
                    f"agents/{_role_slug(index)}/",
                    _role_definition(index),
                    _ts(0),
                    _ts(0),
                    1,
                )
                for index in range(tasks)
            ])
        conn.executemany(
            "INSERT INTO tasks (id, title, type, status, priority, tags_json, "
            "repo, knowledge_mode, scope_paths_json, base_branch, "
            "acceptance_json, assignee, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    _task_id(index),
                    f"Lock bench task {index:04d}",
                    "feature",
                    "in_progress",
                    "normal",
                    "[]",
                    None,
                    "auto",
                    "[]",
                    None,
                    "[]",
                    _role_slug(index),
                    _ts(index * 60),
                    _ts(index * 60 + 30),
                )
                for index in range(tasks)
            ])
        conn.executemany(
            "INSERT INTO workflows (id, task_id, definition_json, status, "
            "created_by, created_at, updated_at, execution_no, weight, "
            "weight_source, weight_reason, finished_at, "
            "definition_schema_version) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    _workflow_id(index),
                    _task_id(index),
                    _workflow_definition(index, steps_per_task),
                    "running",
                    "lock-bench",
                    _ts(index * 60),
                    _ts(index * 60 + 30),
                    1,
                    "standard",
                    "default",
                    None,
                    None,
                    2,
                )
                for index in range(tasks)
            ])
        step_rows: list[tuple] = []
        for index in range(tasks):
            for step_no in range(1, steps_per_task + 1):
                step_rows.append((
                    _workflow_id(index),
                    f"S{step_no}",
                    f"Bench step {step_no} of task {index:04d}",
                    _role_slug(index),
                    json.dumps(
                        [f"S{step_no - 1}"] if step_no > 1 else [],
                        sort_keys=True),
                    "[]",
                    "pending",
                    None,
                    None,
                    _ts(index * 60 + step_no),
                    f"S{step_no}",
                ))
        conn.executemany(
            "INSERT INTO workflow_steps (workflow_id, step_id, title, "
            "role_slug, depends_on_json, acceptance_json, status, run_id, "
            "started_at, updated_at, cycle_key) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            step_rows)
        # All tasks share one runtime, so the default runtime/system parallel
        # gates (4/6) would cap dispatch before the lifecycle lock is measured.
        # This is a benchmark seed knob only; production behaviour is untouched.
        governance.set_setting(conn, "max_parallel_system", tasks)
        governance.set_setting(conn, "max_parallel_runtime", tasks)
        conn.commit()
    finally:
        conn.close()

    return {
        "db_path": str(target),
        "seed": seed,
        "tasks": tasks,
        "steps_per_task": steps_per_task,
        "steps": tasks * steps_per_task,
        "digest": seed_mod.content_digest(target, LOCK_DIGEST_TABLES),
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


def _isolated_config(data_dir: Path) -> dict:
    return {
        "DATA_DIR": data_dir,
        "SQLITE_PATH": data_dir / "anvil.db",
        "GRAPH_DB_PATH": data_dir / "anvil-graph.db",
        "AGENTS_DIR": data_dir / "agents",
        "REPOS_DIR": data_dir / "repos",
        "LOG_DIR": data_dir / "log",
        "TASK_WORKSPACES_DIR": data_dir / "task-workspaces",
        "KNOWLEDGE_REPOS_DIR": data_dir / "knowledge-repos",
        "CHANNELS_DIR": data_dir / "channels",
        # No real agent/model or sandbox canary may run in the benchmark.
        "SANDBOX_ENABLED": False,
        "BACKUP_ENABLED": False,
    }


LOCK_RETRY_SECONDS = 10.0


def _advance_workflow(db_path: Path, workflow_id: str,
                      *, retry_seconds: float = LOCK_RETRY_SECONDS) -> dict:
    """Advance one workflow on its own connection (its own thread).

    ``workflow_service.advance`` is non-blocking by design: when another
    lifecycle operation holds the process-wide lock it returns ``busy`` and
    would skip the task. The benchmark retries until the lock is granted so
    each tick measures the lock's serialized critical-path cost instead of
    counting skip races.
    """
    conn = open_conn(str(db_path))
    try:
        wf = workflow_service.get_workflow(conn, workflow_id)
        task_id = wf["task_id"] if wf else None

        def starter(role, starter_task_id, prompt, step, _wid=workflow_id):
            return runs_service.create_run(
                conn, role, starter_task_id or task_id, prompt=prompt,
                step_id=step["step_id"], workflow_id=_wid, origin="bench")

        deadline = time.monotonic() + retry_seconds
        while True:
            result = workflow_service.advance(
                conn, workflow_id, starter=starter)
            if not result.get("busy"):
                return result
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    f"workflow {workflow_id} stayed busy for "
                    f"{retry_seconds:.1f}s")
            time.sleep(0.0005)
    finally:
        conn.close()


def _complete_started_steps(db_path: Path, workflow_ids: list[str]) -> int:
    """Simulate agent completion: approve running steps and complete runs.

    Runs after the timed advance batch on a single connection, so it never
    contends on the lifecycle lock. It exists only to let the next tick reach
    the following step without a real agent or model.
    """
    if not workflow_ids:
        return 0
    placeholders = ",".join("?" for _ in workflow_ids)
    conn = open_conn(str(db_path))
    try:
        rows = conn.execute(
            "SELECT s.workflow_id, s.step_id, s.run_id, s.lease_id "
            "FROM workflow_steps s JOIN workflows w ON w.id=s.workflow_id "
            f"WHERE w.status='running' AND s.status='running' "
            f"AND s.workflow_id IN ({placeholders})",
            tuple(workflow_ids)).fetchall()
        now = now_iso()
        completed = 0
        for row in rows:
            if row["run_id"]:
                conn.execute(
                    "UPDATE runs SET status='completed', ended_at=? "
                    "WHERE id=? AND status IN "
                    "('created','projecting','running','suspended')",
                    (now, row["run_id"]))
            cur = conn.execute(
                "UPDATE workflow_steps SET status='approved', ended_at=?, "
                "updated_at=? WHERE workflow_id=? AND step_id=? "
                "AND status='running'",
                (now, now, row["workflow_id"], row["step_id"]))
            if cur.rowcount == 1:
                completed += 1
            leases.release(conn, row["lease_id"], commit=False)
        conn.commit()
        return completed
    finally:
        conn.close()


def _workflow_statuses(db_path: Path, workflow_ids: list[str]) -> dict[str, str]:
    placeholders = ",".join("?" for _ in workflow_ids)
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            f"SELECT id, status FROM workflows WHERE id IN ({placeholders})",
            tuple(workflow_ids)).fetchall()
    finally:
        conn.close()
    return {str(row[0]): str(row[1]) for row in rows}


def _drive_concurrent_tasks(db_path: Path, workflow_ids: list[str], *,
                            tick_interval_ms: int,
                            steps_per_task: int,
                            workers: int = DEFAULT_WORKERS) -> dict:
    tick_costs: list[float] = []
    advanced_per_tick: list[int] = []
    statuses = _workflow_statuses(db_path, workflow_ids)
    max_ticks = steps_per_task + 3
    overall_started = time.perf_counter()
    try:
        for _ in range(max_ticks):
            running = [wid for wid in workflow_ids
                       if statuses.get(wid) == "running"]
            if not running:
                break
            tick_started = time.perf_counter()
            started_counts: dict[str, int] = {}
            worker_count = max(1, min(workers, len(running)))
            with ThreadPoolExecutor(max_workers=worker_count) as pool:
                futures = {
                    pool.submit(_advance_workflow, db_path, wid): wid
                    for wid in running
                }
                for future in as_completed(futures):
                    wid = futures[future]
                    result = future.result()
                    started_counts[wid] = len(result.get("started") or [])
            tick_costs.append(
                (time.perf_counter() - tick_started) * 1000.0)
            advanced_per_tick.append(sum(started_counts.values()))

            _complete_started_steps(db_path, running)
            statuses = _workflow_statuses(db_path, workflow_ids)

            if tick_interval_ms > 0:
                remaining = tick_interval_ms / 1000.0 - (
                    time.perf_counter() - tick_started)
                if remaining > 0:
                    time.sleep(remaining)
        else:
            raise RuntimeError(
                "benchmark did not converge; workflows still running after "
                f"{max_ticks} ticks")
    finally:
        total_completion_ms = (time.perf_counter() - overall_started) * 1000.0

    return {
        "ticks": len(tick_costs),
        "tick_cost": summarize(tick_costs),
        "tasks_advanced_per_tick": {
            "per_tick": advanced_per_tick,
            "total": sum(advanced_per_tick),
            "mean": (
                sum(advanced_per_tick) / len(advanced_per_tick)
                if advanced_per_tick else 0.0),
            "min": min(advanced_per_tick) if advanced_per_tick else 0,
            "max": max(advanced_per_tick) if advanced_per_tick else 0,
        },
        "completed_tasks": sum(
            1 for status in statuses.values() if status == "done"),
        "total_completion_ms": total_completion_ms,
    }


def _read_version() -> str:
    version_path = Path(__file__).resolve().parents[2] / "VERSION"
    try:
        return version_path.read_text(encoding="utf-8").strip()
    except OSError:
        return "unknown"


def run_lock_benchmark(db_path: str | Path, *,
                       tasks: int = DEFAULT_TASKS,
                       steps_per_task: int = DEFAULT_STEPS_PER_TASK,
                       tick_interval_ms: int = DEFAULT_TICK_INTERVAL_MS,
                       workers: int = DEFAULT_WORKERS,
                       seed: int = DEFAULT_SEED,
                       workdir: str | Path | None = None,
                       command: str | None = None,
                       lock_scope: str | None = None) -> dict:
    """Build a lock seed DB, drive N concurrent tasks, return the baseline.

    ``lock_scope`` (``global`` / ``task``) patches ``config.WORKFLOW_LOCK_SCOPE``
    before driving so both baselines are reproducible; ``None`` keeps the config
    default. The effective scope is recorded in ``configuration.lock_scope``.
    """
    if tick_interval_ms < 0:
        raise ValueError("tick_interval_ms must be non-negative")
    if workers <= 0:
        raise ValueError("workers must be positive")
    effective_scope = config.normalize_workflow_lock_scope(
        lock_scope if lock_scope is not None else
        getattr(config, "WORKFLOW_LOCK_SCOPE", "task"))
    target = Path(db_path)
    with _workdir(workdir, "anvil-lock-bench-") as tmp:
        data_dir = tmp / "isolated-data"
        data_dir.mkdir(parents=True, exist_ok=True)
        with patch.multiple(
                config, **_isolated_config(data_dir),
                WORKFLOW_LOCK_SCOPE=effective_scope):
            manifest = build_lock_seed_db(
                target, tasks=tasks, steps_per_task=steps_per_task,
                seed=seed, force=True)
            workflow_common.reset_lifecycle_lock_metrics()
            workflow_ids = [_workflow_id(index) for index in range(tasks)]
            result = _drive_concurrent_tasks(
                target, workflow_ids, tick_interval_ms=tick_interval_ms,
                steps_per_task=steps_per_task, workers=workers)
            lock_metrics = workflow_common.lifecycle_lock_metrics()

    return {
        "command": command or " ".join(sys.argv),
        "configuration": {
            "tasks": tasks,
            "steps_per_task": steps_per_task,
            "steps_total": tasks * steps_per_task,
            "tick_interval_ms": tick_interval_ms,
            "workers": workers,
            "seed": seed,
            "lock_scope": effective_scope,
            "agent_calls": 0,
            "governance_parallel_limit": tasks,
            "db_path": str(target),
        },
        "meta": {
            "version": _read_version(),
            "python": platform.python_version(),
            "platform": platform.platform(),
            "seed_digest": manifest["digest"],
            "seed_db_bytes": target.stat().st_size,
        },
        "result": result,
        "lock_metrics": lock_metrics,
    }


def _print_report(report: dict) -> None:
    config_ = report["configuration"]
    result = report["result"]
    tick = result["tick_cost"]
    advanced = result["tasks_advanced_per_tick"]
    print(f"command: {report['command']}")
    print("configuration:")
    for key in ("tasks", "steps_per_task", "steps_total", "tick_interval_ms",
                "workers", "seed", "lock_scope", "agent_calls"):
        print(f"  {key}: {config_[key]}")
    print(f"  version: {report['meta']['version']}")
    print(f"  seed_digest: {report['meta']['seed_digest']}")
    print("results:")
    print(f"  total_completion_ms: {result['total_completion_ms']:.3f}")
    print(f"  completed_tasks: {result['completed_tasks']}/{config_['tasks']}")
    print(f"  ticks: {result['ticks']}")
    print(f"  tick_cost_ms: mean={tick['mean_ms']:.3f} "
          f"p50={tick['p50_ms']:.3f} p95={tick['p95_ms']:.3f} "
          f"max={tick['max_ms']:.3f}")
    print(f"  tasks_advanced_per_tick: mean={advanced['mean']:.3f} "
          f"min={advanced['min']} max={advanced['max']} "
          f"total={advanced['total']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Cross-task lifecycle-lock baseline (#185).")
    parser.add_argument("--db", type=Path, default=Path("/tmp/anvil-lock-bench.db"),
                        help="seed database path (rebuilt on every run)")
    parser.add_argument("--tasks", type=int, default=DEFAULT_TASKS)
    parser.add_argument("--steps-per-task", type=int,
                        default=DEFAULT_STEPS_PER_TASK)
    parser.add_argument("--tick-interval-ms", type=int,
                        default=DEFAULT_TICK_INTERVAL_MS)
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS,
                        help="concurrent task workers; the lifecycle lock "
                             "serialises them per scope")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--lock-scope", choices=("global", "task"), default=None,
                        help="workflow lifecycle lock scope to measure "
                             "(default: config WORKFLOW_LOCK_SCOPE)")
    parser.add_argument("--output", type=Path, default=None,
                        help="write the JSON report to this path")
    parser.add_argument("--json", action="store_true",
                        help="print the JSON report instead of the summary")
    args = parser.parse_args(argv)

    command = " ".join(
        ["python", "-m", "scripts.benchmarks.lock_benchmark", *sys.argv[1:]])
    report = run_lock_benchmark(
        args.db, tasks=args.tasks, steps_per_task=args.steps_per_task,
        tick_interval_ms=args.tick_interval_ms, workers=args.workers,
        seed=args.seed, command=command, lock_scope=args.lock_scope)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        _print_report(report)
        if args.output is not None:
            print(f"report: {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
