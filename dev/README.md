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
  `repos/`、`runtimes/*.yaml`、`anvil.db`

## 数据库 schema（v1.8x）

- 新建/空数据库直接初始化到 `schema.version=5`。
- 已存在的 v4（或更早）数据库**不会在线迁移**：`db.connect` 与
  `anvil upgrade --migrate` 都会失败关闭，并给出离线转换命令。源库保持不动。
- 从 v1.7x 升级：停止服务 → 备份 `data/` → 对新目标路径执行
  `anvil migrate-1.8x --from <v4.db> --to <v5.db>` → 切换 `ANVIL_DATA_DIR` /
  `ANVIL_SQLITE_PATH` → `anvil upgrade --check`（期望 `conversion: up-to-date`）
  与 `GET /api/v1/system/meta` 验证。完整步骤、Windows 路径与回退边界见根
  [README 的升级章节](../README.md#25-从-v17x-升级到-v18x) 与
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

```bash
cd dev/frontend
npm install
npm run dev            # 开发模式
npm run build          # 生产构建（Vite 会自动清空 dist）
npm run clean          # 清理 dist 与 node_modules/.vite
npm run rebuild        # clean + build，发布前推荐
```

版本号来自 `dev/VERSION`，由 Vite 构建时注入；升级版本后先清理再构建。
版本号变化也会改变 OpenAPI `info.version`，需重跑 `scripts/sync_openapi.py` 更新
`OPENAPI_SHA256` 与前端类型（`--check` 会校验）；发版前建议执行
`dev/scripts/check-contracts.sh` 与 `dev/scripts/verify-acceptance.sh`。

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

脚本读取 `dev/contracts/acceptance_baseline.json`，按票面 ①–⑤ 执行既有回归测试和
本票补充的验收用例，逐项输出 PASS/FAIL 与测试数：

1. ① `subagent_hint`：默认冷唤醒包注入/不注入矩阵（hinted、unhinted、能力不足、Codex）、步骤标记读取、流读取对非对象 `message` 的容错；
2. ② 收件箱问题板：一任务一条 `finding_board` 卡、仅 `in_review`、有板无逐条 finding 卡、遗留无板任务保留逐条卡、archived/done/closed 隐藏、kind/标题与 API 字段；
3. ③ 证据 TTL：上游证据免 24h TTL、本步骤过期仍阻塞、显式重供刷新、escalate 带证据（service/API/CLI）、历史包前缀回退、`evidence_missing` 解析上游、API `stale_evidence`；
4. ④ 配额失败：退出码 0/None 与看门狗停滞分类、运行时熔断/incident、provider 类 non-retryable、每 incident 一张升级卡、非配额 `step_failure` 非阻塞待办、恢复并重试只重置 failed 步骤；
5. ⑤ 契约与 CI 守卫：OpenAPI 成功响应类型化与 digest 同步、import layering lint、task API contract、前端 tsc + vitest（含 `src/jsxTextSpacing.test.ts`）。

CI 由现有 job 覆盖同一组用例，无需单独验收 job：backend job 跑完整
`dev/scripts/test.sh -q`（包含全部验收 pytest 用例）、`sync_openapi.py --check` 与
`python -m scripts.import_lint`；frontend job 跑 `npm run build` + `npm test`（包含
vitest 与 JSX text spacing 测试）。

真实运行时验证规划期 `subagent_hint`（不在 CI 中，会消耗一次真实模型 turn）：

```bash
ANVIL_VERIFY_MODEL=<gateway alias> dev/scripts/verify_subagent_hint.py
```

脚本用临时 DB/工作区走默认冷唤醒包与 `DaemonManager`，检查包内有“子代理调查提示”、
且 `run_subagents` 记录到完成的子代理；CLI 以 `dontAsk` + 只读工具 allowlist 启动。

### OpenAPI 契约同步

```bash
cd dev
./.venv/bin/python scripts/sync_openapi.py          # 导出 openapi.json + 重算 OPENAPI_SHA256 + 生成前端类型
./.venv/bin/python scripts/sync_openapi.py --check  # 只校验，不改文件（CI 使用）
```

CI 使用 `backend/requirements-ci.txt` 锁定 FastAPI/Pydantic/Starlette 等版本，保证 OpenAPI 输出可复现；如果有意改变契约，先更新锁文件并重跑 `sync_openapi.py`。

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
  `stale` 时不能创建 workflow / workflow_revision 草案，也不能直接拉起执行 run。
- 角色建议门禁：pending `role_suggestion` 阻塞 workflow 审批；`create_bind` 批准时创建并
  绑定角色，`authorize` 只授权 planner 创建/绑定，完成前审批保持锁定。
- 收件箱 `@human` 提醒按 `(task_id, role_slug)` 各自保留最新一条；只有 `role_slug=human`
  的活动算回应。
- 角色思考强度默认：Cindy `max`，其他角色 `high`；修改不热切换已有常驻进程。
- 完整状态机、dispatch、协作协议、subagent 观测和知识作用域等设计细节见本地设计文档
  （`design.md`、`docs/superpowers/`、`docs/adr/`、`dev/architecture-*` 等，不随仓库发布）。

## 文档入口

- 产品、安装、使用与运维：根 [README](../README.md)
- CLI：[docs/cli-reference.md](../docs/cli-reference.md)
- 问题板：[docs/issue-board.md](../docs/issue-board.md)
- 术语：本地 `GLOSSARY.md`（开发者契约，不随仓库发布）
- 变更记录：`docs/v*-release.md`；最新 [v1.87.5](../docs/v1.87.5-release.md)
  （上一版：[v1.87.4](../docs/v1.87.4-release.md)、[v1.87.3](../docs/v1.87.3-release.md)、[v1.87.2](../docs/v1.87.2-release.md)、[v1.87.1](../docs/v1.87.1-release.md)、[v1.87.0](../docs/v1.87.0-release.md)）
- 测试说明：[tests/README.md](tests/README.md)
