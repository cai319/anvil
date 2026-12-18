"""Plan-first dispatch and planner wake-up (thin adapters)."""
from __future__ import annotations

from fastapi import Depends, Request, Response

from ...deps import Auth, get_db, require_human
from ...services.use_cases import planning as planning_use_cases
from ..use_case_adapter import principal_of, runtime_hooks
from ._core import router


@router.post("/{tid}/plan", status_code=201)
def plan_task(tid: str, request: Request, response: Response,
              conn=Depends(get_db),
              auth: Auth = Depends(require_human)):
    hooks = runtime_hooks(
        request, auth=auth, response=response, defer_pump=True)
    return planning_use_cases.plan_task(
        conn, principal_of(auth), tid, hooks)


@router.post("/{tid}/dispatch", status_code=201)
def dispatch_task(tid: str, request: Request, response: Response,
                  conn=Depends(get_db),
                  auth: Auth = Depends(require_human)):
    hooks = runtime_hooks(
        request, auth=auth, response=response, defer_pump=True)
    return planning_use_cases.dispatch_task(
        conn, principal_of(auth), tid, hooks)
