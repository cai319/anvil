"""Action Cards：Agent 只能 prepare；自然人批准后以人的身份执行。"""
from __future__ import annotations

from tests.inbox_support import sync_todos

import pytest

pytest.importorskip("anvil.main")
from anvil.db import open_conn  # noqa: E402
from anvil.util import now_iso  # noqa: E402
from tests.conftest import API, auth_headers, human_headers, role_payload, runtime_payload, task_payload  # noqa: E402


@pytest.fixture
async def seeded(client):
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    await client.post(f"{API}/roles", json=role_payload("pm"), headers=auth_headers())
    await client.post(f"{API}/tasks", json=task_payload(id="T-ACT"), headers=auth_headers())


async def test_agent_prepares_human_executes(client, seeded):
    r = await client.post(f"{API}/action-cards", headers=auth_headers("pm"), json={
        "kind": "task.cancel", "task_id": "T-ACT", "reason": "需求已撤销"})
    assert r.status_code == 201, r.text
    cid = r.json()["id"]

    # 收件箱出现操作申请
    sync_todos(client)
    inbox = (await client.get(f"{API}/inbox", headers=auth_headers())).json()
    assert any(i["kind"] == "action" for i in inbox["items"])

    # Agent 不能批准
    assert (await client.post(f"{API}/action-cards/{cid}/approve",
                              headers=auth_headers("pm"))).status_code == 403
    # 自然人批准 → 执行（任务 closed）
    r = await client.post(f"{API}/action-cards/{cid}/approve", headers=human_headers())
    assert r.status_code == 200 and r.json()["status"] == "executed"
    task = (await client.get(f"{API}/tasks/T-ACT", headers=auth_headers())).json()
    assert task["status"] == "closed"
    sync_todos(client)
    inbox = (await client.get(f"{API}/inbox", headers=auth_headers())).json()
    assert not any(i["kind"] == "action" for i in inbox["items"])


async def test_action_card_mutations_publish_refresh_signal(
        client, seeded, monkeypatch):
    """动作卡是收件箱待办：prepare/approve 必须广播刷新信号。"""
    from anvil.api import events

    published: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        events, "publish", lambda topic, payload=None: published.append((topic, payload or {})))

    r = await client.post(f"{API}/action-cards", headers=auth_headers("pm"), json={
        "kind": "task.cancel", "task_id": "T-ACT", "reason": "取消"})
    assert r.status_code == 201, r.text
    assert any(p.get("kind") == "action_card" and p.get("status") == "pending"
               for topic, p in published if topic == "task"), published

    cid = r.json()["id"]
    assert (await client.post(
        f"{API}/action-cards/{cid}/approve", headers=human_headers())).status_code == 200
    assert any(p.get("kind") == "action_card" and p.get("status") == "executed"
               for topic, p in published if topic == "task"), published


def _seed_cards_and_scoped_sessions(app) -> None:
    """同一角色横跨两个任务的卡片 + 运行级/角色级真实会话 token。

    测试旁路身份（ANVIL_TEST_AUTH）被 access.is_agent 排除，因此授权过滤
    必须用 sessions 表中的真实 token 覆盖。
    """
    now = now_iso()
    conn = open_conn(app.state.db_path)
    try:
        conn.executemany(
            "INSERT INTO action_cards (id, role_slug, task_id, kind, payload_json, "
            "status, created_at) VALUES (?,?,?,?, '{}', 'pending', ?)",
            [
                ("C-A", "worker", "T-A", "task.cancel", now),
                ("C-B", "worker", "T-B", "task.cancel", now),
                ("C-OTHER", "other", "T-A", "task.cancel", now),
            ],
        )
        conn.execute(
            "INSERT INTO sessions (token, role_slug, task_id, created_at) "
            "VALUES ('tok-run-a','worker','T-A',?)", (now,))
        conn.execute(
            "INSERT INTO sessions (token, role_slug, created_at) "
            "VALUES ('tok-role','worker',?)", (now,))
        conn.commit()
    finally:
        conn.close()


async def test_action_cards_run_token_filters_by_task_and_role(client, app):
    """P0-6: run 级 token 只看到本任务、本角色的卡片，跨任务被过滤。"""
    _seed_cards_and_scoped_sessions(app)

    as_run = await client.get(
        f"{API}/action-cards", headers={"X-Anvil-Session": "tok-run-a"})
    assert as_run.status_code == 200, as_run.text
    assert {c["id"] for c in as_run.json()} == {"C-A"}


async def test_action_cards_role_token_still_filters_by_role(client, app):
    """角色级（无 task 绑定）token 保持原有行为：同角色跨任务可见，他角色不可见。"""
    _seed_cards_and_scoped_sessions(app)

    as_role = await client.get(
        f"{API}/action-cards", headers={"X-Anvil-Session": "tok-role"})
    assert as_role.status_code == 200, as_role.text
    assert {c["id"] for c in as_role.json()} == {"C-A", "C-B"}


async def test_action_cards_human_sees_all(client, app):
    """human 不受 task/role 过滤限制。"""
    _seed_cards_and_scoped_sessions(app)

    as_human = await client.get(f"{API}/action-cards", headers=human_headers())
    assert as_human.status_code == 200, as_human.text
    assert {c["id"] for c in as_human.json()} == {"C-A", "C-B", "C-OTHER"}


async def test_reject_action_does_not_execute(client, seeded):
    # reopen 只能针对已终止任务；先人工终止。
    closed = await client.post(f"{API}/tasks/T-ACT/cancel", headers=human_headers())
    assert closed.json()["status"] == "closed"
    r = await client.post(f"{API}/action-cards", headers=auth_headers("pm"), json={
        "kind": "task.reopen", "task_id": "T-ACT", "reason": "再开一下"})
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    r = await client.post(f"{API}/action-cards/{cid}/reject", headers=human_headers())
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    task = (await client.get(f"{API}/tasks/T-ACT", headers=auth_headers())).json()
    assert task["status"] == "closed"
