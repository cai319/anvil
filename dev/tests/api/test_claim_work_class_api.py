"""#306: the HTTP claim error carries the same structured facts as the alert."""
from __future__ import annotations

from tests.conftest import (
    API, auth_headers, role_payload, runtime_payload, task_payload,  # noqa: E402
)


async def _seed(client):
    await client.post(f"{API}/runtimes", json=runtime_payload())
    await client.post(f"{API}/roles", json=role_payload())


async def _task(client, id_: str):
    return await client.post(
        f"{API}/tasks", json=task_payload(id_=id_), headers=auth_headers())


def _insert_running_run(app, run_id: str, task_id: str, role: str = "qa-role"):
    from anvil.db import open_conn
    conn = open_conn(app.state.db_path)
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
        "VALUES (?,?,?,'running',?)",
        (run_id, role, task_id, "2026-01-01T00:00:00+00:00"))
    conn.commit()
    conn.close()


async def test_claim_denial_returns_structured_facts(client, app):
    await _seed(client)
    await _task(client, "T-ACTIVE-1")
    await _task(client, "T-ACTIVE-2")
    await _task(client, "T-EXEC")
    await _task(client, "T-CLOSE")
    # Saturate the role execution cap (max_parallel 2).
    _insert_running_run(app, "R-ACTIVE-1", "T-ACTIVE-1")
    _insert_running_run(app, "R-ACTIVE-2", "T-ACTIVE-2")

    denied = await client.post(
        f"{API}/tasks/T-EXEC/claim", json={}, headers=auth_headers())

    assert denied.status_code == 409
    facts = denied.json()["detail"]
    assert facts["work_class"] == "execution"
    assert facts["pool"] == "role"
    assert facts["pool_name"] == "role:qa-role"
    assert facts["current"] == 2
    assert facts["limit"] == 2
    assert facts["occupants"] == {
        "roles": ["qa-role"], "runtimes": ["claude-code"]}
    assert "concurrency limit" in facts["message"]

    allowed = await client.post(
        f"{API}/tasks/T-CLOSE/claim", json={"work_class": "closeout"},
        headers=auth_headers())

    assert allowed.status_code == 200
    assert allowed.json()["assignee"] == "qa-role"


async def test_claim_without_work_class_still_works_when_pool_is_free(client):
    await _seed(client)
    await _task(client, "T-FREE")

    response = await client.post(
        f"{API}/tasks/T-FREE/claim", json={"paths": ["src/**"]},
        headers=auth_headers())

    assert response.status_code == 200
    assert response.json()["assignee"] == "qa-role"


async def test_invalid_work_class_is_a_validation_error(client):
    await _seed(client)
    await _task(client, "T-INVALID")

    response = await client.post(
        f"{API}/tasks/T-INVALID/claim", json={"work_class": "overtime"},
        headers=auth_headers())

    assert response.status_code == 422
