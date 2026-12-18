"""Runtime Split Plan producer -> canonical plan/cycle/material/loop records.

A template-compiled workflow has a runtime ``kind=plan_slices`` Split Planner
step and a step-level consumer loop with ``cycles: {"from_step": ...}``.
Approving the producer through ``anvil step plan`` must leave a real published
Cycle Split Plan so every cycle's entry Slice (``loop_first_slice`` context
packet) can be delivered.
"""
from __future__ import annotations

import json

import pytest

from anvil.db import connect
from anvil.services import context_delivery, context_packet
from anvil.services import cycle_split_plan as plan_service
from anvil.services import execution_read_model
from anvil.services import roles as roles_service
from anvil.services import workflow as wf_service
from anvil.util import now_iso

from tests.conftest import advance_workflow as _advance, find_step as _step

BODY = [
    {"id": "audit-code", "title": "编码审查", "role": "developer"},
    {"id": "audit-security", "title": "安全审查", "role": "auditor"},
    {"id": "verify", "title": "独立复核", "role": "tester",
     "depends_on": ["audit-code", "audit-security"]},
    {"id": "decide", "title": "复核决策", "role": "pm", "kind": "decision",
     "depends_on": ["verify"], "on_reject": ["audit-code"]},
]


def _definition(*, gate: bool = False) -> dict:
    return {
        "schema_version": 2,
        "steps": [
            {"id": "S1", "title": "项目盘点与切片计划", "role": "lead",
             "kind": "plan_slices", "gate": gate,
             "acceptance": ["切片计划完整"]},
            {"id": "S2", "title": "分片审查与独立复核", "depends_on": ["S1"],
             "loop": {
                 "loop_key": "L1",
                 "kind": "delivery",
                 "concurrency": "serial",
                 "roles": {"audit-code": "developer",
                           "audit-security": "auditor",
                           "verify": "tester", "decide": "pm"},
                 "cycles": {"from_step": "S1"},
                 "body": BODY,
             }},
        ],
    }


def _cycles() -> list[dict]:
    def cycle(key: str, *, blocked_by: list[str] | None = None) -> dict:
        return {
            "key": key,
            "title": f"切片 {key}",
            "delivers": [f"{key} 审查结论"],
            "acceptance": [f"{key} 验收通过"],
            "entry": [f"{key} 基线快照可读"],
            "blocked_by": blocked_by or [],
            "materials": [
                {"kind": "file", "ref": f"baseline/{key}.txt",
                 "must_read": True, "digest": f"sha256:{key}"},
                {"kind": "note", "ref": f"{key} scope"},
            ],
        }

    return [cycle("auth"), cycle("rules", blocked_by=["auth"])]


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "runtime-plan.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','runtime split','todo',?,?)", (now, now))
    for slug in ("lead", "developer", "auditor", "tester", "pm"):
        roles_service.create(c, slug=slug, display_name=slug, definition={})
    c.commit()
    yield c
    c.close()


def _entry_slices(conn, wid: str) -> list[dict]:
    return [dict(row) for row in conn.execute(
        "SELECT * FROM workflow_slices WHERE workflow_id=? "
        "AND slice_kind='loop_slice' AND is_entry_slice=1 "
        "ORDER BY cycle_key", (wid,))]


def test_runtime_split_plan_persists_canonical_plan_and_entry_packets(
        conn):
    wf = wf_service.create_workflow(conn, "T1", _definition())
    assert _advance(conn, wf) == ["S1"]

    wf = wf_service.apply_slice_plan(
        conn, wf["id"], "S1", "lead",
        {"rationale": "按模块盘点", "cycles": _cycles()})
    assert _step(wf, "S1")["status"] == "approved"

    cycles = execution_read_model.list_cycles(conn, wf["id"])["cycles"]
    assert [c["cycle_key"] for c in cycles] == ["auth", "rules"]
    plan_ids = {c["split_plan_id"] for c in cycles}
    assert len(plan_ids) == 1
    plan_id = next(iter(plan_ids))

    plans = plan_service.list_split_plans(conn, wf["id"])
    assert [p["plan_id"] for p in plans] == [plan_id]
    plan = plans[0]
    assert plan["state"] == "published"
    assert plan["producer_slice_id"] == "S1"
    assert len(plan["cycles"]) == 2
    assert len(plan["materials"]) == 4
    assert {m["ref"] for m in plan["materials"]} >= {
        "baseline/auth.txt", "baseline/rules.txt"}
    assert conn.execute(
        "SELECT COUNT(*) FROM loop_items WHERE workflow_id=? AND loop_key=?",
        (wf["id"], "S2")).fetchone()[0] == 1

    entries = _entry_slices(conn, wf["id"])
    assert len(entries) == 2
    for entry in entries:
        packet = context_packet.build_context_packet(
            conn, task_id="T1", workflow_id=wf["id"],
            slice_id=entry["slice_id"], role_slug=entry["role_slug"])
        assert packet.address.address_type == (
            context_packet.ADDRESS_LOOP_FIRST_SLICE)
        names = {block.get("name") for block in packet.blocks}
        assert {"cycle_spec", "entry_materials", "split_plan",
                "task_shared"} <= names
        text = packet.render()
        assert plan_id in text
        assert f"baseline/{entry['cycle_key']}.txt" in text

    delivery = context_delivery.ContextDelivery().build(
        conn,
        context_delivery.ContextDeliveryRequest(
            role=entries[0]["role_slug"], task_id="T1",
            workflow_id=wf["id"], slice_id=entries[0]["slice_id"],
            cic_pending=True))
    assert delivery.blocked is False
    assert plan_id in delivery.rendered_text
    assert "baseline/auth.txt" in delivery.rendered_text


def test_gated_runtime_split_plan_persists_after_human_approval(conn):
    wf = wf_service.create_workflow(conn, "T1", _definition(gate=True))
    assert _advance(conn, wf) == ["S1"]

    wf = wf_service.apply_slice_plan(
        conn, wf["id"], "S1", "lead",
        {"rationale": "按模块盘点", "cycles": _cycles()})
    assert _step(wf, "S1")["status"] == "submitted"
    assert plan_service.list_split_plans(conn, wf["id"]) == []

    wf = wf_service.review_step(conn, wf["id"], "S1", True, "盘点可执行")
    assert _step(wf, "S1")["status"] == "approved"
    plans = plan_service.list_split_plans(conn, wf["id"])
    assert len(plans) == 1 and plans[0]["state"] == "published"
    for entry in _entry_slices(conn, wf["id"]):
        packet = context_packet.build_context_packet(
            conn, task_id="T1", workflow_id=wf["id"],
            slice_id=entry["slice_id"], role_slug=entry["role_slug"])
        assert "split_plan" in {
            block.get("name") for block in packet.blocks}


def test_repair_heals_existing_runtime_cycles_without_plan_rows(conn):
    """Real pre-fix rows: synthetic plan ids and plan_json stripped of materials."""
    wf = wf_service.create_workflow(conn, "T1", _definition())
    assert _advance(conn, wf) == ["S1"]
    wf_service.apply_slice_plan(
        conn, wf["id"], "S1", "lead",
        {"rationale": "按模块盘点", "cycles": _cycles()})

    # Simulate rows written before the canonical persistence fix: the old
    # _validate_runtime_cycles stripped materials/slice-order metadata from
    # stored plan_json, and expansion gave each cycle a synthetic plan id.
    pre_fix_cycles = [
        {key: value for key, value in cycle.items()
         if key in ("key", "title", "delivers", "acceptance", "entry",
                    "blocked_by")}
        for cycle in _cycles()
    ]
    conn.execute(
        "UPDATE workflow_steps SET plan_json=? WHERE workflow_id=? AND step_id='S1'",
        (json.dumps({"schema_version": 2, "rationale": "按模块盘点",
                     "cycles": pre_fix_cycles}, ensure_ascii=False),
         wf["id"]))
    conn.execute(
        "DELETE FROM cycle_materials WHERE cycle_id IN "
        "(SELECT cycle_id FROM cycles WHERE workflow_id=?)", (wf["id"],))
    conn.execute(
        "DELETE FROM cycle_split_plans WHERE workflow_id=?", (wf["id"],))
    conn.execute("DELETE FROM loop_items WHERE workflow_id=?", (wf["id"],))
    for row in conn.execute(
            "SELECT cycle_id, cycle_key FROM cycles WHERE workflow_id=?",
            (wf["id"],)).fetchall():
        conn.execute(
            "UPDATE cycles SET split_plan_id=? WHERE cycle_id=?",
            (f"sp_{row['cycle_key']}", row["cycle_id"]))
    conn.commit()

    repaired = plan_service.repair_runtime_split_plans(conn, wf["id"])
    conn.commit()
    assert repaired >= 1
    plans = plan_service.list_split_plans(conn, wf["id"])
    assert len(plans) == 1 and plans[0]["state"] == "published"
    plan = plans[0]
    cycles = execution_read_model.list_cycles(conn, wf["id"])["cycles"]
    assert {c["split_plan_id"] for c in cycles} == {plan["plan_id"]}
    # Pre-fix materials are gone from plan_json; recovery derives entry
    # materials from the cycle's retained entry criteria so the canonical
    # cycle_materials table and context packet entry_materials block exist.
    assert plan["materials"]
    material_cycles = {row["cycle_id"] for row in plan["materials"]}
    assert material_cycles == {cycle["cycle_id"] for cycle in cycles}
    for entry in _entry_slices(conn, wf["id"]):
        packet = context_packet.build_context_packet(
            conn, task_id="T1", workflow_id=wf["id"],
            slice_id=entry["slice_id"], role_slug=entry["role_slug"])
        names = {block.get("name") for block in packet.blocks}
        assert {"entry_materials", "split_plan"} <= names
        assert plan["plan_id"] in packet.render()
        assert f"{entry['cycle_key']} 基线快照可读" in packet.render()
    assert plan_service.repair_runtime_split_plans(conn, wf["id"]) == 0


def test_repair_recovers_materials_for_already_published_pre_fix_plan(conn):
    """A pre-fix plan already published with empty materials must be healed."""
    wf = wf_service.create_workflow(conn, "T1", _definition())
    assert _advance(conn, wf) == ["S1"]
    wf_service.apply_slice_plan(
        conn, wf["id"], "S1", "lead",
        {"rationale": "按模块盘点", "cycles": _cycles()})
    plans = plan_service.list_split_plans(conn, wf["id"])
    assert len(plans) == 1
    old_plan = plans[0]
    published_payload = json.loads(old_plan["plan_json"])
    for cycle in published_payload.get("cycles") or []:
        for field in ("materials", "slice_order", "logical_steps",
                      "entry_logical_step_id", "role_overrides"):
            cycle.pop(field, None)
    conn.execute(
        "UPDATE cycle_split_plans SET plan_json=? WHERE plan_id=?",
        (json.dumps(published_payload, ensure_ascii=False),
         old_plan["plan_id"]))
    pre_fix_cycles = [
        {key: value for key, value in cycle.items()
         if key in ("key", "title", "delivers", "acceptance", "entry",
                    "blocked_by")}
        for cycle in _cycles()
    ]
    conn.execute(
        "UPDATE workflow_steps SET plan_json=? WHERE workflow_id=? AND step_id='S1'",
        (json.dumps({"schema_version": 2, "rationale": "按模块盘点",
                     "cycles": pre_fix_cycles}, ensure_ascii=False),
         wf["id"]))
    conn.execute(
        "DELETE FROM cycle_materials WHERE cycle_id IN "
        "(SELECT cycle_id FROM cycles WHERE workflow_id=?)", (wf["id"],))
    conn.commit()

    repaired = plan_service.repair_runtime_split_plans(conn, wf["id"])
    conn.commit()
    assert repaired >= 1
    plans_after = plan_service.list_split_plans(conn, wf["id"])
    active = [plan for plan in plans_after if plan["state"] == "published"]
    assert len(active) == 1
    active_plan = active[0]
    assert active_plan["materials"]
    assert old_plan["plan_id"] != active_plan["plan_id"]
    old_state = conn.execute(
        "SELECT state FROM cycle_split_plans WHERE plan_id=?",
        (old_plan["plan_id"],)).fetchone()["state"]
    assert old_state == "rejected"
    cycles = execution_read_model.list_cycles(conn, wf["id"])["cycles"]
    assert {cycle["split_plan_id"] for cycle in cycles} == {
        active_plan["plan_id"]}
    for entry in _entry_slices(conn, wf["id"]):
        packet = context_packet.build_context_packet(
            conn, task_id="T1", workflow_id=wf["id"],
            slice_id=entry["slice_id"], role_slug=entry["role_slug"])
        assert "entry_materials" in {
            block.get("name") for block in packet.blocks}
    assert plan_service.repair_runtime_split_plans(conn, wf["id"]) == 0


def test_split_plan_persistence_lives_in_service_layer_not_db():
    from anvil.db import v18x_split_plan as db_split_plan

    assert hasattr(db_split_plan, "ensure_split_plan_expand")
    assert not hasattr(db_split_plan, "repair_runtime_split_plans")
    assert not hasattr(db_split_plan, "ensure_runtime_split_plans")
    assert hasattr(plan_service, "repair_runtime_split_plans")
    assert hasattr(plan_service, "ensure_runtime_split_plans")


def test_loop_item_writer_is_idempotent_and_marker_gated(conn):
    wf = wf_service.create_workflow(conn, "T1", _definition())
    loop_item_id = plan_service._hid("loop_", wf["id"], "S2")
    plan_service.ensure_loop_item(
        conn, wf["id"], loop_item_id, "S2", now=now_iso())
    plan_service.ensure_loop_item(
        conn, wf["id"], loop_item_id, "S2", now=now_iso())
    rows = conn.execute(
        "SELECT loop_item_id, loop_kind, status FROM loop_items "
        "WHERE workflow_id=?", (wf["id"],)).fetchall()
    assert len(rows) == 1
    assert rows[0]["loop_item_id"] == loop_item_id
    assert rows[0]["loop_kind"] == "delivery"
    assert rows[0]["status"] == "pending"

    assert plan_service.ensure_runtime_split_plans(conn) >= 0
    conn.commit()
    assert conn.execute(
        "SELECT value FROM settings WHERE key=?",
        (plan_service.RUNTIME_SPLIT_PLAN_REPAIR_MARKER,)).fetchone() is not None
    assert plan_service.ensure_runtime_split_plans(conn) == 0
