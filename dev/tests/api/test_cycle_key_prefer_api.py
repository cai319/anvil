"""v1.8x #227: canonical execution inputs, cycle_key only as a response label.

公共请求只接受 ``cycle_id`` / ``slice_id`` 等 canonical 坐标；响应保留
``cycle_key`` 作为可读标签。任何 legacy 执行输入直接 422，不再静默接受或回退。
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


async def test_create_run_accepts_cycle_id(client):
    await _seed(client)
    r = await client.post(
        f"{API}/runs",
        json={"role_slug": "qa-role", "cycle_id": "c1"},
        headers=human_headers(),
    )
    assert r.status_code == 201, r.text
    run = r.json()
    assert run["cycle_key"] == "c1"
    assert "slice_key" not in run


async def test_create_run_rejects_slice_key_even_with_cycle_key(client):
    await _seed(client)
    r = await client.post(
        f"{API}/runs",
        json={"role_slug": "qa-role", "cycle_id": "new", "slice_key": "old"},
        headers=human_headers(),
    )
    assert r.status_code == 422, r.text
    assert "slice_id" in str(r.json()["detail"])


async def test_inbox_check_accepts_cycle_id(client, app):
    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)

    r = await client.get(
        f"{API}/me/inbox",
        params={"task_id": tid, "cycle_id": "A"},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["cycle_key"] == "A"
    assert "slice_key" not in body


async def test_inbox_commit_accepts_cycle_id(client, app):
    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)

    r = await client.post(
        f"{API}/me/inbox/commit",
        json={"task_id": tid, "up_to": 1, "cycle_id": "A"},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["cycle_key"] == "A"
    assert "slice_key" not in body


async def test_note_write_accepts_cycle_id(client, app):
    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)

    r = await client.post(
        f"{API}/me/notes",
        json={"path": "notes/t45.md", "content": "body", "scope": "task",
              "task_id": tid, "cycle_id": "A"},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    note = r.json()
    assert note["cycle_key"] == "A"
    assert "slice_key" not in note


async def test_mention_accepts_cycle_id(client, app):
    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)

    r = await client.post(
        f"{API}/tasks/{tid}/mention",
        json={"target": "dev-role", "message": "请看", "cycle_id": "A"},
        headers=headers,
    )
    assert r.status_code in (200, 201), r.text

    timeline = await client.get(
        f"{API}/tasks/{tid}/timeline", headers=human_headers())
    assert timeline.status_code == 200, timeline.text
    events = timeline.json()["items"]
    assert any(e.get("cycle_key") == "A" for e in events), events


async def test_dispatch_accepts_cycle_id(client, app):
    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)

    r = await client.post(
        f"{API}/tasks/{tid}/dispatches",
        json={"target_role": "dev-role", "message": "独立领域", "cycle_id": "A"},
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


@pytest.mark.parametrize("source", ["cycles", "workflow_slices"])
async def test_cycle_id_resolves_to_existing_run_and_memory_scope(client, app, source):
    from anvil.db import open_conn
    from anvil.db.v18x_expand import ensure_slice_from_step

    await _seed(client)
    tid = await _task(client)
    headers = _agent_session(app, "qa-role", tid)
    conn = open_conn(app.state.db_path)
    try:
        conn.execute("INSERT INTO workflows(id,task_id,definition_json,created_at,updated_at) "
                     "VALUES ('W',?,'{}','now','now')", (tid,))
        if source == "cycles":
            cid = "cyc_primary"
            conn.execute("INSERT INTO cycles(cycle_id,workflow_id,loop_item_id,cycle_key,title,"
                         "split_plan_id,created_at) VALUES (?,'W','L','C1','one','P','now')", (cid,))
        else:
            conn.execute("INSERT INTO workflow_steps(workflow_id,step_id,title,role_slug,"
                         "cycle_key,slice_kind,loop_id,updated_at) "
                         "VALUES ('W','A','step','qa-role','C1','loop_body','L','now')")
            ensure_slice_from_step(conn, "W", "A")
            cid = conn.execute("SELECT cycle_id FROM workflow_slices WHERE workflow_id='W' "
                               "AND slice_id='A'").fetchone()[0]
        assert cid and cid != "C1"
        app.state.orchestrator = None
        conn.commit()
        note = {"path": "notes/session.md", "content": "body", "task_id": tid, "cycle_id": cid}
        run = {"task_id": tid, "role_slug": "qa-role", "cycle_id": cid}
        resp = await client.post(f"{API}/me/notes", json=note, headers=headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["cycle_key"] == "C1"
        resp = await client.post(f"{API}/runs", json=run, headers=human_headers())
        assert resp.status_code == 409 and "running workflow" in resp.text
        conn.execute("UPDATE workflows SET status='done' WHERE id='W'")
        conn.commit()
        existing = await client.post(f"{API}/runs", json={**run, "cycle_id": "C1"},
                                     headers=human_headers())
        assert existing.status_code == 201, existing.text
        resp = await client.post(f"{API}/runs", json=run, headers=human_headers())
        assert resp.status_code == 201 and resp.json()["id"] == existing.json()["id"], resp.text

        conn.execute("INSERT INTO cycles(cycle_id,workflow_id,loop_item_id,cycle_key,title,"
                     "split_plan_id,created_at) VALUES ('cyc_other','W','L2','C1','two','P','now')")
        conn.commit()
        for path, payload, auth in (("me/notes", note, headers), ("runs", run, human_headers())):
            resp = await client.post(f"{API}/{path}", json=payload, headers=auth)
            assert resp.status_code == 409, resp.text
        assert conn.execute("SELECT count(*) FROM runs WHERE task_id=?", (tid,)).fetchone()[0] == 1
    finally:
        conn.close()


async def test_cycle_id_cannot_be_borrowed_from_other_task(client, app):
    from anvil.db import open_conn

    await _seed(client)
    tid, other = await _task(client), await _task(client)
    conn = open_conn(app.state.db_path)
    try:
        conn.execute("INSERT INTO workflows(id,task_id,definition_json,created_at,updated_at) "
                     "VALUES ('W',?,'{}','now','now')", (other,))
        conn.execute("INSERT INTO cycles(cycle_id,workflow_id,loop_item_id,cycle_key,title,"
                     "split_plan_id,created_at) VALUES ('cyc_private','W','L','C1','one','P','now')")
        conn.commit()
    finally:
        conn.close()
    note = {"path": "notes/copy.md", "content": "body", "task_id": tid, "cycle_id": "cyc_private"}
    resp = await client.post(f"{API}/me/notes", json=note, headers=_agent_session(app, "qa-role", tid))
    assert resp.status_code == 422 and "cyc_private" not in resp.text
