"""v1.8x #224: session-slot HTTP API (bind / decision / list / reap)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from tests.conftest import API, human_headers

BASE = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


BIND = {
    "role_slug": "developer",
    "task_id": "T1",
    "workflow_id": "W1",
    "slice_id": "S1",
    "stage": "work",
    "session_id": "sess-A",
    "runtime_id": "claude-code",
    "cwd": "/tmp/ws",
    "model_id": "model-a",
}


@pytest.mark.asyncio
async def test_slice_slot_bind_decision_and_list(client):
    r = await client.post(
        f"{API}/context-slots/bind", json=BIND, headers=human_headers())
    assert r.status_code == 200, r.text
    bound = r.json()
    assert bound["scope"] == "slice"
    assert bound["expires_at"]

    decision = await client.post(
        f"{API}/context-slots/decision", json=BIND, headers=human_headers())
    assert decision.status_code == 200, decision.text
    body = decision.json()
    assert body["actual_mode"] == "resume"
    assert body["recovery_location"] == "sess-A"

    listed = await client.get(
        f"{API}/context-slots?role_slug=developer&scope=slice",
        headers=human_headers())
    assert listed.status_code == 200, listed.text
    slots = listed.json()["slots"]
    assert [s["slot_id"] for s in slots] == [bound["slot_id"]]


@pytest.mark.asyncio
async def test_decision_forces_fresh_when_runtime_changes(client):
    await client.post(
        f"{API}/context-slots/bind", json=BIND, headers=human_headers())
    changed = dict(BIND, runtime_id="other-runtime")
    r = await client.post(
        f"{API}/context-slots/decision", json=changed,
        headers=human_headers())
    assert r.status_code == 200, r.text
    assert r.json()["actual_mode"] == "fresh"


@pytest.mark.asyncio
async def test_reap_with_explicit_now_reclaims_binding_but_keeps_audit(client):
    await client.post(
        f"{API}/context-slots/bind",
        json=dict(BIND, now=_iso(BASE)), headers=human_headers())

    later = _iso(BASE + timedelta(days=15))
    r = await client.post(
        f"{API}/context-slots/reap", json={"now": later},
        headers=human_headers())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["count"] == 1

    # The reaped slot is still readable (audit retained), now without session.
    listed = await client.get(
        f"{API}/context-slots?role_slug=developer&scope=slice",
        headers=human_headers())
    slots = listed.json()["slots"]
    assert len(slots) == 1
    assert slots[0]["status"] == "reaped"
    assert slots[0]["session_id"] == ""


@pytest.mark.asyncio
async def test_context_slot_api_is_human_only(client):
    r = await client.get(f"{API}/context-slots", headers={
        "X-Anvil-Session": "test-session", "X-Anvil-Role": "developer"})
    assert r.status_code == 403
