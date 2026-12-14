"""#387: R2 raises the effective window one step at a time and reverts."""
from __future__ import annotations

import pytest

from anvil.db import connect
from anvil.services import context_fit
from anvil.services import context_budget
from anvil.services import context_fit_remediation
from anvil.services import context_fit_policy
from anvil.services import workflow as wf_service
from anvil.services.context_engine import ContextEngineMixin
from anvil.services.daemon_common import _Role
from anvil.util import jdumps, now_iso


@pytest.fixture
def env(tmp_path):
    conn = connect(str(tmp_path / "r2.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','t','in_progress',?,?)", (now, now))
    conn.commit()
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
        "VALUES ('R1','dev','T1','running',?)", (now,))
    conn.execute(
        "UPDATE runs SET workflow_id=?, step_id=? WHERE id='R1'",
        (wf["id"], "S1"))
    conn.execute(
        "UPDATE workflow_steps SET status='running', run_id='R1', "
        "started_at=? WHERE workflow_id=? AND step_id='S1'", (now, wf["id"]))
    conn.commit()
    yield conn, wf["id"]
    conn.close()


def _step_dict(conn, wid):
    return dict(conn.execute(
        "SELECT * FROM workflow_steps WHERE workflow_id=? AND step_id='S1'",
        (wid,)).fetchone())


def _seed_r2_row(conn, wid):
    conn.execute(
        "INSERT INTO context_remediations "
        "(run_id, task_id, workflow_id, step_id, role_slug, trigger, cause, "
        " confidence, suggested_level, attempt, mode, evidence_json, "
        " decision_json, created_at) "
        "VALUES ('R1','T1',?, 'S1','dev','context_overflow','intrinsic_scope',"
        "0.9,'R2',1,'enforce',?,'{}',?)",
        (wid, jdumps({"joint_context_signal": 0.9}), now_iso()))


def _decision():
    return context_fit_policy.ContextFitDecision(
        level=context_fit_policy.CONTEXT_FIT_R2,
        cause=context_fit_policy.ContextFitCause.INTRINSIC_SCOPE,
        confidence=0.9,
        reason="intrinsic scope",
        parameters={
            "mode": context_fit_policy.CONTEXT_FIT_MODE_ENFORCE,
            "global_cap": 400_000,
            "backoff_base_seconds": 1,
            "backoff_max_seconds": 2,
        },
    )


def _run(conn, wid):
    return context_fit_remediation.try_remediation(
        conn, workflow_id=wid, wf={"task_id": "T1"},
        step=_step_dict(conn, wid),
        run_row={"id": "R1", "context_rotation_count": 1},
        failure_class="context_overflow", reason="overflow",
        category="context_overflow", now=now_iso())


def _make_running(conn, wid):
    conn.execute(
        "UPDATE workflow_steps SET status='running', run_id='R1' "
        "WHERE workflow_id=? AND step_id='S1'", (wid,))


def test_next_r2_budget_ladder():
    assert context_fit_policy.next_r2_budget(200_000) == 240_000
    assert context_fit_policy.next_r2_budget(240_000) == 280_000
    assert context_fit_policy.next_r2_budget(280_000) == 280_000
    assert context_fit_policy.next_r2_budget(0) == 240_000


def test_r2_raises_window_one_step_then_exhausts(env, monkeypatch):
    conn, wid = env
    _seed_r2_row(conn, wid)
    conn.commit()
    monkeypatch.setattr(
        context_fit, "record_shadow_classification",
        lambda *args, **kwargs: _decision())

    assert _run(conn, wid) == "retried"
    assert context_budget.get_step_override(
        conn, wid, "S1")["window_tokens"] == 240_000
    assert "Budget ladder (R2)" in (_step_dict(conn, wid)["failure_note"] or "")

    _make_running(conn, wid)
    assert _run(conn, wid) == "retried"
    assert context_budget.get_step_override(
        conn, wid, "S1")["window_tokens"] == 280_000

    _make_running(conn, wid)
    assert _run(conn, wid) == "exhausted"
    assert context_budget.get_step_override(conn, wid, "S1") is None
    assert conn.execute(
        "SELECT 1 FROM events WHERE event_type="
        "'audit.context.remediation_exhausted'").fetchone() is not None


def test_engine_reads_r2_override(env):
    conn, wid = env
    context_budget.set_step_override(
        conn, wid, "S1", window_tokens=240_000)
    conn.commit()

    engine = ContextEngineMixin()
    engine.db_path = str(conn.execute("PRAGMA database_list").fetchone()["file"])
    role = _Role(role="dev", current_run_id="R1")
    assert engine._resolved_budget(role).override_window == 240_000
    assert engine._context_window(role) == 240_000


def test_success_reverts_override(env):
    conn, wid = env
    _seed_r2_row(conn, wid)
    context_budget.set_step_override(
        conn, wid, "S1", window_tokens=240_000)
    conn.commit()

    context_fit_remediation.note_succeeded(
        conn, workflow_id=wid, wf={"task_id": "T1"},
        step={"step_id": "S1", "role_slug": "dev"})

    assert context_budget.get_step_override(conn, wid, "S1") is None
    assert conn.execute(
        "SELECT 1 FROM events WHERE event_type="
        "'audit.context.remediation_succeeded'").fetchone() is not None
