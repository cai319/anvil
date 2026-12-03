"""v1.8x #220: canonical execution read model API / contract tests."""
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

REQUIRED_SLICE_KEYS = {
    "slice_id", "cycle_id", "cycle_key", "loop_item_id", "logical_step_id",
    "step_id", "is_entry_slice", "status", "role_slug",
}
LEGACY_KEYS = {"slice_key", "body_step_id", "loop_id", "loop_header_id"}


def _assert_no_legacy_keys(value):
    if isinstance(value, dict):
        leaked = LEGACY_KEYS & set(value)
        assert not leaked, f"legacy execution keys leaked: {leaked}"
        for item in value.values():
            _assert_no_legacy_keys(item)
    elif isinstance(value, list):
        for item in value:
            _assert_no_legacy_keys(item)


async def _seed(client, app):
    await client.post(f"{API}/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    for slug in ("developer", "tester"):
        await client.post(f"{API}/roles", json=role_payload(slug),
                          headers=auth_headers())
    await client.post(
        f"{API}/tasks",
        json=task_payload(id="T-EXEC", assignees=["developer", "tester"]),
        headers=auth_headers())
    return create_workflow(app, "T-EXEC", {
        "steps": [{"id": "P1", "title": "split", "role": "developer",
                   "kind": "plan_slices"}],
    })


PLAN = {
    "cycles": [
        {
            "cycle_key": "C1", "title": "C1",
            "delivers": ["登录接口"],
            "acceptance": ["登录成功"],
            "entry": ["brief.md"],
            "materials": [{"kind": "note", "ref": "n1"}],
            "slice_order": ["impl", "verify"],
            "entry_logical_step_id": "impl",
            "role_overrides": {"impl": "developer", "verify": "tester"},
            "logical_steps": [
                {"logical_step_id": "impl", "title": "实现"},
                {"logical_step_id": "verify", "title": "验证",
                 "depends_on": ["impl"]},
            ],
        },
        {
            "cycle_key": "C2", "title": "C2",
            "materials": [{"kind": "note", "ref": "n2"}],
            "slice_order": ["impl", "verify"],
            "role_overrides": {"impl": "developer", "verify": "tester"},
            "blocked_by": ["C1"],
            "logical_steps": [
                {"logical_step_id": "impl", "title": "实现"},
                {"logical_step_id": "verify", "title": "验证",
                 "depends_on": ["impl"]},
            ],
        },
    ]
}


async def _publish(client, wf):
    submitted = await client.post(
        f"{API}/workflows/{wf['id']}/cycle-split-plans",
        json={"loop_item_id": "L1", "producer_slice_id": "P1", "plan": PLAN},
        headers=auth_headers("developer"))
    assert submitted.status_code == 201, submitted.text
    plan_id = submitted.json()["plan_id"]
    published = await client.post(
        f"{API}/cycle-split-plans/{plan_id}/publish", headers=auth_headers())
    assert published.status_code == 200, published.text
    return published.json()


@pytest.mark.asyncio
async def test_cycles_endpoint_lists_canonical_cycles(client, app):
    wf = await _seed(client, app)
    await _publish(client, wf)
    r = await client.get(
        f"{API}/workflows/{wf['id']}/cycles", headers=auth_headers())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 2
    assert len(body["cycles"]) == 2
    keys = {c["cycle_key"] for c in body["cycles"]}
    assert keys == {"C1", "C2"}
    for cycle in body["cycles"]:
        assert {"cycle_id", "cycle_key", "loop_item_id", "status",
                "slice_count", "done_count", "entry_slice_id"} <= set(cycle)
        assert cycle["loop_item_id"] == "L1"
        assert cycle["entry_slice_id"]
    c1 = next(c for c in body["cycles"] if c["cycle_key"] == "C1")
    assert c1["delivers"] == ["登录接口"]
    assert c1["acceptance"] == ["登录成功"]
    assert c1["entry"] == ["brief.md"]
    c2 = next(c for c in body["cycles"] if c["cycle_key"] == "C2")
    assert c2["blocked_by"] == ["C1"]
    _assert_no_legacy_keys(body)


@pytest.mark.asyncio
async def test_execution_slices_endpoint_has_canonical_fields(client, app):
    wf = await _seed(client, app)
    await _publish(client, wf)
    r = await client.get(
        f"{API}/workflows/{wf['id']}/execution-slices", headers=auth_headers())
    assert r.status_code == 200, r.text
    body = r.json()
    # Four loop Slices plus the flat split-plan producer Slice.
    assert body["total"] == 5
    for row in body["slices"]:
        assert REQUIRED_SLICE_KEYS <= set(row)
    flat = [row for row in body["slices"] if row["cycle_id"] is None]
    assert len(flat) == 1
    assert flat[0]["cycle_key"] is None
    _assert_no_legacy_keys(body)
    # The legacy read model keeps its own shape and is not the canonical source.
    legacy = await client.get(
        f"{API}/workflows/{wf['id']}/slices", headers=auth_headers())
    assert legacy.status_code == 200
    assert legacy.json()["slices"]


@pytest.mark.asyncio
async def test_execution_slices_filter_and_paginate(client, app):
    wf = await _seed(client, app)
    published = await _publish(client, wf)
    c2 = next(c for c in published["cycles"] if c["cycle_key"] == "C2")
    r = await client.get(
        f"{API}/workflows/{wf['id']}/execution-slices",
        params={"cycle_id": c2["cycle_id"]}, headers=auth_headers())
    assert r.status_code == 200, r.text
    assert r.json()["total"] == 2
    assert all(row["cycle_id"] == c2["cycle_id"]
               for row in r.json()["slices"])

    page = await client.get(
        f"{API}/workflows/{wf['id']}/execution-slices",
        params={"limit": 1, "offset": 1}, headers=auth_headers())
    assert page.status_code == 200, page.text
    assert page.json()["total"] == 5
    assert len(page.json()["slices"]) == 1

    one = page.json()["slices"][0]["slice_id"]
    by_slice = await client.get(
        f"{API}/workflows/{wf['id']}/execution-slices",
        params={"slice_id": one}, headers=auth_headers())
    assert by_slice.json()["total"] == 1
    assert by_slice.json()["slices"][0]["slice_id"] == one


@pytest.mark.asyncio
async def test_flat_workflow_has_no_synthesized_cycle(client, app):
    await client.post(f"{API}/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    await client.post(f"{API}/roles", json=role_payload("developer"),
                      headers=auth_headers())
    await client.post(
        f"{API}/tasks",
        json=task_payload(id="T-FLAT2", assignees=["developer"]),
        headers=auth_headers())
    wf = create_workflow(app, "T-FLAT2", {
        "steps": [{"id": "S1", "title": "flat", "role": "developer"}],
    })
    cycles = await client.get(
        f"{API}/workflows/{wf['id']}/cycles", headers=auth_headers())
    assert cycles.status_code == 200, cycles.text
    assert cycles.json()["cycles"] == []
    assert cycles.json()["loops"] == []
    slices = await client.get(
        f"{API}/workflows/{wf['id']}/execution-slices", headers=auth_headers())
    assert slices.status_code == 200, slices.text
    flat = slices.json()["slices"][0]
    assert flat["slice_id"] == "S1"
    assert flat["cycle_id"] is None
    assert flat["cycle_key"] is None
    assert flat["is_entry_slice"] is False
    _assert_no_legacy_keys(slices.json())
