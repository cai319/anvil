"""Ticket #497: multi-active, failed/retrying and Lane-queued Cycle attention.

Public seams: the slices read model API, the canonical execution read model API
and the existing Slice state writer used to arrange failure/recovery facts.
"""
from __future__ import annotations

import pytest

pytest.importorskip("anvil.main")

from anvil.db import open_conn  # noqa: E402
from anvil.services import workflow_state  # noqa: E402
from tests.conftest import (  # noqa: E402
    API, auth_headers, role_payload, runtime_payload, task_payload,
)

from tests.api.conftest import create_workflow as _create_workflow  # noqa: E402


def _loop_definition(concurrency: str = "serial") -> dict:
    """Three independent cycles: legacy concurrency=serial, real DAG parallel."""
    return {
        "schema_version": 2,
        "steps": [{
            "id": "deliver",
            "title": "交付循环",
            "loop": {
                "kind": "delivery",
                "concurrency": concurrency,
                "roles": {"implement": "developer", "verify": "tester"},
                "cycles": [
                    {"key": "C1", "title": "C1", "blocked_by": [],
                     "delivers": ["d1"], "acceptance": ["a1"]},
                    {"key": "C2", "title": "C2", "blocked_by": [],
                     "delivers": ["d2"], "acceptance": ["a2"]},
                    {"key": "C3", "title": "C3", "blocked_by": [],
                     "delivers": ["d3"], "acceptance": ["a3"]},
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
    await client.post(f"{API}/tasks", json=task_payload(id="T-ATTN"),
                      headers=auth_headers())


def _slices(client, wid: str):
    return client.get(f"{API}/workflows/{wid}/slices", headers=auth_headers())


def _by_key(rows, key="cycle_key"):
    return {row[key]: row for row in rows}


def _mark_failed(conn, wid: str, sid: str):
    assert workflow_state.transition_step(
        conn, wid, sid, "failed", from_statuses=("pending",),
        fields={"failure_reason": "agent_exit_1", "recovery_count": 5,
                "next_retry_at": None})
    conn.commit()


def _mark_running(conn, wid: str, sid: str):
    assert workflow_state.transition_step(
        conn, wid, sid, "running", from_statuses=("pending",))
    conn.commit()


def _mark_approved(conn, wid: str, sid: str, *, from_status: str):
    assert workflow_state.transition_step(
        conn, wid, sid, "approved", from_statuses=(from_status,),
        fields={"failure_reason": None, "next_retry_at": None})
    conn.commit()


@pytest.mark.asyncio
async def test_failed_cycle_and_same_lane_queued_cycles_expose_predecessors(
        client, app):
    await _seed(client)
    wf = _create_workflow(app, "T-ATTN", _loop_definition())
    wid = wf["id"]
    conn = open_conn(app.state.db_path)
    try:
        _mark_failed(conn, wid, "deliver.C1.implement")
    finally:
        conn.close()

    r = await _slices(client, wid)
    assert r.status_code == 200, r.text
    body = r.json()

    cycles = _by_key(body["cycles"])
    c1, c2, c3 = cycles["C1"], cycles["C2"], cycles["C3"]

    assert c1["attention"] is True
    assert c1["attention_kind"] == "failed"
    assert c1["failed"] is True
    assert c1["failed_slice_count"] == 1
    assert c1["failed_slice_ids"] == ["deliver.C1.implement"]
    assert "failed" in c1["attention_states"]

    for cycle in (c2, c3):
        assert cycle["attention"] is True
        assert cycle["attention_kind"] == "lane_queued"
        assert cycle["lane_queued"] is True
        assert cycle["lane_queued_slice_count"] >= 1
        assert "lane_queued" in cycle["attention_states"]
        assert cycle["blocked_predecessors"]
        failed_refs = {
            (item["failed_slice_id"], item["failed_cycle_key"])
            for item in cycle["blocked_predecessors"]
        }
        assert ("deliver.C1.implement", "C1") in failed_refs
        assert any(
            item["reason"] in ("lane_barrier", "failed_dependency")
            for item in cycle["blocked_predecessors"]
        )

    slices = {row["slice_id"]: row for row in body["slices"]}
    queued = slices["deliver.C2.implement"]
    assert queued["attention_kind"] == "lane_queued"
    assert queued["failure_state"] is None
    assert queued["blocked_reason"] == "lane_barrier"
    assert queued["blocked_predecessor"]["failed_slice_id"] == "deliver.C1.implement"
    assert queued["blocked_predecessor"]["failed_cycle_key"] == "C1"
    assert queued["blocked_predecessor"]["direct_slice_id"] == "deliver.C1.implement"
    # C3 waits behind C2 in the Lane, which itself waits on the failed C1.
    c3_queued = next(
        item for item in slices.values()
        if item["cycle_key"] == "C3" and item["attention_kind"] == "lane_queued"
    )
    assert c3_queued["blocked_predecessor"]["failed_slice_id"] == "deliver.C1.implement"
    assert c3_queued["blocked_predecessor"]["direct_slice_id"]

    loop = body["loops"][0]
    # Legacy loop.concurrency stays readable, but derived facts prove parallel.
    assert loop["concurrency"] == "serial"
    assert loop["parallel_capable"] is True
    assert loop["failed_cycle_keys"] == ["C1"]
    assert loop["failed_cycle_count"] == 1
    assert set(loop["lane_queued_cycle_keys"]) == {"C2", "C3"}
    assert loop["lane_queued_cycle_count"] == 2
    assert set(loop["attention_cycle_keys"]) == {"C1", "C2", "C3"}
    assert loop["attention_cycle_count"] == 3
    assert loop["active_cycle_keys"] == loop["attention_cycle_keys"]
    assert loop["blocked_predecessors"]

    assert body["attention_cycle_count"] == 3
    assert set(body["attention_cycle_keys"]) == {"C1", "C2", "C3"}
    assert body["active_cycle_keys"] == body["attention_cycle_keys"]
    assert body["failed_cycle_count"] == 1
    assert body["lane_queued_cycle_count"] == 2
    assert body["parallel_capable"] is True


@pytest.mark.asyncio
async def test_lane_barrier_clears_once_failed_predecessor_is_approved(
        client, app):
    await _seed(client)
    wf = _create_workflow(app, "T-ATTN", _loop_definition())
    wid = wf["id"]
    conn = open_conn(app.state.db_path)
    try:
        _mark_failed(conn, wid, "deliver.C1.implement")
    finally:
        conn.close()

    before = (await _slices(client, wid)).json()
    assert before["loops"][0]["lane_queued_cycle_count"] == 2

    conn = open_conn(app.state.db_path)
    try:
        _mark_approved(conn, wid, "deliver.C1.implement", from_status="failed")
    finally:
        conn.close()

    after = (await _slices(client, wid)).json()
    slices = {row["slice_id"]: row for row in after["slices"]}
    c2_implement = slices["deliver.C2.implement"]
    assert c2_implement["status"] == "pending"
    assert c2_implement["ready"] is True
    assert c2_implement["blocked_reason"] is None
    assert c2_implement["blocked_predecessor"] is None
    assert c2_implement["attention_kind"] is None

    cycles = _by_key(after["cycles"])
    assert cycles["C2"]["lane_queued"] is False
    assert cycles["C2"]["ready"] is True
    assert cycles["C2"]["attention_kind"] is None
    assert cycles["C3"]["lane_queued"] is False
    assert after["loops"][0]["lane_queued_cycle_count"] == 0
    assert after["loops"][0]["failed_cycle_count"] == 0
    assert after["loops"][0]["ready_cycle_count"] >= 1


@pytest.mark.asyncio
async def test_retry_backoff_cycle_and_lane_queue_are_attention(client, app):
    await _seed(client)
    wf = _create_workflow(app, "T-ATTN", _loop_definition())
    wid = wf["id"]
    retry_at = "2999-01-01T00:00:00+00:00"
    conn = open_conn(app.state.db_path)
    try:
        assert workflow_state.update_step_fields(
            conn, wid, "deliver.C1.implement", {
                "recovery_count": 2,
                "failure_reason": "agent_exit_1",
                "next_retry_at": retry_at,
            }, from_statuses=("pending",)) == 1
        conn.commit()
    finally:
        conn.close()

    body = (await _slices(client, wid)).json()
    cycles = _by_key(body["cycles"])
    c1 = cycles["C1"]
    assert c1["attention"] is True
    assert c1["attention_kind"] == "retrying"
    assert c1["retrying"] is True
    assert c1["retrying_slice_count"] == 1
    assert c1["next_retry_at"] == retry_at
    assert "retrying" in c1["attention_states"]

    slices = {row["slice_id"]: row for row in body["slices"]}
    retrying = slices["deliver.C1.implement"]
    assert retrying["status"] == "pending"
    assert retrying["failure_state"] == "retrying"
    assert retrying["attention_kind"] == "retrying"
    assert retrying["failure_reason"] == "agent_exit_1"
    assert retrying["recovery_count"] == 2
    assert retrying["next_retry_at"] == retry_at
    assert retrying["blocked_reason"] == "retry_backoff"

    queued = slices["deliver.C2.implement"]
    assert queued["attention_kind"] == "lane_queued"
    assert queued["blocked_predecessor"]["failed_slice_id"] == "deliver.C1.implement"
    assert queued["blocked_predecessor"]["failed_retrying"] is True

    loop = body["loops"][0]
    assert loop["retrying_cycle_keys"] == ["C1"]
    assert loop["retrying_cycle_count"] == 1
    assert set(loop["lane_queued_cycle_keys"]) == {"C2", "C3"}
    assert "C1" in loop["attention_cycle_keys"]


@pytest.mark.asyncio
async def test_multiple_active_and_rework_cycles_are_not_collapsed(client, app):
    await _seed(client)
    wf = _create_workflow(app, "T-ATTN", _loop_definition())
    wid = wf["id"]
    conn = open_conn(app.state.db_path)
    try:
        _mark_running(conn, wid, "deliver.C1.implement")
        # C1 also carries a rework pending Slice with a shared round.
        assert workflow_state.update_step_fields(
            conn, wid, "deliver.C1.verify", {
                "last_cause": "rework_reset",
                "rework_round": 2,
                "rework_count": 1,
                "ever_done": 1,
            }, from_statuses=("pending",)) == 1
        conn.commit()
        _mark_running(conn, wid, "deliver.C2.implement")
    finally:
        conn.close()

    body = (await _slices(client, wid)).json()
    cycles = _by_key(body["cycles"])
    c1, c2 = cycles["C1"], cycles["C2"]

    assert c1["active"] is True
    assert c1["attention"] is True
    assert set(c1["attention_states"]) >= {"rework", "active"}
    assert c1["rework_in_progress"] is True
    assert c1["rework_round"] == 2

    assert c2["active"] is True
    assert c2["attention"] is True
    assert c2["attention_kind"] == "active"

    loop = body["loops"][0]
    assert loop["running_cycle_keys"] == ["C1", "C2"]
    assert loop["running_cycle_count"] == 2
    assert loop["rework_cycle_keys"] == ["C1"]
    assert loop["rework_cycle_count"] == 1
    assert set(loop["attention_cycle_keys"]) == {"C1", "C2"}
    assert loop["attention_cycle_count"] == 2
    assert loop["parallel_capable"] is True
    assert body["running_cycle_count"] == 2
    assert len(body["cycles"]) == 3


@pytest.mark.asyncio
async def test_execution_read_models_expose_attention_and_concurrency_facts(
        client, app):
    await _seed(client)
    wf = _create_workflow(app, "T-ATTN", _loop_definition())
    wid = wf["id"]
    conn = open_conn(app.state.db_path)
    try:
        _mark_failed(conn, wid, "deliver.C1.implement")
    finally:
        conn.close()

    slices_resp = await client.get(
        f"{API}/workflows/{wid}/execution-slices", headers=auth_headers())
    assert slices_resp.status_code == 200, slices_resp.text
    exec_slices = {
        row["slice_id"]: row for row in slices_resp.json()["slices"]
    }
    queued = next(
        row for row in exec_slices.values()
        if row["cycle_key"] == "C2" and row["attention_kind"] == "lane_queued"
    )
    assert queued["blocked_predecessor"]["failed_slice_id"] == "deliver.C1.implement"
    failed_slice = next(
        row for row in exec_slices.values()
        if row["slice_id"] == "deliver.C1.implement"
    )
    assert failed_slice["failure_state"] == "failed"
    assert failed_slice["attention_kind"] == "failed"

    cycles_resp = await client.get(
        f"{API}/workflows/{wid}/cycles", headers=auth_headers())
    assert cycles_resp.status_code == 200, cycles_resp.text
    exec_cycles = _by_key(cycles_resp.json()["cycles"])
    assert exec_cycles["C1"]["attention_kind"] == "failed"
    assert exec_cycles["C1"]["failed_slice_count"] == 1
    assert exec_cycles["C2"]["attention_kind"] == "lane_queued"
    assert exec_cycles["C2"]["blocked_predecessors"]
    assert exec_cycles["C2"]["blocked_predecessors"][0]["failed_slice_id"] == (
        "deliver.C1.implement")

    # Filtered/paginated Slice reads still resolve the failed predecessor.
    c3_cycle_id = exec_cycles["C3"]["cycle_id"]
    filtered = await client.get(
        f"{API}/workflows/{wid}/execution-slices?cycle_id={c3_cycle_id}",
        headers=auth_headers())
    assert filtered.status_code == 200, filtered.text
    filtered_rows = filtered.json()["slices"]
    assert filtered_rows
    assert all(row["cycle_key"] == "C3" for row in filtered_rows)
    assert any(
        row["attention_kind"] == "lane_queued"
        and row["blocked_predecessor"]["failed_slice_id"] == "deliver.C1.implement"
        for row in filtered_rows
    )

    exec_loop = cycles_resp.json()["loops"][0]
    assert exec_loop["failed_cycle_keys"] == ["C1"]
    assert set(exec_loop["lane_queued_cycle_keys"]) == {"C2", "C3"}
    assert set(exec_loop["attention_cycle_keys"]) == {"C1", "C2", "C3"}
    assert exec_loop["parallel_capable"] is True

@pytest.mark.asyncio
async def test_failed_cycle_blocked_by_exposes_failed_dependency_source(
        client, app):
    """Explicit cycle blocked_by a failed Cycle surfaces failed_dependency."""
    await _seed(client)
    definition = _loop_definition()
    definition["steps"][0]["loop"]["cycles"][1]["blocked_by"] = ["C1"]
    wf = _create_workflow(app, "T-ATTN", definition)
    wid = wf["id"]
    conn = open_conn(app.state.db_path)
    try:
        _mark_running(conn, wid, "deliver.C1.implement")
        _mark_approved(conn, wid, "deliver.C1.implement", from_status="running")
        _mark_failed(conn, wid, "deliver.C1.verify")
    finally:
        conn.close()

    body = (await _slices(client, wid)).json()
    cycles = _by_key(body["cycles"])
    c2 = cycles["C2"]
    assert c2["attention"] is True
    assert c2["attention_kind"] == "lane_queued"
    refs = {
        (item["reason"], item["failed_slice_id"], item["failed_cycle_key"])
        for item in c2["blocked_predecessors"]
    }
    assert ("failed_dependency", "deliver.C1.verify", "C1") in refs
    slices = {row["slice_id"]: row for row in body["slices"]}
    c2_entry = next(
        item for item in slices.values()
        if item["cycle_key"] == "C2" and item["logical_step_id"] == "implement"
    )
    assert c2_entry["blocked_reason"] == "failed_dependency"
    assert c2_entry["attention_kind"] == "lane_queued"
    assert c2_entry["blocked_predecessor"]["reason"] == "failed_dependency"
    assert c2_entry["blocked_predecessor"]["failed_cycle_key"] == "C1"
    assert c2_entry["blocked_predecessor"]["failed_slice_id"] == (
        "deliver.C1.verify")
