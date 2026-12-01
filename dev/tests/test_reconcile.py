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


def _seed_run(conn, run_id: str, status: str, *,
              suspend_kind: str | None = None) -> None:
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at, suspend_kind) "
        "VALUES (?, 'worker', 'T1', ?, ?, ?)",
        (run_id, status, OLD, suspend_kind))
    conn.commit()


def _status(conn, run_id: str) -> str:
    return conn.execute(
        "SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()[0]


def test_report_excludes_waiting_human_suspended_runs(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_run(conn, "R-running", "running")
        _seed_run(conn, "R-waiting", "suspended", suspend_kind="waiting_human")
        _seed_run(conn, "R-idle", "suspended", suspend_kind="idle")

        result = reconcile.report(conn)

        assert {r["run_id"] for r in result["stale_runs"]} == {
            "R-idle", "R-running"}
        assert result["counts"]["stale_runs"] == 2
    finally:
        conn.close()


def test_repair_skips_run_completed_after_report(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_run(conn, "R1", "running")
        snapshot = reconcile.report(conn)
        assert snapshot["counts"]["stale_runs"] == 1

        # 报告之后 run 完成：修复必须重读并跳过，绝不能覆盖为 abandoned。
        conn.execute(
            "UPDATE runs SET status='completed', ended_at=? WHERE id='R1'", (OLD,))
        conn.commit()

        result = reconcile.repair(conn, "stale_runs", snapshot=snapshot)

        assert result["changed"] == 0
        assert _status(conn, "R1") == "completed"
    finally:
        conn.close()


def test_repair_skips_run_that_became_waiting_human_after_report(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_run(conn, "R1", "running")
        snapshot = reconcile.report(conn)

        # 报告之后 run 挂起等待人工：状态已变化，且等待人工的行不得被放弃。
        conn.execute(
            "UPDATE runs SET status='suspended', suspend_kind='waiting_human' "
            "WHERE id='R1'")
        conn.commit()

        result = reconcile.repair(conn, "stale_runs", snapshot=snapshot)

        assert result["changed"] == 0
        assert _status(conn, "R1") == "suspended"
    finally:
        conn.close()


def test_repair_excludes_waiting_human_by_default(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_run(conn, "R-waiting", "suspended", suspend_kind="waiting_human")

        result = reconcile.repair(conn, "stale_runs")

        assert result["changed"] == 0
        assert _status(conn, "R-waiting") == "suspended"
    finally:
        conn.close()


def test_repair_abandons_waiting_human_with_explicit_confirmation(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_run(conn, "R-waiting", "suspended", suspend_kind="waiting_human")

        result = reconcile.repair(
            conn, "stale_runs", confirm_run_ids=["R-waiting"])

        assert result["changed"] == 1
        assert _status(conn, "R-waiting") == "abandoned"
    finally:
        conn.close()
