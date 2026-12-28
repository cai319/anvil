# v1.8x 兼容性矩阵（Anvil 1.89.1）

本文列出 v1.8x 相对 v1.7x 的数据库、API、CLI、事件、Manifest 与迁移差异。
规范依据：v1.8x spec 第 4.13 节与附录 E/F；实现以本仓库代码为准。
状态机（持久化最小状态 + 派生 readiness）与模块边界的定稿参考见
[state-machine.md](state-machine.md)、[ARCHITECTURE.md](ARCHITECTURE.md) 与
[MODULES.md](MODULES.md)；配置/开关以生成的 [CONFIG.md](CONFIG.md) 为准。

## 1. 数据库 schema 4 → 5

| 项目 | v1.7x（schema 4） | v1.8x（schema 5） |
|---|---|---|
| 启动行为 | 旧库自动备份后在线迁移 | **新库直接 v5**；已存在的 v4/更早库**失败关闭** |
| 在线迁移 | `anvil upgrade --migrate` | 禁用；只提示离线转换命令 |
| 兼容路径 | — | `anvil migrate-1.8x --from <v4.db> --to <v5.db>` |
| 反向兼容 | — | v5 库不能被 1.7x 打开 |
| 源库 | — | 转换器只读打开，绝不修改 |

### 1.1 新增/权威的 v5 表

- 执行身份：`workflow_slices`、`workflow_nodes`、`cycles`、`loop_items`
- 定义快照：`workflow_revisions`
- 拆分计划：`cycle_split_plans`、`cycle_materials`
- 上下文：`context_slots`、`context_inbox_cursors`、`context_manifests` 的显式坐标列
- Working Set / 证据 / 发布：`cycle_working_sets`、`working_set_bindings`、
  `entry_material_deliveries`、`entry_material_reads`、`candidate_versions`、
  `agent_evidence`、`acceptance_evidence`、`evidence_releases`
- 迁移审计：`migration_quarantine`、`workflow_shadow_quarantine`
- 收件箱已阅：`inbox_acknowledgements`（1.81.8 新增，`CREATE TABLE IF NOT EXISTS`，
  不改变 schema 版本）

### 1.2 兼容列与旧表

- 转换器会**结构克隆**源库表，旧行保持只读可查；歧义行不进入活跃地址，而是写入
  `migration_quarantine`（含 `source_table` / `source_pk` / `reason` / `raw_json`）。
- `workflow_steps` 在 v5 中保留为**同事务兼容投影/view**；`workflow_slices` 是 Flat
  Step Slice 与执行状态的单一事实表（无 `cycle_id` 的 Flat Step 直接实例化 canonical
  Slice）。应用层写入先落 `workflow_slices` 并在同一事务投影到 `workflow_steps`；
  旧路径直写 `workflow_steps` 由兼容触发器镜像，投影漂移由 `slice_projection_drift`
  不变量审计捕获。**公共 Slice/Cycle 读模型不再读取 `workflow_steps`**（只读
  `workflow_slices` / `workflow_nodes` / `cycles`）。
- `role_task_sessions` / `role_inbox_cursors` 的旧列保留可读；v5 权威地址在
  `context_slots` / `context_inbox_cursors`。

### 1.3 坐标规则

- Slice：`slice_id`（公开/上下文/证据统一使用）。
- Cycle：`cycle_id`，由 `(workflow_id, loop_item_id, cycle_key)` 派生；`cycle_key`
  仅作响应标签。
- Loop：`loop_item_id`；嵌套 loop 用 `loop_items.path` / `workflow_nodes.path` 表达。
- Flat Slice：`cycle_id IS NULL`；不合成 Cycle。

## 2. API

`GET /api/v1/system/meta` 是兼容性探针，返回：

| 字段 | 值/含义 |
|---|---|
| `schema_version` | `5` |
| `database_schema_version` | 当前库版本（v5 为 `5`） |
| `target_schema_version` | `5` |
| `definition_schema_version` | `2` |
| `api_version` | `v1.8x` |
| `event_schema_version` | `2` |
| `build_version` | 当前构建版本（`anvil.version.VERSION`，随发布更新；当前为 `1.89.1`） |
| `conversion_required` | v4/更早为 `true`；v5 为 `false` |
| `conversion_status` | `requires-1.8x-conversion` / `up-to-date` |
| `migration_state` | schema/migration registry 状态：`up_to_date` / `pending` / `failed` / `requires_conversion` / `newer` |
| `migration` | registry 摘要：`state`、`schema_version`、`current_version`、`target_version`、`applied`、`pending`、`failed` |

### 2.1 输入

`slice_key`、`body_step_id`、`loop_id`、`loop_header_id`、`cycle_key` 作为请求体或
查询参数一律 **422**（即使同时传了 canonical 字段也不放行），响应给出稳定提示：
`legacy <old> input is no longer accepted; send <new> instead (migration: rename ...)`。

| 旧输入 | canonical |
|---|---|
| `slice_key` | `slice_id` |
| `body_step_id` | `logical_step_id` |
| `loop_id` / `loop_header_id` | `loop_item_id` |
| `cycle_key` | `cycle_id` |

### 2.2 输出

- Slice/Cycle 公开字段为 `slice_id`、`logical_step_id`、`loop_item_id`、`cycle_id`；
  `cycle_key` 作为展示标签保留，但不接受为筛选输入。
- `GET /workflows/{wid}/slices` 保持既有三层响应形状（`workflow_id/task_id/loops/
  cycles/slices`），但执行事实来自 v5 表。
- `GET /workflows/{wid}/cycles`、`GET /workflows/{wid}/execution-slices` 为 canonical
  分页读接口；flat Slice 的 `cycle_id` 为 `null`。
- `GET /tasks/{tid}/workflow` 等响应递归移除 legacy `slice_key`/`source_slice_key`/
  `current_slice_key`/`context_slice_key` 字段。

新增/稳定的 v1.8x 接口（详见 `docs/cli-reference.md` 与 OpenAPI）：

- 上下文槽：绑定/决策/列表/回收
- Working Set：提交/绑定、entry material 交付/读取
- 证据：候选注册、Agent/Acceptance 证据、release/verify
- 回复：task/cycle/slice 范围的 mention reply
- 可见性：`GET /runs/{rid}/visibility`
- 系统：`GET /system/meta`、`GET /system/reconcile`

`GET /inbox` 条目新增 additive 字段 `task_title`、`actor`、`actor_kind`；
1.81.8 再新增 `notice_count`（通知条数）、mention 条目的 `reply_required` /
`notification` 语义；聚合口径中 `count` 只统计需要动作的条目。1.81.8 时期前端采用
「全部 / 待决策 / 待回复 / 待跟进 / 通知」筛选桶，仅通知条目可通过
`POST /inbox/ack` 手动已阅。**v1.87.7 起**：`/inbox` items 只含需要 human
决策的 L1/L2 条目（问题板最终汇总卡使用独立 `board` 桶）；`count` 只统计主决策条目，
不计入 `board` 桶（前端按 items/bucket 单独派生问题板计数）；L4 通知不进入 items
（`notice_count` 保留兼容值 0；旧 ack 仍可用，L4 保留在 `/human-todos`/时间线），
前端移除「通知」页签；运行时提案的 `meta` 增加 `summary`、
`proposed_change_md` 与证据关联任务字段。

**v1.87.7 破坏性 API 变更（非纯 additive）**：移除
`POST /tasks/{tid}/issue-board/enable`（旧客户端会得到 404/405）；
`PATCH /tasks/{tid}` 请求把 `issue_board_enabled` 置为 `true` 现在返回 409（问题板只能在
创建任务时启用），置为 `false` 的既有语义保留。`FindingSummaryOut` 新增
gating/auto_pass/human_complete/review_ready/final_summary 字段与 `ReviewIn` 新增
`target_slice_id`/`target_step_id` 为 additive；`info.version` 为 `1.87.7`。

### 2.3 提及投递与旧数据回填（1.83.3）

- 一条 mention 在 `activities` 中仍是**一行消息**；新增 additive 表
  `mention_deliveries`（一行 per 收件人），不改变 `SCHEMA_VERSION=5`。
- 消息 payload 新增可选 `recipients`（slug 数组）、`thread_id`、`reply_to`；读取面
  还投影 `delivery_states`（收件人 → 状态）。旧的单值 `target` 继续有效，旧客户端
  仍可只发 `target`，新消息一律写 `recipients`。
- 回填：迁移为每条旧 `kind='mention'` activity 幂等插入 delivery。human 按
  `mention_lifecycle` 推导 `answered`/`read`，角色历史 target 标 `read`；旧 payload
  不回写。
- 两套读路径短期共存：有 `recipients` 时按列表渲染，否则回退 `target` 并只剥离
  开头单个 `@`。agent inbox 只读定向 delivery；human 收件项按
  `(task, sender)` 折叠最新一条。
- CLI/API：`anvil task mention` 的 `--to` 可重复；一个收件人仍发 `target`，多个收件人
  发 `mentions` 列表（API 字段）。`decision`/`reply_to`/`clarify` 仍只允许单个 human。

### 2.4 交付契约 / 完整性门禁（1.83.3）

- `workflow_steps.deliverables_json`：步骤声明的交付契约（category/ref/required）；
  提交时物化为 `task_deliverables` 并记录 sha256 快照（目录为 manifest 哈希）。
- `task_deliverables.deliverable_category`：语义类别
  `source|design|tests|run_instructions|report|poc|evidence|other`。
- 新增只读端点：
  - `GET /tasks/{tid}/deliverables/completeness`（required/covered/missing/stale）
  - `GET /tasks/{tid}/deliverables/{did}/entries`（目录索引，最多 500 条）
  - `GET /tasks/{tid}/deliverables/{did}/archive`（目录 zip 下载）
- 放行/终验：`task_readiness` 在 FINAL_REVIEW/ACCEPTANCE 注入
  `deliverables_missing` / `deliverables_stale`；旧任务无声明时仅对存在产品输出根
  的软件任务做保守推断，评估/测试任务的 target/input/evidence/test 目录不参与推断。
- 兼容：新增列幂等加列，`SCHEMA_VERSION` 仍为 5；旧显式条目 digest 为空不判过期。

### 2.5 提及请求身份与答复结算（1.86.1）

- `mention_deliveries` 的每一行现在是一条独立回复请求，新增 additive 列：
  `reply_required`、`source_context_address`、`target_context_address`、
  `reply_scope`、`answered_by_activity_id`、`handled_in_context_address`。
- mention payload 新增 `request_id`、来源/目标上下文地址与 `reply_scope`；读取面
  不再需要从线程/活动顺序猜测“这条答复对应哪条请求”。
- 答复 API 接受 `request_id`：只结算指定请求，回到请求方提问时的 slice/cycle
  上下文；答复必须发给请求作者，且只有请求收件人可以答复（403/400）。
- 不传 `request_id` 时只在唯一 open 请求下自动匹配；多条 open 时不猜测，写
  `mention.reply.ambiguous` 审计并保持 pending。pending decision 存在时回复在
  写入前返回 409，不产生半写。
- 迁移 `_migrate_mention_requests_v1` 幂等执行：旧 reply-required / decision
  mention 回填为 task 级地址的请求；`SCHEMA_VERSION` 仍为 5。
- 角色执行评价读取面新增 additive 字段 `eligible`：人工终止
  （`cancel` / `close_after_workflow_termination`）的任务返回 `eligible=false`
  且不返回评分行；任务 reopen 后恢复资格。

### 2.6 任务工作区单写者（1.86.1）

- 同一任务工作区的并发回合由 durable lease（资源键 `workspace:<task_id>`）
  串行化；等待上限由 `ANVIL_WORKSPACE_LEASE_WAIT`（默认 600 秒）控制。
- 不新增表/列/API 字段；行为变化限于同任务并发写入，不同任务互不影响。
- 进程退出、异常终止与强制 kill 都释放租约，避免残留租约阻塞后续回合。

### 2.7 canonical Flat Slice 单一事实源（#474）

- **持久化状态保持精简**：Slice 仅持久化
  `pending|running|submitted|approved|skipped|failed|rejected`；`ready` 与
  `Blocked(reason)`（`dependency` / `failed_dependency` / `lane_barrier` /
  `cycle_gate` / `retry_backoff` / `awaiting_human` / `role_busy` /
  `runtime_busy` / `budget`）不落库，由唯一 readiness oracle 实时派生。
- `GET /workflows/{wid}/execution-slices` 与 `GET /workflows/{wid}/flat-slices`
  返回 canonical Slice 生命周期（`status` / `run_id` / `lease_id` /
  `fence_token` / `recovery_count` / `failure_reason` / `next_retry_at` /
  `updated_at`）与派生 `ready` / `blocked_reason` / `blocked`；Flat Slice 的
  `cycle_id` 恒为 `null`。`GET /workflows/{wid}` 的 `dispatch.pending[]` 增加
  `slice_id` 与 `status`。
- CLI：`anvil slice list <wf>` / `anvil slice show <wf> <slice-id>`（也支持
  `anvil workflow slices <wf>`）只读展示生命周期与阻塞原因；`anvil step show <wf>`
  在 pending 行追加 `blocked_reason=...`。
- 不变量：`anvil invariants` / `GET /system/invariants` 新增
  `slice_projection_drift`，检测 canonical Slice 与兼容投影的生命周期/坐标漂移。

### 2.8 调度内核 plan→commit 与 explain（#478）

- 调度器对每个 running workflow 先执行只读 `dispatch plan`（批量预取 Work Item
  Graph、显式边、活跃 run/Slice、角色/运行时/系统容量、等待与 lease 事实），再在
  单事务/savepoint 中提交 CAS + lease/fence + run + 事件；重复提交或竞争幂等。
- 同一角色容量默认 1（遵守角色定义 `concurrency.max_parallel`）；独立角色/Lane/Cycle
  在容量允许时并行；重试中的 Slice 优先于新 Slice；Lane 前置失败/待重试显式阻塞后续
  Cycle。所有 pending 项暴露固定枚举 `Blocked(reason)`。
- 模式：`ANVIL_SCHEDULER_DISPATCH_MODE=plan`（默认，已通过影子比对零差异后切换）、
  `shadow`（旧调度实际执行 + 新计划只读比对，差异写入 `audit` / `scheduler.dispatch.shadow*`）、
  `legacy`（回退旧内联调度）；布尔回滚开关 `ANVIL_SCHEDULER_PLAN_COMMIT=0` 强制回退。
- 解释接口（只读）：`GET /api/v1/workflows/{wid}/dispatch-plan`（别名 `/explain`）
  与 `anvil workflow explain <wf> [--json]`（别名 `workflow dispatch-plan`）；
  `GET /workflows/{wid}` 的 `dispatch.pending` 与 `anvil step show` 复用同一计划。
- 批量预取后查询数与 pending Slice 数无关，消除逐 Slice N+1 读取；诊断输出包含
  dispatch 顺序、逐项原因、资源分配与影子比对报告。

### 2.9 状态机定稿、模块边界与文档漂移（#493）

- **持久化状态最小集合**：Workflow `running|done|terminated`（草案审批在 board
  drafts）；Slice `pending|running|submitted|approved|skipped|failed|rejected`
  （canonical `workflow_slices.status`，`workflow_steps` 同事务投影）；Cycle
  `planned|published|rejected`；Cycle Split Plan `planned|validated|published|rejected`。
- **派生 readiness 不落库**：`ready` 与固定枚举 `Blocked(reason)`（`dependency` /
  `failed_dependency` / `lane_barrier` / `cycle_gate` / `retry_backoff` /
  `awaiting_human` / `role_busy` / `runtime_busy` / `budget`）由唯一
  `services/readiness.py` 实时派生；完整模型与状态转换见
  [state-machine.md](state-machine.md)。
- **模块边界**：[ARCHITECTURE.md](ARCHITECTURE.md) 生成模块 map、实际依赖边、
  `import_lint` 分层规则与已批准的 legacy lazy 边；[MODULES.md](MODULES.md) 生成
  owner/interface/invariants；[CONFIG.md](CONFIG.md)、[api-reference.md](api-reference.md)
  与 [state-machine.md](state-machine.md) 均由脚本生成并做 drift check。
- **发布说明冻结**：`docs/v*-release.md` 与 `docs/v*-acceptance.md` 为历史快照
  （`FROZEN-HISTORICAL` 标记 + `dev/contracts/frozen_docs.json` 摘要校验），不再随
  当前实现更新；过期/废弃开关说明只在历史页或 CONFIG 的 removed 列表保留。
- **本地文档**：`GLOSSARY.md`、`docs/adr/`、`docs/design/`、`docs/superpowers/` 按仓库
  约定仅本地保留；版本与 SHA-256 摘要登记在 `dev/contracts/local_docs_digest.json`
  （存在时校验，编辑后用 `dev/scripts/local_docs.py --write` 刷新）。
- 漂移检查统一由 `dev/scripts/check_docs_drift.py` 与 `check_drift.py` 的 `docs`
  类别执行，并接入 CI 与本地 `dev/scripts/check-contracts.sh`。

### 2.10 v1.88.0 其他架构收敛（文档同步）

- #469/#470/#476：Lane 失败屏障（`lane_barrier`）、失败 Slice 自动恢复/统一 durable
  recovery、lease fence 与脏标记重试；显式 Work Item Graph 边（dependency、
  lane_sequence、cycle_blocked_by、rework、failure_policy）。
- #473：Split Plan-only Cycle 生产（新 workflow 禁止静态/artifact Cycle；发布前精确
  覆盖/依赖/首片/物料/授权校验；发布与实例化单事务幂等）。
- #477：Wait Catalog 单一等待事实源（inbox/readiness/HumanTodo/closeout 同源）与统一
  决策生命周期。
- #479：HITL 边界收敛（关键 L1 永不降级；执行期非 gating `--need-reply` 降级为通知/
  本地恢复/角色协商）与 `--decision` 语义统一。
- #480：独立 verifier 终验与 Acceptance Evidence 候选版本绑定（实现者不能自判放行）。
- #482/#483：Context Packet 为默认唯一上下文路径（fail-closed，完整 Manifest）与按来源
  优先级裁剪/批量加载。
- #484：经验/RSI 作用域与质量门修复后默认启用 pinning/relevance/enforce；unpinned 仅
  迁移记录。
- #471/#485/#486/#487/#491/#492：typed 配置注册表与 profiles、生成式 API/模块/CONFIG
  文档与 OpenAPI breaking 门禁、use-case 边界/typed 错误信封、统一 durable work
  queue、SLO/指标与 CI 质量门禁。
- #494 继续跟踪清理：兼容执行表/镜像列、legacy 模板字段、废弃开关与 dead code；
  当前 `state_writers.json` 的兼容例外均显式登记并带移除计划。

### 2.11 遗留清理、移除到期门禁与回滚边界（#494）

- **已删除的兼容空开关**：`ANVIL_CONTEXT_PACKET_V18X`、
  `ANVIL_CONTEXT_ASSEMBLER_V2`、`ANVIL_WARM_DELTA_GENERIC`（removed in
  v1.88.0 #494），以及无运行期消费者的死配置
  `ANVIL_CHANNEL_KNOWLEDGE_PLANNING_CHARS`。前三个均已是 no-op：canonical
  Context Packet 是唯一上下文路径，通用热唤醒只走 canonical 增量投递。
  启动校验对它们失败关闭并给出迁移提示；`docs/CONFIG.md` 的 removed 列表
  保留说明。
- **CI 门禁**：`dev/backend/anvil/contract_audit.py` 与
  `tests/test_canonical_contract.py` 现在校验：
  - 每个 legacy allowlist 项必须有开放移除 ticket 与 `due_version`，或显式的
    永久豁免前缀 `n/a (...)`；已关闭 ticket（`#242`/`#275`）、未知 ticket、
    closed 状态或已到期版本都会失败；
  - `forbidden_paths` 中的已删除旧路径不得重新出现；
  - 源码中的 `ANVIL_*` 环境变量读取必须全部登记在 typed config registry。
- **仍保留的兼容面（由 #513 跟踪，限集成构建）**：
  - `workflow_steps` 投影表与双向兼容触发器、各表 `slice_key`/`source_slice_key`/
    `current_slice_key` 镜像列：调度、任务、API 与既有迁移/legacy 读兼容测试仍
    直接读写它们；删除需要同步迁移所有读模型与契约测试，超出 #494 安全范围。
  - legacy v1 模板字段/别名（`role_slots`/`role_slot`/`role_mapping`/`bound_role`）
    与 offline 迁移读取层：v1 存量模板仍可读取、校验与显式迁移到 v2；迁移读取层
    不需要删除。
  - 旧公共名称的输入拒绝/输出剥离守卫与事件 denylist 属于永久边界守卫（`n/a`），
    不再作为“待移除兼容代码”。
- **回滚边界**：本 ticket 不执行破坏性 schema 变更，v5 库可继续由旧构建打开所需
  数据；回滚到旧构建时旧环境变量会被旧构建重新接受，但新构建下这些变量会被拒绝，
  必须删除。`workflow_steps`/`slice_key` 的最终 contract 删除需另行备份并按
  `docs/migration-v1.8x.md` 的回退边界执行，不能与新构建双向回滚混用。

### 2.12 v1.88.2 证据契约与补齐状态

- 新工作流在审批时校验证据契约和独立验证要求。历史无契约工作流仍可按依赖关系读取兼容投影。已包含结构化契约的工作流不能通过缺失字段降级为历史模式。
- 支持补齐信息的任务与工作流响应增加布尔字段 `evidence_remediation_paused` 和 `context_remediation_paused`，默认为 `false`。旧响应缺字段时应保留兼容展示。`in_progress=false` 或 `next_at=null` 单独都不能证明已完成。
- 同一轮修复覆盖多个 Slice 时，父级范围内只计一次。两个独立修复各执行一轮，父级总计两轮。分页时整单摘要与当前页的统计范围不同。
- 升级保持 API `v1.8x`、事件 schema `2`、数据库 schema `5`。新增行为与操作步骤见[发布说明](v1.88.2-release.md)。

### 2.13 v1.89.0 工作流调度与审批

历史票 #467 已关闭。[#513](https://github.com/cai319/anvil/issues/513) 接管原有 40 项旧名登记，当前剩余 38 项，允许 1.89.1 兼容构建合入 release/v1.89，登记到 1.89.2 失效。正式发布前须先清理并验收。按[生产复核手册](migration-v1.8x.md#v189)在隔离副本验证，未通过前保留原服务。

- API 保持 v1.8x，事件版本保持 2，数据库保持 schema 5。首次连接补建 workflow_schedule 及相关触发器，重启时重新检查活动工作流。调度版本只表示输入可能变化，不能当作审批或派发许可。
- 新建工作流的高风险和不可逆决定需要人工参与。历史工作流保留原有绑定。拆分计划只在对应工作流和 Cycle 内消费依赖。
- 旧 Step 与标准 Slice 并存时，已提交的审核门优先按标准 Slice 读取。仅有旧 Step 的历史库保留回退读取。详见[版本说明](v1.89.0-release.md)。


### 2.14 v1.89.1 工作流提案与角色投递

- API 仍为 v1.8x。没有复核安排的工作流沿用原批准请求。审批含安排的草案时，提交单个草案 ID、当前 `expected_draft_revision` 和确认后的 `quality_review_plan`。显式空数组会移除已有安排。遇到版本冲突时，重新读取提案并核对后再提交。
- 已决定事项通过 `quality_review_refs` 关联同任务内的具体版本。旧问题保留原有归属和权限。旧程序无法执行新版复核要求，见[回退说明](operations.md#v189-upgrade)。
- 持久角色投递使用独立写入和超时检查。管道写完不能证明代理已完成工作，恢复前核实实际副作用。参见[投递与调度活性设计](v1.89/DELIVERY-1.89.1.md)。

## 3. CLI

| 命令 | 行为 |
|---|---|
| `anvil --version` | `anvil <version>`（与 `anvil.version.VERSION` 一致） |
| `anvil upgrade --check` | 报告 `current/expected/target`、`pending/newer`、`conversion_status`、`migration_state`；v4 退出 3 并显示 `requires-1.8x-conversion` |
| `anvil upgrade --backup` | 仍在线的只读备份（不改 schema） |
| `anvil upgrade --migrate` | **仅 v5 可用**；v4/更早退出 3，提示离线转换，不写库；报告迁移状态 |
| `anvil upgrade --doctor` | integrity/schema/migrations/备份目录/运行态对账 |
| `anvil migrate-1.8x` | 离线 v4→v5：`--from/--to/--dry-run/--report/--quarantine/--reconcile/--no-reconcile/--import-native-sessions/--verify-native-sessions/--json` |
| `anvil task mention --to human` | 1.81.8 默认仅通知；执行期先角色协商/本地重试，只有真实 gating 才加 `--need-reply`（非 gating 会被降级为通知/本地恢复/角色协商，不生成阻塞待办）；正式 slice 决策用 `--decision`（仅 slice run 执行角色，L1 永不降级）；草案/审批就绪用 `--park` |
| `anvil task mention --to a --to b --to c` | 1.83.3 `--to` 可重复：一次请求只写一条消息，每个收件人一行 delivery |
| `anvil task mention --to <requester> --request-id <id>` | 1.86.1 精确结算指定 @ 请求并回到请求方提问上下文；无 `--request-id` 时仅在唯一 open 请求下自动匹配 |

## 4. 事件 / SSE

- `event_schema_version=2`（`anvil.version.EVENT_SCHEMA_VERSION` 与
  `anvil.event_catalog` 一致）。
- 事件行与 SSE 信封带 canonical 坐标：`workflow_id`、`slice_id`、`cycle_id`、
  `loop_item_id`、`run_id`、`attempt_id`；旧的 `slice_key` 不再作为权威地址。
- 事件类型/字段仍由 `tests/test_event_catalog_contract.py` 固定；新增字段为 additive。
- `message.mention` payload 在 1.83.3 增加可选 `recipients`/`thread_id`/`reply_to`/
  `delivery_states`；1.86.1 再增加 `request_id`、来源/目标上下文地址与 `reply_scope`。
  `target` 保留为旧单地址，`additionalProperties` 仍为 true。

## 5. Context Manifest / CIC

- `manifest_schema_version=2`。
- v1.88.0（#482）：v1.8x Context Packet 是默认且唯一的上下文收集路径。
  removed in v1.88.0（#494）：兼容空开关 `ANVIL_CONTEXT_PACKET_V18X` 已删除，
  启动校验会拒绝该变量并提示删除；不存在恢复 legacy CIC/WakePacket 回退的开关。
- 非法/跨 Workflow/Task 地址（`InvalidContextAddress`）、禁止块
  （`ForbiddenBlockIncluded`）与缺失必选块（`MissingRequiredInput`）均 fail-closed，
  返回可操作原因并写入 `context_manifests(kind=context_packet, delivery_status=blocked)`
  与 `context_packet.blocked` 审计，不回退 legacy。
- Manifest 精确记录：实际交付块（`blocks`）、未交付块（`omitted`）、裁剪记录
  （`trims`）、来源/版本/digest、会话模式（resume/fresh）、恢复位置与
  `degrade_reason`（含 `session_mode_downgraded` / `missing_required` 等）。
- 必需块不裁剪；可选块裁剪必须记录原因。
- v1.88.0（#483）：可选块按来源逐项保留（不再合并成一个 knowledge/timeline
  大块），预算不足时按来源优先级（数值越小越优先）裁剪/省略，并在
  `blocks`/`omitted`/`trims` 中逐项记录 `priority`、`order`、`source`、
  `source_ids`、`version` 与裁剪原因；必需块始终完整交付。
- 依赖（Slice + 最新 run / Working Set run）、Cycle 物料与 Agent Evidence 均
  批量加载（查询数与行数无关），并跳过已由 `task_shared` / 显式块交付的
  重复 `task_knowledge` 组装。
- 地址类型在原有 6 类之外补充 `task_wake`（任务级普通唤醒）与 `global`
  （无任务全局/辅助唤醒），后者携带 `stage_input` 中的队列输入。
- 同一 Slice 的后续轮次绑定已发布 Working Set，不自动追随最新版本。

## 6. 离线转换器（`anvil migrate-1.8x`）

| 维度 | 行为 |
|---|---|
| 源库 | 只读（`mode=ro` + `query_only`），转换前后校验 SHA-256 |
| 目标库 | 独立 v5 文件；单事务写入；可丢弃重建；已有无效/异源目标 fail-closed 不改写 |
| 版本 | 源 `schema.version<=4`；目标 `schema.version=5` + `migrate.v18x.target_version=5` + `migrate.v18x.state=applied` + 源指纹 |
| 幂等 | 重跑按源指纹 + native session 策略收敛，不重复行 |
| 歧义 | 写入 `migration_quarantine`，不猜测 |
| 对账 | 行数/关系/逻辑摘要/目标版本与迁移状态；新目标事务内对账，mismatch 回滚并清理新建目标 |
| 凭证 | `sessions.token`、`mcp_servers.env_json` 等永不复制 |
| native session | 默认不导入；可选 best-effort，活跃会话需 `--verify-native-sessions` |
| Windows | UTF-8、POSIX 分隔符归一化、空格/`#`/Unicode 路径、只读 URI |

## 7. 回退边界

1. 切换前：源 v4 未改动，可继续用 v4 或重建 v5。
2. 切换后：v5 新事实不回写 v4；切回会丢失新增事实。
3. 回退：停 1.8x → 保留 v5/报告 → 使用源 v4 或切换前备份。
4. 禁止 1.7x 指向 v5 在线库。

## 8. 证据

兼容性由以下测试门禁固定：

- 契约：`tests/test_canonical_contract.py`、`tests/test_api_models_split.py`、
  `tests/api/test_task_api_split.py`、`tests/test_openapi_contract.py`
- 迁移：`tests/test_v18x_migrate.py`、`tests/test_v18x_rollback_boundary.py`、
  `tests/test_schema_registry.py`、`tests/test_schema_version.py`、`tests/cli/`
- 读模型：`tests/test_v18x_execution_read_model.py`、
  `tests/api/test_v18x_execution_read_model_api.py`、
  `tests/test_v18x_slices_read_model.py`
- 事件/坐标：`tests/test_event_catalog_contract.py`、`tests/test_v18x_r_invariants.py`
