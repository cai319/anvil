"""参与者角色推导、覆盖校验辅助与同步。"""
from __future__ import annotations

import sqlite3
from ...util import (
    ConflictError,
)
from .. import ledger


def _phase_role(loop: dict, phase: str, default: str = "") -> str:
    spec = loop.get(phase)
    if isinstance(spec, dict):
        return str(spec.get("role") or default).strip()
    return default


def _collect_loop_roles(loop: dict, roles: set[str]) -> None:
    """收集 loop body（含嵌套 body）里可执行步骤的角色；loop-mode 子步骤递归。"""
    for body_step in loop.get("body") or []:
        if not isinstance(body_step, dict):
            continue
        nested = body_step.get("loop")
        if isinstance(nested, dict):
            _collect_loop_roles(nested, roles)
            continue
        body_role = str(body_step.get("role")
                        or body_step.get("role_slug") or "").strip()
        if body_role:
            roles.add(body_role)
        verifier = str(body_step.get("verifier_role")
                       or body_step.get("reviewer") or "").strip()
        if verifier:
            roles.add(verifier)


def _workflow_roles(definition: dict) -> set[str]:
    """Collect every role that can take part in a workflow definition."""
    roles: set[str] = set()
    for step in definition.get("steps") or definition.get("children") or []:
        if isinstance(step, dict):
            role = str(step.get("role") or step.get("role_slug") or "").strip()
            if role:
                roles.add(role)
            verifier = str(step.get("verifier_role")
                           or step.get("reviewer") or "").strip()
            if verifier:
                roles.add(verifier)
            # step 级 loop：body（含嵌套）的逻辑步骤角色也参与（header 本身不执行）。
            loop = step.get("loop")
            if isinstance(loop, dict):
                _collect_loop_roles(loop, roles)
    loop = definition.get("loop")
    if isinstance(loop, dict):
        execute = _phase_role(loop, "execute")
        verify = _phase_role(loop, "verify")
        decide = _phase_role(loop, "decide")
        roles.update(r for r in (
            _phase_role(loop, "scope", decide),
            execute,
            verify,
            _phase_role(loop, "fix", execute),
            _phase_role(loop, "verify2", verify),
            decide,
        ) if r)
    for raw_slice in definition.get("slices") or []:
        if not isinstance(raw_slice, dict):
            continue
        for key in ("role", "execute_role", "verify_role", "reviewer",
                    "fix_role", "decision_role", "lead_role"):
            role = str(raw_slice.get(key) or "").strip()
            if role:
                roles.add(role)
        for ex in raw_slice.get("execute_steps") or []:
            if isinstance(ex, dict):
                role = str(ex.get("role") or "").strip()
                if role:
                    roles.add(role)
    return roles


def _validate_issue_board(conn: sqlite3.Connection, task_id: str | None,
                          definition: dict) -> None:
    """问题板任务：必须有 reviewer，且 reviewer 必须出现在 workflow 中。"""
    if not task_id:
        return
    task = conn.execute(
        "SELECT issue_board_enabled FROM tasks WHERE id=?", (task_id,)
    ).fetchone()
    if task is None or not task["issue_board_enabled"]:
        return
    reviewers = [r["role_slug"] for r in conn.execute(
        "SELECT role_slug FROM task_reviewers WHERE task_id=?", (task_id,)
    ).fetchall()]
    if not reviewers:
        raise ConflictError(
            "issue board is enabled but no reviewer is bound; "
            "use `anvil task reviewers <id> --assignees <role>` first")
    roles = _workflow_roles(definition)
    missing = [r for r in reviewers if r not in roles]
    if missing:
        raise ConflictError(
            "workflow must assign every issue-board reviewer to a step or loop phase; "
            "missing: " + ", ".join(missing))


def _participant_roles(conn: sqlite3.Connection, task_id: str) -> set[str]:
    from .. import tasks as tasks_service
    return tasks_service.roster_role_set(conn, task_id)


def _definition_roles(definition: dict) -> set[str]:
    roles = set(_workflow_roles(definition))
    for node in definition.get("external_nodes") or []:
        if isinstance(node, dict):
            role = str(node.get("role") or "").strip()
            if role:
                roles.add(role)
    return roles


def definition_roles(definition: dict) -> set[str]:
    """公开只读视图：workflow definition 中声明的全部角色。"""
    return _definition_roles(definition)


def preview_participant_sync(conn: sqlite3.Connection, task_id: str,
                             definition: dict) -> dict:
    """最终审批前预览：workflow 角色 vs 任务参与者。"""
    from .. import roles as roles_service

    roles = _definition_roles(definition)
    participants = _participant_roles(conn, task_id)
    invalid: list[str] = []
    for role in roles:
        row = roles_service.get(conn, role)
        if row is None or not row.get("enabled", True):
            invalid.append(role)
    return {
        "roles": sorted(roles),
        "participants": sorted(participants),
        "add": sorted(roles - participants),
        "missing": sorted(participants - roles),
        "invalid": invalid,
    }


def sync_workflow_participants(conn: sqlite3.Connection, task_id: str,
                               definition: dict) -> list[str]:
    """最终审批时同步参与者：加 workflow 角色、阻止缺 must-participate。"""
    preview = preview_participant_sync(conn, task_id, definition)
    if preview["invalid"]:
        raise ConflictError(
            "workflow references unknown or disabled roles: "
            + ", ".join(preview["invalid"]))
    if preview["missing"]:
        raise ConflictError(
            "workflow does not assign every task participant to a step/phase; "
            "missing: " + ", ".join(preview["missing"])
            + ". Add them to the workflow or remove them from the task first.")
    if not preview["add"]:
        return []
    from .. import tasks as tasks_service
    tasks_service.add_assignees(conn, task_id, preview["add"])
    ledger.emit(
        conn, "workflow.participants_synced", task_id=task_id,
        actor_type="system", actor="approval",
        payload={"added": preview["add"], "roles": preview["roles"]})
    conn.commit()
    return preview["add"]
