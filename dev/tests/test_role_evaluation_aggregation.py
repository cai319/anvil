"""REE-SCOPE-3/4, REE-SCORE-4/7: aggregation/report policy (ticket 04).

Terminal roles (PM, report collector, final reviewer) are scored only on the
deliverable contract of their own aggregation/report step: coverage,
evidence/decision traceability, downstream rework and review quality. Task-level
``done``/``closed`` and task deliverables are context only and never enter the
score.
"""
from __future__ import annotations

import json

import pytest

from anvil import config, db
from anvil.services import role_evaluation

NOW = "2026-12-12T00:00:00+00:00"


@pytest.fixture(autouse=True)
def _enabled(monkeypatch):
    monkeypatch.setattr(config, "ROLE_EVALUATION_ENABLED", True)


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _task(conn, tid: str, *, status: str = "done",
          assignee: str | None = "pm", planner: str | None = None) -> None:
    conn.execute(
        "INSERT INTO tasks (id, title, status, assignee, planner, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
        (tid, tid, status, assignee, planner, NOW, NOW))


def _workflow(conn, wid: str, tid: str, *, status: str = "done",
              definition: dict | None = None) -> None:
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?)",
        (wid, tid, _json(definition or {}), status, NOW, NOW))


def _step(conn, wid: str, sid: str, role: str, *, status: str = "approved",
          rework: int = 0, kind: str = "decision",
          run_id: str | None = None, acceptance: list | None = None,
          contract: str | None = None,
          deliverables: list | None = None) -> None:
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "status, rework_count, kind, run_id, acceptance_json, contract, "
        "deliverables_json, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (wid, sid, sid, role, status, rework, kind, run_id,
         _json(acceptance or []), contract, _json(deliverables or []), NOW))


def _run(conn, rid: str, role: str, tid: str, *,
         status: str = "completed") -> None:
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at, "
        "ended_at) VALUES (?,?,?,?,?,?)", (rid, role, tid, status, NOW, NOW))


def _decision(conn, did: str, tid: str, wid: str, sid: str,
              decision: str = "approve") -> None:
    conn.execute(
        "INSERT INTO decisions (id, packet_id, task_id, workflow_id, step_id, "
        "authority, decider_type, decider, decision, created_at) "
        "VALUES (?,?,?,?,?,'human','human','human',?,?)",
        (did, "PKT-" + did, tid, wid, sid, decision, NOW))


def _verdict(conn, cid: str, tid: str, wid: str, sid: str,
             status: str = "met") -> None:
    conn.execute(
        "INSERT INTO check_ledger (record_type, task_id, workflow_id, step_id, "
        "scope_step_id, check_id, verdict_status, created_at) "
        "VALUES ('verdict',?,?,?,?,?,?,?)",
        (tid, wid, sid, sid, cid, status, NOW))


def _aggregation_step(conn, *, tid: str, wid: str, sid: str = "REPORT",
                      role: str = "pm", status: str = "approved",
                      rework: int = 0, acceptance: list | None = None,
                      deliverables: list | None = None,
                      contract: str | None = None,
                      review: str | None = "approve",
                      verdict: str | None = "met") -> None:
    """One task + final aggregation/report step with selected engine facts."""
    _task(conn, tid)
    _workflow(conn, wid, tid, definition={"steps": [{
        "id": sid, "role": role, "kind": "decision", "accepts_task": True,
        "deliverables": [{"kind": "report"}]}]})
    _step(conn, wid, sid, role, status=status, rework=rework,
          acceptance=acceptance, contract=contract,
          deliverables=deliverables, run_id=f"R-{tid}")
    _run(conn, f"R-{tid}", role, tid)
    if review is not None:
        _decision(conn, f"DEC-{tid}", tid, wid, sid, decision=review)
    if verdict is not None:
        _verdict(conn, f"CHK-{tid}", tid, wid, sid, status=verdict)


def _good_aggregation(conn, tid: str = "T-GOOD", wid: str = "W-GOOD") -> None:
    _aggregation_step(
        conn, tid=tid, wid=wid,
        acceptance=[{"kind": "test", "criterion": "report covers every slice"}],
        deliverables=[{"kind": "report", "ref": "out/report.md"}],
        contract="complete, cited release report")


def _poor_aggregation(conn, tid: str = "T-BAD", wid: str = "W-BAD") -> None:
    _aggregation_step(
        conn, tid=tid, wid=wid, status="submitted", rework=1,
        acceptance=None, deliverables=None, review=None, verdict=None)


def _evaluate(conn, tid: str, *, terminal: str = "done") -> None:
    role_evaluation.evaluate_task(
        conn, tid, completion_key=f"{terminal}:1", terminal_status=terminal)


def _row(conn, tid: str, role: str = "pm") -> dict:
    latest = {r["role_slug"]: r
              for r in role_evaluation.for_task(conn, tid, include_closed=True)}
    return latest[role]


def test_good_aggregation_scores_on_its_own_contract(tmp_path):
    conn = db.connect(str(tmp_path / "good.db"))
    try:
        _good_aggregation(conn)
        conn.commit()

        rows = role_evaluation.evaluate_task(
            conn, "T-GOOD", completion_key="done:1", terminal_status="done")
        assert len(rows) == 1
        row = rows[0]
        assert row["role_slug"] == "pm"
        assert row["policy_kind"] == "aggregation"
        assert row["policy_version"] == "ree-v1"
        assert row["status"] == "scored"
        assert row["system_score"] == 5.0
        # Owned=1: min(1, 1/4) * (0.6 + 0.4*1) = 0.25
        assert row["system_confidence"] == pytest.approx(0.25)

        breakdown = row["breakdown"]
        assert breakdown["policy_kind"] == "aggregation"
        assert breakdown["weights"] == {
            "contract_coverage": 0.40,
            "evidence_traceability": 0.30,
            "downstream_rework": 0.20,
            "review_quality": 0.10,
        }
        dims = {d["dimension"]: d for d in breakdown["dimensions"]}
        assert set(dims) == {
            "contract_coverage", "evidence_traceability",
            "downstream_rework", "review_quality"}
        for dim in dims.values():
            assert {"raw", "normalized", "weight", "contribution",
                    "evidence"} <= set(dim)
        assert dims["contract_coverage"]["normalized"] == pytest.approx(1.0)
        assert dims["evidence_traceability"]["normalized"] == pytest.approx(1.0)
        assert dims["downstream_rework"]["normalized"] == pytest.approx(1.0)
        assert dims["review_quality"]["normalized"] == pytest.approx(1.0)
        # Task status is context only; it is not a weighted dimension.
        assert "task_status" not in dims
        assert row["evidence"]["task_context"]["status"] == "done"
        assert row["evidence"]["owned_steps"] == ["REPORT"]
    finally:
        conn.close()


def test_poor_aggregation_scores_low_even_on_a_successful_task(tmp_path):
    conn = db.connect(str(tmp_path / "bad.db"))
    try:
        _poor_aggregation(conn)
        # A task-level final artifact must not lift the role's own score.
        conn.execute(
            "INSERT INTO task_deliverables (id, task_id, step_id, kind, title, "
            "ref, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
            ("D-FINAL", "T-BAD", None, "file", "final report",
             "out/final.md", NOW, NOW))
        conn.commit()

        _evaluate(conn, "T-BAD")
        row = _row(conn, "T-BAD")
        assert row["policy_kind"] == "aggregation"
        assert row["status"] == "scored"
        # S = .4*0 + .3*0 + .2*.5 + .1*.6 = .16 -> 1 + 4*.16 = 1.64 -> 1.6
        assert row["system_score"] == 1.6
        dims = {d["dimension"]: d for d in row["breakdown"]["dimensions"]}
        assert dims["contract_coverage"]["normalized"] == pytest.approx(0.0)
        assert dims["evidence_traceability"]["normalized"] == pytest.approx(0.0)
        assert dims["downstream_rework"]["normalized"] == pytest.approx(0.5)
        assert dims["review_quality"]["normalized"] == pytest.approx(0.6)
        assert "task_deliverables" not in row["evidence"]
    finally:
        conn.close()


def test_good_aggregation_is_not_penalized_by_a_poor_task(tmp_path):
    """A closed task with failed other-role steps does not lower the score."""
    conn = db.connect(str(tmp_path / "poor-task.db"))
    try:
        _aggregation_step(
            conn, tid="T-CLOSED", wid="W-CLOSED",
            acceptance=[{"kind": "test", "criterion": "covers every slice"}],
            deliverables=[{"kind": "report", "ref": "out/report.md"}],
            contract="complete, cited release report")
        # Failed executor step: belongs to another role and another step.
        _step(conn, "W-CLOSED", "BUILD", "dev", status="failed", kind="task",
              run_id="R-BUILD")
        _run(conn, "R-BUILD", "dev", "T-CLOSED", status="failed")
        conn.execute("UPDATE tasks SET status='closed' WHERE id='T-CLOSED'")
        conn.commit()

        _evaluate(conn, "T-CLOSED", terminal="closed")
        row = _row(conn, "T-CLOSED")
        assert row["completion_status"] == "closed"
        assert row["policy_kind"] == "aggregation"
        assert row["system_score"] == 5.0
        assert row["evidence"]["task_context"]["status"] == "closed"
    finally:
        conn.close()


def test_aggregation_coverage_uses_acceptance_verdicts(tmp_path):
    """Coverage is met-verdicts over declared criteria, not step approval."""
    conn = db.connect(str(tmp_path / "partial.db"))
    try:
        _aggregation_step(
            conn, tid="T-PART", wid="W-PART",
            acceptance=[{"kind": "test", "criterion": "a"},
                        {"kind": "test", "criterion": "b"}],
            deliverables=[{"kind": "report", "ref": "out/report.md"}],
            verdict="met")  # one met verdict for two declared criteria
        conn.commit()

        _evaluate(conn, "T-PART")
        row = _row(conn, "T-PART")
        dims = {d["dimension"]: d for d in row["breakdown"]["dimensions"]}
        # acceptance coverage .5 and deliverable completeness 1.0 -> .75
        assert dims["contract_coverage"]["normalized"] == pytest.approx(0.75)
        evidence = dims["contract_coverage"]["evidence"]["steps"]["REPORT"]
        assert evidence["met"] == 1
        assert evidence["declared"] == 2
    finally:
        conn.close()


def test_aggregation_insufficient_evidence_is_not_a_zero(tmp_path):
    conn = db.connect(str(tmp_path / "empty.db"))
    try:
        _task(conn, "T-EMPTY")
        _workflow(conn, "W-EMPTY", "T-EMPTY")
        _step(conn, "W-EMPTY", "EXEC", "dev", kind="task", run_id="R-E")
        _run(conn, "R-E", "dev", "T-EMPTY")
        # Role config says aggregation, but it owns no step in the workflow.
        conn.execute(
            "INSERT INTO roles (slug, display_name, home_path, definition_json, "
            "created_at, updated_at) VALUES (?,?,?,?,?,?)",
            ("pm", "PM", "agents/pm",
             _json({"evaluation": {"policy": "aggregation"}}), NOW, NOW))
        conn.commit()

        _evaluate(conn, "T-EMPTY")
        row = _row(conn, "T-EMPTY")
        assert row["policy_kind"] == "aggregation"
        assert row["status"] == "insufficient_evidence"
        assert row["insufficient_evidence"] is True
        assert row["system_score"] is None
        assert row["breakdown"]["policy_kind"] == "aggregation"
        assert row["breakdown"]["weights"]["contract_coverage"] == (
            pytest.approx(0.40))
        assert row["breakdown"]["insufficient_reasons"] == ["no_owned_steps"]
    finally:
        conn.close()
