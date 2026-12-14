"""Acceptance baseline (#411): DecisionPacket TTL at the HTTP seam.

Service-level coverage lives in ``tests/test_decision_packet.py`` and
``tests/test_review_packets.py``. These tests pin the two API surfaces that
moved behind the DecisionPacket owner without changing shape:

* ``GET .../packet`` exposes ``can_decide.stale_evidence`` computed with the
  upstream-exempt TTL rule;
* ``POST .../escalate`` forwards fresh evidence through to the packet refresh
  end to end (not only as a mocked service call).
"""
from __future__ import annotations

import json

import pytest

pytest.importorskip("anvil.main")

from anvil.db import open_conn  # noqa: E402
from anvil.services import decision_packet as dp  # noqa: E402
from anvil.services import reviews  # noqa: E402
from anvil.services import workflow as wf_service  # noqa: E402
from tests.api.conftest import create_workflow  # noqa: E402
from tests.conftest import (  # noqa: E402
    API,
    auth_headers,
    role_payload,
    runtime_payload,
    task_payload,
)

# Fixed stale timestamp: far older than the 24h TTL regardless of run time.
STALE_CAPTURED_AT = "2000-01-01T00:00:00+00:00"

DECISION_DEFINITION = {
    "steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {
            "id": "D1",
            "title": "验收",
            "role": "lead",
            "kind": "decision",
            "decision_authority": "human",
            "depends_on": ["S1"],
            "on_reject": ["S1"],
        },
    ],
}


@pytest.fixture
async def seeded(client):
    await client.post(
        f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    for slug in ("dev", "lead"):
        await client.post(
            f"{API}/roles", json=role_payload(slug), headers=auth_headers())


async def _seed_decision_workflow(client, app, task_id: str) -> str:
    created = await client.post(
        f"{API}/tasks",
        json=task_payload(id=task_id, assignees=["dev", "lead"]),
        headers=auth_headers(),
    )
    assert created.status_code in (200, 201), created.text
    wf = create_workflow(app, task_id, DECISION_DEFINITION)
    return wf["id"]


def _set_step(conn, wid: str, sid: str, *,
              status: str, evidence: list | None = None) -> None:
    if evidence is None:
        conn.execute(
            "UPDATE workflow_steps SET status=? "
            "WHERE workflow_id=? AND step_id=?", (status, wid, sid))
    else:
        conn.execute(
            "UPDATE workflow_steps SET status=?, evidence_json=? "
            "WHERE workflow_id=? AND step_id=?",
            (status, json.dumps(evidence), wid, sid))
    conn.commit()


def _ensure_packet(app, wid: str, sid: str) -> dict:
    conn = open_conn(app.state.db_path)
    try:
        wf = wf_service.get_workflow(conn, wid)
        step = next(s for s in wf["steps"] if s["step_id"] == sid)
        packet = reviews.ensure_packet(
            conn, wf, step, created_by="test", force=True)
        conn.commit()
        return packet
    finally:
        conn.close()


async def test_packet_api_stale_evidence_current_step_true_upstream_false(
        client, app, seeded):
    # Current-step stale evidence must flag stale_evidence=true.
    current_wid = await _seed_decision_workflow(client, app, "T-ACC-CUR")
    conn = open_conn(app.state.db_path)
    try:
        _set_step(conn, current_wid, "S1", status="approved")
        _set_step(conn, current_wid, "D1", status="submitted", evidence=[{
            "kind": "test", "ref": "pytest",
            "captured_at": STALE_CAPTURED_AT,
        }])
    finally:
        conn.close()
    current_packet = _ensure_packet(app, current_wid, "D1")
    assert dp.packet_has_stale_evidence(current_packet) is True

    response = await client.get(
        f"{API}/workflows/{current_wid}/steps/D1/packet",
        headers=auth_headers("lead"))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["packet"]["id"] == current_packet["id"]
    assert body["can_decide"]["stale_evidence"] is True

    # Upstream stale evidence alone must remain exempt from the TTL.
    upstream_wid = await _seed_decision_workflow(client, app, "T-ACC-UP")
    conn = open_conn(app.state.db_path)
    try:
        _set_step(conn, upstream_wid, "S1", status="approved", evidence=[{
            "kind": "test", "ref": "pytest",
            "captured_at": STALE_CAPTURED_AT,
        }])
        _set_step(conn, upstream_wid, "D1", status="submitted")
    finally:
        conn.close()
    upstream_packet = _ensure_packet(app, upstream_wid, "D1")
    assert dp.packet_has_stale_evidence(upstream_packet) is False
    assert any(entry.get("origin") == "upstream" and
               entry.get("source_step_id") == "S1"
               for entry in upstream_packet["evidence"])

    response = await client.get(
        f"{API}/workflows/{upstream_wid}/steps/D1/packet",
        headers=auth_headers("lead"))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["packet"]["id"] == upstream_packet["id"]
    assert body["can_decide"]["stale_evidence"] is False


async def test_escalate_api_with_evidence_refreshes_packet_end_to_end(
        client, app, seeded):
    wid = await _seed_decision_workflow(client, app, "T-ACC-ESC")
    conn = open_conn(app.state.db_path)
    try:
        _set_step(conn, wid, "S1", status="approved")
        _set_step(conn, wid, "D1", status="submitted", evidence=[{
            "kind": "test", "ref": "pytest",
            "captured_at": STALE_CAPTURED_AT,
        }])
    finally:
        conn.close()
    stale_packet = _ensure_packet(app, wid, "D1")
    assert dp.packet_has_stale_evidence(stale_packet) is True

    response = await client.post(
        f"{API}/workflows/{wid}/steps/D1/escalate",
        headers=auth_headers("lead"),
        json={
            "reason": "附本步骤新鲜证据后升级",
            "proposed_decision": "approve",
            "evidence": [{"kind": "test", "ref": "pytest"}],
        })
    assert response.status_code == 200, response.text
    step = next(s for s in response.json()["steps"]
                if s["step_id"] == "D1")
    assert step["status"] == "submitted"

    conn = open_conn(app.state.db_path)
    try:
        packet = reviews.latest_packet(conn, wid, "D1")
        assert packet is not None
        assert packet["status"] == "pending_human"
        assert packet["recommendation"]["escalated"] is True
        assert "evidence_stale" not in packet["recommendation"]["triggers"]
        assert dp.packet_has_stale_evidence(packet) is False
        pytest_entries = [
            entry for entry in packet["evidence"]
            if entry.get("ref") == "pytest"]
        assert len(pytest_entries) == 1
        assert pytest_entries[0]["origin"] == "step"
        assert pytest_entries[0]["fresh"] is True
        assert pytest_entries[0]["captured_at"] not in (None, STALE_CAPTURED_AT)
    finally:
        conn.close()

    after = await client.get(
        f"{API}/workflows/{wid}/steps/D1/packet",
        headers=auth_headers("lead"))
    assert after.status_code == 200, after.text
    assert after.json()["can_decide"]["stale_evidence"] is False
