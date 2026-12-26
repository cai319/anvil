"""v1.88.0 #472: Template(Meeple) -> Workflow(Role binding) main planning chain.

Cindy submits a v2 Workflow Template (Meeple slots + Logical Steps) together with
one canonical ``meeple_role_binding``. The server validates coverage/single
writable mapping, compiles a concrete workflow on approval, and keeps the old
concrete draft + legacy template fields readable only.
"""
from __future__ import annotations

import copy
import json

import pytest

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


MAPPING = {
    "meeple_impl": "developer",
    "meeple_verify": "tester",
    "meeple_decide": "pm",
}


def template_draft() -> dict:
    return {
        "schema_version": 2,
        "meeple_slots": [
            {"meeple_key": "meeple_impl", "label": "实现者"},
            {"meeple_key": "meeple_verify", "label": "验证者"},
            {"meeple_key": "meeple_decide", "label": "决策者"},
        ],
        "meeple_role_binding": dict(MAPPING),
        "tags": ["backend"],
        "feedback_rules": ["阻塞 @pm"],
        "steps": [
            {
                "step_id": "S1",
                "kind": "flat",
                "title": "实现功能",
                "instructions": "编写实现并自测",
                "meeple_slot": "meeple_impl",
                "verifier_meeple": "meeple_verify",
                "depends_on": [],
                "entry": ["需求已确认"],
                "acceptance": ["功能实现完成"],
                "subagent_hint": False,
                "evidence_contract": {
                    "contract_version": 1,
                    "requirements": [{
                        "id": "E1", "kind": "file",
                        "description": "实现与自测输出、复现命令与文件:行号",
                        "acceptance_refs": ["功能实现完成"],
                        "deliverables": ["reports/impl.md"],
                    }],
                    "candidate_policy": {
                        "required": True,
                        "allowed_kinds": ["artifact", "manifest"],
                        "preferred_kind": "artifact",
                        "source": "deliverables",
                    },
                },
            },
            {
                "step_id": "S2",
                "kind": "flat",
                "title": "独立验证",
                "instructions": "独立执行验证",
                "meeple_slot": "meeple_verify",
                "depends_on": ["S1"],
                "entry": ["功能实现完成"],
                "acceptance": ["验证通过"],
                "subagent_hint": False,
                "verification_contract": {
                    "required_evidence_refs": [
                        {"step_id": "S1", "requirement_id": "E1"}],
                    "acceptance_refs": ["功能实现完成"],
                    "method": "独立复现并打开交付件核对文件:行号",
                },
            },
            {
                "step_id": "S3",
                "kind": "decision",
                "title": "放行复核",
                "meeple_slot": "meeple_decide",
                "depends_on": ["S2"],
                "on_reject": ["S1"],
                "acceptance": ["验收通过"],
                "decision_authority": "human",
                "risk_level": "high",
                "evidence_required": True,
                "subagent_hint": False,
            },
        ],
    }


def loop_template_draft() -> dict:
    return {
        "schema_version": 2,
        "meeple_slots": [
            {"meeple_key": "meeple_impl", "label": "实现者"},
            {"meeple_key": "meeple_verify", "label": "验证者"},
            {"meeple_key": "meeple_decide", "label": "决策者"},
        ],
        "meeple_role_binding": dict(MAPPING),
        "steps": [
            {
                "step_id": "P1",
                "kind": "split_plan",
                "title": "切片计划",
                "instructions": "盘点并产出切片",
                "meeple_slot": "meeple_impl",
                "depends_on": [],
                "entry": ["需求已确认"],
                "acceptance": ["切片清单完整"],
                "subagent_hint": False,
            },
            {
                "step_id": "S2",
                "kind": "loop",
                "title": "交付循环",
                "split_plan_producer_step_id": "P1",
                "depends_on": ["P1"],
                "entry": ["切片已发布"],
                "acceptance": ["本轮交付完成"],
                "loop": {
                    "loop_key": "L1",
                    "loop_kind": "delivery",
                    "body": [
                        {
                            "logical_step_id": "L1_impl",
                            "kind": "task",
                            "title": "实现",
                            "instructions": "按切片实现并自测",
                            "meeple_slot": "meeple_impl",
                            "depends_on": [],
                            "entry": ["拿到切片"],
                            "acceptance": ["实现完成"],
                            "subagent_hint": False,
                            "evidence_contract": {
                                "contract_version": 1,
                                "requirements": [{
                                    "id": "E1", "kind": "file",
                                    "description": "切片实现输出与复现依据、文件:行号",
                                    "acceptance_refs": ["实现完成"],
                                    "deliverables": ["reports/slice.md"],
                                }],
                                "candidate_policy": {
                                    "required": True,
                                    "allowed_kinds": ["artifact", "manifest"],
                                    "preferred_kind": "manifest",
                                    "source": "deliverables",
                                },
                            },
                        },
                        {
                            "logical_step_id": "L1_verify",
                            "kind": "task",
                            "title": "验证",
                            "instructions": "独立验证切片",
                            "meeple_slot": "meeple_verify",
                            "depends_on": ["L1_impl"],
                            "entry": ["实现完成"],
                            "acceptance": ["验证通过"],
                            "subagent_hint": False,
                            "verification_contract": {
                                "required_evidence_refs": [{
                                    "step_id": "L1_impl",
                                    "requirement_id": "E1",
                                }],
                                "acceptance_refs": ["实现完成"],
                                "method": "独立复现并打开交付件核对",
                            },
                        },
                    ],
                },
            },
            {
                "step_id": "S3",
                "kind": "decision",
                "title": "最终放行",
                "meeple_slot": "meeple_decide",
                "depends_on": ["S2"],
                "on_reject": ["P1"],
                "acceptance": ["全部切片通过"],
                "decision_authority": "human",
                "risk_level": "high",
                "evidence_required": True,
                "subagent_hint": False,
            },
        ],
    }


async def _seed(client, tid: str = "T-TPL-MEEPLE") -> None:
    await client.post(f"{API}/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    for slug in ("developer", "tester", "pm", "ops"):
        r = await client.post(f"{API}/roles", json=role_payload(slug),
                              headers=auth_headers())
        assert r.status_code in (200, 201), r.text
    r = await client.post(
        f"{API}/tasks",
        json=task_payload(id=tid, assignees=["developer", "tester"]),
        headers=auth_headers(),
    )
    assert r.status_code in (200, 201), r.text


async def _create_draft(client, tid: str, tree: dict, *, actor: str = "pm"):
    return await client.post(
        f"{API}/board/drafts",
        headers=auth_headers(actor),
        json={"goal": "模板规划", "source_task": tid, "kind": "workflow",
              "tree": tree},
    )


@pytest.mark.asyncio
async def test_template_draft_binding_and_approval_compiles_workflow(client, app):
    await _seed(client)
    draft = await _create_draft(client, "T-TPL-MEEPLE", template_draft())
    assert draft.status_code == 201, draft.text
    body = draft.json()
    did = body["id"]
    tree = body["tree"]
    # Draft stores the logical Template layer + the single canonical binding.
    assert tree["schema_version"] == 2
    assert tree["meeple_role_binding"] == MAPPING
    assert {slot["meeple_key"] for slot in tree["meeple_slots"]} == set(MAPPING)
    assert all("role" not in step for step in tree["steps"])
    assert body["meeple_role_binding"] == MAPPING

    listed = await client.get(f"{API}/board/drafts",
                              params={"source_task": "T-TPL-MEEPLE"},
                              headers=auth_headers("pm"))
    assert listed.status_code == 200, listed.text
    assert listed.json()[0]["meeple_role_binding"] == MAPPING

    conn = open_conn(app.state.db_path)
    try:
        from anvil.services import human_todos
        fields = human_todos.draft_todo_fields(conn, did)
        assert fields["context"]["template_mode"] is True
        assert fields["context"]["meeple_role_binding"] == MAPPING
        assert "Meeple 3" in fields["context"]["detail"]
    finally:
        conn.close()

    # Pre-approval participant preview compiles the Template mapping.
    participants = await client.get(
        f"{API}/board/drafts/{did}/participants",
        headers=human_headers())
    assert participants.status_code == 200, participants.text
    assert participants.json()["roles"] == ["developer", "pm", "tester"]

    approved = await client.post(
        f"{API}/board/drafts/approve", headers=human_headers(),
        json={"draft_ids": [did]})
    assert approved.status_code == 200, approved.text
    assert approved.json()["template_bindings"][did]["meeple_role_binding"] == MAPPING

    wf_resp = await client.get(f"{API}/tasks/T-TPL-MEEPLE/workflow",
                               headers=auth_headers())
    assert wf_resp.status_code == 200, wf_resp.text
    wf = wf_resp.json()
    steps = {step["step_id"]: step for step in wf["steps"]}
    assert steps["S1"]["role_slug"] == "developer"
    assert steps["S1"]["verifier_role"] == "tester"
    assert "编写实现并自测" in steps["S1"]["instructions"]
    assert steps["S2"]["role_slug"] == "tester"
    assert steps["S3"]["role_slug"] == "pm"
    assert wf["definition"]["meeple_role_binding"] == MAPPING
    assert wf["definition"]["template"]["meeple_role_binding"] == MAPPING
    assert wf["definition"]["template"]["meeple_keys"] == [
        "meeple_impl", "meeple_verify", "meeple_decide"]

    contract = await client.get(f"{API}/workflows/{wf['id']}/contract",
                                headers=auth_headers())
    assert contract.status_code == 200, contract.text
    c = contract.json()
    assert c["meeple_role_binding"] == MAPPING
    assert c["definition_layer"] == "logical"
    assert c["has_cycles"] is False
    by_id = {step["step_id"]: step for step in c["steps"]}
    assert by_id["S1"]["meeple_slot"] == "meeple_impl"
    assert by_id["S1"]["role_slug"] == "developer"
    assert by_id["S1"]["verifier_role"] == "tester"
    assert by_id["S2"]["role_slug"] == "tester"
    assert by_id["S3"]["role_slug"] == "pm"
    # Legacy template fields are not written into the approved workflow.
    assert "role_slots" not in json.dumps(wf["definition"])
    assert "role_mapping" not in json.dumps(wf["definition"])


@pytest.mark.asyncio
async def test_template_loop_draft_compiles_logical_steps_and_bindings(client, app):
    await _seed(client, "T-TPL-LOOP")
    draft = await _create_draft(client, "T-TPL-LOOP", loop_template_draft())
    assert draft.status_code == 201, draft.text
    did = draft.json()["id"]
    approved = await client.post(
        f"{API}/board/drafts/approve", headers=human_headers(),
        json={"draft_ids": [did]})
    assert approved.status_code == 200, approved.text

    wf = (await client.get(f"{API}/tasks/T-TPL-LOOP/workflow",
                           headers=auth_headers())).json()
    by_id = {step["step_id"]: step for step in wf["steps"]}
    assert by_id["P1"]["role_slug"] == "developer"
    assert "盘点并产出切片" in by_id["P1"]["instructions"]
    assert by_id["S3"]["role_slug"] == "pm"
    assert wf["definition"]["steps"][1]["loop"]["cycles"] == {"from_step": "P1"}
    body = {item["id"]: item for item in
            wf["definition"]["steps"][1]["loop"]["body"]}
    assert body["L1_impl"]["role"] == "developer"
    assert body["L1_verify"]["role"] == "tester"
    assert body["L1_impl"]["instructions"] == "按切片实现并自测"

    contract = (await client.get(f"{API}/workflows/{wf['id']}/contract",
                                 headers=auth_headers())).json()
    loop = next(s for s in contract["steps"] if s["step_id"] == "S2")
    assert [(l["logical_step_id"], l["meeple_slot"], l["role_slug"])
            for l in loop["logical_steps"]] == [
        ("L1_impl", "meeple_impl", "developer"),
        ("L1_verify", "meeple_verify", "tester"),
    ]


@pytest.mark.asyncio
async def test_template_draft_rejects_missing_and_conflicting_binding(client, app):
    await _seed(client, "T-TPL-BAD")

    missing = template_draft()
    missing["meeple_role_binding"].pop("meeple_verify")
    r = await _create_draft(client, "T-TPL-BAD", missing)
    assert r.status_code == 409, r.text
    assert "meeple_verify" in r.text

    no_binding = template_draft()
    no_binding.pop("meeple_role_binding")
    r = await _create_draft(client, "T-TPL-BAD", no_binding)
    assert r.status_code == 409, r.text
    assert "meeple_role_binding" in r.text

    unknown = template_draft()
    unknown["meeple_role_binding"]["meeple_ghost"] = "ops"
    r = await _create_draft(client, "T-TPL-BAD", unknown)
    assert r.status_code == 409, r.text
    assert "meeple_ghost" in r.text

    missing_role = template_draft()
    missing_role["meeple_role_binding"]["meeple_impl"] = "nobody"
    r = await _create_draft(client, "T-TPL-BAD", missing_role)
    assert r.status_code == 409, r.text
    assert "nobody" in r.text

    human_role = template_draft()
    human_role["meeple_role_binding"]["meeple_impl"] = "human"
    r = await _create_draft(client, "T-TPL-BAD", human_role)
    assert r.status_code == 409, r.text

    # Two Meeple bound to the same Role may be fine in general, but here the
    # verifier would equal the executor, violating duty separation.
    conflict = template_draft()
    conflict["meeple_role_binding"]["meeple_verify"] = "developer"
    r = await _create_draft(client, "T-TPL-BAD", conflict)
    assert r.status_code == 409, r.text
    assert "verifier must differ" in r.text or "执行" in r.text


@pytest.mark.asyncio
async def test_template_draft_can_be_updated_before_approval(client, app):
    await _seed(client, "T-TPL-EDIT")
    draft = await _create_draft(client, "T-TPL-EDIT", template_draft())
    assert draft.status_code == 201, draft.text
    did = draft.json()["id"]
    updated_tree = template_draft()
    updated_tree["steps"][0]["instructions"] = "按人工意见细化实现步骤"
    patched = await client.patch(
        f"{API}/board/drafts/{did}", headers=human_headers(),
        json={"tree": updated_tree})
    assert patched.status_code == 200, patched.text
    assert patched.json()["tree"]["steps"][0]["instructions"] == "按人工意见细化实现步骤"
    assert patched.json()["meeple_role_binding"] == MAPPING

    approved = await client.post(
        f"{API}/board/drafts/approve", headers=human_headers(),
        json={"draft_ids": [did]})
    assert approved.status_code == 200, approved.text
    wf = (await client.get(f"{API}/tasks/T-TPL-EDIT/workflow",
                           headers=auth_headers())).json()
    step = next(s for s in wf["steps"] if s["step_id"] == "S1")
    assert "按人工意见细化实现步骤" in step["instructions"]


@pytest.mark.asyncio
async def test_template_draft_rejects_body_role_projection_and_legacy_fields(
        client, app):
    await _seed(client, "T-TPL-PROJ")

    projected = template_draft()
    projected["steps"][0]["role"] = "developer"
    r = await _create_draft(client, "T-TPL-PROJ", projected)
    assert r.status_code == 409, r.text
    assert "只读投影" in r.text

    body_role = loop_template_draft()
    body_role["steps"][1]["loop"]["body"][0]["role_slug"] = "developer"
    r = await _create_draft(client, "T-TPL-PROJ", body_role)
    assert r.status_code == 409, r.text
    assert "只读投影" in r.text

    legacy_slots = template_draft()
    legacy_slots["role_slots"] = legacy_slots.pop("meeple_slots")
    r = await _create_draft(client, "T-TPL-PROJ", legacy_slots)
    assert r.status_code == 409, r.text
    assert "read-only" in r.text or "只读" in r.text

    legacy_mapping = template_draft()
    legacy_mapping["role_mapping"] = legacy_mapping.pop("meeple_role_binding")
    r = await _create_draft(client, "T-TPL-PROJ", legacy_mapping)
    assert r.status_code == 409, r.text
    assert "read-only" in r.text or "只读" in r.text

    validated = await client.post(
        f"{API}/board/drafts/validate",
        headers=auth_headers("pm"),
        json={"source_task": "T-TPL-PROJ", "kind": "workflow",
              "tree": projected})
    assert validated.status_code == 409, validated.text


@pytest.mark.asyncio
async def test_template_draft_rejection_creates_no_workflow(client, app):
    await _seed(client, "T-TPL-REJECT")
    draft = await _create_draft(client, "T-TPL-REJECT", template_draft())
    assert draft.status_code == 201, draft.text
    did = draft.json()["id"]

    rejected = await client.post(
        f"{API}/board/drafts/reject", headers=human_headers(),
        json={"draft_id": did, "feedback": "Meeple 绑定不对"})
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["status"] == "rejected"

    wf = await client.get(f"{API}/tasks/T-TPL-REJECT/workflow",
                          headers=auth_headers())
    assert wf.status_code == 404
    task = await client.get(f"{API}/tasks/T-TPL-REJECT", headers=auth_headers())
    assert task.json()["status"] == "todo"


@pytest.mark.asyncio
async def test_template_workflow_binding_is_single_writable_and_projection_is_readonly(
        client, app):
    await _seed(client, "T-TPL-BIND")
    draft = await _create_draft(client, "T-TPL-BIND", template_draft())
    assert draft.status_code == 201, draft.text
    did = draft.json()["id"]
    approved = await client.post(
        f"{API}/board/drafts/approve", headers=human_headers(),
        json={"draft_ids": [did]})
    assert approved.status_code == 200, approved.text
    wf = (await client.get(f"{API}/tasks/T-TPL-BIND/workflow",
                           headers=auth_headers())).json()
    wid = wf["id"]

    # Add a roster role that can take over the binding.
    conn = open_conn(app.state.db_path)
    conn.execute(
        "INSERT OR IGNORE INTO task_assignees (task_id, role_slug, joined_at) "
        "VALUES (?,?,?)",
        ("T-TPL-BIND", "ops", "2026-01-01T00:00:00+00:00"))
    conn.commit()
    conn.close()

    partial = await client.post(
        f"{API}/workflows/{wid}/bind-roles", headers=human_headers(),
        json={"meeple_role_binding": {
            "meeple_impl": "ops", "meeple_verify": "tester"}})
    assert partial.status_code == 409, partial.text
    assert "meeple_decide" in partial.text

    unknown = await client.post(
        f"{API}/workflows/{wid}/bind-roles", headers=human_headers(),
        json={"meeple_role_binding": {
            **MAPPING, "meeple_ghost": "ops"}})
    assert unknown.status_code == 409, unknown.text

    legacy = await client.post(
        f"{API}/workflows/{wid}/bind-roles", headers=human_headers(),
        json={"role_mapping": {**MAPPING, "meeple_impl": "ops"}})
    assert legacy.status_code == 422, legacy.text

    rebound = await client.post(
        f"{API}/workflows/{wid}/bind-roles", headers=human_headers(),
        json={"meeple_role_binding": {**MAPPING, "meeple_impl": "ops"}})
    assert rebound.status_code == 200, rebound.text
    body = rebound.json()
    assert body["revision_status"] == "draft"
    assert body["approved_revision_id"] is None
    assert body["binding_changed"] is True
    assert body["meeple_role_binding"] == {**MAPPING, "meeple_impl": "ops"}
    # Execution keeps the approved projection until human re-approval.
    before = (await client.get(f"{API}/tasks/T-TPL-BIND/workflow",
                               headers=auth_headers())).json()
    assert {s["step_id"]: s["role_slug"] for s in before["steps"]}["S1"] == "developer"

    reapproved = await client.post(
        f"{API}/workflows/{wid}/approve", headers=human_headers())
    assert reapproved.status_code == 200, reapproved.text
    after = (await client.get(f"{API}/tasks/T-TPL-BIND/workflow",
                              headers=auth_headers())).json()
    assert {s["step_id"]: s["role_slug"] for s in after["steps"]}["S1"] == "ops"


@pytest.mark.asyncio
async def test_legacy_template_fields_are_read_only_compatible(client, app):
    """Old role_slots/role_mapping templates stay readable/migratable, not writable."""
    await _seed(client, "T-TPL-LEGACY")
    legacy = {
        "schema_version": 1,
        "role_slots": [
            {"key": "role_executor", "label": "执行者",
             "suggested_roles": ["developer"]},
        ],
        "steps": [
            {"id": "S1", "title": "执行", "role_slot": "role_executor",
             "depends_on": [], "acceptance": ["完成"]},
        ],
    }
    created = await client.post(
        f"{API}/workflow-templates", headers=human_headers(),
        json={"name": "legacy", "definition": legacy, "use_mode": "both"})
    assert created.status_code == 201, created.text
    tid = created.json()["id"]
    published = await client.post(
        f"{API}/workflow-templates/{tid}/publish", headers=human_headers(),
        json={})
    assert published.status_code == 200, published.text

    detail = await client.get(f"{API}/workflow-templates/{tid}",
                              headers=human_headers())
    assert detail.status_code == 200, detail.text
    assert detail.json()["legacy"] is True
    assert detail.json()["schema_version"] == 1

    # Legacy input name is rejected; canonical binding still applies the template.
    rejected = await client.post(
        f"{API}/workflow-templates/{tid}/preview-apply",
        headers=human_headers(),
        json={"task_id": "T-TPL-LEGACY", "version": 1,
              "role_mapping": {"role_executor": "developer"}})
    assert rejected.status_code == 422, rejected.text

    applied = await client.post(
        f"{API}/tasks/T-TPL-LEGACY/workflow/from-template",
        headers=human_headers(),
        json={"template_id": tid, "version": 1,
              "meeple_role_binding": {"role_executor": "developer"},
              "acknowledge_uncovered": True})
    assert applied.status_code == 200, applied.text
    assert applied.json()["workflow"]["steps"][0]["role_slug"] == "developer"

    # Old stored workflow definition with template.role_mapping is still read.
    await client.post(f"{API}/tasks",
                      json=task_payload(id="T-TPL-OLD", assignees=[]),
                      headers=auth_headers())
    conn = open_conn(app.state.db_path)
    try:
        from anvil.services import workflow as wf_service
        old = wf_service.create_workflow(conn, "T-TPL-OLD", {
            "template": {
                "id": "old-tpl", "version": 1,
                "role_mapping": {"meeple_dev": "developer"},
            },
            "steps": [{"id": "S1", "title": "旧步骤", "role": "developer"}],
        })
        conn.commit()
        contract = await client.get(
            f"{API}/workflows/{old['id']}/contract", headers=auth_headers())
        assert contract.status_code == 200, contract.text
        assert contract.json()["revision_binding"] == {
            "meeple_dev": "developer"}
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_template_review_plan_uses_bound_roles_and_no_provisional_authority(client, app):
    await _seed(client)
    tid = "T-TPL-MEEPLE"
    plan = [{"title": "核实用例边界", "scope": "依据验收条款逐项比对",
             "owner_role": "developer", "mode": "independent",
             "recommendation": "保留边界两侧用例，核对依据", "peer_roles": ["tester"]}]
    for patch in ({"owner_role": "missing"}, {"peer_roles": ["developer"]},
                  {"endorsed": True}, {"mode": "delegated"}, {"trigger": "unknown"}):
        invalid = dict(template_draft(), quality_review_plan=[dict(plan[0], **patch)])
        r = await _create_draft(client, tid, invalid)
        assert r.status_code == 409 and "quality_review_plan" in r.text, r.text
    draft = await _create_draft(client, tid, dict(template_draft(), quality_review_plan=plan))
    assert draft.status_code == 201, draft.text
    data = draft.json()
    conn = open_conn(app.state.db_path)
    try:
        from anvil.services import human_todos
        context = human_todos.draft_todo_fields(conn, data["id"])["context"]
        assert context["quality_review_plan"] == [{"mode": "independent"}]
        assert not conn.execute("SELECT 1 FROM quality_reviews WHERE task_id=?", (tid,)).fetchone()
    finally:
        conn.close()
    body = {"draft_ids": [data["id"]], "expected_draft_revision": data["draft_revision"],
            "quality_review_plan": plan}
    approve = f"{API}/board/drafts/approve"
    assert (await client.post(approve, headers=auth_headers("pm"), json=body)).status_code == 403
    result = await client.post(approve, headers=human_headers(), json=body)
    assert result.status_code == 200, result.text
    listing = await client.get(f"{API}/tasks/{tid}/quality-reviews", headers=human_headers())
    item, = listing.json()["items"]
    assert item["status"] == "pending" and item["assignee"] == "developer"
    assert item["created_by"] == "pm"
    assert plan[0]["recommendation"] in item["history"][0]["note"]
