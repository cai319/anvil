"""v1.8x #225: explicit Mention / Reply Run endpoints (spec §4.10, E.1).

Reply runs are created through an explicit address. Legacy ``POST
/tasks/{tid}/mention`` routing is untouched; these endpoints are the canonical
seam for a Slice-, Cycle- or Task-scoped reply.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from ..deps import Auth, get_auth, get_db
from ..schemas import MentionReplyIn, MentionReplyOut
from ..services import ledger, replies as replies_service
from ..util import jloads
from . import access, events

router = APIRouter()


def _auth_address(conn, auth: Auth, tid: str) -> dict:
    """Source address from the caller's run, or a task-level reply address."""
    if auth.run_id:
        row = conn.execute(
            "SELECT task_id, workflow_id, step_id, cycle_key, stage "
            "FROM runs WHERE id=?", (auth.run_id,)).fetchone()
        if row is not None and row["task_id"] == tid:
            address = {"task_id": tid, "stage": row["stage"] or "work"}
            if row["workflow_id"]:
                address["workflow_id"] = row["workflow_id"]
            if row["step_id"]:
                address["slice_id"] = row["step_id"]
            return address
    return {"task_id": tid, "stage": "reply"}


def _reply(conn, request: Request, auth: Auth, tid: str, body: MentionReplyIn,
           *, target: str | None = None, message: str | None = None,
           reply_to: str | None = None) -> dict:
    target = target or body.target
    if not target:
        raise HTTPException(status_code=422, detail="reply target is required")
    message = body.message if message is None else message
    reply_to = body.reply_to if reply_to is None else reply_to
    source = body.source_address or _auth_address(conn, auth, tid)
    try:
        result = replies_service.create_reply_run(
            conn, task_id=tid, target_role=target,
            reply_scope=body.reply_scope,
            source_address=source,
            target_address=body.target_address,
            handled_address=body.handled_in_address,
            message=message,
            reply_to=reply_to,
            sender=auth.role or "human",
            allow_temporary=body.allow_temporary,
            candidate_version_id=body.candidate_version_id,
            workflow_id=body.workflow_id,
            cycle_id=body.cycle_id,
            loop_item_id=body.loop_item_id,
            slice_id=body.slice_id)
    except replies_service.UnauthorizedReply as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except replies_service.InvalidAddress as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except replies_service.ReplyBlocked as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    run = result["run"]
    target_address = result["target_context_address"]
    ledger.emit(
        conn, "mention.routed", task_id=tid,
        workflow_id=target_address.get("workflow_id"),
        run_id=run["id"], actor_type="human" if (auth.role or "human") == "human"
        else "role", actor=auth.role or "human",
        payload={"source": result["source_context_address"],
                 "target": target_address,
                 "target_role_slug": target,
                 "reply_scope": body.reply_scope,
                 "queued": result["queued"],
                 "temporary": result["temporary"],
                 "reply_to": reply_to})
    conn.commit()
    events.publish_task(conn, {"id": tid, "kind": "mention", "target": target})

    # A busy target is queued by the delivery queue, never redirected; the
    # same pump carries the queued item until the target is free.
    orch = getattr(request.app.state, "orchestrator", None)
    if orch is not None:
        try:
            event = ("resume" if str(run.get("status")) == "suspended"
                     else "wake")
            orch.pump(request.app.state.db_path, run["id"], event, {})
        except Exception:  # noqa: BLE001 —— 投递失败不回滚已记录的回复
            pass

    return {
        "run_id": run["id"],
        "run_kind": run["run_kind"],
        "status": run["status"],
        "queued": result["queued"],
        "temporary": result["temporary"],
        "task_id": tid,
        "target_role_slug": target,
        "reply_scope": body.reply_scope,
        "reply_to": reply_to,
        "source_context_address": result["source_context_address"],
        "target_context_address": target_address,
        "handled_in_context_address": result["handled_in_context_address"],
    }


@router.post("/tasks/{tid}/replies", response_model=MentionReplyOut)
def create_task_reply(tid: str, body: MentionReplyIn, request: Request,
                      conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """Create an explicit reply run addressed by ``reply_scope``."""
    access.assert_task_read(conn, auth, tid)
    return _reply(conn, request, auth, tid, body)


@router.post("/mentions/{mention_id}/reply", response_model=MentionReplyOut)
def reply_to_mention(mention_id: str, body: MentionReplyIn, request: Request,
                     conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """Reply to a recorded mention activity through the canonical endpoint."""
    row = conn.execute(
        "SELECT id, task_id, role_slug, payload_json FROM activities "
        "WHERE id=? AND kind='mention'", (mention_id,)).fetchone()
    if row is None or not row["task_id"]:
        raise HTTPException(status_code=404, detail="mention not found")
    tid = row["task_id"]
    access.assert_task_read(conn, auth, tid)
    payload = jloads(row["payload_json"], {})
    return _reply(
        conn, request, auth, tid, body,
        target=payload.get("target"), message=payload.get("message") or "",
        reply_to=str(row["id"]))
