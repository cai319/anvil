"""Board draft HITL endpoints (thin HTTP adapters, #486).

All business orchestration, permission checks, audit and transactions live in
``anvil.services.use_cases.hitl``.
"""
from __future__ import annotations

from fastapi import Depends, Request

from ..api_models import ContractRouter
from ..deps import Auth, get_auth, get_db, require_human
from ..schemas import (
    BoardApproveIn, BoardDecomposeIn, BoardDraftCreateIn,
    BoardDraftUpdateIn, BoardDraftValidateIn, BoardRejectIn,
)
from ..services.use_cases import hitl
from .use_case_adapter import principal_of, request_meta, runtime_hooks

router = ContractRouter()


@router.get("/board/templates")
def list_templates():
    return hitl.list_templates()


@router.post("/board/decompose")
def decompose(body: BoardDecomposeIn, conn=Depends(get_db)):
    return hitl.decompose(conn, body)


@router.get("/board/drafts")
def list_drafts(workspace_id: str | None = None, source_task: str | None = None,
                conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    return hitl.list_drafts(
        conn, principal_of(auth), workspace_id=workspace_id,
        source_task=source_task)


@router.get("/board/drafts/{did}")
def get_draft(did: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    return hitl.get_draft(conn, principal_of(auth), did)


@router.patch("/board/drafts/{did}")
def update_draft(did: str, body: BoardDraftUpdateIn, request: Request,
                 conn=Depends(get_db), auth: Auth = Depends(require_human)):
    return hitl.update_draft(
        conn, principal_of(auth), did, body,
        request_meta=request_meta(request), hooks=runtime_hooks(request, auth=auth))


@router.post("/board/drafts", status_code=201)
def create_draft(body: BoardDraftCreateIn, request: Request,
                 conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    return hitl.create_draft(
        conn, principal_of(auth), body, hooks=runtime_hooks(request, auth=auth))


@router.post("/board/drafts/validate", response_model=dict)
def validate_draft(body: BoardDraftValidateIn, conn=Depends(get_db),
                   auth: Auth = Depends(get_auth)):
    return hitl.validate_draft(conn, principal_of(auth), body)


@router.get("/board/drafts/{did}/participants")
def draft_participants(did: str, conn=Depends(get_db),
                       auth: Auth = Depends(require_human)):
    return hitl.draft_participants(conn, principal_of(auth), did)


@router.post("/board/drafts/approve")
def approve_drafts(body: BoardApproveIn, request: Request,
                   conn=Depends(get_db), auth: Auth = Depends(require_human)):
    return hitl.approve_drafts(
        conn, principal_of(auth), body,
        request_meta=request_meta(request), hooks=runtime_hooks(request, auth=auth))


@router.post("/board/drafts/reject")
def reject_draft(body: BoardRejectIn, request: Request,
                 conn=Depends(get_db), auth: Auth = Depends(require_human)):
    return hitl.reject_draft(
        conn, principal_of(auth), body,
        request_meta=request_meta(request), hooks=runtime_hooks(request, auth=auth))
