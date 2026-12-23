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


def _flat_slice(db):
    roles.create(db, slug="developer", display_name="dev", definition={})
    result = workflow.create_workflow(db, "T", {"steps": [{
        "id": "S", "title": "work", "role": "developer",
        "acceptance": ["done"], "depends_on": [],
    }]})
    return result["id"]


def test_closed_delivery_requires_consistent_run_slice_and_role(db):
    wid = _flat_slice(db)
    for i, (status, role, key) in enumerate([
        ("delivered", "developer", "S"), ("dropped", "developer", "S"),
        ("queued", "developer", "S"), ("delivering", "developer", "S"),
        ("delivered", "other", "S"), ("delivered", "developer", "wrong"),
    ]):
        db.execute("INSERT INTO runs(id,role_slug,task_id,workflow_id,step_id,cycle_key) "
                   "VALUES (?, 'developer','T',?,'S','S')", (str(i), wid))
        db.execute("INSERT INTO run_deliveries(run_id,role_slug,task_id,slice_key,slice_id,"
                   "status,enqueued_at,updated_at) VALUES (?,?,'T',?,'S',?,'now','now')",
                   (str(i), role, key, status))
    db.execute("UPDATE run_deliveries SET delivered_at='now' WHERE status='delivered'")
    db.execute("UPDATE run_deliveries SET dropped_reason='cancelled' WHERE status='dropped'")
    before = db.total_changes
    result = inspect_tasks(db, apply=True)
    assert result["tables"]["run_deliveries"] == {
        "delivery_confirmed_by_run": 2, "run_deliveries_legacy_coordinate": 4}
    assert result["review_count"] == 1
    assert db.total_changes == before
    db.execute("ALTER TABLE runs ADD COLUMN slice_id TEXT")
    db.execute("UPDATE runs SET slice_id='different' WHERE id='0'")
    counts = inspect_tasks(db, apply=False)["tables"]["run_deliveries"]
    assert counts["delivery_confirmed_by_run"] == 1


def test_reaped_event_needs_same_slot_owner_workflow_and_slice(db):
    wid = _flat_slice(db)
    db.execute("INSERT INTO context_slots(slot_id,role_slug,scope,task_id,workflow_id,"
               "slice_id,cycle_key,status,created_at,updated_at) "
               "VALUES ('private-slot','developer','slice','T',?,'S','S','reaped','now','now')",
               (wid,))
    payload = {"slot_id": "private-slot", "role_slug": "developer", "scope": "slice",
               "reason": "ttl_expired"}
    for event, content in [
        ("context_slot.reaped", json.dumps(payload)),
        ("message.mention", json.dumps(payload)),
        ("context_slot.reaped", json.dumps(dict(payload, role_slug="other"))),
        ("context_slot.reaped", json.dumps(dict(payload, reason="other"))),
        ("context_slot.reaped", "broken"),
    ]:
        db.execute("INSERT INTO events(ts,event_type,actor_type,task_id,workflow_id,"
                   "slice_key,payload_json) VALUES ('now',?,'system','T',?,'S',?)",
                   (event, wid, content))
    before = db.total_changes
    result = inspect_tasks(db, apply=True)
    assert result["tables"]["events"] == {
        "events_confirmed_by_slot": 1, "events_legacy_coordinate": 4}
    assert "private-slot" not in json.dumps(result)
    assert db.total_changes == before
    db.execute("UPDATE context_slots SET task_id='other'")
    assert inspect_tasks(db, apply=False)["tables"]["events"] == {"events_legacy_coordinate": 5}


def test_delete_cleans_only_own_step_leases_before_run_binding(db):
    from unittest.mock import Mock

    from anvil.services import leases, tasks

    wid = _flat_slice(db)
    for key in (f"{wid}:S", "other:S"):
        leases.acquire(db, "step", key, holder="developer")
    assert tasks.delete(db, "T", role="human", manager=Mock())
    keys = db.execute("SELECT resource_key FROM leases WHERE resource_type='step'")
    assert [row[0] for row in keys] == ["other:S"]
