"""Finding-board response models."""
from __future__ import annotations

from pydantic import Field

from .base import ApiModel
from .tasks import DeliverableOut


class FindingExternalResultOut(ApiModel):
    submitted: list[dict] = Field(default_factory=list)
    failed: list[dict] = Field(default_factory=list)
    skipped: list[dict] = Field(default_factory=list)
    count: int | None = None


class FindingPocArtifactOut(ApiModel):
    job_id: str
    rel_path: str
    size_bytes: int = 0
    sha256: str | None = None
    removed_at: str | None = None
    created_at: str | None = None


class FindingPocJobOut(ApiModel):
    id: str
    status: str
    profile: str | None = None
    created_at: str | None = None
    finished_at: str | None = None
    artifacts: list[FindingPocArtifactOut] = Field(default_factory=list)


class FindingBatchItemOut(ApiModel):
    finding_id: str
    title: str = ""
    severity: str = ""
    risk_type: str = ""


class FindingBatchOut(ApiModel):
    """H6 batch preview/confirm result (non-gating findings only)."""

    task_id: str
    mode: str
    scope: str = "selection"
    batch_id: str | None = None
    preview_id: str | None = None
    count: int = 0
    confirmed: int = 0
    finding_ids: list[str] = Field(default_factory=list)
    gating_skipped: list[str] = Field(default_factory=list)
    skipped: list[dict] = Field(default_factory=list)
    sample: list[FindingBatchItemOut] = Field(default_factory=list)
    filters: dict = Field(default_factory=dict)


class FindingArtifactsOut(ApiModel):
    task_id: str
    finding_id: str
    count: int = 0
    deliverable_count: int = 0
    poc_artifact_count: int = 0
    deliverables: list[DeliverableOut] = Field(default_factory=list)
    poc_jobs: list[FindingPocJobOut] = Field(default_factory=list)
    # H2: resolved evidence entries attached to the finding (additive).
    evidence: list[dict] = Field(default_factory=list)
