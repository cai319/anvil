"""T5（issue #108）：问题板后启用。

公开接缝：POST /tasks/{tid}/issue-board/enable + 后续 findings 写入。
覆盖：done 后启用、workflow 运行中启用、审查角色原子写入、
非 human/归档拒绝、空 reviewer 拒绝、已启用补 reviewer。
"""
from __future__ import annotations

import sqlite3

import pytest

from anvil.db import open_conn
from anvil.services import workflow as wf_service
from tests.conftest import (
    API, auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)

pytestmark = pytest.mark.usefixtures("client")


def _agent_headers(app, role: str, token: str) -> dict:
    conn = sqlite3.connect(app.state.db_path)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO sessions "
            "(token, role_slug, run_id, task_id, created_at, expires_at) "
            "VALUES (?,?,?,?,?,?)",
            (token, role, None, None,
             "2026-01-01T00:00:00+00:00", "2999-01-01T00:00:00+00:00"),
        )
        conn.commit()
    finally:
        conn.close()
    return {"X-Anvil-Session": token}


def _finding(**over) -> dict:
    payload = {
        "title": "问题板后启用后立即补录的问题",
        "risk_type": "injection",
        "severity": "high",
        "module": "backend/api",
        "function_name": "run_command",
        "file_path": "backend/anvil/api/tasks.py",
        "line_numbers": "120-126",
        "preconditions": "攻击者能控制 task title",
        "reasoning_chain": "title 未过滤进入 shell=True。",
        "risk_description": "可执行任意本机命令。",
        "attack_path": "task title -> subprocess(shell=True)",
        "trigger_point": "创建任务时传入 title",
        "poc_status": "not_verified",
        "poc": "尚未构造可复现 PoC",
        "fix_priority": "P0",
        "fix_suggestion": "使用参数数组并禁止 shell=True。",
        "confidence": 80,
    }
    payload.update(over)
    return payload


async def _seed_roles(client) -> None:
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    for slug in ("dev", "auditor", "ops"):
        await client.post(f"{API}/roles", json=role_payload(slug), headers=auth_headers())


async def _create(client, tid: str, **over) -> dict:
    r = await client.post(
        f"{API}/tasks", json={**task_payload(id_=tid), **over}, headers=human_headers())
    assert r.status_code == 201, r.text
    return r.json()


async def _finish(client, tid: str) -> None:
    patched = await client.patch(f"{API}/tasks/{tid}", json={"status": "in_review"},
                                 headers=human_headers())
    assert patched.status_code == 200, patched.text
    approved = await client.post(f"{API}/tasks/{tid}/review", json={"approve": True},
                                 headers=human_headers())
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "done"


async def test_enable_on_done_task_then_reviewer_writes_finding(client, app):
    await _seed_roles(client)
    await _create(client, "T-EN-DONE", assignees=["dev"])
    await _finish(client, "T-EN-DONE")

    enabled = await client.post(
        f"{API}/tasks/T-EN-DONE/issue-board/enable",
        json={"roles": ["auditor"]}, headers=human_headers())
    assert enabled.status_code == 200, enabled.text
    body = enabled.json()
    assert body["reviewers"] == ["auditor"]
    assert body["board"]["status"] == "in_progress"

    task = (await client.get(f"{API}/tasks/T-EN-DONE", headers=human_headers())).json()
    assert task["issue_board_enabled"] is True
    assert task["reviewer_roles"] == ["auditor"]
    assert task["status"] == "done"

    reviewer = _agent_headers(app, "auditor", "auditor-enable-token")
    created = await client.post(f"{API}/tasks/T-EN-DONE/findings",
                                json=_finding(), headers=reviewer)
    assert created.status_code == 201, created.text


async def test_enable_allowed_while_workflow_running(client, app):
    await _seed_roles(client)
    await _create(client, "T-EN-WF", assignees=["dev", "auditor"])
    conn = open_conn(app.state.db_path)
    try:
        wf = wf_service.create_workflow(conn, "T-EN-WF", {"steps": [
            {"id": "S1", "title": "实现", "role": "dev"},
            {"id": "S2", "title": "审核", "role": "auditor", "depends_on": ["S1"]},
        ]})
        conn.commit()
        assert wf["status"] == "running"
    finally:
        conn.close()

    enabled = await client.post(
        f"{API}/tasks/T-EN-WF/issue-board/enable",
        json={"roles": ["auditor"]}, headers=human_headers())
    assert enabled.status_code == 200, enabled.text

    # 复用现有 reviewer 校验：运行中 workflow 必须覆盖 reviewer。
    uncovered = await client.post(
        f"{API}/tasks/T-EN-WF/issue-board/enable",
        json={"roles": ["ops"]}, headers=human_headers())
    assert uncovered.status_code == 409, uncovered.text
    assert "workflow" in uncovered.text


async def test_enable_requires_reviewer_and_is_atomic(client, app):
    await _seed_roles(client)
    await _create(client, "T-EN-ATOMIC", assignees=["dev"])

    empty = await client.post(
        f"{API}/tasks/T-EN-ATOMIC/issue-board/enable",
        json={"roles": []}, headers=human_headers())
    assert empty.status_code == 422, empty.text

    ghost = await client.post(
        f"{API}/tasks/T-EN-ATOMIC/issue-board/enable",
        json={"roles": ["dev", "ghost"]}, headers=human_headers())
    assert ghost.status_code == 409, ghost.text

    # 失败的启用不能留下“已启用但没人能填”的中间状态。
    task = (await client.get(f"{API}/tasks/T-EN-ATOMIC", headers=human_headers())).json()
    assert task["issue_board_enabled"] is False
    assert task["reviewer_roles"] == []


async def test_enable_rejects_archived_task_and_non_human(client, app):
    await _seed_roles(client)
    await _create(client, "T-EN-ARCH", assignees=["dev"])
    await _finish(client, "T-EN-ARCH")
    archived = await client.post(f"{API}/tasks/T-EN-ARCH/archive",
                                 headers=human_headers())
    assert archived.status_code == 200, archived.text

    blocked = await client.post(
        f"{API}/tasks/T-EN-ARCH/issue-board/enable",
        json={"roles": ["auditor"]}, headers=human_headers())
    assert blocked.status_code == 409, blocked.text

    await _create(client, "T-EN-AGENT", assignees=["dev"])
    denied = await client.post(
        f"{API}/tasks/T-EN-AGENT/issue-board/enable",
        json={"roles": ["auditor"]}, headers=auth_headers("dev"))
    assert denied.status_code == 403, denied.text


async def test_enable_on_enabled_task_only_adds_reviewers(client, app):
    await _seed_roles(client)
    await _create(client, "T-EN-MORE", assignees=["dev", "auditor"],
                  issue_board_enabled=True)
    first = await client.post(
        f"{API}/tasks/T-EN-MORE/issue-board/enable",
        json={"roles": ["auditor"]}, headers=human_headers())
    assert first.status_code == 200, first.text
    assert first.json()["reviewers"] == ["auditor"]

    again = await client.post(
        f"{API}/tasks/T-EN-MORE/issue-board/enable",
        json={"roles": ["dev"]}, headers=human_headers())
    assert again.status_code == 200, again.text
    assert again.json()["reviewers"] == ["auditor", "dev"]
