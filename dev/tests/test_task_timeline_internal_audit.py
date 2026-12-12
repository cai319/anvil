"""Task conversation must not expose routine HumanTodo lifecycle audits.

The inbox sync refreshes open todos (and can emit ``human_todo.updated`` in
bursts). Those are governance mechanics, not conversation events; the actual
decision/mention already has its own audit/activity row.
"""
from __future__ import annotations

from anvil import db
from anvil.services import ledger
from anvil.services import tasks as tasks_service
from anvil.util import now_iso


def test_human_todo_audits_are_not_conversation_events(tmp_path):
    conn = db.connect(str(tmp_path / "timeline.db"))
    try:
        conn.execute(
            "INSERT INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES (?,?,?,?,?)",
            ("T-1", "无意义通知复现", "in_progress", now_iso(), now_iso()))
        for action in ("human_todo.created", "human_todo.updated"):
            ledger.emit_audit(
                conn, role_slug="human", task_id="T-1", action=action,
                payload={"object_type": "mention"}, now=now_iso())
        ledger.emit_audit(
            conn, role_slug="human", task_id="T-1", action="task.comment",
            payload={"text": "真正的对话"}, now=now_iso())
        conn.commit()

        timeline = tasks_service.timeline(conn, "T-1")
        kinds = [entry["kind"] for entry in timeline]

        assert "human_todo.created" not in kinds
        assert "human_todo.updated" not in kinds
        assert "task.comment" in kinds
    finally:
        conn.close()
