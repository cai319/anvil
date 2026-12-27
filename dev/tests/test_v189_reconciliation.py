"""#513: correlate old coordinates without editing or replaying history."""
from contextlib import closing
import json

import pytest

from anvil.db import connect
from anvil.db.v18x_expand import ensure_slice_from_step
from scripts.v189_tasks import inspect_tasks


@pytest.fixture
def db(tmp_path):
    with closing(connect(str(tmp_path / "offline.db"))) as conn:
        conn.execute("INSERT INTO tasks(id,title,status,created_at,updated_at) "
                     "VALUES ('T','task','todo','now','now')")
        conn.execute("INSERT INTO workflows(id,task_id,definition_json,created_at,updated_at) "
                     "VALUES ('W','T','{}','now','now')")
        for step in ("A", "B"):
            conn.execute("INSERT INTO workflow_steps(workflow_id,step_id,title,role_slug,"
                         "cycle_key,slice_kind,loop_id,updated_at) "
                         "VALUES ('W',?,'step','dev','C','loop_body','L','now')", (step,))
            ensure_slice_from_step(conn, "W", step)
        conn.commit()
        yield conn


def test_shared_cycle_does_not_prove_an_event_belongs_to_the_run(db):
    db.execute("ALTER TABLE runs ADD COLUMN cycle_id TEXT")
    db.execute("INSERT INTO runs(id,role_slug,task_id,workflow_id,step_id,cycle_key) "
               "VALUES ('R','dev','T','W','A','C')")
    db.executemany("INSERT INTO events(ts,event_type,task_id,workflow_id,run_id,"
                   "slice_key,slice_id,step_id) VALUES ('now','custom','T','W','R','C',?,?)",
                   [("A", "A"), ("B", "B"), ("A", "B"), (None, "B"), (None, "A")])
    db.execute("INSERT INTO events(ts,event_type,task_id,run_id,slice_key) "
               "VALUES ('now','custom','T','R','C')")
    assert inspect_tasks(db, apply=False)["tables"]["events"] == {
        "events_confirmed_by_slice": 1, "events_confirmed_by_run": 2,
        "events_legacy_coordinate": 3}
    db.execute("UPDATE runs SET cycle_id='other'")
    assert inspect_tasks(db, apply=False)["tables"]["events"] == {"events_legacy_coordinate": 6}


def test_nullable_step_cannot_hide_an_event_mismatch(db):
    # Model an imported schema without the current NOT NULL constraint.
    db.execute("CREATE TEMP TABLE workflow_slices AS SELECT * FROM main.workflow_slices")
    db.execute("UPDATE workflow_slices SET step_id=NULL WHERE slice_id='A'")
    db.executemany("INSERT INTO events(ts,event_type,task_id,workflow_id,"
                   "slice_key,slice_id,step_id) VALUES ('now','custom','T','W','C','A',?)",
                   [("A",), ("B",)])
    result = inspect_tasks(db, apply=False)
    assert result["tables"]["events"] == {"events_confirmed_by_slice": 1,
                                          "events_legacy_coordinate": 1}
    assert result["review_count"] == 1


def test_missing_run_and_reused_task_are_not_proof_of_external_delivery(db):
    db.executemany("INSERT INTO audit(task_id,action,created_at) VALUES (?,'delete','now')",
                   [("gone",), ("T",), ("T",)])
    db.executemany("INSERT INTO run_deliveries(run_id,role_slug,task_id,slice_key,"
                   "status,enqueued_at,updated_at,delivered_at) "
                   "VALUES ('private-run','dev',?,?,'delivered','now','now','now')",
                   [("gone", "C"), ("T", None)])
    db.execute("INSERT INTO activities(task_id,kind,created_at,slice_key) "
               "VALUES ('T','note','now','C')")
    before = db.total_changes
    result = inspect_tasks(db, apply=True)
    assert db.total_changes == before
    assert result["tables"]["run_deliveries"] == {"run_deliveries_legacy_coordinate": 1}
    assert result["reconciliation"] == {
        "delivery_missing_run": 2, "delivery_missing_run_with_legacy_key": 1,
        "missing_task_with_delete_audit": 1, "task_id_reuse_risk": 1}
    overlap = {row["task_id"]: row["reasons"].get("delivery_missing_run_with_legacy_key", 0)
               for row in result["tasks"]}
    assert overlap == {"gone": 1, "T": 0}
    assert result["review_count"] == 2
    assert result["missing_task_ids"] == ["gone"]
    assert "private-run" not in json.dumps(result)


def test_ledger_scope_is_corroboration_only_even_for_a_matching_cycle(db):
    # check_ledger.run_id identifies a check job, not an agent Run.
    db.executemany("INSERT INTO check_ledger(record_type,task_id,workflow_id,execution_no,"
                   "step_id,scope_step_id,slice_key,run_id,created_at) "
                   "VALUES ('run','T','W',?,'A',?,?,'job-'||?,'now')",
                   [(1, "A", "C", 1), (1, "B", "C", 2), (2, "A", "C", 3), (1, "A", "D", 4)])
    before = db.total_changes
    result = inspect_tasks(db, apply=True)
    assert db.total_changes == before
    assert result["tables"]["check_ledger"] == {"check_ledger_legacy_coordinate": 4}
    assert result["reconciliation"] == {"check_scope_matched": 1, "check_scope_unresolved": 3}
    assert result["review_count"] == 1


def test_orphan_workflow_and_reused_ids_do_not_authorize_mirror_repairs(db):
    db.execute("INSERT INTO workflows(id,task_id,definition_json,created_at,updated_at) "
               "VALUES ('detached','missing','{}','now','now')")
    db.execute("INSERT INTO tasks(id,title,status,created_at,updated_at) "
               "VALUES ('U','new','todo','now','now')")
    db.execute("INSERT INTO audit(task_id,action,created_at) VALUES ('T','delete','now')")
    db.executemany("INSERT INTO activities(task_id,kind,created_at,slice_key) "
                   "VALUES (?,'note','now','C')", [("T",), ("U",), ("former",)])
    result = inspect_tasks(db, apply=True)
    assert result["tables"]["activities"] == {"mirror_repaired": 1, "mirror_owner_unresolved": 2}
    assert result["missing_task_ids"] == ["former", "missing"]
    assert result["review_count"] == 3
    assert [r[0] for r in db.execute("SELECT task_id FROM activities WHERE cycle_key='C'")] == ["U"]
