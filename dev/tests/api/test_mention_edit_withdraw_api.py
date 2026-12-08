"""H8 HTTP surface: task-scoped mention edit/withdraw.

Asserts only HTTP-visible behavior: status codes, authorization boundaries and
the timeline payload after the mutation. The service state machine is covered by
``tests/test_mention_edit_withdraw.py``.
"""
from __future__ import annotations

import pytest

pytest.importorskip("anvil.main")

from tests.conftest import (  # noqa: E402
    auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)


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
        json={"target": "human", "message": "请确认规则", "need_reply": True},
        headers=auth_headers("pm"))
    assert r.status_code == 200, r.text
    timeline = await client.get(
        "/api/v1/tasks/T-H8/timeline", headers=human_headers())
    mention = next(e for e in timeline.json()
                   if e["kind"] == "mention"
                   and (e["payload"] or {}).get("target") == "human")
    return int(mention["key"].split("-", 1)[1])


async def _timeline_mention(client):
    timeline = await client.get(
        "/api/v1/tasks/T-H8/timeline", headers=human_headers())
    assert timeline.status_code == 200, timeline.text
    return next(e for e in timeline.json() if e["kind"] == "mention")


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
