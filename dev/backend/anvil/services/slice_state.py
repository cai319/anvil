"""Canonical Slice execution state: one vocabulary, one aggregation.

The read model in ``slices``/``execution_read_model`` and the readiness sibling
check all consume this module instead of re-deriving "done" and aggregate
status. Slices are read from the canonical ``workflow_slices`` table; the
``readiness_statuses`` helper falls back to ``None`` when a workflow has no
Slice rows yet (legacy unit fixtures / pre-v5 rows), letting the caller use the
legacy step table during the expand phase.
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


def progress(statuses) -> dict:
    values = [str(status or "pending") for status in statuses]
    return {
        "done_count": sum(1 for value in values if value in DONE_STATUSES),
        "total_count": len(values),
        "aggregate_status": aggregate_status(values),
    }


def summary(conn: sqlite3.Connection, workflow_id: str) -> dict:
    """Done/total/aggregate for every Slice in one execution."""
    rows = conn.execute(
        "SELECT status FROM workflow_slices WHERE workflow_id=? "
        "AND COALESCE(slice_kind,'')!='loop_header'",
        (workflow_id,)).fetchall()
    return progress([row["status"] for row in rows])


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
    # Transitional consistency guard: the legacy table is still written by
    # tests/old code paths, and sync_flat_slice may lag. If a matching step row
    # disagrees, do not let the gate trust a stale Slice read model.
    step_status = {
        str(row["step_id"]): str(row["status"] or "pending")
        for row in conn.execute(
            "SELECT step_id, status FROM workflow_steps WHERE workflow_id=?",
            (workflow_id,)).fetchall()
    }
    mismatched = [
        str(row["slice_id"]) for row in rows
        if str(row["slice_id"]) in step_status
        and step_status[str(row["slice_id"])] != str(row["status"] or "pending")
    ]
    if mismatched:
        logger.warning(
            "workflow_slices lag workflow_steps for workflow=%s slices=%s; "
            "readiness falls back to the step table",
            workflow_id, mismatched[:5])
        return None
    return [{
        "step_id": str(row["logical_step_id"] or row["step_id"]
                       or row["slice_id"]),
        "status": str(row["status"] or "pending"),
    } for row in rows]
