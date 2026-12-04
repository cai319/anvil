"""v1.8x #214: Template v2 with Meeple and Logical Steps."""
from __future__ import annotations

import pytest

from anvil.db import connect
from anvil.services import roles as roles_service
from anvil.services import templates as templates_service
from anvil.services import workflow as workflow_service
from anvil.services.template_v2 import (
    compile_template_v2,
    migrate_legacy_template,
    template_read_model,
    validate_template_v2,
)
from anvil.util import ConflictError, now_iso

VALID = {
    "schema_version": 2,
    "meeple_slots": [
        {"meeple_key": "meeple_impl", "label": "实现者"},
        {"meeple_key": "meeple_verify", "label": "验证者"},
    ],
    "steps": [
        {
            "step_id": "S1",
            "kind": "split_plan",
            "title": "拆分",
            "meeple_slot": "meeple_impl",
        },
        {
            "step_id": "S2",
            "kind": "loop",
            "title": "交付",
            "split_plan_producer_step_id": "S1",
            "loop": {
                "loop_key": "L1",
                "loop_kind": "delivery",
                "body": [
                    {"logical_step_id": "L1_impl", "title": "实现",
                     "meeple_slot": "meeple_impl", "subagent_hint": False},
                    {"logical_step_id": "L1_verify", "title": "验证",
                     "meeple_slot": "meeple_verify", "depends_on": ["L1_impl"],
                     "subagent_hint": False},
                ],
            },
        },
    ],
}


def _conn(tmp_path):
    c = connect(str(tmp_path / "tpl.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','template','todo',?,?)", (now, now))
    for slug in ("developer", "tester"):
        roles_service.create(c, slug=slug, display_name=slug, definition={})
    c.commit()
    return c


def test_valid_v2_template_has_no_errors():
    assert [i for i in validate_template_v2(VALID) if i["severity"] == "error"] == []


def test_v2_rejects_role_and_cycle_fields():
    bad = dict(VALID)
    bad["role_slug"] = "developer"
    bad["cycles"] = ["C1"]
    issues = validate_template_v2(bad)
    codes = {i["code"] for i in issues}
    assert "forbidden_v2_field" in codes


def test_compile_v2_maps_meeple_and_keeps_cycles_deferred():
    compiled = compile_template_v2(
        VALID, {"meeple_impl": "developer", "meeple_verify": "tester"})
    by_id = {step["id"]: step for step in compiled["steps"]}
    assert by_id["S1"]["kind"] == "plan_slices"
    assert by_id["S1"]["role"] == "developer"
    loop = by_id["S2"]["loop"]
    assert loop["cycles"] == {"from_step": "S1"}
    assert loop["roles"] == {"L1_impl": "developer", "L1_verify": "tester"}
    assert [b["role"] for b in loop["body"]] == ["developer", "tester"]


def test_read_model_shows_meeple_and_logical_steps():
    model = template_read_model(VALID)
    assert model["has_roles"] is False
    assert model["has_cycles"] is False
    assert [s["meeple_key"] for s in model["meeple_slots"]] == [
        "meeple_impl", "meeple_verify"]
    loop = next(s for s in model["steps"] if s["step_id"] == "S2")
    assert [l["logical_step_id"] for l in loop["logical_steps"]] == [
        "L1_impl", "L1_verify"]


def test_legacy_role_slots_migrate_to_meeple(tmp_path):
    legacy = {
        "schema_version": 1,
        "role_slots": [
            {"key": "role_executor", "label": "执行者", "bound_role": "developer"},
        ],
        "steps": [{"id": "S1", "title": "x", "role_slot": "role_executor"}],
    }
    migrated = migrate_legacy_template(legacy)
    assert migrated["schema_version"] == 2
    assert migrated["meeple_slots"][0]["meeple_key"] == "meeple_executor"
    assert migrated["meeple_slots"][0]["suggested_roles"] == ["developer"]
    assert migrated["steps"][0]["meeple_slot"] == "meeple_executor"


def test_cli_validates_v2_template(tmp_path):
    import json
    from typer.testing import CliRunner
    from anvil_cli.main import app

    path = tmp_path / "template.json"
    path.write_text(json.dumps(VALID), encoding="utf-8")
    result = CliRunner().invoke(
        app, ["template", "validate", "--file", str(path), "--json"])
    assert result.exit_code == 0
    assert '"issues": []' in result.stdout


def test_publish_rollback_and_apply(tmp_path):
    conn = _conn(tmp_path)
    try:
        tpl = templates_service.create_template(
            conn, "v2 template", definition=VALID)
        published = templates_service.publish(conn, tpl["id"])
        assert published["published_version"] == 1
        assert published["draft"] is None

        templates_service.rollback_template(conn, tpl["id"], 1)
        assert templates_service.get_template(conn, tpl["id"])["draft"] is not None

        result = templates_service.apply_to_task(
            conn, "T1", tpl["id"], 1,
            {"meeple_impl": "developer", "meeple_verify": "tester"},
            actor="human")
        assert result["workflow"]["id"]
    finally:
        conn.close()


def test_workflow_creation_rejects_unbound_template_meeple(tmp_path):
    conn = _conn(tmp_path)
    try:
        with pytest.raises(ConflictError, match="unbound Meeple"):
            workflow_service.create_workflow(conn, "T1", {
                "steps": [{"id": "S1", "title": "implement", "role": "developer"}],
                "template": {
                    "id": "tpl", "version": 1, "name": "v2",
                    "meeple_keys": ["meeple_impl"],
                    "meeple_role_binding": {},
                },
            })
    finally:
        conn.close()


# ---- #257: canonical default_role + Role-field rejection ------------------


def _with_default_roles(default_field: str) -> dict:
    import copy
    definition = copy.deepcopy(VALID)
    definition["meeple_slots"] = [
        {"meeple_key": "meeple_impl", "label": "实现者",
         default_field: "developer"},
        {"meeple_key": "meeple_verify", "label": "验证者",
         default_field: "tester"},
    ]
    return definition


def test_default_role_is_used_as_default_binding():
    definition = _with_default_roles("default_role")
    assert [i for i in validate_template_v2(definition)
            if i["severity"] == "error"] == []
    compiled = compile_template_v2(definition, {})
    by_id = {step["id"]: step for step in compiled["steps"]}
    assert by_id["S1"]["role"] == "developer"
    assert by_id["S2"]["loop"]["roles"] == {
        "L1_impl": "developer", "L1_verify": "tester"}


def test_bound_role_remains_legacy_read_compatible():
    definition = _with_default_roles("bound_role")
    assert [i for i in validate_template_v2(definition)
            if i["severity"] == "error"] == []
    compiled = compile_template_v2(definition, {})
    assert compiled["steps"][0]["role"] == "developer"


def test_default_role_apply_fills_mapping_when_omitted(tmp_path):
    conn = _conn(tmp_path)
    try:
        definition = _with_default_roles("default_role")
        tpl = templates_service.create_template(
            conn, "default role template", definition=definition)
        templates_service.publish(conn, tpl["id"])
        result = templates_service.apply_to_task(
            conn, "T1", tpl["id"], 1, {}, actor="human")
        steps = {s["step_id"]: s for s in result["workflow"]["steps"]}
        assert steps["S1"]["role_slug"] == "developer"
    finally:
        conn.close()


def test_v2_rejects_concrete_role_fields_on_slots_steps_and_logical():
    import copy
    for path in ("slot", "step", "logical"):
        definition = copy.deepcopy(VALID)
        if path == "slot":
            definition["meeple_slots"][0]["role"] = "developer"
        elif path == "step":
            definition["steps"][0]["role_slug"] = "developer"
        else:
            definition["steps"][1]["loop"]["body"][0]["role"] = "developer"
        issues = validate_template_v2(definition)
        assert any(i["code"] == "forbidden_v2_field" for i in issues), path


# ---- #273: decision / gate / reviewer ------------------------------------


def _decision_template() -> dict:
    return {
        "schema_version": 2,
        "meeple_slots": [
            {"meeple_key": "meeple_impl", "label": "实现者"},
            {"meeple_key": "meeple_review", "label": "审核者"},
            {"meeple_key": "meeple_decide", "label": "决策者"},
        ],
        "steps": [
            {"step_id": "S1", "kind": "flat", "title": "实现",
             "meeple_slot": "meeple_impl", "reviewer_meeple": "meeple_review",
             "verifier_meeple": "meeple_review"},
            {"step_id": "S2", "kind": "decision", "title": "放行复核",
             "meeple_slot": "meeple_decide", "depends_on": ["S1"],
             "on_reject": ["S1"], "max_rework": 3,
             "decision_authority": "human", "risk_level": "high",
             "reversible": True, "decision_question": "是否放行？",
             "decision_options": [
                 {"decision": "approve", "label": "放行"},
                 {"decision": "reject", "label": "打回", "requires_note": True},
             ],
             "escalate": ["证据不足"], "evidence_required": True},
        ],
    }


def _codes(definition: dict) -> set[str]:
    return {i["code"] for i in validate_template_v2(definition)}


def _error_codes(definition: dict) -> set[str]:
    return {i["code"] for i in validate_template_v2(definition)
            if i["severity"] == "error"}


def test_v2_decision_compiles_with_metadata_and_reviewer():
    definition = _decision_template()
    assert [i for i in validate_template_v2(definition)
            if i["severity"] == "error"] == []
    compiled = compile_template_v2(definition, {
        "meeple_impl": "developer", "meeple_review": "tester",
        "meeple_decide": "reviewer",
    })
    by_id = {step["id"]: step for step in compiled["steps"]}
    assert by_id["S1"]["reviewer"] == "tester"
    decision = by_id["S2"]
    assert decision["kind"] == "decision"
    assert decision["role"] == "reviewer"
    assert decision["depends_on"] == ["S1"]
    assert decision["on_reject"] == ["S1"]
    assert decision["max_rework"] == 3
    assert decision["decision_authority"] == "human"
    assert decision["risk_level"] == "high"
    assert decision["reversible"] is True
    assert decision["decision_question"] == "是否放行？"
    assert decision["decision_options"][0]["decision"] == "approve"
    assert decision["escalate"] == ["证据不足"]
    assert decision["evidence_required"] is True


def test_v2_decision_requires_depends_on_and_on_reject():
    import copy
    for field in ("depends_on", "on_reject"):
        definition = _decision_template()
        definition["steps"][1].pop(field)
        assert _error_codes(definition), field


def test_v2_decision_rejects_gate_and_bad_reject_targets():
    import copy
    gated = _decision_template()
    gated["steps"][1]["gate"] = True
    assert "decision_gate_conflict" in _error_codes(gated)

    def reject_target(target):
        definition = _decision_template()
        definition["steps"][1]["on_reject"] = [target]
        return definition

    assert "unknown_on_reject_target" in _error_codes(reject_target("S9"))
    assert "on_reject_self" in _error_codes(reject_target("S2"))

    downstream = reject_target("S3")
    downstream["steps"].append({
        "step_id": "S3", "kind": "flat", "title": "下游",
        "meeple_slot": "meeple_impl", "depends_on": ["S2"],
    })
    assert "on_reject_not_ancestor" in _error_codes(downstream)

    definition = _decision_template()
    definition["steps"].append({
        "step_id": "S3", "kind": "flat", "title": "门",
        "meeple_slot": "meeple_impl", "gate": True,
        "reviewer_meeple": "meeple_review",
    })
    definition["steps"][1]["on_reject"] = ["S3"]
    assert "on_reject_gate" in _error_codes(definition)


def test_v2_decision_metadata_validated():
    import copy
    for field, value, code in (
        ("decision_authority", "robot", "invalid_decision_authority"),
        ("risk_level", "extreme", "invalid_risk_level"),
        ("decision_options", [{"decision": "maybe"}],
         "invalid_decision_option"),
        ("max_rework", -1, "invalid_decision_rework"),
    ):
        definition = _decision_template()
        definition["steps"][1][field] = value
        assert code in _error_codes(definition), field

    ai_irreversible = _decision_template()
    ai_irreversible["steps"][1].update(
        {"decision_authority": "ai", "reversible": False})
    assert "ai_irreversible_decision" in _error_codes(ai_irreversible)

    ai_critical = _decision_template()
    ai_critical["steps"][1].update(
        {"decision_authority": "ai", "risk_level": "critical"})
    assert "ai_critical_decision" in _error_codes(ai_critical)

    ai_gate = _decision_template()
    ai_gate["steps"][0].update({"gate": True, "decision_authority": "ai"})
    assert "ai_gate" in _error_codes(ai_gate)


def test_v2_gate_and_reviewer_compile_on_flat_step():
    definition = _decision_template()
    definition["steps"] = [definition["steps"][0]]
    definition["steps"][0].update({"gate": True, "decision_authority": "human"})
    compiled = compile_template_v2(definition, {
        "meeple_impl": "developer", "meeple_review": "tester"})
    step = compiled["steps"][0]
    assert step["gate"] is True
    assert step["reviewer"] == "tester"


def test_v2_review_refs_validated():
    import copy
    unknown = _decision_template()
    unknown["steps"][0]["reviewer_meeple"] = "meeple_missing"
    assert "unknown_meeple_ref" in _error_codes(unknown)

    conflicting = _decision_template()
    conflicting["meeple_slots"].append(
        {"meeple_key": "meeple_other", "label": "其他"})
    conflicting["steps"][0]["verifier_meeple"] = "meeple_other"
    assert "reviewer_verifier_conflict" in _error_codes(conflicting)

    same = _decision_template()
    same["steps"][0]["reviewer_meeple"] = "meeple_impl"
    same["steps"][0]["verifier_meeple"] = "meeple_impl"
    assert "reviewer_same_as_executor" in _error_codes(same)

    gate_without_reviewer = _decision_template()
    gate_without_reviewer["steps"] = [gate_without_reviewer["steps"][0]]
    gate_without_reviewer["steps"][0].update({
        "gate": True, "reviewer_meeple": None, "verifier_meeple": None})
    issues = validate_template_v2(gate_without_reviewer)
    assert "gate_without_reviewer" in {i["code"] for i in issues}
    assert "gate_without_reviewer" not in {
        i["code"] for i in issues if i["severity"] == "error"}


def test_v2_loop_logical_decision_and_reviewer_compile():
    definition = {
        "schema_version": 2,
        "meeple_slots": [
            {"meeple_key": "meeple_impl", "label": "实现者"},
            {"meeple_key": "meeple_review", "label": "审核者"},
            {"meeple_key": "meeple_decide", "label": "决策者"},
        ],
        "steps": [
            {"step_id": "S1", "kind": "split_plan", "title": "切片",
             "meeple_slot": "meeple_impl"},
            {"step_id": "S2", "kind": "loop", "title": "交付",
             "split_plan_producer_step_id": "S1",
             "loop": {"loop_key": "L1", "loop_kind": "delivery", "body": [
                 {"logical_step_id": "L1_impl", "kind": "task", "title": "实现",
                  "meeple_slot": "meeple_impl",
                  "reviewer_meeple": "meeple_review"},
                 {"logical_step_id": "L1_decide", "kind": "decision", "title": "决策",
                  "meeple_slot": "meeple_decide", "depends_on": ["L1_impl"],
                  "on_reject": ["L1_impl"], "decision_authority": "human",
                  "reviewer_meeple": "meeple_review"},
             ]}},
        ],
    }
    assert [i for i in validate_template_v2(definition)
            if i["severity"] == "error"] == []
    compiled = compile_template_v2(definition, {
        "meeple_impl": "developer", "meeple_review": "tester",
        "meeple_decide": "reviewer",
    })
    body = {item["id"]: item for item in compiled["steps"][1]["loop"]["body"]}
    assert body["L1_decide"]["kind"] == "decision"
    assert body["L1_decide"]["on_reject"] == ["L1_impl"]
    assert body["L1_decide"]["decision_authority"] == "human"
    assert body["L1_impl"]["reviewer"] == "tester"
    assert body["L1_impl"]["kind"] == "task"


def test_v2_loop_header_rejects_dead_review_fields():
    definition = {
        "schema_version": 2,
        "meeple_slots": [{"meeple_key": "meeple_impl", "label": "实现者"}],
        "steps": [
            {"step_id": "S1", "kind": "split_plan", "title": "切片",
             "meeple_slot": "meeple_impl"},
            {"step_id": "S2", "kind": "loop", "title": "交付",
             "split_plan_producer_step_id": "S1", "gate": True,
             "reviewer_meeple": "meeple_impl", "evidence_required": True,
             "loop": {"loop_key": "L1", "loop_kind": "delivery", "body": [
                 {"logical_step_id": "L1_a", "title": "a",
                  "meeple_slot": "meeple_impl"},
                 {"logical_step_id": "L1_b", "title": "b",
                  "meeple_slot": "meeple_impl", "depends_on": ["L1_a"]},
             ]}},
        ],
    }
    assert "loop_step_review_fields" in _error_codes(definition)


def test_v2_read_model_exposes_decision_and_review_fields():
    model = template_read_model(_decision_template())
    steps = {step["step_id"]: step for step in model["steps"]}
    assert steps["S1"]["reviewer_meeple"] == "meeple_review"
    assert steps["S1"]["verifier_meeple"] == "meeple_review"
    decision = steps["S2"]
    assert decision["kind"] == "decision"
    assert decision["on_reject"] == ["S1"]
    assert decision["decision_authority"] == "human"
    assert decision["decision_options"][0]["decision"] == "approve"


def test_apply_decision_template_creates_decision_steps(tmp_path):
    conn = _conn(tmp_path)
    try:
        definition = _decision_template()
        tpl = templates_service.create_template(
            conn, "decision template", definition=definition)
        templates_service.publish(conn, tpl["id"])
        result = templates_service.apply_to_task(
            conn, "T1", tpl["id"], 1,
            {"meeple_impl": "developer", "meeple_review": "tester",
             "meeple_decide": "tester"}, actor="human")
        steps = {s["step_id"]: s for s in result["workflow"]["steps"]}
        assert steps["S1"]["reviewer"] == "tester"
        assert steps["S2"]["kind"] == "decision"
        assert steps["S2"]["on_reject"] == ["S1"]
        assert steps["S2"]["decision_authority"] == "human"
        assert steps["S2"]["evidence_required"] is True
    finally:
        conn.close()
