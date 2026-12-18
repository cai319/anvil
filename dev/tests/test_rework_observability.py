"""Ticket #496: rework observability + monotonic historical progress.

Public seams only: workflow services (decision/gate/ReworkPacket/retry),
step recovery transitions, read models (slices + execution) and the idempotent
backfill helper.
"""
from __future__ import annotations

import sqlite3

import pytest

from anvil.db import connect
from anvil.db.v18x_rework import backfill_rework_observability
from anvil.services import execution_read_model
from anvil.services import rework
from anvil.services import slices as slices_service
from anvil.services import step_recovery
from anvil.services import workflow as wf_service
from anvil.services import workflow_execution
from anvil.services import workflow_state
from anvil.util import now_iso


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "obs.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,clarification_status,created_at,updated_at) "
        "VALUES ('T1','obs','todo','confirmed',?,?)", (now, now))
    c.commit()
    try:
        yield c
    finally:
        c.close()


def _set(conn, wid, sid, **fields):
    cols = ", ".join(f"{key}=?" for key in fields)
    conn.execute(
        f"UPDATE workflow_slices SET {cols} WHERE workflow_id=? AND slice_id=?",
        (*fields.values(), wid, sid))
    conn.commit()


def _slices(conn, wid):
    body = slices_service.read_model(conn, wid)
    return body, {s["slice_id"]: s for s in body["slices"]}


def _cycles(conn, wid):
    body = slices_service.read_model(conn, wid)
    return body, {c["cycle_key"]: c for c in body["cycles"]}


DECISION_WF = {
    "steps": [
        {"id": "S0", "title": "独立", "role": "dev"},
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "S2", "title": "验证", "role": "qa", "depends_on": ["S1"]},
        {"id": "D1", "title": "决策", "role": "lead", "kind": "decision",
         "depends_on": ["S2"], "on_reject": ["S1", "S2"],
         "max_rework": -1},
    ]
}


def test_decision_reject_marks_shared_round_and_historical_done(conn):
    wf = wf_service.create_workflow(conn, "T1", DECISION_WF)
    wid = wf["id"]
    _set(conn, wid, "S0", status="approved")
    _set(conn, wid, "S1", status="approved")
    # S2 already pending: still part of the rework closure and must record
    # this round/cause rather than being skipped for having no state change.
    _set(conn, wid, "S2", status="pending")
    _set(conn, wid, "D1", status="running")

    before, by_id = _slices(conn, wid)
    assert before["done_count"] == 2
    assert before["ever_done_count"] == 2
    assert by_id["S1"]["ever_done"] is True
    assert by_id["S1"]["rework_in_progress"] is False

    wf_service.decide_step(conn, wid, "D1", "lead", False, "请补证据")
    body, by_id = _slices(conn, wid)

    assert by_id["S0"]["status"] == "approved"
    assert by_id["S0"]["rework_in_progress"] is False
    assert by_id["S0"]["rework_round"] == 0

    for sid, cause in (("S1", "rework_reset"), ("S2", "rework_reset"),
                       ("D1", "rework_decision")):
        row = by_id[sid]
        assert row["status"] == "pending", sid
        assert row["rework_in_progress"] is True, sid
        assert row["last_cause"] == cause, sid
        assert row["rework_round"] == 1, sid

    # Done_count reflects current state; historical count stays monotonic.
    assert body["done_count"] == 1
    assert body["ever_done_count"] == 2
    assert body["rework_in_progress_count"] == 3
    cycles = {c["cycle_key"]: c for c in body["cycles"]}
    assert cycles["S1"]["ever_done_count"] == 1
    assert cycles["D1"]["rework_in_progress_count"] == 1
    assert cycles["D1"]["rework_round"] == 1

    # Re-approving the same Slice restores done_count without inflating history.
    workflow_state.transition_step(
        conn, wid, "S1", "approved", from_statuses=("pending",))
    conn.commit()
    body, by_id = _slices(conn, wid)
    assert body["done_count"] == 2
    assert body["ever_done_count"] == 2
    assert by_id["S1"]["rework_in_progress"] is False
    assert by_id["S1"]["ever_done"] is True


def test_gate_reject_updates_reset_closure_including_already_pending_target(conn):
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "S2", "title": "审核", "role": "qa", "gate": True,
         "depends_on": ["S1"]},
    ]})
    wid = wf["id"]
    _set(conn, wid, "S1", status="pending")
    _set(conn, wid, "S2", status="submitted")

    wf_service.review_step(
        conn, wid, "S2", approve=False, feedback="重做",
        rework_targets=["S1"])

    body, by_id = _slices(conn, wid)
    for sid in ("S1", "S2"):
        row = by_id[sid]
        assert row["status"] == "pending"
        assert row["rework_in_progress"] is True
        assert row["last_cause"] == "rework_reset"
        assert row["rework_round"] == 1
    assert body["rework_in_progress_count"] == 2


def test_rework_reset_pending_target_clears_retry_backoff_state(conn):
    """Pending retry-backoff targets become 返工中, not retrying/retry_backoff."""
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "S2", "title": "审核", "role": "qa", "gate": True,
         "depends_on": ["S1"]},
    ]})
    wid = wf["id"]
    retry_at = "2099-01-01T00:00:00+00:00"
    _set(conn, wid, "S1", status="pending",
         failure_reason="environment", failure_note="retry note",
         recovery_count=2, next_retry_at=retry_at, last_cause="auto_retry")
    _set(conn, wid, "S2", status="submitted")
    before, by_id = _slices(conn, wid)
    assert by_id["S1"]["failure_state"] == "retrying"
    assert by_id["S1"]["blocked_reason"] == "retry_backoff"

    wf_service.review_step(
        conn, wid, "S2", approve=False, feedback="重做",
        rework_targets=["S1"])

    body, by_id = _slices(conn, wid)
    row = by_id["S1"]
    assert row["status"] == "pending"
    assert row["rework_in_progress"] is True
    assert row["last_cause"] == "rework_reset"
    assert row["rework_round"] == 1
    assert row["failure_state"] is None
    assert row["attention_kind"] is None
    assert row["failure_reason"] is None
    assert row["recovery_count"] == 0
    assert row["next_retry_at"] is None
    assert row["blocked_reason"] != "retry_backoff"
    db_row = conn.execute(
        "SELECT failure_note FROM workflow_slices WHERE workflow_id=? "
        "AND slice_id='S1'", (wid,)).fetchone()
    assert db_row["failure_note"] is None
    assert body["rework_in_progress_count"] == 2


def test_rework_packet_targets_share_incremented_round_only_for_targets(conn):
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "S2", "title": "验证", "role": "qa", "depends_on": ["S1"]},
    ]})
    wid = wf["id"]
    _set(conn, wid, "S1", status="approved", ever_done=1)
    _set(conn, wid, "S2", status="approved", ever_done=1)
    task = dict(conn.execute("SELECT * FROM tasks WHERE id='T1'").fetchone())

    rework.create_and_start(
        conn, task, feedback="重做实现", reviewer="human",
        target_slice_id="S1", round=1, start=False)
    _, by_id = _slices(conn, wid)
    assert by_id["S1"]["status"] == "pending"
    assert by_id["S1"]["rework_in_progress"] is True
    assert by_id["S1"]["last_cause"] == "rework_target"
    assert by_id["S1"]["rework_round"] == 1
    assert by_id["S1"]["rework_count"] == 1
    assert by_id["S1"]["feedback"]
    assert by_id["S2"]["rework_in_progress"] is False
    assert by_id["S2"]["rework_round"] == 0

    # Second packet on the same target increments the shared round.
    rework.create_and_start(
        conn, task, feedback="还需再改", reviewer="human",
        target_slice_id="S1", round=2, start=False)
    body, by_id = _slices(conn, wid)
    assert by_id["S1"]["rework_in_progress"] is True
    assert by_id["S1"]["rework_round"] == 2
    assert by_id["S1"]["rework_count"] == 2
    assert by_id["S2"]["rework_round"] == 0
    assert body["ever_done_count"] == 2


@pytest.mark.parametrize("cause,status,kwargs", [
    ("auto_retry", "running", {"retry": step_recovery.RetrySchedule(
        summary="s", failure_reason="environment", recovery_count=1,
        next_retry_at="2026-01-01T00:01:00+00:00")}),
    ("context_remediation", "running", {"retry": step_recovery.RetrySchedule(
        summary="s", failure_reason="context_fit", recovery_count=1,
        next_retry_at="2026-01-01T00:01:00+00:00")}),
    ("failed_auto_retry", "failed", {"retry": step_recovery.RetrySchedule(
        summary="s", failure_reason="environment", recovery_count=1,
        next_retry_at="2026-01-01T00:01:00+00:00")}),
    ("provider_autoheal", "failed", {}),
    ("human_retry", "failed", {}),
    ("closure_reopen", "skipped", {}),
    ("revision_restart", "approved", {}),
])
def test_non_rework_recovery_does_not_set_rework_state_or_round(
        conn, cause, status, kwargs):
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"}]})
    wid = wf["id"]
    _set(conn, wid, "S1", status=status, feedback="历史反馈",
         rework_count=4, rework_round=3, ever_done=1)
    assert step_recovery.requeue_step(
        conn, wid, "S1", cause=cause, now="2026-01-01T00:00:00+00:00",
        **kwargs) is True

    body, by_id = _slices(conn, wid)
    row = by_id["S1"]
    assert row["status"] == "pending"
    assert row["rework_in_progress"] is False
    assert row["rework_round"] == 3
    assert row["last_cause"] == cause
    assert body["rework_in_progress_count"] == 0
    assert body["ever_done_count"] == 1


def test_rework_exhausted_manual_retry_targets_are_rework_not_decision(conn):
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "D1", "title": "决策", "role": "lead", "kind": "decision",
         "depends_on": ["S1"], "on_reject": ["S1"], "max_rework": 2},
    ]})
    wid = wf["id"]
    _set(conn, wid, "S1", status="approved", ever_done=1)
    _set(conn, wid, "D1", status="failed", failure_reason="rework_exhausted",
         rework_count=2)

    workflow_execution.retry_step(conn, wid, "D1")

    _, by_id = _slices(conn, wid)
    assert by_id["S1"]["status"] == "pending"
    assert by_id["S1"]["rework_in_progress"] is True
    assert by_id["S1"]["last_cause"] == "rework_target"
    assert by_id["S1"]["rework_round"] == 1
    assert by_id["D1"]["status"] == "pending"
    assert by_id["D1"]["rework_in_progress"] is False
    assert by_id["D1"]["last_cause"] == "human_retry"
    assert by_id["D1"]["rework_round"] == 0


def test_skipped_slice_counts_current_and_history_once(conn):
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "S2", "title": "验证", "role": "qa"}]})
    wid = wf["id"]
    workflow_state.transition_step(
        conn, wid, "S1", "skipped", allow_any_status=True,
        allow_terminal_source=True)
    workflow_state.transition_step(
        conn, wid, "S2", "approved", allow_any_status=True,
        allow_terminal_source=True)
    conn.commit()
    body, _ = _slices(conn, wid)
    assert body["done_count"] == 2
    assert body["ever_done_count"] == 2

    # Rework reset preserves history; re-approval does not double count.
    workflow_state.transition_step(
        conn, wid, "S1", "pending", allow_any_status=True,
        allow_terminal_source=True)
    conn.commit()
    body, _ = _slices(conn, wid)
    assert body["done_count"] == 1
    assert body["ever_done_count"] == 2
    workflow_state.transition_step(
        conn, wid, "S1", "skipped", allow_any_status=True,
        allow_terminal_source=True)
    conn.commit()
    body, _ = _slices(conn, wid)
    assert body["done_count"] == 2
    assert body["ever_done_count"] == 2


def test_execution_read_model_exposes_same_observability_fields(conn):
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "D1", "title": "决策", "role": "lead", "kind": "decision",
         "depends_on": ["S1"], "on_reject": ["S1"], "max_rework": -1},
    ]})
    wid = wf["id"]
    _set(conn, wid, "S1", status="approved")
    _set(conn, wid, "D1", status="running")
    wf_service.decide_step(conn, wid, "D1", "lead", False, "重做")

    slices_payload = execution_read_model.list_slices(conn, wid)
    by_id = {row["slice_id"]: row for row in slices_payload["slices"]}
    assert by_id["S1"]["rework_in_progress"] is True
    assert by_id["S1"]["rework_round"] == 1
    assert by_id["S1"]["last_cause"] == "rework_reset"
    assert by_id["S1"]["ever_done"] is True
    assert "rework_count" in by_id["S1"] and "feedback" in by_id["S1"]
    assert slices_payload["summary"]["ever_done_count"] == 1
    assert slices_payload["summary"]["rework_in_progress_count"] == 2

    cycles_payload = execution_read_model.list_cycles(conn, wid)
    assert cycles_payload["summary"]["rework_in_progress_count"] == 2
    assert cycles_payload["summary"]["ever_done_count"] == 1


LOOP_WF = {
    "schema_version": 2,
    "steps": [{
        "id": "deliver",
        "title": "交付循环",
        "loop": {
            "kind": "delivery",
            "roles": {"impl": "dev", "verify": "qa"},
            "cycles": [{"key": "C1", "title": "C1",
                        "delivers": ["d1"], "acceptance": ["a1"]}],
            "body": [
                {"id": "impl", "role": "dev"},
                {"id": "verify", "role": "qa", "depends_on": ["impl"]},
            ],
        },
    }],
}


def test_execution_cycle_and_loop_aggregates_match_slices(conn):
    from anvil.services import roles as roles_service

    roles_service.create(conn, slug="dev", display_name="dev", definition={})
    roles_service.create(conn, slug="qa", display_name="qa", definition={})
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,clarification_status,created_at,updated_at) "
        "VALUES ('T2','loop','todo','confirmed',?,?)", (now, now))
    conn.commit()
    wf = wf_service.create_workflow(conn, "T2", LOOP_WF)
    wid = wf["id"]
    body = slices_service.read_model(conn, wid)
    loop_slices = [s for s in body["slices"] if s["loop_item_id"]]
    assert len(loop_slices) == 2
    first, second = loop_slices
    _set(conn, wid, first["slice_id"], status="approved", ever_done=1)
    _set(conn, wid, second["slice_id"], status="pending",
         last_cause="rework_reset", rework_round=2)
    conn.execute(
        "UPDATE workflow_steps SET ever_done=1 WHERE workflow_id=? AND step_id=?",
        (wid, first["slice_id"]))
    conn.commit()

    slices_payload = execution_read_model.list_slices(conn, wid)
    by_id = {row["slice_id"]: row for row in slices_payload["slices"]}
    assert by_id[first["slice_id"]]["ever_done"] is True
    assert by_id[second["slice_id"]]["rework_in_progress"] is True
    assert by_id[second["slice_id"]]["rework_round"] == 2

    cycles_payload = execution_read_model.list_cycles(conn, wid)
    assert len(cycles_payload["cycles"]) == 1
    cycle = cycles_payload["cycles"][0]
    assert cycle["ever_done_count"] == 1
    assert cycle["rework_in_progress_count"] == 1
    assert cycle["rework_round"] == 2
    assert cycle["rework_in_progress"] is True
    loop_summary = cycles_payload["loops"][0]
    assert loop_summary["ever_done_count"] == 1
    assert loop_summary["rework_in_progress_count"] == 1
    assert loop_summary["rework_round"] == 2


def test_backfill_is_traceable_and_idempotent(conn):
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "S2", "title": "验证", "role": "qa", "depends_on": ["S1"]},
        {"id": "S3", "title": "上线", "role": "ops"},
        {"id": "S4", "title": "观察", "role": "ops"},
    ]})
    wid = wf["id"]
    # S1 is currently approved; S2 was approved before (immutable decision
    # approve) then reworked back to pending; S4 has an approved event fact;
    # S3 has untraceable feedback only.
    _set(conn, wid, "S1", status="approved", ever_done=0)
    _set(conn, wid, "S2", status="pending", ever_done=0,
         feedback="历史反馈", rework_count=3)
    _set(conn, wid, "S3", status="pending", ever_done=0)
    _set(conn, wid, "S4", status="pending", ever_done=0)
    conn.execute(
        "UPDATE workflow_steps SET ever_done=0 WHERE workflow_id=?", (wid,))
    now = now_iso()
    conn.execute(
        "INSERT INTO gate_packets (id,task_id,workflow_id,execution_no,step_id,"
        "kind,revision,status,authority,question,created_at) "
        "VALUES ('P1','T1',?,1,'S2','gate',1,'decided','human','q',?)",
        (wid, now))
    conn.execute(
        "INSERT INTO decisions (id,packet_id,task_id,workflow_id,execution_no,"
        "step_id,authority,decider_type,decider,decision,created_at) "
        "VALUES ('D1','P1','T1',?,1,'S2','human','human','human','approve',?)",
        (wid, now))
    conn.execute(
        "INSERT INTO events (ts,event_type,task_id,workflow_id,execution_no,"
        "step_id,slice_key,slice_id,payload_json) "
        "VALUES (?, 'step.approved','T1',?,1,'S4','S4','S4','{}')",
        (now, wid))
    conn.commit()

    first = backfill_rework_observability(conn, force=True)
    second = backfill_rework_observability(conn, force=True)
    conn.commit()
    assert first["slices"] >= 1
    assert second["slices"] == 0  # idempotent: nothing left to fill

    rows = {row["slice_id"]: row["ever_done"] for row in conn.execute(
        "SELECT slice_id, ever_done FROM workflow_slices WHERE workflow_id=?",
        (wid,))}
    assert rows == {"S1": 1, "S2": 1, "S3": 0, "S4": 1}
    body, by_id = _slices(conn, wid)
    assert body["ever_done_count"] == 3
    assert by_id["S2"]["rework_in_progress"] is False
    assert by_id["S3"]["ever_done"] is False


def test_slices_read_model_has_no_linear_query_growth(conn):
    def count_queries(cycles: int) -> int:
        tid = f"T-Q{cycles}"
        now = now_iso()
        conn.execute(
            "INSERT INTO tasks (id,title,status,clarification_status,"
            "created_at,updated_at) VALUES (?,'obs','todo','confirmed',?,?)",
            (tid, now, now))
        conn.commit()
        steps = [{"id": f"C{i}.impl", "title": "实现", "role": "dev",
                  "cycle": f"C{i}", "cycle_key": f"C{i}"} for i in range(cycles)]
        wf = wf_service.create_workflow(conn, tid, {"steps": steps})
        statements = []

        def trace(sql):
            if sql.strip().upper().startswith("SELECT"):
                statements.append(sql)

        conn.set_trace_callback(trace)
        try:
            slices_service.read_model(conn, wf["id"])
        finally:
            conn.set_trace_callback(None)
        return len(statements)

    small = count_queries(2)
    large = count_queries(20)
    assert large == small, (small, large)
