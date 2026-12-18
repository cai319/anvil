"""Thin HTTP adapter helpers for invoking use-case services (#486)."""
from __future__ import annotations

from typing import Any

from fastapi import Request, Response

from ..deps import Auth
from ..services.use_cases.principal import Principal
from ..services.use_cases.runtime import RuntimeHooks
from . import events
from . import jobs as jobs_api


def principal_of(auth: Auth | None) -> Principal:
    if auth is None:
        return Principal(role=None)
    return Principal.from_auth(auth)


def request_meta(request: Request) -> dict[str, Any]:
    """Client features recorded on human HITL audit rows."""
    return {
        "client": request.client.host if request.client else None,
        "user_agent": request.headers.get("user-agent"),
        "referer": request.headers.get("referer"),
        "origin": request.headers.get("origin"),
    }


def runtime_hooks(request: Request | None, *, auth: Auth | None = None,
                  response: Response | None = None,
                  defer_pump: bool = False) -> RuntimeHooks:
    """Bind adapter-owned runtime effects (SSE publish, pump, job header)."""
    if request is None:
        return RuntimeHooks()
    real = getattr(request.app.state, "orchestrator", None)
    orchestrator = real
    if defer_pump and real is not None:
        if getattr(request.app.state, "background_jobs", None) is not None:
            orchestrator = jobs_api.DeferredPumpOrchestrator(
                request, auth=auth,
                owner_role=(auth.role if auth else None),
                owner_task_id=(auth.task_id if auth else None),
                real=real)
    return RuntimeHooks(
        db_path=getattr(request.app.state, "db_path", None),
        orchestrator=orchestrator,
        publish_task=events.publish_task,
        on_job=(lambda job: jobs_api.set_job_header(response, job))
        if response is not None else None,
        dispatch_pump_job=(
            lambda run_id, event, owner_task_id: jobs_api.dispatch_pump_job(
                request, run_id=run_id, event=event, auth=auth,
                owner_task_id=owner_task_id or None)
        ) if orchestrator is not None else None,
        deferred=defer_pump,
    )
