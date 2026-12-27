"""#450: incremental task timeline read model (``after_id``).

Polling a task chat must only transfer rows appended since the last seen row
instead of re-fetching the full latest page.  ``after_id`` accepts either the
timeline row key (``activity-<id>`` / ``audit-<id>``) or the opaque continuation
cursor returned by a previous incremental response; the result keeps the same
chronological ordering and read-model enrichment as pagination/full timeline.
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


def _insert_audit(conn, tid: str, *, action: str, role: str, ts: str) -> int:
    cur = conn.execute(
        "INSERT INTO audit (role_slug, task_id, action, payload_json, "
        "created_at) VALUES (?,?,?,?,?)",
        (role, tid, action, "{}", ts))
    return int(cur.lastrowid)


async def _create_task(client, tid: str) -> None:
    resp = await client.post(
        f"{API}/tasks", json=task_payload(id_=tid), headers=auth_headers())
    assert resp.status_code == 201, resp.text


async def _get_incremental(client, tid: str, after_id: str, limit: int = 50):
    return await client.get(
        f"{API}/tasks/{tid}/timeline",
        params={"after_id": after_id, "limit": limit},
        headers=human_headers())


async def test_timeline_after_id_returns_only_rows_newer_than_key(client, app):
    await _create_task(client, "T-INC")
    conn = open_conn(app.state.db_path)
    try:
        for i in range(6):
            _insert_activity(
                conn, "T-INC", kind="comment", role="pm", ts=_ts(i),
                payload={"body": f"old-{i}"})
        conn.commit()
    finally:
        conn.close()

    latest = await client.get(
        f"{API}/tasks/T-INC/timeline", params={"limit": 3},
        headers=human_headers())
    assert latest.status_code == 200, latest.text
    page = latest.json()
    assert [e["payload"]["body"] for e in page["items"]] == [
        "old-3", "old-4", "old-5"]
    anchor = page["items"][-1]["key"]

    conn = open_conn(app.state.db_path)
    try:
        _insert_activity(
            conn, "T-INC", kind="comment", role="dev", ts=_ts(6),
            payload={"body": "new-6"})
        _insert_audit(conn, "T-INC", action="task.event", role="pm", ts=_ts(7))
        _insert_activity(
            conn, "T-INC", kind="comment", role="dev", ts=_ts(8),
            payload={"body": "new-8"})
        conn.commit()
        full = tasks_service.timeline(conn, "T-INC")
    finally:
        conn.close()

    resp = await _get_incremental(client, "T-INC", anchor)
    assert resp.status_code == 200, resp.text
    delta = resp.json()
    assert delta["has_more"] is False
    assert delta["next_cursor"] is None
    # The incremental rows are exactly the full-history suffix after the anchor.
    anchor_index = next(i for i, e in enumerate(full) if e["key"] == anchor)
    assert delta["items"] == full[anchor_index + 1:]
    assert [e["key"] for e in delta["items"]] == [
        e["key"] for e in full[anchor_index + 1:]]


async def test_timeline_after_id_walks_continuation_cursor_on_overflow(client, app):
    await _create_task(client, "T-INC-OVERFLOW")
    conn = open_conn(app.state.db_path)
    try:
        _insert_activity(
            conn, "T-INC-OVERFLOW", kind="comment", role="pm", ts=_ts(0),
            payload={"body": "anchor"})
        conn.commit()
    finally:
        conn.close()
    first = await client.get(
        f"{API}/tasks/T-INC-OVERFLOW/timeline", params={"limit": 1},
        headers=human_headers())
    anchor = first.json()["items"][-1]["key"]

    conn = open_conn(app.state.db_path)
    try:
        for i in range(1, 6):
            _insert_activity(
                conn, "T-INC-OVERFLOW", kind="comment", role="dev",
                ts=_ts(i), payload={"body": f"new-{i}"})
        conn.commit()
    finally:
        conn.close()

    collected: list[dict] = []
    cursor = anchor
    calls = 0
    while True:
        calls += 1
        resp = await _get_incremental(client, "T-INC-OVERFLOW", cursor, limit=2)
        assert resp.status_code == 200, resp.text
        page = resp.json()
        collected.extend(page["items"])
        if not page["has_more"]:
            assert page["next_cursor"] is None
            break
        assert page["next_cursor"]
        assert page["next_cursor"] != cursor
        cursor = page["next_cursor"]
    assert calls == 3
    assert [e["payload"]["body"] for e in collected] == [
        "new-1", "new-2", "new-3", "new-4", "new-5"]
    assert len({e["key"] for e in collected}) == 5


async def test_timeline_after_id_at_newest_key_returns_empty_page(client, app):
    await _create_task(client, "T-INC-EMPTY")
    conn = open_conn(app.state.db_path)
    try:
        _insert_activity(
            conn, "T-INC-EMPTY", kind="comment", role="pm", ts=_ts(1),
            payload={"body": "only"})
        conn.commit()
    finally:
        conn.close()
    latest = await client.get(
        f"{API}/tasks/T-INC-EMPTY/timeline", headers=human_headers())
    newest = latest.json()["items"][-1]["key"]

    resp = await _get_incremental(client, "T-INC-EMPTY", newest)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"items": [], "next_cursor": None, "has_more": False}


async def test_timeline_after_id_orders_same_timestamp_ties_by_key(client, app):
    await _create_task(client, "T-INC-TIE")
    conn = open_conn(app.state.db_path)
    try:
        act_id = _insert_activity(
            conn, "T-INC-TIE", kind="comment", role="pm", ts=_ts(5),
            payload={"body": "activity"})
        audit_id = _insert_audit(
            conn, "T-INC-TIE", action="task.event", role="pm", ts=_ts(5))
        conn.commit()
    finally:
        conn.close()
    full = {"activity": f"activity-{act_id}", "audit": f"audit-{audit_id}"}
    # Lexicographic order: activity-* < audit-*.  Asking after the activity
    # row must return the audit row even though both share a timestamp.
    resp = await _get_incremental(client, "T-INC-TIE", full["activity"])
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert [e["key"] for e in items] == [full["audit"]]


async def test_timeline_after_id_preserves_mention_lifecycle_and_threads(
        client, app):
    await _create_task(client, "T-INC-LIFE")
    conn = open_conn(app.state.db_path)
    try:
        _insert_activity(
            conn, "T-INC-LIFE", kind="comment", role="pm", ts=_ts(0),
            payload={"body": "anchor"})
        conn.commit()
    finally:
        conn.close()
    anchor = (await client.get(
        f"{API}/tasks/T-INC-LIFE/timeline", headers=human_headers())).json()[
            "items"][-1]["key"]

    conn = open_conn(app.state.db_path)
    try:
        first_id = _insert_activity(
            conn, "T-INC-LIFE", kind="mention", role="pm", ts=_ts(1),
            payload={"target": "human", "message": "please reply",
                     "reply_required": True, "park_run": True})
        conn.execute(
            "INSERT INTO mention_deliveries (id, activity_id, task_id, "
            "role_slug, state, created_at, updated_at, reply_required) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (f"D-{first_id}", first_id, "T-INC-LIFE", "human", "delivered",
             _ts(1), _ts(1), 1))
        _insert_activity(
            conn, "T-INC-LIFE", kind="comment", role="human", ts=_ts(2),
            payload={"body": "confirmed"})
        conn.commit()
        full = tasks_service.timeline(conn, "T-INC-LIFE")
    finally:
        conn.close()

    resp = await _get_incremental(client, "T-INC-LIFE", anchor)
    assert resp.status_code == 200, resp.text
    delta = resp.json()["items"]
    anchor_index = next(i for i, e in enumerate(full) if e["key"] == anchor)
    assert delta == full[anchor_index + 1:]
    mention = next(e for e in delta if e["kind"] == "mention" and e["role"] == "pm")
    assert mention["payload"]["mention_state"] == "answered"
    assert mention["payload"]["mention_reason"] == "human_comment"
    assert mention["payload"]["request_id"] == f"D-{first_id}"
    assert mention["payload"]["delivery_states"] == {"human": "delivered"}


async def test_timeline_after_id_rejects_garbage_and_missing_task(client):
    await _create_task(client, "T-INC-BAD")
    bad = await _get_incremental(client, "T-INC-BAD", "not-a-timeline-key")
    assert bad.status_code == 422, bad.text
    missing = await _get_incremental(client, "T-INC-MISSING", "activity-1")
    assert missing.status_code == 404, missing.text

async def test_timeline_after_id_handles_coarse_clock_digit_boundary_and_source_tie(
        client, app):
    """Windows' 15.6ms clock produces many equal-timestamp rows.

    Internal sort keys must order numeric ids (not ``activity-1000000`` before
    ``activity-999999``), and a raw UI anchor must still see a newly appended
    sibling of the other source type that sorts before the old anchor.
    """
    await _create_task(client, "T-INC-WIN")
    same_ts = _ts(5)
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO activities (id, task_id, role_slug, kind, "
            "payload_json, created_at) VALUES "
            "(999999, 'T-INC-WIN', 'pm', 'comment', ?, ?)",
            (json.dumps({"body": "before-digit"}), same_ts))
        conn.execute(
            "INSERT INTO activities (id, task_id, role_slug, kind, "
            "payload_json, created_at) VALUES "
            "(1000000, 'T-INC-WIN', 'pm', 'comment', ?, ?)",
            (json.dumps({"body": "after-digit"}), same_ts))
        cur = conn.execute(
            "INSERT INTO audit (role_slug, task_id, action, payload_json, "
            "created_at) VALUES ('pm', 'T-INC-WIN', 'task.event', '{}', ?)",
            (same_ts,))
        audit_id = int(cur.lastrowid)
        conn.commit()
        full = tasks_service.timeline(conn, "T-INC-WIN")
    finally:
        conn.close()
    same_rows = [e for e in full if e["ts"] == same_ts]
    assert [e["key"] for e in same_rows] == [
        "activity-999999", "activity-1000000", f"audit-{audit_id}"]
    # Raw anchor at the numeric boundary sees the larger id, not only the
    # lexicographically greater audit row.
    resp = await _get_incremental(client, "T-INC-WIN", "activity-999999")
    assert resp.status_code == 200, resp.text
    keys = {e["key"] for e in resp.json()["items"]}
    assert "activity-1000000" in keys
    assert f"audit-{audit_id}" in keys

    # Now append a new activity after an audit anchor within the same stale
    # coarse-clock timestamp: it sorts before the anchor but must be returned.
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO activities (id, task_id, role_slug, kind, "
            "payload_json, created_at) VALUES "
            "(1000001, 'T-INC-WIN', 'dev', 'comment', ?, ?)",
            (json.dumps({"body": "same-tick-after-audit"}), same_ts))
        conn.commit()
    finally:
        conn.close()
    resp = await _get_incremental(client, "T-INC-WIN", f"audit-{audit_id}")
    assert resp.status_code == 200, resp.text
    assert "activity-1000001" in {
        e["key"] for e in resp.json()["items"]}


async def test_delta_reprojects_edit_and_withdraw_from_oldest_loaded_page(client, app):
    """A read after a mutation must agree with a fresh read of the original."""
    from contextlib import closing
    from anvil.services import mentions

    tid = "T-INC-MUTATION"
    await _create_task(client, tid)
    with closing(open_conn(app.state.db_path)) as conn:
        parent = _insert_activity(conn, tid, kind="mention", role="qa", ts=_ts(0),
                                  payload={"target": "pm", "message": "thread"})
        sent = mentions.send(
            conn, task_id=tid, sender="pm", body="original",
            mentions=["human", "qa"], reply_to=parent, thread_id=str(parent),
            intent_flags={"need_reply": True})
        mid = sent["activity_id"]
        conn.execute("UPDATE activities SET created_at=? WHERE id=?", (_ts(1), mid))
        for i in range(2, 203):
            anchor = _insert_activity(conn, tid, kind="comment", role="qa",
                                      ts=_ts(i), payload={"body": "noise"})
        conn.commit()
        url = f"{API}/tasks/{tid}/timeline"
        latest = (await client.get(url, params={"limit": 200},
                                   headers=human_headers())).json()
        older = (await client.get(url, params={"cursor": latest["next_cursor"]},
                                  headers=human_headers())).json()
        original = next(x for x in older["items"] if x["key"] == f"activity-{mid}")
        assert original["payload"]["mention_state"] == "live"
        assert "replacements" not in older
        question = ('Please decide\n\n```anvil-questions\n'
                    '{"questions":[{"text":"Pick","options":[{"key":"A","text":"A"},'
                    '{"key":"B","text":"B"}],"recommend":"A"}]}\n```')
        for message in (question, "second edit", None):
            if message is not None:
                tasks_service.edit_mention(conn, mid, actor="pm", message=message)
            else:
                tasks_service.withdraw_mention(conn, mid, actor="pm")
            delta = (await _get_incremental(client, tid, f"activity-{anchor}")).json()
            fresh = next(x for x in tasks_service.timeline(conn, tid)
                         if x["key"] == original["key"])
            assert delta["replacements"] == [fresh]
            assert all(x["key"] != fresh["key"] for x in delta["items"])
            assert fresh["thread_id"] == fresh["reply_to"] == str(parent)
            payload = fresh["payload"]
            assert payload["request_id"] == original["payload"]["request_id"]
            assert payload["message"] == (message or "second edit")
            if message == question:
                assert payload["question_block"] == "renderable"
        assert payload["mention_state"] == "suppressed"
        assert payload["mention_reason"] == "withdrawn"
        assert payload["delivery_states"] == {"human": "suppressed", "qa": "suppressed"}
        again = (await _get_incremental(client, tid, f"activity-{anchor}")).json()
        assert again == delta


async def test_delta_never_projects_foreign_or_malformed_refs_and_keeps_cursor(client, app):
    from contextlib import closing

    tid, other = "T-INC-SCOPE", "T-INC-OTHER"
    await _create_task(client, tid)
    await _create_task(client, other)
    with closing(open_conn(app.state.db_path)) as conn:
        def mention(task, ts, **extras):
            return _insert_activity(conn, task, kind="mention", role="pm", ts=_ts(ts),
                                    payload={"target": "human", **extras})

        def audit(ref):
            conn.execute("INSERT INTO audit (task_id, role_slug, action, payload_json, "
                         "created_at) VALUES (?,?, 'mention.edit', ?, ?)",
                         (tid, "pm", json.dumps({"mention_id": ref}), _ts(4)))

        foreign = mention(other, 0, message="private")
        decision = mention(tid, 1, decision_id="D-1")
        anchor = _insert_activity(conn, tid, kind="comment", role="qa", ts=_ts(2),
                                  payload={"body": "anchor"})
        in_page = mention(tid, 3)
        _insert_activity(conn, tid, kind="mention.edit", role="pm", ts=_ts(4),
                         payload={"mention_id": decision})
        for bad in (foreign, anchor, in_page, True, None, -1, 0, "bad", "9" * 40,
                    "+%s" % decision, float(decision), 2**63):
            audit(bad)
        audit(str(decision))  # Lookahead of page 1 must not be projected early.
        audit(decision)
        conn.execute("INSERT INTO sessions (token, role_slug, task_id, created_at) "
                     "VALUES ('other-token', 'pm', ?, ?)", (other, _ts(0)))
        conn.commit()
        full = tasks_service.timeline(conn, tid)
    first = (await _get_incremental(client, tid, f"activity-{anchor}", 14)).json()
    assert not first.get("replacements")
    assert first["has_more"]
    second = (await _get_incremental(client, tid, first["next_cursor"], 14)).json()
    assert second["next_cursor"] is None and not second["has_more"]
    assert first["items"] + second["items"] == full[2:]
    assert second["replacements"] == [full[0]]
    assert "mention_state" not in second["replacements"][0]["payload"]
    denied = await client.get(f"{API}/tasks/{tid}/timeline",
                              params={"after_id": first["next_cursor"]},
                              headers={"X-Anvil-Session": "other-token"})
    assert denied.status_code == 403
