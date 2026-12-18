"""#343: operator kill switches (thin adapters, #486)."""
from __future__ import annotations

from fastapi import APIRouter, Depends

from ..api_models import ContractRouter
from ..deps import Auth, get_auth, get_db, require_human
from ..schemas import OperationActionIn
from ..services.use_cases import operations as operations_use_cases
from .use_case_adapter import principal_of

router = ContractRouter()


@router.get("/operations/status")
def get_operations_status(conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    return operations_use_cases.status(conn, principal_of(auth))


@router.post("/operations/cycles/stop")
def stop_cycles(body: OperationActionIn | None = None,
                conn=Depends(get_db), auth: Auth = Depends(require_human)):
    return operations_use_cases.switch(
        conn, principal_of(auth), "cycles.stop", body)


@router.post("/operations/cycles/resume")
def resume_cycles(body: OperationActionIn | None = None,
                  conn=Depends(get_db), auth: Auth = Depends(require_human)):
    return operations_use_cases.switch(
        conn, principal_of(auth), "cycles.resume", body)


@router.post("/operations/publishing/stop")
def stop_publishing(body: OperationActionIn | None = None,
                    conn=Depends(get_db), auth: Auth = Depends(require_human)):
    return operations_use_cases.switch(
        conn, principal_of(auth), "publishing.stop", body)


@router.post("/operations/publishing/resume")
def resume_publishing(body: OperationActionIn | None = None,
                      conn=Depends(get_db), auth: Auth = Depends(require_human)):
    return operations_use_cases.switch(
        conn, principal_of(auth), "publishing.resume", body)


@router.post("/operations/workflows/{wid}/pause")
def pause_workflow(wid: str, body: OperationActionIn | None = None,
                   conn=Depends(get_db), auth: Auth = Depends(require_human)):
    return operations_use_cases.pause_workflow(
        conn, principal_of(auth), wid, body)


@router.post("/operations/workflows/{wid}/terminate")
def terminate_workflow(wid: str, body: OperationActionIn | None = None,
                       conn=Depends(get_db),
                       auth: Auth = Depends(require_human)):
    return operations_use_cases.terminate_workflow(
        conn, principal_of(auth), wid, body)


@router.post("/operations/roles/{slug}/rollback/{version}")
def rollback_role(slug: str, version: int,
                  body: OperationActionIn | None = None,
                  conn=Depends(get_db),
                  auth: Auth = Depends(require_human)):
    return operations_use_cases.rollback_role(
        conn, principal_of(auth), slug, version, body)
