"""Deterministic context/input failures fail fast and keep the real cause.

``MissingRequiredInput`` (and analogous context packet data errors) cannot be
fixed by retrying the same delivery or respawning the same Slice. They must
not burn the delivery backoff or the Step wake budget, and the real failure
reason must survive escalation/diagnostics.
"""
from __future__ import annotations

import json

import pytest

from anvil import config, shutdown as shutdown_service
from anvil.db import open_conn
from anvil.scheduler import Scheduler
from anvil.services import daemon as daemon_service
from anvil.services import durable_recovery
from anvil.services import human_todos
from anvil.services import run_delivery
from anvil.services import workflow as wf_service
from anvil.util import now_iso

from tests.graph.conftest import make_env, seed_task_run

pytest.importorskip("anvil.graph")
from tests.graph.test_run_delivery_flow import _busy_role, _setup  # noqa: E402

FAILURE_CLASS = "context_input_missing"


@pytest.mark.parametrize("failure_class", [
    "context_input_missing",
    "context_input_invalid",
    "context_packet_forbidden",
])
def test_deterministic_context_classes_do_not_retry_or_consume_budget(
        failure_class):
    policy = durable_recovery.recovery_policy(failure_class)
    assert policy.retryable is False
    assert policy.consume_budget is False


@pytest.fixture(autouse=True)
def _cleanup():
    original = daemon_service.get_manager()
    yield
    try:
        cur = daemon_service.get_manager()
        if cur is not None and cur is not original:
            cur.shutdown()
    except Exception:
        pass
    shutdown_service.reset_shutdown()
    daemon_service.bind_manager(original)


def _free_role(role) -> None:
    role.busy = False
    role.proc = None
    role.current_run_id = None
    role.current_task_id = None


def test_missing_required_context_input_fails_delivery_without_retry(
        tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DELIVERY_RETRY_BACKOFF_SECONDS", 30)
    monkeypatch.setattr(config, "DELIVERY_RETRY_MAX_BACKOFF_SECONDS", 600)
    monkeypatch.setattr(config, "DELIVERY_RETRY_MAX_ATTEMPTS", 3)
    env = make_env(tmp_path, monkeypatch)
    mgr, _counters = _setup(env, monkeypatch)
    run = seed_task_run(env, "T-DET")
    conn = open_conn(env["db_path"])
    try:
        # A planning wake without a confirmed brief deterministically lacks
        # the required ``intent_brief`` context block.
        conn.execute(
            "UPDATE tasks SET clarification_status='none', "
            "intent_brief_json=NULL WHERE id='T-DET'")
        conn.execute(
            "UPDATE runs SET stage='planning' WHERE id=?", (run["id"],))
        conn.commit()
        role = _busy_role(mgr)
        assert mgr.enqueue_run_delivery(
            conn, run["id"], priority=20)["queued"] is True
        _free_role(role)

        mgr.reconcile_persisted_deliveries(conn)

        row = run_delivery.get(conn, run["id"])
        assert row["status"] == "dropped"
        assert row["attempts"] == 1
        assert row["next_delivery_at"] is None
        assert row["dropped_reason"] == FAILURE_CLASS
        run_row = conn.execute(
            "SELECT status, failure_class, failure_message FROM runs "
            "WHERE id=?", (run["id"],)).fetchone()
        assert run_row["status"] == "failed"
        assert run_row["failure_class"] == FAILURE_CLASS
        assert "intent_brief" in (run_row["failure_message"] or "")
        assert conn.execute(
            "SELECT COUNT(*) FROM audit "
            "WHERE action='queue.delivery_retry'").fetchone()[0] == 0

        # Reconciling again after the backoff window must not retry delivery.
        past = "2000-01-01T00:00:00+00:00"
        conn.execute(
            "UPDATE run_deliveries SET next_delivery_at=?, enqueued_at=? "
            "WHERE run_id=?", (past, past, run["id"]))
        conn.commit()
        mgr.reconcile_persisted_deliveries(conn)
        assert run_delivery.get(conn, run["id"])["attempts"] == 1
    finally:
        conn.close()


def test_failed_context_run_keeps_reason_and_skips_wake_budget(
        tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STEP_MAX_NUDGES", 3)
    monkeypatch.setattr(config, "STEP_WAKE_BUDGET", 6)
    monkeypatch.setattr(config, "STEP_WAKE_BUDGET_ENFORCE", True)
    monkeypatch.setattr(config, "AUTO_RECOVER_ENABLED", True)
    monkeypatch.setattr(config, "AUTO_RECOVER_MAX_ATTEMPTS", 3)
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES ('T-STEP','t','in_progress',?,?)", (now, now))
        conn.commit()
        wf = wf_service.create_workflow(conn, "T-STEP", {"steps": [
            {"id": "S1", "title": "slice", "role": "dev"}]})
        message = (
            "context packet for loop_first_slice is missing required blocks: "
            "split_plan; required blocks are never trimmed")
        conn.execute(
            "INSERT INTO runs (id,role_slug,task_id,status,workflow_id,step_id,"
            " failure_class,failure_message,started_at,ended_at) "
            "VALUES ('R-FAIL','dev','T-STEP','failed',?,'S1',?,?,?,?)",
            (wf["id"], FAILURE_CLASS, message, now, now))
        # Two prior recoveries already spent the wake budget; a retryable
        # failure here would be reclassified step_wake_budget_exhausted.
        conn.execute(
            "UPDATE workflow_steps SET status='running', run_id='R-FAIL', "
            "recovery_count=2, nudge_count=0, started_at=? "
            "WHERE workflow_id=? AND step_id='S1'", (now, wf["id"]))
        conn.commit()

        Scheduler(env["db_path"], env["orch"])._advance_workflows(conn)

        row = conn.execute(
            "SELECT status, failure_reason, summary, recovery_count, "
            "next_retry_at FROM workflow_steps "
            "WHERE workflow_id=? AND step_id='S1'", (wf["id"],)).fetchone()
        assert row["status"] == "failed"
        assert row["failure_reason"] == FAILURE_CLASS
        assert row["failure_reason"] != "step_wake_budget_exhausted"
        assert row["next_retry_at"] is None
        assert row["recovery_count"] == 2
        assert "split_plan" in (row["summary"] or "")
        # #509: deterministic context missing never creates an actionable
        # HumanTodo; the failed step stays failed with its real cause for
        # automatic remediation / audit instead of a manual retry card.
        todos = [t for t in human_todos.list_todos(conn)
                 if t.source == "step_failure"]
        assert todos == []
    finally:
        conn.close()
