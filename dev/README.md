# Anvil — 开发者指南

> 作者 / 维护者：ikaruga 00818083

Anvil 是本地运行的多 Agent 编排服务；产品功能、安装（含 Windows）、使用与运维以根 [README](../README.md) 为准。

> 内部规划、设计、ADR、实现状态、问题分析与术语表文档仅本地保留，不随仓库发布；v1.51 的
> 澄清、角色门禁、工具治理与大厅性能设计稿在 `docs/superpowers/`，ADR 在 `docs/adr/`，
> 均已加入 `.gitignore`。

## 源码与数据

- `backend/` — FastAPI 后端，SQLite（WAL）+ 文件系统
- `agentcli/` — `anvil` 命令行（Typer），走同一套 REST API
- `frontend/` — React + TypeScript + Vite
- `tests/` — 后端单元/服务、L2 API 集成、LangGraph、CLI 契约与评测套件
- 数据目录与源码分离：`ANVIL_DATA_DIR` 默认 `../data`，含 `agents/<slug>/`、
  `repos/`、`runtimes/*.yaml`、业务与图数据库

## 数据库 schema（v1.8x）

- 新建/空数据库直接初始化到 `schema.version=5`。
- 已存在的 v4（或更早）数据库**不会在线迁移**：`db.connect` 与
  `anvil upgrade --migrate` 都会失败关闭，并给出离线转换命令。源库保持不动。
- 从 v1.7x 升级：停止服务 → 备份 `data/` → 对新目标路径执行
  `anvil migrate-1.8x --from <v4.db> --to <v5.db>` → 切换 `ANVIL_DATA_DIR` /
  `ANVIL_SQLITE_PATH` → `anvil upgrade --check`（期望 `conversion: up-to-date`）
  与 `GET /api/v1/system/meta` 验证。完整步骤、Windows 路径与回退边界见根
  [旧库离线转换指南](../docs/migration-v1.8x.md) 与
  [`docs/migration-v1.8x.md`](../docs/migration-v1.8x.md)。
- v5 数据库不能被 1.7x 打开；不要让两个版本指向同一个在线库。
- 转换器/兼容性细节见 [`docs/compatibility-v1.8x.md`](../docs/compatibility-v1.8x.md)。

## 本地开发

### 后端

```bash
cd dev
python3 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
pip install -e agentcli
cd backend
python run_server.py
```

默认 `127.0.0.1:7317`；`run_server.py` 会启动后台调度器并自动打开浏览器。只起 API：

```bash
uvicorn anvil.main:app --reload --port 7317
```

### 前端

从仓库根目录执行。若使用 worktree，先检查 `node_modules` 是否指向主工作区。共享目录时先核对两个版本的锁文件，依赖不一致时用独立目录安装，避免改动其他工作区。

```bash
cd dev/frontend
npm ci --include=dev
npm run dev
```

首次安装和 CI 用 `npm ci --include=dev` 按锁文件重装。已有环境更新代码时可用 `npm install --include=dev` 补齐依赖，随后按[升级前端](../README.md#frontend-upgrade)验证。开发服务器与静态构建可分别使用。

- `npm run build` 执行 `tsc && vite build`。类型检查覆盖 `src` 下的测试文件。
- `npm run clean` 清理 `dist` 和 `node_modules/.vite`。
- `npm run rebuild` 依次执行 clean、build，依赖须提前装好。

### 同步发布版本

从仓库根目录操作，以下路径均相对于仓库根目录。

1. 更新 Vite 读取的 `dev/VERSION`、后端的 `dev/backend/anvil/version.py`、CLI 的 `dev/agentcli/anvil_cli/__init__.py` 和两者各自的 `pyproject.toml`。同步 `dev/frontend/package.json` 与 `package-lock.json` 的项目版本。
2. 版本会改变 OpenAPI 的 `info.version`。在开发虚拟环境中依次运行 `python dev/scripts/sync_openapi.py` 和 `python dev/scripts/gen_api_docs.py`，核对生成的摘要、客户端与 API 参考。
3. 更新 CLI 参考和兼容性说明。将本版变化、升级步骤、验证范围、风险和回退写入 `docs/v<版本号>-release.md`，同步[发布说明索引](../docs/releases.md)和对应 GitHub Release。候选构建标明限制，在发布门槛通过后再对外发布。根 README 只维护通用操作与设计目标。运行 `python dev/scripts/check_docs_drift.py --freeze`，确认清单仅新增本版记录，保留旧版快照。
4. 先在独立构建目录运行 `npm --prefix dev/frontend ci --include=dev`，再运行 `npm --prefix dev/frontend run rebuild`、`dev/scripts/check-contracts.sh` 和 `dev/scripts/verify-acceptance.sh`。核对新安装的 `anvil --version`、`GET /api/v1/system/meta` 的 `build_version` 与 `dev/frontend/dist/version.json` 三处版本一致。

### 测试

```bash
dev/scripts/test.sh -q                 # 从仓库根
dev/scripts/test.sh tests/test_tokens.py -q
```

脚本会自动：
- 优先使用当前 checkout 的 `dev/.venv`；在 git worktree 中回退到主 checkout 的 `.venv`；
- 从 `dev/` 运行 pytest，并把当前 checkout 的 `backend` / `agentcli` 放在 `PYTHONPATH` 最前面，确保测的是当前分支代码。

依赖：`pip install pytest pytest-asyncio`；`dev/.venv` 必须安装 `langgraph`，否则
`conftest` 的 `importorskip` 会静默跳过全部用例；CLI 契约测试需要 `ANVIL_BIN`，
模型评测需要 `ANVIL_COLLAB_EVAL_CMD`。

改 API / 模型 / OpenAPI 后先跑快速契约检查（OpenAPI digest、import layering、契约测试、前端 tsc + vitest）：

```bash
dev/scripts/check-contracts.sh
dev/scripts/frontend-check.sh   # 仅前端；worktree 会自动复用主 checkout 的 node_modules
```

CI 的 frontend job 同时运行 `npm run build` 与 `npm test`。

### 确定性验收基线（#411）

单一入口（主 checkout 与 worktree 均可用，不需要真实 CLI / 外部网络 / 真实模型调用）：

```bash
dev/scripts/verify-acceptance.sh            # 跑全部验收套件并打印覆盖清单与汇总
dev/scripts/verify-acceptance.sh --list     # 只打印覆盖清单
```

脚本读取 `dev/contracts/acceptance_baseline.json`，执行当前 **㉓ 个验收区域**（①–㉓）
的既有回归测试和补充验收用例，逐项输出 PASS/FAIL 与测试数。前五区为原始基线：

1. ① `subagent_hint`：默认冷唤醒包注入/不注入矩阵（hinted、unhinted、能力不足、Codex）、步骤标记读取、流读取对非对象 `message` 的容错；
2. ② 收件箱问题板（v1.87.7 口径）：最终阶段一任务至多一张 `finding_board` 最终汇总卡（独立 `board` 桶，不计入 `/inbox` count/主徽章）、仅 pending/submitted（含 low/info）时展示汇总卡、全部 confirmed/false_positive 后不出板卡、收集中间无 per-finding/board/review 卡、空板无 reviewer 自动放行且保留评审卡、无 reviewer 非空板可由 human 安全结单、问题板/门控未就绪不出死路评审卡、legacy 无板任务最终只一张汇总卡、archived/done/closed 隐藏、kind/标题与 API 字段；
3. ③ 证据 TTL：上游证据免 24h TTL、本步骤过期仍阻塞、显式重供刷新、escalate 带证据（service/API/CLI）、历史包前缀回退、`evidence_missing` 解析上游、API `stale_evidence`；
4. ④ 配额失败：退出码 0/None 与看门狗停滞分类、运行时熔断/incident、provider 类 non-retryable、每 incident 一张升级卡、非配额 `step_failure` 非阻塞待办、恢复并重试只重置 failed 步骤；
5. ⑤ 契约与 CI 守卫：OpenAPI 成功响应类型化与 digest 同步、import layering lint、task API contract、前端 tsc + vitest（含 `src/jsxTextSpacing.test.ts`）。

其余 ⑥–㉒ 覆盖 v1.87.4–v1.87.6 的架构深化、性能/后台 job、历史回归映射与
澄清问题生命周期（#458）等；区域 ⑳ 为最终历史回归与性能门禁，㉒ 为澄清简报生命周期。
v1.87.7 新增区域 ㉓ `task execution gates, board closeout & inbox convergence (#465)`：
任务执行门控（claim/submit/planner）、问题板创建时启用与后启用移除、空板自动放行/
人工结单/死路抑制、收件箱决策化/独立 board 桶/最终汇总卡、终审驳回反馈路由与
前端检查（`src/inboxLayout.test.ts`、`src/issueBoard.test.ts`、`src/api/tasks.test.ts`、
`src/reviewFeedback.test.ts`）。
区域 ㉔ `CI quality gates (#492)` 覆盖模型化随机交错、故障注入（SQLite busy/commit fail/
崩溃点/重启/lease 过期/队列溢出/迁移恢复）、契约漂移、固定性能/soak 门禁、测试分片、
flaky 治理与历史 bug 回归覆盖审计。
完整清单可运行 `dev/scripts/verify-acceptance.sh --list`。

CI 有 `quality` job 运行漂移检查（`check_drift.py`）、模型/故障注入套件、
历史回归覆盖审计、flaky 治理、分片检查、固定性能/soak 门禁与离线澄清回放；
`backend` job 按 `dev/scripts/test_shard.py --shards 4 --shard N` 以 4 个分片矩阵运行完整
后端测试；`acceptance` job 运行 `dev/scripts/verify-acceptance.sh`；`frontend` job 跑
`npm run build` + `npm test`（包含 vitest 与 JSX text spacing 测试），并校验 `schema.d.ts`
与 OpenAPI baseline 一致。

### 质量门禁与漂移检查（#492 / #493）

```bash
# 本地一键：漂移 + 模型/故障套件 + 回归覆盖审计 + flaky/分片 + 性能/soak 门禁
dev/scripts/quality-gate.sh

# 单独运行
python dev/scripts/check_drift.py --list          # 9 类漂移检查清单
python dev/scripts/check_drift.py                 # contract/schema/vocab/SSE/CLI/canonical-name/dependency/state-writer/docs
python dev/scripts/check_docs_drift.py            # 使用手册默认值/开关、CLI 参考、冻结发布说明、废弃文档、本地文档 digest
python dev/scripts/check_regression_coverage.py --check
python dev/scripts/flaky_governance.py --check
python dev/scripts/test_shard.py --shards 4 --shard 1 -- -q
python dev/scripts/check_perf_gate.py             # 固定性能/soak 门禁（v18x/execution/SLO/短 soak）
```

- 漂移清单在 `dev/contracts/drift_checks.json`；CLI 漂移检查需要 `ANVIL_BIN`（脚本会自动回退到
  当前/主 checkout 的 `dev/.venv/bin/anvil` 或 PATH 中的 `anvil`）。
- 文档漂移（#493）：`check_docs_drift.py` 校验 使用手册默认值与 typed config registry、
  功能开关数量/默认值、文档中的环境变量与已移除开关说明、CLI 参考对 CLI 命令树的完整覆盖、
  发布/验收说明冻结摘要（`dev/contracts/frozen_docs.json`）、废弃文档历史标记，以及本地
  文档 digest（`dev/contracts/local_docs_digest.json`；无本地文档时跳过摘要比对）。
  新增发布说明后运行 `python dev/scripts/check_docs_drift.py --freeze` 写入冻结标记并重建清单；
  本地 `GLOSSARY.md` / `docs/adr|design|superpowers` 编辑后运行
  `python dev/scripts/local_docs.py --write` 刷新摘要（`--draft-markers` 可列出仍含待定稿标记的本地文档）。
- Flaky 隔离登记在 `dev/contracts/flaky_tests.json`：每条必须带 owner、issue、repro、
  观测次数与 `fix_by`；过期的 `fix_by`/超过 `max_age_days`/超过 `max_active` 会直接失败。
  被登记测试在 pytest 收集时自动标记非严格 `xfail`。
- `dev/contracts/historical_regression_map.json` 新增 `quality_gate_coverage`：要求
  sqlite_busy/commit_fail/crash_point/restart/lease_expiry/queue_overflow/migration_recovery
  与 random_interleaving/contract_drift/perf_soak_gate/test_sharding/flaky_governance/
  regression_coverage_audit 都映射到存在的确定性测试，并且回归文件内每个 `test_*`
  函数都被映射覆盖（双向检查）。
- 固定性能/soak 门禁配置与基线：`dev/contracts/perf_soak_gate.json`、
  `dev/scripts/benchmarks/baselines/quality-gate.json`；刷新基线用
  `python dev/scripts/check_perf_gate.py --write-baseline`（需一并提交源基线哈希）。

真实运行时验证规划期 `subagent_hint`（不在 CI 中，会消耗一次真实模型 turn）：

```bash
ANVIL_VERIFY_MODEL=<gateway alias> dev/scripts/verify_subagent_hint.py
```

脚本用临时 DB/工作区走默认冷唤醒包与 `DaemonManager`，检查包内有“子代理调查提示”、
且 `run_subagents` 记录到完成的子代理；CLI 以 `dontAsk` + 只读工具 allowlist 启动。

### OpenAPI 契约同步与生成文档（#485）

```bash
cd dev
./.venv/bin/python scripts/sync_openapi.py            # OpenAPI + digest + baseline + 前端 client/schema
./.venv/bin/python scripts/sync_openapi.py --check    # 校验 digest（CI 使用）
./.venv/bin/python scripts/check_openapi_breaking.py  # additive/breaking 分类门禁
./.venv/bin/python scripts/gen_api_docs.py            # 生成 docs/api-reference.md + docs/api/<tag>.md
./.venv/bin/python scripts/gen_api_client.py          # 生成 dev/frontend/src/api/apiClient.generated.ts
./.venv/bin/python scripts/gen_module_docs.py         # 生成 docs/ARCHITECTURE.md + docs/MODULES.md
./.venv/bin/python scripts/gen_config_docs.py         # 生成 docs/CONFIG.md
./.venv/bin/python scripts/gen_state_machine_docs.py  # 生成 docs/state-machine.md（状态机/ready 派生）
```

以上生成脚本都支持 `--check` 做漂移检查；`dev/scripts/check-contracts.sh` 与 CI
会运行这些检查，并额外用 `openapi-typescript` 对照 baseline 校验 `schema.d.ts`。

- **变更分类**：`openapi_compat.py` 把 OpenAPI 变更分为 additive / breaking。
  新增路由、可选字段、响应字段、枚举值属于 additive，可自动通过；删除路由/字段、
  新增必填请求字段、类型或枚举值收窄等属于 breaking，默认失败。
- **breaking 审批**：确属预期的 breaking 变更写入
  `dev/contracts/openapi_breaking_approvals.json`，每条包含脚本输出的
  `fingerprint`、`ticket` 与 `reason`。CI 会用 PR base SHA 的 baseline 做比较，
  即使同一 PR 更新了 baseline，未批准的 breaking 仍会失败。
- **文档来源**：API 参考由实时 OpenAPI + `dev/contracts/api_docs_metadata.json`
  （tag 说明、状态转换、幂等说明、示例覆盖、错误示例）生成；模块架构由
  `dev/contracts/module_registry.json` + 实际 import 生成；CONFIG 由
  `config.py` / `services/features.py` 静态解析 + `dev/contracts/config_registry.json`
  生成。生成文件不要手改；实现或契约变化后重新运行对应生成脚本并提交。
- 运行时/文档策略：`docs/api/`、`docs/ARCHITECTURE.md`、`docs/MODULES.md`、
  `docs/CONFIG.md`、`docs/state-machine.md` 属于功能文档，随仓库跟踪；GLOSSARY / ADR /
  design / superpowers 仍仅本地维护，摘要登记在 `dev/contracts/local_docs_digest.json`。

CI 使用 `backend/requirements-ci.txt` 锁定 FastAPI/Pydantic/Starlette 等版本，保证 OpenAPI 输出可复现；如果有意改变契约，先更新锁文件并重跑 `sync_openapi.py`。前端 job 会从 `dev/contracts/openapi_baseline.json` 重新生成类型并与 `src/api/schema.d.ts` diff，确保类型未漂移。

### 导入依赖检查

后端模块分层（core → infra → services → graph → api → compose）由
`scripts/import_lint.py` 固化；它同时检查函数内懒导入的越层与包级全量导入：

```bash
cd dev
python -m scripts.import_lint
```

`tests/test_import_lint.py` 会在 pytest 中跑同一检查，新增越层导入直接失败。

### 性能基准与可观测性

v1.70 的种子库、调度/读接口/唤醒计时、慢 SQL 开关、覆盖率快照与前端请求计时
helper 在 `scripts/benchmarks/`，运行与解读方式见
[`scripts/benchmarks/README.md`](scripts/benchmarks/README.md)。

### CLI

```bash
cd dev
source .venv/bin/activate
pip install -e agentcli
anvil --help

# v1.51：Cindy 澄清 / 角色 RSI / 运行时提案
anvil task clarify $ANVIL_TASK_ID --file brief.json   # 仅更新简报草稿；确认/跳过在 Web
anvil task clarify $ANVIL_TASK_ID --resolve q1 --folded-into acceptance  # #458 收束已答复问题
anvil task create --title "..." --issue-board --assignees auditor  # v1.87.7 仅创建时启用问题板
anvil rsi show --role <slug>
anvil runtime proposals
anvil role export <slug> --version <n>

# v1.62：引擎执行验收检查 / 切片 spec / 检查台账
anvil step submit <wf> <scope-step> --summary "切片 spec" --slice-spec-file spec.json
anvil step decide <wf> <decision-step> --approve --verdicts-file verdicts.json
anvil step replan <wf> <slice-step> --reason "..."
anvil check template|run|list|show|result|logs|artifacts|cancel
anvil workflow ledger <wf> [--json]
```

角色思考强度通过「角色 → 运行时」或 `PUT /roles/{slug}/runtime` 配置（`effort` 字段），
没有独立 CLI 命令；修改在下次 spawn/resume 生效，运行时需支持 Claude Code `--effort`。

Windows 安装、运行时发现和 `claude.exe` 注意事项见根 README 的「快速开始」；
完整命令见 [docs/cli-reference.md](../docs/cli-reference.md)。

## 关键约定

- 任务五态：`todo/in_progress/in_review/done/closed`；`done` 是评审通过后的成功终态，
  `closed` 是人工终止，可重新打开回 `todo`。
- `runs` 九态：`created/projecting/running/suspended/submitted/reviewing/completed/failed/abandoned`；
  `suspended` 表示等待下一条消息，不是失败。
- 频道（`workspaces`）是任务的上一层归属，不是聊天室；执行工作区是任务运行时的 worktree；
  角色工作区是 `agents/<slug>/` 私有 home。三者不要混用。
- Cindy 澄清五态：`none / in_progress / confirmed / skipped / stale`；`in_progress` 与
  `stale` 时不能创建 workflow / workflow_revision 草案、不能直接拉起执行 run，且
  service 层拒绝 `task claim`/`task submit`/planner 启动；`plan_first` 且 `todo` 的
  任务 claim 需简报已 `confirmed`/`skipped`。
- 角色建议门禁：pending `role_suggestion` 阻塞 workflow 审批；`create_bind` 批准时创建并
  绑定角色，`authorize` 只授权 planner 创建/绑定，完成前审批保持锁定。
- 收件箱（v1.87.7）：`/inbox` 只放需要 human 决策的 L1/L2（问题板确认在独立 `board`
  桶，不在「全部」）；L4 通知/SLA 不进 `/inbox`，留在 `/human-todos` 与时间线。
  `@human` 提醒按 `(task_id, role_slug)` 各自保留最新一条；只有 `role_slug=human`
  的活动算回应。
- 问题板（v1.87.7）：仅创建任务时启用（Web 默认勾选）；空板无 reviewer 终审自动放行；
  无 reviewer 非空板全部已决时 human 可安全结单；终审只被未决 gating findings 阻断；
  终审驳回反馈路由到 workflow 物理切片会话（不改 workflow 定义，不走 `task submit` 重交）。
- 角色思考强度默认：Cindy `max`，其他角色 `high`；修改不热切换已有常驻进程。
- 完整状态机、dispatch、协作协议、subagent 观测和知识作用域等设计细节见本地设计文档
  （`design.md`、`docs/superpowers/`、`docs/adr/`、`dev/architecture-*` 等，不随仓库发布）。

## 文档入口

- 产品、安装、使用与运维：根 [README](../README.md)
- CLI：[docs/cli-reference.md](../docs/cli-reference.md)
- 问题板：[docs/issue-board.md](../docs/issue-board.md)
- 术语：本地 `GLOSSARY.md`（开发者契约，不随仓库发布）
- 变更记录：`docs/v*-release.md`；最新 [v1.87.7](../docs/v1.87.7-release.md)
  （上一版：[v1.87.6](../docs/v1.87.6-release.md)、[v1.87.5](../docs/v1.87.5-release.md)、[v1.87.4](../docs/v1.87.4-release.md)、[v1.87.3](../docs/v1.87.3-release.md)、[v1.87.2](../docs/v1.87.2-release.md)、[v1.87.1](../docs/v1.87.1-release.md)、[v1.87.0](../docs/v1.87.0-release.md)）
- 测试说明：[tests/README.md](tests/README.md)
