"""#507: idempotent repair for non-evidence deterministic Context gaps.

This module owns the mechanical (L0) actions of the context remediation
strategy and the resolution of replay targets (Split Planner producer / Cycle
entry Slice) when a persisted canonical rebuild is impossible:

* ``split_plan`` / ``cycle_spec`` -> re-attach a published Split Plan or
  rebuild the runtime plan from persisted producer inputs; fall back to
  rerunning the Split Planner producer Slice;
* ``entry_materials`` -> restore ``cycle_materials`` from the canonical plan /
  loop definition / Cycle entry criteria;
* ``working_set`` -> re-attach the explicit binding to the canonical published
  Working Set or derive/bind a canonical Working Set from persisted Cycle and
  entry-Slice records; fall back to rerunning the Cycle entry Slice;
* derived blocks (``acceptance_rules`` / ``prior_findings`` /
  ``dependency_outputs`` etc.) -> sync the Slice projection from the approved
  definition (never rewriting the definition) and re-render; no extra Slice.

Nothing here fabricates Agent Evidence, writes the approved workflow
definition, or bypasses a human gate.
"""
from __future__ import annotations

import hashlib
import sqlite3
from typing import Any

from .. import run_status
from ..util import jdumps, jloads, now_iso
from . import (
    context_preflight, cycle_split_plan, readiness, workflow_state, working_set,
)


def _hid(prefix: str, *parts: object) -> str:
    raw = "|".join(str(part or "") for part in parts)
    return prefix + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def context_block_entries(pf: dict) -> list[dict]:
    """Missing required entries that belong to non-evidence Context repair."""
    out: list[dict] = []
    for entry in pf.get("missing") or []:
        if not isinstance(entry, dict):
            continue
        if not entry.get("repairable", True):
            continue
        name = str(entry.get("name") or entry.get("block") or "")
        category = str(entry.get("category") or "")
        if (category in ("planning", "derived")
                or name in context_preflight.PLANNING_BLOCKS
                or name in context_preflight.DERIVED_BLOCKS):
            out.append(entry)
    return out


def compact_entries(entries: list[dict]) -> list[dict]:
    """Stable JSON-serializable summary stored in remediation handoff/state."""
    out: list[dict] = []
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or entry.get("block") or "")
        action = str(entry.get("action") or context_preflight.classify_block(
            name).get("action") or "")
        out.append({
            "block": name,
            "name": name,
            "kind": str(entry.get("kind") or "block"),
            "category": str(entry.get("category") or "context"),
            "fallback_origin": entry.get("fallback_origin"),
            "strategy": entry.get("strategy")
            or context_preflight.STRATEGY_CONTEXT,
            "action": action,
            "reason": str(entry.get("reason") or "missing_required_block"),
            "source": entry.get("source") or {},
        })
    return out


# ---- read helpers ----------------------------------------------------------


def _workflow_row(conn: sqlite3.Connection, workflow_id: str) -> dict | None:
    try:
        row = conn.execute(
            "SELECT id, task_id, definition_json FROM workflows WHERE id=?",
            (workflow_id,)).fetchone()
    except sqlite3.Error:
        return None
    return dict(row) if row is not None else None


def _definition(conn: sqlite3.Connection, workflow_id: str) -> dict:
    wf = _workflow_row(conn, workflow_id)
    if wf is None:
        return {}
    data = jloads((wf or {}).get("definition_json"), {})
    return data if isinstance(data, dict) else {}


def _slice_row(conn: sqlite3.Connection, workflow_id: str,
               slice_id: str) -> dict | None:
    try:
        row = conn.execute(
            "SELECT * FROM workflow_slices WHERE workflow_id=? AND slice_id=? "
            "LIMIT 1", (workflow_id, slice_id)).fetchone()
    except sqlite3.OperationalError:
        return None
    return dict(row) if row is not None else None


def _cycle_row(conn: sqlite3.Connection, cycle_id: str | None) -> dict | None:
    if not cycle_id:
        return None
    try:
        row = conn.execute(
            "SELECT * FROM cycles WHERE cycle_id=?", (cycle_id,)).fetchone()
    except sqlite3.OperationalError:
        return None
    return dict(row) if row is not None else None


def _is_human_gate(row: dict | None) -> bool:
    if not isinstance(row, dict):
        return False
    if int(row.get("gate") or 0):
        return True
    if str(row.get("kind") or "task") == "decision":
        return True
    if str(row.get("decision_authority") or "") == "human":
        return True
    return False


def _has_active_run(conn: sqlite3.Connection, wid: str, sid: str) -> bool:
    placeholders = run_status.sql_placeholders(run_status.ACTIVE_RUN_STATUSES)
    row = conn.execute(
        f"SELECT 1 FROM runs WHERE workflow_id=? AND "
        f"COALESCE(NULLIF(step_id,''), slice_key)=? "
        f"AND status IN ({placeholders}) LIMIT 1",
        (wid, sid, *run_status.ACTIVE_RUN_STATUSES)).fetchone()
    if row is not None:
        return True
    slice_row = _slice_row(conn, wid, sid) or {}
    run_id = str(slice_row.get("run_id") or "").strip()
    if not run_id:
        return False
    run = conn.execute("SELECT status FROM runs WHERE id=?",
                       (run_id,)).fetchone()
    return run is not None and str(run["status"] or "") in (
        run_status.ACTIVE_RUN_STATUSES)


def _waiting_human_ids(conn: sqlite3.Connection, wid: str) -> set[str]:
    try:
        units = readiness.load_slice_units(conn, wid)
        if not units:
            units = readiness.load_step_units(conn, wid)
        return readiness.awaiting_human_ids(conn, wid, units)
    except Exception:  # noqa: BLE001 — conservative read-only check
        return set()


def _eligible_target(conn: sqlite3.Connection, wid: str, sid: str,
                     consuming_sid: str, waiting: set[str]) -> bool:
    if not sid or sid == consuming_sid:
        return False
    row = _slice_row(conn, wid, sid)
    if row is None:
        return False
    if str(row.get("status") or "") not in (
            "approved", "done", "skipped"):
        return False
    if _is_human_gate(row) or sid in waiting:
        return False
    if _has_active_run(conn, wid, sid):
        return False
    return True


def _slices_for_step(conn: sqlite3.Connection, wid: str,
                     step_id: str) -> list[dict]:
    if not step_id:
        return []
    rows = conn.execute(
        "SELECT * FROM workflow_slices WHERE workflow_id=? AND "
        "(slice_id=? OR step_id=? OR logical_step_id=?) "
        "ORDER BY slice_index, slice_id",
        (wid, step_id, step_id, step_id)).fetchall()
    return [dict(row) for row in rows]


def _split_planner_targets(conn: sqlite3.Connection, wid: str,
                           consuming: dict, waiting: set[str]) -> list[str]:
    consuming_sid = str(consuming.get("slice_id")
                        or consuming.get("step_id") or "")
    cycle = _cycle_row(conn, consuming.get("cycle_id"))
    loop_item_id = str((cycle or {}).get("loop_item_id")
                       or consuming.get("loop_item_id") or "")
    step_candidates: list[str] = []
    if loop_item_id:
        try:
            strict = cycle_split_plan._strict_loop_context(
                conn, wid, loop_item_id)
        except Exception:  # noqa: BLE001
            strict = None
        if isinstance(strict, dict) and strict.get("from_step"):
            step_candidates.append(str(strict["from_step"]))
        try:
            aliases = cycle_split_plan._loop_item_aliases(
                conn, wid, loop_item_id)
            marks = ",".join("?" for _ in aliases)
            for row in conn.execute(
                    f"SELECT producer_slice_id FROM cycle_split_plans "
                    f"WHERE workflow_id=? AND loop_item_id IN ({marks}) "
                    "ORDER BY created_at DESC, rowid DESC LIMIT 5",
                    (wid, *aliases)).fetchall():
                producer = str(row["producer_slice_id"] or "").strip()
                if producer and producer not in step_candidates:
                    step_candidates.append(producer)
        except Exception:  # noqa: BLE001
            pass
    # Fallback: explicit split_plan step declarations in the loop header or
    # the workflow's plan_slices steps.
    definition = _definition(conn, wid)
    steps = definition.get("steps") or definition.get("children") or []
    if loop_item_id:
        for step in steps if isinstance(steps, list) else []:
            if not isinstance(step, dict):
                continue
            loop = step.get("loop")
            if not isinstance(loop, dict):
                continue
            step_id = str(step.get("id") or step.get("step_id") or "")
            loop_key = str(loop.get("loop_key") or "")
            if loop_item_id not in (
                    _hid("loop_", wid, step_id), step_id, loop_key):
                continue
            for dep in step.get("depends_on") or loop.get("depends_on") or []:
                dep = str(dep or "").strip()
                if dep and dep not in step_candidates:
                    step_candidates.append(dep)
    try:
        plan_slices = [
            str(row["step_id"]) for row in conn.execute(
                "SELECT step_id FROM workflow_steps WHERE workflow_id=? "
                "AND kind IN ('plan_slices','split_plan') ORDER BY rowid",
                (wid,)).fetchall()
            if str(row["step_id"] or "").strip()]
    except sqlite3.Error:
        plan_slices = []
    for sid in plan_slices:
        if sid not in step_candidates:
            step_candidates.append(sid)
    targets: list[str] = []
    for step_id in step_candidates:
        for row in _slices_for_step(conn, wid, step_id):
            sid = str(row.get("slice_id") or "")
            if not _eligible_target(conn, wid, sid, consuming_sid, waiting):
                continue
            if sid not in targets:
                targets.append(sid)
    return targets


def _cycle_entry_targets(conn: sqlite3.Connection, wid: str,
                         consuming: dict, waiting: set[str]) -> list[str]:
    consuming_sid = str(consuming.get("slice_id")
                        or consuming.get("step_id") or "")
    cycle_id = str(consuming.get("cycle_id") or "")
    if not cycle_id:
        return []
    rows = conn.execute(
        "SELECT slice_id FROM workflow_slices WHERE workflow_id=? "
        "AND cycle_id=? AND is_entry_slice=1 ORDER BY slice_index, slice_id",
        (wid, cycle_id)).fetchall()
    targets: list[str] = []
    for row in rows:
        sid = str(row["slice_id"] or "")
        if _eligible_target(conn, wid, sid, consuming_sid, waiting):
            targets.append(sid)
    return targets


def rerun_targets(conn: sqlite3.Connection, workflow_id: str,
                  consuming_row: dict, entries: list[dict]) -> list[str]:
    """Resolve replay targets for context entries whose mechanical repair may
    not suffice (Split Planner producer / Cycle entry Slice)."""
    wid = str(workflow_id)
    blocks: set[str] = set()
    actions: set[str] = set()
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        blocks.add(str(entry.get("block") or entry.get("name") or ""))
        action = str(entry.get("action") or "")
        if not action:
            action = str(context_preflight.classify_block(
                str(entry.get("name") or entry.get("block") or ""))
                .get("action") or "")
        if action:
            actions.add(action)
    if not blocks or not actions:
        return []
    waiting = _waiting_human_ids(conn, wid)
    targets: list[str] = []
    planning_split = bool(
        blocks & {"split_plan", "cycle_spec"}
        or actions & {"rebuild_split_plan"})
    materials = bool(
        blocks & {"entry_materials", "working_set"}
        or actions & {"rebuild_entry_materials", "rebuild_working_set"})
    if planning_split:
        for sid in _split_planner_targets(conn, wid, consuming_row, waiting):
            if sid not in targets:
                targets.append(sid)
    if materials:
        entry_targets = _cycle_entry_targets(conn, wid, consuming_row, waiting)
        for sid in entry_targets:
            if sid not in targets:
                targets.append(sid)
        if not entry_targets and "entry_materials" in blocks:
            # Entry Slice itself is the consumer (or absent): fall back to the
            # Split Planner producer that publishes the cycle materials.
            for sid in _split_planner_targets(conn, wid, consuming_row, waiting):
                if sid not in targets:
                    targets.append(sid)
    return targets


# ---- mechanical rebuilds ---------------------------------------------------


def _approved_step_spec(conn: sqlite3.Connection, workflow_id: str,
                        slice_row: dict) -> dict:
    """Find the approved definition step / loop body logical step spec."""
    definition = _definition(conn, workflow_id)
    steps = definition.get("steps") or definition.get("children") or []
    slice_id = str(slice_row.get("slice_id") or "")
    logical_id = str(slice_row.get("logical_step_id") or "")
    if str(slice_row.get("slice_kind") or "") == "loop_slice":
        loop_item_id = str(slice_row.get("loop_item_id") or "")
        for step in steps if isinstance(steps, list) else []:
            if not isinstance(step, dict):
                continue
            loop = step.get("loop")
            if not isinstance(loop, dict):
                continue
            step_id = str(step.get("id") or step.get("step_id") or "")
            loop_key = str(loop.get("loop_key") or "")
            if loop_item_id not in (
                    _hid("loop_", workflow_id, step_id), step_id, loop_key):
                continue
            for spec in loop.get("body") or []:
                if not isinstance(spec, dict):
                    continue
                lid = str(spec.get("logical_step_id")
                          or spec.get("id") or "")
                if lid and lid == logical_id:
                    return spec
        return {}
    for step in steps if isinstance(steps, list) else []:
        if not isinstance(step, dict):
            continue
        step_id = str(step.get("id") or step.get("step_id") or "")
        if step_id and step_id in (slice_id, logical_id or slice_id):
            return step
    return {}


def _sync_loop_depends(conn: sqlite3.Connection, slice_row: dict,
                       logical_deps: list[str]) -> list[str]:
    cycle_id = str(slice_row.get("cycle_id") or "")
    if not cycle_id:
        return [str(dep) for dep in logical_deps if dep]
    out: list[str] = []
    for dep in logical_deps:
        dep = str(dep or "").strip()
        if not dep:
            continue
        row = conn.execute(
            "SELECT slice_id FROM workflow_slices WHERE cycle_id=? AND "
            "(logical_step_id=? OR slice_id=?) ORDER BY slice_index LIMIT 1",
            (cycle_id, dep, dep)).fetchone()
        if row is not None:
            sid = str(row["slice_id"] or "")
            if sid and sid not in out:
                out.append(sid)
    return out


def _resolve_step_deps(conn: sqlite3.Connection, wid: str,
                       deps: list) -> list[str]:
    out: list[str] = []
    for dep in deps or []:
        dep = str(dep or "").strip()
        if not dep:
            continue
        rows = _slices_for_step(conn, wid, dep)
        for row in rows:
            sid = str(row.get("slice_id") or "")
            if sid and sid not in out:
                out.append(sid)
        if not rows and dep not in out:
            out.append(dep)
    return out


def repair_derived_projection(
        conn: sqlite3.Connection, workflow_id: str, slice_row: dict, *,
        now: str | None = None) -> dict:
    """#507: idempotently re-sync derived-block projection fields.

    Derived blocks (acceptance_rules / prior_findings / dependency_outputs /
    logical_step_contract / slice_contract) are rendered from canonical rows.
    When those rows lost their projection (empty acceptance/entry/depends),
    restore them from the approved definition / step projection without
    touching the stored approved definition and without running any Slice.
    """
    stamp = now or now_iso()
    wid = str(workflow_id)
    slice_id = str(slice_row.get("slice_id") or slice_row.get("step_id") or "")
    fresh = _slice_row(conn, wid, slice_id)
    if fresh is None:
        return {"repaired": False, "changed": False, "reason": "slice_missing",
                "fields": []}
    spec = _approved_step_spec(conn, wid, fresh)
    try:
        step_row = conn.execute(
            "SELECT * FROM workflow_steps WHERE workflow_id=? AND step_id=? "
            "LIMIT 1", (wid, slice_id)).fetchone()
        step_row = dict(step_row) if step_row is not None else {}
    except sqlite3.OperationalError:
        step_row = {}
    fields: dict[str, Any] = {}
    if not str(fresh.get("instructions") or "").strip():
        desired = str(spec.get("instructions")
                      or step_row.get("instructions") or "").strip()
        if desired:
            fields["instructions"] = desired
    if not str(fresh.get("title") or "").strip():
        desired_title = str(spec.get("title")
                            or step_row.get("title") or "").strip()
        if desired_title:
            fields["title"] = desired_title
    if not jloads(fresh.get("acceptance_json"), []):
        acceptance = spec.get("acceptance")
        if acceptance is None:
            acceptance = jloads(step_row.get("acceptance_json"), [])
        if isinstance(acceptance, list) and acceptance:
            fields["acceptance_json"] = jdumps(acceptance)
    if not jloads(fresh.get("entry_json"), []):
        entry = spec.get("entry")
        if entry is None:
            entry = jloads(step_row.get("entry_json"), [])
        if isinstance(entry, list) and entry:
            fields["entry_json"] = jdumps(entry)
    if not jloads(fresh.get("depends_on_json"), []):
        deps: list[str]
        if str(fresh.get("slice_kind") or "") == "loop_slice":
            logical_deps = spec.get("depends_on") or []
            deps = _sync_loop_depends(conn, fresh, list(logical_deps))
            if not deps:
                # Entry loop Slice also depends on the loop header's external
                # definition dependencies (e.g. the Split Planner step).
                definition = _definition(conn, wid)
                steps = definition.get("steps") or definition.get(
                    "children") or []
                for step in steps if isinstance(steps, list) else []:
                    if not isinstance(step, dict):
                        continue
                    loop = step.get("loop")
                    if not isinstance(loop, dict):
                        continue
                    step_id = str(step.get("id") or step.get("step_id") or "")
                    if fresh.get("loop_item_id") not in (
                            _hid("loop_", wid, step_id), step_id,
                            str(loop.get("loop_key") or "")):
                        continue
                    if int(fresh.get("is_entry_slice") or 0):
                        deps = _resolve_step_deps(
                            conn, wid, list(step.get("depends_on") or []))
                    break
        else:
            deps = spec.get("depends_on")
            if deps is None:
                deps = jloads(step_row.get("depends_on_json"), [])
            deps = _resolve_step_deps(conn, wid, list(deps or []))
        if deps:
            fields["depends_on_json"] = jdumps(deps)
    changed = False
    if fields:
        workflow_state.update_step_fields(
            conn, wid, slice_id, fields, now=stamp, touch_updated_at=False)
        changed = True
    cycle_id = str(fresh.get("cycle_id") or "")
    if cycle_id:
        cycle = _cycle_row(conn, cycle_id)
        if cycle is not None and (
                not jloads(cycle.get("acceptance_json"), [])
                or not jloads(cycle.get("entry_json"), [])):
            result = cycle_split_plan.repair_cycle_split_plan(
                conn, wid, cycle_id, now=stamp)
            changed = bool(changed or result.get("changed"))
    return {"repaired": True, "changed": changed,
            "reason": "rebuilt" if changed else "already_present",
            "fields": sorted(fields)}


def repair_context(conn: sqlite3.Connection, workflow_id: str,
                   slice_row: dict, entries: list[dict], *,
                   now: str | None = None) -> dict:
    """Apply all mechanical rebuild actions for the missing context entries."""
    stamp = now or now_iso()
    wid = str(workflow_id)
    slice_id = str(slice_row.get("slice_id") or slice_row.get("step_id") or "")
    cycle_id = str(slice_row.get("cycle_id") or "")
    applied: list[dict] = []
    rebuilt_blocks: list[str] = []
    errors: list[str] = []
    changed = False
    seen: set[tuple[str, str]] = set()
    for entry in compact_entries(entries):
        block = entry["block"]
        action = entry["action"]
        key = (block, action)
        if key in seen:
            continue
        seen.add(key)
        result: dict[str, Any]
        try:
            if action == "rebuild_split_plan" or block in (
                    "split_plan", "cycle_spec"):
                if cycle_id:
                    result = cycle_split_plan.repair_cycle_split_plan(
                        conn, wid, cycle_id, now=stamp)
                else:
                    result = {"repaired": False, "changed": False,
                              "reason": "cycle_missing"}
            elif action == "rebuild_entry_materials" or block == (
                    "entry_materials"):
                if cycle_id:
                    result = cycle_split_plan.repair_cycle_materials(
                        conn, wid, cycle_id, now=stamp)
                else:
                    result = {"repaired": False, "changed": False,
                              "reason": "cycle_missing"}
            elif action == "rebuild_working_set" or block == "working_set":
                result = working_set.repair_working_set_for_slice(
                    conn, slice_id, now=stamp)
            else:
                fresh = _slice_row(conn, wid, slice_id) or slice_row
                result = repair_derived_projection(
                    conn, wid, fresh, now=stamp)
        except Exception as exc:  # noqa: BLE001 — keep other repairs running
            result = {"repaired": False, "changed": False,
                      "reason": "error", "error": str(exc)[:300]}
            errors.append(f"{block}:{exc}"[:300])
        outcome = ("repaired" if result.get("changed")
                   else "already_present" if result.get("repaired")
                   else "unrepaired")
        applied.append({
            "block": block,
            "action": action,
            "outcome": outcome,
            "repaired": bool(result.get("repaired")),
            "changed": bool(result.get("changed")),
            "reason": str(result.get("reason") or ""),
            "details": {
                key: value for key, value in result.items()
                if key not in ("repaired", "changed", "reason")},
        })
        if result.get("repaired") or result.get("changed"):
            if block not in rebuilt_blocks:
                rebuilt_blocks.append(block)
        if result.get("changed"):
            changed = True
    return {
        "applied": applied,
        "rebuilt_blocks": rebuilt_blocks,
        "changed": changed,
        "errors": errors,
    }


__all__ = [
    "compact_entries",
    "context_block_entries",
    "repair_context",
    "repair_derived_projection",
    "rerun_targets",
]
