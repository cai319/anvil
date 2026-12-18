"""Unified background jobs API (#453): status, list and retry.

Long operations expose an async mode that submits a job and returns
``202 Accepted`` with a job handle; clients poll ``GET /api/v1/jobs/{id}`` or
subscribe to events. Existing synchronous responses remain available for
backward compatibility.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse

from .. import config, services
from ..deps import Auth, get_auth, get_db, require_human
from ..services import background_jobs
from ..api_models import ContractRouter

router = ContractRouter()

_TRUTHY = {"1", "true", "yes", "on"}


def manager_for(request: Request) -> background_jobs.BackgroundJobManager:
    manager = getattr(request.app.state, "background_jobs", None)
    if manager is None:
        raise HTTPException(
            status_code=503,
            detail="background job manager is not configured")
    return manager


def wants_async(request: Request, body: dict | None = None) -> bool:
    """True when the caller opted into the fast-return background job mode."""
    if isinstance(body, dict) and body.get("async") is not None:
        value = body.get("async")
        if isinstance(value, bool):
            return value
        if str(value).strip().lower() in _TRUTHY:
            return True
    for key in ("async", "background"):
        value = request.query_params.get(key)
        if value is not None and value.strip().lower() in _TRUTHY:
            return True
    prefer = str(request.headers.get("prefer") or "").lower()
    if "respond-async" in prefer:
        return True
    async_header = request.headers.get("x-anvil-async")
    if async_header and async_header.strip().lower() in _TRUTHY:
        return True
    return False


def request_idempotency_key(request: Request,
                            body: dict | None = None) -> str | None:
    raw = None
    if isinstance(body, dict):
        raw = body.get("idempotency_key")
    if not raw:
        raw = (request.headers.get("idempotency-key")
               or request.headers.get("x-idempotency-key")
               or request.query_params.get("idempotency_key"))
    text = str(raw or "").strip()
    return text or None


def request_timeout_seconds(
    request: Request,
    body: dict | None = None,
    *,
    default: float | None = None,
) -> float | None:
    raw = None
    if isinstance(body, dict):
        raw = body.get("timeout_seconds")
    if raw in (None, ""):
        raw = request.query_params.get("timeout_seconds")
    if raw in (None, ""):
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=422, detail="timeout_seconds must be a number")
    if value <= 0:
        raise HTTPException(
            status_code=422, detail="timeout_seconds must be positive")
    return value


def _status_url(job_id: str) -> str:
    return f"/api/v1/jobs/{job_id}"


def enrich_job(job: dict) -> dict:
    data = dict(job)
    data.setdefault("job_id", data.get("id"))
    # Claim tokens are internal worker capabilities: the lease/fence fields are
    # public observability, the token never leaves the process.
    data.pop("claim_token", None)
    data["status_url"] = _status_url(str(data.get("id")))
    return data


def submit_job(
    request: Request,
    *,
    kind: str,
    payload: dict,
    auth: Auth | None = None,
    owner_role: str | None = None,
    owner_task_id: str | None = None,
    timeout_seconds: float | None = None,
    max_attempts: int = 1,
    idempotency_key: str | None = None,
) -> dict:
    manager = manager_for(request)
    role = owner_role or (auth.role if auth is not None and auth.role else "human")
    task_id = owner_task_id
    if task_id is None and auth is not None:
        task_id = auth.task_id
    try:
        job = manager.submit(
            kind,
            payload,
            idempotency_key=idempotency_key,
            timeout_seconds=timeout_seconds,
            max_attempts=max_attempts,
            owner_role=role,
            owner_task_id=task_id,
        )
    except background_jobs.JobQueueFullError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except background_jobs.UnknownJobKind as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return enrich_job(job)


def accepted_response(job: dict) -> JSONResponse:
    job = enrich_job(job)
    return JSONResponse(
        status_code=202,
        content=job,
        headers={"Location": job["status_url"]},
    )


def set_job_header(response: Response | None, job: dict | None) -> None:
    if response is None or not job:
        return
    job_id = str(job.get("id") or job.get("job_id") or "")
    if job_id:
        response.headers["X-Anvil-Job-Id"] = job_id


def dispatch_pump_job(
    request: Request,
    *,
    run_id: str,
    event: str = "wake",
    auth: Auth | None = None,
    owner_role: str | None = None,
    owner_task_id: str | None = None,
) -> dict | None:
    """Move a dispatch/planning orchestrator pump onto the background pool."""
    manager = manager_for(request)
    app_state = request.app.state
    if getattr(app_state, "orchestrator", None) is None:
        return None
    try:
        job = manager.submit(
            background_jobs.KIND_DISPATCH_PREPARE,
            {
                "run_id": str(run_id),
                "event": event,
                "db_path": app_state.db_path,
                "body": {},
            },
            timeout_seconds=config.BACKGROUND_JOB_TIMEOUT_SECONDS,
            owner_role=owner_role or (
                auth.role if auth is not None and auth.role else "human"),
            owner_task_id=owner_task_id,
        )
    except background_jobs.BackgroundJobError:
        return None
    return enrich_job(job)


class DeferredPumpOrchestrator:
    """Orchestrator proxy given to service helpers that would otherwise pump
    synchronously (planner/clarify run start). It submits a background job and
    exposes no blocking work to the HTTP request thread."""

    def __init__(
        self,
        request: Request,
        *,
        auth: Auth | None = None,
        owner_role: str | None = None,
        owner_task_id: str | None = None,
        real: Any = None,
    ) -> None:
        self.request = request
        self.auth = auth
        self.owner_role = owner_role
        self.owner_task_id = owner_task_id
        self.real = real
        self.job_ids: list[str] = []
        self.last_job: dict | None = None

    def pump(self, db_path: str, run_id: str, event: str,
             payload: dict | None = None) -> None:
        manager = manager_for(self.request)
        try:
            job = manager.submit(
                background_jobs.KIND_DISPATCH_PREPARE,
                {
                    "run_id": str(run_id),
                    "event": str(event or "wake"),
                    "db_path": db_path or self.request.app.state.db_path,
                    "body": payload or {},
                },
                timeout_seconds=config.BACKGROUND_JOB_TIMEOUT_SECONDS,
                owner_role=self.owner_role or (
                    self.auth.role if self.auth is not None and self.auth.role
                    else "human"),
                owner_task_id=self.owner_task_id,
            )
        except background_jobs.BackgroundJobError:
            return
        self.job_ids.append(job["id"])
        self.last_job = enrich_job(job)

    def __getattr__(self, name: str) -> Any:
        if self.real is not None:
            return getattr(self.real, name)
        raise AttributeError(name)


def _assert_visible(job: dict, auth: Auth) -> None:
    if auth.role == "human":
        return
    owner = job.get("owner_role")
    if owner and owner == auth.role:
        return
    raise HTTPException(
        status_code=403, detail="cannot access another owner's background job")


_SUBMITTABLE_KINDS = {
    background_jobs.KIND_ISSUE_TRACKER_TEST,
    background_jobs.KIND_ROLE_GENERATE,
    background_jobs.KIND_SANDBOX_SELF_CHECK,
    background_jobs.KIND_DISPATCH_PREPARE,
}


@router.post("/jobs", status_code=202)
def submit_job_route(
    body: dict,
    request: Request,
    response: Response,
    conn=Depends(get_db),
    auth: Auth = Depends(require_human),
):
    """Submit one of the public long-operation kinds and return a job handle.

    ``task.delete_cleanup`` is internal-only (captured from a task delete) and
    cannot be submitted directly with arbitrary paths.
    """
    body = body if isinstance(body, dict) else {}
    kind = str(body.get("kind") or "").strip()
    if kind not in _SUBMITTABLE_KINDS:
        raise HTTPException(
            status_code=422,
            detail=f"unsupported background job kind: {kind!r}")
    payload = body.get("payload")
    payload = dict(payload) if isinstance(payload, dict) else {}
    timeout = request_timeout_seconds(
        request, body,
        default=(config.UTILITY_TIMEOUT_SECONDS
                 if kind == background_jobs.KIND_ROLE_GENERATE
                 else config.ISSUE_TRACKER_TEST_TIMEOUT_SECONDS
                 if kind == background_jobs.KIND_ISSUE_TRACKER_TEST
                 else config.BACKGROUND_JOB_TIMEOUT_SECONDS))
    max_attempts = max(1, int(body.get("max_attempts") or 1))
    owner_task_id = None
    if kind == background_jobs.KIND_ISSUE_TRACKER_TEST:
        payload = {
            "server_url": payload.get("server_url"),
            "actor": auth.role or "human",
            "timeout": timeout,
        }
    elif kind == background_jobs.KIND_ROLE_GENERATE:
        slug = str(payload.get("slug") or body.get("slug") or "").strip()
        brief = str(payload.get("brief") or body.get("brief") or "").strip()
        if not slug:
            raise HTTPException(status_code=422, detail="slug is required")
        if not brief:
            raise HTTPException(status_code=422, detail="brief is required")
        if services.roles.get(conn, slug) is None:
            raise HTTPException(status_code=404, detail="role not found")
        payload = {"slug": slug, "brief": brief, "timeout": timeout}
    elif kind == background_jobs.KIND_SANDBOX_SELF_CHECK:
        payload = {
            "force": bool(payload.get("force")),
            "runtime_id": payload.get("runtime_id") or None,
            "actor": auth.role or "human",
        }
    elif kind == background_jobs.KIND_DISPATCH_PREPARE:
        run_id = str(payload.get("run_id") or "").strip()
        if not run_id:
            raise HTTPException(status_code=422, detail="run_id is required")
        row = conn.execute(
            "SELECT id, task_id FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="run not found")
        owner_task_id = row["task_id"]
        payload = {
            "run_id": run_id,
            "event": str(payload.get("event") or "wake"),
            "db_path": getattr(request.app.state, "db_path", None),
            "body": payload.get("body") if isinstance(payload.get("body"), dict) else {},
        }
    job = submit_job(
        request,
        kind=kind,
        payload=payload,
        auth=auth,
        owner_task_id=owner_task_id,
        timeout_seconds=timeout,
        max_attempts=max_attempts,
        idempotency_key=(
            body.get("idempotency_key")
            or request_idempotency_key(request, body)),
    )
    set_job_header(response, job)
    response.headers["Location"] = job["status_url"]
    return job


@router.get("/jobs")
def list_jobs(
    request: Request,
    kind: str | None = Query(default=None),
    status: str | None = Query(default=None),
    task_id: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    conn=Depends(get_db),
    auth: Auth = Depends(get_auth),
):
    manager = manager_for(request)
    owner_role = None
    if auth.role != "human":
        owner_role = auth.role
    jobs = manager.list_jobs(
        kind=kind, status=status, owner_role=owner_role,
        owner_task_id=task_id, limit=limit)
    return [enrich_job(job) for job in jobs]


@router.get("/jobs/{job_id}")
def get_job(job_id: str, request: Request,
            auth: Auth = Depends(get_auth)):
    manager = manager_for(request)
    job = manager.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    _assert_visible(job, auth)
    return enrich_job(job)


@router.post("/jobs/{job_id}/retry")
def retry_job(job_id: str, request: Request,
              auth: Auth = Depends(get_auth)):
    manager = manager_for(request)
    job = manager.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    _assert_visible(job, auth)
    try:
        retried = manager.retry(job_id)
    except background_jobs.JobStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except background_jobs.BackgroundJobError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return enrich_job(retried)
