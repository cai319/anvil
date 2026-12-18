"""Canonical execution read model for Cycles and Slices (#220).

This is the Execution layer of the three-layer read model (spec §4.12): it
reads ``cycles`` joined with ``workflow_slices`` and exposes canonical
coordinates only. It never synthesizes a Cycle for a flat Slice and never
emits the legacy ``slice_key``/``body_step_id`` fields.

Cycle and loop status are aggregated from Slice statuses, so a Cycle is only
``approved`` when every Slice is done.
"""
from __future__ import annotations

import sqlite3
from collections import defaultdict

from ..util import jloads
from . import rework_observability
from .slice_state import (
    DONE_STATUSES as STEP_DONE, aggregate_status, summary as state_summary,
)

_MAX_PAGE_LIMIT = 1000


def _page(limit: int | None, offset: int) -> tuple[int | None, int]:
    offset = max(0, int(offset))
    if limit is None:
        return None, offset
    return max(1, min(int(limit), _MAX_PAGE_LIMIT)), offset


def _limit_clause(limit: int | None, offset: int) -> tuple[str, list]:
    if limit is None:
        if offset:
            return " LIMIT -1 OFFSET ?", [offset]
        return "", []
    return " LIMIT ? OFFSET ?", [limit, offset]


def _cycle_slice_aggregates(conn: sqlite3.Connection, workflow_id: str) -> dict:
    """Per-Cycle Slice aggregates (status + historical/rework observability)."""
    try:
        rows = conn.execute(
            "SELECT cycle_id, slice_id, status, is_entry_slice, ever_done, "
            "last_cause, rework_round FROM workflow_slices "
            "WHERE workflow_id=? AND cycle_id IS NOT NULL", (workflow_id,))
        has_obs = True
    except sqlite3.OperationalError:
        rows = conn.execute(
            "SELECT cycle_id, slice_id, status, is_entry_slice "
            "FROM workflow_slices WHERE workflow_id=? AND cycle_id IS NOT NULL",
            (workflow_id,))
        has_obs = False
    out: dict[str, dict] = {}
    for row in rows:
        cid = str(row["cycle_id"])
        entry = out.setdefault(cid, {
            "statuses": [], "entry_slice": None, "ever_done_count": 0,
            "rework_in_progress_count": 0, "rework_round": 0,
        })
        status = str(row["status"] or "pending")
        entry["statuses"].append(status)
        if int(row["is_entry_slice"] or 0):
            entry["entry_slice"] = str(row["slice_id"])
        if has_obs:
            if bool(row["ever_done"]) or status in STEP_DONE:
                entry["ever_done_count"] += 1
            if rework_observability.rework_in_progress(
                    status, row["last_cause"]):
                entry["rework_in_progress_count"] += 1
            entry["rework_round"] = max(
                entry["rework_round"], int(row["rework_round"] or 0))
        elif status in STEP_DONE:
            entry["ever_done_count"] += 1
    return out


def _loop_summaries(conn: sqlite3.Connection, workflow_id: str,
                    loop_item_id: str | None = None) -> list[dict]:
    try:
        rows = conn.execute(
            "SELECT loop_item_id, cycle_id, status, ever_done, last_cause, "
            "rework_round FROM workflow_slices "
            "WHERE workflow_id=? AND loop_item_id IS NOT NULL "
            "AND COALESCE(slice_kind,'')!='loop_header'", (workflow_id,))
        has_obs = True
    except sqlite3.OperationalError:
        rows = conn.execute(
            "SELECT loop_item_id, cycle_id, status FROM workflow_slices "
            "WHERE workflow_id=? AND loop_item_id IS NOT NULL "
            "AND COALESCE(slice_kind,'')!='loop_header'", (workflow_id,))
        has_obs = False
    statuses: dict[str, list[str]] = defaultdict(list)
    cycles: dict[str, set[str]] = defaultdict(set)
    ever: dict[str, int] = defaultdict(int)
    rework: dict[str, int] = defaultdict(int)
    rounds: dict[str, int] = defaultdict(int)
    for row in rows:
        lid = str(row["loop_item_id"])
        if loop_item_id is not None and lid != str(loop_item_id):
            continue
        status = str(row["status"] or "pending")
        statuses[lid].append(status)
        if row["cycle_id"] is not None:
            cycles[lid].add(str(row["cycle_id"]))
        if has_obs:
            if bool(row["ever_done"]) or status in STEP_DONE:
                ever[lid] += 1
            if rework_observability.rework_in_progress(
                    status, row["last_cause"]):
                rework[lid] += 1
            rounds[lid] = max(rounds[lid], int(row["rework_round"] or 0))
        elif status in STEP_DONE:
            ever[lid] += 1
    summaries = []
    for lid in sorted(statuses):
        values = statuses[lid]
        summaries.append({
            "loop_item_id": lid,
            "status": aggregate_status(values),
            "slice_count": len(values),
            "done_count": sum(1 for value in values if value in STEP_DONE),
            "ever_done_count": ever[lid],
            "rework_in_progress_count": rework[lid],
            "rework_round": rounds[lid],
            "cycle_count": len(cycles[lid]),
        })
    return summaries


def list_cycles(conn: sqlite3.Connection, workflow_id: str, *,
                loop_item_id: str | None = None,
                cycle_id: str | None = None,
                cycle_key: str | None = None,
                limit: int | None = None,
                offset: int = 0) -> dict:
    """Canonical execution Cycles for a workflow, with aggregated status."""
    clauses = ["workflow_id=?"]
    params: list = [workflow_id]
    if loop_item_id is not None:
        clauses.append("loop_item_id=?")
        params.append(loop_item_id)
    if cycle_id is not None:
        clauses.append("cycle_id=?")
        params.append(cycle_id)
    if cycle_key is not None:
        clauses.append("cycle_key=?")
        params.append(cycle_key)
    where = " WHERE " + " AND ".join(clauses)

    total = conn.execute(
        "SELECT COUNT(*) FROM cycles" + where, params).fetchone()[0]
    limit, offset = _page(limit, offset)
    limit_sql, limit_params = _limit_clause(limit, offset)
    rows = conn.execute(
        "SELECT cycle_id, cycle_key, loop_item_id, title, delivers_json, "
        "acceptance_json, entry_json, blocked_by_json, entry_logical_step_id, "
        "state, split_plan_id FROM cycles" + where
        + " ORDER BY cycle_key, cycle_id" + limit_sql,
        params + limit_params).fetchall()

    aggregates = _cycle_slice_aggregates(conn, workflow_id)
    cycles = []
    for row in rows:
        cid = str(row["cycle_id"])
        agg = aggregates.get(cid) or {}
        values = agg.get("statuses") or []
        rework_in_progress_count = int(
            agg.get("rework_in_progress_count") or 0)
        cycles.append({
            "cycle_id": cid,
            "cycle_key": row["cycle_key"],
            "loop_item_id": row["loop_item_id"],
            "title": row["title"],
            "state": row["state"],
            "status": aggregate_status(values) if values else "pending",
            "slice_count": len(values),
            "done_count": sum(1 for value in values if value in STEP_DONE),
            "ever_done_count": int(agg.get("ever_done_count") or 0),
            "rework_in_progress_count": rework_in_progress_count,
            "rework_round": int(agg.get("rework_round") or 0),
            "rework_in_progress": rework_in_progress_count > 0,
            "entry_slice_id": agg.get("entry_slice"),
            "entry_logical_step_id": row["entry_logical_step_id"],
            "delivers": jloads(row["delivers_json"], []),
            "acceptance": jloads(row["acceptance_json"], []),
            "entry": jloads(row["entry_json"], []),
            "blocked_by": jloads(row["blocked_by_json"], []),
            "split_plan_id": row["split_plan_id"],
        })
    return {
        "workflow_id": workflow_id,
        "cycles": cycles,
        "loops": _loop_summaries(conn, workflow_id, loop_item_id),
        "summary": state_summary(conn, workflow_id),
        "total": int(total),
        "limit": limit,
        "offset": offset,
    }


def list_slices(conn: sqlite3.Connection, workflow_id: str, *,
                cycle_id: str | None = None,
                slice_id: str | None = None,
                loop_item_id: str | None = None,
                status: str | None = None,
                limit: int | None = None,
                offset: int = 0) -> dict:
    """Canonical execution Slices; flat Slices keep a null Cycle."""
    clauses = ["ws.workflow_id=?"]
    params: list = [workflow_id]
    if cycle_id is not None:
        clauses.append("ws.cycle_id=?")
        params.append(cycle_id)
    if slice_id is not None:
        clauses.append("ws.slice_id=?")
        params.append(slice_id)
    if loop_item_id is not None:
        clauses.append("ws.loop_item_id=?")
        params.append(loop_item_id)
    if status is not None:
        clauses.append("ws.status=?")
        params.append(status)
    where = " WHERE " + " AND ".join(clauses)

    total = conn.execute(
        "SELECT COUNT(*) FROM workflow_slices ws" + where, params).fetchone()[0]
    limit, offset = _page(limit, offset)
    limit_sql, limit_params = _limit_clause(limit, offset)
    obs_select = (
        ", ws.rework_count, ws.last_cause, ws.rework_round, ws.ever_done, "
        "ws.feedback"
    )
    base_select = (
        "SELECT ws.slice_id, ws.step_id, ws.logical_step_id, ws.cycle_id, "
        "COALESCE(c.cycle_key, ws.cycle_key) AS cycle_key, "
        "ws.loop_item_id, ws.is_entry_slice, ws.status, "
        "ws.role_slug, ws.title, ws.slice_kind, ws.slice_index, "
        "ws.kind, ws.gate, ws.decision_authority, ws.run_id, ws.lease_id, "
        "ws.fence_token, ws.recovery_count, ws.failure_reason, "
        "ws.next_retry_at, ws.summary, ws.started_at, ws.ended_at, "
        "ws.updated_at, ws.depends_on_json, ws.cycle_blocked_by_json"
    )
    order_sql = (
        "FROM workflow_slices ws LEFT JOIN cycles c ON c.cycle_id=ws.cycle_id"
        + where
        + " ORDER BY (ws.cycle_id IS NOT NULL), c.cycle_key, "
          "COALESCE(ws.slice_index, 0), ws.slice_id" + limit_sql
    )
    try:
        rows = conn.execute(
            base_select + obs_select + " " + order_sql,
            params + limit_params).fetchall()
        has_obs = True
    except sqlite3.OperationalError:
        rows = conn.execute(
            base_select + " " + order_sql,
            params + limit_params).fetchall()
        has_obs = False
    slices = []
    for row in rows:
        status = row["status"]
        last_cause = row["last_cause"] if has_obs else None
        slices.append({
            "slice_id": row["slice_id"],
            "step_id": row["step_id"],
            "logical_step_id": row["logical_step_id"],
            "cycle_id": row["cycle_id"],
            "cycle_key": row["cycle_key"],
            "loop_item_id": row["loop_item_id"],
            "is_entry_slice": bool(row["is_entry_slice"]),
            "status": status,
            "role_slug": row["role_slug"],
            "title": row["title"],
            "slice_kind": row["slice_kind"],
            "slice_index": row["slice_index"],
            "kind": row["kind"],
            "gate": bool(row["gate"]),
            "decision_authority": row["decision_authority"],
            "run_id": row["run_id"],
            "lease_id": row["lease_id"],
            "fence_token": row["fence_token"],
            "recovery_count": int(row["recovery_count"] or 0),
            "failure_reason": row["failure_reason"],
            "next_retry_at": row["next_retry_at"],
            "summary": row["summary"],
            "started_at": row["started_at"],
            "ended_at": row["ended_at"],
            "updated_at": row["updated_at"],
            "depends_on": jloads(row["depends_on_json"], []),
            "cycle_blocked_by": jloads(row["cycle_blocked_by_json"], []),
            "rework_in_progress": rework_observability.rework_in_progress(
                status, last_cause),
            "rework_round": int(row["rework_round"] or 0) if has_obs else 0,
            "last_cause": last_cause,
            "rework_count": int(row["rework_count"] or 0) if has_obs else 0,
            "feedback": rework_observability.feedback_summary(
                row["feedback"]) if has_obs else None,
            "ever_done": (
                (bool(row["ever_done"]) if has_obs else False)
                or str(status or "") in STEP_DONE),
        })
    from . import readiness
    verdicts = readiness.workflow_slice_readiness(conn, workflow_id, slices)
    readiness.annotate_steps(slices, verdicts)
    return {
        "workflow_id": workflow_id,
        "slices": slices,
        "summary": state_summary(conn, workflow_id),
        "total": int(total),
        "limit": limit,
        "offset": offset,
    }
