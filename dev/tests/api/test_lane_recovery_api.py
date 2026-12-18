"""#469: read models/API expose Blocked(reason) for Lane barrier/retry."""
from __future__ import annotations

import pytest

pytest.importorskip("anvil.main")

from anvil.db import open_conn  # noqa: E402
from anvil.services import workflow_state  # noqa: E402
from tests.conftest import (  # noqa: E402
    API, auth_headers, role_payload, runtime_payload, task_payload,
)

from tests.api.conftest import (  # noqa: E402
    create_workflow as _create_workflow,
)

LOOP = {
    "steps": [{
        "id": "deliver",
        "title": "交付循环",
        "loop": {
            "concurrency": "parallel",
            "cycles": [
                {"key": "C1", "title": "C1", "blocked_by": []},
                {"key": "C2", "title": "C2", "blocked_by": []},
                {"key": "C3", "title": "C3", "blocked_by": []},
            ],
            "body": [
                {"id": "implement", "title": "实现", "role": "developer"},
                {"id": "verify", "title": "验证", "role": "tester",
                 "depends_on": ["implement"]},
            ],
        },
    }],
}


async def _seed(client):
    await client.post(f"{API}/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    for slug in ("developer", "tester"):
        await client.post(f"{API}/roles", json=role_payload(slug),
                          headers=auth_headers())
    await client.post(f"{API}/tasks", json=task_payload(id="T-LANE"),
                      headers=auth_headers())


@pytest.mark.asyncio
async def test_workflow_read_models_expose_blocked_reasons(client, app):
    await _seed(client)
    wf = _create_workflow(app, "T-LANE", LOOP)
    wid = wf["id"]
    conn = open_conn(app.state.db_path)
    try:
        for sid in ("deliver.C1.implement", "deliver.C1.verify"):
            workflow_state.transition_step(
                conn, wid, sid, "approved", from_statuses=("pending",))
        workflow_state.update_step_fields(conn, wid, "deliver.C2.implement", {
            "recovery_count": 1,
            "failure_reason": "agent_exit_1",
            "next_retry_at": "2999-01-01T00:00:00+00:00",
        })
        conn.commit()
    finally:
        conn.close()

    r = await client.get(f"{API}/workflows/{wid}", headers=auth_headers())
    assert r.status_code == 200, r.text
    steps = {step["step_id"]: step for step in r.json()["steps"]}
    assert steps["deliver.C2.implement"]["blocked_reason"] == "retry_backoff"
    assert steps["deliver.C2.verify"]["blocked_reason"] == "failed_dependency"
    assert steps["deliver.C3.implement"]["blocked_reason"] == "lane_barrier"
    assert steps["deliver.C3.implement"]["blocked"]["reason"] == "lane_barrier"
    assert steps["deliver.C3.implement"]["ready"] is False

    diag = r.json()["dispatch"]["pending"]
    by_step = {item["step_id"]: item for item in diag}
    assert by_step["deliver.C3.implement"]["blocked_reason"] == "lane_barrier"

    r = await client.get(
        f"{API}/workflows/{wid}/execution-slices", headers=auth_headers())
    assert r.status_code == 200, r.text
    slices = {row["slice_id"]: row for row in r.json()["slices"]}
    assert slices["deliver.C3.implement"]["blocked_reason"] == "lane_barrier"
    assert slices["deliver.C2.implement"]["blocked_reason"] == "retry_backoff"

    r = await client.get(
        f"{API}/workflows/{wid}/slices", headers=auth_headers())
    assert r.status_code == 200, r.text
    legacy = {row["slice_id"]: row for row in r.json()["slices"]}
    assert legacy["deliver.C3.implement"]["blocked_reason"] == "lane_barrier"
    assert legacy["deliver.C2.implement"]["blocked_reason"] == "retry_backoff"

    r = await client.get(
        f"{API}/tasks/T-LANE/workflow/summary", headers=auth_headers())
    assert r.status_code == 200, r.text
    summary_steps = {step["step_id"]: step for step in r.json()["steps"]}
    assert summary_steps["deliver.C3.implement"]["blocked_reason"] == "lane_barrier"
