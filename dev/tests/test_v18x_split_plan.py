"""v1.8x #216: Cycle Split Plan submit/validate/publish."""
from __future__ import annotations

import pytest

from anvil.db import connect
from anvil.services import cycle_split_plan as plan_service
from anvil.services import roles as roles_service
from anvil.services import workflow as wf_service
from anvil.util import ConflictError, now_iso

PLAN = {
    "cycles": [
        {
            "cycle_key": "C1", "title": "C1",
            "delivers": ["d1"], "acceptance": ["a1"],
            "materials": [{"kind": "note", "ref": "note-1"}],
            "slice_order": ["impl", "verify"],
        },
        {
            "cycle_key": "C2", "title": "C2",
            "delivers": ["d2"], "acceptance": ["a2"],
            "materials": [{"kind": "file", "ref": "f2", "digest": "sha2"}],
            "slice_order": ["impl", "verify"],
            "blocked_by": ["C1"],
        },
    ]
}


def _conn(tmp_path):
    c = connect(str(tmp_path / "plan.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','plan','todo',?,?)", (now, now))
    for slug in ("developer", "tester"):
        roles_service.create(c, slug=slug, display_name=slug, definition={})
    c.commit()
    wf = wf_service.create_workflow(c, "T1", {
        "steps": [{"id": "P1", "title": "split", "role": "developer",
                   "kind": "plan_slices"}],
    })
    return c, wf["id"]


def test_submit_and_publish_creates_cycles_and_materials(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        plan = plan_service.submit_split_plan(
            conn, wid, "L1", "P1", PLAN)
        assert plan["state"] == "planned"
        published = plan_service.publish_split_plan(conn, plan["plan_id"])
        assert published["state"] == "published"
        assert [c["cycle_key"] for c in published["cycles"]] == ["C1", "C2"]
        assert len(published["materials"]) == 2
        assert published["cycles"][0]["entry_logical_step_id"] == "impl"
        again = plan_service.publish_split_plan(conn, plan["plan_id"])
        assert len(again["cycles"]) == 2
    finally:
        conn.close()


def test_plan_validation_is_all_or_nothing(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        bad = {"cycles": [
            {"cycle_key": "C1", "materials": [], "slice_order": []},
            {"cycle_key": "C1", "materials": [{"kind": "note", "ref": "n"}],
             "slice_order": ["x"]},
        ]}
        with pytest.raises(ConflictError):
            plan_service.submit_split_plan(conn, wid, "L1", "P1", bad)
        assert conn.execute(
            "SELECT COUNT(*) FROM cycle_split_plans").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM cycles").fetchone()[0] == 0
    finally:
        conn.close()


# ---- Transaction boundaries (#237) ---------------------------------------


def test_publish_failure_rolls_back_cycles_materials_and_state(tmp_path, monkeypatch):
    conn, wid = _conn(tmp_path)
    try:
        plan = plan_service.submit_split_plan(conn, wid, "L1", "P1", PLAN)

        def boom(*_args, **_kwargs):
            raise RuntimeError("instantiation failed")

        from anvil.services import loop_slices as loop_slices_service
        monkeypatch.setattr(
            loop_slices_service, "instantiate_cycle_slices", boom)
        with pytest.raises(RuntimeError):
            plan_service.publish_split_plan(conn, plan["plan_id"])

        assert conn.execute(
            "SELECT COUNT(*) FROM cycles WHERE split_plan_id=?",
            (plan["plan_id"],)).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM cycle_materials WHERE plan_id=?",
            (plan["plan_id"],)).fetchone()[0] == 0
        assert conn.execute(
            "SELECT state FROM cycle_split_plans WHERE plan_id=?",
            (plan["plan_id"],)).fetchone()["state"] == "planned"
    finally:
        conn.close()


def test_publish_rejects_non_publishable_state_without_writes(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        plan = plan_service.submit_split_plan(conn, wid, "L1", "P1", PLAN)
        conn.execute(
            "UPDATE cycle_split_plans SET state='rejected' WHERE plan_id=?",
            (plan["plan_id"],))
        conn.commit()
        with pytest.raises(ConflictError):
            plan_service.publish_split_plan(conn, plan["plan_id"])
        assert conn.execute(
            "SELECT COUNT(*) FROM cycles WHERE split_plan_id=?",
            (plan["plan_id"],)).fetchone()[0] == 0
        assert conn.execute(
            "SELECT state FROM cycle_split_plans WHERE plan_id=?",
            (plan["plan_id"],)).fetchone()["state"] == "rejected"
    finally:
        conn.close()


def test_duplicate_publish_is_idempotent_and_does_not_double_apply(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        plan = plan_service.submit_split_plan(conn, wid, "L1", "P1", PLAN)
        first = plan_service.publish_split_plan(conn, plan["plan_id"])
        second = plan_service.publish_split_plan(conn, plan["plan_id"])
        assert first["state"] == second["state"] == "published"
        assert len(first["cycles"]) == len(second["cycles"]) == 2
        assert conn.execute(
            "SELECT COUNT(*) FROM cycles WHERE split_plan_id=?",
            (plan["plan_id"],)).fetchone()[0] == 2
        assert conn.execute(
            "SELECT COUNT(*) FROM cycle_materials WHERE plan_id=?",
            (plan["plan_id"],)).fetchone()[0] == 2
        assert conn.execute(
            "SELECT COUNT(*) FROM workflow_slices WHERE cycle_id IN "
            "(SELECT cycle_id FROM cycles WHERE split_plan_id=?)",
            (plan["plan_id"],)).fetchone()[0] == 4
    finally:
        conn.close()
