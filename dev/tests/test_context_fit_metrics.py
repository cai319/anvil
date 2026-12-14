"""#389: context-fit metrics aggregate ledgers/audits and replay read-only."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from anvil.db import connect
from anvil.services import context_fit, context_fit_metrics, ledger
from anvil.services import planning_feedback as pf
from anvil.util import jdumps, now_iso
from tests.conftest import auth_headers


def _remediation(conn, *, run_id, step_id, cause, level, attempt,
                 confidence=0.9):
    conn.execute(
        "INSERT INTO context_remediations "
        "(run_id, task_id, workflow_id, step_id, role_slug, trigger, cause, "
        " confidence, suggested_level, attempt, mode, evidence_json, "
        " decision_json, created_at) "
        "VALUES (?, 'T1','W1',?,'dev','context_overflow',?,?,?,?,'enforce',"
        "'{}','{}',?)",
        (run_id, step_id, cause, confidence, level, attempt, now_iso()))


def _usage(conn, run_id, cache_read, input_tokens, output_tokens):
    conn.execute(
        "INSERT INTO token_usage (role_slug, task_id, run_id, input_tokens, "
        "output_tokens, cache_read_tokens, cache_creation_tokens, recorded_at) "
        "VALUES ('dev','T1',?,?,?,?,0,?)",
        (run_id, input_tokens, output_tokens, cache_read, now_iso()))


def _anomaly(conn, *, trigger, severity, status, created, updated):
    conn.execute(
        "INSERT INTO context_fit_anomalies "
        "(task_id, workflow_id, step_id, slice_id, role_slug, cause, "
        " confidence, pattern_key, severity, trigger, evidence_json, reasoning, "
        " recommendation, status, created_at, updated_at) "
        "VALUES ('T1','W1','S1','S1','dev','intrinsic_scope',0.9,'k',?,?,"
        "'{}','r','keep_watching',?,?,?)",
        (severity, trigger, status, created, updated))


def test_summary_aggregates_counts_cost_recurrence_and_resolution():
    conn = connect(":memory:")
    try:
        _remediation(conn, run_id="R1", step_id="S1", cause="cic_oversize",
                     level="R0", attempt=1)
        _remediation(conn, run_id="R1", step_id="S1", cause="cic_oversize",
                     level="R0", attempt=2)
        _remediation(conn, run_id="R2", step_id="S2",
                     cause="intrinsic_scope", level="R2", attempt=1,
                     confidence=0.8)
        _usage(conn, "R1", 1000, 100, 50)
        _usage(conn, "R2", 2000, 200, 60)
        created = datetime.now(timezone.utc) - timedelta(seconds=10)
        _anomaly(conn, trigger="r2_used", severity="low", status="open",
                 created=created.isoformat(), updated=created.isoformat())
        _anomaly(conn, trigger="r2_exhausted", severity="elevated",
                 status="acknowledged", created=created.isoformat(),
                 updated=datetime.now(timezone.utc).isoformat())
        ledger.emit_audit(
            conn, role_slug="dev", task_id="T1",
            action="context.remediation_succeeded",
            payload={"level": "R0", "task_id": "T1", "cause": "cic_oversize"})
        ledger.emit_audit(
            conn, role_slug="dev", task_id="T1",
            action="context.fit_human_escalated",
            payload={"task_id": "T1", "cause": "intrinsic_scope"})
        conn.commit()

        result = context_fit_metrics.summary(conn, task_id="T1")
        assert result["remediations"]["total"] == 3
        assert result["remediations"]["by_cause"]["cic_oversize"] == 2
        assert result["remediations"]["by_level"] == {"R0": 2, "R2": 1}
        assert result["success"]["succeeded"] == 1
        assert result["success"]["rate_by_level"]["R0"] == 0.5
        assert result["escalations"]["count"] == 1
        assert result["cost"]["cache_read_tokens"] == 3000
        assert result["cost"]["steps_resolved"] == 2
        assert result["cost"]["cache_read_per_step"] == 1500.0
        assert result["recurrence"]["repeated_groups"] == 1
        assert result["recurrence"]["total_groups"] == 2
        assert result["recurrence"]["rate"] == 0.5
        assert result["planning_feedback"]["total"] == 2
        assert result["resolution"]["resolved"] == 1
        assert result["resolution"]["avg_seconds"] >= 9
    finally:
        conn.close()


def test_replay_classifies_without_writing():
    conn = connect(":memory:")
    try:
        _remediation(conn, run_id="R1", step_id="S1", cause="cic_oversize",
                     level="R0", attempt=1)
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
            "VALUES ('R1','dev','T1','failed',?)", (now_iso(),))
        conn.execute(
            "UPDATE runs SET workflow_id='W1', step_id='S1' WHERE id='R1'")
        conn.execute(
            "INSERT INTO events (ts, event_type, task_id, actor_type, actor, "
            "source, source_id, payload_json, schema_version) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (now_iso(), "audit.session.context_rotation", "T1", "system",
             "daemon", "audit", 0,
             jdumps({"run_id": "R1", "context_tokens": 170_000}), 1))
        conn.commit()
        before_remediations = conn.execute(
            "SELECT COUNT(*) FROM context_remediations").fetchone()[0]
        before_events = conn.execute(
            "SELECT COUNT(*) FROM events").fetchone()[0]

        result = context_fit_metrics.replay(conn, run_id="R1")
        assert result["cause"] == "cic_oversize"
        assert result["level"] == "R0"
        assert conn.execute(
            "SELECT COUNT(*) FROM context_remediations").fetchone()[0] == (
                before_remediations)
        assert conn.execute(
            "SELECT COUNT(*) FROM events").fetchone()[0] == before_events
    finally:
        conn.close()


async def test_metrics_api_is_additive(client):
    conn = connect(client.app.state.db_path)
    try:
        _remediation(conn, run_id="R1", step_id="S1", cause="cic_oversize",
                     level="R0", attempt=1)
        conn.commit()
    finally:
        conn.close()

    response = await client.get(
        "/api/v1/context-fit/metrics?task_id=T1", headers=auth_headers())
    assert response.status_code == 200
    assert response.json()["remediations"]["total"] == 1
