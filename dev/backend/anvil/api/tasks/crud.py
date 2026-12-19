"""Task CRUD, roster assignment, lobby status projections (thin adapters)."""
from __future__ import annotations

from fastapi import Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from ... import services
from ...deps import Auth, get_auth, get_db, require_human
from ...schemas import (
    TaskAssignExistingIn, TaskAssignIn, TaskIn, TaskListPageOut, TaskOut,
    TaskRoleStatesBatchOut, TaskRoleStatesOut,
)
from ...services.use_cases import tasks as task_use_cases
from .. import access
from ..use_case_adapter import principal_of, runtime_hooks
from ._core import router


@router.post("", status_code=201, response_model=TaskOut)
def create_task(body: TaskIn, request: Request, conn=Depends(get_db),
                auth: Auth = Depends(get_auth)):
    return task_use_cases.create_task(
        conn, principal_of(auth), body, hooks=runtime_hooks(request, auth=auth))


@router.post("/{tid}/assign", response_model=TaskOut)
def assign_roles(tid: str, body: TaskAssignIn, request: Request,
                 conn=Depends(get_db), auth: Auth = Depends(require_human)):
    return task_use_cases.assign_roles(
        conn, principal_of(auth), tid, body,
        hooks=runtime_hooks(request, auth=auth))


@router.post("/{tid}/assign-existing")
def assign_existing_roles(tid: str, body: TaskAssignExistingIn,
                          request: Request, conn=Depends(get_db),
                          auth: Auth = Depends(get_auth)):
    result = task_use_cases.assign_existing_roles(
        conn, principal_of(auth), tid, body,
        hooks=runtime_hooks(request, auth=auth))
    if result.get("status") == "pending_review":
        return JSONResponse(status_code=202, content=result)
    return result


@router.get("", response_model=list[TaskOut])
def list_tasks(status: str | None = Query(default=None), assignee: str | None = Query(default=None),
               workspace_id: str | None = Query(default=None), type: str | None = Query(default=None),
               tag: str | None = Query(default=None),
               parent_id: str | None = Query(default=None),
               include_archived: bool = Query(default=False),
               archived_only: bool = Query(default=False),
               conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    tasks = services.tasks.list_all(conn, status=status, assignee=assignee,
                                    workspace_id=workspace_id, type=type, tag=tag,
                                    parent_id=parent_id,
                                    include_archived=include_archived,
                                    archived_only=archived_only)
    if access.is_agent(auth):
        if auth.task_id:
            tasks = [t for t in tasks if t["id"] == auth.task_id]
        else:
            tasks = [t for t in tasks
                     if access.can_task_read(conn, auth, t["id"])]
    return tasks


@router.get("/page", response_model=TaskListPageOut)
def list_tasks_page(
        scope: str | None = Query(default=None,
                                  description="active (default) | history | all | archived"),
        status: str | None = Query(default=None,
                                   description="status filter; comma-separated allowed"),
        assignee: str | None = Query(default=None),
        workspace_id: str | None = Query(default=None),
        type: str | None = Query(default=None),
        tag: str | None = Query(default=None),
        parent_id: str | None = Query(default=None),
        include_archived: bool = Query(default=False),
        archived_only: bool = Query(default=False),
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
        conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """任务列表紧凑投影 + 游标分页 (#449)."""
    extra_clause, extra_params = access.task_read_filter(conn, auth)
    try:
        return services.tasks.list_page(
            conn, status=status, assignee=assignee,
            workspace_id=workspace_id, type=type, tag=tag,
            parent_id=parent_id, scope=scope,
            include_archived=include_archived,
            archived_only=archived_only, limit=limit, cursor=cursor,
            extra_clause=extra_clause, extra_params=extra_params)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.get("/status-summary")
def task_status_summary(task_ids: str = Query(default=""), conn=Depends(get_db),
                        auth: Auth = Depends(get_auth)):
    ids = [x.strip() for x in task_ids.split(",") if x.strip()][:200]
    if access.is_agent(auth):
        ids = [tid for tid in ids if access.can_task_read(conn, auth, tid)]
    if not ids:
        return []
    return services.tasks.status_summaries(conn, ids)


@router.get("/role-states", response_model=TaskRoleStatesBatchOut)
def task_role_states_batch(task_ids: str = Query(...), conn=Depends(get_db),
                           auth: Auth = Depends(get_auth)):
    ids = [tid.strip() for tid in task_ids.split(",") if tid.strip()]
    if len(ids) > 200:
        raise HTTPException(status_code=422, detail="too many task_ids (max 200)")
    from ...services import daemon as daemon_service
    from ...services import role_state as role_state_service

    mgr = daemon_service.get_manager()
    runtime_cache: dict[str, dict] = {}
    contexts_cache = role_state_service.preload_contexts(conn)
    tasks: dict[str, list[dict]] = {}
    for tid in ids:
        if not access.can_task_read(conn, auth, tid):
            continue
        tasks[tid] = role_state_service.task_role_states(
            conn, tid, mgr, runtime_cache=runtime_cache,
            contexts_cache=contexts_cache)
    return {"tasks": tasks}


@router.get("/{tid}/role-states", response_model=TaskRoleStatesOut)
def task_role_states(tid: str, cycle_key: str | None = Query(default=None),
                     slice_id: str | None = Query(default=None),
                     conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    access.assert_task_read(conn, auth, tid)
    from ...services import daemon as daemon_service
    from ...services import role_state as role_state_service

    cycle_key = (cycle_key or "").strip() or None
    slice_id = (slice_id or "").strip() or None
    mgr = daemon_service.get_manager()
    return {
        "task_id": tid,
        "roles": role_state_service.task_role_states(
            conn, tid, mgr, cycle_key=cycle_key, slice_id=slice_id),
    }


@router.get("/{tid}", response_model=TaskOut)
def get_task(tid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    t = services.tasks.get(conn, tid)
    if t is None:
        raise HTTPException(status_code=404, detail="task not found")
    access.assert_task_read(conn, auth, tid)
    return t
