"""v1.8x #218: flat Slice instantiation and lifecycle mirror."""
from __future__ import annotations

import pytest

from anvil.db import connect
from anvil.services import workflow as wf_service
from anvil.util import now_iso
from tests.conftest import advance_workflow


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "flat.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','flat','todo',?,?)", (now, now))
    c.commit()
    yield c
    c.close()


def _shadow(conn, wid):
    return conn.execute(
        "SELECT * FROM workflow_slices WHERE workflow_id=? AND slice_kind='flat'",
        (wid,)).fetchone()


def test_flat_step_has_no_cycle_and_follows_status(conn):
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [{"id": "S1", "title": "flat", "role": "developer"}],
    })
    row = _shadow(conn, wf["id"])
    assert row is not None
    assert row["slice_id"] == "S1"
    assert row["step_id"] == "S1"
    assert row["cycle_id"] is None
    assert row["logical_step_id"] is None
    assert row["is_entry_slice"] == 0

    assert advance_workflow(conn, wf) == ["S1"]
    row = _shadow(conn, wf["id"])
    assert row["status"] == "running"

    wf = wf_service.submit_step(conn, wf["id"], "S1", "developer", "done")
    row = _shadow(conn, wf["id"])
    assert row["status"] in ("submitted", "approved", "done")
    assert row["run_id"]


@pytest.mark.asyncio
async def test_flat_slice_api(client, app):
    from tests.conftest import auth_headers, role_payload, runtime_payload, task_payload
    from tests.api.conftest import create_workflow

    await client.post("/api/v1/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    await client.post("/api/v1/roles", json=role_payload("developer"),
                      headers=auth_headers())
    await client.post("/api/v1/tasks",
                      json=task_payload(id="T-FLAT", assignees=["developer"]),
                      headers=auth_headers())
    wf = create_workflow(app, "T-FLAT", {
        "steps": [{"id": "S1", "title": "flat", "role": "developer"}],
    })
    r = await client.get(
        f"/api/v1/workflows/{wf['id']}/flat-slices", headers=auth_headers())
    assert r.status_code == 200, r.text
    slices = r.json()["slices"]
    assert len(slices) == 1
    assert slices[0]["slice_id"] == "S1"
    assert slices[0]["cycle_id"] is None
