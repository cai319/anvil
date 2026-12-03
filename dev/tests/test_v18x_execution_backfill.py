"""v1.8x #209: one-time execution backfill and quarantine."""
from __future__ import annotations

from anvil.db import connect
from anvil.db.v18x_expand import (
    backfill_execution_expand,
    reconcile_execution_expand,
)
from anvil.services import workflow as wf_service
from anvil.util import now_iso


def _conn(tmp_path):
    c = connect(str(tmp_path / "backfill.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','backfill','todo',?,?)", (now, now))
    c.commit()
    return c


def test_backfill_restores_shadow_rows(tmp_path):
    conn = _conn(tmp_path)
    try:
        wf = wf_service.create_workflow(conn, "T1", {
            "steps": [{"id": "S1", "title": "flat", "role": "developer"}],
        })
        conn.execute("DELETE FROM workflow_slices WHERE workflow_id=?", (wf["id"],))
        conn.execute("DELETE FROM workflow_nodes WHERE workflow_id=?", (wf["id"],))
        report = backfill_execution_expand(conn, force=True)
        assert report["quarantined"] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM workflow_slices WHERE workflow_id=?",
            (wf["id"],)).fetchone()[0] == 1
        assert reconcile_execution_expand(conn, wf["id"])["missing_in_shadow"] == []
    finally:
        conn.close()


def test_backfill_quarantines_ambiguous_loop_body(tmp_path):
    conn = _conn(tmp_path)
    try:
        conn.execute(
            "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
            "status, updated_at, slice_kind, body_step_id) "
            "VALUES ('W-AMB','amb.1','ambiguous','developer','pending',?, "
            "'loop_body','impl')", (now_iso(),))
        conn.commit()
        report = backfill_execution_expand(conn, force=True)
        assert report["quarantined"] == 1
        row = conn.execute(
            "SELECT source_pk, reason FROM workflow_shadow_quarantine "
            "WHERE workflow_id='W-AMB'").fetchone()
        assert row["source_pk"] == "amb.1"
        assert "loop_id" in row["reason"]
        assert conn.execute(
            "SELECT COUNT(*) FROM workflow_slices WHERE slice_id='amb.1'"
        ).fetchone()[0] == 0
    finally:
        conn.close()


def test_backfill_is_idempotent_and_marked(tmp_path):
    conn = _conn(tmp_path)
    try:
        wf_service.create_workflow(conn, "T1", {
            "steps": [{"id": "S1", "title": "flat", "role": "developer"}],
        })
        first = backfill_execution_expand(conn, force=True)
        second = backfill_execution_expand(conn, force=True)
        assert first["old_count"] == second["old_count"]
        assert first["new_count"] == second["new_count"]
        marked = backfill_execution_expand(conn)
        assert marked["skipped"] is True
    finally:
        conn.close()
