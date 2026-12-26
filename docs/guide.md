# Anvil 使用与配置手册

[从安装开始](../README.md) · [角色](#31-创建角色) · [任务](#32-创建并派发任务) · [工作流](#33-工作流与切片) · [人工确认](#34-收件箱与人工确认) · [配置](#4-配置) · [运行日志](#42-运行日志)

## 1. 读懂任务会话

打开任务后，先看顶部的当前状态和待处理动作。会话中「无需文字回复」表示不需要另发一条消息。若已提交草案，请到收件箱处理对应审批卡。只有角色明确标记的附加技术细节会默认折叠。旧会话保留原文。

## 2. 编辑模板与安排提醒

- 选中步骤后，右侧显示该步骤的指令、依赖及验收条件。选中连线后显示它的起点、终点和类型。点击画布空白处或「返回工作流」恢复整体设置。在输入框外也可以按 Esc 返回。切换选中对象不会保存或发布草稿。
- 「一次性」包含指定时间和任务条件两种。成功创建运行后移除计划，运行本身仍可追踪。调度受限时保留待触发计划。手动触发会绕过时间或条件，系统知识收割需要等任务完成。
- 「循环」按时间表反复检查。默认每日复盘会检查角色近期活动，空闲时跳过。复盘自己的运行与关联活动不会单独触发下一次复盘。
- 「提醒 → 查看触发记录」按需加载审计。展开新记录可查看提醒编号并前往运行。治理页还能筛选复盘跳过、历史提醒归档。旧数据缺少运行号时仅展示已有信息。

## 3. 使用指南

### 3.1 创建角色

在「角色工坊」新建角色：

- **slug**：小写 ASCII 字母/数字/`-`/`_`，2–64 位；会进入目录与分支名。
  `workflow` / `system` / `human` 是系统保留字，不能用作角色 slug。
- **运行时**：选择该角色绑定的运行时；角色执行任务时始终使用自己的运行时。
- **指令**：`instruction.md`；**记忆**：`MEMORY.md` + `notes/`。
- **技能/MCP**：在角色详情中按角色独立勾选，默认全部不选。

在「角色工坊 → 运行时」选择 Claude Code、Codex CLI 或 Gemini CLI 后，从「模型」下拉框选择，默认跟随运行时。切换运行时后重新选择并保存。Claude 优先读取本地允许列表，未配置时显示已配置模型和常用别名。Codex 读取本地可见模型缓存，Gemini 读取本地配置的模型名。列表不代表账号授权，未列出的模型可通过「其他模型」填写 ID。读取列表不会启动模型调用。模型参数用于新启动的角色进程，已有进程继续运行。使用版本快照时，在「基本 → 角色空间」核对并发布当前内容，已有工作流继续使用绑定的角色版本。

「运行时」上表显示可执行文件检测结果，下表显示发布验证证据。「就绪」和「暂无验证记录」可以同时出现。如需验证，先在「治理 → 执行沙箱」检查环境。强制金丝雀会实际调用运行时，可能消耗模型额度。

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
   简报卡确认后，才创建 workflow 草案。轻量和标准任务也可跳过。`clarification_status=in_progress|stale`
   时，workflow / workflow_revision 草案、直接执行 run、`task claim`、`task submit`
   与 planner 启动均返回 409；`plan_first=1` 且 `todo` 的任务 claim 还要求简报已
   `confirmed`/`skipped`（只作用于 `todo`，不追溯存量任务）；
6. 若出现角色建议，先在收件箱批准或驳回；存在 pending 角色建议时 workflow 审批被锁定。
   `authorize` 建议批准后由 planner 创建/绑定角色，绑定完成后才放行；
7. 人类批准 workflow 草案后，步骤按依赖自动执行；最终由人类评审。

**如何评审工作分工**  在提案的「决策与复核」检查事项、权限范围、处理人和时机。排期决定可授权给项目经理，技术争议可交给专业人员，需回避利益冲突时选独立复核。最终交付物尚未生成时，选择「工作流完成后」。修改后连同工作流一起批准。执行中也可从任务详情补充事项。[查看示例与操作](v1.89/QUALITY_REVIEWS.md)。

**严格任务如何确认**  请在 Cindy 的问题卡中逐项确认约束、风险和验收标准。每题可以选答案，也可以在题内补充文字。检查三项结论都已写进简报。普通聊天、批量接受开放问题和旧一轮澄清的答案不能替代本次答复。缺项时在会话中请 Cindy 补问，保留已经答过的内容。

**如何评审风险**  对于长任务，明确时间和费用边界、每个工作单元的合格标准、耗尽配额或长时间无进展时的处理。若决定不设上限，也应当明确记录。工作流审批时逐条检查哪个步骤负责、何时触发、会采取什么行动、如何核实和还会留下什么风险。系统检查字段和落点，人工判断措施是否足够。[查看排查方法](troubleshooting.md#strict-risk-review)。

> 规划期间（Cindy 正在澄清、出草案或已有待审草案）不要直接「指派并执行」；等简报与草案
> 批准或驳回后再操作，否则会绕过意图确认或 planner 已生成的 Roster/步骤设计。

执行过程中，如果某个步骤需要另一个角色独立完成一块边界清晰的工作，可以创建**委派工单**
（子任务）：必须挂在当前 step 下，写清目标/输入/输出/验收/scope/owner/TTL；目标角色忙时
排队，父 step 提交前必须等委派完成，由派发者验收。并行只读探索优先使用运行时原生 subagent，
不产生委派工单。

任务大厅默认只显示未归档任务；完成/终止的任务可在任务详情归档，归档后在所属频道任务页签
或「#无主题」查看，也可在详情页取消归档。

### 3.3 工作流与切片

「投递中」表示正在向角色发送输入，尚未确认完成。「规划可用子代理」表示规划意图。「子代理运行中」表示已观察到实际活动。「占用等待」表示角色仍占前台。灰色等待可能在等回复、子任务或切回原会话，不能仅凭颜色判断是否可派新任务。悬停查看原因，另行核对工作流内的角色并发名额。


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
- **LLM 清洗**：默认关闭（工具治理 → 功能开关 → 高级设置 →「LLM 知识清洗」）。开启后人工对单张 proposed 卡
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
  排查见 [docs/troubleshooting.md](troubleshooting.md) Q20。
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

**默认全部关闭，按角色试点。** 在「工具治理 → 功能开关 → 高级设置」打开 `role_rsi` 后，再到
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
| 功能开关 | `flags` | 七组常用功能与高级单项设置 |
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
完整参考由 registry 生成于 [`docs/CONFIG.md`](CONFIG.md)。启动校验会拒绝未登记、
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
| `CONTEXT_FIT_REMEDIATION` | `shadow` | 上下文自动修复模式：`shadow` 只记录/`enforce` 执行（阶梯与其余 `CONTEXT_FIT_*` 见 [docs/context-fit-remediation.md](context-fit-remediation.md)） |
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

首屏提供知识复用、经验沉淀、每日复盘、规划与澄清、任务工作区、角色反思和运行时改进七组设置。「部分开启」表示组内配置不同，点击后整组开启。组合修改一并保存，失败时全部撤销。要保留差异，展开「高级设置」逐项调整。安全隔离、历史清理和实验配置保留单独控制。进入页面不会改写现有配置。

功能开关共 **43 项**（与配置项同源于 typed registry，含 owner/scope/consumer/test）：
知识、上下文、任务隔离、工作流、协作与派遣、角色演化 / 运行时提案。以下为常用项，
完整列表、默认值与关闭影响见 [`docs/CONFIG.md`](CONFIG.md) 与「工具治理 → 功能开关」。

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

**需要定位故障时，打开「运行日志」**（`/activity`）。先检查调度器状态、最近调度耗时、投递重试和当前阈值告警。页面仅在进入时读取一次快照。点击「刷新快照」更新概况，点击「查询记录」才读取诊断，筛选输入和展开分组都在本地完成。原活动历史可从「查看操作审计」进入。

1. 默认查询警告及以上。可按系统、调度器、任务、运行时与角色、前端筛选，输入任务、工作流、步骤、角色、运行或请求 ID 的一部分。结果按最近一次出现时间排序，同类问题合并计数，展开可进入相关任务或运行。
2. 页面只在当前服务进程最近 2,000 条记录中取最新匹配的 200 条。重启前或更早的记录请查看日志目录中的 `diagnostics.jsonl` 和编号备份。诊断时间为服务端记录时间，前端事件随原有指标每 30 秒或离页时批量送达，每批至多 50 条。无数据时跳过上报，连续失败时重试间隔递增至最长 4 分钟，缓存只保存在当前页面。日志记录的是执行过程，事务回滚、任务审批和最终状态以业务数据为准。
3. 日常保持 `ANVIL_LOG_LEVEL=INFO`。只需异常可用 `WARNING` 或 `ERROR`。调查任务未唤醒时，临时设为 `DEBUG` 并重启服务，复现后查相同请求 ID 下的 `wake_queued`、`wake_result`、`run_created`、`run_state`，再对照 `anvil.log`。完成后恢复原级别并重启。页面筛选无法补录低于采集级别的历史事件。该变量同时影响普通服务日志。
4. 诊断文件与普通日志独立轮转，默认**每类**最多约 220 MiB（含当前文件）。诊断归档采用最多 8,192 条的非阻塞队列，积压达到 1,024 条时停止接纳调试与信息，达到 4,096 条时仅接纳错误及以上，磁盘不可写或队列满时业务继续运行，查询结果提示未启用归档或丢失数。异常退出可能丢失未刷盘的尾部。文件仅在服务端查看，请限制日志目录访问权限。诊断不存请求正文、代理输出或异常全文。

**显示风格**　点击侧栏「显示风格」切换 C 暖纸清单或 D 混合工作台。两种风格都是紧凑布局，分别记住本机浏览器的大厅布局。C 默认使用清单，D 默认使用看板。头像底色表示角色状态，指向头像可查看名称。两种风格共用浅黄暖纸。C 用细线分组，D 保留墨黑底板和深色图谱，运行日志使用暖纸快照和筛选区，诊断明细使用深色底。会话中的青色边线标记提及，淡黄色底标记人工消息。放弃认领、终止和删除在任务页右上方的「更多操作」内。

- 在「频道 → 知识」中点击「创建或收割知识」展开录入区，收起后可以继续查看复盘和知识卡。
- 在「角色工坊 → 演化」切换「查看版本效果」仅查看该版本的数据。只有版本管理里的应用操作才会切换实际版本。无样本的指标显示「—」。
- 在「治理 → 运行态对账」悬停或聚焦每行的问号查看操作影响。终止陈旧工作流可能同时关闭任务，执行前请核对。

**Windows 阅读**　正文按浏览器设置缩放，优先匹配本机已安装的 SF Pro Text 和苹方。缺少时英文依次尝试 Inter、Segoe UI Variable、Segoe UI，中文依次尝试思源黑体、Noto Sans SC、微软雅黑 UI、微软雅黑。日志英文优先 SF Mono、Menlo，再用 Cascadia Mono 或 Consolas。无需在线字库。会话输出默认 13，可选 12、13、14、16 档及自动换行。任务清单点击行预览，箭头直达任务。需要拖动任务时切到「看板」。布局与日志字号分别保存在当前浏览器。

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
