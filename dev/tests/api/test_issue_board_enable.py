"""v1.87.7：移除任务创建后动态「启用问题板」。

- 旧的 ``POST /tasks/{tid}/issue-board/enable`` 入口已删除；
- PATCH 不能把已创建任务的问题板改为启用（只能创建时显式启用）；
- 存量已启用问题板的任务继续可读可写。
"""
from __future__ import annotations

import pytest

from tests.conftest import (
    API, auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)

from tests.api.conftest import agent_headers as _agent_headers

pytestmark = pytest.mark.usefixtures("client")


async def _seed(client) -> None:
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    for slug in ("dev", "auditor"):
        await client.post(f"{API}/roles", json=role_payload(slug), headers=auth_headers())


async def _create(client, tid: str, **over) -> dict:
    r = await client.post(
        f"{API}/tasks", json={**task_payload(id_=tid), **over}, headers=human_headers())
    assert r.status_code == 201, r.text
    return r.json()


async def test_late_enable_endpoint_is_gone(client, app):
    await _seed(client)
    await _create(client, "T-EN-GONE", assignees=["dev"])

    for headers in (human_headers(),
                    _agent_headers(app, "dev", "dev-enable-gone-token")):
        response = await client.post(
            f"{API}/tasks/T-EN-GONE/issue-board/enable", headers=headers)
        assert response.status_code in (404, 405), response.text

    task = (await client.get(
        f"{API}/tasks/T-EN-GONE", headers=human_headers())).json()
    assert task["issue_board_enabled"] is False
    assert task["plan_first"] is False


async def test_patch_cannot_enable_issue_board_after_creation(client):
    await _seed(client)
    await _create(client, "T-EN-PATCH", assignees=["dev"])

    response = await client.patch(
        f"{API}/tasks/T-EN-PATCH", json={"issue_board_enabled": True},
        headers=human_headers())
    assert response.status_code == 409, response.text
    assert "creating the task" in response.json()["detail"]

    task = (await client.get(
        f"{API}/tasks/T-EN-PATCH", headers=human_headers())).json()
    assert task["issue_board_enabled"] is False
    assert task["plan_first"] is False


async def test_existing_enabled_board_rows_still_readable_and_writable(client, app):
    await _seed(client)
    created = await _create(
        client, "T-EN-EXISTING", assignees=["dev", "auditor"],
        issue_board_enabled=True)
    assert created["issue_board_enabled"] is True
    assert created["plan_first"] is True

    added = await client.post(
        f"{API}/tasks/T-EN-EXISTING/reviewers",
        json={"roles": ["auditor"]}, headers=human_headers())
    assert added.status_code == 200, added.text
    assert added.json()["reviewers"] == ["auditor"]

    summary = await client.get(
        f"{API}/tasks/T-EN-EXISTING/findings/summary",
        headers=human_headers())
    assert summary.status_code == 200, summary.text
    assert summary.json()["board"]["status"] in ("in_progress", "completed")

    patched = await client.patch(
        f"{API}/tasks/T-EN-EXISTING", json={"status": "in_progress"},
        headers=human_headers())
    assert patched.status_code == 200, patched.text
    task = (await client.get(
        f"{API}/tasks/T-EN-EXISTING", headers=human_headers())).json()
    assert task["status"] == "in_progress"
    assert task["issue_board_enabled"] is True
