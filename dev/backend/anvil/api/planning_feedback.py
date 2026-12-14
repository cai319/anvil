"""PlanningFeedback read/ack endpoints (#391).

Advisory only: these endpoints expose and label anomalies; they never mutate
a workflow, Slice, Step, acceptance item or HITL gate.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..deps import Auth, get_auth, get_db
from ..services import context_fit_metrics, planning_feedback

router = APIRouter()


@router.get("/tasks/{task_id}/planning-feedback")
def list_task_planning_feedback(task_id: str, limit: int = 10,
                                conn=Depends(get_db),
                                auth: Auth = Depends(get_auth)):
    items = planning_feedback.list_open(conn, task_id=task_id, limit=limit)
    return {"count": len(items), "items": items}


class PlanningFeedbackStatusIn(BaseModel):
    status: str


@router.post("/planning-feedback/{anomaly_id}/status")
def update_planning_feedback_status(anomaly_id: int,
                                    body: PlanningFeedbackStatusIn,
                                    conn=Depends(get_db),
                                    auth: Auth = Depends(get_auth)):
    try:
        item = planning_feedback.acknowledge(
            conn, anomaly_id, body.status, actor=auth.role or "human")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if item is None:
        raise HTTPException(status_code=404, detail="planning feedback not found")
    conn.commit()
    return item


@router.get("/context-fit/metrics")
def context_fit_metrics_summary(task_id: str | None = None,
                                conn=Depends(get_db),
                                auth: Auth = Depends(get_auth)):
    return context_fit_metrics.summary(conn, task_id=task_id)


@router.get("/context-fit/replay/{run_id}")
def context_fit_replay(run_id: str, conn=Depends(get_db),
                       auth: Auth = Depends(get_auth)):
    result = context_fit_metrics.replay(conn, run_id=run_id)
    if result is None:
        raise HTTPException(status_code=404, detail="run not found")
    return result
