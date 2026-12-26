"""Task-scoped quality review endpoints. The acting identity comes from auth."""
from typing import Literal

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from ..api_models import ContractRouter
from ..deps import Auth, get_auth, get_db
from ..services import quality_reviews as reviews
from ..util import ConflictError
from . import access, events

router = ContractRouter()
Mode = Literal["delegated", "specialist", "independent"]
Action = Literal["authorize", "respond", "endorse", "return", "reopen", "assign", "transfer", "cancel", "withdraw"]


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=180)
    scope: str = Field(min_length=1, max_length=2000)
    mode: Mode
    owner_role: str = Field(min_length=1, max_length=100)
    peer_roles: list[str] = Field(default_factory=list, max_length=100)
    publisher_role: str | None = Field(default=None, max_length=100)
    finding_id: str | None = Field(default=None, min_length=1, max_length=100)


class ReviewAction(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    version: int = Field(ge=1)
    action: Action
    note: str = Field(min_length=1, max_length=4000)
    role: str | None = Field(default=None, max_length=100)


class ReviewEvent(BaseModel):
    actor: str
    action: str
    note: str
    at: str
    assigned_to: str | None


class QualityReview(BaseModel):
    id: str
    task_id: str
    title: str
    scope: str
    mode: Mode
    owner_role: str
    peer_roles: list[str]
    publisher_role: str | None
    finding_id: str | None
    created_by: str
    status: Literal["scheduled", "proposed", "pending", "reviewing", "unassigned", "resolved", "cancelled"]
    assignee: str | None
    version: int
    actions: list[Action]
    history: list[ReviewEvent]


class QualityReviewList(BaseModel):
    items: list[QualityReview]
    roles: list[str]


def _invoke(conn, tid, auth, operation, *args):
    access.assert_task_read(conn, auth, tid)
    try:
        result = operation(conn, tid, *args)
    except (ConflictError, LookupError, PermissionError, ValueError) as exc:
        code = {ConflictError: 409, LookupError: 404, PermissionError: 403}.get(type(exc), 422)
        raise HTTPException(code, detail=str(exc)) from exc
    if operation != reviews.list_reviews:
        events.publish_task(conn, {"id": tid, "kind": "quality_review", "review_id": result["id"]})
    return result


@router.get("/tasks/{tid}/quality-reviews", response_model=QualityReviewList)
def list_quality_reviews(tid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    return _invoke(conn, tid, auth, reviews.list_reviews, auth.role or "human")


@router.post("/tasks/{tid}/quality-reviews", response_model=QualityReview)
def create_quality_review(tid: str, body: ReviewRequest, conn=Depends(get_db),
                          auth: Auth = Depends(get_auth)):
    return _invoke(conn, tid, auth, reviews.create, auth.role or "human", body.model_dump())


@router.post("/tasks/{tid}/quality-reviews/{rid}/actions", response_model=QualityReview)
def act_on_quality_review(tid: str, rid: str, body: ReviewAction, conn=Depends(get_db),
                          auth: Auth = Depends(get_auth)):
    return _invoke(conn, tid, auth, reviews.act, rid, auth.role or "human", body.action,
                   body.version, body.note, body.role)
