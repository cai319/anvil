"""Workflow contract layer: Meeple->Role binding and human-approved revision (#215).

The execution workflow still has no cycle instance. This module operates on the
revision snapshot created by #212 and the current Meeple binding table.
"""
from __future__ import annotations

import json
import sqlite3

from ..db.v18x_revision import _required_meeple_keys
from ..util import ConflictError, now_iso
from . import roles as roles_service
from . import workflow_state


def _workflow(conn: sqlite3.Connection, workflow_id: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM workflows WHERE id=?", (workflow_id,)).fetchone()
    if row is None:
        raise LookupError(workflow_id)
    return row


def _latest_revision(conn: sqlite3.Connection, workflow_id: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM workflow_revisions WHERE workflow_id=? "
        "ORDER BY revision_no DESC LIMIT 1", (workflow_id,)).fetchone()
    if row is None:
        raise ConflictError("workflow has no revision; create it first")
    return row


def _roster(conn: sqlite3.Connection, task_id: str) -> set[str]:
    return set(_roster_list(conn, task_id))


def _roster_list(conn: sqlite3.Connection, task_id: str) -> list[str]:
    from . import tasks as tasks_service
    return tasks_service.roster_roles(conn, task_id)


def _revision_bindings(conn: sqlite3.Connection, revision_id: str) -> dict[str, dict]:
    return {
        str(row["meeple_key"]): {
            "role_slug": str(row["role_slug"]),
            "source": str(row["role_binding_source"] or "workflow"),
        }
        for row in conn.execute(
            "SELECT meeple_key, role_slug, role_binding_source "
            "FROM workflow_revision_meeple_bindings WHERE revision_id=?",
            (revision_id,))
    }


def _definition_steps(definition: dict) -> list[dict]:
    raw = definition.get("steps")
    if not isinstance(raw, list):
        raw = definition.get("children")
    return [step for step in (raw or []) if isinstance(step, dict)]


def _slot_key(node: dict) -> str:
    return str(node.get("meeple_slot") or node.get("meeple_key")
               or node.get("role_slot") or "").strip()


def _resolved_role(node: dict, bindings: dict[str, str]) -> str | None:
    # A Meeple slot binding is the single writable source; a concrete role on
    # the same node is only a compiled read-only projection and never wins.
    key = _slot_key(node)
    if key and bindings.get(key):
        return bindings[key]
    role = str(node.get("role") or node.get("role_slug") or "").strip()
    if role:
        return role
    return bindings.get(key) if key else None


def _projection_conflicts(definition: dict, bindings: dict[str, str]) -> list[str]:
    """Detect a body role projection that contradicts the Meeple binding."""
    conflicts: list[str] = []

    def check(node: dict, where: str) -> None:
        key = _slot_key(node)
        projected = str(node.get("role") or node.get("role_slug") or "").strip()
        if key and projected and bindings.get(key) and projected != bindings[key]:
            conflicts.append(
                f"{where}: {projected} != {bindings[key]} ({key})")
        loop = node.get("loop")
        if isinstance(loop, dict):
            for child in loop.get("body") or []:
                if isinstance(child, dict):
                    cid = str(child.get("id") or child.get("logical_step_id")
                              or "?")
                    check(child, f"{where}.{cid}")

    for step in _definition_steps(definition):
        sid = str(step.get("id") or step.get("step_id") or "?")
        check(step, sid)
    return conflicts


def _resolved_verifier(node: dict, bindings: dict[str, str]) -> str | None:
    # Only verifier_meeple is the step verifier. reviewer_meeple is the
    # task-level board reviewer and never resolves to workflow_steps.reviewer.
    key = str(node.get("verifier_meeple") or "").strip()
    if key:
        return bindings.get(key)
    role = str(node.get("verifier_role") or node.get("reviewer") or "").strip()
    return role or None


def _apply_binding_to_execution(execution: dict, logical: dict,
                                bindings: dict[str, str]) -> bool:
    """Rewrite execution Role fields from the approved Meeple binding."""
    by_id = {str(step.get("id") or step.get("step_id") or ""): step
             for step in _definition_steps(execution)}
    changed = False

    def apply_node(exec_node: dict, logical_node: dict) -> None:
        nonlocal changed
        role = _resolved_role(logical_node, bindings)
        if role and exec_node.get("role") != role:
            exec_node["role"] = role
            changed = True
        verifier = _resolved_verifier(logical_node, bindings)
        if verifier and exec_node.get("reviewer") != verifier:
            exec_node["reviewer"] = verifier
            changed = True

    for logical_step in _definition_steps(logical):
        sid = str(logical_step.get("id") or logical_step.get("step_id") or "")
        exec_step = by_id.get(sid)
        if exec_step is None:
            continue
        apply_node(exec_step, logical_step)
        logical_loop = logical_step.get("loop")
        exec_loop = exec_step.get("loop")
        if isinstance(logical_loop, dict) and isinstance(exec_loop, dict):
            body = {
                str(item.get("id") or item.get("logical_step_id") or ""): item
                for item in (exec_loop.get("body") or []) if isinstance(item, dict)
            }
            loop_roles: dict[str, str] = {}
            for logical_body in logical_loop.get("body") or []:
                if not isinstance(logical_body, dict):
                    continue
                bid = str(logical_body.get("id")
                          or logical_body.get("logical_step_id") or "")
                if bid in body:
                    apply_node(body[bid], logical_body)
                role = _resolved_role(logical_body, bindings)
                if role:
                    loop_roles[bid] = role
            if loop_roles and exec_loop.get("roles") != loop_roles:
                exec_loop["roles"] = loop_roles
                changed = True
    return changed


def _materialize_approved_binding(conn: sqlite3.Connection, wf: sqlite3.Row,
                                  logical: dict, bindings: dict[str, str],
                                  now: str) -> None:
    """Approval writes the approved binding into the live execution."""
    workflow_id = str(wf["id"])
    execution = json.loads(wf["definition_json"] or "{}")
    changed = _apply_binding_to_execution(execution, logical, bindings)
    if changed:
        workflow_state.update_workflow_fields(
            conn, workflow_id,
            {"definition_json": json.dumps(execution, ensure_ascii=False)},
            now=now)

    for logical_step in _definition_steps(logical):
        sid = str(logical_step.get("id") or logical_step.get("step_id") or "")
        role = _resolved_role(logical_step, bindings)
        verifier = _resolved_verifier(logical_step, bindings)
        if sid and role:
            workflow_state.update_step_fields(
                conn, workflow_id, sid, {"role_slug": role}, now=now)
        if sid and verifier:
            workflow_state.update_step_fields(
                conn, workflow_id, sid, {"reviewer": verifier}, now=now)
        logical_loop = logical_step.get("loop")
        if not isinstance(logical_loop, dict):
            continue
        for logical_body in logical_loop.get("body") or []:
            if not isinstance(logical_body, dict):
                continue
            bid = str(logical_body.get("id")
                      or logical_body.get("logical_step_id") or "")
            if not bid:
                continue
            body_role = _resolved_role(logical_body, bindings)
            body_verifier = _resolved_verifier(logical_body, bindings)
            if body_role:
                workflow_state.update_steps_where(
                    conn, workflow_id, {"role_slug": body_role},
                    extra_where="body_step_id=?", extra_params=(bid,), now=now)
            if body_verifier:
                workflow_state.update_steps_where(
                    conn, workflow_id, {"reviewer": body_verifier},
                    extra_where="body_step_id=?", extra_params=(bid,), now=now)


def _role_suggestion_blockers(conn: sqlite3.Connection, task_id: str) -> list[dict]:
    # 延迟导入：board 依赖 ledger/roles，避免服务包初始化时的循环引用。
    from . import board as board_service
    return board_service.role_suggestion_blockers(
        conn, task_id, include_unconsumed=True)


def _validate_binding(conn: sqlite3.Connection, task_id: str,
                      mapping: dict[str, str]) -> None:
    if not isinstance(mapping, dict) or not mapping:
        raise ConflictError("meeple_role_binding must be a non-empty object")
    roster = _roster(conn, task_id)
    for meeple_key, role_slug in mapping.items():
        key = str(meeple_key or "")
        role = str(role_slug or "")
        if not key.startswith("meeple_"):
            raise ConflictError(f"invalid Meeple key: {key}")
        if not role:
            raise ConflictError(f"Meeple {key} has no role")
        if role == "human":
            raise ConflictError(
                f"Meeple {key}: human is actor_type=human, not a role_slug")
        if role.startswith("meeple_"):
            raise ConflictError(
                f"Meeple {key}: role_slug {role} must not use meeple_ prefix")
        row = roles_service.get(conn, role)
        if row is None:
            raise ConflictError(f"role does not exist: {role}")
        if not row.get("enabled", True):
            raise ConflictError(f"role is disabled: {role}")
        if roles_service.is_onboarding(conn, role):
            raise ConflictError(f"onboarding assistant cannot execute work: {role}")
        if role not in roster:
            raise ConflictError(
                f"role {role} is not in the task roster; bind it first "
                "(Role Suggestion) before approving the contract")


def _validate_required_binding(definition: dict, mapping: dict[str, str]) -> None:
    required = _required_meeple_keys(definition)
    if not required:
        return
    unknown = sorted(key for key in mapping if key not in required)
    if unknown:
        raise ConflictError(
            "meeple_role_binding references unknown template Meeple: "
            + ", ".join(unknown))
    missing = [key for key in required if not mapping.get(key)]
    if missing:
        raise ConflictError(
            "workflow has unbound Meeple: " + ", ".join(missing))


def bind_roles(conn: sqlite3.Connection, workflow_id: str,
               meeple_role_binding: dict[str, str], *,
               actor: str = "human") -> dict:
    """Write the single canonical Meeple->Role binding for a workflow."""
    wf = _workflow(conn, workflow_id)
    rev = _latest_revision(conn, workflow_id)
    definition = json.loads(rev["definition_json"] or "{}")
    if not isinstance(meeple_role_binding, dict) or not meeple_role_binding:
        raise ConflictError("meeple_role_binding must be a non-empty object")
    _validate_required_binding(definition, meeple_role_binding)
    conflicts = _projection_conflicts(definition, meeple_role_binding)
    if conflicts:
        raise ConflictError(
            "body role is a read-only projection and conflicts with "
            "meeple_role_binding: " + "; ".join(conflicts))
    _validate_binding(conn, str(wf["task_id"]), meeple_role_binding)
    now = now_iso()
    # 只写“当前可编辑映射”；revision 冻结映射在 approve 事务里才落库，
    # 这样批准后绑定再被改动时能通过 binding_changed 发现差异。
    for meeple_key, role_slug in meeple_role_binding.items():
        conn.execute(
            "INSERT INTO workflow_meeple_bindings "
            "(workflow_id, meeple_key, role_slug, binding_actor, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(workflow_id, meeple_key) DO UPDATE SET "
            "role_slug=excluded.role_slug, binding_actor=excluded.binding_actor, "
            "updated_at=excluded.updated_at",
            (workflow_id, str(meeple_key), str(role_slug), "human", now, now),
        )
    conn.execute(
        "UPDATE workflow_revisions SET status='draft', "
        "approved_by=NULL, approved_at=NULL, rejection_reason=NULL "
        "WHERE revision_id=?",
        (rev["revision_id"],),
    )
    # 绑定变更后这份 revision 不再是 approved：审批锁必须失效，
    # approved_revision_id 不能继续指向一份 draft。
    workflow_state.update_workflow_fields(
        conn, workflow_id, {"approved_revision_id": None}, now=now)
    conn.commit()
    return contract_read_model(conn, workflow_id)


def approve_revision(conn: sqlite3.Connection, workflow_id: str, *,
                     actor: str = "human") -> dict:
    """Approve the latest revision. The caller must be a human."""
    if not str(actor).startswith("human"):
        raise PermissionError("workflow approval requires a human actor")
    wf = _workflow(conn, workflow_id)
    rev = _latest_revision(conn, workflow_id)
    if rev["status"] == "rejected":
        raise ConflictError(
            "revision was rejected; change a Role binding to create a draft "
            "before approving again")
    bindings = {
        str(row["meeple_key"]): str(row["role_slug"]) for row in conn.execute(
            "SELECT meeple_key, role_slug FROM workflow_meeple_bindings "
            "WHERE workflow_id=?", (workflow_id,))
    }
    definition = json.loads(rev["definition_json"] or "{}")
    required_meeple = _required_meeple_keys(definition)
    missing = [key for key in required_meeple if not bindings.get(key)]
    if missing:
        raise ConflictError(
            "workflow has unbound Meeple: " + ", ".join(missing))
    conflicts = _projection_conflicts(definition, bindings)
    if conflicts:
        raise ConflictError(
            "body role is a read-only projection and conflicts with "
            "meeple_role_binding: " + "; ".join(conflicts))
    if bindings or required_meeple:
        _validate_binding(conn, str(wf["task_id"]), bindings)
    # Roster/Role Suggestion 门禁与 board 审批一致：未解决的角色建议
    # 不允许绕过，否则批准后的 workflow 会引用不存在的角色。
    blockers = _role_suggestion_blockers(conn, str(wf["task_id"]))
    if blockers:
        from . import board as board_service
        raise board_service.RoleSuggestionGateError(blockers)
    from . import evidence_contract
    if evidence_contract.tree_has_contract_fields(definition):
        evidence_contract.validate_for_approval(
            conn, wf["task_id"], definition, role_mapping=bindings,
            template=bool(definition.get("meeple_slots")))
    now = now_iso()
    # 批准事务冻结 Meeple 映射：执行只读取 revision 的绑定快照。
    conn.execute(
        "DELETE FROM workflow_revision_meeple_bindings WHERE revision_id=?",
        (rev["revision_id"],))
    for meeple_key, role_slug in bindings.items():
        conn.execute(
            "INSERT INTO workflow_revision_meeple_bindings "
            "(revision_id, meeple_key, role_slug, binding_actor, "
            "role_binding_source, created_at) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(revision_id, meeple_key) DO UPDATE SET "
            "role_slug=excluded.role_slug, binding_actor=excluded.binding_actor",
            (rev["revision_id"], meeple_key, role_slug, "human",
             "workflow", now),
        )
    # #251: approval is the materialization point for the approved binding.
    # Execution never silently keeps a stale compiled Role after re-approval.
    _materialize_approved_binding(conn, wf, definition, bindings, now)
    conn.execute(
        "UPDATE workflow_revisions SET status='approved', approved_by=?, "
        "approved_at=?, rejection_reason=NULL, meeple_role_binding_json=? "
        "WHERE revision_id=?",
        (actor, now, json.dumps(bindings, ensure_ascii=False),
         rev["revision_id"]),
    )
    workflow_state.update_workflow_fields(
        conn, workflow_id,
        {"approved_revision_id": rev["revision_id"]}, now=now)
    conn.commit()
    return contract_read_model(conn, workflow_id)


def reject_revision(conn: sqlite3.Connection, workflow_id: str, *,
                    actor: str = "human", reason: str | None = None) -> dict:
    """Human rejects the latest draft revision; approval lock is invalidated."""
    if not str(actor).startswith("human"):
        raise PermissionError("workflow rejection requires a human actor")
    _workflow(conn, workflow_id)
    rev = _latest_revision(conn, workflow_id)
    if rev["status"] == "approved":
        raise ConflictError(
            "approved revision is immutable; change a Role binding to create "
            "a draft before rejecting")
    now = now_iso()
    conn.execute(
        "UPDATE workflow_revisions SET status='rejected', approved_by=NULL, "
        "approved_at=NULL, rejection_reason=? WHERE revision_id=?",
        (str(reason).strip() if reason else None, rev["revision_id"]),
    )
    workflow_state.update_workflow_fields(
        conn, workflow_id, {"approved_revision_id": None}, now=now)
    conn.commit()
    return contract_read_model(conn, workflow_id)


def _revision_matrix(rev: sqlite3.Row) -> dict | None:
    raw = (rev["evidence_coverage_matrix_json"]
           if "evidence_coverage_matrix_json" in rev.keys() else None)
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def contract_read_model(conn: sqlite3.Connection, workflow_id: str) -> dict:
    wf = _workflow(conn, workflow_id)
    rev = _latest_revision(conn, workflow_id)
    definition = json.loads(rev["definition_json"] or "{}")
    bindings = {
        str(row["meeple_key"]): str(row["role_slug"]) for row in conn.execute(
            "SELECT meeple_key, role_slug FROM workflow_meeple_bindings "
            "WHERE workflow_id=?", (workflow_id,))
    }
    revision_bindings = _revision_bindings(conn, str(rev["revision_id"]))
    revision_map = {
        key: value["role_slug"] for key, value in revision_bindings.items()
    }
    # binding source 只允许 workflow/cycle；contract 层的 Meeple 映射一律
    # 继承 workflow，per-cycle override 只在 Split Plan 里出现。
    binding_sources = {
        key: value["source"] for key, value in revision_bindings.items()
    }
    for key in bindings:
        binding_sources.setdefault(key, "workflow")
    layer = str(rev["definition_layer"] or "legacy_expanded")
    legacy_expanded = layer != "logical"
    steps = []
    for raw in _definition_steps(definition):
        step = {
            "step_id": raw.get("id") or raw.get("step_id"),
            "title": raw.get("title"),
            "meeple_slot": _slot_key(raw) or None,
            "role_slug": _resolved_role(raw, bindings),
            "verifier_role": _resolved_verifier(raw, bindings),
            "role_binding_source": "workflow",
            "entry": list(raw.get("entry") or []),
            "acceptance": list(raw.get("acceptance") or []),
            "logical_steps": [],
        }
        loop = raw.get("loop")
        if isinstance(loop, dict):
            step["loop_key"] = loop.get("loop_key") or loop.get("key")
            step["logical_steps"] = [
                {
                    "logical_step_id": logical.get("id")
                    or logical.get("logical_step_id"),
                    "title": logical.get("title"),
                    "meeple_slot": _slot_key(logical) or None,
                    "role_slug": _resolved_role(logical, bindings),
                    "verifier_role": _resolved_verifier(logical, bindings),
                    "role_binding_source": "workflow",
                    "entry": list(logical.get("entry") or []),
                    "acceptance": list(logical.get("acceptance") or []),
                }
                for logical in (loop.get("body") or [])
                if isinstance(logical, dict)
            ]
        steps.append(step)
    has_cycles = bool(legacy_expanded and any(
        step.get("loop_expanded") or step.get("cycle_key")
        for step in _definition_steps(definition)
    ))
    task_id = str(wf["task_id"])
    return {
        "workflow_id": workflow_id,
        "task_id": task_id,
        "revision_id": rev["revision_id"],
        "revision_no": rev["revision_no"],
        "approved_revision_id": wf["approved_revision_id"],
        "approved_by": rev["approved_by"],
        "approved_at": rev["approved_at"],
        "rejection_reason": rev["rejection_reason"],
        "revision_status": rev["status"],
        "meeple_role_binding": bindings,
        "revision_binding": revision_map,
        "binding_sources": binding_sources,
        "binding_changed": bindings != revision_map,
        "roster": _roster_list(conn, task_id),
        "role_suggestion_blockers": _role_suggestion_blockers(conn, task_id),
        "steps": steps,
        "definition_layer": layer,
        "legacy_expanded": legacy_expanded,
        "has_cycles": has_cycles,
        "evidence_coverage_matrix": _revision_matrix(rev),
    }
