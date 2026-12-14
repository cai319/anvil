"""#391: PlanningFeedback is advisory, idempotent and readable by Cindy."""
from __future__ import annotations

import pytest

from anvil.db import connect
from anvil.services import planning_feedback as pf
from anvil.util import jdumps, now_iso
from tests.conftest import auth_headers


@pytest.fixture
def conn(tmp_path):
    value = connect(str(tmp_path / "planning-feedback.db"))
    yield value
    value.close()


def _audit_count(conn, action: str) -> int:
    return int(conn.execute(
        "SELECT COUNT(*) FROM audit WHERE action=?", (action,)).fetchone()[0])


def test_record_is_advisory_and_upserts_by_slice_cause_trigger(conn):
    anomaly_id = pf.record(
        conn, cause="intrinsic_scope", trigger=pf.TRIGGER_R2_USED,
        task_id="T1", workflow_id="W1", step_id="S1", role_slug="dev",
        confidence=0.9,
        evidence={"window_before": 200_000, "window_after": 240_000,
                  "acceptance_item_count": 7},
        now=now_iso())
    row = pf.get(conn, anomaly_id)
    assert row["severity"] == pf.SEVERITY_LOW
    assert row["status"] == pf.STATUS_OPEN
    assert row["recommendation"] == pf.RECOMMEND_SPLIT_ACCEPTANCE
    assert row["slice_id"] == "S1"

    again = pf.record(
        conn, cause="intrinsic_scope", trigger=pf.TRIGGER_R2_USED,
        task_id="T1", workflow_id="W1", step_id="S1", role_slug="dev",
        confidence=0.95, severity=pf.SEVERITY_ELEVATED,
        evidence={"window_before": 240_000, "window_after": 280_000},
        now=now_iso())
    assert again == anomaly_id
    row = pf.get(conn, anomaly_id)
    assert row["severity"] == pf.SEVERITY_ELEVATED
    assert row["evidence"]["window_after"] == 280_000
    assert _audit_count(conn, pf.AUDIT_RECORDED) == 1


def test_list_open_orders_elevated_and_filters_task(conn):
    pf.record(conn, cause="repeated_reread", trigger=pf.TRIGGER_REPEAT,
              task_id="T1", step_id="S1", severity=pf.SEVERITY_ELEVATED)
    pf.record(conn, cause="intrinsic_scope", trigger=pf.TRIGGER_R2_USED,
              task_id="T1", step_id="S2", severity=pf.SEVERITY_LOW)
    pf.record(conn, cause="intrinsic_scope", trigger=pf.TRIGGER_R2_USED,
              task_id="T2", step_id="S3", severity=pf.SEVERITY_LOW)
    items = pf.list_open(conn, task_id="T1")
    assert [item["step_id"] for item in items] == ["S1", "S2"]
    block = pf.render_block(conn, "T1")
    assert "PlanningFeedback" in block
    assert "S1" not in block  # block shows causes/patterns, not raw step ids
    assert "intrinsic_scope" in block


def test_acknowledge_updates_status_and_audits(conn):
    anomaly_id = pf.record(
        conn, cause="intrinsic_scope", trigger=pf.TRIGGER_R2_EXHAUSTED,
        task_id="T1", step_id="S1", severity=pf.SEVERITY_ELEVATED)
    item = pf.acknowledge(
        conn, anomaly_id, pf.STATUS_ACKNOWLEDGED, actor="cindy")
    assert item["status"] == pf.STATUS_ACKNOWLEDGED
    assert _audit_count(conn, pf.AUDIT_ACKNOWLEDGED) == 1
    with pytest.raises(ValueError):
        pf.acknowledge(conn, anomaly_id, "bogus")
    assert pf.acknowledge(conn, 999_999, pf.STATUS_DISMISSED) is None


def test_note_repeat_requires_two_same_slice_occurrences(conn):
    stamp = now_iso()
    for attempt in (1, 2):
        conn.execute(
            "INSERT INTO context_remediations "
            "(run_id, task_id, workflow_id, step_id, role_slug, trigger, "
            " cause, confidence, suggested_level, attempt, mode, evidence_json, "
            " decision_json, created_at) "
            "VALUES ('R1','T1','W1','S1','dev','context_rotation_loop',"
            "'cic_oversize',0.9,'R0',?,'shadow','{}','{}',?)",
            (attempt, stamp))
    conn.commit()

    anomaly_id = pf.note_repeat(
        conn, task_id="T1", workflow_id="W1", step_id="S1",
        role_slug="dev", cause="cic_oversize", confidence=0.9)
    row = pf.get(conn, anomaly_id)
    assert row["trigger"] == pf.TRIGGER_REPEAT
    assert row["severity"] == pf.SEVERITY_ELEVATED
    assert row["evidence"]["occurrences"] == 2


async def test_planning_feedback_api_lists_and_acknowledges(client):
    conn = connect(client.app.state.db_path)
    try:
        anomaly_id = pf.record(
            conn, cause="intrinsic_scope",
            trigger=pf.TRIGGER_PLANNING_EXHAUSTED,
            task_id="T1", workflow_id="W1", step_id="S1",
            role_slug="dev", severity=pf.SEVERITY_ELEVATED,
            evidence={"acceptance_item_count": 8})
        conn.commit()
    finally:
        conn.close()

    listed = await client.get(
        "/api/v1/tasks/T1/planning-feedback", headers=auth_headers())
    assert listed.status_code == 200
    body = listed.json()
    assert body["count"] == 1
    assert body["items"][0]["severity"] == pf.SEVERITY_ELEVATED

    changed = await client.post(
        f"/api/v1/planning-feedback/{anomaly_id}/status",
        json={"status": pf.STATUS_ACKNOWLEDGED},
        headers=auth_headers())
    assert changed.status_code == 200
    assert changed.json()["status"] == pf.STATUS_ACKNOWLEDGED
