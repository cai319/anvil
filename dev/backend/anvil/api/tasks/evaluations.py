"""Read-only role execution evaluation for a task (REE-READ, ticket 03)."""
from __future__ import annotations

from fastapi import Depends, HTTPException

from ... import services
from ...api_models import TaskEvaluationsOut
from ...deps import Auth, get_auth, get_db
from .. import access
from ._core import router


@router.get("/{tid}/evaluations", response_model=TaskEvaluationsOut)
def get_task_evaluations(tid: str, conn=Depends(get_db),
                         auth: Auth = Depends(get_auth)):
    """System execution evaluations per role; human or task role self."""
    access.assert_task_read(conn, auth, tid)
    if services.tasks.get(conn, tid) is None:
        raise HTTPException(status_code=404, detail="task not found")
    from ...services import role_evaluation
    # REE-READ-4 / invariant 12: only the human gets per-task human calibration
    # (comment, rater, human score). Agent tokens see system scores only.
    terminated = role_evaluation.task_terminated(conn, tid)
    evaluations = ([] if terminated else role_evaluation.for_task(
        conn, tid, include_human=not access.is_agent(auth)))
    return {
        "task_id": tid,
        "enabled": role_evaluation.enabled(),
        "eligible": not terminated,
        "count": len(evaluations),
        "evaluations": evaluations,
    }
