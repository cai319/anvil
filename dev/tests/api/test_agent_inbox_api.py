"""Agent Inbox API：check 只读、commit 推进、定向过滤（只收 @自己 的 mention）。"""
from __future__ import annotations

import json

import pytest

pytest.importorskip("anvil.main")
from anvil.db import open_conn  # noqa: E402
from anvil.util import now_iso  # noqa: E402
from tests.conftest import API, auth_headers, human_headers, task_payload  # noqa: E402


def _activity(conn, task_id, text, *, cycle_key=None, slice_key=None):
    conn.execute(
        "INSERT INTO activities "
        "(task_id, role_slug, kind, payload_json, created_at, slice_key, cycle_key) "
        "VALUES (?,?,?,?,?,?,?)",
        (task_id, "pm", "comment", json.dumps({"body": text}),
         now_iso(), slice_key, cycle_key),
    )


async def test_me_inbox_check_and_commit(client):
    await client.post(f"{API}/tasks", json=task_payload(id="T-IB"), headers=auth_headers())
    await client.post(f"{API}/tasks/T-IB/comment", json={"body": "广播：接口更新"},
                      headers=auth_headers("pm"))
    await client.post(f"{API}/tasks/T-IB/mention",
                      json={"target": "developer", "message": "@dev 请确认"},
                      headers=auth_headers("pm"))
    await client.post(f"{API}/tasks/T-IB/mention",
                      json={"target": "tester", "message": "@tester 与你无关"},
                      headers=auth_headers("pm"))

    r = await client.get(f"{API}/me/inbox?task_id=T-IB",
                         headers=auth_headers("developer"))
    assert r.status_code == 200
    body = r.json()
    texts = [i["text"] for i in body["items"]]
    assert any("广播：接口更新" in t for t in texts)
    assert any("请确认" in t for t in texts)
    assert not any("与你无关" in t for t in texts)  # 定向过滤
    assert body["unread"] == 2

    # check 不推进 cursor
    again = await client.get(f"{API}/me/inbox?task_id=T-IB", headers=auth_headers("developer"))
    assert again.json()["unread"] == 2

    up_to = body["items"][-1]["id"]
    c = await client.post(f"{API}/me/inbox/commit",
                          json={"task_id": "T-IB", "up_to": up_to},
                          headers=auth_headers("developer"))
    assert c.status_code == 200 and c.json()["cursor"] == up_to
    after = await client.get(f"{API}/me/inbox?task_id=T-IB", headers=auth_headers("developer"))
    assert after.json()["unread"] == 0


async def test_inbox_resolves_task_from_active_run(client, app):
    await client.post(f"{API}/tasks", json=task_payload(id="T-IB2", assignees=["developer"]),
                      headers=auth_headers())
    await client.post(f"{API}/tasks/T-IB2/comment", json={"body": "有更新"},
                      headers=auth_headers("pm"))
    # 不带 task_id：按角色活跃 run 解析（Agent 的常驻会话里 ANVIL_TASK_ID 可能为空）
    r = await client.get(f"{API}/runs?task_id=T-IB2", headers=human_headers())
    assert r.status_code == 200
    # 直接插入一个挂起 run，模拟角色的常驻会话
    from anvil.db import open_conn
    conn = open_conn(app.state.db_path)
    conn.execute("INSERT INTO runs (id, role_slug, task_id, status, started_at) "
                 "VALUES ('R-IB2','developer','T-IB2','suspended',?)", ("2026-01-01T00:00:00+00:00",))
    conn.commit(); conn.close()
    r = await client.get(f"{API}/me/inbox", headers=auth_headers("developer"))
    assert r.status_code == 200
    assert r.json()["task_id"] == "T-IB2"


async def test_me_inbox_scopes_by_cycle_key(client, app):
    """收件箱 scope 用 cycle_key；legacy slice_key 参数 v1.71 #182 起 422。"""
    await client.post(f"{API}/tasks", json=task_payload(
        id="T-IB-CYCLE", assignees=["developer"]), headers=auth_headers())
    conn = open_conn(app.state.db_path)
    try:
        _activity(conn, "T-IB-CYCLE", "A-new", cycle_key="A", slice_key="A")
        _activity(conn, "T-IB-CYCLE", "A-legacy", slice_key="A")
        _activity(conn, "T-IB-CYCLE", "B-only", cycle_key="B", slice_key="B")
        _activity(conn, "T-IB-CYCLE", "task-wide")
        conn.commit()
    finally:
        conn.close()

    r = await client.get(
        f"{API}/me/inbox?task_id=T-IB-CYCLE&cycle_key=A",
        headers=auth_headers("developer"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["cycle_key"] == "A"
    assert "slice_key" not in body  # T46 contract：公开输出只剩 cycle_key
    texts = [i["text"] for i in body["items"]]
    assert {"A-new", "A-legacy", "task-wide"} <= set(texts)
    assert "B-only" not in texts
    assert body["unread"] == 3

    legacy = await client.get(
        f"{API}/me/inbox?task_id=T-IB-CYCLE&slice_key=A",
        headers=auth_headers("developer"))
    assert legacy.status_code == 422, legacy.text
    assert "cycle_key" in str(legacy.json()["detail"])


async def test_me_inbox_commit_cycle_key_writes_cycle_only_cursor(client, app):
    await client.post(f"{API}/tasks", json=task_payload(
        id="T-IB-COMMIT", assignees=["developer"]), headers=auth_headers())
    conn = open_conn(app.state.db_path)
    try:
        _activity(conn, "T-IB-COMMIT", "A-unread", cycle_key="A", slice_key="A")
        _activity(conn, "T-IB-COMMIT", "B-unread", cycle_key="B", slice_key="B")
        conn.commit()
    finally:
        conn.close()

    checked = await client.get(
        f"{API}/me/inbox?task_id=T-IB-COMMIT&cycle_key=A",
        headers=auth_headers("developer"))
    up_to = checked.json()["items"][-1]["id"]
    committed = await client.post(
        f"{API}/me/inbox/commit",
        json={"task_id": "T-IB-COMMIT", "up_to": up_to, "cycle_key": "A"},
        headers=auth_headers("developer"))
    assert committed.status_code == 200, committed.text
    body = committed.json()
    assert body["cycle_key"] == "A"
    assert "slice_key" not in body
    assert body["cursor"] == up_to

    conn = open_conn(app.state.db_path)
    try:
        row = conn.execute(
            "SELECT slice_key, cycle_key FROM role_inbox_cursors "
            "WHERE role_slug='developer' AND task_id='T-IB-COMMIT' "
            "AND COALESCE(cycle_key, slice_key)='A'").fetchone()
    finally:
        conn.close()
    assert row is not None
    assert row["slice_key"] in (None, "")
    assert row["cycle_key"] == "A"

    a_after = await client.get(
        f"{API}/me/inbox?task_id=T-IB-COMMIT&cycle_key=A",
        headers=auth_headers("developer"))
    b_after = await client.get(
        f"{API}/me/inbox?task_id=T-IB-COMMIT&cycle_key=B",
        headers=auth_headers("developer"))
    assert a_after.json()["unread"] == 0
    assert b_after.json()["unread"] == 1


async def test_bound_session_uses_run_cycle_key(client, app):
    """运行级 token 的收件箱 scope 优先取 run.cycle_key。"""
    await client.post(f"{API}/tasks", json=task_payload(
        id="T-BOUND", assignees=["developer"]), headers=auth_headers())
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at, "
            " slice_key, cycle_key) "
            "VALUES ('R-BOUND','developer','T-BOUND','suspended',?,"
            " 'legacy-cycle','run-cycle')", (now_iso(),))
        conn.execute(
            "INSERT INTO sessions (token, role_slug, run_id, task_id, created_at) "
            "VALUES ('tok-bound','developer','R-BOUND','T-BOUND',?)", (now_iso(),))
        _activity(conn, "T-BOUND", "run-cycle-msg", cycle_key="run-cycle")
        _activity(conn, "T-BOUND", "other-cycle-msg", cycle_key="legacy-cycle")
        conn.commit()
    finally:
        conn.close()

    r = await client.get(
        f"{API}/me/inbox", headers={"X-Anvil-Session": "tok-bound"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["task_id"] == "T-BOUND"
    assert body["cycle_key"] == "run-cycle"
    texts = [i["text"] for i in body["items"]]
    assert "run-cycle-msg" in texts
    assert "other-cycle-msg" not in texts


async def test_bound_session_reads_run_cycle_key(client, app):
    """绑定会话按 run 的 cycle_key 定 scope（回填后的旧 run 同样可读）。"""
    await client.post(f"{API}/tasks", json=task_payload(
        id="T-BOUND-LEGACY", assignees=["developer"]), headers=auth_headers())
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at, cycle_key) "
            "VALUES ('R-BOUND-LEGACY','developer','T-BOUND-LEGACY','suspended',?,"
            " 'legacy-cycle')", (now_iso(),))
        conn.execute(
            "INSERT INTO sessions (token, role_slug, run_id, task_id, created_at) "
            "VALUES ('tok-bound-legacy','developer','R-BOUND-LEGACY',"
            "'T-BOUND-LEGACY',?)", (now_iso(),))
        _activity(conn, "T-BOUND-LEGACY", "legacy-msg", cycle_key="legacy-cycle")
        _activity(conn, "T-BOUND-LEGACY", "other-msg", cycle_key="other-cycle")
        conn.commit()
    finally:
        conn.close()

    r = await client.get(
        f"{API}/me/inbox", headers={"X-Anvil-Session": "tok-bound-legacy"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["cycle_key"] == "legacy-cycle"
    assert "slice_key" not in body
    texts = [i["text"] for i in body["items"]]
    assert "legacy-msg" in texts
    assert "other-msg" not in texts
