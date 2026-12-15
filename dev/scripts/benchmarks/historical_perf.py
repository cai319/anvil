#!/usr/bin/env python3
"""#443: fixed historical-data fixture and opt-in performance gate scaffold.

Builds a deterministic SQLite database shaped like an instance with a long
history and measures the baseline (pre-optimization) cost of:

* read APIs — payload bytes and latency for task list/detail, heavy timeline,
  run list (all and per-task), workflow history and slices;
* read SQL counts — service-level query counts for task list, heavy timeline,
  task runs and workflow history (N+1 baseline);
* scheduler tick — wall time, per-phase timings and how many times each tick
  re-pumps already-queued (``projecting``) runs;
* concurrent read connections — process RSS increment while N connections hold
  open and scan a heavy timeline.

The fixture uses fixed inputs and a fixed clock (2026-01-01 UTC); building it
twice with the same arguments yields the same content digest. Nothing here
starts a real CLI or model: scheduler/read measurements use the existing fake
orchestrator and in-process ASGI test client.

Usage::

    cd dev
    python -m scripts.benchmarks.historical_perf \
        --output scripts/benchmarks/results/historical-baseline.json

    # check fixture determinism without running the measurements
    python -m scripts.benchmarks.historical_perf --verify-fixture

    # opt-in pytest gate
    ANVIL_PERF=1 dev/scripts/test.sh -q -m perf tests/test_historical_fixture.py
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

# dev/scripts/benchmarks/historical_perf.py -> dev
DEV_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = DEV_ROOT / "backend"

# ---------------------------------------------------------------------------
# Fixed fixture shape
# ---------------------------------------------------------------------------

HISTORY_TASKS = 120
ARCHIVED_TASKS = 20
HEAVY_TASKS = 3
HEAVY_ACTIVITIES = 600
HEAVY_AUDITS = 40
QUEUED_RUNS = 8
RUNS_PER_HISTORY_TASK = 3
ROLE_COUNT = 10

READ_SAMPLES = 3
READ_WARMUP = 1
TICK_SAMPLES = 2
TICK_WARMUP = 1
TICKS_PER_SAMPLE = 2
MEM_CONNECTIONS = 12
MEM_HOLD_SECONDS = 0.02

BASE_TS = datetime(2026, 1, 1, tzinfo=timezone.utc)
HEAVY_ACTIVITY_BASE = 100_000
NORMAL_ACTIVITY_BASE = 2_000
HISTORY_PROMPT = "historical run prompt " + ("context " * 140)
QUEUED_PROMPT = "queued run prompt " + ("history " * 150)
RUN_STATUS_BASE = {
    "done": ["completed", "failed", "completed", "abandoned"],
    "closed": ["abandoned", "completed", "failed", "completed"],
    "in_review": ["completed", "failed", "completed", "abandoned"],
}
DIGEST_TABLES = (
    "roles", "tasks", "workflows", "workflow_steps", "runs",
    "activities", "audit", "events", "mention_deliveries",
)
COUNT_TABLES = (
    "roles", "tasks", "workflows", "workflow_steps", "runs",
    "activities", "audit", "events", "mention_deliveries",
)

READ_ENDPOINTS = (
    ("GET /api/v1/tasks", "/api/v1/tasks"),
    ("GET /api/v1/tasks/{id}", "/api/v1/tasks/{task_id}"),
    ("GET /api/v1/tasks/{id}/timeline", "/api/v1/tasks/{task_id}/timeline"),
    ("GET /api/v1/runs", "/api/v1/runs"),
    ("GET /api/v1/runs?task_id={id}", "/api/v1/runs?task_id={task_id}"),
    ("GET /api/v1/tasks/{id}/workflows", "/api/v1/tasks/{task_id}/workflows"),
    ("GET /api/v1/workflows/{wid}/slices",
     "/api/v1/workflows/{workflow_id}/slices"),
)

# ---------------------------------------------------------------------------
# Budgets (baseline scaffold for later optimization tickets)
#
# The budgets below are intentionally loose ceilings over the measured
# pre-optimization baseline. They are deterministic fixture shapes or generous
# wall-clock bounds so a shared CI machine stays green; the recorded baseline
# JSON carries the actual numbers for comparison. Later performance tickets
# should tighten the budgets they improve (payload bytes/SQL counts/pumps).
# ---------------------------------------------------------------------------

BUDGETS = {
    "read_response_bytes_max": 4_000_000,
    "read_api_p95_ms": 5_000.0,
    "timeline_sql_count": 20_000,
    "scheduler_tick_p95_ms": 5_000.0,
    "queued_run_repumps_per_tick": 0.5,
    "connection_rss_delta_mib": 256.0,
}

BUDGET_RATIONALE = {
    "read_response_bytes_max": (
        "loose ceiling while the read model is still unpaginated/unprojected; "
        "later pagination/compact-projection tickets should lower this"),
    "read_api_p95_ms": (
        "generous per-request p95 ceiling for shared CI runners; catches only "
        "order-of-magnitude stalls before the read-model tickets land"),
    "timeline_sql_count": (
        "loose ceiling for the current per-mention N+1 SQL path; batching "
        "tickets should lower it to a small constant"),
    "scheduler_tick_p95_ms": (
        "generous scheduler tick p95 ceiling on the historical fixture"),
    "queued_run_repumps_per_tick": (
        "#444 tightened from the 8/tick pre-optimization baseline: persisted "
        "queued runs are reconciled by their role queue and must not be "
        "re-pumped; <1 leaves no room for any queued re-pump"),
    "connection_rss_delta_mib": (
        "#446: bounded connection pool + small per-connection cache and mmap "
        "disabled keep concurrent read RSS growth far below the old "
        "per-request mmap/cache amplification (was 2048 MiB pre-pool)"),
}


def _ts(seconds: int) -> str:
    return (BASE_TS + timedelta(seconds=int(seconds))).isoformat()


def _role_slug(index: int) -> str:
    return f"hist-role-{index % ROLE_COUNT:02d}"


def _remove_db_files(path: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        try:
            Path(f"{path}{suffix}").unlink()
        except FileNotFoundError:
            pass


def _run_statuses(task_status: str, count: int) -> list[str]:
    base = RUN_STATUS_BASE.get(task_status, RUN_STATUS_BASE["done"])
    return [base[i % len(base)] for i in range(count)]


# ---------------------------------------------------------------------------
# Fixture construction (deterministic; not part of any measured path)
# ---------------------------------------------------------------------------

def _heavy_activity_row(index: int, *, heavy_index: int, task_id: str,
                        workflow_id: str, role: str, ts: str) -> tuple:
    bucket = index % 10
    other_role = _role_slug(heavy_index + 1)
    if bucket in (1, 2, 3, 4, 7):
        reply_required = bucket in (2, 7)
        kind = "mention"
        payload = {
            "target": "human",
            "message": f"history human mention {heavy_index}-{index}",
            "reply_required": reply_required,
            "park_run": reply_required,
        }
    elif bucket == 5:
        kind = "mention"
        payload = {
            "target": other_role,
            "message": f"history role mention {heavy_index}-{index}",
        }
    elif bucket == 8:
        kind = "run"
        payload = {
            "status": "completed" if index % 20 else "suspended",
            "run": f"history-run-{heavy_index}-{index}",
        }
    else:
        kind = "comment"
        payload = {"body": f"history comment {heavy_index}-{index}"}
    return (
        task_id, role, kind, json.dumps(payload, sort_keys=True), ts,
        workflow_id,
    )


def build_historical_fixture(
    db_path: str | Path,
    *,
    force: bool = False,
    history_tasks: int = HISTORY_TASKS,
    archived_tasks: int = ARCHIVED_TASKS,
    heavy_tasks: int = HEAVY_TASKS,
    heavy_activities: int = HEAVY_ACTIVITIES,
    heavy_audits: int = HEAVY_AUDITS,
    queued_runs: int = QUEUED_RUNS,
    runs_per_task: int = RUNS_PER_HISTORY_TASK,
) -> dict:
    """Create (or overwrite with ``force``) the fixed historical fixture."""
    if history_tasks < 0 or archived_tasks < 0 or heavy_tasks < 0:
        raise ValueError("task counts must be non-negative")
    if heavy_activities < 0 or heavy_audits < 0 or queued_runs < 0:
        raise ValueError("activity/audit/queued counts must be non-negative")
    if runs_per_task < 0:
        raise ValueError("runs_per_task must be non-negative")

    from anvil.db import connect

    target = Path(db_path)
    if target.exists():
        if not force:
            raise FileExistsError(
                f"{target} already exists; pass force=True/--force to rebuild")
        _remove_db_files(target)
    target.parent.mkdir(parents=True, exist_ok=True)

    conn = connect(str(target))
    heavy_task_ids: list[str] = []
    heavy_workflow_ids: list[str] = []
    queued_task_ids: list[str] = []
    queued_run_ids: list[str] = []
    run_delivery_rows: list[tuple] = []
    try:
        conn.execute(
            "INSERT INTO runtimes (id, display_name, executable_path, "
            "detected_version, status, capabilities, enabled) "
            "VALUES ('hist-runtime','Hist Runtime','/bin/true',"
            "'0.0.0','ready','{}',1)")
        role_rows = []
        for index in range(ROLE_COUNT):
            slug = _role_slug(index)
            definition = {
                "runtime": {"id": "hist-runtime"},
                "workspace": {"home": f"agents/{slug}/", "repos": []},
                "tools": {},
                "concurrency": {"max_parallel": 1},
            }
            role_rows.append((
                slug, f"Hist Role {index}", None, None, f"agents/{slug}/",
                json.dumps(definition, sort_keys=True), _ts(0), _ts(0), 1,
            ))
        conn.executemany(
            "INSERT INTO roles (slug, display_name, avatar_color, avatar, "
            "home_path, definition_json, created_at, updated_at, enabled) "
            "VALUES (?,?,?,?,?,?,?,?,?)", role_rows)

        task_rows: list[tuple] = []
        workflow_rows: list[tuple] = []
        step_rows: list[tuple] = []
        run_rows: list[tuple] = []
        activity_rows: list[tuple] = []
        audit_rows: list[tuple] = []
        event_rows: list[tuple] = []
        delivery_rows: list[tuple] = []

        task_offsets: dict[str, int] = {}
        task_roles: dict[str, str] = {}
        task_statuses: dict[str, str] = {}
        task_workflows: dict[str, str] = {}
        first_run_by_task: dict[str, str] = {}
        submitted_run_by_task: dict[str, str] = {}

        def add_task(task_id: str, *, index: int, status: str,
                     archived: bool = False, offset: int | None = None) -> None:
            off = index * 60 if offset is None else offset
            role = _role_slug(index)
            assignee = None if status == "closed" else role
            created = _ts(off)
            updated = _ts(off + 30)
            task_rows.append((
                task_id, f"Historical task {task_id}", "feature", status,
                "normal", "[]", None, "auto", "[]", None, "[\"history\"]",
                assignee, created if archived else None, created, updated,
            ))
            task_offsets[task_id] = off
            task_roles[task_id] = role
            task_statuses[task_id] = status

        next_index = 0
        for index in range(history_tasks):
            bucket = index % 10
            status = ("done" if bucket < 6
                      else "closed" if bucket < 8 else "in_review")
            add_task(f"hist-task-{index:04d}", index=index, status=status,
                     offset=next_index * 60)
            next_index += 1
        for index in range(archived_tasks):
            add_task(f"hist-archived-{index:02d}", index=index + history_tasks,
                     status="done", archived=True, offset=next_index * 60)
            next_index += 1
        for index in range(heavy_tasks):
            task_id = f"hist-heavy-{index:02d}"
            add_task(task_id, index=index + history_tasks + archived_tasks,
                     status="done", offset=next_index * 60)
            heavy_task_ids.append(task_id)
            next_index += 1
        for index in range(queued_runs):
            task_id = f"hist-queued-{index:02d}"
            add_task(
                task_id, index=index + history_tasks + archived_tasks + heavy_tasks,
                status="in_progress",
                offset=NORMAL_ACTIVITY_BASE + index * 60)
            queued_task_ids.append(task_id)

        # Generate runs/workflows/steps in deterministic task order. Queued
        # tasks stay workflow-less: they only carry aged projecting runs.
        ordered_tasks = [row[0] for row in task_rows]
        for task_id in ordered_tasks:
            if task_id in queued_task_ids:
                continue
            status = task_statuses[task_id]
            off = task_offsets[task_id]
            role = task_roles[task_id]
            prefixes = {
                "hist-task-": "hist-wf-",
                "hist-archived-": "hist-arch-",
                "hist-heavy-": "hist-heavy-wf-",
            }
            wf_prefix = next(
                prefix for prefix, wf in prefixes.items()
                if task_id.startswith(prefix))
            suffix = task_id[len(wf_prefix):]
            workflow_id = f"{prefixes[wf_prefix]}{suffix}"
            task_workflows[task_id] = workflow_id

            run_statuses = _run_statuses(status, runs_per_task)
            for run_index, run_status in enumerate(run_statuses):
                run_id = f"hist-run-{task_id}-{run_index}"
                if run_index == 0:
                    first_run_by_task[task_id] = run_id
                if run_status == "submitted":
                    submitted_run_by_task[task_id] = run_id
                is_submitted = run_status == "submitted"
                run_rows.append((
                    run_id, role, task_id, run_status, HISTORY_PROMPT,
                    _ts(off + 10 + run_index * 5),
                    (_ts(off + 40 + run_index * 5)
                     if run_status in ("completed", "failed", "abandoned")
                     else None),
                    "S2" if is_submitted else None,
                    workflow_id if is_submitted else None,
                    3600,
                    "agent_error" if run_status == "failed" else None,
                    "step" if is_submitted else "historical",
                ))

            wf_status = {
                "done": "done", "closed": "terminated",
                "in_review": "running", "in_progress": "done",
            }[status]
            steps = [
                {"id": f"S{step_no}",
                 "title": f"Step {step_no} of {task_id}",
                 "role": role}
                for step_no in range(1, 3)
            ]
            workflow_rows.append((
                workflow_id, task_id,
                json.dumps({"schema_version": 2, "steps": steps},
                           sort_keys=True),
                wf_status, "hist-seed", _ts(off), _ts(off + 30),
                1, 1, "standard", "historical fixture",
                _ts(off + 400) if wf_status in ("done", "terminated") else None,
                2,
            ))
            if status == "closed":
                step_statuses = ["skipped", "skipped"]
            elif status == "in_review":
                step_statuses = ["approved", "submitted"]
            else:
                step_statuses = ["approved", "approved"]
            for step_no, step_status in enumerate(step_statuses, start=1):
                step_id = f"S{step_no}"
                link_run = None
                if step_no == 2:
                    if status == "in_review":
                        link_run = submitted_run_by_task.get(task_id)
                    elif status != "closed":
                        link_run = first_run_by_task.get(task_id)
                step_rows.append((
                    workflow_id, step_id,
                    f"Step {step_no} of {task_id}", role,
                    "[]", "[]", step_status, link_run,
                    _ts(off + 50) if link_run else None,
                    _ts(off + 60), None,
                ))

            # One audit/event per task; activity rows are added below.
            audit_rows.append((
                "human" if task_id.startswith("hist-archived-") else role,
                task_id, "hist.task_seeded",
                json.dumps({"task": task_id}, sort_keys=True), _ts(off + 9)))
            event_rows.append((
                _ts(off + 10), "hist.task_seeded", 2, task_id,
                workflow_id, 1, None, first_run_by_task.get(task_id),
                "system", "hist-seed", "{}",
            ))

        # Queued runs: aged ``projecting`` work the stalled reaper keeps seeing.
        for index, task_id in enumerate(queued_task_ids):
            run_id = f"hist-queued-run-{index:02d}"
            queued_run_ids.append(run_id)
            run_rows.append((
                run_id, task_roles[task_id], task_id, "projecting",
                QUEUED_PROMPT, _ts(0), None, None, None, 3600, None, "wake",
            ))
            # #444: queued runs carry persisted delivery rows; the scheduler
            # must not re-pump them while they wait for their role.
            run_delivery_rows.append((
                run_id, task_roles[task_id], task_id, None, None, None,
                100, "queued", _ts(0), 0, _ts(0), _ts(0),
            ))

        # Normal historical task activities: comment + human notice + run.
        for task_id in ordered_tasks:
            if task_id in heavy_task_ids:
                continue
            status = task_statuses[task_id]
            off = task_offsets[task_id]
            role = task_roles[task_id]
            run_id = first_run_by_task.get(task_id)
            activity_rows.append((
                task_id, role, run_id, "run",
                json.dumps({"status": status}, sort_keys=True),
                _ts(off + 7), None, "S2",
            ))
            activity_rows.append((
                task_id, role, None, "comment",
                json.dumps({"body": f"history comment for {task_id}"},
                           sort_keys=True),
                _ts(off + 11), None, None,
            ))
            activity_rows.append((
                task_id, role, None, "mention",
                json.dumps({
                    "target": "human",
                    "message": f"history notice for {task_id}",
                    "reply_required": False,
                    "park_run": False,
                }, sort_keys=True),
                _ts(off + 13), None, None,
            ))
            if status != "closed":
                audit_rows.append((
                    role, task_id, "hist.comment",
                    json.dumps({"note": task_id}, sort_keys=True),
                    _ts(off + 15)))

        # Insert tasks/workflows/steps/runs/audit/events first so activity
        # autoincrement ids are deterministic and deliveries can reference them.
        conn.executemany(
            "INSERT INTO tasks (id, title, type, status, priority, tags_json, "
            "repo, knowledge_mode, scope_paths_json, base_branch, "
            "acceptance_json, assignee, archived_at, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            task_rows)
        conn.executemany(
            "INSERT INTO workflows (id, task_id, definition_json, status, "
            "created_by, created_at, updated_at, execution_no, weight, "
            "weight_source, weight_reason, finished_at, "
            "definition_schema_version) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            workflow_rows)
        conn.executemany(
            "INSERT INTO workflow_steps (workflow_id, step_id, title, "
            "role_slug, depends_on_json, acceptance_json, status, run_id, "
            "started_at, updated_at, cycle_key) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            step_rows)
        conn.executemany(
            "INSERT INTO runs (id, role_slug, task_id, status, prompt, "
            "started_at, ended_at, step_id, workflow_id, timeout_seconds, "
            "failure_class, origin) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            run_rows)
        conn.executemany(
            "INSERT INTO run_deliveries (run_id, role_slug, task_id, "
            "slice_key, slice_id, stage, priority, status, enqueued_at, "
            "attempts, next_delivery_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            run_delivery_rows)
        conn.executemany(
            "INSERT INTO audit (role_slug, task_id, action, payload_json, "
            "created_at) VALUES (?,?,?,?,?)",
            audit_rows)
        conn.executemany(
            "INSERT INTO events (ts, event_type, schema_version, task_id, "
            "workflow_id, execution_no, step_id, run_id, actor_type, actor, "
            "payload_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            event_rows)

        # Heavy timelines with many human mentions and mention deliveries.
        for heavy_index, task_id in enumerate(heavy_task_ids):
            role = task_roles[task_id]
            workflow_id = task_workflows[task_id]
            base = HEAVY_ACTIVITY_BASE + heavy_index * 5_000
            for index in range(heavy_activities):
                ts = _ts(base + index)
                row = _heavy_activity_row(
                    index, heavy_index=heavy_index, task_id=task_id,
                    workflow_id=workflow_id, role=role, ts=ts)
                cur = conn.execute(
                    "INSERT INTO activities (task_id, role_slug, kind, "
                    "payload_json, created_at, workflow_id) "
                    "VALUES (?,?,?,?,?,?)", row)
                payload = json.loads(row[3])
                if row[2] == "mention" and payload.get("target") == "human":
                    aid = int(cur.lastrowid)
                    delivery_rows.append((
                        f"hist-delivery-{aid}", aid, task_id, "human",
                        "notified", 1, None, None, None, ts, ts, None, None,
                        1 if payload.get("reply_required") else 0,
                        None, None, None, None, None,
                    ))
            for index in range(heavy_audits):
                audit_rows.append((
                    "human" if index % 2 else role,
                    task_id, "hist.activity",
                    json.dumps({"index": index}, sort_keys=True),
                    _ts(base + index * 3)))

        conn.executemany(
            "INSERT INTO activities (task_id, role_slug, run_id, kind, "
            "payload_json, created_at, workflow_id, step_id) "
            "VALUES (?,?,?,?,?,?,?,?)",
            activity_rows)
        conn.executemany(
            "INSERT INTO mention_deliveries (id, activity_id, task_id, "
            "role_slug, state, attempts, next_attempt_at, last_error, "
            "wake_ref, created_at, updated_at, resolved_at, resolved_by, "
            "reply_required, source_context_address, target_context_address, "
            "reply_scope, answered_by_activity_id, "
            "handled_in_context_address) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            delivery_rows)
        # Heavy audits were appended after the initial batch insert.
        initial_audit_count = len(audit_rows) - heavy_tasks * heavy_audits
        if heavy_audits and heavy_tasks:
            conn.executemany(
                "INSERT INTO audit (role_slug, task_id, action, payload_json, "
                "created_at) VALUES (?,?,?,?,?)",
                audit_rows[initial_audit_count:])
        conn.commit()

        fixture_meta = {
            "history_tasks": history_tasks,
            "archived_tasks": archived_tasks,
            "heavy_tasks": heavy_tasks,
            "heavy_activities": heavy_activities,
            "heavy_audits": heavy_audits,
            "queued_runs": queued_runs,
            "runs_per_history_task": runs_per_task,
            "total_tasks": len(task_rows),
            "total_runs": len(run_rows),
        }
    finally:
        conn.close()

    return {
        "db_path": str(target),
        "digest": content_digest(target),
        "counts": table_counts(target),
        "fixture": fixture_meta,
        "heavy_task_ids": heavy_task_ids,
        "heavy_workflow_ids": [task_workflows[tid] for tid in heavy_task_ids],
        "queued_task_ids": queued_task_ids,
        "queued_run_ids": queued_run_ids,
        "sample_task_id": ordered_tasks[0] if ordered_tasks else None,
        "sample_workflow_id": (
            task_workflows[ordered_tasks[0]] if ordered_tasks else None),
    }


def table_counts(db_path: str | Path) -> dict[str, int]:
    conn = sqlite3.connect(str(db_path))
    try:
        return {
            table: int(conn.execute(
                f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in COUNT_TABLES
        }
    finally:
        conn.close()


def content_digest(db_path: str | Path,
                   tables: tuple[str, ...] = DIGEST_TABLES) -> str:
    """Stable logical digest (insertion order, all columns)."""
    conn = sqlite3.connect(str(db_path))
    try:
        payload: dict[str, list[list]] = {}
        for table in tables:
            rows = conn.execute(
                f"SELECT * FROM {table} ORDER BY rowid").fetchall()
            payload[table] = [list(row) for row in rows]
    finally:
        conn.close()
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


# ---------------------------------------------------------------------------
# Timing / memory helpers
# ---------------------------------------------------------------------------

def _summarize(values: list[float]) -> dict:
    if not values:
        return {
            "count": 0, "min_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0,
            "max_ms": 0.0, "mean_ms": 0.0,
        }
    ordered = sorted(float(v) for v in values)

    def _pct(p: float) -> float:
        if len(ordered) == 1:
            return ordered[0]
        rank = (len(ordered) - 1) * (p / 100.0)
        low = int(rank)
        high = int(rank) + 1
        if high >= len(ordered):
            return ordered[-1]
        weight = rank - low
        return ordered[low] * (1 - weight) + ordered[high] * weight

    return {
        "count": len(ordered),
        "min_ms": ordered[0],
        "p50_ms": _pct(50),
        "p95_ms": _pct(95),
        "max_ms": ordered[-1],
        "mean_ms": sum(ordered) / len(ordered),
    }


def _copy_db(source: str | Path, target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        src = Path(f"{source}{suffix}")
        if src.exists():
            shutil.copy2(src, f"{target}{suffix}")
    return target


def _remove_owned(path: Path) -> None:
    _remove_db_files(path)


class _BenchOrchestrator:
    """No-op orchestrator recording pump requests (no real spawn)."""

    def __init__(self) -> None:
        self.pumps: list[tuple[str, str, dict]] = []

    def pump(self, db_path: str, run_id: str, event: str,
             payload: dict | None = None) -> None:
        self.pumps.append((run_id, event, payload or {}))

    def resume_review(self, db_path: str, run_id: str, approve: bool) -> bool:
        return False


def benchmark_read_sql_counts(
    db_path: str | Path, *, heavy_task_id: str, sample_task_id: str,
) -> dict:
    """Count SQL statements on the service-level read paths."""
    from anvil.db import open_conn
    from anvil.services import runs as runs_service
    from anvil.services import tasks as tasks_service
    from anvil.services import workflow as workflow_service

    conn = open_conn(str(db_path))
    queries: list[str] = []
    try:
        conn.set_trace_callback(queries.append)
        counts: dict[str, int] = {}

        def _measure(name: str, fn) -> None:
            queries.clear()
            fn()
            counts[name] = len(queries)

        _measure("task_list", lambda: tasks_service.list_all(conn))
        _measure("timeline",
                 lambda: tasks_service.timeline(conn, heavy_task_id))
        _measure("task_runs",
                 lambda: runs_service.list_runs(conn, task_id=heavy_task_id))
        _measure("workflow_history",
                 lambda: workflow_service.list_for_task(conn, heavy_task_id))
        _measure("task_detail", lambda: tasks_service.get(conn, sample_task_id))
        return counts
    finally:
        conn.set_trace_callback(None)
        conn.close()


def benchmark_scheduler_tick(
    db_path: str | Path, *, queued_run_ids: list[str],
    samples: int = TICK_SAMPLES, warmup: int = TICK_WARMUP,
    ticks_per_sample: int = TICKS_PER_SAMPLE,
) -> dict:
    """Measure scheduler ticks and queued-run re-pump requests on fresh copies."""
    if samples <= 0:
        raise ValueError("samples must be positive")
    if ticks_per_sample <= 0:
        raise ValueError("ticks_per_sample must be positive")
    from anvil import config, shutdown as shutdown_service
    from anvil.scheduler import Scheduler

    queued_ids = set(queued_run_ids)
    tick_ms: list[float] = []
    phase_ms: dict[str, list[float]] = {}
    pumps_per_tick: list[int] = []
    queued_pumps_per_tick: list[int] = []
    projecting_after: list[int] = []

    with tempfile.TemporaryDirectory(prefix="anvil-hist-tick-") as tmp:
        tmp_dir = Path(tmp)
        for sample in range(warmup + samples):
            copy_path = _copy_db(db_path, tmp_dir / f"tick-{sample}.db")
            orchestrator = _BenchOrchestrator()
            sched = Scheduler(str(copy_path), orchestrator, daemon=None)
            try:
                with patch.object(config, "BACKUP_ENABLED", False):
                    for tick_index in range(ticks_per_sample):
                        shutdown_service.reset_shutdown()
                        orchestrator.pumps.clear()
                        started = time.perf_counter()
                        sched.tick_once()
                        elapsed_ms = (time.perf_counter() - started) * 1000.0
                        if sample < warmup:
                            continue
                        tick_ms.append(elapsed_ms)
                        for name, value in sched.last_phase_timings_ms.items():
                            phase_ms.setdefault(name, []).append(value)
                        pumps = list(orchestrator.pumps)
                        queued_pumps = [
                            p for p in pumps if p[0] in queued_ids
                            and p[1] == "wake"
                        ]
                        pumps_per_tick.append(len(pumps))
                        queued_pumps_per_tick.append(len(queued_pumps))
                        if tick_index == ticks_per_sample - 1:
                            conn = sqlite3.connect(str(copy_path))
                            try:
                                placeholders = ",".join("?" * len(queued_ids))
                                remaining = 0
                                if queued_ids:
                                    remaining = conn.execute(
                                        "SELECT COUNT(*) FROM runs WHERE "
                                        f"status='projecting' AND id IN ({placeholders})",
                                        tuple(sorted(queued_ids))).fetchone()[0]
                                projecting_after.append(int(remaining))
                            finally:
                                conn.close()
            finally:
                _remove_owned(copy_path)
                shutdown_service.reset_shutdown()

    total_ticks = len(queued_pumps_per_tick)
    repumps_avg = (
        sum(queued_pumps_per_tick) / total_ticks if total_ticks else 0.0
    )
    return {
        "tick": _summarize(tick_ms),
        "phases": {
            name: _summarize(values)
            for name, values in sorted(phase_ms.items())
        },
        "queued_runs": {
            "queued_runs": len(queued_run_ids),
            "ticks_measured": total_ticks,
            "pumps_per_tick": pumps_per_tick,
            "queued_repumps_per_tick": queued_pumps_per_tick,
            "repumps_per_tick": round(repumps_avg, 3),
            "projecting_after_ticks": projecting_after,
        },
    }


def benchmark_connection_memory(
    db_path: str | Path, *, heavy_task_id: str,
    connections: int = MEM_CONNECTIONS,
) -> dict:
    """Measure RSS growth of N concurrent per-request SQLite read connections."""
    if connections <= 0:
        raise ValueError("connections must be positive")
    env = os.environ.copy()
    prefix = str(BACKEND_ROOT)
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = f"{prefix}{os.pathsep}{existing}" if existing else prefix
    cmd = [
        sys.executable, "-m", "scripts.benchmarks.historical_perf",
        "--mem-probe", str(db_path),
        "--connections", str(connections),
        "--heavy-task", str(heavy_task_id),
    ]
    proc = subprocess.run(
        cmd, cwd=str(DEV_ROOT), env=env, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(
            f"memory probe failed ({proc.returncode}): {proc.stderr[-1000:]}")
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    if not lines:
        raise RuntimeError("memory probe produced no output")
    return json.loads(lines[-1])


def _current_rss_bytes() -> int:
    try:
        out = subprocess.check_output(
            ["ps", "-o", "rss=", "-p", str(os.getpid())],
            text=True, stderr=subprocess.DEVNULL).strip()
        if out:
            return int(out) * 1024
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    import resource

    value = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    return value if sys.platform == "darwin" else value * 1024


def _run_mem_probe(db_path: str, *, connections: int,
                   heavy_task_id: str) -> dict:
    """Concurrent readers through the bounded connection pool (#446).

    Each worker starts together, leases a connection via ``open_conn``, scans
    the heavy task's activities while holding the lease briefly, then closes
    (returns) it. The pool cap limits simultaneous leases; excess workers wait
    and are reflected in ``waiters_observed``/``wait_count``. RSS is sampled
    during the concurrent window and after the pool releases idle handles.
    """
    from anvil.db import close_pool, open_conn, pool_stats

    baseline = _current_rss_bytes()
    initial = pool_stats()
    pool_limit = int(initial.get("limit", 0))
    barrier = threading.Barrier(connections)
    lock = threading.Lock()
    errors: list[str] = []
    connection_ids: set[int] = set()
    peak_active = 0
    max_open = 0
    max_waiters = 0
    completed = 0

    def _sample() -> None:
        nonlocal peak_active, max_open, max_waiters
        try:
            snap = pool_stats()
        except Exception:  # noqa: BLE001 - probe diagnostics are best-effort
            return
        with lock:
            peak_active = max(peak_active, int(snap.get("active", 0)))
            max_open = max(max_open, int(snap.get("open", 0)))
            max_waiters = max(max_waiters, int(snap.get("waiters", 0)))

    def _worker() -> None:
        nonlocal completed
        try:
            barrier.wait(timeout=10.0)
            conn = open_conn(db_path)
            try:
                with lock:
                    connection_ids.add(id(conn))
                _sample()
                conn.execute(
                    "SELECT id, task_id, role_slug, kind, payload_json, created_at "
                    "FROM activities WHERE task_id=? ORDER BY created_at, id",
                    (heavy_task_id,)).fetchall()
                time.sleep(MEM_HOLD_SECONDS)
            finally:
                conn.close()
            with lock:
                completed += 1
            _sample()
        except BaseException as exc:  # noqa: BLE001 - reported below
            with lock:
                errors.append(f"{type(exc).__name__}: {exc}")

    threads = [
        threading.Thread(target=_worker, name=f"mem-probe-{index}", daemon=True)
        for index in range(connections)
    ]
    peak = baseline
    for thread in threads:
        thread.start()
    while any(thread.is_alive() for thread in threads):
        peak = max(peak, _current_rss_bytes())
        _sample()
        time.sleep(0.002)
    for thread in threads:
        thread.join(timeout=5.0)
    peak = max(peak, _current_rss_bytes())
    _sample()
    after_leases = _current_rss_bytes()
    final_stats = pool_stats()
    close_pool()
    after_close = _current_rss_bytes()
    delta = max(0, peak - baseline)
    return {
        "connections": connections,
        "heavy_task_id": heavy_task_id,
        "baseline_rss_bytes": baseline,
        "peak_rss_bytes": peak,
        "after_leases_rss_bytes": after_leases,
        "after_close_rss_bytes": after_close,
        "delta_rss_bytes": delta,
        "delta_rss_mib": round(delta / (1024 * 1024), 3),
        "after_leases_delta_mib": round(
            max(0, after_leases - baseline) / (1024 * 1024), 3),
        "completed": completed,
        "errors": errors,
        "pool_limit": pool_limit,
        "peak_active_connections": peak_active,
        "max_open_connections": max_open,
        "waiters_observed": max_waiters,
        "wait_count": int(final_stats.get("wait_count", 0)),
        "acquired_total": int(final_stats.get("acquired_total", 0)),
        "unique_connections": len(connection_ids),
    }


def benchmark_read_apis(
    db_path: str | Path, *, heavy_task_id: str, heavy_workflow_id: str,
    samples: int = READ_SAMPLES, warmup: int = READ_WARMUP,
) -> dict:
    """Time read endpoints through the in-process ASGI client and size payloads."""
    if samples <= 0:
        raise ValueError("samples must be positive")
    from fastapi.testclient import TestClient

    from anvil import config, shutdown as shutdown_service

    endpoint_timings: dict[str, list[float]] = {
        label: [] for label, _ in READ_ENDPOINTS}
    endpoint_bytes: dict[str, list[int]] = {
        label: [] for label, _ in READ_ENDPOINTS}
    with tempfile.TemporaryDirectory(prefix="anvil-hist-api-") as tmp:
        tmp_dir = Path(tmp)
        copy_path = _copy_db(db_path, tmp_dir / "api.db")
        isolated = tmp_dir / "isolated-data"
        isolated.mkdir(parents=True, exist_ok=True)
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
                shutdown_service.reset_shutdown()
                from anvil.main import create_app
                app = create_app({
                    "db_url": f"sqlite+aiosqlite:///{copy_path}",
                    "test_auth": True,
                })
                with TestClient(app) as client:
                    def _hit(label: str, template: str, *,
                             record: bool) -> None:
                        path = template.format(
                            task_id=heavy_task_id,
                            workflow_id=heavy_workflow_id)
                        started = time.perf_counter()
                        response = client.get(path)
                        elapsed_ms = (
                            time.perf_counter() - started) * 1000.0
                        if response.status_code != 200:
                            raise RuntimeError(
                                f"GET {path} returned {response.status_code}: "
                                f"{response.text[:200]}")
                        if record:
                            endpoint_timings[label].append(elapsed_ms)
                            endpoint_bytes[label].append(len(response.content))

                    for _ in range(warmup):
                        for label, template in READ_ENDPOINTS:
                            _hit(label, template, record=False)
                    for _ in range(samples):
                        for label, template in READ_ENDPOINTS:
                            _hit(label, template, record=True)
        finally:
            _remove_owned(copy_path)
            shutdown_service.reset_shutdown()

    overall = [value for values in endpoint_timings.values()
               for value in values]
    return {
        "endpoints": {
            label: {
                **_summarize(endpoint_timings[label]),
                "bytes_max": max(endpoint_bytes[label] or [0]),
                "bytes_min": min(endpoint_bytes[label] or [0]),
            }
            for label, _ in READ_ENDPOINTS
        },
        "overall": _summarize(overall),
        "max_bytes": max(
            (max(values) for values in endpoint_bytes.values() if values),
            default=0),
    }


# ---------------------------------------------------------------------------
# Gate / report
# ---------------------------------------------------------------------------

def gate_values(report: dict) -> dict[str, float]:
    if "gate_values" in report:
        return {str(k): float(v) for k, v in report["gate_values"].items()}
    root = report.get("metrics") or report
    return {
        "read_response_bytes_max": float(
            root["read_apis"]["max_bytes"]),
        "read_api_p95_ms": float(
            root["read_apis"]["overall"]["p95_ms"]),
        "timeline_sql_count": float(
            root["read_sql_counts"]["timeline"]),
        "scheduler_tick_p95_ms": float(
            root["scheduler_tick"]["tick"]["p95_ms"]),
        "queued_run_repumps_per_tick": float(
            root["scheduler_tick"]["queued_runs"]["repumps_per_tick"]),
        "connection_rss_delta_mib": float(
            root["connection_memory"]["delta_rss_mib"]),
    }


def evaluate_gate(report: dict,
                  budgets: dict[str, float] | None = None) -> dict[str, bool]:
    values = gate_values(report)
    limits = BUDGETS if budgets is None else budgets
    return {
        name: values.get(name, float("inf")) <= float(budget)
        for name, budget in limits.items()
    }


def run_benchmarks(
    db_path: str | Path | None = None, *,
    workdir: str | Path | None = None,
    read_samples: int = READ_SAMPLES,
    read_warmup: int = READ_WARMUP,
    tick_samples: int = TICK_SAMPLES,
    tick_warmup: int = TICK_WARMUP,
    ticks_per_sample: int = TICKS_PER_SAMPLE,
    memory_connections: int = MEM_CONNECTIONS,
) -> dict:
    """Build the fixed historical fixture and return the JSON report."""
    owned = False
    if db_path is None or workdir is not None:
        if workdir is None:
            tmp = tempfile.TemporaryDirectory(prefix="anvil-hist-perf-")
            workdir_path = Path(tmp.name)
            owned = True
        else:
            tmp = None
            workdir_path = Path(workdir)
            workdir_path.mkdir(parents=True, exist_ok=True)
        db_path = workdir_path / "historical-perf.db"
    else:
        tmp = None
        workdir_path = None
        db_path = Path(db_path)
    if workdir is not None or owned:
        _remove_db_files(Path(db_path))
    try:
        fixture = build_historical_fixture(db_path)
        heavy_task_id = fixture["heavy_task_ids"][0]
        heavy_workflow_id = fixture["heavy_workflow_ids"][0]
        sql_counts = benchmark_read_sql_counts(
            db_path, heavy_task_id=heavy_task_id,
            sample_task_id=fixture["sample_task_id"])
        tick = benchmark_scheduler_tick(
            db_path, queued_run_ids=fixture["queued_run_ids"],
            samples=tick_samples, warmup=tick_warmup,
            ticks_per_sample=ticks_per_sample)
        memory = benchmark_connection_memory(
            db_path, heavy_task_id=heavy_task_id,
            connections=memory_connections)
        read_apis = benchmark_read_apis(
            db_path, heavy_task_id=heavy_task_id,
            heavy_workflow_id=heavy_workflow_id,
            samples=read_samples, warmup=read_warmup)
        metrics = {
            "read_apis": read_apis,
            "read_sql_counts": sql_counts,
            "scheduler_tick": tick,
            "queued_runs": tick["queued_runs"],
            "connection_memory": memory,
        }
        report = {
            "meta": {
                "generated_at": time.strftime(
                    "%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "python": platform.python_version(),
                "platform": platform.platform(),
                "fixture": {
                    **fixture["fixture"],
                    "digest": fixture["digest"],
                    "counts": fixture["counts"],
                    "heavy_task_ids": fixture["heavy_task_ids"],
                    "queued_run_ids": fixture["queued_run_ids"],
                },
                "read_samples": read_samples,
                "read_warmup": read_warmup,
                "tick_samples": tick_samples,
                "tick_warmup": tick_warmup,
                "ticks_per_sample": ticks_per_sample,
                "memory_connections": memory_connections,
                "clock": "fixed 2026-01-01T00:00:00+00:00 fixture timestamps",
                "cache_state": "single warm connection for SQL; fresh DB copy per tick sample",
            },
            "metrics": metrics,
            "budgets": dict(BUDGETS),
            "budget_rationale": dict(BUDGET_RATIONALE),
        }
        report["gate_values"] = gate_values(report)
        report["gate"] = evaluate_gate(report)
        return report
    finally:
        if owned:
            tmp.cleanup()


def verify_fixture(**fixture_kwargs) -> dict:
    """Build the fixture twice in a temp dir and compare digests/counts."""
    with tempfile.TemporaryDirectory(prefix="anvil-hist-verify-") as tmp:
        root = Path(tmp)
        first = build_historical_fixture(root / "first.db", **fixture_kwargs)
        second = build_historical_fixture(root / "second.db", **fixture_kwargs)
        deterministic = (
            first["digest"] == second["digest"]
            and first["counts"] == second["counts"]
        )
        return {
            "deterministic": deterministic,
            "first_digest": first["digest"],
            "second_digest": second["digest"],
            "digest": first["digest"],
            "counts": first["counts"],
            "fixture": first["fixture"],
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Historical-data performance fixture and opt-in gate.")
    parser.add_argument("--output", type=Path,
                        help="write the JSON report here (default: stdout)")
    parser.add_argument("--workdir", type=Path,
                        help="build/run under this directory")
    parser.add_argument("--samples", type=int, default=READ_SAMPLES,
                        help=f"read API samples (default {READ_SAMPLES})")
    parser.add_argument("--warmup", type=int, default=READ_WARMUP,
                        help=f"read API warmup (default {READ_WARMUP})")
    parser.add_argument("--tick-samples", type=int, default=TICK_SAMPLES,
                        help=f"scheduler tick samples (default {TICK_SAMPLES})")
    parser.add_argument("--ticks-per-sample", type=int,
                        default=TICKS_PER_SAMPLE,
                        help=f"ticks per copy (default {TICKS_PER_SAMPLE})")
    parser.add_argument("--connections", type=int, default=MEM_CONNECTIONS,
                        help=f"memory probe connections (default {MEM_CONNECTIONS})")
    parser.add_argument("--verify-fixture", action="store_true",
                        help="build the fixture twice and check determinism")
    parser.add_argument("--mem-probe", type=Path,
                        help="internal: run the concurrent-connection RSS probe")
    parser.add_argument("--heavy-task", default="",
                        help="internal: heavy task id for the memory probe")
    args = parser.parse_args(argv)

    if args.mem_probe is not None:
        print(json.dumps(_run_mem_probe(
            str(args.mem_probe), connections=args.connections,
            heavy_task_id=args.heavy_task), sort_keys=True))
        return 0
    if args.verify_fixture:
        result = verify_fixture()
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result["deterministic"] else 1

    report = run_benchmarks(
        read_samples=args.samples, read_warmup=args.warmup,
        tick_samples=args.tick_samples, ticks_per_sample=args.ticks_per_sample,
        memory_connections=args.connections, workdir=args.workdir)
    encoded = json.dumps(report, indent=2, sort_keys=True)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded + "\n", encoding="utf-8")
        print(f"wrote historical perf report: {args.output}")
    else:
        print(encoded)
    failed = [name for name, ok in report["gate"].items() if not ok]
    if failed:
        print(f"gate failed: {', '.join(failed)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
