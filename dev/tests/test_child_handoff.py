"""Child result handoff: audience routing and publisher delivery."""
from __future__ import annotations

import json

import pytest

from anvil.db import connect
from anvil.services import child_handoff
from anvil.util import now_iso


def _role(conn, slug: str, *, enabled: int = 1) -> None:
    now = now_iso()
    conn.execute(
        "INSERT OR REPLACE INTO roles (slug,display_name,home_path,"
        "definition_json,created_at,updated_at,enabled) "
        "VALUES (?,?,?,'{}',?,?,?)",
        (slug, slug.upper(), f"/tmp/{slug}", now, now, enabled))


def _task(conn, tid: str, *, status: str = "in_progress") -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES (?,?,?,?,?)", (tid, tid, status, now, now))


def _workflow(conn, wid: str, tid: str, *, status: str = "running") -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO workflows (id,task_id,definition_json,status,created_at,"
        "updated_at) VALUES (?,?,'{}',?,?,?)", (wid, tid, status, now, now))


def _step(conn, wid: str, sid: str, role: str, *, status: str = "running") -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id,step_id,title,role_slug,status,"
        "gate,kind,updated_at) VALUES (?,?,?,?,?,0,'task',?)",
        (wid, sid, sid, role, status, now))


def _delegation(conn, cid: str, *, created_by: str = "agent:owner",
                assignee: str = "worker", status: str = "in_review",
                step_id: str = "S1",
                parent_workflow_id: str | None = "W1") -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,type,parent_id,parent_step_id,"
        "parent_workflow_id,assignee,created_by,created_at,updated_at) "
        "VALUES (?,?,?,'delegation','T1',?,?,?,?,?,?)",
        (cid, cid, status, step_id, parent_workflow_id, assignee,
         created_by, now, now))


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "handoff.db"))
    for slug in ("owner", "worker", "newer", "other"):
        _role(c, slug)
    _task(c, "T1")
    _workflow(c, "W1", "T1")
    _step(c, "W1", "S1", "owner")
    c.commit()
    try:
        yield c
    finally:
        c.close()


def test_agent_publisher_routes_to_parent_step_role(conn):
    _delegation(conn, "D1")
    conn.commit()
    handoff = child_handoff.route(conn, {"id": "D1", "type": "delegation",
        "parent_id": "T1", "parent_step_id": "S1",
        "parent_workflow_id": "W1", "assignee": "worker",
        "created_by": "agent:owner", "status": "in_review"})
    assert handoff.audience == "publisher"
    assert handoff.publisher == "owner"
    assert (handoff.workflow_id, handoff.step_id) == ("W1", "S1")


def test_current_step_role_wins_after_rebinding(conn):
    conn.execute(
        "UPDATE workflow_steps SET role_slug='newer' "
        "WHERE workflow_id='W1' AND step_id='S1'")
    conn.commit()
    handoff = child_handoff.route(conn, {"id": "D1", "type": "delegation",
        "parent_id": "T1", "parent_step_id": "S1",
        "parent_workflow_id": "W1", "assignee": "worker",
        "created_by": "agent:owner", "status": "in_review"})
    assert handoff.audience == "publisher"
    assert handoff.publisher == "newer"


def test_human_legacy_publisher_stays_human(conn):
    handoff = child_handoff.route(conn, {"id": "D1", "type": "delegation",
        "parent_id": "T1", "parent_step_id": "S1",
        "parent_workflow_id": "W1", "assignee": "worker",
        "created_by": "human", "status": "in_review"})
    # The parent step role exists, so the current publisher is the role.
    assert handoff.audience == "publisher"
    assert handoff.publisher == "owner"

    handoff = child_handoff.route(conn, {"id": "D2", "type": "delegation",
        "parent_id": "T1", "assignee": "worker", "created_by": None,
        "status": "in_review"})
    assert handoff.audience == "human"


def test_self_delegation_falls_back_to_human(conn):
    conn.execute(
        "UPDATE workflow_steps SET role_slug='worker' "
        "WHERE workflow_id='W1' AND step_id='S1'")
    conn.commit()
    handoff = child_handoff.route(conn, {"id": "D1", "type": "delegation",
        "parent_id": "T1", "parent_step_id": "S1",
        "parent_workflow_id": "W1", "assignee": "worker",
        "created_by": "agent:worker", "status": "in_review"})
    assert handoff.audience == "human"
    assert handoff.reason == "self_delegation"


def test_unavailable_publisher_is_ops(conn):
    handoff = child_handoff.route(conn, {"id": "D1", "type": "delegation",
        "parent_id": "T1", "parent_step_id": "SOLD",
        "parent_workflow_id": "W-old", "assignee": "worker",
        "created_by": "agent:ghost", "status": "in_review"})
    assert handoff.audience == "ops"
    assert handoff.reason == "publisher_unavailable"


def test_parent_resolution_falls_back_to_latest_running_workflow(conn):
    handoff = child_handoff.route(conn, {"id": "D1", "type": "delegation",
        "parent_id": "T1", "parent_step_id": "S1",
        "parent_workflow_id": "W-old", "assignee": "worker",
        "created_by": "agent:owner", "status": "in_review"})
    assert handoff.audience == "publisher"
    assert handoff.workflow_id == "W1"
    assert handoff.publisher == "owner"


def _claim(conn, tid: str, summary: str) -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO task_role_claims (task_id,role_slug,status,summary,"
        "submitted_at,updated_at) VALUES (?,'worker','submitted',?,?,?)",
        (tid, summary, now, now))


def test_submitted_notifies_publisher_and_aggregates_siblings(conn):
    _delegation(conn, "D1")
    _delegation(conn, "D2")
    _claim(conn, "D1", "PoC 可复现")
    conn.commit()

    handoff = child_handoff.notify(
        conn, {"id": "D1", "type": "delegation", "parent_id": "T1",
               "parent_step_id": "S1", "parent_workflow_id": "W1",
               "assignee": "worker", "created_by": "agent:owner",
               "status": "in_review", "title": "D1"},
        "submitted", actor="worker", summary="PoC 可复现")

    assert handoff.audience == "publisher"
    wake = conn.execute(
        "SELECT reason, note FROM wake_requests WHERE status='pending' "
        "AND task_id='T1' AND step_id='S1'").fetchone()
    assert wake is not None and wake["reason"] == "delegation.submitted"
    assert "PoC 可复现" in wake["note"]
    assert "D1" in wake["note"] and "D2" in wake["note"]


def test_ensure_wake_is_idempotent(conn):
    _delegation(conn, "D1")
    _claim(conn, "D1", "done")
    conn.commit()
    child = {"id": "D1", "type": "delegation", "parent_id": "T1",
             "parent_step_id": "S1", "parent_workflow_id": "W1",
             "assignee": "worker", "created_by": "agent:owner",
             "status": "in_review"}

    assert child_handoff.ensure_wake(conn, child) is True
    assert child_handoff.ensure_wake(conn, child) is False
    row = conn.execute(
        "SELECT payload_json FROM audit WHERE action='delegation.handoff_ensured' "
        "ORDER BY id DESC LIMIT 1").fetchone()
    assert json.loads(row["payload_json"])["child_id"] == "D1"


def test_ops_alert_creates_l3_todo_not_human_gate(conn):
    child = {"id": "D1", "type": "delegation", "parent_id": "T1",
             "parent_step_id": "S-old", "parent_workflow_id": "W-old",
             "assignee": "worker", "created_by": "agent:ghost",
             "status": "in_review", "title": "D1"}
    conn.execute(
        "INSERT INTO tasks (id,title,status,type,parent_id,parent_step_id,"
        "assignee,created_by,created_at,updated_at) "
        "VALUES ('D1','D1','in_review','delegation','T1','S-old','worker',"
        "'agent:ghost',?,?)", (now_iso(), now_iso()))
    conn.commit()

    handoff = child_handoff.ops_alert(conn, child, "submitted", "result")
    assert handoff.audience == "ops"
    todo = conn.execute(
        "SELECT kind, action, state FROM human_todos WHERE object_id='D1' "
        "ORDER BY created_at DESC LIMIT 1").fetchone()
    assert todo is not None
    assert (todo["kind"], todo["action"], todo["state"]) == (
        "l3_ops", "repair", "open")


def test_dispatch_route_uses_requester(conn):
    conn.execute(
        "INSERT INTO tasks (id,title,status,type,parent_id,created_at,updated_at) "
        "VALUES ('DSP','dispatch','done','dispatch','T1',?,?)",
        (now_iso(), now_iso()))
    conn.execute(
        "INSERT INTO task_dispatches (id,source_task_id,source_workflow_id,"
        "source_step_id,target_task_id,target_role,requested_by,reason_code,"
        "reason_json,status,created_at,updated_at) "
        "VALUES ('DP1','T1','W1','S1','DSP','worker','owner','explicit','{}',"
        "'open',?,?)", (now_iso(), now_iso()))
    conn.commit()
    handoff = child_handoff.route(conn, {"id": "DSP", "type": "dispatch"})
    assert handoff.audience == "publisher"
    assert handoff.publisher == "owner"
    assert handoff.step_id == "S1"
