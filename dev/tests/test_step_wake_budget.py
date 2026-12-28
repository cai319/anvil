"""#370: a step-level total wake budget caps nudges and auto-recovery.

The budget counts ``nudge_count + recovery_count * STEP_MAX_NUDGES``: every
watchdog nudge costs one wake and every automatic recovery costs the maximum
number of nudges of one attempt. When the next nudge or recovery would exceed
the budget the step fails with the distinct, non-retryable
``step_wake_budget_exhausted`` class, exactly one L3 HumanTodo is raised, and
the watchdog never nudges or recovers that step again.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from anvil import config
from anvil.db import connect
from anvil.scheduler import Scheduler
from anvil.services import human_todos, step_failure
from anvil.services import workflow as wf_service
from anvil.services import workflow_execution
from anvil.util import now_iso

pytest.importorskip("anvil.graph")

FAILURE_CLASS = "step_wake_budget_exhausted"
AUDIT_ACTION = "step.wake_budget_exhausted"
TODO_SOURCE = "step_wake_budget"


class _Orch:
    def __init__(self):
        self.pumped: list[tuple[str, str]] = []

    def pump(self, db_path, run_id, event, payload):
        self.pumped.append((run_id, event))


def _ago(seconds: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()


def _step(conn, wid):
    return next(s for s in wf_service.get_workflow(conn, wid)["steps"]
                if s["step_id"] == "S1")


def _todos(conn):
    return conn.execute(
        "SELECT * FROM human_todos WHERE source=?", (TODO_SOURCE,)).fetchall()


def _audits(conn):
    return conn.execute(
        "SELECT * FROM audit WHERE action=?", (AUDIT_ACTION,)).fetchall()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STEP_NUDGE_SECONDS", 60)
    monkeypatch.setattr(config, "STEP_IDLE_NUDGE_SECONDS", 120)
    monkeypatch.setattr(config, "STEP_MAX_NUDGES", 3)
    monkeypatch.setattr(config, "STEP_WAKE_BUDGET", 6)
    monkeypatch.setattr(config, "STEP_WAKE_BUDGET_ENFORCE", True)
    monkeypatch.setattr(config, "AUTO_RECOVER_MAX_ATTEMPTS", 3)
    monkeypatch.setattr(config, "AUTO_RECOVER_BACKOFF_SECONDS", 1.0)
    db_path = str(tmp_path / "wake.db")
    conn = connect(db_path)
    now = now_iso()
    conn.execute("INSERT INTO tasks (id,title,status,created_at,updated_at) "
                 "VALUES ('T1','t','in_progress',?,?)", (now, now))
    conn.commit()
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    old = _ago(3600)
    conn.execute(
        "INSERT INTO runs (id,role_slug,task_id,status,suspend_kind,started_at) "
        "VALUES ('R1','dev','T1','suspended','idle',?)", (old,))
    conn.execute(
        "UPDATE workflow_steps SET status='running', run_id='R1', started_at=? "
        "WHERE workflow_id=? AND step_id='S1'", (old, wf["id"]))
    conn.commit()
    orch = _Orch()
    yield conn, Scheduler(db_path, orch), orch, wf["id"]
    conn.close()


def test_new_defaults_bound_wake_amplification():
    assert config.STEP_WAKE_BUDGET == 6
    assert config.STEP_WAKE_BUDGET_ENFORCE is True
    assert config.STEP_IDLE_NUDGE_SECONDS == 120
    assert config.AUTO_RECOVER_MAX_ATTEMPTS == 3


def test_idle_step_is_not_nudged_before_120_seconds(env):
    conn, sched, orch, wid = env
    recent = _ago(60)
    conn.execute("UPDATE workflow_steps SET started_at=? WHERE workflow_id=?",
                 (recent, wid))
    conn.commit()

    sched._nudge_stalled(conn)

    assert orch.pumped == []
    assert _step(conn, wid)["nudge_count"] == 0

    stale = _ago(121)
    conn.execute("UPDATE workflow_steps SET started_at=? WHERE workflow_id=?",
                 (stale, wid))
    conn.commit()

    sched._nudge_stalled(conn)

    assert orch.pumped == [("R1", "resume")]
    assert _step(conn, wid)["nudge_count"] == 1


def test_nudge_over_total_wake_budget_fails_and_escalates_once(env):
    conn, sched, orch, wid = env
    # Two recoveries already consumed 2 * STEP_MAX_NUDGES = 6 wakes.
    conn.execute(
        "UPDATE workflow_steps SET recovery_count=2, nudge_count=0 "
        "WHERE workflow_id=?", (wid,))
    conn.commit()

    sched._nudge_stalled(conn)

    assert orch.pumped == []
    step = _step(conn, wid)
    assert step["status"] == "failed"
    assert step["failure_reason"] == FAILURE_CLASS
    # The refused recovery is recorded like any final exhausted attempt.
    assert step["recovery_count"] == 3
    assert step["run_id"] == "R1"  # bound run was ended, not respawned
    run = conn.execute("SELECT status FROM runs WHERE id='R1'").fetchone()
    assert run["status"] == "failed"
    todos = _todos(conn)
    assert len(todos) == 1
    assert todos[0]["state"] == "open"
    assert todos[0]["object_type"] == "workflow_step"
    assert todos[0]["task_id"] == "T1"
    assert len(_audits(conn)) == 1

    # The watchdog never nudges or escalates this step again.
    sched._nudge_stalled(conn)
    assert orch.pumped == []
    assert len(_todos(conn)) == 1
    assert len(_audits(conn)) == 1


def test_auto_recovery_over_total_wake_budget_fails_without_respawn(env):
    conn, sched, orch, wid = env
    conn.execute("UPDATE runs SET status='running', suspend_kind=NULL WHERE id='R1'")
    conn.execute(
        "UPDATE workflow_steps SET recovery_count=2, nudge_count=0 "
        "WHERE workflow_id=?", (wid,))
    conn.commit()

    workflow_execution.fail_step(
        conn, wid, "S1", "agent crash", "agent_error",
        failure_class="agent_error")

    step = _step(conn, wid)
    assert step["status"] == "failed"
    assert step["failure_reason"] == FAILURE_CLASS
    assert conn.execute("SELECT COUNT(*) AS n FROM runs").fetchone()["n"] == 1
    assert len(_todos(conn)) == 1
    assert len(_audits(conn)) == 1


def test_recovery_at_the_budget_boundary_still_retries(env):
    conn, sched, orch, wid = env
    conn.execute("UPDATE runs SET status='running', suspend_kind=NULL WHERE id='R1'")
    # One recovery + no nudges = 3 wakes; the second recovery lands exactly on 6.
    conn.execute(
        "UPDATE workflow_steps SET recovery_count=1, nudge_count=0 "
        "WHERE workflow_id=?", (wid,))
    conn.commit()

    workflow_execution.fail_step(
        conn, wid, "S1", "flaky", "agent_error", failure_class="flaky")

    step = _step(conn, wid)
    assert step["status"] == "pending"
    assert step["recovery_count"] == 2
    assert step["next_retry_at"]
    assert _todos(conn) == []


def test_non_retryable_budget_failure_is_not_overridden(env):
    conn, sched, orch, wid = env
    conn.execute("UPDATE runs SET status='running', suspend_kind=NULL WHERE id='R1'")
    conn.execute(
        "UPDATE workflow_steps SET recovery_count=2, nudge_count=0 "
        "WHERE workflow_id=?", (wid,))
    conn.commit()

    workflow_execution.fail_step(
        conn, wid, "S1", "token budget", "agent_error",
        failure_class="token_budget_exceeded")

    step = _step(conn, wid)
    assert step["status"] == "failed"
    # #369/#376 keep their own class; wake-budget escalation does not fire.
    assert step["failure_reason"] == "token_budget_exceeded"
    assert _todos(conn) == []


def test_rollback_flag_restores_legacy_nudge_behaviour(env, monkeypatch):
    conn, sched, orch, wid = env
    monkeypatch.setattr(config, "STEP_WAKE_BUDGET_ENFORCE", False)
    conn.execute(
        "UPDATE workflow_steps SET recovery_count=2, nudge_count=0 "
        "WHERE workflow_id=?", (wid,))
    conn.commit()

    sched._nudge_stalled(conn)

    assert orch.pumped == [("R1", "resume")]
    step = _step(conn, wid)
    assert step["status"] == "running"
    assert step["nudge_count"] == 1
    assert _todos(conn) == []


def test_rollback_flag_restores_legacy_recovery_behaviour(env, monkeypatch):
    conn, sched, orch, wid = env
    monkeypatch.setattr(config, "STEP_WAKE_BUDGET_ENFORCE", False)
    conn.execute("UPDATE runs SET status='running', suspend_kind=NULL WHERE id='R1'")
    conn.execute(
        "UPDATE workflow_steps SET recovery_count=2, nudge_count=0 "
        "WHERE workflow_id=?", (wid,))
    conn.commit()

    workflow_execution.fail_step(
        conn, wid, "S1", "flaky", "agent_error", failure_class="flaky")

    step = _step(conn, wid)
    assert step["status"] == "pending"
    assert step["recovery_count"] == 3
    assert _todos(conn) == []


def test_idle_split_planner_waits_for_revision_without_spending_wakes(env):
    import json
    conn, sched, orch, wid = env
    conn.execute("UPDATE workflow_steps SET slice_kind='split_plan', recovery_count=2 "
                 "WHERE workflow_id=?", (wid,))
    conn.execute("UPDATE workflow_slices SET slice_kind='split_plan', recovery_count=2 "
                 "WHERE workflow_id=?", (wid,))
    tree = {"base_workflow_id": wid, "intent": {"repair_acceptance_refs": []}}
    conn.execute("INSERT INTO board_drafts (id,goal,tree_json,status,created_by,created_at,source_task,kind) "
                 "VALUES ('D','fix',?,'pending','human',?,'T1','workflow_revision')",
                 (json.dumps(tree), now_iso()))
    conn.commit()
    sched._nudge_stalled(conn)
    assert _step(conn, wid)["status"] == "running"
    assert not orch.pumped and not _todos(conn)
    conn.execute("UPDATE board_drafts SET status='rejected' WHERE id='D'")
    conn.commit()
    sched._nudge_stalled(conn)
    assert _step(conn, wid)["status"] == "failed"


def test_manual_retry_after_wake_budget_exhaustion(env):
    conn, sched, _, wid = env
    conn.execute("UPDATE workflow_steps SET recovery_count=2 WHERE workflow_id=?",
                 (wid,))
    conn.commit()
    sched._nudge_stalled(conn)
    assert _step(conn, wid)["failure_reason"] == FAILURE_CLASS
    card, = _todos(conn)
    assert (card["kind"], card["state"]) == ("l3_ops", "open")

    assert workflow_execution.retry_step(conn, wid, "S1")["retried"]
    assert _step(conn, wid)["status"] == "pending"
    closed, = _todos(conn)
    assert closed["id"] == card["id"]
    assert (closed["state"], closed["resolved_by"]) == ("resolved", "human")
    workflow_execution.retry_step(conn, wid, "S1")
    assert _step(conn, wid)["status"] == "pending"
    assert [dict(row) for row in _todos(conn)] == [dict(closed)]


@pytest.mark.parametrize("source,kind", [
    ("step_failure", "l2_request"),
    ("context_fit_r4", "l2_request"),
    ("context_fit_r4", "l3_ops"),
    ("step_wake_budget", "l3_ops"),
])
def test_retry_closes_only_the_steps_own_escalation(env, source, kind):
    conn, _, _, wid = env
    card = human_todos.upsert(
        conn, "workflow_step", f"{wid}:S1", "escalate", kind, source=source)
    other = human_todos.upsert(
        conn, "workflow_step", f"{wid}:S2", "escalate", kind, source=source)
    if source != "step_failure":
        assert not step_failure.resolve(
            conn, workflow_id=wid, step_id="S1", by="system", note="step_dispatched")
        assert human_todos.get(conn, card.id).state is human_todos.HumanTodoState.OPEN

    assert step_failure.resolve(conn, workflow_id=wid, step_id="S1")
    assert not step_failure.resolve(conn, workflow_id=wid, step_id="S1")
    assert human_todos.get(conn, card.id).state is human_todos.HumanTodoState.RESOLVED
    assert human_todos.get(conn, other.id).state is human_todos.HumanTodoState.OPEN


def test_retry_leaves_mismatched_historical_escalation_open(env):
    conn, sched, _, wid = env
    conn.execute("UPDATE workflow_steps SET recovery_count=2 WHERE workflow_id=?",
                 (wid,))
    conn.commit()
    sched._nudge_stalled(conn)
    card, = _todos(conn)
    # Simulate a legacy L3 row labelled as an L2-only producer.
    conn.execute("UPDATE human_todos SET source='step_failure' WHERE id=?",
                 (card["id"],))
    conn.commit()

    workflow_execution.retry_step(conn, wid, "S1")
    assert _step(conn, wid)["status"] == "pending"
    assert human_todos.get(conn, card["id"]).state is human_todos.HumanTodoState.OPEN
