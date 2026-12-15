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
from anvil.services import leases, reconcile, step_recovery, workflow_execution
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
