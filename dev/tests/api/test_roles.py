"""L2 · 角色 CRUD / home / 工具预算 / 配置快照（design §3，SE §3 / §10 roles 段）。

契约：`GET/POST /api/v1/roles`、`GET/PUT/DELETE /roles/{id}`、`GET /roles/{id}/home`、
`GET /roles/{id}/home/file?path=`（只读）、`GET /roles/{id}/effective-config`、
`GET/PUT /roles/{id}/tools`、`POST /tools/estimate`、`POST /roles/{id}/clone`。
"""
from __future__ import annotations

import os
import tempfile

import pytest

from tests.conftest import API, auth_headers, human_headers, role_payload, runtime_payload

pytestmark = pytest.mark.usefixtures("client")


async def _seed_runtime(client):
    await client.post(f"{API}/runtimes", json=runtime_payload())


async def _post_role(client, **kw):
    return await client.post(f"{API}/roles", json=role_payload(**kw))


async def test_role_crud(client):
    """创建→查→改→删全链路。"""
    await _seed_runtime(client)
    r = await _post_role(client)
    assert r.status_code == 201, r.text
    got = await client.get(f"{API}/roles/qa-role")
    assert got.status_code == 200
    upd = await client.put(f"{API}/roles/qa-role", json=role_payload(display_name="QA2"), headers=human_headers())
    assert upd.status_code == 200
    assert upd.json()["display_name"] == "QA2"
    dele = await client.delete(f"{API}/roles/qa-role", headers=human_headers())
    assert dele.status_code in (200, 204)
    gone = await client.get(f"{API}/roles/qa-role")
    assert gone.status_code == 404


async def test_home_readonly(client):
    """home 目录树可读；home/file 只读展示（design §10 明确只读，不提供 PUT）。"""
    await _seed_runtime(client)
    await _post_role(client)
    home = await client.get(f"{API}/roles/qa-role/home")
    assert home.status_code == 200
    # 只读约束：不存在写端点 → 断言 PUT 返回 405/404（由路由未注册决定）
    write = await client.put(f"{API}/roles/qa-role/home/file?path=MEMORY.md", json={"body": "x"})
    assert write.status_code in (404, 405)


async def test_tools_budget_over_limit_rejected(client):
    """超 max_tool_tokens 的 tools 写入返回 422 并附估算明细（§10）。"""
    await _seed_runtime(client)
    await _post_role(client, tools={"preset": "backend-default", "max_tool_tokens": 10})
    over = {
        "preset": "backend-default",
        "allowlist": [{"server": "git", "tools": ["status", "diff", "add", "commit", "log", "branch"]}],
    }
    r = await client.put(f"{API}/roles/qa-role/tools", json=over, headers=human_headers())
    assert r.status_code == 422
    assert "estimate" in r.json() or "detail" in r.json()


async def test_effective_config_preview(client):
    """effective-config 预览实际投影结果，不改角色定义。"""
    await _seed_runtime(client)
    await _post_role(client)
    r = await client.get(f"{API}/roles/qa-role/effective-config")
    assert r.status_code == 200
    assert "projection" in r.json() or "effective" in r.json()


async def test_me_endpoint(client):
    """GET /api/v1/me 返回身份 + 并发额度 + Token 用量（SE §3.3，M1 必选，QA #1 回归）。"""
    await _seed_runtime(client)
    await _post_role(client)
    r = await client.get(f"{API}/me", headers=auth_headers())
    assert r.status_code == 200
    body = r.json()
    assert body["role_slug"] == "qa-role"
    assert "concurrency_quota" in body
    assert "token_usage" in body
    # 角色自主上下文管理所需信息
    assert "session" in body
    assert "context_tokens" in body["session"]
    assert "active_context_window" in body["session"]
    assert "context_window" in body["session"]
    assert "context_safe_fit" in body["session"]
    assert "model_pool" in body["session"]
    assert "cic_threshold_tokens" in body["session"]
    assert "hint_tokens" in body["session"]


async def test_config_snapshot_frozen(client):
    """§3.3：run 创建瞬间冻结 profile 快照，改配置不影响进行中 run（M2 快照冻结）。"""
    await _seed_runtime(client)
    await _post_role(client)
    snap = await client.get(f"{API}/roles/qa-role/effective-config")
    before = snap.json()
    # 改角色工具 → 快照应保持创建时版本（此处只验证读取端点存在，冻结逻辑 M2 断言）
    await client.put(f"{API}/roles/qa-role/tools", json={"preset": "backend-default"}, headers=human_headers())
    after = await client.get(f"{API}/roles/qa-role/effective-config")
    assert after.status_code == 200
    assert after.json() != before  # 当前配置变了；快照冻结在 run 层断言（见 test_tasks S-config）


async def test_role_runtime_reports_busy_task_queue_and_contexts(client, app):
    """任务详情用它判断角色是否忙在别的任务，以及本任务是否已有上下文槽。"""
    from anvil.db import open_conn
    from anvil.util import now_iso

    await _seed_runtime(client)
    await _post_role(client)
    t = await client.post(f"{API}/tasks", json={"title": "任务 A"}, headers=auth_headers())
    assert t.status_code == 201, t.text
    task_id = t.json()["id"]

    conn = open_conn(app.state.db_path)
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO role_task_sessions "
            "(role_slug, task_key, session_id, cwd, workspace_path, status, "
            " context_tokens, last_active_at, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("qa-role", task_id, "sid-a", os.path.join(tempfile.gettempdir(), "a"), os.path.join(tempfile.gettempdir(), "a"), "idle",
             1234, now, now, now),
        )
        conn.execute(
            "INSERT INTO role_sessions "
            "(role_slug, session_id, status, current_task_id, current_run_id, updated_at) "
            "VALUES (?,?,?,?,?,?)",
            ("qa-role", "sid-a", "busy", task_id, "run-a", now),
        )
        conn.commit()
    finally:
        conn.close()

    r = await client.get(f"{API}/roles/qa-role/runtime")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["contexts"][0]["task_id"] == task_id
    assert data["contexts"][0]["task_title"] == "任务 A"
    assert data["contexts"][0]["has_session"] is True
    assert data["contexts"][0]["context_tokens"] == 1234
    assert data["current_task"]["id"] == task_id
    assert data["current_task"]["title"] == "任务 A"
    assert data["queue_tasks"] == []


async def test_role_runtime_reports_slice_contexts(client, app):
    """同一 task 的多个 slice 槽分别暴露 context_key/slice_key，供任务详情分组。"""
    from anvil.db import open_conn
    from anvil.util import now_iso

    await _seed_runtime(client)
    await _post_role(client)
    t = await client.post(f"{API}/tasks", json={"title": "切片任务"}, headers=auth_headers())
    assert t.status_code == 201, t.text
    task_id = t.json()["id"]

    conn = open_conn(app.state.db_path)
    try:
        now = now_iso()
        for slice_key in ("A", "B"):
            conn.execute(
                "INSERT INTO role_task_sessions "
                "(role_slug, task_key, task_id, slice_key, session_id, status, "
                " context_tokens, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                ("qa-role", f"{task_id}::slice::{slice_key}", task_id, slice_key,
                 f"sid-{slice_key}", "idle", 10, now, now),
            )
        conn.commit()
    finally:
        conn.close()

    r = await client.get(f"{API}/roles/qa-role/runtime")
    assert r.status_code == 200, r.text
    contexts = {c["cycle_key"]: c for c in r.json()["contexts"]}
    assert all("slice_key" not in c for c in r.json()["contexts"])
    assert set(contexts) == {"A", "B"}
    assert contexts["A"]["task_id"] == task_id
    assert contexts["A"]["context_key"] == f"{task_id}::slice::A"
    assert contexts["B"]["context_key"] == f"{task_id}::slice::B"


async def test_role_runtime_queue_ahead_count_and_current_run_status(client, app, monkeypatch):
    """UI 只能靠 ahead_count 区分“排队中”和“下一条就是本任务”。"""
    from anvil.db import open_conn
    from anvil.services import daemon as daemon_service
    from anvil.util import now_iso

    await _seed_runtime(client)
    await _post_role(client)
    t = await client.post(f"{API}/tasks", json={"title": "任务 A"}, headers=auth_headers())
    task_id = t.json()["id"]
    now = now_iso()
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
            "VALUES ('run-current','qa-role',?, 'running', ?)", (task_id, now))
        conn.commit()
    finally:
        conn.close()

    class _Mgr:
        enabled = True
        def status(self, slug):
            return {
                "alive": True, "status": "busy", "pid": 1,
                "current_task_id": task_id, "current_run_id": "run-current",
                "current_step_id": None, "context_task_id": task_id,
                "queue_len": 2, "switching": False,
                "queue": [
                    {"run_id": "r-other", "task_id": "other-task"},
                    {"run_id": "r-here", "task_id": task_id},
                ],
            }

    monkeypatch.setattr(daemon_service, "get_manager", lambda: _Mgr())
    r = await client.get(f"{API}/roles/qa-role/runtime")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["current_run_status"] == "running"
    assert data["busy_scope"] == "task"
    assert data["queue_global_count"] == 0
    here = next(q for q in data["queue_tasks"] if q["id"] == task_id)
    assert here["count"] == 1
    assert here["ahead_count"] == 1
