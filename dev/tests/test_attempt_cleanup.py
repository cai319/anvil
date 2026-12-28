"""A failed export must not silently start a second writer."""
import json
from unittest.mock import Mock

import pytest

from anvil import config
from anvil.db import connect
from anvil.scheduler import Scheduler
from anvil.services import attempt_cleanup, durable_recovery, workflow
from anvil.services.daemon import DaemonManager
from anvil.util import now_iso


@pytest.mark.parametrize("failure", ["step_stalled", "platform_timeout", "lease_expired"])
@pytest.mark.parametrize("outcome", [None, "completed", "failed", "unknown", "other", "partial"])
def test_unconfirmed_cleanup(tmp_path, monkeypatch, failure, outcome):
    path = str(tmp_path / "test.db")
    if outcome in ("completed", "failed"):
        monkeypatch.setattr(config, "TECHNICAL_FAILURE_FRESH_CONTEXT", False)
    monkeypatch.setattr(config, "STEP_IDLE_NUDGE_SECONDS", 0)
    monkeypatch.setattr(config, "STEP_MAX_NUDGES", 3)
    monkeypatch.setattr(config, "STEP_WAKE_BUDGET", 6)
    monkeypatch.setattr(config, "AUTO_RECOVER_ENABLED", True)
    monkeypatch.setattr(config, "AUTO_RECOVER_MAX_ATTEMPTS", 2)
    conn = connect(path)
    now = now_iso()
    conn.execute("INSERT INTO tasks (id,title,status,created_at,updated_at) "
                 "VALUES ('T','export','in_progress',?,?)", (now, now))
    conn.commit()
    wid = workflow.create_workflow(conn, "T", {"steps": [
        {"id": "S", "title": "export", "role": "dev"}]})["id"]
    conn.execute("INSERT INTO runs (id,role_slug,task_id,status,started_at) "
                 "VALUES ('R','dev','T','running',?)", (now,))
    conn.execute("UPDATE workflow_steps SET status='running',run_id='R',started_at=? "
                 "WHERE workflow_id=?", (now, wid))
    conn.commit()
    mgr = DaemonManager(path, rss_budget_mib=0)
    role = mgr._role("dev")
    role.current_run_id, role.current_task_id = "R", "T"
    proc = role.proc = Mock(pid=1234567)
    proc.poll.return_value = None
    proc.wait.return_value = 0
    monkeypatch.setattr(mgr, "_role_rss_bytes", lambda *a, **kw: 0)

    def stream():
        start = {"type": "system", "subtype": "task_started",
                 "task_type": "local_bash", "task_id": "export"}
        yield json.dumps(start).encode()
        yield json.dumps(start).encode()
        if outcome == "partial":
            yield json.dumps(dict(start, task_id="second")).encode()
        yield b'{"type":"result","is_error":false}'
        assert role.current_run_id is None
        if outcome:
            yield json.dumps({"type": "system", "subtype": "task_notification",
                              "task_id": "other" if outcome == "other" else "export",
                              "status": "unknown" if outcome == "unknown" else
                              "failed" if outcome == "failed" else "completed"}).encode()
        role.proc = None

    proc.stdout = stream()
    mgr._reader_loop(role)
    assert role.proc is None
    conn.close()
    conn = connect(path)
    try:
        if failure == "step_stalled":
            conn.execute("UPDATE workflow_steps SET nudge_count=3 WHERE workflow_id=?", (wid,))
            conn.commit()
            scheduler = Scheduler(path, Mock())
            monkeypatch.setattr(scheduler, "_get_daemon", lambda: mgr)
            scheduler._nudge_stalled(conn)
        else:
            workflow.fail_step(conn, wid, "S", "export interrupted", failure,
                               failure_class=failure, daemon=mgr)
        step = workflow.get_workflow(conn, wid)["steps"][0]
        if outcome in ("completed", "failed"):
            assert step["status"] == "pending"
            assert step["failure_reason"] == failure
            return
        assert step["status"] == "failed"
        assert step["failure_reason"] == "cleanup_unconfirmed"
        assert step["next_retry_at"] is None
        assert step["recovery_count"] == 0
        assert failure in step["summary"]
        assert not durable_recovery.is_retryable_class(step["failure_reason"])
        assert not durable_recovery.is_retryable_class(
            step["failure_reason"], suspend_kind="system_restart")
        workflow.fail_step(conn, wid, "S", "duplicate", failure, daemon=mgr)
        assert not durable_recovery.scan_failed_slices(conn)["retried"]
        assert attempt_cleanup.REVIEW in conn.execute(
            "SELECT expected_action FROM human_todos WHERE source='step_failure'").fetchone()[0]
        assert conn.execute("SELECT count(*) FROM human_todos "
                            "WHERE source='step_failure'").fetchone()[0] == 1
    finally:
        conn.close()


def test_cleanup_receipt_isolation(tmp_path):
    path = str(tmp_path / "test.db")
    conn = connect(path)
    try:
        for run in ("first", "second"):
            conn.execute("INSERT INTO runs (id,role_slug) VALUES (?, 'dev')", (run,))
        conn.commit()
        event = {"type": "system", "subtype": "task_started",
                 "task_type": "monitor", "task_id": "same"}
        done = {"type": "system", "subtype": "task_notification",
                "task_id": "same", "status": "stopped"}
        attempt_cleanup.observe(path, "reader1", "first", event)
        attempt_cleanup.observe(path, "reader2", "first", done)
        attempt_cleanup.observe(path, "reader1", "second", done)
        assert attempt_cleanup.unresolved(conn, "first")
        assert not attempt_cleanup.unresolved(conn, "second")
        attempt_cleanup.observe(path, "reader1", "second", event)
        attempt_cleanup.observe(path, "reader1", None, done)
        assert all(attempt_cleanup.unresolved(conn, run) for run in ("first", "second"))
        conn.execute("DELETE FROM runs WHERE id='first'")
        conn.commit()
        assert not attempt_cleanup.unresolved(conn, "first")
        assert attempt_cleanup.unresolved(conn, "second")
    finally:
        conn.close()
