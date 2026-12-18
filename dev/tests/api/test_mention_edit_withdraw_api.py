"""H8 HTTP surface: task-scoped mention edit/withdraw.

Asserts only HTTP-visible behavior: status codes, authorization boundaries and
the timeline payload after the mutation. The service state machine is covered by
``tests/test_mention_edit_withdraw.py``.
"""
from __future__ import annotations

import pytest

pytest.importorskip("anvil.main")

from anvil.db import open_conn  # noqa: E402
from anvil.services import mentions  # noqa: E402
from tests.conftest import API  # noqa: E402
from tests.conftest import (  # noqa: E402
    auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)


class _Orch:
    """Wake without spawning a real role process."""

    def __init__(self):
        self.pumped = []

    def pump(self, db_path, run_id, event, payload=None):
        self.pumped.append((run_id, event, payload or {}))

    def resume_review(self, db_path, run_id, approve):
        return False


@pytest.fixture
async def seeded(client):
    await client.post("/api/v1/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    for slug in ("pm", "qa-role"):
        await client.post("/api/v1/roles", json=role_payload(slug),
                          headers=auth_headers())
    await client.post("/api/v1/tasks",
                      json=task_payload(id="T-H8", assignees=["pm"]),
                      headers=auth_headers())
    r = await client.post(
        "/api/v1/tasks/T-H8/mention",
        json={"target": "human", "message": "请确认规则", "need_reply": True, "interrupt_hints": {"irreversible": True}},
        headers=auth_headers("pm"))
    assert r.status_code == 200, r.text
    timeline = await client.get(
        "/api/v1/tasks/T-H8/timeline", headers=human_headers())
    mention = next(e for e in timeline.json()["items"]
                   if e["kind"] == "mention"
                   and (e["payload"] or {}).get("target") == "human")
    return int(mention["key"].split("-", 1)[1])


async def _timeline_mention(client):
    timeline = await client.get(
        "/api/v1/tasks/T-H8/timeline", headers=human_headers())
    assert timeline.status_code == 200, timeline.text
    return next(e for e in timeline.json()["items"] if e["kind"] == "mention")


async def test_author_edits_mention_via_http(client, seeded):
    mention_id = seeded

    r = await client.patch(
        f"/api/v1/tasks/T-H8/mentions/{mention_id}",
        json={"message": "更新后的规则"}, headers=auth_headers("pm"))

    assert r.status_code == 200, r.text
    assert r.json()["id"] == "T-H8"
    entry = await _timeline_mention(client)
    assert entry["payload"]["message"] == "更新后的规则"
    assert entry["payload"]["reply_required"] is True


async def test_non_author_gets_403(client, seeded):
    mention_id = seeded

    r = await client.patch(
        f"/api/v1/tasks/T-H8/mentions/{mention_id}",
        json={"message": "x"}, headers=auth_headers("qa-role"))

    assert r.status_code == 403, r.text


async def test_human_cannot_edit_an_agent_mention(client, seeded):
    mention_id = seeded

    r = await client.patch(
        f"/api/v1/tasks/T-H8/mentions/{mention_id}",
        json={"message": "x"}, headers=human_headers())

    assert r.status_code == 403, r.text


async def test_human_response_makes_edit_a_conflict(client, seeded):
    mention_id = seeded
    await client.post("/api/v1/tasks/T-H8/comment", json={"body": "已确认"},
                      headers=human_headers())

    r = await client.patch(
        f"/api/v1/tasks/T-H8/mentions/{mention_id}",
        json={"message": "x"}, headers=auth_headers("pm"))

    assert r.status_code == 409, r.text


async def test_author_withdraws_and_second_withdraw_conflicts(client, seeded):
    mention_id = seeded

    r = await client.post(
        f"/api/v1/tasks/T-H8/mentions/{mention_id}/withdraw",
        json={}, headers=auth_headers("pm"))
    assert r.status_code == 200, r.text
    entry = await _timeline_mention(client)
    assert entry["payload"]["mention_reason"] == "withdrawn"
    assert entry["payload"]["withdrawn_by"] == "pm"

    again = await client.post(
        f"/api/v1/tasks/T-H8/mentions/{mention_id}/withdraw",
        json={}, headers=auth_headers("pm"))
    assert again.status_code == 409, again.text


async def test_mention_must_belong_to_the_task(client, seeded):
    r = await client.patch(
        "/api/v1/tasks/T-OTHER/mentions/999999",
        json={"message": "x"}, headers=auth_headers("pm"))
    assert r.status_code in (403, 404), r.text


# ---------------------------------------------------------------------------
# Message-level multi-recipient mutations (ticket 06)
# ---------------------------------------------------------------------------

@pytest.fixture
async def multi(client, app):
    """One activity addressed to two roles; returns the mention activity id."""
    await client.post(f"{API}/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    for slug in ("pm", "qa", "dev"):
        await client.post(f"{API}/roles", json=role_payload(slug),
                          headers=auth_headers())
    app.state.orchestrator = _Orch()
    created = await client.post(
        f"{API}/tasks", json=task_payload(id="T-MULTI", assignee="pm"),
        headers=auth_headers())
    assert created.status_code == 201, created.text
    sent = await client.post(
        f"{API}/tasks/T-MULTI/mention", headers=auth_headers("pm"),
        json={"mentions": ["qa", "dev"], "message": "请会签"})
    assert sent.status_code == 200, sent.text
    conn = open_conn(app.state.db_path)
    try:
        row = conn.execute(
            "SELECT id FROM activities WHERE task_id='T-MULTI' "
            "AND kind='mention' ORDER BY id DESC LIMIT 1").fetchone()
    finally:
        conn.close()
    return int(row["id"])


async def _multi_timeline(client):
    timeline = await client.get(
        f"{API}/tasks/T-MULTI/timeline", headers=human_headers())
    assert timeline.status_code == 200, timeline.text
    return next(e for e in timeline.json()["items"] if e["kind"] == "mention")


async def test_author_edits_multi_recipient_message(client, multi):
    r = await client.patch(
        f"{API}/tasks/T-MULTI/mentions/{multi}",
        json={"message": "更新后的会签"}, headers=auth_headers("pm"))

    assert r.status_code == 200, r.text
    entry = await _multi_timeline(client)
    assert entry["payload"]["message"] == "更新后的会签"
    assert entry["payload"]["recipients"] == ["qa", "dev"]


async def test_author_withdraws_multi_recipient_message(client, multi):
    r = await client.post(
        f"{API}/tasks/T-MULTI/mentions/{multi}/withdraw",
        json={}, headers=auth_headers("pm"))

    assert r.status_code == 200, r.text
    entry = await _multi_timeline(client)
    assert entry["payload"]["withdrawn_at"]
    assert entry["payload"]["withdrawn_by"] == "pm"
    assert entry["payload"]["delivery_states"] == {
        "qa": "suppressed", "dev": "suppressed"}

    again = await client.post(
        f"{API}/tasks/T-MULTI/mentions/{multi}/withdraw",
        json={}, headers=auth_headers("pm"))
    assert again.status_code == 409, again.text


async def test_one_recipient_response_blocks_both_mutations(
        client, app, multi):
    conn = open_conn(app.state.db_path)
    try:
        delivery = conn.execute(
            "SELECT id FROM mention_deliveries WHERE activity_id=? "
            "AND role_slug='dev'", (multi,)).fetchone()
        mentions.mark(conn, delivery["id"], mentions.ANSWERED, by="dev")
        conn.commit()
    finally:
        conn.close()

    edit = await client.patch(
        f"{API}/tasks/T-MULTI/mentions/{multi}",
        json={"message": "x"}, headers=auth_headers("pm"))
    assert edit.status_code == 409, edit.text

    withdraw = await client.post(
        f"{API}/tasks/T-MULTI/mentions/{multi}/withdraw",
        json={}, headers=auth_headers("pm"))
    assert withdraw.status_code == 409, withdraw.text

    entry = await _multi_timeline(client)
    assert entry["payload"]["message"] == "请会签"
    assert "withdrawn_at" not in entry["payload"]
    assert entry["payload"]["delivery_states"] == {
        "qa": "woken", "dev": "answered"}


async def test_non_author_cannot_mutate_multi_recipient_message(
        client, multi):
    edit = await client.patch(
        f"{API}/tasks/T-MULTI/mentions/{multi}",
        json={"message": "x"}, headers=auth_headers("qa"))
    assert edit.status_code == 403, edit.text

    withdraw = await client.post(
        f"{API}/tasks/T-MULTI/mentions/{multi}/withdraw",
        json={}, headers=auth_headers("qa"))
    assert withdraw.status_code == 403, withdraw.text

    entry = await _multi_timeline(client)
    assert entry["payload"]["message"] == "请会签"
    assert "withdrawn_at" not in entry["payload"]


async def test_withdrawn_multi_message_leaves_agent_inbox(
        client, app, multi):
    from anvil.services import agent_inbox

    r = await client.post(
        f"{API}/tasks/T-MULTI/mentions/{multi}/withdraw",
        json={}, headers=auth_headers("pm"))
    assert r.status_code == 200, r.text

    conn = open_conn(app.state.db_path)
    try:
        for role in ("qa", "dev"):
            assert agent_inbox.unread_count(conn, role, "T-MULTI") == 0
            assert mentions.pending(conn, role, task_id="T-MULTI") == []
    finally:
        conn.close()
