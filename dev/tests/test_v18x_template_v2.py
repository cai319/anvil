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
