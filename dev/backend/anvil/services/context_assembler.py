"""单次唤醒上下文包（Context Packet）装配。

冷唤醒只产出**一个** ``WakePacket``：阶段协议、实时任务简报、Roster、知识、
时间线、任务契约、阶段输入。简报每次从 DB 实时读取，不冻结在 ``runs.prompt``
里；知识/时间线在包内各只出现一次。

规划/澄清/步骤/回复 run 只保存最小阶段输入（extra_constraint / 澄清轮次 /
步骤说明 / 回复正文），其余内容由本模块在每次冷唤醒时重新装配，并通过
``context_manifests(kind=packet)`` 记录 stage、区块与预算。

步骤与回复包按当前 slice 范围提供时间线与知识；回复包只带回复协议，绝不注入
规划协议。
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass

from .. import config

STAGE_PLANNING = "planning"
STAGE_CLARIFY = "clarify"
STAGE_STEP = "step"
STAGE_REPLY = "reply"
# #373：非阶段 run 的热唤醒同样只发增量；冷唤醒仍只对 PACKET_STAGES 建包。
STAGE_TASK = "task"
STAGE_FINDINGS = "findings"
PACKET_STAGES = (STAGE_PLANNING, STAGE_CLARIFY, STAGE_STEP, STAGE_REPLY)
WARM_PACKET_STAGES = PACKET_STAGES + (STAGE_TASK, STAGE_FINDINGS)

# 只有规划/澄清阶段需要简报草稿与 Roster；步骤/回复包不重复这些规划专属区块。
_BRIEF_STAGES = (STAGE_PLANNING, STAGE_CLARIFY)

# 与 context_engine.build_context_blocks 的块 kind 对齐：知识 vs 时间线。
_KNOWLEDGE_KINDS = {
    "capabilities", "channel_knowledge", "task_knowledge", "topic_knowledge",
    "task_snapshot", "knowledge", "lesson", "principles", "index",
}
_TIMELINE_KINDS = {"dispatch", "workflow", "inbox", "messages", "actions"}

# #373: 这些块已经写入 L0 指令前缀（系统提示/角色准则/能力），冷包不得重复注入。
_PROJECTION_L0_BLOCKS = frozenset({"role_principles", "capabilities"})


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
    overrun_chars: int = 0
    # #374: per-block tier/source/char metadata for the packet manifest. Empty
    # unless memory tiering is enabled, so the legacy manifest shape is intact.
    manifest_blocks: tuple[dict, ...] = ()

    def render(self) -> str:
        return self.text

    @property
    def manifest(self) -> dict:
        return {
            "stage": self.stage,
            "budget_chars": self.budget_chars,
            "total_chars": len(self.text),
            "overrun_chars": self.overrun_chars,
            "blocks": [dict(section) for section in self.sections],
        }


# ---- 阶段识别 -------------------------------------------------------------


def packet_stage_for_run(conn: sqlite3.Connection, run_id: str | None) -> str | None:
    """识别冷唤醒是否应走上下文包：优先 stage 列，其次 run 类型分类。

    run 类型始终复用 ``graph.nodes._run_prompt_kind``（唯一分类入口），
    这样步骤/回复 run 与协议投影使用同一判定，不会出现两套识别逻辑。
    """
    if not run_id:
        return None
    row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if row is None:
        return None
    run = dict(row)
    stage = str(run.get("stage") or "").strip().lower()
    if stage in PACKET_STAGES:
        return stage
    from ..graph import nodes
    kind = nodes._run_prompt_kind(conn, run)
    return kind if kind in PACKET_STAGES else None


def warm_packet_stage_for_run(conn: sqlite3.Connection,
                              run_id: str | None) -> str | None:
    """识别非阶段 run 的热唤醒增量包阶段（task/findings）。

    冷唤醒仍只用 :func:`packet_stage_for_run` 的 PACKET_STAGES；这里额外允许
    task/findings，使已有 Native Session 的普通任务/问题板 run 也只收增量。
    """
    if not run_id:
        return None
    row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if row is None:
        return None
    run = dict(row)
    stage = str(run.get("stage") or "").strip().lower()
    if stage in WARM_PACKET_STAGES:
        return stage
    from ..graph import nodes
    kind = nodes._run_prompt_kind(conn, run)
    return kind if kind in WARM_PACKET_STAGES else None


def stage_from_prompt(prompt: str) -> str | None:
    """按 run prompt 标记识别规划/澄清阶段（兼容未写 stage 列的 run）。"""
    if prompt.startswith("[anvil:plan]"):
        return STAGE_PLANNING
    if prompt.startswith("[anvil:clarify]"):
        return STAGE_CLARIFY
    return None


def stage_protocol(stage: str, *, conn: sqlite3.Connection | None = None,
                   run: dict | None = None, task: dict | None = None) -> str:
    """阶段协议（来自 T03 模板加载器；与投影/提示词同一来源）。

    步骤/回复协议复用 ``graph.nodes._protocols_for_run``，保证与 CLAUDE.md
    投影逐字节一致（例如问题板 reviewer 步骤会额外带上填写协议）。
    """
    from ..graph import render

    if stage == STAGE_PLANNING:
        return render.PLANNING_PROTOCOL + "\n\n" + render.REVISION_PROTOCOL
    if stage == STAGE_CLARIFY:
        return render.CLARIFY_PROTOCOL
    if stage in (STAGE_STEP, STAGE_REPLY):
        if conn is not None and run is not None:
            from ..graph import nodes
            return nodes._protocols_for_run(conn, run, task, stage)
        return render.STEP_PROTOCOL if stage == STAGE_STEP else render.REPLY_PROTOCOL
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


def _clarify_state_block(conn: sqlite3.Connection, task: dict | None) -> str:
    """Server-injected remaining blocking/open questions + state summary (#461)."""
    from . import brief_session

    task_id = (task or {}).get("id")
    if not task_id:
        return ""
    try:
        state = brief_session.readonly_state(conn, task_id)
    except Exception:  # noqa: BLE001 —— 状态注入失败不阻断唤醒
        return ""
    if str(state.get("status") or "none") not in ("in_progress", "stale"):
        return ""
    return brief_session.render_clarify_state_context(state)


def _roster_block(conn: sqlite3.Connection, task_id: str | None) -> str:
    from . import planning

    if not task_id:
        return ""
    roster = planning.build_roster(conn, task_id)
    return "## 参与角色（Roster）\n" + planning.render_roster(conn, task_id, roster)


def _normalize_message(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _drop_duplicate_message_lines(text: str, duplicate_text: str) -> str:
    """从时间线块里删掉已在阶段输入中出现的同一条消息（#373）。

    时间线单行形如 ``- [role] 正文`` 或 ``- [role] @target: 正文``；只比较
    消息正文（必要时去掉 ``@target:`` 前缀），并要求长度足够，避免误删
    “好”“ok” 之类的短行。
    """
    needle = _normalize_message(duplicate_text)
    if not needle:
        return text
    header, _, body = str(text or "").partition("\n")
    if not body:
        return text
    kept: list[str] = []
    for line in body.splitlines():
        payload = line.split("] ", 1)[1] if "] " in line else line
        if payload.lstrip().startswith("@") and ": " in payload:
            payload = payload.split(": ", 1)[1]
        payload = _normalize_message(payload)
        if len(payload) >= 8 and payload[:200] in needle:
            continue
        kept.append(line)
    if not kept:
        return ""
    return header + "\n" + "\n".join(kept)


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
                  slice_key: str | None, budget_chars: int,
                  *, memo=None, slice_id: str | None = None,
                  run_id: str | None = None,
                  home=None,
                  skip_names: frozenset[str] = frozenset(),
                  dedupe_text: str = "") -> tuple[str, str, list[dict]]:
    """知识/时间线各打包一次，复用 CIC 的块构建逻辑。

    知识块与时间线块先按 name 去重，再从同一个 ``budget_chars`` 预算里分配：
    知识占 70%，其余留给时间线；两个分项不会超过总预算。
    ``memo`` 与同一次唤醒的投影共享已算出的知识/原则块。
    """
    from . import knowledge as knowledge_service
    from .context_engine import build_context_blocks

    kwargs = {"slice_key": slice_key, "memo": memo}
    if slice_id:
        kwargs["slice_id"] = slice_id
    if run_id:
        kwargs["run_id"] = run_id
    if home is not None:
        kwargs["home"] = home
    blocks = _dedupe_blocks_by_name(
        block for block in build_context_blocks(
            conn, role, task_id, **kwargs)
        if block.get("name") != "current_task"  # 任务契约单独构建，避免重复
        and block.get("name") not in skip_names)
    knowledge_blocks: list[dict] = []
    timeline_blocks: list[dict] = []
    for block in blocks:
        if block.get("kind") in _TIMELINE_KINDS:
            if dedupe_text:
                deduped = _drop_duplicate_message_lines(
                    block.get("text") or "", dedupe_text)
                if not deduped:
                    continue
                block = dict(block, text=deduped)
            timeline_blocks.append(block)
        else:
            knowledge_blocks.append(block)
    total = max(0, int(budget_chars))
    knowledge_budget = int(total * 0.7)
    timeline_budget = total - knowledge_budget
    if knowledge_blocks and knowledge_budget > 0:
        knowledge_text, knowledge_manifest = (
            knowledge_service.pack_blocks_with_manifest(
                knowledge_blocks, knowledge_budget))
    else:
        knowledge_text, knowledge_manifest = "", []
    if timeline_blocks and timeline_budget > 0:
        timeline_text, timeline_manifest = (
            knowledge_service.pack_blocks_with_manifest(
                timeline_blocks, timeline_budget))
    else:
        timeline_text, timeline_manifest = "", []
    # #374: only tiered builds emit per-block manifest metadata; the legacy
    # packet manifest keeps its exact section-only shape on rollback.
    manifest_blocks: list[dict] = []
    if bool(getattr(config, "JIT_MEMORY_TIERS", False)):
        manifest_blocks = [
            dict(entry) for entry in (*knowledge_manifest, *timeline_manifest)
            if entry.get("injected")]
    return knowledge_text, timeline_text, manifest_blocks


_STAGE_MARKERS = {
    STAGE_PLANNING: "[anvil:plan]",
    STAGE_CLARIFY: "[anvil:clarify]",
    STAGE_REPLY: "[anvil:reply]",
}


def _strip_stage_input(run_prompt: str, stage: str, protocol: str) -> str:
    """从冻结的 run prompt 中取出最小阶段输入（去掉标记与协议）。"""
    text = str(run_prompt or "")
    marker = _STAGE_MARKERS.get(stage)
    if marker and text.startswith(marker):
        text = text[len(marker):]
    text = text.lstrip("\n")
    if protocol and text.startswith(protocol):
        text = text[len(protocol):]
    return text.strip()


# Python 的 \b 对 CJK 字符不生效（“关于B1的” 里 B1 前后都不是 ASCII 单词边界），
# 用显式 lookaround 才不会漏掉紧贴中文的编号。
_BLOCKER_ID_RE = re.compile(r"(?<![A-Za-z0-9])B\d+(?![A-Za-z0-9])")
_BLOCKER_MARKER = "[阻塞]"
# 触发只在消息开头附近找，避免正文顺带提到“阻塞”就注入整段历史。
_BLOCKER_TRIGGER_HEAD = 120
# 跨轮历史必须有界，防止长对话无限膨胀上下文包。
_BLOCKER_HISTORY_LIMIT = 24
_BLOCKER_ENTRY_CLIP = 500


def _is_blocker_entry(text: str) -> bool:
    """消息是否真的在报告阻塞：需有 ``[阻塞]`` 标记或 ``B`` 编号。

    单纯出现“阻塞”二字（例如“没有阻塞性问题”）不触发跨轮历史。
    """
    head = str(text or "")[:_BLOCKER_TRIGGER_HEAD]
    return _BLOCKER_MARKER in head or bool(_BLOCKER_ID_RE.search(head))


def _planning_blocker_history(conn: sqlite3.Connection, task: dict | None,
                              task_id: str | None) -> str:
    """跨轮规划阻塞历史：此前升级、human 答复与已解决项。

    The normal confirm path rejects `[阻塞]`, so this is mainly a legacy/direct-DB
    safety path. A planner rerun must see the whole blocker conversation, not
    only the stale brief and the latest extra_constraint. The window starts at
    the latest ``clarification.started`` so pre-clarification chatter stays out.
    """
    if not task_id:
        return ""
    planner = str((task or {}).get("planner") or "cindy")
    started = conn.execute(
        "SELECT ts FROM events WHERE task_id=? AND event_type='clarification.started' "
        "ORDER BY ts DESC LIMIT 1", (task_id,)).fetchone()
    since = str(started["ts"]) if started else ""
    rows = conn.execute(
        "SELECT id, role_slug, kind, payload_json, created_at FROM activities "
        "WHERE task_id=? AND created_at>=? ORDER BY created_at, id",
        (task_id, since)).fetchall()
    entries: list[tuple[str, str, str]] = []
    for row in rows:
        role = str(row["role_slug"] or "")
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        text = ""
        if row["kind"] == "mention":
            target = str(payload.get("target") or "")
            if target == "human" and (role == planner or role == "cindy"):
                text = str(payload.get("message") or "")
            elif role == "human":
                text = str(payload.get("message") or "")
        elif row["kind"] == "comment" and role == "human":
            text = str(payload.get("body") or "")
        if text.strip():
            entries.append((str(row["created_at"] or ""), role, text.strip()))
    first = next(
        (index for index, (_ts, role, text) in enumerate(entries)
         if role in (planner, "cindy") and _is_blocker_entry(text)),
        None)
    if first is None:
        return ""
    recent = entries[first:][-_BLOCKER_HISTORY_LIMIT:]
    lines = ["## 规划阻塞处理历史（跨轮，只读）"]
    for _ts, role, text in recent:
        clipped = (text if len(text) <= _BLOCKER_ENTRY_CLIP
                   else text[:_BLOCKER_ENTRY_CLIP] + "…")
        lines.append(f"- [{role}] {clipped}")
    lines.append(
        "规则：编号只用于标识；human 回复只解除它实际解决的条目。"
        "仍有剩余时只追问剩余项；全部解决后才提交草案。不得重复问已回答项。")
    return "\n".join(lines)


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
    history = _planning_blocker_history(conn, task, task_id)
    if history:
        parts.append(history)
    return "\n\n".join(parts)


# ---- warm 增量 ------------------------------------------------------------


def _warm_unread_block(conn: sqlite3.Connection, role: str,
                       task_id: str | None, slice_key: str | None,
                       *, slice_id: str | None = None) -> str:
    """warm 唤醒只带**新未读**（拉模式指针），不带完整时间线 transcript。"""
    if not task_id:
        return ""
    from . import agent_inbox

    count = agent_inbox.unread_count(
        conn, role, task_id, cycle_key=slice_key, slice_id=slice_id)
    if not count:
        return ""
    items = agent_inbox.items(
        conn, role, task_id, limit=3, cycle_key=slice_key, slice_id=slice_id)
    lines = "\n".join(f"- [{i['role']}] {i['text'][:300]}" for i in items)
    return (
        f"## 未读会话（{count} 条，最近 {len(items)} 条）\n{lines}\n\n"
        f"处理完反馈后执行 `anvil inbox commit --task {task_id} --up-to <最大消息 id>`；"
        f"完整未读用 `anvil inbox check --task {task_id}` 按需拉取（拉模式）。")


def _warm_state_block(conn: sqlite3.Connection, task: dict | None,
                      task_id: str | None) -> str:
    """warm 唤醒的简报/workflow **状态摘要**：只给变化与进度，不给正文。"""
    if not task:
        return ""
    lines = ["## 任务状态（增量）"]
    status = str(task.get("clarification_status") or "").strip()
    if status:
        lines.append(f"- 澄清状态：{status}")
    brief = task.get("intent_brief")
    if isinstance(brief, dict):
        shape = str(brief.get("plan_shape") or "").strip()
        if shape:
            lines.append(f"- 计划形态：{shape}")
        weight = str(brief.get("weight") or "").strip()
        if weight:
            lines.append(f"- 流程强度：{weight}")
    if task_id:
        try:
            from . import workflow as workflow_service
            wf = workflow_service.get_for_task(conn, task_id)
        except Exception:  # noqa: BLE001 —— 状态摘要失败不阻断增量唤醒
            wf = None
        if wf:
            steps = wf.get("steps") or []
            approved = sum(1 for s in steps if s.get("status") == "approved")
            lines.append(
                f"- workflow：{wf.get('id')} 状态={wf.get('status')} "
                f"（{approved}/{len(steps)} 步已通过）")
            active = [
                s for s in steps
                if s.get("status") in ("running", "pending", "todo")]
            for step in active[:3]:
                lines.append(
                    f"  - 当前/下一步：{step.get('step_id')} {step.get('title')}"
                    f"（{step.get('role_slug')}，{step.get('status')}）")
        if status in ("in_progress", "stale"):
            try:
                from . import brief_session
                q_state = brief_session.readonly_state(conn, task_id)
                context = brief_session.render_clarify_state_context(q_state)
                if context:
                    lines.append("")
                    lines.append(context)
            except Exception:  # noqa: BLE001 —— 问题状态注入失败不阻断增量唤醒
                pass
    # 只有状态本身：没有实际状态行时不要产出空块。
    return "\n".join(lines) if len(lines) > 1 else ""


def _build_warm_sections(conn: sqlite3.Connection, *, role: str,
                         task: dict | None, task_id: str | None,
                         slice_key: str | None, wake_note: str | None,
                         handoff: str | None = None,
                         slice_id: str | None = None,
                         recitation_text: str = "",
                         planning_feedback_text: str = "") -> list[dict]:
    """warm 包只含增量区块：handoff、wake note、新未读、状态、进度便签。"""
    sections: list[dict] = []
    if handoff and str(handoff).strip():
        sections.append(_section("handoff", "timeline", str(handoff).strip()))
    if wake_note and str(wake_note).strip():
        sections.append(_section(
            "wake_note", "stage", "## 回到原切片上下文\n" + str(wake_note).strip()))
    unread = _warm_unread_block(conn, role, task_id, slice_key,
                                slice_id=slice_id)
    if unread:
        sections.append(_section("unread", "unread", unread))
    state = _warm_state_block(conn, task, task_id)
    if state:
        sections.append(_section("task_state", "state", state))
    # #377：五行进度便签放在增量末尾；不重发协议/时间线。
    if recitation_text and str(recitation_text).strip():
        sections.append(_section(
            "recitation", "recitation", str(recitation_text)))
    if planning_feedback_text and str(planning_feedback_text).strip():
        sections.append(_section(
            "planning_feedback", "planning_feedback",
            str(planning_feedback_text)))
    return sections


# ---- 装配入口 -------------------------------------------------------------


def build_wake_packet(conn: sqlite3.Connection, *, run_id: str | None,
                      role: str, task_id: str | None, stage: str,
                      warm: bool = False, prompt: str | None = None,
                      slice_key: str | None = None,
                      slice_id: str | None = None,
                      wake_note: str | None = None,
                      handoff: str | None = None,
                      budget_chars: int | None = None,
                      memo=None,
                      dedupe_projection: bool = False) -> WakePacket:
    """装配一次唤醒的上下文包。

    简报、Roster、知识、时间线、任务契约都在调用时从 DB 实时读取。
    ``warm``（native session 已存在且 ``cic_pending=false``）只产出**增量**：
    wake note + 新未读 + 简报/workflow 状态摘要；不带阶段协议、简报全文、
    Roster、知识、时间线或 transcript，避免重复阅读与双份注入。
    """
    allowed_stages = WARM_PACKET_STAGES if warm else PACKET_STAGES
    if stage not in allowed_stages:
        raise ValueError(f"unsupported packet stage: {stage!r}")
    from . import tasks as tasks_service

    run: dict | None = None
    if run_id:
        row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        run = dict(row) if row is not None else None
        if prompt is None:
            prompt = (run or {}).get("prompt") or ""
    prompt = prompt or ""
    # #337: read role principles from the run's pinned published snapshot, not
    # the live role home. A pinned run whose snapshot has drifted fails closed.
    home = None
    if run is not None:
        from . import role_space
        try:
            home = role_space.run_home_for_row(conn, run)
        except role_space.SnapshotUnavailable as exc:
            from . import ledger as ledger_service
            from . import runs as runs_service
            from ..util import now_iso
            from .. import run_status
            runs_service.set_status(
                conn, run["id"], "failed", ended_at=now_iso(),
                failure_class="role_snapshot_unavailable",
                failure_message=str(exc),
                from_statuses=run_status.ACTIVE_RUN_STATUSES)
            ledger_service.emit_audit(
                conn, role_slug=run.get("role_slug"),
                task_id=run.get("task_id"), action="run.snapshot_unavailable",
                payload={"role": run.get("role_slug"), "run_id": run["id"],
                         "version": run.get("role_snapshot_version"),
                         "reason": str(exc)})
            conn.commit()
            raise
    # v1.81 #282: a pinned planner run must stop before any brief is rendered if
    # the live confirmed version/status no longer matches its pin. Legacy runs
    # with a NULL pin keep today's live-read behavior.
    if stage == STAGE_PLANNING and run is not None:
        from . import clarification
        clarification.require_current_brief(conn, run)
    budget = int(
        budget_chars if budget_chars is not None
        else max(1000, int(config.CIC_COLD_BUDGET_CHARS or 32000)))

    task = tasks_service.get(conn, task_id) if task_id else None

    # #377：五行进度便签。由持久任务状态重建并写回 notes，冷包与 warm 增量
    # 末尾都注入；写入失败或 flag 关闭时为空，绝不影响唤醒。
    recitation_text = ""
    if getattr(config, "RECITATION_ENABLED", False) and task_id:
        from . import recitation
        try:
            recitation_text = recitation.render_for_wake(
                conn, role=role, task_id=task_id, run_id=run_id,
                slice_key=slice_key, slice_id=slice_id)
        except Exception:  # noqa: BLE001 —— 便签失败不阻断唤醒
            recitation_text = ""

    # #391：Cindy 的规划/修订包 JIT 注入 top-k 未处理 PlanningFeedback。
    planning_feedback_text = ""
    if stage == STAGE_PLANNING and task_id:
        from . import planning_feedback
        try:
            planning_feedback_text = planning_feedback.render_block(
                conn, task_id)
        except Exception:  # noqa: BLE001 —— 反馈失败不阻断规划
            planning_feedback_text = ""

    if warm:
        # warm 唤醒：只投递增量，不重复完整上下文包。
        sections = _build_warm_sections(
            conn, role=role, task=task, task_id=task_id,
            slice_key=slice_key, wake_note=wake_note, handoff=handoff,
            slice_id=slice_id,
            recitation_text=recitation_text,
            planning_feedback_text=planning_feedback_text)
        text = "\n\n".join(
            section.pop("text") for section in sections if section["text"])
        return WakePacket(
            run_id=run_id, role=role, task_id=task_id, slice_key=slice_key,
            stage=stage, warm=True, protocol="", contract="",
            sections=tuple(sections), text=text, budget_chars=budget,
            overrun_chars=max(0, len(text) - budget),
            manifest_blocks=(),
        )

    # #372: the per-step subagent hint travels with the cold wake packet. It
    # must not live in the projected instruction file (that is the stable L0
    # layer) and it grants only read-only investigation.
    subagent_hint_text = ""
    if run is not None:
        try:
            from . import subagent_hint as subagent_hint_service
            if subagent_hint_service.enabled(conn, run):
                subagent_hint_text = subagent_hint_service.render_block()
        except Exception:  # noqa: BLE001 — hint failure never blocks the wake
            subagent_hint_text = ""

    protocol = stage_protocol(stage, conn=conn, run=run, task=task)
    contract = _contract_block(task, slice_key)
    # 简报草稿/Roster 只属于规划与澄清阶段；步骤/回复包不重复这些规划区块。
    if stage in _BRIEF_STAGES:
        brief = _brief_block(conn, task, stage)
        roster = _roster_block(conn, task_id)
    else:
        brief = ""
        roster = ""
    clarify_state = (
        _clarify_state_block(conn, task) if stage == STAGE_CLARIFY else "")

    if stage == STAGE_PLANNING:
        stage_input = _plan_stage_input(conn, task, task_id, prompt, protocol)
    elif stage == STAGE_STEP:
        # 步骤说明即最小阶段输入；时间线/知识由下方区块按切片范围提供。
        stage_input = _strip_stage_input(prompt, stage, "")
    else:
        stage_input = _strip_stage_input(prompt, stage, protocol)

    wake_text = (
        "## 回到原切片上下文\n" + str(wake_note).strip()
        if wake_note and str(wake_note).strip() else "")
    # 固定区块不受知识/时间线预算挪动，先算出它们占用的字符数。
    # #377：进度便签是固定小区块，计入整包预算但放在上下文末尾。
    fixed_texts = [t for t in (wake_text, stage_input, protocol,
                               brief, clarify_state, roster, contract,
                               subagent_hint_text,
                               recitation_text, planning_feedback_text) if t]
    fixed_len = len("\n\n".join(fixed_texts))

    def _assemble(knowledge: str, timeline: str) -> tuple[list[dict], str]:
        sections: list[dict] = []
        if wake_text:
            sections.append(_section("wake_note", "stage", wake_text))
        if stage_input:
            sections.append(_section("stage_input", "stage", stage_input))
        sections.append(_section("protocol", "protocol", protocol))
        if brief:
            sections.append(_section("brief", "brief", brief))
        if clarify_state:
            sections.append(_section(
                "clarification_state", "state", clarify_state))
        if roster:
            sections.append(_section("roster", "roster", roster))
        if knowledge:
            sections.append(_section("knowledge", "knowledge", knowledge))
        if timeline:
            sections.append(_section("timeline", "timeline", timeline))
        if contract:
            sections.append(_section("contract", "task_contract", contract))
        if subagent_hint_text:
            sections.append(_section(
                "subagent_hint", "subagent_hint", subagent_hint_text))
        if planning_feedback_text:
            sections.append(_section(
                "planning_feedback", "planning_feedback",
                planning_feedback_text))
        # #377：便签固定放在上下文末尾，减少目标漂移与重复探索。
        if recitation_text:
            sections.append(_section(
                "recitation", "recitation", recitation_text))
        text = "\n\n".join(
            section.pop("text") for section in sections if section["text"])
        return sections, text

    skip_names = _PROJECTION_L0_BLOCKS if dedupe_projection else frozenset()
    # reply 的阶段输入就是触发消息；时间线里同一条不再重复出现。
    dedupe_text = (
        stage_input if (dedupe_projection and stage == STAGE_REPLY) else "")
    # 第一遍沿用历史分配（知识+时间线共享全部预算），保证未超预算时内容不变。
    knowledge_text, timeline_text, manifest_blocks = _pack_context(
        conn, role, task_id, slice_key, budget, memo=memo, slice_id=slice_id,
        run_id=run_id, home=home, skip_names=skip_names,
        dedupe_text=dedupe_text)
    sections, text = _assemble(knowledge_text, timeline_text)
    overrun = max(0, len(text) - budget)
    if overrun:
        # 超预算：固定区块之外的全部区块也要计入预算，把剩余额度再分给
        # 知识/时间线。每个新增区块的 "\n\n" 分隔符按 2 字符预留。
        reserve = 4 if fixed_texts else 2
        remaining = max(0, budget - fixed_len - reserve)
        knowledge_text, timeline_text, manifest_blocks = _pack_context(
            conn, role, task_id, slice_key, remaining, memo=memo,
            slice_id=slice_id, run_id=run_id, home=home,
            skip_names=skip_names, dedupe_text=dedupe_text)
        sections, text = _assemble(knowledge_text, timeline_text)
        overrun = max(0, len(text) - budget)

    return WakePacket(
        run_id=run_id, role=role, task_id=task_id, slice_key=slice_key,
        stage=stage, warm=warm, protocol=protocol, contract=contract,
        sections=tuple(sections), text=text, budget_chars=budget,
        overrun_chars=overrun, manifest_blocks=tuple(manifest_blocks),
    )


def record_packet(conn: sqlite3.Connection, packet: WakePacket) -> int | None:
    """写入 ``context_manifests(kind=packet)``：stage、区块与预算。"""
    from . import context_manifest

    blocks = list(packet.sections) + list(packet.manifest_blocks)
    return context_manifest.record(
        conn, run_id=packet.run_id, role_slug=packet.role,
        task_id=packet.task_id, slice_key=packet.slice_key, kind="packet",
        stage=packet.stage, budget_chars=packet.budget_chars,
        total_chars=len(packet.text), overrun_chars=packet.overrun_chars,
        blocks=blocks)


__all__ = [
    "PACKET_STAGES",
    "STAGE_CLARIFY",
    "STAGE_FINDINGS",
    "STAGE_PLANNING",
    "STAGE_REPLY",
    "STAGE_STEP",
    "STAGE_TASK",
    "WARM_PACKET_STAGES",
    "WakePacket",
    "build_wake_packet",
    "packet_stage_for_run",
    "record_packet",
    "stage_from_prompt",
    "stage_protocol",
    "warm_packet_stage_for_run",
]
