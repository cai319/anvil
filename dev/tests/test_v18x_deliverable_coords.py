"""v1.8x #232: deliverable/finding coordinate migration (step_id -> slice_id).

Additive-only migration: legacy ``step_id`` rows keep working, ``slice_id`` is
backfilled 1:1, and cycle/loop are copied from ``workflow_slices`` only when the
``(workflow_id, slice_id)`` pair is unambiguous.
"""
from __future__ import annotations

from anvil.db import connect
from anvil.db.constants import _has_column
from anvil.db.v18x_deliverable_coords import ensure_deliverable_coords
from anvil.util import now_iso


def test_columns_are_additive_and_step_id_is_preserved(tmp_path):
    conn = connect(str(tmp_path / "coords.db"))
    try:
        for table in ("task_deliverables", "task_findings"):
            columns = {row[1] for row in conn.execute(
                f"PRAGMA table_info({table})")}
            assert "step_id" in columns, f"{table} must keep legacy step_id"
            for field in ("slice_id", "cycle_id", "loop_item_id"):
                assert field in columns, f"{table}.{field}"
        assert _has_column(conn, "task_deliverables", "workflow_id")
        assert _has_column(conn, "task_deliverables", "run_id")
    finally:
        conn.close()


def test_backfill_aliases_step_id_and_copies_loop_coordinates(tmp_path):
    conn = connect(str(tmp_path / "backfill.db"))
    now = now_iso()
    try:
        conn.execute(
            "INSERT INTO tasks (id, title, status, created_at, updated_at) "
            "VALUES ('T1','coords','todo',?,?)", (now, now))
        conn.execute(
            "INSERT INTO workflow_slices "
            "(id, workflow_id, slice_id, step_id, logical_step_id, cycle_id, "
            " loop_item_id, slice_kind, title, role_slug, created_at, updated_at) "
            "VALUES ('wfs1','W1','S1.loop','L1','impl','CY1','LP1','loop_slice',"
            "'impl','developer',?,?)", (now, now))
        conn.execute(
            "INSERT INTO task_deliverables "
            "(id, task_id, step_id, kind, title, description, ref, created_at, "
            " updated_at) VALUES ('D1','T1','S1.loop','file','f','','x',?,?)",
            (now, now))
        conn.execute(
            "INSERT INTO task_findings "
            "(id, task_id, author_role, workflow_id, step_id, created_at, "
            " updated_at) VALUES ('F1','T1','reviewer','W1','S1.loop',?,?)",
            (now, now))
        # Simulate the pre-migration state: only step_id is populated.
        conn.execute(
            "UPDATE task_deliverables SET workflow_id=NULL, slice_id=NULL, "
            "cycle_id=NULL, loop_item_id=NULL, run_id=NULL WHERE id='D1'")
        conn.execute(
            "UPDATE task_findings SET slice_id=NULL, cycle_id=NULL, "
            "loop_item_id=NULL WHERE id='F1'")
        conn.commit()

        ensure_deliverable_coords(conn)
        conn.commit()

        deliverable = conn.execute(
            "SELECT step_id, slice_id, workflow_id, cycle_id, loop_item_id "
            "FROM task_deliverables WHERE id='D1'").fetchone()
        assert deliverable["step_id"] == "S1.loop"
        assert deliverable["slice_id"] == "S1.loop"
        # Explicit legacy rows have no workflow_id, so cycle/loop stay NULL.
        assert deliverable["workflow_id"] is None
        assert deliverable["cycle_id"] is None
        assert deliverable["loop_item_id"] is None

        finding = conn.execute(
            "SELECT step_id, slice_id, workflow_id, cycle_id, loop_item_id "
            "FROM task_findings WHERE id='F1'").fetchone()
        assert finding["step_id"] == "S1.loop"
        assert finding["slice_id"] == "S1.loop"
        assert finding["workflow_id"] == "W1"
        assert finding["cycle_id"] == "CY1"
        assert finding["loop_item_id"] == "LP1"

        # Idempotent: a second pass changes nothing.
        ensure_deliverable_coords(conn)
        conn.commit()
        assert conn.execute(
            "SELECT slice_id, cycle_id, loop_item_id FROM task_findings "
            "WHERE id='F1'").fetchone()["cycle_id"] == "CY1"
    finally:
        conn.close()
