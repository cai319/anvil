"""Plan-first orchestration helpers and use cases (#486)."""
from __future__ import annotations

from ... import config
from ...util import ConflictError, now_iso
from .. import access_control as access
from .. import clarification, planning, roles as roles_service, runs as runs_service
from .. import task_workspace, tasks as tasks_service
from . import inputs
from .errors import Conflict, NotFound, ValidationFailed
from .principal import Principal, require_human
from .runtime import RuntimeHooks
from .unit_of_work import UnitOfWork


def _ensure_task_workspace(conn, tid: str) -> None:
    try:
        task_workspace.ensure(conn, tid, create_dir=True)
    except Exception:  # noqa: BLE001
        pass


def clarification_planner(conn, task: dict) -> str:
    planner = str(task.get("planner") or "")
    if planner:
        return planner
    planner = roles_service.ensure_onboarding(conn)["slug"]
    with UnitOfWork(conn).transaction():
        tasks_service.update_task_fields(
            conn, task["id"], fields={"planner": planner}, now=now_iso())
    return planner


def clarify_if_needed(conn, tid: str, planner: str, assignees: list[str],
                      hooks: RuntimeHooks, *, human_message: str | None = None,
                      sender: str = "human", reason: str | None = None) -> dict | None:
    """First planning stage prefers clarification; None means continue planning."""
    task = tasks_service.get(conn, tid)
    if task is None or not clarification.can_clarify(
            conn, tid, planner=planner):
        return None
    status = str(task.get("clarification_status") or "none")
    if status in ("none", "stale"):
        clarification.start(
            conn, tid, planner=planner, actor=sender, reason=reason)
    elif status == "in_progress":
        if human_message is None:
            return {
                "mode": "clarifying",
                "planner": planner,
                "clarification": clarification.get_state(conn, tid),
            }
    else:
        return None
    if hooks.deferred:
        _ensure_task_workspace(conn, tid)
    run = clarification.start_clarify_run(
        conn, hooks.db_path or "", hooks.orchestrator,
        tid, planner, assignees=assignees, human_message=human_message,
        replace_active=True, reason=reason)
    hooks.job(getattr(hooks.orchestrator, "last_job", None))
    state = clarification.get_state(conn, tid)
    hooks.publish(conn, {"id": tid, "kind": "clarify", "round": state["round"]})
    return {"mode": "clarifying", "planner": planner,
            "clarification": state, "run": run}


def start_planner_run(conn, tid: str, planner: str, assignees: list[str],
                      hooks: RuntimeHooks, *, extra_constraint: str = "",
                      replace_active: bool = False) -> dict:
    """Wake the planner (onboarding assistant / task planner) for a draft."""
    if hooks.deferred:
        _ensure_task_workspace(conn, tid)
    try:
        run = planning.start_planner_run(
            conn, hooks.db_path or "", hooks.orchestrator,
            tid, planner, assignees=assignees,
            extra_constraint=extra_constraint,
            replace_active=replace_active,
        )
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc
    hooks.job(getattr(hooks.orchestrator, "last_job", None))
    hooks.publish(conn, {"id": tid, "kind": "plan", "planner": planner})
    return run


def _assignee_slugs(conn, tid: str) -> list[str]:
    return [x["role_slug"] for x in conn.execute(
        "SELECT role_slug FROM task_assignees WHERE task_id=? ORDER BY joined_at",
        (tid,))]


def plan_task(conn, principal: Principal | None, tid: str,
              hooks: RuntimeHooks) -> dict:
    require_human(principal, "planning a task")
    access.assert_task_read(conn, principal, tid)
    t = tasks_service.get(conn, tid)
    if t is None:
        raise NotFound("task not found")
    planner = t.get("planner")
    if not planner:
        if config.onboarding_enabled():
            planner = roles_service.ensure_onboarding(conn)["slug"]
            with UnitOfWork(conn).transaction():
                tasks_service.update_task_fields(
                    conn, tid, fields={"planner": planner}, now=now_iso())
        else:
            raise Conflict("task has no planner and onboarding is disabled")
    if roles_service.get(conn, planner) is None:
        raise Conflict(f"planner {planner} not found")
    assignees = _assignee_slugs(conn, tid)
    if planner not in assignees and not roles_service.is_onboarding(conn, planner):
        raise Conflict(f"planner {planner} is not a task assignee")
    clarified = clarify_if_needed(
        conn, tid, planner, assignees, hooks, reason=None)
    if clarified:
        return clarified
    return start_planner_run(
        conn, tid, planner, assignees, hooks)


def dispatch_task(conn, principal: Principal | None, tid: str,
                  hooks: RuntimeHooks) -> dict:
    require_human(principal, "dispatching a task")
    access.assert_task_read(conn, principal, tid)
    t = tasks_service.get(conn, tid)
    if t is None:
        raise NotFound("task not found")
    assignees = _assignee_slugs(conn, tid)
    for role in assignees:
        role_row = roles_service.get(conn, role)
        if role_row is None:
            if roles_service.is_deleted(conn, role):
                raise Conflict(f"role {role} has been deleted")
            continue
        if not role_row.get("enabled", True):
            raise Conflict(f"role {role} is disabled")
    pending = conn.execute(
        "SELECT id, kind FROM board_drafts WHERE source_task=? AND status='pending'",
        (tid,)).fetchone()
    if pending:
        return {"mode": "pending_review", "draft_id": pending["id"],
                "draft_kind": pending["kind"] or "tasks"}

    onboarding_enabled = config.onboarding_enabled()
    running_workflow = conn.execute(
        "SELECT 1 FROM workflows WHERE task_id=? AND status='running' LIMIT 1",
        (tid,)).fetchone()
    force_board_plan = (bool(t.get("issue_board_enabled"))
                        and running_workflow is None)
    planner = None
    if force_board_plan:
        planner = t.get("planner") or (
            roles_service.ensure_onboarding(conn)["slug"]
            if onboarding_enabled else None)
        if not planner:
            raise Conflict(
                "issue board requires onboarding/planner; enable onboarding or set a planner")
        if roles_service.get(conn, planner) is None:
            raise Conflict(f"planner {planner} not found")
    elif t.get("plan_first"):
        planner = t.get("planner") or (
            roles_service.ensure_onboarding(conn)["slug"]
            if onboarding_enabled else None)
        if not planner:
            raise Conflict(
                "plan_first requires onboarding/planner; enable onboarding or set a planner")
        if roles_service.get(conn, planner) is None:
            raise Conflict(f"planner {planner} not found")
        if not t.get("planner"):
            with UnitOfWork(conn).transaction():
                tasks_service.update_task_fields(
                    conn, tid, fields={"planner": planner}, now=now_iso())
    elif not assignees and onboarding_enabled:
        planner = roles_service.ensure_onboarding(conn)["slug"]
    elif len(assignees) >= 2 and onboarding_enabled:
        planner = roles_service.ensure_onboarding(conn)["slug"]
    else:
        cindy_mode = str(getattr(config, "KNOWLEDGE_CINDY_MODE", "tagless")).lower()
        tagless = not (t.get("tags") or [])
        weak = t.get("knowledge_binding_state") in (
            "suggested", "needs_cindy", "fallback")
        if (onboarding_enabled and cindy_mode != "off"
                and getattr(config, "KNOWLEDGE_REPOS_ENABLED", True)
                and str(getattr(config, "KNOWLEDGE_BINDING_MODE", "auto")).lower() != "off"
                and (cindy_mode == "always" or tagless or weak)):
            planner = roles_service.ensure_onboarding(conn)["slug"]

    if not assignees and planner is None:
        raise Conflict(
            "task has no assignees and onboarding is disabled; bind at least one role")

    if planner:
        if planner not in assignees and not roles_service.is_onboarding(conn, planner):
            raise Conflict(f"planner {planner} is not a task assignee")
        clarified = clarify_if_needed(
            conn, tid, planner, assignees, hooks)
        if clarified:
            return clarified
        run = start_planner_run(
            conn, tid, planner, assignees, hooks)
        return {"mode": "planning", "planner": planner, "run": run}

    runs = []
    if hooks.orchestrator is not None:
        _ensure_task_workspace(conn, tid)
    for role in assignees:
        existing = runs_service.find_active_run(conn, tid, role, slice_key=None)
        run = existing or runs_service.create_run(conn, role, tid)
        if not existing:
            hooks.pump_or_job(run["id"], "wake", tid)
        runs.append(run)
    return {"mode": "direct", "runs": runs}
