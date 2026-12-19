"""Task-wide notes and comments (thin adapters)."""
from __future__ import annotations

from fastapi import Depends, Request

from ...deps import Auth, get_auth, get_db
from ...schemas import CommentIn, ContextNoteIn, TaskOut
from ...services.use_cases import tasks as task_use_cases
from ..use_case_adapter import principal_of, runtime_hooks
from ._core import router


@router.post("/{tid}/note", response_model=TaskOut)
def context_note_task(tid: str, body: ContextNoteIn, request: Request,
                      conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    return task_use_cases.context_note_task(
        conn, principal_of(auth), tid, body,
        hooks=runtime_hooks(request, auth=auth))


@router.post("/{tid}/comment", response_model=TaskOut)
def comment_task(tid: str, body: CommentIn, request: Request,
                 conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    return task_use_cases.comment_task(
        conn, principal_of(auth), tid, body,
        hooks=runtime_hooks(request, auth=auth))
