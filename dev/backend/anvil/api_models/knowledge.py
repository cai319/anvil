"""Knowledge library, repo and card response models."""
from __future__ import annotations

from pydantic import Field

from .base import ApiModel


class KnowledgeQualitySummaryOut(ApiModel):
    score: float | None = None
    counts: dict | None = None
    dimensions: dict | None = None
    blocking: list | None = None
    warnings: list | None = None
    checked_at: str | None = None


class KnowledgeLibraryStatsOut(ApiModel):
    totals: dict | None = None
    workspaces: list[dict] = Field(default_factory=list)
    by_kind: dict | None = None
    by_status: dict | None = None


class CardTemplateOut(ApiModel):
    kind: str | None = None
    fields: dict | None = None
    required: list | None = None
    body_md: str | None = None


class CardValidateOut(ApiModel):
    ok: bool | None = None
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    completeness: dict | None = None
    quality: dict | None = None


class RepoStatsOut(ApiModel):
    repos: int | None = None
    bindings: int | None = None
    themes: int | None = None
    by_repo: list[dict] | None = None


class RepoRefreshOut(ApiModel):
    ok: bool = True


class RepoSuggestOut(ApiModel):
    suggestions: list[dict] = Field(default_factory=list)
    repo: str | None = None
    workspace_id: str | None = None


class RepoProfileOut(ApiModel):
    repo: str | None = None
    display_name: str | None = None
    description: str | None = None
    status: str | None = None
    samples: dict | None = None


class RepoCatalogOut(ApiModel):
    repos: list[RepoProfileOut] = Field(default_factory=list)
    generated_at: str | None = None
    stats: dict | None = None


class TopicRepoOut(ApiModel):
    id: str
    repo: str | None = None
    display_name: str | None = None
    description: str | None = None
    status: str | None = None
    locked: bool | None = None
    card_count: int | None = None
    pending_count: int | None = None
    bound_task_count: int | None = None
    created_at: str | None = None
    updated_at: str | None = None


class TopicReposOut(ApiModel):
    repos: list[TopicRepoOut] = Field(default_factory=list)


class KnowledgeCardOut(ApiModel):
    id: str
    repo: str | None = None
    repo_id: str | None = None
    kind: str | None = None
    title: str | None = None
    tldr: str | None = None
    body_md: str | None = None
    fields: dict | None = None
    tags: list | None = None
    authority: str | None = None
    status: str | None = None
    source_task_id: str | None = None
    source_step_id: str | None = None
    source_role: str | None = None
    source_event: str | None = None
    confidence: float | None = None
    created_by: str | None = None
    origin: str | None = None
    version: int | None = None
    completeness: dict | None = None
    quality: dict | None = None
    quality_score: float | None = None
    quality_checked_at: str | None = None
    content_hash: str | None = None
    supersedes_id: str | None = None
    review_at: str | None = None
    expires_at: str | None = None
    approved_at: str | None = None
    approved_by: str | None = None
    last_hit_at: str | None = None
    hit_count: int | None = None
    conflicts: list | None = None
    created_at: str | None = None
    updated_at: str | None = None


class RepoCardsOut(ApiModel):
    cards: list[KnowledgeCardOut] = Field(default_factory=list)


class ReviewCandidatesOut(ApiModel):
    cards: list[KnowledgeCardOut] = Field(default_factory=list)


class ReviewActionOut(ApiModel):
    card: KnowledgeCardOut | None = None
    action: str | None = None
    status: str | None = None


class CleanPreviewOut(ApiModel):
    card: KnowledgeCardOut | None = None
    dry_run: bool | None = None
    cleaned: dict | None = None
    changed: bool | None = None
    quality: dict | None = None


class CardTransferOut(ApiModel):
    card: KnowledgeCardOut | None = None
    workspace_id: str | None = None
    target: str | None = None
    status: str | None = None
