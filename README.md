# Anvil · 本地多 Agent 编排系统

> 作者 / 维护者：ikaruga 00818083

Anvil 是一个**单机、单用户**的多 Agent 编排服务：把你本机已安装的 CLI Agent（Claude Code、Codex CLI、Gemini CLI 等）抽象成长期存在的**角色**；Cindy 先澄清意图、再规划工作流，角色执行步骤，人类在关键节点审批。数据、记忆和日志都留在本机。

- **后端**：FastAPI + SQLite（WAL）+ 文件系统
- **前端**：React + TypeScript + Vite
- **Agent CLI**：`anvil`，Agent 在自己的工具循环里调用它上报状态
- **地址**：`http://127.0.0.1:7317`（仅回环）
- **当前版本**：v1.88.0（v1.88.0 架构优化：v1.8x Slice 单一事实源、Lane 失败屏障与统一 durable recovery、Template→Meeple→Workflow 主链路、Split Plan-only、Wait Catalog、独立 verifier 与 ReworkPacket、canonical Context Packet、typed config registry、生成式 API/模块文档、前端模块化与 CI 质量门禁；此前 v1.8x 执行模型：显式 Slice/Cycle/Loop、离线 v4→v5 转换、canonical 读模型、Context Packet/CIC、证据与发布；v1.81 增加验收落点检查、简报版本过期检测与等待人工的 workflow 保护；1.81.1–1.81.4 修复决策返工上限、委派工单去重与图谱中的运行期委派展示；1.81.5 增加「待人工确认」派生态、显式验收步骤与终止恢复；1.81.6 优化任务大厅卡片密度、列头冻结与状态胶囊，并修复人类团队任务提交收口；1.81.7 将收件箱 16 类待办收敛为筛选桶并按任务分组；1.81.8 将 @human 默认为仅通知，新增收件箱「通知」区与手动已阅，需要回复时使用 `--need-reply`，并让任意角色的问题块都能点选/文字回复；v1.82 引入提及意图（notify/ask/decide）与 @human 生命周期，v1.83 实施 HITL 治理：人工待办统一模型与 HTTP 面、证据信任边界、finding 纠错/返工闭环、动态权限矩阵、SLA 提醒与打断必要性再定位；1.83.2 引入提及投递（频道式一条消息、多收件人 delivery 状态机、线程回复与消息级编辑/撤回；v1.83.3 增加交付契约、完整性门禁与目录浏览；1.83.4 修复 loop/静态切片展开时交付声明丢失，并将运行时投影的 `.mcp.json` 排除出提交 diff；1.83.5 将收件箱接入 HumanTodo：治理审批、委派合并、RSI/runtime 状态过滤与 L3 分流；1.83.6 将「是否在等人类」的 S1–S8 信号收敛为单一信号表，标量与批量读模型共用同一份优先级；1.83.7 让 Slice canonical 进度成为唯一读源，readiness 按步骤修复陈旧 Slice 行，镜像写入可自愈并覆盖所有工作单元；1.83.8 将委派/派遣结果只回发布者上下文，人类仅在父 slice 的 gate/验收看到汇总，并修复 HITL 等待期间的唤醒丢失与派遣回切失败；1.83.9 将人类收件箱硬切换为 HumanTodo 单一事实源，删除旧 collector，并在启动与每轮 reconcile 物化待办；v1.84 引入共享经验整合（fingerprint/dedup_key 身份、自动去重/合并/supersede、例外队列与每小时 pool job；1.84.1 增加稀疏候选索引与 exact identity 窗口修复，统一 lesson identity/scorer，补齐经验整合例外的人工闭环（合并、保留分开），并提供动态 enforce 开关与自动批准计数；1.85 引入角色执行评价；1.85.1 引入发布快照与 workflow 版本固定、unpinned 证据隔离、审批摘要绑定、真实任务晋级 suite、知识检索边界与四个独立 kill switch；1.85.2 引入澄清记录，让每轮 grill 的问题、回答与简报变化可归因，确认前展示假设/风险变化，并增加 strict 覆盖警告与任务级指标；1.85.3 清理死开关/死列，修正 strict 覆盖警告样式与多收件人结构化回答；1.86.0 将执行快照身份收敛为单一 ExecutionSnapshotRef，并修复切换/回滚的发布事实完整性、GC 保护一致性、事务与单写者边界；1.86.1 为每条 @ 请求建立持久 request 身份，答复精确结算单条请求并回到请求方提问时的上下文，多 @ 逐收件人结算，阻断中的阻塞请求不再被角色讨论释放；同一任务工作区改为单写者租约，人工终止的任务不再产生评分；v1.87.0 实施上下文成本治理：200K 有效预算与原生自动压缩、稳定前缀与增量上下文、JIT 检索与记忆分层、后台辅助 Run 独立上下文槽、运行/唤醒预算与观测；v1.87.1 实施 ContextFitRemediation（R0/R1/R2/R4 自动修复阶梯与 PlanningFeedback、context-fit 指标与只读回放 API），并补齐三项生产修复：收件箱每个 `in_review` 任务至多一条 `finding_board` 卡且归档/终态不出卡、决策包上游证据免 24h TTL 且 `decide`/`escalate --evidence-file` 真正刷新或附带新鲜证据、429/TPD 配额失败在退出码 0/None 与看门狗停滞路径分类并打开运行时熔断、支持收件箱恢复并重试失败步骤；v1.87.2 完成架构深化第二轮：ContextBudget、DecisionPacket、BoardFacts、subagent_hint 各有单一 owner，删除 graph 的 subagent-hint 影子投影，新增确定性验收入口 `dev/scripts/verify-acceptance.sh`，行为/API/schema 保持不变；v1.87.3 修复恢复链路与 HITL 噪音：无步骤 run 统一准入与并发/配额熔断派发、queued run 不再提前 running、active task 上空闲 suspended 无步骤 run 有界清理、投递队列不丢 suspended 消息、等待锚点不再随 run.started_at 漂移、mention 投递 L3 卡按目标聚合并在成功/撤回后解决、历史 rework 升级回填、loop body 审核元数据完整保留且拒绝循环内 gate、上下文 handoff 按最新事件有界投递且 warm Context Packet 不丢失（新增 additive 列 `role_task_sessions.handoff_seen_intervals`，`SCHEMA_VERSION=5` 不变）；同版补充：恢复并重试会同时清除对应 task/role 熔断并支持重置 pending 退避步骤，provider 配额失败也创建带 workflow/step/failure_class 的步骤级卡，配额失败提示不再显示“自动恢复 0 次”，配额步骤按冷却自动重排且不消耗 recovery_count，调度器新增 autoheal phase 自动清理过期配额卡/重排旧失败 provider 步骤/限制无步骤 run 挂起，新增 L2 dismiss 与恢复审计 recovery_reason，lesson 收件箱卡停止每 tick 刷审计；v1.87.4 完成架构深化第三轮：StepRecovery 单一步骤恢复/重试/返工/修订策略与 CAS 边界、AdmitAndWake 统一无步骤 run 准入与唤醒、WaitFacts 统一等待读模型与服务端稳定锚点、DefinitionContract 统一元数据校验与 DB 投影、WorkflowViewModel 成为唯一工作流视图模型并迁移图谱/列表/摘要/执行面板、ContextDelivery 统一冷/热上下文投递路径与单条 manifest/ack 语义，行为兼容、API 仅新增 WaitFacts additive 等待字段，OpenAPI 另含 info.version 同步；v1.87.5 实施历史数据场景性能加固：持久化 run 投递队列与投递时渲染/快照幂等物化、SQLite 有界连接池与小缓存/默认关闭 mmap、任务列表/时间线/run/workflow 分页与紧凑投影、前端刷新协调与增量拉取、调度慢 phase cadence 与 shadow/HumanTodo 去重、历史保留与孤儿清理、统一后台 job 与异步任务删除清理、角色进程内存治理、人类可见性能指标与固定历史数据性能门禁，行为兼容、API 新增 additive 端点/字段并同步 info.version；v1.87.6 落地澄清问题生命周期与简报确认闭环：`BriefSession` 持有任务级问题状态与 human 接受持久化、简报卡只读服务端 BriefState 门控与可见原因、确认时原子接受并确认、确认后编辑/stale 重入保留已接受问题、Cindy 结构化提问与按 id 收束及上下文注入、覆盖度可度量性与历史诚实展示；v1.87.7 收敛任务执行门控、问题板收口与收件箱：活跃澄清拒绝 claim/submit/planner、`plan_first=1` 的 `todo` claim 需简报确认/跳过，问题板改为仅创建时启用（新建默认勾选、移除后启用），空问题板无 reviewer 终审自动放行、无 reviewer 非空板可由 human 安全结单、终审仅被未决 gating findings 阻断，`/inbox` 仅保留决策项（L4 通知移出）且问题板确认使用独立 `board` 桶、最终阶段每任务至多一张汇总卡，终审驳回反馈路由到 workflow 物理切片会话而不重置 workflow、不走 task submit 重交；并同步 OpenAPI/前端类型与验收基线区域 ㉓）。`schema.version=5` 数据库只能由 1.8x 打开。升级必须先做离线转换，见 [从 v1.7x 升级到 v1.8x](#25-从-v17x-升级到-v18x)）

> 内部架构、设计、ADR、实现状态与术语表（GLOSSARY.md）仅本地保留，不随仓库发布。

## 目录

1. [核心特性](#1-核心特性)
2. [快速开始](#2-快速开始)
3. [使用指南](#3-使用指南)
4. [配置](#4-配置)
5. [测试与打包](#5-测试与打包)
6. [卸载与清理](#6-卸载与清理)
7. [故障排查](#7-故障排查)
8. [数据、备份与安全](#8-数据备份与安全)
9. [文档](#9-文档)

## 1. 核心特性

- **运行时发现**：内置 Claude Code / Codex CLI / Gemini CLI 定义，自动发现，也可用 YAML 扩展。
- **角色**：独立私有 home（`instruction.md`、`PRINCIPLES.md`、`memory/cards/`、`notes/`、日志），绑定自己的运行时和技能/MCP。角色级思考强度 `low | medium | high | max`：Cindy 默认 `max`，其他角色默认 `high`，通过 Claude Code `--effort` 注入。
- **常驻会话**：每个角色一个长期存活的 CLI 进程；唤醒 = 投递消息；空闲 15 分钟退出，下次 `--resume` 恢复。
- **上下文与模型窗口**：自动识别实际模型与窗口；支持 `model_pool` / 窗口下限；角色可自主重置上下文。
- **上下文成本治理（v1.87.0）**：网关 `[1m]` 别名默认按 200K 有效预算处理并启用原生自动压缩；冷唤醒使用完整授权包、热唤醒只发增量；知识按 L0–L3 分层与 JIT 检索；后台辅助 Run 使用独立 `aux:<run_id>` 槽；运行/唤醒/切片/逻辑步骤预算与 Token 统计可观测、可封顶。
- **上下文自动修复（v1.87.1）**：ContextFitRemediation 按原因分类走 R0 整形重试、R1 工作方式切换、R2 预算阶梯与 R4 结构化人工升级；规划/划分问题只记录 PlanningFeedback 交给 Cindy，不自动拆步骤；提供 `GET /api/v1/context-fit/metrics`、`GET /api/v1/context-fit/replay/{run_id}` 与 planning-feedback 查询/状态接口（完整 runbook 见 [docs/context-fit-remediation.md](docs/context-fit-remediation.md)）。
- **规划前澄清**：Cindy 首次规划前分轮提问（每轮 1–3 问，Cindy 主动提问最多 10 轮，第 10 轮后收束；human 的追问与修正不消耗轮次），产出可确认的任务简报；未确认或过期时服务端拒绝 workflow / workflow_revision 草案。v1.87.6/v1.87.7 起开放问题由 `BriefSession` 持久化（`dimension`/`blocking`、human 接受终态、按 id 收束），活跃澄清也拒绝 `task claim`/`task submit`/planner 启动，`plan_first` 且 `todo` 的任务 claim 需简报 `confirmed/skipped`。已有 workflow、已执行、非 `todo` 任务不进入澄清。
- **任务与工作流**：任务板、认领/租约、多角色协作；Cindy 规划 workflow，人类批准后按依赖执行。角色建议必须先于 workflow 审批解决：pending 建议阻塞审批，`authorize` 建议批准后由 planner 创建/绑定角色，完成前审批保持锁定。
- **切片闭环**：Flat Step 直接实例化一个无 Cycle 的 Slice；Loop Step 由任务专属 Split Planner（`plan_slices` 生产步骤）在批准后发布 Cycle Split Plan，运行时按 Cycle × Logical Step 实例化 Slice。新 workflow 禁止静态/artifact Cycle；Split Plan 精确覆盖获批 Logical Step，`role_overrides` 仅限获批角色且与 verifier 分离。
- **Slice/Cycle/Loop 与 slice 级决策（v1.63.0）**：slice = 唯一物理执行单元/块；cycle = loop 的一次迭代（物料共享边界，不是会话边界）；loop = step 的规划模式，支持多个/嵌套 loop。每个 slice 独立上下文；角色用 `anvil task mention --to human --decision` 发起 slice 级决策，human 用 `--reply-to <decision_id>` 答复；pending 只阻塞该 slice 及其依赖后继。`GET /workflows/{wid}/slices` 查看 slice/cycle/loop，`GET /tasks/{tid}/decisions` 查询决策。后端重启不再把运行中 run 判成 agent 失败，自动恢复有上限。
- **执行内核与状态机（v1.88.0）**：持久化状态保持精简（Workflow `running/done/terminated`；Slice `pending/running/submitted/approved/skipped/failed/rejected`；Cycle `planned/published/rejected`），`ready` 与 `Blocked(reason)` 从不落库，由唯一 readiness 纯函数派生（`dependency`/`failed_dependency`/`lane_barrier`/`cycle_gate`/`retry_backoff`/`awaiting_human`/`role_busy`/`runtime_busy`/`budget`）。调度器按只读计划→单事务提交（`anvil workflow explain`），Lane 前序失败阻塞后续 Cycle 并自动恢复；等待事实由 Wait Catalog 单一来源；独立 verifier + Acceptance Evidence 候选版本绑定；Context Packet 为默认唯一路径（fail-closed）；统一 durable work queue 与 lease fence。完整定稿见 [docs/state-machine.md](docs/state-machine.md) 与 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。
- **@ 请求身份与答复路由（v1.86.1）**：`mention_deliveries` 的每一行就是一个回复请求，带独立 `request_id`；多收件人 `@` 各自结算。答复使用 `--request-id` 精确结算指定请求，必须发给请求作者，并回到请求方提问时的 slice/cycle 上下文。不传 `request_id` 时只在唯一 open 请求下自动匹配；多条 open 时不猜测，写 `mention.reply.ambiguous` 审计并保持 pending。有 pending decision 时回复在写入前 409。阻塞等待只有人类本人回复请求发送者、或发送者以新的需回复请求重问才会解除，其他角色的讨论不会释放。
- **任务工作区单写者（v1.86.1）**：同一任务工作区同一时刻只允许一个写入者，运行时以 `workspace:<task_id>` durable lease 串行化回合；同任务并发回合等待租约（`ANVIL_WORKSPACE_LEASE_WAIT`，默认 600 秒），不同任务互不阻塞，进程退出或被杀时释放。
- **角色执行评价与发布快照（v1.85.x）**：run 终态按稳定 completion key 记录评价；角色演进以不可变发布快照固定到 workflow 与 run，unpinned 证据与 pinned 聚合隔离，审批摘要绑定 digest；终止任务不评分（`eligible=false`，UI 隐藏评分卡），正常任务评分卡默认折叠。
- **引擎执行验收检查（v1.62）**：切片 scope 用结构化 spec 声明验收项（test / command / file_assert / manual），引擎在 base 上跑红、在 verify 上跑绿；只有断言失败算合法红，导入/收集、超时、信号等 harness 错误不消耗 fix 预算。锁定集合固定测试文件、运行器配置、测试依赖组与 stub 签名，execute 不能改考题；decide 逐项记录 `met / unmet / n.a.`，存在 `unknown` 不允许通过；manual 占比超过 30% 时该片判权归 human。
- **升级与运行时可靠性（v1.64.0）**：数据库记录 `schema.version`，旧库迁移前自动备份、失败恢复；`anvil upgrade --check|--backup|--migrate|--doctor` 本地完成升级与自检。`anvil runtime matrix` 汇总 runtime × CLI 版本 × OS/沙箱后端的 canary 矩阵与发布门禁；治理页「运行态对账」展示过期 token、陈旧 run/workflow、缺失 runtime、旧上下文槽，并由 human 明确授权修复。打包版提供蓝绿升级脚本与容器升级 runbook。
- **工作流入口/出口准则与简报覆盖（v1.65.0）**：Cindy 为每个静态步骤与 loop 阶段声明入口准则 `entry` 与出口准则 `acceptance`；阶段准则自动合并进每个生成切片，切片只能追加、不能弱化。已确认简报的验收必须在 workflow 草案层被出口准则覆盖，或在根级 `deferred` 写明理由；未覆盖的草案在创建、编辑、审批与模板直接套用时返回 409。plan gate 将 workflow 层覆盖计入矩阵（`source=workflow`），并识别根级延期与 human 明确知会。
- **HITL 等待与角色状态修复（v1.64.1）**：知会式 `@human` 之后若角色又收到新的 `@` 工作请求，legacy 等待自动解除，不再压住后续 run；角色状态优先采用 workflow 步骤 run，避免已 approved 的步骤被后来失败的 mention run 误显示为失败。
- **Cindy 规划链路 v2（v1.66.0）**：提示词外置为随包 Markdown 模板；冷唤醒使用单次上下文包（warm 只给增量，`CLAUDE.md` 只留契约，简报实时读取）；loop 新增 kind/roles、默认 body 与 3/2/6/50/200 上限；cycle 必填交付物/验收，支持 blocked_by DAG 与迭代准则；新简报使用 `plan_shape = flat/loop/auto`，`plan_slices` 作为任务专属 Split Planner 的运行时 Cycle 生产步骤（消费者 loop 用 `cycles.from_step`）；新 workflow 禁止静态/artifact Cycle（仅旧数据只读兼容），Split Plan 发布为单事务并精确覆盖获批 Logical Step。澄清任意 mention 计轮；新定义 `schema_version=2` 严格校验。开关：`ANVIL_PLANNING_V2` 及子开关。
- **项目清障与 cycle_key 契约（v1.67.0）**：修复进程退出 CAS、读接口授权、UTC 时间、租约/wake note/reset；前端消费 slices 读模型、展示并行 cycle、拆分 TaskDetail、类型从 OpenAPI 派生；运行状态/知识卡/归一化/环境变量收敛，删除死代码；`slice_key → cycle_key` 完成 expand–migrate–contract，公开契约只留 `cycle_key`（v1.71 起停止接受 `slice_key` 输入；DB `slice_key` 仅作 legacy 兼容别名保留）。
- **任务交付件与问题板（v1.68.0；v1.87.7 收敛启用方式）**：每个任务新增「交付件」页签，自动聚合工作流证据、切片声明与设计产物，并支持执行角色显式登记（`anvil task deliverable add|list|update|remove`）；页面只读展示，文件经鉴权端点打开，URL 直达；最终评审收件箱/抽屉可深链到交付件页面。交付件按属性分类登记（源码/设计/问题清单/测试/产物/证据/配置，5–15 类，每任务最多 50 条），不逐文件堆叠。问题板**只在创建任务时**启用（Web 新建任务默认勾选，可取消；`anvil task create --issue-board`）；human 只负责开板，reviewer 由 Cindy 按现有角色规划，审查者独立于实现者/发现问题者；reviewer 落库后按 workflow 阶段唤醒（结果评审立即，运行中等到对应步骤，步骤已过则立即）。v1.87.7 移除了任务创建后的动态「后启用问题板」入口与 API，历史已启用任务继续可读可写。
- **Windows 沙箱与修订 409 修复（v1.68.1）**：源码/pip Windows 安装改用绝对脚本路径启动 Job Object launcher，任务 cwd 不再需要 `import anvil`；冻结 exe 无独立 launcher 脚本时明确报错，不再静默起第二个 server。严格档标记为可选（普通任务派发只需标准档金丝雀），并补充 WSL2 一次性 provisioning 步骤。工作流修订 `requires_restart` 的 `blocked_by` 按 step_id 去重；前端把修订 409 渲染为可操作提示并自动刷新，任务详情不再因审批 409 整页卸载。
- **Windows 沙箱 Claude 登录态自动修复（v1.68.2）**：Windows 沙箱在启动 Claude Code canary/角色时，如果宿主没有显式 `ANTHROPIC_API_KEY` / `ANTHROPIC_AUTH_TOKEN` / `CLAUDE_CODE_OAUTH_TOKEN`，会自动从 `%USERPROFILE%\.claude\.credentials.json`（或 `CLAUDE_CONFIG_DIR`）读取 OAuth access token 并注入沙箱子进程，修复 HOME/`CLAUDE_CONFIG_DIR` 重定向后的 `Not logged in`。策略 digest 带环境契约版本，升级后旧 canary 缓存自动失效并重跑。
- **Windows 本地代理/自定义 token 自动桥接（v1.68.3）**：长期方案是在启动后端的终端显式设置持久网关凭证（`ANTHROPIC_BASE_URL` / `ANTHROPIC_AUTH_TOKEN` 等），显式 env 原样透传且优先级最高。作为兜底，Claude Code 把 `ANTHROPIC_*` 和模型名写在宿主 `.claude/settings.json` 的 `env` 时，沙箱会把它们桥接进 Claude 子进程；`settings.local.json` 覆盖 `settings.json`，无代理配置时才回退到 OAuth token。会话级 `127.0.0.1` 代理不建议长期写死。
- **Windows settings.json 读取加固（v1.68.4）**：如果你只在 Claude Code 的 `settings.json` 里配置网关和 token（不设置后端环境变量），Anvil 会直接读取并注入沙箱；v1.68.4 兼容 Windows PowerShell/编辑器写入的 UTF-8 BOM，并桥接 `settings.json` 里的 `CLAUDE_CODE_OAUTH_TOKEN`。只要后端与 Claude Code 用同一个 Windows 用户启动即可，无需额外 env。
- **WSL2 provisioning 兼容 apt 代理（v1.68.5）**：WSL 默认发行版可能预置了失效/会话级 apt 代理。`anvil sandbox provision --consent` 现在先按现有代理执行 `apt-get update`；失败时清除 `http(s)_proxy` 并用 `Acquire::http/https/ftp::Proxy=false` 直连重试，安装工具链同样使用该回退，不再因遗留代理直接失败。
- **记忆与知识**：`PRINCIPLES.md`（耐久准则）+ 角色经验卡 + FTS5 + 分层知识作用域
  （频道 / 主题知识库 / 任务级知识库 / 角色 / 共享）；知识卡模板、审批、版本、过期/复核/冲突检测；
  角色知识必须经过“成功实践 + 提炼”门控。任务起始上下文以角色画像与能力为主，历史知识按
  tag/相关性检索带入，不再整段注入 `MEMORY.md`。知识提交/批准/收割统一执行必须条款
  （标题/TLDR/正文/字段长度 + 质量字段 + kind 必填，不满足返回 422）；共享经验与角色知识
  支持角色按自身上下文智能补全（忙碌排队）；顶层任务在 Cindy 规划、human 落板 workflow 后
  自动获得任务完成知识收割提醒，由 Cindy 收割任务/主题/频道知识且只写 proposed。
- **任务隔离**：每个任务有独立的 Task Workspace（`data/task-workspaces/<task-id>/`），
  代码/产物/任务级知识草稿互不串扰；无强相关主题时在 workspace 内创建任务级知识库，
  人工批准后可晋升为主题知识库/频道/共享经验。
- **频道与任务归档**：频道承载任务归属、领域 repo、knowledge repo 与参与角色；频道约定对绑定
  任务是“约束”、对只引用 knowledge repo 的任务是“参考”；未绑定频道的任务进入内置「#无主题」。
  任务可按终态归档，归档任务在所属频道任务页签或「#无主题」中查看。
- **知识库与效果评估**：`/knowledge` 统一浏览频道知识、任务知识、主题知识库、角色知识、
  共享经验、演化提案和总体效果评估；主题知识库页提供待审批队列、批量批准/拒绝、
  晋升/收割入口；具体知识条目显示单条命中次数/最近命中，评估页展示命中覆盖率、零命中、
  治理待处理与任务知识覆盖率。
- **HITL 与收件箱**：评审、审批、删除、重置等只接受自然人身份，Agent 令牌返回 403。`@human` 提醒按 `(任务, 发送角色)` 各自保留最新一条，只有人类回复/审批才清除；简报确认、board 决策、任务关闭/归档后自动隐藏。同一发送者的多条需回复请求按 `request_id` 独立保留，答复只结算指定的一条；角色之间的讨论不会清除阻塞请求。v1.87.7 起 `/inbox` 只放需要 human 决策的 L1/L2 条目；L4 通知（普通 `@human` 通知、SLA 提醒等）不进入 `/inbox`，仍保留在 `/human-todos`、时间线与审计中（`notice_count` 兼容值 0，前端移除「通知」页签）。问题板确认使用独立 `board` 桶（「问题板确认」），不出现在「全部」/主待决策列表；执行/收集中间阶段不生成 per-finding/board/review 中间卡；最终评审阶段非空问题板每任务至多一张 `finding_board` 最终汇总卡（展示 `board.summary` 与汇总数量/状态），空板自动放行不出卡，遗留无板任务最终也只合成一张汇总卡，问题板未就绪不出死路评审卡。决策包只对本步骤证据应用 24h TTL，上游（`depends_on`）证据免 TTL；`decide`/`escalate --evidence-file` 会刷新或附带新鲜证据。
- **任务执行门控与问题板收口（v1.87.7）**：活跃澄清（`clarification_status=in_progress|stale`）在 service 层拒绝 `task claim`/`task submit`/planner 启动（API 409、CLI 退出码 3，错误含 task id/状态与下一步）；`plan_first=1` 且 `todo` 的任务 claim 要求简报 `confirmed/skipped`（不追溯存量任务），`claim` 同时受 `planning_conflict` 约束。问题板仅创建时启用（新建 UI 默认勾选、创建请求始终显式传布尔值；PATCH 后启用返回 409、旧 `issue-board/enable` 路由移除）。空问题板（0 有效 finding + 无绑定 reviewer + 无待处理）在终审/closeout 自动放行；无 reviewer 非空板在全部 finding 已决后可由 human 安全结单（必填 summary + 审计/comment）；reviewer 绑定时仍等待 reviewer 完成。终审只被未决 gating findings 阻断（critical/high 总是 gating，medium 按核心关联/critical 风险，low/info 不阻断并可批量确认/已阅），所有 finding 仍在最终汇总/问题板呈现；`enter_review` 仍允许 submitted findings。终审驳回反馈默认路由到最新 workflow 最后一个可执行物理切片会话（可指定 `target_slice_id`/`target_step_id`，歧义/无效 409），不重置 workflow 定义/步骤、不重新澄清、不走 `task submit` 重交；目标角色按补充/最短物理切片路径返工/`task dispatch` 处理，反馈路由活跃期间非 human `task submit` 409。详见 [docs/issue-board.md](docs/issue-board.md) 与 [docs/v1.87.7-release.md](docs/v1.87.7-release.md)。
- **工具治理**：`/tooling` 拆为「工具配置 / 工具导入 / 功能开关 / 运行时提案」四个子页；`?tab=` 记忆当前页，兼容旧 `?rip=` 深链；功能开关切回默认值会自动清除覆盖记录。
- **大厅与界面**：任务大厅两阶段加载、批量 SQL、200 条分片、gzip 与 SSE 节流；控件密度收紧，新建任务为单列表单，字段说明使用即时 `?` 浮层。
- **角色 RSI（自进化，默认关闭）**：任务完成写回执，角色在空闲窗口复盘并产出经验卡/
  候选；候选可走隐藏真实任务回放（held-in/held-out 配对统计、噪声门槛、
  `promote/reject/inconclusive`），只有人工批准才会成为 active 演进版本。版本 =
  完整角色空间快照（Strategy + Experience + 知识卡），支持切换/导出/导入、配置修订恢复、
  SOAKING 自动回滚；按角色 `definition.rsi.enabled` 试点。
- **运行时改进提案（RIP）**：角色遇到 skill/MCP/runtime YAML/工具预设等自己不能改的
  运行时问题，只生成带证据和修复建议的 Markdown 提案；human 独占流转、导出和实施。
  可选确定性巡检器扫描缺失运行时与超时/启动失败/上下文溢出 run，自动建 draft。
- **可观测**：SSE 事件、审计、运行日志、Token 统计、全场冻结。
- **配额失败熔断与恢复（v1.87.1）**：429/TPD 等配额失败即使进程退出码为 0/None、或看门狗判定停滞，也会分类为 `quota_exhausted` / `rate_limited`、打开运行时熔断并只保留一张升级卡，不再自动反复重试；配额恢复后可在收件箱「恢复运行时并重试」，或调用 `POST /api/v1/control/runtime-circuits/{runtime_id}/resume` 附带 `retry: {workflow_id, step_id}`，从失败步骤继续，已批准步骤不重跑。非配额、非唤醒预算的停滞另产生一条非阻塞 `step_failure` 待办。

## 2. 快速开始

### 2.1 环境要求

- Python 3.11+
- Node.js 18+（构建前端）
- 至少一个 CLI Agent：`claude` / `codex` / `gemini`

### 2.2 macOS / Linux

```bash
cd <项目根>/dev
python3 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
pip install -e agentcli          # Agent 子进程必须能找到 anvil
anvil --help

cd frontend
npm install
npm run build
cd ..

cd backend
python run_server.py             # 打开 http://127.0.0.1:7317
```

首次启动后，另开一个终端初始化：

```bash
cd <项目根>/dev
source .venv/bin/activate
anvil init                       # 发现运行时；Cindy 默认创建，不建频道/角色模板
```

> 全新安装默认只有内置规划助理 Cindy，没有预置频道或其他角色。Cindy 的职责提示词、默认任务助理画像由后端内置并在启动时自动创建/补齐；频道和角色请按需创建。

### 2.3 Windows

```powershell
cd C:\path\to\aliceAgent\dev
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r backend\requirements.txt
pip install pywin32             # Windows 进程管理必需
pip install -e agentcli

cd frontend
npm install
npm run build
cd ..

cd backend
python run_server.py
```

> 升级或重新构建前端时使用 `npm run rebuild`：先清理 `dist` 与 Vite 缓存，再构建。
> `npm run clean` 只清理项目产物，不触碰 npm 全局包缓存。

初始化：

```powershell
cd C:\path\to\aliceAgent\dev
.\.venv\Scripts\Activate.ps1
anvil init
```

> Windows 优先使用原生 `claude.exe`，不要用 `claude.cmd`（`cmd.exe` 可能破坏 UTF-8 中文参数）。
> 若运行时显示 `missing`，把运行时目录加入 PATH，重新打开终端后再执行 `anvil init`。
>
> **Windows 支持状态**：standard 档目前只有 Job Object 的进程树/进程数/Job 内存限制，
> 没有文件写范围、敏感文件读拒绝或网络隔离；只适合可信本地模式。strict 使用 WSL2
> 直跑：`/mnt` 被隐藏、`/src`/`/job` 只读、PoC 以 nobody 运行，但**不做网络隔离**，
> 工具需在 WSL 内预装。Windows 真机 live 作业验收仍未自动化；打包版还需确认 sandbox
> launcher 在冻结 exe 下可用。未完成 QA 前不要把 Windows 实例用于不可信代码。

### 2.4 停止

后端终端按 `Ctrl+C`。Anvil 会终止活跃 Agent 子进程，把未完成运行标记为 `suspended`，并保留角色 `session_id`。

### 2.5 从 v1.7x 升级到 v1.8x

> **重要**：v1.8x 使用 `schema.version=5`。旧的 v1.7x 数据库（`schema.version=4` 或更早）
> **不会在线迁移**：1.8x 启动时检测到旧库会**失败关闭**，`anvil upgrade --migrate` 也会
> 拒绝执行，并提示使用离线转换。v5 数据库**不能**被 1.7x 打开；不要同时让 1.7x 与 1.8x
> 指向同一个在线数据库。

**一键升级（推荐）**：仓库自带脚本自动完成检查、备份选择、离线转换、校验和原位切换。

```bash
# macOS / Linux（仓库根目录）
bash dev/scripts/upgrade-v1.8x.sh

# Windows PowerShell
powershell -ExecutionPolicy Bypass -File dev\scripts\upgrade-v1.8x.ps1
```

也可直接双击 `dev/scripts/upgrade-v1.8x.command`（macOS）或
`dev/scripts/upgrade-v1.8x.bat`（Windows）。脚本只问一次：
`1) 备份后升级` 或 `2) 不备份，升级成功后删除原库`；转换失败时原库不动。
无人值守可用 `python dev/scripts/upgrade_to_v1_8x.py --yes --backup`（或 `--no-backup`）。
详见 [docs/migration-v1.8x.md](docs/migration-v1.8x.md) 第 0 节。

手工升级步骤（**目标库必须是新文件，源库保持只读不动**）：

1. **停止所有 Anvil 进程与 Agent 子进程**，确认没有进程在写 `data/anvil.db`。
2. **备份整个数据目录**（至少 `data/`：`anvil.db`、`agents/`、`repos/`、`runtimes/`、
   `task-workspaces/`）到带时间戳的位置，并记录当前版本与 db 路径。
3. **离线转换到新目标路径**（不要覆盖源库）：

   ```bash
   # macOS / Linux
   anvil migrate-1.8x --from /path/to/data/anvil.db \
       --to /path/to/data-v5/anvil.db \
       --report /path/to/migrate-report.json \
       --quarantine /path/to/migrate-quarantine.json
   ```

   ```powershell
   # Windows（路径可用反斜杠；含空格/中文的路径请加引号，JSON 报告为 UTF-8）
   anvil migrate-1.8x --from "C:\Users\<你>\anvil\data\anvil.db" `
       --to "C:\Users\<你>\anvil\data-v5\anvil.db" `
       --report "C:\Users\<你>\anvil\migrate-report.json" `
       --quarantine "C:\Users\<你>\anvil\migrate-quarantine.json"
   ```

   转换器以只读方式打开源库，写入独立 v5 目标库；歧义行进入 quarantine/报告，
   不会猜测地址。转换消耗时间与数据量成正比，期间不要启动旧版本写入源库。
4. **切换数据目录/db 路径**：把 `ANVIL_DATA_DIR` 指向新目录（或把 `ANVIL_SQLITE_PATH`
   指向新的 `anvil.db`），并确保新目录中 `agents/`、`repos/`、`runtimes/` 等与 v5 库配套。
   不要修改源库，也不要让 1.7x 继续指向新库。
5. **启动 1.8x 后验证**：

   ```bash
   anvil upgrade --check                    # 期望 current_version=5 / conversion: up-to-date
   curl -s http://127.0.0.1:7317/api/v1/system/meta   # 需要鉴权头；conversion_status=up-to-date
   ```

   治理页/`/system/meta` 还会展示 `schema_version`、`target_schema_version`、事件 schema
   与 API 版本，便于与 [兼容矩阵](docs/compatibility-v1.8x.md) 对照。
6. **保留源库用于回退**：源 v4 库在切换前从未被修改，可直接作为回退点。切回旧版本前
   必须停止 1.8x；但注意 v5 库在切换后若接收了新事实（新任务/run/证据/知识），再切回
   v4 会**丢失这些新增事实**。回退边界与对账字段见
   [docs/migration-v1.8x.md](docs/migration-v1.8x.md)。

Windows 补充：

- 路径统一按 UTF-8 处理，支持空格、`#`、中文目录；`file:` URI 的盘符与分隔符由转换器
  规范化，无需手工转义。
- 若曾在 Windows 上用 WSL2 运行旧版本，请分别确认 `%USERPROFILE%`（Windows）与
  WSL 内数据目录都已停止写入；转换只应对一个确定的源库执行。
- 不要把 v5 目标库放在同步盘/网络盘上边转换边写入；先完成转换与对账，再切换。

## 3. 使用指南

### 3.1 创建角色

在「角色工坊」新建角色：

- **slug**：小写 ASCII 字母/数字/`-`/`_`，2–64 位；会进入目录与分支名。
  `workflow` / `system` / `human` 是系统保留字，不能用作角色 slug。
- **运行时**：选择该角色绑定的运行时；角色执行任务时始终使用自己的运行时。
- **指令**：`instruction.md`；**记忆**：`MEMORY.md` + `notes/`。
- **技能/MCP**：在角色详情中按角色独立勾选，默认全部不选。

### 3.2 创建并派发任务

1. 任务大厅 → **新建任务**；
2. 可选「所属频道」：频道提供任务归属、默认 repo / knowledge repo 与参与角色偏好；留空则进入
   内置「#无主题」。顶层任务可显式覆盖 repo，子任务继承父任务结构标记且不可覆盖；
3. 选择参与成员（可多选；也可以不选，让 Cindy 先建议角色）；问题板选项**默认勾选**，
   不需要时显式取消（前端创建请求始终显式传 `issue_board_enabled: true|false`；
   agent 创建子任务不能开启问题板）；
4. 点击 **派发**：
   - **0 角色**：Cindy 评估缺口，必要时提交角色建议；
   - **plan_first 或启用问题板**：无论角色数，先由 planner/Cindy 生成 workflow 草案；
   - **1 角色且非 plan_first**：直接唤醒执行；
   - **多角色**：Cindy 设计 workflow，草案进入收件箱；
5. 首次由 Cindy 规划的任务会先进入**澄清**：Cindy 分轮提问，human 在任务会话顶部的
   简报卡确认或跳过后，才创建 workflow 草案。`clarification_status=in_progress|stale`
   时，workflow / workflow_revision 草案、直接执行 run、`task claim`、`task submit`
   与 planner 启动均返回 409；`plan_first=1` 且 `todo` 的任务 claim 还要求简报已
   `confirmed`/`skipped`（只作用于 `todo`，不追溯存量任务）；
6. 若出现角色建议，先在收件箱批准或驳回；存在 pending 角色建议时 workflow 审批被锁定。
   `authorize` 建议批准后由 planner 创建/绑定角色，绑定完成后才放行；
7. 人类批准 workflow 草案后，步骤按依赖自动执行；最终由人类评审。

> 规划期间（Cindy 正在澄清、出草案或已有待审草案）不要直接「指派并执行」；等简报与草案
> 批准或驳回后再操作，否则会绕过意图确认或 planner 已生成的 Roster/步骤设计。

执行过程中，如果某个步骤需要另一个角色独立完成一块边界清晰的工作，可以创建**委派工单**
（子任务）：必须挂在当前 step 下，写清目标/输入/输出/验收/scope/owner/TTL；目标角色忙时
排队，父 step 提交前必须等委派完成，由派发者验收。并行只读探索优先使用运行时原生 subagent，
不产生委派工单。

任务大厅默认只显示未归档任务；完成/终止的任务可在任务详情归档，归档后在所属频道任务页签
或「#无主题」查看，也可在详情页取消归档。

### 3.3 工作流与切片

- Cindy 负责 workflow/loop 的**阶段、角色、顺序、决策与返工规则**；
- 首次规划前先确认任务简报：目标、真实意图、非目标、约束、验收、假设、风险、
  流程强度（`light | standard | strict`）与计划形态（`flat | loop | auto`）；开放问题
  由后端问题生命周期记录持有（`open_questions` 是只读兼容投影，不再属于简报内容字段）。
  流程强度与计划形态在简报卡确认，影响本次 workflow；工作流页只保留「高级：调整流程强度」；
  legacy `slices`（`plan_slices + 顶层 loop`）只读兼容，新确认不再产生；
- 小任务规划为 Flat Step 工作流；大型任务声明 Loop Step（Loop Body 为 Logical Step）并由任务专属 Split Planner 在运行时发布 Cycle Split Plan。`plan_slices` 是生产步骤，只产出 Cycle 划分、准入物料与首片，不写角色；新 workflow 禁止静态/显式 Cycle 列表或 artifact Cycle 预展开（仅旧数据只读兼容）。发布前精确校验每个 Cycle 覆盖全部获批 Logical Step、依赖顺序、首片、物料与 `role_overrides` 授权，发布与 Slice 实例化单事务原子完成；
- 任务绑定的**每个角色**都必须出现在静态步骤或 loop 阶段中；
- 执行角色需要调整 loop 结构时，执行：

  ```bash
  anvil task mention $ANVIL_TASK_ID --to cindy "需要增加密码学证明阶段"
  ```

  Cindy 重新提交草案；新草案待审期间，旧 loop 下的 `step plan` 会被拒绝。

**v1.62 切片验收链**（Flat/Loop Slice，按依赖顺序；Loop Slice 由 Split Plan 实例化）：

1. **plan 门（可选）**：`plan_slices` 可设为人工门。提交后只保存 `plan_json` 并生成评审包，
   展示切片表、Brief 覆盖矩阵（每条 Brief acceptance 被切片覆盖或被显式 deferred）、
   manual 预估与 enabling 标记；human 批准后才展开切片，未批准不产生可执行步骤。
2. **scope 锁定**：scope 步骤用 `--slice-spec-file` 提交结构化切片 spec（验收项、seam、
   out-of-scope、contract、交付物、stub 签名）。引擎锁定测试文件、运行器配置段、
   测试依赖组与 stub 签名 AST 哈希；execute 的 `scope_paths` 必须与锁定集合不相交。
   绿地切片写统一抛 `NotImplementedError` 的接口 stub。
3. **引擎红校验**：引擎在 base 提交上执行 test / command / file_assert 检查并记录证据
   （命令、退出码、信号、超时、junit 摘要、收集数、环境哈希）。只有
   `AssertionError` / `NotImplementedError` 算合法红；其他失败是 harness 错误。
4. **execute**：只填实现，不改锁定文件与签名；生产依赖可变化但会被记录，测试依赖闭包
   变化及反事实检验异常会升级人工。
5. **verify 绿跑**：引擎在 verify 阶段重跑同一检查，测试数少于基线或新增 skip 直接判失败；
   verify 只整理证据，不做通过判定。
6. **decide 逐项判定**：decision 步骤用 `--verdicts-file` 记录每项 `met / unmet / n.a.`
   与证据引用；存在 `unknown` 或 `unmet` 时阻止通过。manual 项由 decide 判定。
7. **显式 replan**：验收口径需要调整时用 `anvil step replan`，必须写原因；删除检查、
   把检查降为 manual、修改断言但无新红证据属于弱化，需 human 批准。每片最多 1 次，
   重开后必须重新提交 spec 并重跑红校验。

新 loop 模板要求 `decide.role ≠ verify.role`；存量 decide=verify 模板使用按阶段隔离的
上下文槽（role, task, slice, stage），避免同一会话自写自判。

### 3.4 收件箱与人工确认

收件箱只呈现**需要 human 决策**的事项（L1/L2）：`in_review` 任务/问题板确认、`@human`
显式决策与回复请求、待审 workflow/角色建议、gate/decision/验收步骤、lesson/提案、
操作卡片、阻塞升级等。v1.87.7 起：

- **L4 通知不进入 `/inbox`**：普通 `@human` 通知（未加 `--need-reply`/`--decision`）、
  SLA 过期提醒、系统通知等不显示在收件箱 items，`notice_count` 兼容为 0；前端移除
  「通知」页签。它们仍保留在 `/human-todos`、时间线、审计与治理读模型中，可手动已阅。
- **问题板确认独立为 `board` 桶**（「问题板确认」），`finding`/`finding_board` 映射到
  该桶，不出现在「全部」主待决策列表与主待办徽章；执行/收集中间阶段不生成 per-finding/
  问题板/review 中间卡，最终评审阶段每任务至多一张 `finding_board` 最终汇总卡（展示
  reviewer 写入的 `board.summary` 与数量/状态），空板自动放行不出卡，问题板未就绪不出
  死路评审卡。
- **空问题板与人工结单**：启用问题板且 0 有效 finding（排除 withdrawn）、无
  draft/changes_requested/submitted、未绑定 reviewer 时，终审/closeout 自动放行；
  无 reviewer 的非空板在全部 finding 已决后可由 human 在问题板页签「人工完成问题板」安全
  结单（必填 summary + 审计/comment）。有 reviewer 绑定时仍等待 reviewer 完成汇总。
- **H6/5B 最终评审口径**：所有 finding 在最终汇总/问题板展示，只有未决 gating findings
  阻断最终评审（low/info 不阻断，可批量确认/已阅）。

所有审批必须由自然人完成；Agent 调用审批端点会被拒绝。

**执行期自治与 HITL 边界（v1.88.0 #479）**：只保留关键 L1 门禁（Intent Brief 确认、
Workflow 草案审批、最终评审、真实风险门与 `--decision` 正式 slice 决策）为
human-only 且永不降级；执行期非 gating 的 `@human --need-reply` 先向责任角色协商或
本地重试，无 gating 时降级为通知/本地恢复/角色协商，不生成阻塞待办。`--decision`
仅允许 slice run 中的执行角色对 `--to human` 单收件人发起；人类或非 slice run 调用返回
400，非执行角色返回 403。简报确认/澄清/规划（pre-execution）阶段的提问不受 L2 降级
影响；真实 gating 的 `--need-reply`、`--decision` 与显式 gate/decision/验收步骤仍是
收件箱决策条目。

同一任务多个角色各自 `@human` 时分别保留最新一条提醒；只有该提醒之后 `role_slug=human`
的回复/审批才算回应，agent/system/workflow 的评论不会清除提醒。简报确认/跳过、board
草案批准/驳回、任务关闭/归档后，对应提醒自动隐藏；简报更新会补发任务 SSE。

任务进入 `in_review` 后，最终评审或问题板最终汇总卡是该任务的主要收件箱待办；agent 的
普通评审说明 / 交付件路径仍保留在任务时间线，但不再单独生成 `@human` 通知条目；显式
workflow gate/decision/验收步骤与真实 gating 的 `@human --need-reply` / `--decision`
等正式决策请求仍各自成项。

角色建议必须先于 workflow 审批解决：pending 建议会阻塞审批；`authorize` 建议批准后
planner 才创建/绑定角色，完成前 workflow 审批保持锁定。

需要人类回复的系统通知（最终评审、决策重做耗尽、角色建议被拒）由 **Cindy、任务
`planner` 字段所指的真实角色或任务 assignee** 发出，而不是 `workflow` 伪角色；任务会话
的 @ 候选始终包含 Cindy（以及 `planner` 字段指向的真实角色），human 可以直接 @ 回去答复。
终审驳回时 human 在评审横幅/大厅填写反馈；workflow 任务的反馈默认路由到最后物理切片
会话（可指定物理 slice/step），不重置 workflow、不走 `task submit` 重交。

### 3.5 上下文与模型窗口

- 常驻会话默认复用同一上下文；空闲退出后 `--resume` 恢复。
- 模型窗口会根据运行时实际使用的模型自动识别；如果角色可能从 pro 切到 flash，
  可在 `profile.yaml` 配置模型池/保守下限：

  ```yaml
  runtime:
    model_pool: ["deepseek-flash[1m]", "flash-128k"]
    context_window_floor: 128000
  ```

- 任务切换或上下文较高时，唤醒提示会给出占用与重置建议；角色可自行换新会话：

  ```bash
  anvil self reset-context --task $ANVIL_TASK_ID --reason "任务切换/上下文过高"
  ```

- **单轮硬保护**：一次唤醒可能连续跑几百次工具调用（实测 1 小时 714 次），CLI 的自动压缩
  只在轮次边界生效。Anvil 在 assistant 实测上下文达到窗口的 `ANVIL_CONTEXT_HARD_RESET_RATIO`
  （默认 0.9）时主动终止会话，并自动用 CIC 新会话重投当前 run。主动水位轮换不计入失败
  预算；真正的 API 溢出会按最后成功上下文自适应收紧窗口后重试，超过
  `ANVIL_CONTEXT_RESET_MAX_RETRIES` 次则交给步骤自动恢复队列（不 @human）。因此不会再以
  `prompt is too long` 的形式失败。
- **长期知识（按作用域隔离）**：换会话/重置前，Anvil 会把当前任务的工作流步骤摘要、最近结论与
  交接自动写成 `notes/knowledge/<task-id>/<时间>-<触发>.md`，并写入 FTS 索引。新会话的 CIC 以
  角色画像、工作方式与可用 skill/MCP 清单开头，再注入耐久准则（`PRINCIPLES.md` ≤2KB）、
  按 tag/相关性检索到的经验卡与主题知识卡、任务工作集、工作流决策与最近消息；不再整段注入
  `MEMORY.md`。角色可用 `anvil memory append "关键结论..."` 沉淀经验卡，
  `--durable` 写耐久准则。`PRINCIPLES.md`、`memory/cards/`、`notes/` 按 `role_slug` 隔离；
  任务级知识只对当前任务可见；主题知识库按绑定共享；频道知识对绑定频道的任务是约束、
  对其他引用其 knowledge repo 的任务是参考；跨角色共享还需人工批准的 lessons。
  角色不能直接导入他人的 notes。
- 常驻进程已死但 run 仍卡在 `running` 时，调度器在 `ANVIL_RUN_DEAD_GRACE_SECONDS`
  （默认 60 秒）后强制转为 `suspended`，并标记下一次唤醒使用全新 CIC 会话；
  步骤看门狗随后续跑。
- **自动恢复（不需要人类在场）**：进程崩溃、超时、上下文溢出、步骤停滞等技术性失败
  会进入自动恢复队列：重置会话 → 指数退避（默认 2 分钟起，上限 30 分钟）→ 重新拉起
  步骤，默认最多 10 次；耗尽后步骤标记失败并留一条非阻塞评论，不产生需要人类回复的
  `@human`。评审、gate、审批等 HITL 确认点仍必须自然人处理。
- 调度器每 5 秒做一轮健康检查：`created` 重投、`projecting` 卡住重投、死进程回收、
  挂起步骤续跑、失败 run 自动重排队；这些都不依赖人工。
- **等待状态不会被打断**：
  - 等其它角色（run=`suspended`）：5 秒 tick 只续租和做健康检查；对方仍有活跃 run
    或正忙时不唤醒等待方；对方空闲/失联超过 `ANVIL_STEP_NUDGE_SECONDS` 才唤醒等待方
    检查 inbox/重新询问。
  - 等 human（run=`suspended`）：`_waiting_for_human` 命中后不自动重试。阻塞中的
    需回复请求只能由人类本人回复请求发送者、或发送者以新的需回复请求重问来解除；
    其他角色发来的 `@` 只会唤醒角色处理新消息，不会释放阻塞等待（v1.86.1）。
    非阻塞的知会式等待仍按 legacy 规则由新的工作请求解除。
  - 等模型/工具返回（run=`running`、进程 busy）：5 秒 tick 只做 liveness 检查；
    超过 run 级 timeout（默认 3600 秒）才重置会话并进入自动恢复。
  - 等待期间任务/角色租约会自动续租，不会因为 30 分钟没 heartbeat 被判失联。
- **请求体大小保护**：图片/附件不计 token，但会计入请求体。**角色协议首先要求自律**：
  不把大文件/整页截图/长日志直接塞进对话，优先片段读取与路径引用；会话累计附件达到
  `ANVIL_PAYLOAD_HINT_CHARS`（默认 8MB）时，唤醒提示会要求角色先固化结论、别再带大图。
  Anvil 的硬保护是最后防线：达到 `ANVIL_PAYLOAD_HARD_RESET_CHARS`（默认 24MB）时主动
  换新会话；API 返回 `request too large (max 32mb)` 时也会识别并强制新会话重投。
- 用 `anvil whoami --json` 查看 `context_tokens`、窗口、`model_pool_windows`、
  `context_fit`、`hard_limit_tokens` 等指标。
- **删除 vs 取消**：删除任务会回收该任务的常驻进程/会话；取消（`closed`）保留进程/会话，`reopen` 可继续。

> 窗口解析优先级、阈值公式、模型切换与同族后缀处理等实现细节见本地设计文档（不随仓库发布）。

### 3.6 常用 CLI

```bash
# 人类/运维
anvil init
anvil task list
anvil task show <task-id>
anvil task create --title "..." --description "..."
anvil task comment <task-id> "..."
anvil task mention <task-id> --to human "请确认"
anvil whoami --json
anvil ws status <repo-name>

# Agent 工作流（task claim/submit 仅用于无 workflow 的直接执行任务；workflow 步骤用 anvil step）
anvil task claim $ANVIL_TASK_ID
anvil task heartbeat
anvil inbox check $ANVIL_TASK_ID
anvil inbox commit $ANVIL_TASK_ID --up-to <id>
anvil task comment $ANVIL_TASK_ID "进展"          # 也可用 --message "进展"
anvil task mention $ANVIL_TASK_ID --to <role> "请确认接口"  # 也可用 --message
anvil task mention $ANVIL_TASK_ID --to <requester> --request-id <request-id> "答复"  # 精确结算一条 @ 请求并回到提问上下文
anvil task clarify $ANVIL_TASK_ID --file brief.json  # Cindy：更新规划前简报草稿
anvil task clarify $ANVIL_TASK_ID --resolve q1 --folded-into acceptance  # 按 id 收束已答复问题
anvil task submit $ANVIL_TASK_ID "完成摘要"
anvil step submit <workflow-id> <step-id> --summary "步骤完成"
anvil step submit <workflow-id> <scope-step> --summary "切片 spec" --slice-spec-file spec.json
anvil step plan <workflow-id> <plan-step-id> --file slices.json
anvil step decide <workflow-id> <decision-step-id> --approve|--reject --feedback "结论"
anvil step decide <workflow-id> <decision-step-id> --approve --verdicts-file verdicts.json
anvil step replan <workflow-id> <slice-step> --reason "..." [--slice-spec-file spec-v2.json] [--approve]
anvil workflow ledger <workflow-id> [--json]
anvil check template|run|list|show|result|logs|artifacts|cancel
anvil board draft --task $ANVIL_TASK_ID --goal "..." --tree-file wf.json --kind workflow
anvil self reset-context --task $ANVIL_TASK_ID --reason "..."
anvil role list [--json]
anvil role expand --brief "需要一个安全评审角色" --slug <已批准 slug>
anvil action prepare --kind task.cancel --task $ANVIL_TASK_ID --reason "..."

# 频道 / 任务 / 知识卡
anvil workspace knowledge list <workspace-id>
anvil workspace knowledge propose <workspace-id> --title "..." --tldr "..." --kind convention --fields '{"rule":"..."}'
anvil workspace knowledge approve <workspace-id> <knowledge-id>
anvil workspace knowledge harvest <workspace-id> <task-id>
anvil task knowledge-list $ANVIL_TASK_ID --include-subtasks
anvil task knowledge-write $ANVIL_TASK_ID --title "..." --tldr "..." --kind task_finding --fields '{"finding":"..."}'
anvil task archive <task-id>
anvil knowledge card-template --kind convention
anvil knowledge card-validate --file card.json --for-approval
```

退出码：`0` 成功；`1` 通用失败；`2` 参数错误；`3` 状态冲突；`4` 无权限。

### 3.7 角色写文件的位置

| 场景 | 工作目录 |
|---|---|
| 任意任务 | 任务工作空间：`data/task-workspaces/<task-id>/`（代码在 `work/`，任务级知识在 `knowledge/`） |
| 配置了 Git 来源的任务 | 在任务工作空间 `work/` 内创建 worktree/checkout，分支 `agent/<slug>/<task>` |
| 知识主题 | 只读访问 `data/knowledge-repos/<repo>/`，不在工作空间内建链接或副本 |

运行日志：`data/agents/<slug>/logs/run-<run_id>.log`。任务工作空间按
`ANVIL_TASK_WORKSPACE_RETENTION_DAYS`（默认 30 天）清理归档任务的目录，不删除 active 任务。

### 3.8 知识库与效果评估

「知识库」页面按作用域提供七个页签：

- **频道知识**：跨频道浏览/筛选，待批准卡可直接批准/拒绝；
- **任务知识**：任务参与角色共享的知识；可筛选待审批草稿并批准；
- **主题知识库**：跨任务主题知识作用域；展示待审批队列、批量批准/拒绝、任务级草稿晋升、
  已批准卡收割到频道/共享经验，以及主题库锁定与新建；
- **角色知识**：按角色查看最近笔记或搜索 notes，仅作人工审计，不导入他人知识；
  每条记录显示“归属：角色私有”和“来源主题”；来源主题只用于溯源与相关性排序，不是知识库绑定；
- **共享经验**：lessons 的提案、审批与删除；
- **演化提案**：角色自我演化建议的审批；
- **效果评估**：只展示总体指标，不展示单条明细。

单条知识的命中信息直接显示在对应条目行内：

```text
命中 N 次 · 最近命中 YYYY-MM-DD HH:mm
```

- `hit_count` 表示该条知识被检索命中并进入 CIC/one-shot 上下文的次数；
- 列表浏览、页面搜索本身不计命中；
- 它只代表“暴露/使用机会”，不等于任务收益；收益仍需结合返工、评审驳回、周期和 token 成本评估。

效果评估页的总体指标包括：知识利用率（命中覆盖）、累计命中、零命中、过期/复核/冲突、
任务知识覆盖率。任务归档后，终态任务的共享知识仍在任务知识页签中可见（标记为归档）。
主题知识库卡片与任务级草稿都以 Markdown 文件为真相（`data/knowledge-repos/<repo>/cards/`、
`data/task-workspaces/<task-id>/knowledge/<repo>/cards|drafts/`），DB/FTS 只是可重建索引。

### 3.9 知识质量门与 LLM 清洗

- **质量字段**：每条知识卡展示/校验 `use_when`（使用场景）、`expected_effect`（具体作用）、
  `evidence`（任务/步骤/文件/命令/评审证据）；旧字段 `scope/applicability/reuse_scope`、
  `outcome/consequences` 作为兼容别名。
- **硬门禁**：主题/频道/任务审批缺少上述字段时返回 409；人工在「主题知识库」页补全后
  再批准。存量已批准卡标记为 legacy，不追溯撤销。
- **可读性**：标题 ≤80 字、TLDR ≤200 字、正文 ≤4000 字；模糊措辞、原始日志堆叠、
  缺少边界会给出警告；质量分只用于排序，不替代人工。
- **经验捕获**：完成/失败/返工/驳回自动生成结构化 `proposed` 草稿，缺项可见；
  不会自动批准。
- **LLM 清洗**：默认关闭（工具治理 → 功能开关 →「LLM 知识清洗」）。开启后人工对单张 proposed 卡
  预览字段/正文 diff 与引用，确认后写回 proposed；不自动批准、不编造证据。
  CLI：`anvil knowledge quality`、`anvil knowledge clean`。
- **反馈/复核**：`anvil knowledge feedback <card-id> --signal helpful|unhelpful`；
  `anvil knowledge review` 查看到期/低反馈/legacy 卡片；复核动作仍由人工确认。

### 3.10 问题板外部提交

- 在「工具治理 → 工具配置」配置问题跟踪服务器 base 地址（如 `http://host/api` 或
  `http://host:5000`），系统自动追加 `/draft/bulkCreate`；可保存并测试连通性，
  测试只验证接口可达，不创建草稿。
- 提交/测试超时可用 `ANVIL_ISSUE_TRACKER_TIMEOUT`、`ANVIL_ISSUE_TRACKER_TEST_TIMEOUT`、
  `ANVIL_ISSUE_TRACKER_CONNECT_TIMEOUT` 调整；tracker 请求固定直连，不读取环境代理
  或 Windows/macOS 系统代理，由本机路由选择出口。测试结果会区分连接超时/读取超时，
  排查见 [docs/troubleshooting.md](docs/troubleshooting.md) Q20。
- 任务问题板支持：
  - 单条 finding：详情抽屉底部「提交到问题跟踪」；
  - 批量：问题板右上角「提交全部可提交问题」，默认提交 `submitted/confirmed/changes_requested`，
    排除 `draft/false_positive`；提交后显示成功/失败汇总、目标地址、时间和外部 ID。
- 每次提交都会带上 `anvil:<task_id>:<timestamp>` 作为 `source`，由外部服务端去重；
  本地不做跳过/去重，只保留提交历史与最新外部 ID。
- 外部 `description_md` 包含该 finding 的完整详情；外部 API 使用
  `POST {server_url}/draft/bulkCreate`。
- `description_md` 以外的字段在发送前会检查长度：超过配置值时通过默认 CLI
  运行时的 LLM 精简；LLM 不可用或返回非法结果时本地截断兜底，避免对端 DB
  string 字段超限。该上限可在「工具治理 → 工具配置」的「单字段最大字符数」调整（默认 512，
  范围 64–4096）；`ANVIL_ISSUE_TRACKER_FIELD_MAX_CHARS` 提供环境默认值，
  `ANVIL_ISSUE_TRACKER_COMPACT_TIMEOUT` 控制 LLM 精简超时（默认 60 秒）。

### 3.11 角色 RSI 与运行时提案

**默认全部关闭，按角色试点。** 在「工具治理 → 功能开关」打开 `role_rsi` 后，再到
「角色工坊 → 演化」勾选“本角色参与 RSI 试点”，并建立当前基线。正式试点建议同时开启
`role_rsi_lock_strategy`，让 Agent 只能提 Strategy 候选，不能直写 instruction/principles。

一次完整闭环：

```text
任务 done / 驳回 / 步骤失败 / 返工
  → 幂等 observation
  → 角色空闲窗口反思（独立 __rsi_reflect__ 上下文）
  → 经验卡 / 策略候选 / 角色提案 / 运行时提案
  → 自动隐藏回放评估（held-in/held-out 配对对比，8+8 起）
  → 仅 promote 候选进入人工评审（reject 归档；inconclusive 不进 HITL）
  → 人工批准 → active 演进版本
  → SOAKING 实际指标；退化自动回滚到上一批准版本
```

演化页：

- **当前基线 / 工作集**：每日收割但尚未固化进版本的 RSI 知识卡；
- **候选**：draft/queued/evaluating/pending/inconclusive；候选创建后自动评估，
  只有 `promote` 结论会进入人工评审；没有 suite 或数据不足时保持 `inconclusive`，
  不会让人来判断效果；
- **评估 suite**：默认 `data/eval/suites/default`；starter 8+8 规划套件可用
  `dev/scripts/seed_rsi_starter_suite.py` 创建。没有 ready suite 时状态为 degraded，
  任何候选都不会进入 HITL；
- **版本**：演进版本（`kind=evolution`）与配置修订（`kind=config`）分开；
  - “应用”= 把该演进快照设为当前版本；“重新应用”= 对当前版本修复漂移；
    两者都会先展示文件/知识卡/Charter diff，二次确认后执行；
  - “恢复配置”= 找回手动配置修订，不改变 active 演进版本；
  - 支持导出/导入 `role-<slug>-vN-<hash8>.anvil.zip`、批量清理重复配置修订。

CLI：

```bash
anvil rsi show --role <slug> [--json]
anvil rsi observations --role <slug> [--limit 50]
anvil rsi trigger --role <slug>
anvil rsi retro --task <task-id> --file retro.md
anvil rsi candidates --role <slug>
anvil rsi eval --suite <suite-id> --candidate <candidate-id>
anvil role export <slug> --version <n> --out role-<slug>-v<n>.anvil.zip
anvil role import --preview role-<slug>-v<n>.anvil.zip
anvil role import role-<slug>-v<n>.anvil.zip --mode new_role --slug <new-slug>
anvil runtime proposals [--status draft]
anvil runtime propose --type skill --component <name> \
  --title "..." --summary-file s.md --proposed-file p.md --evidence-file e.json
anvil runtime evidence <RTP-id> --evidence-file e.json
anvil runtime export <RTP-id>
```

运行时提案的 Markdown 生成在 `data/runtime-proposals/<id>/proposal.md`；可在「工具治理 →
运行时提案」子页查看、人工流转和导出。旧 `/tooling?rip=<id>` 链接仍兼容；Inbox 深链为
`/tooling?tab=proposals&rip=<id>`。检测器 `runtime_proposal_detector` 默认关闭，
开启后只建 draft/追加证据，不会自动改运行时。

**注意**：隐藏回放评估由 RSI 总开关与 `role_rsi_eval_auto` 控制（旧 `role_rsi_evaluation`
兼容空开关已在 v1.88.0 删除）。它需要人工准备至少 8+8 条带确定性验收的真实任务，且每次
评估会跑 baseline/candidate 两臂、消耗较多 token。数据不足时只会返回 `inconclusive`，
不会为了有结论而晋级。

### 3.12 工具治理

`/tooling` 按查询参数分为四个子页，默认打开「工具配置」：

| 子页 | `?tab=` | 内容 |
|---|---|---|
| 工具配置 | `config` | 问题跟踪服务器、单字段上限、只读工具预设、运行时入口 |
| 工具导入 | `import` | 选择运行时，导入 Skill / MCP 目录或压缩包，覆盖确认与结果 |
| 功能开关 | `flags` | 知识、上下文、任务隔离、工作流、协作、演化六组开关 |
| 运行时提案 | `proposals` | RIP/RTP 队列、状态/严重度/组件筛选、Markdown、人工流转与导出 |

- 子页切换使用 `history.replaceState`，不整页刷新；刷新后保持当前子页。
- 旧 `/tooling?rip=<id>` 自动兼容为「运行时提案」子页并选中提案；标准深链为
  `/tooling?tab=proposals&rip=<id>`。
- 功能开关切换立即生效并持久化；把开关切回默认值会删除覆盖记录，界面恢复
  「默认开启/关闭」而不是「已覆盖」。
- 运行时提案只供人工流转和导出，不提供 apply 按钮；导出写入服务器文件，不下载到浏览器。

## 4. 配置

所有运行配置与功能开关统一登记在 typed registry
`dev/backend/anvil/config_registry.py`（含 owner / scope / default / consumer / test），
完整参考由 registry 生成于 [`docs/CONFIG.md`](docs/CONFIG.md)。启动校验会拒绝未登记、
已移除或格式错误的 `ANVIL_*` 键。通过 `ANVIL_PROFILE=interactive|autonomous|ci` 选择配置档
（显式环境变量始终优先于 profile 默认值）；旧的 shadow/no-op/deprecated 开关
（如 `ANVIL_DISPATCH_CIRCUIT_BREAKER`、`ANVIL_INTERRUPT_POLICY_*`、`ANVIL_ROLE_RSI_EVALUATION`、
`ANVIL_ROLE_RSI_REPLAY_L2`、`ANVIL_HUMAN_TODO_WRITE`）已删除，设置它们会启动失败并给出迁移提示。常用项：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `ANVIL_HOST` / `ANVIL_PORT` | `127.0.0.1` / `7317` | 监听地址/端口 |
| `ANVIL_DATA_DIR` | `<项目根>/data` | 数据根目录 |
| `ANVIL_AUTH_TOKEN` | 自动生成 | 人类共享 secret；显式设置时必须 ≥16 位随机字符（弱 token 会拒绝启动） |
| `ANVIL_AUTH_TOKEN_FILE` | `<data>/auth-token` | 人类 token 文件路径；未显式设置时首次启动生成 0600 随机 secret |
| `ANVIL_DEFAULT_RUNTIME` | `claude-code` | 默认运行时 |
| `ANVIL_DEFAULT_PERMISSION_MODE` | `bypassPermissions` | 角色默认权限模式 |
| `ANVIL_PERSISTENT_RUNTIME` | `auto` | `auto`/`1`/`0`：常驻会话开关 |
| `ANVIL_SANDBOX` | `enforce` | 执行沙箱模式；`host-unsafe` 显式关闭（审计 + 常驻警示） |
| `ANVIL_SANDBOX_IMAGE` | `anvil-toolchain:1.81.0` | 严格档工具链镜像（Docker/Podman） |
| `ANVIL_WSL_DISTRO` | WSL 默认发行版 | Windows WSL2 严格档使用的发行版 |
| `ANVIL_DIFF_CAP_LINES` | `400` | 每片 diff 行数上限（0=不限）；超限升级人工，不硬失败 |
| `ANVIL_TASK_DURATION_CAP_SECONDS` | `0` | 每任务总时长上限（秒；0=只记录、不升级） |
| `ANVIL_RUN_CAP_ENFORCE` | `1` | `1`=超限升级人工；`0`=只记录不执行（试点阶段一） |
| `ANVIL_IDLE_RELEASE_MINUTES` | `15` | 空闲释放时间 |
| `ANVIL_WORKSPACE_LEASE_WAIT` | `600` | 同任务工作区单写者租约的等待秒数；超时后该回合失败并给出原因 |
| `ANVIL_RESET_SESSION_ON_FAILURE` | `1` | 非零退出后丢弃旧 session |
| `ANVIL_CIC_THRESHOLD_TOKENS` | `0` | 冷唤醒阈值；`0`=按模型窗口自动，`>0`=绝对覆盖 |
| `ANVIL_CIC_RESET_RATIO` | `0.8` | 自动 CIC 阈值占模型窗口比例 |
| `ANVIL_CIC_COLD_BUDGET_CHARS` | `32000` | 冷唤醒 CIC 首屏字符预算；其余内容走拉模式 |
| `ANVIL_CONTEXT_HINT_RATIO` | `0.5` | 上下文提示阈值占模型窗口比例 |
| `ANVIL_CONTEXT_HARD_RESET_RATIO` | `0.9` | 单轮内上下文达到窗口比例时主动换会话；`0`=关闭 |
| `ANVIL_CONTEXT_OUTPUT_RESERVE` | `32000` | 硬阈值预留的响应额度（API 上限为 input+max_tokens） |
| `ANVIL_PAYLOAD_HARD_RESET_CHARS` | `24000000` | 累计图片/附件字符数硬阈值；超过换新会话（0=关闭） |
| `ANVIL_PAYLOAD_HINT_CHARS` | `8000000` | 累计附件达到该值时在唤醒提示里要求角色自律（0=关闭） |
| `ANVIL_CONTEXT_RESET_MAX_RETRIES` | `3` | 同一 run 因上下文溢出自动换会话的最大次数 |
| `CONTEXT_FIT_REMEDIATION` | `shadow` | 上下文自动修复模式：`shadow` 只记录/`enforce` 执行（阶梯与其余 `CONTEXT_FIT_*` 见 [docs/context-fit-remediation.md](docs/context-fit-remediation.md)） |
| `ANVIL_RUN_DEAD_GRACE_SECONDS` | `60` | 常驻进程死亡后，卡在 running 的 run 回收宽限期 |
| `ANVIL_RUN_PHASE_STALL_SECONDS` | `60` | run 卡在 `projecting` 时重新投递的宽限期 |
| `ANVIL_AUTO_RECOVER` | `1` | 技术性失败是否自动退避重试（不 @human）；`0`=关闭 |
| `ANVIL_AUTO_RECOVER_MAX_ATTEMPTS` | `3` | 单步骤自动恢复次数上限（#370 收紧，避免同一 Slice 反复重读上下文） |
| `ANVIL_AUTO_RECOVER_BACKOFF_SECONDS` | `120` | 自动恢复首次退避秒数（之后指数增长） |
| `ANVIL_AUTO_RECOVER_MAX_BACKOFF_SECONDS` | `1800` | 自动恢复退避上限（秒） |
| `ANVIL_DEFAULT_CONTEXT_WINDOW` | `200000` | 无法识别模型时的默认窗口 |
| `ANVIL_MODEL_CONTEXT_WINDOWS` | `{}` | 模型 id → 窗口 JSON，如 `{"deepseek-flash[1m]":1000000}` |
| `ANVIL_CONTEXT_WINDOW_FLOOR` | `0` | 全局保守窗口下限 |
| `ANVIL_ONBOARDING` | `1` | 多角色任务是否启用 Cindy 规划 |
| `ANVIL_CINDY_CLARIFICATION` | `1` | Cindy 首次规划前是否进入澄清；关闭后直接规划 |
| `ANVIL_AUTO_DISPATCH` | `0` | 是否自动派发 todo 任务 |
| `ANVIL_ROLE_RSI` | `1` | 角色 RSI 总开关（v1.88.0 默认开启）；仍需角色 `definition.rsi.enabled=true` |
| `ANVIL_ROLE_SNAPSHOT_PINNING` | `1` | 发布快照 pinning（v1.88.0 默认开启）；默认拒绝缺失/漂移快照，`unpinned` 仅迁移记录 |
| `ANVIL_LESSON_RETRIEVAL_MODE` | `relevance` | 共享经验相关性检索（v1.88.0 默认开启）；设为 `shadow`/`legacy` 可回滚 |
| `ANVIL_LESSON_CONSOLIDATION_MODE` | `enforce` | 共享经验整合执行合并/替换/自动批准（v1.88.0 默认开启）；设为 `shadow` 可回滚 |
| `ANVIL_ROLE_RSI_EVAL_AUTO` | `1` | 候选自动入队隐藏回放评估；需先准备 ≥8+8 真实任务 suite |
| `ANVIL_ROLE_RSI_LOCK_STRATEGY` | `0` | 禁止 Agent 直写 instruction/principles，转为人工候选 |
| `ANVIL_RUNTIME_PROPOSALS` | `1` | 运行时改进提案（只生成文档，不自动应用） |
| `ANVIL_RUNTIME_PROPOSAL_DETECTOR` | `0` | 确定性运行时巡检器；默认关闭避免自动工单噪声 |
| `ANVIL_MAX_ROLES` | `20` | 角色总数上限 |
| `ANVIL_RUN_TIMEOUT` | `600` | 运行超时兜底（秒） |
| `ANVIL_BACKUP` | `1` | 是否每天自动备份 SQLite |
| `ANVIL_BACKUP_KEEP_DAYS` | `7` | 数据库备份保留天数 |

### 4.1 工具治理 → 功能开关

功能开关共 **43 项**（与配置项同源于 typed registry，含 owner/scope/consumer/test）：
知识、上下文、任务隔离、工作流、协作与派遣、角色演化 / 运行时提案。以下为常用项，
完整列表、默认值与关闭影响见 [`docs/CONFIG.md`](docs/CONFIG.md) 与「工具治理 → 功能开关」。

以下开关可直接切换，**无需重启**；修改会持久化到 `settings`，下次启动继续生效。
环境变量只提供初始默认值，用户覆盖优先。把开关切回默认值会删除覆盖记录，
界面恢复「默认开启/关闭」而不是「已覆盖」。

| 开关 | 默认 | 作用 |
|---|---|---|
| 自动经验捕获 | 开 | 任务完成/实质失败/返工/评审驳回时生成 `proposed` 草稿；不自动批准 |
| 共享经验整合 enforce | 开 | 质量门通过时自动合并/替换相似经验并自动批准无歧义新卡；关闭回到 shadow 审计 |
| 角色 RSI（总开关） | 开 | 反省、观测与候选闭环；仍需角色 `definition.rsi.enabled=true` 且晋级由人工批准 |
| 主题知识库自动绑定 | 开 | 建任务时自动匹配主题知识库；低相关时创建任务级知识库 |
| 任务知识注入 | 开 | 当前任务的任务共享知识进入 CIC / one-shot 上下文 |
| 频道知识注入 | 关 | 绑定频道的任务在 CIC/规划中读取频道知识（关闭只影响注入） |
| 上下文来源清单 | 开 | 记录 CIC/投影注入了哪些知识、来源、字符数和丢弃原因 |
| 延迟投影 | 开 | 持久会话在实际投递前才写 `CLAUDE.md`，避免跨任务覆盖 |
| 任务独立工作空间 | 开 | 每个任务使用 `data/task-workspaces/<task-id>/`，隔离代码/产物/知识草稿 |
| 工作空间自动清理 | 开 | 按保留天数清理已归档任务目录，active 任务不清理 |
| Cindy 规划前澄清 | 开 | 首次规划前先澄清并确认任务简报；关闭后 Cindy 直接规划 |
| LLM 知识清洗 | 关 | 人工按需预览/应用 proposed 卡的场景/效果/证据整理；不自动批准 |

API：`GET /api/v1/features`、`PUT/DELETE /api/v1/features/{key}`（人工身份）。
提交值等于默认值时返回 `overridden=false`，并删除持久化覆盖。

### 4.2 运行日志

后端启动时会自动创建并写入日志文件：

| 运行方式 | 默认日志路径 |
|---|---|
| 源码模式 | `<项目根>/log/anvil.log`（Windows：`<项目根>\log\anvil.log`） |
| 打包模式 | `<anvil-server.exe 所在目录>/log/anvil.log` |

- 文件按 20MB 轮转，保留 10 个备份；编码 UTF-8。
- 可用环境变量调整：
  - `ANVIL_LOG_DIR`：日志目录
  - `ANVIL_LOG_LEVEL`：默认 `INFO`
  - `ANVIL_LOG_MAX_BYTES`：单文件字节数
  - `ANVIL_LOG_BACKUPS`：备份数量
- 默认级别 `INFO`：变更操作（POST/PUT/PATCH/DELETE）和错误落盘；成功的
  GET/状态轮询记 `DEBUG`，默认不写盘，避免页面轮询刷满日志。4xx 记 `WARNING`，
  5xx 记 `ERROR`。
- 记录 `/api/v1` 用户操作：请求 ID、方法、路径、查询参数名、状态码、耗时、
  角色、任务、客户端 IP、User-Agent。
- 记录后端访问问题跟踪服务器的出站诊断：endpoint、source、条数/字节数、host/port、
  DNS 状态与解析地址、目标出口本地 IP、环境代理与 `NO_PROXY`、操作系统系统代理
  （`system_proxies`，仅诊断、不使用）、超时、状态码、耗时、响应大小和错误类型。
- 不记录 token、Cookie、请求正文或完整响应正文；tracker 响应只保留最多 300 字符预览。
- Windows 排查常用命令：

```powershell
Get-Content .\log\anvil.log -Tail 100 -Wait
Select-String -Path .\log\anvil.log -Pattern 'tracker|http id=|ERROR|Traceback'
```

## 5. 测试与打包

### 5.1 后端测试

```bash
cd dev
./scripts/test.sh -q
```

完整套件以 CI 结果为准；CLI 契约需要 `ANVIL_BIN`，模型评测需要
`ANVIL_COLLAB_EVAL_CMD`，未设置时相关用例跳过。确定性验收入口
`dev/scripts/verify-acceptance.sh` 当前覆盖 **23 个验收区域（①–㉓）**：原始基线包括
subagent_hint、问题板收件箱（v1.87.7 最终汇总卡/独立 board 桶/空板自动放行）、证据 TTL、
配额失败与契约/CI 守卫；后续区域覆盖 v1.87.4–v1.87.6 的架构深化、性能/后台 job、
历史回归映射与澄清问题生命周期（#458）；v1.87.7 新增区域 ㉓ 覆盖任务执行门控、问题板
创建时启用与后启用移除、空板/人工结单/死路抑制、收件箱决策化与最终汇总卡、终审反馈路由
及前端检查（`--list` 查看完整清单）。CI 另有专门的 `acceptance` job 运行该入口与离线
澄清回放；v1.87.1 覆盖 context-fit 全链路与三项生产修复；v1.87.0 覆盖上下文成本治理；
v1.70.0 覆盖重启恢复/CAS/终态守卫/对账只读/stage 重置/读接口授权/canary 版本化、
热路径索引与有界查询、SSE 事件驱动、前端刷新门控与缓存、模块拆分与契约类型；v1.68.6
覆盖 WSL2 直跑、按需 `inputs` 与取消/残留清理；v1.68.5 覆盖 WSL2 provisioning apt
代理回退；v1.68.4 覆盖 Windows Claude settings.json BOM/OAuth token 读取；v1.68.3
覆盖 Windows Claude settings.json 本地代理/API 桥接；v1.68.2 覆盖 Windows Claude
OAuth token 自动桥接；v1.68.1 覆盖 Windows launcher 绝对路径/冻结报错、严格档可选与
修订 blocked_by 去重；v1.68.0 覆盖交付件聚合/显式登记（问题板后启用已于 v1.87.7 移除）；
v1.67.0 覆盖授权/CAS/UTC 与 cycle_key 契约；v1.66.0 覆盖 Cindy 规划链路 v2；
v1.65.0 覆盖工作流入口/出口准则与简报覆盖门禁；v1.64.1 修复 HITL 等待解除与角色状态
步骤优先；v1.64.0 覆盖 schema/upgrade、运行时兼容矩阵与运行态对账；
v1.63.0 覆盖 slice/cycle/loop、per-slice 上下文与 slice 级人工决策；v1.62.1 修复
角色运行时临时目录与宿主会话环境；v1.62.0 覆盖引擎执行验收检查与切片契约锁定
（红/绿校验、合法红与 harness 分类、锁定集合、plan 门禁与覆盖矩阵、逐项判定与
manual 比例、replan 弱化检测、检查台账、diff/时长运行上限）；v1.60.2 修复下拉居中、
澄清问题送达提示与轮次口径；v1.60.1 修复角色下拉与 PoC 实时日志；v1.60.0 覆盖执行
沙箱与受控 PoC；v1.51.1 覆盖新增的澄清、角色思考强度、角色建议门禁、收件箱提醒
生命周期、功能开关默认恢复、工具治理与大厅性能。

CLI 契约测试需要安装 `anvil` 并指定可执行文件：

```bash
ANVIL_BIN=$(which anvil) pytest tests/cli/test_cli_contract.py -q
```

### 5.2 打包

```bash
# macOS / Linux
cd dev
bash packaging/build.sh

# Windows
cd dev
packaging\build.bat
```

产物在 `dev/dist/anvil-dist/`。打包前建议先执行 `cd dev/frontend && npm run rebuild`，
确保 `dist` 与 Vite 缓存无旧版本残留；完整打包说明见
[docs/operations.md](docs/operations.md)。

## 6. 卸载与清理

### 6.1 停止服务

macOS：

```bash
lsof -nP -iTCP:7317 -sTCP:LISTEN
kill <PID>          # 优先优雅停止；15 秒后仍未退出再 kill -9
```

Windows PowerShell：

```powershell
netstat -ano | findstr :7317
taskkill /PID <PID> /F
```

优雅停止会终止角色常驻进程，并把活跃 run 转为 `suspended`。强制结束后建议检查是否还有
cwd 在 `data/agents/` 下的 `claude/codex/gemini` 进程。

### 6.2 删除源码环境

macOS / Linux：

```bash
cd <项目根>/dev
.venv/bin/pip uninstall -y anvil-cli
rm -rf .venv frontend/node_modules frontend/dist
find . -name __pycache__ -type d -prune -exec rm -rf {} +
rm -rf .pytest_cache
```

Windows PowerShell：

```powershell
cd C:\path\to\aliceAgent\dev
.\.venv\Scripts\pip.exe uninstall -y anvil-cli
Remove-Item -Recurse -Force .venv, frontend\node_modules, frontend\dist -ErrorAction SilentlyContinue
Get-ChildItem -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force
Remove-Item -Recurse -Force .pytest_cache -ErrorAction SilentlyContinue
```

### 6.3 删除数据与运行时定义

> 删除数据目录不可恢复；先备份需要保留的角色 home、repos 和数据库。

```bash
# 源码模式默认数据目录
rm -rf <项目根>/data

# 自定义/覆盖的运行时定义（macOS）
rm -rf ~/.config/Anvil/runtimes
```

```powershell
Remove-Item -Recurse -Force C:\path\to\aliceAgent\data
Remove-Item -Recurse -Force "$env:APPDATA\Anvil\runtimes"
```

如果设置过 `ANVIL_DATA_DIR` / `ANVIL_USER_RUNTIMES_DIR`，删除对应目录。

### 6.4 删除打包产物

```bash
rm -rf <项目根>/dev/dist <项目根>/dev/build
```

```powershell
Remove-Item -Recurse -Force dev\dist, dev\build -ErrorAction SilentlyContinue
```

## 7. 故障排查

| 现象 | 处理 |
|---|---|
| 打开 7317 是 404/空白 | `cd dev/frontend && npm install && npm run rebuild`，重启后端 |
| rebuild 后旧页面点击无响应 | 旧标签页仍引用已删除的 hash chunk；刷新页面即可。新版会在懒加载失败时自动重载，连续失败会显示「重新加载」提示 |
| `anvil init` 提示后端未启动 | 先启动 `python run_server.py` |
| 运行时 `missing` | 检查 CLI 是否在 PATH；Windows 优先原生 `.exe`；重新扫描运行时 |
| 角色一直“等待授权” | 检查 `ANVIL_DEFAULT_PERMISSION_MODE` 与运行日志 |
| 创建 workflow 草案 409 | Cindy 澄清未确认/已过期；在简报卡确认或跳过，或检查 `cindy_clarification` |
| claim / submit / 规划 409：clarification in_progress/stale | 活跃澄清期间服务端拒绝任务级执行动作；先在简报卡确认或跳过任务简报，再重试（不要绕开规划） |
| claim 409：plan_first 且仍 todo | 任务启用 `plan_first` 但简报未确认/跳过；走 `/plan`、`/dispatch` 或确认/跳过简报后再 claim |
| 审批 workflow 409 | 存在 pending 角色建议；先批准/驳回。`authorize` 建议还需 planner 完成角色创建/绑定 |
| 角色 spawn 报 `--effort` 错误 | Claude Code 版本不支持该参数；升级运行时或暂时调低/移除角色思考强度 |
| 401 | 检查人类 token：默认在 `data/auth-token`（或 `ANVIL_AUTH_TOKEN`）；Web 首次打开需粘贴该 token 完成配对，CLI 会自动读取同一文件 |
| 403 | 该操作只接受自然人身份；Agent 改用 `mention --to human` 或 `action prepare` |
| Agent 调不到 `anvil` | 后端与 CLI 装在同一个 venv；运行时允许 `Bash(anvil:*)` |
| 上下文/模型窗口不对 | `anvil whoami --json` 查看 `model_id`/窗口；配置 `ANVIL_MODEL_CONTEXT_WINDOWS` 或角色 `model_pool` |
| 问题板收件箱卡反复出现 / 空问题板无法结单 / 死路评审卡 | 升级到 v1.87.7+ 并重建前端/重启后端；问题板卡在独立 `board` 桶且仅最终阶段每任务至多一张最终汇总卡，空板无 reviewer 自动放行、无 reviewer 非空板全部已决后 human 可安全结单，问题板未就绪不出 review 卡 |
| 收件箱里找不到普通 `@human` 通知 | v1.87.7 起 L4 通知不进 `/inbox`；在 `/human-todos`、任务时间线查看，或 `POST /inbox/ack` / `/human-todos/{id}/ack` 已阅 |
| 终审驳回后 `task submit` 409 / 角色未醒 | 反馈已路由到最新 workflow 的最后物理切片会话（可在驳回时指定 `target_slice_id`/`target_step_id`）；等待反馈 run 完成回到最终评审，不要用 `task submit` 重交；详见 troubleshooting Q31 |
| 新建任务想后启用问题板 / PATCH 返回 409 | v1.87.7 起问题板仅创建时启用（新建默认勾选）；旧启用入口已移除，历史已启用任务继续可用；详见 troubleshooting Q32 |
| 证据过期导致反复升级人工 | 上游（`depends_on`）证据已免 24h TTL；只对本步骤过期证据需确认，或用 `decide`/`escalate --evidence-file` 附新鲜证据刷新决策包（刷新只重建包，不复活上游旧证据） |
| 429/TPD 配额失败后步骤停住 | 收件箱会出现运行时配额升级卡且熔断打开；配额恢复后点「恢复运行时并重试」（或 `POST /api/v1/control/runtime-circuits/{runtime_id}/resume` 带 `retry`），从失败步骤继续，已批准步骤不重跑 |
| 想清空角色上下文 | `anvil self reset-context --task <id> --reason "..."`；人类可在运行详情重置 |
| 删除任务后进程还在 | 确认后端已重启到最新版本；删除会回收该任务的常驻进程，取消不会 |

详细排查步骤见 [docs/troubleshooting.md](docs/troubleshooting.md)。

## 8. 数据、备份与安全

数据目录默认 `<项目根>/data/`：SQLite、角色 home、repos、worktrees、日志、备份。

### 8.1 备份

先停止后端，再打包：

```bash
tar -czf anvil-data-$(date +%Y%m%d).tar.gz data/
```

```powershell
Compress-Archive -Path data -DestinationPath anvil-data.zip
```

### 8.2 迁移到另一台机器

1. 停止后端；
2. 复制 `data/` 到新机器（或设置 `ANVIL_DATA_DIR` 指向它）；
3. 在新机器安装相同运行时，启动后端；
4. 在「运行时」页重新扫描，或执行 `anvil init` 重新发现运行时（可执行文件路径会变化）。

### 8.3 重置

```bash
# 停止后端后
mv data data.backup-$(date +%Y%m%d)
anvil init
```

Windows PowerShell：

```powershell
Move-Item data data.backup
anvil init
```

### 8.4 安全

- Anvil 面向本机单用户：默认只监听 `127.0.0.1`；不要暴露到公网。
- **不要把 `data/` 提交到 Git**：其中包含数据库、token、角色记忆和日志；仓库已通过 `.gitignore` 忽略。
- 人类认证使用每安装随机 secret：未显式设置 `ANVIL_AUTH_TOKEN` 时，首次启动生成
  `data/auth-token`（0600）。Web 首次打开会要求粘贴该 token（或构建时提供
  `VITE_ANVIL_TOKEN`，或写入 localStorage `anvil-session`）；CLI 从 `ANVIL_TOKEN`、
  `ANVIL_TOKEN_FILE` 或 `data/auth-token` 自动读取。
- 人类 secret 不会注入 Agent 子进程环境；Agent 只持有绑定角色/任务的运行级 session
  token，不能调用审批、删除、运行时/MCP 配置等 HITL 端点。
- **执行沙箱（v1.60）**：角色执行默认进入 OS 沙箱。macOS standard 档限制工作区写范围、
  资源上限与进程树，并在能力允许时拒绝读取 human token、数据库、备份、其他任务/
  角色数据；strict 档（PoC/动态验证）一次性运行、默认断网、只读源码快照。
  standard 档网络不限制，不可信代码必须进 strict。检查作业（`anvil check`）走
  standard 档且默认 `network=none`，需要联网时按 ADR-0003 人工批准。
  **Windows standard 当前只提供 Job Object 的进程树/进程数/Job 内存上限；**
  AppContainer/受限令牌的文件写范围与读拒绝尚未实现，因此 Windows standard 只能作为
  可信本地模式的资源隔离，不是文件/网络安全边界。`ANVIL_SANDBOX=host-unsafe`
  显式关闭沙箱并常驻警示（见 [v1.60.0 发布说明](docs/v1.60.0-release.md)）。
- Web/API 响应带 `X-Frame-Options: DENY` 与 `Content-Security-Policy: frame-ancestors 'none'`。
- 运行时/MCP 的注册、探测与 health，以及角色创建、workspace 合并等操作只接受自然人身份。
- 数据库每天自动备份到 `data/backups/anvil-YYYYMMDD.db`，默认保留 7 天。
- 怀疑 token 泄漏时执行：
  ```bash
  python dev/scripts/revoke_sessions.py --db data/anvil.db --yes
  ```
  然后重启后端。
- 角色审批、删除、重置等 HITL 操作只接受自然人身份。

## 9. 文档

> 内部规划、设计、ADR、实现状态与问题分析文档仅本地保留，不随仓库发布
> （`.gitignore` 已排除 `docs/adr/`、`docs/superpowers/`、`docs/design/` 等）；
> 发布说明、CLI 参考、运维、故障排查与问题板文档随仓库发布；GLOSSARY 是本地开发者契约，不随仓库发布。
> 本地文档通过 `dev/contracts/local_docs_digest.json` 记录版本与 SHA-256 digest（存在时校验，
> 编辑后运行 `python dev/scripts/local_docs.py --write`）；文档/生成物漂移由
> `python dev/scripts/check_docs_drift.py` 与 `dev/scripts/check-contracts.sh` 门禁。

- [docs/cli-reference.md](docs/cli-reference.md)：CLI 命令、参数、规则、错误处理与示例
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)：模块边界、分层与依赖（自动生成）
- [docs/MODULES.md](docs/MODULES.md)：模块 owner/interface/invariant 注册表（自动生成）
- [docs/state-machine.md](docs/state-machine.md)：v1.8x 持久化最小状态、派生 readiness 与状态转换（自动生成）
- [docs/CONFIG.md](docs/CONFIG.md)：全部 `ANVIL_*` 环境变量、profiles、功能开关与已移除开关（自动生成）
- [docs/api-reference.md](docs/api-reference.md)：按 tag 生成的 API 参考、错误 schema 与状态转换（自动生成）
- [dev/README.md](dev/README.md)：开发者入口（源码结构、本地开发与测试）
- [docs/v1.87.7-release.md](docs/v1.87.7-release.md)：v1.87.7 任务执行门控、问题板收口与收件箱收敛（claim/submit/planner 门禁、创建时启用问题板、空板自动放行/人工安全结单、H6/5B、独立 board 桶与最终汇总卡、终审反馈路由）
- [docs/v1.88.0-release.md](docs/v1.88.0-release.md)：v1.88.0 架构优化（v1.8x Slice 单一事实源、Lane 失败屏障与统一恢复、Template→Meeple→Workflow、Split Plan-only、Wait Catalog、独立 verifier/ReworkPacket、canonical Context Packet、typed config、API/模块文档与前端模块化）
- [docs/v1.87.6-release.md](docs/v1.87.6-release.md)：v1.87.6 澄清问题生命周期与简报确认闭环（BriefSession、持久化接受、原子确认、结构化提问/收束、覆盖度可度量性）
- [docs/v1.87.5-release.md](docs/v1.87.5-release.md)：v1.87.5 性能加固（持久化 run 投递队列、SQLite 连接池、分页/紧凑读模型、前端刷新协调、历史保留、后台 job、角色内存治理、性能指标与门禁）
- [docs/v1.87.4-release.md](docs/v1.87.4-release.md)：v1.87.4 架构深化第三轮（StepRecovery、AdmitAndWake、WaitFacts、DefinitionContract、WorkflowViewModel、ContextDelivery）
- [docs/v1.87.3-release.md](docs/v1.87.3-release.md)：v1.87.3 恢复链路与 HITL 收敛（无步骤 run 准入/熔断、等待锚点、L3 卡聚合、rework 回填、loop 审核元数据、handoff 有界）
- [docs/v1.87.2-release.md](docs/v1.87.2-release.md)：v1.87.2 架构深化第二轮（ContextBudget/DecisionPacket/BoardFacts/subagent_hint 单一 owner、删除影子投影、确定性验收基线）
- [docs/v1.87.1-release.md](docs/v1.87.1-release.md)：v1.87.1 ContextFitRemediation 与三项 Windows 生产修复（收件箱问题板、上游证据 TTL、配额失败熔断与恢复重试）
- [docs/v1.87.0-release.md](docs/v1.87.0-release.md)：v1.87.0 上下文成本治理（200K 预算与原生压缩、稳定前缀/增量上下文、JIT 检索与记忆分层、预算与观测）
- [docs/v1.86.0-release.md](docs/v1.86.0-release.md)：v1.82–v1.86 发布线（v1.86.1 收尾）@ 请求身份与精确答复、任务工作区单写者、终止任务不评分、ExecutionSnapshotRef、角色执行评价与发布快照、澄清记录、经验整合与 HITL 治理
- [docs/v1.81.0-release.md](docs/v1.81.0-release.md)：v1.81 发布线验收落点、简报版本过期检测、回放基线、reconcile、返工/委派修复、HITL 验收步骤、收件箱信息架构与 @human 通知语义
- [docs/v1.80.0-release.md](docs/v1.80.0-release.md)：v1.80.0 v1.8x 执行模型、破坏性变更、升级与回退边界
- [docs/compatibility-v1.8x.md](docs/compatibility-v1.8x.md)：v1.8x 兼容性矩阵（DB/API/CLI/事件/Manifest/离线转换）
- [docs/context-fit-remediation.md](docs/context-fit-remediation.md)：ContextFitRemediation runbook（R0–R4、flags、metrics/replay 与排查）
- [docs/v1.80.0-acceptance.md](docs/v1.80.0-acceptance.md)：v1.80.0 验收报告（CTX/R/P、迁移、Windows、性能门禁）
- [docs/migration-v1.8x.md](docs/migration-v1.8x.md)：离线 v4→v5 转换、对账与回退边界
- [docs/v1.72.1-release.md](docs/v1.72.1-release.md)：v1.72.1 WSL 直跑/产物导出/Codex 自检修复、升级与冒烟清单
- [docs/v1.72.0-release.md](docs/v1.72.0-release.md)：v1.72.0 交付件核心优先、finding 关联产物、简报/loop 修复、升级/回滚
- [docs/v1.71.0-release.md](docs/v1.71.0-release.md)：v1.71.0 契约收口、单写者状态、按任务并发、模块拆分与测试治理、升级/回滚
- [docs/v1.70.0-release.md](docs/v1.70.0-release.md)：v1.70.0 架构优化：P0 正确性、P1 性能与 P2 结构收敛、升级/备份/回滚
- [docs/v1.68.6-release.md](docs/v1.68.6-release.md)：v1.68.6 WSL2 直跑、按需 inputs 与取消/清理
- [docs/v1.68.5-release.md](docs/v1.68.5-release.md)：v1.68.5 WSL2 provisioning apt 代理回退
- [docs/v1.68.4-release.md](docs/v1.68.4-release.md)：v1.68.4 Windows settings.json 读取加固（BOM/OAuth token）
- [docs/v1.68.3-release.md](docs/v1.68.3-release.md)：v1.68.3 Windows 沙箱桥接本地代理/API settings env
- [docs/v1.68.2-release.md](docs/v1.68.2-release.md)：v1.68.2 Windows 沙箱 Claude OAuth token 自动注入
- [docs/v1.68.1-release.md](docs/v1.68.1-release.md)：v1.68.1 Windows launcher、严格档可选与修订 409 修复
- [docs/v1.68.0-release.md](docs/v1.68.0-release.md)：v1.68.0 任务交付件页面、显式登记与问题板后启用
- [docs/v1.67.0-release.md](docs/v1.67.0-release.md)：v1.67.0 项目清障、前端结构与 cycle_key 契约
- [docs/v1.66.0-release.md](docs/v1.66.0-release.md)：v1.66.0 Cindy 规划链路 v2、loop v2 与上下文包
- [docs/v1.65.0-release.md](docs/v1.65.0-release.md)：v1.65.0 工作流入口/出口准则、简报覆盖门禁与模板工作台
- [docs/v1.64.1-release.md](docs/v1.64.1-release.md)：v1.64.1 修复 HITL 等待解除与角色状态步骤优先
- [docs/v1.64.0-release.md](docs/v1.64.0-release.md)：v1.64.0 schema/upgrade、运行时兼容矩阵、运行态对账与打包升级
- [docs/v1.63.0-release.md](docs/v1.63.0-release.md)：v1.63.0 slice/cycle/loop 模型、per-slice 上下文、slice 级人工决策与重启韧性
- [docs/v1.62.1-release.md](docs/v1.62.1-release.md)：v1.62.1 修复角色运行时临时目录与宿主会话环境（Claude Code EPERM）
- [docs/v1.62.0-release.md](docs/v1.62.0-release.md)：v1.62.0 引擎执行验收检查、切片契约锁定、plan 门禁、逐项判定、replan 与运行上限
- [docs/v1.60.2-release.md](docs/v1.60.2-release.md)：v1.60.2 修复下拉菜单居中、澄清问题送达提示与澄清轮次口径
- [docs/v1.60.1-release.md](docs/v1.60.1-release.md)：v1.60.1 修复任务角色下拉与 PoC 实时日志
- [docs/v1.60.0-release.md](docs/v1.60.0-release.md)：v1.60.0 执行沙箱、受控 PoC、Windows WSL2 严格档、MCP/RSI 沙箱化
- [docs/v1.51.1-release.md](docs/v1.51.1-release.md)：v1.51.1 Cindy 规划前澄清、角色思考强度、角色建议门禁、收件箱与工具治理
- [docs/v1.50.1-release.md](docs/v1.50.1-release.md)：v1.50.1 任务会话默认「对话」、面向自然人的沟通规范
- [docs/v1.50.0-release.md](docs/v1.50.0-release.md)：v1.50.0 角色 RSI、隐藏回放评估与运行时改进提案
- [docs/issue-board.md](docs/issue-board.md)：问题板（安全 findings）字段、状态机与提交/确认流程
- [docs/v1.40.0-release.md](docs/v1.40.0-release.md)：v1.40.0 任务上下文隔离、分层知识库、质量门与 LLM 清洗变更方案
- [docs/v1.41.0-release.md](docs/v1.41.0-release.md)：v1.41.0 问题板外部问题跟踪提交
- [docs/v1.41.1-release.md](docs/v1.41.1-release.md)：v1.41.1 问题板提交反馈、tracker 超时/代理诊断与 CLI 帮助修复
- [docs/v1.41.2-release.md](docs/v1.41.2-release.md)：v1.41.2 运行日志与 tracker 系统代理修复
- [docs/v1.41.3-release.md](docs/v1.41.3-release.md)：v1.41.3 日志级别按业务收敛
- [docs/v1.41.4-release.md](docs/v1.41.4-release.md)：v1.41.4 Tracker 字段 LLM 精简与可配置上限
- [docs/v1.41.5-release.md](docs/v1.41.5-release.md)：v1.41.5 Finding 详情标题与分条展示修复
- [docs/v1.42.0-release.md](docs/v1.42.0-release.md)：v1.42.0 切片上下文隔离、派遣任务与自动回切（历史；dispatch 模型见 v1.42.5 修订）
- [docs/v1.42.1-release.md](docs/v1.42.1-release.md)：v1.42.1 失败恢复与重启修复
- [docs/v1.42.2-release.md](docs/v1.42.2-release.md)：v1.42.2 问题板实时刷新与五色状态语义统一
- [docs/v1.42.3-release.md](docs/v1.42.3-release.md)：v1.42.3 当前运行会话选择与空白 run 日志说明
- [docs/v1.42.4-release.md](docs/v1.42.4-release.md)：v1.42.4 侧栏分组标题排版与开发方署名
- [docs/v1.42.5-release.md](docs/v1.42.5-release.md)：v1.42.5 派遣子任务模型修正、回切状态机与 runtime subagent
- [docs/v1.42.6-release.md](docs/v1.42.6-release.md)：v1.42.6 切片关联角色执行上下文
- [docs/v1.42.7-release.md](docs/v1.42.7-release.md)：v1.42.7 默认 Cindy 助理、首次安装清理与 assign 修复
- [docs/v1.43.0-release.md](docs/v1.43.0-release.md)：v1.43.0 subagent 提示编排、驳回唤醒与整体工程修复
- [docs/v1.44.0-release.md](docs/v1.44.0-release.md)：v1.44.0 旁路验证节点、按步骤 subagent 提示与 Windows 编码加固
- [docs/v1.44.1-release.md](docs/v1.44.1-release.md)：v1.44.1 context_return 死标记修复与看门狗有界等待
- [docs/v1.45.0-release.md](docs/v1.45.0-release.md)：v1.45.0 协作方式判断、角色一致性与 D1–D4 收尾
- [docs/v1.45.1-release.md](docs/v1.45.1-release.md)：v1.45.1 角色删除关闭委派、dispatch 通知补投与 subagent 幽灵收尾
- [docs/v1.45.2-release.md](docs/v1.45.2-release.md)：v1.45.2 收件箱委派验收、审批参与者预览与评测实跑
- [docs/v1.48.9-release.md](docs/v1.48.9-release.md)：v1.48.9 结构化 feedback_rules 与工作流 500 兼容修复
- [docs/v1.48.8-release.md](docs/v1.48.8-release.md)：v1.48.8 工作流模板删除与任务详情工作流页刷新修复
- [docs/v1.48.7-release.md](docs/v1.48.7-release.md)：v1.48.7 角色删除活跃会话拦截与历史显示快照
- [docs/v1.48.6-release.md](docs/v1.48.6-release.md)：v1.48.6 finding 详情静默刷新
- [docs/v1.48.5-release.md](docs/v1.48.5-release.md)：v1.48.5 finding 详情弹窗尺寸再放大
- [docs/v1.48.4-release.md](docs/v1.48.4-release.md)：v1.48.4 finding 详情居中弹窗与尺寸调整
- [docs/v1.48.3-release.md](docs/v1.48.3-release.md)：v1.48.3 安全 finding 详情页报告式纸张重设计
- [docs/v1.48.2-release.md](docs/v1.48.2-release.md)：v1.48.2 finding 确认弹窗加固与外部编号徽标统一
- [docs/v1.48.1-release.md](docs/v1.48.1-release.md)：v1.48.1 问题板确认弹窗与主题知识库视觉修复
- [docs/v1.48.0-release.md](docs/v1.48.0-release.md)：v1.48.0 状态单写者、子任务统一投影、OpenAPI 契约、CIC 冷唤醒
- [docs/v1.47.1-release.md](docs/v1.47.1-release.md)：v1.47.1 实时刷新与 spawn 状态机修复、系统备注归属、workflow 子代理标记
- [docs/v1.47.0-release.md](docs/v1.47.0-release.md)：v1.47.0 HITL 认证隔离、对象级授权、workflow CAS 与知识收割加固
- [docs/v1.46.0-release.md](docs/v1.46.0-release.md)：v1.46.0 知识入库必须条款、智能补全、任务完成自动收割与弹窗冻结
- [docs/operations.md](docs/operations.md)：打包、备份/迁移/重置、卸载
- [docs/troubleshooting.md](docs/troubleshooting.md)：详细排查
