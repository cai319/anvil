"""Response-model registry keyed by endpoint module/name."""
from __future__ import annotations

from ..schemas import (
    FindingBoardOut,
    FindingOut,
    FindingSummaryOut,
    RoleOut,
    RunOut,
    SubagentRecordOut,
    TaskDispatchOut,
    TaskKnowledgeOut,
    WorkflowOut,
    WorkflowRetryOut,
    WorkspaceKnowledgeOut,
)
from .board import (
    BoardApproveOut,
    BoardDraftOut,
    BoardParticipantsOut,
    BoardRejectOut,
    BoardTemplateOut,
)
from .events import EventLedgerRowOut, EventsStatsOut
from .findings import (
    FindingArtifactsOut,
    FindingExternalResultOut,
)
from .governance import (
    AuditRowOut,
    BudgetOut,
    DispatchDecisionOut,
    FeatureFlagOut,
    FeatureFlagsOut,
    FreezeOut,
    HitlMetricsOut,
    RuntimeCircuitResumeOut,
    RuntimeCircuitsOut,
    TickOut,
    TokenResetOut,
    TokenSummaryOut,
    WorkItemsOut,
)
from .jobs import BackgroundJobOut
from .inbox import (
    ActionCardOut,
    HumanTodoAckOut,
    HumanTodoOut,
    HumanTodosOut,
    AgentInboxCommitOut,
    AgentInboxOut,
    InboxAckOut,
    InboxOut,
)
from .knowledge import (
    CardTemplateOut,
    CardTransferOut,
    CardValidateOut,
    CleanPreviewOut,
    KnowledgeCardOut,
    KnowledgeLibraryStatsOut,
    KnowledgeQualitySummaryOut,
    RepoCardsOut,
    RepoCatalogOut,
    RepoProfileOut,
    RepoRefreshOut,
    RepoStatsOut,
    RepoSuggestOut,
    ReviewActionOut,
    ReviewCandidatesOut,
    TopicRepoOut,
    TopicReposOut,
)
from .memory import (
    CompletionRequestOut,
    InstructionOut,
    KnowledgeIndexOut,
    KnowledgeReindexOut,
    KnowledgeSearchOut,
    LessonConsolidationApplyOut,
    LessonConsolidationDryRunOut,
    LessonConsolidationReviewOut,
    LessonHealthOut,
    LessonOut,
    LessonUndoSupersedeOut,
    MeOut,
    MemoryAppendOut,
    MemoryCompactOut,
    NoteOut,
    PrinciplesOut,
    ProposalOut,
    ReindexAllOut,
    RoleSessionResetOut,
    SessionResetOut,
)
from .operations import (
    OperationSwitchOut,
    OperationsStatusOut,
    RollbackOperationOut,
    WorkflowOperationOut,
)
from .reminders import ReminderOut
from .roles import (
    RoleCatalogOut,
    RoleEffectiveConfigOut,
    RoleEvaluationAggregateOut,
    RoleGenerateOut,
    RoleHomeFileOut,
    RoleHomeHistoryOut,
    RoleHomeTreeOut,
    RoleMetricsOut,
    RoleProfileOut,
    RoleToolsOut,
    RoleVersionOut,
    ToolEstimateOut,
)
from .rsi import (
    EvaluationEnqueueOut,
    EvaluationOut,
    EvaluationsOut,
    RetroOut,
    RoleBaselineOut,
    RoleDedupeOut,
    RoleGcOut,
    RolePublishOut,
    RolePublishStatusOut,
    RoleImportOut,
    RoleImportPreviewOut,
    RolePerformanceOut,
    RolePurgeOut,
    RoleRestoreConfigOut,
    RoleRsiOut,
    RoleSwitchOut,
    RoleVersionDiffOut,
    RoleVersionDuplicatesOut,
    RoleVersionSummaryOut,
    RoleWorkingSetOut,
    RsiApproveOut,
    RsiBackfillOut,
    RsiCandidateOut,
    RsiCandidatesOut,
    RsiObservationsOut,
    RsiStatusOut,
    RsiTriggerOut,
    SuiteFreezeOut,
    SuiteItemOut,
    SuiteStatusOut,
)
from .runs import (
    RunLogOut,
    RunResetOut,
    RunSandboxOut,
    RunTimelineEventOut,
)
from .runtime_proposals import (
    RuntimeProposalExportOut,
    RuntimeProposalMarkdownOut,
    RuntimeProposalOut,
    RuntimeProposalsOut,
)
from .runtimes import (
    DefaultRuntimeOut,
    RuntimeCapabilitiesOut,
    RuntimeCatalogOut,
    RuntimeDefinitionOut,
    RuntimeHealthOut,
)
from .sandbox import (
    JobLogOut,
    SandboxArtifactOut,
    SandboxJobOut,
    SandboxProvisionOut,
    SandboxSelfCheckOut,
    SandboxStatusOut,
)
from .shared import ActivityOut
from .tasks import (
    ArchiveCompletedOut,
    DeliverableCompletenessOut,
    DeliverableEntriesOut,
    ClarificationActionHintOut,
    ClarificationBriefOut,
    ClarificationGateOut,
    ClarificationLedgerOut,
    ClarificationQuestionsOut,
    ClarificationStateOut,
    DeliverableOut,
    PlannerRunOut,
    TaskConfigSnapshotOut,
    TaskDeliverablesOut,
    TaskDiffOut,
    TaskKnowledgeReposOut,
    TaskStatusSummaryOut,
)
from .templates import (
    TemplateApplyOut,
    TemplateApplyPreviewOut,
    TemplateImportSourcesOut,
    TemplateValidateOut,
    TemplateVersionOut,
    WorkflowTemplateOut,
)
from .tooling import (
    IssueTrackerSettingsOut,
    IssueTrackerTestOut,
    McpServerOut,
    McpTestOut,
    McpToolsOut,
    SkillCompatOut,
    SkillOut,
    SkillVersionOut,
    ToolImportOut,
    ToolPresetOut,
)
from .workflow import (
    CheckLedgerReportOut,
    CheckLedgerRowOut,
    DossierOut,
    PacketRefreshOut,
    ReleasedReservationsOut,
    ReservationsOut,
    StepPacketOut,
)
from .workspaces import (
    ChannelOut,
    HarvestOut,
    MemberOut,
    ParticipantOut,
    WorkspaceDiffOut,
    WorkspaceKnowledgeReviewOut,
    WorkspaceMergeOut,
    WorkspaceTreeOut,
)


RESPONSE_MODELS: dict[str, object] = {}


def _register(module: str, mapping: dict[str, object]) -> None:
    for name, resp in mapping.items():
        RESPONSE_MODELS[f"anvil.api.{module}.{name}"] = resp


_register("jobs", {
    "submit_job_route": BackgroundJobOut,
    "list_jobs": list[BackgroundJobOut],
    "get_job": BackgroundJobOut,
    "retry_job": BackgroundJobOut,
})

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
    "role_evaluations": RoleEvaluationAggregateOut,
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
    "get_deliverable_completeness": DeliverableCompletenessOut,
    "list_deliverable_entries": DeliverableEntriesOut,
    "download_deliverable_archive": {
        "content": {"application/zip": {
            "schema": {"type": "string", "format": "binary"}}},
        "response_class": "Response",
    },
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
    "get_clarification_ledger": ClarificationLedgerOut,
    "start_clarification": PlannerRunOut,
    "save_clarification_draft": ClarificationStateOut,
    "validate_clarification_draft": ClarificationStateOut,
    "accept_clarification_questions": ClarificationStateOut,
    "resolve_clarification_question": ClarificationStateOut,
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
    "get_finding_artifacts": FindingArtifactsOut,
    "complete_finding_board": FindingBoardOut,
    "reopen_finding_board": FindingBoardOut,
    "external_submit_findings": FindingExternalResultOut,
    "external_submit_finding": FindingOut,
    "set_reviewers": FindingSummaryOut,
    "remove_reviewer": FindingSummaryOut,
})

_register("inbox", {"get_inbox": InboxOut, "ack_inbox_item": InboxAckOut})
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
    "retry_step": WorkflowRetryOut,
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
    "lesson_health": LessonHealthOut,
    "lesson_consolidation_dry_run": LessonConsolidationDryRunOut,
    "lesson_consolidation_apply": LessonConsolidationApplyOut,
    "lesson_consolidation_review": LessonConsolidationReviewOut,
    "undo_supersede": LessonUndoSupersedeOut,
    "propose_lesson": LessonOut,
    "list_pending_lessons": list[LessonOut],
    "get_lesson": LessonOut,
    "similar_lessons": list[LessonOut],
    "update_lesson": LessonOut,
    "request_lesson_completion": CompletionRequestOut,
    "fill_lesson": LessonOut,
    "approve_lesson": LessonOut,
    "reject_lesson": LessonOut,
    "archive_lesson": LessonOut,
    "restore_lesson": LessonOut,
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
    "get_dispatch_decision": DispatchDecisionOut,
    "list_runtime_circuits": RuntimeCircuitsOut,
    "resume_runtime_circuit": RuntimeCircuitResumeOut,
    "token_summary": TokenSummaryOut,
    "reset_tokens": TokenResetOut,
    "list_work_items": WorkItemsOut,
    "list_audit": list[AuditRowOut],
    "get_hitl_metrics": HitlMetricsOut,
})

_register("operations", {
    "get_operations_status": OperationsStatusOut,
    "stop_cycles": OperationSwitchOut,
    "resume_cycles": OperationSwitchOut,
    "stop_publishing": OperationSwitchOut,
    "resume_publishing": OperationSwitchOut,
    "pause_workflow": WorkflowOperationOut,
    "terminate_workflow": WorkflowOperationOut,
    "rollback_role": RollbackOperationOut,
})

_register("human_todos", {
    "list_human_todos": HumanTodosOut,
    "get_human_todo": HumanTodoOut,
    "resolve_human_todo": HumanTodoOut,
    "recover_human_todo": HumanTodoOut,
    "dismiss_human_todo": HumanTodoOut,
    "ack_human_todo": HumanTodoAckOut,
})

_register("feature_flags", {
    "list_feature_flags": FeatureFlagsOut,
    "update_feature_group": FeatureFlagsOut,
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
    "publish_status": RolePublishStatusOut,
    "publish_role": RolePublishOut,
    "switch_version": RoleSwitchOut,
    "version_diff": RoleVersionDiffOut,
    "restore_config": RoleRestoreConfigOut,
    "version_performance": RolePerformanceOut,
    "observations": RsiObservationsOut,
    "trigger": RsiTriggerOut,
    "rsi_status": RsiStatusOut,
    "rsi_backfill": RsiBackfillOut,
    "get_working_set": RoleWorkingSetOut,
    "versions_summary": RoleVersionSummaryOut,
    "versions_duplicates": RoleVersionDuplicatesOut,
    "dedupe_config_versions": RoleDedupeOut,
    "versions_purge": RolePurgeOut,
    "snapshot_gc": RoleGcOut,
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
    "migrate_v2": WorkflowTemplateOut,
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
