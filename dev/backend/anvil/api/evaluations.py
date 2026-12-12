"""Human calibration annotations for role evaluations (REE-HUMAN, ticket 08).

Only an explicit human identity may annotate, the system evaluation row is
never updated, and the action is append-only. It creates no HumanTodo, enters
no review, and does not change task state.
"""
from __future__ import annotations

from fastapi import Depends, HTTPException

from .. import config
from ..api_models import ContractRouter, RoleEvaluationAnnotationOut
from ..deps import Auth, get_db, require_human
from ..services import role_evaluation

router = ContractRouter()


@router.post("/evaluations/{evaluation_id}/annotations", status_code=201,
             response_model=RoleEvaluationAnnotationOut)
def create_evaluation_annotation(evaluation_id: str, body: dict,
                                 conn=Depends(get_db),
                                 auth: Auth = Depends(require_human)):
    # REE-READ-6: ROLE_EVALUATION_UI is display-only (read-only surfaces) and
    # deliberately does not gate this write. Only ROLE_EVALUATION_HUMAN (plus
    # the require_human identity check) enables calibration.
    if not bool(getattr(config, "ROLE_EVALUATION_HUMAN", False)):
        raise HTTPException(
            status_code=404, detail="human calibration is disabled")
    try:
        return role_evaluation.annotate(
            conn, evaluation_id,
            kind=str(body.get("kind") or ""),
            score=body.get("score"),
            comment=body.get("comment"),
            rater=auth.role or "human",
            supersedes_id=body.get("supersedes_id"))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except role_evaluation.AnnotationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
