"""#258: end-to-end glossary integrity across the highest API seam.

Covers Human/Role boundary, canonical Roster, flat coverage, approval
attribution, template default_role/binding materialization, logical contract,
Split Plan validation/publish, from_step guard, and decision cancellation.
"""
from __future__ import annotations

import json

import pytest

pytest.importorskip("anvil.main")

from anvil.db import open_conn
from tests.conftest import (
    API, auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)

pytestmark = pytest.mark.usefixtures("client")


async def _seed(client, slugs=("pm", "developer", "tester", "lead", "ops")):
    await client.post(f"{API}/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    for slug in slugs:
        await client.post(f"{API}/roles", json=role_payload(slug),
                          headers=auth_headers())


async def _task(client, tid, assignees):
    r = await client.post(
        f"{API}/tasks", json=task_payload(id_=tid, assignees=assignees),
        headers=auth_headers())
    assert r.status_code == 201, r.text
    return r


async def test_human_role_boundary_roster_and_approval(client):
    await _seed(client)
    for index, extra in enumerate((
            {"assignees": ["human"]},
            {"planner": "system"},
            {"assignees": ["ghost-role"]})):
        bad = await client.post(
            f"{API}/tasks", json=task_payload(id_=f"T-E2E-BAD-{index}", **extra),
            headers=auth_headers())
        assert bad.status_code == 409, bad.text

    await _task(client, "T-E2E-WF", ["developer", "tester"])
    patched = await client.patch(
        f"{API}/tasks/T-E2E-WF", json={"assignee": "human"},
        headers=human_headers())
    assert patched.status_code == 409, patched.text

    tree = {"steps": [
        {"id": "S1", "title": "实现", "role": "developer"},
        {"id": "S2", "title": "验证", "role": "tester",
         "depends_on": ["S1"]},
    ]}
    draft = await client.post(
        f"{API}/board/drafts", headers=auth_headers("pm"), json={
            "goal": "e2e", "source_task": "T-E2E-WF", "kind": "workflow",
            "tree": tree})
    assert draft.status_code == 201, draft.text
    approved = await client.post(
        f"{API}/board/drafts/approve", headers=human_headers(),
        json={"draft_ids": [draft.json()["id"]]})
    assert approved.status_code == 200, approved.text

    task = (await client.get(f"{API}/tasks/T-E2E-WF",
                             headers=auth_headers())).json()
    assert task["roster"] == ["developer", "tester"]
    wf = (await client.get(f"{API}/tasks/T-E2E-WF/workflow",
                           headers=auth_headers())).json()
    contract = (await client.get(f"{API}/workflows/{wf['id']}/contract",
                                 headers=auth_headers())).json()
    assert contract["approved_by"] == "human"
    assert contract["roster"] == ["developer", "tester"]

    # Mentioning human remains a valid actor flow after the boundary checks.
    mention = await client.post(
        f"{API}/tasks/T-E2E-WF/mention",
        json={"target": "human", "message": "请确认"},
        headers=auth_headers("developer"))
    assert mention.status_code == 200, mention.text


V2_TEMPLATE = {
    "schema_version": 2,
    "meeple_slots": [
        {"meeple_key": "meeple_impl", "label": "实现者",
         "default_role": "developer"},
        {"meeple_key": "meeple_verify", "label": "验证者",
         "default_role": "tester"},
    ],
    "steps": [
        {"step_id": "S1", "kind": "split_plan", "title": "拆分",
         "meeple_slot": "meeple_impl"},
        {"step_id": "S2", "kind": "loop", "title": "交付",
         "split_plan_producer_step_id": "S1",
         "loop": {"loop_key": "L1", "loop_kind": "delivery", "body": [
             {"logical_step_id": "L1_impl", "title": "实现",
              "meeple_slot": "meeple_impl"},
             {"logical_step_id": "L1_verify", "title": "验证",
              "meeple_slot": "meeple_verify", "depends_on": ["L1_impl"]},
         ]}},
    ],
}


async def test_template_default_role_logical_contract_and_rematerialization(
        client, app):
    await _seed(client)
    await _task(client, "T-E2E-TPL", ["developer", "tester", "ops"])

    created = await client.post(
        f"{API}/workflow-templates", headers=human_headers(), json={
            "name": "e2e v2", "definition": V2_TEMPLATE, "use_mode": "both"})
    tpl_url = (f"{API}/workflow-templates/{created.json()['id']}")
    assert (await client.put(
        f"{tpl_url}/draft", headers=human_headers(), json={
            "definition": V2_TEMPLATE, "layout": {}, "name": "e2e v2",
            "description": "", "use_mode": "both", "base_revision": 1,
        })).status_code == 200
    published = await client.post(
        f"{tpl_url}/publish", headers=human_headers(), json={})
    assert published.status_code == 200, published.text
    tid = published.json()["id"]

    # No explicit mapping: slot default_role supplies the binding.
    applied = await client.post(
        f"{API}/tasks/T-E2E-TPL/workflow/from-template",
        headers=human_headers(), json={
            "template_id": tid, "version": 1, "meeple_role_binding": {},
            "acknowledge_uncovered": True})
    assert applied.status_code == 200, applied.text
    wf = applied.json()["workflow"]
    assert wf["steps"][0]["role_slug"] == "developer"

    contract = (await client.get(
        f"{API}/workflows/{wf['id']}/contract", headers=auth_headers())).json()
    assert contract["definition_layer"] == "logical"
    assert contract["legacy_expanded"] is False
    assert contract["has_cycles"] is False
    assert [s["step_id"] for s in contract["steps"]] == ["S1", "S2"]
    assert not any(".C" in str(s["step_id"]) for s in contract["steps"])

    # Change the approved binding and require human re-approval.
    bound = await client.post(
        f"{API}/workflows/{wf['id']}/bind-roles", headers=human_headers(),
        json={"meeple_role_binding": {
            "meeple_impl": "ops", "meeple_verify": "tester"}})
    assert bound.status_code == 200, bound.text
    assert bound.json()["revision_status"] == "draft"
    approved = await client.post(
        f"{API}/workflows/{wf['id']}/approve", headers=human_headers())
    assert approved.status_code == 200, approved.text
    steps = (await client.get(
        f"{API}/tasks/T-E2E-TPL/workflow", headers=auth_headers())).json()["steps"]
    assert next(s for s in steps if s["step_id"] == "S1")["role_slug"] == "ops"


async def test_from_step_guard_and_split_plan_publish_safety(client, app):
    await _seed(client, ("pm", "developer", "tester"))
    await _task(client, "T-E2E-SPLIT", ["pm", "developer", "tester"])

    sibling = {"steps": [
        {"id": "P1", "title": "切片", "role": "pm", "kind": "plan_slices"},
        {"id": "D1", "title": "实现", "depends_on": ["P1"], "loop": {
            "cycles": {"from_step": "P1"},
            "body": [{"id": "impl", "title": "实现", "role": "developer"},
                     {"id": "check", "title": "验证", "role": "tester"}]}},
        {"id": "V1", "title": "全局验证", "depends_on": ["P1"], "loop": {
            "cycles": {"from_step": "P1"},
            "body": [{"id": "test", "title": "验证", "role": "tester"}]}},
    ]}
    rejected = await client.post(
        f"{API}/board/drafts", headers=auth_headers("pm"), json={
            "goal": "sibling", "source_task": "T-E2E-SPLIT",
            "kind": "workflow", "tree": sibling})
    assert rejected.status_code == 409, rejected.text
    assert "sibling" in rejected.text

    await _task(client, "T-E2E-PLAN", ["pm"])
    from anvil.services import cycle_split_plan as split_plan_service
    from anvil.services import workflow as wf_service
    conn = open_conn(app.state.db_path)
    try:
        wf = wf_service.create_workflow(conn, "T-E2E-PLAN", {"steps": [
            {"id": "P1", "title": "切片", "role": "pm", "kind": "plan_slices"},
        ]})
        wid = wf["id"]
    finally:
        conn.close()

    base = {"cycles": [
        {"cycle_key": "C1", "title": "C1",
         "materials": [{"kind": "note", "ref": "n1"}],
         "slice_order": ["impl"]},
        {"cycle_key": "C2", "title": "C2",
         "materials": [{"kind": "note", "ref": "n2"}],
         "slice_order": ["impl"]},
    ]}
    forward = json.loads(json.dumps(base))
    forward["cycles"][0]["blocked_by"] = ["C2"]
    bad = await client.post(
        f"{API}/workflows/{wid}/cycle-split-plans", headers=auth_headers("pm"),
        json={"loop_item_id": "L1", "producer_slice_id": "P1",
              "plan": forward})
    assert bad.status_code == 409, bad.text

    submitted = await client.post(
        f"{API}/workflows/{wid}/cycle-split-plans", headers=auth_headers("pm"),
        json={"loop_item_id": "L1", "producer_slice_id": "P1", "plan": base})
    assert submitted.status_code == 201, submitted.text
    plan_id = submitted.json()["plan_id"]
    published = await client.post(
        f"{API}/cycle-split-plans/{plan_id}/publish", headers=auth_headers())
    assert published.status_code == 200, published.text
    assert [c["cycle_key"] for c in published.json()["cycles"]] == ["C1", "C2"]

    # Decision lifecycle: terminating/restarting the execution cancels stale
    # pending decisions instead of leaving them actionable in the inbox.
    from anvil.services import slice_decisions
    conn = open_conn(app.state.db_path)
    try:
        decision = slice_decisions.create(
            conn, task_id="T-E2E-PLAN", workflow_id=wid, execution_no=1,
            slice_id="P1", cycle_key=None, loop_item_id=None, run_id=None,
            questions=[{"question": "继续？", "options": ["A", "B"]}],
            actor="pm")
        wf_service.create_workflow(
            conn, "T-E2E-PLAN", {"steps": [
                {"id": "P1", "title": "新切片", "role": "pm",
                 "kind": "plan_slices"}]},
            restart_running=True, restart_reason="e2e restart")
        row = conn.execute(
            "SELECT state FROM decision_requests WHERE id=?",
            (decision["id"],)).fetchone()
        assert row["state"] == "cancelled"
    finally:
        conn.close()
