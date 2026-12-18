"""Clarification / Intent Brief use cases (#486)."""
from __future__ import annotations

from ...util import ConflictError
from .. import access_control as access
from .. import clarification as clarification_service
from .. import planning as planning_service, roles as roles_service
from .. import tasks as tasks_service
from . import inputs
from .errors import Conflict, NotFound, ValidationFailed
from .planning import clarification_planner, start_planner_run
from .principal import Principal, require_human
from .runtime import RuntimeHooks


def _assignee_slugs(conn, tid: str) -> list[str]:
    return [x["role_slug"] for x in conn.execute(
        "SELECT role_slug FROM task_assignees WHERE task_id=? ORDER BY joined_at",
        (tid,))]


def get_state(conn, principal: Principal | None, tid: str) -> dict:
    access.assert_task_read(conn, principal, tid)
    try:
        return clarification_service.get_state(conn, tid)
    except LookupError as exc:
        raise NotFound("task not found") from exc


def read_ledger(conn, principal: Principal | None, tid: str) -> dict:
    access.assert_task_read(conn, principal, tid)
    if tasks_service.get(conn, tid) is None:
        raise NotFound("task not found")
    return clarification_service.read_ledger(conn, tid)


def versions(conn, principal: Principal | None, tid: str) -> list[dict]:
    access.assert_task_read(conn, principal, tid)
    if tasks_service.get(conn, tid) is None:
        raise NotFound("task not found")
    return clarification_service.versions(conn, tid)


def preview_workspace_brief(conn, principal: Principal | None, tid: str) -> dict:
    require_human(principal, "previewing a workspace brief")
    access.assert_task_read(conn, principal, tid)
    try:
        return clarification_service.preview_workspace_brief(conn, tid)
    except LookupError as exc:
        raise NotFound("task not found") from exc


def start_clarification(conn, principal: Principal | None, tid: str, body=None,
                        *, hooks: RuntimeHooks | None = None) -> dict:
    require_human(principal, "starting clarification")
    access.assert_task_read(conn, principal, tid)
    task = tasks_service.get(conn, tid)
    if task is None:
        raise NotFound("task not found")
    planner = clarification_planner(conn, task)
    data = inputs.payload(body)
    reason = str(data.get("reason") or "") or None
    runtime = hooks or RuntimeHooks()
    try:
        clarification_service.start(
            conn, tid, planner=planner, actor="human", reason=reason)
        run = clarification_service.start_clarify_run(
            conn, runtime.db_path or "", runtime.orchestrator,
            tid, planner, assignees=_assignee_slugs(conn, tid), reason=reason)
        runtime.job(getattr(runtime.orchestrator, "last_job", None))
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc
    runtime.publish(conn, {"id": tid, "kind": "clarify"})
    return {"clarification": clarification_service.get_state(conn, tid),
            "run": run}


def _require_brief_actor(conn, principal: Principal | None, task: dict,
                         action: str = "write the brief draft") -> None:
    if principal is not None and principal.role == "human":
        return
    planner = str(task.get("planner") or "")
    role = principal.role if principal else None
    if role and (role == planner or roles_service.is_onboarding(conn, role)):
        return
    from .errors import Forbidden
    raise Forbidden(f"only the task planner can {action}")


def save_draft(conn, principal: Principal | None, tid: str, body, *,
               hooks: RuntimeHooks | None = None) -> dict:
    access.assert_task_read(conn, principal, tid)
    task = tasks_service.get(conn, tid)
    if task is None:
        raise NotFound("task not found")
    _require_brief_actor(conn, principal, task)
    data = inputs.payload(body)
    brief = data.get("brief")
    if not isinstance(brief, dict):
        raise ValidationFailed("brief is required")
    try:
        state = clarification_service.save_draft(
            conn, tid, brief,
            actor=(principal.role if principal else None) or "cindy",
            expected_version=data.get("expected_version"))
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc
    except ValueError as exc:
        raise ValidationFailed(str(exc)) from exc
    if hooks is not None:
        hooks.publish(conn, {"id": tid, "kind": "clarification_brief"})
    return state


def validate_draft(conn, principal: Principal | None, tid: str, body) -> dict:
    access.assert_task_read(conn, principal, tid)
    task = tasks_service.get(conn, tid)
    if task is None:
        raise NotFound("task not found")
    _require_brief_actor(conn, principal, task, "validate a brief draft")
    data = inputs.payload(body)
    brief = data.get("brief")
    if not isinstance(brief, dict):
        raise ValidationFailed("brief is required")
    try:
        return clarification_service.validate_draft(
            conn, tid, brief, weight=data.get("weight"),
            plan_shape=data.get("plan_shape"),
            actor=(principal.role if principal else None) or "human")
    except LookupError as exc:
        raise NotFound("task not found") from exc
    except ValueError as exc:
        raise ValidationFailed(str(exc)) from exc


def accept_open_questions(conn, principal: Principal | None, tid: str,
                          body=None, *, hooks: RuntimeHooks | None = None) -> dict:
    require_human(principal, "accepting clarification questions")
    access.assert_task_read(conn, principal, tid)
    data = inputs.payload(body)
    question_ids = data.get("question_ids")
    if question_ids is None and data.get("question_id") is not None:
        question_ids = [data.get("question_id")]
    try:
        state = clarification_service.accept_open_questions(
            conn, tid, question_ids=question_ids, actor="human",
            reason=str(data.get("reason") or "") or None,
            expected_version=data.get("expected_version"))
    except LookupError as exc:
        raise NotFound("task not found") from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc
    except ValueError as exc:
        raise ValidationFailed(str(exc)) from exc
    if hooks is not None:
        hooks.publish(conn, {"id": tid, "kind": "clarification_brief"})
    return state


def resolve_question(conn, principal: Principal | None, tid: str, body, *,
                     hooks: RuntimeHooks | None = None) -> dict:
    access.assert_task_read(conn, principal, tid)
    task = tasks_service.get(conn, tid)
    if task is None:
        raise NotFound("task not found")
    actor = (principal.role if principal else None) or "cindy"
    if actor != "human":
        planner = str(task.get("planner") or "")
        if not (actor == planner or roles_service.is_onboarding(conn, actor)):
            from .errors import Forbidden
            raise Forbidden(
                "only the task planner or human can resolve clarification questions")
    data = inputs.payload(body)
    question_id = data.get("question_id") or data.get("id")
    if not isinstance(question_id, str) or not question_id.strip():
        raise ValidationFailed("question_id is required")
    try:
        state = clarification_service.resolve_question(
            conn, tid, question_id.strip(),
            folded_into=data.get("folded_into"), actor=actor,
            reason=str(data.get("reason") or "") or None)
    except LookupError as exc:
        raise NotFound("task not found") from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc
    except ValueError as exc:
        raise ValidationFailed(str(exc)) from exc
    if hooks is not None:
        hooks.publish(conn, {"id": tid, "kind": "clarification_brief"})
    return state


def confirm(conn, principal: Principal | None, tid: str, body, *,
            hooks: RuntimeHooks | None = None) -> dict:
    require_human(principal, "confirming the intent brief")
    access.assert_task_read(conn, principal, tid)
    task = tasks_service.get(conn, tid)
    if task is None:
        raise NotFound("task not found")
    planner = clarification_planner(conn, task)
    data = inputs.payload(body)
    runtime = hooks or RuntimeHooks()
    accept_open = data.get("accept_open")
    if accept_open is None:
        accept_open = bool(data.get("acknowledge_open_questions"))
    accept_ids = data.get("accept_open_question_ids")
    if accept_ids is not None and (
            not isinstance(accept_ids, list)
            or any(not isinstance(item, str) for item in accept_ids)):
        raise ValidationFailed(
            "accept_open_question_ids must be a list of strings")
    try:
        clarification_service.confirm(
            conn, tid, brief=data.get("brief"), weight=data.get("weight"),
            plan_shape=data.get("plan_shape"), accept_open=bool(accept_open),
            accept_open_question_ids=accept_ids,
            expected_version=data.get("expected_version"),
            actor="human", reason=data.get("reason"))
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc
    except ValueError as exc:
        raise ValidationFailed(str(exc)) from exc
    run = start_planner_run(
        conn, tid, planner, _assignee_slugs(conn, tid), runtime,
        replace_active=True)
    return {"clarification": clarification_service.get_state(conn, tid),
            "run": run}


def skip(conn, principal: Principal | None, tid: str, body=None, *,
         hooks: RuntimeHooks | None = None) -> dict:
    require_human(principal, "skipping clarification")
    access.assert_task_read(conn, principal, tid)
    task = tasks_service.get(conn, tid)
    if task is None:
        raise NotFound("task not found")
    planner = clarification_planner(conn, task)
    data = inputs.payload(body)
    runtime = hooks or RuntimeHooks()
    try:
        clarification_service.skip(
            conn, tid, actor="human",
            reason=str(data.get("reason") or "") or None,
            expected_version=data.get("expected_version"))
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc
    run = start_planner_run(
        conn, tid, planner, _assignee_slugs(conn, tid), runtime,
        replace_active=True)
    return {"clarification": clarification_service.get_state(conn, tid),
            "run": run}


def edit_brief(conn, principal: Principal | None, tid: str, body, *,
               hooks: RuntimeHooks | None = None) -> dict:
    require_human(principal, "editing the confirmed brief")
    access.assert_task_read(conn, principal, tid)
    data = inputs.payload(body)
    brief = data.get("brief")
    if not isinstance(brief, dict):
        raise ValidationFailed("brief is required")
    runtime = hooks or RuntimeHooks()
    try:
        clarification_service.update_brief(
            conn, tid, brief, actor="human", reason=data.get("reason"),
            expected_version=data.get("expected_version"))
    except LookupError as exc:
        raise NotFound("task not found") from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc
    except ValueError as exc:
        raise ValidationFailed(str(exc)) from exc
    runtime.publish(conn, {"id": tid, "kind": "clarification_brief"})
    planning_service.supersede_failed_planner_runs(
        conn, tid, reason="brief_edited")
    if not clarification_service.has_workflow(conn, tid):
        task = tasks_service.get(conn, tid)
        if task is not None:
            planner = clarification_planner(conn, task)
            start_planner_run(
                conn, tid, planner, _assignee_slugs(conn, tid), runtime,
                replace_active=True)
    return clarification_service.get_state(conn, tid)


def import_workspace_brief(conn, principal: Principal | None, tid: str, body, *,
                           hooks: RuntimeHooks | None = None) -> dict:
    require_human(principal, "importing a workspace brief")
    access.assert_task_read(conn, principal, tid)
    data = inputs.payload(body)
    if not bool(data.get("reviewed")):
        raise ValidationFailed(
            "reviewed=true is required after previewing the workspace brief")
    brief = data.get("brief")
    if brief is not None and not isinstance(brief, dict):
        raise ValidationFailed("brief must be a JSON object")
    try:
        result = clarification_service.import_workspace_brief(
            conn, tid, brief=brief, reviewed=True, actor="human",
            reason=data.get("reason"))
    except LookupError as exc:
        raise NotFound("task not found") from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc
    except ValueError as exc:
        raise ValidationFailed(str(exc)) from exc
    if hooks is not None:
        hooks.publish(conn, {"id": tid, "kind": "clarification_brief"})
    return result
