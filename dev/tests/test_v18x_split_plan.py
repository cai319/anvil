"""v1.8x #216: Cycle Split Plan submit/validate/publish."""
from __future__ import annotations

import json

import pytest

from anvil.db import connect
from anvil.services import context_packet
from anvil.services import cycle_split_plan as plan_service
from anvil.services import execution_read_model
from anvil.services import slices as slices_service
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


def _loop_conn(tmp_path):
    """Workflow with a real loop header, so loop ids have a canonical form."""
    c = connect(str(tmp_path / "loop-plan.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','plan','todo',?,?)", (now, now))
    for slug in ("developer", "tester"):
        roles_service.create(c, slug=slug, display_name=slug, definition={})
    c.commit()
    wf = wf_service.create_workflow(c, "T1", {
        "steps": [
            {"id": "P1", "title": "split", "role": "developer",
             "kind": "plan_slices"},
            {"id": "deliver", "title": "交付循环",
             "loop": {"cycles": ["seed"],
                      "body": [
                          {"id": "impl", "title": "实现",
                           "role": "developer"},
                          {"id": "verify", "title": "验证",
                           "role": "tester", "depends_on": ["impl"]},
                      ]}},
        ],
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


def test_plan_rejects_forward_cyclic_and_duplicate_blockers(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        for blocked in (["C2"], ["C1"], ["C1", "C1"]):
            plan = {
                "cycles": [
                    {**PLAN["cycles"][0], "blocked_by": blocked},
                    {**PLAN["cycles"][1], "blocked_by": []},
                ]
            }
            if blocked == ["C1"]:
                # C1 blocking itself is not a cycle dependency; exercise self.
                plan["cycles"][0]["blocked_by"] = ["C1"]
            with pytest.raises(ConflictError):
                plan_service.submit_split_plan(conn, wid, "L1", "P1", plan)
    finally:
        conn.close()


def test_plan_rejects_missing_and_duplicate_logical_step_ids(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        base = {
            "cycles": [
                {**PLAN["cycles"][0], "slice_order": ["impl", "impl"]},
                {**PLAN["cycles"][1]},
            ]
        }
        with pytest.raises(ConflictError):
            plan_service.submit_split_plan(conn, wid, "L1", "P1", base)

        missing = {
            "cycles": [
                {**PLAN["cycles"][0], "slice_order": ["impl", ""]},
                {**PLAN["cycles"][1]},
            ]
        }
        with pytest.raises(ConflictError):
            plan_service.submit_split_plan(conn, wid, "L1", "P1", missing)

        invalid_entry = {
            "cycles": [
                {**PLAN["cycles"][0], "entry_logical_step_id": "missing"},
                {**PLAN["cycles"][1]},
            ]
        }
        with pytest.raises(ConflictError):
            plan_service.submit_split_plan(conn, wid, "L1", "P1", invalid_entry)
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


# ---- #255: canonical loop identity + publish safety -----------------------


def test_loop_step_id_is_canonicalized_to_read_model_id(tmp_path):
    conn, wid = _loop_conn(tmp_path)
    try:
        canonical = plan_service._hid("loop_", wid, "deliver")
        plan = plan_service.submit_split_plan(
            conn, wid, "deliver", "P1", PLAN)
        assert plan["loop_item_id"] == canonical

        published = plan_service.publish_split_plan(conn, plan["plan_id"])
        assert {c["loop_item_id"] for c in published["cycles"]} == {canonical}
        stored = {
            str(row["loop_item_id"]) for row in conn.execute(
                "SELECT loop_item_id FROM workflow_slices "
                "WHERE workflow_id=? AND slice_kind='loop_slice'", (wid,))
        }
        assert stored == {canonical}

        execution = execution_read_model.list_cycles(conn, wid)
        assert {c["loop_item_id"] for c in execution["cycles"]} == {canonical}
        assert {loop["loop_item_id"] for loop in execution["loops"]} == {
            canonical}
        # UI-facing slices model still presents the readable loop step id.
        public = slices_service.read_model(conn, wid) or {}
        assert {s["loop_item_id"] for s in public.get("slices", [])
                if s.get("slice_kind") == "loop_body"} == {"deliver"}
    finally:
        conn.close()


def test_unknown_loop_id_is_rejected_when_workflow_declares_loops(tmp_path):
    conn, wid = _loop_conn(tmp_path)
    try:
        with pytest.raises(ConflictError, match="unknown loop_item_id"):
            plan_service.submit_split_plan(conn, wid, "typo", "P1", PLAN)
        assert conn.execute(
            "SELECT COUNT(*) FROM cycle_split_plans").fetchone()[0] == 0
    finally:
        conn.close()


def test_cycle_entry_and_acceptance_round_trip_without_double_encoding(tmp_path):
    conn, wid = _loop_conn(tmp_path)
    plan = {
        "cycles": [{
            "cycle_key": "C1", "title": "C1",
            "entry": ["read brief", "open baseline"],
            "acceptance": ["tests pass", "no regressions"],
            "materials": [{"kind": "note", "ref": "brief"}],
            "slice_order": ["impl", "verify"],
        }],
    }
    try:
        submitted = plan_service.submit_split_plan(
            conn, wid, "deliver", "P1", plan)
        plan_service.publish_split_plan(conn, submitted["plan_id"])
        row = dict(conn.execute(
            "SELECT entry_json, acceptance_json FROM workflow_slices "
            "WHERE workflow_id=? AND logical_step_id='impl'", (wid,)).fetchone())
        assert json.loads(row["entry_json"]) == ["read brief", "open baseline"]
        assert json.loads(row["acceptance_json"]) == ["tests pass", "no regressions"]
        text = context_packet._render_entry_acceptance(row)
        assert "  - read brief" in text
        assert "  - tests pass" in text
        assert '["read brief"' not in text
    finally:
        conn.close()


def test_republish_replaces_unstarted_cycles_atomically(tmp_path):
    conn, wid = _loop_conn(tmp_path)
    try:
        first = plan_service.submit_split_plan(
            conn, wid, "deliver", "P1", PLAN)
        plan_service.publish_split_plan(conn, first["plan_id"])
        old_cycle_ids = {
            row["cycle_id"] for row in conn.execute(
                "SELECT cycle_id FROM cycles WHERE workflow_id=?", (wid,))}

        revised_plan = {
            "cycles": [
                {**PLAN["cycles"][0], "title": "C1 revised",
                 "acceptance": ["a1 revised"]},
                PLAN["cycles"][1],
            ],
        }
        revised = plan_service.submit_split_plan(
            conn, wid, "deliver", "P1", revised_plan)
        assert revised["plan_id"] != first["plan_id"]
        published = plan_service.publish_split_plan(conn, revised["plan_id"])

        assert [c["title"] for c in published["cycles"]] == [
            "C1 revised", "C2"]
        rows = conn.execute(
            "SELECT cycle_id, split_plan_id, title FROM cycles "
            "WHERE workflow_id=?", (wid,)).fetchall()
        assert {row["split_plan_id"] for row in rows} == {revised["plan_id"]}
        # Cycle identity is deterministic per (loop, cycle_key), so the same
        # ids are reused while their content and owning plan are replaced.
        assert {row["cycle_id"] for row in rows} == old_cycle_ids
        assert {row["title"] for row in rows} == {"C1 revised", "C2"}
        assert conn.execute(
            "SELECT COUNT(*) FROM workflow_slices WHERE workflow_id=? "
            "AND slice_kind='loop_slice'", (wid,)).fetchone()[0] == 4
        assert conn.execute(
            "SELECT COUNT(*) FROM cycle_materials WHERE plan_id=?",
            (first["plan_id"],)).fetchone()[0] == 0
        old = conn.execute(
            "SELECT state, rejection_reason FROM cycle_split_plans "
            "WHERE plan_id=?", (first["plan_id"],)).fetchone()
        assert old["state"] == "rejected"
        assert revised["plan_id"] in old["rejection_reason"]
    finally:
        conn.close()


def test_republish_rejects_advanced_cycles_and_rejects_the_plan(tmp_path):
    conn, wid = _loop_conn(tmp_path)
    try:
        first = plan_service.submit_split_plan(
            conn, wid, "deliver", "P1", PLAN)
        published = plan_service.publish_split_plan(conn, first["plan_id"])
        cycle_id = published["cycles"][0]["cycle_id"]
        conn.execute(
            "UPDATE workflow_slices SET status='running' WHERE cycle_id=? "
            "AND slice_index=0", (cycle_id,))
        conn.commit()

        revised_plan = {
            "cycles": [
                {**PLAN["cycles"][0], "title": "C1 revised"},
                PLAN["cycles"][1],
            ],
        }
        revised = plan_service.submit_split_plan(
            conn, wid, "deliver", "P1", revised_plan)
        with pytest.raises(ConflictError, match="already advanced"):
            plan_service.publish_split_plan(conn, revised["plan_id"])

        state = conn.execute(
            "SELECT state, rejection_reason FROM cycle_split_plans "
            "WHERE plan_id=?", (revised["plan_id"],)).fetchone()
        assert state["state"] == "rejected"
        assert "already advanced" in state["rejection_reason"]
        # The working Cycles are untouched and still owned by the first plan.
        rows = conn.execute(
            "SELECT cycle_id, split_plan_id FROM cycles WHERE workflow_id=?",
            (wid,)).fetchall()
        assert {row["split_plan_id"] for row in rows} == {first["plan_id"]}
        assert conn.execute(
            "SELECT status FROM workflow_slices WHERE cycle_id=? "
            "AND slice_index=0", (cycle_id,)).fetchone()["status"] == "running"
    finally:
        conn.close()


def test_publish_supersedes_other_planned_revisions(tmp_path):
    conn, wid = _loop_conn(tmp_path)
    try:
        chosen = plan_service.submit_split_plan(
            conn, wid, "deliver", "P1", PLAN)
        stale = plan_service.submit_split_plan(
            conn, wid, "deliver", "P1", {
                "cycles": [{**PLAN["cycles"][0], "title": "stale"},
                           PLAN["cycles"][1]],
            })
        plan_service.publish_split_plan(conn, chosen["plan_id"])
        row = conn.execute(
            "SELECT state, rejection_reason FROM cycle_split_plans "
            "WHERE plan_id=?", (stale["plan_id"],)).fetchone()
        assert row["state"] == "rejected"
        assert chosen["plan_id"] in row["rejection_reason"]
    finally:
        conn.close()


def test_republish_replaces_precanonical_raw_loop_cycles(tmp_path):
    """升级前按原始 loop step id 落的 cycles 也必须被修订计划替换。"""
    conn, wid = _loop_conn(tmp_path)
    try:
        first = plan_service.submit_split_plan(
            conn, wid, "deliver", "P1", PLAN)
        plan_service.publish_split_plan(conn, first["plan_id"])
        conn.execute(
            "UPDATE cycles SET loop_item_id='deliver' WHERE workflow_id=?", (wid,))
        conn.execute(
            "UPDATE workflow_slices SET loop_item_id='deliver' "
            "WHERE workflow_id=?", (wid,))
        conn.commit()

        revised = plan_service.submit_split_plan(
            conn, wid, "deliver", "P1", {
                "cycles": [{**PLAN["cycles"][0], "title": "C1 revised"},
                           PLAN["cycles"][1]],
            })
        published = plan_service.publish_split_plan(conn, revised["plan_id"])
        canonical = plan_service._hid("loop_", wid, "deliver")
        assert {c["loop_item_id"] for c in published["cycles"]} == {canonical}
        assert conn.execute(
            "SELECT COUNT(*) FROM cycles WHERE workflow_id=?",
            (wid,)).fetchone()[0] == 2
    finally:
        conn.close()
