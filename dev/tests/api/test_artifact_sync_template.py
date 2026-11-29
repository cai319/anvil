"""标准 artifact-sync 委派模板（#38）。

模板把「同步设计/证据产物」的委派约定固化为默认值：design/evidence scope、
sha256/commit 证据、不改 AC/源码、TTL、负责人不能自验收。直接创建路径
（父 step 角色）与 PM 结构化请求引用同一套模板字段。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from tests.conftest import (
    API, auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)

pytestmark = pytest.mark.usefixtures("client")

# S1 -> S2 -> S3 线性链；S3 由 reviewer 负责，S2 由 developer 产出。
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
    return _agent_headers(app, "pm", "tok-template-pm")


def _reviewer_headers(app) -> dict:
    return _agent_headers(app, "reviewer", "tok-template-reviewer")


def _developer_headers(app) -> dict:
    return _agent_headers(app, "developer", "tok-template-developer")


async def _workflow(client, app) -> str:
    assignees = sorted({s["role"] for s in WF_TREE["steps"]})
    await client.post(f"{API}/tasks", json=task_payload(
        id_="T-WF", assignees=assignees), headers=auth_headers())
    draft = await client.post(f"{API}/board/drafts", headers=auth_headers("pm"), json={
        "goal": "artifact-sync 模板测试", "source_task": "T-WF", "kind": "workflow",
        "tree": WF_TREE})
    assert draft.status_code == 201, draft.text
    approved = await client.post(
        f"{API}/board/drafts/approve", headers=human_headers(),
        json={"draft_ids": [draft.json()["id"]]})
    assert approved.status_code == 200, approved.text
    return (await client.get(f"{API}/tasks/T-WF/workflow",
                             headers=auth_headers())).json()["id"]


def _task_rows(app, parent_step: str = "S3") -> int:
    conn = sqlite3.connect(app.state.db_path)
    try:
        return conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE parent_id='T-WF' "
            "AND parent_step_id=?", (parent_step,)).fetchone()[0]
    finally:
        conn.close()


def _set_task_status(app, tid: str, status: str) -> None:
    conn = sqlite3.connect(app.state.db_path)
    try:
        conn.execute("UPDATE tasks SET status=? WHERE id=?", (status, tid))
        conn.commit()
    finally:
        conn.close()


DIRECT_BODY = {
    "title": "同步 S2 设计产物",
    "parent_id": "T-WF",
    "parent_step_id": "S3",
    "assignee": "developer",
    "artifact_step_id": "S2",
    "template": "artifact-sync",
}


async def _direct(client, app, **kw):
    return await client.post(
        f"{API}/tasks", json={**DIRECT_BODY, **kw},
        headers=_reviewer_headers(app))


def _due_delta(due_at: str) -> timedelta:
    return datetime.fromisoformat(due_at) - datetime.now(timezone.utc)


# --- Slice A: 直接创建套用模板默认值 -------------------------------------


async def test_direct_template_applies_design_evidence_defaults(client, app):
    """父 step 角色一条命令创建：defaults 覆盖 scope/验收/TTL，血缘正确。"""
    await _seed(client)
    await _workflow(client, app)

    r = await _direct(client, app)
    assert r.status_code == 201, r.text
    child = r.json()
    assert child["type"] == "delegation"
    assert child["created_by"] == "agent:reviewer"
    assert child["parent_id"] == "T-WF"
    assert child["parent_step_id"] == "S3"
    assert child["artifact_step_id"] == "S2"
    assert child["blocking_step_id"] == "S3"
    assert child["scope_paths"] == ["design/", "evidence/"]

    acceptance = " ".join(child["acceptance"])
    assert "sha256" in acceptance and "commit" in acceptance
    assert "AC" in acceptance and "源码" in acceptance
    assert "design/evidence" in acceptance

    # 默认 TTL（24h）换算成 due_at；容差避免时钟抖动。
    assert child["due_at"]
    assert timedelta(hours=23) <= _due_delta(child["due_at"]) <= timedelta(hours=25)


async def test_direct_template_honors_explicit_ttl(client, app):
    await _seed(client)
    await _workflow(client, app)

    r = await _direct(client, app, ttl=3600)
    assert r.status_code == 201, r.text
    assert timedelta(minutes=55) <= _due_delta(r.json()["due_at"]) <= timedelta(
        minutes=65)


async def test_template_rejects_source_scope(client, app):
    """模板默认强制仅 design/evidence：显式扩到源码会被拒绝。"""
    await _seed(client)
    await _workflow(client, app)

    r = await _direct(client, app, scope_paths=["src/impl.py"])
    assert r.status_code == 409, r.text
    assert "design/evidence" in r.text

    # 允许的 design/evidence 子路径可以通过。
    ok = await _direct(client, app, scope_paths=["design/s2/", "evidence/s2.md"])
    assert ok.status_code == 201, ok.text
    assert ok.json()["scope_paths"] == ["design/s2/", "evidence/s2.md"]


async def test_template_requires_artifact_step(client, app):
    await _seed(client)
    await _workflow(client, app)

    body = {k: v for k, v in DIRECT_BODY.items() if k != "artifact_step_id"}
    r = await client.post(f"{API}/tasks", json=body, headers=_reviewer_headers(app))
    assert r.status_code == 422, r.text
    assert "artifact_step" in r.text


async def test_pm_cannot_directly_create_template_delegation(client, app):
    """谁委派谁创建：PM 不能用模板直接建委派，只能发结构化请求。"""
    await _seed(client)
    await _workflow(client, app)

    r = await client.post(
        f"{API}/tasks", json=DIRECT_BODY, headers=_pm_headers(app))
    assert r.status_code == 403, r.text
    assert "only the parent step role 'reviewer'" in r.text
    # 指路命令必须保留 artifact 血缘与模板，父 step 角色执行后才是同一个委派。
    assert "--artifact-step S2" in r.text
    assert "--template artifact-sync" in r.text
    assert _task_rows(app) == 0


# --- Slice B: PM 结构化请求引用同一模板 ----------------------------------


async def test_pm_request_uses_same_template_defaults(client, app):
    """PM 只登记请求（不建 task），父 step 消费后得到同样的模板字段。"""
    await _seed(client)
    await _workflow(client, app)

    r = await client.post(
        f"{API}/tasks/T-WF/delegation-requests", headers=_pm_headers(app),
        json={
            "title": "同步 S2 产物",
            "parent_step_id": "S3",
            "assignee": "developer",
            "artifact_step_id": "S2",
            "template": "artifact-sync",
        })
    assert r.status_code == 201, r.text
    req = r.json()
    assert req["parent_step_id"] == "S3"
    assert req["assignee"] == "developer"
    assert req["artifact_step_id"] == "S2"
    assert req["blocking_step_id"] == "S3"
    assert req["scope_paths"] == ["design/", "evidence/"]
    assert "sha256" in " ".join(req["acceptance"])
    assert req["due_at"]
    assert _task_rows(app) == 0  # PM 不得代建

    consumed = await client.post(
        f"{API}/delegation-requests/{req['id']}/consume",
        headers=_reviewer_headers(app))
    assert consumed.status_code == 200, consumed.text
    child = consumed.json()
    assert child["created_by"] == "agent:reviewer"
    assert child["scope_paths"] == req["scope_paths"]
    assert child["acceptance"] == req["acceptance"]
    assert child["due_at"] == req["due_at"]


async def test_pm_request_template_rejects_source_scope(client, app):
    await _seed(client)
    await _workflow(client, app)

    r = await client.post(
        f"{API}/tasks/T-WF/delegation-requests", headers=_pm_headers(app),
        json={
            "parent_step_id": "S3",
            "assignee": "developer",
            "artifact_step_id": "S2",
            "template": "artifact-sync",
            "scope_paths": ["src/impl.py"],
        })
    assert r.status_code == 409, r.text
    assert "design/evidence" in r.text
    assert _task_rows(app) == 0


# --- Slice C: 负责人不能自验收 -------------------------------------------


async def test_owner_cannot_accept_template_delegation(client, app):
    await _seed(client)
    await _workflow(client, app)
    child = (await _direct(client, app)).json()
    _set_task_status(app, child["id"], "in_review")

    denied = await client.post(
        f"{API}/tasks/{child['id']}/delegation/accept",
        headers=_developer_headers(app))
    assert denied.status_code == 403, denied.text
    assert "delegator" in denied.text

    accepted = await client.post(
        f"{API}/tasks/{child['id']}/delegation/accept",
        headers=_reviewer_headers(app))
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "done"
