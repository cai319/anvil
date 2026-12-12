"""#343: operator kill switches — four distinct, individually callable operations.

All writes require a human identity. Every operation emits its own audit event;
the two global switches never terminate workflows, and workflow pause/terminate
and snapshot rollback never affect other workflows or roles.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from ..deps import Auth, get_auth, get_db, require_human
from ..services import operations, role_space

from ..api_models import ContractRouter

router = ContractRouter()


def _actor(auth: Auth) -> str:
    if auth.test_bypass or auth.role in (None, "", "human"):
        return "human"
    return str(auth.role)


def _reason(body: dict | None) -> str | None:
    if not isinstance(body, dict):
        return None
    reason = body.get("reason")
    return str(reason) if reason else None


@router.get("/operations/status")
def get_operations_status(conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """Current state of the two global switches (workflow ops are per-id)."""
    return operations.status(conn)


@router.post("/operations/cycles/stop")
def stop_cycles(body: dict | None = None, conn=Depends(get_db),
                auth: Auth = Depends(require_human)):
    """Stop new RSI cycles/evaluation; publishing and workflows keep working."""
    return operations.stop_cycles(
        conn, actor=_actor(auth), reason=_reason(body))


@router.post("/operations/cycles/resume")
def resume_cycles(body: dict | None = None, conn=Depends(get_db),
                  auth: Auth = Depends(require_human)):
    return operations.resume_cycles(
        conn, actor=_actor(auth), reason=_reason(body))


@router.post("/operations/publishing/stop")
def stop_publishing(body: dict | None = None, conn=Depends(get_db),
                    auth: Auth = Depends(require_human)):
    """Stop new snapshot publishes; in-flight workflows are not terminated."""
    return operations.stop_publishing(
        conn, actor=_actor(auth), reason=_reason(body))


@router.post("/operations/publishing/resume")
def resume_publishing(body: dict | None = None, conn=Depends(get_db),
                      auth: Auth = Depends(require_human)):
    return operations.resume_publishing(
        conn, actor=_actor(auth), reason=_reason(body))


@router.post("/operations/workflows/{wid}/pause")
def pause_workflow(wid: str, body: dict | None = None, conn=Depends(get_db),
                   auth: Auth = Depends(require_human)):
    """Pause one workflow; its role->snapshot map is never switched."""
    try:
        return operations.pause_workflow(
            conn, wid, reason=_reason(body) or "operator_requested",
            actor=_actor(auth))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/operations/workflows/{wid}/terminate")
def terminate_workflow(wid: str, body: dict | None = None,
                       conn=Depends(get_db),
                       auth: Auth = Depends(require_human)):
    """Terminate one workflow; other workflows and versions are untouched."""
    try:
        return operations.terminate_workflow(
            conn, wid, reason=_reason(body) or "operator_requested",
            actor=_actor(auth))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/operations/roles/{slug}/rollback/{version}")
def rollback_role(slug: str, version: int, body: dict | None = None,
                  conn=Depends(get_db),
                  auth: Auth = Depends(require_human)):
    """Roll new-workflow defaults back to a prior published snapshot."""
    data = body if isinstance(body, dict) else {}
    kwargs: dict = {}
    if "expected_version" in data:
        kwargs["expected_version"] = data["expected_version"]
    try:
        return operations.rollback_role(
            conn, slug, version, actor=_actor(auth),
            reason=_reason(data), **kwargs)
    except role_space.PublishConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
