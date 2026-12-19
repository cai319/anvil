"""#506: automatic escalation ladder, capped backoff and remediation read model."""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import evidence_remediation as remed
from anvil.services import human_todos
from anvil.services import roles as roles_service
from anvil.services import workflow as wf_service
from anvil.services import workflow_state
from anvil.util import now_iso, now_utc, parse_utc

from tests.conftest import seed_task_row as _task


def _chain_workflow() -> dict:
    """P (earlier producer) -> A (direct audit source) -> V (verify).

    A structured verification contract references only A so L1 targets A and
    escalation can widen to A's dependency closure / earlier producer P.
    """
    req = {
        "id": "E1", "kind": "file",
        "description": "审计证据：文件:行号与复现输出",
        "acceptance_refs": ["审计完成"],
        "deliverables": ["reports/a.md"],
    }
    policy = {
        "required": True, "allowed_kinds": ["artifact", "manifest"],
        "preferred_kind": "artifact", "source": "deliverables",
    }
    return {
        "weight": "standard",
        "steps": [
            {"id": "P", "title": "更早生产者", "role": "dev",
             "depends_on": [], "acceptance": ["前置完成"],
             "evidence_contract": {
                 "contract_version": 1,
                 "requirements": [{**req, "acceptance_refs": ["前置完成"]}],
                 "candidate_policy": policy}},
            {"id": "A", "title": "审计", "role": "dev",
             "depends_on": ["P"], "acceptance": ["审计完成"],
             "evidence_contract": {
                 "contract_version": 1, "requirements": [req],
                 "candidate_policy": policy}},
            {"id": "V", "title": "独立验证", "role": "qa",
             "depends_on": ["A"], "acceptance": ["验证完成"],
             "verification_contract": {
                 "required_evidence_refs": [
                     {"step_id": "A", "requirement_id": "E1"}],
                 "acceptance_refs": ["验证完成"],
                 "method": "独立复现并打开交付件核对文件:行号"}},
        ],
    }


def _two_upstream() -> dict:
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
    data = tmp_path / "runtime-escalation-data"
    monkeypatch.setattr(config, "TASK_WORKSPACES_DIR", data / "task-workspaces")
    monkeypatch.setattr(config, "ROLE_SNAPSHOT_PINNING_ENABLED", False)
    c = connect(str(tmp_path / "runtime-escalation.db"))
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


def _slices(conn, wid: str) -> dict[str, dict]:
    return {str(r["slice_id"]): dict(r) for r in conn.execute(
        "SELECT * FROM workflow_slices WHERE workflow_id=?", (wid,)).fetchall()}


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


class _Starter:
    def __init__(self, conn, wid: str):
        self.conn = conn
        self.wid = wid
        self.calls: list[dict] = []

    def __call__(self, role, task_id, prompt, step, commit=True):
        sid = str(step.get("slice_id") or step.get("step_id"))
        run_id = f"esc-run-{sid}-{len(self.calls) + 1}"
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


def _finish_attempt_failed(conn, wid: str, sid: str, *, status="failed") -> None:
    row = _slices(conn, wid)[sid]
    if row.get("run_id"):
        conn.execute("UPDATE runs SET status='failed' WHERE id=?",
                     (row["run_id"],))
    workflow_state.transition_step(
        conn, wid, sid, status, from_statuses=("running",),
        fields={"ended_at": now_iso(), "failure_reason": "agent_error"},
        now=now_iso())
    conn.commit()


def _future(seconds: float = 120.0) -> str:
    return (now_utc() + timedelta(seconds=seconds)).isoformat()


# ---- config ---------------------------------------------------------------


def test_backoff_config_defaults_are_registered():
    assert config.EVIDENCE_REMEDIATION_BACKOFF_SECONDS > 0
    assert config.EVIDENCE_REMEDIATION_BACKOFF_FACTOR >= 1
    assert config.EVIDENCE_REMEDIATION_MAX_BACKOFF_SECONDS >= (
        config.EVIDENCE_REMEDIATION_BACKOFF_SECONDS)


# ---- escalation -----------------------------------------------------------


def test_budget_exhaustion_escalates_to_upstream_closure_with_cold_handoff(conn):
    wf = wf_service.create_workflow(
        conn, "T1", _chain_workflow(), enforce_evidence_contracts=False)
    _approve(conn, wf["id"], "P", summary="前置摘要")
    _approve(conn, wf["id"], "A", summary="审计原摘要")
    definition_before = conn.execute(
        "SELECT definition_json, definition_hash, status FROM workflows "
        "WHERE id=?", (wf["id"],)).fetchone()
    starter = _starter(conn, wf["id"])

    first = remed.scan_workflows(conn, starter=starter)

    assert first["started"]
    assert [call["slice_id"] for call in starter.calls] == ["A"]
    _finish_attempt_failed(conn, wf["id"], "A")

    second = remed.scan_workflows(conn, starter=starter)

    assert second["started"]
    escalated_ids = {call["slice_id"] for call in starter.calls[1:]}
    assert escalated_ids <= {"A", "P"} and escalated_ids
    assert all(call["run_id"].split("-")[2] in ("A", "P")
               for call in starter.calls[1:])
    runs = _runs(conn)
    assert {r["requested_session_mode"] for r in runs} == {
        "fresh_with_handoff"}
    assert {r["origin"] for r in runs} == {remed.RUN_ORIGIN}
    state = remed.active_for_workflow(conn, wf["id"])[0]
    assert state["strategy"] == remed.STRATEGY_EXPANDED
    assert int(state["strategy_level"]) == 2
    assert set(state["target_slice_ids"]) == {"A", "P"}
    assert int(state["round"]) >= 2
    slices = _slices(conn, wf["id"])
    for sid in ("A", "P"):
        handoff = slices[sid]["feedback"] or ""
        assert "evidence_remediation" in handoff
        assert "冷会话" in handoff or "fresh_with_handoff" in handoff
        assert "升级" in handoff or "扩大" in handoff
        assert "E1" in handoff
        assert slices[sid]["last_cause"] == "evidence_remediation"
        assert int(slices[sid]["rework_round"]) == 0
        assert int(slices[sid]["ever_done"]) == 1
    assert slices["V"]["status"] == "pending"
    # Approved definition untouched, no fake evidence, zero HumanTodos.
    definition_after = conn.execute(
        "SELECT definition_json, definition_hash, status FROM workflows "
        "WHERE id=?", (wf["id"],)).fetchone()
    assert dict(definition_after) == dict(definition_before)
    assert conn.execute(
        "SELECT COUNT(*) FROM agent_evidence WHERE workflow_id=?",
        (wf["id"],)).fetchone()[0] == 0
    assert human_todos.list_todos(conn) == []
    # Events include round_exhausted + escalated + attempt (expanded).
    exhausted = _events(conn, remed.EVENT_ROUND_EXHAUSTED)
    escalated = _events(conn, remed.EVENT_ESCALATED)
    assert exhausted and escalated
    payload = escalated[-1]["payload"]
    assert payload["strategy"] == remed.STRATEGY_EXPANDED
    assert int(payload["strategy_level"]) == 2
    assert set(payload["target_slice_ids"]) == {"A", "P"}
    assert payload["fallback_origin"] in ("legacy", "partial_gap")
    assert payload["round"] >= 1
    attempt = _events(conn, remed.EVENT_ATTEMPT)[-1]["payload"]
    assert attempt["strategy"] == remed.STRATEGY_EXPANDED
    assert attempt["target_slice_ids"]


# ---- persisted capped backoff ---------------------------------------------


def test_backoff_schedules_capped_persistent_retries_idempotently(conn, monkeypatch):
    monkeypatch.setattr(config, "EVIDENCE_REMEDIATION_BACKOFF_SECONDS", 10.0)
    monkeypatch.setattr(config, "EVIDENCE_REMEDIATION_BACKOFF_FACTOR", 2.0)
    monkeypatch.setattr(config, "EVIDENCE_REMEDIATION_MAX_BACKOFF_SECONDS", 15.0)
    wf = wf_service.create_workflow(
        conn, "T1", _two_upstream(), enforce_evidence_contracts=False)
    _approve(conn, wf["id"], "A", summary="done-a")
    _approve(conn, wf["id"], "B", summary="done-b")
    starter = _starter(conn, wf["id"])

    first = remed.scan_workflows(conn, starter=starter)
    assert first["started"]
    assert len(_runs(conn)) == 2
    _finish_attempt_failed(conn, wf["id"], "A")
    _finish_attempt_failed(conn, wf["id"], "B")

    exhausted = remed.scan_workflows(conn, starter=starter)

    assert exhausted["budget_exhausted"]
    assert exhausted["escalated"]
    assert exhausted["scheduled"]
    assert len(_runs(conn)) == 2  # scheduled, not started immediately
    state = remed.active_for_workflow(conn, wf["id"])[0]
    assert state["next_at"]
    assert state["strategy"] == remed.STRATEGY_EXPANDED
    assert int(state["backoff_attempts"]) >= 1
    next_at = state["next_at"]
    delay1 = (parse_utc(next_at) - parse_utc(state["updated_at"])).total_seconds()
    assert 9.0 <= delay1 <= 11.0
    scheduled_events = _events(conn, remed.EVENT_SCHEDULED)
    assert scheduled_events
    payload = scheduled_events[-1]["payload"]
    assert payload["next_at"] == next_at
    assert payload["strategy"] == remed.STRATEGY_EXPANDED
    assert int(payload["strategy_level"]) == 2
    assert set(payload["target_slice_ids"]) == {"A", "B"}
    assert payload["fallback_origin"] == "legacy"
    assert human_todos.list_todos(conn) == []
    slices = _slices(conn, wf["id"])
    for sid in ("A", "B", "V"):
        assert slices[sid]["status"] == "pending"

    # Immediate rescans (same process and restart) are idempotent no-ops: no
    # tight loop and no duplicate events/runs.
    events_before = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    again = remed.scan_workflows(conn, starter=starter)
    assert again["started"] == []
    assert again["scheduled"]
    other = connect(conn.execute("PRAGMA database_list").fetchone()[2])
    try:
        restart = remed.scan_workflows(other, starter=starter)
        assert restart["started"] == []
        assert other.execute("SELECT COUNT(*) FROM events").fetchone()[0] == (
            events_before)
        assert len(_runs(other)) == 2
    finally:
        other.close()

    # Advance past next_at -> the escalated cold-session round runs.
    due = (parse_utc(next_at) + timedelta(seconds=1)).isoformat()
    due_scan = remed.scan_workflows(conn, starter=starter, now=due)
    assert due_scan["started"]
    assert len(_runs(conn)) == 4
    state = remed.active_for_workflow(conn, wf["id"])[0]
    assert state["strategy"] == remed.STRATEGY_EXPANDED
    assert state["next_at"] is None
    assert state["status"] == remed.STATUS_ATTEMPT_STARTED
    slices = _slices(conn, wf["id"])
    for sid in ("A", "B"):
        assert slices[sid]["status"] == "running"
        assert "冷会话" in (slices[sid]["feedback"] or "")

    # L2 failure escalates to L3 backoff with a larger (capped) delay.
    _finish_attempt_failed(conn, wf["id"], "A")
    _finish_attempt_failed(conn, wf["id"], "B")
    scan_at = (parse_utc(due) + timedelta(seconds=1)).isoformat()
    l3 = remed.scan_workflows(conn, starter=starter, now=scan_at)
    assert l3["budget_exhausted"]
    state = remed.active_for_workflow(conn, wf["id"])[0]
    assert state["strategy"] == remed.STRATEGY_BACKOFF
    assert int(state["strategy_level"]) == 3
    delay2 = (parse_utc(state["next_at"]) - parse_utc(scan_at)).total_seconds()
    assert 14.0 <= delay2 <= 15.0  # 10 * 2 capped at 15
    assert len(_runs(conn)) == 4

    # L3 retry is continuous while running, but capped, and never terminal.
    due3 = (parse_utc(state["next_at"]) + timedelta(seconds=1)).isoformat()
    remed.scan_workflows(conn, starter=starter, now=due3)
    assert len(_runs(conn)) == 6
    _finish_attempt_failed(conn, wf["id"], "A")
    _finish_attempt_failed(conn, wf["id"], "B")
    scan_at3 = (parse_utc(due3) + timedelta(seconds=1)).isoformat()
    l3_again = remed.scan_workflows(conn, starter=starter, now=scan_at3)
    assert l3_again["budget_exhausted"]
    state = remed.active_for_workflow(conn, wf["id"])[0]
    assert state["strategy"] == remed.STRATEGY_BACKOFF
    delay3 = (parse_utc(state["next_at"]) - parse_utc(scan_at3)).total_seconds()
    assert 14.0 <= delay3 <= 15.0
    assert human_todos.list_todos(conn) == []


def test_terminated_workflow_or_task_stops_scheduled_retries(conn, monkeypatch):
    monkeypatch.setattr(config, "EVIDENCE_REMEDIATION_BACKOFF_SECONDS", 10.0)
    monkeypatch.setattr(config, "EVIDENCE_REMEDIATION_MAX_BACKOFF_SECONDS", 30.0)
    wf = wf_service.create_workflow(
        conn, "T1", _two_upstream(), enforce_evidence_contracts=False)
    _approve(conn, wf["id"], "A", summary="done-a")
    _approve(conn, wf["id"], "B", summary="done-b")
    starter = _starter(conn, wf["id"])
    remed.scan_workflows(conn, starter=starter)
    _finish_attempt_failed(conn, wf["id"], "A")
    _finish_attempt_failed(conn, wf["id"], "B")
    remed.scan_workflows(conn, starter=starter)
    state = remed.active_for_workflow(conn, wf["id"])[0]
    next_at = state["next_at"]
    assert next_at
    runs_before = len(_runs(conn))
    events_before = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    future = (parse_utc(next_at) + timedelta(seconds=60)).isoformat()

    # Terminated workflow stops all automatic retries.
    conn.execute("UPDATE workflows SET status='terminated' WHERE id=?",
                 (wf["id"],))
    conn.commit()
    report = remed.scan_workflows(conn, starter=starter, now=future)
    assert report["started"] == []
    assert len(_runs(conn)) == runs_before
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == (
        events_before)
    assert human_todos.list_todos(conn) == []

    # Running workflow but terminated task similarly stops.
    conn.execute("UPDATE workflows SET status='running' WHERE id=?",
                 (wf["id"],))
    conn.execute("UPDATE tasks SET status='done' WHERE id='T1'")
    conn.commit()
    report2 = remed.scan_workflows(conn, starter=starter, now=future)
    assert report2["started"] == []
    assert len(_runs(conn)) == runs_before
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == (
        events_before)


# ---- success reset / disabled switch --------------------------------------


def test_success_clears_counters_backoff_and_completes_history(conn):
    wf = wf_service.create_workflow(
        conn, "T1", _two_upstream(), enforce_evidence_contracts=False)
    _approve(conn, wf["id"], "A", summary="done-a")
    _approve(conn, wf["id"], "B", summary="done-b")
    starter = _starter(conn, wf["id"])
    remed.scan_workflows(conn, starter=starter)
    _finish_attempt_failed(conn, wf["id"], "A")
    _finish_attempt_failed(conn, wf["id"], "B")
    remed.scan_workflows(conn, starter=starter)
    state = remed.active_for_workflow(conn, wf["id"])[0]
    assert state["next_at"] and int(state["backoff_attempts"]) >= 1

    now = now_iso()
    workflow_state.transition_step(
        conn, wf["id"], "V", "approved", from_statuses=("pending",),
        fields={"ended_at": now, "summary": "验证通过"}, now=now)
    conn.commit()
    completed = remed.on_step_approved(conn, wf["id"], "V", now=now)
    conn.commit()

    assert completed and completed[0]["status"] == remed.STATUS_COMPLETED
    state = remed.active_for_workflow(conn, wf["id"])[0]
    assert state["status"] == remed.STATUS_COMPLETED
    assert int(state["attempt_count"]) == 0
    assert int(state["backoff_attempts"]) == 0
    assert state["next_at"] is None
    assert state["lease_id"] is None
    events = _events(conn, remed.EVENT_COMPLETED)
    assert events
    payload = events[-1]["payload"]
    assert payload["next_at"] is None
    assert payload["strategy"] == remed.STRATEGY_EXPANDED
    assert payload["round"] >= 1
    assert payload["backoff_cleared"] is True
    assert payload["counters_cleared"] is True
    assert human_todos.list_todos(conn) == []

    from anvil.services import slices as slices_service
    body = slices_service.read_model(conn, wf["id"])
    by_id = {s["slice_id"]: s for s in body["slices"]}
    for sid in ("A", "B", "V"):
        assert by_id[sid]["evidence_remediation_in_progress"] is False
        assert by_id[sid]["evidence_remediation_next_at"] is None
        assert by_id[sid]["evidence_remediation_count"] >= 1
        assert by_id[sid]["evidence_remediation_strategy"] == (
            remed.STRATEGY_EXPANDED)


def test_disabled_switch_makes_zero_changes_and_history_stays_readable(
        conn, monkeypatch):
    from anvil.services import slices as slices_service
    from anvil.services import tasks as tasks_service
    monkeypatch.setattr(config, "EVIDENCE_REMEDIATION_ENABLED", False)
    wf = wf_service.create_workflow(
        conn, "T1", _two_upstream(), enforce_evidence_contracts=False)
    _approve(conn, wf["id"], "A", summary="done-a")
    _approve(conn, wf["id"], "B", summary="done-b")
    before = _slices(conn, wf["id"])
    runs_before = len(_runs(conn))
    events_before = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    starter = _starter(conn, wf["id"])

    report = remed.scan_workflows(conn, starter=starter)

    assert report["enabled"] is False
    assert report["started"] == []
    assert starter.calls == []
    assert len(_runs(conn)) == runs_before
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == (
        events_before)
    assert _slices(conn, wf["id"]) == before
    body = slices_service.read_model(conn, wf["id"])
    for item in body["slices"]:
        assert item["evidence_remediation_count"] == 0
        assert item["evidence_remediation_in_progress"] is False
        assert item["evidence_remediation_round"] == 0
        assert item["evidence_remediation_strategy"] is None
        assert item["evidence_remediation_next_at"] is None
        assert item["context_remediation_count"] == 0
    task = tasks_service.get(conn, "T1")
    assert task["evidence_remediation_count"] == 0
    assert task["evidence_remediation_in_progress"] is False

    # A scheduled remediation already persisted stays untouched/readable when
    # the switch is turned off; advancing time changes nothing.
    monkeypatch.setattr(config, "EVIDENCE_REMEDIATION_ENABLED", True)
    remed.scan_workflows(conn, starter=starter)
    _finish_attempt_failed(conn, wf["id"], "A")
    _finish_attempt_failed(conn, wf["id"], "B")
    remed.scan_workflows(conn, starter=starter)
    state_before = remed.active_for_workflow(conn, wf["id"])[0]
    assert state_before["next_at"]
    runs_scheduled = len(_runs(conn))
    events_scheduled = conn.execute(
        "SELECT COUNT(*) FROM events").fetchone()[0]
    monkeypatch.setattr(config, "EVIDENCE_REMEDIATION_ENABLED", False)
    future = (parse_utc(state_before["next_at"])
              + timedelta(seconds=120)).isoformat()

    report2 = remed.scan_workflows(conn, starter=starter, now=future)

    assert report2["enabled"] is False
    assert report2["started"] == []
    assert len(_runs(conn)) == runs_scheduled
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == (
        events_scheduled)
    state_after = remed.active_for_workflow(conn, wf["id"])[0]
    assert state_after["next_at"] == state_before["next_at"]
    body = slices_service.read_model(conn, wf["id"])
    by_id = {s["slice_id"]: s for s in body["slices"]}
    assert by_id["V"]["evidence_remediation_count"] >= 1
    assert by_id["V"]["evidence_remediation_strategy"] == (
        remed.STRATEGY_EXPANDED)
    assert by_id["V"]["evidence_remediation_round"] >= 1
    assert by_id["V"]["evidence_remediation_next_at"] == state_before["next_at"]
    assert by_id["V"]["evidence_remediation_in_progress"] is False
    assert human_todos.list_todos(conn) == []


# ---- read model + schema + metrics ----------------------------------------


def test_read_model_exposes_slice_cycle_task_fields_and_schema(conn, app=None):
    from anvil import schemas
    from anvil.services import execution_read_model
    from anvil.services import slices as slices_service
    from anvil.services import tasks as tasks_service
    wf = wf_service.create_workflow(
        conn, "T1", _two_upstream(), enforce_evidence_contracts=False)
    _approve(conn, wf["id"], "A", summary="done-a")
    _approve(conn, wf["id"], "B", summary="done-b")
    remed.scan_workflows(conn, starter=_starter(conn, wf["id"]))

    body = slices_service.read_model(conn, wf["id"])
    by_id = {s["slice_id"]: s for s in body["slices"]}
    for sid in ("A", "B", "V"):
        item = by_id[sid]
        assert item["evidence_remediation_in_progress"] is True
        assert item["evidence_remediation_count"] == 1
        assert item["evidence_remediation_round"] == 1
        assert item["evidence_remediation_strategy"] == (
            remed.STRATEGY)
        assert item["evidence_remediation_next_at"] is None
        assert set(item["evidence_remediation_target_slice_ids"]) == {"A", "B"}
        assert item["context_remediation_in_progress"] is False
        assert item["context_remediation_count"] == 0
        assert item["context_remediation_strategy"] is None
        assert item["context_remediation_next_at"] is None
    cycles = {c["cycle_key"]: c for c in body["cycles"]}
    for key in ("A", "B", "V"):
        cycle = cycles[key]
        assert cycle["evidence_remediation_in_progress"] is True
        assert cycle["evidence_remediation_count"] == 1
        assert cycle["evidence_remediation_round"] == 1
        assert cycle["evidence_remediation_strategy"] == remed.STRATEGY
        assert set(cycle["evidence_remediation_target_slice_ids"]) == {"A", "B"}
        assert cycle["context_remediation_count"] == 0
    execution = execution_read_model.list_slices(conn, wf["id"])
    assert execution["slices"][0]["evidence_remediation_count"] == 1
    assert execution["evidence_remediation_in_progress"] is True
    task = tasks_service.get(conn, "T1")
    assert task["evidence_remediation_in_progress"] is True
    assert task["evidence_remediation_count"] == 1
    assert task["evidence_remediation_strategy"] == remed.STRATEGY
    assert task["evidence_remediation_next_at"] is None
    assert set(task["evidence_remediation_target_slice_ids"]) == {"A", "B"}
    assert task["context_remediation_count"] == 0
    listed = next(t for t in tasks_service.list_all(conn) if t["id"] == "T1")
    assert listed["evidence_remediation_in_progress"] is True

    required = {
        "evidence_remediation_count", "evidence_remediation_in_progress",
        "evidence_remediation_round", "evidence_remediation_strategy",
        "evidence_remediation_next_at", "context_remediation_count",
        "context_remediation_in_progress", "context_remediation_round",
        "context_remediation_strategy", "context_remediation_next_at",
    }
    for model in (
            schemas.WorkflowSliceOut, schemas.WorkflowCycleOut,
            schemas.WorkflowLoopOut, schemas.WorkflowSlicesOut,
            schemas.WorkflowStepOut, schemas.TaskOut,
            schemas.TaskListItemOut, schemas.WorkflowSummaryOut,
            schemas.WorkflowStepSummaryOut):
        assert required <= set(model.model_fields), model.__name__


def test_loop_and_cycle_read_model_expose_evidence_and_context_fields(
        conn, tmp_path):
    from anvil.services import cycle_split_plan as plan_service
    from anvil.services import execution_read_model
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T-LOOP','loop','todo',?,?)", (now, now))
    conn.commit()
    wf = wf_service.create_workflow(conn, "T-LOOP", {
        "steps": [{"id": "P1", "title": "split", "role": "dev",
                   "kind": "plan_slices"}],
    })
    plan = plan_service.submit_split_plan(conn, wf["id"], "L1", "P1", {
        "cycles": [{
            "cycle_key": "C1", "title": "C1",
            "materials": [{"kind": "note", "ref": "n1"}],
            "slice_order": ["impl", "verify"],
            "entry_logical_step_id": "impl",
            "role_overrides": {"impl": "dev", "verify": "qa"},
            "logical_steps": [
                {"logical_step_id": "impl", "title": "实现"},
                {"logical_step_id": "verify", "title": "验证",
                 "depends_on": ["impl"]},
            ],
        }],
    })
    plan_service.publish_split_plan(conn, plan["plan_id"])
    rows = [dict(r) for r in conn.execute(
        "SELECT slice_id, logical_step_id FROM workflow_slices "
        "WHERE workflow_id=? AND slice_kind='loop_slice'", (wf["id"],))]
    impl = next(r["slice_id"] for r in rows if r["logical_step_id"] == "impl")
    verify = next(r["slice_id"] for r in rows if r["logical_step_id"] == "verify")
    future = _future(60)
    conn.execute(
        "INSERT INTO evidence_remediations ("
        "remediation_id, task_id, workflow_id, slice_id, missing_key, "
        "strategy, strategy_level, status, round, attempt_count, "
        "backoff_attempts, missing_json, source_slice_ids_json, "
        "target_slice_ids_json, closure_slice_ids_json, handoff_json, "
        "previous_candidates_json, attempt_runs_json, fallback_origin, "
        "candidate_changed, lease_id, fence_token, next_at, created_at, "
        "updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("evr-loop", "T-LOOP", wf["id"], verify, "k-loop",
         remed.STRATEGY, 1, "attempt_started", 2, 2, 0, "[]", "[]",
         json.dumps([impl]), "[]", "{}", "{}", "{}", "legacy", 0, None, 0,
         None, now, now))
    conn.execute(
        "INSERT INTO evidence_remediations ("
        "remediation_id, task_id, workflow_id, slice_id, missing_key, "
        "strategy, strategy_level, status, round, attempt_count, "
        "backoff_attempts, missing_json, source_slice_ids_json, "
        "target_slice_ids_json, closure_slice_ids_json, handoff_json, "
        "previous_candidates_json, attempt_runs_json, fallback_origin, "
        "candidate_changed, lease_id, fence_token, next_at, created_at, "
        "updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("evr-ctx", "T-LOOP", wf["id"], verify, "k-ctx",
         "context_remediation", 1, "budget_exhausted", 1, 1, 1, "[]",
         "[]", json.dumps([impl]), "[]", "{}", "{}", "{}",
         "split_plan_error", 0, None, 0, future, now, now))
    conn.commit()

    slices_body = execution_read_model.list_slices(conn, wf["id"])
    by_id = {s["slice_id"]: s for s in slices_body["slices"]}
    for sid in (impl, verify):
        assert by_id[sid]["evidence_remediation_in_progress"] is True
        assert by_id[sid]["evidence_remediation_round"] == 2
        assert by_id[sid]["evidence_remediation_strategy"] == remed.STRATEGY
        assert by_id[sid]["context_remediation_in_progress"] is True
        assert by_id[sid]["context_remediation_next_at"] == future
        assert by_id[sid]["context_remediation_strategy"] == (
            "context_remediation")
    cycles = execution_read_model.list_cycles(conn, wf["id"])
    cycle = cycles["cycles"][0]
    assert cycle["evidence_remediation_in_progress"] is True
    assert cycle["evidence_remediation_round"] == 2
    assert cycle["context_remediation_in_progress"] is True
    assert cycle["context_remediation_next_at"] == future
    loop = cycles["loops"][0]
    assert loop["evidence_remediation_in_progress"] is True
    assert loop["evidence_remediation_count"] >= 2
    assert loop["context_remediation_in_progress"] is True


def test_fallback_metrics_expose_trigger_rate_and_source_distribution(conn):
    from anvil.services import context_fit_metrics
    wf = wf_service.create_workflow(
        conn, "T1", _two_upstream(), enforce_evidence_contracts=False)
    _approve(conn, wf["id"], "A", summary="done-a")
    _approve(conn, wf["id"], "B", summary="done-b")
    remed.scan_workflows(conn, starter=_starter(conn, wf["id"]))

    metrics = remed.fallback_metrics(conn, task_id="T1")
    assert metrics["total"] == 1
    assert metrics["workflows"] == 1
    assert metrics["total_workflows"] == 1
    assert metrics["trigger_rate"] > 0
    assert metrics["by_origin"]["legacy"] == 1
    assert metrics["source_distribution"]["legacy"] == 1
    assert metrics["by_strategy"][remed.STRATEGY] == 1
    summary = context_fit_metrics.summary(conn, task_id="T1")
    assert summary["evidence_remediation"]["total"] == 1
    assert summary["evidence_remediation"]["by_origin"]["legacy"] == 1


# ---- escalation scope regressions (no successful-step rollback) -----------


def test_expansion_does_not_rerun_non_evidence_planning_ancestor(conn):
    """L2 must not pull a plan_slices root (empty contract) into evidence
    remediation: otherwise its downstream closure resets every cycle."""
    definition = {
        "weight": "light",
        "steps": [
            {"id": "P", "title": "项目盘点与切片计划", "role": "dev",
             "kind": "plan_slices", "depends_on": [], "acceptance": ["计划完成"]},
            {"id": "A", "title": "审计", "role": "dev",
             "depends_on": ["P"], "acceptance": ["审计完成"]},
            {"id": "V", "title": "独立验证", "role": "qa",
             "depends_on": ["A"], "acceptance": ["验证完成"]},
        ],
    }
    wf = wf_service.create_workflow(
        conn, "T1", definition, enforce_evidence_contracts=False)
    _approve(conn, wf["id"], "P", summary="计划已完成")
    _approve(conn, wf["id"], "A", summary="审计原摘要")
    starter = _starter(conn, wf["id"])

    first = remed.scan_workflows(conn, starter=starter)
    assert first["started"]
    assert [call["slice_id"] for call in starter.calls] == ["A"]
    _finish_attempt_failed(conn, wf["id"], "A")

    second = remed.scan_workflows(conn, starter=starter)
    assert second["budget_exhausted"]
    assert second["escalated"]
    state = remed.active_for_workflow(conn, wf["id"])[0]
    assert state["strategy"] == remed.STRATEGY_EXPANDED
    assert int(state["strategy_level"]) == 2
    assert set(state["target_slice_ids"]) == {"A"}
    assert list(state.get("expanded_slice_ids") or []) == []
    slices = _slices(conn, wf["id"])
    assert slices["P"]["status"] == "approved"
    assert slices["P"]["last_cause"] != "evidence_remediation"
    assert "evidence_remediation" not in (slices["P"]["feedback"] or "")
    assert slices["A"]["status"] == "pending"
    assert slices["V"]["status"] == "pending"
    assert all(call["slice_id"] != "P" for call in starter.calls)
    assert conn.execute(
        "SELECT COUNT(*) FROM runs WHERE workflow_id=? AND step_id='P'",
        (wf["id"],)).fetchone()[0] == 0


def test_escalation_drops_target_that_already_succeeded(conn):
    """One upstream audit finishing its remediation must not be rerun when a
    sibling target fails and the round escalates."""
    from anvil.db.v18x_evidence import (
        shadow_agent_evidence, shadow_candidate_version,
    )
    wf = wf_service.create_workflow(
        conn, "T1", _two_upstream(), enforce_evidence_contracts=False)
    _approve(conn, wf["id"], "A", summary="done-a")
    _approve(conn, wf["id"], "B", summary="done-b")
    starter = _starter(conn, wf["id"])
    remed.scan_workflows(conn, starter=starter)
    assert {call["slice_id"] for call in starter.calls} == {"A", "B"}

    stamp = now_iso()
    workflow_state.transition_step(
        conn, wf["id"], "A", "approved", from_statuses=("running",),
        fields={"ended_at": stamp, "summary": "A 证据补齐完成"}, now=stamp)
    shadow_agent_evidence(
        conn, task_id="T1", workflow_id=wf["id"], slice_id="A",
        payload=[{"kind": "file", "ref": "reports/audit-a.md",
                  "requirement_id": "E1"}],
        submitted_at=stamp)
    shadow_candidate_version(
        conn, workflow_id=wf["id"], slice_id="A", kind="artifact",
        ref="artifact:" + "a" * 64, digest="a" * 64, created_at=stamp)
    conn.commit()
    _finish_attempt_failed(conn, wf["id"], "B")

    report = remed.scan_workflows(conn, starter=starter)
    assert report["budget_exhausted"]
    assert report["escalated"]
    state = remed.active_for_workflow(conn, wf["id"])[0]
    assert state["strategy"] == remed.STRATEGY_EXPANDED
    assert set(state["target_slice_ids"]) == {"B"}
    slices = _slices(conn, wf["id"])
    assert slices["A"]["status"] == "approved"
    assert slices["B"]["status"] == "pending"
    assert slices["V"]["status"] == "pending"
    assert len([call for call in starter.calls if call["slice_id"] == "A"]) == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM runs WHERE workflow_id=? AND step_id='A'",
        (wf["id"],)).fetchone()[0] == 1
