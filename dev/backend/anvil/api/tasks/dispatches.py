"""Task dispatches and dependencies (thin adapters)."""
from __future__ import annotations

from fastapi import Depends, HTTPException, Request, Response

from ... import services
from ...deps import Auth, get_auth, get_db
from ...public_contract import strip_deprecated_cycle_fields
from ...schemas import DepIn, DispatchCreateIn, TaskDispatchOut, TaskOut
from ...services.use_cases import tasks as task_use_cases
from .. import access
from ..use_case_adapter import principal_of, runtime_hooks
from ._core import _assert_session_task, router


@router.post("/{tid}/deps", response_model=TaskOut)
def add_deps(tid: str, body: DepIn, conn=Depends(get_db),
             auth: Auth = Depends(get_auth)):
    _assert_session_task(conn, auth, tid)
    t = services.tasks.add_dep(conn, tid, body.depends_on)
    if t is None:
        raise HTTPException(status_code=404, detail="task not found")
    return t


@router.post("/{tid}/dispatches", status_code=201)
def create_dispatch(tid: str, body: DispatchCreateIn, request: Request,
                    response: Response, conn=Depends(get_db),
                    auth: Auth = Depends(get_auth)):
    """Create a dispatch child task under the source task."""
    hooks = runtime_hooks(request, auth=auth, response=response)
    result = task_use_cases.create_dispatch(
        conn, principal_of(auth), tid, body, hooks=hooks)
    return strip_deprecated_cycle_fields(result)


@router.get("/{tid}/dispatches", response_model=list[TaskDispatchOut])
def list_dispatches(tid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    _assert_session_task(conn, auth, tid)
    return strip_deprecated_cycle_fields(
        services.dispatch.list_dispatches(conn, tid))
