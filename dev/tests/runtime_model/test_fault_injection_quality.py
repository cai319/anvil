"""#492: deterministic fault-injection scenarios for the execution kernel.

Covers the fault matrix required by ticket #492:

* SQLite busy/locked on dispatch and submit;
* commit failure rollback and retry;
* scheduler phase commit failure isolation;
* a crash point after a dispatch commit followed by restart;
* process restart with a running step and persisted lease;
* lease expiry rejecting stale owners and incrementing the fence;
* delivery queue overflow with persisted rows recovering after restart;
* an abrupt crash mid-migration rolling back cleanly and resuming on re-run.
"""
from __future__ import annotations

import hashlib
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from anvil import config, perf_metrics
from anvil import scheduler as scheduler_mod
from anvil import shutdown as shutdown_service
from anvil.db import connect, open_conn, migrate_offline
from anvil.services import daemon as daemon_service
from anvil.services import leases
from anvil.services import run_delivery
from anvil.services import runs as runs_service
from anvil.services import workflow as wf_service
from anvil.util import ConflictError
from tests.runtime_model import (
    FaultInjector,
    RoleAction,
    ScenarioHarness,
)

DEV_ROOT = Path(__file__).resolve().parents[1]


class InjectedCrash(BaseException):
    """Simulated process crash (not catchable by ordinary Exception handlers)."""


# ---------------------------------------------------------------------------
# SQLite busy / commit failure
# ---------------------------------------------------------------------------


def test_sqlite_busy_on_dispatch_rolls_back_and_retry_succeeds(
        tmp_path, monkeypatch):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        task_id = harness.create_task("T-BUSY-DISPATCH")
        wf = harness.create_workflow(
            task_id, {"steps": [{"id": "S1", "title": "s1",
                                 "role": "developer"}]})
        wid = wf["id"]
        faults = FaultInjector()
        faults.fail_sql(
            "INSERT INTO leases", times=1,
            error=sqlite3.OperationalError("database is locked"))
        faulty = faults.wrap(harness.conn)
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            harness.executor.start(faulty, wid)
        faulty.rollback()
        assert harness.faults.fired == 0
        assert faults.fired == 1
        step = harness.conn.execute(
            "SELECT status FROM workflow_steps WHERE workflow_id=? "
            "AND step_id='S1'", (wid,)).fetchone()
        assert step["status"] == "pending"
        assert harness.conn.execute(
            "SELECT COUNT(*) FROM runs WHERE workflow_id=?", (wid,)
        ).fetchone()[0] == 0

        started = harness.executor.start(harness.conn, wid)
        assert started == ["S1"]
        assert harness.conn.execute(
            "SELECT status FROM workflow_steps WHERE workflow_id=? "
            "AND step_id='S1'", (wid,)).fetchone()["status"] == "running"
    finally:
        harness.close()


def test_sqlite_busy_on_submit_rolls_back_and_retry_succeeds(
        tmp_path, monkeypatch):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        task_id = harness.create_task("T-BUSY-SUBMIT")
        wf = harness.create_workflow(
            task_id, {"steps": [{"id": "S1", "title": "s1",
                                 "role": "developer"}]})
        wid = wf["id"]
        harness.executor.start(harness.conn, wid)
        run_id = harness.executor.run_id_for(wid, "S1")
        faults = FaultInjector()
        faults.fail_sql(
            "UPDATE workflow_steps", times=1,
            error=sqlite3.OperationalError("database is locked"))
        faulty = faults.wrap(harness.conn)
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            wf_service.submit_step(
                faulty, wid, "S1", "developer", "done", run_id=run_id)
        faulty.rollback()
        assert faults.fired == 1
        row = harness.conn.execute(
            "SELECT status FROM workflow_steps WHERE workflow_id=? "
            "AND step_id='S1'", (wid,)).fetchone()
        assert row["status"] == "running"

        result = wf_service.submit_step(
            harness.conn, wid, "S1", "developer", "done", run_id=run_id)
        assert result["steps"][0]["status"] == "approved"
        assert leases.active(harness.conn, "step", f"{wid}:S1") is None
    finally:
        harness.close()


def test_commit_failure_on_submit_rolls_back_and_retry_succeeds(
        tmp_path, monkeypatch):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        task_id = harness.create_task("T-COMMIT")
        wf = harness.create_workflow(
            task_id, {"steps": [{"id": "S1", "title": "s1",
                                 "role": "developer"}]})
        wid = wf["id"]
        harness.executor.start(harness.conn, wid)
        run_id = harness.executor.run_id_for(wid, "S1")

        faults = FaultInjector()
        faults.fail_commit(
            times=1, error=sqlite3.OperationalError("disk I/O error"))
        faulty = faults.wrap(harness.conn)
        with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
            wf_service.submit_step(
                faulty, wid, "S1", "developer", "done", run_id=run_id)
        faulty.rollback()
        assert faults.fired == 1
        row = harness.conn.execute(
            "SELECT status FROM workflow_steps WHERE workflow_id=? "
            "AND step_id='S1'", (wid,)).fetchone()
        assert row["status"] == "running"
        assert leases.active(harness.conn, "step", f"{wid}:S1") is not None

        result = wf_service.submit_step(
            harness.conn, wid, "S1", "developer", "done", run_id=run_id)
        assert result["steps"][0]["status"] == "approved"
    finally:
        harness.close()


def test_scheduler_phase_commit_failure_rolls_back_and_recovers_next_tick(
        tmp_path, monkeypatch):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        task_id = harness.create_task("T-TICK-COMMIT")
        wf = harness.create_workflow(
            task_id, {"steps": [{"id": "S1", "title": "s1",
                                 "role": "developer"}]})
        faults = FaultInjector()
        faults.fail_commit(
            times=1, error=sqlite3.OperationalError("disk I/O error"))
        real_open = scheduler_mod.open_conn
        wrapped = {"done": False}

        def flaky_open(path, **kwargs):
            conn = real_open(path, **kwargs)
            if not wrapped["done"]:
                wrapped["done"] = True
                return faults.wrap(conn)
            return conn

        monkeypatch.setattr(scheduler_mod, "open_conn", flaky_open)
        first = harness.tick()
        assert faults.fired == 1
        assert first.last_tick_metrics["phase_failures"] >= 1
        assert first.last_tick_metrics["phases_run"] > 1

        second = harness.tick()
        assert second.last_tick_metrics["phase_failures"] == 0
        row = harness.conn.execute(
            "SELECT status FROM workflow_steps WHERE workflow_id=? "
            "AND step_id='S1'", (wf["id"],)).fetchone()
        assert row["status"] in ("pending", "running")
        # The failed phase did not corrupt state: a new workflow dispatches.
        after_task = harness.create_task("T-AFTER")
        after_wf = harness.create_workflow(
            after_task, {"steps": [{"id": "S1", "title": "s1",
                                    "role": "tester"}]})
        started = harness.executor.start(harness.conn, after_wf["id"])
        assert started == ["S1"]
    finally:
        harness.close()


# ---------------------------------------------------------------------------
# Crash point / restart / lease expiry
# ---------------------------------------------------------------------------


def test_crash_point_after_dispatch_commit_recovers_across_restart(
        tmp_path, monkeypatch):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        task_id = harness.create_task("T-CRASH")
        wf = harness.create_workflow(task_id, {"steps": [
            {"id": "S1", "title": "s1", "role": "developer"},
            {"id": "S2", "title": "s2", "role": "tester",
             "depends_on": ["S1"]},
        ]})
        wid = wf["id"]
        harness.executor.script("S2", RoleAction(kind="submit"))
        original_advance = wf_service.advance

        def crashing_advance(*args, **kwargs):
            result = original_advance(*args, **kwargs)
            if result.get("started"):
                raise InjectedCrash("crash after dispatch commit")
            return result

        monkeypatch.setattr(wf_service, "advance", crashing_advance)
        with pytest.raises(InjectedCrash):
            harness.executor.start(harness.conn, wid)
        monkeypatch.setattr(wf_service, "advance", original_advance)

        # The dispatch transaction committed before the crash; the step/run
        # and lease are durable across a fresh process connection.
        harness.restart()
        step = harness.conn.execute(
            "SELECT status, run_id, lease_id FROM workflow_steps "
            "WHERE workflow_id=? AND step_id='S1'", (wid,)).fetchone()
        assert step["status"] == "running"
        assert step["run_id"]
        assert leases.active(harness.conn, "step", f"{wid}:S1") is not None
        runs_service.set_status(
            harness.conn, step["run_id"], "running",
            from_statuses=("created",))

        wf_service.submit_step(
            harness.conn, wid, "S1", "developer", "recovered",
            run_id=step["run_id"])
        result = harness.executor.run_until_idle(harness.conn, wid)
        statuses = {
            row["step_id"]: row["status"]
            for row in harness.conn.execute(
                "SELECT step_id, status FROM workflow_steps "
                "WHERE workflow_id=?", (wid,))
        }
        assert statuses == {"S1": "approved", "S2": "approved"}
        assert any(event["step_id"] == "S2" for event in result["events"])
    finally:
        harness.close()


def test_restart_preserves_running_step_and_lease(tmp_path, monkeypatch):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        task_id = harness.create_task("T-RESTART")
        wf = harness.create_workflow(task_id, {"steps": [
            {"id": "S1", "title": "s1", "role": "developer"},
            {"id": "S2", "title": "s2", "role": "tester",
             "depends_on": ["S1"]},
        ]})
        wid = wf["id"]
        harness.executor.script("S1", RoleAction(kind="hold"))
        harness.executor.script("S2", RoleAction(kind="submit"))
        started = harness.executor.start(harness.conn, wid)
        harness.executor.apply_started(harness.conn, wid, started)
        step = harness.conn.execute(
            "SELECT status, run_id, lease_id FROM workflow_steps "
            "WHERE workflow_id=? AND step_id='S1'", (wid,)).fetchone()
        assert step["status"] == "running"
        run_id = step["run_id"]
        lease_id = step["lease_id"]

        harness.clock.advance(seconds=30)
        harness.restart()

        after = harness.conn.execute(
            "SELECT status, run_id, lease_id FROM workflow_steps "
            "WHERE workflow_id=? AND step_id='S1'", (wid,)).fetchone()
        assert after["status"] == "running"
        assert after["run_id"] == run_id
        lease = harness.conn.execute(
            "SELECT status, fence FROM leases WHERE id=?", (lease_id,)
        ).fetchone()
        assert lease["status"] == "active"
        assert lease["fence"] == 1
        run = harness.conn.execute(
            "SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()
        assert run["status"] == "running"

        wf_service.submit_step(
            harness.conn, wid, "S1", "developer", "done", run_id=run_id)
        harness.executor.run_until_idle(harness.conn, wid)
        statuses = {
            row["step_id"]: row["status"]
            for row in harness.conn.execute(
                "SELECT step_id, status FROM workflow_steps "
                "WHERE workflow_id=?", (wid,))
        }
        assert statuses == {"S1": "approved", "S2": "approved"}
    finally:
        harness.close()


def test_lease_expiry_rejects_submit_and_redispatch_increments_fence(
        tmp_path, monkeypatch):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        task_id = harness.create_task("T-LEASE")
        wf = harness.create_workflow(
            task_id, {"steps": [{"id": "S1", "title": "s1",
                                 "role": "developer"}]})
        wid = wf["id"]
        started = harness.executor.start(harness.conn, wid)
        assert started == ["S1"]
        step_row = harness.conn.execute(
            "SELECT * FROM workflow_steps WHERE workflow_id=? "
            "AND step_id='S1'", (wid,)).fetchone()
        step = dict(step_row)
        run_id = step["run_id"]
        runs_service.set_status(
            harness.conn, run_id, "running", from_statuses=("created",))

        harness.clock.advance(seconds=10)
        assert wf_service.renew_step_lease_for_run(harness.conn, run_id) is True
        renewed = harness.conn.execute(
            "SELECT expires_at FROM leases WHERE id=?", (step["lease_id"],)
        ).fetchone()
        assert renewed["expires_at"] > harness.clock.now_iso()

        harness.clock.advance(seconds=config.LEASE_TTL_SECONDS + 5)
        with pytest.raises(ConflictError, match="lease_expired"):
            wf_service.submit_step(
                harness.conn, wid, "S1", "developer", "late",
                run_id=run_id)
        lease = harness.conn.execute(
            "SELECT status, fence FROM leases WHERE id=?", (step["lease_id"],)
        ).fetchone()
        assert lease["status"] == "expired"
        assert harness.conn.execute(
            "SELECT status FROM workflow_steps WHERE workflow_id=? "
            "AND step_id='S1'", (wid,)).fetchone()["status"] == "running"

        replacement = leases.acquire(
            harness.conn, "step", f"{wid}:S1", holder="developer")
        assert replacement["fence"] == 2
        with pytest.raises(ConflictError, match="lease_expired"):
            leases.assert_step(harness.conn, step, run_id=run_id)
    finally:
        harness.close()


# ---------------------------------------------------------------------------
# Delivery queue overflow + restart recovery
# ---------------------------------------------------------------------------


class _Plan:
    executable = "claude"
    args_new: list[str] = []
    args_resume: list[str] = []
    ctx: dict = {}
    cwd = "."
    env: dict = {}
    timeout_seconds = 1.0
    model_pool: list[str] = []
    context_window_floor = None
    runtime_id = "claude-code"
    workspace_path = "."
    sandbox_policy: dict = {}
    prompt = "p"
    wake_note = None
    task_id = None
    slice_key = None
    slice_id = None
    stage = None


@pytest.fixture
def _restore_daemon_manager():
    original = daemon_service.get_manager()
    perf_metrics.reset_delivery_queue_stats()
    yield
    try:
        current = daemon_service.get_manager()
        if current is not None and current is not original:
            current.shutdown()
    except Exception:
        pass
    shutdown_service.reset_shutdown()
    daemon_service.bind_manager(original)
    perf_metrics.reset_delivery_queue_stats()


def test_queue_overflow_bounds_memory_and_recovers_persisted_after_restart(
        tmp_path, monkeypatch, _restore_daemon_manager):
    pytest.importorskip("anvil.graph")
    from tests.graph.conftest import make_env, seed_task_run
    from tests.graph.test_run_delivery_flow import _busy_role, _setup

    env = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "DELIVERY_QUEUE_MAX_DEPTH", 2)
    mgr, _counters = _setup(env, monkeypatch)
    _busy_role(mgr)
    runs = [seed_task_run(env, f"T-Q{i}") for i in range(5)]
    conn = open_conn(env["db_path"])
    try:
        for index, run in enumerate(runs):
            result = mgr.enqueue_run_delivery(
                conn, run["id"], priority=100 + index)
            assert result["queued"] is True
            assert result["queue_backpressure"] is (index >= 2)
        role = mgr._role("dev")
        assert len(role.queue) == 2
        assert role.queue_overflow is True
        persisted = run_delivery.queued_for_role(conn, "dev")
        assert len(persisted) == 5
        snapshot = perf_metrics.snapshot()["delivery_queue"]
        assert snapshot["backpressure_total"] == 3
        assert snapshot["roles"]["dev"]["saturated"] is True
        audit = conn.execute(
            "SELECT COUNT(*) FROM audit WHERE action='queue.backpressure'"
        ).fetchone()[0]
        assert audit == 1
        mgr.shutdown()
        shutdown_service.reset_shutdown()

        restarted = daemon_service.DaemonManager(env["db_path"], enabled=False)
        daemon_service.bind_manager(restarted)
        assert len(restarted._role("dev").queue) == 2
        delivered: list[str] = []
        restarted.on_resolve_delivery = lambda _conn, _rid: _Plan()
        restarted.on_project = lambda *args, **kwargs: None
        monkeypatch.setattr(
            restarted, "_switch_context_locked",
            lambda _conn, _role, item: delivered.append(item.run_id) or True)
        for _ in range(10):
            restarted.reconcile_persisted_deliveries(conn)
            if len(delivered) == len(runs):
                break
        assert delivered == [run["id"] for run in runs]
        assert len(set(delivered)) == len(runs)
        assert run_delivery.queued_for_role(conn, "dev") == []
        for run in runs:
            row = run_delivery.get(conn, run["id"])
            assert row["status"] == "delivered"
            assert row["attempts"] == 1
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Migration crash recovery
# ---------------------------------------------------------------------------


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_crash_mid_migration_rolls_back_and_rerun_matches_clean_run(
        tmp_path):
    from tests.test_v18x_migrate import _logical_digest, _seed_v4

    source = _seed_v4(tmp_path / "v4.db")
    source_digest = _sha256(source)

    clean = tmp_path / "clean.db"
    summary = migrate_offline(str(source), str(clean))
    assert summary["ok"] is True
    expected_digest = _logical_digest(clean)

    target = tmp_path / "crashed.db"
    crash_code = (
        "import os, sys\n"
        "from anvil.db import v18x_migrate\n"
        "def crash(tgt, plan):\n"
        "    tgt.execute(\"INSERT INTO settings (key, value, updated_at) \"\n"
        "                \"VALUES ('partial-migration','1',\"\n"
        "                \"'2026-01-01T00:00:00+00:00') \"\n"
        "                \"ON CONFLICT(key) DO UPDATE SET value='1'\")\n"
        "    os._exit(17)\n"
        "v18x_migrate._apply = crash\n"
        "v18x_migrate.migrate_offline(sys.argv[1], sys.argv[2])\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", crash_code, str(source), str(target)],
        cwd=str(DEV_ROOT), capture_output=True, text=True, timeout=60)
    assert proc.returncode == 17, proc.stderr

    # The aborted transaction must not leave observable partial rows.
    raw = sqlite3.connect(str(target))
    try:
        tables = {
            row[0] for row in raw.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")
        }
        if "settings" in tables:
            partial = raw.execute(
                "SELECT COUNT(*) FROM settings WHERE key='partial-migration'"
            ).fetchone()[0]
            assert partial == 0
        if "workflow_slices" in tables:
            assert raw.execute(
                "SELECT COUNT(*) FROM workflow_slices").fetchone()[0] == 0
    finally:
        raw.close()

    recovered = migrate_offline(str(source), str(target))
    assert recovered["ok"] is True
    assert _logical_digest(target) == expected_digest
    assert _sha256(source) == source_digest
