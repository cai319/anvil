# 运维、打包与数据管理

> 作者 / 维护者：ikaruga 00818083

> 本文承接 README 的运维细节：升级、打包、备份/迁移/重置、卸载与清理。

<a id="v189-upgrade"></a>
## v1.89 工作流调度与升级

当前仅允许[只读盘点与副本演练](migration-v1.8x.md#v189)。正式发布和下列切换步骤必须先完成 [#513](https://github.com/cai319/anvil/issues/513) 迁移验收并通过 `python dev/scripts/check_release_readiness.py`。

1. 记录当前构建、数据目录、在运行的 Run 与待审批项。暂停派发并停止旧服务，备份业务库、图数据库、配置和工作目录。使用 SQLite 一致性备份，不能只复制正在写入的主文件。
2. 在独立的源码构建目录进入 `dev/frontend`，依次执行 `npm ci --include=dev`、`npx tsc --noEmit`、`npm run rebuild`。构建通过后再部署完整的 `dist`。不要在正在提供服务的静态目录里直接清理重建。遇到缺包或脚本警告时查阅[前端依赖排查](troubleshooting.md#frontend-deps)。
3. 使用同一数据目录启动一个新后端。核对 `GET /api/v1/system/meta` 的 `build_version`、`dev/frontend/dist/version.json` 的 `version` 和 `anvil --version` 均为 1.89.1。首次连接会创建工作流调度表和触发器。启动首轮全查，后续按变更、截止时间和轮转推进。
4. 等待态先排查依赖、审批、租约和重试时间。维护时会重查普通平铺生产步骤，涉及验证、上游证据和活跃补证的候选在每次入选时复查。人工待办按来源对账，已有卡片保持原身份。
5. 若审批后重复启动、跨执行读错证据或等待项丢失，停止新派发并核对审计及外部操作。停止新版后再回退程序，必要时在隔离目录从备份恢复并核对备份后的写入。不要同时启动两个调度器。

**切换验收**  用测试任务分别检查普通工作流、带「决策与复核」的提案和角色间 @ 回复。旧客户端不能静默批准含复核安排的提案，请更新页面后重新核对。查看运行日志系统快照，确认多轮调度持续推进。模拟不读输入的角色时只使用隔离环境，按[调度排障步骤](troubleshooting.md#scheduler-progress)核对其他角色进度。

**回退注意**  记录已授权且尚未完成的复核事项。旧后端无法执行这些约束，回退期间暂停相关交付。首次启动清理已触发的一次性提醒并记录审计，恢复旧记录需要升级前的数据库备份。

## 自动补齐与恢复

Anvil 在派发前检查缺失的证据和语境。补齐只针对当前工作流内符合条件的目标。普通就绪步骤仍由正常调度推进。补齐记录、关联 Run 与事件在同一事务内落库。

| 进程配置 | 默认值 | 运维含义 |
|---|---:|---|
| `ANVIL_EVIDENCE_REMEDIATION_ENABLED` | `true` | 控制自动补齐。关闭后不再自动发起补齐，已经启动的 Run 需单独核对 |
| `ANVIL_EVIDENCE_REMEDIATION_MAX_ATTEMPTS` | `1` | 每个 Slice 在每条策略下的自动尝试上限，达到上限后进入升级或退避 |
| `ANVIL_EVIDENCE_REMEDIATION_MAX_BACKOFF_SECONDS` | `1800` | 退避间隔上限，达到上限后仍可继续重试 |

修改环境变量后重启后端。恢复前核对本次执行的实际交付物与未结束的 Run。重新开启时观察目标、轮次和下一次重试时间。不要手工删除历史补齐记录或以空证据绕过验证。全部配置见 [CONFIG.md](CONFIG.md)。

## 文档定稿、生成物与漂移检查（v1.88.0 / #493）

- **定稿参考**：状态机（持久化最小状态 + 派生 readiness）见
  [state-machine.md](state-machine.md)；模块边界/分层见
  [ARCHITECTURE.md](ARCHITECTURE.md) / [MODULES.md](MODULES.md)；配置与开关见
  [CONFIG.md](CONFIG.md)；API 参考见 [api-reference.md](api-reference.md)。以上生成物均由
  `dev/scripts/gen_*_docs.py --check` 与 `scripts/check_drift.py` 校验。
- **文档漂移门禁**：`python dev/scripts/check_docs_drift.py` 校验 README 默认值/开关数量与
  typed registry 一致、文档环境变量已登记、已移除开关只在带删除说明的段落出现、CLI 参考覆盖
  全量命令树且不含 legacy 选项、废弃文档带历史标记、发布/验收说明已冻结。
- **发布说明冻结**：`docs/v*-release.md` 与 `docs/v*-acceptance.md` 顶部带
  `FROZEN-HISTORICAL` 标记，摘要登记在 `dev/contracts/frozen_docs.json`；历史页面不再随实现
  更新（过期描述以冻结页为准）。新增发布说明后运行
  `python dev/scripts/check_docs_drift.py --freeze`（插入标记并重建摘要）。
- **本地文档**：`GLOSSARY.md`、`docs/adr/`、`docs/design/`、`docs/superpowers/` 不随仓库发布；
  版本与 SHA-256 摘要登记在 `dev/contracts/local_docs_digest.json`。存在本地文档时
  `check_docs_drift.py` 会校验摘要，编辑后运行
  `python dev/scripts/local_docs.py --write` 刷新（`--draft-markers` 列出待定稿标记）。
- **CI/本地入口**：`.github/workflows/ci.yml` 的 quality job 与
  `dev/scripts/check-contracts.sh` 都会运行 `scripts/check_drift.py`（含 `docs` 类别）。

## 可观测性、SLO 与 request_id 链路（v1.88.0 / #491）

- **系统指标**：`GET /api/v1/system/metrics`（仅人类令牌可读）在原有 RSS/连接池/
  调度最后 tick/SSE/投递队列/DB 大小之外，新增 `slo` 段：
  - `scheduler`：每个 phase 的累计耗时直方图（p50/p95/p99）与失败数/最后错误；
  - `recovery`：进程累计 + `persisted`（从 SQLite 推导，重启不丢）的恢复成功数/失败数/
    耗尽数/成功率/MTTR（Run 与 Slice）；
  - `retry_backoff`：按 cause 的重试次数与退避秒数直方图；
  - `lease`：获得/冲突/续租/释放/过期/回收/fence 与 owner 违规计数及当前活跃租约；
  - `human_wait`：开放 `human_todos` 数量/按 kind/阻塞数/年龄/SLA 超期/待决策包/等待 run；
  - `context_packet`：Context Packet 耗时、字符数、估算 token 数与 blocked/缺失必选；
  - `workflow`：workflow/Slice/Run 状态计数与按 stage 的耗时直方图；
  - `queue`：Run 投递队列深度/等待直方图、pending wake request、待重试退避步骤；
  - `frontend_chain`：前端请求链路计数/错误率/延迟直方图/最近 request_id；
  - `thresholds` 与 `alerts`：阈值来自 `ANVIL_SLO_*` 环境变量（见 `config.py`）。
- **重置语义**：`reset_semantics` 明确标注进程计数/直方图从进程启动累计、重启归零，
  `slo_metrics.reset()` 可显式清零并记录 `reset_at`；`recovery.persisted`、`human_wait`、
  `workflow`、`queue`、`lease.active` 由 SQLite 只读推导，重启后保持。
- **request_id 贯穿**：客户端可传 `X-Request-Id`（或由访问中间件生成），响应头回显，
  访问日志 `id=...`、调度/运行日志 `[request_id=...]` 与 Run 日志首行
  `request_id=...` 使用同一值；`runs`/`workflows`/`wake_requests` 持久化该列
  （additive 迁移 `schema.request_trace_v1`），调度器处理工作流/唤醒请求时恢复该上下文。
  前端 `authFetch` 自动发送 `X-Request-Id`，并按批次上报到
  `POST /api/v1/system/frontend-metrics`（仅人类）。
- **基线对比**：
  ```bash
  cd dev
  python -m scripts.benchmarks.slo_baseline \
    --compare-baseline scripts/benchmarks/results/slo-baseline.json
  ```
  比较调度 tick/Context Packet 延迟与大小、恢复成功率/MTTR、队列/等待/前端链路；
  超出容差或出现 critical 告警时退出码非零。基线快照位于
  `dev/scripts/benchmarks/results/slo-baseline.json`。

## Durable work queue / worker 契约（v1.88.0 / #487）

后台作业（`background_jobs`）、持久化 run 投递（`run_deliveries`）与跨进程唤醒
（`wake_requests`）各自保留权威表与状态词表，但共享同一套 durable work-queue
契约（`anvil.services.work_queue`）：

- **claim token + fence**：worker 领取时写入一次性 `claim_token` 并递增每行单调
  `fence`；`heartbeat`/完成/失败/重新排队都校验 token + fence + 未过期 lease，旧
  owner 在 lease 过期或行被重新领取后无法覆盖结果（`ConflictError` / 领域 wrapper
  返回 `False`）。
- **heartbeat + lease**：领取写入 `heartbeat_at` 与 `lease_expires_at`（默认 TTL 来自
  `ANVIL_WORK_QUEUE_LEASE_SECONDS=60`；投递/唤醒仍可用各自既有配置覆盖）。后台作业
  worker 在 handler 运行期间周期续租；崩溃/重启后过期 claim 由统一 reconcile 回收。
- **重试**：失败经共享指数退避（`attempt < max_attempts` 时回到 queued 并写
  `next_available_at`；否则进入终态）记录原因，不再由各后台机制自建重试循环。
- **幂等键**：`idempotency_key` 在非空时唯一；后台作业按 `(kind, key)`，投递/唤醒
  按 `key` 去重，重复提交/投递返回同一记录而不重复生效。
- **队列溢出**：后台作业超过 `ANVIL_BACKGROUND_JOB_MAX_PENDING` 时返回 429
  （不插入半成品行）；run 投递超内存深度仍保留在权威表排队并由 reconcile 恢复，不丢任务。
- **scheduler 只做周期 reconcile**：每 tick 统一回收三个队列的过期 claim，再恢复
  到期的后台作业；唤醒/投递/后台作业自身不再各自实现 lease 过期恢复。
  `GET /api/v1/system/metrics` 顶层 `work_queue` 暴露各队列计数/过期 lease；
  后台作业 API additive 暴露 `fence`/`heartbeat_at`/`lease_expires_at`/
  `next_available_at`（内部 `claim_token` 不返回给 API 客户端）。
- 故障注入与幂等回归：`dev/tests/test_work_queue.py`、
  `dev/tests/test_work_queue_consumers.py`、`dev/tests/test_work_queue_faults.py`。

## 升级到 v1.8x（当前 v1.87.7，离线 v4→v5 转换）

> **本版不允许在线迁移。** v1.8x 只打开 `schema.version=5`；检测到 v4/更早数据库时
> 后端启动与 `anvil upgrade --migrate` 都会失败关闭。v5 库不能被 1.7x 打开。

1. 停止后端与所有 Agent 子进程，确认没有进程写 `data/anvil.db`。
2. 备份整个 `data/`（含 `agents/`、`repos/`、`runtimes/`、`task-workspaces/`）。
3. 离线转换到**新的目标路径**（源库只读不动）：
   ```bash
   anvil migrate-1.8x --from /path/to/data/anvil.db \
     --to /path/to/data-v5/anvil.db \
     --report /path/to/migrate-report.json \
     --quarantine /path/to/migrate-quarantine.json
   ```
   Windows 路径支持反斜杠/空格/中文；JSON 报告固定 UTF-8。
4. 更新代码/安装包并重建前端，然后把 `ANVIL_DATA_DIR`（或 `ANVIL_SQLITE_PATH`）
   指向新的 v5 数据目录/库，再启动后端。
5. 自检：
   ```bash
   anvil --version                 # 预期 anvil 1.87.7
   anvil upgrade --check           # current_version=5, conversion: up-to-date
   curl -s -H "X-Anvil-Session: <token>" http://127.0.0.1:7317/api/v1/system/meta
   anvil upgrade --doctor
   ```
6. 回退边界：切换前源 v4 未改动，可直接回退；切换后 v5 接收的新事实不会回写 v4，
   切回会丢失这些新增事实。不要让两个版本指向同一个在线库。详见
   `docs/migration-v1.8x.md`、`docs/v1.87.7-release.md`、`docs/v1.87.6-release.md`、`docs/v1.87.5-release.md`、`docs/v1.87.4-release.md`、`docs/v1.87.3-release.md`、
   `docs/v1.87.2-release.md`、`docs/v1.87.1-release.md`、`docs/v1.87.0-release.md`、
   `docs/v1.86.0-release.md`、`docs/v1.81.0-release.md` 与
   `docs/v1.80.0-release.md`。

## 升级到 v1.87.7（任务执行门控、问题板收口与收件箱收敛）

`SCHEMA_VERSION=5` 不变，**无 DDL/迁移**；OpenAPI 有破坏性变更（移除
`POST /tasks/{tid}/issue-board/enable` 路由，`PATCH /tasks/{tid}` 启用 `issue_board_enabled`
返回 409），并 additive 新增 `FindingSummaryOut` gating/auto_pass/human_complete/
review_ready/final_summary 等字段与 `ReviewIn` 的 `target_slice_id`/`target_step_id`
（`info.version` 同步为 `1.87.7`）；后端/前端需一起更新，旧 v5 库直接打开：

1. 停止后端并备份 `data/`，更新代码/安装包并重建前端（`cd dev/frontend && npm run rebuild`），重启后端。
2. 行为要点（详见 `docs/v1.87.7-release.md`）：
   - 活跃澄清期间 service 层拒绝 `task claim`/`task submit`/planner；`plan_first` 且
     `todo` 的任务 claim 需简报已 `confirmed`/`skipped`；普通直接任务不受影响。
   - 移除问题板后启用入口（`POST /tasks/{id}/issue-board/enable` 删除，PATCH 启用返回
     409）；Web 新建任务问题板默认勾选、可取消；存量已启用任务继续可读可写。
   - 空问题板（0 有效 finding + 无 reviewer）终审自动放行；无 reviewer 非空板全部已决后
     可由 human 安全结单；终审只被未决 gating findings 阻断（low/info 可批量确认）。
   - `/inbox` 只放需要 human 决策的 L1/L2；L4 通知/SLA 保留在 `/human-todos` 与时间线；
     问题板确认使用独立 `board` 桶且不在「全部」/`count` 主决策计数中；最终阶段每任务
     至多一张问题板汇总卡（含仅 low/info pending 时也展示最终汇总），执行中间无
     per-finding/board/review 卡，问题板未就绪不出死路 review 卡。
   - 终审驳回反馈默认路由到 workflow 最后物理切片会话（可指定 `target_slice_id`/
     `target_step_id`），不重置 workflow、不走 `task submit` 重交；反馈路由活跃期间
     非 human `task submit` 409。
3. 自检：`anvil --version`（预期 1.87.7）、`dev/scripts/verify-acceptance.sh`
   （含新增验收区域 ㉓）、`dev/scripts/check-contracts.sh`。
4. 回滚：本版无 schema 变化；回退代码/前端后即可（`SCHEMA_VERSION=5` 兼容）。注意
   回退后旧行为会重新把 L4 通知带入 `/inbox`，且问题板后启用入口恢复。

## 升级到 v1.87.6（澄清问题生命周期与简报确认闭环）

`SCHEMA_VERSION=5` 不变；新增 additive 幂等迁移（`clarification_question_records` 表、
`clarification_questions.blocking` 与 `clarification_question_records.evidence_json` 列），
旧 v5 库直接打开，无需离线转换或回填：

1. 停止后端并备份 `data/`，更新代码/安装包并重建前端（`cd dev/frontend && npm run rebuild`），重启后端。
2. 历史任务 `open_questions` 前缀只做读侧归一化（`[已接受]` 不等于 human 接受）；
   历史无维度问题覆盖度显示「历史问题未标注维度，无法计算覆盖度」，不产生具体维度警告。
3. 行为要点（详见 `docs/v1.87.6-release.md`）：`BriefSession` 持久化问题生命周期与
   human 接受；简报卡只读系统门控与可见原因；仅有待接受开放问题时点击「确认规划」由
   后端同事务接受并确认；确认/接受/编辑携带 `expected_version`，并发返回 409；
   Cindy 结构化提问/收束与历史未分类覆盖度语义。
4. 自检：`anvil --version`（预期 1.87.6）、`dev/scripts/verify-acceptance.sh`、
   `dev/scripts/check-contracts.sh`。

## 升级到 v1.87.5（历史数据场景性能加固）

`SCHEMA_VERSION=5` 不变；新增 additive 幂等迁移（`run_deliveries`、
`lesson_consolidation_shadow`、`background_jobs` 表及任务列表/保留/run 索引；
新库启用 `auto_vacuum=INCREMENTAL`），旧 v5 库直接打开，无需离线转换或回填：

1. 停止后端并备份 `data/`，更新代码/安装包并重建前端（`cd dev/frontend && npm run rebuild`），重启后端。
2. 默认启用有界 SQLite 连接池（8 连接、2 MiB 页缓存、关闭 mmap）与历史保留
   （每小时 `maintenance.history_retention`、启动一次幂等孤儿清理；#457 起见终态
   `run_deliveries`/`background_jobs` 亦按保留期清理，队列投递失败默认指数退避重试）。回滚/调参见
   `docs/v1.87.5-release.md` 开关表（如 `ANVIL_DB_POOL=0`、
   `ANVIL_SQLITE_CACHE_SIZE=-20000`、`ANVIL_SQLITE_MMAP_SIZE=268435456`、
   `ANVIL_HISTORY_RETENTION=0`）。
3. 行为要点（详见 `docs/v1.87.5-release.md`）：
   - 持久化 run 投递队列：排队 run 只在真正投递时渲染 prompt/物化快照，状态无变化不写库；
   - 读模型分页/瘦身：`GET /tasks/page`、时间线 `limit/cursor/after_id`、`GET /runs`
     紧凑摘要（详情用 `GET /runs/{id}`）、workflow summary 端点；
   - 长操作 `?async=true` / `Prefer: respond-async` 返回 202 job handle；`DELETE /tasks/{id}`
     默认 204 并在后台清理（`?async=true` 返回 202）；
   - 调度慢 phase 按 cadence/dirty 运行、shadow 经验整合去重、HumanTodo 同步 dirty/低频；
   - 角色进程可按空闲/轮次/RSS 回收并保留上下文槽；`GET /system/metrics` 仅人类可读。
4. 自检：`anvil --version`（预期 1.87.5）、`dev/scripts/verify-acceptance.sh`、
   `dev/scripts/check-contracts.sh`、
   `ANVIL_PERF=1 dev/scripts/test.sh -q -m perf tests/test_historical_fixture.py`。

## 升级到 v1.87.4（架构深化第三轮）

`SCHEMA_VERSION=5` 不变，无 DDL/迁移；本轮为内部模块深化，行为兼容，
OpenAPI 仅新增 WaitFacts additive 等待字段（workflow steps/slices/workflow/slices）
与 `info.version` 同步：

1. 停止后端并备份 `data/`，更新代码/安装包并重建前端（`cd dev/frontend && npm run rebuild`），重启后端。
2. 无需运行额外回填脚本；既有 `backfill_rework_escalations.py` / `autoheal.py`
   运维入口保持不变且继续可用。
3. 行为要点（详见 `docs/v1.87.4-release.md`）：
   - StepRecovery：所有步骤重新可运行路径统一状态守卫、字段清理、租约释放与副作用；
   - AdmitAndWake：无步骤 run 的准入/复用/blocked/deferred/pump 统一（replies、reminders、mention_wake、scheduler wake、governance）；
   - WaitFacts：步骤/切片/工作流等待字段来自同一 `human_wait` 读模型，锚点稳定不随 `run.started_at` 漂移；
   - DefinitionContract：decision/step 元数据校验、默认值、归一化与 DB 投影单一 owner；
   - WorkflowViewModel：前端图谱/列表/摘要/执行面板共用唯一 slices-first 视图模型，删除平行旧模型；
   - ContextDelivery：冷/热三条上下文 builder 路径统一 facade，handoff 精确一次、单条 manifest 与 ack/cursor 语义。
4. 自检：`anvil --version`（预期 1.87.4）、`dev/scripts/verify-acceptance.sh`、
   `dev/scripts/check-contracts.sh`。

## 升级到 v1.87.3（恢复链路与 HITL 噪音修复）

`SCHEMA_VERSION=5` 不变；新增 additive 列 `role_task_sessions.handoff_seen_intervals`
（幂等迁移，旧库直接打开）：

1. 停止后端并备份 `data/`，更新代码/安装包并重建前端（`cd dev/frontend && npm run rebuild`），重启后端。
2. 确认旧构建已替换：活跃 run 失败应带 `failure_log_tail_ref`，配额事件写入
   `runtime_quota_incidents`，运行日志出现 `dispatch.enforced` / `dispatch.decision`。
3. 历史 rework 升级回填（默认 dry-run，确认后 apply）：
   ```bash
   python dev/scripts/backfill_rework_escalations.py --db <data>/anvil.db --dry-run
   python dev/scripts/backfill_rework_escalations.py --db <data>/anvil.db --apply
   ```
4. 清理历史占用：可在治理/运维侧把已 `suspended/idle` 的无步骤 mention/reply run
   标记 `abandoned`（新版本也会按 TTL 自动回收）；随后通过
   `POST /api/v1/workflows/{wid}/steps/{sid}/retry` 重试已耗尽步骤，不要手工 rebind。
5. 自检：`anvil --version`（预期 1.87.3）、`dev/scripts/verify-acceptance.sh`、
   `dev/scripts/check-contracts.sh`。详细修复见 `docs/v1.87.3-release.md`。

## 升级到 v1.87.2（上下文成本治理 / 自动修复 / 架构深化）

v1.87.0–v1.87.2 均不改变 `SCHEMA_VERSION=5`，无 DDL/迁移（v1.87.3/v1.87.4/v1.87.5/v1.87.6/v1.87.7
也保持 `SCHEMA_VERSION=5`：v1.87.3 仅新增可幂等补上的 additive 列，v1.87.5 新增 additive 表/索引，
v1.87.6 新增 additive 表/列 `clarification_question_records`，v1.87.7 无 DDL）：

1. 停止后端与所有 Agent 子进程，备份 `data/`。
2. 更新代码/安装包并重建前端（`cd dev/frontend && npm run rebuild`），重启后端。
3. 自检：
   ```bash
   anvil --version                    # 预期 anvil 1.87.2
   dev/scripts/verify-acceptance.sh   # 确定性验收基线
   dev/scripts/check-contracts.sh     # OpenAPI / import lint / 契约 / 前端
   ```
4. 行为要点（详见对应发布说明）：
   - v1.87.0：200K 有效预算与原生自动压缩、热唤醒增量、JIT 检索/记忆分层、
     后台辅助 Run 独立上下文槽、运行/唤醒预算与观测。
   - v1.87.1：ContextFitRemediation（默认 shadow，可用 `CONTEXT_FIT_REMEDIATION=enforce`
     开启）；问题板收件箱每 `in_review` 任务一条 `finding_board` 卡（v1.87.7 起改为
     独立 board 桶的最终汇总卡）；上游证据免 24h TTL；429/TPD 配额失败打开运行时熔断
     并支持收件箱恢复重试。
   - v1.87.2：ContextBudget、DecisionPacket、BoardFacts、subagent_hint 单一
     owner，删除 graph 的影子投影；行为、API、schema 保持不变。

## 升级到 v1.72.1（WSL/产物导出与 Codex 自检修复）

1. 停止后端并备份 `data/`（`tar -czf` 或 `anvil upgrade --backup`）。
2. 更新代码/安装包并重建前端：
   ```bash
   cd dev
   pip install -r backend/requirements.txt
   pip install -e agentcli
   cd frontend && npm run rebuild
   ```
3. 重启后端；**无 schema 变化**，不需要迁移。
4. 自检：
   ```bash
   anvil --version                    # 预期 anvil 1.72.1
   anvil sandbox self-check --force   # 环境契约已 bump，刷新金丝雀证据
   anvil upgrade --doctor
   ```
5. 行为变化（详见 `docs/v1.72.1-release.md`）：
   - WSL2 直跑统一使用 `wsl.exe --exec`，含中文/空格/`$`/引号的路径不再被
     WSL 默认 shell 二次展开。
   - 产物导出接受 `tar -C out -czf - .` 的根目录成员；导出/解包失败出现在
     作业 evidence 的 `runner.export_error`。
   - 新增 Codex 金丝雀适配器；宿主 `CODEX_HOME` 路径透传，不复制认证文件。
   - 兼容矩阵只认可当前 `ENV_CONTRACT_VERSION` 的金丝雀证据。
6. 环境契约版本变化会改变 `policy_digest`，升级后角色运行时可能重建一次；
   Windows + WSL2 真机冒烟清单见发布说明。
7. 回滚：停止后端，恢复升级前备份与旧代码、重建前端后启动；无 schema 版本差异。

## 升级到 v1.72.0（交付件核心优先与 finding 产物归位）

1. 停止后端并备份 `data/`（`tar -czf` 或 `anvil upgrade --backup`）。
2. 更新代码/安装包并重建前端：
   ```bash
   cd dev
   pip install -r backend/requirements.txt
   pip install -e agentcli
   cd frontend && npm run rebuild
   ```
3. 重启后端。`schema.version` 由 `3` 升到 `4`，迁移前会自动在线备份，并幂等
   给 `task_deliverables` 增加 `finding_id` 列与
   `idx_task_deliverables_finding` 索引。一般无需手动 `anvil upgrade --migrate`；
   第 1 步的手动备份仍建议保留。
4. 复核版本与运行态：
   ```bash
   anvil --version           # 预期 anvil 1.72.0
   anvil upgrade --doctor
   ```
5. 行为变化（详见 `docs/v1.72.0-release.md`）：
   - 交付件读模型新增 `category`（core/process）与 `core_count` / `process_count`
     / `by_category`；显式登记、切片声明、设计/契约产物、URL 证据算核心，其余
     step evidence 文件算过程文件。
   - 显式交付件可用 `--finding <id>` 关联 finding，`update --no-finding` 解除；
     任务交付件页不再列出 finding 关联条目。
   - 新增 `GET /api/v1/tasks/{tid}/findings/{fid}/artifacts`，只按 `finding_id`
     归集该 finding 的交付件与 POC 作业产物。
   - 删除 finding 只解绑交付件（`finding_id` 置空），不删除条目或 POC 作业。
   - 附带修复：任务简报长文本换行，强度/形态控件不再换行；loop 规划要求显式
     `body`，缺 body 直接报错，不再套默认阶段模板。
   - 迁移只向前；v1.71 代码不能直接打开 `schema.version=4` 的新库。
6. 回滚：停后端，把 `data/backups/anvil-pre-upgrade-*.db` 恢复为
   `data/anvil.db`，删除同目录 `anvil.db-wal` / `anvil.db-shm`，切回旧代码并重建
   前端后启动。

## 升级到 v1.71.0（契约收口、单写者状态与按任务并发）

1. 停止后端并备份 `data/`（`tar -czf` 或 `anvil upgrade --backup`）。
2. 更新代码/安装包并重建前端：
   ```bash
   cd dev
   pip install -r backend/requirements.txt
   pip install -e agentcli
   cd frontend && npm run rebuild
   ```
3. 重启后端。`schema.version` 由 `2` 升到 `3`，迁移前会自动在线备份，并幂等
   执行 `slice_key` → `cycle_key` backfill、把 `role_inbox_cursors` 主键重建为
   `(role_slug, task_id, cycle_key)`、重跑 v1.70 的增量索引/列。一般无需手动
   `anvil upgrade --migrate`；第 1 步的手动备份仍建议保留。
4. 复核版本与运行态：
   ```bash
   anvil --version           # 预期 anvil 1.71.0
   anvil upgrade --doctor
   anvil runtime matrix
   ```
5. 行为变化（详见 `docs/v1.71.0-release.md`）：
   - **唯一破坏性变更**：移除 `slice_key` 输入。HTTP 请求体/查询参数传
     `slice_key` 返回 422 并提示改用 `cycle_key`；CLI 的 `--slice` 已移除，
     改用 `--cycle`。`--slice-spec-file` 保留（它是真正的切片 spec）。
   - workflow 生命周期锁默认改为 per-task（`ANVIL_WORKFLOW_LOCK_SCOPE=task`），
     无关任务可并行；同一任务仍串行，跨进程 per-task DB lease 不变。
   - 旧 `slice_key` 列在 1.7x 内**只读保留**，旧任务/run/workflow 继续可用；
     1.8x 才做数据模型切割。迁移只向前，回滚依赖升级前备份。
   - 模块拆分与测试治理不改变外部契约；公开响应不再返回 `*_slice_key` 字段。
6. 临时回退旧路径（保留一个 release）：
   ```bash
   ANVIL_WORKFLOW_LOCK_SCOPE=global anvil ...   # 回到进程级全局生命周期锁
   ```
   `ANVIL_STRICT_STATE_CAS`、`ANVIL_WORKFLOW_LOCK_PREPARE_OUTSIDE` 等 v1.70
   开关继续有效；锁作用域需在启动前设置并重启服务。
7. 回滚：停后端，把 `data/backups/anvil-pre-upgrade-*.db` 恢复为
   `data/anvil.db`，删除同目录 `anvil.db-wal` / `anvil.db-shm`，切回旧代码并重建
   前端后启动。

## 升级到 v1.70.0（架构优化：正确性、性能与结构）

1. 停止后端并备份 `data/`（`tar -czf` 或 `anvil upgrade --backup`）。
2. 更新代码/安装包并重建前端：
   ```bash
   cd dev
   pip install -r backend/requirements.txt
   pip install -e agentcli
   cd frontend && npm run rebuild
   ```
3. 重启后端。`schema.version` 由 `1` 升到 `2`，迁移前会自动在线备份，并幂等
   补齐三个热路径索引（activities / audit / token_usage）、
   `context_manifests.overrun_chars` 与 sandbox canary 的 `env_contract` 列。
   一般无需手动 `anvil upgrade --migrate`；第 1 步的手动备份仍建议保留。
4. 复核版本与运行态：
   ```bash
   anvil --version           # 预期 anvil 1.70.0
   anvil upgrade --doctor
   anvil runtime matrix
   ```
5. 行为变化（详见 `docs/v1.70.0-release.md`）：
   - `GET /system/reconcile` 现在仅 human 可读；`GET /action-cards` 对 run 级
     token 只返回绑定任务的卡片。
   - SSE 改为事件驱动并新增 `GET /api/v1/events/stats`；低频兜底轮询仍保留。
   - 稳态对账只读；陈旧 run/workflow 需人工通过治理页或
     `POST /system/reconcile/repair` 显式修复。
   - 升级后首次恢复的 run 会按当前环境契约重跑 canary 证据。
6. 临时回退旧路径（保留一个 release）：
   `ANVIL_SQLITE_SYNC=FULL`、`ANVIL_WORKFLOW_LOCK_PREPARE_OUTSIDE=0`、
   `ANVIL_SCHEDULER_RECONCILE_AUTO_REPAIR=1`。
7. 回滚：停后端，把 `data/backups/anvil-pre-upgrade-*.db` 恢复为
   `data/anvil.db`，删除同目录 `anvil.db-wal` / `anvil.db-shm`，切回旧代码并重建
   前端后启动。

## 升级到 v1.65.0（工作流入口/出口准则与简报覆盖门禁）

1. 停止后端并备份 `data/`；
2. 更新代码/安装包并重启后端；本版无数据库迁移，不需要 `anvil upgrade --migrate`；
3. 重新构建前端：`cd dev/frontend && npm run rebuild`；
4. 已有 pending workflow 草案若未覆盖已确认简报，审批会返回 409；驳回后让 Cindy 按新
   准则重规划，或在模板直接套用时由 human 明确 `acknowledge_uncovered`；
5. 可运行 `anvil upgrade --doctor` 复核运行态；本版不改变 schema。

## 升级到 v1.62.1（角色运行时临时目录修复）

1. 停止后端并备份 `data/`；
2. 更新代码/安装包并重启后端；本版无数据库迁移；
3. 执行 `anvil sandbox self-check`：`host_session_env` 非空表示后端从 agent shell 启动；
   角色环境会自动清洗，建议用独立终端启动后端；
4. 角色 Bash 临时目录现在由 `CLAUDE_CODE_TMPDIR` 指向沙箱实例 tmp；standard/strict 均可。
   `CLAUDE_CODE_TMPDIR` 未在 Claude Code 官方文档中，按 CLI 版本绑定；升级 CLI 后重跑金丝雀。

## 升级到 v1.62.0（验收检查与运行上限）

1. 停止后端并备份 `data/`；
2. 更新代码/安装包，重新执行 `pip install -r backend/requirements.txt` 与
   `pip install -e agentcli`；
3. 重启后端。`init_schema` 幂等补齐检查作业、切片 spec/锁定、逐项判定与检查台账
   所需字段/表，无需手工迁移；
4. 重新构建前端：`cd frontend && npm run rebuild`；
5. 验证 `anvil --version` 为 `1.62.0`，并运行 `anvil check template` 与
   `anvil workflow ledger <wf> --json` 确认新命令可用。

**检查作业与沙箱**：`anvil check` 作业在 standard 档执行，默认 `network=none`。
需要联网、放宽资源或非默认镜像时按 ADR-0003 由 human 批准；严格档准备与清理见下节。
Agent 只能对自己绑定的任务创建/读取检查作业，任务队列配额满时返回 HTTP 429。

**检查台账**：`anvil workflow ledger <wf> [--json]` 只读汇总 `N_total`、
`N_qualified`、有效红、harness 错误红、可机械化占比、假通过输入、人工返工、
human authority 片占比与 replan/弱化计数。台账只由引擎写入，不接受 agent 覆盖。

**运行上限（环境变量，重启生效）**：

| 变量 | 默认 | 说明 |
|---|---|---|
| `ANVIL_DIFF_CAP_LINES` | `400` | 每片 diff 行数上限；`0`=不限。超限升级人工，不硬失败 |
| `ANVIL_TASK_DURATION_CAP_SECONDS` | `0` | 每任务总时长上限（秒）；`0`=只记录、不升级 |
| `ANVIL_RUN_CAP_ENFORCE` | `1` | `1`=超限升级人工；`0`=只记录不执行（试点阶段一） |

diff 上限初始为 400 行占位，试点阶段一按 P90 重算；时长上限在阶段二基线运行后定值。
超限只会进入人工收件箱，不会直接判失败。

**依赖与环境**：生产依赖允许变化但会记录 delta，verify 前在 base 代码 + 新依赖集上
重跑反事实检验：变成通过判检查失效，变成 harness 错误升级人工；测试依赖闭包变化
与基础环境哈希不一致同样升级人工。升级后首次绿跑若报环境不一致，先确认红跑与绿跑
使用同一镜像/runner/环境变量，再重新跑红。

## 升级到 v1.60.0（执行沙箱）

1. 停止后端并备份 `data/`；
2. 更新代码/安装包，重新执行 `pip install -r backend/requirements.txt` 与
   `pip install -e agentcli`；
3. 重启后端。`init_schema` 幂等新增 `sandbox_instances`、`sandbox_jobs`、
   `sandbox_job_phases`、`sandbox_job_artifacts` 与 `tasks.sandbox_json`；
4. 重新构建前端：`cd frontend && npm run rebuild`；
5. 验证 `anvil --version` 为 `1.60.0`，并运行 `anvil sandbox status`；
6. 按需准备严格档底座（见下节）；缺底座时普通角色仍走 standard 档，PoC 会返回
   409 `strict_sandbox_unavailable`。

> v1.60 默认启用沙箱。`ANVIL_SANDBOX=host-unsafe` 只用于排障：会关闭写范围/读拒绝，
> 审计并常驻警示；生产不要设置。

## 执行沙箱准备与清理

严格档（strict）是**可选**的：普通任务派发只需要标准档运行时金丝雀通过，严格档仅用于
PoC/动态验证；严格档未启用不会阻断普通任务派发。

- Windows 上 Claude Code 把网关/token 写在宿主
  `.claude/settings.json` / `settings.local.json` 的 `env` 时，canary/角色启动会
  直接读取并桥接 `ANTHROPIC_*`、`CLAUDE_CODE_OAUTH_TOKEN`、`API_TIMEOUT_MS` 等，
  不需要给后端重复设置环境变量；`settings.local.json` 覆盖 `settings.json`。
  只要后端与 Claude Code 用同一个 Windows 用户启动。v1.68.4 兼容 UTF-8 BOM。
- 也可以在启动后端的终端显式设置持久网关凭证（`ANTHROPIC_BASE_URL`、
  `ANTHROPIC_AUTH_TOKEN` / `ANTHROPIC_API_KEY` / `CLAUDE_CODE_OAUTH_TOKEN`），
  显式 env 原样透传、优先级最高。会话级 `127.0.0.1` 代理不建议长期写死。
- 没有 settings/env 凭证时才回退到宿主
  `%USERPROFILE%\.claude\.credentials.json` 的 OAuth token。
  token 会进入沙箱进程，standard 档不是安全边界；不可信代码用 WSL 严格档。
  WSL 内 `127.0.0.1` 指向 WSL 自身，需要改用宿主网关地址。
- 目录：`data/sandbox/instances`（角色实例/探针）、`data/sandbox/jobs`（严格档作业）、
  `data/sandbox/probes`（MCP 探针临时 home）。这些目录都不应提交到 Git。
- **Windows standard**：命名 Job Object 提供进程树回收、进程数上限（256）与 Job
  内存上限（4096 MiB）。**文件写范围、敏感文件读拒绝、网络限制当前未实现**；
  AppContainer/受限令牌的写/读隔离仍是 pending。standard 只能视为可信本地模式的
  资源隔离，不是安全边界；不可信代码必须使用 strict。
- **macOS/Linux 严格档**：安装 Docker Desktop/OrbStack/Podman 并启动。首次 PoC 会按
  `backend/anvil/sandbox/images/toolchain.Dockerfile` 本地构建
  `anvil-toolchain:1.81.0` 并缓存；删除该镜像可在下次作业时重建。
  `docker info` 可用后 `anvil sandbox status` 会显示 `strict.backend=docker`。
- **Windows 严格档（WSL2 直跑，可选）**：启用 WSL2 并保留默认发行版（`wsl -l -v`
  显示 VERSION 2），或设置 `ANVIL_WSL_DISTRO` 指定发行版。严格档直接在 WSL2 中
  运行 PoC，不再安装 bubblewrap、不再创建专用用户，也不需要 root provisioning。
  WSL 内需预装 `unshare`、`setpriv`、`prlimit`、`mount`、`setsid`、`ps`、`tar`、
  `cp`、`bash`、`timeout` 等工具；工具缺失时作业会明确失败，Anvil 不会自动安装。
  `anvil sandbox status` 显示 `strict.backend=wsl_direct` 即表示探测通过。
  作业会在独立 mount/pid namespace 中把 `/mnt` 覆盖为空 tmpfs（`/mnt/c` 不可见），
  `/src`、`/job` 只读，`/scratch`、`/out` 可写，以 UID 65534 运行；退出、取消或
  后端重启后清理 WSL 内作业目录。**Windows 直跑不做网络隔离**，动态验证使用 WSL
  宿主网络访问对端设备。**Windows 真机 live WSL2 作业验收仍未自动化**；打包版还需
  确认 `anvil-sandbox-launcher`/Job Object 在冻结 exe 下可启动。
- **清理**：任务归档/删除时会取消活跃作业并删除其作业目录（保留 DB 元数据/evidence/
  sha256）；调度器每日清理过期作业（默认 180 天）与实例目录（默认 7 天）。手工清理
  只应删除终态作业目录；不要删除 `data/sandbox` 根或 DB 行。
- **验证**：macOS `ANVIL_SANDBOX_IT=1 pytest tests/test_sandbox_seatbelt.py`；
  Docker `ANVIL_SANDBOX_IT=1 pytest tests/test_sandbox_docker.py`。Windows 按
  `docs/superpowers/specs/2026-11-28-windows-sandbox-qa.md`（本地）执行真实链路验收。

### Windows 严格档（WSL2 直跑，可选）

严格档未启用不影响普通任务派发。Windows 主机只需确认 WSL2 和工具链已就绪：

```powershell
wsl -l -v                            # 确认目标发行版的 VERSION 为 2
anvil sandbox status                 # strict.backend 应为 wsl_direct
anvil sandbox self-check --force     # 忽略缓存，真实启动运行时执行一次 Bash 金丝雀
```

`anvil sandbox provision --consent` 仍保留为兼容入口，但在 `wsl_direct` 下是 no-op：
不会以 root 安装软件包、不会创建 `anvil-sbx`，只返回成功。严格档工具链由用户在 WSL
内自行准备；不要依赖 Anvil 自动安装。`/mnt` 会被空 tmpfs 覆盖，因此 PoC 不能读取
Windows 盘；需要的文件或测试代码应在 PoC spec 的 `inputs` 中声明，Anvil 只复制这些
相对路径，未声明 `inputs` 的旧 spec 仍使用全量快照兼容。Windows 直跑不做网络隔离，
动态验证可直接访问对端漏洞设备。

## 升级到 v1.51.1（历史）

源码安装（editable）：

1. 停止后端并备份 `data/`；
2. 在 `dev/.venv` 中重新执行 `pip install -r backend/requirements.txt` 与
   `pip install -e agentcli`；
3. 重启后端。`init_schema` 幂等补齐任务澄清字段、`task_brief_versions`、任务工作区投影，
   以及大厅查询索引 `idx_workflows_task_created`、`idx_runs_task_role_started`；
4. 清理并重新构建前端：`cd frontend && npm run rebuild`（等价于删除 `dist`/Vite 缓存后
   再 `npm run build`，避免旧哈希产物或缓存冲突）；
5. 验证 `anvil --version` 为 `1.51.1`，`GET /api/v1/features` 包含
   `cindy_clarification`；旧 `/tooling?rip=<id>` 深链仍可用。

打包版需重新执行打包流程；打包前先更新 `dev/VERSION`，Vite 会把版本注入前端。
角色无需迁移：Cindy 自动补齐 `effort=max`，其他角色默认 `high`；Claude Code 需支持
`--effort`（2.1.332 已验证）。

> `npm run rebuild` 会改变带 hash 的 chunk 文件名。已打开的旧页面如果仍引用旧 chunk，
> 下一次懒加载会触发一次自动重载；连续失败时页面底部显示「重新加载」按钮。

## 打包为可执行程序

打包使用 PyInstaller **单目录**（onedir）模式，产物包含 `anvil` 与 `anvil-server` 两个可执行文件，前端静态资源与内置运行时 YAML 一并打入。

### macOS（以及脚本标称的 Linux）

```bash
cd <项目根>/dev
bash packaging/build.sh
```

脚本会：

1. 在 `dev/.venv` 创建虚拟环境；
2. 安装 `backend/requirements.txt` 与 PyInstaller；
3. 构建前端；
4. 执行 `pyinstaller packaging/anvil.spec`。

产物：`dev/dist/anvil-dist/`（`anvil`、`anvil-server`、`_internal/`）。

> 说明：`build.sh` 注释虽写 macOS/Linux，但后端进程管理层目前只实现 Windows/macOS；Linux 运行时会报 `Unsupported platform`。

### Windows

```bat
cd /d <项目根>\dev
packaging\build.bat
```

`build.bat` 的等价手动步骤（推荐先装 `pywin32`，脚本本身未包含）：

```powershell
cd <项目根>\dev
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r backend\requirements.txt pywin32 pyinstaller

cd frontend
npm install
npm run build
cd ..

pyinstaller --clean --noconfirm packaging\anvil.spec
```

产物：`dev\dist\anvil-dist\`（`anvil.exe`、`anvil-server.exe`、`_internal\`）。

### 运行打包产物

```bash
# macOS
cd <项目根>/dev/dist/anvil-dist
./anvil-server        # 自动打开浏览器 http://127.0.0.1:7317
```

```powershell
# Windows
cd C:\path\to\aliceAgent\dev\dist\anvil-dist
.\anvil-server.exe
```

重要：

- 打包版的数据目录是 **`anvil-dist` 的父目录下的 `data/`**（例如 `dev/dist/data/`）。需要迁移时整体移动 `anvil-dist/` 与 `data/`；
- Agent 运行时会反向调用 `anvil`，所以要把 `anvil-dist` 目录加入 PATH（或在 Agent 的 shell 中可用），否则角色无法认领/提交任务；
- 打包后的前端已内嵌，无需 Node.js。

### 打包版蓝绿升级

1. 停后端，确认没有 Agent 子进程；
2. 准备新版本 `anvil-dist`（并行安装到另一个目录）；
3. 运行升级助手（先备份数据、换目录、再迁移）：

```bash
dev/scripts/upgrade_dist.sh <新 anvil-dist> <当前 anvil-dist> [data-dir]
```

助手会备份 `data/` 到 `data/backups/upgrade-<UTC>.tgz`，把旧目录保留为
`<当前 anvil-dist>.pre-upgrade-<UTC>`，并执行 `anvil upgrade --migrate`；迁移失败
自动恢复旧目录。成功后启动新 `anvil-server`，检查 UI、`anvil upgrade --doctor`
与 `anvil runtime matrix`，确认无误再删除旧目录。

回滚：停新后端，把旧目录移回原位置，并按「数据库 schema 升级与回滚」恢复
`anvil-pre-upgrade-*.db`（如迁移已写入）。

### 容器化升级

数据卷必须在镜像之外，升级不覆盖 `/data`：

```bash
# 1) 一次性迁移 job（新镜像）
docker run --rm -v anvil-data:/data -e ANVIL_DATA_DIR=/data \
  <registry>/anvil:<new-version> anvil upgrade --migrate

# 2) 启动新版本，保留旧容器用于回滚
docker run -d --name anvil-new -p 7317:7317 -v anvil-data:/data \
  <registry>/anvil:<new-version>
curl -fsS http://127.0.0.1:7317/api/v1/control/freeze

# 3) 通过后停旧容器；失败则停新容器，恢复迁移前备份并启动旧镜像
```

容器健康检查使用 `/api/v1/control/freeze`（只读、无需 token）；迁移 job 失败时
不要启动新镜像。

---

## 数据备份、迁移与重置

### 备份

1. 停止后端（`Ctrl+C`），确保没有 Agent 子进程；
2. 复制整个数据目录（默认 `<项目根>/data/` 或打包版的 `dist/data/`）。

需要保留的核心内容：

- `agents/`：角色身份、记忆、日志、产出；
- `repos/`：共享 Git 仓库；
- `anvil.db` / `anvil-graph.db`：状态与检查点；
- `task-workspaces/`：任务隔离工作区与 `.anvil/intent-brief.json|md` 简报投影；
- `backups/`：历史重置产生的备份。

> **自动备份**：调度器每天做一次 SQLite 在线备份到
> `data/backups/anvil-YYYYMMDD.db`，默认保留 7 天（`ANVIL_BACKUP` /
> `ANVIL_BACKUP_KEEP_DAYS`）。`data/` 已被 `.gitignore` 忽略，**不要提交到 Git**；
> 若怀疑 token 泄漏，执行 `python dev/scripts/revoke_sessions.py --db data/anvil.db --yes`。

### 数据库 schema 升级与回滚

后端启动时读取数据库中的 `schema.version`：

- 版本与当前构建一致：正常启动；
- 无版本或旧版本：先把数据库在线备份到 `data/backups/anvil-pre-upgrade-<UTC>.db`，
  再执行幂等迁移，成功后写回当前版本；
- 迁移失败：恢复迁移前备份并拒绝启动；
- 数据库版本高于当前构建：拒绝启动，避免旧代码写坏新 schema。

手动升级（先停后端）：

```bash
anvil upgrade --check
anvil upgrade --backup
anvil upgrade --migrate
anvil upgrade --doctor
```

`--doctor` 还会做只读运行态对账：过期角色 token、超过
`ANVIL_RECONCILE_STALE_HOURS`（默认 24）的 running/suspended run 或 running
workflow、缺失/禁用 runtime、旧 per-cycle 上下文槽。对账只报告，不改运行态。
治理页「运行态对账」展示同一份结果；清理过期 token、放弃陈旧 run、终止陈旧
workflow、清理旧上下文槽必须由 human 明确确认，并写 `reconcile.repair` 审计。
缺失/禁用 runtime 只报告，需先补装/启用运行时。

发布前检查运行时兼容性：`anvil runtime matrix --json`。`gate.ok=false` 时按
`missing/stale/failed` 刷新对应 runtime 的沙箱 canary；矩阵只来自 canary 数据，
不手工维护。

`--check` 发现待迁移或版本过高时返回 3。回滚：停后端，把对应的
`anvil-pre-upgrade-*.db` 复制回 `data/anvil.db`，删除同目录的 `anvil.db-wal` /
`anvil.db-shm`，再用旧版本启动。回滚前先确认备份文件可打开：

```bash
sqlite3 data/backups/anvil-pre-upgrade-YYYYMMDDTHHMMSSZ.db "PRAGMA integrity_check;"
```

### 迁移到另一台机器

1. 复制源码（或打包产物）与数据目录；
2. 在新机器安装 Python/Node/CLI Agent；
3. 用 `ANVIL_DATA_DIR` 指向复制过来的数据目录（或放到默认位置）；
4. 在新机器上重新执行运行时发现（界面「扫描本地运行时」，或再次运行 `anvil init`），因为可执行文件路径会变化。

> 角色 `home_path` 会在后端启动时自动重算为当前数据目录下的 `agents/<slug>`，不需要手动改数据库；
> 请连同 `agents/` 目录一起复制。若只复制 `anvil.db`，会创建空 home（历史指令/记忆会丢失）。

### 知识库索引与检索

完整命令、参数与错误处理见 [cli-reference.md](cli-reference.md)；每个命令也可用
`anvil <command> -h` 查看动作列表、必填参数与示例。

- 文件是真相，`notes` 表与 `notes_fts` 只是索引；`anvil note write` 会同步写文件与索引。
- 同一 path 只保留一行索引：append 累积文件正文后 upsert，`--replace` 覆盖；路径相对
  `notes/`（写成 `notes/foo.md` 也会规范化为 `foo.md`）。
- `anvil knowledge search "<关键词>" [--task ID] [--kind ...] [--tags ...]` 按角色/任务
  scope 检索；不传 `--task` 时只返回 role-scoped 知识。
- `anvil knowledge index|list [--task ID]` 查看各 kind 计数与最近笔记（`list` 为别名）。
- `anvil knowledge reindex [--dry-run] [--prune]` 扫描角色 `notes/**/*.md` 重建索引；
  直接编辑文件后使用。`--prune` 会删除磁盘上已不存在的文件的索引行。
- 任务快照（`notes/knowledge/<task>/`）只对同一任务可见；普通 `notes/` 是 role scope，
  可跨任务复用。其它任务的快照不会进入本任务的 CIC/检索/投影。

### 共享经验整合（lesson consolidation）

相似/重复的共享经验由整合服务自动归类：精确重复不再新增行，近似卡自动合并或替换，
只有歧义与跨仓建议进入 `lesson_consolidation` 例外队列（human 只看例外）。

候选比较不再线性扫描“最新 200 张”：每条经验写入时先按 `(repo, fingerprint)` 做精确
命中（legacy `dedup_key` 为 NULL 也不会漏），再用 `lesson_tokens` 稀疏索引取 token
重叠最高的同 repo / 跨 repo 候选，最后交给同一个 `lesson_similarity` 打分。
`LESSON_CONSOLIDATION_POOL_LIMIT` 只约束每轮 pool job 扫描多少张卡，不再限制比较集
大小；索引缺失的行会退化为有界扫描，不会静默漏掉。

例外队列是闭环的：Inbox 例外卡提供「确认合并 / 保留分开」，也可以用
`anvil lesson review --cluster <id> --verdict merge|keep-separate` 或
`POST /api/v1/lessons/consolidation/review`。`merge` 把提交与相似卡 N:1 合并到最强
canonical、退休其余卡并在达标时批准 canonical；`keep-separate` 只清除
`consolidation_state`，让提交回到普通审批流。两者都会关闭例外 todo 并写
`outcome=review_merge|review_keep_separate` 的整合审计。

上线与回滚（v1.88.0 起默认 `enforce`）：

1. **默认 enforce 生效**。作用域与质量门修复后，写入与每小时池任务会自动合并/替换
   相似经验并自动批准无歧义新卡；质量不完整或含注入指令的卡不会被自动合并/批准。
   需要回滚观察时设 `ANVIL_LESSON_CONSOLIDATION_MODE=shadow`：只写 append-only 审计
   （`action=lesson.consolidation`），不修改 `lessons` 任何行。
2. **只读 dry-run 核对存量**：
   ```bash
   anvil lesson dry-run --repo <name> --limit 200 --json   # 零写入，按 repo 分组
   ```
3. **一次性存量整合（显式 human-only，enforce）**：
   ```bash
   anvil lesson consolidate --apply --repo <name> --limit 200 --json
   ```
   每次只处理一个有界切片（默认 `LESSON_CONSOLIDATION_POOL_LIMIT=200`，按
   `(repo,id)` 轮转）；存量较大时重复执行直到 `scanned` 收敛。先跑 dry-run 核对差异。
4. **周期 job**：`scheduler_phases/maintenance.py` 每小时调用
   `consolidate_pool`（`LESSON_CONSOLIDATION_POOL_INTERVAL_SECONDS=3600`），
   同样受 pool limit 约束、按 repo 轮转。

阈值与开关：

| 配置 | 默认 | 含义 |
| --- | --- | --- |
| `ANVIL_LESSON_CONSOLIDATION_MODE` | `enforce` | `enforce` 执行合并/替换/自动批准；`shadow` 只审计（回滚） |
| `ANVIL_LESSON_CONSOLIDATION_AUTO_APPROVE` | `1` | 质量门通过且无歧义的新卡自动批准 |
| `ANVIL_LESSON_CONSOLIDATION_AUTO_MERGE_SCORE` | `0.85` | ≥ 0.85 自动合并/替换 |
| `ANVIL_LESSON_CONSOLIDATION_AMBIGUOUS_SCORE` | `0.60` | 0.60–0.85 进例外队列；< 0.60 视为新卡 |
| `ANVIL_LESSON_CONSOLIDATION_POOL_LIMIT` | `200` | 每轮 pool job 扫描的卡片数（不是比较集上限） |
| `ANVIL_LESSON_CONSOLIDATION_POOL_INTERVAL_SECONDS` | `3600` | 周期 job 间隔 |
| `ANVIL_LESSON_CONSOLIDATION_CANDIDATE_LIMIT` | `100` | 同 repo 候选 top-K |
| `ANVIL_LESSON_CONSOLIDATION_CROSS_REPO_LIMIT` | `20` | 跨 repo 链接建议 top-M |

约束与回滚：

- 自动 supersede 仅限同 repo；跨 repo 只写 `needs_review` 链接建议。旧行永不物理删除。
- 质量不完整的卡进入补全流程，补全并重新评估前不会自动批准。
- 撤销一次 supersede：`POST /api/v1/lessons/{canonical_id}/undo-supersede`（human）。
  旧卡恢复 `active` 且正文/字段不改写，canonical 标记
  `lifecycle_reason=consolidation_rolled_back`。
- 整合异常 fail-open：提交仍创建 pending 卡，审计记 `outcome=failed_open`。

### 重置

- **不要直接删除 `anvil.db` 而保留 `agents/`**：状态与文件会不一致；
- 想要“干净重来”时，停止后端后整体移走/删除数据目录，再重新 `anvil init`；
- 会话上下文重置（每个角色在每个任务上有一个独立上下文槽）：
  - Run 详情 → **重启进程（保留上下文）**：保留所有任务槽的 `session_id`，下次按任务 `--resume`；
  - Run 详情 → **重置会话（新上下文）**：只清该 run 所属任务的槽，其它任务上下文保留；
  - Run 详情 → **全量重置（清记忆）**：所有任务槽与 `MEMORY.md` / `notes` 都清空（先备份 home）；
  - 角色详情 →「运行时」→ **重置 Agent 会话**：无需存在 run，清空该角色所有任务槽（适合 Cindy）。
- 角色忙在任务 A 时，任务 B 的 @/步骤会排队；任务详情「角色运行时」页签可看到
  当前忙碌任务与本任务排队数。

---

## 卸载与清理资源

> **警告**：删除数据目录不可恢复。执行前请先按「数据备份、迁移与重置」备份需要保留的
> 角色 home、共享仓库与数据库。Anvil 不会自动删除你机器上的 Claude Code / Codex /
> Gemini 等运行时。

### 停止服务与 Agent 进程

macOS：

```bash
# 找到监听 7317 的进程
lsof -nP -iTCP:7317 -sTCP:LISTEN

kill <PID>          # 优先优雅停止
# 若 15 秒后仍未退出
kill -9 <PID>
```

Windows PowerShell：

```powershell
netstat -ano | findstr :7317
taskkill /PID <PID> /F
```

- 优雅停止会终止角色常驻进程，并把活跃 run 转成 `suspended`；
- 如果强制结束，建议检查是否有残留的角色 CLI 进程：
  - macOS：`ps aux | grep -i claude`，确认没有 cwd 在 `<项目根>/data/agents` 下的进程；
  - Windows：在任务管理器中检查 `claude.exe` / `codex.exe` / `gemini.exe` 等，确认没有
    Anvil 角色进程。

### 删除开发环境（源码模式）

```bash
cd <项目根>/dev

# 1) 卸载 anvil CLI（editable 安装）
.venv/bin/pip uninstall -y anvil-cli

# 2) 删除虚拟环境、前端依赖与构建产物
rm -rf .venv frontend/node_modules frontend/dist

# 3) 清理 Python 缓存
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

> 如果曾在其它 Python 环境执行过 `pip install -e agentcli`（例如系统 Python），请在该环境
> 也执行一次 `pip uninstall -y anvil-cli`。
> `pip uninstall` 只删除命令注册，源码目录仍需手动删除。

### 删除运行时数据

默认数据目录：

| 运行方式 | 位置 |
|---|---|
| 源码模式 | `<项目根>/data/` |
| 打包模式 | `<anvil-dist 父目录>/data/`（例如 `dev/dist/data`） |

如果设置过 `ANVIL_DATA_DIR`，请删除该变量指向的目录。

macOS：

```bash
rm -rf <项目根>/data
```

Windows PowerShell：

```powershell
Remove-Item -Recurse -Force C:\path\to\aliceAgent\data
```

数据目录包含：

- `agents/`：角色 home、记忆、日志、产出；
- `repos/`：共享 Git 仓库；
- `worktrees/`：运行 worktree；
- `anvil.db` / `anvil-graph.db`：状态与检查点；
- `backups/`：历史重置产生的备份。

如果只想清理运行状态、保留代码产出：保留 `data/repos/` 和需要的 `data/agents/<slug>/`，
删除数据库、`worktrees/` 等其它内容，再重新执行 `anvil init`。

### 删除用户运行时定义

自定义/覆盖的运行时 YAML：

- Windows：`%APPDATA%\Anvil\runtimes`
- macOS：`~/.config/Anvil/runtimes`

```bash
rm -rf ~/.config/Anvil/runtimes          # macOS
```

```powershell
Remove-Item -Recurse -Force "$env:APPDATA\Anvil\runtimes"
```

如果设置过 `ANVIL_USER_RUNTIMES_DIR`，删除该变量指向的目录。

### 删除打包产物

```bash
rm -rf <项目根>/dev/dist <项目根>/dev/build
```

```powershell
Remove-Item -Recurse -Force C:\path\to\aliceAgent\dev\dist, C:\path\to\aliceAgent\dev\build
```

- 如果曾把 `anvil-dist` 加入 PATH，请从用户环境变量中移除该目录；
- 如果创建过桌面快捷方式、计划任务或系统服务，也一并删除。

### 清理环境变量与临时文件

删除为 Anvil 设置的 `ANVIL_*` 环境变量，尤其是：

- `ANVIL_DATA_DIR`
- `ANVIL_AUTH_TOKEN`
- `ANVIL_USER_RUNTIMES_DIR`
- `ANVIL_PORT`

Windows 用户环境变量可通过「系统属性 → 环境变量」删除，或：

```powershell
[Environment]::SetEnvironmentVariable("ANVIL_DATA_DIR", $null, "User")
[Environment]::SetEnvironmentVariable("ANVIL_AUTH_TOKEN", $null, "User")
```

清理临时日志：

```bash
rm -f "${TMPDIR:-/tmp}"/anvil-*.log      # macOS / Linux
```

```powershell
Remove-Item "$env:TEMP\anvil-*.log" -ErrorAction SilentlyContinue
```

确认端口已释放：

```bash
lsof -nP -iTCP:7317 -sTCP:LISTEN         # 应无输出
```

```powershell
netstat -ano | findstr :7317              # 应无输出
```

### 彻底删除源码目录

```bash
rm -rf <项目根>
```

```powershell
Remove-Item -Recurse -Force C:\path\to\aliceAgent
```

> 这会同时删除源码、数据目录和所有未备份内容；执行前请确认备份已完成。

### 关于 Claude Code 等运行时

Anvil 只是调用本机已安装的 CLI Agent，卸载 Anvil **不需要**卸载它们。如果确实要移除，
请按各工具自己的文档操作（例如 Claude Code 的 npm 安装可用
`npm uninstall -g @anthropic-ai/claude-code`；原生安装按其官方卸载说明）。

---
