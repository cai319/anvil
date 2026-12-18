"""Canonical Slice execution state: one vocabulary, one aggregation.

The read model in ``slices``/``execution_read_model`` and the readiness sibling
check all consume this module instead of re-deriving "done" and aggregate
status. Slices are read from the canonical ``workflow_slices`` table; the
``readiness_statuses`` helper returns ``None`` only when a workflow has no
Slice rows at all (legacy unit fixtures / pre-v5 rows), so the caller can use
the step table for that first migration read. When Slice rows exist they are
the only read source; lifecycle writes go canonical-first through
``workflow_state`` and project to ``workflow_steps`` in the same transaction.
"""
from __future__ import annotations

import logging
import sqlite3

from ..status_vocab import STEP_DONE_STATUSES

logger = logging.getLogger("anvil.services.slice_state")

DONE_STATUSES = STEP_DONE_STATUSES

#: Failure-ish statuses outrank "all done" when aggregating a Cycle/Loop.
AGGREGATE_PRIORITY = ("failed", "rejected", "running", "submitted")


def aggregate_status(statuses) -> str:
    """Aggregate Slice statuses into a Cycle/Loop status."""
    values = [str(status or "pending") for status in statuses]
    for wanted in AGGREGATE_PRIORITY:
        if wanted in values:
            return wanted
    if values and all(value in DONE_STATUSES for value in values):
        return "approved"
    return "pending"


def progress(statuses, *, ever_done=None, rework_flags=None) -> dict:
    values = [str(status or "pending") for status in statuses]
    done = sum(1 for value in values if value in DONE_STATUSES)
    if ever_done is None:
        ever = done
    else:
        flags = list(ever_done)
        ever = sum(
            1 for index, value in enumerate(values)
            if value in DONE_STATUSES
            or (index < len(flags) and bool(flags[index]))
        )
    rework = 0 if rework_flags is None else sum(
        1 for flag in rework_flags if flag)
    return {
        "done_count": done,
        "ever_done_count": ever,
        "total_count": len(values),
        "rework_in_progress_count": rework,
        "aggregate_status": aggregate_status(values),
    }


def _obs_columns_available(conn: sqlite3.Connection) -> bool:
    try:
        columns = {
            str(row[1]) for row in conn.execute(
                "PRAGMA table_info(workflow_slices)").fetchall()
        }
    except sqlite3.OperationalError:
        return False
    return {"ever_done", "last_cause"}.issubset(columns)


def summary(conn: sqlite3.Connection, workflow_id: str) -> dict:
    """Done/total/aggregate (+ historical/rework) for one execution."""
    from .rework_observability import rework_in_progress

    has_obs = _obs_columns_available(conn)
    cols = "status, ever_done, last_cause" if has_obs else "status"
    rows = conn.execute(
        f"SELECT {cols} FROM workflow_slices WHERE workflow_id=? "
        "AND COALESCE(slice_kind,'')!='loop_header'",
        (workflow_id,)).fetchall()
    statuses = [row["status"] for row in rows]
    ever = [bool(row["ever_done"]) for row in rows] if has_obs else None
    rework = [
        rework_in_progress(row["status"], row["last_cause"])
        for row in rows
    ] if has_obs else None
    return progress(statuses, ever_done=ever, rework_flags=rework)


def summaries(conn: sqlite3.Connection,
              workflow_ids: list[str] | tuple[str, ...]) -> dict[str, dict]:
    """Batched :func:`summary`: one grouped query for many workflows."""
    from .rework_observability import rework_in_progress

    ids = [str(wid) for wid in workflow_ids if wid]
    if not ids:
        return {}
    has_obs = _obs_columns_available(conn)
    statuses: dict[str, list[str]] = {wid: [] for wid in ids}
    ever: dict[str, list[bool]] = {wid: [] for wid in ids}
    rework: dict[str, list[bool]] = {wid: [] for wid in ids}
    cols = ("status, ever_done, last_cause" if has_obs else "status")
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        marks = ",".join("?" for _ in chunk)
        for row in conn.execute(
                f"SELECT workflow_id, {cols} FROM workflow_slices "
                f"WHERE workflow_id IN ({marks}) "
                "AND COALESCE(slice_kind,'')!='loop_header'", chunk).fetchall():
            wid = str(row["workflow_id"])
            statuses.setdefault(wid, []).append(row["status"])
            if has_obs:
                ever.setdefault(wid, []).append(bool(row["ever_done"]))
                rework.setdefault(wid, []).append(
                    rework_in_progress(row["status"], row["last_cause"]))
    return {
        wid: progress(
            values,
            ever_done=ever.get(wid) if has_obs else None,
            rework_flags=rework.get(wid) if has_obs else None,
        )
        for wid, values in statuses.items()
    }


def progress_for(conn: sqlite3.Connection, workflow_id: str,
                 step_statuses) -> dict:
    """Canonical progress, with a step fallback only when no Slice rows exist.

    Production workflows always expand Slice rows at creation. The fallback
    exists for legacy fixtures/pre-v5 rows so a read never reports a bogus
    ``0/0``; it does not compare or prefer one source once Slices exist.
    """
    result = summary(conn, workflow_id)
    if result["total_count"] == 0 and step_statuses:
        result = progress(step_statuses)
    return result


def reconcile_lifecycle(conn: sqlite3.Connection,
                        workflow_id: str) -> list[str]:
    """Repair stale Slice lifecycle rows from the step write surface.

    The write belongs to ``loop_slices`` (the canonical ``workflow_slices``
    writer in the state-writer map); this module owns the read-time decision
    to run it.
    """
    from .loop_slices import reconcile_slice_lifecycle
    return reconcile_slice_lifecycle(conn, workflow_id)


def readiness_statuses(conn: sqlite3.Connection,
                       workflow_id: str) -> list[dict] | None:
    """Sibling-step view from canonical Slices, or ``None`` when absent.

    The identifier is the logical step when present, else the canonical
    ``step_id``/``slice_id``. Multiple cycle rows for the same logical step
    are kept; the readiness check only asks whether *all* are done.
    """
    rows = conn.execute(
        "SELECT slice_id, step_id, logical_step_id, status "
        "FROM workflow_slices WHERE workflow_id=? "
        "AND COALESCE(slice_kind,'')!='loop_header' ORDER BY rowid",
        (workflow_id,)).fetchall()
    if not rows:
        return None
    repaired = reconcile_lifecycle(conn, workflow_id)
    if repaired:
        logger.warning(
            "repaired canonical Slice lifecycle from workflow_steps for "
            "workflow=%s slices=%s", workflow_id, repaired[:5])
        rows = conn.execute(
            "SELECT slice_id, step_id, logical_step_id, status "
            "FROM workflow_slices WHERE workflow_id=? "
            "AND COALESCE(slice_kind,'')!='loop_header' ORDER BY rowid",
            (workflow_id,)).fetchall()
    return [{
        "step_id": str(row["logical_step_id"] or row["step_id"]
                       or row["slice_id"]),
        "status": str(row["status"] or "pending"),
    } for row in rows]
