"""#445: run status no-op protection without weakening CAS/terminal semantics."""
from __future__ import annotations

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import runs as runs_service
from anvil.util import ConflictError, now_iso


class _CountingConn:
    """Delegating connection proxy that counts run UPDATEs and commits."""

    def __init__(self, conn):
        self._conn = conn
        self.updates = 0
        self.commits = 0

    def execute(self, sql, parameters=()):
        if isinstance(sql, str) and sql.lstrip().upper().startswith("UPDATE RUNS"):
            self.updates += 1
        return self._conn.execute(sql, parameters)

    def commit(self):
        self.commits += 1
        return self._conn.commit()

    def rollback(self):
        return self._conn.rollback()

    def reset(self):
        self.updates = 0
        self.commits = 0

    def __getattr__(self, name):
        return getattr(self._conn, name)


def _conn(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "agents").mkdir(parents=True)
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    conn = connect(str(tmp_path / "status.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','t','in_progress',?,?)", (now, now))
    conn.execute(
        "INSERT INTO roles (slug,display_name,home_path,definition_json,enabled,created_at,updated_at) "
        "VALUES ('dev','Dev',?,'{}',1,?,?)", (str(data / "agents" / "dev"), now, now))
    conn.commit()
    return conn


def _counts(conn, run_id: str) -> dict[str, int]:
    return {
        "events": int(conn.execute(
            "SELECT COUNT(*) FROM events WHERE run_id=? "
            "AND event_type='run.status_changed'", (run_id,)).fetchone()[0]),
        "activities": int(conn.execute(
            "SELECT COUNT(*) FROM activities WHERE run_id=? AND kind='run'",
            (run_id,)).fetchone()[0]),
        "audit": int(conn.execute(
            "SELECT COUNT(*) FROM audit WHERE payload_json LIKE ?",
            (f'%"{run_id}"%',)).fetchone()[0]),
    }


def test_repeated_same_status_and_fields_skips_update_commit_and_empty_event(
        tmp_path, monkeypatch):
    conn = _conn(tmp_path, monkeypatch)
    try:
        run = runs_service.create_run(conn, "dev", "T1", prompt="work")
        wrapped = _CountingConn(conn)
        assert runs_service.set_status(
            wrapped, run["id"], "running",
            from_statuses=("created",)) is True
        assert wrapped.updates == 1 and wrapped.commits == 1
        after_first = _counts(conn, run["id"])
        assert after_first["events"] == 1

        wrapped.reset()
        assert runs_service.set_status(
            wrapped, run["id"], "running",
            from_statuses=("running",)) is True
        assert wrapped.updates == 0
        assert wrapped.commits == 0
        assert _counts(conn, run["id"]) == after_first
    finally:
        conn.close()


def test_terminal_noop_keeps_cas_and_no_resurrection(tmp_path, monkeypatch):
    conn = _conn(tmp_path, monkeypatch)
    try:
        run = runs_service.create_run(conn, "dev", "T1", prompt="work")
        ended = "2026-01-01T00:00:00+00:00"
        assert runs_service.set_status(
            conn, run["id"], "failed", ended_at=ended,
            failure_class="agent_error", from_statuses=("created",)) is True
        baseline = _counts(conn, run["id"])
        wrapped = _CountingConn(conn)

        # Same terminal status + key fields: no UPDATE/commit/event.
        assert runs_service.set_status(
            wrapped, run["id"], "failed", ended_at=ended,
            failure_class="agent_error", from_statuses=("failed",)) is True
        assert wrapped.updates == 0 and wrapped.commits == 0
        assert _counts(conn, run["id"]) == baseline

        # CAS that excludes the current status still loses without writing.
        assert runs_service.set_status(
            wrapped, run["id"], "failed", ended_at=ended,
            failure_class="agent_error", from_statuses=("running",)) is False
        assert wrapped.updates == 0 and wrapped.commits == 0

        # Terminal runs still cannot be revived (same conflict as before).
        with pytest.raises(ConflictError):
            runs_service.set_status(wrapped, run["id"], "running")
        assert wrapped.updates == 0 and wrapped.commits == 0
        assert runs_service.get_run(conn, run["id"])["status"] == "failed"
    finally:
        conn.close()


def test_changed_key_fields_still_write_without_duplicate_status_event(
        tmp_path, monkeypatch):
    conn = _conn(tmp_path, monkeypatch)
    try:
        run = runs_service.create_run(conn, "dev", "T1", prompt="work")
        ended = "2026-01-01T00:00:00+00:00"
        assert runs_service.set_status(
            conn, run["id"], "failed", ended_at=ended,
            failure_class="agent_error", from_statuses=("created",)) is True
        baseline = _counts(conn, run["id"])
        wrapped = _CountingConn(conn)

        assert runs_service.set_status(
            wrapped, run["id"], "failed", ended_at=ended,
            failure_class="agent_error", failure_message="new detail",
            from_statuses=("failed",)) is True
        assert wrapped.updates == 1 and wrapped.commits == 1
        row = runs_service.get_run(conn, run["id"])
        assert row["failure_message"] == "new detail"
        # Status did not change, so no extra run.status_changed event.
        assert _counts(conn, run["id"]) == baseline

        wrapped.reset()
        ref = {"tail": "trace"}
        assert runs_service.set_status(
            wrapped, run["id"], "failed", ended_at=ended,
            failure_log_tail_ref=ref, from_statuses=("failed",)) is True
        assert wrapped.updates == 1 and wrapped.commits == 1
        wrapped.reset()
        assert runs_service.set_status(
            wrapped, run["id"], "failed", ended_at=ended,
            failure_log_tail_ref=ref, from_statuses=("failed",)) is True
        assert wrapped.updates == 0 and wrapped.commits == 0
    finally:
        conn.close()
