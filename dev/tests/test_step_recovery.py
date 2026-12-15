"""StepRecovery 核心与运行期恢复路径（#428 / #422）。

测试只通过公开接口观察：恢复转换的字段矩阵、CAS 守卫、lease 释放、
无意外提交，以及 ``wake_paused_step`` / ``clear_dispatch_circuit`` 的持久化语义。
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from anvil.db import connect
from anvil.services import dispatch_policy as policy
from anvil.services import (
    autoheal, human_todos, leases, reconcile, rework_closure, step_failure,
    step_recovery, workflow_execution,
)
from anvil.util import now_iso

WID = "W1"
STEP_ID = "S1"
OLD = "2026-01-01T00:00:00+00:00"
NEW_NOW = "2026-02-02T00:00:00+00:00"


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "recovery.db"))
    c.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','恢复测试','in_progress',?,?)", (OLD, OLD))
    c.execute(
        "INSERT INTO workflows (id,task_id,definition_json,status,created_at,updated_at) "
        "VALUES (?,?,'{}','running',?,?)", (WID, "T1", OLD, OLD))
    c.execute(
        "INSERT INTO workflow_steps (workflow_id,step_id,title,role_slug,status,"
        "updated_at) VALUES (?,?,?,'dev','pending',?)",
        (WID, STEP_ID, "步骤", OLD))
    c.commit()
    try:
        yield c
    finally:
        c.close()


def _seed_lease(conn, lease_id: str = "L1", *, status: str = "active") -> None:
    conn.execute(
        "INSERT INTO leases (id, resource_type, resource_key, holder_type, holder, "
        "fence, status, acquired_at, renewed_at, expires_at) "
        "VALUES (?, 'step', ?, 'role', 'dev', 4, ?, ?, ?, ?)",
        (lease_id, f"{WID}:{STEP_ID}", status, OLD, OLD, OLD))


def _seed_running_step(conn, *, lease_id: str | None = "L1") -> None:
    if lease_id:
        _seed_lease(conn, lease_id)
    conn.execute(
        "UPDATE workflow_steps SET status='running', run_id='R1', "
        "started_at=?, ended_at=?, next_retry_at=?, lease_id=?, fence_token=4, "
        "summary='sum', failure_reason='environment', recovery_count=2, "
        "nudge_count=3, last_nudge_at=?, failure_note='note' "
        "WHERE workflow_id=? AND step_id=?",
        (OLD, OLD, OLD, lease_id, OLD, WID, STEP_ID))
    conn.commit()


def _seed_failed_step(conn, *, failure_reason: str = "environment",
                      lease_id: str | None = "L1",
                      rework_count: int = 0,
                      feedback: str | None = None) -> None:
    if lease_id:
        _seed_lease(conn, lease_id)
    conn.execute(
        "UPDATE workflow_steps SET status='failed', run_id='R1', "
        "started_at=?, ended_at=?, next_retry_at=?, lease_id=?, fence_token=4, "
        "summary='sum', failure_reason=?, recovery_count=2, nudge_count=3, "
        "last_nudge_at=?, failure_note='note', rework_count=?, feedback=? "
        "WHERE workflow_id=? AND step_id=?",
        (OLD, OLD, OLD, lease_id, failure_reason, OLD, rework_count, feedback,
         WID, STEP_ID))
    conn.commit()


def _lease_status(conn, lease_id: str = "L1") -> str:
    return conn.execute(
        "SELECT status FROM leases WHERE id=?", (lease_id,)).fetchone()["status"]


def _step(conn) -> dict:
    return dict(conn.execute(
        "SELECT * FROM workflow_steps WHERE workflow_id=? AND step_id=?",
        (WID, STEP_ID)).fetchone())


@pytest.mark.parametrize("cause", [
    step_recovery.ORPHANED_RUN,
    step_recovery.DISPATCH_ABORTED,
])
def test_release_cause_clears_execution_binding_and_preserves_context(conn, cause):
    _seed_running_step(conn)
    assert step_recovery.requeue_step(
        conn, WID, STEP_ID, cause=cause, now=NEW_NOW) is True
    step = _step(conn)
    assert step["status"] == "pending"
    for column in ("run_id", "started_at", "ended_at", "next_retry_at",
                   "lease_id"):
        assert step[column] is None, column
    assert step["fence_token"] == 0
    assert step["summary"] == "sum"
    assert step["failure_reason"] == "environment"
    assert step["recovery_count"] == 2
    assert step["nudge_count"] == 3
    assert step["last_nudge_at"] == OLD
    assert step["failure_note"] == "note"


def test_release_cause_releases_lease_only_after_successful_cas(conn):
    _seed_running_step(conn)
    assert step_recovery.requeue_step(
        conn, WID, STEP_ID, cause=step_recovery.ORPHANED_RUN) is True
    assert conn.execute(
        "SELECT status FROM leases WHERE id='L1'").fetchone()["status"] == "released"


def test_release_cause_cas_failure_has_no_side_effects(conn):
    _seed_lease(conn, "L1")
    conn.execute(
        "UPDATE workflow_steps SET status='failed', run_id='R1', started_at=?, "
        "ended_at=?, next_retry_at=?, lease_id='L1', fence_token=4, "
        "summary='sum', failure_reason='spec', recovery_count=2 "
        "WHERE workflow_id=? AND step_id=?",
        (OLD, OLD, OLD, WID, STEP_ID))
    conn.commit()
    before = _step(conn)
    assert step_recovery.requeue_step(
        conn, WID, STEP_ID, cause=step_recovery.DISPATCH_ABORTED,
        now=NEW_NOW) is False
    assert _step(conn) == before
    assert conn.execute(
        "SELECT status FROM leases WHERE id='L1'").fetchone()["status"] == "active"


def test_requeue_rejects_unknown_cause(conn):
    with pytest.raises(ValueError):
        step_recovery.requeue_step(conn, WID, STEP_ID, cause="not_a_cause")


def test_requeue_does_not_commit(conn):
    _seed_running_step(conn)
    assert step_recovery.requeue_step(
        conn, WID, STEP_ID, cause=step_recovery.ORPHANED_RUN) is True
    conn.rollback()
    step = _step(conn)
    assert step["status"] == "running"
    assert step["run_id"] == "R1"
    assert step["lease_id"] == "L1"
    assert conn.execute(
        "SELECT status FROM leases WHERE id='L1'").fetchone()["status"] == "active"


# ---------------------------------------------------------------------------
# RetrySchedule causes: AUTO_RETRY / CONTEXT_REMEDIATION
# ---------------------------------------------------------------------------

def test_auto_retry_writes_retry_schedule_and_releases_lease(conn):
    _seed_running_step(conn)
    schedule = step_recovery.RetrySchedule(
        summary="timeout reason", failure_reason="environment",
        recovery_count=3, next_retry_at="2026-02-02T00:01:00+00:00",
        failure_note="retry note")
    assert step_recovery.requeue_step(
        conn, WID, STEP_ID, cause=step_recovery.AUTO_RETRY,
        retry=schedule, now=NEW_NOW) is True
    step = _step(conn)
    assert step["status"] == "pending"
    for column in ("run_id", "started_at", "ended_at", "lease_id",
                   "last_nudge_at"):
        assert step[column] is None, column
    assert step["fence_token"] == 0
    assert step["summary"] == "timeout reason"
    assert step["failure_reason"] == "environment"
    assert step["recovery_count"] == 3
    assert step["next_retry_at"] == "2026-02-02T00:01:00+00:00"
    assert step["failure_note"] == "retry note"
    assert step["nudge_count"] == 0
    assert _lease_status(conn) == "released"


def test_context_remediation_writes_schedule_and_clears_old_note(conn):
    _seed_running_step(conn)
    schedule = step_recovery.RetrySchedule(
        summary="context overflow", failure_reason="agent_error",
        recovery_count=1, next_retry_at="2026-02-02T00:02:00+00:00",
        failure_note="Context shaping (R0)\n...")
    assert step_recovery.requeue_step(
        conn, WID, STEP_ID, cause=step_recovery.CONTEXT_REMEDIATION,
        retry=schedule, now=NEW_NOW) is True
    step = _step(conn)
    assert step["status"] == "pending"
    assert step["summary"] == "context overflow"
    assert step["failure_reason"] == "agent_error"
    assert step["recovery_count"] == 1
    assert step["next_retry_at"] == "2026-02-02T00:02:00+00:00"
    assert step["failure_note"] == "Context shaping (R0)\n..."
    assert step["run_id"] is None and step["lease_id"] is None
    assert _lease_status(conn) == "released"


def test_auto_retry_clears_failure_note_when_schedule_has_none(conn):
    _seed_running_step(conn)
    schedule = step_recovery.RetrySchedule(
        summary="retry", failure_reason="environment", recovery_count=1,
        next_retry_at="2026-02-02T00:00:00+00:00", failure_note=None)
    assert step_recovery.requeue_step(
        conn, WID, STEP_ID, cause=step_recovery.AUTO_RETRY,
        retry=schedule, now=NEW_NOW) is True
    assert _step(conn)["failure_note"] is None


@pytest.mark.parametrize("cause", [
    step_recovery.AUTO_RETRY,
    step_recovery.CONTEXT_REMEDIATION,
])
def test_schedule_causes_require_retry_schedule(conn, cause):
    _seed_running_step(conn)
    before = _step(conn)
    with pytest.raises(ValueError):
        step_recovery.requeue_step(conn, WID, STEP_ID, cause=cause, now=NEW_NOW)
    assert _step(conn) == before
    assert _lease_status(conn) == "active"


@pytest.mark.parametrize("cause", [
    step_recovery.AUTO_RETRY,
    step_recovery.CONTEXT_REMEDIATION,
])
def test_schedule_cause_cas_failure_has_no_side_effects(conn, cause):
    _seed_failed_step(conn)
    before = _step(conn)
    schedule = step_recovery.RetrySchedule(
        summary="retry", failure_reason="environment", recovery_count=1,
        next_retry_at="2026-02-02T00:00:00+00:00")
    assert step_recovery.requeue_step(
        conn, WID, STEP_ID, cause=cause, retry=schedule, now=NEW_NOW) is False
    assert _step(conn) == before
    assert _lease_status(conn) == "active"


# ---------------------------------------------------------------------------
# PROVIDER_AUTOHEAL / HUMAN_RETRY side effects
# ---------------------------------------------------------------------------

def _seed_pending_decision(conn, decision_id: str, slice_id: str = STEP_ID) -> None:
    conn.execute(
        "INSERT INTO decision_requests (id, task_id, workflow_id, execution_no, "
        "slice_id, state, created_at) VALUES (?,?,?,1,?,'pending',?)",
        (decision_id, "T1", WID, slice_id, OLD))


def _todo(conn, source: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM human_todos WHERE source=? AND object_id=?",
        (source, f"{WID}:{STEP_ID}")).fetchone()
    return dict(row) if row is not None else None


def _seed_human_retry_side_effects(conn) -> None:
    _seed_pending_decision(conn, "D-MAIN", STEP_ID)
    _seed_pending_decision(conn, "D-OTHER", "OTHER")
    wf = {"id": WID, "task_id": "T1"}
    step = {"step_id": STEP_ID, "role_slug": "dev", "title": "步骤",
            "status": "failed", "failure_reason": "environment"}
    rework_closure.record_step_escalation(conn, wf, step, count=2, now=OLD)
    step_failure.escalate(
        conn, workflow_id=WID, step_id=STEP_ID, task_id="T1",
        role_slug="dev", reason="failed", failure_class="step_stalled",
        now=OLD)


def test_provider_autoheal_resolves_card_and_audits_details(conn):
    _seed_failed_step(
        conn, failure_reason="quota_exhausted", rework_count=1,
        feedback="keep fb")
    step_failure.escalate(
        conn, workflow_id=WID, step_id=STEP_ID, task_id="T1",
        role_slug="dev", reason="quota", failure_class="quota_exhausted",
        now=OLD)
    conn.commit()

    assert step_recovery.requeue_step(
        conn, WID, STEP_ID, cause=step_recovery.PROVIDER_AUTOHEAL,
        details={"detected_from": "legacy_run_evidence",
                 "evidence_class": "quota_exhausted"},
        now=NEW_NOW) is True

    step = _step(conn)
    assert step["status"] == "pending"
    assert step["failure_reason"] == "quota_exhausted"
    assert step["rework_count"] == 1
    assert step["feedback"] == "keep fb"
    assert step["summary"] is None
    assert step["recovery_count"] == 0
    assert step["next_retry_at"] is None
    assert step["nudge_count"] == 0
    assert step["last_nudge_at"] is None
    assert step["failure_note"] is None
    for column in ("run_id", "started_at", "ended_at", "lease_id"):
        assert step[column] is None, column
    assert step["fence_token"] == 0
    assert _lease_status(conn) == "released"

    card = _todo(conn, "step_failure")
    assert card["state"] == "resolved"
    assert card["resolved_by"] == "system"

    events = conn.execute(
        "SELECT * FROM events WHERE event_type='step.retried' ORDER BY id"
    ).fetchall()
    assert len(events) == 1
    event = events[0]
    assert event["actor_type"] == "system" and event["actor"] == "autoheal"
    assert event["task_id"] == "T1" and event["workflow_id"] == WID
    assert event["step_id"] == STEP_ID
    assert json.loads(event["payload_json"]) == {
        "prev_status": "failed",
        "failure_reason": "quota_exhausted",
        "reason": "provider_recovered_auto_retry",
    }

    audits = conn.execute(
        "SELECT * FROM audit WHERE action='autoheal.provider_step_requeued' "
        "ORDER BY id").fetchall()
    assert len(audits) == 1
    assert audits[0]["role_slug"] == "autoheal"
    assert audits[0]["task_id"] == "T1"
    payload = json.loads(audits[0]["payload_json"])
    assert payload["workflow_id"] == WID
    assert payload["step_id"] == STEP_ID
    assert payload["role_slug"] == "dev"
    assert payload["failure_reason"] == "quota_exhausted"
    assert payload["detected_from"] == "legacy_run_evidence"
    assert payload["evidence_class"] == "quota_exhausted"


def test_provider_autoheal_audit_omits_absent_details(conn):
    _seed_failed_step(conn, failure_reason="rate_limited")
    assert step_recovery.requeue_step(
        conn, WID, STEP_ID, cause=step_recovery.PROVIDER_AUTOHEAL,
        now=NEW_NOW) is True
    audit = conn.execute(
        "SELECT payload_json FROM audit "
        "WHERE action='autoheal.provider_step_requeued'").fetchone()
    payload = json.loads(audit["payload_json"])
    assert "detected_from" not in payload
    assert "evidence_class" not in payload


def test_provider_autoheal_cas_failure_has_no_side_effects(conn):
    _seed_running_step(conn)
    step_failure.escalate(
        conn, workflow_id=WID, step_id=STEP_ID, task_id="T1",
        role_slug="dev", reason="quota", failure_class="quota_exhausted",
        now=OLD)
    conn.commit()
    before = _step(conn)
    assert step_recovery.requeue_step(
        conn, WID, STEP_ID, cause=step_recovery.PROVIDER_AUTOHEAL,
        now=NEW_NOW) is False
    assert _step(conn) == before
    assert _lease_status(conn) == "active"
    assert _todo(conn, "step_failure")["state"] == "open"
    assert conn.execute(
        "SELECT COUNT(*) FROM events WHERE event_type='step.retried'"
    ).fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM audit WHERE action='autoheal.provider_step_requeued'"
    ).fetchone()[0] == 0


def test_human_retry_resets_step_and_resolves_side_effects(conn):
    _seed_failed_step(
        conn, failure_reason="environment", rework_count=2,
        feedback="keep fb")
    _seed_human_retry_side_effects(conn)
    conn.commit()

    assert step_recovery.requeue_step(
        conn, WID, STEP_ID, cause=step_recovery.HUMAN_RETRY,
        now=NEW_NOW) is True

    step = _step(conn)
    assert step["status"] == "pending"
    assert step["failure_reason"] == "environment"
    assert step["rework_count"] == 0
    assert step["feedback"] == "keep fb"
    assert step["summary"] is None
    assert step["recovery_count"] == 0
    assert step["next_retry_at"] is None
    assert step["nudge_count"] == 0
    assert step["last_nudge_at"] is None
    assert step["failure_note"] is None
    for column in ("run_id", "started_at", "ended_at", "lease_id"):
        assert step[column] is None, column
    assert step["fence_token"] == 0
    assert _lease_status(conn) == "released"

    states = {
        row["id"]: row["state"]
        for row in conn.execute("SELECT id, state FROM decision_requests")
    }
    assert states == {"D-MAIN": "cancelled", "D-OTHER": "pending"}

    rework_card = _todo(conn, "rework_escalation")
    assert rework_card["state"] == "resolved"
    assert rework_card["resolved_by"] == "human"
    failure_card = _todo(conn, "step_failure")
    assert failure_card["state"] == "resolved"
    assert failure_card["resolved_by"] == "human"

    events = conn.execute(
        "SELECT * FROM events WHERE event_type='step.retried' ORDER BY id"
    ).fetchall()
    assert len(events) == 1
    event = events[0]
    assert event["actor_type"] == "human" and event["actor"] == "human"
    assert event["task_id"] == "T1" and event["workflow_id"] == WID
    assert event["step_id"] == STEP_ID
    assert json.loads(event["payload_json"]) == {
        "prev_status": "failed", "failure_reason": "environment"}


@pytest.mark.parametrize("status", ["failed", "rejected", "pending"])
def test_human_retry_accepts_failed_rejected_pending(conn, status):
    _seed_lease(conn, "L1")
    conn.execute(
        "UPDATE workflow_steps SET status=?, run_id='R1', lease_id='L1', "
        "fence_token=4 WHERE workflow_id=? AND step_id=?",
        (status, WID, STEP_ID))
    conn.commit()
    assert step_recovery.requeue_step(
        conn, WID, STEP_ID, cause=step_recovery.HUMAN_RETRY,
        now=NEW_NOW) is True
    step = _step(conn)
    assert step["status"] == "pending"
    assert step["run_id"] is None and step["lease_id"] is None
    assert _lease_status(conn) == "released"


@pytest.mark.parametrize("status", ["running", "approved"])
def test_human_retry_cas_failure_has_no_side_effects(conn, status):
    _seed_lease(conn, "L1")
    conn.execute(
        "UPDATE workflow_steps SET status=?, lease_id='L1', fence_token=4, "
        "failure_reason='environment', rework_count=2, summary='keep' "
        "WHERE workflow_id=? AND step_id=?",
        (status, WID, STEP_ID))
    _seed_human_retry_side_effects(conn)
    conn.commit()
    before = _step(conn)
    assert step_recovery.requeue_step(
        conn, WID, STEP_ID, cause=step_recovery.HUMAN_RETRY,
        now=NEW_NOW) is False
    assert _step(conn) == before
    assert _lease_status(conn) == "active"
    assert conn.execute(
        "SELECT state FROM decision_requests WHERE id='D-MAIN'"
    ).fetchone()["state"] == "pending"
    assert _todo(conn, "rework_escalation")["state"] == "open"
    assert _todo(conn, "step_failure")["state"] == "open"
    assert conn.execute(
        "SELECT COUNT(*) FROM events WHERE event_type='step.retried'"
    ).fetchone()[0] == 0


def test_human_retry_does_not_commit_side_effects(conn):
    _seed_failed_step(conn)
    _seed_human_retry_side_effects(conn)
    conn.commit()
    assert step_recovery.requeue_step(
        conn, WID, STEP_ID, cause=step_recovery.HUMAN_RETRY,
        now=NEW_NOW) is True
    conn.rollback()
    assert _step(conn)["status"] == "failed"
    assert _lease_status(conn) == "active"
    assert conn.execute(
        "SELECT state FROM decision_requests WHERE id='D-MAIN'"
    ).fetchone()["state"] == "pending"
    assert _todo(conn, "rework_escalation")["state"] == "open"
    assert _todo(conn, "step_failure")["state"] == "open"
    assert conn.execute(
        "SELECT COUNT(*) FROM events WHERE event_type='step.retried'"
    ).fetchone()[0] == 0


# ---------------------------------------------------------------------------
# wake_paused_step
# ---------------------------------------------------------------------------

def test_wake_paused_step_clears_pending_backoff_only(conn):
    conn.execute(
        "UPDATE workflow_steps SET status='pending', next_retry_at=?, "
        "failure_reason='quota_exhausted', summary='waiting', recovery_count=2 "
        "WHERE workflow_id=? AND step_id=?", (OLD, WID, STEP_ID))
    conn.commit()
    assert step_recovery.wake_paused_step(
        conn, WID, STEP_ID, now=NEW_NOW) is True
    step = _step(conn)
    assert step["status"] == "pending"
    assert step["next_retry_at"] is None
    assert step["failure_reason"] == "quota_exhausted"
    assert step["summary"] == "waiting"
    assert step["recovery_count"] == 2


def test_wake_paused_step_skips_non_pending_step(conn):
    conn.execute(
        "UPDATE workflow_steps SET status='failed', next_retry_at=? "
        "WHERE workflow_id=? AND step_id=?", (OLD, WID, STEP_ID))
    conn.commit()
    assert step_recovery.wake_paused_step(
        conn, WID, STEP_ID, now=NEW_NOW) is False
    step = _step(conn)
    assert step["status"] == "failed"
    assert step["next_retry_at"] == OLD


def test_wake_paused_step_does_not_commit(conn):
    conn.execute(
        "UPDATE workflow_steps SET status='pending', next_retry_at=? "
        "WHERE workflow_id=? AND step_id=?", (OLD, WID, STEP_ID))
    conn.commit()
    assert step_recovery.wake_paused_step(
        conn, WID, STEP_ID, now=NEW_NOW) is True
    conn.rollback()
    assert _step(conn)["next_retry_at"] == OLD


# ---------------------------------------------------------------------------
# clear_dispatch_circuit
# ---------------------------------------------------------------------------

def _seed_task_circuit(conn, task_id: str = "T1", role: str = "dev") -> None:
    stamp = datetime.now(timezone.utc)
    for i in range(3):
        at = (stamp - timedelta(minutes=i + 1)).isoformat()
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, failure_class, "
            "started_at, ended_at) VALUES (?,?,?,'failed','agent_exit_1',?,?)",
            (f"{task_id}-TC{i}", role, task_id, at, at))
    conn.commit()


def test_clear_dispatch_circuit_persists_marker_and_audit(conn):
    _seed_task_circuit(conn)
    task = dict(conn.execute(
        "SELECT id, title, status FROM tasks WHERE id='T1'").fetchone())
    assert policy.evaluate(conn, task, "dev", audit=False).outcome == (
        policy.OUTCOME_CIRCUIT_OPEN)
    clear_now = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    result = step_recovery.clear_dispatch_circuit(
        conn, task_id="T1", role="dev", actor="human",
        reason="task retry", now=clear_now)
    assert result["scope"] == policy.SCOPE_TASK_ROLE
    assert result["scope_key"] == "T1::dev"
    assert result["cleared_at"] == clear_now
    assert result["cleared_by"] == "human"
    assert result["reason"] == "task retry"
    # clear_dispatch_circuit commits: rollback must not undo the marker/audit.
    conn.rollback()
    marker = conn.execute(
        "SELECT cleared_at, cleared_by, reason FROM dispatch_circuit_resets "
        "WHERE scope='task_role' AND scope_key='T1::dev'").fetchone()
    assert marker is not None
    assert marker["cleared_at"] == clear_now
    assert marker["cleared_by"] == "human"
    assert marker["reason"] == "task retry"
    audit = conn.execute(
        "SELECT role_slug, task_id, payload_json FROM audit "
        "WHERE action='dispatch.circuit_cleared' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert audit is not None
    assert audit["role_slug"] == "human"
    assert audit["task_id"] == "T1"
    payload = json.loads(audit["payload_json"])
    assert payload["scope"] == policy.SCOPE_TASK_ROLE
    assert payload["scope_key"] == "T1::dev"
    assert payload["reason"] == "task retry"
    assert policy.evaluate(conn, task, "dev", audit=False).outcome == (
        policy.OUTCOME_ALLOW)


def test_clear_dispatch_circuit_validates_task_and_role(conn):
    with pytest.raises(ValueError):
        step_recovery.clear_dispatch_circuit(
            conn, task_id="", role="dev", actor="human", reason="x")
    with pytest.raises(ValueError):
        step_recovery.clear_dispatch_circuit(
            conn, task_id="T1", role="", actor="human", reason="x")


# ---------------------------------------------------------------------------
# Migrated callers
# ---------------------------------------------------------------------------

def test_reconcile_self_heal_uses_release_policy_for_step_binding(conn):
    lease = leases.acquire(conn, "step", f"{WID}:{STEP_ID}", holder="dev")
    conn.execute(
        "UPDATE workflow_steps SET status='running', run_id='R-missing', "
        "started_at=?, ended_at=?, next_retry_at=?, lease_id=?, fence_token=?, "
        "summary='sum', failure_reason='environment', recovery_count=2, "
        "nudge_count=3, failure_note='note' "
        "WHERE workflow_id=? AND step_id=?",
        (OLD, OLD, OLD, lease["id"], lease["fence"], WID, STEP_ID))
    conn.commit()

    result = reconcile.self_heal(conn, now=NEW_NOW)

    assert result["by_class"]["step_run_binding"] == 1
    step = _step(conn)
    assert step["status"] == "pending"
    for column in ("run_id", "started_at", "ended_at", "next_retry_at",
                   "lease_id"):
        assert step[column] is None, column
    assert step["fence_token"] == 0
    assert step["summary"] == "sum"
    assert step["failure_reason"] == "environment"
    assert step["recovery_count"] == 2
    assert step["nudge_count"] == 3
    assert step["failure_note"] == "note"
    assert conn.execute(
        "SELECT status FROM leases WHERE id=?", (lease["id"],)
    ).fetchone()["status"] == "released"


def test_dispatch_abort_rolls_back_to_pending_and_releases_lease(conn):
    def starter(role, task_id, prompt, step):
        raise RuntimeError("spawn failed")

    with pytest.raises(RuntimeError):
        workflow_execution.advance(conn, WID, starter=starter)

    step = _step(conn)
    assert step["status"] == "pending"
    for column in ("run_id", "started_at", "ended_at", "next_retry_at",
                   "lease_id"):
        assert step[column] is None, column
    assert step["fence_token"] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM leases WHERE resource_key=? AND status='active'",
        (f"{WID}:{STEP_ID}",)).fetchone()[0] == 0


def test_fail_step_auto_retry_releases_lease_and_updates_schedule(conn):
    _seed_running_step(conn)
    conn.execute(
        "UPDATE workflow_steps SET recovery_count=1, nudge_count=0 "
        "WHERE workflow_id=? AND step_id=?", (WID, STEP_ID))
    conn.commit()
    workflow_execution.fail_step(
        conn, WID, STEP_ID, "timeout reason", "environment")
    step = _step(conn)
    assert step["status"] == "pending"
    assert step["summary"] == "timeout reason"
    assert step["failure_reason"] == "environment"
    assert step["recovery_count"] == 2
    assert step["next_retry_at"]
    assert step["nudge_count"] == 0
    assert step["lease_id"] is None
    assert step["fence_token"] == 0
    assert _lease_status(conn) == "released"


def test_fail_step_context_remediation_uses_recovery_and_releases_lease(
        conn, monkeypatch):
    monkeypatch.setenv("CONTEXT_FIT_REMEDIATION", "enforce")
    _seed_running_step(conn)
    conn.execute(
        "UPDATE workflow_steps SET recovery_count=1, nudge_count=0 "
        "WHERE workflow_id=? AND step_id=?", (WID, STEP_ID))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
        "step_id, started_at) VALUES ('R1','dev','T1','running',?,?,?)",
        (WID, STEP_ID, OLD))
    conn.execute(
        "INSERT INTO events (ts, event_type, task_id, actor_type, actor, "
        "source, source_id, payload_json, schema_version) "
        "VALUES (?,?,?,?,?,?,?,?,1)",
        (OLD, "audit.session.context_rotation", "T1", "system", "daemon",
         "audit", 0, json.dumps({"run_id": "R1", "context_tokens": 170000})))
    conn.commit()

    workflow_execution.fail_step(
        conn, WID, STEP_ID, "context high",
        failure_class="context_rotation_loop")

    step = _step(conn)
    assert step["status"] == "pending"
    assert step["failure_reason"] == "agent_error"
    assert step["recovery_count"] == 2
    assert "Context shaping (R0)" in (step["failure_note"] or "")
    assert step["next_retry_at"]
    assert step["lease_id"] is None
    assert _lease_status(conn) == "released"


def test_autoheal_provider_requeue_releases_lease(conn):
    _seed_failed_step(
        conn, failure_reason="quota_exhausted", rework_count=1)
    report = autoheal.run(conn)
    assert report["provider_steps"]["requeued"] == [f"{WID}:{STEP_ID}"]
    step = _step(conn)
    assert step["status"] == "pending"
    assert step["failure_reason"] == "quota_exhausted"
    assert step["rework_count"] == 1
    assert step["lease_id"] is None
    assert _lease_status(conn) == "released"


def test_retry_step_clears_circuit_and_applies_human_retry(conn):
    _seed_task_circuit(conn)
    _seed_failed_step(
        conn, failure_reason="environment", rework_count=2)
    _seed_human_retry_side_effects(conn)
    conn.commit()
    task = dict(conn.execute(
        "SELECT id, title, status FROM tasks WHERE id='T1'").fetchone())
    assert policy.evaluate(conn, task, "dev", audit=False).outcome == (
        policy.OUTCOME_CIRCUIT_OPEN)

    workflow_execution.retry_step(conn, WID, STEP_ID)

    step = _step(conn)
    assert step["status"] == "pending"
    assert step["failure_reason"] == "environment"
    assert step["rework_count"] == 0
    assert step["lease_id"] is None
    assert _lease_status(conn) == "released"
    assert _todo(conn, "rework_escalation")["state"] == "resolved"
    assert _todo(conn, "step_failure")["state"] == "resolved"
    assert conn.execute(
        "SELECT state FROM decision_requests WHERE id='D-MAIN'"
    ).fetchone()["state"] == "cancelled"
    assert policy.evaluate(conn, task, "dev", audit=False).outcome == (
        policy.OUTCOME_ALLOW)
    audit = conn.execute(
        "SELECT role_slug, task_id, payload_json FROM audit "
        "WHERE action='dispatch.circuit_cleared' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert audit["role_slug"] == "human"
    assert audit["task_id"] == "T1"
    payload = json.loads(audit["payload_json"])
    assert payload["reason"] == "step_retry"


def test_dispatch_abort_cas_failure_does_not_release_lease(conn):
    """Starter race: step left running before failure → CAS fails, lease stays."""
    conn.execute(
        "UPDATE workflow_steps SET summary='keep', failure_reason='keep', "
        "recovery_count=2, failure_note='keep note' "
        "WHERE workflow_id=? AND step_id=?", (WID, STEP_ID))
    conn.commit()

    def starter(role, task_id, prompt, step):
        conn.execute(
            "UPDATE workflow_steps SET status='failed' "
            "WHERE workflow_id=? AND step_id=?", (WID, STEP_ID))
        conn.commit()
        raise RuntimeError("spawn failed")

    with pytest.raises(RuntimeError):
        workflow_execution.advance(conn, WID, starter=starter)

    step = _step(conn)
    assert step["status"] == "failed"
    assert step["lease_id"] is not None
    assert conn.execute(
        "SELECT status FROM leases WHERE id=?", (step["lease_id"],)
    ).fetchone()["status"] == "active"
