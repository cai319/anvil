"""结构化委派请求与血缘字段（#35）。

PM 只发结构化请求（不建 task），父 step 角色消费请求后按「谁委派谁创建」
创建 delegation，并把 artifact/blocking/reason 血缘落到工单与 API/UI。
"""
from __future__ import annotations

import sqlite3

import pytest

from anvil.services import delegation_requests
from tests.conftest import (
    API, auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)

pytestmark = pytest.mark.usefixtures("client")

# S1 -> S2 -> S3 线性链；S3 由 reviewer 负责，PM 只发请求。
WF_TREE = {
    "steps": [
        {"id": "S1", "title": "设计", "role": "developer", "depends_on": []},
        {"id": "S2", "title": "实现", "role": "developer", "depends_on": ["S1"]},
        {"id": "S3", "title": "复核", "role": "reviewer", "depends_on": ["S2"]},
        {"id": "S4", "title": "裁决", "role": "pm", "depends_on": []},
    ],
}


async def _seed(client):
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    for slug in ("pm", "developer", "reviewer"):
        await client.post(f"{API}/roles", json=role_payload(slug), headers=auth_headers())


def _agent_headers(app, role: str, token: str) -> dict:
    conn = sqlite3.connect(app.state.db_path)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO sessions "
            "(token, role_slug, run_id, task_id, created_at, expires_at) "
            "VALUES (?,?,?,?,?,?)",
            (token, role, None, None, "2026-01-01T00:00:00+00:00",
             "2999-01-01T00:00:00+00:00"),
        )
        conn.commit()
    finally:
        conn.close()
    return {"X-Anvil-Session": token}


def _pm_headers(app) -> dict:
    return _agent_headers(app, "pm", "tok-request-pm")


def _reviewer_headers(app) -> dict:
    return _agent_headers(app, "reviewer", "tok-parent-reviewer")


async def _workflow(client, app, tree=None, step_status: str = "running") -> str:
    tree = tree or WF_TREE
    assignees = sorted({s["role"] for s in tree["steps"]})
    await client.post(f"{API}/tasks", json=task_payload(
        id_="T-WF", assignees=assignees), headers=auth_headers())
    draft = await client.post(f"{API}/board/drafts", headers=auth_headers("pm"), json={
        "goal": "委派请求测试", "source_task": "T-WF", "kind": "workflow", "tree": tree})
    assert draft.status_code == 201, draft.text
    approved = await client.post(
        f"{API}/board/drafts/approve", headers=human_headers(),
        json={"draft_ids": [draft.json()["id"]]})
    assert approved.status_code == 200, approved.text
    wid = (await client.get(f"{API}/tasks/T-WF/workflow",
                            headers=auth_headers())).json()["id"]
    _set_step(app, wid, "S3", step_status)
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


def _set_workflow_status(app, wid: str, status: str) -> None:
    conn = sqlite3.connect(app.state.db_path)
    try:
        conn.execute("UPDATE workflows SET status=? WHERE id=?", (status, wid))
        conn.commit()
    finally:
        conn.close()


def _request_body(**kw) -> dict:
    body = {
        "title": "修复 S2 产物",
        "parent_step_id": "S3",
        "assignee": "developer",
        "artifact_step_id": "S2",
        "blocking_step_id": "S3",
        "scope_paths": ["src/impl.py"],
        "acceptance": ["S2 产物与共享分支一致"],
        "ttl": 3600,
        "reason": "S2 approved 但共享分支仍是旧版",
    }
    body.update(kw)
    return body


async def _create_request(client, app, **kw):
    return await client.post(
        f"{API}/tasks/T-WF/delegation-requests",
        json=_request_body(**kw), headers=_pm_headers(app))


def _task_rows(app, parent_step: str = "S3") -> int:
    conn = sqlite3.connect(app.state.db_path)
    try:
        return conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE parent_id='T-WF' "
            "AND parent_step_id=?", (parent_step,)).fetchone()[0]
    finally:
        conn.close()


def _wake_rows(app, task_id: str = "T-WF") -> list[tuple]:
    conn = sqlite3.connect(app.state.db_path)
    try:
        return conn.execute(
            "SELECT task_id, role_slug, workflow_id, step_id, reason, status, note "
            "FROM wake_requests WHERE task_id=? ORDER BY id", (task_id,)).fetchall()
    finally:
        conn.close()


# --- Slice A: PM 请求可见、唤醒父 step 角色、不建 task 行 -------------------

async def test_pm_request_visible_wakes_parent_and_creates_no_task(client, app):
    await _seed(client)
    wid = await _workflow(client, app)

    created = await _create_request(client, app)
    assert created.status_code == 201, created.text
    req = created.json()
    assert req["status"] == "pending"
    assert req["requested_by"] == "agent:pm"
    assert req["parent_step_id"] == "S3"
    assert req["artifact_step_id"] == "S2"
    assert req["blocking_step_id"] == "S3"

    # 请求只登记，不创建 tasks 行。
    assert _task_rows(app) == 0

    # PM 能看到请求。
    listed = await client.get(
        f"{API}/tasks/T-WF/delegation-requests", headers=_pm_headers(app))
    assert listed.status_code == 200, listed.text
    assert [x["id"] for x in listed.json()] == [req["id"]]

    # 唤醒父 step 角色（scheduler 接缝）：带 workflow/step 与消费命令。
    wake = next(r for r in _wake_rows(app) if r[4] == "delegation.requested")
    assert wake[1] == "reviewer"
    assert wake[2] == wid and wake[3] == "S3"
    assert wake[5] == "pending"
    assert req["id"] in wake[6]
    assert "anvil task delegation-consume" in wake[6]


# --- Slice B: 父 step 角色消费请求并落血缘 --------------------------------

async def test_parent_consumes_request_and_lineage_is_exposed(client, app):
    await _seed(client)
    await _workflow(client, app)
    req = (await _create_request(client, app)).json()
    assert _task_rows(app) == 0

    # PM 不是父 step 角色，不能消费（谁委派谁创建）。
    denied = await client.post(
        f"{API}/delegation-requests/{req['id']}/consume",
        headers=_pm_headers(app))
    assert denied.status_code == 409, denied.text
    assert "reviewer" in denied.text
    assert _task_rows(app) == 0

    consumed = await client.post(
        f"{API}/delegation-requests/{req['id']}/consume",
        headers=_reviewer_headers(app))
    assert consumed.status_code == 200, consumed.text
    child = consumed.json()
    assert child["type"] == "delegation"
    assert child["created_by"] == "agent:reviewer"
    assert child["parent_id"] == "T-WF"
    assert child["parent_step_id"] == "S3"
    assert child["artifact_step_id"] == "S2"
    assert child["blocking_step_id"] == "S3"
    assert child["reason"] == "S2 approved 但共享分支仍是旧版"
    assert child["due_at"]  # ttl 换算成截止时间

    # 请求标记 consumed 且只建了一条 tasks 行。
    after = await client.get(
        f"{API}/tasks/T-WF/delegation-requests", headers=_pm_headers(app))
    row = next(x for x in after.json() if x["id"] == req["id"])
    assert row["status"] == "consumed"
    assert row["created_task_id"] == child["id"]
    assert row["consumed_by"] == "agent:reviewer"
    assert _task_rows(app) == 1

    # 委派列表暴露血缘「fixes S2 artifact → blocks S3」。
    listed = await client.get(
        f"{API}/tasks/T-WF/delegations", headers=_pm_headers(app))
    assert listed.status_code == 200, listed.text
    d = next(x for x in listed.json() if x["id"] == child["id"])
    assert d["artifact_step_title"] == "实现"
    assert d["blocking_step_title"] == "复核"
    assert d["lineage"] == "fixes S2 artifact → blocks S3"
    assert d["reason"] == "S2 approved 但共享分支仍是旧版"

    # 统一子任务投影同样带血缘，供 UI 展示。
    children = await client.get(
        f"{API}/tasks/T-WF/children", headers=_pm_headers(app))
    item = next(x for x in children.json()["items"] if x["task_id"] == child["id"])
    assert item["artifact_step_id"] == "S2"
    assert item["blocking_step_id"] == "S3"
    assert item["lineage"] == "fixes S2 artifact → blocks S3"

    # 重复消费被拒绝。
    again = await client.post(
        f"{API}/delegation-requests/{req['id']}/consume",
        headers=_reviewer_headers(app))
    assert again.status_code == 409
    assert "consumed" in again.text
    assert _task_rows(app) == 1


# --- Slice C: 非法 artifact/blocking 关系被拒绝 ---------------------------

async def test_missing_artifact_step_is_rejected(client, app):
    await _seed(client)
    await _workflow(client, app)
    r = await _create_request(client, app, artifact_step_id="S-NOPE")
    assert r.status_code == 404, r.text
    assert "S-NOPE" in r.text
    assert _task_rows(app) == 0


async def test_artifact_and_blocking_must_differ(client, app):
    await _seed(client)
    await _workflow(client, app)
    r = await _create_request(client, app, artifact_step_id="S3", blocking_step_id="S3")
    assert r.status_code == 409, r.text
    assert "must differ" in r.text
    assert _task_rows(app) == 0


async def test_artifact_must_be_upstream_of_blocking(client, app):
    await _seed(client)
    await _workflow(client, app)
    # S3 是 S2 的下游；反过来「修复 S3 产物并阻塞 S2」不成立。
    r = await _create_request(client, app, artifact_step_id="S3", blocking_step_id="S2")
    assert r.status_code == 409, r.text
    assert "not upstream" in r.text
    assert _task_rows(app) == 0


async def test_blocking_requires_artifact(client, app):
    await _seed(client)
    await _workflow(client, app)
    r = await _create_request(client, app, artifact_step_id=None, blocking_step_id="S3")
    assert r.status_code == 409, r.text
    assert "requires artifact_step_id" in r.text


async def test_lineage_requires_parent_step(client, app):
    """没有父 step 的普通任务不能携带委派血缘。"""
    await _seed(client)
    r = await client.post(
        f"{API}/tasks", json={
            "title": "无父 step 血缘", "parent_id": "T-WF",
            "artifact_step_id": "S2", "blocking_step_id": "S3",
        },
        headers=auth_headers("pm"))
    assert r.status_code == 422, r.text
    assert "require parent_step_id" in r.text


async def test_pending_request_cancelled_when_workflow_closes(client, app):
    """父 workflow 收口后请求已无法消费；必须转 cancelled，不能长期占 inbox。"""
    await _seed(client)
    wid = await _workflow(client, app)
    req = (await _create_request(client, app)).json()

    _set_workflow_status(app, wid, "done")
    conn = sqlite3.connect(app.state.db_path)
    try:
        assert delegation_requests.cancel_stale(conn) == 1
        conn.commit()
    finally:
        conn.close()

    listed = await client.get(
        f"{API}/tasks/T-WF/delegation-requests", headers=_pm_headers(app))
    row = next(x for x in listed.json() if x["id"] == req["id"])
    assert row["status"] == "cancelled"

    consumed = await client.post(
        f"{API}/delegation-requests/{req['id']}/consume",
        headers=_reviewer_headers(app))
    assert consumed.status_code == 409
    assert "cancelled" in consumed.text


async def test_direct_creation_persists_lineage(client, app):
    """父 step 角色直接建委派也要校验并落血缘（TaskIn 路径）。"""
    await _seed(client)
    await _workflow(client, app)
    r = await client.post(
        f"{API}/tasks", json={
            "title": "直接修复 S2",
            "parent_id": "T-WF",
            "parent_step_id": "S3",
            "assignee": "developer",
            "artifact_step_id": "S2",
            "blocking_step_id": "S3",
            "reason": "直接创建也需血缘",
        },
        headers=_reviewer_headers(app))
    assert r.status_code == 201, r.text
    child = r.json()
    assert child["created_by"] == "agent:reviewer"
    assert child["artifact_step_id"] == "S2"
    assert child["blocking_step_id"] == "S3"
    assert child["reason"] == "直接创建也需血缘"

    listed = await client.get(
        f"{API}/tasks/T-WF/delegations", headers=_pm_headers(app))
    d = next(x for x in listed.json() if x["id"] == child["id"])
    assert d["lineage"] == "fixes S2 artifact → blocks S3"

    # 非法关系在直接创建路径同样被拒绝。
    bad = await client.post(
        f"{API}/tasks", json={
            "title": "非法血缘", "parent_id": "T-WF", "parent_step_id": "S3",
            "assignee": "developer", "artifact_step_id": "S3",
            "blocking_step_id": "S2",
        },
        headers=_reviewer_headers(app))
    assert bad.status_code == 409, bad.text
    assert "not upstream" in bad.text
