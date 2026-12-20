"""DefinitionContract (T7 / #434, T8 / #435): decision metadata single owner.

Covers the shared contract module plus the migrated validation/normalization
paths (template v2, draft normalize/plan, loop expansion) and the unified DB
projection across workflow create, slice-plan and loop-expansion paths.
"""
from __future__ import annotations

import copy
import json

import pytest

from anvil.db import connect
from anvil.services import definition_contract
from anvil.services import reviews
from anvil.services import roles as roles_service
from anvil.services import workflow as wf_service
from anvil.util import ConflictError, now_iso


def test_metadata_defaults_are_identical_for_task_and_decision():
    task = definition_contract.check_metadata({}, kind="task")
    assert task.issues == []
    assert task.values == {
        "decision_authority": "",
        "risk_level": "normal",
        "reversible": True,
        "decision_question": None,
        "decision_options": [],
        "escalate": [],
        "evidence_required": False,
        "scope_paths": [],
        "subagent_hint": False,
    }

    decision = definition_contract.check_metadata({}, kind="decision")
    assert decision.issues == []
    assert decision.values["decision_authority"] == "ai"
    assert decision.values["risk_level"] == "normal"
    assert decision.values["reversible"] is True


def test_metadata_normalizes_strings_and_preserves_explicit_authority():
    result = definition_contract.check_metadata({
        "decision_authority": "  HUMAN ",
        "risk_level": " HIGH ",
        "reversible": False,
        "decision_question": "  是否放行？ ",
        "decision_options": [{"decision": "approve", "label": "通过"}],
        "escalate": [" security_signoff ", "证据不足"],
        "evidence_required": True,
        "scope_paths": [" src/auth.py "],
        "subagent_hint": 1,
    }, kind="decision")
    assert result.issues == []
    values = result.values
    assert values["decision_authority"] == "human"
    assert values["risk_level"] == "high"
    assert values["reversible"] is False
    assert values["decision_question"] == "是否放行？"
    assert values["decision_options"] == [{"decision": "approve", "label": "通过"}]
    assert values["escalate"] == ["security_signoff", "证据不足"]
    assert values["evidence_required"] is True
    assert values["scope_paths"] == ["src/auth.py"]
    assert values["subagent_hint"] is True

    joint = definition_contract.check_metadata(
        {"decision_authority": "joint"}, kind="decision")
    assert joint.values["decision_authority"] == "joint"


@pytest.mark.parametrize("node, code", [
    ({"decision_authority": "robot"}, "invalid_decision_authority"),
    ({"decision_authority": 1}, "invalid_decision_authority"),
    ({"risk_level": "extreme"}, "invalid_risk_level"),
    ({"risk_level": 1}, "invalid_risk_level"),
    ({"reversible": "yes"}, "invalid_reversible"),
    ({"evidence_required": "yes"}, "invalid_evidence_required"),
    ({"escalate": "not-a-list"}, "invalid_escalate"),
    ({"escalate": [1]}, "invalid_escalate"),
    ({"escalate": [""]}, "invalid_escalate"),
    ({"decision_question": 1}, "invalid_decision_question"),
    ({"decision_options": "approve"}, "invalid_decision_options"),
    ({"decision_options": [{"decision": "maybe"}]}, "invalid_decision_option"),
    ({"decision_options": ["approve"]}, "invalid_decision_option"),
    ({"scope_paths": "src/"}, "invalid_scope_paths"),
    ({"scope_paths": [1]}, "invalid_scope_paths"),
    ({"subagent_hint": "yes"}, "invalid_subagent_hint"),
    ({"gate": "yes"}, "invalid_gate"),
])
def test_metadata_invalid_values_are_structured_issues(node, code):
    result = definition_contract.check_metadata(
        node, kind="task", label="步骤 S1", path="steps.S1", node_id="S1")
    assert [issue["code"] for issue in result.issues] == [code]
    issue = result.issues[0]
    assert issue["severity"] == "error"
    assert issue["path"] == "steps.S1"
    assert issue["node_id"] == "S1"
    assert issue["message"]


def test_metadata_decision_ai_restrictions_use_default_ai_semantics():
    for node, code in (
        ({"reversible": False}, "ai_irreversible_decision"),
        ({"risk_level": "critical"}, "ai_critical_decision"),
        ({"decision_authority": "ai", "reversible": False},
         "ai_irreversible_decision"),
        ({"decision_authority": "ai", "risk_level": "critical"},
         "ai_critical_decision"),
    ):
        result = definition_contract.check_metadata(node, kind="decision")
        assert code in [issue["code"] for issue in result.issues], node

    # Explicit human/joint are not restricted.
    for authority in ("human", "joint"):
        result = definition_contract.check_metadata({
            "decision_authority": authority,
            "reversible": False,
            "risk_level": "critical",
        }, kind="decision")
        assert result.issues == []


def test_metadata_loop_body_rejects_gate_true():
    result = definition_contract.check_metadata(
        {"gate": True}, kind="task", in_loop_body=True,
        label="Logical Step S2.L1", path="steps.S2.loop.body[0]", node_id="S2")
    assert [(issue["code"], issue["message"]) for issue in result.issues] == [(
        "loop_body_gate",
        "Logical Step S2.L1 位于 loop body，不能设置 gate=true；"
        "人工审核由最终 task review 承担",
    )]


# ---- template v2 path -------------------------------------------------------


def _template_definition(step_extra: dict | None = None,
                         *, body_extra: dict | None = None) -> dict:
    decision = {
        "step_id": "S2", "kind": "decision", "title": "放行复核",
        "meeple_slot": "meeple_decide", "depends_on": ["S1"],
        "on_reject": ["S1"], "decision_authority": "human",
        "risk_level": "high", "reversible": True,
        "decision_question": "是否放行？",
        "decision_options": [
            {"decision": "approve", "label": "放行"},
            {"decision": "reject", "label": "打回", "requires_note": True},
        ],
        "escalate": ["证据不足"], "evidence_required": True,
        "scope_paths": ["src/auth.py"], "subagent_hint": True,
    }
    if step_extra:
        decision.update(step_extra)
    definition = {
        "schema_version": 2,
        "meeple_slots": [
            {"meeple_key": "meeple_impl", "label": "实现者"},
            {"meeple_key": "meeple_review", "label": "审核者"},
            {"meeple_key": "meeple_decide", "label": "决策者"},
        ],
        "steps": [
            {"step_id": "S1", "kind": "flat", "title": "实现",
             "meeple_slot": "meeple_impl", "verifier_meeple": "meeple_review"},
            decision,
        ],
    }
    if body_extra is not None:
        definition["steps"][0] = {
            "step_id": "S1", "kind": "flat", "title": "实现",
            "meeple_slot": "meeple_impl", "verifier_meeple": "meeple_review",
            **body_extra,
        }
    return definition


def test_template_validation_rejects_invalid_metadata_with_existing_codes():
    from anvil.services.template_v2 import validate_template_v2

    for field, value, code in (
        ("decision_authority", "robot", "invalid_decision_authority"),
        ("risk_level", "extreme", "invalid_risk_level"),
        ("reversible", "yes", "invalid_reversible"),
        ("evidence_required", "yes", "invalid_evidence_required"),
        ("escalate", "not-a-list", "invalid_escalate"),
        ("escalate", [1], "invalid_escalate"),
        ("decision_options", "approve", "invalid_decision_options"),
        ("decision_options", [{"decision": "maybe"}],
         "invalid_decision_option"),
        ("decision_options", ["approve"], "invalid_decision_option"),
        ("decision_question", 1, "invalid_decision_question"),
        ("scope_paths", "src/", "invalid_scope_paths"),
        ("scope_paths", [1], "invalid_scope_paths"),
        ("subagent_hint", "yes", "invalid_subagent_hint"),
    ):
        definition = _template_definition({field: value})
        codes = {issue["code"] for issue in validate_template_v2(definition)
                 if issue["severity"] == "error"}
        assert code in codes, (field, value, codes)


def test_template_compile_normalizes_and_preserves_all_metadata():
    from anvil.services.template_v2 import compile_template_v2

    definition = _template_definition({
        "decision_authority": " HUMAN ",
        "risk_level": " HIGH ",
        "decision_question": "  是否放行？ ",
        "escalate": [" 证据不足 "],
        "scope_paths": [" src/auth.py "],
    })
    compiled = compile_template_v2(definition, {
        "meeple_impl": "developer", "meeple_review": "tester",
        "meeple_decide": "reviewer",
    })
    decision = {step["id"]: step for step in compiled["steps"]}["S2"]
    assert decision["decision_authority"] == "human"
    assert decision["risk_level"] == "high"
    assert decision["reversible"] is True
    assert decision["decision_question"] == "是否放行？"
    assert decision["decision_options"] == [
        {"decision": "approve", "label": "放行"},
        {"decision": "reject", "label": "打回", "requires_note": True},
    ]
    assert decision["escalate"] == ["证据不足"]
    assert decision["evidence_required"] is True
    assert decision["scope_paths"] == ["src/auth.py"]
    assert decision["subagent_hint"] is True


def test_template_compile_applies_metadata_defaults_consistently():
    from anvil.services.template_v2 import compile_template_v2

    definition = _template_definition()
    definition["steps"][0].pop("subagent_hint", None)
    definition["steps"][1].pop("decision_authority")
    compiled = compile_template_v2(definition, {
        "meeple_impl": "developer", "meeple_review": "tester",
        "meeple_decide": "reviewer",
    })
    by_id = {step["id"]: step for step in compiled["steps"]}
    flat = by_id["S1"]
    decision = by_id["S2"]
    assert flat["decision_authority"] == ""
    assert flat["risk_level"] == "normal"
    assert flat["reversible"] is True
    assert flat["evidence_required"] is False
    assert flat["escalate"] == []
    assert flat["decision_question"] is None
    assert flat["decision_options"] == []
    assert flat["scope_paths"] == []
    assert flat["subagent_hint"] is False
    assert decision["decision_authority"] == "ai"
    assert decision["risk_level"] == "high"
    assert decision["reversible"] is True


def test_template_loop_body_still_rejects_gate_true_and_keeps_metadata():
    from anvil.services.template_v2 import (
        compile_template_v2, validate_template_v2,
    )

    valid = {
        "schema_version": 2,
        "meeple_slots": [
            {"meeple_key": "meeple_impl", "label": "实现者"},
            {"meeple_key": "meeple_decide", "label": "决策者"},
        ],
        "steps": [
            {"step_id": "S1", "kind": "split_plan", "title": "切片",
             "meeple_slot": "meeple_impl"},
            {"step_id": "S2", "kind": "loop", "title": "交付",
             "split_plan_producer_step_id": "S1",
             "loop": {"loop_key": "L1", "loop_kind": "delivery", "body": [
                 {"logical_step_id": "L1_impl", "title": "实现",
                  "meeple_slot": "meeple_impl",
                  "scope_paths": ["src/"], "subagent_hint": True},
                 {"logical_step_id": "L1_decide", "kind": "decision",
                  "title": "决策", "meeple_slot": "meeple_decide",
                  "depends_on": ["L1_impl"], "on_reject": ["L1_impl"],
                  "decision_authority": "joint", "risk_level": "high",
                  "reversible": False, "escalate": ["security_signoff"],
                  "decision_question": "是否放行？",
                  "decision_options": [
                      {"decision": "approve", "label": "通过"}],
                  "scope_paths": ["src/auth.py"], "subagent_hint": True,
                  "evidence_required": True},
             ]}},
        ],
    }
    assert [i for i in validate_template_v2(valid)
            if i["severity"] == "error"] == []
    compiled = compile_template_v2(valid, {
        "meeple_impl": "developer", "meeple_decide": "reviewer"})
    body = {item["id"]: item for item in compiled["steps"][1]["loop"]["body"]}
    decide = body["L1_decide"]
    assert decide["decision_authority"] == "joint"
    assert decide["risk_level"] == "high"
    assert decide["reversible"] is False
    assert decide["escalate"] == ["security_signoff"]
    assert decide["decision_question"] == "是否放行？"
    assert decide["decision_options"] == [
        {"decision": "approve", "label": "通过"}]
    assert decide["scope_paths"] == ["src/auth.py"]
    assert decide["subagent_hint"] is True
    assert decide["evidence_required"] is True
    assert body["L1_impl"]["decision_authority"] == ""
    assert body["L1_impl"]["risk_level"] == "normal"
    assert body["L1_impl"]["scope_paths"] == ["src/"]
    assert body["L1_impl"]["subagent_hint"] is True

    gated = copy.deepcopy(valid)
    gated["steps"][1]["loop"]["body"][0]["gate"] = True
    assert "loop_body_gate" in {
        issue["code"] for issue in validate_template_v2(gated)
        if issue["severity"] == "error"}


# ---- draft normalize / plan path -------------------------------------------


def _draft_conn(tmp_path):
    conn = connect(str(tmp_path / "definition-contract.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','contract','todo',?,?)", (now, now))
    for slug in ("developer", "tester", "pm"):
        roles_service.create(conn, slug=slug, display_name=slug, definition={})
    conn.commit()
    return conn


def _draft_decision(**overrides) -> dict:
    step = {
        "id": "D1", "title": "放行复核", "role": "pm", "kind": "decision",
        "depends_on": ["S1"], "on_reject": ["S1"],
        "decision_authority": "human", "risk_level": "high",
        "reversible": False, "decision_question": "是否放行？",
        "decision_options": [
            {"id": "approve", "label": "通过", "decision": "approve"},
            {"id": "reject", "label": "打回", "decision": "reject"},
        ],
        "escalate": ["security_signoff", "证据不足"],
        "evidence_required": True,
        "scope_paths": ["src/auth.py"],
        "subagent_hint": True,
    }
    step.update(overrides)
    return step


def _draft_definition(decision: dict | None = None, *,
                      schema_version: int | None = 2) -> dict:
    definition = {
        "steps": [
            {"id": "S1", "title": "实现", "role": "developer",
             "subagent_hint": False},
            decision if decision is not None else _draft_decision(),
        ],
    }
    if schema_version is not None:
        definition["schema_version"] = schema_version
    return definition


def test_draft_plan_normalizes_all_metadata_and_defaults(tmp_path):
    conn = _draft_conn(tmp_path)
    try:
        definition = _draft_definition(_draft_decision(
            decision_authority=" HUMAN ",
            risk_level=" HIGH ",
            decision_question="  是否放行？ ",
            escalate=[" security_signoff ", "证据不足"],
            scope_paths=[" src/auth.py "],
        ))
        wf = wf_service.create_workflow(conn, "T1", definition)
        steps = {step["step_id"]: step for step in wf["steps"]}
        decision = steps["D1"]
        assert decision["decision_authority"] == "human"
        assert decision["risk_level"] == "high"
        assert decision["reversible"] is False
        assert decision["decision_question"] == "是否放行？"
        assert decision["decision_options"] == [
            {"id": "approve", "label": "通过", "decision": "approve"},
            {"id": "reject", "label": "打回", "decision": "reject"},
        ]
        assert decision["escalate"] == ["security_signoff", "证据不足"]
        assert decision["evidence_required"] is True
        assert decision["scope_paths"] == ["src/auth.py"]
        assert decision["subagent_hint"] == 1

        defaults = steps["S1"]
        assert defaults["decision_authority"] == ""
        assert defaults["risk_level"] == "normal"
        assert defaults["reversible"] is True
        assert defaults["decision_question"] is None
        assert defaults["decision_options"] == []
        assert defaults["escalate"] == []
        assert defaults["evidence_required"] is False
        assert defaults["scope_paths"] == []
        assert defaults["subagent_hint"] == 0
    finally:
        conn.close()


def test_draft_plan_defaults_missing_decision_authority_to_ai(tmp_path):
    conn = _draft_conn(tmp_path)
    try:
        high = _draft_decision(reversible=True, risk_level="high")
        high.pop("decision_authority")
        with pytest.raises(ConflictError, match="high"):
            wf_service.create_workflow(conn, "T1", _draft_definition(high))
        decision = _draft_decision(reversible=True, risk_level="normal")
        decision.pop("decision_authority")
        wf = wf_service.create_workflow(
            conn, "T1", _draft_definition(decision))
        stored = {step["step_id"]: step for step in wf["steps"]}["D1"]
        assert stored["decision_authority"] == "ai"
        assert reviews.authority_of(stored) == "ai"

        irreversible = _draft_decision()
        irreversible.pop("decision_authority")
        irreversible["reversible"] = False
        with pytest.raises(ConflictError, match="irreversible decisions cannot use ai"):
            wf_service.create_workflow(
                conn, "T1", _draft_definition(irreversible))
    finally:
        conn.close()


@pytest.mark.parametrize("authority", ["human", "joint"])
def test_draft_plan_retains_explicit_human_and_joint_authority(tmp_path, authority):
    conn = _draft_conn(tmp_path)
    try:
        decision = _draft_decision(
            decision_authority=authority, reversible=True, risk_level="normal")
        if authority == "joint":
            decision["role"] = "pm"
        wf = wf_service.create_workflow(
            conn, "T1", _draft_definition(decision))
        stored = {step["step_id"]: step for step in wf["steps"]}["D1"]
        assert stored["decision_authority"] == authority
    finally:
        conn.close()


def test_draft_plan_rejects_invalid_metadata_with_existing_messages(tmp_path):
    conn = _draft_conn(tmp_path)
    try:
        cases = [
            (_draft_definition(_draft_decision(decision_authority="robot")),
             "decision_authority must be one of ai|human|joint, got 'robot'"),
            (_draft_definition(_draft_decision(risk_level="extremely high")),
             "invalid risk_level 'extremely high'"),
            (_draft_definition(_draft_decision(reversible="yes")), "reversible"),
            (_draft_definition(_draft_decision(evidence_required="yes")),
             "evidence_required"),
            (_draft_definition(_draft_decision(escalate="not-a-list")),
             "escalate must be a list"),
            (_draft_definition(_draft_decision(escalate=[1])), "escalate"),
            (_draft_definition(_draft_decision(decision_options="approve")),
             "decision_options must be a list"),
            (_draft_definition(_draft_decision(
                decision_options=[{"decision": "maybe"}])),
             "option decision must be approve|reject|escalate"),
            (_draft_definition(_draft_decision(
                decision_options=["approve"])),
             "each decision option must be an object"),
            (_draft_definition(_draft_decision(decision_question=1)),
             "decision_question"),
            (_draft_definition(_draft_decision(scope_paths="src/")),
             "scope_paths must be a list"),
            (_draft_definition(_draft_decision(scope_paths=[1])), "scope_paths"),
            (_draft_definition(_draft_decision(subagent_hint="yes")),
             "subagent_hint must be a JSON boolean"),
            (_draft_definition(_draft_decision(
                decision_authority="ai", reversible=False)),
             "irreversible decisions cannot use ai authority"),
            (_draft_definition(_draft_decision(
                decision_authority="ai", risk_level="critical",
                reversible=True)),
             "critical-risk decisions cannot use ai authority"),
            (_draft_definition({"id": "D1", "title": "决策", "role": "pm",
                                "kind": "decision", "depends_on": ["S1"],
                                "on_reject": ["S1"],
                                "decision_authority": "joint", "gate": True}),
             "decision step D1 cannot be a human gate"),
            ({"schema_version": 2, "steps": [
                {"id": "S1", "title": "门", "role": "developer",
                 "gate": True, "decision_authority": "ai"}]},
             "a gate cannot use ai authority"),
        ]
        for definition, needle in cases:
            with pytest.raises(ConflictError) as excinfo:
                wf_service.create_workflow(conn, "T1", definition)
            assert needle in str(excinfo.value), (needle, str(excinfo.value))
    finally:
        conn.close()


def test_draft_plan_gate_must_be_boolean(tmp_path):
    conn = _draft_conn(tmp_path)
    try:
        with pytest.raises(ConflictError, match="gate"):
            wf_service.create_workflow(conn, "T1", _draft_definition(
                _draft_decision(gate="yes")))
    finally:
        conn.close()


def test_draft_escalate_list_remains_unconditional_trigger(tmp_path):
    conn = _draft_conn(tmp_path)
    try:
        wf = wf_service.create_workflow(
            conn, "T1", _draft_definition(_draft_decision(
                decision_authority="ai", reversible=True, risk_level="normal",
                evidence_required=False,
                escalate=["security_signoff", "证据不足"])))
        row = conn.execute(
            "SELECT * FROM workflow_steps WHERE workflow_id=? AND step_id='D1'",
            (wf["id"],)).fetchone()
        step = dict(row)
        assert json.loads(step["escalate_json"]) == [
            "security_signoff", "证据不足"]
        assert reviews.escalation_triggers(step, None) == [
            "security_signoff", "证据不足"]
    finally:
        conn.close()



# ---- loop expansion path ---------------------------------------------------


def _loop_conn(tmp_path):
    conn = connect(str(tmp_path / "loop-contract.db"))
    for slug in ("developer", "tester", "pm"):
        roles_service.create(conn, slug=slug, display_name=slug, definition={})
    return conn


def _expand_loop_body(tmp_path, body):
    from anvil.services.workflow_definition.loop import _expand_loop_node

    conn = _loop_conn(tmp_path)
    try:
        step = {
            "id": "S2", "title": "交付循环", "role": "pm",
            "loop": {
                "cycles": [{"key": "c1", "title": "迭代一"}],
                "body": body,
            },
        }
        return _expand_loop_node(
            conn, step, loop_id="S2", parent_slice_id=None,
            external_deps=[], depth=1, task_id=None)
    finally:
        conn.close()


def test_loop_expansion_normalizes_all_metadata_and_defaults(tmp_path):
    rows = _expand_loop_body(tmp_path, [
        {"id": "implement", "role": "developer",
         "scope_paths": [" src/ "], "subagent_hint": 1},
        {"id": "decide", "role": "pm", "kind": "decision",
         "depends_on": ["implement"], "on_reject": ["implement"],
         "decision_authority": " JOINT ", "risk_level": " HIGH ",
         "reversible": False, "decision_question": " 是否放行？ ",
         "decision_options": [
             {"id": "approve", "label": "通过", "decision": "approve"}],
         "escalate": [" security_signoff "],
         "scope_paths": [" src/auth.py "], "subagent_hint": True,
         "evidence_required": True},
    ])
    by_id = {row["body_step_id"]: row for row in rows}
    implement = by_id["implement"]
    assert implement["decision_authority"] == ""
    assert implement["risk_level"] == "normal"
    assert implement["reversible"] is True
    assert implement["decision_question"] is None
    assert implement["decision_options"] == []
    assert implement["escalate"] == []
    assert implement["scope_paths"] == ["src/"]
    assert implement["subagent_hint"] == 1
    assert implement["evidence_required"] is False

    decide = by_id["decide"]
    assert decide["decision_authority"] == "joint"
    assert decide["risk_level"] == "high"
    assert decide["reversible"] is False
    assert decide["decision_question"] == "是否放行？"
    assert decide["decision_options"] == [
        {"id": "approve", "label": "通过", "decision": "approve"}]
    assert decide["escalate"] == ["security_signoff"]
    assert decide["scope_paths"] == ["src/auth.py"]
    assert decide["subagent_hint"] == 1
    assert decide["evidence_required"] is True


def test_loop_expansion_defaults_and_explicit_authority(tmp_path):
    rows = _expand_loop_body(tmp_path, [
        {"id": "implement", "role": "developer"},
        {"id": "decide", "role": "pm", "kind": "decision",
         "depends_on": ["implement"], "on_reject": ["implement"]},
        {"id": "accept", "role": "pm", "kind": "decision",
         "depends_on": ["implement"], "on_reject": ["implement"],
         "decision_authority": "human"},
    ])
    by_id = {row["body_step_id"]: row for row in rows}
    decide = by_id["decide"]
    assert decide["decision_authority"] == "ai"
    assert decide["risk_level"] == "normal"
    assert decide["reversible"] is True
    assert decide["escalate"] == []
    assert decide["decision_question"] is None
    assert decide["decision_options"] == []
    assert decide["scope_paths"] == []
    assert decide["subagent_hint"] == 0
    assert decide["evidence_required"] is False
    assert by_id["accept"]["decision_authority"] == "human"


@pytest.mark.parametrize("bad, needle", [
    ({"decision_authority": "robot"},
     "invalid decision_authority 'robot'; expected ai|human|joint"),
    ({"decision_authority": 1}, ".decision_authority must be a string"),
    ({"risk_level": "extreme"},
     "invalid risk_level 'extreme'; expected normal|high|critical"),
    ({"risk_level": 1}, ".risk_level must be normal|high|critical"),
    ({"reversible": "yes"}, ".reversible must be a boolean"),
    ({"evidence_required": "yes"}, "evidence_required must be a boolean"),
    ({"escalate": "not-a-list"}, ".escalate must be a list of strings"),
    ({"escalate": [1]}, ".escalate[0] must be a non-empty string"),
    ({"escalate": [""]}, ".escalate[0] must be a non-empty string"),
    ({"decision_options": "approve"}, ".decision_options must be a list"),
    ({"decision_options": ["approve"]},
     ".decision_options[0] must be an object"),
    ({"decision_options": [{"decision": "maybe"}]},
     ".decision_options[0].decision must be approve|reject|escalate"),
    ({"decision_question": 1}, ".decision_question must be a string"),
    ({"scope_paths": "src/"}, ".scope_paths must be a list of strings"),
    ({"scope_paths": [1]}, ".scope_paths[0] must be a non-empty string"),
    ({"subagent_hint": "yes"},
     ".subagent_hint must be a JSON boolean (true|false)"),
    ({"gate": "yes"}, ".gate must be a boolean"),
    ({"gate": True},
     "loop body steps cannot set gate=true; human gates belong on static "
     "steps (the final task review covers human acceptance)"),
])
def test_loop_expansion_rejects_invalid_metadata_with_legacy_text(
        tmp_path, bad, needle):
    body = [
        {"id": "implement", "role": "developer"},
        {"id": "decide", "role": "pm", "kind": "decision",
         "depends_on": ["implement"], "on_reject": ["implement"], **bad},
    ]
    with pytest.raises(ConflictError) as excinfo:
        _expand_loop_body(tmp_path, body)
    assert needle in str(excinfo.value), (needle, str(excinfo.value))


def test_loop_expansion_decision_ai_restrictions_default_authority(tmp_path):
    for overrides, needle in (
        ({"reversible": False},
         "irreversible decisions cannot use ai authority"),
        ({"decision_authority": "ai", "reversible": False},
         "irreversible decisions cannot use ai authority"),
        ({"risk_level": "critical"},
         "critical-risk decisions cannot use ai authority"),
        ({"decision_authority": "ai", "risk_level": "critical"},
         "critical-risk decisions cannot use ai authority"),
    ):
        body = [
            {"id": "implement", "role": "developer"},
            {"id": "decide", "role": "pm", "kind": "decision",
             "depends_on": ["implement"], "on_reject": ["implement"],
             **overrides},
        ]
        with pytest.raises(ConflictError) as excinfo:
            _expand_loop_body(tmp_path, body)
        assert needle in str(excinfo.value)


def test_decision_metadata_is_consistent_across_three_paths(tmp_path):
    from anvil.services.template_v2 import compile_template_v2, validate_template_v2

    meta = {
        "decision_authority": "joint",
        "risk_level": "high",
        "reversible": False,
        "decision_question": "是否放行？",
        "decision_options": [
            {"id": "approve", "label": "通过", "decision": "approve"},
            {"id": "reject", "label": "打回", "decision": "reject"},
        ],
        "escalate": ["security_signoff", "证据不足"],
        "evidence_required": True,
        "scope_paths": ["src/auth.py"],
        "subagent_hint": True,
    }

    template = {
        "schema_version": 2,
        "meeple_slots": [
            {"meeple_key": "meeple_impl", "label": "实现者"},
            {"meeple_key": "meeple_decide", "label": "决策者"},
        ],
        "steps": [
            {"step_id": "S1", "kind": "flat", "title": "实现",
             "meeple_slot": "meeple_impl"},
            {"step_id": "D1", "kind": "decision", "title": "放行复核",
             "meeple_slot": "meeple_decide", "depends_on": ["S1"],
             "on_reject": ["S1"], **meta},
        ],
    }
    assert [i for i in validate_template_v2(template)
            if i["severity"] == "error"] == []
    compiled = compile_template_v2(template, {
        "meeple_impl": "developer", "meeple_decide": "pm"})
    from_template = {
        step["id"]: step for step in compiled["steps"]}["D1"]

    conn = _draft_conn(tmp_path)
    try:
        wf = wf_service.create_workflow(conn, "T1", _draft_definition(
            {"id": "D1", "title": "放行复核", "role": "pm", "kind": "decision",
             "depends_on": ["S1"], "on_reject": ["S1"], **meta}))
        from_draft = {step["step_id"]: step for step in wf["steps"]}["D1"]
    finally:
        conn.close()

    rows = _expand_loop_body(tmp_path, [
        {"id": "implement", "role": "developer"},
        {"id": "D1", "role": "pm", "kind": "decision",
         "depends_on": ["implement"], "on_reject": ["implement"], **meta},
    ])
    from_loop = {row["body_step_id"]: row for row in rows}["D1"]

    for field in ("decision_authority", "risk_level", "reversible",
                  "decision_question", "decision_options", "escalate",
                  "evidence_required", "scope_paths"):
        assert from_template[field] == meta[field], (field, from_template)
        assert from_draft[field] == meta[field], (field, from_draft)
        assert from_loop[field] == meta[field], (field, from_loop)
    assert from_template["subagent_hint"] is True
    assert from_draft["subagent_hint"] == 1
    assert from_loop["subagent_hint"] == 1


def test_escalate_characterization_keeps_custom_and_risk_triggers(tmp_path):
    conn = _draft_conn(tmp_path)
    try:
        wf = wf_service.create_workflow(
            conn, "T1", _draft_definition(_draft_decision(
                decision_authority="human", reversible=False,
                risk_level="critical", evidence_required=False,
                escalate=["security_signoff"])))
        row = conn.execute(
            "SELECT * FROM workflow_steps WHERE workflow_id=? AND step_id='D1'",
            (wf["id"],)).fetchone()
        triggers = reviews.escalation_triggers(dict(row), None)
        assert triggers == sorted(
            ["security_signoff", "irreversible_action", "high_risk"])
    finally:
        conn.close()


# ---- DB projection (T8 / #435) ---------------------------------------------

PROJECTION_COLUMN_KEYS = {
    "decision_authority", "risk_level", "reversible", "escalate_json",
    "decision_question", "decision_options_json", "evidence_required",
    "scope_paths_json", "subagent_hint", "artifact_json",
}


def _projection_meta() -> dict:
    return {
        "decision_authority": "human",
        "risk_level": "high",
        "reversible": False,
        "decision_question": "是否放行？",
        "decision_options": [
            {"id": "approve", "label": "通过", "decision": "approve"},
            {"id": "reject", "label": "打回", "decision": "reject"},
        ],
        "escalate": ["security_signoff", "证据不足"],
        "evidence_required": True,
        "scope_paths": ["src/auth.py"],
        "subagent_hint": True,
    }


def _projection_conn(tmp_path):
    conn = connect(str(tmp_path / "projection.db"))
    now = now_iso()
    for task_id in ("T1", "T2", "T3", "T4"):
        conn.execute(
            "INSERT INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES (?,?,'todo',?,?)", (task_id, task_id, now, now))
    for slug in ("lead", "developer", "tester", "pm"):
        roles_service.create(conn, slug=slug, display_name=slug, definition={})
    conn.commit()
    return conn


def _projection_row(conn, wid: str, step_id: str) -> dict:
    row = conn.execute(
        "SELECT decision_authority, risk_level, reversible, escalate_json, "
        "decision_question, decision_options_json, evidence_required, "
        "scope_paths_json, subagent_hint, artifact_json "
        "FROM workflow_steps WHERE workflow_id=? AND step_id=?",
        (wid, step_id)).fetchone()
    assert row is not None, (wid, step_id)
    return dict(row)


def _static_projection_definition(meta: dict | None = None) -> dict:
    return {
        "steps": [
            {"id": "S1", "title": "实现", "role": "developer"},
            {"id": "D1", "title": "放行复核", "role": "pm", "kind": "decision",
             "depends_on": ["S1"], "on_reject": ["S1"],
             **(meta if meta is not None else {})},
        ],
    }


def _projection_loop_body(meta: dict | None = None) -> list[dict]:
    return [
        {"id": "implement", "role": "developer"},
        {"id": "verify", "role": "tester", "depends_on": ["implement"]},
        {"id": "decide", "role": "pm", "kind": "decision",
         "depends_on": ["verify"], "on_reject": ["implement"],
         **(meta if meta is not None else {})},
    ]


def _consumer_loop_definition(meta: dict | None = None) -> dict:
    return {
        "schema_version": 2,
        "steps": [
            {"id": "P1", "title": "盘点与切片", "role": "lead",
             "kind": "plan_slices", "acceptance": ["盘点产出可展开"]},
            {"id": "deliver", "title": "交付循环", "depends_on": ["P1"],
             "loop": {
                 "kind": "delivery",
                 "roles": {"implement": "developer", "verify": "tester",
                           "decide": "pm"},
                 "cycles": {"from_step": "P1"},
                 "body": _projection_loop_body(meta),
             }},
            {"id": "F1", "title": "最终报告", "role": "lead",
             "depends_on": ["deliver"]},
        ],
    }


def _create_loop_definition(meta: dict | None = None) -> dict:
    return {
        "schema_version": 2,
        "steps": [
            {"id": "deliver", "title": "交付循环",
             "loop": {
                 "kind": "delivery",
                 "roles": {"implement": "developer", "verify": "tester",
                           "decide": "pm"},
                 "cycles": [{
                     "key": "c1", "title": "迭代一",
                     "delivers": ["可演示的交付物"],
                     "acceptance": ["验收标准可验证"],
                 }],
                 "body": _projection_loop_body(meta),
             }},
        ],
    }


def _legacy_slice_plan_definition() -> dict:
    return {
        "steps": [
            {"id": "P1", "title": "盘点与切片", "role": "lead",
             "kind": "plan_slices"},
            {"id": "F1", "title": "最终报告", "role": "lead",
             "depends_on": ["P1"]},
        ],
        "loop": {
            "from": "P1",
            "execute": {"role": "developer"},
            "verify": {"role": "tester"},
            "fix": {"role": "developer"},
            "verify2": {"role": "tester"},
            "decide": {"role": "pm", "max_rework": 2},
        },
    }


def test_projection_helper_maps_all_metadata_fields_to_workflow_step_columns():
    meta = _projection_meta()
    projected = definition_contract.project_workflow_step_metadata(
        meta, kind="decision")
    assert set(projected) == PROJECTION_COLUMN_KEYS
    assert projected == {
        "decision_authority": "human",
        "risk_level": "high",
        "reversible": 0,
        "escalate_json": json.dumps(
            ["security_signoff", "证据不足"], ensure_ascii=False),
        "decision_question": "是否放行？",
        "decision_options_json": json.dumps(
            meta["decision_options"], ensure_ascii=False),
        "evidence_required": 1,
        "scope_paths_json": json.dumps(["src/auth.py"], ensure_ascii=False),
        "subagent_hint": 1,
        "artifact_json": "{}",
    }

    with_artifact = definition_contract.project_workflow_step_metadata(
        {"artifact": {"branch": "main", "files": ["a.py"]}}, kind="task")
    assert json.loads(with_artifact["artifact_json"]) == {
        "branch": "main", "files": ["a.py"]}


def test_projection_helper_preserves_contract_defaults():
    task = definition_contract.project_workflow_step_metadata({}, kind="task")
    assert set(task) == PROJECTION_COLUMN_KEYS
    assert task == {
        "decision_authority": "",
        "risk_level": "normal",
        "reversible": 1,
        "escalate_json": "[]",
        "decision_question": None,
        "decision_options_json": "[]",
        "evidence_required": 0,
        "scope_paths_json": "[]",
        "subagent_hint": 0,
        "artifact_json": "{}",
    }
    decision = definition_contract.project_workflow_step_metadata(
        {}, kind="decision")
    assert decision == {**task, "decision_authority": "ai"}


def test_projection_helper_supports_effective_overrides():
    projected = definition_contract.project_workflow_step_metadata(
        {"evidence_required": 0, "subagent_hint": 1, "reversible": 1},
        kind="task", evidence_required=True, subagent_hint=False)
    assert projected["evidence_required"] == 1
    assert projected["subagent_hint"] == 0
    assert projected["reversible"] == 1
    assert projected["artifact_json"] == "{}"


def test_db_projection_parity_across_create_slice_plan_and_loop_expansion(tmp_path):
    from tests.conftest import advance_workflow as _advance

    conn = _projection_conn(tmp_path)
    meta = _projection_meta()
    try:
        static_wf = wf_service.create_workflow(
            conn, "T1", _static_projection_definition(meta))
        static_decision = _projection_row(
            conn, static_wf["id"], "D1")
        static_task = _projection_row(conn, static_wf["id"], "S1")

        loop_wf = wf_service.create_workflow(
            conn, "T2", _create_loop_definition(meta))
        loop_decision = _projection_row(
            conn, loop_wf["id"], "deliver.c1.decide")
        loop_task = _projection_row(
            conn, loop_wf["id"], "deliver.c1.implement")

        consumer_wf = wf_service.create_workflow(
            conn, "T3", _consumer_loop_definition(meta))
        assert _advance(conn, consumer_wf) == ["P1"]
        consumer_wf = wf_service.apply_slice_plan(
            conn, consumer_wf["id"], "P1", "lead", {
                "rationale": "投影一致性",
                "cycles": [{
                    "key": "auth", "title": "认证模块",
                    "delivers": ["用户可完成登录"],
                    "acceptance": ["认证用例通过"],
                }],
            })
        slice_plan_decision = _projection_row(
            conn, consumer_wf["id"], "deliver.auth.decide")
        slice_plan_task = _projection_row(
            conn, consumer_wf["id"], "deliver.auth.implement")

        # 三条路径写入的元数据列集合与值完全一致，没有字段丢失或默认值漂移。
        assert set(static_decision) == PROJECTION_COLUMN_KEYS
        assert static_decision == loop_decision == slice_plan_decision
        assert static_task == loop_task == slice_plan_task
        assert static_decision["decision_authority"] == "human"
        assert static_decision["risk_level"] == "high"
        assert static_decision["reversible"] == 0
        assert json.loads(static_decision["decision_options_json"]) == (
            meta["decision_options"])
        assert json.loads(static_decision["escalate_json"]) == meta["escalate"]
        assert json.loads(static_decision["scope_paths_json"]) == (
            meta["scope_paths"])
        assert static_decision["evidence_required"] == 1
        assert static_decision["subagent_hint"] == 1

        # 省略元数据的普通步骤在三条路径上收敛到同一组契约默认值。
        default_task = definition_contract.project_workflow_step_metadata(
            {}, kind="task")
        assert static_task == loop_task == slice_plan_task == default_task
    finally:
        conn.close()


def test_slice_plan_generated_steps_write_full_metadata_columns(tmp_path):
    from tests.conftest import advance_workflow as _advance

    conn = _projection_conn(tmp_path)
    try:
        wf = wf_service.create_workflow(
            conn, "T4", _legacy_slice_plan_definition())
        assert _advance(conn, wf) == ["P1"]
        wf = wf_service.apply_slice_plan(
            conn, wf["id"], "P1", "lead",
            {"slices": [{"id": "auth", "title": "认证模块"}]})

        decide_row = _projection_row(conn, wf["id"], "P1.auth.decide")
        execute_row = _projection_row(conn, wf["id"], "P1.auth.execute")
        assert set(decide_row) == PROJECTION_COLUMN_KEYS
        assert set(execute_row) == PROJECTION_COLUMN_KEYS
        assert decide_row == definition_contract.project_workflow_step_metadata(
            {}, kind="decision")
        assert execute_row == definition_contract.project_workflow_step_metadata(
            {}, kind="task")
    finally:
        conn.close()


def test_template_v2_default_authority_keeps_old_acceptance_semantics():
    """#434 regression: omitted authority does not trigger AI restrictions."""
    from anvil.services.template_v2 import (
        compile_template_v2, validate_template_v2,
    )

    mapping = {"meeple_impl": "developer", "meeple_review": "tester",
               "meeple_decide": "reviewer"}
    for override in ({"reversible": False}, {"risk_level": "critical"}):
        definition = _template_definition(override)
        definition["steps"][1].pop("decision_authority", None)
        errors = [issue for issue in validate_template_v2(definition)
                  if issue["severity"] == "error"]
        assert errors == [], (override, errors)
        compiled = compile_template_v2(definition, mapping)
        decision = {step["id"]: step for step in compiled["steps"]}["S2"]
        assert decision["decision_authority"] == "ai"

    for override, code in (
        ({"decision_authority": "ai", "reversible": False},
         "ai_irreversible_decision"),
        ({"decision_authority": "ai", "risk_level": "critical"},
         "ai_critical_decision"),
    ):
        definition = _template_definition(override)
        codes = {issue["code"] for issue in validate_template_v2(definition)
                 if issue["severity"] == "error"}
        assert code in codes


def test_slice_plan_generated_steps_do_not_add_metadata_validation(
        tmp_path, monkeypatch):
    """#435 regression: generated-step insertion keeps legacy acceptance."""
    from anvil.services.workflow_definition import slice_plan
    from tests.conftest import advance_workflow as _advance

    conn = _projection_conn(tmp_path)
    try:
        wf = wf_service.create_workflow(
            conn, "T4", _legacy_slice_plan_definition())
        assert _advance(conn, wf) == ["P1"]

        def _legacy_generated(conn_, wf_, step_id, plan):
            execute_id = f"{step_id}.auth.execute"
            decide_id = f"{step_id}.auth.decide"
            return [
                {"id": execute_id, "title": "执行", "role": "developer",
                 "depends_on": [step_id], "source_step_id": step_id,
                 "cycle_key": "auth", "decision_authority": "robot",
                 "risk_level": "extreme", "reversible": "legacy",
                 "escalate": "not-a-list", "scope_paths": "src/",
                 "subagent_hint": "maybe", "evidence_required": "yes"},
                {"id": decide_id, "title": "决策", "role": "pm",
                 "kind": "decision", "depends_on": [execute_id],
                 "on_reject": [execute_id], "source_step_id": step_id,
                 "cycle_key": "auth", "decision_authority": "robot",
                 "risk_level": "extreme", "reversible": "legacy",
                 "decision_options": "approve", "escalate": "not-a-list"},
            ]

        monkeypatch.setattr(
            slice_plan, "_generated_steps_for_plan", _legacy_generated)
        wf = wf_service.apply_slice_plan(
            conn, wf["id"], "P1", "lead",
            {"slices": [{"id": "auth", "title": "认证模块"}]})

        execute_row = _projection_row(conn, wf["id"], "P1.auth.execute")
        decide_row = _projection_row(conn, wf["id"], "P1.auth.decide")
        assert execute_row == definition_contract.project_workflow_step_metadata(
            {}, kind="task")
        assert decide_row == definition_contract.project_workflow_step_metadata(
            {}, kind="decision")
    finally:
        conn.close()
