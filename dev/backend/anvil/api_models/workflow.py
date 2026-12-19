"""Workflow, packet and check-ledger response models."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from .base import ApiModel
from .shared import DecisionOut, GatePacketOut


class AutoRemediationOut(ApiModel):
    """#509: structured automatic remediation state returned by retry APIs."""

    status: str | None = None
    handled: bool | None = None
    remediation_id: str | None = None
    target_slice_ids: list[str] = Field(default_factory=list)
    target_slice: str | None = None
    strategy: str | None = None
    strategy_level: int | None = None
    round: int = 0
    next_at: str | None = None
    in_progress: bool = False
    scheduled: bool = False
    disabled: bool = False
    enabled: bool | None = None
    rebuilt: bool = False
    reason: str | None = None


class RetryActionOut(ApiModel):
    """#509: result of a step retry / resume-and-retry action."""

    requested: bool = True
    retried: bool = False
    status: str | None = None
    workflow_id: str | None = None
    step_id: str | None = None
    reason: str | None = None
    auto_remediation: AutoRemediationOut | None = None


class CheckLedgerRatioOut(ApiModel):
    count: int = 0
    total: int | None = None
    qualified: int | None = None
    ratio: float | None = None


class CheckLedgerReportOut(ApiModel):
    workflow_id: str
    task_id: str | None = None
    definitions: dict | None = None
    n_total: int = 0
    n_qualified: int = 0
    valid_red: CheckLedgerRatioOut | None = None
    harness_error_red: CheckLedgerRatioOut | None = None
    mechanizable: dict | None = None
    false_pass: dict | None = None
    human_rework: dict | None = None


class CheckLedgerRowOut(ApiModel):
    id: int | str
    workflow_id: str | None = None
    task_id: str | None = None
    record_type: str | None = None
    check_id: str | None = None
    classification: str | None = None
    payload: dict | None = None
    created_at: str | None = None


class DossierOut(ApiModel):
    workflow: dict
    metrics: dict | None = None
    steps: list[dict] = Field(default_factory=list)
    packets: list[dict] = Field(default_factory=list)
    digest: str | None = None


class ReservationsOut(ApiModel):
    paths: list | dict | None = None


class ReleasedReservationsOut(ApiModel):
    released: int = 0


class StepPacketOut(ApiModel):
    step: dict
    packet: GatePacketOut | None = None
    decisions: list[DecisionOut] = Field(default_factory=list)
    can_decide: dict[str, Any] = Field(default_factory=dict)


class PacketRefreshOut(ApiModel):
    packet: GatePacketOut | None = None
    decisions: list[DecisionOut] = Field(default_factory=list)


class DispatchPlanOut(ApiModel):
    """#478 read-only dispatch plan / explain response (extra fields kept)."""

    workflow_id: str | None = None
    task_id: str | None = None
    workflow_status: str | None = None
    mode: str | None = None
    generated_at: str | None = None
    pending: list[dict[str, Any]] = Field(default_factory=list)
    dispatches: list[dict[str, Any]] = Field(default_factory=list)
    blocked: list[dict[str, Any]] = Field(default_factory=list)
    actions: list[dict[str, Any]] = Field(default_factory=list)
    deferred: list[dict[str, Any]] = Field(default_factory=list)
    resources: dict[str, Any] = Field(default_factory=dict)
    summary: dict[str, Any] = Field(default_factory=dict)
    note: str | None = None


class ReworkPacketsOut(ApiModel):
    """#481 structured ReworkPackets for one workflow."""

    workflow_id: str
    packets: list[dict[str, Any]] = Field(default_factory=list)


class SplitPlanContextOut(ApiModel):
    """#473 approved Loop Body Logical Steps for Split Planners/UI."""

    workflow_id: str
    task_id: str | None = None
    loops: list[dict[str, Any]] = Field(default_factory=list)
    limits: dict[str, Any] = Field(default_factory=dict)


class CycleSplitPlanOut(ApiModel):
    """#473 one Cycle Split Plan row with optional cycles/materials."""

    plan_id: str | None = None
    workflow_id: str | None = None
    loop_item_id: str | None = None
    producer_slice_id: str | None = None
    plan_hash: str | None = None
    state: str | None = None
    plan_json: Any = None
    created_by: str | None = None
    created_at: str | None = None
    validated_at: str | None = None
    published_at: str | None = None
    rejection_reason: str | None = None
    cycles: list[dict[str, Any]] = Field(default_factory=list)
    materials: list[dict[str, Any]] = Field(default_factory=list)


class CycleSplitPlansOut(ApiModel):
    """#473 list of Cycle Split Plans for one workflow."""

    workflow_id: str
    plans: list[CycleSplitPlanOut] = Field(default_factory=list)


class CycleSlicesOut(ApiModel):
    """Canonical Loop Slices instantiated into one Cycle."""

    workflow_id: str
    cycle_id: str
    slices: list[dict[str, Any]] = Field(default_factory=list)


class InstantiateCycleSlicesOut(ApiModel):
    """#473 instantiate response."""

    created: list[dict[str, Any]] = Field(default_factory=list)


class WorkflowBlockedPredecessorOut(BaseModel):
    """#497: queued Slice and the predecessor chain blocking it.

    ``direct_*`` is the readiness predecessor (same Lane or failed
    dependency); ``failed_*`` is the upstream failed/retrying Slice that
    ultimately holds the Lane.
    """

    slice_id: str
    logical_step_id: str | None = None
    reason: str
    direct_slice_id: str | None = None
    direct_cycle_key: str | None = None
    direct_logical_step_id: str | None = None
    direct_status: str | None = None
    failed_slice_id: str | None = None
    failed_cycle_key: str | None = None
    failed_logical_step_id: str | None = None
    failed_status: str | None = None
    failed_failure_reason: str | None = None
    failed_next_retry_at: str | None = None
    failed_retrying: bool = False
