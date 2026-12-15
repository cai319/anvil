"""Task dispatches (dispatch child tasks) and dependencies."""
from __future__ import annotations

from fastapi import Depends, HTTPException, Request, Response

from ... import services
from ...deps import Auth, get_auth, get_db
from ...public_contract import strip_deprecated_cycle_fields
from ...schemas import DepIn, TaskDispatchOut, TaskOut
from .. import events
from .. import jobs as jobs_api
from ..cycle_input import reject_legacy_execution_inputs
from ._core import _assert_session_task, router


@router.post("/{tid}/deps", response_model=TaskOut)
def add_deps(tid: str, body: DepIn, conn=Depends(get_db),
             auth: Auth = Depends(get_auth)):
    t = services.tasks.add_dep(conn, tid, body.depends_on)
    if t is None:
        raise HTTPException(status_code=404, detail="task not found")
    return t


@router.post("/{tid}/dispatches", status_code=201)
def create_dispatch(tid: str, body: dict, request: Request, response: Response,
                    conn=Depends(get_db),
                    auth: Auth = Depends(get_auth)):
    """创建一张来源 task 下的**派遣子任务**（不是 delegation，也不是顶层任务）。

    与现有 `POST /{tid}/dispatch`（启动/规划）区分：这里的目标角色在全新上下文
    工作，来源 task 只保留软关联，不阻塞、不共享对话。
    """
    reject_legacy_execution_inputs(body)
    _assert_session_task(conn, auth, tid)
    if body.get("repo") or body.get("workspace_id") or body.get("base_branch"):
        raise HTTPException(
            status_code=422,
            detail=("dispatch inherits the source task's repo/workspace/base_branch; "
                    "remove repo/workspace_id/base_branch from the request"))
    target_role = str(body.get("target_role") or "").strip()
    message = str(body.get("message") or "").strip()
    if not target_role or not message:
        raise HTTPException(status_code=422, detail="target_role and message are required")
    source_run_id = body.get("source_run_id") or auth.run_id
    # v1.8x #227：公开输入是 cycle_id（legacy 执行输入已在上方 422 拒绝）。
    source_slice_key = str(body.get("cycle_id") or "").strip() or None
    source_step_id = str(
        body.get("source_step_id") or body.get("slice_id")
        or body.get("logical_step_id") or "").strip() or None
    if source_run_id:
        run = conn.execute(
            "SELECT task_id, cycle_key, step_id FROM runs WHERE id=?",
            (source_run_id,)).fetchone()
        if run is None or run["task_id"] != tid:
            source_run_id = None
        else:
            source_slice_key = source_slice_key or run["cycle_key"]
            source_step_id = source_step_id or run["step_id"]
    requester = ("human" if auth.role in (None, "human") or auth.test_bypass
                 else auth.role)
    try:
        result = services.dispatch.create_dispatch(
            conn, source_task_id=tid, target_role=target_role, message=message,
            requester=requester,
            title=body.get("title"),
            acceptance=[str(x) for x in (body.get("acceptance") or [])],
            scope_paths=[str(x) for x in (body.get("scope_paths") or [])],
            source_slice_key=source_slice_key,
            source_step_id=source_step_id,
            source_run_id=source_run_id,
            force=bool(body.get("force")),
            reason_code="explicit_mention" if source_run_id else "explicit",
            reason_json={"explicit_mode": body.get("context_mode") or "dispatch"},
        )
    except services.dispatch.DispatchError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    run = result.get("run")
    orch = getattr(request.app.state, "orchestrator", None)
    if orch and run and not result.get("reused"):
        job = jobs_api.dispatch_pump_job(
            request, run_id=run["id"], event="wake", auth=auth,
            owner_task_id=str(result.get("task", {}).get("id") or tid))
        if job is not None:
            jobs_api.set_job_header(response, job)
        else:
            try:
                orch.pump(request.app.state.db_path, run["id"], "wake", {})
            except Exception:  # noqa: BLE001
                pass
    events.publish_task(conn, {"id": tid, "kind": "dispatch"})
    return strip_deprecated_cycle_fields(result)


@router.get("/{tid}/dispatches", response_model=list[TaskDispatchOut])
def list_dispatches(tid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    _assert_session_task(conn, auth, tid)
    return strip_deprecated_cycle_fields(
        services.dispatch.list_dispatches(conn, tid))
