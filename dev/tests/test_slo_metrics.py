"""#491: observability/SLO metrics for scheduler, recovery, lease, wait, context,
workflow/queue and frontend chain."""
from __future__ import annotations

import pytest

from anvil import config, perf_metrics, slo_metrics
from anvil.db import connect, open_conn
from anvil.scheduler import Scheduler

from tests.graph.conftest import make_env


@pytest.fixture(autouse=True)
def _reset_slo_metrics():
    slo_metrics.reset()
    perf_metrics.reset_scheduler_stats()
    yield
    slo_metrics.reset()
    perf_metrics.reset_scheduler_stats()


def _snapshot(conn=None) -> dict:
    return slo_metrics.snapshot(conn=conn)


def test_snapshot_declares_explicit_restart_reset_semantics():
    before = _snapshot()
    assert before["reset_semantics"]["counters"] == (
        "process_cumulative_since_process_start")
    assert before["reset_semantics"]["resets_on_restart"] is True
    assert before["reset_semantics"]["derived_from_db_survive_restart"] is True
    assert before["since"]
    assert before["process_started_at"]
    assert before["reset_at"]
    assert before["since"] == before["reset_at"]
    assert before["alerts"] == []

    slo_metrics.note_scheduler_phase(
        "custom", "noop", duration_ms=2.0, failed=False)
    observed = _snapshot()
    assert observed["scheduler"]["phases"]["custom.noop"]["runs"] == 1
    assert observed["scheduler"]["phases"]["custom.noop"]["failures"] == 0

    slo_metrics.reset()
    after = _snapshot()
    assert after["scheduler"]["phases"] == {}
    assert after["reset_at"]
    assert after["since"] == after["reset_at"]
    assert after["process_started_at"] == before["process_started_at"]


def test_scheduler_tick_records_phase_duration_and_failures(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)

    def failing(conn):
        raise RuntimeError("phase boom")

    def later(conn):
        return None

    sched = Scheduler(env["db_path"], env["orch"])
    sched._phase_domains = lambda conn: (
        ("custom", (
            ("failing", lambda: failing(conn)),
            ("later", lambda: later(conn)),
        )),
    )
    sched.tick_once()

    root = _snapshot()
    slo = root["scheduler"]
    assert slo["ticks"]["total"] == 1
    assert slo["ticks"]["failed"] == 0
    phases = slo["phases"]
    assert phases["custom.failing"]["runs"] == 1
    assert phases["custom.failing"]["failures"] == 1
    assert phases["custom.failing"]["last_error"] == "RuntimeError: phase boom"
    assert phases["custom.failing"]["last_failure_at"]
    assert phases["custom.failing"]["duration_ms"]["count"] == 1
    assert phases["custom.later"]["runs"] == 1
    assert phases["custom.later"]["failures"] == 0
    assert phases["custom.later"]["duration_ms"]["count"] == 1
    # Tick itself still completed despite the isolated phase failure.
    assert slo["ticks"]["duration_ms"]["count"] == 1
    # Default phase-failure threshold is 0, so the one failure is alerted.
    assert any(alert["code"] == "scheduler_phase_failures"
               for alert in root["alerts"])


def test_scheduler_phase_failure_alerts_use_thresholds(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "SLO_SCHEDULER_PHASE_FAILURES_MAX", 0)

    def failing(conn):
        raise RuntimeError("boom")

    sched = Scheduler(env["db_path"], env["orch"])
    sched._phase_domains = lambda conn: (
        ("custom", (("failing", lambda: failing(conn)),)),
    )
    sched.tick_once()

    slo = _snapshot()
    codes = {alert["code"] for alert in slo["alerts"]}
    assert "scheduler_phase_failures" in codes


def test_histogram_summary_reports_percentiles_and_buckets():
    slo_metrics.reset()
    for value in (1.0, 2.0, 3.0, 4.0, 100.0):
        slo_metrics.note_scheduler_phase("x", "p", duration_ms=value)
    hist = _snapshot()["scheduler"]["phases"]["x.p"]["duration_ms"]
    assert hist["count"] == 5
    assert hist["sum"] == pytest.approx(110.0)
    assert hist["min"] == pytest.approx(1.0)
    assert hist["max"] == pytest.approx(100.0)
    assert hist["avg"] == pytest.approx(22.0)
    assert 1.0 <= hist["p50"] <= 100.0
    assert hist["p95"] >= hist["p50"]
    assert hist["buckets"][-1]["le"] is None
    assert hist["buckets"][-1]["count"] == 5


# ---------------------------------------------------------------------------
# Lease, retry/recovery, Context Packet, persisted wait/workflow/queue
# ---------------------------------------------------------------------------

from datetime import datetime, timedelta, timezone  # noqa: E402

from anvil.services import (  # noqa: E402
    context_delivery, human_todos as ht, leases, roles as roles_service,
    step_recovery, tasks as tasks_service, workflow as wf_service,
    workflow_state,
)
from anvil.util import ConflictError, now_iso  # noqa: E402


def _seed_workflow(conn, *, step_status: str = "running",
                   recovery_count: int = 0, role: str = "dev") -> tuple[str, str, str]:
    now = now_iso()
    conn.execute(
        "INSERT OR IGNORE INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','t','in_progress',?,?)", (now, now))
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "slice", "role": role}]})
    wid, sid = wf["id"], "S1"
    if step_status == "running":
        leases_row = leases.acquire(
            conn, "step", f"{wid}:{sid}", holder_type="role", holder=role,
            meta={"workflow_id": wid, "step_id": sid})
        conn.execute(
            "UPDATE workflow_steps SET status='running', run_id='R1', "
            "started_at=?, lease_id=?, fence_token=?, recovery_count=? "
            "WHERE workflow_id=? AND step_id=?",
            (now, leases_row["id"], int(leases_row["fence"]),
             int(recovery_count), wid, sid))
    else:
        conn.execute(
            "UPDATE workflow_steps SET status=?, recovery_count=? "
            "WHERE workflow_id=? AND step_id=?",
            (step_status, int(recovery_count), wid, sid))
    conn.commit()
    return wid, sid, role


def test_lease_metrics_count_acquire_renew_release_expire_and_fence(tmp_path):
    conn = connect(str(tmp_path / "lease-metrics.db"))
    try:
        lease = leases.acquire(conn, "step", "W:S", holder_type="role",
                               holder="dev")
        with pytest.raises(ConflictError):
            leases.acquire(conn, "step", "W:S", holder_type="role", holder="qa")
        leases.renew(conn, lease["id"])
        with pytest.raises(ConflictError, match="lease_fenced"):
            leases.assert_step(conn, {
                "step_id": "S", "lease_id": lease["id"], "fence_token": 99})
        leases.release(conn, lease["id"])

        other = leases.acquire(conn, "step", "W:S2", holder_type="role",
                               holder="dev")
        past = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
        conn.execute("UPDATE leases SET expires_at=? WHERE id=?",
                     (past, other["id"]))
        conn.commit()
        reaped = leases.reap_expired(conn)
        assert reaped == 1

        slo = _snapshot(conn)["lease"]
        assert slo["acquired_total"] == 2
        assert slo["conflicts_total"] == 1
        assert slo["renewed_total"] == 1
        assert slo["released_total"] == 1
        assert slo["reaped_total"] >= 1
        assert slo["fence_violations_total"] == 1
        assert slo["last_violation"]["kind"] == "fence_mismatch"
        assert slo["active"] == 0
    finally:
        conn.close()


def test_step_recovery_records_attempt_backoff_and_outcome(tmp_path):
    conn = connect(str(tmp_path / "recovery-metrics.db"))
    try:
        wid, sid, _ = _seed_workflow(conn, step_status="running")
        now_dt = datetime.now(timezone.utc)
        next_at = (now_dt + timedelta(seconds=120)).isoformat()
        schedule = step_recovery.RetrySchedule(
            summary="boom", failure_reason="agent_exit_1", recovery_count=1,
            next_retry_at=next_at)
        assert step_recovery.requeue_step(
            conn, wid, sid, cause=step_recovery.AUTO_RETRY,
            retry=schedule, now=now_dt.isoformat())
        conn.commit()

        slo = _snapshot(conn)
        recovery = slo["recovery"]
        assert recovery["attempts_total"] == 1
        assert recovery["by_cause"]["auto_retry"]["attempts"] == 1
        retry = slo["retry_backoff"]
        assert retry["total"] == 1
        assert retry["by_cause"]["auto_retry"] == 1
        assert retry["backoff_seconds"]["count"] == 1
        assert 115.0 <= retry["backoff_seconds"]["avg"] <= 125.0
        assert retry["last"]["cause"] == "auto_retry"

        assert workflow_state.transition_step(
            conn, wid, sid, "approved", from_statuses=("pending",))
        conn.commit()
        recovery = _snapshot(conn)["recovery"]
        assert recovery["succeeded_total"] == 1
        assert recovery["success_rate"] == 1.0
        assert recovery["mttr_seconds"]["count"] == 1
    finally:
        conn.close()


def test_terminal_step_failure_counts_as_recovery_failure(tmp_path, monkeypatch):
    conn = connect(str(tmp_path / "recovery-fail.db"))
    try:
        monkeypatch.setattr(config, "AUTO_RECOVER_ENABLED", False)
        wid, sid, _ = _seed_workflow(conn, step_status="running",
                                     recovery_count=1)
        wf_service.fail_step(
            conn, wid, sid, "hard failure", "agent_error",
            failure_class="agent_exit_1")
        conn.commit()
        slo = _snapshot(conn)
        assert slo["recovery"]["failed_total"] == 1
        assert slo["recovery"]["exhausted_total"] == 1
        assert slo["recovery"]["success_rate"] == 0.0
    finally:
        conn.close()


def test_persisted_recovery_human_wait_workflow_and_queue_metrics(tmp_path):
    conn = connect(str(tmp_path / "derived-metrics.db"))
    try:
        now_dt = datetime.now(timezone.utc)
        old = (now_dt - timedelta(hours=3)).isoformat()
        newer = (now_dt - timedelta(seconds=20)).isoformat()
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at, "
            "ended_at, recovery_count, recovery_of_run_id, recovery_exhausted) "
            "VALUES "
            "('R0','dev','T1','failed',?,?,0,NULL,0),"
            "('R1','dev','T1','completed',?,?,1,'R0',0),"
            "('R2','dev','T1','failed',?,?,1,NULL,1),"
            "('R3','dev','T1','created',?,NULL,0,NULL,0)",
            (old, old, old, newer, old, old, old))
        conn.execute(
            "INSERT INTO events (ts, event_type, payload_json, schema_version) "
            "VALUES (?, 'run.auto_recovery', '{}', 2)",
            (now_iso(),))
        conn.execute(
            "INSERT INTO events (ts, event_type, payload_json, schema_version) "
            "VALUES (?, 'run.recovery_exhausted', '{}', 2)",
            (now_iso(),))
        conn.execute(
            "INSERT INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES ('T1','t','in_progress',?,?)", (old, old))
        conn.execute(
            "INSERT INTO workflows (id,task_id,definition_json,status,"
            "created_at,updated_at) VALUES ('W1','T1','{}','running',?,?)",
            (old, old))
        conn.execute(
            "INSERT INTO workflow_steps (workflow_id,step_id,title,role_slug,"
            "status,recovery_count,updated_at) VALUES "
            "('W1','S1','a','dev','approved',1,?),"
            "('W1','S2','b','dev','failed',1,?)",
            (old, old))
        conn.execute(
            "INSERT INTO human_todos (id,object_type,object_id,action,kind,"
            "state,blocking,title,created_at,updated_at,due_at) VALUES "
            "('H1','task','T1','review','l1_gate','open',1,'review',?,?,?),"
            "('H2','mention','M1','reply','l2_request','open',0,'reply',?,?,NULL)",
            (old, old, old, newer, newer))
        conn.execute(
            "INSERT INTO gate_packets (id,task_id,workflow_id,step_id,kind,"
            "status,authority,question,created_at) VALUES "
            "('P1','T1','W1','S1','decision','pending_human','human','q',?)",
            (old,))
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, suspend_kind, "
            "started_at) VALUES ('RW','dev','T1','suspended','waiting_human',?)",
            (old,))
        conn.execute(
            "INSERT INTO run_deliveries (run_id, role_slug, task_id, status, "
            "enqueued_at, updated_at) VALUES "
            "('R3','dev','T1','queued',?,?),('R4','qa','T1','delivering',?,?)",
            (old, old, old, old))
        conn.execute(
            "INSERT INTO wake_requests (task_id, role_slug, reason, note, "
            "status, attempts, created_at) VALUES "
            "('T1','dev','mention','hi','pending',0,?)", (old,))
        conn.commit()

        slo = _snapshot(conn)
        persisted = slo["recovery"]["persisted"]
        assert persisted["runs"]["recovered"] == 2
        assert persisted["runs"]["succeeded"] == 1
        assert persisted["runs"]["exhausted"] == 1
        assert persisted["runs"]["mttr_seconds"]["count"] == 1
        assert persisted["runs"]["mttr_seconds"]["avg"] == pytest.approx(
            3 * 3600 - 20, abs=5)
        assert persisted["events"]["run_auto_recovery"] == 1
        assert persisted["events"]["run_recovery_exhausted"] == 1
        assert persisted["steps"]["recovered"] == 2
        assert persisted["steps"]["succeeded"] == 1
        assert persisted["steps"]["failed"] == 1

        wait = slo["human_wait"]
        assert wait["open_total"] == 2
        assert wait["blocking"] == 1
        assert wait["by_kind"] == {"l1_gate": 1, "l2_request": 1}
        assert wait["max_age_hours"] >= 2.9
        assert wait["sla_overdue"] == 1
        assert wait["pending_decision_packets"] == 1
        assert wait["waiting_runs"] == 1

        workflow = slo["workflow"]
        assert workflow["workflows_by_status"]["running"] == 1
        assert workflow["steps_by_status"]["approved"] == 1
        assert workflow["steps_by_status"]["failed"] == 1
        assert workflow["runs_by_status"]["created"] >= 1
        assert "(none)" in workflow["stage_histogram"]

        queue = slo["queue"]
        assert queue["delivery"]["queued"] == 1
        assert queue["delivery"]["delivering"] == 1
        assert queue["delivery"]["oldest_wait_seconds"] >= 10000
        assert queue["delivery"]["wait_seconds"]["count"] == 2
        assert queue["wake_requests"]["pending"] >= 1
        assert queue["created_runs"] >= 1
    finally:
        conn.close()


def test_context_delivery_records_packet_size_tokens_and_duration(tmp_path, monkeypatch):
    import json

    from anvil.db import connect as db_connect
    data = tmp_path / "ctx-data"
    (data / "agents").mkdir(parents=True)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "CONTEXT_ASSEMBLER_V2", False)
    monkeypatch.setattr(config, "CONTEXT_MANIFEST_ENABLED", True)
    conn = db_connect(str(tmp_path / "ctx.db"))
    try:
        roles_service.create(conn, slug="developer", display_name="Developer", definition={
            "runtime": {"id": "claude-code"}, "workspace": {"repos": []}})
        task = tasks_service.create(conn, title="Packet metrics",
                                    description="sizes", acceptance=["ok"])
        conn.execute(
            "UPDATE tasks SET clarification_status='confirmed', "
            "intent_brief_json=? WHERE id=?",
            (json.dumps({"goal": "packet metrics", "acceptance": ["ok"]}),
             task["id"]))
        conn.commit()
        result = context_delivery.ContextDelivery().build(
            conn,
            context_delivery.ContextDeliveryRequest(
                role="developer", task_id=task["id"], cic_pending=True))
        packet = _snapshot(conn)["context_packet"]
        assert packet["total"] == 1
        assert packet["blocked_total"] == 0
        assert packet["duration_ms"]["count"] == 1
        assert packet["chars"]["count"] == 1
        assert packet["chars"]["sum"] == len(result.rendered_text)
        assert packet["tokens"]["count"] == 1
        assert packet["tokens"]["sum"] > 0
        assert packet["last"]["path"] == result.path
        assert packet["last"]["chars"] == len(result.rendered_text)
    finally:
        conn.close()


def test_frontend_chain_metrics_aggregate_reported_requests():
    slo_metrics.note_frontend_chain({
        "client_id": "browser-1",
        "requests_total": 4,
        "errors_total": 1,
        "latencies_ms": [10.0, 20.0, 30.0, 400.0],
        "first_load_ms": 250.0,
        "by_path": {"/api/v1/tasks": 3, "/api/v1/system/metrics": 1},
        "samples": [
            {"request_id": "req-a", "method": "GET",
             "path": "/api/v1/tasks", "status": 200, "duration_ms": 10.0,
             "ok": True},
            {"request_id": "req-b", "method": "GET",
             "path": "/api/v1/tasks", "status": 500, "duration_ms": 400.0,
             "ok": False},
        ],
    })
    slo = _snapshot()
    frontend = slo["frontend_chain"]
    assert frontend["reports"] == 1
    assert frontend["requests_total"] == 4
    assert frontend["errors_total"] == 1
    assert frontend["error_rate"] == 0.25
    assert frontend["first_load_ms"] == 250.0
    assert frontend["latency_ms"]["count"] == 4
    assert frontend["latency_ms"]["p95"] >= 30.0
    assert frontend["by_path"]["/api/v1/tasks"] == 3
    assert frontend["recent_request_ids"] == ["req-a", "req-b"]
    assert any(alert["code"] == "frontend_error_rate_high"
               for alert in slo["alerts"])
