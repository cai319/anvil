"""Claims, heartbeat, submit/review (thin adapters)."""
from __future__ import annotations

from fastapi import Depends, Request

from ... import services
from ...deps import Auth, get_auth, get_db, require_human
from ...schemas import (
    ClaimIn, ReviewIn, SubagentRecordOut, SubmitIn, TaskChildrenOut, TaskOut,
)
from ...services.use_cases import tasks as task_use_cases
from ..use_case_adapter import principal_of, runtime_hooks
from ._core import _assert_session_task, router


@router.post("/{tid}/claim", response_model=TaskOut)
def claim_task(tid: str, body: ClaimIn, request: Request,
               conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    return task_use_cases.claim_task(
        conn, principal_of(auth), tid, body,
        hooks=runtime_hooks(request, auth=auth))


@router.post("/{tid}/unclaim", response_model=TaskOut)
def unclaim_task(tid: str, request: Request, conn=Depends(get_db),
                 auth: Auth = Depends(get_auth)):
    return task_use_cases.unclaim_task(
        conn, principal_of(auth), tid,
        hooks=runtime_hooks(request, auth=auth))


@router.post("/{tid}/heartbeat", response_model=TaskOut)
def heartbeat_task(tid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    return task_use_cases.heartbeat_task(
        conn, principal_of(auth), tid)


@router.post("/{tid}/submit", response_model=TaskOut)
def submit_task(tid: str, body: SubmitIn, request: Request,
                conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    return task_use_cases.submit_task(
        conn, principal_of(auth), tid, body,
        hooks=runtime_hooks(request, auth=auth))


@router.post("/{tid}/review", response_model=TaskOut)
def review_task(tid: str, body: ReviewIn, request: Request,
                conn=Depends(get_db), auth: Auth = Depends(require_human)):
    return task_use_cases.review_task(
        conn, principal_of(auth), tid, body,
        hooks=runtime_hooks(request, auth=auth))


@router.get("/{tid}/subagents", response_model=list[SubagentRecordOut])
def list_task_subagents(tid: str, status: str | None = None, limit: int = 100,
                        conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    _assert_session_task(conn, auth, tid)
    return services.runs.list_subagents(
        conn, task_id=tid, status=status, limit=limit)


@router.get("/{tid}/children", response_model=TaskChildrenOut)
def list_children(tid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    _assert_session_task(conn, auth, tid)
    from fastapi import HTTPException
    try:
        return services.child_tasks.list_children(conn, tid)
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")
