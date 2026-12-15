"""Historical repair for shadow-only rework escalations.

A failed step with ``failure_reason='rework_escalated'`` must have exactly one
open ``l1_gate`` ``rework_escalation`` HumanTodo. Older builds only wrote a
``hitl.rework_escalation_shadow`` audit row. The repair entry is idempotent,
dry-run first, and never writes shadow rows.
"""
from __future__ import annotations

import json

import pytest

from anvil.db import connect
from anvil.services import human_todos, rework_closure
from anvil.services.human_todos import HumanTodoState
from anvil.util import now_iso


OLD = "2020-01-01T00:00:00+00:00"


def _shadow_count(conn) -> int:
    return int(conn.execute(
        "SELECT COUNT(*) AS n FROM audit "
        "WHERE action='hitl.rework_escalation_shadow'").fetchone()["n"])


def _seed_task(conn, tid="T-1"):
    conn.execute(
        "INSERT INTO tasks (id, title, status, scope_paths_json, "
        "acceptance_json, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
        (tid, "任务", "in_progress", "[]", "[]", OLD, OLD))
    conn.commit()


def _seed_workflow(conn, wid="W-1", tid="T-1"):
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?)",
        (wid, tid, json.dumps({"steps": []}), "running", OLD, OLD))
    conn.commit()


def _seed_step(conn, wid="W-1", step_id="S1", *, status="failed",
               failure_reason="rework_escalated", rework_count=2,
               role="dev", title="实现步骤"):
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "status, failure_reason, rework_count, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (wid, step_id, title, role, status, failure_reason, rework_count, OLD))
    conn.commit()


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "rework-backfill.db"))
    try:
        _seed_task(c)
        _seed_workflow(c)
        _seed_step(c)
        yield c
    finally:
        c.close()


def test_dry_run_lists_candidates_without_writing(conn):
    report = rework_closure.backfill_step_escalations(conn, apply=False)

    assert report["dry_run"] is True
    assert report["applied"] == 0
    assert [(item["workflow_id"], item["step_id"])
            for item in report["candidates"]] == [("W-1", "S1")]
    assert human_todos.list_open(conn) == []
    assert _shadow_count(conn) == 0


def test_apply_creates_one_gate_todo_and_is_idempotent(conn):
    report = rework_closure.backfill_step_escalations(conn, apply=True)

    assert report["dry_run"] is False
    assert report["applied"] == 1
    open_todos = human_todos.list_open(conn, kinds=["l1_gate"])
    assert len(open_todos) == 1
    todo = open_todos[0]
    assert todo.object_type == "workflow_step"
    assert todo.object_id == "W-1:S1"
    assert todo.action == "rework_escalation"
    assert todo.source == "rework_escalation"
    assert todo.context["workflow_id"] == "W-1"
    assert todo.context["step_id"] == "S1"
    assert todo.context["rework_count"] == 2
    assert _shadow_count(conn) == 0
    actions = [row["action"] for row in conn.execute(
        "SELECT action FROM audit ORDER BY id")]
    assert "rework.escalation_backfilled" in actions

    second = rework_closure.backfill_step_escalations(conn, apply=True)
    assert second["applied"] == 0
    assert second["candidates"] == []
    count = conn.execute(
        "SELECT COUNT(*) AS n FROM human_todos "
        "WHERE action='rework_escalation'").fetchone()["n"]
    assert count == 1
    assert _shadow_count(conn) == 0


def test_missing_escalation_lists_only_failed_escalated_steps_without_open_todo(conn):
    human_todos.upsert(
        conn, "workflow_step", "W-1:S1", "rework_escalation", "l1_gate",
        source="rework_escalation", blocking=True, title="已有",
        context={}, task_id="T-1")
    _seed_step(conn, "W-1", "S2", failure_reason="agent_error", status="failed")
    _seed_step(conn, "W-1", "S3", failure_reason="rework_escalated",
               status="approved")

    report = rework_closure.backfill_step_escalations(conn, apply=True)

    assert report["candidates"] == []
    assert report["applied"] == 0
    assert len(human_todos.list_open(conn)) == 1


def test_resolved_escalation_is_repaired_by_reopening(conn):
    todo = human_todos.upsert(
        conn, "workflow_step", "W-1:S1", "rework_escalation", "l1_gate",
        source="rework_escalation", blocking=True, title="旧",
        context={}, task_id="T-1")
    human_todos.resolve(conn, todo.id, by="human", note="old")

    report = rework_closure.backfill_step_escalations(conn, apply=True)

    assert report["applied"] == 1
    refreshed = human_todos.get(conn, todo.id)
    assert refreshed.state is HumanTodoState.OPEN
    assert _shadow_count(conn) == 0


def test_script_dry_run_then_apply(tmp_path, capsys):
    from scripts import backfill_rework_escalations as script

    db_path = str(tmp_path / "script.db")
    conn = connect(db_path)
    try:
        _seed_task(conn)
        _seed_workflow(conn)
        _seed_step(conn)
    finally:
        conn.close()

    assert script.main(["--db", db_path]) == 0
    out = capsys.readouterr().out
    assert "W-1" in out and "S1" in out
    conn = connect(db_path)
    try:
        assert human_todos.list_open(conn) == []
    finally:
        conn.close()

    assert script.main(["--db", db_path, "--apply"]) == 0
    capsys.readouterr()
    conn = connect(db_path)
    try:
        assert len(human_todos.list_open(conn, kinds=["l1_gate"])) == 1
        assert _shadow_count(conn) == 0
    finally:
        conn.close()

    assert script.main(["--db", db_path, "--apply"]) == 0
    out = capsys.readouterr().out
    assert "applied 0" in out
