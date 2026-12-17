"""Claims, heartbeat, submit/review and child-run observations."""
from __future__ import annotations

from fastapi import Depends, HTTPException, Request

from ... import services
from ...deps import Auth, get_auth, get_db, require_human
from ..access import enforce_task_permission
from ...schemas import (
    ClaimIn, ReviewIn, SubagentRecordOut, SubmitIn, TaskChildrenOut, TaskOut,
)
from ...services.governance import ClaimDenied
from ...services.tasks import ConflictError
from .. import access, events
from ._core import _assert_session_task, router


def _pump_after_submit(request: Request, conn, tid: str) -> None:
    """任务 submit 成功后 pump 运行图（run running→submitted→reviewing→interrupt）。"""
    orch = getattr(request.app.state, "orchestrator", None)
    if orch is None:
        return
    active = services.runs.find_active_run(conn, tid, slice_key=None)
    if active and active["status"] == "running":
        try:
            orch.pump(request.app.state.db_path, active["id"], "submit", {})
        except Exception:  # noqa: BLE001 —— 图失败不影响已成功的 task 变更，靠 reconcile 自愈
            pass


def _resume_after_review(request: Request, conn, tid: str, approve: bool) -> None:
    """任务 review 成功后恢复运行图的人审 interrupt。"""
    orch = getattr(request.app.state, "orchestrator", None)
    if orch is None:
        return
    active = services.runs.find_active_run(conn, tid, slice_key=None)
    if active and active["status"] == "reviewing":
        try:
            orch.resume_review(request.app.state.db_path, active["id"], approve)
        except Exception:  # noqa: BLE001
            pass


@router.post("/{tid}/claim", response_model=TaskOut)
def claim_task(tid: str, body: ClaimIn, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    # claim 是可竞争操作：只校验运行级 token 绑定；已被他人认领时由 claim 返回 409。
    access.assert_task_bound(conn, auth, tid)
    try:
        result = services.tasks.claim(
            conn, tid, auth.role or "qa-role", body.paths,
            work_class=body.work_class)
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")
    except ClaimDenied as exc:
        # Structured facts (work class / pool / count / limit / occupants):
        # the starvation alert renders this exact object, not the prose.
        raise HTTPException(status_code=409, detail=exc.facts)
    except ConflictError as exc:
        # #305: an enforced dispatch denial carries machine-readable facts; the
        # readable message stays on ``detail["message"]``.
        structured = getattr(exc, "as_dict", None)
        if callable(structured):
            raise HTTPException(status_code=409, detail=structured())
        raise HTTPException(status_code=409, detail=str(exc))
    events.publish_task(conn, {"id": tid, "status": result["status"]})
    return result


@router.post("/{tid}/unclaim", response_model=TaskOut)
def unclaim_task(tid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    _assert_session_task(conn, auth, tid)
    try:
        result = services.tasks.unclaim(conn, tid, auth.role)
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    events.publish_task(conn, {"id": tid, "status": result["status"]})
    return result


@router.post("/{tid}/heartbeat", response_model=TaskOut)
def heartbeat_task(tid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    _assert_session_task(conn, auth, tid)
    try:
        result = services.tasks.heartbeat(conn, tid, auth.role)
        if auth.run_id:
            services.workflow.renew_step_lease_for_run(conn, auth.run_id)
        return result
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")


@router.post("/{tid}/submit", response_model=TaskOut)
def submit_task(tid: str, body: SubmitIn, request: Request, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    _assert_session_task(conn, auth, tid)
    # 工作流任务的完成必须走 step 状态机；允许 task submit 会让任务在步骤未完成时
    # 提前进入 in_review，甚至被评审为 done 后中断剩余步骤。人类仍可强制收口。
    if auth.role and auth.role != "human":
        running = conn.execute(
            "SELECT 1 FROM workflows WHERE task_id=? AND status='running' LIMIT 1",
            (tid,),
        ).fetchone()
        if running is not None:
            raise HTTPException(
                status_code=409,
                detail=("task has a running workflow; use "
                        "`anvil step submit <workflow_id> <step_id>`"),
            )
    team = services.tasks.is_team_task(conn, tid)
    try:
        result = services.tasks.submit(
            conn, tid, summary=body.summary, branch=body.branch,
            changed_paths=body.changed_paths, role=auth.role,
            force_terminate_workflow=body.force_terminate_workflow)
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    # 团队任务由角色级 submit 直接推进任务状态，不走单 run 的 LangGraph 评审 interrupt。
    if not team:
        _pump_after_submit(request, conn, tid)
    events.publish_task(conn, {"id": tid, "status": result["status"]})
    return result


@router.post("/{tid}/review", response_model=TaskOut)
def review_task(tid: str, body: ReviewIn, request: Request, conn=Depends(get_db),
                auth: Auth = Depends(require_human)):
    task = services.tasks.get(conn, tid)
    if task is not None and str(task.get("type") or "") == "delegation":
        raise HTTPException(
            status_code=409,
            detail="delegation tasks are accepted with delegation-accept/"
                   "delegation-reject by their publisher")
    enforce_task_permission(conn, tid, "task.final_review")
    try:
        result = services.tasks.review(
            conn, tid, body.approve, auth.role, feedback=body.feedback,
            rework_targets=body.rework_targets,
            acceptance_criteria=body.acceptance_criteria,
            target_slice_id=body.target_slice_id,
            target_step_id=body.target_step_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    _resume_after_review(request, conn, tid, body.approve)
    events.publish_task(conn, {"id": tid, "status": result["status"]})
    return result


@router.get("/{tid}/subagents", response_model=list[SubagentRecordOut])
def list_task_subagents(tid: str, status: str | None = None, limit: int = 100,
                        conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """该任务相关 run 的运行时子代理观测记录（只读，不参与调度）。"""
    _assert_session_task(conn, auth, tid)
    return services.runs.list_subagents(
        conn, task_id=tid, status=status, limit=limit)


@router.get("/{tid}/children", response_model=TaskChildrenOut)
def list_children(tid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """委派/派遣子任务的统一投影（relation_type 区分行为，字段归一）。"""
    _assert_session_task(conn, auth, tid)
    try:
        return services.child_tasks.list_children(conn, tid)
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")
