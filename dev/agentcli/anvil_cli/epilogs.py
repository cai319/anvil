"""User-facing help text and fixed action lists for the Anvil CLI."""
from __future__ import annotations

MAIN_EPILOG = """\b
常用流程:
  anvil task list                     查看任务
  anvil task show <id>                查看任务详情
  anvil task claim <id>               认领任务（工作流步骤不要 claim）
  anvil task comment <id> "进展"      同步进展（不唤醒）
  anvil task mention <id> --to r [--to r2] "…"  同切片复核/追问；可一次多收件人
  anvil task dispatch <id> --to r "…" 无关工作 → 来源 task 下的派遣子任务
  anvil inbox check --task <id>       拉取当前切片未读（--task-wide 看全任务）
  anvil step show <workflow-id>       查看工作流步骤
  anvil step submit <wf> <step> --summary "完成"
  anvil role list                     查看已有角色

问题板:
  anvil finding template                      生成 finding JSON 模板与枚举
  anvil finding add --file f.json --submit    reviewer 提交一条 finding
  anvil finding complete --summary "..."      完成问题板，进入 human 最终评审
  anvil task reviewers <id> --assignees r     Cindy/human 指定 reviewer

规则:
  · 工作流步骤用 anvil step，不要用 task claim/submit 代替。
  · 问题板 finding 只有 task reviewer 能写；human 在 Web 逐条确认高风险/阻断级 finding，
    低风险可批量确认/已阅。
  · 身份由 ANVIL_TOKEN / ANVIL_TASK_ID 环境变量决定；不要伪造角色。
  · 删除、审批、重置等人类操作需要 human token。
  · 退出码: 0 成功 / 1 通用失败 / 2 参数错误 / 3 状态冲突 / 4 无权限。
  · 面向 human 的消息（@human、submit 摘要、评审说明）要让非技术读者看懂：
    先写结论与需要人类做什么，给选项/推荐/下一步；交付件列性质、内容简介与绝对路径，
    没有交付件就写「本次无具体交付件」。
  · @human 默认仅通知；执行期先角色协商/本地重试，只有真实 gating 才加 --need-reply；
    正式 slice 决策用 --decision（L1，永不降级）；草案/审批就绪用 --park。
  · 每个命令都支持 -h / --help，例如 anvil task -h。
  · 文件参数用当前目录相对路径或绝对路径；Windows 临时目录用 %TEMP%，
    不要写死 /tmp（macOS/Linux 的 /tmp 在 Windows 不存在）。
"""

TASK_EPILOG = """\b
动作:
  list [--type T] [--tag T]             列出任务
  show <id>                             查看任务详情
  delegations <id>                      查看父任务下的委派工单与父 step 状态
  create --title "..." [--assignee r | --assignees a,b] [--issue-board]
         [--artifact-step S2] [--blocking-step S3] [--reason "…"]
                                        创建任务或委派工单（--parent/--parent-step）
  delegation-requests <id>              查看结构化委派请求（PM 发起，pending）
  delegation-request <id> --parent-step S3 --assignee r --artifact-step S2
         [--blocking-step S3] [--acceptance "a;b"] [--scope-paths p] [--ttl 3600]
         [--template artifact-sync] [--reason "…"]
                                        登记委派请求（不建 task，只唤醒父 step 角色）
  delegation-consume <request-id>       父 step 角色消费请求并创建委派
  artifact-sync <id> --parent-step S3 --assignee r --artifact-step S2
         [--blocking-step S3] [--scope-paths design/,evidence/] [--ttl 86400]
         [--reason "…"]                 父 step 角色直接创建标准 artifact-sync 委派
                                        （默认仅 design/evidence、sha256/commit 证据、
                                          不改 AC/源码、负责人不能自验收）
  assign <id> --assignees a,b           追加角色；已有 Roster 时自动提案 @human
  reviewers <id> --assignees a,b        指定问题板 reviewer（planner/onboarding/human）
  claim | unclaim <id>                  认领/释放（工作流步骤不要 claim）
  submit <id> "摘要"                    提交任务（不是工作流步骤）
  delegation-accept <id>                派发者验收委派工单（负责人已提交）
  delegation-accept-covered <id> [--reason "…"]
                                        派发者在负责人提交前按「已被覆盖」验收
                                        （子任务 done，父步骤继续）
  delegation-withdraw <id> [--reason "…"]
                                        派发者在负责人提交前撤回委派
                                        （子任务 closed，父步骤继续）
  delegation-reject <id> --feedback "…" 派发者打回委派工单
  comment <id> "正文"                   评论，不唤醒任何人
  note <id> --for-step <step> "正文"    系统备注：带入未来步骤上下文，不唤醒
  mention <id> --to <role> [--to <role> ...] "正文"
                                        @提及并唤醒；可重复 --to 一次发给多个收件人
                                        （一条消息 + 每人一条投递；不按逗号拆分）
                                        自动复用/切换切片上下文
          [--cycle-id C1] [--context-mode auto|reuse|switch|dispatch]
          [--need-reply]                仅真实 gating 的 L2 求助才标记需要人类回复
                                        执行期非 gating 求助走角色协商/本地重试/
                                        通知，不生成阻塞待办；进度与确认不要加；
                                        不加 = 仅通知（L4 不进收件箱）
          [--notify]                    显式标记仅通知（默认；不能与 --need-reply 同用）
          [--park]                      发送方 run 继续停住等待（草案/审批就绪用；
                                        不制造文字回复待办）
          [--decision]                  正式 L1 人工决策门禁（仅 slice run 执行角色；
                                        单独 --to human；永不降级；人类调用 400）
                                        可附 anvil-questions 块；无块=通用回复卡
          [--reply-to <decision-id>]    答复该 slice 的待决策（human）
          [--request-id <request-id>]   答复指定 @ 请求（提示里带的请求编号）：
                                        只结算该请求并回到请求方提问的上下文
  mention-edit <id> --mention-id <activity-id> "新正文"
                                        编辑自己仍 live 的 @human 提及（保留原活动 id；
                                        仅作者，人类已回应/已撤回/任务终态时拒绝）
  mention-withdraw <id> --mention-id <activity-id>
                                        撤回自己仍 live 的 @human 提及；相关待办消失
                                        （仅作者，时间窗同 mention-edit）
  clarify <id> --file <brief.json>      更新规划前澄清简报草稿（不确认、不跳过）
  clarify <id> --resolve <qid> --folded-into <field>
                                        按问题 id 收束已答复问题（folded_into 必填；
                                        指向简报内容字段；blocking 需 human 回答/编辑依据）
  dispatch <id> --to <role> "正文"      创建来源 task 下的派遣子任务（不阻塞，submit 即 done）
          [--cycle-id C1] [--context-mode dispatch] [--acceptance "a;b"]
  archive | unarchive <id>              归档/取消归档（human）
  knowledge-list <id>                   任务共享知识
  knowledge-write <id> --title --tldr --kind   写任务知识（知识收割者仅 proposed）
  knowledge-delete <id> --id <kid>      删除任务知识（human）
  deliverable add <id> --title --path|--url [--kind] [--description] [--finding <fid>]
                                        显式登记最终交付件（页面可见、human 可打开）
  deliverable list <id>                 列出自动聚合 + 显式登记交付件
  deliverable update <id> --id <did> [--title/--description/--path/--url/--kind]
          [--finding <fid> | --no-finding]
                                        修正显式交付件 / 关联或解除 finding
  deliverable remove <id> --id <did>    删除显式交付件（自动聚合条目只读）

示例:
  anvil task create "修复登录超时" --assignee developer --workspace W-1
  anvil task create "安全审计" --issue-board --assignees auditor
  anvil task create "构造 PoC" --parent $ANVIL_TASK_ID --parent-step S3 \\
    --assignee vuln-verifier --acceptance "PoC 可复现" --scope-paths poc/ \\
    --due-at 2026-12-01T18:00:00+08:00
  anvil task delegation-request $ANVIL_TASK_ID --parent-step S3 \\
    --assignee developer --artifact-step S2 --blocking-step S3 \\
    --reason "S2 approved 但共享分支仍是旧版" --ttl 3600
  anvil task delegation-consume <request-id>       # 父 step 角色一条命令创建委派
  anvil task artifact-sync $ANVIL_TASK_ID --parent-step S3 \\
    --assignee developer --artifact-step S2 \\
    --reason "S2 产物需同步到共享分支" --ttl 86400  # 父 step 角色直接创建标准模板委派
  anvil task delegation-request $ANVIL_TASK_ID --parent-step S3 \\
    --assignee developer --artifact-step S2 --template artifact-sync
    # PM 结构化请求引用同一模板；父 step 角色 delegation-consume 后落同样字段
  anvil task delegation-accept <子任务ID>
  anvil task delegation-accept-covered <子任务ID> --reason "成果已由其他委派覆盖"
  anvil task delegation-withdraw <子任务ID> --reason "输出不再需要"
  anvil task delegation-reject <子任务ID> --feedback "缺少命令输出"
  anvil task reviewers $ANVIL_TASK_ID --assignees auditor
  anvil task comment $ANVIL_TASK_ID "已完成接口联调"
  anvil task mention $ANVIL_TASK_ID --to tester "请复跑回归"        # 同切片复核：复用上下文
  anvil task mention $ANVIL_TASK_ID --to tester --to developer "请会签"  # 一次发给多个收件人
  anvil task mention $ANVIL_TASK_ID --to developer --cycle-id C1 "A 模块异常，请复核"
  anvil task mention $ANVIL_TASK_ID --to human --decision "请确认方案"  # L1 slice 人工决策（不可降级）
  anvil task mention $ANVIL_TASK_ID --to human --park "草案已就绪，请在草案卡片审批"  # 仅告知并停住
  anvil task mention $ANVIL_TASK_ID --to developer --reply-to <decision-id> "同意方案"
    # 答复 slice 级人工决策；不带 --reply-to 时仅在唯一 pending 时自动匹配
  anvil task mention $ANVIL_TASK_ID --to pm --request-id <request-id> "接口确认"
    # 答复一条 @ 请求：只结算该请求并回到请求方提问时的上下文
  anvil task clarify $ANVIL_TASK_ID --file brief.json           # 规划前澄清：更新简报草稿
  anvil task clarify $ANVIL_TASK_ID --resolve q1 --folded-into acceptance
    # 收束已答复问题：写入落点后标记 resolved
  anvil task dispatch $ANVIL_TASK_ID --to developer --cycle-id C1 \\
    -m "修复另一个领域的缓存问题" --acceptance "问题复现;修复完成"
  anvil task deliverable add $ANVIL_TASK_ID --title "项目源码" --kind artifact \\
    --path web-gomoku/src --description "17 个源文件；入口 index.html；清单见 DELIVERABLES-REGISTER.md"
  anvil task deliverable add $ANVIL_TASK_ID --title "最终报告" \\
    --description "结论与风险" --path docs/report.md
  anvil task deliverable add $ANVIL_TASK_ID --title "外部文档" \\
    --url https://example.com/doc --kind url
  anvil task deliverable add $ANVIL_TASK_ID --title "PoC 脚本" \\
    --path poc/repro.py --finding <finding-id>   # 挂到问题板 finding
  anvil task deliverable update $ANVIL_TASK_ID --id <did> --no-finding  # 解除关联

提示: 交付件按属性/类别登记（项目源码/设计文档/问题清单/测试/产物/证据），不要逐文件。
提示: 工作流任务先看 `anvil step show <workflow-id>`；步骤操作不要用 task claim/submit。
提示: 系统备注用 anvil task note；@角色用 anvil task mention。
提示: 委派只用于父 step 内拆工；派遣只用于弱相关、不阻塞来源 workflow 的独立任务。
任务已有 assignees 时，assign 只追加新角色，并先自动提交提案 @human；批准后重试即可。
@human / submit 摘要要面向非技术读者：先写结论与需要人类做什么，给选项/推荐/下一步；
涉及交付件时列性质、内容简介与绝对路径，没有交付件就写「本次无具体交付件」。
上下文规则:
  · 同 task 同 slice 的复核/追问用 mention，复用当前上下文，不要 dispatch。
  · 同 task 已知 slice 的反馈会自动切回该 slice 上下文。
  · 与当前切片弱相关、需要新上下文时用 dispatch；它是来源 task 下的派遣子任务，
    共享 workspace、不阻塞 workflow，submit 即 done。
  · 现有 `POST /tasks/{id}/dispatch`/“启动”仍是 human 的规划入口，不是派遣。
"""

STEP_EPILOG = """\b
典型顺序:
  anvil step show <workflow-id>                 查看步骤状态
  anvil step plan <wf> <plan-step> --file plan.json
  anvil step submit <wf> <step> --summary "完成"
  anvil step decide <wf> <decision-step> --approve --feedback "通过"
  anvil step escalate <wf> <decision-step> --reason "证据不足"
  anvil step replan <wf> <slice-step> --reason "验收口径需要调整"

规则:
  · 只对 running 步骤操作；409 时先用 step show 确认状态，不要反复重试。
  · plan_slices 用 step plan；decision 用 step decide；普通步骤用 step submit。
  · 修改切片验收只能显式 replan；删除/降级检查或改断言需人工批准，每片最多 1 次。
  · 工作流步骤不要 task claim / task submit，也不要在切片里指定角色。
  · 评审/挑战/澄清用 `anvil task mention`；切片外、不影响本步骤完成且需新上下文的工作用
    `anvil task dispatch`；只有验收依赖另一角色独立交付物（如独立 PoC/复现）且 workflow
    未排定时，才用 `anvil task create --parent ... --parent-step ...` 建委派，并在提交前验收。
  · 同一角色不能被委派自己的当前 step（会自锁）；跨角色才会建委派。
  · `anvil inbox check` 默认只看当前切片；要拉全任务需显式 `--task-wide`。
  · submit 摘要、@human 与评审说明要让非技术读者看懂：先写结论与需要人类做什么，
    给选项/推荐/下一步；交付件列性质、内容简介与绝对路径。
"""

KNOWLEDGE_ACTIONS = (
    "search", "show", "index", "list", "reindex", "fill",
    "repo-list", "repo-show", "repo-suggest", "repo-create", "repo-cards",
    "card-create", "card-template", "card-validate", "card-approve", "card-reject",
    "quality", "clean", "feedback", "review", "explain",
)

KNOWLEDGE_EPILOG = """\b
动作:
  search "关键词" --task ID             检索自己的角色/任务知识
  show --id <note-id>                   查看一条笔记/知识
  index | list                          角色知识计数与最近笔记
  reindex --dry-run                     文件变更后重建索引
  fill --id <note-id> --title "..." --tldr "..." \
       --content-file body.md --field use_when="..."   补全/精炼角色知识
  repo-list                             知识仓库列表
  repo-show --repo <name>               仓库详情
  repo-suggest "任务标题"               推荐知识仓库
  repo-create <name> --fields '{...}'   创建主题知识仓库
  repo-cards --repo <name>              主题下的知识卡（--kind 过滤状态）
  card-create <repo> --file card.json   创建主题知识卡
  card-template --kind convention       知识卡模板
  card-validate --file card.json        校验知识卡
  quality [--repo <name>]               知识质量概览
  clean --id <card-id> [--apply]        LLM 清洗单卡（默认 dry-run）
  clean --repo <name> [--kind proposed] 批量清洗（默认 dry-run）
  feedback --id <card-id> --signal ...  记录知识反馈
  review [--repo <name>]                查看到期/低反馈/legacy 卡片
  review --id <id> --review-action ...  复核单卡（keep/deprecate/refresh）
  card-approve | card-reject --id <id>  human 审批/驳回主题卡
  explain --task <id>                   解释本任务注入了哪些知识

示例:
  anvil knowledge search "登录 超时" --task $ANVIL_TASK_ID --limit 5
  anvil knowledge quality --repo openssl
  anvil knowledge clean --id K-1 --apply
  anvil knowledge feedback --id K-1 --signal helpful
  anvil knowledge review --repo openssl
"""

NOTE_EPILOG = """\b
示例:
  anvil note write notes/login-timeout.md --content-file note-content.md \\
    --kind module_knowledge --scope role --tags auth,timeout
  anvil note write notes/task.md --content-file note-content.md --scope task \\
    --task $ANVIL_TASK_ID --practice-task $ANVIL_TASK_ID --practice-run $ANVIL_RUN_ID

规则:
  · 文件是真相层；写入会同步文件与索引。
  · 角色知识必须有成功实践与提炼证据；无证据只能写 draft。
  · 不要直接导入其他角色的 notes；参考可以，写入自己的知识库必须经过实践。
"""

SELF_EPILOG = """\b
动作:
  show | whoami                       当前身份、任务与会话
  edit-instruction --file <path>      修改自己的指令（human 审批）
  propose --field <f> --file <path>   提交角色演化提案
  reset-context --task <id>           清空当前运行上下文（只清当前切片/task 级槽）

规则:
  · 身份来自 ANVIL_TOKEN / ANVIL_AGENT_SLUG；不要伪造角色。
  · 切片上下文相互隔离；reset-context 不会清同 task 的其他 slice。
  · 上下文接近上限或切换任务/切片时先 reset-context，避免旧上下文污染。
"""

REMINDER_EPILOG = """\b
示例:
  anvil reminder add --in 30m --prompt "检查构建结果"
  anvil reminder add --cron "0 9 * * *" --prompt "每日站会"
  anvil reminder add --when <task-id> --prompt "任务完成后复盘"
  anvil reminder list
  anvil reminder remove <id>
  anvil reminder fire-now <id>

规则: 定时提醒 run 没有任务（task=None），不要 claim/submit；按提示维护知识库后退出。
系统会在 Cindy 规划、human 落板 workflow 后自动创建 when(task done) 知识收割提醒，
无需手工添加；--when 用于额外提醒。
"""

LESSON_EPILOG = """\b
示例:
  anvil lesson propose "正文：观察、证据、结论与执行方式" \\
      --task $ANVIL_TASK_ID \\
      --title "一句话结论" --tldr "摘要" --tags review,evidence \\
      --field use_when="任务涉及 X509 时" \\
      --field expected_effect="避免环境差异误判，减少返工" \\
      --field evidence="任务/run/文件/评审记录" \\
      --field observation="观察到的事实" --field lesson="提炼出的结论" \\
      --field applicability="适用任务/仓库/条件" --field counterexamples="反例/不适用"
  anvil lesson fill <lesson-id> --title "补全后的标题" --tldr "摘要" \\
      --field use_when="..." --field expected_effect="..." --field evidence="..." \\
      --field observation="..." --field lesson="..." --field applicability="..." \\
      --field counterexamples="..."
  anvil lesson dry-run [--repo <name>] [--limit N] --json
      只读预览存量经验的合并/替换/自动批准（零写入）；审阅后再启用 enforce。
  anvil lesson consolidate [--repo <name>] [--limit N] --json
      与 dry-run 相同：默认只读预览。
  anvil lesson consolidate --apply [--repo <name>] [--limit N] --json
      显式执行一次存量整合（enforce，human-only）；先 dry-run 核对，再分批执行。
  anvil lesson review --cluster <repo:L1,L2> --verdict merge --json
      人类例外裁决：merge 合并该簇并关闭例外卡；keep-separate 保留提交、关闭例外卡。

规则: 共享经验进入 human 审批队列；任务结论留在 task snapshot，不要写这里。
归属优先级：--repo 显式值（含 shared）> 来源任务 repo > shared。
--task 缺省取 $ANVIL_TASK_ID，并作为 source_task 传给后端用于解析来源任务 repo。
title 必须由提交者概括（≤80 字），不要用正文首行代替；详细内容放正文/字段。
知识提交前的必须条款：title/tldr/正文 + use_when/expected_effect/evidence +
observation/lesson/applicability/counterexamples 必须完整；缺项返回 422。
fill 只允许收割角色（source_role）或 human 调用，用于角色用来源任务上下文补全字段。
"""

WORKSPACE_EPILOG = """\b
示例:
  anvil workspace list
  anvil workspace create main --repo gomoku
  anvil workspace knowledge list <workspace-id>
  anvil workspace knowledge propose <id> --title "..." --tldr "..." --kind convention
  anvil workspace knowledge approve <id> <knowledge-id>    # human

规则: 频道是任务归属 + 知识作用域，不是聊天室；任务通过 `task create --workspace` 绑定。
"""

ROLE_EPILOG = """\b
示例:
  anvil role list --json
  anvil role list | python3 -c "import sys,json; print([r['slug'] for r in json.load(sys.stdin)])"
  anvil role propose --task $ANVIL_TASK_ID --file roles.json
  anvil role expand --brief "需要一个安全评审角色" --slug security-auditor --task $ANVIL_TASK_ID

规则:
  · role propose 先提交提案 @human；批准后再 role expand 创建、task assign 加入任务。
  · role expand 只能创建 human 已批准提案中的 slug；多角色提案用 --slug 指定。
  · role expand 继承你的 runtime/permission_mode，新角色为普通 member。
  · 每日扩展配额有限；创建后会在关联任务 @human。
"""

INBOX_EPILOG = """\b
示例:
  anvil inbox check --task $ANVIL_TASK_ID
  anvil inbox commit --task $ANVIL_TASK_ID --up-to 128
  anvil inbox check --task $ANVIL_TASK_ID --cycle-id C1
  anvil inbox check --task $ANVIL_TASK_ID --task-wide

规则:
  · 默认按当前 run 的 slice 过滤：本切片 + task-wide 消息，不串其他切片。
  · --cycle-id 显式指定迭代；--task-wide 显式拉取整个任务（会看到其他切片原文）。
  · check 只读不推进 cursor；commit 只推进对应 slice/task-wide 的 cursor。
  · slice 与 task-wide 的 cursor 相互独立。
"""

REVISE_EPILOG = """\b
示例:
  anvil workflow revise WF-1 --file revision.json --preview
  anvil workflow revise WF-1 --file revision.json

revision.json 只描述变更 intent（add_slices/remove_slices/update_slices/
patch_steps）；后端会重新计算影响。安全修订进入收件箱等 human 批准，
requires_restart 时请改交完整 workflow 草案，由 human 决定是否重启。
"""

FINDING_EPILOG = """\b
问题板流程（仅 task_reviewers 写入；human 做真实性确认与最终评审）:
  1. anvil finding template > finding.json     生成模板并补全所有必填字段
  2. anvil finding add --file finding.json --submit
  3. anvil finding list                        检查是否还有 draft/missing 字段
  4. 等整个 workflow（所有切片/步骤）完成后：
     anvil finding complete --summary "未发现安全问题；已覆盖 X/Y/Z"
  5. human 在 Web「问题板」页签确认高风险/阻断级 finding（低风险可批量确认），
     问题板就绪且阻断级 finding 已决后最终评审通过

示例:
  anvil finding add --file finding.json --task $ANVIL_TASK_ID --submit
  anvil finding update F-123 --file finding.json --task $ANVIL_TASK_ID
  anvil finding complete --task $ANVIL_TASK_ID --summary "2 条已提交，PoC 见附件"

规则:
  · 只有 task reviewer 能写；human 不能代填，使用页面做真实性确认。
  · PoC 可豁免，但 poc_status=not_verified/not_applicable 时必须在 poc 写明原因。
  · 所有字段提交时必填；缺字段返回 422 与 missing_fields。
  · 工作流步骤 run 只记录本步骤 findings，不要执行 finding complete；
    等整个 workflow（所有切片/步骤）完成后系统会唤醒问题板收口 run。
  · workflow 仍在 running 时 complete 返回 409（仅当只剩终止 accepts_task 验收步骤
    且功能开启时可提前完成）；后续切片写入已提前完成的问题板会自动重开。
  · 空问题板且无绑定 reviewer 时终审自动放行，无需显式 complete；无 reviewer 的非空
    问题板在全部 finding 已决后可由 human 在页面安全结单。
  · 最终评审只被未决阻断级（gating）finding 阻断；low/info 不阻断但仍在最终汇总展示。
"""
