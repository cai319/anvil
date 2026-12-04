"""v1.8x #234: canonical sandbox fields in the PoC/check job APIs."""
from __future__ import annotations

import pytest

from tests.conftest import API, human_headers, task_payload

CHECK = {
    "task_id": "T-COORD",
    "network": "none",
    "check": {
        "id": "c1",
        "kind": "test",
        "cmd": "pytest -q --junit-xml=/out/junit.xml",
        "junit": ["junit.xml"],
    },
}

POC = {
    "network": "none",
    "phases": {"run": [{"name": "poc", "cmd": "./poc"}]},
    "artifacts": [{"path": "out/**"}],
}

COORD_FIELDS = (
    "workflow_id", "slice_id", "cycle_id", "loop_item_id", "run_id", "attempt_id",
)


@pytest.mark.asyncio
async def test_poc_job_api_exposes_canonical_tier_and_poc_job_id(
        client, monkeypatch):
    from anvil.services import sandbox

    monkeypatch.setattr(sandbox, "strict_available", lambda: (True, "ready"))
    r = await client.post(f"{API}/poc-jobs", json=POC, headers=human_headers())
    assert r.status_code == 201
    job = r.json()
    assert job["sandbox_tier"] == "strict"
    assert job["tier"] == "strict"
    assert job["poc_job_id"] == job["id"]
    for field in COORD_FIELDS:
        assert field in job

    detail = await client.get(
        f"{API}/poc-jobs/{job['id']}", headers=human_headers())
    assert detail.status_code == 200
    assert detail.json()["poc_job_id"] == job["id"]


@pytest.mark.asyncio
async def test_check_job_api_exposes_canonical_tier_and_coordinate_fields(
        client, app):
    from anvil.db import open_conn
    from anvil.services import roles as roles_service
    conn = open_conn(app.state.db_path)
    try:
        roles_service.create(conn, slug="pm", display_name="pm", definition={})
    finally:
        conn.close()
    created = await client.post(
        f"{API}/tasks",
        json=task_payload(id_="T-COORD", assignees=["pm"]),
        headers=human_headers())
    assert created.status_code == 201
    r = await client.post(
        f"{API}/check-jobs", json=CHECK, headers=human_headers())
    assert r.status_code == 201
    job = r.json()
    assert job["sandbox_tier"] == "standard"
    assert job["tier"] == "standard"
    assert job["poc_job_id"] is None
    for field in COORD_FIELDS:
        assert field in job
