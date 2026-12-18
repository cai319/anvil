"""Mentions, wake routing and slice-level human decisions (thin adapters)."""
from __future__ import annotations

from fastapi import Depends, Query, Request

from ...deps import Auth, get_auth, get_db
from ...schemas import DecisionRequestOut, MentionEditIn, MentionIn, TaskOut
from ...services.use_cases import mentions as mention_use_cases
from ..use_case_adapter import principal_of, runtime_hooks
from ._core import router


@router.post("/{tid}/mention", response_model=TaskOut)
def mention_task(tid: str, body: MentionIn, request: Request,
                 conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    return mention_use_cases.mention_task(
        conn, principal_of(auth), tid, body,
        hooks=runtime_hooks(request, auth=auth))


@router.patch("/{tid}/mentions/{mention_id}", response_model=TaskOut)
def edit_task_mention(tid: str, mention_id: str, body: MentionEditIn,
                      request: Request, conn=Depends(get_db),
                      auth: Auth = Depends(get_auth)):
    """Author edits their still-live mention (keeps activity id)."""
    return mention_use_cases.edit_task_mention(
        conn, principal_of(auth), tid, mention_id, body,
        hooks=runtime_hooks(request, auth=auth))


@router.post("/{tid}/mentions/{mention_id}/withdraw", response_model=TaskOut)
def withdraw_task_mention(tid: str, mention_id: str, request: Request,
                          conn=Depends(get_db),
                          auth: Auth = Depends(get_auth)):
    """Author withdraws their still-live mention."""
    return mention_use_cases.withdraw_task_mention(
        conn, principal_of(auth), tid, mention_id,
        hooks=runtime_hooks(request, auth=auth))


@router.get("/{tid}/decisions", response_model=list[DecisionRequestOut])
def list_decisions(tid: str, state: str | None = Query(default=None),
                   conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """Slice-level decision requests."""
    return mention_use_cases.list_decisions(
        conn, principal_of(auth), tid, state=state)
