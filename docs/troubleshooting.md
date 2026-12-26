# 故障排查

> 作者 / 维护者：ikaruga 00818083

> 本文承接 README 的详细排查步骤；常见问题速查见 README。

## 常见问题

### 自动补齐一直未完成

1. 打开工作流，记下 Workflow、消费 Slice、缺失项和上游目标。通过所选 Run 查看日志。同一角色可能同时执行不同 Cycle，不要依据角色最近一次运行来判断。
2. 如果显示已暂停，检查工作流是否暂停、自动补齐开关是否关闭。暂停时保留的计划时间不代表届时一定重试。如果显示已安排自动重试，先核对下一次执行时间与最近一次失败原因。
3. 若反复缺证，核对上游提交的实际文件、证据引用与 Candidate 是否对应本次执行。同一路径在另一个 Workflow 下的快照不能替代本次提交。语境缺失则检查拆分计划、入口材料与工作集。
4. 人工审批仍由授权用户处理。若 Run 已运行而补证记录缺少关联，先暂停自动补齐，保留日志与数据库备份，核对已有 Run 后再恢复，避免重复启动。参见[运维说明](operations.md#自动补齐与恢复)。


<a id="frontend-deps"></a>
### 升级到 v1.89 后找不到 `@testing-library/react`

若最早的错误是测试文件里的 `TS2307: Cannot find module '@testing-library/react'`，先检查旧版 `node_modules` 或安装时是否省略了开发依赖。缺失的类型声明会让后续回调参数报 `implicitly any` 或 `unknown`。先恢复依赖再判断剩余错误，保留严格类型检查。

在仓库根目录执行，首条 `npm ls` 若显示缺包，继续安装。安装后应能看到 React 和 DOM 两个包。

```sh
cd dev/frontend
npm ls @testing-library/react @testing-library/dom --depth=0
npm install --include=dev
npm ls @testing-library/react @testing-library/dom --depth=0
npx tsc --noEmit
npm run rebuild
```

如果安装后仍缺包，确认 `package.json` 和 `package-lock.json` 来自同一版本。在独立的前端目录用 [`npm ci --include=dev`](https://docs.npmjs.com/cli/v11/commands/npm-ci/) 按锁文件重新安装，再做类型检查和重建。该命令会清空已有的 `node_modules`，注意 worktree 可能共享这个目录。

**esbuild 的 postinstall 被拦截**。若 Vite 已成功构建，无需放行。若明确报 esbuild 平台二进制缺失，先在目标系统安装包含可选依赖的包（`npm ci --include=dev --include=optional`），不要跨系统复制 `node_modules`。若警告仍在且构建失败，用 `npm install-scripts --help` 确认当前 npm 支持[脚本审批](https://docs.npmjs.com/cli/v11/commands/npm-install-scripts/)。确认包的来源、版本和脚本可信且符合本地策略后，可用 `npm install-scripts approve esbuild` 单独批准，再运行 `npm rebuild esbuild` 和 `npm run rebuild`。审批会修改项目的 `package.json`。若提示 `Unknown command`，按当前 npm 版本和组织策略处理，不要全局放开安装脚本。

### Q1. 浏览器打开 7317 是 404 / 空白页

按[升级前端](../README.md#frontend-upgrade)安装依赖并构建，检查 `dev/frontend/dist/version.json` 是否与 `dev/VERSION` 一致。重启后端，强制刷新页面。开发时也可以用 `npm run dev` 访问 5173。

### Q2. `anvil init` 提示“后端未启动”

先启动 `python run_server.py`，确认 `http://127.0.0.1:7317/api/v1/tasks` 可访问，再运行 CLI。

### Q3. 运行时状态是 `missing`

- 确认 CLI Agent 已安装：`claude --version` / `codex --version` / `gemini --version`；
- 确认它在当前 shell 的 PATH 中（Windows 注意重新打开终端使 PATH 生效）；
- 在界面「运行时」页重新点击 **扫描本地运行时**；
- Windows 常见安装位置（新版会自动尝试）：
  - 原生安装：`%USERPROFILE%\.local\bin\claude.exe`（该目录默认不在 PATH 中）；
  - npm 全局安装：`%APPDATA%\npm\claude.cmd`；
  - 旧版本地安装：`%USERPROFILE%\.claude\local\claude.exe`；
  - Bun：`%USERPROFILE%\.bun\bin\claude.exe`；
  - WinGet：`%LOCALAPPDATA%\Microsoft\WinGet\Links\claude.exe`。
- 若仍为 `missing`，查看状态列下方的**探测日志**，它会列出已尝试的 PATH、npm 全局包与固定路径。

### Q4. Windows 启动报 `No module named 'win32job'`

```powershell
pip install pywin32
```

确认安装在后端使用的同一个 venv 中。

### Q5. 角色不执行 / 一直“等待授权”

- 默认权限模式是 `bypassPermissions`（`ANVIL_DEFAULT_PERMISSION_MODE`），适用于本地单用户环境；
- 如果角色被显式配置成 `default`，在 `--print` 非交互模式下会停在等待授权；
- 查看 `data/agents/<slug>/logs/run-<run_id>.log` 与运行详情页的失败分类（`platform_timeout` / `agent_exit_N` / `spawn_error`）。

#### Windows 上 Cindy 或其他角色在启动前报 `spawn_error`

若单次运行日志只有文件头，用运行 ID 查询「运行日志」，并核对 `data/agents/<角色标识>/logs/role-session.log` 中同一轮的 `delivery plan failed`。若路径从角色的 `.claude/skills` 指向 `.anvil/run-homes`，检查全局技能是否被移动或卸载。在项目根目录用 PowerShell 查看链接和目标。

```powershell
Get-ChildItem -LiteralPath .\data\agents\cindy\.claude\skills -Force |
    Select-Object Name, LinkType, Target
```

- `skill_link_skipped` 表示准备运行目录时跳过了目标已缺失的技能链接。角色原目录不变，其他可用技能仍会复制。如果任务需要该技能，请恢复对应技能后再发起新运行。
- `run_home_copy_failed` 表示复制仍失败。请检查目标是否存在、后端账号是否有读取和写入权限，以及其他配置链接是否完整。仅凭 `Permission denied` 无法确定链接已经失效。
- 更新后重启后端。若收件箱仍有「简报确认」且内容正确，确认后将创建新的规划运行。原失败记录保留，无需重发旧消息或删除任务。

### Q6. 角色状态显示灰色

灰色 = 空闲，不是故障。常驻会话在空闲超过 `ANVIL_IDLE_RELEASE_MINUTES`（默认 15 分钟）后会退出；每个 `(角色, 任务)` 的 `session_id` 保存在 `role_task_sessions`，下次唤醒按任务用 `--resume` 恢复对应上下文。角色在别的任务上忙碌时，本任务的 @/步骤会排队（任务详情「角色运行时」页签可见）。

### Q7. 端口 7317 被占用

macOS：

```bash
lsof -nP -iTCP:7317 -sTCP:LISTEN
```

Windows：

```powershell
netstat -ano | findstr :7317
```

优先停止旧实例；确需换端口时，按 [9.4 节](#94-修改端口时的额外步骤) 同步修改运行时 YAML 与 CLI 的 `ANVIL_ENDPOINT`。

### Q8. 写操作返回 `401 missing X-Anvil-Session`

- Web：首次打开会要求粘贴人类 token；token 默认在 `data/auth-token`（或 `ANVIL_AUTH_TOKEN`）。
- CLI：优先读取 `ANVIL_TOKEN`，其次 `ANVIL_TOKEN_FILE`、`data/auth-token`、
  `~/.config/Anvil/token`；不再使用公开默认 token。

### Q9. 审批/删除操作返回 403

说明当前请求带的是 Agent 角色身份。人工确认点只接受自然人（不带 `X-Anvil-Role` 或 `X-Anvil-Role: human`）。请退出 Agent 环境，用界面或普通终端执行。

### Q10. 测试全部 skipped

venv 缺少 `langgraph`。执行 `pip install -r backend/requirements.txt`，再运行测试。
完整基线为 **2114 passed / 77 skipped**；未设置 `ANVIL_BIN` 或
`ANVIL_COLLAB_EVAL_CMD` 时，CLI 契约与模型评测用例会增加跳过数。

### Q11. 修改了任务但 Agent 看不到最新配置

运行使用**配置快照**：配置在 run 创建时冻结，中途修改角色/工具不影响已开始的运行。等该 run 结束后重新派发，或使用 run 详情页的重启/重置操作。

### Q12. Claude Code 能对话但 Agent 调不到 `anvil`

`anvil` 不在 Agent 子进程的 PATH 中。确保：

- 开发模式：`pip install -e agentcli` 装在启动后端所用的 venv 中，并且后端从该 venv 启动；
- 打包模式：把 `anvil-dist` 目录加入 PATH，或把 `anvil` 复制到系统 PATH 中的目录。

### Q13. 「AI 生成并创建 / 生成画像」失败或只返回部分字段

该功能通过 **CLI 运行时**执行，不再直连模型 API。错误信息会显示后端返回的 `detail`，常见原因：

1. **没有可用运行时**：到「运行时」页扫描，确认至少一个 `ready`，并在「默认」列点击 **设为默认**。
2. **运行时未登录/不可用**：先在终端执行 `claude --version` 并做一次最小调用；Codex / Gemini 同理。运行时自身的登录态或 `ANTHROPIC_*` 配置由它自己读取。
3. **角色自己的运行时不可用**：角色详情「生成画像」优先使用角色绑定的运行时；可在角色配置里改回默认运行时。
4. **超时**：默认 120 秒，可用 `ANVIL_UTILITY_TIMEOUT` 调整。
5. **退出码/无输出**：错误信息会带上运行时的 stderr/退出码；据此检查运行时安装或登录。
6. **Windows 下中文参数乱码 / 模型拒绝输出 JSON**：命中了 npm 的 `claude.cmd` wrapper。
   `.cmd` 经 `cmd.exe` 展开 `%*` 时会破坏 UTF-8 中文参数。安装原生
   `claude.exe`（`%USERPROFILE%\.local\bin\claude.exe`）并重新扫描；Anvil 会优先使用 `.exe`。

**只返回工作模式/技能描述，系统提示和职责为空：**

后端会校验四个字段（`working_mode`、`skill_description`、`responsibilities`、`system_prompt`）；
只要有一个缺失或为空就返回 502，`detail` 形如：

```text
运行时返回的画像不完整（12.3s；缺少/为空：system_prompt, responsibilities）。
原始输出片段: {...}
```

排查步骤：

1. 浏览器 DevTools → Network → 点击 generate 请求 → **Response**，查看 `detail` 与耗时（Timing）；
2. 查看后端控制台/日志中的 `role profile generation incomplete ... output=...` 行：
   - 源码模式：`python run_server.py` 的终端输出；
   - 打包模式：从 PowerShell 启动并重定向：`.\anvil-server.exe *> anvil-server.log`；
3. 确认角色绑定的运行时（角色详情 →「运行时」tab），以及该运行时 `claude --version` 是否正常；
4. 如果是自定义运行时（如 `codeagent`），检查 `invocation.args` 是否把 `{{ prompt }}` 正确传给 CLI，
   以及它输出的 JSON 是否包含上述四个字段；
5. 如果耗时接近 120 秒，调大 `ANVIL_UTILITY_TIMEOUT` 或换更快的运行时/模型；
6. 如果原始输出是乱码，确认已使用最新代码（运行时输出按 UTF-8 解码）。

> 生成结果不完整时，前端会**保留原有的系统提示与职责**，不会再用空值覆盖；确认无误后再点「保存」。

### Q14. 从 macOS 迁移到 Windows 后角色执行失败（如 Cindy）

旧数据库里的 `roles.home_path` 是 macOS 绝对路径。后端启动时会自动：

- 把 `home_path` 重算为 `<数据目录>\agents\<slug>`；
- 补齐缺失的 home 目录与基础文件（`instruction.md`、`MEMORY.md`、`notes/`）。

如果仍失败：

1. 确认复制了 `data\agents\<slug>`（只复制 `anvil.db` 会得到空 home）；
2. 查看 run 日志的 `failure_class`（`spawn_error` / `agent_exit_N`）；
3. 确认该角色绑定的运行时在 Windows 上可用（优先原生 `.exe`，见 Q13）。

### Q15. 角色失败后重启仍然失败 / Cindy 反复失败

常驻会话默认会 `--resume` 同一 session；如果失败由上下文污染导致，简单重启进程会复用坏上下文。

- 默认 `ANVIL_RESET_SESSION_ON_FAILURE=1`：进程非零退出后自动清空 `session_id`，下一次唤醒新建上下文；
  - 常见非零退出：CLI 自身 fatal（认证 / 模型 / 网络 / 参数错误、未处理异常、崩溃）、
    进程被 OS 或信号终止（OOM、任务管理器强杀等）；
  - 常驻会话忙时超时（`platform_timeout`）也会重置会话，而不是继续 `--resume`；
  - 正常 `exit 0`（含空闲释放）、后端优雅停机、主动 restart/reset/kill 不会触发自动清理；
  - `spawn_error`（进程未启动）没有退出码，不会自动清理；
- 手动：Run 详情 → **重置会话（新上下文）**；或角色详情 →「运行时」→ **重置 Agent 会话**；
- 只想重启进程但保留上下文：Run 详情 → **重启进程（保留上下文）**；
- 要连记忆一起清：Run 详情 → **全量重置（清记忆）**（先备份 home）；
- 设为 `ANVIL_RESET_SESSION_ON_FAILURE=0` 可关闭失败后的自动清理。
- **workflow step run 失败**：`fail_step` 会把 step 重置为 pending 并清空 run_id。
  此时“重启进程”必须先恢复 step 的 running/lease/run_id；当前版本已自动处理，
  若返回 409，说明 step 已提交/完成或 workflow 已终止，应使用步骤「重试」或重启 workflow。
- **普通 task/reply/dispatch run 失败**：scheduler 会按指数退避自动创建恢复 run
  （默认最多 3 次，第二次起换新 CIC）。可用
  `ANVIL_RUN_AUTO_RECOVER=0` 关闭，或用 `ANVIL_RUN_AUTO_RECOVER_MAX_ATTEMPTS`
  调整次数；HITL/权限/范围类失败不会自动重试。
- 恢复 run 的失败原因会写入一次性 wake_note；任务时间线有 `run.auto_recovery`
  运行事件；耗尽后只写非阻塞 comment，不 @human。

> 重置会话不会删除角色的 `instruction.md`、profile、`MEMORY.md` 或 `notes/`。

### Q16. Windows 上角色 init 后一直 0 输出

常驻会话通过 stdin 投递 stream-json 消息。如果中文 prompt 被系统代码页/CRLF 破坏，CLI 可能
只输出 `init` 事件，然后一直等不到有效输入，表现为“0 输出”。

已修复：常驻进程的 stdin 以 **UTF-8 字节帧**写入（LF 换行），stdout/stderr 走二进制
管道，由 reader 逐行按 UTF-8 → CJK/GB18030/GBK 回退解码。reader 遇到解码/管道异常时
会记录完整 traceback 到 `role-session.log` 并终止子进程，不会静默卡死。
Windows 上 Anvil 会**覆盖**派生 Python 子进程的 `PYTHONIOENCODING=utf-8` /
`PYTHONUTF8=1`（父环境或 runtime YAML 里已有的值会被覆盖），并移除会误启用
legacy 控制台 I/O 的 `PYTHONLEGACYWINDOWSSTDIO`。

> **历史乱码不会自动还原**：修复前产生并已写入文件的日志/消息，内容是“先用 GBK 解码
> UTF-8 再按 UTF-8 保存”后的乱码字符串，无法可靠逆转换。请重启后端并开始一个**新 run**
> 验证；旧日志仍会是乱码。

> **会话内容乱码的剩余边界（2026-11-21 加固）**：
> - run 日志超过 200KB 时只展示末尾，并会从完整行/完整字符开始，不会再因截断点切碎
>   多字节字符；
> - `anvil` CLI 在 Windows 管道/重定向输出时固定写 UTF-8；`--content-file/--file`
>   支持 UTF-8（含 BOM）/ UTF-16 / GBK，不再因 PowerShell 5.1 `Out-File`（UTF-16）或
>   记事本 ANSI（GBK）而崩溃或把 BOM 混入内容；
> - 角色 `MEMORY.md` / `PRINCIPLES.md` / `instruction.md` / `notes/` / 知识卡 /
>   `.anvilignore` / runtime 与 tools YAML 的读取同样兼容上述编码，写回统一为 UTF-8；
> - **上游限制**：Claude Code 在把 Windows 原生命令（cmd 内建、部分原生 exe）的输出
>   放进 `tool_result` 之前就按 UTF-8 解码，GBK/OEM 字节会先变成 `�`；这不是 Anvil 的
>   解码器能修复的。优先使用原生 `claude.exe` 与 Git Bash，必要时在命令前 `chcp 65001`。

如果仍出现：

1. 确认已更新到最新代码并重启后端；
2. 查看角色日志：
   ```text
   data\agents\<slug>\logs\role-session.log
   ```
   - 应能看到 `[anvil] spawn <claude.exe> ...`；
   - 非 JSON 行是 CLI 的警告/错误（如模型、认证、网络）；
   - 用 UTF-8 查看，避免编辑器按 GBK 打开造成“二次乱码”：
     ```powershell
     Get-Content -Raw -Encoding UTF8 data\agents\<slug>\logs\role-session.log
     ```
3. 查看 run 日志 `data\agents\<slug>\logs\run-<id>.log`：
   - 有 `USER（上下文/提示词）` 和 `[system] init`，但没有 `[assistant]` / `[result]`，
     说明 CLI 收到了启动参数但没有完成模型调用；
4. 在同一个 PowerShell 环境做最小验证：
   ```powershell
   claude --print --permission-mode bypassPermissions "只回复 OK"
   ```
   - 如果这里也失败/为空，检查 Claude Code 登录、模型名、`ANTHROPIC_*` 网关变量；
   - 如果这里正常，重点检查 `role-session.log` 的 spawn 行与非 JSON 警告；
5. 可临时设置 `ANVIL_PERSISTENT_RUNTIME=0` 回退 one-shot 做对比：
   - one-shot 正常、常驻失败 → 问题在 stream-json 管道/CLI 的常驻模式；
   - 两者都失败 → 问题在运行时登录/模型/网络。

> 注意：后端必须从带有 `ANTHROPIC_*` 环境变量的同一个 shell 启动；双击 exe 不会继承你在
> 某个终端里临时设置的环境变量。优先使用原生 `claude.exe`（见 Q13）。

### Q17. 角色报 `Prompt is too long` / 上下文超限

**现象**

- `data/agents/<slug>/logs/role-session.log` 出现 `Prompt is too long`、
  `context overflow (...) → 将用 CIC 新会话重投当前 run`；
- run 可能短暂停在 `running`，或工作流步骤停住不动。

**原因**

- 一次唤醒是一个很长的工具循环：角色从一条消息开始连续调用工具，实测 1 小时可达 700+
  次 API 请求；CLI 的自动压缩只在轮次边界生效，单轮内上下文会一路涨到模型窗口上限。
- API 的上下文上限按 **input + max_tokens** 计算（Claude Code 默认 `max_tokens=32000`），
  所以“input 还没到 1M”也可能被拒。
- `result` 事件的 `usage` 是**会话累计消耗**（含历史所有 cache read），不是当前上下文大小；
  Anvil 只认 assistant 事件的单次请求 usage。旧版本会用累计值覆盖，导致
  `whoami`/阈值失真（实测被放大到 1.5M–3M）。

**自动处理（当前版本）**

1. assistant 实测上下文达到 `ANVIL_CONTEXT_HARD_RESET_RATIO`（默认 0.9）× 窗口时，
   Anvil 主动终止该会话，写入知识快照，并用 CIC + 当前 run 的提示自动重投；
   **主动水位轮换不计入失败预算，不会 @human**。
2. 轮次结束时上下文已超过 CIC 阈值（默认窗口 80%）：释放进程，下次唤醒新建会话，
   不再 `--resume` 大上下文。
3. 真正的 API 溢出（`api_error`）会按“最后一次成功上下文 × 95%”自适应收紧窗口
   （只调小不调大），然后换新会话重试；同一 run 超过
   `ANVIL_CONTEXT_RESET_MAX_RETRIES`（默认 3）次后，交给步骤自动恢复队列。
4. 三种 API 错误形态（裸文本 / synthetic assistant / result）都会识别；回调失败时，
   调度器在 `ANVIL_RUN_DEAD_GRACE_SECONDS`（默认 60 秒）后把卡在 `running` 的 run
   转为 `suspended`，并标记下一次唤醒使用全新 CIC 会话。
5. v1.87.1 起，轮换耗尽/溢出/唤醒预算耗尽可能进入 `ContextFitRemediation` 的
   R0/R1/R2/R4 阶梯（默认 `shadow` 仅记录），并输出 PlanningFeedback；见
   [context-fit-remediation.md](context-fit-remediation.md) 与
   [v1.87.1-release.md](v1.87.1-release.md)。

**自动恢复策略（不依赖人类在场）**

参考 Kubernetes restart backoff / Temporal activity retry / CI rerun 的实践：

1. 技术性失败（`platform_timeout`、`spawn_error`、`agent_exit_*`、
   `context_overflow`、步骤停滞）由 `fail_step` 自动重排队；配额/provider 类失败
   不再自动重试，改为打开运行时熔断并只留一张升级卡，配额恢复后人工「恢复并重试」
   （见 Q29）；
2. 退避：`ANVIL_AUTO_RECOVER_BACKOFF_SECONDS` 起，逐次 ×2，封顶
   `ANVIL_AUTO_RECOVER_MAX_BACKOFF_SECONDS`；
3. 默认最多 `ANVIL_AUTO_RECOVER_MAX_ATTEMPTS`（3）次；耗尽后步骤标记失败，
   只写一条**非阻塞 comment**，不产生待回复的 `@human`；
4. 重跑时步骤提示会带“上次失败原因”，帮助 agent 避免重复踩坑；
5. 人工确认点（评审、gate、审批、决策僵局）不受影响，仍走 HITL；
   角色最后一条 @ 是 @human 且人类尚未回复时，看门狗不会自动重试/重排队；
   human 回复后由 mention 端点唤醒。若该角色随后收到新的 `@` 工作请求，legacy
   等待也会解除，避免一条知会式 `@human` 永久压住后续 run。

调度器每轮（默认 5 秒）还会自愈：`created` 重投、`projecting` 卡住重投、死进程回收、
挂起步骤续跑、失败 run 重排队。可用 `ANVIL_AUTO_RECOVER=0` 关闭自动重试。

**等待状态与 5 秒调度**

| 状态 | 5 秒 tick 的行为 |
|---|---|
| 等其它角色（run=`suspended`，对方有活跃 run/正忙） | 不唤醒、不回收；只续租与健康检查 |
| 等其它角色，对方空闲/失联 | 超过 `ANVIL_STEP_NUDGE_SECONDS`（默认 600s）才 `resume` 等待方检查 inbox/重新询问；3 次后进入自动恢复 |
| 等 human（最后一条 @ 是 human） | `_waiting_for_human` 命中，不自动重试；human 回复或发送者以新的需回复请求重问才解除。其他角色的 `@` 只唤醒处理新消息，不释放阻塞等待（v1.86.1） |
| 等模型/工具返回（run=`running`，进程 busy） | 只做 liveness 检查；超过 run 级 timeout（默认 3600s）才重置会话并自动恢复 |
| 进程已死、run 仍 `running` | 60s 宽限期后转 `suspended` + 下次用全新 CIC 会话 |
| 租约到期（任务/角色 claim） | 有非终态 run 且仍活着 → 自动续租；确认失联才回收 |
| 步骤 lease 到期（长步骤超过 TTL） | run 仍 `running/suspended` → scheduler 每轮续租；`anvil task heartbeat` 也续租当前步骤；run 结束/失联才回收 |

> 调度器不会每 5 秒就动一次等待中的角色；它只处理明确异常（死进程、僵尸 run、
> 卡住的 projecting、到期的退避重试）。等待中的正常会话由事件（mention 回复）唤醒。

**同一任务的角色回合互相等待**

- 现象：同一任务的两个角色几乎同时收到工作，后一个 run 停在 `created/projecting`
  或日志出现 workspace lease 等待；不同任务不受影响。
- 原因：v1.86.1 起同一任务工作区（`data/task-workspaces/<task-id>/`）同一时刻
  只允许一个写者，运行时以 `workspace:<task_id>` durable lease 串行化回合。
- 处理：等待前一个回合结束（默认上限 `ANVIL_WORKSPACE_LEASE_WAIT=600` 秒）。
  `anvil lease list --task <tid>` 只展示步骤/路径预留，不展示该租约；确认没有
  存活的 run/进程后，重启后端让运行时回收，不要手工删除运行中的租约。

**工作流停在 approved 之后，下一步不激活**

先运行 `anvil workflow explain <workflow-id>`（或 `anvil step show <workflow-id>` / `anvil slice list <workflow-id>`）；
每个 `pending` Slice 下方会列出派生的 `blocked_reason`（固定词表，不落库；完整模型见
[docs/state-machine.md](state-machine.md)）：

| Blocked(reason) | 含义与处理 |
|---|---|
| `dependency` | 上游依赖尚未 approved/skipped（含缺失依赖）；先完成或修复上游 |
| `failed_dependency` | 直接或传递依赖处于 failed/rejected；先恢复失败 Slice 或重新规划 |
| `lane_barrier` | 同 Lane 前序 Cycle 的 Slice 未完成或失败恢复中；等待恢复/重试完成 |
| `cycle_gate` | Cycle 级 `blocked_by` 上游 Cycle 尚有未完成 Slice；等待上游 Cycle |
| `retry_backoff` | `next_retry_at` 退避未到期；等到时间或人工重试 |
| `awaiting_human` | 等待 human 决策/门禁（Wait Catalog 单一来源）；到收件箱处理 |
| `role_busy` | 同一角色已有活跃执行（容量默认 1）；等待或调整角色并发容量 |
| `runtime_busy` | 运行时/系统容量或熔断占用；等待或恢复运行时熔断 |
| `budget` | 运行/步骤/唤醒预算耗尽；提高预算或拆分 Slice |
| `ready`（非枚举值，`blocked=false`） | 依赖与闸门都满足；检查 scheduler 是否在运行（进入容量分配后派发） |

**`request too large (max 32mb)`**

- 现象：`Request too large (max 32mb): accumulated images and attachments in the
  conversation pushed the request over the limit. Remove older images or compact the
  conversation.`
- 原因：图片/附件不计 token，但会计入请求体；token 阈值不会触发。长会话反复读截图、
  大文件或图片时会先撞 32MB 请求体上限。
- 角色自律（第一道防线）：角色协议明确要求不把大文件/整页截图/长日志直接塞进对话，
  优先用 `grep/head/tail` 或 `Read offset+limit` 读片段、大产物落盘用路径引用；
  同一图片不要反复读取。累计附件达到 `ANVIL_PAYLOAD_HINT_CHARS`（默认 8MB）时，
  唤醒提示会要求先固化结论并停止携带大图。
- 自动处理（兜底）：Anvil 累计每个会话的图片/附件 base64 字符数，达到
  `ANVIL_PAYLOAD_HARD_RESET_CHARS`（默认 24MB）时保存知识快照并换新 CIC 会话；
  API 返回该错误时也会识别（`reason=payload`），**强制新会话**（不 `--resume`，
  避免旧附件被原样带回）并重投当前 run。
- 调参：降低 `ANVIL_PAYLOAD_HARD_RESET_CHARS` 会更早换会话；`0` 关闭主动保护
  （仍会识别 API 错误）。
- 注意：新会话从 CIC 恢复，旧图片不会保留；需要保留下来的结论应先写入
  `MEMORY.md` 或 notes。

**手动处理**

- Run 详情 → **重置会话（新上下文）**，或 `POST /api/v1/runs/<run-id>/session-reset`
  （只清该 run 所属任务的上下文槽）；
- 角色详情 →「运行时」→ **重置 Agent 会话**（清空该角色所有任务槽）；
- 检查是否还有僵尸 run（`status='running'` 但角色进程已不在）：重启后端会做启动自愈，
  调度器也会按宽限期回收。

**调参**

| 变量 | 作用 |
|---|---|
| `ANVIL_MODEL_CONTEXT_WINDOWS` | 模型 id → 真实窗口；未识别模型务必显式配置 |
| `ANVIL_CONTEXT_HARD_RESET_RATIO` | 单轮硬阈值比例；越小越早换会话 |
| `ANVIL_CONTEXT_OUTPUT_RESERVE` | 预留的 max_tokens；按运行时实际值调整 |
| `ANVIL_CIC_RESET_RATIO` | 轮次结束时换会话的阈值比例 |
| `ANVIL_CONTEXT_RESET_MAX_RETRIES` | 单 run 上下文溢出的自动重投次数上限 |
| `ANVIL_AUTO_RECOVER` | `1` 时技术性失败自动退避重试；`0` 关闭 |
| `ANVIL_AUTO_RECOVER_MAX_ATTEMPTS` | 单步骤自动恢复次数上限（默认 3） |
| `ANVIL_AUTO_RECOVER_BACKOFF_SECONDS` | 首次退避秒数（默认 120，之后指数增长） |
| `ANVIL_AUTO_RECOVER_MAX_BACKOFF_SECONDS` | 退避上限（默认 1800 秒） |
| `ANVIL_RUN_PHASE_STALL_SECONDS` | run 卡在 `projecting` 的重投宽限期 |

**长期知识不受影响**

- 换会话前 Anvil 会自动把任务的工作流步骤摘要、最近结论与交接写入
  `data/agents/<slug>/notes/knowledge/`，并建立 `notes_fts` 索引；
- 新会话的 CIC 以角色画像、工作方式与可用 skill/MCP 清单开头，再注入耐久准则
  （`PRINCIPLES.md`）、按 tag/相关性检索的经验卡与主题知识卡、任务工作集、工作流决策
  与最近消息；不再整段注入 `MEMORY.md`；
- 私有记忆按角色隔离：`data/agents/<slug>/MEMORY.md`、`notes/`、`notes/knowledge/` 与
  FTS 检索都只属于该角色；跨角色共享只通过人工批准的 lessons 通道；
- 知识按 scope 隔离：`notes/knowledge/<task>/` 是 task scope，只进入**同一任务**的
  CIC/检索；普通 `notes/` 是 role scope，可跨任务复用。其它任务的快照不会串进来，
  投影到 `CLAUDE.md` 时也不注入任务快照；
- 角色在运行中用 `anvil memory append "关键结论..."` 主动沉淀；每日复盘 reminder 会
  把散落 notes 合并进 `MEMORY.md`，并把可复用知识提升为 role-scoped note。

> 只有通过 `anvil memory append` / `anvil note write` 写入的内容会进入 FTS 索引；
> 直接编辑 `MEMORY.md` 仍会被 CIC 直接读取，但直接编辑 `notes/` 不会自动重建索引。
> 需要检索时用 `anvil knowledge search "<关键词>" --task $ANVIL_TASK_ID`；直接改文件后
> 用 `anvil knowledge reindex` 同步（`--dry-run` 预览，`--prune` 删除已不存在的文件行）。

### Q18. 角色被 @ 了但没被唤醒 / @ 没标黄

> 收件箱里的 `@human` 提醒是另一套生命周期：按 `(task, role)` 保留、只认人类回应。
> 提醒不消失或误消失见 Q25。

**1. 评论里的 @ 不是 mention**

- 只有 `anvil task mention ... --to <role>` 会产生 `kind=mention` 事件并唤醒角色；
  `anvil task comment "... @role ..."` 里的 @ 只是普通文本，不会唤醒。
- 当前版本：
  - `anvil task comment` 检测到 `@` 会打印 warning，提示改用 mention；
  - 前端会把评论正文里命中角色的 `@slug` / `@显示名` 标黄（只是视觉提示）；
  - 需要对方行动时，请用 `anvil task mention`。
- `mention` 默认按来源/当前切片路由：同 task 同 slice 复用上下文，同 task 已知
  slice 切回该槽；需要新上下文/新任务卡时用 `anvil task dispatch`，它不会把
  请求塞进当前切片。
- `anvil inbox check` 默认只拉当前切片；如果角色看不到其他切片消息，先确认是否
  需要显式 `--task-wide`，不要误以为消息丢失。

**2. @ 的对象没有被识别为任务参与者**

旧版本只检查 `task_assignees`，因此下面这些合法场景会漏唤醒：

- 子任务只有单负责人 `assignee`，`assignees=[]`；
- 角色只出现在 workflow 步骤里，但没有写进 `task_assignees`；
- 想通过 `@角色` 把任务转交给尚未绑定的执行者（协议里的“先 unclaim 再 @ 对方认领”）。

当前唤醒范围已扩大为：`task_assignees` + 单负责人 `assignee` + `task.planner` +
workflow 步骤角色 + **被明确 @ 的现有角色**。

- 普通任务/子任务：起普通 run（任务协议会引导对方 `claim`）；
- 工作流任务：起 `[anvil:reply]` run（只讨论，不覆盖 workflow 角色分配）；
- 回复 run 的协议允许按消息明确指示 `claim` **另一个任务/子任务**，当前任务的
  claim/submit 仍禁止。

**3. 子任务认领仍受“单负责人排他”限制**

如果子任务是 `assignee=picky-pm`、`assignees=[]`，被 @ 的 report-collector 虽然会被
唤醒，但仍无法 claim：单负责人任务已被 picky-pm 独占。解决方式：

- 创建者先 `anvil task unclaim <子任务ID>`，再 @ 目标角色 claim；
- 或者创建时直接用 `anvil task create ... --assignee report-collector`（单人）
  或 `--assignees report-collector,...`（团队）。

**4. 检查是否真的产生了 mention 事件**

```sql
SELECT id, role_slug, kind, payload_json, created_at
FROM activities
WHERE task_id='<task-id>' AND kind='mention'
ORDER BY id DESC LIMIT 10;
```

如果没有 `kind=mention`，说明发送方用的是 comment；如果有 mention 但角色仍未唤醒，
检查目标角色是否存在/启用，以及日志中是否有 `spawn` / `wake`。

### Q19. 出现了 slug 为 `workflow` / `system` 的“角色”

它们**不是 Agent 角色**，是任务时间线与治理读模型的系统伪发送者：

| slug | 显示名 | 用途 |
|---|---|---|
| `workflow` | 工作流引擎 | 旧版步骤失败通知；新版本不再用它发送需要人类回复的通知 |
| `system` | 系统 | 上游任务完成等系统通知 |

它们没有 `roles` 行、没有 `data/agents/<slug>/` home、没有 session/run，不会消耗 token。
前端时间线显示“工作流引擎”/“系统”；系统通知属于 L4，**不进入 `/inbox` items**
（v1.87.7 起），保留在 `/human-todos`、时间线与审计中；只有真实 gating 的
`@human --need-reply` / `--decision` 等需要人决策的内容进入收件箱。

- 2026-10-23 起，`workflow` / `system` / `human` 是**保留 slug**：不能创建为角色；
  即使历史数据里有同名 role 行，`@workflow` / `@system` 也不会唤醒。
- **需要人类回复的 @human 通知不再由 `workflow` 发出**：最终评审、决策重做耗尽、
  角色建议被拒等通知，发送者取 workflow 创建者（通常 Cindy）、任务 `planner` 字段
  所指的真实角色或任务 assignee，回退 Cindy。这样 human 可以直接 @ 该角色答复。
- 任务会话的 @ 候选始终包含 **Cindy** 和任务 `planner` 字段指向的真实角色
  （即使它们不是任务执行成员）；
  人类 @Cindy 会触发一次规划消费/回复 run，由 Cindy 处理。
- 旧版 `fail_step` 会以 `workflow` sender @human；新版已改为非阻塞 comment。
  历史时间线里的旧消息仍会显示，但不影响运行。
- 如果确实在 `roles` 表里看到了同名真实角色（通常由旧版 agent 扩员/角色建议创建）：

```sql
SELECT slug, display_name, home_path, created_at
FROM roles WHERE slug IN ('workflow','system','human');
```

确认它是误创建后，在角色工坊删除或调用人类身份的角色删除端点；不要直接删 home，
先确认其中是否有需要保留的 notes。

### 问题板提交报 500，日志出现 `no such table: quality_reviews`

部分 v5 数据库在引入任务复核前已完成问题板迁移。若堆栈停在
`issue_tracker._candidates`，本次请求在本地筛选问题时就已失败，尚未调用外部服务器。

1. 备份数据库，更新到包含 `_migrate_quality_reviews_v1` 的后端并重启。启动时自动补齐
   `quality_reviews`、`quality_review_history`、`workflow_quality_reviews` 和两个索引。
   保留原有问题、提交记录与复核数据，无需清除旧标记或手工改库。
2. 可在数据库副本上只读核对
   `SELECT status, last_error FROM schema_migrations WHERE migration_id='_migrate_quality_reviews_v1';`。
   正常结果为 `applied` 且无错误。若迁移失败，先核查启动日志和 `last_error`，保留备份。
3. 重试前核对之前的外部单号。批量提交会重新发送符合条件的问题，已有单号时请只重试未成功的条目。

### Q20. 问题板提交/「测试连接」超时（504）

问题板的外部提交是 **Anvil 后端 → 问题跟踪服务器**，浏览器不会直接请求 tracker，
因此浏览器 CORS 不是根因。工具治理 → 工具配置的「测试连接」即使 tracker 不可达也返回 HTTP 200 +
`{"ok": false, "message": ...}`；如果这个请求本身返回 504，504 通常来自 Anvil 前面的
网关/反向代理，而不是 Anvil 业务代码。

先看工具治理 → 工具配置测试结果里的 `error_type` 和耗时：

- `ConnectTimeout`：Anvil 后端无法与 tracker 建立 TCP 连接。检查 DNS、防火墙、
  安全组、地址/端口；确认 tracker 是从 **Anvil 后端所在机器**可访问，
  而不是只从浏览器所在机器可访问。
- `ReadTimeout`：TCP 已连接，但 tracker 在超时时间内没有返回。可能是 tracker 处理慢，
  或 tracker 前面的网关返回慢；可调大超时（见下）。
- `HTTP 504`：tracker 或其上游网关返回 504，属于外部服务问题；Anvil 会保留失败记录，
  并把提交标记为失败。
- `HTTP 502` / `ConnectError`：连接被拒绝、DNS 失败、证书/协议错误或代理拒绝。

在 Anvil 后端所在机器直接验证（不要把 URL 写死为示例）：

```bash
# 正式接口通常以 /draft/bulkCreate 结尾；工具配置填 base（例如 http://host:5000）
curl -v --max-time 30 -X POST 'http://<tracker>/draft/bulkCreate' \
  -H 'Content-Type: application/json' \
  -d '{"source":"anvil-probe","list":[]}'

# Tracker 请求不走代理；这里只用于对照进程/系统里是否存在代理配置
env | grep -i proxy
```

Tracker 请求**固定直连**：不读取 `HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY` /
`NO_PROXY`，也不读取 Windows 注册表 / macOS 系统设置里的系统代理。由本机路由表
直接选择出口网卡。日志里的 `env_proxies=` / `system_proxies=` 仅用于诊断，不会生效。

> 这是常见故障：Windows 系统代理或 macOS 系统代理指向 `127.0.0.1:7890` 时，
> httpx 默认会走系统代理，而 `curl` 直连，于是出现“curl 能通、Anvil 不行，
> Wireshark 物理网卡看不到包”。Tracker 请求现在显式 `trust_env=False` 且
> `proxy=None`，不会再被 localhost 系统代理接管。

超时可通过环境变量调整，修改后重启后端：

| 变量 | 默认 | 说明 |
|---|---|---|
| `ANVIL_ISSUE_TRACKER_TIMEOUT` | 30 | 正式批量提交的读写超时（秒） |
| `ANVIL_ISSUE_TRACKER_TEST_TIMEOUT` | 10 | 「测试连接」的空 list 探测超时（秒） |
| `ANVIL_ISSUE_TRACKER_CONNECT_TIMEOUT` | 5 | TCP 建连超时（秒）；与读超时分开，便于定位 |
| `ANVIL_ISSUE_TRACKER_FIELD_MAX_CHARS` | 512 | 除 `description_md` 外单字段最大字符数的环境默认值；工具配置可覆盖（64–4096） |
| `ANVIL_ISSUE_TRACKER_COMPACT_TIMEOUT` | 60 | LLM 字段精简超时（秒）；失败则本地截断兜底 |

发送前会检查 `description_md` 以外的字段：超过上限时调用默认 CLI 运行时做一次
LLM 精简；LLM 不可用/返回非法 JSON 时本地截断并记录
`tracker compact ... fallback=truncate`。`description_md` 始终保留完整信息。

如果浏览器 Network 中 `/api/v1/...` 的 504 响应来自 nginx/Ingress（响应头有
`server: nginx`、`via` 等，响应体是 HTML），需要把该代理的读超时调到大于
`ANVIL_ISSUE_TRACKER_TIMEOUT`，例如 nginx：

```nginx
proxy_read_timeout 60s;
proxy_send_timeout 60s;
```

### Q21. 后端日志文件在哪，怎么抓完整定位信息

后端启动时自动创建：

- 源码模式：`<项目根>/log/anvil.log`（Windows：`<项目根>\log\anvil.log`）
- 打包模式：`<anvil-server.exe 所在目录>/log/anvil.log`
- 可用 `ANVIL_LOG_DIR` 改目录；`ANVIL_LOG_LEVEL` 改级别；默认 INFO。

日志包含：

- 默认 `ANVIL_LOG_LEVEL=INFO`：变更操作（POST/PUT/PATCH/DELETE）与错误落盘；
  成功的 GET/状态轮询记 `DEBUG`，默认不写盘；4xx 记 `WARNING`，5xx 记 `ERROR`。
- `/api/v1` 用户操作：`http id=... method=... path=... status=... duration_ms=...
  role=... task=... client=...`
- tracker 出站：`tracker send ...` / `tracker response ...` / `tracker timeout ...`，
  其中包括 endpoint、source、条数/字节数、host/port、DNS 状态与地址、目标出口本地 IP、
  代理与 `NO_PROXY`、`env_proxies`、`system_proxies`、超时、状态码、耗时和错误类型。
- 不记录 token、Cookie、请求正文或完整响应正文。

Windows 抓取：

```powershell
Get-Content .\log\anvil.log -Tail 200 -Wait
Select-String -Path .\log\anvil.log -Pattern 'tracker|http id=|ERROR|Traceback'
```

如果日志里 `target_local_ip` 为 `127.0.0.1`，说明请求走了本机代理/本机地址；
如果是某个网卡 IP，就用该 IP 对应网卡抓包。`proxy_source=env:HTTP_PROXY` 等字段
可确认实际使用的代理变量。

### Q22. 创建 workflow 草案 / claim / submit / 规划返回 409 / Cindy 一直停在澄清

- 查 `tasks.clarification_status`：
  - `in_progress`：澄清进行中；在任务会话顶部确认简报。轻量和标准任务可跳过。完成后才允许创建
    workflow / workflow_revision 草案，也才允许 `task claim` / `task submit` /
    启动 planner（v1.87.7 起 service 层统一拒绝并返回 409，错误信息含任务 id 与状态）。
  - `stale`：确认后任务定义又发生材料性变更（标题/描述/验收/scope/repo/type/
    base_branch）。重新确认，轻量和标准任务也可以跳过。
  - `confirmed` / `skipped`：门禁已放行；检查是否还有 pending 角色建议、planner run、
    pending planning draft 或 running workflow（`planning_conflict`）。
- `plan_first=1` 且任务在 `todo` 时，`task claim` 还要求简报已 `confirmed`/`skipped`；
  否则提示先走 `/plan`、`/dispatch` 或简报确认/跳过。该限制不追溯已有
  `in_progress/in_review/done` 的存量任务。
- 确认/跳过/接受开放问题是 human-only 的 Web 动作；CLI 的 `anvil task clarify` 用
  `--file` 只更新草稿，或用 `--resolve <qid> --folded-into <字段|JSON对象>` 收束已答复问题
  （`--resolve` 不能与 `--file` 同用；`blocking` 问题需已有 human 回答或 human 编辑依据）。
- Cindy 结构化问题必须带固定枚举 `dimension`（不含 `other`）与布尔 `blocking`；缺失/非法
  产生格式诊断且不计轮、不静默入账。历史文本前缀 `[已接受]`/无前缀只经读适配器物化为
  `open`（不是 human 接受）；历史无维度问题覆盖度显示不可度量。
- 不确定是否该触发时，检查 `cindy_clarification` 开关（默认开）与任务是否满足首次规划条件：
  `todo`、从未有 workflow、无执行 run、planner 是 Cindy、非派生子任务。
- 已有 workflow、已执行、非 `todo` 的任务不会进入澄清，也不会被此门禁阻塞。

### Q23. 审批 workflow 返回 409 `role_suggestion_blockers`

- 收件箱或任务页存在 pending `role_suggestion`：先批准或驳回；审批 workflow 前必须解决。
- 已批准的 `authorize` 建议：planner 必须完成角色创建与 `task assign` 绑定。检查返回的
  `role_suggestions[*].outcome`：
  - `wake=started`：planner 已被唤醒，等待其完成；
  - `wake=skipped`：查看 `wake_reason`（任务终态/已归档、planner 缺失或禁用、澄清仍活跃）；
  - `wake=failed`：看 `warnings` 与 run 日志。
- `workflow_revision` 只受 pending 建议阻塞；已批准但未消费的 `authorize` 不阻塞修订。
- 若 running workflow 未覆盖要绑定的角色，先提交包含该角色的 workflow 修订并审批通过，
  再绑定；直接 `task assign` 会 409。

### Q24. Claude Code 启动时报 `--effort` 参数错误

- 角色思考强度通过 Claude Code `--effort low|medium|high|max` 注入；低于支持该参数的
  版本会在 spawn 时失败。升级到已验证版本（2.1.332+），或在角色 → 运行时把 effort
  调回运行时支持的值。
- 修改 effort 不会热切换已有常驻进程，需下一次 spawn/resume 或空闲回收后生效。
- Codex/Gemini 等未声明 `thinking_effort` 能力的运行时会忽略该字段。

### Q25. 收件箱 `@human` 提醒不消失 / 误消失，或通知不见了

- 每个 `(task_id, role_slug)` 只保留最新一条 `@human`；不同角色各自等待，不会互相覆盖。
- 只有该 mention 之后 `activities.role_slug='human'` 的活动才算回应；agent/system/workflow
  的 comment 不会清除提醒。
- v1.87.7 起 `/inbox` 只放需要 human 决策的 L1/L2：默认仅通知（`reply_required=false`）
  的 `@human`、SLA 提醒、系统通知等 L4 **不再出现在 `/inbox` items**，`notice_count`
  恒为 0；它们仍保留在 `/human-todos`（可按 `kind=l4_notice` 查询/已阅）、时间线与审计中。
  这不是丢数据，也不需要刷新修复。
- `@human --decision`、真实 gating 的 `@human --need-reply`、显式 workflow gate/
  decision 步骤等正式决策请求仍是收件箱条目（`in_review`
  期间真实 gating 的 `--need-reply` 也保留）；执行期**非 gating** 的 `--need-reply`
  会按打断治理降级为通知/本地恢复（409 提示重试）或角色协商（409 提示 @ 责任角色），
  不生成阻塞待办；简报确认、Workflow 草案审批、最终评审与真实风险门是 L1 human-only，
  永不降级。普通评审说明（默认仅通知，无需要回复的请求）不进入收件箱，只保留在
  任务时间线。任务进入 `in_review` 后，最终评审 / 问题板最终汇总卡仍是该任务的主要
  收件箱待办，但显式决策请求不与之合并。
- 以下情况会自动隐藏：
  - 简报确认/跳过或编辑后，早于 `clarification_confirmed_at` 的澄清提醒；
  - 对应 board draft 已批准/驳回；
  - 任务 `done`/`closed` 或已归档；
  - `role_suggestion_rejected` 后已绑定角色，或失败步骤已重试/重新决策。
- 若决策提醒仍不消失，查该任务的 `activities` 时间线：确认 mention 之后没有人类活动，
  且任务未处于终态；`PUT /clarification/brief` 会补发 task SSE，可先刷新页面。

### Q26. `npm run rebuild` 后旧页面点击没有响应

- 现象：部署/重建前端后，不刷新页面，点击侧栏某个页面一直停在「加载中」或无反应。
- 原因：旧标签页里的主 bundle 仍引用上一版的 `assets/<Page>-<hash>.js`；重建会删除
  旧 hash 文件，浏览器请求时得到 404，动态 import 失败。
- 当前版本：`vite:preloadError` 会触发一次自动页面重载，加载新版本后继续操作；
  如果 10 秒内再次失败，页面底部显示「前端资源已更新，需要重新加载页面」和重载按钮。
- 手动恢复：刷新页面（或 Cmd/Ctrl+Shift+R）。`npm run clean` 只能保证构建目录干净，
  无法让已经打开、仍持有旧 bundle 的标签页自动更新。
- 若重载后仍 404，检查后端是否仍指向旧 `dist`，以及是否在构建完成前就刷新了页面。

### Q27. 问题板收件箱卡 / 空板无法结单 / 问题板未完成却出现评审卡

- v1.87.7 起问题板收件箱按 `BoardFacts` 统一派生，并位于**独立 `board` 桶**（「问题板
  确认」），不出现在「全部」/主待决策列表与主待办徽章：
  - 执行/收集中间阶段（`todo`/`in_progress`）不生成 per-finding、问题板中间状态或
    review 卡；`issue_board_enabled` 但无 board 行的任务按问题板处理，不回落 legacy
    per-finding。
  - 最终评审阶段，每任务至多一张 `finding_board` **最终汇总卡**，展示 reviewer 写入的
    `board.summary` 与数量/状态；无 board 行的遗留任务也只合成一张汇总卡；空板自动
    放行不出卡。
  - 问题板/finding 未就绪（reviewer 未结单、gating findings 未决、changes_requested
    返工中）时不生成批准必 409 的 `task_review` 死路卡；`archived`/`done`/`closed`
    不出卡。
- 空问题板（0 有效 finding + 无绑定 reviewer + 无待处理）在终审/closeout 自动放行，
  无需 reviewer 显式 `finding complete`。若「空板但 reviewer 已绑定」，仍等待 reviewer
  完成并提交最终 summary。
- 无 reviewer 的非空问题板：全部 finding 已决后，human 可在问题板页签点「人工完成问题板」
  （或 `POST /tasks/{id}/findings/complete`）填写必填 summary 安全结单；有 pending
  finding 时返回 409，reviewer 已绑定时 human 调用返回 403。
- 最终评审只被未决 gating findings 阻断（low/info 不阻断，可批量确认/已阅），所有
  finding 仍在最终汇总/问题板展示。
- 若升级后仍看到旧卡：确认后端/前端都是 v1.87.7+ 并重建前端（`npm run rebuild`）、
  重启后端；历史待办由每轮 reconcile/HumanTodo 同步收敛。

### Q28. 决策步骤反复因证据过期升级人工

- v1.87.1 起决策包的 24h TTL 只约束**本步骤**证据；来自上游 `depends_on` 步骤的
  证据（`origin=upstream` / `<step_id>:` 前缀的历史包）由上游自己的审批门负责，
  不再阻塞下游 `approve` 或触发 `evidence_stale`。
- 本步骤证据确实过期时：用 `anvil step decide ... --evidence-file <fresh.json>` 或
  `anvil step escalate ... --evidence-file <fresh.json>` 重新供应同一 `(kind, ref)`
  证据；显式重供会刷新 `captured_at`/`fresh`/digest 并标记 `origin=step`、记录
  `source_step_id`。也可由人工在 Web 勾选 `acknowledge_stale` 确认接受。
- 「刷新证据」只重建决策包，不会把上游旧证据重新变新；历史包的来源回退由
  `DecisionPacket` 统一处理。

### Q29. 429/TPD 配额失败后步骤停住，收件箱有哪些提示

- 运行时熔断只认平台记录的失败分类或运行时上报的结构化错误字段，例如错误状态
  `429`、`rate_limit_error` 或 `insufficient_quota`。明确的配额耗尽优先于通用限流。
  即使退出码为 0，明确的运行时错误仍生效。正文、工具输出和日志示例中的
  `HTTP 429`、配额提示甚至完整错误 JSON 都不能触发限流熔断。
  只输出普通文本的运行时可能按普通退出或停滞处理，需对照供应商状态排查。
- 常驻运行时报告原生后台代理后，主回合进入 `suspended/idle` 可以正常等待。
  期间不消耗步骤唤醒次数，也不会因空闲或回合数回收进程。每个代理连续 30 分钟
  未收到累计 token 或工具调用次数增长后解除保护，持续增长也受 `ANVIL_DELEGATION_WAIT_SECONDS` 限制（默认 6 小时）。
  全部代理结束、进程退出或切换运行后恢复普通检查。无结构化后台事件的运行时沿用
  原唤醒策略。进程内等待记录不会跨重启恢复，历史观测行不会阻塞唤醒。
- 后台启动回执仅表示已开始。核对同一个运行和工具调用的最终通知及摘要，
  再检查实际提交的交付物。超时或失败会尝试终止旧进程，已解绑的进程可能继续运行。
  自动重排清零 `nudge_count` 和 `last_nudge_at`，计入 `recovery_count`，
  技术故障可能以新会话重试，未提交的中间结果无法保证保留。
- 运行时配额熔断后，每个事件只保留一张升级卡。运行级恢复不会直接重试供应商
  失败，步骤在恢复预算允许时按冷却时间重排。
  运行时/任务熔断未清时保持 `pending` 并写 `dispatch.deferred`（任务熔断原因为
  `task_circuit_open`），熔断关闭后由 advance 自动派发；失败时仍会创建带
  `workflow_id`/`step_id`/`failure_class` 的非阻塞步骤卡，派发成功后自动 resolve。
- 配额恢复后：在收件箱配额卡点击「恢复运行时并重试」，或调用
  `POST /api/v1/control/runtime-circuits/{runtime_id}/resume` 附带
  `retry: {"workflow_id": "...", "step_id": "..."}`；`retry_step` 只重置失败步骤，
  已批准/未受影响的步骤不重跑。
- 同版补充：resume 携带 `retry` 或人工直接 `retry_step` 时，会同时清除该步骤
  所属 `(task, role)` 的 transient 熔断标记，并允许重置处于 `pending` 自动退避
  （`next_retry_at`）的步骤，避免“恢复运行时”后仍被任务/角色熔断挡住。provider
  失败也会创建带 `workflow_id`/`step_id`/`failure_class` 的非阻塞 `step_failure`
  卡；`step_stalled` 卡 reason 会带上 failure_class，不再误标配额失败；已有配额
  incident 卡会在后续带 step 的失败中补齐坐标。
- 非配额、非唤醒预算的终止性停滞会产生一条非阻塞 `step_failure` HumanTodo，
  处理方式同样是恢复并重试或人工介入。
- 同版补充：旧 incident 遗留的 `阻塞升级：…` 配额卡现在会随「恢复运行时」
  一起解析（该 runtime 下所有 open 的 provider-limit 卡，跨任务生效）；新
  incident 打开时旧卡会标为 `superseded` 并指向新卡，成功 run 恢复时也会
  自动 resolve 旧卡，不再出现“点恢复清不掉旧卡、只能改库”的情况。
- 同版自动修复：调度器 recovery 域新增每 tick 的 `autoheal` phase（受
  `ANVIL_AUTO_HEAL` 与 `ANVIL_AUTO_HEAL_DAILY_LIMIT` 约束，默认 200/天）：
  自动关闭过期/被取代的 provider-limit 卡；当运行时与任务/角色熔断都允许派发
  时自动重排旧 `failed` provider 步骤；并回收达到连续空闲挂起上限
  （`ANVIL_SUSPENDED_IDLE_MAX_SUSPENDS`，默认 3）或无新消息的无步骤 run。
  `python dev/scripts/autoheal.py --db <anvil.db> --dry-run|--apply` 可先预览
  将关闭的卡、将重排的步骤与将回收的 run。`POST /api/v1/human-todos/{id}/dismiss`
  提供 L2 blocker 卡的人工关闭出口（仅 `blocker:escalate` 形状）。

#### 步骤失败卡点「关闭卡片」返回 409

旧版收件箱会把步骤失败也显示为「阻塞升级」。如果响应是
`only blocker escalation todos can be dismissed`，说明该卡需要走业务恢复流程。
升级前后端并强制刷新页面，查看卡片上的任务、Cycle 和失败步骤，再按实际情况选择。
已有的失败待办也会按当前步骤状态计算可用操作，无需重建任务。

| 操作 | 适用情况和结果 |
| --- | --- |
| 重试该 Slice | 进程退出等故障排除后，将失败步骤重新排队。循环内因返工超限而停下的决策节点不提供此操作。 |
| 重试整 Cycle | 重新排队本轮失败或被驳回的步骤，保留已通过的结果。请先确认返工分歧已有结论。 |
| 跳过该 Slice | 明确不再需要这步的产出时使用。会改变工作流状态，可能放行后续步骤。 |
| @Cindy 修订 | 判定标准或工作流需调整时使用。请求进入投递队列，当前卡关闭。请在任务会话跟进修订结果。 |

恢复操作由人工确认。若提示待办或失败步骤已变化，先刷新再核对目标。
同一故障提交修订后不会因调度器再次扫描就重新开卡。出现新失败仍会再次提醒。
卡片创建时间可能晚于步骤结束时间，判断是否重复执行请核对运行记录和尝试次数。

#### @ 已发送，但没有收到回复

先核对接收角色的回复运行。消息投递成功只说明系统已唤醒角色，回复仍可能在启动或执行时失败。

- 临时网络故障会在恢复窗口和次数上限内重试。系统保留原消息、来源、接收地址和回复范围。全场冻结或暂时没有执行名额时，等待不扣重试次数。
- 如果预检本身出错，系统稍后再检查。如果确定缺少必要输入（`context_input_missing`），系统停止自动重试。历史记录缺少原消息时，系统不会从相邻会话猜测正文。请核实原消息和接收人，先确认没有其他回复在途，避免重复发送。
- 升级前创建的空回复记录如果已空闲，新的 @ 会单独投递，旧记录保留。旧回复还在排队或启动时，新消息会在发件箱等待重投。已有完整会话收到下一条 @ 时，原消息保留，新消息随本次唤醒发送。
- 普通 @ 不授予候选版本或看板写入权限。接收角色被禁用或指定范围的授权失效时，系统不会改派给其他角色。

排查重复通知时，用 `run.auto_recovery` 的 `recovered_run_id` 追溯上一次运行。
`audit.step.recovery_escalated` 表示工作流步骤已升级处理，不能用它的条数推算回复重试次数。

#### 历史「提及投递失败」待办

按任务查看 `GET /api/v1/human-todos?kind=l3_ops&state=open&task_id=<任务 ID>`。
仅对 `object_type=mention_delivery` 且 `action=repair` 的卡，逐条核对
`context.delivery_ids`、接收角色和原消息。确认所有相关消息已送达或无需再投递后，
可通过 `POST /api/v1/human-todos/{id}/resolve` 在 `note` 中记录依据并结案。
重置收件箱游标不能证明消息已送达。角色提出的通道故障求助应在原会话核实并答复。

### Q30. 切片失败后一直等 runtime 名额 / 无步骤 run 挤占并发 / 等待态不释放（v1.87.3）

- 症状类似 f8bf126f 诊断：大量 `suspended/idle` 的 mention/reply（无 step）run
  占满 runtime 并发、步骤 `dispatch.deferred` 反复出现、历史 `rework_escalated`
  步骤缺收件箱升级卡、resume 后等待态异常释放。
- v1.87.3 起：
  - 无步骤 run 创建统一走准入（并发/角色/runtime guard + 配额熔断；
    provider 限流熔断与 transient 退避/熔断都会阻止 workflow / mention / reply 派发；
    v1.88.0 起 shadow 开关已移除，全部非 allow 决策强制生效）；
  - queued run 只有真正投递后才标记 `running`；active task 上的
    `suspended/idle` 无步骤 run 超过 `ANVIL_SUSPENDED_IDLE_RUN_TTL_SECONDS`
    （默认 24h）会被终态化为 `abandoned`，不碰 `waiting_human`/step/clarify；
  - 目标 run 处于 `submitted/reviewing` 的 mention 投递只延后
    （`ANVIL_MENTION_DELIVERY_DEFER_SECONDS`，默认 300s），不消耗重试预算，也不
    生成 L3 不可达卡；
  - `waiting_for_human` 锚定最新的未结算 parked `@human` mention，不随
    `run.started_at`/resume 移动；非 human mention 不会绕过等待态 resume；
  - mention_delivery 的 L3 运维卡按 `(task, role)` 聚合，成功投递/撤回后自动 resolve；
  - 历史 `failure_reason=rework_escalated` 且缺 `l1_gate` 待办的失败步骤可用
    `python dev/scripts/backfill_rework_escalations.py --db <anvil.db> --dry-run|--apply`
    幂等回填（不写 shadow）。
  - 到期 reminder 与 task wake request 创建 run 也走同一准入闸门；无步骤 run
    在 runtime/system 池保留 step 名额（`ANVIL_STEP_LESS_RESERVE_RUNTIME/SYSTEM`，
    默认 1）。被并发挡住的 reminder 保持 pending，下轮重试；`fire-now` 返回 409。
  - 目标角色已有 running 步骤 run 时，mention 返回 deferred（`target_step_running`）
    并在步骤 run 可恢复后复用，不再新建无步骤 run。
  - 运行中 workflow 的 `rework_escalated` 失败步骤通过 S9 信号标记
    `awaiting_human`（reason=decision），大厅显示待人工决策而非执行失败红标。
  - 历史步骤恢复沿用持久化的运行失败分类。旧版 `agent_error`/`agent_exit_*`
    只有日志文字时按普通故障处理，既有熔断记录不会因升级而自动清除。
  - `lesson.consolidation` pool job 不再为已批准且无状态变化的 lesson 写
    `noop` 审计；lesson 收件箱卡上下文稳定，不随时间字段刷新。
- 升级/重启后先确认新构建生效（`failure_log_tail_ref`、`runtime_quota_incidents`、
  `dispatch.enforced` 出现），再清理历史无步骤 run、回填 rework 待办并重试耗尽步骤。
  handoff 预算可用 `ANVIL_CONTEXT_HANDOFF_MAX_ITEMS`（10）与
  `ANVIL_CONTEXT_HANDOFF_MAX_CHARS`（2000）调整。

### Q31. 终审驳回后角色没有被唤醒 / `task submit` 被 409 拒绝

- v1.87.7 起 workflow 任务的终审驳回（`POST /tasks/{id}/review {approve:false}`）
  不再重置 workflow 步骤，也不让 assignee 用 `task submit` 重交；系统把反馈路由到
  最新 workflow **最后一个可执行物理切片/步骤会话**，创建切片级 reply run，并写
  `review.feedback_routed` 审计（含 workflow/slice/cycle/role/mode/reply_run_id）。
- 若指定了 `target_slice_id`/`target_step_id`：目标必须是当前最新 workflow 的物理
  可执行 slice；两者冲突、不属于该 workflow、指向 loop header 或多个 cycle 的歧义
  逻辑 id 会 409 fail closed（错误文案会列出可选物理 cycle slice）。loop 任务请指定
  具体 cycle 的物理 slice（如 `<loop>.<cycle>.<step>`）。
- 反馈 run 活跃且任务处于 `in_progress` 时，非 human `task submit` 返回 409：「final-review
  feedback is routed to workflow slice sessions」；这是防止绕过步骤状态机，不是丢失消息。
  等待反馈 run 完成（`rework_completed_after_rejection` 要求 routed run 完成且无其他
  活跃返工 run）或既有 workflow/board 完成后，任务回到最终评审。
- 无 workflow 或 workflow 无物理切片时回退 assignee 返工通知（`task.review_rejected`
  唤醒，提示按反馈返工）；直接任务无 workflow 时仍回到 `in_progress` 由执行角色返工。
- 若驳回后没有产生 run：查 `audit` 中 `review.feedback_routed` 的 `mode`/`fallback`/
  `reason`，以及目标角色是否可运行、切片会话是否可用；fallback 会改走 assignee 通知。
  workflow 定义/结构（`workflows.definition_json`、步骤行）应保持不变。

### Q32. 新建任务问题板看不到后启用入口 / PATCH 启用问题板返回 409

- v1.87.7 起问题板**只在创建任务时**决定启用：Web 新建任务表单默认勾选，可取消；
  `PATCH /tasks/{id} {issue_board_enabled:true}` 返回 409「issue board can only be
  enabled when creating the task」，旧 `POST /tasks/{id}/issue-board/enable` 已删除
  （404/405）。
- 已创建但未启用的任务无法再补开问题板；需要时新建任务并保留默认勾选（或 CLI
  `anvil task create --issue-board`）。历史已启用问题板的任务继续可读可写，无需迁移。

---

## v1.70 升级后的行为变化与开关

### `GET /system/reconcile` 返回 403

- v1.70 起该接口仅 human 可读（报告聚合跨任务运行态，无法安全按任务过滤）。
  使用 agent token 的脚本改用 human token；治理页不受影响。

### 角色 run 的 `GET /action-cards` 卡片变少

- run 级 token 现在按绑定的 `task_id` 过滤，只返回本任务卡片；需要跨任务看板请用
  human token。这是安全收紧，不是数据丢失。

### 升级后需要手动迁移数据库吗

- 不需要。本版 `schema.version` 由 `1` 升到 `2`，启动时自动完成迁移前在线备份，
  并幂等补齐热路径索引与 `context_manifests.overrun_chars`、canary `env_contract`
  列。
- 自动备份之外，仍建议升级前手动 `anvil upgrade --backup` 或打包 `data/`。
  仍可运行 `anvil upgrade --check` / `--doctor` 复核。

### 如何确认 SSE 在推送、队列有没有丢事件

```bash
curl -H "X-Anvil-Session: <human-token>" \
  http://127.0.0.1:7317/api/v1/events/stats
```

- `subscribers`：当前订阅数；`queue_depth` / `capacity`：队列水位；
  `dropped` / `coalesced`：慢客户端丢弃/合并计数；`published`：已发布事件数。
- `dropped` 持续增长通常表示前端消费过慢或网络卡顿；刷新页面即可重连。
- 无状态变化时 SSE 不再每 5 秒空推，`ANVIL_SSE_TICK_FALLBACK`（默认 30 秒）提供
  低频兜底。

### 升级后想临时回到 v1.68 行为

- `ANVIL_SQLITE_SYNC=FULL`：恢复每次 commit fsync。
- `ANVIL_WORKFLOW_LOCK_PREPARE_OUTSIDE=0`：准备阶段重新放回生命周期锁内。
- `ANVIL_SCHEDULER_RECONCILE_AUTO_REPAIR=1`：恢复旧 tick 自动对账修复（不推荐，
  人工确认优先）。

### 升级后首次唤醒触发 canary、启动略慢

- 预期行为。canary 缓存 key 已加入环境契约版本，升级后旧证据自动失效，首次恢复
  的 run 会重跑一次当前版本 canary。

## 升级、schema 与运行态对账（v1.64）

### `anvil upgrade --check` 返回 3

- `pending=true`（v1.8x）：数据库是 v4/更早，v1.8x **不会在线迁移**；`--migrate`
  会失败关闭。停止服务并备份后运行 `anvil migrate-1.8x --from <v4.db> --to <v5.db>`，
  再把 `ANVIL_SQLITE_PATH` 指向新的 v5 库。
- `conversion_status=requires-1.8x-conversion`：同上；`up-to-date` 表示已是 v5。
- `newer=true`：数据库版本高于当前 Anvil 构建；不要用旧版本打开新库。改用匹配版本，
  或按 `docs/operations.md` 恢复迁移前备份。

### 迁移失败 / 启动被拒绝

v1.8x 的旧库会在启动前失败关闭（不写库）；离线转换失败不会修改源库。v1.7x 的在线
迁移失败会恢复 `data/backups/anvil-pre-upgrade-<UTC>.db` 并拒绝启动。确认备份文件存在后，
停后端，把备份复制回 `anvil.db`，删除 `anvil.db-wal` / `anvil.db-shm`，再用旧版本启动。
不要手工删除 `schema.version` 试图绕过版本守卫。

### `anvil upgrade --doctor` 报 reconciliation 问题

- 过期角色 token / 陈旧 run/workflow / 旧上下文槽：在治理页「运行态对账」确认后执行修复；
  修复是 human 授权动作并写审计。
- 缺失/禁用 runtime：只报告，不自动修复；先补装/启用运行时，再跑
  `anvil sandbox self-check` 刷新 canary。
- 修复前先备份 `data/`；不要批量清理仍在使用的 run 或上下文槽。

### `anvil runtime matrix` 的 gate 不通过

`missing` 表示没有 canary；`stale` 表示当前 CLI 版本没有 canary；`failed` 表示当前版本
canary 失败。先运行 `anvil sandbox self-check`，检查 runtime 路径/版本/登录态，再重新
生成矩阵；不要手工写 `runtime_canaries`。

### 打包版蓝绿升级被拒绝

`dev/scripts/upgrade_dist.sh` 检测到 7317 仍有响应时会拒绝执行。先停旧后端，确认没有
Agent 子进程，再运行脚本；迁移失败会恢复旧 dist 与数据备份。

### 单个切片反复在运行和等待唤醒之间切换

主角色结束回合后，步骤可能还没提交。先看工作流图上的等待原因，再按运行 ID 检查记录。

- 「子代理运行中」表示仍有可确认的后台活动。此时调度器暂缓催促，等待仍有超时保护。
- 「有输出 · 待唤醒」表示本轮收到了配对的 Write、Edit 或 MultiEdit 成功回执，或跟踪中的子代理已完成。它不能证明交付件合格。仅在运行时提供对应事件时显示，切换进程或重新投递后清除。日志正文、命令文本和 Token 用量不作为产出证据。
- 普通空闲默认等 120 秒再唤醒。已催促 3 次后，只有上次催促以来有新回执且仍有预算，才允许继续。每次续跑仍计数，总预算默认 6 单位，通常每次自动恢复占 3 单位。环境故障豁免恢复费用时，续跑本身仍有上限。关闭总预算保护时，沿用原单次尝试上限。
- 查看审计中的 `step_nudge` 和 `output_observed`。若持续写入却迟迟未提交，请核对剩余工作、提交条件和阻塞原因。需要拆片时按可独立验收的成果划分，保留已完成的产物和证据，避免直接跳过切片。

<a id="scheduler-progress"></a>
## 接口能打开，但多个任务同时不推进

1. 在「运行日志」手动刷新系统快照，间隔数轮调度再次查看。同一调度阶段持续 30 秒无进展时记录一次 `scheduler_stalled`，恢复后记录 `scheduler_recovered`。若显示「推进停滞」，查看阶段名与停滞时长。「最近调度耗时」为上个已完成轮次的耗时。进程存在或会话写入日志都无法证明子进程读到了输入。
2. 只影响一个角色时，按运行 ID 检查 `stdin_timeout`、进程退出和重试记录。写入与刷新共用 60 秒时限。`receipt_unknown` 表示无法确定对端收到多少内容。若子代理仍有活动，先核对最新回执。若是灰色等待，查看是否在等回复或子任务。[查看状态标记](v1.89/QUALITY_REVIEWS.md#如何读运行状态)。
3. 投递中断可能已经产生部分效果。重试前核对该次运行的交付件、操作审计和外部写入，确认旧进程已经退出。避免重复提交外部操作。
4. 全局持续停滞时，保留时间、阶段、有关运行 ID 和脱敏线程栈，按[运维手册](operations.md#v189-upgrade)安排停服与恢复。不要并行启动第二个调度器。重启后核对多个任务的实际进度。

## 工作流步骤一直 running / 委派不唤醒 / subagent 显示中断

**步骤 running 但 nudge_count 一直是 0**
- v1.44.1 之前可能存在 `context_return` 死标记：回复 run 二次 arm 未复位
  `context_returned_at`，resolver 看不到、看门狗又一直抑制 nudge。
- 升级到 v1.44.1+ 后，检查 run 的 `context_return_after_turn/armed_at`；
  人工 restart 会清入站标记。审计里出现 `context_return.expired` 表示已按 TTL 放行。

**委派 submit 后父 step 没有醒**
- 查 `wake_requests`：父 step 的请求应是 `pending/processing/done`；
  `skipped` 的 detail 会说明原因（workflow 已非 running、step 已推进、task 终态、
  run 处于 HITL、waiting_for_human）。
- 父 run 当时在 running：note 会先持久化到 `runs.wake_note`，scheduler 重试到
  suspended 后 resume；超过 `ANVIL_WAKE_REQUEST_MAX_ATTEMPTS` 则等下一次 nudge 消费。
- 等待有上限：超过 `ANVIL_DELEGATION_WAIT_SECONDS` 后父 step 恢复 nudge；
  持续无产出会走 step_stalled 自动恢复/失败路径，可 @human 介入。

**dispatch 完成通知缺失**
- `task_dispatches.result_notified_at` 为空表示通知未成功；
  scheduler 的 `retry_dispatch_notifications` 会按 60s 退避补投。
- 检查 requester 是否为空或与 target_role 相同（这类不产生 mention，属正常）。

**运行时 subagent 显示 interrupted**
- `run_subagents` 记录观测。已确认的后台代理在主回合空闲后可继续等待。进程退出、重启或上下文切换可能使观测中断。
- 按运行 ID 查询运行日志中的 `background_wait`、`background_result` 和 `probe_unknown`。连续静默只能说明缺少进度，不能证明进程已死。
- 需要跨回合保留的成果应提交到步骤摘要和证据，或改用委派工单。详见[工作流执行可靠性评估](v1.89/RELIABILITY.md)。

---

## 执行沙箱与 PoC

### 角色 Bash 工具报 `EPERM: operation not permitted, mkdir '/private/tmp/claude-501/...'`

- v1.62.1 起角色环境设置 `CLAUDE_CODE_TMPDIR` 指向沙箱实例 tmp，并剥掉宿主会话变量；
  正常不会再出现。
- v1.86.1 起 macOS Seatbelt profile 显式为 `/private/tmp/claude-<uid>` 与
  `/private/tmp/<role>-msgs` 增加写规则，修复 `anvil sandbox self-check --force`
  与角色 Bash 工具在临时目录上的 `EPERM`。
- 仍出现时：确认版本 ≥ 1.86.1；重启后端；执行 `anvil sandbox self-check --force`
  查看 `host_session_env` 与 `profile_preflight`；不要用 `host-unsafe` 绕过。
- 若升级了 Claude Code CLI 后复现，说明临时目录契约变化，需要重跑金丝雀并更新兼容性矩阵。

### 严格档 PoC 返回 409 `strict_sandbox_unavailable`

- macOS/Linux：安装并启动 Docker Desktop/OrbStack/Podman，`docker info` 可用后重试；
  首次作业会本地构建 `anvil-toolchain:1.81.0`（需要一次联网）。
- Windows：确认 `wsl -l -v` 目标发行版 VERSION=2；`anvil sandbox status` 应显示
  `strict.backend=wsl_direct`。若不可用，检查 `strict.detail` 中的工具探测错误。
  `anvil sandbox provision --consent` 在 `wsl_direct` 下是 no-op，不再安装
  bubblewrap 或创建 `anvil-sbx`。
- 检查 `anvil sandbox status` 的 `strict.detail` 与 `warnings`；`host-unsafe` 下严格档
  默认仍不执行。

### WSL2 直跑探测失败 / 工具缺失

- `strict.detail` 会指出缺失的工具或探针失败。WSL 内需预装 `unshare`、`setpriv`、
  `prlimit`、`mount`、`setsid`、`ps`、`tar`、`cp`、`bash`、`timeout`、`wslpath`、
  `test` 等；Anvil 不会自动安装或修改发行版。
- **v1.72.1+ 使用 `wsl.exe --exec` 直接执行 argv**：`--` 只停止选项解析，参数仍会
  被 WSL 默认 shell 二次展开，是“工具已安装却判缺失/含变量脚本损坏”的根因。
- 以 root 手工确认 namespace 可用：
  `wsl -d <distro> -u root --exec unshare --mount --pid --fork --mount-proc --kill-child --propagation private -- true`。
- 产物为空时先看作业 evidence 的 `runner.export_error` 与
  `logs/export-error.txt`；v1.72.1+ 不再把 `tar ... .` 的 `./` 根目录成员判为不安全。
- `/mnt` 在作业内被空 tmpfs 覆盖，`/mnt/c` 不可见是预期行为。需要 Windows 侧文件或
  测试代码时，在 PoC spec 的 `inputs` 中声明相对路径；未声明 `inputs` 的旧 spec 仍走
  全量快照兼容。
- Windows 直跑**不做网络隔离**；动态验证需要访问对端设备时使用 WSL 宿主网络。
  若对端不可达，检查 WSL 网络/防火墙，而不是寻找断网开关。
- 作业退出、取消或后端重启后，Anvil 会清理 `/var/lib/anvil/jobs/anvil-poc-*`；
  若发现残留，先确认对应进程已结束，再手工删除该作业目录。

### 角色执行被阻止 / 想临时恢复旧行为

- v1.60 默认 `ANVIL_SANDBOX=enforce`。底座缺失时 standard 档会降级 Host 并显示能力
  横幅；需要完全关闭沙箱时显式设置 `ANVIL_SANDBOX=host-unsafe`（审计 + 常驻警示，
  仅排障用）。
- **Windows standard 当前只提供 Job Object 的进程树/进程数/Job 内存上限**；
  文件写范围、敏感文件读拒绝和网络限制尚未实现。界面显示「写范围未强制」是当前
  能力缺口，不是临时故障；不要依赖 standard 执行不可信代码，改用严格档 PoC。

### Windows 打包版角色无法启动 / Job launcher 失败

- 检查 `%TEMP%\anvil-sandbox-launcher.log` 是否有 `pywin32 unavailable` 或
  `job setup failed`；安装 `pywin32`（或后端 `windows` extra）后重启。
- 源码/pip 安装（v1.68.1+）以**绝对脚本路径**启动
  `anvil/sandbox/launcher.py`，任务 cwd 和金丝雀 probe cwd 里不再需要能
  import `anvil`。若日志仍出现
  `ModuleNotFoundError: No module named 'anvil'`，说明跑的是旧版本
  （`python -m anvil.sandbox.launcher`），优先升级到 v1.68.1。
- 旧版本临时绕过（仅限源码/Python 安装）：让后端包可被 import，例如
  `pip install -e dev/backend`，或在启动 anvil 前把 `dev/backend` 加入
  `PYTHONPATH`，然后重启服务。冻结包不适用这一绕过。
- 冻结（PyInstaller）打包版没有独立的 launcher 脚本，会明确报
  「打包版 launcher 尚未支持，请使用源码/Python 安装」，不会静默再起一个
  server。该路径需要专用 launcher exe；在 Windows QA 机验证修复前不要升级
  生产 Windows 实例。
- Job Object 建立失败会降级为普通子进程：没有进程树/内存/进程数限制，也没有
  Windows 资源采样。此时应停止角色执行，不要假定 standard 档仍有资源隔离。

### 沙箱 HOME 重定向后 Claude/Codex 登录态丢失

- 任务 run 的 `HOME` 指向 `<workspace>/.anvil/home`，宿主 `~/.claude` / `~/.codex`
  不再可见。
- **Codex（v1.72.1+）**：Anvil 会把宿主 `CODEX_HOME`（未设置时取
  `%USERPROFILE%\.codex` / `$HOME/.codex`）作为路径透传给沙箱子进程；只透传路径，
  不复制 `config.toml` / `auth.json`。目录不存在时不会设置 `CODEX_HOME`，否则 Codex
  会直接报错。`CODEX_API_KEY` / `CODEX_ACCESS_TOKEN` 继续继承。
- **Windows v1.68.4+（推荐给 settings 用户）**：如果 Claude Code 的网关/token
  配置写在宿主 `%USERPROFILE%\.claude\settings.json` / `settings.local.json` 的
  `env` 里，后端不需要再设环境变量；Anvil 会直接读取并桥接
  `ANTHROPIC_*`、`CLAUDE_CODE_OAUTH_TOKEN`、`API_TIMEOUT_MS` 等到沙箱 Claude
  子进程。`settings.local.json` 覆盖 `settings.json`。只要后端与 Claude Code 用
  同一个 Windows 用户启动即可。v1.68.4 兼容 UTF-8 BOM。
- 也可以在启动后端的终端显式设置持久网关凭证（`ANTHROPIC_BASE_URL`、
  `ANTHROPIC_AUTH_TOKEN` / `ANTHROPIC_API_KEY` / `CLAUDE_CODE_OAUTH_TOKEN`）；
  显式 env 原样透传且优先级最高。会话级 `http://127.0.0.1:<port>` 本地代理会随
  会话失效，不建议写死给后端长期用。
- 没有代理/API env 时，才回退到读取
  `%USERPROFILE%\.claude\.credentials.json`（或 `CLAUDE_CONFIG_DIR\.credentials.json`）
  的 `claudeAiOauth.accessToken`，注入 `CLAUDE_CODE_OAUTH_TOKEN`。
- 策略 digest 含环境契约版本，升级后旧 canary 缓存会自动失效并重跑一次。
- 仍然报 `Not logged in` 时：确认宿主的本地代理已启动、settings 文件路径与启动
  后端的是同一个 Windows 用户；`127.0.0.1` 代理只在 Windows 宿主可用（WSL 严格档
  内需要换 host 网关地址）。`host-unsafe` 可临时恢复旧行为。
- **宿主 Codex 会话标记**：`CODEX_SESSION_ID`、`CODEX_THREAD_ID`、
  `CODEX_TOOL_CALL_ID`、`CODEX_CI`、`CODEX_SANDBOX*`、`CODEX_PERMISSION_PROFILE`
  不会传给子 CLI；需要额外清洗时设置 `ANVIL_SANDBOX_STRIP_ENV`（逗号/空白分隔）。
- **“Registered Core” 不是环境变量**：它是 Windows sandbox-service 对已注册包身份
  的措辞，没有同名宿主变量可清洗。Windows desktop app 沙箱后无法执行 shell 对应
  openai/codex issue #62397；v1.72.1+ 的 Codex 派发使用
  `--dangerously-bypass-approvals-and-sandbox`，若仍失败请提供真机 `codex --version`
  与父进程环境。
- 安全边界：token 会进入沙箱环境，standard Windows 不是文件/网络安全边界；不可信
  代码必须走 WSL 严格档。
- 角色会话 transcript 迁移失败时会自动改用 CIC 新会话，不会直接失败 run；审计出现
  `sandbox.session_unavailable` 属预期。

### PoC 作业 `failed` 且 `failure_reason=sandbox_timeout/resource_*`

- `sandbox_timeout`：作业超时（spec `resources.timeout_seconds` 或单命令超时）已杀树。
- `sandbox_resource_rss/pids/disk`：supervisor 超限杀树；调大 spec 资源或缩小输入。
- `sandbox_build_failed`：prepare/build 阶段非零退出；看 `anvil poc logs <JOB>`。
- `sandbox_expectation_failed`：`expect` 与实际 exit/signal/stdout 不符；PoC 需要预期
  崩溃时写 `{"phase":"run","signal":"SIGSEGV"}`。
- 以上失败都不自动重试；修正后新建作业。

### MCP 探针失败但命令在宿主可运行

- v1.60 探针在 standard 沙箱内启动，`HOME/TMP` 指向临时 prober 目录；依赖宿主
  `~/.claude`、宿主绝对路径写权限或网络的 MCP server 需要显式配置或在
  `host-unsafe` 下排查。
- 探针失败不会影响角色主流程；检查 `data/sandbox/probes` 是否有残留（正常应被清理）。

---

## 验收检查与判定（v1.62）

v1.62 的验收证据只由引擎产生：scope 提交结构化切片 spec 后，引擎在 base 上跑红、
verify 上跑绿，decide 逐项记录 `met / unmet / n.a.`。常见 409/失败与处理：

### `slice_spec_required`

- 原因：slice scope 步骤没有提交 `--slice-spec-file`，或 replan 后尚未重新提交 spec。
- 处理：用 `anvil step submit <wf> <scope-step> --slice-spec-file spec.json` 重新提交。
  spec 顶层字段：`acceptance`、`seam`、`out_of_scope`、`contract`、`deliverables`、
  `stubs`；每个验收项需要稳定的 `id`、`kind`、`criterion` 与结构化 `verification`。

### `slice_spec_unlockable`

- 原因：spec 结构可解析但无法锁定。最常见是 `command` 验收项没有声明断言失败
  `exit_code`（或既无 `cmd` 也无 `argv`）。
- 处理：按错误指出的 `acceptance[i]` 补 `verification.exit_code` 与 `cmd`/`argv`；
  test 项需提供 `verification.pytest.paths`；file_assert 需提供 `verification.path`。
  `manual` 项不需要引擎执行，但必须能被 decide 判定。

### `lock_violation` / `lock_scope_conflict`

- 原因：execute 改动了锁定集合（测试文件、运行器配置段、独立 runner 配置、测试依赖组、
  stub 签名），或在检查目录新增文件；`lock_scope_conflict` 表示该片 `scope_paths`
  与锁定集合相交。
- 处理：execute 只填实现，不改签名、测试与配置。范围/验收确需调整时走
  `anvil step replan`，不要直接改文件绕过锁定。stub 签名变化按 AST 哈希检测；
  只改函数体不改签名是允许的。

### `verdict_unknown` / `acceptance_unmet`

- 原因：decide 通过时仍有验收项状态为 `unknown` 或 `unmet`。`unknown` 通常是引擎
  test/command/file_assert 项没有拿到绿跑结果（检查未跑、harness 错误或环境不一致）；
  `unmet` 是引擎明确判定未满足，或 manual 项被判 `unmet`。
- 处理：先看 `anvil check result <JOB>` 与 `anvil workflow ledger <wf> --json`，
  区分“检查没跑起来”和“真的没过”。manual 项补 `--verdicts-file`；
  引擎项不能手工覆盖，需要先让绿跑成功。确需改验收口径走 `step replan`。

<a id="strict-risk-review"></a>
### 严格任务无法确认或出现 `risk_controls` 提示

`strict_answers_required` 表示本次澄清缺少能关联到题号的有效答复。请在会话里让 Cindy 按缺失维度补问，再在问题卡内作答。简报还需填写 constraints、risks、acceptance。历史未分类的问题保留原记录。已经确认的旧简报保持可读，升级不会改写正在执行的工作流。

新确认的严格简报按 risks 的顺序从 1 编号。每项风险至少落到一个静态执行步骤或循环体步骤。在对应步骤填写以下字段，系统把处置写入执行指令。编号、触发条件、处置和剩余风险都会校验。各项内容是否符合本次人工决定，仍需在审批时核对。

```json
{
  "risk_controls": [
    {
      "risk_ref": 1,
      "trigger": "达到简报约定的时长上限",
      "action": "保存已完成清单和断点，暂停并请求人工决定是否续跑",
      "residual": "尚未完成的部分不能计为通过，交付可能延期"
    }
  ]
}
```

### 切片前发现 `acceptance_refs` 越界

数字和数字字符串都从 1 开始，只引用所在步骤自己的验收。跨步骤用验收原文，简报编号写入 `brief_refs`。先确认报错属于既有循环定义还是本次切片新增的内容。若只涉及本次提交，修改计划后再提交即可。

如果已批准的循环定义含有悬空编号，保留已有计划文件，暂停重复提交。尚未提交切片计划、未生成 Cycle 时，可由规划者先预览原地修订。下面假设 S2 的 review 有两条验收，原列表为 ["1","2","3"]。

```json
{
  "rationale": "移除 review 的越界验收编号",
  "intent": {
    "repair_acceptance_refs": [
      {"loop_step_id": "S2", "logical_step_id": "review", "acceptance_refs": ["1","2"]}
    ]
  }
}
```

运行 `anvil workflow revise <工作流ID> --file revision.json --preview`。预览通过后去掉 `--preview` 提交，等待人工批准。修正生产者时在同一条记录中指定 `requirement_id`。原有效引用必须保留，不允许混入角色或步骤变更。

已有完整修订待审批时先处理该草案。完整修订会重启执行，审批前先核对工作目录和计划文件。原地修订保留执行编号，写入新的审批版本。两种方式都要重新验证计划。原步骤已因唤醒预算耗尽而失败时，原地修订不会自动重置预算，仍需人工处理失败步骤。

### `brief coverage`（草案创建/编辑/审批 409）

- 原因：任务有已确认简报，但某条 acceptance 没有被任何静态步骤 / loop 阶段 /
  step-level loop body 的出口准则覆盖，也没有在草案根级 `deferred` 写明理由。
- 处理：让 Cindy 把该验收映射到 step/loop 阶段的 `acceptance`（原文或 `brief_refs`
  序号），或在草案根级写 `deferred:[{acceptance|ref, reason}]`。模板直接套用时，
  human 可以 `acknowledge_uncovered=true` 明确越过；agent 草案不能自带该标记。
- 注意：切片计划不回看简报；不要要求切片角色引用简报。

### `plan_gate_blocked`

- 原因：`plan_slices` 人工门开启时，评审包缺 `slices` 列表，或 Brief 覆盖矩阵校验
  未通过（有 Brief acceptance 既未被切片覆盖也未被显式 deferred，或 non-goals 与
  out-of-scope/scope_paths 冲突）。
- v1.65.0：覆盖来源包括 workflow 层（静态步骤 / loop 阶段的出口准则，
  `source=workflow`）与草案根级 `deferred`；human 在模板套用时明确知会的缺口显示为
  `source=acknowledged`。
- 处理：补齐 `plan_json` 的切片与 `deferred` 理由，重新提交 plan；若简报应由 Cindy
  在 workflow 层覆盖，驳回草案让其补充 step/loop 阶段的 acceptance，而不是让切片
  回引简报。

### `replan_weakening_requires_human` / `replan_limit_escalated`

- `replan_weakening_requires_human`：这次 replan 删除了检查、把检查降为 `manual`，
  或修改断言但没有新的红证据。必须由 human 批准（`--approve` 或 human 身份）。
- `replan_limit_escalated`：同一片已经 replan 过一次；第二次必须人工批准。
- 处理：提供新的 `--red-evidence <job-id>` 证明断言仍成立，或由 human 确认弱化。
  replan 后 scope 与下游回到 `pending`，必须重新提交 spec 并重跑红校验。

### 检查作业失败 `failure_reason`

| `failure_reason` | 含义 | 处理 |
|---|---|---|
| `check_failed` | 断言失败（exit 非 0 且不是 harness 错误） | 目标行为未满足；正常红/失败 |
| `check_signal` | 被信号终止 | 看 `anvil check logs <JOB>`；崩溃/OOM/外部 kill |
| `check_timeout` | 超时 | 调大 spec 超时或缩小检查范围；超时不算合法红 |
| `check_error` | harness/执行错误（导入、收集、用法、环境） | 修检查或环境，不消耗 fix 预算 |

### `collected_count_regressed`

- 原因：绿跑收集到的测试数少于红跑基线，或新增了 skip（pytest 退出码 0 也判失败）。
  常见于删测试、`importorskip` 静默跳过、改 pytest 配置或插件未加载。
- 处理：恢复测试或显式声明所需插件（spec 中 `verification.pytest.plugins`）；
  不要通过减少测试数让检查“变绿”。

### 环境/依赖不匹配

- 绿跑前引擎要求基础环境哈希（镜像 digest、runner 命令、环境变量）与红跑一致；
  不一致时拒绝绿跑、该检查保持 `unknown`。先确认两次运行使用同一镜像/runner/环境变量。
- 生产依赖变化会记录 delta 并在 base 代码 + 新依赖集上重跑反事实检验：
  变成通过 → 检查失效；变成 harness 错误 → 升级人工。
- 测试依赖闭包变化（`dependency_test_closure_changed`）与 `pytest11` entry point
  变化会升级人工；不要当作普通通过。

### HTTP 429（检查作业队列配额）

- 原因：该任务的检查作业排队/运行数达到配额上限。
- 处理：等现有作业结束，或 `anvil check cancel <JOB>` 取消不再需要的作业；
  不要并发刷单。429 是临时状态，不是检查失败。
