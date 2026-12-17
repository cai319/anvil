"""Task brief clarification lifecycle."""
from __future__ import annotations

from fastapi import Depends, HTTPException, Request, Response

from ... import services
from ...deps import Auth, get_auth, get_db, require_human
from ...services.tasks import ConflictError
from .. import events
from .. import jobs as jobs_api
from ._core import (
    _assert_session_task, _assignee_slugs, _clarification_planner,
    _deferred_orchestrator, _start_planner_run, router,
)


@router.get("/{tid}/clarification")
def get_clarification(tid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """读取任务简报与澄清状态。"""
    _assert_session_task(conn, auth, tid)
    try:
        return services.clarification.get_state(conn, tid)
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")


@router.get("/{tid}/clarification/ledger")
def get_clarification_ledger(tid: str, conn=Depends(get_db),
                             auth: Auth = Depends(get_auth)):
    """读取任务的澄清记录（轮次 + 题目）；权限与任务时间线一致。"""
    _assert_session_task(conn, auth, tid)
    if services.tasks.get(conn, tid) is None:
        raise HTTPException(status_code=404, detail="task not found")
    return services.clarification.read_ledger(conn, tid)


@router.post("/{tid}/clarification/start", status_code=201)
def start_clarification(tid: str, request: Request, response: Response,
                        body: dict | None = None,
                        conn=Depends(get_db), auth: Auth = Depends(require_human)):
    """human 主动开始/重新开始首次规划前的澄清。"""
    _assert_session_task(conn, auth, tid)
    task = services.tasks.get(conn, tid)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    planner = _clarification_planner(conn, task)
    reason = str((body or {}).get("reason") or "") or None
    try:
        services.clarification.start(
            conn, tid, planner=planner, actor="human", reason=reason)
        orchestrator = _deferred_orchestrator(
            request, auth=auth, owner_role=auth.role, owner_task_id=tid,
            defer_pump=True)
        run = services.clarification.start_clarify_run(
            conn, request.app.state.db_path,
            orchestrator,
            tid, planner, assignees=_assignee_slugs(conn, tid), reason=reason)
        jobs_api.set_job_header(
            response, getattr(orchestrator, "last_job", None))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    events.publish_task(conn, {"id": tid, "kind": "clarify"})
    return {"clarification": services.clarification.get_state(conn, tid),
            "run": run}


@router.put("/{tid}/clarification/draft")
def save_clarification_draft(tid: str, body: dict, conn=Depends(get_db),
                             auth: Auth = Depends(get_auth)):
    """Cindy 通过 CLI 更新简报草稿；human 也可代写。"""
    _assert_session_task(conn, auth, tid)
    task = services.tasks.get(conn, tid)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    if auth.role != "human":
        planner = str(task.get("planner") or "")
        if not (auth.role == planner
                or services.roles.is_onboarding(conn, auth.role or "")):
            raise HTTPException(
                status_code=403,
                detail="only the task planner can write the brief draft")
    brief = body.get("brief")
    if not isinstance(brief, dict):
        raise HTTPException(status_code=422, detail="brief is required")
    try:
        state = services.clarification.save_draft(
            conn, tid, brief, actor=auth.role or "cindy",
            expected_version=body.get("expected_version"))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    events.publish_task(conn, {"id": tid, "kind": "clarification_brief"})
    return state


@router.post("/{tid}/clarification/draft/validate")
def validate_clarification_draft(tid: str, body: dict, conn=Depends(get_db),
                                 auth: Auth = Depends(get_auth)):
    """只读校验简报草稿：返回与保存/确认一致的后端权威门控结果。"""
    _assert_session_task(conn, auth, tid)
    task = services.tasks.get(conn, tid)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    if auth.role != "human":
        planner = str(task.get("planner") or "")
        if not (auth.role == planner
                or services.roles.is_onboarding(conn, auth.role or "")):
            raise HTTPException(
                status_code=403,
                detail="only the task planner can validate a brief draft")
    brief = body.get("brief")
    if not isinstance(brief, dict):
        raise HTTPException(status_code=422, detail="brief is required")
    try:
        return services.clarification.validate_draft(
            conn, tid, brief, weight=body.get("weight"),
            plan_shape=body.get("plan_shape"), actor=auth.role or "human")
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.post("/{tid}/clarification/questions/accept")
def accept_clarification_questions(tid: str, body: dict | None = None,
                                   conn=Depends(get_db),
                                   auth: Auth = Depends(require_human)):
    """human 显式接受非阻塞开放问题；返回最新 BriefState 投影。

    ``question_ids`` omitted/null accepts every open question; explicit empty
    ``[]`` accepts none. Optional ``expected_version`` rejects concurrent
    changes with 409.
    """
    _assert_session_task(conn, auth, tid)
    payload = body or {}
    question_ids = payload.get("question_ids")
    if question_ids is None and payload.get("question_id") is not None:
        question_ids = [payload.get("question_id")]
    try:
        state = services.clarification.accept_open_questions(
            conn, tid,
            question_ids=question_ids,
            actor="human",
            reason=str(payload.get("reason") or "") or None,
            expected_version=payload.get("expected_version"))
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    events.publish_task(conn, {"id": tid, "kind": "clarification_brief"})
    return state


@router.post("/{tid}/clarification/questions/resolve")
def resolve_clarification_question(tid: str, body: dict,
                                   conn=Depends(get_db),
                                   auth: Auth = Depends(get_auth)):
    """Cindy（任务 planner）按 id 收束已答复问题；human 也可显式收束。

    必须提供指向简报内容字段的 ``folded_into``；blocking 问题在无 human
    回答或 human 编辑依据时拒绝 Cindy 单方面收束。
    """
    _assert_session_task(conn, auth, tid)
    task = services.tasks.get(conn, tid)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    actor = auth.role or "cindy"
    if actor != "human":
        planner = str(task.get("planner") or "")
        if not (actor == planner or services.roles.is_onboarding(conn, actor)):
            raise HTTPException(
                status_code=403,
                detail="only the task planner or human can resolve clarification questions")
    payload = body or {}
    question_id = payload.get("question_id") or payload.get("id")
    if not isinstance(question_id, str) or not question_id.strip():
        raise HTTPException(status_code=422, detail="question_id is required")
    try:
        state = services.clarification.resolve_question(
            conn, tid, question_id.strip(),
            folded_into=payload.get("folded_into"),
            actor=actor,
            reason=str(payload.get("reason") or "") or None)
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    events.publish_task(conn, {"id": tid, "kind": "clarification_brief"})
    return state


@router.post("/{tid}/clarification/confirm")
def confirm_clarification(tid: str, body: dict, request: Request,
                          response: Response,
                          conn=Depends(get_db), auth: Auth = Depends(require_human)):
    """human 确认简报：写版本/强度，自动启动 planner run。

    规范接受意图为 ``accept_open`` / ``accept_open_question_ids``；旧客户端
    的 ``acknowledge_open_questions=true`` 作为兼容别名映射为 ``accept_open``。
    可选 ``expected_version`` 与当前版本不一致时返回 409。
    """
    _assert_session_task(conn, auth, tid)
    task = services.tasks.get(conn, tid)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    planner = _clarification_planner(conn, task)
    accept_open = body.get("accept_open")
    if accept_open is None:
        # Legacy compatibility: the pre-#458 checkbox flag is equivalent to
        # explicit acceptance of every open question.
        accept_open = bool(body.get("acknowledge_open_questions"))
    accept_ids = body.get("accept_open_question_ids")
    if accept_ids is not None and (
            not isinstance(accept_ids, list)
            or any(not isinstance(item, str) for item in accept_ids)):
        raise HTTPException(
            status_code=422,
            detail="accept_open_question_ids must be a list of strings")
    try:
        services.clarification.confirm(
            conn, tid, brief=body.get("brief"), weight=body.get("weight"),
            plan_shape=body.get("plan_shape"),
            accept_open=bool(accept_open),
            accept_open_question_ids=accept_ids,
            expected_version=body.get("expected_version"),
            actor="human", reason=body.get("reason"))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    run = _start_planner_run(
        conn, request, tid, planner, _assignee_slugs(conn, tid),
        replace_active=True, response=response, auth=auth, defer_pump=True)
    return {"clarification": services.clarification.get_state(conn, tid),
            "run": run}


@router.post("/{tid}/clarification/skip")
def skip_clarification(tid: str, request: Request, response: Response,
                       body: dict | None = None,
                       conn=Depends(get_db), auth: Auth = Depends(require_human)):
    """human 跳过澄清：按今天的行为启动 planner（无简报）。"""
    _assert_session_task(conn, auth, tid)
    task = services.tasks.get(conn, tid)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    planner = _clarification_planner(conn, task)
    try:
        services.clarification.skip(
            conn, tid, actor="human",
            reason=str((body or {}).get("reason") or "") or None,
            expected_version=(body or {}).get("expected_version"))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    run = _start_planner_run(
        conn, request, tid, planner, _assignee_slugs(conn, tid),
        replace_active=True, response=response, auth=auth, defer_pump=True)
    return {"clarification": services.clarification.get_state(conn, tid),
            "run": run}


@router.put("/{tid}/clarification/brief")
def edit_clarification_brief(tid: str, body: dict, request: Request,
                             response: Response,
                             conn=Depends(get_db),
                             auth: Auth = Depends(require_human)):
    """human 编辑已确认简报；有活跃 planner run / pending 草案时拒绝。

    编辑成功后做源头处理：失败且待恢复的 planner run 会被取代（自动恢复不再
    按旧简报规划）；任务仍没有 workflow 时直接新起规划，避免「报错了但没有
    出路」。已有 workflow 时只更新简报，重排由 human 显式触发。
    """
    _assert_session_task(conn, auth, tid)
    brief = body.get("brief")
    if not isinstance(brief, dict):
        raise HTTPException(status_code=422, detail="brief is required")
    try:
        services.clarification.update_brief(
            conn, tid, brief, actor="human", reason=body.get("reason"),
            expected_version=body.get("expected_version"))
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    events.publish_task(conn, {"id": tid, "kind": "clarification_brief"})
    # 旧失败 planner run 会被自动恢复路径重排；先标为已取代，避免按旧简报规划。
    services.planning.supersede_failed_planner_runs(
        conn, tid, reason="brief_edited")
    if not services.clarification.has_workflow(conn, tid):
        task = services.tasks.get(conn, tid)
        if task is not None:
            planner = _clarification_planner(conn, task)
            _start_planner_run(
                conn, request, tid, planner, _assignee_slugs(conn, tid),
                replace_active=True, response=response, auth=auth,
                defer_pump=True)
    # API 契约不变：成功响应仍是澄清状态（plan 事件已被 _start_planner_run 发布）。
    return services.clarification.get_state(conn, tid)


@router.get("/{tid}/clarification/workspace-brief")
def preview_workspace_brief(tid: str, conn=Depends(get_db),
                            auth: Auth = Depends(require_human)):
    """human 只读查看工作区 brief.json；不写 DB、不自动导入。"""
    _assert_session_task(conn, auth, tid)
    try:
        return services.clarification.preview_workspace_brief(conn, tid)
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")


@router.post("/{tid}/clarification/import")
def import_workspace_brief(tid: str, body: dict, conn=Depends(get_db),
                           auth: Auth = Depends(require_human)):
    """human 查看后导入为草稿；必须显式 reviewed=true，导入后仍需结构化确认。"""
    _assert_session_task(conn, auth, tid)
    body = body or {}
    if not bool(body.get("reviewed")):
        raise HTTPException(
            status_code=422,
            detail="reviewed=true is required after previewing the workspace brief")
    brief = body.get("brief")
    if brief is not None and not isinstance(brief, dict):
        raise HTTPException(status_code=422, detail="brief must be a JSON object")
    try:
        result = services.clarification.import_workspace_brief(
            conn, tid, brief=brief, reviewed=True, actor="human",
            reason=body.get("reason"))
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    events.publish_task(conn, {"id": tid, "kind": "clarification_brief"})
    return result


@router.get("/{tid}/clarification/versions")
def clarification_versions(tid: str, conn=Depends(get_db),
                           auth: Auth = Depends(get_auth)):
    _assert_session_task(conn, auth, tid)
    if services.tasks.get(conn, tid) is None:
        raise HTTPException(status_code=404, detail="task not found")
    return services.clarification.versions(conn, tid)
