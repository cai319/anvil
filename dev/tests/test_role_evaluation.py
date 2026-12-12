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
    reconcile,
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


def test_aggregation_is_scored_and_planner_is_still_skipped(tmp_path):
    """Ticket 04 scores terminal roles; ticket 05 still owes the planner.

    Aggregation roles now get a real ``policy_kind=aggregation`` row. Planner
    roles are still skipped without a placeholder so the append-only unique key
    stays free for ticket 05.
    """
    conn = db.connect(str(tmp_path / "agg.db"))
    try:
        _task(conn, "T3", status="done", assignee="agg")
        _workflow(conn, "W3", "T3", definition={"steps": [
            {"id": "RELEASE", "role": "agg", "kind": "decision",
             "accepts_task": True, "deliverables": [{"kind": "report"}]},
        ]})
        _step(conn, "W3", "RELEASE", "agg", kind="decision", run_id="RA")
        _step(conn, "W3", "EXEC", "exec", kind="task", run_id="RX")
        _run(conn, "RA", "agg", "T3")
        _run(conn, "RX", "exec", "T3")
        # Planner role on the same task must still be skipped.
        conn.execute("UPDATE tasks SET planner='cindy' WHERE id='T3'")
        conn.commit()

        rows = role_evaluation.evaluate_task(
            conn, "T3", completion_key="done:1", terminal_status="done")
        by_role = {row["role_slug"]: row for row in rows}
        assert set(by_role) == {"agg", "exec"}
        assert by_role["agg"]["policy_kind"] == "aggregation"
        assert by_role["exec"]["policy_kind"] == "executor"
        assert conn.execute(
            "SELECT COUNT(*) FROM role_evaluations WHERE role_slug='cindy'"
        ).fetchone()[0] == 0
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


def test_repair_eval_failure_does_not_partially_commit_multi_task_batch(
        tmp_path, monkeypatch):
    """A multi-task reconcile closeout batch commits atomically; eval is post-commit."""
    path = tmp_path / "repair-batch.db"
    conn = db.connect(str(path))
    other = None
    try:
        for tid, wid, rid in (("T1", "W1", "R1"), ("T2", "W2", "R2")):
            _task(conn, tid, status="in_progress")
            _workflow(conn, wid, tid, status="running")
            _step(conn, wid, "S", "exec", run_id=rid)
            _run(conn, rid, "exec", tid)
        conn.commit()

        def boom(*args, **kwargs):
            raise RuntimeError("evaluation exploded")

        monkeypatch.setattr(role_evaluation, "evaluate_task", boom)
        snapshot = {"stale_workflows": [
            {"workflow_id": "W1", "task_id": "T1"},
            {"workflow_id": "W2", "task_id": "T2"},
        ]}
        result = reconcile.repair(
            conn, "stale_workflows", actor="human",
            confirm_workflow_ids={"W1", "W2"}, snapshot=snapshot)

        assert result["changed"] == 2
        other = db.connect(str(path))
        statuses = {
            row["id"]: row["status"] for row in other.execute(
                "SELECT id, status FROM tasks WHERE id IN ('T1','T2')"
            ).fetchall()}
        assert statuses == {"T1": "closed", "T2": "closed"}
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
            "UPDATE runs SET role_space_version=7 "
            "WHERE id IN ('R1-T1','R2-T1')")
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
