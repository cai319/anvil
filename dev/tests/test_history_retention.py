"""#452: History Retention and orphan cleanup.

Deterministic tests for the retention deep module:

* expired-only pruning of events/audit/leases/lesson_retrieval_events,
  including task_id-NULL global events, with idempotent repeated runs;
* ADR-0020 lesson consolidation audit/rollback data, active task facts and
  domain-required audits are exempt;
* terminal-run LangGraph checkpoints/writes are reclaimed by retention and
  task deletion; active runs and immutable Published Snapshots are untouched;
* expired/orphan task workspaces, run homes, role logs, sandbox remnants and
  backups are cleaned with active/busy safety; startup orphan cleanup is
  idempotent;
* SQLite space maintenance (incremental auto-vacuum + optimize) and query-plan
  indexes are present; the fixed historical fixture shrinks after pruning and
  task/workflow reads still work.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from anvil import config, db
from anvil.db import connect, open_conn
from anvil.services import tasks as tasks_service
from anvil.util import now_iso

from tests.graph.conftest import make_env  # noqa: E402

pytest.importorskip("anvil.graph")


NOW = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
OLD = (NOW - timedelta(days=120)).isoformat()
RECENT = (NOW - timedelta(days=1)).isoformat()


def _conn(tmp_path: Path) -> sqlite3.Connection:
    return connect(str(tmp_path / "history.db"))


def _seed_task(conn: sqlite3.Connection, tid: str, status: str) -> None:
    conn.execute(
        "INSERT INTO tasks (id, title, status, created_at, updated_at) "
        "VALUES (?,?,?,?,?)",
        (tid, f"task {tid}", status, OLD, OLD),
    )


def _seed_run(
    conn: sqlite3.Connection,
    run_id: str,
    *,
    task_id: str | None = None,
    role: str = "dev",
    status: str = "completed",
    started_at: str = OLD,
    ended_at: str | None = OLD,
    log_path: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at, ended_at, "
        "log_path) VALUES (?,?,?,?,?,?,?)",
        (run_id, role, task_id, status, started_at, ended_at, log_path),
    )


def _event(
    conn: sqlite3.Connection,
    *,
    ts: str,
    event_type: str = "test.event",
    task_id: str | None = None,
    run_id: str | None = None,
    source: str | None = None,
    source_id: int | None = None,
    payload: dict | None = None,
) -> int:
    cur = conn.execute(
        "INSERT INTO events (ts, event_type, task_id, run_id, source, source_id, "
        "payload_json) VALUES (?,?,?,?,?,?,?)",
        (ts, event_type, task_id, run_id, source, source_id,
         json.dumps(payload or {})),
    )
    return int(cur.lastrowid)


def _audit(
    conn: sqlite3.Connection,
    *,
    created_at: str,
    action: str = "test.action",
    task_id: str | None = None,
    payload: dict | None = None,
) -> int:
    cur = conn.execute(
        "INSERT INTO audit (role_slug, task_id, action, payload_json, created_at) "
        "VALUES ('dev',?,?,?,?)",
        (task_id, action, json.dumps(payload or {}), created_at),
    )
    return int(cur.lastrowid)


def _lease(
    conn: sqlite3.Connection,
    lid: str,
    *,
    status: str = "released",
    acquired_at: str = OLD,
    expires_at: str | None = OLD,
) -> None:
    conn.execute(
        "INSERT INTO leases (id, resource_type, resource_key, holder_type, holder, "
        "fence, status, acquired_at, renewed_at, expires_at, meta_json) "
        "VALUES (?, 'path', ?, 'role', 'dev', 1, ?, ?, ?, ?, '{}')",
        (lid, lid, status, acquired_at, acquired_at, expires_at),
    )


def test_prune_deletes_only_expired_rows_including_global_events_and_is_idempotent(
        tmp_path, monkeypatch):
    from anvil.services import history_retention

    monkeypatch.setattr(config, "HISTORY_EVENT_RETENTION_DAYS", 30)
    monkeypatch.setattr(config, "HISTORY_AUDIT_RETENTION_DAYS", 30)
    monkeypatch.setattr(config, "HISTORY_LEASE_RETENTION_DAYS", 30)
    monkeypatch.setattr(config, "LESSON_RETRIEVAL_EVENT_RETENTION_DAYS", 30)

    conn = _conn(tmp_path)
    try:
        _seed_task(conn, "T-ACTIVE", "in_progress")
        _seed_task(conn, "T-DONE", "done")
        _seed_run(conn, "R-ACTIVE", task_id="T-ACTIVE", status="running",
                  ended_at=None)
        _seed_run(conn, "R-DONE", task_id="T-DONE", status="completed")

        old_global = _event(conn, ts=OLD)
        old_done = _event(conn, ts=OLD, task_id="T-DONE")
        old_active = _event(conn, ts=OLD, task_id="T-ACTIVE")
        old_active_run = _event(conn, ts=OLD, run_id="R-ACTIVE")
        fresh_global = _event(conn, ts=RECENT)
        old_audit_global = _audit(conn, created_at=OLD)
        old_audit_done = _audit(conn, created_at=OLD, task_id="T-DONE")
        old_audit_active = _audit(conn, created_at=OLD, task_id="T-ACTIVE")
        fresh_audit = _audit(conn, created_at=RECENT)

        _lease(conn, "L-ACTIVE", status="active")
        _lease(conn, "L-RELEASED", status="released")
        _lease(conn, "L-EXPIRED", status="expired")
        _lease(conn, "L-FRESH", status="released", acquired_at=RECENT,
               expires_at=RECENT)

        conn.execute(
            "INSERT INTO lesson_retrieval_events (lesson_id, task_id, mode, "
            "created_at) VALUES ('L1', NULL, 'shadow', ?), ('L2', 'T-ACTIVE', "
            "'shadow', ?), ('L3', NULL, 'shadow', ?)",
            (OLD, OLD, RECENT),
        )
        conn.commit()

        first = history_retention.prune(conn, now=NOW)

        assert first["events"] == 2  # old global + terminal task
        assert first["audit"] == 2  # old global + terminal task
        assert first["leases"] == 2
        assert first["lesson_retrieval_events"] == 2

        event_ids = {r["id"] for r in conn.execute("SELECT id FROM events")}
        assert old_global not in event_ids and old_done not in event_ids
        assert old_active in event_ids and old_active_run in event_ids
        assert fresh_global in event_ids
        audit_ids = {r["id"] for r in conn.execute("SELECT id FROM audit")}
        assert old_audit_global not in audit_ids
        assert old_audit_done not in audit_ids
        assert old_audit_active in audit_ids and fresh_audit in audit_ids
        lease_ids = {r["id"] for r in conn.execute("SELECT id FROM leases")}
        assert lease_ids == {"L-ACTIVE", "L-FRESH"}
        lesson_ids = {r["lesson_id"] for r in conn.execute(
            "SELECT lesson_id FROM lesson_retrieval_events")}
        assert lesson_ids == {"L3"}

        second = history_retention.prune(conn, now=NOW)
        assert second["events"] == 0
        assert second["audit"] == 0
        assert second["leases"] == 0
        assert second["lesson_retrieval_events"] == 0
        assert {r["id"] for r in conn.execute("SELECT id FROM events")} == event_ids
        assert {r["id"] for r in conn.execute("SELECT id FROM audit")} == audit_ids
        assert {r["id"] for r in conn.execute("SELECT id FROM leases")} == lease_ids
    finally:
        conn.close()


def test_prune_exempts_adr0020_consolidation_rollback_and_domain_audits(
        tmp_path, monkeypatch):
    from anvil.services import history_retention, lesson_consolidation

    monkeypatch.setattr(config, "HISTORY_AUDIT_RETENTION_DAYS", 30)
    monkeypatch.setattr(config, "HISTORY_EVENT_RETENTION_DAYS", 30)
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_REVERT_WINDOW_SECONDS",
                        365 * 24 * 3600)

    conn = _conn(tmp_path)
    try:
        # Old consolidation supersede audit + mirrored event must survive so
        # ADR-0020 rollback can still read merged_from/timestamp.
        canonical_payload = {
            "decision": "supersede",
            "candidate_ids": ["L-CANON"],
            "supersede_ids": ["L-OLD"],
            "merged_from": ["L-OLD"],
            "repo": "repo-a",
            "outcome": "superseded",
            "mode": "enforce",
        }
        consolidation_id = _audit(
            conn, created_at=OLD, action="lesson.consolidation",
            payload=canonical_payload)
        mirrored = _event(
            conn, ts=OLD, event_type="audit.lesson.consolidation",
            source="audit", source_id=consolidation_id,
            payload=canonical_payload)
        delete_tombstone = _audit(
            conn, created_at=OLD, action="delete", task_id="T-GONE",
            payload={"title": "deleted"})
        delete_event = _event(
            conn, ts=OLD, event_type="audit.delete", source="audit",
            source_id=delete_tombstone)
        snapshot_gc = _audit(conn, created_at=OLD, action="role.snapshot_gc")
        generic_old = _audit(conn, created_at=OLD, action="custom.old")
        generic_event = _event(conn, ts=OLD)
        rollback_event = _event(
            conn, ts=OLD, event_type="audit.lesson.consolidation",
            payload={"decision": "rollback", "canonical_id": "L-CANON"})

        conn.execute(
            "INSERT INTO lessons (id, content, tags_json, repo, status, lifecycle, "
            "created_at, approved_at) VALUES (?,?,?,?,?,?,?,?)",
            ("L-OLD", "old body", "[]", "repo-a", "approved", "superseded",
             OLD, OLD),
        )
        conn.execute(
            "INSERT INTO lessons (id, content, tags_json, repo, status, lifecycle, "
            "created_at, approved_at) VALUES (?,?,?,?,?,?,?,?)",
            ("L-CANON", "canonical body", "[]", "repo-a", "approved", "active",
             OLD, OLD),
        )
        conn.commit()

        # The protected rows are old enough that a naive retention would drop them.
        first = history_retention.prune(conn, now=NOW)
        assert first["audit"] == 1  # only generic_old was pruned
        assert first["events"] == 1  # only generic_event

        audit_ids = {r["id"] for r in conn.execute("SELECT id FROM audit")}
        event_ids = {r["id"] for r in conn.execute("SELECT id FROM events")}
        for protected in (consolidation_id, delete_tombstone, snapshot_gc):
            assert protected in audit_ids
        for protected in (mirrored, delete_event, rollback_event):
            assert protected in event_ids
        assert generic_old not in audit_ids
        assert generic_event not in event_ids

        # ADR-0020 rollback readback still resolves the supersede audit.
        found = lesson_consolidation._latest_supersede_audit(conn, "L-CANON")
        assert found is not None
        merged, stamp = found
        assert merged == ["L-OLD"]
        assert stamp == OLD
        assert conn.execute(
            "SELECT COUNT(*) FROM lessons").fetchone()[0] == 2
    finally:
        conn.close()


def _graph_db(path: Path) -> sqlite3.Connection:
    from anvil.graph import get_checkpointer
    saver = get_checkpointer(str(path))
    return saver.conn


def _seed_checkpoint(
    conn: sqlite3.Connection, thread_id: str, *, checkpoint_id: str = "cp-1",
    payload: bytes = b'{"state":1}',
) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO checkpoints (thread_id, checkpoint_ns, "
        "checkpoint_id, parent_checkpoint_id, type, checkpoint, metadata) "
        "VALUES (?, '', ?, NULL, 'json', ?, ?)",
        (thread_id, checkpoint_id, payload, b"{}"),
    )
    conn.execute(
        "INSERT OR REPLACE INTO writes (thread_id, checkpoint_ns, "
        "checkpoint_id, task_id, task_path, idx, channel, type, value) "
        "VALUES (?, '', ?, 'task-1', '', 0, 'channel', 'json', ?)",
        (thread_id, checkpoint_id, payload),
    )


def test_prune_cleans_terminal_run_checkpoints_and_task_delete_cleans_threads(
        tmp_path, monkeypatch):
    from anvil.services import daemon as daemon_service
    from anvil.services import history_retention

    monkeypatch.setattr(daemon_service, "get_manager", lambda: None)
    graph_path = tmp_path / "history-graph.db"
    g = _graph_db(graph_path)
    try:
        for thread in ("R-OLD", "R-ACTIVE", "R-FRESH", "R-ORPHAN"):
            _seed_checkpoint(g, thread)
            _seed_checkpoint(g, thread, checkpoint_id="cp-2", payload=b"x" * 64)
        g.commit()
    finally:
        g.close()

    conn = _conn(tmp_path)
    try:
        _seed_run(conn, "R-OLD", status="completed", ended_at=OLD)
        _seed_run(conn, "R-ACTIVE", status="running", ended_at=None)
        _seed_run(conn, "R-FRESH", status="completed", ended_at=RECENT)
        conn.commit()

        first = history_retention.prune(conn, now=NOW)
        assert first["checkpoints"] == 4  # 2 R-OLD + 2 orphan
        assert first["writes"] == 4
        second = history_retention.prune(conn, now=NOW)
        assert second["checkpoints"] == 0
        assert second["writes"] == 0

        g = sqlite3.connect(str(graph_path))
        try:
            threads = {r[0] for r in g.execute(
                "SELECT DISTINCT thread_id FROM checkpoints")}
            write_threads = {r[0] for r in g.execute(
                "SELECT DISTINCT thread_id FROM writes")}
        finally:
            g.close()
        assert threads == {"R-ACTIVE", "R-FRESH"}
        assert write_threads == {"R-ACTIVE", "R-FRESH"}

        # Task deletion immediately drops the deleted task's run threads.
        task = tasks_service.create(conn, id="T-DEL", title="delete me")
        _seed_run(conn, "R-DEL-1", task_id=task["id"], status="completed")
        _seed_run(conn, "R-DEL-2", task_id=task["id"], status="running",
                  ended_at=None)
        conn.commit()
        g = sqlite3.connect(str(graph_path))
        try:
            _seed_checkpoint(g, "R-DEL-1")
            _seed_checkpoint(g, "R-DEL-2")
            g.commit()
        finally:
            g.close()
        assert tasks_service.delete(
            conn, task["id"], force=True, role="human") is True
        g = sqlite3.connect(str(graph_path))
        try:
            threads = {r[0] for r in g.execute(
                "SELECT DISTINCT thread_id FROM checkpoints")}
            write_threads = {r[0] for r in g.execute(
                "SELECT DISTINCT thread_id FROM writes")}
        finally:
            g.close()
        assert threads == {"R-ACTIVE", "R-FRESH"}
        assert write_threads == {"R-ACTIVE", "R-FRESH"}
    finally:
        conn.close()


def test_prune_keeps_immutable_published_snapshots_and_removes_only_run_homes(
        tmp_path, monkeypatch):
    from anvil.services import history_retention, role_space, roles
    from anvil.services import runs as runs_service

    monkeypatch.setattr(config, "ROLE_RSI_STRATEGY_PUBLISHING", True)
    monkeypatch.setattr(config, "ROLE_SNAPSHOT_PINNING_ENABLED", True)

    conn = _conn(tmp_path)
    try:
        roles.create(
            conn, slug="alpha", display_name="alpha",
            definition={"runtime": {"id": "claude-code"}})
        home = config.AGENTS_DIR / "alpha"
        home.mkdir(parents=True, exist_ok=True)
        (home / "instruction.md").write_text(
            "<!-- ANVIL:CHARTER:BEGIN -->\n身份 alpha\n"
            "<!-- ANVIL:CHARTER:END -->\n", encoding="utf-8")
        (home / "PRINCIPLES.md").write_text("准则 v1\n", encoding="utf-8")
        published = role_space.publish(conn, "alpha", actor="human")
        version_dir = role_space.version_dir("alpha", published["version"])
        assert version_dir.is_dir()

        run = runs_service.create_run(conn, "alpha", None, prompt="hello")
        run_home = role_space.run_home_for_row(conn, run)
        assert run_home is not None and run_home.is_dir()
        runs_service.set_status(
            conn, run["id"], "completed", ended_at=OLD,
            from_statuses=("created",))

        result = history_retention.prune(conn, now=NOW)
        assert run["id"] in result["removed"]["run_homes"]
        assert not run_home.exists()

        # ADR-0021: published snapshot storage and its DB pointer stay intact.
        assert version_dir.is_dir()
        assert role_space.verify_version(
            conn, "alpha", published["version"])["ok"] is True
        assert role_space.publish_status(conn, "alpha")["published"]["version"] == \
            published["version"]
        # The disposable home can still be re-materialized from the snapshot.
        assert role_space.run_home_for_row(
            conn, runs_service.get_run(conn, run["id"])) is not None
    finally:
        conn.close()


def _touch_old(path: Path, days: int = 120) -> None:
    ts = (NOW - timedelta(days=days)).timestamp()
    os.utime(path, (ts, ts))


def test_prune_cleans_workspaces_run_homes_logs_sandbox_backups_with_busy_safety(
        tmp_path, monkeypatch):
    from anvil.services import history_retention, sandbox

    data = tmp_path / "data"
    agents = data / "agents"
    workspaces = data / "task-workspaces"
    jobs_dir = data / "sandbox" / "jobs"
    instances_dir = data / "sandbox" / "instances"
    backups = data / "backups"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", agents)
    monkeypatch.setattr(config, "TASK_WORKSPACES_DIR", workspaces)
    monkeypatch.setattr(config, "SANDBOX_JOBS_DIR", jobs_dir)
    monkeypatch.setattr(config, "SANDBOX_INSTANCES_DIR", instances_dir)
    monkeypatch.setattr(config, "TASK_WORKSPACE_RETENTION_DAYS", 30)
    monkeypatch.setattr(config, "ROLE_RUN_HOME_RETENTION_HOURS", 24)
    monkeypatch.setattr(config, "ROLE_LOG_RETENTION_DAYS", 30)
    monkeypatch.setattr(config, "SANDBOX_JOB_RETENTION_DAYS", 30)
    monkeypatch.setattr(config, "SANDBOX_INSTANCE_RETENTION_DAYS", 30)
    monkeypatch.setattr(config, "BACKUP_KEEP_DAYS", 7)

    conn = _conn(tmp_path)
    try:
        _seed_task(conn, "T-ACTIVE", "in_progress")
        _seed_task(conn, "T-ARCHIVED", "done")
        _seed_task(conn, "T-BUSY", "done")
        active_log = agents / "dev" / "logs" / "run-R-ACTIVE.log"
        old_log = agents / "dev" / "logs" / "run-R-OLD.log"
        fresh_log = agents / "dev" / "logs" / "run-R-FRESH.log"
        for p in (active_log, old_log, fresh_log):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("log\n", encoding="utf-8")
        _seed_run(conn, "R-ACTIVE", task_id="T-ACTIVE", status="running",
                  ended_at=None, log_path=str(active_log))
        _seed_run(conn, "R-OLD", task_id="T-ARCHIVED", status="completed",
                  ended_at=OLD, log_path=str(old_log))
        _seed_run(conn, "R-FRESH", task_id="T-ACTIVE", status="completed",
                  ended_at=RECENT, log_path=str(fresh_log))

        # Orphan run log (no run row).
        orphan_log = agents / "dev" / "logs" / "run-R-GONE.log"
        orphan_log.write_text("orphan\n", encoding="utf-8")
        # Old idle role-session log expires; busy role's log is protected.
        idle_session_log = agents / "idle-role" / "logs" / "role-session.log"
        idle_session_log.parent.mkdir(parents=True, exist_ok=True)
        idle_session_log.write_text("idle\n", encoding="utf-8")
        _touch_old(idle_session_log)
        busy_session_log = agents / "busy-role" / "logs" / "role-session.log"
        busy_session_log.parent.mkdir(parents=True, exist_ok=True)
        busy_session_log.write_text("busy\n", encoding="utf-8")
        _touch_old(busy_session_log)
        now_text = now_iso()
        conn.execute(
            "INSERT INTO role_sessions (role_slug, session_id, status, updated_at) "
            "VALUES ('busy-role', 'sid', 'busy', ?)", (now_text,))

        # Published role snapshot content must never be touched.
        published_dir = agents / "dev" / ".anvil" / "space-versions" / "v1"
        published_dir.mkdir(parents=True, exist_ok=True)
        (published_dir / "manifest.json").write_text("{}", encoding="utf-8")

        # Task workspaces: archived old removed, busy archived kept, active kept,
        # unregistered orphan dir removed, slot-referenced orphan kept.
        from anvil.services import task_workspace
        archived_ws = task_workspace.ensure(conn, "T-ARCHIVED", create_dir=True)
        task_workspace.archive(conn, "T-ARCHIVED")
        busy_ws = task_workspace.ensure(conn, "T-BUSY", create_dir=True)
        task_workspace.archive(conn, "T-BUSY")
        active_ws = task_workspace.ensure(conn, "T-ACTIVE", create_dir=True)
        conn.execute(
            "UPDATE task_workspaces SET updated_at=? WHERE task_id IN "
            "('T-ARCHIVED','T-BUSY')", (OLD,))
        conn.execute(
            "INSERT INTO role_task_sessions (role_slug, task_key, session_id, "
            "status, created_at, updated_at) VALUES ('dev','T-BUSY','s', 'busy', ?, ?)",
            (now_text, now_text))
        orphan_ws = workspaces / "orphan-task"
        (orphan_ws / "work").mkdir(parents=True)
        (orphan_ws / "work" / "a.txt").write_text("x", encoding="utf-8")
        busy_orphan_ws = workspaces / "busy-orphan"
        (busy_orphan_ws / "work").mkdir(parents=True)
        conn.execute(
            "INSERT INTO role_task_sessions (role_slug, task_key, workspace_path, "
            "session_id, status, created_at, updated_at) VALUES "
            "('dev','busy-orphan',?,'s','busy',?,?)",
            (str(busy_orphan_ws), now_text, now_text))
        active_orphan_ws = workspaces / "active-orphan"
        (active_orphan_ws / ".anvil").mkdir(parents=True)
        (active_orphan_ws / ".anvil" / "workspace.json").write_text(
            json.dumps({"task_id": "T-ACTIVE"}), encoding="utf-8")
        _touch_old(active_orphan_ws)

        # Run homes: terminal old removed, active kept, orphan removed, fresh kept.
        home_root = agents / "dev" / ".anvil" / "run-homes"
        old_home = home_root / "R-OLD"
        active_home = home_root / "R-ACTIVE"
        orphan_home = home_root / "R-ORPHAN"
        fresh_home = home_root / "R-FRESH"
        for home in (old_home, active_home, orphan_home, fresh_home):
            home.mkdir(parents=True, exist_ok=True)
            (home / "instruction.md").write_text("x", encoding="utf-8")

        # Sandbox jobs/instances: expired removed, active kept, orphans removed.
        for job_id, status, finished in (
                ("job-old", "succeeded", OLD),
                ("job-active", "running", None)):
            conn.execute(
                "INSERT INTO sandbox_jobs (id, kind, created_by, spec_json, "
                "spec_hash, status, created_at, finished_at, updated_at) "
                "VALUES (?, 'check', 'human', '{}', 'h', ?, ?, ?, ?)",
                (job_id, status, OLD, finished, OLD))
            (jobs_dir / job_id).mkdir(parents=True)
            (jobs_dir / job_id / "marker").write_text("x", encoding="utf-8")
        orphan_job = jobs_dir / "job-orphan"
        orphan_job.mkdir(parents=True)
        (orphan_job / "marker").write_text("x", encoding="utf-8")
        old_instance_dir = instances_dir / "dev" / "inst-old"
        old_instance_dir.mkdir(parents=True)
        conn.execute(
            "INSERT INTO sandbox_instances (id, scope_kind, scope_id, role_slug, "
            "backend, status, root_dir, created_at, updated_at, ended_at) "
            "VALUES ('inst-old','run','r','dev','host','exited',?,?,?,?)",
            (str(old_instance_dir), OLD, OLD, OLD))
        active_instance_dir = instances_dir / "dev" / "inst-active"
        active_instance_dir.mkdir(parents=True)
        conn.execute(
            "INSERT INTO sandbox_instances (id, scope_kind, scope_id, role_slug, "
            "backend, status, root_dir, created_at, updated_at) "
            "VALUES ('inst-active','run','r','dev','host','running',?,?,?)",
            (str(active_instance_dir), now_text, now_text))
        orphan_instance_dir = instances_dir / "dev" / "inst-orphan"
        orphan_instance_dir.mkdir(parents=True)

        # Backups: old removed, fresh kept.
        backups.mkdir(parents=True)
        old_backup = backups / "anvil-20250101.db"
        old_backup.write_text("old", encoding="utf-8")
        _touch_old(old_backup)
        fresh_backup = backups / "anvil-20260601.db"
        fresh_backup.write_text("fresh", encoding="utf-8")
        conn.commit()

        result = history_retention.prune(conn, now=NOW)

        # Expired archived workspace removed; busy/active/orphan-safety intact.
        assert not Path(archived_ws["path"]).exists()
        assert Path(busy_ws["path"]).exists()
        assert Path(active_ws["path"]).exists()
        assert not orphan_ws.exists()
        assert busy_orphan_ws.exists()
        assert active_orphan_ws.exists()
        assert result["task_workspaces"] == 2
        assert result["orphan_task_workspaces"] == 1

        # Run homes.
        assert not old_home.exists()
        assert active_home.exists()
        assert not orphan_home.exists()
        assert fresh_home.exists()
        assert result["run_homes"] == 2
        assert result["orphan_run_homes"] == 1

        # Logs: old terminal + orphan + idle old session log removed; active/
        # fresh/busy logs kept.
        assert not old_log.exists()
        assert active_log.exists()
        assert fresh_log.exists()
        assert not orphan_log.exists()
        assert not idle_session_log.exists()
        assert busy_session_log.exists()
        assert result["role_logs"] == 3
        assert result["orphan_role_logs"] == 1

        # Sandbox.
        assert not (jobs_dir / "job-old").exists()
        assert (jobs_dir / "job-active").exists()
        assert not orphan_job.exists()
        assert not old_instance_dir.exists()
        assert active_instance_dir.exists()
        assert not orphan_instance_dir.exists()
        assert result["sandbox_jobs"] == 2
        assert result["sandbox_instances"] == 2
        assert result["orphan_sandbox_jobs"] == 1
        assert result["orphan_sandbox_instances"] == 1

        # Backups and published snapshot content.
        assert not old_backup.exists()
        assert fresh_backup.exists()
        assert result["backups"] == 1
        assert (published_dir / "manifest.json").exists()

        # Second run is idempotent: nothing further removed.
        second = history_retention.prune(conn, now=NOW)
        for key in ("task_workspaces", "run_homes", "role_logs",
                    "sandbox_jobs", "sandbox_instances", "backups",
                    "events", "audit", "leases", "lesson_retrieval_events"):
            assert second[key] == 0, key
        assert Path(busy_ws["path"]).exists()
        assert active_log.exists()
        assert busy_session_log.exists()
        assert fresh_backup.exists()
        assert active_instance_dir.exists()
    finally:
        conn.close()


def test_startup_orphan_cleanup_is_idempotent_and_wired_into_create_app(
        tmp_path):
    from anvil.main import create_app
    from anvil.services import history_retention, role_space

    workspaces = Path(config.task_workspaces_root())
    orphan_ws = workspaces / "startup-orphan"
    (orphan_ws / "work").mkdir(parents=True)
    orphan_home = (
        Path(config.AGENTS_DIR) / "dev" / role_space.RUN_HOMES_DIRNAME
        / "startup-run-orphan")
    orphan_home.mkdir(parents=True)
    orphan_log = Path(config.AGENTS_DIR) / "dev" / "logs" / "run-startup-gone.log"
    orphan_log.parent.mkdir(parents=True, exist_ok=True)
    orphan_log.write_text("orphan\n", encoding="utf-8")
    orphan_job = Path(config.SANDBOX_JOBS_DIR) / "startup-job-orphan"
    orphan_job.mkdir(parents=True)

    db_path = tmp_path / "startup.db"
    app = create_app(
        {"db_url": f"sqlite+aiosqlite:///{db_path}", "test_auth": True})

    assert not orphan_ws.exists()
    assert not orphan_home.exists()
    assert not orphan_log.exists()
    assert not orphan_job.exists()
    assert app.state.db_path == str(db_path)

    conn = open_conn(str(db_path))
    try:
        second = history_retention.cleanup_orphans(conn)
        assert second["task_workspaces"] == 0
        assert second["run_homes"] == 0
        assert second["role_logs"] == 0
        assert second["sandbox_jobs"] == 0
        assert second["checkpoints"] == 0
        assert second["writes"] == 0
    finally:
        conn.close()


def test_scheduler_runs_history_retention_phase(tmp_path, monkeypatch):
    from anvil.scheduler import PHASE_INTERVALS, Scheduler

    monkeypatch.setattr(config, "HISTORY_EVENT_RETENTION_DAYS", 30)
    monkeypatch.setattr(config, "HISTORY_AUDIT_RETENTION_DAYS", 30)
    monkeypatch.setattr(config, "HISTORY_RETENTION_INTERVAL_SECONDS", 3600)
    assert "maintenance.history_retention" in PHASE_INTERVALS

    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    try:
        old = (datetime.now(timezone.utc) - timedelta(days=200)).isoformat()
        conn.execute(
            "INSERT INTO events (ts, event_type) VALUES (?, 'test.old')",
            (old,))
        conn.execute(
            "INSERT INTO audit (role_slug, task_id, action, payload_json, "
            "created_at) VALUES ('dev', NULL, 'test.old', '{}', ?)", (old,))
        conn.commit()
    finally:
        conn.close()

    sched = Scheduler(env["db_path"], env["orch"])
    sched.tick_once()

    assert "maintenance.history_retention" in sched.last_phase_timings_ms
    conn = open_conn(env["db_path"])
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM events WHERE event_type='test.old'"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM audit WHERE action='test.old'"
        ).fetchone()[0] == 0
    finally:
        conn.close()


RETENTION_INDEXES = {
    "idx_events_ts": ("events", ("ts",)),
    "idx_audit_created_at": ("audit", ("created_at",)),
    "idx_audit_action_created": ("audit", ("action", "created_at")),
    "idx_runs_status_ended": ("runs", ("status", "ended_at")),
    "idx_runs_status_started": ("runs", ("status", "started_at")),
}


def _index_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' AND name=?",
        (name,)).fetchone() is not None


def _index_columns(conn: sqlite3.Connection, name: str) -> tuple[str, ...]:
    return tuple(r["name"] for r in conn.execute(f"PRAGMA index_info({name})"))


def _plan(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[str]:
    return [r["detail"] for r in conn.execute(
        "EXPLAIN QUERY PLAN " + sql, params)]


def _assert_uses_index(plan: list[str], index: str, table: str) -> None:
    assert any(
        line.startswith("SEARCH") and index in line for line in plan
    ), f"expected SEARCH using {index}; plan={plan}"
    assert not any(
        line.startswith("SCAN ") and table in line for line in plan
    ), f"expected no full scan of {table}; plan={plan}"


def test_retention_indexes_exist_on_fresh_and_existing_v5_databases(tmp_path):
    path = tmp_path / "idx.db"
    conn = connect(str(path))
    try:
        assert int(conn.execute("PRAGMA auto_vacuum").fetchone()[0]) == 2
        for name, (table, columns) in RETENTION_INDEXES.items():
            assert _index_exists(conn, name), name
            assert _index_columns(conn, name) == columns, name
        version = db.schema_version(conn)
        for name in RETENTION_INDEXES:
            conn.execute(f"DROP INDEX IF EXISTS {name}")
        conn.commit()
    finally:
        conn.close()

    backups_before = list((tmp_path / "backups").glob("anvil-pre-upgrade-*.db"))
    conn = connect(str(path))
    try:
        assert db.schema_version(conn) == version
        for name, (_, columns) in RETENTION_INDEXES.items():
            assert _index_exists(conn, name), name
            assert _index_columns(conn, name) == columns, name
    finally:
        conn.close()
    assert list((tmp_path / "backups").glob("anvil-pre-upgrade-*.db")) == backups_before


def test_retention_query_plans_use_indexes_not_full_scans(tmp_path):
    conn = _conn(tmp_path)
    try:
        _seed_task(conn, "T1", "done")
        for i in range(400):
            ts = f"2026-01-{1 + (i % 28):02d}T{i % 24:02d}:00:00+00:00"
            _event(conn, ts=ts, task_id="T1")
            _audit(conn, created_at=ts, task_id="T1")
            terminal = i < 20
            _seed_run(
                conn, f"R-{i}", task_id="T1",
                status="completed" if terminal else "running",
                started_at=ts, ended_at=ts if terminal else None)
            _lease(conn, f"L-{i}", status=("released", "expired", "active")[i % 3],
                   acquired_at=ts, expires_at=ts)
            conn.execute(
                "INSERT INTO lesson_retrieval_events (lesson_id, mode, created_at) "
                "VALUES (?, 'shadow', ?)", (f"L-{i}", ts))
        conn.commit()
        conn.execute("ANALYZE")
        conn.commit()

        cutoff = "2026-02-01T00:00:00+00:00"
        _assert_uses_index(
            _plan(conn, "DELETE FROM events WHERE ts < ?", (cutoff,)),
            "idx_events_ts", "events")
        _assert_uses_index(
            _plan(conn, "DELETE FROM audit WHERE created_at < ?", (cutoff,)),
            "idx_audit_created_at", "audit")
        _assert_uses_index(
            _plan(conn,
                  "SELECT COUNT(*) FROM audit WHERE action=? AND created_at < ?",
                  ("lesson.consolidation", cutoff)),
            "idx_audit_action_created", "audit")
        _assert_uses_index(
            _plan(conn,
                  "SELECT id FROM runs WHERE status IN "
                  "('completed','failed','abandoned') AND ended_at IS NOT NULL "
                  "AND ended_at < ?", (cutoff,)),
            "idx_runs_status_ended", "runs")
        _assert_uses_index(
            _plan(conn,
                  "SELECT id FROM runs WHERE status=? "
                  "ORDER BY started_at DESC LIMIT 5", ("running",)),
            "idx_runs_status_started", "runs")
        _assert_uses_index(
            _plan(conn,
                  "DELETE FROM leases WHERE status IN ('released','expired') "
                  "AND expires_at IS NOT NULL AND expires_at < ?",
                  (cutoff,)),
            "idx_leases_expiry", "leases")
        _assert_uses_index(
            _plan(conn,
                  "DELETE FROM lesson_retrieval_events WHERE created_at < ?",
                  (cutoff,)),
            "idx_lesson_retrieval_events_created", "lesson_retrieval_events")
    finally:
        conn.close()


def _file_bytes(path: Path) -> int:
    total = 0
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(f"{path}{suffix}")
        if candidate.is_file():
            total += candidate.stat().st_size
    return total


def _tree_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(
        p.stat().st_size for p in path.rglob("*") if p.is_file())


def test_prune_vacuums_and_optimizes_sqlite_and_shrinks_database(tmp_path,
                                                                 monkeypatch):
    from anvil.services import history_retention

    monkeypatch.setattr(config, "HISTORY_EVENT_RETENTION_DAYS", 30)
    monkeypatch.setattr(config, "HISTORY_AUDIT_RETENTION_DAYS", 30)
    monkeypatch.setattr(config, "HISTORY_RETENTION_VACUUM_ENABLED", True)
    monkeypatch.setattr(config, "HISTORY_RETENTION_ANALYZE_ENABLED", True)

    path = tmp_path / "space.db"
    conn = connect(str(path))
    try:
        _seed_task(conn, "T-ACTIVE", "in_progress")
        payload = {"blob": "x" * 3000}
        for i in range(500):
            _event(conn, ts=OLD, payload=payload)
            _audit(conn, created_at=OLD, payload=payload)
        # Active task facts stay and keep the database non-empty.
        _event(conn, ts=OLD, task_id="T-ACTIVE", payload={"small": 1})
        conn.execute(
            "INSERT INTO lesson_retrieval_events (lesson_id, query, mode, "
            "created_at) VALUES ('L1', ?, 'shadow', ?)",
            ("q" * 2000, OLD))
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        before = _file_bytes(path)

        result = history_retention.prune(conn, now=NOW)
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        after = _file_bytes(path)

        assert result["events"] == 500
        assert result["audit"] == 500
        assert result["lesson_retrieval_events"] == 1
        db_space = result["space"]["database"]
        assert db_space["vacuumed"] is True
        assert db_space["optimized"] is True
        assert int(conn.execute("PRAGMA auto_vacuum").fetchone()[0]) == 2
        assert before > 0
        assert after < before, f"database did not shrink: {before} -> {after}"
        assert conn.execute(
            "SELECT COUNT(*) FROM events WHERE task_id='T-ACTIVE'"
        ).fetchone()[0] == 1
    finally:
        conn.close()


def test_prune_shrinks_fixed_historical_fixture_and_keeps_reads_working(
        tmp_path, monkeypatch):
    import sys
    from anvil.services import history_retention, workflow as wf_service

    dev_root = Path(__file__).resolve().parents[1]
    if str(dev_root) not in sys.path:
        sys.path.insert(0, str(dev_root))
    from scripts.benchmarks import historical_perf as hist

    data = tmp_path / "fixture-data"
    agents = data / "agents"
    workspaces = data / "task-workspaces"
    graph_path = tmp_path / "history-fixture-graph.db"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", agents)
    monkeypatch.setattr(config, "TASK_WORKSPACES_DIR", workspaces)
    monkeypatch.setattr(config, "SANDBOX_JOBS_DIR", data / "sandbox" / "jobs")
    monkeypatch.setattr(config, "SANDBOX_INSTANCES_DIR",
                        data / "sandbox" / "instances")
    monkeypatch.setattr(config, "HISTORY_EVENT_RETENTION_DAYS", 90)
    monkeypatch.setattr(config, "HISTORY_AUDIT_RETENTION_DAYS", 180)
    monkeypatch.setattr(config, "HISTORY_LEASE_RETENTION_DAYS", 30)
    monkeypatch.setattr(config, "LESSON_RETRIEVAL_EVENT_RETENTION_DAYS", 30)
    monkeypatch.setattr(config, "RUN_CHECKPOINT_RETENTION_DAYS", 30)
    monkeypatch.setattr(config, "TASK_WORKSPACE_RETENTION_DAYS", 30)
    monkeypatch.setattr(config, "ROLE_RUN_HOME_RETENTION_HOURS", 24)
    monkeypatch.setattr(config, "ROLE_LOG_RETENTION_DAYS", 30)
    monkeypatch.setattr(config, "BACKUP_KEEP_DAYS", 7)

    fixture = hist.build_historical_fixture(tmp_path / "history-fixture.db")
    db_path = Path(fixture["db_path"])
    conn = connect(str(db_path))
    try:
        fixture_now = datetime(2026, 12, 15, tzinfo=timezone.utc)
        old_iso = (fixture_now - timedelta(days=400)).isoformat()
        # Extra fixed global/temp artifacts so size deltas are measurable.
        big = {"blob": "z" * 2000}
        for i in range(150):
            _event(conn, ts=old_iso, payload=big)
            _audit(conn, created_at=old_iso, payload=big)
        conn.commit()

        active_task = conn.execute(
            "SELECT id FROM tasks WHERE status='in_review' LIMIT 1"
        ).fetchone()["id"]
        assert conn.execute(
            "SELECT COUNT(*) FROM events WHERE task_id=? AND ts < ?",
            (active_task, fixture_now.isoformat())).fetchone()[0] > 0
        assert conn.execute(
            "SELECT COUNT(*) FROM audit WHERE task_id=?",
            (active_task,)).fetchone()[0] > 0

        # Graph checkpoint fixture: old terminal runs + one active queued run.
        terminal_runs = [r["id"] for r in conn.execute(
            "SELECT id FROM runs WHERE status IN "
            "('completed','failed','abandoned') AND ended_at IS NOT NULL "
            "ORDER BY id LIMIT 60")]
        active_run = conn.execute(
            "SELECT id FROM runs WHERE status NOT IN "
            "('completed','failed','abandoned') ORDER BY id LIMIT 1"
        ).fetchone()["id"]
        g = _graph_db(graph_path)
        try:
            for run_id in terminal_runs:
                _seed_checkpoint(g, run_id, checkpoint_id="cp-1",
                                 payload=b"c" * 4096)
                _seed_checkpoint(g, run_id, checkpoint_id="cp-2",
                                 payload=b"d" * 4096)
            _seed_checkpoint(g, active_run, checkpoint_id="cp-1",
                             payload=b"a" * 4096)
            g.commit()
        finally:
            g.close()

        # Temp directory fixture: expired/orphan workspaces, run homes, logs,
        # sandbox job, and backups.
        old_ts = (fixture_now - timedelta(days=120)).timestamp()
        orphan_ws = workspaces / "orphan-fixed"
        (orphan_ws / "work").mkdir(parents=True)
        (orphan_ws / "work" / "blob.bin").write_bytes(b"w" * 4096)
        home_root = agents / "hist-role-00" / ".anvil" / "run-homes"
        for run_id in terminal_runs[:5]:
            home = home_root / run_id
            home.mkdir(parents=True)
            (home / "file.txt").write_bytes(b"h" * 4096)
        log_dir = agents / "hist-role-00" / "logs"
        log_dir.mkdir(parents=True)
        (log_dir / f"run-{terminal_runs[0]}.log").write_bytes(b"l" * 4096)
        (log_dir / "run-orphan-fixed.log").write_bytes(b"o" * 4096)
        (log_dir / "role-session.log").write_bytes(b"s" * 4096)
        os.utime(log_dir / "role-session.log", (old_ts, old_ts))
        job_dir = data / "sandbox" / "jobs" / "fixed-orphan-job"
        job_dir.mkdir(parents=True)
        (job_dir / "blob.bin").write_bytes(b"j" * 4096)
        backups = data / "backups"
        backups.mkdir(parents=True)
        old_backup = backups / "anvil-old.db"
        old_backup.write_bytes(b"b" * 8192)
        os.utime(old_backup, (old_ts, old_ts))

        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        db_before = _file_bytes(db_path)
        graph_before = _file_bytes(graph_path)
        temp_before = _tree_bytes(data)

        result = history_retention.prune(conn, now=fixture_now)
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        db_after = _file_bytes(db_path)
        graph_after = _file_bytes(graph_path)
        temp_after = _tree_bytes(data)

        assert result["events"] >= 150
        assert result["audit"] >= 150
        assert result["checkpoints"] >= len(terminal_runs) * 2
        assert result["writes"] >= len(terminal_runs) * 2
        assert not (home_root / terminal_runs[0]).exists()
        assert not (log_dir / f"run-{terminal_runs[0]}.log").exists()
        assert not orphan_ws.exists()
        assert not job_dir.exists()
        assert not old_backup.exists()

        assert graph_after < graph_before, (
            f"graph db did not shrink: {graph_before} -> {graph_after}")
        assert temp_after < temp_before, (
            f"temp dirs did not shrink: {temp_before} -> {temp_after}")
        assert db_after < db_before, (
            f"fixture db did not shrink: {db_before} -> {db_after}")

        # Active task facts remain and reads still work after pruning.
        assert conn.execute(
            "SELECT COUNT(*) FROM audit WHERE task_id=?",
            (active_task,)).fetchone()[0] > 0
        assert conn.execute(
            "SELECT COUNT(*) FROM events WHERE task_id=?",
            (active_task,)).fetchone()[0] > 0
        assert tasks_service.get(conn, active_task) is not None
        assert len(tasks_service.list_all(conn)) >= 1
        wf = wf_service.get_workflow(conn, fixture["sample_workflow_id"])
        assert wf["id"] == fixture["sample_workflow_id"]
        assert conn.execute(
            "SELECT COUNT(*) FROM mention_deliveries"
        ).fetchone()[0] > 0
        g = sqlite3.connect(str(graph_path))
        try:
            threads = {r[0] for r in g.execute(
                "SELECT DISTINCT thread_id FROM checkpoints")}
        finally:
            g.close()
        assert active_run in threads
    finally:
        conn.close()


def test_in_memory_prune_never_touches_shared_graph_database(
        tmp_path, monkeypatch):
    """An in-memory main DB cannot prove checkpoint orphans; leave graph file alone."""
    from anvil.services import history_retention

    graph_path = tmp_path / "anvil-graph.db"
    g = _graph_db(graph_path)
    try:
        _seed_checkpoint(g, "R-UNRELATED")
        g.commit()
    finally:
        g.close()
    monkeypatch.setattr(config, "GRAPH_DB_PATH", graph_path)

    conn = connect(":memory:")
    try:
        result = history_retention.prune(conn, now=NOW)
        assert result["checkpoints"] == 0
        assert result["writes"] == 0
    finally:
        conn.close()
    g = sqlite3.connect(str(graph_path))
    try:
        threads = {r[0] for r in g.execute(
            "SELECT DISTINCT thread_id FROM checkpoints")}
    finally:
        g.close()
    assert threads == {"R-UNRELATED"}


def test_prune_cleans_terminal_run_deliveries_and_background_jobs(tmp_path,
                                                                  monkeypatch):
    from anvil.services import history_retention

    monkeypatch.setattr(config, "HISTORY_DELIVERY_RETENTION_DAYS", 30)
    monkeypatch.setattr(config, "HISTORY_BACKGROUND_JOB_RETENTION_DAYS", 30)
    conn = _conn(tmp_path)
    try:
        # run_deliveries: delivered/dropped terminal rows expire; fresh and
        # active queued/delivering rows are never touched.
        deliveries = [
            ("R-DEL-OLD", "delivered", None, OLD, OLD),
            ("R-DROP-OLD", "dropped", None, OLD, OLD),
            ("R-DEL-FRESH", "delivered", None, RECENT, RECENT),
            ("R-QUEUED-OLD", "queued", None, OLD, OLD),
            ("R-DELIVERING-OLD", "delivering", None, OLD, OLD),
        ]
        for run_id, status, drafted, enqueued, updated in deliveries:
            conn.execute(
                "INSERT INTO run_deliveries (run_id, role_slug, task_id, "
                "status, enqueued_at, delivered_at, dropped_reason, updated_at) "
                "VALUES (?, 'dev', NULL, ?, ?, ?, ?, ?)",
                (run_id, status, enqueued,
                 updated if status == "delivered" else None,
                 "reason" if status == "dropped" else None,
                 updated))

        # background_jobs: terminal old rows expire; active/fresh rows stay.
        jobs = [
            ("job-succeeded-old", "succeeded", OLD, OLD),
            ("job-failed-old", "failed", OLD, OLD),
            ("job-timeout-old", "timed_out", OLD, OLD),
            ("job-canceled-old", "canceled", OLD, OLD),
            ("job-succeeded-fresh", "succeeded", RECENT, RECENT),
            ("job-queued-old", "queued", None, OLD),
            ("job-running-old", "running", None, OLD),
        ]
        for job_id, status, finished, updated in jobs:
            conn.execute(
                "INSERT INTO background_jobs (id, kind, status, payload_json, "
                "attempts, max_attempts, created_at, finished_at, updated_at) "
                "VALUES (?, 'role.generate', ?, '{}', 1, 1, ?, ?, ?)",
                (job_id, status, OLD, finished, updated))
        conn.commit()

        first = history_retention.prune(conn, now=NOW)
        assert first["run_deliveries"] == 2
        assert first["background_jobs"] == 4

        delivery_status = {
            r["run_id"]: r["status"] for r in conn.execute(
                "SELECT run_id, status FROM run_deliveries")}
        assert delivery_status == {
            "R-DEL-FRESH": "delivered",
            "R-QUEUED-OLD": "queued",
            "R-DELIVERING-OLD": "delivering",
        }
        job_ids = {r["id"] for r in conn.execute(
            "SELECT id FROM background_jobs")}
        assert job_ids == {
            "job-succeeded-fresh", "job-queued-old", "job-running-old"}

        second = history_retention.prune(conn, now=NOW)
        assert second["run_deliveries"] == 0
        assert second["background_jobs"] == 0
    finally:
        conn.close()


def test_history_retention_enabled_flag_disables_prune_and_orphan_cleanup(
        tmp_path, monkeypatch):
    from anvil.services import history_retention

    monkeypatch.setattr(config, "HISTORY_RETENTION_ENABLED", False)
    data = tmp_path / "data"
    workspaces = data / "task-workspaces"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "TASK_WORKSPACES_DIR", workspaces)
    monkeypatch.setattr(config, "TASK_WORKSPACE_ENABLED", True)
    monkeypatch.setattr(config, "TASK_WORKSPACE_CLEANUP_ENABLED", True)
    monkeypatch.setattr(config, "HISTORY_EVENT_RETENTION_DAYS", 30)

    conn = _conn(tmp_path)
    try:
        _seed_task(conn, "T-DONE", "done")
        _event(conn, ts=OLD, task_id="T-DONE")
        orphan = workspaces / "flag-orphan"
        (orphan / "work").mkdir(parents=True)
        conn.commit()

        pruned = history_retention.prune(conn, now=NOW)
        assert pruned["events"] == 0
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1
        cleaned = history_retention.cleanup_orphans(conn, now=NOW)
        assert cleaned["task_workspaces"] == 0
        assert orphan.exists()
    finally:
        conn.close()


def test_prune_respects_vacuum_and_analyze_rollback_flags(tmp_path, monkeypatch):
    from anvil.services import history_retention

    monkeypatch.setattr(config, "HISTORY_EVENT_RETENTION_DAYS", 30)
    monkeypatch.setattr(config, "HISTORY_RETENTION_VACUUM_ENABLED", False)
    monkeypatch.setattr(config, "HISTORY_RETENTION_ANALYZE_ENABLED", False)
    conn = _conn(tmp_path)
    try:
        _seed_task(conn, "T-DONE", "done")
        _event(conn, ts=OLD, task_id="T-DONE")
        conn.commit()
        result = history_retention.prune(conn, now=NOW)
        assert result["events"] == 1
        space = result["space"]["database"]
        assert space["vacuumed"] is False
        assert space["optimized"] is False
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
    finally:
        conn.close()


def test_prune_skips_blocking_full_vacuum_for_legacy_auto_vacuum(
        tmp_path, monkeypatch):
    """A legacy auto_vacuum=0 DB must not trigger an online full VACUUM.

    Windows logs showed a first-retention pass taking 37s (full VACUUM +
    WAL truncate) while the 8-connection pool timed out for 10s. Runtime
    maintenance stays online-safe; offline compaction is a separate step.
    """
    from anvil.services import history_retention

    monkeypatch.setattr(config, "HISTORY_EVENT_RETENTION_DAYS", 30)
    monkeypatch.setattr(config, "HISTORY_RETENTION_VACUUM_ENABLED", True)
    monkeypatch.setattr(config, "HISTORY_RETENTION_ANALYZE_ENABLED", False)
    conn = _conn(tmp_path)
    try:
        conn.execute("PRAGMA auto_vacuum=0").fetchall()
        conn.execute("VACUUM").fetchall()
        assert int(conn.execute("PRAGMA auto_vacuum").fetchone()[0]) == 0
        _seed_task(conn, "T-DONE", "done")
        _event(conn, ts=OLD, task_id="T-DONE")
        conn.commit()
        result = history_retention.prune(conn, now=NOW)
        space = result["space"]["database"]
        assert result["events"] == 1
        assert space["vacuumed"] is False
        assert space["vacuum_skipped"] == "offline_compaction_required"
        assert int(conn.execute("PRAGMA auto_vacuum").fetchone()[0]) == 0
    finally:
        conn.close()


def test_prune_commits_main_db_before_graph_cleanup_so_writers_proceed(
        tmp_path, monkeypatch):
    """The main DB write lock is released before slow graph/filesystem work."""
    from anvil.services import history_retention

    monkeypatch.setattr(config, "HISTORY_EVENT_RETENTION_DAYS", 30)
    monkeypatch.setattr(config, "HISTORY_RETENTION_VACUUM_ENABLED", False)
    monkeypatch.setattr(config, "HISTORY_RETENTION_ANALYZE_ENABLED", False)
    path = tmp_path / "history.db"
    sqlite3.connect(str(tmp_path / "history-graph.db")).close()
    conn = _conn(tmp_path)
    other_wrote = {"ok": False, "err": None}

    def slow_graph_delete(*_args, **_kwargs):
        other = sqlite3.connect(str(path), timeout=0.2)
        try:
            other.execute("PRAGMA busy_timeout=200")
            other.execute(
                "UPDATE settings SET updated_at=updated_at "
                "WHERE key='schema.version'")
            other.commit()
            other_wrote["ok"] = True
        except Exception as exc:
            other_wrote["err"] = repr(exc)
        finally:
            other.close()
        return {"checkpoints": 0, "writes": 0, "checkpoint_blobs": 0}, {}

    monkeypatch.setattr(
        history_retention, "_delete_graph_threads", slow_graph_delete)
    try:
        _seed_task(conn, "T-DONE", "done")
        _event(conn, ts=OLD, task_id="T-DONE")
        conn.commit()
        result = history_retention.prune(conn, now=NOW)
        assert result["events"] == 1
        assert other_wrote["ok"] is True, other_wrote
    finally:
        conn.close()
