<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: dev/backend/anvil/config_registry.py -->
<!-- Regenerate: python dev/scripts/gen_config_docs.py -->

# CONFIG — Anvil 配置与功能开关参考

本文件由 typed 配置注册表 `dev/backend/anvil/config_registry.py` 生成。所有 `ANVIL_*` 环境变量与功能开关必须在此登记；启动时未知/已移除/格式错误的键会失败关闭。

取值优先级：显式环境变量 > profile 覆盖 > registry 默认值。

## Profiles / 配置档

通过 `ANVIL_PROFILE` 选择配置档（默认 `interactive`）：

| Profile | 说明 | 覆盖项数 |
|---|---|---|
| `interactive` | 本地交互默认档：保守、可回滚，与历史默认值一致。 | 0 |
| `autonomous` | 无人值守执行档：自动派发/恢复/自愈、上下文 v1.8x/分层记忆/摘要接力、经验 relevance 检索与自动整合、预算 enforce。 | 18 |
| `ci` | CI/测试档：关闭沙箱、备份、历史清理、自动派发/自愈/每日复盘与评估 UI，使用确定性短调度间隔与 WARNING 日志。 | 18 |

各配置档覆盖项：

| Profile | 环境变量 | 原始值 | 说明 |
|---|---|---|---|
| `interactive` | — | — | 使用 registry 默认值 |
| `autonomous` | `ANVIL_AUTO_DISPATCH` | `1` | 自动派发（默认关）：todo 任务是否由调度器自动 wake 第一个角色。关闭时派发完全由「指派并执行」手动决定。 |
| `autonomous` | `ANVIL_AUTO_HEAL` | `1` | A3/A5 automatic repair pass: stale provider escalation cards and bounded step-less run cleanup. Daily cap covers all auto-heal actions combined. |
| `autonomous` | `ANVIL_AUTO_RECOVER` | `1` | 自动可靠性恢复：进程崩溃/超时/上下文溢出/步骤停滞等技术性失败，先按指数退避自动 重排队重试，不 @human（人类可能不在场）；超过预算才判失败并留非阻塞通知。 人工确认点（评审/gate/审批）不受影响，仍走 HITL。 |
| `autonomous` | `ANVIL_RUN_AUTO_RECOVER` | `1` | 非 workflow 的普通任务/回复/派遣 run 失败后的自动恢复。 |
| `autonomous` | `ANVIL_HITL_SELF_HEAL_ENABLED` | `1` | H7: 平台状态自愈。默认关闭；开启后 scheduler tick 自动修复安全类缺陷 （孤儿 run / 非 running 步骤的过期 lease / step-run 脱钩 / 过期 token）， 风险类只生成 l3_ops 运维待办，不自动推进等待人工的状态。 |
| `autonomous` | `ANVIL_CLARIFY_ORPHAN_RECOVERY` | `1` | 孤立 suspended/idle 的 clarify run（进程已退出但任务仍 in_progress）自动恢复。 |
| `autonomous` | `ANVIL_DAILY_REVIEW` | `1` | v1.87 #365 每日复盘活动门控。整体开关关闭后不再自动创建复盘 reminder； 活动门控关闭后恢复「每天固定触发」的旧行为。lookback 内没有任何 Run/活动/笔记时，自动复盘 reminder 只推进 next_fire_at，不创建 Run。 |
| `autonomous` | `ANVIL_JIT_MEMORY_TIERS` | `1` | #374：JIT 知识检索 + L0–L3 记忆分层。开启后 notes/lessons/channel/task/topic 的批量注入改为分层预算：L0 常驻合同、L1 每次唤醒工作集 ≤2K token、L2 每个 来源 top-3 条 ×300 token 并带路径/命令指针、L3 归档只给指针；零相关命中时 只保留知识索引与检索命令。默认关闭（保守上线），关闭即恢复 v1.86 的批量注入。 |
| `autonomous` | `ANVIL_LOOP_CARRY_SUMMARY` | `1` | #378：Loop 摘要接力。每个物理 Slice 仍使用独立的 Native Session（跨 Cycle 不共享 完整会话）；开启后，下一 Cycle 的冷 CIC 只注入上一 Cycle **同一 Logical Step** 的 摘要与证据指针（≤500 token），避免每个 Cycle 重新冷启动，又避免整段会话平方增长。 默认关闭（保守上线），关闭即恢复 v1.86 的纯冷启动行为。 |
| `autonomous` | `ANVIL_RECITATION` | `1` | #377：每次唤醒在上下文末尾注入 5 行进度便签（目标/已完成/下一步/阻塞/文件）， 并从任务状态重建后写入 notes 存储，使轮换/换会话后仍可恢复。默认关闭（先 shadow）；设 ANVIL_RECITATION=1 开启，设为 0 即回退到 v1.86 的唤醒布局。 |
| `autonomous` | `ANVIL_PROJECTION_STABLE_ONLY` | `1` | #363：工作区指令文件只写 L0 稳定前缀（系统提示/职责/instruction/workflow/原则）， 易变的任务/频道/主题知识、笔记、经验与任务正文改由 Context Packet 与唤醒增量投递， 保证 prompt cache 前缀在会话内字节稳定。默认关闭（保守上线），关闭即恢复旧投影。 |
| `autonomous` | `ANVIL_LESSON_RETRIEVAL_MODE` | `relevance` | 共享经验检索模式：legacy（旧选法）\| shadow（注入旧结果、记录新候选）\| relevance（注入新结果）。 v1.88.0 起默认 relevance（作用域与质量门修复后默认开启）；设为 shadow/legacy 可回滚。 |
| `autonomous` | `ANVIL_LESSON_CONSOLIDATION_MODE` | `enforce` | 共享经验整合（#322 L2）：shadow 只做决策与审计，enforce 才会由薄 apply 写库。 v1.88.0 起默认 enforce（作用域与质量门修复后默认开启）；回滚方式：环境变量 ANVIL_LESSON_CONSOLIDATION_MODE=shadow + 重启。 不登记到 services.features.FLAGS：该表只接受布尔开关，而这里是 shadow\|enforce 字符串模式，布尔转换会把模式误写成 True/False。 |
| `autonomous` | `ANVIL_LESSON_CONSOLIDATION_ENFORCE` | `1` | 工具页「功能开关」的动态布尔镜像：默认跟随上面的环境变量模式（v1.88.0 默认 enforce）；开关切换时 features 会同步回 LESSON_CONSOLIDATION_MODE，避免两个来源分叉。 |
| `autonomous` | `ANVIL_RUN_TOKEN_BUDGET_MODE` | `enforce` | shadow（默认）：只写 warning/exceeded 审计；enforce：失败 Run、跳过自动恢复并 创建 l3_ops HumanTodo，由人决定提高预算或拆分 Slice。 |
| `autonomous` | `ANVIL_STEP_TOKEN_BUDGET_MODE` | `enforce` | step token budget mode |
| `autonomous` | `ANVIL_RUNTIME_PROPOSAL_DETECTOR` | `1` | runtime proposal detector |
| `autonomous` | `ANVIL_DISPATCH_AUTO_FROM_MENTION` | `1` | dispatch auto from mention |
| `ci` | `ANVIL_SANDBOX` | `host-unsafe` | ---- v1.60 执行沙箱 --------------------------------------------------------- enforce：按平台首选后端（macOS Seatbelt / Windows 命名 Job）；host-unsafe：显式关闭沙箱。 |
| `ci` | `ANVIL_SANDBOX_ENABLED` | `0` | sandbox enabled |
| `ci` | `ANVIL_BACKUP` | `0` | 数据库日常备份：启动/调度器每天做一次 SQLite 在线备份，保留最近 N 天。 |
| `ci` | `ANVIL_HISTORY_RETENTION` | `0` | history retention enabled |
| `ci` | `ANVIL_HISTORY_RETENTION_VACUUM` | `0` | 清理后执行 SQLite 空间整理（VACUUM / incremental_vacuum）与 PRAGMA optimize。 |
| `ci` | `ANVIL_HISTORY_RETENTION_ANALYZE` | `0` | history retention analyze enabled |
| `ci` | `ANVIL_DAILY_REVIEW` | `0` | v1.87 #365 每日复盘活动门控。整体开关关闭后不再自动创建复盘 reminder； 活动门控关闭后恢复「每天固定触发」的旧行为。lookback 内没有任何 Run/活动/笔记时，自动复盘 reminder 只推进 next_fire_at，不创建 Run。 |
| `ci` | `ANVIL_AUTO_HEAL` | `0` | A3/A5 automatic repair pass: stale provider escalation cards and bounded step-less run cleanup. Daily cap covers all auto-heal actions combined. |
| `ci` | `ANVIL_AUTO_DISPATCH` | `0` | 自动派发（默认关）：todo 任务是否由调度器自动 wake 第一个角色。关闭时派发完全由「指派并执行」手动决定。 |
| `ci` | `ANVIL_KNOWLEDGE_BINDING_MODE` | `off` | knowledge binding mode |
| `ci` | `ANVIL_ROLE_EVALUATION` | `0` | v1.85 ticket 03: shadow role execution evaluation (compute + persist). Default off; opening it never changes task status or review behavior. |
| `ci` | `ANVIL_ROLE_EVALUATION_UI` | `0` | v1.85 ticket 06/07: read-only role execution evaluation UI (task-detail card and role-page aggregate). Independent of ROLE_EVALUATION_ENABLED so historical rows stay readable after the compute flag is rolled back. Default off; the read APIs are always served. |
| `ci` | `ANVIL_ROLE_EVALUATION_HUMAN` | `0` | v1.85 ticket 08: optional human calibration endpoint. Default off; the read-only system evaluations remain available regardless. |
| `ci` | `ANVIL_ROLE_EVALUATION_RSI_EVIDENCE` | `0` | v1.85 ticket 11 (Phase 4): expose a redacted evaluation aggregate to RSI evidence and ``rsi show``. Default off; never enters soak / promotion / rollback / readiness. |
| `ci` | `ANVIL_CLEANER` | `0` | Cleaner：本地检查角色 MEMORY.md 体积（零 token），超限时给该角色排一次自修剪提醒（每天至多一次）。 |
| `ci` | `ANVIL_PERSISTENT_RUNTIME` | `0` | 常驻角色运行时（persistent daemon）：默认随生产服务启用；测试环境（create_app 未开 scheduler）不启用，保持 one-shot 假进程路径可测。 |
| `ci` | `ANVIL_LOG_LEVEL` | `WARNING` | log level |
| `ci` | `ANVIL_SCHEDULER_INTERVAL` | `1.0` | 后台调度器间隔（秒，design §6.1「每 5 秒扫描」）。 |

## Environment configuration / 环境变量（runtime configuration）

| 环境变量 | 配置属性 | 类型 | 默认值 | 作用域 | Owner | Consumer | Test | 说明 |
|---|---|---|---|---|---|---|---|---|
| `ANVIL_AGENTS_DIR` | `AGENTS_DIR` | `path` | `<DATA_DIR>/agents` | `process` | `platform` | `anvil.config` | `tests/test_config_registry.py` | agents dir |
| `ANVIL_AGENT_ROLE_EXPAND_DAILY` | `AGENT_ROLE_EXPAND_DAILY` | `int` | `3` | `process` | `platform` | `anvil.config` | `tests/test_config_registry.py` | Agent 自行扩展团队（Raft 风格）：继承创建者 runtime；受每日配额与总角色数限制。 |
| `ANVIL_AGENT_SLUG` | `AGENT_SLUG` | `str` | `` | `agent` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | Agent 子进程角色 slug |
| `ANVIL_AUTH_TOKEN` | `AUTH_TOKEN` | `str` | `` | `process` | `platform` | `anvil.main` | `tests/test_config_registry.py` | 鉴权轻校验 token（P3#13）：设置后要求 X-Anvil-Session 匹配；留空则仅要求存在头（M1）。 |
| `ANVIL_AUTH_TOKEN_FILE` | `AUTH_TOKEN_FILE` | `path` | `<DATA_DIR>/auth-token` | `process` | `platform` | `anvil.main` | `tests/test_config_registry.py` | auth token file |
| `ANVIL_AUTO_DISPATCH` | `AUTO_DISPATCH` | `bool` | `false` | `process` | `platform` | `anvil.config` | `tests/test_config_registry.py` | 自动派发（默认关）：todo 任务是否由调度器自动 wake 第一个角色。关闭时派发完全由「指派并执行」手动决定。 |
| `ANVIL_AUTO_HEAL` | `AUTO_HEAL_ENABLED` | `bool` | `true` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | A3/A5 automatic repair pass: stale provider escalation cards and bounded step-less run cleanup. Daily cap covers all auto-heal actions combined. |
| `ANVIL_AUTO_HEAL_DAILY_LIMIT` | `AUTO_HEAL_DAILY_LIMIT` | `int` | `200` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | auto heal daily limit |
| `ANVIL_AUTO_RECOVER` | `AUTO_RECOVER_ENABLED` | `bool` | `true` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | 自动可靠性恢复：进程崩溃/超时/上下文溢出/步骤停滞等技术性失败，先按指数退避自动 重排队重试，不 @human（人类可能不在场）；超过预算才判失败并留非阻塞通知。 人工确认点（评审/gate/审批）不受影响，仍走 HITL。 |
| `ANVIL_AUTO_RECOVER_BACKOFF_SECONDS` | `AUTO_RECOVER_BACKOFF_SECONDS` | `float` | `120.0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | auto recover backoff seconds |
| `ANVIL_AUTO_RECOVER_MAX_ATTEMPTS` | `AUTO_RECOVER_MAX_ATTEMPTS` | `int` | `3` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | #370：10 次自动恢复会在同一 Slice 上反复重读上下文；收紧到 3 次。 |
| `ANVIL_AUTO_RECOVER_MAX_BACKOFF_SECONDS` | `AUTO_RECOVER_MAX_BACKOFF_SECONDS` | `float` | `1800.0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | auto recover max backoff seconds |
| `ANVIL_BACKGROUND_JOB_MAX_PENDING` | `BACKGROUND_JOB_MAX_PENDING` | `int` | `64` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | background job max pending |
| `ANVIL_BACKGROUND_JOB_RETRY_DELAY_SECONDS` | `BACKGROUND_JOB_RETRY_DELAY_SECONDS` | `float` | `1.0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | Short retry backoff so Windows transient file-handle/Defender locks clear. |
| `ANVIL_BACKGROUND_JOB_TIMEOUT_SECONDS` | `BACKGROUND_JOB_TIMEOUT_SECONDS` | `float` | `120.0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | background job timeout seconds |
| `ANVIL_BACKGROUND_JOB_WORKERS` | `BACKGROUND_JOB_WORKERS` | `int` | `2` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | 历史保留与孤儿清理（#452）：可配置保留期 + 调度维护 phase。 清理事件/审计/租约/检索事件/终态 checkpoints/工作区/run home/角色日志/沙箱/备份。 #453: unified background jobs (bounded worker pool independent from the HTTP request threadpool). Long / external operations submit here. |
| `ANVIL_BACKUP` | `BACKUP_ENABLED` | `bool` | `true` | `process` | `platform` | `anvil.db.connection` | `tests/test_config_registry.py` | 数据库日常备份：启动/调度器每天做一次 SQLite 在线备份，保留最近 N 天。 |
| `ANVIL_BACKUP_CHECK_SECONDS` | `BACKUP_CHECK_SECONDS` | `float` | `3600.0` | `process` | `platform` | `anvil.db.connection` | `tests/test_config_registry.py` | 独立备份线程的检查间隔：每日备份幂等（当天已有文件即跳过）， 该间隔只决定跨日边界多久内被发现，不阻塞调度。 |
| `ANVIL_BACKUP_KEEP_DAYS` | `BACKUP_KEEP_DAYS` | `int` | `7` | `process` | `platform` | `anvil.db.connection` | `tests/test_config_registry.py` | backup keep days |
| `ANVIL_BIN` | `BIN` | `path` | `anvil` | `test` | `platform` | `anvil.agentcli` | `tests/cli/test_cli_contract.py` | CLI 契约测试使用的 anvil 可执行文件 |
| `ANVIL_CHANNELS_DIR` | `CHANNELS_DIR` | `path` | `<DATA_DIR>/channels` | `process` | `platform` | `anvil.config` | `tests/test_config_registry.py` | channels dir |
| `ANVIL_CHANNEL_KNOWLEDGE_CIC_CHARS` | `CHANNEL_KNOWLEDGE_CIC_CHARS` | `int` | `1200` | `process` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | channel knowledge cic chars |
| `ANVIL_CHANNEL_ROOT` | `CHANNEL_ROOT` | `path` | `<CHANNELS_DIR>` | `agent` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | Agent 子进程频道知识根目录 |
| `ANVIL_CIC_COLD_BUDGET_CHARS` | `CIC_COLD_BUDGET_CHARS` | `int` | `32000` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | 冷唤醒 CIC 首屏字符预算（Raft 借鉴：只注入有限摘要，其余走拉模式）。 |
| `ANVIL_CIC_RESET_RATIO` | `CIC_RESET_RATIO` | `float` | `0.8` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | cic reset ratio |
| `ANVIL_CIC_THRESHOLD_TOKENS` | `CIC_THRESHOLD_TOKENS` | `int` | `0` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | CIC（Constructed Initial Context）：空闲释放后若会话上下文超过阈值，不再 --resume， 而是新建会话并注入 5 块构造上下文（MEMORY 头/最近消息/最近动作/唤醒）。 0 = 自动：按模型上下文窗口 × CIC_RESET_RATIO；>0 = 绝对阈值覆盖。 |
| `ANVIL_CLARIFY_MAX_ROUNDS` | `CLARIFY_MAX_ROUNDS` | `int` | `10` | `process` | `workflow` | `anvil.services.workflow` | `tests/test_config_registry.py` | #371: clarification round budget. The legacy hard-coded value was 10; keep it as the default so existing behaviour is unchanged, while allowing smaller budgets (recommended: 6) to bound automatic clarification loops. The final configured round still forces a complete draft (must_conclude). |
| `ANVIL_CLARIFY_ORPHAN_RECOVERY` | `CLARIFY_ORPHAN_RECOVERY_ENABLED` | `bool` | `true` | `process` | `workflow` | `anvil.services.workflow` | `tests/test_config_registry.py` | 孤立 suspended/idle 的 clarify run（进程已退出但任务仍 in_progress）自动恢复。 |
| `ANVIL_CLARIFY_ORPHAN_SECONDS` | `CLARIFY_ORPHAN_SECONDS` | `float` | `90.0` | `process` | `workflow` | `anvil.services.workflow` | `tests/test_config_registry.py` | 挂起多久后才视为孤儿；太小会把正常的 turn 间空闲误判为故障。 |
| `ANVIL_CLARIFY_ROUNDS_ANY_MENTION` | `CLARIFY_ROUNDS_ANY_MENTION` | `bool` | `false` | `process` | `workflow` | `anvil.services.workflow` | `tests/test_config_registry.py` | 澄清轮次统计：默认只统计带合法 anvil-questions 块的问题批次（同一回合 按 run_id 去重）；打开回滚开关 ANVIL_CLARIFY_ROUNDS_ANY_MENTION=1 后 回退旧规则——任意 planner→human mention 都计一轮。 |
| `ANVIL_CLAUDE_AUTO_COMPACT_WINDOW` | `CLAUDE_AUTO_COMPACT_WINDOW` | `int` | `200000` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | #362：Claude Code 原生 auto-compact。网关 [1m] 别名按 200K 预算处理时，同时 告知运行时不要按 1M 撑大会话；窗口下限由 context_window_policy 钳制到 150K。 |
| `ANVIL_CLAUDE_DISABLE_1M_CONTEXT` | `CLAUDE_DISABLE_1M_CONTEXT` | `bool` | `true` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | claude disable 1m context |
| `ANVIL_CLEANER` | `CLEANER_ENABLED` | `bool` | `true` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | Cleaner：本地检查角色 MEMORY.md 体积（零 token），超限时给该角色排一次自修剪提醒（每天至多一次）。 |
| `ANVIL_CLEANER_MAX_BYTES` | `CLEANER_MAX_BYTES` | `int` | `12000` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | cleaner max bytes |
| `ANVIL_COLLAB_EVAL_CMD` | `COLLAB_EVAL_CMD` | `str` | `` | `test` | `platform` | `tests.test_collaboration_eval` | `tests/test_collaboration_eval.py` | 模型协作评测命令（仅在显式设置时运行） |
| `ANVIL_CONTEXT_HANDOFF_MAX_CHARS` | `CONTEXT_HANDOFF_MAX_CHARS` | `int` | `2000` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | context handoff max chars |
| `ANVIL_CONTEXT_HANDOFF_MAX_ITEMS` | `CONTEXT_HANDOFF_MAX_ITEMS` | `int` | `10` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | 恢复会话 handoff 预算：按最新事件反向选取，条目与总字符双上限。 |
| `ANVIL_CONTEXT_HARD_RESET_RATIO` | `CONTEXT_HARD_RESET_RATIO` | `float` | `0.9` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | 单轮工具循环内的硬保护：assistant 实测上下文达到该比例时，Anvil 主动终止本次会话， 下次唤醒用 CIC 新会话重投当前 run（0=关闭）。之所以需要它，是因为一次唤醒可以连续 跑几百次工具调用（实测 1 小时 714 次），模型/CLI 的自动压缩只在轮次边界生效， 期间上下文会一路涨到 API 的“prompt is too long”。 |
| `ANVIL_CONTEXT_HINT_RATIO` | `CONTEXT_HINT_RATIO` | `float` | `0.5` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | 唤醒时向角色提示“上下文将满”的比例；达到该比例时角色可自行决定是否 reset-context。 |
| `ANVIL_CONTEXT_OUTPUT_RESERVE` | `CONTEXT_OUTPUT_RESERVE_TOKENS` | `int` | `32000` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | 给单次响应预留的 output 额度；API 的上下文上限是 input+max_tokens， 只按窗口算会留下正好一个 max_tokens 的溢出空间。 |
| `ANVIL_CONTEXT_PACKET_DEDUPE` | `CONTEXT_PACKET_DEDUPE` | `bool` | `true` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | #373：冷包投递时投影只写 L0 稳定层，并在包内跳过投影已注入的原则；reply 触发消息只保留在阶段输入里。设为 0 可回退到旧投影 + 完整包。 |
| `ANVIL_CONTEXT_RESET_MAX_RETRIES` | `CONTEXT_RESET_MAX_RETRIES` | `int` | `3` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | 同一 run 因上下文溢出自动换会话的最大次数；超过则交给步骤自动恢复队列 （指数退避重排队，不 @human）。主动水位轮换不计入此预算。 |
| `ANVIL_CONTEXT_RETURN_BACKOFF_SECONDS` | `CONTEXT_RETURN_BACKOFF_SECONDS` | `float` | `30.0` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | context return backoff seconds |
| `ANVIL_CONTEXT_RETURN_MAX_ATTEMPTS` | `CONTEXT_RETURN_MAX_ATTEMPTS` | `int` | `5` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | context return max attempts |
| `ANVIL_CONTEXT_RETURN_MAX_WAIT_SECONDS` | `CONTEXT_RETURN_MAX_WAIT_SECONDS` | `float` | `900.0` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | 回切标记最多阻塞多久（秒）；超过后 resolver/看门狗都不再等待。 |
| `ANVIL_CONTEXT_ROTATION_MAX_CONSECUTIVE` | `CONTEXT_ROTATION_MAX_CONSECUTIVE` | `int` | `5` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | 连续上下文轮换（主动水位/硬阈值）上限：CIC 本身超过硬阈值时防止无限 kill→CIC→spawn。正常轮换不计入失败预算，但连续超过该值转技术性失败。 |
| `ANVIL_CONTEXT_WINDOW_FLOOR` | `CONTEXT_WINDOW_FLOOR` | `int` | `0` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | 全局保守下限：若角色可能路由到更小窗口的模型，用它兜底（0=不设）。 |
| `ANVIL_DAEMON_ROLE_TABLE_MAX` | `DAEMON_ROLE_TABLE_MAX` | `int` | `256` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | daemon role table max |
| `ANVIL_DAILY_REVIEW_ACTIVITY_LOOKBACK_HOURS` | `DAILY_REVIEW_ACTIVITY_LOOKBACK_HOURS` | `float` | `24.0` | `process` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | daily review activity lookback hours |
| `ANVIL_DATA_DIR` | `DATA_DIR` | `path` | `<ROOT_DIR>/../data` | `process` | `platform` | `anvil.config` | `tests/test_config_registry.py` | Runtime data root. Defaults to <aliceAgent>/data (sibling of dev/ and design.md). |
| `ANVIL_DB_POOL_SIZE` | `DB_POOL_SIZE` | `int` | `8` | `process` | `platform` | `anvil.db.connection` | `tests/test_config_registry.py` | （Windows 默认 16，其他平台 8） |
| `ANVIL_DB_POOL_TIMEOUT_SECONDS` | `DB_POOL_TIMEOUT_SECONDS` | `float` | `2.0` | `process` | `platform` | `anvil.db.connection` | `tests/test_config_registry.py` | db pool timeout seconds |
| `ANVIL_DEFAULT_CONTEXT_WINDOW` | `DEFAULT_CONTEXT_WINDOW` | `int` | `200000` | `process` | `platform` | `anvil.config` | `tests/test_config_registry.py` | 模型上下文窗口：优先 ANVIL_MODEL_CONTEXT_WINDOWS（JSON: {"model-id": 1000000}）， 否则按模型名中的 1m/200k/128k 推断，最后退回默认值。 |
| `ANVIL_DEFAULT_PERMISSION_MODE` | `DEFAULT_PERMISSION_MODE` | `str` | `bypassPermissions` | `process` | `platform` | `anvil.config` | `tests/test_config_registry.py` | 角色未显式配置 permission_mode 时的默认值。本地单用户环境用 bypassPermissions； --print 模式下没有交互授权通道，default 会让 agent 停在「等待授权」。 |
| `ANVIL_DEFAULT_RUNTIME` | `DEFAULT_RUNTIME` | `str` | `claude-code` | `process` | `platform` | `anvil.config` | `tests/test_config_registry.py` | M1 first-class runtime (design: "先只支持最常用的一个"). |
| `ANVIL_DELEGATION_WAIT_SECONDS` | `DELEGATION_WAIT_SECONDS` | `float` | `21600.0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | 父 step 等待委派负责人干活时，看门狗最多静默多久（秒）；超时后恢复 nudge， 由父 step 明确上报/等待人工处理，避免无限期静默。 |
| `ANVIL_DELIVERY_QUEUE_AGING_SECONDS` | `DELIVERY_QUEUE_AGING_SECONDS` | `float` | `120.0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | 投递队列老化：排队超过 N 秒的消息逐步提升优先级，避免持续到来的 return/delegation 把普通步骤长期压住（0 关闭老化）。 |
| `ANVIL_DELIVERY_QUEUE_AGING_STEP` | `DELIVERY_QUEUE_AGING_STEP` | `int` | `10` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | delivery queue aging step |
| `ANVIL_DELIVERY_QUEUE_MAX_DEPTH` | `DELIVERY_QUEUE_MAX_DEPTH` | `int` | `100` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | 每角色内存队列上限（#445 背压）：超出的 run 仍保留在持久化 run_deliveries 排队状态中，只把内存里的轻量引用限制在此深度内，并产生可观测背压信号。 |
| `ANVIL_DELIVERY_RETRY_BACKOFF_SECONDS` | `DELIVERY_RETRY_BACKOFF_SECONDS` | `float` | `30.0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | delivery retry backoff seconds |
| `ANVIL_DELIVERY_RETRY_MAX_ATTEMPTS` | `DELIVERY_RETRY_MAX_ATTEMPTS` | `int` | `3` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | #444/#457: persisted delivery failures retry with exponential backoff until the attempt budget is exhausted; queued rows record next_delivery_at/reason. |
| `ANVIL_DELIVERY_RETRY_MAX_BACKOFF_SECONDS` | `DELIVERY_RETRY_MAX_BACKOFF_SECONDS` | `float` | `600.0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | delivery retry max backoff seconds |
| `ANVIL_DIFF_CAP_LINES` | `DIFF_CAP_LINES` | `int` | `400` | `process` | `task` | `anvil.services.task_workspace` | `tests/test_config_registry.py` | diff cap lines |
| `ANVIL_DISPATCH_MAX_DEPTH` | `DISPATCH_MAX_DEPTH` | `int` | `2` | `process` | `dispatch` | `anvil.services.dispatch_policy` | `tests/test_config_registry.py` | 派遣子任务：最多沿 source_task_id 链嵌套几层；Agent 之间 mention 自动派遣默认关闭。 人类 @ 与显式 context_mode=dispatch 不受此开关限制。 |
| `ANVIL_DISPATCH_QUOTA_COOLDOWN_SECONDS` | `DISPATCH_QUOTA_COOLDOWN_SECONDS` | `float` | `1800.0` | `process` | `dispatch` | `anvil.services.dispatch_policy` | `tests/test_config_registry.py` | 配额/限流后的 runtime 冷却窗：窗内同 runtime 的任务都暂停派遣。 |
| `ANVIL_DISPATCH_RETURN_MAX_ATTEMPTS` | `DISPATCH_RETURN_MAX_ATTEMPTS` | `int` | `5` | `process` | `dispatch` | `anvil.services.dispatch_policy` | `tests/test_config_registry.py` | dispatch return max attempts |
| `ANVIL_DISPATCH_RETURN_WAIT_SECONDS` | `DISPATCH_RETURN_WAIT_SECONDS` | `float` | `900.0` | `process` | `dispatch` | `anvil.services.dispatch_policy` | `tests/test_config_registry.py` | dispatch return wait seconds |
| `ANVIL_DISPATCH_TRANSIENT_BACKOFF_SECONDS` | `DISPATCH_TRANSIENT_BACKOFF_SECONDS` | `csv_float` | `120.0,300.0,600.0,1800.0` | `process` | `dispatch` | `anvil.services.dispatch_policy` | `tests/test_config_registry.py` | 连续瞬态失败的退避曲线（秒）：2m / 5m / 10m / 30m；达到阈值后按曲线打开熔断。 |
| `ANVIL_DISPATCH_TRANSIENT_CIRCUIT_THRESHOLD` | `DISPATCH_TRANSIENT_CIRCUIT_THRESHOLD` | `int` | `3` | `process` | `dispatch` | `anvil.services.dispatch_policy` | `tests/test_config_registry.py` | dispatch transient circuit threshold |
| `ANVIL_ENDPOINT` | `ENDPOINT` | `str` | `` | `agent` | `platform` | `anvil.agentcli` | `tests/test_config_registry.py` | Agent 子进程访问后端地址 |
| `ANVIL_EVAL_KEY` | `EVAL_KEY` | `str` | `` | `agent` | `rsi` | `anvil.services.eval_runner` | `tests/test_config_registry.py` | 评估子进程密钥（仅内存注入） |
| `ANVIL_EVAL_MODE` | `EVAL_MODE` | `bool` | `false` | `agent` | `rsi` | `anvil.services.eval_runner` | `tests/test_config_registry.py` | 评估子进程标记 |
| `ANVIL_EVIDENCE_REMEDIATION_BACKOFF_FACTOR` | `EVIDENCE_REMEDIATION_BACKOFF_FACTOR` | `float` | `2.0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | #506/#507：自动证据/Context 修复连续退避重试的指数倍率（默认 2）。 |
| `ANVIL_EVIDENCE_REMEDIATION_BACKOFF_SECONDS` | `EVIDENCE_REMEDIATION_BACKOFF_SECONDS` | `float` | `30.0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | #506/#507：自动证据/Context 修复升级后首次自动重试的退避等待秒数（有上限指数退避）。 |
| `ANVIL_EVIDENCE_REMEDIATION_ENABLED` | `EVIDENCE_REMEDIATION_ENABLED` | `bool` | `true` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | #505/#507：运行期自动证据与非证据 Context 补齐兜底。running workflow 缺少上游 Agent Evidence / candidate 或 split_plan / working_set / entry_materials / 派生块时，自动幂等重建或重跑对应生产者/前序入口 Slice，复用升级与退避，不创建 HumanTodo；关闭后零自动状态变更。 |
| `ANVIL_EVIDENCE_REMEDIATION_MAX_ATTEMPTS` | `EVIDENCE_REMEDIATION_MAX_ATTEMPTS` | `int` | `1` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | #505/#507：每条补齐策略（evidence/context/mixed）在每个 Slice 上的最大自动 Attempt 次数；默认 1，耗尽后移交自动升级/退避（#506），不创建 HumanTodo。 |
| `ANVIL_EVIDENCE_REMEDIATION_MAX_BACKOFF_SECONDS` | `EVIDENCE_REMEDIATION_MAX_BACKOFF_SECONDS` | `float` | `1800.0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | #506/#507：自动证据/Context 修复退避等待上限秒数（默认 1800）；超过上限按上限持续自动重试，不创建 HumanTodo。 |
| `ANVIL_FLAKY_MANIFEST` | `FLAKY_MANIFEST` | `path` | `contracts/flaky_tests.json` | `test` | `platform` | `scripts.flaky_governance` | `tests/test_config_registry.py` | CI flaky quarantine manifest path override |
| `ANVIL_GRAPH_DB_PATH` | `GRAPH_DB_PATH` | `path` | `<DATA_DIR>/anvil-graph.db` | `process` | `platform` | `anvil.config` | `tests/test_config_registry.py` | LangGraph 检查点独立文件（与 anvil.db 隔离，见 graph/__init__.py）。 |
| `ANVIL_HISTORY_AUDIT_RETENTION_DAYS` | `HISTORY_AUDIT_RETENTION_DAYS` | `int` | `180` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | history audit retention days |
| `ANVIL_HISTORY_BACKGROUND_JOB_RETENTION_DAYS` | `HISTORY_BACKGROUND_JOB_RETENTION_DAYS` | `int` | `30` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | history background job retention days |
| `ANVIL_HISTORY_DELIVERY_RETENTION_DAYS` | `HISTORY_DELIVERY_RETENTION_DAYS` | `int` | `30` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | Terminal persisted run_deliveries rows and background_jobs rows follow configurable retention too (#457 review fix for #452). |
| `ANVIL_HISTORY_EVENT_RETENTION_DAYS` | `HISTORY_EVENT_RETENTION_DAYS` | `int` | `90` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | history event retention days |
| `ANVIL_HISTORY_LEASE_RETENTION_DAYS` | `HISTORY_LEASE_RETENTION_DAYS` | `int` | `30` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | history lease retention days |
| `ANVIL_HISTORY_RETENTION_INTERVAL_SECONDS` | `HISTORY_RETENTION_INTERVAL_SECONDS` | `float` | `3600.0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | history retention interval seconds |
| `ANVIL_HITL_REWORK_ESCALATE_AFTER` | `HITL_REWORK_ESCALATE_AFTER` | `int` | `3` | `process` | `hitl` | `anvil.services.hitl_metrics` | `tests/test_config_registry.py` | H9: consecutive rejects at one decision point before the automatic reject -> rework loop stops and one structured l1_gate escalation todo is raised. 0 disables the threshold (per-step max_rework still applies). |
| `ANVIL_HITL_SELF_HEAL_ENABLED` | `HITL_SELF_HEAL_ENABLED` | `bool` | `false` | `process` | `hitl` | `anvil.services.hitl_metrics` | `tests/test_config_registry.py` | H7: 平台状态自愈。默认关闭；开启后 scheduler tick 自动修复安全类缺陷 （孤儿 run / 非 running 步骤的过期 lease / step-run 脱钩 / 过期 token）， 风险类只生成 l3_ops 运维待办，不自动推进等待人工的状态。 |
| `ANVIL_HITL_SELF_HEAL_FAILURE_THRESHOLD` | `HITL_SELF_HEAL_FAILURE_THRESHOLD` | `int` | `2` | `process` | `hitl` | `anvil.services.hitl_metrics` | `tests/test_config_registry.py` | hitl self heal failure threshold |
| `ANVIL_HITL_SELF_HEAL_MAX_PER_TICK` | `HITL_SELF_HEAL_MAX_PER_TICK` | `int` | `20` | `process` | `hitl` | `anvil.services.hitl_metrics` | `tests/test_config_registry.py` | hitl self heal max per tick |
| `ANVIL_HITL_SLA_ENABLED` | `HITL_SLA_ENABLED` | `bool` | `true` | `process` | `hitl` | `anvil.services.hitl_metrics` | `tests/test_config_registry.py` | The SLA phase only computes overdue state and writes at most one reminder audit per todo per day; it never changes todo state or creates decisions. |
| `ANVIL_HITL_SLA_HOURS` | `HITL_SLA_HOURS` | `json` | `{}` | `process` | `hitl` | `anvil.services.hitl_metrics` | `tests/test_config_registry.py` | hitl sla hours |
| `ANVIL_HOST` | `HOST` | `str` | `127.0.0.1` | `process` | `platform` | `anvil.main` | `tests/test_config_registry.py` | host |
| `ANVIL_HUMAN_TOKEN` | `HUMAN_TOKEN` | `str` | `` | `agent` | `platform` | `anvil.services.runtime` | `tests/test_config_registry.py` | 人类 token 子进程覆盖（调试用） |
| `ANVIL_IDLE_RELEASE_MINUTES` | `ROLE_IDLE_RELEASE_MINUTES` | `float` | `15.0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | role idle release minutes |
| `ANVIL_ISSUE_TRACKER_COMPACT_TIMEOUT` | `ISSUE_TRACKER_COMPACT_TIMEOUT_SECONDS` | `float` | `60.0` | `process` | `tooling` | `anvil.services.issue_tracker` | `tests/test_config_registry.py` | issue tracker compact timeout seconds |
| `ANVIL_ISSUE_TRACKER_CONNECT_TIMEOUT` | `ISSUE_TRACKER_CONNECT_TIMEOUT_SECONDS` | `float` | `5.0` | `process` | `tooling` | `anvil.services.issue_tracker` | `tests/test_config_registry.py` | issue tracker connect timeout seconds |
| `ANVIL_ISSUE_TRACKER_FIELD_MAX_CHARS` | `ISSUE_TRACKER_FIELD_MAX_CHARS` | `int` | `512` | `process` | `tooling` | `anvil.services.issue_tracker` | `tests/test_config_registry.py` | 外部字段（除 description_md）压缩：超过 512 字符时用 LLM 精简；失败则本地截断兜底。 对端 DB 的 string 字段上限按 512 处理，留足安全余量。 |
| `ANVIL_ISSUE_TRACKER_TEST_TIMEOUT` | `ISSUE_TRACKER_TEST_TIMEOUT_SECONDS` | `float` | `10.0` | `process` | `tooling` | `anvil.services.issue_tracker` | `tests/test_config_registry.py` | issue tracker test timeout seconds |
| `ANVIL_ISSUE_TRACKER_TIMEOUT` | `ISSUE_TRACKER_TIMEOUT_SECONDS` | `float` | `30.0` | `process` | `tooling` | `anvil.services.issue_tracker` | `tests/test_config_registry.py` | 问题板 → 外部问题跟踪服务器。测试只发空 list，给较短超时；正式提交可能批量较大。 connect 单独限制：DNS/TCP 建连慢时不必耗掉整个读超时，报错也能区分阶段。 |
| `ANVIL_KNOWLEDGE_BINDING_GAP` | `KNOWLEDGE_BINDING_GAP` | `float` | `0.15` | `process` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | knowledge binding gap |
| `ANVIL_KNOWLEDGE_BINDING_HIGH` | `KNOWLEDGE_BINDING_HIGH` | `float` | `0.62` | `process` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | knowledge binding high |
| `ANVIL_KNOWLEDGE_BINDING_MAX_REPOS` | `KNOWLEDGE_BINDING_MAX_REPOS` | `int` | `3` | `process` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | knowledge binding max repos |
| `ANVIL_KNOWLEDGE_BINDING_MODE` | `KNOWLEDGE_BINDING_MODE` | `choice` | `auto` | `process` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | knowledge binding mode |
| `ANVIL_KNOWLEDGE_BINDING_SUGGEST` | `KNOWLEDGE_BINDING_SUGGEST` | `float` | `0.38` | `process` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | knowledge binding suggest |
| `ANVIL_KNOWLEDGE_CATALOG_MAX_REPOS` | `KNOWLEDGE_CATALOG_MAX_REPOS` | `int` | `200` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | knowledge catalog max repos |
| `ANVIL_KNOWLEDGE_CATALOG_TTL` | `KNOWLEDGE_CATALOG_TTL` | `float` | `30.0` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | knowledge catalog ttl |
| `ANVIL_KNOWLEDGE_CINDY_MODE` | `KNOWLEDGE_CINDY_MODE` | `choice` | `tagless` | `process` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | tagless：无 tags 的任务走 Cindy；always：所有新任务都走；off：只做确定性匹配。 |
| `ANVIL_KNOWLEDGE_MIN_SCORE` | `KNOWLEDGE_MIN_SCORE` | `float` | `0.05` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | Phase 3：检索最低分 + 单任务上下文预算（0=关闭，按模型窗口 CIC 阈值）。 基线校准：BM25/元数据重排后的分数偏低；0.05 只过滤明显噪声，保留精确关键词命中。 |
| `ANVIL_KNOWLEDGE_REPOS_DIR` | `KNOWLEDGE_REPOS_DIR` | `path` | `<DATA_DIR>/knowledge-repos` | `process` | `platform` | `anvil.config` | `tests/test_config_registry.py` | 主题知识库（跨任务）与 Channel 知识库的文件根目录。 |
| `ANVIL_KNOWLEDGE_REPO_CREATE_MODE` | `KNOWLEDGE_REPO_CREATE_MODE` | `choice` | `auto` | `process` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | Phase 1：主题知识库自动识别/创建；<50% 时在 task workspace 内建任务级知识库。 |
| `ANVIL_KNOWLEDGE_REPO_CREATE_THRESHOLD` | `KNOWLEDGE_REPO_CREATE_THRESHOLD` | `float` | `0.5` | `process` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | knowledge repo create threshold |
| `ANVIL_KNOWLEDGE_ROOT` | `KNOWLEDGE_ROOT` | `path` | `<KNOWLEDGE_REPOS_DIR>` | `agent` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | Agent 子进程主题知识根目录 |
| `ANVIL_KNOWLEDGE_TASKLESS_SCOPE` | `KNOWLEDGE_TASKLESS_SCOPE` | `choice` | `all` | `process` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | 无任务上下文（reminder/直聊）的知识范围：all（现状）或 shared。 |
| `ANVIL_LEASE_TTL` | `LEASE_TTL_SECONDS` | `float` | `600.0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | 资源租约：默认与 run 超时对齐；持有者需在到期前续租。 |
| `ANVIL_LESSON_CONSOLIDATION_AMBIGUOUS_SCORE` | `LESSON_CONSOLIDATION_AMBIGUOUS_SCORE` | `float` | `0.6` | `process` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | lesson consolidation ambiguous score |
| `ANVIL_LESSON_CONSOLIDATION_AUTO_APPROVE` | `LESSON_CONSOLIDATION_AUTO_APPROVE` | `bool` | `true` | `process` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | #323 L3: enforce 模式下，质量门通过且判定为 new 的卡自动批准；默认开启。 |
| `ANVIL_LESSON_CONSOLIDATION_AUTO_MERGE_SCORE` | `LESSON_CONSOLIDATION_AUTO_MERGE_SCORE` | `float` | `0.85` | `process` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | 相似度 >= auto_merge 才能自动合并/替换；[ambiguous, auto_merge) 进人工例外队列。 |
| `ANVIL_LESSON_CONSOLIDATION_CANDIDATE_LIMIT` | `LESSON_CONSOLIDATION_CANDIDATE_LIMIT` | `int` | `100` | `process` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | 候选生成上限：同 repo 取 token 重叠 top-K，其他 repo 取 top-M 用于 link suggestion；精确指纹命中永远包含。两者只约束比较集，不影响相似度算法。 |
| `ANVIL_LESSON_CONSOLIDATION_CROSS_REPO_LIMIT` | `LESSON_CONSOLIDATION_CROSS_REPO_LIMIT` | `int` | `20` | `process` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | lesson consolidation cross repo limit |
| `ANVIL_LESSON_CONSOLIDATION_MODE` | `LESSON_CONSOLIDATION_MODE` | `choice` | `enforce` | `process` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | 共享经验整合（#322 L2）：shadow 只做决策与审计，enforce 才会由薄 apply 写库。 v1.88.0 起默认 enforce（作用域与质量门修复后默认开启）；回滚方式：环境变量 ANVIL_LESSON_CONSOLIDATION_MODE=shadow + 重启。 不登记到 services.features.FLAGS：该表只接受布尔开关，而这里是 shadow\|enforce 字符串模式，布尔转换会把模式误写成 True/False。 |
| `ANVIL_LESSON_CONSOLIDATION_POOL_INTERVAL_SECONDS` | `LESSON_CONSOLIDATION_POOL_INTERVAL_SECONDS` | `int` | `3600` | `process` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | lesson consolidation pool interval seconds |
| `ANVIL_LESSON_CONSOLIDATION_POOL_LIMIT` | `LESSON_CONSOLIDATION_POOL_LIMIT` | `int` | `200` | `process` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | 每次池扫描的有界上限；留作按 repo 轮转的预算（这是“处理哪些卡”的切片， 不再是“拿来比较的候选上限”）。 |
| `ANVIL_LESSON_CONSOLIDATION_REVERT_WINDOW_SECONDS` | `LESSON_CONSOLIDATION_REVERT_WINDOW_SECONDS` | `int` | `604800` | `process` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | #325: supersede 只能在可撤销窗口内回滚（默认 7 天）；超窗的历史替换拒绝撤销。 |
| `ANVIL_LESSON_RETRIEVAL_BUDGET_CHARS` | `LESSON_RETRIEVAL_BUDGET_CHARS` | `int` | `1500` | `process` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | lesson retrieval budget chars |
| `ANVIL_LESSON_RETRIEVAL_EVENT_RETENTION_DAYS` | `LESSON_RETRIEVAL_EVENT_RETENTION_DAYS` | `int` | `30` | `process` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | 召回事件保留天数；写入时顺带清理更早事件，避免表无限增长。 |
| `ANVIL_LESSON_RETRIEVAL_LIMIT` | `LESSON_RETRIEVAL_LIMIT` | `int` | `4` | `process` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | lesson retrieval limit |
| `ANVIL_LESSON_RETRIEVAL_MIN_SCORE` | `LESSON_RETRIEVAL_MIN_SCORE` | `float` | `0.5` | `process` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | 确定性打分的最低相关度；低于它视为“任务不需要这条经验”，返回零条。 |
| `ANVIL_LESSON_RETRIEVAL_MODE` | `LESSON_RETRIEVAL_MODE` | `choice` | `relevance` | `process` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | 共享经验检索模式：legacy（旧选法）\| shadow（注入旧结果、记录新候选）\| relevance（注入新结果）。 v1.88.0 起默认 relevance（作用域与质量门修复后默认开启）；设为 shadow/legacy 可回滚。 |
| `ANVIL_LOGICAL_STEP_TOKEN_BUDGET` | `LOGICAL_STEP_TOKEN_BUDGET` | `int` | `0` | `process` | `platform` | `anvil.db.connection` | `tests/test_config_registry.py` | logical step token budget |
| `ANVIL_LOG_BACKUPS` | `LOG_BACKUPS` | `int` | `10` | `process` | `platform` | `anvil.db.connection` | `tests/test_config_registry.py` | log backups |
| `ANVIL_LOG_DIR` | `LOG_DIR` | `path` | `<default-log-dir>` | `process` | `platform` | `anvil.config` | `tests/test_config_registry.py` | 运行日志：默认项目根 log/，Windows 源码模式即 <项目根>\log\anvil.log。 |
| `ANVIL_LOG_LEVEL` | `LOG_LEVEL` | `choice` | `INFO` | `process` | `platform` | `anvil.db.connection` | `tests/test_config_registry.py` | log level |
| `ANVIL_LOG_MAX_BYTES` | `LOG_MAX_BYTES` | `int` | `20971520` | `process` | `platform` | `anvil.db.connection` | `tests/test_config_registry.py` | log max bytes |
| `ANVIL_LOOP_CARRY_SUMMARY_MAX_TOKENS` | `LOOP_CARRY_SUMMARY_MAX_TOKENS` | `int` | `500` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | loop carry summary max tokens |
| `ANVIL_MAX_REWORK_CEILING` | `MAX_REWORK_CEILING` | `int` | `0` | `process` | `platform` | `anvil.config` | `tests/test_config_registry.py` | #371: when > 0, clamp unlimited decision rework (-1) to this ceiling at workflow creation/advance so an automatic reject -> rework loop cannot grow without bound. 0 (default) disables clamping and preserves -1 semantics. |
| `ANVIL_MAX_ROLES` | `MAX_ROLES` | `int` | `20` | `process` | `platform` | `anvil.config` | `tests/test_config_registry.py` | max roles |
| `ANVIL_MEMORY_L1_TOKEN_BUDGET` | `MEMORY_L1_TOKEN_BUDGET` | `int` | `2000` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | memory l1 token budget |
| `ANVIL_MEMORY_L2_ITEM_TOKEN_BUDGET` | `MEMORY_L2_ITEM_TOKEN_BUDGET` | `int` | `300` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | memory l2 item token budget |
| `ANVIL_MEMORY_L2_MAX_ITEMS` | `MEMORY_L2_MAX_ITEMS` | `int` | `3` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | memory l2 max items |
| `ANVIL_MEMORY_PRINCIPLES_MAX_CHARS` | `MEMORY_PRINCIPLES_MAX_CHARS` | `int` | `2048` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | memory principles max chars |
| `ANVIL_MENTION_DELIVERY_BACKOFF` | `MENTION_DELIVERY_BACKOFF` | `csv_int` | `30,120,600` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | mention delivery backoff |
| `ANVIL_MENTION_DELIVERY_BATCH` | `MENTION_DELIVERY_BATCH` | `int` | `50` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | mention delivery batch |
| `ANVIL_MENTION_DELIVERY_DEFER_SECONDS` | `MENTION_DELIVERY_DEFER_SECONDS` | `int` | `300` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | 目标 run 处于 submitted/reviewing 等临时不可投递态时的延后重投间隔（秒）； 延后不计入失败重试预算，也不生成 L3 不可达运维卡。 |
| `ANVIL_MENTION_DELIVERY_MAX_ATTEMPTS` | `MENTION_DELIVERY_MAX_ATTEMPTS` | `int` | `3` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | v1.84 mention delivery outbox：调度器按退避唤醒未被请求内消费的投递。 最多尝试次数与每次失败后的等待秒数（逗号分隔，缺省 30s/2m/10m）。 |
| `ANVIL_MODEL_CONTEXT_WINDOWS` | `MODEL_CONTEXT_WINDOWS` | `json` | `{}` | `process` | `context` | `anvil.services.context_window_policy` | `tests/test_config_registry.py` | 模型 id → 上下文窗口 JSON 映射 |
| `ANVIL_ONBOARDING` | `ONBOARDING` | `bool` | `true` | `process` | `platform` | `anvil.config` | `tests/test_config_registry.py` | onboarding 开关；ANVIL_ONBOARDING=0 关闭 |
| `ANVIL_ORCHESTRATOR_MAX_RUN_LOCKS` | `ORCHESTRATOR_MAX_RUN_LOCKS` | `int` | `2048` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | P2-3 内存边界：per-run 锁表与 daemon 角色表的上限。锁表按引用计数淘汰， 角色表只淘汰已死亡且空闲的条目；超出上限时保留正在执行的条目。 |
| `ANVIL_PAYLOAD_HARD_RESET_CHARS` | `PAYLOAD_HARD_RESET_CHARS` | `int` | `24000000` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | 单次 API 请求体上限（按图片/附件 base64 字符数累计估算）。图片/附件不计 token， 可能先撞上 “request too large (max 32mb)”；超过该值时主动换新会话。 0 = 关闭。默认 24MB，给 JSON/文本留 8MB 余量。 |
| `ANVIL_PAYLOAD_HINT_CHARS` | `PAYLOAD_HINT_CHARS` | `int` | `8000000` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | 附件预算提示：达到该字符数时在唤醒提示里提醒角色“不要再携带大图/大文件”， 先固化结论、必要时主动 reset-context。默认 8MB（硬阈值的 1/3）。 |
| `ANVIL_PERF` | `PERF` | `bool` | `false` | `test` | `platform` | `tests.test_historical_fixture` | `tests/test_historical_fixture.py` | 性能门禁开关（ANVIL_PERF=1） |
| `ANVIL_PERSISTENT_RUNTIME` | `PERSISTENT_RUNTIME` | `choice` | `auto` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | 常驻角色运行时（persistent daemon）：默认随生产服务启用；测试环境（create_app 未开 scheduler）不启用，保持 one-shot 假进程路径可测。 |
| `ANVIL_PLANNING_EVAL_DIR` | `PLANNING_EVAL_DIR` | `path` | `<DATA_DIR>/planning-eval` | `process` | `workflow` | `anvil.services.planning_eval` | `tests/test_config_registry.py` | 规划评估状态目录 |
| `ANVIL_PORT` | `PORT` | `int` | `7317` | `process` | `platform` | `anvil.main` | `tests/test_config_registry.py` | port |
| `ANVIL_PROFILE` | `ACTIVE_PROFILE` | `choice` | `interactive` | `process` | `platform` | `anvil.config_registry` | `tests/test_config_registry.py` | 配置档：interactive \| autonomous \| ci |
| `ANVIL_PROVIDER_STEP_AUTO_RETRY` | `PROVIDER_STEP_AUTO_RETRY_ENABLED` | `bool` | `true` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | A6: provider quota/rate-limit step failures schedule an automatic retry instead of staying failed forever. The delay defaults to the quota cool-down (0 => use DISPATCH_QUOTA_COOLDOWN_SECONDS). Set ANVIL_PROVIDER_STEP_AUTO_RETRY=0 to restore the previous terminal-failure behaviour. |
| `ANVIL_PROVIDER_STEP_AUTO_RETRY_SECONDS` | `PROVIDER_STEP_AUTO_RETRY_SECONDS` | `float` | `0.0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | provider step auto retry seconds |
| `ANVIL_RECONCILE_STALE_HOURS` | `RECONCILE_STALE_HOURS` | `float` | `24.0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | 运行态对账：超过该时长的 running/suspended run 或 running workflow 视为陈旧。 |
| `ANVIL_REPOS_DIR` | `REPOS_DIR` | `path` | `<DATA_DIR>/repos` | `process` | `platform` | `anvil.config` | `tests/test_config_registry.py` | repos dir |
| `ANVIL_RESET_SESSION_ON_FAILURE` | `RESET_SESSION_ON_FAILURE` | `bool` | `true` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | 角色进程非零退出后，下一次唤醒是否丢弃旧 session 上下文新建会话。 |
| `ANVIL_RESUME_FALLBACK_MAX_ATTEMPTS` | `RESUME_FALLBACK_MAX_ATTEMPTS` | `int` | `3` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | `--resume` 的目标会话在磁盘上不存在（No conversation found with session ID）： 同一 run 清会话 + CIC 后自动重投，超过该次数判 failed/resume_unavailable。 |
| `ANVIL_REVISION_DRAFT_TTL_HOURS` | `REVISION_DRAFT_TTL_HOURS` | `float` | `168.0` | `process` | `workflow` | `anvil.services.workflow` | `tests/test_config_registry.py` | 修订草案无主/过期清理（小时）；0 表示只清理 base workflow 失效的草案。 |
| `ANVIL_ROLE_EVALUATION` | `ROLE_EVALUATION_ENABLED` | `bool` | `false` | `process` | `rsi` | `anvil.services.rsi` | `tests/test_config_registry.py` | v1.85 ticket 03: shadow role execution evaluation (compute + persist). Default off; opening it never changes task status or review behavior. |
| `ANVIL_ROLE_EVAL_DIR` | `ROLE_EVAL_DIR` | `path` | `<DATA_DIR>/eval` | `process` | `platform` | `anvil.config` | `tests/test_config_registry.py` | v1.50：隐藏回放集 / 运行时提案 / 导入隔离目录。 |
| `ANVIL_ROLE_HOME` | `ROLE_HOME` | `path` | `<AGENTS_DIR>/<role>` | `agent` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | Agent 子进程角色 home |
| `ANVIL_ROLE_IMPORTS_DIR` | `ROLE_IMPORTS_DIR` | `path` | `<DATA_DIR>/imports` | `process` | `platform` | `anvil.config` | `tests/test_config_registry.py` | role imports dir |
| `ANVIL_ROLE_LOG_RETENTION_DAYS` | `ROLE_LOG_RETENTION_DAYS` | `int` | `30` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | 角色日志（run-*.log / role-session.log）保留天数。 |
| `ANVIL_ROLE_MAX_CONSECUTIVE_TURNS` | `ROLE_MAX_CONSECUTIVE_TURNS` | `int` | `100` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | #454 角色常驻进程内存治理：按最大连续轮次或单角色进程树 RSS 预算计划内回收。 0 关闭对应触发条件；空闲回收沿用 ROLE_IDLE_RELEASE_MINUTES。 |
| `ANVIL_ROLE_RSI_COMPLETION_P95_TARGET_MS` | `ROLE_RSI_COMPLETION_P95_TARGET_MS` | `float` | `50.0` | `process` | `rsi` | `anvil.services.rsi` | `tests/test_config_registry.py` | v1.85.1 #336: completion-path RSI overhead budget (p95, milliseconds). |
| `ANVIL_ROLE_RSI_EVAL_AUTO` | `ROLE_RSI_EVAL_AUTO` | `bool` | `true` | `process` | `rsi` | `anvil.services.rsi` | `tests/test_config_registry.py` | v1.85: every human-approval RSI candidate must carry a promote verdict from the automatic evaluator. Auto-enqueue is on by default; the suite is the hidden replay set used for the comparison. |
| `ANVIL_ROLE_RSI_EVAL_SUITE` | `ROLE_RSI_EVAL_SUITE` | `str` | `default` | `process` | `rsi` | `anvil.services.rsi` | `tests/test_config_registry.py` | role rsi eval suite |
| `ANVIL_ROLE_RSI_MAX_GLOBAL_ACTIVE_RUNS` | `ROLE_RSI_MAX_GLOBAL_ACTIVE_RUNS` | `int` | `2` | `process` | `rsi` | `anvil.services.rsi` | `tests/test_config_registry.py` | role rsi max global active runs |
| `ANVIL_ROLE_RSS_BUDGET_MIB` | `ROLE_RSS_BUDGET_MIB` | `int` | `1536` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | role rss budget mib |
| `ANVIL_ROLE_RSS_SAMPLE_INTERVAL_SECONDS` | `ROLE_RSS_SAMPLE_INTERVAL_SECONDS` | `float` | `5.0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | role rss sample interval seconds |
| `ANVIL_ROLE_RUN_HOME_RETENTION_HOURS` | `ROLE_RUN_HOME_RETENTION_HOURS` | `int` | `24` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | #337 per-run materialized snapshot homes are disposable; terminal runs older than this window are swept by the daily reconcile phase so storage stays bounded. A pinned run home can be re-materialized from its snapshot on demand. |
| `ANVIL_ROLE_SNAPSHOT_GC_RETENTION_DAYS` | `ROLE_SNAPSHOT_GC_RETENTION_DAYS` | `int` | `30` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | #344: published snapshots younger than this retention window are never collected, even with no live reference. Explicit operator GC only; there is no automatic destructive sweep. |
| `ANVIL_ROLE_SNAPSHOT_KNOWLEDGE_MAX_ROWS` | `ROLE_SNAPSHOT_KNOWLEDGE_MAX_ROWS` | `int` | `5000` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | #345: a published snapshot stores a bounded retrieval index of the Role's notes and the shared lessons visible to it. The cap keeps snapshot storage bounded on very large knowledge bases; rows are ordered deterministically and the manifest records whether the index was truncated. |
| `ANVIL_ROLE_SNAPSHOT_PINNING` | `ROLE_SNAPSHOT_PINNING_ENABLED` | `bool` | `true` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | #337/#484 pinned snapshot read path: every run resolves and records one published snapshot at creation and fails closed if it is missing or its digest does not match. Default on in v1.88.0; set 0 only as a rollback switch. New workflows seal unpublished roles; unpinned is migration-record only. |
| `ANVIL_ROLE_TOKEN_DAYS` | `ROLE_SESSION_TOKEN_DAYS` | `int` | `30` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | role session token days |
| `ANVIL_RUNTIME_PROPOSALS_DIR` | `RUNTIME_PROPOSALS_DIR` | `path` | `<DATA_DIR>/runtime-proposals` | `process` | `platform` | `anvil.config` | `tests/test_config_registry.py` | runtime proposals dir |
| `ANVIL_RUN_AUTO_RECOVER` | `RUN_AUTO_RECOVER_ENABLED` | `bool` | `true` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | 非 workflow 的普通任务/回复/派遣 run 失败后的自动恢复。 |
| `ANVIL_RUN_AUTO_RECOVER_MAX_AGE_SECONDS` | `RUN_AUTO_RECOVER_MAX_AGE_SECONDS` | `float` | `86400.0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | run auto recover max age seconds |
| `ANVIL_RUN_AUTO_RECOVER_MAX_ATTEMPTS` | `RUN_AUTO_RECOVER_MAX_ATTEMPTS` | `int` | `3` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | run auto recover max attempts |
| `ANVIL_RUN_CAP_ENFORCE` | `RUN_CAP_ENFORCE` | `bool` | `true` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | v1.62 #13 运行上限（运行参数，不是预注册阈值）：提交时记录 git numstat； 每片 diff 行数或每任务总时长超限时升级人工，不硬失败。diff 上限初始 400 行 占位，试点阶段一按 P90 重算；0 表示不设上限。时长上限由试点阶段二基线算出， 算出前默认 0（只记录、不升级）。ANVIL_RUN_CAP_ENFORCE=0 时阶段一只记录不执行。 |
| `ANVIL_RUN_CHECKPOINT_RETENTION_DAYS` | `RUN_CHECKPOINT_RETENTION_DAYS` | `int` | `30` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | 终态 run 的 LangGraph checkpoints/writes 保留天数。 |
| `ANVIL_RUN_DEAD_GRACE_SECONDS` | `RUN_DEAD_GRACE_SECONDS` | `float` | `60.0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | 常驻进程已死亡但 run 仍卡在 running 的宽限期（秒）后强制转为 suspended， 让步骤看门狗可以续跑/判失败，避免永久占用该角色。 |
| `ANVIL_RUN_ID` | `RUN_ID` | `str` | `` | `agent` | `runtime` | `anvil.agentcli` | `tests/test_config_registry.py` | Agent 子进程 run id |
| `ANVIL_RUN_PHASE_STALL_SECONDS` | `RUN_PHASE_STALL_SECONDS` | `float` | `60.0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | run 卡在 projecting 的看门狗：编排器在 project→spawn 之间崩溃时，定期重新投递。 |
| `ANVIL_RUN_TIMEOUT` | `RUN_TIMEOUT_SECONDS` | `float` | `600.0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | 运行超时（秒）：monitor 对超过此时长仍 running 的 run 终止并标 failed（防 agent 卡死）。 |
| `ANVIL_RUN_TOKEN_BUDGET` | `RUN_TOKEN_BUDGET` | `int` | `0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | #369: 单 Run token 预算。0 = 关闭。试点上限按已完成 Run 的 P95 推导： 参考 workload 的 P95 ≈ 17.5M，取约 1.7 倍即 30M 作为首批试点上限。 |
| `ANVIL_RUN_TOKEN_BUDGET_MODE` | `RUN_TOKEN_BUDGET_MODE` | `choice` | `shadow` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | shadow（默认）：只写 warning/exceeded 审计；enforce：失败 Run、跳过自动恢复并 创建 l3_ops HumanTodo，由人决定提高预算或拆分 Slice。 |
| `ANVIL_RUN_TOKEN_BUDGET_WARN_RATIO` | `RUN_TOKEN_BUDGET_WARN_RATIO` | `float` | `0.8` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | run token budget warn ratio |
| `ANVIL_SANDBOX` | `SANDBOX_MODE` | `choice` | `enforce` | `process` | `sandbox` | `anvil.services.sandbox` | `tests/test_config_registry.py` | ---- v1.60 执行沙箱 --------------------------------------------------------- enforce：按平台首选后端（macOS Seatbelt / Windows 命名 Job）；host-unsafe：显式关闭沙箱。 |
| `ANVIL_SANDBOX_CANARY` | `SANDBOX_CANARY` | `bool` | `false` | `agent` | `sandbox` | `anvil.sandbox.canary` | `tests/test_config_registry.py` | 沙箱 canary 探测标记 |
| `ANVIL_SANDBOX_IMAGE` | `SANDBOX_IMAGE` | `str` | `anvil-toolchain:1.81.0` | `process` | `sandbox` | `anvil.services.sandbox` | `tests/test_config_registry.py` | sandbox image |
| `ANVIL_SANDBOX_INSTANCE_RETENTION_DAYS` | `SANDBOX_INSTANCE_RETENTION_DAYS` | `int` | `7` | `process` | `sandbox` | `anvil.services.sandbox` | `tests/test_config_registry.py` | sandbox instance retention days |
| `ANVIL_SANDBOX_IT` | `SANDBOX_IT` | `bool` | `false` | `test` | `sandbox` | `tests.test_sandbox_docker` | `tests/test_sandbox_docker.py` | Docker 严格档集成测试开关（ANVIL_SANDBOX_IT=1） |
| `ANVIL_SANDBOX_JOB_POLL_SECONDS` | `SANDBOX_JOB_POLL_SECONDS` | `float` | `2.0` | `process` | `sandbox` | `anvil.services.sandbox` | `tests/test_config_registry.py` | sandbox job poll seconds |
| `ANVIL_SANDBOX_JOB_RETENTION_DAYS` | `SANDBOX_JOB_RETENTION_DAYS` | `int` | `180` | `process` | `sandbox` | `anvil.services.sandbox` | `tests/test_config_registry.py` | sandbox job retention days |
| `ANVIL_SANDBOX_SAMPLE_INTERVAL_SECONDS` | `SANDBOX_SAMPLE_INTERVAL_SECONDS` | `float` | `20.0` | `process` | `sandbox` | `anvil.services.sandbox` | `tests/test_config_registry.py` | 资源 supervisor 采样节奏：每 tick 只采样一次进程表，15–30s 降低空闲 fork/ps 开销。 |
| `ANVIL_SANDBOX_SKIP_IMAGE_BUILD` | `SANDBOX_SKIP_IMAGE_BUILD` | `bool` | `false` | `process` | `sandbox` | `anvil.sandbox.backends.docker` | `tests/test_sandbox_docker.py` | 跳过严格档工具链镜像自动构建 |
| `ANVIL_SANDBOX_STANDARD_DISK_MIB` | `SANDBOX_STANDARD_DISK_MIB` | `int` | `20480` | `process` | `sandbox` | `anvil.services.sandbox` | `tests/test_config_registry.py` | sandbox standard disk mib |
| `ANVIL_SANDBOX_STANDARD_PIDS` | `SANDBOX_STANDARD_PIDS` | `int` | `256` | `process` | `sandbox` | `anvil.services.sandbox` | `tests/test_config_registry.py` | sandbox standard pids |
| `ANVIL_SANDBOX_STANDARD_RSS_MIB` | `SANDBOX_STANDARD_RSS_MIB` | `int` | `4096` | `process` | `sandbox` | `anvil.services.sandbox` | `tests/test_config_registry.py` | sandbox standard rss mib |
| `ANVIL_SANDBOX_STANDARD_TIMEOUT` | `SANDBOX_STANDARD_TIMEOUT` | `float` | `3600.0` | `process` | `sandbox` | `anvil.services.sandbox` | `tests/test_config_registry.py` | sandbox standard timeout |
| `ANVIL_SANDBOX_STRIP_ENV` | `SANDBOX_STRIP_ENV` | `csv_str` | `` | `process` | `sandbox` | `anvil.services.sandbox` | `tests/test_config_registry.py` | 追加剥离子 CLI 环境的宿主标记（逗号/空白分隔）；内置 Claude/Codex 清单见 sandbox/env.py 的 HOST_SESSION_ENV。 |
| `ANVIL_SCHEDULER_DISPATCH_MODE` | `SCHEDULER_DISPATCH_MODE` | `choice` | `plan` | `process` | `scheduler` | `anvil.services.dispatch_plan` | `tests/test_dispatch_plan.py` | #478：调度内核模式。plan=只读计划+单事务提交（默认）；shadow=旧调度实际执行并记录新旧决策差异；legacy=回退旧内联调度（回滚）。 |
| `ANVIL_SCHEDULER_INTERVAL` | `SCHEDULER_INTERVAL` | `float` | `5.0` | `process` | `scheduler` | `anvil.scheduler` | `tests/test_config_registry.py` | 后台调度器间隔（秒，design §6.1「每 5 秒扫描」）。 |
| `ANVIL_SCHEDULER_PHASE_WARN_MS` | `SCHEDULER_PHASE_WARN_MS` | `float` | `500.0` | `process` | `scheduler` | `anvil.scheduler` | `tests/test_config_registry.py` | v1.70 M0 可观测性：单个调度 phase 超过该毫秒数时写 warning；0 关闭告警。 |
| `ANVIL_SCHEDULER_RECONCILE_AUTO_REPAIR` | `SCHEDULER_RECONCILE_AUTO_REPAIR` | `bool` | `false` | `process` | `scheduler` | `anvil.scheduler` | `tests/test_config_registry.py` | v1.70 P2-1 / #164：对账 phase 稳态只读，漂移修复只能由 human 显式触发。 置 1 临时恢复旧版 tick 内自动修复（保留一个 release）。 |
| `ANVIL_SCHEDULER_SLOW_PHASE_INTERVAL` | `SCHEDULER_SLOW_PHASE_INTERVAL` | `float` | `15.0` | `process` | `scheduler` | `anvil.scheduler` | `tests/test_config_registry.py` | 低频治理/对账 phase 的节奏（秒）；monitor 与 created-run pump 不受限，仍每 tick 运行。 |
| `ANVIL_SCHEDULER_TICK_WARN_MS` | `SCHEDULER_TICK_WARN_MS` | `float` | `0.0` | `process` | `scheduler` | `anvil.scheduler` | `tests/test_config_registry.py` | #451: 总 tick 超过该毫秒数时写 warning；0 关闭告警（总耗时仍记录在 last_tick_ms）。 |
| `ANVIL_SESSION` | `SESSION` | `str` | `` | `agent` | `platform` | `anvil.agentcli` | `tests/test_config_registry.py` | Agent 子进程会话 token |
| `ANVIL_SHARED_LESSON_SOFT_CAP` | `SHARED_LESSON_SOFT_CAP` | `int` | `80` | `process` | `knowledge` | `anvil.services.knowledge` | `tests/test_config_registry.py` | 共享经验软阈值：只统计 approved + active + ready；达到后仅提示复审，不阻断批准。 |
| `ANVIL_SKIP_FULL_COPY` | `SKIP_FULL_COPY` | `bool` | `false` | `agent` | `sandbox` | `anvil.sandbox.jobs` | `tests/test_sandbox_jobs.py` | 沙箱任务跳过完整副本 |
| `ANVIL_SLOW_SQL_MS` | `SLOW_SQL_MS` | `float` | `0.0` | `process` | `platform` | `anvil.db.connection` | `tests/test_config_registry.py` | 慢 SQL 诊断开关（dev-only，默认关闭）：> 0 时记录超过该毫秒数的语句。 |
| `ANVIL_SLO_CONTEXT_PACKET_MAX_TOKENS` | `SLO_CONTEXT_PACKET_MAX_TOKENS` | `int` | `32000` | `process` | `platform` | `anvil.slo_metrics` | `tests/test_slo_metrics.py` | Context Packet 平均 token 告警上限（#491）。 |
| `ANVIL_SLO_CONTEXT_PACKET_P95_MS` | `SLO_CONTEXT_PACKET_P95_MS` | `float` | `500.0` | `process` | `platform` | `anvil.slo_metrics` | `tests/test_slo_metrics.py` | Context Packet 构建 p95 耗时告警阈值（毫秒，#491）。 |
| `ANVIL_SLO_FRONTEND_ERROR_RATE_MAX` | `SLO_FRONTEND_ERROR_RATE_MAX` | `float` | `0.05` | `process` | `platform` | `anvil.slo_metrics` | `tests/test_slo_metrics.py` | 前端请求链路错误率告警上限（#491）。 |
| `ANVIL_SLO_FRONTEND_P95_MS` | `SLO_FRONTEND_P95_MS` | `float` | `1000.0` | `process` | `platform` | `anvil.slo_metrics` | `tests/test_slo_metrics.py` | 前端请求链路 p95 耗时告警阈值（毫秒，#491）。 |
| `ANVIL_SLO_HUMAN_WAIT_MAX_HOURS` | `SLO_HUMAN_WAIT_MAX_HOURS` | `float` | `24.0` | `process` | `platform` | `anvil.slo_metrics` | `tests/test_slo_metrics.py` | 开放人工等待最长时长告警阈值（小时，#491）。 |
| `ANVIL_SLO_LEASE_FENCE_VIOLATIONS_MAX` | `SLO_LEASE_FENCE_VIOLATIONS_MAX` | `int` | `0` | `process` | `platform` | `anvil.slo_metrics` | `tests/test_slo_metrics.py` | lease fence/owner 违规告警上限（#491）。 |
| `ANVIL_SLO_QUEUE_MAX_DEPTH` | `SLO_QUEUE_MAX_DEPTH` | `int` | `100` | `process` | `platform` | `anvil.slo_metrics` | `tests/test_slo_metrics.py` | 投递队列深度告警上限（#491）。 |
| `ANVIL_SLO_QUEUE_MAX_WAIT_SECONDS` | `SLO_QUEUE_MAX_WAIT_SECONDS` | `float` | `300.0` | `process` | `platform` | `anvil.slo_metrics` | `tests/test_slo_metrics.py` | 队列最长等待秒数告警阈值（#491）。 |
| `ANVIL_SLO_RECOVERY_MTTR_SECONDS_MAX` | `SLO_RECOVERY_MTTR_SECONDS_MAX` | `float` | `1800.0` | `process` | `platform` | `anvil.slo_metrics` | `tests/test_slo_metrics.py` | 恢复 MTTR 告警上限（秒，#491）。 |
| `ANVIL_SLO_RECOVERY_SUCCESS_RATE_MIN` | `SLO_RECOVERY_SUCCESS_RATE_MIN` | `float` | `0.5` | `process` | `platform` | `anvil.slo_metrics` | `tests/test_slo_metrics.py` | 恢复成功率最低告警阈值（#491）。 |
| `ANVIL_SLO_SCHEDULER_PHASE_FAILURES_MAX` | `SLO_SCHEDULER_PHASE_FAILURES_MAX` | `int` | `0` | `process` | `platform` | `anvil.slo_metrics` | `tests/test_slo_metrics.py` | 调度 phase 累计失败数告警阈值（#491）。 |
| `ANVIL_SLO_SCHEDULER_PHASE_P95_MS` | `SLO_SCHEDULER_PHASE_P95_MS` | `float` | `500.0` | `process` | `platform` | `anvil.slo_metrics` | `tests/test_slo_metrics.py` | 调度 phase p95 耗时告警阈值（毫秒，#491）。 |
| `ANVIL_SLO_SCHEDULER_TICK_P95_MS` | `SLO_SCHEDULER_TICK_P95_MS` | `float` | `5000.0` | `process` | `platform` | `anvil.slo_metrics` | `tests/test_slo_metrics.py` | 调度 tick p95 耗时告警阈值（毫秒，#491）。 |
| `ANVIL_SQLITE_CACHE_SIZE` | `SQLITE_CACHE_SIZE` | `int` | `-2000` | `process` | `platform` | `anvil.db.connection` | `tests/test_config_registry.py` | #446 内存边界：请求连接走进程级有界连接池（默认 8 条），每条连接的小页缓存 与 mmap 默认收紧，避免并发请求把 RSS 放大到 GB 级。负数表示 KiB （-2000 ≈ 2 MiB 页缓存）；回滚旧行为可设 ANVIL_SQLITE_CACHE_SIZE=-20000 与 ANVIL_SQLITE_MMAP_SIZE=268435456。 |
| `ANVIL_SQLITE_MMAP_SIZE` | `SQLITE_MMAP_SIZE` | `int` | `0` | `process` | `platform` | `anvil.db.connection` | `tests/test_config_registry.py` | 内存映射上限（字节）；0 关闭。只在文件库上设置。 |
| `ANVIL_SQLITE_PATH` | `SQLITE_PATH` | `path` | `<DATA_DIR>/anvil.db` | `process` | `platform` | `anvil.config` | `tests/test_config_registry.py` | sqlite path |
| `ANVIL_SQLITE_SYNC` | `SQLITE_SYNC` | `choice` | `NORMAL` | `process` | `platform` | `anvil.db.connection` | `tests/test_config_registry.py` | v1.70 P1-1 连接级 PRAGMA（#151）。WAL + NORMAL 在崩溃时可能丢最后一个事务， 但不损坏数据库；需要更强持久性时设 ANVIL_SQLITE_SYNC=FULL 换回每次 commit fsync。 |
| `ANVIL_SSE_QUEUE_MAX` | `SSE_QUEUE_MAX_SIZE` | `int` | `256` | `process` | `scheduler` | `anvil.scheduler` | `tests/test_config_registry.py` | SSE 事件驱动（v1.70 P1-4 / #156）：每订阅有界队列；tick 仅在状态变化时发布， 空闲时按该间隔兜底发布一次，兼容仍在按 tick 刷新的客户端。 |
| `ANVIL_SSE_TICK_FALLBACK` | `SSE_TICK_FALLBACK_SECONDS` | `float` | `30.0` | `process` | `scheduler` | `anvil.scheduler` | `tests/test_config_registry.py` | sse tick fallback seconds |
| `ANVIL_STARVATION_ALERT_SECONDS` | `STARVATION_ALERT_SECONDS` | `float` | `120.0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | 委派被治理闸门阻塞超过该阈值后，升级为可见 inbox/mention 告警。 |
| `ANVIL_STEP_IDLE_NUDGE_SECONDS` | `STEP_IDLE_NUDGE_SECONDS` | `float` | `120.0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | 空闲挂起的步骤 run（agent 结束 turn 但步骤仍未提交）很快就补一次继续， 不必等满 10 分钟；等待人类/外部工作的挂起不走这条路径。 #370：30 秒会把「仍在正常推进」的步骤也频繁唤醒，放宽到 120 秒。 |
| `ANVIL_STEP_LESS_RESERVE_RUNTIME` | `STEP_LESS_RESERVE_RUNTIME` | `int` | `1` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | A5/A8: reserve execution slots for workflow step runs so background step-less runs (mentions, reminders, planning) cannot fill the runtime/system pools and starve pending steps. Applied only to step-less admission; caps <= 1 are never reduced to zero. |
| `ANVIL_STEP_LESS_RESERVE_SYSTEM` | `STEP_LESS_RESERVE_SYSTEM` | `int` | `1` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | step less reserve system |
| `ANVIL_STEP_MAX_NUDGES` | `STEP_MAX_NUDGES` | `int` | `3` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | step max nudges |
| `ANVIL_STEP_NUDGE_SECONDS` | `STEP_NUDGE_SECONDS` | `float` | `600.0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | 工作流步骤停滞看门狗：步骤 run 挂起且无活动超过阈值 → 唤醒角色续跑；超过次数后交给自动恢复。 |
| `ANVIL_STEP_TOKEN_BUDGET` | `STEP_TOKEN_BUDGET` | `int` | `0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | #376: 聚合预算。0 = 关闭。SLICE 级按 (task_id, step_id) 汇总所有 Run； LOGICAL_STEP 级按 (task_id, loop_id, body_step_id) 汇总所有 Cycle。 模式可独立于单 Run：默认沿用 RUN_TOKEN_BUDGET_MODE（shadow → enforce）。 |
| `ANVIL_STEP_TOKEN_BUDGET_MODE` | `STEP_TOKEN_BUDGET_MODE` | `choice` | `shadow` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | step token budget mode |
| `ANVIL_STEP_TOKEN_BUDGET_WARN_RATIO` | `STEP_TOKEN_BUDGET_WARN_RATIO` | `float` | `0.8` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | step token budget warn ratio |
| `ANVIL_STEP_WAKE_BUDGET` | `STEP_WAKE_BUDGET` | `int` | `6` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | #370：步骤级总唤醒预算。每次 watchdog nudge 记 1 个唤醒，每次自动恢复记 STEP_MAX_NUDGES 个（恢复会重开一次尝试）。预算 = nudge_count + recovery_count * STEP_MAX_NUDGES；在再 nudge / 再恢复之前检查，超限则用 非可重试的 step_wake_budget_exhausted 失败步骤、升级一次人工，此后不再 nudge 或自动恢复。<=0 关闭预算；ANVIL_STEP_WAKE_BUDGET_ENFORCE=0 回滚整个 新行为（保留旧的 nudge/恢复上限）。 |
| `ANVIL_STEP_WAKE_BUDGET_ENFORCE` | `STEP_WAKE_BUDGET_ENFORCE` | `bool` | `true` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | step wake budget enforce |
| `ANVIL_SUSPENDED_IDLE_MAX_SUSPENDS` | `SUSPENDED_IDLE_MAX_SUSPENDS` | `int` | `3` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | P6: step-less run repeatedly suspended idle without new messages is abandoned after this many consecutive idle suspensions (0 disables). |
| `ANVIL_SUSPENDED_IDLE_RUN_TTL_SECONDS` | `SUSPENDED_IDLE_RUN_TTL_SECONDS` | `float` | `86400.0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | 活跃任务上无步骤的 suspended/idle reply/mention run 的有界 TTL：超时终态化为 abandoned（不物理删除，排除 waiting_human/clarify/step run）。 |
| `ANVIL_TASK_CONTEXT_BUDGET_TOKENS` | `TASK_CONTEXT_BUDGET_TOKENS` | `int` | `200000` | `process` | `context` | `anvil.services.context_engine` | `tests/test_config_registry.py` | task context budget tokens |
| `ANVIL_TASK_DELETE_CLEANUP_MAX_ATTEMPTS` | `TASK_DELETE_CLEANUP_MAX_ATTEMPTS` | `int` | `3` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | task delete cleanup max attempts |
| `ANVIL_TASK_DURATION_CAP_SECONDS` | `TASK_DURATION_CAP_SECONDS` | `float` | `0.0` | `process` | `task` | `anvil.services.task_workspace` | `tests/test_config_registry.py` | task duration cap seconds |
| `ANVIL_TASK_ID` | `TASK_ID` | `str` | `` | `agent` | `runtime` | `anvil.agentcli` | `tests/test_config_registry.py` | Agent 子进程任务 id |
| `ANVIL_TASK_WORKSPACES_DIR` | `TASK_WORKSPACES_DIR` | `path` | `<DATA_DIR>/task-workspaces` | `process` | `platform` | `anvil.config` | `tests/test_config_registry.py` | 任务数据存储（与知识库完全分开）。task_workspaces 表 + 每任务目录。 |
| `ANVIL_TASK_WORKSPACE_RETENTION_DAYS` | `TASK_WORKSPACE_RETENTION_DAYS` | `int` | `30` | `process` | `task` | `anvil.services.task_workspace` | `tests/test_config_registry.py` | task workspace retention days |
| `ANVIL_TECHNICAL_FAILURE_FRESH_CONTEXT` | `TECHNICAL_FAILURE_FRESH_CONTEXT` | `bool` | `true` | `process` | `platform` | `anvil.config` | `tests/test_config_registry.py` | v1.87 #368：技术失败（超时/进程丢失/环境错误/崩溃/供应商错误）在重试前清空该 Slice 的 Native Session，并注入 ≤500 token 的结构化失败注记；人工驳回/返工/澄清 保留原会话，后端重启（system_restart）不算 agent 失败。默认开启，设 0 可回滚到 旧行为（沿用原会话重试，不注入技术失败注记）。 |
| `ANVIL_TEST_AUTH` | `TEST_AUTH` | `bool` | `false` | `process` | `platform` | `anvil.config` | `tests/test_config_registry.py` | 测试鉴权旁路；ANVIL_TEST_AUTH=1 开启 |
| `ANVIL_TOKEN` | `TOKEN` | `str` | `` | `agent` | `platform` | `anvil.agentcli` | `tests/test_config_registry.py` | Agent 子进程角色会话 token |
| `ANVIL_TOKEN_FILE` | `TOKEN_FILE` | `path` | `` | `process` | `platform` | `anvil.agentcli` | `tests/test_config_registry.py` | 角色 token 文件覆盖（CLI） |
| `ANVIL_USER_RUNTIMES_DIR` | `USER_RUNTIMES_DIR` | `path` | `<USER_RUNTIMES_DIR>` | `process` | `platform` | `anvil.config` | `tests/test_config_registry.py` | user runtimes dir |
| `ANVIL_UTILITY_EFFORT` | `UTILITY_EFFORT` | `str` | `low` | `process` | `tooling` | `anvil.services.issue_tracker` | `tests/test_config_registry.py` | 一次性辅助调用的思考强度 / 模型 / 单次预算（美元）。保守默认：low effort， 不覆盖模型，不设预算（<=0 表示不传 --max-budget-usd）。 |
| `ANVIL_UTILITY_MAX_BUDGET_USD` | `UTILITY_MAX_BUDGET_USD` | `float` | `0.0` | `process` | `tooling` | `anvil.services.issue_tracker` | `tests/test_config_registry.py` | utility max budget usd |
| `ANVIL_UTILITY_MODEL` | `UTILITY_MODEL` | `str` | `` | `process` | `tooling` | `anvil.services.issue_tracker` | `tests/test_config_registry.py` | utility model |
| `ANVIL_UTILITY_TIMEOUT` | `UTILITY_TIMEOUT_SECONDS` | `float` | `120.0` | `process` | `tooling` | `anvil.services.issue_tracker` | `tests/test_config_registry.py` | Utility LLM 调用（AI 生成画像/角色）经默认 CLI 运行时执行；同步请求的超时（秒）。 |
| `ANVIL_VERIFY_CLAUDE_BIN` | `VERIFY_CLAUDE_BIN` | `path` | `claude` | `test` | `platform` | `scripts.verify_subagent_hint` | `tests/test_config_registry.py` | 真实运行时验证脚本的 CLI 路径 |
| `ANVIL_VERIFY_KEEP` | `VERIFY_KEEP` | `bool` | `false` | `test` | `platform` | `scripts.verify_subagent_hint` | `tests/test_config_registry.py` | 真实运行时验证脚本保留临时目录 |
| `ANVIL_VERIFY_MODEL` | `VERIFY_MODEL` | `str` | `` | `test` | `platform` | `scripts.verify_subagent_hint` | `tests/test_config_registry.py` | 真实运行时验证脚本模型别名 |
| `ANVIL_VERIFY_TIMEOUT` | `VERIFY_TIMEOUT` | `int` | `240` | `test` | `platform` | `scripts.verify_subagent_hint` | `tests/test_config_registry.py` | 真实运行时验证脚本超时（秒） |
| `ANVIL_WAKE_REQUEST_LEASE_SECONDS` | `WAKE_REQUEST_LEASE_SECONDS` | `float` | `120.0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | 唤醒队列在 processing 状态的租约：调度器崩溃后超过该时长重新排队。 |
| `ANVIL_WAKE_REQUEST_MAX_ATTEMPTS` | `WAKE_REQUEST_MAX_ATTEMPTS` | `int` | `24` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | 目标仍 running/pump 失败时的最大重试次数；超过后保留 wake_note 并放弃本次请求。 |
| `ANVIL_WORKFLOW_LOCK_PREPARE_OUTSIDE` | `WORKFLOW_LOCK_PREPARE_OUTSIDE` | `bool` | `true` | `process` | `workflow` | `anvil.services.workflow` | `tests/test_config_registry.py` | v1.70 P1-6 / #162：把只读准备（git/文件系统校验等）移到全局锁外执行。 置 0 回到旧的“锁内校验+写”路径，用于回退与前后对比基准。 |
| `ANVIL_WORKFLOW_LOCK_SCOPE` | `WORKFLOW_LOCK_SCOPE` | `choice` | `task` | `process` | `workflow` | `anvil.services.workflow` | `tests/test_config_registry.py` | #186/#187：生命周期锁的进程内作用域。task = 按 task_id 分桶，无关任务可并行， 跨进程 per-task DB lease 不变（v1.71 默认）；global = 单个进程级锁 （v1.70 行为，保留一个 release 作为显式回退）。 |
| `ANVIL_WORKFLOW_LOCK_TTL` | `WORKFLOW_LOCK_TTL_SECONDS` | `float` | `120.0` | `process` | `workflow` | `anvil.services.workflow` | `tests/test_config_registry.py` | workflow 生命周期锁：task 级互斥，覆盖 advance/apply/finalize/create 等跨进程写路径。 |
| `ANVIL_WORKFLOW_LOCK_WARN_MS` | `WORKFLOW_LOCK_WARN_MS` | `float` | `0.0` | `process` | `workflow` | `anvil.services.workflow` | `tests/test_config_registry.py` | v1.70 P1-6 / #162：生命周期临界区超过该毫秒数时写 warning；0 关闭告警。 |
| `ANVIL_WORKSPACE_LEASE_WAIT` | `WORKSPACE_LEASE_WAIT_SECONDS` | `float` | `600.0` | `process` | `runtime` | `anvil.services.runtime` | `tests/test_config_registry.py` | 任务工作区单写租约：另一个角色的回合占用工作区时，本角色最多等待多久 再放弃本次投递（租约本身由各角色进程在回合结束时释放）。 |
| `ANVIL_WORK_QUEUE_LEASE_SECONDS` | `WORK_QUEUE_LEASE_SECONDS` | `float` | `60.0` | `process` | `runtime` | `anvil.services.work_queue` | `tests/test_work_queue.py` | #487: unified durable work-queue lease/heartbeat TTL for background jobs, run deliveries and wake requests (claim token + fence + lease). |
| `ANVIL_WSL_DISTRO` | `SANDBOX_WSL_DISTRO` | `str` | `None` | `process` | `sandbox` | `anvil.services.sandbox` | `tests/test_config_registry.py` | sandbox wsl distro |

## Runtime feature flags / 功能开关（feature registry）

功能开关可在「工具治理 → 功能开关」中热切换并持久化到 `settings`；环境变量只提供默认值。

| Key | 环境变量 | 默认 | 作用域 | 分类 | Owner | Consumer | Test | 摘要 |
|---|---|---|---|---|---|---|---|---|
| `aux_fresh_context` | `ANVIL_AUX_FRESH_CONTEXT` | `true` | `runtime` | `context` | `context` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 每日复盘、提醒、lesson/note 补齐等无任务 Run 各自使用 aux:<run_id> 短会话。 |
| `channel_knowledge` | `ANVIL_CHANNEL_KNOWLEDGE` | `false` | `runtime` | `knowledge` | `knowledge` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 让绑定频道的任务在上下文与规划阶段读取频道知识。 |
| `cindy_clarification` | `ANVIL_CINDY_CLARIFICATION` | `true` | `runtime` | `workflow` | `workflow` | `anvil.services.features` | `tests/api/test_feature_flags.py` | Cindy 首次规划任务前先澄清意图、确认任务简报与流程强度。 |
| `context_manifest` | `ANVIL_CONTEXT_MANIFEST` | `true` | `runtime` | `context` | `context` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 记录每次上下文注入了哪些知识、来源和字符数。 |
| `daily_review` | `ANVIL_DAILY_REVIEW` | `true` | `runtime` | `context` | `knowledge` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 为所有启用角色自动创建并触发每日复盘 reminder。 |
| `daily_review_activity_gate` | `ANVIL_DAILY_REVIEW_ACTIVITY_GATE` | `true` | `runtime` | `context` | `knowledge` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 角色最近 lookback 内无 Run/活动/笔记时跳过当次每日复盘。 |
| `db_pool` | `ANVIL_DB_POOL` | `true` | `runtime` | `rollback` | `platform` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 请求连接默认复用进程级有界连接池；关闭回滚为逐连接直开。 |
| `deferred_projection` | `ANVIL_DEFERRED_PROJECTION` | `true` | `runtime` | `context` | `context` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 持久会话在实际投递前才写 CLAUDE.md，避免任务间互相覆盖。 |
| `dispatch_auto_from_mention` | `ANVIL_DISPATCH_AUTO_FROM_MENTION` | `false` | `runtime` | `collaboration` | `dispatch` | `anvil.services.features` | `tests/api/test_feature_flags.py` | Agent 间 @ 判定为独立工作时自动创建派遣子任务；关闭则退回当前 task 回复 run。 |
| `experience_capture` | `ANVIL_EXPERIENCE_CAPTURE` | `true` | `runtime` | `knowledge` | `knowledge` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 任务完成、失败、返工或评审驳回时，自动生成待审批知识草稿。 |
| `history_retention` | `ANVIL_HISTORY_RETENTION` | `true` | `runtime` | `rollback` | `runtime` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 按保留期清理过期历史、终态队列表/后台作业与孤儿文件。 |
| `history_retention_analyze` | `ANVIL_HISTORY_RETENTION_ANALYZE` | `true` | `runtime` | `rollback` | `runtime` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 清理后执行 ANALYZE/PRAGMA optimize 更新查询计划统计。 |
| `history_retention_vacuum` | `ANVIL_HISTORY_RETENTION_VACUUM` | `true` | `runtime` | `rollback` | `runtime` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 清理后执行 SQLite 增量 VACUUM 回收空闲页；关闭只删除不整理。 |
| `jit_memory_tiers` | `ANVIL_JIT_MEMORY_TIERS` | `false` | `runtime` | `context` | `context` | `anvil.services.features` | `tests/api/test_feature_flags.py` | notes/lessons/频道/任务/主题知识改为 L0–L3 分层与 top-k 指针注入。 |
| `knowledge_harvest_reminder` | `ANVIL_KNOWLEDGE_HARVEST_REMINDER` | `true` | `runtime` | `knowledge` | `knowledge` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 任务 done 后自动提醒 Cindy 收割任务/主题/频道知识。 |
| `knowledge_llm_cleaning` | `ANVIL_KNOWLEDGE_LLM_CLEANING` | `false` | `runtime` | `knowledge` | `knowledge` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 人工按需把 proposed 知识卡整理成“场景/效果/证据”结构。 |
| `knowledge_repos` | `ANVIL_KNOWLEDGE_REPOS` | `true` | `runtime` | `knowledge` | `knowledge` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 建任务时自动识别并绑定主题知识库；低相关时创建任务级知识库。 |
| `lesson_consolidation_enforce` | `ANVIL_LESSON_CONSOLIDATION_ENFORCE` | `true` | `runtime` | `knowledge` | `knowledge` | `anvil.services.features` | `tests/test_lesson_consolidation_flag.py` | 自动合并/替换相似经验并自动批准无歧义新卡；关闭则只审计（shadow）。 |
| `loop_carry_summary` | `ANVIL_LOOP_CARRY_SUMMARY` | `false` | `runtime` | `context` | `context` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 跨 Cycle 只交接上一 Cycle 同一 Logical Step 的 ≤500 token 摘要与证据指针。 |
| `planning_v2` | `ANVIL_PLANNING_V2` | `true` | `runtime` | `context` | `workflow` | `anvil.services.features` | `tests/api/test_feature_flags.py` | Cindy 使用模板化协议、单次上下文包、loop v2 与运行时切片。 |
| `projection_stable_only` | `ANVIL_PROJECTION_STABLE_ONLY` | `false` | `runtime` | `context` | `context` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 指令文件只保留会话内稳定的 L0 前缀，易变知识改由消息投递。 |
| `recitation` | `ANVIL_RECITATION` | `false` | `runtime` | `context` | `context` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 每次唤醒在上下文末尾注入 5 行进度便签（目标/已完成/下一步/阻塞/文件）。 |
| `restart_recovery_recurring` | `ANVIL_RESTART_RECOVERY_RECURRING` | `true` | `runtime` | `rollback` | `platform` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 后端重启后被跳过的 run 在后续 tick 继续恢复；关闭回到一次性启动恢复。 |
| `role_evaluation_human` | `ANVIL_ROLE_EVALUATION_HUMAN` | `false` | `runtime` | `evolution` | `rsi` | `anvil.services.features` | `tests/api/test_feature_flags.py` | done 任务详情提供可选的人工采纳/调整/跳过，不覆盖系统分与任务状态。 |
| `role_evaluation_rsi_evidence` | `ANVIL_ROLE_EVALUATION_RSI_EVIDENCE` | `false` | `runtime` | `evolution` | `rsi` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 把脱敏的执行评价聚合接入 RSI evidence 与 rsi show；默认关闭。 |
| `role_evaluation_ui` | `ANVIL_ROLE_EVALUATION_UI` | `false` | `runtime` | `evolution` | `rsi` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 任务详情展示各角色系统执行评分，角色页展示聚合与趋势；不做排行榜。 |
| `role_rsi` | `ANVIL_ROLE_RSI` | `true` | `runtime` | `evolution` | `rsi` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 角色 RSI 总开关：从任务中复盘、积累经验并产生演进候选。 |
| `role_rsi_auto_rollback` | `ANVIL_ROLE_RSI_AUTO_ROLLBACK` | `true` | `runtime` | `evolution` | `rsi` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 晋级后观察窗内表现变差时，自动回到上一批准版本。 |
| `role_rsi_autonomous_knowledge` | `ANVIL_ROLE_RSI_AUTONOMOUS_KNOWLEDGE` | `false` | `runtime` | `evolution` | `rsi` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 允许 RSI 把成功任务的经验直接写成角色私有经验卡。 |
| `role_rsi_eval_baseline_cache` | `ANVIL_ROLE_RSI_EVAL_BASELINE_CACHE` | `true` | `runtime` | `evolution` | `rsi` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 同一 baseline 套件在多个候选间只重放一次；候选重放永不缓存。 |
| `role_rsi_lock_strategy` | `ANVIL_ROLE_RSI_LOCK_STRATEGY` | `false` | `runtime` | `evolution` | `rsi` | `anvil.services.features` | `tests/api/test_feature_flags.py` | agent 不能直接改 instruction/principles，只能提候选。 |
| `role_rsi_reflection` | `ANVIL_ROLE_RSI_REFLECTION` | `true` | `runtime` | `evolution` | `rsi` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 让角色在空闲窗口复盘近期任务，生成候选与经验。 |
| `role_rsi_rubric_judge` | `ANVIL_ROLE_RSI_RUBRIC_JUDGE` | `false` | `runtime` | `evolution` | `rsi` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 没有确定性验收时，用固定评分器给出诊断。 |
| `role_rsi_strategy_publishing` | `ANVIL_ROLE_RSI_STRATEGY_PUBLISHING` | `false` | `runtime` | `evolution` | `rsi` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 允许把 Strategy 候选/直写发布到生产；默认关闭。 |
| `runtime_proposal_detector` | `ANVIL_RUNTIME_PROPOSAL_DETECTOR` | `false` | `runtime` | `evolution` | `rsi` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 系统巡检员：扫描运行时健康和失败 run，自动创建 draft。 |
| `runtime_proposals` | `ANVIL_RUNTIME_PROPOSALS` | `true` | `runtime` | `evolution` | `rsi` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 把角色遇到的运行时问题整理成给人类执行的修复提案。 |
| `sandbox` | `ANVIL_SANDBOX_ENABLED` | `true` | `runtime` | `security` | `sandbox` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 角色执行与 PoC 运行使用 OS 级沙箱边界。 |
| `scheduler_plan_commit` | `ANVIL_SCHEDULER_PLAN_COMMIT` | `true` | `runtime` | `rollback` | `scheduler` | `anvil.services.features` | `tests/test_rollback_flags.py` | 默认走只读 dispatch plan + 单事务 commit；关闭回退旧内联调度（回滚）。 |
| `sse_event_driven` | `ANVIL_SSE_EVENT_DRIVEN` | `true` | `runtime` | `rollback` | `scheduler` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 有界队列、按状态变化发布；关闭回到每 5 秒无条件广播。 |
| `strict_state_cas` | `ANVIL_STRICT_STATE_CAS` | `true` | `runtime` | `rollback` | `platform` | `anvil.services.features` | `tests/api/test_feature_flags.py` | run/task 状态迁移必须命中允许的来源状态；关闭回到旧的无守卫写入。 |
| `task_knowledge` | `ANVIL_TASK_KNOWLEDGE` | `true` | `runtime` | `knowledge` | `knowledge` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 把当前任务的任务共享知识注入角色上下文。 |
| `task_workspace` | `ANVIL_TASK_WORKSPACE` | `true` | `runtime` | `workspace` | `task` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 每个任务使用独立目录，隔离代码、产物和任务级知识草稿。 |
| `task_workspace_cleanup` | `ANVIL_TASK_WORKSPACE_CLEANUP` | `true` | `runtime` | `workspace` | `task` | `anvil.services.features` | `tests/api/test_feature_flags.py` | 按保留天数清理已归档任务的工作空间，活跃任务永不清理。 |

## 已移除的 shadow / no-op / deprecated 开关

以下键在 v1.88.0 已删除；启动校验会拒绝它们并给出迁移提示，持久化的旧 `feature.*` 覆盖会在启动时安全清理。

| 环境变量 | 迁移说明 |
|---|---|
| `ANVIL_DISPATCH_CIRCUIT_BREAKER` | removed in v1.88.0: dispatch circuit decisions are always enforced (provider quota/rate-limit and transient task/role circuits). Delete the variable and the persisted feature.dispatch_circuit_breaker row. |
| `ANVIL_INTERRUPT_POLICY_MENTION_ENFORCE` | removed in v1.88.0: L2 mention interrupt governance is always on (non-gating help becomes notify/local recovery/peer negotiation; L1 gates never downgrade). Delete the variable. |
| `ANVIL_INTERRUPT_POLICY_REPLAN_ENFORCE` | removed in v1.88.0: L2 replan interrupt governance is always on (reversible retries stay local; weakening replans stay human gates). Delete the variable. |
| `ANVIL_INTERRUPT_POLICY_REVISION_ENFORCE` | removed in v1.88.0: L2 workflow-revision interrupt governance is always on (local replan handles pure appends; destructive changes stay human gates). Delete the variable. |
| `ANVIL_INTERRUPT_POLICY_SLICE_DECISION_ENFORCE` | removed in v1.88.0: this switch was a deprecated no-op; --decision is always an L1 human gate. Delete the variable. |
| `ANVIL_ROLE_RSI_EVALUATION` | removed in v1.88.0: compatibility no-op; evaluation follows the RSI master switch and auto-enqueue is controlled by ANVIL_ROLE_RSI_EVAL_AUTO. Delete the variable and the persisted feature.role_rsi_evaluation row. |
| `ANVIL_ROLE_RSI_REPLAY_L2` | removed in v1.88.0: reserved no-op switch; hidden replay evaluation is controlled by ANVIL_ROLE_RSI_EVAL_AUTO. Delete the variable and the persisted feature.role_rsi_replay_l2 row. |
| `ANVIL_HUMAN_TODO_WRITE` | removed in v1.88.0: no-op test switch (never read by the backend). Delete the variable. |
| `ANVIL_ACCEPTANCE_STEP` | removed in v1.88.0 (#481): accepts_task dual path is removed; acceptance is unified as independent verifier acceptance + human final review. Delete the variable and the persisted feature.acceptance_step row. |
| `ANVIL_CONTEXT_PACKET_V18X` | removed in v1.88.0 (#494): v1.8x Context Packet is the only context collection path; the compatibility no-op switch was removed. Delete the variable. |
| `ANVIL_CONTEXT_ASSEMBLER_V2` | removed in v1.88.0 (#494): compatibility no-op; the canonical Context Packet replaced the legacy CIC/WakePacket fallback. Delete the variable. |
| `ANVIL_WARM_DELTA_GENERIC` | removed in v1.88.0 (#494): compatibility no-op; generic warm wakes always use the canonical delta delivery path. Delete the variable. |
| `ANVIL_CHANNEL_KNOWLEDGE_PLANNING_CHARS` | removed in v1.88.0 (#494): unused dead config (no runtime consumer). Delete the variable. |

已移除的持久化功能开关：

- `feature.dispatch_circuit_breaker` — removed in v1.88.0: dispatch circuit decisions are always enforced; delete the feature.dispatch_circuit_breaker setting.
- `feature.role_rsi_evaluation` — removed in v1.88.0: compatibility no-op; delete the feature.role_rsi_evaluation setting.
- `feature.role_rsi_replay_l2` — removed in v1.88.0: reserved no-op; delete the feature.role_rsi_replay_l2 setting.
- `feature.acceptance_step` — removed in v1.88.0 (#481): accepts_task dual path is removed; delete the feature.acceptance_step setting.
- `feature.clarify_ledger_ui` — removed legacy UI switch: clarification ledger details are always available; delete the feature.clarify_ledger_ui setting.
