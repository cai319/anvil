"""Anvil CLI: task commands (list/create/claim/submit/mention/deliverable...)."""
from __future__ import annotations

import json
import sys

import typer

from .common import (
    app,
    _call_via_entry as _call,
    _emit,
    _read_text_file,
    _usage_error,
    AGENT_SLUG,
    DEFAULT_TASK,
)
from .epilogs import (
    TASK_EPILOG,
)

@app.command("task",
              help="任务操作入口（动作与示例见下方）。",
              epilog=TASK_EPILOG,
              short_help="任务：列表/创建/认领/评论/提交/派遣/知识")
def task_cmd(
    action: str = typer.Argument("list"),
    target: str = typer.Argument(None),
    body: str = typer.Argument(None),
    type_: str = typer.Option(None, "--type", help="list 过滤：任务类型",
                              rich_help_panel="查询 / 创建"),
    tag: str = typer.Option(None, "--tag", help="list 过滤：标签",
                            rich_help_panel="查询 / 创建"),
    tags: str = typer.Option(None, "--tags", help="create：标签（逗号分隔）",
                             rich_help_panel="查询 / 创建"),
    repo: str = typer.Option(None, "--repo", help="create：主知识主题（知识 repo 名）",
                             rich_help_panel="查询 / 创建"),
    source_repo: str = typer.Option(
        None, "--source-repo", help="create：任务数据来源 Git 仓库（可选，不是知识 repo）",
        rich_help_panel="查询 / 创建"),
    workspace: str = typer.Option(None, "--workspace", help="create：频道/workspace id",
                                  rich_help_panel="查询 / 创建"),
    base_branch: str = typer.Option(None, "--base-branch", help="create：基线分支",
                                    rich_help_panel="查询 / 创建"),
    plan_first: bool = typer.Option(False, "--plan-first",
                                    help="create：先由 planner 规划",
                                    rich_help_panel="查询 / 创建"),
    issue_board: bool = typer.Option(False, "--issue-board",
                                     help="create：启用问题板（仅 human）",
                                     rich_help_panel="查询 / 创建"),
    planner: str = typer.Option(None, "--planner", help="create：planner 角色",
                                rich_help_panel="查询 / 创建"),
    knowledge_repos: str = typer.Option(
        None, "--knowledge-repos", help="create：知识仓库（逗号分隔；人工指定会加锁）",
        rich_help_panel="查询 / 创建"),
    parent: str = typer.Option(None, "--parent", help="父任务 id（create 子任务）",
                               rich_help_panel="查询 / 创建"),
    parent_step: str = typer.Option(
        None, "--parent-step",
        help="create：父 workflow step id（委派工单必须带）",
        rich_help_panel="查询 / 创建"),
    acceptance: str = typer.Option(
        None, "--acceptance",
        help="create：验收标准，分号分隔",
        rich_help_panel="查询 / 创建"),
    scope_paths: str = typer.Option(
        None, "--scope-paths",
        help="create：范围路径，逗号分隔",
        rich_help_panel="查询 / 创建"),
    due_at: str = typer.Option(
        None, "--due-at",
        help="create：委派截止时间，ISO8601（如 2026-12-01T18:00:00+08:00）",
        rich_help_panel="查询 / 创建"),
    artifact_step: str = typer.Option(
        None, "--artifact-step",
        help="create/delegation-request：被修复产物的步骤 id（如 S2）",
        rich_help_panel="查询 / 创建"),
    blocking_step: str = typer.Option(
        None, "--blocking-step",
        help="create/delegation-request：被阻塞的步骤 id（默认=父 step）",
        rich_help_panel="查询 / 创建"),
    reason: str = typer.Option(
        None, "--reason",
        help="create/delegation-request：委派原因/血缘说明；"
             "delegation-withdraw/delegation-accept-covered：收口原因（写入审计）；"
             "clarify --resolve：收束原因（写入审计）",
        rich_help_panel="查询 / 创建"),
    ttl: int = typer.Option(
        None, "--ttl",
        help="artifact-sync/delegation-request：委派截止秒数（转成 due_at；"
             "artifact-sync 默认 86400）",
        rich_help_panel="查询 / 创建"),
    template: str = typer.Option(
        None, "--template",
        help="create/delegation-request/artifact-sync：委派模板（artifact-sync）",
        rich_help_panel="查询 / 创建"),
    title: str = typer.Option(None, "--title", help="create：任务标题",
                              rich_help_panel="查询 / 创建"),
    description: str = typer.Option(None, "--description", help="create：任务描述",
                                    rich_help_panel="查询 / 创建"),
    assignee: str = typer.Option(None, "--assignee",
                                 help="create：单负责人角色",
                                 rich_help_panel="查询 / 创建"),
    assignees: str = typer.Option(None, "--assignees",
                                  help="create/assign：团队角色（逗号分隔；assign 仅限现有角色）",
                                  rich_help_panel="查询 / 创建"),
    on: str = typer.Option(None, "--on", help="block：依赖的任务 id",
                           rich_help_panel="执行 / 协作"),
    to: list[str] = typer.Option([], "--to",
                                 help="mention/dispatch：目标角色或 human（写给 human 时"
                                      "用平实、自包含的说明：诉求/背景/选项/交付件/下一步）。"
                                      "mention 可重复 --to 一次发给多个收件人，不按逗号拆分",
                                 rich_help_panel="执行 / 协作"),
    cycle_id: str = typer.Option(
        None, "--cycle-id",
        help="mention/dispatch：来源迭代（cycle）canonical id",
        rich_help_panel="执行 / 协作"),
    slice_id: str = typer.Option(
        None, "--slice-id",
        help="mention/dispatch：来源 slice 的 canonical id",
        rich_help_panel="执行 / 协作"),
    loop_item_id: str = typer.Option(
        None, "--loop-item-id",
        help="mention/dispatch：来源 loop 实例的 canonical id",
        rich_help_panel="执行 / 协作"),
    logical_step_id: str = typer.Option(
        None, "--logical-step-id",
        help="mention/dispatch：来源逻辑步骤的 canonical id",
        rich_help_panel="执行 / 协作"),
    context_mode: str = typer.Option(
        None, "--context-mode",
        help="mention/dispatch：auto|reuse|switch|dispatch（默认 auto；"
             "显式覆盖自动路由）",
        rich_help_panel="执行 / 协作"),
    decision: bool = typer.Option(
        False, "--decision",
        help="mention：正式 L1 人工决策门禁（仅 workflow slice run 中的执行角色，"
             "必须单独 --to human；可附 anvil-questions 块，无块生成通用回复卡；"
             "永不降级；人类/非 slice run 调用返回 400）",
        rich_help_panel="执行 / 协作"),
    need_reply: bool = typer.Option(
        False, "--need-reply",
        help="mention：仅真实 gating 的 L2 求助（不可逆/高风险/验收口径冲突）"
             "才需要人类文字回复；执行期非 gating 求助会走角色协商/本地重试/通知，"
             "不生成阻塞待办；进度与确认不要加。",
        rich_help_panel="执行 / 协作"),
    notify: bool = typer.Option(
        False, "--notify",
        help="mention：显式标记仅通知（默认行为；不能与 --need-reply/--decision 同用）",
        rich_help_panel="执行 / 协作"),
    park_run: bool = typer.Option(
        False, "--park",
        help="mention：发送方 run 继续停住等待（草案/审批就绪但不需要文字回复时用；"
             "简报确认/草案审批/最终评审/真实风险门是 L1 human-only）",
        rich_help_panel="执行 / 协作"),
    reply_to: str = typer.Option(
        None, "--reply-to",
        help="mention：答复某条 slice 级人工决策的 decision_id（human 可用；"
             "不传时仅在唯一 pending 时自动匹配）",
        rich_help_panel="执行 / 协作"),
    request_id: str = typer.Option(
        None, "--request-id",
        help="mention：答复某条 @ 请求的 request_id（角色收到的 @ 提示里带有）；"
             "精确结算该请求并回到请求方提问时的上下文。",
        rich_help_panel="执行 / 协作"),
    mention_id: str = typer.Option(
        None, "--mention-id",
        help="mention-edit/mention-withdraw：要修改或撤回的 @human 提及 activity id"
             "（仅作者可操作，且仅在该提及仍 live、无人类回应时有效）",
        rich_help_panel="执行 / 协作"),
    summary: str = typer.Option(
        None, "--summary",
        help="submit：摘要（结论 + 交付件清单；让非技术读者看懂；涉及交付件时"
             "逐项写性质/内容简介/绝对路径）",
        rich_help_panel="执行 / 协作"),
    feedback: str = typer.Option(
        None, "--feedback",
        help="delegation-reject：打回原因",
        rich_help_panel="执行 / 协作"),
    for_step: str = typer.Option(
        None, "--for-step",
        help="note：该备注面向的未来步骤 id",
        rich_help_panel="执行 / 协作"),
    file: str = typer.Option(
        None, "--file",
        help="clarify：任务简报 JSON；comment/mention/dispatch：消息正文文件"
             "（自动识别 UTF-8/UTF-16/GBK，Windows 上优先用此通道）",
        rich_help_panel="执行 / 协作"),
    resolve: str = typer.Option(
        None, "--resolve",
        help="clarify：按问题 id 收束已答复的澄清问题（需 --folded-into）；"
             "blocking 问题需已有 human 回答或 human 编辑依据",
        rich_help_panel="执行 / 协作"),
    folded_into: str = typer.Option(
        None, "--folded-into",
        help="clarify --resolve：收束结论落入的简报内容字段（如 acceptance、"
             "constraints、risks；也接受 JSON 对象）",
        rich_help_panel="执行 / 协作"),
    criteria_file: str = typer.Option(
        None, "--criteria-file",
        help="comment：slice 细化准则 JSON（entry/acceptance）；内部存储，"
             "不要写进可见正文",
        rich_help_panel="执行 / 协作"),
    message: str = typer.Option(None, "--message", "-m",
                                help="comment/mention：正文（等价位置参数 body）",
                                rich_help_panel="执行 / 协作"),
    message_file: str = typer.Option(
        None, "--message-file",
        help="comment/mention/dispatch：从文件读取正文（同 --file；保留为显式别名）",
        rich_help_panel="执行 / 协作"),
    stdin_input: bool = typer.Option(
        False, "--stdin",
        help="comment/mention/dispatch：从标准输入按 UTF-8 读取正文"
             "（配合 `Get-Content -Encoding UTF8 ... | anvil task mention --stdin`）",
        rich_help_panel="执行 / 协作"),
    paths: str = typer.Option(None, "--paths", help="claim：认领范围路径（逗号分隔）",
                              rich_help_panel="执行 / 协作"),
    force: bool = typer.Option(False, "--force",
                               help="delete 强制；comment/mention 知情越过 held",
                               rich_help_panel="执行 / 协作"),
    expect_activity: int = typer.Option(None, "--expect-activity",
                                        help="Held Draft：发送时依据的最新活动 id",
                                        rich_help_panel="执行 / 协作"),
    kind: str = typer.Option(None, "--kind", help="knowledge-write：知识类型",
                             rich_help_panel="任务知识"),
    tldr: str = typer.Option(None, "--tldr", help="knowledge-write：一句话摘要",
                             rich_help_panel="任务知识"),
    fields: str = typer.Option(None, "--fields", help="knowledge-write：字段 JSON",
                               rich_help_panel="任务知识"),
    knowledge_id: str = typer.Option(None, "--id",
                                     help="knowledge-delete：知识 id；deliverable update/remove：交付件 id",
                                     rich_help_panel="任务知识"),
    deliverable_path: str = typer.Option(
        None, "--path", help="deliverable add/update：文件或产物路径",
        rich_help_panel="交付件"),
    deliverable_url: str = typer.Option(
        None, "--url", help="deliverable add/update：URL（kind=url）",
        rich_help_panel="交付件"),
    task_opt: str = typer.Option(
        None, "--task", help="deliverable：任务 id（默认位置参数或 $ANVIL_TASK_ID）",
        rich_help_panel="交付件"),
    finding: str = typer.Option(
        None, "--finding",
        help="deliverable add/update：关联到该任务的 finding id",
        rich_help_panel="交付件"),
    no_finding: bool = typer.Option(
        False, "--no-finding",
        help="deliverable update：清空 finding 关联（交付件回到任务页）",
        rich_help_panel="交付件"),
    include_subtasks: bool = typer.Option(False, "--include-subtasks",
                                         help="knowledge-list：包含直接子任务知识",
                                         rich_help_panel="任务知识"),
    json_out: bool = typer.Option(False, "--json", help="输出 JSON",
                                  rich_help_panel="输出"),
):
    """anvil task <list|show|delegations|create|assign|reviewers|claim|unclaim|heartbeat|submit|comment|mention|mention-edit|mention-withdraw|clarify|dispatch|delegation-requests|delegation-request|delegation-consume|artifact-sync|delegation-accept|delegation-accept-covered|delegation-withdraw|delegation-reject|cancel|reopen|delete|block|archive|unarchive|knowledge-list|knowledge-write|knowledge-delete|deliverable> …"""
    tid = target or DEFAULT_TASK
    needs_target = {"show", "delegations", "delegation-list", "note",
                    "claim", "unclaim", "heartbeat", "submit", "comment", "mention",
                    "mention-edit", "mention-withdraw",
                    "dispatch", "delegation-accept", "delegation-accept-covered",
                    "delegation-withdraw", "delegation-reject",
                    "delegation-requests", "delegation-request",
                    "delegation-consume", "artifact-sync",
                    "cancel", "reopen", "delete", "block", "assign", "reviewers",
                    "archive", "unarchive", "knowledge-list", "knowledge-write",
                    "knowledge-delete", "clarify"}
    if action in needs_target and not tid:
        _usage_error(
            f"task {action} 需要任务 id",
            "传入 <id>，或设置 ANVIL_TASK_ID；例如 `anvil task show T-0001`。")
    if message is not None and action not in (
            "comment", "mention", "mention-edit", "dispatch"):
        _usage_error(
            f"task {action} 不支持 --message",
            "comment/mention/mention-edit 用位置参数或 --message；submit 用 --summary；"
            "create 用 --description。运行 `anvil task -h` 查看示例。")
    message_channel = action in ("comment", "mention", "mention-edit", "dispatch")
    message_path = message_file or (file if message_channel else None)
    if (message_path or stdin_input) and not message_channel:
        _usage_error(
            f"task {action} 不支持 --file/--message-file/--stdin",
            "comment/mention/dispatch 可用文件或 stdin；clarify 用 --file 传简报 JSON。")
    provided = [
        name for name, value in (
            ("位置参数", body is not None),
            ("-m/--message", message is not None),
            ("--file/--message-file", bool(message_path)),
            ("--stdin", stdin_input),
        ) if value
    ]
    if len(provided) > 1:
        _usage_error(
            f"消息来源只能选一个，当前同时给了：{'、'.join(provided)}",
            "正文、-m、--file/--message-file、--stdin 四选一。")
    if stdin_input:
        try:
            body_text = sys.stdin.buffer.read().decode("utf-8-sig")
        except UnicodeDecodeError:
            _usage_error(
                "--stdin 不是合法 UTF-8",
                "在 PowerShell 中先设置 $OutputEncoding 和 "
                "[Console]::OutputEncoding 为 UTF-8，再用 "
                "`Get-Content -Raw -Encoding UTF8 <file> | anvil task mention ... --stdin`。")
    elif message_path:
        body_text = _read_text_file(message_path)
    else:
        body_text = body if body is not None else message
    method, path, payload = "GET", "/api/v1/tasks", None
    params = None
    if action == "list":
        params = {k: v for k, v in (("type", type_), ("tag", tag),
                                    ("parent_id", parent)) if v}
    elif action == "show":
        method, path = "GET", f"/api/v1/tasks/{tid}"
    elif action in ("delegations", "delegation-list"):
        method, path = "GET", f"/api/v1/tasks/{tid}/delegations"
    elif action in ("delegation-requests", "delegation-request-list"):
        method, path = "GET", f"/api/v1/tasks/{tid}/delegation-requests"
    elif action == "delegation-request":
        if not parent_step:
            _usage_error(
                "task delegation-request 需要 --parent-step <step>",
                "例如 `anvil task delegation-request $ANVIL_TASK_ID "
                "--parent-step S3 --assignee developer --artifact-step S2`。")
        if not assignee:
            _usage_error(
                "task delegation-request 需要 --assignee <role>",
                "请求只声明目标角色；父 step 角色消费后才会创建委派。")
        p = {
            "parent_step_id": parent_step.strip(),
            "assignee": assignee.strip(),
        }
        if artifact_step:
            p["artifact_step_id"] = artifact_step.strip()
        if blocking_step:
            p["blocking_step_id"] = blocking_step.strip()
        if acceptance:
            p["acceptance"] = [x.strip() for x in acceptance.split(";") if x.strip()]
        if scope_paths:
            p["scope_paths"] = [x.strip() for x in scope_paths.split(",") if x.strip()]
        if title:
            p["title"] = title.strip()
        if description:
            p["description"] = description.strip()
        if reason:
            p["reason"] = reason.strip()
        if ttl is not None:
            p["ttl"] = int(ttl)
        if template:
            p["template"] = template.strip()
        method, path, payload = (
            "POST", f"/api/v1/tasks/{tid}/delegation-requests", p)
    elif action == "artifact-sync":
        # 父 step 角色直接创建：一条命令套用标准模板；PM 不得代建。
        if not parent_step:
            _usage_error(
                "task artifact-sync 需要 --parent-step <step>",
                "例如 `anvil task artifact-sync $ANVIL_TASK_ID --parent-step S3 "
                "--assignee developer --artifact-step S2`。")
        if not assignee:
            _usage_error(
                "task artifact-sync 需要 --assignee <role>",
                "模板默认只同步 design/evidence 产物；负责人不能自验收。")
        if not artifact_step:
            _usage_error(
                "task artifact-sync 需要 --artifact-step <step>",
                "例如 `--artifact-step S2`：声明要同步哪个步骤的产物。")
        p = {
            "title": title or f"同步 {artifact_step.strip()} 产物",
            "template": "artifact-sync",
            "parent_id": tid,
            "parent_step_id": parent_step.strip(),
            "assignee": assignee.strip(),
            "artifact_step_id": artifact_step.strip(),
        }
        if blocking_step:
            p["blocking_step_id"] = blocking_step.strip()
        if acceptance:
            p["acceptance"] = [x.strip() for x in acceptance.split(";") if x.strip()]
        if scope_paths:
            p["scope_paths"] = [x.strip() for x in scope_paths.split(",") if x.strip()]
        if ttl is not None:
            p["ttl"] = int(ttl)
        if description:
            p["description"] = description.strip()
        if reason:
            p["reason"] = reason.strip()
        if AGENT_SLUG:
            p["created_by"] = f"agent:{AGENT_SLUG}"
        method, path, payload = "POST", "/api/v1/tasks", p
    elif action == "delegation-consume":
        # target 是请求 id；父 step 角色一条命令创建委派。
        method, path, payload = (
            "POST", f"/api/v1/delegation-requests/{tid}/consume", {})
    elif action == "create":
        # 省略标题时给服务端一个可读兜底，避免大厅出现一堆 “untitled”；
        # 服务端还会用描述/原因再修正一次。
        derived_title = (title or body or description or reason
                         or (f"委派给 {assignee}" if (parent_step and assignee) else "")
                         or "未命名任务")
        p = {"title": derived_title}
        if type_:
            p["type"] = type_
        if description:
            p["description"] = description
        if parent:
            p["parent_id"] = parent
        if parent_step:
            p["parent_step_id"] = parent_step.strip()
        if acceptance:
            p["acceptance"] = [x.strip() for x in acceptance.split(";") if x.strip()]
        if scope_paths:
            p["scope_paths"] = [x.strip() for x in scope_paths.split(",") if x.strip()]
        if due_at:
            p["due_at"] = due_at.strip()
        if artifact_step:
            p["artifact_step_id"] = artifact_step.strip()
        if blocking_step:
            p["blocking_step_id"] = blocking_step.strip()
        if reason:
            p["reason"] = reason.strip()
        if template:
            p["template"] = template.strip()
        if ttl is not None:
            p["ttl"] = int(ttl)
        if tags:
            p["tags"] = [x.strip() for x in tags.split(",") if x.strip()]
        if repo:
            p["repo"] = repo.strip()
        if source_repo:
            p["source_repo"] = source_repo.strip()
        if workspace:
            p["workspace_id"] = workspace.strip()
        if base_branch:
            p["base_branch"] = base_branch.strip()
        if plan_first:
            p["plan_first"] = True
        if issue_board:
            p["issue_board_enabled"] = True
        if planner:
            p["planner"] = planner.strip()
        if knowledge_repos:
            p["knowledge_repos"] = [
                x.strip() for x in knowledge_repos.split(",") if x.strip()]
        if assignee:
            p["assignee"] = assignee.strip()
        if assignees:
            p["assignees"] = [x.strip() for x in assignees.split(",") if x.strip()]
        if AGENT_SLUG:
            p["created_by"] = f"agent:{AGENT_SLUG}"
        method, path, payload = "POST", "/api/v1/tasks", p
    elif action == "assign":
        roles = [x.strip() for x in (assignees or "").split(",") if x.strip()]
        if not roles:
            _usage_error(
                "task assign 需要 --assignees a,b",
                "只接受已存在的角色；例如 `anvil task assign T-0001 --assignees pm,tester`。")
        method, path, payload = "POST", f"/api/v1/tasks/{tid}/assign-existing", {"roles": roles}
    elif action == "reviewers":
        roles = [x.strip() for x in (assignees or "").split(",") if x.strip()]
        if not roles:
            _usage_error(
                "task reviewers 需要 --assignees a,b",
                "仅接受已存在的角色；例如 `anvil task reviewers T-0001 --assignees auditor`。")
        method, path, payload = "POST", f"/api/v1/tasks/{tid}/reviewers", {"roles": roles}
    elif action == "claim":
        p = {"paths": [x.strip() for x in paths.split(",")]} if paths else {}
        method, path, payload = "POST", f"/api/v1/tasks/{tid}/claim", p
    elif action == "unclaim":
        method, path, payload = "POST", f"/api/v1/tasks/{tid}/unclaim", {}
    elif action == "heartbeat":
        method, path, payload = "POST", f"/api/v1/tasks/{tid}/heartbeat", {}
    elif action == "submit":
        method, path, payload = "POST", f"/api/v1/tasks/{tid}/submit", {"summary": summary or body}
    elif action == "delegation-accept":
        method, path, payload = "POST", f"/api/v1/tasks/{tid}/delegation/accept", {}
    elif action == "delegation-accept-covered":
        method, path = "POST", f"/api/v1/tasks/{tid}/delegation/accept-covered"
        payload = {"reason": reason.strip()} if reason and reason.strip() else {}
    elif action == "delegation-withdraw":
        method, path = "POST", f"/api/v1/tasks/{tid}/delegation/withdraw"
        payload = {"reason": reason.strip()} if reason and reason.strip() else {}
    elif action == "delegation-reject":
        reason = (feedback or body_text).strip()
        if not reason:
            _usage_error(
                "task delegation-reject 需要 --feedback \"原因\"",
                "例如 `anvil task delegation-reject <子任务ID> --feedback \"缺少命令输出\"`。")
        method, path, payload = (
            "POST", f"/api/v1/tasks/{tid}/delegation/reject", {"feedback": reason})
    elif action == "dispatch":
        if not to:
            _usage_error(
                "task dispatch 需要 --to <role>",
                "例如 `anvil task dispatch $ANVIL_TASK_ID --to dev "
                "-m \"处理另一个领域的问题\" --cycle-id C1`。")
        if len(to) > 1:
            _usage_error(
                "task dispatch 只接受一个 --to <role>",
                "多个收件人请改用 `anvil task mention ... --to a --to b`。")
        if not body_text:
            _usage_error(
                "task dispatch 需要请求正文",
                "用位置参数或 -m/--message 传入；它会成为派遣子任务的描述。")
        payload = {
            "target_role": to[0].strip(),
            "message": body_text,
            "cycle_id": (cycle_id or "").strip() or None,
        }
        if slice_id:
            payload["slice_id"] = slice_id.strip()
        if loop_item_id:
            payload["loop_item_id"] = loop_item_id.strip()
        if logical_step_id:
            payload["logical_step_id"] = logical_step_id.strip()
        if title:
            payload["title"] = title
        if acceptance:
            payload["acceptance"] = [x.strip() for x in acceptance.split(";") if x.strip()]
        if scope_paths:
            payload["scope_paths"] = [x.strip() for x in scope_paths.split(",") if x.strip()]
        if repo or workspace or base_branch:
            typer.echo(
                "warning: dispatch 子任务继承来源 task 的 repo/workspace/base-branch，"
                "--repo/--workspace/--base-branch 对 dispatch 不生效。", err=True)
        if context_mode:
            payload["context_mode"] = context_mode.strip()
        if force:
            payload["force"] = True
        method, path = "POST", f"/api/v1/tasks/{tid}/dispatches"
    elif action == "note":
        if not body_text:
            _usage_error(
                "task note 需要正文",
                "例如 `anvil task note $ANVIL_TASK_ID --for-step S3 \"该产出已由委派处理\"`。")
        payload = {"body": body_text}
        if for_step:
            payload["for_step"] = for_step.strip()
        method, path = "POST", f"/api/v1/tasks/{tid}/note"
    elif action == "comment":
        if body_text and "@" in body_text:
            typer.echo(
                "warning: 评论中的 @ 只是文本，不会唤醒角色；请改用 "
                "`anvil task mention <task-id> --to <role> \"...\"`。", err=True)
        if criteria_file and not body_text:
            body_text = "准则已记录"
        payload = {"body": body_text}
        if criteria_file:
            try:
                criteria = json.loads(_read_text_file(criteria_file))
            except json.JSONDecodeError as exc:
                _usage_error(
                    f"--criteria-file 不是合法 JSON: {exc}",
                    '传 {"entry":["..."],"acceptance":["..."]}。')
            if not isinstance(criteria, dict):
                _usage_error(
                    "--criteria-file 必须是 JSON 对象",
                    '例如 {"entry":["开始条件"],"acceptance":["完成标准"]}。')
            payload["criteria"] = criteria
        if expect_activity:
            payload["expect_activity_id"] = expect_activity
        if force:
            payload["force"] = True
        method, path = "POST", f"/api/v1/tasks/{tid}/comment"
    elif action == "mention":
        targets = [value.strip() for value in to if value.strip()]
        if not targets:
            _usage_error(
                "task mention 需要 --to <role|human>",
                "例如 `anvil task mention T-0001 --to tester \"请复核\"`；"
                "多个收件人重复 --to：`--to tester --to developer`；"
                "@ 文本不会唤醒角色。")
        if len(targets) == 1:
            payload = {"target": targets[0], "message": body_text}
        else:
            payload = {"mentions": targets, "message": body_text}
        if cycle_id:
            payload["cycle_id"] = cycle_id.strip()
        if slice_id:
            payload["slice_id"] = slice_id.strip()
        if loop_item_id:
            payload["loop_item_id"] = loop_item_id.strip()
        if logical_step_id:
            payload["logical_step_id"] = logical_step_id.strip()
        if context_mode:
            payload["context_mode"] = context_mode.strip()
        if decision:
            payload["decision"] = True
        if need_reply:
            payload["need_reply"] = True
        if notify:
            payload["notify"] = True
        if park_run:
            payload["park"] = True
        if reply_to:
            payload["reply_to"] = reply_to.strip()
        if request_id:
            payload["request_id"] = request_id.strip()
        if expect_activity:
            payload["expect_activity_id"] = expect_activity
        if force:
            payload["force"] = True
        method, path = "POST", f"/api/v1/tasks/{tid}/mention"
    elif action == "mention-edit":
        if not mention_id:
            _usage_error(
                "task mention-edit 需要 --mention-id <activity-id>",
                "先 `anvil task show <task-id> --json` 找到 @human 提及 id；"
                "只有作者可在该提及仍 live（无人类回应、未撤回）时编辑。")
        if not body_text:
            _usage_error(
                "task mention-edit 需要新正文",
                "例如 `anvil task mention-edit T-0001 --mention-id 42 "
                "--message \"补充说明\"`；仅作者且提及仍 live 时可编辑。")
        payload = {"message": body_text}
        method, path = "PATCH", f"/api/v1/tasks/{tid}/mentions/{mention_id}"
    elif action == "mention-withdraw":
        if not mention_id:
            _usage_error(
                "task mention-withdraw 需要 --mention-id <activity-id>",
                "例如 `anvil task mention-withdraw T-0001 --mention-id 42`；"
                "仅作者且提及仍 live（无人类回应、未撤回）时可撤回，"
                "撤回后相关待办消失。")
        method, path = "POST", (
            f"/api/v1/tasks/{tid}/mentions/{mention_id}/withdraw")
        payload = {}
    elif action == "clarify":
        if resolve:
            if file:
                _usage_error(
                    "task clarify 的 --resolve 不能与 --file 同时使用",
                    "收束问题用 `--resolve <id> --folded-into <字段>`；"
                    "更新简报草稿用 `--file <brief.json>`，可分两条命令执行。")
            if not folded_into:
                _usage_error(
                    "task clarify --resolve 需要 --folded-into <简报字段>",
                    "例如 `anvil task clarify $ANVIL_TASK_ID --resolve q1 "
                    "--folded-into acceptance`；folded_into 指向简报内容字段。")
            folded_value: object = folded_into.strip()
            if folded_value.startswith("{"):
                try:
                    folded_value = json.loads(str(folded_value))
                except json.JSONDecodeError as exc:
                    _usage_error(
                        f"--folded-into 不是合法 JSON: {exc}",
                        "传字段名（如 acceptance）或 JSON 对象"
                        "（如 '{\"field\":\"acceptance\",\"index\":0}'）。")
                if not isinstance(folded_value, dict):
                    _usage_error(
                        "--folded-into JSON 必须是对象",
                        "例如 '{\"field\":\"acceptance\",\"index\":0}'。")
            payload = {
                "question_id": resolve.strip(),
                "folded_into": folded_value,
            }
            if reason:
                payload["reason"] = reason.strip()
            method, path = (
                "POST",
                f"/api/v1/tasks/{tid}/clarification/questions/resolve")
        else:
            if not file:
                _usage_error(
                    "task clarify 需要 --file <brief.json> 或 --resolve",
                    "例如 `anvil task clarify $ANVIL_TASK_ID --file brief.json`"
                    "（只更新简报草稿，不确认、不跳过），或 "
                    "`anvil task clarify $ANVIL_TASK_ID --resolve q1 "
                    "--folded-into acceptance`（收束已答复问题）。")
            try:
                brief = json.loads(_read_text_file(file))
            except (OSError, json.JSONDecodeError) as exc:
                _usage_error(f"无法读取简报 JSON: {exc}",
                             "检查文件路径与 JSON 语法。")
            if not isinstance(brief, dict):
                _usage_error("简报必须是 JSON 对象", "顶层必须是 {...}。")
            method, path, payload = (
                "PUT", f"/api/v1/tasks/{tid}/clarification/draft",
                {"brief": brief})
    elif action == "cancel":
        method, path, payload = "POST", f"/api/v1/tasks/{tid}/cancel", {}
    elif action == "reopen":
        method, path, payload = "POST", f"/api/v1/tasks/{tid}/reopen", {}
    elif action == "delete":
        method, path, payload = "DELETE", f"/api/v1/tasks/{tid}", None
        if force:
            params = {"force": "true"}
    elif action == "block":
        if not on:
            _usage_error(
                "task block 需要 --on <task-id>",
                "例如 `anvil task block T-0002 --on T-0001` 表示 T-0002 依赖 T-0001。")
        method, path, payload = "POST", f"/api/v1/tasks/{tid}/deps", {"depends_on": [on]}
    elif action == "archive":
        method, path, payload = "POST", f"/api/v1/tasks/{tid}/archive", {}
    elif action == "unarchive":
        method, path, payload = "POST", f"/api/v1/tasks/{tid}/unarchive", {}
    elif action == "knowledge-list":
        method, path = "GET", f"/api/v1/tasks/{tid}/knowledge"
        params = {"include_subtasks": "true"} if include_subtasks else None
    elif action == "knowledge-write":
        if not (title and tldr and kind):
            _usage_error(
                "task knowledge-write 缺少必填参数",
                "需要 --title、--tldr、--kind；例如 "
                "`anvil task knowledge-write T-0001 --title \"登录超时\" "
                "--tldr \"token 过期未刷新\" --kind task_finding`。")
        parsed_fields: dict = {}
        if fields:
            try:
                parsed_fields = json.loads(fields)
            except json.JSONDecodeError as exc:
                _usage_error(f"--fields 不是合法 JSON: {exc}",
                             "传 JSON 对象，例如 --fields '{\"finding\":\"...\"}'。")
            if not isinstance(parsed_fields, dict):
                _usage_error("--fields 必须是 JSON 对象",
                             "不要传数组或字符串；例如 --fields '{\"finding\":\"...\"}'。")
        payload = {"title": title, "tldr": tldr, "kind": kind, "fields": parsed_fields}
        if tags:
            payload["tags"] = [x.strip() for x in tags.split(",") if x.strip()]
        method, path = "POST", f"/api/v1/tasks/{tid}/knowledge"
    elif action == "knowledge-delete":
        if not knowledge_id:
            _usage_error(
                "task knowledge-delete 需要 --id <knowledge-id>",
                "先 `anvil task knowledge-list <task-id>` 找到 id，再删除。")
        method, path, payload = "DELETE", f"/api/v1/tasks/{tid}/knowledge/{knowledge_id}", None
    elif action == "deliverable":
        sub = (target or "").strip().lower()
        dl_tid = (body or task_opt or DEFAULT_TASK or "").strip()
        if not dl_tid:
            _usage_error(
                "task deliverable 需要任务 id",
                "传入 <task-id> 位置参数、`--task <id>` 或设置 ANVIL_TASK_ID。")
        base = f"/api/v1/tasks/{dl_tid}/deliverables"
        if finding is not None and no_finding:
            _usage_error(
                "deliverable 的 --finding 与 --no-finding 不能同时使用",
                "关联 finding 用 --finding <id>；解除关联用 --no-finding。")
        if sub == "list":
            method, path = "GET", base
        elif sub == "add":
            ref = (deliverable_url or deliverable_path or "").strip()
            if not (title and ref):
                _usage_error(
                    "task deliverable add 需要 --title 与 --path/--url",
                    "例如 `anvil task deliverable add $ANVIL_TASK_ID "
                    "--title \"最终报告\" --path docs/report.md`。")
            dl_kind = (kind or ("url" if deliverable_url else "file")).strip().lower()
            payload = {"kind": dl_kind, "title": title.strip(), "ref": ref}
            if description is not None:
                payload["description"] = description.strip()
            if finding is not None:
                payload["finding_id"] = finding.strip()
            method, path = "POST", base
        elif sub == "update":
            if not knowledge_id:
                _usage_error(
                    "task deliverable update 需要 --id <deliverable-id>",
                    "先 `anvil task deliverable list <task-id>` 找到 id。")
            patch: dict = {}
            if title is not None:
                patch["title"] = title.strip()
            if description is not None:
                patch["description"] = description.strip()
            if deliverable_url:
                patch["kind"] = "url"
                patch["ref"] = deliverable_url.strip()
            elif deliverable_path:
                patch["ref"] = deliverable_path.strip()
            if kind is not None:
                patch["kind"] = kind.strip().lower()
            if finding is not None:
                patch["finding_id"] = finding.strip()
            elif no_finding:
                patch["finding_id"] = None
            if not patch:
                _usage_error(
                    "task deliverable update 没有要修改的字段",
                    "至少提供 --title/--description/--path/--url/--kind/"
                    "--finding/--no-finding 之一。")
            method, path, payload = "PATCH", f"{base}/{knowledge_id}", patch
        elif sub in ("remove", "delete"):
            if not knowledge_id:
                _usage_error(
                    "task deliverable remove 需要 --id <deliverable-id>",
                    "先 `anvil task deliverable list <task-id>` 找到 id。")
            method, path, payload = "DELETE", f"{base}/{knowledge_id}", None
        else:
            _usage_error(
                f"unknown deliverable action: {sub or '(missing)'}",
                "可用动作: add/list/update/remove。例如 "
                "`anvil task deliverable add $ANVIL_TASK_ID --title \"报告\" "
                "--path docs/report.md`。")
    else:
        _usage_error(
            f"unknown task action: {action}",
            "可用动作: list/show/create/assign/reviewers/claim/unclaim/heartbeat/"
            "submit/comment/mention/mention-edit/mention-withdraw/dispatch/"
            "delegation-requests/delegation-request/"
            "delegation-consume/artifact-sync/delegation-accept/"
            "delegation-accept-covered/delegation-withdraw/delegation-reject/"
            "cancel/reopen/delete/block/archive/unarchive/"
            "knowledge-list/knowledge-write/knowledge-delete/deliverable。"
            "运行 `anvil task -h` 查看示例。")
    result = _call(method, path, payload, params)
    if action == "assign" and isinstance(result, dict) \
            and result.get("status") == "pending_review":
        if json_out:
            _emit(result, True)
        else:
            typer.echo(result.get("message") or "角色追加提案已提交，等待 human 审批。")
            if result.get("draft_id"):
                typer.echo(f"提案 id: {result['draft_id']}；"
                           "human 反馈/批准后重新执行本命令。")
        return
    _emit(result, json_out)
