"""SQLite state layer.

Design stance (§1.5): files are the source of truth; SQLite stores state,
events, and the search index. Each app instance owns one connection (see
`main.create_app`), so tests get isolated per-`create_app` DBs.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 1
SCHEMA_VERSION_KEY = "schema.version"

logger = logging.getLogger(__name__)


class SchemaVersionError(RuntimeError):
    """数据库 schema 版本高于当前代码可理解的版本。"""


SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS runtimes (
    id                TEXT PRIMARY KEY,
    display_name      TEXT NOT NULL,
    executable_path   TEXT NOT NULL,
    detected_version  TEXT,
    status            TEXT NOT NULL DEFAULT 'unverified',  -- ready|unverified|unhealthy|missing
    capabilities      TEXT NOT NULL DEFAULT '{}',
    definition_hash   TEXT,
    last_probe_at     TEXT,
    last_probe_log    TEXT,
    enabled           INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS roles (
    slug            TEXT PRIMARY KEY,
    display_name    TEXT NOT NULL,
    avatar_color    TEXT,
    avatar          TEXT,
    home_path       TEXT NOT NULL,
    definition_json TEXT NOT NULL DEFAULT '{}',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    enabled         INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS tasks (
    id               TEXT PRIMARY KEY,
    title            TEXT NOT NULL,
    type             TEXT,
    status           TEXT NOT NULL DEFAULT 'todo',  -- todo|in_progress|in_review|done|closed(人工终止)
    priority         TEXT,
    tags_json        TEXT NOT NULL DEFAULT '[]',
    repo             TEXT,                                -- 主知识主题（知识 repo 名）
    knowledge_mode   TEXT NOT NULL DEFAULT 'auto',        -- auto|bound|local|temp|legacy
    base_branch      TEXT,
    scope_paths_json TEXT NOT NULL DEFAULT '[]',
    knowledge_repos_locked INTEGER NOT NULL DEFAULT 0,
    description      TEXT,
    acceptance_json  TEXT NOT NULL DEFAULT '[]',
    workflow_weight  TEXT,                          -- 人工覆盖：light|standard|strict
    workflow_weight_source TEXT,
    workflow_weight_reason TEXT,
    assignee         TEXT,
    lease_expires_at TEXT,
    claimed_at       TEXT,
    created_by       TEXT,
    parent_id        TEXT,
    parent_step_id   TEXT,                          -- 委派工单：父任务下的 workflow step
    artifact_step_id TEXT,                          -- 委派血缘：被修复产物的来源步骤
    blocking_step_id TEXT,                          -- 委派血缘：等待该交付的步骤
    reason           TEXT,                          -- 委派原因（血缘说明）
    due_at           TEXT,                          -- 委派工单截止时间（展示/后续告警）
    review_rejected_at TEXT,                        -- 最终评审驳回后等待返工；阻止自动回弹
    -- DEPRECATED: 旧版美元成本字段，仅保留兼容；不再写入/展示。Token 见 token_usage。
    cost_budget_usd  REAL,
    cost_used_usd    REAL NOT NULL DEFAULT 0,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    archived_at      TEXT
);

-- 任务数据存储（与知识库完全分开）：每个任务一个 workspace 目录。
CREATE TABLE IF NOT EXISTS task_workspaces (
    id           TEXT PRIMARY KEY,
    task_id      TEXT NOT NULL UNIQUE,
    path         TEXT NOT NULL,
    kind         TEXT NOT NULL DEFAULT 'data',   -- data|git_worktree
    source_repo  TEXT,                            -- 可选 Git 来源；不是知识 repo
    base_branch  TEXT,
    status       TEXT NOT NULL DEFAULT 'active',  -- active|archived|deleted
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_task_workspaces_status
    ON task_workspaces(status, updated_at);

CREATE TABLE IF NOT EXISTS task_deps (
    task_id    TEXT NOT NULL,
    depends_on TEXT NOT NULL,
    PRIMARY KEY (task_id, depends_on)
);

-- 结构化委派请求：PM/协调者登记意图，只唤醒父 step 角色；
-- 父 step 角色消费后才创建 tasks 行（谁委派谁创建）。
CREATE TABLE IF NOT EXISTS delegation_requests (
    id                TEXT PRIMARY KEY,
    task_id           TEXT NOT NULL,
    workflow_id       TEXT,
    parent_step_id    TEXT NOT NULL,
    assignee          TEXT NOT NULL,
    artifact_step_id  TEXT,
    blocking_step_id  TEXT,
    scope_paths_json  TEXT NOT NULL DEFAULT '[]',
    acceptance_json   TEXT NOT NULL DEFAULT '[]',
    title             TEXT,
    description       TEXT,
    reason            TEXT,
    ttl_seconds       INTEGER,
    due_at            TEXT,
    requested_by      TEXT NOT NULL,
    status            TEXT NOT NULL DEFAULT 'pending',  -- pending|consumed|cancelled
    created_task_id   TEXT,
    consumed_at       TEXT,
    consumed_by       TEXT,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_delegation_requests_task
    ON delegation_requests(task_id, status, created_at);

CREATE TABLE IF NOT EXISTS task_assignees (
    task_id   TEXT NOT NULL,
    role_slug TEXT NOT NULL,
    joined_at TEXT NOT NULL,
    PRIMARY KEY (task_id, role_slug)
);

-- 任务的知识检索范围（与单值 tasks.repo 执行仓库分离）。
CREATE TABLE IF NOT EXISTS task_knowledge_repos (
    task_id           TEXT NOT NULL,
    repo              TEXT NOT NULL,
    source            TEXT NOT NULL DEFAULT 'auto',     -- auto|cindy|human|inherited|agent|migrated
    status            TEXT NOT NULL DEFAULT 'applied',  -- applied|suggested|dismissed
    confidence        REAL NOT NULL DEFAULT 0,
    score             REAL NOT NULL DEFAULT 0,
    matched_tags_json TEXT NOT NULL DEFAULT '[]',
    reason            TEXT,
    scope             TEXT NOT NULL DEFAULT 'shared',   -- shared=主题知识库只读；local=任务级 workspace 内
    repo_id           TEXT,
    path              TEXT,                              -- local repo 在 task workspace 内的路径
    is_primary        INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    PRIMARY KEY (task_id, repo)
);
CREATE INDEX IF NOT EXISTS idx_task_knowledge_repos_repo
    ON task_knowledge_repos(repo, status);

-- 主题知识库注册表（跨任务；任务级 local repo 不在此表，晋升后才登记）。
CREATE TABLE IF NOT EXISTS knowledge_repos (
    id            TEXT PRIMARY KEY,           -- repo_key(display_name)
    display_name  TEXT NOT NULL,
    description   TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL DEFAULT 'active', -- active|merged|archived
    merged_into   TEXT,
    locked        INTEGER NOT NULL DEFAULT 0,
    auto_created  INTEGER NOT NULL DEFAULT 0,
    needs_review  INTEGER NOT NULL DEFAULT 0,
    created_by    TEXT,
    source_task_id TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS knowledge_repo_aliases (
    alias_key  TEXT PRIMARY KEY,
    repo_id    TEXT NOT NULL,
    alias      TEXT NOT NULL,
    created_at TEXT NOT NULL
);

-- 主题知识库卡片（文件真相：data/knowledge-repos/<repo_id>/cards/*.md）。
CREATE TABLE IF NOT EXISTS repo_knowledge (
    id            TEXT PRIMARY KEY,
    repo_id       TEXT NOT NULL,
    repo          TEXT NOT NULL,               -- denormalized display name
    kind          TEXT NOT NULL,
    authority     TEXT NOT NULL DEFAULT 'reference',
    status        TEXT NOT NULL DEFAULT 'proposed',
    title         TEXT NOT NULL,
    tldr          TEXT NOT NULL,
    body_md       TEXT NOT NULL,
    fields_json   TEXT NOT NULL DEFAULT '{}',
    tags_json     TEXT NOT NULL DEFAULT '[]',
    source_task_id TEXT,
    source_step_id TEXT,
    source_role   TEXT,
    source_event  TEXT,
    provenance_json TEXT NOT NULL DEFAULT '{}',
    content_hash  TEXT,
    version       INTEGER NOT NULL DEFAULT 1,
    confidence    REAL NOT NULL DEFAULT 0.5,
    completeness  REAL NOT NULL DEFAULT 0,
    approved_at   TEXT,
    approved_by   TEXT,
    expires_at    TEXT,
    review_at     TEXT,
    conflicts_json TEXT NOT NULL DEFAULT '[]',
    hit_count     INTEGER NOT NULL DEFAULT 0,
    last_hit_at   TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_repo_knowledge_repo_status
    ON repo_knowledge(repo_id, status, kind, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_repo_knowledge_source_task
    ON repo_knowledge(source_task_id);
CREATE TABLE IF NOT EXISTS repo_knowledge_versions (
    knowledge_id TEXT NOT NULL,
    version      INTEGER NOT NULL,
    title        TEXT,
    tldr         TEXT,
    body_md      TEXT,
    fields_json  TEXT,
    authority    TEXT,
    status       TEXT,
    source_task_id TEXT,
    source_step_id TEXT,
    created_at   TEXT,
    created_by   TEXT,
    PRIMARY KEY (knowledge_id, version)
);

-- DEPRECATED: 旧版角色耐久准则的 DB 镜像/审计（文件 PRINCIPLES.md 是真相）。
-- 已无任何代码读写该表；保留表结构仅为兼容旧库，不再新增迁移。
CREATE TABLE IF NOT EXISTS role_principles (
    role_slug    TEXT PRIMARY KEY,
    content      TEXT NOT NULL,
    content_hash TEXT,
    updated_at   TEXT NOT NULL,
    updated_by   TEXT
);

-- 经验捕获幂等账本（Phase 2）。
CREATE TABLE IF NOT EXISTS knowledge_captures (
    id          TEXT PRIMARY KEY,
    task_id     TEXT NOT NULL,
    trigger     TEXT NOT NULL,
    trigger_key TEXT NOT NULL,
    repo_id     TEXT,
    card_id     TEXT,
    target      TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'proposed',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    UNIQUE(task_id, trigger, trigger_key)
);

-- 工作流（Cindy 生成，属于一个高层 Task）：步骤状态机，步骤不是独立 task 行。
-- 跨角色可并行；同一角色的多个步骤由引擎串行调度。
CREATE TABLE IF NOT EXISTS workflows (
    id              TEXT PRIMARY KEY,
    task_id         TEXT NOT NULL,
    definition_json TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'running',  -- running|done|terminated
    created_by      TEXT,
    created_at      TEXT NOT NULL,
    approved_at     TEXT,
    updated_at      TEXT NOT NULL,
    termination_reason TEXT,
    terminated_at   TEXT,
    previous_workflow_id TEXT,
    execution_no    INTEGER NOT NULL DEFAULT 1,
    weight          TEXT NOT NULL DEFAULT 'standard', -- light|standard|strict
    weight_source   TEXT NOT NULL DEFAULT 'default',  -- cindy|human|heuristic|default
    weight_reason   TEXT,
    definition_hash TEXT,
    finished_at     TEXT,
    -- definition_json 的形状版本；NULL/1 = legacy，2 = 严格 schema。
    definition_schema_version INTEGER
);

CREATE TABLE IF NOT EXISTS workflow_steps (
    workflow_id      TEXT NOT NULL,
    step_id          TEXT NOT NULL,
    title            TEXT NOT NULL,
    role_slug        TEXT NOT NULL,
    instructions     TEXT,
    depends_on_json  TEXT NOT NULL DEFAULT '[]',
    acceptance_json  TEXT NOT NULL DEFAULT '[]',
    gate             INTEGER NOT NULL DEFAULT 0,   -- 1 = 提交后需人工审核
    reviewer         TEXT,                          -- 验证者角色（必须不同于执行角色）
    contract         TEXT,                          -- 契约/不变量（contract-first）
    failure_reason   TEXT,                          -- 失败归因（spec/contract/test/env/agent）
    last_nudge_at    TEXT,                          -- 停滞看门狗：上次唤醒时间
    nudge_count      INTEGER NOT NULL DEFAULT 0,    -- 停滞唤醒次数（超过上限交给自动恢复）
    recovery_count   INTEGER NOT NULL DEFAULT 0,    -- 自动恢复重试次数（跨 run 累计）
    next_retry_at    TEXT,                          -- 自动恢复的下次可调度时间（指数退避）
    kind             TEXT NOT NULL DEFAULT 'task',   -- task | decision | plan_slices | external
    on_reject_json   TEXT NOT NULL DEFAULT '[]',     -- decision 驳回时需重做的步骤
    max_rework       INTEGER NOT NULL DEFAULT 2,
    rework_count     INTEGER NOT NULL DEFAULT 0,
    feedback         TEXT,                           -- 最近决策/评审反馈
    source_step_id   TEXT,                           -- 动态切片：生成该步骤的 plan_slices 步骤
    slice_key        TEXT,                           -- 兼容：旧语义的切片 id；读模型重解释为 cycle
    cycle_key        TEXT,                           -- 读模型：所属 cycle（同 slice_key 分组）
    slice_kind       TEXT NOT NULL DEFAULT 'plain',  -- plain|loop_body|loop_header
    body_step_id     TEXT,                           -- loop body 内的逻辑步骤 id；旧行=step_id
    parent_slice_id  TEXT,                           -- 嵌套 loop：外层 slice 行
    loop_id          TEXT,                           -- 所属 loop（step 级规划模式）
    loop_header_id   TEXT,                           -- loop 聚合节点
    slice_index      INTEGER,                        -- 同一 cycle 内的顺序
    plan_json        TEXT,                           -- plan_slices：切片计划原文
    cycle_spec_json  TEXT,                           -- loop body：所属 cycle 规格（key/title/delivers/acceptance/phase/blocked_by）
    slice_spec_json  TEXT,                           -- scope：结构化切片 spec（验收项/seam/stub）
    slice_lock_json  TEXT,                           -- scope：锁定集合（路径/配置/签名/基线）
    slice_replan_json TEXT,                          -- scope：replan 次数/原因/新旧 spec 哈希
    diff_stats_json  TEXT NOT NULL DEFAULT '{}',     -- 提交时 git numstat 增删行数（v1.62 #13）
    artifact_json    TEXT NOT NULL DEFAULT '{}',     -- 设计步骤产物 spec（branch/files/sha256/commit）
    artifact_verify_json TEXT NOT NULL DEFAULT '{}', -- 最近一次共享分支产物校验结果
    decision_authority TEXT NOT NULL DEFAULT '',     -- 空=派生；ai|human|joint
    risk_level       TEXT NOT NULL DEFAULT 'normal', -- normal|high|critical
    reversible       INTEGER NOT NULL DEFAULT 1,
    escalate_json    TEXT NOT NULL DEFAULT '[]',     -- 触发器列表
    decision_question TEXT,
    decision_options_json TEXT NOT NULL DEFAULT '[]',
    evidence_json    TEXT NOT NULL DEFAULT '[]',
    evidence_required INTEGER NOT NULL DEFAULT 0,
    subagent_hint    INTEGER NOT NULL DEFAULT 0,  -- 1 = 该 step 注入只读 subagent 调查提示
    packet_id        TEXT,
    submitted_at     TEXT,
    scope_paths_json TEXT NOT NULL DEFAULT '[]',
    lease_id         TEXT,
    fence_token      INTEGER NOT NULL DEFAULT 0,
    status           TEXT NOT NULL DEFAULT 'pending',
    -- pending|running|submitted|approved|rejected(legacy)|failed|skipped
    run_id           TEXT,
    summary          TEXT,
    started_at       TEXT,
    ended_at         TEXT,
    updated_at       TEXT NOT NULL,
    PRIMARY KEY (workflow_id, step_id)
);

-- 任务内每个参与角色的独立工作状态（多角色并行协作）。
-- status: pending|working|submitted|released|approved
CREATE TABLE IF NOT EXISTS task_role_claims (
    task_id          TEXT NOT NULL,
    role_slug        TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'pending',
    summary          TEXT,
    run_id           TEXT,
    claimed_at       TEXT,
    lease_expires_at TEXT,
    submitted_at     TEXT,
    release_requested_at TEXT,  -- 有活跃 run 时先登记释放请求，run 结束后再 released
    updated_at       TEXT NOT NULL,
    PRIMARY KEY (task_id, role_slug)
);

CREATE TABLE IF NOT EXISTS runs (
    id                TEXT PRIMARY KEY,
    role_slug         TEXT NOT NULL,
    task_id           TEXT,
    status            TEXT NOT NULL DEFAULT 'created',
    -- 9-state lifecycle: created|projecting|running|suspended|submitted|reviewing|completed|failed|abandoned
    profile_snapshot  TEXT,
    worktree_path     TEXT,
    native_session_id TEXT,
    log_path          TEXT,
    prompt            TEXT,   -- 无任务 run（reminder / 直接消息）的唤醒提示
    started_at        TEXT,
    ended_at          TEXT
);

CREATE TABLE IF NOT EXISTS config_snapshots (
    digest       TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    created_at   TEXT NOT NULL
);

-- 角色配置版本（每次 create/update/rollback 留一版，供回滚与 diff）
CREATE TABLE IF NOT EXISTS role_versions (
    slug            TEXT NOT NULL,
    version         INTEGER NOT NULL,
    display_name    TEXT NOT NULL,
    definition_json TEXT NOT NULL,
    source          TEXT NOT NULL DEFAULT 'update',
    created_at      TEXT NOT NULL,
    PRIMARY KEY (slug, version)
);

-- 已删除角色的最小显示快照：仅用于任务/历史展示，不参与调度或角色查询。
CREATE TABLE IF NOT EXISTS role_snapshots (
    slug         TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    avatar_color TEXT,
    avatar       TEXT,
    deleted_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS role_tools (
    role_slug       TEXT PRIMARY KEY,
    preset          TEXT,
    max_tool_tokens INTEGER,
    allowlist_json  TEXT NOT NULL DEFAULT '[]',
    skills_json     TEXT NOT NULL DEFAULT '[]',
    mcp_json        TEXT NOT NULL DEFAULT '[]',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reminders (
    id             TEXT PRIMARY KEY,
    role_slug      TEXT NOT NULL,
    kind           TEXT NOT NULL,   -- cron|at|when
    cron_expr      TEXT,
    fire_at        TEXT,
    when_condition TEXT,
    prompt         TEXT,
    status         TEXT NOT NULL DEFAULT 'pending',
    next_fire_at   TEXT,
    created_at     TEXT NOT NULL
);

-- reminder 唤醒记录：用于知识管理/定时提醒结束后回收“临时拉起”的角色进程。
-- was_alive=1 表示触发前角色进程已存在；这类角色不回收，继续原来的工作。
CREATE TABLE IF NOT EXISTS reminder_wakes (
    run_id     TEXT PRIMARY KEY,
    role_slug  TEXT NOT NULL,
    was_alive  INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lessons (
    id          TEXT PRIMARY KEY,
    content     TEXT NOT NULL,
    tags_json   TEXT NOT NULL DEFAULT '[]',
    source_task TEXT,
    source_role TEXT,                             -- 提出者：角色 slug / human / NULL（旧数据）
    repo        TEXT NOT NULL DEFAULT 'shared',  -- 归属知识主题（shared = 全局经验）
    repo_id     TEXT,
    last_hit_at TEXT,
    hit_count   INTEGER NOT NULL DEFAULT 0,      -- 被检索命中并进入上下文的次数
    status      TEXT NOT NULL DEFAULT 'pending',  -- pending|approved|rejected
    created_at  TEXT NOT NULL,
    approved_at TEXT
);

CREATE TABLE IF NOT EXISTS proposals (
    id            TEXT PRIMARY KEY,
    role_slug     TEXT NOT NULL,
    field         TEXT NOT NULL,
    current_json  TEXT,
    proposed_json TEXT,
    rationale     TEXT,
    risk          TEXT,
    status        TEXT NOT NULL DEFAULT 'pending',  -- pending|approved|rejected
    created_at    TEXT NOT NULL,
    decided_at    TEXT
);

-- Token 消耗账本（run 的 result.usage；input 含 cache read/creation，output 为生成）
CREATE TABLE IF NOT EXISTS token_usage (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    role_slug             TEXT,
    task_id               TEXT,
    run_id                TEXT,
    input_tokens          INTEGER NOT NULL DEFAULT 0,
    output_tokens         INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens     INTEGER NOT NULL DEFAULT 0,
    cache_creation_tokens INTEGER NOT NULL DEFAULT 0,
    recorded_at           TEXT NOT NULL
);

-- cost_ledger 已移除：Token 统计只看 token_usage；旧库中的历史表不再读写。

CREATE TABLE IF NOT EXISTS activities (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id      TEXT,
    role_slug    TEXT,
    run_id       TEXT,
    kind         TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_activities_task_id ON activities(task_id, id);

-- 流程语义事件账本（append-only）：状态表仍是权威，events 用于审计/时间线/指标/档案。
CREATE TABLE IF NOT EXISTS events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ts              TEXT NOT NULL,
    event_type      TEXT NOT NULL,
    schema_version  INTEGER NOT NULL DEFAULT 1,
    task_id         TEXT,
    workflow_id     TEXT,
    execution_no    INTEGER,
    step_id         TEXT,
    slice_key       TEXT,
    run_id          TEXT,
    actor_type      TEXT NOT NULL DEFAULT 'system',
    actor           TEXT,
    causation_id    INTEGER,
    correlation_id  TEXT,
    source          TEXT,
    source_id       INTEGER,
    payload_json    TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_events_task ON events(task_id, id);
CREATE INDEX IF NOT EXISTS idx_events_workflow ON events(workflow_id, id);
CREATE INDEX IF NOT EXISTS idx_events_step ON events(workflow_id, step_id, id);
CREATE INDEX IF NOT EXISTS idx_events_type ON events(event_type, id);
CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_events_source
    ON events(source, source_id) WHERE source IS NOT NULL;

CREATE TABLE IF NOT EXISTS gate_packets (
    id                 TEXT PRIMARY KEY,
    task_id            TEXT NOT NULL,
    workflow_id        TEXT NOT NULL,
    execution_no       INTEGER NOT NULL DEFAULT 1,
    step_id            TEXT NOT NULL,
    kind               TEXT NOT NULL,
    revision           INTEGER NOT NULL DEFAULT 1,
    status             TEXT NOT NULL DEFAULT 'pending_human',
    authority          TEXT NOT NULL,
    question           TEXT NOT NULL,
    options_json       TEXT NOT NULL DEFAULT '[]',
    acceptance_json    TEXT NOT NULL DEFAULT '[]',
    evidence_json      TEXT NOT NULL DEFAULT '[]',
    upstream_json      TEXT NOT NULL DEFAULT '[]',
    risks_json         TEXT NOT NULL DEFAULT '[]',
    recommendation_json TEXT NOT NULL DEFAULT '{}',
    plan_review_json   TEXT NOT NULL DEFAULT '{}',
    artifact_json      TEXT NOT NULL DEFAULT '{}',
    evidence_digest    TEXT,
    sla_seconds        INTEGER,
    deadline_at        TEXT,
    -- DEPRECATED: 旧版 SLA 通知时间戳；已无读取/写入，保留列以兼容旧库。
    sla_notified_at    TEXT,
    created_by         TEXT,
    created_at         TEXT NOT NULL,
    superseded_by      TEXT,
    UNIQUE(workflow_id, step_id, revision)
);
CREATE INDEX IF NOT EXISTS idx_packets_pending ON gate_packets(status, created_at);
CREATE INDEX IF NOT EXISTS idx_packets_step
    ON gate_packets(workflow_id, step_id, revision DESC);
CREATE INDEX IF NOT EXISTS idx_packets_task
    ON gate_packets(task_id, created_at DESC);

CREATE TABLE IF NOT EXISTS decisions (
    id                 TEXT PRIMARY KEY,
    packet_id          TEXT NOT NULL,
    task_id            TEXT NOT NULL,
    workflow_id        TEXT NOT NULL,
    execution_no       INTEGER NOT NULL DEFAULT 1,
    step_id            TEXT NOT NULL,
    authority          TEXT NOT NULL,
    decider_type       TEXT NOT NULL,
    decider            TEXT NOT NULL,
    decision           TEXT NOT NULL,
    feedback           TEXT,
    reasons_json       TEXT NOT NULL DEFAULT '[]',
    rework_targets_json TEXT NOT NULL DEFAULT '[]',
    evidence_digest    TEXT,
    override_reason    TEXT,
    latency_seconds    REAL,
    verdicts_json      TEXT NOT NULL DEFAULT '[]',
    created_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_decisions_step
    ON decisions(workflow_id, step_id, id);
CREATE INDEX IF NOT EXISTS idx_decisions_task
    ON decisions(task_id, created_at);
CREATE INDEX IF NOT EXISTS idx_decisions_packet
    ON decisions(packet_id);

-- Slice 级人工决策请求（issue #27）：一个 slice（workflow_steps.step_id）同时
-- 最多一条 pending；新请求取代旧请求。答复路由/阻塞由后续 ticket 接入。
CREATE TABLE IF NOT EXISTS decision_requests (
    id              TEXT PRIMARY KEY,
    task_id         TEXT NOT NULL,
    workflow_id     TEXT NOT NULL,
    execution_no    INTEGER NOT NULL DEFAULT 1,
    slice_id        TEXT NOT NULL,
    parent_slice_id TEXT,
    cycle_key       TEXT,
    loop_id         TEXT,
    run_id          TEXT,
    questions_json  TEXT NOT NULL DEFAULT '[]',   -- 空数组 = 通用回复卡
    state           TEXT NOT NULL DEFAULT 'pending',
    -- pending|answered|superseded|cancelled
    answer_json     TEXT,
    answered_by     TEXT,
    created_at      TEXT NOT NULL,
    answered_at     TEXT,
    superseded_by   TEXT
);
CREATE INDEX IF NOT EXISTS idx_decision_requests_task
    ON decision_requests(task_id, created_at);
CREATE INDEX IF NOT EXISTS idx_decision_requests_slice
    ON decision_requests(workflow_id, slice_id, created_at);
CREATE UNIQUE INDEX IF NOT EXISTS uq_decision_requests_pending
    ON decision_requests(workflow_id, slice_id) WHERE state='pending';

-- 终态执行档案（planned vs actual、决策、证据、指标、token），不可变快照。
CREATE TABLE IF NOT EXISTS workflow_dossiers (
    workflow_id       TEXT PRIMARY KEY,
    task_id           TEXT NOT NULL,
    execution_no      INTEGER NOT NULL DEFAULT 1,
    weight            TEXT,
    status            TEXT NOT NULL,
    definition_hash   TEXT,
    dossier_json      TEXT NOT NULL,
    digest            TEXT,
    created_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_dossiers_task
    ON workflow_dossiers(task_id, created_at DESC);

-- 资源租约：step/slice/path/task。唯一活跃租约 + fencing token 防止重复执行。
CREATE TABLE IF NOT EXISTS leases (
    id            TEXT PRIMARY KEY,
    resource_type TEXT NOT NULL,             -- step|slice|path|task
    resource_key  TEXT NOT NULL,
    holder_type   TEXT NOT NULL DEFAULT 'role',
    holder        TEXT,
    run_id        TEXT,
    fence         INTEGER NOT NULL DEFAULT 1,
    status        TEXT NOT NULL DEFAULT 'active', -- active|released|expired
    acquired_at   TEXT NOT NULL,
    renewed_at    TEXT,
    expires_at    TEXT,
    meta_json     TEXT NOT NULL DEFAULT '{}'
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_leases_active_unique
    ON leases(resource_type, resource_key) WHERE status='active';
CREATE INDEX IF NOT EXISTS idx_leases_holder ON leases(holder, status);
CREATE INDEX IF NOT EXISTS idx_leases_expiry ON leases(status, expires_at);

CREATE TABLE IF NOT EXISTS audit (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    role_slug    TEXT,
    task_id      TEXT,
    action       TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at   TEXT NOT NULL
);

-- 角色常驻运行时（persistent daemon）：每角色最多一个活跃 CLI 进程。
-- session_id 是「当前加载的任务上下文槽」的镜像；真正的会话按
-- (role_slug, task_key) 保存在 role_task_sessions，切换任务时恢复对应槽。
CREATE TABLE IF NOT EXISTS role_sessions (
    role_slug      TEXT PRIMARY KEY,
    session_id     TEXT NOT NULL,
    token          TEXT,            -- 角色级会话令牌（task_id=NULL）
    model_id       TEXT,            -- 最近一次 init 事件报告的模型 id
    pid            INTEGER,
    status         TEXT NOT NULL DEFAULT 'idle',  -- starting|idle|busy|dead
    busy_since     TEXT,
    last_active_at TEXT,
    last_error     TEXT,
    updated_at     TEXT NOT NULL
);

-- 角色 × 任务上下文槽：一个角色可以在多个任务上工作，但同一时刻只执行一个。
-- 每个槽保存该任务独立的 CLI 会话、cwd、工作区和上下文水位；切回任务时
-- 用 --resume 恢复，首次进入则新建会话并注入 CIC。
CREATE TABLE IF NOT EXISTS role_task_sessions (
    role_slug      TEXT NOT NULL,
    task_key       TEXT NOT NULL,               -- task id 或 __global__
    session_id     TEXT NOT NULL DEFAULT '',
    runtime_id     TEXT,
    cwd            TEXT,                        -- CLI 会话所属目录（--resume 必须一致）
    workspace_path TEXT,                        -- 投影/工作区路径（同任务复用）
    model_id       TEXT,
    status         TEXT NOT NULL DEFAULT 'idle', -- idle|busy|dead
    context_tokens INTEGER,
    last_seen_activity_id INTEGER NOT NULL DEFAULT 0,
    last_active_at TEXT,
    last_error     TEXT,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    PRIMARY KEY (role_slug, task_key)
);

-- 上下文清单：记录每次 CIC/投影注入了哪些块（只存元数据，不存正文）。
CREATE TABLE IF NOT EXISTS context_manifests (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id       TEXT,
    role_slug    TEXT NOT NULL,
    task_id      TEXT,
    kind         TEXT NOT NULL,               -- cic|projection|packet
    stage        TEXT,                        -- planning|clarify|...（packet）
    budget_chars INTEGER NOT NULL,
    total_chars  INTEGER NOT NULL,
    overrun_chars INTEGER NOT NULL DEFAULT 0, -- 实际正文超出预算的字符数（0=未超）
    blocks_json  TEXT NOT NULL DEFAULT '[]',
    omitted_json TEXT NOT NULL DEFAULT '[]',
    created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_context_manifests_role
    ON context_manifests(role_slug, task_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_context_manifests_run
    ON context_manifests(run_id);

-- Action Cards：Agent 只能 prepare，自然人批准后以人的身份执行（HITL 一等原语）
CREATE TABLE IF NOT EXISTS action_cards (
    id          TEXT PRIMARY KEY,
    role_slug   TEXT NOT NULL,
    task_id     TEXT,
    kind        TEXT NOT NULL,                 -- task.cancel | task.reopen
    payload_json TEXT NOT NULL DEFAULT '{}',
    reason      TEXT,
    status      TEXT NOT NULL DEFAULT 'pending', -- pending|rejected|executed|failed
    result_json TEXT,
    created_at  TEXT NOT NULL,
    decided_at  TEXT
);

-- Agent Inbox 拉模式 cursor（role × task × slice；两阶段：check 读、commit 提交）
-- slice_key='' 表示 task-wide；切片上下文用实际 slice key，避免 A/B 游标互相推进。
CREATE TABLE IF NOT EXISTS role_inbox_cursors (
    role_slug        TEXT NOT NULL,
    task_id          TEXT NOT NULL,
    slice_key        TEXT NOT NULL DEFAULT '',
    last_activity_id INTEGER NOT NULL DEFAULT 0,
    updated_at       TEXT NOT NULL,
    PRIMARY KEY (role_slug, task_id, slice_key)
);

-- Agent 会话令牌（design §10 末段：X-Anvil-Session 校验该会话能否操作目标任务）
CREATE TABLE IF NOT EXISTS sessions (
    token      TEXT PRIMARY KEY,
    role_slug  TEXT NOT NULL,
    run_id     TEXT,
    task_id    TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT
);

-- 治理/运行时键值（全场冻结等全局开关）
CREATE TABLE IF NOT EXISTS settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- 目标拆解 draft（编排者产出任务树，人类审阅后落板）
CREATE TABLE IF NOT EXISTS board_drafts (
    id           TEXT PRIMARY KEY,
    workspace_id TEXT,
    goal         TEXT NOT NULL,
    tree_json    TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'pending',  -- pending|approved|rejected
    created_by   TEXT,
    created_at   TEXT NOT NULL,
    decided_at   TEXT,
    -- tree_json 的形状版本；NULL/1 = legacy，2 = 严格 schema。
    tree_schema_version INTEGER
);

-- 可复用工作流模板：模板行保存元数据；definition/layout 放在版本行。
CREATE TABLE IF NOT EXISTS workflow_templates (
    id                 TEXT PRIMARY KEY,
    name               TEXT NOT NULL,
    description        TEXT NOT NULL DEFAULT '',
    tags_json          TEXT NOT NULL DEFAULT '[]',
    use_mode           TEXT NOT NULL DEFAULT 'both',    -- seed|manual|both
    status             TEXT NOT NULL DEFAULT 'active',  -- active|archived
    source_kind        TEXT NOT NULL DEFAULT 'manual', -- manual|import_workflow|import_draft|import_sop
    source_ref_json    TEXT NOT NULL DEFAULT '{}',
    draft_version      INTEGER,
    published_version  INTEGER,
    created_by         TEXT,
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_workflow_templates_status
    ON workflow_templates(status, updated_at DESC);

CREATE TABLE IF NOT EXISTS workflow_template_versions (
    template_id        TEXT NOT NULL,
    version            INTEGER NOT NULL,
    state              TEXT NOT NULL DEFAULT 'draft', -- draft|published
    name               TEXT NOT NULL,
    description        TEXT NOT NULL DEFAULT '',
    tags_json          TEXT NOT NULL DEFAULT '[]',
    definition_json    TEXT NOT NULL,
    origin_definition_json TEXT,
    layout_json        TEXT NOT NULL DEFAULT '{}',
    validation_json    TEXT NOT NULL DEFAULT '[]',
    definition_hash    TEXT NOT NULL DEFAULT '',
    revision           INTEGER NOT NULL DEFAULT 1,
    based_on_version   INTEGER,
    provenance_json    TEXT NOT NULL DEFAULT '{}',
    created_by         TEXT,
    created_at         TEXT NOT NULL,
    published_at       TEXT,
    PRIMARY KEY (template_id, version)
);
CREATE INDEX IF NOT EXISTS idx_workflow_template_versions_state
    ON workflow_template_versions(template_id, state, version DESC);

-- 频道（工作区即频道，§B）
CREATE TABLE IF NOT EXISTS workspaces (
    id             TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    repo           TEXT,
    description    TEXT,
    knowledge_repo TEXT,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);

-- 频道参与角色（仅作自动派发偏好/展示，不是权限；无 access 等级）
CREATE TABLE IF NOT EXISTS workspace_participants (
    workspace_id TEXT NOT NULL,
    role_slug    TEXT NOT NULL,
    joined_at    TEXT NOT NULL,
    PRIMARY KEY (workspace_id, role_slug)
);

-- 旧频道成员表：仅保留一个版本做兼容/取证，新代码不再写入。
CREATE TABLE IF NOT EXISTS workspace_members (
    workspace_id TEXT NOT NULL,
    role_slug    TEXT NOT NULL,
    access       TEXT NOT NULL,  -- read|write|admin
    joined_at    TEXT NOT NULL,
    PRIMARY KEY (workspace_id, role_slug)
);

-- 频道知识卡
CREATE TABLE IF NOT EXISTS workspace_knowledge (
    id            TEXT PRIMARY KEY,
    workspace_id  TEXT NOT NULL,
    repo          TEXT,
    repo_id       TEXT,
    kind          TEXT NOT NULL,
    authority     TEXT NOT NULL DEFAULT 'reference',
    title         TEXT NOT NULL,
    tldr          TEXT NOT NULL,
    body_md       TEXT NOT NULL,
    fields_json   TEXT NOT NULL DEFAULT '{}',
    tags_json     TEXT NOT NULL DEFAULT '[]',
    source_task_id TEXT,
    source_subtask_id TEXT,
    source_knowledge_json TEXT NOT NULL DEFAULT '[]',
    owner         TEXT,
    related_json  TEXT NOT NULL DEFAULT '[]',
    supersedes_id TEXT,
    content_hash  TEXT,
    status        TEXT NOT NULL DEFAULT 'proposed',
    version       INTEGER NOT NULL DEFAULT 1,
    created_by    TEXT,
    origin        TEXT NOT NULL DEFAULT 'human',
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    approved_at   TEXT,
    approved_by   TEXT,
    expires_at    TEXT,
    last_hit_at   TEXT,
    hit_count     INTEGER NOT NULL DEFAULT 0,
    review_at     TEXT,
    conflicts_json TEXT NOT NULL DEFAULT '[]',
    completeness  REAL NOT NULL DEFAULT 0,
    template_version INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS workspace_knowledge_versions (
    knowledge_id  TEXT NOT NULL,
    version       INTEGER NOT NULL,
    title         TEXT NOT NULL,
    tldr          TEXT NOT NULL,
    body_md       TEXT NOT NULL,
    fields_json   TEXT NOT NULL DEFAULT '{}',
    authority     TEXT NOT NULL,
    status        TEXT NOT NULL,
    source_task_id TEXT,
    source_subtask_id TEXT,
    origin        TEXT NOT NULL DEFAULT 'human',
    created_at    TEXT NOT NULL,
    created_by    TEXT,
    PRIMARY KEY (knowledge_id, version)
);

-- 任务共享知识（任务参与角色共享；不是个人知识）
CREATE TABLE IF NOT EXISTS task_knowledge (
    id             TEXT PRIMARY KEY,
    task_id        TEXT NOT NULL,
    parent_task_id TEXT,
    source_subtask_id TEXT,
    origin         TEXT NOT NULL DEFAULT 'task', -- task|subtask
    kind           TEXT NOT NULL,
    title          TEXT NOT NULL,
    tldr           TEXT NOT NULL,
    body_md        TEXT NOT NULL,
    fields_json    TEXT NOT NULL DEFAULT '{}',
    tags_json      TEXT NOT NULL DEFAULT '[]',
    source_role    TEXT,
    status         TEXT NOT NULL DEFAULT 'active', -- active|archived
    hit_count      INTEGER NOT NULL DEFAULT 0,
    last_hit_at    TEXT,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_workspace_knowledge_ws_status
    ON workspace_knowledge(workspace_id, status, kind, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_workspace_knowledge_repo_status
    ON workspace_knowledge(repo, status);
CREATE UNIQUE INDEX IF NOT EXISTS idx_workspace_knowledge_harvest
    ON workspace_knowledge(workspace_id, source_task_id, kind, content_hash)
    WHERE source_task_id IS NOT NULL AND content_hash IS NOT NULL
      AND supersedes_id IS NULL;
CREATE INDEX IF NOT EXISTS idx_task_knowledge_task_status
    ON task_knowledge(task_id, status);
CREATE INDEX IF NOT EXISTS idx_task_knowledge_parent_status
    ON task_knowledge(parent_task_id, status);

-- Skill 注册表（M3）：磁盘目录仍是真相；DB 用于 CRUD、版本与跨运行时分发。
CREATE TABLE IF NOT EXISTS skills (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    description TEXT,
    content     TEXT NOT NULL DEFAULT '',
    runtime     TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS skill_versions (
    skill_id   TEXT NOT NULL,
    version    INTEGER NOT NULL,
    content    TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (skill_id, version)
);

-- MCP server 注册表（M3）：支持 stdio / http；tools_json 为最近一次握商缓存。
CREATE TABLE IF NOT EXISTS mcp_servers (
    id         TEXT PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    runtime     TEXT,
    transport   TEXT NOT NULL DEFAULT 'stdio',  -- stdio|http|sse
    command     TEXT,
    args_json   TEXT NOT NULL DEFAULT '[]',
    env_json    TEXT NOT NULL DEFAULT '{}',
    url         TEXT,
    tools_json  TEXT NOT NULL DEFAULT '[]',
    enabled    INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Memory/notes index layer (files are truth; these back search/append).
CREATE TABLE IF NOT EXISTS memories (
    id         TEXT PRIMARY KEY,
    role_slug  TEXT NOT NULL,
    content    TEXT NOT NULL,
    owner      TEXT NOT NULL DEFAULT 'self',  -- self|shared
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notes (
    id         TEXT PRIMARY KEY,
    role_slug  TEXT NOT NULL,
    path       TEXT NOT NULL,
    content    TEXT NOT NULL,
    created_at TEXT NOT NULL,
    -- 知识元数据：scope=task 仅同任务可见；scope=role 可跨任务复用；
    -- legacy/未知笔记保持 unclassified，默认不自动注入。
    kind          TEXT NOT NULL DEFAULT 'note',
    scope         TEXT NOT NULL DEFAULT 'unclassified',
    task_id       TEXT,
    source_task   TEXT,
    tags_json     TEXT NOT NULL DEFAULT '[]',
    repo          TEXT,
    repo_id       TEXT,
    module        TEXT,
    confidence    REAL NOT NULL DEFAULT 0.5,
    updated_at    TEXT,
    source        TEXT NOT NULL DEFAULT 'agent',
    content_hash  TEXT,
    hit_count     INTEGER NOT NULL DEFAULT 0,
    last_hit_at   TEXT
);
"""

# 问题板（Issue Board）：任务级安全 findings、审核者与完成状态。
# 放到独立 SCHEMA，既有库通过 _migrate_issue_board_v1 幂等创建。
ISSUE_BOARD_SCHEMA = """
CREATE TABLE IF NOT EXISTS task_reviewers (
    task_id   TEXT NOT NULL,
    role_slug TEXT NOT NULL,
    source    TEXT NOT NULL DEFAULT 'human',
    added_at  TEXT NOT NULL,
    PRIMARY KEY (task_id, role_slug)
);

CREATE TABLE IF NOT EXISTS task_finding_boards (
    task_id      TEXT PRIMARY KEY,
    status       TEXT NOT NULL DEFAULT 'in_progress',  -- in_progress|completed
    summary      TEXT,
    created_at   TEXT NOT NULL,
    completed_by TEXT,
    completed_at TEXT,
    reopened_by  TEXT,
    reopened_at  TEXT,
    updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS task_findings (
    id               TEXT PRIMARY KEY,
    task_id          TEXT NOT NULL,
    author_role      TEXT NOT NULL,
    workflow_id      TEXT,
    step_id          TEXT,
    run_id           TEXT,
    title            TEXT NOT NULL DEFAULT '',
    risk_type        TEXT NOT NULL DEFAULT '',
    severity         TEXT NOT NULL DEFAULT '',
    module           TEXT NOT NULL DEFAULT '',
    function_name    TEXT NOT NULL DEFAULT '',
    file_path        TEXT NOT NULL DEFAULT '',
    line_numbers     TEXT NOT NULL DEFAULT '',
    preconditions    TEXT NOT NULL DEFAULT '',
    reasoning_chain  TEXT NOT NULL DEFAULT '',
    risk_description TEXT NOT NULL DEFAULT '',
    attack_path      TEXT NOT NULL DEFAULT '',
    trigger_point    TEXT NOT NULL DEFAULT '',
    poc_status       TEXT NOT NULL DEFAULT '',  -- provided|not_verified|not_applicable
    poc              TEXT NOT NULL DEFAULT '',
    fix_priority     TEXT NOT NULL DEFAULT '',  -- P0|P1|P2|P3
    fix_suggestion   TEXT NOT NULL DEFAULT '',
    confidence       INTEGER NOT NULL DEFAULT 0, -- 0..100
    status           TEXT NOT NULL DEFAULT 'draft',
    -- draft|submitted|confirmed|false_positive|changes_requested
    decided_by       TEXT,
    decided_at       TEXT,
    decision_note    TEXT,
    version          INTEGER NOT NULL DEFAULT 1,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    submitted_at     TEXT
);

CREATE INDEX IF NOT EXISTS idx_task_findings_task_status
    ON task_findings(task_id, status, severity, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_task_reviewers_role
    ON task_reviewers(role_slug);
"""

# 任务交付件显式登记：自动聚合仍由 evidence 读模型即时计算，这里只存人工/
# 角色登记的条目。既有库通过 _migrate_task_deliverables_v1 幂等创建。
TASK_DELIVERABLES_SCHEMA = """
CREATE TABLE IF NOT EXISTS task_deliverables (
    id          TEXT PRIMARY KEY,
    task_id     TEXT NOT NULL,
    step_id     TEXT,
    kind        TEXT NOT NULL,                  -- file|url|artifact|note
    title       TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    ref         TEXT NOT NULL,
    digest      TEXT,
    created_by  TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_task_deliverables_task
    ON task_deliverables(task_id, created_at);
"""

# FTS5 is M4 (memory search); create it now if the build supports it, otherwise
# search degrades to LIKE.
FTS_SCHEMA = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts "
    "USING fts5(role_slug, content, tokenize='porter')"
)


def schema_version(conn: sqlite3.Connection) -> int | None:
    """读取当前数据库 schema 版本；旧库没有版本键时返回 None。"""
    raw = _setting(conn, SCHEMA_VERSION_KEY)
    if raw is None:
        return None
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError) as exc:
        raise SchemaVersionError(
            f"invalid {SCHEMA_VERSION_KEY} value: {raw!r}") from exc


def backup_database(path: str | Path) -> Path:
    """显式在线备份（CLI `anvil upgrade --backup`）；数据库必须已存在。"""
    target = Path(path)
    if not target.exists():
        raise FileNotFoundError(str(target))
    conn = _raw_connect(str(target))
    try:
        return _backup_database(conn, target)
    finally:
        conn.close()


def _backup_database(conn: sqlite3.Connection, path: Path) -> Path:
    """迁移前在线备份；备份失败则拒绝迁移。"""
    backups = path.parent / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    try:
        backups.chmod(0o700)
    except OSError:
        pass
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    target = backups / f"anvil-pre-upgrade-{stamp}.db"
    dst = sqlite3.connect(str(target))
    try:
        conn.backup(dst)
    finally:
        dst.close()
    try:
        target.chmod(0o600)
    except OSError:
        pass
    return target


def _remove_db_files(path: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        try:
            Path(f"{path}{suffix}").unlink()
        except FileNotFoundError:
            pass


def _restore_database(path: Path, backup: Path) -> None:
    # 先复制到临时文件再原子替换，避免恢复过程中再次失败把原库删掉。
    for suffix in ("-wal", "-shm"):
        try:
            Path(f"{path}{suffix}").unlink()
        except FileNotFoundError:
            pass
    tmp = path.with_name(f".{path.name}.restore")
    try:
        shutil.copy2(backup, tmp)
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
    try:
        path.chmod(0o600)
    except OSError:
        pass


def install_slow_sql_tracer(conn: sqlite3.Connection, threshold_ms: float,
                            *, clock=None) -> bool:
    """v1.70 M0 dev-only slow-SQL diagnostic.

    SQLite's trace callback fires *after* the previous statement finished, so the
    delta between callbacks approximates that statement's wall time. Statements
    slower than ``threshold_ms`` are logged at WARNING. Returns whether a tracer
    was installed (``threshold_ms <= 0`` disables it).
    """
    try:
        threshold = float(threshold_ms)
    except (TypeError, ValueError):
        return False
    if threshold <= 0:
        return False
    tick = clock or time.perf_counter
    state = {"started": tick(), "sql": None}

    def _trace(sql: str) -> None:
        now = tick()
        previous = state["sql"]
        if previous is not None:
            elapsed_ms = (now - state["started"]) * 1000.0
            if elapsed_ms >= threshold:
                logger.warning("slow SQL %.1fms: %s", elapsed_ms, previous)
        state["sql"] = sql
        state["started"] = now

    conn.set_trace_callback(_trace)
    return True


_SQLITE_SYNC_LEVELS = {"OFF", "NORMAL", "FULL", "EXTRA"}


def _apply_connection_pragmas(conn: sqlite3.Connection, path: str) -> None:
    """应用连接级 PRAGMA（每次连接都要设置）。

    ``journal_mode`` 是库级持久属性，刻意不在这里设置：它只在 ``connect``
    初始化时切换一次，避免每个请求连接都重复写库头。WAL 下默认
    ``synchronous=NORMAL``（可配 ``ANVIL_SQLITE_SYNC=FULL``）减少 commit fsync；
    ``cache_size`` / ``mmap_size`` 降低热点页读写开销。
    """
    from . import config as _config

    # 连接时读取 env，便于测试/运维在同一进程内切换；未设置时回落到启动配置。
    sync = str(os.environ.get("ANVIL_SQLITE_SYNC")
               or getattr(_config, "SQLITE_SYNC", "NORMAL") or "NORMAL").upper()
    if sync not in _SQLITE_SYNC_LEVELS:
        logger.warning("invalid ANVIL_SQLITE_SYNC=%r; using NORMAL", sync)
        sync = "NORMAL"
    conn.execute(f"PRAGMA synchronous={sync};")
    cache_size = int(getattr(_config, "SQLITE_CACHE_SIZE", -20000))
    conn.execute(f"PRAGMA cache_size={cache_size};")
    if path != ":memory:":
        mmap_size = max(0, int(getattr(_config, "SQLITE_MMAP_SIZE", 268435456)))
        conn.execute(f"PRAGMA mmap_size={mmap_size};")


def _raw_connect(path: str) -> sqlite3.Connection:
    # 每请求独立连接，但 FastAPI 同步依赖的 setup 与端点可能跑在不同线程池 worker，
    # 同一请求内跨线程顺序使用（无并发），需 check_same_thread=False 避免误报。
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=5000;")
    _apply_connection_pragmas(conn, path)
    # 慢 SQL 诊断默认关闭（ANVIL_SLOW_SQL_MS>0 才安装），供本地基准定位。
    from . import config as _config
    slow_sql_ms = float(getattr(_config, "SLOW_SQL_MS", 0.0) or 0.0)
    if slow_sql_ms > 0:
        install_slow_sql_tracer(conn, slow_sql_ms)
    return conn


def connect(path: str) -> sqlite3.Connection:
    """建库/升级（含建表）。仅在 create_app 时调用一次，建表后即关。

    - 数据库版本高于代码版本：启动前拒绝，不执行任何 schema 写入。
    - 无版本/旧版本：先在线备份，再跑幂等迁移，成功后写回当前版本。
    - 迁移失败：恢复迁移前备份并拒绝启动。
    """
    target = None if path == ":memory:" else Path(path)
    existed = bool(
        target is not None and target.exists() and target.stat().st_size > 0)
    conn = _raw_connect(path)
    if path != ":memory:":
        # journal_mode 是库级持久属性：只在初始化时切换 WAL 一次；
        # 请求连接（open_conn）不再重复设置。
        conn.execute("PRAGMA journal_mode=WAL;")
    backup: Path | None = None
    try:
        current = schema_version(conn)
        if current is not None and current > SCHEMA_VERSION:
            raise SchemaVersionError(
                f"database schema version {current} is newer than this "
                f"Anvil build ({SCHEMA_VERSION}); upgrade Anvil or use a "
                "matching database backup")
        pending = current is None or current < SCHEMA_VERSION
        if pending and existed and target is not None:
            backup = _backup_database(conn, target)
        try:
            init_schema(conn)
            legacy_failed = count_legacy_failed_workflows(conn)
            if legacy_failed:
                logger.warning(
                    "found %d workflow row(s) with non-existent status='failed'; "
                    "reads alias them to 'terminated' (no rewrite)", legacy_failed)
            if pending:
                _set_setting(conn, SCHEMA_VERSION_KEY, str(SCHEMA_VERSION))
                conn.commit()
        except BaseException:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            conn.close()
            if backup is not None and target is not None:
                _restore_database(target, backup)
            elif target is not None and not existed:
                _remove_db_files(target)
            raise
        if target is not None:
            try:
                target.chmod(0o600)
            except OSError:
                pass
        return conn
    except BaseException:
        try:
            conn.close()
        except sqlite3.Error:
            pass
        raise


def open_conn(path: str) -> sqlite3.Connection:
    """每请求独立连接（不重建表）。避免跨线程共享同一个 connection。"""
    return _raw_connect(path)


def count_legacy_failed_workflows(conn: sqlite3.Connection) -> int:
    """启动预检：统计仍是历史 `failed` 的 workflow 行。

    `failed` 从来不是 workflow 的真实状态（列注释只有 running|done|terminated）。
    历史脏数据不重写，由 ``workflow_payload`` 在读取时别名到 `terminated`；
    这里只计数并告警，便于运维发现旧库。
    """
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM workflows WHERE status='failed'").fetchone()
    return int(row["n"]) if row else 0


def init_schema(conn: sqlite3.Connection) -> None:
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
    _migrate_notes_metadata(conn)
    _migrate_legacy_note_scopes(conn)
    _ensure_notes_path_unique(conn)
    _rebuild_memory_fts_once(conn)
    _reset_legacy_token_usage_once(conn)
    _migrate_channel_knowledge_v1(conn)
    _migrate_channel_knowledge_harvest_v2(conn)
    _migrate_issue_board_v1(conn)
    _migrate_task_deliverables_v1(conn)
    _migrate_finding_external_submit_v1(conn)
    _migrate_knowledge_hits_v1(conn)
    _migrate_task_workspace_v1(conn)
    _migrate_slice_context_v1(conn)
    _migrate_slice_context_v2(conn)
    _migrate_context_packet_v1(conn)
    _migrate_context_stage_v1(conn)
    _migrate_run_recovery_v1(conn)
    _migrate_dispatch_child_v1(conn)
    _migrate_delegation_scope_v1(conn)
    _migrate_delegation_request_v1(conn)
    _migrate_wake_requests_v1(conn)
    _migrate_wake_requests_v2(conn)
    _migrate_task_starvation_v1(conn)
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
    _migrate_rsi_v150(conn)
    _migrate_clarification_v1(conn)
    _migrate_lobby_indexes_v1(conn)
    _migrate_sandbox_v160(conn)
    _migrate_sandbox_jobs_v160(conn)
    _migrate_slice_spec_v1(conn)
    _migrate_slice_lock_v1(conn)
    _migrate_slice_replan_v1(conn)
    _migrate_decision_verdicts_v1(conn)
    _migrate_stage_slot_v1(conn)
    _migrate_slice_cycle_v1(conn)
    _migrate_role_slice_context_v1(conn)
    _migrate_slice_cycle_v2(conn)
    _migrate_check_ledger_v1(conn)
    _migrate_runtime_canary_v162(conn)
    _migrate_runtime_canary_v170(conn)
    _migrate_artifact_gate_v1(conn)
    _migrate_query_indexes_v1(conn)
    _migrate_manifest_overrun_v1(conn)
    conn.commit()
    # 启动哨兵：升级/双写遗漏时发现「只有 slice_key、没有 cycle_key」的旧行。
    warn_missing_cycle_keys(conn)


def _setting(conn: sqlite3.Connection, key: str) -> str | None:
    try:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None
    except sqlite3.OperationalError:
        return None


def _set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, value, datetime.now(timezone.utc).isoformat()),
    )


def _ensure_workspace_knowledge_fts(conn: sqlite3.Connection) -> bool:
    """频道知识 FTS（trigram 优先）+ 同步触发器；失败则回退 LIKE。"""
    sql = (
        "CREATE VIRTUAL TABLE IF NOT EXISTS workspace_knowledge_fts USING fts5("
        "knowledge_id UNINDEXED, workspace_id UNINDEXED, kind UNINDEXED, tags, title, tldr, body_md, "
        "tokenize='trigram')"
    )
    try:
        conn.execute(sql)
    except sqlite3.OperationalError:
        try:
            conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS workspace_knowledge_fts USING fts5("
                "knowledge_id UNINDEXED, workspace_id UNINDEXED, kind UNINDEXED, tags, title, tldr, body_md, "
                "tokenize='unicode61')")
        except sqlite3.OperationalError:
            for trigger in ("workspace_knowledge_fts_ai", "workspace_knowledge_fts_ad", "workspace_knowledge_fts_au"):
                try:
                    conn.execute(f"DROP TRIGGER IF EXISTS {trigger}")
                except sqlite3.OperationalError:
                    pass
            return False
    for stmt in (
        "CREATE TRIGGER IF NOT EXISTS workspace_knowledge_fts_ai AFTER INSERT ON workspace_knowledge BEGIN "
        "INSERT INTO workspace_knowledge_fts(rowid, knowledge_id, workspace_id, kind, tags, title, tldr, body_md) "
        "VALUES (new.rowid, new.id, new.workspace_id, new.kind, new.tags_json, new.title, new.tldr, new.body_md); END",
        "CREATE TRIGGER IF NOT EXISTS workspace_knowledge_fts_ad AFTER DELETE ON workspace_knowledge BEGIN "
        "DELETE FROM workspace_knowledge_fts WHERE rowid = old.rowid; END",
        "CREATE TRIGGER IF NOT EXISTS workspace_knowledge_fts_au AFTER UPDATE ON workspace_knowledge BEGIN "
        "DELETE FROM workspace_knowledge_fts WHERE rowid = old.rowid; "
        "INSERT INTO workspace_knowledge_fts(rowid, knowledge_id, workspace_id, kind, tags, title, tldr, body_md) "
        "VALUES (new.rowid, new.id, new.workspace_id, new.kind, new.tags_json, new.title, new.tldr, new.body_md); END",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass
    return True


def _ensure_task_knowledge_fts(conn: sqlite3.Connection) -> bool:
    """任务共享知识 FTS（trigram 优先）+ 同步触发器。"""
    sql = (
        "CREATE VIRTUAL TABLE IF NOT EXISTS task_knowledge_fts USING fts5("
        "knowledge_id UNINDEXED, task_id UNINDEXED, kind UNINDEXED, tags, title, tldr, body_md, "
        "tokenize='trigram')"
    )
    try:
        conn.execute(sql)
    except sqlite3.OperationalError:
        try:
            conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS task_knowledge_fts USING fts5("
                "knowledge_id UNINDEXED, task_id UNINDEXED, kind UNINDEXED, tags, title, tldr, body_md, "
                "tokenize='unicode61')")
        except sqlite3.OperationalError:
            for trigger in ("task_knowledge_fts_ai", "task_knowledge_fts_ad", "task_knowledge_fts_au"):
                try:
                    conn.execute(f"DROP TRIGGER IF EXISTS {trigger}")
                except sqlite3.OperationalError:
                    pass
            return False
    for stmt in (
        "CREATE TRIGGER IF NOT EXISTS task_knowledge_fts_ai AFTER INSERT ON task_knowledge BEGIN "
        "INSERT INTO task_knowledge_fts(rowid, knowledge_id, task_id, kind, tags, title, tldr, body_md) "
        "VALUES (new.rowid, new.id, new.task_id, new.kind, new.tags_json, new.title, new.tldr, new.body_md); END",
        "CREATE TRIGGER IF NOT EXISTS task_knowledge_fts_ad AFTER DELETE ON task_knowledge BEGIN "
        "DELETE FROM task_knowledge_fts WHERE rowid = old.rowid; END",
        "CREATE TRIGGER IF NOT EXISTS task_knowledge_fts_au AFTER UPDATE ON task_knowledge BEGIN "
        "DELETE FROM task_knowledge_fts WHERE rowid = old.rowid; "
        "INSERT INTO task_knowledge_fts(rowid, knowledge_id, task_id, kind, tags, title, tldr, body_md) "
        "VALUES (new.rowid, new.id, new.task_id, new.kind, new.tags_json, new.title, new.tldr, new.body_md); END",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass
    return True


def _migrate_channel_knowledge_v1(conn: sqlite3.Connection) -> None:
    """v1.30 频道知识作用域基座：列、参与者、知识表与 FTS。"""
    if _setting(conn, "schema.channel_knowledge_v1"):
        return
    column_specs = [
        ("workspaces", "knowledge_repo TEXT"),
        ("tasks", "archived_at TEXT"),
        ("notes", "title TEXT"),
        ("notes", "tldr TEXT"),
        ("notes", "fields_json TEXT NOT NULL DEFAULT '{}'"),
        ("notes", "practice_task_id TEXT"),
        ("notes", "practice_run_id TEXT"),
        ("notes", "outcome TEXT"),
        ("notes", "verified_at TEXT"),
        ("notes", "status TEXT NOT NULL DEFAULT 'active'"),
        ("notes", "source_knowledge_json TEXT NOT NULL DEFAULT '[]'"),
        ("lessons", "title TEXT"),
        ("lessons", "tldr TEXT"),
        ("lessons", "fields_json TEXT NOT NULL DEFAULT '{}'"),
        ("memories", "title TEXT"),
        ("memories", "tldr TEXT"),
        ("memories", "fields_json TEXT NOT NULL DEFAULT '{}'"),
        ("memories", "practice_task_id TEXT"),
        ("memories", "practice_run_id TEXT"),
        ("memories", "outcome TEXT"),
        ("memories", "verified_at TEXT"),
        ("memories", "status TEXT NOT NULL DEFAULT 'active'"),
        ("memories", "source_knowledge_json TEXT NOT NULL DEFAULT '[]'"),
    ]
    for table, spec in column_specs:
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {spec}")
        except sqlite3.OperationalError:
            pass
    try:
        conn.execute(
            "INSERT OR IGNORE INTO workspace_participants (workspace_id, role_slug, joined_at) "
            "SELECT workspace_id, role_slug, joined_at FROM workspace_members"
        )
    except sqlite3.OperationalError:
        pass
    # 旧知识回填可读标题/摘要；正文仍是 content。
    for table in ("notes", "lessons", "memories"):
        try:
            rows = conn.execute(
                f"SELECT id, content FROM {table} WHERE title IS NULL OR title=''"
            ).fetchall()
            for row in rows:
                text = (row["content"] or "").strip()
                title = text.splitlines()[0][:80] if text else ""
                tldr = " ".join(text.split())[:200]
                conn.execute(
                    f"UPDATE {table} SET title=?, tldr=? WHERE id=?",
                    (title, tldr, row["id"]),
                )
        except sqlite3.OperationalError:
            pass
    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_tasks_status_archived ON tasks(status, archived_at)",
        "CREATE INDEX IF NOT EXISTS idx_notes_role_status ON notes(role_slug, status, updated_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_workspace_knowledge_ws_status "
        "ON workspace_knowledge(workspace_id, status, kind, created_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_workspace_knowledge_repo_status "
        "ON workspace_knowledge(repo, status)",
        "CREATE INDEX IF NOT EXISTS idx_task_knowledge_task_status "
        "ON task_knowledge(task_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_task_knowledge_parent_status "
        "ON task_knowledge(parent_task_id, status)",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass
    _ensure_workspace_knowledge_fts(conn)
    _ensure_task_knowledge_fts(conn)
    _set_setting(conn, "schema.channel_knowledge_v1", "1")
    conn.commit()


def _migrate_channel_knowledge_harvest_v2(conn: sqlite3.Connection) -> None:
    """v2：唯一索引只约束“收割行”（supersedes_id IS NULL）。

    必须独立于 v1 标记执行：v1.30.0–v1.30.8 的库已有 `schema.channel_knowledge_v1`
    标记，但旧唯一索引没有谓词；若放进 v1 的早退分支，升级库永远不会重建索引，
    已批准卡生成同内容新提案时会撞 UNIQUE 约束。
    """
    if _setting(conn, "schema.workspace_knowledge_harvest_v2"):
        return
    try:
        conn.execute("DROP INDEX IF EXISTS idx_workspace_knowledge_harvest")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_workspace_knowledge_harvest "
            "ON workspace_knowledge(workspace_id, source_task_id, kind, content_hash) "
            "WHERE source_task_id IS NOT NULL AND content_hash IS NOT NULL "
            "AND supersedes_id IS NULL")
    except sqlite3.OperationalError:
        pass
    _set_setting(conn, "schema.workspace_knowledge_harvest_v2", "1")
    conn.commit()


def _migrate_finding_external_submit_v1(conn: sqlite3.Connection) -> None:
    """问题板 finding → 外部问题跟踪服务器的提交历史与最新外部引用。"""
    if _setting(conn, "schema.finding_external_submit_v1"):
        return
    for spec in (
        "external_id TEXT",
        "external_source TEXT",
        "external_submitted_at TEXT",
    ):
        try:
            conn.execute(f"ALTER TABLE task_findings ADD COLUMN {spec}")
        except sqlite3.OperationalError:
            pass
    try:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS task_finding_submissions (
                id           TEXT PRIMARY KEY,
                task_id      TEXT NOT NULL,
                finding_id   TEXT NOT NULL,
                source       TEXT NOT NULL,
                external_id  TEXT,
                status       TEXT NOT NULL,
                error        TEXT,
                request_json TEXT NOT NULL DEFAULT '{}',
                response_json TEXT NOT NULL DEFAULT '{}',
                submitted_by TEXT,
                created_at   TEXT NOT NULL
            )""")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_task_finding_submissions "
            "ON task_finding_submissions(task_id, finding_id, created_at DESC)")
    except sqlite3.OperationalError:
        pass
    _set_setting(conn, "schema.finding_external_submit_v1", "1")
    conn.commit()


def _migrate_issue_board_v1(conn: sqlite3.Connection) -> None:
    """问题板：tasks 开关 + reviewers/board/findings 表。"""
    if _setting(conn, "schema.issue_board_v1"):
        return
    try:
        conn.execute(
            "ALTER TABLE tasks ADD COLUMN issue_board_enabled "
            "INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    conn.executescript(ISSUE_BOARD_SCHEMA)
    _set_setting(conn, "schema.issue_board_v1", "1")
    conn.commit()


def _migrate_task_deliverables_v1(conn: sqlite3.Connection) -> None:
    """任务交付件显式登记表（幂等建表，不升全局 SCHEMA_VERSION）。"""
    if _setting(conn, "schema.task_deliverables_v1"):
        return
    conn.executescript(TASK_DELIVERABLES_SCHEMA)
    _set_setting(conn, "schema.task_deliverables_v1", "1")
    conn.commit()


def _migrate_knowledge_hits_v1(conn: sqlite3.Connection) -> None:
    """单条知识命中计数：notes/lessons/task_knowledge 增加 hit_count/last_hit_at。"""
    if _setting(conn, "schema.knowledge_hits_v1"):
        return
    column_specs = [
        ("notes", "hit_count INTEGER NOT NULL DEFAULT 0"),
        ("notes", "last_hit_at TEXT"),
        ("lessons", "hit_count INTEGER NOT NULL DEFAULT 0"),
        ("task_knowledge", "hit_count INTEGER NOT NULL DEFAULT 0"),
        ("task_knowledge", "last_hit_at TEXT"),
    ]
    for table, spec in column_specs:
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {spec}")
        except sqlite3.OperationalError:
            pass
    _set_setting(conn, "schema.knowledge_hits_v1", "1")
    conn.commit()


def _migrate_task_workspace_v1(conn: sqlite3.Connection) -> None:
    """任务工作空间：role_task_sessions 增加 workspace_kind / 最近投影 run。

    task_workspaces / context_manifests 由 SCHEMA 的 CREATE IF NOT EXISTS 创建，
    这里只补既有表的列，保持旧库可升级。
    """
    if _setting(conn, "schema.task_workspace_v1"):
        return
    for spec in (
        "workspace_kind TEXT",              # task_workspace|exec_worktree|role_home
        "last_projected_run_id TEXT",
    ):
        try:
            conn.execute(f"ALTER TABLE role_task_sessions ADD COLUMN {spec}")
        except sqlite3.OperationalError:
            pass
    _set_setting(conn, "schema.task_workspace_v1", "1")
    conn.commit()


def _migrate_slice_context_v1(conn: sqlite3.Connection) -> None:
    """Slice-scoped role contexts + independent dispatched tasks.

    `role_task_sessions.task_key` becomes an opaque context key; explicit
    task_id/slice_key columns keep task-scoped cleanup from parsing it.
    """
    if _setting(conn, "schema.slice_context_v1"):
        return

    for table, specs in (
        ("runs", (
            "slice_key TEXT",
            "wake_note TEXT",
            "dispatch_id TEXT",
            "origin TEXT",
            "context_return_context_key TEXT",
            "context_return_run_id TEXT",
            "context_return_after_turn INTEGER NOT NULL DEFAULT 0",
            "context_returned_at TEXT",
        )),
        ("tasks", (
            "source_task_id TEXT",
            "source_slice_key TEXT",
            "source_step_id TEXT",
            "source_workflow_id TEXT",
            "requested_by TEXT",
            "dispatch_status TEXT NOT NULL DEFAULT 'none'",
            "dispatch_reason TEXT",
            "dispatch_reason_json TEXT",
        )),
        ("role_sessions", (
            "current_context_key TEXT",
            "current_slice_key TEXT",
        )),
        ("role_task_sessions", (
            "task_id TEXT",
            "slice_key TEXT",
        )),
        ("notes", (
            "slice_key TEXT",
        )),
    ):
        for spec in specs:
            try:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {spec}")
            except sqlite3.OperationalError:
                pass

    for row in conn.execute(
            "SELECT role_slug, task_key FROM role_task_sessions "
            "WHERE task_id IS NULL").fetchall():
        key = str(row["task_key"] or "")
        if key == "__global__":
            task_id, slice_key = None, None
        elif "::slice::" in key:
            task_id, slice_key = key.split("::slice::", 1)
        else:
            task_id, slice_key = key, None
        conn.execute(
            "UPDATE role_task_sessions SET task_id=?, "
            "slice_key=COALESCE(slice_key, ?) WHERE role_slug=? AND task_key=?",
            (task_id, slice_key, row["role_slug"], key))
    conn.execute(
        "UPDATE role_sessions SET current_context_key = current_task_id "
        "WHERE current_context_key IS NULL AND current_task_id IS NOT NULL")
    conn.execute(
        "UPDATE runs SET slice_key = ("
        " SELECT ws.slice_key FROM workflow_steps ws "
        " WHERE ws.workflow_id=runs.workflow_id AND ws.step_id=runs.step_id) "
        "WHERE slice_key IS NULL AND workflow_id IS NOT NULL AND step_id IS NOT NULL")
    # Legacy static slices: infer `<slice>.<phase>` only when the suffix is a
    # known loop phase. Arbitrary dotted step ids stay task-level.
    phases = {"scope", "execute", "verify", "fix", "verify2", "decide"}
    rows = conn.execute(
        "SELECT workflow_id, step_id FROM workflow_steps "
        "WHERE (slice_key IS NULL OR slice_key='') "
        "AND (source_step_id IS NULL OR source_step_id='')").fetchall()
    for row in rows:
        base, sep, phase = str(row["step_id"]).rpartition(".")
        if (sep and (phase in phases or re.fullmatch(r"execute\d+", phase)) and base
                and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", base)
                and "::slice::" not in base):
            conn.execute(
                "UPDATE workflow_steps SET slice_key=? WHERE workflow_id=? AND step_id=?",
                (base, row["workflow_id"], row["step_id"]))

    # Static slice inference runs after the first backfill; fill those runs too.
    conn.execute(
        "UPDATE runs SET slice_key = ("
        " SELECT ws.slice_key FROM workflow_steps ws "
        " WHERE ws.workflow_id=runs.workflow_id AND ws.step_id=runs.step_id) "
        "WHERE slice_key IS NULL AND workflow_id IS NOT NULL AND step_id IS NOT NULL")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS task_dispatches (
            id TEXT PRIMARY KEY,
            source_task_id TEXT NOT NULL,
            source_workflow_id TEXT,
            source_step_id TEXT,
            source_slice_key TEXT,
            requester_run_id TEXT,
            requested_by TEXT,
            target_task_id TEXT NOT NULL,
            target_role TEXT,
            request_hash TEXT,
            return_context_key TEXT,
            return_run_id TEXT,
            return_step_id TEXT,
            reason_code TEXT NOT NULL,
            reason_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            attempts INTEGER NOT NULL DEFAULT 0,
            returned_at TEXT,
            result_notified_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """)
    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_runs_task_role_slice_status "
        "ON runs(task_id, role_slug, slice_key, status)",
        "CREATE INDEX IF NOT EXISTS idx_role_task_sessions_task "
        "ON role_task_sessions(role_slug, task_id)",
        "CREATE INDEX IF NOT EXISTS idx_notes_task_slice "
        "ON notes(role_slug, task_id, slice_key)",
        "CREATE INDEX IF NOT EXISTS idx_tasks_source_slice "
        "ON tasks(source_task_id, source_slice_key)",
        "CREATE INDEX IF NOT EXISTS idx_tasks_dispatch_status "
        "ON tasks(dispatch_status)",
        "CREATE INDEX IF NOT EXISTS idx_task_dispatches_source "
        "ON task_dispatches(source_task_id, source_slice_key)",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_task_dispatches_active_target "
        "ON task_dispatches(target_task_id) "
        "WHERE status IN ('open','return_ready','returning')",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_task_dispatches_active_request "
        "ON task_dispatches(source_task_id, source_slice_key, target_role, request_hash) "
        "WHERE status IN ('open','return_ready','returning')",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass

    _set_setting(conn, "schema.slice_context_v1", "1")
    conn.commit()


def _migrate_slice_context_v2(conn: sqlite3.Connection) -> None:
    """补齐 v1 之后新增的切片列，并迁移 inbox cursor 到 (role, task, slice)。

    不能把新列塞回已发布的 v1：已有库的 `schema.slice_context_v1` 已经置 1，
    early-return 会让新列永远缺失。
    """
    if _setting(conn, "schema.slice_context_v2"):
        return
    for table, spec in (
        ("notes", "slice_key TEXT"),
        ("context_manifests", "slice_key TEXT"),
    ):
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {spec}")
        except sqlite3.OperationalError:
            pass

    cols = {row[1] for row in conn.execute("PRAGMA table_info(role_inbox_cursors)")}
    if "slice_key" not in cols:
        conn.execute("ALTER TABLE role_inbox_cursors RENAME TO role_inbox_cursors_v1")
        conn.execute(
            "CREATE TABLE role_inbox_cursors ("
            " role_slug TEXT NOT NULL, task_id TEXT NOT NULL,"
            " slice_key TEXT NOT NULL DEFAULT '',"
            " last_activity_id INTEGER NOT NULL DEFAULT 0,"
            " updated_at TEXT NOT NULL,"
            " PRIMARY KEY (role_slug, task_id, slice_key))")
        conn.execute(
            "INSERT INTO role_inbox_cursors "
            "(role_slug, task_id, slice_key, last_activity_id, updated_at) "
            "SELECT role_slug, task_id, '', last_activity_id, updated_at "
            "FROM role_inbox_cursors_v1")
        conn.execute("DROP TABLE role_inbox_cursors_v1")

    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_role_inbox_cursors_task "
        "ON role_inbox_cursors(role_slug, task_id)",
        "CREATE INDEX IF NOT EXISTS idx_notes_task_slice "
        "ON notes(role_slug, task_id, slice_key)",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass
    _set_setting(conn, "schema.slice_context_v2", "1")
    conn.commit()


def _migrate_context_packet_v1(conn: sqlite3.Connection) -> None:
    """上下文包清单：为 context_manifests 增加 stage 列（kind=packet 时记录阶段）。

    只做幂等加列，不升 SCHEMA_VERSION，不影响旧库回滚；旧行 stage 保持 NULL。
    """
    if _setting(conn, "schema.context_packet_v1"):
        return
    _add_column(conn, "context_manifests", "stage TEXT")
    _set_setting(conn, "schema.context_packet_v1", "1")
    conn.commit()


def _migrate_context_stage_v1(conn: sqlite3.Connection) -> None:
    """上下文键可选 stage 维度：显式列 + 从已写入的 key 回填。幂等。

    `role_task_sessions.task_key` 仍是唯一槽 key（opaque），stage 后缀随 key
    持久化；显式列让清理/观测不必解析 key。旧键没有 stage，列保持 NULL。
    """
    if _setting(conn, "schema.context_stage_v1"):
        return
    _add_column(conn, "role_task_sessions", "stage TEXT")
    _add_column(conn, "role_sessions", "current_stage TEXT")

    def _parse_stage_key(key: str) -> tuple[str | None, str | None, str | None]:
        text = str(key or "")
        if text == "__global__":
            return None, None, None
        stage = None
        if "::stage::" in text:
            text, stage = text.split("::stage::", 1)
            stage = stage or None
        if "::slice::" in text:
            task_id, slice_key = text.split("::slice::", 1)
            return task_id or None, slice_key or None, stage
        return text or None, None, stage

    for row in conn.execute(
            "SELECT role_slug, task_key FROM role_task_sessions "
            "WHERE stage IS NULL").fetchall():
        task_id, slice_key, stage = _parse_stage_key(row["task_key"])
        if stage is None:
            continue
        conn.execute(
            "UPDATE role_task_sessions SET task_id=COALESCE(task_id, ?), "
            "slice_key=COALESCE(slice_key, ?), stage=? "
            "WHERE role_slug=? AND task_key=?",
            (task_id, slice_key, stage, row["role_slug"], row["task_key"]))
    _set_setting(conn, "schema.context_stage_v1", "1")
    conn.commit()


def _migrate_subagents_v1(conn: sqlite3.Connection) -> None:
    """运行时原生 subagent 的观测记录（不是 Anvil 任务）。"""
    if _setting(conn, "schema.subagents_v1"):
        return
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS run_subagents (
            id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            role_slug TEXT NOT NULL,
            task_id TEXT,
            tool_use_id TEXT NOT NULL,
            tool_name TEXT,
            description TEXT,
            prompt_summary TEXT,
            status TEXT NOT NULL DEFAULT 'running',
            started_at TEXT NOT NULL,
            ended_at TEXT,
            result_summary TEXT,
            context_available INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        )
        """)
    for stmt in (
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_run_subagents_tool "
        "ON run_subagents(run_id, tool_use_id)",
        "CREATE INDEX IF NOT EXISTS idx_run_subagents_run "
        "ON run_subagents(run_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_run_subagents_role "
        "ON run_subagents(role_slug, status)",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass
    _set_setting(conn, "schema.subagents_v1", "1")
    conn.commit()


def _migrate_subagents_v2(conn: sqlite3.Connection) -> None:
    """运行时 subagent 完整归属：父进程代次/会话/sidechain/上下文 + 中断原因。"""
    if _setting(conn, "schema.subagents_v2"):
        return
    for spec in (
        "subagent_type TEXT",
        "proc_generation INTEGER",
        "native_session_id TEXT",
        "parent_tool_use_id TEXT",
        "slice_key TEXT",
        "step_id TEXT",
        "interrupt_reason TEXT",
    ):
        try:
            conn.execute(f"ALTER TABLE run_subagents ADD COLUMN {spec}")
        except sqlite3.OperationalError:
            pass
    conn.execute(
        "UPDATE run_subagents SET "
        "native_session_id=COALESCE(native_session_id, ("
        "  SELECT r.native_session_id FROM runs r WHERE r.id=run_subagents.run_id)), "
        "slice_key=COALESCE(slice_key, ("
        "  SELECT r.slice_key FROM runs r WHERE r.id=run_subagents.run_id)), "
        "step_id=COALESCE(step_id, ("
        "  SELECT r.step_id FROM runs r WHERE r.id=run_subagents.run_id))")
    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_run_subagents_task_time "
        "ON run_subagents(task_id, started_at)",
        "CREATE INDEX IF NOT EXISTS idx_run_subagents_role_time "
        "ON run_subagents(role_slug, started_at)",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass
    _set_setting(conn, "schema.subagents_v2", "1")
    conn.commit()


def _migrate_subagent_hint_v1(conn: sqlite3.Connection) -> None:
    """workflow step 是否注入只读 subagent 调查提示。"""
    if _setting(conn, "schema.subagent_hint_v1"):
        return
    try:
        conn.execute(
            "ALTER TABLE workflow_steps ADD COLUMN subagent_hint INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    _set_setting(conn, "schema.subagent_hint_v1", "1")
    conn.commit()


def _migrate_dispatch_notify_v1(conn: sqlite3.Connection) -> None:
    """派遣结果回流幂等标记。"""
    if _setting(conn, "schema.dispatch_notify_v1"):
        return
    try:
        conn.execute("ALTER TABLE task_dispatches ADD COLUMN result_notified_at TEXT")
    except sqlite3.OperationalError:
        pass
    _set_setting(conn, "schema.dispatch_notify_v1", "1")
    conn.commit()


def _migrate_context_return_v1(conn: sqlite3.Connection) -> None:
    """跨切片临时回切的尝试次数/退避元数据。"""
    if _setting(conn, "schema.context_return_v1"):
        return
    for spec in (
        "context_return_attempts INTEGER NOT NULL DEFAULT 0",
        "context_return_last_attempt_at TEXT",
    ):
        try:
            conn.execute(f"ALTER TABLE runs ADD COLUMN {spec}")
        except sqlite3.OperationalError:
            pass
    _set_setting(conn, "schema.context_return_v1", "1")
    conn.commit()


def _migrate_context_return_v2(conn: sqlite3.Connection) -> None:
    """修复历史二次 arm 死标记：armed 但 returned_at 非空的记录对 resolver 不可见。"""
    if _setting(conn, "schema.context_return_v2"):
        return
    conn.execute(
        "UPDATE runs SET context_returned_at=NULL "
        "WHERE context_return_after_turn=1 AND context_returned_at IS NOT NULL")
    _set_setting(conn, "schema.context_return_v2", "1")
    conn.commit()


def _migrate_knowledge_completion_v1(conn: sqlite3.Connection) -> None:
    """知识智能补全请求：记录目标、角色、run/wake 与进度，供看板展示。"""
    if _setting(conn, "schema.knowledge_completion_v1"):
        return
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS knowledge_completion_jobs (
            id TEXT PRIMARY KEY,
            target_type TEXT NOT NULL,       -- lesson | role_note
            target_id TEXT NOT NULL,
            role_slug TEXT,
            run_id TEXT,
            wake_request_id INTEGER,
            status TEXT NOT NULL DEFAULT 'queued', -- queued|running|completed|failed
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            completed_at TEXT
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_knowledge_completion_target "
        "ON knowledge_completion_jobs(target_type, target_id, created_at DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_knowledge_completion_wake "
        "ON knowledge_completion_jobs(wake_request_id)"
    )
    _set_setting(conn, "schema.knowledge_completion_v1", "1")
    conn.commit()


def _migrate_wake_requests_v1(conn: sqlite3.Connection) -> None:
    """持久化唤醒队列：delegation 等事件由 scheduler 统一解析目标并投递。"""
    if _setting(conn, "schema.wake_requests_v1"):
        return
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS wake_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT NOT NULL,
            role_slug TEXT NOT NULL,
            workflow_id TEXT,
            step_id TEXT,
            slice_key TEXT,
            reason TEXT NOT NULL,
            note TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            claimed_at TEXT,
            detail TEXT,
            created_at TEXT NOT NULL
        )
        """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_wake_requests_pending "
        "ON wake_requests(status, id)")
    _set_setting(conn, "schema.wake_requests_v1", "1")
    conn.commit()


def _migrate_wake_requests_v2(conn: sqlite3.Connection) -> None:
    """唤醒请求重试计数 + 同目标 pending 唯一（并发 enqueue 去重）。"""
    if _setting(conn, "schema.wake_requests_v2"):
        return
    try:
        conn.execute(
            "ALTER TABLE wake_requests ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_wake_requests_pending "
            "ON wake_requests(task_id, role_slug, COALESCE(workflow_id,''), "
            "COALESCE(step_id,''), reason) WHERE status='pending'")
    except sqlite3.OperationalError:
        # 旧 SQLite 不支持表达式索引时退化为普通索引（enqueue 仍有 check-then-insert）。
        try:
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_wake_requests_target "
                "ON wake_requests(task_id, role_slug, reason, status)")
        except sqlite3.OperationalError:
            pass
    _set_setting(conn, "schema.wake_requests_v2", "1")
    conn.commit()


def _migrate_task_starvation_v1(conn: sqlite3.Connection) -> None:
    """委派饥饿追踪：首次被治理闸门阻塞的时刻与原因，供阈值告警/状态展示。"""
    if _setting(conn, "schema.task_starvation_v1"):
        return
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS task_starvation (
            task_id       TEXT PRIMARY KEY,
            reason        TEXT NOT NULL DEFAULT '',
            first_seen_at TEXT NOT NULL,
            last_seen_at  TEXT NOT NULL,
            alerted_at    TEXT
        )
        """)
    _set_setting(conn, "schema.task_starvation_v1", "1")
    conn.commit()


def _migrate_delegation_scope_v1(conn: sqlite3.Connection) -> None:
    """委派工单绑定创建时的 workflow/execution，避免旧 execution 的委派卡住新执行。"""
    if _setting(conn, "schema.delegation_scope_v1"):
        return
    for spec in ("parent_workflow_id TEXT", "parent_execution_no INTEGER"):
        try:
            conn.execute(f"ALTER TABLE tasks ADD COLUMN {spec}")
        except sqlite3.OperationalError:
            pass
    _set_setting(conn, "schema.delegation_scope_v1", "1")
    conn.commit()


def _migrate_delegation_request_v1(conn: sqlite3.Connection) -> None:
    """结构化委派请求 + 工单血缘（#35）：请求表 + tasks 血缘列。"""
    if _setting(conn, "schema.delegation_request_v1"):
        return
    for spec in ("artifact_step_id TEXT", "blocking_step_id TEXT", "reason TEXT"):
        try:
            conn.execute(f"ALTER TABLE tasks ADD COLUMN {spec}")
        except sqlite3.OperationalError:
            pass
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS delegation_requests (
            id                TEXT PRIMARY KEY,
            task_id           TEXT NOT NULL,
            workflow_id       TEXT,
            parent_step_id    TEXT NOT NULL,
            assignee          TEXT NOT NULL,
            artifact_step_id  TEXT,
            blocking_step_id  TEXT,
            scope_paths_json  TEXT NOT NULL DEFAULT '[]',
            acceptance_json   TEXT NOT NULL DEFAULT '[]',
            title             TEXT,
            description       TEXT,
            reason            TEXT,
            ttl_seconds       INTEGER,
            due_at            TEXT,
            requested_by      TEXT NOT NULL,
            status            TEXT NOT NULL DEFAULT 'pending',
            created_task_id   TEXT,
            consumed_at       TEXT,
            consumed_by       TEXT,
            created_at        TEXT NOT NULL,
            updated_at        TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_delegation_requests_task
            ON delegation_requests(task_id, status, created_at);
        """
    )
    _set_setting(conn, "schema.delegation_request_v1", "1")
    conn.commit()


def _migrate_context_return_v3(conn: sqlite3.Connection) -> None:
    """arm 时间/代际锚点：TTL 只看 armed_at，不被重试 attempts 延长；
    同目标重复 arm 也不刷新它，避免高频 mention 无限续命。"""
    if _setting(conn, "schema.context_return_v3"):
        return
    try:
        conn.execute("ALTER TABLE runs ADD COLUMN context_return_armed_at TEXT")
    except sqlite3.OperationalError:
        pass
    conn.execute(
        "UPDATE runs SET context_return_armed_at=COALESCE("
        "context_return_armed_at, context_return_last_attempt_at, started_at) "
        "WHERE context_return_after_turn=1 AND context_return_armed_at IS NULL")
    _set_setting(conn, "schema.context_return_v3", "1")
    conn.commit()


def _migrate_claim_release_v1(conn: sqlite3.Connection) -> None:
    """claim 延迟释放：有活跃 run 时先登记请求，run 结束后再 released。"""
    if _setting(conn, "schema.claim_release_v1"):
        return
    try:
        conn.execute(
            "ALTER TABLE task_role_claims ADD COLUMN release_requested_at TEXT")
    except sqlite3.OperationalError:
        pass
    # 旧数据里单负责人任务 claim 只写在 tasks.assignee 上；补一条 claim 记录，
    # 让 unclaim/submit/review 与团队任务使用同一套状态。
    conn.execute(
        "INSERT OR IGNORE INTO task_role_claims "
        "(task_id, role_slug, status, claimed_at, lease_expires_at, updated_at) "
        "SELECT id, assignee, 'working', COALESCE(claimed_at, updated_at), "
        "lease_expires_at, updated_at FROM tasks "
        "WHERE status='in_progress' AND assignee IS NOT NULL AND assignee<>''"
    )
    conn.execute(
        "INSERT OR IGNORE INTO task_role_claims "
        "(task_id, role_slug, status, claimed_at, lease_expires_at, submitted_at, updated_at) "
        "SELECT id, assignee, 'submitted', COALESCE(claimed_at, updated_at), "
        "NULL, updated_at, updated_at FROM tasks "
        "WHERE status='in_review' AND assignee IS NOT NULL AND assignee<>''"
    )
    _set_setting(conn, "schema.claim_release_v1", "1")
    conn.commit()


def _migrate_dispatch_child_v1(conn: sqlite3.Connection) -> None:
    """把旧的顶层 dispatched task 收敛为来源任务下的派遣子任务，并修复 NULL 去重。"""
    if _setting(conn, "schema.dispatch_child_v1"):
        return
    now = datetime.now(timezone.utc).isoformat()
    rows = conn.execute(
        "SELECT id, source_task_id FROM tasks "
        "WHERE COALESCE(type,'')='dispatched' AND parent_id IS NULL"
    ).fetchall()
    for row in rows:
        tid = row["id"]
        source_id = row["source_task_id"]
        source = conn.execute(
            "SELECT id FROM tasks WHERE id=? AND id<>?", (source_id, tid)
        ).fetchone() if source_id else None
        if source is not None:
            conn.execute(
                "UPDATE tasks SET parent_id=?, type='dispatch', updated_at=? WHERE id=?",
                (source_id, now, tid))
        else:
            # 找不到来源：不再作为顶层任务存在，保留审计但关闭。
            conn.execute(
                "UPDATE tasks SET status='closed', archived_at=?, "
                "dispatch_status='cancelled', updated_at=? WHERE id=?",
                (now, now, tid))
            conn.execute(
                "UPDATE task_dispatches SET status='cancelled', updated_at=? "
                "WHERE target_task_id=?", (now, tid))

    # 同一个请求在 source_slice_key 为 NULL 时曾被唯一索引放过；保留最早一条。
    active = conn.execute(
        "SELECT id, source_task_id, source_slice_key, target_role, request_hash, "
        "target_task_id FROM task_dispatches "
        "WHERE status IN ('open','return_ready','returning') "
        "ORDER BY created_at, rowid"
    ).fetchall()
    seen: set[tuple] = set()
    for row in active:
        key = (row["source_task_id"], row["source_slice_key"] or "",
               row["target_role"], row["request_hash"])
        if key in seen:
            conn.execute(
                "UPDATE task_dispatches SET status='cancelled', updated_at=? WHERE id=?",
                (now, row["id"]))
            conn.execute(
                "UPDATE tasks SET dispatch_status='cancelled', updated_at=? WHERE id=?",
                (now, row["target_task_id"]))
        else:
            seen.add(key)

    conn.execute("DROP INDEX IF EXISTS uq_task_dispatches_active_request")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_task_dispatches_active_request "
        "ON task_dispatches(source_task_id, COALESCE(source_slice_key,''), "
        "target_role, request_hash) "
        "WHERE status IN ('open','return_ready','returning')"
    )
    _set_setting(conn, "schema.dispatch_child_v1", "1")
    conn.commit()


def _migrate_run_recovery_v1(conn: sqlite3.Connection) -> None:
    """非 workflow run 失败后的自动恢复元数据。"""
    if _setting(conn, "schema.run_recovery_v1"):
        return
    for spec in (
        "recovery_count INTEGER NOT NULL DEFAULT 0",
        "next_retry_at TEXT",
        "recovered_by TEXT",
        "recovery_of_run_id TEXT",
        "recovery_exhausted INTEGER NOT NULL DEFAULT 0",
    ):
        try:
            conn.execute(f"ALTER TABLE runs ADD COLUMN {spec}")
        except sqlite3.OperationalError:
            pass
    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_runs_recovery "
        "ON runs(status, ended_at)",
        "CREATE INDEX IF NOT EXISTS idx_runs_recovered_by "
        "ON runs(recovered_by)",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass
    _set_setting(conn, "schema.run_recovery_v1", "1")
    conn.commit()


def _repo_key(name: str | None) -> str:
    """与 services.repo_catalog.repo_key 保持一致的 canonical key（避免 db→services 依赖）。"""
    import unicodedata
    text = unicodedata.normalize("NFKC", str(name or "")).strip().replace("\\", "/")
    text = text.rstrip("/").split("/")[-1]
    if text.endswith(".git"):
        text = text[:-4]
    return re.sub(r"[\s_]+", "-", text.casefold()).strip("-")


def _display_repo(name: str | None) -> str:
    import unicodedata
    text = unicodedata.normalize("NFKC", str(name or "")).strip().replace("\\", "/")
    text = text.rstrip("/").split("/")[-1]
    if text.endswith(".git"):
        text = text[:-4]
    return text or "shared"


def _ensure_repo_knowledge_fts(conn: sqlite3.Connection) -> bool:
    """主题知识库 FTS（trigram 优先）+ 同步触发器；失败回退 LIKE。"""
    sql = (
        "CREATE VIRTUAL TABLE IF NOT EXISTS repo_knowledge_fts USING fts5("
        "knowledge_id UNINDEXED, repo_id UNINDEXED, kind UNINDEXED, tags, title, tldr, body_md, "
        "tokenize='trigram')"
    )
    try:
        conn.execute(sql)
    except sqlite3.OperationalError:
        try:
            conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS repo_knowledge_fts USING fts5("
                "knowledge_id UNINDEXED, repo_id UNINDEXED, kind UNINDEXED, tags, title, tldr, body_md, "
                "tokenize='unicode61')")
        except sqlite3.OperationalError:
            return False
    for stmt in (
        "CREATE TRIGGER IF NOT EXISTS repo_knowledge_fts_ai AFTER INSERT ON repo_knowledge BEGIN "
        "INSERT INTO repo_knowledge_fts(rowid, knowledge_id, repo_id, kind, tags, title, tldr, body_md) "
        "VALUES (new.rowid, new.id, new.repo_id, new.kind, new.tags_json, new.title, new.tldr, new.body_md); END",
        "CREATE TRIGGER IF NOT EXISTS repo_knowledge_fts_ad AFTER DELETE ON repo_knowledge BEGIN "
        "DELETE FROM repo_knowledge_fts WHERE rowid = old.rowid; END",
        "CREATE TRIGGER IF NOT EXISTS repo_knowledge_fts_au AFTER UPDATE ON repo_knowledge BEGIN "
        "DELETE FROM repo_knowledge_fts WHERE rowid = old.rowid; "
        "INSERT INTO repo_knowledge_fts(rowid, knowledge_id, repo_id, kind, tags, title, tldr, body_md) "
        "VALUES (new.rowid, new.id, new.repo_id, new.kind, new.tags_json, new.title, new.tldr, new.body_md); END",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass
    return True


def _collect_repo_names(conn: sqlite3.Connection) -> set[str]:
    names: set[str] = set()
    queries = (
        "SELECT DISTINCT repo FROM notes WHERE repo IS NOT NULL AND repo<>''",
        "SELECT DISTINCT repo FROM lessons WHERE repo IS NOT NULL AND repo<>''",
        "SELECT DISTINCT repo FROM workspace_knowledge WHERE repo IS NOT NULL AND repo<>''",
        "SELECT DISTINCT repo FROM workspaces WHERE repo IS NOT NULL AND repo<>''",
        "SELECT DISTINCT knowledge_repo FROM workspaces WHERE knowledge_repo IS NOT NULL AND knowledge_repo<>''",
        "SELECT DISTINCT repo FROM task_knowledge_repos WHERE repo IS NOT NULL AND repo<>''",
    )
    for sql in queries:
        try:
            for row in conn.execute(sql).fetchall():
                name = _display_repo(row[0])
                if name and _repo_key(name) != "shared":
                    names.add(name)
        except sqlite3.OperationalError:
            continue
    try:
        from . import config
        root = config.REPOS_DIR
        if root.exists():
            for p in root.iterdir():
                if p.is_dir() and not p.name.startswith("."):
                    name = _display_repo(p.name)
                    if name and _repo_key(name) != "shared":
                        names.add(name)
    except Exception:  # noqa: BLE001
        pass
    return names


def _migrate_knowledge_quality_v1(conn: sqlite3.Connection) -> None:
    """知识质量门：质量缓存列 + 使用反馈表。"""
    if _setting(conn, "schema.knowledge_quality_v1"):
        return
    for table, spec in (
        ("repo_knowledge", "quality_json TEXT NOT NULL DEFAULT '{}'"),
        ("repo_knowledge", "quality_score REAL NOT NULL DEFAULT 0"),
        ("repo_knowledge", "quality_checked_at TEXT"),
        ("task_knowledge", "quality_json TEXT NOT NULL DEFAULT '{}'"),
        ("task_knowledge", "quality_score REAL NOT NULL DEFAULT 0"),
        ("task_knowledge", "quality_checked_at TEXT"),
        ("task_knowledge", "completeness REAL NOT NULL DEFAULT 0"),
        ("task_knowledge", "content_hash TEXT"),
        ("task_knowledge", "review_at TEXT"),
        ("workspace_knowledge", "quality_json TEXT NOT NULL DEFAULT '{}'"),
        ("workspace_knowledge", "quality_score REAL NOT NULL DEFAULT 0"),
        ("workspace_knowledge", "quality_checked_at TEXT"),
    ):
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {spec}")
        except sqlite3.OperationalError:
            pass
    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_repo_knowledge_quality "
        "ON repo_knowledge(status, quality_score DESC)",
        "CREATE INDEX IF NOT EXISTS idx_task_knowledge_quality "
        "ON task_knowledge(status, quality_score DESC)",
        "CREATE INDEX IF NOT EXISTS idx_workspace_knowledge_quality "
        "ON workspace_knowledge(status, quality_score DESC)",
        """CREATE TABLE IF NOT EXISTS knowledge_feedback (
            id TEXT PRIMARY KEY,
            card_table TEXT NOT NULL,
            card_id TEXT NOT NULL,
            task_id TEXT,
            run_id TEXT,
            role_slug TEXT,
            signal TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )""",
        "CREATE INDEX IF NOT EXISTS idx_knowledge_feedback_card "
        "ON knowledge_feedback(card_table, card_id, created_at DESC)",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass
    _set_setting(conn, "schema.knowledge_quality_v1", "1")
    conn.commit()


def _migrate_notes_repo_ids_v2(conn: sqlite3.Connection) -> None:
    """回填迁移后新产生的 notes.repo_id（v1 只回填了当时已有行）。

    解析顺序：alias 表 → 注册表 canonical id。仍无法解析的名称保持 NULL，
    不自动创建主题库，避免把历史杂项写成正式主题。
    """
    if _setting(conn, "schema.notes_repo_id_v2"):
        return
    try:
        rows = conn.execute(
            "SELECT rowid, repo FROM notes "
            "WHERE repo IS NOT NULL AND repo<>'' "
            "AND (repo_id IS NULL OR repo_id='')"
        ).fetchall()
        for row in rows:
            key = _repo_key(row["repo"])
            if not key or key == "shared":
                continue
            hit = conn.execute(
                "SELECT repo_id FROM knowledge_repo_aliases WHERE alias_key=?",
                (key,)).fetchone()
            repo_id = hit["repo_id"] if hit is not None else None
            if not repo_id:
                hit = conn.execute(
                    "SELECT id FROM knowledge_repos WHERE id=?", (key,)).fetchone()
                repo_id = hit["id"] if hit is not None else None
            if repo_id:
                conn.execute(
                    "UPDATE notes SET repo_id=? WHERE rowid=?",
                    (repo_id, row[0]))
    except sqlite3.OperationalError:
        pass
    _set_setting(conn, "schema.notes_repo_id_v2", "1")
    conn.commit()


def _migrate_task_knowledge_version_v1(conn: sqlite3.Connection) -> None:
    """任务知识版本号：expected_version 必须真实生效，而不是静默跳过。"""
    if _setting(conn, "schema.task_knowledge_version_v1"):
        return
    try:
        conn.execute(
            "ALTER TABLE task_knowledge ADD COLUMN version INTEGER NOT NULL DEFAULT 1")
    except sqlite3.OperationalError:
        pass
    _set_setting(conn, "schema.task_knowledge_version_v1", "1")
    conn.commit()


def _migrate_knowledge_repos_v1(conn: sqlite3.Connection) -> None:
    """主题知识库注册表 + repo_id 回填 + repo_knowledge FTS。"""
    if _setting(conn, "schema.knowledge_repos_v1"):
        return
    for table, spec in (
        ("notes", "repo_id TEXT"),
        ("lessons", "repo_id TEXT"),
        ("workspace_knowledge", "repo_id TEXT"),
        ("tasks", "knowledge_mode TEXT NOT NULL DEFAULT 'auto'"),
        ("task_knowledge_repos", "scope TEXT NOT NULL DEFAULT 'shared'"),
        ("task_knowledge_repos", "repo_id TEXT"),
        ("task_knowledge_repos", "path TEXT"),
        ("task_knowledge_repos", "is_primary INTEGER NOT NULL DEFAULT 0"),
        ("task_knowledge", "repo_id TEXT"),
        ("task_knowledge", "repo_key TEXT"),
        ("task_knowledge", "path TEXT"),
    ):
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {spec}")
        except sqlite3.OperationalError:
            pass
    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_task_knowledge_repos_scope "
        "ON task_knowledge_repos(task_id, scope, status)",
        "CREATE INDEX IF NOT EXISTS idx_notes_repo_id ON notes(repo_id)",
        "CREATE INDEX IF NOT EXISTS idx_lessons_repo_id ON lessons(repo_id)",
        "CREATE INDEX IF NOT EXISTS idx_workspace_knowledge_repo_id "
        "ON workspace_knowledge(repo_id)",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass
    now = datetime.now(timezone.utc).isoformat()
    for name in sorted(_collect_repo_names(conn)):
        key = _repo_key(name)
        if not key or key == "shared":
            continue
        conn.execute(
            "INSERT OR IGNORE INTO knowledge_repos "
            "(id, display_name, description, status, created_by, needs_review, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (key, name, "", "active", "migration", 1, now, now),
        )
        conn.execute(
            "INSERT OR IGNORE INTO knowledge_repo_aliases "
            "(alias_key, repo_id, alias, created_at) VALUES (?,?,?,?)",
            (key, key, name, now),
        )
    for table in ("notes", "lessons", "workspace_knowledge"):
        try:
            rows = conn.execute(
                f"SELECT rowid, repo FROM {table} WHERE repo IS NOT NULL AND repo<>''"
            ).fetchall()
            for row in rows:
                key = _repo_key(row[1])
                if key and key != "shared":
                    conn.execute(
                        f"UPDATE {table} SET repo_id=? WHERE rowid=?", (key, row[0]))
        except sqlite3.OperationalError:
            pass
    try:
        conn.execute(
            "UPDATE task_knowledge_repos SET scope='shared' "
            "WHERE scope IS NULL OR scope=''")
        rows = conn.execute(
            "SELECT task_id, repo FROM task_knowledge_repos "
            "WHERE repo IS NOT NULL AND repo<>''").fetchall()
        for row in rows:
            key = _repo_key(row[1])
            if key and key != "shared":
                conn.execute(
                    "UPDATE task_knowledge_repos SET repo_id=? "
                    "WHERE task_id=? AND repo=?", (key, row[0], row[1]))
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute(
            "UPDATE workspaces SET knowledge_repo=repo "
            "WHERE (knowledge_repo IS NULL OR knowledge_repo='') "
            "AND repo IS NOT NULL AND repo<>''")
    except sqlite3.OperationalError:
        pass
    _ensure_repo_knowledge_fts(conn)
    _set_setting(conn, "schema.knowledge_repos_v1", "1")
    conn.commit()


def _migrate_repo_split_v1(conn: sqlite3.Connection) -> None:
    """旧 `tasks.repo`（执行仓库）→ task_workspaces.source_repo + 主知识主题。"""
    if _setting(conn, "schema.repo_split_v1"):
        return
    try:
        from . import config
    except Exception:  # noqa: BLE001
        config = None
    now = datetime.now(timezone.utc).isoformat()
    tasks = conn.execute(
        "SELECT id, repo, base_branch, parent_id FROM tasks ORDER BY created_at"
    ).fetchall()
    for task in tasks:
        tid = str(task["id"])
        old = str(task["repo"] or "").strip() or None
        source_repo = old
        # 为旧任务登记 task workspace（目录仍按需创建）。
        has_ws = conn.execute(
            "SELECT 1 FROM task_workspaces WHERE task_id=?", (tid,)).fetchone()
        ws_path = ""
        if config is not None:
            ws_path = str(config.TASK_WORKSPACES_DIR / _safe_task_segment(tid))
        if not has_ws:
            conn.execute(
                "INSERT OR IGNORE INTO task_workspaces "
                "(id, task_id, path, kind, source_repo, base_branch, status, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (hashlib.sha1(tid.encode("utf-8")).hexdigest()[:16], tid,
                 ws_path, "git_worktree" if old else "data", source_repo,
                 task["base_branch"], "active", now, now),
            )
        elif old:
            conn.execute(
                "UPDATE task_workspaces SET source_repo=COALESCE(source_repo, ?), "
                "kind=CASE WHEN kind='data' AND ? IS NOT NULL THEN 'git_worktree' ELSE kind END, "
                "updated_at=? WHERE task_id=?",
                (old, old, now, tid),
            )
        # 已有 applied 绑定优先；否则旧 repo 若在注册表则作为主题；否则任务级 local。
        binding = conn.execute(
            "SELECT repo, repo_id FROM task_knowledge_repos "
            "WHERE task_id=? AND status='applied' ORDER BY score DESC, repo LIMIT 1",
            (tid,)).fetchone()
        registry_old = None
        if old:
            registry_old = conn.execute(
                "SELECT id FROM knowledge_repos WHERE id=? AND status='active'",
                (_repo_key(old),)).fetchone()
        if binding is not None:
            primary = str(binding["repo"])
            rule, mode = "binding", "bound"
        elif registry_old is not None:
            primary = old
            rule, mode = "topic", "bound"
        elif old:
            primary = old
            rule, mode = "local", "local"
        else:
            primary = None
            rule, mode = "temp", "temp"
        conn.execute(
            "UPDATE tasks SET repo=?, knowledge_mode=?, updated_at=? WHERE id=?",
            (primary, mode, now, tid))
        if primary:
            existing = conn.execute(
                "SELECT 1 FROM task_knowledge_repos WHERE task_id=? AND repo=?",
                (tid, primary)).fetchone()
            key = _repo_key(primary)
            if existing is None:
                conn.execute(
                    "INSERT INTO task_knowledge_repos "
                    "(task_id, repo, source, status, confidence, score, matched_tags_json, "
                    " reason, scope, repo_id, path, is_primary, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (tid, primary, "migrated", "applied", 1.0, 1.0, "[]",
                     f"migrated:{rule}", "local" if mode == "local" else "shared",
                     key, (f"{ws_path}/knowledge/{key}" if mode == "local" else None),
                     1, now, now),
                )
            else:
                conn.execute(
                    "UPDATE task_knowledge_repos SET repo_id=COALESCE(repo_id, ?), "
                    "scope=?, path=COALESCE(path, ?), is_primary=1, updated_at=? "
                    "WHERE task_id=? AND repo=?",
                    (key, "local" if mode == "local" else "shared",
                     (f"{ws_path}/knowledge/{key}" if mode == "local" else None),
                     now, tid, primary),
                )
            conn.execute(
                "UPDATE task_knowledge_repos SET is_primary=0 "
                "WHERE task_id=? AND repo<>?", (tid, primary))
    _set_setting(conn, "schema.repo_split_v1", "1")
    conn.commit()


def _safe_task_segment(task_id: str) -> str:
    """与 services.knowledge.task_path_segment 保持一致的目录段算法。"""
    raw = str(task_id or "")
    safe = re.sub(r"[^\w.+-]", "_", raw)[:64]
    if safe in ("", ".", "..") or not safe.strip("."):
        safe = "task"
    if safe != raw:
        safe = f"{safe[:64]}-{hashlib.sha1(raw.encode('utf-8')).hexdigest()[:8]}"
    return safe


def _ensure_notes_fts(conn: sqlite3.Connection) -> bool:
    """创建独立 notes_fts（trigram 优先）+ 同步触发器；失败则回退 LIKE。"""
    table = (
        "CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5("
        "note_id UNINDEXED, role_slug UNINDEXED, kind UNINDEXED, tags, content, "
        "tokenize='trigram')"
    )
    try:
        conn.execute(table)
    except sqlite3.OperationalError:
        try:
            conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5("
                "note_id UNINDEXED, role_slug UNINDEXED, kind UNINDEXED, tags, content, "
                "tokenize='unicode61')")
        except sqlite3.OperationalError:
            for trigger in ("notes_fts_ai", "notes_fts_ad", "notes_fts_au"):
                try:
                    conn.execute(f"DROP TRIGGER IF EXISTS {trigger}")
                except sqlite3.OperationalError:
                    pass
            return False
    for stmt in (
        "CREATE TRIGGER IF NOT EXISTS notes_fts_ai AFTER INSERT ON notes BEGIN "
        "INSERT INTO notes_fts(rowid, note_id, role_slug, kind, tags, content) "
        "VALUES (new.rowid, new.id, new.role_slug, new.kind, new.tags_json, new.content); END",
        "CREATE TRIGGER IF NOT EXISTS notes_fts_ad AFTER DELETE ON notes BEGIN "
        "DELETE FROM notes_fts WHERE rowid = old.rowid; END",
        "CREATE TRIGGER IF NOT EXISTS notes_fts_au AFTER UPDATE ON notes BEGIN "
        "DELETE FROM notes_fts WHERE rowid = old.rowid; "
        "INSERT INTO notes_fts(rowid, note_id, role_slug, kind, tags, content) "
        "VALUES (new.rowid, new.id, new.role_slug, new.kind, new.tags_json, new.content); END",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass
    return True


def _migrate_notes_metadata(conn: sqlite3.Connection) -> None:
    """一次性回填旧 notes 的 scope/task/kind/updated_at/hash，并重建 notes_fts。"""
    marker = _setting(conn, "schema.notes_metadata_v1")
    if marker:
        return
    tasks = conn.execute("SELECT id, tags_json, repo FROM tasks").fetchall()
    seg_to_task: dict[str, str | None] = {}
    task_meta: dict[str, dict] = {}
    for task in tasks:
        tid = str(task["id"])
        seg = _safe_task_segment(tid)
        if seg in seg_to_task and seg_to_task[seg] != tid:
            seg_to_task[seg] = None  # 目录名冲突：无法唯一恢复
        else:
            seg_to_task[seg] = tid
        task_meta[tid] = {"tags": task["tags_json"] or "[]", "repo": task["repo"]}
    rows = conn.execute(
        "SELECT rowid, path, content, created_at FROM notes").fetchall()
    for row in rows:
        path = str(row["path"] or "")
        content = str(row["content"] or "")
        values = {
            "updated_at": row["created_at"],
            "content_hash": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        }
        update = (
            "UPDATE notes SET updated_at=COALESCE(updated_at, ?), "
            "content_hash=COALESCE(content_hash, ?)"
        )
        params: list = [values["updated_at"], values["content_hash"]]
        if path.startswith("knowledge/"):
            parts = path.split("/")
            seg = parts[1] if len(parts) > 1 else ""
            tid = seg_to_task.get(seg)
            update += ", kind='task_snapshot', scope=?"
            params.append("task" if tid else "unclassified")
            # 目录名就是旧快照唯一可用的任务标识：匹配不到现存任务时把目录名
            # 保留在 source_task（scope 仍为 unclassified，不会自动注入）。
            update += ", task_id=?"
            params.append(tid)
            if tid:
                update += ", source_task=?, tags_json=?, repo=?"
                params.extend([tid,
                               task_meta.get(tid, {}).get("tags", "[]"),
                               task_meta.get(tid, {}).get("repo")])
            elif seg:
                update += ", source_task=?"
                params.append(seg)
        update += " WHERE rowid=?"
        params.append(row["rowid"])
        conn.execute(update, params)
    # 重建 notes_fts（触发器可能已同步过，最终以 notes 为准）
    try:
        conn.execute("DELETE FROM notes_fts")
        conn.execute(
            "INSERT INTO notes_fts(rowid, note_id, role_slug, kind, tags, content) "
            "SELECT rowid, id, role_slug, kind, tags_json, content FROM notes")
    except sqlite3.OperationalError:
        pass
    _set_setting(conn, "schema.notes_metadata_v1", "1")
    conn.commit()


def _migrate_legacy_note_scopes(conn: sqlite3.Connection) -> None:
    """旧 notes/ 笔记回填为 role scope（可跨任务复用），knowledge/ 快照保持原判。

    v1 迁移把未知 scope 的旧行留在 unclassified；那会让角色已有的普通笔记
    从检索/CIC 里消失。普通 notes 位于角色 home 内，默认就是角色可复用知识。
    """
    marker = _setting(conn, "schema.notes_metadata_v2")
    if marker:
        return
    conn.execute(
        "UPDATE notes SET scope='role' "
        "WHERE scope='unclassified' AND path NOT LIKE 'knowledge/%'")
    _set_setting(conn, "schema.notes_metadata_v2", "1")
    conn.commit()


def _ensure_notes_path_unique(conn: sqlite3.Connection) -> None:
    """确保 `(role_slug, path)` 唯一：一个笔记文件对应一行索引。

    - 旧库可能因 append 多次写入留下同 path 多行：按文件是真相合并内容，
      保留最新一行的元数据/id，再删除其余行；
    - 唯一索引是 write_note upsert 的冲突目标；
    - 旧的普通索引被唯一索引取代。
    """
    marker = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' "
        "AND name='idx_notes_role_path_unique'").fetchone()
    unique_ok = marker is not None
    if not unique_ok:
        groups = conn.execute(
            "SELECT role_slug, path FROM notes GROUP BY role_slug, path "
            "HAVING COUNT(*) > 1").fetchall()
        for group in groups:
            rows = conn.execute(
                "SELECT rowid, content, created_at, updated_at FROM notes "
                "WHERE role_slug=? AND path=? "
                "ORDER BY COALESCE(created_at, ''), rowid",
                (group["role_slug"], group["path"])).fetchall()
            if not rows:
                continue
            keep = max(
                rows,
                key=lambda r: (str(r["updated_at"] or r["created_at"] or ""), r["rowid"]))
            parts: list[str] = []
            seen: set[str] = set()
            for r in rows:
                text = str(r["content"] or "")
                if not text:
                    continue
                digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
                if digest in seen:
                    continue
                seen.add(digest)
                parts.append(text)
            merged = "\n".join(parts)
            conn.execute(
                "UPDATE notes SET content=?, content_hash=?, "
                "updated_at=COALESCE(updated_at, ?) WHERE rowid=?",
                (merged, hashlib.sha256(merged.encode("utf-8")).hexdigest(),
                 keep["updated_at"] or keep["created_at"], keep["rowid"]))
            conn.execute(
                "DELETE FROM notes WHERE role_slug=? AND path=? AND rowid<>?",
                (group["role_slug"], group["path"], keep["rowid"]))
        try:
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_notes_role_path_unique "
                "ON notes(role_slug, path)")
            unique_ok = True
        except sqlite3.OperationalError:
            # 极端异常数据下保留非唯一索引；write_note 会退化为 DELETE+INSERT。
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_notes_role_path "
                "ON notes(role_slug, path)")
    if unique_ok:
        try:
            conn.execute("DROP INDEX IF EXISTS idx_notes_role_path")
        except sqlite3.OperationalError:
            pass
    conn.commit()


def _reset_legacy_token_usage_once(conn: sqlite3.Connection) -> None:
    """一次性清空旧版 token 记账。

    旧逻辑在每条 assistant 事件上记账：同一轮会重复累计完整 input/cache，且
    assistant.usage.output_tokens 恒为 0（真实输出在 result 事件里）。这些行
    无法恢复真实输出，清空后由 result 事件重新开始准确统计。
    """
    if _setting(conn, "schema.token_usage_reset_v1"):
        return
    conn.execute("DELETE FROM token_usage")
    _set_setting(conn, "schema.token_usage_reset_v1", "1")
    conn.commit()


def _notes_path_is_unique(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' "
        "AND name='idx_notes_role_path_unique'").fetchone() is not None


def _rebuild_memory_fts_once(conn: sqlite3.Connection) -> None:
    """旧版 memory_fts 同时索引 notes；重建为仅 memories，避免跨任务泄漏。"""
    if _setting(conn, "schema.memory_fts_memories_only_v1"):
        return
    try:
        conn.execute("DROP TABLE IF EXISTS memory_fts")
        conn.execute(
            "CREATE VIRTUAL TABLE memory_fts USING fts5("
            "role_slug, content, tokenize='porter')")
        conn.execute(
            "INSERT INTO memory_fts(role_slug, content) "
            "SELECT role_slug, content FROM memories")
        _set_setting(conn, "schema.memory_fts_memories_only_v1", "1")
    except sqlite3.OperationalError:
        # FTS5 不可用：保持 LIKE 回退，不阻断启动。
        pass
    conn.commit()


def _has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    return any(row[1] == column for row in conn.execute(f"PRAGMA table_info({table})"))


def _add_column(conn: sqlite3.Connection, table: str, ddl: str) -> None:
    """Idempotent ALTER TABLE ADD COLUMN; SQLite has no IF NOT EXISTS here."""
    column = ddl.split()[0]
    if not _has_column(conn, table, column):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


def _migrate_rsi_v150(conn: sqlite3.Connection) -> None:
    """v1.50 角色 RSI 地基迁移（幂等）。

    - role_versions: evolution/config 版本、存档 manifest、完整性、软删
    - proposals: 候选归档字段与 active dedupe 索引
    - eval_runs / runtime_proposals: 仅新增的 2 个持久状态家族
    - runs.role_space_version / notes provenance
    """
    # ---- role_versions -------------------------------------------------
    _add_column(conn, "role_versions", "kind TEXT NOT NULL DEFAULT 'config'")
    _add_column(conn, "role_versions", "status TEXT NOT NULL DEFAULT 'archived'")
    _add_column(conn, "role_versions", "parent_version INTEGER")
    _add_column(conn, "role_versions", "space_manifest_path TEXT")
    _add_column(conn, "role_versions", "space_manifest_hash TEXT")
    _add_column(conn, "role_versions", "charter_digest TEXT")
    _add_column(conn, "role_versions", "eval_run_id TEXT")
    _add_column(conn, "role_versions", "origin_candidate_id TEXT")
    _add_column(conn, "role_versions", "promoted_at TEXT")
    _add_column(conn, "role_versions", "promoted_by TEXT")
    _add_column(conn, "role_versions", "note TEXT")
    _add_column(conn, "role_versions", "content_hash TEXT")
    _add_column(conn, "role_versions", "updated_at TEXT")
    _add_column(conn, "role_versions", "coalesced_count INTEGER NOT NULL DEFAULT 1")
    _add_column(conn, "role_versions", "deleted_at TEXT")
    _add_column(conn, "role_versions", "purged_at TEXT")
    _add_column(conn, "role_versions", "integrity_status TEXT")
    _add_column(conn, "role_versions", "last_verified_at TEXT")
    _add_column(conn, "role_versions", "role_tools_json TEXT")
    # 历史行：一律 config/archived，不冒充 evolution active；保留可审计。
    rows = conn.execute(
        "SELECT slug, version, definition_json, created_at, content_hash "
        "FROM role_versions").fetchall()
    for row in rows:
        digest = row["content_hash"] or hashlib.sha256(
            (row["definition_json"] or "").encode("utf-8")).hexdigest()
        conn.execute(
            "UPDATE role_versions SET kind=COALESCE(NULLIF(kind,''), 'config'), "
            "status=COALESCE(NULLIF(status,''), 'archived'), content_hash=?, "
            "updated_at=COALESCE(NULLIF(updated_at,''), created_at), "
            "coalesced_count=COALESCE(coalesced_count, 1), "
            "integrity_status=COALESCE(NULLIF(integrity_status,''), 'unverified') "
            "WHERE slug=? AND version=?",
            (digest, row["slug"], row["version"]))
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_role_versions_list "
        "ON role_versions(slug, kind, status, created_at DESC)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_role_versions_hash "
        "ON role_versions(slug, kind, content_hash)")

    # ---- proposals（候选归档；legacy 行保持 portrait/proposal_only） ----
    _add_column(conn, "proposals", "kind TEXT NOT NULL DEFAULT 'portrait'")
    _add_column(conn, "proposals", "tier TEXT NOT NULL DEFAULT 'proposal_only'")
    _add_column(conn, "proposals", "cycle_id TEXT")
    _add_column(conn, "proposals", "dedupe_key TEXT")
    _add_column(conn, "proposals", "base_version INTEGER")
    _add_column(conn, "proposals", "applied_version INTEGER")
    _add_column(conn, "proposals", "parent_id TEXT")
    _add_column(conn, "proposals", "evidence_json TEXT NOT NULL DEFAULT '[]'")
    _add_column(conn, "proposals", "manifest_json TEXT NOT NULL DEFAULT '{}'")
    _add_column(conn, "proposals", "predictions_json TEXT NOT NULL DEFAULT '{}'")
    _add_column(conn, "proposals", "diagnosis_json TEXT")
    _add_column(conn, "proposals", "eval_id TEXT")
    _add_column(conn, "proposals", "updated_at TEXT")
    _add_column(conn, "proposals", "decided_by TEXT")
    _add_column(conn, "proposals", "decision_note TEXT")
    conn.execute(
        "UPDATE proposals SET updated_at=COALESCE(NULLIF(updated_at,''), created_at)")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_proposals_active_dedupe "
        "ON proposals(role_slug, dedupe_key) "
        "WHERE status IN ('draft','queued','evaluating','pending','applied')")

    # ---- eval_runs（新家族，单写者 services.role_eval） -----------------
    conn.execute(
        """CREATE TABLE IF NOT EXISTS eval_runs (
            id                TEXT PRIMARY KEY,
            role_slug         TEXT NOT NULL,
            candidate_id      TEXT,
            baseline_version  INTEGER,
            candidate_version INTEGER,
            baseline_working_set_hash TEXT,
            candidate_working_set_hash TEXT,
            suite_id          TEXT NOT NULL,
            suite_digest      TEXT NOT NULL,
            held_in_json      TEXT NOT NULL DEFAULT '{}',
            held_out_json     TEXT NOT NULL DEFAULT '{}',
            diagnosis_json    TEXT NOT NULL DEFAULT '{}',
            integrity_json    TEXT NOT NULL DEFAULT '{}',
            cost_json         TEXT NOT NULL DEFAULT '{}',
            request_json      TEXT NOT NULL DEFAULT '{}',
            verdict           TEXT NOT NULL DEFAULT 'inconclusive',
            status            TEXT NOT NULL DEFAULT 'queued',
            error             TEXT,
            created_at        TEXT NOT NULL,
            started_at        TEXT,
            finished_at       TEXT
        )""")
    _add_column(conn, "eval_runs", "baseline_working_set_hash TEXT")
    _add_column(conn, "eval_runs", "candidate_working_set_hash TEXT")
    _add_column(conn, "eval_runs", "request_json TEXT NOT NULL DEFAULT '{}'")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_eval_runs_role "
        "ON eval_runs(role_slug, created_at DESC)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_eval_runs_candidate "
        "ON eval_runs(candidate_id)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_eval_runs_status ON eval_runs(status)")

    # ---- runtime_proposals（新家族，单写者 services.runtime_proposals） --
    conn.execute(
        """CREATE TABLE IF NOT EXISTS runtime_proposals (
            id                    TEXT PRIMARY KEY,
            dedupe_sig            TEXT NOT NULL,
            component_type        TEXT NOT NULL,
            component_key         TEXT NOT NULL,
            runtime_id            TEXT,
            title                 TEXT NOT NULL,
            severity              TEXT NOT NULL DEFAULT 'medium',
            status                TEXT NOT NULL DEFAULT 'draft',
            origin                TEXT NOT NULL DEFAULT 'agent',
            origin_role           TEXT,
            summary               TEXT NOT NULL,
            root_cause_hypothesis TEXT,
            proposed_change_md    TEXT NOT NULL,
            verification_md       TEXT,
            risk_md               TEXT,
            evidence_count        INTEGER NOT NULL DEFAULT 1,
            markdown_path         TEXT,
            export_path           TEXT,
            decision_note         TEXT,
            decided_by            TEXT,
            decided_at            TEXT,
            applied_ref           TEXT,
            verified_at           TEXT,
            created_at            TEXT NOT NULL,
            updated_at            TEXT NOT NULL
        )""")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_runtime_proposals_active "
        "ON runtime_proposals(dedupe_sig) "
        "WHERE status IN ('draft','open','triaged','accepted','implemented')")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_runtime_proposals_status "
        "ON runtime_proposals(status, created_at DESC)")

    # ---- runs / notes ---------------------------------------------------
    _add_column(conn, "runs", "role_space_version INTEGER")
    _add_column(conn, "runs", "working_set_hash TEXT")
    _add_column(conn, "notes", "origin TEXT NOT NULL DEFAULT 'system'")
    _add_column(conn, "notes", "source_cycle_id TEXT")
    _add_column(conn, "notes", "source_role_version INTEGER")
    _add_column(conn, "notes", "last_modified_by TEXT")


def _migrate_lobby_indexes_v1(conn: sqlite3.Connection) -> None:
    """任务大厅热路径索引：每任务最新 workflow / 每角色最新 run（幂等）。"""
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_workflows_task_created "
        "ON workflows(task_id, created_at DESC)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_runs_task_role_started "
        "ON runs(task_id, role_slug, started_at DESC)")


def _migrate_clarification_v1(conn: sqlite3.Connection) -> None:
    """v1.51 Cindy 规划前澄清：任务简报、澄清状态与版本历史（幂等）。

    只新增 tasks 字段与 task_brief_versions；不改 5 态任务状态机。
    存量任务默认 clarification_status='none'，澄清子系统对它们保持惰性。
    """
    for ddl in (
        "clarification_status TEXT NOT NULL DEFAULT 'none'",
        "intent_brief_json TEXT",
        "intent_brief_version INTEGER NOT NULL DEFAULT 0",
        "clarification_round INTEGER NOT NULL DEFAULT 0",
        "clarification_confirmed_at TEXT",
        "clarification_basis_hash TEXT",
    ):
        _add_column(conn, "tasks", ddl)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS task_brief_versions (
            id         TEXT PRIMARY KEY,
            task_id    TEXT NOT NULL,
            version    INTEGER NOT NULL,
            kind       TEXT NOT NULL,   -- draft | confirmed | human_edit | skipped
            brief_json TEXT NOT NULL,
            actor      TEXT NOT NULL,   -- cindy | human | system
            reason     TEXT,
            created_at TEXT NOT NULL,
            UNIQUE (task_id, version)
        )""")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_task_brief_versions_task "
        "ON task_brief_versions(task_id, version DESC)")
    conn.commit()


def _migrate_sandbox_v160(conn: sqlite3.Connection) -> None:
    """v1.60 执行沙箱 M0：实例表与 run/角色槽实例引用（幂等）。

    M0 只记录进程生命周期；策略/能力/作业表在后续迁移追加。实例表缺失时
    sandbox service 会静默跳过记录，不阻断角色执行。
    """
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sandbox_instances (
            id               TEXT PRIMARY KEY,
            scope_kind       TEXT NOT NULL,   -- role_session|one_shot|mcp_probe|poc_job
            scope_id         TEXT NOT NULL,
            role_slug        TEXT,
            backend          TEXT NOT NULL,
            tier             TEXT NOT NULL DEFAULT 'standard',
            profile          TEXT NOT NULL DEFAULT 'standard',
            capabilities_json TEXT NOT NULL DEFAULT '{}',
            status           TEXT NOT NULL DEFAULT 'starting',
            native_handle    TEXT,
            pid              INTEGER,
            root_dir         TEXT,
            generation       INTEGER NOT NULL DEFAULT 1,
            exit_reason      TEXT,
            peak_json        TEXT NOT NULL DEFAULT '{}',
            created_at       TEXT NOT NULL,
            updated_at       TEXT NOT NULL,
            ended_at         TEXT
        )""")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_sandbox_instances_scope "
        "ON sandbox_instances(scope_kind, scope_id, created_at)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_sandbox_instances_status "
        "ON sandbox_instances(status, updated_at)")
    _add_column(conn, "sandbox_instances", "rss_limit_mib INTEGER")
    _add_column(conn, "sandbox_instances", "pids_limit INTEGER")
    _add_column(conn, "sandbox_instances", "disk_limit_mib INTEGER")
    _add_column(conn, "sandbox_instances", "workspace_path TEXT")
    _add_column(conn, "runs", "sandbox_instance_id TEXT")
    _add_column(conn, "role_sessions", "sandbox_instance_id TEXT")
    _add_column(conn, "role_task_sessions", "sandbox_instance_id TEXT")
    _add_column(conn, "tasks", "sandbox_json TEXT NOT NULL DEFAULT '{}'")
    conn.commit()


def _migrate_sandbox_jobs_v160(conn: sqlite3.Connection) -> None:
    """v1.60 严格档作业表（M2）：job / phase / artifact。幂等。"""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sandbox_jobs (
            id                 TEXT PRIMARY KEY,
            kind               TEXT NOT NULL DEFAULT 'poc',
            task_id            TEXT,
            finding_id         TEXT,
            role_slug          TEXT,
            created_by         TEXT NOT NULL,
            created_by_type    TEXT NOT NULL DEFAULT 'human',
            tier               TEXT NOT NULL DEFAULT 'strict',
            profile            TEXT NOT NULL DEFAULT 'safe',
            spec_json          TEXT NOT NULL,
            spec_hash          TEXT NOT NULL,
            status             TEXT NOT NULL DEFAULT 'queued',
            approval_status    TEXT NOT NULL DEFAULT 'not_required',
            approved_by        TEXT,
            approved_at        TEXT,
            approval_note      TEXT,
            backend            TEXT,
            sandbox_instance_id TEXT,
            native_job_id      TEXT,
            timeout_seconds    INTEGER,
            started_at         TEXT,
            finished_at        TEXT,
            exit_code          INTEGER,
            signal             TEXT,
            failure_reason     TEXT,
            evidence_json      TEXT,
            log_dir            TEXT,
            artifact_dir       TEXT,
            created_at         TEXT NOT NULL,
            updated_at         TEXT NOT NULL
        )""")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_sandbox_jobs_task "
        "ON sandbox_jobs(task_id, created_at DESC)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_sandbox_jobs_finding "
        "ON sandbox_jobs(finding_id, created_at DESC)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_sandbox_jobs_status "
        "ON sandbox_jobs(status, created_at)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sandbox_job_phases (
            job_id       TEXT NOT NULL,
            seq          INTEGER NOT NULL,
            phase        TEXT NOT NULL,
            name         TEXT NOT NULL,
            cmd          TEXT NOT NULL,
            status       TEXT NOT NULL,
            exit_code    INTEGER,
            signal       TEXT,
            timed_out    INTEGER NOT NULL DEFAULT 0,
            duration_ms  INTEGER,
            stdout_path  TEXT,
            stderr_path  TEXT,
            started_at   TEXT,
            finished_at  TEXT,
            PRIMARY KEY (job_id, seq)
        )""")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sandbox_job_artifacts (
            job_id     TEXT NOT NULL,
            rel_path   TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            sha256     TEXT NOT NULL,
            removed_at TEXT,
            created_at TEXT NOT NULL,
            PRIMARY KEY (job_id, rel_path)
        )""")
    conn.commit()


def _migrate_slice_spec_v1(conn: sqlite3.Connection) -> None:
    """v1.62：scope 步骤持久化结构化切片 spec。幂等。"""
    if _setting(conn, "schema.slice_spec_v1"):
        return
    try:
        conn.execute("ALTER TABLE workflow_steps ADD COLUMN slice_spec_json TEXT")
    except sqlite3.OperationalError:
        pass
    _set_setting(conn, "schema.slice_spec_v1", "1")
    conn.commit()


def _migrate_slice_lock_v1(conn: sqlite3.Connection) -> None:
    """v1.62：scope 步骤持久化锁定集合（路径/配置/签名/测试数基线）。幂等。"""
    if _setting(conn, "schema.slice_lock_v1"):
        return
    try:
        conn.execute("ALTER TABLE workflow_steps ADD COLUMN slice_lock_json TEXT")
    except sqlite3.OperationalError:
        pass
    _set_setting(conn, "schema.slice_lock_v1", "1")
    conn.commit()


def _migrate_slice_replan_v1(conn: sqlite3.Connection) -> None:
    """v1.62 #10：scope 步骤持久化 replan 次数与审计（原因/新旧 spec 哈希）。幂等。"""
    if _setting(conn, "schema.slice_replan_v1"):
        return
    try:
        conn.execute(
            "ALTER TABLE workflow_steps ADD COLUMN slice_replan_json TEXT")
    except sqlite3.OperationalError:
        pass
    _set_setting(conn, "schema.slice_replan_v1", "1")
    conn.commit()


def _migrate_decision_verdicts_v1(conn: sqlite3.Connection) -> None:
    """v1.62：decisions 持久化 decide 的逐项 verdict 与证据引用。幂等。"""
    if _setting(conn, "schema.decision_verdicts_v1"):
        return
    try:
        conn.execute(
            "ALTER TABLE decisions ADD COLUMN verdicts_json TEXT NOT NULL DEFAULT '[]'")
    except sqlite3.OperationalError:
        pass
    _set_setting(conn, "schema.decision_verdicts_v1", "1")
    conn.commit()


def _migrate_stage_slot_v1(conn: sqlite3.Connection) -> None:
    """v1.62：存量 decide==verify 模板的 stage 上下文槽。幂等。

    stage 随步骤与 run 持久化，按 (role, task, slice, stage) 隔离会话槽；
    上下文隔离不等于模型错误隔离。
    """
    if _setting(conn, "schema.stage_slot_v1"):
        return
    _add_column(conn, "workflow_steps", "stage TEXT")
    _add_column(conn, "runs", "stage TEXT")
    # 已展开的存量 workflow：loop 中 decide 与验证角色相同时，把尚未执行的
    # decide 步骤补标 stage，升级后不再复用验证会话自判。只影响 decide 步骤。
    try:
        rows = conn.execute("SELECT id, definition_json FROM workflows").fetchall()
    except sqlite3.OperationalError:
        rows = []
    for row in rows:
        try:
            definition = json.loads(row["definition_json"] or "{}")
        except (TypeError, ValueError):
            continue
        loop = definition.get("loop") if isinstance(definition, dict) else None
        if not isinstance(loop, dict):
            continue

        def _phase_role(phase: str) -> str:
            spec = loop.get(phase)
            return str(spec.get("role") or "").strip() if isinstance(spec, dict) else ""

        decide = _phase_role("decide")
        verify = _phase_role("verify")
        verify2 = _phase_role("verify2") or verify
        if decide and decide in {verify, verify2}:
            conn.execute(
                "UPDATE workflow_steps SET stage='decide' WHERE workflow_id=? "
                "AND kind='decision' AND step_id LIKE '%.decide' "
                "AND COALESCE(stage,'')=''", (row["id"],))
    _set_setting(conn, "schema.stage_slot_v1", "1")
    conn.commit()


def _migrate_slice_cycle_v1(conn: sqlite3.Connection) -> None:
    """v1.62：slice/cycle 读模型列与旧数据回填。幂等。

    领域模型：``workflow_steps`` 的每一行是一个 slice；同一 ``slice_key`` 的行
    组成一个 cycle。``cycle_key`` 是显式列，``slice_key`` 保留兼容；无 slice_key
    的平铺步骤自成一个 cycle（cycle_key=step_id）。
    """
    for ddl in (
        "cycle_key TEXT",
        "slice_kind TEXT NOT NULL DEFAULT 'plain'",
        "body_step_id TEXT",
        "parent_slice_id TEXT",
        "loop_id TEXT",
        "loop_header_id TEXT",
        "slice_index INTEGER",
        # T15：loop body 行保存所属 cycle 规格（迭代准则 + 阶段 + 阻塞）。
        # 幂等加列，不升全局 SCHEMA_VERSION，回滚旧版本时列可忽略。
        "cycle_spec_json TEXT",
    ):
        _add_column(conn, "workflow_steps", ddl)
    # 旧行回填。只用 NULL/空值条件，重复执行不覆盖已写入的新模型数据。
    conn.execute(
        "UPDATE workflow_steps SET cycle_key = "
        "COALESCE(NULLIF(slice_key,''), step_id) "
        "WHERE cycle_key IS NULL OR cycle_key=''")
    conn.execute(
        "UPDATE workflow_steps SET body_step_id = step_id "
        "WHERE body_step_id IS NULL OR body_step_id=''")
    conn.execute(
        "UPDATE workflow_steps SET slice_kind = 'plain' "
        "WHERE slice_kind IS NULL OR slice_kind=''")
    # slice_index 按 (workflow, cycle) 内的行序（rowid）回填。
    conn.execute(
        "UPDATE workflow_steps SET slice_index = ("
        " SELECT COUNT(*) FROM workflow_steps w2"
        " WHERE w2.workflow_id = workflow_steps.workflow_id"
        "   AND w2.cycle_key = workflow_steps.cycle_key"
        "   AND w2.rowid < workflow_steps.rowid) "
        "WHERE slice_index IS NULL")
    conn.commit()


def _migrate_role_slice_context_v1(conn: sqlite3.Connection) -> None:
    """Per-slice 上下文（issue #24）：角色上下文槽增加 slice/cycle 查询列。

    ``role_task_sessions.task_key`` 仍是唯一槽 key（opaque）。新代码把 key 的
    slice 段写成 ``workflow_steps.step_id``（per-slice），并显式记录 ``slice_id``
    与 ``cycle_key``。旧行的 slice 段语义是 cycle，因此回填 ``cycle_key=slice_key``；
    ``slice_id`` 留空表示 legacy（旧 per-cycle 上下文不破坏性迁移）。
    """
    if _setting(conn, "schema.role_slice_context_v1"):
        return
    for spec in (
        "slice_id TEXT",     # workflow_steps.step_id；NULL = 旧 per-cycle 槽
        "cycle_key TEXT",    # 所属 cycle（旧 per-cycle 槽回填为 key 的 slice 段）
        "loop_id TEXT",      # 所属 loop（后续 ticket 填充）
    ):
        _add_column(conn, "role_task_sessions", spec)
    conn.execute(
        "UPDATE role_task_sessions SET cycle_key = slice_key "
        "WHERE cycle_key IS NULL AND slice_key IS NOT NULL")
    _set_setting(conn, "schema.role_slice_context_v1", "1")
    conn.commit()


# --- slice_key → cycle_key expand（issue #98 / T41）--------------------------
# Expand 阶段：所有仍以 slice_key 为权威的表补一个兼容 cycle_key 列并回填；
# 写路径双写，读取用 COALESCE(cycle_key, slice_key) 回退。Contract（T46）之前
# 不删除 slice_key，也不改变公开字段名。
_SLICE_CYCLE_COMPAT_TABLES: tuple[tuple[str, str], ...] = (
    ("runs", "slice_key"),
    ("activities", "slice_key"),
    ("notes", "slice_key"),
    ("context_manifests", "slice_key"),
    ("role_inbox_cursors", "slice_key"),
    ("run_subagents", "slice_key"),
    ("tasks", "source_slice_key"),
    ("task_dispatches", "source_slice_key"),
    # 既有 expand 由更早的迁移负责；纳入回填与哨兵以保持单一清单。
    ("workflow_steps", "slice_key"),
    ("role_task_sessions", "slice_key"),
)


def _cycle_column(source: str) -> str:
    """slice_key 的兼容列名；派遣/委派用 source_ 前缀的孪生列。"""
    return "source_cycle_key" if source == "source_slice_key" else "cycle_key"


def backfill_slice_cycle_keys(conn: sqlite3.Connection) -> dict[str, int]:
    """把 legacy 行的 slice_key 回填到兼容 cycle_key 列（幂等，只填空值）。

    返回本次实际更新的行数（按表），便于迁移/测试断言。已双写的行不会被改写。
    """
    counts: dict[str, int] = {}
    for table, source in _SLICE_CYCLE_COMPAT_TABLES:
        target = _cycle_column(source)
        if not _has_column(conn, table, target):
            continue
        cur = conn.execute(
            f"UPDATE {table} SET {target} = {source} "
            f"WHERE ({target} IS NULL OR {target}='') "
            f"AND {source} IS NOT NULL AND {source}<>''")
        if cur.rowcount:
            counts[table] = cur.rowcount
    # 旧 subagent 行可能连 slice_key 都没有：从父 run 的 cycle_key 补齐归属。
    if (_has_column(conn, "run_subagents", "cycle_key")
            and _has_column(conn, "runs", "cycle_key")):
        cur = conn.execute(
            "UPDATE run_subagents SET cycle_key = ("
            " SELECT r.cycle_key FROM runs r WHERE r.id = run_subagents.run_id) "
            "WHERE (cycle_key IS NULL OR cycle_key='') "
            "AND (slice_key IS NULL OR slice_key='') "
            "AND COALESCE((SELECT r.cycle_key FROM runs r "
            "              WHERE r.id = run_subagents.run_id),'')<>''")
        if cur.rowcount:
            counts["run_subagents"] = counts.get("run_subagents", 0) + cur.rowcount
    conn.commit()
    return counts


def missing_cycle_key_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """仍只有 slice_key、缺 cycle_key 的行数（按表）。"""
    counts: dict[str, int] = {}
    for table, source in _SLICE_CYCLE_COMPAT_TABLES:
        target = _cycle_column(source)
        if not _has_column(conn, table, target):
            continue
        row = conn.execute(
            f"SELECT COUNT(*) AS n FROM {table} "
            f"WHERE {source} IS NOT NULL AND {source}<>'' "
            f"AND ({target} IS NULL OR {target}='')").fetchone()
        n = int(row["n"]) if row is not None else 0
        if n:
            counts[table] = n
    return counts


def warn_missing_cycle_keys(conn: sqlite3.Connection) -> dict[str, int]:
    """启动哨兵：对未完成双写/回填的旧行告警（不阻断启动）。"""
    counts = missing_cycle_key_counts(conn)
    if counts:
        detail = ", ".join(f"{table}={n}" for table, n in counts.items())
        logger.warning(
            "slice/cycle expand incomplete: %d table(s) have slice_key without "
            "cycle_key: %s", len(counts), detail)
    return counts


def prefer_cycle_key(row) -> dict:
    """读取回退：优先 cycle_key，缺失时退回 slice_key（兼容旧行）。"""
    data = dict(row)
    if "slice_key" in data and not data.get("cycle_key"):
        data["cycle_key"] = data.get("slice_key")
    if "source_slice_key" in data and not data.get("source_cycle_key"):
        data["source_cycle_key"] = data.get("source_slice_key")
    return data


def prefer_cycle_sql(column: str = "slice_key", *, qualifier: str = "") -> str:
    """SQL 读取回退：优先 cycle_key，空值/缺失时退回兼容列（#100 / T43）。

    与 :func:`prefer_cycle_key` 同一语义，供直接以 SQL 读取带 ``cycle_key``
    的表时复用。``column`` 是可空兼容列名；``qualifier`` 用于 JOIN 中的表别名。
    """
    prefix = f"{qualifier}." if qualifier else ""
    return (f"COALESCE(NULLIF({prefix}cycle_key,''), "
            f"{prefix}{column})")


def _migrate_slice_cycle_v2(conn: sqlite3.Connection) -> None:
    """v1.67 expand：补 cycle_key 兼容列、回填旧行、加读取回退索引。幂等。"""
    for table, source in _SLICE_CYCLE_COMPAT_TABLES:
        _add_column(conn, table, f"{_cycle_column(source)} TEXT")
    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_runs_task_role_cycle_status "
        "ON runs(task_id, role_slug, cycle_key, status)",
        "CREATE INDEX IF NOT EXISTS idx_notes_task_cycle "
        "ON notes(role_slug, task_id, cycle_key)",
        "CREATE INDEX IF NOT EXISTS idx_role_inbox_cursors_cycle "
        "ON role_inbox_cursors(role_slug, task_id, cycle_key)",
        "CREATE INDEX IF NOT EXISTS idx_tasks_source_cycle "
        "ON tasks(source_task_id, source_cycle_key)",
        "CREATE INDEX IF NOT EXISTS idx_task_dispatches_source_cycle "
        "ON task_dispatches(source_task_id, source_cycle_key)",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass
    backfill_slice_cycle_keys(conn)


def _migrate_check_ledger_v1(conn: sqlite3.Connection) -> None:
    """v1.62：引擎检查运行与 decide verdict 的结构化台账（append-only）。幂等。"""
    if _setting(conn, "schema.check_ledger_v1"):
        return
    conn.execute("""
        CREATE TABLE IF NOT EXISTS check_ledger (
            id                   INTEGER PRIMARY KEY AUTOINCREMENT,
            record_type          TEXT NOT NULL,          -- run | verdict | audit
            task_id              TEXT,
            workflow_id          TEXT,
            execution_no         INTEGER,
            slice_key            TEXT,
            step_id              TEXT,
            scope_step_id        TEXT,
            check_id             TEXT,
            kind                 TEXT,
            source               TEXT,                   -- red|green|counterfactual|standalone|engine|manual
            command              TEXT,
            exit_code            INTEGER,
            signal               TEXT,
            timed_out            INTEGER NOT NULL DEFAULT 0,
            red_exit_code        INTEGER,
            collected_count      INTEGER,
            collected_baseline   INTEGER,
            junit_summary_json   TEXT NOT NULL DEFAULT '{}',
            failure_types_json   TEXT NOT NULL DEFAULT '[]',
            classification       TEXT,                   -- passed|valid_red|trivial_red|harness_error
            cause                TEXT,
            env_hash             TEXT,
            dependency_digest    TEXT,
            run_id               TEXT,
            verdict_status       TEXT,                   -- met|unmet|n.a.|unknown
            evidence_refs_json   TEXT NOT NULL DEFAULT '[]',
            decision_id          TEXT,
            detail_json          TEXT NOT NULL DEFAULT '{}',
            created_at           TEXT NOT NULL
        )""")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_check_ledger_workflow "
        "ON check_ledger(workflow_id, record_type, id)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_check_ledger_task "
        "ON check_ledger(task_id, created_at)")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_check_ledger_run "
        "ON check_ledger(run_id) WHERE record_type='run'")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_check_ledger_verdict "
        "ON check_ledger(decision_id, check_id) WHERE record_type='verdict'")
    _set_setting(conn, "schema.check_ledger_v1", "1")
    conn.commit()


def _migrate_runtime_canary_v162(conn: sqlite3.Connection) -> None:
    """v1.62.2 运行时环境金丝雀与 suspend 分类（幂等）。

    - runtime_canaries：按 (runtime, cli_version, policy_digest, os, sandbox_backend)
      缓存金丝雀结果；任一键变化得到新行，同键覆盖为最新结果。
    - runs.failure_message：失败原因（例如 runtime_env_error 的 EPERM 现场），
      供运行/任务卡直接展示，不再只给一个分类枚举。
    - runs.suspend_kind：区分 waiting_human（不走自动恢复）与 environment/system_restart
      （修复后可恢复）。
    """
    _add_column(conn, "runs", "failure_message TEXT")
    _add_column(conn, "runs", "suspend_kind TEXT")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS runtime_canaries (
            id               TEXT PRIMARY KEY,
            runtime_id       TEXT NOT NULL,
            cli_version      TEXT NOT NULL,
            policy_digest    TEXT NOT NULL,
            os               TEXT NOT NULL,
            sandbox_backend  TEXT NOT NULL,
            ok               INTEGER NOT NULL,
            skipped          INTEGER NOT NULL DEFAULT 0,
            detail           TEXT,
            output_tail      TEXT,
            duration_ms      INTEGER,
            checked_at       TEXT NOT NULL,
            UNIQUE (runtime_id, cli_version, policy_digest, os, sandbox_backend)
        )""")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_runtime_canaries_runtime "
        "ON runtime_canaries(runtime_id, checked_at DESC)")
    _set_setting(conn, "schema.runtime_canary_v162", "1")
    conn.commit()


def _migrate_runtime_canary_v170(conn: sqlite3.Connection) -> None:
    """#134 P0-7 / #144：金丝雀缓存键加入运行时环境契约版本。

    升级后恢复的 run 复用停机前冻结的 ``sandbox_policy``（policy_digest 是升级前
    计算的值），若缓存只按 digest 匹配就会沿用旧证据。这里给缓存行加
    ``env_contract`` 标记：读取时按运行时代码**当前**版本匹配，旧行（空串/旧版本）
    不命中，下一次检查覆盖为新版本结果。幂等加列，不升全局 SCHEMA_VERSION。
    """
    _add_column(conn, "runtime_canaries",
                "env_contract TEXT NOT NULL DEFAULT ''")
    _set_setting(conn, "schema.runtime_canary_v170", "1")
    conn.commit()


def _migrate_artifact_gate_v1(conn: sqlite3.Connection) -> None:
    """#33 设计步骤产物门禁：共享分支 canonical + 文件指纹。幂等、只增列。

    - workflow_steps.artifact_json：步骤声明的 artifact spec。
    - workflow_steps.artifact_verify_json：最近一次共享分支校验结果。
    - gate_packets.artifact_json：评审包冻结的 spec + 校验快照。
    """
    _add_column(conn, "workflow_steps",
                "artifact_json TEXT NOT NULL DEFAULT '{}'")
    _add_column(conn, "workflow_steps",
                "artifact_verify_json TEXT NOT NULL DEFAULT '{}'")
    _add_column(conn, "gate_packets",
                "artifact_json TEXT NOT NULL DEFAULT '{}'")
    _set_setting(conn, "schema.artifact_gate_v1", "1")
    conn.commit()


def _migrate_manifest_overrun_v1(conn: sqlite3.Connection) -> None:
    """#155 / v1.70 P1-3：上下文包 manifest 记录超出预算的字符数。

    预算从“只约束知识+时间线”改为覆盖整包（stage/protocol/brief/roster/
    contract），超出的部分写入 ``overrun_chars`` 供调优观测。旧库补列即可。
    """
    if _setting(conn, "schema.manifest_overrun_v1"):
        return
    try:
        conn.execute(
            "ALTER TABLE context_manifests "
            "ADD COLUMN overrun_chars INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    _set_setting(conn, "schema.manifest_overrun_v1", "1")
    conn.commit()


def _migrate_query_indexes_v1(conn: sqlite3.Connection) -> None:
    """#150 / v1.70 P1-1：高频扫描热路径索引（幂等、只增索引）。

    - activities(run_id, created_at)：scheduler tick 每轮按 run 取最新活动
      （``MAX(created_at)`` 相关子查询），此前只有 task_id 索引 → 全表扫。
    - audit(task_id, id)：任务时间线按 task 读取，此前无任何索引 → 全表扫。
    - token_usage(recorded_at)：治理/预算按时间窗口聚合，此前无索引 → 全表扫。

    只加索引、不改表结构，故不升全局 SCHEMA_VERSION；``IF NOT EXISTS`` 保证
    重复启动与旧库升级都安全（与 ``_migrate_lobby_indexes_v1`` 同模式）。
    """
    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_activities_run_created "
        "ON activities(run_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_audit_task_id "
        "ON audit(task_id, id)",
        "CREATE INDEX IF NOT EXISTS idx_token_usage_recorded_at "
        "ON token_usage(recorded_at)",
    ):
        conn.execute(stmt)
