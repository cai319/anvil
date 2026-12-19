"""#509: retry/resume API preflight, 409 termination and auto-remediation."""
from __future__ import annotations

import json

import pytest

pytest.importorskip("anvil.main")

from anvil.db import open_conn  # noqa: E402
from anvil.services import human_todos  # noqa: E402
from anvil.services import step_failure  # noqa: E402
from anvil.services import workflow as wf_service  # noqa: E402
from anvil.services import workflow_state  # noqa: E402
from anvil.util import now_iso  # noqa: E402
from tests.conftest import (  # noqa: E402
    API, human_headers, role_payload,
)

RUNTIME = "rt-retry-triage"
TASK_ID = "T-RETRY-TRIAGE"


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


def _seed_failed_verify(app, *, terminal_status: str | None = None,
                        with_card: bool = False,
                        with_incident: bool = False) -> str:
    conn = open_conn(app.state.db_path)
    try:
        stamp = now_iso()
        for slug in ("dev", "qa"):
            conn.execute(
                "INSERT OR IGNORE INTO roles (slug,display_name,home_path,"
                "definition_json,created_at,updated_at,enabled) "
                "VALUES (?,?,?,?,?,?,1)",
                (slug, slug, f"/tmp/{slug}",
                 json.dumps(role_payload(slug, runtime={"id": RUNTIME})),
                 stamp, stamp))
        conn.execute(
            "INSERT OR IGNORE INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES (?,?, 'in_progress',?,?)",
            (TASK_ID, "retry triage", stamp, stamp))
        conn.commit()
        wf = wf_service.create_workflow(
            conn, TASK_ID, _legacy_two_upstream(),
            enforce_evidence_contracts=False)
        wid = wf["id"]
        for sid in ("A", "B"):
            workflow_state.transition_step(
                conn, wid, sid, "approved", from_statuses=("pending",),
                fields={"ended_at": stamp, "summary": f"完成 {sid}"}, now=stamp)
        workflow_state.transition_step(
            conn, wid, "V", "running", from_statuses=("pending",),
            fields={"started_at": stamp}, now=stamp)
        workflow_state.transition_step(
            conn, wid, "V", "failed", from_statuses=("running",),
            fields={"ended_at": stamp, "failure_reason": "context_input_missing",
                    "summary": "agent_evidence, candidate_version"}, now=stamp)
        if with_card:
            step_failure.escalate(
                conn, workflow_id=wid, step_id="V", task_id=TASK_ID,
                role_slug="qa", reason="agent_evidence missing",
                failure_class="context_input_missing", runtime_id=RUNTIME)
        if with_incident:
            conn.execute(
                "INSERT INTO runtime_quota_incidents (runtime_id, state, "
                "incident_started_at, open_until, failure_class, run_id, "
                "task_id, created_at, updated_at) VALUES "
                "(?, 'open', ?, '2999-01-01T00:00:00+00:00', "
                "'quota_exhausted', 'R-QUOTA', ?, ?, ?)",
                (RUNTIME, stamp, TASK_ID, stamp, stamp))
        if terminal_status == "workflow":
            conn.execute("UPDATE workflows SET status='terminated' WHERE id=?",
                         (wid,))
        elif terminal_status == "task":
            conn.execute("UPDATE tasks SET status='done' WHERE id=?",
                         (TASK_ID,))
        conn.commit()
        return wid
    finally:
        conn.close()


async def test_retry_step_api_auto_remediates_context_missing(client, app):
    wid = _seed_failed_verify(app, with_card=True)

    r = await client.post(
        f"{API}/workflows/{wid}/steps/V/retry", headers=human_headers())

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["retried"] is False
    auto = body["auto_remediation"]
    assert set(auto["target_slice_ids"]) == {"A", "B"}
    assert auto["strategy"] == "evidence_remediation"
    assert auto["round"] == 1
    assert "next_at" in auto

    conn = open_conn(app.state.db_path)
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM runs WHERE workflow_id=? AND step_id='V'",
            (wid,)).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM evidence_remediations WHERE workflow_id=?",
            (wid,)).fetchone()[0] == 1
        card = human_todos.get(
            conn, ("workflow_step", f"{wid}:V", "escalate"))
        assert card is not None and card.state.value == "open"
    finally:
        conn.close()


@pytest.mark.parametrize("terminal", ["workflow", "task"])
async def test_retry_step_api_returns_409_when_terminated(client, app, terminal):
    wid = _seed_failed_verify(
        app, terminal_status=terminal, with_card=True)

    r = await client.post(
        f"{API}/workflows/{wid}/steps/V/retry", headers=human_headers())

    assert r.status_code == 409, r.text
    conn = open_conn(app.state.db_path)
    try:
        card = human_todos.get(
            conn, ("workflow_step", f"{wid}:V", "escalate"))
        assert card is not None and card.state.value == "open"
        assert conn.execute(
            "SELECT status FROM workflow_steps WHERE workflow_id=? AND "
            "step_id='V'", (wid,)).fetchone()["status"] == "failed"
    finally:
        conn.close()


async def test_resume_runtime_api_auto_remediates_context_missing_retry(
        client, app):
    wid = _seed_failed_verify(app, with_incident=True)

    r = await client.post(
        f"{API}/control/runtime-circuits/{RUNTIME}/resume",
        json={"reason": "manual resume",
              "retry": {"workflow_id": wid, "step_id": "V"}},
        headers=human_headers())

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["resumed"] is True
    retry = body["retry"]
    assert retry["requested"] is True
    assert retry["retried"] is False
    auto = retry["auto_remediation"]
    assert set(auto["target_slice_ids"]) == {"A", "B"}
    assert auto["strategy"] == "evidence_remediation"
    assert auto["round"] == 1

    conn = open_conn(app.state.db_path)
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM runs WHERE workflow_id=? AND step_id='V'",
            (wid,)).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM evidence_remediations WHERE workflow_id=?",
            (wid,)).fetchone()[0] == 1
    finally:
        conn.close()


@pytest.mark.parametrize("terminal", ["workflow", "task"])
async def test_resume_runtime_api_returns_409_when_retry_target_terminated(
        client, app, terminal):
    wid = _seed_failed_verify(
        app, terminal_status=terminal, with_card=True, with_incident=True)

    r = await client.post(
        f"{API}/control/runtime-circuits/{RUNTIME}/resume",
        json={"reason": "manual resume",
              "retry": {"workflow_id": wid, "step_id": "V"}},
        headers=human_headers())

    assert r.status_code == 409, r.text
    conn = open_conn(app.state.db_path)
    try:
        card = human_todos.get(
            conn, ("workflow_step", f"{wid}:V", "escalate"))
        assert card is not None and card.state.value == "open"
        incident = conn.execute(
            "SELECT state FROM runtime_quota_incidents WHERE runtime_id=?",
            (RUNTIME,)).fetchone()
        assert incident is not None and incident["state"] == "open"
        assert conn.execute(
            "SELECT COUNT(*) FROM dispatch_circuit_resets "
            "WHERE scope='runtime' AND scope_key=?",
            (RUNTIME,)).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM evidence_remediations WHERE workflow_id=?",
            (wid,)).fetchone()[0] == 0
    finally:
        conn.close()
