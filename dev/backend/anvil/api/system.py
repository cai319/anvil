"""System-level read-only diagnostics and authorized repairs (#43)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from ..deps import Auth, get_db, require_human
from ..schemas import ReconcileRepairOut, ReconcileReportOut
from ..services import reconcile

router = APIRouter()
REPAIR_ACTIONS = (
    "expired_tokens", "stale_runs", "stale_workflows", "legacy_context_slots")


@router.get("/system/reconcile", response_model=ReconcileReportOut)
def get_reconcile(conn=Depends(get_db)):
    """Read-only runtime reconciliation report (doctor/status page)."""
    return reconcile.report(conn)


@router.post("/system/reconcile/repair", response_model=ReconcileRepairOut)
def repair_reconcile(body: dict, conn=Depends(get_db),
                     auth: Auth = Depends(require_human)):
    """Human-authorized repair of one reconciliation category; writes audit."""
    action = str(body.get("action") or "").strip()
    if action not in REPAIR_ACTIONS:
        raise HTTPException(
            status_code=422,
            detail=f"unknown reconcile action {action!r}; choose one of "
                   f"{', '.join(REPAIR_ACTIONS)}")
    confirm_run_ids = body.get("confirm_run_ids") or []
    if not isinstance(confirm_run_ids, list) or not all(
            isinstance(run_id, str) for run_id in confirm_run_ids):
        raise HTTPException(
            status_code=422,
            detail="confirm_run_ids must be a list of run ids")
    return reconcile.repair(conn, action, actor=auth.role or "human",
                            confirm_run_ids=confirm_run_ids)
