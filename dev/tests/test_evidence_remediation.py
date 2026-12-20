"""#505: automatic evidence remediation Attempt and success recovery loop."""
from __future__ import annotations

import json

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import evidence_remediation as remed
from anvil.services import human_todos
from anvil.services import roles as roles_service
from anvil.services import workflow as wf_service
from anvil.services import workflow_state
from anvil.util import now_iso

from tests.conftest import seed_task_row as _task


def _legacy_two_upstream() -> dict:
    return {
        "weight": "light",
        "steps": [
            {"id": "A", "title": "审计一", "role": "dev",
             "depends_on": [], "acceptance": ["审计一完成"]},
            {"id": "B", "title": "审计二", "role": "dev",
             "depends_on": [], "acceptance": ["审计二完成"]},
            {"id": "V", "title": "独立验证", "role": "qa",
             "depends_on": ["A", "B"], "acceptance": ["验证完成"]},
        ],
    }


@pytest.fixture
def conn(tmp_path, monkeypatch):
    data = tmp_path / "runtime-remediation-data"
    monkeypatch.setattr(config, "TASK_WORKSPACES_DIR", data / "task-workspaces")
    monkeypatch.setattr(config, "ROLE_SNAPSHOT_PINNING_ENABLED", False)
    c = connect(str(tmp_path / "runtime-remediation.db"))
    _task(c)
    roles_service.create(
        c, slug="dev", display_name="dev",
        definition={"concurrency": {"max_parallel": 4}})
    for slug in ("qa", "lead"):
        roles_service.create(c, slug=slug, display_name=slug, definition={})
    yield c
    c.close()


def _approve(conn, wid: str, slice_id: str, *, summary: str = "") -> None:
    now = now_iso()
    workflow_state.transition_step(
        conn, wid, slice_id, "approved", from_statuses=("pending",),
        fields={"ended_at": now, "summary": summary or f"完成 {slice_id}"},
        now=now)
    conn.commit()


def _seed_shape(conn) -> dict:
    wf = wf_service.create_workflow(
        conn, "T1", _legacy_two_upstream(), enforce_evidence_contracts=False)
    _approve(conn, wf["id"], "A", summary="审计一原摘要")
    _approve(conn, wf["id"], "B", summary="审计二原摘要")
    conn.execute(
        "UPDATE workflow_slices SET deliverables_json=? WHERE workflow_id=? "
        "AND slice_id='A'",
        (json.dumps(["reports/audit-a.md"]), wf["id"]))
    conn.execute(
        "UPDATE workflow_steps SET deliverables_json=? WHERE workflow_id=? "
        "AND step_id='A'",
        (json.dumps(["reports/audit-a.md"]), wf["id"]))
    conn.commit()
    return wf


def _runs(conn) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM runs ORDER BY rowid").fetchall()]


def _events(conn, event_type: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM events WHERE event_type=? ORDER BY id",
        (event_type,)).fetchall()
    out = []
    for row in rows:
        data = dict(row)
        data["payload"] = json.loads(row["payload_json"] or "{}")
        out.append(data)
    return out


def _slices(conn, wid: str) -> dict[str, dict]:
    return {str(r["slice_id"]): dict(r) for r in conn.execute(
        "SELECT * FROM workflow_slices WHERE workflow_id=?", (wid,)).fetchall()}


class _Starter:
    def __init__(self, conn, wid: str):
        self.conn = conn
        self.wid = wid
        self.calls: list[dict] = []

    def __call__(self, role, task_id, prompt, step, commit=True):
        sid = str(step.get("slice_id") or step.get("step_id"))
        run_id = f"rem-run-{sid}-{len(self.calls) + 1}"
        self.calls.append({"role": role, "slice_id": sid,
                           "run_id": run_id, "prompt": prompt})
        self.conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
            "step_id, stage, started_at, origin, requested_session_mode) "
            "VALUES (?,?,?,'created',?,?,?,?,?,?)",
            (run_id, role, task_id, self.wid, sid, "work",
             now_iso(), "remediation", "fresh_with_handoff"))
        return {"id": run_id}


def _starter(conn, wid: str) -> _Starter:
    return _Starter(conn, wid)


# ---- config + disabled switch --------------------------------------------


def test_config_defaults_are_on_and_single_attempt():
    assert config.EVIDENCE_REMEDIATION_ENABLED is True
    assert config.EVIDENCE_REMEDIATION_MAX_ATTEMPTS == 1


def test_disabled_switch_makes_zero_automatic_state_changes(conn, monkeypatch):
    monkeypatch.setattr(config, "EVIDENCE_REMEDIATION_ENABLED", False)
    wf = _seed_shape(conn)
    before = _slices(conn, wf["id"])
    runs_before = len(_runs(conn))
    events_before = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    starter = _starter(conn, wf["id"])

    report = remed.scan_workflows(conn, starter=starter)

    assert report["enabled"] is False
    assert report["started"] == []
    assert starter.calls == []
    assert len(_runs(conn)) == runs_before
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == events_before
    after = _slices(conn, wf["id"])
    for sid in ("A", "B", "V"):
        assert after[sid]["status"] == before[sid]["status"]
        assert after[sid]["last_cause"] == before[sid]["last_cause"]
    assert human_todos.list_todos(conn) == []


# ---- scan trigger, reset, handoff, events --------------------------------


def test_scan_remediates_legacy_missing_upstream_with_fresh_attempt(conn):
    wf = _seed_shape(conn)
    definition_before = conn.execute(
        "SELECT definition_json, definition_hash, status FROM workflows "
        "WHERE id=?", (wf["id"],)).fetchone()
    starter = _starter(conn, wf["id"])

    report = remed.scan_workflows(conn, starter=starter)

    assert "V" in report["started"] or any(
        item.get("slice_id") == "V" for item in report["started"])
    assert [call["slice_id"] for call in starter.calls] == ["A", "B"]
    assert all("evidence_remediation" in call["prompt"]
               for call in starter.calls)
    slices = _slices(conn, wf["id"])
    # Targets reset with a new Attempt (running) + downstream verify pending.
    for sid in ("A", "B"):
        assert slices[sid]["status"] in ("running", "pending")
        assert slices[sid]["last_cause"] == "evidence_remediation"
        assert int(slices[sid]["rework_round"]) == 0
        assert int(slices[sid]["rework_count"]) == 0
        assert slices[sid]["run_id"]
    assert slices["V"]["status"] == "pending"
    assert slices["V"]["last_cause"] == "evidence_remediation"
    assert int(slices["V"]["rework_round"]) == 0
    assert slices["V"]["run_id"] is None
    # ever_done and history preserved.
    assert int(slices["A"]["ever_done"]) == 1
    assert int(slices["B"]["ever_done"]) == 1
    # Structured handoff on targets.
    handoff = slices["A"]["feedback"] or ""
    assert "evidence_remediation" in handoff
    assert "E1" in handoff
    assert "B" in handoff and "V" in handoff
    assert "审计一原摘要" in handoff
    assert "reports/audit-a.md" in handoff
    assert "candidate" in handoff.lower()
    assert "Agent Evidence" in handoff
    assert "不得" in handoff or "禁止" in handoff
    # Approved definition untouched.
    definition_after = conn.execute(
        "SELECT definition_json, definition_hash, status FROM workflows "
        "WHERE id=?", (wf["id"],)).fetchone()
    assert dict(definition_after) == dict(definition_before)
    # No fabricated evidence/candidate, zero HumanTodos.
    assert conn.execute(
        "SELECT COUNT(*) FROM agent_evidence WHERE workflow_id=?",
        (wf["id"],)).fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM candidate_versions WHERE workflow_id=?",
        (wf["id"],)).fetchone()[0] == 0
    assert human_todos.list_todos(conn) == []
    # Events.
    started = _events(conn, "evidence.remediation.started")
    attempt = _events(conn, "evidence.remediation.attempt")
    assert len(started) == 1
    assert len(attempt) >= 1
    assert started[0]["slice_id"] == "V"
    assert started[0]["payload"]["fallback_origin"] == "legacy"
    assert set(started[0]["payload"]["target_slice_ids"]) == {"A", "B"}
    assert started[0]["payload"]["round"] == 1
    assert set(started[0]["payload"]["missing_blocks"]) >= {
        "agent_evidence", "candidate_version"}
    assert started[0]["payload"]["missing_requirement_ids"] == ["E1", "E1"]
    assert started[0]["payload"]["logical_step_id"] == "V"
    assert attempt[0]["payload"]["target_slice_ids"]
    # Fresh attempt runs.
    runs = _runs(conn)
    assert len(runs) == 2
    assert {r["requested_session_mode"] for r in runs} == {"fresh_with_handoff"}
    assert {r["origin"] for r in runs} == {"remediation"}
    rows = dict(conn.execute(
        "SELECT slice_id, run_id FROM workflow_slices WHERE workflow_id=?",
        (wf["id"],)).fetchall())
    # Runs recorded against their target slices.
    assert len(conn.execute(
        "SELECT 1 FROM evidence_remediations WHERE workflow_id=?",
        (wf["id"],)).fetchall()) == 1


def test_scan_is_idempotent_and_restart_safe(conn):
    wf = _seed_shape(conn)
    starter = _starter(conn, wf["id"])

    first = remed.scan_workflows(conn, starter=starter)
    runs_after_first = len(_runs(conn))
    events_after_first = conn.execute(
        "SELECT COUNT(*) FROM events WHERE event_type LIKE "
        "'evidence.remediation.%'").fetchone()[0]
    assert runs_after_first == 2
    assert first["started"]

    # Re-scan in same process and on a fresh connection (restart).
    second = remed.scan_workflows(conn, starter=starter)
    assert second["started"] == []
    assert len(_runs(conn)) == runs_after_first
    assert conn.execute(
        "SELECT COUNT(*) FROM events WHERE event_type LIKE "
        "'evidence.remediation.%'").fetchone()[0] == events_after_first

    other = connect(conn.execute("PRAGMA database_list").fetchone()[2])
    try:
        third = remed.scan_workflows(other)
        assert third["started"] == []
        assert len(_runs(other)) == runs_after_first
        assert other.execute(
            "SELECT COUNT(*) FROM evidence_remediations WHERE workflow_id=?",
            (wf["id"],)).fetchone()[0] == 1
    finally:
        other.close()


# ---- scheduler / fail_step trigger + full end-to-end ----------------------


class _Orch:
    def pump(self, *args, **kwargs):
        return False

    def resume_review(self, *args, **kwargs):
        return False


def _db_path(conn) -> str:
    return str(conn.execute("PRAGMA database_list").fetchone()[2])


def _scheduler_advance(conn) -> None:
    from anvil.scheduler import Scheduler
    Scheduler(_db_path(conn), _Orch())._advance_workflows(conn)


def _workspace_file(conn, rel: str, content: str) -> str:
    from anvil.services import task_workspace
    root = task_workspace.path_for("T1")
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return rel


def slots_handoff(conn, wid: str, sid: str) -> bool:
    row = conn.execute(
        "SELECT feedback, last_cause FROM workflow_slices "
        "WHERE workflow_id=? AND slice_id=?", (wid, sid)).fetchone()
    return bool(row and row["last_cause"] == "evidence_remediation"
                and row["feedback"] and "evidence_remediation" in row["feedback"])


def _approve_with_empty_evidence(conn) -> dict:
    wf = wf_service.create_workflow(
        conn, "T1", _legacy_two_upstream(), enforce_evidence_contracts=False)
    _approve(conn, wf["id"], "A", summary="审计一原摘要")
    _approve(conn, wf["id"], "B", summary="审计二原摘要")
    return wf


def test_scheduler_scan_auto_remediates_preflight_blocked_verify(conn):
    wf = _approve_with_empty_evidence(conn)

    _scheduler_advance(conn)

    slices = _slices(conn, wf["id"])
    # Auto remediation triggered without any manual click and created fresh
    # attempts on the explicit approved upstream Slices.
    assert slices["A"]["last_cause"] == "evidence_remediation"
    assert slices["B"]["last_cause"] == "evidence_remediation"
    assert slices["V"]["status"] == "pending"
    assert conn.execute(
        "SELECT COUNT(*) FROM evidence_remediations WHERE workflow_id=?",
        (wf["id"],)).fetchone()[0] == 1
    assert _events(conn, remed.EVENT_STARTED)
    assert _events(conn, remed.EVENT_ATTEMPT)
    assert human_todos.list_todos(conn) == []


def test_fail_step_context_input_missing_does_not_create_human_todo(conn):
    wf = _approve_with_empty_evidence(conn)
    # Simulate the pre-#504 deterministic verify deadlock: verify running with
    # a failed context_input_missing run.
    run_id = "R-VERIFY-FAIL"
    now = now_iso()
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
        "step_id, stage, started_at, ended_at, failure_class, "
        "failure_message) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, "qa", "T1", "failed", wf["id"], "V", "work",
         now, now, "context_input_missing",
         "context packet for verify_slice is missing required blocks: "
         "agent_evidence, candidate_version"))
    from anvil.services import workflow_state
    workflow_state.transition_step(
        conn, wf["id"], "V", "running", from_statuses=("pending",),
        fields={"run_id": run_id, "started_at": now}, now=now)
    conn.commit()

    _scheduler_advance(conn)

    assert human_todos.list_todos(conn) == []
    slices = _slices(conn, wf["id"])
    assert slices["A"]["last_cause"] == "evidence_remediation"
    assert slices["B"]["last_cause"] == "evidence_remediation"
    assert slices["V"]["status"] == "pending"
    assert slices["V"]["failure_reason"] != "context_input_missing"
    assert _events(conn, remed.EVENT_STARTED)
    assert conn.execute(
        "SELECT COUNT(*) FROM runs WHERE workflow_id=? AND origin=?",
        (wf["id"], remed.RUN_ORIGIN)).fetchone()[0] >= 1


def test_end_to_end_legacy_two_upstream_zero_human_todo(conn):
    wf = _approve_with_empty_evidence(conn)
    now = now_iso()
    run_id = "R-VERIFY-FAIL"
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
        "step_id, stage, started_at, ended_at, failure_class, "
        "failure_message) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, "qa", "T1", "failed", wf["id"], "V", "work",
         now, now, "context_input_missing", "agent_evidence missing"))
    workflow_state.transition_step(
        conn, wf["id"], "V", "running", from_statuses=("pending",),
        fields={"run_id": run_id, "started_at": now}, now=now)
    conn.commit()

    _scheduler_advance(conn)

    slices = _slices(conn, wf["id"])
    assert slices["A"]["run_id"] and slices["B"]["run_id"]
    assert slices["A"]["status"] == "running"
    assert slices["B"]["status"] == "running"
    assert slots_handoff(conn, wf["id"], "A")
    assert slots_handoff(conn, wf["id"], "B")

    # Submit real evidence + derived immutable candidates through the normal
    # submit path.
    _workspace_file(conn, "reports/audit-a.md", "audit-a findings")
    _workspace_file(conn, "reports/audit-b.md", "audit-b findings")
    wf_service.submit_step(
        conn, wf["id"], "A", "dev", "补齐审计一",
        run_id=slices["A"]["run_id"],
        evidence=[{"kind": "file", "ref": "reports/audit-a.md",
                   "requirement_id": "E1"}])
    wf_service.submit_step(
        conn, wf["id"], "B", "dev", "补齐审计二",
        run_id=slices["B"]["run_id"],
        evidence=[{"kind": "file", "ref": "reports/audit-b.md",
                   "requirement_id": "E1"}])
    slices = _slices(conn, wf["id"])
    assert slices["A"]["status"] == "approved"
    assert slices["B"]["status"] == "approved"
    # Real immutable candidates and agent evidence exist; none fabricated.
    assert conn.execute(
        "SELECT COUNT(*) FROM candidate_versions WHERE workflow_id=?",
        (wf["id"],)).fetchone()[0] >= 2
    assert conn.execute(
        "SELECT COUNT(*) FROM agent_evidence WHERE workflow_id=?",
        (wf["id"],)).fetchone()[0] >= 2

    # Verify auto redispatches and passes.
    verify_started = []

    def starter(role, task_id, prompt, step):
        verify_started.append(step.get("slice_id") or step.get("step_id"))
        rid = "run-V-2"
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
            "step_id, stage, started_at) VALUES (?,?,?,?,?,?,?,?)",
            (rid, "qa", "T1", "running", wf["id"], "V", "work", now_iso()))
        return {"id": rid}

    wf_service.advance(conn, wf["id"], starter=starter)
    assert verify_started == ["V"]
    slices = _slices(conn, wf["id"])
    assert slices["V"]["status"] == "running"
    wf_service.submit_step(
        conn, wf["id"], "V", "qa", "验证通过",
        run_id=slices["V"]["run_id"], evidence=[])
    slices = _slices(conn, wf["id"])
    assert slices["V"]["status"] == "approved"
    assert human_todos.list_todos(conn) == []
    completed = _events(conn, remed.EVENT_COMPLETED)
    assert len(completed) == 1
    assert completed[0]["payload"]["candidate_changed"] is True
    assert completed[0]["payload"]["round"] == 1
    assert set(completed[0]["payload"]["target_slice_ids"]) == {"A", "B"}
    # Remediation lease released and state completed.
    state = remed.active_for_workflow(conn, wf["id"])[0]
    assert state["status"] == remed.STATUS_COMPLETED
    assert state["lease_id"] is None
    # Candidate change invalidates downstream acceptance evidence (existing
    # evidence_release rule) is exercised by submitting a new candidate.


# ---- eligibility gates, budget exhaustion, configurable attempts ----------


def test_scan_skips_when_upstream_source_is_not_done_or_has_active_run(conn):
    # A is still pending; B approved. V blocked on both -> no remediation.
    wf = wf_service.create_workflow(
        conn, "T1", _legacy_two_upstream(), enforce_evidence_contracts=False)
    _approve(conn, wf["id"], "B", summary="done")
    before = _slices(conn, wf["id"])
    starter = _starter(conn, wf["id"])

    report = remed.scan_workflows(conn, starter=starter)

    assert report["started"] == []
    assert starter.calls == []
    assert _slices(conn, wf["id"]) == before
    assert not _events(conn, remed.EVENT_STARTED)
    assert human_todos.list_todos(conn) == []

    # Even when both are approved, an active run on the source blocks it.
    _approve(conn, wf["id"], "A", summary="done")
    now = now_iso()
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
        "step_id, stage, started_at) VALUES ('R-A-ACTIVE','dev','T1',"
        "'running',?, 'A','work',?)", (wf["id"], now))
    conn.commit()
    starter2 = _starter(conn, wf["id"])
    report2 = remed.scan_workflows(conn, starter=starter2)
    assert report2["started"] == []
    assert starter2.calls == []
    assert not _events(conn, remed.EVENT_STARTED)


def test_scan_skips_human_gate_and_paused_workflow(conn):
    wf = _approve_with_empty_evidence(conn)
    # Mark consuming verify as a human gate -> never re-run a human gate.
    workflow_state.update_step_fields(
        conn, wf["id"], "V", {"gate": 1}, now=now_iso())
    conn.commit()
    before = _slices(conn, wf["id"])
    report = remed.scan_workflows(conn, starter=_starter(conn, wf["id"]))
    assert report["started"] == []
    assert _slices(conn, wf["id"]) == before
    assert not _events(conn, remed.EVENT_STARTED)

    # Restore gate and simulate a paused workflow.
    workflow_state.update_step_fields(
        conn, wf["id"], "V", {"gate": 0}, now=now_iso())
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
        "suspend_kind, started_at) VALUES ('R-PAUSED','qa','T1','suspended',"
        "?,'workflow_paused',?)", (wf["id"], now_iso()))
    conn.commit()
    before2 = _slices(conn, wf["id"])
    report2 = remed.scan_workflows(conn, starter=_starter(conn, wf["id"]))
    assert report2["started"] == []
    assert _slices(conn, wf["id"]) == before2
    assert not _events(conn, remed.EVENT_STARTED)


def test_is_human_gate_distinguishes_ai_decision_and_human_joint_gate():
    from anvil.services import canonical_steps

    assert canonical_steps.is_human_gate(
        {"kind": "decision", "decision_authority": "ai", "gate": 0}) is False
    assert canonical_steps.is_human_gate(
        {"kind": "decision", "decision_authority": "human", "gate": 0}) is True
    assert canonical_steps.is_human_gate(
        {"kind": "decision", "decision_authority": "joint", "gate": 0}) is True
    assert canonical_steps.is_human_gate(
        {"kind": "task", "decision_authority": "", "gate": 1}) is True
    assert canonical_steps.is_human_gate(
        {"kind": "task", "decision_authority": "", "gate": 0}) is False


def test_scan_resets_ai_decision_closure_without_blocking_on_human_gate(conn):
    definition = _legacy_two_upstream()
    definition["steps"].append({
        "id": "D", "kind": "decision", "title": "AI 决策", "role": "lead",
        "depends_on": ["V"], "acceptance": ["决策完成"],
        "decision_authority": "ai", "on_reject": ["V"],
    })
    wf = wf_service.create_workflow(
        conn, "T1", definition, enforce_evidence_contracts=False)
    _approve(conn, wf["id"], "A", summary="审计一")
    _approve(conn, wf["id"], "B", summary="审计二")
    conn.commit()
    starter = _starter(conn, wf["id"])

    report = remed.scan_workflows(conn, starter=starter)

    assert "V" in report["started"] or any(
        item.get("slice_id") == "V" for item in report["started"])
    assert sorted(call["slice_id"] for call in starter.calls) == ["A", "B"]
    slices = _slices(conn, wf["id"])
    assert slices["D"]["status"] == "pending"
    assert slices["D"]["last_cause"] == "evidence_remediation"


def _finish_attempt_empty(conn, wid: str, sid: str, *, status="failed") -> None:
    row = _slices(conn, wid)[sid]
    if row.get("run_id"):
        conn.execute(
            "UPDATE runs SET status='failed' WHERE id=?", (row["run_id"],))
    workflow_state.transition_step(
        conn, wid, sid, status, from_statuses=("running",),
        fields={"ended_at": now_iso(), "failure_reason": "agent_error"},
        now=now_iso())
    conn.commit()


def test_failed_attempt_exhausts_budget_without_human_todo(conn):
    wf = _approve_with_empty_evidence(conn)
    starter = _starter(conn, wf["id"])
    remed.scan_workflows(conn, starter=starter)
    assert len(_runs(conn)) == 2
    _finish_attempt_empty(conn, wf["id"], "A")
    _finish_attempt_empty(conn, wf["id"], "B")

    report = remed.scan_workflows(conn, starter=starter)

    assert len(_runs(conn)) == 2  # no second attempt under default budget 1
    assert report["budget_exhausted"]
    state = remed.active_for_workflow(conn, wf["id"])[0]
    assert state["status"] == remed.STATUS_BUDGET_EXHAUSTED
    assert state["lease_id"] is None
    assert human_todos.list_todos(conn) == []
    # Deterministic missing Slice is not left failed/running as a manual wait.
    slices = _slices(conn, wf["id"])
    assert slices["V"]["status"] == "pending"
    assert slices["A"]["status"] == "pending"
    assert slices["B"]["status"] == "pending"
    attempt_events = _events(conn, remed.EVENT_ATTEMPT)
    assert attempt_events[-1]["payload"]["outcome"] == "budget_exhausted"
    # Third scan is a stable no-op (no duplicate events/runs).
    before_events = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    remed.scan_workflows(conn, starter=starter)
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == before_events
    assert len(_runs(conn)) == 2
    assert human_todos.list_todos(conn) == []


def test_max_attempts_is_configurable_per_strategy_slice(conn, monkeypatch):
    monkeypatch.setattr(config, "EVIDENCE_REMEDIATION_MAX_ATTEMPTS", 2)
    wf = _approve_with_empty_evidence(conn)
    starter = _starter(conn, wf["id"])
    remed.scan_workflows(conn, starter=starter)
    assert len(_runs(conn)) == 2
    # The first attempts finish approved without satisfying evidence.
    for sid in ("A", "B"):
        row = _slices(conn, wf["id"])[sid]
        conn.execute("UPDATE runs SET status='completed' WHERE id=?",
                     (row["run_id"],))
        workflow_state.transition_step(
            conn, wf["id"], sid, "approved", from_statuses=("running",),
            fields={"ended_at": now_iso()}, now=now_iso())
    conn.commit()

    report = remed.scan_workflows(conn, starter=starter)

    assert report["started"]
    assert len(_runs(conn)) == 4
    assert conn.execute(
        "SELECT COUNT(*) FROM evidence_remediation_attempts WHERE "
        "workflow_id=?", (wf["id"],)).fetchone()[0] == 4
    state = remed.active_for_workflow(conn, wf["id"])[0]
    assert state["round"] == 2
    assert state["attempt_count"] == 2
    assert [_slices(conn, wf["id"])[sid]["status"] for sid in ("A", "B")] == [
        "running", "running"]


def test_remediation_holds_fenced_lease_and_is_single_flight(conn):
    wf = _approve_with_empty_evidence(conn)
    starter = _starter(conn, wf["id"])
    remed.scan_workflows(conn, starter=starter)
    state = remed.active_for_workflow(conn, wf["id"])[0]
    assert state["lease_id"]
    assert int(state["fence_token"]) >= 1
    lease = conn.execute(
        "SELECT * FROM leases WHERE id=?", (state["lease_id"],)).fetchone()
    assert lease is not None
    assert lease["status"] == "active"
    assert lease["resource_key"] == (
        f"evidence_remediation:{wf['id']}:{state['missing_key']}")
    # Second scan is single-flight: no new attempts or runs.
    report = remed.scan_workflows(conn, starter=starter)
    assert report["started"] == []
    assert len(_runs(conn)) == 2


def test_candidate_change_invalidates_downstream_acceptance_evidence(conn):
    from anvil.services import evidence_release as ev
    wf = _approve_with_empty_evidence(conn)
    old = ev.register_candidate(
        conn, wf["id"], kind="git", ref="git:" + "a" * 40)
    acceptance = ev.record_acceptance_evidence(
        conn, wf["id"], slice_id="V", rule_id="验证完成", scope="V",
        result="passed", verified_by="engine", verifier_role="lead",
        candidate_version_id=old["candidate_version_id"])
    conn.commit()
    assert conn.execute(
        "SELECT invalidated_at FROM acceptance_evidence WHERE "
        "evidence_id=?", (acceptance["evidence_id"],)
    ).fetchone()["invalidated_at"] is None

    remed.scan_workflows(conn, starter=_starter(conn, wf["id"]))
    _workspace_file(conn, "reports/audit-a.md", "fresh-a")
    _workspace_file(conn, "reports/audit-b.md", "fresh-b")
    slices = _slices(conn, wf["id"])
    wf_service.submit_step(
        conn, wf["id"], "A", "dev", "new A", run_id=slices["A"]["run_id"],
        evidence=[{"kind": "file", "ref": "reports/audit-a.md",
                   "requirement_id": "E1"}])
    wf_service.submit_step(
        conn, wf["id"], "B", "dev", "new B", run_id=slices["B"]["run_id"],
        evidence=[{"kind": "file", "ref": "reports/audit-b.md",
                   "requirement_id": "E1"}])
    invalidated = conn.execute(
        "SELECT invalidated_at FROM acceptance_evidence WHERE "
        "evidence_id=?", (acceptance["evidence_id"],)
    ).fetchone()["invalidated_at"]
    assert invalidated is not None


def test_attempt_context_delivers_structured_remediation_handoff(conn):
    from anvil.services import context_packet
    wf = _approve_with_empty_evidence(conn)
    remed.scan_workflows(conn, starter=_starter(conn, wf["id"]))
    slices = _slices(conn, wf["id"])
    run_id = slices["A"]["run_id"]
    packet = context_packet.build_context_packet(
        conn, run_id=run_id, requested_session_mode="fresh_with_handoff",
        actual_session_mode="fresh_with_handoff")
    blocks = {b.get("name"): b for b in packet.blocks}
    assert "remediation_handoff" in blocks
    text = packet.render()
    assert "evidence_remediation" in text
    assert "E1" in text
    assert "审计一原摘要" in text
    assert "消费 verify：V" in text
    assert "Agent Evidence" in text
    assert packet.requested_session_mode == "fresh_with_handoff"
    state = remed.active_for_workflow(conn, wf["id"])[0]
    assert state["handoff"]["reconstructed_contract"]
    assert state["handoff"]["required_real_evidence"] is True
    assert state["handoff"]["candidate_policies"]
    assert state["handoff"]["target_slice_ids"] == ["A", "B"]


def test_failed_remediation_attempt_target_creates_no_human_todo(conn):
    wf = _approve_with_empty_evidence(conn)
    remed.scan_workflows(conn, starter=_starter(conn, wf["id"]))
    slices = _slices(conn, wf["id"])
    # Simulate the remediation Attempt run failing with a normal agent error.
    run_id = slices["A"]["run_id"]
    conn.execute(
        "UPDATE runs SET status='failed', ended_at=?, failure_class='agent_error', "
        "failure_message='attempt crashed' WHERE id=?",
        (now_iso(), run_id))
    conn.commit()
    from anvil.services import workflow_execution
    workflow_execution.fail_step(
        conn, wf["id"], "A", "attempt crashed", "agent_error",
        failure_class="agent_error")

    assert human_todos.list_todos(conn) == []
    state = remed.active_for_workflow(conn, wf["id"])[0]
    assert state["status"] == remed.STATUS_BUDGET_EXHAUSTED
    slices = _slices(conn, wf["id"])
    assert slices["A"]["status"] == "pending"
    assert slices["V"]["status"] == "pending"
    last = _events(conn, remed.EVENT_ATTEMPT)[-1]
    assert last["payload"]["outcome"] == "budget_exhausted"


def test_l0_derives_candidate_from_real_deliverable_without_new_attempt(conn):
    from anvil.services import context_preflight
    from anvil.services import task_workspace
    from anvil.db.v18x_evidence import shadow_agent_evidence

    definition = {
        "weight": "standard",
        "steps": [
            {"id": "S1", "title": "实现", "role": "dev",
             "depends_on": [], "acceptance": ["验证通过"],
             "evidence_contract": {
                 "contract_version": 1,
                 "requirements": [{
                     "id": "E1", "kind": "file",
                     "description": "真实实现证据与复现输出",
                     "acceptance_refs": ["验证通过"],
                     "deliverables": ["reports/s1.md"]}],
                 "candidate_policy": {
                     "required": True,
                     "allowed_kinds": ["artifact", "manifest"],
                     "preferred_kind": "artifact",
                     "source": "deliverables"}}},
            {"id": "S2", "title": "独立验证", "role": "qa",
             "depends_on": ["S1"], "acceptance": ["验证通过"],
             "verification_contract": {
                 "required_evidence_refs": [
                     {"step_id": "S1", "requirement_id": "E1"}],
                 "acceptance_refs": ["验证通过"],
                 "method": "独立复现并打开交付件核对"}},
        ],
    }
    wf = wf_service.create_workflow(conn, "T1", definition)
    target = task_workspace.path_for("T1") / "reports" / "s1.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("real deliverable body", encoding="utf-8")
    stamp = now_iso()
    workflow_state.transition_step(
        conn, wf["id"], "S1", "approved", from_statuses=("pending",),
        fields={"ended_at": stamp}, now=stamp)
    shadow_agent_evidence(
        conn, task_id="T1", workflow_id=wf["id"], slice_id="S1",
        payload=[{"kind": "file", "ref": "reports/s1.md",
                  "requirement_id": "E1"}], submitted_at=stamp)
    conn.commit()

    pf = context_preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id="S2", task_id="T1",
        role_slug="qa")
    assert pf["missing_blocks"] == ["candidate_version"]
    actions = {a["action"] for a in pf["repair"]["actions"]}
    assert "derive_candidate_from_evidence" in actions

    starter = _starter(conn, wf["id"])
    result = remed.try_remediate(
        conn, workflow_id=wf["id"], slice_id="S2",
        preflight_result=pf, starter=starter)

    assert result["handled"] is True
    assert result.get("candidate_derived") is True
    assert result["target_slice_ids"] == []
    assert starter.calls == []
    assert _runs(conn) == []
    candidate = conn.execute(
        "SELECT kind, ref FROM candidate_versions WHERE workflow_id=? "
        "AND slice_id='S1'", (wf["id"],)).fetchone()
    assert candidate is not None
    assert candidate["kind"] == "artifact"
    assert candidate["ref"].startswith("artifact:")
    assert conn.execute(
        "SELECT COUNT(*) FROM agent_evidence WHERE workflow_id=? "
        "AND slice_id='S1'", (wf["id"],)).fetchone()[0] == 1


def test_recovery_dispatch_limits_actions_to_attempt_targets(conn):
    tree = _legacy_two_upstream()
    tree["steps"].append(dict(id="C", title="独立", role="lead",
                              depends_on=[], acceptance=["独立完成"]))
    wid = wf_service.create_workflow(
        conn, "T1", tree, enforce_evidence_contracts=False)["id"]
    for sid in ("A", "B"):
        _approve(conn, wid, sid)
    report = remed.scan_workflows(conn)
    assert report["errors"] == []
    assert set(report["started"][0]["target_slice_ids"]) == {"A", "B"}
    assert {r["step_id"] for r in _runs(conn)} == {"A", "B"}
    assert _slices(conn, wid)["C"]["status"] == "pending"
    assert all(r["origin"] == "remediation" for r in _runs(conn))
    started = _starter(conn, wid)
    wf_service.advance(conn, wid, starter=started)
    assert [r["slice_id"] for r in started.calls] == ["C"]


def test_interrupted_attempt_rolls_back_runs_and_budget(conn, monkeypatch):
    from anvil.services import dispatch_plan
    wid = _seed_shape(conn)["id"]
    commit_plan = dispatch_plan.commit_plan

    def interrupt(*args, **kw):
        result = commit_plan(*args, **kw)
        assert set(result["started"]) == {"A", "B"}
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(dispatch_plan, "commit_plan", interrupt)
        with pytest.raises(KeyboardInterrupt):
            remed.scan_workflows(conn)
    assert not _runs(conn)
    assert not remed.active_for_workflow(conn, wid)
    assert not conn.execute("SELECT * FROM evidence_remediation_attempts").fetchall()
    assert not _events(conn, remed.EVENT_ATTEMPT)
    assert _slices(conn, wid)["A"]["status"] == "approved"
    assert remed.scan_workflows(conn)["started"]
    assert not remed.scan_workflows(conn)["started"]
    assert len(_events(conn, remed.EVENT_ATTEMPT)) == 1
    assert {r["id"] for r in _runs(conn)} == {
        r[0] for r in conn.execute("SELECT run_id FROM evidence_remediation_attempts")}
    assert len(_runs(conn)) == 2


@pytest.mark.parametrize("n", [99, 100, 101, 201])
def test_scan_rotates_past_busy_prefix_across_restarts(conn, n, monkeypatch):
    from anvil.services import workflow_common
    stamp = now_iso()
    ids = [f"w{i}" for i in range(n)]
    for wid in ids:
        _task(conn, wid)
        conn.execute(
            "INSERT INTO workflows(id,task_id,definition_json,created_at,updated_at) "
            "VALUES (?,?,'{}',?,?)", (wid, wid, stamp, stamp))
    conn.commit()
    path = conn.execute("PRAGMA database_list").fetchone()[2]
    visited = []
    original = remed._scan_candidates

    def observe(c, wid, tid):
        visited.append(wid)
        return original(c, wid, tid)

    def unnecessary_lock(*args, **kwargs):
        pytest.fail("idle Workflow must not acquire a lifecycle lease")

    monkeypatch.setattr(remed, "_scan_candidates", observe)
    monkeypatch.setattr(workflow_common, "workflow_lifecycle_lock", unnecessary_lock)
    for _ in range((n + 99) // 100):
        c = connect(path)
        try:
            assert not remed.scan_workflows(c)["errors"]
        finally:
            c.close()
    assert visited[:n] == ids


def test_remediation_rejects_non_transactional_starter_before_side_effect(conn):
    wid = _seed_shape(conn)["id"]

    def legacy(role, task_id, prompt, step):
        pytest.fail("legacy starter must not be called")

    report = remed.scan_workflows(conn, starter=legacy)
    assert "commit=False" in report["errors"][0]["error"]
    assert not report["started"]
    assert not _runs(conn)
    assert not remed.active_for_workflow(conn, wid)
    assert _slices(conn, wid)["A"]["status"] == "approved"
