"""DDL and schema bootstrap for the SQLite state layer."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from .ddl import FTS_SCHEMA, SCHEMA
from .fts import (
    _ensure_notes_fts,
    _rebuild_memory_fts_once,
    _rebuild_notes_fts_once,
)
from .v18x_expand import backfill_execution_expand, ensure_execution_expand
from .v18x_context import ensure_context_expand
from .v18x_inbox import ensure_inbox_ack, ensure_inbox_expand
from .v18x_visibility import ensure_visibility_expand
from .v18x_revision import ensure_revision_expand
from .v18x_evidence import ensure_evidence_expand
from .v18x_split_plan import ensure_split_plan_expand
from .v18x_working_set import ensure_working_set_expand
from .v18x_sandbox import ensure_sandbox_expand
from .v18x_reply import ensure_reply_expand
from .v18x_deliverable_coords import ensure_deliverable_coords
from .v18x_event_coords import ensure_event_coords
from .migrations import (
    _migrate_deliverable_contract_v1,
    _ensure_notes_path_unique,
    _migrate_artifact_gate_v1,
    _migrate_background_jobs_v1,
    _migrate_brief_pin_v1,
    _migrate_blockage_gate_facts_v1,
    _migrate_draft_brief_version_v1,
    _migrate_channel_knowledge_harvest_v2,
    _migrate_channel_knowledge_v1,
    _migrate_check_ledger_v1,
    _migrate_claim_release_v1,
    _migrate_clarification_v1,
    _migrate_clarification_ledger_v1,
    _migrate_clarification_brief_deltas_v1,
    _migrate_clarification_question_lifecycle_v1,
    _migrate_clarification_question_lifecycle_v2,
    _migrate_clarification_scope_ack_v1,
    _migrate_context_handoff_v1,
    _migrate_run_autoheal_v1,
    _migrate_context_packet_v1,
    _migrate_context_packet_v2,
    _migrate_context_remediations_v1,
    _migrate_context_fit_step_overrides_v1,
    _migrate_context_fit_anomalies_v1,
    _migrate_context_return_v1,
    _migrate_context_return_v2,
    _migrate_context_return_v3,
    _migrate_context_stage_v1,
    _migrate_decision_rework_v1,
    _migrate_decision_verdicts_v1,
    _migrate_delegation_request_v1,
    _migrate_delegation_scope_v1,
    _migrate_dispatch_child_v1,
    _migrate_dispatch_notify_v1,
    _migrate_eval_digest_binding_v1,
    _migrate_eval_replay_cache_v1,
    _migrate_finding_evidence_v1,
    _migrate_finding_external_submit_v1,
    _migrate_human_todos_v1,
    _migrate_human_todos_source_v1,
    _migrate_inbox_cursor_cycle_v1,
    _migrate_issue_board_v1,
    _migrate_knowledge_completion_v1,
    _migrate_knowledge_completion_v2,
    _migrate_knowledge_hits_v1,
    _migrate_knowledge_quality_v1,
    _migrate_knowledge_repos_v1,
    _migrate_legacy_note_scopes,
    _migrate_lesson_consolidation_v1,
    _migrate_lesson_consolidation_shadow_v1,
    _migrate_lesson_identity_v1,
    _migrate_lesson_tokens_v1,
    _migrate_lessons_lifecycle_v1,
    _migrate_lessons_projection_v1,
    _migrate_lessons_retrieval_v1,
    _migrate_lobby_indexes_v1,
    _migrate_run_deliveries_v1,
    _migrate_mention_deliveries_v1,
    _migrate_mention_requests_v1,
    _migrate_notes_metadata,
    _migrate_notes_repo_ids_v2,
    _migrate_repo_split_v1,
    _migrate_request_trace_v1,
    _migrate_retention_indexes_v1,
    _migrate_schema_v170,
    _migrate_schema_v171,
    _migrate_schema_v172,
    _migrate_role_evaluations_v1,
    _migrate_role_publish_v1,
    _migrate_role_publish_rollback_v1,
    _migrate_role_slice_context_v1,
    _migrate_role_snapshot_knowledge_v1,
    _migrate_rsi_observations_v1,
    _migrate_rsi_v150,
    _migrate_run_completion_policy_v1,
    _migrate_run_recovery_v1,
    _migrate_run_snapshot_pin_v1,
    _migrate_workflow_failure_note_v1,
    _migrate_workflow_snapshot_map_v1,
    _migrate_unpinned_legacy_v1,
    _migrate_runtime_canary_v162,
    _migrate_runtime_canary_v170,
    _migrate_sandbox_jobs_v160,
    _migrate_sandbox_v160,
    _migrate_slice_context_v1,
    _migrate_slice_context_v2,
    _migrate_slice_cycle_v1,
    _migrate_slice_cycle_v2,
    _migrate_slice_lock_v1,
    _migrate_slice_replan_v1,
    _migrate_slice_spec_v1,
    _migrate_stage_slot_v1,
    _migrate_subagent_hint_v1,
    _migrate_subagents_v1,
    _migrate_subagents_v2,
    _migrate_task_blockage_v1,
    _migrate_task_deliverables_v1,
    _migrate_task_knowledge_version_v1,
    _migrate_task_list_indexes_v1,
    _migrate_task_rework_v1,
    _migrate_task_starvation_v1,
    _migrate_task_workspace_v1,
    _migrate_wake_requests_v1,
    _migrate_wake_requests_v2,
    _migrate_work_queue_contract_v1,
    _reset_legacy_token_usage_once,
)
from . import queries


def init_schema(conn: sqlite3.Connection) -> None:
    # New databases use incremental auto-vacuum so retention cleanup can
    # reclaim free pages without a full VACUUM on every pass.
    try:
        has_tables = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone()
        if has_tables is None:
            conn.execute("PRAGMA auto_vacuum=INCREMENTAL").fetchall()
    except sqlite3.OperationalError:
        pass
    conn.executescript(SCHEMA)
    try:
        conn.execute(FTS_SCHEMA)
    except sqlite3.OperationalError:
        # FTS5 not compiled into this Python build — memory search falls back to LIKE.
        pass
    # 迁移：既有 tasks 表补 workspace_id 列（B 多频道）
    try:
        conn.execute("ALTER TABLE tasks ADD COLUMN workspace_id TEXT")
    except sqlite3.OperationalError:
        pass
    # 迁移：知识 repo 绑定的人工锁定标记
    try:
        conn.execute("ALTER TABLE tasks ADD COLUMN knowledge_repos_locked INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    # 迁移：MCP server 简介 + 归属运行时（导入目录/压缩包时保留）
    try:
        conn.execute("ALTER TABLE mcp_servers ADD COLUMN description TEXT NOT NULL DEFAULT ''")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE mcp_servers ADD COLUMN runtime TEXT")
    except sqlite3.OperationalError:
        pass
    # 迁移：roles 补 avatar 列（角色头像预设；NULL = 按 slug 自动匹配）
    try:
        conn.execute("ALTER TABLE roles ADD COLUMN avatar TEXT")
    except sqlite3.OperationalError:
        pass
    # 迁移：role_tools 补 skill/mcp 选择列（M3 工具治理）
    for col in ("skills_json", "mcp_json"):
        try:
            conn.execute(f"ALTER TABLE role_tools ADD COLUMN {col} TEXT NOT NULL DEFAULT '[]'")
        except sqlite3.OperationalError:
            pass
    # 迁移：runs 补 prompt 列（reminder / 直接消息 run）
    try:
        conn.execute("ALTER TABLE runs ADD COLUMN prompt TEXT")
    except sqlite3.OperationalError:
        pass
    # 迁移：lessons 补 repo / approved_at / source_role 列（M4 升格审批）
    for col in ("repo TEXT NOT NULL DEFAULT 'shared'", "approved_at TEXT",
                "source_role TEXT"):
        try:
            conn.execute(f"ALTER TABLE lessons ADD COLUMN {col}")
        except sqlite3.OperationalError:
            pass
    # 迁移：清理历史空字符串 assignee（早期 PATCH 空值 bug 遗留），否则 claim 匹配不上
    try:
        conn.execute("UPDATE tasks SET assignee=NULL WHERE assignee=''")
    except sqlite3.OperationalError:
        pass
    # 迁移：为已有团队任务补角色认领状态（从最新的 run 反推，避免历史任务显示为空白）
    try:
        missing = conn.execute(
            "SELECT a.task_id, a.role_slug FROM task_assignees a "
            "LEFT JOIN task_role_claims c ON c.task_id=a.task_id AND c.role_slug=a.role_slug "
            "WHERE c.task_id IS NULL"
        ).fetchall()
        for row in missing:
            run = conn.execute(
                "SELECT id, status, started_at FROM runs WHERE task_id=? AND role_slug=? "
                "ORDER BY started_at DESC LIMIT 1", (row["task_id"], row["role_slug"])
            ).fetchone()
            status = "pending"
            run_id = None
            claimed_at = None
            if run:
                run_id = run["id"]
                claimed_at = run["started_at"]
                status = {
                    "completed": "submitted", "reviewing": "submitted", "submitted": "submitted",
                    "running": "working", "created": "working", "projecting": "working",
                    "failed": "released", "abandoned": "released",
                }.get(run["status"], "pending")
            conn.execute(
                "INSERT INTO task_role_claims (task_id, role_slug, status, run_id, claimed_at, updated_at) "
                "VALUES (?,?,?,?,?,?)",
                (row["task_id"], row["role_slug"], status, run_id, claimed_at,
                 datetime.now(timezone.utc).isoformat()),
            )
    except sqlite3.OperationalError:
        pass
    # 迁移：为已有角色补一份 v1 配置版本（新表 role_versions 的引导）
    now = datetime.now(timezone.utc).isoformat()
    try:
        rows = conn.execute("SELECT slug, display_name, definition_json FROM roles").fetchall()
        for r in rows:
            exists = conn.execute(
                "SELECT 1 FROM role_versions WHERE slug=? LIMIT 1", (r["slug"],)
            ).fetchone()
            if not exists:
                conn.execute(
                    "INSERT INTO role_versions (slug, version, display_name, definition_json, source, created_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (r["slug"], 1, r["display_name"], r["definition_json"], "bootstrap", now),
                )
    except sqlite3.OperationalError:
        pass
    # 迁移：workflow——run 绑定步骤；草案区分 tasks / workflow
    for col in ("step_id TEXT", "workflow_id TEXT"):
        try:
            conn.execute(f"ALTER TABLE runs ADD COLUMN {col}")
        except sqlite3.OperationalError:
            pass
    try:
        conn.execute("ALTER TABLE board_drafts ADD COLUMN kind TEXT NOT NULL DEFAULT 'tasks'")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE workflow_steps ADD COLUMN reviewer TEXT")
    except sqlite3.OperationalError:
        pass
    # 迁移：plan_slices 人工门评审包附带切片表/Brief 覆盖矩阵/manual 预估/enabling。
    try:
        conn.execute(
            "ALTER TABLE gate_packets ADD COLUMN plan_review_json TEXT NOT NULL DEFAULT '{}'")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE role_sessions ADD COLUMN last_context_tokens INTEGER")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE role_sessions ADD COLUMN model_id TEXT")
    except sqlite3.OperationalError:
        pass
    # 迁移：多任务角色调度——把当前任务/run/步骤持久化，供 UI 与调度器观测。
    for col in ("current_task_id TEXT", "current_run_id TEXT", "current_step_id TEXT"):
        try:
            conn.execute(f"ALTER TABLE role_sessions ADD COLUMN {col}")
        except sqlite3.OperationalError:
            pass
    # 旧版只有一个角色级 session：保守地放入 __global__ 槽，不冒充任何任务上下文。
    try:
        legacy = conn.execute(
            "SELECT role_slug, session_id, model_id, last_context_tokens FROM role_sessions "
            "WHERE COALESCE(session_id,'')<>''"
        ).fetchall()
        for row in legacy:
            has_slot = conn.execute(
                "SELECT 1 FROM role_task_sessions WHERE role_slug=? LIMIT 1",
                (row["role_slug"],)).fetchone()
            if has_slot:
                continue  # 已经是多槽版本的数据，不再猜测旧 session 属于哪个任务
            conn.execute(
                "INSERT INTO role_task_sessions "
                "(role_slug, task_key, session_id, model_id, context_tokens, status, "
                " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                (row["role_slug"], "__global__", row["session_id"], row["model_id"],
                 row["last_context_tokens"], "idle", now, now),
            )
    except sqlite3.OperationalError:
        pass
    for col in ("last_nudge_at TEXT", "nudge_count INTEGER NOT NULL DEFAULT 0",
                "recovery_count INTEGER NOT NULL DEFAULT 0", "next_retry_at TEXT"):
        try:
            conn.execute(f"ALTER TABLE workflow_steps ADD COLUMN {col}")
        except sqlite3.OperationalError:
            pass
    for col in ("contract TEXT", "failure_reason TEXT"):
        try:
            conn.execute(f"ALTER TABLE workflow_steps ADD COLUMN {col}")
        except sqlite3.OperationalError:
            pass
    for col in (
        "kind TEXT NOT NULL DEFAULT 'task'",
        "on_reject_json TEXT NOT NULL DEFAULT '[]'",
        "max_rework INTEGER NOT NULL DEFAULT 2",
        "rework_count INTEGER NOT NULL DEFAULT 0",
        "feedback TEXT",
        "source_step_id TEXT",
        "slice_key TEXT",
        "plan_json TEXT",
        "decision_authority TEXT NOT NULL DEFAULT ''",
        "risk_level TEXT NOT NULL DEFAULT 'normal'",
        "reversible INTEGER NOT NULL DEFAULT 1",
        "escalate_json TEXT NOT NULL DEFAULT '[]'",
        "decision_question TEXT",
        "decision_options_json TEXT NOT NULL DEFAULT '[]'",
        "evidence_json TEXT NOT NULL DEFAULT '[]'",
        "evidence_required INTEGER NOT NULL DEFAULT 0",
        "packet_id TEXT",
        "submitted_at TEXT",
        "scope_paths_json TEXT NOT NULL DEFAULT '[]'",
        "diff_stats_json TEXT NOT NULL DEFAULT '{}'",
        "lease_id TEXT",
        "fence_token INTEGER NOT NULL DEFAULT 0",
    ):
        try:
            conn.execute(f"ALTER TABLE workflow_steps ADD COLUMN {col}")
        except sqlite3.OperationalError:
            pass
    # 迁移：P0 可靠性——run 级超时 / 失败分类；P1-0——任务规划字段 / 草案关联任务
    for col in ("timeout_seconds INTEGER", "failure_class TEXT",
                "failure_log_tail_ref TEXT",
                "context_reset_count INTEGER NOT NULL DEFAULT 0",
                "context_rotation_count INTEGER NOT NULL DEFAULT 0"):
        try:
            conn.execute(f"ALTER TABLE runs ADD COLUMN {col}")
        except sqlite3.OperationalError:
            pass
    for col in ("plan_first INTEGER NOT NULL DEFAULT 0", "planner TEXT",
                "workflow_weight TEXT", "workflow_weight_source TEXT",
                "workflow_weight_reason TEXT", "parent_step_id TEXT", "due_at TEXT",
                "review_rejected_at TEXT"):
        try:
            conn.execute(f"ALTER TABLE tasks ADD COLUMN {col}")
        except sqlite3.OperationalError:
            pass
    # 迁移：activities 增加全局事件/执行上下文
    for col in ("event_id INTEGER", "workflow_id TEXT", "step_id TEXT",
                "slice_key TEXT", "execution_no INTEGER"):
        try:
            conn.execute(f"ALTER TABLE activities ADD COLUMN {col}")
        except sqlite3.OperationalError:
            pass
    try:
        conn.execute("CREATE INDEX IF NOT EXISTS idx_activities_workflow "
                     "ON activities(workflow_id, id)")
    except sqlite3.OperationalError:
        pass
    # 工作流模板种子（可选）：任务创建/生成工作流时选择的模板及版本
    try:
        conn.execute("ALTER TABLE tasks ADD COLUMN plan_seed_json TEXT")
    except sqlite3.OperationalError:
        pass
    # 模板落 workflow 后的来源追踪
    for col in ("template_id TEXT", "template_version INTEGER",
                "termination_reason TEXT", "terminated_at TEXT",
                "previous_workflow_id TEXT",
                "execution_no INTEGER NOT NULL DEFAULT 1",
                "weight TEXT NOT NULL DEFAULT 'standard'",
                "weight_source TEXT NOT NULL DEFAULT 'default'",
                "weight_reason TEXT", "definition_hash TEXT", "finished_at TEXT"):
        try:
            conn.execute(f"ALTER TABLE workflows ADD COLUMN {col}")
        except sqlite3.OperationalError:
            pass
    try:
        conn.execute(
            "ALTER TABLE workflow_templates ADD COLUMN use_mode TEXT NOT NULL DEFAULT 'both'")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute(
            "ALTER TABLE workflow_template_versions ADD COLUMN origin_definition_json TEXT")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE board_drafts ADD COLUMN source_task TEXT")
    except sqlite3.OperationalError:
        pass
    # 迁移：definition/tree 形状版本列（幂等加列，不升全局 SCHEMA_VERSION）。
    for table, column in (
            ("workflows", "definition_schema_version INTEGER"),
            ("board_drafts", "tree_schema_version INTEGER")):
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
        except sqlite3.OperationalError:
            pass
    try:
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_workflows_template "
            "ON workflows(template_id, template_version)")
    except sqlite3.OperationalError:
        pass
    # 迁移：一个 task 同时最多一条 running workflow。先清理历史重复，
    # 保留最新一条，其余标记 terminated；再加 partial unique index。
    try:
        dup_rows = conn.execute(
            "SELECT task_id FROM workflows WHERE status='running' "
            "GROUP BY task_id HAVING COUNT(*) > 1").fetchall()
        stamp = datetime.now(timezone.utc).isoformat()
        for row in dup_rows:
            running_ids = conn.execute(
                "SELECT id FROM workflows WHERE task_id=? AND status='running' "
                "ORDER BY created_at DESC, rowid DESC", (row["task_id"],)
            ).fetchall()
            for stale in running_ids[1:]:
                conn.execute(
                    "UPDATE workflows SET status='terminated', "
                    "termination_reason='duplicate_running_migration', "
                    "terminated_at=?, finished_at=?, updated_at=? WHERE id=?",
                    (stamp, stamp, stamp, stale["id"]))
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_workflows_running "
            "ON workflows(task_id) WHERE status='running'")
        conn.commit()
    except sqlite3.OperationalError:
        pass
    # 迁移：知识库元数据（scope/task/kind/tags/repo/confidence/updated_at/source/hash）
    for col in (
        "kind TEXT NOT NULL DEFAULT 'note'",
        "scope TEXT NOT NULL DEFAULT 'unclassified'",
        "task_id TEXT",
        "source_task TEXT",
        "tags_json TEXT NOT NULL DEFAULT '[]'",
        "repo TEXT",
        "module TEXT",
        "confidence REAL NOT NULL DEFAULT 0.5",
        "updated_at TEXT",
        "source TEXT NOT NULL DEFAULT 'agent'",
        "content_hash TEXT",
    ):
        try:
            conn.execute(f"ALTER TABLE notes ADD COLUMN {col}")
        except sqlite3.OperationalError:
            pass
    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_notes_role_task_kind "
        "ON notes(role_slug, task_id, kind, created_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_notes_role_scope_updated "
        "ON notes(role_slug, scope, updated_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_notes_role_repo ON notes(role_slug, repo)",
        "CREATE INDEX IF NOT EXISTS idx_notes_repo_scope ON notes(repo, scope)",
        "CREATE INDEX IF NOT EXISTS idx_lessons_repo_status ON lessons(repo, status)",
        "CREATE INDEX IF NOT EXISTS idx_tasks_repo ON tasks(repo)",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass
    conn.commit()
    _ensure_notes_fts(conn)
    _rebuild_notes_fts_once(conn)
    _migrate_notes_metadata(conn)
    _migrate_legacy_note_scopes(conn)
    _ensure_notes_path_unique(conn)
    _rebuild_memory_fts_once(conn)
    _reset_legacy_token_usage_once(conn)
    _migrate_channel_knowledge_v1(conn)
    _migrate_channel_knowledge_harvest_v2(conn)
    _migrate_issue_board_v1(conn)
    # v1.83 H3: additive HumanTodo table (no SCHEMA_VERSION bump).
    _migrate_human_todos_v1(conn)
    # S2 #313: additive ``source`` column + backfill (no SCHEMA_VERSION bump).
    _migrate_human_todos_source_v1(conn)
    # #444: persisted run delivery queue (additive; no SCHEMA_VERSION bump).
    _migrate_run_deliveries_v1(conn)
    # v1.84: additive mention delivery outbox (no SCHEMA_VERSION bump).
    _migrate_mention_deliveries_v1(conn)
    # v1.86.1: per-recipient reply request identity/address columns.
    _migrate_mention_requests_v1(conn)
    _migrate_task_deliverables_v1(conn)
    _migrate_finding_external_submit_v1(conn)
    # v1.83 H2: additive finding evidence refs (no SCHEMA_VERSION bump).
    _migrate_finding_evidence_v1(conn)
    # v1.83 H9: structured rework targets/criteria and final-review counter.
    _migrate_decision_rework_v1(conn)
    _migrate_task_rework_v1(conn)
    _migrate_knowledge_hits_v1(conn)
    _migrate_task_workspace_v1(conn)
    _migrate_slice_context_v1(conn)
    _migrate_slice_context_v2(conn)
    _migrate_context_handoff_v1(conn)
    _migrate_run_autoheal_v1(conn)
    _migrate_context_packet_v1(conn)
    _migrate_context_stage_v1(conn)
    _migrate_run_recovery_v1(conn)
    # v1.85: turn-end completion policy (additive; no SCHEMA_VERSION bump).
    _migrate_run_completion_policy_v1(conn)
    # #337: per-run pinned published snapshot identity + digest (additive).
    _migrate_run_snapshot_pin_v1(conn)
    # #338: workflow-fixed role -> published snapshot version map (additive).
    _migrate_workflow_snapshot_map_v1(conn)
    # #368: technical-failure retry note injected into the cold retry CIC.
    _migrate_workflow_failure_note_v1(conn)
    _migrate_dispatch_child_v1(conn)
    _migrate_delegation_scope_v1(conn)
    _migrate_delegation_request_v1(conn)
    _migrate_wake_requests_v1(conn)
    _migrate_wake_requests_v2(conn)
    _migrate_task_starvation_v1(conn)
    # #304: additive blockage record with reason timeline; legacy rows copied.
    _migrate_task_blockage_v1(conn)
    # #306: structured claim-denial facts on the blockage record (additive).
    _migrate_blockage_gate_facts_v1(conn)
    _migrate_dispatch_notify_v1(conn)
    _migrate_context_return_v1(conn)
    _migrate_context_return_v2(conn)
    _migrate_context_return_v3(conn)
    _migrate_claim_release_v1(conn)
    _migrate_subagents_v1(conn)
    _migrate_subagents_v2(conn)
    _migrate_subagent_hint_v1(conn)
    _migrate_knowledge_repos_v1(conn)
    _migrate_notes_repo_ids_v2(conn)
    _migrate_knowledge_quality_v1(conn)
    _migrate_task_knowledge_version_v1(conn)
    _migrate_repo_split_v1(conn)
    _migrate_knowledge_completion_v1(conn)
    # #366: content-level completion idempotency (request hash; additive).
    _migrate_knowledge_completion_v2(conn)
    # Ticket #267: lessons lifecycle columns; archive approved-but-incomplete legacy cards.
    _migrate_lessons_lifecycle_v1(conn)
    # Ticket #268: rebuild lessons.md exports from the DB (clears append drift).
    _migrate_lessons_projection_v1(conn)
    # Ticket #269: relevance retrieval recall counters + event ledger.
    _migrate_lessons_retrieval_v1(conn)
    _migrate_rsi_v150(conn)
    # v1.85.1 #332: observation business-key identity (additive; no bump).
    _migrate_rsi_observations_v1(conn)
    # v1.85 ticket 03: append-only role execution evaluation family (additive).
    _migrate_role_evaluations_v1(conn)
    # #331: CAS publish pointer separating saved draft from published/effective.
    _migrate_role_publish_v1(conn)
    # #340: bind each publish's rollback target at publish time (additive).
    _migrate_role_publish_rollback_v1(conn)
    # #345: retrieval index recorded by each published snapshot (additive).
    _migrate_role_snapshot_knowledge_v1(conn)
    # #342: approval/evaluation digest binding (baseline/candidate/suite/config).
    _migrate_eval_digest_binding_v1(conn)
    # #367: additive baseline replay cache for paired RSI evaluation.
    _migrate_eval_replay_cache_v1(conn)
    # #382: additive context-fit shadow observation ledger.
    _migrate_context_remediations_v1(conn)
    # #386: additive per-step window/catalog override.
    _migrate_context_fit_step_overrides_v1(conn)
    # #391: additive PlanningFeedback ledger.
    _migrate_context_fit_anomalies_v1(conn)
    # #339: label unreproducible legacy rows. The initial publish seal itself
    # is a services-layer startup entry point (db must not import services).
    _migrate_unpinned_legacy_v1(conn)
    _migrate_clarification_v1(conn)
    _migrate_clarification_ledger_v1(conn)
    _migrate_clarification_brief_deltas_v1(conn)
    # #459: task-scoped question lifecycle records for BriefSession.
    _migrate_clarification_question_lifecycle_v1(conn)
    # #461: structured question metadata + resolution evidence.
    _migrate_clarification_question_lifecycle_v2(conn)
    # #351: tasks columns recording who/when accepted assumption/risk impact.
    _migrate_clarification_scope_ack_v1(conn)
    _migrate_lobby_indexes_v1(conn)
    # #449: task list pagination/filter indexes (idempotent; same-v5 safe).
    _migrate_task_list_indexes_v1(conn)
    # #452: retention/history query indexes (idempotent; same-v5 restart safe).
    _migrate_retention_indexes_v1(conn)
    # #491: additive request_id trace columns (runs/workflows/wake_requests).
    _migrate_request_trace_v1(conn)
    _migrate_background_jobs_v1(conn)
    # #487: unified durable queue columns on jobs/deliveries/wake (additive).
    _migrate_work_queue_contract_v1(conn)
    _migrate_sandbox_v160(conn)
    _migrate_sandbox_jobs_v160(conn)
    _migrate_slice_spec_v1(conn)
    _migrate_slice_lock_v1(conn)
    _migrate_slice_replan_v1(conn)
    _migrate_decision_verdicts_v1(conn)
    # v1.8x #221: Context Packet manifest address/session/recovery columns.
    _migrate_context_packet_v2(conn)
    _migrate_stage_slot_v1(conn)
    _migrate_slice_cycle_v1(conn)
    _migrate_role_slice_context_v1(conn)
    _migrate_slice_cycle_v2(conn)
    _migrate_check_ledger_v1(conn)
    _migrate_runtime_canary_v162(conn)
    _migrate_runtime_canary_v170(conn)
    _migrate_artifact_gate_v1(conn)
    _migrate_deliverable_contract_v1(conn)
    # v1.70 SCHEMA_VERSION=2 aggregate step: hot-path indexes + overrun_chars.
    _migrate_schema_v170(conn)
    # v1.71 SCHEMA_VERSION=3 aggregate step: idempotent slice_key -> cycle_key
    # backfill across every compat table (legacy columns stay readable).
    _migrate_schema_v171(conn)
    # v1.71 #180: cursor identity moves to cycle_key so stopping legacy dual-write
    # does not merge per-cycle inbox cursors.
    _migrate_inbox_cursor_cycle_v1(conn)
    # v1.72 SCHEMA_VERSION=4 aggregate step: explicit deliverable -> finding link.
    _migrate_schema_v172(conn)
    # v1.81 #282: nullable planner-run brief version (additive; no version bump).
    _migrate_brief_pin_v1(conn)
    # v1.81 #281: nullable draft brief version for approval compare (additive).
    _migrate_draft_brief_version_v1(conn)
    # v1.84 #321: lesson exact identity (fingerprint + repo-scoped dedup_key).
    _migrate_lesson_identity_v1(conn)
    # v1.84.1 follow-up: sparse candidate token index (additive).
    _migrate_lesson_tokens_v1(conn)
    # v1.84 #324: durable needs_review marker so ambiguous submissions do not
    # also produce the generic swept lesson card.
    _migrate_lesson_consolidation_v1(conn)
    # #451: shadow decision fingerprint state for repeated-pass dedupe.
    _migrate_lesson_consolidation_shadow_v1(conn)
    # v1.8x #208 expand: additive execution shadow tables; old reads stay authoritative.
    ensure_execution_expand(conn)
    # v1.8x #209: one-time idempotent backfill; ambiguous rows are quarantined.
    backfill_execution_expand(conn)
    # v1.8x #210: explicit context-slot shadow table; old slot table stays authoritative.
    ensure_context_expand(conn)
    # v1.8x #211: explicit inbox-cursor shadow table; old cycle cursor stays authoritative.
    ensure_inbox_expand(conn)
    # v1.82: notification-only inbox items can be acknowledged by the human.
    ensure_inbox_ack(conn)
    # v1.8x #222: unified visibility column + backfill; default slice (spec §4.8).
    ensure_visibility_expand(conn)
    # v1.8x #212: approved revision + Meeple binding shadow tables.
    ensure_revision_expand(conn)
    # v1.8x #213: candidate/agent/acceptance evidence shadow tables.
    ensure_evidence_expand(conn)
    # v1.8x #216: Cycle Split Plan / Cycle / materials tables.
    ensure_split_plan_expand(conn)
    # v1.8x #223: entry material deliveries/reads + Cycle Working Set tables.
    ensure_working_set_expand(conn)
    # v1.8x #232: stable deliverable/finding identity + execution coordinates.
    ensure_deliverable_coords(conn)
    # v1.8x #234: canonical sandbox tier + execution coordinates; tier stays readable.
    ensure_sandbox_expand(conn)
    # v1.8x #225: reply-run fields on runs (explicit mention routing).
    ensure_reply_expand(conn)
    # v1.8x #231: canonical event coordinates + legacy backfill (expand only).
    ensure_event_coords(conn)
    conn.commit()
    # 启动哨兵：升级/双写遗漏时发现「只有 slice_key、没有 cycle_key」的旧行。
    queries.warn_missing_cycle_keys(conn)
