"""#468: deterministic scenario harness (fake clock / role executor / runtime /
fault injection) and Loop/Cycle failure replay."""
from __future__ import annotations

import sqlite3

import pytest

from anvil.services import invariant_audit, runs as runs_service
from anvil.services import workflow as wf_service
from tests.runtime_model import (
    FakeClock,
    FakeOrchestrator,
    FakeRoleExecutor,
    FakeRuntime,
    FaultInjector,
    RoleAction,
    ScenarioHarness,
    loop_failure_definition,
    replay_loop_failure,
)


# ---------------------------------------------------------------------------
# Fake clock
# ---------------------------------------------------------------------------


class _TargetModule:
    """Module-like holder exposing imported clock helpers for patching."""

    def __init__(self):
        from datetime import datetime, timezone
        from anvil.util import now_iso, now_utc

        self.datetime = datetime
        self.timezone = timezone
        self.now_iso = now_iso
        self.now_utc = now_utc


def test_fake_clock_installs_and_advances_deterministically(monkeypatch):
    target = _TargetModule()
    original_now = target.now_iso
    clock = FakeClock("2026-01-01T00:00:00+00:00")

    clock.install(monkeypatch, modules=[target])

    assert target.now_iso() == "2026-01-01T00:00:00+00:00"
    assert target.now_utc().isoformat() == "2026-01-01T00:00:00+00:00"
    assert target.datetime.now(target.timezone.utc).isoformat() == (
        "2026-01-01T00:00:00+00:00")

    clock.advance(seconds=90)
    assert target.now_iso() == "2026-01-01T00:01:30+00:00"
    assert target.datetime.now(target.timezone.utc).isoformat() == (
        "2026-01-01T00:01:30+00:00")
    assert clock.monotonic() == pytest.approx(90.0)
    assert original_now is not None


def test_fake_clock_rejects_naive_and_accepts_set(monkeypatch):
    clock = FakeClock("2026-02-03T04:05:06+00:00")
    assert clock.now_iso() == "2026-02-03T04:05:06+00:00"
    clock.set("2026-03-01T00:00:00Z")
    assert clock.now_iso() == "2026-03-01T00:00:00+00:00"
    with pytest.raises(ValueError):
        FakeClock("not-a-timestamp")


# ---------------------------------------------------------------------------
# Fault injection
# ---------------------------------------------------------------------------


def test_fault_injector_sqlite_busy_once_then_retry_succeeds(tmp_path, monkeypatch):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        task_id = harness.create_task("T-FAULT")
        wf = harness.create_workflow(
            task_id, {"steps": [{"id": "S1", "title": "s1",
                                 "role": "developer"}]})
        wid = wf["id"]
        started = harness.executor.start(harness.conn, wid)
        assert started == ["S1"]
        run_id = harness.executor.run_id_for(wid, "S1")
        step = harness.conn.execute(
            "SELECT lease_id, fence_token FROM workflow_steps "
            "WHERE workflow_id=? AND step_id='S1'", (wid,)).fetchone()

        harness.faults.fail_sql(
            "UPDATE workflow_steps", times=1,
            error=sqlite3.OperationalError("database is locked"))
        faulty = harness.faults.wrap(harness.conn)
        with pytest.raises(sqlite3.OperationalError, match="database is locked"):
            wf_service.submit_step(
                faulty, wid, "S1", "developer", "done", run_id=run_id)
        faulty.rollback()
        assert harness.conn.execute(
            "SELECT status FROM workflow_steps WHERE workflow_id=? "
            "AND step_id='S1'", (wid,)).fetchone()["status"] == "running"
        assert harness.faults.fired == 1

        result = wf_service.submit_step(
            harness.conn, wid, "S1", "developer", "done", run_id=run_id)
        assert result["steps"][0]["status"] == "approved"
        assert harness.faults.fired == 1
        assert step["lease_id"]
    finally:
        harness.close()


def test_fault_injector_commit_failure_rolls_back_and_can_retry(tmp_path, monkeypatch):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        task_id = harness.create_task("T-COMMIT")
        wf = harness.create_workflow(
            task_id, {"steps": [{"id": "S1", "title": "s1",
                                 "role": "developer"}]})
        wid = wf["id"]
        harness.executor.start(harness.conn, wid)

        faults = FaultInjector()
        faults.fail_commit(times=1,
                           error=sqlite3.OperationalError("disk I/O error"))
        faulty = faults.wrap(harness.conn)
        faulty.execute(
            "UPDATE tasks SET title='changed' WHERE id=?", (task_id,))
        with pytest.raises(sqlite3.OperationalError):
            faulty.commit()
        faulty.rollback()
        assert harness.conn.execute(
            "SELECT title FROM tasks WHERE id=?", (task_id,)).fetchone()[0] != (
                "changed")
        faulty.execute(
            "UPDATE tasks SET title='changed' WHERE id=?", (task_id,))
        faulty.commit()
        assert harness.conn.execute(
            "SELECT title FROM tasks WHERE id=?", (task_id,)).fetchone()[0] == (
                "changed")
        assert faulty.commits == 2
    finally:
        harness.close()


def test_query_counting_connection_records_sql(tmp_path, monkeypatch):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        counted = FaultInjector().wrap(harness.conn)
        counted.execute("SELECT 1").fetchone()
        counted.execute("SELECT 2").fetchone()
        counted.commit()
        assert len(counted.queries) == 2
        assert counted.queries[0].strip().upper() == "SELECT 1"
        assert counted.commits == 1
    finally:
        harness.close()


# ---------------------------------------------------------------------------
# Fake runtime / orchestrator / executor
# ---------------------------------------------------------------------------


def test_fake_runtime_spawn_probe_terminate(tmp_path):
    runtime = FakeRuntime(runtime_id="rt-fake")
    handle = runtime.spawn("/bin/fake", ["--run"], "/tmp", {"A": "1"})
    assert handle.pid == 1001
    assert handle.native_session_id == "fake-session-1001"
    assert runtime.spawned[-1]["args"] == ["--run"]

    probe = runtime.probe(handle.native_session_id)
    assert probe.alive is True
    assert probe.exit_code is None

    runtime.terminate(handle.native_session_id)
    assert runtime.terminated == [handle.native_session_id]
    after = runtime.probe(handle.native_session_id)
    assert after.alive is False
    assert after.exit_code == 0


def test_fake_orchestrator_records_and_injects_pump_fault():
    faults = FaultInjector()
    orchestrator = FakeOrchestrator(faults=faults)
    orchestrator.pump("db", "R1", "wake", {"x": 1})
    assert orchestrator.pumps == [("R1", "wake", {"x": 1})]

    faults.fail_point("pump", times=1,
                      error=RuntimeError("pump failed"))
    with pytest.raises(RuntimeError, match="pump failed"):
        orchestrator.pump("db", "R2", "wake", {})
    orchestrator.pump("db", "R2", "wake", {})
    assert orchestrator.pumps[-1] == ("R2", "wake", {})
    assert faults.fired == 1


def test_harness_tick_uses_fake_clock_and_records_pumps(tmp_path, monkeypatch):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        sched = harness.tick()
        assert sched.last_tick_ms >= 0.0
        assert "advance.advance_workflows" in sched.last_phase_timings_ms
        # Restart-style run recovery injects a wake pump through the fake
        # orchestrator without spawning a real process.
        task_id = harness.create_task("T-TICK")
        wf = harness.create_workflow(
            task_id, {"steps": [{"id": "S1", "title": "s1",
                                 "role": "developer"}]})
        harness.executor.start(harness.conn, wf["id"])
        run_id = harness.executor.run_id_for(wf["id"], "S1")
        runs_service.set_status(
            harness.conn, run_id, "suspended",
            suspend_kind="system_restart", from_statuses=("created",))
        harness.clock.advance(seconds=5)
        harness.tick()
        assert any(run_id == call[0] for call in harness.orchestrator.pumps)
    finally:
        harness.close()


def test_role_executor_scripts_submit_and_fail_with_deterministic_ids(
        tmp_path, monkeypatch):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        task_id = harness.create_task("T-EXEC")
        wf = harness.create_workflow(task_id, {"steps": [
            {"id": "S1", "title": "one", "role": "developer"},
            {"id": "S2", "title": "two", "role": "developer",
             "depends_on": ["S1"]},
        ]})
        harness.executor.script("S1", RoleAction(kind="submit", summary="ok"))
        harness.executor.script("S2", RoleAction(
            kind="fail", reason="boom", failure_class="agent_exit_1"))
        result = harness.executor.run_until_idle(harness.conn, wf["id"])
        assert [entry["step_id"] for entry in result["events"]] == [
            "S1", "S2"]
        assert [entry["run_id"] for entry in result["events"]] == [
            "run-0001", "run-0002"]
        statuses = {
            row["step_id"]: row["status"]
            for row in harness.conn.execute(
                "SELECT step_id, status FROM workflow_steps "
                "WHERE workflow_id=?", (wf["id"],))
        }
        assert statuses == {"S1": "approved", "S2": "failed"}
        # Fake runtime was not asked to spawn a real process.
        assert harness.runtime.spawned == []
    finally:
        harness.close()


# ---------------------------------------------------------------------------
# Loop / Cycle failure replay
# ---------------------------------------------------------------------------


def test_loop_failure_definition_expands_two_cycles_and_body():
    definition = loop_failure_definition(concurrency="parallel")
    loop = definition["steps"][0]["loop"]
    assert [cycle["key"] for cycle in loop["cycles"]] == ["C1", "C2"]
    assert [body["id"] for body in loop["body"]] == ["implement", "verify"]
    assert all(cycle["blocked_by"] == [] for cycle in loop["cycles"])


def test_replay_loop_cycle_failure_is_deterministic(tmp_path, monkeypatch):
    first = replay_loop_failure(
        tmp_path / "first", monkeypatch,
        fail_steps=("C1.implement",))
    second = replay_loop_failure(
        tmp_path / "second", monkeypatch,
        fail_steps=("C1.implement",))
    try:
        assert first["trace"] == second["trace"]
        assert first["steps"] == second["steps"]
        assert first["timestamps"] == second["timestamps"]
        assert first["timestamps"]
        assert set(first["timestamps"]) == {"2026-01-01T00:00:00+00:00"}
        assert first["audit"]["counts"] == second["audit"]["counts"]
        assert first["workflow_status"] == "running"
        # The fake clock controls persisted service timestamps too.
        created_at = first["harness"].conn.execute(
            "SELECT created_at FROM workflows WHERE id=?",
            (first["workflow_id"],)).fetchone()[0]
        assert created_at == "2026-01-01T00:00:00+00:00"
        updated_at = first["harness"].conn.execute(
            "SELECT updated_at FROM workflow_steps WHERE workflow_id=? "
            "AND step_id='deliver.C1.implement'",
            (first["workflow_id"],)).fetchone()[0]
        assert updated_at == "2026-01-01T00:00:00+00:00"
    finally:
        first["harness"].close()
        second["harness"].close()


def test_replay_loop_failure_retains_c1_failed_and_does_not_skip_c2_lane(
        tmp_path, monkeypatch):
    result = replay_loop_failure(
        tmp_path, monkeypatch, blocked_by=True, fail_steps=("C1.implement",))
    try:
        by_id = result["steps"]
        assert by_id["deliver.C1.implement"] == "failed"
        # #469: terminal failure cleans the unreachable pending closure; the
        # later cycle is never dispatched and its pending Slices are skipped.
        assert by_id["deliver.C2.implement"] == "skipped"
        assert by_id["deliver.C2.verify"] == "skipped"
        assert by_id["deliver.C1.verify"] == "skipped"
        started = [event["step_id"] for event in result["trace"]
                   if event["event"] == "started"]
        assert started == ["deliver.C1.implement"]
        # No dangling pending Slice remains under the failed closure.
        assert result["audit"]["ok"] is True, result["audit"]["violations"]
    finally:
        result["harness"].close()


def test_replay_parallel_loop_failure_lane_barrier_blocks_continuation(
        tmp_path, monkeypatch):
    result = replay_loop_failure(
        tmp_path, monkeypatch, blocked_by=False,
        fail_steps=("C1.implement", "C2.implement"))
    try:
        by_id = result["steps"]
        # #469: even without cycle blocked_by, the same Lane's next cycle is
        # not dispatched after C1.implement fails. #495 follow-up: the Lane
        # barrier keeps later-cycle Slices pending/recoverable instead of
        # permanently skipping them as upstream_failed.
        assert by_id["deliver.C1.implement"] == "failed"
        assert by_id["deliver.C1.verify"] == "skipped"
        assert by_id["deliver.C2.implement"] == "pending"
        assert by_id["deliver.C2.verify"] == "pending"
        started = [event["step_id"] for event in result["trace"]
                   if event["event"] == "started"]
        assert started == ["deliver.C1.implement"]
        assert result["audit"]["ok"] is True, result["audit"]["violations"]
    finally:
        result["harness"].close()


def test_harness_restart_keeps_persisted_state_and_clock(tmp_path, monkeypatch):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        task_id = harness.create_task("T-RESTART")
        wf = harness.create_workflow(
            task_id, {"steps": [{"id": "S1", "title": "s1",
                                 "role": "developer"}]})
        harness.executor.script("S1", RoleAction(kind="hold"))
        harness.executor.run_until_idle(harness.conn, wf["id"])
        harness.clock.advance(seconds=30)
        expected_now = harness.clock.now_iso()

        harness.restart()

        assert harness.clock.now_iso() == expected_now == (
            "2026-01-01T00:00:30+00:00")
        row = harness.conn.execute(
            "SELECT status FROM workflow_steps WHERE workflow_id=? "
            "AND step_id='S1'", (wf["id"],)).fetchone()
        assert row["status"] == "running"

        # Complete the held step after the simulated crash/restart.
        run_id = harness.executor.run_id_for(wf["id"], "S1")
        wf_service.submit_step(
            harness.conn, wf["id"], "S1", "developer", "done", run_id=run_id)
        row = harness.conn.execute(
            "SELECT status, updated_at FROM workflow_steps "
            "WHERE workflow_id=? AND step_id='S1'", (wf["id"],)).fetchone()
        assert row["status"] == "approved"
        assert row["updated_at"] == expected_now
    finally:
        harness.close()


def test_harness_refuses_invalid_definition_and_closes_cleanly(
        tmp_path, monkeypatch):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    task_id = harness.create_task("T-BAD")
    with pytest.raises(Exception):
        harness.create_workflow(task_id, {"steps": []})
    harness.close()
    assert harness.closed is True


def test_late_imports_follow_clock_and_id_restoration(tmp_path, monkeypatch):
    from anvil import util

    with monkeypatch.context() as patch:
        harness = ScenarioHarness(tmp_path, patch)
        try:
            from anvil.util import new_id, now_iso, now_utc

            assert now_iso() == harness.clock.now_iso()
            assert now_utc() == harness.clock.now()
            assert new_id().startswith("id-")
        finally:
            harness.close()

    assert now_iso is util.now_iso
    assert now_utc is util.now_utc
    assert new_id is util.new_id
    assert not new_id().startswith("id-")
