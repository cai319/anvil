"""v1.88.0 #480 API E2E: independent verifier, acceptance evidence, invalidation."""
from __future__ import annotations

import json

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

pytest.importorskip("anvil.main")
from anvil.db import open_conn  # noqa: E402

SHA_A = "a" * 40
SHA_B = "b" * 40


async def _seed(client, tid: str = "T-VERIFY-API") -> None:
    await client.post(f"{API}/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    for slug in ("developer", "tester"):
        r = await client.post(f"{API}/roles", json=role_payload(slug),
                              headers=auth_headers())
        assert r.status_code in (200, 201), r.text
    created = await client.post(
        f"{API}/tasks",
        json=task_payload(id=tid, assignees=["developer", "tester"]),
        headers=auth_headers())
    assert created.status_code in (200, 201), created.text


def _confirm_brief(app, tid: str, acceptance=("登录可用",)) -> None:
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "UPDATE tasks SET clarification_status='confirmed', "
            "intent_brief_json=? WHERE id=?",
            (json.dumps({
                "goal": "g", "true_intent": "t",
                "acceptance": list(acceptance), "non_goals": [],
                "weight": "standard", "plan_shape": "auto",
            }), tid))
        conn.commit()
    finally:
        conn.close()


async def _draft(client, tid: str, tree: dict):
    return await client.post(
        f"{API}/board/drafts", headers=auth_headers("developer"),
        json={"goal": "g", "source_task": tid, "kind": "workflow",
              "tree": tree})


@pytest.mark.asyncio
async def test_brief_draft_api_requires_independent_verifier(client, app):
    await _seed(client)
    _confirm_brief(app, "T-VERIFY-API")
    slots = [
        {"meeple_key": "meeple_impl", "label": "实现者"},
        {"meeple_key": "meeple_verify", "label": "验证者"},
    ]
    binding = {"meeple_impl": "developer", "meeple_verify": "tester"}
    base = {
        "schema_version": 2,
        "meeple_slots": slots,
        "meeple_role_binding": binding,
        "steps": [
            {"step_id": "S1", "kind": "flat", "title": "实现登录",
             "meeple_slot": "meeple_impl", "acceptance": ["实现登录"]},
            {"step_id": "S2", "kind": "flat", "title": "独立验证",
             "meeple_slot": "meeple_verify", "depends_on": ["S1"],
             "brief_refs": ["1"]},
        ],
    }
    missing = await _draft(client, "T-VERIFY-API", base)
    assert missing.status_code == 409, missing.text
    assert "verifier" in missing.text.lower()

    self_verify = await _draft(client, "T-VERIFY-API", {
        "schema_version": 2,
        "meeple_slots": slots,
        "meeple_role_binding": binding,
        "steps": [
            {"step_id": "S1", "kind": "flat", "title": "实现登录",
             "meeple_slot": "meeple_impl", "acceptance": ["实现登录"]},
            {"step_id": "S2", "kind": "flat", "title": "独立验证",
             "meeple_slot": "meeple_verify", "verifier_meeple": "meeple_verify",
             "depends_on": ["S1"], "brief_refs": ["1"]},
        ],
    })
    assert self_verify.status_code == 409, self_verify.text
    assert "verifier" in self_verify.text.lower()

    accepted = await _draft(client, "T-VERIFY-API", {
        "schema_version": 2,
        "meeple_slots": slots,
        "meeple_role_binding": binding,
        "steps": [
            {"step_id": "S1", "kind": "flat", "title": "实现登录",
             "meeple_slot": "meeple_impl", "verifier_meeple": "meeple_verify",
             "brief_refs": ["1"], "acceptance": ["实现登录"]},
        ],
    })
    assert accepted.status_code == 201, accepted.text
    assert accepted.json()["status"] == "pending"


@pytest.mark.asyncio
async def test_acceptance_evidence_api_pass_reject_stale_and_independence(
        client, app):
    await _seed(client)
    wf = create_workflow(app, "T-VERIFY-API", {
        "weight": "light",
        "acceptance": ["rule-1"],
        "steps": [{"id": "S1", "title": "implement",
                   "role": "developer", "verifier_role": "tester"}],
    })
    wid = wf["id"]

    candidate = (await client.post(
        f"{API}/workflows/{wid}/candidates",
        json={"kind": "artifact", "ref": f"artifact:{SHA_A}",
              "digest": SHA_A, "slice_id": "S1"},
        headers=auth_headers("developer"))).json()

    # Implementer self-report / self-acceptance cannot release.
    self_report = await client.post(
        f"{API}/workflows/{wid}/evidence/agent",
        json={"slice_id": "S1", "payload": [{"status": "passed"}],
              "candidate_version_id": candidate["candidate_version_id"]},
        headers=auth_headers("developer"))
    assert self_report.status_code == 201, self_report.text
    agent_accept = await client.post(
        f"{API}/workflows/{wid}/evidence/acceptance",
        json={"rule_id": "rule-1", "scope": "S1", "result": "passed",
              "candidate_version_id": candidate["candidate_version_id"],
              "slice_id": "S1", "verifier_role": "developer"},
        headers=auth_headers("developer"))
    assert agent_accept.status_code == 403, agent_accept.text
    self_release = await client.post(
        f"{API}/workflows/{wid}/releases",
        json={"candidate_version_id": candidate["candidate_version_id"],
              "slice_id": "S1"},
        headers=auth_headers("developer"))
    assert self_release.status_code == 403, self_release.text

    # A self-verifying verifier_role is rejected even for engine evidence.
    bad_verifier = await client.post(
        f"{API}/workflows/{wid}/evidence/acceptance",
        json={"rule_id": "rule-1", "scope": "S1", "result": "passed",
              "candidate_version_id": candidate["candidate_version_id"],
              "slice_id": "S1", "verifier_role": "developer"},
        headers=human_headers())
    assert bad_verifier.status_code == 409, bad_verifier.text
    assert "verifier" in bad_verifier.text.lower()

    # Rejected acceptance evidence does not release.
    rejected = await client.post(
        f"{API}/workflows/{wid}/evidence/acceptance",
        json={"rule_id": "rule-1", "scope": "S1", "result": "failed",
              "candidate_version_id": candidate["candidate_version_id"],
              "slice_id": "S1", "verifier_role": "tester"},
        headers=human_headers())
    assert rejected.status_code == 201, rejected.text
    blocked = await client.post(
        f"{API}/workflows/{wid}/releases",
        json={"candidate_version_id": candidate["candidate_version_id"],
              "slice_id": "S1"},
        headers=human_headers())
    assert blocked.status_code == 409, blocked.text

    passed = await client.post(
        f"{API}/workflows/{wid}/evidence/acceptance",
        json={"rule_id": "rule-1", "scope": "S1", "result": "passed",
              "candidate_version_id": candidate["candidate_version_id"],
              "slice_id": "S1", "verifier_role": "tester"},
        headers=human_headers())
    assert passed.status_code == 201, passed.text
    released = await client.post(
        f"{API}/workflows/{wid}/releases",
        json={"candidate_version_id": candidate["candidate_version_id"],
              "slice_id": "S1"},
        headers=human_headers())
    assert released.status_code == 201, released.text
    receipt = released.json()

    # A deliverable change invalidates old evidence/receipt and newer versions.
    deliverable = await client.post(
        f"{API}/tasks/T-VERIFY-API/deliverables",
        json={"kind": "url", "title": "report",
              "ref": "https://example.com/report"},
        headers=auth_headers("developer"))
    assert deliverable.status_code == 201, deliverable.text

    stale_release = await client.post(
        f"{API}/workflows/{wid}/releases",
        json={"candidate_version_id": candidate["candidate_version_id"],
              "slice_id": "S1"},
        headers=human_headers())
    assert stale_release.status_code == 409, stale_release.text
    stale_verify = await client.post(
        f"{API}/workflows/{wid}/releases/{receipt['release_id']}/verify",
        headers=human_headers())
    assert stale_verify.status_code == 409, stale_verify.text

    newer = (await client.post(
        f"{API}/workflows/{wid}/candidates",
        json={"kind": "artifact", "ref": f"artifact:{SHA_B}",
              "digest": SHA_B, "slice_id": "S1"},
        headers=auth_headers("developer"))).json()
    new_release = await client.post(
        f"{API}/workflows/{wid}/releases",
        json={"candidate_version_id": newer["candidate_version_id"],
              "slice_id": "S1"},
        headers=human_headers())
    assert new_release.status_code == 409, new_release.text


@pytest.mark.asyncio
async def test_standard_final_review_requires_independent_verifier_evidence(
        client, app):
    await _seed(client, "T-STD-GATE")
    wf = create_workflow(app, "T-STD-GATE", {
        "weight": "standard",
        "acceptance": ["rule-1"],
        "steps": [{"id": "S1", "title": "implement",
                   "role": "developer", "verifier_role": "tester",
                   "acceptance": ["rule-1"]}],
    })
    wid = wf["id"]
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "UPDATE workflows SET status='done', finished_at=updated_at "
            "WHERE id=?", (wid,))
        conn.execute("UPDATE tasks SET status='in_review' WHERE id='T-STD-GATE'")
        conn.commit()
    finally:
        conn.close()

    blocked = await client.post(
        f"{API}/tasks/T-STD-GATE/review", json={"approve": True},
        headers=human_headers())
    assert blocked.status_code == 409, blocked.text
    assert "verifier_acceptance" in blocked.text or "verifier" in blocked.text

    candidate = (await client.post(
        f"{API}/workflows/{wid}/candidates",
        json={"kind": "artifact", "ref": f"artifact:{SHA_A}",
              "digest": SHA_A, "slice_id": "S1"},
        headers=auth_headers("developer"))).json()
    # Implementer self-report is still not verifier acceptance.
    await client.post(
        f"{API}/workflows/{wid}/evidence/agent",
        json={"slice_id": "S1", "payload": [{"status": "passed"}],
              "candidate_version_id": candidate["candidate_version_id"]},
        headers=auth_headers("developer"))
    still_blocked = await client.post(
        f"{API}/tasks/T-STD-GATE/review", json={"approve": True},
        headers=human_headers())
    assert still_blocked.status_code == 409, still_blocked.text

    accepted = await client.post(
        f"{API}/workflows/{wid}/evidence/acceptance",
        json={"rule_id": "rule-1", "scope": "S1", "result": "passed",
              "candidate_version_id": candidate["candidate_version_id"],
              "slice_id": "S1", "verifier_role": "tester"},
        headers=human_headers())
    assert accepted.status_code == 201, accepted.text
    approved = await client.post(
        f"{API}/tasks/T-STD-GATE/review", json={"approve": True},
        headers=human_headers())
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "done"
