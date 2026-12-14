"""Context-fit observability endpoints (#391/#403).

Read-only metrics and replay: they describe why a Slice failed to fit and what
the ladder did. They never mutate a Run, Step, session, acceptance item or
HITL gate.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from ..api_models.context_fit import ContextFitMetricsOut, ContextFitReplayOut
from ..deps import Auth, get_auth, get_db
from ..services import context_fit_metrics

router = APIRouter()


@router.get("/context-fit/metrics", response_model=ContextFitMetricsOut)
def context_fit_metrics_summary(task_id: str | None = None,
                                conn=Depends(get_db),
                                auth: Auth = Depends(get_auth)):
    return context_fit_metrics.summary(conn, task_id=task_id)


@router.get("/context-fit/replay/{run_id}",
            response_model=ContextFitReplayOut)
def context_fit_replay(run_id: str, conn=Depends(get_db),
                       auth: Auth = Depends(get_auth)):
    result = context_fit_metrics.replay(conn, run_id=run_id)
    if result is None:
        raise HTTPException(status_code=404, detail="run not found")
    return result
