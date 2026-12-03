"""v1.8x #210: explicit context-slot shadow table."""
from __future__ import annotations

from anvil.db import connect
from anvil.db.v18x_context import shadow_context_clear, shadow_context_slot
from anvil.util import now_iso


def _slot(conn, **overrides):
    now = now_iso()
    values = {
        "role_slug": "developer",
        "task_id": "T1",
        "slice_id": "S1",
        "stage": "work",
        "cycle_key": "C1",
        "session_id": "sess-1",
        "runtime_id": "claude-code",
        "cwd": "/tmp/ws",
        "model_id": "model-a",
        "status": "idle",
        "context_tokens": 10,
        "last_seen_activity_id": 3,
        "last_active_at": now,
        "created_at": now,
        "updated_at": now,
    }
    values.update(overrides)
    return shadow_context_slot(conn, **values)


def test_slice_task_global_scopes(tmp_path):
    conn = connect(str(tmp_path / "ctx.db"))
    try:
        slice_id = _slot(conn)
        task_id = _slot(conn, slice_id=None, stage="planning")
        global_id = _slot(conn, task_id=None, slice_id=None, stage=None)
        rows = {
            row["slot_id"]: row for row in conn.execute(
                "SELECT * FROM context_slots")
        }
        assert rows[slice_id]["scope"] == "slice"
        assert rows[slice_id]["slice_id"] == "S1"
        assert rows[task_id]["scope"] == "task"
        assert rows[task_id]["stage"] == "planning"
        assert rows[global_id]["scope"] == "global"
        assert rows[global_id]["task_id"] is None
    finally:
        conn.close()


def test_upsert_updates_session_and_resume_fields(tmp_path):
    conn = connect(str(tmp_path / "ctx.db"))
    try:
        slot_id = _slot(conn)
        _slot(conn, session_id="sess-2", status="busy",
              context_tokens=99, last_seen_activity_id=7)
        rows = conn.execute(
            "SELECT * FROM context_slots WHERE slot_id=?", (slot_id,)).fetchall()
        assert len(rows) == 1
        row = rows[0]
        assert row["session_id"] == "sess-2"
        assert row["status"] == "busy"
        assert row["context_tokens"] == 99
        assert row["last_seen_activity_id"] == 7
        assert row["runtime_id"] == "claude-code"
        assert row["cwd"] == "/tmp/ws"
        assert row["model_id"] == "model-a"
    finally:
        conn.close()


def test_clear_slice_task_and_all(tmp_path):
    conn = connect(str(tmp_path / "ctx.db"))
    try:
        slice_id = _slot(conn)
        task_id = _slot(conn, slice_id=None, stage="planning")
        shadow_context_clear(
            conn, role_slug="developer", task_id="T1", slice_id="S1",
            stage="work")
        assert conn.execute(
            "SELECT 1 FROM context_slots WHERE slot_id=?", (slice_id,)
        ).fetchone() is None
        assert conn.execute(
            "SELECT 1 FROM context_slots WHERE slot_id=?", (task_id,)
        ).fetchone() is not None
        shadow_context_clear(conn, role_slug="developer", task_id="T1",
                             all_slices=True)
        assert conn.execute("SELECT COUNT(*) FROM context_slots").fetchone()[0] == 0
    finally:
        conn.close()
