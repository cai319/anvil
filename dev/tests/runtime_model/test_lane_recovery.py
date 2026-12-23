"""#469: Lane failure barrier, retry priority and failed-Slice recovery."""
from __future__ import annotations

from anvil.services import durable_recovery, execution_read_model
from anvil.services import human_todos
from anvil.services import invariant_audit
from anvil.services import workflow as wf_service
from tests.runtime_model import (
    RoleAction,
    ScenarioHarness,
    loop_failure_definition,
)


def _multi_cycle_definition(cycles=("C1", "C2", "C3", "C4"),
                            *, blocked_by: bool = False) -> dict:
    definition = loop_failure_definition(
        concurrency="parallel" if not blocked_by else "serial",
        blocked_by=blocked_by)
    loop = definition["steps"][0]["loop"]
    loop["cycles"] = [
        {"key": key, "title": key,
         "blocked_by": [] if not blocked_by or index == 0 else [cycles[index - 1]]}
        for index, key in enumerate(cycles)
    ]
    return definition


def _step_statuses(harness, workflow_id: str) -> dict[str, str]:
    return {
        row["step_id"]: row["status"]
        for row in harness.conn.execute(
            "SELECT step_id, status FROM workflow_steps "
            "WHERE workflow_id=? ORDER BY rowid", (workflow_id,))
    }


def test_parallel_loop_failure_blocks_same_lane_later_cycles(
        tmp_path, monkeypatch):
    """C2 implement fails -> C3/C4 same lane are never dispatched."""
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        task_id = harness.create_task("T-1")
        wf = harness.create_workflow(
            task_id, _multi_cycle_definition(blocked_by=False))
        wid = wf["id"]
        harness.executor.script(
            "deliver.C2.implement",
            RoleAction(kind="fail", reason="boom", failure_class="agent_exit_1"))

        result = harness.executor.run_until_idle(harness.conn, wid)

        statuses = _step_statuses(harness, wid)
        started = [event["step_id"] for event in result["trace"]
                   if event["event"] == "started"]
        assert statuses["deliver.C1.implement"] == "approved"
        assert statuses["deliver.C1.verify"] == "approved"
        assert statuses["deliver.C2.implement"] == "failed"
        assert "deliver.C3.implement" not in started
        assert "deliver.C4.implement" not in started
        assert statuses["deliver.C3.implement"] != "running"
        assert statuses["deliver.C4.implement"] != "running"
    finally:
        harness.close()


def test_lane_pipeline_advances_after_logical_step_done_without_waiting_siblings(
        tmp_path, monkeypatch):
    """C2 implement may start once C1 implement is approved, even if C1 verify is running."""
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        task_id = harness.create_task("T-1")
        wf = harness.create_workflow(
            task_id, _multi_cycle_definition(("C1", "C2"), blocked_by=False))
        wid = wf["id"]
        harness.executor.script("deliver.C1.implement", RoleAction(kind="hold"))
        harness.executor.script("deliver.C1.verify", RoleAction(kind="hold"))
        harness.executor.script("deliver.C2.implement", RoleAction(kind="hold"))

        first = harness.executor.run_until_idle(harness.conn, wid)
        statuses = _step_statuses(harness, wid)
        started_first = [event["step_id"] for event in first["trace"]
                         if event["event"] == "started"]
        assert statuses["deliver.C1.implement"] == "running"
        assert started_first == ["deliver.C1.implement"]

        # Approve C1 implement; C1 verify and C2 implement may now run.
        run_id = harness.executor.run_id_for(wid, "deliver.C1.implement")
        from anvil.services import task_workspace
        evidence_ref = ".anvil/evidence.md"
        evidence_file = task_workspace.path_for(task_id) / evidence_ref
        evidence_file.parent.mkdir(parents=True, exist_ok=True)
        evidence_file.write_text("evidence", encoding="utf-8")
        wf_service.submit_step(
            harness.conn, wid, "deliver.C1.implement", "developer", "done",
            run_id=run_id,
            evidence=[{"kind": "file", "ref": evidence_ref}])
        harness.executor.scripts.pop("deliver.C1.implement")
        second = harness.executor.run_until_idle(harness.conn, wid)
        statuses = _step_statuses(harness, wid)
        started_second = [event["step_id"] for event in second["trace"]
                          if event["event"] == "started"]
        assert statuses["deliver.C1.implement"] == "approved"
        assert statuses["deliver.C1.verify"] == "running"
        assert "deliver.C2.implement" in started_second
        assert statuses["deliver.C2.implement"] == "running"
    finally:
        harness.close()


def test_retry_priority_prefers_retrying_pending_over_fresh_pending(
        tmp_path, monkeypatch):
    """With one role slot, a pending retry dispatches before a fresh pending."""
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        task_id = harness.create_task("T-1")
        wf = harness.create_workflow(task_id, {"steps": [
            {"id": "S_FRESH", "title": "fresh", "role": "developer"},
            {"id": "S_RETRY", "title": "retry", "role": "developer"},
        ]})
        wid = wf["id"]
        harness.conn.execute(
            "UPDATE workflow_steps SET recovery_count=1, "
            "failure_reason='agent_exit_1', "
            "next_retry_at='2025-12-31T23:59:00+00:00' "
            "WHERE workflow_id=? AND step_id='S_RETRY'", (wid,))
        harness.conn.commit()

        started = harness.executor.start(harness.conn, wid)

        assert started == ["S_RETRY"]
        statuses = _step_statuses(harness, wid)
        assert statuses["S_RETRY"] == "running"
        assert statuses["S_FRESH"] == "pending"
    finally:
        harness.close()


def test_read_model_exposes_blocked_reasons_for_lane_and_retry(
        tmp_path, monkeypatch):
    harness = ScenarioHarness(tmp_path, monkeypatch)
    try:
        task_id = harness.create_task("T-1")
        wf = harness.create_workflow(
            task_id, _multi_cycle_definition(("C1", "C2", "C3"), blocked_by=False))
        wid = wf["id"]
        now = harness.clock.now_iso()
        future = "2999-01-01T00:00:00+00:00"
        harness.conn.execute(
            "UPDATE workflow_steps SET status='approved', updated_at=? "
            "WHERE workflow_id=? AND step_id IN (?, ?)",
            (now, wid, "deliver.C1.implement", "deliver.C1.verify"))
        harness.conn.execute(
            "UPDATE workflow_steps SET status='pending', recovery_count=1, "
            "failure_reason='agent_exit_1', next_retry_at=?, updated_at=? "
            "WHERE workflow_id=? AND step_id='deliver.C2.implement'",
            (future, now, wid))
        harness.conn.commit()

        current = wf_service.get_workflow(harness.conn, wid)
        diag = wf_service.explain_dispatch(harness.conn, current)
        pending = {item["step_id"]: item for item in diag["pending"]}
        assert pending["deliver.C2.implement"]["blocked_reason"] == "retry_backoff"
        assert pending["deliver.C2.verify"]["blocked_reason"] == "failed_dependency"
        assert pending["deliver.C3.implement"]["blocked_reason"] == "lane_barrier"

        steps = {step["step_id"]: step for step in current["steps"]}
        assert steps["deliver.C3.implement"]["blocked_reason"] == "lane_barrier"
        slices = {
            row["slice_id"]: row
            for row in execution_read_model.list_slices(harness.conn, wid)["slices"]
        }
        assert slices["deliver.C3.implement"]["blocked_reason"] == "lane_barrier"
        assert slices["deliver.C2.verify"]["blocked_reason"] == "failed_dependency"
        assert slices["deliver.C2.implement"]["blocked_reason"] == "retry_backoff"
    finally:
        harness.close()


def _drive_until_settled(harness, workflow_id: str, *,
                         max_rounds: int = 12) -> list[dict]:
    """Run the executor, advancing the fake clock past retry backoffs."""
    rounds: list[dict] = []
    for _ in range(max_rounds):
        result = harness.executor.run_until_idle(harness.conn, workflow_id)
        rounds.append(result)
        pending_retry = harness.conn.execute(
            "SELECT 1 FROM workflow_steps WHERE workflow_id=? "
            "AND status='pending' AND next_retry_at IS NOT NULL LIMIT 1",
            (workflow_id,)).fetchone()
        if pending_retry is None:
            break
        harness.clock.advance(seconds=5)
    return rounds


def _run_counts(harness, workflow_id: str, step_id: str) -> int:
    return int(harness.conn.execute(
        "SELECT COUNT(*) AS n FROM runs WHERE workflow_id=? AND step_id=?",
        (workflow_id, step_id)).fetchone()["n"])


def test_c2_failure_blocks_lane_cycles_then_auto_retry_continues(
        tmp_path, monkeypatch):
    """#469 AC1/AC2: C2 fails -> C3..C6 wait; retry succeeds -> downstream continues."""
    harness = ScenarioHarness(
        tmp_path, monkeypatch, auto_recover=True,
        config_overrides={"AUTO_RECOVER_MAX_ATTEMPTS": 3})
    try:
        task_id = harness.create_task("T-1")
        wf = harness.create_workflow(
            task_id,
            _multi_cycle_definition(("C1", "C2", "C3", "C4", "C5", "C6"),
                                    blocked_by=False))
        wid = wf["id"]
        harness.executor.script_sequence(
            "deliver.C2.implement",
            [RoleAction(kind="fail", reason="boom",
                        failure_class="agent_exit_1"),
             RoleAction(kind="submit", summary="retry ok")])

        first = harness.executor.run_until_idle(harness.conn, wid)
        statuses = _step_statuses(harness, wid)
        started_first = [event["step_id"] for event in first["trace"]
                         if event["event"] == "started"]
        assert statuses["deliver.C1.implement"] == "approved"
        assert statuses["deliver.C1.verify"] == "approved"
        assert statuses["deliver.C2.implement"] == "pending"
        assert statuses["deliver.C2.verify"] == "pending"
        for cycle in ("C3", "C4", "C5", "C6"):
            assert f"deliver.{cycle}.implement" not in started_first
            assert statuses[f"deliver.{cycle}.implement"] == "pending"
        # The failed Slice is queued for automatic retry with bounded note.
        c2 = harness.conn.execute(
            "SELECT recovery_count, failure_note, next_retry_at "
            "FROM workflow_steps WHERE workflow_id=? AND step_id=?",
            (wid, "deliver.C2.implement")).fetchone()
        assert c2["recovery_count"] == 1
        assert c2["failure_note"]
        assert len(c2["failure_note"]) <= 2000
        assert c2["next_retry_at"]
        diag = wf_service.explain_dispatch(
            harness.conn, wf_service.get_workflow(harness.conn, wid))
        pending = {item["step_id"]: item for item in diag["pending"]}
        assert pending["deliver.C2.implement"]["blocked_reason"] == "retry_backoff"
        assert pending["deliver.C3.implement"]["blocked_reason"] == "lane_barrier"
        assert pending["deliver.C2.verify"]["blocked_reason"] == "failed_dependency"
        assert _run_counts(harness, wid, "deliver.C1.implement") == 1
        assert _run_counts(harness, wid, "deliver.C2.implement") == 1

        harness.clock.advance(seconds=5)
        rounds = _drive_until_settled(harness, wid)
        statuses = _step_statuses(harness, wid)
        assert all(statuses[f"deliver.{cycle}.{logical}"] == "approved"
                   for cycle in ("C1", "C2", "C3", "C4", "C5", "C6")
                   for logical in ("implement", "verify")), statuses
        # Only the failed Slice gets a second Attempt; passed siblings never rerun.
        assert _run_counts(harness, wid, "deliver.C2.implement") == 2
        for step_id in (
                "deliver.C1.implement", "deliver.C1.verify",
                "deliver.C2.verify", "deliver.C3.implement",
                "deliver.C3.verify"):
            assert _run_counts(harness, wid, step_id) == 1, step_id
        assert rounds
        # Duplicate delivery after completion does not create additional runs.
        harness.executor.run_until_idle(harness.conn, wid)
        assert _run_counts(harness, wid, "deliver.C2.implement") == 2
        audit = invariant_audit.audit(harness.conn)
        assert audit["ok"] is True, audit["violations"]
    finally:
        harness.close()


def test_retry_survives_restart_and_duplicate_dispatch_is_idempotent(
        tmp_path, monkeypatch):
    harness = ScenarioHarness(
        tmp_path, monkeypatch, auto_recover=True,
        config_overrides={"AUTO_RECOVER_MAX_ATTEMPTS": 3})
    try:
        task_id = harness.create_task("T-1")
        wf = harness.create_workflow(
            task_id, _multi_cycle_definition(("C1", "C2", "C3"),
                                             blocked_by=False))
        wid = wf["id"]
        harness.executor.script_sequence(
            "deliver.C2.implement",
            [RoleAction(kind="fail", reason="boom",
                        failure_class="agent_exit_1"),
             RoleAction(kind="submit", summary="retry ok")])
        harness.executor.run_until_idle(harness.conn, wid)
        assert _run_counts(harness, wid, "deliver.C2.implement") == 1

        # Process restart keeps the retry schedule and does not dispatch early.
        harness.restart()
        assert harness.executor.start(harness.conn, wid) == []
        assert _run_counts(harness, wid, "deliver.C2.implement") == 1

        harness.clock.advance(seconds=5)
        started = harness.executor.start(harness.conn, wid)
        assert started == ["deliver.C2.implement"]
        # Duplicate dispatch while running must not create another Attempt.
        assert harness.executor.start(harness.conn, wid) == []
        assert _run_counts(harness, wid, "deliver.C2.implement") == 2
    finally:
        harness.close()


def test_recovery_budget_exhaustion_creates_one_aggregate_escalation_and_cleanup(
        tmp_path, monkeypatch):
    harness = ScenarioHarness(
        tmp_path, monkeypatch, auto_recover=True,
        config_overrides={"AUTO_RECOVER_MAX_ATTEMPTS": 2})
    try:
        task_id = harness.create_task("T-1")
        wf = harness.create_workflow(
            task_id, _multi_cycle_definition(("C1", "C2", "C3", "C4", "C5", "C6"),
                                             blocked_by=False))
        wid = wf["id"]
        harness.executor.script(
            "deliver.C2.implement",
            RoleAction(kind="fail", reason="boom",
                       failure_class="agent_exit_1"))

        _drive_until_settled(harness, wid)

        statuses = _step_statuses(harness, wid)
        assert statuses["deliver.C1.implement"] == "approved"
        assert statuses["deliver.C1.verify"] == "approved"
        assert statuses["deliver.C2.implement"] == "failed"
        # Same-cycle explicit downstream closes; queued later Cycles stay
        # pending behind the failed Lane barrier.
        assert statuses["deliver.C2.verify"] == "skipped"
        for cycle in ("C3", "C4", "C5", "C6"):
            for logical in ("implement", "verify"):
                sid = f"deliver.{cycle}.{logical}"
                assert statuses[sid] == "pending", (sid, statuses[sid])

        todos = [
            todo for todo in human_todos.list_open(conn=harness.conn)
            if todo.source == "step_failure"
        ]
        assert len(todos) == 1, todos
        todo = todos[0]
        context = todo.context
        assert context["group_type"] == "cycle"
        assert context["workflow_id"] == wid
        assert context["loop_id"] == "deliver"
        assert context["cycle_key"] == "C2"
        assert context["options"] == [
            "retry_slice", "retry_cycle", "skip_slice", "revise_with_cindy"]
        assert set(context["option_labels"]) == set(context["options"])
        assert context["failed_slice_ids"] == ["deliver.C2.implement"]
        assert context["retry_targets"]["slice"] == "deliver.C2.implement"
        assert "重试该 Slice" in todo.expected_action
        assert "重试整 Cycle" in todo.expected_action
        assert "@Cindy 修订" in todo.expected_action

        # Explicit closure is closed; later-cycles remain queued, not skipped.
        slices = execution_read_model.list_slices(harness.conn, wid)["slices"]
        pending = {row["slice_id"] for row in slices
                   if row["status"] == "pending"}
        assert pending == {
            f"deliver.{cycle}.{logical}"
            for cycle in ("C3", "C4", "C5", "C6")
            for logical in ("implement", "verify")
        }
        cycles = execution_read_model.list_cycles(harness.conn, wid)
        c2 = next(c for c in cycles["cycles"] if c["cycle_key"] == "C2")
        assert c2["status"] == "failed"
        loops = cycles["loops"]
        assert loops and loops[0]["status"] == "failed"
        header_status = harness.conn.execute(
            "SELECT status FROM workflow_steps WHERE workflow_id=? "
            "AND step_id='deliver'", (wid,)).fetchone()["status"]
        assert header_status not in ("approved", "skipped")
        workflow = wf_service.get_workflow(harness.conn, wid)
        assert workflow["aggregate_status"] == "failed"
        audit = invariant_audit.audit(harness.conn)
        assert audit["ok"] is True, audit["violations"]
    finally:
        harness.close()


def test_manual_retry_after_exhaustion_reopens_closure_and_resolves_card(
        tmp_path, monkeypatch):
    harness = ScenarioHarness(
        tmp_path, monkeypatch, auto_recover=True,
        config_overrides={"AUTO_RECOVER_MAX_ATTEMPTS": 1})
    try:
        task_id = harness.create_task("T-1")
        wf = harness.create_workflow(
            task_id, _multi_cycle_definition(("C1", "C2", "C3"),
                                             blocked_by=False))
        wid = wf["id"]
        harness.executor.script(
            "deliver.C2.implement",
            RoleAction(kind="fail", reason="boom",
                       failure_class="agent_exit_1"))
        _drive_until_settled(harness, wid)
        assert _step_statuses(harness, wid)["deliver.C2.implement"] == "failed"
        todo = next(
            todo for todo in human_todos.list_open(conn=harness.conn)
            if todo.source == "step_failure")

        harness.executor.script_sequence(
            "deliver.C2.implement",
            [RoleAction(kind="submit", summary="fixed")])
        wf_service.retry_step(harness.conn, wid, "deliver.C2.implement")

        statuses = _step_statuses(harness, wid)
        assert statuses["deliver.C2.implement"] == "pending"
        assert statuses["deliver.C2.verify"] == "pending"
        assert statuses["deliver.C3.implement"] == "pending"
        assert human_todos.get(harness.conn, todo.id).state.value == "resolved"
        harness.clock.advance(seconds=1)
        _drive_until_settled(harness, wid)
        statuses = _step_statuses(harness, wid)
        assert all(statuses[step_id] == "approved" for step_id in (
            "deliver.C2.implement", "deliver.C2.verify",
            "deliver.C3.implement", "deliver.C3.verify"))
    finally:
        harness.close()


def test_multiple_failed_slices_in_one_cycle_share_one_aggregate_card(
        tmp_path, monkeypatch):
    harness = ScenarioHarness(
        tmp_path, monkeypatch, auto_recover=False)
    try:
        task_id = harness.create_task("T-1")
        definition = {
            "steps": [{
                "id": "deliver",
                "title": "交付循环",
                "loop": {
                    "concurrency": "parallel",
                    "cycles": [
                        {"key": "C1", "title": "C1", "blocked_by": []},
                        {"key": "C2", "title": "C2", "blocked_by": []},
                    ],
                    "body": [
                        {"id": "a", "title": "A", "role": "developer"},
                        {"id": "b", "title": "B", "role": "tester"},
                    ],
                },
            }],
        }
        wf = harness.create_workflow(task_id, definition)
        wid = wf["id"]
        harness.executor.script("deliver.C1.a", RoleAction(
            kind="fail", reason="a boom", failure_class="agent_exit_1"))
        harness.executor.script("deliver.C1.b", RoleAction(
            kind="fail", reason="b boom", failure_class="agent_exit_1"))

        harness.executor.run_until_idle(harness.conn, wid)

        todos = [
            todo for todo in human_todos.list_open(conn=harness.conn)
            if todo.source == "step_failure"
        ]
        assert len(todos) == 1, todos
        context = todos[0].context
        assert context["cycle_key"] == "C1"
        assert set(context["failed_slice_ids"]) == {
            "deliver.C1.a", "deliver.C1.b"}
        assert todos[0].object_id == f"{wid}:cycle:deliver:C1"
        assert invariant_audit.audit(harness.conn)["ok"] is True
    finally:
        harness.close()


def test_durable_recovery_scan_retries_generic_failed_slice(
        tmp_path, monkeypatch):
    harness = ScenarioHarness(
        tmp_path, monkeypatch, auto_recover=True,
        config_overrides={"AUTO_RECOVER_MAX_ATTEMPTS": 2})
    try:
        task_id = harness.create_task("T-1")
        wf = harness.create_workflow(task_id, {
            "steps": [{"id": "S1", "title": "s1", "role": "developer"}],
        })
        wid = wf["id"]
        now = harness.clock.now_iso()
        harness.conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, workflow_id, step_id, "
            "status, failure_class, failure_message, started_at) "
            "VALUES ('R-OLD','developer','T-1',?,'S1','failed',"
            "'agent_exit_1','boom',?)", (wid, now))
        harness.conn.execute(
            "UPDATE workflow_steps SET status='failed', run_id='R-OLD', "
            "failure_reason='agent_exit_1', recovery_count=0, ended_at=? "
            "WHERE workflow_id=? AND step_id='S1'", (now, wid))
        harness.conn.commit()

        report = durable_recovery.scan_failed_slices(
            harness.conn, now=now)

        assert report["retried"] == [f"{wid}:S1"]
        row = harness.conn.execute(
            "SELECT status, recovery_count, next_retry_at, failure_note "
            "FROM workflow_steps WHERE workflow_id=? AND step_id='S1'",
            (wid,)).fetchone()
        assert row["status"] == "pending"
        assert row["recovery_count"] == 1
        assert row["next_retry_at"]
        assert row["failure_note"] and "agent_exit_1" in row["failure_note"]

        # Second scan before backoff is a no-op (idempotent worker).
        assert durable_recovery.scan_failed_slices(
            harness.conn, now=now)["retried"] == []
    finally:
        harness.close()


def test_scan_terminal_failure_escalates_once_and_is_idempotent(
        tmp_path, monkeypatch):
    harness = ScenarioHarness(
        tmp_path, monkeypatch, auto_recover=True,
        config_overrides={"AUTO_RECOVER_MAX_ATTEMPTS": 1})
    try:
        harness.create_task("T-1")
        wf = harness.create_workflow("T-1", {
            "steps": [{"id": "S1", "title": "s1", "role": "developer"}],
        })
        wid = wf["id"]
        now = harness.clock.now_iso()
        harness.conn.execute(
            "UPDATE workflow_steps SET status='failed', recovery_count=1, "
            "failure_reason='agent_exit_1', ended_at=? "
            "WHERE workflow_id=? AND step_id='S1'", (now, wid))
        harness.conn.commit()

        first = durable_recovery.scan_failed_slices(harness.conn, now=now)
        second = durable_recovery.scan_failed_slices(harness.conn, now=now)

        assert first["escalated"] == [f"{wid}:S1"]
        assert second["escalated"] == []
        assert second["deduped"] == [f"{wid}:S1"]
        todos = [
            todo for todo in human_todos.list_open(conn=harness.conn)
            if todo.source == "step_failure"
        ]
        assert len(todos) == 1
        audits = harness.conn.execute(
            "SELECT COUNT(*) AS n FROM audit WHERE action=?",
            (durable_recovery.AUDIT_ESCALATED,)).fetchone()["n"]
        assert audits == 1
    finally:
        harness.close()


def test_revise_with_cindy_option_mentions_cindy_and_closes_card(
        tmp_path, monkeypatch):
    harness = ScenarioHarness(
        tmp_path, monkeypatch, auto_recover=True,
        config_overrides={"AUTO_RECOVER_MAX_ATTEMPTS": 1})
    try:
        harness.create_task("T-1")
        wf = harness.create_workflow("T-1", {
            "steps": [{"id": "S1", "title": "s1", "role": "developer"}],
        })
        wid = wf["id"]
        harness.executor.script("S1", RoleAction(
            kind="fail", reason="boom", failure_class="agent_exit_1"))
        _drive_until_settled(harness, wid)
        todo = next(
            todo for todo in human_todos.list_open(conn=harness.conn)
            if todo.source == "step_failure")
        result = durable_recovery.apply_escalation_option(
            harness.conn, todo.id, "revise_with_cindy")
        assert result["target"] == "cindy"
        mention = harness.conn.execute(
            "SELECT payload_json FROM activities WHERE task_id='T-1' "
            "AND kind='mention' ORDER BY id DESC LIMIT 1").fetchone()
        assert mention is not None
        assert '"target": "cindy"' in mention["payload_json"]
        assert human_todos.get(harness.conn, todo.id).state.value == "resolved"
    finally:
        harness.close()


def test_skip_and_retry_cycle_options_are_actionable(
        tmp_path, monkeypatch):
    harness = ScenarioHarness(
        tmp_path, monkeypatch, auto_recover=True,
        config_overrides={"AUTO_RECOVER_MAX_ATTEMPTS": 1})
    try:
        task_id = harness.create_task("T-1")
        wf = harness.create_workflow(
            task_id, _multi_cycle_definition(("C1", "C2"), blocked_by=False))
        wid = wf["id"]
        harness.executor.script(
            "deliver.C2.implement",
            RoleAction(kind="fail", reason="boom",
                       failure_class="agent_exit_1"))
        _drive_until_settled(harness, wid)
        todo = next(
            todo for todo in human_todos.list_open(conn=harness.conn)
            if todo.source == "step_failure")

        result = durable_recovery.apply_escalation_option(
            harness.conn, todo.id, "retry_cycle")
        assert result["retried"] == ["deliver.C2.implement"]
        statuses = _step_statuses(harness, wid)
        assert statuses["deliver.C2.implement"] == "pending"
        assert statuses["deliver.C2.verify"] == "pending"
        assert human_todos.get(harness.conn, todo.id).state.value == "resolved"

        # Fail again terminally, then choose explicit skip.
        _drive_until_settled(harness, wid)
        statuses = _step_statuses(harness, wid)
        assert statuses["deliver.C2.implement"] == "failed"
        todo2 = next(
            todo for todo in human_todos.list_open(conn=harness.conn)
            if todo.source == "step_failure")
        skip_result = durable_recovery.apply_escalation_option(
            harness.conn, todo2.id, "skip_slice")
        assert skip_result["skipped"] is True
        statuses = _step_statuses(harness, wid)
        assert statuses["deliver.C2.implement"] == "skipped"
        assert statuses["deliver.C2.verify"] == "pending"
        assert human_todos.get(harness.conn, todo2.id).state.value == "resolved"
    finally:
        harness.close()



def test_terminal_failure_keeps_later_cycle_lane_slices_pending(
        tmp_path, monkeypatch):
    """Fix 3: later-cycle Lane Slices are independent shards, not skipped."""
    harness = ScenarioHarness(
        tmp_path, monkeypatch, auto_recover=True,
        config_overrides={"AUTO_RECOVER_MAX_ATTEMPTS": 1})
    try:
        task_id = harness.create_task("T-1")
        wf = harness.create_workflow(
            task_id,
            _multi_cycle_definition(("C1", "C2", "C3", "C4", "C5", "C6"),
                                    blocked_by=False))
        wid = wf["id"]
        harness.executor.script(
            "deliver.C1.implement",
            RoleAction(kind="fail", reason="boom",
                       failure_class="agent_exit_1"))

        _drive_until_settled(harness, wid)

        statuses = _step_statuses(harness, wid)
        assert statuses["deliver.C1.implement"] == "failed"
        # Same-cycle explicit downstream is genuinely unreachable and closes.
        assert statuses["deliver.C1.verify"] == "skipped"
        # Later cycles stay recoverable/blocked instead of auto-skipped.
        for cycle in ("C2", "C3", "C4", "C5", "C6"):
            for logical in ("implement", "verify"):
                sid = f"deliver.{cycle}.{logical}"
                assert statuses[sid] == "pending", (sid, statuses[sid])
        slices = {
            row["slice_id"]: row
            for row in execution_read_model.list_slices(harness.conn, wid)["slices"]
        }
        for cycle in ("C2", "C3", "C4", "C5", "C6"):
            assert slices[f"deliver.{cycle}.implement"]["blocked_reason"] == (
                "lane_barrier")
        started = [
            row["step_id"] for row in
            harness.conn.execute(
                "SELECT step_id FROM activities WHERE task_id='T-1' "
                "AND kind='step'").fetchall()
        ]
        assert not any("C2" in sid or "C3" in sid for sid in started)
        audit = invariant_audit.audit(harness.conn)
        assert audit["ok"] is True, audit["violations"]

        # Human retry of the failed predecessor lets all queued cycles proceed.
        harness.executor.script_sequence(
            "deliver.C1.implement",
            [RoleAction(kind="submit", summary="fixed")])
        wf_service.retry_step(harness.conn, wid, "deliver.C1.implement")
        harness.clock.advance(seconds=1)
        _drive_until_settled(harness, wid)
        statuses = _step_statuses(harness, wid)
        assert all(
            statuses[f"deliver.{cycle}.{logical}"] == "approved"
            for cycle in ("C1", "C2", "C3", "C4", "C5", "C6")
            for logical in ("implement", "verify")), statuses
    finally:
        harness.close()


def test_old_lane_skipped_later_cycles_reopen_during_failure_recovery(
        tmp_path, monkeypatch):
    """Old-semantics upstream_failed lane skips are repaired to pending."""
    harness = ScenarioHarness(
        tmp_path, monkeypatch, auto_recover=True,
        config_overrides={"AUTO_RECOVER_MAX_ATTEMPTS": 1})
    try:
        task_id = harness.create_task("T-1")
        wf = harness.create_workflow(
            task_id, _multi_cycle_definition(("C1", "C2"), blocked_by=False))
        wid = wf["id"]
        now = harness.clock.now_iso()
        harness.conn.execute(
            "UPDATE workflow_steps SET status='failed', "
            "failure_reason='agent_exit_1', recovery_count=1, ended_at=? "
            "WHERE workflow_id=? AND step_id='deliver.C1.implement'",
            (now, wid))
        harness.conn.execute(
            "UPDATE workflow_steps SET status='skipped', "
            "failure_reason='upstream_failed', ended_at=? "
            "WHERE workflow_id=? AND step_id IN (?, ?, ?)",
            (now, wid, "deliver.C1.verify", "deliver.C2.implement",
             "deliver.C2.verify"))
        harness.conn.commit()

        durable_recovery.scan_failed_slices(
            harness.conn, now=now)
        harness.conn.commit()

        statuses = _step_statuses(harness, wid)
        assert statuses["deliver.C1.implement"] == "failed"
        assert statuses["deliver.C1.verify"] == "skipped"
        assert statuses["deliver.C2.implement"] == "pending"
        assert statuses["deliver.C2.verify"] == "pending"
        audit = invariant_audit.audit(harness.conn)
        assert audit["ok"] is True, audit["violations"]
    finally:
        harness.close()


def test_inbox_recovery_validates_target_and_queues_revision_once(tmp_path, monkeypatch):
    import pytest
    from anvil.services import inbox
    from anvil.services.use_cases import hitl
    from anvil.services.use_cases.errors import Conflict, Forbidden
    from anvil.services.use_cases.principal import Principal

    harness = ScenarioHarness(tmp_path, monkeypatch, auto_recover=True,
                              config_overrides={"AUTO_RECOVER_MAX_ATTEMPTS": 1})
    try:
        conn = harness.conn
        task = harness.create_task("T-1")
        wf = harness.create_workflow(task, _multi_cycle_definition(("C1", "C2")))
        sid = "deliver.C2.implement"
        harness.executor.script(sid, RoleAction(
            kind="fail", reason="boom", failure_class="agent_exit_1"))
        _drive_until_settled(harness, wf["id"])
        card = next(item for item in inbox.collect(conn)["items"]
                    if item["id"].startswith("step_failure:"))
        meta = card["meta"]
        assert not meta["can_dismiss"]
        assert meta["recovery_options"] == list(durable_recovery.OPTION_ORDER)
        todo_id = card["todo_id"]
        body = {"option": "revise_with_cindy", "step_id": sid,
                "updated_at": meta["todo_updated_at"]}
        human = Principal(role="human")
        with pytest.raises(Forbidden):
            hitl.recover_human_todo(conn, Principal(role="developer"), todo_id, body)
        for change in ({"step_id": "deliver.C1.implement"}, {"updated_at": "stale"},
                       {"option": "dismiss"}):
            with pytest.raises(Conflict):
                hitl.recover_human_todo(conn, human, todo_id, {**body, **change})
        assert human_todos.get(conn, todo_id).state.value == "open"
        result = hitl.recover_human_todo(conn, human, todo_id, body)
        assert result["state"] == "resolved"
        with pytest.raises(Conflict):
            hitl.recover_human_todo(conn, human, todo_id, body)
        assert conn.execute(
            "SELECT count(*) FROM mention_deliveries WHERE task_id=? AND state='pending'",
            (task,)).fetchone()[0] == 1
        durable_recovery.scan_failed_slices(conn)
        assert human_todos.get(conn, todo_id).state.value == "resolved"
        assert _step_statuses(harness, wf["id"])[sid] == "failed"

        # A later attempt failing at the same step still needs a fresh decision.
        harness.clock.advance(seconds=10)
        conn.execute(
            "UPDATE workflow_steps SET ended_at=? WHERE workflow_id=? AND step_id=?",
            (harness.clock.now_iso(), wf["id"], sid))
        conn.commit()
        durable_recovery.scan_failed_slices(conn)
        assert human_todos.get(conn, todo_id).state.value == "open"
    finally:
        harness.close()
