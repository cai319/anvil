"""Workflow template studio: versioning, import, apply and draft editing."""
from __future__ import annotations

import json

import pytest

pytest.importorskip("anvil.main")
from anvil.db import open_conn
from tests.conftest import API, auth_headers, human_headers, role_payload, runtime_payload, task_payload


def template_definition() -> dict:
    return {
        "schema_version": 1,
        "role_slots": [
            {"key": "executor", "label": "执行者", "suggested_roles": ["developer"]},
        ],
        "steps": [
            {"id": "S1", "title": "执行任务", "role_slot": "executor",
             "depends_on": [], "acceptance": ["完成"]},
        ],
    }


@pytest.fixture
async def seeded(client):
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    for slug in ("pm", "developer", "tester"):
        await client.post(f"{API}/roles", json=role_payload(slug), headers=auth_headers())
    await client.post(f"{API}/tasks", json=task_payload(
        id="T-TPL", assignees=["developer"]), headers=auth_headers())


async def _published_template(client) -> dict:
    r = await client.post(f"{API}/workflow-templates", headers=human_headers(), json={
        "name": "单步模板", "definition": template_definition(), "use_mode": "both",
    })
    assert r.status_code == 201, r.text
    tid = r.json()["id"]
    r = await client.put(f"{API}/workflow-templates/{tid}/draft", headers=human_headers(), json={
        "definition": template_definition(), "layout": {},
        "name": "单步模板", "description": "", "use_mode": "both", "base_revision": 1,
    })
    assert r.status_code == 200, r.text
    r = await client.post(f"{API}/workflow-templates/{tid}/publish",
                          headers=human_headers(), json={})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.asyncio
async def test_template_publish_and_apply(client, seeded):
    template = await _published_template(client)
    tid = template["id"]
    assert template["published_version"] == 1

    preview = await client.post(f"{API}/workflow-templates/{tid}/preview-apply",
                                headers=human_headers(), json={
        "task_id": "T-TPL", "version": 1,
        "meeple_role_binding": {"executor": "developer"},
    })
    assert preview.status_code == 200, preview.text
    assert preview.json()["issues"] == []

    applied = await client.post(f"{API}/tasks/T-TPL/workflow/from-template",
                                headers=human_headers(), json={
        "template_id": tid, "version": 1,
        "meeple_role_binding": {"executor": "developer"},
    })
    assert applied.status_code == 200, applied.text
    wf = applied.json()["workflow"]
    assert wf["template_id"] == tid
    assert wf["template_version"] == 1
    assert wf["steps"][0]["role_slug"] == "developer"
    assert wf["execution_no"] == 1

    # 运行中的 workflow 不允许被中途替换；human 必须显式确认重新执行。
    blocked = await client.post(f"{API}/tasks/T-TPL/workflow/from-template",
                                headers=human_headers(), json={
        "template_id": tid, "version": 1,
        "meeple_role_binding": {"executor": "developer"},
    })
    assert blocked.status_code == 409, blocked.text
    assert "workflow replacement is not allowed" in blocked.text

    restarted = await client.post(f"{API}/tasks/T-TPL/workflow/from-template",
                                  headers=human_headers(), json={
        "template_id": tid, "version": 1,
        "meeple_role_binding": {"executor": "developer"},
        "restart_running": True,
        "restart_reason": "重新执行测试",
    })
    assert restarted.status_code == 200, restarted.text
    new_wf = restarted.json()["workflow"]
    assert new_wf["execution_no"] == 2
    assert new_wf["previous_workflow_id"] == wf["id"]
    old_wf = await client.get(f"{API}/workflows/{wf['id']}", headers=human_headers())
    assert old_wf.json()["status"] == "terminated"
    assert old_wf.json()["steps"][0]["status"] == "skipped"
    history = await client.get(f"{API}/tasks/T-TPL/workflows", headers=human_headers())
    assert [x["execution_no"] for x in history.json()] == [2, 1]
    assert history.json()[1]["status"] == "terminated"

    version = await client.get(f"{API}/workflow-templates/{tid}/versions/1",
                               headers=human_headers())
    assert version.status_code == 200, version.text
    assert version.json()["state"] == "published"

    rolled = await client.post(f"{API}/workflow-templates/{tid}/rollback",
                               headers=human_headers(), json={"version": 1})
    assert rolled.status_code == 200, rolled.text
    assert rolled.json()["draft_version"] == 2


@pytest.mark.asyncio
async def test_template_apply_enforces_brief_coverage(client, seeded, app):
    template = await _published_template(client)
    tid = template["id"]
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "UPDATE tasks SET clarification_status='confirmed', intent_brief_json=? "
            "WHERE id='T-TPL'",
            (json.dumps({
                "goal": "g", "true_intent": "t",
                "acceptance": ["模板未覆盖的验收"],
            }),))
        conn.commit()
    finally:
        conn.close()

    payload = {"template_id": tid, "version": 1,
               "meeple_role_binding": {"executor": "developer"}}
    blocked = await client.post(f"{API}/tasks/T-TPL/workflow/from-template",
                                headers=human_headers(), json=payload)
    assert blocked.status_code == 409, blocked.text
    assert "brief coverage" in blocked.text

    # 草案模式下的明确知会也必须生效，而不是被 create_draft 再次拦截。
    draft = await client.post(
        f"{API}/tasks/T-TPL/workflow/from-template", headers=human_headers(),
        json={**payload, "mode": "draft", "acknowledge_uncovered": True})
    assert draft.status_code == 200, draft.text

    applied = await client.post(
        f"{API}/tasks/T-TPL/workflow/from-template", headers=human_headers(),
        json={**payload, "acknowledge_uncovered": True,
              "reject_pending_drafts": True})
    assert applied.status_code == 200, applied.text


@pytest.mark.asyncio
async def test_meeple_bound_role_is_used_when_mapping_missing(client, seeded):
    await client.post(f"{API}/tasks", json=task_payload(
        id="T-BOUND", assignees=["developer"]), headers=auth_headers())
    definition = {
        "schema_version": 1,
        "role_slots": [{
            "key": "role_tester", "label": "测试工程师", "role": "tester",
            "bound_role": "developer",
        }],
        "steps": [{
            "id": "S1", "title": "执行测试", "role_slot": "role_tester",
            "depends_on": [],
        }],
    }
    created = await client.post(f"{API}/workflow-templates", headers=human_headers(), json={
        "name": "绑定角色模板", "definition": definition, "use_mode": "manual",
    })
    tid = created.json()["id"]
    assert (await client.put(f"{API}/workflow-templates/{tid}/draft", headers=human_headers(),
                             json={"definition": definition, "layout": {}, "name": "绑定角色模板",
                                   "description": "", "use_mode": "manual",
                                   "base_revision": 1})).status_code == 200
    assert (await client.post(f"{API}/workflow-templates/{tid}/publish",
                              headers=human_headers(), json={})).status_code == 200
    applied = await client.post(f"{API}/tasks/T-BOUND/workflow/from-template",
                                headers=human_headers(), json={
        "template_id": tid, "version": 1, "meeple_role_binding": {},
    })
    assert applied.status_code == 200, applied.text
    wf = applied.json()["workflow"]
    assert wf["steps"][0]["role_slug"] == "developer"


@pytest.mark.asyncio
async def test_draft_apply_with_pending_draft_does_not_mutate_assignees(client, seeded):
    """已有待审草案时，模板草案模式必须失败且不改任务花名册。"""
    template = await _published_template(client)
    pending = await client.post(f"{API}/board/drafts", headers=auth_headers("pm"), json={
        "goal": "已有草案", "source_task": "T-TPL", "kind": "workflow",
        "tree": {"steps": [{"id": "S1", "title": "旧草案", "role": "developer"}]},
    })
    assert pending.status_code == 201, pending.text

    r = await client.post(f"{API}/tasks/T-TPL/workflow/from-template",
                          headers=human_headers(), json={
        "template_id": template["id"], "version": 1,
        "meeple_role_binding": {"executor": "tester"}, "mode": "draft",
        "acknowledge_uncovered": True,
    })
    assert r.status_code == 409, r.text

    task = (await client.get(f"{API}/tasks/T-TPL", headers=human_headers())).json()
    assert "tester" not in (task.get("assignees") or [])


@pytest.mark.asyncio
async def test_running_workflow_draft_requires_restart(client, seeded):
    await client.post(f"{API}/tasks", json=task_payload(
        id="T-BRD", assignees=["developer"]), headers=auth_headers())

    def tree(title: str) -> dict:
        return {"steps": [{"id": "S1", "title": title, "role": "developer"}]}

    first = await client.post(f"{API}/board/drafts", headers=auth_headers("pm"), json={
        "goal": "第一版", "source_task": "T-BRD", "kind": "workflow", "tree": tree("first")})
    approved = await client.post(f"{API}/board/drafts/approve", headers=human_headers(),
                                 json={"draft_ids": [first.json()["id"]]})
    assert approved.status_code == 200, approved.text
    first_wf = (await client.get(f"{API}/tasks/T-BRD/workflow", headers=auth_headers())).json()

    second = await client.post(f"{API}/board/drafts", headers=auth_headers("pm"), json={
        "goal": "第二版", "source_task": "T-BRD", "kind": "workflow", "tree": tree("second")})
    blocked = await client.post(f"{API}/board/drafts/approve", headers=human_headers(),
                                json={"draft_ids": [second.json()["id"]]})
    assert blocked.status_code == 409, blocked.text
    restarted = await client.post(f"{API}/board/drafts/approve", headers=human_headers(),
                                  json={"draft_ids": [second.json()["id"]],
                                        "restart_running": True,
                                        "restart_reason": "需求变化"})
    assert restarted.status_code == 200, restarted.text
    new_wf = (await client.get(f"{API}/tasks/T-BRD/workflow", headers=auth_headers())).json()
    assert new_wf["execution_no"] == 2
    assert new_wf["previous_workflow_id"] == first_wf["id"]
    old = await client.get(f"{API}/workflows/{first_wf['id']}", headers=human_headers())
    assert old.json()["status"] == "terminated"


@pytest.mark.asyncio
async def test_import_workflow_keeps_loop_and_slots(client, seeded):
    await _published_template(client)
    # Create a workflow from a draft with a plan_slices + loop.
    tree = {
        "steps": [
            {"id": "P1", "title": "切片计划", "role": "developer",
             "kind": "plan_slices", "depends_on": []},
        ],
        "loop": {
            "from": "P1",
            "execute": {"role": "developer", "title": "执行", "subagent_hint": False},
            "verify": {"role": "tester", "title": "验证", "subagent_hint": False},
            "fix": {"role": "developer", "title": "修复", "subagent_hint": False},
            "verify2": {"role": "tester", "title": "复验", "subagent_hint": False},
            "decide": {"role": "pm", "title": "决策", "max_rework": 2,
                       "subagent_hint": False},
        },
    }
    await client.post(f"{API}/tasks", json=task_payload(
        id="T-IMP", assignees=["developer", "tester", "pm"]), headers=auth_headers())
    draft = await client.post(f"{API}/board/drafts", headers=auth_headers("pm"), json={
        "goal": "导入", "source_task": "T-IMP", "kind": "workflow", "tree": tree})
    assert draft.status_code == 201, draft.text
    await client.post(f"{API}/board/drafts/approve", headers=human_headers(),
                      json={"draft_ids": [draft.json()["id"]]})
    wf = (await client.get(f"{API}/tasks/T-IMP/workflow", headers=auth_headers())).json()

    imported = await client.post(f"{API}/workflow-templates/import", headers=human_headers(),
                                 json={"source_kind": "workflow", "source_id": wf["id"],
                                       "name": "导入模板"})
    assert imported.status_code == 201, imported.text
    definition = imported.json()["draft"]["definition"]
    # #274：导入改为 canonical concrete -> v2 模板，不再降级成 v1 role_slots。
    assert imported.json()["draft"]["validation"] == []
    assert definition["schema_version"] == 2
    assert "role_slots" not in definition
    slots = {slot["meeple_key"]: slot for slot in definition["meeple_slots"]}
    assert {slot["default_role"] for slot in slots.values()} >= {
        "developer", "tester", "pm"}
    steps = {step["step_id"]: step for step in definition["steps"]}
    assert steps["P1"]["kind"] == "split_plan"
    loop_step = next(step for step in definition["steps"]
                     if step["kind"] == "loop")
    assert loop_step["split_plan_producer_step_id"] == "P1"
    assert [item["logical_step_id"] for item in loop_step["loop"]["body"]] == [
        "execute", "verify", "fix", "verify2", "decide"]
    assert all("meeple_slot" in item for item in loop_step["loop"]["body"])
    assert all("role_slot" not in step for step in definition["steps"])


@pytest.mark.asyncio
async def test_import_pending_draft_converts_to_v2_and_keeps_draft_read_only(
        client, seeded):
    for slug in ("picky-pm", "web-game-developer", "web-game-designer",
                 "report-collector"):
        await client.post(f"{API}/roles", json=role_payload(slug), headers=auth_headers())
    await client.post(f"{API}/tasks", json=task_payload(
        id="T-CONV", assignees=["picky-pm", "web-game-developer"]),
        headers=auth_headers())
    tree = {
        "steps": [
            {"id": "S1", "kind": "plan_slices", "role": "picky-pm",
             "title": "项目盘点与切片计划"},
            {"id": "S2", "title": "逐切片独立复审与复现",
             "role": "web-game-developer", "depends_on": ["S1"],
             "loop": {
                 "kind": "delivery", "cycles": {"from_step": "S1"},
                 "body": [
                     {"id": "audit", "role": "web-game-developer",
                      "title": "独立审查与发现记录",
                      "entry": ["拿到切片清单"],
                      "acceptance": ["每个切片都有审查记录"]},
                     {"id": "verify", "role": "web-game-designer",
                      "title": "独立复现与误报校验", "depends_on": ["audit"]},
                     {"id": "decide", "role": "picky-pm",
                      "title": "切片结论决策", "depends_on": ["verify"]},
                 ]}},
            {"id": "S3", "role": "web-game-developer",
             "title": "全量发现清单冻结", "depends_on": ["S2"]},
            {"id": "S4", "role": "report-collector",
             "title": "交叉对比与第二意见报告", "depends_on": ["S3"]},
            {"id": "S5", "kind": "decision", "role": "picky-pm",
             "title": "报告质量与放行复核", "depends_on": ["S4"],
             "on_reject": ["S4"], "max_rework": 2},
        ],
    }
    draft = await client.post(f"{API}/board/drafts", headers=auth_headers("pm"), json={
        "goal": "转换导入", "source_task": "T-CONV", "kind": "workflow",
        "tree": tree})
    assert draft.status_code == 201, draft.text
    did = draft.json()["id"]

    imported = await client.post(
        f"{API}/workflow-templates/import", headers=human_headers(),
        json={"source_kind": "draft", "source_id": did, "name": "草案 v2"})
    assert imported.status_code == 201, imported.text
    definition = imported.json()["draft"]["definition"]
    assert definition["schema_version"] == 2
    assert imported.json()["draft"]["validation"] == []
    steps = {step["step_id"]: step for step in definition["steps"]}
    assert steps["S1"]["kind"] == "split_plan"
    assert steps["S2"]["kind"] == "loop"
    assert steps["S2"]["split_plan_producer_step_id"] == "S1"
    assert [item["logical_step_id"] for item in steps["S2"]["loop"]["body"]] == [
        "audit", "verify", "decide"]
    assert steps["S5"]["kind"] == "decision"
    assert steps["S5"]["depends_on"] == ["S4"]
    assert steps["S5"]["on_reject"] == ["S4"]

    # 单向复制：待审草案保持原样，不被转换改写。
    unchanged = await client.get(f"{API}/board/drafts/{did}",
                                 headers=human_headers())
    assert unchanged.status_code == 200, unchanged.text
    assert '"id": "decide"' in unchanged.json()["tree_json"]
    assert '"from_step": "S1"' in unchanged.json()["tree_json"]


@pytest.mark.asyncio
async def test_pending_workflow_draft_can_be_edited_by_human(client, seeded):
    await client.post(f"{API}/tasks", json=task_payload(
        id="T-DRAFT", assignees=["developer"]), headers=auth_headers())
    tree = {"steps": [{"id": "S1", "title": "原计划", "role": "developer"}]}
    draft = await client.post(f"{API}/board/drafts", headers=auth_headers("pm"), json={
        "goal": "草案", "source_task": "T-DRAFT", "kind": "workflow", "tree": tree})
    did = draft.json()["id"]
    updated = await client.patch(f"{API}/board/drafts/{did}", headers=human_headers(), json={
        "tree": {"steps": [{"id": "S1", "title": "人工修改", "role": "developer"}]}})
    assert updated.status_code == 200, updated.text
    assert updated.json()["status"] == "pending"
    assert "人工修改" in updated.json()["tree_json"]


@pytest.mark.asyncio
async def test_template_mutations_require_human(client, seeded):
    r = await client.post(f"{API}/workflow-templates", headers=auth_headers("pm"),
                          json={"name": "agent 模板"})
    assert r.status_code == 403


def template_v2_definition() -> dict:
    """v2 模板：切片计划 + 交付循环（Meeple/Logical Step，无 Role/cycle）。"""
    return {
        "schema_version": 2,
        "meeple_slots": [
            {"meeple_key": "meeple_impl", "label": "实现者"},
            {"meeple_key": "meeple_verify", "label": "验证者"},
        ],
        "steps": [
            {"step_id": "S1", "kind": "split_plan", "title": "切片计划",
             "meeple_slot": "meeple_impl", "entry": [], "acceptance": []},
            {"step_id": "S2", "kind": "loop", "title": "交付",
             "split_plan_producer_step_id": "S1", "depends_on": ["S1"],
             "loop": {
                 "loop_key": "L1", "loop_kind": "delivery",
                 "body": [
                     {"logical_step_id": "L1_impl", "title": "实现",
                      "meeple_slot": "meeple_impl", "entry": ["计划已确认"],
                      "acceptance": ["实现完成"]},
                     {"logical_step_id": "L1_verify", "title": "验证",
                      "meeple_slot": "meeple_verify", "depends_on": ["L1_impl"],
                      "entry": ["实现完成"], "acceptance": ["验证通过"]},
                 ],
             }},
        ],
    }


@pytest.mark.asyncio
async def test_v2_template_publish_apply_rollback(client, seeded):
    """#228: v2 模板端到端创建/发布/套用/回滚，且不暴露 Role/cycle。"""
    r = await client.post(f"{API}/workflow-templates", headers=human_headers(), json={
        "name": "v2 模板", "definition": template_v2_definition(), "use_mode": "both",
    })
    assert r.status_code == 201, r.text
    tid = r.json()["id"]
    draft = r.json()["draft"]
    assert draft["definition"]["schema_version"] == 2
    assert "role_slots" not in draft["definition"]
    assert "cycle" not in json.dumps(draft["definition"])
    assert draft["validation"] == []

    published = await client.post(f"{API}/workflow-templates/{tid}/publish",
                                  headers=human_headers(), json={})
    assert published.status_code == 200, published.text
    assert published.json()["published_version"] == 1

    mapping = {"meeple_impl": "developer", "meeple_verify": "tester"}
    preview = await client.post(f"{API}/workflow-templates/{tid}/preview-apply",
                                headers=human_headers(), json={
        "task_id": "T-TPL", "version": 1, "meeple_role_binding": mapping,
    })
    assert preview.status_code == 200, preview.text
    assert preview.json()["issues"] == []
    compiled = preview.json()["definition"]
    assert "role_slots" not in compiled
    assert compiled["steps"][1]["loop"]["cycles"] == {"from_step": "S1"}

    applied = await client.post(f"{API}/tasks/T-TPL/workflow/from-template",
                                headers=human_headers(), json={
        "template_id": tid, "version": 1, "meeple_role_binding": mapping,
    })
    assert applied.status_code == 200, applied.text
    wf = applied.json()["workflow"]
    assert [step["step_id"] for step in wf["steps"]] == ["S1", "S2"]
    assert wf["steps"][0]["role_slug"] == "developer"
    contract = await client.get(
        f"{API}/workflows/{wf['id']}/contract", headers=auth_headers())
    assert contract.status_code == 200, contract.text
    assert contract.json()["meeple_role_binding"] == mapping

    rolled = await client.post(f"{API}/workflow-templates/{tid}/rollback",
                               headers=human_headers(), json={"version": 1})
    assert rolled.status_code == 200, rolled.text
    assert rolled.json()["draft_version"] == 2
    assert rolled.json()["draft"]["definition"]["schema_version"] == 2


@pytest.mark.asyncio
async def test_migrate_v1_template_to_v2_keeps_published(client):
    template = await _published_template(client)
    tid = template["id"]

    listed = await client.get(f"{API}/workflow-templates",
                              headers=human_headers())
    assert listed.status_code == 200, listed.text
    item = next(row for row in listed.json() if row["id"] == tid)
    assert item["legacy"] is True
    assert item["schema_version"] == 1

    migrated = await client.post(
        f"{API}/workflow-templates/{tid}/migrate-v2",
        headers=human_headers(), json={})
    assert migrated.status_code == 200, migrated.text
    body = migrated.json()
    assert body["draft"]["definition"]["schema_version"] == 2
    assert isinstance(body["migration_warnings"], list)

    reloaded = await client.get(f"{API}/workflow-templates/{tid}",
                                headers=human_headers())
    assert reloaded.status_code == 200, reloaded.text
    reloaded_body = reloaded.json()
    assert reloaded_body["published_version"] == 1
    assert reloaded_body["published"]["definition"]["schema_version"] == 1
    assert reloaded_body["draft"]["definition"]["schema_version"] == 2

    listed = await client.get(f"{API}/workflow-templates",
                              headers=human_headers())
    item = next(row for row in listed.json() if row["id"] == tid)
    assert item["legacy"] is False
    assert item["schema_version"] == 2

    again = await client.post(
        f"{API}/workflow-templates/{tid}/migrate-v2",
        headers=human_headers(), json={})
    assert again.status_code == 409, again.text

