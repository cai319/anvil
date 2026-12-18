<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: dev/backend/anvil/config.py + dev/backend/anvil/services/features.py + dev/contracts/config_registry.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_config_docs.py -->

# Anvil Configuration Reference

> Generated from `dev/backend/anvil/config.py`, `dev/backend/anvil/services/features.py` and `dev/contracts/config_registry.json`. Do not edit by hand.

Related generated docs: [Architecture](ARCHITECTURE.md) · [Modules](MODULES.md) · [API reference](api-reference.md)

## Overview

- Environment variables documented: **281** (read from `config.py`).
- Runtime feature flags registered: **46** (defined in `services/features.py`).
- Environment defaults below are the source defaults from `config.py`, not values from the current shell.
- Changing environment variables requires a backend restart. Runtime feature flags can be toggled through `/api/v1/features`; overrides are persisted in SQLite `settings` under `feature.<key>` and re-applied at startup.
- Unknown keys are not part of this registry; a new `_env("ANVIL_*")` call or feature flag changes this document and fails the drift check until regenerated.

## Runtime feature flags

| Key | Config attr | Env var | Env default | Category | Summary |
|---|---|---|---|---|---|
| `experience_capture` | `EXPERIENCE_CAPTURE_ENABLED` | `ANVIL_EXPERIENCE_CAPTURE` | `'1'` | knowledge | 任务完成、失败、返工或评审驳回时，自动生成待审批知识草稿。 |
| `lesson_consolidation_enforce` | `LESSON_CONSOLIDATION_ENFORCE` | `ANVIL_LESSON_CONSOLIDATION_ENFORCE` | `'1' if LESSON_CONSOLIDATION_MODE == 'enforce' else '0'` | knowledge | 自动合并/替换相似经验并自动批准无歧义新卡；关闭则只审计（shadow）。 |
| `knowledge_harvest_reminder` | `KNOWLEDGE_HARVEST_REMINDER_ENABLED` | `ANVIL_KNOWLEDGE_HARVEST_REMINDER` | `'1'` | knowledge | 任务 done 后自动提醒 Cindy 收割任务/主题/频道知识。 |
| `knowledge_llm_cleaning` | `KNOWLEDGE_LLM_CLEANING_ENABLED` | `ANVIL_KNOWLEDGE_LLM_CLEANING` | `'0'` | knowledge | 人工按需把 proposed 知识卡整理成“场景/效果/证据”结构。 |
| `knowledge_repos` | `KNOWLEDGE_REPOS_ENABLED` | `ANVIL_KNOWLEDGE_REPOS` | `'1'` | knowledge | 建任务时自动识别并绑定主题知识库；低相关时创建任务级知识库。 |
| `task_knowledge` | `TASK_KNOWLEDGE_ENABLED` | `ANVIL_TASK_KNOWLEDGE` | `'1'` | knowledge | 把当前任务的任务共享知识注入角色上下文。 |
| `channel_knowledge` | `CHANNEL_KNOWLEDGE_ENABLED` | `ANVIL_CHANNEL_KNOWLEDGE` | `'0'` | knowledge | 让绑定频道的任务在上下文与规划阶段读取频道知识。 |
| `context_manifest` | `CONTEXT_MANIFEST_ENABLED` | `ANVIL_CONTEXT_MANIFEST` | `'1'` | context | 记录每次上下文注入了哪些知识、来源和字符数。 |
| `planning_v2` | `PLANNING_V2` | `ANVIL_PLANNING_V2` | `'1'` | context | Cindy 使用模板化协议、单次上下文包、loop v2 与运行时切片。 |
| `deferred_projection` | `DEFERRED_PROJECTION` | `ANVIL_DEFERRED_PROJECTION` | `'1'` | context | 持久会话在实际投递前才写 CLAUDE.md，避免任务间互相覆盖。 |
| `projection_stable_only` | `PROJECTION_STABLE_ONLY` | `ANVIL_PROJECTION_STABLE_ONLY` | `'0'` | context | 指令文件只保留会话内稳定的 L0 前缀，易变知识改由消息投递。 |
| `task_workspace` | `TASK_WORKSPACE_ENABLED` | `ANVIL_TASK_WORKSPACE` | `'1'` | workspace | 每个任务使用独立目录，隔离代码、产物和任务级知识草稿。 |
| `task_workspace_cleanup` | `TASK_WORKSPACE_CLEANUP_ENABLED` | `ANVIL_TASK_WORKSPACE_CLEANUP` | `'1'` | workspace | 按保留天数清理已归档任务的工作空间，活跃任务永不清理。 |
| `dispatch_auto_from_mention` | `DISPATCH_AUTO_FROM_MENTION` | `ANVIL_DISPATCH_AUTO_FROM_MENTION` | `'0'` | collaboration | Agent 间 @ 判定为独立工作时自动创建派遣子任务；关闭则退回当前 task 回复 run。 |
| `dispatch_circuit_breaker` | `DISPATCH_CIRCUIT_BREAKER` | `ANVIL_DISPATCH_CIRCUIT_BREAKER` | `'0'` | collaboration | 按失败历史给出允许/退避/熔断/配额暂停决策；默认只审计不改调度。 |
| `role_rsi` | `ROLE_RSI_ENABLED` | `ANVIL_ROLE_RSI` | `'0'` | evolution | 角色 RSI 总开关：从任务中复盘、积累经验并产生演进候选。 |
| `role_rsi_autonomous_knowledge` | `ROLE_RSI_AUTONOMOUS_KNOWLEDGE` | `ANVIL_ROLE_RSI_AUTONOMOUS_KNOWLEDGE` | `'0'` | evolution | 允许 RSI 把成功任务的经验直接写成角色私有经验卡。 |
| `role_rsi_reflection` | `ROLE_RSI_REFLECTION` | `ANVIL_ROLE_RSI_REFLECTION` | `'1'` | evolution | 让角色在空闲窗口复盘近期任务，生成候选与经验。 |
| `role_rsi_evaluation` | `ROLE_RSI_EVALUATION` | `ANVIL_ROLE_RSI_EVALUATION` | `'0'` | evolution | 候选先跑隐藏回放对比；只有冻结的晋级 suite 的 promote 才进入人工评审。 |
| `role_rsi_eval_baseline_cache` | `ROLE_RSI_EVAL_BASELINE_CACHE` | `ANVIL_ROLE_RSI_EVAL_BASELINE_CACHE` | `'1'` | evolution | 同一 baseline 套件在多个候选间只重放一次；候选重放永不缓存。 |
| `role_evaluation_ui` | `ROLE_EVALUATION_UI` | `ANVIL_ROLE_EVALUATION_UI` | `'0'` | evolution | 任务详情展示各角色系统执行评分，角色页展示聚合与趋势；不做排行榜。 |
| `role_evaluation_human` | `ROLE_EVALUATION_HUMAN` | `ANVIL_ROLE_EVALUATION_HUMAN` | `'0'` | evolution | done 任务详情提供可选的人工采纳/调整/跳过，不覆盖系统分与任务状态。 |
| `role_evaluation_rsi_evidence` | `ROLE_EVALUATION_RSI_EVIDENCE` | `ANVIL_ROLE_EVALUATION_RSI_EVIDENCE` | `'0'` | evolution | 把脱敏的执行评价聚合接入 RSI evidence 与 rsi show；默认关闭。 |
| `role_rsi_auto_rollback` | `ROLE_RSI_AUTO_ROLLBACK` | `ANVIL_ROLE_RSI_AUTO_ROLLBACK` | `'1'` | evolution | 晋级后观察窗内表现变差时，自动回到上一批准版本。 |
| `role_rsi_rubric_judge` | `ROLE_RSI_RUBRIC_JUDGE` | `ANVIL_ROLE_RSI_RUBRIC_JUDGE` | `'0'` | evolution | 没有确定性验收时，用固定评分器给出诊断。 |
| `role_rsi_lock_strategy` | `ROLE_RSI_LOCK_STRATEGY` | `ANVIL_ROLE_RSI_LOCK_STRATEGY` | `'0'` | evolution | agent 不能直接改 instruction/principles，只能提候选。 |
| `role_rsi_strategy_publishing` | `ROLE_RSI_STRATEGY_PUBLISHING` | `ANVIL_ROLE_RSI_STRATEGY_PUBLISHING` | `'0'` | evolution | 允许把 Strategy 候选/直写发布到生产；默认关闭。 |
| `role_rsi_replay_l2` | `ROLE_RSI_REPLAY_L2` | `ANVIL_ROLE_RSI_REPLAY_L2` | `'0'` | evolution | 预留开关：在隔离环境重跑历史任务。 |
| `runtime_proposals` | `RUNTIME_PROPOSALS_ENABLED` | `ANVIL_RUNTIME_PROPOSALS` | `'1'` | evolution | 把角色遇到的运行时问题整理成给人类执行的修复提案。 |
| `runtime_proposal_detector` | `RUNTIME_PROPOSAL_DETECTOR` | `ANVIL_RUNTIME_PROPOSAL_DETECTOR` | `'0'` | evolution | 系统巡检员：扫描运行时健康和失败 run，自动创建 draft。 |
| `cindy_clarification` | `CINDY_CLARIFICATION_ENABLED` | `ANVIL_CINDY_CLARIFICATION` | `'1'` | workflow | Cindy 首次规划任务前先澄清意图、确认任务简报与流程强度。 |
| `acceptance_step` | `ACCEPTANCE_STEP_ENABLED` | `ANVIL_ACCEPTANCE_STEP` | `'0'` | workflow | 终止 decision 步骤声明 accepts_task；人工批准即任务验收，直接 done。 |
| `restart_recovery_recurring` | `RESTART_RECOVERY_RECURRING` | `ANVIL_RESTART_RECOVERY_RECURRING` | `'1'` | rollback | 后端重启后被跳过的 run 在后续 tick 继续恢复；关闭回到一次性启动恢复。 |
| `strict_state_cas` | `STRICT_STATE_CAS` | `ANVIL_STRICT_STATE_CAS` | `'1'` | rollback | run/task 状态迁移必须命中允许的来源状态；关闭回到旧的无守卫写入。 |
| `sse_event_driven` | `SSE_EVENT_DRIVEN` | `ANVIL_SSE_EVENT_DRIVEN` | `'1'` | rollback | 有界队列、按状态变化发布；关闭回到每 5 秒无条件广播。 |
| `db_pool` | `DB_POOL_ENABLED` | `ANVIL_DB_POOL` | `'1'` | rollback | 请求连接默认复用进程级有界连接池；关闭回滚为逐连接直开。 |
| `history_retention` | `HISTORY_RETENTION_ENABLED` | `ANVIL_HISTORY_RETENTION` | `'1'` | rollback | 按保留期清理过期历史、终态队列表/后台作业与孤儿文件。 |
| `history_retention_vacuum` | `HISTORY_RETENTION_VACUUM_ENABLED` | `ANVIL_HISTORY_RETENTION_VACUUM` | `'1'` | rollback | 清理后执行 SQLite 增量 VACUUM 回收空闲页；关闭只删除不整理。 |
| `history_retention_analyze` | `HISTORY_RETENTION_ANALYZE_ENABLED` | `ANVIL_HISTORY_RETENTION_ANALYZE` | `'1'` | rollback | 清理后执行 ANALYZE/PRAGMA optimize 更新查询计划统计。 |
| `sandbox` | `SANDBOX_ENABLED` | `ANVIL_SANDBOX_ENABLED` | `'1'` | security | 角色执行与 PoC 运行使用 OS 级沙箱边界。 |
| `daily_review_activity_gate` | `DAILY_REVIEW_ACTIVITY_GATE` | `ANVIL_DAILY_REVIEW_ACTIVITY_GATE` | `'1'` | context | 角色最近 lookback 内无 Run/活动/笔记时跳过当次每日复盘。 |
| `daily_review` | `DAILY_REVIEW_ENABLED` | `ANVIL_DAILY_REVIEW` | `'1'` | context | 为所有启用角色自动创建并触发每日复盘 reminder。 |
| `aux_fresh_context` | `AUX_FRESH_CONTEXT` | `ANVIL_AUX_FRESH_CONTEXT` | `'1'` | context | 每日复盘、提醒、lesson/note 补齐等无任务 Run 各自使用 aux:<run_id> 短会话。 |
| `jit_memory_tiers` | `JIT_MEMORY_TIERS` | `ANVIL_JIT_MEMORY_TIERS` | `'0'` | context | notes/lessons/频道/任务/主题知识改为 L0–L3 分层与 top-k 指针注入。 |
| `loop_carry_summary` | `LOOP_CARRY_SUMMARY` | `ANVIL_LOOP_CARRY_SUMMARY` | `'0'` | context | 跨 Cycle 只交接上一 Cycle 同一 Logical Step 的 ≤500 token 摘要与证据指针。 |
| `recitation` | `RECITATION_ENABLED` | `ANVIL_RECITATION` | `'0'` | context | 每次唤醒在上下文末尾注入 5 行进度便签（目标/已完成/下一步/阻塞/文件）。 |

### Feature flag details

#### `experience_capture` — 自动经验捕获

- **Config attr**: `EXPERIENCE_CAPTURE_ENABLED`
- **Environment variable**: `ANVIL_EXPERIENCE_CAPTURE` (default `'1'`)
- **Category**: knowledge
- **Summary**: 任务完成、失败、返工或评审驳回时，自动生成待审批知识草稿。
- **Description**: 开启后：任务完成、步骤实质失败、返工或评审驳回时，自动生成 proposed 知识草稿。任务已绑定主题知识库时写入该主题库，否则写入任务级知识库的 drafts/。捕获不调用 LLM、不读取角色私有 notes，也不会自动批准。关闭后：不会自动生成草稿，只能由角色/人类显式写入或手动晋升。

#### `lesson_consolidation_enforce` — 共享经验整合 enforce

- **Config attr**: `LESSON_CONSOLIDATION_ENFORCE`
- **Environment variable**: `ANVIL_LESSON_CONSOLIDATION_ENFORCE` (default `'1' if LESSON_CONSOLIDATION_MODE == 'enforce' else '0'`)
- **Category**: knowledge
- **Summary**: 自动合并/替换相似经验并自动批准无歧义新卡；关闭则只审计（shadow）。
- **Description**: 开启后：写入与每小时池任务会把相似经验自动合并/替换，质量门通过的无歧义新卡自动批准；0.60–0.85 的歧义卡进入 lesson_consolidation 例外队列，由 human 在收件箱选择「确认合并」或「保留分开」。关闭后：只写 lesson.consolidation 审计，不修改 lessons 表；新卡仍走普通审批。开关右侧显示累计自动批准数与当前待处理例外数；切换立即生效，无需重启。

#### `knowledge_harvest_reminder` — 任务完成知识收割提醒

- **Config attr**: `KNOWLEDGE_HARVEST_REMINDER_ENABLED`
- **Environment variable**: `ANVIL_KNOWLEDGE_HARVEST_REMINDER` (default `'1'`)
- **Category**: knowledge
- **Summary**: 任务 done 后自动提醒 Cindy 收割任务/主题/频道知识。
- **Description**: 开启后：Cindy 规划完成且 human 落板 workflow 时自动生成一条 when(task done) 提醒，任务完成时触发 Cindy 用任务上下文整理任务知识、主题知识与频道知识；Cindy 只写 proposed/待审草稿，不自动批准，人工/任务参与者批准后生效。取消/删除任务会移除未触发提醒，重新打开已落板任务会补回。关闭后：不再自动生成提醒，已有提醒保留；仍可手工创建 when 提醒。

#### `knowledge_llm_cleaning` — LLM 知识清洗

- **Config attr**: `KNOWLEDGE_LLM_CLEANING_ENABLED`
- **Environment variable**: `ANVIL_KNOWLEDGE_LLM_CLEANING` (default `'0'`)
- **Category**: knowledge
- **Summary**: 人工按需把 proposed 知识卡整理成“场景/效果/证据”结构。
- **Description**: 开启后：可在主题知识库审批页对单张 proposed 卡执行“LLM 清洗预览”，查看字段/正文 diff 和引用后再决定是否应用；也可用 CLI 小批量 dry-run。清洗只写回 proposed，不自动批准，不编造证据，失败时保留原卡。关闭后：隐藏清洗入口，API 返回 409；质量门仍生效。

#### `knowledge_repos` — 主题知识库自动绑定

- **Config attr**: `KNOWLEDGE_REPOS_ENABLED`
- **Environment variable**: `ANVIL_KNOWLEDGE_REPOS` (default `'1'`)
- **Category**: knowledge
- **Summary**: 建任务时自动识别并绑定主题知识库；低相关时创建任务级知识库。
- **Description**: 开启后：创建任务时按标题、描述和标签自动识别并绑定最多 3 个主题知识库；相关性低于阈值且有主题信号时，在任务工作空间内创建任务级知识库。关闭后：不自动绑定或创建，已有绑定保留，新任务回退到 shared/legacy 检索范围。

#### `task_knowledge` — 任务知识注入

- **Config attr**: `TASK_KNOWLEDGE_ENABLED`
- **Environment variable**: `ANVIL_TASK_KNOWLEDGE` (default `'1'`)
- **Category**: knowledge
- **Summary**: 把当前任务的任务共享知识注入角色上下文。
- **Description**: 开启后：当前任务的任务共享知识会进入 CIC / one-shot 上下文，任务参与角色可读写。关闭后：已有任务知识保留，但不再注入新上下文；写入与审批数据不受影响。

#### `channel_knowledge` — 频道知识注入

- **Config attr**: `CHANNEL_KNOWLEDGE_ENABLED`
- **Environment variable**: `ANVIL_CHANNEL_KNOWLEDGE` (default `'0'`)
- **Category**: knowledge
- **Summary**: 让绑定频道的任务在上下文与规划阶段读取频道知识。
- **Description**: 开启后：绑定频道的任务在 CIC 和规划阶段会读取该频道已批准的频道知识。关闭后：频道知识仍可创建、审批和存储，但不会进入任务上下文。

#### `context_manifest` — 上下文来源清单

- **Config attr**: `CONTEXT_MANIFEST_ENABLED`
- **Environment variable**: `ANVIL_CONTEXT_MANIFEST` (default `'1'`)
- **Category**: context
- **Summary**: 记录每次上下文注入了哪些知识、来源和字符数。
- **Description**: 开启后：每次 CIC 和运行时投影都会记录上下文块（层级、来源 ID、字符数、是否注入、丢弃原因），用于回答“为什么这条知识进入了上下文”以及审计跨任务污染。关闭后：不写清单，少量减少数据库写入，但失去上下文可观测性。

#### `planning_v2` — 规划链路 v2

- **Config attr**: `PLANNING_V2`
- **Environment variable**: `ANVIL_PLANNING_V2` (default `'1'`)
- **Category**: context
- **Summary**: Cindy 使用模板化协议、单次上下文包、loop v2 与运行时切片。
- **Description**: 开启后：Cindy 使用外置 Markdown 模板、冷/热唤醒上下文包、loop kind/硬上限、plan_shape flat/loop/auto 与 plan_slices 运行时 cycles。关闭后：上下文装配与澄清轮次回退到旧路径；提示词已外置为模板，完整回退到 v1.65 仍需版本回滚。

#### `deferred_projection` — 延迟投影

- **Config attr**: `DEFERRED_PROJECTION`
- **Environment variable**: `ANVIL_DEFERRED_PROJECTION` (default `'1'`)
- **Category**: context
- **Summary**: 持久会话在实际投递前才写 CLAUDE.md，避免任务间互相覆盖。
- **Description**: 开启后：持久会话在实际投递前才写 CLAUDE.md / .claude，避免任务 B 的投影覆盖正在执行的任务 A。关闭后：回到 run 创建时投影，任务并行时可能出现跨任务文件覆盖，不建议关闭。

#### `projection_stable_only` — 冻结 L0 指令前缀

- **Config attr**: `PROJECTION_STABLE_ONLY`
- **Environment variable**: `ANVIL_PROJECTION_STABLE_ONLY` (default `'0'`)
- **Category**: context
- **Summary**: 指令文件只保留会话内稳定的 L0 前缀，易变知识改由消息投递。
- **Description**: 开启后：工作区指令文件（CLAUDE.md/AGENTS.md）的 managed block 只写入系统提示、职责、instruction、工作流与角色准则等会话内稳定内容；任务/频道/主题知识、笔记、共享经验与任务正文改为通过 Context Packet 与唤醒增量投递，保证 prompt cache 前缀字节稳定。无任务后台 Run 不再把整段 prompt 抄进指令文件。关闭后：恢复旧的完整投影。

#### `task_workspace` — 任务独立工作空间

- **Config attr**: `TASK_WORKSPACE_ENABLED`
- **Environment variable**: `ANVIL_TASK_WORKSPACE` (default `'1'`)
- **Category**: workspace
- **Summary**: 每个任务使用独立目录，隔离代码、产物和任务级知识草稿。
- **Description**: 开启后：每个任务使用独立 data/task-workspaces/<task-id>/，代码、产物和任务级知识草稿互不串扰。关闭后：回退角色 home，多个任务共享目录和投影文件。仅影响后续新任务/新 run，已有工作空间不会删除。

#### `task_workspace_cleanup` — 工作空间自动清理

- **Config attr**: `TASK_WORKSPACE_CLEANUP_ENABLED`
- **Environment variable**: `ANVIL_TASK_WORKSPACE_CLEANUP` (default `'1'`)
- **Category**: workspace
- **Summary**: 按保留天数清理已归档任务的工作空间，活跃任务永不清理。
- **Description**: 开启后：调度器按 ANVIL_TASK_WORKSPACE_RETENTION_DAYS（默认 30 天）清理已归档任务的工作空间；active 任务永不清理。关闭后：不自动删除，磁盘占用会持续增长，需要人工清理。

#### `dispatch_auto_from_mention` — Agent 间 @ 自动派遣

- **Config attr**: `DISPATCH_AUTO_FROM_MENTION`
- **Environment variable**: `ANVIL_DISPATCH_AUTO_FROM_MENTION` (default `'0'`)
- **Category**: collaboration
- **Summary**: Agent 间 @ 判定为独立工作时自动创建派遣子任务；关闭则退回当前 task 回复 run。
- **Description**: 人类 @ 和显式 context_mode=dispatch 始终可派遣；此开关只控制 Agent 之间的自动升级。开启后：Agent 对无关请求的 @ 会创建不阻塞当前 workflow 的派遣子任务（独立 task 上下文，完成后可自动回切）。关闭后：不创建 child task，也不新建 slice；改为在当前 task 的已有 slice 或任务级上下文创建/复用一个 @ 回复 run。关闭不停止执行，只是不独立建卡；适合先观察 router 判断，再决定是否开启自动派遣。派遣/委派都是子任务：不修改 workflow、不需要 Cindy 介入；派遣提交即完成（无人工评审），委派由派发角色验收并释放父步骤；父 workflow 的最终人工审批不受影响。

#### `dispatch_circuit_breaker` — 派遣失败熔断（影子）

- **Config attr**: `DISPATCH_CIRCUIT_BREAKER`
- **Environment variable**: `ANVIL_DISPATCH_CIRCUIT_BREAKER` (default `'0'`)
- **Category**: collaboration
- **Summary**: 按失败历史给出允许/退避/熔断/配额暂停决策；默认只审计不改调度。
- **Description**: 开启（默认关闭=影子）：调度 tick 与人工认领共用同一个派遣决策面，根据 (task, role) 的连续瞬态失败、runtime 级配额/限流证据给出 allow / backoff / circuit_open / paused_by_quota。关闭时决策只写审计并在治理状态接口暴露，不改变任何派遣或认领行为；开启后才按决策阻止新的唤醒。成功 run、配额冷却结束或人工 resume 会清除对应熔断。

#### `role_rsi` — 角色 RSI（总开关）

- **Config attr**: `ROLE_RSI_ENABLED`
- **Environment variable**: `ANVIL_ROLE_RSI` (default `'0'`)
- **Category**: evolution
- **Summary**: 角色 RSI 总开关：从任务中复盘、积累经验并产生演进候选。
- **Description**: 开启后：任务完成写回执；满足条件时在角色空闲窗口反思，产出经验卡、候选和运行时提案；所有晋级仍需人工。关闭后：不产生观测/候选，现有行为不变。建议先按角色 definition.rsi.enabled 试点。

#### `role_rsi_autonomous_knowledge` — RSI 自主知识卡

- **Config attr**: `ROLE_RSI_AUTONOMOUS_KNOWLEDGE`
- **Environment variable**: `ANVIL_ROLE_RSI_AUTONOMOUS_KNOWLEDGE` (default `'0'`)
- **Category**: evolution
- **Summary**: 允许 RSI 把成功任务的经验直接写成角色私有经验卡。
- **Description**: 开启后：成功任务提炼的经验卡可自主写入，仍受质量、去重和实践门控制；失败/返工只写 draft。关闭后：所有知识卡都要人工批准。不改系统提示、工具或权限。v1.85.1 起默认关闭：检索知识必须通过不可信数据边界（作用域过滤、不覆盖 Charter、不授予工具权限、提示注入拒绝）后才允许开启。

#### `role_rsi_reflection` — RSI 反思 run

- **Config attr**: `ROLE_RSI_REFLECTION`
- **Environment variable**: `ANVIL_ROLE_RSI_REFLECTION` (default `'1'`)
- **Category**: evolution
- **Summary**: 让角色在空闲窗口复盘近期任务，生成候选与经验。
- **Description**: 开启后：满足触发条件时创建一次性反思 run，消耗角色 runtime token；任务唤醒会抢占。关闭后：只积累 observation，不调用模型。

#### `role_rsi_evaluation` — RSI 自动评估准入（v1.85 起强制）

- **Config attr**: `ROLE_RSI_EVALUATION`
- **Environment variable**: `ANVIL_ROLE_RSI_EVALUATION` (default `'0'`)
- **Category**: evolution
- **Summary**: 候选先跑隐藏回放对比；只有冻结的晋级 suite 的 promote 才进入人工评审。
- **Description**: v1.85 起评估 worker 随 RSI 总开关启动：候选创建后自动入队做隐藏回放对比。8+8 只作为启动冒烟门，不能作为晋级证据；正式晋级需要显式标记为 promotion、覆盖 success/failure/rework/handoff/negative_transfer 家族、声明主指标（首次验收通过率或人工返工率）与护栏、并已冻结出 digest 的 suite。没有合格 suite 时产品保持 shadow-only，候选不会进入生产试点。只有合格 suite 的 promote 结论才进入 HumanTodo；reject 自动归档，inconclusive 不进入人工评审。该开关保留用于旧配置兼容，不再是自动评估的前置条件。

#### `role_rsi_eval_baseline_cache` — RSI 评估 baseline 重放缓存

- **Config attr**: `ROLE_RSI_EVAL_BASELINE_CACHE`
- **Environment variable**: `ANVIL_ROLE_RSI_EVAL_BASELINE_CACHE` (default `'1'`)
- **Category**: evolution
- **Summary**: 同一 baseline 套件在多个候选间只重放一次；候选重放永不缓存。
- **Description**: 开启（默认）：评估器按 suite digest、baseline version、item digest、eval config digest 与 baseline working set hash 缓存 baseline 重放结果。相同 key 的后续候选直接复用，任一 digest 变化即失效；候选回放始终重新执行，不会写入缓存。缓存只复用 baseline 评分/费用数据，不改变评估结论；eval 用量仍只记在 eval_runs.cost_json，不写入 token_usage。关闭：每次候选评估都重新重放 baseline，回到 v1.86 行为，仅用于回滚排障。

#### `role_evaluation_ui` — 角色执行评分（只读 UI）

- **Config attr**: `ROLE_EVALUATION_UI`
- **Environment variable**: `ANVIL_ROLE_EVALUATION_UI` (default `'0'`)
- **Category**: evolution
- **Summary**: 任务详情展示各角色系统执行评分，角色页展示聚合与趋势；不做排行榜。
- **Description**: 开启后：done/closed 任务详情页显示只读的「执行评分」卡片，按角色展示系统分、置信度、policy kind、可展开的 breakdown 与证据链接；证据不足的角色显示 insufficient_evidence，不显示 0 分。角色页展示该角色的聚合（n、均值、中位数、分布、样本不足/低置信数量、按 policy_kind 分组、人工校准汇总），样本少于 5 时标注“样本不足”且不展示趋势，不做跨角色排名或对比。只读，不提供人工校准入口，也不改变评审/任务状态。关闭后：卡片、评分面板和评分请求都不出现，页面行为不变；已有评分记录仍可通过只读 API 读取。与 ANVIL_ROLE_EVALUATION（计算开关）相互独立：关闭计算不会删除历史评分。

#### `role_evaluation_human` — 角色执行评分（人工校准）

- **Config attr**: `ROLE_EVALUATION_HUMAN`
- **Environment variable**: `ANVIL_ROLE_EVALUATION_HUMAN` (default `'0'`)
- **Category**: evolution
- **Summary**: done 任务详情提供可选的人工采纳/调整/跳过，不覆盖系统分与任务状态。
- **Description**: 开启且「角色执行评分（只读 UI）」同时开启时：done 任务详情的执行评分卡片提供一次可选人工校准——采纳系统分、调整为 1–5 分（可附 2000 字内评论）或跳过。人工结果写入独立 annotation，不覆盖系统分、不创建收件箱待办、不进入评审、不改变任务状态；跳过后不再提示；closed 任务不展示校准入口。关闭后：只读评分卡片不受影响，annotation 端点返回 404。

#### `role_evaluation_rsi_evidence` — 角色执行评分（RSI 证据）

- **Config attr**: `ROLE_EVALUATION_RSI_EVIDENCE`
- **Environment variable**: `ANVIL_ROLE_EVALUATION_RSI_EVIDENCE` (default `'0'`)
- **Category**: evolution
- **Summary**: 把脱敏的执行评价聚合接入 RSI evidence 与 rsi show；默认关闭。
- **Description**: 开启且 RSI 总开关开启时：rsi_episodes.build_evidence 与 rsi show / status 增加只读 evaluations 块，包含系统分聚合（n、均值、中位数、分布、证据不足数、按 policy_kind 分组）、人工校准汇总（采纳率、平均偏差）以及最近任务的 policy_kind / 分数 / 置信度。逐任务人工评论、评分人身份与原始 annotation 文本永不进入证据。评分不进入 soak_check、promote/reject、自动回滚或任务 readiness；关闭后不再输出该块，历史评分仍可只读读取。

#### `role_rsi_auto_rollback` — RSI SOAKING 自动回滚

- **Config attr**: `ROLE_RSI_AUTO_ROLLBACK`
- **Environment variable**: `ANVIL_ROLE_RSI_AUTO_ROLLBACK` (default `'1'`)
- **Category**: evolution
- **Summary**: 晋级后观察窗内表现变差时，自动回到上一批准版本。
- **Description**: 开启后：新版本晋级后持续看实际成功率和返工，连续退化超过噪声阈值就切回上一个曾人工批准的版本，并写审计。只回到人工批准过的状态，不会自动晋级；关闭后只告警，由人工回滚。

#### `role_rsi_rubric_judge` — RSI rubric judge

- **Config attr**: `ROLE_RSI_RUBRIC_JUDGE`
- **Environment variable**: `ANVIL_ROLE_RSI_RUBRIC_JUDGE` (default `'0'`)
- **Category**: evolution
- **Summary**: 没有确定性验收时，用固定评分器给出诊断。
- **Description**: 开启后：可用冻结 rubric judge 产出诊断，但需要人工校准（κ≥0.6）和抽检；结论仍封顶 inconclusive，不能单独作为晋级依据。默认关闭；优先使用确定性 verifier。

#### `role_rsi_lock_strategy` — 锁定 Strategy 直写

- **Config attr**: `ROLE_RSI_LOCK_STRATEGY`
- **Environment variable**: `ANVIL_ROLE_RSI_LOCK_STRATEGY` (default `'0'`)
- **Category**: evolution
- **Summary**: agent 不能直接改 instruction/principles，只能提候选。
- **Description**: 开启后：agent 直写 instruction 会被拒绝；追加准则会转成待审批候选；human 直写仍可用。正式启用 RSI 的角色建议开启，避免绕过反思与评估。

#### `role_rsi_strategy_publishing` — Strategy 发布

- **Config attr**: `ROLE_RSI_STRATEGY_PUBLISHING`
- **Environment variable**: `ANVIL_ROLE_RSI_STRATEGY_PUBLISHING` (default `'0'`)
- **Category**: evolution
- **Summary**: 允许把 Strategy 候选/直写发布到生产；默认关闭。
- **Description**: 关闭（默认）：Strategy 候选（principles、instruction.strategy、playbook 编辑）与直接写 instruction/principles 在应用或发布入口被拒绝，并写审计，角色内容不变；知识卡演进仍照常可用。开启后：通过评估的 Strategy 候选与人工直写可以发布到角色内容。该开关只控制 Strategy，不影响知识卡。

#### `role_rsi_replay_l2` — RSI 任务回放 L2

- **Config attr**: `ROLE_RSI_REPLAY_L2`
- **Environment variable**: `ANVIL_ROLE_RSI_REPLAY_L2` (default `'0'`)
- **Category**: evolution
- **Summary**: 预留开关：在隔离环境重跑历史任务。
- **Description**: 设计上用于让候选在临时角色 home/workspace 中执行真实任务；当前版本的 ReplayRunner 由“RSI 隐藏回放评估”控制，本开关尚未单独生效，保留给后续拆分 L1/L2 门控。

#### `runtime_proposals` — 运行时改进提案

- **Config attr**: `RUNTIME_PROPOSALS_ENABLED`
- **Environment variable**: `ANVIL_RUNTIME_PROPOSALS` (default `'1'`)
- **Category**: evolution
- **Summary**: 把角色遇到的运行时问题整理成给人类执行的修复提案。
- **Description**: 角色遇到 skill 加载失败、MCP 连不上、runtime 配置/超时等自己不能改的问题时，生成带证据和修复建议的 Markdown 提案。默认开启：只生成提案，不会自动应用；角色只能建 draft/追加证据，流转和导出由 human 完成。

#### `runtime_proposal_detector` — 运行时提案自动检测

- **Config attr**: `RUNTIME_PROPOSAL_DETECTOR`
- **Environment variable**: `ANVIL_RUNTIME_PROPOSAL_DETECTOR` (default `'0'`)
- **Category**: evolution
- **Summary**: 系统巡检员：扫描运行时健康和失败 run，自动创建 draft。
- **Description**: 定期检查 runtime 是否 missing/unhealthy，以及超时/启动失败/上下文溢出的 run，自动创建 draft 并附证据。不会改运行时、审批或推进生命周期。默认关闭：运行时不稳定时可能一次生成很多 draft；当前只覆盖这几类信号，其他问题仍靠角色/人工提案。

#### `cindy_clarification` — Cindy 规划前澄清

- **Config attr**: `CINDY_CLARIFICATION_ENABLED`
- **Environment variable**: `ANVIL_CINDY_CLARIFICATION` (default `'1'`)
- **Category**: workflow
- **Summary**: Cindy 首次规划任务前先澄清意图、确认任务简报与流程强度。
- **Description**: 开启后：Cindy 在首次规划阶段先进入澄清对话（每轮 1-3 个带推荐答案的问题），产出结构化任务简报；human 在任务会话的简报卡确认或跳过后，才允许创建 workflow 草案并启动 planner。流程强度在澄清阶段选择，未确认简报时服务端拒绝 workflow 草案。只影响 Cindy 的首次规划阶段；已有 workflow、已执行、非 todo 任务完全不受影响。关闭后：Cindy 回到直接规划，已有澄清状态不影响已启动的 run。

#### `acceptance_step` — 显式验收步骤（model A）

- **Config attr**: `ACCEPTANCE_STEP_ENABLED`
- **Environment variable**: `ANVIL_ACCEPTANCE_STEP` (default `'0'`)
- **Category**: workflow
- **Summary**: 终止 decision 步骤声明 accepts_task；人工批准即任务验收，直接 done。
- **Description**: 开启后：工作流定义可在终止静态 decision 步骤（kind=decision，authority=human|joint）声明 accepts_task。人工批准该步骤前先做与任务终审相同的就绪检查（问题板就绪：完成或空板无 reviewer 自动放行，gating findings 已决、无未完成子任务、无其他 running workflow）；就绪则任务直接 done，驳回仍走 on_reject 返工，joint 下 AI 只记录建议。关闭后：批准 decision 步骤仍按旧路径进入任务级最终评审；已通过验收的任务保持 done（有审计）。

#### `restart_recovery_recurring` — 重启恢复每 tick 重试（v1.70）

- **Config attr**: `RESTART_RECOVERY_RECURRING`
- **Environment variable**: `ANVIL_RESTART_RECOVERY_RECURRING` (default `'1'`)
- **Category**: rollback
- **Summary**: 后端重启后被跳过的 run 在后续 tick 继续恢复；关闭回到一次性启动恢复。
- **Description**: 开启（默认）：重启恢复是每 tick 的常规阶段，角色忙/退避未到/pump 瞬态失败而跳过的 run 会在后续 tick 继续尝试，并保留每角色串行、3 次上限与指数退避。关闭：回到 v1.69 的一次性启动恢复（成功恢复一个 run 后本进程不再重试），仅用于回滚排障；被跳过的 run 可能永久停在 suspended。

#### `strict_state_cas` — 严格状态 CAS（v1.70）

- **Config attr**: `STRICT_STATE_CAS`
- **Environment variable**: `ANVIL_STRICT_STATE_CAS` (default `'1'`)
- **Category**: rollback
- **Summary**: run/task 状态迁移必须命中允许的来源状态；关闭回到旧的无守卫写入。
- **Description**: 开启（默认）：所有带 from_statuses 的状态迁移做 compare-and-set，终态不可被并发覆盖/复活。关闭：忽略 from_statuses 直接写目标状态，回到 v1.69 行为，仅用于回滚排障，会重新引入取消/完成被覆盖的风险。

#### `sse_event_driven` — SSE 事件驱动（v1.70）

- **Config attr**: `SSE_EVENT_DRIVEN`
- **Environment variable**: `ANVIL_SSE_EVENT_DRIVEN` (default `'1'`)
- **Category**: rollback
- **Summary**: 有界队列、按状态变化发布；关闭回到每 5 秒无条件广播。
- **Description**: 开启（默认）：每个订阅有界队列，tick 合并、仅状态变化时发布，空闲只发keep-alive；慢客户端不会导致内存增长。关闭：回到 v1.69 的无界队列与每 5 秒无条件 tick 广播，仅用于回滚排障。

#### `db_pool` — SQLite 连接池（v1.87.5）

- **Config attr**: `DB_POOL_ENABLED`
- **Environment variable**: `ANVIL_DB_POOL` (default `'1'`)
- **Category**: rollback
- **Summary**: 请求连接默认复用进程级有界连接池；关闭回滚为逐连接直开。
- **Description**: 开启（默认）：请求连接经进程级有界连接池租约复用，默认 8 连接、2 MiB 页缓存、无 mmap，降低并发读的 RSS 放大。关闭：回滚到每个请求新建/关闭 SQLite 连接（ANVIL_DB_POOL=0 等价），仅用于排障。

#### `history_retention` — 历史保留与孤儿清理（v1.87.5）

- **Config attr**: `HISTORY_RETENTION_ENABLED`
- **Environment variable**: `ANVIL_HISTORY_RETENTION` (default `'1'`)
- **Category**: rollback
- **Summary**: 按保留期清理过期历史、终态队列表/后台作业与孤儿文件。
- **Description**: 开启（默认）：启动时执行一次幂等孤儿清理，调度维护 phase 按保留期清理 events/audit/leases/检索事件、终态 run_deliveries 与background_jobs、终态 checkpoints 及过期/孤立文件；ADR-0020 经验整合审计/回滚数据和活跃任务事实永远豁免。关闭：不执行自动清理与启动孤儿清理（ANVIL_HISTORY_RETENTION=0 等价），仅用于回滚。

#### `history_retention_vacuum` — 历史清理后空间整理（v1.87.5）

- **Config attr**: `HISTORY_RETENTION_VACUUM_ENABLED`
- **Environment variable**: `ANVIL_HISTORY_RETENTION_VACUUM` (default `'1'`)
- **Category**: rollback
- **Summary**: 清理后执行 SQLite 增量 VACUUM 回收空闲页；关闭只删除不整理。
- **Description**: 开启（默认）：历史保留删除数据后执行 incremental_vacuum/VACUUM 回收磁盘空间。关闭（ANVIL_HISTORY_RETENTION_VACUUM=0 等价）：只删除行，不执行 VACUUM，用于排障或规避长写锁。

#### `history_retention_analyze` — 历史清理后统计信息更新（v1.87.5）

- **Config attr**: `HISTORY_RETENTION_ANALYZE_ENABLED`
- **Environment variable**: `ANVIL_HISTORY_RETENTION_ANALYZE` (default `'1'`)
- **Category**: rollback
- **Summary**: 清理后执行 ANALYZE/PRAGMA optimize 更新查询计划统计。
- **Description**: 开启（默认）：历史保留删除数据后对相关表执行 ANALYZE 与 PRAGMA optimize，避免删除后查询计划退化。关闭（ANVIL_HISTORY_RETENTION_ANALYZE=0 等价）：跳过统计更新，仅用于回滚/排障。

#### `sandbox` — 执行沙箱

- **Config attr**: `SANDBOX_ENABLED`
- **Environment variable**: `ANVIL_SANDBOX_ENABLED` (default `'1'`)
- **Category**: security
- **Summary**: 角色执行与 PoC 运行使用 OS 级沙箱边界。
- **Description**: 开启后：角色进程经平台沙箱启动（macOS Seatbelt / Windows 命名 Job），工作区写范围、资源上限与 Anvil 秘密读拒绝生效；严格档缺失时阻止 PoC/动态验证。关闭后：退回宿主直跑（等同 host-unsafe），安全边界消失；仅用于排障。环境变量 ANVIL_SANDBOX=host-unsafe 优先于本开关。

#### `daily_review_activity_gate` — 每日复盘活动门控（v1.87）

- **Config attr**: `DAILY_REVIEW_ACTIVITY_GATE`
- **Environment variable**: `ANVIL_DAILY_REVIEW_ACTIVITY_GATE` (default `'1'`)
- **Category**: context
- **Summary**: 角色最近 lookback 内无 Run/活动/笔记时跳过当次每日复盘。
- **Description**: 开启（默认）：每日复盘 reminder 仍为所有启用角色创建；触发时若角色在最近 24 小时（ANVIL_DAILY_REVIEW_ACTIVITY_LOOKBACK_HOURS 可调）内没有任何 Run、活动或笔记，则跳过本次唤醒，只推进 next_fire_at 并写 reminder.daily_review_skipped 审计。自动复盘自身的 Run 不算活动；用户自定义 prompt 的 reminder 不受门控。关闭：恢复每天固定触发。

#### `daily_review` — 自动每日复盘（v1.87）

- **Config attr**: `DAILY_REVIEW_ENABLED`
- **Environment variable**: `ANVIL_DAILY_REVIEW` (default `'1'`)
- **Category**: context
- **Summary**: 为所有启用角色自动创建并触发每日复盘 reminder。
- **Description**: 开启（默认）：新建/回填角色时自动维护一条每日 09:00 复盘 reminder，并在到期时创建唤醒。关闭：不再自动创建复盘 reminder；已存在的自动复盘 reminder 到期时只推进下次触发时间、不创建 Run，并写跳过审计。用于整体回滚自动复盘。

#### `aux_fresh_context` — 后台 Run 独立 aux 上下文（v1.87）

- **Config attr**: `AUX_FRESH_CONTEXT`
- **Environment variable**: `ANVIL_AUX_FRESH_CONTEXT` (default `'1'`)
- **Category**: context
- **Summary**: 每日复盘、提醒、lesson/note 补齐等无任务 Run 各自使用 aux:<run_id> 短会话。
- **Description**: 开启（默认）：无任务 aux Run 分配独立的 __global__::stage::aux:<run_id> 上下文槽，不再续跑共享的 __global__ 长会话；每次分配写 context.aux_slot_allocated 审计。关闭：aux 调用方回退到旧 __global__ 槽，行为与 v1.86 一致。RSI 反思使用自己的 __rsi_reflect__ 槽，不受此开关影响。

#### `jit_memory_tiers` — JIT 知识检索 + 记忆分层（v1.87）

- **Config attr**: `JIT_MEMORY_TIERS`
- **Environment variable**: `ANVIL_JIT_MEMORY_TIERS` (default `'0'`)
- **Category**: context
- **Summary**: notes/lessons/频道/任务/主题知识改为 L0–L3 分层与 top-k 指针注入。
- **Description**: 开启：L0 常驻合同永不裁剪；L1 每次唤醒工作集（前次摘要、未读、决策/阻塞、top-3 笔记）≤2K token；L2 每个来源只给 top-3 条、每条 ≤300 token，并附文件/检索命令指针；L3 归档（完整日志/动作）只给指针，绝不批量注入。零相关命中时只保留知识索引与搜索命令。Context Manifest 记录每个区块的 tier、来源与字符数。关闭（默认）：恢复 v1.86 的批量注入，用于一键回滚；预算可用 ANVIL_MEMORY_L1_TOKEN_BUDGET、ANVIL_MEMORY_L2_MAX_ITEMS、ANVIL_MEMORY_L2_ITEM_TOKEN_BUDGET 调整。

#### `loop_carry_summary` — Loop 摘要接力（v1.87）

- **Config attr**: `LOOP_CARRY_SUMMARY`
- **Environment variable**: `ANVIL_LOOP_CARRY_SUMMARY` (default `'0'`)
- **Category**: context
- **Summary**: 跨 Cycle 只交接上一 Cycle 同一 Logical Step 的 ≤500 token 摘要与证据指针。
- **Description**: 开启：每个物理 Slice 仍使用独立的 Native Session，跨 Cycle 不共享完整会话；下一 Cycle 的冷 CIC 只注入上一 Cycle 同一 Logical Step 的摘要、上一 Slice/run 与证据指针，最多 500 token，避免每个 Cycle 重新冷启动，又避免整段会话平方增长。嵌套 Loop 按 canonical loop_item_id/cycle_id 解析，不会借用其它 Loop 的 Cycle。关闭（默认）：恢复 v1.86 的纯冷启动。预算可用 ANVIL_LOOP_CARRY_SUMMARY_MAX_TOKENS 调整。

#### `recitation` — 唤醒进度便签（v1.87）

- **Config attr**: `RECITATION_ENABLED`
- **Environment variable**: `ANVIL_RECITATION` (default `'0'`)
- **Category**: context
- **Summary**: 每次唤醒在上下文末尾注入 5 行进度便签（目标/已完成/下一步/阻塞/文件）。
- **Description**: 开启：冷唤醒与热唤醒增量末尾都会注入 5 行进度便签，内容由任务/工作流持久状态确定性重建，并写入 notes 存储（kind=recitation），因此轮换或换会话后仍可恢复，不必重新探索。便签不计入知识检索，不会重复注入。关闭（默认）：唤醒布局与 v1.86 一致，用于一键回滚；可用环境变量 ANVIL_RECITATION=1/0 设置默认值。

## Environment configuration

| Owner | Variables |
|---|---:|
| `context` | 37 |
| `execution` | 49 |
| `hitl` | 13 |
| `integrations` | 9 |
| `knowledge` | 37 |
| `observability` | 9 |
| `orchestration` | 24 |
| `planning` | 2 |
| `platform` | 26 |
| `roles` | 35 |
| `sandbox` | 12 |
| `scheduler` | 5 |
| `storage` | 19 |
| `workspaces` | 4 |

### context

| Env var | Config attr | Env default | Runtime flag |
|---|---|---|---|
| `ANVIL_AUX_FRESH_CONTEXT` | `AUX_FRESH_CONTEXT` | `'1'` | `aux_fresh_context` |
| `ANVIL_CIC_COLD_BUDGET_CHARS` | `CIC_COLD_BUDGET_CHARS` | `'32000'` | - |
| `ANVIL_CIC_RESET_RATIO` | `CIC_RESET_RATIO` | `'0.8'` | - |
| `ANVIL_CIC_THRESHOLD_TOKENS` | `CIC_THRESHOLD_TOKENS` | `'0'` | - |
| `ANVIL_CLAUDE_AUTO_COMPACT_WINDOW` | `CLAUDE_AUTO_COMPACT_WINDOW` | `'200000'` | - |
| `ANVIL_CLAUDE_DISABLE_1M_CONTEXT` | `CLAUDE_DISABLE_1M_CONTEXT` | `'1'` | - |
| `ANVIL_CONTEXT_ASSEMBLER_V2` | `CONTEXT_ASSEMBLER_V2` | `'1'` | - |
| `ANVIL_CONTEXT_HANDOFF_MAX_CHARS` | `CONTEXT_HANDOFF_MAX_CHARS` | `'2000'` | - |
| `ANVIL_CONTEXT_HANDOFF_MAX_ITEMS` | `CONTEXT_HANDOFF_MAX_ITEMS` | `'10'` | - |
| `ANVIL_CONTEXT_HARD_RESET_RATIO` | `CONTEXT_HARD_RESET_RATIO` | `'0.9'` | - |
| `ANVIL_CONTEXT_HINT_RATIO` | `CONTEXT_HINT_RATIO` | `'0.5'` | - |
| `ANVIL_CONTEXT_MANIFEST` | `CONTEXT_MANIFEST_ENABLED` | `'1'` | `context_manifest` |
| `ANVIL_CONTEXT_OUTPUT_RESERVE` | `CONTEXT_OUTPUT_RESERVE_TOKENS` | `'32000'` | - |
| `ANVIL_CONTEXT_PACKET_DEDUPE` | `CONTEXT_PACKET_DEDUPE` | `'1'` | - |
| `ANVIL_CONTEXT_PACKET_V18X` | `CONTEXT_PACKET_V18X` | `'0'` | - |
| `ANVIL_CONTEXT_RESET_MAX_RETRIES` | `CONTEXT_RESET_MAX_RETRIES` | `'3'` | - |
| `ANVIL_CONTEXT_RETURN_BACKOFF_SECONDS` | `CONTEXT_RETURN_BACKOFF_SECONDS` | `'30'` | - |
| `ANVIL_CONTEXT_RETURN_MAX_ATTEMPTS` | `CONTEXT_RETURN_MAX_ATTEMPTS` | `'5'` | - |
| `ANVIL_CONTEXT_RETURN_MAX_WAIT_SECONDS` | `CONTEXT_RETURN_MAX_WAIT_SECONDS` | `'900'` | - |
| `ANVIL_CONTEXT_ROTATION_MAX_CONSECUTIVE` | `CONTEXT_ROTATION_MAX_CONSECUTIVE` | `'5'` | - |
| `ANVIL_CONTEXT_WINDOW_FLOOR` | `CONTEXT_WINDOW_FLOOR` | `'0'` | - |
| `ANVIL_DEFAULT_CONTEXT_WINDOW` | `DEFAULT_CONTEXT_WINDOW` | `'200000'` | - |
| `ANVIL_DEFERRED_PROJECTION` | `DEFERRED_PROJECTION` | `'1'` | `deferred_projection` |
| `ANVIL_JIT_MEMORY_TIERS` | `JIT_MEMORY_TIERS` | `'0'` | `jit_memory_tiers` |
| `ANVIL_LOOP_CARRY_SUMMARY` | `LOOP_CARRY_SUMMARY` | `'0'` | `loop_carry_summary` |
| `ANVIL_LOOP_CARRY_SUMMARY_MAX_TOKENS` | `LOOP_CARRY_SUMMARY_MAX_TOKENS` | `'500'` | - |
| `ANVIL_MEMORY_L1_TOKEN_BUDGET` | `MEMORY_L1_TOKEN_BUDGET` | `'2000'` | - |
| `ANVIL_MEMORY_L2_ITEM_TOKEN_BUDGET` | `MEMORY_L2_ITEM_TOKEN_BUDGET` | `'300'` | - |
| `ANVIL_MEMORY_L2_MAX_ITEMS` | `MEMORY_L2_MAX_ITEMS` | `'3'` | - |
| `ANVIL_MEMORY_PRINCIPLES_MAX_CHARS` | `MEMORY_PRINCIPLES_MAX_CHARS` | `'2048'` | - |
| `ANVIL_MODEL_CONTEXT_WINDOWS` | `MODEL_CONTEXT_WINDOWS` | `'{}'` | - |
| `ANVIL_PAYLOAD_HARD_RESET_CHARS` | `PAYLOAD_HARD_RESET_CHARS` | `'24000000'` | - |
| `ANVIL_PAYLOAD_HINT_CHARS` | `PAYLOAD_HINT_CHARS` | `'8000000'` | - |
| `ANVIL_PROJECTION_STABLE_ONLY` | `PROJECTION_STABLE_ONLY` | `'0'` | `projection_stable_only` |
| `ANVIL_RECITATION` | `RECITATION_ENABLED` | `'0'` | `recitation` |
| `ANVIL_TASK_CONTEXT_BUDGET_TOKENS` | `TASK_CONTEXT_BUDGET_TOKENS` | `'200000'` | - |
| `ANVIL_WARM_DELTA_GENERIC` | `WARM_DELTA_GENERIC` | `'1'` | - |

### execution

| Env var | Config attr | Env default | Runtime flag |
|---|---|---|---|
| `ANVIL_AUTO_HEAL` | `AUTO_HEAL_ENABLED` | `'1'` | - |
| `ANVIL_AUTO_HEAL_DAILY_LIMIT` | `AUTO_HEAL_DAILY_LIMIT` | `'200'` | - |
| `ANVIL_AUTO_RECOVER` | `AUTO_RECOVER_ENABLED` | `'1'` | - |
| `ANVIL_AUTO_RECOVER_BACKOFF_SECONDS` | `AUTO_RECOVER_BACKOFF_SECONDS` | `'120'` | - |
| `ANVIL_AUTO_RECOVER_MAX_ATTEMPTS` | `AUTO_RECOVER_MAX_ATTEMPTS` | `'3'` | - |
| `ANVIL_AUTO_RECOVER_MAX_BACKOFF_SECONDS` | `AUTO_RECOVER_MAX_BACKOFF_SECONDS` | `'1800'` | - |
| `ANVIL_BACKGROUND_JOB_MAX_PENDING` | `BACKGROUND_JOB_MAX_PENDING` | `'64'` | - |
| `ANVIL_BACKGROUND_JOB_RETRY_DELAY_SECONDS` | `BACKGROUND_JOB_RETRY_DELAY_SECONDS` | `'1'` | - |
| `ANVIL_BACKGROUND_JOB_TIMEOUT_SECONDS` | `BACKGROUND_JOB_TIMEOUT_SECONDS` | `'120'` | - |
| `ANVIL_BACKGROUND_JOB_WORKERS` | `BACKGROUND_JOB_WORKERS` | `'2'` | - |
| `ANVIL_DIFF_CAP_LINES` | `DIFF_CAP_LINES` | `'400'` | - |
| `ANVIL_IDLE_RELEASE_MINUTES` | `ROLE_IDLE_RELEASE_MINUTES` | `'15'` | - |
| `ANVIL_LEASE_TTL` | `LEASE_TTL_SECONDS` | `str(RUN_TIMEOUT_SECONDS)` | - |
| `ANVIL_PERSISTENT_RUNTIME` | `PERSISTENT_RUNTIME` | `'auto'` | - |
| `ANVIL_PROVIDER_STEP_AUTO_RETRY` | `PROVIDER_STEP_AUTO_RETRY_ENABLED` | `'1'` | - |
| `ANVIL_PROVIDER_STEP_AUTO_RETRY_SECONDS` | `PROVIDER_STEP_AUTO_RETRY_SECONDS` | `'0'` | - |
| `ANVIL_RECONCILE_STALE_HOURS` | `RECONCILE_STALE_HOURS` | `'24'` | - |
| `ANVIL_RESET_SESSION_ON_FAILURE` | `RESET_SESSION_ON_FAILURE` | `'1'` | - |
| `ANVIL_RESUME_FALLBACK_MAX_ATTEMPTS` | `RESUME_FALLBACK_MAX_ATTEMPTS` | `'3'` | - |
| `ANVIL_RUN_AUTO_RECOVER` | `RUN_AUTO_RECOVER_ENABLED` | `'1'` | - |
| `ANVIL_RUN_AUTO_RECOVER_MAX_AGE_SECONDS` | `RUN_AUTO_RECOVER_MAX_AGE_SECONDS` | `'86400'` | - |
| `ANVIL_RUN_AUTO_RECOVER_MAX_ATTEMPTS` | `RUN_AUTO_RECOVER_MAX_ATTEMPTS` | `'3'` | - |
| `ANVIL_RUN_CAP_ENFORCE` | `RUN_CAP_ENFORCE` | `'1'` | - |
| `ANVIL_RUN_CHECKPOINT_RETENTION_DAYS` | `RUN_CHECKPOINT_RETENTION_DAYS` | `'30'` | - |
| `ANVIL_RUN_DEAD_GRACE_SECONDS` | `RUN_DEAD_GRACE_SECONDS` | `'60'` | - |
| `ANVIL_RUN_PHASE_STALL_SECONDS` | `RUN_PHASE_STALL_SECONDS` | `'60'` | - |
| `ANVIL_RUN_TIMEOUT` | `RUN_TIMEOUT_SECONDS` | `'600'` | - |
| `ANVIL_RUN_TOKEN_BUDGET` | `RUN_TOKEN_BUDGET` | `'0'` | - |
| `ANVIL_RUN_TOKEN_BUDGET_MODE` | `RUN_TOKEN_BUDGET_MODE` | `'shadow'` | - |
| `ANVIL_RUN_TOKEN_BUDGET_WARN_RATIO` | `RUN_TOKEN_BUDGET_WARN_RATIO` | `'0.8'` | - |
| `ANVIL_STEP_IDLE_NUDGE_SECONDS` | `STEP_IDLE_NUDGE_SECONDS` | `'120'` | - |
| `ANVIL_STEP_LESS_RESERVE_RUNTIME` | `STEP_LESS_RESERVE_RUNTIME` | `'1'` | - |
| `ANVIL_STEP_LESS_RESERVE_SYSTEM` | `STEP_LESS_RESERVE_SYSTEM` | `'1'` | - |
| `ANVIL_STEP_MAX_NUDGES` | `STEP_MAX_NUDGES` | `'3'` | - |
| `ANVIL_STEP_NUDGE_SECONDS` | `STEP_NUDGE_SECONDS` | `'600'` | - |
| `ANVIL_STEP_TOKEN_BUDGET` | `STEP_TOKEN_BUDGET` | `'0'` | - |
| `ANVIL_STEP_TOKEN_BUDGET_MODE` | `STEP_TOKEN_BUDGET_MODE` | `RUN_TOKEN_BUDGET_MODE` | - |
| `ANVIL_STEP_TOKEN_BUDGET_WARN_RATIO` | `STEP_TOKEN_BUDGET_WARN_RATIO` | `str(RUN_TOKEN_BUDGET_WARN_RATIO)` | - |
| `ANVIL_STEP_WAKE_BUDGET` | `STEP_WAKE_BUDGET` | `'6'` | - |
| `ANVIL_STEP_WAKE_BUDGET_ENFORCE` | `STEP_WAKE_BUDGET_ENFORCE` | `'1'` | - |
| `ANVIL_SUSPENDED_IDLE_MAX_SUSPENDS` | `SUSPENDED_IDLE_MAX_SUSPENDS` | `'3'` | - |
| `ANVIL_SUSPENDED_IDLE_RUN_TTL_SECONDS` | `SUSPENDED_IDLE_RUN_TTL_SECONDS` | `str(24 * 3600)` | - |
| `ANVIL_TASK_DELETE_CLEANUP_MAX_ATTEMPTS` | `TASK_DELETE_CLEANUP_MAX_ATTEMPTS` | `'3'` | - |
| `ANVIL_TASK_DURATION_CAP_SECONDS` | `TASK_DURATION_CAP_SECONDS` | `'0'` | - |
| `ANVIL_WORKFLOW_LOCK_PREPARE_OUTSIDE` | `WORKFLOW_LOCK_PREPARE_OUTSIDE` | `'1'` | - |
| `ANVIL_WORKFLOW_LOCK_SCOPE` | `WORKFLOW_LOCK_SCOPE` | `'task'` | - |
| `ANVIL_WORKFLOW_LOCK_TTL` | `WORKFLOW_LOCK_TTL_SECONDS` | `'120'` | - |
| `ANVIL_WORKFLOW_LOCK_WARN_MS` | `WORKFLOW_LOCK_WARN_MS` | `'0'` | - |
| `ANVIL_WORKSPACE_LEASE_WAIT` | `WORKSPACE_LEASE_WAIT_SECONDS` | `'600'` | - |

### hitl

| Env var | Config attr | Env default | Runtime flag |
|---|---|---|---|
| `ANVIL_CLARIFY_MAX_ROUNDS` | `CLARIFY_MAX_ROUNDS` | `'10'` | - |
| `ANVIL_CLARIFY_ORPHAN_RECOVERY` | `CLARIFY_ORPHAN_RECOVERY_ENABLED` | `'1'` | - |
| `ANVIL_CLARIFY_ORPHAN_SECONDS` | `CLARIFY_ORPHAN_SECONDS` | `'90'` | - |
| `ANVIL_CLARIFY_ROUNDS_ANY_MENTION` | `CLARIFY_ROUNDS_ANY_MENTION` | `'0'` | - |
| `ANVIL_HITL_REWORK_ESCALATE_AFTER` | `HITL_REWORK_ESCALATE_AFTER` | `'3'` | - |
| `ANVIL_HITL_SELF_HEAL_ENABLED` | `HITL_SELF_HEAL_ENABLED` | `'0'` | - |
| `ANVIL_HITL_SELF_HEAL_FAILURE_THRESHOLD` | `HITL_SELF_HEAL_FAILURE_THRESHOLD` | `'2'` | - |
| `ANVIL_HITL_SELF_HEAL_MAX_PER_TICK` | `HITL_SELF_HEAL_MAX_PER_TICK` | `'20'` | - |
| `ANVIL_HITL_SLA_ENABLED` | `HITL_SLA_ENABLED` | `'1'` | - |
| `ANVIL_INTERRUPT_POLICY_MENTION_ENFORCE` | `INTERRUPT_POLICY_MENTION_ENFORCE` | `'0'` | - |
| `ANVIL_INTERRUPT_POLICY_REPLAN_ENFORCE` | `INTERRUPT_POLICY_REPLAN_ENFORCE` | `'0'` | - |
| `ANVIL_INTERRUPT_POLICY_REVISION_ENFORCE` | `INTERRUPT_POLICY_REVISION_ENFORCE` | `'0'` | - |
| `ANVIL_INTERRUPT_POLICY_SLICE_DECISION_ENFORCE` | `INTERRUPT_POLICY_SLICE_DECISION_ENFORCE` | `'0'` | - |

### integrations

| Env var | Config attr | Env default | Runtime flag |
|---|---|---|---|
| `ANVIL_ISSUE_TRACKER_COMPACT_TIMEOUT` | `ISSUE_TRACKER_COMPACT_TIMEOUT_SECONDS` | `'60'` | - |
| `ANVIL_ISSUE_TRACKER_CONNECT_TIMEOUT` | `ISSUE_TRACKER_CONNECT_TIMEOUT_SECONDS` | `'5'` | - |
| `ANVIL_ISSUE_TRACKER_FIELD_MAX_CHARS` | `ISSUE_TRACKER_FIELD_MAX_CHARS` | `'512'` | - |
| `ANVIL_ISSUE_TRACKER_TEST_TIMEOUT` | `ISSUE_TRACKER_TEST_TIMEOUT_SECONDS` | `'10'` | - |
| `ANVIL_ISSUE_TRACKER_TIMEOUT` | `ISSUE_TRACKER_TIMEOUT_SECONDS` | `'30'` | - |
| `ANVIL_UTILITY_EFFORT` | `UTILITY_EFFORT` | `'low'` | - |
| `ANVIL_UTILITY_MAX_BUDGET_USD` | `UTILITY_MAX_BUDGET_USD` | `'0'` | - |
| `ANVIL_UTILITY_MODEL` | `UTILITY_MODEL` | `''` | - |
| `ANVIL_UTILITY_TIMEOUT` | `UTILITY_TIMEOUT_SECONDS` | `'120'` | - |

### knowledge

| Env var | Config attr | Env default | Runtime flag |
|---|---|---|---|
| `ANVIL_CHANNEL_KNOWLEDGE` | `CHANNEL_KNOWLEDGE_ENABLED` | `'0'` | `channel_knowledge` |
| `ANVIL_CHANNEL_KNOWLEDGE_CIC_CHARS` | `CHANNEL_KNOWLEDGE_CIC_CHARS` | `'1200'` | - |
| `ANVIL_CHANNEL_KNOWLEDGE_PLANNING_CHARS` | `CHANNEL_KNOWLEDGE_PLANNING_CHARS` | `'2200'` | - |
| `ANVIL_EXPERIENCE_CAPTURE` | `EXPERIENCE_CAPTURE_ENABLED` | `'1'` | `experience_capture` |
| `ANVIL_KNOWLEDGE_BINDING_GAP` | `KNOWLEDGE_BINDING_GAP` | `'0.15'` | - |
| `ANVIL_KNOWLEDGE_BINDING_HIGH` | `KNOWLEDGE_BINDING_HIGH` | `'0.62'` | - |
| `ANVIL_KNOWLEDGE_BINDING_MAX_REPOS` | `KNOWLEDGE_BINDING_MAX_REPOS` | `'3'` | - |
| `ANVIL_KNOWLEDGE_BINDING_MODE` | `KNOWLEDGE_BINDING_MODE` | `'auto'` | - |
| `ANVIL_KNOWLEDGE_BINDING_SUGGEST` | `KNOWLEDGE_BINDING_SUGGEST` | `'0.38'` | - |
| `ANVIL_KNOWLEDGE_CATALOG_MAX_REPOS` | `KNOWLEDGE_CATALOG_MAX_REPOS` | `'200'` | - |
| `ANVIL_KNOWLEDGE_CATALOG_TTL` | `KNOWLEDGE_CATALOG_TTL` | `'30'` | - |
| `ANVIL_KNOWLEDGE_CINDY_MODE` | `KNOWLEDGE_CINDY_MODE` | `'tagless'` | - |
| `ANVIL_KNOWLEDGE_HARVEST_REMINDER` | `KNOWLEDGE_HARVEST_REMINDER_ENABLED` | `'1'` | `knowledge_harvest_reminder` |
| `ANVIL_KNOWLEDGE_LLM_CLEANING` | `KNOWLEDGE_LLM_CLEANING_ENABLED` | `'0'` | `knowledge_llm_cleaning` |
| `ANVIL_KNOWLEDGE_MIN_SCORE` | `KNOWLEDGE_MIN_SCORE` | `'0.05'` | - |
| `ANVIL_KNOWLEDGE_REPOS` | `KNOWLEDGE_REPOS_ENABLED` | `'1'` | `knowledge_repos` |
| `ANVIL_KNOWLEDGE_REPOS_DIR` | `KNOWLEDGE_REPOS_DIR` | `str(DATA_DIR / 'knowledge-repos')` | - |
| `ANVIL_KNOWLEDGE_REPO_CREATE_MODE` | `KNOWLEDGE_REPO_CREATE_MODE` | `'auto'` | - |
| `ANVIL_KNOWLEDGE_REPO_CREATE_THRESHOLD` | `KNOWLEDGE_REPO_CREATE_THRESHOLD` | `'0.5'` | - |
| `ANVIL_KNOWLEDGE_TASKLESS_SCOPE` | `KNOWLEDGE_TASKLESS_SCOPE` | `'all'` | - |
| `ANVIL_LESSON_CONSOLIDATION_AMBIGUOUS_SCORE` | `LESSON_CONSOLIDATION_AMBIGUOUS_SCORE` | `'0.60'` | - |
| `ANVIL_LESSON_CONSOLIDATION_AUTO_APPROVE` | `LESSON_CONSOLIDATION_AUTO_APPROVE` | `'1'` | - |
| `ANVIL_LESSON_CONSOLIDATION_AUTO_MERGE_SCORE` | `LESSON_CONSOLIDATION_AUTO_MERGE_SCORE` | `'0.85'` | - |
| `ANVIL_LESSON_CONSOLIDATION_CANDIDATE_LIMIT` | `LESSON_CONSOLIDATION_CANDIDATE_LIMIT` | `'100'` | - |
| `ANVIL_LESSON_CONSOLIDATION_CROSS_REPO_LIMIT` | `LESSON_CONSOLIDATION_CROSS_REPO_LIMIT` | `'20'` | - |
| `ANVIL_LESSON_CONSOLIDATION_ENFORCE` | `LESSON_CONSOLIDATION_ENFORCE` | `'1' if LESSON_CONSOLIDATION_MODE == 'enforce' else '0'` | `lesson_consolidation_enforce` |
| `ANVIL_LESSON_CONSOLIDATION_MODE` | `LESSON_CONSOLIDATION_MODE` | `'shadow'` | - |
| `ANVIL_LESSON_CONSOLIDATION_POOL_INTERVAL_SECONDS` | `LESSON_CONSOLIDATION_POOL_INTERVAL_SECONDS` | `'3600'` | - |
| `ANVIL_LESSON_CONSOLIDATION_POOL_LIMIT` | `LESSON_CONSOLIDATION_POOL_LIMIT` | `'200'` | - |
| `ANVIL_LESSON_CONSOLIDATION_REVERT_WINDOW_SECONDS` | `LESSON_CONSOLIDATION_REVERT_WINDOW_SECONDS` | `'604800'` | - |
| `ANVIL_LESSON_RETRIEVAL_BUDGET_CHARS` | `LESSON_RETRIEVAL_BUDGET_CHARS` | `'1500'` | - |
| `ANVIL_LESSON_RETRIEVAL_EVENT_RETENTION_DAYS` | `LESSON_RETRIEVAL_EVENT_RETENTION_DAYS` | `'30'` | - |
| `ANVIL_LESSON_RETRIEVAL_LIMIT` | `LESSON_RETRIEVAL_LIMIT` | `'4'` | - |
| `ANVIL_LESSON_RETRIEVAL_MIN_SCORE` | `LESSON_RETRIEVAL_MIN_SCORE` | `'0.5'` | - |
| `ANVIL_LESSON_RETRIEVAL_MODE` | `LESSON_RETRIEVAL_MODE` | `'shadow'` | - |
| `ANVIL_SHARED_LESSON_SOFT_CAP` | `SHARED_LESSON_SOFT_CAP` | `'80'` | - |
| `ANVIL_TASK_KNOWLEDGE` | `TASK_KNOWLEDGE_ENABLED` | `'1'` | `task_knowledge` |

### observability

| Env var | Config attr | Env default | Runtime flag |
|---|---|---|---|
| `ANVIL_LOGICAL_STEP_TOKEN_BUDGET` | `LOGICAL_STEP_TOKEN_BUDGET` | `'0'` | - |
| `ANVIL_LOG_BACKUPS` | `LOG_BACKUPS` | `'10'` | - |
| `ANVIL_LOG_DIR` | `LOG_DIR` | `str(_default_log_dir())` | - |
| `ANVIL_LOG_LEVEL` | `LOG_LEVEL` | `'INFO'` | - |
| `ANVIL_LOG_MAX_BYTES` | `LOG_MAX_BYTES` | `str(20 * 1024 * 1024)` | - |
| `ANVIL_SLOW_SQL_MS` | `SLOW_SQL_MS` | `'0'` | - |
| `ANVIL_SSE_EVENT_DRIVEN` | `SSE_EVENT_DRIVEN` | `'1'` | `sse_event_driven` |
| `ANVIL_SSE_QUEUE_MAX` | `SSE_QUEUE_MAX_SIZE` | `'256'` | - |
| `ANVIL_SSE_TICK_FALLBACK` | `SSE_TICK_FALLBACK_SECONDS` | `'30'` | - |

### orchestration

| Env var | Config attr | Env default | Runtime flag |
|---|---|---|---|
| `ANVIL_DAEMON_ROLE_TABLE_MAX` | `DAEMON_ROLE_TABLE_MAX` | `'256'` | - |
| `ANVIL_DELEGATION_WAIT_SECONDS` | `DELEGATION_WAIT_SECONDS` | `'21600'` | - |
| `ANVIL_DELIVERY_QUEUE_AGING_SECONDS` | `DELIVERY_QUEUE_AGING_SECONDS` | `'120'` | - |
| `ANVIL_DELIVERY_QUEUE_AGING_STEP` | `DELIVERY_QUEUE_AGING_STEP` | `'10'` | - |
| `ANVIL_DELIVERY_QUEUE_MAX_DEPTH` | `DELIVERY_QUEUE_MAX_DEPTH` | `'100'` | - |
| `ANVIL_DELIVERY_RETRY_BACKOFF_SECONDS` | `DELIVERY_RETRY_BACKOFF_SECONDS` | `'30'` | - |
| `ANVIL_DELIVERY_RETRY_MAX_ATTEMPTS` | `DELIVERY_RETRY_MAX_ATTEMPTS` | `'3'` | - |
| `ANVIL_DELIVERY_RETRY_MAX_BACKOFF_SECONDS` | `DELIVERY_RETRY_MAX_BACKOFF_SECONDS` | `'600'` | - |
| `ANVIL_DISPATCH_AUTO_FROM_MENTION` | `DISPATCH_AUTO_FROM_MENTION` | `'0'` | `dispatch_auto_from_mention` |
| `ANVIL_DISPATCH_CIRCUIT_BREAKER` | `DISPATCH_CIRCUIT_BREAKER` | `'0'` | `dispatch_circuit_breaker` |
| `ANVIL_DISPATCH_MAX_DEPTH` | `DISPATCH_MAX_DEPTH` | `'2'` | - |
| `ANVIL_DISPATCH_QUOTA_COOLDOWN_SECONDS` | `DISPATCH_QUOTA_COOLDOWN_SECONDS` | `'1800'` | - |
| `ANVIL_DISPATCH_RETURN_MAX_ATTEMPTS` | `DISPATCH_RETURN_MAX_ATTEMPTS` | `'5'` | - |
| `ANVIL_DISPATCH_RETURN_WAIT_SECONDS` | `DISPATCH_RETURN_WAIT_SECONDS` | `'900'` | - |
| `ANVIL_DISPATCH_TRANSIENT_BACKOFF_SECONDS` | `DISPATCH_TRANSIENT_BACKOFF_SECONDS` | `'120,300,600,1800'` | - |
| `ANVIL_DISPATCH_TRANSIENT_CIRCUIT_THRESHOLD` | `DISPATCH_TRANSIENT_CIRCUIT_THRESHOLD` | `'3'` | - |
| `ANVIL_MENTION_DELIVERY_BACKOFF` | `MENTION_DELIVERY_BACKOFF` | `'30,120,600'` | - |
| `ANVIL_MENTION_DELIVERY_BATCH` | `MENTION_DELIVERY_BATCH` | `'50'` | - |
| `ANVIL_MENTION_DELIVERY_DEFER_SECONDS` | `MENTION_DELIVERY_DEFER_SECONDS` | `'300'` | - |
| `ANVIL_MENTION_DELIVERY_MAX_ATTEMPTS` | `MENTION_DELIVERY_MAX_ATTEMPTS` | `'3'` | - |
| `ANVIL_ORCHESTRATOR_MAX_RUN_LOCKS` | `ORCHESTRATOR_MAX_RUN_LOCKS` | `'2048'` | - |
| `ANVIL_STARVATION_ALERT_SECONDS` | `STARVATION_ALERT_SECONDS` | `'120'` | - |
| `ANVIL_WAKE_REQUEST_LEASE_SECONDS` | `WAKE_REQUEST_LEASE_SECONDS` | `'120'` | - |
| `ANVIL_WAKE_REQUEST_MAX_ATTEMPTS` | `WAKE_REQUEST_MAX_ATTEMPTS` | `'24'` | - |

### planning

| Env var | Config attr | Env default | Runtime flag |
|---|---|---|---|
| `ANVIL_CINDY_CLARIFICATION` | `CINDY_CLARIFICATION_ENABLED` | `'1'` | `cindy_clarification` |
| `ANVIL_PLANNING_V2` | `PLANNING_V2` | `'1'` | `planning_v2` |

### platform

| Env var | Config attr | Env default | Runtime flag |
|---|---|---|---|
| `ANVIL_ACCEPTANCE_STEP` | `ACCEPTANCE_STEP_ENABLED` | `'0'` | `acceptance_step` |
| `ANVIL_AGENTS_DIR` | `AGENTS_DIR` | `str(DATA_DIR / 'agents')` | - |
| `ANVIL_AGENT_ROLE_EXPAND_DAILY` | `AGENT_ROLE_EXPAND_DAILY` | `'3'` | - |
| `ANVIL_AUTH_TOKEN` | `AUTH_TOKEN` | `''` | - |
| `ANVIL_AUTH_TOKEN_FILE` | `AUTH_TOKEN_FILE, resolve_auth_token()` | `str(DATA_DIR / 'auth-token')` | - |
| `ANVIL_AUTO_DISPATCH` | `AUTO_DISPATCH` | `'0'` | - |
| `ANVIL_CHANNELS_DIR` | `CHANNELS_DIR` | `str(DATA_DIR / 'channels')` | - |
| `ANVIL_CLEANER` | `CLEANER_ENABLED` | `'1'` | - |
| `ANVIL_CLEANER_MAX_BYTES` | `CLEANER_MAX_BYTES` | `'12000'` | - |
| `ANVIL_DATA_DIR` | `DATA_DIR` | `str(ROOT_DIR.parent / 'data')` | - |
| `ANVIL_DEFAULT_PERMISSION_MODE` | `DEFAULT_PERMISSION_MODE` | `'bypassPermissions'` | - |
| `ANVIL_DEFAULT_RUNTIME` | `DEFAULT_RUNTIME` | `'claude-code'` | - |
| `ANVIL_GRAPH_DB_PATH` | `GRAPH_DB_PATH` | `str(DATA_DIR / 'anvil-graph.db')` | - |
| `ANVIL_HOST` | `HOST` | `'127.0.0.1'` | - |
| `ANVIL_MAX_REWORK_CEILING` | `MAX_REWORK_CEILING` | `'0'` | - |
| `ANVIL_MAX_ROLES` | `MAX_ROLES` | `'20'` | - |
| `ANVIL_ONBOARDING` | `onboarding_enabled()` | `'1'` | - |
| `ANVIL_PORT` | `PORT` | `'7317'` | - |
| `ANVIL_REPOS_DIR` | `REPOS_DIR` | `str(DATA_DIR / 'repos')` | - |
| `ANVIL_RESTART_RECOVERY_RECURRING` | `RESTART_RECOVERY_RECURRING` | `'1'` | `restart_recovery_recurring` |
| `ANVIL_REVISION_DRAFT_TTL_HOURS` | `REVISION_DRAFT_TTL_HOURS` | `'168'` | - |
| `ANVIL_STRICT_STATE_CAS` | `STRICT_STATE_CAS` | `'1'` | `strict_state_cas` |
| `ANVIL_TECHNICAL_FAILURE_FRESH_CONTEXT` | `TECHNICAL_FAILURE_FRESH_CONTEXT` | `'1'` | - |
| `ANVIL_TEST_AUTH` | `test_auth_enabled()` | `'0'` | - |
| `ANVIL_USER_RUNTIMES_DIR` | `USER_RUNTIMES_DIR` | `str(_default_user_runtimes_dir())` | - |
| `ANVIL_WSL_DISTRO` | `SANDBOX_WSL_DISTRO` | `''` | - |

### roles

| Env var | Config attr | Env default | Runtime flag |
|---|---|---|---|
| `ANVIL_DAILY_REVIEW` | `DAILY_REVIEW_ENABLED` | `'1'` | `daily_review` |
| `ANVIL_DAILY_REVIEW_ACTIVITY_GATE` | `DAILY_REVIEW_ACTIVITY_GATE` | `'1'` | `daily_review_activity_gate` |
| `ANVIL_DAILY_REVIEW_ACTIVITY_LOOKBACK_HOURS` | `DAILY_REVIEW_ACTIVITY_LOOKBACK_HOURS` | `'24'` | - |
| `ANVIL_ROLE_EVALUATION` | `ROLE_EVALUATION_ENABLED` | `'0'` | - |
| `ANVIL_ROLE_EVALUATION_HUMAN` | `ROLE_EVALUATION_HUMAN` | `'0'` | `role_evaluation_human` |
| `ANVIL_ROLE_EVALUATION_RSI_EVIDENCE` | `ROLE_EVALUATION_RSI_EVIDENCE` | `'0'` | `role_evaluation_rsi_evidence` |
| `ANVIL_ROLE_EVALUATION_UI` | `ROLE_EVALUATION_UI` | `'0'` | `role_evaluation_ui` |
| `ANVIL_ROLE_EVAL_DIR` | `ROLE_EVAL_DIR` | `str(DATA_DIR / 'eval')` | - |
| `ANVIL_ROLE_IMPORTS_DIR` | `ROLE_IMPORTS_DIR` | `str(DATA_DIR / 'imports')` | - |
| `ANVIL_ROLE_LOG_RETENTION_DAYS` | `ROLE_LOG_RETENTION_DAYS` | `'30'` | - |
| `ANVIL_ROLE_MAX_CONSECUTIVE_TURNS` | `ROLE_MAX_CONSECUTIVE_TURNS` | `'100'` | - |
| `ANVIL_ROLE_RSI` | `ROLE_RSI_ENABLED` | `'0'` | `role_rsi` |
| `ANVIL_ROLE_RSI_AUTONOMOUS_KNOWLEDGE` | `ROLE_RSI_AUTONOMOUS_KNOWLEDGE` | `'0'` | `role_rsi_autonomous_knowledge` |
| `ANVIL_ROLE_RSI_AUTO_ROLLBACK` | `ROLE_RSI_AUTO_ROLLBACK` | `'1'` | `role_rsi_auto_rollback` |
| `ANVIL_ROLE_RSI_COMPLETION_P95_TARGET_MS` | `ROLE_RSI_COMPLETION_P95_TARGET_MS` | `'50'` | - |
| `ANVIL_ROLE_RSI_EVALUATION` | `ROLE_RSI_EVALUATION` | `'0'` | `role_rsi_evaluation` |
| `ANVIL_ROLE_RSI_EVAL_AUTO` | `ROLE_RSI_EVAL_AUTO` | `'1'` | - |
| `ANVIL_ROLE_RSI_EVAL_BASELINE_CACHE` | `ROLE_RSI_EVAL_BASELINE_CACHE` | `'1'` | `role_rsi_eval_baseline_cache` |
| `ANVIL_ROLE_RSI_EVAL_SUITE` | `ROLE_RSI_EVAL_SUITE` | `'default'` | - |
| `ANVIL_ROLE_RSI_LOCK_STRATEGY` | `ROLE_RSI_LOCK_STRATEGY` | `'0'` | `role_rsi_lock_strategy` |
| `ANVIL_ROLE_RSI_MAX_GLOBAL_ACTIVE_RUNS` | `ROLE_RSI_MAX_GLOBAL_ACTIVE_RUNS` | `'2'` | - |
| `ANVIL_ROLE_RSI_REFLECTION` | `ROLE_RSI_REFLECTION` | `'1'` | `role_rsi_reflection` |
| `ANVIL_ROLE_RSI_REPLAY_L2` | `ROLE_RSI_REPLAY_L2` | `'0'` | `role_rsi_replay_l2` |
| `ANVIL_ROLE_RSI_RUBRIC_JUDGE` | `ROLE_RSI_RUBRIC_JUDGE` | `'0'` | `role_rsi_rubric_judge` |
| `ANVIL_ROLE_RSI_STRATEGY_PUBLISHING` | `ROLE_RSI_STRATEGY_PUBLISHING` | `'0'` | `role_rsi_strategy_publishing` |
| `ANVIL_ROLE_RSS_BUDGET_MIB` | `ROLE_RSS_BUDGET_MIB` | `'1536'` | - |
| `ANVIL_ROLE_RSS_SAMPLE_INTERVAL_SECONDS` | `ROLE_RSS_SAMPLE_INTERVAL_SECONDS` | `'5'` | - |
| `ANVIL_ROLE_RUN_HOME_RETENTION_HOURS` | `ROLE_RUN_HOME_RETENTION_HOURS` | `'24'` | - |
| `ANVIL_ROLE_SNAPSHOT_GC_RETENTION_DAYS` | `ROLE_SNAPSHOT_GC_RETENTION_DAYS` | `'30'` | - |
| `ANVIL_ROLE_SNAPSHOT_KNOWLEDGE_MAX_ROWS` | `ROLE_SNAPSHOT_KNOWLEDGE_MAX_ROWS` | `'5000'` | - |
| `ANVIL_ROLE_SNAPSHOT_PINNING` | `ROLE_SNAPSHOT_PINNING_ENABLED` | `'0'` | - |
| `ANVIL_ROLE_TOKEN_DAYS` | `ROLE_SESSION_TOKEN_DAYS` | `'30'` | - |
| `ANVIL_RUNTIME_PROPOSALS` | `RUNTIME_PROPOSALS_ENABLED` | `'1'` | `runtime_proposals` |
| `ANVIL_RUNTIME_PROPOSALS_DIR` | `RUNTIME_PROPOSALS_DIR` | `str(DATA_DIR / 'runtime-proposals')` | - |
| `ANVIL_RUNTIME_PROPOSAL_DETECTOR` | `RUNTIME_PROPOSAL_DETECTOR` | `'0'` | `runtime_proposal_detector` |

### sandbox

| Env var | Config attr | Env default | Runtime flag |
|---|---|---|---|
| `ANVIL_SANDBOX` | `SANDBOX_MODE` | `'enforce'` | - |
| `ANVIL_SANDBOX_ENABLED` | `SANDBOX_ENABLED` | `'1'` | `sandbox` |
| `ANVIL_SANDBOX_IMAGE` | `SANDBOX_IMAGE` | `'anvil-toolchain:1.81.0'` | - |
| `ANVIL_SANDBOX_INSTANCE_RETENTION_DAYS` | `SANDBOX_INSTANCE_RETENTION_DAYS` | `'7'` | - |
| `ANVIL_SANDBOX_JOB_POLL_SECONDS` | `SANDBOX_JOB_POLL_SECONDS` | `'2'` | - |
| `ANVIL_SANDBOX_JOB_RETENTION_DAYS` | `SANDBOX_JOB_RETENTION_DAYS` | `'180'` | - |
| `ANVIL_SANDBOX_SAMPLE_INTERVAL_SECONDS` | `SANDBOX_SAMPLE_INTERVAL_SECONDS` | `'20'` | - |
| `ANVIL_SANDBOX_STANDARD_DISK_MIB` | `SANDBOX_STANDARD_DISK_MIB` | `'20480'` | - |
| `ANVIL_SANDBOX_STANDARD_PIDS` | `SANDBOX_STANDARD_PIDS` | `'256'` | - |
| `ANVIL_SANDBOX_STANDARD_RSS_MIB` | `SANDBOX_STANDARD_RSS_MIB` | `'4096'` | - |
| `ANVIL_SANDBOX_STANDARD_TIMEOUT` | `SANDBOX_STANDARD_TIMEOUT` | `'3600'` | - |
| `ANVIL_SANDBOX_STRIP_ENV` | `SANDBOX_STRIP_ENV` | `''` | - |

### scheduler

| Env var | Config attr | Env default | Runtime flag |
|---|---|---|---|
| `ANVIL_SCHEDULER_INTERVAL` | `SCHEDULER_INTERVAL` | `'5.0'` | - |
| `ANVIL_SCHEDULER_PHASE_WARN_MS` | `SCHEDULER_PHASE_WARN_MS` | `'500'` | - |
| `ANVIL_SCHEDULER_RECONCILE_AUTO_REPAIR` | `SCHEDULER_RECONCILE_AUTO_REPAIR` | `'0'` | - |
| `ANVIL_SCHEDULER_SLOW_PHASE_INTERVAL` | `SCHEDULER_SLOW_PHASE_INTERVAL` | `'15.0'` | - |
| `ANVIL_SCHEDULER_TICK_WARN_MS` | `SCHEDULER_TICK_WARN_MS` | `'0'` | - |

### storage

| Env var | Config attr | Env default | Runtime flag |
|---|---|---|---|
| `ANVIL_BACKUP` | `BACKUP_ENABLED` | `'1'` | - |
| `ANVIL_BACKUP_CHECK_SECONDS` | `BACKUP_CHECK_SECONDS` | `'3600'` | - |
| `ANVIL_BACKUP_KEEP_DAYS` | `BACKUP_KEEP_DAYS` | `'7'` | - |
| `ANVIL_DB_POOL` | `DB_POOL_ENABLED` | `'1'` | `db_pool` |
| `ANVIL_DB_POOL_SIZE` | `DB_POOL_SIZE` | `_DEFAULT_DB_POOL_SIZE` | - |
| `ANVIL_DB_POOL_TIMEOUT_SECONDS` | `DB_POOL_TIMEOUT_SECONDS` | `'2'` | - |
| `ANVIL_HISTORY_AUDIT_RETENTION_DAYS` | `HISTORY_AUDIT_RETENTION_DAYS` | `'180'` | - |
| `ANVIL_HISTORY_BACKGROUND_JOB_RETENTION_DAYS` | `HISTORY_BACKGROUND_JOB_RETENTION_DAYS` | `'30'` | - |
| `ANVIL_HISTORY_DELIVERY_RETENTION_DAYS` | `HISTORY_DELIVERY_RETENTION_DAYS` | `'30'` | - |
| `ANVIL_HISTORY_EVENT_RETENTION_DAYS` | `HISTORY_EVENT_RETENTION_DAYS` | `'90'` | - |
| `ANVIL_HISTORY_LEASE_RETENTION_DAYS` | `HISTORY_LEASE_RETENTION_DAYS` | `'30'` | - |
| `ANVIL_HISTORY_RETENTION` | `HISTORY_RETENTION_ENABLED` | `'1'` | `history_retention` |
| `ANVIL_HISTORY_RETENTION_ANALYZE` | `HISTORY_RETENTION_ANALYZE_ENABLED` | `'1'` | `history_retention_analyze` |
| `ANVIL_HISTORY_RETENTION_INTERVAL_SECONDS` | `HISTORY_RETENTION_INTERVAL_SECONDS` | `'3600'` | - |
| `ANVIL_HISTORY_RETENTION_VACUUM` | `HISTORY_RETENTION_VACUUM_ENABLED` | `'1'` | `history_retention_vacuum` |
| `ANVIL_SQLITE_CACHE_SIZE` | `SQLITE_CACHE_SIZE` | `'-2000'` | - |
| `ANVIL_SQLITE_MMAP_SIZE` | `SQLITE_MMAP_SIZE` | `'0'` | - |
| `ANVIL_SQLITE_PATH` | `SQLITE_PATH` | `str(DATA_DIR / 'anvil.db')` | - |
| `ANVIL_SQLITE_SYNC` | `SQLITE_SYNC` | `'NORMAL'` | - |

### workspaces

| Env var | Config attr | Env default | Runtime flag |
|---|---|---|---|
| `ANVIL_TASK_WORKSPACE` | `TASK_WORKSPACE_ENABLED` | `'1'` | `task_workspace` |
| `ANVIL_TASK_WORKSPACES_DIR` | `TASK_WORKSPACES_DIR, task_workspaces_root()` | `str(DATA_DIR / 'task-workspaces')` | - |
| `ANVIL_TASK_WORKSPACE_CLEANUP` | `TASK_WORKSPACE_CLEANUP_ENABLED` | `'1'` | `task_workspace_cleanup` |
| `ANVIL_TASK_WORKSPACE_RETENTION_DAYS` | `TASK_WORKSPACE_RETENTION_DAYS` | `'30'` | - |

## Generated build checks

```bash
cd dev
.venv/bin/python scripts/gen_config_docs.py --check
.venv/bin/python scripts/gen_module_docs.py --check
.venv/bin/python scripts/gen_api_docs.py --check
```
