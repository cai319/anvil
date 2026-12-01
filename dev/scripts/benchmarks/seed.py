#!/usr/bin/env python3
"""Deterministic benchmark seed database (v1.70 M0).

Builds a repeatable SQLite state file with exactly ``--runs`` runs and
``--steps`` workflow steps (defaults: 200 / 1000). The logical content is
deterministic: two builds with the same arguments yield the same
``content_digest``.

The shape is intentionally scheduler-friendly:

* tasks in ``done``/``closed``/``in_review`` do not trigger workflow advance;
* ``in_progress`` tasks have a single running final step (their run stays
  ``running`` with no native session, so monitor/nudge are side-effect free);
* every run has activities / audit / token usage rows so reads exercise the
  same tables as production.

Usage:
    cd dev
    python -m scripts.benchmarks.seed --output /tmp/anvil-bench.db --force
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from anvil.db import connect

DEFAULT_RUNS = 200
DEFAULT_STEPS = 1000
DEFAULT_SEED = 135

ROLE_COUNT = 10
BASE_TS = datetime(2026, 1, 1, tzinfo=timezone.utc)
DIGEST_TABLES = (
    "roles", "tasks", "workflows", "workflow_steps", "runs",
    "activities", "audit", "token_usage", "events",
)
COUNT_TABLES = ("tasks", "workflows", "workflow_steps", "runs")


def _ts(seconds: int) -> str:
    return (BASE_TS + timedelta(seconds=int(seconds))).isoformat()


def _role_slug(index: int) -> str:
    return f"bench-role-{index % ROLE_COUNT:02d}"


def _task_id(index: int) -> str:
    return f"bench-task-{index:04d}"


def _workflow_id(index: int) -> str:
    return f"bench-wf-{index:04d}"


def _run_id(index: int) -> str:
    return f"bench-run-{index:04d}"


def _task_kind(index: int) -> str:
    """Deterministic 200-task mix: 50% done, 20% in_progress, 10/10/10."""
    bucket = index % 10
    if bucket < 5:
        return "done"
    if bucket < 7:
        return "in_progress"
    if bucket == 7:
        return "in_review"
    if bucket == 8:
        return "todo"
    return "closed"


def _run_status(task_kind: str) -> str:
    return {
        "done": "completed",
        "closed": "abandoned",
        "in_review": "submitted",
        "in_progress": "running",
        "todo": "suspended",
    }[task_kind]


def _workflow_status(task_kind: str) -> str:
    return {
        "done": "done",
        "closed": "terminated",
        "in_review": "running",
        "in_progress": "running",
        "todo": "terminated",
    }[task_kind]


def _step_statuses(task_kind: str, step_count: int) -> list[str]:
    if step_count <= 0:
        return []
    if task_kind == "done":
        return ["approved"] * step_count
    if task_kind in ("closed", "todo"):
        return ["skipped"] * step_count
    if task_kind == "in_review":
        return ["approved"] * (step_count - 1) + ["submitted"]
    # in_progress: completed prefix + one running tail
    return ["approved"] * (step_count - 1) + ["running"]


def _step_counts(total_steps: int, task_count: int) -> list[int]:
    if task_count <= 0:
        return []
    base, remainder = divmod(total_steps, task_count)
    return [base + (1 if index < remainder else 0) for index in range(task_count)]


def _remove_db_files(path: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        try:
            Path(f"{path}{suffix}").unlink()
        except FileNotFoundError:
            pass


def _iter_role_rows() -> list[tuple]:
    rows: list[tuple] = []
    for index in range(ROLE_COUNT):
        slug = _role_slug(index)
        definition = {
            "runtime": {"id": "bench-runtime"},
            "workspace": {"home": f"agents/{slug}/", "repos": []},
            "tools": {},
            "concurrency": {"max_parallel": 1},
        }
        rows.append((
            slug,
            f"Bench Role {index}",
            None,
            None,
            f"agents/{slug}/",
            json.dumps(definition, sort_keys=True),
            _ts(0),
            _ts(0),
            1,
        ))
    return rows


def _iter_task_rows(task_count: int) -> list[tuple]:
    rows: list[tuple] = []
    for index in range(task_count):
        kind = _task_kind(index)
        role = _role_slug(index)
        todo = kind == "todo"
        rows.append((
            _task_id(index),
            f"Bench task {index:04d}",
            "feature",
            kind,
            "normal",
            "[]",
            None,
            "auto",
            "[]",
            None,
            "[]",
            None if todo else role,
            _ts(index * 60),
            _ts(index * 60 + 30),
        ))
    return rows


def _workflow_definition(task_index: int, step_count: int) -> str:
    role = _role_slug(task_index)
    steps = [
        {"id": f"S{step_no}",
         "title": f"Step {step_no} of task {task_index:04d}",
         "role": role}
        for step_no in range(1, step_count + 1)
    ]
    return json.dumps({"schema_version": 2, "steps": steps}, sort_keys=True)


def build_seed_db(db_path: str | Path, *, runs: int = DEFAULT_RUNS,
                  steps: int = DEFAULT_STEPS, seed: int = DEFAULT_SEED,
                  force: bool = False) -> dict:
    """Create (or overwrite with ``force``) a deterministic seed database."""
    if runs <= 0:
        raise ValueError("runs must be positive")
    if steps < 0:
        raise ValueError("steps must be non-negative")
    target = Path(db_path)
    if target.exists():
        if not force:
            raise FileExistsError(
                f"{target} already exists; pass force=True/--force to rebuild")
        _remove_db_files(target)
    target.parent.mkdir(parents=True, exist_ok=True)

    step_counts = _step_counts(steps, runs)
    conn = connect(str(target))
    try:
        conn.execute(
            "INSERT INTO runtimes (id, display_name, executable_path, "
            "detected_version, status, capabilities, enabled) "
            "VALUES ('bench-runtime','Bench Runtime','/bin/true',"
            "'0.0.0','ready','{}',1)")
        conn.executemany(
            "INSERT INTO roles (slug, display_name, avatar_color, avatar, "
            "home_path, definition_json, created_at, updated_at, enabled) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            _iter_role_rows())
        conn.executemany(
            "INSERT INTO tasks (id, title, type, status, priority, tags_json, "
            "repo, knowledge_mode, scope_paths_json, base_branch, "
            "acceptance_json, assignee, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            _iter_task_rows(runs))

        workflow_rows: list[tuple] = []
        step_rows: list[tuple] = []
        run_rows: list[tuple] = []
        activity_rows: list[tuple] = []
        audit_rows: list[tuple] = []
        token_rows: list[tuple] = []
        event_rows: list[tuple] = []

        for index in range(runs):
            kind = _task_kind(index)
            task_id = _task_id(index)
            workflow_id = _workflow_id(index)
            run_id = _run_id(index)
            role = _role_slug(index)
            created = index * 60
            step_count = step_counts[index]
            step_statuses = _step_statuses(kind, step_count)
            last_step_id = f"S{step_count}" if step_count else None

            workflow_rows.append((
                workflow_id,
                task_id,
                _workflow_definition(index, step_count),
                _workflow_status(kind),
                "bench-seed",
                _ts(created),
                _ts(created + 30),
                1,
                "standard",
                "default",
                None,
                _ts(created + 30) if kind == "done" else None,
                2,
            ))

            running_step_id = None
            if kind in ("in_progress", "in_review") and last_step_id:
                running_step_id = last_step_id
            for step_no, status in enumerate(step_statuses, start=1):
                step_id = f"S{step_no}"
                link_run = running_step_id == step_id
                step_rows.append((
                    workflow_id,
                    step_id,
                    f"Step {step_no} of task {index:04d}",
                    role,
                    "[]",
                    "[]",
                    status,
                    run_id if link_run else None,
                    _ts(created + step_no) if link_run else None,
                    _ts(created + step_no),
                    step_id,
                ))

            run_status = _run_status(kind)
            link_run = kind in ("done", "in_progress", "in_review")
            run_rows.append((
                run_id,
                role,
                task_id,
                run_status,
                None,
                "idle" if run_status == "suspended" else None,
                _ts(created + 5),
                _ts(created + 40) if run_status in (
                    "completed", "failed", "abandoned") else None,
                last_step_id if link_run else None,
                workflow_id if link_run else None,
                3600,
                "bench",
            ))

            activity_rows.extend([
                (task_id, role, run_id, "run",
                 json.dumps({"status": run_status}, sort_keys=True),
                 _ts(created + 8)),
                (task_id, role, run_id, "comment",
                 json.dumps({"body": f"seed activity {index}"}, sort_keys=True),
                 _ts(created + 12)),
            ])
            audit_rows.append((
                role, task_id, "bench.seed",
                json.dumps({"index": index}, sort_keys=True), _ts(created + 9)))
            token_rows.extend([
                (role, task_id, run_id, 1000 + index, 200 + index,
                 500, 100, _ts(created + 11)),
                (role, task_id, run_id, 300, 50, 0, 0, _ts(created + 13)),
            ])
            event_rows.append((
                _ts(created + 10), "bench.seed", 1, task_id,
                workflow_id if link_run else None, 1,
                last_step_id if link_run else None, run_id,
                "system", "bench-seed", "{}",
            ))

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
            "INSERT INTO runs (id, role_slug, task_id, status, "
            "native_session_id, suspend_kind, started_at, ended_at, step_id, "
            "workflow_id, timeout_seconds, origin) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            run_rows)
        conn.executemany(
            "INSERT INTO activities (task_id, role_slug, run_id, kind, "
            "payload_json, created_at) VALUES (?,?,?,?,?,?)",
            activity_rows)
        conn.executemany(
            "INSERT INTO audit (role_slug, task_id, action, payload_json, "
            "created_at) VALUES (?,?,?,?,?)",
            audit_rows)
        conn.executemany(
            "INSERT INTO token_usage (role_slug, task_id, run_id, "
            "input_tokens, output_tokens, cache_read_tokens, "
            "cache_creation_tokens, recorded_at) VALUES (?,?,?,?,?,?,?,?)",
            token_rows)
        conn.executemany(
            "INSERT INTO events (ts, event_type, schema_version, task_id, "
            "workflow_id, execution_no, step_id, run_id, actor_type, actor, "
            "payload_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            event_rows)
        conn.commit()
    finally:
        conn.close()

    return {
        "db_path": str(target),
        "seed": seed,
        "tasks": runs,
        "workflows": runs,
        "runs": runs,
        "steps": steps,
        "digest": content_digest(target),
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
            rows = conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
            payload[table] = [list(row) for row in rows]
    finally:
        conn.close()
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build a deterministic 200 runs / 1k steps benchmark DB.")
    parser.add_argument("--output", required=True, type=Path,
                        help="target SQLite file")
    parser.add_argument("--runs", type=int, default=DEFAULT_RUNS)
    parser.add_argument("--steps", type=int, default=DEFAULT_STEPS)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED,
                        help="reserved for future fuzz variation; content is "
                             "deterministic for a given size")
    parser.add_argument("--force", action="store_true",
                        help="overwrite an existing database")
    parser.add_argument("--json", action="store_true",
                        help="print the manifest as JSON")
    args = parser.parse_args(argv)

    manifest = build_seed_db(
        args.output, runs=args.runs, steps=args.steps, seed=args.seed,
        force=args.force)
    if args.json:
        print(json.dumps(manifest, indent=2, sort_keys=True))
    else:
        print(f"seed db: {manifest['db_path']}")
        print(f"runs={manifest['runs']} steps={manifest['steps']} "
              f"tasks={manifest['tasks']} workflows={manifest['workflows']}")
        print(f"digest={manifest['digest']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
