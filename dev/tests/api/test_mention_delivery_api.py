"""API write path (ticket 01): a single-target mention records a delivery."""
from __future__ import annotations

import json

import pytest

pytest.importorskip("anvil.main")

from anvil.db import open_conn  # noqa: E402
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
    for slug in ("pm", "qa"):
        await client.post(f"{API}/roles", json=role_payload(slug), headers=auth_headers())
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
