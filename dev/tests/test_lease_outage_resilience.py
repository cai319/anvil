"""Fix 4: host-sleep/stall lease resilience, orphan cleanup, outage recovery."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from anvil import config
from anvil.db import connect
from anvil.scheduler import Scheduler
from anvil.services import durable_recovery
from anvil.services import failure_taxonomy
from anvil.services import human_todos
from anvil.services import leases
from anvil.services import runs as runs_service
from anvil.services import workflow as wf_service
from anvil.services import workflow_execution
from anvil.util import now_iso

from tests.runtime_model import RoleAction, ScenarioHarness

pytest.importorskip("anvil.graph")


class _FakeDaemon:
    enabled = True

    def __init__(self, *, alive: bool = True, current_run_id: str | None = None):
        self.alive = alive
        self.current_run_id = current_run_id
        self.cleared: list[tuple[str, str]] = []
        self.resumed: list[tuple[str, str]] = []

    def status(self, role: str) -> dict:
        return {
            "alive": self.alive,
            "status": "busy" if self.alive else "dead",
            "current_run_id": self.current_run_id,
            "current_task_id": None,
            "current_step_id": None,
            "switching": False,
            "queue_len": 0,
            "busy_since": None,
            "context_tokens": 0,
            "runtime_env_error": None,
        }

    def clear_run(self, role: str, run_id: str) -> bool:
        self.cleared.append((role, run_id))
        if self.current_run_id not in (None, run_id):
            return False
        if self.alive:
            self.alive = False
        return True


class _Orch:
    def __init__(self):
        self.pumped: list[tuple[str, str]] = []

    def pump(self, db_path, run_id, event, payload):
        self.pumped.append((run_id, event))


def _running_harness_step(tmp_path, monkeypatch, *, native_session_id=None):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    task_id = harness.create_task("T-LEASE")
    wf = harness.create_workflow(task_id, {
        "steps": [{"id": "S1", "title": "s1", "role": "developer"}]})
    wid = wf["id"]
    started = harness.executor.start(harness.conn, wid)
    assert started == ["S1"]
    step = dict(harness.conn.execute(
        "SELECT * FROM workflow_steps WHERE workflow_id=? AND step_id='S1'",
        (wid,)).fetchone())
    run_id = str(step["run_id"])
    runs_service.set_status(
        harness.conn, run_id, "running", from_statuses=("created",))
    if native_session_id:
        harness.conn.execute(
            "UPDATE runs SET native_session_id=? WHERE id=?",
            (native_session_id, run_id))
    harness.conn.commit()
    return harness, wid, run_id, step


def test_scheduler_stall_gap_reconciles_expired_lease_for_live_run(
        tmp_path, monkeypatch):
    harness, wid, run_id, step = _running_harness_step(
        tmp_path, monkeypatch, native_session_id="rs:developer")
    daemon = _FakeDaemon(alive=True, current_run_id=run_id)
    try:
        sched = Scheduler(harness.db_path, harness.orchestrator, daemon=daemon)
        sched._advance_workflows(harness.conn)
        started_at = harness.conn.execute(
            "SELECT started_at FROM runs WHERE id=?", (run_id,)).fetchone()[
            "started_at"]

        # Host/scheduler suspended longer than the lease TTL.
        harness.clock.advance(seconds=config.LEASE_TTL_SECONDS + 30)
        sched._advance_workflows(harness.conn)

        row = harness.conn.execute(
            "SELECT status, lease_id, run_id, failure_reason, recovery_count "
            "FROM workflow_steps WHERE workflow_id=? AND step_id='S1'",
            (wid,)).fetchone()
        assert row["status"] == "running", dict(row)
        assert row["lease_id"] == step["lease_id"]
        assert row["run_id"] == run_id
        assert row["recovery_count"] == 0
        assert row["failure_reason"] is None
        lease = harness.conn.execute(
            "SELECT status, expires_at FROM leases WHERE id=?",
            (step["lease_id"],)).fetchone()
        assert lease["status"] == "active"
        assert lease["expires_at"] > harness.clock.now_iso()
        assert daemon.cleared == []
        # Suspension time must not count toward the run timeout window.
        rebased = harness.conn.execute(
            "SELECT started_at FROM runs WHERE id=?", (run_id,)).fetchone()[
            "started_at"]
        assert rebased > started_at
    finally:
        harness.close()


def test_scheduler_stall_does_not_renew_lease_for_dead_process(
        tmp_path, monkeypatch):
    harness, wid, run_id, step = _running_harness_step(
        tmp_path, monkeypatch, native_session_id="rs:developer")
    daemon = _FakeDaemon(alive=False, current_run_id=None)
    try:
        sched = Scheduler(harness.db_path, harness.orchestrator, daemon=daemon)
        sched._advance_workflows(harness.conn)
        harness.clock.advance(seconds=config.LEASE_TTL_SECONDS + 30)
        sched._advance_workflows(harness.conn)

        row = harness.conn.execute(
            "SELECT status, failure_reason, recovery_count FROM workflow_steps "
            "WHERE workflow_id=? AND step_id='S1'", (wid,)).fetchone()
        assert row["status"] != "running"
        assert row["failure_reason"] == "lease_expired"
        lease = harness.conn.execute(
            "SELECT status FROM leases WHERE id=?",
            (step["lease_id"],)).fetchone()
        assert lease["status"] != "active"
        assert daemon.cleared == [("developer", run_id)]
    finally:
        harness.close()


def test_lease_expiry_terminates_orphan_process_even_without_stall(
        tmp_path, monkeypatch):
    harness, wid, run_id, step = _running_harness_step(
        tmp_path, monkeypatch, native_session_id="rs:developer")
    daemon = _FakeDaemon(alive=True, current_run_id=run_id)
    try:
        sched = Scheduler(harness.db_path, harness.orchestrator, daemon=daemon)
        sched._advance_workflows(harness.conn)
        past = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
        # Use the fake clock's timestamp so expiry is real for services.
        past = harness.clock.now_iso()
        harness.conn.execute(
            "UPDATE leases SET expires_at=? WHERE id=?",
            (past, step["lease_id"]))
        harness.conn.commit()
        sched._advance_workflows(harness.conn)

        assert daemon.cleared == [("developer", run_id)]
        row = harness.conn.execute(
            "SELECT status, failure_reason FROM workflow_steps "
            "WHERE workflow_id=? AND step_id='S1'", (wid,)).fetchone()
        assert row["status"] != "running"
        assert row["failure_reason"] == "lease_expired"
    finally:
        harness.close()


def test_one_shot_orphan_process_is_terminated(tmp_path, monkeypatch):
    conn = connect(str(tmp_path / "orphan.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','t','in_progress',?,?)", (now, now))
    conn.execute(
        "INSERT INTO runs (id,role_slug,task_id,status,native_session_id,"
        "started_at) VALUES ('R-PG','dev','T1','running','pg:4242',?)",
        (now,))
    conn.commit()
    class _PM:
        def __init__(self):
            self.terminated = []
        def terminate(self, sid):
            self.terminated.append(sid)
    pm = _PM()
    monkeypatch.setattr(
        "anvil.platform.factory.get_platform", lambda: (pm, None))

    assert runs_service.terminate_run_process(conn, "R-PG") is True
    assert pm.terminated == ["pg:4242"]
    conn.close()


def test_network_outage_evidence_classifies_transient_failure():
    log = "API Error: getaddrinfo ENOTFOUND api.anthropic.com"
    assert failure_taxonomy.classify_failure(
        1, explicit="agent_exit_1", log_tail=log) == "network_outage"
    assert failure_taxonomy.classify_failure(
        1, explicit="agent_error", log_tail=log) == "network_outage"
    assert failure_taxonomy.classify_failure(
        1, explicit="human_rejected", log_tail=log) == "human_rejected"
    policy = durable_recovery.recovery_policy("network_outage")
    assert policy.retryable is True
    assert policy.wake_budget_exempt is True
    assert durable_recovery.recovery_policy(
        "lease_expired").wake_budget_exempt is True
    assert durable_recovery.recovery_policy(
        "agent_error").wake_budget_exempt is False


def _step_env(tmp_path, monkeypatch, *, recovery_count: int = 2,
              nudge_count: int = 0, failure_class: str = "lease_expired"):
    monkeypatch.setattr(config, "STEP_NUDGE_SECONDS", 60)
    monkeypatch.setattr(config, "STEP_IDLE_NUDGE_SECONDS", 120)
    monkeypatch.setattr(config, "STEP_MAX_NUDGES", 3)
    monkeypatch.setattr(config, "STEP_WAKE_BUDGET", 6)
    monkeypatch.setattr(config, "STEP_WAKE_BUDGET_ENFORCE", True)
    monkeypatch.setattr(config, "AUTO_RECOVER_ENABLED", True)
    monkeypatch.setattr(config, "AUTO_RECOVER_MAX_ATTEMPTS", 3)
    monkeypatch.setattr(config, "AUTO_RECOVER_BACKOFF_SECONDS", 1.0)
    from anvil.services import daemon as daemon_service
    monkeypatch.setattr(daemon_service, "get_manager", lambda: None)
    db_path = str(tmp_path / "outage.db")
    conn = connect(db_path)
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','t','in_progress',?,?)", (now, now))
    conn.commit()
    wf = wf_service.create_workflow(
        conn, "T1", {"steps": [{"id": "S1", "title": "x", "role": "dev"}]})
    old = (datetime.now(timezone.utc) - timedelta(seconds=3600)).isoformat()
    conn.execute(
        "INSERT INTO runs (id,role_slug,task_id,status,started_at) "
        "VALUES ('R1','dev','T1','running',?)", (old,))
    conn.execute(
        "UPDATE workflow_steps SET status='running', run_id='R1', started_at=?, "
        "failure_reason=?, recovery_count=?, nudge_count=? "
        "WHERE workflow_id=? AND step_id='S1'",
        (old, failure_class, recovery_count, nudge_count, wf["id"]))
    conn.commit()
    return conn, wf["id"]


def test_transient_lease_failure_does_not_burn_wake_budget(tmp_path, monkeypatch):
    conn, wid = _step_env(tmp_path, monkeypatch, recovery_count=2)
    try:
        workflow_execution.fail_step(
            conn, wid, "S1", "lease_expired", "environment",
            failure_class="lease_expired")
        step = conn.execute(
            "SELECT status, failure_reason, recovery_count FROM workflow_steps "
            "WHERE workflow_id=? AND step_id='S1'", (wid,)).fetchone()
        assert step["status"] == "pending", dict(step)
        assert step["failure_reason"] == "lease_expired"
        assert step["recovery_count"] == 3
        assert conn.execute(
            "SELECT COUNT(*) AS n FROM human_todos WHERE source='step_wake_budget'"
        ).fetchone()["n"] == 0
    finally:
        conn.close()


def test_transient_failure_still_escalates_real_class_after_max_attempts(
        tmp_path, monkeypatch):
    conn, wid = _step_env(tmp_path, monkeypatch, recovery_count=3)
    try:
        workflow_execution.fail_step(
            conn, wid, "S1", "lease_expired", "environment",
            failure_class="lease_expired")
        step = conn.execute(
            "SELECT status, failure_reason FROM workflow_steps "
            "WHERE workflow_id=? AND step_id='S1'", (wid,)).fetchone()
        assert step["status"] == "failed"
        assert step["failure_reason"] == "lease_expired"
        todos = [t for t in human_todos.list_open(conn=conn)
                 if t.source == "step_failure"]
        assert len(todos) == 1
        assert conn.execute(
            "SELECT COUNT(*) AS n FROM human_todos WHERE source='step_wake_budget'"
        ).fetchone()["n"] == 0
    finally:
        conn.close()


def test_nudge_after_transient_lease_failure_does_not_exhaust_wake_budget(
        tmp_path, monkeypatch):
    conn, wid = _step_env(tmp_path, monkeypatch, recovery_count=2,
                          failure_class="lease_expired")
    try:
        conn.execute(
            "UPDATE runs SET status='suspended', suspend_kind='idle' "
            "WHERE id='R1'")
        conn.commit()
        orch = _Orch()
        sched = Scheduler(str(tmp_path / "outage.db"), orch)
        sched._nudge_stalled(conn)
        step = conn.execute(
            "SELECT status, failure_reason, nudge_count FROM workflow_steps "
            "WHERE workflow_id=? AND step_id='S1'", (wid,)).fetchone()
        assert step["status"] == "running", dict(step)
        assert step["failure_reason"] == "lease_expired"
        assert step["nudge_count"] == 1
        assert orch.pumped == [("R1", "resume")]
    finally:
        conn.close()


def test_scan_refines_legacy_network_outage_log_to_transient_class(
        tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AUTO_RECOVER_ENABLED", True)
    monkeypatch.setattr(config, "AUTO_RECOVER_MAX_ATTEMPTS", 3)
    monkeypatch.setattr(config, "AUTO_RECOVER_BACKOFF_SECONDS", 1.0)
    from anvil.services import daemon as daemon_service
    monkeypatch.setattr(daemon_service, "get_manager", lambda: None)
    conn = connect(str(tmp_path / "net.db"))
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES ('T1','t','in_progress',?,?)", (now, now))
        conn.commit()
        wf = wf_service.create_workflow(
            conn, "T1", {"steps": [{"id": "S1", "title": "x", "role": "dev"}]})
        log = tmp_path / "net.log"
        log.write_text("API Error: getaddrinfo ENOTFOUND api.anthropic.com\n",
                       encoding="utf-8")
        conn.execute(
            "INSERT INTO runs (id,role_slug,task_id,status,workflow_id,"
            "step_id,failure_class,log_path,started_at,ended_at) "
            "VALUES ('R-LEG','dev','T1','failed',?,'S1','agent_exit_1',?,?,?)",
            (wf["id"], str(log), now, now))
        conn.execute(
            "UPDATE workflow_steps SET status='failed', run_id='R-LEG', "
            "failure_reason='agent_exit_1', recovery_count=0, ended_at=? "
            "WHERE workflow_id=? AND step_id='S1'", (now, wf["id"]))
        conn.commit()

        report = durable_recovery.scan_failed_slices(conn, now=now)
        conn.commit()
        assert report["retried"] == [f"{wf['id']}:S1"]
        step = conn.execute(
            "SELECT status, failure_reason, recovery_count FROM workflow_steps "
            "WHERE workflow_id=? AND step_id='S1'", (wf["id"],)).fetchone()
        assert step["status"] == "pending"
        assert step["failure_reason"] == "network_outage"
        assert step["recovery_count"] == 1
    finally:
        conn.close()


def test_fresh_scheduler_instance_detects_stall_from_persisted_heartbeat(
        tmp_path, monkeypatch):
    harness, wid, run_id, step = _running_harness_step(
        tmp_path, monkeypatch, native_session_id="rs:developer")
    daemon = _FakeDaemon(alive=True, current_run_id=run_id)
    try:
        first = Scheduler(harness.db_path, harness.orchestrator, daemon=daemon)
        first._advance_workflows(harness.conn)
        harness.clock.advance(seconds=config.LEASE_TTL_SECONDS + 30)
        second = Scheduler(harness.db_path, harness.orchestrator, daemon=daemon)
        second._advance_workflows(harness.conn)

        row = harness.conn.execute(
            "SELECT status, recovery_count FROM workflow_steps "
            "WHERE workflow_id=? AND step_id='S1'", (wid,)).fetchone()
        assert row["status"] == "running", dict(row)
        assert row["recovery_count"] == 0
        assert daemon.cleared == []
    finally:
        harness.close()


def test_restarted_scheduler_refreshes_heartbeat_without_phantom_stall(
        tmp_path, monkeypatch):
    """Three scheduler instances each below threshold must not add up to a stall."""
    harness, wid, run_id, step = _running_harness_step(
        tmp_path, monkeypatch, native_session_id="rs:developer")
    daemon = _FakeDaemon(alive=True, current_run_id=run_id)
    try:
        threshold = max(1.0, float(config.LEASE_TTL_SECONDS) * 0.5)
        first = Scheduler(harness.db_path, harness.orchestrator, daemon=daemon)
        first._advance_workflows(harness.conn)
        started_at = harness.conn.execute(
            "SELECT started_at FROM runs WHERE id=?", (run_id,)).fetchone()[
            "started_at"]

        harness.clock.advance(seconds=threshold * 0.6)
        second = Scheduler(harness.db_path, harness.orchestrator, daemon=daemon)
        second._advance_workflows(harness.conn)
        heartbeat = harness.conn.execute(
            "SELECT value FROM settings WHERE key='scheduler.heartbeat_at'"
        ).fetchone()["value"]
        assert heartbeat == harness.clock.now_iso()

        harness.clock.advance(seconds=threshold * 0.6)
        third = Scheduler(harness.db_path, harness.orchestrator, daemon=daemon)
        third._advance_workflows(harness.conn)

        rebased = harness.conn.execute(
            "SELECT started_at FROM runs WHERE id=?", (run_id,)).fetchone()[
            "started_at"]
        assert rebased == started_at
        row = harness.conn.execute(
            "SELECT status, recovery_count FROM workflow_steps "
            "WHERE workflow_id=? AND step_id='S1'", (wid,)).fetchone()
        assert row["status"] == "running", dict(row)
        assert row["recovery_count"] == 0
        assert daemon.cleared == []
        heartbeat = harness.conn.execute(
            "SELECT value FROM settings WHERE key='scheduler.heartbeat_at'"
        ).fetchone()["value"]
        assert heartbeat == harness.clock.now_iso()
    finally:
        harness.close()


def _assert_stall_expires_step_without_liveness(harness, wid, step, run_id):
    row = harness.conn.execute(
        "SELECT status, failure_reason, recovery_count FROM workflow_steps "
        "WHERE workflow_id=? AND step_id='S1'", (wid,)).fetchone()
    assert row["status"] != "running", dict(row)
    assert row["failure_reason"] == "lease_expired", dict(row)
    lease = harness.conn.execute(
        "SELECT status FROM leases WHERE id=?", (step["lease_id"],)).fetchone()
    assert lease["status"] != "active"


def test_stall_does_not_renew_lease_without_native_session_id(
        tmp_path, monkeypatch):
    harness, wid, run_id, step = _running_harness_step(
        tmp_path, monkeypatch, native_session_id=None)
    try:
        sched = Scheduler(harness.db_path, harness.orchestrator, daemon=None)
        sched._advance_workflows(harness.conn)
        harness.clock.advance(seconds=config.LEASE_TTL_SECONDS + 30)
        sched._advance_workflows(harness.conn)

        _assert_stall_expires_step_without_liveness(
            harness, wid, step, run_id)
    finally:
        harness.close()


def test_stall_does_not_renew_lease_when_daemon_is_missing(
        tmp_path, monkeypatch):
    harness, wid, run_id, step = _running_harness_step(
        tmp_path, monkeypatch, native_session_id="rs:developer")
    try:
        sched = Scheduler(harness.db_path, harness.orchestrator, daemon=None)
        sched._advance_workflows(harness.conn)
        harness.clock.advance(seconds=config.LEASE_TTL_SECONDS + 30)
        sched._advance_workflows(harness.conn)

        _assert_stall_expires_step_without_liveness(
            harness, wid, step, run_id)
    finally:
        harness.close()


def test_stall_does_not_renew_lease_when_non_rs_probe_fails(
        tmp_path, monkeypatch):
    harness, wid, run_id, step = _running_harness_step(
        tmp_path, monkeypatch, native_session_id="pg:4242")

    def _probe_unavailable():
        raise RuntimeError("probe unavailable")

    monkeypatch.setattr(
        "anvil.platform.factory.get_platform", _probe_unavailable)
    try:
        sched = Scheduler(harness.db_path, harness.orchestrator, daemon=None)
        sched._advance_workflows(harness.conn)
        harness.clock.advance(seconds=config.LEASE_TTL_SECONDS + 30)
        sched._advance_workflows(harness.conn)

        _assert_stall_expires_step_without_liveness(
            harness, wid, step, run_id)
    finally:
        harness.close()


@pytest.mark.parametrize("nudges,should_resume", [(3, True), (6, False)])
def test_output_after_lease_outage_still_bounds_nudges(
        tmp_path, monkeypatch, nudges, should_resume):
    from types import SimpleNamespace
    conn, wid = _step_env(tmp_path, monkeypatch, nudge_count=nudges)
    try:
        conn.execute("UPDATE runs SET status='suspended',suspend_kind='idle' WHERE id='R1'")
        conn.commit()
        orch = _Orch()
        sched = Scheduler(str(tmp_path / "outage.db"), orch)
        stamp = now_iso()
        mgr = SimpleNamespace(enabled=True, status=lambda role: {},
                              turn_output_at=lambda role, rid: stamp)
        monkeypatch.setattr(sched, "_get_daemon", lambda: mgr)
        sched._nudge_stalled(conn)
        assert orch.pumped == ([("R1", "resume")] if should_resume else [])
    finally:
        conn.close()
