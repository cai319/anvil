"""Offline v5 reconciliation must not rewrite ambiguous execution coordinates."""
from __future__ import annotations

import json

import pytest

from anvil.db import connect
from anvil.services import roles, workflow
from scripts.v189_tasks import inspect_tasks


@pytest.fixture
def db(tmp_path):
    conn = connect(str(tmp_path / "upgrade.db"))
    conn.execute("INSERT INTO tasks(id,title,status,created_at,updated_at) "
                 "VALUES ('T','private title','todo','now','now')")
    conn.commit()
    try:
        yield conn
    finally:
        conn.close()


def test_fill_only_missing_and_leave_commit_to_caller(db):
    db.executemany("INSERT INTO activities (task_id,kind,created_at,slice_key,cycle_key) "
                   "VALUES ('T','note','now',?,?)",
                   [('a', None), ('b', ''), ('c', 'c'), ('d', 'private key')])
    db.commit()
    before = db.total_changes
    dry = inspect_tasks(db, apply=False)
    assert db.total_changes == before
    assert dry["repairable_count"] == 2
    assert dry["review_count"] == 1
    assert "private" not in json.dumps(dry)
    with pytest.raises(ValueError, match="transaction"):
        inspect_tasks(db, apply=True)
    db.execute("BEGIN")
    report = inspect_tasks(db, apply=True)
    assert report["repaired_count"] == 2
    assert report["tables"]["activities"] == {
        "mirror_repaired": 2, "mirror_equal": 1, "mirror_conflict": 1}
    assert [r[0] for r in db.execute(
        "SELECT cycle_key FROM activities ORDER BY id")] == ["a", "b", "c", "private key"]
    assert inspect_tasks(db, apply=True)["repaired_count"] == 0
    db.rollback()
    assert inspect_tasks(db, apply=False) == dry


def test_session_slice_and_read_watermark_are_not_cycle_mirrors(db):
    db.execute("INSERT INTO role_task_sessions(role_slug,task_key,task_id,slice_key,"
               "slice_id,cycle_key,created_at,updated_at) VALUES "
               "('dev','private','T','step','step','cycle','now','now')")
    db.executemany("INSERT INTO role_inbox_cursors(role_slug,task_id,slice_key,cycle_key,"
                   "last_activity_id,updated_at) VALUES ('dev','T',?,?,?,'now')",
                   [("cycle", "", 17), (None, "cycle", 22)])
    before = db.total_changes
    result = inspect_tasks(db, apply=True)
    assert db.total_changes == before
    assert result["tasks"] == [{
        "task_id": "T", "status": "review",
        "reasons": {"session_slice": 1, "cursor_collision": 1}}]


def test_preserve_reviewers_and_unresolved_ledger(db):
    roles.create(db, slug="developer", display_name="dev", definition={})
    db.executemany("INSERT INTO task_reviewers(task_id,role_slug,added_at) "
                   "VALUES ('T',?,'now')", [("developer",), ("missing",)])
    db.execute("INSERT INTO events(ts,event_type,task_id,slice_key) "
               "VALUES ('now','custom','T','private coordinate')")
    before = db.total_changes
    report = inspect_tasks(db, apply=True)
    assert db.total_changes == before
    assert report["tables"]["task_reviewers"] == {
        "reviewer_preserved": 1, "reviewer_unresolved": 1}
    assert report["tasks"][0]["reasons"]["events_legacy_coordinate"] == 1
    assert "private" not in json.dumps(report)


def test_reconcile_both_directions_including_unknown_workflows(db):
    roles.create(db, slug="developer", display_name="dev", definition={})
    workflow.create_workflow(db, "T", {"steps": [{
        "id": "S", "title": "private", "role": "developer",
        "acceptance": ["done"], "depends_on": [],
    }]})
    assert inspect_tasks(db, apply=False)["tables"]["workflow_steps"] == {
        "step_checked": 1}
    db.execute("UPDATE workflow_slices SET workflow_id='orphan'")
    before = db.total_changes
    result = inspect_tasks(db, apply=True)
    assert db.total_changes == before
    assert result["unowned_workflows"] == [{"workflow_id": "orphan", "steps": 0, "slices": 1}]
    assert result["review_count"] == 2
    assert result["tables"]["workflow_steps"] == {
        "step_checked": 1, "extra_in_shadow": 1,
        "missing_in_shadow": 1, "workflow_unowned": 1}


def test_failed_slice_cleanup_does_not_delete_workflow(db):
    import sqlite3
    from anvil.services import tasks

    roles.create(db, slug="developer", display_name="dev", definition={})
    workflow.create_workflow(db, "T", {"steps": [{
        "id": "S", "title": "work", "role": "developer",
        "acceptance": ["done"], "depends_on": [],
    }]})
    db.execute("""CREATE TRIGGER fail_cleanup BEFORE DELETE ON workflow_slices
                  BEGIN SELECT RAISE(ABORT, 'cleanup blocked'); END""")
    db.commit()
    with pytest.raises(sqlite3.IntegrityError, match="cleanup blocked"), db:
        tasks.delete(db, "T", role="human", manager=object())
    assert db.execute("SELECT count(*) FROM workflows").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM workflow_steps").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM workflow_slices").fetchone()[0] == 1


def test_event_proof_cannot_cross_tasks_or_workflows(db):
    db.execute("INSERT INTO runs (id,role_slug,task_id,status,started_at,cycle_key) "
               "VALUES ('R','dev','T','completed','now','verify')")
    db.executemany("INSERT INTO events(ts,event_type,task_id,run_id,slice_key,workflow_id) "
                   "VALUES ('now','custom',?,'R','verify',?)",
                   [('T', None), ('missing', None), ('T', 'deleted')])
    db.execute("INSERT INTO events(ts,event_type,task_id,run_id,slice_key,execution_no) "
               "VALUES ('now','custom','T','R','verify',10)")
    report = inspect_tasks(db, apply=False)
    assert report["tables"]["events"] == {
        "events_confirmed_by_run": 1, "events_legacy_coordinate": 3}
    assert report["unowned_sources"]["events"] == {"workflows": 1, "rows": 1}
    assert report["missing_task_ids"] == ["missing"]
    assert report["review_count"] >= 2
