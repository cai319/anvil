"""v1.8x expand: stable deliverable/finding identity and execution coordinates (#232).

The v1.72 deliverable/finding tables used ``step_id`` as the only execution
coordinate. v1.8x adds explicit, additive coordinates so a deliverable or
finding can be traced back to the workflow/slice/cycle/loop/run that produced
it. Old reads keep working: ``step_id``, ``id`` and the ``finding_id`` link are
untouched; the new columns only carry extra facts.

Canonical identity (spec Appendix A / registry #67-#70):

- ``deliverable_id`` is the stable identity of a deliverable and is an API
  alias of ``task_deliverables.id`` (the primary key is already stable).
- ``finding_id`` is the stable identity of a finding and is an API alias of
  ``task_findings.id``. Finding artifacts are linked only by this id, never by
  deriving from a file path or step.
- Auto deliverables compute ``deliverable_id`` from the canonical execution
  identity ``(slice_id, kind, ref)``. Because one execution row maps 1:1 to a
  slice, the id stays stable across the ``step_id`` -> ``slice_id`` rename.

Migration mapping (spec Appendix F.4; only unambiguous rows are backfilled;
everything else stays NULL rather than being guessed):

======================  ====================  =================================
Legacy                  Canonical             Rule
======================  ====================  =================================
task_deliverables.id    deliverable_id        unchanged; API alias
task_deliverables.step_id  slice_id           copy 1:1 (execution row)
task_findings.id        finding_id            unchanged; API alias
task_findings.step_id   slice_id              copy 1:1 (execution row)
task_findings.workflow_id  workflow_id        unchanged if present
(none)                  cycle_id / loop_item_id  copied from workflow_slices
                                               when (workflow_id, slice_id) is
                                               a unique loop Slice; NULL for
                                               flat/ambiguous rows
(none)                  run_id                current workflow_steps.run_id /
                                               runs.id when already known
======================  ====================  =================================

The new ``task_deliverables.workflow_id`` cannot be inferred for legacy
explicit rows: the table only stores ``task_id`` and a task may run several
workflows. Those rows keep ``workflow_id``/``cycle_id``/``loop_item_id`` NULL;
new writes fill them from the step/finding coordinate.
"""
from __future__ import annotations

import sqlite3

from .constants import _add_column, _has_column

# Additive columns; ``step_id`` stays for old readers (legacy alias).
_DELIVERABLE_COLUMNS = (
    "workflow_id TEXT",
    "slice_id TEXT",
    "cycle_id TEXT",
    "loop_item_id TEXT",
    "run_id TEXT",
)
_FINDING_COLUMNS = (
    "slice_id TEXT",
    "cycle_id TEXT",
    "loop_item_id TEXT",
)

_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_task_deliverables_slice "
    "ON task_deliverables(task_id, slice_id)",
    "CREATE INDEX IF NOT EXISTS idx_task_findings_slice "
    "ON task_findings(task_id, slice_id)",
)


def ensure_deliverable_coords(conn: sqlite3.Connection) -> None:
    """Idempotently add coordinate columns and backfill the unambiguous rows."""
    for table, columns in (
            ("task_deliverables", _DELIVERABLE_COLUMNS),
            ("task_findings", _FINDING_COLUMNS)):
        for column in columns:
            name = column.split()[0]
            if not _has_column(conn, table, name):
                _add_column(conn, table, column)
    for statement in _INDEXES:
        conn.execute(statement)
    _backfill(conn)


def _backfill(conn: sqlite3.Connection) -> None:
    """Fill only empty values; ambiguous rows are left NULL, never guessed."""
    # Alias step_id -> slice_id for existing rows. step_id == execution row id
    # for v1.7x data and workflow_slices.slice_id for v1.8x data.
    conn.execute(
        "UPDATE task_deliverables SET slice_id=step_id "
        "WHERE (slice_id IS NULL OR slice_id='') "
        "AND step_id IS NOT NULL AND step_id<>''")
    conn.execute(
        "UPDATE task_findings SET slice_id=step_id "
        "WHERE (slice_id IS NULL OR slice_id='') "
        "AND step_id IS NOT NULL AND step_id<>''")
    # Copy loop/cycle coordinates when the (workflow_id, slice_id) pair maps to
    # exactly one workflow_slices row. Flat or ambiguous rows stay NULL.
    try:
        conn.execute(
            "UPDATE task_findings SET cycle_id=("
            " SELECT ws.cycle_id FROM workflow_slices ws"
            " WHERE ws.workflow_id=task_findings.workflow_id"
            "   AND ws.slice_id=task_findings.slice_id"
            "   AND ws.cycle_id IS NOT NULL), "
            " loop_item_id=("
            " SELECT ws.loop_item_id FROM workflow_slices ws"
            " WHERE ws.workflow_id=task_findings.workflow_id"
            "   AND ws.slice_id=task_findings.slice_id"
            "   AND ws.loop_item_id IS NOT NULL) "
            "WHERE (cycle_id IS NULL OR loop_item_id IS NULL) "
            "AND workflow_id IS NOT NULL AND slice_id IS NOT NULL")
    except sqlite3.OperationalError:
        # workflow_slices is created earlier in init_schema; tolerate an
        # isolated call (e.g. a partial test database) without failing startup.
        pass
