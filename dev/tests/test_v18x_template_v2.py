"""v1.8x #214: Template v2 with Meeple and Logical Steps."""
from __future__ import annotations

import copy
import json

import pytest

from anvil.db import connect
from anvil.services import roles as roles_service
from anvil.services import tasks as tasks_service
from anvil.services import templates as templates_service
from anvil.services import workflow as workflow_service
from anvil.services.template_v2 import (
    compile_template_v2,
    concrete_to_template_v2,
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


# ---- #293: v2 templates can declare an acceptance decision ---------------

def test_v2_decision_template_can_declare_acceptance_step():
    definition = _decision_template()
    definition["steps"][1]["accepts_task"] = True
    assert [i for i in validate_template_v2(definition)
            if i["severity"] == "error"] == []
    compiled = compile_template_v2(definition, {
        "meeple_impl": "developer", "meeple_review": "tester",
        "meeple_decide": "reviewer",
    })
    decision = {s["id"]: s for s in compiled["steps"]}["S2"]
    assert decision["accepts_task"] is True


def test_v2_accepts_task_requires_decision_kind():
    definition = _decision_template()
    definition["steps"][0]["accepts_task"] = True
    assert "accepts_task_requires_decision" in _error_codes(definition)


def test_v2_accepts_task_requires_human_or_joint_authority():
    definition = _decision_template()
    decision = definition["steps"][1]
    decision["accepts_task"] = True
    decision["decision_authority"] = "ai"
    assert "accepts_task_authority" in _error_codes(definition)


def test_v2_accepts_task_must_be_boolean():
    definition = _decision_template()
    definition["steps"][1]["accepts_task"] = "yes"
    assert "accepts_task_boolean" in _error_codes(definition)


def test_v2_accepts_task_must_be_unique():
    definition = _decision_template()
    definition["steps"][1]["accepts_task"] = True
    definition["steps"].append({
        "step_id": "S3", "kind": "decision", "title": "第二次放行",
        "meeple_slot": "meeple_decide", "depends_on": ["S1"],
        "on_reject": ["S1"], "decision_authority": "human",
        "accepts_task": True,
    })
    assert "accepts_task_duplicate" in _error_codes(definition)


def test_v2_accepts_task_must_be_terminal():
    definition = _decision_template()
    definition["steps"][1]["accepts_task"] = True
    definition["steps"].append({
        "step_id": "S3", "kind": "flat", "title": "下游报告",
        "meeple_slot": "meeple_impl", "depends_on": ["S2"],
    })
    assert "accepts_task_non_terminal" in _error_codes(definition)


def test_v2_accepts_task_not_allowed_in_loop_body():
    definition = copy.deepcopy(VALID)
    definition["steps"][1]["loop"]["body"][1]["accepts_task"] = True
    assert "accepts_task_loop_body" in _error_codes(definition)


def test_v2_loop_body_gate_is_rejected():
    definition = copy.deepcopy(VALID)
    definition["steps"][1]["loop"]["body"][0]["gate"] = True
    assert "loop_body_gate" in _error_codes(definition)


def test_v2_accepts_task_not_allowed_on_loop_header():
    definition = copy.deepcopy(VALID)
    definition["steps"][1]["accepts_task"] = True
    assert "loop_step_review_fields" in _error_codes(definition)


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


def test_concrete_acceptance_workflow_converts_to_template_v2():
    concrete = {
        "steps": [
            {"id": "S1", "title": "执行审计", "role": "developer"},
            {"id": "D", "title": "放行复核", "role": "reviewer",
             "kind": "decision", "depends_on": ["S1"], "on_reject": ["S1"],
             "decision_authority": "human", "accepts_task": True},
        ],
    }
    converted = concrete_to_template_v2(concrete)
    decision = next(step for step in converted["steps"]
                    if step.get("kind") == "decision")
    assert decision["accepts_task"] is True
    assert [i for i in validate_template_v2(converted)
            if i["severity"] == "error"] == []


def test_seed_prompt_hides_accepts_task_while_flag_off(tmp_path):
    """A pre-existing seed template must not leak the marker when the flag is off."""
    from anvil import config

    conn = _conn(tmp_path)
    try:
        definition = _decision_template()
        definition["steps"][1]["accepts_task"] = True
        tpl = templates_service.create_template(
            conn, "审计种子", definition=definition, use_mode="seed")
        templates_service.publish(conn, tpl["id"])
        task = tasks_service.create(conn, title="审计任务")
        templates_service.set_plan_seed(conn, task["id"], tpl["id"], None)

        config.ACCEPTANCE_STEP_ENABLED = False
        text = templates_service.render_seed_for_prompt(
            conn, tasks_service.get(conn, task["id"]))
        assert "accepts_task" not in text

        config.ACCEPTANCE_STEP_ENABLED = True
        text = templates_service.render_seed_for_prompt(
            conn, tasks_service.get(conn, task["id"]))
        assert "accepts_task" in text
    finally:
        conn.close()


def test_enabling_acceptance_flag_installs_builtin_template(tmp_path):
    from anvil.services import features as features_service

    conn = _conn(tmp_path)
    try:
        features_service.set_flag(conn, "acceptance_step", True, actor="human")
        rows = conn.execute(
            "SELECT id FROM workflow_templates "
            "WHERE json_extract(source_ref_json, '$.builtin')=?",
            (templates_service.BUILTIN_AUDIT_TEMPLATE_KEY,)).fetchall()
        assert len(rows) == 1
    finally:
        conn.close()


# ---- #293: built-in audit template rollout --------------------------------

def test_builtin_templates_are_absent_when_flag_off(tmp_path):
    from anvil import config

    conn = _conn(tmp_path)
    try:
        config.ACCEPTANCE_STEP_ENABLED = False
        assert templates_service.ensure_builtin_templates(conn) == []
        assert conn.execute(
            "SELECT COUNT(*) FROM workflow_templates").fetchone()[0] == 0
    finally:
        conn.close()


def test_builtin_audit_template_uses_acceptance_step_when_flag_on(tmp_path):
    from anvil import config

    conn = _conn(tmp_path)
    try:
        config.ACCEPTANCE_STEP_ENABLED = True
        created = templates_service.ensure_builtin_templates(conn)
        assert len(created) == 1
        template = templates_service.get_template(conn, created[0]["id"])
        assert template["published_version"] == 1
        version = templates_service.get_version(
            conn, template["id"], template["published_version"])
        decision = next(
            step for step in version["definition"]["steps"]
            if step.get("kind") == "decision")
        assert decision["accepts_task"] is True
        assert decision["decision_authority"] in ("human", "joint")
        compiled = templates_service.compile_definition(
            version["definition"],
            {"meeple_auditor": "developer", "meeple_reviewer": "tester",
             "meeple_releaser": "reviewer"})
        compiled_decision = next(
            step for step in compiled["steps"]
            if step.get("kind") == "decision")
        assert compiled_decision["accepts_task"] is True
        # Idempotent on later boots.
        assert templates_service.ensure_builtin_templates(conn) == []
    finally:
        conn.close()


def test_partially_installed_builtin_template_is_repaired(tmp_path):
    """A failed first publish leaves a draft; later boots must finish it."""
    from anvil import config

    conn = _conn(tmp_path)
    try:
        config.ACCEPTANCE_STEP_ENABLED = True
        # Simulate a publish failure during the first install: the template row
        # and its draft version exist, but nothing is published.
        created = templates_service.create_template(
            conn,
            name=templates_service.BUILTIN_AUDIT_TEMPLATE_NAME,
            definition=copy.deepcopy(templates_service.BUILTIN_AUDIT_TEMPLATE),
            created_by="system",
            source_kind="builtin",
            source_ref={"builtin": templates_service.BUILTIN_AUDIT_TEMPLATE_KEY},
        )
        assert created["published_version"] is None
        assert created["draft_version"] == 1

        repaired = templates_service.ensure_builtin_templates(conn)
        assert len(repaired) == 1
        template = templates_service.get_template(conn, created["id"])
        assert template["published_version"] == 1
        assert template["draft_version"] is None
        assert conn.execute(
            "SELECT COUNT(*) FROM workflow_templates").fetchone()[0] == 1
        # Now that it is fully installed, later boots are no-ops.
        assert templates_service.ensure_builtin_templates(conn) == []
    finally:
        conn.close()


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
        ("max_rework", -2, "invalid_decision_rework"),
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


def test_v2_verifier_and_board_reviewer_compile_to_distinct_layers():
    definition = {
        "schema_version": 2,
        "meeple_slots": [
            {"meeple_key": "meeple_impl", "label": "实现者"},
            {"meeple_key": "meeple_verify", "label": "步骤验证者"},
            {"meeple_key": "meeple_board", "label": "问题板审查者"},
        ],
        "steps": [{
            "step_id": "S1", "kind": "flat", "title": "实现",
            "meeple_slot": "meeple_impl",
            "verifier_meeple": "meeple_verify",
            "reviewer_meeple": "meeple_board",
        }],
    }
    assert [i for i in validate_template_v2(definition)
            if i["severity"] == "error"] == []
    compiled = compile_template_v2(definition, {
        "meeple_impl": "developer",
        "meeple_verify": "tester",
        "meeple_board": "auditor",
    })
    assert compiled["steps"][0]["reviewer"] == "tester"
    assert compiled["board_reviewer_roles"] == ["auditor"]


def test_v2_subagent_hint_compiles_on_non_loop_steps():
    definition = {
        "schema_version": 2,
        "meeple_slots": [{"meeple_key": "meeple_impl", "label": "实现者"}],
        "steps": [
            {"step_id": "P1", "kind": "split_plan", "title": "切片",
             "meeple_slot": "meeple_impl", "subagent_hint": True},
            {"step_id": "S1", "kind": "flat", "title": "实现",
             "meeple_slot": "meeple_impl", "subagent_hint": False},
            {"step_id": "S2", "kind": "decision", "title": "决策",
             "meeple_slot": "meeple_impl", "depends_on": ["S1"],
             "on_reject": ["S1"], "decision_authority": "human",
             "subagent_hint": True},
        ],
    }
    assert [i for i in validate_template_v2(definition)
            if i["severity"] == "error"] == []
    compiled = compile_template_v2(definition, {"meeple_impl": "developer"})
    by_id = {step["id"]: step for step in compiled["steps"]}
    assert by_id["P1"]["subagent_hint"] is True
    assert by_id["S1"]["subagent_hint"] is False
    assert by_id["S2"]["subagent_hint"] is True


def test_contract_verifier_uses_only_verifier_meeple():
    from anvil.services.workflow_contract import _resolved_verifier

    bindings = {"meeple_verify": "tester", "meeple_board": "auditor"}
    assert _resolved_verifier(
        {"verifier_meeple": "meeple_verify",
         "reviewer_meeple": "meeple_board"}, bindings) == "tester"
    # A board reviewer never resolves to the step verifier.
    assert _resolved_verifier(
        {"reviewer_meeple": "meeple_board"}, bindings) is None
    # Concrete compiled definitions keep the stored `reviewer` field.
    assert _resolved_verifier({"reviewer": "tester"}, {}) == "tester"


def test_v2_review_refs_validated():
    unknown = _decision_template()
    unknown["steps"][0]["reviewer_meeple"] = "meeple_missing"
    assert "unknown_meeple_ref" in _error_codes(unknown)

    # verifier_meeple and reviewer_meeple are distinct layers and need not match.
    distinct = _decision_template()
    distinct["meeple_slots"].append(
        {"meeple_key": "meeple_other", "label": "其他"})
    distinct["steps"][0]["verifier_meeple"] = "meeple_other"
    assert "reviewer_verifier_conflict" not in _error_codes(distinct)
    assert [i for i in validate_template_v2(distinct)
            if i["severity"] == "error"] == []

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
                  "verifier_meeple": "meeple_review"},
                 {"logical_step_id": "L1_decide", "kind": "decision", "title": "决策",
                  "meeple_slot": "meeple_decide", "depends_on": ["L1_impl"],
                  "on_reject": ["L1_impl"], "decision_authority": "human",
                  "verifier_meeple": "meeple_review"},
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


def test_apply_template_registers_board_reviewers_on_task(tmp_path):
    conn = _conn(tmp_path)
    try:
        roles_service.create(conn, slug="reviewer", display_name="reviewer",
                             definition={})
        conn.execute(
            "UPDATE tasks SET issue_board_enabled=1 WHERE id='T1'")
        conn.commit()
        definition = _decision_template()
        # meeple_decide is also the decision step role, so the board reviewer
        # is covered by the workflow and independent from the implementer.
        definition["steps"][0]["reviewer_meeple"] = "meeple_decide"
        tpl = templates_service.create_template(
            conn, "board reviewer template", definition=definition)
        templates_service.publish(conn, tpl["id"])
        templates_service.apply_to_task(
            conn, "T1", tpl["id"], 1,
            {"meeple_impl": "developer", "meeple_review": "reviewer",
             "meeple_decide": "reviewer"}, actor="human")
        task = tasks_service.get(conn, "T1")
        assert "reviewer" in task["board_reviewer_roles"]
    finally:
        conn.close()


# ---- #274: concrete workflow -> v2 template conversion --------------------


CURRENT_DRAFT = {
    "steps": [
        {"id": "S1", "kind": "plan_slices", "role": "picky-pm",
         "title": "项目盘点与切片计划"},
        {
            "id": "S2", "title": "逐切片独立复审与复现",
            "role": "web-game-developer", "depends_on": ["S1"],
            "loop": {
                "kind": "delivery",
                "cycles": {"from_step": "S1"},
                "body": [
                    {"id": "audit", "role": "web-game-developer",
                     "title": "独立审查与发现记录",
                     "entry": ["拿到切片清单"],
                     "acceptance": ["每个切片都有审查记录"],
                     "subagent_hint": True},
                    {"id": "verify", "role": "web-game-designer",
                     "title": "独立复现与误报校验", "depends_on": ["audit"],
                     "entry": ["收到审查记录"], "acceptance": ["误报已标记"]},
                    {"id": "decide", "role": "picky-pm",
                     "title": "切片结论决策", "depends_on": ["verify"],
                     "entry": ["拿到复现结论"], "acceptance": ["切片结论明确"]},
                ],
            },
        },
        {"id": "S3", "role": "web-game-developer",
         "title": "全量发现清单冻结", "depends_on": ["S2"]},
        {"id": "S4", "role": "report-collector",
         "title": "交叉对比与第二意见报告", "depends_on": ["S3"]},
        # 当前待审草案的 S5 没有声明依赖/打回目标；转换要补全而非丢弃 decision。
        {"id": "S5", "kind": "decision", "role": "picky-pm",
         "title": "报告质量与放行复核"},
    ],
}


def test_concrete_to_v2_preserves_current_draft_shape():
    warnings: list[str] = []
    definition = concrete_to_template_v2(CURRENT_DRAFT, warnings=warnings)
    assert definition["schema_version"] == 2
    assert [i for i in validate_template_v2(definition)
            if i["severity"] == "error"] == []

    slots = {slot["meeple_key"]: slot for slot in definition["meeple_slots"]}
    assert slots["meeple_picky_pm"]["default_role"] == "picky-pm"
    assert slots["meeple_web_game_developer"]["default_role"] == "web-game-developer"
    assert slots["meeple_web_game_designer"]["default_role"] == "web-game-designer"
    assert slots["meeple_report_collector"]["default_role"] == "report-collector"
    # 同一 Role 复用同一 Meeple slot。
    assert len([key for key, slot in slots.items()
                if slot["default_role"] == "picky-pm"]) == 1

    steps = {step["step_id"]: step for step in definition["steps"]}
    assert steps["S1"]["kind"] == "split_plan"
    assert steps["S1"]["meeple_slot"] == "meeple_picky_pm"
    assert steps["S2"]["kind"] == "loop"
    assert steps["S2"]["split_plan_producer_step_id"] == "S1"
    assert [item["logical_step_id"] for item in steps["S2"]["loop"]["body"]] == [
        "audit", "verify", "decide"]
    assert [item["meeple_slot"] for item in steps["S2"]["loop"]["body"]] == [
        "meeple_web_game_developer", "meeple_web_game_designer", "meeple_picky_pm"]
    assert steps["S2"]["loop"]["body"][0]["subagent_hint"] is True
    assert steps["S5"]["kind"] == "decision"
    assert steps["S5"]["meeple_slot"] == "meeple_picky_pm"
    assert steps["S5"]["depends_on"] == ["S4"]
    assert steps["S5"]["on_reject"] == ["S4"]
    # 决策步骤未显式给上限时默认不限（-1），与当前规划默认一致。
    assert steps["S5"]["max_rework"] == -1
    assert any("S5" in warning for warning in warnings)


def test_concrete_to_v2_preserves_subagent_hint_on_non_loop_steps():
    tree = {
        "steps": [
            {"id": "P1", "kind": "plan_slices", "role": "dev",
             "title": "切片", "subagent_hint": True},
            {"id": "S1", "role": "dev", "title": "实现",
             "depends_on": ["P1"], "subagent_hint": False},
            {"id": "S2", "kind": "decision", "role": "pm", "title": "决策",
             "depends_on": ["S1"], "on_reject": ["S1"],
             "decision_authority": "human", "subagent_hint": True},
        ],
    }
    definition = concrete_to_template_v2(tree)
    steps = {step["step_id"]: step for step in definition["steps"]}
    assert steps["P1"]["subagent_hint"] is True
    assert steps["S1"]["subagent_hint"] is False
    assert steps["S2"]["subagent_hint"] is True
    compiled = compile_template_v2(definition, {})
    by_id = {step["id"]: step for step in compiled["steps"]}
    assert by_id["P1"]["subagent_hint"] is True
    assert by_id["S1"]["subagent_hint"] is False
    assert by_id["S2"]["subagent_hint"] is True


def test_concrete_to_v2_roundtrip_compile_keeps_loop_decision_and_roles():
    definition = concrete_to_template_v2(CURRENT_DRAFT)
    compiled = compile_template_v2(definition, {})
    steps = {step["id"]: step for step in compiled["steps"]}

    assert steps["S1"]["kind"] == "plan_slices"
    assert steps["S1"]["role"] == "picky-pm"
    loop = steps["S2"]["loop"]
    assert loop["cycles"] == {"from_step": "S1"}
    assert [item["id"] for item in loop["body"]] == ["audit", "verify", "decide"]
    assert [item["role"] for item in loop["body"]] == [
        "web-game-developer", "web-game-designer", "picky-pm"]
    assert loop["body"][0]["entry"] == ["拿到切片清单"]
    assert loop["body"][0]["acceptance"] == ["每个切片都有审查记录"]
    assert steps["S5"]["kind"] == "decision"
    assert steps["S5"]["role"] == "picky-pm"
    assert steps["S5"]["on_reject"] == ["S4"]

    # 再转一次：运行时 concrete（compile 输出）仍是可转换的同一棵树。
    again = concrete_to_template_v2(compiled)
    again_steps = {step["step_id"]: step for step in again["steps"]}
    assert again_steps["S2"]["split_plan_producer_step_id"] == "S1"
    assert [item["meeple_slot"] for item in again_steps["S2"]["loop"]["body"]] == [
        item["meeple_slot"] for item in definition["steps"][1]["loop"]["body"]]
    assert again_steps["S5"]["kind"] == "decision"


def test_concrete_to_v2_supports_multiple_split_plan_and_loop_steps():
    tree = {
        "steps": [
            {"id": "P1", "kind": "plan_slices", "role": "dev", "title": "切片一"},
            {"id": "L1", "depends_on": ["P1"], "title": "循环一", "loop": {
                "kind": "delivery", "cycles": {"from_step": "P1"}, "body": [
                    {"id": "a1", "role": "dev", "title": "执行一"},
                    {"id": "a2", "role": "tester", "title": "验证一",
                     "depends_on": ["a1"]},
                ]}},
            {"id": "P2", "kind": "plan_slices", "role": "dev", "title": "切片二",
             "depends_on": ["L1"]},
            {"id": "L2", "depends_on": ["P2"], "title": "循环二", "loop": {
                "kind": "delivery", "cycles": {"from_step": "P2"}, "body": [
                    {"id": "b1", "role": "dev", "title": "执行二"},
                    {"id": "b2", "role": "tester", "title": "验证二",
                     "depends_on": ["b1"]},
                ]}},
        ],
    }
    definition = concrete_to_template_v2(tree)
    assert [i for i in validate_template_v2(definition)
            if i["severity"] == "error"] == []
    kinds = [step.get("kind") for step in definition["steps"]]
    assert kinds.count("split_plan") == 2
    assert kinds.count("loop") == 2
    compiled = compile_template_v2(definition, {})
    loops = [step for step in compiled["steps"] if "loop" in step]
    assert [loop["loop"]["cycles"] for loop in loops] == [
        {"from_step": "P1"}, {"from_step": "P2"}]


def test_concrete_to_v2_converts_legacy_top_level_loop():
    tree = {
        "steps": [{"id": "P1", "kind": "plan_slices", "role": "dev",
                   "title": "切片计划"}],
        "loop": {
            "from": "P1",
            "execute": {"role": "dev", "title": "执行"},
            "verify": {"role": "tester", "title": "验证"},
            "decide": {"role": "pm", "title": "决策", "max_rework": 2},
        },
    }
    definition = concrete_to_template_v2(tree)
    assert [i for i in validate_template_v2(definition)
            if i["severity"] == "error"] == []
    loop_step = next(step for step in definition["steps"]
                     if step.get("kind") == "loop")
    assert loop_step["split_plan_producer_step_id"] == "P1"
    assert [item["logical_step_id"] for item in loop_step["loop"]["body"]] == [
        "execute", "verify", "decide"]
    assert loop_step["loop"]["body"][-1]["kind"] == "decision"
    compiled = compile_template_v2(definition, {})
    legacy = next(step for step in compiled["steps"] if "loop" in step)
    assert legacy["loop"]["cycles"] == {"from_step": "P1"}


def test_concrete_to_v2_rejects_unsupported_cycles_source():
    tree = {
        "steps": [
            {"id": "S1", "kind": "plan_slices", "role": "dev"},
            {"id": "S2", "title": "循环", "loop": {
                "kind": "delivery", "cycles": {"artifact": "latest"},
                "body": [{"id": "a", "role": "dev", "title": "a"},
                         {"id": "b", "role": "dev", "title": "b",
                          "depends_on": ["a"]}],
            }},
        ],
    }
    with pytest.raises(ConflictError, match="artifact"):
        concrete_to_template_v2(tree)


def test_concrete_to_v2_synthesizes_missing_decision_edges():
    tree = {
        "steps": [
            {"id": "S1", "role": "dev", "title": "实现"},
            {"id": "S2", "kind": "decision", "role": "pm", "title": "决策"},
        ],
    }
    definition = concrete_to_template_v2(tree)
    decision = definition["steps"][1]
    assert decision["depends_on"] == ["S1"]
    assert decision["on_reject"] == ["S1"]


def test_concrete_to_v2_preserves_gate_reviewer_and_decision_meta():
    tree = {
        "steps": [
            {"id": "S1", "role": "dev", "title": "实现",
             "reviewer": "tester", "entry": ["基线为绿"]},
            {"id": "S2", "kind": "decision", "role": "pm", "title": "放行",
             "depends_on": ["S1"], "on_reject": ["S1"], "max_rework": 3,
             "decision_authority": "human", "risk_level": "high",
             "reversible": True, "decision_question": "是否放行？",
             "decision_options": [
                 {"decision": "approve", "label": "放行"},
                 {"decision": "reject", "label": "打回", "requires_note": True},
             ],
             "escalate": ["证据不足"], "evidence_required": True},
            {"id": "S3", "role": "dev", "title": "人工复核门",
             "depends_on": ["S2"], "gate": True, "reviewer": "tester"},
        ],
    }
    definition = concrete_to_template_v2(tree)
    assert [i for i in validate_template_v2(definition)
            if i["severity"] == "error"] == []
    steps = {step["step_id"]: step for step in definition["steps"]}
    assert steps["S1"]["verifier_meeple"] == "meeple_tester"
    assert steps["S3"]["gate"] is True
    assert steps["S3"]["verifier_meeple"] == "meeple_tester"
    decision = steps["S2"]
    assert decision["kind"] == "decision"
    assert decision["decision_authority"] == "human"
    assert decision["risk_level"] == "high"
    assert decision["decision_question"] == "是否放行？"
    assert decision["decision_options"][0]["decision"] == "approve"
    assert decision["escalate"] == ["证据不足"]
    assert decision["evidence_required"] is True

    compiled = compile_template_v2(definition, {})
    by_id = {step["id"]: step for step in compiled["steps"]}
    assert by_id["S1"]["reviewer"] == "tester"
    assert by_id["S3"]["gate"] is True
    assert by_id["S3"]["reviewer"] == "tester"
    assert by_id["S2"]["kind"] == "decision"
    assert by_id["S2"]["decision_authority"] == "human"
    assert by_id["S2"]["on_reject"] == ["S1"]


# ---- #275: v1 legacy template migration ----------------------------------

LEGACY_V1 = {
    "schema_version": 1,
    "role_slots": [
        {"key": "role_lead", "label": "负责人", "role": "lead",
         "bound_role": "pm"},
        {"key": "role_executor", "label": "执行", "role": "executor",
         "bound_role": "developer"},
        {"key": "role_verifier", "label": "验证", "role": "verifier",
         "bound_role": "tester"},
    ],
    "steps": [
        {"id": "P1", "title": "切片计划", "kind": "plan_slices",
         "role_slot": "role_lead", "depends_on": [], "acceptance": ["切片清单"]},
        {"id": "F1", "title": "报告", "role_slot": "role_lead",
         "depends_on": ["P1"], "acceptance": ["完成"]},
    ],
    "loop": {
        "from": "P1",
        "scope": {"role_slot": "role_lead", "title": "范围"},
        "execute": {"role_slot": "role_executor", "title": "执行"},
        "verify": {"role_slot": "role_verifier", "title": "验证"},
        "fix": {"role_slot": "role_executor", "title": "修复"},
        "verify2": {"role_slot": "role_verifier", "title": "复验"},
        "decide": {"role_slot": "role_lead", "title": "决策", "max_rework": 2},
    },
    "feedback_rules": ["反馈规则"],
    "verification": [{"cell": "c", "method": "m",
                      "verifier_slot": "role_verifier"}],
}


def test_migrate_legacy_loop_to_v2_logical_steps():
    import copy
    original = copy.deepcopy(LEGACY_V1)
    warnings: list[str] = []
    migrated = migrate_legacy_template(LEGACY_V1, warnings=warnings)
    assert [i for i in validate_template_v2(migrated)
            if i["severity"] == "error"] == []
    assert migrated["schema_version"] == 2
    assert {slot["meeple_key"] for slot in migrated["meeple_slots"]} == {
        "meeple_lead", "meeple_executor", "meeple_verifier"}
    steps = {step["step_id"]: step for step in migrated["steps"]}
    assert steps["P1"]["kind"] == "split_plan"
    assert steps["P1"]["meeple_slot"] == "meeple_lead"
    assert steps["F1"]["kind"] == "flat"
    loop_step = next(step for step in migrated["steps"]
                     if step["kind"] == "loop")
    assert loop_step["split_plan_producer_step_id"] == "P1"
    body = loop_step["loop"]["body"]
    assert [item["logical_step_id"] for item in body] == [
        "scope", "execute", "verify", "fix", "verify2", "decide"]
    assert body[-1]["kind"] == "decision"
    assert body[-1]["depends_on"] == ["verify2"]
    assert body[-1]["on_reject"] == ["scope"]
    assert any("feedback_rules" in w for w in warnings)
    assert any("verification" in w for w in warnings)
    # 迁移绝不能原地修改来源 v1 definition。
    assert LEGACY_V1 == original


def test_migrate_legacy_preserves_gate_and_reviewer():
    legacy = {
        "schema_version": 1,
        "role_slots": [
            {"key": "role_exec", "label": "执行", "bound_role": "developer"},
            {"key": "role_rev", "label": "审核", "bound_role": "tester"},
        ],
        "steps": [{
            "id": "S1", "title": "x", "role_slot": "role_exec",
            "reviewer_slot": "role_rev", "gate": True,
        }],
    }
    migrated = migrate_legacy_template(legacy)
    assert [i for i in validate_template_v2(migrated)
            if i["severity"] == "error"] == []
    step = migrated["steps"][0]
    assert step["gate"] is True
    assert step["verifier_meeple"] == "meeple_rev"


def test_migrate_legacy_plan_slices_without_loop_becomes_split_plan():
    legacy = {
        "schema_version": 1,
        "role_slots": [{"key": "role_lead", "label": "负责人"}],
        "steps": [{"id": "P1", "title": "切片", "kind": "plan_slices",
                   "role_slot": "role_lead"}],
    }
    migrated = migrate_legacy_template(legacy)
    assert migrated["steps"][0]["kind"] == "split_plan"
    assert [i for i in validate_template_v2(migrated)
            if i["severity"] == "error"] == []


def test_migrate_legacy_rejects_missing_step_role():
    legacy = {
        "schema_version": 1,
        "role_slots": [{"key": "role_lead", "label": "负责人"}],
        "steps": [{"id": "S1", "title": "无角色"}],
    }
    with pytest.raises(ConflictError, match="role_slot"):
        migrate_legacy_template(legacy)


def test_migrate_template_to_v2_creates_draft_and_keeps_published(tmp_path):
    conn = _conn(tmp_path)
    try:
        tpl = templates_service.create_template(
            conn, "legacy v1", definition=LEGACY_V1)
        published = templates_service.publish(conn, tpl["id"])
        published_definition = published["published"]["definition"]
        assert published["published_version"] == 1

        result = templates_service.migrate_template_to_v2(conn, tpl["id"])
        assert result["draft"]["definition"]["schema_version"] == 2
        assert isinstance(result["migration_warnings"], list)
        assert result["migration_warnings"]

        reloaded = templates_service.get_template(conn, tpl["id"])
        assert reloaded["published_version"] == 1
        assert reloaded["published"]["definition"] == published_definition
        assert reloaded["draft"]["definition"]["schema_version"] == 2
    finally:
        conn.close()


def test_missing_schema_version_is_legacy_in_detail_and_list(tmp_path):
    conn = _conn(tmp_path)
    try:
        legacy = {
            "role_slots": [
                {"key": "role_exec", "label": "执行", "bound_role": "developer"},
            ],
            "steps": [{"id": "S1", "title": "x", "role_slot": "role_exec"}],
        }
        tpl = templates_service.create_template(
            conn, "legacy without schema_version", definition=legacy)
        detail = templates_service.get_template(conn, tpl["id"])
        assert detail["schema_version"] is None
        assert detail["legacy"] is True
        rows = templates_service.list_templates(conn)
        assert next(row for row in rows if row["id"] == tpl["id"])["legacy"] is True

        migrated = templates_service.migrate_template_to_v2(conn, tpl["id"])
        assert migrated["draft"]["definition"]["schema_version"] == 2
        # Detail and list both stop reporting legacy after migration.
        detail = templates_service.get_template(conn, tpl["id"])
        assert detail["schema_version"] == 2
        assert detail["legacy"] is False
        rows = templates_service.list_templates(conn)
        assert next(row for row in rows if row["id"] == tpl["id"])["legacy"] is False
    finally:
        conn.close()


def test_import_definition_defaults_to_legacy_v1(tmp_path):
    conn = _conn(tmp_path)
    try:
        definition = {
            "steps": [{"id": "S1", "title": "实现", "role": "developer"}],
        }
        result = templates_service.import_definition(
            conn, definition, source_kind="manual", source_ref={},
            name="generic import")
        assert result["draft"]["definition"]["schema_version"] == 1
        # Draft/workflow imports keep the explicit v2 default.
        imported = templates_service.import_definition(
            conn, definition, source_kind="import_draft", source_ref={},
            name="draft import", target_schema_version=2)
        assert imported["draft"]["definition"]["schema_version"] == 2
    finally:
        conn.close()


def test_migrate_template_to_v2_failure_keeps_v1_definition(tmp_path):
    import json

    conn = _conn(tmp_path)
    try:
        tpl = templates_service.create_template(
            conn, "legacy v1", definition=LEGACY_V1)
        bad = {
            "schema_version": 1,
            "role_slots": [{"key": "role_lead", "label": "负责人"}],
            "steps": [{"id": "S1", "title": "缺少角色的步骤"}],
        }
        conn.execute(
            "UPDATE workflow_template_versions SET definition_json=? "
            "WHERE template_id=? AND version=1",
            (json.dumps(bad), tpl["id"]))
        conn.commit()

        with pytest.raises(ConflictError, match="role_slot"):
            templates_service.migrate_template_to_v2(conn, tpl["id"])

        row = conn.execute(
            "SELECT definition_json FROM workflow_template_versions "
            "WHERE template_id=? AND version=1", (tpl["id"],)).fetchone()
        assert json.loads(row["definition_json"]) == bad
    finally:
        conn.close()


def test_migrate_template_to_v2_rejects_v2_template(tmp_path):
    conn = _conn(tmp_path)
    try:
        tpl = templates_service.create_template(conn, "v2", definition=VALID)
        with pytest.raises(ConflictError, match="already v2|已经是 v2"):
            templates_service.migrate_template_to_v2(conn, tpl["id"])
    finally:
        conn.close()


def test_v1_template_preserves_step_level_loop_body():
    """#271: a v1 template can carry a concrete step-level loop body."""
    definition = {
        "schema_version": 1,
        "role_slots": [
            {"key": "role_pm", "label": "PM", "role": "picky-pm"},
            {"key": "role_dev", "label": "开发", "role": "web-game-developer"},
        ],
        "steps": [
            {"id": "S1", "title": "切片计划", "kind": "plan_slices",
             "role_slot": "role_pm"},
            {"id": "S2", "title": "逐切片复审", "role_slot": "role_pm",
             "loop": {
                 "kind": "delivery",
                 "entry": ["S1 已产出 cycle 列表"],
                 "acceptance": ["每个 cycle 均有结论"],
                 "cycles": {"from_step": "S1"},
                 "body": [
                     {"id": "audit", "title": "审查", "role_slot": "role_dev",
                      "entry": ["基线可读"], "acceptance": ["发现已记录"]},
                     {"id": "decide", "title": "决策", "role_slot": "role_pm"},
                 ],
             }},
        ],
    }
    assert templates_service.used_slot_keys(definition) == {"role_pm", "role_dev"}
    compiled = templates_service.compile_definition(
        definition, {"role_pm": "picky-pm", "role_dev": "web-game-developer"})
    loop = compiled["steps"][1]["loop"]
    body = loop["body"]
    assert loop["entry"] == ["S1 已产出 cycle 列表"]
    assert loop["acceptance"] == ["每个 cycle 均有结论"]
    assert body[0]["entry"] == ["基线可读"]
    assert body[0]["acceptance"] == ["发现已记录"]
    assert [item["role"] for item in body] == ["web-game-developer", "picky-pm"]
    assert loop["cycles"] == {"from_step": "S1"}
    assert "role_slot" not in json.dumps(compiled)
