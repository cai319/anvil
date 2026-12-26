# Anvil · 在本机组织多个 AI 角色协作

把一个任务交给 Anvil，和规划助理 Cindy 确认目标，再让开发、测试和评审各自负责一段工作。你可以随时查看谁在做什么、哪一步在等你，以及交付结果经过了哪些验证。

[安装](#install) · [第一个任务](#first-task) · [更新](#frontend-upgrade) · [卸载](#uninstall) · [使用手册](docs/guide.md) · [发布说明](docs/releases.md) · [English](docs/quickstart-en.md)

![以订单导出为例，开发与测试设计可并行，独立验收等待两项完成，最后由用户评审](docs/demo/overview.svg)

## 什么时候用 Anvil

如果一项工作需要反复把需求、文件和反馈从一个 AI 会话搬到另一个会话，Anvil 可以把这些交接放进同一个工作流。它面向**单机、单用户**，复用你已有的命令行 AI 工具。你可以给不同角色选择不同工具和模型。

| 你关心的问题 | 在 Anvil 里怎么做 |
| --- | --- |
| AI 理解的目标和我一样吗？ | Cindy 先询问范围和验收标准。你确认简报、审核分工，再开始执行。 |
| 哪些决定必须由我做？ | 简报确认、工作流草案审批和最终评审属于 L1 门禁。只有你能批准，角色不能代签。 |
| 哪些工作能同时做？ | 在工作流里画出依赖。独立步骤可在并发限额内并行，有依赖的步骤等待上游完成。 |
| 如何判断交付是否合格？ | 给步骤写明验收条件，让独立角色复核。打开交付件、检查结果和问题板，必要时要求返工。 |
| 总要盯着每个会话吗？ | 收件箱集中呈现需要你决定的事项。任务页保留上下文，遇到异常再查询运行日志。 |
| 下次能复用什么？ | 保存工作流模板，让角色保留自己的指令与记忆。把确认过的项目约定整理成频道知识。 |

### 看一次真实的编辑操作

下面用虚构的订单项目演示模板编辑器。开始时右侧配置整套工作流。依次点选四个步骤，右侧跟随切换负责人、任务指令和验收条件。最后一步依赖开发与测试设计两条分支。

![Anvil 模板编辑器录屏，依次选中确定范围、实现导出、设计用例和独立验收](docs/demo/editor.gif)

[查看高清静帧](docs/demo/editor.png) · [交互演示源文件](docs/demo/workflow-collaboration-demo.html)（下载后用浏览器打开，可切换工作流和委派视图）

<a id="install"></a>
## 从源码安装

准备 Git、Python 3.11 或更高版本、Node.js（推荐 22.22.2 或更高的 22.x）和 npm。先安装并登录至少一种运行时，例如 Claude Code、Codex CLI 或 Gemini CLI。在终端确认对应工具能独立完成一次对话。

**使用边界**　任务状态、角色文件和日志默认保存在本机。调用外部模型时，所选工具可能向服务商发送上下文并产生费用。首次试用建议使用不含密钥的示例项目。Windows 的进程限制不能提供完整的文件和网络隔离，请仅运行可信内容。

已下载源码可直接打开仓库根目录。首次克隆可执行以下命令。

```sh
git clone https://github.com/cai319/anvil.git
cd anvil
```

### macOS / Linux

```sh
cd dev
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r backend/requirements.txt
python -m pip install -e agentcli
npm --prefix frontend ci --include=dev
npm --prefix frontend run build
cd backend
python run_server.py
```

### Windows PowerShell

```powershell
cd dev
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r backend\requirements.txt
python -m pip install pywin32
python -m pip install -e agentcli
npm --prefix frontend ci --include=dev
npm --prefix frontend run build
cd backend
python run_server.py
```

安装了其他受支持的 Python 版本时，按本机版本调整 `py -3.11`。Windows 优先使用原生 CLI 可执行文件，避免命令脚本转发时破坏中文参数。

### 配对并验证

1. 保持服务终端运行，打开 [本机工作台](http://127.0.0.1:7317)。首次配对按提示输入本机令牌，默认保存在仓库根目录的 `data/auth-token`。请勿分享令牌或把服务直接暴露到公网。
2. 另开终端，从仓库根目录进入 `dev`，再次执行上面对应平台的虚拟环境激活命令，然后运行以下命令。

```sh
anvil init
anvil whoami --json
anvil task list
```

3. 确认命令能返回身份和任务列表，首次使用列表可以为空。打开「运行时」确认至少一项就绪，再到「角色工坊」确认 Cindy 绑定了可用的运行时。新安装只有 Cindy，其他角色可按需创建。

<a id="first-task"></a>
## 试跑第一个任务

打开「任务大厅 → 新建任务」，输入下面这段需求。这个例子只使用虚构数据，不需要连接真实订单系统。

> 请用 5 条虚构订单做一个能在本机打开的网页。支持按状态筛选，把筛选结果导出为 CSV。保留中文和含逗号的商品名，不导出客户联系方式。请交付页面、示例文件和测试结果，并由另一个角色独立核对。

1. **确认范围**。派发后查看 Cindy 的问题，明确空结果如何处理。检查简报中的验收条件，确认后再规划。
2. **检查分工**。缺少角色时，先审阅角色建议。工作流草案就绪后，从收件箱打开提案，检查步骤与依赖。若有「决策与复核」，可先调整负责人和核对时机，再一起批准。
3. **跟踪执行**。在任务页切换「会话」和「工作流」。点击步骤看当前负责人和进度。遇到需要决策的事项，按卡片提示处理。
4. **验收结果**。下载交付件，用相同筛选条件核对导出行数，再检查中文、逗号和隐私字段。若有偏差，在评审中写明复现方法和预期结果。

实际分工由简报、可用角色和你的审批决定。也可以用同样的方法组织文档整理、功能开发、游戏原型、测试设计与回归验证。

## 日常使用

| 想做什么 | 入口 |
| --- | --- |
| 切换紧凑清单与混合看板 | 侧栏「显示风格」，偏好保存在当前浏览器 |
| 设置角色、模型、工具与权限 | 「角色工坊」和「运行时」 |
| 复用工作流 | 「工作流模板」，选步骤看局部，点画布空白处返回整体 |
| 核对技术争议、分配独立复核 | 任务详情 → [决策与复核](docs/v1.89/QUALITY_REVIEWS.md) |
| 跟踪一次性或循环计划 | 「提醒」，一次性计划触发后移除，可查触发记录 |
| 排查卡住、失败或异常唤醒 | 「运行日志」手动查调度和异常，「治理 → 审计日志」查操作 |

<a id="frontend-upgrade"></a>
## 更新与停止

**先备份，再更新。** 等正在执行的工作结束，在服务终端按 Ctrl+C。停止后端会中断活跃角色进程。停止后完整备份 `data/` 和自定义数据目录，另存需要的交付件、配置和日志。已有数据库请先看[发布说明](docs/releases.md)和[迁移要求](docs/operations.md)，旧库可能需要离线转换。不要用两个服务同时打开同一份数据。

更新源码后，在已激活虚拟环境的 `dev` 目录重新执行依赖安装命令。前端从仓库根目录执行以下步骤。

```sh
cd dev/frontend
npm ci --include=dev
npx tsc --noEmit
npm run rebuild
```

使用上面的启动命令重新启动后端。浏览器仍显示旧内容时，按 Ctrl+Shift+R 或 Cmd+Shift+R 强制刷新。

| 常见问题 | 先检查 |
| --- | --- |
| 找不到 `@testing-library/react` 或 `@testing-library/dom` | 类型检查包含测试文件。重新安装开发依赖，确认成功后再构建。[前端依赖排查](docs/troubleshooting.md#frontend-deps) |
| 运行时显示缺失 | 在启动后端的终端检查 CLI 路径和登录状态，重开终端后重新扫描 |
| Web 显示 401 | 核对当前服务的数据目录，在本机重新配对 |
| 启动时提示数据库不兼容 | 保留原库并停止重试，先阅读[离线迁移指南](docs/migration-v1.8x.md) |

<a id="uninstall"></a>
## 卸载

1. **停止服务**。在后端和自行启动的前端开发终端分别按 Ctrl+C。退出虚拟环境可运行 `deactivate`。
2. **保留数据卸载**。从文件管理器删除本项目的 `dev/.venv`、`dev/frontend/node_modules` 和 `dev/frontend/dist`。按上述方式安装的 Anvil CLI 随虚拟环境移除。保留仓库内的 `data/`，或先将完整备份移到仓库之外再删除源码目录。
3. **彻底清理**。确认备份可用且不再需要历史后，才删除本项目的 `data/`、`log/` 和源码目录。另检查自定义运行时目录，macOS/Linux 默认为 `~/.config/Anvil/runtimes`，Windows 为 `%APPDATA%\Anvil\runtimes`。只清理本实例独占的文件。若设置过 `ANVIL_DATA_DIR` 或 `ANVIL_USER_RUNTIMES_DIR`，以实际路径为准。

卸载 Anvil 不会注销或卸载你单独安装的模型 CLI。需要移除浏览器中的配对信息时，清除本机工作台对应站点的数据。

## 深入阅读

- [使用与配置手册](docs/guide.md) · [故障排查](docs/troubleshooting.md) · [备份与运维](docs/operations.md)
- [CLI 命令](docs/cli-reference.md) · [API 参考](docs/api-reference.md) · [环境变量与功能开关](docs/CONFIG.md)
- [开发指南](dev/README.md) · [系统架构](docs/ARCHITECTURE.md) · [状态机](docs/state-machine.md) · [版本发布说明](docs/releases.md)

维护者 ikaruga · 基站平台安全测试团队
