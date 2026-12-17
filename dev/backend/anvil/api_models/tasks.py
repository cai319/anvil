"""Task, planning and clarification response models."""
from __future__ import annotations

from typing import Any

from pydantic import Field

from .base import ApiModel
from ..schemas import RunOut


class TaskKnowledgeReposOut(ApiModel):
    task_id: str
    locked: bool = False
    state: str | None = None
    repos: list[dict] = Field(default_factory=list)
    scope: dict | list | None = None


class ClarificationQuestionOptionOut(ApiModel):
    key: str
    text: str


class ClarificationFoldedIntoOut(ApiModel):
    """Structured ``folded_into`` target (brief content field + optional locator)."""

    field: str
    index: int | None = None
    quote: str | None = None
    note: str | None = None


class ClarificationQuestionEvidenceOut(ApiModel):
    """Audit evidence retained when a question is resolved."""

    kind: str
    question_id: str | None = None
    answer: str | None = None
    free_text: str | None = None
    unlinked: bool | None = None
    accepted_recommendation: bool | None = None
    source_activity_id: int | None = None
    created_at: str | None = None
    version: int | None = None
    brief_version_kind: str | None = None
    actor: str | None = None


class ClarificationQuestionRecordOut(ApiModel):
    """Server-owned question lifecycle record (BriefSession)."""

    id: str
    task_id: str | None = None
    text: str = ""
    raw_text: str | None = None
    dimension: str | None = None
    options: list[ClarificationQuestionOptionOut] = Field(default_factory=list)
    recommend: str | None = None
    why: str | None = None
    status: str = "open"
    blocking: bool = False
    proposed_by: str = "cindy"
    decided_by: str | None = None
    decided_at: str | None = None
    folded_into: str | ClarificationFoldedIntoOut | None = None
    evidence: list[ClarificationQuestionEvidenceOut] = Field(
        default_factory=list)
    source: str | None = None
    question_id: str | None = None
    round_id: str | None = None
    ordinal: int = 0
    created_at: str | None = None
    updated_at: str | None = None


class ClarificationQuestionsOut(ApiModel):
    blocking: list[ClarificationQuestionRecordOut] = Field(default_factory=list)
    open: list[ClarificationQuestionRecordOut] = Field(default_factory=list)
    accepted: list[ClarificationQuestionRecordOut] = Field(default_factory=list)
    resolved: list[ClarificationQuestionRecordOut] = Field(default_factory=list)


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
    question_decisions: list[ClarificationQuestionRecordOut] | None = None


class ClarificationRecommendedMetricsOut(ApiModel):
    questions: int = 0
    answered: int = 0
    accepted: int = 0
    declined: int = 0
    acceptance_rate: float | None = None


class ClarificationBriefRoundChangesOut(ApiModel):
    round: int = 0
    fields: list[str] = Field(default_factory=list)
    count: int = 0


class ClarificationMetricsOut(ApiModel):
    """Explainable task-level counts; deliberately no composite score."""

    task_id: str | None = None
    rounds: int = 0
    recorded_rounds: int = 0
    questions_by_dimension: dict[str, int] = Field(default_factory=dict)
    answered: int = 0
    unanswered: int = 0
    unlinked: int = 0
    recommended: ClarificationRecommendedMetricsOut = Field(
        default_factory=ClarificationRecommendedMetricsOut)
    brief_changes_by_round: list[ClarificationBriefRoundChangesOut] = Field(
        default_factory=list)
    unattached_brief_fields: list[str] = Field(default_factory=list)
    assumptions_at_confirmation: int | None = None
    risks_at_confirmation: int | None = None


class ClarificationBriefDeltaOut(ApiModel):
    field: str
    change_type: str
    old_value: Any = None
    new_value: Any = None
    from_version: int = 0
    to_version: int = 0
    created_at: str | None = None


class ClarificationCoverageGapOut(ApiModel):
    dimension: str
    reason: str = "no_answered_question"


class ClarificationCoverageOut(ApiModel):
    """Measurable clarification coverage read model (#462)."""

    measurable: bool = True
    covered: list[str] = Field(default_factory=list)
    gaps: list[ClarificationCoverageGapOut] = Field(default_factory=list)
    unclassified_questions: int = 0


class ClarificationLedgerSummaryOut(ApiModel):
    rounds: int = 0
    recorded_rounds: int = 0
    questions: int = 0
    has_records: bool = False
    max_rounds: int | None = None
    answered: int = 0
    unanswered: int = 0
    unlinked: int = 0
    recommended_questions: int = 0
    recommendations_answered: int = 0
    recommendations_accepted: int = 0
    covered_dimensions: list[str] = Field(default_factory=list)
    coverage_warnings: list[str] = Field(default_factory=list)
    coverage: ClarificationCoverageOut | None = None
    recommendations_declined: int = 0
    brief_changes: int = 0
    assumption_changes: int = 0
    risk_changes: int = 0
    metrics: ClarificationMetricsOut | None = None


class ClarificationAnswerOut(ApiModel):
    question_id: str | None = None
    chosen_option: str | None = None
    free_text: str | None = None
    accepted_recommendation: bool | None = None
    unlinked: bool = False
    source_activity_id: int | None = None
    created_at: str | None = None


class ClarificationQuestionOut(ApiModel):
    question_id: str
    ordinal: int = 0
    text: str = ""
    dimension: str | None = None
    blocking: bool | None = None
    options: list[ClarificationQuestionOptionOut] = Field(default_factory=list)
    recommended: str | None = None
    why: str | None = None
    answer: ClarificationAnswerOut | None = None


class ClarificationRoundOut(ApiModel):
    round: int
    run_id: str | None = None
    source_activity_id: int | None = None
    format_valid: bool = True
    diagnostic: str | None = None
    created_at: str | None = None
    questions: list[ClarificationQuestionOut] = Field(default_factory=list)
    unlinked_answers: list[ClarificationAnswerOut] = Field(
        default_factory=list)
    brief_changes: list[ClarificationBriefDeltaOut] = Field(
        default_factory=list)


class ClarificationLedgerOut(ApiModel):
    task_id: str
    summary: ClarificationLedgerSummaryOut
    metrics: ClarificationMetricsOut | None = None
    rounds: list[ClarificationRoundOut] = Field(default_factory=list)
    unattached_brief_changes: list[ClarificationBriefDeltaOut] = Field(
        default_factory=list)
    truncated: bool = False


class ClarificationGateReasonOut(ApiModel):
    code: str
    fields: list[str] = Field(default_factory=list)
    question_ids: list[str] = Field(default_factory=list)


class ClarificationGateOut(ApiModel):
    can_confirm: bool = False
    reasons: list[ClarificationGateReasonOut] = Field(default_factory=list)


class ClarificationActionHintOut(ApiModel):
    kind: str = ""
    question_ids: list[str] = Field(default_factory=list)


class ClarificationStateOut(ApiModel):
    task_id: str
    status: str
    version: int = 0
    round: int = 0
    max_rounds: int | None = None
    ledger: ClarificationLedgerSummaryOut | None = None
    brief: ClarificationBriefOut | None = None
    content: ClarificationBriefOut | None = None
    brief_version: int = 0
    ready: bool = False
    missing_fields: list[str] = Field(default_factory=list)
    questions: ClarificationQuestionsOut | None = None
    gate: ClarificationGateOut | None = None
    coverage: ClarificationCoverageOut | None = None
    status_label: str = ""
    action_hint: ClarificationActionHintOut | None = None
    blocking_open_questions: list[str] = Field(default_factory=list)
    accepted_open_questions: list[str] = Field(default_factory=list)
    legacy_open_questions: list[str] = Field(default_factory=list)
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
    # v1.8x #232: stable identity is ``id``; ``deliverable_id`` is the
    # canonical API alias (spec Appendix A / registry #67).
    deliverable_id: str | None = None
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
    category: str | None = None
    finding_id: str | None = None
    # Execution coordinates; flat slices leave cycle/loop NULL.
    workflow_id: str | None = None
    slice_id: str | None = None
    cycle_id: str | None = None
    loop_item_id: str | None = None
    run_id: str | None = None
    created_by: str | None = None
    created_at: str | None = None


class TaskDeliverablesOut(ApiModel):
    task_id: str
    count: int = 0
    core_count: int = 0
    process_count: int = 0
    items: list[DeliverableOut] = Field(default_factory=list)
    by_kind: dict[str, int] = Field(default_factory=dict)
    by_category: dict[str, int] = Field(default_factory=dict)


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


class DeliverableCompletenessOut(ApiModel):
    """Core-deliverable coverage for release/final acceptance."""

    task_id: str
    required: list[str] = Field(default_factory=list)
    covered: dict[str, list[str]] = Field(default_factory=dict)
    missing: list[str] = Field(default_factory=list)
    stale: list[dict] = Field(default_factory=list)
    declared: list[dict] = Field(default_factory=list)
    complete: bool = False


class DeliverableEntryOut(ApiModel):
    path: str
    size: int = 0


class DeliverableEntriesOut(ApiModel):
    task_id: str
    deliverable_id: str
    root: str
    count: int = 0
    total_bytes: int = 0
    truncated: bool = False
    entries: list[DeliverableEntryOut] = Field(default_factory=list)


class RoleEvaluationAnnotationOut(ApiModel):
    """One append-only human calibration annotation (REE-HUMAN / PERSIST)."""

    id: str
    evaluation_id: str
    rater: str
    kind: str
    # accepted copies the system score (1 decimal); adjusted is 1..5.
    score: float | None = None
    comment: str | None = None
    supersedes_id: str | None = None
    created_at: str


class RoleEvaluationOut(ApiModel):
    """One role's shadow system evaluation at a task terminal event."""

    evaluation_id: str
    role_slug: str
    completion_key: str
    completion_status: str
    policy_kind: str
    policy_version: str
    status: str
    system_score: float | None = None
    system_confidence: float = 0.0
    low_confidence: bool = False
    insufficient_evidence: bool = False
    breakdown: dict = Field(default_factory=dict)
    evidence: dict = Field(default_factory=dict)
    # #339: `pinned` / `unpinned` attribution; unpinned rows are diagnostic
    # only and excluded from aggregates.
    role_snapshot_status: str | None = None
    # Human calibration stays separate from the system score (REE-HUMAN-7).
    human_annotation: RoleEvaluationAnnotationOut | None = None
    human_score: float | None = None
    delta: float | None = None


class TaskEvaluationsOut(ApiModel):
    task_id: str
    enabled: bool = False
    #: False for a human/operator-terminated task: termination is not a
    #: completion, so the UI must not show an execution score.
    eligible: bool = True
    count: int = 0
    evaluations: list[RoleEvaluationOut] = Field(default_factory=list)
