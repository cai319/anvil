"""RSI, evaluation-suite and role-version response models."""
from __future__ import annotations

from pydantic import Field

from .base import ApiModel


class RsiCandidateOut(ApiModel):
    id: str
    role_slug: str | None = None
    kind: str | None = None
    status: str | None = None
    content_md: str | None = None
    portrait_refs: list | None = None
    diagnosis_ref: str | None = None
    predicted_effect: dict | None = None
    decision_note: str | None = None
    created_at: str | None = None
    decided_at: str | None = None


class RsiCandidatesOut(ApiModel):
    items: list[RsiCandidateOut] = Field(default_factory=list)


class RsiApproveOut(ApiModel):
    candidate_id: str
    version: int | None = None


class RoleRsiOut(ApiModel):
    slug: str
    rsi: dict = Field(default_factory=dict)


class RoleBaselineOut(ApiModel):
    slug: str | None = None
    version: int | None = None
    created: bool | None = None
    changed: bool | None = None


class RoleSwitchOut(ApiModel):
    slug: str | None = None
    version: int | None = None
    previous_version: int | None = None
    switched: bool | None = None
    charter_restored: bool | None = None


class RoleVersionDiffOut(ApiModel):
    slug: str | None = None
    from_version: int | None = None
    to_version: int | None = None
    changes: list | dict | None = None
    charter_changed: bool | None = None
    blocking: list | None = None


class RoleRestoreConfigOut(ApiModel):
    slug: str | None = None
    version: int | None = None
    dry_run: bool | None = None
    restored: dict | None = None
    changed: list | None = None


class RolePerformanceOut(ApiModel):
    slug: str | None = None
    version: int | None = None
    runs: int | None = None
    success_rate: float | None = None
    metrics: dict | None = None


class RsiCycleOut(ApiModel):
    cycle_id: str | None = None
    started_at: str | None = None
    run_id: str | None = None
    run_status: str | None = None
    failure_class: str | None = None
    preempted_at: str | None = None
    ingested_at: str | None = None
    outcome: str | None = None
    knowledge_cards: int | None = None
    candidates: int | None = None
    recovered_from_status: str | None = None
    errors: list | None = None


class RsiStatusOut(ApiModel):
    role: str
    enabled: bool | None = None
    role_enabled: bool | None = None
    health: str | None = None
    counts: dict = Field(default_factory=dict)
    latest_ingest: dict | None = None
    last_error: dict | None = None
    active_reflection: dict | None = None
    last_deferred: dict | None = None
    cycles: list[RsiCycleOut] = Field(default_factory=list)
    observations: dict = Field(default_factory=dict)
    performance: dict = Field(default_factory=dict)
    evaluation: dict = Field(default_factory=dict)
    next_due: dict = Field(default_factory=dict)


class RsiBackfillOut(ApiModel):
    items: list[dict] = Field(default_factory=list)


class RsiObservationsOut(ApiModel):
    items: list[dict] = Field(default_factory=list)
    count: int = 0


class RsiTriggerOut(ApiModel):
    due: bool | None = None
    reasons: list | None = None
    observations: int | None = None
    cooldown_until: str | None = None


class RoleWorkingSetOut(ApiModel):
    slug: str | None = None
    hash: str | None = None
    files: list | None = None
    size_bytes: int | None = None


class RolePublishPointerOut(ApiModel):
    version: int | None = None
    manifest_digest: str | None = None
    published_at: str | None = None
    published_by: str | None = None


class RolePublishOut(ApiModel):
    role: str | None = None
    version: int | None = None
    manifest_digest: str | None = None
    previous_version: int | None = None
    created: bool | None = None
    published_at: str | None = None
    published_by: str | None = None


class RolePublishStatusOut(ApiModel):
    role: str | None = None
    active_evolution: int | None = None
    published: RolePublishPointerOut | None = None
    draft: dict | None = None


class RoleVersionSummaryOut(ApiModel):
    slug: str | None = None
    role: str | None = None
    total: int | None = None
    by_kind: dict | None = None
    by_status: dict | None = None
    latest: dict | None = None
    active_evolution: int | None = None
    published: RolePublishPointerOut | None = None
    draft: dict | None = None
    counts: dict | None = None


class RoleVersionDuplicatesOut(ApiModel):
    slug: str | None = None
    groups: list | None = None


class RoleDedupeOut(ApiModel):
    slug: str | None = None
    dry_run: bool | None = None
    deleted: list | None = None
    kept: list | None = None
    skipped: list | None = None


class RolePurgeOut(ApiModel):
    slug: str | None = None
    dry_run: bool | None = None
    purged: list | None = None
    blocked: list | None = None


class RoleGcOut(ApiModel):
    role: str | None = None
    dry_run: bool | None = None
    retention_days: int | None = None
    limit: int | None = None
    deleted: list | None = None
    skipped: list | None = None
    counts: dict | None = None
    truncated: bool | None = None
    retained_unpinned: dict | None = None


class RoleImportPreviewOut(ApiModel):
    slug: str | None = None
    display_name: str | None = None
    version: int | None = None
    conflicts: list | None = None
    charter_change: bool | None = None
    files: list | None = None


class RoleImportOut(ApiModel):
    slug: str | None = None
    created: bool | None = None
    mode: str | None = None
    version: int | None = None


class SuiteStatusOut(ApiModel):
    suites: list[dict] = Field(default_factory=list)


class SuiteItemOut(ApiModel):
    suite_id: str
    item_id: str


class SuiteFreezeOut(ApiModel):
    suite_id: str
    digest: str


class EvaluationEnqueueOut(ApiModel):
    run_id: str
    status: str | None = None
    candidate_version: int | None = None
    baseline_version: int | None = None


class EvaluationsOut(ApiModel):
    items: list[dict] = Field(default_factory=list)


class EvaluationOut(ApiModel):
    id: str
    role_slug: str | None = None
    suite_id: str | None = None
    status: str | None = None
    candidate_version: int | None = None
    baseline_version: int | None = None
    result: dict | None = None
    created_at: str | None = None
    finished_at: str | None = None


class RetroOut(ApiModel):
    event_id: str | None = None
    role: str | None = None
    task_id: str | None = None
