"""Rework observability helpers (#496).

Write-side recovery records an explicit ``last_cause`` for every requeue and a
monotonic ``rework_round`` shared by all Slices touched by one rework closure.
``rework_in_progress`` is derived from Slice status + ``last_cause`` only —
never from ``feedback`` or ``rework_count``. ``ever_done`` is a monotonic
per-Slice historical marker maintained by the canonical state writer.
"""
from __future__ import annotations

import sqlite3

REWORK_DECISION_CAUSE = "rework_decision"
REWORK_RESET_CAUSE = "rework_reset"
REWORK_TARGET_CAUSE = "rework_target"

REWORK_CAUSES: frozenset[str] = frozenset({
    REWORK_DECISION_CAUSE, REWORK_RESET_CAUSE, REWORK_TARGET_CAUSE,
})

FEEDBACK_SUMMARY_LIMIT = 500


def is_rework_cause(cause: object) -> bool:
    return str(cause or "") in REWORK_CAUSES


def rework_in_progress(status: object, last_cause: object) -> bool:
    """A pending Slice whose most recent recovery cause is rework-class."""
    return str(status or "") == "pending" and is_rework_cause(last_cause)


def feedback_summary(value: object,
                     limit: int = FEEDBACK_SUMMARY_LIMIT) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def next_rework_round(conn: sqlite3.Connection, workflow_id: str,
                      slice_ids, *, floor: int = 0) -> int:
    """Next shared rework round: max(existing round of affected Slices, floor)+1.

    Monotonic for every affected Slice; passing the same affected closure makes
    all members share the returned round.
    """
    ids = [str(sid) for sid in dict.fromkeys(
        str(sid or "").strip() for sid in slice_ids or ()) if sid]
    current = max(0, int(floor or 0))
    if ids:
        marks = ",".join("?" for _ in ids)
        try:
            row = conn.execute(
                "SELECT COALESCE(MAX(rework_round), 0) AS top "
                "FROM workflow_slices WHERE workflow_id=? "
                f"AND slice_id IN ({marks})", (workflow_id, *ids)).fetchone()
            if row is not None:
                current = max(current, int(row["top"] or 0))
        except sqlite3.OperationalError:
            pass
    return current + 1
