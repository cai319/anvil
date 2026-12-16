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
