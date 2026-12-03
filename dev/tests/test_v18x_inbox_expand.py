"""v1.8x #211: explicit inbox-cursor shadow table."""
from __future__ import annotations

from anvil.db import connect
from anvil.db.v18x_inbox import shadow_inbox_cursor
from anvil.services import agent_inbox
from anvil.util import now_iso


def _conn(tmp_path):
    c = connect(str(tmp_path / "inbox.db"))
    c.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','inbox','todo',?,?)", (now_iso(), now_iso()))
    c.commit()
    return c


def test_cursor_scopes_and_monotonic_upsert(tmp_path):
    conn = _conn(tmp_path)
    try:
        task_id = shadow_inbox_cursor(
            conn, role_slug="dev", task_id="T1", last_activity_id=3,
            updated_at=now_iso())
        cycle_id = shadow_inbox_cursor(
            conn, role_slug="dev", task_id="T1", cycle_key="C1",
            last_activity_id=5, updated_at=now_iso())
        shadow_inbox_cursor(
            conn, role_slug="dev", task_id="T1", cycle_key="C1",
            last_activity_id=2, updated_at=now_iso())
        rows = {row["cursor_id"]: row for row in conn.execute(
            "SELECT * FROM context_inbox_cursors")}
        assert rows[task_id]["scope"] == "task"
        assert rows[cycle_id]["scope"] == "cycle"
        assert rows[cycle_id]["last_activity_id"] == 5
    finally:
        conn.close()


def test_commit_shadows_task_and_cycle_cursors(tmp_path):
    conn = _conn(tmp_path)
    try:
        agent_inbox.commit(conn, "dev", "T1", 4)
        agent_inbox.commit(conn, "dev", "T1", 7, cycle_key="C1")
        old = {
            (row["task_id"], row["cycle_key"]): row["last_activity_id"]
            for row in conn.execute(
                "SELECT task_id, cycle_key, last_activity_id "
                "FROM role_inbox_cursors WHERE role_slug='dev'")
        }
        assert old[("T1", "")] == 4
        assert old[("T1", "C1")] == 7
        new = {
            (row["scope"], row["cycle_key"]): row["last_activity_id"]
            for row in conn.execute(
                "SELECT scope, cycle_key, last_activity_id "
                "FROM context_inbox_cursors WHERE role_slug='dev'")
        }
        assert new[("task", None)] == 4
        assert new[("cycle", "C1")] == 7
    finally:
        conn.close()
