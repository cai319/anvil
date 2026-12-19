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
from . import cycle_attention, remediation_read_model, rework_observability
from .slice_state import (
    DONE_STATUSES as STEP_DONE, aggregate_status, select_slice_rows,
    summary as state_summary,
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


_CYCLE_SLICE_BASE_COLUMNS = (
    "cycle_id, slice_id, step_id, logical_step_id, cycle_key, loop_item_id, "
    "slice_kind, slice_index, is_entry_slice, title, role_slug, status, kind, "
    "gate, decision_authority, depends_on_json, cycle_blocked_by_json, "
    "recovery_count, failure_reason, next_retry_at"
)
_CYCLE_SLICE_OBS_COLUMNS = ("ever_done", "last_cause", "rework_round",
                            "rework_count")


def _cycle_slice_rows(conn: sqlite3.Connection, workflow_id: str
                      ) -> tuple[list[dict], bool]:
    return select_slice_rows(
        conn, _CYCLE_SLICE_BASE_COLUMNS,
        obs_columns=_CYCLE_SLICE_OBS_COLUMNS,
        where_sql="WHERE workflow_id=? AND cycle_id IS NOT NULL",
        order_sql="ORDER BY rowid", params=(workflow_id,))


def _cycle_slice_snapshot(conn: sqlite3.Connection, workflow_id: str
                          ) -> tuple[dict[str, dict], list[dict], list[dict]]:
    """Per-Cycle aggregates plus readiness/attention-annotated Slice items."""
    raw_rows, has_obs = _cycle_slice_rows(conn, workflow_id)
    out: dict[str, dict] = {}
    items: list[dict] = []
    for row in raw_rows:
        cid = str(row["cycle_id"])
        status = str(row["status"] or "pending")
        entry = out.setdefault(cid, {
            "statuses": [], "entry_slice": None, "ever_done_count": 0,
            "rework_in_progress_count": 0, "rework_round": 0,
            "cycle_key": str(row.get("cycle_key") or ""),
            "loop_item_id": row.get("loop_item_id"),
            "items": [],
        })
        entry["statuses"].append(status)
        if int(row.get("is_entry_slice") or 0):
            entry["entry_slice"] = str(row["slice_id"])
        ever_done = bool(row.get("ever_done")) if has_obs else False
        rework_in_progress = (
            rework_observability.rework_in_progress(
                status, row.get("last_cause"))
            if has_obs else False)
        rework_round = int(row.get("rework_round") or 0) if has_obs else 0
        rework_count = int(row.get("rework_count") or 0) if has_obs else 0
        if ever_done or status in STEP_DONE:
            entry["ever_done_count"] += 1
        if rework_in_progress:
            entry["rework_in_progress_count"] += 1
        entry["rework_round"] = max(entry["rework_round"], rework_round)
        item = {
            "slice_id": str(row["slice_id"]),
            "step_id": str(row.get("step_id") or row["slice_id"]),
            "logical_step_id": row.get("logical_step_id"),
            "cycle_id": cid,
            "cycle_key": str(row.get("cycle_key") or ""),
            "loop_item_id": row.get("loop_item_id"),
            "slice_kind": row.get("slice_kind"),
            "slice_index": row.get("slice_index"),
            "is_entry_slice": bool(row.get("is_entry_slice")),
            "title": row.get("title"),
            "role_slug": row.get("role_slug"),
            "status": status,
            "kind": row.get("kind"),
            "gate": bool(row.get("gate")),
            "decision_authority": row.get("decision_authority"),
            "depends_on": jloads(row.get("depends_on_json"), []),
            "cycle_blocked_by": jloads(
                row.get("cycle_blocked_by_json"), []),
            "recovery_count": int(row.get("recovery_count") or 0),
            "failure_reason": row.get("failure_reason"),
            "next_retry_at": row.get("next_retry_at"),
            "ever_done": ever_done or status in STEP_DONE,
            "rework_in_progress": rework_in_progress,
            "rework_round": rework_round,
            "rework_count": rework_count,
            "last_cause": row.get("last_cause") if has_obs else None,
        }
        entry["items"].append(item)
        items.append(item)

    remediation_read_model.attach_slice_fields(conn, workflow_id, items)
    from . import readiness
    verdicts = readiness.workflow_slice_readiness(conn, workflow_id, items)
    readiness.annotate_steps(items, verdicts)
    cycle_attention.annotate_slice_attention(items)
    return out, items, raw_rows


def _cycle_output_metrics(aggregates: dict[str, dict]) -> dict[str, dict]:
    return {
        cid: cycle_attention.cycle_metrics(list(agg.get("items") or []))
        for cid, agg in aggregates.items()
    }


def _loop_header_titles(conn: sqlite3.Connection,
                        workflow_id: str) -> dict[str, str]:
    """Map loop_item_id / loop header step_id to a human-readable title."""
    try:
        header_rows = conn.execute(
            "SELECT step_id, title FROM workflow_steps "
            "WHERE workflow_id=? AND slice_kind='loop_header'",
            (workflow_id,)).fetchall()
        node_rows = conn.execute(
            "SELECT step_id, loop_item_id FROM workflow_nodes "
            "WHERE workflow_id=? AND node_kind='loop_step'",
            (workflow_id,)).fetchall()
    except sqlite3.OperationalError:
        return {}
    by_step = {
        str(row["step_id"]): str(row["title"] or "").strip()
        for row in header_rows
        if str(row["step_id"] or "") and str(row["title"] or "").strip()
    }
    titles = dict(by_step)
    for row in node_rows:
        title = by_step.get(str(row["step_id"] or ""))
        if title and row["loop_item_id"]:
            titles[str(row["loop_item_id"])] = title
    return titles


def _loop_summaries(conn: sqlite3.Connection, workflow_id: str,
                    loop_item_id: str | None = None, *,
                    cycle_outputs: list[dict] | None = None,
                    parallel_by_loop: dict[str, bool] | None = None) -> list[dict]:
    rows, has_obs = select_slice_rows(
        conn, "loop_item_id, cycle_id, status",
        obs_columns=("ever_done", "last_cause", "rework_round"),
        where_sql="WHERE workflow_id=? AND loop_item_id IS NOT NULL "
                  "AND COALESCE(slice_kind,'')!='loop_header'",
        params=(workflow_id,))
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
    header_titles = _loop_header_titles(conn, workflow_id)
    for lid in sorted(statuses):
        values = statuses[lid]
        loop_cycles = [
            cycle for cycle in (cycle_outputs or [])
            if str(cycle.get("loop_item_id") or "") == lid
        ]
        attention = cycle_attention.loop_metrics(
            loop_cycles,
            parallel_capable=(parallel_by_loop or {}).get(lid),
        )
        summaries.append({
            "loop_item_id": lid,
            "title": header_titles.get(lid),
            "status": aggregate_status(values),
            "slice_count": len(values),
            "done_count": sum(1 for value in values if value in STEP_DONE),
            "ever_done_count": ever[lid],
            "rework_in_progress_count": rework[lid],
            "rework_round": rounds[lid],
            "cycle_count": len(cycles[lid]),
            **attention,
        })
    return summaries


def _loop_parallel_map(
    aggregates: dict[str, dict],
    items: list[dict],
) -> dict[str, bool]:
    cycle_entries = [
        {"loop_id": agg.get("loop_item_id"), "cycle_key": agg.get("cycle_key")}
        for agg in aggregates.values()
        if agg.get("loop_item_id") and agg.get("cycle_key")
    ]
    structural_slices = [
        {
            "slice_id": item["slice_id"],
            "loop_id": item.get("loop_item_id"),
            "cycle_key": item.get("cycle_key"),
            "depends_on": item.get("depends_on") or [],
            "cycle_blocked_by": item.get("cycle_blocked_by") or [],
        }
        for item in items
        if item.get("loop_item_id") and item.get("cycle_key")
    ]
    cycle_ref_map = {
        str(item["cycle_id"]): str(item["cycle_key"])
        for item in items
        if item.get("cycle_id") and item.get("cycle_key")
    }
    return cycle_attention.structural_parallel_by_loop(
        cycle_entries, structural_slices, cycle_ref_map)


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

    aggregates, items, _raw_rows = _cycle_slice_snapshot(conn, workflow_id)
    metrics_by_cid = _cycle_output_metrics(aggregates)
    parallel_by_loop = _loop_parallel_map(aggregates, items)

    all_cycle_outputs: list[dict] = []
    for cid, agg in aggregates.items():
        metrics = metrics_by_cid.get(cid) or cycle_attention.cycle_metrics([])
        all_cycle_outputs.append({
            "cycle_id": cid,
            "cycle_key": agg.get("cycle_key"),
            "loop_item_id": agg.get("loop_item_id"),
            "status": (aggregate_status(agg.get("statuses") or [])
                       if agg.get("statuses") else "pending"),
            "rework_in_progress": int(
                agg.get("rework_in_progress_count") or 0) > 0,
            "rework_round": int(agg.get("rework_round") or 0),
            **metrics,
        })

    cycles = []
    for row in rows:
        cid = str(row["cycle_id"])
        agg = aggregates.get(cid) or {}
        values = agg.get("statuses") or []
        rework_in_progress_count = int(
            agg.get("rework_in_progress_count") or 0)
        metrics = metrics_by_cid.get(cid) or cycle_attention.cycle_metrics([])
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
            **metrics,
            **remediation_read_model.aggregate_fields(
                agg.get("items") or []),
        })
    loop_summaries = _loop_summaries(
        conn, workflow_id, loop_item_id,
        cycle_outputs=all_cycle_outputs,
        parallel_by_loop=parallel_by_loop,
    )
    for summary in loop_summaries:
        lid = str(summary.get("loop_item_id") or "")
        members = [
            item for item in items
            if str(item.get("loop_item_id") or "") == lid
        ]
        summary.update(remediation_read_model.aggregate_fields(members))
    return {
        "workflow_id": workflow_id,
        "cycles": cycles,
        "loops": loop_summaries,
        "summary": state_summary(conn, workflow_id),
        "total": int(total),
        "limit": limit,
        "offset": offset,
        **remediation_read_model.workflow_fields(conn, workflow_id),
    }


def _full_slice_attention_context(
        conn: sqlite3.Connection, workflow_id: str) -> dict[str, dict]:
    """Annotated full-workflow Slice context for filtered Slice pages."""
    from . import readiness

    rows = readiness.load_slice_units(conn, workflow_id)
    if not rows:
        return {}
    verdicts = readiness.slice_readiness(conn, workflow_id, rows)
    readiness.annotate_steps(rows, verdicts)
    cycle_attention.annotate_slice_attention(rows)
    return {
        str(row.get("slice_id") or row.get("step_id") or ""): row
        for row in rows
        if str(row.get("slice_id") or row.get("step_id") or "")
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
    base_select = (
        "ws.slice_id, ws.step_id, ws.logical_step_id, ws.cycle_id, "
        "COALESCE(c.cycle_key, ws.cycle_key) AS cycle_key, "
        "ws.loop_item_id, ws.is_entry_slice, ws.status, "
        "ws.role_slug, ws.title, ws.slice_kind, ws.slice_index, "
        "ws.kind, ws.gate, ws.decision_authority, ws.run_id, ws.lease_id, "
        "ws.fence_token, ws.recovery_count, ws.failure_reason, "
        "ws.next_retry_at, ws.summary, ws.started_at, ws.ended_at, "
        "ws.updated_at, ws.depends_on_json, ws.cycle_blocked_by_json, "
        "ws.slice_evidence_contract_json, ws.slice_evidence_contract_hash"
    )
    rows, has_obs = select_slice_rows(
        conn, base_select,
        obs_columns=("rework_count", "last_cause", "rework_round",
                     "ever_done", "feedback"),
        source_sql=("workflow_slices ws LEFT JOIN cycles c "
                    "ON c.cycle_id=ws.cycle_id"),
        alias="ws", where_sql=where,
        order_sql=("ORDER BY (ws.cycle_id IS NOT NULL), c.cycle_key, "
                   "COALESCE(ws.slice_index, 0), ws.slice_id" + limit_sql),
        params=params + limit_params)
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
            "slice_evidence_contract": (
                jloads(row.get("slice_evidence_contract_json"), None)
                if row.get("slice_evidence_contract_json") else None),
            "slice_evidence_contract_hash": row.get(
                "slice_evidence_contract_hash"),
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
    remediation_read_model.attach_slice_fields(conn, workflow_id, slices)
    from . import readiness
    verdicts = readiness.workflow_slice_readiness(conn, workflow_id, slices)
    readiness.annotate_steps(slices, verdicts)
    cycle_attention.annotate_slice_attention(
        slices,
        context_by_id=_full_slice_attention_context(conn, workflow_id),
    )
    return {
        "workflow_id": workflow_id,
        "slices": slices,
        "summary": state_summary(conn, workflow_id),
        "total": int(total),
        "limit": limit,
        "offset": offset,
        **remediation_read_model.workflow_fields(conn, workflow_id),
    }
