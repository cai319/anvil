"""委派/产物可观测性（#37）。

Parent step cards, inbox, timeline and metrics must expose delegation state and
its artifact lineage, not just the raw child task list.
"""
from __future__ import annotations

import sqlite3

import pytest

from tests.conftest import (
    API, auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)

pytestmark = pytest.mark.usefixtures("client")

# S1 -> S2 -> S3 线性链；S4 独立步骤用于留下未消费的委派请求。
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
    return _agent_headers(app, "pm", "tok-obs-pm")


def _reviewer_headers(app) -> dict:
    return _agent_headers(app, "reviewer", "tok-obs-reviewer")


async def _workflow(client, app, step_status: str = "running") -> str:
    assignees = sorted({s["role"] for s in WF_TREE["steps"]})
    await client.post(f"{API}/tasks", json=task_payload(
        id_="T-OBS", assignees=assignees), headers=auth_headers())
    draft = await client.post(f"{API}/board/drafts", headers=auth_headers("pm"), json={
        "goal": "可观测性测试", "source_task": "T-OBS", "kind": "workflow",
        "tree": WF_TREE})
    assert draft.status_code == 201, draft.text
    approved = await client.post(
        f"{API}/board/drafts/approve", headers=human_headers(),
        json={"draft_ids": [draft.json()["id"]]})
    assert approved.status_code == 200, approved.text
    wid = (await client.get(f"{API}/tasks/T-OBS/workflow",
                            headers=auth_headers())).json()["id"]
    _set_step(app, wid, "S2", "approved")
    _set_step(app, wid, "S3", step_status)
    return wid


def _set_step(app, wid: str, step_id: str, status: str,
              ended_at: str | None = None) -> None:
    conn = sqlite3.connect(app.state.db_path)
    try:
        if ended_at is None:
            conn.execute(
                "UPDATE workflow_steps SET status=? WHERE workflow_id=? AND step_id=?",
                (status, wid, step_id))
        else:
            conn.execute(
                "UPDATE workflow_steps SET status=?, ended_at=? "
                "WHERE workflow_id=? AND step_id=?",
                (status, ended_at, wid, step_id))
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


async def _create_delegation(client, app, **overrides) -> dict:
    body = {
        "title": "修复 S2 产物",
        "parent_id": "T-OBS",
        "parent_step_id": "S3",
        "assignee": "developer",
        "artifact_step_id": "S2",
        "blocking_step_id": "S3",
        "reason": "S2 approved 但共享分支仍是旧版",
    }
    body.update(overrides)
    r = await client.post(f"{API}/tasks", json=body, headers=_reviewer_headers(app))
    assert r.status_code == 201, r.text
    return r.json()


async def _request_body(**kw) -> dict:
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
        f"{API}/tasks/T-OBS/delegation-requests",
        json=await _request_body(**kw), headers=_pm_headers(app))


# --- Slice 1: 父 step 暴露阻塞委派与产物来源 ------------------------------

async def test_parent_step_exposes_blocking_delegation_and_artifact(client, app):
    await _seed(client)
    wid = await _workflow(client, app)
    child = await _create_delegation(client, app)

    wf = (await client.get(f"{API}/tasks/T-OBS/workflow",
                           headers=auth_headers())).json()
    s3 = next(s for s in wf["steps"] if s["step_id"] == "S3")
    assert s3["blocked_by"] == [{
        "task_id": child["id"],
        "title": "修复 S2 产物",
        "status": "todo",
        "assignee": "developer",
        "artifact_step_id": "S2",
        "artifact_step_title": "实现",
        "blocking_step_id": "S3",
        "lineage": "fixes S2 artifact → blocks S3",
    }]
    # 不是父 step 的委派不能串到别的步骤卡片。
    s4 = next(s for s in wf["steps"] if s["step_id"] == "S4")
    assert s4["blocked_by"] == []

    # 委派解除后父 step 不再显示阻塞。
    _set_task_status(app, child["id"], "done")
    wf2 = (await client.get(f"{API}/tasks/T-OBS/workflow",
                            headers=auth_headers())).json()
    s3_after = next(s for s in wf2["steps"] if s["step_id"] == "S3")
    assert s3_after["blocked_by"] == []


# --- Slice 2: Inbox 列出待委派请求及状态 ---------------------------------

async def test_inbox_lists_pending_delegation_requests(client, app):
    await _seed(client)
    await _workflow(client, app)
    req = (await _create_request(client, app)).json()

    inbox = (await client.get(f"{API}/inbox", headers=auth_headers())).json()
    item = next(i for i in inbox["items"] if i["kind"] == "delegation_request")
    assert item["id"] == f"delegation_request:{req['id']}"
    assert item["task_id"] == "T-OBS"
    assert "修复 S2 产物" in item["title"]
    assert item["meta"]["status"] == "pending"
    assert item["meta"]["request_id"] == req["id"]
    assert item["meta"]["parent_step_id"] == "S3"
    assert item["meta"]["assignee"] == "developer"
    assert item["meta"]["artifact_step_id"] == "S2"
    assert item["meta"]["lineage"] == "fixes S2 artifact → blocks S3"
    assert item["meta"]["requested_by"] == "agent:pm"

    # 父 step 角色消费后，请求不再是待办。
    consumed = await client.post(
        f"{API}/delegation-requests/{req['id']}/consume",
        headers=_reviewer_headers(app))
    assert consumed.status_code == 200, consumed.text
    inbox2 = (await client.get(f"{API}/inbox", headers=auth_headers())).json()
    assert all(i["kind"] != "delegation_request" for i in inbox2["items"])


# --- Slice 3: 任务时间线显示委派创建原因/血缘 -----------------------------

async def test_timeline_shows_delegation_reason_and_lineage(client, app):
    await _seed(client)
    wid = await _workflow(client, app)
    req = (await _create_request(client, app)).json()
    consumed = await client.post(
        f"{API}/delegation-requests/{req['id']}/consume",
        headers=_reviewer_headers(app))
    assert consumed.status_code == 200, consumed.text
    child = consumed.json()

    timeline = (await client.get(
        f"{API}/tasks/T-OBS/timeline", headers=auth_headers())).json()
    event = next(e for e in timeline if e["kind"] == "delegation")
    assert event["task_id"] == "T-OBS"
    assert event["workflow_id"] == wid
    assert event["step_id"] == "S3"
    assert event["role"] == "reviewer"
    payload = event["payload"]
    assert payload["delegation_id"] == child["id"]
    assert payload["artifact_step_id"] == "S2"
    assert payload["blocking_step_id"] == "S3"
    assert payload["lineage"] == "fixes S2 artifact → blocks S3"
    assert payload["reason"] == "S2 approved 但共享分支仍是旧版"
    assert "修复 S2 产物" in payload["title"]


# --- Slice 4: 委派/产物指标 ----------------------------------------------

def _backdate_request(app, request_id: str, seconds: int) -> None:
    conn = sqlite3.connect(app.state.db_path)
    try:
        from datetime import datetime, timedelta

        row = conn.execute(
            "SELECT created_at FROM delegation_requests WHERE id=?",
            (request_id,)).fetchone()
        old = datetime.fromisoformat(row[0])
        conn.execute(
            "UPDATE delegation_requests SET created_at=? WHERE id=?",
            ((old - timedelta(seconds=seconds)).isoformat(), request_id))
        conn.commit()
    finally:
        conn.close()


def _mark_starved(app, task_id: str, seconds: int) -> None:
    """模拟治理闸门已阻塞该委派 N 秒（等价于 starvation.record 的持久行）。"""
    from datetime import datetime, timedelta, timezone

    conn = sqlite3.connect(app.state.db_path)
    try:
        old = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()
        conn.execute(
            "INSERT OR REPLACE INTO task_starvation "
            "(task_id, reason, first_seen_at, last_seen_at, alerted_at) "
            "VALUES (?,?,?,?,NULL)",
            (task_id, "designer: concurrency limit", old, old))
        conn.commit()
    finally:
        conn.close()


async def test_post_approval_metric_excludes_preapproval_delegation(client, app):
    """委派在 artifact step 通过前创建，不应算 post-approval artifact-sync。"""
    from datetime import datetime, timezone

    await _seed(client)
    wid = await _workflow(client, app)
    _set_step(app, wid, "S2", "running")
    child = await _create_delegation(client, app)
    _set_step(app, wid, "S2", "approved",
              ended_at=datetime.now(timezone.utc).isoformat())

    metrics = (await client.get(
        f"{API}/workflows/{wid}/metrics", headers=auth_headers())).json()
    d = metrics["delegations"]
    assert d["total"] == 1
    assert d["post_approval_artifact_sync"] == 0
    assert child["artifact_step_id"] == "S2"


async def test_metrics_expose_delegation_observability(client, app):
    await _seed(client)
    wid = await _workflow(client, app)

    # 阻塞计数 1：非父 step 角色尝试创建。
    blocked_role = await client.post(f"{API}/tasks", json={
        "title": "代建委派", "parent_id": "T-OBS", "parent_step_id": "S3",
        "assignee": "developer", "artifact_step_id": "S2",
        "blocking_step_id": "S3",
    }, headers=_pm_headers(app))
    assert blocked_role.status_code == 403, blocked_role.text

    # 阻塞计数 2：父 step 已收口，创建窗口关闭。
    _set_step(app, wid, "S3", "submitted")
    blocked_window = await client.post(f"{API}/tasks", json={
        "title": "迟到委派", "parent_id": "T-OBS", "parent_step_id": "S3",
        "assignee": "developer", "artifact_step_id": "S2",
        "blocking_step_id": "S3",
    }, headers=_reviewer_headers(app))
    assert blocked_window.status_code == 409, blocked_window.text
    _set_step(app, wid, "S3", "running")

    # 直接创建 + 请求消费各产生一条委派；artifact S2 已 approved。
    direct = await _create_delegation(client, app)
    req = (await _create_request(client, app)).json()
    _backdate_request(app, req["id"], 120)
    consumed = await client.post(
        f"{API}/delegation-requests/{req['id']}/consume",
        headers=_reviewer_headers(app))
    assert consumed.status_code == 200, consumed.text

    # 一条委派被治理闸门阻塞 90s；starvation_seconds 应来自 task_starvation，
    # 而不是 pending 请求的年龄。
    _mark_starved(app, direct["id"], 90)

    # 遗留一个 pending 请求（S4 无 artifact 血缘），只计入 requests.pending。
    pending = (await _create_request(
        client, app, parent_step_id="S4", assignee="developer",
        artifact_step_id=None, blocking_step_id=None, title="补交 S4 材料")).json()
    _backdate_request(app, pending["id"], 90)  # 只影响 pending 计数，不影响 starvation

    metrics = (await client.get(
        f"{API}/workflows/{wid}/metrics", headers=auth_headers())).json()
    d = metrics["delegations"]
    assert d["total"] == 2
    assert d["post_approval_artifact_sync"] == 2
    assert d["create_blocked"] == 2
    assert d["requests"] == {"pending": 1, "consumed": 1, "cancelled": 0}
    assert 90 <= d["starvation_seconds"] <= 200
    assert 90 <= d["max_starvation_seconds"] <= 200
    assert 115 <= d["request_create_latency_seconds"] <= 200
    assert 115 <= d["avg_request_create_seconds"] <= 200
    assert direct["artifact_step_id"] == "S2"
