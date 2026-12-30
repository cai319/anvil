"""#306: claim work class and reserved closeout capacity.

Exercises the claim seam directly (no HTTP): explicit/default work classes, the
reserved slot at role and runtime levels, the system-wide cap for every class,
the structured denial facts, and the scheduler passing `closeout` for orphaned
delegation work.
"""
from __future__ import annotations

import json

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import governance
from anvil.services import roles as roles_service
from anvil.services import runs as runs_service
from anvil.services import tasks as tasks_service
from anvil.services import workflow as workflow_service
from anvil.util import ConflictError, now_iso


def _role(conn, slug: str, *, runtime: str = "claude-code",
          max_parallel: int = 2) -> None:
    roles_service.create(conn, slug=slug, display_name=slug.upper(), definition={
        "runtime": {"id": runtime},
        "concurrency": {"max_parallel": max_parallel},
        "workspace": {"repos": []},
    })


@pytest.fixture
def env(tmp_path, monkeypatch):
    data = tmp_path / "data"
    for name in ("DATA_DIR", "AGENTS_DIR", "TASK_WORKSPACES_DIR", "SANDBOX_DIR"):
        if hasattr(config, name):
            monkeypatch.setattr(config, name, data / name.lower())
    monkeypatch.setattr(config, "AUTO_DISPATCH", False)
    conn = connect(str(tmp_path / "claim_work_class.db"))
    _role(conn, "worker")
    try:
        yield conn
    finally:
        conn.close()


def _task(conn, tid: str, **kw):
    kw.setdefault("created_by", "human")
    return tasks_service.create(conn, id=tid, title=tid, **kw)


def _running_run(conn, role: str, task_id: str) -> str:
    """Seed a task with one running run so it consumes the role/runtime pool."""
    _task(conn, task_id)
    run = runs_service.create_run(conn, role, task_id)
    runs_service.set_status(conn, run["id"], "running", from_statuses=("created",))
    return run["id"]


def _claim_audit(conn, task_id: str) -> dict:
    row = conn.execute(
        "SELECT payload_json FROM audit WHERE task_id=? AND action='claim' "
        "ORDER BY id DESC LIMIT 1", (task_id,)).fetchone()
    assert row is not None
    return json.loads(row["payload_json"])


def test_absent_work_class_defaults_to_execution(env):
    conn = env
    _task(conn, "T-DEFAULT")

    tasks_service.claim(conn, "T-DEFAULT", "worker")

    assert _claim_audit(conn, "T-DEFAULT")["work_class"] == "execution"


def test_role_reserved_slot_denies_execution_allows_closeout(env):
    conn = env
    # Saturate the role's execution cap (max_parallel 2) with execution runs.
    _running_run(conn, "worker", "T-ACTIVE-1")
    _running_run(conn, "worker", "T-ACTIVE-2")
    _task(conn, "T-EXEC")
    _task(conn, "T-CLOSE")
    _task(conn, "T-VERIFY")

    with pytest.raises(governance.ClaimDenied) as raised:
        # work class absent -> execution; it has no reserved slot.
        tasks_service.claim(conn, "T-EXEC", "worker")

    denial = raised.value
    assert isinstance(denial, ConflictError)
    facts = denial.facts
    assert facts["work_class"] == "execution"
    assert facts["pool"] == "role"
    assert facts["pool_name"] == "role:worker"
    assert facts["current"] == 2
    assert facts["limit"] == 2
    assert facts["occupants"] == {
        "roles": ["worker"], "runtimes": ["claude-code"]}
    assert "role worker concurrency limit 2 reached" in facts["message"]

    # The reserved slots let closeout and verification claim while execution
    # is saturated (role cap 2 + 1 reserved slot).
    assert tasks_service.claim(
        conn, "T-CLOSE", "worker", work_class="closeout")["assignee"] == "worker"
    assert tasks_service.claim(
        conn, "T-VERIFY", "worker", work_class="verification")["assignee"] == "worker"


def test_runtime_reserved_slot_denies_execution_allows_closeout(env):
    conn = env
    _role(conn, "wide", runtime="rt-2", max_parallel=10)
    governance.set_setting(conn, "max_parallel_runtime", 2)
    # Saturate the runtime execution cap (2) with execution runs.
    _running_run(conn, "wide", "T-RT-ACTIVE-1")
    _running_run(conn, "wide", "T-RT-ACTIVE-2")
    _task(conn, "T-RT-EXEC")
    _task(conn, "T-RT-CLOSE")

    with pytest.raises(governance.ClaimDenied) as raised:
        tasks_service.claim(conn, "T-RT-EXEC", "wide")

    facts = raised.value.facts
    assert facts["work_class"] == "execution"
    assert facts["pool"] == "runtime"
    assert facts["pool_name"] == "runtime:rt-2"
    assert facts["current"] == 2
    assert facts["limit"] == 2
    assert facts["occupants"] == {"roles": ["wide"], "runtimes": ["rt-2"]}
    assert "runtime rt-2 concurrency limit 2 reached" in facts["message"]

    # One reserved runtime slot lets the closeout claim through.
    assert tasks_service.claim(
        conn, "T-RT-CLOSE", "wide", work_class="closeout")["assignee"] == "wide"


def test_system_cap_still_applies_to_closeout(env):
    conn = env
    _role(conn, "solo", runtime="rt-3", max_parallel=10)
    governance.set_setting(conn, "max_parallel_system", 1)
    _running_run(conn, "solo", "T-SYS-ACTIVE")
    _task(conn, "T-SYS-CLOSE")

    with pytest.raises(governance.ClaimDenied) as raised:
        tasks_service.claim(conn, "T-SYS-CLOSE", "solo", work_class="closeout")

    facts = raised.value.facts
    assert facts["work_class"] == "closeout"
    assert facts["pool"] == "system"
    assert facts["pool_name"] == "system"
    assert facts["current"] == 1
    assert facts["limit"] == 1
    assert set(facts["occupants"]["roles"]) == {"solo"}


def test_unknown_work_class_is_rejected_as_a_denial(env):
    conn = env
    _task(conn, "T-BAD")

    with pytest.raises(governance.ClaimDenied) as raised:
        tasks_service.claim(conn, "T-BAD", "worker", work_class="overtime")

    assert raised.value.facts["pool"] == "invalid"


def test_delegation_closeout_is_derived_only_with_a_terminal_parent(env):
    conn = env
    parent = _task(
        conn, "P1", assignees=["worker"], planner="worker")
    wf = workflow_service.create_workflow(
        conn, "P1", {"steps": [{"id": "S1", "title": "step", "role": "worker"}]})
    conn.execute(
        "UPDATE workflow_steps SET status='running', role_slug='worker', "
        "started_at=? WHERE workflow_id=? AND step_id='S1'",
        (now_iso(), wf["id"]))
    conn.commit()
    child = _task(
        conn, "D1", type="delegation", parent_id=parent["id"],
        parent_step_id="S1", assignee="worker", created_by="agent:worker")
    conn.commit()

    # Parent is still running: this is ordinary execution work.
    assert governance.resolve_work_class(
        conn, tasks_service.get(conn, "D1")) == "execution"

    # Parent execution is gone: the remaining child work is closeout.
    conn.execute("UPDATE workflows SET status='done' WHERE id=?", (wf["id"],))
    conn.commit()
    assert governance.resolve_work_class(
        conn, tasks_service.get(conn, "D1")) == "closeout"
    assert child["type"] == "delegation"


def test_scheduler_wakes_orphan_delegation_with_closeout_class(env):
    conn = env
    # Execution saturates the role's execution cap.
    _running_run(conn, "worker", "T-ACTIVE-1")
    _running_run(conn, "worker", "T-ACTIVE-2")
    _task(conn, "T-EXEC")

    parent = _task(conn, "P2", assignees=["worker"], planner="worker")
    wf = workflow_service.create_workflow(
        conn, "P2", {"steps": [{"id": "S1", "title": "step", "role": "worker"}]})
    conn.execute(
        "UPDATE workflow_steps SET status='running', role_slug='worker', "
        "started_at=? WHERE workflow_id=? AND step_id='S1'",
        (now_iso(), wf["id"]))
    conn.commit()
    _task(conn, "D2", type="delegation", parent_id=parent["id"],
          parent_step_id="S1", assignee="worker", created_by="agent:worker")
    conn.execute("UPDATE workflows SET status='done' WHERE id=?", (wf["id"],))
    conn.commit()

    # An execution claim is denied at the same saturation...
    with pytest.raises(governance.ClaimDenied) as raised:
        tasks_service.claim(conn, "T-EXEC", "worker")
    assert raised.value.facts["work_class"] == "execution"

    # ...while the scheduler dispatches the orphaned delegation as closeout.
    result = governance.tick(conn, dispatch=True, plans_only=True)

    assert result["woken"] >= 1
    assert conn.execute(
        "SELECT 1 FROM runs WHERE task_id='D2' AND role_slug='worker' "
        "AND status='created'").fetchone() is not None


def test_mention_cannot_inherit_orphan_closeout_privileges(env):
    conn = env
    _running_run(conn, "worker", "T-MENTION-ACTIVE-1")
    _running_run(conn, "worker", "T-MENTION-ACTIVE-2")
    _task(conn, "P-MENTION")
    assert tasks_service.transition_task(
        conn, "P-MENTION", "done", from_statuses=("todo",))
    child = {"id": "D-MENTION", "type": "delegation", "parent_id": "P-MENTION"}
    assert governance.resolve_work_class(conn, child) == "closeout"
    result = governance.admission_gate(
        conn, child, "worker", communication=True, surface="mention.reply")
    assert not result.allowed
    assert result.facts["pool"] == "role"
    assert result.facts["work_class"] == "communication"
