"""API write path (ticket 01): a single-target mention records a delivery."""
from __future__ import annotations

from tests.inbox_support import sync_todos

import json

import pytest

pytest.importorskip("anvil.main")

from anvil.db import open_conn  # noqa: E402
from tests.conftest import (  # noqa: E402
    API, auth_headers, human_headers, role_payload, runtime_payload,
    task_payload,
)


class _Orch:
    def __init__(self):
        self.pumped = []

    def pump(self, db_path, run_id, event, payload=None):
        self.pumped.append((run_id, event, payload or {}))

    def resume_review(self, db_path, run_id, approve):
        return False


@pytest.fixture
async def seeded(client, app):
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    for slug in ("pm", "qa", "dev"):
        await client.post(f"{API}/roles", json=role_payload(slug), headers=auth_headers())
        published = await client.post(f"{API}/roles/{slug}/publish",
                                      headers=human_headers())
        assert published.status_code == 200, published.text
    app.state.orchestrator = _Orch()
    return app.state.orchestrator


async def test_single_target_mention_records_delivery_and_wakes(client, app, seeded):
    r = await client.post(f"{API}/tasks", headers=auth_headers(),
                          json=task_payload(id="T-DELIVERY", assignee="pm"))
    assert r.status_code == 201, r.text

    m = await client.post(
        f"{API}/tasks/T-DELIVERY/mention", headers=auth_headers("pm"),
        json={"target": "qa", "message": "@qa: 请确认接口"})
    assert m.status_code == 200, m.text

    conn = open_conn(app.state.db_path)
    try:
        row = conn.execute(
            "SELECT d.id, d.role_slug, d.state, a.payload_json "
            "FROM mention_deliveries d JOIN activities a ON a.id=d.activity_id "
            "WHERE a.task_id='T-DELIVERY'").fetchone()
        assert row is not None
        payload = json.loads(row["payload_json"])
        assert row["role_slug"] == "qa"
        assert row["state"] == "woken"          # synchronous API wake consumed it
        assert payload["target"] == "qa"
        assert payload["recipients"] == ["qa"]
        assert payload["message"] == "请确认接口"
        assert any(event == "wake" for _, event, _ in seeded.pumped)
    finally:
        conn.close()


def _mentions(conn, task_id):
    return [dict(r) for r in conn.execute(
        "SELECT a.id, a.role_slug, a.payload_json FROM activities a "
        "WHERE a.task_id=? AND a.kind='mention' ORDER BY a.id",
        (task_id,)).fetchall()]


def _deliveries(conn, activity_id):
    rows = conn.execute(
        "SELECT role_slug, state FROM mention_deliveries WHERE activity_id=? "
        "ORDER BY role_slug", (activity_id,)).fetchall()
    return {row["role_slug"]: row["state"] for row in rows}


async def test_reply_creates_threaded_message_and_defaults_to_parent_sender(
        client, app, seeded):
    r = await client.post(f"{API}/tasks", headers=auth_headers(),
                          json=task_payload(id="T-THREAD", assignee="pm"))
    assert r.status_code == 201, r.text

    parent = await client.post(
        f"{API}/tasks/T-THREAD/mention", headers=auth_headers("pm"),
        json={"mentions": ["qa", "dev"], "message": "请会签"})
    assert parent.status_code == 200, parent.text

    conn = open_conn(app.state.db_path)
    try:
        parent_row = _mentions(conn, "T-THREAD")[-1]
        parent_id = parent_row["id"]
    finally:
        conn.close()

    reply = await client.post(
        f"{API}/tasks/T-THREAD/mention", headers=auth_headers("qa"),
        json={"reply_to": str(parent_id), "message": "收到，已确认"})
    assert reply.status_code == 200, reply.text

    conn = open_conn(app.state.db_path)
    try:
        rows = _mentions(conn, "T-THREAD")
        assert len(rows) == 2
        # The parent is never rewritten by the reply.
        parent_payload = json.loads(rows[0]["payload_json"])
        assert "thread_id" not in parent_payload
        assert "reply_to" not in parent_payload

        child = rows[1]
        payload = json.loads(child["payload_json"])
        assert payload["thread_id"] == str(parent_id)
        assert payload["reply_to"] == str(parent_id)
        assert payload["recipients"] == ["pm"]
        assert payload["message"] == "收到，已确认"
        assert _deliveries(conn, child["id"]) == {"pm": "woken"}
        # dev was a parent recipient but is not addressed in the reply.
        assert "dev" not in _deliveries(conn, child["id"])
    finally:
        conn.close()


async def test_reply_with_explicit_mentions_targets_only_those_recipients(
        client, app, seeded):
    r = await client.post(f"{API}/tasks", headers=auth_headers(),
                          json=task_payload(id="T-THREAD-MENTIONS", assignee="pm"))
    assert r.status_code == 201, r.text

    parent = await client.post(
        f"{API}/tasks/T-THREAD-MENTIONS/mention", headers=auth_headers("pm"),
        json={"mentions": ["qa", "dev"], "message": "请会签"})
    assert parent.status_code == 200, parent.text

    conn = open_conn(app.state.db_path)
    try:
        parent_id = _mentions(conn, "T-THREAD-MENTIONS")[-1]["id"]
    finally:
        conn.close()

    # Multiple explicit recipients in one threaded reply are allowed (the old
    # single-recipient rule only guards decision answers).
    reply = await client.post(
        f"{API}/tasks/T-THREAD-MENTIONS/mention", headers=auth_headers("qa"),
        json={"reply_to": str(parent_id), "mentions": ["dev", "pm"],
              "message": "补充说明"})
    assert reply.status_code == 200, reply.text

    conn = open_conn(app.state.db_path)
    try:
        child = _mentions(conn, "T-THREAD-MENTIONS")[-1]
        payload = json.loads(child["payload_json"])
        assert payload["reply_to"] == str(parent_id)
        assert payload["recipients"] == ["dev", "pm"]
        assert _deliveries(conn, child["id"]) == {"dev": "woken", "pm": "woken"}
    finally:
        conn.close()


async def test_human_thread_reply_routes_back_to_parent_sender(
        client, app, seeded):
    r = await client.post(f"{API}/tasks", headers=auth_headers(),
                          json=task_payload(id="T-HUMAN-THREAD", assignee="pm"))
    assert r.status_code == 201, r.text

    parent = await client.post(
        f"{API}/tasks/T-HUMAN-THREAD/mention", headers=auth_headers("pm"),
        json={"target": "qa", "message": "请确认接口"})
    assert parent.status_code == 200, parent.text

    conn = open_conn(app.state.db_path)
    try:
        parent_id = _mentions(conn, "T-HUMAN-THREAD")[-1]["id"]
    finally:
        conn.close()

    reply = await client.post(
        f"{API}/tasks/T-HUMAN-THREAD/mention", headers=auth_headers("human"),
        json={"reply_to": str(parent_id), "message": "同意，按这个来"})
    assert reply.status_code == 200, reply.text

    conn = open_conn(app.state.db_path)
    try:
        child = _mentions(conn, "T-HUMAN-THREAD")[-1]
        payload = json.loads(child["payload_json"])
        assert payload["reply_to"] == str(parent_id)
        assert payload["recipients"] == ["pm"]
        assert _deliveries(conn, child["id"]) == {"pm": "woken"}
    finally:
        conn.close()


async def test_non_activity_reply_to_keeps_legacy_decision_behavior(
        client, app, seeded):
    r = await client.post(f"{API}/tasks", headers=auth_headers(),
                          json=task_payload(id="T-LEGACY-REPLY", assignee="pm"))
    assert r.status_code == 201, r.text

    # An unknown decision id still flows through the old reply_to handling for
    # a human sender instead of being mistaken for a thread parent.
    reply = await client.post(
        f"{API}/tasks/T-LEGACY-REPLY/mention", headers=auth_headers("human"),
        json={"target": "qa", "reply_to": "dec-does-not-exist", "message": "同意"})
    assert reply.status_code == 404, reply.text


async def test_unknown_target_stays_pending_for_outbox(client, app, seeded):
    r = await client.post(f"{API}/tasks", headers=auth_headers(),
                          json=task_payload(id="T-UNKNOWN", assignee="pm"))
    assert r.status_code == 201, r.text

    m = await client.post(
        f"{API}/tasks/T-UNKNOWN/mention", headers=auth_headers("pm"),
        json={"target": "ghost", "message": "请处理"})
    assert m.status_code == 200, m.text

    conn = open_conn(app.state.db_path)
    try:
        row = conn.execute(
            "SELECT d.state FROM mention_deliveries d JOIN activities a "
            "ON a.id=d.activity_id WHERE a.task_id='T-UNKNOWN'").fetchone()
        assert row is not None and row["state"] == "pending"
    finally:
        conn.close()


def _delivery_states(conn, task_id: str, activity_id: int | None = None):
    sql = ("SELECT d.activity_id, d.role_slug, d.state FROM mention_deliveries d "
           "JOIN activities a ON a.id=d.activity_id WHERE a.task_id=?")
    params: list = [task_id]
    if activity_id is not None:
        sql += " AND d.activity_id=?"
        params.append(activity_id)
    return {(r["activity_id"], r["role_slug"]): r["state"]
            for r in conn.execute(sql, tuple(params)).fetchall()}


async def test_mixed_human_and_role_mention_creates_both_deliveries(
        client, app, seeded):
    r = await client.post(f"{API}/tasks", headers=auth_headers(),
                          json=task_payload(id="T-MIX", assignee="pm"))
    assert r.status_code == 201, r.text

    m = await client.post(
        f"{API}/tasks/T-MIX/mention", headers=auth_headers("pm"),
        json={"mentions": ["human", "qa"],
              "message": "@human @qa: 请一起确认", "need_reply": True, "interrupt_hints": {"irreversible": True}})
    assert m.status_code == 200, m.text

    conn = open_conn(app.state.db_path)
    try:
        activity_ids = [r["id"] for r in conn.execute(
            "SELECT id FROM activities WHERE task_id='T-MIX' "
            "AND kind='mention'").fetchall()]
        assert len(activity_ids) == 1
        states = _delivery_states(conn, "T-MIX")
        assert states[(activity_ids[0], "human")] == "pending"
        assert states[(activity_ids[0], "qa")] in {
            "pending", "notified", "woken"}
    finally:
        conn.close()

    sync_todos(client)
    inbox = await client.get(f"{API}/inbox", headers=human_headers())
    assert inbox.status_code == 200, inbox.text
    mentions = [i for i in inbox.json()["items"] if i["kind"] == "mention"]
    assert len(mentions) == 1
    assert mentions[0]["task_id"] == "T-MIX"


async def test_human_ack_marks_only_human_delivery_read(client, app, seeded):
    r = await client.post(f"{API}/tasks", headers=auth_headers(),
                          json=task_payload(id="T-ACK", assignee="pm"))
    assert r.status_code == 201, r.text
    m = await client.post(
        f"{API}/tasks/T-ACK/mention", headers=auth_headers("pm"),
        json={"mentions": ["human", "qa"], "message": "仅通知",
              "notify": True})
    assert m.status_code == 200, m.text

    sync_todos(client)
    inbox = await client.get(f"{API}/inbox", headers=human_headers())
    assert not any(i["kind"] == "notification" for i in inbox.json()["items"])
    notices = (await client.get(f"{API}/human-todos?kind=l4_notice",
                                headers=human_headers())).json()["items"]
    item = next(i for i in notices if i["task_id"] == "T-ACK")
    acked = await client.post(
        f"{API}/inbox/ack", json={"todo_id": item["id"]},
        headers=human_headers())
    assert acked.status_code == 200, acked.text

    conn = open_conn(app.state.db_path)
    try:
        states = _delivery_states(conn, "T-ACK")
        human = [s for (_, role), s in states.items() if role == "human"]
        role = [s for (_, role), s in states.items() if role == "qa"]
        assert human == ["read"]
        assert role and role[0] not in ("read", "answered")
    finally:
        conn.close()

    sync_todos(client)
    after = await client.get(f"{API}/inbox", headers=human_headers())
    assert all(i["kind"] != "notification" for i in after.json()["items"])


async def test_human_reply_answers_delivery_without_touching_role(
        client, app, seeded):
    r = await client.post(f"{API}/tasks", headers=auth_headers(),
                          json=task_payload(id="T-REPLY-D", assignee="pm"))
    assert r.status_code == 201, r.text
    m = await client.post(
        f"{API}/tasks/T-REPLY-D/mention", headers=auth_headers("pm"),
        json={"mentions": ["human", "qa"], "message": "请确认",
              "need_reply": True, "interrupt_hints": {"irreversible": True}})
    assert m.status_code == 200, m.text

    conn = open_conn(app.state.db_path)
    try:
        activity_id = conn.execute(
            "SELECT id FROM activities WHERE task_id='T-REPLY-D' "
            "AND kind='mention' ORDER BY id LIMIT 1").fetchone()["id"]
        before = _delivery_states(conn, "T-REPLY-D", activity_id)
        assert before[(activity_id, "human")] == "pending"
        qa_before = before[(activity_id, "qa")]
    finally:
        conn.close()

    reply = await client.post(
        f"{API}/tasks/T-REPLY-D/mention", headers=human_headers(),
        json={"target": "pm", "message": "已确认，继续"})
    assert reply.status_code == 200, reply.text

    conn = open_conn(app.state.db_path)
    try:
        after = _delivery_states(conn, "T-REPLY-D", activity_id)
        assert after[(activity_id, "human")] == "answered"
        assert after[(activity_id, "qa")] == qa_before
    finally:
        conn.close()


async def test_human_deliveries_collapse_latest_per_sender(client, app, seeded):
    r = await client.post(f"{API}/tasks", headers=auth_headers(),
                          json=task_payload(id="T-LATEST", assignee="pm"))
    assert r.status_code == 201, r.text
    for message in ("第一条问题", "第二条问题"):
        sent = await client.post(
            f"{API}/tasks/T-LATEST/mention", headers=auth_headers("pm"),
            json={"target": "human", "message": message, "need_reply": True, "interrupt_hints": {"irreversible": True}})
        assert sent.status_code == 200, sent.text

    sync_todos(client)
    inbox = await client.get(f"{API}/inbox", headers=human_headers())
    mentions = [i for i in inbox.json()["items"] if i["kind"] == "mention"]
    assert len(mentions) == 1
    assert "第二条问题" in mentions[0]["title"]
    assert "第一条问题" not in mentions[0]["title"]


async def test_decision_requires_a_single_human_recipient(client, app, seeded):
    r = await client.post(f"{API}/tasks", headers=auth_headers(),
                          json=task_payload(id="T-DEC-MULTI", assignee="pm"))
    assert r.status_code == 201, r.text
    m = await client.post(
        f"{API}/tasks/T-DEC-MULTI/mention", headers=auth_headers("pm"),
        json={"mentions": ["human", "qa"], "message": "请拍板",
              "decision": True})
    assert m.status_code == 400, m.text
    assert "single human" in m.text
