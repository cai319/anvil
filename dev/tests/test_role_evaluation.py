"""REE-COMPLETE / REE-SCORE / REE-PERSIST / REE-BOUNDARY (ticket 03).

These tests pin the shadow terminal evaluation: an executor system score is
computed from engine facts at the task terminal seam, persisted append-only,
and isolated from every decision surface (soak / promotion / readiness).
"""
from __future__ import annotations

import json
import pathlib

import pytest

from anvil import config, db, state_writers
from anvil.services import (
    role_evaluation,
    rsi,
    task_closeout,
    tasks as tasks_service,
)
from anvil.services.task_closeout import CloseoutAction, CloseoutOutcome

DEV_ROOT = pathlib.Path(__file__).resolve().parents[1]
BACKEND_ROOT = DEV_ROOT / "backend" / "anvil"
NOW = "2026-12-12T00:00:00+00:00"


@pytest.fixture(autouse=True)
def _enabled(monkeypatch):
    monkeypatch.setattr(config, "ROLE_EVALUATION_ENABLED", True)


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _task(conn, tid: str = "T1", *, status: str = "done",
          assignee: str | None = "exec", planner: str | None = None,
          type_: str = "feature") -> None:
    conn.execute(
        "INSERT INTO tasks (id, title, type, status, assignee, planner, "
        "repo, scope_paths_json, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,NULL,'[]',?,?)",
        (tid, tid, type_, status, assignee, planner, NOW, NOW))


def _workflow(conn, wid: str, tid: str, *, status: str = "done",
              definition: dict | None = None) -> None:
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?)",
        (wid, tid, _json(definition or {}), status, NOW, NOW))


def _step(conn, wid: str, sid: str, role: str, *, status: str = "approved",
          rework: int = 0, kind: str = "task", run_id: str | None = None,
          failure_reason: str | None = None) -> None:
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "status, rework_count, kind, run_id, failure_reason, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (wid, sid, sid, role, status, rework, kind, run_id, failure_reason, NOW))


def _run(conn, rid: str, role: str, tid: str, *, status: str = "completed",
         failure_class: str | None = None,
         suspend_kind: str | None = None) -> None:
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, failure_class, "
        "suspend_kind, started_at, ended_at) VALUES (?,?,?,?,?,?,?,?)",
        (rid, role, tid, status, failure_class, suspend_kind, NOW, NOW))


def _tokens(conn, rid: str, role: str, tid: str, tokens: int) -> None:
    conn.execute(
        "INSERT INTO token_usage (role_slug, task_id, run_id, input_tokens, "
        "output_tokens, cache_read_tokens, cache_creation_tokens, recorded_at) "
        "VALUES (?,?,?,?,0,0,0,?)", (role, tid, rid, tokens, NOW))


def _decision(conn, did: str, tid: str, wid: str, sid: str,
              decision: str = "approve") -> None:
    conn.execute(
        "INSERT INTO decisions (id, packet_id, task_id, workflow_id, step_id, "
        "authority, decider_type, decider, decision, created_at) "
        "VALUES (?,?,?,?,?,'human','human','human',?,?)",
        (did, "PKT-" + did, tid, wid, sid, decision, NOW))


def _executor_fixture(conn, tid: str = "T1", *, task_status: str = "done",
                      wid: str = "W1") -> None:
    r1, r2 = f"R1-{tid}", f"R2-{tid}"
    _task(conn, tid, status=task_status)
    _workflow(conn, wid, tid)
    _step(conn, wid, "S1", "exec", rework=0, run_id=r1)
    _step(conn, wid, "S2", "exec", rework=1, run_id=r2)
    _run(conn, r1, "exec", tid)
    _run(conn, r2, "exec", tid)
    _tokens(conn, r1, "exec", tid, 10)
    _tokens(conn, r2, "exec", tid, 10)
    _decision(conn, f"DEC1-{tid}", tid, wid, "S1")
    conn.commit()


# ---- scoring ---------------------------------------------------------------


def test_executor_policy_weights_score_and_confidence(tmp_path):
    conn = db.connect(str(tmp_path / "score.db"))
    try:
        _executor_fixture(conn)

        rows = role_evaluation.evaluate_task(
            conn, "T1", completion_key="done:review:1", terminal_status="done")

        assert len(rows) == 1
        row = rows[0]
        assert row["role_slug"] == "exec"
        assert row["policy_kind"] == "executor"
        assert row["policy_version"] == "ree-v1"
        assert row["status"] == "scored"
        assert row["completion_key"] == "done:review:1"
        assert row["completion_status"] == "done"
        assert row["insufficient_evidence"] is False
        # S = .35*1 + .25*.5 + .20*.85 + .10*1 + .10*1 = .845
        assert row["system_score"] == 4.4
        # min(1, 2/4) * (0.6 + 0.4 * 1/2) = 0.4
        assert row["system_confidence"] == pytest.approx(0.4)
        dims = {d["dimension"]: d for d in row["breakdown"]["dimensions"]}
        assert set(dims) == {
            "own_step_acceptance", "first_pass", "process_stability",
            "review_quality", "cost"}
        assert dims["own_step_acceptance"]["weight"] == pytest.approx(0.35)
        assert dims["first_pass"]["weight"] == pytest.approx(0.25)
        assert dims["process_stability"]["weight"] == pytest.approx(0.20)
        assert dims["review_quality"]["weight"] == pytest.approx(0.10)
        assert dims["cost"]["weight"] == pytest.approx(0.10)
        assert dims["own_step_acceptance"]["normalized"] == pytest.approx(1.0)
        assert dims["first_pass"]["normalized"] == pytest.approx(0.5)
        assert dims["process_stability"]["normalized"] == pytest.approx(0.85)
        assert dims["review_quality"]["normalized"] == pytest.approx(1.0)
        assert dims["cost"]["normalized"] == pytest.approx(1.0)
        assert row["breakdown"]["policy_version"] == "ree-v1"
        assert row["evidence"]["workflow_id"] == "W1"
        assert row["evidence"]["owned_steps"] == ["S1", "S2"]
        assert row["evidence"]["task_context"]["status"] == "done"
        # task status is context only: no weighted dimension reads it.
        assert "task_status" not in dims
    finally:
        conn.close()


def test_task_status_is_context_not_a_weighted_dimension(tmp_path):
    conn = db.connect(str(tmp_path / "context.db"))
    try:
        _executor_fixture(conn, "T-DONE", task_status="done", wid="W-DONE")
        _executor_fixture(conn, "T-CLOSED", task_status="closed", wid="W-CLOSED")

        done = role_evaluation.evaluate_task(
            conn, "T-DONE", completion_key="done:1", terminal_status="done")[0]
        closed = role_evaluation.evaluate_task(
            conn, "T-CLOSED", completion_key="closed:1",
            terminal_status="closed")[0]

        assert done["system_score"] == closed["system_score"]
        assert done["evidence"]["task_context"]["status"] == "done"
        assert closed["evidence"]["task_context"]["status"] == "closed"
    finally:
        conn.close()


def test_insufficient_evidence_is_not_zero_or_one(tmp_path):
    conn = db.connect(str(tmp_path / "insufficient.db"))
    try:
        _task(conn, "T2", status="closed")
        _workflow(conn, "W2", "T2")
        _step(conn, "W2", "F", "exec", status="failed", run_id="RF",
              failure_reason="agent_exit_143")
        _run(conn, "RF", "exec", "T2", status="suspended",
             failure_class="agent_exit_143", suspend_kind="system_restart")
        conn.commit()

        rows = role_evaluation.evaluate_task(
            conn, "T2", completion_key="closed:1", terminal_status="closed")

        assert len(rows) == 1
        row = rows[0]
        assert row["status"] == "insufficient_evidence"
        assert row["insufficient_evidence"] is True
        assert row["system_score"] is None
        assert row["system_confidence"] == 0
        assert row["breakdown"]["insufficient_reasons"] == [
            "all_failures_unattributable"]
    finally:
        conn.close()


def test_role_kinds_are_scored_with_their_own_policies(tmp_path):
    """Aggregation, executor and planner never share a policy."""
    conn = db.connect(str(tmp_path / "agg.db"))
    try:
        _task(conn, "T3", status="done", assignee="agg")
        _workflow(conn, "W3", "T3", definition={"steps": [
            {"id": "RELEASE", "role": "agg", "kind": "decision",
             "accepts_task": True, "deliverables": [{"kind": "report"}]},
            {"id": "EXEC", "role": "exec", "kind": "task"},
        ]})
        _step(conn, "W3", "RELEASE", "agg", kind="decision", run_id="RA")
        _step(conn, "W3", "EXEC", "exec", kind="task", run_id="RX")
        _run(conn, "RA", "agg", "T3")
        _run(conn, "RX", "exec", "T3")
        conn.execute("UPDATE tasks SET planner='cindy' WHERE id='T3'")
        conn.commit()

        by_role = {r["role_slug"]: r for r in role_evaluation.evaluate_task(
            conn, "T3", completion_key="done:1", terminal_status="done")}
        assert set(by_role) == {"agg", "cindy", "exec"}
        assert by_role["agg"]["policy_kind"] == "aggregation"
        assert by_role["cindy"]["policy_kind"] == "planner"
        assert by_role["exec"]["policy_kind"] == "executor"
    finally:
        conn.close()


# ---- planner policy -------------------------------------------------------


def _draft(conn, did: str, tid: str, *, status: str = "approved",
           kind: str = "workflow", tree: dict | None = None,
           decided_at: str | None = "2026-12-12T00:00:03+00:00") -> None:
    conn.execute(
        "INSERT INTO board_drafts (id, goal, tree_json, status, created_by, "
        "created_at, decided_at, kind, source_task) VALUES (?,?,?,?,?,?,?,?,?)",
        (did, "plan", _json(tree or {}), status, "agent:cindy",
         "2026-12-12T00:00:01+00:00", decided_at, kind, tid))


def _planner_fixture(conn, tid: str = "TP", *, task_status: str = "done",
                     wid: str = "WP") -> None:
    _task(conn, tid, status=task_status, assignee="exec", planner="cindy")
    _draft(conn, f"D-PREV-{tid}", tid, status="rejected", kind="workflow")
    _draft(conn, f"D-REV-{tid}", tid, status="rejected",
           kind="workflow_revision")
    _draft(conn, f"D-OK-{tid}", tid, tree={"steps": [
        {"id": "A", "title": "A", "role": "exec", "acceptance": ["a"],
         "depends_on": []},
        {"id": "B", "title": "B", "role": "exec", "acceptance": ["b"],
         "depends_on": ["A"]},
    ]})
    _workflow(conn, wid, tid)
    _step(conn, wid, "A", "exec", rework=0, run_id=f"RA-{tid}")
    _step(conn, wid, "B", "exec", rework=0, run_id=f"RB-{tid}")
    _run(conn, f"RA-{tid}", "exec", tid)
    _run(conn, f"RB-{tid}", "exec", tid)
    _tokens(conn, f"RA-{tid}", "exec", tid, 10)
    _tokens(conn, f"RB-{tid}", "exec", tid, 10)
    _run(conn, f"RC-{tid}", "cindy", tid)
    _tokens(conn, f"RC-{tid}", "cindy", tid, 100)
    conn.commit()


def test_planner_is_scored_with_the_planner_policy_not_executor(tmp_path):
    conn = db.connect(str(tmp_path / "planner.db"))
    try:
        _planner_fixture(conn)

        rows = role_evaluation.evaluate_task(
            conn, "TP", completion_key="done:1", terminal_status="done")

        by_role = {row["role_slug"]: row for row in rows}
        row = by_role["cindy"]
        assert row["role_slug"] == "cindy"
        assert row["policy_kind"] == "planner"
        # The executor on the same task keeps the executor policy.
        assert by_role["exec"]["policy_kind"] == "executor"
        assert row["status"] == "scored"
        assert row["breakdown"]["policy_kind"] == "planner"
        dims = {d["dimension"]: d for d in row["breakdown"]["dimensions"]}
        assert set(dims) == {
            "final_plan_acceptance", "decomposition_dependency_validity",
            "acceptance_coverage", "downstream_first_pass", "planning_cost"}
        assert dims["final_plan_acceptance"]["weight"] == pytest.approx(0.30)
        assert dims["decomposition_dependency_validity"]["weight"] == (
            pytest.approx(0.25))
        assert dims["acceptance_coverage"]["weight"] == pytest.approx(0.20)
        assert dims["downstream_first_pass"]["weight"] == pytest.approx(0.15)
        assert dims["planning_cost"]["weight"] == pytest.approx(0.10)
        for dimension in dims.values():
            assert {"dimension", "raw", "normalized", "weight", "contribution",
                    "evidence"} <= set(dimension)
        # Planner is not scored as an executor.
        assert "own_step_acceptance" not in dims
        assert row["evidence"]["planner_evidence"]["draft_id"] == "D-OK-TP"
        # Two rejected revisions before the final approved draft: -15%/revision.
        assert dims["final_plan_acceptance"]["raw"] == pytest.approx(1.0)
        assert dims["final_plan_acceptance"]["normalized"] == pytest.approx(0.7)
        assert dims["final_plan_acceptance"]["evidence"]["revision_count"] == 3
        assert dims["final_plan_acceptance"]["evidence"]["draft_history"][
            "rejected"] == 2
        assert dims["decomposition_dependency_validity"][
            "normalized"] == pytest.approx(1.0)
        assert dims["acceptance_coverage"]["normalized"] == pytest.approx(1.0)
        assert dims["downstream_first_pass"]["normalized"] == pytest.approx(1.0)
        assert dims["downstream_first_pass"]["evidence"]["step_ids"] == [
            "A", "B"]
        assert dims["planning_cost"]["normalized"] == pytest.approx(1.0)
        assert row["system_score"] == pytest.approx(4.6)
        assert row["system_confidence"] == pytest.approx(0.5)
    finally:
        conn.close()


def test_planner_owning_steps_is_still_scored_as_planner(tmp_path):
    conn = db.connect(str(tmp_path / "planner-owns.db"))
    try:
        _planner_fixture(conn, "TP-OWN", wid="WP-OWN")
        # The planner also executes the plan-production step; that must not
        # switch the role to the executor policy.
        _step(conn, "WP-OWN", "PLAN", "cindy", kind="plan_slices",
              run_id="RCP")
        _run(conn, "RCP", "cindy", "TP-OWN")
        _tokens(conn, "RCP", "cindy", "TP-OWN", 25)
        conn.commit()

        row = {r["role_slug"]: r for r in role_evaluation.evaluate_task(
            conn, "TP-OWN", completion_key="done:1",
            terminal_status="done")}["cindy"]

        assert row["policy_kind"] == "planner"
        dims = {d["dimension"]: d for d in row["breakdown"]["dimensions"]}
        assert "own_step_acceptance" not in dims
        # The planner's own step is production, not a downstream execution.
        assert dims["downstream_first_pass"]["evidence"]["step_ids"] == [
            "A", "B"]
    finally:
        conn.close()


def test_planner_detects_dependency_cycles(tmp_path):
    conn = db.connect(str(tmp_path / "planner-cycle.db"))
    try:
        _task(conn, "TP-CYCLE", status="done", assignee="exec",
              planner="cindy")
        _draft(conn, "D-CYCLE", "TP-CYCLE", tree={"steps": [
            {"id": "A", "title": "A", "role": "exec",
             "depends_on": ["B"], "acceptance": ["a"]},
            {"id": "B", "title": "B", "role": "exec",
             "depends_on": ["A"], "acceptance": ["b"]},
        ]})
        _workflow(conn, "WP-CYCLE", "TP-CYCLE")
        _step(conn, "WP-CYCLE", "A", "exec", run_id="RCA")
        _step(conn, "WP-CYCLE", "B", "exec", run_id="RCB")
        _run(conn, "RCA", "exec", "TP-CYCLE")
        _run(conn, "RCB", "exec", "TP-CYCLE")
        conn.commit()

        row = {r["role_slug"]: r for r in role_evaluation.evaluate_task(
            conn, "TP-CYCLE", completion_key="done:1",
            terminal_status="done")}["cindy"]
        dim = {d["dimension"]: d for d in row["breakdown"]["dimensions"]}[
            "decomposition_dependency_validity"]
        assert dim["evidence"]["cycle_detected"] is True
        assert dim["normalized"] == pytest.approx(0.5)
    finally:
        conn.close()


def test_planner_downstream_first_pass_counts_rework(tmp_path):
    conn = db.connect(str(tmp_path / "planner-rework.db"))
    try:
        _planner_fixture(conn, "TP-REWORK", wid="WP-REWORK")
        conn.execute("UPDATE workflow_steps SET rework_count=1 "
                     "WHERE workflow_id='WP-REWORK' AND step_id='B'")
        conn.commit()

        row = {r["role_slug"]: r for r in role_evaluation.evaluate_task(
            conn, "TP-REWORK", completion_key="done:1",
            terminal_status="done")}["cindy"]
        dim = {d["dimension"]: d for d in row["breakdown"]["dimensions"]}[
            "downstream_first_pass"]
        assert dim["evidence"]["approved"] == 2
        assert dim["evidence"]["first_pass"] == 1
        assert dim["normalized"] == pytest.approx(0.5)
    finally:
        conn.close()


def test_planner_task_status_is_context_only(tmp_path):
    conn = db.connect(str(tmp_path / "planner-context.db"))
    try:
        _planner_fixture(conn, "TP-DONE", task_status="done", wid="WP-DONE")
        _planner_fixture(conn, "TP-CLOSED", task_status="closed",
                         wid="WP-CLOSED")

        done = {r["role_slug"]: r for r in role_evaluation.evaluate_task(
            conn, "TP-DONE", completion_key="done:1",
            terminal_status="done")}["cindy"]
        closed = {r["role_slug"]: r for r in role_evaluation.evaluate_task(
            conn, "TP-CLOSED", completion_key="closed:1",
            terminal_status="closed")}["cindy"]

        assert done["system_score"] == closed["system_score"]
        assert done["evidence"]["task_context"]["status"] == "done"
        assert closed["evidence"]["task_context"]["status"] == "closed"
        dims = {d["dimension"] for d in done["breakdown"]["dimensions"]}
        assert "task_status" not in dims
    finally:
        conn.close()


def test_done_task_success_does_not_substitute_for_plan_quality(tmp_path):
    conn = db.connect(str(tmp_path / "planner-quality.db"))
    try:
        _planner_fixture(conn, "TP-GOOD", wid="WP-GOOD")
        # Same done task outcome, but the plan has no acceptance criteria and a
        # dependency on a step that does not exist.
        _task(conn, "TP-BAD", status="done", assignee="exec", planner="cindy")
        _draft(conn, "D-BAD", "TP-BAD", tree={"steps": [
            {"id": "A", "title": "A", "role": "exec"},
            {"id": "B", "title": "B", "role": "exec", "depends_on": ["Z"]},
        ]})
        _workflow(conn, "WP-BAD", "TP-BAD")
        _step(conn, "WP-BAD", "A", "exec", run_id="RBA")
        _step(conn, "WP-BAD", "B", "exec", run_id="RBB")
        _run(conn, "RBA", "exec", "TP-BAD")
        _run(conn, "RBB", "exec", "TP-BAD")
        conn.commit()

        good = {r["role_slug"]: r for r in role_evaluation.evaluate_task(
            conn, "TP-GOOD", completion_key="done:1",
            terminal_status="done")}["cindy"]
        bad = {r["role_slug"]: r for r in role_evaluation.evaluate_task(
            conn, "TP-BAD", completion_key="done:1",
            terminal_status="done")}["cindy"]

        bad_dims = {d["dimension"]: d for d in bad["breakdown"]["dimensions"]}
        assert bad_dims["decomposition_dependency_validity"][
            "normalized"] == pytest.approx(0.5)
        assert bad_dims["decomposition_dependency_validity"][
            "evidence"]["valid_dependencies"] == 0
        assert bad_dims["acceptance_coverage"]["normalized"] == pytest.approx(0)
        assert bad["system_score"] < good["system_score"]
        assert bad["evidence"]["task_context"]["status"] == "done"
    finally:
        conn.close()


def test_planner_without_plan_evidence_is_insufficient_not_skipped(tmp_path):
    conn = db.connect(str(tmp_path / "planner-insufficient.db"))
    try:
        _task(conn, "TP-NONE", status="done", assignee="exec", planner="cindy")
        _workflow(conn, "WP-NONE", "TP-NONE")
        _step(conn, "WP-NONE", "A", "exec", run_id="RNA")
        _run(conn, "RNA", "exec", "TP-NONE")
        conn.commit()

        by_role = {r["role_slug"]: r for r in role_evaluation.evaluate_task(
            conn, "TP-NONE", completion_key="done:1",
            terminal_status="done")}

        planner = by_role["cindy"]
        assert planner["policy_kind"] == "planner"
        assert planner["status"] == "insufficient_evidence"
        assert planner["insufficient_evidence"] is True
        assert planner["system_score"] is None
        assert planner["breakdown"]["insufficient_reasons"] == [
            "no_planner_evidence"]
        assert planner["breakdown"]["weights"] == {
            "final_plan_acceptance": pytest.approx(0.30),
            "decomposition_dependency_validity": pytest.approx(0.25),
            "acceptance_coverage": pytest.approx(0.20),
            "downstream_first_pass": pytest.approx(0.15),
            "planning_cost": pytest.approx(0.10),
        }
    finally:
        conn.close()


# ---- persistence / idempotency --------------------------------------------


def test_evaluation_is_idempotent_and_new_key_creates_new_row(tmp_path):
    conn = db.connect(str(tmp_path / "idem.db"))
    try:
        _executor_fixture(conn)
        first = role_evaluation.evaluate_task(
            conn, "T1", completion_key="done:1", terminal_status="done")
        again = role_evaluation.evaluate_task(
            conn, "T1", completion_key="done:1", terminal_status="done")
        assert [r["evaluation_id"] for r in first] == [
            r["evaluation_id"] for r in again]
        count = conn.execute(
            "SELECT COUNT(*) FROM role_evaluations WHERE task_id='T1'"
        ).fetchone()[0]
        assert count == 1

        role_evaluation.evaluate_task(
            conn, "T1", completion_key="done:2", terminal_status="done")
        count = conn.execute(
            "SELECT COUNT(*) FROM role_evaluations WHERE task_id='T1'"
        ).fetchone()[0]
        assert count == 2
        # The read model returns the latest row per role.
        latest = role_evaluation.for_task(conn, "T1")
        assert len(latest) == 1
        assert latest[0]["completion_key"] == "done:2"
    finally:
        conn.close()


def test_for_task_include_closed_switch(tmp_path):
    conn = db.connect(str(tmp_path / "include_closed.db"))
    try:
        _task(conn, "T4", status="closed")
        _workflow(conn, "W4", "T4")
        _step(conn, "W4", "S", "exec", run_id="R4")
        _run(conn, "R4", "exec", "T4")
        conn.commit()
        role_evaluation.evaluate_task(
            conn, "T4", completion_key="closed:1", terminal_status="closed")
        assert len(role_evaluation.for_task(conn, "T4")) == 1
        assert role_evaluation.for_task(conn, "T4", include_closed=False) == []
    finally:
        conn.close()


# ---- completion seam -------------------------------------------------------


def test_review_approve_produces_evaluation(tmp_path):
    conn = db.connect(str(tmp_path / "review.db"))
    try:
        _task(conn, "T5", status="in_review")
        _workflow(conn, "W5", "T5")
        _step(conn, "W5", "S1", "exec", run_id="R5")
        _run(conn, "R5", "exec", "T5")
        conn.commit()

        result = tasks_service.review(
            conn, "T5", True, role="human", notify_rework=False,
            notify_parent=False)

        assert result["status"] == "done"
        # Review API shape is unchanged: no evaluation fields leak into TaskOut.
        assert "evaluations" not in result
        assert "system_score" not in result
        rows = role_evaluation.for_task(conn, "T5")
        assert len(rows) == 1
        assert rows[0]["completion_status"] == "done"
        assert rows[0]["completion_key"].startswith("review:")
    finally:
        conn.close()


def test_acceptance_closeout_produces_evaluation(tmp_path):
    conn = db.connect(str(tmp_path / "acceptance.db"))
    try:
        _task(conn, "T6", status="in_progress")
        _workflow(conn, "W6", "T6")
        _step(conn, "W6", "S1", "exec", run_id="R6")
        _run(conn, "R6", "exec", "T6")
        conn.commit()
        outcome = CloseoutOutcome(
            moved=False, task_id="T6", phase=None, readiness=None,
            action=CloseoutAction.DONE, owner="none", blockers=())
        assert task_closeout.apply_closeout(conn, outcome, actor="human")
        rows = role_evaluation.for_task(conn, "T6")
        assert len(rows) == 1
        assert rows[0]["completion_status"] == "done"
        assert rows[0]["completion_key"].startswith("acceptance:")
    finally:
        conn.close()


def test_dispatch_submit_produces_evaluation(tmp_path):
    conn = db.connect(str(tmp_path / "dispatch.db"))
    try:
        _task(conn, "T7", status="in_progress", type_="dispatch")
        _workflow(conn, "W7", "T7")
        _step(conn, "W7", "S1", "exec", run_id="R7")
        _run(conn, "R7", "exec", "T7")
        conn.commit()

        result = tasks_service.submit(conn, "T7", role="exec")
        assert result["status"] == "done"
        rows = role_evaluation.for_task(conn, "T7")
        assert len(rows) == 1
        assert rows[0]["completion_status"] == "done"
        assert rows[0]["completion_key"].startswith("dispatch:")
    finally:
        conn.close()


def test_cancel_produces_closed_evaluation(tmp_path):
    conn = db.connect(str(tmp_path / "cancel.db"))
    try:
        _task(conn, "T8", status="in_progress")
        _workflow(conn, "W8", "T8")
        _step(conn, "W8", "S1", "exec", run_id="R8")
        _run(conn, "R8", "exec", "T8")
        conn.commit()

        result = tasks_service.cancel(conn, "T8", role="human")
        assert result["status"] == "closed"
        rows = role_evaluation.for_task(conn, "T8")
        assert len(rows) == 1
        assert rows[0]["completion_status"] == "closed"
        assert rows[0]["completion_key"].startswith("cancel:")
    finally:
        conn.close()


def test_close_after_workflow_termination_produces_closed_evaluation(tmp_path):
    conn = db.connect(str(tmp_path / "closed.db"))
    try:
        _task(conn, "T9", status="in_progress")
        _workflow(conn, "W9", "T9", status="terminated")
        _step(conn, "W9", "S1", "exec", run_id="R9")
        _run(conn, "R9", "exec", "T9")
        conn.commit()

        moved = tasks_service.close_after_workflow_termination(
            conn, "T9", reason="reconcile_stale", actor="human",
            workflow_id="W9")
        assert moved is True
        rows = role_evaluation.for_task(conn, "T9")
        assert len(rows) == 1
        assert rows[0]["completion_status"] == "closed"
        assert rows[0]["completion_key"].startswith("workflow_termination:")
    finally:
        conn.close()


def test_closeout_commits_before_evaluation_and_survives_eval_failure(
        tmp_path, monkeypatch):
    """The closeout boundary is explicit: evaluation cannot commit/roll back it.

    The closeout is committed first; a failing evaluation leaves the task
    closed (visible on another connection) with no evaluation rows.
    """
    path = tmp_path / "closeout-boundary.db"
    conn = db.connect(str(path))
    other = None
    try:
        _task(conn, "T13", status="in_progress")
        _workflow(conn, "W13", "T13", status="terminated")
        _step(conn, "W13", "S1", "exec", run_id="R13")
        _run(conn, "R13", "exec", "T13")
        conn.commit()

        def boom(*args, **kwargs):
            raise RuntimeError("evaluation exploded")

        monkeypatch.setattr(role_evaluation, "evaluate_task", boom)
        moved = tasks_service.close_after_workflow_termination(
            conn, "T13", reason="reconcile_stale", actor="human",
            workflow_id="W13")
        assert moved is True

        other = db.connect(str(path))
        assert other.execute(
            "SELECT status FROM tasks WHERE id='T13'").fetchone()["status"] == (
                "closed")
        assert other.execute(
            "SELECT COUNT(*) FROM role_evaluations").fetchone()[0] == 0
    finally:
        if other is not None:
            other.close()
        conn.close()


def test_scoring_failure_does_not_block_completion(tmp_path, monkeypatch):
    conn = db.connect(str(tmp_path / "isolated.db"))
    try:
        _task(conn, "T10", status="in_review")
        _workflow(conn, "W10", "T10")
        _step(conn, "W10", "S1", "exec", run_id="R10")
        _run(conn, "R10", "exec", "T10")
        conn.commit()

        def boom(*args, **kwargs):
            raise RuntimeError("evaluation exploded")

        monkeypatch.setattr(role_evaluation, "evaluate_task", boom)
        result = tasks_service.review(
            conn, "T10", True, role="human", notify_rework=False,
            notify_parent=False)
        assert result["status"] == "done"
        assert conn.execute(
            "SELECT status FROM tasks WHERE id='T10'").fetchone()["status"] == "done"
    finally:
        conn.close()


# ---- boundary / state family ----------------------------------------------


def test_decision_surfaces_do_not_read_role_evaluations():
    """REE-BOUNDARY: soak / promotion / readiness never read this family."""
    for rel in (
            "services/rsi.py",
            "services/role_performance.py",
            "services/role_space.py",
            "services/task_readiness.py",
    ):
        text = (BACKEND_ROOT / rel).read_text(encoding="utf-8")
        assert "role_evaluations" not in text, rel


def test_state_family_is_registered_and_created(tmp_path):
    assert "role_evaluations" in state_writers.REQUIRED_STATE_TABLES
    assert "role_evaluation_annotations" in state_writers.REQUIRED_STATE_TABLES
    entry = state_writers.STATE_TABLE_WRITERS["role_evaluations"]
    assert entry["writer"] == "anvil.services.role_evaluation.evaluate_task"
    assert "tests/test_role_evaluation.py" in entry["tests"]

    conn = db.connect(str(tmp_path / "tables.db"))
    try:
        tables = {
            row["name"] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    finally:
        conn.close()
    assert {"role_evaluations", "role_evaluation_annotations"} <= tables


def test_role_space_version_prefers_step_run_then_active_version(tmp_path):
    conn = db.connect(str(tmp_path / "role_version.db"))
    try:
        _executor_fixture(conn)
        conn.execute(
            "UPDATE runs SET role_space_version=7, role_snapshot_status='pinned' "
            "WHERE id IN ('R1-T1','R2-T1')")
        conn.execute(
            "UPDATE workflows SET role_snapshot_status='pinned' WHERE id='W1'")
        conn.execute(
            "INSERT INTO role_versions (slug, version, display_name, "
            "definition_json, source, kind, status, created_at) "
            "VALUES ('exec', 9, 'exec', '{}', 'bootstrap', 'evolution', "
            "'active', ?)", (NOW,))
        conn.commit()
        row = role_evaluation.evaluate_task(
            conn, "T1", completion_key="done:1", terminal_status="done")[0]
        # Step runs in the final accepted workflow win over the active version.
        assert row["role_space_version"] == 7

        _task(conn, "T12", status="done")
        _workflow(conn, "W12", "T12")
        conn.execute(
            "UPDATE workflows SET role_snapshot_status='pinned' WHERE id='W12'")
        _step(conn, "W12", "S", "exec", run_id=None)
        # Make version 5 the only active evolution version for the fallback.
        conn.execute(
            "UPDATE role_versions SET status='archived' "
            "WHERE slug='exec' AND version=9")
        conn.execute(
            "INSERT INTO role_versions (slug, version, display_name, "
            "definition_json, source, kind, status, created_at) "
            "VALUES ('exec', 5, 'exec', '{}', 'bootstrap', 'evolution', "
            "'active', ?)", (NOW,))
        conn.commit()
        fallback = role_evaluation.evaluate_task(
            conn, "T12", completion_key="done:1", terminal_status="done")[0]
        # No step run data: fall back to the active evolution version.
        assert fallback["role_space_version"] == 5
    finally:
        conn.close()


def test_complete_side_effects_twice_creates_one_row_per_role(tmp_path):
    """The same terminal event (stable task.updated_at) cannot create two rows."""
    conn = db.connect(str(tmp_path / "same-event.db"))
    try:
        _executor_fixture(conn)
        tasks_service.complete_task_side_effects(conn, "T1")
        tasks_service.complete_task_side_effects(conn, "T1")
        count = conn.execute(
            "SELECT COUNT(*) FROM role_evaluations WHERE task_id='T1'"
        ).fetchone()[0]
        assert count == 1
    finally:
        conn.close()


def test_terminal_event_shares_one_completion_key_with_rsi(tmp_path, monkeypatch):
    """One terminal event yields one completion key for role evaluation and the
    RSI observation; a duplicate hook invocation stays idempotent."""
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)
    conn = db.connect(str(tmp_path / "same-key.db"))
    try:
        _executor_fixture(conn)
        conn.execute(
            "INSERT INTO roles (slug, display_name, home_path, definition_json, "
            "created_at, updated_at) VALUES ('exec','Exec','agents/exec',?,?,?)",
            (_json({"rsi": {"enabled": True}}), NOW, NOW))
        conn.commit()

        tasks_service.complete_task_side_effects(conn, "T1")
        eval_key = conn.execute(
            "SELECT completion_key FROM role_evaluations WHERE task_id='T1' "
            "AND role_slug='exec'").fetchone()["completion_key"]
        obs_key = conn.execute(
            "SELECT completion_key FROM rsi_observations WHERE task_id='T1' "
            "AND role_slug='exec'").fetchone()["completion_key"]
        assert eval_key == obs_key
        observation = conn.execute(
            "SELECT payload_json FROM events WHERE task_id='T1' "
            "AND event_type='rsi.observation'").fetchone()
        assert json.loads(observation["payload_json"])["completion_key"] == eval_key

        # Replaying the same terminal event cannot split it into a second row.
        tasks_service.complete_task_side_effects(conn, "T1")
        assert conn.execute(
            "SELECT COUNT(*) FROM role_evaluations WHERE task_id='T1'"
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM rsi_observations WHERE task_id='T1'"
        ).fetchone()[0] == 1
    finally:
        conn.close()


def test_for_task_includes_latest_human_annotation(tmp_path):
    conn = db.connect(str(tmp_path / "annotation.db"))
    try:
        _executor_fixture(conn)
        row = role_evaluation.evaluate_task(
            conn, "T1", completion_key="done:1", terminal_status="done")[0]
        conn.execute(
            "INSERT INTO role_evaluation_annotations (id, evaluation_id, rater, "
            "kind, score, created_at) VALUES (?,?,?,?,?,?)",
            ("AN-1", row["evaluation_id"], "human", "accepted", 4.4, NOW))
        conn.execute(
            "INSERT INTO role_evaluation_annotations (id, evaluation_id, rater, "
            "kind, score, created_at) VALUES (?,?,?,?,?,?)",
            ("AN-2", row["evaluation_id"], "human", "adjusted", 5,
             "2026-12-12T00:00:05+00:00"))
        conn.commit()
        latest = role_evaluation.for_task(conn, "T1")[0]
        assert latest["human_annotation"]["kind"] == "adjusted"
        assert latest["human_annotation"]["score"] == 5
        # The system score is never overwritten by an annotation.
        assert latest["system_score"] == 4.4
    finally:
        conn.close()


# ---- human calibration annotations (ticket 08) ---------------------------


def _evaluated_conn(tmp_path, name: str, *, terminal_status: str = "done",
                    completion_key: str = "done:1"):
    conn = db.connect(str(tmp_path / name))
    _executor_fixture(conn)
    row = role_evaluation.evaluate_task(
        conn, "T1", completion_key=completion_key,
        terminal_status=terminal_status)[0]
    return conn, row


def test_annotation_accepted_copies_system_score(tmp_path):
    conn, row = _evaluated_conn(tmp_path, "accepted.db")
    try:
        annotation = role_evaluation.annotate(
            conn, row["evaluation_id"], kind="accepted", score=1,
            comment="looks right")
        assert annotation["kind"] == "accepted"
        # accepted copies the system score; a caller score is ignored.
        assert annotation["score"] == 4.4
        assert annotation["comment"] == "looks right"
        assert annotation["rater"] == "human"
        stored = conn.execute(
            "SELECT system_score FROM role_evaluations WHERE id=?",
            (row["evaluation_id"],)).fetchone()[0]
        assert stored == 4.4
    finally:
        conn.close()


def test_annotation_accepted_rejects_insufficient_evidence(tmp_path):
    conn, row = _evaluated_conn(tmp_path, "accepted-insufficient.db")
    try:
        conn.execute(
            "UPDATE role_evaluations SET system_score=NULL, "
            "status='insufficient_evidence' WHERE id=?",
            (row["evaluation_id"],))
        conn.commit()
        with pytest.raises(role_evaluation.AnnotationError, match="insufficient"):
            role_evaluation.annotate(
                conn, row["evaluation_id"], kind="accepted")
        assert conn.execute(
            "SELECT COUNT(*) FROM role_evaluation_annotations").fetchone()[0] == 0
    finally:
        conn.close()


@pytest.mark.parametrize("score", [1, 3, 5])
def test_annotation_adjusted_records_human_score(tmp_path, score):
    conn, row = _evaluated_conn(tmp_path, f"adjusted-{score}.db")
    try:
        annotation = role_evaluation.annotate(
            conn, row["evaluation_id"], kind="adjusted", score=score)
        assert annotation["kind"] == "adjusted"
        assert annotation["score"] == score
        rendered = role_evaluation.for_task(conn, "T1")[0]
        assert rendered["human_score"] == score
        assert rendered["delta"] == pytest.approx(score - 4.4, abs=0.05)
        assert rendered["system_score"] == 4.4
    finally:
        conn.close()


@pytest.mark.parametrize("score", [None, 0, 6, 4.5, "4"])
def test_annotation_adjusted_requires_integer_score_1_to_5(tmp_path, score):
    conn, row = _evaluated_conn(tmp_path, f"adjusted-bad-{score}.db")
    try:
        with pytest.raises(role_evaluation.AnnotationError):
            role_evaluation.annotate(
                conn, row["evaluation_id"], kind="adjusted", score=score)
        assert conn.execute(
            "SELECT COUNT(*) FROM role_evaluation_annotations").fetchone()[0] == 0
    finally:
        conn.close()


def test_annotation_skipped_writes_no_score(tmp_path):
    conn, row = _evaluated_conn(tmp_path, "skipped.db")
    try:
        annotation = role_evaluation.annotate(
            conn, row["evaluation_id"], kind="skipped", score=5,
            comment="not my call")
        assert annotation["kind"] == "skipped"
        assert annotation["score"] is None
        assert annotation["comment"] == "not my call"
        rendered = role_evaluation.for_task(conn, "T1")[0]
        assert rendered["human_score"] is None
        assert rendered["delta"] is None
    finally:
        conn.close()


def test_annotation_rejects_unknown_kind(tmp_path):
    conn, row = _evaluated_conn(tmp_path, "kind.db")
    try:
        with pytest.raises(role_evaluation.AnnotationError):
            role_evaluation.annotate(
                conn, row["evaluation_id"], kind="rejected")
        assert conn.execute(
            "SELECT COUNT(*) FROM role_evaluation_annotations").fetchone()[0] == 0
    finally:
        conn.close()


def test_annotation_rejects_comment_over_2000_chars(tmp_path):
    conn, row = _evaluated_conn(tmp_path, "comment.db")
    try:
        with pytest.raises(role_evaluation.AnnotationError):
            role_evaluation.annotate(
                conn, row["evaluation_id"], kind="accepted",
                comment="x" * 2001)
        assert conn.execute(
            "SELECT COUNT(*) FROM role_evaluation_annotations").fetchone()[0] == 0
    finally:
        conn.close()


def test_annotation_rejects_non_string_comment(tmp_path):
    conn, row = _evaluated_conn(tmp_path, "comment-type.db")
    try:
        with pytest.raises(role_evaluation.AnnotationError, match="string"):
            role_evaluation.annotate(
                conn, row["evaluation_id"], kind="accepted", comment=123)
        assert conn.execute(
            "SELECT COUNT(*) FROM role_evaluation_annotations").fetchone()[0] == 0
    finally:
        conn.close()


def test_annotation_rejects_closed_evaluation(tmp_path):
    conn, row = _evaluated_conn(
        tmp_path, "closed.db", terminal_status="closed",
        completion_key="closed:1")
    try:
        assert row["completion_status"] == "closed"
        with pytest.raises(role_evaluation.AnnotationError, match="closed"):
            role_evaluation.annotate(
                conn, row["evaluation_id"], kind="accepted")
        assert conn.execute(
            "SELECT COUNT(*) FROM role_evaluation_annotations").fetchone()[0] == 0
    finally:
        conn.close()


def test_annotation_unknown_evaluation_is_not_found(tmp_path):
    conn, _row = _evaluated_conn(tmp_path, "missing-eval.db")
    try:
        with pytest.raises(LookupError):
            role_evaluation.annotate(conn, "EV-NOPE", kind="accepted")
    finally:
        conn.close()


def test_annotations_are_append_only_and_read_model_takes_latest(tmp_path):
    conn, row = _evaluated_conn(tmp_path, "append.db")
    try:
        accepted = role_evaluation.annotate(
            conn, row["evaluation_id"], kind="accepted")
        latest = role_evaluation.for_task(conn, "T1")[0]
        assert latest["human_score"] == 4.4
        assert latest["delta"] == 0.0

        adjusted = role_evaluation.annotate(
            conn, row["evaluation_id"], kind="adjusted", score=5,
            supersedes_id=accepted["id"])
        latest = role_evaluation.for_task(conn, "T1")[0]
        assert latest["human_annotation"]["id"] == adjusted["id"]
        assert latest["human_annotation"]["supersedes_id"] == accepted["id"]
        assert latest["human_score"] == 5
        assert latest["delta"] == pytest.approx(0.6)

        skipped = role_evaluation.annotate(
            conn, row["evaluation_id"], kind="skipped",
            supersedes_id=adjusted["id"])
        latest = role_evaluation.for_task(conn, "T1")[0]
        assert latest["human_annotation"]["id"] == skipped["id"]
        assert latest["human_score"] is None
        assert latest["delta"] is None

        # Every annotation is retained (append-only) and the system row is
        # untouched.
        assert conn.execute(
            "SELECT COUNT(*) FROM role_evaluation_annotations").fetchone()[0] == 3
        assert conn.execute(
            "SELECT system_score FROM role_evaluations WHERE id=?",
            (row["evaluation_id"],)).fetchone()[0] == 4.4
    finally:
        conn.close()


def test_annotation_creates_no_human_todo_and_keeps_task_state(tmp_path):
    conn, row = _evaluated_conn(tmp_path, "no-side-effects.db")
    try:
        before_todos = conn.execute(
            "SELECT COUNT(*) FROM human_todos").fetchone()[0]
        before_status = conn.execute(
            "SELECT status FROM tasks WHERE id='T1'").fetchone()[0]
        role_evaluation.annotate(conn, row["evaluation_id"], kind="adjusted",
                                 score=3)
        assert conn.execute(
            "SELECT COUNT(*) FROM human_todos").fetchone()[0] == before_todos
        assert conn.execute(
            "SELECT status FROM tasks WHERE id='T1'").fetchone()[0] == (
                before_status)
    finally:
        conn.close()


def test_disabled_flag_stops_new_evaluations(tmp_path, monkeypatch):
    conn = db.connect(str(tmp_path / "disabled.db"))
    try:
        _executor_fixture(conn)
        monkeypatch.setattr(config, "ROLE_EVALUATION_ENABLED", False)
        assert role_evaluation.evaluate_task(
            conn, "T1", completion_key="done:1", terminal_status="done") == []
        assert conn.execute(
            "SELECT COUNT(*) FROM role_evaluations").fetchone()[0] == 0
    finally:
        conn.close()


def test_feature_flag_is_off_by_default(monkeypatch):
    monkeypatch.setattr(config, "ROLE_EVALUATION_ENABLED", False)
    assert role_evaluation.enabled() is False


# ---- review-fix coverage ---------------------------------------------------


def test_infrastructure_failure_is_excluded_from_acceptance_denominator(tmp_path):
    """REE-FACTS-3: infra/harness steps never widen acceptance/first-pass."""
    conn = db.connect(str(tmp_path / "infra-excluded.db"))
    try:
        _task(conn, "T-FACTS", status="done")
        _workflow(conn, "W-FACTS", "T-FACTS")
        _step(conn, "W-FACTS", "OK", "exec", status="approved", run_id="R-OK")
        _step(conn, "W-FACTS", "INFRA", "exec", status="failed",
              run_id="R-INFRA", failure_reason="lease_expired")
        _run(conn, "R-OK", "exec", "T-FACTS")
        _run(conn, "R-INFRA", "exec", "T-FACTS", status="failed",
             failure_class="lease_expired")
        conn.commit()

        row = role_evaluation.evaluate_task(
            conn, "T-FACTS", completion_key="done:1",
            terminal_status="done")[0]
        dims = {d["dimension"]: d for d in row["breakdown"]["dimensions"]}
        # One eligible owned step, approved: the infra-failed step is excluded
        # from both the acceptance and first-pass denominators.
        assert dims["own_step_acceptance"]["normalized"] == pytest.approx(1.0)
        assert dims["own_step_acceptance"]["evidence"] == {
            "approved": 1, "owned": 1}
        assert dims["first_pass"]["normalized"] == pytest.approx(1.0)
        assert dims["first_pass"]["evidence"] == {
            "first_pass": 1, "approved": 1}
        # Exclusions are reported separately, never counted as role failure.
        assert row["evidence"]["failures"]["infrastructure"] == 1
        assert row["evidence"]["failures"]["role"] == 0
        assert row["evidence"]["failures"]["excluded_steps"] == ["INFRA"]
        assert row["evidence"]["failures"]["denominator"] == 1
    finally:
        conn.close()


def test_for_task_projection_hides_human_annotation_from_roles(tmp_path):
    conn = db.connect(str(tmp_path / "projection.db"))
    try:
        _executor_fixture(conn)
        row = role_evaluation.evaluate_task(
            conn, "T1", completion_key="done:1", terminal_status="done")[0]
        role_evaluation.annotate(
            conn, row["evaluation_id"], kind="adjusted", score=2,
            comment="secret comment")
        role_evaluation.annotate(
            conn, row["evaluation_id"], kind="skipped", comment="second")
        # Re-annotate to ensure the latest one carries a comment.
        role_evaluation.annotate(
            conn, row["evaluation_id"], kind="adjusted", score=5,
            comment="secret comment")

        human = role_evaluation.for_task(conn, "T1", include_human=True)[0]
        assert human["human_annotation"]["comment"] == "secret comment"
        assert human["human_score"] == 5

        projected = role_evaluation.for_task(
            conn, "T1", include_human=False)[0]
        assert projected["system_score"] == 4.4
        assert projected["human_annotation"] is None
        assert projected["human_score"] is None
        assert projected["delta"] is None
    finally:
        conn.close()


def test_annotation_supersedes_must_reference_same_evaluation(tmp_path):
    conn = db.connect(str(tmp_path / "supersedes.db"))
    try:
        _executor_fixture(conn)
        first = role_evaluation.evaluate_task(
            conn, "T1", completion_key="done:1", terminal_status="done")[0]
        second = role_evaluation.evaluate_task(
            conn, "T1", completion_key="done:2", terminal_status="done")[0]
        prior = role_evaluation.annotate(
            conn, first["evaluation_id"], kind="accepted")

        with pytest.raises(role_evaluation.AnnotationError, match="same"):
            role_evaluation.annotate(
                conn, second["evaluation_id"], kind="adjusted", score=3,
                supersedes_id=prior["id"])
        with pytest.raises(role_evaluation.AnnotationError, match="existing"):
            role_evaluation.annotate(
                conn, second["evaluation_id"], kind="adjusted", score=3,
                supersedes_id="AN-NOPE")
    finally:
        conn.close()


def test_evaluation_staging_does_not_commit_unrelated_writes(tmp_path):
    """``commit=False`` leaves the rows staged in the caller's transaction."""
    conn = db.connect(str(tmp_path / "staging.db"))
    try:
        _executor_fixture(conn)
        conn.commit()
        role_evaluation.evaluate_task(
            conn, "T1", completion_key="done:1", terminal_status="done",
            commit=False)
        assert conn.in_transaction is True
        # Not committed: rolling back discards the staged evaluation.
        conn.rollback()
        assert conn.execute(
            "SELECT COUNT(*) FROM role_evaluations").fetchone()[0] == 0
        # The caller owns the boundary and can commit it explicitly.
        role_evaluation.evaluate_task(
            conn, "T1", completion_key="done:1", terminal_status="done",
            commit=False)
        conn.commit()
        assert conn.execute(
            "SELECT COUNT(*) FROM role_evaluations").fetchone()[0] == 1
    finally:
        conn.close()


def test_cancel_evaluates_dispatch_and_delegation_children(tmp_path):
    conn = db.connect(str(tmp_path / "cancel-children.db"))
    try:
        _task(conn, "P", status="in_progress")
        now = NOW
        conn.execute(
            "INSERT INTO tasks (id, title, type, status, assignee, parent_id, "
            "parent_step_id, created_at, updated_at) "
            "VALUES ('D-FLOW','D-FLOW','dispatch','in_progress','exec','P',"
            "NULL,?,?)", (now, now))
        conn.execute(
            "INSERT INTO tasks (id, title, type, status, assignee, parent_id, "
            "parent_step_id, created_at, updated_at) "
            "VALUES ('G-DELEG','G-DELEG','feature','in_progress','exec','P',"
            "'S1',?,?)", (now, now))
        conn.commit()

        tasks_service.cancel(conn, "P", role="human")

        for cid in ("D-FLOW", "G-DELEG"):
            assert conn.execute(
                "SELECT status FROM tasks WHERE id=?", (cid,)
            ).fetchone()["status"] == "closed"
            rows = role_evaluation.for_task(conn, cid)
            assert len(rows) == 1, cid
            assert rows[0]["completion_status"] == "closed"
            assert rows[0]["completion_key"].startswith("cancel_child:")
    finally:
        conn.close()


def test_workflow_driven_child_close_is_evaluated(tmp_path):
    conn = db.connect(str(tmp_path / "delegation-close.db"))
    try:
        from anvil.services.workflow_common import close_step_delegations
        _task(conn, "P2", status="in_progress")
        _workflow(conn, "W2", "P2", status="running")
        _step(conn, "W2", "S1", "exec", status="failed", run_id="R-F")
        now = NOW
        conn.execute(
            "INSERT INTO tasks (id, title, type, status, assignee, parent_id, "
            "parent_step_id, created_at, updated_at) "
            "VALUES ('CHILD','CHILD','feature','in_progress','exec','P2',"
            "'S1',?,?)", (now, now))
        conn.commit()

        closed = close_step_delegations(conn, "W2", "S1", reason="step_failed")
        assert closed == ["CHILD"]
        conn.commit()
        assert conn.execute(
            "SELECT status FROM tasks WHERE id='CHILD'").fetchone()["status"] == (
                "closed")
        rows = role_evaluation.for_task(conn, "CHILD")
        assert len(rows) == 1
        assert rows[0]["completion_status"] == "closed"
        assert rows[0]["completion_key"].startswith("delegation_close:")
    finally:
        conn.close()


def test_reopen_then_recomplete_produces_a_new_evaluation_row(tmp_path):
    conn = db.connect(str(tmp_path / "reopen.db"))
    try:
        _task(conn, "R1", status="in_progress")
        _workflow(conn, "WR", "R1", status="done")
        _step(conn, "WR", "S1", "exec", status="approved", run_id="RR")
        _run(conn, "RR", "exec", "R1")
        conn.commit()

        tasks_service.cancel(conn, "R1", role="human")
        assert role_evaluation.for_task(conn, "R1")[0]["completion_status"] == (
            "closed")

        tasks_service.reopen(conn, "R1")
        assert conn.execute(
            "SELECT status FROM tasks WHERE id='R1'").fetchone()["status"] == (
                "in_review")
        result = tasks_service.review(
            conn, "R1", True, role="human", notify_rework=False,
            notify_parent=False)
        assert result["status"] == "done"

        rows = conn.execute(
            "SELECT completion_key, completion_status FROM role_evaluations "
            "WHERE task_id='R1' ORDER BY created_at, rowid").fetchall()
        assert len(rows) == 2
        assert {row["completion_status"] for row in rows} == {"closed", "done"}
        assert rows[0]["completion_key"] != rows[1]["completion_key"]
        latest = role_evaluation.for_task(conn, "R1")[0]
        assert latest["completion_status"] == "done"
    finally:
        conn.close()


def test_workflow_finalize_done_path_produces_evaluation(tmp_path, monkeypatch):
    """The workflow finalize seam (``_finalize_if_done``) reaches done + eval."""
    monkeypatch.setattr(config, "ACCEPTANCE_STEP_ENABLED", True)
    from anvil.services.workflow_review import _finalize_if_done
    conn = db.connect(str(tmp_path / "finalize.db"))
    try:
        _task(conn, "F1", status="in_progress")
        _workflow(conn, "WF", "F1", status="running", definition={"steps": [
            {"id": "DONE", "role": "exec", "kind": "decision",
             "accepts_task": True}]})
        _step(conn, "WF", "DONE", "exec", status="approved", kind="decision",
              run_id="RF")
        _run(conn, "RF", "exec", "F1")
        conn.commit()

        _finalize_if_done(conn, "WF")

        assert conn.execute(
            "SELECT status FROM tasks WHERE id='F1'").fetchone()["status"] == (
                "done")
        rows = role_evaluation.for_task(conn, "F1")
        assert len(rows) == 1
        assert rows[0]["completion_status"] == "done"
        assert rows[0]["completion_key"].startswith("acceptance:")
    finally:
        conn.close()
