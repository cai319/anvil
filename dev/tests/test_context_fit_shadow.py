"""#382: shadow classification for context-fit failures.

The service records evidence, cause and a proposed remedy. It must not change
any Run/Step/session state, and repeated ticks must not multiply rows.
"""
from __future__ import annotations

import json

import pytest

from anvil.db import connect
from anvil.services import context_fit
from anvil.services import workflow as wf_service
from anvil.util import jdumps, now_iso


@pytest.fixture
def env(tmp_path):
    conn = connect(str(tmp_path / "context-fit.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','t','in_progress',?,?)", (now, now))
    conn.commit()
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
        "VALUES ('R1','dev','T1','failed',?)", (now,))
    conn.execute(
        "UPDATE runs SET workflow_id=?, step_id=?, context_rotation_count=6 "
        "WHERE id='R1'", (wf["id"], "S1"))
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


def _manifest(conn, run_id: str, *, total_chars: int = 400_000,
              blocks=None) -> None:
    conn.execute(
        "INSERT INTO context_manifests (run_id, role_slug, task_id, kind, "
        "budget_chars, total_chars, overrun_chars, blocks_json, omitted_json, "
        "created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (run_id, "dev", "T1", "cic", 800_000, total_chars, 0,
         jdumps(blocks or []), "[]", now_iso()))


def _rows(conn):
    return conn.execute(
        "SELECT * FROM context_remediations ORDER BY id").fetchall()


def _audit_count(conn) -> int:
    return int(conn.execute(
        "SELECT COUNT(*) FROM audit WHERE action=?",
        (context_fit.AUDIT_ACTION,)).fetchone()[0])


def test_shadow_records_cic_oversize_without_changing_state(env):
    conn, wid = env
    _rotation_event(conn, "R1", 170_000)
    _manifest(conn, "R1", blocks=[
        {"name": "tool_result:read", "kind": "tool_result", "chars": 200_000},
        {"source_id": "file:a", "chars": 100},
        {"source_id": "file:a", "chars": 100},
    ])
    conn.commit()
    before_run = dict(conn.execute(
        "SELECT * FROM runs WHERE id='R1'").fetchone())
    before_step = conn.execute(
        "SELECT status FROM workflow_steps WHERE workflow_id=? AND step_id='S1'",
        (wid,)).fetchone()[0]

    decision = context_fit.record_shadow_classification(
        conn, run_id="R1", trigger=context_fit.TRIGGER_ROTATION_LOOP)
    conn.commit()

    assert decision is not None
    assert decision.level == "R0"
    rows = _rows(conn)
    assert len(rows) == 1
    row = rows[0]
    assert row["cause"] == "cic_oversize"
    assert row["suggested_level"] == "R0"
    assert row["mode"] == "shadow"
    assert row["attempt"] == 6
    evidence = json.loads(row["evidence_json"])
    assert evidence["cold_cic_tokens"] == 170_000
    assert evidence["tool_output_tokens"] > 0
    assert evidence["repeated_file_signatures"] >= 1
    assert "subagent_hint" in evidence
    assert "joint_context_signal" in evidence

    after_run = dict(conn.execute(
        "SELECT * FROM runs WHERE id='R1'").fetchone())
    assert after_run["status"] == before_run["status"]
    after_step = conn.execute(
        "SELECT status FROM workflow_steps WHERE workflow_id=? AND step_id='S1'",
        (wid,)).fetchone()[0]
    assert after_step == before_step
    assert _audit_count(conn) == 1


def test_repeated_ticks_do_not_duplicate_rows_or_audits(env):
    conn, _ = env
    _rotation_event(conn, "R1", 170_000)
    conn.commit()

    first = context_fit.record_shadow_classification(
        conn, run_id="R1", trigger=context_fit.TRIGGER_ROTATION_LOOP)
    second = context_fit.record_shadow_classification(
        conn, run_id="R1", trigger=context_fit.TRIGGER_ROTATION_LOOP)
    conn.commit()

    assert first is not None
    assert second is None
    assert len(_rows(conn)) == 1
    assert _audit_count(conn) == 1


def test_wake_budget_trigger_uses_recovery_attempt(env):
    conn, wid = env
    conn.execute("UPDATE runs SET recovery_count=2 WHERE id='R1'")
    conn.commit()

    context_fit.record_shadow_classification(
        conn, run_id="R1", trigger=context_fit.TRIGGER_WAKE_BUDGET,
        workflow_id=wid, step_id="S1", task_id="T1", role_slug="dev")
    conn.commit()

    row = _rows(conn)[0]
    assert row["trigger"] == "step_wake_budget_exhausted"
    assert row["attempt"] == 3


def test_overflow_trigger_uses_reset_attempt(env):
    conn, _ = env
    conn.execute("UPDATE runs SET context_reset_count=2 WHERE id='R1'")
    conn.commit()

    context_fit.record_shadow_classification(
        conn, run_id="R1", trigger=context_fit.TRIGGER_OVERFLOW)
    conn.commit()

    row = _rows(conn)[0]
    assert row["trigger"] == "context_overflow"
    assert row["attempt"] == 2


def test_read_history_is_json_parsed_and_filterable(env):
    conn, _ = env
    _rotation_event(conn, "R1", 170_000)
    conn.commit()
    context_fit.record_shadow_classification(
        conn, run_id="R1", trigger=context_fit.TRIGGER_ROTATION_LOOP)
    conn.commit()

    rows = context_fit.list_remediations(conn, run_id="R1")
    assert len(rows) == 1
    assert rows[0]["evidence"]["cold_cic_tokens"] == 170_000
    assert rows[0]["decision"]["level"] == "R0"
    assert context_fit.list_remediations(conn, task_id="T1")[0]["run_id"] == "R1"


def test_observe_shadow_swallows_observation_errors():
    # A missing/closed connection must not propagate into the failure path.
    assert context_fit.observe_shadow(
        None, run_id="R1", trigger=context_fit.TRIGGER_ROTATION_LOOP) is None


def test_caps_count_across_runs_for_the_same_step(env):
    conn, wid = env
    stamp = now_iso()
    for attempt, run_id in enumerate(("R0a", "R0b", "R0c"), start=1):
        conn.execute(
            "INSERT INTO context_remediations "
            "(run_id, task_id, workflow_id, step_id, role_slug, trigger, "
            " cause, confidence, suggested_level, attempt, mode, evidence_json, "
            " decision_json, created_at) "
            "VALUES (?, 'T1', ?, 'S1','dev','context_rotation_loop', "
            "'cic_oversize',0.9,'R0',?,'shadow','{}','{}',?)",
            (run_id, wid, attempt, stamp))
    _rotation_event(conn, "R1", 170_000)
    conn.commit()

    decision = context_fit.record_shadow_classification(
        conn, run_id="R1", trigger=context_fit.TRIGGER_ROTATION_LOOP)
    assert decision is not None
    # Three prior Slice attempts spend the per-step cap even though each ran in
    # a different Run; the fourth must stop automatic shaping.
    assert decision.level == "R4"


def test_migration_is_additive_and_idempotent(tmp_path):
    from anvil.db.migrations import _migrate_context_remediations_v1

    conn = connect(str(tmp_path / "migrate.db"))
    try:
        table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name='context_remediations'").fetchone()
        assert table is not None
        _migrate_context_remediations_v1(conn)
        _migrate_context_remediations_v1(conn)
    finally:
        conn.close()
