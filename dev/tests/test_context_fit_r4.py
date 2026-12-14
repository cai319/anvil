"""#388: R4 is one structured Todo for acceptance/ops, never for planning."""
from __future__ import annotations

import pytest

from anvil.db import connect
from anvil.services import context_fit
from anvil.services import context_fit_remediation
from anvil.services import context_fit_policy
from anvil.services import workflow as wf_service
from anvil.util import jloads, now_iso


@pytest.fixture
def env(tmp_path):
    conn = connect(str(tmp_path / "r4.db"))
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


def _decision(level, *, cause=None, **params):
    return context_fit_policy.ContextFitDecision(
        level=level,
        cause=cause or context_fit_policy.ContextFitCause.INTRINSIC_SCOPE,
        confidence=0.9,
        reason="test decision",
        parameters={"mode": context_fit_policy.CONTEXT_FIT_MODE_ENFORCE,
                    **params},
    )


def _run(conn, wid):
    return context_fit_remediation.try_remediation(
        conn, workflow_id=wid, wf={"task_id": "T1"},
        step=_step_dict(conn, wid),
        run_row={"id": "R1", "context_rotation_count": 1},
        failure_class="context_overflow", reason="overflow",
        category="context_overflow", now=now_iso())


def _todos(conn):
    return conn.execute(
        "SELECT * FROM human_todos WHERE source='context_fit_r4'").fetchall()


def _events(conn, action):
    return conn.execute(
        "SELECT * FROM events WHERE event_type=?", (f"audit.{action}",)
    ).fetchall()


def test_acceptance_change_creates_one_structured_todo(env, monkeypatch):
    conn, wid = env
    decision = _decision(
        context_fit_policy.CONTEXT_FIT_R4, requires_acceptance_change=True)
    monkeypatch.setattr(
        context_fit, "record_shadow_classification",
        lambda *args, **kwargs: decision)

    assert _run(conn, wid) == "exhausted"
    todos = _todos(conn)
    assert len(todos) == 1
    todo = todos[0]
    assert todo["kind"] == "l2_request"
    assert todo["blocking"] == 0
    context = jloads(todo["context"], {})
    assert context["cause"] == "intrinsic_scope"
    assert context["recommendation"]
    assert context["do_not_auto_retry"]
    assert len(_events(conn, "context.fit_human_escalated")) == 1

    # A repeated watchdog tick refreshes, never duplicates.
    assert _run(conn, wid) == "exhausted"
    assert len(_todos(conn)) == 1
    assert len(_events(conn, "context.fit_human_escalated")) == 1
    # The todo is advisory; the HITL gate is the only blocker and is untouched.
    assert _step_dict(conn, wid)["status"] == "running"


def test_ops_r4_uses_l3_ops(env, monkeypatch):
    conn, wid = env
    decision = _decision(
        context_fit_policy.CONTEXT_FIT_R4, unattributable_ops=True)
    monkeypatch.setattr(
        context_fit, "record_shadow_classification",
        lambda *args, **kwargs: decision)

    assert _run(conn, wid) == "exhausted"
    todo = _todos(conn)[0]
    assert todo["kind"] == "l3_ops"
    assert todo["blocking"] == 0


def test_planning_exhaustion_creates_feedback_not_a_todo(env, monkeypatch):
    conn, wid = env
    decision = _decision(context_fit_policy.CONTEXT_FIT_PLANNING_FEEDBACK)
    monkeypatch.setattr(
        context_fit, "record_shadow_classification",
        lambda *args, **kwargs: decision)

    assert _run(conn, wid) == "exhausted"
    assert _todos(conn) == []
    row = conn.execute(
        "SELECT * FROM context_fit_anomalies WHERE trigger=?",
        ("planning_exhausted",)).fetchone()
    assert row is not None
    assert row["status"] == "open"
