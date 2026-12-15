"""T22: plan_slices 消费者 —— 运行时按 from_step 展开 step-level loop（issue #79）。

生产者（T21）把盘点结果以 ``schema_version=2`` 的 cycles 存在 plan_slices 步骤的
``plan_json``。消费者 loop 用 ``cycles: {"from_step": "<plan_step_id>"}`` 引用它：
创建时只落 loop header，生产者 plan 被接受后再用产出 cycles + 默认 body 展开。

旧路径（plan_slices + 顶层 loop / 显式或 artifact cycles）必须继续工作。
"""
from __future__ import annotations

import copy
import json

import pytest

from anvil.db import connect
from anvil.services import board as board_service
from anvil.services import reviews
from anvil.services import roles as roles_service
from anvil.services import slices as slices_service
from anvil.services import workflow as wf_service
from anvil.util import ConflictError, now_iso

from tests.conftest import advance_workflow as _advance, find_step as _step


def _delivery_body() -> list[dict]:
    """测试用显式交付 body；服务端不再生成默认 body。"""
    return [
        {"id": "implement", "role": "developer"},
        {"id": "verify", "role": "tester", "depends_on": ["implement"]},
        {"id": "fix", "role": "developer", "depends_on": ["verify"]},
        {"id": "decide", "role": "pm", "kind": "decision", "depends_on": ["fix"],
         "on_reject": ["implement"]},
    ]


# 新模型：盘点步骤产出 cycles，交付 loop 用 from_step 消费。
CONSUMER_WF = {
    "schema_version": 2,
    "steps": [
        {"id": "P1", "title": "盘点与切片", "role": "lead", "kind": "plan_slices",
         "acceptance": ["盘点产出可被后续 loop 引用的 cycles"]},
        {"id": "deliver", "title": "交付循环", "depends_on": ["P1"],
         "loop": {
             "kind": "delivery",
             "roles": {"implement": "developer", "verify": "tester",
                       "fix": "developer", "decide": "pm"},
             "cycles": {"from_step": "P1"},
             "body": _delivery_body(),
         }},
        {"id": "F1", "title": "最终报告", "role": "lead", "depends_on": ["deliver"]},
    ],
}

GATED_CONSUMER_WF = copy.deepcopy(CONSUMER_WF)
GATED_CONSUMER_WF["steps"][0]["gate"] = True

PRODUCED = {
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

DELIVERY_BODY = ("implement", "verify", "fix", "decide")


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "consumer.db"))
    for slug in ("lead", "developer", "tester", "pm"):
        roles_service.create(c, slug=slug, display_name=slug, definition={})
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','盘点与交付','todo',?,?)", (now, now))
    c.commit()
    yield c
    c.close()


def _step_ids(wf):
    return [s["step_id"] for s in wf["steps"]]


# ---- 创建：消费者 loop 只落 header，等生产者 --------------------------------

def test_consumer_loop_waits_for_producer_before_expanding(conn):
    wf = wf_service.create_workflow(conn, "T1", CONSUMER_WF)
    assert _step_ids(wf) == ["P1", "deliver", "F1"]
    header = _step(wf, "deliver")
    assert header["slice_kind"] == "loop_header"
    assert header["status"] == "pending"
    # header 是聚合节点：F1 等它，header 自身等生产者。
    assert _step(wf, "F1")["depends_on"] == ["deliver"]
    assert header["depends_on"] == ["P1"]


# ---- 生产后：按产出 cycles + 默认 body 展开 ---------------------------------

def test_consumer_expands_from_produced_cycles(conn):
    wf = wf_service.create_workflow(conn, "T1", CONSUMER_WF)
    assert _advance(conn, wf) == ["P1"]
    wf = wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", PRODUCED)

    expected = [f"deliver.{c}.{b}" for c in ("auth", "pay")
                for b in DELIVERY_BODY]
    assert _step_ids(wf) == ["P1", "deliver", "F1", *expected]
    # 消费者 header 仍是聚合节点，不被执行。
    assert _step(wf, "deliver")["slice_kind"] == "loop_header"
    by_id = {s["step_id"]: s for s in wf["steps"]}
    assert by_id["deliver.auth.implement"]["slice_kind"] == "loop_body"
    assert by_id["deliver.auth.implement"]["loop_id"] == "deliver"
    assert by_id["deliver.auth.implement"]["loop_header_id"] == "deliver"
    assert by_id["deliver.auth.implement"]["cycle_key"] == "auth"
    assert by_id["deliver.auth.implement"]["body_step_id"] == "implement"
    # 角色来自消费者 loop 定义，不来自生产者。
    assert by_id["deliver.auth.verify"]["role_slug"] == "tester"
    assert by_id["deliver.auth.decide"]["role_slug"] == "pm"
    # 首片根 slice 等生产步骤；F1 仍等 header 聚合。
    assert by_id["deliver.auth.implement"]["depends_on"] == ["P1"]
    assert by_id["F1"]["depends_on"] == ["deliver"]


def test_consumer_expands_custom_body_with_arbitrary_stages(conn):
    """body 由规划者为任务设计：任意阶段 id/角色/依赖都按 from_step 展开。"""
    custom_wf = {
        "schema_version": 2,
        "steps": [
            {"id": "P1", "title": "盘点与切片", "role": "lead",
             "kind": "plan_slices"},
            {"id": "deliver", "title": "任务自定义循环", "depends_on": ["P1"],
             "loop": {
                 "kind": "delivery",
                 "roles": {"survey": "lead", "audit": "developer",
                           "crosscheck": "tester", "verdict": "pm"},
                 "cycles": {"from_step": "P1"},
                 "body": [
                     {"id": "survey", "role": "lead"},
                     {"id": "audit", "role": "developer",
                      "depends_on": ["survey"]},
                     {"id": "crosscheck", "role": "tester",
                      "depends_on": ["audit"]},
                     {"id": "verdict", "role": "pm", "kind": "decision",
                      "depends_on": ["crosscheck"], "on_reject": ["audit"]},
                 ],
             }},
            {"id": "F1", "title": "最终报告", "role": "lead",
             "depends_on": ["deliver"]},
        ],
    }
    wf = wf_service.create_workflow(conn, "T1", custom_wf)
    assert _advance(conn, wf) == ["P1"]
    wf = wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", PRODUCED)

    stages = ("survey", "audit", "crosscheck", "verdict")
    expected = [f"deliver.{c}.{s}" for c in ("auth", "pay") for s in stages]
    assert _step_ids(wf) == ["P1", "deliver", "F1", *expected]
    by_id = {s["step_id"]: s for s in wf["steps"]}
    # 阶段 id/角色都来自自定义 body，不是固定模板。
    assert by_id["deliver.auth.survey"]["body_step_id"] == "survey"
    assert by_id["deliver.auth.survey"]["role_slug"] == "lead"
    # 首个 cycle 的入口也等待 producer P1，而不是只靠 entry 文案。
    assert by_id["deliver.auth.survey"]["depends_on"] == ["P1"]
    assert by_id["deliver.auth.crosscheck"]["role_slug"] == "tester"
    assert by_id["deliver.auth.verdict"]["kind"] == "decision"
    assert by_id["deliver.auth.verdict"]["on_reject"] == ["deliver.auth.audit"]
    # pay 阻塞于 auth：从自定义 body 的终止阶段 verdict 之后开始。
    # 每个 cycle 的根都继承 loop 的外部依赖 P1，再叠加 cycle 间 blocked_by。
    assert by_id["deliver.pay.survey"]["depends_on"] == [
        "P1", "deliver.auth.verdict"]


def test_gated_consumer_waits_for_human_approval(conn):
    """plan_slices 有 gate 时：盘点提交后不展开消费者，人工批准后才展开。"""
    wf = wf_service.create_workflow(conn, "T1", GATED_CONSUMER_WF)
    assert _advance(conn, wf) == ["P1"]

    wf = wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", PRODUCED)
    assert _step(wf, "P1")["status"] == "submitted"
    assert _step_ids(wf) == ["P1", "deliver", "F1"]
    packet = reviews.latest_packet(conn, wf["id"], "P1")
    assert packet is not None
    assert packet["plan_review"]["plan_kind"] == "cycles"
    assert packet["plan_review"]["cycles"][0]["key"] == "auth"

    wf = wf_service.review_step(conn, wf["id"], "P1", True, "盘点可执行")
    assert _step(wf, "P1")["status"] == "approved"
    assert "deliver.auth.implement" in _step_ids(wf)
    assert "deliver.pay.implement" in _step_ids(wf)


def test_consumer_slices_carry_produced_cycle_spec(conn):
    wf = wf_service.create_workflow(conn, "T1", CONSUMER_WF)
    _advance(conn, wf)
    wf = wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", PRODUCED)

    by_id = {s["step_id"]: s for s in wf["steps"]}
    spec = by_id["deliver.auth.implement"]["cycle_spec"]
    assert spec["key"] == "auth"
    assert spec["title"] == "认证模块"
    assert spec["delivers"] == ["用户可完成登录"]
    assert spec["acceptance"] == ["认证用例通过"]
    assert spec["entry"] == ["数据库可连接"]


def test_consumer_respects_blocked_by_from_producer(conn):
    wf = wf_service.create_workflow(conn, "T1", CONSUMER_WF)
    _advance(conn, wf)
    wf = wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", PRODUCED)

    by_id = {s["step_id"]: s for s in wf["steps"]}
    # pay blocked_by auth：等 auth 的决策切片完成。
    assert by_id["deliver.pay.implement"]["depends_on"] == [
        "P1", "deliver.auth.decide"]
    assert by_id["deliver.pay.implement"]["cycle_spec"]["blocked_by"] == ["auth"]


def test_consumer_read_model_exposes_produced_cycles(conn):
    wf = wf_service.create_workflow(conn, "T1", CONSUMER_WF)
    _advance(conn, wf)
    wf = wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", PRODUCED)

    body = slices_service.read_model(conn, wf["id"])
    assert [loop["loop_item_id"] for loop in body["loops"]] == ["deliver"]
    assert body["loops"][0]["cycles"] == ["auth", "pay"]
    assert body["loops"][0]["body"] == list(DELIVERY_BODY)
    by_cycle = {c["cycle_key"]: c for c in body["cycles"]}
    assert by_cycle["auth"]["delivers"] == ["用户可完成登录"]
    assert by_cycle["auth"]["acceptance"] == ["认证用例通过"]
    assert by_cycle["pay"]["blocked_by"] == ["auth"]
    auth_slices = [s for s in body["slices"]
                   if s["loop_item_id"] == "deliver" and s["cycle_key"] == "auth"]
    assert len(auth_slices) == len(DELIVERY_BODY)
    assert all(s["cycle_spec"]["key"] == "auth" for s in auth_slices)


def test_consumer_slices_are_dispatched_after_producer(conn):
    wf = wf_service.create_workflow(conn, "T1", CONSUMER_WF)
    _advance(conn, wf)
    wf = wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", PRODUCED)

    assert _advance(conn, wf) == ["deliver.auth.implement"]


def test_consumer_expansion_is_idempotent(conn):
    wf = wf_service.create_workflow(conn, "T1", CONSUMER_WF)
    _advance(conn, wf)
    first = wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", PRODUCED)
    second = wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", PRODUCED)
    assert _step_ids(first) == _step_ids(second)


# ---- 空/超大盘点被拒 --------------------------------------------------------

def test_consumer_rejects_empty_runtime_cycles(conn):
    wf = wf_service.create_workflow(conn, "T1", CONSUMER_WF)
    _advance(conn, wf)
    with pytest.raises(ConflictError, match="empty|至少|cycle"):
        wf_service.apply_slice_plan(
            conn, wf["id"], "P1", "lead",
            {"cycles": [], "no_cycles_reason": "没有可盘点范围"})
    fresh = wf_service.get_workflow(conn, wf["id"])
    assert _step(fresh, "P1")["status"] == "running"
    assert not _step(fresh, "P1").get("plan_json")


def test_consumer_rejects_expanded_slice_budget_over_200(conn):
    # 50 cycles × 5 body = 250 > 200：生产者上限 50 通过，运行时展开预算拒绝。
    wf = wf_service.create_workflow(conn, "T1", {
        "schema_version": 2,
        "steps": [
            {"id": "P1", "title": "盘点", "role": "lead", "kind": "plan_slices"},
            {"id": "deliver", "title": "交付循环", "depends_on": ["P1"],
             "loop": {
                 "kind": "delivery",
                 "roles": {"implement": "developer", "verify": "tester",
                           "fix": "developer", "decide": "pm"},
                 "cycles": {"from_step": "P1"},
                 "body": [
                     {"id": "implement", "role": "developer"},
                     {"id": "test", "role": "tester",
                      "depends_on": ["implement"]},
                     {"id": "fix", "role": "developer", "depends_on": ["test"]},
                     {"id": "reverify", "role": "tester",
                      "depends_on": ["fix"]},
                     {"id": "decide", "role": "pm", "kind": "decision",
                      "depends_on": ["reverify"], "on_reject": ["implement"]},
                 ],
             }},
            {"id": "F1", "title": "报告", "role": "lead",
             "depends_on": ["deliver"]},
        ],
    })
    _advance(conn, wf)
    cycles = [{"key": f"c{i}", "delivers": ["x"], "acceptance": ["ok"]}
              for i in range(50)]
    with pytest.raises(ConflictError, match="200"):
        wf_service.apply_slice_plan(
            conn, wf["id"], "P1", "lead", {"cycles": cycles})
    fresh = wf_service.get_workflow(conn, wf["id"])
    assert _step(fresh, "P1")["status"] == "running"


# ---- from_step 引用校验 -----------------------------------------------------

def test_runtime_budget_includes_preexpanded_artifact_cycles(conn):
    # 已展开 artifact loop 12 片 + 运行时 50 cycles × 4 = 200 → 212 超预算。
    draft = _task_split(conn, 3)
    wf = wf_service.create_workflow(conn, "T1", {
        "schema_version": 2,
        "steps": [
            {"id": "P1", "title": "盘点", "role": "lead", "kind": "plan_slices"},
            {"id": "artifact", "title": "已有拆分",
             "loop": {"kind": "delivery",
                      "roles": {"implement": "developer", "verify": "tester",
                                "fix": "developer", "decide": "pm"},
                      "cycles": {"artifact": draft["id"]},
                      "body": _delivery_body()}},
            {"id": "deliver", "title": "交付循环", "depends_on": ["P1"],
             "loop": {"kind": "delivery",
                      "roles": {"implement": "developer", "verify": "tester",
                                "fix": "developer", "decide": "pm"},
                      "cycles": {"from_step": "P1"},
                      "body": _delivery_body()}},
        ],
    })
    assert "P1" in _advance(conn, wf)
    cycles = [{"key": f"c{i}", "delivers": ["x"], "acceptance": ["ok"]}
              for i in range(50)]
    with pytest.raises(ConflictError, match="200"):
        wf_service.apply_slice_plan(
            conn, wf["id"], "P1", "lead", {"cycles": cycles})


def test_consumer_from_step_must_name_a_plan_slices_step(conn):
    definition = {
        "schema_version": 2,
        "steps": [
            {"id": "S1", "title": "普通步骤", "role": "lead"},
            {"id": "deliver", "title": "交付循环", "depends_on": ["S1"],
             "loop": {"kind": "delivery",
                      "roles": {"implement": "developer", "verify": "tester",
                                "fix": "developer", "decide": "pm"},
                      "cycles": {"from_step": "S1"},
                      "body": _delivery_body()}},
        ],
    }
    with pytest.raises(ConflictError, match="plan_slices"):
        wf_service.create_workflow(conn, "T1", definition)


def test_consumer_from_step_must_exist(conn):
    definition = {
        "schema_version": 2,
        "steps": [
            {"id": "deliver", "title": "交付循环",
             "loop": {"kind": "delivery",
                      "roles": {"implement": "developer", "verify": "tester",
                                "fix": "developer", "decide": "pm"},
                      "cycles": {"from_step": "NOPE"},
                      "body": _delivery_body()}},
        ],
    }
    with pytest.raises(ConflictError, match="from_step"):
        wf_service.create_workflow(conn, "T1", definition)


def test_consumer_from_step_does_not_require_explicit_dependency(conn):
    # 展开由「生产者 plan 被接受」事件驱动：没有 depends_on 也能在盘点后展开。
    definition = {
        "schema_version": 2,
        "steps": [
            {"id": "P1", "title": "盘点", "role": "lead", "kind": "plan_slices"},
            {"id": "deliver", "title": "交付循环",
             "loop": {"kind": "delivery",
                      "roles": {"implement": "developer", "verify": "tester",
                                "fix": "developer", "decide": "pm"},
                      "cycles": {"from_step": "P1"},
                      "body": _delivery_body()}},
        ],
    }
    wf = wf_service.create_workflow(conn, "T1", definition)
    assert _step_ids(wf) == ["P1", "deliver"]
    _advance(conn, wf)
    wf = wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", PRODUCED)
    assert "deliver.auth.implement" in _step_ids(wf)


def test_consumer_rejects_from_step_with_artifact(conn):
    definition = {
        "schema_version": 2,
        "steps": [
            {"id": "P1", "title": "盘点", "role": "lead", "kind": "plan_slices"},
            {"id": "deliver", "title": "交付循环", "depends_on": ["P1"],
             "loop": {"kind": "delivery",
                      "roles": {"implement": "developer", "verify": "tester",
                                "fix": "developer", "decide": "pm"},
                      "cycles": {"from_step": "P1", "artifact": "d1"},
                      "body": _delivery_body()}},
        ],
    }
    with pytest.raises(ConflictError, match="from_step"):
        wf_service.create_workflow(conn, "T1", definition)


# ---- T11 缺口：artifact cycles 的展开预算在展开时强制 -----------------------

def _task_split(conn, children: int) -> dict:
    return board_service.create_draft(
        conn, "交付拆分",
        {"title": "交付", "children": [
            {"id": f"s{i}", "title": f"子任务{i}"} for i in range(children)
        ]},
        created_by="human", source_task="T1", kind="tasks")


def test_artifact_cycles_expansion_budget_is_enforced(conn):
    draft = _task_split(conn, 51)  # 51 cycles × 显式交付 body(4) = 204 > 200
    definition = {
        "schema_version": 2,
        "steps": [
            {"id": "deliver", "title": "交付循环",
             "loop": {"kind": "delivery",
                      "roles": {"implement": "developer", "verify": "tester",
                                "fix": "developer", "decide": "pm"},
                      "cycles": {"artifact": draft["id"]},
                      "body": _delivery_body()}},
        ],
    }
    with pytest.raises(ConflictError, match="200"):
        wf_service.create_workflow(conn, "T1", definition)


def test_artifact_cycles_within_budget_still_expand(conn):
    draft = _task_split(conn, 3)
    definition = {
        "schema_version": 2,
        "steps": [
            {"id": "deliver", "title": "交付循环",
             "loop": {"kind": "delivery",
                      "roles": {"implement": "developer", "verify": "tester",
                                "fix": "developer", "decide": "pm"},
                      "cycles": {"artifact": draft["id"]},
                      "body": _delivery_body()}},
        ],
    }
    wf = wf_service.create_workflow(conn, "T1", definition)
    body = [s for s in wf["steps"] if s["slice_kind"] == "loop_body"]
    assert len(body) == 3 * len(DELIVERY_BODY)


# ---- 旧路径不受影响 --------------------------------------------------------

def test_legacy_top_level_loop_still_expands(conn):
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [
            {"id": "P1", "title": "项目盘点", "role": "lead",
             "kind": "plan_slices"},
            {"id": "F1", "title": "报告", "role": "lead", "depends_on": ["P1"]},
        ],
        "loop": {
            "from": "P1",
            "execute": {"role": "developer"},
            "verify": {"role": "tester"},
            "fix": {"role": "developer"},
            "verify2": {"role": "tester"},
            "decide": {"role": "pm", "max_rework": 2},
        },
    })
    assert _advance(conn, wf) == ["P1"]
    wf = wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", {
        "slices": [{"id": "auth", "title": "认证模块"}]})
    assert "P1.auth.execute" in _step_ids(wf)
    assert "P1.auth.decide" in _step_ids(wf)


# ---- Phase 3: runtime consumer loop preserves loop-body metadata ------------

def _consumer_wf(body: list[dict]) -> dict:
    return {
        "schema_version": 2,
        "steps": [
            {"id": "P1", "title": "盘点与切片", "role": "lead",
             "kind": "plan_slices"},
            {"id": "deliver", "title": "交付循环", "depends_on": ["P1"],
             "loop": {
                 "kind": "delivery",
                 "roles": {"implement": "developer", "verify": "tester",
                           "decide": "pm"},
                 "cycles": {"from_step": "P1"},
                 "body": body,
             }},
            {"id": "F1", "title": "最终报告", "role": "lead",
             "depends_on": ["deliver"]},
        ],
    }


def _metadata_consumer_body() -> list[dict]:
    return [
        {"id": "implement", "role": "developer",
         "scope_paths": ["src/"], "subagent_hint": True},
        {"id": "verify", "role": "tester", "depends_on": ["implement"]},
        {"id": "decide", "role": "pm", "kind": "decision",
         "depends_on": ["verify"], "on_reject": ["implement"],
         "decision_authority": "human", "risk_level": "high",
         "reversible": False, "escalate": ["security_signoff"],
         "decision_question": "是否放行？",
         "decision_options": [
             {"id": "approve", "label": "通过", "decision": "approve"},
         ],
         "scope_paths": ["src/auth.py"], "subagent_hint": True,
         "evidence_required": True},
    ]


def test_consumer_expansion_preserves_loop_body_decision_metadata(conn):
    wf = wf_service.create_workflow(conn, "T1", _consumer_wf(
        _metadata_consumer_body()))
    assert _advance(conn, wf) == ["P1"]
    wf = wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", PRODUCED)

    by_id = {s["step_id"]: s for s in wf["steps"]}
    for cycle in ("auth", "pay"):
        implement = by_id[f"deliver.{cycle}.implement"]
        assert implement["scope_paths"] == ["src/"]
        assert implement["subagent_hint"] == 1
        decide = by_id[f"deliver.{cycle}.decide"]
        assert decide["decision_authority"] == "human"
        assert decide["risk_level"] == "high"
        assert decide["reversible"] is False
        assert decide["escalate"] == ["security_signoff"]
        assert decide["decision_question"] == "是否放行？"
        assert decide["decision_options"] == [
            {"id": "approve", "label": "通过", "decision": "approve"},
        ]
        assert decide["scope_paths"] == ["src/auth.py"]
        assert decide["subagent_hint"] == 1
        assert decide["evidence_required"] is True


def test_consumer_expansion_applies_omitted_metadata_defaults(conn):
    body = [
        {"id": "implement", "role": "developer"},
        {"id": "decide", "role": "pm", "kind": "decision",
         "depends_on": ["implement"], "on_reject": ["implement"]},
    ]
    wf = wf_service.create_workflow(conn, "T1", _consumer_wf(body))
    assert _advance(conn, wf) == ["P1"]
    wf = wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", PRODUCED)
    by_id = {s["step_id"]: s for s in wf["steps"]}
    implement = by_id["deliver.auth.implement"]
    assert implement["decision_authority"] == ""
    assert implement["risk_level"] == "normal"
    assert implement["reversible"] is True
    assert implement["escalate"] == []
    assert implement["decision_question"] is None
    assert implement["decision_options"] == []
    assert implement["scope_paths"] == []
    assert implement["subagent_hint"] == 0
    decide = by_id["deliver.auth.decide"]
    assert decide["decision_authority"] == "ai"
    assert reviews.authority_of(decide) == "ai"
    assert decide["risk_level"] == "normal"
    assert decide["reversible"] is True
    assert decide["escalate"] == []
    assert decide["decision_question"] is None
    assert decide["decision_options"] == []
    assert decide["scope_paths"] == []
    assert decide["subagent_hint"] == 0


@pytest.mark.parametrize("bad_field, bad_value", [
    ("decision_authority", "robot"),
    ("risk_level", "extreme"),
    ("reversible", "yes"),
    ("escalate", "not-a-list"),
    ("escalate", [1]),
    ("decision_options", [{"decision": "maybe"}]),
    ("scope_paths", [1]),
])
def test_consumer_loop_invalid_body_metadata_rejected_at_creation(
        conn, bad_field, bad_value):
    body = _metadata_consumer_body()
    body[2][bad_field] = bad_value
    with pytest.raises(ConflictError):
        wf_service.create_workflow(conn, "T1", _consumer_wf(body))


def test_consumer_loop_body_gate_rejected_at_creation(conn):
    body = _metadata_consumer_body()
    body[1]["gate"] = True
    with pytest.raises(ConflictError, match="gate"):
        wf_service.create_workflow(conn, "T1", _consumer_wf(body))
