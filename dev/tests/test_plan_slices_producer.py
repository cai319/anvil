"""T21: plan_slices 生产者 —— 盘点步骤产出运行时 cycles（issue #78）。

新模型：workflow 不再声明顶层 ``loop``；``kind=plan_slices`` 步骤在运行时通过
``anvil step plan`` 提交 ``cycles``，服务端校验后存入该步骤的 ``plan_json``
（``schema_version=2`` + ``cycles``），供后续 step-level loop 用
``cycles.from_step`` 引用。消费者 loop 的运行时展开是 T22，不在本文件覆盖。

旧模型（``plan_slices`` + 顶层 ``loop`` + ``slices``）必须继续可运行。
"""
from __future__ import annotations

import json

import pytest

from anvil.db import connect
from anvil.services import workflow as wf_service
from anvil.util import ConflictError, now_iso

# 新模型：没有顶层 loop，盘点步骤产出运行时 cycles。
PRODUCER_WF = {
    "steps": [
        {"id": "P1", "title": "盘点与切片", "role": "lead", "kind": "plan_slices",
         "acceptance": ["盘点产出可被后续 loop 引用的 cycles"]},
        {"id": "F1", "title": "最终报告", "role": "lead", "depends_on": ["P1"]},
    ],
}

PRODUCER_CYCLES = {
    "rationale": "按认证/支付模块盘点",
    "cycles": [
        {"key": "auth", "title": "认证模块",
         "delivers": ["用户可完成登录"], "acceptance": ["认证用例通过"],
         "entry": ["数据库可连接"]},
        {"key": "pay", "title": "支付模块",
         "delivers": ["用户可完成支付"], "acceptance": ["支付用例通过"],
         "blocked_by": ["auth"]},
    ],
}

# 旧模型：plan_slices + 顶层 loop，运行时提交 slices 后按模板展开。
LEGACY_WF = {
    "steps": [
        {"id": "P1", "title": "项目盘点与切片", "role": "lead",
         "kind": "plan_slices"},
        {"id": "F1", "title": "最终报告", "role": "lead", "depends_on": ["P1"]},
    ],
    "loop": {
        "from": "P1",
        "execute": {"role": "auditor"},
        "verify": {"role": "reviewer"},
        "fix": {"role": "developer"},
        "verify2": {"role": "reviewer"},
        "decide": {"role": "lead", "max_rework": 2},
    },
}

LEGACY_PLAN = {
    "rationale": "按模块切片",
    "slices": [
        {"id": "auth", "title": "认证模块",
         "execute_steps": [{"id": "static", "title": "静态审计"}]},
        {"id": "pay", "title": "支付模块"},
    ],
}


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "producer.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','盘点','todo',?,?)", (now, now))
    c.commit()
    yield c
    c.close()


def _advance(conn, wf):
    started = []

    def starter(role, task_id, prompt, step):
        started.append(step["step_id"])
        return {"id": f"run-{step['step_id']}"}

    wf_service.advance(conn, wf["id"], starter=starter)
    return started


def _step(wf, sid):
    return next(s for s in wf["steps"] if s["step_id"] == sid)


def _stored_plan(wf, sid="P1") -> dict:
    return json.loads(_step(wf, sid)["plan_json"])


# ---- 新模型：plan_slices 不再需要顶层 loop ---------------------------------

def test_plan_slices_without_top_level_loop_is_accepted(conn):
    wf = wf_service.create_workflow(conn, "T1", PRODUCER_WF)
    assert [s["step_id"] for s in wf["steps"]] == ["P1", "F1"]
    assert "loop" not in (wf.get("definition") or {})


# ---- 生产者契约：cycles 落盘，供后续 loop 引用 ------------------------------

def test_producer_plan_stores_cycles_for_consumer(conn):
    wf = wf_service.create_workflow(conn, "T1", PRODUCER_WF)
    assert _advance(conn, wf) == ["P1"]

    wf = wf_service.apply_slice_plan(
        conn, wf["id"], "P1", "lead", PRODUCER_CYCLES)

    plan_step = _step(wf, "P1")
    assert plan_step["status"] == "approved"
    assert "2" in plan_step["summary"]
    # 新模型不生成切片步骤，只保存 cycles。
    assert [s["step_id"] for s in wf["steps"]] == ["P1", "F1"]
    stored = _stored_plan(wf)
    assert stored["schema_version"] == 2
    assert stored["rationale"] == PRODUCER_CYCLES["rationale"]
    assert [c["key"] for c in stored["cycles"]] == ["auth", "pay"]
    assert stored["cycles"][0]["delivers"] == ["用户可完成登录"]
    assert stored["cycles"][1]["blocked_by"] == ["auth"]
    # 下游静态步骤保持依赖 plan 步骤，等待消费者 loop（T22）。
    assert _step(wf, "F1")["depends_on"] == ["P1"]
    assert _step(wf, "F1")["status"] == "pending"


def test_producer_plan_is_idempotent(conn):
    wf = wf_service.create_workflow(conn, "T1", PRODUCER_WF)
    _advance(conn, wf)
    first = wf_service.apply_slice_plan(
        conn, wf["id"], "P1", "lead", PRODUCER_CYCLES)
    second = wf_service.apply_slice_plan(
        conn, wf["id"], "P1", "lead", PRODUCER_CYCLES)
    assert _stored_plan(first) == _stored_plan(second)
    assert [s["step_id"] for s in second["steps"]] == ["P1", "F1"]


def test_producer_prompt_describes_cycles_contract(conn):
    wf = wf_service.create_workflow(conn, "T1", PRODUCER_WF)
    prompt = wf_service.step_prompt(
        wf, _step(wf, "P1"), {"title": "盘点", "description": "大型项目"})
    assert "cycles" in prompt
    assert "anvil step plan" in prompt
    assert "delivers" in prompt and "acceptance" in prompt
    # 新模型不再教旧的 slices 模板写法。
    assert "execute_steps" not in prompt


# ---- 生产者校验：错误带字段路径，且不落半状态 ------------------------------

def _assert_rejected_and_still_running(conn, wf, plan, match):
    with pytest.raises(ConflictError, match=match):
        wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", plan)
    fresh = wf_service.get_workflow(conn, wf["id"])
    assert _step(fresh, "P1")["status"] == "running"
    assert not _step(fresh, "P1").get("plan_json")


def test_producer_rejects_missing_cycles_list(conn):
    wf = wf_service.create_workflow(conn, "T1", PRODUCER_WF)
    _advance(conn, wf)
    _assert_rejected_and_still_running(
        conn, wf, {"rationale": "x", "slices": []}, "cycles")


def test_producer_rejects_cycle_missing_delivers(conn):
    wf = wf_service.create_workflow(conn, "T1", PRODUCER_WF)
    _advance(conn, wf)
    bad = {"cycles": [{"key": "c1", "acceptance": ["ok"]}]}
    _assert_rejected_and_still_running(
        conn, wf, bad, "plan.cycles\\[0\\].delivers")


def test_producer_rejects_cycle_missing_acceptance(conn):
    wf = wf_service.create_workflow(conn, "T1", PRODUCER_WF)
    _advance(conn, wf)
    bad = {"cycles": [{"key": "c1", "delivers": ["x"]}]}
    _assert_rejected_and_still_running(
        conn, wf, bad, "plan.cycles\\[0\\].acceptance")


def test_producer_rejects_duplicate_cycle_key(conn):
    wf = wf_service.create_workflow(conn, "T1", PRODUCER_WF)
    _advance(conn, wf)
    bad = {"cycles": [
        {"key": "c1", "delivers": ["x"], "acceptance": ["ok"]},
        {"key": "c1", "delivers": ["y"], "acceptance": ["ok"]},
    ]}
    _assert_rejected_and_still_running(conn, wf, bad, "duplicate cycle key")


def test_producer_rejects_forward_blocked_by(conn):
    wf = wf_service.create_workflow(conn, "T1", PRODUCER_WF)
    _advance(conn, wf)
    bad = {"cycles": [
        {"key": "c1", "delivers": ["x"], "acceptance": ["ok"],
         "blocked_by": ["c2"]},
        {"key": "c2", "delivers": ["y"], "acceptance": ["ok"]},
    ]}
    _assert_rejected_and_still_running(conn, wf, bad, "blocked_by")


def test_producer_rejects_too_many_cycles(conn):
    wf = wf_service.create_workflow(conn, "T1", PRODUCER_WF)
    _advance(conn, wf)
    bad = {"cycles": [
        {"key": f"c{i}", "delivers": ["x"], "acceptance": ["ok"]}
        for i in range(51)
    ]}
    _assert_rejected_and_still_running(conn, wf, bad, "50")


def test_producer_allows_empty_cycles_with_reason(conn):
    wf = wf_service.create_workflow(conn, "T1", PRODUCER_WF)
    _advance(conn, wf)
    wf = wf_service.apply_slice_plan(
        conn, wf["id"], "P1", "lead",
        {"no_cycles_reason": "项目为空，没有可盘点范围", "cycles": []})
    stored = _stored_plan(wf)
    assert stored["cycles"] == []
    assert "项目为空" in stored["no_cycles_reason"]
    assert _step(wf, "P1")["status"] == "approved"


def test_producer_rejects_empty_cycles_without_reason(conn):
    wf = wf_service.create_workflow(conn, "T1", PRODUCER_WF)
    _advance(conn, wf)
    _assert_rejected_and_still_running(
        conn, wf, {"cycles": []}, "no_cycles_reason|至少")


# ---- 旧模型仍可运行 --------------------------------------------------------

def test_legacy_top_level_loop_still_expands(conn):
    wf = wf_service.create_workflow(conn, "T1", LEGACY_WF)
    assert _advance(conn, wf) == ["P1"]
    wf = wf_service.apply_slice_plan(
        conn, wf["id"], "P1", "lead", LEGACY_PLAN)
    ids = [s["step_id"] for s in wf["steps"]]
    assert "P1.auth.static" in ids
    assert "P1.auth.decide" in ids
    assert _step(wf, "P1")["status"] == "approved"


# ---- 新草案拒绝顶层 loop；legacy slices 简报豁免 ----------------------------

def _confirmed_brief(conn, tid, plan_shape):
    brief = {
        "goal": "目标", "true_intent": "意图", "non_goals": [],
        "constraints": [], "acceptance": ["可演示"], "assumptions": [],
        "open_questions": [], "weight": "standard",
        "weight_rationale": "常规", "plan_shape": plan_shape,
        "plan_shape_rationale": "按需求", "risks": [],
    }
    conn.execute(
        "UPDATE tasks SET clarification_status='confirmed', intent_brief_json=? "
        "WHERE id=?", (json.dumps(brief, ensure_ascii=False), tid))
    conn.commit()


def _top_loop_tree() -> dict:
    return dict(LEGACY_WF)


def test_new_brief_rejects_top_level_loop(conn):
    _confirmed_brief(conn, "T1", "auto")
    with pytest.raises(ConflictError, match="top-level `loop`"):
        wf_service.validate_definition(conn, _top_loop_tree(), task_id="T1")


def test_new_brief_loop_shape_also_rejects_top_level_loop(conn):
    _confirmed_brief(conn, "T1", "loop")
    with pytest.raises(ConflictError, match="top-level `loop`"):
        wf_service.validate_definition(conn, _top_loop_tree(), task_id="T1")


def test_legacy_slices_brief_allows_top_level_loop(conn):
    _confirmed_brief(conn, "T1", "slices")
    # 不抛错即通过：legacy 简报继续走旧 plan_slices + 顶层 loop 路径。
    wf_service.validate_definition(conn, _top_loop_tree(), task_id="T1")


def test_no_brief_keeps_legacy_templates_working(conn):
    # 模板/导入没有确认简报，不能因为缺少简报而拒绝旧结构。
    wf_service.validate_definition(conn, _top_loop_tree(), task_id=None)
