"""Spec #51：Brief → workflow 的入口/出口准则与草案层覆盖门禁。

覆盖：
- 静态步骤的 entry 渲染为指令前置块；
- loop 阶段 entry/acceptance 合并进生成切片，切片 entry 只增不减；
- 草案层覆盖门禁（静态步骤 / loop 阶段 / deferred / 无简报 no-op）；
- plan gate 把 workflow 层出口准则计入覆盖来源；
- 提示词与 _brief_block 的语义要求。
"""
from __future__ import annotations

import json

import pytest

from anvil.db import connect
from anvil.graph import render
from anvil.services import board
from anvil.services import planning
from anvil.services import reviews
from anvil.services import roles
from anvil.services import templates
from anvil.services import workflow as wf_service
from anvil.util import ConflictError, new_id, now_iso

from tests.conftest import seed_task_row as _task


LOOP = {
    "from": "P1",
    "execute": {
        "role": "auditor",
        "entry": ["盘点范围已确认"],
        "acceptance": ["执行产出可复核"],
    },
    "verify": {"role": "reviewer", "entry": ["执行已提交并附证据"]},
    "fix": {"role": "developer"},
    "verify2": {"role": "reviewer"},
    "decide": {"role": "lead", "entry": ["验证结论已产出"]},
}

WF = {
    "steps": [
        {"id": "P1", "title": "切片计划", "role": "lead", "kind": "plan_slices",
         "gate": True, "entry": ["任务简报已确认"],
         "acceptance": ["切片范围可执行"]},
        {"id": "F1", "title": "最终报告", "role": "lead", "depends_on": ["P1"],
         "entry": ["全部切片决策通过"], "acceptance": ["报告已发布"]},
    ],
    "loop": LOOP,
}


def _brief(conn, acceptance, *, deferred=None, tid: str = "T1",
           plan_shape: str = "auto") -> None:
    brief = {
        "goal": "g",
        "true_intent": "t",
        "acceptance": list(acceptance),
        "non_goals": [],
        "weight": "standard",
        "plan_shape": plan_shape,
    }
    conn.execute(
        "UPDATE tasks SET clarification_status='confirmed', intent_brief_json=? "
        "WHERE id=?", (json.dumps(brief), tid))
    conn.commit()


def _by_id(wf):
    return {s["step_id"]: s for s in wf["steps"]}


def _advance(conn, wf):
    def starter(role, task_id, prompt, step):
        return {"id": f"r-{step['step_id']}"}

    wf_service.advance(conn, wf["id"], starter=starter)


def _start(conn):
    wf = wf_service.create_workflow(conn, "T1", WF)
    _advance(conn, wf)
    return wf


def _draft(conn, tree):
    return board.create_draft(
        conn, goal="g", tree=tree, created_by="human",
        source_task="T1", kind="workflow")


def _insert_pending_draft(conn, tree, *, created_by: str = "agent:cindy") -> str:
    did = new_id()
    conn.execute(
        "INSERT INTO board_drafts (id, goal, tree_json, status, created_by, "
        "created_at, source_task, kind) VALUES (?,?,?,?,?,?,?,?)",
        (did, "g", json.dumps(tree), "pending", created_by, now_iso(), "T1",
         "workflow"))
    conn.commit()
    return did


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "criteria.db"))
    for slug in ("dev", "qa", "lead", "pm", "auditor", "reviewer",
                 "developer", "tester"):
        roles.create(c, slug=slug, display_name=slug, definition={})
    return c


# ---- 入口准则渲染与切片继承 ------------------------------------------------


def test_static_step_entry_rendered_into_instructions(conn):
    _task(conn)
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [{
            "id": "S1", "title": "实现", "role": "dev",
            "entry": ["基线测试为绿"], "acceptance": ["实现完成"],
        }],
    })
    step = wf["steps"][0]
    assert "## 入口准则" in step["instructions"]
    assert "基线测试为绿" in step["instructions"]
    assert "实现完成" not in step["instructions"]


def test_invalid_entry_shape_rejected(conn):
    _task(conn)
    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", {
            "steps": [{
                "id": "S1", "title": "实现", "role": "dev",
                "entry": {"bad": 1},
            }],
        })
    assert "entry must be" in str(exc.value)


def test_step_level_loop_body_entry_inherited(conn):
    _task(conn)
    for slug in ("developer", "tester", "pm"):
        roles.create(conn, slug=slug, display_name=slug, definition={})
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [{
            "id": "deliver", "title": "交付",
            "loop": {
                "cycles": ["c1"],
                "body": [
                    {"id": "implement", "title": "实现", "role": "developer",
                     "entry": ["设计已确认"], "acceptance": ["实现完成"]},
                    {"id": "verify", "title": "验证", "role": "tester",
                     "entry": ["实现已提交"], "depends_on": ["implement"]},
                    {"id": "decide", "title": "决策", "role": "pm",
                     "kind": "decision", "depends_on": ["verify"],
                     "on_reject": ["implement"]},
                ],
            },
        }],
    })
    by_id = _by_id(wf)
    assert "设计已确认" in by_id["deliver.c1.implement"]["instructions"]
    assert "实现已提交" in by_id["deliver.c1.verify"]["instructions"]


def test_loop_phase_and_slice_criteria_merge_into_generated_slices(conn):
    _task(conn)
    wf = _start(conn)
    plan = {"slices": [{
        "id": "auth", "title": "认证",
        "entry": ["依赖迁移完成"],
        "acceptance": ["本片追加验收"],
        "execute_steps": [{
            "id": "static", "title": "静态审计", "entry": "需先迁移",
        }],
    }]}
    wf = wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", plan)
    wf = wf_service.review_step(conn, wf["id"], "P1", True, "计划可执行")
    by_id = _by_id(wf)

    execute = by_id["P1.auth.static"]
    # 模板阶段准则、切片准则与切片执行步骤准则都进入首个执行步骤，只增不减。
    assert "盘点范围已确认" in execute["instructions"]
    assert "依赖迁移完成" in execute["instructions"]
    assert "需先迁移" in execute["instructions"]
    assert "执行产出可复核" in execute["acceptance"]
    assert "本片追加验收" in execute["acceptance"]

    verify = by_id["P1.auth.verify"]
    assert "执行已提交并附证据" in verify["instructions"]
    assert "本切片「认证」验收标准已逐条核对并给出结论" in verify["acceptance"]

    decide = by_id["P1.auth.decide"]
    assert "验证结论已产出" in decide["instructions"]
    assert "本片追加验收" in decide["acceptance"]


def test_static_slices_cover_brief_with_execute_steps(conn):
    _task(conn)
    _brief(conn, ["登录可用"])
    draft = _draft(conn, {"slices": [{
        "id": "A", "title": "认证",
        "execute_role": "dev", "verify_role": "qa", "decision_role": "pm",
        "acceptance": ["登录可用"],
        "execute_steps": [{"title": "实现登录"}],
    }]})
    assert draft["status"] == "pending"


def test_static_slices_brief_refs_cover_brief(conn):
    _task(conn)
    _brief(conn, ["登录可用"])
    draft = _draft(conn, {"slices": [{
        "id": "A", "title": "认证",
        "execute_role": "dev", "verify_role": "qa", "decision_role": "pm",
        "acceptance": ["实现登录"],
        "brief_refs": ["1"],
        "execute_steps": [{"title": "实现登录"}],
    }]})
    assert draft["status"] == "pending"


def test_static_slice_entry_string_normalized(conn):
    _task(conn)
    wf = wf_service.create_workflow(conn, "T1", {"slices": [{
        "id": "A", "title": "认证",
        "execute_role": "dev", "verify_role": "qa", "decision_role": "pm",
        "scope": {"entry": "基线测试为绿"},
        "execute_steps": [{"title": "实现", "entry": "设计已确认"}],
    }]})
    by_id = _by_id(wf)
    assert "基线测试为绿" in by_id["A.scope"]["instructions"]
    assert "设计已确认" in by_id["A.execute"]["instructions"]


# ---- 草案层覆盖门禁 --------------------------------------------------------


def test_draft_coverage_by_static_steps(conn):
    _task(conn)
    _brief(conn, ["登录可用", "审计报告发布"])
    # D11 要求任务级验收落在静态 verify/decide 节点；实现步骤仍各自声明验收。
    draft = _draft(conn, {"steps": [
        {"id": "S1", "title": "实现登录", "role": "dev",
         "acceptance": ["登录可用"]},
        {"id": "S2", "title": "发布报告", "role": "lead",
         "depends_on": ["S1"], "acceptance": ["审计报告发布"]},
        {"id": "V1", "title": "独立验证", "role": "qa",
         "verifier_role": "auditor", "depends_on": ["S2"],
         "acceptance": ["登录可用", "审计报告发布"]},
    ]})
    assert draft["status"] == "pending"


def test_draft_coverage_by_loop_phase(conn):
    _task(conn)
    # 顶层 loop 只属于 legacy plan_shape=slices 简报（T21）。
    # 任务级验收由 legacy verify 阶段承接（D11 结构识别）。
    _brief(conn, ["执行产出可复核"], plan_shape="slices")
    loop = {**LOOP, "verify": {"role": "reviewer",
                               "acceptance": ["执行产出可复核"]}}
    tree = {
        "steps": [
            {"id": "P1", "title": "切片计划", "role": "lead",
             "kind": "plan_slices"},
        ],
        "loop": loop,
    }
    draft = _draft(conn, tree)
    assert draft["status"] == "pending"


def test_draft_uncovered_acceptance_rejected(conn):
    _task(conn)
    _brief(conn, ["登录可用"])
    with pytest.raises(ConflictError) as exc:
        _draft(conn, {"steps": [
            {"id": "S1", "title": "实现", "role": "dev",
             "acceptance": ["别的验收"]},
        ]})
    assert "brief coverage" in str(exc.value)
    assert "登录可用" in str(exc.value)


def test_draft_deferred_requires_reason(conn):
    _task(conn)
    _brief(conn, ["登录可用"])
    tree = {
        "steps": [{"id": "S1", "title": "实现", "role": "dev",
                   "acceptance": ["别的验收"]}],
        "deferred": [{"acceptance": "登录可用"}],
    }
    with pytest.raises(ConflictError) as exc:
        _draft(conn, tree)
    assert "without a reason" in str(exc.value)


def test_draft_deferred_with_reason_allowed(conn):
    _task(conn)
    _brief(conn, ["登录可用"])
    draft = _draft(conn, {
        "steps": [{"id": "S1", "title": "实现", "role": "dev",
                   "verifier_role": "qa", "acceptance": ["别的验收"]}],
        "deferred": [{"acceptance": "登录可用", "reason": "由后续任务交付"}],
    })
    assert draft["status"] == "pending"


def test_draft_without_confirmed_brief_is_noop(conn):
    _task(conn)
    draft = _draft(conn, {"steps": [
        {"id": "S1", "title": "实现", "role": "dev",
         "acceptance": ["任意验收"]},
    ]})
    assert draft["status"] == "pending"


def test_update_draft_runs_brief_coverage(conn):
    _task(conn)
    _brief(conn, ["登录可用"])
    draft = _draft(conn, {"steps": [
        {"id": "S1", "title": "实现", "role": "dev", "acceptance": ["实现登录"]},
        {"id": "V1", "title": "独立验证", "role": "qa",
         "verifier_role": "auditor", "depends_on": ["S1"],
         "acceptance": ["登录可用"]},
    ]})
    with pytest.raises(ConflictError) as exc:
        board.update_draft(conn, draft["id"], {"steps": [
            {"id": "S1", "title": "实现", "role": "dev", "acceptance": ["别的"]},
            {"id": "V1", "title": "独立验证", "role": "qa", "depends_on": ["S1"]},
        ]})
    assert "brief coverage" in str(exc.value)


def test_approve_runs_brief_coverage_before_side_effects(conn):
    _task(conn)
    _brief(conn, ["登录可用"])
    did = _insert_pending_draft(conn, {"steps": [
        {"id": "S1", "title": "实现", "role": "dev", "acceptance": ["别的"]},
    ]})
    with pytest.raises(ConflictError) as exc:
        board.approve(conn, [did], by="human")
    assert "brief coverage" in str(exc.value)
    assert board.get_draft(conn, did)["status"] == "pending"
    assert wf_service.get_for_task(conn, "T1") is None


def test_template_import_preserves_entry(conn):
    result = templates.import_definition(
        conn,
        {"steps": [{
            "id": "S1", "title": "实现", "role": "dev",
            "entry": ["基线为绿"], "acceptance": ["完成"],
        }]},
        source_kind="workflow", source_ref={"workflow_id": "W1"},
        name="模板")
    steps = result["draft"]["definition"]["steps"]
    assert steps[0]["entry"] == ["基线为绿"]


def test_human_can_acknowledge_uncovered_brief(conn):
    _task(conn)
    _brief(conn, ["登录可用"])
    draft = _draft(conn, {
        "brief_coverage_acknowledged": True,
        "steps": [{"id": "S1", "title": "实现", "role": "dev",
                   "acceptance": ["别的"]}],
    })
    assert draft["status"] == "pending"


def test_agent_cannot_acknowledge_brief_coverage(conn):
    _task(conn)
    _brief(conn, ["登录可用"])
    with pytest.raises(ConflictError) as exc:
        board.create_draft(
            conn, goal="g", created_by="agent:cindy", source_task="T1",
            kind="workflow",
            tree={"brief_coverage_acknowledged": True, "steps": [
                {"id": "S1", "title": "实现", "role": "dev",
                 "acceptance": ["别的"]},
            ]})
    assert "human-only" in str(exc.value)


# ---- plan gate：workflow 层覆盖来源 ----------------------------------------


def test_plan_gate_counts_workflow_level_exit_criteria(conn):
    _task(conn)
    _brief(conn, ["执行产出可复核"])
    wf = _start(conn)
    plan = {"slices": [{"id": "auth", "title": "认证"}]}
    wf = wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", plan)
    from anvil.services import reviews
    packet = reviews.latest_packet(conn, wf["id"], "P1")
    coverage = packet["plan_review"]["coverage"]
    assert coverage[0]["status"] == "covered"
    assert coverage[0]["source"] == "workflow"
    # 批准不应被简报覆盖阻断。
    wf = wf_service.review_step(conn, wf["id"], "P1", True, "计划可执行")
    assert _by_id(wf)["P1"]["status"] == "approved"


def test_plan_gate_honors_workflow_root_deferred(conn):
    _task(conn)
    _brief(conn, ["登录可用"])
    definition = {**WF, "deferred": [{
        "acceptance": "登录可用", "reason": "由后续任务交付"}]}
    wf = wf_service.create_workflow(conn, "T1", definition)
    _advance(conn, wf)
    wf = wf_service.apply_slice_plan(
        conn, wf["id"], "P1", "lead",
        {"slices": [{"id": "auth", "title": "认证"}]})
    packet = reviews.latest_packet(conn, wf["id"], "P1")
    row = packet["plan_review"]["coverage"][0]
    assert row["status"] == "deferred"
    assert "后续任务" in row["deferred_reason"]
    wf = wf_service.review_step(conn, wf["id"], "P1", True, "计划可执行")
    assert _by_id(wf)["P1"]["status"] == "approved"


def test_plan_gate_honors_human_acknowledgement(conn):
    _task(conn)
    _brief(conn, ["登录可用"])
    wf = wf_service.create_workflow(
        conn, "T1", {**WF, "brief_coverage_acknowledged": True})
    _advance(conn, wf)
    wf = wf_service.apply_slice_plan(
        conn, wf["id"], "P1", "lead",
        {"slices": [{"id": "auth", "title": "认证"}]})
    packet = reviews.latest_packet(conn, wf["id"], "P1")
    row = packet["plan_review"]["coverage"][0]
    assert row["status"] == "deferred"
    assert row["source"] == "acknowledged"
    wf = wf_service.review_step(conn, wf["id"], "P1", True, "计划可执行")
    assert _by_id(wf)["P1"]["status"] == "approved"


# ---- 提示词与简报块 --------------------------------------------------------


def test_protocols_require_entry_exit_and_coverage():
    assert "入口准则" in render.PLANNING_PROTOCOL
    assert "出口准则" in render.PLANNING_PROTOCOL
    assert "deferred" in render.PLANNING_PROTOCOL
    assert "出口准则" in render.CLARIFY_PROTOCOL
    assert "可验证" in render.CLARIFY_PROTOCOL


def test_brief_block_numbers_acceptance_for_mapping():
    block = planning._brief_block({
        "clarification_status": "confirmed",
        "intent_brief": {
            "goal": "g",
            "true_intent": "t",
            "acceptance": ["登录可用", "审计报告发布"],
            "weight": "standard",
        },
    })
    assert "1. 登录可用" in block
    assert "2. 审计报告发布" in block
    assert "brief_refs" in block
