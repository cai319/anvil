"""v1.8x #226: candidate versions, separated evidence, release transaction."""
from __future__ import annotations

from fastapi import Depends, HTTPException

from .. import services
from ..deps import Auth, get_auth, get_db, require_human
from ..util import ConflictError
from . import access
from ..api_models import ContractRouter

router = ContractRouter()


def _workflow(conn, wid: str, auth: Auth) -> dict:
    wf = services.workflow.get_workflow(conn, wid)
    if wf is None:
        raise HTTPException(status_code=404, detail="workflow not found")
    access.assert_task_read(conn, auth, str(wf["task_id"]))
    return wf


def _conflict(exc: ConflictError) -> HTTPException:
    return HTTPException(status_code=409, detail=str(exc))


@router.get("/workflows/{wid}/candidates", response_model=dict)
def list_candidates(wid: str, slice_id: str | None = None,
                    conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    _workflow(conn, wid, auth)
    return {"workflow_id": wid,
            "candidates": services.evidence_release.list_candidates(
                conn, wid, slice_id=slice_id)}


@router.post("/workflows/{wid}/candidates", status_code=201,
             response_model=dict)
def register_candidate(wid: str, body: dict, conn=Depends(get_db),
                       auth: Auth = Depends(get_auth)):
    """Register an immutable candidate reference for a workflow/slice."""
    _workflow(conn, wid, auth)
    ref = str(body.get("ref") or body.get("candidate_version_ref") or "")
    kind = str(body.get("kind") or "")
    if not kind and ":" in ref:
        kind = ref.split(":", 1)[0]
    try:
        candidate = services.evidence_release.register_candidate(
            conn, wid, kind=kind, ref=ref,
            digest=body.get("digest"),
            manifest_digest=body.get("manifest_digest"),
            artifacts=body.get("artifacts"),
            slice_id=body.get("slice_id"),
            revision_id=body.get("revision_id"),
            created_by=auth.role or "human")
    except LookupError:
        raise HTTPException(status_code=404, detail="workflow not found")
    except ConflictError as exc:
        raise _conflict(exc)
    return candidate


@router.get("/workflows/{wid}/evidence", response_model=dict)
def get_evidence(wid: str, slice_id: str | None = None,
                 include_invalidated: bool = False,
                 conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """Agent Evidence and Acceptance Evidence are returned as separate lists."""
    _workflow(conn, wid, auth)
    return services.evidence_release.evidence_view(
        conn, wid, slice_id=slice_id,
        include_invalidated=include_invalidated)


@router.post("/workflows/{wid}/evidence/agent", status_code=201,
             response_model=dict)
def record_agent_evidence(wid: str, body: dict, conn=Depends(get_db),
                          auth: Auth = Depends(get_auth)):
    """Submit Agent Evidence: input only, never a gate result."""
    wf = _workflow(conn, wid, auth)
    payload = body.get("payload", body.get("evidence", []))
    try:
        return services.evidence_release.record_agent_evidence(
            conn, wid, payload=payload,
            slice_id=body.get("slice_id"),
            task_id=wf["task_id"],
            candidate_version_id=body.get("candidate_version_id"),
            candidate_version_ref=body.get("candidate_version_ref"),
            run_id=body.get("run_id") or auth.run_id,
            attempt_id=body.get("attempt_id") or auth.run_id,
            cycle_id=body.get("cycle_id"),
            loop_item_id=body.get("loop_item_id"))
    except LookupError:
        raise HTTPException(status_code=404, detail="workflow not found")
    except ConflictError as exc:
        raise _conflict(exc)


@router.post("/workflows/{wid}/evidence/acceptance", status_code=201,
             response_model=dict)
def record_acceptance_evidence(wid: str, body: dict, conn=Depends(get_db),
                               auth: Auth = Depends(require_human)):
    """Engine-only Acceptance Evidence; agents cannot record a pass."""
    wf = _workflow(conn, wid, auth)
    try:
        return services.evidence_release.record_acceptance_evidence(
            conn, wid,
            rule_id=str(body.get("rule_id") or ""),
            scope=body.get("scope"),
            result=str(body.get("result") or ""),
            verified_by=str(body.get("verified_by") or "engine"),
            slice_id=body.get("slice_id"),
            task_id=wf["task_id"],
            candidate_version_id=body.get("candidate_version_id"),
            candidate_version_ref=body.get("candidate_version_ref"),
            source_evidence_ids=body.get("source_evidence_ids"),
            run_id=body.get("run_id"),
            attempt_id=body.get("attempt_id"),
            verifier_role=body.get("verifier_role"),
            details=body.get("details"))
    except LookupError:
        raise HTTPException(status_code=404, detail="workflow not found")
    except ConflictError as exc:
        raise _conflict(exc)


@router.get("/workflows/{wid}/releases", response_model=dict)
def list_releases(wid: str, conn=Depends(get_db),
                  auth: Auth = Depends(get_auth)):
    _workflow(conn, wid, auth)
    return {"workflow_id": wid,
            "releases": services.evidence_release.list_releases(conn, wid)}


@router.post("/workflows/{wid}/releases", status_code=201,
             response_model=dict)
def release_candidate(wid: str, body: dict, conn=Depends(get_db),
                      auth: Auth = Depends(require_human)):
    """Human-gated release transaction: candidate = revision = rules = evidence."""
    _workflow(conn, wid, auth)
    candidate_id = body.get("candidate_version_id")
    if not candidate_id and body.get("candidate_version_ref"):
        try:
            candidate = services.evidence_release.register_candidate_ref(
                conn, wid, str(body["candidate_version_ref"]),
                slice_id=body.get("slice_id"), created_by="human")
        except ConflictError as exc:
            raise _conflict(exc)
        candidate_id = candidate["candidate_version_id"]
    if not candidate_id:
        raise HTTPException(
            status_code=422,
            detail="candidate_version_id or candidate_version_ref required")
    try:
        return services.evidence_release.release_candidate(
            conn, wid, str(candidate_id), slice_id=body.get("slice_id"),
            released_by="human")
    except LookupError:
        raise HTTPException(status_code=404, detail="candidate not found")
    except ConflictError as exc:
        raise _conflict(exc)


@router.get("/workflows/{wid}/releases/{release_id}", response_model=dict)
def get_release(wid: str, release_id: str, conn=Depends(get_db),
                auth: Auth = Depends(get_auth)):
    _workflow(conn, wid, auth)
    rows = services.evidence_release.list_releases(conn, wid)
    row = next((item for item in rows
                if item["release_id"] == release_id), None)
    if row is None:
        raise HTTPException(status_code=404, detail="release not found")
    return row


@router.post("/workflows/{wid}/releases/{release_id}/verify",
             response_model=dict)
def verify_release(wid: str, release_id: str, conn=Depends(get_db),
                   auth: Auth = Depends(require_human)):
    """Re-check the released target is still the accepted candidate/revision."""
    _workflow(conn, wid, auth)
    try:
        return services.evidence_release.verify_release(
            conn, wid, release_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="release not found")
    except ConflictError as exc:
        raise _conflict(exc)
