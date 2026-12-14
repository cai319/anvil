"""Loop summary handoff between Cycles (#378).

Each physical Slice keeps its own Native Session; this module never reads or
shares full conversations across Cycles. When ``LOOP_CARRY_SUMMARY`` is enabled
(default off), a new Cycle's cold CIC gets one small block:

* the previous Cycle's **same Logical Step** summary, and
* an evidence pointer (previous Slice/run + compact evidence refs),

bounded to ``LOOP_CARRY_SUMMARY_MAX_TOKENS`` (default 500). Cycles are scoped by
canonical ``loop_item_id`` + ``cycle_id``, so nested loops never borrow a
sibling loop's Cycle or Logical Step. Legacy ``workflow_steps`` rows remain a
read-only fallback for workflows that predate the canonical slice tables.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3

from .. import config
from .memory_tiers import truncate_tokens

BLOCK_NAME = "loop_carry"
_SOURCE_MAX_REFS = 3
_SOURCE_REF_CHARS = 120


def _hid(prefix: str, *parts: object) -> str:
    raw = "|".join(str(part or "") for part in parts)
    return prefix + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _json_list(value: object) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return []
    return value if isinstance(value, list) else []


def _row(conn: sqlite3.Connection, sql: str,
         params: tuple) -> sqlite3.Row | None:
    try:
        return conn.execute(sql, params).fetchone()
    except sqlite3.Error:
        return None


def _loop_aliases(conn: sqlite3.Connection, workflow_id: str,
                  loop_item_id: str) -> list[str]:
    """Canonical loop id plus the readable loop step ids it maps to."""
    aliases = {loop_item_id}
    try:
        for row in conn.execute(
                "SELECT step_id FROM workflow_nodes WHERE workflow_id=? "
                "AND loop_item_id=? AND node_kind='loop_step'",
                (workflow_id, loop_item_id)):
            if row["step_id"]:
                aliases.add(str(row["step_id"]))
        for row in conn.execute(
                "SELECT step_id FROM workflow_steps WHERE workflow_id=? "
                "AND slice_kind='loop_header'", (workflow_id,)):
            step_id = str(row["step_id"] or "")
            if step_id and _hid("loop_", workflow_id, step_id) == loop_item_id:
                aliases.add(step_id)
    except sqlite3.Error:
        pass
    return sorted(aliases)


def _slice_from_row(row: sqlite3.Row) -> dict:
    return {
        "workflow_id": str(row["workflow_id"] or ""),
        "slice_id": str(row["slice_id"] or ""),
        "raw_step_id": str(row["step_id"] or ""),
        "loop_item_id": str(row["loop_item_id"] or ""),
        "cycle_id": str(row["cycle_id"] or ""),
        "cycle_key": str(row["cycle_key"] or ""),
        "logical_step_id": str(row["logical_step_id"] or ""),
    }


def _legacy_slice(conn: sqlite3.Connection, row: sqlite3.Row,
                  workflow_id: str) -> dict:
    loop_id = str(row["loop_id"] or "")
    cycle_key = str(row["cycle_key"] or row["slice_key"] or "")
    loop_item_id = _hid("loop_", workflow_id, loop_id) if loop_id else ""
    cycle_id = ""
    if loop_item_id and cycle_key:
        found = _row(
            conn,
            "SELECT cycle_id FROM cycles WHERE workflow_id=? AND loop_item_id=? "
            "AND cycle_key=? ORDER BY rowid DESC LIMIT 1",
            (workflow_id, loop_item_id, cycle_key))
        cycle_id = str(found["cycle_id"] or "") if found is not None else ""
    return {
        "workflow_id": workflow_id,
        "slice_id": str(row["step_id"] or ""),
        "raw_step_id": str(row["step_id"] or ""),
        "loop_item_id": loop_item_id,
        "cycle_id": cycle_id,
        "cycle_key": cycle_key,
        "logical_step_id": str(row["body_step_id"] or ""),
    }


def resolve_current_slice(conn: sqlite3.Connection, *, slice_id: str | None,
                          run_id: str | None = None) -> dict | None:
    """Resolve the current Slice to canonical Cycle coordinates.

    ``slice_id`` is the physical Slice id (the run's ``step_id``). The run, when
    present, supplies the workflow id and a fallback Slice id. Reads prefer the
    canonical ``workflow_slices`` row and fall back to legacy ``workflow_steps``.
    """
    workflow_id = ""
    sid = str(slice_id or "").strip()
    if run_id:
        run = _row(
            conn, "SELECT workflow_id, step_id FROM runs WHERE id=?", (run_id,))
        if run is not None:
            workflow_id = str(run["workflow_id"] or "")
            sid = sid or str(run["step_id"] or "").strip()
    if not sid:
        return None
    row = None
    if workflow_id:
        row = _row(
            conn,
            "SELECT workflow_id, slice_id, step_id, loop_item_id, cycle_id, "
            "cycle_key, logical_step_id FROM workflow_slices "
            "WHERE workflow_id=? AND slice_id=? ORDER BY updated_at DESC LIMIT 1",
            (workflow_id, sid))
    if row is None:
        row = _row(
            conn,
            "SELECT workflow_id, slice_id, step_id, loop_item_id, cycle_id, "
            "cycle_key, logical_step_id FROM workflow_slices WHERE slice_id=? "
            "ORDER BY updated_at DESC LIMIT 1", (sid,))
    if row is not None:
        return _slice_from_row(row)
    # Legacy fallback: the scheduler's workflow_steps row is the Slice identity.
    if workflow_id:
        legacy = _row(
            conn,
            "SELECT * FROM workflow_steps WHERE workflow_id=? AND step_id=?",
            (workflow_id, sid))
        if legacy is not None:
            return _legacy_slice(conn, legacy, workflow_id)
    legacy = _row(
        conn,
        "SELECT ws.*, w.id AS _workflow_id FROM workflow_steps ws "
        "JOIN workflows w ON w.id=ws.workflow_id "
        "WHERE ws.step_id=? ORDER BY w.created_at DESC, w.rowid DESC LIMIT 1",
        (sid,))
    if legacy is not None:
        return _legacy_slice(conn, legacy, str(legacy["_workflow_id"] or ""))
    return None


def _blocker_cycle_ids(workflow_id: str, loop_item_id: str,
                       blockers: list) -> list[str]:
    """Resolve ``cycles.blocked_by_json`` entries to canonical cycle ids.

    A split-plan publish stores the readable cycle **keys** (``["c1"]``), while
    ``cycles.cycle_id`` holds canonical ``cyc_...`` hashes (the same values
    ``loop_slices.instantiate_cycle_slices`` resolves). Accept both so a key
    never silently falls through to rowid order.
    """
    resolved: list[str] = []
    for blocker in blockers:
        text = str(blocker).strip()
        if not text:
            continue
        if text not in resolved:
            resolved.append(text)
        if not text.startswith("cyc_"):
            canonical = _hid("cyc_", workflow_id, loop_item_id, text)
            if canonical not in resolved:
                resolved.append(canonical)
    return resolved


def _previous_cycle(conn: sqlite3.Connection, current: dict) -> dict | None:
    """Previous Cycle in the **same loop**, by dependency then declaration order.

    Scoping on ``loop_item_id`` is what keeps nested loops independent: the same
    ``cycle_key`` (e.g. ``c2``) in another loop occurrence is not a predecessor.
    """
    workflow_id = current.get("workflow_id") or ""
    loop_item_id = current.get("loop_item_id") or ""
    if not workflow_id or not loop_item_id:
        return None
    row = None
    if current.get("cycle_id"):
        row = _row(
            conn,
            "SELECT cycle_id, cycle_key, blocked_by_json, rowid AS _rid "
            "FROM cycles WHERE cycle_id=?", (current["cycle_id"],))
    if row is None and current.get("cycle_key"):
        row = _row(
            conn,
            "SELECT cycle_id, cycle_key, blocked_by_json, rowid AS _rid "
            "FROM cycles WHERE workflow_id=? AND loop_item_id=? AND cycle_key=? "
            "ORDER BY rowid DESC LIMIT 1",
            (workflow_id, loop_item_id, current["cycle_key"]))
    if row is not None:
        blockers = _blocker_cycle_ids(
            workflow_id, loop_item_id, _json_list(row["blocked_by_json"]))
        if blockers:
            marks = ",".join("?" for _ in blockers)
            previous = _row(
                conn,
                "SELECT cycle_id, cycle_key, blocked_by_json, rowid AS _rid "
                "FROM cycles WHERE workflow_id=? AND loop_item_id=? "
                f"AND cycle_id IN ({marks}) ORDER BY rowid DESC LIMIT 1",
                (workflow_id, loop_item_id, *blockers))
            if previous is not None:
                return dict(previous)
        previous = _row(
            conn,
            "SELECT cycle_id, cycle_key, blocked_by_json, rowid AS _rid "
            "FROM cycles WHERE workflow_id=? AND loop_item_id=? AND rowid < ? "
            "ORDER BY rowid DESC LIMIT 1",
            (workflow_id, loop_item_id, int(row["_rid"])))
        return dict(previous) if previous is not None else None

    # Legacy fallback: order cycles by their first workflow_steps row.
    aliases = _loop_aliases(conn, workflow_id, loop_item_id)
    if not aliases:
        return None
    marks = ",".join("?" for _ in aliases)
    cycle_rows = conn.execute(
        "SELECT cycle_key, MIN(rowid) AS first_rowid FROM workflow_steps "
        f"WHERE workflow_id=? AND slice_kind='loop_body' AND loop_id IN ({marks}) "
        "GROUP BY cycle_key ORDER BY first_rowid",
        (workflow_id, *aliases)).fetchall()
    keys = [str(cycle_row["cycle_key"] or "") for cycle_row in cycle_rows]
    key = str(current.get("cycle_key") or "")
    if key not in keys:
        return None
    index = keys.index(key)
    if index <= 0:
        return None
    return {"cycle_id": None, "cycle_key": keys[index - 1],
            "blocked_by_json": "[]"}


def _evidence_refs(value: object) -> list[str]:
    refs: list[str] = []
    for item in _json_list(value):
        if not isinstance(item, dict):
            continue
        ref = item.get("ref") or item.get("label")
        if not ref:
            continue
        kind = str(item.get("kind") or "note")
        text = str(ref)
        if len(text) > _SOURCE_REF_CHARS:
            text = text[:_SOURCE_REF_CHARS] + "…"
        refs.append(f"{kind}:{text}")
        if len(refs) >= _SOURCE_MAX_REFS:
            break
    return refs


def _previous_logical_step(conn: sqlite3.Connection, current: dict,
                           previous: dict) -> dict | None:
    """Previous Cycle's Slice for the same Logical Step (summary + pointer)."""
    workflow_id = current.get("workflow_id") or ""
    loop_item_id = current.get("loop_item_id") or ""
    logical_step_id = current.get("logical_step_id") or ""
    if not workflow_id or not loop_item_id or not logical_step_id:
        return None

    slice_row = None
    if previous.get("cycle_id"):
        slice_row = _row(
            conn,
            "SELECT slice_id, status, run_id FROM workflow_slices "
            "WHERE workflow_id=? AND cycle_id=? AND logical_step_id=? "
            "ORDER BY COALESCE(slice_index, 0), rowid LIMIT 1",
            (workflow_id, previous["cycle_id"], logical_step_id))

    legacy = None
    cycle_key = str(previous.get("cycle_key") or "")
    if cycle_key:
        aliases = _loop_aliases(conn, workflow_id, loop_item_id)
        marks = ",".join("?" for _ in aliases) or "''"
        legacy = _row(
            conn,
            "SELECT step_id, summary, evidence_json, status, run_id "
            "FROM workflow_steps WHERE workflow_id=? "
            "AND COALESCE(NULLIF(cycle_key,''), slice_key)=? "
            "AND body_step_id=? "
            f"AND loop_id IN ({marks}) "
            "ORDER BY rowid LIMIT 1",
            (workflow_id, cycle_key, logical_step_id, *aliases))
    if legacy is None and slice_row is not None:
        legacy = _row(
            conn,
            "SELECT step_id, summary, evidence_json, status, run_id "
            "FROM workflow_steps WHERE workflow_id=? AND step_id=?",
            (workflow_id, slice_row["slice_id"]))
    if legacy is None and slice_row is None:
        return None

    source = legacy if legacy is not None else slice_row
    summary = str(source["summary"] or "") if legacy is not None else ""
    evidence = _evidence_refs(
        legacy["evidence_json"] if legacy is not None else None)
    status = str(source["status"] or "")
    # Only hand off work the previous Cycle actually produced. A parallel or
    # still-running predecessor must not leak an empty/incomplete pointer.
    if status not in ("approved", "skipped", "submitted") and not (
            summary or evidence):
        return None
    return {
        "slice_id": str(source["step_id"] if legacy is not None
                        else source["slice_id"] or ""),
        "run_id": str(source["run_id"] or ""),
        "status": status,
        "summary": summary,
        "evidence": evidence,
    }


def _carry_text(current: dict, previous: dict, source: dict) -> str:
    summary = source.get("summary") or ""
    lines = [
        "## 上一 Cycle 同一步骤交接（只读）",
        f"- Loop：{current.get('loop_item_id')}",
        f"- 上一 Cycle：{previous.get('cycle_key') or '—'}",
        f"- 逻辑步骤：{current.get('logical_step_id')}",
        f"- 上一 Slice：{source.get('slice_id') or '—'}"
        f"（{source.get('status') or '未知'}；run={source.get('run_id') or '—'}）",
        "- 结论：" + (summary.strip() or "（无摘要，按下列证据指针按需读取）"),
    ]
    if source.get("evidence"):
        lines.append("- 证据指针：" + "；".join(source["evidence"]))
    lines.append(
        "- 规则：只把本摘要/指针当作上一 Cycle 的交接；每个 Cycle 的 Native "
        "Session 独立，不要假设共享上一 Cycle 的会话，也不要读取其他 Slice 的"
        "原始对话。")
    return "\n".join(lines)


def carry_block(conn: sqlite3.Connection, *, slice_id: str | None,
                run_id: str | None = None,
                token_limit: int | None = None) -> dict | None:
    """Build the optional cold-CIC handoff block for the current Slice.

    Returns ``None`` when the flag is off, the Slice is not inside a Loop, it is
    the first Cycle, or no previous same-Logical-Step Slice exists. The returned
    block is a normal raw context block and its text is token-bounded.
    """
    if not bool(getattr(config, "LOOP_CARRY_SUMMARY", False)):
        return None
    current = resolve_current_slice(
        conn, slice_id=slice_id, run_id=run_id)
    if not current or not current.get("loop_item_id") or not current.get(
            "logical_step_id"):
        return None
    previous = _previous_cycle(conn, current)
    if not previous:
        return None
    source = _previous_logical_step(conn, current, previous)
    if not source:
        return None
    limit = int(
        config.LOOP_CARRY_SUMMARY_MAX_TOKENS if token_limit is None
        else token_limit)
    text = truncate_tokens(_carry_text(current, previous, source), limit)
    if not text.strip():
        return None
    return {
        "priority": 49,
        "order": 51,
        "cap": max(1000, limit * 4),
        "min": 100,
        "text": text,
        "name": BLOCK_NAME,
        "layer": "L1",
        "kind": BLOCK_NAME,
        "scope": "task",
        "source_ids": [
            source.get("slice_id"), current.get("logical_step_id"),
            current.get("loop_item_id")],
    }


__all__ = [
    "BLOCK_NAME",
    "carry_block",
    "resolve_current_slice",
]
