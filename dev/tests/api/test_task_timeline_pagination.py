"""#447: cursor-paginated task timeline read model.

The HTTP timeline returns the latest page by default (``items``, ``has_more``,
``next_cursor``) and older pages on demand via the opaque cursor.  Pagination
must not change chronological ordering, thread resolution, delivery states or
ADR-0015 mention lifecycle semantics.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from anvil.db import open_conn
from anvil.services import tasks as tasks_service
from tests.conftest import API, auth_headers, human_headers, task_payload

pytestmark = [pytest.mark.usefixtures("client")]

BASE = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _ts(seconds: int) -> str:
    return (BASE + timedelta(seconds=seconds)).isoformat()


def _insert_activity(conn, tid: str, *, kind: str, payload: dict, role: str,
                     ts: str) -> int:
    cur = conn.execute(
        "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
        "created_at) VALUES (?,?,?,?,?)",
        (tid, role, kind, json.dumps(payload, ensure_ascii=False), ts))
    return int(cur.lastrowid)


def _insert_audit(conn, tid: str, *, action: str, role: str, ts: str) -> None:
    conn.execute(
        "INSERT INTO audit (role_slug, task_id, action, payload_json, "
        "created_at) VALUES (?,?,?,?,?)",
        (role, tid, action, "{}", ts))


async def _create_task(client, tid: str) -> None:
    resp = await client.post(
        f"{API}/tasks", json=task_payload(id_=tid), headers=auth_headers())
    assert resp.status_code == 201, resp.text


async def _walk_pages(client, tid: str, *, limit: int) -> list[dict]:
    pages: list[dict] = []
    cursor: str | None = None
    for _ in range(100):
        params = {"limit": limit}
        if cursor:
            params["cursor"] = cursor
        resp = await client.get(
            f"{API}/tasks/{tid}/timeline", params=params,
            headers=human_headers())
        assert resp.status_code == 200, resp.text
        page = resp.json()
        pages.append(page)
        if not page["has_more"]:
            assert page["next_cursor"] is None
            break
        assert page["next_cursor"]
        assert page["next_cursor"] != cursor
        cursor = page["next_cursor"]
    else:  # pragma: no cover - defensive
        raise AssertionError("pagination did not terminate")
    return pages


async def test_timeline_default_page_is_latest_and_cursor_walks_without_gaps(
        client, app):
    await _create_task(client, "T-PAGE")
    conn = open_conn(app.state.db_path)
    try:
        # 90 mixed rows; some share a timestamp so tie ordering uses the
        # timeline key (activity-<id> / audit-<id>) exactly.
        for i in range(90):
            ts = _ts(i if i % 7 else i - 1)
            if i % 3 == 0:
                _insert_audit(
                    conn, "T-PAGE", action="task.event", role="pm", ts=ts)
            elif i % 3 == 1:
                _insert_activity(
                    conn, "T-PAGE", kind="comment", role="pm", ts=ts,
                    payload={"body": f"comment-{i}"})
            else:
                _insert_activity(
                    conn, "T-PAGE", kind="run", role="pm", ts=ts,
                    payload={"status": "completed", "n": i})
        conn.commit()
        full = tasks_service.timeline(conn, "T-PAGE")
    finally:
        conn.close()
    assert len(full) == 90

    resp = await client.get(
        f"{API}/tasks/T-PAGE/timeline", headers=human_headers())
    assert resp.status_code == 200, resp.text
    page = resp.json()
    assert page["has_more"] is True
    assert page["next_cursor"]
    assert len(page["items"]) == 50
    assert [e["key"] for e in page["items"]] == [
        e["key"] for e in full[-50:]]
    assert [e["ts"] for e in page["items"]] == sorted(
        e["ts"] for e in page["items"])

    pages = await _walk_pages(client, "T-PAGE", limit=17)
    collected: list[dict] = []
    for older in reversed(pages):
        collected.extend(older["items"])
    assert [e["key"] for e in collected] == [e["key"] for e in full]
    assert len({e["key"] for e in collected}) == len(full)
    # Every paged row carries the same fields as the full read model.
    assert collected == full


async def test_timeline_cursor_rejects_garbage_and_missing_task_is_404(client):
    await _create_task(client, "T-BAD-CURSOR")
    bad = await client.get(
        f"{API}/tasks/T-BAD-CURSOR/timeline", params={"cursor": "not-a-cursor"},
        headers=human_headers())
    assert bad.status_code == 422, bad.text
    missing = await client.get(
        f"{API}/tasks/NOPE/timeline", params={"limit": 5},
        headers=human_headers())
    assert missing.status_code == 404


async def test_paginated_timeline_preserves_lifecycle_delivery_and_threads(
        client, app):
    await _create_task(client, "T-PAGE-META")
    conn = open_conn(app.state.db_path)
    try:
        # Deep history makes the root thread / parent mention land on a much
        # older page than its replies, forcing cross-page thread resolution.
        for i in range(60):
            _insert_activity(
                conn, "T-PAGE-META", kind="comment", role="pm", ts=_ts(i),
                payload={"body": f"history-{i}"})

        root_id = _insert_activity(
            conn, "T-PAGE-META", kind="mention", role="pm", ts=_ts(100),
            payload={"target": "qa", "message": "root-thread"})
        legacy_child_id = _insert_activity(
            conn, "T-PAGE-META", kind="mention", role="dev", ts=_ts(101),
            payload={"target": "qa", "message": "legacy-child",
                     "reply_to": str(root_id)})
        modern_child_id = _insert_activity(
            conn, "T-PAGE-META", kind="mention", role="qa", ts=_ts(102),
            payload={"target": "pm", "message": "modern-child",
                     "reply_to": str(root_id),
                     "thread_id": str(root_id)})
        decision_reply_id = _insert_activity(
            conn, "T-PAGE-META", kind="mention", role="human", ts=_ts(103),
            payload={"target": "qa", "message": "decision-answer",
                     "reply_to": "dec-xyz"})

        human_mention_id = _insert_activity(
            conn, "T-PAGE-META", kind="mention", role="pm", ts=_ts(110),
            payload={"target": "human", "message": "please confirm",
                     "reply_required": True, "park_run": True})
        conn.execute(
            "INSERT INTO mention_deliveries (id, activity_id, task_id, "
            "role_slug, state, created_at, updated_at, reply_required) "
            "VALUES (?,?,?,?,?,?,?,?)",
            ("D-HUMAN", human_mention_id, "T-PAGE-META", "human", "pending",
             _ts(110), _ts(110), 1))
        # Human comment after the request settles it via the real lifecycle.
        _insert_activity(
            conn, "T-PAGE-META", kind="comment", role="human", ts=_ts(120),
            payload={"body": "confirmed"})

        multi_id = _insert_activity(
            conn, "T-PAGE-META", kind="mention", role="pm", ts=_ts(130),
            payload={"target": "qa", "recipients": ["qa", "dev"],
                     "message": "multi"})
        conn.execute(
            "INSERT INTO mention_deliveries (id, activity_id, task_id, "
            "role_slug, state, created_at, updated_at, reply_required) "
            "VALUES (?,?,?,?,?,?,?,?)",
            ("D-QA", multi_id, "T-PAGE-META", "qa", "pending",
             _ts(130), _ts(130), 0))
        conn.execute(
            "INSERT INTO mention_deliveries (id, activity_id, task_id, "
            "role_slug, state, created_at, updated_at, reply_required) "
            "VALUES (?,?,?,?,?,?,?,?)",
            ("D-DEV", multi_id, "T-PAGE-META", "dev", "undeliverable",
             _ts(130), _ts(130), 0))

        live_id = _insert_activity(
            conn, "T-PAGE-META", kind="mention", role="pm", ts=_ts(140),
            payload={"target": "human", "message": "still live",
                     "reply_required": True, "park_run": True})
        conn.commit()
        full = tasks_service.timeline(conn, "T-PAGE-META")
    finally:
        conn.close()

    pages = await _walk_pages(client, "T-PAGE-META", limit=7)
    collected: list[dict] = []
    for page in reversed(pages):
        collected.extend(page["items"])
    assert collected == full

    by_key = {e["key"]: e for e in collected}
    root = by_key[f"activity-{root_id}"]
    legacy = by_key[f"activity-{legacy_child_id}"]
    modern = by_key[f"activity-{modern_child_id}"]
    decision = by_key[f"activity-{decision_reply_id}"]
    assert root["thread_id"] is None and root["reply_to"] is None
    assert legacy["reply_to"] == str(root_id)
    assert legacy["thread_id"] == str(root_id)
    assert modern["reply_to"] == str(root_id)
    assert modern["thread_id"] == str(root_id)
    assert decision["thread_id"] is None and decision["reply_to"] is None

    human_mention = by_key[f"activity-{human_mention_id}"]
    assert human_mention["payload"]["mention_state"] == "answered"
    assert human_mention["payload"]["mention_reason"] == "human_comment"
    assert human_mention["payload"]["request_id"] == "D-HUMAN"
    assert human_mention["payload"]["delivery_states"] == {"human": "pending"}

    multi = by_key[f"activity-{multi_id}"]
    assert multi["payload"]["delivery_states"] == {
        "qa": "pending", "dev": "undeliverable"}
    live = by_key[f"activity-{live_id}"]
    assert live["payload"]["mention_state"] == "live"
    assert live["payload"]["mention_reason"] is None
