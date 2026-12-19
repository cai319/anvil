"""v1.8x #218: flat Slice instantiation and lifecycle mirror."""
from __future__ import annotations

import pytest

from anvil.db import connect
from anvil.services import slice_state
from anvil.services import workflow as wf_service
from anvil.services import workflow_state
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


def test_sync_rebuilds_a_missing_canonical_slice(conn):
    """A legacy workflow with no Slice row gets its mirror rebuilt on write."""
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [{"id": "S1", "title": "flat", "role": "developer"}],
    })
    conn.execute(
        "DELETE FROM workflow_slices WHERE workflow_id=?", (wf["id"],))
    conn.commit()

    assert workflow_state.transition_step(
        conn, wf["id"], "S1", "running", from_statuses=("pending",))
    row = _shadow(conn, wf["id"])
    assert row is not None
    assert row["status"] == "running"


def test_sync_mirrors_decisions_and_other_slice_kinds(conn):
    """Lifecycle mirroring is not limited to flat/loop rows."""
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [{"id": "S1", "title": "decide", "role": "lead"}],
    })
    conn.execute(
        "UPDATE workflow_slices SET slice_kind='decision_gate' "
        "WHERE workflow_id=? AND slice_id='S1'", (wf["id"],))
    conn.commit()

    assert workflow_state.transition_step(
        conn, wf["id"], "S1", "running", from_statuses=("pending",))
    row = conn.execute(
        "SELECT status FROM workflow_slices WHERE workflow_id=? "
        "AND slice_id='S1'", (wf["id"],)).fetchone()
    assert row["status"] == "running"


def test_readiness_repairs_stale_slice_before_reading(conn):
    """A raw step write is reconciled into the canonical row, not bypassed."""
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [{"id": "S1", "title": "flat", "role": "developer"}],
    })
    conn.execute(
        "UPDATE workflow_steps SET status='approved' "
        "WHERE workflow_id=? AND step_id='S1'", (wf["id"],))
    conn.commit()

    statuses = slice_state.readiness_statuses(conn, wf["id"])
    assert statuses == [{"step_id": "S1", "status": "approved"}]
    row = _shadow(conn, wf["id"])
    assert row["status"] == "approved"


def test_progress_does_not_fall_back_to_steps_when_slices_exist(conn):
    """Canonical Slice rows remain the read source once they exist.

    #474 flipped the relationship: raw legacy step writes are mirrored into
    workflow_slices by the compatibility trigger, so the canonical row is the
    single read fact even after the compatibility projection is removed.
    """
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [{"id": "S1", "title": "flat", "role": "developer"}],
    })
    conn.execute(
        "UPDATE workflow_steps SET status='approved' "
        "WHERE workflow_id=? AND step_id='S1'", (wf["id"],))
    conn.commit()

    progress = slice_state.progress_for(conn, wf["id"], ["approved"])
    assert progress == {
        "done_count": 1, "ever_done_count": 1, "total_count": 1,
        "rework_in_progress_count": 0, "aggregate_status": "approved",
    }
    conn.execute("DELETE FROM workflow_steps WHERE workflow_id=?", (wf["id"],))
    conn.commit()
    assert slice_state.progress_for(conn, wf["id"], ["pending"]) == progress


def test_batched_summaries_match_per_workflow_summary(conn):
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [{"id": "S1", "title": "flat", "role": "developer"}],
    })
    assert slice_state.summaries(conn, [wf["id"]]) == {
        wf["id"]: slice_state.summary(conn, wf["id"]),
    }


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
