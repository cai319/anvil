"""Action Cards endpoints (thin adapters, #486)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ..api_models import ContractRouter
from ..deps import Auth, get_auth, get_db, require_human
from ..schemas import ActionCardCreateIn
from ..services.use_cases import actions as action_use_cases
from .use_case_adapter import principal_of, runtime_hooks

router = ContractRouter()


@router.post("/action-cards", status_code=201)
def create_action(body: ActionCardCreateIn, request: Request,
                  conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    return action_use_cases.create_action(
        conn, principal_of(auth), body,
        hooks=runtime_hooks(request, auth=auth))


@router.get("/action-cards")
def list_actions(status: str | None = None, conn=Depends(get_db),
                 auth: Auth = Depends(get_auth)):
    return action_use_cases.list_actions(
        conn, principal_of(auth), status=status)


@router.post("/action-cards/{cid}/approve")
def approve_action(cid: str, request: Request, conn=Depends(get_db),
                   auth: Auth = Depends(require_human)):
    return action_use_cases.decide_action(
        conn, principal_of(auth), cid, True,
        hooks=runtime_hooks(request, auth=auth))


@router.post("/action-cards/{cid}/reject")
def reject_action(cid: str, request: Request, conn=Depends(get_db),
                  auth: Auth = Depends(require_human)):
    return action_use_cases.decide_action(
        conn, principal_of(auth), cid, False,
        hooks=runtime_hooks(request, auth=auth))
