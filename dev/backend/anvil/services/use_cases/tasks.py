"""Task use cases: CRUD, lifecycle, claims, dispatch, knowledge (#486).

HTTP handlers translate request models and call these functions; permissions,
transactions, audit and orchestration live here.
"""
from __future__ import annotations

import shlex
from ...util import ConflictError, jdumps, now_iso
from .. import access_control as access
from .. import artifact_sync, board as board_service, child_handoff, context_router
from .. import daemon as daemon_service, delegation_lineage, delegation_requests
from .. import dispatch as dispatch_service, governance, harvest, knowledge_card
from .. import knowledge_quality
from .. import knowledge_binding, ledger, repo_catalog, roles as roles_service
from .. import runs as runs_service, task_knowledge, tasks as tasks_service
from .. import workflow as workflow_service
from . import inputs
from .errors import Conflict, Forbidden, NotFound, ValidationFailed
from .message_guard import reject_placeholder_message
from .principal import Principal, require_human
from .runtime import RuntimeHooks
from .task_context import auth_run_context, held_conflict
from .unit_of_work import UnitOfWork


def _assert_session_task(conn, principal: Principal | None, tid: str) -> None:
    access.assert_task_read(conn, principal, tid)


# ---- create / roster ------------------------------------------------------


def _derive_task_title(body) -> str:
    title = (body.title or "").strip()
    if title and title.lower() != "untitled":
        return title
    for source in (body.description, body.reason):
        line = (source or "").strip().splitlines()[0].strip() if source else ""
        if line:
            return line[:80]
    target = (body.assignee or (body.assignees[0] if body.assignees else "")
              or "").strip()
    if body.parent_step_id and target:
        return f"委派给 {target}"
    return "未命名任务"


def _delegation_create_command(step: dict, body) -> str:
    args = ["anvil", "task", "create", shlex.quote(_derive_task_title(body))]
    args += ["--parent", shlex.quote(body.parent_id or "$ANVIL_TASK_ID")]
    args += ["--parent-step", shlex.quote(step["step_id"])]
    if body.assignee:
        args += ["--assignee", shlex.quote(body.assignee)]
    if body.assignees:
        args += ["--assignees", shlex.quote(",".join(body.assignees))]
    if not body.assignee and not body.assignees:
        args += ["--assignee", shlex.quote("<目标角色>")]
    if body.acceptance:
        args += ["--acceptance", shlex.quote("; ".join(body.acceptance))]
    if body.scope_paths:
        args += ["--scope-paths", shlex.quote(",".join(body.scope_paths))]
    if body.description:
        args += ["--description", shlex.quote(body.description)]
    if body.due_at:
        args += ["--due-at", shlex.quote(body.due_at)]
    if body.artifact_step_id:
        args += ["--artifact-step", shlex.quote(body.artifact_step_id)]
    if body.blocking_step_id:
        args += ["--blocking-step", shlex.quote(body.blocking_step_id)]
    if body.reason:
        args += ["--reason", shlex.quote(body.reason)]
    if body.template:
        args += ["--template", shlex.quote(body.template)]
    if body.ttl is not None:
        args += ["--ttl", str(body.ttl)]
    return " ".join(args)


def _record_delegation_block(conn, step, actor: str | None, reason: str,
                             body) -> None:
    """Record a denied delegation create attempt (observability only).

    The caller raises a rejection error, so this observability write must live
    in its own Unit-of-Work transaction to survive the request-level rollback
    (it used to ``conn.commit()`` before #486 moved commits to use cases).
    """
    try:
        with UnitOfWork(conn).transaction():
            ledger.emit(
                conn, "delegation.create_blocked",
                task_id=body.parent_id, workflow_id=step["workflow_id"],
                step_id=step["step_id"],
                actor_type=("human" if actor == "human"
                            else "role" if actor else "system"),
                actor=actor or "anonymous",
                payload={
                    "reason": reason,
                    "artifact_step_id": body.artifact_step_id,
                    "blocking_step_id": body.blocking_step_id,
                    "assignee": body.assignee,
                })
    except Exception:  # noqa: BLE001 —— observability failure keeps rejection result
        pass


def create_task(conn, principal: Principal | None, body, *,
                hooks: RuntimeHooks | None = None) -> dict:
    is_real_agent = bool(principal and principal.is_agent)
    if body.roster:
        body.assignees = list(dict.fromkeys([*(body.assignees or []), *body.roster]))
    if principal and principal.task_id and body.parent_id \
            and body.parent_id != principal.task_id:
        raise Forbidden("session is bound to another task")
    if is_real_agent:
        if body.issue_board_enabled:
            raise Forbidden("issue board must be enabled by a human")
        if not body.parent_id:
            raise Forbidden("agents may only create subtasks under a parent task")
        parent = tasks_service.get(conn, body.parent_id)
        if parent is None:
            raise NotFound("parent task not found")
        if not tasks_service.is_task_participant(
                conn, body.parent_id, principal.role):
            raise Forbidden("agent is not a participant of the parent task")
    if (body.artifact_step_id or body.blocking_step_id) and not body.parent_step_id:
        raise ValidationFailed(
            "artifact_step_id/blocking_step_id require parent_step_id")
    if body.parent_step_id:
        if not body.parent_id:
            raise ValidationFailed("parent_step_id requires parent_id")
        step = conn.execute(
            "SELECT ws.workflow_id, ws.step_id, ws.role_slug, ws.status "
            "FROM workflow_steps ws JOIN workflows w ON w.id=ws.workflow_id "
            "WHERE w.task_id=? AND ws.step_id=? "
            "ORDER BY w.created_at DESC, w.rowid DESC LIMIT 1",
            (body.parent_id, body.parent_step_id)).fetchone()
        if step is None:
            raise NotFound("parent step not found")
        if principal.role != step["role_slug"]:
            _record_delegation_block(
                conn, step, principal.role, "not_parent_role", body)
            raise Forbidden(
                f"only the parent step role '{step['role_slug']}' can create "
                f"a delegation for step {step['step_id']}; ask "
                f"agent:{step['role_slug']} to run: "
                f"{_delegation_create_command(step, body)}")
        if step["status"] not in ("pending", "running"):
            _record_delegation_block(
                conn, step, principal.role, "window_closed", body)
            if step["status"] in ("submitted", "approved"):
                detail = (
                    f"parent step {step['step_id']} is {step['status']}: the "
                    "delegation creation window has closed (已过创建窗口); "
                    "reopen the step or use the artifact-sync path to land "
                    "the artifact")
            else:
                detail = (
                    f"parent step {step['step_id']} is {step['status']}: a "
                    "delegation can only be created while the step is "
                    "pending or running")
            raise Conflict(detail)
        body.created_by = f"agent:{step['role_slug']}"
        target_roles = ([body.assignee] if body.assignee else []) + list(
            body.assignees or [])
        if step["role_slug"] in target_roles:
            raise Conflict(
                "cannot delegate to the current step's own role: "
                "the parent step would wait on itself; do the work in "
                "the current step or ask cindy to add a step")
        for slug in target_roles:
            role_row = roles_service.get(conn, slug)
            if role_row is None or not role_row.get("enabled", True):
                raise NotFound(f"delegate role not found or disabled: {slug}")
        if body.template == artifact_sync.TEMPLATE_NAME:
            if not body.artifact_step_id:
                raise ValidationFailed(
                    "artifact-sync template requires artifact_step_id")
            if not body.assignee:
                raise ValidationFailed(
                    "artifact-sync template requires a single assignee")
            try:
                resolved = artifact_sync.resolve(
                    scope_paths=body.scope_paths,
                    acceptance=body.acceptance,
                    ttl=body.ttl, due_at=body.due_at)
            except ConflictError as exc:
                raise Conflict(str(exc)) from exc
            body.scope_paths = resolved["scope_paths"]
            body.acceptance = resolved["acceptance"]
            body.due_at = resolved["due_at"]
        try:
            lineage = delegation_lineage.validate_lineage(
                conn, task_id=body.parent_id, parent_step_id=body.parent_step_id,
                artifact_step_id=body.artifact_step_id,
                blocking_step_id=body.blocking_step_id)
        except LookupError as exc:
            raise NotFound(str(exc)) from exc
        except ConflictError as exc:
            raise Conflict(str(exc)) from exc
        body.blocking_step_id = lineage["blocking_step_id"]
        if not body.type:
            body.type = "delegation"
    body.title = _derive_task_title(body)
    try:
        with UnitOfWork(conn).transaction():
            if body.parent_step_id and body.assignee and not body.assignees:
                existing = conn.execute(
                    "SELECT id FROM tasks WHERE parent_id=? AND parent_step_id=? "
                    "AND COALESCE(type,'')='delegation' AND COALESCE(assignee,'')=? "
                    "AND title=? AND COALESCE(artifact_step_id,'')=? "
                    "AND COALESCE(blocking_step_id,'')=? "
                    "AND status NOT IN ('done','closed') AND archived_at IS NULL "
                    "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                    (body.parent_id, body.parent_step_id, body.assignee, body.title,
                     body.artifact_step_id or "", body.blocking_step_id or ""),
                ).fetchone()
                if existing is not None:
                    ledger.emit(
                        conn, "delegation.create_deduped", task_id=body.parent_id,
                        step_id=body.parent_step_id,
                        payload={"existing_task_id": str(existing["id"]),
                                 "assignee": body.assignee, "title": body.title},
                    )
                    return tasks_service.get(conn, str(existing["id"]))
            if principal and principal.role and not body.parent_step_id:
                body.created_by = ("human" if principal.role == "human"
                                   else f"agent:{principal.role}")
            repos = [r.model_dump() if hasattr(r, "model_dump") else r
                     for r in (body.knowledge_repos or [])]
            task = tasks_service.create(
                conn, id=body.id, title=body.title, type=body.type,
                priority=body.priority, tags=body.tags, repo=body.repo,
                source_repo=body.source_repo, workspace_id=body.workspace_id,
                base_branch=body.base_branch, scope_paths=body.scope_paths,
                description=body.description, acceptance=body.acceptance,
                assignee=body.assignee, assignees=body.assignees,
                plan_first=body.plan_first, planner=body.planner,
                plan_seed=body.plan_seed, created_by=body.created_by,
                parent_id=body.parent_id, parent_step_id=body.parent_step_id,
                artifact_step_id=body.artifact_step_id,
                blocking_step_id=body.blocking_step_id, reason=body.reason,
                due_at=body.due_at, depends_on=body.depends_on,
                knowledge_repos=repos or None,
                knowledge_repos_source=(
                    "human" if principal is None or principal.role in (None, "human")
                    else "agent"),
                issue_board_enabled=body.issue_board_enabled,
                commit=False,
            )
            if is_real_agent:
                tasks_service.audit_create(
                    conn, task["id"], principal.role,
                    parent_id=body.parent_id,
                    parent_step_id=body.parent_step_id,
                    workspace_id=task.get("workspace_id"),
                    repo=task.get("repo"), commit=False)
            return task
    except LookupError as exc:
        raise NotFound("task not found") from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def assign_roles(conn, principal: Principal | None, tid: str, body, *,
                 hooks: RuntimeHooks | None = None) -> dict:
    require_human(principal, "assigning task roles")
    access.enforce_task_permission(conn, tid, "task.reassign")
    task = tasks_service.get(conn, tid)
    if task is None:
        raise NotFound("task not found")
    conflict = tasks_service.planning_conflict(conn, task)
    if conflict:
        raise Conflict(conflict)
    data = inputs.payload(body)
    roles = [str(r) for r in (data.get("roles") or [])]
    try:
        with UnitOfWork(conn).transaction():
            result = tasks_service.assign_roles(conn, tid, roles)
            if hooks is not None:
                hooks.publish(conn, {"id": tid, "kind": "assign"})
            return result
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def assign_existing_roles(conn, principal: Principal | None, tid: str, body, *,
                          hooks: RuntimeHooks | None = None) -> dict:
    task = tasks_service.get(conn, tid)
    if task is None:
        raise NotFound("task not found")
    agent = principal.role if principal else None
    if not agent or agent == "human":
        raise Forbidden(
            "agent planner session required; human uses /assign")
    if principal.task_id and principal.task_id != tid:
        raise Forbidden("session is bound to another task")
    planner = task.get("planner") or ""
    if agent != planner and not roles_service.is_onboarding(conn, agent):
        raise Forbidden(
            "only the task planner or onboarding assistant can bind a roster")
    data = inputs.payload(body)
    roles = [str(r).strip() for r in (data.get("roles") or []) if str(r).strip()]
    if not roles:
        raise ValidationFailed("roles is required")
    for slug in roles:
        if slug in roles_service.RESERVED_SLUGS:
            raise Conflict(roles_service.RESERVED_SLUG_HINT)
        role = roles_service.get(conn, slug)
        if role is None:
            raise Conflict(f"role {slug} does not exist")
        if not role.get("enabled", True):
            raise Conflict(f"role {slug} is disabled")
        if roles_service.is_onboarding(conn, slug):
            raise Conflict(f"onboarding assistant {slug} cannot join tasks")

    existing = list(task.get("assignees") or [])
    existing_set = set(existing)
    added = [r for r in roles if r not in existing_set]
    try:
        with UnitOfWork(conn).transaction():
            if existing and added:
                authorized = board_service.authorized_assignee_additions(conn, tid)
                missing = [r for r in added if r not in authorized]
                if missing:
                    draft = board_service.propose_assignee_additions(
                        conn, tid, agent, missing,
                        reason=str(data.get("reason") or "").strip() or None)
                    if hooks is not None:
                        hooks.publish(conn, {
                            "id": tid, "kind": "assign_proposed", "by": agent})
                    return {
                        "status": "pending_review",
                        "task_id": tid,
                        "draft_id": draft.get("id"),
                        "requested_assignees": missing,
                        "message": "任务已有 assignees；角色追加提案已提交给 human。"
                                   "human 反馈/批准后，重新执行 anvil task assign。",
                    }
            if added:
                running_id, running_roles = board_service.running_workflow_roles(
                    conn, tid)
                uncovered = [slug for slug in added if slug not in running_roles]
                if running_id and uncovered:
                    raise Conflict(
                        f"task has a running workflow ({running_id}) that does not "
                        f"assign roles: {', '.join(uncovered)}. Submit a workflow "
                        "revision that includes them and get it approved before binding; "
                        "binding now would create participants with no steps.")
            result = (tasks_service.add_assignees(conn, tid, roles) if existing
                      else tasks_service.assign_roles(conn, tid, roles))
            summary = "、".join(roles)
            ledger.emit_activity(
                conn, task_id=tid, role_slug=agent, kind="comment",
                payload=jdumps({
                    "body": (f"在现有 Roster 上追加角色：{summary}。" if existing
                             else f"基于现有角色库绑定任务 Roster：{summary}。")}),
                now=now_iso())
            ledger.emit_audit(
                conn, role_slug=agent, task_id=tid,
                action="task.assign_existing",
                payload=jdumps({"roles": roles, "added": added,
                                "existing": existing, "planner": planner}),
                now=now_iso())
            if hooks is not None:
                hooks.publish(conn, {"id": tid, "kind": "assign", "by": agent})
            return result
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


# ---- lifecycle ------------------------------------------------------------


def patch_task(conn, principal: Principal | None, tid: str, body, *,
               force: bool = False, hooks: RuntimeHooks | None = None) -> dict:
    require_human(principal, "patching a task")
    task = tasks_service.get(conn, tid)
    if task is None:
        raise NotFound("task not found")
    fields = body.model_dump(exclude_none=True)
    if "issue_board_enabled" in fields:
        if fields["issue_board_enabled"]:
            raise Conflict(
                "issue board can only be enabled when creating the task")
        findings_count = conn.execute(
            "SELECT COUNT(*) AS n FROM task_findings WHERE task_id=?", (tid,)
        ).fetchone()["n"]
        if findings_count and not force:
            raise Conflict(
                "task has findings; pass force=true to hide the issue board")
    try:
        with UnitOfWork(conn).transaction():
            repos = fields.pop("knowledge_repos", None)
            if repos is not None:
                repos = [r if isinstance(r, dict) else {"repo": str(r)}
                         for r in repos]
                knowledge_binding.set_manual(
                    conn, tid, repos, source="human", lock=True)
            t = tasks_service.update(conn, tid, **fields)
            if t is None:
                raise NotFound("task not found")
            if hooks is not None:
                hooks.publish(conn, {"id": tid, "kind": "knowledge-repos"})
            return t
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def delete_task(conn, principal: Principal | None, tid: str, *,
                force: bool = False, manager=None,
                hooks: RuntimeHooks | None = None) -> dict:
    require_human(principal, "deleting a task")
    access.enforce_task_permission(conn, tid, "task.delete")
    cleanup_sink: dict = {}
    try:
        with UnitOfWork(conn).transaction():
            deleted = tasks_service.delete(
                conn, tid, force=force,
                role=principal.role if principal else "human",
                manager=manager, cleanup_sink=cleanup_sink)
            if not deleted:
                raise NotFound("task not found")
            if hooks is not None:
                hooks.publish(conn, {"id": tid, "deleted": True})
            return {"deleted": True, "job": cleanup_sink.get("job")}
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def cancel_task(conn, principal: Principal | None, tid: str, *,
                hooks: RuntimeHooks | None = None) -> dict:
    require_human(principal, "cancelling a task")
    access.enforce_task_permission(conn, tid, "task.cancel")
    try:
        with UnitOfWork(conn).transaction():
            result = tasks_service.cancel(
                conn, tid, principal.role if principal else "human")
            if hooks is not None:
                hooks.publish(conn, {"id": tid, "status": result["status"]})
            return result
    except LookupError as exc:
        raise NotFound("task not found") from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def reopen_task(conn, principal: Principal | None, tid: str, *,
                hooks: RuntimeHooks | None = None) -> dict:
    require_human(principal, "reopening a task")
    access.enforce_task_permission(conn, tid, "task.reopen")
    try:
        with UnitOfWork(conn).transaction():
            result = tasks_service.reopen(
                conn, tid, principal.role if principal else "human")
    except LookupError as exc:
        raise NotFound("task not found") from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc
    if result["status"] == "in_progress":
        _resume_after_reopen(conn, tid, hooks or RuntimeHooks())
    if hooks is not None:
        hooks.publish(conn, {"id": tid, "status": result["status"]})
    return result


def _resume_after_reopen(conn, tid: str, hooks: RuntimeHooks) -> None:
    """Reopen resumes existing execution without waiting for the watchdog."""
    if hooks.orchestrator is None or not hooks.db_path:
        return
    mgr = daemon_service.get_manager()
    for item in workflow_service.resume_runs_for_task(conn, tid):
        if item.get("run_status") == "running":
            if mgr is None:
                continue
            try:
                st = mgr.status(item["role_slug"])
            except Exception:  # noqa: BLE001
                st = {}
            if st.get("switching"):
                continue
            if daemon_service.is_busy_or_queued(st):
                continue
        hooks.pump(item["run_id"], "resume")


def archive_task(conn, principal: Principal | None, tid: str, *,
                 hooks: RuntimeHooks | None = None) -> dict:
    require_human(principal, "archiving a task")
    try:
        with UnitOfWork(conn).transaction():
            result = tasks_service.archive(
                conn, tid, principal.role if principal else "human")
            if hooks is not None:
                hooks.publish(conn, {"id": tid, "archived": True})
            return result
    except LookupError as exc:
        raise NotFound("task not found") from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def unarchive_task(conn, principal: Principal | None, tid: str, *,
                   hooks: RuntimeHooks | None = None) -> dict:
    require_human(principal, "unarchiving a task")
    try:
        with UnitOfWork(conn).transaction():
            result = tasks_service.unarchive(
                conn, tid, principal.role if principal else "human")
            if hooks is not None:
                hooks.publish(conn, {"id": tid, "archived": False})
            return result
    except LookupError as exc:
        raise NotFound("task not found") from exc


def archive_completed_tasks(conn, principal: Principal | None, *,
                            workspace_id: str | None = None) -> list[dict]:
    require_human(principal, "archiving completed tasks")
    with UnitOfWork(conn).transaction():
        return tasks_service.archive_completed(
            conn, workspace_id=workspace_id,
            role=principal.role if principal else "human")


# ---- claims / submit / review --------------------------------------------


def claim_task(conn, principal: Principal | None, tid: str, body, *,
               hooks: RuntimeHooks | None = None) -> dict:
    access.assert_task_bound(conn, principal, tid)
    data = inputs.payload(body)
    try:
        with UnitOfWork(conn).transaction():
            result = tasks_service.claim(
                conn, tid,
                (principal.role if principal else None) or "qa-role",
                data.get("paths"), work_class=data.get("work_class"))
            if hooks is not None:
                hooks.publish(conn, {"id": tid, "status": result["status"]})
            return result
    except LookupError as exc:
        raise NotFound("task not found") from exc
    except governance.ClaimDenied as exc:
        raise Conflict(str(exc), detail=exc.facts, details=exc.facts) from exc
    except ConflictError as exc:
        structured = getattr(exc, "as_dict", None)
        if callable(structured):
            payload = structured()
            raise Conflict(
                str(exc), detail=payload, details=payload) from exc
        raise Conflict(str(exc)) from exc


def unclaim_task(conn, principal: Principal | None, tid: str, *,
                 hooks: RuntimeHooks | None = None) -> dict:
    _assert_session_task(conn, principal, tid)
    try:
        with UnitOfWork(conn).transaction():
            result = tasks_service.unclaim(
                conn, tid, principal.role if principal else None)
            if hooks is not None:
                hooks.publish(conn, {"id": tid, "status": result["status"]})
            return result
    except LookupError as exc:
        raise NotFound("task not found") from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def heartbeat_task(conn, principal: Principal | None, tid: str) -> dict:
    _assert_session_task(conn, principal, tid)
    try:
        with UnitOfWork(conn).transaction():
            result = tasks_service.heartbeat(
                conn, tid, principal.role if principal else None)
            if principal and principal.run_id:
                workflow_service.renew_step_lease_for_run(
                    conn, principal.run_id)
            return result
    except LookupError as exc:
        raise NotFound("task not found") from exc


def submit_task(conn, principal: Principal | None, tid: str, body, *,
                hooks: RuntimeHooks | None = None) -> dict:
    _assert_session_task(conn, principal, tid)
    data = inputs.payload(body)
    if principal and principal.role and principal.role != "human":
        running = conn.execute(
            "SELECT 1 FROM workflows WHERE task_id=? AND status='running' LIMIT 1",
            (tid,),
        ).fetchone()
        if running is not None:
            raise Conflict(
                "task has a running workflow; use "
                "`anvil step submit <workflow_id> <step_id>`")
    team = tasks_service.is_team_task(conn, tid)
    try:
        with UnitOfWork(conn).transaction():
            result = tasks_service.submit(
                conn, tid, summary=data.get("summary"),
                branch=data.get("branch"),
                changed_paths=data.get("changed_paths"),
                role=principal.role if principal else None,
                force_terminate_workflow=bool(
                    data.get("force_terminate_workflow")))
            if hooks is not None:
                hooks.publish(conn, {"id": tid, "status": result["status"]})
    except LookupError as exc:
        raise NotFound("task not found") from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc
    if not team and hooks is not None:
        active = runs_service.find_active_run(conn, tid, slice_key=None)
        if active and active["status"] == "running":
            hooks.pump(active["id"], "submit")
    return result


def review_task(conn, principal: Principal | None, tid: str, body, *,
                hooks: RuntimeHooks | None = None) -> dict:
    require_human(principal, "reviewing a task")
    task = tasks_service.get(conn, tid)
    if task is not None and str(task.get("type") or "") == "delegation":
        raise Conflict(
            "delegation tasks are accepted with delegation-accept/"
            "delegation-reject by their publisher")
    access.enforce_task_permission(conn, tid, "task.final_review")
    data = inputs.payload(body)
    try:
        with UnitOfWork(conn).transaction():
            result = tasks_service.review(
                conn, tid, bool(data.get("approve")),
                principal.role if principal else "human",
                feedback=data.get("feedback"),
                rework_targets=data.get("rework_targets"),
                acceptance_criteria=data.get("acceptance_criteria"),
                target_slice_id=data.get("target_slice_id"),
                target_step_id=data.get("target_step_id"))
            if hooks is not None:
                hooks.publish(conn, {"id": tid, "status": result["status"]})
    except LookupError as exc:
        raise NotFound("task not found") from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc
    if hooks is not None:
        active = runs_service.find_active_run(conn, tid, slice_key=None)
        if active and active["status"] == "reviewing":
            hooks.resume_review(active["id"], bool(data.get("approve")))
    return result


# ---- conversation ---------------------------------------------------------


def context_note_task(conn, principal: Principal | None, tid: str, body, *,
                      hooks: RuntimeHooks | None = None) -> dict:
    _assert_session_task(conn, principal, tid)
    role = (principal.role if principal else None) or "human"
    if role != "human":
        allowed = (
            tasks_service.is_task_participant(conn, tid, role)
            or context_router.is_participant(conn, tid, role)
            or roles_service.is_onboarding(conn, role))
        if not allowed:
            raise Forbidden("role is not a participant of this task")
    data = inputs.payload(body)
    try:
        with UnitOfWork(conn).transaction():
            result = tasks_service.context_note(
                conn, tid, role,
                str(data.get("body") or data.get("message") or ""),
                str(data.get("for_step") or "").strip() or None)
            if hooks is not None:
                hooks.publish(conn, {"id": tid, "kind": "note"})
            return result
    except LookupError as exc:
        raise NotFound("task not found") from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def comment_task(conn, principal: Principal | None, tid: str, body, *,
                 hooks: RuntimeHooks | None = None) -> dict:
    _assert_session_task(conn, principal, tid)
    role = (principal.role if principal else None) or "human"
    message = body.body or ""
    reject_placeholder_message(role, message, channel="comment")
    if (principal and principal.role and principal.role != "human"
            and "```anvil-slice-criteria" in message):
        raise ValidationFailed(
            "do not paste the anvil-slice-criteria block into a visible "
            "comment; use anvil task comment --criteria-file <json>")
    data = body.model_dump()
    conflict = held_conflict(conn, tid, principal, data)
    if conflict is not None:
        raise conflict
    ctx = auth_run_context(conn, principal, tid)
    try:
        with UnitOfWork(conn).transaction():
            result = tasks_service.comment(
                conn, tid, role, message,
                slice_key=ctx["slice_key"], step_id=ctx["step_id"],
                run_id=ctx["run_id"], criteria=body.criteria)
            if hooks is not None:
                hooks.publish(conn, {"id": tid, "kind": "comment"})
            return result
    except LookupError as exc:
        raise NotFound("task not found") from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


# ---- dispatch -------------------------------------------------------------


def create_dispatch(conn, principal: Principal | None, tid: str, body, *,
                    hooks: RuntimeHooks | None = None) -> dict:
    access.assert_task_read(conn, principal, tid)
    data = inputs.payload(body)
    inputs.reject_legacy_execution_inputs(data)
    if data.get("repo") or data.get("workspace_id") or data.get("base_branch"):
        raise ValidationFailed(
            "dispatch inherits the source task's repo/workspace/base_branch; "
            "remove repo/workspace_id/base_branch from the request")
    target_role = str(data.get("target_role") or "").strip()
    message = str(data.get("message") or "").strip()
    if not target_role or not message:
        raise ValidationFailed("target_role and message are required")
    source_run_id = data.get("source_run_id") or (
        principal.run_id if principal else None)
    source_slice_key = str(data.get("cycle_id") or "").strip() or None
    source_step_id = str(
        data.get("source_step_id") or data.get("slice_id")
        or data.get("logical_step_id") or "").strip() or None
    if source_run_id:
        run = conn.execute(
            "SELECT task_id, cycle_key, step_id FROM runs WHERE id=?",
            (source_run_id,)).fetchone()
        if run is None or run["task_id"] != tid:
            source_run_id = None
        else:
            source_slice_key = source_slice_key or run["cycle_key"]
            source_step_id = source_step_id or run["step_id"]
    requester = ("human" if (principal is None or principal.is_human
                             or principal.test_bypass)
                 else principal.role)
    try:
        with UnitOfWork(conn).transaction():
            result = dispatch_service.create_dispatch(
                conn, source_task_id=tid, target_role=target_role,
                message=message, requester=requester,
                title=data.get("title"),
                acceptance=[str(x) for x in (data.get("acceptance") or [])],
                scope_paths=[str(x) for x in (data.get("scope_paths") or [])],
                source_slice_key=source_slice_key,
                source_step_id=source_step_id,
                source_run_id=source_run_id,
                force=bool(data.get("force")),
                reason_code="explicit_mention" if source_run_id else "explicit",
                reason_json={"explicit_mode": data.get("context_mode") or "dispatch"},
            )
            if hooks is not None:
                hooks.publish(conn, {"id": tid, "kind": "dispatch"})
    except dispatch_service.DispatchError as exc:
        raise Conflict(str(exc)) from exc
    if hooks is not None:
        run = result.get("run")
        if run and not result.get("reused"):
            hooks.pump_or_job(
                run["id"], "wake",
                str((result.get("task") or {}).get("id") or tid))
    return result


# ---- delegations ----------------------------------------------------------


def _delegation_actor(conn, task: dict, principal: Principal | None) -> str:
    if principal is None:
        raise Forbidden("only the delegator (publisher) or a human can close out, "
                        "accept or reject this delegation")
    if principal.role == "human" or principal.test_bypass:
        return "human"
    handoff = child_handoff.route(conn, task)
    created = str(task.get("created_by") or "")
    original = created[len("agent:"):] if created.startswith("agent:") else ""
    owner = str(task.get("assignee") or "")
    allowed = {role for role in (handoff.publisher, original) if role}
    if principal.role and principal.role in allowed and principal.role != owner:
        return principal.role
    raise Forbidden(
        "only the delegator (publisher) or a human can close out, "
        "accept or reject this delegation")


def accept_delegation(conn, principal: Principal | None, tid: str, *,
                      hooks: RuntimeHooks | None = None) -> dict:
    task = tasks_service.get(conn, tid)
    if task is None:
        raise NotFound("task not found")
    actor = _delegation_actor(conn, task, principal)
    try:
        with UnitOfWork(conn).transaction():
            result = tasks_service.accept_delegation(conn, tid, actor)
            if hooks is not None:
                hooks.publish(conn, {"id": tid, "status": result["status"]})
            return result
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def reject_delegation(conn, principal: Principal | None, tid: str, body, *,
                      hooks: RuntimeHooks | None = None) -> dict:
    task = tasks_service.get(conn, tid)
    if task is None:
        raise NotFound("task not found")
    actor = _delegation_actor(conn, task, principal)
    data = inputs.payload(body)
    try:
        with UnitOfWork(conn).transaction():
            result = tasks_service.reject_delegation(
                conn, tid, actor, str(data.get("feedback") or ""))
            if hooks is not None:
                hooks.publish(conn, {"id": tid, "status": result["status"]})
            return result
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def withdraw_delegation(conn, principal: Principal | None, tid: str,
                        body=None, *, hooks: RuntimeHooks | None = None) -> dict:
    task = tasks_service.get(conn, tid)
    if task is None:
        raise NotFound("task not found")
    actor = _delegation_actor(conn, task, principal)
    data = inputs.payload(body)
    try:
        with UnitOfWork(conn).transaction():
            result = tasks_service.withdraw_delegation(
                conn, tid, actor, reason=data.get("reason"))
            if hooks is not None:
                hooks.publish(conn, {"id": tid, "status": result["status"]})
            return result
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def accept_covered_delegation(conn, principal: Principal | None, tid: str,
                              body=None, *,
                              hooks: RuntimeHooks | None = None) -> dict:
    task = tasks_service.get(conn, tid)
    if task is None:
        raise NotFound("task not found")
    actor = _delegation_actor(conn, task, principal)
    data = inputs.payload(body)
    try:
        with UnitOfWork(conn).transaction():
            result = tasks_service.accept_covered_delegation(
                conn, tid, actor, reason=data.get("reason"))
            if hooks is not None:
                hooks.publish(conn, {"id": tid, "status": result["status"]})
            return result
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def create_delegation_request(conn, principal: Principal | None, tid: str,
                              body) -> dict:
    _assert_session_task(conn, principal, tid)
    try:
        with UnitOfWork(conn).transaction():
            return delegation_requests.create_request(
                conn, task_id=tid, parent_step_id=body.parent_step_id,
                assignee=body.assignee, artifact_step_id=body.artifact_step_id,
                blocking_step_id=body.blocking_step_id,
                scope_paths=body.scope_paths, acceptance=body.acceptance,
                title=body.title, description=body.description,
                reason=body.reason, ttl=body.ttl,
                requested_by=principal.role if principal else None,
                template=body.template)
    except LookupError as exc:
        raise NotFound(str(exc)) from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc
    except ValueError as exc:
        raise ValidationFailed(str(exc)) from exc


def consume_delegation_request(conn, principal: Principal | None, rid: str) -> dict:
    try:
        with UnitOfWork(conn).transaction():
            return delegation_requests.consume_request(
                conn, rid, actor=principal.role if principal else None)
    except LookupError as exc:
        raise NotFound("delegation request not found") from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


# ---- knowledge repos ------------------------------------------------------


def _knowledge_repo_payload(conn, task: dict) -> dict:
    return {
        "task_id": task["id"],
        "locked": bool(task.get("knowledge_repos_locked")),
        "state": task.get("knowledge_binding_state"),
        "repos": task.get("knowledge_repos") or [],
        "scope": knowledge_binding.retrieval_scope(conn, task),
    }


def get_task_knowledge_repos(conn, principal: Principal | None, tid: str) -> dict:
    task = tasks_service.get(conn, tid)
    if task is None:
        raise NotFound("task not found")
    access.assert_task_read(conn, principal, tid)
    return _knowledge_repo_payload(conn, task)


def reauto_task_knowledge_repos(conn, principal: Principal | None, tid: str, *,
                                hooks: RuntimeHooks | None = None) -> dict:
    require_human(principal, "re-detecting task knowledge repos")
    task = tasks_service.get(conn, tid)
    if task is None:
        raise NotFound("task not found")
    with UnitOfWork(conn).transaction():
        tasks_service.update_task_fields(
            conn, tid, fields={"knowledge_repos_locked": 0},
            touch_updated_at=False)
        repo_catalog.invalidate_catalog()
        knowledge_binding.auto_bind(
            conn, tasks_service.get(conn, tid) or task)
        task = tasks_service.get(conn, tid)
        if hooks is not None:
            hooks.publish(conn, {"id": tid, "kind": "knowledge-repos"})
    return _knowledge_repo_payload(conn, task)


def accept_suggested_repo(conn, principal: Principal | None, tid: str,
                          repo: str) -> dict:
    require_human(principal, "accepting a suggested repo")
    task = tasks_service.get(conn, tid)
    if task is None:
        raise NotFound("task not found")
    with UnitOfWork(conn).transaction():
        cur = conn.execute(
            "UPDATE task_knowledge_repos SET status='applied', source='human', "
            "updated_at=? WHERE task_id=? AND repo=? AND status='suggested'",
            (now_iso(), tid, repo))
        if cur.rowcount == 0:
            raise NotFound("suggestion not found")
        ledger.emit_audit(
            conn, role_slug="human", task_id=tid,
            action="task.knowledge_suggestion_accept",
            payload="{}", now=now_iso())
    return _knowledge_repo_payload(conn, tasks_service.get(conn, tid))


def dismiss_suggested_repo(conn, principal: Principal | None, tid: str,
                           repo: str) -> dict:
    require_human(principal, "dismissing a suggested repo")
    task = tasks_service.get(conn, tid)
    if task is None:
        raise NotFound("task not found")
    with UnitOfWork(conn).transaction():
        cur = conn.execute(
            "UPDATE task_knowledge_repos SET status='dismissed', updated_at=? "
            "WHERE task_id=? AND repo=? AND status='suggested'",
            (now_iso(), tid, repo))
        if cur.rowcount == 0:
            raise NotFound("suggestion not found")
        ledger.emit_audit(
            conn, role_slug="human", task_id=tid,
            action="task.knowledge_suggestion_dismiss",
            payload="{}", now=now_iso())
    return _knowledge_repo_payload(conn, tasks_service.get(conn, tid))


# ---- task knowledge -------------------------------------------------------


def create_task_knowledge(conn, principal: Principal | None, tid: str, body) -> dict:
    data = inputs.payload(body)
    is_real_agent = bool(principal and principal.is_agent)
    if is_real_agent:
        access.assert_task_read(conn, principal, tid)
    participant = (not is_real_agent
                   or tasks_service.is_task_participant(
                       conn, tid, principal.role))
    harvester = (is_real_agent and principal.role is not None
                 and roles_service.is_onboarding(conn, principal.role))
    if not participant and not harvester:
        raise Forbidden("agent is not a participant of this task")
    requested_status = data.get("status")
    if not participant:
        if requested_status not in (None, "proposed"):
            raise Forbidden(
                "knowledge harvester can only create proposed task knowledge")
        status = "proposed"
    else:
        status = str(requested_status or "active")
    try:
        with UnitOfWork(conn).transaction():
            return task_knowledge.create(
                conn, tid,
                title=str(data.get("title") or "").strip(),
                tldr=str(data.get("tldr") or "").strip(),
                kind=str(data.get("kind") or ""),
                fields=data.get("fields") or {},
                tags=data.get("tags") or [],
                source_role=principal.role if principal else None,
                status=status,
            )
    except LookupError as exc:
        raise NotFound("task not found") from exc
    except knowledge_card.IncompleteKnowledgeError as exc:
        raise ValidationFailed(str(exc)) from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def approve_task_knowledge(conn, principal: Principal | None, tid: str,
                           kid: str) -> dict:
    require_human(principal, "approving task knowledge")
    task = tasks_service.get(conn, tid)
    card = task_knowledge.get(conn, kid)
    if task is None or card is None or card.get("task_id") != tid:
        raise NotFound("knowledge not found")
    try:
        with UnitOfWork(conn).transaction():
            return task_knowledge.approve(
                conn, kid, actor=(principal.role if principal else None) or "human")
    except knowledge_quality.QualityGateError as exc:
        raise Conflict(
            str(exc),
            detail={"message": str(exc), "quality": exc.quality},
            details={"quality": exc.quality},
        ) from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def update_task_knowledge(conn, principal: Principal | None, tid: str, kid: str,
                          body) -> dict:
    require_human(principal, "updating task knowledge")
    task = tasks_service.get(conn, tid)
    card = task_knowledge.get(conn, kid)
    if task is None or card is None or card.get("task_id") != tid:
        raise NotFound("knowledge not found")
    data = inputs.payload(body)
    try:
        with UnitOfWork(conn).transaction():
            return task_knowledge.update(
                conn, kid, title=data.get("title"), tldr=data.get("tldr"),
                fields=data.get("fields"), tags=data.get("tags"),
                review_at=data.get("review_at"),
                expected_version=data.get("expected_version"),
                actor=(principal.role if principal else None) or "human")
    except knowledge_quality.QualityGateError as exc:
        raise Conflict(
            str(exc),
            detail={"message": str(exc), "quality": exc.quality},
            details={"quality": exc.quality},
        ) from exc
    except LookupError as exc:
        raise NotFound("knowledge not found") from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def promote_task_knowledge(conn, principal: Principal | None, tid: str,
                           kid: str, body) -> dict:
    card = task_knowledge.get(conn, kid)
    if card is None or card.get("task_id") != tid:
        raise NotFound("knowledge not found")
    data = inputs.payload(body)
    repo = str(data.get("repo") or "").strip()
    if not repo:
        raise ValidationFailed("repo is required")
    is_real_agent = bool(principal and principal.is_agent)
    if is_real_agent:
        access.assert_task_read(conn, principal, tid)
    if is_real_agent and principal.role != card.get("source_role"):
        raise Forbidden("agent did not author this card")
    try:
        with UnitOfWork(conn).transaction():
            return harvest.task_card_to_repo(
                conn, kid, repo,
                actor=(principal.role if principal else None) or "human",
                status="proposed")
    except LookupError as exc:
        raise NotFound("knowledge not found") from exc
    except Exception as exc:  # noqa: BLE001
        raise Conflict(str(exc)) from exc


def delete_task_knowledge(conn, principal: Principal | None, tid: str,
                          kid: str) -> None:
    require_human(principal, "deleting task knowledge")
    with UnitOfWork(conn).transaction():
        if not task_knowledge.delete(conn, kid, task_id=tid):
            raise NotFound("knowledge not found")
