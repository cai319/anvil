"""PlanningFeedback read/ack endpoints (#391, thin adapters #486)."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ..api_models.context_fit import (
    PlanningFeedbackListOut, PlanningFeedbackOut,
)
from ..deps import Auth, get_auth, get_db
from ..services.use_cases import feedback as feedback_use_cases
from .use_case_adapter import principal_of

router = APIRouter()


class PlanningFeedbackStatusIn(BaseModel):
    status: str


@router.get("/tasks/{task_id}/planning-feedback",
            response_model=PlanningFeedbackListOut)
def list_task_planning_feedback(task_id: str, limit: int = 10,
                                conn=Depends(get_db),
                                auth: Auth = Depends(get_auth)):
    return feedback_use_cases.list_open(conn, task_id, limit=limit)


@router.post("/planning-feedback/{anomaly_id}/status",
             response_model=PlanningFeedbackOut)
def update_planning_feedback_status(anomaly_id: int, body: PlanningFeedbackStatusIn,
                                    conn=Depends(get_db),
                                    auth: Auth = Depends(get_auth)):
    return feedback_use_cases.update_status(
        conn, anomaly_id, body.status,
        actor=(principal_of(auth).role if auth else None) or "human")
