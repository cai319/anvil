"""#492: model-based randomized interleavings over the execution harness.

Seeded scenarios (deterministic random DAGs, role actions, scheduler ticks,
clock advances and simulated restarts) exercise the workflow state machine.
They assert observable behavior only:

* successful DAGs complete and leave a clean invariant audit;
* failed steps never let dependent steps run/pass; failures stay explicit as
  pending descendants reported by the read-only invariant audit;
* replaying the same seed produces identical traces and persisted statuses.
"""
from __future__ import annotations

import random

import pytest

from anvil.services import invariant_audit
from anvil.services import workflow as wf_service
from tests.runtime_model import (
    RoleAction,
    ScenarioHarness,
)

ROLES = ("developer", "tester")
SUCCESS_SEEDS = tuple(range(8))
FAILURE_SEEDS = tuple(range(6))


def _random_dag(rng: random.Random, step_count: int) -> dict:
    steps: list[dict] = []
    for index in range(step_count):
        step_id = f"S{index + 1}"
        deps: list[str] = []
        if steps and rng.random() < 0.75:
            count = rng.randint(1, min(2, len(steps)))
            deps = sorted(
                rng.sample([step["id"] for step in steps], count))
        steps.append({
            "id": step_id,
            "title": f"step {step_id}",
            "role": rng.choice(ROLES),
            "depends_on": deps,
        })
    return {"steps": steps}


def _statuses(conn, workflow_id: str) -> dict[str, str]:
    return {
        row["step_id"]: row["status"]
        for row in conn.execute(
            "SELECT step_id, status FROM workflow_steps "
            "WHERE workflow_id=? ORDER BY rowid", (workflow_id,))
    }


def _workflow_status(conn, workflow_id: str) -> str:
    row = conn.execute(
        "SELECT status FROM workflows WHERE id=?", (workflow_id,)).fetchone()
    return str(row["status"]) if row is not None else ""


def _complete_scheduler_started(harness, workflow_id: str) -> None:
    """Finish steps that a scheduler tick advanced outside the fake executor."""
    rows = harness.conn.execute(
        "SELECT step_id, role_slug, run_id FROM workflow_steps "
        "WHERE workflow_id=? AND status='running'", (workflow_id,)).fetchall()
    for row in rows:
        wf_service.submit_step(
            harness.conn, workflow_id, row["step_id"], row["role_slug"],
            "completed by fake executor", run_id=row["run_id"])


def _violations_by_kind(audit: dict) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for violation in audit["violations"]:
        result.setdefault(violation["invariant"], set()).add(
            violation["object_id"])
    return result


def _descendants(definition: dict, failed: set[str]) -> set[str]:
    deps = {step["id"]: set(step["depends_on"]) for step in definition["steps"]}
    blocked: set[str] = set()
    changed = True
    while changed:
        changed = False
        for step_id, parents in deps.items():
            if step_id in failed or step_id in blocked:
                continue
            if parents & (failed | blocked):
                blocked.add(step_id)
                changed = True
    return blocked


def _run_success_scenario(base_path, monkeypatch, seed: int) -> dict:
    rng = random.Random(seed)
    definition = _random_dag(rng, step_count=3 + seed % 3)
    harness = ScenarioHarness(base_path, monkeypatch)
    task_id = harness.create_task("T-RAND")
    workflow = harness.create_workflow(task_id, definition)
    for step in definition["steps"]:
        harness.executor.script(step["id"], RoleAction(kind="submit"))
    result = harness.executor.run_until_idle(harness.conn, workflow["id"])
    return {
        "harness": harness,
        "definition": definition,
        "workflow_id": workflow["id"],
        "events": result["events"],
        "trace": result["trace"],
        "statuses": _statuses(harness.conn, workflow["id"]),
        "workflow_status": _workflow_status(harness.conn, workflow["id"]),
        "audit": invariant_audit.audit(harness.conn),
    }


@pytest.mark.parametrize("seed", SUCCESS_SEEDS)
def test_randomized_success_interleavings_complete_cleanly(
        tmp_path, monkeypatch, seed):
    first = _run_success_scenario(tmp_path / f"a-{seed}", monkeypatch, seed)
    second = _run_success_scenario(tmp_path / f"b-{seed}", monkeypatch, seed)
    try:
        assert first["statuses"] == {step["id"]: "approved"
                                     for step in first["definition"]["steps"]}
        assert first["workflow_status"] == "done"
        assert first["audit"]["ok"] is True, first["audit"]["violations"]
        # Replaying the same seed is byte-for-byte deterministic.
        assert first["statuses"] == second["statuses"]
        assert first["events"] == second["events"]
        assert first["trace"] == second["trace"]
        # Every approved step only ran after its declared dependencies.
        seen_approved: set[str] = set()
        for event in first["events"]:
            step = next(s for s in first["definition"]["steps"]
                        if s["id"] == event["step_id"])
            assert set(step["depends_on"]) <= seen_approved
            if event["event"] == "submitted":
                seen_approved.add(step["id"])
    finally:
        first["harness"].close()
        second["harness"].close()


@pytest.mark.parametrize("seed", SUCCESS_SEEDS)
def test_randomized_ticks_clock_and_restarts_preserve_progress(
        tmp_path, monkeypatch, seed):
    rng = random.Random(1000 + seed)
    definition = _random_dag(rng, step_count=3 + seed % 3)
    harness = ScenarioHarness(tmp_path / f"ops-{seed}", monkeypatch)
    try:
        task_id = harness.create_task("T-OPS")
        workflow = harness.create_workflow(task_id, definition)
        for step in definition["steps"]:
            harness.executor.script(step["id"], RoleAction(kind="submit"))

        ops: list[str] = []
        # Deterministic preamble ensures every scenario exercises scheduler
        # ticks, a process restart and clock movement before random ops.
        harness.tick()
        _complete_scheduler_started(harness, workflow["id"])
        harness.restart()
        harness.clock.advance(seconds=5)
        ops.extend(["tick", "restart", "clock"])
        for _ in range(60):
            if all(status in ("approved", "failed", "skipped")
                   for status in _statuses(harness.conn, workflow["id"]).values()):
                break
            op = rng.choices(
                ("start", "tick", "restart", "clock"),
                weights=(6, 2, 1, 1))[0]
            ops.append(op)
            if op == "start":
                started = harness.executor.start(harness.conn, workflow["id"])
                if started:
                    harness.executor.apply_started(
                        harness.conn, workflow["id"], started)
            elif op == "tick":
                harness.tick()
                _complete_scheduler_started(harness, workflow["id"])
            elif op == "restart":
                harness.restart()
            else:
                harness.clock.advance(seconds=7)
        harness.executor.run_until_idle(harness.conn, workflow["id"])

        statuses = _statuses(harness.conn, workflow["id"])
        assert statuses == {step["id"]: "approved"
                            for step in definition["steps"]}
        assert _workflow_status(harness.conn, workflow["id"]) == "done"
        assert invariant_audit.audit(harness.conn)["ok"] is True
        assert {"tick", "restart", "clock"} <= set(ops)
    finally:
        harness.close()


def _run_failure_scenario(base_path, monkeypatch, seed: int) -> dict:
    rng = random.Random(5000 + seed)
    definition = _random_dag(rng, step_count=4 + seed % 2)
    failing = {
        step["id"] for step in definition["steps"]
        if rng.random() < 0.4
    }
    if not failing:
        failing = {definition["steps"][0]["id"]}
    harness = ScenarioHarness(base_path, monkeypatch)
    task_id = harness.create_task("T-FAIL")
    workflow = harness.create_workflow(task_id, definition)
    for step in definition["steps"]:
        if step["id"] in failing:
            harness.executor.script(
                step["id"], RoleAction(kind="fail", reason="injected",
                                       failure_class="agent_exit_1"))
        else:
            harness.executor.script(step["id"], RoleAction(kind="submit"))
    result = harness.executor.run_until_idle(harness.conn, workflow["id"])
    if seed % 2 == 0:
        harness.restart()
    return {
        "harness": harness,
        "definition": definition,
        "workflow_id": workflow["id"],
        "scripted_failures": failing,
        "events": result["events"],
        "trace": result["trace"],
        "statuses": _statuses(harness.conn, workflow["id"]),
        "workflow_status": _workflow_status(harness.conn, workflow["id"]),
        "audit": invariant_audit.audit(harness.conn),
    }


@pytest.mark.parametrize("seed", FAILURE_SEEDS)
def test_randomized_failures_never_dispatch_dependents(
        tmp_path, monkeypatch, seed):
    first = _run_failure_scenario(tmp_path / f"fa-{seed}", monkeypatch, seed)
    second = _run_failure_scenario(tmp_path / f"fb-{seed}", monkeypatch, seed)
    try:
        statuses = first["statuses"]
        failed = {
            step_id for step_id, status in statuses.items()
            if status == "failed"
        }
        assert failed, statuses
        assert failed <= first["scripted_failures"]
        expected_blocked = _descendants(first["definition"], failed)
        for step_id in expected_blocked:
            assert statuses[step_id] == "pending", (step_id, statuses)
        for step_id, status in statuses.items():
            if status in ("running", "submitted", "approved"):
                assert step_id not in expected_blocked

        violations = _violations_by_kind(first["audit"])
        for invariant in (
                "slice_concurrent_attempts", "failed_barrier_violation",
                "failed_loop_aggregated_done", "dangling_pending",
                "wait_human_todo_mismatch"):
            assert not violations.get(invariant), (invariant, violations)
        assert violations.get("failed_closure_pending", set()) == expected_blocked
        assert first["workflow_status"] != "done"
        # Same seed -> identical outcome, even with the restart interleaving.
        assert first["statuses"] == second["statuses"]
        assert first["events"] == second["events"]
        assert first["trace"] == second["trace"]
    finally:
        first["harness"].close()
        second["harness"].close()
