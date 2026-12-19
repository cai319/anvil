"""交付 loop 规划启发式（issue #29）。

Cindy 对需要迭代的交付 step 规划 loop：cycles = sub-issues / task-split artifact，
每个 cycle 的 body 含实现 + 验证 + 决策，测试在 slice 内立即完成；验证跨
sub-module 时把 verify step 再规划成嵌套 loop；可选的后置集成 loop 依赖交付
loop。服务端拒绝「平级全局 dev/test loop」与空 body/cycles，并保持 flat /
静态 slices / plan_slices+loop 兼容。

本文件只走公开接缝：workflow 服务创建 + planner 草案校验 + HTTP 读模型。
"""
from __future__ import annotations

import copy

import pytest

pytest.importorskip("anvil.main")

from anvil.db import open_conn  # noqa: E402
from anvil.services import board as board_service  # noqa: E402
from anvil.services import clarification  # noqa: E402
from anvil.services import workflow as wf_service  # noqa: E402
from anvil.util import ConflictError  # noqa: E402
from tests.conftest import (  # noqa: E402
    auth_headers, role_payload, runtime_payload, task_payload,
)

from functools import partial
from tests.api.conftest import create_workflow as _create_workflow, seed_runtime_roles, list_slices as _slices
_seed = partial(seed_runtime_roles, slugs=("developer", "tester", "pm"))

# 反模式：两个平级 loop 把同一批 cycle 的实现与验证拆成全局 dev/test loop。
SIBLING_GLOBAL_LOOPS = {
    "steps": [
        {
            "id": "deliver_all",
            "title": "全局实现",
            "loop": {
                "cycles": ["sub-1", "sub-2"],
                "body": [
                    {"id": "implement", "title": "实现", "role": "developer"},
                ],
            },
        },
        {
            "id": "verify_all",
            "title": "全局验证",
            "loop": {
                "cycles": ["sub-1", "sub-2"],
                "body": [
                    {"id": "test", "title": "验证", "role": "tester"},
                ],
            },
        },
    ]
}

# 正确形态：一个交付 loop，每个 cycle 内实现 → 验证 → 决策。
DELIVERY_LOOP = {
    "steps": [
        {
            "id": "deliver",
            "title": "交付循环",
            "loop": {
                "cycles": ["sub-1", "sub-2"],
                "body": [
                    {"id": "implement", "title": "实现", "role": "developer"},
                    {
                        "id": "verify",
                        "title": "验证",
                        "role": "tester",
                        "depends_on": ["implement"],
                    },
                    {
                        "id": "decide",
                        "title": "切片决策",
                        "role": "pm",
                        "kind": "decision",
                        "depends_on": ["verify"],
                        "on_reject": ["implement"],
                    },
                ],
            },
        }
    ]
}


async def _task(client, tid: str) -> None:
    r = await client.post("/api/v1/tasks", json=task_payload(id=tid),
                          headers=auth_headers())
    assert r.status_code in (200, 201), r.text


async def test_sibling_dev_and_test_global_loops_are_rejected(client, app):
    await _seed(client)
    await _task(client, "T-PLAN-SIBLING")
    with pytest.raises(ConflictError) as exc:
        _create_workflow(app, "T-PLAN-SIBLING", SIBLING_GLOBAL_LOOPS)
    message = str(exc.value)
    # 错误必须指出反模式与可执行的修正方式。
    assert "sibling" in message
    assert "same cycles" in message
    assert "delivery loop" in message
    assert "verify/test" in message
    assert "deliver_all" in message and "verify_all" in message


async def test_from_step_sibling_dev_and_test_loops_are_rejected(client, app):
    """from_step 消费者也必须参与同一 producer 的平级 dev/test loop 守卫。"""
    await _seed(client)
    await _task(client, "T-PLAN-FROM-STEP")
    definition = {
        "steps": [
            {"id": "P1", "title": "切片计划", "role": "pm",
             "kind": "plan_slices", "acceptance": ["切片清单"]},
            {"id": "deliver_all", "title": "全局实现", "depends_on": ["P1"],
             "loop": {"cycles": {"from_step": "P1"},
                      "body": [{"id": "implement", "title": "实现",
                                "role": "developer"}]}},
            {"id": "verify_all", "title": "全局验证", "depends_on": ["P1"],
             "loop": {"cycles": {"from_step": "P1"},
                      "body": [{"id": "test", "title": "验证",
                                "role": "tester"}]}},
        ]
    }
    with pytest.raises(ConflictError) as exc:
        _create_workflow(app, "T-PLAN-FROM-STEP", definition)
    assert "sibling" in str(exc.value)
    assert "deliver_all" in str(exc.value) and "verify_all" in str(exc.value)


async def test_delivery_loop_with_implement_verify_decide_is_accepted(client, app):
    """多 sub-issue 交付：每个 cycle 内实现 → 验证 → 决策。"""
    await _seed(client)
    await _task(client, "T-PLAN-DELIVERY")
    wf = _create_workflow(app, "T-PLAN-DELIVERY", DELIVERY_LOOP)

    body = await _slices(client, wf["id"])
    assert [c["cycle_key"] for c in body["cycles"]] == ["sub-1", "sub-2"]
    assert [s["step_id"] for s in body["slices"]] == [
        "deliver.sub-1.implement", "deliver.sub-1.verify", "deliver.sub-1.decide",
        "deliver.sub-2.implement", "deliver.sub-2.verify", "deliver.sub-2.decide",
    ]
    assert body["loops"][0]["cycles"] == ["sub-1", "sub-2"]
    assert body["loops"][0]["body"] == ["implement", "verify", "decide"]
    # 每个 cycle 的 body 都含实现 + 验证 + 决策，测试不等到全部实现完成。
    for cycle in body["cycles"]:
        assert cycle["slice_count"] == 3

    r = await client.get(f"/api/v1/workflows/{wf['id']}", headers=auth_headers())
    assert r.status_code == 200, r.text
    by_step = {s["step_id"]: s for s in r.json()["steps"]}
    assert by_step["deliver.sub-1.decide"]["kind"] == "decision"
    assert by_step["deliver.sub-2.decide"]["kind"] == "decision"


async def test_nested_verification_loop_under_verify_step_is_accepted(client, app):
    """验证跨 sub-module 时，verify step 自身是嵌套 loop。"""
    await _seed(client)
    await _task(client, "T-PLAN-NESTED-VERIFY")
    definition = {"steps": [{
        "id": "deliver",
        "title": "交付循环",
        "loop": {
            "cycles": ["sub-1"],
            "body": [
                {"id": "implement", "title": "实现", "role": "developer"},
                {
                    "id": "verify",
                    "title": "验证",
                    "role": "tester",
                    "depends_on": ["implement"],
                    "loop": {
                        "cycles": ["module-a", "module-b"],
                        "body": [
                            {"id": "check", "title": "子模块检查",
                             "role": "tester"},
                        ],
                    },
                },
            ],
        },
    }]}
    wf = _create_workflow(app, "T-PLAN-NESTED-VERIFY", definition)
    body = await _slices(client, wf["id"])
    assert [s["step_id"] for s in body["slices"]] == [
        "deliver.sub-1.implement",
        "deliver.sub-1.verify.module-a.check",
        "deliver.sub-1.verify.module-b.check",
    ]
    loops = {loop["loop_item_id"]: loop for loop in body["loops"]}
    assert loops["deliver.sub-1.verify"]["parent_loop_item_id"] == "deliver"


async def test_integration_loop_depending_on_delivery_loop_is_accepted(client, app):
    """交付完成后可选后置集成 loop，依赖交付 loop；不同 cycle 域不误判。"""
    await _seed(client)
    await _task(client, "T-PLAN-INTEGRATION")
    definition = {"steps": [
        {
            "id": "deliver",
            "title": "交付循环",
            "loop": {
                "cycles": ["sub-1", "sub-2"],
                "body": [
                    {"id": "implement", "title": "实现", "role": "developer"},
                    {"id": "verify", "title": "验证", "role": "tester",
                     "depends_on": ["implement"]},
                ],
            },
        },
        {
            "id": "integrate",
            "title": "集成循环",
            "depends_on": ["deliver"],
            "loop": {
                "cycles": ["release"],
                "body": [
                    {"id": "run", "title": "集成验证", "role": "pm"},
                ],
            },
        },
    ]}
    wf = _create_workflow(app, "T-PLAN-INTEGRATION", definition)
    body = await _slices(client, wf["id"])
    loops = {loop["loop_item_id"]: loop for loop in body["loops"]}
    assert set(loops) == {"deliver", "integrate"}
    r = await client.get(f"/api/v1/workflows/{wf['id']}", headers=auth_headers())
    assert r.status_code == 200, r.text
    by_step = {s["step_id"]: s for s in r.json()["steps"]}
    assert by_step["integrate"]["depends_on"] == ["deliver"]


async def test_empty_loop_body_is_rejected_with_clear_error(client, app):
    await _seed(client)
    await _task(client, "T-PLAN-EMPTY-BODY")
    bad = {"steps": [{
        "id": "deliver",
        "title": "空 body",
        "loop": {"cycles": ["sub-1"], "body": []},
    }]}
    with pytest.raises(ConflictError, match="body must be a non-empty"):
        _create_workflow(app, "T-PLAN-EMPTY-BODY", bad)


async def test_planner_draft_validates_delivery_loop_with_loop_shape(client, app):
    """plan_shape=loop 允许 step-level loop，但反模式仍被规划校验拒绝。"""
    await _seed(client)
    await _task(client, "T-PLAN-DRAFT")
    conn = open_conn(app.state.db_path)
    try:
        clarification.start(conn, "T-PLAN-DRAFT")
        clarification.save_draft(conn, "T-PLAN-DRAFT", {
            "goal": "按子 issue 分批交付",
            "true_intent": "每个子 issue 独立实现并验证",
            "non_goals": [],
            "constraints": [],
            "acceptance": ["每个子 issue 有实现与验证"],
            "assumptions": [],
            "open_questions": [],
            "weight": "standard",
            "weight_rationale": "常规交付",
            "plan_shape": "loop",
            "plan_shape_rationale": "需要按子 issue 迭代",
            "risks": [],
        }, actor="cindy")
        clarification.confirm(conn, "T-PLAN-DRAFT", actor="human")

        sibling = copy.deepcopy(SIBLING_GLOBAL_LOOPS)
        sibling["steps"].append({
            "id": "final", "title": "最终裁决", "role": "pm",
            "kind": "decision", "verifier_role": "tester",
            "depends_on": ["deliver_all", "verify_all"],
        })
        with pytest.raises(ConflictError, match="sibling"):
            board_service.create_draft(
                conn, "非法全局 dev/test loop",
                {**sibling, "deferred": [{
                    "acceptance": "每个子 issue 有实现与验证",
                    "reason": "本用例只验证平级全局 loop 反模式",
                }]},
                created_by="human", source_task="T-PLAN-DRAFT",
                kind="workflow")

        delivery = copy.deepcopy(DELIVERY_LOOP)
        delivery["steps"][0]["loop"]["body"][1]["acceptance"] = [
            "每个子 issue 有实现与验证"]
        # 任务级验收必须落在循环后的静态 decision，而不是只挂在 loop body。
        delivery["steps"].append({
            "id": "final", "title": "最终裁决", "role": "pm",
            "kind": "decision", "verifier_role": "tester",
            "depends_on": ["deliver"],
            "on_reject": ["deliver"],
            "acceptance": ["每个子 issue 有实现与验证"],
        })
        draft = board_service.create_draft(
            conn, "交付 loop", delivery,
            created_by="human", source_task="T-PLAN-DRAFT",
            kind="workflow")
        assert draft["tree"]["steps"][0]["id"] == "deliver"
        assert draft["tree"]["steps"][0]["loop"]["body"][-1]["id"] == "decide"
        assert draft["tree"]["steps"][-1]["id"] == "final"
    finally:
        conn.close()
