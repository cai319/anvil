"""Context-fit and PlanningFeedback response models (#391)."""
from __future__ import annotations

from pydantic import Field

from .base import ApiModel


class PlanningFeedbackOut(ApiModel):
    """One advisory planning anomaly; fields mirror ``context_fit_anomalies``."""

    id: int
    task_id: str | None = None
    workflow_id: str | None = None
    step_id: str | None = None
    slice_id: str | None = None
    role_slug: str | None = None
    cause: str | None = None
    confidence: float = 0.0
    pattern_key: str | None = None
    severity: str | None = None
    trigger: str | None = None
    evidence: dict = Field(default_factory=dict)
    reasoning: str | None = None
    recommendation: str | None = None
    status: str | None = None
    created_at: str | None = None
    updated_at: str | None = None


class PlanningFeedbackListOut(ApiModel):
    count: int
    items: list[PlanningFeedbackOut]


class ContextFitMetricsOut(ApiModel):
    """Aggregated context-fit observations; each section is free-form."""

    remediations: dict = Field(default_factory=dict)
    success: dict = Field(default_factory=dict)
    escalations: dict = Field(default_factory=dict)
    cost: dict = Field(default_factory=dict)
    recurrence: dict = Field(default_factory=dict)
    planning_feedback: dict = Field(default_factory=dict)
    evidence_remediation: dict = Field(default_factory=dict)
    resolution: dict = Field(default_factory=dict)


class ContextFitReplayOut(ApiModel):
    """Read-only replay of one historical classification."""

    run_id: str
    cause: str
    confidence: float
    level: str
    reason: str
    mode: str
    evidence: dict = Field(default_factory=dict)


__all__ = [
    "ContextFitMetricsOut",
    "ContextFitReplayOut",
    "PlanningFeedbackListOut",
    "PlanningFeedbackOut",
]
