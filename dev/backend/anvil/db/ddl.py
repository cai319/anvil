"""SQL DDL text for the SQLite state layer."""
from __future__ import annotations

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
    review_rework_count INTEGER NOT NULL DEFAULT 0, -- H9：连续最终评审驳回次数
    review_escalated_at TEXT,                       -- H9：达到阈值后升级人工决策的时间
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
    deliverables_json TEXT NOT NULL DEFAULT '[]',  -- 步骤交付契约：类别/入口/是否必需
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

-- One current watchdog receipt per run. History lives in audit/events.
CREATE TABLE IF NOT EXISTS step_wake_requests (
    run_id TEXT PRIMARY KEY REFERENCES runs(id) ON DELETE CASCADE,
    workflow_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    wake_id TEXT NOT NULL,
    issued_at TEXT NOT NULL,
    nudge_no INTEGER NOT NULL,
    outcome TEXT NOT NULL,
    failures INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS run_cleanup_pending (
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    reader TEXT NOT NULL,
    job TEXT NOT NULL,
    PRIMARY KEY (run_id, reader, job)
);
CREATE INDEX IF NOT EXISTS ix_cleanup_reader_job ON run_cleanup_pending(reader, job);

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
    hit_count   INTEGER NOT NULL DEFAULT 0,      -- 最终注入上下文的次数（不含仅召回）
    recall_count INTEGER NOT NULL DEFAULT 0,     -- 被相关性检索召回的次数（含未注入）
    last_recall_at TEXT,
    status      TEXT NOT NULL DEFAULT 'pending',  -- pending|approved|rejected
    lifecycle   TEXT NOT NULL DEFAULT 'active',  -- active|archived|superseded（仅 approved 生效）
    lifecycle_reason TEXT,                        -- needs_completion|manual|stale|superseded
    superseded_by TEXT,                           -- 替代它的新 lesson id
    archived_at TEXT,
    created_at  TEXT NOT NULL,
    approved_at TEXT,
    fingerprint TEXT,                             -- #321 exact identity: content + canonical fields
    dedup_key   TEXT,                             -- repo + ":" + fingerprint; legacy rows stay NULL
    consolidation_state TEXT                      -- #324 needs_review submission marker (no generic card)
);
-- #321 partial unique index is created by _migrate_lesson_identity_v1 (a
-- fresh DB runs the same migration, so both paths converge on one index).

-- 共享经验相关性检索事件（#269）：区分“被召回”与“最终注入”。
CREATE TABLE IF NOT EXISTS lesson_retrieval_events (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    lesson_id           TEXT NOT NULL,
    task_id             TEXT,
    run_id              TEXT,
    query               TEXT NOT NULL DEFAULT '',
    score               REAL NOT NULL DEFAULT 0,
    matched_fields_json TEXT NOT NULL DEFAULT '[]',
    injected            INTEGER NOT NULL DEFAULT 0,
    mode                TEXT NOT NULL,
    created_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_lesson_retrieval_events_created
    ON lesson_retrieval_events(created_at);
CREATE INDEX IF NOT EXISTS idx_lesson_retrieval_events_lesson
    ON lesson_retrieval_events(lesson_id);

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
    acceptance_criteria_json TEXT NOT NULL DEFAULT '[]',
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
    -- 已随 handoff 交付但尚未并入连续 watermark 的活动 id 区间 JSON。
    handoff_seen_intervals TEXT NOT NULL DEFAULT '[]',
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

-- Agent Inbox 拉模式 cursor（role × task × cycle；两阶段：check 读、commit 提交）
-- cycle_key='' 表示 task-wide；切片上下文用实际 cycle key，避免 A/B 游标互相推进。
-- slice_key 是只读兼容列（v1.67 expand，v1.71 停止应用写入，v1.7x 只读保留，
-- 1.8x 数据模型切割时删除）。
CREATE TABLE IF NOT EXISTS role_inbox_cursors (
    role_slug        TEXT NOT NULL,
    task_id          TEXT NOT NULL,
    slice_key        TEXT,
    cycle_key        TEXT NOT NULL DEFAULT '',
    last_activity_id INTEGER NOT NULL DEFAULT 0,
    updated_at       TEXT NOT NULL,
    PRIMARY KEY (role_slug, task_id, cycle_key)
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

-- #305 派遣熔断的手工清除/恢复标记。按 scope + scope_key 记录清除时间；
-- 早于 cleared_at 的失败不再计入连续失败，新的失败从清除后重新累计。
CREATE TABLE IF NOT EXISTS dispatch_circuit_resets (
    scope      TEXT NOT NULL,           -- task_role | runtime
    scope_key  TEXT NOT NULL,           -- '<task_id>::<role>' 或 runtime id
    cleared_at TEXT NOT NULL,
    cleared_by TEXT,
    reason     TEXT,
    PRIMARY KEY (scope, scope_key)
);

-- #308 运行时配额/限流事故：每个 runtime 至多一条当前事故记录。一次事故窗口内
-- 只创建一张人工升级卡（escalation_todo_id）；冷却结束或成功运行后关闭，
-- 下一次配额失败开启新事故。失败类别与日志尾部引用随记录持久化，供治理状态面展示。
CREATE TABLE IF NOT EXISTS runtime_quota_incidents (
    runtime_id             TEXT PRIMARY KEY,
    state                  TEXT NOT NULL DEFAULT 'open',   -- open | closed
    incident_started_at    TEXT NOT NULL,
    open_until             TEXT NOT NULL,
    failure_class          TEXT,
    failure_log_tail_ref   TEXT,
    run_id                 TEXT,
    task_id                TEXT,
    escalation_todo_id     TEXT,
    escalation_object_id   TEXT,
    created_at             TEXT NOT NULL,
    updated_at             TEXT NOT NULL
);

-- 目标拆解 draft（编排者产出任务树，人类审阅后落板）
CREATE TABLE IF NOT EXISTS board_drafts (
    id           TEXT PRIMARY KEY,
    workspace_id TEXT,
    goal         TEXT NOT NULL,
    tree_json    TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'pending',  -- pending|approved|rejected|superseded
    created_by   TEXT,
    created_at   TEXT NOT NULL,
    decided_at   TEXT,
    -- tree_json 的形状版本；NULL/1 = legacy，2 = 严格 schema。
    tree_schema_version INTEGER,
    -- #500: persisted Evidence Coverage Matrix snapshot at human approval.
    evidence_coverage_matrix_json TEXT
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
    -- draft|submitted|confirmed|false_positive|changes_requested|withdrawn
    decided_by       TEXT,
    decided_at       TEXT,
    decision_note    TEXT,
    version          INTEGER NOT NULL DEFAULT 1,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    submitted_at     TEXT,
    evidence_json    TEXT NOT NULL DEFAULT '[]'  -- H2 resolved evidence entries
);

CREATE INDEX IF NOT EXISTS idx_task_findings_task_status
    ON task_findings(task_id, status, severity, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_task_reviewers_role
    ON task_reviewers(role_slug);
"""

# Task-level reviews also work without an issue board. Keep their DDL
# independent of schema.issue_board_v1, already set on older v5 installations.
QUALITY_REVIEW_DDL = (
    """CREATE TABLE IF NOT EXISTS quality_reviews (
        id TEXT PRIMARY KEY,
        task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
        title TEXT NOT NULL,
        scope TEXT NOT NULL,
        mode TEXT NOT NULL CHECK(mode IN ('delegated','specialist','independent')),
        owner_role TEXT NOT NULL,
        peer_roles TEXT NOT NULL,
        created_by TEXT NOT NULL,
        finding_id TEXT,
        publisher_role TEXT,
        status TEXT NOT NULL,
        assignee TEXT,
        version INTEGER NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    """CREATE INDEX IF NOT EXISTS idx_quality_task ON quality_reviews(task_id,status)""",
    """CREATE UNIQUE INDEX IF NOT EXISTS idx_quality_link ON quality_reviews(task_id,finding_id)
        WHERE finding_id IS NOT NULL AND status NOT IN ('proposed','cancelled')""",
    """CREATE TABLE IF NOT EXISTS workflow_quality_reviews (
        workflow_id TEXT NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
        review_id TEXT NOT NULL UNIQUE REFERENCES quality_reviews(id) ON DELETE CASCADE,
        PRIMARY KEY(workflow_id, review_id)
    )""",
    """CREATE TABLE IF NOT EXISTS quality_review_history (
        review_id TEXT NOT NULL REFERENCES quality_reviews(id) ON DELETE CASCADE,
        version INTEGER NOT NULL,
        actor TEXT NOT NULL,
        action TEXT NOT NULL,
        note TEXT NOT NULL,
        at TEXT NOT NULL,
        assigned_to TEXT,
        snapshot TEXT,
        PRIMARY KEY (review_id,version)
    )""",
)

# HITL 治理 HumanTodo（v1.83 H3）：以 (object_type, object_id, action) 唯一
# 的人工待办物化表。既有 v5 库通过 _migrate_human_todos_v1 幂等创建，
# 不升全局 SCHEMA_VERSION（v1.8x 例外，见 db/constants.py）。
HUMAN_TODOS_SCHEMA = """
CREATE TABLE IF NOT EXISTS human_todos (
    id                TEXT PRIMARY KEY,
    object_type       TEXT NOT NULL,
    object_id         TEXT NOT NULL,
    action            TEXT NOT NULL,
    kind              TEXT NOT NULL,            -- l1_gate|l2_request|l3_ops|l4_notice
    state             TEXT NOT NULL DEFAULT 'open',
    -- open|resolved|superseded|expired
    blocking          INTEGER NOT NULL DEFAULT 1,
    title             TEXT NOT NULL DEFAULT '',
    context           TEXT NOT NULL DEFAULT 'null',
    expected_action   TEXT NOT NULL DEFAULT '',
    evidence_refs_json TEXT NOT NULL DEFAULT '[]',
    provenance        TEXT NOT NULL DEFAULT '',
    task_id           TEXT,
    due_at            TEXT,
    resolved_at       TEXT,
    resolved_by       TEXT,
    superseded_by     TEXT,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    source            TEXT                      -- canonical human_todo_sources id
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_human_todos_key
    ON human_todos(object_type, object_id, action);
CREATE INDEX IF NOT EXISTS idx_human_todos_state_kind_due
    ON human_todos(state, kind, due_at);
CREATE INDEX IF NOT EXISTS idx_human_todos_object
    ON human_todos(object_type, object_id);
"""

# 提及投递（v1.84，Raft 式频道消息 + 每收件人投递）：一条 mention activity
# 可按收件人产生多行投递，状态机 pending → notified/woken → read/answered，
# 另有 undeliverable（重试耗尽）与 suppressed（撤回/终态）。既有库通过
# _migrate_mention_deliveries_v1 幂等创建，不升全局 SCHEMA_VERSION。
MENTION_DELIVERIES_SCHEMA = """
CREATE TABLE IF NOT EXISTS mention_deliveries (
    id               TEXT PRIMARY KEY,
    activity_id      INTEGER NOT NULL,
    task_id          TEXT,
    role_slug        TEXT NOT NULL,
    state            TEXT NOT NULL DEFAULT 'pending',
    -- pending|notified|woken|read|answered|undeliverable|suppressed
    attempts         INTEGER NOT NULL DEFAULT 0,
    next_attempt_at  TEXT,
    last_error       TEXT,
    wake_ref         TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    resolved_at      TEXT,
    resolved_by      TEXT,
    -- v1.86.1 reply identity: one row is one reply request.
    reply_required   INTEGER NOT NULL DEFAULT 0,
    source_context_address TEXT,
    target_context_address TEXT,
    reply_scope      TEXT,
    answered_by_activity_id INTEGER,
    handled_in_context_address TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_mention_deliveries_recipient
    ON mention_deliveries(activity_id, role_slug);
CREATE INDEX IF NOT EXISTS idx_mention_deliveries_role_state
    ON mention_deliveries(role_slug, state, next_attempt_at);
CREATE INDEX IF NOT EXISTS idx_mention_deliveries_task
    ON mention_deliveries(task_id, state);
"""

# #444: persisted run delivery queue. Each active run has at most one
# ``queued``/``delivering`` row; delivered/dropped rows stay as an audit-ish
# history so the same run can be woken again later. Additive only; created by
# ``_migrate_run_deliveries_v1`` (no SCHEMA_VERSION bump).
RUN_DELIVERIES_SCHEMA = """
CREATE TABLE IF NOT EXISTS run_deliveries (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id            TEXT NOT NULL,
    role_slug         TEXT NOT NULL,
    task_id           TEXT,
    slice_key         TEXT,
    slice_id          TEXT,
    stage             TEXT,
    priority          INTEGER NOT NULL DEFAULT 100,
    status            TEXT NOT NULL DEFAULT 'queued',
    -- queued | delivering | delivered | dropped
    enqueued_at       TEXT NOT NULL,
    attempts          INTEGER NOT NULL DEFAULT 0,
    next_delivery_at  TEXT,
    claimed_at        TEXT,
    delivered_at      TEXT,
    dropped_reason    TEXT,
    updated_at        TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_run_deliveries_active
    ON run_deliveries(run_id) WHERE status IN ('queued', 'delivering');
CREATE INDEX IF NOT EXISTS idx_run_deliveries_role_status
    ON run_deliveries(role_slug, status, priority, enqueued_at);
CREATE INDEX IF NOT EXISTS idx_run_deliveries_task
    ON run_deliveries(task_id, status);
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
    deliverable_category TEXT,                  -- source|design|tests|run_instructions|evidence|other
    finding_id  TEXT,                           -- explicit link to task_findings.id
    created_by  TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_task_deliverables_task
    ON task_deliverables(task_id, created_at);
CREATE INDEX IF NOT EXISTS idx_task_deliverables_finding
    ON task_deliverables(task_id, finding_id, created_at);
"""

# Role execution evaluation (REE-PERSIST): append-only system evaluations plus
# append-only human calibration annotations. Created idempotently by
# ``_migrate_role_evaluations_v1``; no SCHEMA_VERSION bump.
ROLE_EVALUATIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS role_evaluations (
    id                 TEXT PRIMARY KEY,
    task_id            TEXT NOT NULL,
    role_slug          TEXT NOT NULL,
    completion_key     TEXT NOT NULL,
    completion_status  TEXT NOT NULL,          -- done | closed
    policy_kind        TEXT NOT NULL,          -- executor | aggregation | planner
    policy_version     TEXT NOT NULL,          -- ree-v1
    status             TEXT NOT NULL,          -- scored | insufficient_evidence
    system_score       REAL,                   -- NULL when insufficient
    system_confidence  REAL NOT NULL DEFAULT 0,
    breakdown_json     TEXT NOT NULL DEFAULT '{}',
    evidence_json      TEXT NOT NULL DEFAULT '{}',
    role_space_version INTEGER,
    created_at         TEXT NOT NULL,
    UNIQUE(task_id, role_slug, completion_key, policy_version)
);
CREATE INDEX IF NOT EXISTS idx_role_evaluations_role
    ON role_evaluations(role_slug, created_at);
CREATE INDEX IF NOT EXISTS idx_role_evaluations_task
    ON role_evaluations(task_id, created_at);

CREATE TABLE IF NOT EXISTS role_evaluation_annotations (
    id             TEXT PRIMARY KEY,
    evaluation_id  TEXT NOT NULL,
    rater          TEXT NOT NULL,              -- human (auth.role)
    kind           TEXT NOT NULL,              -- accepted | adjusted | skipped
    score          REAL,                       -- adjusted 1..5 / copied system score; NULL for skipped
    comment        TEXT,
    supersedes_id  TEXT,
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_role_evaluation_annotations_eval
    ON role_evaluation_annotations(evaluation_id, created_at);
"""

# #367: baseline replay cache for paired RSI evaluation. Keyed by the immutable
# identity of the comparison; candidate replays are never stored here. The
# role slug is part of the key because a baseline replay materializes a
# role-specific home even when two roles share one suite/version number.
EVAL_REPLAY_CACHE_SCHEMA = """
CREATE TABLE IF NOT EXISTS eval_replay_cache (
    role_slug                 TEXT NOT NULL,
    suite_digest              TEXT NOT NULL,
    baseline_version          INTEGER NOT NULL,
    item_digest               TEXT NOT NULL,
    eval_config_digest        TEXT NOT NULL,
    baseline_working_set_hash TEXT NOT NULL,
    result_json               TEXT NOT NULL,
    created_at                TEXT NOT NULL,
    PRIMARY KEY (
        role_slug, suite_digest, baseline_version, item_digest,
        eval_config_digest, baseline_working_set_hash
    )
);
CREATE INDEX IF NOT EXISTS idx_eval_replay_cache_suite
    ON eval_replay_cache(role_slug, suite_digest, baseline_version);
"""

# RSI observation business-key identity (#332 / v1.85.1). The observation stays
# the `rsi.observation` event; this table is the unique identity
# `(role, task, completion_key)` so retries/repeated closeout cannot inflate
# evidence. Event source ids remain indexes only. Created idempotently by
# ``_migrate_rsi_observations_v1`` (backfills legacy observations); no
# SCHEMA_VERSION bump.
RSI_OBSERVATIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS rsi_observations (
    role_slug      TEXT NOT NULL,
    task_id        TEXT NOT NULL,
    completion_key TEXT NOT NULL,
    event_id       INTEGER NOT NULL,
    created_at     TEXT NOT NULL,
    PRIMARY KEY (role_slug, task_id, completion_key)
);
CREATE INDEX IF NOT EXISTS idx_rsi_observations_event
    ON rsi_observations(event_id);
"""

# #382: shadow observation ledger for context-fit failures. One row per
# (run, cause, trigger attempt); additive, no SCHEMA_VERSION bump.
CONTEXT_REMEDIATIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS context_remediations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id          TEXT NOT NULL,
    task_id         TEXT,
    workflow_id     TEXT,
    step_id         TEXT,
    role_slug       TEXT,
    trigger         TEXT NOT NULL,
    cause           TEXT NOT NULL,
    confidence      REAL NOT NULL,
    suggested_level TEXT NOT NULL,
    attempt         INTEGER NOT NULL,
    mode            TEXT NOT NULL,
    evidence_json   TEXT NOT NULL DEFAULT '{}',
    decision_json   TEXT NOT NULL DEFAULT '{}',
    created_at      TEXT NOT NULL,
    UNIQUE (run_id, cause, attempt)
);
CREATE INDEX IF NOT EXISTS idx_context_remediations_run
    ON context_remediations(run_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_context_remediations_task
    ON context_remediations(task_id, created_at DESC);
"""

# #386: per-step window/catalog overrides applied to the next retry only.
CONTEXT_FIT_STEP_OVERRIDES_SCHEMA = """
CREATE TABLE IF NOT EXISTS context_fit_step_overrides (
    workflow_id   TEXT NOT NULL,
    step_id       TEXT NOT NULL,
    window_tokens INTEGER,
    catalog_json  TEXT NOT NULL DEFAULT '{}',
    updated_at    TEXT NOT NULL,
    PRIMARY KEY (workflow_id, step_id)
);
"""

# #391: additive PlanningFeedback ledger for Cindy's later planning/revision.
CONTEXT_FIT_ANOMALIES_SCHEMA = """
CREATE TABLE IF NOT EXISTS context_fit_anomalies (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id         TEXT,
    workflow_id     TEXT,
    step_id         TEXT,
    slice_id        TEXT NOT NULL,
    role_slug       TEXT,
    cause           TEXT NOT NULL,
    confidence      REAL NOT NULL DEFAULT 0,
    pattern_key     TEXT NOT NULL,
    severity        TEXT NOT NULL,
    trigger         TEXT NOT NULL,
    evidence_json   TEXT NOT NULL DEFAULT '{}',
    reasoning       TEXT NOT NULL DEFAULT '',
    recommendation  TEXT NOT NULL DEFAULT 'keep_watching',
    status          TEXT NOT NULL DEFAULT 'open',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    UNIQUE (slice_id, cause, trigger)
);
CREATE INDEX IF NOT EXISTS idx_context_fit_anomalies_task
    ON context_fit_anomalies(task_id, status, updated_at DESC);
"""

# FTS5 is M4 (memory search); create it now if the build supports it, otherwise
# search degrades to LIKE.
FTS_SCHEMA = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts "
    "USING fts5(role_slug, content, tokenize='porter')"
)
