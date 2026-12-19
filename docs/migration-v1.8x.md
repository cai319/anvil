# 离线 v4 → v5 迁移（`anvil migrate-1.8x`）

> **规范性依据**：本文与实现以 v1.8x 规范
> `docs/design/2026-12-03-v1.8x-spec.md`（含附录 J errata）为准。本文描述迁移
> 行为；与规范冲突时以规范为准。

本文说明 v1.8x 迁移工具的**回退边界**、对账输出、Windows 路径处理，以及 native
session / secrets 策略。命令位于 `anvil migrate-1.8x`。

## 0. 一键升级脚本（推荐）

仓库提供 `dev/scripts/upgrade_to_v1_8x.py` 及同目录包装脚本，自动完成
“检查 → 备份选择 → 离线转换 → 校验 → 原位切换”：

```bash
# macOS / Linux（在仓库根目录）
bash dev/scripts/upgrade-v1.8x.sh

# 任意平台（Python 3.11+）
python dev/scripts/upgrade_to_v1_8x.py
```

```powershell
# Windows
powershell -ExecutionPolicy Bypass -File dev\scripts\upgrade-v1.8x.ps1
```

也可以直接双击：macOS 打开 `dev/scripts/upgrade-v1.8x.command`，Windows 打开
`dev/scripts/upgrade-v1.8x.bat`；按提示选一次即可完成全部步骤。

脚本行为：

- 自动定位 `data/anvil.db`（也支持 `--data-dir` / `--db` / `ANVIL_SQLITE_PATH`）；
- 检查 7317 端口是否有服务在运行，要求先停止 Anvil；
- **只问一次**：`1) 备份后升级` 或 `2) 不备份，升级成功后删除原库`；
- 转换到临时目标库并校验 `schema.version=5`，失败时原库完全不动；
- 成功后原位替换 `anvil.db`：选 1 保留
  `anvil-v4-backup-<时间戳>.db`；选 2 删除原 v4 库；
- **任何报错都不会删除原库**：转换失败、切换失败、切换后校验失败都会自动恢复
  原 `anvil.db`；即使只是临时副本清理失败，也会保留原库副本而不是丢弃；
- 报告/隔离清单写到数据目录，`agents/`、`repos/`、`task-workspaces/` 不被修改。

自动化/无人值守：

```bash
# 备份后升级
python dev/scripts/upgrade_to_v1_8x.py --yes --backup

# 不备份并删除原库（不可恢复）
python dev/scripts/upgrade_to_v1_8x.py --yes --no-backup
```

## 1. 写入边界

- **只写目标库**：源库以 SQLite `mode=ro` + `PRAGMA query_only=ON` 打开，转换前后
  都会校验源库 SHA-256；任何写入源库的行为都会使迁移失败。
- **目标预检 fail-closed**：已有目标库先以只读方式校验（必须是 SQLite；schema
  版本不高于 v5；不能来自其他源库指纹；无标记的既有目标只能是本源库的兼容部分
  克隆/行子集）。校验失败时不创建、不修改目标库，也不触碰源库。
- **单事务提交与原子对账**：新目标/部分恢复目标在同一个 `BEGIN IMMEDIATE` 事务内
  完成克隆、派生行写入与源↔目标对账；对账不一致会回滚并拒绝提交（新建目标文件
  一并清理），不会留下半应用/未对账的 v5 库。
- **目标库为独立 v5 文件**：转换在单个 `BEGIN IMMEDIATE` 事务内完成 schema 克隆、
  v5 扩展表和派生行写入。进程被杀或异常时事务回滚；重跑按源库指纹 + native
  session 策略幂等收敛，不产生重复行，也不会留下半应用状态。
- **v4 / v5 数据隔离**：目标库写入 `schema.version=5` 与
  `migrate.v18x.target_version=5`。1.7x 的 schema 版本守卫会拒绝打开该库；
  v1.8x 也不双读 v4 源库。

## 2. 回退边界（必须写进发布/切换手册）

1. **切换前**：源库从未被修改，可以直接继续用 v4；目标库可随时丢弃重建。
2. **切换后**：一旦 v5 目标库接收了新事实（新 task/run/finding/知识等），再切回
   源 v4 会**丢失这些新增事实**。回退不是“双向同步”。
3. **回退步骤**：
   - 停止所有写入 v5 目标库的进程；
   - 保留 v5 目标库与迁移报告/隔离清单用于审计；
   - 继续使用未改动的源 v4 库，或恢复切换前的 v4 备份；
   - 不要让 1.7x 指向 v5 目标库（schema 版本不兼容）。
4. `runs` / `context_manifests` 的显式坐标列和 `workflow_slices` 等 v5 派生表
   只存在于目标库；源库不能被 1.8x 运行时直接使用。
5. 自动化门禁：`tests/test_v18x_migrate.py`（源库不变、预检 fail-closed、崩溃/
   中断恢复、对账）、`tests/test_v18x_rollback_boundary.py`（离线导出/导入与回滚
   边界）、`tests/test_schema_registry.py`、`tests/test_schema_version.py`、
   `tests/cli/test_upgrade.py`。

## 3. 对账（`--reconcile`）

迁移完成后默认执行对账；`--no-reconcile` 可跳过。报告写入 `--report` 指定的 JSON，
并在 `summary["reconciliation"]` 中返回：

- `row_counts`：每张源表 `source` / `target` 行数及是否一致。`sessions` 标记为
  `policy: "secrets-excluded"`，源 token 行不会被复制。
- `row_digests`：按源列（排除凭证/策略列）排序后的 SHA-256 行摘要。
- `relationships`：检查 orphan 的 key 关系，包括
  `workflow_slices.cycle_id/loop_item_id`、`cycles.loop_item_id`、
  `loop_items.parent_loop_item_id/containing_cycle_id`、`context_slots` /
  `context_inbox_cursors` / `context_manifests` 的显式地址、`runs` 坐标等。
- `logical_digest`：由转换计划生成的 v5 逻辑行与目标库中对应行的稳定摘要；包含
  `loop_items`、`cycles`、`workflow_nodes`、`workflow_slices`、
  `workflow_revisions`、`context_slots`、`context_inbox_cursors`、
  `migration_quarantine`，以及 `runs` / `context_manifests` 的坐标列。
- `mismatches`：机器可读的差异列表（`row_count`、`row_digest`、
  `orphan_relationship`、`logical_digest`、`schema_version`、`migration_state`、
  `source_fingerprint`、`secret_leak` 等）。
- 目标库通过 `settings` 记录迁移状态：`schema.version=5`、
  `migrate.v18x.target_version=5`、`migrate.v18x.source_sha256`、
  `migrate.v18x.state=applied`；`summary["migration_state"]` 与
  `anvil migrate-1.8x --json` 报告同一状态。

任一 mismatch 会使 `summary["ok"]` 为 `false`，CLI 以非零码退出；目标库不应切换上线。

## 4. Windows 路径与编码

- 路径统一通过 SQLite URI 传递：盘符保留、反斜杠归一化为 `/`、空格与 Unicode
  按 UTF-8 百分号编码（`file:C:/...?...`）。
- 源库、目标库、报告和隔离清单都支持空格、`#`、Unicode 目录/文件名；JSON 报告
  固定 UTF-8 + `\n` 换行。
- 迁移不依赖 POSIX 分隔符；WAL 模式源库通过只读连接读取，转换期间若源库发生变化
  会以 SHA-256 校验失败关闭。

## 4.1 Schema / 迁移 Registry 与状态报告

- 在线 schema 创建与版本迁移由单一 `anvil.db.registry`（`MIGRATION_REGISTRY`）
  按 `bootstrap → expand → migrate`（保留 `contract` 阶段给后续删除旧表/镜像列）
  顺序声明并执行；每个条目幂等，执行状态记录在 `schema_migrations` 表。
- 启动时（`db.connect`）记录 schema 版本与迁移状态日志（`version=`、
  `migration_state=`、applied/pending/failed 计数）；`GET /api/v1/system/meta`
  返回 `migration_state` 与 `migration` 摘要。
- `anvil upgrade --check/--doctor/--migrate --json` 报告 `migration_state`
  与 `migration`（`state`、`schema_version`、`applied`/`pending`/`failed`）。
- v1.8x 离线转换器保持现有 v4→v5 行为与增量迁移兼容；目标库首次由 1.8x 打开时
  同样经过 registry 的幂等版本迁移并更新迁移状态。

## 5. Native session 与 secrets

- **默认不导入 native session**：`role_sessions.session_id`、
  `role_task_sessions.session_id/runtime_id` 以及 `context_slots` 的会话身份都清空，
  槽状态归一为 `idle`/`dead`，避免把旧机器的 CLI 会话误当成本机可恢复会话。
- **可选导入**：`--import-native-sessions` 会 best-effort 保留 session id，但：
  - 源库存在活跃会话（`starting`/`busy` 或带 pid）时，必须同时提供
    `--verify-native-sessions` 显式确认；否则迁移失败关闭（不写目标库）。
  - 导入后仍会清除 pid/busy 状态，恢复会话仍需运行时权限与 checkpoint 验证。
- **凭证始终排除**：`sessions.token` 行被删除、`role_sessions.token` 置空、
  `mcp_servers.env_json` 清空；隔离清单 `raw_json` 也会移除 token/env/session_id
  等敏感键。
- 报告 `summary["native_sessions"]` 记录 `mode`（`excluded` / `imported` /
  `imported_verified`）、源会话数与活跃会话数。

## 6. 常用命令

```bash
# 常规迁移 + 对账报告
anvil migrate-1.8x --from anvil-v4.db --to anvil-v5.db \
  --report migrate-report.json --quarantine migrate-quarantine.json

# 只分析，不写目标库
anvil migrate-1.8x --from anvil-v4.db --to anvil-v5.db --dry-run \
  --report plan.json

# 显式导入并确认活跃 native session（凭证仍不复制）
anvil migrate-1.8x --from anvil-v4.db --to anvil-v5.db \
  --import-native-sessions --verify-native-sessions
```

## 7. 遗留清理与回滚边界（#494）

- #494 removed in v1.88.0: 三个兼容空开关与死配置已删除
  （`ANVIL_CONTEXT_PACKET_V18X`、`ANVIL_CONTEXT_ASSEMBLER_V2`、
  `ANVIL_WARM_DELTA_GENERIC`、`ANVIL_CHANNEL_KNOWLEDGE_PLANNING_CHARS`），并加强了
  legacy 名称/旧路径/未登记环境变量的 CI 门禁及移除 ticket 到期校验；
  默认迁移路径不包含任何破坏性 contract 步骤。
- `workflow_steps` 兼容投影、`slice_key` 等镜像列、legacy v1 模板字段/别名与
  offline 迁移读取层仍保留为只读/兼容面，待迁移对账完成后再按
  `bootstrap → expand → migrate → contract` 的 `contract` 阶段删除；当前由
  `#467` 跟踪，截止版本 `1.89.0`。
- 删除前必须先做离线备份并确认 `reconcile_execution_expand`（或迁移报告中的
  `logical_digest`/relationships）无漂移；contract 步骤是单向不可逆的，不能与
  回退到 1.7x/v4 混用。回滚到 #494 之前的构建时，已被拒绝的旧环境变量会被旧
  构建重新接受，但升级后的库仍保持 v5 兼容。
