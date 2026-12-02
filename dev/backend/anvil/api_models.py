"""Explicit response models for previously ``unknown`` API success responses.

Ticket #172 / spec #134 (P2-4). Before this module, most routes returned plain
``dict``/``list`` values, so ``openapi.json`` documented their success response
as ``{}`` and the generated TypeScript saw ``unknown``. This module gives those
responses named Pydantic models.

**Why ``ContractRouter`` instead of ``response_model``?** FastAPI's
``response_model`` *validates and filters* the returned payload, which would
change the wire format (dropping extra keys, injecting defaults). The public
contract for v1.70 is "only add". ``responses={code: {"model": ...}}`` documents
the schema and registers the component without touching runtime output, so the
payload stays byte-for-byte identical.

Field typing notes:

- Payloads are change signals and read models assembled from several services;
  models are therefore permissive (``extra="allow"``), but the documented
  fields are the ones consumers rely on.
- Primary identity/timestamp fields are marked required: every producer emits
  them. Everything conditional stays optional.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from .schemas import (
    FindingBoardOut,
    FindingOut,
    FindingSummaryOut,
    RoleOut,
    RunOut,
    SubagentRecordOut,
    TaskDispatchOut,
    TaskKnowledgeOut,
    WorkflowOut,
    WorkspaceKnowledgeOut,
)


class ApiModel(BaseModel):
    """Base for documented response models (extra keys are allowed)."""

    model_config = ConfigDict(extra="allow")


# ---- shared row models ----------------------------------------------------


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


class TaskKnowledgeReposOut(ApiModel):
    task_id: str
    locked: bool = False
    state: str | None = None
    repos: list[dict] = Field(default_factory=list)
    scope: dict | list | None = None


class ClarificationBriefOut(ApiModel):
    goal: str | None = None
    true_intent: str | None = None
    non_goals: list[str] | None = None
    constraints: list[str] | None = None
    acceptance: list[str] | None = None
    assumptions: list[str] | None = None
    open_questions: list[str] | None = None
    weight: str | None = None
    weight_rationale: str | None = None
    plan_shape: str | None = None
    plan_shape_rationale: str | None = None
    risks: list[str] | None = None
    basis_hash: str | None = None
    confirmed_at: str | None = None
    confirmed_by: str | None = None


class ClarificationStateOut(ApiModel):
    task_id: str
    status: str
    round: int = 0
    max_rounds: int | None = None
    brief: ClarificationBriefOut | None = None
    brief_version: int = 0
    ready: bool = False
    weight: str | None = None
    weight_source: str | None = None
    plan_shape: str | None = None
    stale_reason: str | None = None
    waiting_for_human: bool = False
    thinking: bool = False
    can_start: bool = False
    can_confirm: bool = False
    can_skip: bool = False
    can_edit: bool = False


class PlannerRunOut(ApiModel):
    """Union of the plan/dispatch/mention planner outcomes."""

    mode: str | None = None
    planner: str | None = None
    clarification: ClarificationStateOut | None = None
    run: RunOut | None = None
    draft_id: str | None = None
    draft_kind: str | None = None
    status: str | None = None
    task_id: str | None = None
    requested_assignees: list[str] | None = None
    message: str | None = None


class DeliverableOut(ApiModel):
    id: str
    kind: str
    ref: str | None = None
    title: str | None = None
    description: str | None = None
    source: str | None = None
    step_id: str | None = None
    step_title: str | None = None
    role: str | None = None
    openable: bool = False
    origin: str | None = None
    created_by: str | None = None
    created_at: str | None = None


class TaskDeliverablesOut(ApiModel):
    task_id: str
    count: int = 0
    items: list[DeliverableOut] = Field(default_factory=list)
    by_kind: dict[str, int] = Field(default_factory=dict)


class TaskStatusSummaryOut(ApiModel):
    task_id: str
    workflow: dict | None = None
    run_statuses: dict[str, dict] = Field(default_factory=dict)


class TaskDiffOut(ApiModel):
    files: list | None = None
    out_of_scope: list | None = None
    diff: str | None = None
    stat: str | None = None


class TaskConfigSnapshotOut(ApiModel):
    task_id: str | None = None
    snapshot: dict | None = None
    created_at: str | None = None


class ArchiveCompletedOut(ApiModel):
    archived: int = 0
    ids: list[str] = Field(default_factory=list)


# ---- inbox / action cards -------------------------------------------------


class InboxItemOut(ApiModel):
    id: str
    kind: str
    title: str | None = None
    detail: str | None = None
    task_id: str | None = None
    role_slug: str | None = None
    created_at: str | None = None


class InboxOut(ApiModel):
    count: int = 0
    items: list[InboxItemOut] = Field(default_factory=list)


class AgentInboxOut(ApiModel):
    task_id: str | None = None
    cycle_key: str | None = None
    cursor: int | str | None = None
    unread: int | None = None
    items: list[dict] = Field(default_factory=list)


class AgentInboxCommitOut(ApiModel):
    task_id: str | None = None
    cycle_key: str | None = None
    cursor: int | str | None = None


class ActionCardOut(ApiModel):
    id: str
    task_id: str | None = None
    role_slug: str | None = None
    kind: str | None = None
    status: str | None = None
    payload: dict | None = None
    reason: str | None = None
    decision_note: str | None = None
    created_at: str | None = None
    decided_at: str | None = None


# ---- findings -------------------------------------------------------------


class FindingExternalResultOut(ApiModel):
    submitted: list[dict] = Field(default_factory=list)
    failed: list[dict] = Field(default_factory=list)
    skipped: list[dict] = Field(default_factory=list)
    count: int | None = None


# ---- workflow -------------------------------------------------------------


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


# ---- memory / lessons / proposals ----------------------------------------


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
    repo: str = "shared"
    repo_id: str | None = None
    status: str = "pending"
    quality: dict | None = None
    ready: bool | None = None
    legacy: bool | None = None
    submission_errors: list[str] = Field(default_factory=list)
    completion: dict | None = None
    hit_count: int = 0
    last_hit_at: str | None = None
    created_at: str
    approved_at: str | None = None


# ---- knowledge library ----------------------------------------------------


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


# ---- workspaces -----------------------------------------------------------


class ChannelOut(ApiModel):
    id: str
    name: str
    repo: str | None = None
    description: str | None = None
    knowledge_repo: str | None = None
    member_count: int
    participant_count: int | None = None
    task_count: int
    created_at: str
    updated_at: str | None = None


class ParticipantOut(ApiModel):
    workspace_id: str
    role_slug: str
    joined_at: str


class MemberOut(ApiModel):
    workspace_id: str
    role_slug: str
    access: str
    joined_at: str | None = None


class WorkspaceTreeOut(ApiModel):
    id: str
    root: str | None = None
    files: list = Field(default_factory=list)
    status: list = Field(default_factory=list)


class WorkspaceDiffOut(ApiModel):
    id: str
    changes: list = Field(default_factory=list)


class WorkspaceMergeOut(ApiModel):
    workspace: str
    base_branch: str | None = None
    branch: str | None = None
    merged: bool | None = None
    message: str | None = None


class WorkspaceKnowledgeReviewOut(ApiModel):
    cards: list[WorkspaceKnowledgeOut] = Field(default_factory=list)


class HarvestOut(ApiModel):
    cards: list[WorkspaceKnowledgeOut] = Field(default_factory=list)
    created: int | None = None
    skipped: int | None = None


# ---- governance -----------------------------------------------------------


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


class TokenSummaryOut(TokenUsageOut):
    scope: str | None = None
    reset_at: str | None = None
    by_role: list[dict] = Field(default_factory=list)
    by_day: list[dict] = Field(default_factory=list)


class TokenResetOut(ApiModel):
    reset_at: str
    previous_reset_at: str | None = None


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


# ---- runs -----------------------------------------------------------------


class RunSandboxOut(ApiModel):
    run_id: str | None = None
    instance_id: str | None = None
    instance: dict | None = None
    backend: str | None = None
    profile: str | None = None
    network: str | None = None
    capabilities: dict = Field(default_factory=dict)
    peak: dict = Field(default_factory=dict)
    exit_reason: str | None = None


class RunTimelineEventOut(ApiModel):
    key: str
    ts: str | None = None
    kind: str | None = None
    role: str | None = None
    task_id: str | None = None
    run_id: str | None = None
    payload: dict = Field(default_factory=dict)


class RunLogOut(ApiModel):
    run_id: str
    exists: bool
    content: str = ""
    log_path: str | None = None
    truncated: bool | None = None


class RunResetOut(RunOut):
    reset: str
    backup: str | None = None


# ---- sandbox jobs ---------------------------------------------------------


class SandboxJobPhaseOut(ApiModel):
    job_id: str | None = None
    seq: int | None = None
    phase: str | None = None
    name: str | None = None
    cmd: str | None = None
    status: str | None = None
    exit_code: int | None = None
    signal: str | None = None
    timed_out: bool | None = None
    duration_ms: int | None = None
    started_at: str | None = None
    finished_at: str | None = None


class SandboxArtifactOut(ApiModel):
    job_id: str | None = None
    rel_path: str
    size_bytes: int | None = None
    sha256: str | None = None
    removed_at: str | None = None
    created_at: str | None = None


class SandboxJobOut(ApiModel):
    id: str
    kind: str = "poc"
    task_id: str | None = None
    finding_id: str | None = None
    role_slug: str | None = None
    created_by: str | None = None
    created_by_type: str | None = None
    tier: str | None = None
    profile: str | None = None
    spec: dict | None = None
    spec_hash: str | None = None
    status: str | None = None
    approval_status: str | None = None
    approved_by: str | None = None
    approved_at: str | None = None
    approval_note: str | None = None
    backend: str | None = None
    sandbox_instance_id: str | None = None
    native_job_id: str | None = None
    timeout_seconds: int | None = None
    started_at: str | None = None
    finished_at: str | None = None
    exit_code: int | None = None
    signal: str | None = None
    failure_reason: str | None = None
    evidence: dict | None = None
    check_result: dict | None = None
    log_dir: str | None = None
    artifact_dir: str | None = None
    phases: list[SandboxJobPhaseOut] = Field(default_factory=list)
    artifacts: list[SandboxArtifactOut] = Field(default_factory=list)
    created_at: str | None = None
    updated_at: str | None = None


class JobLogOut(ApiModel):
    job_id: str
    exists: bool = False
    truncated: bool | None = None
    content: str = ""


class SandboxCapabilitiesOut(ApiModel):
    backend: str | None = None
    platform: str | None = None
    write_scope: bool | None = None
    read_deny: bool | None = None
    resource_caps: bool | None = None
    process_tree: bool | None = None
    network_none: bool | None = None
    disposable_fs: bool | None = None
    mount_isolation: bool | None = None
    artifact_export: bool | None = None
    detail: str | None = None


class SandboxStatusOut(ApiModel):
    mode: str | None = None
    enabled: bool | None = None
    standard: dict | None = None
    strict: dict | None = None
    substrates: dict = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    runtime_capabilities: dict | None = None
    counts: dict[str, int] = Field(default_factory=dict)


class SandboxSelfCheckOut(ApiModel):
    ok: bool
    checks: dict = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class SandboxProvisionOut(ApiModel):
    ok: bool | None = None
    distro: str | None = None
    returncode: int | None = None
    log: str | None = None


# ---- roles ----------------------------------------------------------------


class RoleHomeTreeOut(ApiModel):
    slug: str
    home_path: str | None = None
    files: list[str] = Field(default_factory=list)


class RoleHomeFileOut(ApiModel):
    slug: str
    path: str
    content: str


class RoleHomeHistoryOut(ApiModel):
    slug: str
    path: str | None = None
    commits: list[str] = Field(default_factory=list)


class RoleVersionOut(ApiModel):
    version: int
    display_name: str | None = None
    source: str | None = None
    kind: str | None = None
    status: str | None = None
    created_at: str | None = None
    content_hash: str | None = None
    note: str | None = None


class RoleVersionPageOut(ApiModel):
    items: list[RoleVersionOut] = Field(default_factory=list)
    total: int | None = None
    limit: int | None = None
    offset: int | None = None


class RoleMetricsOut(ApiModel):
    role: str
    runs: int = 0
    runs_by_status: dict[str, int] = Field(default_factory=dict)
    tasks_total: int = 0
    tasks_done: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    today_total_tokens: int = 0


class RoleToolsOut(ApiModel):
    preset: str | None = None
    max_tool_tokens: int | None = None
    allowlist: list[dict] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    mcp: list[str] = Field(default_factory=list)
    updated_at: str | None = None


class RoleCatalogOut(ApiModel):
    skills: list[str] = Field(default_factory=list)
    mcp: list[str] = Field(default_factory=list)


class RoleProfileOut(ApiModel):
    system_prompt: str = ""
    responsibilities: list[str] = Field(default_factory=list)


class RoleGenerateOut(ApiModel):
    working_mode: str | None = None
    skill_description: str | None = None
    system_prompt: str | None = None
    responsibilities: list[str] | None = None


class RoleEffectiveConfigOut(ApiModel):
    role: str | None = None
    runtime: dict | None = None
    workspace: dict | None = None
    tools: dict | None = None
    projection: dict | None = None
    effective: dict | None = None


class ToolEstimateOut(ApiModel):
    estimate: int = 0


class RoleSubagentsOut(ApiModel):
    items: list[SubagentRecordOut] = Field(default_factory=list)


# ---- runtimes -------------------------------------------------------------


class DefaultRuntimeOut(ApiModel):
    id: str | None = None
    runtime: dict | None = None


class RuntimeDefinitionOut(ApiModel):
    id: str
    yaml: str
    source: str | None = None
    builtin: bool = False


class RuntimeHealthOut(ApiModel):
    id: str
    ok: bool | None = None
    status: str | None = None
    detail: str | None = None
    log: str | None = None


class RuntimeCapabilitiesOut(ApiModel):
    id: str
    capabilities: dict = Field(default_factory=dict)


class RuntimeCatalogOut(ApiModel):
    runtime: str
    skills: list[dict] = Field(default_factory=list)
    mcp_servers: list[dict] = Field(default_factory=list)


# ---- runtime proposals ----------------------------------------------------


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


# ---- board ----------------------------------------------------------------


class BoardTemplateOut(ApiModel):
    name: str
    steps: list[str]


class BoardDraftOut(ApiModel):
    id: str
    workspace_id: str | None = None
    goal: str | None = None
    tree: dict | None = None
    tree_json: str | None = None
    status: str | None = None
    kind: str | None = None
    created_by: str | None = None
    source_task: str | None = None
    created_at: str | None = None
    decided_at: str | None = None
    role_suggestion_blockers: list | None = None


class BoardParticipantsOut(ApiModel):
    roles: list[str] = Field(default_factory=list)
    participants: list[str] = Field(default_factory=list)
    add: list[str]
    missing: list[str]
    invalid: list[str] = Field(default_factory=list)
    uncovered: list[str] = Field(default_factory=list)


class BoardApproveOut(ApiModel):
    landed: list = Field(default_factory=list)
    replans: list = Field(default_factory=list)
    warnings: list = Field(default_factory=list)
    participants_added: list | None = None
    role_suggestions: dict | None = None


class BoardRejectOut(ApiModel):
    draft: BoardDraftOut | None = None
    replan: dict | None = None
    blocked: dict | list | None = None


# ---- workflow templates ---------------------------------------------------


class TemplateIssueOut(ApiModel):
    severity: str
    code: str | None = None
    message: str
    step_id: str | None = None
    role: str | None = None


class TemplateVersionOut(ApiModel):
    version: int
    state: str | None = None
    revision: int | None = None
    created_at: str | None = None
    published_at: str | None = None
    definition: dict | None = None
    layout: dict | None = None
    validation: list[TemplateIssueOut] | None = None
    change_note: str | None = None


class WorkflowTemplateOut(ApiModel):
    id: str
    name: str
    description: str | None = None
    tags: list[str] = Field(default_factory=list)
    use_mode: str | None = None
    status: str | None = None
    source_kind: str | None = None
    source_ref: dict | None = None
    draft_version: int | None = None
    published_version: int | None = None
    created_by: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    has_draft: bool | None = None
    has_published: bool | None = None
    usage_count: int | None = None
    active_workflow_count: int | None = None
    active_seed_count: int | None = None
    draft: TemplateVersionOut | None = None
    published: TemplateVersionOut | None = None
    versions: list[TemplateVersionOut] = Field(default_factory=list)


class TemplateImportSourcesOut(ApiModel):
    workflows: list[dict] = Field(default_factory=list)
    drafts: list[dict] = Field(default_factory=list)
    sops: list[BoardTemplateOut] = Field(default_factory=list)


class TemplateValidateOut(ApiModel):
    issues: list[TemplateIssueOut] = Field(default_factory=list)


class TemplateApplyPreviewOut(ApiModel):
    template: dict | None = None
    task: dict | None = None
    issues: list[TemplateIssueOut] = Field(default_factory=list)
    definition: dict | None = None
    role_mapping: dict[str, str] = Field(default_factory=dict)
    task_roles: list[str] = Field(default_factory=list)
    uncovered_assignees: list[str] = Field(default_factory=list)
    conflicts: dict | None = None


class TemplateApplyOut(ApiModel):
    workflow: WorkflowOut | None = None
    applied: bool | None = None
    template_id: str | None = None
    version: int | None = None
    task_id: str | None = None
    participants_added: list | None = None
    uncovered_assignees: list | None = None


# ---- reminders ------------------------------------------------------------


class ReminderOut(ApiModel):
    id: str
    role_slug: str
    kind: str
    cron_expr: str | None = None
    fire_at: str | None = None
    when_condition: str | None = None
    prompt: str | None = None
    status: str
    next_fire_at: str | None = None
    created_at: str


# ---- tooling --------------------------------------------------------------


class SkillOut(ApiModel):
    id: str
    name: str
    description: str | None = None
    content: str | None = None
    runtime: str | None = None
    created_at: str | None = None
    updated_at: str


class SkillVersionOut(ApiModel):
    version: int
    created_at: str | None = None
    chars: int | None = None


class SkillCompatOut(ApiModel):
    skill: str | None = None
    runtime: str | None = None
    compatible: str | list[str] | None = None


class McpServerOut(ApiModel):
    id: str
    name: str
    transport: str | None = None
    command: str | None = None
    args: list | None = None
    env: dict = Field(default_factory=dict)
    url: str | None = None
    description: str | None = None
    runtime: str | None = None
    enabled: bool | None = None
    tools: list | None = None
    created_at: str | None = None
    updated_at: str | None = None


class McpTestOut(ApiModel):
    ok: bool | None = None
    server: str | None = None
    tools: list | None = None
    message: str | None = None
    elapsed_ms: int | None = None


class McpToolsOut(ApiModel):
    server: str
    tools: list[dict] = Field(default_factory=list)


class ToolImportOut(ApiModel):
    imported: list | None = None
    updated: list | None = None
    skipped: list | None = None
    count: int | None = None
    runtime: str | None = None


class ToolPresetOut(ApiModel):
    presets: dict | list | None = None


class IssueTrackerSettingsOut(ApiModel):
    server_url: str = ""
    configured: bool = False
    source_prefix: str
    field_max_chars: int


class IssueTrackerTestOut(ApiModel):
    ok: bool = False
    endpoint: str | None = None
    status: int | None = None
    latency_ms: int | None = None
    elapsed_ms: int | None = None
    error_type: str | None = None
    message: str | None = None
    body: dict | None = None


# ---- events / ledger ------------------------------------------------------


class EventsStatsOut(ApiModel):
    subscribers: int = 0
    queue_depth: int = 0
    capacity: int = 0
    dropped: int = 0
    coalesced: int = 0
    published: int = 0


class EventLedgerRowOut(ApiModel):
    id: int | str
    task_id: str | None = None
    workflow_id: str | None = None
    event_type: str | None = None
    payload: dict | None = None
    created_at: str | None = None


# ---- RSI / role space -----------------------------------------------------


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


class RoleVersionSummaryOut(ApiModel):
    slug: str | None = None
    total: int | None = None
    by_kind: dict | None = None
    by_status: dict | None = None
    latest: dict | None = None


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


# ---- response registry ----------------------------------------------------

# Values are either a Pydantic model / generic (documented JSON success
# response) or a dict with ``content`` / ``response_class`` overrides for
# non-JSON responses (files, streams).
RESPONSE_MODELS: dict[str, object] = {}


def _register(module: str, mapping: dict[str, object]) -> None:
    for name, resp in mapping.items():
        RESPONSE_MODELS[f"anvil.api.{module}.{name}"] = resp


_register("runtimes", {
    "get_default_runtime": DefaultRuntimeOut,
    "set_default_runtime": DefaultRuntimeOut,
    "get_runtime_definition": RuntimeDefinitionOut,
    "health_runtime": RuntimeHealthOut,
    "runtime_capabilities": RuntimeCapabilitiesOut,
    "runtime_catalog": RuntimeCatalogOut,
})

_register("roles", {
    "role_subagents": list[SubagentRecordOut],
    "reset_role_session": RoleSessionResetOut,
    "role_home": RoleHomeTreeOut,
    "role_home_file": RoleHomeFileOut,
    "role_home_history": RoleHomeHistoryOut,
    "role_versions": list[RoleVersionOut],
    "rollback_role": RoleOut,
    "message_role": RunOut,
    "role_metrics": RoleMetricsOut,
    "role_tools": RoleToolsOut,
    "update_role_tools": RoleToolsOut,
    "effective_config": RoleEffectiveConfigOut,
    "role_catalog": RoleCatalogOut,
    "update_role_catalog": RoleToolsOut,
    "role_profile": RoleProfileOut,
    "update_role_profile": RoleProfileOut,
    "generate_role": RoleGenerateOut,
    "estimate_tools": ToolEstimateOut,
})

# Task routes are split by resource/action (#189); keys follow endpoint modules.
_register("tasks.crud", {
    "task_status_summary": list[TaskStatusSummaryOut],
    "assign_existing_roles": PlannerRunOut,
})
_register("tasks.deliverables", {
    "get_task_deliverables": TaskDeliverablesOut,
    "create_task_deliverable": DeliverableOut,
    "update_task_deliverable": DeliverableOut,
    "get_task_deliverable_file": {
        "content": {"application/octet-stream": {
            "schema": {"type": "string", "format": "binary"}}},
        "response_class": "Response",
    },
})
_register("tasks.knowledge", {
    "explain_task_knowledge": dict,
    "approve_task_knowledge": TaskKnowledgeOut,
    "promote_task_knowledge": KnowledgeCardOut,
})
_register("tasks.timeline", {
    "task_activities": list[ActivityOut],
    "task_diff": TaskDiffOut,
    "task_config_snapshot": TaskConfigSnapshotOut,
    "task_bids": list[dict],
})
_register("tasks.lifecycle", {
    "archive_completed_tasks": ArchiveCompletedOut,
})
_register("tasks.knowledge_repos", {
    "get_task_knowledge_repos": TaskKnowledgeReposOut,
    "reauto_task_knowledge_repos": TaskKnowledgeReposOut,
    "accept_suggested_repo": TaskKnowledgeReposOut,
    "dismiss_suggested_repo": TaskKnowledgeReposOut,
})
_register("tasks.planning", {
    "plan_task": PlannerRunOut,
    "dispatch_task": PlannerRunOut,
})
_register("tasks.clarification", {
    "get_clarification": ClarificationStateOut,
    "start_clarification": PlannerRunOut,
    "save_clarification_draft": ClarificationStateOut,
    "confirm_clarification": PlannerRunOut,
    "skip_clarification": PlannerRunOut,
    "edit_clarification_brief": ClarificationStateOut,
    "preview_workspace_brief": ClarificationBriefOut,
    "import_workspace_brief": ClarificationStateOut,
    "clarification_versions": list[dict],
})
_register("tasks.dispatches", {
    "create_dispatch": TaskDispatchOut,
})

_register("findings", {
    "complete_finding_board": FindingBoardOut,
    "reopen_finding_board": FindingBoardOut,
    "external_submit_findings": FindingExternalResultOut,
    "external_submit_finding": FindingOut,
    "set_reviewers": FindingSummaryOut,
    "enable_issue_board": FindingSummaryOut,
    "remove_reviewer": FindingSummaryOut,
})

_register("inbox", {"get_inbox": InboxOut})
_register("agent_inbox", {
    "check_inbox": AgentInboxOut,
    "commit_inbox": AgentInboxCommitOut,
})
_register("actions", {
    "create_action": ActionCardOut,
    "list_actions": list[ActionCardOut],
    "approve_action": ActionCardOut,
    "reject_action": ActionCardOut,
})

_register("workflow", {
    "get_check_ledger": CheckLedgerReportOut,
    "get_check_ledger_rows": list[CheckLedgerRowOut],
    "get_dossier": DossierOut,
    "rebuild_dossier": DossierOut,
    "get_task_dossier": DossierOut,
    "download_replay_log": {
        "content": {"text/plain": {"schema": {"type": "string"}}},
        "response_class": "Response",
    },
    "reserve_paths": ReservationsOut,
    "release_reservations": ReleasedReservationsOut,
    "restart_workflow": WorkflowOut,
    "preview_workflow_revision": dict,
    "create_workflow_revision": BoardDraftOut,
    "get_packet": StepPacketOut,
    "refresh_packet": PacketRefreshOut,
    "submit_step": WorkflowOut,
    "decide_step": WorkflowOut,
    "escalate_step": WorkflowOut,
    "replan_step": WorkflowOut,
    "plan_step": WorkflowOut,
    "review_step": WorkflowOut,
    "retry_step": WorkflowOut,
})

_register("memory", {
    "get_me": MeOut,
    "reset_my_session": SessionResetOut,
    "append_memory": MemoryAppendOut,
    "get_principles": PrinciplesOut,
    "put_principles": dict,
    "compact_memory": MemoryCompactOut,
    "search_memory": list[dict],
    "write_note": NoteOut,
    "search_knowledge": KnowledgeSearchOut,
    "knowledge_index": KnowledgeIndexOut,
    "reindex_knowledge": KnowledgeReindexOut,
    "get_knowledge": NoteOut,
    "fill_role_knowledge": NoteOut,
    "request_role_knowledge_completion": CompletionRequestOut,
    "reindex_all": ReindexAllOut,
    "write_instruction": InstructionOut,
    "list_proposals": list[ProposalOut],
    "create_proposal": ProposalOut,
    "approve_proposal": ProposalOut,
    "reject_proposal": ProposalOut,
    "list_lessons": list[LessonOut],
    "propose_lesson": LessonOut,
    "list_pending_lessons": list[LessonOut],
    "get_lesson": LessonOut,
    "update_lesson": LessonOut,
    "request_lesson_completion": CompletionRequestOut,
    "fill_lesson": LessonOut,
    "approve_lesson": LessonOut,
    "reject_lesson": LessonOut,
})

_register("knowledge_repos", {
    "knowledge_quality_summary": KnowledgeQualitySummaryOut,
    "knowledge_library_stats": KnowledgeLibraryStatsOut,
    "card_template": CardTemplateOut,
    "card_validate": CardValidateOut,
    "repo_stats": RepoStatsOut,
    "repo_refresh": RepoRefreshOut,
    "repo_suggest": RepoSuggestOut,
    "repo_list": RepoCatalogOut,
    "topic_repo_list": TopicReposOut,
    "repo_card_queue": RepoCardsOut,
    "repo_create": TopicRepoOut,
    "repo_rename": TopicRepoOut,
    "repo_merge": TopicRepoOut,
    "repo_lock": TopicRepoOut,
    "repo_cards": list[KnowledgeCardOut],
    "repo_card_create": KnowledgeCardOut,
    "repo_card_approve": KnowledgeCardOut,
    "repo_card_update": KnowledgeCardOut,
    "repo_card_reject": KnowledgeCardOut,
    "repo_card_feedback": dict,
    "knowledge_review_candidates": ReviewCandidatesOut,
    "repo_card_review": ReviewActionOut,
    "repo_card_clean": CleanPreviewOut,
    "repo_card_to_channel": CardTransferOut,
    "repo_card_to_shared": CardTransferOut,
    "repo_profile": RepoProfileOut,
})

_register("workspaces", {
    "create_workspace": ChannelOut,
    "list_workspaces": list[ChannelOut],
    "get_workspace": ChannelOut,
    "update_workspace": ChannelOut,
    "list_participants": list[ParticipantOut],
    "add_participant": list[ParticipantOut],
    "review_workspace_knowledge": WorkspaceKnowledgeReviewOut,
    "approve_workspace_knowledge": WorkspaceKnowledgeOut,
    "reject_workspace_knowledge": WorkspaceKnowledgeOut,
    "resolve_workspace_knowledge_conflicts": WorkspaceKnowledgeOut,
    "harvest_workspace_knowledge": HarvestOut,
    "list_members": list[MemberOut],
    "add_member": list[MemberOut],
    "update_member": list[MemberOut],
    "workspace_tree": WorkspaceTreeOut,
    "workspace_diff": WorkspaceDiffOut,
    "merge_workspace": WorkspaceMergeOut,
})

_register("governance", {
    "control_tick": TickOut,
    "get_freeze": FreezeOut,
    "set_freeze": FreezeOut,
    "freeze_all": FreezeOut,
    "resume_all": FreezeOut,
    "get_budget": BudgetOut,
    "update_budget": BudgetOut,
    "token_summary": TokenSummaryOut,
    "reset_tokens": TokenResetOut,
    "list_work_items": WorkItemsOut,
    "list_audit": list[AuditRowOut],
})

_register("feature_flags", {
    "list_feature_flags": FeatureFlagsOut,
    "update_feature_flag": FeatureFlagOut,
    "reset_feature_flag": FeatureFlagOut,
})

_register("runs", {
    "start_run": RunOut,
    "run_sandbox": RunSandboxOut,
    "run_timeline": list[RunTimelineEventOut],
    "run_log": RunLogOut,
    "run_snapshot": dict,
    "restart_run": RunResetOut,
    "session_reset": RunResetOut,
    "full_reset": RunResetOut,
})

_register("sandbox", {
    "sandbox_status": SandboxStatusOut,
    "sandbox_self_check": SandboxSelfCheckOut,
    "sandbox_provision": SandboxProvisionOut,
})

_register("poc_jobs", {
    "create_poc_job": SandboxJobOut,
    "list_poc_jobs": list[SandboxJobOut],
    "get_poc_job": SandboxJobOut,
    "get_poc_job_log": JobLogOut,
    "get_poc_job_evidence": dict,
    "list_poc_job_artifacts": list[SandboxArtifactOut],
    "download_poc_job_artifact": {
        "content": {"application/octet-stream": {
            "schema": {"type": "string", "format": "binary"}}},
        "response_class": "Response",
    },
    "cancel_poc_job": SandboxJobOut,
    "approve_poc_job": SandboxJobOut,
    "reject_poc_job": SandboxJobOut,
})

_register("check_jobs", {
    "create_check_job": SandboxJobOut,
    "list_check_jobs": list[SandboxJobOut],
    "get_check_job": SandboxJobOut,
    "get_check_job_log": JobLogOut,
    "get_check_job_evidence": dict,
    "get_check_job_result": dict,
    "list_check_job_artifacts": list[SandboxArtifactOut],
    "download_check_job_artifact": {
        "content": {"application/octet-stream": {
            "schema": {"type": "string", "format": "binary"}}},
        "response_class": "Response",
    },
    "cancel_check_job": SandboxJobOut,
    "approve_check_job": SandboxJobOut,
    "reject_check_job": SandboxJobOut,
})

_register("rsi", {
    "list_candidates": RsiCandidatesOut,
    "approve_candidate": RsiApproveOut,
    "reject_candidate": RsiCandidateOut,
    "set_role_rsi": RoleRsiOut,
    "ensure_baseline": RoleBaselineOut,
    "switch_version": RoleSwitchOut,
    "version_diff": RoleVersionDiffOut,
    "restore_config": RoleRestoreConfigOut,
    "version_performance": RolePerformanceOut,
    "observations": RsiObservationsOut,
    "trigger": RsiTriggerOut,
    "get_working_set": RoleWorkingSetOut,
    "versions_summary": RoleVersionSummaryOut,
    "versions_duplicates": RoleVersionDuplicatesOut,
    "dedupe_config_versions": RoleDedupeOut,
    "versions_purge": RolePurgeOut,
    "export_version": {
        "content": {"application/zip": {
            "schema": {"type": "string", "format": "binary"}}},
        "response_class": "Response",
    },
    "import_preview": RoleImportPreviewOut,
    "import_role": RoleImportOut,
    "suite_status": SuiteStatusOut,
    "add_suite_item": SuiteItemOut,
    "freeze_suite": SuiteFreezeOut,
    "enqueue_evaluation": EvaluationEnqueueOut,
    "list_evaluations": EvaluationsOut,
    "get_evaluation": EvaluationOut,
    "retro": RetroOut,
})

_register("runtime_proposals", {
    "list_proposals": RuntimeProposalsOut,
    "create_proposal": RuntimeProposalOut,
    "get_proposal": RuntimeProposalOut,
    "add_evidence": RuntimeProposalOut,
    "transition": RuntimeProposalOut,
    "get_markdown": RuntimeProposalMarkdownOut,
    "export": RuntimeProposalExportOut,
})

_register("board", {
    "list_templates": list[BoardTemplateOut],
    "decompose": BoardDraftOut,
    "list_drafts": list[BoardDraftOut],
    "create_draft": BoardDraftOut,
    "get_draft": BoardDraftOut,
    "update_draft": BoardDraftOut,
    "draft_participants": BoardParticipantsOut,
    "approve_drafts": BoardApproveOut,
    "reject_draft": BoardRejectOut,
})

_register("templates", {
    "list_templates": list[WorkflowTemplateOut],
    "import_sources": TemplateImportSourcesOut,
    "import_template": WorkflowTemplateOut,
    "create_template": WorkflowTemplateOut,
    "get_template": WorkflowTemplateOut,
    "save_draft": WorkflowTemplateOut,
    "validate_template": TemplateValidateOut,
    "publish": WorkflowTemplateOut,
    "archive": WorkflowTemplateOut,
    "duplicate": WorkflowTemplateOut,
    "versions": list[TemplateVersionOut],
    "get_version": TemplateVersionOut,
    "rollback": WorkflowTemplateOut,
    "preview_apply": TemplateApplyPreviewOut,
    "apply_template": TemplateApplyOut,
    "set_plan_seed": dict,
})

_register("reminders", {
    "list_reminders": list[ReminderOut],
    "add_reminder": ReminderOut,
    "update_reminder": ReminderOut,
    "fire_now": RunOut,
})

_register("tooling", {
    "list_skills": list[SkillOut],
    "create_skill": SkillOut,
    "get_skill": SkillOut,
    "update_skill": SkillOut,
    "skill_versions": list[SkillVersionOut],
    "skill_compat": SkillCompatOut,
    "list_mcp_servers": list[McpServerOut],
    "create_mcp_server": McpServerOut,
    "get_mcp_server": McpServerOut,
    "update_mcp_server": McpServerOut,
    "test_mcp_server": McpTestOut,
    "mcp_server_tools": McpToolsOut,
    "import_skills": ToolImportOut,
    "import_mcp": ToolImportOut,
    "list_tool_presets": ToolPresetOut,
    "get_issue_tracker": IssueTrackerSettingsOut,
    "save_issue_tracker": IssueTrackerSettingsOut,
    "test_issue_tracker": IssueTrackerTestOut,
})

_register("events", {
    "events_stats": EventsStatsOut,
    "events": {
        "content": {"text/event-stream": {"schema": {"type": "string"}}},
        "response_class": "Response",
    },
})
_register("event_log", {
    "task_events": list[EventLedgerRowOut],
    "event_log": list[EventLedgerRowOut],
})


def _resolve_response_class(name: str):
    from fastapi import Response

    return {"Response": Response}[name]


class ContractRouter(APIRouter):
    """APIRouter that attaches documented response models without filtering.

    The schema is registered under the route's success status code (200 unless
    ``status_code`` is set). Routes that already use ``response_model`` are not
    in the registry, so their behaviour is untouched.
    """

    def add_api_route(self, path, endpoint, **kwargs):  # type: ignore[override]
        spec = RESPONSE_MODELS.get(
            f"{endpoint.__module__}.{endpoint.__name__}")
        if spec is not None:
            status_code = kwargs.get("status_code") or 200
            responses = dict(kwargs.get("responses") or {})
            entry = dict(responses.get(status_code) or {})
            if isinstance(spec, dict):
                if spec.get("response_class"):
                    kwargs["response_class"] = _resolve_response_class(
                        str(spec["response_class"]))
                if spec.get("content"):
                    entry["content"] = spec["content"]
            else:
                entry.setdefault("model", spec)
            responses[status_code] = entry
            kwargs["responses"] = responses
        return super().add_api_route(path, endpoint, **kwargs)
