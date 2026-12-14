"""#390: shadow/enforce and per-level rollout switches behave as documented."""
from __future__ import annotations

import pytest

from anvil.db import connect
from anvil.services import context_fit
from anvil.services import context_fit_remediation
from anvil.services import context_fit_policy
from anvil.services import workflow as wf_service
from anvil.util import jdumps, now_iso


@pytest.fixture
def env(tmp_path):
    conn = connect(str(tmp_path / "rollout.db"))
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


def _rotation_event(conn, tokens: int) -> None:
    conn.execute(
        "INSERT INTO events (ts, event_type, task_id, actor_type, actor, "
        "source, source_id, payload_json, schema_version) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (now_iso(), "audit.session.context_rotation", "T1", "system",
         "daemon", "audit", 0,
         jdumps({"run_id": "R1", "context_tokens": tokens}), 1))


def _step(conn, wid):
    return dict(conn.execute(
        "SELECT * FROM workflow_steps WHERE workflow_id=? AND step_id='S1'",
        (wid,)).fetchone())


def _run(conn, wid):
    return context_fit_remediation.try_remediation(
        conn, workflow_id=wid, wf={"task_id": "T1"},
        step=_step(conn, wid),
        run_row={"id": "R1", "context_rotation_count": 1},
        failure_class="context_overflow", reason="overflow",
        category="context_overflow", now=now_iso())


def _decision(level, *, mode=context_fit_policy.CONTEXT_FIT_MODE_ENFORCE,
              **params):
    return context_fit_policy.ContextFitDecision(
        level=level,
        cause=context_fit_policy.ContextFitCause.INTRINSIC_SCOPE,
        confidence=0.9,
        reason="rollout test",
        parameters={"mode": mode, **params},
    )


def test_shadow_records_planning_feedback_without_todo(env, monkeypatch):
    conn, wid = env
    monkeypatch.setenv("CONTEXT_FIT_REMEDIATION", "shadow")
    monkeypatch.setattr(
        context_fit, "record_shadow_classification",
        lambda *args, **kwargs: _decision(
            context_fit_policy.CONTEXT_FIT_PLANNING_FEEDBACK,
            mode=context_fit_policy.CONTEXT_FIT_MODE_SHADOW))

    assert _run(conn, wid) == "noop"
    row = conn.execute(
        "SELECT * FROM context_fit_anomalies WHERE trigger=?",
        ("planning_exhausted",)).fetchone()
    assert row is not None
    assert conn.execute(
        "SELECT COUNT(*) FROM human_todos WHERE source='context_fit_r4'"
    ).fetchone()[0] == 0
    assert _step(conn, wid)["status"] == "running"


def test_disabling_r0_falls_back_to_ops(env, monkeypatch):
    conn, wid = env
    monkeypatch.setenv("CONTEXT_FIT_REMEDIATION", "enforce")
    monkeypatch.setenv("CONTEXT_FIT_R0", "0")
    _rotation_event(conn, 170_000)
    conn.commit()

    assert _run(conn, wid) == "exhausted"
    assert _step(conn, wid)["status"] == "running"
    todo = conn.execute(
        "SELECT * FROM human_todos WHERE source='context_fit_r4'").fetchone()
    assert todo is not None
    assert todo["kind"] == "l3_ops"
    assert conn.execute(
        "SELECT 1 FROM events WHERE event_type="
        "'audit.context.remediation_attempted'").fetchone() is None


def test_enforce_and_r2_flags_parse():
    flags = context_fit_policy.parse_context_fit_flags({
        "CONTEXT_FIT_REMEDIATION": "enforce",
        "CONTEXT_FIT_R2": "1",
    })
    assert flags.mode == context_fit_policy.CONTEXT_FIT_MODE_ENFORCE
    assert flags.r2_enabled is True
    assert flags.r0_enabled is True
    assert flags.r1_enabled is True
