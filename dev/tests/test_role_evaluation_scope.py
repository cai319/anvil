"""REE-SCOPE / REE-FACTS: role scope and episode facts seam (ticket 02)."""
from __future__ import annotations

import json

from anvil import config, db
from anvil.services import role_evaluation
from anvil.services import role_evaluation_scope as scope


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _task(conn, tid: str = "T1", *, status: str = "done",
          planner: str | None = None) -> None:
    conn.execute(
        "INSERT INTO tasks (id, title, status, planner, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?)",
        (tid, tid, status, planner,
         "2026-12-12T00:00:00+00:00", "2026-12-12T00:00:00+00:00"))


def _workflow(conn, wid: str, tid: str, *, status: str = "done",
              created_at: str = "2026-12-12T00:00:01+00:00",
              definition: dict | None = None,
              execution_no: int = 1) -> None:
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, created_at, "
        "updated_at, execution_no) VALUES (?,?,?,?,?,?,?)",
        (wid, tid, _json(definition or {}), status, created_at, created_at,
         execution_no))


def _step(conn, wid: str, sid: str, role: str, *, status: str = "approved",
          rework: int = 0, kind: str = "task", run_id: str | None = None,
          acceptance: list | None = None, contract: str | None = None,
          deliverables: list | None = None, failure_reason: str | None = None,
          started_at: str | None = None) -> None:
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "status, rework_count, kind, run_id, acceptance_json, contract, "
        "deliverables_json, failure_reason, started_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (wid, sid, sid, role, status, rework, kind, run_id,
         _json(acceptance or []), contract, _json(deliverables or []),
         failure_reason, started_at, "2026-12-12T00:00:02+00:00"))


def _run(conn, rid: str, role: str, tid: str, *, status: str = "completed",
         failure_class: str | None = None,
         suspend_kind: str | None = None) -> None:
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, failure_class, "
        "suspend_kind, started_at, ended_at) VALUES (?,?,?,?,?,?,?,?)",
        (rid, role, tid, status, failure_class, suspend_kind,
         "2026-12-12T00:00:01+00:00", "2026-12-12T00:00:02+00:00"))


def _tokens(conn, rid: str, role: str, tid: str, tokens: int) -> None:
    conn.execute(
        "INSERT INTO token_usage (role_slug, task_id, run_id, input_tokens, "
        "output_tokens, cache_read_tokens, cache_creation_tokens, recorded_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (role, tid, rid, tokens, 0, 0, 0, "2026-12-12T00:00:02+00:00"))


def _connect(tmp_path):
    return db.connect(str(tmp_path / "scope.db"))


def test_executor_scope_uses_latest_done_workflow_and_owned_steps(tmp_path):
    conn = _connect(tmp_path)
    try:
        _task(conn)
        # Older accepted execution and a newer terminated one are context only.
        _workflow(conn, "W-OLD", "T1", status="terminated",
                  created_at="2026-12-12T00:00:01+00:00")
        _step(conn, "W-OLD", "OLD", "exec")
        _workflow(conn, "W-DONE", "T1", status="done",
                  created_at="2026-12-12T00:00:02+00:00")
        _step(conn, "W-DONE", "S1", "exec", status="approved",
              acceptance=[{"kind": "test", "criterion": "works"}],
              contract="do not break callers",
              deliverables=[{"kind": "file", "ref": "a.py"}],
              run_id="R1", started_at="2026-12-12T00:00:03+00:00")
        _step(conn, "W-DONE", "S2", "exec", status="failed", rework=1,
              run_id="R2", failure_reason="agent_error",
              started_at="2026-12-12T00:00:04+00:00")
        _step(conn, "W-DONE", "OTHER", "other-role", status="approved")
        _workflow(conn, "W-NEWER", "T1", status="terminated",
                  created_at="2026-12-12T00:00:05+00:00",
                  execution_no=2)
        _run(conn, "R1", "exec", "T1", status="completed")
        _run(conn, "R2", "exec", "T1", status="failed",
             failure_class="agent_error")
        _tokens(conn, "R1", "exec", "T1", 15)
        _tokens(conn, "R2", "exec", "T1", 10)
        conn.commit()

        resolved = scope.role_scope(conn, "T1", "exec")
        assert resolved["policy_kind"] == scope.POLICY_EXECUTOR
        assert resolved["workflow"]["id"] == "W-DONE"
        assert [s["step_id"] for s in resolved["owned_steps"]] == ["S1", "S2"]

        facts = scope.episode_facts(conn, "T1", "exec")
        assert facts["status"] == scope.STATUS_OK
        assert facts["policy_kind"] == scope.POLICY_EXECUTOR
        assert [s["step_id"] for s in facts["steps"]] == ["S1", "S2"]

        first = facts["steps"][0]
        assert first["status"] == "approved"
        assert first["acceptance"] == [{"kind": "test", "criterion": "works"}]
        assert first["contract"] == "do not break callers"
        assert first["deliverables"] == [{"kind": "file", "ref": "a.py"}]
        assert first["tokens"] == 15
        assert first["failure"] is None

        second = facts["steps"][1]
        assert second["status"] == "failed"
        assert second["rework_count"] == 1
        assert second["tokens"] == 10
        assert second["failure"]["attribution"] == scope.failure_attribution.ROLE
        assert second["failure"]["failure_class"] == "agent_error"

        assert facts["totals"]["owned"] == 2
        assert facts["totals"]["approved"] == 1
        assert facts["totals"]["failed"] == 1
        assert facts["totals"]["first_pass"] == 1
        assert facts["totals"]["rework_steps"] == 1
        assert facts["tokens"] == 25
        assert facts["failures"]["role"] == 1
        assert facts["failures"]["excluded"] == 0
        assert facts["failures"]["denominator"] == 2
    finally:
        conn.close()


def test_aggregation_scope_is_the_roles_own_final_step_not_task_deliverables(tmp_path):
    conn = _connect(tmp_path)
    try:
        _task(conn, "T2")
        _workflow(
            conn, "W2", "T2", status="done",
            definition={"steps": [
                {"id": "EXEC", "role": "exec", "kind": "task"},
                {"id": "RELEASE", "role": "agg", "kind": "decision",
                 "deliverables": [{"kind": "report"}]},
            ]})
        _step(conn, "W2", "EXEC", "exec")
        _step(conn, "W2", "RELEASE", "agg", kind="decision", run_id="RA",
              deliverables=[{"kind": "report", "ref": "release.md"}])
        _run(conn, "RA", "agg", "T2")
        # A task-level deliverable belongs to the task, not to the aggregation
        # role's personal output.
        conn.execute(
            "INSERT INTO task_deliverables (id, task_id, step_id, kind, title, "
            "ref, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
            ("D1", "T2", None, "file", "final report", "out/final.md",
             "2026-12-12T00:00:03+00:00", "2026-12-12T00:00:03+00:00"))
        conn.commit()

        resolved = scope.role_scope(conn, "T2", "agg")
        assert resolved["policy_kind"] == scope.POLICY_AGGREGATION
        assert [s["step_id"] for s in resolved["owned_steps"]] == ["RELEASE"]

        facts = scope.episode_facts(conn, "T2", "agg")
        assert facts["status"] == scope.STATUS_OK
        assert facts["policy_kind"] == scope.POLICY_AGGREGATION
        assert [s["step_id"] for s in facts["steps"]] == ["RELEASE"]
        assert facts["totals"]["owned"] == 1
        assert "task_deliverables" not in facts
        assert facts["steps"][0]["deliverables"] == [
            {"kind": "report", "ref": "release.md"}]
    finally:
        conn.close()


def test_explicit_role_definition_policy_wins(tmp_path):
    conn = _connect(tmp_path)
    try:
        _task(conn, "T3")
        conn.execute(
            "INSERT INTO roles (slug, display_name, home_path, definition_json, "
            "created_at, updated_at) VALUES (?,?,?,?,?,?)",
            ("agg-explicit", "Agg", "agents/agg", _json(
                {"evaluation": {"policy": "aggregation"}}),
             "2026-12-12T00:00:00+00:00", "2026-12-12T00:00:00+00:00"))
        _workflow(conn, "W3", "T3", status="done")
        _step(conn, "W3", "REPORT", "agg-explicit")
        conn.commit()

        resolved = scope.role_scope(conn, "T3", "agg-explicit")
        assert resolved["policy_kind"] == scope.POLICY_AGGREGATION
    finally:
        conn.close()


def test_final_workflow_falls_back_to_latest_when_none_is_done(tmp_path):
    conn = _connect(tmp_path)
    try:
        _task(conn, "T4", status="in_progress")
        _workflow(conn, "W-RUN", "T4", status="running",
                  created_at="2026-12-12T00:00:01+00:00")
        _workflow(conn, "W-TERM", "T4", status="terminated",
                  created_at="2026-12-12T00:00:02+00:00", execution_no=2)
        _step(conn, "W-TERM", "S", "exec", status="failed")
        conn.commit()

        resolved = scope.role_scope(conn, "T4", "exec")
        assert resolved["workflow"]["id"] == "W-TERM"
        assert [s["step_id"] for s in resolved["owned_steps"]] == ["S"]
    finally:
        conn.close()


def _draft(conn, did: str, tid: str, *, status: str = "approved",
           kind: str = "workflow", tree: dict | None = None,
           decided_at: str | None = "2026-12-12T00:00:03+00:00") -> None:
    conn.execute(
        "INSERT INTO board_drafts (id, goal, tree_json, status, created_by, "
        "created_at, decided_at, kind, source_task) VALUES (?,?,?,?,?,?,?,?,?)",
        (did, "plan", _json(tree or {}), status, "agent:cindy",
         "2026-12-12T00:00:01+00:00", decided_at, kind, tid))


def test_planner_scope_uses_approved_draft_and_never_fakes_a_step(tmp_path):
    conn = _connect(tmp_path)
    try:
        _task(conn, "T5", planner="cindy")
        _draft(conn, "D1", "T5", tree={"steps": [
            {"id": "A", "role": "exec", "kind": "task",
             "acceptance": [{"kind": "test"}]},
            {"id": "B", "role": "exec", "kind": "task"},
        ]})
        conn.commit()

        resolved = scope.role_scope(conn, "T5", "cindy")
        assert resolved["policy_kind"] == scope.POLICY_PLANNER
        assert resolved["owned_steps"] == []
        assert resolved["planner_evidence"]["source"] == "draft"
        assert resolved["planner_evidence"]["draft_id"] == "D1"
        assert [s["step_id"] for s in
                resolved["planner_evidence"]["plan_steps"]] == ["A", "B"]

        facts = scope.episode_facts(conn, "T5", "cindy")
        assert facts["status"] == scope.STATUS_OK
        assert facts["policy_kind"] == scope.POLICY_PLANNER
        assert facts["steps"] == []
        assert facts["owned_steps"] == []
        assert facts["planner_evidence"]["draft_id"] == "D1"
    finally:
        conn.close()


def test_planner_falls_back_to_the_accepted_workflow_plan(tmp_path):
    conn = _connect(tmp_path)
    try:
        _task(conn, "T6", planner="cindy")
        _workflow(conn, "W6", "T6", status="done", definition={"steps": [
            {"id": "A", "role": "exec", "kind": "task"},
        ]})
        conn.commit()

        facts = scope.episode_facts(conn, "T6", "cindy")
        assert facts["status"] == scope.STATUS_OK
        evidence = facts["planner_evidence"]
        assert evidence["source"] == "workflow"
        assert evidence["workflow_id"] == "W6"
        assert [s["step_id"] for s in evidence["plan_steps"]] == ["A"]
    finally:
        conn.close()


def test_planner_without_plan_evidence_is_insufficient(tmp_path):
    conn = _connect(tmp_path)
    try:
        _task(conn, "T7", planner="cindy")
        conn.commit()

        facts = scope.episode_facts(conn, "T7", "cindy")
        assert facts["status"] == scope.INSUFFICIENT_EVIDENCE
        assert facts["insufficient_reasons"] == ["no_planner_evidence"]
        assert facts["policy_kind"] == scope.POLICY_PLANNER
    finally:
        conn.close()


def test_role_without_owned_steps_is_insufficient(tmp_path):
    conn = _connect(tmp_path)
    try:
        _task(conn, "T8")
        _workflow(conn, "W8", "T8", status="done")
        _step(conn, "W8", "S", "exec")
        conn.commit()

        facts = scope.episode_facts(conn, "T8", "ghost")
        assert facts["status"] == scope.INSUFFICIENT_EVIDENCE
        assert facts["insufficient_reasons"] == ["no_owned_steps"]
        assert facts["totals"]["owned"] == 0
    finally:
        conn.close()


def test_all_infrastructure_harness_unknown_evidence_is_insufficient(tmp_path):
    conn = _connect(tmp_path)
    try:
        _task(conn, "T9")
        _workflow(conn, "W9", "T9", status="done")
        _step(conn, "W9", "F-INFRA", "exec", status="failed", run_id="R-INFRA",
              started_at="2026-12-12T00:00:01+00:00")
        _step(conn, "W9", "F-HARNESS", "exec", status="failed",
              run_id="R-HARNESS", started_at="2026-12-12T00:00:02+00:00")
        _step(conn, "W9", "F-UNKNOWN", "exec", status="failed",
              failure_reason="mystery", started_at="2026-12-12T00:00:03+00:00")
        _run(conn, "R-INFRA", "exec", "T9", status="failed",
             failure_class="system_restart")
        _run(conn, "R-HARNESS", "exec", "T9", status="failed",
             failure_class="harness_error")
        conn.commit()

        facts = scope.episode_facts(conn, "T9", "exec")
        assert facts["status"] == scope.INSUFFICIENT_EVIDENCE
        assert facts["insufficient_reasons"] == ["all_failures_unattributable"]
        assert facts["failures"]["role"] == 0
        assert facts["failures"]["infrastructure"] == 1
        assert facts["failures"]["harness"] == 1
        assert facts["failures"]["unknown"] == 1
        assert facts["failures"]["excluded"] == 3
        assert facts["failures"]["denominator"] == 0
    finally:
        conn.close()


def test_infrastructure_failures_are_excluded_from_the_role_denominator(tmp_path):
    conn = _connect(tmp_path)
    try:
        _task(conn, "T10")
        _workflow(conn, "W10", "T10", status="done")
        _step(conn, "W10", "OK", "exec", status="approved",
              started_at="2026-12-12T00:00:01+00:00")
        # ADR-0007: restart wins over the raw agent exit class.
        _step(conn, "W10", "F", "exec", status="failed", run_id="RF",
              failure_reason="agent_exit_143",
              started_at="2026-12-12T00:00:02+00:00")
        _run(conn, "RF", "exec", "T10", status="suspended",
             failure_class="agent_exit_143", suspend_kind="system_restart")
        conn.commit()

        facts = scope.episode_facts(conn, "T10", "exec")
        assert facts["status"] == scope.STATUS_OK
        assert facts["failures"]["role"] == 0
        assert facts["failures"]["infrastructure"] == 1
        assert facts["failures"]["excluded"] == 1
        assert facts["failures"]["denominator"] == 1
        assert facts["failures"]["role_failure_rate"] == 0.0
        assert facts["steps"][1]["failure"]["counts_toward_role"] is False
    finally:
        conn.close()


def test_step_facts_include_reviews_and_engine_checks(tmp_path):
    conn = _connect(tmp_path)
    try:
        _task(conn, "T11")
        _workflow(conn, "W11", "T11", status="done")
        _step(conn, "W11", "S", "exec", status="approved", run_id="R11")
        for did, decision in (("DEC1", "approve"), ("DEC2", "reject")):
            conn.execute(
                "INSERT INTO decisions (id, packet_id, task_id, workflow_id, "
                "step_id, authority, decider_type, decider, decision, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (did, "PKT", "T11", "W11", "S", "human", "human", "human",
                 decision, "2026-12-12T00:00:02+00:00"))
        for rid, classification in (("CHK1", "valid_red"),
                                    ("CHK2", "harness_error")):
            conn.execute(
                "INSERT INTO check_ledger (record_type, task_id, workflow_id, "
                "step_id, scope_step_id, check_id, classification, created_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                ("run", "T11", "W11", "S", "S", "c1", classification,
                 "2026-12-12T00:00:02+00:00"))
        conn.execute(
            "INSERT INTO check_ledger (record_type, task_id, workflow_id, "
            "step_id, scope_step_id, check_id, verdict_status, decision_id, "
            "created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ("verdict", "T11", "W11", "S", "S", "c1", "met", "DEC1",
             "2026-12-12T00:00:03+00:00"))
        conn.commit()

        facts = scope.episode_facts(conn, "T11", "exec")
        step = facts["steps"][0]
        assert step["reviews"]["total"] == 2
        assert step["reviews"]["approved"] == 1
        assert step["reviews"]["rejected"] == 1
        assert [r["decision"] for r in step["reviews"]["records"]] == [
            "approve", "reject"]
        assert step["checks"]["runs"] == 2
        assert step["checks"]["valid_red"] == 1
        assert step["checks"]["harness_error"] == 1
        assert step["checks"]["verdicts"] == 1
        assert step["checks"]["verdicts_by_status"] == {"met": 1}
        assert facts["reviews"] == {
            "total": 2, "approved": 1, "rejected": 1, "other": 0}
    finally:
        conn.close()


def _loop_slice(conn, sid, *, run_id=None, status="approved"):
    conn.execute(
        "INSERT INTO workflow_slices (workflow_id,slice_id,step_id,logical_step_id,"
        "slice_kind,title,role_slug,status,run_id,created_at,updated_at) "
        "VALUES ('W',?,?, 'verify','loop_slice',?, 'current',?,?,'t','t')",
        (sid, sid, sid, status, run_id))


def test_loop_slice_only_and_shadowed_rows_belong_to_current_owner(tmp_path):
    conn = _connect(tmp_path)
    try:
        _task(conn)
        _workflow(conn, "W", "T1")
        _step(conn, "W", "loop.a", "obsolete")
        _step(conn, "W", "legacy", "current")
        _loop_slice(conn, "loop.a")
        _loop_slice(conn, "loop.b")
        conn.commit()
        before = conn.total_changes
        facts = scope.episode_facts(conn, "T1", "current")
        assert [s["step_id"] for s in facts["steps"]] == ["legacy", "loop.a", "loop.b"]
        assert not scope.role_scope(conn, "T1", "obsolete")["owned_steps"]
        assert conn.total_changes == before
    finally:
        conn.close()


def test_terminal_evaluation_discovers_slice_only_owner_and_skips_stale_owner(
        tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_EVALUATION_ENABLED", True)
    conn = _connect(tmp_path)
    try:
        _task(conn)
        conn.execute("UPDATE tasks SET assignee='observer' WHERE id='T1'")
        _workflow(conn, "W", "T1")
        _step(conn, "W", "loop.a", "obsolete")
        _loop_slice(conn, "loop.a")
        _loop_slice(conn, "loop.b")
        conn.commit()
        rows = role_evaluation.evaluate_task(
            conn, "T1", completion_key="done:1", terminal_status="done")
        assert [(r["role_slug"], r["status"]) for r in rows] == [
            ("current", "scored"), ("observer", "insufficient_evidence")]
        assert rows[0]["evidence"]["owned_steps"] == ["loop.a", "loop.b"]
    finally:
        conn.close()


def test_cost_counts_each_approved_run_once_across_canonical_and_legacy_steps(
        tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_EVALUATION_ENABLED", True)
    conn = _connect(tmp_path)
    try:
        _task(conn)
        _workflow(conn, "W", "T1")
        _task(conn, "T2")
        _workflow(conn, "W2", "T2")
        _step(conn, "W2", "loop.a", "current", run_id="legacy")
        _step(conn, "W", "loop.a", "current", run_id="stale")
        _loop_slice(conn, "loop.a", run_id="stale", status="rejected")
        _loop_slice(conn, "loop.b", run_id="shared")
        _loop_slice(conn, "loop.c", run_id="shared")
        for rid, tid, tokens in (("legacy", "T2", 20), ("stale", "T1", 1000),
                                 ("shared", "T1", 30)):
            _run(conn, rid, "current", tid)
            _tokens(conn, rid, "current", tid, tokens)
        _tokens(conn, "shared", "current", "T1", 10)
        conn.commit()
        row, = role_evaluation.evaluate_task(
            conn, "T1", completion_key="done:1", terminal_status="done")
        cost = next(d["evidence"] for d in row["breakdown"]["dimensions"]
                    if d["dimension"] == "cost")
        assert cost["samples"] == 2
        assert cost["p50"] == 30
    finally:
        conn.close()


def test_loop_header_connects_downstream_rework_without_becoming_a_scored_step(tmp_path):
    conn = _connect(tmp_path)
    try:
        _task(conn, planner="planner")
        _workflow(conn, "W", "T1", definition={"steps": [{"id": "review"}]})
        _step(conn, "W", "review", "lead", kind="decision")
        _step(conn, "W", "L", "lead")
        _step(conn, "W", "summary", "writer", rework=1)
        conn.execute("UPDATE workflow_steps SET slice_kind='loop_header', "
                     "depends_on_json=? WHERE step_id='L'", (_json(["review"]),))
        conn.execute("UPDATE workflow_steps SET depends_on_json=? WHERE step_id='summary'",
                     (_json(["L"]),))
        conn.commit()
        facts = scope.episode_facts(conn, "T1", "lead")
        assert facts["owned_steps"] == ["review"]
        assert facts["policy_kind"] == scope.POLICY_EXECUTOR
        assert [(s["step_id"], s["rework_count"]) for s in facts["downstream_steps"]] == [
            ("summary", 1)]
        planned = scope.role_scope(conn, "T1", "planner")["planner_evidence"]
        assert [s["step_id"] for s in planned["workflow_steps"]] == ["review", "summary"]
    finally:
        conn.close()
