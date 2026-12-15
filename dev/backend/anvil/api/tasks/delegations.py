"""Delegation listings, structured requests and accept/reject."""
from __future__ import annotations

from fastapi import Depends, HTTPException, Query

from ... import services
from ...deps import Auth, get_auth, get_db
from ...public_contract import strip_deprecated_cycle_fields
from ...schemas import (
    DelegationCloseoutIn, DelegationOut, DelegationRequestIn,
    DelegationRequestOut, TaskOut,
)
from ...services import delegation_requests
from ...services.tasks import ConflictError
from .. import events
from ._core import _assert_session_task, delegation_request_router, router


@router.get("/{tid}/delegations", response_model=list[DelegationOut])
def list_delegations(tid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """父任务下的委派工单（含旧子任务），供「委派」页签/step 详情使用。"""
    _assert_session_task(conn, auth, tid)
    try:
        return strip_deprecated_cycle_fields(services.tasks.list_delegations(conn, tid))
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")


@router.get("/{tid}/delegation-requests",
            response_model=list[DelegationRequestOut])
def list_delegation_requests(
    tid: str, status: str | None = Query(None),
    conn=Depends(get_db), auth: Auth = Depends(get_auth),
):
    """结构化委派请求列表：PM 发起的 pending 请求对任务参与者可见。"""
    _assert_session_task(conn, auth, tid)
    try:
        return delegation_requests.list_requests(conn, tid, status=status)
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")


@router.post("/{tid}/delegation-requests", status_code=201,
             response_model=DelegationRequestOut)
def create_delegation_request(
    tid: str, body: DelegationRequestIn,
    conn=Depends(get_db), auth: Auth = Depends(get_auth),
):
    """PM/协调者登记结构化委派请求：不创建 tasks 行，只唤醒父 step 角色。"""
    _assert_session_task(conn, auth, tid)
    try:
        return delegation_requests.create_request(
            conn, task_id=tid, parent_step_id=body.parent_step_id,
            assignee=body.assignee, artifact_step_id=body.artifact_step_id,
            blocking_step_id=body.blocking_step_id,
            scope_paths=body.scope_paths, acceptance=body.acceptance,
            title=body.title, description=body.description,
            reason=body.reason, ttl=body.ttl, requested_by=auth.role,
            template=body.template)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@delegation_request_router.post(
    "/delegation-requests/{rid}/consume", response_model=TaskOut)
def consume_delegation_request(
    rid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth),
):
    """父 step 角色消费请求并创建 delegation（谁委派谁创建）。"""
    try:
        return delegation_requests.consume_request(
            conn, rid, actor=auth.role)
    except LookupError:
        raise HTTPException(status_code=404, detail="delegation request not found")
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _delegation_actor(conn, task: dict, auth: Auth) -> str:
    """只有发布者或 human 能验收委派；负责人不能验收自己的产出。

    发布者以父 step 当前角色为准（角色重绑后跟新角色），原始 created_by
    仍作为兼容回退，避免“唤醒新角色、只允许旧角色验收”的死锁。
    """
    if auth.role == "human" or auth.test_bypass:
        return "human"
    from ...services import child_handoff
    handoff = child_handoff.route(conn, task)
    created = str(task.get("created_by") or "")
    original = created[len("agent:"):] if created.startswith("agent:") else ""
    owner = str(task.get("assignee") or "")
    allowed = {role for role in (handoff.publisher, original) if role}
    if auth.role and auth.role in allowed and auth.role != owner:
        return auth.role
    raise HTTPException(
        status_code=403,
        detail="only the delegator (publisher) or a human can close out, "
               "accept or reject this delegation",
    )


@router.post("/{tid}/delegation/accept", response_model=TaskOut)
def accept_delegation(tid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    task = services.tasks.get(conn, tid)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    actor = _delegation_actor(conn, task, auth)
    try:
        result = services.tasks.accept_delegation(conn, tid, actor)
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    events.publish_task(conn, {"id": tid, "status": result["status"]})
    return result


@router.post("/{tid}/delegation/reject", response_model=TaskOut)
def reject_delegation(tid: str, body: dict, conn=Depends(get_db),
                      auth: Auth = Depends(get_auth)):
    task = services.tasks.get(conn, tid)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    actor = _delegation_actor(conn, task, auth)
    try:
        result = services.tasks.reject_delegation(
            conn, tid, actor, str(body.get("feedback") or ""))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    events.publish_task(conn, {"id": tid, "status": result["status"]})
    return result


@router.post("/{tid}/delegation/withdraw", response_model=TaskOut)
def withdraw_delegation(
    tid: str, body: DelegationCloseoutIn | None = None,
    conn=Depends(get_db), auth: Auth = Depends(get_auth),
):
    """发布者在负责人提交前撤回未开始的委派；子任务 closed，父步骤门释放。"""
    task = services.tasks.get(conn, tid)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    actor = _delegation_actor(conn, task, auth)
    try:
        result = services.tasks.withdraw_delegation(
            conn, tid, actor, reason=body.reason if body else None)
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    events.publish_task(conn, {"id": tid, "status": result["status"]})
    return result


@router.post("/{tid}/delegation/accept-covered", response_model=TaskOut)
def accept_covered_delegation(
    tid: str, body: DelegationCloseoutIn | None = None,
    conn=Depends(get_db), auth: Auth = Depends(get_auth),
):
    """发布者把尚未提交的委派按「已被覆盖」验收；子任务 done，父步骤继续。"""
    task = services.tasks.get(conn, tid)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    actor = _delegation_actor(conn, task, auth)
    try:
        result = services.tasks.accept_covered_delegation(
            conn, tid, actor, reason=body.reason if body else None)
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    events.publish_task(conn, {"id": tid, "status": result["status"]})
    return result
