"""按 Context Address 组装的公开 ``context_packet``（v1.8x #221）。

这是 v1.8x 的公开上下文入口：按地址类型（Flat Slice / Loop first /
Loop subsequent / Verify / Task clarify / Reply Run）组装必选与可选区块，
并把实际交付、版本、裁剪、session mode、恢复位置与 candidate 写入
``context_manifests``。旧的 CIC/``WakePacket`` 路径保持不变。

关键规则（spec §4.8）：

- 必选区块永不裁剪；预算不足先裁可选区块，manifest 记录原因；
- 必选输入缺失时默认抛 ``MissingRequiredInput``；``allow_blocked=True``
  时返回 ``blocked`` 包并在 manifest 记录 ``missing_required``；
- ``CIC`` 仅是内部名，公开名是 ``context_packet``。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass

from .. import config
from ..util import jloads
from . import subagent_hint

ADDRESS_FLAT_SLICE = "flat_slice"
ADDRESS_LOOP_FIRST_SLICE = "loop_first_slice"
ADDRESS_LOOP_SUBSEQUENT_SLICE = "loop_subsequent_slice"
ADDRESS_VERIFY_SLICE = "verify_slice"
ADDRESS_TASK_CLARIFY = "task_clarify"
ADDRESS_TASK_WAKE = "task_wake"
ADDRESS_REPLY_RUN = "reply_run"
ADDRESS_GLOBAL = "global"

#: Version of the public manifest/explain document delivered to agents.
#: Bump when the documented keys change (see contracts/context_manifest_schema.json).
MANIFEST_SCHEMA_VERSION = 2

#: Top-level coordinates every manifest/explain document exposes.
MANIFEST_COORDINATES = (
    "task_id",
    "workflow_id",
    "loop_item_id",
    "cycle_id",
    "slice_id",
    "logical_step_id",
    "run_id",
    "attempt_id",
    "stage",
    "role_slug",
    "address_type",
)

ADDRESS_TYPES = (
    ADDRESS_FLAT_SLICE,
    ADDRESS_LOOP_FIRST_SLICE,
    ADDRESS_LOOP_SUBSEQUENT_SLICE,
    ADDRESS_VERIFY_SLICE,
    ADDRESS_TASK_CLARIFY,
    ADDRESS_TASK_WAKE,
    ADDRESS_REPLY_RUN,
    ADDRESS_GLOBAL,
)

# 每种地址必须交付的区块名。缺失即阻塞（spec §4.8 “必须注入”）。
REQUIRED_BLOCKS: dict[str, tuple[str, ...]] = {
    ADDRESS_FLAT_SLICE: (
        "slice_contract", "step_entry_acceptance", "dependency_evidence",
        "task_shared"),
    ADDRESS_LOOP_FIRST_SLICE: (
        "cycle_spec", "entry_materials", "split_plan", "task_shared"),
    ADDRESS_LOOP_SUBSEQUENT_SLICE: (
        "working_set", "logical_step_contract", "dependency_outputs"),
    ADDRESS_VERIFY_SLICE: (
        "candidate_version", "acceptance_rules", "agent_evidence",
        "prior_findings"),
    ADDRESS_TASK_CLARIFY: (
        "intent_brief", "understanding_contract", "roster", "plan_shape"),
    ADDRESS_TASK_WAKE: (
        "task_shared", "understanding_contract"),
    ADDRESS_REPLY_RUN: (
        "reply_addresses", "message", "authorized_candidate", "reply_scope"),
    ADDRESS_GLOBAL: (),
}

# 禁止注入（spec §4.8）。命中说明组装逻辑越界。
FORBIDDEN_BLOCKS: dict[str, tuple[str, ...]] = {
    ADDRESS_FLAT_SLICE: ("cycle_spec", "entry_materials"),
    ADDRESS_LOOP_FIRST_SLICE: ("sibling_conversation",),
    ADDRESS_LOOP_SUBSEQUENT_SLICE: ("entry_materials", "sibling_conversation"),
    ADDRESS_VERIFY_SLICE: ("implementer_conversation",),
    ADDRESS_TASK_CLARIFY: ("sibling_conversation",),
    ADDRESS_TASK_WAKE: (
        "cycle_spec", "entry_materials", "sibling_conversation"),
    ADDRESS_REPLY_RUN: ("work_slot_takeover",),
    ADDRESS_GLOBAL: ("sibling_conversation", "work_slot_takeover"),
}

_VERIFY_WORDS = ("verify", "verification", "repair", "fix", "验证", "修复")

# 公开阶段名（原先由 legacy assembler 拥有；canonical packet 现在
# 自行拥有这些共享 helper，避免反向依赖 legacy 私有函数）。
STAGE_PLANNING = "planning"
STAGE_CLARIFY = "clarify"
STAGE_STEP = "step"
STAGE_REPLY = "reply"
STAGE_TASK = "task"
STAGE_FINDINGS = "findings"
_STAGE_MARKERS = {
    STAGE_PLANNING: "[anvil:plan]",
    STAGE_CLARIFY: "[anvil:clarify]",
    STAGE_REPLY: "[anvil:reply]",
}


def stage_from_prompt(prompt: str) -> str | None:
    """按 run prompt 标记识别规划/澄清阶段（兼容未写 stage 列的 run）。"""
    if prompt.startswith("[anvil:plan]"):
        return STAGE_PLANNING
    if prompt.startswith("[anvil:clarify]"):
        return STAGE_CLARIFY
    if prompt.startswith("[anvil:reply]"):
        return STAGE_REPLY
    return None


def stage_protocol(stage: str, *, conn: sqlite3.Connection | None = None,
                   run: dict | None = None, task: dict | None = None) -> str:
    """阶段协议（与投影/提示词同一来源，不反向依赖 graph 私有 helper）。"""
    from ..graph import render

    if stage == STAGE_PLANNING:
        return render.PLANNING_PROTOCOL + "\n\n" + render.REVISION_PROTOCOL
    if stage == STAGE_CLARIFY:
        return render.CLARIFY_PROTOCOL
    if stage == STAGE_STEP:
        return render.STEP_PROTOCOL
    if stage == STAGE_REPLY:
        return render.REPLY_PROTOCOL
    raise ValueError(f"unknown packet stage: {stage!r}")


def _strip_stage_input(run_prompt: str, stage: str,
                       protocol: str = "") -> str:
    """从冻结的 run prompt 中取出最小阶段输入（去掉标记与协议）。"""
    text = str(run_prompt or "")
    marker = _STAGE_MARKERS.get(stage)
    if marker and text.startswith(marker):
        text = text[len(marker):]
    text = text.lstrip("\n")
    if protocol and text.startswith(protocol):
        text = text[len(protocol):]
    return text.strip()


def clarify_state_context(conn: sqlite3.Connection,
                          task_id: str | None) -> str:
    """Server-injected remaining blocking/open questions + state summary."""
    if not task_id:
        return ""
    from . import brief_session

    try:
        state = brief_session.readonly_state(conn, task_id)
    except Exception:  # noqa: BLE001 —— 状态注入失败不阻断唤醒
        return ""
    if str(state.get("status") or "none") not in ("in_progress", "stale"):
        return ""
    return brief_session.render_clarify_state_context(state)


def warm_unread_block(conn: sqlite3.Connection, role: str,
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


def warm_state_block(conn: sqlite3.Connection, task: dict | None,
                     task_id: str | None) -> str:
    """warm 唤醒的简报/workflow **状态摘要**：只给变化与进度，不给正文。"""
    if not task:
        return ""
    lines = ["## 任务状态（增量）"]
    if task_id:
        lines.append(f"- 当前任务 ID：{task_id}")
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
            context = clarify_state_context(conn, task_id)
            if context:
                lines.append("")
                lines.append(context)
    # 只有状态本身：没有实际状态行时不要产出空块。
    return "\n".join(lines) if len(lines) > 1 else ""


class ContextPacketError(Exception):
    """Base class for fail-closed context packet errors."""

    def __init__(self, address: "ContextAddress", reason: str):
        self.address = address
        self.reason = reason
        super().__init__(reason)


class MissingRequiredInput(ContextPacketError):
    """必选输入缺失，阻断本次上下文包交付。"""

    def __init__(self, address: "ContextAddress", missing: list[str]):
        self.address = address
        self.missing = list(dict.fromkeys(str(m) for m in missing))
        reason = (
            f"context packet for {address.address_type} is missing required "
            f"blocks: {', '.join(self.missing)}; required blocks are never "
            "trimmed and no legacy fallback is used. Provide the missing "
            f"inputs for address {address.as_dict()} and retry.")
        super().__init__(address, reason)


class InvalidContextAddress(ContextPacketError):
    """非法或跨 Workflow/Task 的 Context Address，必须拒绝。"""

    def __init__(self, address: "ContextAddress", errors: list[str]):
        self.errors = list(errors)
        reason = (
            f"context address rejected for {address.address_type}: "
            f"{'; '.join(self.errors)}. Fix the address coordinates "
            f"({address.as_dict()}) so they belong to one task/workflow/slice "
            "and retry.")
        super().__init__(address, reason)


class ForbiddenBlockIncluded(ContextPacketError):
    """组装结果包含地址禁止注入的区块，必须拒绝（越权）。"""

    def __init__(self, address: "ContextAddress", blocks: list[str]):
        self.blocks = list(blocks)
        reason = (
            f"context packet for {address.address_type} attempted to include "
            f"forbidden blocks: {', '.join(self.blocks)}; cross-address or "
            f"out-of-scope content is rejected. Remove it from address "
            f"{address.as_dict()} and retry.")
        super().__init__(address, reason)


@dataclass(frozen=True)
class ContextAddress:
    """稳定 Context Address（不含 attempt；attempt 只进 Run/Manifest）。"""

    address_type: str
    task_id: str | None = None
    workflow_id: str | None = None
    loop_item_id: str | None = None
    cycle_id: str | None = None
    slice_id: str | None = None
    logical_step_id: str | None = None
    stage: str = "work"
    role_slug: str | None = None
    run_id: str | None = None
    attempt_id: str | None = None
    reply_run_id: str | None = None
    is_entry_slice: bool = False
    cycle_key: str | None = None

    def as_dict(self) -> dict:
        return {
            "type": self.address_type,
            "address_type": self.address_type,
            "task_id": self.task_id,
            "workflow_id": self.workflow_id,
            "loop_item_id": self.loop_item_id,
            "cycle_id": self.cycle_id,
            "cycle_key": self.cycle_key,
            "slice_id": self.slice_id,
            "logical_step_id": self.logical_step_id,
            "stage": self.stage,
            "cycle_key": self.cycle_key,
            "role_slug": self.role_slug,
            "run_id": self.run_id,
            "attempt_id": self.attempt_id,
            "reply_run_id": self.reply_run_id,
            "is_entry_slice": self.is_entry_slice,
        }

    def validate(self, conn: sqlite3.Connection | None = None) -> list[str]:
        """完整地址 = 必填齐全 + 禁用坐标不存在 + 持久化归属一致。

        Pure address-shape checks always run. When ``conn`` is supplied the
        resolved task/workflow/slice/cycle ownership is also verified so a
        cross-workflow or cross-task coordinate is rejected fail-closed.
        Returns a list of actionable errors (empty = valid).
        """
        errors: list[str] = []
        if self.address_type not in ADDRESS_TYPES:
            errors.append(f"unknown address type {self.address_type!r}")
            return errors
        if self.address_type == ADDRESS_FLAT_SLICE:
            if not self.task_id:
                errors.append("flat_slice requires task_id")
            if not self.workflow_id:
                errors.append("flat_slice requires workflow_id")
            if not self.slice_id:
                errors.append("flat_slice requires slice_id")
            for key in ("cycle_id", "loop_item_id", "logical_step_id"):
                if getattr(self, key):
                    errors.append(
                        f"flat_slice must not carry {key} coordinate")
        elif self.address_type in (ADDRESS_LOOP_FIRST_SLICE,
                                   ADDRESS_LOOP_SUBSEQUENT_SLICE):
            for key in ("task_id", "workflow_id", "loop_item_id", "cycle_id",
                        "slice_id", "logical_step_id"):
                if not getattr(self, key):
                    errors.append(f"{self.address_type} requires {key}")
        elif self.address_type == ADDRESS_VERIFY_SLICE:
            for key in ("task_id", "workflow_id", "slice_id"):
                if not getattr(self, key):
                    errors.append(f"verify_slice requires {key}")
        elif self.address_type == ADDRESS_TASK_CLARIFY:
            if not self.task_id:
                errors.append("task_clarify requires task_id")
            for key in ("slice_id", "cycle_id", "loop_item_id",
                        "logical_step_id"):
                if getattr(self, key):
                    errors.append(f"task_clarify must not carry {key}")
        elif self.address_type == ADDRESS_TASK_WAKE:
            if not self.task_id:
                errors.append("task_wake requires task_id")
            for key in ("slice_id", "cycle_id", "loop_item_id",
                        "logical_step_id"):
                if getattr(self, key):
                    errors.append(f"task_wake must not carry {key}")
        elif self.address_type == ADDRESS_REPLY_RUN:
            if not self.task_id:
                errors.append("reply_run requires task_id")
        elif self.address_type == ADDRESS_GLOBAL:
            if not self.role_slug:
                errors.append("global requires role_slug")
            for key in ("task_id", "workflow_id", "slice_id", "cycle_id",
                        "loop_item_id", "logical_step_id"):
                if getattr(self, key):
                    errors.append(f"global must not carry {key}")
        if conn is not None:
            errors.extend(self._binding_errors(conn))
        return errors

    def _binding_errors(self, conn: sqlite3.Connection) -> list[str]:
        """Cross-task / cross-workflow / coordinate drift checks against DB."""
        errors: list[str] = []
        if self.task_id:
            row = conn.execute(
                "SELECT id FROM tasks WHERE id=?", (self.task_id,)).fetchone()
            if row is None:
                errors.append(f"task {self.task_id} not found")
        workflow_task = None
        if self.workflow_id:
            row = conn.execute(
                "SELECT task_id FROM workflows WHERE id=?",
                (self.workflow_id,)).fetchone()
            if row is None:
                errors.append(f"workflow {self.workflow_id} not found")
            else:
                workflow_task = row["task_id"]
                if self.task_id and workflow_task != self.task_id:
                    errors.append(
                        f"workflow {self.workflow_id} belongs to task "
                        f"{workflow_task}, not {self.task_id}")
        if self.slice_id:
            row = _slice_row(conn, workflow_id=self.workflow_id,
                             slice_id=self.slice_id)
            if row is None:
                other = conn.execute(
                    "SELECT workflow_id FROM workflow_slices WHERE slice_id=? "
                    "ORDER BY updated_at DESC LIMIT 1",
                    (self.slice_id,)).fetchone()
                if other is not None and self.workflow_id:
                    other_id = str(other["workflow_id"])
                    errors.append(
                        f"slice {self.slice_id} belongs to workflow "
                        f"{other_id}, not {self.workflow_id}")
                elif other is not None and self.task_id:
                    other_id = str(other["workflow_id"])
                    other_task = _task_id_for_workflow(conn, other_id)
                    if other_task and other_task != self.task_id:
                        errors.append(
                            f"slice {self.slice_id} belongs to task "
                            f"{other_task}, not {self.task_id}")
            else:
                row_workflow = str(row.get("workflow_id") or "")
                if self.workflow_id and row_workflow != self.workflow_id:
                    errors.append(
                        f"slice {self.slice_id} belongs to workflow "
                        f"{row_workflow}, not {self.workflow_id}")
                for key in ("loop_item_id", "cycle_id", "logical_step_id"):
                    value = row.get(key) or None
                    requested = getattr(self, key) or None
                    if requested and value != requested:
                        errors.append(
                            f"slice {self.slice_id} has {key} {value!r}, "
                            f"not {requested!r}")
                if self.address_type == ADDRESS_FLAT_SLICE and (
                        row.get("loop_item_id") or row.get("cycle_id")
                        or row.get("logical_step_id")):
                    errors.append(
                        f"flat_slice {self.slice_id} resolves to a loop slice "
                        "with loop/cycle/logical coordinates")
        if self.cycle_id:
            row = conn.execute(
                "SELECT workflow_id, loop_item_id FROM cycles WHERE cycle_id=?",
                (self.cycle_id,)).fetchone()
            if row is not None:
                if self.workflow_id and row["workflow_id"] != self.workflow_id:
                    errors.append(
                        f"cycle {self.cycle_id} belongs to workflow "
                        f"{row['workflow_id']}, not {self.workflow_id}")
                if (self.loop_item_id
                        and row["loop_item_id"] != self.loop_item_id):
                    errors.append(
                        f"cycle {self.cycle_id} belongs to loop "
                        f"{row['loop_item_id']}, not {self.loop_item_id}")
        return errors


def _forbidden_present(address_type: str, blocks) -> list[str]:
    forbidden = FORBIDDEN_BLOCKS.get(address_type, ())
    if not forbidden:
        return []
    names = {
        str(block.get("name"))
        for block in blocks
        if isinstance(block, dict) and block.get("name")
    }
    return [name for name in forbidden if name in names]


@dataclass
class ContextPacket:
    """一次按地址组装的上下文包。``blocks`` 只含 manifest 元数据。"""

    address: ContextAddress
    role_slug: str
    text: str
    blocks: tuple[dict, ...]
    budget_chars: int
    warm: bool = False
    blocked: bool = False
    missing_required: tuple[str, ...] = ()
    requested_session_mode: str | None = None
    actual_session_mode: str | None = None
    recovery_point_verified: bool = False
    recovery_location: str | None = None
    candidate_version: str | None = None
    overrun_chars: int = 0
    omitted: tuple[dict, ...] = ()
    degrade_reason: str | None = None

    def __post_init__(self) -> None:
        forbidden = _forbidden_present(self.address.address_type, self.blocks)
        if forbidden:
            raise ForbiddenBlockIncluded(self.address, forbidden)

    @property
    def total_chars(self) -> int:
        return len(self.text)

    @property
    def trims(self) -> list[dict]:
        out: list[dict] = []
        seen: set[str] = set()
        for block in (*self.blocks, *self.omitted):
            if (block.get("reason") in ("budget", "truncated")
                    or block.get("truncated")):
                key = str(block.get("name"))
                if key not in seen:
                    seen.add(key)
                    out.append(dict(block))
        return out

    def render(self) -> str:
        return self.text

    def coordinates(self) -> dict:
        """Canonical Context Address plus run/attempt metadata."""
        return {
            "task_id": self.address.task_id,
            "workflow_id": self.address.workflow_id,
            "loop_item_id": self.address.loop_item_id,
            "cycle_id": self.address.cycle_id,
            "slice_id": self.address.slice_id,
            "logical_step_id": self.address.logical_step_id,
            "run_id": self.address.run_id,
            "attempt_id": self.address.attempt_id,
            "stage": self.address.stage,
            "role_slug": self.role_slug,
            "address_type": self.address.address_type,
        }

    def manifest(self) -> dict:
        return {
            "schema_version": MANIFEST_SCHEMA_VERSION,
            "address": self.address.as_dict(),
            "coordinates": self.coordinates(),
            "run_id": self.address.run_id,
            "attempt_id": self.address.attempt_id,
            "role_slug": self.role_slug,
            "stage": self.address.stage,
            "address_type": self.address.address_type,
            "warm": self.warm,
            "blocked": self.blocked,
            "missing_required": list(self.missing_required),
            "budget_chars": self.budget_chars,
            "total_chars": self.total_chars,
            "overrun_chars": self.overrun_chars,
            "required_blocks": list(REQUIRED_BLOCKS.get(
                self.address.address_type, ())),
            "blocks": [dict(b) for b in self.blocks],
            "omitted": [dict(b) for b in self.omitted],
            "trims": self.trims,
            "delivery_status": "blocked" if self.blocked else "delivered",
            "degrade_reason": self.degrade_reason,
            "session": {
                "requested_mode": self.requested_session_mode,
                "actual_mode": self.actual_session_mode,
                "recovery_point_verified": self.recovery_point_verified,
                "recovery_location": self.recovery_location,
                "reason": self.degrade_reason,
            },
            "candidate_version": self.candidate_version,
        }


@dataclass
class _Block:
    name: str
    text: str
    required: bool = False
    kind: str | None = None
    scope: str | None = None
    source: str | None = None
    source_ids: tuple = ()
    version: str | None = None
    digest: str | None = None
    read_only: bool = False

    def manifest(self, *, injected: bool, chars: int, reason: str,
                 truncated: bool = False) -> dict:
        ids = list(self.source_ids) if self.source_ids else (
            [self.source] if self.source is not None else [])
        return {
            "name": self.name,
            "kind": self.kind,
            "scope": self.scope,
            "source": self.source,
            "source_ids": ids,
            "version": self.version,
            "digest": self.digest,
            "required": self.required,
            "read_only": self.read_only,
            "chars": chars,
            "injected": injected,
            "reason": reason,
            "truncated": truncated,
            "delivery": "inline" if injected else "none",
        }


# ---- 地址解析 -------------------------------------------------------------


def _fetch_run(conn: sqlite3.Connection, run_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    return dict(row) if row is not None else None


def _slice_row(conn: sqlite3.Connection, *, workflow_id: str | None,
               slice_id: str | None) -> dict | None:
    if not slice_id:
        return None
    if workflow_id:
        row = conn.execute(
            "SELECT * FROM workflow_slices WHERE workflow_id=? AND slice_id=? "
            "LIMIT 1", (workflow_id, slice_id)).fetchone()
        return dict(row) if row is not None else None
    row = conn.execute(
        "SELECT * FROM workflow_slices WHERE slice_id=? "
        "ORDER BY updated_at DESC LIMIT 1", (slice_id,)).fetchone()
    return dict(row) if row is not None else None


def _task_id_for_workflow(conn: sqlite3.Connection,
                          workflow_id: str | None) -> str | None:
    if not workflow_id:
        return None
    row = conn.execute("SELECT task_id FROM workflows WHERE id=?",
                       (workflow_id,)).fetchone()
    return row["task_id"] if row is not None else None


def _classify_slice(row: dict | None, *, stage: str) -> str:
    if stage in ("reply",):
        return ADDRESS_REPLY_RUN
    if row is None:
        # No canonical Slice row: address migration is the compatibility path.
        return ADDRESS_FLAT_SLICE
    slice_kind = str(row.get("slice_kind") or "flat")
    if slice_kind == "flat":
        return ADDRESS_FLAT_SLICE
    if slice_kind == "loop_slice":
        logical = str(row.get("logical_step_id") or "").lower()
        title = str(row.get("title") or "").lower()
        if (row.get("verifier_role")
                or any(word in logical or word in title for word in _VERIFY_WORDS)):
            return ADDRESS_VERIFY_SLICE
        if int(row.get("is_entry_slice") or 0):
            return ADDRESS_LOOP_FIRST_SLICE
        return ADDRESS_LOOP_SUBSEQUENT_SLICE
    # decision_gate / split_plan / external: non-loop Slice semantics.
    return ADDRESS_FLAT_SLICE


def resolve_address(conn: sqlite3.Connection, *, run_id: str | None = None,
                    task_id: str | None = None, workflow_id: str | None = None,
                    slice_id: str | None = None, stage: str | None = None,
                    role_slug: str | None = None,
                    reply_run_id: str | None = None,
                    address_type: str | None = None) -> ContextAddress:
    """从 run/地址坐标解析出稳定 Context Address。"""
    run = _fetch_run(conn, run_id) if run_id else None
    if run:
        task_id = task_id or run.get("task_id")
        workflow_id = workflow_id or run.get("workflow_id")
        slice_id = slice_id or run.get("step_id")
        stage = stage or run.get("stage")
        role_slug = role_slug or run.get("role_slug")
        if not stage and not slice_id:
            # 兼容未写 stage 列的规划/澄清/回复 run：沿用 prompt 标记判定。
            prompt = run.get("prompt") or ""
            marker_stage = stage_from_prompt(prompt)
            if marker_stage:
                stage = marker_stage
    stage = str(stage or ("work" if slice_id else "")).strip()

    row = _slice_row(conn, workflow_id=workflow_id, slice_id=slice_id)
    if row is not None:
        workflow_id = workflow_id or row.get("workflow_id")
        slice_id = slice_id or row.get("slice_id")
    if not task_id:
        task_id = _task_id_for_workflow(conn, workflow_id)

    if stage == "reply" or reply_run_id:
        kind = ADDRESS_REPLY_RUN
    elif address_type:
        kind = address_type
    elif not slice_id and not task_id and not workflow_id:
        kind = ADDRESS_GLOBAL
    elif not slice_id and stage in ("planning", "clarify"):
        # Task planning/clarify 共用 task 地址；stage 区分。
        kind = ADDRESS_TASK_CLARIFY
    elif not slice_id:
        kind = ADDRESS_TASK_WAKE if task_id else ADDRESS_GLOBAL
    else:
        kind = _classify_slice(row, stage=stage)

    loop_item_id = (row or {}).get("loop_item_id")
    cycle_id = (row or {}).get("cycle_id")
    logical_step_id = (row or {}).get("logical_step_id")
    cycle_key = (row or {}).get("cycle_key")
    if not cycle_key and run:
        cycle_key = run.get("cycle_key") or run.get("slice_key")
    if cycle_id:
        cycle_row = conn.execute(
            "SELECT cycle_key FROM cycles WHERE cycle_id=?",
            (cycle_id,)).fetchone()
        if cycle_row is not None:
            cycle_key = cycle_row["cycle_key"]
    return ContextAddress(
        address_type=kind,
        task_id=task_id,
        workflow_id=workflow_id,
        loop_item_id=loop_item_id,
        cycle_id=cycle_id,
        slice_id=slice_id,
        logical_step_id=logical_step_id,
        stage=stage or "work",
        role_slug=role_slug,
        run_id=run_id,
        attempt_id=(run or {}).get("attempt_id"),
        reply_run_id=reply_run_id,
        is_entry_slice=bool(int((row or {}).get("is_entry_slice") or 0)),
        cycle_key=cycle_key,
    )


# ---- 数据读取 -------------------------------------------------------------


def _task(conn: sqlite3.Connection, task_id: str | None) -> dict | None:
    if not task_id:
        return None
    row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if row is None:
        return None
    task = dict(row)
    task["tags"] = jloads(task.get("tags_json"), [])
    task["acceptance"] = jloads(task.get("acceptance_json"), [])
    return task


def _cycle(conn: sqlite3.Connection, cycle_id: str | None) -> dict | None:
    if not cycle_id:
        return None
    row = conn.execute("SELECT * FROM cycles WHERE cycle_id=?",
                       (cycle_id,)).fetchone()
    if row is None:
        return None
    cycle = dict(row)
    for key in ("delivers", "acceptance", "entry", "blocked_by"):
        cycle[key] = jloads(cycle.get(f"{key}_json"), [])
    return cycle


def _materials(conn: sqlite3.Connection, cycle_id: str | None) -> list[dict]:
    if not cycle_id:
        return []
    return [dict(row) for row in conn.execute(
        "SELECT * FROM cycle_materials WHERE cycle_id=? ORDER BY material_id",
        (cycle_id,))]


def _split_plan(conn: sqlite3.Connection, cycle: dict | None) -> dict | None:
    if not cycle:
        return None
    row = conn.execute("SELECT * FROM cycle_split_plans WHERE plan_id=?",
                       (cycle.get("split_plan_id"),)).fetchone()
    return dict(row) if row is not None else None


def _candidate(conn: sqlite3.Connection, *, workflow_id: str | None,
               slice_id: str | None) -> dict | None:
    row = conn.execute(
        "SELECT * FROM candidate_versions WHERE "
        "(workflow_id=? OR workflow_id IS NULL) "
        "AND (slice_id=? OR slice_id IS NULL) "
        "ORDER BY (slice_id=?) DESC, (workflow_id=?) DESC, created_at DESC "
        "LIMIT 1",
        (workflow_id, slice_id, slice_id, workflow_id)).fetchone()
    return dict(row) if row is not None else None


def _agent_evidence(conn: sqlite3.Connection, *,
                    workflow_id: str | None,
                    slice_id: str | None) -> list[dict]:
    return [dict(row) for row in conn.execute(
        "SELECT * FROM agent_evidence WHERE workflow_id=? AND slice_id=? "
        "ORDER BY submitted_at DESC LIMIT 10", (workflow_id, slice_id))]


def _prior_findings(conn: sqlite3.Connection, *, task_id: str | None,
                    workflow_id: str | None,
                    slice_id: str | None) -> list[dict]:
    rows = conn.execute(
        "SELECT id, title, severity, status, created_at FROM task_findings "
        "WHERE task_id=? AND (step_id=? OR workflow_id=?) "
        "ORDER BY created_at DESC LIMIT 10",
        (task_id, slice_id, workflow_id)).fetchall()
    return [dict(row) for row in rows]


def _dependency_rows(conn: sqlite3.Connection, row: dict | None) -> list[dict]:
    deps = jloads((row or {}).get("depends_on_json"), [])
    out: list[dict] = []
    for dep_id in deps:
        dep = conn.execute(
            "SELECT * FROM workflow_slices WHERE workflow_id=? AND slice_id=?",
            ((row or {}).get("workflow_id"), dep_id)).fetchone()
        if dep is None:
            out.append({"slice_id": dep_id, "missing": True})
            continue
        d = dict(dep)
        run = conn.execute(
            "SELECT id, status, working_set_hash FROM runs "
            "WHERE workflow_id=? AND step_id=? ORDER BY started_at DESC LIMIT 1",
            (d["workflow_id"], dep_id)).fetchone()
        d["run"] = dict(run) if run is not None else None
        out.append(d)
    return out


def _dependency_satisfied(dep: dict) -> bool:
    if dep.get("missing"):
        return False
    status = str(dep.get("status") or "")
    if status in ("approved", "done", "skipped", "completed"):
        return True
    return dep.get("run") is not None


# ---- 区块构建 -------------------------------------------------------------


def _render_task_shared(task: dict | None, conn: sqlite3.Connection,
                        task_id: str | None) -> str:
    if not task:
        return ""
    lines = ["## 任务契约（共享）", f"- 任务 ID：{task['id']}",
             f"- 当前任务 ID：{task['id']}",
             f"- 标题：{task.get('title')}", f"- 状态：{task.get('status')}"]
    if task.get("description"):
        lines.append("- 描述（截断）：" + str(task["description"])[:1200])
    if task.get("acceptance"):
        lines.append("- 验收标准：")
        lines.extend(f"  {i}. {v}" for i, v in enumerate(task["acceptance"], 1))
    if task.get("repo"):
        lines.append(f"- 仓库：{task['repo']}")
    try:
        from . import task_knowledge
        shared = task_knowledge.render_for_task(conn, task_id, budget_chars=800)
        if shared:
            lines.append("\n" + shared)
    except Exception:  # noqa: BLE001 —— 任务知识失败不阻断包
        pass
    return "\n".join(lines)


def _render_slice_contract(row: dict | None) -> str:
    if not row:
        return ""
    lines = ["## Slice 契约", f"- slice_id：{row.get('slice_id')}",
             f"- 标题：{row.get('title')}",
             f"- 角色：{row.get('role_slug')}",
             f"- kind：{row.get('slice_kind')}"]
    if row.get("logical_step_id"):
        lines.append(f"- logical_step_id：{row['logical_step_id']}")
    if row.get("cycle_id"):
        lines.append(f"- cycle_id：{row['cycle_id']}")
    if row.get("instructions"):
        lines.append("- 说明：" + str(row["instructions"])[:1500])
    return "\n".join(lines)


def _render_entry_acceptance(row: dict | None) -> str:
    if not row:
        return ""
    entry = jloads(row.get("entry_json"), [])
    acceptance = jloads(row.get("acceptance_json"), [])
    lines = ["## 步骤准入 / 验收"]
    lines.append("- 准入：")
    lines.extend(f"  - {item}" for item in entry) if entry else lines.append(
        "  - （无显式准入物料）")
    lines.append("- 验收：")
    lines.extend(f"  - {item}" for item in acceptance) if acceptance else lines.append(
        "  - （无显式验收规则）")
    return "\n".join(lines)


def _render_dependencies(deps: list[dict]) -> str:
    if not deps:
        return "## 依赖证据\n- 无依赖"
    lines = ["## 依赖证据"]
    for dep in deps:
        if dep.get("missing"):
            lines.append(f"- {dep['slice_id']}：缺失")
            continue
        run = dep.get("run") or {}
        lines.append(
            f"- {dep.get('slice_id')}（{dep.get('title')}）："
            f"status={dep.get('status')} run={run.get('id') or '—'} "
            f"working_set={run.get('working_set_hash') or '—'}")
    return "\n".join(lines)


def _render_cycle_spec(cycle: dict | None) -> str:
    if not cycle:
        return ""
    lines = ["## Cycle 规格", f"- cycle_id：{cycle.get('cycle_id')}",
             f"- cycle_key：{cycle.get('cycle_key')}",
             f"- 标题：{cycle.get('title')}",
             f"- 状态：{cycle.get('state')}",
             f"- split_plan_id：{cycle.get('split_plan_id')}"]
    if cycle.get("delivers"):
        lines.append("- 交付物：" + "、".join(map(str, cycle["delivers"])))
    if cycle.get("acceptance"):
        lines.append("- 验收：" + "、".join(map(str, cycle["acceptance"])))
    if cycle.get("entry"):
        lines.append("- 入口物料：" + "、".join(map(str, cycle["entry"])))
    if cycle.get("blocked_by"):
        lines.append("- blocked_by：" + "、".join(map(str, cycle["blocked_by"])))
    return "\n".join(lines)


def _render_entry_materials(materials: list[dict], cycle: dict | None) -> str:
    if not materials and not (cycle or {}).get("entry"):
        return ""
    lines = ["## 入口物料（inline/ref）"]
    for material in materials:
        must = "必须读取" if material.get("must_read") else "参考"
        line = (f"- [{must}] {material.get('kind')}：{material.get('ref')}")
        if material.get("digest"):
            line += f"（digest={material['digest']}）"
        if material.get("archived_path"):
            line += f"（archive={material['archived_path']}）"
        lines.append(line)
    for item in (cycle or {}).get("entry") or []:
        if not any(str(item) == str(m.get("ref")) for m in materials):
            lines.append(f"- [入口] {item}")
    return "\n".join(lines)


def _render_split_plan(plan: dict | None) -> str:
    if not plan:
        return ""
    return "\n".join([
        "## Cycle Split Plan",
        f"- plan_id：{plan.get('plan_id')}",
        f"- 状态：{plan.get('state')}",
        f"- plan_hash：{plan.get('plan_hash')}",
        f"- producer_slice_id：{plan.get('producer_slice_id')}",
    ])


def _render_working_set(conn: sqlite3.Connection, version: str | None, *,
                        source: str | None) -> str:
    if not version:
        return ""
    lines = [
        "## 已发布 Working Set",
        f"- 版本：{version}",
        f"- 来源：{source or '—'}",
        "- 后续 Slice 必须基于该已发布版本，不得复用入口 Slice 的原始对话。",
    ]
    if source and source.startswith("working_set:"):
        row = conn.execute(
            "SELECT content_json FROM cycle_working_sets WHERE working_set_id=?",
            (source.split(":", 1)[1],)).fetchone()
        if row is not None:
            try:
                content = json.loads(row["content_json"] or "{}")
            except (TypeError, ValueError):
                content = {}
            for key, label in (
                    ("scope", "范围"), ("constraints", "约束"),
                    ("open_questions", "开放问题"), ("artifacts", "关键产物与证据"),
                    ("next_steps", "后续工作")):
                value = content.get(key)
                if value in (None, "", [], {}):
                    continue
                rendered = (json.dumps(value, ensure_ascii=False)
                            if not isinstance(value, str) else value)
                lines.append(f"- {label}：{rendered}")
    return "\n".join(lines)


def _render_candidate(candidate: dict | None, ref: str | None) -> str:
    if candidate is None and not ref:
        return ""
    lines = ["## Candidate Version"]
    if candidate:
        lines.append(f"- candidate_version_id：{candidate.get('candidate_version_id')}")
        lines.append(f"- kind：{candidate.get('kind')}")
        lines.append(f"- ref：{candidate.get('ref')}")
        if candidate.get("digest"):
            lines.append(f"- digest：{candidate['digest']}")
        if candidate.get("manifest_digest"):
            lines.append(f"- manifest_digest：{candidate['manifest_digest']}")
    elif ref:
        lines.append(f"- ref：{ref}")
    return "\n".join(lines)


def _render_acceptance_rules(row: dict | None, cycle: dict | None) -> str:
    rules = jloads((row or {}).get("acceptance_json"), [])
    if not rules:
        rules = (cycle or {}).get("acceptance") or []
    lines = ["## 验收规则"]
    if rules:
        lines.extend(f"- {rule}" for rule in rules)
    else:
        lines.append("- （未声明显式验收规则）")
    return "\n".join(lines)


def _render_agent_evidence(evidence: list[dict]) -> str:
    lines = ["## Agent Evidence（输入，不是门禁结果）"]
    if not evidence:
        lines.append("- （无）")
        return "\n".join(lines)
    for item in evidence:
        payload = jloads(item.get("payload_json"), [])
        lines.append(f"- {item.get('evidence_id')}："
                     + json.dumps(payload, ensure_ascii=False)[:600])
    return "\n".join(lines)


def _render_findings(findings: list[dict]) -> str:
    lines = ["## Prior Findings"]
    if not findings:
        lines.append("- （无历史 finding）")
        return "\n".join(lines)
    for item in findings:
        lines.append(
            f"- {item.get('id')} [{item.get('severity')}] "
            f"{item.get('status')}：{item.get('title')}")
    return "\n".join(lines)


def _render_brief(brief: dict | None, status: str) -> str:
    if not brief:
        return ""
    lines = [
        "## 已确认/当前任务简报",
        f"- 澄清状态：{status or 'none'}",
        f"- 目标：{brief.get('goal') or '—'}",
        f"- 真实意图：{brief.get('true_intent') or '—'}",
        f"- 计划形态：{brief.get('plan_shape') or 'auto'}",
        f"- 流程强度：{brief.get('weight') or '—'}",
        "- 验收：" + "；".join(map(str, brief.get("acceptance") or []))
        if brief.get("acceptance") else "- 验收：—",
    ]
    from . import brief_session

    accepted_lines, resolved_lines = (
        brief_session.render_question_decisions(brief))
    for line in accepted_lines:
        lines.append(f"- 已接受决定：{line}")
    for line in resolved_lines:
        lines.append(f"- 已并入简报：{line}")
    return "\n".join(lines)


def _render_understanding(task: dict | None, brief: dict | None) -> str:
    lines = ["## Understanding Contract"]
    if task:
        lines.append(f"- 任务：{task.get('title')}（{task.get('id')}）")
        if task.get("description"):
            lines.append("- 描述：" + str(task["description"])[:800])
    if brief:
        lines.append(f"- 目标：{brief.get('goal') or '—'}")
        lines.append(f"- 真实意图：{brief.get('true_intent') or '—'}")
        lines.append(f"- 计划形态：{brief.get('plan_shape') or 'auto'}")
    acceptance = (task or {}).get("acceptance") or []
    if acceptance:
        lines.append("- 外部验收：")
        lines.extend(f"  - {item}" for item in acceptance)
    return "\n".join(lines)


def _render_reply_addresses(reply: dict) -> str:
    lines = ["## Reply 地址"]
    for key in ("source", "target", "handled"):
        addr = reply.get(key)
        if isinstance(addr, dict):
            rendered = ", ".join(
                f"{k}={v}" for k, v in addr.items() if v not in (None, ""))
        else:
            rendered = str(addr or "—")
        lines.append(f"- {key}：{rendered}")
    return "\n".join(lines)


def _workflow_status_block(conn: sqlite3.Connection,
                           workflow_id: str | None) -> str:
    if not workflow_id:
        return ""
    row = conn.execute(
        "SELECT status, created_at FROM workflows WHERE id=?",
        (workflow_id,)).fetchone()
    if row is None:
        return ""
    return f"## 工作流状态\n- workflow_id：{workflow_id}\n- 状态：{row['status']}"


def _optional_context(conn: sqlite3.Connection, role: str,
                      task_id: str | None, slice_key: str | None,
                      *, slice_id: str | None = None
                      ) -> tuple[str, str, tuple, tuple]:
    """知识/时间线可选块：复用 CIC 的块构建逻辑并保留来源 ids。"""
    from .context_engine import build_context_blocks
    try:
        raw = build_context_blocks(conn, role, task_id, slice_key=slice_key,
                                   slice_id=slice_id)
    except Exception:  # noqa: BLE001 —— 可选块失败不阻断包
        return "", "", (), ()
    knowledge: list[str] = []
    timeline: list[str] = []
    knowledge_ids: list = []
    timeline_ids: list = []
    timeline_kinds = {"dispatch", "workflow", "inbox", "messages", "actions"}
    for block in raw:
        if block.get("name") == "current_task":
            continue
        text = str(block.get("text") or "").strip()
        if not text:
            continue
        ids = list(block.get("source_ids") or ())
        if block.get("kind") in timeline_kinds:
            timeline.append(text)
            timeline_ids.extend(ids)
        else:
            knowledge.append(text)
            knowledge_ids.extend(ids)
    return ("\n\n".join(knowledge), "\n\n".join(timeline),
            tuple(dict.fromkeys(knowledge_ids)),
            tuple(dict.fromkeys(timeline_ids)))


# ---- 组装 -----------------------------------------------------------------


def _fit_optional(block: _Block, remaining: int) -> tuple[dict, int]:
    """可选块按剩余预算裁剪；返回 (manifest, 实际消耗字符)。"""
    text = block.text
    if not text:
        return block.manifest(injected=False, chars=0, reason="empty"), 0
    if remaining <= 0:
        return block.manifest(injected=False, chars=0, reason="budget"), 0
    if len(text) <= remaining:
        return block.manifest(
            injected=True, chars=len(text), reason="included"), len(text) + 2
    cut = text.rfind("\n", 0, remaining)
    if cut <= 0:
        cut = remaining
    return block.manifest(
        injected=True, chars=cut, reason="truncated",
        truncated=True), cut + 2


def _resolve_working_set(conn: sqlite3.Connection, row: dict | None,
                         deps: list[dict],
                         override: str | None) -> tuple[str | None, str | None]:
    if override:
        return override, "explicit"
    # 后续 Slice 只读取显式绑定的已发布版本；绝不自动追随最新版。
    if row and row.get("slice_id"):
        try:
            bound = conn.execute(
                "SELECT b.version, b.working_set_id "
                "FROM working_set_bindings b "
                "JOIN cycle_working_sets w "
                " ON w.working_set_id=b.working_set_id "
                "WHERE b.slice_id=? AND b.superseded_at IS NULL",
                (row["slice_id"],)).fetchone()
        except sqlite3.OperationalError:  # legacy DB before the expand tables
            bound = None
        if bound is not None:
            return (str(bound["version"]),
                    f"working_set:{bound['working_set_id']}")
    # Legacy compatibility: pre-#223 runs recorded a Working Set hash.
    dep_ids = [d.get("slice_id") for d in deps if not d.get("missing")]
    for dep_id in dep_ids:
        run = conn.execute(
            "SELECT id, working_set_hash FROM runs WHERE workflow_id=? "
            "AND step_id=? AND COALESCE(working_set_hash,'')<>'' "
            "ORDER BY COALESCE(ended_at, started_at) DESC LIMIT 1",
            ((row or {}).get("workflow_id"), dep_id)).fetchone()
        if run is not None:
            return run["working_set_hash"], f"run:{run['id']}"
    return None, None


def _session_defaults(warm: bool, requested: str | None,
                      actual: str | None) -> tuple[str, str]:
    default = "resume" if warm else "fresh"
    return requested or default, actual or requested or default


def build_context_packet(
        conn: sqlite3.Connection, *,
        run_id: str | None = None,
        task_id: str | None = None,
        workflow_id: str | None = None,
        slice_id: str | None = None,
        stage: str | None = None,
        role_slug: str | None = None,
        reply_run_id: str | None = None,
        reply: dict | None = None,
        address_type: str | None = None,
        warm: bool = False,
        wake_note: str | None = None,
        handoff: str | None = None,
        budget_chars: int | None = None,
        working_set_version: str | None = None,
        candidate_version_id: str | None = None,
        requested_session_mode: str | None = None,
        actual_session_mode: str | None = None,
        recovery_point_verified: bool = False,
        recovery_location: str | None = None,
        degrade_reason: str | None = None,
        delivery_input: str | None = None,
        allow_blocked: bool = False) -> ContextPacket:
    """按地址组装公开 ``context_packet``。

    必选区块永不裁剪；可选区块按预算裁剪并记录原因。缺少必选输入时默认
    抛 ``MissingRequiredInput``，``allow_blocked=True`` 返回 blocked 包。
    非法/跨 Workflow 地址抛 ``InvalidContextAddress``；命中
    ``FORBIDDEN_BLOCKS`` 抛 ``ForbiddenBlockIncluded``（不可用 allow_blocked
    绕过）。
    """
    address = resolve_address(
        conn, run_id=run_id, task_id=task_id, workflow_id=workflow_id,
        slice_id=slice_id, stage=stage, role_slug=role_slug,
        reply_run_id=reply_run_id, address_type=address_type)
    address_errors = address.validate(conn)
    if address_errors:
        raise InvalidContextAddress(address, address_errors)
    role = address.role_slug or role_slug or ""
    budget = int(
        budget_chars if budget_chars is not None
        else max(1000, int(config.CIC_COLD_BUDGET_CHARS or 32000)))
    requested_mode, actual_mode = _session_defaults(
        warm, requested_session_mode, actual_session_mode)
    if degrade_reason is None:
        if requested_mode != actual_mode:
            degrade_reason = (
                f"session_mode_downgraded:{requested_mode}->{actual_mode}")
        elif requested_mode == "resume" and not recovery_point_verified:
            degrade_reason = "recovery_point_unverified"

    blocks: list[_Block] = []
    missing: list[str] = []
    candidate_ref = candidate_version_id
    slice_row = _slice_row(conn, workflow_id=address.workflow_id,
                           slice_id=address.slice_id)
    task = _task(conn, address.task_id)
    cycle = _cycle(conn, address.cycle_id)
    deps = _dependency_rows(conn, slice_row)
    optional_slice_key = address.cycle_key or address.cycle_id

    if warm:
        handoff_text = str(handoff or "").strip()
        if handoff_text:
            if address.task_id:
                handoff_text = (
                    handoff_text.rstrip()
                    + f"\n当前任务 ID：{address.task_id}")
            blocks.append(_Block(
                "handoff", handoff_text, kind="timeline"))
        if wake_note and str(wake_note).strip():
            blocks.append(_Block(
                "wake_note", "## 回到原切片上下文\n" + str(wake_note).strip(),
                kind="stage"))
        # Handoff already carries the bounded newest progress; don't also dump
        # the cursor-based unread list (it may include older events).
        if not handoff_text:
            unread = warm_unread_block(
                conn, role, address.task_id, optional_slice_key,
                slice_id=address.slice_id)
            if unread:
                blocks.append(_Block(
                    "unread", unread, kind="unread",
                    source=address.task_id or "inbox"))
        state = warm_state_block(conn, task, address.task_id)
        if state:
            blocks.append(_Block(
                "task_state", state, kind="state",
                source=address.task_id or role,
                version=str((task or {}).get("updated_at") or "") or None))
        text = "\n\n".join(b.text for b in blocks if b.text)
        manifests = tuple(
            b.manifest(injected=True, chars=len(b.text), reason="included")
            for b in blocks if b.text)
        return ContextPacket(
            address=address, role_slug=role, text=text, blocks=manifests,
            budget_chars=budget, warm=True,
            requested_session_mode=requested_mode,
            actual_session_mode=actual_mode,
            recovery_point_verified=bool(recovery_point_verified),
            recovery_location=recovery_location,
            overrun_chars=max(0, len(text) - budget),
            degrade_reason=degrade_reason,
        )

    # Cold wake: pending handoff / wake note are delivered as recorded blocks
    # (never silently prefixed outside the manifest).
    if handoff and str(handoff).strip():
        blocks.append(_Block("handoff", str(handoff).strip(), kind="timeline",
                             source="delivery"))
    if wake_note and str(wake_note).strip():
        blocks.append(_Block(
            "wake_note", "## 回到原切片上下文\n" + str(wake_note).strip(),
            kind="stage", source="delivery"))

    if address.address_type == ADDRESS_TASK_WAKE:
        if task:
            blocks.append(_Block(
                "task_shared",
                _render_task_shared(task, conn, address.task_id),
                required=True, kind="task_shared", scope="task",
                source=address.task_id,
                version=str(task.get("updated_at") or "") or None))
            blocks.append(_Block(
                "understanding_contract",
                _render_understanding(task, None), required=True,
                kind="understanding_contract", scope="task",
                source=address.task_id))
        else:
            missing.extend(("task_shared", "understanding_contract"))
        run_row = _fetch_run(conn, address.run_id) if address.run_id else None
        prompt_text = str(
            delivery_input or (run_row or {}).get("prompt") or "").strip()
        if prompt_text:
            blocks.append(_Block(
                "stage_input", prompt_text, required=False, kind="stage",
                scope="task",
                source=address.run_id or address.task_id))

    elif address.address_type == ADDRESS_GLOBAL:
        run_row = _fetch_run(conn, address.run_id) if address.run_id else None
        prompt_text = str(
            delivery_input or (run_row or {}).get("prompt") or "").strip()
        if prompt_text:
            blocks.append(_Block(
                "stage_input", prompt_text, required=False, kind="stage",
                scope="global", source=address.run_id or "delivery"))

    elif address.address_type == ADDRESS_FLAT_SLICE:
        if task:
            blocks.append(_Block(
                "task_shared",
                _render_task_shared(task, conn, address.task_id),
                required=True, kind="task_shared", scope="task",
                source=address.task_id,
                version=str(task.get("updated_at") or "") or None))
        else:
            missing.append("task_shared")
        if slice_row:
            blocks.append(_Block(
                "slice_contract", _render_slice_contract(slice_row),
                required=True, kind="slice_contract", scope="slice",
                source=address.slice_id,
                version=str(slice_row.get("updated_at") or "") or None))
            blocks.append(_Block(
                "step_entry_acceptance",
                _render_entry_acceptance(slice_row),
                required=True, kind="entry_acceptance", scope="slice",
                source=address.slice_id,
                version=str(slice_row.get("updated_at") or "") or None))
        else:
            missing.extend(["slice_contract", "step_entry_acceptance"])
        blocks.append(_Block(
            "dependency_evidence", _render_dependencies(deps),
            required=True, kind="dependency_evidence", scope="slice",
            source=address.slice_id))

    elif address.address_type == ADDRESS_LOOP_FIRST_SLICE:
        if task:
            blocks.append(_Block(
                "task_shared",
                _render_task_shared(task, conn, address.task_id),
                required=True, kind="task_shared", scope="task",
                source=address.task_id,
                version=str(task.get("updated_at") or "") or None))
        else:
            missing.append("task_shared")
        if cycle:
            blocks.append(_Block(
                "cycle_spec", _render_cycle_spec(cycle), required=True,
                kind="cycle_spec", scope="cycle", source=address.cycle_id,
                version=str(cycle.get("split_plan_id") or "") or None))
        else:
            missing.append("cycle_spec")
        materials = _materials(conn, address.cycle_id)
        entry_text = _render_entry_materials(materials, cycle)
        if entry_text:
            blocks.append(_Block(
                "entry_materials", entry_text, required=True,
                kind="entry_materials", scope="cycle",
                source=address.cycle_id,
                version=str((cycle or {}).get("split_plan_id") or "") or None))
        else:
            missing.append("entry_materials")
        plan = _split_plan(conn, cycle)
        if plan:
            blocks.append(_Block(
                "split_plan", _render_split_plan(plan), required=True,
                kind="split_plan", scope="cycle", source=plan.get("plan_id"),
                version=str(plan.get("plan_hash") or "") or None))
        else:
            missing.append("split_plan")

    elif address.address_type == ADDRESS_LOOP_SUBSEQUENT_SLICE:
        ws_version, ws_source = _resolve_working_set(
            conn, slice_row, deps, working_set_version)
        if ws_version:
            blocks.append(_Block(
                "working_set", _render_working_set(
                    conn, ws_version, source=ws_source),
                required=True, kind="working_set", scope="slice",
                source=ws_source, version=ws_version))
        else:
            missing.append("working_set")
        if slice_row:
            blocks.append(_Block(
                "logical_step_contract", _render_slice_contract(slice_row),
                required=True, kind="slice_contract", scope="slice",
                source=address.slice_id,
                version=str(slice_row.get("updated_at") or "") or None))
            blocks.append(_Block(
                "step_entry_acceptance", _render_entry_acceptance(slice_row),
                required=False, kind="entry_acceptance", scope="slice",
                source=address.slice_id,
                version=str(slice_row.get("updated_at") or "") or None))
        else:
            missing.append("logical_step_contract")
        blocks.append(_Block(
            "dependency_outputs", _render_dependencies(deps),
            required=True, kind="dependency_outputs", scope="slice",
            source=address.slice_id))

    elif address.address_type == ADDRESS_VERIFY_SLICE:
        candidate = _candidate(
            conn, workflow_id=address.workflow_id, slice_id=address.slice_id)
        candidate_ref = (
            candidate_ref or (candidate or {}).get("ref"))
        candidate_text = _render_candidate(candidate, candidate_ref)
        if candidate_text:
            blocks.append(_Block(
                "candidate_version", candidate_text, required=True,
                kind="candidate_version", scope="slice",
                source=(candidate or {}).get("candidate_version_id")
                or candidate_ref,
                version=(candidate or {}).get("ref"),
                digest=(candidate or {}).get("digest")))
        else:
            missing.append("candidate_version")
        blocks.append(_Block(
            "acceptance_rules", _render_acceptance_rules(slice_row, cycle),
            required=True, kind="acceptance_rules", scope="slice",
            source=address.slice_id,
            version=str((slice_row or {}).get("updated_at") or "") or None))
        evidence = _agent_evidence(
            conn, workflow_id=address.workflow_id, slice_id=address.slice_id)
        if evidence:
            blocks.append(_Block(
                "agent_evidence", _render_agent_evidence(evidence),
                required=True, kind="agent_evidence", scope="slice",
                source=address.slice_id,
                version=str(evidence[0].get("submitted_at") or "") or None))
        else:
            missing.append("agent_evidence")
        findings = _prior_findings(
            conn, task_id=address.task_id, workflow_id=address.workflow_id,
            slice_id=address.slice_id)
        blocks.append(_Block(
            "prior_findings", _render_findings(findings), required=True,
            kind="prior_findings", scope="task", source=address.task_id,
            version=str(findings[0].get("created_at") or "")
            if findings and findings[0].get("created_at") else None))
        if candidate:
            candidate_ref = candidate_ref or candidate.get("candidate_version_id")

    elif address.address_type == ADDRESS_TASK_CLARIFY:
        from . import clarification, planning
        # v1.81 #282: keep this shared planning/clarify branch consistent with
        # the wake packet. A pinned planning run must never render a stale
        # brief here either.
        run_row = _fetch_run(conn, address.run_id) if address.run_id else None
        if address.stage == "planning" and run_row is not None:
            clarification.require_current_brief(conn, run_row)
        brief = None
        status = "none"
        if task:
            status = str(task.get("clarification_status") or "none")
            brief = jloads(task.get("intent_brief_json"), None)
            if status == "confirmed":
                brief = clarification.confirmed_brief(
                    conn, address.task_id) or brief
        if isinstance(brief, dict):
            blocks.append(_Block(
                "intent_brief", _render_brief(brief, status), required=True,
                kind="brief", scope="task", source=address.task_id,
                version=f"v{int((task or {}).get('intent_brief_version') or 0)}"))
        else:
            missing.append("intent_brief")
        blocks.append(_Block(
            "understanding_contract",
            _render_understanding(task, brief), required=True,
            kind="understanding_contract", scope="task",
            source=address.task_id))
        try:
            roster = planning.build_roster(conn, address.task_id)
            roster_text = "## 参与角色（Roster）\n" + planning.render_roster(
                conn, address.task_id, roster)
        except Exception:  # noqa: BLE001
            roster_text = "## 参与角色（Roster）\n-（读取失败）"
        blocks.append(_Block(
            "roster", roster_text, required=True, kind="roster",
            scope="task", source=address.task_id))
        plan_shape = str((brief or {}).get("plan_shape") or "auto")
        blocks.append(_Block(
            "plan_shape", "## 计划形态\n- plan_shape：" + plan_shape,
            required=True, kind="plan_shape", scope="task",
            source=address.task_id, version=plan_shape))
        clarification_text = (
            "## 澄清状态\n- clarification_status：" + status)
        blocks.append(_Block(
            "clarification", clarification_text, required=False,
            kind="clarification", scope="task", source=address.task_id))
        if status in ("in_progress", "stale"):
            question_state = clarify_state_context(conn, address.task_id)
            if question_state:
                blocks.append(_Block(
                    "clarification_questions", question_state,
                    required=False, kind="state", scope="task",
                    source=address.task_id))
        stage_name = "clarify" if address.stage == "clarify" else "planning"
        try:
            protocol = stage_protocol(
                stage_name, conn=conn, run=run_row, task=task)
        except Exception:  # noqa: BLE001
            protocol = ""
        if protocol:
            blocks.append(_Block(
                "protocol", protocol, required=False, kind="protocol",
                source=address.task_id))
        prompt = str((run_row or {}).get("prompt") or "")
        stage_input = _strip_stage_input(prompt, stage_name, protocol)
        if stage_input:
            blocks.append(_Block(
                "stage_input", stage_input, required=False, kind="stage",
                scope="task", source=address.run_id or address.task_id))
        if stage_name == "planning" and address.task_id:
            try:
                from . import planning_feedback
                feedback = planning_feedback.render_block(conn, address.task_id)
            except Exception:  # noqa: BLE001
                feedback = ""
            if feedback:
                blocks.append(_Block(
                    "planning_feedback", feedback, required=False,
                    kind="planning_feedback", scope="task",
                    source=address.task_id))
        if getattr(config, "RECITATION_ENABLED", False) and address.task_id:
            try:
                from . import recitation
                note = recitation.render_for_wake(
                    conn, role=role, task_id=address.task_id,
                    run_id=address.run_id)
            except Exception:  # noqa: BLE001
                note = ""
            if note:
                blocks.append(_Block(
                    "recitation", note, required=False, kind="state",
                    scope="task", source=address.task_id))
        try:
            from . import task_knowledge
            shared = task_knowledge.render_for_task(
                conn, address.task_id, budget_chars=1200)
        except Exception:  # noqa: BLE001
            shared = ""
        if shared:
            blocks.append(_Block(
                "task_knowledge", shared, required=False,
                kind="task_knowledge", scope="task", source=address.task_id))

    elif address.address_type == ADDRESS_REPLY_RUN:
        reply = dict(reply or {})
        # 兼容 run 行上的 reply 字段（#225 落地前可能不存在）。
        if run_id and not reply:
            run = _fetch_run(conn, run_id) or {}
            for key in ("source_context_address", "target_context_address",
                        "handled_in_context_address", "message", "reply_scope",
                        "candidate_version_id"):
                if run.get(key):
                    reply[key] = run[key]
            if run.get("source_context_address"):
                reply.setdefault("source", run["source_context_address"])
            if run.get("target_context_address"):
                reply.setdefault("target", run["target_context_address"])
            if run.get("handled_in_context_address"):
                reply.setdefault("handled", run["handled_in_context_address"])
        addresses = all(reply.get(k) for k in ("source", "target", "handled"))
        if addresses:
            blocks.append(_Block(
                "reply_addresses", _render_reply_addresses(reply),
                required=True, kind="reply_addresses", scope="reply",
                source=address.reply_run_id or address.run_id))
        else:
            missing.append("reply_addresses")
        message = reply.get("message")
        if message:
            blocks.append(_Block(
                "message", "## 消息\n" + str(message), required=True,
                kind="message", scope="reply", source=address.task_id))
        else:
            missing.append("message")
        candidate_ref = (
            candidate_ref or reply.get("candidate_version_id")
            or reply.get("authorized_candidate"))
        if candidate_ref:
            blocks.append(_Block(
                "authorized_candidate",
                "## 授权候选\n- candidate：" + str(candidate_ref),
                required=True, kind="candidate", scope="reply",
                source=str(candidate_ref)))
        else:
            missing.append("authorized_candidate")
        scope = reply.get("reply_scope")
        if scope:
            blocks.append(_Block(
                "reply_scope", "## 回复范围\n- reply_scope：" + str(scope),
                required=True, kind="reply_scope", scope="reply",
                source=str(scope)))
        else:
            missing.append("reply_scope")

    # Subagent Hint: read-only block for hinted Slice addresses only. It never
    # carries raw sibling/subagent output (spec §4.8).
    if subagent_hint.step_hinted(
            conn, workflow_id=address.workflow_id,
            step_id=address.slice_id):
        blocks.append(_Block(
            "subagent_hint", subagent_hint.render_block(), required=True,
            kind="subagent_hint", scope="slice", source=address.slice_id,
            read_only=True))

    # Optional status/knowledge/timeline blocks (trimmed with a reason).
    status_text = _workflow_status_block(conn, address.workflow_id)
    if status_text:
        blocks.append(_Block(
            "workflow_status", status_text, required=False,
            kind="status", scope="workflow", source=address.workflow_id))
    if address.address_type != ADDRESS_REPLY_RUN:
        knowledge_text, timeline_text, knowledge_ids, timeline_ids = (
            _optional_context(
                conn, role, address.task_id, optional_slice_key,
                slice_id=address.slice_id))
        # Verify/loop 片禁止注入兄弟/实现者原始对话；只保留结构化知识。
        if address.address_type in (
                ADDRESS_LOOP_FIRST_SLICE, ADDRESS_LOOP_SUBSEQUENT_SLICE,
                ADDRESS_VERIFY_SLICE):
            timeline_text = ""
            timeline_ids = ()
        if knowledge_text:
            blocks.append(_Block(
                "knowledge", knowledge_text, required=False,
                kind="knowledge", scope="task", source="knowledge",
                source_ids=knowledge_ids))
        if timeline_text:
            blocks.append(_Block(
                "timeline", timeline_text, required=False,
                kind="timeline", scope="slice", source="timeline",
                source_ids=timeline_ids))

    # Forbidden-block policy is a hard fail-closed boundary: never allow
    # cross-address content into the packet, even with allow_blocked=True.
    forbidden = _forbidden_present(address.address_type, blocks)
    if forbidden:
        raise ForbiddenBlockIncluded(address, forbidden)

    # Required blocks must be actually present with non-empty text. Explicit
    # `missing` items (e.g. unsatisfied dependencies) are preserved too.
    required_names = REQUIRED_BLOCKS.get(address.address_type, ())
    delivered_required = {
        b.name for b in blocks if b.required and str(b.text or "").strip()
    }
    missing = list(missing) + [
        name for name in required_names if name not in delivered_required
    ]
    # De-duplicate while preserving order.
    missing = list(dict.fromkeys(missing))
    if missing and not allow_blocked:
        raise MissingRequiredInput(address, missing)

    parts: list[str] = []
    delivered: list[dict] = []
    omitted: list[dict] = []
    required_chars = 0
    for block in blocks:
        if not block.text:
            continue
        if block.required:
            parts.append(block.text)
            delivered.append(block.manifest(
                injected=True, chars=len(block.text), reason="included"))
            required_chars += len(block.text) + 2
    remaining = max(0, budget - required_chars)
    for block in blocks:
        if block.required or not block.text:
            continue
        entry, used = _fit_optional(block, remaining)
        if entry["injected"]:
            delivered.append(entry)
            parts.append(block.text[:entry["chars"]])
            remaining = max(0, remaining - used)
        else:
            omitted.append(entry)
    if missing:
        note = "## 缺失的必选输入\n" + "\n".join(f"- {m}" for m in missing)
        parts.append(note)
        delivered.append({
            "name": "missing_required", "kind": "missing_required",
            "scope": "address", "source": None, "source_ids": [],
            "version": None, "digest": None, "required": False,
            "chars": len(note), "injected": True, "reason": "missing",
            "truncated": False, "delivery": "inline",
        })
        if degrade_reason is None:
            degrade_reason = "missing_required"

    text = "\n\n".join(parts)
    return ContextPacket(
        address=address, role_slug=role, text=text,
        blocks=tuple(delivered), budget_chars=budget,
        blocked=bool(missing), missing_required=tuple(missing),
        requested_session_mode=requested_mode,
        actual_session_mode=actual_mode,
        recovery_point_verified=bool(recovery_point_verified),
        recovery_location=recovery_location,
        candidate_version=candidate_ref,
        overrun_chars=max(0, len(text) - budget),
        omitted=tuple(omitted),
        degrade_reason=degrade_reason,
    )


def record(conn: sqlite3.Connection, packet: ContextPacket) -> int | None:
    """写入公开 ``context_packet`` manifest（不含正文）。"""
    from . import context_manifest

    address = packet.address
    return context_manifest.record(
        conn,
        run_id=address.run_id,
        role_slug=packet.role_slug,
        task_id=address.task_id,
        kind="context_packet",
        budget_chars=packet.budget_chars,
        total_chars=packet.total_chars,
        blocks=list(packet.blocks),
        omitted=list(packet.omitted),
        overrun_chars=packet.overrun_chars,
        stage=address.stage,
        workflow_id=address.workflow_id,
        loop_item_id=address.loop_item_id,
        cycle_id=address.cycle_id,
        slice_id=address.slice_id,
        logical_step_id=address.logical_step_id,
        attempt_id=address.attempt_id,
        address_type=address.address_type,
        context_packet=packet.manifest(),
        requested_session_mode=packet.requested_session_mode,
        actual_session_mode=packet.actual_session_mode,
        recovery_point_verified=packet.recovery_point_verified,
        recovery_location=packet.recovery_location,
        candidate_version_id=packet.candidate_version,
        missing_required=list(packet.missing_required),
        delivery_status="blocked" if packet.blocked else "delivered",
    )


def list_for_run(conn: sqlite3.Connection, run_id: str) -> list[dict]:
    from . import context_manifest
    return context_manifest.list_for_run(conn, run_id, kind="context_packet")


def explain_manifest(row: dict) -> dict:
    """Normalize a stored manifest row into the documented explain document.

    This is the stable shape agents can rely on: version, canonical
    coordinates, delivered/omitted blocks, trims, session/recovery metadata and
    the candidate version. Legacy rows that predate ``context_packet_json``
    still get a versioned, coordinate-complete document.
    """
    packet = dict(row.get("context_packet") or {})
    coordinates = dict(packet.get("coordinates") or {})
    coordinates.setdefault("task_id", row.get("task_id"))
    coordinates.setdefault("workflow_id", row.get("workflow_id"))
    coordinates.setdefault("loop_item_id", row.get("loop_item_id"))
    coordinates.setdefault("cycle_id", row.get("cycle_id"))
    coordinates.setdefault("slice_id", row.get("slice_id"))
    coordinates.setdefault("logical_step_id", row.get("logical_step_id"))
    coordinates.setdefault("run_id", row.get("run_id"))
    coordinates.setdefault("attempt_id", row.get("attempt_id"))
    coordinates.setdefault("stage", row.get("stage"))
    coordinates.setdefault("role_slug", row.get("role_slug"))
    coordinates.setdefault("address_type", row.get("address_type"))
    blocks = list(packet.get("blocks") or row.get("blocks") or [])
    omitted = packet.get("omitted")
    if omitted is None:
        omitted = row.get("omitted")
    if omitted is None:
        omitted = [b for b in blocks if b.get("injected") is False]
    omitted = list(omitted or [])
    trims = packet.get("trims")
    if trims is None:
        trims = [dict(b) for b in (*blocks, *omitted)
                 if b.get("reason") in ("budget", "truncated")
                 or b.get("truncated")]
    degrade_reason = packet.get("degrade_reason")
    session = packet.get("session") or {
        "requested_mode": row.get("requested_session_mode"),
        "actual_mode": row.get("actual_session_mode"),
        "recovery_point_verified": bool(row.get("recovery_point_verified")),
        "recovery_location": row.get("recovery_location"),
        "reason": degrade_reason,
    }
    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "coordinates": coordinates,
        "role_slug": row.get("role_slug"),
        "stage": row.get("stage"),
        "address_type": row.get("address_type"),
        "blocks": blocks,
        "omitted": omitted,
        "trims": trims,
        "degrade_reason": degrade_reason,
        "session": session,
        "candidate_version": packet.get("candidate_version")
        or row.get("candidate_version_id"),
        "missing_required": list(
            packet.get("missing_required") or row.get("missing_required") or []),
        "delivery_status": row.get("delivery_status"),
        "budget_chars": packet.get("budget_chars", row.get("budget_chars")),
        "total_chars": packet.get("total_chars", row.get("total_chars")),
        "overrun_chars": packet.get("overrun_chars",
                                    row.get("overrun_chars")),
    }


def digest_for(text: str) -> str:
    """区块正文的稳定 digest（调用方可在 source/digest 里引用）。"""
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


# 公开别名：context_packet.build / assemble 与 record_packet。
build = build_context_packet
assemble = build_context_packet
build_packet = build_context_packet
assemble_packet = build_context_packet
record_packet = record
record_context_packet = record


__all__ = [
    "ADDRESS_FLAT_SLICE",
    "ADDRESS_GLOBAL",
    "ADDRESS_LOOP_FIRST_SLICE",
    "ADDRESS_LOOP_SUBSEQUENT_SLICE",
    "ADDRESS_REPLY_RUN",
    "ADDRESS_TASK_CLARIFY",
    "ADDRESS_TASK_WAKE",
    "ADDRESS_TYPES",
    "ADDRESS_VERIFY_SLICE",
    "ContextAddress",
    "ContextPacket",
    "ContextPacketError",
    "FORBIDDEN_BLOCKS",
    "ForbiddenBlockIncluded",
    "InvalidContextAddress",
    "MANIFEST_COORDINATES",
    "MANIFEST_SCHEMA_VERSION",
    "MissingRequiredInput",
    "REQUIRED_BLOCKS",
    "assemble",
    "assemble_packet",
    "build",
    "build_context_packet",
    "build_packet",
    "digest_for",
    "explain_manifest",
    "list_for_run",
    "record",
    "record_context_packet",
    "record_packet",
    "resolve_address",
]
