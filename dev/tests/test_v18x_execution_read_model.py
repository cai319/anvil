"""v1.8x #220: canonical execution read model for cycles and slices."""
from __future__ import annotations

import sqlite3

from anvil.db import connect
from anvil.services import cycle_split_plan as plan_service
from anvil.services import execution_read_model
from anvil.services import roles as roles_service
from anvil.services import workflow as wf_service
from anvil.services.slice_state import select_slice_rows
from anvil.util import now_iso

PLAN = {
    "cycles": [
        {
            "cycle_key": "C1", "title": "C1",
            "materials": [{"kind": "note", "ref": "n1"}],
            "slice_order": ["impl", "verify"],
            "entry_logical_step_id": "impl",
            "role_overrides": {"impl": "developer", "verify": "tester"},
            "logical_steps": [
                {"logical_step_id": "impl", "title": "实现"},
                {"logical_step_id": "verify", "title": "验证",
                 "depends_on": ["impl"]},
            ],
        },
        {
            "cycle_key": "C2", "title": "C2",
            "materials": [{"kind": "note", "ref": "n2"}],
            "slice_order": ["impl", "verify"],
            "role_overrides": {"impl": "developer", "verify": "tester"},
            "blocked_by": ["C1"],
            "logical_steps": [
                {"logical_step_id": "impl", "title": "实现"},
                {"logical_step_id": "verify", "title": "验证",
                 "depends_on": ["impl"]},
            ],
        },
    ]
}

REQUIRED_SLICE_KEYS = {
    "slice_id", "cycle_id", "cycle_key", "loop_item_id", "logical_step_id",
    "step_id", "is_entry_slice", "status", "role_slug",
}


def _conn(tmp_path):
    c = connect(str(tmp_path / "exec.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','exec','todo',?,?)", (now, now))
    for slug in ("developer", "tester"):
        roles_service.create(c, slug=slug, display_name=slug, definition={})
    c.commit()
    wf = wf_service.create_workflow(c, "T1", {
        "steps": [{"id": "P1", "title": "split", "role": "developer",
                   "kind": "plan_slices"}],
    })
    return c, wf["id"]


def _publish_loop(conn, wid):
    plan = plan_service.submit_split_plan(conn, wid, "L1", "P1", PLAN)
    return plan_service.publish_split_plan(conn, plan["plan_id"])


def test_execution_slices_expose_canonical_coordinates(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        published = _publish_loop(conn, wid)
        cycle_ids = {c["cycle_key"]: c["cycle_id"] for c in published["cycles"]}
        payload = execution_read_model.list_slices(conn, wid)
        slices = payload["slices"]
        # Four loop slices plus the flat split-plan producer Slice.
        assert payload["total"] == 5
        for row in slices:
            assert REQUIRED_SLICE_KEYS <= set(row)
        loop_slices = [row for row in slices if row["cycle_id"] is not None]
        assert len(loop_slices) == 4
        assert all(row["cycle_key"] in ("C1", "C2") for row in loop_slices)
        assert all(row["loop_item_id"] for row in loop_slices)
        flat = [row for row in slices if row["cycle_id"] is None]
        assert len(flat) == 1
        assert flat[0]["slice_id"] == "P1"
        assert flat[0]["cycle_key"] is None
        c1 = [row for row in slices if row["cycle_id"] == cycle_ids["C1"]]
        assert {row["logical_step_id"] for row in c1} == {"impl", "verify"}
        assert sum(row["is_entry_slice"] for row in c1) == 1
        entry = next(row for row in c1 if row["is_entry_slice"])
        assert entry["logical_step_id"] == "impl"
        assert entry["role_slug"] == "developer"
        verify = next(row for row in c1 if row["logical_step_id"] == "verify")
        assert verify["depends_on"] == [entry["slice_id"]]
    finally:
        conn.close()


def test_flat_slices_have_null_cycle_and_no_synthesized_cycle(tmp_path):
    conn, _ = _conn(tmp_path)
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES ('T2','flat','todo',?,?)", (now, now))
        conn.commit()
        wf = wf_service.create_workflow(conn, "T2", {
            "steps": [{"id": "S1", "title": "flat", "role": "developer"}],
        })
        cycles = execution_read_model.list_cycles(conn, wf["id"])
        assert cycles["cycles"] == []
        assert cycles["loops"] == []
        payload = execution_read_model.list_slices(conn, wf["id"])
        assert payload["summary"] == {
            "done_count": 0, "ever_done_count": 0, "total_count": 1,
            "rework_in_progress_count": 0, "aggregate_status": "pending"}
        assert len(payload["slices"]) == 1
        flat = payload["slices"][0]
        assert flat["slice_id"] == "S1"
        assert flat["cycle_id"] is None
        assert flat["cycle_key"] is None
        assert flat["loop_item_id"] is None
        assert flat["logical_step_id"] is None
        assert flat["is_entry_slice"] is False
    finally:
        conn.close()


def test_cycle_and_loop_status_aggregate_from_slices(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        published = _publish_loop(conn, wid)
        c1 = next(c for c in published["cycles"] if c["cycle_key"] == "C1")
        conn.execute(
            "UPDATE workflow_slices SET status='running' "
            "WHERE workflow_id=? AND cycle_id=?", (wid, c1["cycle_id"]))
        conn.commit()
        cycles = execution_read_model.list_cycles(conn, wid)
        cycle = next(c for c in cycles["cycles"] if c["cycle_id"] == c1["cycle_id"])
        assert cycle["status"] == "running"
        assert cycle["slice_count"] == 2
        assert cycle["done_count"] == 0
        loop = next(lp for lp in cycles["loops"]
                    if lp["loop_item_id"] == c1["loop_item_id"])
        assert loop["status"] == "running"
        assert loop["slice_count"] == 4

        conn.execute(
            "UPDATE workflow_slices SET status='approved' "
            "WHERE workflow_id=? AND cycle_id=?", (wid, c1["cycle_id"]))
        conn.commit()
        cycles = execution_read_model.list_cycles(conn, wid)
        cycle = next(c for c in cycles["cycles"] if c["cycle_id"] == c1["cycle_id"])
        assert cycle["status"] == "approved"
        assert cycle["done_count"] == 2
    finally:
        conn.close()


def test_cycles_expose_deliverables_acceptance_and_entry(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        plan = plan_service.submit_split_plan(conn, wid, "L1", "P1", {
            "cycles": [{
                "cycle_key": "C1", "title": "认证",
                "delivers": ["登录接口"],
                "acceptance": ["登录成功"],
                "entry": ["brief.md"],
                "materials": [{"kind": "file", "ref": "docs/brief.md"}],
                "slice_order": ["impl"],
                "logical_steps": [{"logical_step_id": "impl", "title": "实现"}],
            }],
        })
        plan_service.publish_split_plan(conn, plan["plan_id"])
        cycle = execution_read_model.list_cycles(conn, wid)["cycles"][0]
        assert cycle["delivers"] == ["登录接口"]
        assert cycle["acceptance"] == ["登录成功"]
        assert cycle["entry"] == ["brief.md"]
        assert cycle["blocked_by"] == []
    finally:
        conn.close()


def test_slice_filters_and_pagination(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        published = _publish_loop(conn, wid)
        c2 = next(c for c in published["cycles"] if c["cycle_key"] == "C2")
        by_cycle = execution_read_model.list_slices(conn, wid,
                                                    cycle_id=c2["cycle_id"])
        assert by_cycle["total"] == 2
        assert all(row["cycle_id"] == c2["cycle_id"] for row in by_cycle["slices"])

        first = execution_read_model.list_slices(conn, wid, limit=1, offset=0)
        second = execution_read_model.list_slices(conn, wid, limit=1, offset=1)
        assert first["total"] == 5
        assert len(first["slices"]) == 1
        assert first["slices"][0]["slice_id"] != second["slices"][0]["slice_id"]

        target = first["slices"][0]["slice_id"]
        by_slice = execution_read_model.list_slices(conn, wid, slice_id=target)
        assert by_slice["total"] == 1
        assert by_slice["slices"][0]["slice_id"] == target

        cycles = execution_read_model.list_cycles(conn, wid, limit=1)
        assert cycles["total"] == 2
        assert len(cycles["cycles"]) == 1
    finally:
        conn.close()


def test_select_slice_rows_handles_missing_observability_columns():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(
            "CREATE TABLE workflow_slices (slice_id TEXT, status TEXT)")
        conn.execute(
            "INSERT INTO workflow_slices VALUES ('S1', 'pending')")
        rows, has_obs = select_slice_rows(
            conn, "slice_id, status",
            obs_columns=("ever_done", "last_cause"))
        assert has_obs is False
        assert rows == [{
            "slice_id": "S1", "status": "pending",
            "ever_done": 0, "last_cause": None,
        }]

        conn.execute(
            "ALTER TABLE workflow_slices ADD COLUMN ever_done INTEGER DEFAULT 1")
        conn.execute(
            "ALTER TABLE workflow_slices ADD COLUMN last_cause TEXT")
        rows, has_obs = select_slice_rows(
            conn, "slice_id, status",
            obs_columns=("ever_done", "last_cause"))
        assert has_obs is True
        assert rows == [{
            "slice_id": "S1", "status": "pending",
            "ever_done": 1, "last_cause": None,
        }]
    finally:
        conn.close()
