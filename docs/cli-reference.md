# Anvil CLI 参考

> 作者 / 维护者：ikaruga 00818083

> **规范性依据**：涉及 v1.8x 执行模型（Slice/Cycle/Loop、执行坐标、`--slice-id`
> / `--cycle-id` / `--loop-item-id` / `--logical-step-id`）时，以
> `docs/design/2026-12-03-v1.8x-spec.md`（含附录 J errata）为准。legacy
> `--slice` / `--cycle` 已从 CLI 移除。

面向人和 Agent 的命令参考。**不要凭直觉猜命令**：先运行 `anvil <command> -h`，
每个命令的帮助里都有动作列表、必填参数与示例。参数错误会返回 `error:` 原因和
`hint:` 下一步提示；状态冲突（409）先查状态再重试。

- 入口：`anvil`
- 后端默认：`http://127.0.0.1:7317`
- 版本：`anvil --version`（不连接后端）
- 所有命令支持 `-h` / `--help`
- 文档与实现不一致时，以 `anvil <command> -h` 为准

### 升级 CLI

Anvil CLI **没有** `anvil update` 子命令，它跟随后端源码一起发布：

```bash
# 开发安装（editable）：更新代码后立即生效，无需重新安装
git pull
# 如果换了 Python 环境或入口失效，再执行：
pip install -e dev/agentcli

# 打包安装：在启动后端的同一 venv 中重装
pip install --force-reinstall <anvil-cli-wheel-or-sdist>
```

升级后检查：`anvil --version` 应与 `dev/VERSION` 一致；`anvil <command> -h`
应显示新动作。命令/选项列表由 Typer 从源码生成；各命令的示例（epilog）和
参数错误提示（`error:` / `hint:`）在 `dev/agentcli/anvil_cli/main.py` 中维护；
`docs/cli-reference.md` 为人工维护，新增/修改 CLI 命令时需同步更新。

### 升级数据库

`anvil upgrade` 是本地命令，不依赖后端已启动，但需要同一环境安装 `anvil` 后端包；
读取 `ANVIL_SQLITE_PATH`，或由后端配置推导默认 `data/anvil.db`，也可用 `--db` 显式指定。

```bash
anvil upgrade --check [--json]    # 版本/转换状态；v4 为 requires-1.8x-conversion，退出 3
anvil upgrade --backup [--json]   # 只读在线备份，输出备份路径（不改 schema）
anvil upgrade --migrate [--json]  # 仅 v5 可用；v4/更早失败关闭，退出 3
anvil upgrade --doctor [--json]   # integrity_check、schema、备份目录与运行态对账
```

规则：

- 四个动作互斥；不传动作时默认 `--check`。
- v1.8x 起 `schema.version=5`：新/空库直接初始化到 v5；**已存在的 v4 或更早数据库
  不会在线迁移**，启动与 `--migrate` 都失败关闭，并提示
  `anvil migrate-1.8x --from <v4.db> --to <v5.db>`。源库保持只读不动。
- `--check` 的 `conversion_status`：v4/更早为 `requires-1.8x-conversion`，v5 为
  `up-to-date`；同时报告 `migration_state`（`up_to_date` / `pending` / `failed` /
  `requires_conversion` / `newer`）与 `migration` 摘要（applied/pending/failed）。
  转换后必须用新目标库启动，不要把 1.7x 指向 v5 库。
- 数据库版本高于当前构建时，`--check`/`--migrate` 返回 3，后端也会拒绝启动。
- `--doctor` 默认只报告，不改运行态，包含 `migrations` 检查项；v5 的 `--migrate`
  只做幂等 schema 初始化并报告迁移状态。

## 1. 身份与环境

| 环境变量 | 作用 |
|---|---|
| `ANVIL_ENDPOINT` | 后端地址，默认 `http://127.0.0.1:7317` |
| `ANVIL_TOKEN` | 会话 token；Agent 使用运行时注入的 run token，人类可显式设置 |
| `ANVIL_TOKEN_FILE` | 人类 token 文件路径；未设置时依次读取 `data/auth-token`、`~/.config/Anvil/token` |
| `ANVIL_AGENT_SLUG` | 角色 slug；缺失时 CLI 以 human 身份调用 |
| `ANVIL_TASK_ID` | 当前任务 id；多数任务/步骤命令的默认 target |
| `ANVIL_RUN_ID` | 当前 run id（由运行时注入，用于 stale-run 围栏） |
| `ANVIL_SANDBOX` | 执行沙箱模式：`enforce`（默认）/ `host-unsafe`（显式关闭，审计+警示） |
| `ANVIL_SANDBOX_IMAGE` | 严格档工具链镜像，默认 `anvil-toolchain:1.81.0` |
| `ANVIL_WSL_DISTRO` | Windows 严格档使用的 WSL2 发行版（默认 WSL 默认发行版） |

规则：

- 身份由 token 决定，不能用 `--role`/请求头冒充其他角色。
- 删除、审批、重置等人类操作需要 human token；Agent 应改用 `mention --to human`
  或 `action prepare`。
- 共享 token 只代表 human，不能冒充 Agent 角色。

### 1.1 文件参数与临时目录

需要 `--file` / `--content-file` / `--evidence-file` / `--tree-file` 的命令，
优先使用**当前工作目录的相对路径**（如 `plan.json`、`roles.json`），或绝对路径。

- macOS / Linux：可用 `$TMPDIR` 或 `/tmp`（如 `/tmp/plan.json`）。
- Windows：用 `%TEMP%`（cmd）或 `$env:TEMP`（PowerShell），例如
  `%TEMP%\plan.json`、`$env:TEMP\plan.json`；**Windows 没有 `/tmp`**。
- 不要写死 `/tmp`；跨平台脚本用 Python `tempfile.gettempdir()` 获取临时目录。
- Agent 在自己的 cwd 写文件即可，不必强制使用系统临时目录。
- Shell 语法：示例中的 `$ANVIL_TASK_ID` 在 PowerShell 写作 `$env:ANVIL_TASK_ID`，
  cmd 写作 `%ANVIL_TASK_ID%`；其余命令参数相同。

## 2. 退出码

| 码 | 含义 | 典型处理 |
|---|---|---|
| 0 | 成功 | — |
| 1 | 通用失败 | 看 `error:`，检查后端/网络 |
| 2 | 参数错误 | 按 `hint:` 修正，运行 `-h` |
| 3 | 状态冲突 | 先 `task show` / `step show` 查状态，不要盲目重试 |
| 4 | 无权限 | 换正确角色 token，或升级给 human |

## 3. 命令总览

| 命令 | 用途 |
|---|---|
| `anvil --version` | 查看 CLI 版本 |
| `anvil upgrade ...` | 本地 schema 检查/备份/迁移/自检（不依赖后端已启动） |
| `anvil task ...` | 任务：列表/创建/澄清/委派工单/验收/认领/评论/提交/归档/任务知识/交付件 |
| `anvil step ...` | 工作流步骤：show/plan/submit/decide/escalate/replan/packet |
| `anvil workflow ledger` | 工作流检查台账与指标报告（N_total、有效红、harness 比例等） |
| `anvil workflow explain <wf>` | 只读解释调度计划：每个 pending Slice 的 dispatch / Blocked(reason) 与资源容量分配（`dispatch-plan` 同义） |
| `anvil slice list` / `slice show` | 只读查看 canonical Slice 生命周期与派生阻塞原因 |
| `anvil workflow split-plan` | Split Planner 提交/发布 Cycle Split Plan；`split-context`/`split-plans` 只读契约 |
| `anvil workflow approve` | human 批准最新 workflow revision |
| `anvil memory ...` | 角色记忆：`append` / `search` / `compact` |
| `anvil job ...` | 后台作业：`list` / `status` / `wait` / `retry` |
| `anvil eval planning ...` | 离线规划评测：`snapshot` / `run` / `metrics`（本地 DB，不调真实模型） |
| `anvil init` | 首启引导：发现运行时并确保 Cindy 助理存在 |
| `anvil check ...` | 引擎执行的验收检查：template/run/list/show/result/logs/artifacts/cancel |
| `anvil finding ...` | 问题板：安全 finding 的填写/提交/完成（reviewer） |
| `anvil knowledge ...` | 角色知识：检索/索引/补全/仓库/知识卡 |
| `anvil note write` | 写入角色笔记（实践门控） |
| `anvil role ...` | 角色：list/propose/expand/export/import；思考强度走 Web/API |
| `anvil rsi ...` | 角色 RSI：show/observations/trigger/retro/candidates/eval |
| `anvil runtime ...` | 运行时兼容矩阵 + 改进提案：matrix/propose/evidence/proposals/show/export |
| `anvil poc ...` | 受控 PoC/动态验证：template/run/list/show/logs/artifacts/cancel |
| `anvil sandbox ...` | 执行沙箱：status/self-check/provision（Windows WSL2） |
| `anvil workspace ...` | 频道与频道知识卡 |
| `anvil lesson propose/fill` | 提议共享经验 / 收割角色补全字段（human 审批） |
| `anvil reminder ...` | 定时提醒（含任务完成知识收割提醒） |
| `anvil self ...` / `anvil whoami` | 当前身份、会话、自我维护 |
| `anvil inbox ...` | Agent 收件箱（拉模式） |
| `anvil lease ...` | 执行租约与路径预留 |
| `anvil board ...` | 工作流草案（planner） |
| `anvil action ...` | 危险操作卡片（人类执行） |

## 4. 任务：`anvil task`

```bash
anvil task list [--type T] [--tag T] [--parent <id>] [--json]
anvil task show <id> [--json]
anvil task delegations <id> [--json]          # 父任务下的委派工单与父 step 状态
anvil task delegation-requests <id> [--json]  # 结构化委派请求（pending/consumed）
anvil task delegation-request <id> --parent-step <step-id> --assignee <role>
  [--artifact-step <step-id>] [--blocking-step <step-id>]
  [--acceptance "验收1;验收2"] [--scope-paths design/,evidence/] [--ttl 3600]
  [--template artifact-sync] [--reason "..."]  # PM 登记请求，不建 task
anvil task delegation-consume <request-id>     # 父 step 角色消费请求并创建委派
anvil task artifact-sync <id> --parent-step <step-id> --assignee <role>
  --artifact-step <step-id> [--blocking-step <step-id>]
  [--scope-paths design/,evidence/] [--ttl 86400] [--reason "..."]
                                                # 父 step 角色直接建标准同步委派
anvil task create --title "..." [--description "..."] [--assignee <role>]
                 [--assignees a,b] [--parent <id>] [--parent-step <step-id>]
                 [--workspace <id>] [--repo <name>] [--base-branch <branch>]
                 [--acceptance "验收1;验收2"] [--scope-paths src/a,src/b]
                 [--due-at 2026-12-01T18:00:00+08:00]
                 [--artifact-step <step-id>] [--blocking-step <step-id>]
                 [--reason "..."] [--template artifact-sync] [--ttl 3600]
                 [--knowledge-repos a,b] [--tags a,b] [--type T]
                 [--plan-first] [--planner <role>] [--issue-board]
anvil task assign <id> --assignees a,b
anvil task reviewers <id> --assignees auditor   # planner/onboarding/human
anvil task claim <id> [--paths src/a,src/b]
anvil task unclaim <id>
anvil task heartbeat <id>
anvil task submit <id> --summary "完成摘要"
anvil task delegation-accept <id>
anvil task delegation-reject <id> --feedback "打回原因"
anvil task comment <id> "正文"                 # 也可 --message
anvil task note <id> --for-step <step-id> "正文"  # 系统备注：带入未来步骤上下文，不唤醒
anvil task mention <id> --to <role|human> "正文"  # 也可 --message
  [--cycle-id <cycle-id>] [--context-mode auto|reuse|switch|dispatch]
  [--need-reply] [--notify] [--park] [--decision] [--reply-to <decision-id>]
  [--request-id <request-id>]
  # @human 默认仅通知（L4；不进收件箱，保留在 /human-todos 与时间线，可手动已阅）；
  # 执行期先向责任角色协商或本地重试；只有真实 gating（不可逆/高风险/验收口径冲突/
  # 正式门禁）才用 --need-reply；正式 slice 决策用 --decision（L1，永不降级）。
  # --to 可重复：`--to a --to b --to c` 只写一条消息，每个收件人独立投递；
  # 多个收件人时不要用逗号分隔。
anvil task clarify <id> --file <brief.json>      # 更新规划前澄清简报草稿（不确认/不跳过）
anvil task clarify <id> --resolve <qid> --folded-into <field> [--reason "..."]
                                                 # 按问题 id 收束已答复问题（Cindy/人类）
anvil task dispatch <id> --to <role> "正文" [--cycle-id <cycle-id>] \
  [--acceptance "验收1;验收2"] [--scope-paths src/a,src/b] \
  [--title "..."] [--context-mode auto|reuse|switch|dispatch] [--force]
anvil task block <id> --on <task-id>
anvil task cancel <id>
anvil task reopen <id>
anvil task delete <id> [--force]
anvil task archive <id>
anvil task unarchive <id>
anvil task knowledge-list <id> [--include-subtasks]
anvil task knowledge-write <id> --title "..." --tldr "..." --kind task_finding \
  [--fields '{"finding":"..."}'] [--tags a,b]
anvil task knowledge-delete <id> --id <knowledge-id>   # human
```

规则：

- 位置参数 `action` 默认 `list`；`target` 通常省略，默认取 `ANVIL_TASK_ID`。
- `comment` 只写时间线，不唤醒；`mention` 才唤醒目标角色。
- `mention` 默认按来源/当前切片自动路由：同 task 同 slice 复用；同 task 已知
  slice 切回该槽；`--context-mode` 可显式覆盖（`reuse/switch/dispatch`）。
- `--cycle-id` 标记来源迭代（`--slice-id` / `--loop-item-id` / `--logical-step-id` 为其他 canonical 坐标）；跨 task/跨迭代的请求会通过一次性 wake_note 带入目标
  上下文，避免只 resume 旧 prompt 而看不到新消息。
- **slice 级人工决策（v1.63.0 / v1.88.0 #479）**：仅 **workflow slice run 中的执行
  角色**可用 `anvil task mention <id> --to human --decision "..."` 发起（必须单独
  `--to human`；可附 `anvil-questions` 块，非法块 400，无块生成通用回复卡；人类身份、
  非 slice run、非执行角色或非 human 目标会被拒绝）。`--decision` 是正式 **L1 人工
  决策门禁，永不降级**——打断必要性策略只做审计，不会把它变成通知/本地恢复/角色协商。
  human 用 `anvil task mention <id> --to <role> --reply-to <decision-id> "答复"` 精确答复；
  不传 `--reply-to` 时只在唯一 pending 时自动匹配。pending 只阻塞该 slice 及其
  `depends_on` 后继；agent/system mention 不清除；同一 slice 新决策 supersede 旧决策。
  查询：`GET /api/v1/tasks/{tid}/decisions`；slice/cycle/loop 读模型：
  `GET /api/v1/workflows/{wid}/slices`。
- **@human 回复语义（v1.82 / v1.87.7 / v1.88.0 #479）**：默认仅通知；v1.87.7 起 L4
  通知（普通 `@human` 通知、SLA 提醒等）**不进入 `/inbox` items**，仍保留在
  `/human-todos`、时间线与审计中，可通过 `POST /inbox/ack` 或 `/human-todos/{id}/ack`
  已阅；`notice_count` 保留兼容值 0。执行期 L2 求助按打断治理收敛：**先向责任角色
  协商或本地重试**；无 gating 的 `--need-reply` 会被降级为通知/本地恢复/角色协商
  （409 提示重试或 @ 责任角色），**不生成阻塞待办**；只有真实 gating（DB 步骤不可逆/
  critical、hint 标记不可逆/核心交付件、验收未满足/证据过期等）才保留或升级为需要
  回复的 mention。简报确认、Workflow 草案审批、最终评审与真实风险门是 **L1
  human-only 门禁**，永不降级；澄清/规划（pre-execution）阶段的提问不受 L2 降级影响。
  草案/审批就绪但不需要文字回复时用 `--park` 让 run 继续停住等待审批。真实 gating
  的 `--need-reply`、显式 workflow gate/decision/验收步骤与 `--decision` 是收件箱决策
  条目（`in_review` 期间真实 gating 的 `--need-reply` 也保留）；默认仅通知的评审说明
  只留在时间线（见下方澄清与门控规则）。
- **@ 请求身份与答复路由（v1.86.1）**：每个收件人的 delivery 行是一个独立请求，
  系统在 @ 提示与 wake note 中给出 `request_id`。答复用
  `anvil task mention <id> --to <请求作者> --request-id <request-id> "答复"`：
  只结算该请求，回到请求方提问时的 slice/cycle 上下文；多收件人 @ 时各收件人
  分别结算。只有请求收件人可以答复，且必须发给请求作者（冒充 403、答错人 400）。
  不传 `--request-id` 时只在唯一 open 请求下自动匹配；多条 open 时不猜测，写
  `mention.reply.ambiguous` 审计并保持 pending。存在 pending decision 时回复在
  写入前返回 409。阻塞请求不会被其他角色的讨论释放，只有人类本人回复发送者或
  发送者以新的需回复请求重问才会解除。
- **规划前澄清**：只有 Cindy 的首次规划阶段会触发。Cindy 用
  `anvil task clarify <id> --file brief.json` 更新简报草稿，再用
  `anvil task mention <id> --to human` 通知（结构化 `anvil-questions` 块自动视为需要
  回复；普通进度默认仅通知）。`--file` 只接受任务简报 JSON，
  只更新草稿，不会确认或跳过；确认/跳过是 human-only 的 Web 动作（`POST
  /tasks/{tid}/clarification/confirm|skip|questions/accept`），CLI 不提供。
  - 结构化问题（#458）：`anvil-questions` 每题必须带固定枚举 `dimension`（不含
    `other`）与布尔 `blocking`；缺字段/非法在消息解析与入账处产生格式诊断、不计轮且
    不静默入账。human 在 Web 接受非阻塞开放问题（持久化，`question_ids: []` 表示一个
    也不接受，省略/`null` 才表示全部）；历史 `[已接受]`/无前缀只经读适配器物化为
    `open`，绝不视为 human 接受。
  - Cindy/人类收束已答复问题用 `anvil task clarify <id> --resolve <qid> --folded-into
    <字段或JSON对象> [--reason "..."]`（`POST /tasks/{tid}/clarification/questions/resolve`）；
    `--resolve` 不能与 `--file` 同用；`blocking` 问题必须已有 human 回答或 human 编辑依据，
    否则 409/拒绝。
  任务定义材料性变更（标题/描述/验收/scope/repo/type/base_branch）会把已确认简报
  置为 `stale`。`cindy_clarification` 默认开启。简报 `acceptance` 每条都要求可验证；
  Cindy 在规划时为每个静态步骤与 loop 阶段写 `entry`（入口准则）与 `acceptance`
  （出口准则）。已确认简报的 acceptance 必须由某个步骤/阶段的出口准则覆盖，或在
  草案根级 `deferred` 写明理由；否则创建/编辑/审批 workflow 草案返回 409（v1.65.0）。
- **角色建议门禁**：pending `role_suggestion` 会阻止 workflow / workflow_revision
  审批；`create_bind` 在批准时创建并绑定角色，`authorize` 只授权 planner 创建/绑定，
  完成前审批保持锁定。已有 running workflow 时，绑定未被 workflow 覆盖的角色会被拒绝。
- **角色批准后继续规划**。首次规划时，规划者本人提交的角色建议获批并完成绑定后，系统会为仍在等待的原规划 Run 登记续跑请求。审批响应内的 `wake=pending` 和 `run_id` 表示已排队。若已有工作流或待审工作流草案，不重复规划。未绑定的授权仍由规划者完成角色创建与绑定。继续规划后提交的工作流草案仍需人工审批。
- **工作流步骤不要调用 `task claim` / `task submit`**；用 `anvil step`。`task claim` /
  `task submit` 只用于无 workflow 的直接执行任务。
- 工作流任务仍有 running workflow 时，`task submit` 默认 409；人类强制收口会在 Web 二次确认后
  先终止 workflow（abandon 正在跑的 run），再让 task 进入最终评审。终审驳回反馈被
  路由到 workflow 物理切片会话期间，非 human `task submit` 也返回 409，不能绕过步骤
  状态机（见 §5.2 终审反馈路由）。
- **任务执行门控（v1.87.7）**：`clarification_status in (in_progress, stale)` 时，
  service 层拒绝 `task claim`、`task submit` 与 planner 启动（`POST /plan`、`/dispatch`
  触发的 `start_planner_run` 无条件下拒绝；错误 409、退出码 3，含 task id/状态与
  「先确认或跳过任务简报」提示）。`plan_first=1` 且任务在 `todo` 时，claim 还要求
  `clarification_status in (confirmed, skipped)`，否则提示先走澄清/规划（`/plan`、
  `/dispatch` 或简报确认/跳过）；该限制不追溯拦截已在 `in_progress/in_review/done`
  的存量任务。`claim` 同时受 `planning_conflict` 约束（活跃 planner run、pending
  planning draft、running workflow）。普通非 `plan_first`、`clarification_status=none`
  的直接任务照常 claim/submit。
- 规划期间（`clarification_status=in_progress|stale`、`plan_first`、planner run 活跃
  或存在待审草案）不接受 human `task assign` 或手动 `POST /runs`；先确认/跳过简报，
  等待草案批准/驳回，或改走 `task dispatch`。
- **协作方式先判断**（`COLLABORATION_PROTOCOL`）：先查 workflow 是否已由其他步骤/阶段
  承担该产出；已执行/执行中 → `mention` 负责角色；尚未启动且本 step 需要 →
  记录 workflow 缺口 + `@cindy`/`@human`，评估是否新增委派；尚未启动且本 step 不需要 →
  `task note --for-step` 把信息带入未来步骤上下文（不唤醒）。
- **委派工单**：只有“本 step 验收依赖另一角色的独立交付物（PoC/复现/专门产物）、
  workflow 未排定、目标角色 ≠ 当前 step 角色”才建。工作流内必须带
  `--parent <父任务> --parent-step <步骤ID>`，写清目标/输入/输出/验收/scope/owner/TTL；
  父 step 在委派 done/closed 前不能 submit/decide；提交/验收/打回/取消会主动唤醒父 step
  或负责人。负责人不能验收自己的产出；父任务最终评审仍由 human 完成。
- **谁委派谁创建**：只有父 step 角色能创建委派，`created_by` 固定为
  `agent:<父 step 角色>`；PM/planner/human 不能代建。父 step 为 `pending|running`
  时可创建，`submitted|approved` 时拒绝并提示 reopen 或走 artifact-sync。
  PM 用 `task delegation-request` 登记结构化请求（不建 task 行），父 step 角色用
  `task delegation-consume <request-id>` 消费后创建；请求会唤醒父 step 角色。
- **artifact-sync 模板**：`task artifact-sync` 由父 step 角色一条命令创建标准同步委派，
  默认 scope 仅 `design/`、`evidence/`，验收含共享分支 commit + 文件 sha256，
  不得改 AC/源码，默认 TTL 24h；PM 请求可带 `--template artifact-sync` 引用同一模板。
  设计/契约 step 的 `artifact` 规格（branch/commit/files.sha256）在提交与审批时由引擎
  校验共享分支；不匹配时非门步骤拒绝提交，门步骤拒绝 approve。
- **派遣子任务**：只有“与本切片弱相关、本 step 不依赖其结果、需要另一角色独立上下文、
  结果不要求本 step 等待”才用 `task dispatch`。派遣不阻塞父 step，submit 即 done；
  回切只在原切片仍 running 时尝试。同 task 同 slice 的复核/澄清用 `mention`，不要派遣。
- **协作方式边界**：同角色只读并行用 subagent（需 `subagent_hint` 且运行时支持）；
  仅评审/挑战/澄清用 `mention`；同角色委派、把 blocking 工作 dispatch、重复 workflow
  已排定的 verify/fix/PoC 都是反模式。
- **最终 workflow 审批**：workflow 中出现但未绑定的现有角色会自动加入任务参与者；
  human 指定但 workflow 未安排的角色会阻止审批。可用
  `GET /board/drafts/{id}/participants` 预览；参与者与 workflow 角色以最终评审结果为准。
- `anvil task delegations <父任务>` 查看父任务下的委派工单与父 step 状态；
  `anvil subagent list` 只读查询运行时子代理观测记录（Anvil 不调度其状态）。
- `--issue-board` 由 human **在创建任务时**启用（Web 新建任务默认勾选，可取消；
  前端创建请求始终显式传 `issue_board_enabled: true|false`）；创建时任务会强制走
  Cindy 计划先行（`plan_first`）。**v1.87.7 移除后启用**：`POST
  /tasks/{tid}/issue-board/enable` 已删除，`PATCH /tasks/{tid}` 把
  `issue_board_enabled` 改为 true 返回 409；历史已启用任务继续可读可写。agent 创建
  子任务不能开启问题板。Cindy 用 `task reviewers <id> --assignees <role>` 指定审查者
  （必须是已存在且被 running workflow 覆盖的角色），之后 reviewer 用 `anvil finding ...`
  填写问题板；审查者必须独立于实现者与发现问题者。
- **交付件页面**：执行角色用 `anvil task deliverable add <任务> --title ... --path|--url`
  登记最终交付件；`list` 查看自动聚合 + 显式登记，`update/remove --id` 维护显式条目。
  页面只读展示，文件经任务鉴权端点打开；自动聚合来自步骤证据、切片 `deliverables`
  与设计/契约产物。自动条目按读取时规则分类：URL 证据、切片声明与设计/契约产物为
  核心交付件，其余 step evidence 的 file/artifact 为过程文件（页面折叠展示）。
  交付件可用 `--finding <finding-id>` 显式挂到某个问题板 finding（`add`/`update`），
  `update --no-finding` 解除关联；finding 详情只展示该 finding 名下的交付件与 POC
  artifacts，任务交付件页不再列出这些条目。删除 finding 只解绑交付件，不删除条目。
- **交付件按属性登记，不逐文件**：先整理成 5–15 个类别（项目源码、设计文档、问题清单、
  自动化测试、构建产物、验证证据、配置等），每类只登记 1 条；`--kind artifact`
  的 `--path` 指向目录或类别清单，`--description` 写范围、文件数与索引。只有独立可
  评审的单文件（最终报告、发布包）才单列；一个软件开发任务不应出现成百上千条交付件。
  每个任务最多 50 条显式交付件，超过返回 422。
- **已有 Roster 时 `assign` 只追加新角色**：首次调用会创建/更新角色追加提案并
  @human（返回 202 / `pending_review`）；human 反馈或批准后重新执行同一命令即可。
  批准只授权 planner，角色仍由 planner 创建/绑定，不会替换已有 assignees。
- `archive` 只接受 `done/closed` 任务；归档任务仍在频道/`#无主题` 中可见。
- `cancel` → `reopen` 会接回最新执行：workflow 仍 `running` → 任务回到 `in_progress`
  并立即唤醒挂起/空闲的步骤 run，**不重新规划**；workflow 已 `done` → `in_review`；
  无 workflow 或 workflow `terminated/failed` → `todo`，再决定是否重新派发/规划。
- `knowledge-write` 的 `--kind` 例如 `task_finding`；`--fields` 必须是 JSON 对象。
  任务参与角色默认可写 `active`；知识收割者（Cindy）对非参与任务只能写 `proposed`，
  不能直接写 `active`，仍需任务参与者/human 批准。
- `submit` 涉及具体交付件时，摘要必须逐项列出交付件的**性质、内容简介与绝对路径**；
  绝对路径须真实存在，不能只写文件名/相对路径。无交付件时明确写「本次提交无具体交付件」。
- **终审评审**：`anvil` 不提供任务评审 CLI 命令；human 在 Web 评审横幅或调用
  `POST /tasks/{tid}/review`。请求体 `{approve: bool, feedback?, rework_targets?,
  acceptance_criteria?, target_slice_id?, target_step_id?}`：approve:false 时
  workflow 任务的反馈默认路由到最后可执行物理切片，也可传物理 `target_slice_id` /
  `target_step_id` 指定切片会话（两者冲突、不属于最新 workflow、指向 loop header 或
  歧义逻辑 id 返回 409）；`rework_targets` 仍兼容角色/直接任务语义。详见 `docs/issue-board.md` §3.1。
- **面向自然人的沟通**：@human 消息、评审说明与 submit 摘要要让非技术读者只看一条就能
  理解并行动：先写结论与需要人类做什么，再给背景、选项/后果/推荐与下一步；不要用内部代号、
  JSON、日志或「见上文/之前那条」；涉及交付件时按上一条列出绝对路径，没有就写
  「本次无具体交付件」。

## 5. 工作流步骤：`anvil step`

```bash
anvil step show <workflow-id> [--json]
anvil step plan <wf> <plan-step> --file plan.json
anvil step submit <wf> <step> --summary "..." \
  [--evidence-file evidence.json] [--changed-paths src/a,src/b] \
  [--slice-spec-file spec.json] [--candidate-version-ref git:<sha>]
anvil step decide <wf> <decision-step> --approve --feedback "通过" \
  [--verdicts-file verdicts.json] [--evidence-file evidence.json]
anvil step decide <wf> <decision-step> --reject --feedback "..." \
  [--rework-targets S3,S4] [--reason ...] [--verdicts-file verdicts.json] \
  [--evidence-file evidence.json]
anvil step escalate <wf> <decision-step> --reason "..." \
  [--triggers risk,compliance] [--proposed-decision approve|reject] \
  [--evidence-file evidence.json]
anvil step replan <wf> <slice-step> --reason "..." \
  [--slice-spec-file spec-v2.json] [--red-evidence JOB,...] [--approve]
anvil step packet <wf> <step> [--json]
```

推荐顺序：`step show` → `step plan`（仅 plan_slices）→ `step submit` →
`step decide`（仅 decision）→ `step escalate`（证据/风险需要人工）。

`step packet` 是只读查询；没有 packet 时用 Web「刷新证据」创建/刷新。
人工通过时若本步骤证据已过期，必须显式确认 `acknowledge_stale`（Web 勾选；API 同名字段），
或用 `--evidence-file` 附新鲜证据刷新；上游（`depends_on`）证据免 24h TTL。刷新只重建
决策包，不能复活上游旧证据；`step escalate` 同样支持 `--evidence-file` 附带证据。

**v1.62 切片验收**：

- `step submit --slice-spec-file` 只用于 slice scope 步骤，提交结构化切片 spec；
  引擎随后在 base 上跑红校验。spec 顶层字段：`acceptance`、`seam`、`out_of_scope`、
  `contract`、`deliverables`、`stubs`。每个验收项含 `id`、`kind`
  （`test|command|file_assert|manual`）、`criterion`、`verification`、`evidence`；
  `command` 必须在 `verification` 中声明断言失败 `exit_code`，否则无法锁定。
- `step decide --verdicts-file` 提交逐项判定 JSON 数组：
  `[{"id":"a1","status":"met|unmet|n.a.","evidence_refs":["check:c1"]}]`。
- `step submit --candidate-version-ref` 绑定不可变候选：`git:<sha>`、
  `artifact:<digest>`、`manifest:<sha256>`；多产物候选必须带 manifest digest，
  可变路径/分支会被拒绝（v1.8x #226）。
  `test/command/file_assert` 项由引擎证据给出状态，agent 不能覆盖；`manual` 项由
  decide 判定。存在 `unknown` 或 `unmet` 时通过会被拒绝。
- `step replan` 显式重开切片 scope 并记录原因与新旧 spec 哈希；复用驳回重开机制，
  scope 与下游回到 `pending`，之后必须重新提交 spec 以重跑红校验。删除检查、
  把检查降为 `manual`、修改断言但没有新的红证据属于弱化，需 human 批准
  （`--approve` 或 human 身份）。每片最多 1 次，第二次升级人工。
- 新 loop 模板要求 `decide.role ≠ verify.role`；存量 equal-role 模板使用按阶段隔离的
  上下文槽（role, task, slice, stage）。

`plan.json` 最小结构：

```json
{
  "rationale": "按模块切片",
  "slices": [
    {
      "id": "auth",
      "title": "认证模块",
      "scope_paths": ["src/auth/**"],
      "objective": "梳理认证链路并找出可复现问题",
      "instructions": "...",
      "entry": ["本片依赖的迁移已完成"],
      "acceptance": ["..."],
      "brief_refs": ["1"],
      "execute_steps": [
        {"id": "static", "title": "静态审计", "instructions": "..."}
      ]
    }
  ]
}
```

规则：

- 只对 `running` 步骤操作；返回 409 时先 `anvil step show <wf>`，不要反复重试。
- 步骤 lease 在 run 存活期间由 scheduler 自动续租；长步骤仍应定期
  `anvil task heartbeat`（它同时续租任务与当前步骤 lease）。
- `anvil step show <wf>` 会在每个 `pending` 步骤下打印未激活原因：
  `dependency`、`retry_backoff_until`、`role_busy_step`、`active_run`、
  `lease_held`、`governance`（冻结/预算/并发），并附带归一化的
  `blocked_reason=<reason>`；`ready` 表示下一轮调度即可派发。
- canonical Slice 生命周期与派生阻塞原因（`#474`，不落库）：
  `anvil slice list <wf> [--cycle-id C1] [--status pending] [--json]`、
  `anvil slice show <wf> <slice-id> [--json]`；`anvil workflow slices <wf>` 为等价入口。
  Flat Step 的 Slice 无 `cycle_id`，pending 时输出 `ready=true` 或
  `blocked_reason=<dependency|failed_dependency|lane_barrier|cycle_gate|retry_backoff|awaiting_human|role_busy|runtime_busy|budget>`。
- 调度计划解释（`#478`）：`anvil workflow explain <wf> [--json]`（别名
  `anvil workflow dispatch-plan <wf>`，API `GET /workflows/{wid}/dispatch-plan` 或
  `/explain`）只读展示确定性 dispatch 顺序、每项 `Blocked(reason)`、角色/运行时/系统
  容量分配与影子比对模式；不改变任何状态。
- `anvil step show <wf>` 还会显示待审批的增量修订（`pending_revision`）及影响摘要。
- `plan_slices` 用 `step plan`，`decision` 用 `step decide`，普通步骤用 `step submit`。
- 切片只描述范围/粒度/轮次，**不得指定角色或 loop 阶段**；角色由 Cindy 的 loop 模板定义。
- loop 阶段的 `entry`（入口准则）与 `acceptance`（出口准则）会合并进每片；切片可追加
  本片 `entry`/`acceptance`，但不能删除或弱化模板准则。切片计划不需要回看简报；简报
  覆盖由 workflow 层承接（v1.65.0）。
- 不是工作流任务时才用 `anvil task submit`。
- `step submit --summary` 涉及具体交付件时，必须逐项列出**性质、内容简介与绝对路径**；
  无交付件时写「本次提交无具体交付件」。Cindy 会把这些要求的核验落到 check 环节
  （verify/verify2/decide、gate 或最终人工评审）。

## 5.1 工作流增量修订：`anvil workflow revise`

```bash
anvil workflow revise <wf> --file revision.json --preview   # 仅分析影响
anvil workflow revise <wf> --file revision.json             # 创建修订草案，@human
```

`revision.json` 顶层可写 `rationale` 与 `intent`：

```json
{
  "rationale": "切片角色反馈：认证模块还需补一轮",
  "intent": {
    "add_slices": [
      {"id": "auth2", "title": "认证补充", "scope_paths": ["src/auth/**"],
       "execute_steps": [{"id": "static", "title": "补充审计"}]}
    ],
    "remove_slices": ["pay2"],
    "update_slices": [{"id": "pay", "patch": {"title": "...", "acceptance": ["..."]}}],
    "patch_steps": [{"step_id": "F1", "fields": {"instructions": "..."}}]
  }
}
```

接近/已经完成的 workflow 想补一个验证节点（如 DT-Fuzz）时，用 `external_nodes`
把节点挂在 loop 外，结果回链到目标 slice/步骤：

```json
{
  "rationale": "对已发现问题补 DT-Fuzz 验证",
  "intent": {
    "external_nodes": [{
      "id": "dtfuzz",
      "title": "DT-Fuzz 验证",
      "role": "fuzzer",
      "instructions": "...",
      "acceptance": ["..."],
      "depends_on": ["P1"],
      "target_slice_id": "auth",
      "restart_scope": "downstream"
    }]
  }
}
```

规则：

- 只有 task planner / Cindy 与 human 能调用；执行角色只能 `task mention --to cindy` 反馈。
- 后端重新计算影响，**不要自行判断 safe**：
  `safe_loop`/`safe_future` → 提交修订草案，human 批准后原地应用、不重启；
  `safe_external` → 新增旁路节点；目标/下游已完成的步骤会重跑，workflow/task 会回到进行中；
  `requires_restart` → 不要提交修订草案，改为完整 workflow 草案 + @human 说明受影响步骤；
  `stale`/`invalid` → 重新 `step show` 后再判断。
- 普通修订只能改未来（pending）切片和 pending 静态步骤；改 loop 阶段/角色、增删静态步骤、
  重排切片、修改 running/submitted/approved 步骤都会 `requires_restart`。
- `external_nodes` 与切片修订互斥；目标或重跑范围内有 running 步骤时先等待。
- 同一 workflow 同时只允许一个待审修订；有待审完整 workflow 草案时也会 409。
- 详细设计见本地设计文档（不随仓库发布）。

## 5.1.1 Split Plan 与 Split Planner：`anvil workflow split-plan`

小任务走 Flat Step 工作流，不需要 Split Planner；含 Loop Step 的新 workflow 必须由
任务专属 Split Planner 在运行时产出 Cycle Split Plan。新计划禁止静态/显式 Cycle 列表
或 artifact Cycle 预展开（仅旧数据只读兼容）。

```bash
anvil workflow split-plan <wf> --file plan.json \
  [--loop-item-id <loop-step-id|loop-key|loop-item-id>] \
  [--producer-slice-id <split-plan-step>] [--publish] [--json]
anvil workflow split-context <wf> [--json]       # 获批 Loop Body Logical Steps 契约
anvil workflow split-plans <wf> [--loop-item-id <id>] [--json]
```

规则：

- `split-context` 只读输出每个 Loop Step 的生产步骤与获批 Logical Steps（顺序与依赖）。
- 提交与发布都精确校验：每个 Cycle 覆盖全部获批 Logical Step 各一次（缺失/多出/重复拒绝）；
  `depends_on` 与获批 Loop Body 一致且 `slice_order` 依赖在前；`entry_logical_step_id`
  必须是首片且首片无同 Cycle 依赖；每个 Cycle 至少一个物料，`must_read` 需 `digest` 或
  `archived_path`；最多 50 cycles / 200 slices；`role_overrides` 只能引用获批 Logical Step
  且角色必须在获批 workflow/roster 授权内并与 verifier 分离。
- 发布是单事务：Cycles、Materials 与 Slices 一起出现，失败回滚无部分写入；重复提交/发布幂等。

## 任务决策与复核

Cindy 规划时把建议填入工作流草案的 [决策与复核安排](v1.89/QUALITY_REVIEWS.md)，由人工在提案里修改并一并批准。无需再逐条创建。`anvil quality create` 供执行期间临时补充事项使用。

```bash
anvil quality list --task T1 --json
anvil quality create --task T1 --file decision.json
anvil quality act Q1 respond --task T1 --version 2 --note "已按验收条款核对交付范围"
```

示例文件 `decision.json` 使用已绑定的角色标识。

```json
{"title":"确认交付范围","scope":"简报约定演示视频为可选项","mode":"delegated","owner_role":"pm"}
```

`delegated` 由获授权的角色直接决定，`specialist` 交给专业人员核实，`independent` 先收集判断，再从 `peer_roles` 按顺序选独立复核人。无合适人选时在收件箱请求指派。角色创建的是提案，需人工授权。专业核实与独立复核可以通过 `finding_id` 关联本任务草稿或退回的问题，`publisher_role` 指定当前有写入权限的提交人，默认沿用创建人。不会增加角色的看板写权限。

仅使用 list 返回的本人 `actions`，操作需带最新版本与理由。authorize 批准提议，respond 给出本人判断，endorse 支持，return 退回，reopen 重新核实，cancel 取消提议或未解决的独立事项。对已关联的草稿或已退回的问题，只有人工可用 withdraw 同时撤回问题并结束复核，保留记录且不可重提。人工 assign 或 transfer 时加 `--role` 指定处理人或问题提交人。未获授权的提议不会阻塞任务，已生效的未决事项需在交付前解决。

## 5.2 问题板：`anvil finding`

任务**创建时**启用问题板（`anvil task create --issue-board`）后，由任务 reviewer 在
agent 会话中用以下命令填写安全 finding；human 在 Web 任务详情的「问题板」页签确认
高风险/阻断级 finding（低风险可批量确认/已阅）并完成最终评审。

```bash
anvil finding template                                  # 输出 finding JSON 模板 + 枚举
anvil finding add --file finding.json [--task <id>] [--submit]
anvil finding update <fid> --file finding.json [--task <id>]
anvil finding withdraw <fid> [--note "..."] [--task <id>]
anvil finding contest <fid> --note "..." [--task <id>]
anvil finding resubmit <fid> [--task <id>]
anvil finding submit <fid> [--task <id>]
anvil finding list [--task <id>] [--status ...] [--severity ...] [--json]
anvil finding show <fid> [--task <id>] [--json]
anvil finding complete --summary "..." [--task <id>]
anvil finding delete <fid> [--task <id>]
```

规则：

- `--task` 默认取 `ANVIL_TASK_ID`；只有 `task_reviewers` 能写入，human 也不能代填。
- `add` 默认保存草稿；`submit` 会校验全部必填字段（风险类型/严重等级/模块/函数/文件与行号/
  前置条件/推理链/风险描述/攻击路径/触发点/PoC 状态/技术证明/修复优先级/修复建议/置信度）。
- 未关联复核时，作者可在 human 处置前 `withdraw` 自己 submitted 的 finding（终态 `withdrawn`，
  不计入门禁）；reviewer 可用 `contest --note` 对他人 submitted finding 提异议并唤醒作者；
  作者在 `changes_requested` 后用 `resubmit` 重新提交。
- 代提时先保存草稿，按[决策与复核](v1.89/QUALITY_REVIEWS.md)关联分析负责人和提交人。
  新异议或受审内容变化会让旧判断失效。待分析和必要的独立复核完成后，由指定提交人提交。
- `poc_status=provided` 时 `poc` 填可复现证明；`not_verified` / `not_applicable` 时
  `poc` 必须写明豁免原因。其余 finding 字段一律必填。
- **空问题板自动放行（v1.87.7）**：启用问题板且 0 条有效 finding（排除 `withdrawn`）、
  无 `draft/changes_requested/submitted`、且**未绑定 reviewer** 时，终审/closeout 自动
  放行，无需 reviewer 显式 `finding complete --summary`，也不生成问题板确认卡；有 reviewer
  绑定时仍等待 reviewer 完成并提交 `summary`。
- **无 reviewer 的非空问题板**：全部 finding 已决（无 draft/submitted/changes_requested）
  时，human 可在页面「人工完成问题板」或调用 `POST /tasks/{id}/findings/complete` 并
  填写必填 summary 安全结单（写审计与 comment）；reviewer 已绑定时 human 403，非
  reviewer agent 仍 403。
- **H6/5B 最终评审口径**：所有非 withdrawn finding 都在最终汇总/问题板展示；只有未决
  gating findings 阻断最终评审（critical/high 总是 gating；medium 仅核心关联/critical
  风险时 gating；low/info 不阻断，可批量确认/已阅）。`enter_review` 允许 submitted
  findings；`final_review` 要求问题板就绪 + 未决 gating findings 为空 + 交付件完整。
- **workflow 仍在 running 时不要 complete**：工作流步骤 run 只记录本步骤 findings，
  等所有切片/步骤结束后系统会唤醒收口 run；提前 complete 返回 409。若问题板被提前
  完成，后续切片写入 finding 会自动重开问题板，不会阻断执行。
- **终审驳回反馈**：`POST /tasks/{id}/review {approve:false, feedback?, target_slice_id?,
  target_step_id?, rework_targets?}` 持久化结构化 `ReworkPacket`，把受影响物理切片
  重置为 pending 并在同一 workflow 上创建新 Attempt（`fresh_with_handoff`），不改变
  workflow 结构、不重新澄清、不新建主任务；目标映射显式指定优先，其次按反馈/交付件/
  路径/验收项匹配，兜底最后可执行物理切片（loop 需指定具体物理切片，歧义 fail-closed）。
  修复后重新验证并记录新的 Acceptance Evidence 前，任务就绪检查阻止再次进入最终评审；
  连续多次驳回按既有升级策略处理。无 workflow/无物理切片时回退 assignee 返工通知。
- human 在页面「要求重新评估」后，reviewer 会收到 `[anvil:findings]` run：
  用 `finding list/show` 读取意见，`finding update` 补证后 `finding submit`，再 `finding complete`。
- 收件箱中问题板确认位于独立 `board` 桶（「问题板确认」），不在「全部」主决策列表；
  执行中间阶段不生成 per-finding/board/review 卡，最终阶段每任务至多一张
  `finding_board` 最终汇总卡（展示 `board.summary` 与数量/状态）；空板自动放行不出卡。
- 设计细节见 `docs/issue-board.md`。

## 6. 知识：`anvil knowledge`

```bash
anvil knowledge search "<关键词>" [--task <id>] [--scope auto|role|task]
                       [--kind ...] [--tags ...] [--repo ...] [--limit 8]
anvil knowledge show --id <note-id>
anvil knowledge index [--task <id>]          # 别名 list
anvil knowledge list
anvil knowledge reindex [--dry-run] [--prune] [--self | --all]
anvil knowledge fill --id <note-id> [--title "..."] [--tldr "..."] \
  [--content-file body.md] [--field use_when="..." ...]
anvil knowledge repo-list
anvil knowledge repo-show --repo <name>
anvil knowledge repo-suggest "任务标题"
anvil knowledge repo-create <name> [--fields '{"description":"..."}']
anvil knowledge repo-cards --repo <name> [--kind <status>]
anvil knowledge card-create <repo> --file card.json
anvil knowledge card-template --kind <kind>
anvil knowledge card-validate --file card.json [--for-approval]
anvil knowledge card-approve --id <card-id>      # human
anvil knowledge card-reject --id <card-id>       # human
anvil knowledge explain --task <task-id>
anvil knowledge quality [--repo <repo>] [--json]
anvil knowledge clean --id <card-id> [--dry-run|--apply] [--runtime <id>]
anvil knowledge clean --repo <repo> [--kind proposed] [--limit 5] [--dry-run|--apply]
anvil knowledge feedback --id <card-id> --signal applied|helpful|unhelpful|no_effect
anvil knowledge review [--repo <repo>]                 # 查看到期/低反馈/legacy
anvil knowledge review --id <card-id> --review-action keep|deprecate|refresh
```

规则：

- 页面浏览/搜索不计命中；只有进入 CIC / one-shot 上下文才记 `hit_count`。
- 写入角色知识用 `anvil note write`；不要直接导入其他角色的 notes。
- 知识卡模板：`convention|decision|workflow|role_requirement|insight` 等，
  以 `anvil knowledge card-template -h` 为准。

## 7. 角色笔记：`anvil note write`

```bash
anvil note write notes/<path>.md --content-file <file> \
  --kind module_knowledge|vulnerability_pattern|failure_scenario|task_snapshot|decision|note \
  --scope role|task [--task <id>] [--tags a,b] [--repo <name>] [--module <name>] \
  [--practice-task <id>] [--practice-run <id>] [--outcome "..."] \
  [--source-knowledge id1,id2] [--replace] [--confidence 0.8]
```

规则：

- 文件是真相层；写入会同步文件与索引。
- 角色知识必须有成功实践 + 提炼证据；无证据只能写 draft，不进入检索/CIC。
- Agent 调用 `knowledge reindex --self` 同样受实践门控：直接写入 `notes/` 的无证据内容
  只会落 draft；human 通过 `--all`（`/knowledge/reindex`）复核后才会激活为可检索知识。
- 已 active 的笔记不能被无证据写入覆盖（返回 422）：补充 `--practice-task`/`--outcome`
  等证据，或把未验证内容写到新的草稿路径。
- 参考其他角色知识可以，写入自己的知识库必须经过自己的实践。

## 8. 角色：`anvil role`

```bash
anvil role list [--json]        # 查找系统已有角色（slug/名称/状态/画像）
anvil role gc <slug> [--retention-days N] [--limit N] [--dry-run] [--json]  # human 回收无引用发布快照
anvil role propose --task <id> --file roles.json [--goal "..."] [--json]
anvil role expand --brief "需要一个安全评审角色" --slug <已批准 slug> [--task <id>] [--json]
anvil role export <slug> --version <n> [--out role-<slug>-v<n>.anvil.zip] [--json]
anvil role import <file.anvil.zip> --mode new_role [--slug <new-slug>] [--json]
anvil role import <file.anvil.zip> --mode add_version --slug <existing> [--json]
anvil role import --preview <file.anvil.zip> [--json]
```

`roles.json`：

```json
{
  "rationale": "缺少安全审计能力",
  "suggested_roles": [
    {
      "slug": "security-auditor",
      "display_name": "安全审计员",
      "description": "负责代码安全审计",
      "responsibilities": ["审计代码"],
      "capabilities": {"security-audit": 0.9}
    }
  ]
}
```

规则：

- 先 `role list` 确认已有角色，避免重复创建。
- **新角色先提案**：`role propose` 创建 `role_suggestion` 草案并 @human；
  human 可以反馈/驳回，直到一致后批准。
- 批准后再 `role expand --slug <已批准 slug>` 创建角色（继承创建者 runtime/permission_mode；
  新角色为普通 member，每日配额有限），然后用 `task assign` 加入任务。只能创建提案中
  已批准的 slug；多角色提案必须用 `--slug` 指定。`apply_mode=authorize` 的追加提案
  在批准后仍由 planner 负责创建/绑定；完成前 workflow 审批保持锁定。
- 任务已有 Roster 时，`task assign` 只追加新角色；未获批准会自动生成追加提案，
  human 反馈/批准后重试，不会覆盖已有 assignees。
- **思考强度**：角色级 `definition.runtime.effort = low|medium|high|max` 通过 Web
  「角色 → 运行时」或 `PUT /roles/{slug}/runtime` 配置，没有独立 CLI 命令。Cindy
  默认 `max`，其他角色默认 `high`；修改在下次 spawn/resume 生效，运行时需支持
  Claude Code `--effort`（当前 2.1.332 已验证）。
- `role export` 导出 evolution 版本的 Strategy/Experience + manifest + Charter 引用；
  只支持演进版本（`kind=evolution`），需要 human token。
- `role import` 默认 `new_role`，导入为 `source=import` 的基线且**不自动启用/切换**；
  `add_version` 只追加候选版本，不自动切换；Charter 不一致需 `--allow-charter-change`。
  导入前可 `--preview` 查看 hash/依赖/Charter diff；恶意 zip、hash 篡改或超限会被拒绝。

## 9. 频道与频道知识：`anvil workspace`

```bash
anvil workspace list
anvil workspace create <name> [--repo <name>] [--knowledge-repo <name>]
anvil workspace knowledge list <ws-id> [--status ...] [--kind ...]
anvil workspace knowledge propose <ws-id> --title "..." --tldr "..." \
  --kind convention|decision|workflow|role_requirement|insight \
  [--authority normative|reference] [--fields '{"...":"..."}']
anvil workspace knowledge approve <ws-id> <kid>    # human
anvil workspace knowledge harvest <ws-id> <task-id>
anvil workspace knowledge review <ws-id>
```

规则：频道是任务归属 + 知识作用域，不是聊天室。Agent 写入为 `proposed`；
`approve` 仅 human；harvest 只接受 `done/closed` 任务。Agent 读取频道知识/成员/
资产时，必须在该频道有参与任务，否则 403；human 不受限。

## 9.1 角色 RSI：`anvil rsi`

```bash
anvil rsi show --role <slug> [--json]          # 运行状态：最近周期/outcome/错误/next due
anvil rsi observations --role <slug> [--limit 50] [--json]
anvil rsi trigger --role <slug> [--json]
anvil rsi retro --task <task-id> --file retro.md [--role <slug>] [--json]
anvil rsi candidates --role <slug> [--json]
anvil rsi eval --suite <suite-id> --candidate <candidate-id> [--baseline <n>] [--json]
anvil rsi eval --suite <suite-id> --version <candidate-version> [--baseline <n>] [--json]
anvil rsi backfill --role <slug> [--limit 20] [--json]   # human：重放已 run_failed 但日志里有产物的周期
```

规则：

- 默认角色取 `ANVIL_AGENT_SLUG`；Agent 只能读自己的 RSI 数据，human 可指定角色。
- `show` 是健康面（只读）：区分“没触发 / 被抢占 / run_failed / 模型 no_action”。
  `observations` 仍返回原始观测列表。
- 反思 run 使用 `completion_policy=turn`：本轮结束即 completed；被任务抢占后，
  只要日志里有合法 JSON，`reap` 仍会入库，不再以 run.status 判决产物。
- `retro` 写一条复盘回执，供下一次反思证据包使用；不直接改角色策略。
- `backfill` 需要 human token；用于一次性重放 v1.85 之前被 `run_failed` 标记但
  日志里仍有合法输出的历史周期。幂等，不删除原审计事件。
- `eval` 需要 human token；入队后由评估 worker 单并发执行，返回 `run_id`，
  通过 `GET /rsi/evaluations/{id}` 查询 verdict/diagnosis。
- RSI 总开关 `role_rsi` 关闭时，除只读查询外不产生观察/反思/候选。
- v1.85 起候选创建后自动入队隐藏回放评估：需要已冻结的 8+8 suite；没有 suite
  或数据不足一律 `inconclusive`。只有 `promote` 候选会进入 HumanTodo；`reject`
  自动归档，`inconclusive` 不进入人工评审。人工只批风险/策略，不再判断“效果是否更好”。

## 9.2 运行时改进提案：`anvil runtime`

```bash
anvil runtime matrix [--json]            # 兼容性矩阵 + 发布门禁
anvil runtime proposals [--status draft|open|triaged|accepted|implemented|verified|closed]
anvil runtime propose --type skill --component <key> --title "..." \
  --summary-file symptom.md --proposed-file change.md --evidence-file evidence.json \
  [--severity major]
anvil runtime evidence <RTP-id> --evidence-file evidence.json
anvil runtime show <RTP-id>
anvil runtime export <RTP-id>            # human
```

规则：

- `runtime matrix` 由 `runtime_canaries` 自动生成：runtime × CLI 版本 × OS/沙箱后端；
  `missing`（无记录）、`stale`（当前版本无记录）、`failed`（当前版本无成功）都会让
  `gate.ok=false`；不要手工维护兼容性数据，先运行沙箱自检刷新 canary。
- 组件类型：skill / mcp_server / runtime_yaml / feature_flag / tool_preset / model /
  environment / harness_part；禁止 eval/security/anvil-source/role-config。
- Agent 只能创建 draft、追加 evidence；`open→triaged→accepted→implemented→verified→closed`
  及 rejected/duplicate/wontfix/stale 只能由 human 流转。
- 提案 md 生成在 `data/runtime-proposals/<id>/proposal.md`；`export` 复制为 human 可执行文档，
  不会自动改运行时。
- 自动检测器 `runtime_proposal_detector` 默认关闭；开启后只创建 draft/追加证据。

## 9.3 执行沙箱与受控 PoC：`anvil sandbox` / `anvil poc`

```bash
anvil sandbox status [--json]
anvil sandbox self-check [--json]
anvil sandbox provision --consent          # Windows：兼容入口；wsl_direct 下 no-op

anvil poc template
anvil poc run --file job.json [--task T] [--finding F] [--wait] [--json]
anvil poc list [--task T] [--finding F] [--status ...]
anvil poc show <JOB>
anvil poc logs <JOB>
anvil poc artifacts <JOB>
anvil poc cancel <JOB>
```

规则：

- safe 作业（`network=none`、默认镜像/限额）可由绑定任务的 Agent 直接发起；放宽网络、
  资源、时长或使用非默认镜像会进入 `waiting_approval`，由 human 在收件箱批准/驳回。
- 作业在严格档沙箱执行：只读工作区快照、独立 scratch、资源/时限；失败不自动重试。
  产物只导出 spec `artifacts` 匹配的文件，并计算 sha256。
- Windows `wsl_direct` 使用 WSL2 直跑：`/mnt` 被隐藏，`/src`、`/job` 只读，
  UID 65534 运行；**不做网络隔离**，动态验证使用 WSL 宿主网络。PoC spec 可在
  `inputs` 中声明需要复制的相对路径；未声明时保留全量快照兼容。
- `anvil sandbox provision` 在 Windows 必须显式 `--consent`，但 `wsl_direct` 下是
  no-op：不安装 bubblewrap/工具链、不创建 `anvil-sbx`。
- `host-unsafe` 下严格档默认仍不执行；仅显式允许时才回退宿主直跑（审计+警示）。

## 9.4 引擎验收检查：`anvil check`

```bash
anvil check template [--kind test|command|file_assert] [--json]
anvil check run --file check.json [--task <id>] [--wait] [--json]
anvil check list [--task <id>] [--status ...] [--json]
anvil check show <JOB> [--json]
anvil check result <JOB> [--json]
anvil check logs <JOB> [--json]
anvil check artifacts <JOB> [--json]
anvil check cancel <JOB> [--json]
```

检查 spec（`anvil check template` 输出）：

```json
{
  "task_id": "T-...",
  "network": "none",
  "check": {
    "id": "c1",
    "kind": "test",
    "cmd": "pytest -q --junit-xml=/out/junit.xml",
    "junit": ["junit.xml"]
  }
}
```

规则：

- 检查种类：`test`、`command`、`file_assert`；`manual` 不执行，随切片 spec 交给
  decide 判定。`command` 必须声明断言失败 `exit_code`；`file_assert` 由引擎原生实现
  （`path` + `contains`）。
- 作业在 standard 档沙箱执行，默认 `network=none`；联网或非默认环境需要人工批准。
- 结果记录退出码、信号、超时、junit 摘要、收集到的测试数、环境哈希与运行 id。
  只有 `AssertionError` / `NotImplementedError` 算合法红；导入/收集错误、用法错误、
  超时、信号是 harness 错误。
- 失败作业的 `failure_reason`：`check_failed`（断言失败）、`check_signal`（信号终止）、
  `check_timeout`（超时）、`check_error`（harness/执行错误）。
- 绿跑必须守住红跑记录的基础环境哈希与测试数基线；收集数少于基线或新增 skip 判失败。
- Agent 只能对绑定任务创建/读取检查作业；任务队列配额已满时返回 HTTP 429。

## 9.5 检查台账：`anvil workflow ledger`

```bash
anvil workflow ledger <workflow-id> [--json]
```

只读输出该工作流的检查台账与指标：`N_total`、`N_qualified`、有效红占比、
harness 错误红占比、可机械化占比（按 test / command / file_assert / manual 分列）、
假通过输入、人工返工、human authority 片占比、replan 次数与弱化次数。
指标定义与阈值见本地术语表（`GLOSSARY.md`，不随仓库发布）与本地 ADR；`--json` 输出原始报告。

## 10. 其他命令

```bash
anvil init [--json]                                # 首启引导：发现运行时并确保 Cindy 存在
anvil self show | anvil whoami
anvil self reset-context --task <id> [--reason "..."]
anvil self edit-instruction --file instruction.md
anvil self propose --field <field> --file proposal.json

anvil memory append "<内容>" [--practice-task <id>] [--practice-run <id>] [--outcome "..."]
  [--tags a,b] [--kind personal_lesson] [--repo <repo>] [--durable] [--force] [--json]
anvil memory search "<关键词>" [--json]
anvil memory compact [--role <slug>] [--dry-run] [--json]   # human 压缩角色记忆

anvil job list [--kind <kind>] [--status <status>] [--task <id>] [--limit 50] [--json]
anvil job status <job-id> [--json]
anvil job wait <job-id> [--interval 0.5] [--timeout 300] [--json]
anvil job retry <job-id> [--json]                  # 仅 owner 或 human

anvil eval planning snapshot [--label baseline] [--json]
anvil eval planning run --fixtures <path> | --suite <suite-id> [--db <path>] [--json]
anvil eval planning metrics [--db <path>] [--json] # 只读本地 DB，不调真实模型

anvil lesson propose "..." [--tags a,b] [--repo shared] \
  [--title "一句话结论"] [--tldr "摘要"] \
  [--field use_when="何时适用"] [--field evidence="任务/run/证据"]
anvil lesson fill <lesson-id> [--title "..."] [--tldr "..."] \
  [--field use_when="..."] [--field observation="..."]
anvil lesson dry-run [--repo <name>] [--limit N] --json
anvil lesson consolidate [--repo <name>] [--limit N] --json          # 只读预览
anvil lesson consolidate --apply [--repo <name>] [--limit N] --json  # human-only enforce

# 一次性计划成功创建运行后移除，可在治理页查看触发审计。循环计划保留。
anvil reminder add --in 30m --prompt "检查构建结果"   # 或 --cron / --when
anvil reminder add --when <task-id> --prompt "任务完成后复盘"
anvil reminder list
anvil reminder remove <id>
anvil reminder fire-now <id>

anvil inbox check [--task <id>] [--cycle-id <cycle-id> | --task-wide] [--limit 30]
anvil inbox commit --up-to <max-message-id> [--task <id>] [--cycle-id <cycle-id> | --task-wide]

anvil lease list <task-id>
anvil lease reserve <path>... [--task <id>] [--ttl 600]
anvil lease release <path>... [--task <id>]

anvil template validate --file template.json
anvil template create --name "..." --file template.json [--description "..."]
anvil board validate --task <id> --tree-file wf.json [--kind workflow|role_suggestion|tasks]
anvil board draft --task <id> --goal "..." --tree-file wf.json --kind workflow
anvil board drafts [--task <id>]
anvil workflow approve <workflow-id> [--json]
anvil workflow bind-roles <workflow-id> --file binding.json
anvil workflow contract <workflow-id> [--json]
anvil workflow slices <workflow-id> [--json]
anvil workflow explain <workflow-id> [--json]     # dispatch-plan 同义
anvil workflow split-context <workflow-id> [--json]
anvil workflow split-plan <workflow-id> --file plan.json [--publish] [--json]
anvil workflow split-plans <workflow-id> [--json]

anvil subagent list --run <run-id> | --task <task-id> | --role <slug> \
  [--status running|completed|interrupted] [--limit 50] [--json]

anvil action prepare --kind task.cancel --task <id> --reason "..."
anvil action list
```

规则：

- `self reset-context` 只清当前 run 所属的 `(task, slice)` 上下文；同 task 其他切片
  的会话保留。角色级全量重置由 human 的 runtime reset 负责。
- `inbox check/commit` 默认取当前 run 的 slice，只返回本切片 + task-wide 消息；
  显式 `--cycle-id` 指定迭代，`--task-wide` 才拉整个任务。slice 与 task-wide 的
  cursor 相互独立。
- `task note --for-step` 写入 task-wide、system 作者的备注：不产生 mention、不唤醒，
  后续 slice/step 启动时会进入其未读/上下文；用于“本 step 不需要结果但未来步骤需要”的信息。
- `subagent list` 只读观测运行时子代理（状态 running/completed/interrupted 与
  result_summary）；Anvil 不创建、不终止、不唤醒子代理。
- 任务落板后系统自动创建 `when(task:<id>:done)` 知识收割提醒（归属 Cindy），
  任务完成时触发 Cindy 收割任务/主题/频道知识，只写 proposed；无需手工添加。
- `knowledge fill` 只允许该知识的归属角色或 human 调用；用于角色用自身上下文
  补全/精炼已有 role notes（标题 ≤80、TLDR ≤200、正文 ≤4000、单字段 ≤2000），
  来源任务存在且角色绑定时通过 mention/wake 排队，否则创建补全 run；角色 busy 时排队。
- `lesson propose` 按统一知识卡提交：`title` 必须提供且 ≤80 字（概括知识结论，
  不从正文自动生成）；`tldr` 可省略（自动从正文推导）。同时必须提供 `use_when`、
  `expected_effect`、`evidence`、`observation`、`lesson`、`applicability`、
  `counterexamples`；缺任一项返回 422（知识格式不合法）。
  `--field key=value` 可重复，其他结构化字段（如 `trigger_point`）会一并展示。
- `lesson fill <id>` 只允许该经验的收割角色（`source_role`）或 human 调用；
  按来源任务上下文补全字段，同时把过长标题/正文/字段改写为概括内容
  （title ≤80、tldr ≤200、正文 ≤4000、单字段 ≤2000 字）；提交时同样执行必须条款。
- `lesson dry-run` / `lesson consolidate`（不带 `--apply`）只读预览存量经验的
  合并/替换/自动批准（零写入）；`lesson consolidate --apply` 是 human-only 的
  一次性存量整合，强制 enforce 模式，有界切片、按 repo 轮转。先 dry-run 核对再执行。

## 10.1 离线 v4 → v5 迁移：`anvil migrate-1.8x`

```bash
anvil migrate-1.8x --from anvil-v4.db --to anvil-v5.db \
  [--dry-run] [--report report.json] [--quarantine quarantine.json] \
  [--reconcile | --no-reconcile] \
  [--import-native-sessions [--verify-native-sessions]]
```

- 只接受 v4（`schema.version<=4`）源库；目标必须是新的 v5 文件或本源库的中断
  恢复目标，源库只读不动；无效/异源目标 fail-closed 且不修改。
- 重跑幂等，可从中断处继续；歧义行进入 quarantine，不猜测地址；新目标在单事务
  内完成写入与对账，失败回滚并清理新建目标。
- `--json`/报告包含 `migration_state`（`applied`/`planned`/`reconcile_failed`）
  与对账中的 `target_schema_version`/`migration_state`。
- v5 目标库不能被 1.7x 打开；不要让两个版本指向同一个在线库。
- 默认执行行数/关系/逻辑摘要对账；`reconciliation.mismatches` 非空时非零退出。
- native session 默认不导入；导入活跃会话必须显式 `--verify-native-sessions`，
  且 token、环境变量等凭证永远不会复制。
- 回退边界、对账字段与 Windows 路径说明见
  [`docs/migration-v1.8x.md`](migration-v1.8x.md)。

## 10.2 存量卡死任务修复：`anvil migrate-stuck-tasks`

```bash
anvil migrate-stuck-tasks --db data/anvil.db [--json]           # dry-run（默认）
anvil migrate-stuck-tasks --db data/anvil.db \
  --apply --task-id T-123 [--task-id T-456]                     # 白名单执行
anvil migrate-stuck-tasks --db data/anvil.db \
  --apply --task-ids T-123,T-456
```

- 默认只读 dry-run：输出任务 id/标题/状态、最新 workflow 状态与终止原因、
  terminated workflow 上的遗留 `pending_human` 决策包、`review_rejected_at`
  及建议动作；不写任何状态或审计。
- `--apply` 必须显式给出白名单；执行前先写在线备份到 `<db目录>/backups/`，
  备份失败则拒绝执行。白名单中的任务仍会重新校验当前条件，
  不满足条件的任务保持原样。
- 修复动作：supersede 已终止 workflow 的遗留决策包；把最新 workflow 已终止且
  无其他 running workflow 的 `in_progress` 任务落 `closed`（可 `task reopen`）；
  仅在返工于驳回之后完成时清除 `review_rejected_at`（v1.87.7 起包括路由到物理切片
  的反馈 reply run 完成且无其他活跃返工 run，或既有 workflow/board 在驳回后完成）。
- 每个变更写 `migration.*` 审计（actor=system，含 before/after 与原因）；
  重跑幂等，不会重复审计或覆盖已修复状态。
- 该命令不会在启动或后台 tick 自动运行，必须由操作者显式执行。

## 10.3 只读执行不变量审计：`anvil invariants`

```bash
anvil invariants --db data/anvil.db [--json]
anvil invariants --db data/anvil.db --workflow-id W-123 --json
anvil invariants --db data/anvil.db --task-id T-123
```

- 以 SQLite `?mode=ro` 只读打开数据库，不初始化 schema、不写业务状态或审计。
- 审计项：同一 Slice 并发活跃 Attempt、失败闭包/悬空 pending、失败依赖下游
  越权派发、含 failed 成员的 Loop/Workflow 被聚合完成、WaitFacts 与
  HumanTodo 不一致（缺 todo、陈旧 todo、无 todo 的等待事实）。
- 输出包含 `violations[]`（`invariant` / `object_type` / `object_id` /
  `reason` / `workflow_id` / `task_id` / `evidence`）、`counts`、`audited`。
- 退出码：`0` 无违规；`3` 发现违规；`2` 参数错误或 schema 版本不匹配。
- 与 API `GET /api/v1/system/invariants`（human-only，支持
  `workflow_id`/`task_id` 过滤）同源，均为只读。

## 11. 常见错误与处理

| 错误 | 含义 | 下一步 |
|---|---|---|
| `No such command` / `No such option` | 命令或参数猜错 | 按 `hint:` 运行 `anvil <command> -h` |
| `task <action> 需要任务 id` | 缺 target | 传 `<id>` 或设置 `ANVIL_TASK_ID` |
| `step ... is pending, expected running` | 步骤未在运行态 | `anvil step show <wf>`；等待调度重派，不要 task claim |
| `stale_run` | 旧 run 的 token 已失效 | 等新 run 唤醒；不要用旧上下文重试 |
| `lease_expired` / `lease_fenced` | 步骤租约失效 | 等待自动恢复；先 `step show` 确认 |
| `step ... already expanded` | 切片计划已应用 | 查看现有切片，不要重复 plan |
| `slice_spec_required` | slice scope 步骤未提交结构化 spec（或 replan 后未重交） | 用 `--slice-spec-file` 重新提交；字段见 `anvil step submit -h` |
| `slice_spec_unlockable` | spec 无法锁定（如 command 未声明断言失败退出码） | 按错误指出的验收项补 `verification.exit_code`/`cmd` |
| `lock_scope_conflict` / `lock_violation` | execute 的 `scope_paths` 与锁定集合相交，或改动了锁定文件/签名 | 执行只填实现；范围调整走 `step replan` |
| `verdict_unknown` / `acceptance_unmet` | decide 通过时仍有 `unknown` 或 `unmet` 验收项 | 补证据或判定；确需改口径走 `step replan` |
| `plan_gate_blocked` | plan 评审包缺切片列表，或 Brief 覆盖/non-goals 校验未过（workflow 层出口准则、根级 deferred 与 human 知会已计入） | 修正 `plan_json` 后重新提交 plan |
| `409 brief coverage ...` | 已确认简报验收未被任何步骤/loop 阶段出口准则覆盖且未 deferred（草案创建/编辑/审批/模板套用） | 在 step/loop 阶段 `acceptance` 覆盖或草案根级 `deferred`+reason；模板套用可由 human `acknowledge_uncovered` 明确越过 |
| `replan_weakening_requires_human` | replan 删除/降级检查或改断言但无新红证据 | 由 human 批准（`--approve` 或 human 身份） |
| `replan_limit_escalated` | 同一片已 replan 过一次 | 第二次必须由 human 批准 |
| `429` 检查作业 | 任务检查作业队列配额已满 | 等现有作业结束/取消，或减少并发 |
| `409 clarification ... not confirmed` | 任务简报未确认或已过期 | 在任务简报卡确认/跳过，或重新澄清 |
| `409 ... clarification is in_progress/stale ... confirm or skip` | 活跃澄清期间 claim/submit/planner 被拒 | 先在任务简报卡确认或跳过简报，再重试；不要绕开规划 |
| `409 ... plan_first ... still todo` | `plan_first` 任务在 `todo` 且简报未确认/跳过 | 走 `/plan`/`/dispatch` 或确认/跳过简报；不要直接 claim |
| `409 ... clarification ... before planning` | planner 启动时澄清仍活跃 | 确认或跳过简报后重跑规划 |
| `409 issue board can only be enabled when creating the task` | 后启用问题板已移除 | 仅创建任务时传 `issue_board_enabled` / `--issue-board`；历史已启用任务无需迁移 |
| `409 ... feedback target ...` | 终审驳回指定了无效/冲突/歧义的物理 slice/step | 使用最新 workflow 的物理 slice id；loop 选具体 cycle slice |
| `409 ... final-review feedback is routed to workflow slice sessions` | 反馈路由活跃期间非 human `task submit` 被拒 | 等待反馈 run 完成回到最终评审；不要用 task submit 重交 |
| `409 workflow approval blocked by role suggestions` | 存在未解决的 `role_suggestion` | 先批准/驳回角色建议；`authorize` 还需 planner 完成创建/绑定 |
| `409` 其他 | 状态冲突 | 先 show/查询当前状态，再决定是否重试 |
| `403 this operation requires a human` | 人类专属操作 | 用 `mention --to human` 或 `action prepare` |
| `ConversionRequiredError` / `requires-1.8x-conversion` | 用户拿 v4/更早数据库启动 1.8x | 停止服务并备份，运行 `anvil migrate-1.8x --from <v4.db> --to <v5.db>`，切换 `ANVIL_SQLITE_PATH` 到新库 |

## 12. 最小自检

```bash
anvil --version             # 预期 anvil 1.89.1
anvil -h                    # 命令总览与规则
anvil task -h               # 任务动作与示例
anvil task clarify -h       # 规划前简报草稿
anvil step -h               # 工作流步骤顺序（含 replan）
anvil check -h              # 引擎验收检查
anvil workflow ledger -h    # 检查台账
anvil knowledge -h          # 知识动作
anvil role list             # 系统现有角色
anvil whoami                # 当前身份/任务/会话
```
