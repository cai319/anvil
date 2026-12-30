"""API write path (ticket 02): one request, one message, N deliveries."""
from __future__ import annotations

import json

import pytest

pytest.importorskip("anvil.main")

from anvil.db import open_conn  # noqa: E402
from anvil.services import agent_inbox  # noqa: E402
from tests.conftest import (  # noqa: E402
    API, auth_headers, role_payload, runtime_payload, task_payload,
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
    app.state.orchestrator = _Orch()
    return app.state.orchestrator


def _mention_row(conn, task_id):
    return conn.execute(
        "SELECT a.id, a.payload_json FROM activities a "
        "WHERE a.task_id=? AND a.kind='mention' ORDER BY a.id DESC LIMIT 1",
        (task_id,)).fetchone()


def _deliveries(conn, activity_id):
    rows = conn.execute(
        "SELECT role_slug, state FROM mention_deliveries WHERE activity_id=? "
        "ORDER BY role_slug", (activity_id,)).fetchall()
    return {row["role_slug"]: row["state"] for row in rows}


async def test_multi_recipient_request_is_one_activity_with_n_deliveries(
        client, app, seeded):
    r = await client.post(f"{API}/tasks", headers=auth_headers(),
                          json=task_payload(id="T-MULTI", assignee="pm"))
    assert r.status_code == 201, r.text

    m = await client.post(
        f"{API}/tasks/T-MULTI/mention", headers=auth_headers("pm"),
        json={"mentions": ["qa", "dev"], "message": "@qa @dev: 请会签"})
    assert m.status_code == 200, m.text

    conn = open_conn(app.state.db_path)
    try:
        activities = conn.execute(
            "SELECT COUNT(*) AS n FROM activities "
            "WHERE task_id='T-MULTI' AND kind='mention'").fetchone()["n"]
        assert activities == 1

        row = _mention_row(conn, "T-MULTI")
        payload = json.loads(row["payload_json"])
        assert payload["recipients"] == ["qa", "dev"]
        assert payload["target"] == "qa"      # legacy single-value key kept
        assert payload["message"] == "请会签"  # leading @ list stripped once
        assert _deliveries(conn, row["id"]) == {"dev": "woken", "qa": "woken"}

        # Every recipient sees the same clean message in its agent inbox.
        for role in ("qa", "dev"):
            items = agent_inbox.items(conn, role, "T-MULTI")
            texts = [item["text"] for item in items]
            assert any("请会签" in text for text in texts)
            assert all("@qa @dev" not in text for text in texts)
    finally:
        conn.close()


async def test_publishes_one_mention_event_per_recipient(
        client, app, seeded, monkeypatch):
    from anvil.api import events as events_module

    published = []
    monkeypatch.setattr(
        events_module, "publish",
        lambda topic, payload=None: published.append((topic, payload or {})))

    r = await client.post(f"{API}/tasks", headers=auth_headers(),
                          json=task_payload(id="T-EVENTS", assignee="pm"))
    assert r.status_code == 201, r.text

    m = await client.post(
        f"{API}/tasks/T-EVENTS/mention", headers=auth_headers("pm"),
        json={"mentions": ["qa", "dev"], "message": "请处理"})
    assert m.status_code == 200, m.text

    targets = [payload["target"] for topic, payload in published
               if topic == "task" and payload.get("kind") == "mention"]
    assert targets == ["qa", "dev"]


async def test_duplicate_recipients_are_deduped(client, app, seeded):
    r = await client.post(f"{API}/tasks", headers=auth_headers(),
                          json=task_payload(id="T-DEDUPE", assignee="pm"))
    assert r.status_code == 201, r.text

    m = await client.post(
        f"{API}/tasks/T-DEDUPE/mention", headers=auth_headers("pm"),
        json={"mentions": ["qa", " qa ", "dev"], "message": "请处理"})
    assert m.status_code == 200, m.text

    conn = open_conn(app.state.db_path)
    try:
        row = _mention_row(conn, "T-DEDUPE")
        assert json.loads(row["payload_json"])["recipients"] == ["qa", "dev"]
        assert _deliveries(conn, row["id"]) == {"dev": "woken", "qa": "woken"}
    finally:
        conn.close()


async def test_unknown_recipient_stays_pending_while_known_recipient_wakes(
        client, app, seeded):
    r = await client.post(f"{API}/tasks", headers=auth_headers(),
                          json=task_payload(id="T-GHOST", assignee="pm"))
    assert r.status_code == 201, r.text

    m = await client.post(
        f"{API}/tasks/T-GHOST/mention", headers=auth_headers("pm"),
        json={"mentions": ["ghost", "qa"], "message": "@ghost @qa: 请处理"})
    assert m.status_code == 200, m.text

    conn = open_conn(app.state.db_path)
    try:
        row = _mention_row(conn, "T-GHOST")
        assert _deliveries(conn, row["id"]) == {"ghost": "pending", "qa": "woken"}
    finally:
        conn.close()


@pytest.mark.parametrize("payload", [
    {"mentions": [], "message": "x"},
    {"mentions": ["", "   "], "message": "x"},
    {"mentions": ["qa", 3], "message": "x"},
    {"mentions": [f"role{i}" for i in range(21)], "message": "x"},
])
async def test_invalid_mentions_are_rejected_400(client, app, seeded, payload):
    r = await client.post(f"{API}/tasks", headers=auth_headers(),
                          json=task_payload(id="T-BAD", assignee="pm"))
    assert r.status_code == 201, r.text

    m = await client.post(f"{API}/tasks/T-BAD/mention",
                          headers=auth_headers("pm"), json=payload)
    assert m.status_code == 400, m.text


async def test_decision_with_multiple_recipients_is_rejected(client, app, seeded):
    r = await client.post(f"{API}/tasks", headers=auth_headers(),
                          json=task_payload(id="T-DEC-MULTI", assignee="pm"))
    assert r.status_code == 201, r.text

    m = await client.post(
        f"{API}/tasks/T-DEC-MULTI/mention", headers=auth_headers("pm"),
        json={"mentions": ["human", "qa"], "message": "请拍板",
              "decision": True})
    assert m.status_code == 400, m.text


async def test_reply_to_with_multiple_recipients_is_rejected(client, app, seeded):
    r = await client.post(f"{API}/tasks", headers=auth_headers(),
                          json=task_payload(id="T-REPLY-MULTI", assignee="pm"))
    assert r.status_code == 201, r.text

    m = await client.post(
        f"{API}/tasks/T-REPLY-MULTI/mention", headers=auth_headers("pm"),
        json={"mentions": ["qa", "dev"], "message": "同意", "reply_to": "D-1"})
    assert m.status_code == 400, m.text


async def test_clarify_with_multiple_recipients_is_rejected(client, app, seeded):
    r = await client.post(f"{API}/tasks", headers=auth_headers(),
                          json=task_payload(id="T-CLAR-MULTI", assignee="pm"))
    assert r.status_code == 201, r.text
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "UPDATE tasks SET clarification_status='in_progress' WHERE id=?",
            ("T-CLAR-MULTI",))
        conn.commit()
    finally:
        conn.close()

    # Non-human sender + active clarification makes target=human a clarify
    # mention; mixing in another recipient must be rejected.
    m = await client.post(
        f"{API}/tasks/T-CLAR-MULTI/mention", headers=auth_headers("qa"),
        json={"mentions": ["human", "qa"], "message": "补充说明"})
    assert m.status_code == 400, m.text


async def test_legacy_single_target_request_is_unchanged(client, app, seeded):
    r = await client.post(f"{API}/tasks", headers=auth_headers(),
                          json=task_payload(id="T-LEGACY", assignee="pm"))
    assert r.status_code == 201, r.text

    m = await client.post(
        f"{API}/tasks/T-LEGACY/mention", headers=auth_headers("pm"),
        json={"target": "qa", "message": "@qa: 请确认接口"})
    assert m.status_code == 200, m.text

    conn = open_conn(app.state.db_path)
    try:
        row = _mention_row(conn, "T-LEGACY")
        payload = json.loads(row["payload_json"])
        assert payload["target"] == "qa"
        assert payload["recipients"] == ["qa"]
        assert payload["message"] == "请确认接口"
        assert _deliveries(conn, row["id"]) == {"qa": "woken"}
    finally:
        conn.close()


async def test_api_wake_and_scheduler_share_one_delivery_claim(
        client, app, seeded, monkeypatch):
    from anvil.services import mentions, mention_wake

    created = await client.post(f"{API}/tasks", headers=auth_headers(),
                                json=task_payload(id="T-RACE", assignee="pm"))
    assert created.status_code == 201
    seen = []

    def wake(*args, **kwargs):
        if seen:
            seen.append("duplicate")
            return True
        seen.append("api")
        other = open_conn(app.state.db_path)
        try:
            seen.append(mentions.process_due(other)["attempted"])
            other.commit()
        finally:
            other.close()
        return False  # the scheduler must be able to take over after the call

    monkeypatch.setattr(mention_wake, "wake_mentioned_role", wake)
    result = await client.post(
        f"{API}/tasks/T-RACE/mention", headers=auth_headers("pm"),
        json={"mentions": ["qa"], "message": "请会签"})
    assert result.status_code == 200
    assert seen == ["api", 0]
    conn = open_conn(app.state.db_path)
    try:
        monkeypatch.setattr(mention_wake, "wake_mentioned_role", lambda *a, **kw: True)
        assert mentions.process_due(conn)["woken"] == 1
    finally:
        conn.close()
