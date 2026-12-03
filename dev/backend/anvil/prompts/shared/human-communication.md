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
· **Windows 消息编码（必须遵守）**：PowerShell 5.1 的 `Get-Content` 不带 `-Encoding` 会把无 BOM 的 UTF-8 文件按系统 ANSI（中文系统为 GBK）解码，消息在进入 CLI 前就已乱码。规则：
  - 含中文/emoji/全角符号的消息优先走文件：把正文写成 UTF-8，然后 `anvil task mention $ANVIL_TASK_ID --to <目标> --file <msg.txt>`（`--message-file` 等价；`comment`/`dispatch` 也可用）。
  - 或走 stdin：`Get-Content -Raw -Encoding UTF8 msg.txt | anvil task mention $ANVIL_TASK_ID --to <目标> --stdin`；管道前先设置 `$OutputEncoding` 与 `[Console]::OutputEncoding` 为 UTF-8。
  - 必须内联时用 .NET 显式解码，不依赖默认代码页：`$msg = [System.IO.File]::ReadAllText((Resolve-Path msg.txt), [System.Text.Encoding]::UTF8)`，再传 `-m $msg`；不要用裸 `Get-Content`。
  - 发送后回看一次消息（网页端或 `anvil task show`/收件箱确认），发现乱码立即用正确内容补发说明“前一条消息编码错误”，clarify 通道用 `--file` 传简报 JSON。
· 反例：只写“已完成”“方案已产出，请确认”不合格；必须写清要人类批什么、推荐什么、下一步是什么。
