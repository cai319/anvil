"""Ticket #188: split the OpenAPI contract models into a package by domain.

The refactor moves model classes out of the ~2k-line ``anvil.api_models``
module into ``anvil.api_models.<domain>`` while the legacy import path keeps
exposing every public model, so route registration does not change.

The generated OpenAPI document must stay byte-for-byte identical (canonical
JSON). The digest below was captured from the pre-split module through the
existing ``dev/backend/dump_openapi.py`` seam (328 paths / 293 schemas).
"""
from __future__ import annotations

import hashlib
import importlib
import json
import pkgutil
from pathlib import Path

from anvil import api_models

# sha256 of canonical JSON (sort_keys=True, compact separators) dumped before
# the split. A mismatch means a model, field, route, or schema changed.
# Re-captured for v1.72.1: version-pinned `info.version` only (no model or
# route changes in this release).
# Re-captured for the #233 merge: GET /tasks/{tid}/workflow-weight, weight
# authorities schemas, and roster/verifier field additions.
# Re-captured for the #229 merge: added POST /workflows/{wid}/reject
# (contract revision rejection); no model renames, only the new route.
# Re-captured for #221: added GET /runs/{rid}/context-packet (Context Packet).
# Re-captured for #234: SandboxJobOut gains sandbox_tier/poc_job_id plus
# workflow/slice/cycle/loop/run/attempt coordinate fields (additive).
# Re-captured for #224: added context-slot bind/decision/list/reap routes.
# Re-captured for #223: added entry-material delivery/read, Working Set submit
# and Working Set binding routes.
# Re-captured for #222: added GET /runs/{rid}/visibility (typed projection).
# Re-captured for #225: added task reply + mention reply routes and the
# MentionReplyIn/MentionReplyOut schemas.
# Re-captured for #226: added candidate registration/list, separated
# Agent/Acceptance evidence, and release/verify routes.
# Re-captured for #231: EventLedgerRowOut publishes canonical coordinates and
# manifest_schema_version is exposed on ContextManifestOut (additive fields).
# Re-captured for #227: canonical API/CLI switch (GET /system/meta, canonical
# logical_step_id/loop_item_id/meeple_role_binding public fields).
# Re-captured for v1.80.0 (#242): version-pinned `info.version` only; no model
# or route changes in the release ticket.
# Re-captured for the post-1.80 draft preflight: POST /board/drafts/validate.
# Re-captured for v1.80.1/v1.80.2/v1.80.3/v1.80.5/v1.80.6: version-pinned `info.version` only;
# no model or route changes in these patches.
# Re-captured for #267: LessonOut lifecycle fields + GET /lessons/health.
# Re-captured for #268: POST /lessons/{lid}/archive and /restore.
# Re-captured for #269: LessonOut recall_count/last_recall_at (additive).
# Re-captured for #270: GET /lessons/{lid}/similar, approve body replaces_lesson_id.
# Re-captured for v1.80.7: version-pinned `info.version` only; no model or
# route changes in the release bump.
# Re-captured for v1.80.8: version-pinned `info.version` only; clarify recovery
# and wording changes add no model or route changes.
# Re-captured for the shared-lessons review fixes: LessonOut.source_repo, the
# GET /lessons lifecycle query parameter, and typed archive/restore responses.
# Re-captured for the workflow-template review fixes: POST
# /workflow-templates/{tid}/migrate-v2 now returns a typed WorkflowTemplateOut.
# Re-captured for v1.80.9: version-pinned `info.version` only; template page
# restoration, loop criteria and Meeple panel changes add no model/routes.
# Re-captured for v1.80.10: version-pinned `info.version` only; UI token layer
# and audit tooling add no model/routes.
# Recaptured for v1.81: the clarification brief endpoint description now
# documents the failed-planner source handling.
# Re-captured for v1.81.0: version-pinned `info.version` only; the release bump
# adds no model or route changes.
# Re-captured for v1.81.1: version-pinned `info.version` only; the role-state
# fix touches no model or route.
# Re-captured for v1.81.2: version-pinned `info.version` only; the unlimited
# rework default changes no model or route.
# Re-captured for v1.81.3: version-pinned `info.version` only; delegation dedupe,
# title fallback and orphan cleanup change no model or route.
# Re-captured for v1.81.4: version-pinned `info.version` only; the graph
# delegation lane and template stripping change no model or route.
# Re-captured for #287: additive awaiting_human/awaiting_human_reason fields on
# TaskOut; no status values or routes change.
# Re-captured for #291: additive accepts_task flag on WorkflowStepOut; no
# status values or routes change.
# Re-captured for v1.81.5: version-pinned `info.version` only.
# Re-captured for v1.81.6: version-pinned `info.version` only; lobby UI and
# human team-task submit fix add no model or route.
# Re-captured for v1.81.7: additive InboxItemOut task_title/actor/actor_kind
# fields plus version-pinned `info.version`; no route or status change.
# Re-captured for v1.81.8: additive InboxOut.notice_count, POST /inbox/ack and
# version-pinned `info.version`; no status values change.
# Re-captured for H11: additive GET /hitl/metrics (HitlMetricsOut); no status
# values or existing models change.
# Re-captured for H2: FindingOut.evidence plus FindingIn/Patch evidence fields
# (additive) and the terminal `withdrawn` FindingStatusLiteral value; the new
# correction routes reuse FindingOut so RESPONSE_MODELS stays at 298.
# Re-captured for H6: additive POST /tasks/{tid}/findings/batch/preview and
# /batch/confirm plus FindingBatchIn/FindingBatchItemOut/FindingBatchOut. The
# routes use response_model, so RESPONSE_MODELS stays at 298.
# Re-captured for H8: additive PATCH /tasks/{tid}/mentions/{mention_id} and
# POST /tasks/{tid}/mentions/{mention_id}/withdraw, both reusing TaskOut so
# RESPONSE_MODELS stays at 298.
# Re-captured for H9: ReviewIn gains rework_targets / acceptance_criteria
# (structured final-review rework contract; additive only).
# Re-captured for the HITL review fixes: additive HumanTodo read/act routes
# (HumanTodoOut/HumanTodosOut/HumanTodoAckOut), FindingBatchOut.preview_id,
# InboxItemOut todo/evidence/history fields and FindingBatchIn.preview_id.
# Re-captured for v1.83.0: version-pinned `info.version` only; the HITL
# governance review fixes add no route or schema changes beyond the note above.
# Re-captured for v1.83.1: version-pinned `info.version` only; the inbox ack
# cache-invalidation fix is frontend-only.
# Recaptured for ticket 05: TimelineEventOut gains additive thread_id/reply_to
# (threaded replies read model); no route or response-model count change.
# Recaptured again after merging ticket 06 (message-level edit/withdraw).
# Recaptured for v1.83.2: version-pinned `info.version` only; the mention
# delivery contract adds event-catalog payload fields, not routes or models.
# Re-captured for v1.83.3: version-pinned `info.version` only; the deliverable
# contract adds the completeness/entries/archive routes above.
# Re-captured for v1.83.4: version-pinned `info.version` only; declaring
# conservation and the .mcp.json projection ignore add no routes or models.
# Re-captured for v1.83.5: version-pinned `info.version` only; the inbox
# adapter adds no routes or response models.
# Re-captured for v1.83.6: version-pinned `info.version` only; the human-wait
# signal catalogue is a backend refactor with no route or model changes.
# Re-captured for v1.83.7: version-pinned `info.version` only; canonical Slice
# progress and mirror reconciliation add no routes or models.
# Re-captured for v1.83.8: version-pinned `info.version` only; child-result
# handoff routing adds no routes or models.
# Re-captured for the Slice execution summary: WorkflowSlicesOut gains
# done_count/total_count/aggregate_status (additive response fields).
# Re-captured again for WorkflowOut's additive progress fields.
# Re-captured for v1.83.9: version-pinned `info.version` only; the HumanTodo
# inbox cutover removes no routes or response models.
# Re-captured for #302: additive POST /tasks/{tid}/delegation/withdraw and
# /delegation/accept-covered plus DelegationCloseoutIn; no existing routes or
# response models change.
# Re-captured after merging #301: additive RunOut.failure_log_tail_ref plus the
# #302 routes above; no route renamed and no response model removed.
# Re-captured for #303: additive GET /control/dispatch-decision with
# DispatchDecisionOut; no existing route, field or behavior removed.
# Re-captured for #306: ClaimIn gains an optional work_class (execution/
# closeout/verification); no route or response model is added or removed.
# Re-captured for #308: additive GET /control/runtime-circuits and
# POST /control/runtime-circuits/{runtime_id}/resume with RuntimeCircuitsOut and
# RuntimeCircuitResumeOut; no existing route, field or behavior removed.
# Re-captured for v1.84.1: version-pinned `info.version` + the review route +
# the feature-flag `meta` counters.
# Re-captured for v1.84.0: version-pinned `info.version` only; no model or
# route changes in the release bump.
# Re-captured for #326: additive read-only GET /lessons/consolidation/dry-run;
# no existing route or model changes.
# Re-captured for #327: additive POST /lessons/consolidation/apply; no existing
# route or model changes.
# Re-captured for the code-review fixes: typed dry-run/apply/undo-supersede
# response models (schemas only; no route changes).
# Re-captured for ticket 03: additive GET /tasks/{tid}/evaluations with the
# TaskEvaluationsOut/RoleEvaluationOut schemas; no existing route or model
# changes.
# Re-captured for ticket 07: additive GET /roles/{slug}/evaluations with the
# RoleEvaluationAggregateOut schema family; no existing route or model changes.
# Re-captured for ticket 08: additive POST /evaluations/{evaluation_id}/
# annotations with RoleEvaluationAnnotationOut, plus human_score/delta and the
# typed human_annotation field on RoleEvaluationOut.
# Re-captured for #331: additive GET/POST /roles/{slug}/publish (draft vs
# published pointer) plus published/draft fields on the version summary.
# Re-captured for #337: additive run snapshot fields on RunOut (pinned version,
# manifest digest and status); no route or request-model changes.
# Re-captured for #339: additive WorkflowOut role_snapshot_map/status,
# RoleEvaluationOut.role_snapshot_status and aggregate excluded_unpinned; no
# route or response-model count change.
# Re-captured for #344: POST /roles/{slug}/versions/gc (+1 documented response).
# Re-captured for #343: additive operator status/stop/resume, workflow
# pause/terminate and role rollback routes (+8 models).
# Re-captured for #345 / v1.85.1: retrieval-pinning schema and version surfaces.
# Re-captured for #348: clarification ledger read API (+1 route/model).
# Re-captured for #349: clarification answers (chosen option, recommendation
# acceptance, unlinked count) added to the ledger read model.
# Re-captured for #352: dimension coverage and strict coverage warnings added
# to the clarification ledger summary.
# Re-captured for #354: task-level clarification metrics added to the ledger
# read model and clarification summary.
# Re-captured for the clarification-ledger review fixes: summary brief/
# assumption/risk changes, per-round brief_changes and unattached brief deltas
# are now documented response fields (additive).
# Re-captured for v1.85.2 version surfaces.
# Re-captured for v1.85.3 version surfaces.
# Re-captured for v1.86.0 version surfaces.
# Re-captured for v1.86.1: termination eligibility on task evaluations.
# Re-captured for v1.87.1 context-fit remediation: additive GET /tokens
# breakdown/top_runs/metrics query fields, plus version-pinned info.version.
# Re-captured for v1.87.2 version bump: info.version only.
# Re-captured for v1.87.3 version bump: info.version only.
# Re-captured for v1.87.4 version bump: info.version only (WaitFacts additive
# response fields were already pinned by #433).
# Re-captured for #455: additive SystemMetricsOut sections (scheduler/SSE/
# delivery-queue totals+retries/database+WAL sizes); no route changes.
# Re-captured for #462: additive ClarificationCoverageOut on clarification
# state + ledger summary (measurable coverage read model).
# Re-captured for #468: additive GET /system/invariants with
# InvariantAuditOut/InvariantViolationOut (read-only invariant audit).
OPENAPI_SHA256 = "d07c111e11b39115f3b7695ad802ab366bd7d64bb6328f6ca9eb1e3155882a97"

MAX_DOMAIN_MODULE_LINES = 700
MIN_DOMAIN_MODULES = 12

# Names that were reachable on the flat module and must remain reachable on the
# package. Includes names that the flat module re-imported from ``anvil.schemas``.
LEGACY_SURFACE = (
    "ApiModel",
    "ContractRouter",
    "RESPONSE_MODELS",
    "ActivityOut",
    "PlannerRunOut",
    "TaskDeliverablesOut",
    "InboxOut",
    "ActionCardOut",
    "CheckLedgerReportOut",
    "StepPacketOut",
    "MeOut",
    "NoteOut",
    "KnowledgeCardOut",
    "ChannelOut",
    "TickOut",
    "RunResetOut",
    "SandboxJobOut",
    "RoleVersionOut",
    "RuntimeProposalOut",
    "WorkflowTemplateOut",
    "EventsStatsOut",
    "RsiCandidateOut",
    # Re-imported from anvil.schemas by the flat module.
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


def _domain_module_names() -> list[str]:
    return sorted(
        info.name
        for info in pkgutil.iter_modules(api_models.__path__)
        if not info.name.startswith("_")
    )


def test_legacy_entry_point_is_a_package_split_by_domain():
    assert hasattr(api_models, "__path__"), "anvil.api_models must be a package"
    assert len(_domain_module_names()) >= MIN_DOMAIN_MODULES


def test_no_single_module_is_a_god_module():
    package_dir = Path(api_models.__file__).parent
    sizes = {
        path.name: len(path.read_text(encoding="utf-8").splitlines())
        for path in package_dir.glob("*.py")
    }
    oversized = {name: n for name, n in sizes.items() if n > MAX_DOMAIN_MODULE_LINES}
    assert oversized == {}, f"modules over {MAX_DOMAIN_MODULE_LINES} lines: {oversized}"


def test_every_domain_model_is_reexported_from_the_legacy_path():
    exported: list[tuple[str, str, object]] = []
    for module_name in _domain_module_names():
        module = importlib.import_module(f"anvil.api_models.{module_name}")
        for name, value in vars(module).items():
            if name.startswith("_"):
                continue
            if getattr(value, "__module__", None) == module.__name__:
                exported.append((module_name, name, value))
            elif getattr(value, "__module__", "").startswith(module.__name__):
                exported.append((module_name, name, value))

    assert exported, "no models found in domain modules"
    missing = [
        f"{module_name}.{name}"
        for module_name, name, value in exported
        if getattr(api_models, name, None) is not value
    ]
    assert missing == [], f"not re-exported from anvil.api_models: {missing}"


def test_legacy_surface_still_resolves():
    for name in LEGACY_SURFACE:
        assert getattr(api_models, name, None) is not None, name


def test_response_registry_is_unchanged():
    # Recaptured for #267: GET /lessons/health (+1 documented response).
    # Recaptured for #270: GET /lessons/{lid}/similar (+1 documented response).
    # Recaptured for the review fixes: POST /lessons/{lid}/archive and
    # POST /lessons/{lid}/restore now return a typed LessonOut (+2).
    # Recaptured for the workflow-template review fixes: migrate-v2 now
    # returns a typed WorkflowTemplateOut (+1).
    # Recaptured for v1.81.8: POST /inbox/ack returns InboxAckOut (+1).
    # Recaptured for H11: GET /hitl/metrics returns HitlMetricsOut (+1).
    # Recaptured for the HITL review fixes: the four HumanTodo routes (+4).
    # Recaptured for the deliverable contract: completeness/entries/archive (+3).
    # Recaptured for #303: GET /control/dispatch-decision (+1).
    # Recaptured for #308: runtime circuit status + manual resume (+2).
    # Recaptured for #326/#327: consolidation dry-run, apply and undo-supersede
    # responses are now typed (+3).
    # Recaptured for v1.84.1: POST /lessons/consolidation/review (+1).
    # Recaptured for v1.85: RSI status/backfill (+2).
    # Recaptured for ticket 07: GET /roles/{slug}/evaluations (+1).
    # Recaptured for #331: GET/POST /roles/{slug}/publish (+2).
    # Recaptured for #344: POST /roles/{slug}/versions/gc (+1).
    # Recaptured for #343: operator status/stop/resume and workflow
    # pause/terminate plus role rollback (+8).
    # Recaptured for #348: GET /tasks/{tid}/clarification/ledger (+1).
    # Recaptured for v1.87.3: POST /human-todos/{todo_id}/dismiss (+1).
    # Recaptured for #453: POST /jobs, GET /jobs, GET /jobs/{job_id},
    # POST /jobs/{job_id}/retry (+4).
    # Recaptured for #459: POST /tasks/{tid}/clarification/questions/accept
    # returns ClarificationStateOut (+1).
    # Recaptured for #461: POST /tasks/{tid}/clarification/questions/resolve
    # returns ClarificationStateOut (+1).
    # Recaptured for v1.87.7: removed POST /tasks/{tid}/issue-board/enable (-1).
    # POST /human-todos/{todo_id}/recover uses the existing HumanTodoOut.
    # PUT /features atomically updates a feature group (+1).
    assert len(api_models.RESPONSE_MODELS) == 336


def test_generated_openapi_json_is_identical_to_pre_split(app):
    spec = app.openapi()
    canonical = json.dumps(
        spec, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    assert hashlib.sha256(canonical.encode("utf-8")).hexdigest() == OPENAPI_SHA256
