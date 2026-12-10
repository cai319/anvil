"""Governance, budget, freeze, audit and feature-flag models."""
from __future__ import annotations

from pydantic import Field

from .base import ApiModel
from .memory import TokenUsageOut


class TickOut(ApiModel):
    released_claims: list | int | None = None
    reclaimed: list | None = None
    frozen: bool | None = None
    dispatch: dict | None = None
    starved: list | None = None


class FreezeOut(ApiModel):
    frozen: bool


class BudgetOut(ApiModel):
    role: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    today_total_tokens: int = 0
    max_parallel_system: int | None = None
    max_parallel_runtime: int | None = None
    daily_token_budget: int | None = None


class DispatchDecisionOut(ApiModel):
    """#303: current dispatch decision + circuit state for a (task, role)."""

    outcome: str
    reason: str
    scope: str | None = None
    task_id: str | None = None
    role: str | None = None
    runtime_id: str | None = None
    backoff_until: str | None = None
    evidence: dict = Field(default_factory=dict)
    circuit: dict = Field(default_factory=dict)
    observed_at: str
    shadow: bool = True
    enforced: bool = False
    override_applied: bool = False


class TokenSummaryOut(TokenUsageOut):
    scope: str | None = None
    reset_at: str | None = None
    by_role: list[dict] = Field(default_factory=list)
    by_day: list[dict] = Field(default_factory=list)


class TokenResetOut(ApiModel):
    reset_at: str
    previous_reset_at: str | None = None


class HitlMetricsOut(ApiModel):
    """H11 read model: SLA/health metrics, noise report and open L3 ops."""

    metrics: dict = Field(default_factory=dict)
    noise: dict = Field(default_factory=dict)
    l3_ops: list[dict] = Field(default_factory=list)


class WorkItemOut(ApiModel):
    id: str
    kind: str
    pending: bool = False
    role_slug: str | None = None
    task_id: str | None = None
    title: str | None = None
    detail: str | None = None
    created_at: str | None = None
    payload: dict | None = None


class WorkItemsOut(ApiModel):
    items: list[WorkItemOut] = Field(default_factory=list)
    counts: dict[str, int] = Field(default_factory=dict)


class AuditRowOut(ApiModel):
    id: int | str
    role_slug: str | None = None
    task_id: str | None = None
    action: str | None = None
    payload: dict | None = None
    created_at: str | None = None


class FeatureFlagOut(ApiModel):
    key: str
    title: str
    summary: str
    description: str
    category: str
    config_attr: str
    value: bool
    default: bool
    overridden: bool
    updated_at: str | None = None


class FeatureFlagsOut(ApiModel):
    flags: list[FeatureFlagOut]
