"""Single-writer inventory for runtime state tables (v1.70 P2-1 / #164).

This module is the in-repo, machine-checkable answer to "which module is the
authoritative writer for this state table?". It exists because the same runtime
state is currently reachable from several modules; the inventory makes the
intended boundary explicit and lets ``tests/test_state_writer_map.py`` fail when
a required table disappears from the map or when an adapter module (``api/``)
starts writing state rows directly instead of going through a service.

Scope note (keep this honest):

* **Slice is a canonical execution fact (#474).** Flat Step Slices live in
  ``workflow_slices`` (no ``cycle_id``); ``workflow_steps`` is a same-transaction
  compatibility projection updated only through ``services.workflow_state``.
  Cycle is an iteration of a Loop planning item; Loop is a planning mode, not an
  execution table.
* The map names the **canonical** writer for each table's lifecycle/status
  facts. Every runtime writer of a declared state column goes through the
  canonical module(s) listed here; ``db/`` is exempt only for migrations and
  bootstrap. Remaining compatibility writers are enumerated explicitly in
  ``DIRECT_WRITE_EXCEPTIONS`` (never in ``api/``) and are removal-tracked; they
  do not replace the canonical owner.
* v1.71 #183 consolidated every ``runs`` write into ``services.runs``
  (migrations excepted); #184 did the same for ``workflows`` /
  ``workflow_steps`` via ``services.workflow_state``; #474 made
  ``workflow_slices`` canonical with ``workflow_steps`` as its projection.
* Reconcile reporting is read-only. Repairs run only through the human
  ``POST /api/v1/system/reconcile/repair`` endpoint (see
  ``services/reconcile.repair``), never from the scheduler tick.
"""
from __future__ import annotations

# Tables whose lifecycle/status must have a declared authoritative writer.
REQUIRED_STATE_TABLES: tuple[str, ...] = (
    "tasks",
    "task_role_claims",
    "task_dispatches",
    "task_reviewers",
    "workflows",
    "workflow_steps",
    "runs",
    "run_subagents",
    "role_sessions",
    "role_task_sessions",
    "context_slots",
    "wake_requests",
    "leases",
    "delegation_requests",
    "gate_packets",
    "decisions",
    "decision_requests",
    "knowledge_completion_jobs",
    "task_starvation",
    "task_blockage",
    "sandbox_instances",
    "sandbox_jobs",
    "context_manifests",
    "sessions",
    "settings",
    # Shared-lesson lifecycle / recall counters (#265)
    "lessons",
    "activities",
    "events",
    "audit",
    # v1.8x execution / plan / workset / evidence state (#237)
    "workflow_slices",
    "cycle_split_plans",
    "cycles",
    "cycle_materials",
    "loop_items",
    "work_item_edges",
    "cycle_working_sets",
    "working_set_bindings",
    "entry_material_deliveries",
    "entry_material_reads",
    "candidate_versions",
    "agent_evidence",
    "acceptance_evidence",
    "evidence_releases",
    # v1.85 ticket 03: shadow role execution evaluation (append-only).
    "role_evaluations",
    "role_evaluation_annotations",
    # #331: CAS-protected role publish pointer (published snapshot is the fact).
    "role_publish_pointers",
    # #331/#345: immutable Role snapshots and their pinned retrieval index.
    "role_versions",
    "role_snapshot_knowledge",
    # v1.85.1 #332: RSI observation business-key identity (append-only).
    "rsi_observations",
    # v1.85.2 Clarification Ledger (#348-#354): rounds/questions/answers/deltas.
    "clarification_rounds",
    "clarification_questions",
    "clarification_answers",
    "clarification_brief_deltas",
    # #459: task-scoped question lifecycle records (BriefSession).
    "clarification_question_records",
    # v1.87.5 performance hardening (#444 persistent delivery queue,
    # #451 lesson shadow dedupe cache, #453 unified background jobs).
    "run_deliveries",
    "background_jobs",
    "lesson_consolidation_shadow",
    # #481: structured ReworkPacket and affected physical Slice targets.
    "rework_packets",
    "rework_packet_targets",
    # #505: automatic evidence remediation fallback state.
    "evidence_remediations",
    "evidence_remediation_attempts",
)

# table -> canonical writer(s).
#   writer: dotted module path (optionally ``module.attr``) that owns the fact.
#   fact:   the state/lifecycle columns this writer owns.
#   guard:  the CAS/idempotency rule the writer is required to honour.
#   tests:  invariant tests that pin the behaviour.
STATE_TABLE_WRITERS: dict[str, dict[str, object]] = {
    "tasks": {
        "writer": "anvil.services.tasks.transition_task",
        "modules": ("anvil.services.tasks.transition",),
        "columns": ("status",),
        "state_columns": ("status",),
        "fact": "tasks.status",
        "guard": "CAS via from_statuses; terminal states irreversible; every "
                 "other column goes through update_task_fields in the same module",
        "tests": (
            "tests/test_task_transition.py",
            "tests/api/test_task_state_machine.py",
        ),
    },
    "task_role_claims": {
        "writer": "anvil.services.tasks",
        "fact": "claim status (pending/working/submitted/approved/released)",
        "guard": "status-scoped UPDATE; lease expiry reclaims via governance",
        "tests": (
            "tests/api/test_task_state_machine.py",
            "tests/api/test_delegation.py",
        ),
    },
    "task_dispatches": {
        "writer": "anvil.services.dispatch",
        "fact": "dispatch lifecycle (created/dispatched/returned/...)",
        "guard": "status-scoped UPDATE",
        "tests": (
            "tests/test_dispatch_task.py",
            "tests/api/test_delegation_request.py",
        ),
    },
    "task_reviewers": {
        "writer": "anvil.services.findings",
        "fact": "task reviewer assignment rows (add/remove by findings; task "
                "delete cascades in services.tasks via DIRECT_WRITE_EXCEPTIONS)",
        "guard": "idempotent insert/delete",
        "tests": (
            "tests/test_workflow.py",
            "tests/api/test_issue_board_api.py",
        ),
    },
    "workflows": {
        "writer": "anvil.services.workflow_state.transition_workflow",
        "modules": ("anvil.services.workflow_state",),
        "columns": ("status",),
        "state_columns": ("status",),
        "fact": "workflows.status (running/done/terminated) and lifecycle metadata",
        "guard": "status-scoped CAS via transition_workflow; terminal irreversibility",
        "tests": (
            "tests/test_workflow_state.py",
            "tests/test_workflow.py",
            "tests/test_workflow_lock_critical.py",
            "tests/graph/test_state_cas.py",
        ),
    },
    "workflow_steps": {
        "writer": "anvil.services.workflow_state.transition_step",
        "modules": ("anvil.services.workflow_state",),
        "columns": ("status", "run_id", "lease_id", "fence_token",
                    "recovery_count", "failure_reason", "next_retry_at",
                    "last_cause", "rework_round", "ever_done"),
        "state_columns": ("status", "last_cause", "rework_round",
                          "ever_done"),
        "fact": "compatibility projection of canonical Slice execution state "
                "(flat/loop step view), including #496 monotonic ever_done "
                "and rework observability metadata",
        "guard": "written in the same transaction as workflow_slices by "
                 "workflow_state; legacy raw writes are mirrored by SQLite "
                 "compatibility triggers (ever_done only flips 0->1); "
                 "status-scoped CAS via transition_step; legacy pre-fix "
                 "ever_done backfill only in db/v18x_rework migration",
        "tests": (
            "tests/test_workflow_state.py",
            "tests/test_workflow.py",
            "tests/test_workflow_revision.py",
            "tests/test_workflow_lock_critical.py",
            "tests/test_rework_observability.py",
            "tests/graph/test_state_cas.py",
        ),
    },
    "runs": {
        "writer": "anvil.services.runs.set_status",
        "modules": ("anvil.services.runs",),
        "columns": ("status",),
        "state_columns": ("status",),
        "fact": "runs.status / terminal timestamps",
        "guard": "CAS via from_statuses; terminal states irreversible",
        "tests": (
            "tests/test_runs_lifecycle.py",
            "tests/graph/test_state_cas.py",
            "tests/graph/test_lifecycle_core.py",
            "tests/test_state_writer_map.py",
        ),
    },
    "run_subagents": {
        "writer": "anvil.services.subagent_tracker",
        "fact": "subagent status/interrupt fields",
        "guard": "status-scoped UPDATE",
        "tests": ("tests/test_subagent.py",),
    },
    "role_sessions": {
        "writer": "anvil.services.daemon_common",
        "fact": "role session liveness (alive/dead), busy_since clock and "
                "current run binding",
        "guard": "role-scoped UPDATE; dead sessions cleared by daemon; "
                 "scheduler stall rebase goes through "
                 "daemon_common.rebase_role_session_after_stall",
        "tests": (
            "tests/test_daemon.py",
            "tests/test_lease_outage_resilience.py",
            "tests/graph/test_scheduler.py",
        ),
    },
    "role_task_sessions": {
        "writer": "anvil.services.context_engine",
        "fact": "legacy per-task/slice/stage context slot mirror "
                "(canonical v1.8x binding lives in context_slots; "
                "slice_key/cycle_key columns remain read-compatible)",
        "guard": "slot upsert/clear keyed by role+task+slice+stage; "
                 "v1.8x canonical writes go through services/session_slots; "
                 "context_engine keeps the compatibility mirror",
        "tests": (
            "tests/test_slice_context.py",
            "tests/test_daemon.py",
        ),
    },
    "context_slots": {
        "writer": "anvil.services.session_slots",
        "fact": "explicit per-Slice/Task/global session binding, resume fields, "
                "TTL and reaping",
        "guard": "slot keyed by (workflow_id,slice_id,work) / "
                 "(role,task,stage) / role-global / (role,aux-stage); "
                 "resume predicate + TTL; active slots never reaped",
        "tests": (
            "tests/test_v18x_session_slots.py",
            "tests/api/test_v18x_session_slots_api.py",
        ),
    },
    "wake_requests": {
        "writer": "anvil.services.wake",
        "modules": ("anvil.services.wake",),
        "columns": ("status", "attempts", "claim_token", "fence",
                    "heartbeat_at", "lease_expires_at", "detail"),
        "fact": "wake delivery status (pending/processing/skipped) and "
                "unified durable claim/lease/fence fields",
        "guard": "claim via work_queue token+fence+lease CAS; completion/"
                 "requeue validate token+fence and unexpired lease; expired "
                 "claims reclaimed by scheduler reconcile; legacy status-scoped "
                 "updates remain fenced",
        "tests": (
            "tests/test_step_watchdog.py",
            "tests/graph/test_scheduler.py",
            "tests/test_work_queue.py",
            "tests/test_work_queue_consumers.py",
        ),
    },
    "leases": {
        "writer": "anvil.services.leases",
        "fact": "lease status/expiry/run binding",
        "guard": "status-scoped UPDATE (`status='active'` fence)",
        "tests": (
            "tests/test_workflow_leases.py",
            "tests/test_step_lease_renewal.py",
        ),
    },
    "delegation_requests": {
        "writer": "anvil.services.delegation_requests",
        "fact": "request status (pending/consumed/cancelled)",
        "guard": "`WHERE status='pending'` CAS on consume/cancel",
        "tests": ("tests/api/test_delegation_request.py",),
    },
    "gate_packets": {
        "writer": "anvil.services.reviews",
        "fact": "HITL gate packet status/packet_id",
        "guard": "step-scoped UPDATE",
        "tests": (
            "tests/test_workflow.py",
            "tests/api/test_slice_decisions.py",
        ),
    },
    "decisions": {
        "writer": "anvil.services.reviews",
        "fact": "step decision rows",
        "guard": "append-only decision write",
        "tests": ("tests/api/test_slice_decisions.py",),
    },
    "decision_requests": {
        "writer": "anvil.services.slice_decisions",
        "fact": "human decision request status",
        "guard": "status-scoped UPDATE",
        "tests": ("tests/api/test_slice_decisions.py",),
    },
    "knowledge_completion_jobs": {
        "writer": "anvil.services.knowledge_completion",
        "fact": "completion job status",
        "guard": "status-scoped UPDATE",
        "tests": ("tests/test_scheduler_bounded_queries.py",),
    },
    "task_starvation": {
        "writer": "anvil.services.starvation",
        "fact": "first-blocked/alert markers",
        "guard": "insert-or-ignore keyed by task",
        "tests": ("tests/test_delegation_starvation.py",),
    },
    "task_blockage": {
        "writer": "anvil.services.starvation",
        "fact": "per-(task, blocker fingerprint) reason timeline, last run "
                "failure class/log-tail reference, first/last seen and alert state",
        "guard": "upsert keyed by (task_id, blocker_fingerprint); reason-hash "
                 "dedupes alerts; cleared when the task leaves todo",
        "tests": ("tests/test_blockage_record.py",),
    },
    "sandbox_instances": {
        "writer": "anvil.services.sandbox",
        "fact": "instance lifecycle (starting/running/exited/stale/killed)",
        "guard": "status-scoped UPDATE",
        "tests": ("tests/test_sandbox_instances.py",),
    },
    "sandbox_jobs": {
        "writer": "anvil.services.sandbox",
        "fact": "job status/approval/evidence",
        "guard": "status-scoped UPDATE; recorded only while running",
        "tests": (
            "tests/test_sandbox_jobs_service.py",
            "tests/test_sandbox_worker.py",
        ),
    },
    "context_manifests": {
        "writer": "anvil.services.context_manifest.record",
        "fact": "per-run context block manifest incl. budget/overrun_chars",
        "guard": "append-only insert; one row per context assembly",
        "tests": (
            "tests/test_context_manifest.py",
            "tests/test_context_assembler.py",
        ),
    },
    "sessions": {
        "writer": "anvil.services.runtime_process",
        "fact": "session token creation/expiry (run tokens issued in graph/nodes)",
        "guard": "token-scoped insert/delete; expired tokens repaired only by human",
        "tests": (
            "tests/graph/test_lifecycle_core.py",
            "tests/api/test_reconcile_api.py",
        ),
    },
    "settings": {
        "writer": "anvil.db.set_setting",
        "modules": ("anvil.db",),
        "fact": "settings KV (schema.version and scheduler heartbeat owned by "
                "anvil.db; other keys per owner)",
        "guard": "UPSERT keyed by settings.key via anvil.db.set_setting; "
                 "scheduler heartbeat uses the canonical helper with explicit "
                 "clock timestamps",
        "tests": (
            "tests/test_schema_version.py",
            "tests/test_lease_outage_resilience.py",
        ),
    },
    "lessons": {
        "writer": "anvil.services.memory",
        "modules": ("anvil.services.memory",),
        "columns": ("status", "lifecycle", "lifecycle_reason", "superseded_by",
                    "archived_at", "recall_count", "last_recall_at",
                    "fingerprint", "dedup_key", "consolidation_state"),
        "state_columns": ("status", "lifecycle", "lifecycle_reason",
                          "superseded_by", "archived_at", "recall_count",
                          "last_recall_at", "fingerprint", "dedup_key",
                          "consolidation_state"),
        "fact": "lesson approval outcome + active/archived/superseded lifecycle, "
                "exact identity (fingerprint/dedup_key), the consolidation "
                "needs_review marker and relevance recall counters",
        "guard": "CAS via _transition_lesson: UPDATE ... WHERE id=? AND "
                 "status=? AND lifecycle=?; only pending->approved, "
                 "active->archived|superseded, archived->active; identity "
                 "columns are written only via set_lesson_identity/"
                 "clear_lesson_dedup_key; consolidation_state only via "
                 "set_lesson_consolidation_state (consolidation calls these "
                 "seams, never the columns); recall counters increment only for "
                 "relevance candidates (never legacy-only injection)",
        "tests": (
            "tests/test_lesson_state_writer.py",
            "tests/test_lesson_retrieval.py",
            "tests/test_lesson_consolidation_apply.py",
        ),
    },
    "activities": {
        "writer": "anvil.services.ledger",
        "fact": "task activity projection",
        "guard": "append-only; emits events first",
        "tests": ("tests/test_event_ledger.py",),
    },
    "events": {
        "writer": "anvil.services.ledger",
        "fact": "event ledger",
        "guard": "append-only",
        "tests": ("tests/test_event_ledger.py",),
    },
    "audit": {
        "writer": "anvil.services.ledger",
        "fact": "audit log",
        "guard": "append-only; mirror event link",
        "tests": ("tests/test_event_ledger.py",),
    },
    # ---- v1.8x execution / plan / workset / evidence (#237) ----------------
    "workflow_slices": {
        "writer": "anvil.services.workflow_state.transition_step",
        "modules": ("anvil.services.workflow_state",),
        "columns": ("status", "run_id", "lease_id", "fence_token",
                    "recovery_count", "failure_reason", "next_retry_at",
                    "decision_authority", "last_cause", "rework_round",
                    "ever_done"),
        "state_columns": ("status", "last_cause", "rework_round",
                          "ever_done"),
        "fact": "canonical Slice execution state (status/run/lease/fence/"
                "readiness inputs) plus #496 monotonic ever_done and rework "
                "observability metadata; Flat Step Slices have no cycle_id",
        "guard": "status-scoped CAS via transition_step/update_step_fields/"
                 "update_steps_where; terminal transitions set ever_done=1 "
                 "monotonically; same-transaction projection to legacy "
                 "workflow_steps; db bootstrap creates/backfills Slice rows "
                 "and one-time ever_done backfill only in db/v18x_rework",
        "tests": (
            "tests/test_v18x_canonical_slice_ssot.py",
            "tests/test_v18x_flat_slice.py",
            "tests/test_v18x_loop_slices.py",
            "tests/test_plan_slices_consumer.py",
            "tests/test_rework_observability.py",
        ),
    },
    "cycle_split_plans": {
        "writer": "anvil.services.cycle_split_plan.publish_split_plan",
        "modules": ("anvil.services.cycle_split_plan",),
        "columns": ("state", "plan_json", "plan_hash"),
        "state_columns": ("state",),
        "fact": "Split Plan lifecycle state (planned/validated/published/"
                "rejected)",
        "guard": "canonical transitions via _transition_plan_state: planned/"
                 "validated -> published, newer plans supersede older ones to "
                 "rejected; published is idempotent by plan hash; runtime "
                 "persistence/repair uses the same service transitions and "
                 "never writes from db/",
        "tests": (
            "tests/test_v18x_split_plan.py",
            "tests/test_runtime_split_plan_canonical.py",
        ),
    },
    "cycles": {
        "writer": "anvil.services.cycle_split_plan.publish_split_plan",
        "modules": ("anvil.services.cycle_split_plan",),
        "columns": ("state",),
        "state_columns": ("state",),
        "fact": "Cycle rows created by publishing a Split Plan or attached by "
                "runtime Split Plan persistence/repair",
        "guard": "cycles and materials appear together with the published plan "
                 "or not at all (single transaction); runtime repair reuses "
                 "the same canonical service writer",
        "tests": (
            "tests/test_v18x_split_plan.py",
            "tests/test_runtime_split_plan_canonical.py",
        ),
    },
    "cycle_materials": {
        "writer": "anvil.services.cycle_split_plan.publish_split_plan",
        "modules": ("anvil.services.cycle_split_plan",),
        "columns": ("ref", "digest", "archived_path", "must_read"),
        "fact": "Cycle entry materials",
        "guard": "insert-or-ignore keyed by stable material hash; published in "
                 "the Split Plan transaction; runtime repair recovers "
                 "materials from producer plan/definition/entry criteria",
        "tests": (
            "tests/test_v18x_split_plan.py",
            "tests/test_v18x_working_set.py",
            "tests/test_runtime_split_plan_canonical.py",
        ),
    },
    "loop_items": {
        "writer": "anvil.services.cycle_split_plan.ensure_loop_item",
        "modules": ("anvil.services.cycle_split_plan",),
        "columns": ("loop_key", "loop_kind", "path", "status", "created_at"),
        "state_columns": ("status",),
        "fact": "runtime-produced Split Plan loop item coordinates and status",
        "guard": "INSERT OR IGNORE keyed by loop_item_id/path/"
                 "(workflow,parent,loop_key); status derived from the loop "
                 "header at creation; db/v18x_migrate backfill is bootstrap "
                 "only",
        "tests": (
            "tests/test_runtime_split_plan_canonical.py",
            "tests/test_state_writer_map.py",
        ),
    },
    "work_item_edges": {
        "writer": "anvil.services.work_item_graph.materialize_edges",
        "modules": ("anvil.services.work_item_graph",),
        "columns": (),
        "fact": "explicit Work Item Graph edges (dependency / lane_sequence / "
                "cycle_blocked_by / rework / failure_policy) for canonical "
                "Slices",
        "guard": "derived deterministically from canonical Slices + Cycles; "
                 "replaced per workflow in the instantiation/publish "
                 "transaction; UNIQUE(workflow_id, kind, source_id, target_id)",
        "tests": ("tests/test_v18x_loop_slice_edges.py",),
    },
    "cycle_working_sets": {
        "writer": "anvil.services.working_set.publish_working_set",
        "modules": ("anvil.services.working_set",),
        "columns": ("status", "content_json", "content_digest"),
        "state_columns": ("status",),
        "fact": "Working Set lifecycle (published/superseded)",
        "guard": "engine-only publish; one published per Cycle; publish+supersede "
                 "in one transaction; published is immutable",
        "tests": ("tests/test_v18x_working_set.py",),
    },
    "working_set_bindings": {
        "writer": "anvil.services.working_set.bind_working_set",
        "modules": ("anvil.services.working_set",),
        "columns": ("working_set_id", "version", "superseded_at"),
        "fact": "Slice -> Working Set explicit binding",
        "guard": "one active binding per Slice; never auto-follows latest",
        "tests": ("tests/test_v18x_working_set.py",),
    },
    "entry_material_deliveries": {
        "writer": "anvil.services.working_set.record_delivery",
        "modules": ("anvil.services.working_set",),
        "columns": ("delivery_mode", "content", "ref", "digest"),
        "fact": "engine delivery of an entry material",
        "guard": "keyed by material+slice+attempt; idempotent re-record",
        "tests": ("tests/test_v18x_working_set.py",),
    },
    "entry_material_reads": {
        "writer": "anvil.services.working_set.record_read",
        "modules": ("anvil.services.working_set",),
        "columns": ("read_at",),
        "fact": "actual read of a delivered entry material",
        "guard": "requires a delivery; keyed by material+slice+attempt",
        "tests": ("tests/test_v18x_working_set.py",),
    },
    "candidate_versions": {
        "writer": "anvil.services.evidence_release.register_candidate",
        "modules": ("anvil.services.evidence_release",),
        "columns": ("kind", "ref", "digest", "manifest_digest"),
        "fact": "immutable Candidate Version identity",
        "guard": "immutable references only; insert-only per candidate hash",
        "tests": ("tests/test_v18x_evidence_release.py",),
    },
    "agent_evidence": {
        "writer": "anvil.services.evidence_release.record_agent_evidence",
        "modules": ("anvil.services.evidence_release",),
        "columns": ("result", "payload_json", "candidate_version_id"),
        "fact": "Agent Evidence submissions (input only)",
        "guard": "append-only; cannot release work on its own",
        "tests": ("tests/test_v18x_evidence_release.py",),
    },
    "acceptance_evidence": {
        "writer": "anvil.services.evidence_release.record_acceptance_evidence",
        "modules": ("anvil.services.evidence_release",),
        "columns": ("result", "release_id", "invalidated_at"),
        "fact": "engine Acceptance Evidence and release binding",
        "guard": "engine-only write; independent verifier; older evidence invalidated on new candidate or deliverable change",
        "tests": ("tests/test_v18x_evidence_release.py",),
    },
    "evidence_releases": {
        "writer": "anvil.services.evidence_release.release_candidate",
        "modules": ("anvil.services.evidence_release",),
        "columns": ("status", "digest", "invalidated_at"),
        "state_columns": ("status",),
        "fact": "release receipt lifecycle (released/invalidated)",
        "guard": "only when candidate = approved revision = rules = passing "
                 "engine evidence; idempotent by receipt hash; one transaction",
        "tests": ("tests/test_v18x_evidence_release.py",),
    },
    # ---- v1.85 ticket 03: role execution evaluation -----------------------
    "role_evaluations": {
        "writer": "anvil.services.role_evaluation.evaluate_task",
        "modules": ("anvil.services.role_evaluation",),
        "columns": ("status", "system_score", "system_confidence",
                    "breakdown_json", "evidence_json"),
        "state_columns": ("status",),
        "fact": "append-only shadow system evaluation (scored | "
                "insufficient_evidence) per (task, role, completion_key, "
                "policy_version)",
        "guard": "INSERT OR IGNORE under UNIQUE(task_id, role_slug, "
                 "completion_key, policy_version); never UPDATE; reopen + "
                 "recompletion uses a new explicit completion_key; physical "
                 "task deletion goes through role_evaluation.delete_for_task",
        "tests": (
            "tests/test_role_evaluation.py",
            "tests/test_state_writer_map.py",
        ),
    },
    "role_evaluation_annotations": {
        "writer": "anvil.services.role_evaluation",
        "modules": ("anvil.services.role_evaluation",),
        "columns": ("kind", "score", "comment", "supersedes_id"),
        "state_columns": (),
        "fact": "append-only human calibration annotation; never mutates the "
                "system evaluation",
        "guard": "append-only insert via annotate(); latest row per rater is "
                 "the read model value; closed evaluations reject; never "
                 "UPDATE the system evaluation",
        "tests": (
            "tests/test_role_evaluation.py",
            "tests/test_state_writer_map.py",
        ),
    },
    # ---- #331: published snapshot pointer ---------------------------------
    "role_publish_pointers": {
        "writer": "anvil.services.role_space",
        "modules": ("anvil.services.role_space",),
        "columns": ("version", "manifest_digest", "published_at",
                    "published_by", "rollback_version", "rollback_digest"),
        "state_columns": ("version", "rollback_version", "rollback_digest"),
        "fact": "published/effective role snapshot pointer (version + manifest "
                "digest + publish-time-bound rollback target); a human save only "
                "writes draft/config history",
        "guard": "immutable manifest persisted and digest-verified before the "
                 "pointer CAS; exactly one concurrent publish/rollback wins; a "
                 "failed publish/rollback leaves the previous pointer usable; a "
                 "rollback target is bound when its release is published",
        "tests": (
            "tests/test_role_publish.py",
            "tests/test_role_publish_rollback.py",
            "tests/test_state_writer_map.py",
        ),
    },
    # ---- #331/#345: immutable Role snapshots + pinned retrieval index ------
    "role_versions": {
        "writer": "anvil.services.role_space",
        "modules": (
            "anvil.services.role_space",
            "anvil.services.roles",
            "anvil.services.rsi",
        ),
        "columns": ("status", "deleted_at", "integrity_status",
                    "last_verified_at", "role_tools_json",
                    "space_manifest_hash", "origin_candidate_id",
                    "promoted_at", "promoted_by", "coalesced_count"),
        "state_columns": ("status", "deleted_at", "integrity_status",
                          "last_verified_at", "role_tools_json",
                          "origin_candidate_id", "promoted_at", "promoted_by",
                          "coalesced_count"),
        "fact": "immutable Role snapshot lifecycle (config/evolution/candidate/"
                "published -> archived/active/deleted) plus integrity, tool "
                "manifest and RSI promotion stamps",
        "guard": "one immutable row per (slug, version); role_space.snapshot "
                 "creates rows and never rewrites snapshot content; role_space "
                 "owns archive/purge status and integrity; services.roles is "
                 "the sanctioned direct writer for config revisions (legacy "
                 "config-row INSERT when RSI is disabled, role_tools/coalesced "
                 "capture) and services.rsi for origin_candidate/promoted "
                 "stamps",
        "tests": (
            "tests/test_role_versions_manage.py",
            "tests/test_role_publish.py",
            "tests/test_state_writer_map.py",
        ),
    },
    "role_snapshot_knowledge": {
        "writer": "anvil.services.role_space",
        "modules": ("anvil.services.role_space",),
        "columns": ("role_slug", "snapshot_version", "source", "card_id",
                    "content_hash"),
        "state_columns": (),
        "fact": "append-only retrieval index rows pinned to a published Role "
                "snapshot version (Role notes + shared cards visible at publish)",
        "guard": "written and removed only with their snapshot keyed by "
                 "(role_slug, snapshot_version); append-only, never UPDATE; a "
                 "no-op republish rewrites the same version's identical rows; "
                 "Role deletion cascades through services.roles",
        "tests": (
            "tests/test_snapshot_knowledge_pin.py",
            "tests/test_state_writer_map.py",
        ),
    },
    # ---- v1.85.1 #332: RSI observation business-key identity --------------
    "rsi_observations": {
        "writer": "anvil.services.rsi._observe_role",
        "modules": ("anvil.services.rsi",),
        "columns": ("event_id",),
        "state_columns": (),
        "fact": "observation identity (role, task, completion_key) -> the "
                "single rsi.observation event that records it",
        "guard": "INSERT OR IGNORE under PRIMARY KEY (role_slug, task_id, "
                 "completion_key); a duplicate delivery reuses the existing "
                 "event id and emits no new evidence; source_id hashes remain "
                 "indexes only",
        "tests": (
            "tests/test_rsi_observation_business_key.py",
            "tests/test_state_writer_map.py",
        ),
    },
    # ---- v1.85.2 Clarification Ledger (#348-#354) -------------------------
    "clarification_rounds": {
        "writer": "anvil.services.clarification_ledger.record_round",
        "modules": ("anvil.services.clarification_ledger",),
        "columns": ("round_no", "run_id", "source_activity_id",
                    "format_valid", "diagnostic"),
        "state_columns": (),
        "fact": "one authoritative round per valid planner question batch "
                "(task + run/source activity identity)",
        "guard": "INSERT OR IGNORE under UNIQUE(task_id, run_id) / "
                 "UNIQUE(source_activity_id) / UNIQUE(task_id, round_no); a "
                 "malformed or non-renderable block never creates a round",
        "tests": (
            "tests/test_clarification.py",
            "tests/api/test_clarification_api.py",
            "tests/test_state_writer_map.py",
        ),
    },
    "clarification_questions": {
        "writer": "anvil.services.clarification_ledger.record_round",
        "modules": ("anvil.services.clarification_ledger",),
        "columns": ("question_id", "ordinal", "text", "dimension", "blocking",
                    "options_json", "recommended", "why"),
        "state_columns": (),
        "fact": "question snapshot (text, dimension, blocking, options, "
                "recommended, why) captured when the round is recorded",
        "guard": "written only with a new round; UNIQUE(round_id, question_id) "
                 "and UNIQUE(round_id, ordinal); generated ids q<ordinal> with "
                 "a numeric suffix on collision; new questions must declare a "
                 "fixed-enum dimension (not other) and boolean blocking",
        "tests": (
            "tests/test_clarification.py",
            "tests/api/test_clarification_api.py",
            "tests/test_state_writer_map.py",
        ),
    },
    "clarification_answers": {
        "writer": "anvil.services.clarification_ledger.record_answers",
        "modules": ("anvil.services.clarification_ledger",),
        "columns": ("round_id", "question_id", "answer_key", "chosen_option",
                    "free_text", "accepted_recommendation", "unlinked"),
        "state_columns": (),
        "fact": "human answer batch: chosen option/free text, recommendation "
                "acceptance, and explicit unlinked marker",
        "guard": "INSERT OR IGNORE under UNIQUE(source_activity_id, "
                 "answer_key); questions resolved across the current "
                 "clarification cycle; unknown ids stay unlinked (never "
                 "guessed); unselected questions create no answer row",
        "tests": (
            "tests/test_clarification.py",
            "tests/api/test_clarification_api.py",
            "tests/test_state_writer_map.py",
        ),
    },
    "clarification_brief_deltas": {
        "writer": "anvil.services.clarification_ledger.record_brief_delta",
        "modules": ("anvil.services.clarification_ledger",),
        "columns": ("round_id", "from_version", "to_version", "field",
                    "change_type", "old_value_json", "new_value_json"),
        "state_columns": (),
        "fact": "server-computed brief field delta between two versions "
                "(draft save and confirm-time edit)",
        "guard": "INSERT OR IGNORE under UNIQUE(task_id, from_version, "
                 "to_version, field); attaches to the latest round of the "
                 "current clarification cycle or stays unattached (NULL)",
        "tests": (
            "tests/test_clarification.py",
            "tests/api/test_clarification_api.py",
            "tests/test_state_writer_map.py",
        ),
    },
    # ---- v1.87.6 #459: BriefSession question lifecycle ----------------------
    "clarification_question_records": {
        "writer": "anvil.services.brief_session",
        "modules": ("anvil.services.brief_session",),
        "columns": ("status", "blocking", "proposed_by", "decided_by",
                    "decided_at", "folded_into_json", "evidence_json"),
        "state_columns": ("status",),
        "fact": "task-scoped clarification question lifecycle "
                "(blocking/open/accepted/resolved), human/cindy decision "
                "actor/time, folded-into target and audit evidence",
        "guard": "legacy brief strings materialize idempotently under "
                 "UNIQUE(task_id, source_key); accepted/resolved are terminal; "
                 "accept/resolve UPDATEs are CAS-guarded on the prior status; "
                 "only human commands accept/confirm, confirm accepts open "
                 "questions and confirms in one transaction; hard task delete "
                 "cascades only via brief_session.delete_for_task",
        "tests": (
            "tests/test_brief_session.py",
            "tests/api/test_clarification_api.py",
            "tests/test_state_writer_map.py",
        ),
    },
    # ---- v1.87.5 performance hardening state families ---------------------
    "run_deliveries": {
        "writer": "anvil.services.run_delivery",
        "modules": ("anvil.services.run_delivery",),
        "columns": ("status", "attempts", "max_attempts", "next_delivery_at",
                    "next_available_at", "claimed_at", "claim_token", "fence",
                    "heartbeat_at", "lease_expires_at", "idempotency_key",
                    "delivered_at", "dropped_reason"),
        "state_columns": ("status",),
        "fact": "persistent run delivery queue row (queued/delivering/"
                "delivered/dropped) with attempts, next deliverable time, "
                "retry/drop reason and unified durable claim/fence/lease fields",
        "guard": "one active row per run via partial unique index "
                 "(queued/delivering); claim via work_queue token+fence+lease "
                 "CAS; completion/requeue validate token+fence and unexpired "
                 "lease; failure release returns to queued with next_delivery_at "
                 "+ reason; expired claims reclaimed by scheduler reconcile; "
                 "retention deletes terminal rows only",
        "tests": (
            "tests/test_run_delivery_queue.py",
            "tests/graph/test_run_delivery_flow.py",
            "tests/test_history_retention.py",
            "tests/test_work_queue.py",
            "tests/test_work_queue_consumers.py",
        ),
    },
    "background_jobs": {
        "writer": "anvil.services.background_jobs",
        "modules": ("anvil.services.background_jobs",),
        "columns": ("status", "attempts", "max_attempts", "result_json",
                    "error", "started_at", "finished_at", "claim_token",
                    "fence", "heartbeat_at", "lease_expires_at",
                    "next_available_at", "idempotency_key"),
        "state_columns": ("status",),
        "fact": "unified background job lifecycle (queued/running/succeeded/"
                "failed/timed_out/canceled), attempts, timeout, result/error, "
                "owner and unified durable claim/fence/lease fields",
        "guard": "claim via work_queue token+fence+lease CAS with heartbeat; "
                 "completion/failure validate token+fence+lease; cancel/retry "
                 "advance fence; late results never overwrite terminal rows; "
                 "startup/scheduler reconcile reclaims expired claims; "
                 "retention deletes terminal rows only",
        "tests": (
            "tests/test_background_jobs.py",
            "tests/api/test_background_jobs_api.py",
            "tests/test_history_retention.py",
            "tests/test_work_queue.py",
            "tests/test_work_queue_consumers.py",
        ),
    },
    "lesson_consolidation_shadow": {
        "writer": "anvil.services.lesson_consolidation._save_shadow_fingerprint",
        "modules": ("anvil.services.lesson_consolidation",),
        "columns": ("lesson_id", "fingerprint", "updated_at"),
        "state_columns": ("fingerprint",),
        "fact": "last audited shadow decision fingerprint per lesson (dedupe "
                "cache only; append-only audit/events remain authoritative)",
        "guard": "UPSERT keyed by lesson_id; fingerprint covers candidate, "
                 "comparison pool content/status and decision; ADR-0020 "
                 "audit/events are exempt from retention",
        "tests": (
            "tests/test_lesson_consolidation_shadow_dedupe.py",
            "tests/test_history_retention.py",
        ),
    },
    # #481: final-review rejection ReworkPacket and its target Slices.
    "rework_packets": {
        "writer": "anvil.services.rework.persist_packet",
        "modules": ("anvil.services.rework",),
        "columns": ("status", "verified_at", "resolved_at", "superseded_by"),
        "state_columns": ("status",),
        "fact": "persisted structured ReworkPacket (round, brief/acceptance/"
                "deliverable/gating/evidence gaps, feedback, targets, status)",
        "guard": "append/supersede by task and round; status only pending -> "
                 "verified -> resolved/superseded through rework service; "
                 "one transaction with target reset and audit",
        "tests": (
            "tests/test_rework_packet.py",
            "tests/api/test_review_feedback_routing_api.py",
        ),
    },
    "rework_packet_targets": {
        "writer": "anvil.services.rework.start_attempts",
        "modules": ("anvil.services.rework",),
        "columns": ("status", "previous_run_id", "attempt_run_id"),
        "state_columns": ("status",),
        "fact": "affected physical Slice target and its new rework Attempt run",
        "guard": "one row per packet/slice; pending -> dispatched when the "
                 "fresh_with_handoff work Attempt starts; never rewrites "
                 "workflow structure",
        "tests": (
            "tests/test_rework_packet.py",
            "tests/api/test_review_feedback_routing_api.py",
        ),
    },
    # #505: automatic evidence remediation fallback transaction.
    "evidence_remediations": {
        "writer": "anvil.services.evidence_remediation.try_remediate",
        "modules": ("anvil.services.evidence_remediation",),
        "columns": ("status", "strategy", "strategy_level", "round",
                    "attempt_count", "backoff_attempts", "next_at",
                    "escalated_at", "candidate_changed", "lease_id",
                    "fence_token", "completed_at"),
        "state_columns": ("status", "next_at", "completed_at"),
        "fact": "single-flight evidence remediation per workflow + missing set "
                "with escalation strategy level, round, per-strategy attempt "
                "budget, capped backoff schedule (next_at), lease/fence and "
                "fallback origin",
        "guard": "workflow lifecycle lock + fenced lease; unique "
                 "(workflow_id, missing_key); restart-safe idempotent scan; "
                 "never creates HumanTodo",
        "tests": ("tests/test_evidence_remediation.py",),
    },
    "evidence_remediation_attempts": {
        "writer": "anvil.services.evidence_remediation.try_remediate",
        "modules": ("anvil.services.evidence_remediation",),
        "columns": ("status", "run_id"),
        "state_columns": ("status",),
        "fact": "per-Slice remediation Attempt record for the strategy budget "
                "and fresh_with_handoff run binding",
        "guard": "append-once per remediation round/slice; status only "
                 "started/queued -> dispatched/deferred",
        "tests": ("tests/test_evidence_remediation.py",),
    },
}

# Known direct writes that bypass the canonical writer but are still within the
# owning domain (or are one-time migrations). These are documented gaps for the
# v1.71 single-writer service/DAO boundary; do not add new entries without a
# recovery plan. Adapter modules (``api/``) are intentionally NOT allowed here.
DIRECT_WRITE_EXCEPTIONS: dict[str, tuple[str, ...]] = {
    # #184: workflow and step writes all go through services.workflow_state.
    "workflows": (),
    "workflow_steps": (),
    # #183: status and non-status run writes all go through services.runs.
    "runs": (),
    "role_sessions": (
        "anvil.scheduler_phases.reap",  # #191: dead-session cleanup phase
        "anvil.services.daemon",
        "anvil.services.delivery_queue",
        "anvil.services.roles",
        "anvil.db",  # migrations
    ),
    "role_task_sessions": (
        "anvil.services.daemon_common",
        "anvil.services.daemon",
        "anvil.services.context_engine",
        "anvil.services.roles",
        "anvil.services.delivery_queue",
        "anvil.services.tasks",
        "anvil.services.reconcile",  # human-confirmed legacy-slot repair
        "anvil.main",  # startup orphan cleanup
        "anvil.db",  # migrations
    ),
    "context_slots": (
        # Legacy expand-phase helpers below are documented compatibility
        # exceptions, not a second canonical owner: services/session_slots owns
        # lifecycle/TTL; anvil.db holds SQL helpers and context_engine mirrors
        # the loaded slot. Removal/consolidation is tracked with #494.
        "anvil.db",  # upsert/clear SQL helpers used by session_slots
        "anvil.services.context_engine",  # runtime mirror of the loaded slot
    ),
    "task_reviewers": (
        "anvil.services.tasks",  # cascade delete on task delete
    ),
    "sessions": (
        "anvil.graph.nodes",  # per-run token issuance/cleanup
        "anvil.services.tasks",  # cascade delete on task delete
        "anvil.services.roles",  # delete on role delete
        "anvil.main",  # startup orphan cleanup
        "anvil.services.reconcile",  # human-confirmed expired-token repair
    ),
    "role_snapshot_knowledge": (
        "anvil.services.roles",  # cascade delete when a Role is deleted
    ),
    "settings": (
        "anvil.scheduler_phases.reconcile",  # #191: daily cleanup markers
        # #451: persistent dirty generations for low-frequency phases.
        "anvil.scheduler_dirty",
        "anvil.services.governance",
        "anvil.services.features",
        "anvil.services.ledger",
        "anvil.services.tokens",
        "anvil.services.issue_tracker",
        "anvil.services.operations",  # #343: operator kill-switch state
        "anvil.services.lesson_consolidation",  # #451 pool rotation cursor
    ),
    # #452 documented history-retention exception. `services.ledger` remains
    # the sole append writer; `history_retention.prune` is the only runtime
    # deleter of expired, non-protected history/terminal queue/job rows.
    # ADR-0020 lesson.consolidation audit/events and active task facts are
    # protected; see dev/architecture-guardrails.md for the recovery plan.
    "events": (
        "anvil.services.history_retention",
    ),
    "audit": (
        "anvil.services.history_retention",
    ),
    "leases": (
        "anvil.services.history_retention",
    ),
    "run_deliveries": (
        "anvil.services.history_retention",
    ),
    "background_jobs": (
        "anvil.services.history_retention",
    ),
}

# Adapter modules must never write these tables directly; they call the owning
# service instead. The static guards in tests/test_state_writer_map.py enforce
# the status-column boundary for every table listed here, and the generic
# single-writer guard enforces all declared state columns.
ADAPTER_FORBIDDEN_WRITES: dict[str, tuple[str, ...]] = {
    "tasks": ("status",),
    "runs": ("status",),
    "workflows": ("status",),
    "workflow_steps": ("status",),
    "workflow_slices": ("status",),
}


def entry(table: str) -> dict[str, object]:
    """Return the declared writer entry for ``table`` (raises KeyError)."""
    return STATE_TABLE_WRITERS[table]


def missing_tables() -> list[str]:
    """Required tables that have no declared writer, sorted for stable output."""
    return sorted(set(REQUIRED_STATE_TABLES) - set(STATE_TABLE_WRITERS))
