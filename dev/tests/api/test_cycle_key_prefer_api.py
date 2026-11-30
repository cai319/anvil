"""T45（#102）rename migrate：公开 API 优先 ``cycle_key``。

Expand（T41）已让公开输出携带 ``cycle_key`` 并保留 deprecated ``slice_key``。
本文件只从 HTTP 公开边界验证 migrate 批次：请求体/查询参数接受 ``cycle_key``
并优先于旧 ``slice_key``，同时旧字段继续可用，响应继续同时暴露两者。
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


async def _task(client) -> str:
    r = await client.post(
        f"{API}/tasks",
        json={"title": "t", "assignee": "qa-role",
              "assignees": ["qa-role", "dev-role"]},
        headers=human_headers(),
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def test_create_run_prefers_cycle_key(client):
    await _seed(client)
    r = await client.post(
        f"{API}/runs",
        json={"role_slug": "qa-role", "cycle_key": "c1"},
        headers=human_headers(),
    )
    assert r.status_code == 201, r.text
    run = r.json()
    assert run["cycle_key"] == "c1"
    assert run["slice_key"] == "c1"


async def test_create_run_cycle_key_wins_over_slice_key(client):
    await _seed(client)
    r = await client.post(
        f"{API}/runs",
        json={"role_slug": "qa-role", "cycle_key": "new", "slice_key": "old"},
        headers=human_headers(),
    )
    assert r.status_code == 201, r.text
    run = r.json()
    assert run["cycle_key"] == "new"
    assert run["slice_key"] == "new"


async def test_inbox_check_prefers_cycle_key(client, app):
    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)

    r = await client.get(
        f"{API}/me/inbox",
        params={"task_id": tid, "cycle_key": "A"},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["cycle_key"] == "A"
    assert body["slice_key"] == "A"


async def test_inbox_commit_prefers_cycle_key(client, app):
    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)

    r = await client.post(
        f"{API}/me/inbox/commit",
        json={"task_id": tid, "up_to": 1, "cycle_key": "A"},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["cycle_key"] == "A"
    assert body["slice_key"] == "A"


async def test_note_write_prefers_cycle_key(client, app):
    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)

    r = await client.post(
        f"{API}/me/notes",
        json={"path": "notes/t45.md", "content": "body", "scope": "task",
              "task_id": tid, "cycle_key": "A"},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    note = r.json()
    assert note["cycle_key"] == "A"
    assert note["slice_key"] == "A"


async def test_mention_prefers_cycle_key(client, app):
    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)

    r = await client.post(
        f"{API}/tasks/{tid}/mention",
        json={"target": "dev-role", "message": "请看", "cycle_key": "A"},
        headers=headers,
    )
    assert r.status_code in (200, 201), r.text

    timeline = await client.get(
        f"{API}/tasks/{tid}/timeline", headers=human_headers())
    assert timeline.status_code == 200, timeline.text
    events = timeline.json()
    assert any(e.get("cycle_key") == "A" for e in events), events


async def test_dispatch_prefers_cycle_key(client, app):
    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)

    r = await client.post(
        f"{API}/tasks/{tid}/dispatches",
        json={"target_role": "dev-role", "message": "独立领域", "cycle_key": "A"},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["dispatch"]["source_cycle_key"] == "A"
    assert data["task"]["source_cycle_key"] == "A"


def test_role_runtime_schema_exposes_cycle_keys():
    """角色运行时/队列/上下文输出也提供 cycle_key（slice_key 保留兼容）。"""
    from anvil import schemas

    runtime_props = schemas.RoleRuntimeStatusOut.model_json_schema()["properties"]
    assert "current_cycle_key" in runtime_props
    assert "context_cycle_key" in runtime_props
    for model in (
        schemas.RoleTaskContextOut,
        schemas.RoleQueueItemOut,
        schemas.RoleQueueContextOut,
    ):
        assert "cycle_key" in model.model_json_schema()["properties"], model.__name__
