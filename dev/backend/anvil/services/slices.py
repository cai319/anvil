"""Slice/cycle 只读模型（issue #23，预重构）。

领域术语：

- **slice**：``workflow_steps`` 的一行，即界面上的一个块；
- **cycle**：同一 ``slice_key`` 的一组 slice（loop 的一次迭代）；
- **loop**：step 的规划模式，聚合多个 cycle；当前旧数据尚未产生 loop 行，
  读模型仍保留 ``loops`` 数组以便后续 ticket 扩展。

本模块只读；不改变调度或执行行为。``pending_decision_*`` 是为 slice 级决策
（后续 ticket）预留的占位，当前恒为空/0。
"""
from __future__ import annotations

import sqlite3

from . import slice_decisions

STEP_DONE = ("approved", "skipped")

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
                   pending_decision_id: str | None = None) -> dict:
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
    }


def read_model(conn: sqlite3.Connection, wid: str) -> dict | None:
    """返回 ``{workflow_id, task_id, loops, cycles, slices}``；workflow 不存在返回 None。"""
    wf = conn.execute(
        "SELECT id, task_id FROM workflows WHERE id=?", (wid,)).fetchone()
    if wf is None:
        return None
    task_id = str(wf["task_id"])
    rows = conn.execute(
        "SELECT * FROM workflow_steps WHERE workflow_id=? ORDER BY rowid",
        (wid,)).fetchall()
    pending = slice_decisions.pending_for_workflow(conn, wid)

    slices: list[dict] = []
    cycle_order: list[str] = []
    cycle_slices: dict[str, list[dict]] = {}
    fallback_counters: dict[str, int] = {}
    for row in rows:
        # loop header 是 DAG 聚合节点，不是 slice：不执行、不分配上下文。
        if str(row["slice_kind"] or "") == "loop_header":
            continue
        cycle_key = str(row["cycle_key"] or row["slice_key"] or row["step_id"])
        fallback_index = fallback_counters.get(cycle_key, 0)
        item = _slice_payload(
            task_id, row, fallback_index,
            pending_decision_id=pending.get(str(row["step_id"])))
        if row["slice_index"] is None:
            fallback_counters[cycle_key] = fallback_index + 1
        slices.append(item)
        key = item["cycle_key"]
        if key not in cycle_slices:
            cycle_slices[key] = []
            cycle_order.append(key)
        cycle_slices[key].append(item)

    cycles: list[dict] = []
    for key in cycle_order:
        items = cycle_slices[key]
        statuses = [item["status"] for item in items]
        done = sum(1 for status in statuses if status in STEP_DONE)
        cycles.append({
            "cycle_key": key,
            "title": next((item["title"] for item in items if item["title"]), None),
            "loop_id": next((item["loop_id"] for item in items if item["loop_id"]), None),
            "status": aggregate_status(statuses),
            "slice_count": len(items),
            "done_count": done,
            "pending_decision_count": sum(
                1 for item in items if item["pending_decision_id"]),
        })

    loops: list[dict] = []
    loop_slices: dict[str, list[dict]] = {}
    for item in slices:
        loop_id = item["loop_id"]
        if loop_id:
            loop_slices.setdefault(str(loop_id), []).append(item)
    for loop_id, items in loop_slices.items():
        statuses = [item["status"] for item in items]
        loop_cycles: list[str] = []
        body: list[str] = []
        for item in items:
            if item["cycle_key"] not in loop_cycles:
                loop_cycles.append(item["cycle_key"])
            if item["body_step_id"] and item["body_step_id"] not in body:
                body.append(item["body_step_id"])
        loops.append({
            "loop_id": loop_id,
            "status": aggregate_status(statuses),
            "cycles": loop_cycles,
            "body": body,
            "concurrency": "serial",
            "slice_count": len(items),
            "done_count": sum(1 for status in statuses if status in STEP_DONE),
            "pending_decision_count": sum(
                1 for item in items if item["pending_decision_id"]),
        })

    return {
        "workflow_id": str(wf["id"]),
        "task_id": task_id,
        "loops": loops,
        "cycles": cycles,
        "slices": slices,
    }
