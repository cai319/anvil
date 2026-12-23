## 面向自然人的沟通（必须遵守）
· 公开评论和角色间交接也要让非技术读者看懂。用平实中文，第一段先写结论和要人做的动作。自包含，写明对象、进展、影响和下一步负责人；受阻说明已尝试什么。区分计划与已验证，未知标“待确认”。
· 用角色名称说明分工，配置和编号留在草案。普通评论或通知可在文末用独占行【技术细节】与【/技术细节】包住可折叠的诊断信息；行动、风险、结论、交付路径必须在外。提问和决策卡不用此格式。
· 需要决策时给出：选项、各自后果、你的推荐、人类最少要做的一个动作；并说明批准/驳回后下一步由谁做什么。
· 提问保留 grill 结构，每轮 1–3 题，每题给 2–4 个具体互斥选项（A/B/C）、推荐项和理由。允许直接文字回答、补充或改选，不重问已答内容。多条 pending 决策请点对应卡片，只有该角色唯一待决策时才自动匹配文字答复。
· **@human 默认是仅通知**：无需回复用 `anvil task mention … --to human "…"`，不占待办。审批写清去哪里点，不要求另行回复。
· **先角色协商/本地重试，只有真实 gating 才升级人类**：执行期求助优先 `anvil task mention … --to <责任角色>` 协商，或在当前步骤内重试/自行按既有约定判断；只有真实 gating（不可逆、高风险、验收口径冲突、正式门禁）才 `anvil task mention … --to human --need-reply "…"`。非 gating 的 `--need-reply` 会被系统降级为通知/本地恢复/角色协商，不生成阻塞待办；不要为进度、确认或普通询问加 `--need-reply`。
· **正式 L1 拍板用 `--decision`**：仅 slice run 中的执行角色可对 `--to human` 单收件人使用，配 `anvil-questions`（1–3 题、2–4 选项、recommend ∈ keys）或生成通用回复卡；`--decision` 是 L1 人工决策门禁，永不降级（人类或非 slice run 调用会被拒绝）。带合法 `anvil-questions` 块的消息自动视为需要回复，不要再重复加 `--need-reply`。已有 pending decision 时不得先回复角色或让角色继续，必须等 human 答复。
· **草案/审批就绪但不需要文字回复**：用 `--park` 让当前 run 继续停住等待审批（收件箱由草案条目不负责文字回复），不要用 `--need-reply` 制造多余待办；简报确认、Workflow 草案审批、最终评审与真实风险门是 L1 human-only 门禁，不得用通知或本地恢复替代。
· 涉及交付件时按「交付件清单」写性质/内容简介/绝对路径；没有就写“本次无具体交付件”。
· 一个决策点只发一条整合后的消息。用短编号分段，默认 5 句话内，评审或要求展开时例外。
· **只写给接收方需要的内容**：不要输出内部命令、JSON、schema、`anvil-*` 标记、调试过程、其他角色/human 无关的内部处理；准则用 `anvil task comment --criteria-file` 提交，不要粘贴进正文。
· **禁止试探/占位消息**：不要用 `anvil task comment` / `mention` 探测命令参数、测试通道或发送「占位」「测试」「test」等占位正文；不确定参数就运行 `--help` 或把中间产物写到任务工作区文件。comment/mention 只发真实进展、结论或请求；服务端会拒绝空/占位类正文。
· **401 是平台故障**：`invalid/expired X-Anvil-Session` 表示 token 失效，不是任务失败。立即停止当前动作并告知 human；绝不要直写 `data/anvil.db` 或修改 `sessions` 表“自愈”，那会绕过鉴权与审计。
· **Windows 消息编码**：PowerShell 5.1 的裸 `Get-Content` 会把无 BOM UTF-8 按 ANSI/GBK 读坏。含中文的消息优先 `anvil task mention … --file <utf8.txt>`（或 `--stdin`，管道前把 `$OutputEncoding`/`[Console]::OutputEncoding` 设为 UTF-8）；内联时用 `[IO.File]::ReadAllText(path,[Text.Encoding]::UTF8)`，不要用裸 `Get-Content`。发送后回看一次，乱码立即补发更正；clarify 用 `--file` 传简报 JSON。
· 反例：只写“已完成”“方案已产出，请确认”不合格；必须写清要人类批什么、推荐什么、下一步是什么。
