"""T20: plan_shape 在创建/更新/审批三处强制执行（issue #77）。

- ``flat`` 禁止任何 loop（step-level 与顶层 loop 都算）；
- ``loop`` 要求至少一个 step-level loop；
- ``auto`` 不约束；
- legacy ``slices`` 简报豁免，继续走旧 plan_slices + 顶层 loop 路径。

测试只走公开接缝：clarification 服务 + board 草案的 create/update/approve。
"""
from __future__ import annotations

import json

import pytest

from anvil.db import connect
from anvil.services import board as board_service
from anvil.services import clarification, roles, tasks
from anvil.util import ConflictError, new_id, now_iso


def _task(conn, tid: str = "T1") -> dict:
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,type,status,created_at,updated_at,tags_json,"
        "planner) VALUES (?,?,?,?,?,?,?,?)",
        (tid, "任务", "feature", "todo", now, now, json.dumps([]), "cindy"))
    conn.commit()
    return tasks.get(conn, tid)


def _brief(**overrides) -> dict:
    brief = {
        "goal": "实现登录",
        "true_intent": "让用户能安全登录",
        "non_goals": [],
        "constraints": [],
        "acceptance": ["登录成功返回 token"],
        "assumptions": [],
        "open_questions": [],
        "weight": "standard",
        "weight_rationale": "中等风险",
        "plan_shape": "auto",
        "plan_shape_rationale": "按 scope 判断",
        "risks": [],
    }
    brief.update(overrides)
    return brief


def _confirm(conn, tid: str = "T1", plan_shape: str = "auto") -> None:
    clarification.start(conn, tid)
    clarification.save_draft(conn, tid, _brief(), actor="cindy")
    clarification.confirm(conn, tid, plan_shape=plan_shape, actor="human")


def _confirm_legacy_slices(conn, tid: str = "T1") -> None:
    brief = _brief(plan_shape="slices", plan_shape_rationale="旧版切片闭环")
    conn.execute(
        "UPDATE tasks SET clarification_status='confirmed', intent_brief_json=? "
        "WHERE id=?", (json.dumps(brief, ensure_ascii=False), tid))
    conn.commit()


def _pending_workflow_draft(conn, tid: str = "T1", tree: dict | None = None) -> str:
    did = new_id()
    conn.execute(
        "INSERT INTO board_drafts (id,goal,tree_json,status,created_at,source_task,"
        "kind,created_by) VALUES (?,?,?,?,?,?,?,?)",
        (did, "g", json.dumps(tree or {}), "pending", now_iso(), tid, "workflow",
         "agent:cindy"))
    conn.commit()
    return did


def _step_loop_tree() -> dict:
    return {"steps": [{
        "id": "deliver", "title": "交付循环", "role": "developer",
        "loop": {
            "cycles": ["c1"],
            "body": [{"id": "impl", "title": "实现", "role": "developer"}],
        },
    }]}


def _flat_tree() -> dict:
    return {"steps": [{"id": "s1", "title": "实现", "role": "developer"}]}


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "c.db"))
    roles.ensure_onboarding(c)
    return c


def test_flat_and_loop_semantics_at_enforce(conn):
    _task(conn, "FLAT")
    _confirm(conn, "FLAT", plan_shape="flat")
    clarification.enforce_plan_shape(conn, "FLAT", _flat_tree())  # 扁平允许
    with pytest.raises(ConflictError, match="plan_shape=flat"):
        clarification.enforce_plan_shape(conn, "FLAT", _step_loop_tree())
    with pytest.raises(ConflictError, match="plan_shape=flat"):
        clarification.enforce_plan_shape(
            conn, "FLAT", {**_flat_tree(), "loop": {"execute": {"role": "developer"}}})

    _task(conn, "LOOP")
    _confirm(conn, "LOOP", plan_shape="loop")
    with pytest.raises(ConflictError, match="plan_shape=loop"):
        clarification.enforce_plan_shape(conn, "LOOP", _flat_tree())
    clarification.enforce_plan_shape(conn, "LOOP", _step_loop_tree())


def test_auto_shape_is_unconstrained(conn):
    _task(conn, "AUTO")
    _confirm(conn, "AUTO", plan_shape="auto")
    clarification.enforce_plan_shape(conn, "AUTO", _flat_tree())
    clarification.enforce_plan_shape(conn, "AUTO", _step_loop_tree())
    clarification.enforce_plan_shape(
        conn, "AUTO", {**_flat_tree(), "loop": {"execute": {"role": "developer"}}})


def test_legacy_slices_brief_is_exempt_and_keeps_old_path(conn):
    _task(conn, "LEGACY")
    _confirm_legacy_slices(conn, "LEGACY")
    with pytest.raises(ConflictError, match="plan_shape=slices"):
        clarification.enforce_plan_shape(conn, "LEGACY", _flat_tree())
    # 旧路径：plan_slices 步骤 + 顶层 loop
    clarification.enforce_plan_shape(conn, "LEGACY", {
        "steps": [{"id": "P", "kind": "plan_slices", "role": "developer"}],
        "loop": {"execute": {"role": "developer"}},
    })


def test_create_draft_rejects_shape_violation(conn):
    _task(conn, "CREATE")
    _confirm(conn, "CREATE", plan_shape="flat")
    with pytest.raises(ConflictError, match="plan_shape=flat"):
        board_service.create_draft(
            conn, "扁平任务", _step_loop_tree(), created_by="agent:cindy",
            source_task="CREATE", kind="workflow")


def test_update_draft_rejects_shape_violation(conn):
    _task(conn, "UPDATE")
    _confirm(conn, "UPDATE", plan_shape="loop")
    did = _pending_workflow_draft(conn, "UPDATE", _flat_tree())
    with pytest.raises(ConflictError, match="plan_shape=loop"):
        board_service.update_draft(conn, did, _flat_tree(), by="human")


def test_approve_rejects_shape_violation(conn):
    _task(conn, "APPROVE")
    _confirm(conn, "APPROVE", plan_shape="loop")
    did = _pending_workflow_draft(conn, "APPROVE", _flat_tree())
    with pytest.raises(ConflictError, match="plan_shape=loop"):
        board_service.approve(conn, [did], by="human")
