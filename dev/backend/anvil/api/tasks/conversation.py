"""Task-wide notes and comments."""
from __future__ import annotations

from fastapi import Depends, HTTPException

from ... import services
from ...deps import Auth, get_auth, get_db
from ...schemas import CommentIn, TaskOut
from ...services.tasks import ConflictError
from .. import events
from ._core import (
    _assert_session_task, _auth_run_context, _held_response, router,
)


@router.post("/{tid}/note", response_model=TaskOut)
def context_note_task(tid: str, body: dict, conn=Depends(get_db),
                      auth: Auth = Depends(get_auth)):
    """写 task-wide 系统备注，供未来 slice/step 带入上下文；不唤醒任何角色。"""
    _assert_session_task(conn, auth, tid)
    role = auth.role or "human"
    if role != "human":
        allowed = (
            services.tasks.is_task_participant(conn, tid, role)
            or services.context_router.is_participant(conn, tid, role)
            or services.roles.is_onboarding(conn, role))
        if not allowed:
            raise HTTPException(
                status_code=403, detail="role is not a participant of this task")
    try:
        result = services.tasks.context_note(
            conn, tid, role, str(body.get("body") or body.get("message") or ""),
            str(body.get("for_step") or "").strip() or None)
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    events.publish_task(conn, {"id": tid, "kind": "note"})
    return result


@router.post("/{tid}/comment", response_model=TaskOut)
def comment_task(tid: str, body: CommentIn, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    _assert_session_task(conn, auth, tid)
    if (auth.role and auth.role != "human"
            and "```anvil-slice-criteria" in body.body):
        raise HTTPException(
            status_code=422,
            detail=("do not paste the anvil-slice-criteria block into a visible "
                    "comment; use anvil task comment --criteria-file <json>"))
    held = _held_response(conn, tid, auth, body.model_dump())
    if held is not None:
        return held
    ctx = _auth_run_context(conn, auth, tid)
    try:
        result = services.tasks.comment(
            conn, tid, auth.role or "human", body.body,
            slice_key=ctx["slice_key"], step_id=ctx["step_id"],
            run_id=ctx["run_id"], criteria=body.criteria)
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")
    events.publish_task(conn, {"id": tid, "kind": "comment"})
    return result
