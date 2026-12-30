"""Synthetic incident replays. No production workspace, credentials or agent calls."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from anvil import config
from anvil.db import connect
from anvil.scheduler import Scheduler
from anvil.services import (
    attempt_cleanup, durable_recovery, failure_taxonomy, step_recovery, workflow,
    workflow_execution, workflow_state,
)
from anvil.util import ConflictError, now_iso

STREAM = "API Error: Stream error: error decoding response body"


@pytest.fixture
def incident(tmp_path, monkeypatch):
    path = str(tmp_path / "incident.db")
    conn = connect(path)
    monkeypatch.setattr(config, "STEP_IDLE_NUDGE_SECONDS", 120)
    monkeypatch.setattr(config, "STEP_WAKE_BUDGET", 6)
    monkeypatch.setattr(config, "STEP_MAX_NUDGES", 3)
    monkeypatch.setattr(config, "STEP_WAKE_BUDGET_ENFORCE", True)
    monkeypatch.setattr(config, "AUTO_RECOVER_ENABLED", True)
    monkeypatch.setattr(config, "AUTO_RECOVER_MAX_ATTEMPTS", 3)
    old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    conn.execute("INSERT INTO tasks(id,title,status,created_at,updated_at) "
                 "VALUES ('T','audit','in_progress',?,?)", (old, old))
    conn.commit()
    wid = workflow.create_workflow(conn, "T", {"steps": [
        {"id": "S3", "title": "check files", "role": "dev"}]})["id"]
    conn.execute("INSERT INTO runs(id,task_id,role_slug,status,started_at,"
                 "workflow_id,step_id,suspend_kind) "
                 "VALUES('R','T','dev','suspended',?,?,'S3','idle')", (old, wid))
    conn.execute("UPDATE workflow_steps SET status='running',run_id='R',started_at=? "
                 "WHERE workflow_id=?", (old, wid))
    conn.commit()
    try:
        yield conn, wid, path
    finally:
        conn.close()


def _step(conn, wid):
    return workflow.get_workflow(conn, wid)["steps"][0]


def test_c10_stream_error_uses_bounded_infrastructure_recovery(incident):
    conn, wid, _ = incident
    conn.execute("UPDATE workflow_steps SET nudge_count=3,recovery_count=1")
    conn.commit()
    workflow.fail_step(conn, wid, "S3", STREAM, failure_class="agent_exit_1")
    step = _step(conn, wid)
    assert (step["status"], step["failure_reason"]) == ("pending", "network_outage")
    assert step["recovery_count"] == 2
    assert step["next_retry_at"]
    assert not conn.execute("SELECT 1 FROM human_todos").fetchone()


def test_stream_error_requires_terminal_provider_evidence():
    classify = failure_taxonomy.classify_failure
    assert classify(1, log_tail=STREAM) == "network_outage"
    assert classify(1, log_tail=STREAM + "\nAssertionError: broken spec") == "agent_exit_1"
    assert classify(1, log_tail="Example: " + STREAM) == "agent_exit_1"
    assert classify(1, log_tail=STREAM, explicit="human_rejected") == "human_rejected"


@pytest.mark.parametrize("cause", ["lease_expired", "step_stalled", "step_wake_budget_exhausted"])
def test_stale_failure_cannot_kill_replacement(incident, cause):
    conn, wid, _ = incident
    workflow.fail_step(conn, wid, "S3", "old failure", failure_class=cause,
                       expected_run_id="previous")
    assert _step(conn, wid)["status"] == "running"
    assert conn.execute("SELECT status FROM runs WHERE id='R'").fetchone()[0] == "suspended"
    assert not conn.execute("SELECT 1 FROM human_todos").fetchone()


@pytest.mark.parametrize("source", ["write", "wake", "self_heal"])
def test_requeue_checks_binding_at_write_time(incident, monkeypatch, source):
    from anvil.services import reconcile, wake

    conn, wid, path = incident
    conn.execute("UPDATE runs SET status='completed' WHERE id='R'")
    conn.commit()
    owner, method = ((workflow_state, "transition_step") if source == "write"
                     else (step_recovery, "requeue_step"))
    original = getattr(owner, method)

    def race(*args, **kwargs):
        workflow_state.bind_step_run(conn, wid, "S3", "replacement")
        return original(*args, **kwargs)

    monkeypatch.setattr(owner, method, race)
    if source == "write":
        assert not step_recovery.requeue_step(
            conn, wid, "S3", cause=step_recovery.ORPHANED_RUN)
    elif source == "wake":
        wake.enqueue(conn, task_id="T", role_slug="dev", workflow_id=wid,
                     step_id="S3", reason="child_done", note="review")
        conn.commit()
        scheduler = Scheduler(path, Mock())
        advance = Mock()
        monkeypatch.setattr(scheduler, "_advance_workflows", advance)
        scheduler._deliver_wake_request(conn, wake.pending(conn)[0])
        advance.assert_not_called()
        assert conn.execute("SELECT status FROM wake_requests").fetchone()[0] == "skipped"
    else:
        result = reconcile._empty_self_heal_result()
        reconcile._self_heal_step_run_bindings(conn, budget=1, result=result, now=now_iso())
        assert result["repaired"] == result["failures"] == 0
    step = _step(conn, wid)
    assert (step["run_id"], step["status"]) == ("replacement", "running")


@pytest.mark.parametrize("cause", ["agent_exit_1", "network_outage", "lease_expired"])
def test_writer_fence_covers_failure_scan_and_manual_retry(incident, cause):
    conn, wid, path = incident
    event = {"type": "system", "subtype": "task_started",
             "task_id": "export", "task_type": "local_bash"}
    attempt_cleanup.observe(path, "reader", "R", event)
    workflow.fail_step(conn, wid, "S3", "interrupted", failure_class=cause)
    assert _step(conn, wid)["failure_reason"] == "cleanup_unconfirmed"
    assert not durable_recovery.scan_failed_slices(conn)["retried"]
    with pytest.raises(ConflictError, match="cleanup_unconfirmed"):
        workflow_execution.retry_step(conn, wid, "S3")
    assert _step(conn, wid)["status"] == "failed"
    assert conn.execute("SELECT state FROM human_todos").fetchone()[0] == "open"
    attempt_cleanup.observe(path, "reader", "R", dict(
        event, subtype="task_notification", status="completed"))
    workflow_execution.retry_step(conn, wid, "S3")
    assert _step(conn, wid)["status"] == "pending"


def test_probe_loss_is_bounded_and_does_not_spend_wakes(incident, monkeypatch):
    conn, wid, path = incident
    orch = Mock()
    sched = Scheduler(path, orch)
    manager = SimpleNamespace(enabled=True, background_wait_state=Mock(
        side_effect=OSError("probe unavailable")))
    monkeypatch.setattr(sched, "_get_daemon", lambda: manager)
    clock = 1.0
    monkeypatch.setattr(sched, "_monotonic", lambda: clock)
    for clock in (1.0, 2.0, 30.0):
        sched._nudge_stalled(conn)
        assert _step(conn, wid)["status"] == "running"
    clock = 3601.0
    sched._nudge_stalled(conn)
    step = _step(conn, wid)
    assert step["status"] == "failed"
    assert step["failure_reason"] == "cleanup_unconfirmed"
    assert step["nudge_count"] == 0
    orch.pump.assert_not_called()


def test_s3_old_budget_stop_requires_one_explicit_retry(incident):
    conn, wid, _ = incident
    workflow.fail_step(conn, wid, "S3", "six wake units used",
                       failure_class="step_wake_budget_exhausted")
    for _ in range(3):
        assert not durable_recovery.scan_failed_slices(conn)["retried"]
    assert _step(conn, wid)["status"] == "failed"
    assert conn.execute("SELECT count(*) FROM runs").fetchone()[0] == 1
    for _ in range(2):
        workflow_execution.retry_step(conn, wid, "S3")
    step = _step(conn, wid)
    assert (step["status"], step["run_id"], step["recovery_count"]) == ("pending", None, 0)
    assert conn.execute("SELECT count(*) FROM events WHERE event_type='step.retried'").fetchone()[0] == 1
    assert conn.execute("SELECT state FROM human_todos").fetchone()[0] == "resolved"
    prompt = workflow_execution.step_prompt(workflow.get_workflow(conn, wid), step, None)
    assert "检查点" in prompt and "复核" in prompt


def test_late_completion_needs_current_run_and_new_submission(incident, tmp_path):
    conn, wid, _ = incident
    workflow.fail_step(conn, wid, "S3", "budget", failure_class="step_wake_budget_exhausted")
    with pytest.raises(ConflictError):
        workflow.submit_step(conn, wid, "S3", "dev", "506/506", run_id="R")
    workflow_execution.retry_step(conn, wid, "S3")
    conn.execute("INSERT INTO runs(id,task_id,role_slug,status,started_at,workflow_id,step_id) "
                 "VALUES('R2','T','dev','running',?,?,'S3')", (now_iso(), wid))
    workflow_state.transition_step(conn, wid, "S3", "running", from_statuses=("pending",),
                                   fields={"run_id": "R2"})
    conn.commit()
    with pytest.raises(ConflictError, match="stale_run"):
        workflow.submit_step(conn, wid, "S3", "dev", "506/506", run_id="R")
    (tmp_path / "rowtable.md").write_text("506/506", encoding="utf-8")
    conn.execute("UPDATE runs SET worktree_path=? WHERE id='R2'", (str(tmp_path),))
    conn.commit()
    workflow.submit_step(conn, wid, "S3", "dev", "rechecked", run_id="R2",
                         evidence=[{"kind": "file", "ref": "rowtable.md"}])
    assert _step(conn, wid)["status"] == "approved"


@pytest.mark.parametrize("replaced", [False, True])
def test_c10_children_finished_at_budget_limit(incident, monkeypatch, replaced):
    from anvil.services import wake
    conn, wid, path = incident
    conn.execute("UPDATE workflow_steps SET recovery_count=2")
    conn.commit()
    stamp = now_iso()
    manager = SimpleNamespace(enabled=True, background_wait_state=lambda *_: "unconfirmed",
                              background_completion_at=lambda *_: stamp)
    orch = Mock()
    sched = Scheduler(path, orch)
    monkeypatch.setattr(sched, "_get_daemon", lambda: manager)
    sched._nudge_stalled(conn)
    sched._nudge_stalled(conn)
    assert _step(conn, wid)["status"] == "running"
    req, = wake.pending(conn)
    if replaced:
        workflow_state.bind_step_run(conn, wid, "S3", "other")
        conn.commit()
    sched._deliver_wake_request(conn, req)
    sched._deliver_wake_request(conn, req)
    assert _step(conn, wid)["nudge_count"] == 0
    if replaced:
        orch.pump.assert_not_called()
    else:
        orch.pump.assert_called_once_with(path, "R", "resume", {})
    assert not wake.pending(conn)


@pytest.mark.parametrize("origin", ["failure", "orphaned_completed"])
def test_missing_receipt_requires_explicit_review_of_unchanged_writer_set(incident, origin):
    from pathlib import Path
    from scripts.review_step_cleanup import review

    conn, wid, path = incident
    event = {"type": "system", "subtype": "task_started",
             "task_id": "export", "task_type": "monitor"}
    attempt_cleanup.observe(path, "reader", "R", event)
    with pytest.raises(ConflictError):
        review(Path(path), wid, "S3", "R")
    if origin == "orphaned_completed":
        conn.execute("UPDATE runs SET status='completed',ended_at=? WHERE id='R'", (now_iso(),))
        conn.commit()
        scheduler = Scheduler(path, Mock())
        scheduler._nudge_stalled(conn)
        scheduler._nudge_stalled(conn)
    else:
        workflow.fail_step(conn, wid, "S3", "old writer", failure_class="step_stalled")
    assert _step(conn, wid)["failure_reason"] == "cleanup_unconfirmed"
    assert conn.execute("SELECT count(*) FROM human_todos WHERE state='open'").fetchone()[0] == 1
    with pytest.raises(ConflictError, match="cleanup_unconfirmed"):
        workflow_execution.check_step_run_restart(conn, wid, "S3", "R")
    args = Path(path), wid, "S3", "R"
    token = review(*args)["review_token"]
    assert attempt_cleanup.unresolved(conn, "R")
    attempt_cleanup.observe(path, "reader", "R", dict(event, task_id="second"))
    with pytest.raises(ConflictError):
        review(*args, confirm=token, evidence="ticket")
    current = review(*args)["review_token"]
    with pytest.raises(ConflictError):
        review(*args, confirm=current)
    assert review(*args, confirm=current, evidence="ticket")["cleared"] == 2
    assert not attempt_cleanup.unresolved(conn, "R")
    assert conn.execute("SELECT count(*) FROM audit WHERE action='step_cleanup_verified'").fetchone()[0] == 1
    assert _step(conn, wid)["status"] == "failed"
    assert conn.execute("SELECT count(*) FROM runs").fetchone()[0] == 1
    workflow_execution.retry_step(conn, wid, "S3")
    assert _step(conn, wid)["status"] == "pending"
