// AUTO-GENERATED FILE - DO NOT EDIT BY HAND.
// Source: FastAPI OpenAPI schema + dev/scripts/gen_api_client.py
// Regenerate: cd dev && .venv/bin/python scripts/gen_api_client.py

import type { components } from "./schema";

export type ApiOperationId =
  | "accept_clarification_questions_api_v1_tasks__tid__clarification_questions_accept_post"
  | "accept_covered_delegation_api_v1_tasks__tid__delegation_accept_covered_post"
  | "accept_delegation_api_v1_tasks__tid__delegation_accept_post"
  | "accept_suggested_repo_api_v1_tasks__tid__knowledge_repos__repo__accept_post"
  | "ack_human_todo_api_v1_human_todos__todo_id__ack_post"
  | "ack_inbox_item_api_v1_inbox_ack_post"
  | "act_on_quality_review_api_v1_tasks__tid__quality_reviews__rid__actions_post"
  | "add_deps_api_v1_tasks__tid__deps_post"
  | "add_evidence_api_v1_runtime_proposals__proposal_id__evidence_post"
  | "add_member_api_v1_workspaces__ws_id__members_post"
  | "add_participant_api_v1_workspaces__ws_id__participants_post"
  | "add_reminder_api_v1_reminders_post"
  | "add_suite_item_api_v1_rsi_suite_items_post"
  | "append_memory_api_v1_me_memory_post"
  | "apply_template_api_v1_tasks__task_id__workflow_from_template_post"
  | "approve_action_api_v1_action_cards__cid__approve_post"
  | "approve_candidate_api_v1_rsi_candidates__candidate_id__approve_post"
  | "approve_check_job_api_v1_check_jobs__job_id__approve_post"
  | "approve_drafts_api_v1_board_drafts_approve_post"
  | "approve_lesson_api_v1_lessons__lid__approve_post"
  | "approve_poc_job_api_v1_poc_jobs__job_id__approve_post"
  | "approve_proposal_api_v1_proposals__pid__approve_post"
  | "approve_task_knowledge_api_v1_tasks__tid__knowledge__kid__approve_post"
  | "approve_workflow_revision_api_v1_workflows__wid__approve_post"
  | "approve_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__approve_post"
  | "archive_api_v1_workflow_templates__tid__archive_post"
  | "archive_completed_tasks_api_v1_tasks_archive_completed_post"
  | "archive_lesson_api_v1_lessons__lid__archive_post"
  | "archive_task_api_v1_tasks__tid__archive_post"
  | "assign_existing_roles_api_v1_tasks__tid__assign_existing_post"
  | "assign_roles_api_v1_tasks__tid__assign_post"
  | "auto_create_role_api_v1_roles_auto_post"
  | "bind_context_slot_api_v1_context_slots_bind_post"
  | "bind_workflow_roles_api_v1_workflows__wid__bind_roles_post"
  | "bind_working_set_api_v1_slices__sid__working_set_binding_post"
  | "cancel_check_job_api_v1_check_jobs__job_id__cancel_post"
  | "cancel_poc_job_api_v1_poc_jobs__job_id__cancel_post"
  | "cancel_task_api_v1_tasks__tid__cancel_post"
  | "card_template_api_v1_knowledge_card_template_get"
  | "card_validate_api_v1_knowledge_card_validate_post"
  | "check_inbox_api_v1_me_inbox_get"
  | "claim_task_api_v1_tasks__tid__claim_post"
  | "clarification_versions_api_v1_tasks__tid__clarification_versions_get"
  | "clear_plan_seed_api_v1_tasks__task_id__plan_seed_delete"
  | "clear_workflow_weight_api_v1_tasks__tid__workflow_weight_delete"
  | "clone_role_api_v1_roles__slug__clone_post"
  | "comment_task_api_v1_tasks__tid__comment_post"
  | "commit_inbox_api_v1_me_inbox_commit_post"
  | "compact_memory_api_v1_me_memory_compact_post"
  | "complete_finding_board_api_v1_tasks__tid__findings_complete_post"
  | "confirm_clarification_api_v1_tasks__tid__clarification_confirm_post"
  | "confirm_finding_api_v1_tasks__tid__findings__fid__confirm_post"
  | "confirm_finding_batch_api_v1_tasks__tid__findings_batch_confirm_post"
  | "consume_delegation_request_api_v1_delegation_requests__rid__consume_post"
  | "contest_finding_api_v1_tasks__tid__findings__fid__contest_post"
  | "context_fit_metrics_summary_api_v1_context_fit_metrics_get"
  | "context_fit_replay_api_v1_context_fit_replay__run_id__get"
  | "context_manifest_api_v1_runs__rid__context_manifest_get"
  | "context_note_task_api_v1_tasks__tid__note_post"
  | "context_packet_api_v1_runs__rid__context_packet_get"
  | "control_tick_api_v1_control_tick_post"
  | "create_action_api_v1_action_cards_post"
  | "create_check_job_api_v1_check_jobs_post"
  | "create_delegation_request_api_v1_tasks__tid__delegation_requests_post"
  | "create_dispatch_api_v1_tasks__tid__dispatches_post"
  | "create_draft_api_v1_board_drafts_post"
  | "create_evaluation_annotation_api_v1_evaluations__evaluation_id__annotations_post"
  | "create_finding_api_v1_tasks__tid__findings_post"
  | "create_mcp_server_api_v1_mcp_servers_post"
  | "create_poc_job_api_v1_poc_jobs_post"
  | "create_proposal_api_v1_proposals_post"
  | "create_proposal_api_v1_runtime_proposals_post"
  | "create_quality_review_api_v1_tasks__tid__quality_reviews_post"
  | "create_role_api_v1_roles_post"
  | "create_skill_api_v1_skills_post"
  | "create_task_api_v1_tasks_post"
  | "create_task_deliverable_api_v1_tasks__tid__deliverables_post"
  | "create_task_knowledge_api_v1_tasks__tid__knowledge_post"
  | "create_task_reply_api_v1_tasks__tid__replies_post"
  | "create_template_api_v1_workflow_templates_post"
  | "create_workflow_revision_api_v1_workflows__wid__revisions_post"
  | "create_workspace_api_v1_workspaces_post"
  | "create_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_post"
  | "decide_context_slot_api_v1_context_slots_decision_post"
  | "decide_step_api_v1_workflows__wid__steps__sid__decide_post"
  | "decompose_api_v1_board_decompose_post"
  | "dedupe_config_versions_api_v1_roles__slug__versions_dedupe_config_post"
  | "delete_finding_api_v1_tasks__tid__findings__fid__delete"
  | "delete_knowledge_api_v1_me_knowledge__note_id__delete"
  | "delete_lesson_api_v1_lessons__lid__delete"
  | "delete_mcp_server_api_v1_mcp_servers__mid__delete"
  | "delete_reminder_api_v1_reminders__rid__delete"
  | "delete_role_api_v1_roles__slug__delete"
  | "delete_runtime_api_v1_runtimes__rid__delete"
  | "delete_skill_api_v1_skills__sid__delete"
  | "delete_task_api_v1_tasks__tid__delete"
  | "delete_task_deliverable_api_v1_tasks__tid__deliverables__did__delete"
  | "delete_task_knowledge_api_v1_tasks__tid__knowledge__kid__delete"
  | "delete_template_api_v1_workflow_templates__tid__delete"
  | "delete_workspace_api_v1_workspaces__ws_id__delete"
  | "delete_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__delete"
  | "discover_runtimes_api_v1_runtimes_discover_post"
  | "dismiss_human_todo_api_v1_human_todos__todo_id__dismiss_post"
  | "dismiss_suggested_repo_api_v1_tasks__tid__knowledge_repos__repo__dismiss_post"
  | "dispatch_task_api_v1_tasks__tid__dispatch_post"
  | "download_check_job_artifact_api_v1_check_jobs__job_id__artifacts__rel_path__get"
  | "download_deliverable_archive_api_v1_tasks__tid__deliverables__did__archive_get"
  | "download_poc_job_artifact_api_v1_poc_jobs__job_id__artifacts__rel_path__get"
  | "download_replay_log_api_v1_tasks__tid__replay_log_get"
  | "draft_participants_api_v1_board_drafts__did__participants_get"
  | "duplicate_api_v1_workflow_templates__tid__duplicate_post"
  | "edit_clarification_brief_api_v1_tasks__tid__clarification_brief_put"
  | "edit_task_mention_api_v1_tasks__tid__mentions__mention_id__patch"
  | "effective_config_api_v1_roles__slug__effective_config_get"
  | "enqueue_evaluation_api_v1_rsi_roles__slug__evaluations_post"
  | "ensure_baseline_api_v1_roles__slug__versions_baseline_post"
  | "ensure_onboarding_role_api_v1_roles_onboarding_ensure_post"
  | "escalate_step_api_v1_workflows__wid__steps__sid__escalate_post"
  | "estimate_tools_api_v1_tools_estimate_post"
  | "event_log_api_v1_event_log_get"
  | "events_api_v1_events_get"
  | "events_stats_api_v1_events_stats_get"
  | "expand_role_api_v1_roles_expand_post"
  | "explain_task_knowledge_api_v1_tasks__tid__knowledge_explain_get"
  | "export_api_v1_runtime_proposals__proposal_id__export_post"
  | "export_version_api_v1_roles__slug__versions__version__export_get"
  | "external_submit_finding_api_v1_tasks__tid__findings__fid__external_submit_post"
  | "external_submit_findings_api_v1_tasks__tid__findings_external_submit_post"
  | "false_positive_finding_api_v1_tasks__tid__findings__fid__false_positive_post"
  | "fill_lesson_api_v1_lessons__lid__fill_post"
  | "fill_role_knowledge_api_v1_me_knowledge__note_id__fill_post"
  | "finding_schema_api_v1_tasks__tid__findings_schema_get"
  | "finding_summary_api_v1_tasks__tid__findings_summary_get"
  | "fire_now_api_v1_reminders__rid__fire_now_post"
  | "freeze_all_api_v1_control_freeze_all_post"
  | "freeze_suite_api_v1_rsi_suite_freeze_post"
  | "full_reset_api_v1_runs__rid__full_reset_post"
  | "generate_role_api_v1_roles__slug__generate_post"
  | "get_budget_api_v1_budget_get"
  | "get_check_job_api_v1_check_jobs__job_id__get"
  | "get_check_job_evidence_api_v1_check_jobs__job_id__evidence_get"
  | "get_check_job_log_api_v1_check_jobs__job_id__log_get"
  | "get_check_job_result_api_v1_check_jobs__job_id__result_get"
  | "get_check_ledger_api_v1_workflows__wid__check_ledger_get"
  | "get_check_ledger_rows_api_v1_workflows__wid__check_ledger_rows_get"
  | "get_clarification_api_v1_tasks__tid__clarification_get"
  | "get_clarification_ledger_api_v1_tasks__tid__clarification_ledger_get"
  | "get_cycle_slices_api_v1_workflows__wid__cycles__cid__slices_get"
  | "get_cycle_split_plan_api_v1_cycle_split_plans__plan_id__get"
  | "get_default_runtime_api_v1_runtimes_default_get"
  | "get_deliverable_completeness_api_v1_tasks__tid__deliverables_completeness_get"
  | "get_diagnostics_api_v1_system_diagnostics_get"
  | "get_dispatch_decision_api_v1_control_dispatch_decision_get"
  | "get_dispatch_plan_api_v1_workflows__wid__dispatch_plan_get"
  | "get_dispatch_plan_api_v1_workflows__wid__explain_get"
  | "get_dossier_api_v1_workflows__wid__dossier_get"
  | "get_draft_api_v1_board_drafts__did__get"
  | "get_entry_materials_api_v1_slices__sid__entry_materials_get"
  | "get_evaluation_api_v1_rsi_evaluations__run_id__get"
  | "get_evidence_api_v1_workflows__wid__evidence_get"
  | "get_execution_cycles_api_v1_workflows__wid__cycles_get"
  | "get_execution_slices_api_v1_workflows__wid__execution_slices_get"
  | "get_finding_api_v1_tasks__tid__findings__fid__get"
  | "get_finding_artifacts_api_v1_tasks__tid__findings__fid__artifacts_get"
  | "get_freeze_api_v1_control_freeze_get"
  | "get_graph_api_v1_workflows__wid__graph_get"
  | "get_hitl_metrics_api_v1_hitl_metrics_get"
  | "get_human_todo_api_v1_human_todos__todo_id__get"
  | "get_inbox_api_v1_inbox_get"
  | "get_invariants_api_v1_system_invariants_get"
  | "get_issue_tracker_api_v1_tooling_issue_tracker_get"
  | "get_job_api_v1_jobs__job_id__get"
  | "get_knowledge_api_v1_me_knowledge__note_id__get"
  | "get_lesson_api_v1_lessons__lid__get"
  | "get_markdown_api_v1_runtime_proposals__proposal_id__markdown_get"
  | "get_mcp_server_api_v1_mcp_servers__mid__get"
  | "get_me_api_v1_me_get"
  | "get_meta_api_v1_system_meta_get"
  | "get_metrics_api_v1_system_metrics_get"
  | "get_metrics_api_v1_workflows__wid__metrics_get"
  | "get_operations_status_api_v1_operations_status_get"
  | "get_packet_api_v1_workflows__wid__steps__sid__packet_get"
  | "get_poc_job_api_v1_poc_jobs__job_id__get"
  | "get_poc_job_evidence_api_v1_poc_jobs__job_id__evidence_get"
  | "get_poc_job_log_api_v1_poc_jobs__job_id__log_get"
  | "get_principles_api_v1_me_memory_principles_get"
  | "get_proposal_api_v1_runtime_proposals__proposal_id__get"
  | "get_reconcile_api_v1_system_reconcile_get"
  | "get_release_api_v1_workflows__wid__releases__release_id__get"
  | "get_rework_packets_api_v1_workflows__wid__rework_packets_get"
  | "get_role_api_v1_roles__slug__get"
  | "get_run_api_v1_runs__rid__get"
  | "get_runtime_api_v1_runtimes__rid__get"
  | "get_runtime_definition_api_v1_runtimes__rid__definition_get"
  | "get_skill_api_v1_skills__sid__get"
  | "get_slices_api_v1_workflows__wid__slices_get"
  | "get_split_plan_context_api_v1_workflows__wid__split_plan_context_get"
  | "get_task_api_v1_tasks__tid__get"
  | "get_task_deliverable_file_api_v1_tasks__tid__deliverables__did__file_get"
  | "get_task_deliverables_api_v1_tasks__tid__deliverables_get"
  | "get_task_dossier_api_v1_tasks__tid__dossier_get"
  | "get_task_evaluations_api_v1_tasks__tid__evaluations_get"
  | "get_task_knowledge_repos_api_v1_tasks__tid__knowledge_repos_get"
  | "get_task_workflow_api_v1_tasks__tid__workflow_get"
  | "get_task_workflow_summary_api_v1_tasks__tid__workflow_summary_get"
  | "get_template_api_v1_workflow_templates__tid__get"
  | "get_version_api_v1_workflow_templates__tid__versions__version__get"
  | "get_workflow_api_v1_workflows__wid__get"
  | "get_workflow_contract_api_v1_workflows__wid__contract_get"
  | "get_workflow_summary_api_v1_workflows__wid__summary_get"
  | "get_workflow_weight_api_v1_tasks__tid__workflow_weight_get"
  | "get_working_set_api_v1_roles__slug__working_set_get"
  | "get_workspace_api_v1_workspaces__ws_id__get"
  | "harvest_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_harvest_post"
  | "health_runtime_api_v1_runtimes__rid__health_post"
  | "heartbeat_task_api_v1_tasks__tid__heartbeat_post"
  | "import_mcp_api_v1_tooling_import_mcp_post"
  | "import_preview_api_v1_roles_import_preview_post"
  | "import_role_api_v1_roles_import_post"
  | "import_skills_api_v1_tooling_import_skills_post"
  | "import_sources_api_v1_workflow_templates_import_sources_get"
  | "import_template_api_v1_workflow_templates_import_post"
  | "import_workspace_brief_api_v1_tasks__tid__clarification_import_post"
  | "instantiate_cycle_slices_api_v1_cycle_split_plans__plan_id__instantiate_post"
  | "knowledge_index_api_v1_me_knowledge_index_get"
  | "knowledge_library_stats_api_v1_knowledge_stats_get"
  | "knowledge_quality_summary_api_v1_knowledge_quality_summary_get"
  | "knowledge_review_candidates_api_v1_knowledge_review_candidates_get"
  | "lesson_consolidation_apply_api_v1_lessons_consolidation_apply_post"
  | "lesson_consolidation_dry_run_api_v1_lessons_consolidation_dry_run_get"
  | "lesson_consolidation_review_api_v1_lessons_consolidation_review_post"
  | "lesson_health_api_v1_lessons_health_get"
  | "list_actions_api_v1_action_cards_get"
  | "list_audit_api_v1_audit_get"
  | "list_candidates_api_v1_rsi_candidates_get"
  | "list_candidates_api_v1_workflows__wid__candidates_get"
  | "list_check_job_artifacts_api_v1_check_jobs__job_id__artifacts_get"
  | "list_check_jobs_api_v1_check_jobs_get"
  | "list_children_api_v1_tasks__tid__children_get"
  | "list_context_slots_api_v1_context_slots_get"
  | "list_cycle_split_plans_api_v1_workflows__wid__cycle_split_plans_get"
  | "list_cycle_working_sets_api_v1_cycles__cid__working_sets_get"
  | "list_decisions_api_v1_tasks__tid__decisions_get"
  | "list_delegation_requests_api_v1_tasks__tid__delegation_requests_get"
  | "list_delegations_api_v1_tasks__tid__delegations_get"
  | "list_deliverable_entries_api_v1_tasks__tid__deliverables__did__entries_get"
  | "list_dispatches_api_v1_tasks__tid__dispatches_get"
  | "list_drafts_api_v1_board_drafts_get"
  | "list_evaluations_api_v1_rsi_roles__slug__evaluations_get"
  | "list_feature_flags_api_v1_features_get"
  | "list_findings_api_v1_tasks__tid__findings_get"
  | "list_flat_slices_api_v1_workflows__wid__flat_slices_get"
  | "list_human_todos_api_v1_human_todos_get"
  | "list_jobs_api_v1_jobs_get"
  | "list_knowledge_cards_api_v1_knowledge_cards_get"
  | "list_leases_api_v1_tasks__tid__leases_get"
  | "list_lessons_api_v1_lessons_get"
  | "list_mcp_servers_api_v1_mcp_servers_get"
  | "list_members_api_v1_workspaces__ws_id__members_get"
  | "list_participants_api_v1_workspaces__ws_id__participants_get"
  | "list_pending_lessons_api_v1_lessons_pending_get"
  | "list_poc_job_artifacts_api_v1_poc_jobs__job_id__artifacts_get"
  | "list_poc_jobs_api_v1_poc_jobs_get"
  | "list_proposals_api_v1_proposals_get"
  | "list_proposals_api_v1_runtime_proposals_get"
  | "list_quality_reviews_api_v1_tasks__tid__quality_reviews_get"
  | "list_releases_api_v1_workflows__wid__releases_get"
  | "list_reminders_api_v1_reminders_get"
  | "list_role_runtimes_api_v1_roles_runtime_get"
  | "list_roles_api_v1_roles_get"
  | "list_runs_api_v1_runs_get"
  | "list_runtime_circuits_api_v1_control_runtime_circuits_get"
  | "list_runtime_models_api_v1_runtimes__rid__models_get"
  | "list_runtimes_api_v1_runtimes_get"
  | "list_skills_api_v1_skills_get"
  | "list_task_knowledge_api_v1_tasks__tid__knowledge_get"
  | "list_task_knowledge_cards_api_v1_knowledge_task_cards_get"
  | "list_task_planning_feedback_api_v1_tasks__task_id__planning_feedback_get"
  | "list_task_rework_packets_api_v1_tasks__tid__rework_packets_get"
  | "list_task_subagents_api_v1_tasks__tid__subagents_get"
  | "list_task_workflows_api_v1_tasks__tid__workflows_get"
  | "list_tasks_api_v1_tasks_get"
  | "list_tasks_page_api_v1_tasks_page_get"
  | "list_templates_api_v1_board_templates_get"
  | "list_templates_api_v1_workflow_templates_get"
  | "list_tool_presets_api_v1_tools_presets_get"
  | "list_work_items_api_v1_work_items_get"
  | "list_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_get"
  | "list_workspaces_api_v1_workspaces_get"
  | "mcp_server_tools_api_v1_mcp_servers__mid__tools_get"
  | "mention_task_api_v1_tasks__tid__mention_post"
  | "merge_workspace_api_v1_workspaces__ws_id__merge_post"
  | "message_role_api_v1_roles__slug__message_post"
  | "migrate_v2_api_v1_workflow_templates__tid__migrate_v2_post"
  | "observations_api_v1_rsi_roles__slug__observations_get"
  | "patch_task_api_v1_tasks__tid__patch"
  | "pause_workflow_api_v1_operations_workflows__wid__pause_post"
  | "plan_step_api_v1_workflows__wid__steps__sid__plan_post"
  | "plan_task_api_v1_tasks__tid__plan_post"
  | "post_frontend_metrics_api_v1_system_frontend_metrics_post"
  | "preview_apply_api_v1_workflow_templates__tid__preview_apply_post"
  | "preview_finding_batch_api_v1_tasks__tid__findings_batch_preview_post"
  | "preview_workflow_revision_api_v1_workflows__wid__revisions_preview_post"
  | "preview_workspace_brief_api_v1_tasks__tid__clarification_workspace_brief_get"
  | "probe_runtime_api_v1_runtimes__rid__probe_post"
  | "promote_task_knowledge_api_v1_tasks__tid__knowledge__kid__promote_post"
  | "propose_lesson_api_v1_lessons_pending_post"
  | "publish_api_v1_workflow_templates__tid__publish_post"
  | "publish_cycle_split_plan_api_v1_cycle_split_plans__plan_id__publish_post"
  | "publish_role_api_v1_roles__slug__publish_post"
  | "publish_status_api_v1_roles__slug__publish_get"
  | "put_principles_api_v1_me_memory_principles_put"
  | "put_runtime_definition_api_v1_runtimes__rid__definition_put"
  | "reap_context_slots_api_v1_context_slots_reap_post"
  | "reauto_task_knowledge_repos_api_v1_tasks__tid__knowledge_repos_auto_post"
  | "rebuild_dossier_api_v1_workflows__wid__dossier_rebuild_post"
  | "record_acceptance_evidence_api_v1_workflows__wid__evidence_acceptance_post"
  | "record_agent_evidence_api_v1_workflows__wid__evidence_agent_post"
  | "record_entry_material_delivery_api_v1_slices__sid__entry_material_deliveries_post"
  | "record_entry_material_read_api_v1_slices__sid__entry_material_reads_post"
  | "recover_human_todo_api_v1_human_todos__todo_id__recover_post"
  | "refresh_packet_api_v1_workflows__wid__steps__sid__packet_refresh_post"
  | "register_candidate_api_v1_workflows__wid__candidates_post"
  | "register_runtime_api_v1_runtimes_post"
  | "reindex_all_api_v1_knowledge_reindex_post"
  | "reindex_knowledge_api_v1_me_knowledge_reindex_post"
  | "reject_action_api_v1_action_cards__cid__reject_post"
  | "reject_candidate_api_v1_rsi_candidates__candidate_id__reject_post"
  | "reject_check_job_api_v1_check_jobs__job_id__reject_post"
  | "reject_delegation_api_v1_tasks__tid__delegation_reject_post"
  | "reject_draft_api_v1_board_drafts_reject_post"
  | "reject_lesson_api_v1_lessons__lid__reject_post"
  | "reject_poc_job_api_v1_poc_jobs__job_id__reject_post"
  | "reject_proposal_api_v1_proposals__pid__reject_post"
  | "reject_workflow_revision_api_v1_workflows__wid__reject_post"
  | "reject_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__reject_post"
  | "release_candidate_api_v1_workflows__wid__releases_post"
  | "release_reservations_api_v1_tasks__tid__reservations_delete"
  | "release_run_api_v1_runs__rid__delete"
  | "remove_member_api_v1_workspaces__ws_id__members__role_slug__delete"
  | "remove_participant_api_v1_workspaces__ws_id__participants__role_slug__delete"
  | "remove_reviewer_api_v1_tasks__tid__reviewers__role__delete"
  | "reopen_finding_api_v1_tasks__tid__findings__fid__reopen_post"
  | "reopen_finding_board_api_v1_tasks__tid__findings_reopen_post"
  | "reopen_task_api_v1_tasks__tid__reopen_post"
  | "repair_reconcile_api_v1_system_reconcile_repair_post"
  | "replan_step_api_v1_workflows__wid__steps__sid__replan_post"
  | "reply_to_mention_api_v1_mentions__mention_id__reply_post"
  | "repo_card_approve_api_v1_knowledge_repo_cards__card_id__approve_post"
  | "repo_card_clean_api_v1_knowledge_repo_cards__card_id__clean_post"
  | "repo_card_create_api_v1_knowledge_repos__repo__cards_post"
  | "repo_card_feedback_api_v1_knowledge_repo_cards__card_id__feedback_post"
  | "repo_card_queue_api_v1_knowledge_repo_cards_get"
  | "repo_card_reject_api_v1_knowledge_repo_cards__card_id__reject_post"
  | "repo_card_review_api_v1_knowledge_repo_cards__card_id__review_post"
  | "repo_card_to_channel_api_v1_knowledge_repo_cards__card_id__to_channel_post"
  | "repo_card_to_shared_api_v1_knowledge_repo_cards__card_id__to_shared_post"
  | "repo_card_update_api_v1_knowledge_repo_cards__card_id__patch"
  | "repo_cards_api_v1_knowledge_repos__repo__cards_get"
  | "repo_create_api_v1_knowledge_repos_post"
  | "repo_list_api_v1_knowledge_repos_get"
  | "repo_lock_api_v1_knowledge_repos__repo__lock_post"
  | "repo_merge_api_v1_knowledge_repos__repo__merge_post"
  | "repo_profile_api_v1_knowledge_repos__repo__get"
  | "repo_refresh_api_v1_knowledge_repos_refresh_post"
  | "repo_rename_api_v1_knowledge_repos__repo__rename_post"
  | "repo_stats_api_v1_knowledge_repos_stats_get"
  | "repo_suggest_api_v1_knowledge_repos_suggest_post"
  | "request_finding_changes_api_v1_tasks__tid__findings__fid__request_changes_post"
  | "request_lesson_completion_api_v1_lessons__lid__request_completion_post"
  | "request_role_knowledge_completion_api_v1_me_knowledge__note_id__request_completion_post"
  | "reserve_paths_api_v1_tasks__tid__reservations_post"
  | "reset_feature_flag_api_v1_features__key__delete"
  | "reset_my_session_api_v1_me_session_reset_post"
  | "reset_role_session_api_v1_roles__slug__session_reset_post"
  | "reset_tokens_api_v1_tokens_reset_post"
  | "resolve_clarification_question_api_v1_tasks__tid__clarification_questions_resolve_post"
  | "resolve_human_todo_api_v1_human_todos__todo_id__resolve_post"
  | "resolve_workspace_knowledge_conflicts_api_v1_workspaces__ws_id__knowledge__kid__resolve_conflicts_post"
  | "restart_run_api_v1_runs__rid__restart_post"
  | "restart_workflow_api_v1_tasks__tid__workflow_restart_post"
  | "restore_config_api_v1_roles__slug__versions__version__restore_config_post"
  | "restore_lesson_api_v1_lessons__lid__restore_post"
  | "resubmit_finding_api_v1_tasks__tid__findings__fid__resubmit_post"
  | "resume_all_api_v1_control_resume_all_post"
  | "resume_cycles_api_v1_operations_cycles_resume_post"
  | "resume_publishing_api_v1_operations_publishing_resume_post"
  | "resume_runtime_circuit_api_v1_control_runtime_circuits__runtime_id__resume_post"
  | "retro_api_v1_rsi_roles__slug__retro_post"
  | "retry_job_api_v1_jobs__job_id__retry_post"
  | "retry_step_api_v1_workflows__wid__steps__sid__retry_post"
  | "review_step_api_v1_workflows__wid__steps__sid__review_post"
  | "review_task_api_v1_tasks__tid__review_post"
  | "review_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_review_get"
  | "role_catalog_api_v1_roles__slug__catalog_get"
  | "role_evaluations_api_v1_roles__slug__evaluations_get"
  | "role_home_api_v1_roles__slug__home_get"
  | "role_home_file_api_v1_roles__slug__home_file_get"
  | "role_home_history_api_v1_roles__slug__home_history_get"
  | "role_metrics_api_v1_roles__slug__metrics_get"
  | "role_profile_api_v1_roles__slug__profile_get"
  | "role_runtime_api_v1_roles__slug__runtime_get"
  | "role_subagents_api_v1_roles__slug__subagents_get"
  | "role_tools_api_v1_roles__slug__tools_get"
  | "role_versions_api_v1_roles__slug__versions_get"
  | "rollback_api_v1_workflow_templates__tid__rollback_post"
  | "rollback_role_api_v1_operations_roles__slug__rollback__version__post"
  | "rollback_role_api_v1_roles__slug__rollback__version__post"
  | "rsi_backfill_api_v1_rsi_roles__slug__backfill_post"
  | "rsi_status_api_v1_rsi_roles__slug__status_get"
  | "run_log_api_v1_runs__rid__log_get"
  | "run_sandbox_api_v1_runs__rid__sandbox_get"
  | "run_snapshot_api_v1_runs__rid__snapshot_get"
  | "run_subagents_api_v1_runs__rid__subagents_get"
  | "run_timeline_api_v1_runs__rid__timeline_get"
  | "run_visibility_api_v1_runs__rid__visibility_get"
  | "runtime_capabilities_api_v1_runtimes__rid__capabilities_get"
  | "runtime_catalog_api_v1_runtimes__rid__catalog_get"
  | "runtime_compatibility_api_v1_runtimes_compatibility_get"
  | "sandbox_provision_api_v1_sandbox_provision_post"
  | "sandbox_self_check_api_v1_sandbox_self_check_post"
  | "sandbox_status_api_v1_sandbox_status_get"
  | "save_clarification_draft_api_v1_tasks__tid__clarification_draft_put"
  | "save_draft_api_v1_workflow_templates__tid__draft_put"
  | "save_issue_tracker_api_v1_tooling_issue_tracker_put"
  | "search_knowledge_api_v1_me_knowledge_search_get"
  | "search_memory_api_v1_me_memory_search_get"
  | "session_reset_api_v1_runs__rid__session_reset_post"
  | "set_default_runtime_api_v1_runtimes_default_put"
  | "set_freeze_api_v1_control_freeze_post"
  | "set_plan_seed_api_v1_tasks__task_id__plan_seed_post"
  | "set_reviewers_api_v1_tasks__tid__reviewers_post"
  | "set_role_rsi_api_v1_roles__slug__rsi_put"
  | "set_workflow_weight_api_v1_tasks__tid__workflow_weight_post"
  | "similar_lessons_api_v1_lessons__lid__similar_get"
  | "skill_compat_api_v1_skills__sid__compat_get"
  | "skill_versions_api_v1_skills__sid__versions_get"
  | "skip_clarification_api_v1_tasks__tid__clarification_skip_post"
  | "snapshot_gc_api_v1_roles__slug__versions_gc_post"
  | "start_clarification_api_v1_tasks__tid__clarification_start_post"
  | "start_run_api_v1_runs_post"
  | "stop_cycles_api_v1_operations_cycles_stop_post"
  | "stop_publishing_api_v1_operations_publishing_stop_post"
  | "submit_cycle_split_plan_api_v1_workflows__wid__cycle_split_plans_post"
  | "submit_finding_api_v1_tasks__tid__findings__fid__submit_post"
  | "submit_job_route_api_v1_jobs_post"
  | "submit_step_api_v1_workflows__wid__steps__sid__submit_post"
  | "submit_task_api_v1_tasks__tid__submit_post"
  | "submit_working_set_api_v1_slices__sid__working_set_post"
  | "suite_status_api_v1_rsi_suite_status_get"
  | "switch_version_api_v1_roles__slug__versions__version__switch_post"
  | "task_activities_api_v1_tasks__tid__activities_get"
  | "task_bids_api_v1_tasks__tid__bids_get"
  | "task_config_snapshot_api_v1_tasks__tid__config_snapshot_get"
  | "task_diff_api_v1_tasks__tid__diff_get"
  | "task_events_api_v1_tasks__tid__events_get"
  | "task_role_states_api_v1_tasks__tid__role_states_get"
  | "task_role_states_batch_api_v1_tasks_role_states_get"
  | "task_status_summary_api_v1_tasks_status_summary_get"
  | "task_timeline_api_v1_tasks__tid__timeline_get"
  | "terminate_workflow_api_v1_operations_workflows__wid__terminate_post"
  | "test_issue_tracker_api_v1_tooling_issue_tracker_test_post"
  | "test_mcp_server_api_v1_mcp_servers__mid__test_post"
  | "token_summary_api_v1_tokens_get"
  | "topic_repo_list_api_v1_knowledge_topic_repos_get"
  | "transition_api_v1_runtime_proposals__proposal_id__transition_post"
  | "trigger_api_v1_rsi_roles__slug__trigger_get"
  | "unarchive_task_api_v1_tasks__tid__unarchive_post"
  | "unclaim_task_api_v1_tasks__tid__unclaim_post"
  | "undo_supersede_api_v1_lessons__lid__undo_supersede_post"
  | "update_budget_api_v1_budget_put"
  | "update_draft_api_v1_board_drafts__did__patch"
  | "update_feature_flag_api_v1_features__key__put"
  | "update_feature_group_api_v1_features_put"
  | "update_finding_api_v1_tasks__tid__findings__fid__patch"
  | "update_lesson_api_v1_lessons__lid__put"
  | "update_mcp_server_api_v1_mcp_servers__mid__put"
  | "update_member_api_v1_workspaces__ws_id__members__role_slug__patch"
  | "update_planning_feedback_status_api_v1_planning_feedback__anomaly_id__status_post"
  | "update_reminder_api_v1_reminders__rid__put"
  | "update_role_api_v1_roles__slug__put"
  | "update_role_avatar_api_v1_roles__slug__avatar_put"
  | "update_role_catalog_api_v1_roles__slug__catalog_put"
  | "update_role_profile_api_v1_roles__slug__profile_put"
  | "update_role_runtime_api_v1_roles__slug__runtime_put"
  | "update_role_tools_api_v1_roles__slug__tools_put"
  | "update_runtime_api_v1_runtimes__rid__put"
  | "update_skill_api_v1_skills__sid__put"
  | "update_task_deliverable_api_v1_tasks__tid__deliverables__did__patch"
  | "update_task_knowledge_api_v1_tasks__tid__knowledge__kid__patch"
  | "update_workspace_api_v1_workspaces__ws_id__patch"
  | "update_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__patch"
  | "validate_clarification_draft_api_v1_tasks__tid__clarification_draft_validate_post"
  | "validate_draft_api_v1_board_drafts_validate_post"
  | "validate_template_api_v1_workflow_templates__tid__validate_post"
  | "verify_release_api_v1_workflows__wid__releases__release_id__verify_post"
  | "version_diff_api_v1_roles__slug__versions__version__diff_get"
  | "version_performance_api_v1_roles__slug__versions__version__performance_get"
  | "versions_api_v1_workflow_templates__tid__versions_get"
  | "versions_duplicates_api_v1_roles__slug__versions_duplicates_get"
  | "versions_purge_api_v1_roles__slug__versions_purge_post"
  | "versions_summary_api_v1_roles__slug__versions_summary_get"
  | "withdraw_delegation_api_v1_tasks__tid__delegation_withdraw_post"
  | "withdraw_finding_api_v1_tasks__tid__findings__fid__withdraw_post"
  | "withdraw_task_mention_api_v1_tasks__tid__mentions__mention_id__withdraw_post"
  | "workspace_diff_api_v1_workspaces__ws_id__diff_get"
  | "workspace_tree_api_v1_workspaces__ws_id__tree_get"
  | "write_instruction_api_v1_me_instruction_post"
  | "write_note_api_v1_me_notes_post";

export type IdempotencyKind =
  | "idempotent"
  | "keyed"
  | "non_idempotent";

export interface ApiOperationMeta {
  readonly method: string;
  readonly path: string;
  readonly tags: readonly string[];
  readonly summary: string;
  readonly idempotency: IdempotencyKind;
}

export interface OperationRequestBodies {
  "accept_clarification_questions_api_v1_tasks__tid__clarification_questions_accept_post": components["schemas"]["ClarificationAcceptQuestionsIn"] | null;
  "accept_covered_delegation_api_v1_tasks__tid__delegation_accept_covered_post": components["schemas"]["DelegationCloseoutIn"] | null;
  "accept_delegation_api_v1_tasks__tid__delegation_accept_post": never;
  "accept_suggested_repo_api_v1_tasks__tid__knowledge_repos__repo__accept_post": never;
  "ack_human_todo_api_v1_human_todos__todo_id__ack_post": never;
  "ack_inbox_item_api_v1_inbox_ack_post": components["schemas"]["InboxAckIn"];
  "act_on_quality_review_api_v1_tasks__tid__quality_reviews__rid__actions_post": components["schemas"]["ReviewAction"];
  "add_deps_api_v1_tasks__tid__deps_post": components["schemas"]["DepIn"];
  "add_evidence_api_v1_runtime_proposals__proposal_id__evidence_post": components["schemas"]["EvidenceIn"];
  "add_member_api_v1_workspaces__ws_id__members_post": Record<string, unknown>;
  "add_participant_api_v1_workspaces__ws_id__participants_post": Record<string, unknown>;
  "add_reminder_api_v1_reminders_post": Record<string, unknown>;
  "add_suite_item_api_v1_rsi_suite_items_post": Record<string, unknown>;
  "append_memory_api_v1_me_memory_post": components["schemas"]["MemoryAppendIn"];
  "apply_template_api_v1_tasks__task_id__workflow_from_template_post": Record<string, unknown>;
  "approve_action_api_v1_action_cards__cid__approve_post": never;
  "approve_candidate_api_v1_rsi_candidates__candidate_id__approve_post": never;
  "approve_check_job_api_v1_check_jobs__job_id__approve_post": Record<string, unknown> | null;
  "approve_drafts_api_v1_board_drafts_approve_post": components["schemas"]["BoardApproveIn"];
  "approve_lesson_api_v1_lessons__lid__approve_post": components["schemas"]["LessonApproveIn"] | null;
  "approve_poc_job_api_v1_poc_jobs__job_id__approve_post": Record<string, unknown> | null;
  "approve_proposal_api_v1_proposals__pid__approve_post": never;
  "approve_task_knowledge_api_v1_tasks__tid__knowledge__kid__approve_post": never;
  "approve_workflow_revision_api_v1_workflows__wid__approve_post": never;
  "approve_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__approve_post": Record<string, unknown> | null;
  "archive_api_v1_workflow_templates__tid__archive_post": never;
  "archive_completed_tasks_api_v1_tasks_archive_completed_post": never;
  "archive_lesson_api_v1_lessons__lid__archive_post": Record<string, unknown> | null;
  "archive_task_api_v1_tasks__tid__archive_post": never;
  "assign_existing_roles_api_v1_tasks__tid__assign_existing_post": components["schemas"]["TaskAssignExistingIn"];
  "assign_roles_api_v1_tasks__tid__assign_post": components["schemas"]["TaskAssignIn"];
  "auto_create_role_api_v1_roles_auto_post": Record<string, unknown>;
  "bind_context_slot_api_v1_context_slots_bind_post": components["schemas"]["ContextSlotBindIn"];
  "bind_workflow_roles_api_v1_workflows__wid__bind_roles_post": components["schemas"]["BindRolesIn"];
  "bind_working_set_api_v1_slices__sid__working_set_binding_post": components["schemas"]["WorkingSetBindingIn"];
  "cancel_check_job_api_v1_check_jobs__job_id__cancel_post": never;
  "cancel_poc_job_api_v1_poc_jobs__job_id__cancel_post": never;
  "cancel_task_api_v1_tasks__tid__cancel_post": never;
  "card_template_api_v1_knowledge_card_template_get": never;
  "card_validate_api_v1_knowledge_card_validate_post": Record<string, unknown>;
  "check_inbox_api_v1_me_inbox_get": never;
  "claim_task_api_v1_tasks__tid__claim_post": components["schemas"]["ClaimIn"];
  "clarification_versions_api_v1_tasks__tid__clarification_versions_get": never;
  "clear_plan_seed_api_v1_tasks__task_id__plan_seed_delete": never;
  "clear_workflow_weight_api_v1_tasks__tid__workflow_weight_delete": never;
  "clone_role_api_v1_roles__slug__clone_post": never;
  "comment_task_api_v1_tasks__tid__comment_post": components["schemas"]["CommentIn"];
  "commit_inbox_api_v1_me_inbox_commit_post": components["schemas"]["AgentInboxCommitIn"];
  "compact_memory_api_v1_me_memory_compact_post": Record<string, unknown> | null;
  "complete_finding_board_api_v1_tasks__tid__findings_complete_post": components["schemas"]["FindingCompleteIn"];
  "confirm_clarification_api_v1_tasks__tid__clarification_confirm_post": components["schemas"]["ClarificationConfirmIn"];
  "confirm_finding_api_v1_tasks__tid__findings__fid__confirm_post": components["schemas"]["FindingDecisionIn"];
  "confirm_finding_batch_api_v1_tasks__tid__findings_batch_confirm_post": components["schemas"]["FindingBatchIn"] | null;
  "consume_delegation_request_api_v1_delegation_requests__rid__consume_post": never;
  "contest_finding_api_v1_tasks__tid__findings__fid__contest_post": components["schemas"]["FindingDecisionIn"];
  "context_fit_metrics_summary_api_v1_context_fit_metrics_get": never;
  "context_fit_replay_api_v1_context_fit_replay__run_id__get": never;
  "context_manifest_api_v1_runs__rid__context_manifest_get": never;
  "context_note_task_api_v1_tasks__tid__note_post": components["schemas"]["ContextNoteIn"];
  "context_packet_api_v1_runs__rid__context_packet_get": never;
  "control_tick_api_v1_control_tick_post": never;
  "create_action_api_v1_action_cards_post": components["schemas"]["ActionCardCreateIn"];
  "create_check_job_api_v1_check_jobs_post": Record<string, unknown>;
  "create_delegation_request_api_v1_tasks__tid__delegation_requests_post": components["schemas"]["DelegationRequestIn"];
  "create_dispatch_api_v1_tasks__tid__dispatches_post": components["schemas"]["DispatchCreateIn"];
  "create_draft_api_v1_board_drafts_post": components["schemas"]["BoardDraftCreateIn"];
  "create_evaluation_annotation_api_v1_evaluations__evaluation_id__annotations_post": Record<string, unknown>;
  "create_finding_api_v1_tasks__tid__findings_post": components["schemas"]["FindingIn"];
  "create_mcp_server_api_v1_mcp_servers_post": Record<string, unknown>;
  "create_poc_job_api_v1_poc_jobs_post": Record<string, unknown>;
  "create_proposal_api_v1_proposals_post": components["schemas"]["anvil__schemas__ProposalIn"];
  "create_proposal_api_v1_runtime_proposals_post": components["schemas"]["anvil__api__runtime_proposals__ProposalIn"];
  "create_quality_review_api_v1_tasks__tid__quality_reviews_post": components["schemas"]["ReviewRequest"];
  "create_role_api_v1_roles_post": components["schemas"]["RoleIn"];
  "create_skill_api_v1_skills_post": Record<string, unknown>;
  "create_task_api_v1_tasks_post": components["schemas"]["TaskIn"];
  "create_task_deliverable_api_v1_tasks__tid__deliverables_post": components["schemas"]["DeliverableIn"];
  "create_task_knowledge_api_v1_tasks__tid__knowledge_post": components["schemas"]["TaskKnowledgeCreateIn"];
  "create_task_reply_api_v1_tasks__tid__replies_post": components["schemas"]["MentionReplyIn"];
  "create_template_api_v1_workflow_templates_post": Record<string, unknown>;
  "create_workflow_revision_api_v1_workflows__wid__revisions_post": components["schemas"]["WorkflowRevisionIn"];
  "create_workspace_api_v1_workspaces_post": Record<string, unknown>;
  "create_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_post": Record<string, unknown>;
  "decide_context_slot_api_v1_context_slots_decision_post": components["schemas"]["ContextSlotDecisionIn"];
  "decide_step_api_v1_workflows__wid__steps__sid__decide_post": components["schemas"]["StepDecideIn"];
  "decompose_api_v1_board_decompose_post": components["schemas"]["BoardDecomposeIn"];
  "dedupe_config_versions_api_v1_roles__slug__versions_dedupe_config_post": never;
  "delete_finding_api_v1_tasks__tid__findings__fid__delete": never;
  "delete_knowledge_api_v1_me_knowledge__note_id__delete": never;
  "delete_lesson_api_v1_lessons__lid__delete": never;
  "delete_mcp_server_api_v1_mcp_servers__mid__delete": never;
  "delete_reminder_api_v1_reminders__rid__delete": never;
  "delete_role_api_v1_roles__slug__delete": never;
  "delete_runtime_api_v1_runtimes__rid__delete": never;
  "delete_skill_api_v1_skills__sid__delete": never;
  "delete_task_api_v1_tasks__tid__delete": never;
  "delete_task_deliverable_api_v1_tasks__tid__deliverables__did__delete": never;
  "delete_task_knowledge_api_v1_tasks__tid__knowledge__kid__delete": never;
  "delete_template_api_v1_workflow_templates__tid__delete": never;
  "delete_workspace_api_v1_workspaces__ws_id__delete": never;
  "delete_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__delete": never;
  "discover_runtimes_api_v1_runtimes_discover_post": never;
  "dismiss_human_todo_api_v1_human_todos__todo_id__dismiss_post": components["schemas"]["HumanTodoDismissIn"] | null;
  "dismiss_suggested_repo_api_v1_tasks__tid__knowledge_repos__repo__dismiss_post": never;
  "dispatch_task_api_v1_tasks__tid__dispatch_post": never;
  "download_check_job_artifact_api_v1_check_jobs__job_id__artifacts__rel_path__get": never;
  "download_deliverable_archive_api_v1_tasks__tid__deliverables__did__archive_get": never;
  "download_poc_job_artifact_api_v1_poc_jobs__job_id__artifacts__rel_path__get": never;
  "download_replay_log_api_v1_tasks__tid__replay_log_get": never;
  "draft_participants_api_v1_board_drafts__did__participants_get": never;
  "duplicate_api_v1_workflow_templates__tid__duplicate_post": Record<string, unknown>;
  "edit_clarification_brief_api_v1_tasks__tid__clarification_brief_put": components["schemas"]["ClarificationBriefEditIn"];
  "edit_task_mention_api_v1_tasks__tid__mentions__mention_id__patch": components["schemas"]["MentionEditIn"];
  "effective_config_api_v1_roles__slug__effective_config_get": never;
  "enqueue_evaluation_api_v1_rsi_roles__slug__evaluations_post": components["schemas"]["EvalIn"];
  "ensure_baseline_api_v1_roles__slug__versions_baseline_post": never;
  "ensure_onboarding_role_api_v1_roles_onboarding_ensure_post": never;
  "escalate_step_api_v1_workflows__wid__steps__sid__escalate_post": components["schemas"]["StepEscalateIn"];
  "estimate_tools_api_v1_tools_estimate_post": Record<string, unknown>;
  "event_log_api_v1_event_log_get": never;
  "events_api_v1_events_get": never;
  "events_stats_api_v1_events_stats_get": never;
  "expand_role_api_v1_roles_expand_post": Record<string, unknown>;
  "explain_task_knowledge_api_v1_tasks__tid__knowledge_explain_get": never;
  "export_api_v1_runtime_proposals__proposal_id__export_post": never;
  "export_version_api_v1_roles__slug__versions__version__export_get": never;
  "external_submit_finding_api_v1_tasks__tid__findings__fid__external_submit_post": never;
  "external_submit_findings_api_v1_tasks__tid__findings_external_submit_post": Record<string, unknown> | null;
  "false_positive_finding_api_v1_tasks__tid__findings__fid__false_positive_post": components["schemas"]["FindingDecisionIn"];
  "fill_lesson_api_v1_lessons__lid__fill_post": Record<string, unknown>;
  "fill_role_knowledge_api_v1_me_knowledge__note_id__fill_post": Record<string, unknown>;
  "finding_schema_api_v1_tasks__tid__findings_schema_get": never;
  "finding_summary_api_v1_tasks__tid__findings_summary_get": never;
  "fire_now_api_v1_reminders__rid__fire_now_post": never;
  "freeze_all_api_v1_control_freeze_all_post": never;
  "freeze_suite_api_v1_rsi_suite_freeze_post": never;
  "full_reset_api_v1_runs__rid__full_reset_post": never;
  "generate_role_api_v1_roles__slug__generate_post": Record<string, unknown>;
  "get_budget_api_v1_budget_get": never;
  "get_check_job_api_v1_check_jobs__job_id__get": never;
  "get_check_job_evidence_api_v1_check_jobs__job_id__evidence_get": never;
  "get_check_job_log_api_v1_check_jobs__job_id__log_get": never;
  "get_check_job_result_api_v1_check_jobs__job_id__result_get": never;
  "get_check_ledger_api_v1_workflows__wid__check_ledger_get": never;
  "get_check_ledger_rows_api_v1_workflows__wid__check_ledger_rows_get": never;
  "get_clarification_api_v1_tasks__tid__clarification_get": never;
  "get_clarification_ledger_api_v1_tasks__tid__clarification_ledger_get": never;
  "get_cycle_slices_api_v1_workflows__wid__cycles__cid__slices_get": never;
  "get_cycle_split_plan_api_v1_cycle_split_plans__plan_id__get": never;
  "get_default_runtime_api_v1_runtimes_default_get": never;
  "get_deliverable_completeness_api_v1_tasks__tid__deliverables_completeness_get": never;
  "get_diagnostics_api_v1_system_diagnostics_get": never;
  "get_dispatch_decision_api_v1_control_dispatch_decision_get": never;
  "get_dispatch_plan_api_v1_workflows__wid__dispatch_plan_get": never;
  "get_dispatch_plan_api_v1_workflows__wid__explain_get": never;
  "get_dossier_api_v1_workflows__wid__dossier_get": never;
  "get_draft_api_v1_board_drafts__did__get": never;
  "get_entry_materials_api_v1_slices__sid__entry_materials_get": never;
  "get_evaluation_api_v1_rsi_evaluations__run_id__get": never;
  "get_evidence_api_v1_workflows__wid__evidence_get": never;
  "get_execution_cycles_api_v1_workflows__wid__cycles_get": never;
  "get_execution_slices_api_v1_workflows__wid__execution_slices_get": never;
  "get_finding_api_v1_tasks__tid__findings__fid__get": never;
  "get_finding_artifacts_api_v1_tasks__tid__findings__fid__artifacts_get": never;
  "get_freeze_api_v1_control_freeze_get": never;
  "get_graph_api_v1_workflows__wid__graph_get": never;
  "get_hitl_metrics_api_v1_hitl_metrics_get": never;
  "get_human_todo_api_v1_human_todos__todo_id__get": never;
  "get_inbox_api_v1_inbox_get": never;
  "get_invariants_api_v1_system_invariants_get": never;
  "get_issue_tracker_api_v1_tooling_issue_tracker_get": never;
  "get_job_api_v1_jobs__job_id__get": never;
  "get_knowledge_api_v1_me_knowledge__note_id__get": never;
  "get_lesson_api_v1_lessons__lid__get": never;
  "get_markdown_api_v1_runtime_proposals__proposal_id__markdown_get": never;
  "get_mcp_server_api_v1_mcp_servers__mid__get": never;
  "get_me_api_v1_me_get": never;
  "get_meta_api_v1_system_meta_get": never;
  "get_metrics_api_v1_system_metrics_get": never;
  "get_metrics_api_v1_workflows__wid__metrics_get": never;
  "get_operations_status_api_v1_operations_status_get": never;
  "get_packet_api_v1_workflows__wid__steps__sid__packet_get": never;
  "get_poc_job_api_v1_poc_jobs__job_id__get": never;
  "get_poc_job_evidence_api_v1_poc_jobs__job_id__evidence_get": never;
  "get_poc_job_log_api_v1_poc_jobs__job_id__log_get": never;
  "get_principles_api_v1_me_memory_principles_get": never;
  "get_proposal_api_v1_runtime_proposals__proposal_id__get": never;
  "get_reconcile_api_v1_system_reconcile_get": never;
  "get_release_api_v1_workflows__wid__releases__release_id__get": never;
  "get_rework_packets_api_v1_workflows__wid__rework_packets_get": never;
  "get_role_api_v1_roles__slug__get": never;
  "get_run_api_v1_runs__rid__get": never;
  "get_runtime_api_v1_runtimes__rid__get": never;
  "get_runtime_definition_api_v1_runtimes__rid__definition_get": never;
  "get_skill_api_v1_skills__sid__get": never;
  "get_slices_api_v1_workflows__wid__slices_get": never;
  "get_split_plan_context_api_v1_workflows__wid__split_plan_context_get": never;
  "get_task_api_v1_tasks__tid__get": never;
  "get_task_deliverable_file_api_v1_tasks__tid__deliverables__did__file_get": never;
  "get_task_deliverables_api_v1_tasks__tid__deliverables_get": never;
  "get_task_dossier_api_v1_tasks__tid__dossier_get": never;
  "get_task_evaluations_api_v1_tasks__tid__evaluations_get": never;
  "get_task_knowledge_repos_api_v1_tasks__tid__knowledge_repos_get": never;
  "get_task_workflow_api_v1_tasks__tid__workflow_get": never;
  "get_task_workflow_summary_api_v1_tasks__tid__workflow_summary_get": never;
  "get_template_api_v1_workflow_templates__tid__get": never;
  "get_version_api_v1_workflow_templates__tid__versions__version__get": never;
  "get_workflow_api_v1_workflows__wid__get": never;
  "get_workflow_contract_api_v1_workflows__wid__contract_get": never;
  "get_workflow_summary_api_v1_workflows__wid__summary_get": never;
  "get_workflow_weight_api_v1_tasks__tid__workflow_weight_get": never;
  "get_working_set_api_v1_roles__slug__working_set_get": never;
  "get_workspace_api_v1_workspaces__ws_id__get": never;
  "harvest_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_harvest_post": Record<string, unknown>;
  "health_runtime_api_v1_runtimes__rid__health_post": never;
  "heartbeat_task_api_v1_tasks__tid__heartbeat_post": never;
  "import_mcp_api_v1_tooling_import_mcp_post": FormData;
  "import_preview_api_v1_roles_import_preview_post": FormData;
  "import_role_api_v1_roles_import_post": FormData;
  "import_skills_api_v1_tooling_import_skills_post": FormData;
  "import_sources_api_v1_workflow_templates_import_sources_get": never;
  "import_template_api_v1_workflow_templates_import_post": Record<string, unknown>;
  "import_workspace_brief_api_v1_tasks__tid__clarification_import_post": components["schemas"]["ClarificationImportIn"];
  "instantiate_cycle_slices_api_v1_cycle_split_plans__plan_id__instantiate_post": never;
  "knowledge_index_api_v1_me_knowledge_index_get": never;
  "knowledge_library_stats_api_v1_knowledge_stats_get": never;
  "knowledge_quality_summary_api_v1_knowledge_quality_summary_get": never;
  "knowledge_review_candidates_api_v1_knowledge_review_candidates_get": never;
  "lesson_consolidation_apply_api_v1_lessons_consolidation_apply_post": never;
  "lesson_consolidation_dry_run_api_v1_lessons_consolidation_dry_run_get": never;
  "lesson_consolidation_review_api_v1_lessons_consolidation_review_post": components["schemas"]["LessonConsolidationReviewIn"];
  "lesson_health_api_v1_lessons_health_get": never;
  "list_actions_api_v1_action_cards_get": never;
  "list_audit_api_v1_audit_get": never;
  "list_candidates_api_v1_rsi_candidates_get": never;
  "list_candidates_api_v1_workflows__wid__candidates_get": never;
  "list_check_job_artifacts_api_v1_check_jobs__job_id__artifacts_get": never;
  "list_check_jobs_api_v1_check_jobs_get": never;
  "list_children_api_v1_tasks__tid__children_get": never;
  "list_context_slots_api_v1_context_slots_get": never;
  "list_cycle_split_plans_api_v1_workflows__wid__cycle_split_plans_get": never;
  "list_cycle_working_sets_api_v1_cycles__cid__working_sets_get": never;
  "list_decisions_api_v1_tasks__tid__decisions_get": never;
  "list_delegation_requests_api_v1_tasks__tid__delegation_requests_get": never;
  "list_delegations_api_v1_tasks__tid__delegations_get": never;
  "list_deliverable_entries_api_v1_tasks__tid__deliverables__did__entries_get": never;
  "list_dispatches_api_v1_tasks__tid__dispatches_get": never;
  "list_drafts_api_v1_board_drafts_get": never;
  "list_evaluations_api_v1_rsi_roles__slug__evaluations_get": never;
  "list_feature_flags_api_v1_features_get": never;
  "list_findings_api_v1_tasks__tid__findings_get": never;
  "list_flat_slices_api_v1_workflows__wid__flat_slices_get": never;
  "list_human_todos_api_v1_human_todos_get": never;
  "list_jobs_api_v1_jobs_get": never;
  "list_knowledge_cards_api_v1_knowledge_cards_get": never;
  "list_leases_api_v1_tasks__tid__leases_get": never;
  "list_lessons_api_v1_lessons_get": never;
  "list_mcp_servers_api_v1_mcp_servers_get": never;
  "list_members_api_v1_workspaces__ws_id__members_get": never;
  "list_participants_api_v1_workspaces__ws_id__participants_get": never;
  "list_pending_lessons_api_v1_lessons_pending_get": never;
  "list_poc_job_artifacts_api_v1_poc_jobs__job_id__artifacts_get": never;
  "list_poc_jobs_api_v1_poc_jobs_get": never;
  "list_proposals_api_v1_proposals_get": never;
  "list_proposals_api_v1_runtime_proposals_get": never;
  "list_quality_reviews_api_v1_tasks__tid__quality_reviews_get": never;
  "list_releases_api_v1_workflows__wid__releases_get": never;
  "list_reminders_api_v1_reminders_get": never;
  "list_role_runtimes_api_v1_roles_runtime_get": never;
  "list_roles_api_v1_roles_get": never;
  "list_runs_api_v1_runs_get": never;
  "list_runtime_circuits_api_v1_control_runtime_circuits_get": never;
  "list_runtime_models_api_v1_runtimes__rid__models_get": never;
  "list_runtimes_api_v1_runtimes_get": never;
  "list_skills_api_v1_skills_get": never;
  "list_task_knowledge_api_v1_tasks__tid__knowledge_get": never;
  "list_task_knowledge_cards_api_v1_knowledge_task_cards_get": never;
  "list_task_planning_feedback_api_v1_tasks__task_id__planning_feedback_get": never;
  "list_task_rework_packets_api_v1_tasks__tid__rework_packets_get": never;
  "list_task_subagents_api_v1_tasks__tid__subagents_get": never;
  "list_task_workflows_api_v1_tasks__tid__workflows_get": never;
  "list_tasks_api_v1_tasks_get": never;
  "list_tasks_page_api_v1_tasks_page_get": never;
  "list_templates_api_v1_board_templates_get": never;
  "list_templates_api_v1_workflow_templates_get": never;
  "list_tool_presets_api_v1_tools_presets_get": never;
  "list_work_items_api_v1_work_items_get": never;
  "list_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_get": never;
  "list_workspaces_api_v1_workspaces_get": never;
  "mcp_server_tools_api_v1_mcp_servers__mid__tools_get": never;
  "mention_task_api_v1_tasks__tid__mention_post": components["schemas"]["MentionIn"];
  "merge_workspace_api_v1_workspaces__ws_id__merge_post": Record<string, unknown>;
  "message_role_api_v1_roles__slug__message_post": Record<string, unknown>;
  "migrate_v2_api_v1_workflow_templates__tid__migrate_v2_post": Record<string, unknown>;
  "observations_api_v1_rsi_roles__slug__observations_get": never;
  "patch_task_api_v1_tasks__tid__patch": components["schemas"]["TaskPatch"];
  "pause_workflow_api_v1_operations_workflows__wid__pause_post": components["schemas"]["OperationActionIn"] | null;
  "plan_step_api_v1_workflows__wid__steps__sid__plan_post": components["schemas"]["StepPlanIn"];
  "plan_task_api_v1_tasks__tid__plan_post": never;
  "post_frontend_metrics_api_v1_system_frontend_metrics_post": components["schemas"]["FrontendChainMetricsIn"];
  "preview_apply_api_v1_workflow_templates__tid__preview_apply_post": Record<string, unknown>;
  "preview_finding_batch_api_v1_tasks__tid__findings_batch_preview_post": components["schemas"]["FindingBatchIn"] | null;
  "preview_workflow_revision_api_v1_workflows__wid__revisions_preview_post": components["schemas"]["WorkflowRevisionIn"];
  "preview_workspace_brief_api_v1_tasks__tid__clarification_workspace_brief_get": never;
  "probe_runtime_api_v1_runtimes__rid__probe_post": never;
  "promote_task_knowledge_api_v1_tasks__tid__knowledge__kid__promote_post": components["schemas"]["TaskKnowledgePromoteIn"];
  "propose_lesson_api_v1_lessons_pending_post": components["schemas"]["LessonIn"];
  "publish_api_v1_workflow_templates__tid__publish_post": Record<string, unknown>;
  "publish_cycle_split_plan_api_v1_cycle_split_plans__plan_id__publish_post": never;
  "publish_role_api_v1_roles__slug__publish_post": Record<string, unknown> | null;
  "publish_status_api_v1_roles__slug__publish_get": never;
  "put_principles_api_v1_me_memory_principles_put": Record<string, unknown>;
  "put_runtime_definition_api_v1_runtimes__rid__definition_put": Record<string, unknown>;
  "reap_context_slots_api_v1_context_slots_reap_post": components["schemas"]["ContextSlotReapIn"] | null;
  "reauto_task_knowledge_repos_api_v1_tasks__tid__knowledge_repos_auto_post": never;
  "rebuild_dossier_api_v1_workflows__wid__dossier_rebuild_post": never;
  "record_acceptance_evidence_api_v1_workflows__wid__evidence_acceptance_post": Record<string, unknown>;
  "record_agent_evidence_api_v1_workflows__wid__evidence_agent_post": Record<string, unknown>;
  "record_entry_material_delivery_api_v1_slices__sid__entry_material_deliveries_post": components["schemas"]["EntryMaterialDeliveryIn"];
  "record_entry_material_read_api_v1_slices__sid__entry_material_reads_post": components["schemas"]["EntryMaterialReadIn"];
  "recover_human_todo_api_v1_human_todos__todo_id__recover_post": components["schemas"]["HumanTodoRecoverIn"];
  "refresh_packet_api_v1_workflows__wid__steps__sid__packet_refresh_post": never;
  "register_candidate_api_v1_workflows__wid__candidates_post": Record<string, unknown>;
  "register_runtime_api_v1_runtimes_post": components["schemas"]["RuntimeIn"];
  "reindex_all_api_v1_knowledge_reindex_post": Record<string, unknown> | null;
  "reindex_knowledge_api_v1_me_knowledge_reindex_post": Record<string, unknown> | null;
  "reject_action_api_v1_action_cards__cid__reject_post": never;
  "reject_candidate_api_v1_rsi_candidates__candidate_id__reject_post": never;
  "reject_check_job_api_v1_check_jobs__job_id__reject_post": Record<string, unknown> | null;
  "reject_delegation_api_v1_tasks__tid__delegation_reject_post": components["schemas"]["DelegationRejectIn"];
  "reject_draft_api_v1_board_drafts_reject_post": components["schemas"]["BoardRejectIn"];
  "reject_lesson_api_v1_lessons__lid__reject_post": never;
  "reject_poc_job_api_v1_poc_jobs__job_id__reject_post": Record<string, unknown> | null;
  "reject_proposal_api_v1_proposals__pid__reject_post": never;
  "reject_workflow_revision_api_v1_workflows__wid__reject_post": components["schemas"]["WorkflowRejectIn"] | null;
  "reject_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__reject_post": Record<string, unknown> | null;
  "release_candidate_api_v1_workflows__wid__releases_post": Record<string, unknown>;
  "release_reservations_api_v1_tasks__tid__reservations_delete": components["schemas"]["WorkflowReservationsIn"];
  "release_run_api_v1_runs__rid__delete": never;
  "remove_member_api_v1_workspaces__ws_id__members__role_slug__delete": never;
  "remove_participant_api_v1_workspaces__ws_id__participants__role_slug__delete": never;
  "remove_reviewer_api_v1_tasks__tid__reviewers__role__delete": never;
  "reopen_finding_api_v1_tasks__tid__findings__fid__reopen_post": components["schemas"]["FindingDecisionIn"];
  "reopen_finding_board_api_v1_tasks__tid__findings_reopen_post": components["schemas"]["FindingDecisionIn"];
  "reopen_task_api_v1_tasks__tid__reopen_post": never;
  "repair_reconcile_api_v1_system_reconcile_repair_post": Record<string, unknown>;
  "replan_step_api_v1_workflows__wid__steps__sid__replan_post": components["schemas"]["StepReplanIn"];
  "reply_to_mention_api_v1_mentions__mention_id__reply_post": components["schemas"]["MentionReplyIn"];
  "repo_card_approve_api_v1_knowledge_repo_cards__card_id__approve_post": Record<string, unknown> | null;
  "repo_card_clean_api_v1_knowledge_repo_cards__card_id__clean_post": Record<string, unknown> | null;
  "repo_card_create_api_v1_knowledge_repos__repo__cards_post": Record<string, unknown>;
  "repo_card_feedback_api_v1_knowledge_repo_cards__card_id__feedback_post": Record<string, unknown>;
  "repo_card_queue_api_v1_knowledge_repo_cards_get": never;
  "repo_card_reject_api_v1_knowledge_repo_cards__card_id__reject_post": never;
  "repo_card_review_api_v1_knowledge_repo_cards__card_id__review_post": Record<string, unknown>;
  "repo_card_to_channel_api_v1_knowledge_repo_cards__card_id__to_channel_post": Record<string, unknown>;
  "repo_card_to_shared_api_v1_knowledge_repo_cards__card_id__to_shared_post": never;
  "repo_card_update_api_v1_knowledge_repo_cards__card_id__patch": Record<string, unknown>;
  "repo_cards_api_v1_knowledge_repos__repo__cards_get": never;
  "repo_create_api_v1_knowledge_repos_post": Record<string, unknown>;
  "repo_list_api_v1_knowledge_repos_get": never;
  "repo_lock_api_v1_knowledge_repos__repo__lock_post": Record<string, unknown>;
  "repo_merge_api_v1_knowledge_repos__repo__merge_post": Record<string, unknown>;
  "repo_profile_api_v1_knowledge_repos__repo__get": never;
  "repo_refresh_api_v1_knowledge_repos_refresh_post": never;
  "repo_rename_api_v1_knowledge_repos__repo__rename_post": Record<string, unknown>;
  "repo_stats_api_v1_knowledge_repos_stats_get": never;
  "repo_suggest_api_v1_knowledge_repos_suggest_post": components["schemas"]["SuggestIn"];
  "request_finding_changes_api_v1_tasks__tid__findings__fid__request_changes_post": components["schemas"]["FindingDecisionIn"];
  "request_lesson_completion_api_v1_lessons__lid__request_completion_post": never;
  "request_role_knowledge_completion_api_v1_me_knowledge__note_id__request_completion_post": never;
  "reserve_paths_api_v1_tasks__tid__reservations_post": components["schemas"]["WorkflowReservationsIn"];
  "reset_feature_flag_api_v1_features__key__delete": never;
  "reset_my_session_api_v1_me_session_reset_post": Record<string, unknown>;
  "reset_role_session_api_v1_roles__slug__session_reset_post": never;
  "reset_tokens_api_v1_tokens_reset_post": never;
  "resolve_clarification_question_api_v1_tasks__tid__clarification_questions_resolve_post": components["schemas"]["ClarificationResolveQuestionIn"];
  "resolve_human_todo_api_v1_human_todos__todo_id__resolve_post": components["schemas"]["HumanTodoResolveIn"] | null;
  "resolve_workspace_knowledge_conflicts_api_v1_workspaces__ws_id__knowledge__kid__resolve_conflicts_post": never;
  "restart_run_api_v1_runs__rid__restart_post": never;
  "restart_workflow_api_v1_tasks__tid__workflow_restart_post": components["schemas"]["WorkflowRestartIn"];
  "restore_config_api_v1_roles__slug__versions__version__restore_config_post": never;
  "restore_lesson_api_v1_lessons__lid__restore_post": never;
  "resubmit_finding_api_v1_tasks__tid__findings__fid__resubmit_post": never;
  "resume_all_api_v1_control_resume_all_post": never;
  "resume_cycles_api_v1_operations_cycles_resume_post": components["schemas"]["OperationActionIn"] | null;
  "resume_publishing_api_v1_operations_publishing_resume_post": components["schemas"]["OperationActionIn"] | null;
  "resume_runtime_circuit_api_v1_control_runtime_circuits__runtime_id__resume_post": Record<string, unknown> | null;
  "retro_api_v1_rsi_roles__slug__retro_post": components["schemas"]["RetroIn"];
  "retry_job_api_v1_jobs__job_id__retry_post": never;
  "retry_step_api_v1_workflows__wid__steps__sid__retry_post": never;
  "review_step_api_v1_workflows__wid__steps__sid__review_post": components["schemas"]["StepReviewIn"];
  "review_task_api_v1_tasks__tid__review_post": components["schemas"]["ReviewIn"];
  "review_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_review_get": never;
  "role_catalog_api_v1_roles__slug__catalog_get": never;
  "role_evaluations_api_v1_roles__slug__evaluations_get": never;
  "role_home_api_v1_roles__slug__home_get": never;
  "role_home_file_api_v1_roles__slug__home_file_get": never;
  "role_home_history_api_v1_roles__slug__home_history_get": never;
  "role_metrics_api_v1_roles__slug__metrics_get": never;
  "role_profile_api_v1_roles__slug__profile_get": never;
  "role_runtime_api_v1_roles__slug__runtime_get": never;
  "role_subagents_api_v1_roles__slug__subagents_get": never;
  "role_tools_api_v1_roles__slug__tools_get": never;
  "role_versions_api_v1_roles__slug__versions_get": never;
  "rollback_api_v1_workflow_templates__tid__rollback_post": Record<string, unknown>;
  "rollback_role_api_v1_operations_roles__slug__rollback__version__post": components["schemas"]["OperationActionIn"] | null;
  "rollback_role_api_v1_roles__slug__rollback__version__post": never;
  "rsi_backfill_api_v1_rsi_roles__slug__backfill_post": never;
  "rsi_status_api_v1_rsi_roles__slug__status_get": never;
  "run_log_api_v1_runs__rid__log_get": never;
  "run_sandbox_api_v1_runs__rid__sandbox_get": never;
  "run_snapshot_api_v1_runs__rid__snapshot_get": never;
  "run_subagents_api_v1_runs__rid__subagents_get": never;
  "run_timeline_api_v1_runs__rid__timeline_get": never;
  "run_visibility_api_v1_runs__rid__visibility_get": never;
  "runtime_capabilities_api_v1_runtimes__rid__capabilities_get": never;
  "runtime_catalog_api_v1_runtimes__rid__catalog_get": never;
  "runtime_compatibility_api_v1_runtimes_compatibility_get": never;
  "sandbox_provision_api_v1_sandbox_provision_post": Record<string, unknown> | null;
  "sandbox_self_check_api_v1_sandbox_self_check_post": Record<string, unknown> | null;
  "sandbox_status_api_v1_sandbox_status_get": never;
  "save_clarification_draft_api_v1_tasks__tid__clarification_draft_put": components["schemas"]["ClarificationDraftIn"];
  "save_draft_api_v1_workflow_templates__tid__draft_put": Record<string, unknown>;
  "save_issue_tracker_api_v1_tooling_issue_tracker_put": Record<string, unknown>;
  "search_knowledge_api_v1_me_knowledge_search_get": never;
  "search_memory_api_v1_me_memory_search_get": never;
  "session_reset_api_v1_runs__rid__session_reset_post": never;
  "set_default_runtime_api_v1_runtimes_default_put": Record<string, unknown>;
  "set_freeze_api_v1_control_freeze_post": Record<string, unknown>;
  "set_plan_seed_api_v1_tasks__task_id__plan_seed_post": Record<string, unknown>;
  "set_reviewers_api_v1_tasks__tid__reviewers_post": components["schemas"]["ReviewersIn"];
  "set_role_rsi_api_v1_roles__slug__rsi_put": components["schemas"]["RoleRsiIn"];
  "set_workflow_weight_api_v1_tasks__tid__workflow_weight_post": components["schemas"]["WorkflowWeightIn"];
  "similar_lessons_api_v1_lessons__lid__similar_get": never;
  "skill_compat_api_v1_skills__sid__compat_get": never;
  "skill_versions_api_v1_skills__sid__versions_get": never;
  "skip_clarification_api_v1_tasks__tid__clarification_skip_post": components["schemas"]["ClarificationSkipIn"] | null;
  "snapshot_gc_api_v1_roles__slug__versions_gc_post": components["schemas"]["GcIn"] | null;
  "start_clarification_api_v1_tasks__tid__clarification_start_post": components["schemas"]["ClarificationStartIn"] | null;
  "start_run_api_v1_runs_post": Record<string, unknown>;
  "stop_cycles_api_v1_operations_cycles_stop_post": components["schemas"]["OperationActionIn"] | null;
  "stop_publishing_api_v1_operations_publishing_stop_post": components["schemas"]["OperationActionIn"] | null;
  "submit_cycle_split_plan_api_v1_workflows__wid__cycle_split_plans_post": components["schemas"]["CycleSplitPlanIn"];
  "submit_finding_api_v1_tasks__tid__findings__fid__submit_post": never;
  "submit_job_route_api_v1_jobs_post": Record<string, unknown>;
  "submit_step_api_v1_workflows__wid__steps__sid__submit_post": components["schemas"]["StepSubmitIn"];
  "submit_task_api_v1_tasks__tid__submit_post": components["schemas"]["SubmitIn"];
  "submit_working_set_api_v1_slices__sid__working_set_post": components["schemas"]["WorkingSetSubmitIn"];
  "suite_status_api_v1_rsi_suite_status_get": never;
  "switch_version_api_v1_roles__slug__versions__version__switch_post": never;
  "task_activities_api_v1_tasks__tid__activities_get": never;
  "task_bids_api_v1_tasks__tid__bids_get": never;
  "task_config_snapshot_api_v1_tasks__tid__config_snapshot_get": never;
  "task_diff_api_v1_tasks__tid__diff_get": never;
  "task_events_api_v1_tasks__tid__events_get": never;
  "task_role_states_api_v1_tasks__tid__role_states_get": never;
  "task_role_states_batch_api_v1_tasks_role_states_get": never;
  "task_status_summary_api_v1_tasks_status_summary_get": never;
  "task_timeline_api_v1_tasks__tid__timeline_get": never;
  "terminate_workflow_api_v1_operations_workflows__wid__terminate_post": components["schemas"]["OperationActionIn"] | null;
  "test_issue_tracker_api_v1_tooling_issue_tracker_test_post": Record<string, unknown> | null;
  "test_mcp_server_api_v1_mcp_servers__mid__test_post": never;
  "token_summary_api_v1_tokens_get": never;
  "topic_repo_list_api_v1_knowledge_topic_repos_get": never;
  "transition_api_v1_runtime_proposals__proposal_id__transition_post": components["schemas"]["TransitionIn"];
  "trigger_api_v1_rsi_roles__slug__trigger_get": never;
  "unarchive_task_api_v1_tasks__tid__unarchive_post": never;
  "unclaim_task_api_v1_tasks__tid__unclaim_post": never;
  "undo_supersede_api_v1_lessons__lid__undo_supersede_post": never;
  "update_budget_api_v1_budget_put": Record<string, unknown>;
  "update_draft_api_v1_board_drafts__did__patch": components["schemas"]["BoardDraftUpdateIn"];
  "update_feature_flag_api_v1_features__key__put": components["schemas"]["FlagUpdate"];
  "update_feature_group_api_v1_features_put": components["schemas"]["FlagGroupUpdate"];
  "update_finding_api_v1_tasks__tid__findings__fid__patch": components["schemas"]["FindingPatch"];
  "update_lesson_api_v1_lessons__lid__put": Record<string, unknown>;
  "update_mcp_server_api_v1_mcp_servers__mid__put": Record<string, unknown>;
  "update_member_api_v1_workspaces__ws_id__members__role_slug__patch": Record<string, unknown>;
  "update_planning_feedback_status_api_v1_planning_feedback__anomaly_id__status_post": components["schemas"]["PlanningFeedbackStatusIn"];
  "update_reminder_api_v1_reminders__rid__put": Record<string, unknown>;
  "update_role_api_v1_roles__slug__put": components["schemas"]["RoleIn"];
  "update_role_avatar_api_v1_roles__slug__avatar_put": Record<string, unknown>;
  "update_role_catalog_api_v1_roles__slug__catalog_put": Record<string, unknown>;
  "update_role_profile_api_v1_roles__slug__profile_put": Record<string, unknown>;
  "update_role_runtime_api_v1_roles__slug__runtime_put": Record<string, unknown>;
  "update_role_tools_api_v1_roles__slug__tools_put": components["schemas"]["ToolsIn"];
  "update_runtime_api_v1_runtimes__rid__put": components["schemas"]["RuntimeIn"];
  "update_skill_api_v1_skills__sid__put": Record<string, unknown>;
  "update_task_deliverable_api_v1_tasks__tid__deliverables__did__patch": components["schemas"]["DeliverablePatch"];
  "update_task_knowledge_api_v1_tasks__tid__knowledge__kid__patch": components["schemas"]["TaskKnowledgeUpdateIn"];
  "update_workspace_api_v1_workspaces__ws_id__patch": Record<string, unknown>;
  "update_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__patch": Record<string, unknown>;
  "validate_clarification_draft_api_v1_tasks__tid__clarification_draft_validate_post": components["schemas"]["ClarificationDraftIn"];
  "validate_draft_api_v1_board_drafts_validate_post": components["schemas"]["BoardDraftValidateIn"];
  "validate_template_api_v1_workflow_templates__tid__validate_post": Record<string, unknown>;
  "verify_release_api_v1_workflows__wid__releases__release_id__verify_post": never;
  "version_diff_api_v1_roles__slug__versions__version__diff_get": never;
  "version_performance_api_v1_roles__slug__versions__version__performance_get": never;
  "versions_api_v1_workflow_templates__tid__versions_get": never;
  "versions_duplicates_api_v1_roles__slug__versions_duplicates_get": never;
  "versions_purge_api_v1_roles__slug__versions_purge_post": components["schemas"]["PurgeIn"];
  "versions_summary_api_v1_roles__slug__versions_summary_get": never;
  "withdraw_delegation_api_v1_tasks__tid__delegation_withdraw_post": components["schemas"]["DelegationCloseoutIn"] | null;
  "withdraw_finding_api_v1_tasks__tid__findings__fid__withdraw_post": components["schemas"]["FindingDecisionIn"];
  "withdraw_task_mention_api_v1_tasks__tid__mentions__mention_id__withdraw_post": never;
  "workspace_diff_api_v1_workspaces__ws_id__diff_get": never;
  "workspace_tree_api_v1_workspaces__ws_id__tree_get": never;
  "write_instruction_api_v1_me_instruction_post": components["schemas"]["InstructionIn"];
  "write_note_api_v1_me_notes_post": components["schemas"]["NoteWriteIn"];
}

export interface OperationResponses {
  "accept_clarification_questions_api_v1_tasks__tid__clarification_questions_accept_post": components["schemas"]["ClarificationStateOut"];
  "accept_covered_delegation_api_v1_tasks__tid__delegation_accept_covered_post": components["schemas"]["TaskOut"];
  "accept_delegation_api_v1_tasks__tid__delegation_accept_post": components["schemas"]["TaskOut"];
  "accept_suggested_repo_api_v1_tasks__tid__knowledge_repos__repo__accept_post": components["schemas"]["TaskKnowledgeReposOut"];
  "ack_human_todo_api_v1_human_todos__todo_id__ack_post": components["schemas"]["HumanTodoAckOut"];
  "ack_inbox_item_api_v1_inbox_ack_post": components["schemas"]["InboxAckOut"];
  "act_on_quality_review_api_v1_tasks__tid__quality_reviews__rid__actions_post": components["schemas"]["QualityReview"];
  "add_deps_api_v1_tasks__tid__deps_post": components["schemas"]["TaskOut"];
  "add_evidence_api_v1_runtime_proposals__proposal_id__evidence_post": components["schemas"]["RuntimeProposalOut"];
  "add_member_api_v1_workspaces__ws_id__members_post": Array<components["schemas"]["MemberOut"]>;
  "add_participant_api_v1_workspaces__ws_id__participants_post": Array<components["schemas"]["ParticipantOut"]>;
  "add_reminder_api_v1_reminders_post": components["schemas"]["ReminderOut"];
  "add_suite_item_api_v1_rsi_suite_items_post": components["schemas"]["SuiteItemOut"];
  "append_memory_api_v1_me_memory_post": components["schemas"]["MemoryAppendOut"];
  "apply_template_api_v1_tasks__task_id__workflow_from_template_post": components["schemas"]["TemplateApplyOut"];
  "approve_action_api_v1_action_cards__cid__approve_post": components["schemas"]["ActionCardOut"];
  "approve_candidate_api_v1_rsi_candidates__candidate_id__approve_post": components["schemas"]["RsiApproveOut"];
  "approve_check_job_api_v1_check_jobs__job_id__approve_post": components["schemas"]["SandboxJobOut"];
  "approve_drafts_api_v1_board_drafts_approve_post": components["schemas"]["BoardApproveOut"];
  "approve_lesson_api_v1_lessons__lid__approve_post": components["schemas"]["LessonOut"];
  "approve_poc_job_api_v1_poc_jobs__job_id__approve_post": components["schemas"]["SandboxJobOut"];
  "approve_proposal_api_v1_proposals__pid__approve_post": components["schemas"]["ProposalOut"];
  "approve_task_knowledge_api_v1_tasks__tid__knowledge__kid__approve_post": components["schemas"]["TaskKnowledgeOut"];
  "approve_workflow_revision_api_v1_workflows__wid__approve_post": Record<string, unknown>;
  "approve_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__approve_post": components["schemas"]["WorkspaceKnowledgeOut"];
  "archive_api_v1_workflow_templates__tid__archive_post": components["schemas"]["WorkflowTemplateOut"];
  "archive_completed_tasks_api_v1_tasks_archive_completed_post": components["schemas"]["ArchiveCompletedOut"];
  "archive_lesson_api_v1_lessons__lid__archive_post": components["schemas"]["LessonOut"];
  "archive_task_api_v1_tasks__tid__archive_post": components["schemas"]["TaskOut"];
  "assign_existing_roles_api_v1_tasks__tid__assign_existing_post": components["schemas"]["PlannerRunOut"];
  "assign_roles_api_v1_tasks__tid__assign_post": components["schemas"]["TaskOut"];
  "auto_create_role_api_v1_roles_auto_post": components["schemas"]["RoleOut"];
  "bind_context_slot_api_v1_context_slots_bind_post": components["schemas"]["ContextSlotBindOut"];
  "bind_workflow_roles_api_v1_workflows__wid__bind_roles_post": Record<string, unknown>;
  "bind_working_set_api_v1_slices__sid__working_set_binding_post": Record<string, unknown>;
  "cancel_check_job_api_v1_check_jobs__job_id__cancel_post": components["schemas"]["SandboxJobOut"];
  "cancel_poc_job_api_v1_poc_jobs__job_id__cancel_post": components["schemas"]["SandboxJobOut"];
  "cancel_task_api_v1_tasks__tid__cancel_post": components["schemas"]["TaskOut"];
  "card_template_api_v1_knowledge_card_template_get": components["schemas"]["CardTemplateOut"];
  "card_validate_api_v1_knowledge_card_validate_post": components["schemas"]["CardValidateOut"];
  "check_inbox_api_v1_me_inbox_get": components["schemas"]["AgentInboxOut"];
  "claim_task_api_v1_tasks__tid__claim_post": components["schemas"]["TaskOut"];
  "clarification_versions_api_v1_tasks__tid__clarification_versions_get": Array<Record<string, unknown>>;
  "clear_plan_seed_api_v1_tasks__task_id__plan_seed_delete": void;
  "clear_workflow_weight_api_v1_tasks__tid__workflow_weight_delete": components["schemas"]["TaskWeightOut"];
  "clone_role_api_v1_roles__slug__clone_post": components["schemas"]["RoleOut"];
  "comment_task_api_v1_tasks__tid__comment_post": components["schemas"]["TaskOut"];
  "commit_inbox_api_v1_me_inbox_commit_post": components["schemas"]["AgentInboxCommitOut"];
  "compact_memory_api_v1_me_memory_compact_post": components["schemas"]["MemoryCompactOut"];
  "complete_finding_board_api_v1_tasks__tid__findings_complete_post": components["schemas"]["FindingBoardOut"];
  "confirm_clarification_api_v1_tasks__tid__clarification_confirm_post": components["schemas"]["PlannerRunOut"];
  "confirm_finding_api_v1_tasks__tid__findings__fid__confirm_post": components["schemas"]["FindingOut"];
  "confirm_finding_batch_api_v1_tasks__tid__findings_batch_confirm_post": components["schemas"]["FindingBatchOut"];
  "consume_delegation_request_api_v1_delegation_requests__rid__consume_post": components["schemas"]["TaskOut"];
  "contest_finding_api_v1_tasks__tid__findings__fid__contest_post": components["schemas"]["FindingOut"];
  "context_fit_metrics_summary_api_v1_context_fit_metrics_get": components["schemas"]["ContextFitMetricsOut"];
  "context_fit_replay_api_v1_context_fit_replay__run_id__get": components["schemas"]["ContextFitReplayOut"];
  "context_manifest_api_v1_runs__rid__context_manifest_get": Array<components["schemas"]["ContextManifestOut"]>;
  "context_note_task_api_v1_tasks__tid__note_post": components["schemas"]["TaskOut"];
  "context_packet_api_v1_runs__rid__context_packet_get": components["schemas"]["ContextManifestOut"];
  "control_tick_api_v1_control_tick_post": components["schemas"]["TickOut"];
  "create_action_api_v1_action_cards_post": components["schemas"]["ActionCardOut"];
  "create_check_job_api_v1_check_jobs_post": components["schemas"]["SandboxJobOut"];
  "create_delegation_request_api_v1_tasks__tid__delegation_requests_post": components["schemas"]["DelegationRequestOut"];
  "create_dispatch_api_v1_tasks__tid__dispatches_post": components["schemas"]["TaskDispatchOut"];
  "create_draft_api_v1_board_drafts_post": components["schemas"]["BoardDraftOut"];
  "create_evaluation_annotation_api_v1_evaluations__evaluation_id__annotations_post": components["schemas"]["RoleEvaluationAnnotationOut"];
  "create_finding_api_v1_tasks__tid__findings_post": components["schemas"]["FindingOut"];
  "create_mcp_server_api_v1_mcp_servers_post": components["schemas"]["McpServerOut"];
  "create_poc_job_api_v1_poc_jobs_post": components["schemas"]["SandboxJobOut"];
  "create_proposal_api_v1_proposals_post": components["schemas"]["ProposalOut"];
  "create_proposal_api_v1_runtime_proposals_post": components["schemas"]["RuntimeProposalOut"];
  "create_quality_review_api_v1_tasks__tid__quality_reviews_post": components["schemas"]["QualityReview"];
  "create_role_api_v1_roles_post": components["schemas"]["RoleOut"];
  "create_skill_api_v1_skills_post": components["schemas"]["SkillOut"];
  "create_task_api_v1_tasks_post": components["schemas"]["TaskOut"];
  "create_task_deliverable_api_v1_tasks__tid__deliverables_post": components["schemas"]["DeliverableOut"];
  "create_task_knowledge_api_v1_tasks__tid__knowledge_post": components["schemas"]["TaskKnowledgeOut"];
  "create_task_reply_api_v1_tasks__tid__replies_post": components["schemas"]["MentionReplyOut"];
  "create_template_api_v1_workflow_templates_post": components["schemas"]["WorkflowTemplateOut"];
  "create_workflow_revision_api_v1_workflows__wid__revisions_post": components["schemas"]["BoardDraftOut"];
  "create_workspace_api_v1_workspaces_post": components["schemas"]["ChannelOut"];
  "create_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_post": components["schemas"]["WorkspaceKnowledgeOut"];
  "decide_context_slot_api_v1_context_slots_decision_post": components["schemas"]["ContextSlotDecisionOut"];
  "decide_step_api_v1_workflows__wid__steps__sid__decide_post": components["schemas"]["WorkflowOut"];
  "decompose_api_v1_board_decompose_post": components["schemas"]["BoardDraftOut"];
  "dedupe_config_versions_api_v1_roles__slug__versions_dedupe_config_post": components["schemas"]["RoleDedupeOut"];
  "delete_finding_api_v1_tasks__tid__findings__fid__delete": void;
  "delete_knowledge_api_v1_me_knowledge__note_id__delete": void;
  "delete_lesson_api_v1_lessons__lid__delete": void;
  "delete_mcp_server_api_v1_mcp_servers__mid__delete": void;
  "delete_reminder_api_v1_reminders__rid__delete": void;
  "delete_role_api_v1_roles__slug__delete": void;
  "delete_runtime_api_v1_runtimes__rid__delete": void;
  "delete_skill_api_v1_skills__sid__delete": void;
  "delete_task_api_v1_tasks__tid__delete": void;
  "delete_task_deliverable_api_v1_tasks__tid__deliverables__did__delete": void;
  "delete_task_knowledge_api_v1_tasks__tid__knowledge__kid__delete": void;
  "delete_template_api_v1_workflow_templates__tid__delete": void;
  "delete_workspace_api_v1_workspaces__ws_id__delete": void;
  "delete_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__delete": void;
  "discover_runtimes_api_v1_runtimes_discover_post": Array<components["schemas"]["RuntimeOut"]>;
  "dismiss_human_todo_api_v1_human_todos__todo_id__dismiss_post": components["schemas"]["HumanTodoOut"];
  "dismiss_suggested_repo_api_v1_tasks__tid__knowledge_repos__repo__dismiss_post": components["schemas"]["TaskKnowledgeReposOut"];
  "dispatch_task_api_v1_tasks__tid__dispatch_post": components["schemas"]["PlannerRunOut"];
  "download_check_job_artifact_api_v1_check_jobs__job_id__artifacts__rel_path__get": Blob;
  "download_deliverable_archive_api_v1_tasks__tid__deliverables__did__archive_get": Blob;
  "download_poc_job_artifact_api_v1_poc_jobs__job_id__artifacts__rel_path__get": Blob;
  "download_replay_log_api_v1_tasks__tid__replay_log_get": string;
  "draft_participants_api_v1_board_drafts__did__participants_get": components["schemas"]["BoardParticipantsOut"];
  "duplicate_api_v1_workflow_templates__tid__duplicate_post": components["schemas"]["WorkflowTemplateOut"];
  "edit_clarification_brief_api_v1_tasks__tid__clarification_brief_put": components["schemas"]["ClarificationStateOut"];
  "edit_task_mention_api_v1_tasks__tid__mentions__mention_id__patch": components["schemas"]["TaskOut"];
  "effective_config_api_v1_roles__slug__effective_config_get": components["schemas"]["RoleEffectiveConfigOut"];
  "enqueue_evaluation_api_v1_rsi_roles__slug__evaluations_post": components["schemas"]["EvaluationEnqueueOut"];
  "ensure_baseline_api_v1_roles__slug__versions_baseline_post": components["schemas"]["RoleBaselineOut"];
  "ensure_onboarding_role_api_v1_roles_onboarding_ensure_post": components["schemas"]["RoleOut"];
  "escalate_step_api_v1_workflows__wid__steps__sid__escalate_post": components["schemas"]["WorkflowOut"];
  "estimate_tools_api_v1_tools_estimate_post": components["schemas"]["ToolEstimateOut"];
  "event_log_api_v1_event_log_get": Array<components["schemas"]["EventLedgerRowOut"]>;
  "events_api_v1_events_get": Response;
  "events_stats_api_v1_events_stats_get": components["schemas"]["EventsStatsOut"];
  "expand_role_api_v1_roles_expand_post": components["schemas"]["RoleOut"];
  "explain_task_knowledge_api_v1_tasks__tid__knowledge_explain_get": Record<string, unknown>;
  "export_api_v1_runtime_proposals__proposal_id__export_post": components["schemas"]["RuntimeProposalExportOut"];
  "export_version_api_v1_roles__slug__versions__version__export_get": Blob;
  "external_submit_finding_api_v1_tasks__tid__findings__fid__external_submit_post": components["schemas"]["FindingOut"];
  "external_submit_findings_api_v1_tasks__tid__findings_external_submit_post": components["schemas"]["FindingExternalResultOut"];
  "false_positive_finding_api_v1_tasks__tid__findings__fid__false_positive_post": components["schemas"]["FindingOut"];
  "fill_lesson_api_v1_lessons__lid__fill_post": components["schemas"]["LessonOut"];
  "fill_role_knowledge_api_v1_me_knowledge__note_id__fill_post": components["schemas"]["NoteOut"];
  "finding_schema_api_v1_tasks__tid__findings_schema_get": components["schemas"]["FindingSchemaOut"];
  "finding_summary_api_v1_tasks__tid__findings_summary_get": components["schemas"]["FindingSummaryOut"];
  "fire_now_api_v1_reminders__rid__fire_now_post": components["schemas"]["RunOut"];
  "freeze_all_api_v1_control_freeze_all_post": components["schemas"]["FreezeOut"];
  "freeze_suite_api_v1_rsi_suite_freeze_post": components["schemas"]["SuiteFreezeOut"];
  "full_reset_api_v1_runs__rid__full_reset_post": components["schemas"]["RunResetOut"];
  "generate_role_api_v1_roles__slug__generate_post": components["schemas"]["RoleGenerateOut"];
  "get_budget_api_v1_budget_get": components["schemas"]["BudgetOut"];
  "get_check_job_api_v1_check_jobs__job_id__get": components["schemas"]["SandboxJobOut"];
  "get_check_job_evidence_api_v1_check_jobs__job_id__evidence_get": Record<string, unknown>;
  "get_check_job_log_api_v1_check_jobs__job_id__log_get": components["schemas"]["JobLogOut"];
  "get_check_job_result_api_v1_check_jobs__job_id__result_get": Record<string, unknown>;
  "get_check_ledger_api_v1_workflows__wid__check_ledger_get": components["schemas"]["CheckLedgerReportOut"];
  "get_check_ledger_rows_api_v1_workflows__wid__check_ledger_rows_get": Array<components["schemas"]["CheckLedgerRowOut"]>;
  "get_clarification_api_v1_tasks__tid__clarification_get": components["schemas"]["ClarificationStateOut"];
  "get_clarification_ledger_api_v1_tasks__tid__clarification_ledger_get": components["schemas"]["ClarificationLedgerOut"];
  "get_cycle_slices_api_v1_workflows__wid__cycles__cid__slices_get": components["schemas"]["CycleSlicesOut"];
  "get_cycle_split_plan_api_v1_cycle_split_plans__plan_id__get": components["schemas"]["CycleSplitPlanOut"];
  "get_default_runtime_api_v1_runtimes_default_get": components["schemas"]["DefaultRuntimeOut"];
  "get_deliverable_completeness_api_v1_tasks__tid__deliverables_completeness_get": components["schemas"]["DeliverableCompletenessOut"];
  "get_diagnostics_api_v1_system_diagnostics_get": components["schemas"]["DiagnosticsOut"];
  "get_dispatch_decision_api_v1_control_dispatch_decision_get": components["schemas"]["DispatchDecisionOut"];
  "get_dispatch_plan_api_v1_workflows__wid__dispatch_plan_get": components["schemas"]["DispatchPlanOut"];
  "get_dispatch_plan_api_v1_workflows__wid__explain_get": components["schemas"]["DispatchPlanOut"];
  "get_dossier_api_v1_workflows__wid__dossier_get": components["schemas"]["DossierOut"];
  "get_draft_api_v1_board_drafts__did__get": components["schemas"]["BoardDraftOut"];
  "get_entry_materials_api_v1_slices__sid__entry_materials_get": Record<string, unknown>;
  "get_evaluation_api_v1_rsi_evaluations__run_id__get": components["schemas"]["EvaluationOut"];
  "get_evidence_api_v1_workflows__wid__evidence_get": Record<string, unknown>;
  "get_execution_cycles_api_v1_workflows__wid__cycles_get": Record<string, unknown>;
  "get_execution_slices_api_v1_workflows__wid__execution_slices_get": Record<string, unknown>;
  "get_finding_api_v1_tasks__tid__findings__fid__get": components["schemas"]["FindingOut"];
  "get_finding_artifacts_api_v1_tasks__tid__findings__fid__artifacts_get": components["schemas"]["FindingArtifactsOut"];
  "get_freeze_api_v1_control_freeze_get": components["schemas"]["FreezeOut"];
  "get_graph_api_v1_workflows__wid__graph_get": components["schemas"]["WorkflowGraphOut"];
  "get_hitl_metrics_api_v1_hitl_metrics_get": components["schemas"]["HitlMetricsOut"];
  "get_human_todo_api_v1_human_todos__todo_id__get": components["schemas"]["HumanTodoOut"];
  "get_inbox_api_v1_inbox_get": components["schemas"]["InboxOut"];
  "get_invariants_api_v1_system_invariants_get": components["schemas"]["InvariantAuditOut"];
  "get_issue_tracker_api_v1_tooling_issue_tracker_get": components["schemas"]["IssueTrackerSettingsOut"];
  "get_job_api_v1_jobs__job_id__get": components["schemas"]["BackgroundJobOut"];
  "get_knowledge_api_v1_me_knowledge__note_id__get": components["schemas"]["NoteOut"];
  "get_lesson_api_v1_lessons__lid__get": components["schemas"]["LessonOut"];
  "get_markdown_api_v1_runtime_proposals__proposal_id__markdown_get": components["schemas"]["RuntimeProposalMarkdownOut"];
  "get_mcp_server_api_v1_mcp_servers__mid__get": components["schemas"]["McpServerOut"];
  "get_me_api_v1_me_get": components["schemas"]["MeOut"];
  "get_meta_api_v1_system_meta_get": components["schemas"]["SystemMetaOut"];
  "get_metrics_api_v1_system_metrics_get": components["schemas"]["SystemMetricsOut"];
  "get_metrics_api_v1_workflows__wid__metrics_get": components["schemas"]["WorkflowMetricsOut"];
  "get_operations_status_api_v1_operations_status_get": components["schemas"]["OperationsStatusOut"];
  "get_packet_api_v1_workflows__wid__steps__sid__packet_get": components["schemas"]["StepPacketOut"];
  "get_poc_job_api_v1_poc_jobs__job_id__get": components["schemas"]["SandboxJobOut"];
  "get_poc_job_evidence_api_v1_poc_jobs__job_id__evidence_get": Record<string, unknown>;
  "get_poc_job_log_api_v1_poc_jobs__job_id__log_get": components["schemas"]["JobLogOut"];
  "get_principles_api_v1_me_memory_principles_get": components["schemas"]["PrinciplesOut"];
  "get_proposal_api_v1_runtime_proposals__proposal_id__get": components["schemas"]["RuntimeProposalOut"];
  "get_reconcile_api_v1_system_reconcile_get": components["schemas"]["ReconcileReportOut"];
  "get_release_api_v1_workflows__wid__releases__release_id__get": Record<string, unknown>;
  "get_rework_packets_api_v1_workflows__wid__rework_packets_get": components["schemas"]["ReworkPacketsOut"];
  "get_role_api_v1_roles__slug__get": components["schemas"]["RoleOut"];
  "get_run_api_v1_runs__rid__get": components["schemas"]["RunOut"];
  "get_runtime_api_v1_runtimes__rid__get": components["schemas"]["RuntimeOut"];
  "get_runtime_definition_api_v1_runtimes__rid__definition_get": components["schemas"]["RuntimeDefinitionOut"];
  "get_skill_api_v1_skills__sid__get": components["schemas"]["SkillOut"];
  "get_slices_api_v1_workflows__wid__slices_get": components["schemas"]["WorkflowSlicesOut"];
  "get_split_plan_context_api_v1_workflows__wid__split_plan_context_get": components["schemas"]["SplitPlanContextOut"];
  "get_task_api_v1_tasks__tid__get": components["schemas"]["TaskOut"];
  "get_task_deliverable_file_api_v1_tasks__tid__deliverables__did__file_get": Blob;
  "get_task_deliverables_api_v1_tasks__tid__deliverables_get": components["schemas"]["TaskDeliverablesOut"];
  "get_task_dossier_api_v1_tasks__tid__dossier_get": components["schemas"]["DossierOut"];
  "get_task_evaluations_api_v1_tasks__tid__evaluations_get": components["schemas"]["TaskEvaluationsOut"];
  "get_task_knowledge_repos_api_v1_tasks__tid__knowledge_repos_get": components["schemas"]["TaskKnowledgeReposOut"];
  "get_task_workflow_api_v1_tasks__tid__workflow_get": components["schemas"]["WorkflowOut"];
  "get_task_workflow_summary_api_v1_tasks__tid__workflow_summary_get": components["schemas"]["WorkflowSummaryOut"];
  "get_template_api_v1_workflow_templates__tid__get": components["schemas"]["WorkflowTemplateOut"];
  "get_version_api_v1_workflow_templates__tid__versions__version__get": components["schemas"]["TemplateVersionOut"];
  "get_workflow_api_v1_workflows__wid__get": components["schemas"]["WorkflowOut"];
  "get_workflow_contract_api_v1_workflows__wid__contract_get": Record<string, unknown>;
  "get_workflow_summary_api_v1_workflows__wid__summary_get": components["schemas"]["WorkflowSummaryOut"];
  "get_workflow_weight_api_v1_tasks__tid__workflow_weight_get": components["schemas"]["WeightAuthoritiesOut"];
  "get_working_set_api_v1_roles__slug__working_set_get": components["schemas"]["RoleWorkingSetOut"];
  "get_workspace_api_v1_workspaces__ws_id__get": components["schemas"]["ChannelOut"];
  "harvest_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_harvest_post": components["schemas"]["HarvestOut"];
  "health_runtime_api_v1_runtimes__rid__health_post": components["schemas"]["RuntimeHealthOut"];
  "heartbeat_task_api_v1_tasks__tid__heartbeat_post": components["schemas"]["TaskOut"];
  "import_mcp_api_v1_tooling_import_mcp_post": components["schemas"]["ToolImportOut"];
  "import_preview_api_v1_roles_import_preview_post": components["schemas"]["RoleImportPreviewOut"];
  "import_role_api_v1_roles_import_post": components["schemas"]["RoleImportOut"];
  "import_skills_api_v1_tooling_import_skills_post": components["schemas"]["ToolImportOut"];
  "import_sources_api_v1_workflow_templates_import_sources_get": components["schemas"]["TemplateImportSourcesOut"];
  "import_template_api_v1_workflow_templates_import_post": components["schemas"]["WorkflowTemplateOut"];
  "import_workspace_brief_api_v1_tasks__tid__clarification_import_post": components["schemas"]["ClarificationStateOut"];
  "instantiate_cycle_slices_api_v1_cycle_split_plans__plan_id__instantiate_post": components["schemas"]["InstantiateCycleSlicesOut"];
  "knowledge_index_api_v1_me_knowledge_index_get": components["schemas"]["KnowledgeIndexOut"];
  "knowledge_library_stats_api_v1_knowledge_stats_get": components["schemas"]["KnowledgeLibraryStatsOut"];
  "knowledge_quality_summary_api_v1_knowledge_quality_summary_get": components["schemas"]["KnowledgeQualitySummaryOut"];
  "knowledge_review_candidates_api_v1_knowledge_review_candidates_get": components["schemas"]["ReviewCandidatesOut"];
  "lesson_consolidation_apply_api_v1_lessons_consolidation_apply_post": components["schemas"]["LessonConsolidationApplyOut"];
  "lesson_consolidation_dry_run_api_v1_lessons_consolidation_dry_run_get": components["schemas"]["LessonConsolidationDryRunOut"];
  "lesson_consolidation_review_api_v1_lessons_consolidation_review_post": components["schemas"]["LessonConsolidationReviewOut"];
  "lesson_health_api_v1_lessons_health_get": components["schemas"]["LessonHealthOut"];
  "list_actions_api_v1_action_cards_get": Array<components["schemas"]["ActionCardOut"]>;
  "list_audit_api_v1_audit_get": Array<components["schemas"]["AuditRowOut"]>;
  "list_candidates_api_v1_rsi_candidates_get": components["schemas"]["RsiCandidatesOut"];
  "list_candidates_api_v1_workflows__wid__candidates_get": Record<string, unknown>;
  "list_check_job_artifacts_api_v1_check_jobs__job_id__artifacts_get": Array<components["schemas"]["SandboxArtifactOut"]>;
  "list_check_jobs_api_v1_check_jobs_get": Array<components["schemas"]["SandboxJobOut"]>;
  "list_children_api_v1_tasks__tid__children_get": components["schemas"]["TaskChildrenOut"];
  "list_context_slots_api_v1_context_slots_get": components["schemas"]["ContextSlotListOut"];
  "list_cycle_split_plans_api_v1_workflows__wid__cycle_split_plans_get": components["schemas"]["CycleSplitPlansOut"];
  "list_cycle_working_sets_api_v1_cycles__cid__working_sets_get": Record<string, unknown>;
  "list_decisions_api_v1_tasks__tid__decisions_get": Array<components["schemas"]["DecisionRequestOut"]>;
  "list_delegation_requests_api_v1_tasks__tid__delegation_requests_get": Array<components["schemas"]["DelegationRequestOut"]>;
  "list_delegations_api_v1_tasks__tid__delegations_get": Array<components["schemas"]["DelegationOut"]>;
  "list_deliverable_entries_api_v1_tasks__tid__deliverables__did__entries_get": components["schemas"]["DeliverableEntriesOut"];
  "list_dispatches_api_v1_tasks__tid__dispatches_get": Array<components["schemas"]["TaskDispatchOut"]>;
  "list_drafts_api_v1_board_drafts_get": Array<components["schemas"]["BoardDraftOut"]>;
  "list_evaluations_api_v1_rsi_roles__slug__evaluations_get": components["schemas"]["EvaluationsOut"];
  "list_feature_flags_api_v1_features_get": components["schemas"]["FeatureFlagsOut"];
  "list_findings_api_v1_tasks__tid__findings_get": components["schemas"]["FindingSummaryOut"];
  "list_flat_slices_api_v1_workflows__wid__flat_slices_get": Record<string, unknown>;
  "list_human_todos_api_v1_human_todos_get": components["schemas"]["HumanTodosOut"];
  "list_jobs_api_v1_jobs_get": Array<components["schemas"]["BackgroundJobOut"]>;
  "list_knowledge_cards_api_v1_knowledge_cards_get": components["schemas"]["WorkspaceKnowledgePageOut"];
  "list_leases_api_v1_tasks__tid__leases_get": components["schemas"]["TaskLeasesOut"];
  "list_lessons_api_v1_lessons_get": Array<components["schemas"]["LessonOut"]>;
  "list_mcp_servers_api_v1_mcp_servers_get": Array<components["schemas"]["McpServerOut"]>;
  "list_members_api_v1_workspaces__ws_id__members_get": Array<components["schemas"]["MemberOut"]>;
  "list_participants_api_v1_workspaces__ws_id__participants_get": Array<components["schemas"]["ParticipantOut"]>;
  "list_pending_lessons_api_v1_lessons_pending_get": Array<components["schemas"]["LessonOut"]>;
  "list_poc_job_artifacts_api_v1_poc_jobs__job_id__artifacts_get": Array<components["schemas"]["SandboxArtifactOut"]>;
  "list_poc_jobs_api_v1_poc_jobs_get": Array<components["schemas"]["SandboxJobOut"]>;
  "list_proposals_api_v1_proposals_get": Array<components["schemas"]["ProposalOut"]>;
  "list_proposals_api_v1_runtime_proposals_get": components["schemas"]["RuntimeProposalsOut"];
  "list_quality_reviews_api_v1_tasks__tid__quality_reviews_get": components["schemas"]["QualityReviewList"];
  "list_releases_api_v1_workflows__wid__releases_get": Record<string, unknown>;
  "list_reminders_api_v1_reminders_get": Array<components["schemas"]["ReminderOut"]>;
  "list_role_runtimes_api_v1_roles_runtime_get": Array<components["schemas"]["RoleRuntimeStatusOut"]>;
  "list_roles_api_v1_roles_get": Array<components["schemas"]["RoleOut"]>;
  "list_runs_api_v1_runs_get": Array<components["schemas"]["RunSummaryOut"]>;
  "list_runtime_circuits_api_v1_control_runtime_circuits_get": components["schemas"]["RuntimeCircuitsOut"];
  "list_runtime_models_api_v1_runtimes__rid__models_get": Array<string>;
  "list_runtimes_api_v1_runtimes_get": Array<components["schemas"]["RuntimeOut"]>;
  "list_skills_api_v1_skills_get": Array<components["schemas"]["SkillOut"]>;
  "list_task_knowledge_api_v1_tasks__tid__knowledge_get": Array<components["schemas"]["TaskKnowledgeOut"]>;
  "list_task_knowledge_cards_api_v1_knowledge_task_cards_get": components["schemas"]["TaskKnowledgePageOut"];
  "list_task_planning_feedback_api_v1_tasks__task_id__planning_feedback_get": components["schemas"]["PlanningFeedbackListOut"];
  "list_task_rework_packets_api_v1_tasks__tid__rework_packets_get": Record<string, unknown>;
  "list_task_subagents_api_v1_tasks__tid__subagents_get": Array<components["schemas"]["SubagentRecordOut"]>;
  "list_task_workflows_api_v1_tasks__tid__workflows_get": Array<components["schemas"]["WorkflowHistoryOut"]>;
  "list_tasks_api_v1_tasks_get": Array<components["schemas"]["TaskOut"]>;
  "list_tasks_page_api_v1_tasks_page_get": components["schemas"]["TaskListPageOut"];
  "list_templates_api_v1_board_templates_get": Array<components["schemas"]["BoardTemplateOut"]>;
  "list_templates_api_v1_workflow_templates_get": Array<components["schemas"]["WorkflowTemplateOut"]>;
  "list_tool_presets_api_v1_tools_presets_get": components["schemas"]["ToolPresetOut"];
  "list_work_items_api_v1_work_items_get": components["schemas"]["WorkItemsOut"];
  "list_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_get": Array<components["schemas"]["WorkspaceKnowledgeOut"]>;
  "list_workspaces_api_v1_workspaces_get": Array<components["schemas"]["ChannelOut"]>;
  "mcp_server_tools_api_v1_mcp_servers__mid__tools_get": components["schemas"]["McpToolsOut"];
  "mention_task_api_v1_tasks__tid__mention_post": components["schemas"]["TaskOut"];
  "merge_workspace_api_v1_workspaces__ws_id__merge_post": components["schemas"]["WorkspaceMergeOut"];
  "message_role_api_v1_roles__slug__message_post": components["schemas"]["RunOut"];
  "migrate_v2_api_v1_workflow_templates__tid__migrate_v2_post": components["schemas"]["WorkflowTemplateOut"];
  "observations_api_v1_rsi_roles__slug__observations_get": components["schemas"]["RsiObservationsOut"];
  "patch_task_api_v1_tasks__tid__patch": components["schemas"]["TaskOut"];
  "pause_workflow_api_v1_operations_workflows__wid__pause_post": components["schemas"]["WorkflowOperationOut"];
  "plan_step_api_v1_workflows__wid__steps__sid__plan_post": components["schemas"]["WorkflowOut"];
  "plan_task_api_v1_tasks__tid__plan_post": components["schemas"]["PlannerRunOut"];
  "post_frontend_metrics_api_v1_system_frontend_metrics_post": components["schemas"]["FrontendChainReportOut"];
  "preview_apply_api_v1_workflow_templates__tid__preview_apply_post": components["schemas"]["TemplateApplyPreviewOut"];
  "preview_finding_batch_api_v1_tasks__tid__findings_batch_preview_post": components["schemas"]["FindingBatchOut"];
  "preview_workflow_revision_api_v1_workflows__wid__revisions_preview_post": Record<string, unknown>;
  "preview_workspace_brief_api_v1_tasks__tid__clarification_workspace_brief_get": components["schemas"]["ClarificationBriefOut"];
  "probe_runtime_api_v1_runtimes__rid__probe_post": components["schemas"]["RuntimeOut"];
  "promote_task_knowledge_api_v1_tasks__tid__knowledge__kid__promote_post": components["schemas"]["KnowledgeCardOut"];
  "propose_lesson_api_v1_lessons_pending_post": components["schemas"]["LessonOut"];
  "publish_api_v1_workflow_templates__tid__publish_post": components["schemas"]["WorkflowTemplateOut"];
  "publish_cycle_split_plan_api_v1_cycle_split_plans__plan_id__publish_post": components["schemas"]["CycleSplitPlanOut"];
  "publish_role_api_v1_roles__slug__publish_post": components["schemas"]["RolePublishOut"];
  "publish_status_api_v1_roles__slug__publish_get": components["schemas"]["RolePublishStatusOut"];
  "put_principles_api_v1_me_memory_principles_put": Record<string, unknown>;
  "put_runtime_definition_api_v1_runtimes__rid__definition_put": components["schemas"]["RuntimeOut"];
  "reap_context_slots_api_v1_context_slots_reap_post": components["schemas"]["ContextSlotReapOut"];
  "reauto_task_knowledge_repos_api_v1_tasks__tid__knowledge_repos_auto_post": components["schemas"]["TaskKnowledgeReposOut"];
  "rebuild_dossier_api_v1_workflows__wid__dossier_rebuild_post": components["schemas"]["DossierOut"];
  "record_acceptance_evidence_api_v1_workflows__wid__evidence_acceptance_post": Record<string, unknown>;
  "record_agent_evidence_api_v1_workflows__wid__evidence_agent_post": Record<string, unknown>;
  "record_entry_material_delivery_api_v1_slices__sid__entry_material_deliveries_post": Record<string, unknown>;
  "record_entry_material_read_api_v1_slices__sid__entry_material_reads_post": Record<string, unknown>;
  "recover_human_todo_api_v1_human_todos__todo_id__recover_post": components["schemas"]["HumanTodoOut"];
  "refresh_packet_api_v1_workflows__wid__steps__sid__packet_refresh_post": components["schemas"]["PacketRefreshOut"];
  "register_candidate_api_v1_workflows__wid__candidates_post": Record<string, unknown>;
  "register_runtime_api_v1_runtimes_post": components["schemas"]["RuntimeOut"];
  "reindex_all_api_v1_knowledge_reindex_post": components["schemas"]["ReindexAllOut"];
  "reindex_knowledge_api_v1_me_knowledge_reindex_post": components["schemas"]["KnowledgeReindexOut"];
  "reject_action_api_v1_action_cards__cid__reject_post": components["schemas"]["ActionCardOut"];
  "reject_candidate_api_v1_rsi_candidates__candidate_id__reject_post": components["schemas"]["RsiCandidateOut"];
  "reject_check_job_api_v1_check_jobs__job_id__reject_post": components["schemas"]["SandboxJobOut"];
  "reject_delegation_api_v1_tasks__tid__delegation_reject_post": components["schemas"]["TaskOut"];
  "reject_draft_api_v1_board_drafts_reject_post": components["schemas"]["BoardRejectOut"];
  "reject_lesson_api_v1_lessons__lid__reject_post": components["schemas"]["LessonOut"];
  "reject_poc_job_api_v1_poc_jobs__job_id__reject_post": components["schemas"]["SandboxJobOut"];
  "reject_proposal_api_v1_proposals__pid__reject_post": components["schemas"]["ProposalOut"];
  "reject_workflow_revision_api_v1_workflows__wid__reject_post": Record<string, unknown>;
  "reject_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__reject_post": components["schemas"]["WorkspaceKnowledgeOut"];
  "release_candidate_api_v1_workflows__wid__releases_post": Record<string, unknown>;
  "release_reservations_api_v1_tasks__tid__reservations_delete": components["schemas"]["ReleasedReservationsOut"];
  "release_run_api_v1_runs__rid__delete": void;
  "remove_member_api_v1_workspaces__ws_id__members__role_slug__delete": void;
  "remove_participant_api_v1_workspaces__ws_id__participants__role_slug__delete": void;
  "remove_reviewer_api_v1_tasks__tid__reviewers__role__delete": components["schemas"]["FindingSummaryOut"];
  "reopen_finding_api_v1_tasks__tid__findings__fid__reopen_post": components["schemas"]["FindingOut"];
  "reopen_finding_board_api_v1_tasks__tid__findings_reopen_post": components["schemas"]["FindingBoardOut"];
  "reopen_task_api_v1_tasks__tid__reopen_post": components["schemas"]["TaskOut"];
  "repair_reconcile_api_v1_system_reconcile_repair_post": components["schemas"]["ReconcileRepairOut"];
  "replan_step_api_v1_workflows__wid__steps__sid__replan_post": components["schemas"]["WorkflowOut"];
  "reply_to_mention_api_v1_mentions__mention_id__reply_post": components["schemas"]["MentionReplyOut"];
  "repo_card_approve_api_v1_knowledge_repo_cards__card_id__approve_post": components["schemas"]["KnowledgeCardOut"];
  "repo_card_clean_api_v1_knowledge_repo_cards__card_id__clean_post": components["schemas"]["CleanPreviewOut"];
  "repo_card_create_api_v1_knowledge_repos__repo__cards_post": components["schemas"]["KnowledgeCardOut"];
  "repo_card_feedback_api_v1_knowledge_repo_cards__card_id__feedback_post": Record<string, unknown>;
  "repo_card_queue_api_v1_knowledge_repo_cards_get": components["schemas"]["RepoCardsOut"];
  "repo_card_reject_api_v1_knowledge_repo_cards__card_id__reject_post": components["schemas"]["KnowledgeCardOut"];
  "repo_card_review_api_v1_knowledge_repo_cards__card_id__review_post": components["schemas"]["ReviewActionOut"];
  "repo_card_to_channel_api_v1_knowledge_repo_cards__card_id__to_channel_post": components["schemas"]["CardTransferOut"];
  "repo_card_to_shared_api_v1_knowledge_repo_cards__card_id__to_shared_post": components["schemas"]["CardTransferOut"];
  "repo_card_update_api_v1_knowledge_repo_cards__card_id__patch": components["schemas"]["KnowledgeCardOut"];
  "repo_cards_api_v1_knowledge_repos__repo__cards_get": Array<components["schemas"]["KnowledgeCardOut"]>;
  "repo_create_api_v1_knowledge_repos_post": components["schemas"]["TopicRepoOut"];
  "repo_list_api_v1_knowledge_repos_get": components["schemas"]["RepoCatalogOut"];
  "repo_lock_api_v1_knowledge_repos__repo__lock_post": components["schemas"]["TopicRepoOut"];
  "repo_merge_api_v1_knowledge_repos__repo__merge_post": components["schemas"]["TopicRepoOut"];
  "repo_profile_api_v1_knowledge_repos__repo__get": components["schemas"]["RepoProfileOut"];
  "repo_refresh_api_v1_knowledge_repos_refresh_post": components["schemas"]["RepoRefreshOut"];
  "repo_rename_api_v1_knowledge_repos__repo__rename_post": components["schemas"]["TopicRepoOut"];
  "repo_stats_api_v1_knowledge_repos_stats_get": components["schemas"]["RepoStatsOut"];
  "repo_suggest_api_v1_knowledge_repos_suggest_post": components["schemas"]["RepoSuggestOut"];
  "request_finding_changes_api_v1_tasks__tid__findings__fid__request_changes_post": components["schemas"]["FindingOut"];
  "request_lesson_completion_api_v1_lessons__lid__request_completion_post": components["schemas"]["CompletionRequestOut"];
  "request_role_knowledge_completion_api_v1_me_knowledge__note_id__request_completion_post": components["schemas"]["CompletionRequestOut"];
  "reserve_paths_api_v1_tasks__tid__reservations_post": components["schemas"]["ReservationsOut"];
  "reset_feature_flag_api_v1_features__key__delete": components["schemas"]["FeatureFlagOut"];
  "reset_my_session_api_v1_me_session_reset_post": components["schemas"]["SessionResetOut"];
  "reset_role_session_api_v1_roles__slug__session_reset_post": components["schemas"]["RoleSessionResetOut"];
  "reset_tokens_api_v1_tokens_reset_post": components["schemas"]["TokenResetOut"];
  "resolve_clarification_question_api_v1_tasks__tid__clarification_questions_resolve_post": components["schemas"]["ClarificationStateOut"];
  "resolve_human_todo_api_v1_human_todos__todo_id__resolve_post": components["schemas"]["HumanTodoOut"];
  "resolve_workspace_knowledge_conflicts_api_v1_workspaces__ws_id__knowledge__kid__resolve_conflicts_post": components["schemas"]["WorkspaceKnowledgeOut"];
  "restart_run_api_v1_runs__rid__restart_post": components["schemas"]["RunResetOut"];
  "restart_workflow_api_v1_tasks__tid__workflow_restart_post": components["schemas"]["WorkflowOut"];
  "restore_config_api_v1_roles__slug__versions__version__restore_config_post": components["schemas"]["RoleRestoreConfigOut"];
  "restore_lesson_api_v1_lessons__lid__restore_post": components["schemas"]["LessonOut"];
  "resubmit_finding_api_v1_tasks__tid__findings__fid__resubmit_post": components["schemas"]["FindingOut"];
  "resume_all_api_v1_control_resume_all_post": components["schemas"]["FreezeOut"];
  "resume_cycles_api_v1_operations_cycles_resume_post": components["schemas"]["OperationSwitchOut"];
  "resume_publishing_api_v1_operations_publishing_resume_post": components["schemas"]["OperationSwitchOut"];
  "resume_runtime_circuit_api_v1_control_runtime_circuits__runtime_id__resume_post": components["schemas"]["RuntimeCircuitResumeOut"];
  "retro_api_v1_rsi_roles__slug__retro_post": components["schemas"]["RetroOut"];
  "retry_job_api_v1_jobs__job_id__retry_post": components["schemas"]["BackgroundJobOut"];
  "retry_step_api_v1_workflows__wid__steps__sid__retry_post": components["schemas"]["WorkflowRetryOut"];
  "review_step_api_v1_workflows__wid__steps__sid__review_post": components["schemas"]["WorkflowOut"];
  "review_task_api_v1_tasks__tid__review_post": components["schemas"]["TaskOut"];
  "review_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_review_get": components["schemas"]["WorkspaceKnowledgeReviewOut"];
  "role_catalog_api_v1_roles__slug__catalog_get": components["schemas"]["RoleCatalogOut"];
  "role_evaluations_api_v1_roles__slug__evaluations_get": components["schemas"]["RoleEvaluationAggregateOut"];
  "role_home_api_v1_roles__slug__home_get": components["schemas"]["RoleHomeTreeOut"];
  "role_home_file_api_v1_roles__slug__home_file_get": components["schemas"]["RoleHomeFileOut"];
  "role_home_history_api_v1_roles__slug__home_history_get": components["schemas"]["RoleHomeHistoryOut"];
  "role_metrics_api_v1_roles__slug__metrics_get": components["schemas"]["RoleMetricsOut"];
  "role_profile_api_v1_roles__slug__profile_get": components["schemas"]["RoleProfileOut"];
  "role_runtime_api_v1_roles__slug__runtime_get": components["schemas"]["RoleRuntimeStatusOut"];
  "role_subagents_api_v1_roles__slug__subagents_get": Array<components["schemas"]["SubagentRecordOut"]>;
  "role_tools_api_v1_roles__slug__tools_get": components["schemas"]["RoleToolsOut"];
  "role_versions_api_v1_roles__slug__versions_get": Array<components["schemas"]["RoleVersionOut"]>;
  "rollback_api_v1_workflow_templates__tid__rollback_post": components["schemas"]["WorkflowTemplateOut"];
  "rollback_role_api_v1_operations_roles__slug__rollback__version__post": components["schemas"]["RollbackOperationOut"];
  "rollback_role_api_v1_roles__slug__rollback__version__post": components["schemas"]["RoleOut"];
  "rsi_backfill_api_v1_rsi_roles__slug__backfill_post": components["schemas"]["RsiBackfillOut"];
  "rsi_status_api_v1_rsi_roles__slug__status_get": components["schemas"]["RsiStatusOut"];
  "run_log_api_v1_runs__rid__log_get": components["schemas"]["RunLogOut"];
  "run_sandbox_api_v1_runs__rid__sandbox_get": components["schemas"]["RunSandboxOut"];
  "run_snapshot_api_v1_runs__rid__snapshot_get": Record<string, unknown>;
  "run_subagents_api_v1_runs__rid__subagents_get": Array<components["schemas"]["SubagentRecordOut"]>;
  "run_timeline_api_v1_runs__rid__timeline_get": Array<components["schemas"]["RunTimelineEventOut"]>;
  "run_visibility_api_v1_runs__rid__visibility_get": components["schemas"]["RunVisibilityOut"];
  "runtime_capabilities_api_v1_runtimes__rid__capabilities_get": components["schemas"]["RuntimeCapabilitiesOut"];
  "runtime_catalog_api_v1_runtimes__rid__catalog_get": components["schemas"]["RuntimeCatalogOut"];
  "runtime_compatibility_api_v1_runtimes_compatibility_get": components["schemas"]["RuntimeCompatibilityMatrixOut"];
  "sandbox_provision_api_v1_sandbox_provision_post": components["schemas"]["SandboxProvisionOut"];
  "sandbox_self_check_api_v1_sandbox_self_check_post": components["schemas"]["SandboxSelfCheckOut"];
  "sandbox_status_api_v1_sandbox_status_get": components["schemas"]["SandboxStatusOut"];
  "save_clarification_draft_api_v1_tasks__tid__clarification_draft_put": components["schemas"]["ClarificationStateOut"];
  "save_draft_api_v1_workflow_templates__tid__draft_put": components["schemas"]["WorkflowTemplateOut"];
  "save_issue_tracker_api_v1_tooling_issue_tracker_put": components["schemas"]["IssueTrackerSettingsOut"];
  "search_knowledge_api_v1_me_knowledge_search_get": components["schemas"]["KnowledgeSearchOut"];
  "search_memory_api_v1_me_memory_search_get": Array<Record<string, unknown>>;
  "session_reset_api_v1_runs__rid__session_reset_post": components["schemas"]["RunResetOut"];
  "set_default_runtime_api_v1_runtimes_default_put": components["schemas"]["DefaultRuntimeOut"];
  "set_freeze_api_v1_control_freeze_post": components["schemas"]["FreezeOut"];
  "set_plan_seed_api_v1_tasks__task_id__plan_seed_post": Record<string, unknown>;
  "set_reviewers_api_v1_tasks__tid__reviewers_post": components["schemas"]["FindingSummaryOut"];
  "set_role_rsi_api_v1_roles__slug__rsi_put": components["schemas"]["RoleRsiOut"];
  "set_workflow_weight_api_v1_tasks__tid__workflow_weight_post": components["schemas"]["TaskWeightOut"];
  "similar_lessons_api_v1_lessons__lid__similar_get": Array<components["schemas"]["LessonOut"]>;
  "skill_compat_api_v1_skills__sid__compat_get": components["schemas"]["SkillCompatOut"];
  "skill_versions_api_v1_skills__sid__versions_get": Array<components["schemas"]["SkillVersionOut"]>;
  "skip_clarification_api_v1_tasks__tid__clarification_skip_post": components["schemas"]["PlannerRunOut"];
  "snapshot_gc_api_v1_roles__slug__versions_gc_post": components["schemas"]["RoleGcOut"];
  "start_clarification_api_v1_tasks__tid__clarification_start_post": components["schemas"]["PlannerRunOut"];
  "start_run_api_v1_runs_post": components["schemas"]["RunOut"];
  "stop_cycles_api_v1_operations_cycles_stop_post": components["schemas"]["OperationSwitchOut"];
  "stop_publishing_api_v1_operations_publishing_stop_post": components["schemas"]["OperationSwitchOut"];
  "submit_cycle_split_plan_api_v1_workflows__wid__cycle_split_plans_post": components["schemas"]["CycleSplitPlanOut"];
  "submit_finding_api_v1_tasks__tid__findings__fid__submit_post": components["schemas"]["FindingOut"];
  "submit_job_route_api_v1_jobs_post": components["schemas"]["BackgroundJobOut"];
  "submit_step_api_v1_workflows__wid__steps__sid__submit_post": components["schemas"]["WorkflowOut"];
  "submit_task_api_v1_tasks__tid__submit_post": components["schemas"]["TaskOut"];
  "submit_working_set_api_v1_slices__sid__working_set_post": Record<string, unknown>;
  "suite_status_api_v1_rsi_suite_status_get": components["schemas"]["SuiteStatusOut"];
  "switch_version_api_v1_roles__slug__versions__version__switch_post": components["schemas"]["RoleSwitchOut"];
  "task_activities_api_v1_tasks__tid__activities_get": Array<components["schemas"]["ActivityOut"]>;
  "task_bids_api_v1_tasks__tid__bids_get": Array<Record<string, unknown>>;
  "task_config_snapshot_api_v1_tasks__tid__config_snapshot_get": components["schemas"]["TaskConfigSnapshotOut"];
  "task_diff_api_v1_tasks__tid__diff_get": components["schemas"]["TaskDiffOut"];
  "task_events_api_v1_tasks__tid__events_get": Array<components["schemas"]["EventLedgerRowOut"]>;
  "task_role_states_api_v1_tasks__tid__role_states_get": components["schemas"]["TaskRoleStatesOut"];
  "task_role_states_batch_api_v1_tasks_role_states_get": components["schemas"]["TaskRoleStatesBatchOut"];
  "task_status_summary_api_v1_tasks_status_summary_get": Array<components["schemas"]["TaskStatusSummaryOut"]>;
  "task_timeline_api_v1_tasks__tid__timeline_get": components["schemas"]["TimelinePageOut"];
  "terminate_workflow_api_v1_operations_workflows__wid__terminate_post": components["schemas"]["WorkflowOperationOut"];
  "test_issue_tracker_api_v1_tooling_issue_tracker_test_post": components["schemas"]["IssueTrackerTestOut"];
  "test_mcp_server_api_v1_mcp_servers__mid__test_post": components["schemas"]["McpTestOut"];
  "token_summary_api_v1_tokens_get": components["schemas"]["TokenSummaryOut"];
  "topic_repo_list_api_v1_knowledge_topic_repos_get": components["schemas"]["TopicReposOut"];
  "transition_api_v1_runtime_proposals__proposal_id__transition_post": components["schemas"]["RuntimeProposalOut"];
  "trigger_api_v1_rsi_roles__slug__trigger_get": components["schemas"]["RsiTriggerOut"];
  "unarchive_task_api_v1_tasks__tid__unarchive_post": components["schemas"]["TaskOut"];
  "unclaim_task_api_v1_tasks__tid__unclaim_post": components["schemas"]["TaskOut"];
  "undo_supersede_api_v1_lessons__lid__undo_supersede_post": components["schemas"]["LessonUndoSupersedeOut"];
  "update_budget_api_v1_budget_put": components["schemas"]["BudgetOut"];
  "update_draft_api_v1_board_drafts__did__patch": components["schemas"]["BoardDraftOut"];
  "update_feature_flag_api_v1_features__key__put": components["schemas"]["FeatureFlagOut"];
  "update_feature_group_api_v1_features_put": components["schemas"]["FeatureFlagsOut"];
  "update_finding_api_v1_tasks__tid__findings__fid__patch": components["schemas"]["FindingOut"];
  "update_lesson_api_v1_lessons__lid__put": components["schemas"]["LessonOut"];
  "update_mcp_server_api_v1_mcp_servers__mid__put": components["schemas"]["McpServerOut"];
  "update_member_api_v1_workspaces__ws_id__members__role_slug__patch": Array<components["schemas"]["MemberOut"]>;
  "update_planning_feedback_status_api_v1_planning_feedback__anomaly_id__status_post": components["schemas"]["PlanningFeedbackOut"];
  "update_reminder_api_v1_reminders__rid__put": components["schemas"]["ReminderOut"];
  "update_role_api_v1_roles__slug__put": components["schemas"]["RoleOut"];
  "update_role_avatar_api_v1_roles__slug__avatar_put": components["schemas"]["RoleOut"];
  "update_role_catalog_api_v1_roles__slug__catalog_put": components["schemas"]["RoleToolsOut"];
  "update_role_profile_api_v1_roles__slug__profile_put": components["schemas"]["RoleProfileOut"];
  "update_role_runtime_api_v1_roles__slug__runtime_put": components["schemas"]["RoleOut"];
  "update_role_tools_api_v1_roles__slug__tools_put": components["schemas"]["RoleToolsOut"];
  "update_runtime_api_v1_runtimes__rid__put": components["schemas"]["RuntimeOut"];
  "update_skill_api_v1_skills__sid__put": components["schemas"]["SkillOut"];
  "update_task_deliverable_api_v1_tasks__tid__deliverables__did__patch": components["schemas"]["DeliverableOut"];
  "update_task_knowledge_api_v1_tasks__tid__knowledge__kid__patch": components["schemas"]["TaskKnowledgeOut"];
  "update_workspace_api_v1_workspaces__ws_id__patch": components["schemas"]["ChannelOut"];
  "update_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__patch": components["schemas"]["WorkspaceKnowledgeOut"];
  "validate_clarification_draft_api_v1_tasks__tid__clarification_draft_validate_post": components["schemas"]["ClarificationStateOut"];
  "validate_draft_api_v1_board_drafts_validate_post": Record<string, unknown>;
  "validate_template_api_v1_workflow_templates__tid__validate_post": components["schemas"]["TemplateValidateOut"];
  "verify_release_api_v1_workflows__wid__releases__release_id__verify_post": Record<string, unknown>;
  "version_diff_api_v1_roles__slug__versions__version__diff_get": components["schemas"]["RoleVersionDiffOut"];
  "version_performance_api_v1_roles__slug__versions__version__performance_get": components["schemas"]["RolePerformanceOut"];
  "versions_api_v1_workflow_templates__tid__versions_get": Array<components["schemas"]["TemplateVersionOut"]>;
  "versions_duplicates_api_v1_roles__slug__versions_duplicates_get": components["schemas"]["RoleVersionDuplicatesOut"];
  "versions_purge_api_v1_roles__slug__versions_purge_post": components["schemas"]["RolePurgeOut"];
  "versions_summary_api_v1_roles__slug__versions_summary_get": components["schemas"]["RoleVersionSummaryOut"];
  "withdraw_delegation_api_v1_tasks__tid__delegation_withdraw_post": components["schemas"]["TaskOut"];
  "withdraw_finding_api_v1_tasks__tid__findings__fid__withdraw_post": components["schemas"]["FindingOut"];
  "withdraw_task_mention_api_v1_tasks__tid__mentions__mention_id__withdraw_post": components["schemas"]["TaskOut"];
  "workspace_diff_api_v1_workspaces__ws_id__diff_get": components["schemas"]["WorkspaceDiffOut"];
  "workspace_tree_api_v1_workspaces__ws_id__tree_get": components["schemas"]["WorkspaceTreeOut"];
  "write_instruction_api_v1_me_instruction_post": components["schemas"]["InstructionOut"];
  "write_note_api_v1_me_notes_post": components["schemas"]["NoteOut"];
}

export interface OperationPathParams {
  "accept_clarification_questions_api_v1_tasks__tid__clarification_questions_accept_post": { "tid": string; };
  "accept_covered_delegation_api_v1_tasks__tid__delegation_accept_covered_post": { "tid": string; };
  "accept_delegation_api_v1_tasks__tid__delegation_accept_post": { "tid": string; };
  "accept_suggested_repo_api_v1_tasks__tid__knowledge_repos__repo__accept_post": { "tid": string; "repo": string; };
  "ack_human_todo_api_v1_human_todos__todo_id__ack_post": { "todo_id": string; };
  "ack_inbox_item_api_v1_inbox_ack_post": Record<string, never>;
  "act_on_quality_review_api_v1_tasks__tid__quality_reviews__rid__actions_post": { "tid": string; "rid": string; };
  "add_deps_api_v1_tasks__tid__deps_post": { "tid": string; };
  "add_evidence_api_v1_runtime_proposals__proposal_id__evidence_post": { "proposal_id": string; };
  "add_member_api_v1_workspaces__ws_id__members_post": { "ws_id": string; };
  "add_participant_api_v1_workspaces__ws_id__participants_post": { "ws_id": string; };
  "add_reminder_api_v1_reminders_post": Record<string, never>;
  "add_suite_item_api_v1_rsi_suite_items_post": Record<string, never>;
  "append_memory_api_v1_me_memory_post": Record<string, never>;
  "apply_template_api_v1_tasks__task_id__workflow_from_template_post": { "task_id": string; };
  "approve_action_api_v1_action_cards__cid__approve_post": { "cid": string; };
  "approve_candidate_api_v1_rsi_candidates__candidate_id__approve_post": { "candidate_id": string; };
  "approve_check_job_api_v1_check_jobs__job_id__approve_post": { "job_id": string; };
  "approve_drafts_api_v1_board_drafts_approve_post": Record<string, never>;
  "approve_lesson_api_v1_lessons__lid__approve_post": { "lid": string; };
  "approve_poc_job_api_v1_poc_jobs__job_id__approve_post": { "job_id": string; };
  "approve_proposal_api_v1_proposals__pid__approve_post": { "pid": string; };
  "approve_task_knowledge_api_v1_tasks__tid__knowledge__kid__approve_post": { "tid": string; "kid": string; };
  "approve_workflow_revision_api_v1_workflows__wid__approve_post": { "wid": string; };
  "approve_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__approve_post": { "ws_id": string; "kid": string; };
  "archive_api_v1_workflow_templates__tid__archive_post": { "tid": string; };
  "archive_completed_tasks_api_v1_tasks_archive_completed_post": Record<string, never>;
  "archive_lesson_api_v1_lessons__lid__archive_post": { "lid": string; };
  "archive_task_api_v1_tasks__tid__archive_post": { "tid": string; };
  "assign_existing_roles_api_v1_tasks__tid__assign_existing_post": { "tid": string; };
  "assign_roles_api_v1_tasks__tid__assign_post": { "tid": string; };
  "auto_create_role_api_v1_roles_auto_post": Record<string, never>;
  "bind_context_slot_api_v1_context_slots_bind_post": Record<string, never>;
  "bind_workflow_roles_api_v1_workflows__wid__bind_roles_post": { "wid": string; };
  "bind_working_set_api_v1_slices__sid__working_set_binding_post": { "sid": string; };
  "cancel_check_job_api_v1_check_jobs__job_id__cancel_post": { "job_id": string; };
  "cancel_poc_job_api_v1_poc_jobs__job_id__cancel_post": { "job_id": string; };
  "cancel_task_api_v1_tasks__tid__cancel_post": { "tid": string; };
  "card_template_api_v1_knowledge_card_template_get": Record<string, never>;
  "card_validate_api_v1_knowledge_card_validate_post": Record<string, never>;
  "check_inbox_api_v1_me_inbox_get": Record<string, never>;
  "claim_task_api_v1_tasks__tid__claim_post": { "tid": string; };
  "clarification_versions_api_v1_tasks__tid__clarification_versions_get": { "tid": string; };
  "clear_plan_seed_api_v1_tasks__task_id__plan_seed_delete": { "task_id": string; };
  "clear_workflow_weight_api_v1_tasks__tid__workflow_weight_delete": { "tid": string; };
  "clone_role_api_v1_roles__slug__clone_post": { "slug": string; };
  "comment_task_api_v1_tasks__tid__comment_post": { "tid": string; };
  "commit_inbox_api_v1_me_inbox_commit_post": Record<string, never>;
  "compact_memory_api_v1_me_memory_compact_post": Record<string, never>;
  "complete_finding_board_api_v1_tasks__tid__findings_complete_post": { "tid": string; };
  "confirm_clarification_api_v1_tasks__tid__clarification_confirm_post": { "tid": string; };
  "confirm_finding_api_v1_tasks__tid__findings__fid__confirm_post": { "tid": string; "fid": string; };
  "confirm_finding_batch_api_v1_tasks__tid__findings_batch_confirm_post": { "tid": string; };
  "consume_delegation_request_api_v1_delegation_requests__rid__consume_post": { "rid": string; };
  "contest_finding_api_v1_tasks__tid__findings__fid__contest_post": { "tid": string; "fid": string; };
  "context_fit_metrics_summary_api_v1_context_fit_metrics_get": Record<string, never>;
  "context_fit_replay_api_v1_context_fit_replay__run_id__get": { "run_id": string; };
  "context_manifest_api_v1_runs__rid__context_manifest_get": { "rid": string; };
  "context_note_task_api_v1_tasks__tid__note_post": { "tid": string; };
  "context_packet_api_v1_runs__rid__context_packet_get": { "rid": string; };
  "control_tick_api_v1_control_tick_post": Record<string, never>;
  "create_action_api_v1_action_cards_post": Record<string, never>;
  "create_check_job_api_v1_check_jobs_post": Record<string, never>;
  "create_delegation_request_api_v1_tasks__tid__delegation_requests_post": { "tid": string; };
  "create_dispatch_api_v1_tasks__tid__dispatches_post": { "tid": string; };
  "create_draft_api_v1_board_drafts_post": Record<string, never>;
  "create_evaluation_annotation_api_v1_evaluations__evaluation_id__annotations_post": { "evaluation_id": string; };
  "create_finding_api_v1_tasks__tid__findings_post": { "tid": string; };
  "create_mcp_server_api_v1_mcp_servers_post": Record<string, never>;
  "create_poc_job_api_v1_poc_jobs_post": Record<string, never>;
  "create_proposal_api_v1_proposals_post": Record<string, never>;
  "create_proposal_api_v1_runtime_proposals_post": Record<string, never>;
  "create_quality_review_api_v1_tasks__tid__quality_reviews_post": { "tid": string; };
  "create_role_api_v1_roles_post": Record<string, never>;
  "create_skill_api_v1_skills_post": Record<string, never>;
  "create_task_api_v1_tasks_post": Record<string, never>;
  "create_task_deliverable_api_v1_tasks__tid__deliverables_post": { "tid": string; };
  "create_task_knowledge_api_v1_tasks__tid__knowledge_post": { "tid": string; };
  "create_task_reply_api_v1_tasks__tid__replies_post": { "tid": string; };
  "create_template_api_v1_workflow_templates_post": Record<string, never>;
  "create_workflow_revision_api_v1_workflows__wid__revisions_post": { "wid": string; };
  "create_workspace_api_v1_workspaces_post": Record<string, never>;
  "create_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_post": { "ws_id": string; };
  "decide_context_slot_api_v1_context_slots_decision_post": Record<string, never>;
  "decide_step_api_v1_workflows__wid__steps__sid__decide_post": { "wid": string; "sid": string; };
  "decompose_api_v1_board_decompose_post": Record<string, never>;
  "dedupe_config_versions_api_v1_roles__slug__versions_dedupe_config_post": { "slug": string; };
  "delete_finding_api_v1_tasks__tid__findings__fid__delete": { "tid": string; "fid": string; };
  "delete_knowledge_api_v1_me_knowledge__note_id__delete": { "note_id": string; };
  "delete_lesson_api_v1_lessons__lid__delete": { "lid": string; };
  "delete_mcp_server_api_v1_mcp_servers__mid__delete": { "mid": string; };
  "delete_reminder_api_v1_reminders__rid__delete": { "rid": string; };
  "delete_role_api_v1_roles__slug__delete": { "slug": string; };
  "delete_runtime_api_v1_runtimes__rid__delete": { "rid": string; };
  "delete_skill_api_v1_skills__sid__delete": { "sid": string; };
  "delete_task_api_v1_tasks__tid__delete": { "tid": string; };
  "delete_task_deliverable_api_v1_tasks__tid__deliverables__did__delete": { "tid": string; "did": string; };
  "delete_task_knowledge_api_v1_tasks__tid__knowledge__kid__delete": { "tid": string; "kid": string; };
  "delete_template_api_v1_workflow_templates__tid__delete": { "tid": string; };
  "delete_workspace_api_v1_workspaces__ws_id__delete": { "ws_id": string; };
  "delete_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__delete": { "ws_id": string; "kid": string; };
  "discover_runtimes_api_v1_runtimes_discover_post": Record<string, never>;
  "dismiss_human_todo_api_v1_human_todos__todo_id__dismiss_post": { "todo_id": string; };
  "dismiss_suggested_repo_api_v1_tasks__tid__knowledge_repos__repo__dismiss_post": { "tid": string; "repo": string; };
  "dispatch_task_api_v1_tasks__tid__dispatch_post": { "tid": string; };
  "download_check_job_artifact_api_v1_check_jobs__job_id__artifacts__rel_path__get": { "job_id": string; "rel_path": string; };
  "download_deliverable_archive_api_v1_tasks__tid__deliverables__did__archive_get": { "tid": string; "did": string; };
  "download_poc_job_artifact_api_v1_poc_jobs__job_id__artifacts__rel_path__get": { "job_id": string; "rel_path": string; };
  "download_replay_log_api_v1_tasks__tid__replay_log_get": { "tid": string; };
  "draft_participants_api_v1_board_drafts__did__participants_get": { "did": string; };
  "duplicate_api_v1_workflow_templates__tid__duplicate_post": { "tid": string; };
  "edit_clarification_brief_api_v1_tasks__tid__clarification_brief_put": { "tid": string; };
  "edit_task_mention_api_v1_tasks__tid__mentions__mention_id__patch": { "tid": string; "mention_id": string; };
  "effective_config_api_v1_roles__slug__effective_config_get": { "slug": string; };
  "enqueue_evaluation_api_v1_rsi_roles__slug__evaluations_post": { "slug": string; };
  "ensure_baseline_api_v1_roles__slug__versions_baseline_post": { "slug": string; };
  "ensure_onboarding_role_api_v1_roles_onboarding_ensure_post": Record<string, never>;
  "escalate_step_api_v1_workflows__wid__steps__sid__escalate_post": { "wid": string; "sid": string; };
  "estimate_tools_api_v1_tools_estimate_post": Record<string, never>;
  "event_log_api_v1_event_log_get": Record<string, never>;
  "events_api_v1_events_get": Record<string, never>;
  "events_stats_api_v1_events_stats_get": Record<string, never>;
  "expand_role_api_v1_roles_expand_post": Record<string, never>;
  "explain_task_knowledge_api_v1_tasks__tid__knowledge_explain_get": { "tid": string; };
  "export_api_v1_runtime_proposals__proposal_id__export_post": { "proposal_id": string; };
  "export_version_api_v1_roles__slug__versions__version__export_get": { "slug": string; "version": number; };
  "external_submit_finding_api_v1_tasks__tid__findings__fid__external_submit_post": { "tid": string; "fid": string; };
  "external_submit_findings_api_v1_tasks__tid__findings_external_submit_post": { "tid": string; };
  "false_positive_finding_api_v1_tasks__tid__findings__fid__false_positive_post": { "tid": string; "fid": string; };
  "fill_lesson_api_v1_lessons__lid__fill_post": { "lid": string; };
  "fill_role_knowledge_api_v1_me_knowledge__note_id__fill_post": { "note_id": string; };
  "finding_schema_api_v1_tasks__tid__findings_schema_get": { "tid": string; };
  "finding_summary_api_v1_tasks__tid__findings_summary_get": { "tid": string; };
  "fire_now_api_v1_reminders__rid__fire_now_post": { "rid": string; };
  "freeze_all_api_v1_control_freeze_all_post": Record<string, never>;
  "freeze_suite_api_v1_rsi_suite_freeze_post": Record<string, never>;
  "full_reset_api_v1_runs__rid__full_reset_post": { "rid": string; };
  "generate_role_api_v1_roles__slug__generate_post": { "slug": string; };
  "get_budget_api_v1_budget_get": Record<string, never>;
  "get_check_job_api_v1_check_jobs__job_id__get": { "job_id": string; };
  "get_check_job_evidence_api_v1_check_jobs__job_id__evidence_get": { "job_id": string; };
  "get_check_job_log_api_v1_check_jobs__job_id__log_get": { "job_id": string; };
  "get_check_job_result_api_v1_check_jobs__job_id__result_get": { "job_id": string; };
  "get_check_ledger_api_v1_workflows__wid__check_ledger_get": { "wid": string; };
  "get_check_ledger_rows_api_v1_workflows__wid__check_ledger_rows_get": { "wid": string; };
  "get_clarification_api_v1_tasks__tid__clarification_get": { "tid": string; };
  "get_clarification_ledger_api_v1_tasks__tid__clarification_ledger_get": { "tid": string; };
  "get_cycle_slices_api_v1_workflows__wid__cycles__cid__slices_get": { "wid": string; "cid": string; };
  "get_cycle_split_plan_api_v1_cycle_split_plans__plan_id__get": { "plan_id": string; };
  "get_default_runtime_api_v1_runtimes_default_get": Record<string, never>;
  "get_deliverable_completeness_api_v1_tasks__tid__deliverables_completeness_get": { "tid": string; };
  "get_diagnostics_api_v1_system_diagnostics_get": Record<string, never>;
  "get_dispatch_decision_api_v1_control_dispatch_decision_get": Record<string, never>;
  "get_dispatch_plan_api_v1_workflows__wid__dispatch_plan_get": { "wid": string; };
  "get_dispatch_plan_api_v1_workflows__wid__explain_get": { "wid": string; };
  "get_dossier_api_v1_workflows__wid__dossier_get": { "wid": string; };
  "get_draft_api_v1_board_drafts__did__get": { "did": string; };
  "get_entry_materials_api_v1_slices__sid__entry_materials_get": { "sid": string; };
  "get_evaluation_api_v1_rsi_evaluations__run_id__get": { "run_id": string; };
  "get_evidence_api_v1_workflows__wid__evidence_get": { "wid": string; };
  "get_execution_cycles_api_v1_workflows__wid__cycles_get": { "wid": string; };
  "get_execution_slices_api_v1_workflows__wid__execution_slices_get": { "wid": string; };
  "get_finding_api_v1_tasks__tid__findings__fid__get": { "tid": string; "fid": string; };
  "get_finding_artifacts_api_v1_tasks__tid__findings__fid__artifacts_get": { "tid": string; "fid": string; };
  "get_freeze_api_v1_control_freeze_get": Record<string, never>;
  "get_graph_api_v1_workflows__wid__graph_get": { "wid": string; };
  "get_hitl_metrics_api_v1_hitl_metrics_get": Record<string, never>;
  "get_human_todo_api_v1_human_todos__todo_id__get": { "todo_id": string; };
  "get_inbox_api_v1_inbox_get": Record<string, never>;
  "get_invariants_api_v1_system_invariants_get": Record<string, never>;
  "get_issue_tracker_api_v1_tooling_issue_tracker_get": Record<string, never>;
  "get_job_api_v1_jobs__job_id__get": { "job_id": string; };
  "get_knowledge_api_v1_me_knowledge__note_id__get": { "note_id": string; };
  "get_lesson_api_v1_lessons__lid__get": { "lid": string; };
  "get_markdown_api_v1_runtime_proposals__proposal_id__markdown_get": { "proposal_id": string; };
  "get_mcp_server_api_v1_mcp_servers__mid__get": { "mid": string; };
  "get_me_api_v1_me_get": Record<string, never>;
  "get_meta_api_v1_system_meta_get": Record<string, never>;
  "get_metrics_api_v1_system_metrics_get": Record<string, never>;
  "get_metrics_api_v1_workflows__wid__metrics_get": { "wid": string; };
  "get_operations_status_api_v1_operations_status_get": Record<string, never>;
  "get_packet_api_v1_workflows__wid__steps__sid__packet_get": { "wid": string; "sid": string; };
  "get_poc_job_api_v1_poc_jobs__job_id__get": { "job_id": string; };
  "get_poc_job_evidence_api_v1_poc_jobs__job_id__evidence_get": { "job_id": string; };
  "get_poc_job_log_api_v1_poc_jobs__job_id__log_get": { "job_id": string; };
  "get_principles_api_v1_me_memory_principles_get": Record<string, never>;
  "get_proposal_api_v1_runtime_proposals__proposal_id__get": { "proposal_id": string; };
  "get_reconcile_api_v1_system_reconcile_get": Record<string, never>;
  "get_release_api_v1_workflows__wid__releases__release_id__get": { "wid": string; "release_id": string; };
  "get_rework_packets_api_v1_workflows__wid__rework_packets_get": { "wid": string; };
  "get_role_api_v1_roles__slug__get": { "slug": string; };
  "get_run_api_v1_runs__rid__get": { "rid": string; };
  "get_runtime_api_v1_runtimes__rid__get": { "rid": string; };
  "get_runtime_definition_api_v1_runtimes__rid__definition_get": { "rid": string; };
  "get_skill_api_v1_skills__sid__get": { "sid": string; };
  "get_slices_api_v1_workflows__wid__slices_get": { "wid": string; };
  "get_split_plan_context_api_v1_workflows__wid__split_plan_context_get": { "wid": string; };
  "get_task_api_v1_tasks__tid__get": { "tid": string; };
  "get_task_deliverable_file_api_v1_tasks__tid__deliverables__did__file_get": { "tid": string; "did": string; };
  "get_task_deliverables_api_v1_tasks__tid__deliverables_get": { "tid": string; };
  "get_task_dossier_api_v1_tasks__tid__dossier_get": { "tid": string; };
  "get_task_evaluations_api_v1_tasks__tid__evaluations_get": { "tid": string; };
  "get_task_knowledge_repos_api_v1_tasks__tid__knowledge_repos_get": { "tid": string; };
  "get_task_workflow_api_v1_tasks__tid__workflow_get": { "tid": string; };
  "get_task_workflow_summary_api_v1_tasks__tid__workflow_summary_get": { "tid": string; };
  "get_template_api_v1_workflow_templates__tid__get": { "tid": string; };
  "get_version_api_v1_workflow_templates__tid__versions__version__get": { "tid": string; "version": number; };
  "get_workflow_api_v1_workflows__wid__get": { "wid": string; };
  "get_workflow_contract_api_v1_workflows__wid__contract_get": { "wid": string; };
  "get_workflow_summary_api_v1_workflows__wid__summary_get": { "wid": string; };
  "get_workflow_weight_api_v1_tasks__tid__workflow_weight_get": { "tid": string; };
  "get_working_set_api_v1_roles__slug__working_set_get": { "slug": string; };
  "get_workspace_api_v1_workspaces__ws_id__get": { "ws_id": string; };
  "harvest_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_harvest_post": { "ws_id": string; };
  "health_runtime_api_v1_runtimes__rid__health_post": { "rid": string; };
  "heartbeat_task_api_v1_tasks__tid__heartbeat_post": { "tid": string; };
  "import_mcp_api_v1_tooling_import_mcp_post": Record<string, never>;
  "import_preview_api_v1_roles_import_preview_post": Record<string, never>;
  "import_role_api_v1_roles_import_post": Record<string, never>;
  "import_skills_api_v1_tooling_import_skills_post": Record<string, never>;
  "import_sources_api_v1_workflow_templates_import_sources_get": Record<string, never>;
  "import_template_api_v1_workflow_templates_import_post": Record<string, never>;
  "import_workspace_brief_api_v1_tasks__tid__clarification_import_post": { "tid": string; };
  "instantiate_cycle_slices_api_v1_cycle_split_plans__plan_id__instantiate_post": { "plan_id": string; };
  "knowledge_index_api_v1_me_knowledge_index_get": Record<string, never>;
  "knowledge_library_stats_api_v1_knowledge_stats_get": Record<string, never>;
  "knowledge_quality_summary_api_v1_knowledge_quality_summary_get": Record<string, never>;
  "knowledge_review_candidates_api_v1_knowledge_review_candidates_get": Record<string, never>;
  "lesson_consolidation_apply_api_v1_lessons_consolidation_apply_post": Record<string, never>;
  "lesson_consolidation_dry_run_api_v1_lessons_consolidation_dry_run_get": Record<string, never>;
  "lesson_consolidation_review_api_v1_lessons_consolidation_review_post": Record<string, never>;
  "lesson_health_api_v1_lessons_health_get": Record<string, never>;
  "list_actions_api_v1_action_cards_get": Record<string, never>;
  "list_audit_api_v1_audit_get": Record<string, never>;
  "list_candidates_api_v1_rsi_candidates_get": Record<string, never>;
  "list_candidates_api_v1_workflows__wid__candidates_get": { "wid": string; };
  "list_check_job_artifacts_api_v1_check_jobs__job_id__artifacts_get": { "job_id": string; };
  "list_check_jobs_api_v1_check_jobs_get": Record<string, never>;
  "list_children_api_v1_tasks__tid__children_get": { "tid": string; };
  "list_context_slots_api_v1_context_slots_get": Record<string, never>;
  "list_cycle_split_plans_api_v1_workflows__wid__cycle_split_plans_get": { "wid": string; };
  "list_cycle_working_sets_api_v1_cycles__cid__working_sets_get": { "cid": string; };
  "list_decisions_api_v1_tasks__tid__decisions_get": { "tid": string; };
  "list_delegation_requests_api_v1_tasks__tid__delegation_requests_get": { "tid": string; };
  "list_delegations_api_v1_tasks__tid__delegations_get": { "tid": string; };
  "list_deliverable_entries_api_v1_tasks__tid__deliverables__did__entries_get": { "tid": string; "did": string; };
  "list_dispatches_api_v1_tasks__tid__dispatches_get": { "tid": string; };
  "list_drafts_api_v1_board_drafts_get": Record<string, never>;
  "list_evaluations_api_v1_rsi_roles__slug__evaluations_get": { "slug": string; };
  "list_feature_flags_api_v1_features_get": Record<string, never>;
  "list_findings_api_v1_tasks__tid__findings_get": { "tid": string; };
  "list_flat_slices_api_v1_workflows__wid__flat_slices_get": { "wid": string; };
  "list_human_todos_api_v1_human_todos_get": Record<string, never>;
  "list_jobs_api_v1_jobs_get": Record<string, never>;
  "list_knowledge_cards_api_v1_knowledge_cards_get": Record<string, never>;
  "list_leases_api_v1_tasks__tid__leases_get": { "tid": string; };
  "list_lessons_api_v1_lessons_get": Record<string, never>;
  "list_mcp_servers_api_v1_mcp_servers_get": Record<string, never>;
  "list_members_api_v1_workspaces__ws_id__members_get": { "ws_id": string; };
  "list_participants_api_v1_workspaces__ws_id__participants_get": { "ws_id": string; };
  "list_pending_lessons_api_v1_lessons_pending_get": Record<string, never>;
  "list_poc_job_artifacts_api_v1_poc_jobs__job_id__artifacts_get": { "job_id": string; };
  "list_poc_jobs_api_v1_poc_jobs_get": Record<string, never>;
  "list_proposals_api_v1_proposals_get": Record<string, never>;
  "list_proposals_api_v1_runtime_proposals_get": Record<string, never>;
  "list_quality_reviews_api_v1_tasks__tid__quality_reviews_get": { "tid": string; };
  "list_releases_api_v1_workflows__wid__releases_get": { "wid": string; };
  "list_reminders_api_v1_reminders_get": Record<string, never>;
  "list_role_runtimes_api_v1_roles_runtime_get": Record<string, never>;
  "list_roles_api_v1_roles_get": Record<string, never>;
  "list_runs_api_v1_runs_get": Record<string, never>;
  "list_runtime_circuits_api_v1_control_runtime_circuits_get": Record<string, never>;
  "list_runtime_models_api_v1_runtimes__rid__models_get": { "rid": string; };
  "list_runtimes_api_v1_runtimes_get": Record<string, never>;
  "list_skills_api_v1_skills_get": Record<string, never>;
  "list_task_knowledge_api_v1_tasks__tid__knowledge_get": { "tid": string; };
  "list_task_knowledge_cards_api_v1_knowledge_task_cards_get": Record<string, never>;
  "list_task_planning_feedback_api_v1_tasks__task_id__planning_feedback_get": { "task_id": string; };
  "list_task_rework_packets_api_v1_tasks__tid__rework_packets_get": { "tid": string; };
  "list_task_subagents_api_v1_tasks__tid__subagents_get": { "tid": string; };
  "list_task_workflows_api_v1_tasks__tid__workflows_get": { "tid": string; };
  "list_tasks_api_v1_tasks_get": Record<string, never>;
  "list_tasks_page_api_v1_tasks_page_get": Record<string, never>;
  "list_templates_api_v1_board_templates_get": Record<string, never>;
  "list_templates_api_v1_workflow_templates_get": Record<string, never>;
  "list_tool_presets_api_v1_tools_presets_get": Record<string, never>;
  "list_work_items_api_v1_work_items_get": Record<string, never>;
  "list_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_get": { "ws_id": string; };
  "list_workspaces_api_v1_workspaces_get": Record<string, never>;
  "mcp_server_tools_api_v1_mcp_servers__mid__tools_get": { "mid": string; };
  "mention_task_api_v1_tasks__tid__mention_post": { "tid": string; };
  "merge_workspace_api_v1_workspaces__ws_id__merge_post": { "ws_id": string; };
  "message_role_api_v1_roles__slug__message_post": { "slug": string; };
  "migrate_v2_api_v1_workflow_templates__tid__migrate_v2_post": { "tid": string; };
  "observations_api_v1_rsi_roles__slug__observations_get": { "slug": string; };
  "patch_task_api_v1_tasks__tid__patch": { "tid": string; };
  "pause_workflow_api_v1_operations_workflows__wid__pause_post": { "wid": string; };
  "plan_step_api_v1_workflows__wid__steps__sid__plan_post": { "wid": string; "sid": string; };
  "plan_task_api_v1_tasks__tid__plan_post": { "tid": string; };
  "post_frontend_metrics_api_v1_system_frontend_metrics_post": Record<string, never>;
  "preview_apply_api_v1_workflow_templates__tid__preview_apply_post": { "tid": string; };
  "preview_finding_batch_api_v1_tasks__tid__findings_batch_preview_post": { "tid": string; };
  "preview_workflow_revision_api_v1_workflows__wid__revisions_preview_post": { "wid": string; };
  "preview_workspace_brief_api_v1_tasks__tid__clarification_workspace_brief_get": { "tid": string; };
  "probe_runtime_api_v1_runtimes__rid__probe_post": { "rid": string; };
  "promote_task_knowledge_api_v1_tasks__tid__knowledge__kid__promote_post": { "tid": string; "kid": string; };
  "propose_lesson_api_v1_lessons_pending_post": Record<string, never>;
  "publish_api_v1_workflow_templates__tid__publish_post": { "tid": string; };
  "publish_cycle_split_plan_api_v1_cycle_split_plans__plan_id__publish_post": { "plan_id": string; };
  "publish_role_api_v1_roles__slug__publish_post": { "slug": string; };
  "publish_status_api_v1_roles__slug__publish_get": { "slug": string; };
  "put_principles_api_v1_me_memory_principles_put": Record<string, never>;
  "put_runtime_definition_api_v1_runtimes__rid__definition_put": { "rid": string; };
  "reap_context_slots_api_v1_context_slots_reap_post": Record<string, never>;
  "reauto_task_knowledge_repos_api_v1_tasks__tid__knowledge_repos_auto_post": { "tid": string; };
  "rebuild_dossier_api_v1_workflows__wid__dossier_rebuild_post": { "wid": string; };
  "record_acceptance_evidence_api_v1_workflows__wid__evidence_acceptance_post": { "wid": string; };
  "record_agent_evidence_api_v1_workflows__wid__evidence_agent_post": { "wid": string; };
  "record_entry_material_delivery_api_v1_slices__sid__entry_material_deliveries_post": { "sid": string; };
  "record_entry_material_read_api_v1_slices__sid__entry_material_reads_post": { "sid": string; };
  "recover_human_todo_api_v1_human_todos__todo_id__recover_post": { "todo_id": string; };
  "refresh_packet_api_v1_workflows__wid__steps__sid__packet_refresh_post": { "wid": string; "sid": string; };
  "register_candidate_api_v1_workflows__wid__candidates_post": { "wid": string; };
  "register_runtime_api_v1_runtimes_post": Record<string, never>;
  "reindex_all_api_v1_knowledge_reindex_post": Record<string, never>;
  "reindex_knowledge_api_v1_me_knowledge_reindex_post": Record<string, never>;
  "reject_action_api_v1_action_cards__cid__reject_post": { "cid": string; };
  "reject_candidate_api_v1_rsi_candidates__candidate_id__reject_post": { "candidate_id": string; };
  "reject_check_job_api_v1_check_jobs__job_id__reject_post": { "job_id": string; };
  "reject_delegation_api_v1_tasks__tid__delegation_reject_post": { "tid": string; };
  "reject_draft_api_v1_board_drafts_reject_post": Record<string, never>;
  "reject_lesson_api_v1_lessons__lid__reject_post": { "lid": string; };
  "reject_poc_job_api_v1_poc_jobs__job_id__reject_post": { "job_id": string; };
  "reject_proposal_api_v1_proposals__pid__reject_post": { "pid": string; };
  "reject_workflow_revision_api_v1_workflows__wid__reject_post": { "wid": string; };
  "reject_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__reject_post": { "ws_id": string; "kid": string; };
  "release_candidate_api_v1_workflows__wid__releases_post": { "wid": string; };
  "release_reservations_api_v1_tasks__tid__reservations_delete": { "tid": string; };
  "release_run_api_v1_runs__rid__delete": { "rid": string; };
  "remove_member_api_v1_workspaces__ws_id__members__role_slug__delete": { "ws_id": string; "role_slug": string; };
  "remove_participant_api_v1_workspaces__ws_id__participants__role_slug__delete": { "ws_id": string; "role_slug": string; };
  "remove_reviewer_api_v1_tasks__tid__reviewers__role__delete": { "tid": string; "role": string; };
  "reopen_finding_api_v1_tasks__tid__findings__fid__reopen_post": { "tid": string; "fid": string; };
  "reopen_finding_board_api_v1_tasks__tid__findings_reopen_post": { "tid": string; };
  "reopen_task_api_v1_tasks__tid__reopen_post": { "tid": string; };
  "repair_reconcile_api_v1_system_reconcile_repair_post": Record<string, never>;
  "replan_step_api_v1_workflows__wid__steps__sid__replan_post": { "wid": string; "sid": string; };
  "reply_to_mention_api_v1_mentions__mention_id__reply_post": { "mention_id": string; };
  "repo_card_approve_api_v1_knowledge_repo_cards__card_id__approve_post": { "card_id": string; };
  "repo_card_clean_api_v1_knowledge_repo_cards__card_id__clean_post": { "card_id": string; };
  "repo_card_create_api_v1_knowledge_repos__repo__cards_post": { "repo": string; };
  "repo_card_feedback_api_v1_knowledge_repo_cards__card_id__feedback_post": { "card_id": string; };
  "repo_card_queue_api_v1_knowledge_repo_cards_get": Record<string, never>;
  "repo_card_reject_api_v1_knowledge_repo_cards__card_id__reject_post": { "card_id": string; };
  "repo_card_review_api_v1_knowledge_repo_cards__card_id__review_post": { "card_id": string; };
  "repo_card_to_channel_api_v1_knowledge_repo_cards__card_id__to_channel_post": { "card_id": string; };
  "repo_card_to_shared_api_v1_knowledge_repo_cards__card_id__to_shared_post": { "card_id": string; };
  "repo_card_update_api_v1_knowledge_repo_cards__card_id__patch": { "card_id": string; };
  "repo_cards_api_v1_knowledge_repos__repo__cards_get": { "repo": string; };
  "repo_create_api_v1_knowledge_repos_post": Record<string, never>;
  "repo_list_api_v1_knowledge_repos_get": Record<string, never>;
  "repo_lock_api_v1_knowledge_repos__repo__lock_post": { "repo": string; };
  "repo_merge_api_v1_knowledge_repos__repo__merge_post": { "repo": string; };
  "repo_profile_api_v1_knowledge_repos__repo__get": { "repo": string; };
  "repo_refresh_api_v1_knowledge_repos_refresh_post": Record<string, never>;
  "repo_rename_api_v1_knowledge_repos__repo__rename_post": { "repo": string; };
  "repo_stats_api_v1_knowledge_repos_stats_get": Record<string, never>;
  "repo_suggest_api_v1_knowledge_repos_suggest_post": Record<string, never>;
  "request_finding_changes_api_v1_tasks__tid__findings__fid__request_changes_post": { "tid": string; "fid": string; };
  "request_lesson_completion_api_v1_lessons__lid__request_completion_post": { "lid": string; };
  "request_role_knowledge_completion_api_v1_me_knowledge__note_id__request_completion_post": { "note_id": string; };
  "reserve_paths_api_v1_tasks__tid__reservations_post": { "tid": string; };
  "reset_feature_flag_api_v1_features__key__delete": { "key": string; };
  "reset_my_session_api_v1_me_session_reset_post": Record<string, never>;
  "reset_role_session_api_v1_roles__slug__session_reset_post": { "slug": string; };
  "reset_tokens_api_v1_tokens_reset_post": Record<string, never>;
  "resolve_clarification_question_api_v1_tasks__tid__clarification_questions_resolve_post": { "tid": string; };
  "resolve_human_todo_api_v1_human_todos__todo_id__resolve_post": { "todo_id": string; };
  "resolve_workspace_knowledge_conflicts_api_v1_workspaces__ws_id__knowledge__kid__resolve_conflicts_post": { "ws_id": string; "kid": string; };
  "restart_run_api_v1_runs__rid__restart_post": { "rid": string; };
  "restart_workflow_api_v1_tasks__tid__workflow_restart_post": { "tid": string; };
  "restore_config_api_v1_roles__slug__versions__version__restore_config_post": { "slug": string; "version": number; };
  "restore_lesson_api_v1_lessons__lid__restore_post": { "lid": string; };
  "resubmit_finding_api_v1_tasks__tid__findings__fid__resubmit_post": { "tid": string; "fid": string; };
  "resume_all_api_v1_control_resume_all_post": Record<string, never>;
  "resume_cycles_api_v1_operations_cycles_resume_post": Record<string, never>;
  "resume_publishing_api_v1_operations_publishing_resume_post": Record<string, never>;
  "resume_runtime_circuit_api_v1_control_runtime_circuits__runtime_id__resume_post": { "runtime_id": string; };
  "retro_api_v1_rsi_roles__slug__retro_post": { "slug": string; };
  "retry_job_api_v1_jobs__job_id__retry_post": { "job_id": string; };
  "retry_step_api_v1_workflows__wid__steps__sid__retry_post": { "wid": string; "sid": string; };
  "review_step_api_v1_workflows__wid__steps__sid__review_post": { "wid": string; "sid": string; };
  "review_task_api_v1_tasks__tid__review_post": { "tid": string; };
  "review_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_review_get": { "ws_id": string; };
  "role_catalog_api_v1_roles__slug__catalog_get": { "slug": string; };
  "role_evaluations_api_v1_roles__slug__evaluations_get": { "slug": string; };
  "role_home_api_v1_roles__slug__home_get": { "slug": string; };
  "role_home_file_api_v1_roles__slug__home_file_get": { "slug": string; };
  "role_home_history_api_v1_roles__slug__home_history_get": { "slug": string; };
  "role_metrics_api_v1_roles__slug__metrics_get": { "slug": string; };
  "role_profile_api_v1_roles__slug__profile_get": { "slug": string; };
  "role_runtime_api_v1_roles__slug__runtime_get": { "slug": string; };
  "role_subagents_api_v1_roles__slug__subagents_get": { "slug": string; };
  "role_tools_api_v1_roles__slug__tools_get": { "slug": string; };
  "role_versions_api_v1_roles__slug__versions_get": { "slug": string; };
  "rollback_api_v1_workflow_templates__tid__rollback_post": { "tid": string; };
  "rollback_role_api_v1_operations_roles__slug__rollback__version__post": { "slug": string; "version": number; };
  "rollback_role_api_v1_roles__slug__rollback__version__post": { "slug": string; "version": number; };
  "rsi_backfill_api_v1_rsi_roles__slug__backfill_post": { "slug": string; };
  "rsi_status_api_v1_rsi_roles__slug__status_get": { "slug": string; };
  "run_log_api_v1_runs__rid__log_get": { "rid": string; };
  "run_sandbox_api_v1_runs__rid__sandbox_get": { "rid": string; };
  "run_snapshot_api_v1_runs__rid__snapshot_get": { "rid": string; };
  "run_subagents_api_v1_runs__rid__subagents_get": { "rid": string; };
  "run_timeline_api_v1_runs__rid__timeline_get": { "rid": string; };
  "run_visibility_api_v1_runs__rid__visibility_get": { "rid": string; };
  "runtime_capabilities_api_v1_runtimes__rid__capabilities_get": { "rid": string; };
  "runtime_catalog_api_v1_runtimes__rid__catalog_get": { "rid": string; };
  "runtime_compatibility_api_v1_runtimes_compatibility_get": Record<string, never>;
  "sandbox_provision_api_v1_sandbox_provision_post": Record<string, never>;
  "sandbox_self_check_api_v1_sandbox_self_check_post": Record<string, never>;
  "sandbox_status_api_v1_sandbox_status_get": Record<string, never>;
  "save_clarification_draft_api_v1_tasks__tid__clarification_draft_put": { "tid": string; };
  "save_draft_api_v1_workflow_templates__tid__draft_put": { "tid": string; };
  "save_issue_tracker_api_v1_tooling_issue_tracker_put": Record<string, never>;
  "search_knowledge_api_v1_me_knowledge_search_get": Record<string, never>;
  "search_memory_api_v1_me_memory_search_get": Record<string, never>;
  "session_reset_api_v1_runs__rid__session_reset_post": { "rid": string; };
  "set_default_runtime_api_v1_runtimes_default_put": Record<string, never>;
  "set_freeze_api_v1_control_freeze_post": Record<string, never>;
  "set_plan_seed_api_v1_tasks__task_id__plan_seed_post": { "task_id": string; };
  "set_reviewers_api_v1_tasks__tid__reviewers_post": { "tid": string; };
  "set_role_rsi_api_v1_roles__slug__rsi_put": { "slug": string; };
  "set_workflow_weight_api_v1_tasks__tid__workflow_weight_post": { "tid": string; };
  "similar_lessons_api_v1_lessons__lid__similar_get": { "lid": string; };
  "skill_compat_api_v1_skills__sid__compat_get": { "sid": string; };
  "skill_versions_api_v1_skills__sid__versions_get": { "sid": string; };
  "skip_clarification_api_v1_tasks__tid__clarification_skip_post": { "tid": string; };
  "snapshot_gc_api_v1_roles__slug__versions_gc_post": { "slug": string; };
  "start_clarification_api_v1_tasks__tid__clarification_start_post": { "tid": string; };
  "start_run_api_v1_runs_post": Record<string, never>;
  "stop_cycles_api_v1_operations_cycles_stop_post": Record<string, never>;
  "stop_publishing_api_v1_operations_publishing_stop_post": Record<string, never>;
  "submit_cycle_split_plan_api_v1_workflows__wid__cycle_split_plans_post": { "wid": string; };
  "submit_finding_api_v1_tasks__tid__findings__fid__submit_post": { "tid": string; "fid": string; };
  "submit_job_route_api_v1_jobs_post": Record<string, never>;
  "submit_step_api_v1_workflows__wid__steps__sid__submit_post": { "wid": string; "sid": string; };
  "submit_task_api_v1_tasks__tid__submit_post": { "tid": string; };
  "submit_working_set_api_v1_slices__sid__working_set_post": { "sid": string; };
  "suite_status_api_v1_rsi_suite_status_get": Record<string, never>;
  "switch_version_api_v1_roles__slug__versions__version__switch_post": { "slug": string; "version": number; };
  "task_activities_api_v1_tasks__tid__activities_get": { "tid": string; };
  "task_bids_api_v1_tasks__tid__bids_get": { "tid": string; };
  "task_config_snapshot_api_v1_tasks__tid__config_snapshot_get": { "tid": string; };
  "task_diff_api_v1_tasks__tid__diff_get": { "tid": string; };
  "task_events_api_v1_tasks__tid__events_get": { "tid": string; };
  "task_role_states_api_v1_tasks__tid__role_states_get": { "tid": string; };
  "task_role_states_batch_api_v1_tasks_role_states_get": Record<string, never>;
  "task_status_summary_api_v1_tasks_status_summary_get": Record<string, never>;
  "task_timeline_api_v1_tasks__tid__timeline_get": { "tid": string; };
  "terminate_workflow_api_v1_operations_workflows__wid__terminate_post": { "wid": string; };
  "test_issue_tracker_api_v1_tooling_issue_tracker_test_post": Record<string, never>;
  "test_mcp_server_api_v1_mcp_servers__mid__test_post": { "mid": string; };
  "token_summary_api_v1_tokens_get": Record<string, never>;
  "topic_repo_list_api_v1_knowledge_topic_repos_get": Record<string, never>;
  "transition_api_v1_runtime_proposals__proposal_id__transition_post": { "proposal_id": string; };
  "trigger_api_v1_rsi_roles__slug__trigger_get": { "slug": string; };
  "unarchive_task_api_v1_tasks__tid__unarchive_post": { "tid": string; };
  "unclaim_task_api_v1_tasks__tid__unclaim_post": { "tid": string; };
  "undo_supersede_api_v1_lessons__lid__undo_supersede_post": { "lid": string; };
  "update_budget_api_v1_budget_put": Record<string, never>;
  "update_draft_api_v1_board_drafts__did__patch": { "did": string; };
  "update_feature_flag_api_v1_features__key__put": { "key": string; };
  "update_feature_group_api_v1_features_put": Record<string, never>;
  "update_finding_api_v1_tasks__tid__findings__fid__patch": { "tid": string; "fid": string; };
  "update_lesson_api_v1_lessons__lid__put": { "lid": string; };
  "update_mcp_server_api_v1_mcp_servers__mid__put": { "mid": string; };
  "update_member_api_v1_workspaces__ws_id__members__role_slug__patch": { "ws_id": string; "role_slug": string; };
  "update_planning_feedback_status_api_v1_planning_feedback__anomaly_id__status_post": { "anomaly_id": number; };
  "update_reminder_api_v1_reminders__rid__put": { "rid": string; };
  "update_role_api_v1_roles__slug__put": { "slug": string; };
  "update_role_avatar_api_v1_roles__slug__avatar_put": { "slug": string; };
  "update_role_catalog_api_v1_roles__slug__catalog_put": { "slug": string; };
  "update_role_profile_api_v1_roles__slug__profile_put": { "slug": string; };
  "update_role_runtime_api_v1_roles__slug__runtime_put": { "slug": string; };
  "update_role_tools_api_v1_roles__slug__tools_put": { "slug": string; };
  "update_runtime_api_v1_runtimes__rid__put": { "rid": string; };
  "update_skill_api_v1_skills__sid__put": { "sid": string; };
  "update_task_deliverable_api_v1_tasks__tid__deliverables__did__patch": { "tid": string; "did": string; };
  "update_task_knowledge_api_v1_tasks__tid__knowledge__kid__patch": { "tid": string; "kid": string; };
  "update_workspace_api_v1_workspaces__ws_id__patch": { "ws_id": string; };
  "update_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__patch": { "ws_id": string; "kid": string; };
  "validate_clarification_draft_api_v1_tasks__tid__clarification_draft_validate_post": { "tid": string; };
  "validate_draft_api_v1_board_drafts_validate_post": Record<string, never>;
  "validate_template_api_v1_workflow_templates__tid__validate_post": { "tid": string; };
  "verify_release_api_v1_workflows__wid__releases__release_id__verify_post": { "wid": string; "release_id": string; };
  "version_diff_api_v1_roles__slug__versions__version__diff_get": { "slug": string; "version": number; };
  "version_performance_api_v1_roles__slug__versions__version__performance_get": { "slug": string; "version": number; };
  "versions_api_v1_workflow_templates__tid__versions_get": { "tid": string; };
  "versions_duplicates_api_v1_roles__slug__versions_duplicates_get": { "slug": string; };
  "versions_purge_api_v1_roles__slug__versions_purge_post": { "slug": string; };
  "versions_summary_api_v1_roles__slug__versions_summary_get": { "slug": string; };
  "withdraw_delegation_api_v1_tasks__tid__delegation_withdraw_post": { "tid": string; };
  "withdraw_finding_api_v1_tasks__tid__findings__fid__withdraw_post": { "tid": string; "fid": string; };
  "withdraw_task_mention_api_v1_tasks__tid__mentions__mention_id__withdraw_post": { "tid": string; "mention_id": string; };
  "workspace_diff_api_v1_workspaces__ws_id__diff_get": { "ws_id": string; };
  "workspace_tree_api_v1_workspaces__ws_id__tree_get": { "ws_id": string; };
  "write_instruction_api_v1_me_instruction_post": Record<string, never>;
  "write_note_api_v1_me_notes_post": Record<string, never>;
}

export interface OperationQueryParams {
  "accept_clarification_questions_api_v1_tasks__tid__clarification_questions_accept_post": Record<string, never>;
  "accept_covered_delegation_api_v1_tasks__tid__delegation_accept_covered_post": Record<string, never>;
  "accept_delegation_api_v1_tasks__tid__delegation_accept_post": Record<string, never>;
  "accept_suggested_repo_api_v1_tasks__tid__knowledge_repos__repo__accept_post": Record<string, never>;
  "ack_human_todo_api_v1_human_todos__todo_id__ack_post": Record<string, never>;
  "ack_inbox_item_api_v1_inbox_ack_post": Record<string, never>;
  "act_on_quality_review_api_v1_tasks__tid__quality_reviews__rid__actions_post": Record<string, never>;
  "add_deps_api_v1_tasks__tid__deps_post": Record<string, never>;
  "add_evidence_api_v1_runtime_proposals__proposal_id__evidence_post": Record<string, never>;
  "add_member_api_v1_workspaces__ws_id__members_post": Record<string, never>;
  "add_participant_api_v1_workspaces__ws_id__participants_post": Record<string, never>;
  "add_reminder_api_v1_reminders_post": Record<string, never>;
  "add_suite_item_api_v1_rsi_suite_items_post": { "suite_id": string; };
  "append_memory_api_v1_me_memory_post": Record<string, never>;
  "apply_template_api_v1_tasks__task_id__workflow_from_template_post": Record<string, never>;
  "approve_action_api_v1_action_cards__cid__approve_post": Record<string, never>;
  "approve_candidate_api_v1_rsi_candidates__candidate_id__approve_post": Record<string, never>;
  "approve_check_job_api_v1_check_jobs__job_id__approve_post": Record<string, never>;
  "approve_drafts_api_v1_board_drafts_approve_post": Record<string, never>;
  "approve_lesson_api_v1_lessons__lid__approve_post": Record<string, never>;
  "approve_poc_job_api_v1_poc_jobs__job_id__approve_post": Record<string, never>;
  "approve_proposal_api_v1_proposals__pid__approve_post": Record<string, never>;
  "approve_task_knowledge_api_v1_tasks__tid__knowledge__kid__approve_post": Record<string, never>;
  "approve_workflow_revision_api_v1_workflows__wid__approve_post": Record<string, never>;
  "approve_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__approve_post": Record<string, never>;
  "archive_api_v1_workflow_templates__tid__archive_post": Record<string, never>;
  "archive_completed_tasks_api_v1_tasks_archive_completed_post": { "workspace_id"?: string | null; };
  "archive_lesson_api_v1_lessons__lid__archive_post": Record<string, never>;
  "archive_task_api_v1_tasks__tid__archive_post": Record<string, never>;
  "assign_existing_roles_api_v1_tasks__tid__assign_existing_post": Record<string, never>;
  "assign_roles_api_v1_tasks__tid__assign_post": Record<string, never>;
  "auto_create_role_api_v1_roles_auto_post": Record<string, never>;
  "bind_context_slot_api_v1_context_slots_bind_post": Record<string, never>;
  "bind_workflow_roles_api_v1_workflows__wid__bind_roles_post": Record<string, never>;
  "bind_working_set_api_v1_slices__sid__working_set_binding_post": Record<string, never>;
  "cancel_check_job_api_v1_check_jobs__job_id__cancel_post": Record<string, never>;
  "cancel_poc_job_api_v1_poc_jobs__job_id__cancel_post": Record<string, never>;
  "cancel_task_api_v1_tasks__tid__cancel_post": Record<string, never>;
  "card_template_api_v1_knowledge_card_template_get": { "kind"?: string | null; };
  "card_validate_api_v1_knowledge_card_validate_post": Record<string, never>;
  "check_inbox_api_v1_me_inbox_get": { "task_id"?: string | null; "limit"?: number; "cycle_id"?: string | null; "slice_id"?: string | null; "task_wide"?: boolean; };
  "claim_task_api_v1_tasks__tid__claim_post": Record<string, never>;
  "clarification_versions_api_v1_tasks__tid__clarification_versions_get": Record<string, never>;
  "clear_plan_seed_api_v1_tasks__task_id__plan_seed_delete": Record<string, never>;
  "clear_workflow_weight_api_v1_tasks__tid__workflow_weight_delete": Record<string, never>;
  "clone_role_api_v1_roles__slug__clone_post": Record<string, never>;
  "comment_task_api_v1_tasks__tid__comment_post": Record<string, never>;
  "commit_inbox_api_v1_me_inbox_commit_post": Record<string, never>;
  "compact_memory_api_v1_me_memory_compact_post": Record<string, never>;
  "complete_finding_board_api_v1_tasks__tid__findings_complete_post": Record<string, never>;
  "confirm_clarification_api_v1_tasks__tid__clarification_confirm_post": Record<string, never>;
  "confirm_finding_api_v1_tasks__tid__findings__fid__confirm_post": Record<string, never>;
  "confirm_finding_batch_api_v1_tasks__tid__findings_batch_confirm_post": Record<string, never>;
  "consume_delegation_request_api_v1_delegation_requests__rid__consume_post": Record<string, never>;
  "contest_finding_api_v1_tasks__tid__findings__fid__contest_post": Record<string, never>;
  "context_fit_metrics_summary_api_v1_context_fit_metrics_get": { "task_id"?: string | null; };
  "context_fit_replay_api_v1_context_fit_replay__run_id__get": Record<string, never>;
  "context_manifest_api_v1_runs__rid__context_manifest_get": { "kind"?: string | null; };
  "context_note_task_api_v1_tasks__tid__note_post": Record<string, never>;
  "context_packet_api_v1_runs__rid__context_packet_get": Record<string, never>;
  "control_tick_api_v1_control_tick_post": Record<string, never>;
  "create_action_api_v1_action_cards_post": Record<string, never>;
  "create_check_job_api_v1_check_jobs_post": Record<string, never>;
  "create_delegation_request_api_v1_tasks__tid__delegation_requests_post": Record<string, never>;
  "create_dispatch_api_v1_tasks__tid__dispatches_post": Record<string, never>;
  "create_draft_api_v1_board_drafts_post": Record<string, never>;
  "create_evaluation_annotation_api_v1_evaluations__evaluation_id__annotations_post": Record<string, never>;
  "create_finding_api_v1_tasks__tid__findings_post": Record<string, never>;
  "create_mcp_server_api_v1_mcp_servers_post": Record<string, never>;
  "create_poc_job_api_v1_poc_jobs_post": Record<string, never>;
  "create_proposal_api_v1_proposals_post": Record<string, never>;
  "create_proposal_api_v1_runtime_proposals_post": Record<string, never>;
  "create_quality_review_api_v1_tasks__tid__quality_reviews_post": Record<string, never>;
  "create_role_api_v1_roles_post": Record<string, never>;
  "create_skill_api_v1_skills_post": Record<string, never>;
  "create_task_api_v1_tasks_post": Record<string, never>;
  "create_task_deliverable_api_v1_tasks__tid__deliverables_post": Record<string, never>;
  "create_task_knowledge_api_v1_tasks__tid__knowledge_post": Record<string, never>;
  "create_task_reply_api_v1_tasks__tid__replies_post": Record<string, never>;
  "create_template_api_v1_workflow_templates_post": Record<string, never>;
  "create_workflow_revision_api_v1_workflows__wid__revisions_post": Record<string, never>;
  "create_workspace_api_v1_workspaces_post": Record<string, never>;
  "create_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_post": Record<string, never>;
  "decide_context_slot_api_v1_context_slots_decision_post": Record<string, never>;
  "decide_step_api_v1_workflows__wid__steps__sid__decide_post": Record<string, never>;
  "decompose_api_v1_board_decompose_post": Record<string, never>;
  "dedupe_config_versions_api_v1_roles__slug__versions_dedupe_config_post": { "dry_run"?: boolean; };
  "delete_finding_api_v1_tasks__tid__findings__fid__delete": Record<string, never>;
  "delete_knowledge_api_v1_me_knowledge__note_id__delete": { "role"?: string | null; };
  "delete_lesson_api_v1_lessons__lid__delete": Record<string, never>;
  "delete_mcp_server_api_v1_mcp_servers__mid__delete": Record<string, never>;
  "delete_reminder_api_v1_reminders__rid__delete": Record<string, never>;
  "delete_role_api_v1_roles__slug__delete": Record<string, never>;
  "delete_runtime_api_v1_runtimes__rid__delete": Record<string, never>;
  "delete_skill_api_v1_skills__sid__delete": Record<string, never>;
  "delete_task_api_v1_tasks__tid__delete": { "force"?: boolean; };
  "delete_task_deliverable_api_v1_tasks__tid__deliverables__did__delete": Record<string, never>;
  "delete_task_knowledge_api_v1_tasks__tid__knowledge__kid__delete": Record<string, never>;
  "delete_template_api_v1_workflow_templates__tid__delete": Record<string, never>;
  "delete_workspace_api_v1_workspaces__ws_id__delete": Record<string, never>;
  "delete_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__delete": Record<string, never>;
  "discover_runtimes_api_v1_runtimes_discover_post": Record<string, never>;
  "dismiss_human_todo_api_v1_human_todos__todo_id__dismiss_post": Record<string, never>;
  "dismiss_suggested_repo_api_v1_tasks__tid__knowledge_repos__repo__dismiss_post": Record<string, never>;
  "dispatch_task_api_v1_tasks__tid__dispatch_post": Record<string, never>;
  "download_check_job_artifact_api_v1_check_jobs__job_id__artifacts__rel_path__get": Record<string, never>;
  "download_deliverable_archive_api_v1_tasks__tid__deliverables__did__archive_get": Record<string, never>;
  "download_poc_job_artifact_api_v1_poc_jobs__job_id__artifacts__rel_path__get": Record<string, never>;
  "download_replay_log_api_v1_tasks__tid__replay_log_get": Record<string, never>;
  "draft_participants_api_v1_board_drafts__did__participants_get": Record<string, never>;
  "duplicate_api_v1_workflow_templates__tid__duplicate_post": Record<string, never>;
  "edit_clarification_brief_api_v1_tasks__tid__clarification_brief_put": Record<string, never>;
  "edit_task_mention_api_v1_tasks__tid__mentions__mention_id__patch": Record<string, never>;
  "effective_config_api_v1_roles__slug__effective_config_get": Record<string, never>;
  "enqueue_evaluation_api_v1_rsi_roles__slug__evaluations_post": Record<string, never>;
  "ensure_baseline_api_v1_roles__slug__versions_baseline_post": Record<string, never>;
  "ensure_onboarding_role_api_v1_roles_onboarding_ensure_post": Record<string, never>;
  "escalate_step_api_v1_workflows__wid__steps__sid__escalate_post": Record<string, never>;
  "estimate_tools_api_v1_tools_estimate_post": Record<string, never>;
  "event_log_api_v1_event_log_get": { "task_id"?: string | null; "workflow_id"?: string | null; "event_type"?: string | null; "after_id"?: number; "limit"?: number; };
  "events_api_v1_events_get": { "token"?: string | null; };
  "events_stats_api_v1_events_stats_get": Record<string, never>;
  "expand_role_api_v1_roles_expand_post": Record<string, never>;
  "explain_task_knowledge_api_v1_tasks__tid__knowledge_explain_get": { "role"?: string | null; };
  "export_api_v1_runtime_proposals__proposal_id__export_post": Record<string, never>;
  "export_version_api_v1_roles__slug__versions__version__export_get": Record<string, never>;
  "external_submit_finding_api_v1_tasks__tid__findings__fid__external_submit_post": Record<string, never>;
  "external_submit_findings_api_v1_tasks__tid__findings_external_submit_post": Record<string, never>;
  "false_positive_finding_api_v1_tasks__tid__findings__fid__false_positive_post": Record<string, never>;
  "fill_lesson_api_v1_lessons__lid__fill_post": Record<string, never>;
  "fill_role_knowledge_api_v1_me_knowledge__note_id__fill_post": { "role"?: string | null; };
  "finding_schema_api_v1_tasks__tid__findings_schema_get": Record<string, never>;
  "finding_summary_api_v1_tasks__tid__findings_summary_get": Record<string, never>;
  "fire_now_api_v1_reminders__rid__fire_now_post": Record<string, never>;
  "freeze_all_api_v1_control_freeze_all_post": Record<string, never>;
  "freeze_suite_api_v1_rsi_suite_freeze_post": { "suite_id": string; };
  "full_reset_api_v1_runs__rid__full_reset_post": Record<string, never>;
  "generate_role_api_v1_roles__slug__generate_post": Record<string, never>;
  "get_budget_api_v1_budget_get": Record<string, never>;
  "get_check_job_api_v1_check_jobs__job_id__get": Record<string, never>;
  "get_check_job_evidence_api_v1_check_jobs__job_id__evidence_get": Record<string, never>;
  "get_check_job_log_api_v1_check_jobs__job_id__log_get": Record<string, never>;
  "get_check_job_result_api_v1_check_jobs__job_id__result_get": Record<string, never>;
  "get_check_ledger_api_v1_workflows__wid__check_ledger_get": Record<string, never>;
  "get_check_ledger_rows_api_v1_workflows__wid__check_ledger_rows_get": { "record_type"?: string | null; };
  "get_clarification_api_v1_tasks__tid__clarification_get": Record<string, never>;
  "get_clarification_ledger_api_v1_tasks__tid__clarification_ledger_get": Record<string, never>;
  "get_cycle_slices_api_v1_workflows__wid__cycles__cid__slices_get": Record<string, never>;
  "get_cycle_split_plan_api_v1_cycle_split_plans__plan_id__get": Record<string, never>;
  "get_default_runtime_api_v1_runtimes_default_get": Record<string, never>;
  "get_deliverable_completeness_api_v1_tasks__tid__deliverables_completeness_get": Record<string, never>;
  "get_diagnostics_api_v1_system_diagnostics_get": { "minimum"?: "DEBUG" | "INFO" | "WARNING" | "ERROR" | "CRITICAL"; "source"?: "system" | "scheduler" | "task" | "runtime" | "frontend" | null; "q"?: string; "limit"?: number; };
  "get_dispatch_decision_api_v1_control_dispatch_decision_get": { "task_id": string; "role": string; "now"?: string | null; };
  "get_dispatch_plan_api_v1_workflows__wid__dispatch_plan_get": Record<string, never>;
  "get_dispatch_plan_api_v1_workflows__wid__explain_get": Record<string, never>;
  "get_dossier_api_v1_workflows__wid__dossier_get": { "format"?: string; };
  "get_draft_api_v1_board_drafts__did__get": Record<string, never>;
  "get_entry_materials_api_v1_slices__sid__entry_materials_get": { "attempt_id"?: string | null; };
  "get_evaluation_api_v1_rsi_evaluations__run_id__get": Record<string, never>;
  "get_evidence_api_v1_workflows__wid__evidence_get": { "slice_id"?: string | null; "include_invalidated"?: boolean; };
  "get_execution_cycles_api_v1_workflows__wid__cycles_get": { "loop_item_id"?: string | null; "cycle_id"?: string | null; "limit"?: number | null; "offset"?: number; };
  "get_execution_slices_api_v1_workflows__wid__execution_slices_get": { "cycle_id"?: string | null; "slice_id"?: string | null; "loop_item_id"?: string | null; "status"?: string | null; "limit"?: number | null; "offset"?: number; };
  "get_finding_api_v1_tasks__tid__findings__fid__get": Record<string, never>;
  "get_finding_artifacts_api_v1_tasks__tid__findings__fid__artifacts_get": Record<string, never>;
  "get_freeze_api_v1_control_freeze_get": Record<string, never>;
  "get_graph_api_v1_workflows__wid__graph_get": { "mode"?: string; };
  "get_hitl_metrics_api_v1_hitl_metrics_get": { "now"?: string | null; "since"?: string | null; "until"?: string | null; "task_id"?: string | null; };
  "get_human_todo_api_v1_human_todos__todo_id__get": Record<string, never>;
  "get_inbox_api_v1_inbox_get": Record<string, never>;
  "get_invariants_api_v1_system_invariants_get": { "workflow_id"?: string | null; "task_id"?: string | null; };
  "get_issue_tracker_api_v1_tooling_issue_tracker_get": Record<string, never>;
  "get_job_api_v1_jobs__job_id__get": Record<string, never>;
  "get_knowledge_api_v1_me_knowledge__note_id__get": { "task_id"?: string | null; "role"?: string | null; };
  "get_lesson_api_v1_lessons__lid__get": Record<string, never>;
  "get_markdown_api_v1_runtime_proposals__proposal_id__markdown_get": Record<string, never>;
  "get_mcp_server_api_v1_mcp_servers__mid__get": Record<string, never>;
  "get_me_api_v1_me_get": Record<string, never>;
  "get_meta_api_v1_system_meta_get": Record<string, never>;
  "get_metrics_api_v1_system_metrics_get": Record<string, never>;
  "get_metrics_api_v1_workflows__wid__metrics_get": Record<string, never>;
  "get_operations_status_api_v1_operations_status_get": Record<string, never>;
  "get_packet_api_v1_workflows__wid__steps__sid__packet_get": Record<string, never>;
  "get_poc_job_api_v1_poc_jobs__job_id__get": Record<string, never>;
  "get_poc_job_evidence_api_v1_poc_jobs__job_id__evidence_get": Record<string, never>;
  "get_poc_job_log_api_v1_poc_jobs__job_id__log_get": Record<string, never>;
  "get_principles_api_v1_me_memory_principles_get": Record<string, never>;
  "get_proposal_api_v1_runtime_proposals__proposal_id__get": Record<string, never>;
  "get_reconcile_api_v1_system_reconcile_get": Record<string, never>;
  "get_release_api_v1_workflows__wid__releases__release_id__get": Record<string, never>;
  "get_rework_packets_api_v1_workflows__wid__rework_packets_get": Record<string, never>;
  "get_role_api_v1_roles__slug__get": Record<string, never>;
  "get_run_api_v1_runs__rid__get": Record<string, never>;
  "get_runtime_api_v1_runtimes__rid__get": Record<string, never>;
  "get_runtime_definition_api_v1_runtimes__rid__definition_get": Record<string, never>;
  "get_skill_api_v1_skills__sid__get": Record<string, never>;
  "get_slices_api_v1_workflows__wid__slices_get": Record<string, never>;
  "get_split_plan_context_api_v1_workflows__wid__split_plan_context_get": Record<string, never>;
  "get_task_api_v1_tasks__tid__get": Record<string, never>;
  "get_task_deliverable_file_api_v1_tasks__tid__deliverables__did__file_get": Record<string, never>;
  "get_task_deliverables_api_v1_tasks__tid__deliverables_get": Record<string, never>;
  "get_task_dossier_api_v1_tasks__tid__dossier_get": { "workflow_id"?: string | null; "format"?: string; };
  "get_task_evaluations_api_v1_tasks__tid__evaluations_get": Record<string, never>;
  "get_task_knowledge_repos_api_v1_tasks__tid__knowledge_repos_get": Record<string, never>;
  "get_task_workflow_api_v1_tasks__tid__workflow_get": Record<string, never>;
  "get_task_workflow_summary_api_v1_tasks__tid__workflow_summary_get": Record<string, never>;
  "get_template_api_v1_workflow_templates__tid__get": Record<string, never>;
  "get_version_api_v1_workflow_templates__tid__versions__version__get": Record<string, never>;
  "get_workflow_api_v1_workflows__wid__get": Record<string, never>;
  "get_workflow_contract_api_v1_workflows__wid__contract_get": Record<string, never>;
  "get_workflow_summary_api_v1_workflows__wid__summary_get": Record<string, never>;
  "get_workflow_weight_api_v1_tasks__tid__workflow_weight_get": Record<string, never>;
  "get_working_set_api_v1_roles__slug__working_set_get": Record<string, never>;
  "get_workspace_api_v1_workspaces__ws_id__get": Record<string, never>;
  "harvest_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_harvest_post": Record<string, never>;
  "health_runtime_api_v1_runtimes__rid__health_post": Record<string, never>;
  "heartbeat_task_api_v1_tasks__tid__heartbeat_post": Record<string, never>;
  "import_mcp_api_v1_tooling_import_mcp_post": Record<string, never>;
  "import_preview_api_v1_roles_import_preview_post": Record<string, never>;
  "import_role_api_v1_roles_import_post": Record<string, never>;
  "import_skills_api_v1_tooling_import_skills_post": Record<string, never>;
  "import_sources_api_v1_workflow_templates_import_sources_get": Record<string, never>;
  "import_template_api_v1_workflow_templates_import_post": Record<string, never>;
  "import_workspace_brief_api_v1_tasks__tid__clarification_import_post": Record<string, never>;
  "instantiate_cycle_slices_api_v1_cycle_split_plans__plan_id__instantiate_post": Record<string, never>;
  "knowledge_index_api_v1_me_knowledge_index_get": { "task_id"?: string | null; "role"?: string | null; };
  "knowledge_library_stats_api_v1_knowledge_stats_get": Record<string, never>;
  "knowledge_quality_summary_api_v1_knowledge_quality_summary_get": { "repo"?: string | null; };
  "knowledge_review_candidates_api_v1_knowledge_review_candidates_get": { "repo"?: string | null; "limit"?: number; };
  "lesson_consolidation_apply_api_v1_lessons_consolidation_apply_post": { "repo"?: string | null; "limit"?: number; };
  "lesson_consolidation_dry_run_api_v1_lessons_consolidation_dry_run_get": { "repo"?: string | null; "limit"?: number; };
  "lesson_consolidation_review_api_v1_lessons_consolidation_review_post": Record<string, never>;
  "lesson_health_api_v1_lessons_health_get": Record<string, never>;
  "list_actions_api_v1_action_cards_get": { "status"?: string | null; };
  "list_audit_api_v1_audit_get": { "task_id"?: string | null; "role"?: string | null; "action"?: string | null; "from"?: string | null; "to"?: string | null; "limit"?: number; };
  "list_candidates_api_v1_rsi_candidates_get": { "role"?: string | null; "status"?: string | null; };
  "list_candidates_api_v1_workflows__wid__candidates_get": { "slice_id"?: string | null; };
  "list_check_job_artifacts_api_v1_check_jobs__job_id__artifacts_get": Record<string, never>;
  "list_check_jobs_api_v1_check_jobs_get": { "task_id"?: string | null; "status"?: string | null; "limit"?: number; };
  "list_children_api_v1_tasks__tid__children_get": Record<string, never>;
  "list_context_slots_api_v1_context_slots_get": { "role_slug"?: string | null; "scope"?: string | null; };
  "list_cycle_split_plans_api_v1_workflows__wid__cycle_split_plans_get": { "loop_item_id"?: string | null; };
  "list_cycle_working_sets_api_v1_cycles__cid__working_sets_get": Record<string, never>;
  "list_decisions_api_v1_tasks__tid__decisions_get": { "state"?: string | null; };
  "list_delegation_requests_api_v1_tasks__tid__delegation_requests_get": { "status"?: string | null; };
  "list_delegations_api_v1_tasks__tid__delegations_get": Record<string, never>;
  "list_deliverable_entries_api_v1_tasks__tid__deliverables__did__entries_get": { "limit"?: number; };
  "list_dispatches_api_v1_tasks__tid__dispatches_get": Record<string, never>;
  "list_drafts_api_v1_board_drafts_get": { "workspace_id"?: string | null; "source_task"?: string | null; };
  "list_evaluations_api_v1_rsi_roles__slug__evaluations_get": { "limit"?: number; };
  "list_feature_flags_api_v1_features_get": Record<string, never>;
  "list_findings_api_v1_tasks__tid__findings_get": { "status"?: string | null; "severity"?: string | null; "risk_type"?: string | null; "q"?: string | null; "limit"?: number; };
  "list_flat_slices_api_v1_workflows__wid__flat_slices_get": Record<string, never>;
  "list_human_todos_api_v1_human_todos_get": { "kind"?: string | null; "state"?: string | null; "task_id"?: string | null; "overdue"?: boolean; };
  "list_jobs_api_v1_jobs_get": { "kind"?: string | null; "status"?: string | null; "task_id"?: string | null; "limit"?: number; };
  "list_knowledge_cards_api_v1_knowledge_cards_get": { "status"?: string | null; "kind"?: string | null; "workspace_id"?: string | null; "q"?: string | null; "limit"?: number; "offset"?: number; };
  "list_leases_api_v1_tasks__tid__leases_get": Record<string, never>;
  "list_lessons_api_v1_lessons_get": { "status"?: string | null; "repo"?: string | null; "q"?: string | null; "lifecycle"?: string | null; };
  "list_mcp_servers_api_v1_mcp_servers_get": Record<string, never>;
  "list_members_api_v1_workspaces__ws_id__members_get": Record<string, never>;
  "list_participants_api_v1_workspaces__ws_id__participants_get": Record<string, never>;
  "list_pending_lessons_api_v1_lessons_pending_get": Record<string, never>;
  "list_poc_job_artifacts_api_v1_poc_jobs__job_id__artifacts_get": Record<string, never>;
  "list_poc_jobs_api_v1_poc_jobs_get": { "task_id"?: string | null; "finding_id"?: string | null; "status"?: string | null; "limit"?: number; };
  "list_proposals_api_v1_proposals_get": { "status"?: string | null; };
  "list_proposals_api_v1_runtime_proposals_get": { "status"?: string | null; };
  "list_quality_reviews_api_v1_tasks__tid__quality_reviews_get": Record<string, never>;
  "list_releases_api_v1_workflows__wid__releases_get": Record<string, never>;
  "list_reminders_api_v1_reminders_get": { "role_slug"?: string | null; };
  "list_role_runtimes_api_v1_roles_runtime_get": Record<string, never>;
  "list_roles_api_v1_roles_get": { "include_deleted"?: boolean; };
  "list_runs_api_v1_runs_get": { "role_slug"?: string | null; "task_id"?: string | null; "active"?: boolean; };
  "list_runtime_circuits_api_v1_control_runtime_circuits_get": { "now"?: string | null; };
  "list_runtime_models_api_v1_runtimes__rid__models_get": Record<string, never>;
  "list_runtimes_api_v1_runtimes_get": Record<string, never>;
  "list_skills_api_v1_skills_get": { "runtime"?: string | null; };
  "list_task_knowledge_api_v1_tasks__tid__knowledge_get": { "include_subtasks"?: boolean; "deep"?: boolean; };
  "list_task_knowledge_cards_api_v1_knowledge_task_cards_get": { "status"?: string | null; "workspace_id"?: string | null; "q"?: string | null; "limit"?: number; "offset"?: number; };
  "list_task_planning_feedback_api_v1_tasks__task_id__planning_feedback_get": { "limit"?: number; };
  "list_task_rework_packets_api_v1_tasks__tid__rework_packets_get": Record<string, never>;
  "list_task_subagents_api_v1_tasks__tid__subagents_get": { "status"?: string | null; "limit"?: number; };
  "list_task_workflows_api_v1_tasks__tid__workflows_get": Record<string, never>;
  "list_tasks_api_v1_tasks_get": { "status"?: string | null; "assignee"?: string | null; "workspace_id"?: string | null; "type"?: string | null; "tag"?: string | null; "parent_id"?: string | null; "include_archived"?: boolean; "archived_only"?: boolean; };
  "list_tasks_page_api_v1_tasks_page_get": { "scope"?: string | null; "status"?: string | null; "assignee"?: string | null; "workspace_id"?: string | null; "type"?: string | null; "tag"?: string | null; "parent_id"?: string | null; "include_archived"?: boolean; "archived_only"?: boolean; "limit"?: number; "cursor"?: string | null; };
  "list_templates_api_v1_board_templates_get": Record<string, never>;
  "list_templates_api_v1_workflow_templates_get": { "q"?: string | null; "status"?: string | null; };
  "list_tool_presets_api_v1_tools_presets_get": Record<string, never>;
  "list_work_items_api_v1_work_items_get": { "kind"?: string | null; "pending"?: boolean; "role"?: string | null; "task_id"?: string | null; "limit"?: number; };
  "list_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_get": { "status"?: string | null; "kind"?: string | null; "sort"?: string | null; };
  "list_workspaces_api_v1_workspaces_get": Record<string, never>;
  "mcp_server_tools_api_v1_mcp_servers__mid__tools_get": Record<string, never>;
  "mention_task_api_v1_tasks__tid__mention_post": Record<string, never>;
  "merge_workspace_api_v1_workspaces__ws_id__merge_post": Record<string, never>;
  "message_role_api_v1_roles__slug__message_post": Record<string, never>;
  "migrate_v2_api_v1_workflow_templates__tid__migrate_v2_post": Record<string, never>;
  "observations_api_v1_rsi_roles__slug__observations_get": { "limit"?: number; };
  "patch_task_api_v1_tasks__tid__patch": { "force"?: boolean; };
  "pause_workflow_api_v1_operations_workflows__wid__pause_post": Record<string, never>;
  "plan_step_api_v1_workflows__wid__steps__sid__plan_post": Record<string, never>;
  "plan_task_api_v1_tasks__tid__plan_post": Record<string, never>;
  "post_frontend_metrics_api_v1_system_frontend_metrics_post": Record<string, never>;
  "preview_apply_api_v1_workflow_templates__tid__preview_apply_post": Record<string, never>;
  "preview_finding_batch_api_v1_tasks__tid__findings_batch_preview_post": Record<string, never>;
  "preview_workflow_revision_api_v1_workflows__wid__revisions_preview_post": Record<string, never>;
  "preview_workspace_brief_api_v1_tasks__tid__clarification_workspace_brief_get": Record<string, never>;
  "probe_runtime_api_v1_runtimes__rid__probe_post": Record<string, never>;
  "promote_task_knowledge_api_v1_tasks__tid__knowledge__kid__promote_post": Record<string, never>;
  "propose_lesson_api_v1_lessons_pending_post": Record<string, never>;
  "publish_api_v1_workflow_templates__tid__publish_post": Record<string, never>;
  "publish_cycle_split_plan_api_v1_cycle_split_plans__plan_id__publish_post": Record<string, never>;
  "publish_role_api_v1_roles__slug__publish_post": Record<string, never>;
  "publish_status_api_v1_roles__slug__publish_get": Record<string, never>;
  "put_principles_api_v1_me_memory_principles_put": Record<string, never>;
  "put_runtime_definition_api_v1_runtimes__rid__definition_put": Record<string, never>;
  "reap_context_slots_api_v1_context_slots_reap_post": Record<string, never>;
  "reauto_task_knowledge_repos_api_v1_tasks__tid__knowledge_repos_auto_post": Record<string, never>;
  "rebuild_dossier_api_v1_workflows__wid__dossier_rebuild_post": Record<string, never>;
  "record_acceptance_evidence_api_v1_workflows__wid__evidence_acceptance_post": Record<string, never>;
  "record_agent_evidence_api_v1_workflows__wid__evidence_agent_post": Record<string, never>;
  "record_entry_material_delivery_api_v1_slices__sid__entry_material_deliveries_post": Record<string, never>;
  "record_entry_material_read_api_v1_slices__sid__entry_material_reads_post": Record<string, never>;
  "recover_human_todo_api_v1_human_todos__todo_id__recover_post": Record<string, never>;
  "refresh_packet_api_v1_workflows__wid__steps__sid__packet_refresh_post": Record<string, never>;
  "register_candidate_api_v1_workflows__wid__candidates_post": Record<string, never>;
  "register_runtime_api_v1_runtimes_post": Record<string, never>;
  "reindex_all_api_v1_knowledge_reindex_post": Record<string, never>;
  "reindex_knowledge_api_v1_me_knowledge_reindex_post": { "role"?: string | null; };
  "reject_action_api_v1_action_cards__cid__reject_post": Record<string, never>;
  "reject_candidate_api_v1_rsi_candidates__candidate_id__reject_post": { "note"?: string; };
  "reject_check_job_api_v1_check_jobs__job_id__reject_post": Record<string, never>;
  "reject_delegation_api_v1_tasks__tid__delegation_reject_post": Record<string, never>;
  "reject_draft_api_v1_board_drafts_reject_post": Record<string, never>;
  "reject_lesson_api_v1_lessons__lid__reject_post": Record<string, never>;
  "reject_poc_job_api_v1_poc_jobs__job_id__reject_post": Record<string, never>;
  "reject_proposal_api_v1_proposals__pid__reject_post": Record<string, never>;
  "reject_workflow_revision_api_v1_workflows__wid__reject_post": Record<string, never>;
  "reject_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__reject_post": Record<string, never>;
  "release_candidate_api_v1_workflows__wid__releases_post": Record<string, never>;
  "release_reservations_api_v1_tasks__tid__reservations_delete": Record<string, never>;
  "release_run_api_v1_runs__rid__delete": Record<string, never>;
  "remove_member_api_v1_workspaces__ws_id__members__role_slug__delete": Record<string, never>;
  "remove_participant_api_v1_workspaces__ws_id__participants__role_slug__delete": Record<string, never>;
  "remove_reviewer_api_v1_tasks__tid__reviewers__role__delete": Record<string, never>;
  "reopen_finding_api_v1_tasks__tid__findings__fid__reopen_post": Record<string, never>;
  "reopen_finding_board_api_v1_tasks__tid__findings_reopen_post": Record<string, never>;
  "reopen_task_api_v1_tasks__tid__reopen_post": Record<string, never>;
  "repair_reconcile_api_v1_system_reconcile_repair_post": Record<string, never>;
  "replan_step_api_v1_workflows__wid__steps__sid__replan_post": Record<string, never>;
  "reply_to_mention_api_v1_mentions__mention_id__reply_post": Record<string, never>;
  "repo_card_approve_api_v1_knowledge_repo_cards__card_id__approve_post": Record<string, never>;
  "repo_card_clean_api_v1_knowledge_repo_cards__card_id__clean_post": Record<string, never>;
  "repo_card_create_api_v1_knowledge_repos__repo__cards_post": Record<string, never>;
  "repo_card_feedback_api_v1_knowledge_repo_cards__card_id__feedback_post": Record<string, never>;
  "repo_card_queue_api_v1_knowledge_repo_cards_get": { "status"?: string | null; "q"?: string | null; "limit"?: number; };
  "repo_card_reject_api_v1_knowledge_repo_cards__card_id__reject_post": Record<string, never>;
  "repo_card_review_api_v1_knowledge_repo_cards__card_id__review_post": Record<string, never>;
  "repo_card_to_channel_api_v1_knowledge_repo_cards__card_id__to_channel_post": Record<string, never>;
  "repo_card_to_shared_api_v1_knowledge_repo_cards__card_id__to_shared_post": Record<string, never>;
  "repo_card_update_api_v1_knowledge_repo_cards__card_id__patch": Record<string, never>;
  "repo_cards_api_v1_knowledge_repos__repo__cards_get": { "status"?: string | null; "q"?: string | null; "limit"?: number; };
  "repo_create_api_v1_knowledge_repos_post": Record<string, never>;
  "repo_list_api_v1_knowledge_repos_get": Record<string, never>;
  "repo_lock_api_v1_knowledge_repos__repo__lock_post": Record<string, never>;
  "repo_merge_api_v1_knowledge_repos__repo__merge_post": Record<string, never>;
  "repo_profile_api_v1_knowledge_repos__repo__get": Record<string, never>;
  "repo_refresh_api_v1_knowledge_repos_refresh_post": Record<string, never>;
  "repo_rename_api_v1_knowledge_repos__repo__rename_post": Record<string, never>;
  "repo_stats_api_v1_knowledge_repos_stats_get": Record<string, never>;
  "repo_suggest_api_v1_knowledge_repos_suggest_post": Record<string, never>;
  "request_finding_changes_api_v1_tasks__tid__findings__fid__request_changes_post": Record<string, never>;
  "request_lesson_completion_api_v1_lessons__lid__request_completion_post": Record<string, never>;
  "request_role_knowledge_completion_api_v1_me_knowledge__note_id__request_completion_post": { "role"?: string | null; };
  "reserve_paths_api_v1_tasks__tid__reservations_post": Record<string, never>;
  "reset_feature_flag_api_v1_features__key__delete": Record<string, never>;
  "reset_my_session_api_v1_me_session_reset_post": Record<string, never>;
  "reset_role_session_api_v1_roles__slug__session_reset_post": Record<string, never>;
  "reset_tokens_api_v1_tokens_reset_post": Record<string, never>;
  "resolve_clarification_question_api_v1_tasks__tid__clarification_questions_resolve_post": Record<string, never>;
  "resolve_human_todo_api_v1_human_todos__todo_id__resolve_post": Record<string, never>;
  "resolve_workspace_knowledge_conflicts_api_v1_workspaces__ws_id__knowledge__kid__resolve_conflicts_post": Record<string, never>;
  "restart_run_api_v1_runs__rid__restart_post": Record<string, never>;
  "restart_workflow_api_v1_tasks__tid__workflow_restart_post": Record<string, never>;
  "restore_config_api_v1_roles__slug__versions__version__restore_config_post": { "dry_run"?: boolean; };
  "restore_lesson_api_v1_lessons__lid__restore_post": Record<string, never>;
  "resubmit_finding_api_v1_tasks__tid__findings__fid__resubmit_post": Record<string, never>;
  "resume_all_api_v1_control_resume_all_post": Record<string, never>;
  "resume_cycles_api_v1_operations_cycles_resume_post": Record<string, never>;
  "resume_publishing_api_v1_operations_publishing_resume_post": Record<string, never>;
  "resume_runtime_circuit_api_v1_control_runtime_circuits__runtime_id__resume_post": Record<string, never>;
  "retro_api_v1_rsi_roles__slug__retro_post": Record<string, never>;
  "retry_job_api_v1_jobs__job_id__retry_post": Record<string, never>;
  "retry_step_api_v1_workflows__wid__steps__sid__retry_post": Record<string, never>;
  "review_step_api_v1_workflows__wid__steps__sid__review_post": Record<string, never>;
  "review_task_api_v1_tasks__tid__review_post": Record<string, never>;
  "review_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_review_get": Record<string, never>;
  "role_catalog_api_v1_roles__slug__catalog_get": Record<string, never>;
  "role_evaluations_api_v1_roles__slug__evaluations_get": { "since"?: string | null; "until"?: string | null; };
  "role_home_api_v1_roles__slug__home_get": Record<string, never>;
  "role_home_file_api_v1_roles__slug__home_file_get": { "path": string; };
  "role_home_history_api_v1_roles__slug__home_history_get": { "path"?: string | null; };
  "role_metrics_api_v1_roles__slug__metrics_get": Record<string, never>;
  "role_profile_api_v1_roles__slug__profile_get": Record<string, never>;
  "role_runtime_api_v1_roles__slug__runtime_get": Record<string, never>;
  "role_subagents_api_v1_roles__slug__subagents_get": { "status"?: string | null; "limit"?: number; };
  "role_tools_api_v1_roles__slug__tools_get": Record<string, never>;
  "role_versions_api_v1_roles__slug__versions_get": { "kind"?: string | null; "status"?: string | null; "source"?: string | null; "limit"?: number | null; "offset"?: number; };
  "rollback_api_v1_workflow_templates__tid__rollback_post": Record<string, never>;
  "rollback_role_api_v1_operations_roles__slug__rollback__version__post": Record<string, never>;
  "rollback_role_api_v1_roles__slug__rollback__version__post": Record<string, never>;
  "rsi_backfill_api_v1_rsi_roles__slug__backfill_post": { "limit"?: number; };
  "rsi_status_api_v1_rsi_roles__slug__status_get": Record<string, never>;
  "run_log_api_v1_runs__rid__log_get": Record<string, never>;
  "run_sandbox_api_v1_runs__rid__sandbox_get": Record<string, never>;
  "run_snapshot_api_v1_runs__rid__snapshot_get": Record<string, never>;
  "run_subagents_api_v1_runs__rid__subagents_get": { "status"?: string | null; "limit"?: number; };
  "run_timeline_api_v1_runs__rid__timeline_get": Record<string, never>;
  "run_visibility_api_v1_runs__rid__visibility_get": { "path"?: string | null; };
  "runtime_capabilities_api_v1_runtimes__rid__capabilities_get": Record<string, never>;
  "runtime_catalog_api_v1_runtimes__rid__catalog_get": Record<string, never>;
  "runtime_compatibility_api_v1_runtimes_compatibility_get": Record<string, never>;
  "sandbox_provision_api_v1_sandbox_provision_post": Record<string, never>;
  "sandbox_self_check_api_v1_sandbox_self_check_post": Record<string, never>;
  "sandbox_status_api_v1_sandbox_status_get": Record<string, never>;
  "save_clarification_draft_api_v1_tasks__tid__clarification_draft_put": Record<string, never>;
  "save_draft_api_v1_workflow_templates__tid__draft_put": Record<string, never>;
  "save_issue_tracker_api_v1_tooling_issue_tracker_put": Record<string, never>;
  "search_knowledge_api_v1_me_knowledge_search_get": { "q"?: string; "task_id"?: string | null; "scope"?: string; "kind"?: string | null; "tags"?: string | null; "repo"?: string | null; "repos"?: string | null; "module"?: string | null; "include_snapshots"?: boolean; "include_unclassified"?: boolean; "limit"?: number; "role"?: string | null; };
  "search_memory_api_v1_me_memory_search_get": { "q": string; };
  "session_reset_api_v1_runs__rid__session_reset_post": Record<string, never>;
  "set_default_runtime_api_v1_runtimes_default_put": Record<string, never>;
  "set_freeze_api_v1_control_freeze_post": Record<string, never>;
  "set_plan_seed_api_v1_tasks__task_id__plan_seed_post": Record<string, never>;
  "set_reviewers_api_v1_tasks__tid__reviewers_post": Record<string, never>;
  "set_role_rsi_api_v1_roles__slug__rsi_put": Record<string, never>;
  "set_workflow_weight_api_v1_tasks__tid__workflow_weight_post": Record<string, never>;
  "similar_lessons_api_v1_lessons__lid__similar_get": { "limit"?: number; };
  "skill_compat_api_v1_skills__sid__compat_get": Record<string, never>;
  "skill_versions_api_v1_skills__sid__versions_get": Record<string, never>;
  "skip_clarification_api_v1_tasks__tid__clarification_skip_post": Record<string, never>;
  "snapshot_gc_api_v1_roles__slug__versions_gc_post": Record<string, never>;
  "start_clarification_api_v1_tasks__tid__clarification_start_post": Record<string, never>;
  "start_run_api_v1_runs_post": Record<string, never>;
  "stop_cycles_api_v1_operations_cycles_stop_post": Record<string, never>;
  "stop_publishing_api_v1_operations_publishing_stop_post": Record<string, never>;
  "submit_cycle_split_plan_api_v1_workflows__wid__cycle_split_plans_post": Record<string, never>;
  "submit_finding_api_v1_tasks__tid__findings__fid__submit_post": Record<string, never>;
  "submit_job_route_api_v1_jobs_post": Record<string, never>;
  "submit_step_api_v1_workflows__wid__steps__sid__submit_post": Record<string, never>;
  "submit_task_api_v1_tasks__tid__submit_post": Record<string, never>;
  "submit_working_set_api_v1_slices__sid__working_set_post": Record<string, never>;
  "suite_status_api_v1_rsi_suite_status_get": Record<string, never>;
  "switch_version_api_v1_roles__slug__versions__version__switch_post": { "restore_charter"?: boolean; };
  "task_activities_api_v1_tasks__tid__activities_get": Record<string, never>;
  "task_bids_api_v1_tasks__tid__bids_get": Record<string, never>;
  "task_config_snapshot_api_v1_tasks__tid__config_snapshot_get": Record<string, never>;
  "task_diff_api_v1_tasks__tid__diff_get": Record<string, never>;
  "task_events_api_v1_tasks__tid__events_get": { "after_id"?: number; "limit"?: number; "kinds"?: string | null; "workflow_id"?: string | null; };
  "task_role_states_api_v1_tasks__tid__role_states_get": { "cycle_key"?: string | null; "slice_id"?: string | null; };
  "task_role_states_batch_api_v1_tasks_role_states_get": { "task_ids": string; };
  "task_status_summary_api_v1_tasks_status_summary_get": { "task_ids"?: string; };
  "task_timeline_api_v1_tasks__tid__timeline_get": { "limit"?: number; "cursor"?: string | null; "after_id"?: string | null; };
  "terminate_workflow_api_v1_operations_workflows__wid__terminate_post": Record<string, never>;
  "test_issue_tracker_api_v1_tooling_issue_tracker_test_post": Record<string, never>;
  "test_mcp_server_api_v1_mcp_servers__mid__test_post": Record<string, never>;
  "token_summary_api_v1_tokens_get": { "scope"?: string | null; "from"?: string | null; "to"?: string | null; "breakdown"?: "origin" | "status" | "role" | "stage" | "day" | null; "top_runs"?: number | null; "metrics"?: boolean; };
  "topic_repo_list_api_v1_knowledge_topic_repos_get": { "status"?: string; };
  "transition_api_v1_runtime_proposals__proposal_id__transition_post": Record<string, never>;
  "trigger_api_v1_rsi_roles__slug__trigger_get": Record<string, never>;
  "unarchive_task_api_v1_tasks__tid__unarchive_post": Record<string, never>;
  "unclaim_task_api_v1_tasks__tid__unclaim_post": Record<string, never>;
  "undo_supersede_api_v1_lessons__lid__undo_supersede_post": Record<string, never>;
  "update_budget_api_v1_budget_put": Record<string, never>;
  "update_draft_api_v1_board_drafts__did__patch": Record<string, never>;
  "update_feature_flag_api_v1_features__key__put": Record<string, never>;
  "update_feature_group_api_v1_features_put": Record<string, never>;
  "update_finding_api_v1_tasks__tid__findings__fid__patch": Record<string, never>;
  "update_lesson_api_v1_lessons__lid__put": Record<string, never>;
  "update_mcp_server_api_v1_mcp_servers__mid__put": Record<string, never>;
  "update_member_api_v1_workspaces__ws_id__members__role_slug__patch": Record<string, never>;
  "update_planning_feedback_status_api_v1_planning_feedback__anomaly_id__status_post": Record<string, never>;
  "update_reminder_api_v1_reminders__rid__put": Record<string, never>;
  "update_role_api_v1_roles__slug__put": Record<string, never>;
  "update_role_avatar_api_v1_roles__slug__avatar_put": Record<string, never>;
  "update_role_catalog_api_v1_roles__slug__catalog_put": Record<string, never>;
  "update_role_profile_api_v1_roles__slug__profile_put": Record<string, never>;
  "update_role_runtime_api_v1_roles__slug__runtime_put": Record<string, never>;
  "update_role_tools_api_v1_roles__slug__tools_put": Record<string, never>;
  "update_runtime_api_v1_runtimes__rid__put": Record<string, never>;
  "update_skill_api_v1_skills__sid__put": Record<string, never>;
  "update_task_deliverable_api_v1_tasks__tid__deliverables__did__patch": Record<string, never>;
  "update_task_knowledge_api_v1_tasks__tid__knowledge__kid__patch": Record<string, never>;
  "update_workspace_api_v1_workspaces__ws_id__patch": Record<string, never>;
  "update_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__patch": Record<string, never>;
  "validate_clarification_draft_api_v1_tasks__tid__clarification_draft_validate_post": Record<string, never>;
  "validate_draft_api_v1_board_drafts_validate_post": Record<string, never>;
  "validate_template_api_v1_workflow_templates__tid__validate_post": Record<string, never>;
  "verify_release_api_v1_workflows__wid__releases__release_id__verify_post": Record<string, never>;
  "version_diff_api_v1_roles__slug__versions__version__diff_get": Record<string, never>;
  "version_performance_api_v1_roles__slug__versions__version__performance_get": Record<string, never>;
  "versions_api_v1_workflow_templates__tid__versions_get": Record<string, never>;
  "versions_duplicates_api_v1_roles__slug__versions_duplicates_get": { "kind"?: string | null; };
  "versions_purge_api_v1_roles__slug__versions_purge_post": Record<string, never>;
  "versions_summary_api_v1_roles__slug__versions_summary_get": Record<string, never>;
  "withdraw_delegation_api_v1_tasks__tid__delegation_withdraw_post": Record<string, never>;
  "withdraw_finding_api_v1_tasks__tid__findings__fid__withdraw_post": Record<string, never>;
  "withdraw_task_mention_api_v1_tasks__tid__mentions__mention_id__withdraw_post": Record<string, never>;
  "workspace_diff_api_v1_workspaces__ws_id__diff_get": Record<string, never>;
  "workspace_tree_api_v1_workspaces__ws_id__tree_get": Record<string, never>;
  "write_instruction_api_v1_me_instruction_post": Record<string, never>;
  "write_note_api_v1_me_notes_post": Record<string, never>;
}

export const API_OPERATIONS = {
  "accept_clarification_questions_api_v1_tasks__tid__clarification_questions_accept_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/clarification/questions/accept",
    tags: ["tasks"],
    summary: "Accept Clarification Questions",
    idempotency: "non_idempotent",
  },
  "accept_covered_delegation_api_v1_tasks__tid__delegation_accept_covered_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/delegation/accept-covered",
    tags: ["tasks"],
    summary: "Accept Covered Delegation",
    idempotency: "non_idempotent",
  },
  "accept_delegation_api_v1_tasks__tid__delegation_accept_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/delegation/accept",
    tags: ["tasks"],
    summary: "Accept Delegation",
    idempotency: "non_idempotent",
  },
  "accept_suggested_repo_api_v1_tasks__tid__knowledge_repos__repo__accept_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/knowledge-repos/{repo}/accept",
    tags: ["tasks"],
    summary: "Accept Suggested Repo",
    idempotency: "non_idempotent",
  },
  "ack_human_todo_api_v1_human_todos__todo_id__ack_post": {
    method: "post",
    path: "/api/v1/human-todos/{todo_id}/ack",
    tags: ["human-todos"],
    summary: "Ack Human Todo",
    idempotency: "idempotent",
  },
  "ack_inbox_item_api_v1_inbox_ack_post": {
    method: "post",
    path: "/api/v1/inbox/ack",
    tags: ["inbox"],
    summary: "Ack Inbox Item",
    idempotency: "idempotent",
  },
  "act_on_quality_review_api_v1_tasks__tid__quality_reviews__rid__actions_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/quality-reviews/{rid}/actions",
    tags: ["tasks"],
    summary: "Act On Quality Review",
    idempotency: "non_idempotent",
  },
  "add_deps_api_v1_tasks__tid__deps_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/deps",
    tags: ["tasks"],
    summary: "Add Deps",
    idempotency: "non_idempotent",
  },
  "add_evidence_api_v1_runtime_proposals__proposal_id__evidence_post": {
    method: "post",
    path: "/api/v1/runtime-proposals/{proposal_id}/evidence",
    tags: ["runtime-proposals"],
    summary: "Add Evidence",
    idempotency: "non_idempotent",
  },
  "add_member_api_v1_workspaces__ws_id__members_post": {
    method: "post",
    path: "/api/v1/workspaces/{ws_id}/members",
    tags: ["workspaces"],
    summary: "Add Member",
    idempotency: "non_idempotent",
  },
  "add_participant_api_v1_workspaces__ws_id__participants_post": {
    method: "post",
    path: "/api/v1/workspaces/{ws_id}/participants",
    tags: ["workspaces"],
    summary: "Add Participant",
    idempotency: "non_idempotent",
  },
  "add_reminder_api_v1_reminders_post": {
    method: "post",
    path: "/api/v1/reminders",
    tags: ["reminders"],
    summary: "Add Reminder",
    idempotency: "non_idempotent",
  },
  "add_suite_item_api_v1_rsi_suite_items_post": {
    method: "post",
    path: "/api/v1/rsi/suite/items",
    tags: ["rsi"],
    summary: "Add Suite Item",
    idempotency: "non_idempotent",
  },
  "append_memory_api_v1_me_memory_post": {
    method: "post",
    path: "/api/v1/me/memory",
    tags: ["memory"],
    summary: "Append Memory",
    idempotency: "non_idempotent",
  },
  "apply_template_api_v1_tasks__task_id__workflow_from_template_post": {
    method: "post",
    path: "/api/v1/tasks/{task_id}/workflow/from-template",
    tags: ["workflow-templates"],
    summary: "Apply Template",
    idempotency: "non_idempotent",
  },
  "approve_action_api_v1_action_cards__cid__approve_post": {
    method: "post",
    path: "/api/v1/action-cards/{cid}/approve",
    tags: ["actions"],
    summary: "Approve Action",
    idempotency: "non_idempotent",
  },
  "approve_candidate_api_v1_rsi_candidates__candidate_id__approve_post": {
    method: "post",
    path: "/api/v1/rsi/candidates/{candidate_id}/approve",
    tags: ["rsi"],
    summary: "Approve Candidate",
    idempotency: "non_idempotent",
  },
  "approve_check_job_api_v1_check_jobs__job_id__approve_post": {
    method: "post",
    path: "/api/v1/check-jobs/{job_id}/approve",
    tags: ["check-jobs"],
    summary: "Approve Check Job",
    idempotency: "non_idempotent",
  },
  "approve_drafts_api_v1_board_drafts_approve_post": {
    method: "post",
    path: "/api/v1/board/drafts/approve",
    tags: ["board"],
    summary: "Approve Drafts",
    idempotency: "non_idempotent",
  },
  "approve_lesson_api_v1_lessons__lid__approve_post": {
    method: "post",
    path: "/api/v1/lessons/{lid}/approve",
    tags: ["memory"],
    summary: "Approve Lesson",
    idempotency: "non_idempotent",
  },
  "approve_poc_job_api_v1_poc_jobs__job_id__approve_post": {
    method: "post",
    path: "/api/v1/poc-jobs/{job_id}/approve",
    tags: ["poc-jobs"],
    summary: "Approve Poc Job",
    idempotency: "non_idempotent",
  },
  "approve_proposal_api_v1_proposals__pid__approve_post": {
    method: "post",
    path: "/api/v1/proposals/{pid}/approve",
    tags: ["memory"],
    summary: "Approve Proposal",
    idempotency: "non_idempotent",
  },
  "approve_task_knowledge_api_v1_tasks__tid__knowledge__kid__approve_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/knowledge/{kid}/approve",
    tags: ["tasks"],
    summary: "Approve Task Knowledge",
    idempotency: "non_idempotent",
  },
  "approve_workflow_revision_api_v1_workflows__wid__approve_post": {
    method: "post",
    path: "/api/v1/workflows/{wid}/approve",
    tags: ["workflow"],
    summary: "Approve Workflow Revision",
    idempotency: "non_idempotent",
  },
  "approve_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__approve_post": {
    method: "post",
    path: "/api/v1/workspaces/{ws_id}/knowledge/{kid}/approve",
    tags: ["workspaces"],
    summary: "Approve Workspace Knowledge",
    idempotency: "non_idempotent",
  },
  "archive_api_v1_workflow_templates__tid__archive_post": {
    method: "post",
    path: "/api/v1/workflow-templates/{tid}/archive",
    tags: ["workflow-templates"],
    summary: "Archive",
    idempotency: "non_idempotent",
  },
  "archive_completed_tasks_api_v1_tasks_archive_completed_post": {
    method: "post",
    path: "/api/v1/tasks/archive-completed",
    tags: ["tasks"],
    summary: "Archive Completed Tasks",
    idempotency: "non_idempotent",
  },
  "archive_lesson_api_v1_lessons__lid__archive_post": {
    method: "post",
    path: "/api/v1/lessons/{lid}/archive",
    tags: ["memory"],
    summary: "Archive Lesson",
    idempotency: "non_idempotent",
  },
  "archive_task_api_v1_tasks__tid__archive_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/archive",
    tags: ["tasks"],
    summary: "Archive Task",
    idempotency: "non_idempotent",
  },
  "assign_existing_roles_api_v1_tasks__tid__assign_existing_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/assign-existing",
    tags: ["tasks"],
    summary: "Assign Existing Roles",
    idempotency: "non_idempotent",
  },
  "assign_roles_api_v1_tasks__tid__assign_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/assign",
    tags: ["tasks"],
    summary: "Assign Roles",
    idempotency: "non_idempotent",
  },
  "auto_create_role_api_v1_roles_auto_post": {
    method: "post",
    path: "/api/v1/roles/auto",
    tags: ["roles"],
    summary: "Auto Create Role",
    idempotency: "non_idempotent",
  },
  "bind_context_slot_api_v1_context_slots_bind_post": {
    method: "post",
    path: "/api/v1/context-slots/bind",
    tags: ["context-slots"],
    summary: "Bind Context Slot",
    idempotency: "non_idempotent",
  },
  "bind_workflow_roles_api_v1_workflows__wid__bind_roles_post": {
    method: "post",
    path: "/api/v1/workflows/{wid}/bind-roles",
    tags: ["workflow"],
    summary: "Bind Workflow Roles",
    idempotency: "non_idempotent",
  },
  "bind_working_set_api_v1_slices__sid__working_set_binding_post": {
    method: "post",
    path: "/api/v1/slices/{sid}/working-set-binding",
    tags: ["workflow"],
    summary: "Bind Working Set",
    idempotency: "non_idempotent",
  },
  "cancel_check_job_api_v1_check_jobs__job_id__cancel_post": {
    method: "post",
    path: "/api/v1/check-jobs/{job_id}/cancel",
    tags: ["check-jobs"],
    summary: "Cancel Check Job",
    idempotency: "non_idempotent",
  },
  "cancel_poc_job_api_v1_poc_jobs__job_id__cancel_post": {
    method: "post",
    path: "/api/v1/poc-jobs/{job_id}/cancel",
    tags: ["poc-jobs"],
    summary: "Cancel Poc Job",
    idempotency: "non_idempotent",
  },
  "cancel_task_api_v1_tasks__tid__cancel_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/cancel",
    tags: ["tasks"],
    summary: "Cancel Task",
    idempotency: "non_idempotent",
  },
  "card_template_api_v1_knowledge_card_template_get": {
    method: "get",
    path: "/api/v1/knowledge/card/template",
    tags: ["knowledge-repos"],
    summary: "Card Template",
    idempotency: "idempotent",
  },
  "card_validate_api_v1_knowledge_card_validate_post": {
    method: "post",
    path: "/api/v1/knowledge/card/validate",
    tags: ["knowledge-repos"],
    summary: "Card Validate",
    idempotency: "non_idempotent",
  },
  "check_inbox_api_v1_me_inbox_get": {
    method: "get",
    path: "/api/v1/me/inbox",
    tags: ["agent-inbox"],
    summary: "Check Inbox",
    idempotency: "idempotent",
  },
  "claim_task_api_v1_tasks__tid__claim_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/claim",
    tags: ["tasks"],
    summary: "Claim Task",
    idempotency: "non_idempotent",
  },
  "clarification_versions_api_v1_tasks__tid__clarification_versions_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/clarification/versions",
    tags: ["tasks"],
    summary: "Clarification Versions",
    idempotency: "idempotent",
  },
  "clear_plan_seed_api_v1_tasks__task_id__plan_seed_delete": {
    method: "delete",
    path: "/api/v1/tasks/{task_id}/plan-seed",
    tags: ["workflow-templates"],
    summary: "Clear Plan Seed",
    idempotency: "idempotent",
  },
  "clear_workflow_weight_api_v1_tasks__tid__workflow_weight_delete": {
    method: "delete",
    path: "/api/v1/tasks/{tid}/workflow-weight",
    tags: ["workflow"],
    summary: "Clear Workflow Weight",
    idempotency: "idempotent",
  },
  "clone_role_api_v1_roles__slug__clone_post": {
    method: "post",
    path: "/api/v1/roles/{slug}/clone",
    tags: ["roles"],
    summary: "Clone Role",
    idempotency: "non_idempotent",
  },
  "comment_task_api_v1_tasks__tid__comment_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/comment",
    tags: ["tasks"],
    summary: "Comment Task",
    idempotency: "non_idempotent",
  },
  "commit_inbox_api_v1_me_inbox_commit_post": {
    method: "post",
    path: "/api/v1/me/inbox/commit",
    tags: ["agent-inbox"],
    summary: "Commit Inbox",
    idempotency: "non_idempotent",
  },
  "compact_memory_api_v1_me_memory_compact_post": {
    method: "post",
    path: "/api/v1/me/memory/compact",
    tags: ["memory"],
    summary: "Compact Memory",
    idempotency: "non_idempotent",
  },
  "complete_finding_board_api_v1_tasks__tid__findings_complete_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/findings/complete",
    tags: ["findings"],
    summary: "Complete Finding Board",
    idempotency: "non_idempotent",
  },
  "confirm_clarification_api_v1_tasks__tid__clarification_confirm_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/clarification/confirm",
    tags: ["tasks"],
    summary: "Confirm Clarification",
    idempotency: "idempotent",
  },
  "confirm_finding_api_v1_tasks__tid__findings__fid__confirm_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/findings/{fid}/confirm",
    tags: ["findings"],
    summary: "Confirm Finding",
    idempotency: "non_idempotent",
  },
  "confirm_finding_batch_api_v1_tasks__tid__findings_batch_confirm_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/findings/batch/confirm",
    tags: ["findings"],
    summary: "Confirm Finding Batch",
    idempotency: "non_idempotent",
  },
  "consume_delegation_request_api_v1_delegation_requests__rid__consume_post": {
    method: "post",
    path: "/api/v1/delegation-requests/{rid}/consume",
    tags: ["tasks"],
    summary: "Consume Delegation Request",
    idempotency: "non_idempotent",
  },
  "contest_finding_api_v1_tasks__tid__findings__fid__contest_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/findings/{fid}/contest",
    tags: ["findings"],
    summary: "Contest Finding",
    idempotency: "non_idempotent",
  },
  "context_fit_metrics_summary_api_v1_context_fit_metrics_get": {
    method: "get",
    path: "/api/v1/context-fit/metrics",
    tags: ["planning-feedback"],
    summary: "Context Fit Metrics Summary",
    idempotency: "idempotent",
  },
  "context_fit_replay_api_v1_context_fit_replay__run_id__get": {
    method: "get",
    path: "/api/v1/context-fit/replay/{run_id}",
    tags: ["planning-feedback"],
    summary: "Context Fit Replay",
    idempotency: "idempotent",
  },
  "context_manifest_api_v1_runs__rid__context_manifest_get": {
    method: "get",
    path: "/api/v1/runs/{rid}/context-manifest",
    tags: ["runs"],
    summary: "Context Manifest",
    idempotency: "idempotent",
  },
  "context_note_task_api_v1_tasks__tid__note_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/note",
    tags: ["tasks"],
    summary: "Context Note Task",
    idempotency: "non_idempotent",
  },
  "context_packet_api_v1_runs__rid__context_packet_get": {
    method: "get",
    path: "/api/v1/runs/{rid}/context-packet",
    tags: ["runs"],
    summary: "Context Packet",
    idempotency: "idempotent",
  },
  "control_tick_api_v1_control_tick_post": {
    method: "post",
    path: "/api/v1/control/tick",
    tags: ["governance"],
    summary: "Control Tick",
    idempotency: "non_idempotent",
  },
  "create_action_api_v1_action_cards_post": {
    method: "post",
    path: "/api/v1/action-cards",
    tags: ["actions"],
    summary: "Create Action",
    idempotency: "non_idempotent",
  },
  "create_check_job_api_v1_check_jobs_post": {
    method: "post",
    path: "/api/v1/check-jobs",
    tags: ["check-jobs"],
    summary: "Create Check Job",
    idempotency: "non_idempotent",
  },
  "create_delegation_request_api_v1_tasks__tid__delegation_requests_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/delegation-requests",
    tags: ["tasks"],
    summary: "Create Delegation Request",
    idempotency: "non_idempotent",
  },
  "create_dispatch_api_v1_tasks__tid__dispatches_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/dispatches",
    tags: ["tasks"],
    summary: "Create Dispatch",
    idempotency: "non_idempotent",
  },
  "create_draft_api_v1_board_drafts_post": {
    method: "post",
    path: "/api/v1/board/drafts",
    tags: ["board"],
    summary: "Create Draft",
    idempotency: "non_idempotent",
  },
  "create_evaluation_annotation_api_v1_evaluations__evaluation_id__annotations_post": {
    method: "post",
    path: "/api/v1/evaluations/{evaluation_id}/annotations",
    tags: ["evaluations"],
    summary: "Create Evaluation Annotation",
    idempotency: "non_idempotent",
  },
  "create_finding_api_v1_tasks__tid__findings_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/findings",
    tags: ["findings"],
    summary: "Create Finding",
    idempotency: "non_idempotent",
  },
  "create_mcp_server_api_v1_mcp_servers_post": {
    method: "post",
    path: "/api/v1/mcp/servers",
    tags: ["tooling"],
    summary: "Create Mcp Server",
    idempotency: "non_idempotent",
  },
  "create_poc_job_api_v1_poc_jobs_post": {
    method: "post",
    path: "/api/v1/poc-jobs",
    tags: ["poc-jobs"],
    summary: "Create Poc Job",
    idempotency: "non_idempotent",
  },
  "create_proposal_api_v1_proposals_post": {
    method: "post",
    path: "/api/v1/proposals",
    tags: ["memory"],
    summary: "Create Proposal",
    idempotency: "non_idempotent",
  },
  "create_proposal_api_v1_runtime_proposals_post": {
    method: "post",
    path: "/api/v1/runtime-proposals",
    tags: ["runtime-proposals"],
    summary: "Create Proposal",
    idempotency: "non_idempotent",
  },
  "create_quality_review_api_v1_tasks__tid__quality_reviews_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/quality-reviews",
    tags: ["tasks"],
    summary: "Create Quality Review",
    idempotency: "non_idempotent",
  },
  "create_role_api_v1_roles_post": {
    method: "post",
    path: "/api/v1/roles",
    tags: ["roles"],
    summary: "Create Role",
    idempotency: "non_idempotent",
  },
  "create_skill_api_v1_skills_post": {
    method: "post",
    path: "/api/v1/skills",
    tags: ["tooling"],
    summary: "Create Skill",
    idempotency: "non_idempotent",
  },
  "create_task_api_v1_tasks_post": {
    method: "post",
    path: "/api/v1/tasks",
    tags: ["tasks"],
    summary: "Create Task",
    idempotency: "non_idempotent",
  },
  "create_task_deliverable_api_v1_tasks__tid__deliverables_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/deliverables",
    tags: ["tasks"],
    summary: "Create Task Deliverable",
    idempotency: "non_idempotent",
  },
  "create_task_knowledge_api_v1_tasks__tid__knowledge_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/knowledge",
    tags: ["tasks"],
    summary: "Create Task Knowledge",
    idempotency: "non_idempotent",
  },
  "create_task_reply_api_v1_tasks__tid__replies_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/replies",
    tags: ["mentions"],
    summary: "Create Task Reply",
    idempotency: "non_idempotent",
  },
  "create_template_api_v1_workflow_templates_post": {
    method: "post",
    path: "/api/v1/workflow-templates",
    tags: ["workflow-templates"],
    summary: "Create Template",
    idempotency: "non_idempotent",
  },
  "create_workflow_revision_api_v1_workflows__wid__revisions_post": {
    method: "post",
    path: "/api/v1/workflows/{wid}/revisions",
    tags: ["workflow"],
    summary: "Create Workflow Revision",
    idempotency: "non_idempotent",
  },
  "create_workspace_api_v1_workspaces_post": {
    method: "post",
    path: "/api/v1/workspaces",
    tags: ["workspaces"],
    summary: "Create Workspace",
    idempotency: "non_idempotent",
  },
  "create_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_post": {
    method: "post",
    path: "/api/v1/workspaces/{ws_id}/knowledge",
    tags: ["workspaces"],
    summary: "Create Workspace Knowledge",
    idempotency: "non_idempotent",
  },
  "decide_context_slot_api_v1_context_slots_decision_post": {
    method: "post",
    path: "/api/v1/context-slots/decision",
    tags: ["context-slots"],
    summary: "Decide Context Slot",
    idempotency: "non_idempotent",
  },
  "decide_step_api_v1_workflows__wid__steps__sid__decide_post": {
    method: "post",
    path: "/api/v1/workflows/{wid}/steps/{sid}/decide",
    tags: ["workflow"],
    summary: "Decide Step",
    idempotency: "non_idempotent",
  },
  "decompose_api_v1_board_decompose_post": {
    method: "post",
    path: "/api/v1/board/decompose",
    tags: ["board"],
    summary: "Decompose",
    idempotency: "non_idempotent",
  },
  "dedupe_config_versions_api_v1_roles__slug__versions_dedupe_config_post": {
    method: "post",
    path: "/api/v1/roles/{slug}/versions/dedupe-config",
    tags: ["rsi"],
    summary: "Dedupe Config Versions",
    idempotency: "non_idempotent",
  },
  "delete_finding_api_v1_tasks__tid__findings__fid__delete": {
    method: "delete",
    path: "/api/v1/tasks/{tid}/findings/{fid}",
    tags: ["findings"],
    summary: "Delete Finding",
    idempotency: "idempotent",
  },
  "delete_knowledge_api_v1_me_knowledge__note_id__delete": {
    method: "delete",
    path: "/api/v1/me/knowledge/{note_id}",
    tags: ["memory"],
    summary: "Delete Knowledge",
    idempotency: "idempotent",
  },
  "delete_lesson_api_v1_lessons__lid__delete": {
    method: "delete",
    path: "/api/v1/lessons/{lid}",
    tags: ["memory"],
    summary: "Delete Lesson",
    idempotency: "idempotent",
  },
  "delete_mcp_server_api_v1_mcp_servers__mid__delete": {
    method: "delete",
    path: "/api/v1/mcp/servers/{mid}",
    tags: ["tooling"],
    summary: "Delete Mcp Server",
    idempotency: "idempotent",
  },
  "delete_reminder_api_v1_reminders__rid__delete": {
    method: "delete",
    path: "/api/v1/reminders/{rid}",
    tags: ["reminders"],
    summary: "Delete Reminder",
    idempotency: "idempotent",
  },
  "delete_role_api_v1_roles__slug__delete": {
    method: "delete",
    path: "/api/v1/roles/{slug}",
    tags: ["roles"],
    summary: "Delete Role",
    idempotency: "idempotent",
  },
  "delete_runtime_api_v1_runtimes__rid__delete": {
    method: "delete",
    path: "/api/v1/runtimes/{rid}",
    tags: ["runtimes"],
    summary: "Delete Runtime",
    idempotency: "idempotent",
  },
  "delete_skill_api_v1_skills__sid__delete": {
    method: "delete",
    path: "/api/v1/skills/{sid}",
    tags: ["tooling"],
    summary: "Delete Skill",
    idempotency: "idempotent",
  },
  "delete_task_api_v1_tasks__tid__delete": {
    method: "delete",
    path: "/api/v1/tasks/{tid}",
    tags: ["tasks"],
    summary: "Delete Task",
    idempotency: "idempotent",
  },
  "delete_task_deliverable_api_v1_tasks__tid__deliverables__did__delete": {
    method: "delete",
    path: "/api/v1/tasks/{tid}/deliverables/{did}",
    tags: ["tasks"],
    summary: "Delete Task Deliverable",
    idempotency: "idempotent",
  },
  "delete_task_knowledge_api_v1_tasks__tid__knowledge__kid__delete": {
    method: "delete",
    path: "/api/v1/tasks/{tid}/knowledge/{kid}",
    tags: ["tasks"],
    summary: "Delete Task Knowledge",
    idempotency: "idempotent",
  },
  "delete_template_api_v1_workflow_templates__tid__delete": {
    method: "delete",
    path: "/api/v1/workflow-templates/{tid}",
    tags: ["workflow-templates"],
    summary: "Delete Template",
    idempotency: "idempotent",
  },
  "delete_workspace_api_v1_workspaces__ws_id__delete": {
    method: "delete",
    path: "/api/v1/workspaces/{ws_id}",
    tags: ["workspaces"],
    summary: "Delete Workspace",
    idempotency: "idempotent",
  },
  "delete_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__delete": {
    method: "delete",
    path: "/api/v1/workspaces/{ws_id}/knowledge/{kid}",
    tags: ["workspaces"],
    summary: "Delete Workspace Knowledge",
    idempotency: "idempotent",
  },
  "discover_runtimes_api_v1_runtimes_discover_post": {
    method: "post",
    path: "/api/v1/runtimes/discover",
    tags: ["runtimes"],
    summary: "Discover Runtimes",
    idempotency: "non_idempotent",
  },
  "dismiss_human_todo_api_v1_human_todos__todo_id__dismiss_post": {
    method: "post",
    path: "/api/v1/human-todos/{todo_id}/dismiss",
    tags: ["human-todos"],
    summary: "Dismiss Human Todo",
    idempotency: "non_idempotent",
  },
  "dismiss_suggested_repo_api_v1_tasks__tid__knowledge_repos__repo__dismiss_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/knowledge-repos/{repo}/dismiss",
    tags: ["tasks"],
    summary: "Dismiss Suggested Repo",
    idempotency: "non_idempotent",
  },
  "dispatch_task_api_v1_tasks__tid__dispatch_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/dispatch",
    tags: ["tasks"],
    summary: "Dispatch Task",
    idempotency: "non_idempotent",
  },
  "download_check_job_artifact_api_v1_check_jobs__job_id__artifacts__rel_path__get": {
    method: "get",
    path: "/api/v1/check-jobs/{job_id}/artifacts/{rel_path}",
    tags: ["check-jobs"],
    summary: "Download Check Job Artifact",
    idempotency: "idempotent",
  },
  "download_deliverable_archive_api_v1_tasks__tid__deliverables__did__archive_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/deliverables/{did}/archive",
    tags: ["tasks"],
    summary: "Download Deliverable Archive",
    idempotency: "idempotent",
  },
  "download_poc_job_artifact_api_v1_poc_jobs__job_id__artifacts__rel_path__get": {
    method: "get",
    path: "/api/v1/poc-jobs/{job_id}/artifacts/{rel_path}",
    tags: ["poc-jobs"],
    summary: "Download Poc Job Artifact",
    idempotency: "idempotent",
  },
  "download_replay_log_api_v1_tasks__tid__replay_log_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/replay/log",
    tags: ["workflow"],
    summary: "Download Replay Log",
    idempotency: "idempotent",
  },
  "draft_participants_api_v1_board_drafts__did__participants_get": {
    method: "get",
    path: "/api/v1/board/drafts/{did}/participants",
    tags: ["board"],
    summary: "Draft Participants",
    idempotency: "idempotent",
  },
  "duplicate_api_v1_workflow_templates__tid__duplicate_post": {
    method: "post",
    path: "/api/v1/workflow-templates/{tid}/duplicate",
    tags: ["workflow-templates"],
    summary: "Duplicate",
    idempotency: "non_idempotent",
  },
  "edit_clarification_brief_api_v1_tasks__tid__clarification_brief_put": {
    method: "put",
    path: "/api/v1/tasks/{tid}/clarification/brief",
    tags: ["tasks"],
    summary: "Edit Clarification Brief",
    idempotency: "idempotent",
  },
  "edit_task_mention_api_v1_tasks__tid__mentions__mention_id__patch": {
    method: "patch",
    path: "/api/v1/tasks/{tid}/mentions/{mention_id}",
    tags: ["tasks"],
    summary: "Edit Task Mention",
    idempotency: "non_idempotent",
  },
  "effective_config_api_v1_roles__slug__effective_config_get": {
    method: "get",
    path: "/api/v1/roles/{slug}/effective-config",
    tags: ["roles"],
    summary: "Effective Config",
    idempotency: "idempotent",
  },
  "enqueue_evaluation_api_v1_rsi_roles__slug__evaluations_post": {
    method: "post",
    path: "/api/v1/rsi/roles/{slug}/evaluations",
    tags: ["rsi"],
    summary: "Enqueue Evaluation",
    idempotency: "non_idempotent",
  },
  "ensure_baseline_api_v1_roles__slug__versions_baseline_post": {
    method: "post",
    path: "/api/v1/roles/{slug}/versions/baseline",
    tags: ["rsi"],
    summary: "Ensure Baseline",
    idempotency: "non_idempotent",
  },
  "ensure_onboarding_role_api_v1_roles_onboarding_ensure_post": {
    method: "post",
    path: "/api/v1/roles/onboarding/ensure",
    tags: ["roles"],
    summary: "Ensure Onboarding Role",
    idempotency: "idempotent",
  },
  "escalate_step_api_v1_workflows__wid__steps__sid__escalate_post": {
    method: "post",
    path: "/api/v1/workflows/{wid}/steps/{sid}/escalate",
    tags: ["workflow"],
    summary: "Escalate Step",
    idempotency: "non_idempotent",
  },
  "estimate_tools_api_v1_tools_estimate_post": {
    method: "post",
    path: "/api/v1/tools/estimate",
    tags: ["roles"],
    summary: "Estimate Tools",
    idempotency: "non_idempotent",
  },
  "event_log_api_v1_event_log_get": {
    method: "get",
    path: "/api/v1/event-log",
    tags: ["event-log"],
    summary: "Event Log",
    idempotency: "idempotent",
  },
  "events_api_v1_events_get": {
    method: "get",
    path: "/api/v1/events",
    tags: ["events"],
    summary: "Events",
    idempotency: "idempotent",
  },
  "events_stats_api_v1_events_stats_get": {
    method: "get",
    path: "/api/v1/events/stats",
    tags: ["events"],
    summary: "Events Stats",
    idempotency: "idempotent",
  },
  "expand_role_api_v1_roles_expand_post": {
    method: "post",
    path: "/api/v1/roles/expand",
    tags: ["roles"],
    summary: "Expand Role",
    idempotency: "non_idempotent",
  },
  "explain_task_knowledge_api_v1_tasks__tid__knowledge_explain_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/knowledge/explain",
    tags: ["tasks"],
    summary: "Explain Task Knowledge",
    idempotency: "idempotent",
  },
  "export_api_v1_runtime_proposals__proposal_id__export_post": {
    method: "post",
    path: "/api/v1/runtime-proposals/{proposal_id}/export",
    tags: ["runtime-proposals"],
    summary: "Export",
    idempotency: "non_idempotent",
  },
  "export_version_api_v1_roles__slug__versions__version__export_get": {
    method: "get",
    path: "/api/v1/roles/{slug}/versions/{version}/export",
    tags: ["rsi"],
    summary: "Export Version",
    idempotency: "idempotent",
  },
  "external_submit_finding_api_v1_tasks__tid__findings__fid__external_submit_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/findings/{fid}/external-submit",
    tags: ["findings"],
    summary: "External Submit Finding",
    idempotency: "non_idempotent",
  },
  "external_submit_findings_api_v1_tasks__tid__findings_external_submit_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/findings/external-submit",
    tags: ["findings"],
    summary: "External Submit Findings",
    idempotency: "non_idempotent",
  },
  "false_positive_finding_api_v1_tasks__tid__findings__fid__false_positive_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/findings/{fid}/false-positive",
    tags: ["findings"],
    summary: "False Positive Finding",
    idempotency: "non_idempotent",
  },
  "fill_lesson_api_v1_lessons__lid__fill_post": {
    method: "post",
    path: "/api/v1/lessons/{lid}/fill",
    tags: ["memory"],
    summary: "Fill Lesson",
    idempotency: "non_idempotent",
  },
  "fill_role_knowledge_api_v1_me_knowledge__note_id__fill_post": {
    method: "post",
    path: "/api/v1/me/knowledge/{note_id}/fill",
    tags: ["memory"],
    summary: "Fill Role Knowledge",
    idempotency: "non_idempotent",
  },
  "finding_schema_api_v1_tasks__tid__findings_schema_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/findings/schema",
    tags: ["findings"],
    summary: "Finding Schema",
    idempotency: "idempotent",
  },
  "finding_summary_api_v1_tasks__tid__findings_summary_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/findings/summary",
    tags: ["findings"],
    summary: "Finding Summary",
    idempotency: "idempotent",
  },
  "fire_now_api_v1_reminders__rid__fire_now_post": {
    method: "post",
    path: "/api/v1/reminders/{rid}/fire-now",
    tags: ["reminders"],
    summary: "Fire Now",
    idempotency: "non_idempotent",
  },
  "freeze_all_api_v1_control_freeze_all_post": {
    method: "post",
    path: "/api/v1/control/freeze-all",
    tags: ["governance"],
    summary: "Freeze All",
    idempotency: "non_idempotent",
  },
  "freeze_suite_api_v1_rsi_suite_freeze_post": {
    method: "post",
    path: "/api/v1/rsi/suite/freeze",
    tags: ["rsi"],
    summary: "Freeze Suite",
    idempotency: "non_idempotent",
  },
  "full_reset_api_v1_runs__rid__full_reset_post": {
    method: "post",
    path: "/api/v1/runs/{rid}/full-reset",
    tags: ["runs"],
    summary: "Full Reset",
    idempotency: "non_idempotent",
  },
  "generate_role_api_v1_roles__slug__generate_post": {
    method: "post",
    path: "/api/v1/roles/{slug}/generate",
    tags: ["roles"],
    summary: "Generate Role",
    idempotency: "non_idempotent",
  },
  "get_budget_api_v1_budget_get": {
    method: "get",
    path: "/api/v1/budget",
    tags: ["governance"],
    summary: "Get Budget",
    idempotency: "idempotent",
  },
  "get_check_job_api_v1_check_jobs__job_id__get": {
    method: "get",
    path: "/api/v1/check-jobs/{job_id}",
    tags: ["check-jobs"],
    summary: "Get Check Job",
    idempotency: "idempotent",
  },
  "get_check_job_evidence_api_v1_check_jobs__job_id__evidence_get": {
    method: "get",
    path: "/api/v1/check-jobs/{job_id}/evidence",
    tags: ["check-jobs"],
    summary: "Get Check Job Evidence",
    idempotency: "idempotent",
  },
  "get_check_job_log_api_v1_check_jobs__job_id__log_get": {
    method: "get",
    path: "/api/v1/check-jobs/{job_id}/log",
    tags: ["check-jobs"],
    summary: "Get Check Job Log",
    idempotency: "idempotent",
  },
  "get_check_job_result_api_v1_check_jobs__job_id__result_get": {
    method: "get",
    path: "/api/v1/check-jobs/{job_id}/result",
    tags: ["check-jobs"],
    summary: "Get Check Job Result",
    idempotency: "idempotent",
  },
  "get_check_ledger_api_v1_workflows__wid__check_ledger_get": {
    method: "get",
    path: "/api/v1/workflows/{wid}/check-ledger",
    tags: ["workflow"],
    summary: "Get Check Ledger",
    idempotency: "idempotent",
  },
  "get_check_ledger_rows_api_v1_workflows__wid__check_ledger_rows_get": {
    method: "get",
    path: "/api/v1/workflows/{wid}/check-ledger/rows",
    tags: ["workflow"],
    summary: "Get Check Ledger Rows",
    idempotency: "idempotent",
  },
  "get_clarification_api_v1_tasks__tid__clarification_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/clarification",
    tags: ["tasks"],
    summary: "Get Clarification",
    idempotency: "idempotent",
  },
  "get_clarification_ledger_api_v1_tasks__tid__clarification_ledger_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/clarification/ledger",
    tags: ["tasks"],
    summary: "Get Clarification Ledger",
    idempotency: "idempotent",
  },
  "get_cycle_slices_api_v1_workflows__wid__cycles__cid__slices_get": {
    method: "get",
    path: "/api/v1/workflows/{wid}/cycles/{cid}/slices",
    tags: ["workflow"],
    summary: "Get Cycle Slices",
    idempotency: "idempotent",
  },
  "get_cycle_split_plan_api_v1_cycle_split_plans__plan_id__get": {
    method: "get",
    path: "/api/v1/cycle-split-plans/{plan_id}",
    tags: ["workflow"],
    summary: "Get Cycle Split Plan",
    idempotency: "idempotent",
  },
  "get_default_runtime_api_v1_runtimes_default_get": {
    method: "get",
    path: "/api/v1/runtimes/default",
    tags: ["runtimes"],
    summary: "Get Default Runtime",
    idempotency: "idempotent",
  },
  "get_deliverable_completeness_api_v1_tasks__tid__deliverables_completeness_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/deliverables/completeness",
    tags: ["tasks"],
    summary: "Get Deliverable Completeness",
    idempotency: "idempotent",
  },
  "get_diagnostics_api_v1_system_diagnostics_get": {
    method: "get",
    path: "/api/v1/system/diagnostics",
    tags: ["system"],
    summary: "Get Diagnostics",
    idempotency: "idempotent",
  },
  "get_dispatch_decision_api_v1_control_dispatch_decision_get": {
    method: "get",
    path: "/api/v1/control/dispatch-decision",
    tags: ["governance"],
    summary: "Get Dispatch Decision",
    idempotency: "idempotent",
  },
  "get_dispatch_plan_api_v1_workflows__wid__dispatch_plan_get": {
    method: "get",
    path: "/api/v1/workflows/{wid}/dispatch-plan",
    tags: ["workflow"],
    summary: "Get Dispatch Plan",
    idempotency: "idempotent",
  },
  "get_dispatch_plan_api_v1_workflows__wid__explain_get": {
    method: "get",
    path: "/api/v1/workflows/{wid}/explain",
    tags: ["workflow"],
    summary: "Get Dispatch Plan",
    idempotency: "idempotent",
  },
  "get_dossier_api_v1_workflows__wid__dossier_get": {
    method: "get",
    path: "/api/v1/workflows/{wid}/dossier",
    tags: ["workflow"],
    summary: "Get Dossier",
    idempotency: "idempotent",
  },
  "get_draft_api_v1_board_drafts__did__get": {
    method: "get",
    path: "/api/v1/board/drafts/{did}",
    tags: ["board"],
    summary: "Get Draft",
    idempotency: "idempotent",
  },
  "get_entry_materials_api_v1_slices__sid__entry_materials_get": {
    method: "get",
    path: "/api/v1/slices/{sid}/entry-materials",
    tags: ["workflow"],
    summary: "Get Entry Materials",
    idempotency: "idempotent",
  },
  "get_evaluation_api_v1_rsi_evaluations__run_id__get": {
    method: "get",
    path: "/api/v1/rsi/evaluations/{run_id}",
    tags: ["rsi"],
    summary: "Get Evaluation",
    idempotency: "idempotent",
  },
  "get_evidence_api_v1_workflows__wid__evidence_get": {
    method: "get",
    path: "/api/v1/workflows/{wid}/evidence",
    tags: ["evidence-release"],
    summary: "Get Evidence",
    idempotency: "idempotent",
  },
  "get_execution_cycles_api_v1_workflows__wid__cycles_get": {
    method: "get",
    path: "/api/v1/workflows/{wid}/cycles",
    tags: ["workflow"],
    summary: "Get Execution Cycles",
    idempotency: "idempotent",
  },
  "get_execution_slices_api_v1_workflows__wid__execution_slices_get": {
    method: "get",
    path: "/api/v1/workflows/{wid}/execution-slices",
    tags: ["workflow"],
    summary: "Get Execution Slices",
    idempotency: "idempotent",
  },
  "get_finding_api_v1_tasks__tid__findings__fid__get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/findings/{fid}",
    tags: ["findings"],
    summary: "Get Finding",
    idempotency: "idempotent",
  },
  "get_finding_artifacts_api_v1_tasks__tid__findings__fid__artifacts_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/findings/{fid}/artifacts",
    tags: ["findings"],
    summary: "Get Finding Artifacts",
    idempotency: "idempotent",
  },
  "get_freeze_api_v1_control_freeze_get": {
    method: "get",
    path: "/api/v1/control/freeze",
    tags: ["governance"],
    summary: "Get Freeze",
    idempotency: "idempotent",
  },
  "get_graph_api_v1_workflows__wid__graph_get": {
    method: "get",
    path: "/api/v1/workflows/{wid}/graph",
    tags: ["workflow"],
    summary: "Get Graph",
    idempotency: "idempotent",
  },
  "get_hitl_metrics_api_v1_hitl_metrics_get": {
    method: "get",
    path: "/api/v1/hitl/metrics",
    tags: ["governance"],
    summary: "Get Hitl Metrics",
    idempotency: "idempotent",
  },
  "get_human_todo_api_v1_human_todos__todo_id__get": {
    method: "get",
    path: "/api/v1/human-todos/{todo_id}",
    tags: ["human-todos"],
    summary: "Get Human Todo",
    idempotency: "idempotent",
  },
  "get_inbox_api_v1_inbox_get": {
    method: "get",
    path: "/api/v1/inbox",
    tags: ["inbox"],
    summary: "Get Inbox",
    idempotency: "idempotent",
  },
  "get_invariants_api_v1_system_invariants_get": {
    method: "get",
    path: "/api/v1/system/invariants",
    tags: ["system"],
    summary: "Get Invariants",
    idempotency: "idempotent",
  },
  "get_issue_tracker_api_v1_tooling_issue_tracker_get": {
    method: "get",
    path: "/api/v1/tooling/issue-tracker",
    tags: ["tooling"],
    summary: "Get Issue Tracker",
    idempotency: "idempotent",
  },
  "get_job_api_v1_jobs__job_id__get": {
    method: "get",
    path: "/api/v1/jobs/{job_id}",
    tags: ["jobs"],
    summary: "Get Job",
    idempotency: "idempotent",
  },
  "get_knowledge_api_v1_me_knowledge__note_id__get": {
    method: "get",
    path: "/api/v1/me/knowledge/{note_id}",
    tags: ["memory"],
    summary: "Get Knowledge",
    idempotency: "idempotent",
  },
  "get_lesson_api_v1_lessons__lid__get": {
    method: "get",
    path: "/api/v1/lessons/{lid}",
    tags: ["memory"],
    summary: "Get Lesson",
    idempotency: "idempotent",
  },
  "get_markdown_api_v1_runtime_proposals__proposal_id__markdown_get": {
    method: "get",
    path: "/api/v1/runtime-proposals/{proposal_id}/markdown",
    tags: ["runtime-proposals"],
    summary: "Get Markdown",
    idempotency: "idempotent",
  },
  "get_mcp_server_api_v1_mcp_servers__mid__get": {
    method: "get",
    path: "/api/v1/mcp/servers/{mid}",
    tags: ["tooling"],
    summary: "Get Mcp Server",
    idempotency: "idempotent",
  },
  "get_me_api_v1_me_get": {
    method: "get",
    path: "/api/v1/me",
    tags: ["memory"],
    summary: "Get Me",
    idempotency: "idempotent",
  },
  "get_meta_api_v1_system_meta_get": {
    method: "get",
    path: "/api/v1/system/meta",
    tags: ["system"],
    summary: "Get Meta",
    idempotency: "idempotent",
  },
  "get_metrics_api_v1_system_metrics_get": {
    method: "get",
    path: "/api/v1/system/metrics",
    tags: ["system"],
    summary: "Get Metrics",
    idempotency: "idempotent",
  },
  "get_metrics_api_v1_workflows__wid__metrics_get": {
    method: "get",
    path: "/api/v1/workflows/{wid}/metrics",
    tags: ["workflow"],
    summary: "Get Metrics",
    idempotency: "idempotent",
  },
  "get_operations_status_api_v1_operations_status_get": {
    method: "get",
    path: "/api/v1/operations/status",
    tags: ["operations"],
    summary: "Get Operations Status",
    idempotency: "idempotent",
  },
  "get_packet_api_v1_workflows__wid__steps__sid__packet_get": {
    method: "get",
    path: "/api/v1/workflows/{wid}/steps/{sid}/packet",
    tags: ["workflow"],
    summary: "Get Packet",
    idempotency: "idempotent",
  },
  "get_poc_job_api_v1_poc_jobs__job_id__get": {
    method: "get",
    path: "/api/v1/poc-jobs/{job_id}",
    tags: ["poc-jobs"],
    summary: "Get Poc Job",
    idempotency: "idempotent",
  },
  "get_poc_job_evidence_api_v1_poc_jobs__job_id__evidence_get": {
    method: "get",
    path: "/api/v1/poc-jobs/{job_id}/evidence",
    tags: ["poc-jobs"],
    summary: "Get Poc Job Evidence",
    idempotency: "idempotent",
  },
  "get_poc_job_log_api_v1_poc_jobs__job_id__log_get": {
    method: "get",
    path: "/api/v1/poc-jobs/{job_id}/log",
    tags: ["poc-jobs"],
    summary: "Get Poc Job Log",
    idempotency: "idempotent",
  },
  "get_principles_api_v1_me_memory_principles_get": {
    method: "get",
    path: "/api/v1/me/memory/principles",
    tags: ["memory"],
    summary: "Get Principles",
    idempotency: "idempotent",
  },
  "get_proposal_api_v1_runtime_proposals__proposal_id__get": {
    method: "get",
    path: "/api/v1/runtime-proposals/{proposal_id}",
    tags: ["runtime-proposals"],
    summary: "Get Proposal",
    idempotency: "idempotent",
  },
  "get_reconcile_api_v1_system_reconcile_get": {
    method: "get",
    path: "/api/v1/system/reconcile",
    tags: ["system"],
    summary: "Get Reconcile",
    idempotency: "idempotent",
  },
  "get_release_api_v1_workflows__wid__releases__release_id__get": {
    method: "get",
    path: "/api/v1/workflows/{wid}/releases/{release_id}",
    tags: ["evidence-release"],
    summary: "Get Release",
    idempotency: "idempotent",
  },
  "get_rework_packets_api_v1_workflows__wid__rework_packets_get": {
    method: "get",
    path: "/api/v1/workflows/{wid}/rework-packets",
    tags: ["workflow"],
    summary: "Get Rework Packets",
    idempotency: "idempotent",
  },
  "get_role_api_v1_roles__slug__get": {
    method: "get",
    path: "/api/v1/roles/{slug}",
    tags: ["roles"],
    summary: "Get Role",
    idempotency: "idempotent",
  },
  "get_run_api_v1_runs__rid__get": {
    method: "get",
    path: "/api/v1/runs/{rid}",
    tags: ["runs"],
    summary: "Get Run",
    idempotency: "idempotent",
  },
  "get_runtime_api_v1_runtimes__rid__get": {
    method: "get",
    path: "/api/v1/runtimes/{rid}",
    tags: ["runtimes"],
    summary: "Get Runtime",
    idempotency: "idempotent",
  },
  "get_runtime_definition_api_v1_runtimes__rid__definition_get": {
    method: "get",
    path: "/api/v1/runtimes/{rid}/definition",
    tags: ["runtimes"],
    summary: "Get Runtime Definition",
    idempotency: "idempotent",
  },
  "get_skill_api_v1_skills__sid__get": {
    method: "get",
    path: "/api/v1/skills/{sid}",
    tags: ["tooling"],
    summary: "Get Skill",
    idempotency: "idempotent",
  },
  "get_slices_api_v1_workflows__wid__slices_get": {
    method: "get",
    path: "/api/v1/workflows/{wid}/slices",
    tags: ["workflow"],
    summary: "Get Slices",
    idempotency: "idempotent",
  },
  "get_split_plan_context_api_v1_workflows__wid__split_plan_context_get": {
    method: "get",
    path: "/api/v1/workflows/{wid}/split-plan-context",
    tags: ["workflow"],
    summary: "Get Split Plan Context",
    idempotency: "idempotent",
  },
  "get_task_api_v1_tasks__tid__get": {
    method: "get",
    path: "/api/v1/tasks/{tid}",
    tags: ["tasks"],
    summary: "Get Task",
    idempotency: "idempotent",
  },
  "get_task_deliverable_file_api_v1_tasks__tid__deliverables__did__file_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/deliverables/{did}/file",
    tags: ["tasks"],
    summary: "Get Task Deliverable File",
    idempotency: "idempotent",
  },
  "get_task_deliverables_api_v1_tasks__tid__deliverables_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/deliverables",
    tags: ["tasks"],
    summary: "Get Task Deliverables",
    idempotency: "idempotent",
  },
  "get_task_dossier_api_v1_tasks__tid__dossier_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/dossier",
    tags: ["workflow"],
    summary: "Get Task Dossier",
    idempotency: "idempotent",
  },
  "get_task_evaluations_api_v1_tasks__tid__evaluations_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/evaluations",
    tags: ["tasks"],
    summary: "Get Task Evaluations",
    idempotency: "idempotent",
  },
  "get_task_knowledge_repos_api_v1_tasks__tid__knowledge_repos_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/knowledge-repos",
    tags: ["tasks"],
    summary: "Get Task Knowledge Repos",
    idempotency: "idempotent",
  },
  "get_task_workflow_api_v1_tasks__tid__workflow_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/workflow",
    tags: ["workflow"],
    summary: "Get Task Workflow",
    idempotency: "idempotent",
  },
  "get_task_workflow_summary_api_v1_tasks__tid__workflow_summary_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/workflow/summary",
    tags: ["workflow"],
    summary: "Get Task Workflow Summary",
    idempotency: "idempotent",
  },
  "get_template_api_v1_workflow_templates__tid__get": {
    method: "get",
    path: "/api/v1/workflow-templates/{tid}",
    tags: ["workflow-templates"],
    summary: "Get Template",
    idempotency: "idempotent",
  },
  "get_version_api_v1_workflow_templates__tid__versions__version__get": {
    method: "get",
    path: "/api/v1/workflow-templates/{tid}/versions/{version}",
    tags: ["workflow-templates"],
    summary: "Get Version",
    idempotency: "idempotent",
  },
  "get_workflow_api_v1_workflows__wid__get": {
    method: "get",
    path: "/api/v1/workflows/{wid}",
    tags: ["workflow"],
    summary: "Get Workflow",
    idempotency: "idempotent",
  },
  "get_workflow_contract_api_v1_workflows__wid__contract_get": {
    method: "get",
    path: "/api/v1/workflows/{wid}/contract",
    tags: ["workflow"],
    summary: "Get Workflow Contract",
    idempotency: "idempotent",
  },
  "get_workflow_summary_api_v1_workflows__wid__summary_get": {
    method: "get",
    path: "/api/v1/workflows/{wid}/summary",
    tags: ["workflow"],
    summary: "Get Workflow Summary",
    idempotency: "idempotent",
  },
  "get_workflow_weight_api_v1_tasks__tid__workflow_weight_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/workflow-weight",
    tags: ["workflow"],
    summary: "Get Workflow Weight",
    idempotency: "idempotent",
  },
  "get_working_set_api_v1_roles__slug__working_set_get": {
    method: "get",
    path: "/api/v1/roles/{slug}/working-set",
    tags: ["rsi"],
    summary: "Get Working Set",
    idempotency: "idempotent",
  },
  "get_workspace_api_v1_workspaces__ws_id__get": {
    method: "get",
    path: "/api/v1/workspaces/{ws_id}",
    tags: ["workspaces"],
    summary: "Get Workspace",
    idempotency: "idempotent",
  },
  "harvest_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_harvest_post": {
    method: "post",
    path: "/api/v1/workspaces/{ws_id}/knowledge/harvest",
    tags: ["workspaces"],
    summary: "Harvest Workspace Knowledge",
    idempotency: "non_idempotent",
  },
  "health_runtime_api_v1_runtimes__rid__health_post": {
    method: "post",
    path: "/api/v1/runtimes/{rid}/health",
    tags: ["runtimes"],
    summary: "Health Runtime",
    idempotency: "non_idempotent",
  },
  "heartbeat_task_api_v1_tasks__tid__heartbeat_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/heartbeat",
    tags: ["tasks"],
    summary: "Heartbeat Task",
    idempotency: "non_idempotent",
  },
  "import_mcp_api_v1_tooling_import_mcp_post": {
    method: "post",
    path: "/api/v1/tooling/import/mcp",
    tags: ["tooling"],
    summary: "Import Mcp",
    idempotency: "non_idempotent",
  },
  "import_preview_api_v1_roles_import_preview_post": {
    method: "post",
    path: "/api/v1/roles/import/preview",
    tags: ["rsi"],
    summary: "Import Preview",
    idempotency: "non_idempotent",
  },
  "import_role_api_v1_roles_import_post": {
    method: "post",
    path: "/api/v1/roles/import",
    tags: ["rsi"],
    summary: "Import Role",
    idempotency: "non_idempotent",
  },
  "import_skills_api_v1_tooling_import_skills_post": {
    method: "post",
    path: "/api/v1/tooling/import/skills",
    tags: ["tooling"],
    summary: "Import Skills",
    idempotency: "non_idempotent",
  },
  "import_sources_api_v1_workflow_templates_import_sources_get": {
    method: "get",
    path: "/api/v1/workflow-templates/import-sources",
    tags: ["workflow-templates"],
    summary: "Import Sources",
    idempotency: "idempotent",
  },
  "import_template_api_v1_workflow_templates_import_post": {
    method: "post",
    path: "/api/v1/workflow-templates/import",
    tags: ["workflow-templates"],
    summary: "Import Template",
    idempotency: "non_idempotent",
  },
  "import_workspace_brief_api_v1_tasks__tid__clarification_import_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/clarification/import",
    tags: ["tasks"],
    summary: "Import Workspace Brief",
    idempotency: "non_idempotent",
  },
  "instantiate_cycle_slices_api_v1_cycle_split_plans__plan_id__instantiate_post": {
    method: "post",
    path: "/api/v1/cycle-split-plans/{plan_id}/instantiate",
    tags: ["workflow"],
    summary: "Instantiate Cycle Slices",
    idempotency: "non_idempotent",
  },
  "knowledge_index_api_v1_me_knowledge_index_get": {
    method: "get",
    path: "/api/v1/me/knowledge/index",
    tags: ["memory"],
    summary: "Knowledge Index",
    idempotency: "idempotent",
  },
  "knowledge_library_stats_api_v1_knowledge_stats_get": {
    method: "get",
    path: "/api/v1/knowledge/stats",
    tags: ["knowledge-repos"],
    summary: "Knowledge Library Stats",
    idempotency: "idempotent",
  },
  "knowledge_quality_summary_api_v1_knowledge_quality_summary_get": {
    method: "get",
    path: "/api/v1/knowledge/quality/summary",
    tags: ["knowledge-repos"],
    summary: "Knowledge Quality Summary",
    idempotency: "idempotent",
  },
  "knowledge_review_candidates_api_v1_knowledge_review_candidates_get": {
    method: "get",
    path: "/api/v1/knowledge/review-candidates",
    tags: ["knowledge-repos"],
    summary: "Knowledge Review Candidates",
    idempotency: "idempotent",
  },
  "lesson_consolidation_apply_api_v1_lessons_consolidation_apply_post": {
    method: "post",
    path: "/api/v1/lessons/consolidation/apply",
    tags: ["memory"],
    summary: "Lesson Consolidation Apply",
    idempotency: "non_idempotent",
  },
  "lesson_consolidation_dry_run_api_v1_lessons_consolidation_dry_run_get": {
    method: "get",
    path: "/api/v1/lessons/consolidation/dry-run",
    tags: ["memory"],
    summary: "Lesson Consolidation Dry Run",
    idempotency: "idempotent",
  },
  "lesson_consolidation_review_api_v1_lessons_consolidation_review_post": {
    method: "post",
    path: "/api/v1/lessons/consolidation/review",
    tags: ["memory"],
    summary: "Lesson Consolidation Review",
    idempotency: "non_idempotent",
  },
  "lesson_health_api_v1_lessons_health_get": {
    method: "get",
    path: "/api/v1/lessons/health",
    tags: ["memory"],
    summary: "Lesson Health",
    idempotency: "idempotent",
  },
  "list_actions_api_v1_action_cards_get": {
    method: "get",
    path: "/api/v1/action-cards",
    tags: ["actions"],
    summary: "List Actions",
    idempotency: "idempotent",
  },
  "list_audit_api_v1_audit_get": {
    method: "get",
    path: "/api/v1/audit",
    tags: ["governance"],
    summary: "List Audit",
    idempotency: "idempotent",
  },
  "list_candidates_api_v1_rsi_candidates_get": {
    method: "get",
    path: "/api/v1/rsi/candidates",
    tags: ["rsi"],
    summary: "List Candidates",
    idempotency: "idempotent",
  },
  "list_candidates_api_v1_workflows__wid__candidates_get": {
    method: "get",
    path: "/api/v1/workflows/{wid}/candidates",
    tags: ["evidence-release"],
    summary: "List Candidates",
    idempotency: "idempotent",
  },
  "list_check_job_artifacts_api_v1_check_jobs__job_id__artifacts_get": {
    method: "get",
    path: "/api/v1/check-jobs/{job_id}/artifacts",
    tags: ["check-jobs"],
    summary: "List Check Job Artifacts",
    idempotency: "idempotent",
  },
  "list_check_jobs_api_v1_check_jobs_get": {
    method: "get",
    path: "/api/v1/check-jobs",
    tags: ["check-jobs"],
    summary: "List Check Jobs",
    idempotency: "idempotent",
  },
  "list_children_api_v1_tasks__tid__children_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/children",
    tags: ["tasks"],
    summary: "List Children",
    idempotency: "idempotent",
  },
  "list_context_slots_api_v1_context_slots_get": {
    method: "get",
    path: "/api/v1/context-slots",
    tags: ["context-slots"],
    summary: "List Context Slots",
    idempotency: "idempotent",
  },
  "list_cycle_split_plans_api_v1_workflows__wid__cycle_split_plans_get": {
    method: "get",
    path: "/api/v1/workflows/{wid}/cycle-split-plans",
    tags: ["workflow"],
    summary: "List Cycle Split Plans",
    idempotency: "idempotent",
  },
  "list_cycle_working_sets_api_v1_cycles__cid__working_sets_get": {
    method: "get",
    path: "/api/v1/cycles/{cid}/working-sets",
    tags: ["workflow"],
    summary: "List Cycle Working Sets",
    idempotency: "idempotent",
  },
  "list_decisions_api_v1_tasks__tid__decisions_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/decisions",
    tags: ["tasks"],
    summary: "List Decisions",
    idempotency: "idempotent",
  },
  "list_delegation_requests_api_v1_tasks__tid__delegation_requests_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/delegation-requests",
    tags: ["tasks"],
    summary: "List Delegation Requests",
    idempotency: "idempotent",
  },
  "list_delegations_api_v1_tasks__tid__delegations_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/delegations",
    tags: ["tasks"],
    summary: "List Delegations",
    idempotency: "idempotent",
  },
  "list_deliverable_entries_api_v1_tasks__tid__deliverables__did__entries_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/deliverables/{did}/entries",
    tags: ["tasks"],
    summary: "List Deliverable Entries",
    idempotency: "idempotent",
  },
  "list_dispatches_api_v1_tasks__tid__dispatches_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/dispatches",
    tags: ["tasks"],
    summary: "List Dispatches",
    idempotency: "idempotent",
  },
  "list_drafts_api_v1_board_drafts_get": {
    method: "get",
    path: "/api/v1/board/drafts",
    tags: ["board"],
    summary: "List Drafts",
    idempotency: "idempotent",
  },
  "list_evaluations_api_v1_rsi_roles__slug__evaluations_get": {
    method: "get",
    path: "/api/v1/rsi/roles/{slug}/evaluations",
    tags: ["rsi"],
    summary: "List Evaluations",
    idempotency: "idempotent",
  },
  "list_feature_flags_api_v1_features_get": {
    method: "get",
    path: "/api/v1/features",
    tags: ["features"],
    summary: "List Feature Flags",
    idempotency: "idempotent",
  },
  "list_findings_api_v1_tasks__tid__findings_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/findings",
    tags: ["findings"],
    summary: "List Findings",
    idempotency: "idempotent",
  },
  "list_flat_slices_api_v1_workflows__wid__flat_slices_get": {
    method: "get",
    path: "/api/v1/workflows/{wid}/flat-slices",
    tags: ["workflow"],
    summary: "List Flat Slices",
    idempotency: "idempotent",
  },
  "list_human_todos_api_v1_human_todos_get": {
    method: "get",
    path: "/api/v1/human-todos",
    tags: ["human-todos"],
    summary: "List Human Todos",
    idempotency: "idempotent",
  },
  "list_jobs_api_v1_jobs_get": {
    method: "get",
    path: "/api/v1/jobs",
    tags: ["jobs"],
    summary: "List Jobs",
    idempotency: "idempotent",
  },
  "list_knowledge_cards_api_v1_knowledge_cards_get": {
    method: "get",
    path: "/api/v1/knowledge/cards",
    tags: ["knowledge-repos"],
    summary: "List Knowledge Cards",
    idempotency: "idempotent",
  },
  "list_leases_api_v1_tasks__tid__leases_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/leases",
    tags: ["workflow"],
    summary: "List Leases",
    idempotency: "idempotent",
  },
  "list_lessons_api_v1_lessons_get": {
    method: "get",
    path: "/api/v1/lessons",
    tags: ["memory"],
    summary: "List Lessons",
    idempotency: "idempotent",
  },
  "list_mcp_servers_api_v1_mcp_servers_get": {
    method: "get",
    path: "/api/v1/mcp/servers",
    tags: ["tooling"],
    summary: "List Mcp Servers",
    idempotency: "idempotent",
  },
  "list_members_api_v1_workspaces__ws_id__members_get": {
    method: "get",
    path: "/api/v1/workspaces/{ws_id}/members",
    tags: ["workspaces"],
    summary: "List Members",
    idempotency: "idempotent",
  },
  "list_participants_api_v1_workspaces__ws_id__participants_get": {
    method: "get",
    path: "/api/v1/workspaces/{ws_id}/participants",
    tags: ["workspaces"],
    summary: "List Participants",
    idempotency: "idempotent",
  },
  "list_pending_lessons_api_v1_lessons_pending_get": {
    method: "get",
    path: "/api/v1/lessons/pending",
    tags: ["memory"],
    summary: "List Pending Lessons",
    idempotency: "idempotent",
  },
  "list_poc_job_artifacts_api_v1_poc_jobs__job_id__artifacts_get": {
    method: "get",
    path: "/api/v1/poc-jobs/{job_id}/artifacts",
    tags: ["poc-jobs"],
    summary: "List Poc Job Artifacts",
    idempotency: "idempotent",
  },
  "list_poc_jobs_api_v1_poc_jobs_get": {
    method: "get",
    path: "/api/v1/poc-jobs",
    tags: ["poc-jobs"],
    summary: "List Poc Jobs",
    idempotency: "idempotent",
  },
  "list_proposals_api_v1_proposals_get": {
    method: "get",
    path: "/api/v1/proposals",
    tags: ["memory"],
    summary: "List Proposals",
    idempotency: "idempotent",
  },
  "list_proposals_api_v1_runtime_proposals_get": {
    method: "get",
    path: "/api/v1/runtime-proposals",
    tags: ["runtime-proposals"],
    summary: "List Proposals",
    idempotency: "idempotent",
  },
  "list_quality_reviews_api_v1_tasks__tid__quality_reviews_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/quality-reviews",
    tags: ["tasks"],
    summary: "List Quality Reviews",
    idempotency: "idempotent",
  },
  "list_releases_api_v1_workflows__wid__releases_get": {
    method: "get",
    path: "/api/v1/workflows/{wid}/releases",
    tags: ["evidence-release"],
    summary: "List Releases",
    idempotency: "idempotent",
  },
  "list_reminders_api_v1_reminders_get": {
    method: "get",
    path: "/api/v1/reminders",
    tags: ["reminders"],
    summary: "List Reminders",
    idempotency: "idempotent",
  },
  "list_role_runtimes_api_v1_roles_runtime_get": {
    method: "get",
    path: "/api/v1/roles/runtime",
    tags: ["roles"],
    summary: "List Role Runtimes",
    idempotency: "idempotent",
  },
  "list_roles_api_v1_roles_get": {
    method: "get",
    path: "/api/v1/roles",
    tags: ["roles"],
    summary: "List Roles",
    idempotency: "idempotent",
  },
  "list_runs_api_v1_runs_get": {
    method: "get",
    path: "/api/v1/runs",
    tags: ["runs"],
    summary: "List Runs",
    idempotency: "idempotent",
  },
  "list_runtime_circuits_api_v1_control_runtime_circuits_get": {
    method: "get",
    path: "/api/v1/control/runtime-circuits",
    tags: ["governance"],
    summary: "List Runtime Circuits",
    idempotency: "idempotent",
  },
  "list_runtime_models_api_v1_runtimes__rid__models_get": {
    method: "get",
    path: "/api/v1/runtimes/{rid}/models",
    tags: ["runtimes"],
    summary: "List Runtime Models",
    idempotency: "idempotent",
  },
  "list_runtimes_api_v1_runtimes_get": {
    method: "get",
    path: "/api/v1/runtimes",
    tags: ["runtimes"],
    summary: "List Runtimes",
    idempotency: "idempotent",
  },
  "list_skills_api_v1_skills_get": {
    method: "get",
    path: "/api/v1/skills",
    tags: ["tooling"],
    summary: "List Skills",
    idempotency: "idempotent",
  },
  "list_task_knowledge_api_v1_tasks__tid__knowledge_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/knowledge",
    tags: ["tasks"],
    summary: "List Task Knowledge",
    idempotency: "idempotent",
  },
  "list_task_knowledge_cards_api_v1_knowledge_task_cards_get": {
    method: "get",
    path: "/api/v1/knowledge/task-cards",
    tags: ["knowledge-repos"],
    summary: "List Task Knowledge Cards",
    idempotency: "idempotent",
  },
  "list_task_planning_feedback_api_v1_tasks__task_id__planning_feedback_get": {
    method: "get",
    path: "/api/v1/tasks/{task_id}/planning-feedback",
    tags: ["planning-feedback"],
    summary: "List Task Planning Feedback",
    idempotency: "idempotent",
  },
  "list_task_rework_packets_api_v1_tasks__tid__rework_packets_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/rework-packets",
    tags: ["tasks"],
    summary: "List Task Rework Packets",
    idempotency: "idempotent",
  },
  "list_task_subagents_api_v1_tasks__tid__subagents_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/subagents",
    tags: ["tasks"],
    summary: "List Task Subagents",
    idempotency: "idempotent",
  },
  "list_task_workflows_api_v1_tasks__tid__workflows_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/workflows",
    tags: ["workflow"],
    summary: "List Task Workflows",
    idempotency: "idempotent",
  },
  "list_tasks_api_v1_tasks_get": {
    method: "get",
    path: "/api/v1/tasks",
    tags: ["tasks"],
    summary: "List Tasks",
    idempotency: "idempotent",
  },
  "list_tasks_page_api_v1_tasks_page_get": {
    method: "get",
    path: "/api/v1/tasks/page",
    tags: ["tasks"],
    summary: "List Tasks Page",
    idempotency: "idempotent",
  },
  "list_templates_api_v1_board_templates_get": {
    method: "get",
    path: "/api/v1/board/templates",
    tags: ["board"],
    summary: "List Templates",
    idempotency: "idempotent",
  },
  "list_templates_api_v1_workflow_templates_get": {
    method: "get",
    path: "/api/v1/workflow-templates",
    tags: ["workflow-templates"],
    summary: "List Templates",
    idempotency: "idempotent",
  },
  "list_tool_presets_api_v1_tools_presets_get": {
    method: "get",
    path: "/api/v1/tools/presets",
    tags: ["tooling"],
    summary: "List Tool Presets",
    idempotency: "idempotent",
  },
  "list_work_items_api_v1_work_items_get": {
    method: "get",
    path: "/api/v1/work-items",
    tags: ["governance"],
    summary: "List Work Items",
    idempotency: "idempotent",
  },
  "list_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_get": {
    method: "get",
    path: "/api/v1/workspaces/{ws_id}/knowledge",
    tags: ["workspaces"],
    summary: "List Workspace Knowledge",
    idempotency: "idempotent",
  },
  "list_workspaces_api_v1_workspaces_get": {
    method: "get",
    path: "/api/v1/workspaces",
    tags: ["workspaces"],
    summary: "List Workspaces",
    idempotency: "idempotent",
  },
  "mcp_server_tools_api_v1_mcp_servers__mid__tools_get": {
    method: "get",
    path: "/api/v1/mcp/servers/{mid}/tools",
    tags: ["tooling"],
    summary: "Mcp Server Tools",
    idempotency: "idempotent",
  },
  "mention_task_api_v1_tasks__tid__mention_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/mention",
    tags: ["tasks"],
    summary: "Mention Task",
    idempotency: "non_idempotent",
  },
  "merge_workspace_api_v1_workspaces__ws_id__merge_post": {
    method: "post",
    path: "/api/v1/workspaces/{ws_id}/merge",
    tags: ["workspaces"],
    summary: "Merge Workspace",
    idempotency: "non_idempotent",
  },
  "message_role_api_v1_roles__slug__message_post": {
    method: "post",
    path: "/api/v1/roles/{slug}/message",
    tags: ["roles"],
    summary: "Message Role",
    idempotency: "non_idempotent",
  },
  "migrate_v2_api_v1_workflow_templates__tid__migrate_v2_post": {
    method: "post",
    path: "/api/v1/workflow-templates/{tid}/migrate-v2",
    tags: ["workflow-templates"],
    summary: "Migrate V2",
    idempotency: "non_idempotent",
  },
  "observations_api_v1_rsi_roles__slug__observations_get": {
    method: "get",
    path: "/api/v1/rsi/roles/{slug}/observations",
    tags: ["rsi"],
    summary: "Observations",
    idempotency: "idempotent",
  },
  "patch_task_api_v1_tasks__tid__patch": {
    method: "patch",
    path: "/api/v1/tasks/{tid}",
    tags: ["tasks"],
    summary: "Patch Task",
    idempotency: "non_idempotent",
  },
  "pause_workflow_api_v1_operations_workflows__wid__pause_post": {
    method: "post",
    path: "/api/v1/operations/workflows/{wid}/pause",
    tags: ["operations"],
    summary: "Pause Workflow",
    idempotency: "non_idempotent",
  },
  "plan_step_api_v1_workflows__wid__steps__sid__plan_post": {
    method: "post",
    path: "/api/v1/workflows/{wid}/steps/{sid}/plan",
    tags: ["workflow"],
    summary: "Plan Step",
    idempotency: "non_idempotent",
  },
  "plan_task_api_v1_tasks__tid__plan_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/plan",
    tags: ["tasks"],
    summary: "Plan Task",
    idempotency: "non_idempotent",
  },
  "post_frontend_metrics_api_v1_system_frontend_metrics_post": {
    method: "post",
    path: "/api/v1/system/frontend-metrics",
    tags: ["system"],
    summary: "Post Frontend Metrics",
    idempotency: "non_idempotent",
  },
  "preview_apply_api_v1_workflow_templates__tid__preview_apply_post": {
    method: "post",
    path: "/api/v1/workflow-templates/{tid}/preview-apply",
    tags: ["workflow-templates"],
    summary: "Preview Apply",
    idempotency: "non_idempotent",
  },
  "preview_finding_batch_api_v1_tasks__tid__findings_batch_preview_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/findings/batch/preview",
    tags: ["findings"],
    summary: "Preview Finding Batch",
    idempotency: "non_idempotent",
  },
  "preview_workflow_revision_api_v1_workflows__wid__revisions_preview_post": {
    method: "post",
    path: "/api/v1/workflows/{wid}/revisions/preview",
    tags: ["workflow"],
    summary: "Preview Workflow Revision",
    idempotency: "non_idempotent",
  },
  "preview_workspace_brief_api_v1_tasks__tid__clarification_workspace_brief_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/clarification/workspace-brief",
    tags: ["tasks"],
    summary: "Preview Workspace Brief",
    idempotency: "idempotent",
  },
  "probe_runtime_api_v1_runtimes__rid__probe_post": {
    method: "post",
    path: "/api/v1/runtimes/{rid}/probe",
    tags: ["runtimes"],
    summary: "Probe Runtime",
    idempotency: "non_idempotent",
  },
  "promote_task_knowledge_api_v1_tasks__tid__knowledge__kid__promote_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/knowledge/{kid}/promote",
    tags: ["tasks"],
    summary: "Promote Task Knowledge",
    idempotency: "non_idempotent",
  },
  "propose_lesson_api_v1_lessons_pending_post": {
    method: "post",
    path: "/api/v1/lessons/pending",
    tags: ["memory"],
    summary: "Propose Lesson",
    idempotency: "non_idempotent",
  },
  "publish_api_v1_workflow_templates__tid__publish_post": {
    method: "post",
    path: "/api/v1/workflow-templates/{tid}/publish",
    tags: ["workflow-templates"],
    summary: "Publish",
    idempotency: "non_idempotent",
  },
  "publish_cycle_split_plan_api_v1_cycle_split_plans__plan_id__publish_post": {
    method: "post",
    path: "/api/v1/cycle-split-plans/{plan_id}/publish",
    tags: ["workflow"],
    summary: "Publish Cycle Split Plan",
    idempotency: "non_idempotent",
  },
  "publish_role_api_v1_roles__slug__publish_post": {
    method: "post",
    path: "/api/v1/roles/{slug}/publish",
    tags: ["rsi"],
    summary: "Publish Role",
    idempotency: "non_idempotent",
  },
  "publish_status_api_v1_roles__slug__publish_get": {
    method: "get",
    path: "/api/v1/roles/{slug}/publish",
    tags: ["rsi"],
    summary: "Publish Status",
    idempotency: "idempotent",
  },
  "put_principles_api_v1_me_memory_principles_put": {
    method: "put",
    path: "/api/v1/me/memory/principles",
    tags: ["memory"],
    summary: "Put Principles",
    idempotency: "idempotent",
  },
  "put_runtime_definition_api_v1_runtimes__rid__definition_put": {
    method: "put",
    path: "/api/v1/runtimes/{rid}/definition",
    tags: ["runtimes"],
    summary: "Put Runtime Definition",
    idempotency: "idempotent",
  },
  "reap_context_slots_api_v1_context_slots_reap_post": {
    method: "post",
    path: "/api/v1/context-slots/reap",
    tags: ["context-slots"],
    summary: "Reap Context Slots",
    idempotency: "non_idempotent",
  },
  "reauto_task_knowledge_repos_api_v1_tasks__tid__knowledge_repos_auto_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/knowledge-repos/auto",
    tags: ["tasks"],
    summary: "Reauto Task Knowledge Repos",
    idempotency: "non_idempotent",
  },
  "rebuild_dossier_api_v1_workflows__wid__dossier_rebuild_post": {
    method: "post",
    path: "/api/v1/workflows/{wid}/dossier/rebuild",
    tags: ["workflow"],
    summary: "Rebuild Dossier",
    idempotency: "non_idempotent",
  },
  "record_acceptance_evidence_api_v1_workflows__wid__evidence_acceptance_post": {
    method: "post",
    path: "/api/v1/workflows/{wid}/evidence/acceptance",
    tags: ["evidence-release"],
    summary: "Record Acceptance Evidence",
    idempotency: "non_idempotent",
  },
  "record_agent_evidence_api_v1_workflows__wid__evidence_agent_post": {
    method: "post",
    path: "/api/v1/workflows/{wid}/evidence/agent",
    tags: ["evidence-release"],
    summary: "Record Agent Evidence",
    idempotency: "non_idempotent",
  },
  "record_entry_material_delivery_api_v1_slices__sid__entry_material_deliveries_post": {
    method: "post",
    path: "/api/v1/slices/{sid}/entry-material-deliveries",
    tags: ["workflow"],
    summary: "Record Entry Material Delivery",
    idempotency: "non_idempotent",
  },
  "record_entry_material_read_api_v1_slices__sid__entry_material_reads_post": {
    method: "post",
    path: "/api/v1/slices/{sid}/entry-material-reads",
    tags: ["workflow"],
    summary: "Record Entry Material Read",
    idempotency: "non_idempotent",
  },
  "recover_human_todo_api_v1_human_todos__todo_id__recover_post": {
    method: "post",
    path: "/api/v1/human-todos/{todo_id}/recover",
    tags: ["human-todos"],
    summary: "Recover Human Todo",
    idempotency: "non_idempotent",
  },
  "refresh_packet_api_v1_workflows__wid__steps__sid__packet_refresh_post": {
    method: "post",
    path: "/api/v1/workflows/{wid}/steps/{sid}/packet/refresh",
    tags: ["workflow"],
    summary: "Refresh Packet",
    idempotency: "non_idempotent",
  },
  "register_candidate_api_v1_workflows__wid__candidates_post": {
    method: "post",
    path: "/api/v1/workflows/{wid}/candidates",
    tags: ["evidence-release"],
    summary: "Register Candidate",
    idempotency: "non_idempotent",
  },
  "register_runtime_api_v1_runtimes_post": {
    method: "post",
    path: "/api/v1/runtimes",
    tags: ["runtimes"],
    summary: "Register Runtime",
    idempotency: "non_idempotent",
  },
  "reindex_all_api_v1_knowledge_reindex_post": {
    method: "post",
    path: "/api/v1/knowledge/reindex",
    tags: ["memory"],
    summary: "Reindex All",
    idempotency: "non_idempotent",
  },
  "reindex_knowledge_api_v1_me_knowledge_reindex_post": {
    method: "post",
    path: "/api/v1/me/knowledge/reindex",
    tags: ["memory"],
    summary: "Reindex Knowledge",
    idempotency: "non_idempotent",
  },
  "reject_action_api_v1_action_cards__cid__reject_post": {
    method: "post",
    path: "/api/v1/action-cards/{cid}/reject",
    tags: ["actions"],
    summary: "Reject Action",
    idempotency: "non_idempotent",
  },
  "reject_candidate_api_v1_rsi_candidates__candidate_id__reject_post": {
    method: "post",
    path: "/api/v1/rsi/candidates/{candidate_id}/reject",
    tags: ["rsi"],
    summary: "Reject Candidate",
    idempotency: "non_idempotent",
  },
  "reject_check_job_api_v1_check_jobs__job_id__reject_post": {
    method: "post",
    path: "/api/v1/check-jobs/{job_id}/reject",
    tags: ["check-jobs"],
    summary: "Reject Check Job",
    idempotency: "non_idempotent",
  },
  "reject_delegation_api_v1_tasks__tid__delegation_reject_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/delegation/reject",
    tags: ["tasks"],
    summary: "Reject Delegation",
    idempotency: "non_idempotent",
  },
  "reject_draft_api_v1_board_drafts_reject_post": {
    method: "post",
    path: "/api/v1/board/drafts/reject",
    tags: ["board"],
    summary: "Reject Draft",
    idempotency: "non_idempotent",
  },
  "reject_lesson_api_v1_lessons__lid__reject_post": {
    method: "post",
    path: "/api/v1/lessons/{lid}/reject",
    tags: ["memory"],
    summary: "Reject Lesson",
    idempotency: "non_idempotent",
  },
  "reject_poc_job_api_v1_poc_jobs__job_id__reject_post": {
    method: "post",
    path: "/api/v1/poc-jobs/{job_id}/reject",
    tags: ["poc-jobs"],
    summary: "Reject Poc Job",
    idempotency: "non_idempotent",
  },
  "reject_proposal_api_v1_proposals__pid__reject_post": {
    method: "post",
    path: "/api/v1/proposals/{pid}/reject",
    tags: ["memory"],
    summary: "Reject Proposal",
    idempotency: "non_idempotent",
  },
  "reject_workflow_revision_api_v1_workflows__wid__reject_post": {
    method: "post",
    path: "/api/v1/workflows/{wid}/reject",
    tags: ["workflow"],
    summary: "Reject Workflow Revision",
    idempotency: "non_idempotent",
  },
  "reject_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__reject_post": {
    method: "post",
    path: "/api/v1/workspaces/{ws_id}/knowledge/{kid}/reject",
    tags: ["workspaces"],
    summary: "Reject Workspace Knowledge",
    idempotency: "non_idempotent",
  },
  "release_candidate_api_v1_workflows__wid__releases_post": {
    method: "post",
    path: "/api/v1/workflows/{wid}/releases",
    tags: ["evidence-release"],
    summary: "Release Candidate",
    idempotency: "non_idempotent",
  },
  "release_reservations_api_v1_tasks__tid__reservations_delete": {
    method: "delete",
    path: "/api/v1/tasks/{tid}/reservations",
    tags: ["workflow"],
    summary: "Release Reservations",
    idempotency: "idempotent",
  },
  "release_run_api_v1_runs__rid__delete": {
    method: "delete",
    path: "/api/v1/runs/{rid}",
    tags: ["runs"],
    summary: "Release Run",
    idempotency: "idempotent",
  },
  "remove_member_api_v1_workspaces__ws_id__members__role_slug__delete": {
    method: "delete",
    path: "/api/v1/workspaces/{ws_id}/members/{role_slug}",
    tags: ["workspaces"],
    summary: "Remove Member",
    idempotency: "idempotent",
  },
  "remove_participant_api_v1_workspaces__ws_id__participants__role_slug__delete": {
    method: "delete",
    path: "/api/v1/workspaces/{ws_id}/participants/{role_slug}",
    tags: ["workspaces"],
    summary: "Remove Participant",
    idempotency: "idempotent",
  },
  "remove_reviewer_api_v1_tasks__tid__reviewers__role__delete": {
    method: "delete",
    path: "/api/v1/tasks/{tid}/reviewers/{role}",
    tags: ["findings"],
    summary: "Remove Reviewer",
    idempotency: "idempotent",
  },
  "reopen_finding_api_v1_tasks__tid__findings__fid__reopen_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/findings/{fid}/reopen",
    tags: ["findings"],
    summary: "Reopen Finding",
    idempotency: "non_idempotent",
  },
  "reopen_finding_board_api_v1_tasks__tid__findings_reopen_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/findings/reopen",
    tags: ["findings"],
    summary: "Reopen Finding Board",
    idempotency: "non_idempotent",
  },
  "reopen_task_api_v1_tasks__tid__reopen_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/reopen",
    tags: ["tasks"],
    summary: "Reopen Task",
    idempotency: "non_idempotent",
  },
  "repair_reconcile_api_v1_system_reconcile_repair_post": {
    method: "post",
    path: "/api/v1/system/reconcile/repair",
    tags: ["system"],
    summary: "Repair Reconcile",
    idempotency: "non_idempotent",
  },
  "replan_step_api_v1_workflows__wid__steps__sid__replan_post": {
    method: "post",
    path: "/api/v1/workflows/{wid}/steps/{sid}/replan",
    tags: ["workflow"],
    summary: "Replan Step",
    idempotency: "non_idempotent",
  },
  "reply_to_mention_api_v1_mentions__mention_id__reply_post": {
    method: "post",
    path: "/api/v1/mentions/{mention_id}/reply",
    tags: ["mentions"],
    summary: "Reply To Mention",
    idempotency: "non_idempotent",
  },
  "repo_card_approve_api_v1_knowledge_repo_cards__card_id__approve_post": {
    method: "post",
    path: "/api/v1/knowledge/repo-cards/{card_id}/approve",
    tags: ["knowledge-repos"],
    summary: "Repo Card Approve",
    idempotency: "non_idempotent",
  },
  "repo_card_clean_api_v1_knowledge_repo_cards__card_id__clean_post": {
    method: "post",
    path: "/api/v1/knowledge/repo-cards/{card_id}/clean",
    tags: ["knowledge-repos"],
    summary: "Repo Card Clean",
    idempotency: "non_idempotent",
  },
  "repo_card_create_api_v1_knowledge_repos__repo__cards_post": {
    method: "post",
    path: "/api/v1/knowledge/repos/{repo}/cards",
    tags: ["knowledge-repos"],
    summary: "Repo Card Create",
    idempotency: "non_idempotent",
  },
  "repo_card_feedback_api_v1_knowledge_repo_cards__card_id__feedback_post": {
    method: "post",
    path: "/api/v1/knowledge/repo-cards/{card_id}/feedback",
    tags: ["knowledge-repos"],
    summary: "Repo Card Feedback",
    idempotency: "non_idempotent",
  },
  "repo_card_queue_api_v1_knowledge_repo_cards_get": {
    method: "get",
    path: "/api/v1/knowledge/repo-cards",
    tags: ["knowledge-repos"],
    summary: "Repo Card Queue",
    idempotency: "idempotent",
  },
  "repo_card_reject_api_v1_knowledge_repo_cards__card_id__reject_post": {
    method: "post",
    path: "/api/v1/knowledge/repo-cards/{card_id}/reject",
    tags: ["knowledge-repos"],
    summary: "Repo Card Reject",
    idempotency: "non_idempotent",
  },
  "repo_card_review_api_v1_knowledge_repo_cards__card_id__review_post": {
    method: "post",
    path: "/api/v1/knowledge/repo-cards/{card_id}/review",
    tags: ["knowledge-repos"],
    summary: "Repo Card Review",
    idempotency: "non_idempotent",
  },
  "repo_card_to_channel_api_v1_knowledge_repo_cards__card_id__to_channel_post": {
    method: "post",
    path: "/api/v1/knowledge/repo-cards/{card_id}/to-channel",
    tags: ["knowledge-repos"],
    summary: "Repo Card To Channel",
    idempotency: "non_idempotent",
  },
  "repo_card_to_shared_api_v1_knowledge_repo_cards__card_id__to_shared_post": {
    method: "post",
    path: "/api/v1/knowledge/repo-cards/{card_id}/to-shared",
    tags: ["knowledge-repos"],
    summary: "Repo Card To Shared",
    idempotency: "non_idempotent",
  },
  "repo_card_update_api_v1_knowledge_repo_cards__card_id__patch": {
    method: "patch",
    path: "/api/v1/knowledge/repo-cards/{card_id}",
    tags: ["knowledge-repos"],
    summary: "Repo Card Update",
    idempotency: "non_idempotent",
  },
  "repo_cards_api_v1_knowledge_repos__repo__cards_get": {
    method: "get",
    path: "/api/v1/knowledge/repos/{repo}/cards",
    tags: ["knowledge-repos"],
    summary: "Repo Cards",
    idempotency: "idempotent",
  },
  "repo_create_api_v1_knowledge_repos_post": {
    method: "post",
    path: "/api/v1/knowledge/repos",
    tags: ["knowledge-repos"],
    summary: "Repo Create",
    idempotency: "non_idempotent",
  },
  "repo_list_api_v1_knowledge_repos_get": {
    method: "get",
    path: "/api/v1/knowledge/repos",
    tags: ["knowledge-repos"],
    summary: "Repo List",
    idempotency: "idempotent",
  },
  "repo_lock_api_v1_knowledge_repos__repo__lock_post": {
    method: "post",
    path: "/api/v1/knowledge/repos/{repo}/lock",
    tags: ["knowledge-repos"],
    summary: "Repo Lock",
    idempotency: "non_idempotent",
  },
  "repo_merge_api_v1_knowledge_repos__repo__merge_post": {
    method: "post",
    path: "/api/v1/knowledge/repos/{repo}/merge",
    tags: ["knowledge-repos"],
    summary: "Repo Merge",
    idempotency: "non_idempotent",
  },
  "repo_profile_api_v1_knowledge_repos__repo__get": {
    method: "get",
    path: "/api/v1/knowledge/repos/{repo}",
    tags: ["knowledge-repos"],
    summary: "Repo Profile",
    idempotency: "idempotent",
  },
  "repo_refresh_api_v1_knowledge_repos_refresh_post": {
    method: "post",
    path: "/api/v1/knowledge/repos/refresh",
    tags: ["knowledge-repos"],
    summary: "Repo Refresh",
    idempotency: "non_idempotent",
  },
  "repo_rename_api_v1_knowledge_repos__repo__rename_post": {
    method: "post",
    path: "/api/v1/knowledge/repos/{repo}/rename",
    tags: ["knowledge-repos"],
    summary: "Repo Rename",
    idempotency: "non_idempotent",
  },
  "repo_stats_api_v1_knowledge_repos_stats_get": {
    method: "get",
    path: "/api/v1/knowledge/repos/stats",
    tags: ["knowledge-repos"],
    summary: "Repo Stats",
    idempotency: "idempotent",
  },
  "repo_suggest_api_v1_knowledge_repos_suggest_post": {
    method: "post",
    path: "/api/v1/knowledge/repos/suggest",
    tags: ["knowledge-repos"],
    summary: "Repo Suggest",
    idempotency: "non_idempotent",
  },
  "request_finding_changes_api_v1_tasks__tid__findings__fid__request_changes_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/findings/{fid}/request-changes",
    tags: ["findings"],
    summary: "Request Finding Changes",
    idempotency: "non_idempotent",
  },
  "request_lesson_completion_api_v1_lessons__lid__request_completion_post": {
    method: "post",
    path: "/api/v1/lessons/{lid}/request-completion",
    tags: ["memory"],
    summary: "Request Lesson Completion",
    idempotency: "non_idempotent",
  },
  "request_role_knowledge_completion_api_v1_me_knowledge__note_id__request_completion_post": {
    method: "post",
    path: "/api/v1/me/knowledge/{note_id}/request-completion",
    tags: ["memory"],
    summary: "Request Role Knowledge Completion",
    idempotency: "non_idempotent",
  },
  "reserve_paths_api_v1_tasks__tid__reservations_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/reservations",
    tags: ["workflow"],
    summary: "Reserve Paths",
    idempotency: "non_idempotent",
  },
  "reset_feature_flag_api_v1_features__key__delete": {
    method: "delete",
    path: "/api/v1/features/{key}",
    tags: ["features"],
    summary: "Reset Feature Flag",
    idempotency: "idempotent",
  },
  "reset_my_session_api_v1_me_session_reset_post": {
    method: "post",
    path: "/api/v1/me/session/reset",
    tags: ["memory"],
    summary: "Reset My Session",
    idempotency: "non_idempotent",
  },
  "reset_role_session_api_v1_roles__slug__session_reset_post": {
    method: "post",
    path: "/api/v1/roles/{slug}/session-reset",
    tags: ["roles"],
    summary: "Reset Role Session",
    idempotency: "non_idempotent",
  },
  "reset_tokens_api_v1_tokens_reset_post": {
    method: "post",
    path: "/api/v1/tokens/reset",
    tags: ["governance"],
    summary: "Reset Tokens",
    idempotency: "non_idempotent",
  },
  "resolve_clarification_question_api_v1_tasks__tid__clarification_questions_resolve_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/clarification/questions/resolve",
    tags: ["tasks"],
    summary: "Resolve Clarification Question",
    idempotency: "non_idempotent",
  },
  "resolve_human_todo_api_v1_human_todos__todo_id__resolve_post": {
    method: "post",
    path: "/api/v1/human-todos/{todo_id}/resolve",
    tags: ["human-todos"],
    summary: "Resolve Human Todo",
    idempotency: "non_idempotent",
  },
  "resolve_workspace_knowledge_conflicts_api_v1_workspaces__ws_id__knowledge__kid__resolve_conflicts_post": {
    method: "post",
    path: "/api/v1/workspaces/{ws_id}/knowledge/{kid}/resolve-conflicts",
    tags: ["workspaces"],
    summary: "Resolve Workspace Knowledge Conflicts",
    idempotency: "non_idempotent",
  },
  "restart_run_api_v1_runs__rid__restart_post": {
    method: "post",
    path: "/api/v1/runs/{rid}/restart",
    tags: ["runs"],
    summary: "Restart Run",
    idempotency: "non_idempotent",
  },
  "restart_workflow_api_v1_tasks__tid__workflow_restart_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/workflow/restart",
    tags: ["workflow"],
    summary: "Restart Workflow",
    idempotency: "non_idempotent",
  },
  "restore_config_api_v1_roles__slug__versions__version__restore_config_post": {
    method: "post",
    path: "/api/v1/roles/{slug}/versions/{version}/restore-config",
    tags: ["rsi"],
    summary: "Restore Config",
    idempotency: "non_idempotent",
  },
  "restore_lesson_api_v1_lessons__lid__restore_post": {
    method: "post",
    path: "/api/v1/lessons/{lid}/restore",
    tags: ["memory"],
    summary: "Restore Lesson",
    idempotency: "non_idempotent",
  },
  "resubmit_finding_api_v1_tasks__tid__findings__fid__resubmit_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/findings/{fid}/resubmit",
    tags: ["findings"],
    summary: "Resubmit Finding",
    idempotency: "non_idempotent",
  },
  "resume_all_api_v1_control_resume_all_post": {
    method: "post",
    path: "/api/v1/control/resume-all",
    tags: ["governance"],
    summary: "Resume All",
    idempotency: "non_idempotent",
  },
  "resume_cycles_api_v1_operations_cycles_resume_post": {
    method: "post",
    path: "/api/v1/operations/cycles/resume",
    tags: ["operations"],
    summary: "Resume Cycles",
    idempotency: "non_idempotent",
  },
  "resume_publishing_api_v1_operations_publishing_resume_post": {
    method: "post",
    path: "/api/v1/operations/publishing/resume",
    tags: ["operations"],
    summary: "Resume Publishing",
    idempotency: "non_idempotent",
  },
  "resume_runtime_circuit_api_v1_control_runtime_circuits__runtime_id__resume_post": {
    method: "post",
    path: "/api/v1/control/runtime-circuits/{runtime_id}/resume",
    tags: ["governance"],
    summary: "Resume Runtime Circuit",
    idempotency: "non_idempotent",
  },
  "retro_api_v1_rsi_roles__slug__retro_post": {
    method: "post",
    path: "/api/v1/rsi/roles/{slug}/retro",
    tags: ["rsi"],
    summary: "Retro",
    idempotency: "non_idempotent",
  },
  "retry_job_api_v1_jobs__job_id__retry_post": {
    method: "post",
    path: "/api/v1/jobs/{job_id}/retry",
    tags: ["jobs"],
    summary: "Retry Job",
    idempotency: "non_idempotent",
  },
  "retry_step_api_v1_workflows__wid__steps__sid__retry_post": {
    method: "post",
    path: "/api/v1/workflows/{wid}/steps/{sid}/retry",
    tags: ["workflow"],
    summary: "Retry Step",
    idempotency: "non_idempotent",
  },
  "review_step_api_v1_workflows__wid__steps__sid__review_post": {
    method: "post",
    path: "/api/v1/workflows/{wid}/steps/{sid}/review",
    tags: ["workflow"],
    summary: "Review Step",
    idempotency: "non_idempotent",
  },
  "review_task_api_v1_tasks__tid__review_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/review",
    tags: ["tasks"],
    summary: "Review Task",
    idempotency: "non_idempotent",
  },
  "review_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_review_get": {
    method: "get",
    path: "/api/v1/workspaces/{ws_id}/knowledge/review",
    tags: ["workspaces"],
    summary: "Review Workspace Knowledge",
    idempotency: "idempotent",
  },
  "role_catalog_api_v1_roles__slug__catalog_get": {
    method: "get",
    path: "/api/v1/roles/{slug}/catalog",
    tags: ["roles"],
    summary: "Role Catalog",
    idempotency: "idempotent",
  },
  "role_evaluations_api_v1_roles__slug__evaluations_get": {
    method: "get",
    path: "/api/v1/roles/{slug}/evaluations",
    tags: ["roles"],
    summary: "Role Evaluations",
    idempotency: "idempotent",
  },
  "role_home_api_v1_roles__slug__home_get": {
    method: "get",
    path: "/api/v1/roles/{slug}/home",
    tags: ["roles"],
    summary: "Role Home",
    idempotency: "idempotent",
  },
  "role_home_file_api_v1_roles__slug__home_file_get": {
    method: "get",
    path: "/api/v1/roles/{slug}/home/file",
    tags: ["roles"],
    summary: "Role Home File",
    idempotency: "idempotent",
  },
  "role_home_history_api_v1_roles__slug__home_history_get": {
    method: "get",
    path: "/api/v1/roles/{slug}/home/history",
    tags: ["roles"],
    summary: "Role Home History",
    idempotency: "idempotent",
  },
  "role_metrics_api_v1_roles__slug__metrics_get": {
    method: "get",
    path: "/api/v1/roles/{slug}/metrics",
    tags: ["roles"],
    summary: "Role Metrics",
    idempotency: "idempotent",
  },
  "role_profile_api_v1_roles__slug__profile_get": {
    method: "get",
    path: "/api/v1/roles/{slug}/profile",
    tags: ["roles"],
    summary: "Role Profile",
    idempotency: "idempotent",
  },
  "role_runtime_api_v1_roles__slug__runtime_get": {
    method: "get",
    path: "/api/v1/roles/{slug}/runtime",
    tags: ["roles"],
    summary: "Role Runtime",
    idempotency: "idempotent",
  },
  "role_subagents_api_v1_roles__slug__subagents_get": {
    method: "get",
    path: "/api/v1/roles/{slug}/subagents",
    tags: ["roles"],
    summary: "Role Subagents",
    idempotency: "idempotent",
  },
  "role_tools_api_v1_roles__slug__tools_get": {
    method: "get",
    path: "/api/v1/roles/{slug}/tools",
    tags: ["roles"],
    summary: "Role Tools",
    idempotency: "idempotent",
  },
  "role_versions_api_v1_roles__slug__versions_get": {
    method: "get",
    path: "/api/v1/roles/{slug}/versions",
    tags: ["roles"],
    summary: "Role Versions",
    idempotency: "idempotent",
  },
  "rollback_api_v1_workflow_templates__tid__rollback_post": {
    method: "post",
    path: "/api/v1/workflow-templates/{tid}/rollback",
    tags: ["workflow-templates"],
    summary: "Rollback",
    idempotency: "non_idempotent",
  },
  "rollback_role_api_v1_operations_roles__slug__rollback__version__post": {
    method: "post",
    path: "/api/v1/operations/roles/{slug}/rollback/{version}",
    tags: ["operations"],
    summary: "Rollback Role",
    idempotency: "non_idempotent",
  },
  "rollback_role_api_v1_roles__slug__rollback__version__post": {
    method: "post",
    path: "/api/v1/roles/{slug}/rollback/{version}",
    tags: ["roles"],
    summary: "Rollback Role",
    idempotency: "non_idempotent",
  },
  "rsi_backfill_api_v1_rsi_roles__slug__backfill_post": {
    method: "post",
    path: "/api/v1/rsi/roles/{slug}/backfill",
    tags: ["rsi"],
    summary: "Rsi Backfill",
    idempotency: "non_idempotent",
  },
  "rsi_status_api_v1_rsi_roles__slug__status_get": {
    method: "get",
    path: "/api/v1/rsi/roles/{slug}/status",
    tags: ["rsi"],
    summary: "Rsi Status",
    idempotency: "idempotent",
  },
  "run_log_api_v1_runs__rid__log_get": {
    method: "get",
    path: "/api/v1/runs/{rid}/log",
    tags: ["runs"],
    summary: "Run Log",
    idempotency: "idempotent",
  },
  "run_sandbox_api_v1_runs__rid__sandbox_get": {
    method: "get",
    path: "/api/v1/runs/{rid}/sandbox",
    tags: ["runs"],
    summary: "Run Sandbox",
    idempotency: "idempotent",
  },
  "run_snapshot_api_v1_runs__rid__snapshot_get": {
    method: "get",
    path: "/api/v1/runs/{rid}/snapshot",
    tags: ["runs"],
    summary: "Run Snapshot",
    idempotency: "idempotent",
  },
  "run_subagents_api_v1_runs__rid__subagents_get": {
    method: "get",
    path: "/api/v1/runs/{rid}/subagents",
    tags: ["runs"],
    summary: "Run Subagents",
    idempotency: "idempotent",
  },
  "run_timeline_api_v1_runs__rid__timeline_get": {
    method: "get",
    path: "/api/v1/runs/{rid}/timeline",
    tags: ["runs"],
    summary: "Run Timeline",
    idempotency: "idempotent",
  },
  "run_visibility_api_v1_runs__rid__visibility_get": {
    method: "get",
    path: "/api/v1/runs/{rid}/visibility",
    tags: ["runs"],
    summary: "Run Visibility",
    idempotency: "idempotent",
  },
  "runtime_capabilities_api_v1_runtimes__rid__capabilities_get": {
    method: "get",
    path: "/api/v1/runtimes/{rid}/capabilities",
    tags: ["runtimes"],
    summary: "Runtime Capabilities",
    idempotency: "idempotent",
  },
  "runtime_catalog_api_v1_runtimes__rid__catalog_get": {
    method: "get",
    path: "/api/v1/runtimes/{rid}/catalog",
    tags: ["runtimes"],
    summary: "Runtime Catalog",
    idempotency: "idempotent",
  },
  "runtime_compatibility_api_v1_runtimes_compatibility_get": {
    method: "get",
    path: "/api/v1/runtimes/compatibility",
    tags: ["runtimes"],
    summary: "Runtime Compatibility",
    idempotency: "idempotent",
  },
  "sandbox_provision_api_v1_sandbox_provision_post": {
    method: "post",
    path: "/api/v1/sandbox/provision",
    tags: ["sandbox"],
    summary: "Sandbox Provision",
    idempotency: "non_idempotent",
  },
  "sandbox_self_check_api_v1_sandbox_self_check_post": {
    method: "post",
    path: "/api/v1/sandbox/self-check",
    tags: ["sandbox"],
    summary: "Sandbox Self Check",
    idempotency: "non_idempotent",
  },
  "sandbox_status_api_v1_sandbox_status_get": {
    method: "get",
    path: "/api/v1/sandbox/status",
    tags: ["sandbox"],
    summary: "Sandbox Status",
    idempotency: "idempotent",
  },
  "save_clarification_draft_api_v1_tasks__tid__clarification_draft_put": {
    method: "put",
    path: "/api/v1/tasks/{tid}/clarification/draft",
    tags: ["tasks"],
    summary: "Save Clarification Draft",
    idempotency: "idempotent",
  },
  "save_draft_api_v1_workflow_templates__tid__draft_put": {
    method: "put",
    path: "/api/v1/workflow-templates/{tid}/draft",
    tags: ["workflow-templates"],
    summary: "Save Draft",
    idempotency: "idempotent",
  },
  "save_issue_tracker_api_v1_tooling_issue_tracker_put": {
    method: "put",
    path: "/api/v1/tooling/issue-tracker",
    tags: ["tooling"],
    summary: "Save Issue Tracker",
    idempotency: "idempotent",
  },
  "search_knowledge_api_v1_me_knowledge_search_get": {
    method: "get",
    path: "/api/v1/me/knowledge/search",
    tags: ["memory"],
    summary: "Search Knowledge",
    idempotency: "idempotent",
  },
  "search_memory_api_v1_me_memory_search_get": {
    method: "get",
    path: "/api/v1/me/memory/search",
    tags: ["memory"],
    summary: "Search Memory",
    idempotency: "idempotent",
  },
  "session_reset_api_v1_runs__rid__session_reset_post": {
    method: "post",
    path: "/api/v1/runs/{rid}/session-reset",
    tags: ["runs"],
    summary: "Session Reset",
    idempotency: "non_idempotent",
  },
  "set_default_runtime_api_v1_runtimes_default_put": {
    method: "put",
    path: "/api/v1/runtimes/default",
    tags: ["runtimes"],
    summary: "Set Default Runtime",
    idempotency: "idempotent",
  },
  "set_freeze_api_v1_control_freeze_post": {
    method: "post",
    path: "/api/v1/control/freeze",
    tags: ["governance"],
    summary: "Set Freeze",
    idempotency: "non_idempotent",
  },
  "set_plan_seed_api_v1_tasks__task_id__plan_seed_post": {
    method: "post",
    path: "/api/v1/tasks/{task_id}/plan-seed",
    tags: ["workflow-templates"],
    summary: "Set Plan Seed",
    idempotency: "non_idempotent",
  },
  "set_reviewers_api_v1_tasks__tid__reviewers_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/reviewers",
    tags: ["findings"],
    summary: "Set Reviewers",
    idempotency: "non_idempotent",
  },
  "set_role_rsi_api_v1_roles__slug__rsi_put": {
    method: "put",
    path: "/api/v1/roles/{slug}/rsi",
    tags: ["rsi"],
    summary: "Set Role Rsi",
    idempotency: "idempotent",
  },
  "set_workflow_weight_api_v1_tasks__tid__workflow_weight_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/workflow-weight",
    tags: ["workflow"],
    summary: "Set Workflow Weight",
    idempotency: "non_idempotent",
  },
  "similar_lessons_api_v1_lessons__lid__similar_get": {
    method: "get",
    path: "/api/v1/lessons/{lid}/similar",
    tags: ["memory"],
    summary: "Similar Lessons",
    idempotency: "idempotent",
  },
  "skill_compat_api_v1_skills__sid__compat_get": {
    method: "get",
    path: "/api/v1/skills/{sid}/compat",
    tags: ["tooling"],
    summary: "Skill Compat",
    idempotency: "idempotent",
  },
  "skill_versions_api_v1_skills__sid__versions_get": {
    method: "get",
    path: "/api/v1/skills/{sid}/versions",
    tags: ["tooling"],
    summary: "Skill Versions",
    idempotency: "idempotent",
  },
  "skip_clarification_api_v1_tasks__tid__clarification_skip_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/clarification/skip",
    tags: ["tasks"],
    summary: "Skip Clarification",
    idempotency: "non_idempotent",
  },
  "snapshot_gc_api_v1_roles__slug__versions_gc_post": {
    method: "post",
    path: "/api/v1/roles/{slug}/versions/gc",
    tags: ["rsi"],
    summary: "Snapshot Gc",
    idempotency: "non_idempotent",
  },
  "start_clarification_api_v1_tasks__tid__clarification_start_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/clarification/start",
    tags: ["tasks"],
    summary: "Start Clarification",
    idempotency: "non_idempotent",
  },
  "start_run_api_v1_runs_post": {
    method: "post",
    path: "/api/v1/runs",
    tags: ["runs"],
    summary: "Start Run",
    idempotency: "idempotent",
  },
  "stop_cycles_api_v1_operations_cycles_stop_post": {
    method: "post",
    path: "/api/v1/operations/cycles/stop",
    tags: ["operations"],
    summary: "Stop Cycles",
    idempotency: "non_idempotent",
  },
  "stop_publishing_api_v1_operations_publishing_stop_post": {
    method: "post",
    path: "/api/v1/operations/publishing/stop",
    tags: ["operations"],
    summary: "Stop Publishing",
    idempotency: "non_idempotent",
  },
  "submit_cycle_split_plan_api_v1_workflows__wid__cycle_split_plans_post": {
    method: "post",
    path: "/api/v1/workflows/{wid}/cycle-split-plans",
    tags: ["workflow"],
    summary: "Submit Cycle Split Plan",
    idempotency: "non_idempotent",
  },
  "submit_finding_api_v1_tasks__tid__findings__fid__submit_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/findings/{fid}/submit",
    tags: ["findings"],
    summary: "Submit Finding",
    idempotency: "non_idempotent",
  },
  "submit_job_route_api_v1_jobs_post": {
    method: "post",
    path: "/api/v1/jobs",
    tags: ["jobs"],
    summary: "Submit Job Route",
    idempotency: "keyed",
  },
  "submit_step_api_v1_workflows__wid__steps__sid__submit_post": {
    method: "post",
    path: "/api/v1/workflows/{wid}/steps/{sid}/submit",
    tags: ["workflow"],
    summary: "Submit Step",
    idempotency: "non_idempotent",
  },
  "submit_task_api_v1_tasks__tid__submit_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/submit",
    tags: ["tasks"],
    summary: "Submit Task",
    idempotency: "non_idempotent",
  },
  "submit_working_set_api_v1_slices__sid__working_set_post": {
    method: "post",
    path: "/api/v1/slices/{sid}/working-set",
    tags: ["workflow"],
    summary: "Submit Working Set",
    idempotency: "non_idempotent",
  },
  "suite_status_api_v1_rsi_suite_status_get": {
    method: "get",
    path: "/api/v1/rsi/suite/status",
    tags: ["rsi"],
    summary: "Suite Status",
    idempotency: "idempotent",
  },
  "switch_version_api_v1_roles__slug__versions__version__switch_post": {
    method: "post",
    path: "/api/v1/roles/{slug}/versions/{version}/switch",
    tags: ["rsi"],
    summary: "Switch Version",
    idempotency: "non_idempotent",
  },
  "task_activities_api_v1_tasks__tid__activities_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/activities",
    tags: ["tasks"],
    summary: "Task Activities",
    idempotency: "idempotent",
  },
  "task_bids_api_v1_tasks__tid__bids_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/bids",
    tags: ["tasks"],
    summary: "Task Bids",
    idempotency: "idempotent",
  },
  "task_config_snapshot_api_v1_tasks__tid__config_snapshot_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/config-snapshot",
    tags: ["tasks"],
    summary: "Task Config Snapshot",
    idempotency: "idempotent",
  },
  "task_diff_api_v1_tasks__tid__diff_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/diff",
    tags: ["tasks"],
    summary: "Task Diff",
    idempotency: "idempotent",
  },
  "task_events_api_v1_tasks__tid__events_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/events",
    tags: ["event-log"],
    summary: "Task Events",
    idempotency: "idempotent",
  },
  "task_role_states_api_v1_tasks__tid__role_states_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/role-states",
    tags: ["tasks"],
    summary: "Task Role States",
    idempotency: "idempotent",
  },
  "task_role_states_batch_api_v1_tasks_role_states_get": {
    method: "get",
    path: "/api/v1/tasks/role-states",
    tags: ["tasks"],
    summary: "Task Role States Batch",
    idempotency: "idempotent",
  },
  "task_status_summary_api_v1_tasks_status_summary_get": {
    method: "get",
    path: "/api/v1/tasks/status-summary",
    tags: ["tasks"],
    summary: "Task Status Summary",
    idempotency: "idempotent",
  },
  "task_timeline_api_v1_tasks__tid__timeline_get": {
    method: "get",
    path: "/api/v1/tasks/{tid}/timeline",
    tags: ["tasks"],
    summary: "Task Timeline",
    idempotency: "idempotent",
  },
  "terminate_workflow_api_v1_operations_workflows__wid__terminate_post": {
    method: "post",
    path: "/api/v1/operations/workflows/{wid}/terminate",
    tags: ["operations"],
    summary: "Terminate Workflow",
    idempotency: "non_idempotent",
  },
  "test_issue_tracker_api_v1_tooling_issue_tracker_test_post": {
    method: "post",
    path: "/api/v1/tooling/issue-tracker/test",
    tags: ["tooling"],
    summary: "Test Issue Tracker",
    idempotency: "non_idempotent",
  },
  "test_mcp_server_api_v1_mcp_servers__mid__test_post": {
    method: "post",
    path: "/api/v1/mcp/servers/{mid}/test",
    tags: ["tooling"],
    summary: "Test Mcp Server",
    idempotency: "non_idempotent",
  },
  "token_summary_api_v1_tokens_get": {
    method: "get",
    path: "/api/v1/tokens",
    tags: ["governance"],
    summary: "Token Summary",
    idempotency: "idempotent",
  },
  "topic_repo_list_api_v1_knowledge_topic_repos_get": {
    method: "get",
    path: "/api/v1/knowledge/topic-repos",
    tags: ["knowledge-repos"],
    summary: "Topic Repo List",
    idempotency: "idempotent",
  },
  "transition_api_v1_runtime_proposals__proposal_id__transition_post": {
    method: "post",
    path: "/api/v1/runtime-proposals/{proposal_id}/transition",
    tags: ["runtime-proposals"],
    summary: "Transition",
    idempotency: "non_idempotent",
  },
  "trigger_api_v1_rsi_roles__slug__trigger_get": {
    method: "get",
    path: "/api/v1/rsi/roles/{slug}/trigger",
    tags: ["rsi"],
    summary: "Trigger",
    idempotency: "idempotent",
  },
  "unarchive_task_api_v1_tasks__tid__unarchive_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/unarchive",
    tags: ["tasks"],
    summary: "Unarchive Task",
    idempotency: "non_idempotent",
  },
  "unclaim_task_api_v1_tasks__tid__unclaim_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/unclaim",
    tags: ["tasks"],
    summary: "Unclaim Task",
    idempotency: "non_idempotent",
  },
  "undo_supersede_api_v1_lessons__lid__undo_supersede_post": {
    method: "post",
    path: "/api/v1/lessons/{lid}/undo-supersede",
    tags: ["memory"],
    summary: "Undo Supersede",
    idempotency: "non_idempotent",
  },
  "update_budget_api_v1_budget_put": {
    method: "put",
    path: "/api/v1/budget",
    tags: ["governance"],
    summary: "Update Budget",
    idempotency: "idempotent",
  },
  "update_draft_api_v1_board_drafts__did__patch": {
    method: "patch",
    path: "/api/v1/board/drafts/{did}",
    tags: ["board"],
    summary: "Update Draft",
    idempotency: "non_idempotent",
  },
  "update_feature_flag_api_v1_features__key__put": {
    method: "put",
    path: "/api/v1/features/{key}",
    tags: ["features"],
    summary: "Update Feature Flag",
    idempotency: "idempotent",
  },
  "update_feature_group_api_v1_features_put": {
    method: "put",
    path: "/api/v1/features",
    tags: ["features"],
    summary: "Update Feature Group",
    idempotency: "idempotent",
  },
  "update_finding_api_v1_tasks__tid__findings__fid__patch": {
    method: "patch",
    path: "/api/v1/tasks/{tid}/findings/{fid}",
    tags: ["findings"],
    summary: "Update Finding",
    idempotency: "non_idempotent",
  },
  "update_lesson_api_v1_lessons__lid__put": {
    method: "put",
    path: "/api/v1/lessons/{lid}",
    tags: ["memory"],
    summary: "Update Lesson",
    idempotency: "idempotent",
  },
  "update_mcp_server_api_v1_mcp_servers__mid__put": {
    method: "put",
    path: "/api/v1/mcp/servers/{mid}",
    tags: ["tooling"],
    summary: "Update Mcp Server",
    idempotency: "idempotent",
  },
  "update_member_api_v1_workspaces__ws_id__members__role_slug__patch": {
    method: "patch",
    path: "/api/v1/workspaces/{ws_id}/members/{role_slug}",
    tags: ["workspaces"],
    summary: "Update Member",
    idempotency: "non_idempotent",
  },
  "update_planning_feedback_status_api_v1_planning_feedback__anomaly_id__status_post": {
    method: "post",
    path: "/api/v1/planning-feedback/{anomaly_id}/status",
    tags: ["planning-feedback"],
    summary: "Update Planning Feedback Status",
    idempotency: "non_idempotent",
  },
  "update_reminder_api_v1_reminders__rid__put": {
    method: "put",
    path: "/api/v1/reminders/{rid}",
    tags: ["reminders"],
    summary: "Update Reminder",
    idempotency: "idempotent",
  },
  "update_role_api_v1_roles__slug__put": {
    method: "put",
    path: "/api/v1/roles/{slug}",
    tags: ["roles"],
    summary: "Update Role",
    idempotency: "idempotent",
  },
  "update_role_avatar_api_v1_roles__slug__avatar_put": {
    method: "put",
    path: "/api/v1/roles/{slug}/avatar",
    tags: ["roles"],
    summary: "Update Role Avatar",
    idempotency: "idempotent",
  },
  "update_role_catalog_api_v1_roles__slug__catalog_put": {
    method: "put",
    path: "/api/v1/roles/{slug}/catalog",
    tags: ["roles"],
    summary: "Update Role Catalog",
    idempotency: "idempotent",
  },
  "update_role_profile_api_v1_roles__slug__profile_put": {
    method: "put",
    path: "/api/v1/roles/{slug}/profile",
    tags: ["roles"],
    summary: "Update Role Profile",
    idempotency: "idempotent",
  },
  "update_role_runtime_api_v1_roles__slug__runtime_put": {
    method: "put",
    path: "/api/v1/roles/{slug}/runtime",
    tags: ["roles"],
    summary: "Update Role Runtime",
    idempotency: "idempotent",
  },
  "update_role_tools_api_v1_roles__slug__tools_put": {
    method: "put",
    path: "/api/v1/roles/{slug}/tools",
    tags: ["roles"],
    summary: "Update Role Tools",
    idempotency: "idempotent",
  },
  "update_runtime_api_v1_runtimes__rid__put": {
    method: "put",
    path: "/api/v1/runtimes/{rid}",
    tags: ["runtimes"],
    summary: "Update Runtime",
    idempotency: "idempotent",
  },
  "update_skill_api_v1_skills__sid__put": {
    method: "put",
    path: "/api/v1/skills/{sid}",
    tags: ["tooling"],
    summary: "Update Skill",
    idempotency: "idempotent",
  },
  "update_task_deliverable_api_v1_tasks__tid__deliverables__did__patch": {
    method: "patch",
    path: "/api/v1/tasks/{tid}/deliverables/{did}",
    tags: ["tasks"],
    summary: "Update Task Deliverable",
    idempotency: "non_idempotent",
  },
  "update_task_knowledge_api_v1_tasks__tid__knowledge__kid__patch": {
    method: "patch",
    path: "/api/v1/tasks/{tid}/knowledge/{kid}",
    tags: ["tasks"],
    summary: "Update Task Knowledge",
    idempotency: "non_idempotent",
  },
  "update_workspace_api_v1_workspaces__ws_id__patch": {
    method: "patch",
    path: "/api/v1/workspaces/{ws_id}",
    tags: ["workspaces"],
    summary: "Update Workspace",
    idempotency: "non_idempotent",
  },
  "update_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__patch": {
    method: "patch",
    path: "/api/v1/workspaces/{ws_id}/knowledge/{kid}",
    tags: ["workspaces"],
    summary: "Update Workspace Knowledge",
    idempotency: "non_idempotent",
  },
  "validate_clarification_draft_api_v1_tasks__tid__clarification_draft_validate_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/clarification/draft/validate",
    tags: ["tasks"],
    summary: "Validate Clarification Draft",
    idempotency: "non_idempotent",
  },
  "validate_draft_api_v1_board_drafts_validate_post": {
    method: "post",
    path: "/api/v1/board/drafts/validate",
    tags: ["board"],
    summary: "Validate Draft",
    idempotency: "non_idempotent",
  },
  "validate_template_api_v1_workflow_templates__tid__validate_post": {
    method: "post",
    path: "/api/v1/workflow-templates/{tid}/validate",
    tags: ["workflow-templates"],
    summary: "Validate Template",
    idempotency: "non_idempotent",
  },
  "verify_release_api_v1_workflows__wid__releases__release_id__verify_post": {
    method: "post",
    path: "/api/v1/workflows/{wid}/releases/{release_id}/verify",
    tags: ["evidence-release"],
    summary: "Verify Release",
    idempotency: "non_idempotent",
  },
  "version_diff_api_v1_roles__slug__versions__version__diff_get": {
    method: "get",
    path: "/api/v1/roles/{slug}/versions/{version}/diff",
    tags: ["rsi"],
    summary: "Version Diff",
    idempotency: "idempotent",
  },
  "version_performance_api_v1_roles__slug__versions__version__performance_get": {
    method: "get",
    path: "/api/v1/roles/{slug}/versions/{version}/performance",
    tags: ["rsi"],
    summary: "Version Performance",
    idempotency: "idempotent",
  },
  "versions_api_v1_workflow_templates__tid__versions_get": {
    method: "get",
    path: "/api/v1/workflow-templates/{tid}/versions",
    tags: ["workflow-templates"],
    summary: "Versions",
    idempotency: "idempotent",
  },
  "versions_duplicates_api_v1_roles__slug__versions_duplicates_get": {
    method: "get",
    path: "/api/v1/roles/{slug}/versions/duplicates",
    tags: ["rsi"],
    summary: "Versions Duplicates",
    idempotency: "idempotent",
  },
  "versions_purge_api_v1_roles__slug__versions_purge_post": {
    method: "post",
    path: "/api/v1/roles/{slug}/versions/purge",
    tags: ["rsi"],
    summary: "Versions Purge",
    idempotency: "non_idempotent",
  },
  "versions_summary_api_v1_roles__slug__versions_summary_get": {
    method: "get",
    path: "/api/v1/roles/{slug}/versions/summary",
    tags: ["rsi"],
    summary: "Versions Summary",
    idempotency: "idempotent",
  },
  "withdraw_delegation_api_v1_tasks__tid__delegation_withdraw_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/delegation/withdraw",
    tags: ["tasks"],
    summary: "Withdraw Delegation",
    idempotency: "non_idempotent",
  },
  "withdraw_finding_api_v1_tasks__tid__findings__fid__withdraw_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/findings/{fid}/withdraw",
    tags: ["findings"],
    summary: "Withdraw Finding",
    idempotency: "non_idempotent",
  },
  "withdraw_task_mention_api_v1_tasks__tid__mentions__mention_id__withdraw_post": {
    method: "post",
    path: "/api/v1/tasks/{tid}/mentions/{mention_id}/withdraw",
    tags: ["tasks"],
    summary: "Withdraw Task Mention",
    idempotency: "non_idempotent",
  },
  "workspace_diff_api_v1_workspaces__ws_id__diff_get": {
    method: "get",
    path: "/api/v1/workspaces/{ws_id}/diff",
    tags: ["workspaces"],
    summary: "Workspace Diff",
    idempotency: "idempotent",
  },
  "workspace_tree_api_v1_workspaces__ws_id__tree_get": {
    method: "get",
    path: "/api/v1/workspaces/{ws_id}/tree",
    tags: ["workspaces"],
    summary: "Workspace Tree",
    idempotency: "idempotent",
  },
  "write_instruction_api_v1_me_instruction_post": {
    method: "post",
    path: "/api/v1/me/instruction",
    tags: ["memory"],
    summary: "Write Instruction",
    idempotency: "non_idempotent",
  },
  "write_note_api_v1_me_notes_post": {
    method: "post",
    path: "/api/v1/me/notes",
    tags: ["memory"],
    summary: "Write Note",
    idempotency: "non_idempotent",
  },
} as const satisfies Record<ApiOperationId, ApiOperationMeta>;

export interface OperationInput<T extends ApiOperationId> {
  path?: OperationPathParams[T];
  query?: OperationQueryParams[T];
  body?: OperationRequestBodies[T];
  headers?: Record<string, string>;
  signal?: AbortSignal;
}

export class GeneratedApiError extends Error {
  readonly status: number;
  readonly detail: unknown;

  constructor(status: number, statusText: string, detail: unknown) {
    const rendered = typeof detail === "string" ? detail : JSON.stringify(detail);
    super(`${status} ${statusText}${rendered ? `: ${rendered}` : ""}`);
    this.name = "GeneratedApiError";
    this.status = status;
    this.detail = detail;
  }
}

export interface GeneratedClientOptions {
  baseUrl?: string;
  fetch?: typeof fetch;
  headers?: Record<string, string>;
}

export function createGeneratedClient(options: GeneratedClientOptions = {}) {
  const baseUrl = options.baseUrl ?? "";
  const fetchImpl: typeof fetch = options.fetch
    ?? ((input: RequestInfo | URL, init?: RequestInit) => fetch(input, init));
  return {
    operations: API_OPERATIONS,
    async call<T extends ApiOperationId>(
      operationId: T,
      input: OperationInput<T> = {},
    ): Promise<OperationResponses[T]> {
      const meta = API_OPERATIONS[operationId];
      let url: string = meta.path;
      const pathValues = (input.path ?? {}) as unknown as Record<string, unknown>;
      url = url.replace(/\{([^}]+)\}/g, (_match, name: string) =>
        encodeURIComponent(String(pathValues[name] ?? "")));
      const queryValues = input.query as unknown as Record<string, unknown> | undefined;
      if (queryValues) {
        const params = new URLSearchParams();
        for (const [key, value] of Object.entries(queryValues)) {
          if (value === undefined || value === null) continue;
          if (Array.isArray(value)) {
            for (const item of value) params.append(key, String(item));
          } else {
            params.append(key, String(value));
          }
        }
        const query = params.toString();
        if (query) url += `?${query}`;
      }
      const headers = new Headers(options.headers);
      if (input.headers) {
        for (const [key, value] of Object.entries(input.headers)) {
          headers.set(key, value);
        }
      }
      let body: BodyInit | undefined;
      if (input.body !== undefined) {
        if (typeof FormData !== "undefined" && input.body instanceof FormData) {
          body = input.body;
        } else {
          headers.set("Content-Type", "application/json");
          body = JSON.stringify(input.body);
        }
      }
      const response = await fetchImpl(`${baseUrl}${url}`, {
        method: meta.method.toUpperCase(),
        headers,
        body,
        signal: input.signal,
      });
      if (!response.ok) {
        let detail: unknown = undefined;
        const raw = await response.text().catch(() => "");
        if (raw) {
          try {
            detail = JSON.parse(raw);
          } catch {
            detail = raw;
          }
        }
        throw new GeneratedApiError(response.status, response.statusText, detail);
      }
      if (response.status === 204) return undefined as OperationResponses[T];
      const contentType = response.headers.get("content-type") ?? "";
      if (contentType.includes("application/json")) {
        return (await response.json()) as OperationResponses[T];
      }
      if (contentType.startsWith("text/")) {
        return (await response.text()) as unknown as OperationResponses[T];
      }
      if (contentType.includes("event-stream")) {
        return response as unknown as OperationResponses[T];
      }
      return (await response.blob()) as unknown as OperationResponses[T];
    },
  };
}

export type GeneratedClient = ReturnType<typeof createGeneratedClient>;

// OpenAPI info: {"title": "Anvil", "version": "1.89.1"}
