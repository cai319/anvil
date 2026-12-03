"""v1.8x #224: context-slot lifecycle, resume decision and TTL reaper.

Human-only diagnostics: these endpoints expose the explicit per-Slice address
and the resume predicate. The runtime keeps binding ``role_task_sessions``
itself; this API is the auditable seam over the additive ``context_slots``
view for operators and tests.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from ..deps import Auth, get_db, require_human
from ..schemas import (
    ContextSlotBindIn, ContextSlotBindOut, ContextSlotDecisionIn,
    ContextSlotDecisionOut, ContextSlotListOut, ContextSlotReapIn,
    ContextSlotReapOut,
)
from ..services import session_slots

router = APIRouter()


@router.get("/context-slots", response_model=ContextSlotListOut)
def list_context_slots(role_slug: str | None = None, scope: str | None = None,
                       conn=Depends(get_db),
                       auth: Auth = Depends(require_human)):
    return {"slots": session_slots.list_slots(
        conn, role_slug=role_slug, scope=scope)}


@router.post("/context-slots/bind", response_model=ContextSlotBindOut)
def bind_context_slot(body: ContextSlotBindIn, conn=Depends(get_db),
                      auth: Auth = Depends(require_human)):
    try:
        slot_id = session_slots.bind(conn, **body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    slot = session_slots.get(conn, slot_id) or {}
    conn.commit()
    return {
        "slot_id": slot_id,
        "scope": slot.get("scope"),
        "status": slot.get("status"),
        "last_used_at": slot.get("last_used_at"),
        "expires_at": slot.get("expires_at"),
    }


@router.post("/context-slots/decision", response_model=ContextSlotDecisionOut)
def decide_context_slot(body: ContextSlotDecisionIn, conn=Depends(get_db),
                        auth: Auth = Depends(require_human)):
    try:
        return session_slots.decide(conn, **body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/context-slots/reap", response_model=ContextSlotReapOut)
def reap_context_slots(body: ContextSlotReapIn | None = None,
                       conn=Depends(get_db),
                       auth: Auth = Depends(require_human)):
    reaped = session_slots.reap(conn, now=(body.now if body else None))
    return {"count": len(reaped), "reaped": reaped}
