"""v1.8x #215: workflow contract, Meeple binding, human revision approval."""
from __future__ import annotations

import pytest

from tests.conftest import (
    auth_headers,
    human_headers,
    role_payload,
    runtime_payload,
    task_payload,
)
from tests.api.conftest import create_workflow

API = "/api/v1"


async def _seed(client, app, tid="T-CONTRACT"):
    await client.post(f"{API}/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    for slug in ("developer", "tester"):
        r = await client.post(f"{API}/roles", json=role_payload(slug),
                              headers=auth_headers())
        assert r.status_code in (200, 201), r.text
    r = await client.post(
        f"{API}/tasks",
        json=task_payload(id=tid, assignees=["developer", "tester"]),
        headers=auth_headers())
    assert r.status_code in (200, 201), r.text
    wf = create_workflow(app, tid, {
        "steps": [{"id": "S1", "title": "implement", "role": "developer"}],
    })
    return wf


@pytest.mark.asyncio
async def test_contract_binding_and_human_approval(client, app):
    wf = await _seed(client, app)
    wid = wf["id"]

    contract = await client.get(
        f"{API}/workflows/{wid}/contract", headers=auth_headers())
    assert contract.status_code == 200, contract.text
    body = contract.json()
    assert body["has_cycles"] is False
    assert body["steps"][0]["role_slug"] == "developer"

    # An agent cannot write the binding or approve the revision.
    denied = await client.post(
        f"{API}/workflows/{wid}/bind-roles",
        json={"meeple_role_binding": {"meeple_dev": "developer"}},
        headers=auth_headers("developer"))
    assert denied.status_code == 403
    denied = await client.post(
        f"{API}/workflows/{wid}/approve", headers=auth_headers("developer"))
    assert denied.status_code == 403

    bound = await client.post(
        f"{API}/workflows/{wid}/bind-roles",
        json={"meeple_role_binding": {"meeple_dev": "developer"}},
        headers=human_headers())
    assert bound.status_code == 200, bound.text
    assert bound.json()["meeple_role_binding"] == {"meeple_dev": "developer"}

    approved = await client.post(
        f"{API}/workflows/{wid}/approve", headers=human_headers())
    assert approved.status_code == 200, approved.text
    assert approved.json()["revision_status"] == "approved"
    assert approved.json()["approved_revision_id"]


@pytest.mark.asyncio
async def test_binding_rejects_non_roster_role(client, app):
    wf = await _seed(client, app, tid="T-CONTRACT-2")
    r = await client.post(
        f"{API}/workflows/{wf['id']}/bind-roles",
        json={"meeple_role_binding": {"meeple_dev": "stranger"}},
        headers=human_headers())
    assert r.status_code == 409
