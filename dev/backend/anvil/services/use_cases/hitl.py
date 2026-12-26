"""HITL use cases: board drafts, human todos, inbox and replies (#486).

Owns permissions, audit records and transaction boundaries; HTTP handlers only
translate request models / responses.
"""
from __future__ import annotations

from typing import Any

from ...util import ConflictError, jdumps, jloads, now_iso
from .. import access_control as access
from .. import board as board_service
from .. import blocker_escalation, human_todos, inbox as inbox_service
from .. import ledger, replies as replies_service
from . import inputs
from .errors import BadRequest, Conflict, Forbidden, NotFound, ValidationFailed
from .principal import Principal, require_human
from .runtime import RuntimeHooks
from .unit_of_work import UnitOfWork


# ---- board drafts ---------------------------------------------------------


def _can_access_draft(conn, principal: Principal | None, draft: dict) -> bool:
    if principal is None or not access.is_agent(principal):
        return True
    if principal.task_id:
        return str(draft.get("source_task") or "") == principal.task_id
    source_task = draft.get("source_task")
    if source_task:
        return access.can_task_read(conn, principal, str(source_task))
    workspace_id = draft.get("workspace_id")
    if workspace_id:
        return access.can_workspace_read(conn, principal, str(workspace_id))
    return False


def list_templates() -> list[dict]:
    return board_service.list_templates()


def list_drafts(conn, principal: Principal | None, *,
                workspace_id: str | None = None,
                source_task: str | None = None) -> list[dict]:
    drafts = board_service.list_drafts(
        conn, workspace_id, source_task=source_task)
    if principal is not None and access.is_agent(principal):
        drafts = [d for d in drafts if _can_access_draft(conn, principal, d)]
    return drafts


def get_draft(conn, principal: Principal | None, did: str) -> dict:
    draft = board_service.get_draft(conn, did)
    if draft is None:
        raise NotFound("draft not found")
    if not _can_access_draft(conn, principal, draft):
        raise Forbidden("agent cannot read this draft")
    return draft


def draft_participants(conn, principal: Principal | None, did: str) -> dict:
    require_human(principal, "viewing draft participants")
    from .. import template_workflow
    from .. import workflow as workflow_service

    draft = board_service.get_draft(conn, did)
    if draft is None:
        raise NotFound("draft not found")
    if (draft.get("kind") or "tasks") != "workflow":
        raise ValidationFailed("only workflow drafts have participants")
    source_task = draft.get("source_task")
    if not source_task:
        raise ValidationFailed("draft has no source_task")
    # Keep role choices available to correct a stale proposal in the editor.
    tree = dict(draft.get("tree") or {})
    tree.pop("quality_review_plan", None)
    if template_workflow.is_template_draft(tree):
        try:
            tree = template_workflow.compile_workflow_draft(
                conn, tree, source_task=source_task,
                created_by=draft.get("created_by") or "human",
                require_subagent_decisions=False,
                enforce_role_coverage=True)
        except ConflictError as exc:
            raise Conflict(str(exc)) from exc
    return workflow_service.preview_participant_sync(conn, source_task, tree)


def decompose(conn, body) -> dict:
    data = inputs.payload(body)
    goal = data.get("goal")
    if not goal:
        raise ValidationFailed("goal is required")
    try:
        with UnitOfWork(conn).transaction():
            return board_service.decompose(
                conn, goal, data.get("workspace_id"),
                data.get("created_by", "orchestrator"),
                template=data.get("template", "design-dev-test"))
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def update_draft(conn, principal: Principal | None, did: str, body, *,
                 request_meta: dict | None = None,
                 hooks: RuntimeHooks | None = None) -> dict:
    require_human(principal, "editing a board draft")
    data = inputs.payload(body)
    tree = data.get("tree")
    if not isinstance(tree, dict):
        raise ValidationFailed("tree is required")
    try:
        with UnitOfWork(conn).transaction():
            result = board_service.update_draft(
                conn, did, tree, goal=data.get("goal"),
                workspace_id=data.get("workspace_id"), by="human")
            audit_human_decision(
                conn, (result or {}).get("source_task"),
                "board.draft.update", request_meta, {"draft_id": did})
            if hooks is not None:
                hooks.publish(conn, {
                    "id": (result or {}).get("source_task"),
                    "kind": "board_draft",
                    "status": (result or {}).get("status"),
                    "draft_id": did,
                })
            return result
    except LookupError as exc:
        raise NotFound(str(exc)) from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def create_draft(conn, principal: Principal | None, body, *,
                 hooks: RuntimeHooks | None = None) -> dict:
    data = inputs.payload(body)
    goal = data.get("goal")
    tree = data.get("tree")
    if not goal or not isinstance(tree, dict):
        raise ValidationFailed("goal and tree are required")
    if principal is not None and access.is_agent(principal):
        source_task = str(data.get("source_task") or "").strip()
        workspace_id = str(data.get("workspace_id") or "").strip()
        if source_task:
            access.assert_task_read(conn, principal, source_task)
        elif workspace_id:
            access.assert_workspace_write(conn, principal, workspace_id)
        else:
            raise Forbidden(
                "agent draft must reference a task or workspace it participates in")
    # created_by comes only from the authenticated principal.
    created_by = ("human" if principal is None or principal.is_human
                  else f"agent:{principal.role}")
    try:
        with UnitOfWork(conn).transaction():
            draft = board_service.create_draft(
                conn, goal=goal, tree=tree, created_by=created_by,
                workspace_id=data.get("workspace_id"),
                source_task=data.get("source_task"),
                kind=str(data.get("kind") or "tasks"),
            )
            if hooks is not None:
                hooks.publish(conn, {
                    "id": draft.get("source_task"),
                    "kind": "board_draft",
                    "status": draft.get("status"),
                    "draft_id": draft.get("id"),
                })
            return draft
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def validate_draft(conn, principal: Principal | None, body) -> dict:
    data = inputs.payload(body)
    tree = data.get("tree")
    if not isinstance(tree, dict):
        raise ValidationFailed("tree is required")
    if principal is not None and access.is_agent(principal):
        source_task = str(data.get("source_task") or "").strip()
        workspace_id = str(data.get("workspace_id") or "").strip()
        if source_task:
            access.assert_task_read(conn, principal, source_task)
        elif workspace_id:
            access.assert_workspace_write(conn, principal, workspace_id)
        else:
            raise Forbidden(
                "agent draft must reference a task or workspace it participates in")
    created_by = ("human" if principal is None or principal.is_human
                  else f"agent:{principal.role}")
    try:
        return board_service.validate_draft(
            conn,
            kind=str(data.get("kind") or "tasks"),
            tree=tree,
            created_by=created_by,
            source_task=data.get("source_task"),
        )
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def audit_human_decision(conn, task_id: str | None, action: str,
                         request_meta: dict | None, payload: dict) -> None:
    """HITL decision audit trail (client metadata distinguishes UI vs script)."""
    if not task_id:
        return
    try:
        meta = dict(request_meta or {})
        ledger.emit_audit(
            conn, role_slug="human",
            task_id=task_id,
            action=action,
            payload=jdumps({**payload, **meta}),
            now=now_iso())
    except Exception:  # noqa: BLE001 — audit failure never blocks a decision
        pass


def approve_drafts(conn, principal: Principal | None, body, *,
                   request_meta: dict | None = None,
                   hooks: RuntimeHooks | None = None) -> dict:
    require_human(principal, "approving board drafts")
    data = inputs.payload(body)
    draft_ids = data.get("draft_ids", [])
    if not isinstance(draft_ids, list) or any(
            not isinstance(item, str) for item in draft_ids):
        raise ValidationFailed("draft_ids must be a list of strings")
    runtime = hooks or RuntimeHooks()
    try:
        with UnitOfWork(conn).transaction():
            result = board_service.approve(
                conn, draft_ids, by="human",
                quality_review_plan=data.get("quality_review_plan"),
                expected_draft_revision=data.get("expected_draft_revision"),
                restart_running=bool(data.get("restart_running")),
                restart_reason=data.get("restart_reason"),
                restart_note=data.get("restart_note"),
            )
            _wake_role_approval_planners(conn, runtime, result)
            seen_tasks: set[str] = set()
            for did in draft_ids:
                row = conn.execute(
                    "SELECT source_task, status FROM board_drafts WHERE id=?",
                    (did,)).fetchone()
                task_id = row["source_task"] if row else None
                if task_id and task_id not in seen_tasks:
                    seen_tasks.add(task_id)
                    audit_human_decision(
                        conn, task_id, "board.approve", request_meta, {
                            "draft_ids": draft_ids,
                            "landed": result.get("landed", []),
                            "role_suggestions": result.get("role_suggestions") or {},
                            "human_decision": True,
                            "restart_running": bool(data.get("restart_running")),
                            "restart_reason": data.get("restart_reason"),
                        })
                runtime.publish(conn, {
                    "id": task_id,
                    "kind": "board_draft",
                    "status": row["status"] if row else "approved",
                    "draft_id": did,
                })
            return result
    except ConflictError as exc:
        impact = getattr(exc, "impact", None)
        if impact:
            raise Conflict(
                str(exc),
                detail={"message": str(exc), "impact": impact},
                details=impact,
            ) from exc
        raise Conflict(str(exc)) from exc


def _wake_role_approval_planners(conn, hooks: RuntimeHooks,
                                 result: dict) -> None:
    """After human authorizes role suggestions, wake the planner to create/bind."""
    outcomes = result.get("role_suggestions") or {}
    groups: dict[tuple[str, str], dict] = {}
    for did, outcome in outcomes.items():
        if outcome.get("action") != "authorized" or outcome.get("already_satisfied"):
            continue
        task_id = str(outcome.get("task_id") or "")
        planner = str(outcome.get("planner") or "").strip()
        if not task_id or not planner:
            outcome["wake"] = "skipped"
            outcome["wake_reason"] = "no planner to wake"
            result.setdefault("warnings", []).append(
                f"{did}: role authorization approved but no planner is available")
            continue
        if planner == "human":
            outcome["wake"] = "skipped"
            outcome["wake_reason"] = "planner is human"
            continue
        task = conn.execute(
            "SELECT status, archived_at FROM tasks WHERE id=?",
            (task_id,)).fetchone()
        if task is None or task["status"] in ("done", "closed") or task["archived_at"]:
            outcome["wake"] = "skipped"
            outcome["wake_reason"] = "task is terminal or archived"
            continue
        role = _service("roles").get(conn, planner)
        if (planner != _service("roles").ONBOARDING_SLUG
                and (role is None or not role.get("enabled", True))):
            outcome["wake"] = "skipped"
            outcome["wake_reason"] = "planner role is missing or disabled"
            continue
        clar = conn.execute(
            "SELECT clarification_status FROM tasks WHERE id=?",
            (task_id,)).fetchone()
        if clar and clar["clarification_status"] in ("in_progress", "stale"):
            outcome["wake"] = "skipped"
            outcome["wake_reason"] = "clarification is active"
            continue
        key = (task_id, planner)
        group = groups.setdefault(key, {
            "task_id": task_id,
            "planner": planner,
            "draft_ids": [],
            "authorized": [],
            "needs_creation": [],
            "needs_planner": [],
            "outcomes": [],
        })
        group["draft_ids"].append(did)
        group["authorized"].extend(outcome.get("authorized") or [])
        group["needs_creation"].extend(outcome.get("needs_creation") or [])
        group["needs_planner"].extend(outcome.get("needs_planner") or [])
        group["outcomes"].append(outcome)

    for (task_id, planner), group in groups.items():
        authorized = list(dict.fromkeys(group["authorized"]))
        missing = list(dict.fromkeys(group["needs_creation"]))
        unbound = list(dict.fromkeys(group["needs_planner"]))
        assignees = [r["role_slug"] for r in conn.execute(
            "SELECT role_slug FROM task_assignees WHERE task_id=? ORDER BY joined_at",
            (task_id,))]
        pending_wf = conn.execute(
            "SELECT id FROM board_drafts WHERE source_task=? AND kind='workflow' "
            "AND status='pending' ORDER BY created_at DESC LIMIT 1",
            (task_id,)).fetchone()
        running_id, running_roles = board_service.running_workflow_roles(
            conn, task_id)
        uncovered = [slug for slug in authorized if slug not in running_roles] \
            if running_id else []
        lines = [
            "human 已批准角色追加授权，但尚未完成创建/绑定：",
            "批准清单：" + "、".join(authorized),
            "已存在待绑定：" + ("、".join(unbound) or "无"),
            "不存在待创建：" + ("、".join(missing) or "无"),
            "",
            "请在本任务内完成：",
            '1. 只对批准清单中不存在的角色执行 `anvil role expand --brief "<定位>" --slug <slug>`；',
            f"2. 执行 `anvil task assign {task_id} --assignees {','.join(authorized)}` 绑定全部批准角色；",
        ]
        if pending_wf:
            lines.append(
                f"3. 当前已有 pending 工作流草案 {pending_wf['id']}；不要重复提交草案。"
                "确认该草案覆盖上述角色；如果不覆盖，comment 说明需由 human 驳回后重规划。")
        else:
            lines.append("3. 如需新工作流，按正常规划流程提交草案。")
        if running_id and uncovered:
            lines.append(
                f"4. 当前 running workflow {running_id} 未覆盖角色：{', '.join(uncovered)}。"
                "不要直接绑定这些角色；先 comment 告知 human 需要 workflow 修订。")
        lines.append("完成后用 `anvil task comment` 汇报创建/绑定结果。")
        try:
            run = _service("planning").start_planner_run(
                conn, hooks.db_path or "", hooks.orchestrator,
                task_id, planner, assignees=assignees,
                extra_constraint="\n".join(lines), replace_active=True)
        except Exception as exc:  # noqa: BLE001
            for outcome in group["outcomes"]:
                outcome["wake"] = "failed"
                outcome["wake_reason"] = str(exc)
            result.setdefault("warnings", []).append(
                f"{planner}: role authorization approved but planner wake failed: {exc}")
            continue
        for outcome in group["outcomes"]:
            outcome["wake"] = "started"
            outcome["wake_reason"] = None
            outcome["run_id"] = run.get("id")
        result.setdefault("replans", []).append({
            "draft_id": group["draft_ids"][0],
            "run_id": run.get("id"),
            "planner": planner,
            "authorized": authorized,
        })
        hooks.publish(conn, {"id": task_id, "kind": "plan", "planner": planner})


def reject_draft(conn, principal: Principal | None, body, *,
                 request_meta: dict | None = None,
                 hooks: RuntimeHooks | None = None) -> dict:
    require_human(principal, "rejecting board drafts")
    data = inputs.payload(body)
    did = data.get("draft_id")
    if not did:
        raise ValidationFailed("draft_id is required")
    runtime = hooks or RuntimeHooks()
    try:
        with UnitOfWork(conn).transaction():
            result = board_service.reject(
                conn, did, feedback=data.get("feedback"))
            draft = result.get("draft") or {}
            audit_human_decision(
                conn, draft.get("source_task"), "board.reject", request_meta, {
                    "draft_id": did,
                    "feedback": data.get("feedback"),
                    "human_decision": True,
                })
            runtime.publish(conn, {
                "id": draft.get("source_task"),
                "kind": "board_draft",
                "status": "rejected",
                "draft_id": did,
            })
            replan = _wake_rejected_planner(
                conn, runtime, draft, data.get("feedback"))
            return {**draft, "replan": replan, "blocked": result.get("blocked")}
    except LookupError as exc:
        raise NotFound(str(exc)) from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def _wake_rejected_planner(conn, hooks: RuntimeHooks, draft: dict,
                           feedback: str | None) -> dict | None:
    if draft.get("kind") not in ("workflow", "workflow_revision"):
        return None
    task_id = draft.get("source_task")
    if not task_id:
        return None
    tasks_service = _service("tasks")
    roles_service = _service("roles")
    task = tasks_service.get(conn, task_id)
    if task is None or task.get("status") in ("done", "closed"):
        return None
    creator = str(draft.get("created_by") or "").strip()
    if creator.startswith("agent:"):
        creator = creator[6:]
    planner = creator or str(task.get("planner") or "").strip()
    if not planner or planner == "human":
        return None
    role = roles_service.get(conn, planner)
    if (planner != roles_service.ONBOARDING_SLUG
            and not (role and role.get("enabled", True))):
        return None
    assignees = [r["role_slug"] for r in conn.execute(
        "SELECT role_slug FROM task_assignees WHERE task_id=?", (task_id,))]
    try:
        run = _service("planning").start_planner_run(
            conn, hooks.db_path or "",
            hooks.orchestrator,
            task_id, planner, assignees=assignees,
            extra_constraint=(
                f"自然人驳回了你提交的{('工作流修订' if draft.get('kind') == 'workflow_revision' else '工作流草案')}"
                f"（draft={draft.get('id')}）。\n"
                f"驳回意见：{feedback or '请重新评估工作流方案'}\n\n"
                "请读取该草案、任务最新状态和已有 workflow，按规划职责重新提交："
                "能用增量修订表达时先用 `anvil workflow revise --preview`，否则提交新的完整草案。"
                "不要原样复用被驳回的 tree；每个 loop 阶段必须显式写 "
                "subagent_hint true/false。"),
            replace_active=True,
        )
    except Exception:  # noqa: BLE001 —— wake failure never changes rejection
        return None
    hooks.publish(conn, {"id": task_id, "kind": "plan", "planner": planner})
    return {"run_id": run.get("id"), "planner": planner}


def _service(name: str):
    """Lazy service accessor to keep import cycles out of module import."""
    from .. import planning, roles, tasks
    return {"planning": planning, "roles": roles, "tasks": tasks}[name]


# ---- human todos ----------------------------------------------------------


def list_human_todos(conn, principal: Principal | None, *, kind: str | None = None,
                     state: str | None = None, task_id: str | None = None,
                     overdue: bool = False) -> dict:
    require_human(principal, "listing human todos")
    try:
        todos = human_todos.list_todos(
            conn, kinds=inputs.split_csv(kind),
            states=inputs.split_csv(state) or ["open"],
            task_id=task_id, overdue=overdue)
    except ValueError as exc:
        raise BadRequest(str(exc)) from exc
    items = [todo.as_dict() for todo in todos]
    return {"count": len(items), "items": items}


def get_human_todo(conn, principal: Principal | None, todo_id: str) -> dict:
    require_human(principal, "reading a human todo")
    todo = human_todos.get(conn, todo_id)
    if todo is None:
        raise NotFound("human todo not found")
    return todo.as_dict()


def resolve_human_todo(conn, principal: Principal | None, todo_id: str, body=None) -> dict:
    require_human(principal, "resolving a human todo")
    data = inputs.payload(body)
    todo = human_todos.get(conn, todo_id)
    if todo is None:
        raise NotFound("human todo not found")
    if todo.kind is human_todos.HumanTodoKind.L4_NOTICE:
        raise Conflict(
            "l4_notice todos are acknowledged via /human-todos/{id}/ack")
    if todo.kind is not human_todos.HumanTodoKind.L3_OPS:
        raise Conflict(
            f"{todo.kind.value} todos resolve through their business "
            "action, not directly")
    note = str(data.get("note") or "") or None
    with UnitOfWork(conn).transaction():
        resolved = human_todos.resolve(
            conn, todo.id, by=principal.role or "human", note=note)
    return resolved.as_dict()


def recover_human_todo(conn, principal: Principal | None, todo_id: str, body) -> dict:
    from .. import durable_recovery
    from ..workflow_common import workflow_lifecycle_lock

    require_human(principal, "recovering a failed step")
    data = inputs.payload(body)
    todo = human_todos.get(conn, todo_id)
    if todo is None:
        raise NotFound("human todo not found")
    try:
        with workflow_lifecycle_lock(conn, todo.task_id, required=True, wait_seconds=2):
            with UnitOfWork(conn).transaction():
                # retry_step opens its own immediate transaction under this lock.
                if data["option"] != durable_recovery.OPTION_RETRY_SLICE:
                    conn.execute("BEGIN IMMEDIATE")
                current = human_todos.get(conn, todo_id)
                if (not current or current.task_id != todo.task_id
                        or current.updated_at != data["updated_at"]
                        or data["option"] not in durable_recovery.inbox_options(conn, current)
                        or current.context["step_id"] != data["step_id"]):
                    raise ValueError("待办或失败步骤已变化，当前无法执行该恢复操作。")
                durable_recovery.apply_escalation_option(
                    conn, current.id, data["option"], actor=principal.role or "human")
    except (LookupError, ValueError, ConflictError) as exc:
        raise Conflict("步骤恢复未执行", detail={
            "code": "recovery_unavailable", "message": str(exc)}) from exc
    return human_todos.get(conn, todo_id).as_dict()


def dismiss_human_todo(conn, principal: Principal | None, todo_id: str, body=None) -> dict:
    require_human(principal, "dismissing a human todo")
    data = inputs.payload(body)
    todo = human_todos.get(conn, todo_id)
    if todo is None:
        raise NotFound("human todo not found")
    if not blocker_escalation.is_blocker_escalation(todo):
        raise Conflict("only blocker escalation todos can be dismissed")
    note = str(data.get("note") or "") or "human_dismissed"
    try:
        with UnitOfWork(conn).transaction():
            blocker_escalation.resolve_escalation_todo(
                conn, todo.id, by=principal.role or "human", note=note)
    except LookupError as exc:
        raise NotFound("human todo not found") from exc
    except ValueError as exc:
        raise Conflict(str(exc)) from exc
    return human_todos.get(conn, todo.id).as_dict()


def ack_human_todo(conn, principal: Principal | None, todo_id: str) -> dict:
    require_human(principal, "acknowledging a human todo")
    try:
        with UnitOfWork(conn).transaction():
            todo = human_todos.ack(
                conn, todo_id, by=principal.role or "human")
    except LookupError as exc:
        raise NotFound("human todo not found") from exc
    except ValueError as exc:
        raise Conflict(str(exc)) from exc
    return {"ok": True, "id": todo.id, "state": todo.state.value}


# ---- inbox ----------------------------------------------------------------


def get_inbox(conn, principal: Principal | None) -> dict:
    require_human(principal, "reading the inbox")
    return inbox_service.collect(conn)


def ack_inbox_item(conn, principal: Principal | None, body) -> dict:
    require_human(principal, "acknowledging inbox items")
    data = inputs.payload(body)
    item_id = str(data.get("item_id") or "").strip()
    todo_id = str(data.get("todo_id") or "").strip() or None
    if not item_id and not todo_id:
        raise BadRequest("only notification items can be acknowledged")
    try:
        with UnitOfWork(conn).transaction():
            inbox_service.acknowledge(
                conn, item_id, principal.role or "human", todo_id=todo_id)
    except ValueError as exc:
        raise BadRequest(str(exc)) from exc
    return {"ok": True, "item_id": todo_id or item_id}


# ---- mention replies ------------------------------------------------------


def _auth_address(conn, principal: Principal | None, tid: str) -> dict:
    if principal is not None and principal.run_id:
        row = conn.execute(
            "SELECT task_id, workflow_id, step_id, cycle_key, stage "
            "FROM runs WHERE id=?", (principal.run_id,)).fetchone()
        if row is not None and row["task_id"] == tid:
            address = {"task_id": tid, "stage": row["stage"] or "work"}
            if row["workflow_id"]:
                address["workflow_id"] = row["workflow_id"]
            if row["step_id"]:
                address["slice_id"] = row["step_id"]
            return address
    return {"task_id": tid, "stage": "reply"}


def _reply(conn, principal: Principal | None, tid: str, body,
           *, target: str | None = None, message: str | None = None,
           reply_to: str | None = None,
           hooks: RuntimeHooks | None = None) -> dict:
    target = target or body.target
    if not target:
        raise ValidationFailed("reply target is required")
    message = body.message if message is None else message
    reply_to = body.reply_to if reply_to is None else reply_to
    source = body.source_address or _auth_address(conn, principal, tid)
    try:
        with UnitOfWork(conn).transaction():
            result = replies_service.create_reply_run(
                conn, task_id=tid, target_role=target,
                reply_scope=body.reply_scope,
                source_address=source,
                target_address=body.target_address,
                handled_address=body.handled_in_address,
                message=message,
                reply_to=reply_to,
                sender=(principal.role if principal else None) or "human",
                allow_temporary=body.allow_temporary,
                candidate_version_id=body.candidate_version_id,
                workflow_id=body.workflow_id,
                cycle_id=body.cycle_id,
                loop_item_id=body.loop_item_id,
                slice_id=body.slice_id)
            run = result["run"]
            target_address = result["target_context_address"]
            ledger.emit(
                conn, "mention.routed", task_id=tid,
                workflow_id=target_address.get("workflow_id"),
                run_id=run["id"],
                actor_type="human" if (principal is None or principal.is_human)
                else "role",
                actor=(principal.role if principal else None) or "human",
                payload={"source": result["source_context_address"],
                         "target": target_address,
                         "target_role_slug": target,
                         "reply_scope": body.reply_scope,
                         "queued": result["queued"],
                         "temporary": result["temporary"],
                         "reply_to": reply_to})
    except replies_service.UnauthorizedReply as exc:
        raise Forbidden(str(exc)) from exc
    except replies_service.InvalidAddress as exc:
        raise ValidationFailed(str(exc)) from exc
    except replies_service.ReplyBlocked as exc:
        raise Conflict(str(exc)) from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc
    runtime = hooks or RuntimeHooks()
    runtime.publish(conn, {"id": tid, "kind": "mention", "target": target})
    runtime.pump(run["id"],
                 "resume" if str(run.get("status")) == "suspended" else "wake")
    return {
        "run_id": run["id"],
        "run_kind": run["run_kind"],
        "status": run["status"],
        "queued": result["queued"],
        "temporary": result["temporary"],
        "task_id": tid,
        "target_role_slug": target,
        "reply_scope": body.reply_scope,
        "reply_to": reply_to,
        "source_context_address": result["source_context_address"],
        "target_context_address": target_address,
        "handled_in_context_address": result["handled_in_context_address"],
    }


def create_task_reply(conn, principal: Principal | None, tid: str, body,
                      *, hooks: RuntimeHooks | None = None) -> dict:
    access.assert_task_read(conn, principal, tid)
    return _reply(conn, principal, tid, body, hooks=hooks)


def reply_to_mention(conn, principal: Principal | None, mention_id: str, body,
                     *, hooks: RuntimeHooks | None = None) -> dict:
    row = conn.execute(
        "SELECT id, task_id, role_slug, payload_json FROM activities "
        "WHERE id=? AND kind='mention'", (mention_id,)).fetchone()
    if row is None or not row["task_id"]:
        raise NotFound("mention not found")
    tid = row["task_id"]
    access.assert_task_read(conn, principal, tid)
    payload = jloads(row["payload_json"], {})
    return _reply(
        conn, principal, tid, body,
        target=payload.get("target"), message=payload.get("message") or "",
        reply_to=str(row["id"]), hooks=hooks)
