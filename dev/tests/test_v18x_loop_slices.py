"""v1.8x #219: Loop Slice instantiation and dependencies."""
from __future__ import annotations

import json

from anvil.db import connect
from anvil.services import cycle_split_plan as plan_service
from anvil.services import loop_slices
from anvil.services import roles as roles_service
from anvil.services import workflow as wf_service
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


def _conn(tmp_path):
    c = connect(str(tmp_path / "loop.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','loop','todo',?,?)", (now, now))
    for slug in ("developer", "tester"):
        roles_service.create(c, slug=slug, display_name=slug, definition={})
    c.commit()
    wf = wf_service.create_workflow(c, "T1", {
        "steps": [{"id": "P1", "title": "split", "role": "developer",
                   "kind": "plan_slices"}],
    })
    return c, wf["id"]


def test_publish_instantiates_loop_slices(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        plan = plan_service.submit_split_plan(conn, wid, "L1", "P1", PLAN)
        published = plan_service.publish_split_plan(conn, plan["plan_id"])
        cycle_ids = {c["cycle_key"]: c["cycle_id"] for c in published["cycles"]}
        rows = [
            dict(row) for row in conn.execute(
                "SELECT * FROM workflow_slices WHERE workflow_id=? "
                "AND slice_kind='loop_slice' ORDER BY cycle_id, slice_index",
                (wid,))
        ]
        assert len(rows) == 4
        assert len({r["slice_id"] for r in rows}) == 4
        for cycle_id in cycle_ids.values():
            cycle_rows = [r for r in rows if r["cycle_id"] == cycle_id]
            assert len(cycle_rows) == 2
            assert sum(r["is_entry_slice"] for r in cycle_rows) == 1
            assert cycle_rows[0]["is_entry_slice"] == 1
        impl = next(r for r in rows
                    if r["cycle_id"] == cycle_ids["C1"] and r["logical_step_id"] == "impl")
        verify = next(r for r in rows
                      if r["cycle_id"] == cycle_ids["C1"] and r["logical_step_id"] == "verify")
        assert json.loads(verify["depends_on_json"]) == [impl["slice_id"]]
        c2 = [r for r in rows if r["cycle_id"] == cycle_ids["C2"]]
        assert all(json.loads(r["cycle_blocked_by_json"]) == [cycle_ids["C1"]]
                   for r in c2)
        again = loop_slices.instantiate_cycle_slices(conn, plan["plan_id"])
        assert again == []
        assert conn.execute(
            "SELECT COUNT(*) FROM workflow_slices WHERE workflow_id=? "
            "AND slice_kind='loop_slice'", (wid,)).fetchone()[0] == 4
    finally:
        conn.close()
