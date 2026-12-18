"""Read-only execution invariant audit (#468).

This module inspects the canonical execution state (``workflow_slices`` with a
legacy ``workflow_steps`` fallback, ``runs``, ``human_todos`` and the WaitFacts
owned by :mod:`services.human_wait`) and reports violating objects and reasons.
It never writes or commits; every query is a SELECT.

Invariants
----------
``slice_concurrent_attempts``
    A Slice has at most one active Attempt (a non-terminal work run). Reply
    runs and terminal runs do not count.
``failed_closure_pending``
    A pending Slice has a failed/rejected transitive dependency (including a
    ``cycle_blocked_by`` failure). It cannot make progress without recovery.
``failed_barrier_violation``
    A running/submitted/approved Slice is downstream of a failed dependency.
``dangling_pending``
    A pending Slice remains in a ``done`` or ``terminated`` workflow.
``wait_human_todo_mismatch``
    WaitFacts and HumanTodos disagree: a swept wait predicate has no open
    todo, an open wait todo has no predicate, or a waiting fact has no
    matching open todo.
``failed_loop_aggregated_done``
    A loop header or workflow is aggregated as done while a member Slice is
    failed/rejected.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import deque

from .. import run_status
from ..status_vocab import STEP_DONE_STATUSES
from ..util import jloads, now_iso

INVARIANTS: tuple[str, ...] = (
    "slice_concurrent_attempts",
    "failed_closure_pending",
    "failed_barrier_violation",
    "dangling_pending",
    "wait_human_todo_mismatch",
    "failed_loop_aggregated_done",
    "slice_projection_drift",
)

FAILED_STATUSES = frozenset({"failed", "rejected"})
_TERMINAL_WORKFLOW_STATUSES = frozenset({"done", "terminated"})
_MISMATCH_TERMINAL_TASK_STATUSES = frozenset({"done", "closed"})

# Swept wait-related HumanTodo sources. The HumanTodo catalogue owns the
# predicates; the audit compares its derived drafts with persisted open rows.
_WAIT_SWEPT_SOURCES: tuple[str, ...] = (
    "slice_decision",
    "decision",
    "acceptance",
    "gate",
    "finding_board",
    "board_draft",
    "clarification",
    "mention_reply",
)
_WAIT_PRODUCER_SOURCES: tuple[str, ...] = ("rework_escalation",)
_WAIT_SOURCES = frozenset(_WAIT_SWEPT_SOURCES + _WAIT_PRODUCER_SOURCES)

# WaitFact signal id -> expected HumanTodo sources. A suspended fact is a
# generic container that must be explained by one of the concrete waits.
_SIGNAL_SOURCES: dict[str, frozenset[str]] = {
    "acceptance": frozenset({"acceptance"}),
    "decision_packet": frozenset({"decision"}),
    "gate": frozenset({"gate"}),
    "suspended": frozenset({
        "decision", "acceptance", "gate", "slice_decision", "mention_reply",
        "rework_escalation"}),
    "slice_decision": frozenset({"slice_decision"}),
    "legacy_mention": frozenset({"mention_reply"}),
    "findings": frozenset({"finding_board"}),
    "rework_escalation": frozenset({"rework_escalation"}),
    "clarification": frozenset({"clarification"}),
    "plan_draft": frozenset({"board_draft"}),
    "task_review": frozenset({"task_review"}),
    "delegation": frozenset({"delegation"}),
}

_ACTIVE_ATTEMPT_STATUSES = frozenset(run_status.ACTIVE_RUN_STATUSES)


def _hid(prefix: str, *parts: object) -> str:
    raw = "|".join(str(part or "") for part in parts)
    return prefix + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _json_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return []
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item).strip()]


def _chunks(values: list[str], size: int = 400):
    for start in range(0, len(values), size):
        yield values[start:start + size]


def _violation(invariant: str, *, object_type: str, object_id: str,
               reason: str, workflow_id: str | None = None,
               task_id: str | None = None, evidence: dict | None = None) -> dict:
    return {
        "invariant": invariant,
        "object_type": object_type,
        "object_id": str(object_id),
        "reason": reason,
        "workflow_id": workflow_id,
        "task_id": task_id,
        "evidence": dict(evidence or {}),
    }


# ---------------------------------------------------------------------------
# Loading canonical units (Slices with a step-table fallback)
# ---------------------------------------------------------------------------


def _workflow_rows(conn: sqlite3.Connection, *, workflow_id: str | None,
                   task_id: str | None) -> list[dict]:
    sql = "SELECT id, task_id, status FROM workflows WHERE 1=1"
    params: list = []
    if workflow_id:
        sql += " AND id=?"
        params.append(workflow_id)
    if task_id:
        sql += " AND task_id=?"
        params.append(task_id)
    sql += " ORDER BY id"
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def _slice_row_to_unit(row: sqlite3.Row | dict, task_id: str | None) -> dict:
    data = dict(row)
    return {
        "workflow_id": str(data["workflow_id"]),
        "task_id": task_id,
        "slice_id": str(data["slice_id"]),
        "step_id": str(data.get("step_id") or data["slice_id"]),
        "status": str(data.get("status") or "pending"),
        "depends_on": _json_list(data.get("depends_on_json")),
        "cycle_id": data.get("cycle_id"),
        "cycle_key": data.get("cycle_key"),
        "loop_item_id": data.get("loop_item_id"),
        "logical_step_id": data.get("logical_step_id"),
        "slice_kind": str(data.get("slice_kind") or "flat"),
        "cycle_blocked_by": _json_list(data.get("cycle_blocked_by_json")),
        "run_id": data.get("run_id"),
        "title": data.get("title") or "",
        "source": "slice",
    }


def _step_row_to_unit(row: sqlite3.Row | dict, task_id: str | None) -> dict:
    data = dict(row)
    raw_kind = str(data.get("slice_kind") or "plain")
    loop_ref = str(data.get("loop_id") or data.get("loop_header_id") or "").strip()
    cycle_key = str(data.get("cycle_key") or data.get("slice_key") or "").strip()
    cycle_id = (_hid("cyc_", data["workflow_id"], loop_ref, cycle_key)
                if loop_ref and cycle_key else None)
    cycle_spec = jloads(data.get("cycle_spec_json"), {}) or {}
    blocked_by = []
    if isinstance(cycle_spec, dict):
        for key in _json_list(cycle_spec.get("blocked_by")):
            blocked_by.append(
                _hid("cyc_", data["workflow_id"], loop_ref, key))
    return {
        "workflow_id": str(data["workflow_id"]),
        "task_id": task_id,
        "slice_id": str(data["step_id"]),
        "step_id": str(data["step_id"]),
        "status": str(data.get("status") or "pending"),
        "depends_on": _json_list(data.get("depends_on_json")),
        "cycle_id": cycle_id,
        "cycle_key": cycle_key or None,
        "loop_item_id": loop_ref or None,
        "logical_step_id": data.get("body_step_id"),
        "slice_kind": "loop_slice" if raw_kind == "loop_body" else raw_kind,
        "cycle_blocked_by": blocked_by,
        "run_id": data.get("run_id"),
        "title": data.get("title") or "",
        "source": "step",
    }


def _load_units(conn: sqlite3.Connection,
                workflows: list[dict]) -> tuple[dict[str, list[dict]],
                                                dict[str, dict]]:
    """Load Slice units per workflow; fall back to steps when no Slices exist."""
    tasks_by_wf = {str(wf["id"]): wf.get("task_id") for wf in workflows}
    wids = [str(wf["id"]) for wf in workflows]
    if not wids:
        return {}, {}

    slices_by_wf: dict[str, list[dict]] = {wid: [] for wid in wids}
    for chunk in _chunks(wids):
        marks = ",".join("?" for _ in chunk)
        for row in conn.execute(
                f"SELECT workflow_id, slice_id, step_id, logical_step_id, "
                f"cycle_id, cycle_key, loop_item_id, slice_kind, status, "
                f"depends_on_json, cycle_blocked_by_json, run_id, title "
                f"FROM workflow_slices WHERE workflow_id IN ({marks}) "
                f"ORDER BY workflow_id, slice_id", chunk).fetchall():
            wid = str(row["workflow_id"])
            slices_by_wf.setdefault(wid, []).append(
                _slice_row_to_unit(row, tasks_by_wf.get(wid)))

    # Legacy / seed databases carry steps but no expanded Slice rows. Their
    # workflow_slices table is empty, so only synthesize units for workflows
    # that have no Slice row at all.
    empty_wids = [wid for wid in wids if not slices_by_wf.get(wid)]
    for chunk in _chunks(empty_wids):
        marks = ",".join("?" for _ in chunk)
        for row in conn.execute(
                f"SELECT workflow_id, step_id, title, body_step_id, cycle_key, "
                f"slice_key, loop_id, loop_header_id, slice_kind, status, "
                f"depends_on_json, cycle_spec_json, run_id "
                f"FROM workflow_steps WHERE workflow_id IN ({marks}) "
                f"AND COALESCE(slice_kind,'plain') <> 'loop_header' "
                f"ORDER BY workflow_id, rowid", chunk).fetchall():
            wid = str(row["workflow_id"])
            slices_by_wf.setdefault(wid, []).append(
                _step_row_to_unit(row, tasks_by_wf.get(wid)))

    units_by_wf = {wid: slices_by_wf.get(wid, []) for wid in wids}
    units_by_id: dict[tuple[str, str], dict] = {}
    for wid, units in units_by_wf.items():
        for unit in units:
            units_by_id[(wid, unit["slice_id"])] = unit
    return units_by_wf, units_by_id


# ---------------------------------------------------------------------------
# Invariant: one active Attempt per Slice
# ---------------------------------------------------------------------------


def _load_active_work_runs(conn: sqlite3.Connection,
                           wids: list[str] | None) -> tuple[dict, dict]:
    """Return (runs_by_slice, runs_by_id) for active work runs."""
    active_marks = ",".join("?" for _ in sorted(_ACTIVE_ATTEMPT_STATUSES))
    sql = (
        "SELECT id, workflow_id, step_id, status, run_kind, role_slug, "
        "task_id, cycle_key FROM runs "
        f"WHERE status IN ({active_marks}) AND COALESCE(run_kind,'') <> 'reply' "
        "AND workflow_id IS NOT NULL AND step_id IS NOT NULL"
    )
    params: list = sorted(_ACTIVE_ATTEMPT_STATUSES)
    if wids is not None:
        sql += " ORDER BY id"
        rows = []
        for chunk in _chunks(wids):
            marks = ",".join("?" for _ in chunk)
            rows.extend(conn.execute(
                sql[:-len(" ORDER BY id")] + f" AND workflow_id IN ({marks}) "
                "ORDER BY id", [*params, *chunk]).fetchall())
    else:
        sql += " ORDER BY id"
        rows = conn.execute(sql, params).fetchall()
    by_slice: dict[tuple[str, str], list[dict]] = {}
    by_id: dict[str, dict] = {}
    for row in rows:
        data = dict(row)
        by_id[str(data["id"])] = data
        key = (str(data["workflow_id"]), str(data["step_id"]))
        by_slice.setdefault(key, []).append(data)
    return by_slice, by_id


def _audit_concurrent_attempts(units: list[dict],
                               runs_by_slice: dict,
                               runs_by_id: dict,
                               violations: list[dict]) -> None:
    for unit in units:
        wid = unit["workflow_id"]
        sid = unit["slice_id"]
        attempts: dict[str, dict] = {}
        for run in runs_by_slice.get((wid, sid), []):
            attempts[str(run["id"])] = run
        linked = unit.get("run_id")
        if linked and str(linked) in runs_by_id:
            attempts.setdefault(str(linked), runs_by_id[str(linked)])
        if len(attempts) <= 1:
            continue
        ordered = [attempts[key] for key in sorted(attempts)]
        violations.append(_violation(
            "slice_concurrent_attempts",
            object_type="slice",
            object_id=sid,
            workflow_id=wid,
            task_id=unit.get("task_id"),
            reason=f"concurrent_active_attempts:{len(ordered)}",
            evidence={
                "slice_id": sid,
                "attempt_ids": sorted(attempts),
                "statuses": {
                    str(run["id"]): str(run["status"]) for run in ordered},
            }))


# ---------------------------------------------------------------------------
# Invariants: failed closure / barrier / dangling pending
# ---------------------------------------------------------------------------


def _dependency_edges(units: list[dict]) -> dict[str, list[str]]:
    by_id = {unit["slice_id"]: unit for unit in units}
    cycle_members: dict[str, list[str]] = {}
    for unit in units:
        cid = unit.get("cycle_id")
        if cid:
            cycle_members.setdefault(str(cid), []).append(unit["slice_id"])
    edges: dict[str, list[str]] = {}
    for unit in units:
        deps: list[str] = []
        for dep in unit.get("depends_on") or []:
            if dep in by_id and dep != unit["slice_id"] and dep not in deps:
                deps.append(dep)
        for cid in unit.get("cycle_blocked_by") or []:
            for member in cycle_members.get(str(cid), []):
                if member != unit["slice_id"] and member not in deps:
                    deps.append(member)
        edges[unit["slice_id"]] = deps
    return edges


def _failed_ancestors(start: str, units: dict[str, dict],
                      edges: dict[str, list[str]]) -> dict[str, list[str]]:
    """Map failed dependency id -> shortest dependency path (including start)."""
    queue: deque[tuple[str, list[str]]] = deque([(start, [start])])
    visited = {start}
    found: dict[str, list[str]] = {}
    while queue:
        node, path = queue.popleft()
        for dep in edges.get(node, []):
            if dep in visited:
                continue
            visited.add(dep)
            next_path = path + [dep]
            unit = units.get(dep)
            if unit is not None and unit["status"] in FAILED_STATUSES:
                found.setdefault(dep, next_path)
            queue.append((dep, next_path))
    return found


def _audit_failed_closure(workflows: list[dict],
                          units_by_wf: dict[str, list[dict]],
                          violations: list[dict]) -> None:
    wf_status = {str(wf["id"]): str(wf.get("status") or "") for wf in workflows}
    for wid, units in units_by_wf.items():
        by_id = {unit["slice_id"]: unit for unit in units}
        edges = _dependency_edges(units)
        for unit in units:
            sid = unit["slice_id"]
            if unit["status"] != "pending":
                continue
            failed = _failed_ancestors(sid, by_id, edges)
            if failed:
                failed_ids = sorted(failed)
                primary = failed_ids[0]
                violations.append(_violation(
                    "failed_closure_pending",
                    object_type="slice",
                    object_id=sid,
                    workflow_id=wid,
                    task_id=unit.get("task_id"),
                    reason=f"failed_dependency:{primary}",
                    evidence={
                        "failed_dependencies": failed_ids,
                        "dependency_path": failed[primary],
                    }))
            if wf_status.get(wid) in _TERMINAL_WORKFLOW_STATUSES:
                violations.append(_violation(
                    "dangling_pending",
                    object_type="slice",
                    object_id=sid,
                    workflow_id=wid,
                    task_id=unit.get("task_id"),
                    reason=f"workflow_{wf_status.get(wid)}",
                    evidence={"workflow_status": wf_status.get(wid)}))
        for unit in units:
            if unit["status"] not in ("running", "submitted", "approved"):
                continue
            failed = _failed_ancestors(
                unit["slice_id"], by_id, edges)
            if not failed:
                continue
            failed_ids = sorted(failed)
            primary = failed_ids[0]
            violations.append(_violation(
                "failed_barrier_violation",
                object_type="slice",
                object_id=unit["slice_id"],
                workflow_id=wid,
                task_id=unit.get("task_id"),
                reason=f"dispatched_despite_failed_dependency:{primary}",
                evidence={
                    "slice_id": unit["slice_id"],
                    "slice_status": unit["status"],
                    "failed_dependencies": failed_ids,
                    "dependency_path": failed[primary],
                }))


# ---------------------------------------------------------------------------
# Invariant: a failed member never aggregates to done
# ---------------------------------------------------------------------------


def _loop_headers(conn: sqlite3.Connection,
                  workflows: list[dict]) -> tuple[dict[str, list[dict]],
                                                  dict[tuple[str, str], str]]:
    wids = [str(wf["id"]) for wf in workflows]
    headers: dict[str, list[dict]] = {wid: [] for wid in wids}
    node_loops: dict[tuple[str, str], str] = {}
    if not wids:
        return headers, node_loops
    for chunk in _chunks(wids):
        marks = ",".join("?" for _ in chunk)
        for row in conn.execute(
                f"SELECT workflow_id, step_id, status, loop_id, "
                f"loop_header_id, title FROM workflow_steps "
                f"WHERE workflow_id IN ({marks}) AND slice_kind='loop_header' "
                f"ORDER BY workflow_id, rowid", chunk).fetchall():
            headers.setdefault(str(row["workflow_id"]), []).append(dict(row))
        try:
            for row in conn.execute(
                    f"SELECT workflow_id, loop_item_id, step_id "
                    f"FROM workflow_nodes WHERE workflow_id IN ({marks}) "
                    f"AND node_kind='loop_step' ORDER BY workflow_id, rowid",
                    chunk).fetchall():
                if row["loop_item_id"] and row["step_id"]:
                    node_loops[(str(row["workflow_id"]),
                                str(row["loop_item_id"]))] = str(row["step_id"])
        except sqlite3.Error:
            pass
    return headers, node_loops


def _audit_failed_loop_aggregation(conn: sqlite3.Connection,
                                   workflows: list[dict],
                                   units_by_wf: dict[str, list[dict]],
                                   violations: list[dict]) -> None:
    headers, node_loops = _loop_headers(conn, workflows)
    for wf in workflows:
        wid = str(wf["id"])
        task_id = wf.get("task_id")
        units = units_by_wf.get(wid, [])
        if str(wf.get("status") or "") == "done":
            failed = sorted(
                unit["slice_id"] for unit in units
                if unit["status"] in FAILED_STATUSES)
            if failed:
                violations.append(_violation(
                    "failed_loop_aggregated_done",
                    object_type="workflow",
                    object_id=wid,
                    workflow_id=wid,
                    task_id=task_id,
                    reason=f"workflow_done_with_failed_slice:{failed[0]}",
                    evidence={
                        "workflow_status": "done",
                        "failed_slices": failed,
                    }))
        for header in headers.get(wid, []):
            header_id = str(header["step_id"])
            if str(header.get("status") or "") not in STEP_DONE_STATUSES:
                continue
            loop_keys = {
                str(header.get("loop_id") or ""),
                str(header.get("loop_header_id") or ""),
                header_id,
                _hid("loop_", wid, str(header.get("loop_id") or header_id)),
                _hid("loop_", wid, header_id),
            }
            for (node_wid, loop_item_id), step_id in node_loops.items():
                if node_wid == wid and step_id == header_id:
                    loop_keys.add(loop_item_id)
            loop_keys.discard("")
            members = [
                unit for unit in units
                if str(unit.get("loop_item_id") or "") in loop_keys
            ]
            failed_members = sorted(
                unit["slice_id"] for unit in members
                if unit["status"] in FAILED_STATUSES)
            if not failed_members:
                continue
            violations.append(_violation(
                "failed_loop_aggregated_done",
                object_type="loop",
                object_id=header_id,
                workflow_id=wid,
                task_id=task_id,
                reason=(
                    f"loop_header_{header.get('status')}_with_failed_member:"
                    f"{failed_members[0]}"),
                evidence={
                    "header_status": str(header.get("status")),
                    "failed_members": failed_members,
                    "member_statuses": {
                        unit["slice_id"]: unit["status"] for unit in members},
                }))


# ---------------------------------------------------------------------------
# Invariant: WaitFacts and HumanTodos agree
# ---------------------------------------------------------------------------


def _context_dict(value: object) -> dict:
    parsed = jloads(value, {}) if isinstance(value, str) else value
    return parsed if isinstance(parsed, dict) else {}


def _draft_workflow_id(draft) -> tuple[str | None, str | None]:
    context = draft.context if isinstance(draft.context, dict) else {}
    workflow_id = context.get("workflow_id")
    task_id = draft.task_id or context.get("task_id")
    return (str(workflow_id) if workflow_id else None,
            str(task_id) if task_id else None)


def _resolve_todo_scope(conn: sqlite3.Connection, todo: dict,
                        caches: dict) -> dict:
    context = _context_dict(todo.get("context"))
    task_id = todo.get("task_id") or context.get("task_id")
    workflow_id = context.get("workflow_id")
    object_type = str(todo.get("object_type") or "")
    object_id = str(todo.get("object_id") or "")
    step_id = context.get("step_id")
    slice_id = context.get("slice_id")
    if not workflow_id and object_type == "workflow_step" and ":" in object_id:
        workflow_id = object_id.split(":", 1)[0]
    if not workflow_id and object_type == "decision_request":
        cache = caches.setdefault("decision_requests", {})
        if object_id not in cache:
            row = conn.execute(
                "SELECT workflow_id, task_id, slice_id FROM decision_requests "
                "WHERE id=?", (object_id,)).fetchone()
            cache[object_id] = dict(row) if row is not None else {}
        row = cache[object_id]
        workflow_id = workflow_id or row.get("workflow_id")
        task_id = task_id or row.get("task_id")
        slice_id = slice_id or row.get("slice_id")
    if not workflow_id and object_type == "mention":
        cache = caches.setdefault("activities", {})
        if object_id not in cache:
            row = conn.execute(
                "SELECT workflow_id, task_id, step_id FROM activities "
                "WHERE id=?", (object_id,)).fetchone()
            cache[object_id] = dict(row) if row is not None else {}
        row = cache[object_id]
        workflow_id = workflow_id or row.get("workflow_id")
        task_id = task_id or row.get("task_id")
        step_id = step_id or row.get("step_id")
    if object_type == "finding_board" and not task_id:
        task_id = object_id
    if object_type == "task" and not task_id:
        task_id = object_id
    return {
        **todo,
        "context_dict": context,
        "resolved_workflow_id": str(workflow_id) if workflow_id else None,
        "resolved_task_id": str(task_id) if task_id else None,
        "subject_step_id": str(step_id) if step_id else None,
        "subject_slice_id": str(slice_id) if slice_id else None,
    }


def _rework_escalation_active(conn: sqlite3.Connection, todo: dict) -> bool:
    object_type = todo["object_type"]
    object_id = todo["object_id"]
    if object_type == "workflow_step":
        wid, _, sid = object_id.partition(":")
        row = conn.execute(
            "SELECT status, failure_reason FROM workflow_steps "
            "WHERE workflow_id=? AND step_id=?", (wid, sid)).fetchone()
        return (row is not None and row["status"] == "failed"
                and row["failure_reason"] == "rework_escalated")
    if object_type == "task":
        row = conn.execute(
            "SELECT review_escalated_at FROM tasks WHERE id=?",
            (object_id,)).fetchone()
        return row is not None and bool(row["review_escalated_at"])
    return True


def _todo_matches_wait(todo: dict, *, sources: frozenset[str],
                       workflow_id: str, task_id: str | None,
                       step_id: str | None) -> bool:
    if str(todo.get("source") or "") not in sources:
        return False
    todo_wid = todo.get("resolved_workflow_id")
    todo_tid = todo.get("resolved_task_id")
    if todo_wid is not None:
        if todo_wid != workflow_id:
            return False
    elif todo_tid is None or task_id is None or todo_tid != task_id:
        return False
    if not step_id:
        return True
    source = str(todo.get("source") or "")
    if source in ("decision", "acceptance", "gate", "rework_escalation"):
        subject = todo.get("subject_step_id")
        return subject is None or subject == step_id
    if source == "slice_decision":
        subject = todo.get("subject_slice_id") or todo.get("subject_step_id")
        return subject is None or subject == step_id
    return True


def _audit_wait_todo_mismatch(conn: sqlite3.Connection,
                              workflows: list[dict],
                              *, workflow_id: str | None,
                              task_id: str | None,
                              violations: list[dict],
                              audited: dict) -> None:
    from . import human_todo_sources, wait_catalog

    has_filter = bool(workflow_id or task_id)
    scope_wids = {str(wf["id"]) for wf in workflows}
    scope_tids = {str(wf["task_id"]) for wf in workflows if wf.get("task_id")}
    if task_id:
        scope_tids.add(str(task_id))
    caches: dict = {}

    # 1) Derive the authoritative swept wait predicates.
    derived: dict[tuple[str, str, str], dict] = {}
    for source_id in _WAIT_SWEPT_SOURCES:
        definition = human_todo_sources.get(source_id)
        if definition is None or definition.derive is None:
            continue
        try:
            drafts = list(definition.derive(conn))
        except sqlite3.Error:
            continue
        for draft in drafts:
            meta_wid, meta_tid = _draft_workflow_id(draft)
            if has_filter and not (
                    (meta_wid and meta_wid in scope_wids)
                    or (meta_tid and meta_tid in scope_tids)):
                continue
            object_type = str(draft.shape.object_type)
            object_id = str(draft.object_id)
            action = str(draft.shape.action)
            derived[(object_type, object_id, action)] = {
                "source": source_id,
                "kind": str(draft.shape.kind),
                "workflow_id": meta_wid,
                "task_id": meta_tid,
                "object_type": object_type,
                "object_id": object_id,
                "action": action,
            }

    # 2) Load persisted open wait-related todos and resolve their scope.
    open_todos: list[dict] = []
    for row in conn.execute(
            "SELECT id, object_type, object_id, action, kind, source, "
            "task_id, context, title, blocking FROM human_todos "
            "WHERE state='open' ORDER BY id").fetchall():
        todo = dict(row)
        if str(todo.get("source") or "") not in _WAIT_SOURCES:
            continue
        resolved = _resolve_todo_scope(conn, todo, caches)
        if has_filter and not (
                (resolved["resolved_workflow_id"] in scope_wids)
                or (resolved["resolved_task_id"] in scope_tids)):
            continue
        open_todos.append(resolved)
    audited["open_human_todos"] = len(open_todos)
    open_by_key = {
        (todo["object_type"], str(todo["object_id"]), todo["action"]): todo
        for todo in open_todos
    }

    # 3) Swept predicate without a materialized open todo.
    for key, meta in derived.items():
        if key in open_by_key:
            continue
        violations.append(_violation(
            "wait_human_todo_mismatch",
            object_type=meta["object_type"],
            object_id=meta["object_id"],
            workflow_id=meta["workflow_id"],
            task_id=meta["task_id"],
            reason=(
                f"missing_human_todo:{meta['source']}:{meta['action']}"),
            evidence={
                "source": meta["source"],
                "kind": meta["kind"],
                "expected_key": (
                    f"{meta['object_type']}::{meta['object_id']}::"
                    f"{meta['action']}"),
            }))

    # 4) Open wait todo whose predicate no longer holds.
    for todo in open_todos:
        source = str(todo.get("source") or "")
        key = (todo["object_type"], str(todo["object_id"]), todo["action"])
        if source in _WAIT_SWEPT_SOURCES:
            if key in derived:
                continue
        elif source == "rework_escalation":
            if _rework_escalation_active(conn, todo):
                continue
        else:
            continue
        violations.append(_violation(
            "wait_human_todo_mismatch",
            object_type=str(todo["object_type"]),
            object_id=str(todo["object_id"]),
            workflow_id=todo.get("resolved_workflow_id"),
            task_id=todo.get("resolved_task_id"),
            reason=f"todo_without_wait_predicate:{source}:{todo['action']}",
            evidence={"todo_id": str(todo["id"]), "source": source}))

    # 4b) Producer-owned Wait Catalog waits (rework escalation) must point at
    # a matching open todo. Swept sources are already covered above through
    # their derived drafts; suspended is a generic container without a card.
    from . import wait_catalog

    for entry in wait_catalog.entries_for_source(conn, "rework_escalation"):
        if not entry.signal:
            continue
        if has_filter and not (
                (entry.workflow_id and entry.workflow_id in scope_wids)
                or (entry.task_id and entry.task_id in scope_tids)):
            continue
        key = (entry.object_type, str(entry.object_id), entry.action)
        if key in open_by_key or key in derived:
            continue
        violations.append(_violation(
            "wait_human_todo_mismatch",
            object_type=entry.object_type,
            object_id=str(entry.object_id),
            workflow_id=entry.workflow_id,
            task_id=entry.task_id,
            reason=(
                f"wait_fact_without_human_todo:{entry.signal}"),
            evidence={
                "source": entry.source,
                "object_id": str(entry.object_id),
                "action": entry.action,
                "expected_key": (
                    f"{entry.object_type}::{entry.object_id}::"
                    f"{entry.action}"),
            }))

    # 5) Waiting facts must point at a matching open HumanTodo.
    task_status: dict[str, str] = {}
    for wf in workflows:
        tid = wf.get("task_id")
        if not tid:
            continue
        tid = str(tid)
        if tid not in task_status:
            row = conn.execute(
                "SELECT status, archived_at FROM tasks WHERE id=?",
                (tid,)).fetchone()
            task_status[tid] = (
                str(row["status"]) if row is not None and not row["archived_at"]
                else "")
        if task_status[tid] not in ("in_progress", "in_review"):
            continue
        wid = str(wf["id"])
        wf_fact = wait_catalog.workflow_wait_fact(conn, wid, task_id=tid)
        step_facts = wait_catalog.step_wait_facts(conn, wid)
        if wf_fact.waiting_for_human:
            audited["wait_facts"] = audited.get("wait_facts", 0) + 1
            sources = _SIGNAL_SOURCES.get(
                str(wf_fact.waiting_reason), frozenset())
            if not any(_todo_matches_wait(
                    todo, sources=sources, workflow_id=wid, task_id=tid,
                    step_id=None) for todo in open_todos):
                violations.append(_violation(
                    "wait_human_todo_mismatch",
                    object_type="workflow",
                    object_id=wid,
                    workflow_id=wid,
                    task_id=tid,
                    reason=(
                        "wait_fact_without_human_todo:"
                        f"{wf_fact.waiting_reason}"),
                    evidence={
                        "waiting_reason": wf_fact.waiting_reason,
                        "waiting_since": wf_fact.waiting_since,
                    }))
        for step_id, fact in sorted(step_facts.items()):
            if not fact.waiting_for_human:
                continue
            audited["wait_facts"] = audited.get("wait_facts", 0) + 1
            sources = _SIGNAL_SOURCES.get(
                str(fact.waiting_reason), frozenset())
            if any(_todo_matches_wait(
                    todo, sources=sources, workflow_id=wid, task_id=tid,
                    step_id=step_id) for todo in open_todos):
                continue
            violations.append(_violation(
                "wait_human_todo_mismatch",
                object_type="workflow_step",
                object_id=step_id,
                workflow_id=wid,
                task_id=tid,
                reason=(
                    f"wait_fact_without_human_todo:{fact.waiting_reason}"),
                evidence={
                    "signal": fact.waiting_reason,
                    "waiting_since": fact.waiting_since,
                    "step_id": step_id,
                }))



# ---------------------------------------------------------------------------
# Invariant: canonical Slice and compatibility step projection agree (#474)
# ---------------------------------------------------------------------------

_PROJECTION_PARITY_FIELDS: tuple[str, ...] = (
    "status", "run_id", "lease_id", "fence_token", "recovery_count",
    "failure_reason", "next_retry_at", "failure_note", "decision_authority",
    "submitted_at", "started_at", "ended_at", "kind", "slice_index",
    "parent_slice_id",
)


def _audit_slice_projection_drift(conn: sqlite3.Connection,
                                  workflows: list[dict],
                                  violations: list[dict]) -> None:
    wids = [str(wf["id"]) for wf in workflows]
    task_by_wf = {str(wf["id"]): wf.get("task_id") for wf in workflows}
    if not wids:
        return
    for chunk in _chunks(wids):
        marks = ",".join("?" for _ in chunk)
        try:
            rows = conn.execute(
                f"SELECT ws.workflow_id, ws.slice_id, "
                f"ws.slice_kind AS canon_slice_kind, "
                f"ws.logical_step_id, ws.cycle_key, "
                + ", ".join(f"ws.{col} AS canal_{col}"
                            for col in _PROJECTION_PARITY_FIELDS)
                + ", " + ", ".join(f"w.{col} AS proj_{col}"
                                   for col in _PROJECTION_PARITY_FIELDS)
                + ", w.body_step_id, w.cycle_key AS step_cycle_key, "
                  "w.slice_kind AS step_slice_kind "
                "FROM workflow_slices ws JOIN workflow_steps w "
                "  ON w.workflow_id=ws.workflow_id AND w.step_id=ws.slice_id "
                f"WHERE ws.workflow_id IN ({marks})",
                chunk).fetchall()
        except sqlite3.OperationalError:
            # Pre-#474 schema without the new canonical columns (read-only DB).
            return
        for row in rows:
            wid = str(row["workflow_id"])
            sid = str(row["slice_id"])
            diffs = [
                col for col in _PROJECTION_PARITY_FIELDS
                if row[f"canal_{col}"] != row[f"proj_{col}"]
            ]
            if str(row["step_slice_kind"] or "") == "loop_body":
                if str(row["logical_step_id"] or "") != str(
                        row["body_step_id"] or ""):
                    diffs.append("logical_step_id")
                if str(row["cycle_key"] or "") != str(
                        row["step_cycle_key"] or ""):
                    diffs.append("cycle_key")
            if not diffs:
                continue
            violations.append(_violation(
                "slice_projection_drift",
                object_type="slice",
                object_id=sid,
                workflow_id=wid,
                task_id=task_by_wf.get(wid),
                reason="projection_drift:" + ",".join(diffs),
                evidence={
                    "slice_id": sid,
                    "fields": diffs,
                    "slice": {col: row[f"canal_{col}"] for col in diffs},
                    "step": {col: row[f"proj_{col}"] for col in diffs},
                }))


# ---------------------------------------------------------------------------
# Public seam
# ---------------------------------------------------------------------------


def audit(conn: sqlite3.Connection, *, now: str | None = None,
          workflow_id: str | None = None,
          task_id: str | None = None) -> dict:
    """Run every read-only invariant check and return a deterministic report.

    ``workflow_id``/``task_id`` narrow the audited object graph (the API/CLI
    expose the same filters). No table is written.
    """
    checked_at = now or now_iso()
    workflows = _workflow_rows(
        conn, workflow_id=workflow_id, task_id=task_id)
    units_by_wf, units_by_id = _load_units(conn, workflows)
    all_units = [unit for units in units_by_wf.values() for unit in units]
    scoped_wids = [str(wf["id"]) for wf in workflows]
    runs_by_slice, runs_by_id = _load_active_work_runs(conn, scoped_wids)
    violations: list[dict] = []
    audited = {
        "workflows": len(workflows),
        "slices": len(all_units),
        "active_attempt_runs": len(runs_by_id),
        "open_human_todos": 0,
        "wait_facts": 0,
    }

    _audit_concurrent_attempts(
        all_units, runs_by_slice, runs_by_id, violations)
    _audit_failed_closure(workflows, units_by_wf, violations)
    _audit_failed_loop_aggregation(
        conn, workflows, units_by_wf, violations)
    _audit_slice_projection_drift(conn, workflows, violations)
    _audit_wait_todo_mismatch(
        conn, workflows, workflow_id=workflow_id, task_id=task_id,
        violations=violations, audited=audited)

    violations.sort(key=lambda item: (
        item["invariant"], item["workflow_id"] or "", item["object_type"],
        item["object_id"], item["reason"]))
    counts = {name: 0 for name in INVARIANTS}
    for item in violations:
        counts[item["invariant"]] = counts.get(item["invariant"], 0) + 1
    return {
        "ok": not violations,
        "checked_at": checked_at,
        "filters": {"workflow_id": workflow_id, "task_id": task_id},
        "counts": counts,
        "total": len(violations),
        "audited": audited,
        "violations": violations,
    }
