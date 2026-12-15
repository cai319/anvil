"""T23：schema_version=2 的新定义写入严格校验，v1/缺失保持 legacy 兼容。

新写入用字段路径报错（``definition.steps[0].acceptance``），不再把非法形状
悄悄收敛；旧定义（无 schema_version 或 =1）继续走宽容规范化。
"""
from __future__ import annotations

import json

import pytest

from anvil.db import connect
from anvil.services import roles as roles_service
from anvil.services import workflow as wf_service
from anvil.util import ConflictError, now_iso


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "definition-schema.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','schema 校验','todo',?,?)", (now, now))
    c.commit()
    for slug in ("developer", "tester", "pm"):
        roles_service.create(c, slug=slug, display_name=slug, definition={})
    yield c
    c.close()


def _v2(steps: list[dict], **extra) -> dict:
    return {"schema_version": 2, "steps": steps, **extra}


def test_schema_version_columns_are_added_idempotently(conn):
    wf_cols = {row[1] for row in conn.execute("PRAGMA table_info(workflows)")}
    draft_cols = {row[1] for row in conn.execute("PRAGMA table_info(board_drafts)")}
    assert "definition_schema_version" in wf_cols
    assert "tree_schema_version" in draft_cols


def test_v2_rejects_non_list_feedback_rules_with_field_path(conn):
    definition = _v2(
        [{"id": "S1", "title": "实现", "role": "developer"}],
        feedback_rules={"when": "条件", "action": "动作"},
    )
    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", definition)
    assert "definition.feedback_rules" in str(exc.value)


def test_v2_rejects_string_acceptance_with_field_path(conn):
    definition = _v2([
        {"id": "S1", "title": "实现", "role": "developer", "acceptance": "测试通过"},
    ])
    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", definition)
    assert "definition.steps[0].acceptance" in str(exc.value)


def test_v2_rejects_object_acceptance_items_with_field_path(conn):
    definition = _v2([
        {"id": "S1", "title": "实现", "role": "developer",
         "acceptance": [{"text": "测试通过"}]},
    ])
    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", definition)
    assert "definition.steps[0].acceptance[0]" in str(exc.value)


def test_v2_rejects_string_depends_on_with_field_path(conn):
    definition = _v2([
        {"id": "S1", "title": "实现", "role": "developer"},
        {"id": "S2", "title": "验证", "role": "tester", "depends_on": "S1"},
    ])
    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", definition)
    assert "definition.steps[1].depends_on" in str(exc.value)


def test_v2_rejects_non_list_verification_with_field_path(conn):
    definition = _v2(
        [{"id": "S1", "title": "实现", "role": "developer"}],
        verification="手工验证",
    )
    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", definition)
    assert "definition.verification" in str(exc.value)


def test_v2_valid_definition_is_accepted_and_version_recorded(conn):
    definition = _v2([
        {"id": "S1", "title": "实现", "role": "developer",
         "acceptance": ["功能可用"], "depends_on": []},
    ])
    wf = wf_service.create_workflow(conn, "T1", definition)
    row = conn.execute(
        "SELECT definition_schema_version, definition_json FROM workflows WHERE id=?",
        (wf["id"],)).fetchone()
    assert row["definition_schema_version"] == 2
    assert json.loads(row["definition_json"])["schema_version"] == 2


def _starter(role, task_id, prompt, step):
    return {"id": f"r-{step['step_id']}"}


def _plan_workflow() -> dict:
    return {
        "steps": [
            {"id": "P1", "title": "盘点与切片", "role": "lead",
             "kind": "plan_slices"},
        ],
        "loop": {
            "from": "P1",
            "execute": {"role": "developer"},
            "verify": {"role": "tester"},
            "decide": {"role": "pm"},
        },
    }


def test_runtime_empty_slice_plan_is_rejected_without_reason(conn):
    roles_service.create(conn, slug="lead", display_name="lead", definition={})
    wf = wf_service.create_workflow(conn, "T1", _plan_workflow())
    wf_service.advance(conn, wf["id"], starter=_starter)
    with pytest.raises(ConflictError, match="no_slices_reason"):
        wf_service.apply_slice_plan(
            conn, wf["id"], "P1", "lead", {"slices": []})


def test_runtime_empty_slice_plan_is_allowed_with_explicit_reason(conn):
    roles_service.create(conn, slug="lead", display_name="lead", definition={})
    wf = wf_service.create_workflow(conn, "T1", _plan_workflow())
    wf_service.advance(conn, wf["id"], starter=_starter)
    wf = wf_service.apply_slice_plan(
        conn, wf["id"], "P1", "lead",
        {"slices": [], "no_slices_reason": "该任务无需拆分切片"})
    plan_step = next(s for s in wf["steps"] if s["step_id"] == "P1")
    assert plan_step["status"] == "approved"


def test_v1_definition_keeps_legacy_shapes_and_records_version(conn):
    """无 schema_version 的旧定义仍被宽容规范化，并落库为 v1。"""
    definition = {
        "feedback_rules": [{"when": "条件", "action": "动作"}],
        "steps": [
            {"id": "S1", "title": "实现", "role": "developer",
             "acceptance": "测试通过"},
        ],
    }
    wf = wf_service.create_workflow(conn, "T1", definition)
    row = conn.execute(
        "SELECT definition_schema_version, definition_json FROM workflows WHERE id=?",
        (wf["id"],)).fetchone()
    assert row["definition_schema_version"] == 1
    stored = json.loads(row["definition_json"])
    assert stored["feedback_rules"] == ["条件：动作"]


def test_v2_rejects_invalid_decision_authority_with_legacy_shape_message(conn):
    """#434: decision_authority shape validation keeps the old error surface."""
    for definition, where in (
        (_v2([{"id": "S1", "title": "决策", "role": "pm", "kind": "decision",
               "decision_authority": "robot", "depends_on": [],
               "on_reject": []}]), "definition.steps[0].decision_authority"),
        ({"schema_version": 2, "children": [
            {"id": "S1", "title": "决策", "role": "pm", "kind": "decision",
             "decision_authority": "robot", "depends_on": [],
             "on_reject": []}]},
         "definition.children[0].decision_authority"),
    ):
        with pytest.raises(ConflictError) as exc:
            wf_service.create_workflow(conn, "T1", definition)
        assert str(exc.value) == (
            f"{where} must be one of ai|human|joint, got 'robot'")


def test_v2_rejects_non_string_decision_authority_with_legacy_shape_message(conn):
    definition = _v2([
        {"id": "S1", "title": "决策", "role": "pm", "kind": "decision",
         "decision_authority": 1, "depends_on": [], "on_reject": []},
    ])
    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", definition)
    assert str(exc.value) == (
        "definition.steps[0].decision_authority must be one of "
        "ai|human|joint, got 1")
