"""v1.8x #227：HTTP 边界只接受 canonical 执行输入。

公共请求体/查询参数出现 legacy 名（``slice_key``、``body_step_id``、
``loop_id``、``loop_header_id``、``cycle_key``）时返回 422 并给出稳定的
迁移提示；canonical 名（``slice_id``、``cycle_id``、``loop_item_id``、
``logical_step_id``）正常工作。
"""
from __future__ import annotations

import pytest

from tests.conftest import API, human_headers, role_payload, runtime_payload

pytestmark = pytest.mark.usefixtures("client")

LEGACY = {
    "slice_key": "slice_id",
    "body_step_id": "logical_step_id",
    "loop_id": "loop_item_id",
    "loop_header_id": "loop_item_id",
    "cycle_key": "cycle_id",
}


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


def assert_legacy_rejected(response, legacy: str, canonical: str) -> None:
    """422 + 稳定迁移提示：错误信息必须同时点名旧字段与 canonical 字段。"""
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    if isinstance(detail, list):  # Pydantic 校验错误
        detail = " ".join(str(item.get("msg", item)) for item in detail)
    text = str(detail)
    assert legacy in text, text
    assert canonical in text, text


@pytest.mark.parametrize("legacy,canonical", sorted(LEGACY.items()))
async def test_run_create_rejects_legacy_execution_inputs(
        client, legacy, canonical):
    await _seed(client)
    r = await client.post(
        f"{API}/runs",
        json={"role_slug": "qa-role", "cycle_id": "new", legacy: "old"},
        headers=human_headers(),
    )
    assert_legacy_rejected(r, legacy, canonical)


async def test_run_create_accepts_cycle_id(client):
    await _seed(client)
    tid = await _task(client)
    r = await client.post(
        f"{API}/runs",
        json={"role_slug": "qa-role", "task_id": tid, "cycle_id": "C1"},
        headers=human_headers(),
    )
    assert r.status_code == 201, r.text
    assert r.json()["cycle_key"] == "C1"


@pytest.mark.parametrize("legacy,canonical", sorted(LEGACY.items()))
async def test_inbox_check_rejects_legacy_query(client, app, legacy, canonical):
    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)

    r = await client.get(
        f"{API}/me/inbox",
        params={"task_id": tid, "cycle_id": "C1", legacy: "A"},
        headers=headers,
    )
    assert_legacy_rejected(r, legacy, canonical)


async def test_cycles_endpoint_rejects_cycle_key_query(client, app):
    from tests.api.conftest import create_workflow

    await _seed(client)
    tid = await _task(client)
    wf = create_workflow(app, tid, {
        "steps": [{"id": "S0", "title": "d", "role": "dev-role"},
                     {"id": "S1", "title": "s", "role": "qa-role"}]})
    r = await client.get(
        f"{API}/workflows/{wf['id']}/cycles",
        params={"cycle_key": "C1"},
        headers=human_headers(),
    )
    assert_legacy_rejected(r, "cycle_key", "cycle_id")


async def test_inbox_check_accepts_cycle_id_and_slice_id(client, app):
    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)

    r = await client.get(
        f"{API}/me/inbox",
        params={"task_id": tid, "cycle_id": "C1", "slice_id": "S1"},
        headers=headers,
    )
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("legacy,canonical", sorted(LEGACY.items()))
async def test_inbox_commit_rejects_legacy_body(client, app, legacy, canonical):
    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)

    r = await client.post(
        f"{API}/me/inbox/commit",
        json={"task_id": tid, "up_to": 1, "cycle_id": "C1", legacy: "A"},
        headers=headers,
    )
    assert_legacy_rejected(r, legacy, canonical)


async def test_inbox_commit_accepts_cycle_id(client, app):
    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)

    r = await client.post(
        f"{API}/me/inbox/commit",
        json={"task_id": tid, "up_to": 1, "cycle_id": "C1"},
        headers=headers,
    )
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("legacy,canonical", sorted(LEGACY.items()))
async def test_note_write_rejects_legacy_body(client, app, legacy, canonical):
    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)

    r = await client.post(
        f"{API}/me/notes",
        json={"path": "notes/legacy.md", "content": "body", "scope": "task",
              "task_id": tid, "cycle_id": "C1", legacy: "A"},
        headers=headers,
    )
    assert_legacy_rejected(r, legacy, canonical)


async def test_note_write_accepts_cycle_id(client, app):
    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)

    r = await client.post(
        f"{API}/me/notes",
        json={"path": "notes/cycle.md", "content": "body", "scope": "task",
              "task_id": tid, "cycle_id": "C1"},
        headers=headers,
    )
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("legacy,canonical", sorted(LEGACY.items()))
async def test_mention_rejects_legacy_body(client, app, legacy, canonical):
    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)

    r = await client.post(
        f"{API}/tasks/{tid}/mention",
        json={"target": "dev-role", "message": "请看",
              "cycle_id": "C1", legacy: "A"},
        headers=headers,
    )
    assert_legacy_rejected(r, legacy, canonical)


async def test_mention_accepts_cycle_id(client, app):
    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)

    r = await client.post(
        f"{API}/tasks/{tid}/mention",
        json={"target": "dev-role", "message": "请看", "cycle_id": "C1"},
        headers=headers,
    )
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("legacy,canonical", sorted(LEGACY.items()))
async def test_dispatch_child_rejects_legacy_body(
        client, app, legacy, canonical):
    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)

    r = await client.post(
        f"{API}/tasks/{tid}/dispatches",
        json={"target_role": "dev-role", "message": "独立领域",
              "cycle_id": "C1", legacy: "A"},
        headers=headers,
    )
    assert_legacy_rejected(r, legacy, canonical)


async def test_dispatch_child_accepts_cycle_id(client, app):
    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)

    r = await client.post(
        f"{API}/tasks/{tid}/dispatches",
        json={"target_role": "dev-role", "message": "独立领域", "cycle_id": "C1"},
        headers=headers,
    )
    assert r.status_code == 201, r.text
