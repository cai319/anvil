"""v1.88.0 #472: Template v2 compile preserves work content and binding rules."""
from __future__ import annotations

import pytest

from anvil.db import connect
from anvil.services import roles as roles_service
from anvil.services import workflow_contract
from anvil.services.template_v2 import compile_template_v2
from anvil.util import ConflictError, now_iso


def test_compile_v2_preserves_instructions_and_workflow_fields():
    definition = {
        "schema_version": 2,
        "meeple_slots": [
            {"meeple_key": "meeple_impl", "label": "实现者"},
            {"meeple_key": "meeple_verify", "label": "验证者"},
        ],
        "steps": [
            {
                "step_id": "S1",
                "kind": "flat",
                "title": "实现",
                "instructions": "编写实现并自测",
                "contract": "不得修改公共 API",
                "scope_paths": ["src/a.py"],
                "brief_refs": [1],
                "meeple_slot": "meeple_impl",
                "verifier_meeple": "meeple_verify",
                "entry": ["需求已确认"],
                "acceptance": ["功能完成"],
                "subagent_hint": False,
            },
            {
                "step_id": "P1",
                "kind": "split_plan",
                "title": "切片",
                "instructions": "盘点并切分",
                "meeple_slot": "meeple_impl",
                "depends_on": ["S1"],
                "subagent_hint": False,
            },
            {
                "step_id": "L1",
                "kind": "loop",
                "title": "交付",
                "instructions": "按切片循环交付",
                "split_plan_producer_step_id": "P1",
                "depends_on": ["P1"],
                "loop": {
                    "loop_key": "L1",
                    "loop_kind": "delivery",
                    "body": [
                        {
                            "logical_step_id": "L1_impl",
                            "kind": "task",
                            "title": "实现",
                            "instructions": "实现切片",
                            "meeple_slot": "meeple_impl",
                            "depends_on": [],
                            "entry": ["拿到切片"],
                            "acceptance": ["实现完成"],
                            "subagent_hint": False,
                        },
                        {
                            "logical_step_id": "L1_verify",
                            "kind": "task",
                            "title": "验证",
                            "instructions": "验证切片",
                            "verifier_meeple": "meeple_impl",
                            "meeple_slot": "meeple_verify",
                            "depends_on": ["L1_impl"],
                            "entry": ["实现完成"],
                            "acceptance": ["验证通过"],
                            "subagent_hint": True,
                        },
                    ],
                },
            },
        ],
        "meeple_role_binding": {
            "meeple_impl": "developer", "meeple_verify": "tester"},
        "tags": ["backend"],
        "feedback_rules": ["阻塞 @pm"],
        "weight": "standard",
    }
    compiled = compile_template_v2(
        definition, {"meeple_impl": "developer", "meeple_verify": "tester"})
    steps = {step["id"]: step for step in compiled["steps"]}
    assert steps["S1"]["instructions"] == "编写实现并自测"
    assert steps["S1"]["contract"] == "不得修改公共 API"
    assert steps["S1"]["scope_paths"] == ["src/a.py"]
    assert steps["S1"]["brief_refs"] == [1]
    assert steps["S1"]["reviewer"] == "tester"
    assert steps["P1"]["instructions"] == "盘点并切分"
    assert steps["L1"]["instructions"] == "按切片循环交付"
    body = {item["id"]: item for item in steps["L1"]["loop"]["body"]}
    assert body["L1_impl"]["instructions"] == "实现切片"
    assert body["L1_verify"]["instructions"] == "验证切片"
    assert body["L1_verify"]["reviewer"] == "developer"
    assert body["L1_verify"]["subagent_hint"] is True
    assert compiled["meeple_role_binding"] == {
        "meeple_impl": "developer", "meeple_verify": "tester"}
    assert compiled["tags"] == ["backend"]
    assert compiled["feedback_rules"] == ["阻塞 @pm"]
    assert compiled["weight"] == "standard"


def test_required_meeple_keys_reads_logical_template_slots(tmp_path):
    from anvil.db.v18x_revision import _required_meeple_keys

    logical = {
        "schema_version": 2,
        "meeple_slots": [
            {"meeple_key": "meeple_impl", "label": "实现者"},
            {"meeple_key": "meeple_verify", "label": "验证者"},
        ],
        "steps": [],
    }
    assert _required_meeple_keys(logical) == ["meeple_impl", "meeple_verify"]


def test_resolved_role_prefers_meeple_binding_over_body_projection():
    node = {"meeple_slot": "meeple_impl", "role": "stale-role"}
    assert workflow_contract._resolved_role(
        node, {"meeple_impl": "developer"}) == "developer"


def _conn(tmp_path):
    conn = connect(str(tmp_path / "chain.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','chain','todo',?,?)", (now, now))
    for slug in ("developer", "tester"):
        roles_service.create(conn, slug=slug, display_name=slug, definition={})
    conn.execute(
        "INSERT INTO task_assignees (task_id, role_slug, joined_at) "
        "VALUES ('T1','developer',?)", (now,))
    conn.commit()
    return conn


def test_template_workflow_requires_all_slots_mapped_at_binding(tmp_path):
    from anvil.services import workflow as wf_service

    conn = _conn(tmp_path)
    try:
        template = {
            "schema_version": 2,
            "meeple_slots": [
                {"meeple_key": "meeple_impl", "label": "实现者"},
                {"meeple_key": "meeple_verify", "label": "验证者"},
            ],
            "steps": [
                {"step_id": "S1", "kind": "flat", "title": "实现",
                 "meeple_slot": "meeple_impl"},
            ],
        }
        compiled = compile_template_v2(
            template, {"meeple_impl": "developer", "meeple_verify": "tester"})
        compiled["logical_definition"] = template
        compiled["meeple_role_binding"] = {
            "meeple_impl": "developer", "meeple_verify": "tester"}
        compiled["template"] = {
            "source": "template_draft",
            "meeple_keys": ["meeple_impl", "meeple_verify"],
            "meeple_role_binding": compiled["meeple_role_binding"],
        }
        wf = wf_service.create_workflow(conn, "T1", compiled)
        conn.commit()
        with pytest.raises(ConflictError, match="meeple_verify"):
            workflow_contract.bind_roles(
                conn, wf["id"], {"meeple_impl": "developer"}, actor="human")
        with pytest.raises(ConflictError, match="meeple_ghost"):
            workflow_contract.bind_roles(
                conn, wf["id"],
                {"meeple_impl": "developer", "meeple_verify": "tester",
                 "meeple_ghost": "tester"},
                actor="human")
    finally:
        conn.close()


def test_create_workflow_accepts_template_layer_directly(tmp_path):
    from anvil.services import workflow as wf_service

    conn = connect(str(tmp_path / "direct-template.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','direct','todo',?,?)", (now, now))
    for slug in ("developer", "tester"):
        roles_service.create(conn, slug=slug, display_name=slug, definition={})
    for slug in ("developer", "tester"):
        conn.execute(
            "INSERT INTO task_assignees (task_id, role_slug, joined_at) "
            "VALUES ('T1',?,?)", (slug, now))
    conn.commit()
    try:
        template = {
            "schema_version": 2,
            "meeple_slots": [
                {"meeple_key": "meeple_impl", "label": "实现者"},
                {"meeple_key": "meeple_verify", "label": "验证者"},
            ],
            "meeple_role_binding": {
                "meeple_impl": "developer", "meeple_verify": "tester"},
            "steps": [
                {"step_id": "S1", "kind": "flat", "title": "实现",
                 "instructions": "实现并自测",
                 "meeple_slot": "meeple_impl",
                 "verifier_meeple": "meeple_verify",
                 "acceptance": ["实现完成"],
                 "evidence_contract": {
                     "contract_version": 1,
                     "requirements": [{
                         "id": "E1", "kind": "file",
                         "description": "实现与自测输出、文件:行号",
                         "acceptance_refs": ["实现完成"],
                         "deliverables": ["reports/impl.md"],
                     }],
                     "candidate_policy": {
                         "required": True,
                         "allowed_kinds": ["artifact", "manifest"],
                         "preferred_kind": "artifact",
                         "source": "deliverables",
                     },
                 }},
                {"step_id": "S2", "kind": "flat", "title": "验证",
                 "meeple_slot": "meeple_verify", "depends_on": ["S1"],
                 "acceptance": ["验证通过"],
                 "verification_contract": {
                     "required_evidence_refs": [{
                         "step_id": "S1", "requirement_id": "E1"}],
                     "acceptance_refs": ["实现完成"],
                     "method": "独立复现并打开交付件",
                 }},
            ],
        }
        wf = wf_service.create_workflow(conn, "T1", template)
        conn.commit()
        by_id = {step["step_id"]: step for step in wf["steps"]}
        assert by_id["S1"]["role_slug"] == "developer"
        assert by_id["S1"]["verifier_role"] == "tester"
        assert by_id["S2"]["role_slug"] == "tester"
        contract = workflow_contract.contract_read_model(conn, wf["id"])
        assert contract["meeple_role_binding"] == template["meeple_role_binding"]
        assert contract["definition_layer"] == "logical"
    finally:
        conn.close()


def test_template_studio_apply_requires_every_declared_meeple(tmp_path):
    from anvil.services import templates as templates_service

    conn = _conn(tmp_path)
    try:
        template = {
            "schema_version": 2,
            "meeple_slots": [
                {"meeple_key": "meeple_impl", "label": "实现者"},
                {"meeple_key": "meeple_extra", "label": "未使用的 Meeple"},
            ],
            "steps": [
                {"step_id": "S1", "kind": "flat", "title": "实现",
                 "meeple_slot": "meeple_impl"},
            ],
        }
        tpl = templates_service.create_template(
            conn, "strict slots", definition=template)
        templates_service.publish(conn, tpl["id"])
        preview = templates_service.preview_apply(
            conn, "T1", tpl["id"], 1, {"meeple_impl": "developer"})
        codes = {(i["code"], i.get("slot_key")) for i in preview["issues"]}
        assert ("missing_mapping", "meeple_extra") in codes
        with pytest.raises(ConflictError, match="meeple_extra"):
            templates_service.apply_to_task(
                conn, "T1", tpl["id"], 1, {"meeple_impl": "developer"})
        unknown = templates_service.preview_apply(
            conn, "T1", tpl["id"], 1, {
                "meeple_impl": "developer", "meeple_extra": "tester",
                "meeple_ghost": "tester"})
        assert ("unknown_mapping", "meeple_ghost") in {
            (i["code"], i.get("slot_key")) for i in unknown["issues"]}
    finally:
        conn.close()


def test_cli_board_binding_summary_shows_meeple_mapping():
    from anvil_cli.board_cmds import _template_binding_summary

    tree = {
        "meeple_slots": [
            {"meeple_key": "meeple_impl", "label": "实现者"},
            {"meeple_key": "meeple_verify", "label": "验证者"},
        ],
        "meeple_role_binding": {
            "meeple_impl": "developer", "meeple_verify": "tester"},
    }
    text = _template_binding_summary(tree)
    assert "meeple_impl" in text and "developer" in text
    assert "meeple_verify" in text and "tester" in text
    assert _template_binding_summary({"steps": []}) == ""


def test_cli_workflow_contract_displays_meeple_binding(monkeypatch):
    from typer.testing import CliRunner
    from anvil_cli import workflow_cmds
    from anvil_cli.main import app

    payload = {
        "workflow_id": "W1",
        "revision_no": 1,
        "revision_status": "approved",
        "meeple_role_binding": {
            "meeple_impl": "developer", "meeple_verify": "tester"},
        "steps": [
            {"step_id": "S1", "title": "实现", "meeple_slot": "meeple_impl",
             "role_slug": "developer", "logical_steps": []},
            {"step_id": "S2", "title": "交付", "role_slug": "developer",
             "logical_steps": [
                 {"logical_step_id": "L1_impl", "title": "实现",
                  "meeple_slot": "meeple_impl", "role_slug": "developer"},
                 {"logical_step_id": "L1_verify", "title": "验证",
                  "meeple_slot": "meeple_verify", "role_slug": "tester"},
             ]},
        ],
    }
    monkeypatch.setattr(
        workflow_cmds, "_call",
        lambda method, path, **kwargs: payload)
    result = CliRunner().invoke(app, ["workflow", "contract", "W1"])
    assert result.exit_code == 0, result.output
    assert "meeple_impl → developer" in result.output
    assert "meeple_verify → tester" in result.output
    assert "L1_verify" in result.output and "tester" in result.output


def test_v2_template_save_draft_rejects_legacy_v1_downgrade(tmp_path):
    from anvil.services import templates as templates_service

    conn = _conn(tmp_path)
    try:
        tpl = templates_service.create_template(conn, "v2 keep", definition={
            "schema_version": 2,
            "meeple_slots": [{"meeple_key": "meeple_impl", "label": "实现者"}],
            "steps": [{"step_id": "S1", "kind": "flat", "title": "实现",
                       "meeple_slot": "meeple_impl"}],
        })
        with pytest.raises(ConflictError, match="downgraded"):
            templates_service.save_draft(
                conn, tpl["id"],
                {"schema_version": 1, "role_slots": [], "steps": []}, {})
    finally:
        conn.close()
