"""v1.8x #226: HTTP API for candidates, separated evidence, release."""
from __future__ import annotations

import pytest

from tests.api.conftest import create_workflow
from tests.conftest import (
    API,
    auth_headers,
    human_headers,
    role_payload,
    runtime_payload,
    task_payload,
)

SHA_A = "a" * 40


async def _seed(client, app, tid="T-EV"):
    await client.post(f"{API}/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    for slug in ("developer", "tester"):
        await client.post(f"{API}/roles", json=role_payload(slug),
                          headers=auth_headers())
    r = await client.post(
        f"{API}/tasks",
        json=task_payload(id=tid, assignees=["developer", "tester"]),
        headers=auth_headers())
    assert r.status_code in (200, 201), r.text
    return create_workflow(app, tid, {
        "acceptance": ["rule-1"],
        "steps": [{"id": "S1", "title": "implement", "role": "developer"},
                  {"id": "S2", "title": "verify", "role": "tester"}],
    })


@pytest.mark.asyncio
async def test_candidate_api_rejects_mutable_refs(client, app):
    wf = await _seed(client, app)
    wid = wf["id"]
    created = await client.post(
        f"{API}/workflows/{wid}/candidates",
        json={"kind": "git", "ref": f"git:{SHA_A}", "slice_id": "S1"},
        headers=auth_headers("developer"))
    assert created.status_code == 201, created.text
    candidate = created.json()
    assert candidate["ref"] == f"git:{SHA_A}"
    assert candidate["revision_id"]

    rejected = await client.post(
        f"{API}/workflows/{wid}/candidates",
        json={"kind": "git", "ref": "main", "slice_id": "S1"},
        headers=auth_headers("developer"))
    assert rejected.status_code == 409, rejected.text

    listed = await client.get(
        f"{API}/workflows/{wid}/candidates", headers=auth_headers())
    assert listed.status_code == 200, listed.text
    assert [row["candidate_version_id"] for row in listed.json()["candidates"]] \
        == [candidate["candidate_version_id"]]


@pytest.mark.asyncio
async def test_release_api_requires_engine_evidence_and_human_gate(client, app):
    wf = await _seed(client, app)
    wid = wf["id"]
    candidate = (await client.post(
        f"{API}/workflows/{wid}/candidates",
        json={"kind": "git", "ref": f"git:{SHA_A}", "slice_id": "S1"},
        headers=auth_headers("developer"))).json()

    missing = await client.post(
        f"{API}/workflows/{wid}/releases",
        json={"candidate_version_id": candidate["candidate_version_id"],
              "slice_id": "S1"},
        headers=human_headers())
    assert missing.status_code == 409, missing.text

    agent_acceptance = await client.post(
        f"{API}/workflows/{wid}/evidence/acceptance",
        json={"rule_id": "rule-1", "scope": "S1", "result": "passed",
              "candidate_version_id": candidate["candidate_version_id"],
              "slice_id": "S1"},
        headers=auth_headers("developer"))
    assert agent_acceptance.status_code == 403, agent_acceptance.text

    accepted = await client.post(
        f"{API}/workflows/{wid}/evidence/acceptance",
        json={"rule_id": "rule-1", "scope": "S1", "result": "passed",
              "candidate_version_id": candidate["candidate_version_id"],
              "slice_id": "S1"},
        headers=human_headers())
    assert accepted.status_code == 201, accepted.text

    agent_evidence = await client.post(
        f"{API}/workflows/{wid}/evidence/agent",
        json={"slice_id": "S1", "payload": [{"kind": "test", "ref": "pytest"}],
              "candidate_version_id": candidate["candidate_version_id"]},
        headers=auth_headers("developer"))
    assert agent_evidence.status_code == 201, agent_evidence.text

    view = await client.get(
        f"{API}/workflows/{wid}/evidence?slice_id=S1",
        headers=auth_headers())
    assert view.status_code == 200, view.text
    body = view.json()
    assert len(body["agent_evidence"]) == 1
    assert len(body["acceptance_evidence"]) == 1

    agent_release = await client.post(
        f"{API}/workflows/{wid}/releases",
        json={"candidate_version_id": candidate["candidate_version_id"],
              "slice_id": "S1"},
        headers=auth_headers("developer"))
    assert agent_release.status_code == 403, agent_release.text

    released = await client.post(
        f"{API}/workflows/{wid}/releases",
        json={"candidate_version_id": candidate["candidate_version_id"],
              "slice_id": "S1"},
        headers=human_headers())
    assert released.status_code == 201, released.text
    receipt = released.json()
    assert receipt["status"] == "released"
    assert receipt["rule_ids"] == ["rule-1"]

    verified = await client.post(
        f"{API}/workflows/{wid}/releases/{receipt['release_id']}/verify",
        headers=human_headers())
    assert verified.status_code == 200, verified.text
    assert verified.json()["ok"] is True
