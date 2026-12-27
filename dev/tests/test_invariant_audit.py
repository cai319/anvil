"""#468: read-only execution invariant audit.

Covers the four invariants named by the ticket and the extra failed-barrier
guard:

* one Slice has at most one active Attempt (work run);
* failed dependencies / failure closure do not leave dangling pending Slices;
* WaitFacts and HumanTodos agree (no missing, stale or orphan wait facts);
* a Loop or Workflow containing a failed Slice is never aggregated as done;
* the audit only executes SELECTs and never mutates business state.
"""
from __future__ import annotations

import json

from anvil.db import connect
from anvil.services import human_todos
from anvil.services import invariant_audit
from anvil.util import now_iso

NOW = "2026-01-01T00:00:00+00:00"


def _conn(tmp_path):
    return connect(str(tmp_path / "invariants.db"))


def _task(conn, tid: str = "T1", *, status: str = "in_progress") -> None:
    conn.execute(
        "INSERT INTO tasks (id, title, status, scope_paths_json, "
        "acceptance_json, created_at, updated_at) VALUES (?,?,?,'[]','[]',?,?)",
        (tid, f"task {tid}", status, NOW, NOW))


def _workflow(conn, wid: str = "W1", tid: str = "T1", *,
              status: str = "running") -> None:
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?)",
        (wid, tid, "{}", status, NOW, NOW))


def _step(conn, wid: str, step_id: str, *, status: str = "pending",
          role: str = "dev", kind: str = "task", gate: int = 0,
          deps: list[str] | None = None, slice_kind: str = "plain",
          loop_header_id: str | None = None, failure_reason: str | None = None,
          title: str = "step") -> None:
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "status, kind, gate, depends_on_json, failure_reason, slice_kind, "
        "loop_header_id, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (wid, step_id, title, role, status, kind, gate,
         json.dumps(deps or []), failure_reason, slice_kind,
         loop_header_id, NOW))


def _slice(conn, wid: str, sid: str, *, status: str = "pending",
           deps: list[str] | None = None, cycle_id: str | None = None,
           cycle_key: str | None = None, loop_item_id: str | None = None,
           logical_step_id: str | None = None,
           cycle_blocked_by: list[str] | None = None,
           slice_kind: str = "flat", role: str = "dev") -> None:
    conn.execute(
        "INSERT INTO workflow_slices (id, workflow_id, slice_id, step_id, "
        "logical_step_id, cycle_id, cycle_key, loop_item_id, slice_kind, "
        "title, role_slug, depends_on_json, cycle_blocked_by_json, status, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (f"wfs-{wid}-{sid}", wid, sid, loop_item_id or sid, logical_step_id,
         cycle_id, cycle_key, loop_item_id, slice_kind, sid, role,
         json.dumps(deps or []), json.dumps(cycle_blocked_by or []),
         status, NOW, NOW))


def _run(conn, rid: str, wid: str, step_id: str, *, status: str = "running",
         role: str = "dev", task_id: str = "T1",
         run_kind: str = "work", suspend_kind: str | None = None,
         cycle_key: str | None = None) -> None:
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, workflow_id, step_id, "
        "cycle_key, status, run_kind, suspend_kind, started_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (rid, role, task_id, wid, step_id, cycle_key, status, run_kind,
         suspend_kind, NOW))


def _seed_two_cycle_workflow(conn, *, wid: str = "W1", tid: str = "T1",
                             c1_status: str = "failed",
                             c2_status: str = "pending",
                             blocked_by: bool = True) -> None:
    _task(conn, tid)
    _workflow(conn, wid, tid)
    _slice(conn, wid, "S1", status=c1_status, cycle_id="CYC1",
           cycle_key="C1", loop_item_id="LOOP1", logical_step_id="impl",
           slice_kind="loop_slice")
    _slice(conn, wid, "S2", status=c2_status, cycle_id="CYC2",
           cycle_key="C2", loop_item_id="LOOP1", logical_step_id="impl",
           slice_kind="loop_slice",
           cycle_blocked_by=["CYC1"] if blocked_by else [])
    conn.commit()


def _ids(report: dict) -> set[tuple[str, str, str]]:
    return {
        (v["invariant"], v["object_type"], v["object_id"])
        for v in report["violations"]
    }


def test_clean_database_has_no_violations(tmp_path):
    conn = _conn(tmp_path)
    try:
        _task(conn)
        _workflow(conn)
        _slice(conn, "W1", "S1", status="approved")
        conn.commit()

        report = invariant_audit.audit(conn, now=NOW)

        assert report["ok"] is True
        assert report["violations"] == []
        assert report["total"] == 0
        assert set(report["counts"]) == set(invariant_audit.INVARIANTS)
        assert all(count == 0 for count in report["counts"].values())
        assert report["audited"]["slices"] == 1
    finally:
        conn.close()


def test_single_slice_with_two_active_attempts_is_flagged(tmp_path):
    conn = _conn(tmp_path)
    try:
        _task(conn)
        _workflow(conn)
        _slice(conn, "W1", "S1", status="running", cycle_id="CYC1",
               cycle_key="C1", loop_item_id="LOOP1",
               logical_step_id="impl", slice_kind="loop_slice")
        _run(conn, "R1", "W1", "S1", status="running", cycle_key="C1")
        _run(conn, "R2", "W1", "S1", status="projecting", cycle_key="C1")
        # Reply runs are not work Attempts; terminal runs are not active.
        _run(conn, "R-REPLY", "W1", "S1", status="running",
             run_kind="reply", cycle_key="C1")
        _run(conn, "R-OLD", "W1", "S1", status="failed", cycle_key="C1")
        conn.commit()

        report = invariant_audit.audit(conn, now=NOW)

        matches = [v for v in report["violations"]
                   if v["invariant"] == "slice_concurrent_attempts"]
        assert len(matches) == 1
        violation = matches[0]
        assert violation["object_type"] == "slice"
        assert violation["object_id"] == "S1"
        assert violation["workflow_id"] == "W1"
        assert violation["task_id"] == "T1"
        assert "2" in violation["reason"]
        assert violation["evidence"]["attempt_ids"] == ["R1", "R2"]
        assert "R-REPLY" not in violation["evidence"]["attempt_ids"]
    finally:
        conn.close()


def test_reply_run_and_single_active_attempt_is_clean(tmp_path):
    conn = _conn(tmp_path)
    try:
        _task(conn)
        _workflow(conn)
        _slice(conn, "W1", "S1", status="running")
        _run(conn, "R1", "W1", "S1", status="running")
        _run(conn, "R-REPLY", "W1", "S1", status="running",
             run_kind="reply")
        conn.commit()

        report = invariant_audit.audit(conn, now=NOW)

        assert report["ok"] is True, report["violations"]
    finally:
        conn.close()


def test_failed_closure_leaves_pending_slice_as_violation(tmp_path):
    conn = _conn(tmp_path)
    try:
        _seed_two_cycle_workflow(conn)

        report = invariant_audit.audit(conn, now=NOW)

        assert ("failed_closure_pending", "slice", "S2") in _ids(report)
        violation = next(
            v for v in report["violations"]
            if v["invariant"] == "failed_closure_pending"
            and v["object_id"] == "S2")
        assert violation["workflow_id"] == "W1"
        assert "S1" in violation["reason"]
        assert violation["evidence"]["failed_dependencies"] == ["S1"]
        assert violation["evidence"]["dependency_path"] == ["S2", "S1"]
        # The failed slice itself is terminal, not a dangling pending.
        assert "S1" not in {
            v["object_id"] for v in report["violations"]
            if v["invariant"] == "failed_closure_pending"}
    finally:
        conn.close()


def test_transitive_failed_dependency_is_reported(tmp_path):
    conn = _conn(tmp_path)
    try:
        _task(conn)
        _workflow(conn)
        _slice(conn, "W1", "S1", status="failed")
        _slice(conn, "W1", "S2", status="pending", deps=["S1"])
        _slice(conn, "W1", "S3", status="pending", deps=["S2"])
        conn.commit()

        report = invariant_audit.audit(conn, now=NOW)

        violation = next(
            v for v in report["violations"]
            if v["invariant"] == "failed_closure_pending"
            and v["object_id"] == "S3")
        assert violation["reason"].endswith("S1")
        assert violation["evidence"]["dependency_path"] == ["S3", "S2", "S1"]
    finally:
        conn.close()


def test_downstream_dispatched_despite_failed_dependency_is_flagged(tmp_path):
    conn = _conn(tmp_path)
    try:
        _task(conn)
        _workflow(conn)
        _slice(conn, "W1", "S1", status="failed")
        _slice(conn, "W1", "S2", status="running", deps=["S1"])
        conn.commit()

        report = invariant_audit.audit(conn, now=NOW)

        assert ("failed_barrier_violation", "slice", "S2") in _ids(report)
        violation = next(
            v for v in report["violations"]
            if v["invariant"] == "failed_barrier_violation")
        assert "S1" in violation["reason"]
    finally:
        conn.close()


def test_pending_slice_in_done_workflow_is_dangling(tmp_path):
    conn = _conn(tmp_path)
    try:
        _task(conn)
        _workflow(conn, status="done")
        _slice(conn, "W1", "S1", status="pending")
        conn.commit()

        report = invariant_audit.audit(conn, now=NOW)

        assert ("dangling_pending", "slice", "S1") in _ids(report)
        violation = next(
            v for v in report["violations"]
            if v["invariant"] == "dangling_pending")
        assert violation["reason"] == "workflow_done"
    finally:
        conn.close()


def test_done_loop_header_with_failed_member_is_flagged(tmp_path):
    conn = _conn(tmp_path)
    try:
        _task(conn)
        _workflow(conn)
        _step(conn, "W1", "LOOP1", status="approved", role="",
              slice_kind="loop_header")
        _slice(conn, "W1", "LOOP1.C1.impl", status="failed",
               cycle_id="CYC1", cycle_key="C1", loop_item_id="LOOP1",
               logical_step_id="impl", slice_kind="loop_slice")
        conn.commit()

        report = invariant_audit.audit(conn, now=NOW)

        loop_violations = [
            v for v in report["violations"]
            if v["invariant"] == "failed_loop_aggregated_done"
            and v["object_type"] == "loop"
        ]
        assert len(loop_violations) == 1
        violation = loop_violations[0]
        assert violation["object_id"] == "LOOP1"
        assert "LOOP1.C1.impl" in violation["evidence"]["failed_members"]
        assert "approved" in violation["reason"]
    finally:
        conn.close()


def test_done_workflow_with_failed_slice_is_flagged(tmp_path):
    conn = _conn(tmp_path)
    try:
        _task(conn)
        _workflow(conn, status="done")
        _slice(conn, "W1", "S1", status="failed")
        conn.commit()

        report = invariant_audit.audit(conn, now=NOW)

        workflow_violations = [
            v for v in report["violations"]
            if v["invariant"] == "failed_loop_aggregated_done"
            and v["object_type"] == "workflow"
        ]
        assert len(workflow_violations) == 1
        assert workflow_violations[0]["object_id"] == "W1"
        assert workflow_violations[0]["evidence"]["failed_slices"] == ["S1"]
    finally:
        conn.close()


def test_missing_human_todo_for_wait_fact_is_detected_then_cleared(tmp_path):
    conn = _conn(tmp_path)
    try:
        _task(conn)
        _workflow(conn)
        _step(conn, "W1", "S1", status="submitted", gate=1)
        conn.commit()

        report = invariant_audit.audit(conn, now=NOW)
        mismatches = [
            v for v in report["violations"]
            if v["invariant"] == "wait_human_todo_mismatch"
        ]
        assert mismatches, report
        assert any(
            v["object_type"] == "workflow_step" and v["object_id"] == "W1:S1"
            and "missing_human_todo" in v["reason"]
            for v in mismatches)
        assert any(
            v["object_type"] == "workflow_step" and v["object_id"] == "S1"
            and "wait_fact_without_human_todo:gate" in v["reason"]
            for v in mismatches)

        # Materialising the swept todo makes WaitFact and HumanTodo agree.
        human_todos.sync(conn, now=NOW)
        conn.commit()

        clean = invariant_audit.audit(conn, now=NOW)
        assert not [
            v for v in clean["violations"]
            if v["invariant"] == "wait_human_todo_mismatch"
        ], clean["violations"]
    finally:
        conn.close()


def test_stale_open_human_todo_without_wait_predicate_is_detected(tmp_path):
    conn = _conn(tmp_path)
    try:
        _task(conn)
        _workflow(conn)
        _step(conn, "W1", "S1", status="approved")
        human_todos.upsert(
            conn, "workflow_step", "W1:S1", "review", "l1_gate",
            source="gate", blocking=True, title="stale gate",
            task_id="T1", now=NOW)
        conn.commit()

        report = invariant_audit.audit(conn, now=NOW)

        stale = [
            v for v in report["violations"]
            if v["invariant"] == "wait_human_todo_mismatch"
            and "todo_without_wait_predicate:gate" in v["reason"]
        ]
        assert len(stale) == 1
        assert stale[0]["object_id"] == "W1:S1"
    finally:
        conn.close()


def test_suspended_wait_fact_without_human_todo_is_detected(tmp_path):
    conn = _conn(tmp_path)
    try:
        _task(conn)
        _workflow(conn)
        _step(conn, "W1", "S1", status="running")
        _slice(conn, "W1", "S1", status="running")
        _run(conn, "R1", "W1", "S1", status="suspended",
             suspend_kind="waiting_human")
        conn.commit()

        report = invariant_audit.audit(conn, now=NOW)

        suspended = [
            v for v in report["violations"]
            if v["invariant"] == "wait_human_todo_mismatch"
            and "wait_fact_without_human_todo:suspended" in v["reason"]
        ]
        assert suspended, report["violations"]
    finally:
        conn.close()


def test_audit_is_read_only_and_changes_no_rows(tmp_path):
    conn = _conn(tmp_path)
    try:
        _seed_two_cycle_workflow(conn)
        _run(conn, "R1", "W1", "S1", status="running")
        _task(conn, "T2")
        _workflow(conn, "W2", "T2")
        _slice(conn, "W2", "S9", status="pending")
        conn.commit()

        def snapshot() -> dict:
            tables = [
                row[0] for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name NOT LIKE 'sqlite_%' ORDER BY name")
            ]
            out = {}
            for table in tables:
                try:
                    rows = conn.execute(
                        f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()
                except Exception:
                    rows = conn.execute(
                        f'SELECT * FROM "{table}"').fetchall()
                out[table] = [tuple(row) for row in rows]
            return out

        before = snapshot()
        changes_before = conn.total_changes

        report = invariant_audit.audit(conn, now=NOW)

        assert report["total"] > 0
        assert conn.total_changes == changes_before
        assert snapshot() == before
    finally:
        conn.close()


def test_audit_filters_by_workflow_and_task(tmp_path):
    conn = _conn(tmp_path)
    try:
        _seed_two_cycle_workflow(conn, wid="W1", tid="T1")
        _task(conn, "T2")
        _workflow(conn, "W2", "T2")
        _slice(conn, "W2", "S9", status="failed", cycle_id="CYCB",
               cycle_key="C1", loop_item_id="LOOPB", logical_step_id="impl",
               slice_kind="loop_slice")
        _slice(conn, "W2", "S10", status="pending", cycle_id="CYCB2",
               cycle_key="C2", loop_item_id="LOOPB", logical_step_id="impl",
               slice_kind="loop_slice", cycle_blocked_by=["CYCB"])
        conn.commit()

        by_workflow = invariant_audit.audit(conn, now=NOW, workflow_id="W1")
        assert {v["workflow_id"] for v in by_workflow["violations"]} == {"W1"}
        assert by_workflow["filters"] == {
            "workflow_id": "W1", "task_id": None}

        by_task = invariant_audit.audit(conn, now=NOW, task_id="T2")
        assert {v["task_id"] for v in by_task["violations"]} == {"T2"}
        assert any(v["object_id"] == "S10" for v in by_task["violations"])
    finally:
        conn.close()


def test_audit_includes_checked_at_and_deterministic_ordering(tmp_path):
    conn = _conn(tmp_path)
    try:
        _seed_two_cycle_workflow(conn)
        conn.commit()

        first = invariant_audit.audit(conn, now=NOW)
        second = invariant_audit.audit(conn, now=NOW)

        assert first["checked_at"] == NOW
        assert first == second
        keys = [
            (v["invariant"], v["workflow_id"] or "",
             v["object_type"], v["object_id"], v["reason"])
            for v in first["violations"]
        ]
        assert keys == sorted(keys)
    finally:
        conn.close()


def test_workflow_steps_fallback_when_no_slice_rows_exist(tmp_path):
    """Legacy/seed databases without workflow_slices still audit steps."""
    conn = _conn(tmp_path)
    try:
        _task(conn)
        _workflow(conn)
        _step(conn, "W1", "S1", status="failed")
        _step(conn, "W1", "S2", status="pending", deps=["S1"])
        conn.commit()

        report = invariant_audit.audit(conn, now=NOW)

        assert ("failed_closure_pending", "slice", "S2") in _ids(report)
        assert report["audited"]["slices"] == 2
    finally:
        conn.close()


def test_active_workflow_audit_batches_without_cross_task_waits(tmp_path):
    conn = _conn(tmp_path)
    try:
        for i in range(401):
            _task(conn, f"T{i}")
            _workflow(conn, f"W{i}", f"T{i}")
            _step(conn, f"W{i}", "shared", status="submitted", gate=int(i in (0, 400)))
        conn.commit()
        human_todos.sync(conn)
        sql = []
        conn.set_trace_callback(sql.append)
        report = invariant_audit.audit(conn, now=NOW)
        conn.set_trace_callback(None)
        assert report["ok"], report["violations"]
        assert report["audited"]["wait_facts"] == 4
        assert report["audited"]["open_human_todos"] == 2
        # Includes swept sources. No query per waiting or idle workflow.
        assert len(sql) < 150, len(sql)
        conn.execute("UPDATE tasks SET archived_at=? WHERE id='T400'", (NOW,))
        assert invariant_audit.audit(conn)["audited"]["wait_facts"] == 2
    finally:
        conn.close()


def test_rework_todo_checks_current_loop_slice_before_legacy_projection(tmp_path):
    conn = _conn(tmp_path)
    try:
        _task(conn)
        _workflow(conn)
        _slice(conn, "W1", "S1", status="failed", slice_kind="loop_slice",
               cycle_id="C1", loop_item_id="L", logical_step_id="impl")
        conn.execute("UPDATE workflow_slices SET failure_reason='rework_escalated'")
        human_todos.upsert(
            conn, "workflow_step", "W1:S1", "rework_escalation", "l1_gate",
            source="rework_escalation", blocking=True, task_id="T1", now=NOW)
        conn.commit()
        assert invariant_audit.audit(conn, now=NOW)["ok"]
        _step(conn, "W1", "S1", status="failed", failure_reason="rework_escalated")
        conn.execute("UPDATE workflow_slices SET status='approved', failure_reason=NULL")
        report = invariant_audit.audit(conn, now=NOW)
        assert report["counts"]["wait_human_todo_mismatch"] == 1
        assert report["audited"]["wait_facts"] == 0
    finally:
        conn.close()


def test_audit_scopes_workflows_before_task_fallback(tmp_path):
    conn = _conn(tmp_path)
    try:
        _task(conn)
        _workflow(conn)
        _workflow(conn, "W2", status="done")
        _step(conn, "W1", "S1", status="failed", failure_reason="rework_escalated")
        _step(conn, "W1", "S2", status="submitted", gate=1)
        conn.commit()
        assert invariant_audit.audit(conn, workflow_id="W2")["ok"]
        assert not invariant_audit.audit(conn, task_id="T1")["ok"]
        human_todos.sync(conn)
        assert invariant_audit.audit(conn, workflow_id="W2")["audited"]["open_human_todos"] == 0
    finally:
        conn.close()


def test_audit_flags_rework_todos_that_lost_their_scope(tmp_path):
    conn = _conn(tmp_path)
    try:
        _task(conn)
        _workflow(conn, status="terminated")
        _step(conn, "W1", "S1", status="failed", failure_reason="rework_escalated")
        conn.execute("UPDATE tasks SET review_escalated_at=?", (NOW,))
        for kind, key in [("workflow_step", "W1:S1"), ("task", "T1")]:
            human_todos.upsert(conn, kind, key, "rework_escalation", "l1_gate",
                               source="rework_escalation", task_id="T1", now=NOW)
        conn.commit()
        result = invariant_audit.audit(conn, task_id="T1")
        assert result["counts"]["wait_human_todo_mismatch"] == 2
        assert conn.execute("SELECT COUNT(*) FROM human_todos WHERE state='open'").fetchone()[0] == 2
    finally:
        conn.close()


def test_mixed_workflow_cannot_hide_a_failed_legacy_dependency(tmp_path):
    conn = _conn(tmp_path)
    try:
        _task(conn)
        _workflow(conn)
        _step(conn, "W1", "A", status="failed")
        _slice(conn, "W1", "B", deps=["A"])
        conn.commit()
        result = invariant_audit.audit(conn)
        assert result["audited"]["slices"] == 2
        assert result["counts"]["failed_closure_pending"] == 1
    finally:
        conn.close()
