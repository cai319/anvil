"""Memory, notes, lessons, proposals and session response models."""
from __future__ import annotations

from typing import Any

from pydantic import Field

from .base import ApiModel


class TokenUsageOut(ApiModel):
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    today_total_tokens: int = 0
    cache_read_tokens: int | None = None
    cache_creation_tokens: int | None = None


class SessionWindowOut(ApiModel):
    context_tokens: int = 0
    queue_len: int = 0
    current_run_id: str | None = None
    current_task_id: str | None = None
    model_id: str | None = None
    served_model_id: str | None = None
    model_pool: list | None = None
    context_window_floor: int | None = None
    active_context_window: int | None = None
    context_window: int | None = None
    context_fit: bool | None = None
    context_safe_fit: bool | None = None
    model_pool_windows: list | None = None
    cic_threshold_tokens: int | None = None
    hard_limit_tokens: int | None = None
    payload_chars: int | None = None
    payload_limit_chars: int | None = None
    hint_tokens: int | None = None
    hint_ratio: float | None = None


class MeOut(ApiModel):
    role_slug: str
    profile: dict = Field(default_factory=dict)
    concurrency_quota: dict = Field(default_factory=dict)
    token_usage: TokenUsageOut
    session: SessionWindowOut


class RoleSessionResetOut(ApiModel):
    slug: str
    reset: str


class SessionResetOut(ApiModel):
    role: str
    task_id: str | None = None
    run_id: str | None = None
    reset: bool = True
    cic: bool = True
    rewoken: bool | None = None
    context_tokens: int | None = None


class MemoryAppendOut(ApiModel):
    role_slug: str | None = None
    status: str | None = None
    accepted: bool | None = None
    candidate_id: str | None = None
    note_id: str | None = None
    message: str | None = None


class PrinciplesOut(ApiModel):
    role: str
    content: str


class MemoryCompactOut(ApiModel):
    role: str | None = None
    dry_run: bool | None = None
    principles: str | None = None
    cards: list | None = None
    written: list | None = None
    kept: list | None = None


class MemorySearchOut(ApiModel):
    items: list[dict] = Field(default_factory=list)
    results: list[dict] | None = None
    count: int | None = None


class NoteOut(ApiModel):
    id: str
    role_slug: str | None = None
    task_id: str | None = None
    cycle_key: str | None = None
    kind: str | None = None
    title: str | None = None
    tldr: str | None = None
    content: str | None = None
    fields: dict | None = None
    tags: list | None = None
    status: str | None = None
    created_at: str | None = None
    updated_at: str | None = None


class KnowledgeSearchOut(ApiModel):
    role_slug: str | None = None
    task_id: str | None = None
    query: str | None = None
    count: int = 0
    results: list[dict] = Field(default_factory=list)


class KnowledgeIndexOut(ApiModel):
    role_slug: str | None = None
    task_id: str | None = None
    count: int | None = None
    by_kind: dict | None = None
    items: list[dict] | None = None


class KnowledgeReindexOut(ApiModel):
    role_slug: str | None = None
    scanned: int | None = None
    indexed: int | None = None
    pruned: int | None = None
    errors: list | None = None


class KnowledgeCompletionOut(ApiModel):
    active: bool | None = None
    status: str | None = None
    target_type: str | None = None
    target_id: str | None = None
    role_slug: str | None = None


class CompletionRequestOut(ApiModel):
    status: str
    role: str | None = None
    task_id: str | None = None
    run_id: str | None = None
    wake_request_id: str | None = None
    queued: bool | None = None
    completion: KnowledgeCompletionOut | None = None


class ReindexAllOut(ApiModel):
    roles: list[dict] = Field(default_factory=list)


class InstructionOut(ApiModel):
    role: str | None = None
    content: str | None = None
    written: bool | None = None


class ProposalOut(ApiModel):
    id: str
    role_slug: str
    field: str
    current: Any = None
    proposed: Any = None
    rationale: str | None = None
    risk: str | None = None
    status: str
    created_at: str
    decided_at: str | None = None


class LessonOut(ApiModel):
    id: str
    title: str = ""
    tldr: str = ""
    content: str = ""
    fields: dict = Field(default_factory=dict)
    tags: list = Field(default_factory=list)
    source_task: str | None = None
    source_role: str | None = None
    source_repo: str | None = None
    repo: str = "shared"
    repo_id: str | None = None
    status: str = "pending"
    lifecycle: str = "active"
    lifecycle_reason: str | None = None
    superseded_by: str | None = None
    archived_at: str | None = None
    quality: dict | None = None
    ready: bool | None = None
    legacy: bool | None = None
    submission_errors: list[str] = Field(default_factory=list)
    completion: dict | None = None
    hit_count: int = 0
    last_hit_at: str | None = None
    recall_count: int = 0
    last_recall_at: str | None = None
    created_at: str
    approved_at: str | None = None


class LessonConsolidationClusterOut(ApiModel):
    """One planned consolidation cluster in the dry-run report (#326/#327)."""

    cluster_id: str = ""
    candidate_id: str | None = None
    action: str
    score: float = 0.0
    candidate_ids: list[str] = Field(default_factory=list)
    supersede_ids: list[str] = Field(default_factory=list)
    retire_ids: list[str] = Field(default_factory=list)
    merged_fields: dict = Field(default_factory=dict)
    auto_approve: bool = False
    reason: str = ""


class LessonConsolidationRepoOut(ApiModel):
    repo: str
    clusters: list[LessonConsolidationClusterOut] = Field(default_factory=list)


class LessonConsolidationDryRunOut(ApiModel):
    dry_run: bool = True
    mode: str
    planned_mode: str = "enforce"
    limit: int = 0
    scanned: int = 0
    writes: int = 0
    repos: list[LessonConsolidationRepoOut] = Field(default_factory=list)
    totals: dict = Field(default_factory=dict)


class LessonConsolidationApplyOut(ApiModel):
    mode: str
    scanned: int = 0
    applied: int = 0
    audited: int = 0
    errors: int = 0
    actions: dict = Field(default_factory=dict)
    repos: list[str] = Field(default_factory=list)
    cursor: dict = Field(default_factory=dict)


class LessonUndoSupersedeOut(ApiModel):
    canonical_id: str
    restored_ids: list[str] = Field(default_factory=list)
    canonical_rolled_back: bool = False
    repos: list[str] = Field(default_factory=list)


class LessonConsolidationReviewOut(ApiModel):
    """Result of a human merge/keep-separate verdict."""

    cluster_id: str
    resolved: bool = False
    verdict: str = ""
    state: str = ""
    submission_id: str | None = None
    canonical_id: str | None = None
    merged_from: list[str] = Field(default_factory=list)
    repos: list[str] = Field(default_factory=list)


class LessonHealthRepoOut(ApiModel):
    repo: str
    active: int = 0
    archived: int = 0
    superseded: int = 0
    ready: int = 0
    over_threshold: bool = False


class LessonHealthOut(ApiModel):
    soft_cap: int
    repos: list[LessonHealthRepoOut] = Field(default_factory=list)
