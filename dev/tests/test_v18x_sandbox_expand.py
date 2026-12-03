"""v1.8x #234: sandbox job canonical tier, typed PoC id and coordinates.

``sandbox_tier`` is the canonical field (``tier`` stays readable for the v1.7x
compatibility window). ``poc_job_id`` is a typed view of a PoC job. Jobs also
carry workflow/slice/cycle/loop/run/attempt coordinates where applicable.
"""
from __future__ import annotations

import pytest

from anvil.db import connect
from anvil.db.v18x_expand import ensure_execution_expand
from anvil.db.v18x_sandbox import ensure_sandbox_expand
from anvil.services import sandbox, tasks as tasks_service
from anvil.util import now_iso

CHECK = {
    "task_id": "T1",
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
}


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "t.db"))
    yield c
    c.close()


def test_ensure_adds_coordinate_columns_and_backfills_sandbox_tier(conn):
    now = now_iso()
    conn.execute(
        "INSERT INTO sandbox_jobs (id, kind, created_by, tier, spec_json, "
        "spec_hash, created_at, updated_at) "
        "VALUES ('poc_legacy','poc','human','strict','{}','h',?,?)", (now, now))
    # Simulate a row written before the canonical column was backfilled.
    conn.execute("UPDATE sandbox_jobs SET sandbox_tier='' WHERE id='poc_legacy'")

    ensure_sandbox_expand(conn)
    ensure_sandbox_expand(conn)  # idempotent

    columns = {row[1] for row in conn.execute("PRAGMA table_info(sandbox_jobs)")}
    assert {
        "sandbox_tier", "workflow_id", "slice_id", "cycle_id",
        "loop_item_id", "run_id", "attempt_id",
    } <= columns
    row = conn.execute(
        "SELECT tier, sandbox_tier FROM sandbox_jobs WHERE id='poc_legacy'"
    ).fetchone()
    assert row["tier"] == "strict"  # legacy read stays intact
    assert row["sandbox_tier"] == "strict"


def test_poc_job_exposes_canonical_tier_and_typed_poc_id(conn, monkeypatch):
    monkeypatch.setattr(sandbox, "strict_available", lambda: (True, "ready"))
    job = sandbox.create_job(
        conn, spec_raw=dict(POC), actor_role="human", actor_is_human=True)
    assert job["sandbox_tier"] == "strict"
    assert job["tier"] == "strict"  # additive legacy alias
    assert job["poc_job_id"] == job["id"]
    assert job["workflow_id"] is None and job["slice_id"] is None


def test_check_job_has_no_poc_id_and_standard_tier(conn):
    tasks_service.create(conn, id="T1", title="t")
    job = sandbox.create_job(
        conn, spec_raw=dict(CHECK), actor_role="human", actor_is_human=True,
        kind="check", check_available=False)
    assert job["sandbox_tier"] == "standard"
    assert job["tier"] == "standard"
    assert job["poc_job_id"] is None


def test_check_job_carries_explicit_coordinates(conn):
    tasks_service.create(conn, id="T1", title="t")
    job = sandbox.create_job(
        conn,
        spec_raw={
            **CHECK,
            "workflow_id": "W1",
            "slice_id": "S1",
            "cycle_id": "C1",
            "loop_item_id": "L1",
            "run_id": "R1",
            "attempt_id": "R1",
        },
        actor_role="human", actor_is_human=True, kind="check",
        check_available=False)
    assert job["workflow_id"] == "W1"
    assert job["slice_id"] == "S1"
    assert job["cycle_id"] == "C1"
    assert job["loop_item_id"] == "L1"
    assert job["run_id"] == "R1"
    assert job["attempt_id"] == "R1"


def test_slice_check_resolves_cycle_and_loop_from_shadow(conn):
    tasks_service.create(conn, id="T1", title="t")
    ensure_execution_expand(conn)
    now = now_iso()
    conn.execute(
        "INSERT INTO workflow_slices "
        "(id, workflow_id, slice_id, step_id, logical_step_id, cycle_id, "
        " loop_item_id, slice_kind, title, role_slug, created_at, updated_at) "
        "VALUES ('wfs_1','W1','S1','S1','logical','C1','L1','loop_slice',"
        "'slice','developer',?,?)", (now, now))
    conn.commit()
    spec = {
        "acceptance": [{
            "id": "a1",
            "kind": "command",
            "criterion": "true exits 0",
            "verification": {"cmd": "true", "exit_code": 1},
        }],
    }
    jobs = sandbox.create_slice_checks(
        conn, task_id="T1", step_id="S1", slice_key="C1", spec=spec,
        workflow_id="W1", run_id="R1", actor_role="lead")
    assert jobs
    job = jobs[0]
    assert job["workflow_id"] == "W1"
    assert job["slice_id"] == "S1"
    assert job["cycle_id"] == "C1"
    assert job["loop_item_id"] == "L1"
    assert job["run_id"] == "R1"
    assert job["attempt_id"] == "R1"
