"""Acceptance baseline (#411): resume-and-retry resets only the failed step."""
from __future__ import annotations

import json

import pytest

pytest.importorskip("anvil.main")

from anvil.db import open_conn  # noqa: E402
from anvil.services import step_failure  # noqa: E402
from anvil.services import workflow as wf_service  # noqa: E402
from anvil.util import now_iso  # noqa: E402
from tests.conftest import (  # noqa: E402
    API,
    human_headers,
    role_payload,
)

RUNTIME = "rt-accept-resume"
ROLE = "accept-resume-role"
TASK_ID = "T-ACC-RETRY"


def _steps(conn, wid: str) -> dict[str, dict]:
    rows = conn.execute(
        "SELECT step_id, status, summary, failure_reason, recovery_count, "
        "next_retry_at FROM workflow_steps WHERE workflow_id=? "
        "ORDER BY step_id", (wid,)).fetchall()
    return {row["step_id"]: dict(row) for row in rows}


async def test_resume_retry_resets_only_the_failed_step(client, app):
    conn = open_conn(app.state.db_path)
    try:
        stamp = now_iso()
        conn.execute(
            "INSERT INTO roles (slug,display_name,home_path,definition_json,"
            "created_at,updated_at,enabled) VALUES (?,?,?,?,?,?,1)",
            (ROLE, ROLE, f"/tmp/{ROLE}",
             json.dumps(role_payload(ROLE, runtime={"id": RUNTIME})),
             stamp, stamp))
        conn.execute(
            "INSERT INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES (?,?, 'in_progress', ?, ?)",
            (TASK_ID, "retry scope", stamp, stamp))
        conn.commit()
        wf = wf_service.create_workflow(conn, TASK_ID, {"steps": [
            {"id": "S1", "title": "approved", "role": ROLE},
            {"id": "S2", "title": "failed", "role": ROLE},
            {"id": "S3", "title": "later", "role": ROLE},
        ]})
        wid = wf["id"]
        conn.execute(
            "UPDATE workflow_steps SET status='approved', summary='done' "
            "WHERE workflow_id=? AND step_id='S1'", (wid,))
        conn.execute(
            "UPDATE workflow_steps SET status='failed', "
            "failure_reason='quota_exhausted', summary='provider limit', "
            "recovery_count=2, next_retry_at='2999-01-01T00:00:00+00:00' "
            "WHERE workflow_id=? AND step_id='S2'", (wid,))
        conn.execute(
            "UPDATE workflow_steps SET status='pending' "
            "WHERE workflow_id=? AND step_id='S3'", (wid,))
        conn.commit()
        step_failure.escalate(
            conn, workflow_id=wid, step_id="S2", task_id=TASK_ID,
            role_slug=ROLE, reason="stalled", runtime_id=RUNTIME)
        conn.commit()
    finally:
        conn.close()

    response = await client.post(
        f"{API}/control/runtime-circuits/{RUNTIME}/resume",
        headers=human_headers(),
        json={
            "reason": "provider recovered",
            "retry": {"workflow_id": wid, "step_id": "S2"},
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["resumed"] is True
    assert body["retry"] == {
        "requested": True,
        "retried": True,
        "workflow_id": wid,
        "step_id": "S2",
    }

    conn = open_conn(app.state.db_path)
    try:
        steps = _steps(conn, wid)
        assert steps["S1"]["status"] == "approved"
        assert steps["S1"]["summary"] == "done"
        assert steps["S2"]["status"] == "pending"
        assert steps["S2"]["summary"] is None
        assert steps["S2"]["recovery_count"] == 0
        assert steps["S2"]["next_retry_at"] is None
        assert steps["S3"]["status"] == "pending"
        card = conn.execute(
            "SELECT state FROM human_todos WHERE source='step_failure'"
        ).fetchone()
        assert card is not None and card["state"] == "resolved"
    finally:
        conn.close()
