"""Ticket #291: explicit acceptance step (``accepts_task``).

Model A: a terminal static decision step marked ``accepts_task`` turns human
approval into task acceptance. The behaviour is behind ``ACCEPTANCE_STEP_ENABLED``
(default off); with the flag off the old workflow-done -> in_review path is used.
"""
from __future__ import annotations

import json

import pytest

pytest.importorskip("anvil.main")

from anvil import config  # noqa: E402
from anvil.db import connect, open_conn  # noqa: E402
from anvil.services import workflow as wf_service  # noqa: E402
from anvil.util import ConflictError, now_iso  # noqa: E402
from tests.conftest import (  # noqa: E402
    API, auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)


ACCEPT_DEF = {
    "steps": [
        {"id": "S1", "title": "执行审计", "role": "dev"},
        {"id": "D", "title": "最终验收", "role": "qa", "kind": "decision",
         "depends_on": ["S1"], "on_reject": ["S1"],
         "accepts_task": True, "decision_authority": "human"},
    ]
}


def _open(app):
    return open_conn(app.state.db_path)


def test_acceptance_step_flag_is_registered_and_default_off():
    from anvil.services import features
    flags = {flag.key: flag for flag in features.FLAGS}
    assert flags["acceptance_step"].attr == "ACCEPTANCE_STEP_ENABLED"
    assert flags["acceptance_step"].category == "workflow"
    assert config.ACCEPTANCE_STEP_ENABLED is False


@pytest.fixture
async def seeded(client):
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    for slug in ("dev", "qa"):
        r = await client.post(f"{API}/roles", json=role_payload(slug),
                              headers=auth_headers())
        assert r.status_code in (200, 201), r.text


async def _setup(client, app, tid: str, *, definition=None, board=None,
                 flag=True) -> dict:
    """Create task + workflow, leave S1 approved and the decision step running.

    ``board``: None (board disabled), "incomplete", "unconfirmed", "completed".
    """
    payload = task_payload(id=tid, assignees=["dev", "qa"],
                           issue_board_enabled=board is not None)
    r = await client.post(f"{API}/tasks", json=payload, headers=auth_headers())
    assert r.status_code in (200, 201), r.text
    conn = _open(app)
    try:
        if board is not None:
            conn.execute(
                "INSERT INTO task_reviewers (task_id,role_slug,added_at) "
                "VALUES (?,?,?)", (tid, "qa", now_iso()))
        wf = wf_service.create_workflow(conn, tid, definition or ACCEPT_DEF)
        conn.execute(
            "UPDATE workflow_steps SET status='approved' WHERE workflow_id=? "
            "AND step_id='S1'", (wf["id"],))
        conn.execute(
            "UPDATE workflow_steps SET status='running' WHERE workflow_id=? "
            "AND step_id='D'", (wf["id"],))
        if board is not None:
            now = now_iso()
            status = "completed" if board in ("completed", "unconfirmed") else "in_progress"
            conn.execute(
                "INSERT INTO task_finding_boards (task_id,status,created_at,updated_at) "
                "VALUES (?,?,?,?) ON CONFLICT(task_id) DO UPDATE SET "
                "status=excluded.status, updated_at=excluded.updated_at",
                (tid, status, now, now))
            if board == "unconfirmed":
                conn.execute(
                    "INSERT INTO task_findings (id,task_id,author_role,title,status,"
                    "created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
                    ("F1", tid, "qa", "未确认问题", "submitted", now, now))
            elif board == "completed":
                conn.execute(
                    "INSERT INTO task_findings (id,task_id,author_role,title,status,"
                    "created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
                    ("F1", tid, "qa", "已确认问题", "confirmed", now, now))
        conn.commit()
    finally:
        conn.close()
    config.ACCEPTANCE_STEP_ENABLED = bool(flag)
    return {"task_id": tid, "workflow_id": wf["id"]}


async def _decide(client, setup: dict, *, approve: bool, role: str = "human",
                  **extra):
    headers = human_headers() if role == "human" else auth_headers(role)
    return await client.post(
        f"{API}/workflows/{setup['workflow_id']}/steps/D/decide",
        headers=headers, json={"approve": approve, **extra})


async def _task_status(app, tid: str) -> str:
    conn = _open(app)
    try:
        return conn.execute(
            "SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()["status"]
    finally:
        conn.close()


async def _step_status(app, wid: str, sid: str) -> str:
    conn = _open(app)
    try:
        return conn.execute(
            "SELECT status FROM workflow_steps WHERE workflow_id=? AND step_id=?",
            (wid, sid)).fetchone()["status"]
    finally:
        conn.close()


async def test_flag_off_keeps_existing_in_review_path(client, seeded, app):
    setup = await _setup(client, app, "T-ACC-OFF", flag=False)

    r = await _decide(client, setup, approve=True)
    assert r.status_code == 200, r.text
    # Flag off: accepts_task is inert, so the API must not advertise it.
    steps = {s["step_id"]: s for s in r.json()["steps"]}
    assert not steps["D"].get("accepts_task")
    # 旧路径：workflow done -> task in_review，等待任务级最终评审。
    assert await _task_status(app, setup["task_id"]) == "in_review"
    conn = _open(app)
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM audit WHERE task_id=? "
            "AND action='workflow.acceptance'",
            (setup["task_id"],)).fetchone()[0] == 0
    finally:
        conn.close()


async def test_ready_acceptance_completes_task_done(client, seeded, app):
    setup = await _setup(client, app, "T-ACC-OK")

    r = await _decide(client, setup, approve=True, feedback="验收通过")
    assert r.status_code == 200, r.text
    steps = {s["step_id"]: s for s in r.json()["steps"]}
    assert steps["D"]["accepts_task"] is True
    assert steps["S1"]["accepts_task"] is False
    assert await _step_status(app, setup["workflow_id"], "D") == "approved"
    assert await _task_status(app, setup["task_id"]) == "done"

    conn = _open(app)
    try:
        row = conn.execute(
            "SELECT action, payload_json FROM audit WHERE task_id=? "
            "AND action='workflow.acceptance' ORDER BY id DESC LIMIT 1",
            (setup["task_id"],)).fetchone()
        assert row is not None
        payload = json.loads(row["payload_json"])
        assert payload["task_id"] == setup["task_id"]
        assert payload["workflow_id"] == setup["workflow_id"]
        assert payload["step_id"] == "D"
        assert payload["actor"] == "human"
        assert payload["authority"] == "human"
        assert payload["packet_id"]
        assert payload["execution_no"] == 1
        assert payload["feedback"] == "验收通过"
        assert payload["readiness"]["ready"] is True
        assert payload["timestamp"]
    finally:
        conn.close()


async def test_incomplete_board_conflicts_without_state_change(client, seeded, app):
    setup = await _setup(client, app, "T-ACC-BOARD", board="incomplete")

    r = await _decide(client, setup, approve=True)
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert isinstance(detail, str) and detail
    assert await _task_status(app, setup["task_id"]) == "in_progress"
    assert await _step_status(app, setup["workflow_id"], "D") == "running"


async def test_unconfirmed_findings_conflict_without_state_change(client, seeded, app):
    setup = await _setup(client, app, "T-ACC-FIND", board="unconfirmed")

    r = await _decide(client, setup, approve=True)
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert isinstance(detail, str) and detail
    assert await _task_status(app, setup["task_id"]) == "in_progress"
    assert await _step_status(app, setup["workflow_id"], "D") == "running"


async def test_open_child_task_conflicts_without_state_change(client, seeded, app):
    setup = await _setup(client, app, "T-ACC-CHILD")
    conn = _open(app)
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO tasks (id,title,status,parent_id,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?)",
            ("T-ACC-CHILD-1", "子任务", "in_progress", setup["task_id"], now, now))
        conn.commit()
    finally:
        conn.close()

    r = await _decide(client, setup, approve=True)
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert isinstance(detail, str) and detail
    assert await _task_status(app, setup["task_id"]) == "in_progress"
    assert await _step_status(app, setup["workflow_id"], "D") == "running"


async def test_completed_board_allows_acceptance_done(client, seeded, app):
    setup = await _setup(client, app, "T-ACC-BOARD-OK", board="completed")

    r = await _decide(client, setup, approve=True)
    assert r.status_code == 200, r.text
    assert await _task_status(app, setup["task_id"]) == "done"


async def test_board_can_complete_when_only_acceptance_step_remains(
        client, seeded, app):
    """问题板必须先完成才能验收，因此只剩验收步骤时允许收口问题板。"""
    from anvil.services import findings as findings_service

    setup = await _setup(client, app, "T-ACC-BOARD-DONE", board="incomplete")
    conn = _open(app)
    try:
        board = findings_service.complete_board(
            conn, setup["task_id"], "qa", "全部发现已确认/分流")
    finally:
        conn.close()
    assert board["status"] == "completed"

    r = await _decide(client, setup, approve=True)
    assert r.status_code == 200, r.text
    assert await _task_status(app, setup["task_id"]) == "done"


async def test_rejection_reworks_and_keeps_task_in_progress(client, seeded, app):
    setup = await _setup(client, app, "T-ACC-REJECT")

    r = await _decide(client, setup, approve=False, feedback="证据不足")
    assert r.status_code == 200, r.text
    assert await _step_status(app, setup["workflow_id"], "S1") == "pending"
    assert await _step_status(app, setup["workflow_id"], "D") == "pending"
    assert await _task_status(app, setup["task_id"]) == "in_progress"


JOINT_DEF = {
    "steps": [
        {"id": "S1", "title": "执行审计", "role": "dev"},
        {"id": "D", "title": "最终验收", "role": "qa", "kind": "decision",
         "depends_on": ["S1"], "on_reject": ["S1"],
         "accepts_task": True, "decision_authority": "joint"},
    ]
}


PARALLEL_DEF = {
    "steps": [
        {"id": "S1", "title": "执行审计", "role": "dev"},
        {"id": "B", "title": "独立复核", "role": "dev"},
        {"id": "D", "title": "最终验收", "role": "qa", "kind": "decision",
         "depends_on": ["S1"], "on_reject": ["S1"],
         "accepts_task": True, "decision_authority": "human"},
    ]
}


async def test_acceptance_blocked_while_independent_parallel_step_incomplete(
        client, seeded, app):
    """「通过即结项」must not fire while a sibling step can still run."""
    setup = await _setup(client, app, "T-ACC-PAR", definition=PARALLEL_DEF)

    r = await _decide(client, setup, approve=True)
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert isinstance(detail, str) and detail
    assert "acceptance_blocked: " in detail
    assert await _task_status(app, setup["task_id"]) == "in_progress"
    assert await _step_status(app, setup["workflow_id"], "D") == "running"

    # Completing the independent sibling unlocks acceptance.
    conn = _open(app)
    try:
        conn.execute(
            "UPDATE workflow_steps SET status='approved' "
            "WHERE workflow_id=? AND step_id='B'", (setup["workflow_id"],))
        conn.commit()
    finally:
        conn.close()

    r = await _decide(client, setup, approve=True)
    assert r.status_code == 200, r.text
    assert await _task_status(app, setup["task_id"]) == "done"


async def test_joint_ai_only_recommends_until_human_approves(client, seeded, app):
    setup = await _setup(client, app, "T-ACC-JOINT", definition=JOINT_DEF)

    rec = await _decide(client, setup, approve=True, role="qa")
    assert rec.status_code == 200, rec.text
    assert await _task_status(app, setup["task_id"]) == "in_progress"
    assert await _step_status(app, setup["workflow_id"], "D") == "submitted"

    done = await _decide(client, setup, approve=True, role="human")
    assert done.status_code == 200, done.text
    assert await _task_status(app, setup["task_id"]) == "done"


# ---- definition validation ------------------------------------------------

@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "accept.db"))
    yield c
    c.close()


def _step(sid="S1", **kw):
    return {"id": sid, "title": sid, "role": "dev", **kw}


def _decision(sid="D", *, depends_on=("S1",), on_reject=("S1",), **kw):
    return {"id": sid, "title": sid, "role": "qa", "kind": "decision",
            "depends_on": list(depends_on), "on_reject": list(on_reject),
            "accepts_task": True, "decision_authority": "human", **kw}


def test_valid_acceptance_definition_is_accepted(conn):
    wf_service.validate_definition(conn, {"steps": [_step(), _decision()]})

    with pytest.raises(ConflictError, match="accepts_task.*decision"):
        wf_service.validate_definition(
            conn, {"steps": [_step(accepts_task=True)]})


def test_acceptance_requires_human_or_joint_authority(conn):
    with pytest.raises(ConflictError, match="human.*joint|authority"):
        wf_service.validate_definition(
            conn, {"steps": [_step(), _decision(decision_authority="ai")]})


def test_at_most_one_acceptance_step(conn):
    with pytest.raises(ConflictError, match="at most one"):
        wf_service.validate_definition(conn, {"steps": [
            _step(), _decision("D1"),
            _decision("D2", depends_on=("S1",), on_reject=("S1",)),
        ]})


def test_acceptance_step_must_be_terminal(conn):
    with pytest.raises(ConflictError, match="terminal"):
        wf_service.validate_definition(conn, {"steps": [
            _step(), _decision(),
            _step("S2", depends_on=["D"]),
        ]})


def test_acceptance_step_cannot_live_in_a_loop_body(conn):
    loop_body = _decision("L.c1.d", depends_on=("L",), on_reject=("L",))
    loop_body.update({"slice_kind": "loop_body", "loop_id": "L",
                      "loop_header_id": "L", "body_step_id": "d"})
    with pytest.raises(ConflictError, match="loop body"):
        wf_service.validate_definition(conn, {"steps": [
            _step("L", slice_kind="loop_header", loop_id="L"), loop_body,
        ]})
