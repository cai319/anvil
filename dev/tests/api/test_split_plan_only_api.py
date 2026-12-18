"""#473: Split Plan-only Cycle production at the API seam."""
from __future__ import annotations

import pytest

from tests.conftest import (
    API,
    auth_headers,
    human_headers,
    role_payload,
    runtime_payload,
    task_payload,
)

pytestmark = pytest.mark.asyncio

MAPPING = {"meeple_impl": "developer", "meeple_verify": "tester"}


def loop_template() -> dict:
    return {
        "schema_version": 2,
        "meeple_slots": [
            {"meeple_key": "meeple_impl", "label": "实现者"},
            {"meeple_key": "meeple_verify", "label": "验证者"},
        ],
        "meeple_role_binding": dict(MAPPING),
        "steps": [
            {"step_id": "P1", "kind": "split_plan", "title": "切片计划",
             "meeple_slot": "meeple_impl", "acceptance": ["切片清单完整"],
             "subagent_hint": False},
            {"step_id": "S2", "kind": "loop", "title": "交付循环",
             "split_plan_producer_step_id": "P1", "depends_on": ["P1"],
             "entry": ["切片清单已发布"], "acceptance": ["全部切片完成"],
             "loop": {
                 "loop_key": "L1",
                 "loop_kind": "delivery",
                 "body": [
                     {"logical_step_id": "impl", "title": "实现",
                      "meeple_slot": "meeple_impl", "entry": ["拿到切片"],
                      "acceptance": ["实现完成"], "subagent_hint": False},
                     {"logical_step_id": "verify", "title": "验证",
                      "meeple_slot": "meeple_verify", "depends_on": ["impl"],
                      "entry": ["实现完成"], "acceptance": ["验证通过"],
                      "subagent_hint": False},
                 ],
             }},
        ],
    }


def flat_template() -> dict:
    return {
        "schema_version": 2,
        "meeple_slots": [{"meeple_key": "meeple_impl", "label": "实现者"}],
        "meeple_role_binding": {"meeple_impl": "developer"},
        "steps": [
            {"step_id": "S1", "kind": "flat", "title": "单点修改",
             "meeple_slot": "meeple_impl", "entry": ["基线可读"],
             "acceptance": ["测试通过"], "subagent_hint": False},
        ],
    }


def plan_payload(loop_item_id: str = "L1") -> dict:
    return {
        "loop_item_id": loop_item_id,
        "producer_slice_id": "P1",
        "plan": {
            "cycles": [{
                "cycle_key": "C1",
                "title": "认证模块",
                "delivers": ["登录可用"],
                "acceptance": ["认证用例通过"],
                "materials": [{"kind": "note", "ref": "note-1"}],
                "slice_order": ["impl", "verify"],
                "entry_logical_step_id": "impl",
            }],
        },
    }


async def _seed(client, tid: str = "T-SPLIT-API") -> None:
    await client.post(f"{API}/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    for slug in ("pm", "developer", "tester", "auditor"):
        r = await client.post(f"{API}/roles", json=role_payload(slug),
                              headers=auth_headers())
        assert r.status_code in (200, 201), r.text
    r = await client.post(
        f"{API}/tasks",
        json=task_payload(id=tid, assignees=["developer", "tester"]),
        headers=auth_headers())
    assert r.status_code in (200, 201), r.text


async def _approved_workflow(client, tid: str, tree: dict) -> dict:
    draft = await client.post(
        f"{API}/board/drafts", headers=auth_headers("pm"),
        json={"goal": "模板规划", "source_task": tid, "kind": "workflow",
              "tree": tree})
    assert draft.status_code == 201, draft.text
    approved = await client.post(
        f"{API}/board/drafts/approve", headers=human_headers(),
        json={"draft_ids": [draft.json()["id"]]})
    assert approved.status_code == 200, approved.text
    wf = await client.get(f"{API}/tasks/{tid}/workflow",
                          headers=auth_headers())
    assert wf.status_code == 200, wf.text
    return wf.json()


async def test_template_loop_requires_split_plan_and_publishes_exactly(
        client, app):
    await _seed(client)
    wf = await _approved_workflow(client, "T-SPLIT-API", loop_template())
    assert [step["step_id"] for step in wf["steps"]] == ["P1", "S2"]

    context = await client.get(
        f"{API}/workflows/{wf['id']}/split-plan-context",
        headers=auth_headers("developer"))
    assert context.status_code == 200, context.text
    body = context.json()
    assert body["limits"] == {"max_cycles": 50, "max_slices": 200}
    loop = body["loops"][0]
    assert loop["cycles_source"] == {"kind": "from_step", "from_step": "P1"}
    assert loop["split_plan_producer_step_id"] == "P1"
    assert [s["logical_step_id"] for s in loop["logical_steps"]] == [
        "impl", "verify"]
    assert loop["logical_steps"][1]["depends_on"] == ["impl"]

    submitted = await client.post(
        f"{API}/workflows/{wf['id']}/cycle-split-plans",
        json=plan_payload("L1"), headers=auth_headers("developer"))
    assert submitted.status_code == 201, submitted.text
    plan_id = submitted.json()["plan_id"]

    duplicate = await client.post(
        f"{API}/workflows/{wf['id']}/cycle-split-plans",
        json=plan_payload("L1"), headers=auth_headers("developer"))
    assert duplicate.status_code == 201, duplicate.text
    assert duplicate.json()["plan_id"] == plan_id

    published = await client.post(
        f"{API}/cycle-split-plans/{plan_id}/publish",
        headers=auth_headers())
    assert published.status_code == 200, published.text
    again = await client.post(
        f"{API}/cycle-split-plans/{plan_id}/publish",
        headers=auth_headers())
    assert again.status_code == 200, again.text
    assert len(again.json()["cycles"]) == 1

    cycles = await client.get(f"{API}/workflows/{wf['id']}/cycles",
                              headers=auth_headers())
    assert cycles.status_code == 200, cycles.text
    cycle = cycles.json()["cycles"][0]
    assert cycle["cycle_key"] == "C1"
    assert cycle["entry_logical_step_id"] == "impl"
    slices = await client.get(
        f"{API}/workflows/{wf['id']}/cycles/{cycle['cycle_id']}/slices",
        headers=auth_headers())
    assert slices.status_code == 200, slices.text
    by_lid = {row["logical_step_id"]: row for row in slices.json()["slices"]}
    assert set(by_lid) == {"impl", "verify"}
    assert by_lid["impl"]["role_slug"] == "developer"
    assert by_lid["verify"]["role_slug"] == "tester"
    assert by_lid["impl"]["is_entry_slice"] == 1

    listed = await client.get(
        f"{API}/workflows/{wf['id']}/cycle-split-plans",
        headers=auth_headers())
    assert listed.status_code == 200, listed.text
    assert [p["plan_id"] for p in listed.json()["plans"]] == [plan_id]
    got = await client.get(f"{API}/cycle-split-plans/{plan_id}",
                           headers=auth_headers())
    assert got.status_code == 200
    assert got.json()["cycles"][0]["cycle_key"] == "C1"


async def test_api_auto_resolves_single_split_plan_target_and_rejects_bad_plan(
        client, app):
    await _seed(client, "T-SPLIT-AUTO")
    wf = await _approved_workflow(client, "T-SPLIT-AUTO", loop_template())

    # Missing target fields resolve from the approved Loop contract.
    ok = await client.post(
        f"{API}/workflows/{wf['id']}/cycle-split-plans",
        json={"plan": plan_payload()["plan"]},
        headers=auth_headers("developer"))
    assert ok.status_code == 201, ok.text
    assert ok.json()["loop_item_id"]

    bad = {
        "plan": {
            "cycles": [{
                "cycle_key": "C1",
                "materials": [{"kind": "note", "ref": "n"}],
                "slice_order": ["impl"],
                "entry_logical_step_id": "impl",
            }],
        },
    }
    rejected = await client.post(
        f"{API}/workflows/{wf['id']}/cycle-split-plans",
        json=bad, headers=auth_headers("developer"))
    assert rejected.status_code == 409, rejected.text
    assert "verify" in rejected.text

    listed = await client.get(
        f"{API}/workflows/{wf['id']}/cycle-split-plans",
        headers=auth_headers())
    # Only the earlier valid plan exists; the rejected plan wrote nothing.
    assert len(listed.json()["plans"]) == 1
    cycles = await client.get(f"{API}/workflows/{wf['id']}/cycles",
                              headers=auth_headers())
    assert cycles.json()["cycles"] == []


async def test_template_draft_rejects_legacy_static_and_artifact_cycles(
        client, app):
    await _seed(client, "T-SPLIT-LEGACY")
    for cycles in (
        [{"key": "C1", "delivers": ["x"], "acceptance": ["y"]}],
        {"artifact": "latest"},
    ):
        tree = loop_template()
        tree["steps"][1]["loop"]["cycles"] = cycles
        r = await client.post(
            f"{API}/board/drafts", headers=auth_headers("pm"),
            json={"goal": "legacy cycles", "source_task": "T-SPLIT-LEGACY",
                  "kind": "workflow", "tree": tree})
        assert r.status_code == 409, r.text
        assert "Split Planner" in r.text or "Split Plan" in r.text


async def test_flat_template_approval_runs_without_split_planner(client, app):
    await _seed(client, "T-FLAT-SEED")
    r = await client.post(
        f"{API}/tasks",
        json=task_payload(id="T-FLAT-TPL", assignees=["developer"]),
        headers=auth_headers())
    assert r.status_code in (200, 201), r.text
    wf = await _approved_workflow(client, "T-FLAT-TPL", flat_template())
    assert [step["step_id"] for step in wf["steps"]] == ["S1"]
    assert all(step["slice_kind"] not in ("loop_header", "loop_body")
               for step in wf["steps"])
    assert not any(step.get("kind") == "plan_slices" for step in wf["steps"])

    context = await client.get(
        f"{API}/workflows/{wf['id']}/split-plan-context",
        headers=auth_headers("developer"))
    assert context.status_code == 200, context.text
    assert context.json()["loops"] == []

    # Flat Step execution starts directly via the scheduler seam, with no
    # Split Planner / Loop Step required.
    from anvil.db import open_conn
    from anvil.services import workflow as wf_service

    conn = open_conn(app.state.db_path)
    try:
        started: list[str] = []
        result = wf_service.advance(
            conn, wf["id"],
            starter=lambda role, task_id, prompt, step:
                started.append(step["step_id"]) or {"id": "run-flat-1"})
        assert result["started"] == ["S1"]
        assert started == ["S1"]
    finally:
        conn.close()
