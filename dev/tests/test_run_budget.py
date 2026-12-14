"""#369: per-Run token budget, shadow first then enforce.

Shadow mode only audits ``run.token_budget_warning``/``run.token_budget_exceeded``.
Enforce mode additionally fails the Run with ``token_budget_exceeded``, skips
automatic recovery and raises exactly one ``l3_ops`` HumanTodo so a human can
raise the budget or split the Slice. A Run below the budget keeps its old
behaviour.
"""
from __future__ import annotations

import pytest

from anvil.db import connect
from anvil.services import context_window_policy as policy
from anvil.services import human_todos as human_todos_service
from anvil.services import run_budget
from anvil.services import tokens
from anvil.services import workflow as wf_service
from anvil.services import workflow_execution
from anvil.scheduler import Scheduler
from anvil.util import now_iso

WF = {
    "feedback_rules": [],
    "steps": [
        {"id": "S1", "title": "实现", "role": "dev", "depends_on": []},
    ],
}


def _conn(tmp_path):
    return connect(str(tmp_path / "budget.db"))


def _seed_run(conn, run_id="R1", *, status="running", task_id="T1"):
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES (?,?,?,?,?)", (task_id, "t", "in_progress", now, now))
    conn.execute(
        "INSERT INTO runs (id,role_slug,task_id,status,started_at) "
        "VALUES (?,?,?,?,?)", (run_id, "dev", task_id, status, now))
    conn.commit()


def _use(conn, run_id, total_tokens, *, task_id="T1"):
    tokens.record(conn, "dev", task_id, run_id, {"input_tokens": total_tokens})


def _seed_task(conn, task_id="T1"):
    now = now_iso()
    conn.execute(
        "INSERT OR IGNORE INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES (?,?,?,?,?)", (task_id, "t", "in_progress", now, now))
    conn.commit()


def _seed_run_row(conn, run_id, *, task_id="T1", step_id=None,
                  workflow_id=None, status="running"):
    _seed_task(conn, task_id)
    conn.execute(
        "INSERT INTO runs (id,role_slug,task_id,status,started_at,step_id,"
        "workflow_id) VALUES (?,?,?,?,?,?,?)",
        (run_id, "dev", task_id, status, now_iso(), step_id, workflow_id))
    conn.commit()


def _seed_step(conn, step_id, *, workflow_id="W1", loop_id=None,
               body_step_id=None, slice_kind="plain"):
    conn.execute(
        "INSERT OR IGNORE INTO workflow_steps (workflow_id, step_id, title, "
        "role_slug, loop_id, body_step_id, slice_kind, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (workflow_id, step_id, step_id, "dev", loop_id, body_step_id,
         slice_kind, now_iso()))
    conn.commit()


def _audit_actions(conn) -> list[str]:
    return [row["action"] for row in conn.execute(
        "SELECT action FROM audit ORDER BY id")]


# ---------------------------------------------------------------------------
# Pure policy seam
# ---------------------------------------------------------------------------


def test_run_budget_state_is_pure_and_threshold_driven():
    assert policy.run_budget_state(10, 0) == policy.RUN_BUDGET_DISABLED
    assert policy.run_budget_state(10, 100) == policy.RUN_BUDGET_OK
    assert policy.run_budget_state(79, 100) == policy.RUN_BUDGET_OK
    assert policy.run_budget_state(80, 100) == policy.RUN_BUDGET_WARNING
    assert policy.run_budget_state(99, 100) == policy.RUN_BUDGET_WARNING
    assert policy.run_budget_state(100, 100) == policy.RUN_BUDGET_EXCEEDED
    assert policy.run_budget_state(101, 100) == policy.RUN_BUDGET_EXCEEDED
    assert policy.run_budget_state(80, 100, warn_ratio=0.9) == policy.RUN_BUDGET_OK


# ---------------------------------------------------------------------------
# Shadow mode: audit only, never mutate the Run
# ---------------------------------------------------------------------------


def test_below_budget_run_is_unchanged(tmp_path):
    conn = _conn(tmp_path)
    _seed_run(conn)
    _use(conn, "R1", 50)

    result = run_budget.evaluate(
        conn, "R1", budget=100, mode="shadow", warn_ratio=0.8)

    assert result["state"] == policy.RUN_BUDGET_OK
    assert conn.execute(
        "SELECT status FROM runs WHERE id='R1'").fetchone()["status"] == "running"
    assert _audit_actions(conn) == []
    assert human_todos_service.list_open(conn) == []
    conn.close()


def test_shadow_warning_only_audits(tmp_path):
    conn = _conn(tmp_path)
    _seed_run(conn)
    _use(conn, "R1", 85)

    result = run_budget.evaluate(
        conn, "R1", budget=100, mode="shadow", warn_ratio=0.8)

    assert result["state"] == policy.RUN_BUDGET_WARNING
    assert "run.token_budget_warning" in _audit_actions(conn)
    assert conn.execute(
        "SELECT status FROM runs WHERE id='R1'").fetchone()["status"] == "running"
    conn.close()


def test_shadow_exceeded_only_audits(tmp_path):
    conn = _conn(tmp_path)
    _seed_run(conn)
    _use(conn, "R1", 120)

    result = run_budget.evaluate(
        conn, "R1", budget=100, mode="shadow", warn_ratio=0.8)

    assert result["state"] == policy.RUN_BUDGET_EXCEEDED
    assert "run.token_budget_exceeded" in _audit_actions(conn)
    assert conn.execute(
        "SELECT status, failure_class FROM runs WHERE id='R1'").fetchone()[
            "status"] == "running"
    assert human_todos_service.list_open(conn) == []
    conn.close()


# ---------------------------------------------------------------------------
# Enforce mode: fail, skip automatic recovery, raise one HumanTodo
# ---------------------------------------------------------------------------


def test_enforce_marks_failed_and_raises_one_l3_ops_todo(tmp_path):
    conn = _conn(tmp_path)
    _seed_run(conn)
    _use(conn, "R1", 120)

    result = run_budget.evaluate(
        conn, "R1", budget=100, mode="enforce", warn_ratio=0.8)

    assert result["state"] == policy.RUN_BUDGET_EXCEEDED
    run = conn.execute(
        "SELECT status, failure_class, ended_at FROM runs WHERE id='R1'"
    ).fetchone()
    assert run["status"] == "failed"
    assert run["failure_class"] == "token_budget_exceeded"
    assert run["ended_at"]
    assert "run.token_budget_exceeded" in _audit_actions(conn)

    todos = [todo for todo in human_todos_service.list_open(conn)
             if todo.source == "run_budget"]
    assert len(todos) == 1
    todo = todos[0]
    assert todo.kind.value == "l3_ops"
    assert (todo.object_type, todo.object_id, todo.action) == (
        "run", "R1", "raise_budget")
    assert "预算" in todo.title
    assert "拆分" in todo.expected_action

    # A second evaluation must not duplicate the todo.
    run_budget.evaluate(
        conn, "R1", budget=100, mode="enforce", warn_ratio=0.8)
    assert len([todo for todo in human_todos_service.list_open(conn)
                if todo.source == "run_budget"]) == 1
    conn.close()


def test_disabled_budget_is_a_no_op(tmp_path):
    conn = _conn(tmp_path)
    _seed_run(conn)
    _use(conn, "R1", 10_000)

    assert run_budget.evaluate(
        conn, "R1", budget=0, mode="enforce")["state"] == policy.RUN_BUDGET_DISABLED
    assert conn.execute(
        "SELECT status FROM runs WHERE id='R1'").fetchone()["status"] == "running"
    assert _audit_actions(conn) == []
    conn.close()


# ---------------------------------------------------------------------------
# Automatic recovery must not retry a budget-exceeded Run
# ---------------------------------------------------------------------------


def test_budget_failure_skips_run_auto_recovery(tmp_path):
    db_path = str(tmp_path / "recovery.db")
    conn = connect(db_path)
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','t','in_progress',?,?)", (now, now))
    conn.execute(
        "INSERT INTO runs (id,role_slug,task_id,status,started_at,ended_at,"
        "failure_class) VALUES ('R1','dev','T1','failed',?,?,"
        "'token_budget_exceeded')", (now, now))
    conn.commit()

    Scheduler(db_path, orchestrator=None)._recover_failed_runs(conn)

    assert conn.execute(
        "SELECT COUNT(*) AS n FROM runs WHERE task_id='T1'").fetchone()["n"] == 1
    assert conn.execute(
        "SELECT recovery_exhausted FROM runs WHERE id='R1'").fetchone()[
            "recovery_exhausted"] == 1
    conn.close()


def test_budget_failure_does_not_retry_a_workflow_step(tmp_path):
    conn = _conn(tmp_path)
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','t','todo',?,?)", (now, now))
    wf = wf_service.create_workflow(conn, "T1", WF)
    step_id = wf["steps"][0]["step_id"]
    conn.execute(
        "UPDATE workflow_steps SET status='running', run_id='R1' "
        "WHERE workflow_id=? AND step_id=?", (wf["id"], step_id))
    conn.execute(
        "INSERT INTO runs (id,role_slug,task_id,status,step_id,workflow_id,started_at) "
        "VALUES ('R1','dev','T1','failed',?,?,?)",
        (step_id, wf["id"], now))
    conn.commit()

    workflow_execution.fail_step(
        conn, wf["id"], step_id, "token budget exceeded", "agent_error",
        failure_class="token_budget_exceeded")

    step = conn.execute(
        "SELECT status, recovery_count FROM workflow_steps "
        "WHERE workflow_id=? AND step_id=?", (wf["id"], step_id)).fetchone()
    assert step["status"] == "failed"
    assert step["recovery_count"] == 1
    assert conn.execute(
        "SELECT status FROM runs WHERE id='R1'").fetchone()["status"] == "failed"
    conn.close()


@pytest.mark.parametrize("failure_class", [
    "slice_token_budget_exceeded",
    "logical_step_token_budget_exceeded",
])
def test_aggregate_budget_failure_does_not_retry_a_workflow_step(
        tmp_path, failure_class):
    conn = _conn(tmp_path)
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','t','todo',?,?)", (now, now))
    wf = wf_service.create_workflow(conn, "T1", WF)
    step_id = wf["steps"][0]["step_id"]
    conn.execute(
        "UPDATE workflow_steps SET status='running', run_id='R1' "
        "WHERE workflow_id=? AND step_id=?", (wf["id"], step_id))
    conn.execute(
        "INSERT INTO runs (id,role_slug,task_id,status,step_id,workflow_id,started_at) "
        "VALUES ('R1','dev','T1','failed',?,?,?)",
        (step_id, wf["id"], now))
    conn.commit()

    workflow_execution.fail_step(
        conn, wf["id"], step_id, "aggregate budget exceeded", "agent_error",
        failure_class=failure_class)

    step = conn.execute(
        "SELECT status, recovery_count FROM workflow_steps "
        "WHERE workflow_id=? AND step_id=?", (wf["id"], step_id)).fetchone()
    assert step["status"] == "failed"
    assert step["recovery_count"] == 1
    conn.close()


# ---------------------------------------------------------------------------
# Aggregate usage: per Slice (all Runs) and per Logical Step (all Cycles)
# ---------------------------------------------------------------------------


def test_slice_usage_sums_every_run_for_the_step(tmp_path):
    conn = _conn(tmp_path)
    _seed_run_row(conn, "R1", step_id="S1", workflow_id="W1")
    _seed_run_row(conn, "R2", step_id="S1", workflow_id="W1")
    _seed_run_row(conn, "R3", step_id="S2", workflow_id="W1")
    _use(conn, "R1", 30)
    _use(conn, "R2", 20)
    _use(conn, "R3", 99)

    assert run_budget.slice_total(conn, "T1", "S1") == 50
    conn.close()


def test_slice_usage_includes_a_loop_header_slice(tmp_path):
    conn = _conn(tmp_path)
    _seed_step(conn, "L1", loop_id="L1", slice_kind="loop_header")
    _seed_run_row(conn, "R1", step_id="L1", workflow_id="W1")
    _use(conn, "R1", 70)

    assert run_budget.slice_total(conn, "T1", "L1") == 70
    conn.close()


def test_logical_step_usage_sums_across_cycles(tmp_path):
    conn = _conn(tmp_path)
    _seed_step(conn, "L1.c1.B1", loop_id="L1", body_step_id="B1",
               slice_kind="loop_body")
    _seed_step(conn, "L1.c2.B1", loop_id="L1", body_step_id="B1",
               slice_kind="loop_body")
    _seed_step(conn, "L1.c1.B2", loop_id="L1", body_step_id="B2",
               slice_kind="loop_body")
    _seed_run_row(conn, "R1", step_id="L1.c1.B1", workflow_id="W1")
    _seed_run_row(conn, "R2", step_id="L1.c2.B1", workflow_id="W1")
    _seed_run_row(conn, "R3", step_id="L1.c1.B2", workflow_id="W1")
    _use(conn, "R1", 40)
    _use(conn, "R2", 60)
    _use(conn, "R3", 999)

    assert run_budget.logical_step_total(conn, "T1", "L1", "B1") == 100
    conn.close()


# ---------------------------------------------------------------------------
# Aggregate budget: shadow audits, enforce fails and escalates once
# ---------------------------------------------------------------------------


def test_slice_budget_shadow_audits_but_keeps_runs_running(tmp_path):
    conn = _conn(tmp_path)
    _seed_run_row(conn, "R1", step_id="S1", workflow_id="W1")
    _seed_run_row(conn, "R2", step_id="S1", workflow_id="W1")
    _use(conn, "R1", 60)
    _use(conn, "R2", 60)

    result = run_budget.evaluate_aggregates(
        conn, "R2", slice_budget=100, logical_step_budget=0, mode="shadow")

    assert result["slice"]["state"] == policy.RUN_BUDGET_EXCEEDED
    assert "slice.token_budget_exceeded" in _audit_actions(conn)
    assert conn.execute(
        "SELECT status FROM runs WHERE id='R2'").fetchone()["status"] == "running"
    assert human_todos_service.list_open(conn) == []
    conn.close()


def test_slice_budget_enforce_fails_the_run_and_escalates_once(tmp_path):
    conn = _conn(tmp_path)
    _seed_run_row(conn, "R1", step_id="S1", workflow_id="W1")
    _seed_run_row(conn, "R2", step_id="S1", workflow_id="W1")
    _use(conn, "R1", 60)
    _use(conn, "R2", 60)

    result = run_budget.evaluate_aggregates(
        conn, "R2", slice_budget=100, logical_step_budget=0, mode="enforce")

    assert result["slice"]["state"] == policy.RUN_BUDGET_EXCEEDED
    assert result["slice"]["failed"] is True
    run = conn.execute(
        "SELECT status, failure_class FROM runs WHERE id='R2'").fetchone()
    assert run["status"] == "failed"
    assert run["failure_class"] == "slice_token_budget_exceeded"
    assert "slice.token_budget_exceeded" in _audit_actions(conn)

    todos = [todo for todo in human_todos_service.list_open(conn)
             if todo.source == "run_budget"]
    assert len(todos) == 1
    todo = todos[0]
    assert todo.kind.value == "l3_ops"
    assert (todo.object_type, todo.object_id, todo.action) == (
        "slice", "T1:S1", "raise_budget")
    assert "Slice" in todo.title
    assert "拆分" in todo.expected_action

    # A retry of the same evaluation must not duplicate the audit or the todo.
    run_budget.evaluate_aggregates(
        conn, "R2", slice_budget=100, logical_step_budget=0, mode="enforce")
    assert _audit_actions(conn).count("slice.token_budget_exceeded") == 1
    assert len([todo for todo in human_todos_service.list_open(conn)
                if todo.source == "run_budget"]) == 1
    conn.close()


def test_logical_step_budget_enforce_fails_and_escalates_once(tmp_path):
    conn = _conn(tmp_path)
    _seed_step(conn, "L1.c1.B1", loop_id="L1", body_step_id="B1",
               slice_kind="loop_body")
    _seed_step(conn, "L1.c2.B1", loop_id="L1", body_step_id="B1",
               slice_kind="loop_body")
    _seed_run_row(conn, "R1", step_id="L1.c1.B1", workflow_id="W1")
    _seed_run_row(conn, "R2", step_id="L1.c2.B1", workflow_id="W1")
    _use(conn, "R1", 60)
    _use(conn, "R2", 60)

    result = run_budget.evaluate_aggregates(
        conn, "R2", slice_budget=0, logical_step_budget=100, mode="enforce")

    assert result["logical_step"]["state"] == policy.RUN_BUDGET_EXCEEDED
    assert result["logical_step"]["failed"] is True
    run = conn.execute(
        "SELECT status, failure_class FROM runs WHERE id='R2'").fetchone()
    assert run["status"] == "failed"
    assert run["failure_class"] == "logical_step_token_budget_exceeded"
    assert "logical_step.token_budget_exceeded" in _audit_actions(conn)

    todos = [todo for todo in human_todos_service.list_open(conn)
             if todo.source == "run_budget"]
    assert len(todos) == 1
    assert (todos[0].object_type, todos[0].object_id,
            todos[0].action) == (
                "logical_step", "T1:L1:B1", "raise_budget")
    assert "Logical Step" in todos[0].title
    conn.close()


def test_aggregate_budget_disabled_is_a_no_op(tmp_path):
    conn = _conn(tmp_path)
    _seed_run_row(conn, "R1", step_id="S1", workflow_id="W1")
    _use(conn, "R1", 10_000)

    result = run_budget.evaluate_aggregates(
        conn, "R1", slice_budget=0, logical_step_budget=0, mode="enforce")

    assert result["slice"] is None
    assert result["logical_step"] is None
    assert conn.execute(
        "SELECT status FROM runs WHERE id='R1'").fetchone()["status"] == "running"
    assert _audit_actions(conn) == []
    assert human_todos_service.list_open(conn) == []
    conn.close()


def test_aggregate_budget_ignores_a_run_without_a_step(tmp_path):
    conn = _conn(tmp_path)
    _seed_run_row(conn, "R1")
    _use(conn, "R1", 10_000)

    result = run_budget.evaluate_aggregates(
        conn, "R1", slice_budget=100, logical_step_budget=100, mode="enforce")

    assert result["slice"] is None
    assert result["logical_step"] is None
    assert conn.execute(
        "SELECT status FROM runs WHERE id='R1'").fetchone()["status"] == "running"
    conn.close()
