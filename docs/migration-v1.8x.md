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
  [#513](https://github.com/cai319/anvil/issues/513) 跟踪，正式发布 v1.89 系列前须完成。
- 删除前必须先做离线备份并确认 `reconcile_execution_expand`（或迁移报告中的
  `logical_digest`/relationships）无漂移；contract 步骤是单向不可逆的，不能与
  回退到 1.7x/v4 混用。回滚到 #494 之前的构建时，已被拒绝的旧环境变量会被旧
  构建重新接受，但升级后的库仍保持 v5 兼容。

<a id="v189"></a>
## 8. v1.89 候选版本的生产数据复核

**当前暂停切换。** 仅允许 1.89.1 兼容构建合入 release/v1.89。#513 的集成登记在 1.89.2 失效，正式发布仍被阻止。保留现有服务和旧库，不把演练副本接到生产进程。下述工具适用于已有 schema 5 的库。schema 4 仍按前文离线转换。

### 正式发布检查

打标签前在仓库根执行 `python dev/scripts/check_release_readiness.py`。提交到 main、目标为 main 的 PR 和版本标签也会触发该检查。非零退出时停止发布。标签触发的检查无法阻止标签本身创建。

即使删除了最后一个旧名称，#513 仍会阻止发布。完成下述生产复核、迁移、回退演练和多角色工作流验证后，在 #513 附脱敏证据。经审核将该票从注册表的 tickets 移入 retired_tickets，同步移除对应临时范围测试并保留通用到期和发布检查。重新执行检查和全套 CI，通过后才可发布。

### 兼容范围清单

#513 接管的 40 处登记还剩 38 处。记忆与运行 API 已移除两处 slice_key 例外。公开输入仍是 cycle_id，服务内部按 cycle_key 传递轮次，slice_id 仍用于定位物理步骤。旧文件和审计记录的键保持原样。

手动创建 Run 和写入笔记时，按 cycles 和 workflow_slices 将已知 cycle_id 解析为本任务的轮次标签。引用其他任务的轮次返回 422。同一任务有多个轮次复用同一个标签时，按标签存储无法区分，返回 409 并保留原数据。未登记为轮次 ID 的历史标签仍按原值处理。工作流运行时仍禁止手动派发。

下表按注册表条目计数。删除一处前要确认旧库、历史回放和当前写入者都已停止依赖该字段。

| 复核对象 | 原字段和登记数 | 退出条件 |
| --- | --- | --- |
| 运行和会话坐标（15） | slice_key 8、source_slice_key 3、current_slice_key 3、context_slice_key 1 | 逐项区分物理步骤和循环轮次，验证重启不会串用上下文或重放投递 |
| 工作流投影（15） | body_step_id 6、loop_id 6、loop_header_id 3 | 核对循环头、展开步骤、并行依赖和历史回放 |
| 授权和模板（8） | bound_role 2、task_reviewers 2、role_slots、role_slot、reviewer_slot、default_role 各 1 | 逐版核对执行者、审查者和审批权限，确认迁移保留原规则 |

### 盘点和隔离演练

在仓库根使用安装了后端依赖的 Python 解释器。第一条只读。第二条要求全新的私有目录，SQLite backup 会包含已提交的 WAL 数据。数据库、报告和输出含内部标识，按生产数据保护，禁止提交到仓库。

```sh
python dev/scripts/prepare_v189.py --source /path/to/anvil-v5.db --summary-only
python dev/scripts/prepare_v189.py --source /path/to/anvil-v5.db --stage /private/path/rehearsal --summary-only
```

`--summary-only` 让终端只输出固定分类和计数，适合在共享终端查看。省略后会打印含内部标识的完整报告。指定 `--stage` 时，私有目录中的 report.json 始终保留明细。

- 退出 0 表示本次扫描未发现复核组。只读模式的 ready 行仍未落库。该状态不能替代全量版本验收。
- 退出 2 表示有需复核的记录，运维流水线应停止。按 report.json 中 tasks.tasks、tasks.unowned_workflows 和 templates 分组处理。tasks.missing_task_ids 单列缺失的任务 ID，tasks.unowned_sources 汇总缺少工作流主记录的表，包括有意保留的审计历史。重叠行不能相加。
- 退出 1 表示准备失败。不得使用 incomplete.db。修复原因后用新目录重跑。
- candidate.db 仅是演练副本。工具不切换服务，不备份图数据库、工作区、原生会话目录或其他外部文件。完成复核后按生产留存策略处置副本。切换前必须停止写入、做完整备份并重新盘点，严禁将旧快照覆盖期间新增的写入。

### 可自动处理的范围

只补任务归属明确、同义旧键有值且新键为空的镜像。对有删除记录的 ID 不推断新旧任务相同。派遣子任务还需确认来源任务。游标碰撞、按 Slice 分槽、会触发投影回写的步骤不自动覆盖。逐工作流双向核对物理 Slice 与非 header 步骤，保留 Loop header。检查问题板审查者与任务、角色的关联。历史事件、检查账本和投递旧键不能直接解释成物理 Slice 标识。对事件按同一任务的 Run、Workflow、执行轮次和已有 Slice 坐标交叉核对。events_confirmed_by_run 和 events_confirmed_by_slice 只表明找到了佐证，不改动原始账本。events_confirmed_by_slot 仅接受能核对任务、工作流、角色、步骤和回收原因的系统上下文回收事件。events_legacy_coordinate 是剩余未核实的事件。

delivery_confirmed_by_run 表示投递已送达或已丢弃，且终态证据、角色、阶段、运行和步骤坐标一致。该分类不能证明外部服务已执行操作。run_deliveries_legacy_coordinate 包含缺失运行、在途和字段不一致的投递。先核对原始运行与外部接收记录，禁止用重新投递来验证。

reconciliation 汇总跨表诊断。delivery_missing_run 统计所有无对应 Run 的投递，delivery_missing_run_with_legacy_key 是其中带旧键的子集。旧检查账本的 run_id 可能指检查作业，check_scope_matched 仅表示作用域有佐证。check_scope_unresolved、缺失任务的删除记录和 ID 重用风险都要回查备份。同一任务的多种风险只计一组。

### 模板版本与规则

- 以现有草稿为转换来源，没有草稿时使用当前发布版。只对可无损转换的活动模板追加草稿，保留原件、布局和发布指针。归档不生成草稿。
- 独立检查当前发布版、归档后仍可调用的版本及可显式选取的旧发布版。同一模板各版本合计一组。发布 v2 后仍要核查 historical_template_risks，不能删除历史记录来消除告警。
- template_pin_risks 统计活动任务、工作流和待审批工作流草案对旧版或无法解析版本的引用。有风险时额外计一组。先核对审批前后引用，避免恢复后重新派发。
- 对需复核的活动 v1 来源，使用明确且一致的原角色映射在内存中编译并回转 v2。template_preview 中 recompiled 表示能回编译。changed_* 统计指定字段发生差异时的原列表项数或字段数。检查角色、审查人、依赖、退回路径及合同。逐项确认反馈、验证规则和循环触发时点，分别查看 loop_entry / loop_acceptance 和循环内步骤的 loop_step_entry / loop_step_acceptance。映射不明确时不猜测。预演不授权、不保存候选、不代替语义确认。

### 隔离恢复演练

在所有写入者停止后，保存同一时间点的独立备份。下列命令读取离线输入，临时副本会自动清理。使用互不重叠、无链接的绝对路径。根据任务和会话的实际绑定单独准备无凭证的工作数据与原生会话历史。禁止传入整个用户主目录、运行时配置目录或凭证。工具会拒绝常见凭证文件，无法识别所有私密内容。

```sh
python dev/scripts/rehearse_v189_restore.py \
  --main /private/backup/anvil-v5.db --graph /private/backup/anvil-graph.db \
  --workspace /private/backup/work --sessions /private/backup/session-history
```

工具在私有目录重建 WAL 索引，验证 SQLite 完整性、外键、表结构和逐行内容，按文件比对工作区和会话历史。退出 1 表示失败，退出 2 表示缺少或未提供非空目录，退出 0 表示四类输入均完成内容核对。始终返回 `release_signoff=false`。另行核实备份覆盖范围、停写时间、权限、原路径续接、审批恢复及外部投递结果。恢复练习不启动服务。若出现差异，暂停切换，隔离候选，保留旧服务和停写快照。已产生新写入时先对账，禁止直接覆盖或重放。

### 人工决定与切换

1. **默认保留**。按任务 ID 确认任务是否存在。对历史 ID 和无归属工作流，先查同批备份、审计与来源关系。无归属不等于可删除。保留原始副本，无法建立可靠归属时隔离并阻止删除旧列。
2. **修复后重跑**。匹配 workflow、execution、角色、Cycle 和 Slice。只接受唯一且与原始证据一致的映射。保留旧值及复核记录。授权不清时由原负责人确认，不能从运行历史推断新增权限。
3. **用户明确选择删除**。仅对用户确认已废弃且确实无法兼容的具体任务，在原版本中先导出并核查关联子任务、Run、审计、工作目录和保留要求。通过现有人工身份的任务删除入口逐项操作，禁止批量推断、强制删除或直接删表。核查后台清理结果和派遣子任务，再重新备份并执行演练。没有对应任务的旧记录不得用此入口处理。
4. **正式发布前**。复核所有差异，完成旧写入者迁移、契约门禁、旧库恢复和灰度。核对人工请求、角色版本、证据、重启时不重复派遣。任何差异都保持旧服务为唯一写入者。有外部副作用的记录先对账，不能靠回滚数据库重放。
