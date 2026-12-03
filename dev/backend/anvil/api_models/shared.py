"""Response models shared by more than one domain."""
from __future__ import annotations

from .base import ApiModel


class ActivityOut(ApiModel):
    id: int | str
    task_id: str | None = None
    run_id: str | None = None
    role_slug: str | None = None
    kind: str | None = None
    content: str | dict | list | None = None
    created_at: str | None = None


class DecisionOut(ApiModel):
    id: str
    workflow_id: str | None = None
    step_id: str | None = None
    decision: str | None = None
    actor: str | None = None
    note: str | None = None
    reasons: list | None = None
    rework_targets: list | None = None
    verdicts: list | None = None
    created_at: str | None = None


class GatePacketOut(ApiModel):
    id: str
    workflow_id: str | None = None
    step_id: str | None = None
    revision: int | None = None
    status: str | None = None
    authority: str | None = None
    question: str | None = None
    options: list | None = None
    acceptance: list | None = None
    evidence: list | None = None
    upstream: list | None = None
    risks: list | None = None
    recommendation: dict | None = None
    plan_review: dict | None = None
    artifact: dict | None = None
    created_at: str | None = None
