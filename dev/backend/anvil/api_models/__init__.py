"""Explicit response models for previously ``unknown`` API success responses.

Ticket #172 / spec #134 (P2-4). Ticket #188 split the former ~2k-line flat
module into one module per domain (``tasks``, ``workflow``, ``runs``,
``roles``, ``knowledge``, ``sandbox``, ``governance`` ...). The legacy import
path stays compatible: every public model is re-exported lazily from its
domain module, and routes keep importing ``ContractRouter`` from here, so
registration code did not change.

**Why ``ContractRouter`` instead of ``response_model``?** FastAPI's
``response_model`` *validates and filters* the returned payload, which would
change the wire format (dropping extra keys, injecting defaults). The public
contract is "only add". ``responses={code: {"model": ...}}`` documents the
schema and registers the component without touching runtime output, so the
payload stays byte-for-byte identical.

Field typing notes:

- Payloads are change signals and read models assembled from several services;
  models are therefore permissive (``extra="allow"``), but the documented
  fields are the ones consumers rely on.
- Primary identity/timestamp fields are marked required: every producer emits
  them. Everything conditional stays optional.

Re-exports are lazy (module ``__getattr__``) rather than eager ``import *``:
the backend import lint forbids star imports and package ``__init__`` modules
that eagerly pull in more than eight submodules.
"""
from __future__ import annotations

import importlib
from typing import Any

_EXPORTS: dict[str, str] = {
    "ApiModel": ".base",
    "BackgroundJobOut": ".jobs",
    "ActivityOut": ".shared",
    "DecisionOut": ".shared",
    "GatePacketOut": ".shared",
    "TaskKnowledgeReposOut": ".tasks",
    "ClarificationBriefOut": ".tasks",
    "ClarificationStateOut": ".tasks",
    "ClarificationCoverageGapOut": ".tasks",
    "ClarificationCoverageOut": ".tasks",
    "ClarificationLedgerSummaryOut": ".tasks",
    "ClarificationLedgerOut": ".tasks",
    "ClarificationMetricsOut": ".tasks",
    "ClarificationRecommendedMetricsOut": ".tasks",
    "ClarificationBriefRoundChangesOut": ".tasks",
    "ClarificationBriefDeltaOut": ".tasks",
    "ClarificationRoundOut": ".tasks",
    "ClarificationQuestionOut": ".tasks",
    "ClarificationQuestionOptionOut": ".tasks",
    "ClarificationFoldedIntoOut": ".tasks",
    "ClarificationQuestionEvidenceOut": ".tasks",
    "ClarificationQuestionRecordOut": ".tasks",
    "ClarificationQuestionsOut": ".tasks",
    "ClarificationGateReasonOut": ".tasks",
    "ClarificationGateOut": ".tasks",
    "ClarificationActionHintOut": ".tasks",
    "ClarificationAnswerOut": ".tasks",
    "PlannerRunOut": ".tasks",
    "DeliverableOut": ".tasks",
    "DeliverableCompletenessOut": ".tasks",
    "DeliverableEntriesOut": ".tasks",
    "DeliverableEntryOut": ".tasks",
    "TaskDeliverablesOut": ".tasks",
    "RoleEvaluationAnnotationOut": ".tasks",
    "RoleEvaluationOut": ".tasks",
    "TaskEvaluationsOut": ".tasks",
    "TaskStatusSummaryOut": ".tasks",
    "TaskDiffOut": ".tasks",
    "TaskConfigSnapshotOut": ".tasks",
    "ArchiveCompletedOut": ".tasks",
    "InboxItemOut": ".inbox",
    "InboxOut": ".inbox",
    "InboxAckOut": ".inbox",
    "AgentInboxOut": ".inbox",
    "AgentInboxCommitOut": ".inbox",
    "ActionCardOut": ".inbox",
    "HumanTodoOut": ".inbox",
    "HumanTodosOut": ".inbox",
    "HumanTodoAckOut": ".inbox",
    "FindingExternalResultOut": ".findings",
    "FindingPocArtifactOut": ".findings",
    "FindingPocJobOut": ".findings",
    "FindingBatchItemOut": ".findings",
    "FindingBatchOut": ".findings",
    "FindingArtifactsOut": ".findings",
    "CheckLedgerRatioOut": ".workflow",
    "CheckLedgerReportOut": ".workflow",
    "CheckLedgerRowOut": ".workflow",
    "DossierOut": ".workflow",
    "ReservationsOut": ".workflow",
    "ReleasedReservationsOut": ".workflow",
    "StepPacketOut": ".workflow",
    "PacketRefreshOut": ".workflow",
    "TokenUsageOut": ".memory",
    "SessionWindowOut": ".memory",
    "MeOut": ".memory",
    "RoleSessionResetOut": ".memory",
    "SessionResetOut": ".memory",
    "MemoryAppendOut": ".memory",
    "PrinciplesOut": ".memory",
    "MemoryCompactOut": ".memory",
    "MemorySearchOut": ".memory",
    "NoteOut": ".memory",
    "KnowledgeSearchOut": ".memory",
    "KnowledgeIndexOut": ".memory",
    "KnowledgeReindexOut": ".memory",
    "KnowledgeCompletionOut": ".memory",
    "CompletionRequestOut": ".memory",
    "ReindexAllOut": ".memory",
    "InstructionOut": ".memory",
    "ProposalOut": ".memory",
    "LessonOut": ".memory",
    "LessonHealthRepoOut": ".memory",
    "LessonHealthOut": ".memory",
    "LessonConsolidationClusterOut": ".memory",
    "LessonConsolidationRepoOut": ".memory",
    "LessonConsolidationDryRunOut": ".memory",
    "LessonConsolidationApplyOut": ".memory",
    "LessonConsolidationReviewOut": ".memory",
    "LessonUndoSupersedeOut": ".memory",
    "KnowledgeQualitySummaryOut": ".knowledge",
    "KnowledgeLibraryStatsOut": ".knowledge",
    "CardTemplateOut": ".knowledge",
    "CardValidateOut": ".knowledge",
    "RepoStatsOut": ".knowledge",
    "RepoRefreshOut": ".knowledge",
    "RepoSuggestOut": ".knowledge",
    "RepoProfileOut": ".knowledge",
    "RepoCatalogOut": ".knowledge",
    "TopicRepoOut": ".knowledge",
    "TopicReposOut": ".knowledge",
    "KnowledgeCardOut": ".knowledge",
    "RepoCardsOut": ".knowledge",
    "ReviewCandidatesOut": ".knowledge",
    "ReviewActionOut": ".knowledge",
    "CleanPreviewOut": ".knowledge",
    "CardTransferOut": ".knowledge",
    "ChannelOut": ".workspaces",
    "ParticipantOut": ".workspaces",
    "MemberOut": ".workspaces",
    "WorkspaceTreeOut": ".workspaces",
    "WorkspaceDiffOut": ".workspaces",
    "WorkspaceMergeOut": ".workspaces",
    "WorkspaceKnowledgeReviewOut": ".workspaces",
    "HarvestOut": ".workspaces",
    "TickOut": ".governance",
    "FreezeOut": ".governance",
    "HitlMetricsOut": ".governance",
    "BudgetOut": ".governance",
    "DispatchDecisionOut": ".governance",
    "RuntimeCircuitOut": ".governance",
    "RuntimeCircuitsOut": ".governance",
    "RuntimeCircuitResumeOut": ".governance",
    "TokenSummaryOut": ".governance",
    "TokenResetOut": ".governance",
    "WorkItemOut": ".governance",
    "WorkItemsOut": ".governance",
    "AuditRowOut": ".governance",
    "FeatureFlagOut": ".governance",
    "FeatureFlagsOut": ".governance",
    "RunSandboxOut": ".runs",
    "RunTimelineEventOut": ".runs",
    "RunLogOut": ".runs",
    "RunResetOut": ".runs",
    "SandboxJobPhaseOut": ".sandbox",
    "SandboxArtifactOut": ".sandbox",
    "SandboxJobOut": ".sandbox",
    "JobLogOut": ".sandbox",
    "SandboxCapabilitiesOut": ".sandbox",
    "SandboxStatusOut": ".sandbox",
    "SandboxSelfCheckOut": ".sandbox",
    "SandboxProvisionOut": ".sandbox",
    "RoleHomeTreeOut": ".roles",
    "RoleHomeFileOut": ".roles",
    "RoleHomeHistoryOut": ".roles",
    "RoleVersionOut": ".roles",
    "RoleVersionPageOut": ".roles",
    "RoleMetricsOut": ".roles",
    "RoleToolsOut": ".roles",
    "RoleCatalogOut": ".roles",
    "RoleProfileOut": ".roles",
    "RoleGenerateOut": ".roles",
    "RoleEffectiveConfigOut": ".roles",
    "ToolEstimateOut": ".roles",
    "RoleSubagentsOut": ".roles",
    "RoleEvaluationAggregateOut": ".roles",
    "RoleEvaluationScoreOut": ".roles",
    "RoleEvaluationTrendPointOut": ".roles",
    "RoleEvaluationHumanOverrideOut": ".roles",
    "DefaultRuntimeOut": ".runtimes",
    "RuntimeDefinitionOut": ".runtimes",
    "RuntimeHealthOut": ".runtimes",
    "RuntimeCapabilitiesOut": ".runtimes",
    "RuntimeCatalogOut": ".runtimes",
    "RuntimeProposalOut": ".runtime_proposals",
    "RuntimeProposalsOut": ".runtime_proposals",
    "RuntimeProposalMarkdownOut": ".runtime_proposals",
    "RuntimeProposalExportOut": ".runtime_proposals",
    "BoardTemplateOut": ".board",
    "BoardDraftOut": ".board",
    "BoardParticipantsOut": ".board",
    "BoardApproveOut": ".board",
    "BoardRejectOut": ".board",
    "TemplateIssueOut": ".templates",
    "TemplateVersionOut": ".templates",
    "WorkflowTemplateOut": ".templates",
    "TemplateImportSourcesOut": ".templates",
    "TemplateValidateOut": ".templates",
    "TemplateApplyPreviewOut": ".templates",
    "TemplateApplyOut": ".templates",
    "OperationSwitchOut": ".operations",
    "OperationsStatusOut": ".operations",
    "WorkflowOperationOut": ".operations",
    "RollbackOperationOut": ".operations",
    "ReminderOut": ".reminders",
    "SkillOut": ".tooling",
    "SkillVersionOut": ".tooling",
    "SkillCompatOut": ".tooling",
    "McpServerOut": ".tooling",
    "McpTestOut": ".tooling",
    "McpToolsOut": ".tooling",
    "ToolImportOut": ".tooling",
    "ToolPresetOut": ".tooling",
    "IssueTrackerSettingsOut": ".tooling",
    "IssueTrackerTestOut": ".tooling",
    "EventsStatsOut": ".events",
    "EventLedgerRowOut": ".events",
    "RsiCandidateOut": ".rsi",
    "RsiCandidatesOut": ".rsi",
    "RsiApproveOut": ".rsi",
    "RoleRsiOut": ".rsi",
    "RoleBaselineOut": ".rsi",
    "RoleSwitchOut": ".rsi",
    "RolePublishOut": ".rsi",
    "RolePublishStatusOut": ".rsi",
    "RolePublishPointerOut": ".rsi",
    "RoleVersionDiffOut": ".rsi",
    "RoleRestoreConfigOut": ".rsi",
    "RolePerformanceOut": ".rsi",
    "RsiObservationsOut": ".rsi",
    "RsiTriggerOut": ".rsi",
    "RsiCycleOut": ".rsi",
    "RsiStatusOut": ".rsi",
    "RsiBackfillOut": ".rsi",
    "RoleWorkingSetOut": ".rsi",
    "RoleVersionSummaryOut": ".rsi",
    "RoleVersionDuplicatesOut": ".rsi",
    "RoleDedupeOut": ".rsi",
    "RolePurgeOut": ".rsi",
    "RoleGcOut": ".rsi",
    "RoleImportPreviewOut": ".rsi",
    "RoleImportOut": ".rsi",
    "SuiteStatusOut": ".rsi",
    "SuiteItemOut": ".rsi",
    "SuiteFreezeOut": ".rsi",
    "EvaluationEnqueueOut": ".rsi",
    "EvaluationsOut": ".rsi",
    "EvaluationOut": ".rsi",
    "RetroOut": ".rsi",
    "ContextFitMetricsOut": ".context_fit",
    "ContextFitReplayOut": ".context_fit",
    "PlanningFeedbackListOut": ".context_fit",
    "PlanningFeedbackOut": ".context_fit",
    "ContractRouter": ".contract",
    "RESPONSE_MODELS": ".registry",
    "_register": ".registry",
    "_resolve_response_class": ".contract",
}

_SCHEMA_REEXPORTS: tuple[str, ...] = (
    "FindingBoardOut",
    "FindingOut",
    "FindingSummaryOut",
    "RoleOut",
    "RunOut",
    "SubagentRecordOut",
    "TaskDispatchOut",
    "TaskKnowledgeOut",
    "WorkflowOut",
    "WorkspaceKnowledgeOut",
)


def __getattr__(name: str) -> Any:
    if name in _EXPORTS:
        module = importlib.import_module(_EXPORTS[name], __name__)
        value = getattr(module, name)
        globals()[name] = value
        return value
    if name in _SCHEMA_REEXPORTS:
        from .. import schemas

        value = getattr(schemas, name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_EXPORTS) | set(_SCHEMA_REEXPORTS))


__all__ = sorted(
    name for name in set(_EXPORTS) | set(_SCHEMA_REEXPORTS)
    if not name.startswith("_")
)
