"""v1 图形模板的校验规则。

Cindy 规划的 loop 步骤通常不给容器本身写 role：执行角色在
``loop.body`` 的每个 Logical Step 上。校验器必须允许这种形状，
同时仍要求 body 内每一步都有合法的 role_slot。
"""
from anvil.services.templates import _shape_issues


def _errors(definition):
    return [issue for issue in _shape_issues(definition) if issue["severity"] == "error"]


def _definition(body_role_slot: str | None = "role_auditor"):
    logical = {"id": "audit", "title": "切片审查"}
    if body_role_slot is not None:
        logical["role_slot"] = body_role_slot
    return {
        "schema_version": 1,
        "role_slots": [
            {"key": "role_planner", "label": "planner", "role": "planner"},
            {"key": "role_auditor", "label": "auditor", "role": "auditor"},
        ],
        "steps": [
            {"id": "S1", "title": "切片计划", "role_slot": "role_planner",
             "kind": "plan_slices"},
            {"id": "S2", "title": "逐片审查", "kind": "task",
             "loop": {"kind": "delivery", "body": [logical]}},
        ],
    }


def test_template_strips_runtime_child_tasks(tmp_path):
    """模板只描述步骤/循环；导入或保存时运行期子任务不得进入模板。"""
    from anvil.db import connect
    from anvil.services import templates as template_service

    conn = connect(str(tmp_path / "template.db"))
    try:
        definition = _definition()
        definition["tasks"] = [{"id": "T-SUB", "title": "运行期委派"}]
        definition["delegations"] = [{"id": "D-1"}]
        definition["dispatches"] = [{"id": "DSP-1"}]
        created = template_service.create_template(
            conn, name="剥离子任务", definition=definition)
        stored = created["draft"]["definition"]
        for key in ("tasks", "delegations", "dispatches"):
            assert key not in stored
        assert stored.get("steps")
    finally:
        conn.close()


def test_loop_container_step_may_omit_its_own_role_slot():
    assert _errors(_definition()) == []


def test_loop_body_logical_step_still_requires_role_slot():
    codes = [issue["code"] for issue in _errors(_definition(body_role_slot=None))]
    assert "missing_role_slot" in codes


def test_loop_body_logical_step_must_reference_a_known_slot():
    codes = [issue["code"] for issue in _errors(_definition(body_role_slot="role_missing"))]
    assert "unknown_role_slot" in codes


# ---- #293: v1 templates carry accepts_task through the shared validator ----

def _acceptance_definition():
    return {
        "schema_version": 1,
        "role_slots": [
            {"key": "role_lead", "label": "lead", "role": "lead"},
            {"key": "role_reviewer", "label": "reviewer", "role": "reviewer"},
        ],
        "steps": [
            {"id": "S1", "title": "执行审计", "role_slot": "role_lead"},
            {"id": "D", "title": "放行复核", "role_slot": "role_reviewer",
             "kind": "decision", "depends_on": ["S1"], "on_reject": ["S1"],
             "decision_authority": "human", "accepts_task": True},
        ],
    }


def test_v1_template_accepts_task_compiles_and_validates(tmp_path):
    from anvil.db import connect
    from anvil.services import templates as template_service

    conn = connect(str(tmp_path / "v1-accept.db"))
    try:
        definition = _acceptance_definition()
        issues = template_service.validate_template(conn, definition)
        assert [i for i in issues if i["severity"] == "error"] == []
        compiled = template_service.compile_definition(
            definition, {"role_lead": "lead", "role_reviewer": "reviewer"})
        by_id = {s["id"]: s for s in compiled["steps"]}
        assert by_id["D"]["accepts_task"] is True
    finally:
        conn.close()


def test_v1_template_accepts_task_on_non_decision_is_rejected(tmp_path):
    from anvil.db import connect
    from anvil.services import templates as template_service

    conn = connect(str(tmp_path / "v1-accept-bad.db"))
    try:
        definition = _acceptance_definition()
        definition["steps"][0]["accepts_task"] = True
        definition["steps"][1].pop("accepts_task")
        issues = template_service.validate_template(conn, definition)
        messages = " ".join(i["message"] for i in issues
                            if i["severity"] == "error")
        assert "accepts_task" in messages
        assert "kind=decision" in messages
    finally:
        conn.close()
