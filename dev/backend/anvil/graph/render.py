"""invocation 模板渲染 + instruction.md managed-block 投影（MVP）。

MCP/skills 投影属 M3，不在本模块范围。只做：渲染运行时 YAML 的 `{{ }}`
占位符，以及把角色 instruction + 任务 + 协议写入 workspace 的 CLAUDE.md
（managed block：块外用户手写内容保留）。
"""
from __future__ import annotations

import re
from pathlib import Path

from ..prompts import prompt_text
from ..util import read_text_file

# 请求体/附件预算：角色自律优先（协议 + 唤醒提示），Anvil 的硬保护只是兜底。
ATTACHMENT_BUDGET = prompt_text("shared/attachment-budget")

# 交付件清单：提交 human 评审前，让自然人能按绝对路径直接打开每个具体交付件。
DELIVERABLE_MANIFEST = prompt_text("shared/deliverable-manifest")

# 面向自然人：所有可能向人类发消息的 run 都注入；协议自律优先，硬校验只兜底。
HUMAN_COMMUNICATION_PROTOCOL = prompt_text("shared/human-communication")
EXECUTION_REPORT_PROTOCOL = prompt_text("shared/execution-reporting")
ROLE_DIALOGUE_PROTOCOL = prompt_text("shared/role-dialogue")

# 子任务 = 委派工单：默认不建；只有跨角色/跨 turn 的强依赖才拆。
COLLABORATION_PROTOCOL = prompt_text("shared/collaboration")

DELEGATION_PROTOCOL = prompt_text("shared/delegation")

# 仅有运行时 subagent 能力、且 Cindy 在 workflow step 标记 subagent_hint 时注入。
# 通用只读调查协议；安全审计 step 额外注入 SUBAGENT_AUDIT_PROTOCOL。
SUBAGENT_PROTOCOL = prompt_text("shared/subagent")

# 安全审计/问题板 checker 的专用子代理协议；只注入给该任务的问题板 reviewer。
SUBAGENT_AUDIT_PROTOCOL = prompt_text("shared/subagent-audit")

# 派遣是来源 task 下的非阻塞子任务，不是顶层任务。
DISPATCH_PROTOCOL = prompt_text("shared/dispatch")

# 回复 run 只讨论，不创建规划级任务；确需委派时用短版规则。
REPLY_DELEGATION_PROTOCOL = prompt_text("shared/reply-delegation")

# §7.4 注入给 Agent 的协议说明（约 400 token）。
PROTOCOL = (
    prompt_text("stages/task")
) + ("\n\n" + COLLABORATION_PROTOCOL + "\n" + DELEGATION_PROTOCOL + "\n"
     + DISPATCH_PROTOCOL + "\n"
     + DELIVERABLE_MANIFEST + "\n" + HUMAN_COMMUNICATION_PROTOCOL + "\n"
     + EXECUTION_REPORT_PROTOCOL + "\n" + ROLE_DIALOGUE_PROTOCOL + "\n"
     + ATTACHMENT_BUDGET)

# v1.50 RSI 反思：一次性 no-task run，只读证据，严格 JSON 输出。
RSI_REFLECT_PROTOCOL = (
    prompt_text("stages/rsi-reflect")
)

# 角色被 @ 且当前没有工作流步骤时的回复协议：只讨论，不 claim/submit 任务。
REPLY_PROTOCOL = (
    prompt_text("stages/reply")
) + ("\n\n" + REPLY_DELEGATION_PROTOCOL + "\n" + DISPATCH_PROTOCOL
     + "\n" + DELIVERABLE_MANIFEST + "\n" + HUMAN_COMMUNICATION_PROTOCOL
     + "\n" + ROLE_DIALOGUE_PROTOCOL)

# 工作流步骤协议：角色执行一个 workflow step（不是整个 task）。
STEP_PROTOCOL = (
    prompt_text("stages/step")
) + ("\n\n" + COLLABORATION_PROTOCOL + "\n" + DELEGATION_PROTOCOL + "\n"
     + DISPATCH_PROTOCOL + "\n"
     + DELIVERABLE_MANIFEST + "\n" + HUMAN_COMMUNICATION_PROTOCOL + "\n"
     + EXECUTION_REPORT_PROTOCOL + "\n" + ROLE_DIALOGUE_PROTOCOL + "\n"
     + ATTACHMENT_BUDGET)

# 问题板（Issue Board）：reviewer 在任务内填写结构化安全 findings。
# 写入规则由“步骤 run”和“问题板收口 run”共用；complete 只在收口 run 中允许。
FINDING_WRITE_PROTOCOL = prompt_text("shared/finding-write")

FINDING_PROTOCOL = FINDING_WRITE_PROTOCOL + (
    prompt_text("stages/findings")
) + ("\n\n" + DELIVERABLE_MANIFEST + "\n" + HUMAN_COMMUNICATION_PROTOCOL
     + "\n" + ATTACHMENT_BUDGET)

# 工作流步骤里的 reviewer：只记录本步骤发现，不允许提前收口。
# 注意：本片段只以 STEP_PROTOCOL + STEP_FINDING_PROTOCOL 组合注入；
# HUMAN_COMMUNICATION_PROTOCOL / DELIVERABLE_MANIFEST 已由 STEP_PROTOCOL 提供，不要重复追加。
STEP_FINDING_PROTOCOL = FINDING_WRITE_PROTOCOL + (
    prompt_text("stages/step-finding")
) + "\n\n" + ATTACHMENT_BUDGET

# P1-0 计划先行：规划者（leader）的专用协议。规划 → 草案 → @human → 挂起；不亲自实现。
# #293: only appended by ``start_planner_run`` when ACCEPTANCE_STEP_ENABLED is
# on, so flag-off prompts stay byte-identical to the pre-rollout baseline.
ACCEPTANCE_STEP_PROTOCOL = prompt_text("stages/acceptance-step")

PLANNING_PROTOCOL = (
    prompt_text("stages/planning")
) + "\n\n" + HUMAN_COMMUNICATION_PROTOCOL + "\n" + ROLE_DIALOGUE_PROTOCOL

# 规划前澄清协议：只澄清意图、产出任务简报；不规划、不实现、不建草案。
CLARIFY_PROTOCOL = (
    prompt_text("stages/clarify")
)

# 增量修订协议：执行角色反馈 loop 需要调整时，先判断能否原地修订，避免整任务重启。
REVISION_PROTOCOL = (
    prompt_text("stages/revision")
)

_BEGIN = "<!-- ANVIL:BEGIN -->"
_END = "<!-- ANVIL:END -->"
_MANAGED = re.compile(re.escape(_BEGIN) + r".*?" + re.escape(_END), re.DOTALL)

# 角色工作流（role definition 的 workflow 字段）：规划确认 vs 直接实施。
WORKFLOW_INSTRUCTION = {
    "plan_confirm_execute": (
        prompt_text("workflow/plan-confirm-execute")
    ),
    "direct_execute": prompt_text("workflow/direct-execute"),
}


def workflow_instruction(workflow: str) -> str:
    return WORKFLOW_INSTRUCTION.get(workflow, "")


def render_template(template: str, ctx: dict[str, str]) -> str:
    """把 `{{ key }}` 替换为 ctx 值；未命中的键保留原样。"""
    return re.sub(
        r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}",
        lambda m: str(ctx.get(m.group(1), m.group(0))),
        template,
    )


def render_invocation(invocation: dict | None, ctx: dict[str, str], *,
                      default_cwd: str = "") -> tuple[list[str], str, dict[str, str]]:
    """渲染运行时 ``invocation`` 的 args / cwd / env（nodes 与 eval_runner 共用）。

    `{{ key }}` 占位符按 ``ctx`` 展开；未配置 cwd 时回退 ``default_cwd``。
    返回值 ``(args, cwd, env)`` 是渲染后的原始结果，调用方仍负责注入运行环境
    变量或在 eval 模式下过滤 ``ANVIL_*``。
    """
    inv = invocation or {}
    args = [render_template(str(arg), ctx) for arg in inv.get("args") or []]
    cwd = render_template(str(inv.get("cwd") or default_cwd), ctx)
    env = {key: render_template(str(value), ctx)
           for key, value in (inv.get("env") or {}).items()}
    return args, cwd, env


def project_instruction(target: Path, instruction_md: str, task: dict,
                        system_prompt: str = "", responsibilities: list[str] | None = None,
                        workflow: str = "direct_execute", memory: str = "",
                        capabilities: str = "",
                        snapshot: str = "", notes: list[str] | None = None,
                        lessons: list[str] | None = None,
                        channel_knowledge: str = "", task_knowledge: str = "",
                        topic_knowledge: str = "",
                        knowledge_repos: list[str] | None = None,
                        prompt: str = "", protocol: str | None = None,
                        stable_only: bool | None = None) -> bool:
    """把 system prompt + 职责 + 工作流指令 + instruction + 记忆 + 任务 + 协议写入 target。

    managed block 策略：只覆盖 `<!-- ANVIL:BEGIN -->` 与 `<!-- ANVIL:END -->` 之间。
    `protocol` 为空时用通用任务协议；planner / step / reply run 应传入各自协议，
    避免 CLAUDE.md 里的「必须 claim」与运行提示冲突。

    ``stable_only``（#363）把 managed block 拆成两层：L0 稳定层（系统提示、职责、
    instruction、工作流、角色准则）用于 prompt cache 前缀；易变层（任务正文、
    任务/频道/主题知识、笔记、经验、快照）改由 Context Packet 与唤醒增量投递。
    为 ``None`` 时读取 ``config.PROJECTION_STABLE_ONLY``；默认关闭，保持旧投影。
    """
    if stable_only is None:
        from .. import config as app_config
        stable_only = bool(getattr(app_config, "PROJECTION_STABLE_ONLY", False))
    protocol_text = PROTOCOL if protocol is None else protocol
    responsibilities = responsibilities or []
    notes = notes or []
    lessons = lessons or []
    knowledge_repos = [r for r in (knowledge_repos or []) if r]
    duties = "\n".join(f"- {r}" for r in responsibilities)
    wf = workflow_instruction(workflow)
    task_title = task.get("title") or ("定时提醒" if prompt else "")
    task_body = task.get("description") or prompt
    # L0 稳定层：会话内不随任务/知识变化，保证缓存前缀字节稳定。
    stable_parts = [
        system_prompt.strip() if system_prompt else "",
        instruction_md.strip(),
        f"## 职责\n{duties}" if duties else "",
        f"## 可用能力\n{capabilities.strip()}" if capabilities.strip() else "",
        wf.strip() if wf else "",
        f"## 角色准则\n{memory.strip()}" if memory.strip() else "",
    ]
    # 易变层：每次唤醒都可能变化，改走 Context Packet / 唤醒增量。
    volatile_parts = [
        "## 知识仓库（检索范围）\n" + "、".join(knowledge_repos) if knowledge_repos else "",
        "## 相关笔记\n" + "\n".join(f"- {n.strip()}" for n in notes) if notes else "",
        "## 共享经验\n" + "\n".join(f"- {l.strip()}" for l in lessons) if lessons else "",
        channel_knowledge.strip(),
        task_knowledge.strip(),
        topic_knowledge.strip(),
        f"## 任务：{task_title}",
        task_body or "",
        f"## 当前任务知识快照\n{snapshot.strip()}" if snapshot.strip() else "",
    ]
    parts = stable_parts if stable_only else stable_parts + volatile_parts
    inner = "\n".join(
        p for p in (*parts, "## 协议" if protocol_text else "", protocol_text) if p
    )
    block = f"{_BEGIN}\n{inner}\n{_END}"
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        existing = read_text_file(target)
        replaced = _MANAGED.sub(lambda _: block, existing) if _BEGIN in existing else existing.rstrip() + "\n\n" + block + "\n"
        # 内容未变化时不写盘：投影位于唤醒投递路径上，重复写同一 managed block
        # 只会增加 I/O 与 mtime 抖动。按字节比较（等价于内容 hash 比较）。
        if replaced == existing:
            return False
    else:
        replaced = block + "\n"
    target.write_text(replaced, encoding="utf-8")
    return True
