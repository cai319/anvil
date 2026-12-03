"""v1.8x #216: Split Plan API."""
from __future__ import annotations

import pytest

from tests.conftest import (
    auth_headers,
    role_payload,
    runtime_payload,
    task_payload,
)
from tests.api.conftest import create_workflow

API = "/api/v1"
PLAN = {
    "cycles": [
        {"cycle_key": "C1", "title": "C1",
         "materials": [{"kind": "note", "ref": "note-1"}],
         "slice_order": ["impl", "verify"]},
    ]
}


async def _seed(client, app):
    await client.post(f"{API}/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    for slug in ("developer", "tester"):
        await client.post(f"{API}/roles", json=role_payload(slug),
                          headers=auth_headers())
    await client.post(
        f"{API}/tasks",
        json=task_payload(id="T-PLAN", assignees=["developer", "tester"]),
        headers=auth_headers())
    return create_workflow(app, "T-PLAN", {
        "steps": [{"id": "P1", "title": "split", "role": "developer",
                   "kind": "plan_slices"}],
    })


@pytest.mark.asyncio
async def test_cycle_slices_read_model(client, app):
    wf = await _seed(client, app)
    plan = {
        "cycles": [{
            "cycle_key": "C1", "title": "C1",
            "materials": [{"kind": "note", "ref": "n1"}],
            "slice_order": ["impl", "verify"],
            "logical_steps": [
                {"logical_step_id": "impl", "title": "实现"},
                {"logical_step_id": "verify", "title": "验证",
                 "depends_on": ["impl"]},
            ],
        }],
    }
    submitted = await client.post(
        f"{API}/workflows/{wf['id']}/cycle-split-plans",
        json={"loop_item_id": "L1", "producer_slice_id": "P1", "plan": plan},
        headers=auth_headers("developer"))
    plan_id = submitted.json()["plan_id"]
    published = await client.post(
        f"{API}/cycle-split-plans/{plan_id}/publish", headers=auth_headers())
    cycle_id = published.json()["cycles"][0]["cycle_id"]
    r = await client.get(
        f"{API}/workflows/{wf['id']}/cycles/{cycle_id}/slices",
        headers=auth_headers())
    assert r.status_code == 200, r.text
    slices = r.json()["slices"]
    assert len(slices) == 2
    assert slices[0]["logical_step_id"] == "impl"


@pytest.mark.asyncio
async def test_submit_publish_and_read_plan(client, app):
    wf = await _seed(client, app)
    submitted = await client.post(
        f"{API}/workflows/{wf['id']}/cycle-split-plans",
        json={"loop_item_id": "L1", "producer_slice_id": "P1", "plan": PLAN},
        headers=auth_headers("developer"))
    assert submitted.status_code == 201, submitted.text
    plan_id = submitted.json()["plan_id"]
    published = await client.post(
        f"{API}/cycle-split-plans/{plan_id}/publish", headers=auth_headers())
    assert published.status_code == 200, published.text
    assert published.json()["state"] == "published"
    assert published.json()["cycles"][0]["cycle_key"] == "C1"
    got = await client.get(
        f"{API}/cycle-split-plans/{plan_id}", headers=auth_headers())
    assert got.status_code == 200
    assert got.json()["cycles"][0]["entry_logical_step_id"] == "impl"
