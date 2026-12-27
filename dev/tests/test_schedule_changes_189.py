"""R04/R05. Real transactions and scheduler, isolated from live agents."""
import sqlite3
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from anvil import config, db, scheduler
from anvil.services import roles, runs, workflow, workflow_state
from tests.runtime_model.fakes import FakeOrchestrator
from tests.runtime_model.harness import _stub_config
from tests.test_workflow import WF
from tests.test_workflow_snapshot_map import _starter, _task


@pytest.fixture
def fleet(tmp_path, monkeypatch):
    path = tmp_path / "schedule.db"
    _stub_config(monkeypatch, tmp_path / "data", path)
    conn = db.connect(str(path))
    sched = scheduler.Scheduler(str(path), FakeOrchestrator(), daemon=None)
    try:
        for role in ("developer", "tester"):
            roles.create(conn, slug=role, display_name=role, definition={})
        ids = []
        for i in range(4):
            task, role = f"T{i}", f"pm{i}"
            _task(conn, task)
            roles.create(conn, slug=role, display_name=role, definition={})
            definition = deepcopy(WF)
            definition["steps"][0]["role"] = role
            wid = workflow.create_workflow(conn, task, definition)["id"]
            ids.append(wid)
            workflow.advance(conn, wid, starter=_starter(conn, wid))
            rid = conn.execute("SELECT id FROM runs WHERE workflow_id=?", (wid,)).fetchone()[0]
            runs.set_status(conn, rid, "running", from_statuses=("created",))
            workflow.submit_step(conn, wid, "S1", role, "ready", run_id=rid)
        yield conn, sched, sorted(ids)
    finally:
        conn.close()


def _tick(sched):
    with patch.object(workflow, "advance", wraps=workflow.advance) as advance:
        sched.tick_once()
        assert sched.last_tick_metrics["phase_failures"] == 0
        return [call.args[1] for call in advance.call_args_list]


def test_bounded_rotation_and_immediate_cross_connection_approval(fleet):
    conn, sched, ids = fleet
    assert sorted(_tick(sched)) == ids
    assert sorted(wid for _ in ids for wid in _tick(sched)) == ids
    assert not sched.orchestrator.pumps
    assert conn.execute("SELECT count(*) FROM runs").fetchone()[0] == 4
    # Even outside the sweep slot the next tick must see committed approval.
    workflow.review_step(conn, ids[-1], "S1", approve=True)
    assert ids[-1] in _tick(sched)
    wf = workflow.get_workflow(conn, ids[-1])
    assert [s["status"] for s in wf["steps"]] == [
        "approved", "running", "running", "pending"]
    assert conn.execute("SELECT count(*) FROM runs").fetchone()[0] == 6
    fresh = scheduler.Scheduler(sched.db_path, sched.orchestrator, daemon=None)
    assert sorted(_tick(fresh)) == ids


def test_business_and_marker_rollback_together(fleet):
    conn, sched, ids = fleet
    wid = ids[-1]

    def token():
        return conn.execute("SELECT version FROM workflow_schedule WHERE workflow_id=?",
                            (wid,)).fetchone()[0]

    old = token()
    stamp = (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat()
    workflow_state.update_step_fields(conn, wid, "S2", {"next_retry_at": stamp})
    assert old != token()
    conn.rollback()
    assert old == token()
    conn.execute("CREATE TEMP TRIGGER fail_marker BEFORE UPDATE ON workflow_schedule "
                 "BEGIN SELECT RAISE(ABORT,'injected marker failure'); END")
    with pytest.raises(sqlite3.IntegrityError, match="injected marker failure"):
        conn.execute("UPDATE workflow_slices SET next_retry_at=? "
                     "WHERE workflow_id=? AND slice_id='S2'", (stamp, wid))
    assert old == token()
    assert conn.execute("SELECT next_retry_at FROM workflow_slices WHERE workflow_id=? "
                        "AND slice_id='S2'", (wid,)).fetchone()[0] is None


def test_observe_never_consumes_a_later_approval(fleet):
    conn, sched, ids = fleet
    original = workflow.advance

    def raced(worker, wid, **kw):
        result = original(worker, wid, **kw)
        if wid == ids[-1]:
            workflow.review_step(conn, wid, "S1", approve=True)
        return result

    with patch.object(workflow, "advance", side_effect=raced):
        sched.tick_once()
    assert ids[-1] in _tick(sched)
    assert [s["status"] for s in workflow.get_workflow(conn, ids[-1])["steps"]] == [
        "approved", "running", "running", "pending"]


def test_retry_uses_earliest_instant_and_updated_deadline(fleet):
    conn, sched, ids = fleet
    wid = ids[-1]
    early = datetime.now(timezone.utc) + timedelta(hours=2)
    late = early + timedelta(hours=1)
    for sid, stamp in (("S2", late), ("S3", early.astimezone(timezone(timedelta(hours=8))))):
        workflow_state.update_step_fields(conn, wid, sid, {"next_retry_at": stamp.isoformat()})
    conn.commit()
    _tick(sched)
    choose = sched._workflow_candidates.select
    assert wid not in {r["id"] for r in choose(conn, early - timedelta(microseconds=1))}
    assert wid in {r["id"] for r in choose(conn, early)}
    _tick(sched)
    workflow_state.update_step_fields(conn, wid, "S2", {"next_retry_at": None})
    conn.commit()
    assert wid in _tick(sched)


def test_sweep_recovers_lost_notification_despite_continuous_traffic(fleet):
    conn, sched, ids = fleet
    _tick(sched)
    wid = ids[-1]
    before = conn.execute("SELECT version FROM workflow_schedule WHERE workflow_id=?",
                          (wid,)).fetchone()[0]
    workflow.review_step(conn, wid, "S1", approve=True)
    # Simulate an out-of-band restore of an obsolete marker.
    conn.execute("UPDATE workflow_schedule SET version=? WHERE workflow_id=?", (before, wid))
    for i in range(len(ids)):
        conn.execute("UPDATE workflow_steps SET title=title WHERE workflow_id=?", (ids[0],))
        conn.commit()
        selected = _tick(sched)
        assert ids[0] in selected
        if wid in selected:
            break
    assert 0 < i < len(ids)
    assert conn.execute("SELECT count(*) FROM runs WHERE workflow_id=?", (wid,)).fetchone()[0] == 3


def test_busy_lock_and_error_retry_without_starving_other_workflows(fleet):
    _, sched, ids = fleet
    original = workflow.advance

    def unavailable(conn, wid, **kw):
        if wid == ids[0]:
            return {"busy": True}
        if wid == ids[-1]:
            raise sqlite3.OperationalError("injected")
        return original(conn, wid, **kw)

    with patch.object(workflow, "advance", side_effect=unavailable):
        sched.tick_once()
    retry = _tick(sched)
    assert set(retry) == {ids[0], ids[1], ids[-1]} and retry[-1] == ids[0]
    assert _tick(sched) == [ids[2]]


@pytest.mark.parametrize("mode", ["shadow", "legacy"])
def test_rollback_modes_do_not_reuse_plan_results(fleet, monkeypatch, mode):
    _, sched, ids = fleet
    _tick(sched)
    monkeypatch.setattr(config, "SCHEDULER_DISPATCH_MODE", mode)
    assert sorted(_tick(sched)) == ids
    monkeypatch.setattr(config, "SCHEDULER_DISPATCH_MODE", "plan")
    assert sorted(_tick(sched)) == ids


def test_capacity_changes_need_no_graph_write(fleet):
    conn, sched, ids = fleet
    for wid in ids[-2:]:
        workflow.review_step(conn, wid, "S1", approve=True)
    _tick(sched)
    blocked, = [wid for wid in ids[-2:] if conn.execute(
        "SELECT count(*) FROM runs WHERE workflow_id=?", (wid,)).fetchone()[0] == 1]
    assert blocked in _tick(sched)


def test_graph_edits_and_missing_versions_do_not_sleep(fleet):
    conn, sched, ids = fleet
    _tick(sched)
    wid = ids[-1]
    conn.execute("INSERT INTO cycles (cycle_id, workflow_id, loop_item_id, cycle_key, "
                 "title, split_plan_id, created_at) VALUES ('c',?,'l','a','A','s','t')", (wid,))
    conn.commit()
    assert wid in _tick(sched)
    assert conn.execute("UPDATE work_item_edges SET policy_json='{}' WHERE workflow_id=? "
                        "AND source_id='S1' AND target_id='S2'", (wid,)).rowcount == 1
    conn.commit()
    assert wid in _tick(sched)
    conn.execute("DELETE FROM workflow_schedule WHERE workflow_id=?", (wid,))
    conn.commit()
    assert wid in _tick(sched)
    assert wid in _tick(sched)


def test_quiet_result_cannot_hide_dynamic_waits_or_side_effects(fleet):
    conn, sched, ids = fleet
    now = datetime.now(timezone.utc)
    selector = sched._workflow_candidates
    rows = selector.select(conn, now)
    row = next(r for r in rows if r["id"] == ids[-1])
    summary = dict(pending_count=1, blocked_count=1, blocked_by_reason={"dependency": 1})
    for extra in ({"deferred": ["external check"]}, {"waiting_human": ["S2"]},
                  {"skipped": ["S2"]}, {"failed": ["S2"]}, {"started": ["S2"]},
                  {"shadow": {}}, {"done": True}):
        selector.observe(conn, row, {"plan_summary": summary, **extra})
        assert len(selector.select(conn, now)) == len(ids)
    for reason in ("role_busy", "runtime_busy", "budget", "awaiting_human", "unknown"):
        summary["blocked_by_reason"] = {reason: 1}
        selector.observe(conn, row, {"plan_summary": summary})
        assert len(selector.select(conn, now)) == len(ids)


def test_only_unchanged_flat_producers_wait_for_maintenance(fleet, monkeypatch):
    from anvil.services import evidence_remediation as remed

    conn, sched, ids = fleet
    clock = [1.0]
    sched._monotonic = lambda: clock[0]
    sched.slow_phase_interval = 15
    calls = []
    original = remed._scan_candidates

    def record(c, wid, task_id):
        calls.append(wid)
        return original(c, wid, task_id)

    monkeypatch.setattr(remed, "_scan_candidates", record)
    _tick(sched)
    assert sorted(calls) == ids
    calls.clear()
    _tick(sched)
    assert calls == []
    # A graph edit invalidates only that workflow, even when the clock is frozen.
    conn.execute("UPDATE workflow_slices SET title='updated' WHERE workflow_id=? "
                 "AND slice_id='S2'", (ids[0],))
    conn.commit()
    _tick(sched)
    assert calls == [ids[0]]
    calls.clear()
    clock[0] += 15
    _tick(sched)
    assert sorted(calls) == ids
    calls.clear()
    # Explicit repair requests must never depend on an in-process scheduler.
    remed.scan_workflows(conn, workflow_ids=[ids[1]])
    assert calls == [ids[1]]


def test_step_failure_card_forces_reconciliation_with_no_graph_edit(fleet):
    from anvil.services import evidence_remediation as remed
    conn, sched, ids = fleet
    sched._monotonic = lambda: 0
    _tick(sched)
    conn.execute("INSERT INTO human_todos(id,object_type,object_id,action,kind,"
                 "created_at,updated_at,source,context) VALUES "
                 "('card','workflow_step','test','retry','l3_ops','t','t',"
                 "'step_failure',json_object('workflow_id',?))", (ids[0],))
    conn.commit()
    with patch.object(remed, "_reconcile_context_failure_cards",
                      wraps=remed._reconcile_context_failure_cards) as check:
        _tick(sched)
    assert [c.args[1] for c in check.call_args_list] == [ids[0]]


def test_sweep_slot_cannot_be_stolen_by_new_ids_between_cursor_and_tail(fleet):
    conn, sched, ids = fleet
    selector = sched._workflow_candidates
    now = datetime.now(timezone.utc)
    quiet = {"plan_summary": {"pending_count": 1, "blocked_count": 1,
                              "blocked_by_reason": {"dependency": 1}}}

    def observe():
        selected = selector.select(conn, now)
        for row in selected:
            selector.observe(conn, row, quiet)
        return {row["id"] for row in selected}

    assert observe() == set(ids)
    visited = set()
    for i in range(len(ids)):
        # Every new id sorts before the original second id and after the
        # preceding arrival. New work must run without consuming sweep slots.
        arrival = f"{ids[0]}-{i}"
        _task(conn, arrival)
        conn.execute("INSERT INTO workflows(id,task_id,definition_json,status,created_at,updated_at) "
                     "VALUES (?, ?, '{}', 'running', 't', 't')", (arrival, arrival))
        conn.commit()
        selected = observe()
        assert arrival in selected
        visited.update(selected)
    assert set(ids[1:]) <= visited
