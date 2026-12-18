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
    """Pre-fix runtime workflows have cycles with synthetic per-cycle plan ids."""
    wf = wf_service.create_workflow(conn, "T1", _definition())
    assert _advance(conn, wf) == ["S1"]
    wf_service.apply_slice_plan(
        conn, wf["id"], "S1", "lead",
        {"rationale": "按模块盘点", "cycles": _cycles()})

    # Simulate rows written before the canonical persistence fix: drop the
    # plan/material/loop records and give each cycle a distinct synthetic id.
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
    cycles = execution_read_model.list_cycles(conn, wf["id"])["cycles"]
    assert {c["split_plan_id"] for c in cycles} == {plans[0]["plan_id"]}
    for entry in _entry_slices(conn, wf["id"]):
        packet = context_packet.build_context_packet(
            conn, task_id="T1", workflow_id=wf["id"],
            slice_id=entry["slice_id"], role_slug=entry["role_slug"])
        assert "split_plan" in {
            block.get("name") for block in packet.blocks}
