"""委派工单：父 step 校验、step 收口门、派发者验收。"""
from __future__ import annotations

import sqlite3

import pytest

from tests.conftest import (
    API, auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)

from tests.api.conftest import agent_headers as _agent_headers

pytestmark = pytest.mark.usefixtures("client")

WF_TREE = {
    "steps": [
        {"id": "S1", "title": "执行", "role": "pm", "depends_on": []},
        {"id": "S2", "title": "验证", "role": "developer", "depends_on": ["S1"]},
    ],
}

# 父 step 由 developer 负责：pm/planner/human 都不是授权委派者。
# 每个角色都有步骤，任务参与者才能全部映射到 workflow。
WF_TREE_DEV = {
    "steps": [
        {"id": "S1", "title": "构造", "role": "developer", "depends_on": []},
        {"id": "S2", "title": "规划", "role": "planner", "depends_on": []},
        {"id": "S3", "title": "裁决", "role": "pm", "depends_on": []},
    ],
}


async def _seed(client):
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    for slug in ("pm", "developer", "other-role", "planner"):
        await client.post(f"{API}/roles", json=role_payload(slug), headers=auth_headers())


async def _workflow(client, app, tree=None, step_status: str = "running") -> str:
    tree = tree or WF_TREE
    assignees = sorted({s["role"] for s in tree["steps"]})
    await client.post(f"{API}/tasks", json=task_payload(
        id_="T-WF", assignees=assignees), headers=auth_headers())
    draft = await client.post(f"{API}/board/drafts", headers=auth_headers("pm"), json={
        "goal": "委派测试", "source_task": "T-WF", "kind": "workflow", "tree": tree})
    assert draft.status_code == 201, draft.text
    approved = await client.post(
        f"{API}/board/drafts/approve", headers=human_headers(),
        json={"draft_ids": [draft.json()["id"]]})
    assert approved.status_code == 200, approved.text
    wid = (await client.get(f"{API}/tasks/T-WF/workflow",
                            headers=auth_headers())).json()["id"]
    _set_step(app, wid, "S1", step_status)
    return wid


def _set_step(app, wid: str, step_id: str, status: str) -> None:
    conn = sqlite3.connect(app.state.db_path)
    try:
        conn.execute(
            "UPDATE workflow_steps SET status=? WHERE workflow_id=? AND step_id=?",
            (status, wid, step_id))
        conn.commit()
    finally:
        conn.close()


def _set_task_status(app, tid: str, status: str) -> None:
    conn = sqlite3.connect(app.state.db_path)
    try:
        conn.execute("UPDATE tasks SET status=? WHERE id=?", (status, tid))
        conn.commit()
    finally:
        conn.close()


async def _delegation(client, app, **kw):
    body = {
        "title": "构造 PoC",
        "parent_id": "T-WF",
        "parent_step_id": "S1",
        "assignee": "developer",
        "description": "输入：可疑模块；输出：PoC + 命令 + 输出",
        "acceptance": ["PoC 可复现"],
        "scope_paths": ["poc/"],
    }
    body.update(kw)
    return await client.post(
        f"{API}/tasks", json=body,
        headers=_agent_headers(app, "pm", "tok-delegator-pm"))


async def test_delegator_creates_delegation_with_parent_step(client, app):
    await _seed(client)
    await _workflow(client, app)
    r = await _delegation(client, app, due_at="2026-12-01T18:00:00+08:00")
    assert r.status_code == 201, r.text
    child = r.json()
    assert child["parent_id"] == "T-WF"
    assert child["parent_step_id"] == "S1"
    assert child["type"] == "delegation"
    assert child["created_by"] == "agent:pm"
    assert child["repo"] == "main-project"
    assert child["acceptance"] == ["PoC 可复现"]
    assert child["scope_paths"] == ["poc/"]
    assert child["due_at"] == "2026-12-01T18:00:00+08:00"

    listed = await client.get(
        f"{API}/tasks/T-WF/delegations", headers=auth_headers("pm"))
    assert listed.status_code == 200, listed.text
    row = next(x for x in listed.json() if x["id"] == child["id"])
    assert row["step_title"] == "执行"
    assert row["assignee"] == "developer"


async def test_duplicate_delegation_creation_is_idempotent(client, app):
    """agent 重试创建同一委派时返回已存在的工单，不落第二条。"""
    await _seed(client)
    await _workflow(client, app)
    first = await _delegation(client, app)
    assert first.status_code == 201, first.text
    second = await _delegation(client, app)
    assert second.status_code == 201, second.text
    assert second.json()["id"] == first.json()["id"]

    listed = await client.get(
        f"{API}/tasks/T-WF/delegations", headers=auth_headers("pm"))
    ids = [x["id"] for x in listed.json()]
    assert ids.count(first.json()["id"]) == 1


async def test_archived_delegation_is_hidden_from_parent_list(client, app):
    """归档的委派子任务不再出现在父任务的委派列表里。"""
    await _seed(client)
    await _workflow(client, app)
    created = await _delegation(client, app)
    assert created.status_code == 201, created.text
    tid = created.json()["id"]
    conn = sqlite3.connect(app.state.db_path)
    try:
        conn.execute(
            "UPDATE tasks SET status='done', archived_at=? WHERE id=?",
            ("2026-12-06T00:00:00+00:00", tid))
        conn.commit()
    finally:
        conn.close()

    listed = await client.get(
        f"{API}/tasks/T-WF/delegations", headers=auth_headers("pm"))
    assert listed.status_code == 200, listed.text
    assert tid not in [x["id"] for x in listed.json()]


async def test_missing_title_falls_back_to_description(client, app):
    """省略/占位标题不再落成 untitled。"""
    await _seed(client)
    await _workflow(client, app)
    r = await _delegation(client, app, title="untitled")
    assert r.status_code == 201, r.text
    title = r.json()["title"]
    assert title != "untitled"
    assert title.startswith("输入")


async def test_only_step_role_can_create_delegation(client, app):
    await _seed(client)
    await _workflow(client, app)
    # developer 是任务参与者但不是父 step（S1=pm）角色 → 拒绝并指路。
    r = await client.post(
        f"{API}/tasks", json={
            "title": "越权委派", "parent_id": "T-WF", "parent_step_id": "S1",
            "assignee": "developer",
        },
        headers=_agent_headers(app, "developer", "tok-other"),
    )
    assert r.status_code == 403
    assert "pm" in r.text  # 父 step 角色
    assert "anvil task create" in r.text  # 可执行命令
    assert "--parent-step S1" in r.text


async def test_delegation_allows_pending_parent_step(client, app):
    """父 step 仍为 pending（首次创建窗口）时允许委派，不再要求 running。"""
    await _seed(client)
    await _workflow(client, app, step_status="pending")
    r = await _delegation(client, app)
    assert r.status_code == 201, r.text
    assert r.json()["created_by"] == "agent:pm"


async def test_delegation_requires_parent_task(client, app):
    await _seed(client)
    r = await client.post(
        f"{API}/tasks", json={"title": "无父任务", "parent_step_id": "S1"},
        headers=auth_headers("pm"))
    assert r.status_code == 422


@pytest.mark.parametrize("status", ["submitted", "approved"])
async def test_delegation_rejected_when_step_window_closed(client, app, status):
    """父 step 已提交/通过 → 拒绝，并指路 reopen / artifact-sync。"""
    await _seed(client)
    await _workflow(client, app, step_status=status)
    r = await _delegation(client, app)
    assert r.status_code == 409, r.text
    assert "reopen" in r.text.lower()
    assert "artifact-sync" in r.text


def _delegation_rows(app) -> int:
    conn = sqlite3.connect(app.state.db_path)
    try:
        return conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE parent_id='T-WF' "
            "AND parent_step_id='S1'").fetchone()[0]
    finally:
        conn.close()


@pytest.mark.parametrize("role", ["pm", "planner"])
async def test_non_delegator_agent_gets_role_and_command(client, app, role):
    """父 step 由 developer 负责时，pm/planner 不能代建，需拿到角色+命令指路。"""
    await _seed(client)
    await _workflow(client, app, tree=WF_TREE_DEV)
    r = await client.post(
        f"{API}/tasks", json={
            "title": "代建委派", "parent_id": "T-WF", "parent_step_id": "S1",
            "assignee": "pm",
        },
        headers=_agent_headers(app, role, f"tok-{role}"),
    )
    assert r.status_code == 403, r.text
    assert "developer" in r.text  # 父 step 角色
    assert "anvil task create" in r.text
    assert "--parent-step S1" in r.text
    assert _delegation_rows(app) == 0  # 未产生代建 task 行


async def test_human_cannot_create_delegation(client, app):
    """人类不能代建委派；错误信息含父 step 角色与命令。"""
    await _seed(client)
    await _workflow(client, app, tree=WF_TREE_DEV)
    r = await client.post(
        f"{API}/tasks", json={
            "title": "人类代建", "parent_id": "T-WF", "parent_step_id": "S1",
            "assignee": "pm",
        },
        headers=human_headers(),
    )
    assert r.status_code == 403, r.text
    assert "developer" in r.text
    assert "anvil task create" in r.text
    assert "--parent-step S1" in r.text
    assert _delegation_rows(app) == 0


async def test_step_submit_waits_for_delegations(client, app):
    await _seed(client)
    wid = await _workflow(client, app)
    child = (await _delegation(client, app)).json()

    blocked = await client.post(
        f"{API}/workflows/{wid}/steps/S1/submit",
        headers=_agent_headers(app, "pm", "tok-delegator-pm"),
        json={"summary": "执行完成"},
    )
    assert blocked.status_code == 409
    assert "delegations not all done" in blocked.text

    _set_task_status(app, child["id"], "done")
    from anvil.services import task_workspace
    evidence_ref = ".anvil/evidence.md"
    target = task_workspace.path_for("T-WF") / evidence_ref
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("evidence", encoding="utf-8")
    ok = await client.post(
        f"{API}/workflows/{wid}/steps/S1/submit",
        headers=_agent_headers(app, "pm", "tok-delegator-pm"),
        json={"summary": "执行完成",
              "evidence": [{"kind": "file", "ref": evidence_ref}]},
    )
    assert ok.status_code == 200, ok.text


async def test_delegator_accepts_but_owner_cannot(client, app):
    await _seed(client)
    await _workflow(client, app)
    child = (await _delegation(client, app)).json()
    _set_task_status(app, child["id"], "in_review")

    own = await client.post(
        f"{API}/tasks/{child['id']}/delegation/accept",
        headers=_agent_headers(app, "developer", "tok-owner-dev"),
    )
    assert own.status_code == 403

    accepted = await client.post(
        f"{API}/tasks/{child['id']}/delegation/accept",
        headers=_agent_headers(app, "pm", "tok-delegator-pm"),
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "done"


async def test_delegator_rejects_with_feedback(client, app):
    await _seed(client)
    await _workflow(client, app)
    child = (await _delegation(client, app)).json()
    _set_task_status(app, child["id"], "in_review")

    rejected = await client.post(
        f"{API}/tasks/{child['id']}/delegation/reject",
        headers=_agent_headers(app, "pm", "tok-delegator-pm"),
        json={"feedback": "缺少命令输出"},
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["status"] == "in_progress"

    conn = sqlite3.connect(app.state.db_path)
    try:
        mention = conn.execute(
            "SELECT payload_json FROM activities WHERE task_id=? AND kind='mention' "
            "ORDER BY id DESC LIMIT 1", (child["id"],)).fetchone()
    finally:
        conn.close()
    assert mention is not None and "缺少命令输出" in mention[0]


async def test_generic_review_cannot_accept_delegation(client, app):
    """Delegations must be accepted by their publisher, not human final review."""
    await _seed(client)
    await _workflow(client, app)
    child = (await _delegation(client, app)).json()
    _set_task_status(app, child["id"], "in_review")

    reviewed = await client.post(
        f"{API}/tasks/{child['id']}/review", json={"approve": True},
        headers=human_headers())
    assert reviewed.status_code == 409
    assert "delegation-accept" in reviewed.json()["detail"]

    accepted = await client.post(
        f"{API}/tasks/{child['id']}/delegation/accept", headers=human_headers())
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "done"


async def test_human_can_accept_delegation(client, app):
    await _seed(client)
    await _workflow(client, app)
    child = (await _delegation(client, app)).json()
    _set_task_status(app, child["id"], "in_review")

    accepted = await client.post(
        f"{API}/tasks/{child['id']}/delegation/accept", headers=human_headers())
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "done"

    conn = sqlite3.connect(app.state.db_path)
    try:
        mention = conn.execute(
            "SELECT payload_json FROM activities WHERE task_id=? AND kind='mention' "
            "ORDER BY id DESC LIMIT 1", (child["id"],)).fetchone()
    finally:
        conn.close()
    assert mention is not None and "委派已验收" in mention[0]


async def test_delegate_submit_notifies_delegator(client, app):
    await _seed(client)
    await _workflow(client, app)
    child = (await _delegation(client, app)).json()
    _set_task_status(app, child["id"], "in_progress")

    submitted = await client.post(
        f"{API}/tasks/{child['id']}/submit",
        headers=_agent_headers(app, "developer", "tok-owner-dev"),
        json={"summary": "PoC 完成"},
    )
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "in_review"

    conn = sqlite3.connect(app.state.db_path)
    try:
        mention = conn.execute(
            "SELECT payload_json FROM activities WHERE task_id=? AND kind='mention' "
            "ORDER BY id DESC LIMIT 1", (child["id"],)).fetchone()
    finally:
        conn.close()
    assert mention is not None and "委派已提交" in mention[0]


def _wake_requests(app, task_id: str | None = None) -> list[tuple]:
    conn = sqlite3.connect(app.state.db_path)
    try:
        sql = ("SELECT task_id, role_slug, workflow_id, step_id, reason, status, note "
               "FROM wake_requests")
        params: tuple = ()
        if task_id:
            sql += " WHERE task_id=?"
            params = (task_id,)
        return conn.execute(sql + " ORDER BY id", params).fetchall()
    finally:
        conn.close()


async def test_delegation_submit_enqueues_parent_step_wake(client, app):
    """负责人 submit → 父 step 角色收到待验收唤醒请求（带上 workflow/step）。"""
    await _seed(client)
    wid = await _workflow(client, app)
    child = (await _delegation(client, app)).json()
    _set_task_status(app, child["id"], "in_progress")

    submitted = await client.post(
        f"{API}/tasks/{child['id']}/submit",
        headers=_agent_headers(app, "developer", "tok-owner-dev"),
        json={"summary": "PoC 完成"})
    assert submitted.status_code == 200, submitted.text

    rows = _wake_requests(app, "T-WF")
    row = next(r for r in rows if r[4] == "delegation.submitted")
    assert row[1] == "pm"
    assert row[2] == wid and row[3] == "S1"
    assert row[5] == "pending"
    assert child["id"] in row[6] and "delegation-accept" in row[6]


async def test_delegation_accept_and_cancel_enqueue_parent_step_wake(client, app):
    await _seed(client)
    wid = await _workflow(client, app)
    child = (await _delegation(client, app)).json()
    _set_task_status(app, child["id"], "in_review")

    accepted = await client.post(
        f"{API}/tasks/{child['id']}/delegation/accept",
        headers=_agent_headers(app, "pm", "tok-delegator-pm"))
    assert accepted.status_code == 200, accepted.text
    reasons = [r[4] for r in _wake_requests(app, "T-WF")]
    assert "delegation.accepted" in reasons

    other = (await _delegation(client, app, title="第二个委派")).json()
    cancelled = await client.post(
        f"{API}/tasks/{other['id']}/cancel", headers=human_headers())
    assert cancelled.status_code == 200, cancelled.text
    rows = [r for r in _wake_requests(app, "T-WF") if r[4] == "delegation.cancelled"]
    assert rows and rows[-1][2] == wid and rows[-1][3] == "S1"
    assert "视为已解除" in rows[-1][6]


async def test_delegation_reject_enqueues_owner_wake(client, app):
    await _seed(client)
    await _workflow(client, app)
    child = (await _delegation(client, app)).json()
    _set_task_status(app, child["id"], "in_review")

    rejected = await client.post(
        f"{API}/tasks/{child['id']}/delegation/reject",
        headers=_agent_headers(app, "pm", "tok-delegator-pm"),
        json={"feedback": "缺少命令输出"})
    assert rejected.status_code == 200, rejected.text

    rows = _wake_requests(app, child["id"])
    row = next(r for r in rows if r[4] == "delegation.rejected")
    assert row[1] == "developer"
    assert row[2] is None and row[3] is None
    assert "缺少命令输出" in row[6]


async def test_final_review_waits_for_children(client, app):
    """workflow 已 done 但委派未完成时，父任务不能进入最终评审。"""
    from anvil.db import open_conn
    from anvil.services import workflow as workflow_service

    await _seed(client)
    wid = await _workflow(client, app)
    delegated = await _delegation(client, app)
    assert delegated.status_code == 201, delegated.text
    child = delegated.json()
    conn = sqlite3.connect(app.state.db_path)
    try:
        conn.execute(
            "UPDATE workflow_steps SET status='approved' WHERE workflow_id=?", (wid,))
        conn.execute("UPDATE workflows SET status='done' WHERE id=?", (wid,))
        conn.commit()
    finally:
        conn.close()

    conn = open_conn(app.state.db_path)
    try:
        assert workflow_service.finalize_task_review_if_ready(conn, "T-WF") is False
        conn.execute("UPDATE tasks SET status='done' WHERE id=?", (child["id"],))
        conn.commit()
        assert workflow_service.finalize_task_review_if_ready(conn, "T-WF") is True
        task = conn.execute(
            "SELECT status FROM tasks WHERE id='T-WF'").fetchone()
        assert task["status"] == "in_review"
    finally:
        conn.close()


async def test_closed_delegation_does_not_block_parent_submit(client, app):
    """人工取消的委派（closed）视为已解除，父任务 submit 不再被卡。"""
    from anvil.util import now_iso

    await _seed(client)
    created = await client.post(
        f"{API}/tasks", json=task_payload(id_="T-PLAIN", assignee="pm"),
        headers=auth_headers())
    assert created.status_code == 201, created.text
    now = now_iso()
    conn = sqlite3.connect(app.state.db_path)
    try:
        conn.execute("UPDATE tasks SET status='in_progress' WHERE id='T-PLAIN'")
        conn.execute(
            "INSERT INTO tasks (id,title,status,type,parent_id,parent_step_id,"
            "assignee,created_at,updated_at) VALUES "
            "('C-CLOSED','已取消委派','closed','delegation','T-PLAIN','S1',"
            "'developer',?,?)", (now, now))
        conn.commit()
    finally:
        conn.close()

    submitted = await client.post(
        f"{API}/tasks/T-PLAIN/submit", json={"summary": "父任务完成"},
        headers=_agent_headers(app, "pm", "tok-parent-submit"))
    assert submitted.status_code == 200, submitted.text


async def test_cannot_delegate_to_current_step_role(client, app):
    """同角色委派会自锁：目标角色 == 当前 step 角色必须拒绝。"""
    await _seed(client)
    await _workflow(client, app)
    r = await _delegation(client, app, assignee="pm")
    assert r.status_code == 409, r.text
    assert "current step" in r.text or "own role" in r.text


async def test_step_final_failure_closes_open_delegations(client, app, monkeypatch):
    from anvil import config
    from anvil.db import open_conn
    from anvil.services import workflow as workflow_service

    monkeypatch.setattr(config, "AUTO_RECOVER_ENABLED", False)
    await _seed(client)
    wid = await _workflow(client, app)
    child = (await _delegation(client, app)).json()

    conn = open_conn(app.state.db_path)
    try:
        workflow_service.fail_step(conn, wid, "S1", "boom", "agent_error")
        conn.commit()
        status = conn.execute(
            "SELECT status FROM tasks WHERE id=?", (child["id"],)).fetchone()["status"]
        assert status == "closed"
    finally:
        conn.close()


async def test_terminate_workflow_closes_open_delegations(client, app):
    from anvil.db import open_conn
    from anvil.services import workflow as workflow_service

    await _seed(client)
    wid = await _workflow(client, app)
    child = (await _delegation(client, app)).json()

    conn = open_conn(app.state.db_path)
    try:
        workflow_service.terminate_running_workflows(conn, "T-WF", "test")
        status = conn.execute(
            "SELECT status FROM tasks WHERE id=?", (child["id"],)).fetchone()["status"]
        assert status == "closed"
    finally:
        conn.close()


async def test_parent_cancel_closes_delegation_children(client, app):
    await _seed(client)
    await _workflow(client, app)
    child = (await _delegation(client, app)).json()

    cancelled = await client.post(
        f"{API}/tasks/T-WF/cancel", headers=human_headers())
    assert cancelled.status_code == 200, cancelled.text
    conn = sqlite3.connect(app.state.db_path)
    try:
        status = conn.execute(
            "SELECT status FROM tasks WHERE id=?", (child["id"],)).fetchone()[0]
        assert status == "closed"
    finally:
        conn.close()


async def test_old_execution_delegation_does_not_block_task_submit(client, app):
    """旧 execution 的 open 委派不阻塞新 execution 的任务提交。"""
    from anvil.util import now_iso

    await _seed(client)
    created = await client.post(
        f"{API}/tasks", json=task_payload(id_="T-SCOPE", assignee="pm"),
        headers=auth_headers())
    assert created.status_code == 201, created.text
    now = now_iso()
    conn = sqlite3.connect(app.state.db_path)
    try:
        conn.execute("UPDATE tasks SET status='in_progress' WHERE id='T-SCOPE'")
        conn.execute(
            "INSERT INTO workflows (id,task_id,definition_json,status,created_by,"
            "created_at,updated_at,execution_no) VALUES "
            "('W-OLD','T-SCOPE','{}','terminated','agent:pm',?,?,1)", (now, now))
        conn.execute(
            "INSERT INTO workflows (id,task_id,definition_json,status,created_by,"
            "created_at,updated_at,execution_no) VALUES "
            "('W-NEW','T-SCOPE','{}','done','agent:pm',?,?,2)", (now, now))
        conn.execute(
            "INSERT INTO tasks (id,title,status,type,parent_id,parent_step_id,"
            "parent_workflow_id,parent_execution_no,assignee,created_at,updated_at) "
            "VALUES ('C-OLD','旧委派','in_progress','delegation','T-SCOPE','S1',"
            "'W-OLD',1,'developer',?,?)", (now, now))
        conn.commit()
    finally:
        conn.close()

    submitted = await client.post(
        f"{API}/tasks/T-SCOPE/submit", json={"summary": "完成"},
        headers=_agent_headers(app, "pm", "tok-scope-pm"))
    assert submitted.status_code == 200, submitted.text


def _audit_row(app, task_id: str, action: str) -> dict:
    conn = sqlite3.connect(app.state.db_path)
    try:
        row = conn.execute(
            "SELECT role_slug, payload_json FROM audit WHERE task_id=? AND action=? "
            "ORDER BY id DESC LIMIT 1", (task_id, action)).fetchone()
    finally:
        conn.close()
    assert row is not None, f"missing audit {action}"
    import json
    return {"actor": row[0], "payload": json.loads(row[1])}


async def test_publisher_withdraws_todo_delegation(client, app):
    await _seed(client)
    wid = await _workflow(client, app)
    child = (await _delegation(client, app)).json()

    withdrawn = await client.post(
        f"{API}/tasks/{child['id']}/delegation/withdraw",
        headers=_agent_headers(app, "pm", "tok-delegator-pm"),
        json={"reason": "输出已由其他委派覆盖"})
    assert withdrawn.status_code == 200, withdrawn.text
    assert withdrawn.json()["status"] == "closed"

    rows = [r for r in _wake_requests(app, "T-WF") if r[4] == "delegation.withdrawn"]
    assert len(rows) == 1
    assert rows[0][1] == "pm" and rows[0][2] == wid and rows[0][3] == "S1"
    assert "输出已由其他委派覆盖" in rows[0][6]

    audit = _audit_row(app, child["id"], "delegation.withdraw")
    assert audit["actor"] == "pm"
    assert audit["payload"]["reason"] == "输出已由其他委派覆盖"
    assert audit["payload"]["outcome"] == "withdrawn"
    assert audit["payload"]["parent_wake"]["status"] == "enqueued"


async def test_publisher_accepts_covered_in_progress_delegation(client, app):
    await _seed(client)
    wid = await _workflow(client, app)
    child = (await _delegation(client, app)).json()
    _set_task_status(app, child["id"], "in_progress")

    covered = await client.post(
        f"{API}/tasks/{child['id']}/delegation/accept-covered",
        headers=_agent_headers(app, "pm", "tok-delegator-pm"),
        json={"reason": "姊妹产物已验证"})
    assert covered.status_code == 200, covered.text
    assert covered.json()["status"] == "done"

    rows = [r for r in _wake_requests(app, "T-WF") if r[4] == "delegation.covered"]
    assert len(rows) == 1
    assert rows[0][1] == "pm" and rows[0][2] == wid and rows[0][3] == "S1"
    assert "姊妹产物已验证" in rows[0][6]

    audit = _audit_row(app, child["id"], "delegation.accept_covered")
    assert audit["payload"]["outcome"] == "covered"
    assert audit["payload"]["status"] == "done"
    assert audit["payload"]["parent_wake"]["reason"] == "delegation.covered"


async def test_human_can_close_out_delegation(client, app):
    await _seed(client)
    await _workflow(client, app)
    child = (await _delegation(client, app)).json()

    withdrawn = await client.post(
        f"{API}/tasks/{child['id']}/delegation/withdraw",
        headers=human_headers())
    assert withdrawn.status_code == 200, withdrawn.text
    assert withdrawn.json()["status"] == "closed"
    audit = _audit_row(app, child["id"], "delegation.withdraw")
    assert audit["actor"] == "human"


async def test_owner_cannot_close_out_delegation(client, app):
    await _seed(client)
    await _workflow(client, app)
    child = (await _delegation(client, app)).json()

    for action in ("withdraw", "accept-covered"):
        denied = await client.post(
            f"{API}/tasks/{child['id']}/delegation/{action}",
            headers=_agent_headers(app, "developer", "tok-owner-dev"))
        assert denied.status_code == 403, denied.text
        assert "publisher" in denied.text


async def test_closeout_rejected_after_owner_submission(client, app):
    await _seed(client)
    await _workflow(client, app)
    child = (await _delegation(client, app)).json()
    _set_task_status(app, child["id"], "in_review")

    for action in ("withdraw", "accept-covered"):
        rejected = await client.post(
            f"{API}/tasks/{child['id']}/delegation/{action}",
            headers=_agent_headers(app, "pm", "tok-delegator-pm"))
        assert rejected.status_code == 409, rejected.text
        assert "in_review" in rejected.text
        assert "accept/reject" in rejected.text


async def test_closeout_retry_wakes_parent_once(client, app):
    await _seed(client)
    await _workflow(client, app)
    child = (await _delegation(client, app)).json()

    for _ in range(2):
        withdrawn = await client.post(
            f"{API}/tasks/{child['id']}/delegation/withdraw",
            headers=_agent_headers(app, "pm", "tok-delegator-pm"),
            json={"reason": "retry"})
        assert withdrawn.status_code == 200, withdrawn.text
        assert withdrawn.json()["status"] == "closed"

    rows = [r for r in _wake_requests(app, "T-WF")
            if r[4] == "delegation.withdrawn"]
    assert len(rows) == 1


async def test_delete_role_closes_open_delegations(client, app):
    """删除被委派角色：open 委派按人工取消关闭，并唤醒父 step。"""
    from anvil.db import open_conn
    from anvil.services import roles as roles_service

    await _seed(client)
    wid = await _workflow(client, app)
    child = (await _delegation(client, app)).json()

    conn = open_conn(app.state.db_path)
    try:
        assert roles_service.delete(conn, "developer") is True
        conn.commit()
        status = conn.execute(
            "SELECT status FROM tasks WHERE id=?", (child["id"],)).fetchone()["status"]
        assert status == "closed"
        row = conn.execute(
            "SELECT reason FROM wake_requests WHERE task_id='T-WF' "
            "AND workflow_id=? AND step_id='S1' ORDER BY id DESC LIMIT 1",
            (wid,)).fetchone()
        assert row is not None and row["reason"] == "delegation.cancelled"
    finally:
        conn.close()
