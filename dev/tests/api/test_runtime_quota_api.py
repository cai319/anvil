"""#308: runtime quota circuit status + manual resume HTTP surface."""
from __future__ import annotations

import json

import pytest

pytest.importorskip("anvil.main")
from anvil.db import open_conn  # noqa: E402
from anvil.util import now_iso  # noqa: E402
from tests.conftest import (  # noqa: E402
    API, auth_headers, human_headers, role_payload,
)

RUNTIME = "rt-quota-api"
ROLE = "quota-role"


def _seed(app, *, failure_class="quota_exhausted", task_id="T-QUOTA"):
    conn = open_conn(app.state.db_path)
    try:
        stamp = now_iso()
        conn.execute(
            "INSERT OR IGNORE INTO roles "
            "(slug,display_name,home_path,definition_json,created_at,updated_at,enabled) "
            "VALUES (?,?,?,?,?,?,1)",
            (ROLE, ROLE, f"/tmp/{ROLE}",
             json.dumps(role_payload(ROLE, runtime={"id": RUNTIME})),
             stamp, stamp))
        conn.execute(
            "INSERT OR IGNORE INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES (?,?, 'todo',?,?)", (task_id, "quota probe", stamp, stamp))
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, failure_class, "
            "failure_log_tail_ref, started_at, ended_at) "
            "VALUES (?,?,?,'failed',?,?,?,?)",
            (f"{task_id}-R0", ROLE, task_id, failure_class,
             json.dumps({"kind": "run_log", "run_id": f"{task_id}-R0",
                         "url": f"/runs/{task_id}-R0/log"}),
             stamp, stamp))
        conn.commit()
    finally:
        conn.close()


async def test_runtime_circuit_status_and_manual_resume(client, app):
    _seed(app)

    r = await client.get(
        f"{API}/control/runtime-circuits", headers=human_headers())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["enforced"] is False
    entry = next(c for c in body["circuits"] if c["scope_key"] == RUNTIME)
    assert entry["state"] == "open"
    assert entry["scope"] == "runtime"
    assert entry["failure_class"] == "quota_exhausted"
    assert entry["opened_at"] and entry["open_until"]
    assert entry["log_tail_ref"]["run_id"] == "T-QUOTA-R0"

    # The existing decision surface stays additive/working.
    decision = await client.get(
        f"{API}/control/dispatch-decision",
        params={"task_id": "T-QUOTA", "role": ROLE},
        headers=human_headers())
    assert decision.status_code == 200, decision.text
    assert decision.json()["outcome"] == "paused_by_quota"

    resume = await client.post(
        f"{API}/control/runtime-circuits/{RUNTIME}/resume",
        json={"reason": "provider recovered"}, headers=human_headers())
    assert resume.status_code == 200, resume.text
    reset = resume.json()
    assert reset["scope"] == "runtime"
    assert reset["scope_key"] == RUNTIME
    assert reset["resumed"] is True
    assert reset["cleared_by"] == "human"
    assert reset["reason"] == "provider recovered"

    after = await client.get(
        f"{API}/control/runtime-circuits", headers=human_headers())
    entry = next(c for c in after.json()["circuits"]
                 if c["scope_key"] == RUNTIME)
    assert entry["state"] == "closed"

    decision = await client.get(
        f"{API}/control/dispatch-decision",
        params={"task_id": "T-QUOTA", "role": ROLE},
        headers=human_headers())
    assert decision.json()["outcome"] == "allow"


async def _seed_failed_step(app, *, status="failed"):
    from anvil.services import workflow as wf_service

    conn = open_conn(app.state.db_path)
    try:
        wf = wf_service.create_workflow(
            conn, "T-QUOTA",
            {"steps": [{"id": "S1", "title": "x", "role": ROLE}]})
        conn.execute(
            "UPDATE workflow_steps SET status=?, failure_reason='step_stalled' "
            "WHERE workflow_id=? AND step_id='S1'", (status, wf["id"]))
        conn.commit()
        return wf["id"]
    finally:
        conn.close()


def _step_row(app, wid):
    conn = open_conn(app.state.db_path)
    try:
        return dict(conn.execute(
            "SELECT status, failure_reason FROM workflow_steps "
            "WHERE workflow_id=? AND step_id='S1'", (wid,)).fetchone())
    finally:
        conn.close()


async def test_manual_resume_can_retry_the_failed_step(client, app):
    """P3: resume-and-retry clears the circuit and re-queues the failed step."""
    _seed(app)
    wid = await _seed_failed_step(app, status="failed")
    from anvil.services import step_failure

    conn = open_conn(app.state.db_path)
    try:
        step_failure.escalate(
            conn, workflow_id=wid, step_id="S1", task_id="T-QUOTA",
            role_slug=ROLE, reason="stalled", runtime_id=RUNTIME)
        conn.commit()
    finally:
        conn.close()

    r = await client.post(
        f"{API}/control/runtime-circuits/{RUNTIME}/resume",
        json={"reason": "provider recovered",
              "retry": {"workflow_id": wid, "step_id": "S1"}},
        headers=human_headers())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["resumed"] is True
    assert body["retry"]["requested"] is True
    assert body["retry"]["retried"] is True
    assert _step_row(app, wid)["status"] == "pending"
    # The step_failure inbox card is closed once the human retries the step.
    conn = open_conn(app.state.db_path)
    try:
        state = conn.execute(
            "SELECT state FROM human_todos WHERE source='step_failure'").fetchone()
    finally:
        conn.close()
    assert state["state"] == "resolved"


async def test_retry_is_a_noop_for_a_non_failed_step(client, app):
    _seed(app)
    wid = await _seed_failed_step(app, status="running")

    r = await client.post(
        f"{API}/control/runtime-circuits/{RUNTIME}/resume",
        json={"retry": {"workflow_id": wid, "step_id": "S1"}},
        headers=human_headers())
    assert r.status_code == 200, r.text
    assert r.json()["retry"]["retried"] is False
    assert _step_row(app, wid)["status"] == "running"


async def test_manual_resume_unknown_runtime_is_404(client):
    r = await client.post(
        f"{API}/control/runtime-circuits/no-such-runtime/resume",
        json={}, headers=human_headers())
    assert r.status_code == 404


async def test_manual_resume_requires_human(client, app):
    _seed(app)
    r = await client.post(
        f"{API}/control/runtime-circuits/{RUNTIME}/resume",
        json={}, headers=auth_headers("dev-role"))
    assert r.status_code == 403
