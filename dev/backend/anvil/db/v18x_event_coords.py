"""v1.8x expand: canonical coordinates on the event ledger (#231).

The v1.7x ``events`` table identifies physical work with the overloaded
``step_id``/``slice_key`` columns. v1.8x publishes explicit execution
coordinates instead (spec §4.3, Appendix D/E):

======================  ====================  =================================
Legacy                  Canonical             Rule
======================  ====================  =================================
events.step_id          events.slice_id       copy 1:1 for execution events
(none)                  events.cycle_id       from workflow_slices when unique
(none)                  events.loop_item_id   from workflow_slices when unique
events.run_id           events.attempt_id     only when the run is a work run
======================  ====================  =================================

Columns are additive; the legacy ``step_id``/``slice_key`` columns remain for
old readers during the expand phase. Ambiguous/missing shadow rows stay NULL
rather than being guessed. Only the read/API surface is canonical: execution
events never serialize ``step_id`` or ``slice_key``.
"""
from __future__ import annotations

import sqlite3

from .constants import _add_column, _has_column

EVENT_COORDINATE_COLUMNS = (
    "slice_id TEXT",
    "cycle_id TEXT",
    "loop_item_id TEXT",
    "attempt_id TEXT",
)


def ensure_event_coords(conn: sqlite3.Connection) -> None:
    """Add canonical event coordinates and backfill unambiguous legacy rows."""
    for spec in EVENT_COORDINATE_COLUMNS:
        _add_column(conn, "events", spec)

    # Execution Slice identity is the legacy step_id for pre-v1.8x rows.
    conn.execute(
        "UPDATE events SET slice_id=step_id "
        "WHERE slice_id IS NULL AND step_id IS NOT NULL")
    # Cycle/loop coordinates only from an unambiguous shadow row.
    if _has_column(conn, "workflow_slices", "cycle_id"):
        conn.execute(
            "UPDATE events SET "
            " cycle_id=COALESCE(cycle_id, (SELECT ws.cycle_id "
            "   FROM workflow_slices ws WHERE ws.workflow_id=events.workflow_id "
            "   AND ws.slice_id=events.slice_id LIMIT 1)), "
            " loop_item_id=COALESCE(loop_item_id, (SELECT ws.loop_item_id "
            "   FROM workflow_slices ws WHERE ws.workflow_id=events.workflow_id "
            "   AND ws.slice_id=events.slice_id LIMIT 1)) "
            "WHERE slice_id IS NOT NULL AND workflow_id IS NOT NULL "
            "  AND (cycle_id IS NULL OR loop_item_id IS NULL)")
    # Attempt is work-run metadata: reply runs never count as an Attempt.
    if _has_column(conn, "runs", "run_kind"):
        conn.execute(
            "UPDATE events SET attempt_id=run_id "
            "WHERE attempt_id IS NULL AND run_id IS NOT NULL "
            "  AND NOT EXISTS (SELECT 1 FROM runs r WHERE r.id=events.run_id "
            "                  AND r.run_kind='reply')")
    else:  # pragma: no cover - pre-#225 databases, all runs are work runs
        conn.execute(
            "UPDATE events SET attempt_id=run_id "
            "WHERE attempt_id IS NULL AND run_id IS NOT NULL")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_events_slice ON events(slice_id, id)")
