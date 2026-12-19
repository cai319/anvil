"""Automatic evidence/context remediation read model + fallback metrics (#506).

Read-only helpers shared by the Slice/Cycle/Loop/Task read models. The
underlying state lives in ``evidence_remediations`` (also used by context
remediation with a ``context_remediation*`` strategy name); this module only
issues SELECTs and never mutates workflow/remediation state.
"""
from __future__ import annotations

import sqlite3
from collections import Counter

from .. import config
from ..util import jloads
from .remediation_strategy import (
    KIND_CONTEXT, KIND_EVIDENCE, KIND_MIXED, strategy_level,
)

KINDS = (KIND_EVIDENCE, KIND_CONTEXT)
_FIELD_SUFFIXES = (
    "count", "in_progress", "round", "strategy", "next_at",
    "target_slice_ids",
)
ACTIVE_STATUSES = ("started", "attempt_started")
WAIT_STATUSES = ("budget_exhausted", "exhausted")


def _enabled() -> bool:
    return bool(getattr(config, "EVIDENCE_REMEDIATION_ENABLED", True))


def _default_fields(kind: str) -> dict:
    return {
        f"{kind}_remediation_count": 0,
        f"{kind}_remediation_in_progress": False,
        f"{kind}_remediation_round": 0,
        f"{kind}_remediation_strategy": None,
        f"{kind}_remediation_next_at": None,
        f"{kind}_remediation_target_slice_ids": [],
    }


def _defaults() -> dict:
    out: dict = {}
    for kind in KINDS:
        out.update(_default_fields(kind))
    return out


def _kind_matches(strategy: str, kind: str) -> bool:
    from .remediation_strategy import remediation_kind

    matched = remediation_kind(strategy)
    return matched == KIND_MIXED or matched == kind


def parse_row(row: sqlite3.Row | dict) -> dict:
    """Normalize one ``evidence_remediations`` row (shared by read/engine)."""
    data = dict(row)
    data["strategy"] = str(data.get("strategy") or "evidence_remediation")
    data["strategy_level"] = int(
        data.get("strategy_level") or strategy_level(data["strategy"]))
    data["round"] = int(data.get("round") or 0)
    data["attempt_count"] = int(data.get("attempt_count") or 0)
    data["backoff_attempts"] = int(data.get("backoff_attempts") or 0)
    data["fallback_origin"] = str(data.get("fallback_origin") or "legacy")
    data["target_slice_ids"] = [
        str(x) for x in (jloads(data.get("target_slice_ids_json"), []) or [])
        if x]
    data["closure_slice_ids"] = [
        str(x) for x in (jloads(data.get("closure_slice_ids_json"), []) or [])
        if x]
    data["source_slice_ids"] = [
        str(x) for x in (jloads(data.get("source_slice_ids_json"), []) or [])
        if x]
    data["missing_requirements"] = list(
        jloads(data.get("missing_json"), []) or [])
    handoff = jloads(data.get("handoff_json"), {})
    handoff = handoff if isinstance(handoff, dict) else {}
    data["handoff"] = handoff
    data["missing_blocks"] = list(handoff.get("missing_blocks") or [])
    data["previous_candidates"] = jloads(
        data.get("previous_candidates_json"), {})
    data["attempt_runs"] = jloads(data.get("attempt_runs_json"), {})
    data["trigger"] = str(handoff.get("trigger") or "scan")
    return data


_parse_row = parse_row


def load_rows(conn: sqlite3.Connection, *, workflow_id: str | None = None,
              task_id: str | None = None,
              task_ids: list[str] | None = None,
              workflow_ids: list[str] | None = None) -> list[dict]:
    clauses: list[str] = []
    params: list = []
    if workflow_id:
        clauses.append("er.workflow_id=?")
        params.append(str(workflow_id))
    if workflow_ids:
        values = [str(x) for x in workflow_ids if x]
        if not values:
            return []
        clauses.append("er.workflow_id IN (" + ",".join("?" for _ in values) + ")")
        params.extend(values)
    if task_id:
        clauses.append("COALESCE(er.task_id, w.task_id)=?")
        params.append(str(task_id))
    if task_ids:
        values = [str(x) for x in task_ids if x]
        if not values:
            return []
        clauses.append("COALESCE(er.task_id, w.task_id) IN ("
                       + ",".join("?" for _ in values) + ")")
        params.extend(values)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    try:
        rows = conn.execute(
            "SELECT er.*, w.status AS workflow_status, "
            "w.task_id AS wf_task_id, t.status AS task_status, "
            "t.archived_at AS task_archived_at "
            "FROM evidence_remediations er "
            "LEFT JOIN workflows w ON w.id=er.workflow_id "
            "LEFT JOIN tasks t ON t.id=COALESCE(er.task_id, w.task_id)"
            + where + " ORDER BY er.created_at, er.rowid",
            params).fetchall()
    except sqlite3.OperationalError:
        return []
    return [_parse_row(row) for row in rows]


def _workflow_active(row: dict) -> bool:
    status = str(row.get("workflow_status") or "")
    if status and status != "running":
        return False
    task_status = str(row.get("task_status") or "")
    if task_status in ("done", "closed"):
        return False
    if row.get("task_archived_at"):
        return False
    return True


def _row_in_progress(row: dict) -> bool:
    if not _enabled() or not _workflow_active(row):
        return False
    status = str(row.get("status") or "")
    if status in ACTIVE_STATUSES:
        return True
    return bool(status in WAIT_STATUSES and row.get("next_at"))


def _summarize(rows: list[dict], kind: str) -> dict:
    matched = [row for row in rows
               if _kind_matches(row.get("strategy") or "", kind)]
    if not matched:
        return _default_fields(kind)
    count = sum(max(1, int(row.get("round") or 0)) for row in matched)
    in_progress = any(_row_in_progress(row) for row in matched)
    round_no = max(int(row.get("round") or 0) for row in matched)
    active_rows = [row for row in matched if _row_in_progress(row)]
    ordered = active_rows or matched
    chosen = sorted(
        ordered,
        key=lambda row: (
            str(row.get("updated_at") or row.get("created_at") or ""),
            int(row.get("strategy_level") or 0),
            int(row.get("round") or 0),
            str(row.get("remediation_id") or ""),
        ))[-1]
    wait_candidates = [
        str(row["next_at"]) for row in matched
        if row.get("next_at")
        and str(row.get("status") or "") != "completed"]
    next_at = min(wait_candidates) if wait_candidates else None
    targets: list[str] = []
    for row in sorted(
            matched,
            key=lambda item: (
                str(item.get("updated_at") or item.get("created_at") or ""),
                int(item.get("strategy_level") or 0)))[-1::-1]:
        for sid in row.get("target_slice_ids") or []:
            if sid not in targets:
                targets.append(sid)
    return {
        f"{kind}_remediation_count": int(count),
        f"{kind}_remediation_in_progress": bool(in_progress),
        f"{kind}_remediation_round": int(round_no),
        f"{kind}_remediation_strategy": chosen.get("strategy"),
        f"{kind}_remediation_next_at": next_at,
        f"{kind}_remediation_target_slice_ids": targets,
    }


def _row_slice_ids(row: dict) -> set[str]:
    ids = set()
    if row.get("slice_id"):
        ids.add(str(row["slice_id"]))
    ids.update(row.get("target_slice_ids") or [])
    ids.update(row.get("closure_slice_ids") or [])
    return ids


def summarize_rows(rows: list[dict]) -> dict:
    out = _defaults()
    for kind in KINDS:
        out.update(_summarize(rows, kind))
    return out


def slice_fields(conn: sqlite3.Connection, workflow_id: str,
                 slice_ids: list[str] | None = None) -> dict[str, dict]:
    rows = load_rows(conn, workflow_id=workflow_id)
    ids = [str(x) for x in (slice_ids or []) if x]
    if not ids:
        for row in rows:
            for sid in _row_slice_ids(row):
                if sid not in ids:
                    ids.append(sid)
    out: dict[str, dict] = {}
    for sid in ids:
        matched = [row for row in rows if sid in _row_slice_ids(row)]
        out[sid] = summarize_rows(matched) if matched else _defaults()
    return out


def attach_slice_fields(conn: sqlite3.Connection, workflow_id: str,
                        items: list[dict], *,
                        id_keys: tuple[str, ...] = ("slice_id", "step_id")
                        ) -> list[dict]:
    if not items:
        return items
    ids: list[str] = []
    for item in items:
        sid = ""
        for key in id_keys:
            value = item.get(key)
            if value:
                sid = str(value)
                break
        if sid and sid not in ids:
            ids.append(sid)
    fields = slice_fields(conn, workflow_id, ids)
    defaults = _defaults()
    for item in items:
        sid = ""
        for key in id_keys:
            value = item.get(key)
            if value:
                sid = str(value)
                break
        item.update({**defaults, **fields.get(sid, {})})
    return items


def workflow_fields(conn: sqlite3.Connection, workflow_id: str) -> dict:
    return summarize_rows(load_rows(conn, workflow_id=workflow_id))


def task_fields(conn: sqlite3.Connection, task_id: str) -> dict:
    return summarize_rows(load_rows(conn, task_id=task_id))


def attach_task_fields(conn: sqlite3.Connection, tasks: list[dict]) -> list[dict]:
    if not tasks:
        return tasks
    ids = [str(task.get("id") or "") for task in tasks if task.get("id")]
    rows = load_rows(conn, task_ids=ids)
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        tid = str(row.get("task_id") or row.get("wf_task_id") or "")
        if tid:
            grouped.setdefault(tid, []).append(row)
    for task in tasks:
        tid = str(task.get("id") or "")
        task.update(summarize_rows(grouped.get(tid, [])))
    return tasks


def aggregate_fields(items: list[dict]) -> dict:
    """Aggregate per-Slice remediation fields for a Cycle/Loop/Workflow."""
    out: dict = {}
    for kind in KINDS:
        members = [item for item in items if isinstance(item, dict)]
        count = max(
            (int(item.get(f"{kind}_remediation_count") or 0)
             for item in members), default=0)
        in_progress = any(
            bool(item.get(f"{kind}_remediation_in_progress"))
            for item in members)
        round_no = max(
            (int(item.get(f"{kind}_remediation_round") or 0)
             for item in members), default=0)
        active_strategy = next((
            item.get(f"{kind}_remediation_strategy") for item in members
            if item.get(f"{kind}_remediation_in_progress")
            and item.get(f"{kind}_remediation_strategy")), None)
        strategy = active_strategy or next((
            item.get(f"{kind}_remediation_strategy") for item in members
            if item.get(f"{kind}_remediation_strategy")), None)
        waits = [str(item.get(f"{kind}_remediation_next_at"))
                 for item in members
                 if item.get(f"{kind}_remediation_next_at")]
        targets: list[str] = []
        for item in members:
            for sid in item.get(f"{kind}_remediation_target_slice_ids") or []:
                if sid not in targets:
                    targets.append(sid)
        out[f"{kind}_remediation_count"] = count
        out[f"{kind}_remediation_in_progress"] = in_progress
        out[f"{kind}_remediation_round"] = round_no
        out[f"{kind}_remediation_strategy"] = strategy
        out[f"{kind}_remediation_next_at"] = min(waits) if waits else None
        out[f"{kind}_remediation_target_slice_ids"] = targets
    return out


def fallback_metrics(conn: sqlite3.Connection, *,
                     task_id: str | None = None,
                     workflow_id: str | None = None) -> dict:
    """Fallback trigger rate + source/strategy distribution (#506)."""
    rows = load_rows(conn, task_id=task_id, workflow_id=workflow_id)
    total = len(rows)
    workflow_ids = {str(row.get("workflow_id") or "") for row in rows
                    if row.get("workflow_id")}
    try:
        if task_id and workflow_id:
            wf_total = int(conn.execute(
                "SELECT COUNT(*) FROM workflows WHERE task_id=? AND id=?",
                (task_id, workflow_id)).fetchone()[0])
        elif task_id:
            wf_total = int(conn.execute(
                "SELECT COUNT(*) FROM workflows WHERE task_id=?",
                (task_id,)).fetchone()[0])
        elif workflow_id:
            wf_total = int(conn.execute(
                "SELECT COUNT(*) FROM workflows WHERE id=?",
                (workflow_id,)).fetchone()[0])
        else:
            wf_total = int(conn.execute(
                "SELECT COUNT(*) FROM workflows").fetchone()[0])
    except sqlite3.OperationalError:
        wf_total = 0
    completed = [r for r in rows if str(r.get("status") or "") == "completed"]
    scheduled = [
        r for r in rows
        if r.get("next_at") or int(r.get("backoff_attempts") or 0) > 0]
    escalated = [
        r for r in rows
        if int(r.get("strategy_level") or 1) >= 2 or r.get("escalated_at")]
    in_progress = [r for r in rows if _row_in_progress(r)]
    by_origin = Counter(
        str(r.get("fallback_origin") or "unknown") for r in rows)
    by_strategy = Counter(str(r.get("strategy") or "unknown") for r in rows)
    by_trigger = Counter(str(r.get("trigger") or "unknown") for r in rows)
    by_level = Counter(str(int(r.get("strategy_level") or 1)) for r in rows)
    by_outcome = Counter(
        "completed" if str(r.get("status") or "") == "completed"
        else "in_progress" if _row_in_progress(r)
        else "scheduled" if r.get("next_at")
        else str(r.get("status") or "unknown")
        for r in rows)
    trigger_rate = (round(len(workflow_ids) / float(wf_total), 4)
                    if wf_total else 0.0)
    from . import planning_metrics

    planning = planning_metrics.summary(conn, task_id=task_id)
    return {
        "total": total,
        "count": total,
        "workflows": len(workflow_ids),
        "total_workflows": wf_total,
        "triggered_workflows": len(workflow_ids),
        "trigger_rate": trigger_rate,
        "fallback_rate": trigger_rate,
        "fallback_trigger_rate": trigger_rate,
        "completed": len(completed),
        "escalated": len(escalated),
        "scheduled": len(scheduled),
        "in_progress": len(in_progress),
        "by_origin": dict(by_origin),
        "source_distribution": dict(by_origin),
        "fallback_origin_distribution": dict(by_origin),
        "by_fallback_origin": dict(by_origin),
        "by_strategy": dict(by_strategy),
        "strategy_distribution": dict(by_strategy),
        "by_trigger": dict(by_trigger),
        "trigger_distribution": dict(by_trigger),
        "by_level": dict(by_level),
        "by_outcome": dict(by_outcome),
        "planning": planning,
        "contract_validation_total": planning["contract_validation_total"],
        "contract_validation_failed": planning["contract_validation_failed"],
        "contract_validation_failure_rate": planning[
            "contract_validation_failure_rate"],
        "split_plan_total": planning["split_plan_total"],
        "split_plan_failed": planning["split_plan_failed"],
        "split_plan_contract_failed": planning["split_plan_contract_failed"],
        "split_plan_failure_rate": planning["split_plan_failure_rate"],
        "split_plan_contract_failure_rate": planning[
            "split_plan_contract_failure_rate"],
        "planning_contract_validation_total": planning[
            "contract_validation_total"],
        "planning_contract_validation_failed": planning[
            "contract_validation_failed"],
        "planning_contract_validation_failure_rate": planning[
            "contract_validation_failure_rate"],
        "planning_split_plan_failure_rate": planning[
            "split_plan_failure_rate"],
        "planning_split_plan_contract_failure_rate": planning[
            "split_plan_contract_failure_rate"],
    }


__all__ = [
    "KIND_CONTEXT", "KIND_EVIDENCE", "KINDS",
    "aggregate_fields", "attach_slice_fields", "attach_task_fields",
    "fallback_metrics", "load_rows", "slice_fields", "summarize_rows",
    "task_fields", "workflow_fields",
]
