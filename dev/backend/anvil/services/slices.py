"""Slice/cycle 只读模型（issue #23，预重构）。

领域术语：

- **slice**：``workflow_steps`` 的一行，即界面上的一个块；
- **cycle**：同一个 loop 内、同一 ``cycle_key`` 的一组 slice（loop 的一次迭代）；
- **loop**：step 的规划模式，聚合多个 cycle。一个 workflow 可以有多个 loop，
  且 loop body 可以再声明 loop（嵌套）；读模型用 ``parent_loop_id``/``depth``
  暴露层级，外层 loop 的状态与计数覆盖嵌套子树。

本模块只读；不改变调度或执行行为。``pending_decision_*`` 是为 slice 级决策
（后续 ticket）预留的占位，当前恒为空/0。
"""
from __future__ import annotations

import sqlite3

from ..util import jloads
from . import slice_criteria
from . import slice_decisions

STEP_DONE = ("approved", "skipped")

# loop kind 的公开词表；读侧只透传已知值，避免历史/脏数据让响应校验失败。
LOOP_KINDS = ("delivery", "verification", "integration", "refactor")

# refactor loop 的 cycle 阶段词表；同样只透传已知值。
REFACTOR_CYCLE_PHASES = ("expand", "migrate", "contract")

# 聚合优先级：失败/驳回/进行中/待审核优先于“全部完成”。
_STATUS_PRIORITY = ("failed", "rejected", "running", "submitted")


def aggregate_status(statuses: list[str]) -> str:
    """把一组 slice 状态聚合成 cycle/loop 状态。"""
    values = [str(s or "pending") for s in statuses]
    for wanted in _STATUS_PRIORITY:
        if wanted in values:
            return wanted
    if values and all(value in STEP_DONE for value in values):
        return "approved"
    return "pending"


def _context_key(task_id: str, row: sqlite3.Row | dict) -> str:
    """该 slice 的 per-slice 上下文 key：``task::slice::<step_id>``。

    每个 ``workflow_steps`` 行都是一个 slice（含非 loop 的平铺步骤），首次执行
    时创建独立上下文槽。stage 是可选维度，存在时追加并保持可解析。
    """
    step_id = str(row["step_id"] or "").strip()
    key = f"{task_id}::slice::{step_id}" if step_id else str(task_id)
    stage = str(row["stage"] or "").strip()
    return f"{key}::stage::{stage}" if stage else key


def _slice_payload(task_id: str, row: sqlite3.Row, fallback_index: int,
                   pending_decision_id: str | None = None,
                   criteria: dict | None = None) -> dict:
    d = dict(row)
    step_id = str(d["step_id"])
    cycle_key = str(d.get("cycle_key") or d.get("slice_key") or step_id)
    body_step_id = str(d.get("body_step_id") or step_id)
    loop_id = d.get("loop_id")
    kind = str(d.get("slice_kind") or ("loop_body" if loop_id else "plain"))
    index = d.get("slice_index")
    return {
        "step_id": step_id,
        "title": d.get("title"),
        "role_slug": d.get("role_slug"),
        "cycle_key": cycle_key,
        "loop_id": loop_id,
        "loop_header_id": d.get("loop_header_id"),
        "body_step_id": body_step_id,
        "parent_slice_id": d.get("parent_slice_id"),
        "slice_kind": kind,
        "slice_index": fallback_index if index is None else int(index),
        "status": str(d.get("status") or "pending"),
        "run_id": d.get("run_id"),
        "context_key": _context_key(task_id, d),
        "pending_decision_id": pending_decision_id,
        "updated_at": d.get("updated_at"),
        # T15：loop body 行保存的所属 cycle 规格（含迭代准则/阶段/阻塞）。
        "cycle_spec": jloads(d.get("cycle_spec_json") or "{}", {}) or None,
        # T16：slice 首轮结构化 comment 里细化后的 entry/acceptance；缺失只提醒。
        "criteria": criteria,
    }


def _text_list(value) -> list[str]:
    """宽容量表解析：非列表回退为空，过滤空串。"""
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _cycle_specs(loop: dict) -> dict[str, dict]:
    """从 loop.cycles 里取每个 cycle 的交付物/验收（schema_version=2）。

    旧定义是字符串 cycles 或 artifact 引用，没有逐 cycle 规格，返回空映射；
    该 cycle 的 delivers/acceptance 在读模型里回退为 []。
    """
    raw = loop.get("cycles")
    specs: dict[str, dict] = {}
    if not isinstance(raw, list):
        return specs
    for item in raw:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or item.get("id") or "").strip()
        if not key:
            continue
        raw_phase = str(item.get("phase") or "").strip()
        specs[key] = {
            "title": str(item.get("title") or "").strip() or None,
            "delivers": _text_list(item.get("delivers")),
            "acceptance": _text_list(item.get("acceptance")),
            "entry": _text_list(item.get("entry")),
            # cycle 间阻塞关系（T14）：只列出同 loop 内更早的 cycle key。
            "blocked_by": _text_list(item.get("blocked_by")),
            # refactor 阶段（expand/migrate/contract）；其他 kind 或脏值时置空。
            "phase": raw_phase if raw_phase in REFACTOR_CYCLE_PHASES else None,
        }
    return specs


def _loop_specs_by_id(definition: dict) -> dict[str, dict]:
    """从 workflow definition 里取每个 loop header 的 body、并发与 cycle 规格。

    loop header 行保留原始 ``loop`` 规格（含嵌套）。读模型据此展示 body、
    concurrency 以及每个 cycle 的 delivers/acceptance；旧数据没有 loop 规格时
    回退到行推断。
    """
    out: dict[str, dict] = {}
    steps = definition.get("steps") or definition.get("children") or []
    for step in steps:
        if not isinstance(step, dict):
            continue
        loop = step.get("loop")
        if not isinstance(loop, dict):
            continue
        loop_id = str(step.get("id") or step.get("step_id") or "").strip()
        if not loop_id:
            continue
        body = [str(item.get("id") or "").strip()
                for item in loop.get("body") or [] if isinstance(item, dict)]
        concurrency = str(loop.get("concurrency") or "serial").strip()
        raw_kind = str(loop.get("kind") or "").strip()
        kind = raw_kind if raw_kind in LOOP_KINDS else None
        out[loop_id] = {
            "body": [item for item in body if item],
            "concurrency": "parallel" if concurrency == "parallel" else "serial",
            "kind": kind,
            "cycle_specs": _cycle_specs(loop),
        }
    return out


def read_model(conn: sqlite3.Connection, wid: str) -> dict | None:
    """返回 ``{workflow_id, task_id, loops, cycles, slices}``；workflow 不存在返回 None。

    loops 按 ``loop_id`` 分组并暴露 ``parent_loop_id``/``depth``；外层 loop 的
    slice/done 计数与状态覆盖嵌套子树，便于 UI 聚合展示。
    """
    wf = conn.execute(
        "SELECT id, task_id, definition_json FROM workflows WHERE id=?",
        (wid,)).fetchone()
    if wf is None:
        return None
    task_id = str(wf["task_id"])
    definition = jloads(wf["definition_json"] or "{}", {})
    loop_specs = _loop_specs_by_id(definition)
    rows = conn.execute(
        "SELECT * FROM workflow_steps WHERE workflow_id=? ORDER BY rowid",
        (wid,)).fetchall()
    pending = slice_decisions.pending_for_workflow(conn, wid)
    # T16：只对属于 loop cycle 的 slice 解析细化准则；平铺步骤没有 cycle 要求。
    criteria_by_step = slice_criteria.for_slices(
        conn, task_id,
        {str(r["step_id"]): str(r["role_slug"] or "")
         for r in rows
         if str(r["slice_kind"] or "") != "loop_header" and r["loop_id"]},
    )

    slices: list[dict] = []
    header_rows: dict[str, dict] = {}
    loop_order: list[str] = []
    seen_loops: set[str] = set()
    cycle_order: list[tuple[str | None, str]] = []
    cycle_slices: dict[tuple[str | None, str], list[dict]] = {}
    fallback_counters: dict[str, int] = {}
    for row in rows:
        step_id = str(row["step_id"])
        row_loop_id = str(row["loop_id"]) if row["loop_id"] else None
        # loop header 是 DAG 聚合节点，不是 slice：不执行、不分配上下文。
        if str(row["slice_kind"] or "") == "loop_header":
            header_rows[step_id] = dict(row)
            if step_id not in seen_loops:
                seen_loops.add(step_id)
                loop_order.append(step_id)
            continue
        cycle_key = str(row["cycle_key"] or row["slice_key"] or step_id)
        fallback_index = fallback_counters.get(cycle_key, 0)
        item = _slice_payload(
            task_id, row, fallback_index,
            pending_decision_id=pending.get(step_id),
            criteria=criteria_by_step.get(step_id) if row_loop_id else None)
        if row["slice_index"] is None:
            fallback_counters[cycle_key] = fallback_index + 1
        slices.append(item)
        if row_loop_id and row_loop_id not in seen_loops:
            seen_loops.add(row_loop_id)
            loop_order.append(row_loop_id)
        key = (row_loop_id, item["cycle_key"])
        if key not in cycle_slices:
            cycle_slices[key] = []
            cycle_order.append(key)
        cycle_slices[key].append(item)

    cycles: list[dict] = []
    for key in cycle_order:
        items = cycle_slices[key]
        statuses = [item["status"] for item in items]
        done = sum(1 for status in statuses if status in STEP_DONE)
        spec = (loop_specs.get(key[0]) or {}).get("cycle_specs", {}).get(key[1]) or {}
        # 持久化的 cycle 规格优先用于补齐（artifact 引用的 cycles 在定义里没有
        # delivers/acceptance，展开时已写入每行 cycle_spec_json）。
        row_spec = next(
            (item["cycle_spec"] for item in items if item.get("cycle_spec")), {}) or {}
        cycles.append({
            "cycle_key": key[1],
            "title": spec.get("title") or row_spec.get("title")
            or next((item["title"] for item in items if item["title"]), None),
            "loop_id": key[0],
            "status": aggregate_status(statuses),
            "slice_count": len(items),
            "done_count": done,
            "pending_decision_count": sum(
                1 for item in items if item["pending_decision_id"]),
            "delivers": list(spec.get("delivers") or row_spec.get("delivers") or []),
            "acceptance": list(
                spec.get("acceptance") or row_spec.get("acceptance") or []),
            "entry": list(spec.get("entry") or row_spec.get("entry") or []),
            "blocked_by": list(
                row_spec.get("blocked_by") or spec.get("blocked_by") or []),
            # 只从 definition 的 cycle 规格取阶段；行上的 phase 是 body step 阶段。
            "phase": spec.get("phase"),
        })

    # loop 层级：嵌套 header 的 parent_slice_id 指向外层 loop header。
    parent_of: dict[str, str | None] = {}
    for loop_id in loop_order:
        header = header_rows.get(loop_id) or {}
        parent = str(header.get("parent_slice_id") or "")
        parent_of[loop_id] = parent if parent in seen_loops else None
    children: dict[str, list[str]] = {}
    for loop_id, parent in parent_of.items():
        if parent:
            children.setdefault(parent, []).append(loop_id)

    def depth_of(loop_id: str, guard: int = 0) -> int:
        parent = parent_of.get(loop_id)
        if not parent or guard > len(loop_order):
            return 0
        return 1 + depth_of(parent, guard + 1)

    own_slices: dict[str, list[dict]] = {}
    for item in slices:
        loop_id = item["loop_id"]
        if loop_id:
            own_slices.setdefault(str(loop_id), []).append(item)

    def subtree(loop_id: str) -> list[dict]:
        out = list(own_slices.get(loop_id, []))
        for child in children.get(loop_id, []):
            out.extend(subtree(child))
        return out

    loops: list[dict] = []
    ordered = sorted(loop_order, key=lambda lid: (depth_of(lid), loop_order.index(lid)))
    for loop_id in ordered:
        members = subtree(loop_id)
        statuses = [item["status"] for item in members]
        own = own_slices.get(loop_id, [])
        loop_cycles: list[str] = []
        for item in own:
            if item["cycle_key"] not in loop_cycles:
                loop_cycles.append(item["cycle_key"])
        spec = loop_specs.get(loop_id) or {}
        body: list[str] = list(spec.get("body") or [])
        if not body:
            for item in own:
                body_step = item["body_step_id"]
                if body_step and body_step not in body:
                    body.append(body_step)
        loops.append({
            "loop_id": loop_id,
            "kind": spec.get("kind"),
            "parent_loop_id": parent_of.get(loop_id),
            "depth": depth_of(loop_id),
            "status": aggregate_status(statuses) if statuses else "pending",
            "cycles": loop_cycles,
            "body": body,
            "concurrency": spec.get("concurrency", "serial"),
            "slice_count": len(members),
            "done_count": sum(1 for status in statuses if status in STEP_DONE),
            "pending_decision_count": sum(
                1 for item in members if item["pending_decision_id"]),
        })

    return {
        "workflow_id": str(wf["id"]),
        "task_id": task_id,
        "loops": loops,
        "cycles": cycles,
        "slices": slices,
    }
