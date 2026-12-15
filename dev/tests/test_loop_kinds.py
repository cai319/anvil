"""Loop schema v2（issue #66 / T09）：kind、roles 与显式 body。

新定义声明 ``schema_version=2`` 后，step-level loop 必须写 kind 与 roles，
并且必须由规划者为该任务显式设计 body；服务端不再按 kind 生成默认阶段序列。
没有 schema_version 的旧定义保持原行为：body 必填、cycles 可为字符串。
"""
from __future__ import annotations

import copy
import json

import pytest

from anvil.db import connect
from anvil.services import reviews
from anvil.services import roles as roles_service
from anvil.services import workflow as wf_service
from anvil.util import ConflictError, now_iso

ROLES = {
    "implement": "developer",
    "verify": "tester",
    "fix": "developer",
    "decide": "pm",
}


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "loop-kinds.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','循环类型','todo',?,?)", (now, now))
    c.commit()
    for slug in ("developer", "tester", "pm"):
        roles_service.create(c, slug=slug, display_name=slug, definition={})
    yield c
    c.close()


# T18：refactor loop 必须按 expand → migrate → contract 表达（issue #75）。
_REFACTOR_CYCLES = [
    {"key": "expand", "title": "展开", "phase": "expand",
     "delivers": ["盘点待改名符号"], "acceptance": ["清单可复核"]},
    {"key": "migrate", "title": "迁移", "phase": "migrate",
     "blocked_by": ["expand"],
     "delivers": ["调用方改用新名"], "acceptance": ["旧名无残留"]},
    {"key": "contract", "title": "收敛", "phase": "contract",
     "blocked_by": ["migrate"],
     "delivers": ["删除兼容层"], "acceptance": ["CI 全绿"]},
]


def _v2_definition(kind: str, *, roles: dict | None = None,
                   body: list | None = None, **loop_extra) -> dict:
    # schema_version=2 要求每个 cycle 写非空 delivers/acceptance（issue #70）。
    if kind == "refactor":
        cycles = copy.deepcopy(_REFACTOR_CYCLES)
    else:
        cycles = [{"key": "c1", "title": "迭代一",
                   "delivers": ["可演示的交付物"],
                   "acceptance": ["验收标准可验证"]}]
    loop = {"kind": kind, "roles": copy.deepcopy(ROLES if roles is None else roles),
            "cycles": cycles}
    if body is not None:
        loop["body"] = copy.deepcopy(body)
    loop.update(loop_extra)
    return {
        "schema_version": 2,
        "steps": [{"id": "deliver", "title": "交付循环", "loop": loop}],
    }


def _stored_loop(wf: dict) -> dict:
    return wf["definition"]["steps"][0]["loop"]


def test_missing_body_is_rejected_with_design_guidance(conn):
    """v2 loop 缺 body 必须被拒绝，并提示规划者为该任务设计阶段。"""
    with pytest.raises(ConflictError, match=r"\.body is required.*design"):
        wf_service.create_workflow(conn, "T1", _v2_definition("delivery"))


def test_empty_body_is_rejected(conn):
    with pytest.raises(ConflictError, match=r"\.body is required"):
        wf_service.create_workflow(
            conn, "T1", _v2_definition("delivery", body=[]))


def test_explicit_body_is_preserved(conn):
    body = [
        {"id": "build", "role": "developer"},
        {"id": "check", "role": "tester", "depends_on": ["build"]},
        {"id": "ship", "role": "pm", "kind": "decision", "depends_on": ["check"],
         "on_reject": ["build"]},
    ]
    wf = wf_service.create_workflow(
        conn, "T1", _v2_definition("delivery", body=body))

    assert [step["id"] for step in _stored_loop(wf)["body"]] == [
        "build", "check", "ship"]


def test_missing_kind_is_rejected(conn):
    definition = _v2_definition("delivery")
    definition["steps"][0]["loop"].pop("kind")
    with pytest.raises(ConflictError, match=r"\.kind"):
        wf_service.create_workflow(conn, "T1", definition)


def test_unknown_kind_is_rejected(conn):
    with pytest.raises(ConflictError, match=r"kind .*invalid"):
        wf_service.create_workflow(conn, "T1", _v2_definition("deploy"))


def test_missing_roles_is_rejected(conn):
    definition = _v2_definition("delivery")
    definition["steps"][0]["loop"].pop("roles")
    with pytest.raises(ConflictError, match=r"\.roles"):
        wf_service.create_workflow(conn, "T1", definition)


def test_explicit_body_can_use_task_specific_stage_roles(conn):
    """显式 body 决定阶段；roles 里不再要求固定阶段名。"""
    body = [
        {"id": "build", "role": "developer"},
        {"id": "check", "role": "tester", "depends_on": ["build"]},
    ]
    wf = wf_service.create_workflow(
        conn, "T1", _v2_definition("delivery", roles={"build": "developer"}, body=body))
    stored = _stored_loop(wf)
    assert [step["id"] for step in stored["body"]] == ["build", "check"]
    assert [step["role"] for step in stored["body"]] == ["developer", "tester"]
    ids = [step["step_id"] for step in wf["steps"]
           if step["slice_kind"] == "loop_body"]
    assert ids == ["deliver.c1.build", "deliver.c1.check"]


def test_unknown_role_slug_is_rejected(conn):
    roles = dict(ROLES, verify="ghost-role")
    with pytest.raises(ConflictError, match="ghost-role"):
        wf_service.create_workflow(conn, "T1", _v2_definition("delivery", roles=roles))


def test_onboarding_role_cannot_be_used(conn):
    roles_service.create(conn, slug="cindy", display_name="Cindy",
                         definition={"kind": "onboarding"})
    roles = dict(ROLES, decide="cindy")
    with pytest.raises(ConflictError, match="onboarding"):
        wf_service.create_workflow(conn, "T1", _v2_definition("delivery", roles=roles))


def test_unsupported_schema_version_is_rejected(conn):
    definition = _v2_definition("delivery")
    definition["schema_version"] = 3
    with pytest.raises(ConflictError, match="schema_version"):
        wf_service.create_workflow(conn, "T1", definition)


def test_legacy_definition_without_schema_version_still_requires_body(conn):
    definition = {"steps": [{
        "id": "deliver", "title": "交付循环",
        "loop": {"cycles": ["c1"]},
    }]}
    with pytest.raises(ConflictError, match="body"):
        wf_service.create_workflow(conn, "T1", definition)


def test_legacy_definition_keeps_string_cycles_and_no_roles(conn):
    definition = {"steps": [{
        "id": "deliver", "title": "交付循环",
        "loop": {
            "cycles": ["c1", "c2"],
            "body": [{"id": "implement", "role": "developer"}],
        },
    }]}
    wf = wf_service.create_workflow(conn, "T1", definition)
    ids = [step["step_id"] for step in wf["steps"] if step["slice_kind"] == "loop_body"]
    assert ids == ["deliver.c1.implement", "deliver.c2.implement"]


# ---- Phase 3: loop body decision/evidence metadata propagation --------------


def _metadata_body(*, authority: str | None = "joint") -> list[dict]:
    decide = {
        "id": "decide", "role": "pm", "kind": "decision",
        "depends_on": ["implement"], "on_reject": ["implement"],
        "risk_level": "high", "reversible": False,
        "escalate": ["security_signoff", "证据不足"],
        "decision_question": "是否放行？",
        "decision_options": [
            {"id": "approve", "label": "通过", "decision": "approve"},
            {"id": "reject", "label": "打回", "decision": "reject"},
        ],
        "scope_paths": ["src/auth.py"],
        "subagent_hint": True,
        "evidence_required": True,
    }
    if authority is not None:
        decide["decision_authority"] = authority
    return [
        {"id": "implement", "role": "developer", "scope_paths": ["src/"],
         "subagent_hint": True},
        {"id": "verify", "role": "tester", "depends_on": ["implement"],
         "subagent_hint": False},
        {"id": "decide", **decide},
    ]


def test_loop_body_decision_metadata_persists_to_each_cycle(conn):
    wf = wf_service.create_workflow(
        conn, "T1", _v2_definition("delivery", body=_metadata_body()))
    by_id = {step["step_id"]: step for step in wf["steps"]}
    for cycle in ("c1",):
        implement = by_id[f"deliver.{cycle}.implement"]
        assert implement["scope_paths"] == ["src/"]
        assert implement["subagent_hint"] == 1
        decide = by_id[f"deliver.{cycle}.decide"]
        assert decide["decision_authority"] == "joint"
        assert decide["risk_level"] == "high"
        assert decide["reversible"] is False
        assert decide["escalate"] == ["security_signoff", "证据不足"]
        assert decide["decision_question"] == "是否放行？"
        assert decide["decision_options"] == [
            {"id": "approve", "label": "通过", "decision": "approve"},
            {"id": "reject", "label": "打回", "decision": "reject"},
        ]
        assert decide["scope_paths"] == ["src/auth.py"]
        assert decide["subagent_hint"] == 1
        assert decide["evidence_required"] is True


@pytest.mark.parametrize("authority", ["human", "joint"])
def test_loop_body_explicit_human_and_joint_authority_retained(conn, authority):
    wf = wf_service.create_workflow(
        conn, "T1",
        _v2_definition("delivery", body=_metadata_body(authority=authority)))
    decide = next(step for step in wf["steps"]
                  if step["step_id"] == "deliver.c1.decide")
    assert decide["decision_authority"] == authority


def test_loop_body_omitted_metadata_uses_defaults(conn):
    body = [
        {"id": "implement", "role": "developer"},
        {"id": "decide", "role": "pm", "kind": "decision",
         "depends_on": ["implement"], "on_reject": ["implement"]},
    ]
    wf = wf_service.create_workflow(
        conn, "T1", _v2_definition("delivery", body=body))
    by_id = {step["step_id"]: step for step in wf["steps"]}
    implement = by_id["deliver.c1.implement"]
    assert implement["decision_authority"] == ""
    assert implement["risk_level"] == "normal"
    assert implement["reversible"] is True
    assert implement["escalate"] == []
    assert implement["decision_question"] is None
    assert implement["decision_options"] == []
    assert implement["scope_paths"] == []
    assert implement["subagent_hint"] == 0
    decide = by_id["deliver.c1.decide"]
    assert decide["decision_authority"] == "ai"
    assert reviews.authority_of(decide) == "ai"
    assert decide["risk_level"] == "normal"
    assert decide["reversible"] is True
    assert decide["escalate"] == []
    assert decide["decision_question"] is None
    assert decide["decision_options"] == []
    assert decide["scope_paths"] == []
    assert decide["subagent_hint"] == 0


@pytest.mark.parametrize("overrides", [
    {"decision_authority": "ai", "reversible": False},
    {"decision_authority": "ai", "risk_level": "critical"},
    {"reversible": False},  # omitted authority defaults to ai for decisions
])
def test_loop_body_ai_decision_restrictions_apply(conn, overrides):
    decide = {"id": "decide", "role": "pm", "kind": "decision",
              "depends_on": ["implement"], "on_reject": ["implement"],
              **overrides}
    body = [{"id": "implement", "role": "developer"}, decide]
    with pytest.raises(ConflictError):
        wf_service.create_workflow(
            conn, "T1", _v2_definition("delivery", body=body))


@pytest.mark.parametrize("bad_field, bad_value", [
    ("decision_authority", "robot"),
    ("risk_level", "extreme"),
    ("reversible", "yes"),
    ("escalate", "not-a-list"),
    ("escalate", [1]),
    ("decision_options", "approve"),
    ("decision_options", [{"decision": "maybe"}]),
    ("scope_paths", "src/"),
    ("scope_paths", [1]),
])
def test_invalid_loop_body_metadata_rejected_before_expansion(
        conn, bad_field, bad_value):
    definition = {"steps": [{
        "id": "deliver", "title": "交付循环",
        "loop": {
            "cycles": ["c1"],
            "body": [
                {"id": "implement", "role": "developer"},
                {"id": "decide", "role": "pm", "kind": "decision",
                 "depends_on": ["implement"], "on_reject": ["implement"],
                 bad_field: bad_value},
            ],
        },
    }]}
    with pytest.raises(ConflictError):
        wf_service.create_workflow(conn, "T1", definition)


@pytest.mark.parametrize("kind", ["task", "decision"])
def test_loop_body_gate_true_is_rejected_server_side(conn, kind):
    if kind == "task":
        gated = {"id": "verify", "role": "tester", "depends_on": ["implement"],
                 "gate": True}
    else:
        gated = {"id": "decide", "role": "pm", "kind": "decision",
                 "depends_on": ["implement"], "on_reject": ["implement"],
                 "gate": True}
    body = [{"id": "implement", "role": "developer"}, gated]
    definition = {"schema_version": 2, "steps": [{
        "id": "deliver", "title": "交付循环",
        "loop": {
            "kind": "delivery",
            "roles": copy.deepcopy(ROLES),
            "cycles": [{"key": "c1", "title": "迭代一",
                        "delivers": ["可演示的交付物"],
                        "acceptance": ["验收标准可验证"]}],
            "body": body,
        },
    }]}
    with pytest.raises(ConflictError, match="gate"):
        wf_service.create_workflow(conn, "T1", definition)


def test_escalate_list_is_an_unconditional_trigger():
    """Characterization: every escalate_json item is an unconditional trigger.

    Packet-derived triggers may be conditional, but the planner's `escalate`
    list is not — any entry stops AI approval and hands it to a human.
    """
    step = {
        "step_id": "D1", "title": "决策", "kind": "decision",
        "decision_authority": "ai", "risk_level": "normal", "reversible": 1,
        "evidence_required": 0,
        "escalate_json": json.dumps(["security_signoff", "证据不足"]),
    }
    triggers = reviews.escalation_triggers(step, None)
    assert triggers == ["security_signoff", "证据不足"]
