"""Task lifecycle: delete, cancel, reopen, archive, patch."""
from __future__ import annotations

from fastapi import Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse

from ... import services
from ...deps import Auth, get_auth, get_db, require_human
from ..access import enforce_task_permission
from ...schemas import TaskOut, TaskPatch
from ...services.tasks import ConflictError
from .. import events
from .. import jobs as jobs_api
from ._core import router


@router.delete("/{tid}", status_code=204)
def delete_task(tid: str, request: Request, response: Response,
                force: bool = False, conn=Depends(get_db),
                auth: Auth = Depends(require_human)):
    """物理删除任务（含 runs/评论/依赖）。有活跃 run 或子任务时需 force=true。

    数据库状态迁移同步完成并立即返回；大 workspace/worktree/日志清理在后台
    job 中异步执行（可在响应头 ``X-Anvil-Job-Id`` 或 ``GET /jobs`` 查询/重试）。
    """
    enforce_task_permission(conn, tid, "task.delete")
    cleanup_sink: dict = {}
    try:
        deleted = services.tasks.delete(
            conn, tid, force=force, role=auth.role,
            manager=getattr(request.app.state, "background_jobs", None),
            cleanup_sink=cleanup_sink)
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if not deleted:
        raise HTTPException(status_code=404, detail="task not found")
    jobs_api.set_job_header(response, cleanup_sink.get("job"))
    events.publish_task(conn, {"id": tid, "deleted": True})
    if (request.query_params.get("async", "").strip().lower()
            in ("1", "true", "yes", "on")):
        job = cleanup_sink.get("job")
        if job is not None:
            handle = jobs_api.enrich_job(job)
            return JSONResponse(
                status_code=202,
                content={
                    "task_id": tid,
                    "deleted": True,
                    **handle,
                },
                headers={"Location": handle["status_url"]},
            )
    return None


@router.post("/{tid}/cancel", response_model=TaskOut)
def cancel_task(tid: str, conn=Depends(get_db), auth: Auth = Depends(require_human)):
    enforce_task_permission(conn, tid, "task.cancel")
    try:
        result = services.tasks.cancel(conn, tid, auth.role)
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    events.publish_task(conn, {"id": tid, "status": result["status"]})
    return result


@router.post("/{tid}/reopen", response_model=TaskOut)
def reopen_task(tid: str, request: Request, conn=Depends(get_db),
                auth: Auth = Depends(require_human)):
    enforce_task_permission(conn, tid, "task.reopen")
    try:
        result = services.tasks.reopen(conn, tid, auth.role)
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if result["status"] == "in_progress":
        # 重开即接回原执行：立即唤醒挂起/空闲的步骤 run，不等 10 分钟 watchdog。
        orch = getattr(request.app.state, "orchestrator", None)
        if orch:
            from ...services import daemon as daemon_service
            mgr = daemon_service.get_manager()
            for item in services.workflow.resume_runs_for_task(conn, tid):
                if item.get("run_status") == "running":
                    # 常驻进程仍在忙（或排队中）时不要打断；空闲/失联才 resume。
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
                try:
                    orch.pump(request.app.state.db_path, item["run_id"], "resume", {})
                except Exception:  # noqa: BLE001 —— 唤醒失败由 scheduler 兜底
                    pass
    events.publish_task(conn, {"id": tid, "status": result["status"]})
    return result


@router.post("/{tid}/archive", response_model=TaskOut)
def archive_task(tid: str, conn=Depends(get_db), auth: Auth = Depends(require_human)):
    try:
        result = services.tasks.archive(conn, tid, auth.role)
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    events.publish_task(conn, {"id": tid, "archived": True})
    return result


@router.post("/{tid}/unarchive", response_model=TaskOut)
def unarchive_task(tid: str, conn=Depends(get_db), auth: Auth = Depends(require_human)):
    try:
        result = services.tasks.unarchive(conn, tid, auth.role)
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")
    events.publish_task(conn, {"id": tid, "archived": False})
    return result


@router.post("/archive-completed")
def archive_completed_tasks(workspace_id: str | None = Query(default=None),
                            conn=Depends(get_db), auth: Auth = Depends(require_human)):
    return services.tasks.archive_completed(conn, workspace_id=workspace_id, role=auth.role)


@router.patch("/{tid}", response_model=TaskOut)
def patch_task(tid: str, body: TaskPatch, force: bool = False,
               conn=Depends(get_db), auth: Auth = Depends(require_human)):
    task = services.tasks.get(conn, tid)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    fields = body.model_dump(exclude_none=True)
    if "issue_board_enabled" in fields:
        if fields["issue_board_enabled"]:
            running = conn.execute(
                "SELECT 1 FROM workflows WHERE task_id=? AND status='running' LIMIT 1",
                (tid,)).fetchone()
            if task["status"] not in ("todo", "in_progress") or running is not None:
                raise HTTPException(
                    status_code=409,
                    detail="issue board can only be enabled before the workflow starts")
        else:
            findings_count = conn.execute(
                "SELECT COUNT(*) AS n FROM task_findings WHERE task_id=?", (tid,)
            ).fetchone()["n"]
            if findings_count and not force:
                raise HTTPException(
                    status_code=409,
                    detail="task has findings; pass force=true to hide the issue board")
    repos = fields.pop("knowledge_repos", None)
    if repos is not None:
        repos = [r if isinstance(r, dict) else {"repo": str(r)} for r in repos]
        services.knowledge_binding.set_manual(
            conn, tid, repos, source="human", lock=True)
    try:
        t = services.tasks.update(conn, tid, **fields)
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if t is None:
        raise HTTPException(status_code=404, detail="task not found")
    events.publish_task(conn, {"id": tid, "kind": "knowledge-repos"})
    return t
