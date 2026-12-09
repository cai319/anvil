"""v1.71 #182：HTTP 边界拒绝 legacy ``slice_key`` 输入。

v1.71 起 ``cycle_key`` 是唯一公开的 cycle 输入；任何入口收到 legacy
``slice_key``（即使同时带了 ``cycle_key``）都返回 422 并提示迁移到
``cycle_key``，不再静默忽略或回退。
"""
from __future__ import annotations

import pytest

from tests.conftest import API, human_headers, role_payload, runtime_payload

pytestmark = pytest.mark.usefixtures("client")


async def _seed(client) -> None:
    await client.post(f"{API}/runtimes", json=runtime_payload())
    for slug in ("qa-role", "dev-role"):
        r = await client.post(
            f"{API}/roles", json=role_payload(slug=slug, display_name=slug))
        assert r.status_code == 201, r.text


async def _task(client) -> str:
    r = await client.post(
        f"{API}/tasks",
        json={"title": "t", "assignee": "qa-role",
              "assignees": ["qa-role", "dev-role"]},
        headers=human_headers(),
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _agent_session(app, role: str, task_id: str) -> dict:
    """真实运行级 token，保留 agent 身份（不触发 test_auth 的 human 化）。"""
    from anvil.db import open_conn
    from anvil.util import now_iso

    token = f"tok-{role}-{task_id}"
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO sessions (token, role_slug, task_id, created_at, expires_at) "
            "VALUES (?,?,?,?,?)", (token, role, task_id, now_iso(), None))
        conn.commit()
    finally:
        conn.close()
    return {"X-Anvil-Session": token}


def assert_slice_key_rejected(response) -> None:
    """422 + 稳定迁移提示：错误信息必须同时点名旧字段与新字段。"""
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    if isinstance(detail, list):  # Pydantic 校验错误
        detail = " ".join(str(item.get("msg", item)) for item in detail)
    text = str(detail)
    assert "slice_key" in text
    assert "cycle_key" in text


async def test_run_create_rejects_slice_key_even_with_cycle_key(client):
    await _seed(client)
    r = await client.post(
        f"{API}/runs",
        json={"role_slug": "qa-role", "cycle_key": "new", "slice_key": "old"},
        headers=human_headers(),
    )
    assert_slice_key_rejected(r)


async def test_inbox_check_rejects_slice_key_query(client, app):
    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)

    r = await client.get(
        f"{API}/me/inbox",
        params={"task_id": tid, "slice_key": "A"},
        headers=headers,
    )
    assert_slice_key_rejected(r)


async def test_inbox_check_rejects_slice_key_even_with_cycle_key(client, app):
    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)

    r = await client.get(
        f"{API}/me/inbox",
        params={"task_id": tid, "cycle_key": "A", "slice_key": "A"},
        headers=headers,
    )
    assert_slice_key_rejected(r)


async def test_inbox_commit_rejects_slice_key(client, app):
    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)

    r = await client.post(
        f"{API}/me/inbox/commit",
        json={"task_id": tid, "up_to": 1, "cycle_key": "A", "slice_key": "A"},
        headers=headers,
    )
    assert_slice_key_rejected(r)


async def test_note_write_rejects_slice_key_even_with_cycle_key(client, app):
    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)

    r = await client.post(
        f"{API}/me/notes",
        json={"path": "notes/legacy.md", "content": "body", "scope": "task",
              "task_id": tid, "cycle_key": "A", "slice_key": "A"},
        headers=headers,
    )
    assert_slice_key_rejected(r)


async def test_mention_rejects_slice_key_even_with_cycle_key(client, app):
    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)

    r = await client.post(
        f"{API}/tasks/{tid}/mention",
        json={"target": "dev-role", "message": "请看",
              "cycle_key": "A", "slice_key": "A"},
        headers=headers,
    )
    assert_slice_key_rejected(r)


async def test_decision_reply_rejects_slice_key(client, app):
    """决策答复走 mention 端点，同样拒绝 legacy cycle 输入。"""
    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)

    r = await client.post(
        f"{API}/tasks/{tid}/mention",
        json={"target": "dev-role", "message": "答复",
              "reply_to": "D-1", "slice_key": "A"},
        headers=headers,
    )
    assert_slice_key_rejected(r)


async def test_dispatch_child_rejects_slice_key(client, app):
    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)

    r = await client.post(
        f"{API}/tasks/{tid}/dispatches",
        json={"target_role": "dev-role", "message": "独立领域",
              "cycle_key": "A", "slice_key": "A"},
        headers=headers,
    )
    assert_slice_key_rejected(r)
