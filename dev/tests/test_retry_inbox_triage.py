"""#509: retry/resume preflight triage and inbox auto-remediation cards."""
from __future__ import annotations

import json

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import evidence_remediation as remed
from anvil.services import human_todos
from anvil.services import roles as roles_service
from anvil.services import step_failure
from anvil.services import workflow as wf_service
from anvil.services import workflow_execution
from anvil.services import workflow_state
from anvil.util import ConflictError, now_iso

from tests.conftest import seed_task_row as _task
from tests.inbox_support import collect_inbox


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
    data = tmp_path / "retry-triage-data"
    monkeypatch.setattr(config, "TASK_WORKSPACES_DIR", data / "task-workspaces")
    monkeypatch.setattr(config, "ROLE_SNAPSHOT_PINNING_ENABLED", False)
    c = connect(str(tmp_path / "retry-triage.db"))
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


def _failed_verify(conn, *, failure_class: str = "context_input_missing",
                   reason: str = "agent_evidence, candidate_version") -> dict:
    wf = wf_service.create_workflow(
        conn, "T1", _legacy_two_upstream(), enforce_evidence_contracts=False)
    _approve(conn, wf["id"], "A", summary="审计一原摘要")
    _approve(conn, wf["id"], "B", summary="审计二原摘要")
    now = now_iso()
    workflow_state.transition_step(
        conn, wf["id"], "V", "running", from_statuses=("pending",),
        fields={"started_at": now}, now=now)
    workflow_state.transition_step(
        conn, wf["id"], "V", "failed", from_statuses=("running",),
        fields={"ended_at": now, "failure_reason": failure_class,
                "summary": reason}, now=now)
    conn.commit()
    return wf


def _slices(conn, wid: str) -> dict[str, dict]:
    return {str(r["slice_id"]): dict(r) for r in conn.execute(
        "SELECT * FROM workflow_slices WHERE workflow_id=?", (wid,)).fetchall()}


def _runs(conn, wid: str) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM runs WHERE workflow_id=? ORDER BY rowid", (wid,)).fetchall()]


def _card(conn, wid: str, step_id: str = "V"):
    return human_todos.get(conn, ("workflow_step", f"{wid}:{step_id}", "escalate"))


def _open_inbox_item(conn, wid: str, step_id: str = "V") -> dict | None:
    item_id = f"step_failure:{wid}:{step_id}"
    return next((item for item in collect_inbox(conn)["items"]
                 if item["id"] == item_id), None)


# ---- retry_step preflight + automatic remediation -------------------------


def test_retry_step_auto_remediates_instead_of_creating_doomed_verify_run(conn):
    wf = _failed_verify(conn)
    wid = wf["id"]

    result = workflow_execution.retry_step(conn, wid, "V")

    assert result["retried"] is False
    auto = result["auto_remediation"]
    assert auto["handled"] is True
    assert set(auto["target_slice_ids"]) == {"A", "B"}
    assert auto["target_slice"] in ("A", "B")
    assert auto["strategy"] == "evidence_remediation"
    assert auto["round"] == 1
    assert "next_at" in auto
    # The consuming verify was not requeued as a doomed human retry run.
    assert [r for r in _runs(conn, wid) if r["step_id"] == "V"] == []
    slices = _slices(conn, wid)
    assert slices["V"]["status"] == "pending"
    assert slices["V"]["run_id"] is None
    assert slices["A"]["last_cause"] == "evidence_remediation"
    assert slices["B"]["last_cause"] == "evidence_remediation"
    # One remediation state row, zero HumanTodos.
    rows = conn.execute(
        "SELECT * FROM evidence_remediations WHERE workflow_id=?",
        (wid,)).fetchall()
    assert len(rows) == 1
    assert rows[0]["status"] == remed.STATUS_ATTEMPT_STARTED
    assert human_todos.list_todos(conn) == []


def test_retry_step_joins_active_remediation_without_duplicating_round(conn):
    wf = _failed_verify(conn)
    wid = wf["id"]
    first = workflow_execution.retry_step(conn, wid, "V")
    assert first["auto_remediation"]["round"] == 1

    second = workflow_execution.retry_step(conn, wid, "V")

    assert second["retried"] is False
    auto = second["auto_remediation"]
    assert auto["status"] == "in_progress"
    assert auto["round"] == 1
    assert set(auto["target_slice_ids"]) == {"A", "B"}
    assert conn.execute(
        "SELECT COUNT(*) FROM evidence_remediations WHERE workflow_id=?",
        (wid,)).fetchone()[0] == 1
    assert [r for r in _runs(conn, wid) if r["step_id"] == "V"] == []
    assert human_todos.list_todos(conn) == []


def test_retry_step_returns_backoff_next_at_when_scheduled(conn, monkeypatch):
    monkeypatch.setattr(config, "EVIDENCE_REMEDIATION_MAX_ATTEMPTS", 0)
    wf = _failed_verify(conn)
    wid = wf["id"]

    result = workflow_execution.retry_step(conn, wid, "V")

    auto = result["auto_remediation"]
    assert result["retried"] is False
    assert auto["scheduled"] is True
    assert auto["next_at"]
    assert auto["round"] == 2
    row = conn.execute(
        "SELECT round, strategy FROM evidence_remediations WHERE workflow_id=?",
        (wid,)).fetchone()
    assert int(row["round"]) == 2
    assert row["strategy"] == remed.STRATEGY_EXPANDED
    assert [r for r in _runs(conn, wid) if r["step_id"] == "V"] == []
    assert human_todos.list_todos(conn) == []


@pytest.mark.parametrize("terminal", ["workflow", "task"])
def test_retry_step_rejects_terminated_target_and_keeps_card(conn, terminal):
    wf = _failed_verify(conn)
    wid = wf["id"]
    step_failure.escalate(
        conn, workflow_id=wid, step_id="V", task_id="T1", role_slug="qa",
        reason="agent_evidence missing", failure_class="context_input_missing")
    conn.commit()
    if terminal == "workflow":
        conn.execute("UPDATE workflows SET status='terminated' WHERE id=?", (wid,))
    else:
        conn.execute("UPDATE tasks SET status='done' WHERE id='T1'")
    conn.commit()

    with pytest.raises(ConflictError):
        workflow_execution.retry_step(conn, wid, "V")

    card = _card(conn, wid)
    assert card is not None
    assert card.state.value == "open"
    assert _slices(conn, wid)["V"]["status"] == "failed"
    assert conn.execute(
        "SELECT COUNT(*) FROM evidence_remediations WHERE workflow_id=?",
        (wid,)).fetchone()[0] == 0


# ---- deterministic context failure card + read-only auto remediation ------


def test_historical_context_failure_card_is_read_only_auto_remediation(conn):
    wf = _failed_verify(conn)
    wid = wf["id"]
    step_failure.escalate(
        conn, workflow_id=wid, step_id="V", task_id="T1", role_slug="qa",
        reason="agent_evidence expected", failure_class="context_input_missing",
        runtime_id="rt-should-not-matter")
    conn.commit()
    workflow_execution.retry_step(conn, wid, "V")

    item = _open_inbox_item(conn, wid, "V")
    assert item is not None
    meta = item["meta"]
    assert meta["auto_remediation"]["read_only"] is True
    assert meta["auto_remediation"]["in_progress"] is True
    assert meta["auto_remediation"]["round"] == 1
    assert meta["auto_remediation"]["strategy"] == "evidence_remediation"
    assert set(meta["auto_remediation"]["target_slice_ids"]) == {"A", "B"}
    assert meta.get("runtime_recovery", {}).get("available") is not True
    # No manual "resume and retry" affordance on deterministic context cards.
    assert not meta.get("runtime_recovery")


def test_historical_context_failure_card_shows_scheduled_backoff(conn, monkeypatch):
    monkeypatch.setattr(config, "EVIDENCE_REMEDIATION_MAX_ATTEMPTS", 0)
    wf = _failed_verify(conn)
    wid = wf["id"]
    step_failure.escalate(
        conn, workflow_id=wid, step_id="V", task_id="T1", role_slug="qa",
        reason="agent_evidence missing", failure_class="context_input_missing")
    conn.commit()
    workflow_execution.retry_step(conn, wid, "V")

    item = _open_inbox_item(conn, wid, "V")
    assert item is not None
    meta = item["meta"]
    auto = meta["auto_remediation"]
    assert auto["read_only"] is True
    assert auto["scheduled"] is True
    assert auto["round"] >= 1
    assert auto["next_at"]
    assert set(auto["target_slice_ids"]) == {"A", "B"}
    assert not meta.get("runtime_recovery")


def test_context_failure_card_auto_closes_when_remediation_completes(conn):
    wf = _failed_verify(conn)
    wid = wf["id"]
    step_failure.escalate(
        conn, workflow_id=wid, step_id="V", task_id="T1", role_slug="qa",
        reason="agent_evidence missing", failure_class="context_input_missing")
    conn.commit()
    workflow_execution.retry_step(conn, wid, "V")
    assert _card(conn, wid).state.value == "open"

    now = now_iso()
    workflow_state.transition_step(
        conn, wid, "V", "approved", from_statuses=("pending", "failed"),
        fields={"ended_at": now, "summary": "验证通过"}, now=now)
    conn.commit()
    remed.on_step_approved(conn, wid, "V", now=now)
    conn.commit()

    card = _card(conn, wid)
    assert card.state.value == "resolved"
    assert card.resolved_by == "system"
    assert _open_inbox_item(conn, wid, "V") is None


def test_runtime_quota_card_exposes_resume_and_retry_metadata(conn):
    from anvil.services import runtime_quota

    wf = wf_service.create_workflow(
        conn, "T1", {"steps": [
            {"id": "S1", "title": "x", "role": "dev"}]},
        enforce_evidence_contracts=False)
    wid = wf["id"]
    now = now_iso()
    conn.execute(
        "INSERT INTO runtime_quota_incidents (runtime_id, state, "
        "incident_started_at, open_until, failure_class, run_id, task_id, "
        "created_at, updated_at) VALUES "
        "('rt-quota', 'open', ?, ?, 'quota_exhausted', 'R-Q', 'T1', ?, ?)",
        (now, "2999-01-01T00:00:00+00:00", now, now))
    conn.commit()
    step_failure.escalate(
        conn, workflow_id=wid, step_id="S1", task_id="T1", role_slug="dev",
        reason="quota_exhausted", failure_class="quota_exhausted",
        runtime_id="rt-quota")
    conn.commit()
    # Rebuild the blocker context with runtime quota incident metadata.
    todo = human_todos.get(conn, ("workflow_step", f"{wid}:S1", "escalate"))
    context = dict(todo.context)
    context["runtime_quota_incident"] = {
        "runtime_id": "rt-quota", "failure_class": "quota_exhausted",
        "workflow_id": wid, "step_id": "S1", "task_id": "T1",
    }
    conn.execute(
        "UPDATE human_todos SET context=? WHERE id=?",
        (json.dumps(context), todo.id))
    conn.commit()

    item = _open_inbox_item(conn, wid, "S1")
    assert item is not None
    recovery = item["meta"]["runtime_recovery"]
    assert recovery["available"] is True
    assert recovery["runtime_id"] == "rt-quota"
    assert recovery["workflow_id"] == wid
    assert recovery["step_id"] == "S1"
    assert runtime_quota.get_incident(conn, "rt-quota") is not None


def test_step_failure_card_without_runtime_circuit_is_not_resumable(conn):
    wf = wf_service.create_workflow(
        conn, "T1", {"steps": [
            {"id": "S1", "title": "x", "role": "dev"}]},
        enforce_evidence_contracts=False)
    wid = wf["id"]
    step_failure.escalate(
        conn, workflow_id=wid, step_id="S1", task_id="T1", role_slug="dev",
        reason="agent_error", failure_class="agent_error", runtime_id="rt-none")
    conn.commit()

    item = _open_inbox_item(conn, wid, "S1")
    assert item is not None
    assert not (item["meta"].get("runtime_recovery") or {}).get("available")


def test_retry_step_auto_remediation_owns_persisted_state_and_card(conn):
    wf = _failed_verify(conn)
    wid = wf["id"]
    step_failure.escalate(
        conn, workflow_id=wid, step_id="V", task_id="T1", role_slug="qa",
        reason="agent_evidence missing", failure_class="context_input_missing")
    conn.commit()

    result = workflow_execution.retry_step(conn, wid, "V")

    assert result["retried"] is False
    assert set(result["auto_remediation"]["target_slice_ids"]) == {"A", "B"}
    assert [r for r in _runs(conn, wid) if r["step_id"] == "V"] == []
    assert conn.execute(
        "SELECT COUNT(*) FROM evidence_remediations WHERE workflow_id=?",
        (wid,)).fetchone()[0] == 1
    card = _card(conn, wid)
    assert card is not None and card.state.value == "open"


@pytest.mark.parametrize("terminal", ["workflow", "task"])
def test_retry_step_terminated_target_keeps_card_and_step_failed(
        conn, terminal):
    wf = _failed_verify(conn)
    wid = wf["id"]
    step_failure.escalate(
        conn, workflow_id=wid, step_id="V", task_id="T1", role_slug="qa",
        reason="agent_evidence missing", failure_class="context_input_missing")
    conn.commit()
    if terminal == "workflow":
        conn.execute("UPDATE workflows SET status='terminated' WHERE id=?", (wid,))
    else:
        conn.execute("UPDATE tasks SET status='done' WHERE id='T1'")
    conn.commit()

    with pytest.raises(ConflictError):
        workflow_execution.retry_step(conn, wid, "V")

    card = _card(conn, wid)
    assert card is not None and card.state.value == "open"
    row = conn.execute(
        "SELECT status FROM workflow_steps WHERE workflow_id=? AND "
        "step_id='V'", (wid,)).fetchone()
    assert row["status"] == "failed"
    assert conn.execute(
        "SELECT COUNT(*) FROM evidence_remediations WHERE workflow_id=?",
        (wid,)).fetchone()[0] == 0


def _seed_incident(conn, wid: str) -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO runtime_quota_incidents (runtime_id, state, "
        "incident_started_at, open_until, failure_class, run_id, task_id, "
        "created_at, updated_at) VALUES "
        "('rt-retry-resume', 'open', ?, '2999-01-01T00:00:00+00:00', "
        "'quota_exhausted', 'R-QUOTA', 'T1', ?, ?)",
        (now, now, now))
    step_failure.escalate(
        conn, workflow_id=wid, step_id="V", task_id="T1", role_slug="qa",
        reason="agent_evidence missing", failure_class="context_input_missing",
        runtime_id="rt-retry-resume")
    conn.commit()


def test_resume_runtime_retry_auto_remediation_persists_state(conn):
    from anvil.services import runtime_quota

    wf = _failed_verify(conn)
    wid = wf["id"]
    _seed_incident(conn, wid)

    resumed = runtime_quota.resume_runtime(
        conn, "rt-retry-resume", actor="human", reason="manual resume",
        retry={"workflow_id": wid, "step_id": "V"})
    assert resumed["resumed"] is True
    result = workflow_execution.retry_step(conn, wid, "V")

    assert result["retried"] is False
    assert set(result["auto_remediation"]["target_slice_ids"]) == {"A", "B"}
    assert [r for r in _runs(conn, wid) if r["step_id"] == "V"] == []
    assert conn.execute(
        "SELECT COUNT(*) FROM evidence_remediations WHERE workflow_id=?",
        (wid,)).fetchone()[0] == 1
    incident = conn.execute(
        "SELECT state FROM runtime_quota_incidents WHERE runtime_id=?",
        ("rt-retry-resume",)).fetchone()
    assert incident["state"] != "open"


@pytest.mark.parametrize("terminal", ["workflow", "task"])
def test_resume_runtime_terminated_retry_keeps_incident_and_no_reset(
        conn, terminal):
    from anvil.services import runtime_quota

    wf = _failed_verify(conn)
    wid = wf["id"]
    _seed_incident(conn, wid)
    if terminal == "workflow":
        conn.execute("UPDATE workflows SET status='terminated' WHERE id=?", (wid,))
    else:
        conn.execute("UPDATE tasks SET status='done' WHERE id='T1'")
    conn.commit()

    with pytest.raises(ConflictError):
        runtime_quota.resume_runtime(
            conn, "rt-retry-resume", actor="human", reason="manual resume",
            retry={"workflow_id": wid, "step_id": "V"})

    card = _card(conn, wid)
    assert card is not None and card.state.value == "open"
    incident = conn.execute(
        "SELECT state FROM runtime_quota_incidents WHERE runtime_id=?",
        ("rt-retry-resume",)).fetchone()
    assert incident is not None and incident["state"] == "open"
    assert conn.execute(
        "SELECT COUNT(*) FROM dispatch_circuit_resets "
        "WHERE scope='runtime' AND scope_key='rt-retry-resume'",
        ()).fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM evidence_remediations WHERE workflow_id=?",
        (wid,)).fetchone()[0] == 0
    row = conn.execute(
        "SELECT status FROM workflow_steps WHERE workflow_id=? AND "
        "step_id='V'", (wid,)).fetchone()
    assert row["status"] == "failed"


def test_apply_escalation_option_retry_slice_reports_auto_remediation(conn):
    from anvil.services import durable_recovery

    wf = _failed_verify(conn)
    wid = wf["id"]
    step_failure.escalate(
        conn, workflow_id=wid, step_id="V", task_id="T1", role_slug="qa",
        reason="agent_evidence missing", failure_class="context_input_missing")
    conn.commit()
    todo = human_todos.get(conn, ("workflow_step", f"{wid}:V", "escalate"))
    assert todo is not None

    result = durable_recovery.apply_escalation_option(
        conn, todo.id, durable_recovery.OPTION_RETRY_SLICE)

    assert result["retried"] is False
    assert result["status"] == "auto_remediation"
    auto = result["auto_remediation"]
    assert auto["round"] == 1
    assert set(auto["target_slice_ids"]) == {"A", "B"}
    assert [r for r in _runs(conn, wid) if r["step_id"] == "V"] == []
