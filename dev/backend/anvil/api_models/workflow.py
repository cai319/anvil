"""Workflow, packet and check-ledger response models."""
from __future__ import annotations

from typing import Any

from pydantic import Field

from .base import ApiModel
from .shared import DecisionOut, GatePacketOut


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
