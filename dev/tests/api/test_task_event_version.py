"""#450: task SSE events carry canonical task_id and task version.

The frontend refresh coordinator matches task events by exact task id and
version so stale/duplicate events from another task or an older task revision
cannot trigger a refresh.
"""
from __future__ import annotations

import pytest

from anvil.api import events
from tests.conftest import API, auth_headers, human_headers, task_payload

pytestmark = [pytest.mark.usefixtures("client")]


def _published(monkeypatch) -> list[tuple[str, dict]]:
    rows: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        events, "publish",
        lambda topic, payload=None: rows.append((topic, payload or {})))
    return rows


async def test_task_mutations_publish_task_id_and_version(
        client, monkeypatch):
    r = await client.post(
        f"{API}/tasks", json=task_payload(id_="T-VER"), headers=auth_headers())
    assert r.status_code == 201, r.text

    published = _published(monkeypatch)
    comment = await client.post(
        f"{API}/tasks/T-VER/comment", headers=human_headers(),
        json={"body": "versioned event"})
    assert comment.status_code == 200, comment.text
    comment_task = comment.json()
    task_event = next(
        payload for topic, payload in published
        if topic == "task" and payload.get("kind") == "comment")
    assert task_event["id"] == "T-VER"
    assert task_event["task_id"] == "T-VER"
    assert isinstance(task_event["version"], str) and task_event["version"]
    # Event revision is at least as new as the task row it describes, so a
    # client that loaded the pre-mutation task accepts it as newer.
    assert task_event["version"] >= comment_task["updated_at"]

    published.clear()
    cancel = await client.post(
        f"{API}/tasks/T-VER/cancel", headers=human_headers(), json={})
    assert cancel.status_code == 200, cancel.text
    cancel_task = cancel.json()
    status_event = next(
        payload for topic, payload in published
        if topic == "task" and payload.get("status") == cancel_task["status"])
    assert status_event["task_id"] == "T-VER"
    assert status_event["version"] >= cancel_task["updated_at"]


async def test_task_event_version_is_strictly_newer_on_coarse_clock(
        client, monkeypatch):
    """Windows' ~15.6 ms clock can return the same stamp for the task row and
    the event publish; the event revision must still be strictly newer so the
    frontend's strict ``>`` gate accepts it instead of waiting for the next tick.
    """
    r = await client.post(
        f"{API}/tasks", json=task_payload(id_="T-COARSE"), headers=auth_headers())
    assert r.status_code == 201, r.text
    created = r.json()
    fixed = created["updated_at"]

    monkeypatch.setattr(events, "now_iso", lambda: fixed)
    monkeypatch.setattr(events, "_task_version_base", "")
    monkeypatch.setattr(events, "_task_version_seq", 0)
    published = _published(monkeypatch)
    comment = await client.post(
        f"{API}/tasks/T-COARSE/comment", headers=human_headers(),
        json={"body": "same coarse clock tick"})
    assert comment.status_code == 200, comment.text
    task_event = next(
        payload for topic, payload in published
        if topic == "task" and payload.get("kind") == "comment")
    assert task_event["version"] == f"{fixed}#000000000001"
    assert task_event["version"] > created["updated_at"]


async def test_mention_publishes_canonical_task_event(client, monkeypatch):
    r = await client.post(
        f"{API}/tasks", json=task_payload(id_="T-MENTION"), headers=auth_headers())
    assert r.status_code == 201, r.text
    published = _published(monkeypatch)
    mention = await client.post(
        f"{API}/tasks/T-MENTION/mention", headers=human_headers(),
        json={"target": "human", "message": "please check"})
    assert mention.status_code == 200, mention.text
    task_event = next(
        payload for topic, payload in published
        if topic == "task" and payload.get("kind") == "mention")
    assert task_event["id"] == "T-MENTION"
    assert task_event["task_id"] == "T-MENTION"
    assert task_event["version"] >= mention.json()["updated_at"]
