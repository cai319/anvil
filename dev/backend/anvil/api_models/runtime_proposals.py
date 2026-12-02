"""Runtime proposal response models."""
from __future__ import annotations

from .base import ApiModel


class RuntimeProposalOut(ApiModel):
    id: str
    component_type: str
    component_key: str
    runtime_id: str | None = None
    title: str
    severity: str
    status: str
    origin: str | None = None
    origin_role: str | None = None
    summary: str
    root_cause_hypothesis: str | None = None
    proposed_change_md: str | None = None
    verification_md: str | None = None
    risk_md: str | None = None
    phase: str | None = None
    evidence: dict | None = None
    evidence_count: int | None = None
    markdown_path: str | None = None
    export_path: str | None = None
    decision_note: str | None = None
    decided_by: str | None = None
    decided_at: str | None = None
    applied_ref: str | None = None
    verified_at: str | None = None
    created_at: str
    updated_at: str


class RuntimeProposalsOut(ApiModel):
    items: list[RuntimeProposalOut]


class RuntimeProposalMarkdownOut(ApiModel):
    id: str
    content: str


class RuntimeProposalExportOut(ApiModel):
    id: str
    path: str
