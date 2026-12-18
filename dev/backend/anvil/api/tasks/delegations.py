"""Delegations: listings, requests, accept/reject (thin adapters)."""
from __future__ import annotations

from fastapi import Depends, HTTPException, Query, Request

from ... import services
from ...deps import Auth, get_auth, get_db
from ...public_contract import strip_deprecated_cycle_fields
from ...schemas import (
    DelegationCloseoutIn, DelegationOut, DelegationRejectIn,
    DelegationRequestIn, DelegationRequestOut, TaskOut,
)
from ...services import delegation_requests
from ...services.use_cases import tasks as task_use_cases
from ..use_case_adapter import principal_of, runtime_hooks
from ._core import _assert_session_task, delegation_request_router, router


@router.get("/{tid}/delegations", response_model=list[DelegationOut])
def list_delegations(tid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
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
    return task_use_cases.create_delegation_request(
        conn, principal_of(auth), tid, body)


@delegation_request_router.post(
    "/delegation-requests/{rid}/consume", response_model=TaskOut)
def consume_delegation_request(
    rid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth),
):
    return task_use_cases.consume_delegation_request(
        conn, principal_of(auth), rid)


@router.post("/{tid}/delegation/accept", response_model=TaskOut)
def accept_delegation(tid: str, request: Request, conn=Depends(get_db),
                      auth: Auth = Depends(get_auth)):
    return task_use_cases.accept_delegation(
        conn, principal_of(auth), tid,
        hooks=runtime_hooks(request, auth=auth))


@router.post("/{tid}/delegation/reject", response_model=TaskOut)
def reject_delegation(tid: str, body: DelegationRejectIn, request: Request,
                      conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    return task_use_cases.reject_delegation(
        conn, principal_of(auth), tid, body,
        hooks=runtime_hooks(request, auth=auth))


@router.post("/{tid}/delegation/withdraw", response_model=TaskOut)
def withdraw_delegation(
    tid: str, request: Request,
    body: DelegationCloseoutIn | None = None,
    conn=Depends(get_db), auth: Auth = Depends(get_auth),
):
    return task_use_cases.withdraw_delegation(
        conn, principal_of(auth), tid, body,
        hooks=runtime_hooks(request, auth=auth))


@router.post("/{tid}/delegation/accept-covered", response_model=TaskOut)
def accept_covered_delegation(
    tid: str, request: Request,
    body: DelegationCloseoutIn | None = None,
    conn=Depends(get_db), auth: Auth = Depends(get_auth),
):
    return task_use_cases.accept_covered_delegation(
        conn, principal_of(auth), tid, body,
        hooks=runtime_hooks(request, auth=auth))
