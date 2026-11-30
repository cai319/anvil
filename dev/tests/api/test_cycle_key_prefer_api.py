"""T45（#102）migrate + T46（#103）contract：公开 API 只用 ``cycle_key``。

请求体/查询参数仍接受 ``cycle_key`` 并优先于旧 ``slice_key`` 别名；响应在
contract 阶段只暴露 ``cycle_key``，旧字段不再出现在公开输出中。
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
    assert "slice_key" not in run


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
    assert "slice_key" not in run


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
    assert "slice_key" not in body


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
    assert "slice_key" not in body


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
    assert "slice_key" not in note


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


def test_role_runtime_schema_exposes_only_cycle_keys():
    """角色运行时/队列/上下文输出只有 cycle_key，旧 slice 字段已移除。"""
    from anvil import schemas

    runtime_props = schemas.RoleRuntimeStatusOut.model_json_schema()["properties"]
    assert "current_cycle_key" in runtime_props
    assert "context_cycle_key" in runtime_props
    assert "current_slice_key" not in runtime_props
    assert "context_slice_key" not in runtime_props
    for model in (
        schemas.RoleTaskContextOut,
        schemas.RoleQueueItemOut,
        schemas.RoleQueueContextOut,
    ):
        props = model.model_json_schema()["properties"]
        assert "cycle_key" in props, model.__name__
        assert "slice_key" not in props, model.__name__
