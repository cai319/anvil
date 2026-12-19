"""v1.8x #225: explicit Mention / Reply Run endpoints (thin adapters)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ..deps import Auth, get_auth, get_db
from ..schemas import MentionReplyIn, MentionReplyOut
from ..services.use_cases import hitl
from .use_case_adapter import principal_of, runtime_hooks

router = APIRouter()


@router.post("/tasks/{tid}/replies", response_model=MentionReplyOut)
def create_task_reply(tid: str, body: MentionReplyIn, request: Request,
                      conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """Create an explicit reply run addressed by ``reply_scope``."""
    return hitl.create_task_reply(
        conn, principal_of(auth), tid, body,
        hooks=runtime_hooks(request, auth=auth))


@router.post("/mentions/{mention_id}/reply", response_model=MentionReplyOut)
def reply_to_mention(mention_id: str, body: MentionReplyIn, request: Request,
                     conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """Reply to a recorded mention activity through the canonical endpoint."""
    return hitl.reply_to_mention(
        conn, principal_of(auth), mention_id, body,
        hooks=runtime_hooks(request, auth=auth))
