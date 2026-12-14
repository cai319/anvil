"""#384: R0 shaping retries a context-fit failure through the normal lifecycle."""
from __future__ import annotations

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import context_fit_remediation, workflow as wf_service
from anvil.services import workflow_execution
from anvil.util import jdumps, now_iso


@pytest.fixture
def env(tmp_path, monkeypatch):
    conn = connect(str(tmp_path / "r0.db"))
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


def _rotation_event(conn, run_id: str, tokens: int) -> None:
    conn.execute(
        "INSERT INTO events (ts, event_type, task_id, actor_type, actor, "
        "source, source_id, payload_json, schema_version) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (now_iso(), "audit.session.context_rotation", "T1", "system",
         "daemon", "audit", 0,
         jdumps({"run_id": run_id, "context_tokens": tokens}), 1))


def _step(conn, wid):
    return conn.execute(
        "SELECT * FROM workflow_steps WHERE workflow_id=? AND step_id='S1'",
        (wid,)).fetchone()


def _ledger(conn):
    return conn.execute(
        "SELECT * FROM context_remediations ORDER BY id").fetchall()


def _event(conn, action: str):
    return conn.execute(
        "SELECT * FROM events WHERE event_type=? ORDER BY id",
        (f"audit.{action}",)).fetchall()


def _seed_attempts(conn, wid: str, count: int) -> None:
    stamp = now_iso()
    for index in range(1, count + 1):
        conn.execute(
            "INSERT INTO context_remediations "
            "(run_id, task_id, workflow_id, step_id, role_slug, trigger, "
            " cause, confidence, suggested_level, attempt, mode, "
            " evidence_json, decision_json, created_at) "
            "VALUES ('R1','T1',?, 'S1','dev','context_rotation_loop', "
            "'cic_oversize',0.9,'R0',?,'shadow','{}','{}',?)",
            (wid, index, stamp))


def test_enforce_r0_resets_step_with_shaping_note(env, monkeypatch):
    conn, wid = env
    monkeypatch.setenv("CONTEXT_FIT_REMEDIATION", "enforce")
    _rotation_event(conn, "R1", 170_000)
    conn.commit()

    workflow_execution.fail_step(
        conn, wid, "S1", "context high",
        failure_class="context_rotation_loop")

    step = _step(conn, wid)
    assert step["status"] == "pending"
    assert step["run_id"] is None
    assert step["recovery_count"] == 1
    assert "Context shaping (R0)" in (step["failure_note"] or "")
    assert step["next_retry_at"]

    run = conn.execute("SELECT * FROM runs WHERE id='R1'").fetchone()
    assert run["status"] == "failed"

    rows = _ledger(conn)
    assert len(rows) == 1
    assert rows[0]["suggested_level"] == "R0"
    assert rows[0]["mode"] == "enforce"
    assert _event(conn, "context.remediation_attempted")


def test_r0_preserves_human_supplement(env, monkeypatch):
    conn, wid = env
    monkeypatch.setenv("CONTEXT_FIT_REMEDIATION", "enforce")
    conn.execute(
        "UPDATE runs SET wake_note='human: use the new API' WHERE id='R1'")
    _rotation_event(conn, "R1", 170_000)
    conn.commit()

    workflow_execution.fail_step(
        conn, wid, "S1", "context high",
        failure_class="context_rotation_loop")

    note = _step(conn, wid)["failure_note"] or ""
    assert "人工补充（保留）" in note
    assert "human: use the new API" in note


def test_shadow_mode_records_but_does_not_shape(env, monkeypatch):
    conn, wid = env
    monkeypatch.setenv("CONTEXT_FIT_REMEDIATION", "shadow")
    monkeypatch.setattr(config, "AUTO_RECOVER_ENABLED", False)
    _rotation_event(conn, "R1", 170_000)
    conn.commit()

    workflow_execution.fail_step(
        conn, wid, "S1", "context high",
        failure_class="context_rotation_loop")

    step = _step(conn, wid)
    assert step["status"] == "failed"
    assert not step["failure_note"]
    rows = _ledger(conn)
    assert len(rows) == 1
    assert rows[0]["mode"] == "shadow"
    assert not _event(conn, "context.remediation_attempted")


def test_system_restart_is_not_shaped(env, monkeypatch):
    conn, wid = env
    monkeypatch.setenv("CONTEXT_FIT_REMEDIATION", "enforce")
    monkeypatch.setattr(config, "AUTO_RECOVER_ENABLED", False)
    conn.commit()

    workflow_execution.fail_step(
        conn, wid, "S1", "backend restart",
        failure_class="system_restart")

    assert _ledger(conn) == []
    assert not _step(conn, wid)["failure_note"]


def test_token_budget_is_not_shaped(env, monkeypatch):
    conn, wid = env
    monkeypatch.setenv("CONTEXT_FIT_REMEDIATION", "enforce")
    monkeypatch.setattr(config, "AUTO_RECOVER_ENABLED", False)
    conn.commit()

    workflow_execution.fail_step(
        conn, wid, "S1", "budget",
        failure_class="token_budget_exceeded")

    assert _ledger(conn) == []
    assert not _step(conn, wid)["failure_note"]


def test_exhausted_cap_stops_retries(env, monkeypatch):
    conn, wid = env
    monkeypatch.setenv("CONTEXT_FIT_REMEDIATION", "enforce")
    monkeypatch.setattr(config, "AUTO_RECOVER_ENABLED", False)
    _seed_attempts(conn, wid, 3)
    _rotation_event(conn, "R1", 170_000)
    conn.commit()

    workflow_execution.fail_step(
        conn, wid, "S1", "context high",
        failure_class="context_rotation_loop")

    step = _step(conn, wid)
    assert step["status"] == "failed"
    assert not step["failure_note"]
    assert _event(conn, "context.remediation_exhausted")


def test_success_audit_is_idempotent(env):
    conn, wid = env
    _seed_attempts(conn, wid, 1)
    conn.commit()

    context_fit_remediation.note_succeeded(
        conn, workflow_id=wid, wf={"task_id": "T1"},
        step={"step_id": "S1", "role_slug": "dev"})
    context_fit_remediation.note_succeeded(
        conn, workflow_id=wid, wf={"task_id": "T1"},
        step={"step_id": "S1", "role_slug": "dev"})
    assert len(_event(conn, "context.remediation_succeeded")) == 1
