"""单次唤醒上下文包（Context Packet）装配。

冷唤醒只产出**一个** ``WakePacket``：阶段协议、实时任务简报、Roster、知识、
时间线、任务契约、阶段输入。简报每次从 DB 实时读取，不冻结在 ``runs.prompt``
里；知识/时间线在包内各只出现一次。

规划/澄清 run 只保存最小阶段输入（extra_constraint / 澄清轮次等），其余内容
由本模块在每次冷唤醒时重新装配，并通过 ``context_manifests(kind=packet)``
记录 stage、区块与预算。
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

from .. import config

STAGE_PLANNING = "planning"
STAGE_CLARIFY = "clarify"
PACKET_STAGES = (STAGE_PLANNING, STAGE_CLARIFY)

# 与 context_engine.build_context_blocks 的块 kind 对齐：知识 vs 时间线。
_KNOWLEDGE_KINDS = {
    "capabilities", "channel_knowledge", "task_knowledge", "topic_knowledge",
    "task_snapshot", "knowledge", "lesson", "principles", "index",
}
_TIMELINE_KINDS = {"dispatch", "workflow", "inbox", "messages", "actions"}


@dataclass(frozen=True)
class WakePacket:
    """不可变上下文包：一次冷唤醒的完整输入。"""

    run_id: str | None
    role: str
    task_id: str | None
    slice_key: str | None
    stage: str
    warm: bool
    protocol: str
    contract: str
    sections: tuple[dict, ...]
    text: str
    budget_chars: int

    def render(self) -> str:
        return self.text

    @property
    def manifest(self) -> dict:
        return {
            "stage": self.stage,
            "budget_chars": self.budget_chars,
            "total_chars": len(self.text),
            "blocks": [dict(section) for section in self.sections],
        }


# ---- 阶段识别 -------------------------------------------------------------


def packet_stage_for_run(conn: sqlite3.Connection, run_id: str | None) -> str | None:
    """识别冷唤醒是否应走上下文包：优先 stage 列，其次 run prompt 标记。"""
    if not run_id:
        return None
    row = conn.execute(
        "SELECT stage, prompt FROM runs WHERE id=?", (run_id,)).fetchone()
    if row is None:
        return None
    stage = str(row["stage"] or "").strip().lower()
    if stage in PACKET_STAGES:
        return stage
    return stage_from_prompt(str(row["prompt"] or ""))


def stage_from_prompt(prompt: str) -> str | None:
    """按 run prompt 标记识别规划/澄清阶段（兼容未写 stage 列的 run）。"""
    if prompt.startswith("[anvil:plan]"):
        return STAGE_PLANNING
    if prompt.startswith("[anvil:clarify]"):
        return STAGE_CLARIFY
    return None


def stage_protocol(stage: str) -> str:
    """阶段协议（来自 T03 模板加载器；与投影/提示词同一来源）。"""
    from ..graph import render

    if stage == STAGE_PLANNING:
        return render.PLANNING_PROTOCOL + "\n\n" + render.REVISION_PROTOCOL
    if stage == STAGE_CLARIFY:
        return render.CLARIFY_PROTOCOL
    raise ValueError(f"unknown packet stage: {stage!r}")


# ---- 区块构建 -------------------------------------------------------------


def _section(name: str, kind: str, text: str) -> dict:
    text = str(text or "").strip()
    return {"name": name, "kind": kind, "chars": len(text), "text": text}


def _contract_block(task: dict | None, slice_key: str | None) -> str:
    if not task:
        return ""
    lines = ["## 任务契约", f"- 任务 ID：{task.get('id')}"]
    if task.get("title"):
        lines.append(f"- 标题：{task['title']}")
    if task.get("description"):
        lines.append("- 描述（截断）：" + str(task["description"])[:1200])
    if task.get("acceptance"):
        lines.append("- 验收标准：")
        lines.extend(
            f"  {index}. {value}"
            for index, value in enumerate(task["acceptance"], 1))
    if task.get("repo"):
        lines.append(f"- 仓库：{task['repo']}")
    if task.get("base_branch"):
        lines.append(f"- base_branch：{task['base_branch']}")
    if task.get("tags"):
        lines.append("- 标签：" + "、".join(str(x) for x in task["tags"]))
    if slice_key:
        lines.append(f"- 当前切片：{slice_key}")
    return "\n".join(lines)


def _brief_block(conn: sqlite3.Connection, task: dict | None, stage: str) -> str:
    from . import clarification, planning

    task_id = (task or {}).get("id")
    if stage == STAGE_PLANNING:
        brief = clarification.confirmed_brief(conn, task_id) if task_id else None
        if not brief:
            return ""
        body = planning._brief_block({
            "clarification_status": "confirmed", "intent_brief": brief})
        return "## 已确认任务简报（必须遵守）\n" + body
    # 澄清阶段读取当前草稿（可能尚未确认），每次实时从 DB 取。
    brief = (task or {}).get("intent_brief")
    if isinstance(brief, dict):
        return ("## 当前简报草稿（在此基础上修正，不要丢失已确认内容）\n"
                + json.dumps(brief, ensure_ascii=False, indent=2))
    return "## 当前简报草稿\n尚无；本轮开始建立。"


def _roster_block(conn: sqlite3.Connection, task_id: str | None) -> str:
    from . import planning

    if not task_id:
        return ""
    roster = planning.build_roster(conn, task_id)
    return "## 参与角色（Roster）\n" + planning.render_roster(conn, task_id, roster)


def _dedupe_blocks_by_name(blocks) -> list[dict]:
    """同一 name 的上下文块只保留首个，避免知识/时间线在包内重复。"""
    unique: list[dict] = []
    seen: set[str] = set()
    for block in blocks:
        name = str(block.get("name") or "").strip()
        if name:
            if name in seen:
                continue
            seen.add(name)
        unique.append(block)
    return unique


def _pack_context(conn: sqlite3.Connection, role: str, task_id: str | None,
                  slice_key: str | None, budget_chars: int) -> tuple[str, str]:
    """知识/时间线各打包一次，复用 CIC 的块构建逻辑。

    知识块与时间线块先按 name 去重，再从同一个 ``budget_chars`` 预算里分配：
    知识占 70%，其余留给时间线；两个分项不会超过总预算。
    """
    from . import knowledge as knowledge_service
    from .context_engine import build_context_blocks

    blocks = _dedupe_blocks_by_name(
        block for block in build_context_blocks(
            conn, role, task_id, slice_key=slice_key)
        if block.get("name") != "current_task")  # 任务契约单独构建，避免重复
    knowledge_blocks: list[dict] = []
    timeline_blocks: list[dict] = []
    for block in blocks:
        if block.get("kind") in _TIMELINE_KINDS:
            timeline_blocks.append(block)
        else:
            knowledge_blocks.append(block)
    total = max(0, int(budget_chars))
    knowledge_budget = int(total * 0.7)
    timeline_budget = total - knowledge_budget
    knowledge_text = (
        knowledge_service.pack_blocks(knowledge_blocks, knowledge_budget)
        if knowledge_blocks and knowledge_budget > 0 else "")
    timeline_text = (
        knowledge_service.pack_blocks(timeline_blocks, timeline_budget)
        if timeline_blocks and timeline_budget > 0 else "")
    return knowledge_text, timeline_text


def _strip_stage_input(run_prompt: str, stage: str, protocol: str) -> str:
    """从冻结的 run prompt 中取出最小阶段输入（去掉标记与协议）。"""
    text = str(run_prompt or "")
    marker = (
        "[anvil:plan]" if stage == STAGE_PLANNING else "[anvil:clarify]")
    if text.startswith(marker):
        text = text[len(marker):]
    text = text.lstrip("\n")
    if text.startswith(protocol):
        text = text[len(protocol):]
    return text.strip()


def _plan_stage_input(conn: sqlite3.Connection, task: dict | None,
                      task_id: str | None, run_prompt: str,
                      protocol: str) -> str:
    from . import planning as planning_service
    from . import repo_catalog, templates as template_service

    parts: list[str] = []
    extra = _strip_stage_input(run_prompt, STAGE_PLANNING, protocol)
    if extra:
        parts.append(extra)
    if task:
        size_block = planning_service._task_size_block(task)
        if size_block:
            parts.append(
                "## 任务规模信息（用于判断是否需要切片）\n" + size_block)
    try:
        from . import workflow as workflow_service
        wf = workflow_service.get_for_task(conn, task_id) if task_id else None
        if wf:
            parts.append(
                "## 当前 workflow（只读参考；如需调整请提交新草案）\n"
                + planning_service._workflow_summary(wf))
    except Exception:  # noqa: BLE001 —— 摘要失败不影响上下文包
        pass
    try:
        catalog = repo_catalog.build_catalog(conn, exclude_task_id=task_id)
        rendered = repo_catalog.render_catalog_for_prompt(catalog)
        if rendered:
            parts.append(
                "## 知识仓库目录（只能从这里选择；shared 不是候选）\n"
                + rendered)
    except Exception:  # noqa: BLE001
        pass
    try:
        seed_block = template_service.render_seed_for_prompt(conn, task)
        if seed_block:
            parts.append(
                "## 工作流模板种子（建议骨架，需结合任务调整）\n" + seed_block)
    except Exception:  # noqa: BLE001
        pass
    try:
        assignees = planning_service._assignees(conn, task_id) if task_id else []
        auth = planning_service._role_authorization_block(
            conn, task_id, assignees) if task_id else ""
        if auth:
            parts.append("## 已批准但未完成的角色追加（必须处理）\n" + auth)
    except Exception:  # noqa: BLE001
        pass
    return "\n\n".join(parts)


# ---- 装配入口 -------------------------------------------------------------


def build_wake_packet(conn: sqlite3.Connection, *, run_id: str | None,
                      role: str, task_id: str | None, stage: str,
                      warm: bool = False, prompt: str | None = None,
                      slice_key: str | None = None,
                      wake_note: str | None = None,
                      budget_chars: int | None = None) -> WakePacket:
    """装配一次唤醒的上下文包。

    简报、Roster、知识、时间线、任务契约都在调用时从 DB 实时读取。
    ``warm`` 目前仅记录在包上；增量语义由后续 ticket 实现。
    """
    if stage not in PACKET_STAGES:
        raise ValueError(f"unsupported packet stage: {stage!r}")
    from . import tasks as tasks_service

    if prompt is None and run_id:
        row = conn.execute(
            "SELECT prompt FROM runs WHERE id=?", (run_id,)).fetchone()
        prompt = row["prompt"] if row is not None else ""
    prompt = prompt or ""
    budget = int(
        budget_chars if budget_chars is not None
        else max(1000, int(config.CIC_COLD_BUDGET_CHARS or 32000)))

    task = tasks_service.get(conn, task_id) if task_id else None
    protocol = stage_protocol(stage)
    contract = _contract_block(task, slice_key)
    brief = _brief_block(conn, task, stage)
    roster = _roster_block(conn, task_id)
    knowledge_text, timeline_text = _pack_context(
        conn, role, task_id, slice_key, budget)

    if stage == STAGE_PLANNING:
        stage_input = _plan_stage_input(conn, task, task_id, prompt, protocol)
    else:
        stage_input = _strip_stage_input(prompt, stage, protocol)

    sections: list[dict] = []
    if wake_note and str(wake_note).strip():
        sections.append(_section(
            "wake_note", "stage", "## 回到原切片上下文\n" + str(wake_note).strip()))
    if stage_input:
        sections.append(_section("stage_input", "stage", stage_input))
    sections.append(_section("protocol", "protocol", protocol))
    if brief:
        sections.append(_section("brief", "brief", brief))
    if roster:
        sections.append(_section("roster", "roster", roster))
    if knowledge_text:
        sections.append(_section("knowledge", "knowledge", knowledge_text))
    if timeline_text:
        sections.append(_section("timeline", "timeline", timeline_text))
    if contract:
        sections.append(_section("contract", "task_contract", contract))

    text = "\n\n".join(
        section.pop("text") for section in sections if section["text"])
    return WakePacket(
        run_id=run_id, role=role, task_id=task_id, slice_key=slice_key,
        stage=stage, warm=warm, protocol=protocol, contract=contract,
        sections=tuple(sections), text=text, budget_chars=budget,
    )


def record_packet(conn: sqlite3.Connection, packet: WakePacket) -> int | None:
    """写入 ``context_manifests(kind=packet)``：stage、区块与预算。"""
    from . import context_manifest

    return context_manifest.record(
        conn, run_id=packet.run_id, role_slug=packet.role,
        task_id=packet.task_id, slice_key=packet.slice_key, kind="packet",
        stage=packet.stage, budget_chars=packet.budget_chars,
        total_chars=len(packet.text), blocks=list(packet.sections))


__all__ = [
    "PACKET_STAGES",
    "STAGE_CLARIFY",
    "STAGE_PLANNING",
    "WakePacket",
    "build_wake_packet",
    "packet_stage_for_run",
    "record_packet",
    "stage_from_prompt",
    "stage_protocol",
]
