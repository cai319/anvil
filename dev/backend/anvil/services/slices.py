"""Slice/cycle 只读模型（issue #23；v1.8x #242 canonical 化）。

领域术语：

- **slice**：``workflow_slices`` 的一行，即界面上的一个块；
- **cycle**：同一个 loop 内、同一 ``cycle_key`` 的一组 slice（loop 的一次迭代）；
- **loop**：step 的规划模式，聚合多个 cycle。一个 workflow 可以有多个 loop，
  且 loop body 可以再声明 loop（嵌套）；读模型用 ``parent_loop_item_id``/``depth``
  暴露层级，外层 loop 的状态与计数覆盖嵌套子树。

v1.8x #242：本模块只从 canonical v5 表（``workflow_slices`` / ``workflow_nodes``
/ ``cycles``）读取执行身份与状态。结构信息（loop body、kind、并发、refactor
阶段）来自 ``workflows.definition_json``，因为定义本身不执行；执行事实全部来自
上面的 v5 表。仅当旧库缺少 ``workflow_nodes.loop_step`` 坐标时，才用
``workflow_steps`` 的 loop header 作为兼容回退来恢复 loop 归属（不读 prose/执行
状态字段）。

本模块只读；不改变调度或执行行为。``pending_decision_*`` 来自 slice 级人工
决策请求，按 slice 聚合展示。
"""
from __future__ import annotations

import hashlib
import sqlite3
from typing import Iterable

from ..util import jloads
from . import (
    cycle_attention, remediation_read_model, rework_observability,
    slice_criteria,
)
from . import slice_decisions
from .slice_state import (
    DONE_STATUSES as STEP_DONE, aggregate_status, progress, select_slice_rows,
)

# loop kind 的公开词表；读侧只透传已知值，避免历史/脏数据让响应校验失败。
LOOP_KINDS = ("delivery", "verification", "integration", "refactor")

# refactor loop 的 cycle 阶段词表；同样只透传已知值。
REFACTOR_CYCLE_PHASES = ("expand", "migrate", "contract")

# canonical slice_kind -> 公开读模型词表（WorkflowSliceOut 只接受这三个值）。
_PUBLIC_SLICE_KIND = {
    "loop_slice": "loop_body",
    "flat": "plain",
    "decision_gate": "plain",
    "split_plan": "plain",
    "external": "plain",
}


def _context_key(task_id: str, slice_id: str, stage: str | None = None) -> str:
    """该 slice 的 per-slice 上下文 key：``task::slice::<slice_id>``。

    每个 ``workflow_slices`` 行都是一个 slice（含非 loop 的平铺步骤），首次执行
    时创建独立上下文槽。stage 是可选维度，存在时追加并保持可解析。
    """
    slice_id = str(slice_id or "").strip()
    key = f"{task_id}::slice::{slice_id}" if slice_id else str(task_id)
    stage = str(stage or "").strip()
    return f"{key}::stage::{stage}" if stage else key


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

    定义行不执行；这里只用它补全读模型的结构字段。loop header 行保留原始
    ``loop`` 规格（含嵌套）。旧数据没有 loop 规格时回退到行推断。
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
            "title": str(step.get("title") or "").strip() or None,
            "body": [item for item in body if item],
            "concurrency": "parallel" if concurrency == "parallel" else "serial",
            "kind": kind,
            "cycle_specs": _cycle_specs(loop),
        }
    return out


def _definition_order(definition: dict) -> dict[str, int]:
    """Definition step 顺序；用于把 canonical 行稳定地按计划顺序展示。"""
    order: dict[str, int] = {}
    steps = definition.get("steps") or definition.get("children") or []

    def visit(items) -> None:
        for step in items or []:
            if not isinstance(step, dict):
                continue
            sid = str(step.get("id") or step.get("step_id") or "")
            if sid and sid not in order:
                order[sid] = len(order)
            nested = step.get("steps") or step.get("children")
            if isinstance(nested, list):
                visit(nested)

    visit(steps)
    return order


def _loop_nodes(conn: sqlite3.Connection, workflow_id: str) -> dict[str, str]:
    """loop_step node -> loop_item_id（hashed），用于把 canonical 坐标还原成公开 id。"""
    try:
        rows = conn.execute(
            "SELECT step_id, loop_item_id FROM workflow_nodes "
            "WHERE workflow_id=? AND node_kind='loop_step'",
            (workflow_id,)).fetchall()
    except sqlite3.OperationalError:
        return {}
    return {
        str(row["step_id"]): str(row["loop_item_id"])
        for row in rows
        if row["step_id"] and row["loop_item_id"]
    }


def _loop_header_titles(conn: sqlite3.Connection,
                        workflow_id: str) -> dict[str, str]:
    """Map public loop ids and canonical loop_item_ids to header titles."""
    try:
        rows = conn.execute(
            "SELECT step_id, title FROM workflow_steps "
            "WHERE workflow_id=? AND slice_kind='loop_header'",
            (workflow_id,)).fetchall()
    except sqlite3.OperationalError:
        return {}
    node_ids = _loop_nodes(conn, workflow_id)
    titles: dict[str, str] = {}
    for row in rows:
        step_id = str(row["step_id"] or "")
        title = str(row["title"] or "").strip()
        if not step_id or not title:
            continue
        titles[step_id] = title
        canonical = node_ids.get(step_id) or _loop_item_hash(workflow_id, step_id)
        if canonical:
            titles.setdefault(str(canonical), title)
    return titles


def _loop_item_hash(workflow_id: str, loop_id: str) -> str:
    """Canonical ``workflow_slices.loop_item_id`` alias for a loop header id.

    Must match ``db.v18x_expand._hid("loop_", workflow_id, loop_id)``.
    """
    raw = f"{workflow_id}|{loop_id}"
    return "loop_" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _loop_header_fallbacks(conn: sqlite3.Connection, workflow_id: str,
                           definition_loop_ids: Iterable[str] = ()
                           ) -> dict[str, str]:
    """Alias -> public loop header step_id fallback when node coordinates are
    missing (e.g. a database upgraded from a build that did not persist
    ``workflow_nodes.loop_step`` rows, or canonical slices whose hashed
    ``slice_id``/``step_id`` lost their node link).

    Keeps loop slices nested instead of degrading them into flat standalone
    rows. Accepts public header ids, hashed canonical ``loop_item_id`` values,
    workflow_steps header keys and legacy ``slice_id`` prefixes.
    """
    out: dict[str, str] = {}

    def register(alias: object, loop_id: str) -> None:
        alias_text = str(alias or "").strip()
        public = str(loop_id or "").strip()
        if not alias_text or not public:
            return
        out.setdefault(alias_text, public)

    def register_loop(loop_id: object) -> None:
        public = str(loop_id or "").strip()
        if not public:
            return
        register(public, public)
        register(_loop_item_hash(workflow_id, public), public)

    for loop_id in definition_loop_ids:
        register_loop(loop_id)
    try:
        rows = conn.execute(
            "SELECT step_id, loop_id, loop_header_id, slice_kind FROM workflow_steps "
            "WHERE workflow_id=? "
            "AND (slice_kind='loop_header' OR loop_id IS NOT NULL "
            "     OR loop_header_id IS NOT NULL) ORDER BY rowid",
            (workflow_id,)).fetchall()
    except sqlite3.OperationalError:
        rows = []
    for row in rows:
        loop_id = str(row["loop_id"] or row["loop_header_id"] or "").strip()
        if not loop_id:
            continue
        register_loop(loop_id)
        header_id = str(row["step_id"] or "").strip()
        if header_id and str(row["slice_kind"] or "") == "loop_header":
            register(header_id, loop_id)
    # Other node kinds (logical_step/flat_step) retain loop_item_id when the
    # loop_step row itself is missing; step_id is the public loop header id.
    try:
        node_rows = conn.execute(
            "SELECT step_id, loop_item_id FROM workflow_nodes "
            "WHERE workflow_id=? AND loop_item_id IS NOT NULL "
            "ORDER BY CASE node_kind WHEN 'loop_step' THEN 0 ELSE 1 END, rowid",
            (workflow_id,)).fetchall()
    except sqlite3.OperationalError:
        node_rows = []
    for row in node_rows:
        loop_hash = str(row["loop_item_id"] or "").strip()
        step_id = str(row["step_id"] or "").strip()
        if loop_hash and step_id:
            out.setdefault(loop_hash, step_id)
            register(step_id, step_id)
            register_loop(step_id)
    return out


def _loop_hierarchy(loop_ids: list[str]) -> tuple[dict[str, str | None], dict[str, int]]:
    """根据 loop id 的点路径推导父子关系与深度（定义/迁移坐标都保留路径）。"""
    parents: dict[str, str | None] = {}
    for lid in loop_ids:
        parent = None
        for other in loop_ids:
            if other != lid and lid.startswith(other + "."):
                if parent is None or len(other) > len(parent):
                    parent = other
        parents[lid] = parent
    depths: dict[str, int] = {}

    def depth(lid: str) -> int:
        if lid in depths:
            return depths[lid]
        parent = parents.get(lid)
        depths[lid] = 0 if not parent else depth(parent) + 1
        return depths[lid]

    for lid in loop_ids:
        depth(lid)
    return parents, depths


def _cycle_rows(conn: sqlite3.Connection, workflow_id: str) -> dict[str, dict]:
    try:
        rows = conn.execute(
            "SELECT cycle_id, cycle_key, loop_item_id, title, delivers_json, "
            "acceptance_json, entry_json, blocked_by_json, entry_logical_step_id, "
            "state FROM cycles WHERE workflow_id=? ORDER BY rowid",
            (workflow_id,)).fetchall()
    except sqlite3.OperationalError:
        return {}
    return {str(row["cycle_id"]): dict(row) for row in rows}


def _slice_phase(row: dict) -> str | None:
    """Derive the per-slice cycle phase (implement/verify/fix/decide) canonically.

    ``workflow_slices`` does not carry the per-logical-step phase; the same
    deterministic hint classifier used at expansion time reconstructs it, so
    the public ``cycle_spec`` keeps its historical shape.
    """
    try:
        from .workflow_definition.loop import _loop_step_phase
    except Exception:  # pragma: no cover - import cycle guard
        return None
    return _loop_step_phase({
        "id": str(row.get("logical_step_id") or ""),
        "title": str(row.get("title") or ""),
        "role": str(row.get("role_slug") or ""),
    })


def _cycle_fields(loop_id: str | None, cycle_key: str, crow: dict | None,
                  loop_specs: dict[str, dict],
                  cycle_key_by_id: dict[str, str]) -> dict:
    """Merge canonical ``cycles`` metadata with definition-cycle specs."""
    spec = ((loop_specs.get(loop_id or "") or {}).get("cycle_specs") or {}).get(
        cycle_key) or {}
    if crow is None:
        return {
            "title": spec.get("title"),
            "delivers": list(spec.get("delivers") or []),
            "acceptance": list(spec.get("acceptance") or []),
            "entry": list(spec.get("entry") or []),
            "blocked_by": list(spec.get("blocked_by") or []),
            "phase": spec.get("phase"),
        }
    blocked = [
        cycle_key_by_id.get(str(item), str(item))
        for item in jloads(crow.get("blocked_by_json"), [])
    ]
    return {
        "title": crow.get("title") or spec.get("title"),
        "delivers": jloads(crow.get("delivers_json"), []),
        "acceptance": jloads(crow.get("acceptance_json"), []),
        "entry": jloads(crow.get("entry_json"), []),
        "blocked_by": blocked or list(spec.get("blocked_by") or []),
        "phase": spec.get("phase"),
    }


def read_model(conn: sqlite3.Connection, wid: str) -> dict | None:
    """返回 ``{workflow_id, task_id, loops, cycles, slices}``；workflow 不存在返回 None。

    loops 按 ``loop_item_id`` 分组并暴露 ``parent_loop_item_id``/``depth``；外层 loop 的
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
    def_order = _definition_order(definition)
    loop_nodes = _loop_nodes(conn, wid)
    loop_header_titles = _loop_header_titles(conn, wid)
    loop_by_hash = {value: key for key, value in loop_nodes.items()}
    loop_header_fallbacks: dict[str, str] | None = None
    loop_ids = list(loop_nodes)
    parents, depths = _loop_hierarchy(loop_ids)

    base_columns = (
        "rowid AS ordinal, slice_id, step_id, logical_step_id, "
        "cycle_id, cycle_key, loop_item_id, slice_kind, slice_index, "
        "is_entry_slice, title, role_slug, status, run_id, updated_at, "
        "entry_json, acceptance_json, cycle_blocked_by_json, "
        "depends_on_json, slice_evidence_contract_json, "
        "slice_evidence_contract_hash"
    )
    rows, _has_obs_columns = select_slice_rows(
        conn, base_columns,
        where_sql="WHERE workflow_id=?", order_sql="ORDER BY rowid",
        params=(wid,))
    fallback_order = len(def_order) + 1_000_000
    # Definition order is authoritative for logical presentation; rowid keeps
    # insertion order for runtime-generated Slices not present in the definition.
    rows.sort(key=lambda row: (
        def_order.get(str(row["slice_id"]), fallback_order), row["ordinal"]))

    cycle_rows = _cycle_rows(conn, wid)
    cycle_key_by_id = {
        str(cid): str(crow["cycle_key"])
        for cid, crow in cycle_rows.items()
    }
    from . import readiness
    verdict_rows = [dict(row) for row in rows]
    verdicts = readiness.workflow_slice_readiness(conn, wid, verdict_rows)
    readiness.annotate_steps(verdict_rows, verdicts)
    verdict_fields = {
        str(row["slice_id"]): {
            "ready": row.get("ready", False),
            "blocked_reason": row.get("blocked_reason"),
            "blocked": row.get("blocked"),
        }
        for row in verdict_rows
    }
    pending = slice_decisions.pending_for_workflow(conn, wid)
    criteria_by_step = slice_criteria.for_slices(
        conn, task_id,
        {str(row["slice_id"]): str(row["role_slug"] or "") for row in rows},
    )
    from . import wait_catalog
    wait_facts = wait_catalog.step_wait_facts(conn, wid)
    workflow_wait = wait_catalog.workflow_wait_fact(conn, wid, task_id=task_id)

    slices: list[dict] = []
    grouped: dict[tuple, list[dict]] = {}
    group_order: list[tuple] = []
    fallback_index: dict[tuple, int] = {}
    progress_items: list[dict] = []
    for row in rows:
        slice_id = str(row["slice_id"])
        cid = str(row["cycle_id"]) if row["cycle_id"] else None
        crow = cycle_rows.get(cid) if cid else None
        loop_hash = str(row["loop_item_id"]) if row["loop_item_id"] else None
        loop_id = loop_by_hash.get(loop_hash) if loop_hash else None
        if not loop_id:
            # Fallback for DBs without persisted loop_step node coordinates.
            if loop_header_fallbacks is None:
                loop_header_fallbacks = _loop_header_fallbacks(
                    conn, wid, tuple(loop_specs.keys()))
            if loop_hash:
                loop_id = loop_header_fallbacks.get(loop_hash)
            if not loop_id and crow is not None and crow.get("loop_item_id"):
                cycle_loop = str(crow["loop_item_id"])
                loop_id = (loop_by_hash.get(cycle_loop)
                           or loop_header_fallbacks.get(cycle_loop))
            if not loop_id:
                header_key = str(row["step_id"] or "")
                loop_id = loop_header_fallbacks.get(header_key)
            if not loop_id:
                prefix = slice_id.split(".", 1)[0]
                loop_id = loop_header_fallbacks.get(prefix)
        cycle_key = str(row["cycle_key"] or "")
        if crow is not None:
            cycle_key = str(crow.get("cycle_key") or cycle_key)
        if not cycle_key:
            cycle_key = slice_id
        group_key = ("cycle", cid) if cid else ("label", loop_id, cycle_key)
        index = row["slice_index"]
        if index is None:
            index = fallback_index.get(group_key, 0)
        else:
            index = int(index)
        fallback_index[group_key] = max(fallback_index.get(group_key, 0), index + 1)
        parent_slice_id = (
            loop_id if loop_id and depths.get(loop_id, 0) > 0 else None)
        public_kind = _PUBLIC_SLICE_KIND.get(
            str(row["slice_kind"] or "flat"), "plain")
        entry = _cycle_fields(loop_id, cycle_key, crow, loop_specs, cycle_key_by_id)
        cycle_spec = None
        if cid or entry.get("delivers") or entry.get("acceptance") \
                or entry.get("entry") or entry.get("blocked_by"):
            cycle_spec = {
                "key": cycle_key,
                "title": entry.get("title"),
                "delivers": list(entry.get("delivers") or []),
                "acceptance": list(entry.get("acceptance") or []),
                "entry": list(entry.get("entry") or []),
                "blocked_by": list(entry.get("blocked_by") or []),
                "phase": (_slice_phase(row) if loop_id else None)
                or entry.get("phase"),
            }
        status = str(row["status"] or "pending")
        ever_done = bool(row.get("ever_done")) or status in STEP_DONE
        last_cause = row.get("last_cause")
        item = {
            "step_id": slice_id,
            "slice_id": slice_id,
            "title": row["title"],
            "role_slug": row["role_slug"],
            "cycle_key": cycle_key,
            "loop_item_id": loop_id,
            "logical_step_id": str(row["logical_step_id"] or slice_id),
            "parent_slice_id": parent_slice_id,
            "slice_kind": public_kind,
            "slice_index": index,
            "status": status,
            "run_id": row["run_id"],
            "context_key": _context_key(task_id, slice_id),
            "pending_decision_id": pending.get(slice_id),
            "updated_at": row["updated_at"],
            # #496 rework observability + monotonic history.
            "rework_in_progress": rework_observability.rework_in_progress(
                status, last_cause),
            "rework_round": int(row.get("rework_round") or 0),
            "last_cause": last_cause,
            "rework_count": int(row.get("rework_count") or 0),
            "feedback": rework_observability.feedback_summary(
                row.get("feedback")),
            "ever_done": ever_done,
            # #497: failure/retry inputs; attention annotations follow below.
            "failure_reason": row.get("failure_reason"),
            "next_retry_at": row.get("next_retry_at"),
            "recovery_count": int(row.get("recovery_count") or 0),
            # T15：loop body 行保存的所属 cycle 规格（含迭代准则/阶段/阻塞）。
            "cycle_spec": cycle_spec,
            # #502：Split Plan 发布的 Slice Evidence Contract 执行投影与 hash。
            "slice_evidence_contract": (
                jloads(row.get("slice_evidence_contract_json"), None)
                if row.get("slice_evidence_contract_json") else None),
            "slice_evidence_contract_hash": row.get(
                "slice_evidence_contract_hash"),
            # T16：slice 首轮结构化 comment 里细化后的 entry/acceptance；缺失只提醒。
            "criteria": criteria_by_step.get(slice_id),
            **verdict_fields.get(slice_id, {
                "ready": False, "blocked_reason": None, "blocked": None}),
            **((wait_facts.get(slice_id)
                or wait_facts.get(str(row["step_id"] or ""))
                or wait_catalog.NOT_WAITING_FACT).as_fields()),
        }
        slices.append(item)
        if str(row["slice_kind"] or "") != "loop_header":
            progress_items.append(item)
        if group_key not in grouped:
            grouped[group_key] = []
            group_order.append(group_key)
        grouped[group_key].append(item)

    remediation_read_model.attach_slice_fields(conn, wid, slices)
    cycle_attention.annotate_slice_attention(slices)
    cycles: list[dict] = []
    for group_key in group_order:
        items = grouped[group_key]
        if group_key[0] == "cycle":
            cid = group_key[1]
            crow = cycle_rows.get(cid) or {}
            loop_hash = str(crow.get("loop_item_id") or "")
            if loop_hash and loop_header_fallbacks is None:
                loop_header_fallbacks = _loop_header_fallbacks(
                    conn, wid, tuple(loop_specs.keys()))
            loop_id = (
                loop_by_hash.get(loop_hash)
                or (loop_header_fallbacks or {}).get(loop_hash)
                or items[0]["loop_item_id"]
            )
            cycle_key = str(crow.get("cycle_key") or items[0]["cycle_key"])
        else:
            _, loop_id, cycle_key = group_key
            crow = None
        entry = _cycle_fields(loop_id, cycle_key, crow or None, loop_specs,
                              cycle_key_by_id)
        statuses = [item["status"] for item in items]
        rework_count = sum(
            1 for item in items if item["rework_in_progress"])
        attention = cycle_attention.cycle_metrics(items)
        cycles.append({
            "cycle_key": cycle_key,
            "title": entry.get("title")
            or next((item["title"] for item in items if item["title"]), None),
            "loop_item_id": loop_id,
            "status": aggregate_status(statuses),
            "slice_count": len(items),
            "done_count": sum(1 for status in statuses if status in STEP_DONE),
            "ever_done_count": sum(1 for item in items if item["ever_done"]),
            "rework_in_progress_count": rework_count,
            "rework_round": max(
                (item["rework_round"] for item in items), default=0),
            "rework_in_progress": rework_count > 0,
            "pending_decision_count": sum(
                1 for item in items if item["pending_decision_id"]),
            "delivers": list(entry.get("delivers") or []),
            "acceptance": list(entry.get("acceptance") or []),
            "entry": list(entry.get("entry") or []),
            "blocked_by": list(entry.get("blocked_by") or []),
            "phase": entry.get("phase"),
            **attention,
            **remediation_read_model.aggregate_fields(items),
        })

    own_slices: dict[str, list[dict]] = {}
    first_seen: dict[str, int] = {}
    for position, item in enumerate(slices):
        loop_id = item["loop_item_id"]
        if not loop_id:
            continue
        own_slices.setdefault(loop_id, []).append(item)
        first_seen.setdefault(loop_id, position)
    for loop_id in own_slices:
        if loop_id not in loop_ids:
            loop_ids.append(loop_id)
    parents, depths = _loop_hierarchy(loop_ids)
    for item in slices:
        loop_id = item["loop_item_id"]
        item["parent_slice_id"] = (
            loop_id if loop_id and depths.get(loop_id, 0) > 0 else None)
    children: dict[str, list[str]] = {}
    for loop_id in loop_ids:
        parent = parents.get(loop_id)
        if parent:
            children.setdefault(parent, []).append(loop_id)

    def subtree(loop_id: str) -> list[dict]:
        out = list(own_slices.get(loop_id, []))
        for child in children.get(loop_id, []):
            out.extend(subtree(child))
        return out

    def loop_subtree_ids(loop_id: str) -> list[str]:
        out = [loop_id]
        for child in children.get(loop_id, []):
            out.extend(loop_subtree_ids(child))
        return out

    raw_by_slice_id = {
        str(row["slice_id"]): row for row in rows
        if str(row.get("slice_id") or "")
    }
    structural_slices: list[dict] = []
    for item in slices:
        raw = raw_by_slice_id.get(item["slice_id"])
        if raw is None:
            continue
        structural_slices.append({
            "slice_id": item["slice_id"],
            "loop_id": item["loop_item_id"],
            "cycle_key": item["cycle_key"],
            "depends_on": jloads(raw.get("depends_on_json"), []),
            "cycle_blocked_by": jloads(
                raw.get("cycle_blocked_by_json"), []),
        })
    cycle_ref_map: dict[str, str] = {}
    for cid, crow in cycle_rows.items():
        if crow.get("cycle_key"):
            cycle_ref_map[str(cid)] = str(crow["cycle_key"])
    for raw in rows:
        if raw.get("cycle_id") and raw.get("cycle_key"):
            cycle_ref_map.setdefault(
                str(raw["cycle_id"]), str(raw["cycle_key"]))
    parallel_by_loop = cycle_attention.structural_parallel_by_loop(
        [{"loop_id": cycle.get("loop_item_id"),
          "cycle_key": cycle.get("cycle_key")} for cycle in cycles],
        structural_slices,
        cycle_ref_map,
    )

    loops: list[dict] = []
    ordered = sorted(
        loop_ids,
        key=lambda lid: (depths.get(lid, 0), first_seen.get(lid, fallback_order)))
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
                logical = item["logical_step_id"]
                if logical and logical not in body:
                    body.append(logical)
        rework_count = sum(
            1 for item in members if item["rework_in_progress"])
        subtree_ids = set(loop_subtree_ids(loop_id))
        loop_cycle_objs = [
            cycle for cycle in cycles
            if cycle.get("loop_item_id") in subtree_ids
        ]
        attention = cycle_attention.loop_metrics(
            loop_cycle_objs,
            parallel_capable=parallel_by_loop.get(loop_id),
        )
        loops.append({
            "loop_item_id": loop_id,
            "title": spec.get("title") or loop_header_titles.get(loop_id),
            "kind": spec.get("kind"),
            "parent_loop_item_id": parents.get(loop_id),
            "depth": depths.get(loop_id, 0),
            "status": aggregate_status(statuses) if statuses else "pending",
            "cycles": loop_cycles,
            "body": body,
            "concurrency": spec.get("concurrency", "serial"),
            "slice_count": len(members),
            "done_count": sum(1 for status in statuses if status in STEP_DONE),
            "ever_done_count": sum(1 for item in members if item["ever_done"]),
            "rework_in_progress_count": rework_count,
            "rework_round": max(
                (item["rework_round"] for item in members), default=0),
            "pending_decision_count": sum(
                1 for item in members if item["pending_decision_id"]),
            **attention,
            **remediation_read_model.aggregate_fields(members),
        })

    workflow_attention = cycle_attention.workflow_metrics(cycles, loops)
    remediation_fields = remediation_read_model.aggregate_fields(
        [item for item in slices
         if str(item.get("slice_kind") or "") != "loop_header"])
    return {
        "workflow_id": str(wf["id"]),
        "task_id": task_id,
        "loops": loops,
        "cycles": cycles,
        "slices": slices,
        **workflow_attention,
        **remediation_fields,
        **progress(
            [item["status"] for item in progress_items],
            ever_done=[item["ever_done"] for item in progress_items],
            rework_flags=[
                item["rework_in_progress"] for item in progress_items],
        ),
        **workflow_wait.as_fields(),
    }
