"""Read-only runtime reconciliation report (#42)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from anvil.db import connect
from anvil.services import reconcile

OLD = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()


def _seed(conn) -> None:
    conn.execute(
        "INSERT INTO sessions (token, role_slug, created_at, expires_at) "
        "VALUES ('tok-old','worker',?,?)", (OLD, OLD))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
        "VALUES ('R1','worker','T1','running',?)", (OLD,))
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES ('W1','T1','{}','running',?,?)",
        (OLD, OLD))
    conn.execute(
        "INSERT INTO role_task_sessions (role_slug, task_key, session_id, "
        "runtime_id, status, created_at, updated_at, slice_key) "
        "VALUES ('worker','T1::slice::A','s1','rt-missing','idle',?,?,'A')",
        (OLD, OLD))
    conn.execute(
        "INSERT INTO role_task_sessions (role_slug, task_key, session_id, "
        "runtime_id, status, created_at, updated_at, slice_id) "
        "VALUES ('worker','T1::slice::B','s2','rt-disabled','idle',?,?,'S2')",
        (OLD, OLD))
    conn.execute(
        "INSERT INTO runtimes (id, display_name, executable_path, enabled) "
        "VALUES ('rt-disabled','Off','/bin/false',0)")
    conn.commit()


def test_report_finds_all_reconciliation_issues(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed(conn)
        before = {
            "sessions": conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0],
            "runs": conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0],
            "workflows": conn.execute("SELECT COUNT(*) FROM workflows").fetchone()[0],
            "sessions_slots": conn.execute(
                "SELECT COUNT(*) FROM role_task_sessions").fetchone()[0],
        }
        result = reconcile.report(conn)
        assert result["counts"] == {
            "expired_role_tokens": 1,
            "stale_runs": 1,
            "stale_workflows": 1,
            "missing_or_disabled_runtimes": 2,
            "legacy_context_slots": 1,
        }
        assert result["ok"] is False
        assert result["expired_role_tokens"][0]["role_slug"] == "worker"
        assert result["stale_runs"][0]["run_id"] == "R1"
        assert result["stale_workflows"][0]["workflow_id"] == "W1"
        assert {r["runtime_id"] for r in result["missing_or_disabled_runtimes"]} == {
            "rt-missing", "rt-disabled"}
        after = {
            "sessions": conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0],
            "runs": conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0],
            "workflows": conn.execute("SELECT COUNT(*) FROM workflows").fetchone()[0],
            "sessions_slots": conn.execute(
                "SELECT COUNT(*) FROM role_task_sessions").fetchone()[0],
        }
        assert after == before
    finally:
        conn.close()


def test_clean_database_reports_ok(tmp_path):
    conn = connect(str(tmp_path / "clean.db"))
    try:
        result = reconcile.report(conn)
        assert result["ok"] is True
        assert all(v == 0 for v in result["counts"].values())
    finally:
        conn.close()
