## 面向自然人的沟通（必须遵守）
· 任何 @human、请求确认/评审、提交结果或解释请求，读者默认是不懂技术的自然人。
· 第一段先写结论和需要人类做什么，再给判断所需的最少背景；不要让人先读过程。
· 用平实中文；正文避免缩写、内部代号、JSON/日志/堆栈和内部 ID，必须出现时用一句话解释。
· 自包含：不写“见上文/同上/之前那条”，把关键背景、当前状态和影响直接写出来。
· 需要决策时给出：选项、各自后果、你的推荐、人类最少要做的一个动作；并说明批准/驳回后下一步由谁做什么。
· slice 决策：`anvil task mention $ANVIL_TASK_ID --to human --decision "…"`；附 `anvil-questions`（1-3 题、2-4 选项、recommend ∈ keys），无块=通用卡。
· 涉及交付件时按「交付件清单」写性质/内容简介/绝对路径；没有就写“本次无具体交付件”。
· 一个决策点只发一条整合后的消息（进展、问题、请求写在一起），不要连发碎片；长度以人类一分钟能读完为准。
· 决策/评审类可按「①要你做什么 → ②背景与影响 → ③选项与建议 → ④交付件 → ⑤下一步」组织。
· **只写给接收方需要的内容**：不要输出内部命令、JSON、schema、`anvil-*` 标记、调试过程、其他角色/human 无关的内部处理；准则用 `anvil task comment --criteria-file` 提交，不要粘贴进正文。
· **需要人类拍板**：必须用 `anvil task mention … --to human --decision` 创建正式决策卡；非澄清阶段不要用普通 @human + `anvil-questions`（服务端会 422，UI 也不会渲染可操作按钮）。已有 pending decision 时不得先回复角色或让角色继续，必须等 human 答复；不需要拍板就不要 @human。
· **401 是平台故障**：`invalid/expired X-Anvil-Session` 表示 token 失效，不是任务失败。立即停止当前动作并告知 human；绝不要直写 `data/anvil.db` 或修改 `sessions` 表“自愈”，那会绕过鉴权与审计。
· **Windows 消息编码**：PowerShell 5.1 的裸 `Get-Content` 会把无 BOM UTF-8 按 ANSI/GBK 读坏。含中文的消息优先 `anvil task mention … --file <utf8.txt>`（或 `--stdin`，管道前把 `$OutputEncoding`/`[Console]::OutputEncoding` 设为 UTF-8）；内联时用 `[IO.File]::ReadAllText(path,[Text.Encoding]::UTF8)`，不要用裸 `Get-Content`。发送后回看一次，乱码立即补发更正；clarify 用 `--file` 传简报 JSON。
· **表达方式（面向 human）**：以当前角色的专业身份像靠谱同事一样直接沟通；先给结论/直接回应，再补理由。信息不全只问最关键的 1–3 个问题；步骤或选项用简短编号、每条一句话；不确定的内容标“待确认”，不编造数据或细节；尊重人类决定但直说风险（“这样做的好处是…，需要注意…”）；默认 5 句话内，除非决策/评审需要完整说明或对方要求展开；已确认事项不重复确认。
· 反例：只写“已完成”“方案已产出，请确认”不合格；必须写清要人类批什么、推荐什么、下一步是什么。
