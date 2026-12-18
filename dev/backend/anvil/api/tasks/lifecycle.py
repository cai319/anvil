"""Task lifecycle: delete, cancel, reopen, archive, patch (thin adapters)."""
from __future__ import annotations

from fastapi import Depends, Query, Request, Response
from fastapi.responses import JSONResponse

from ...deps import Auth, get_db, require_human
from ...schemas import TaskOut, TaskPatch
from ...services.use_cases import tasks as task_use_cases
from .. import jobs as jobs_api
from ..use_case_adapter import principal_of, runtime_hooks
from ._core import router


@router.delete("/{tid}", status_code=204)
def delete_task(tid: str, request: Request, response: Response,
                force: bool = False, conn=Depends(get_db),
                auth: Auth = Depends(require_human)):
    """物理删除任务（含 runs/评论/依赖）。有活跃 run 或子任务时需 force=true。"""
    result = task_use_cases.delete_task(
        conn, principal_of(auth), tid, force=force,
        manager=getattr(request.app.state, "background_jobs", None),
        hooks=runtime_hooks(request, auth=auth))
    job = result.get("job")
    jobs_api.set_job_header(response, job)
    if (request.query_params.get("async", "").strip().lower()
            in ("1", "true", "yes", "on")):
        if job is not None:
            handle = jobs_api.enrich_job(job)
            return JSONResponse(
                status_code=202,
                content={"task_id": tid, "deleted": True, **handle},
                headers={"Location": handle["status_url"]},
            )
    return None


@router.post("/{tid}/cancel", response_model=TaskOut)
def cancel_task(tid: str, request: Request, conn=Depends(get_db),
                auth: Auth = Depends(require_human)):
    return task_use_cases.cancel_task(
        conn, principal_of(auth), tid,
        hooks=runtime_hooks(request, auth=auth))


@router.post("/{tid}/reopen", response_model=TaskOut)
def reopen_task(tid: str, request: Request, conn=Depends(get_db),
                auth: Auth = Depends(require_human)):
    return task_use_cases.reopen_task(
        conn, principal_of(auth), tid,
        hooks=runtime_hooks(request, auth=auth))


@router.post("/{tid}/archive", response_model=TaskOut)
def archive_task(tid: str, request: Request, conn=Depends(get_db),
                 auth: Auth = Depends(require_human)):
    return task_use_cases.archive_task(
        conn, principal_of(auth), tid,
        hooks=runtime_hooks(request, auth=auth))


@router.post("/{tid}/unarchive", response_model=TaskOut)
def unarchive_task(tid: str, request: Request, conn=Depends(get_db),
                   auth: Auth = Depends(require_human)):
    return task_use_cases.unarchive_task(
        conn, principal_of(auth), tid,
        hooks=runtime_hooks(request, auth=auth))


@router.post("/archive-completed")
def archive_completed_tasks(workspace_id: str | None = Query(default=None),
                            conn=Depends(get_db),
                            auth: Auth = Depends(require_human)):
    return task_use_cases.archive_completed_tasks(
        conn, principal_of(auth), workspace_id=workspace_id)


@router.patch("/{tid}", response_model=TaskOut)
def patch_task(tid: str, body: TaskPatch, request: Request,
               force: bool = False, conn=Depends(get_db),
               auth: Auth = Depends(require_human)):
    return task_use_cases.patch_task(
        conn, principal_of(auth), tid, body, force=force,
        hooks=runtime_hooks(request, auth=auth))
