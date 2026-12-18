"""#476: Loop Split Plan Slices and explicit Lane/Cycle graph edges.

End-to-end coverage through the public planning seams:

* publishing a Split Plan instantiates one canonical Slice per
  Cycle x Logical Step with full coordinates and an independent Context
  Address;
* explicit graph edges are materialized for cycle dependencies, same-Lane
  sequencing across Cycles, ``cycle_blocked_by``, rework and failure policy;
* first-Slice admission, entry materials and Working Set publication remain
  verifiable on the newly instantiated Slices;
* nested Loops and repeated expansion stay consistent and idempotent;
* a failing publish rolls back Slices, Cycles, materials and edges.
"""
from __future__ import annotations

import json
import sqlite3

import pytest

from anvil.db import connect
from anvil.services import context_packet
from anvil.services import cycle_split_plan as plan_service
from anvil.services import loop_slices
from anvil.services import readiness
from anvil.services import roles as roles_service
from anvil.services import workflow as wf_service
from anvil.services import work_item_graph
from anvil.services import working_set as ws_service
from anvil.util import now_iso

BODY = [
    {"id": "impl", "title": "实现", "role": "developer"},
    {"id": "verify", "title": "验证", "role": "tester",
     "depends_on": ["impl"], "verifier_role": "auditor",
     "on_reject": ["impl"], "max_rework": 2},
]

WS_CONTENT = {
    "scope": "C1 implementation",
    "constraints": ["keep public API"],
    "open_questions": [],
    "artifacts": [{"kind": "commit", "ref": "git:abc123"}],
    "next_steps": ["verify"],
}


def _definition(*, body: list[dict] | None = None) -> dict:
    return {
        "schema_version": 2,
        "steps": [
            {"id": "P1", "title": "切片计划", "role": "developer",
             "kind": "plan_slices", "acceptance": ["切片清单完整"]},
            {"id": "deliver", "title": "交付循环", "depends_on": ["P1"],
             "loop": {
                 "kind": "delivery",
                 "concurrency": "serial",
                 "roles": {"impl": "developer", "verify": "tester"},
                 "cycles": {"from_step": "P1"},
                 "body": body if body is not None else BODY,
             }},
        ],
    }


def _conn(tmp_path, definition: dict | None = None):
    conn = connect(str(tmp_path / "loop-edges.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','edges','todo',?,?)", (now, now))
    for slug in ("developer", "tester", "auditor"):
        roles_service.create(conn, slug=slug, display_name=slug, definition={})
    conn.commit()
    wf = wf_service.create_workflow(conn, "T1", definition or _definition())
    return conn, wf["id"]


def _plan() -> dict:
    return {
        "rationale": "two cycles",
        "cycles": [
            {
                "cycle_key": "C1", "title": "C1",
                "delivers": ["d1"], "acceptance": ["a1"],
                "entry": ["read cycle brief"],
                "materials": [{"kind": "note", "ref": "brief-c1",
                               "digest": "sha256:c1", "must_read": True}],
                "slice_order": ["impl", "verify"],
                "entry_logical_step_id": "impl",
            },
            {
                "cycle_key": "C2", "title": "C2",
                "delivers": ["d2"], "acceptance": ["a2"],
                "materials": [{"kind": "note", "ref": "brief-c2",
                               "digest": "sha256:c2", "must_read": True}],
                "slice_order": ["impl", "verify"],
                "entry_logical_step_id": "impl",
                "blocked_by": ["C1"],
            },
        ],
    }


def _publish(conn, wid):
    submitted = plan_service.submit_split_plan(
        conn, wid, "deliver", "P1", _plan())
    return plan_service.publish_split_plan(conn, submitted["plan_id"])


def _slices(conn, wid):
    return {
        (row["cycle_key"], row["logical_step_id"]): dict(row)
        for row in conn.execute(
            "SELECT * FROM workflow_slices WHERE workflow_id=? "
            "AND slice_kind='loop_slice'", (wid,))
    }


def _edges(conn, wid, kind=None):
    sql = ("SELECT * FROM work_item_edges WHERE workflow_id=?")
    params: list = [wid]
    if kind is not None:
        sql += " AND kind=?"
        params.append(kind)
    sql += " ORDER BY kind, source_id, target_id"
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


# ---- Slice coordinates + independent Context Address ----------------------


def test_publish_instantiates_full_coordinates_and_independent_addresses(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        published = _publish(conn, wid)
        cycle_ids = {c["cycle_key"]: c["cycle_id"]
                     for c in published["cycles"]}
        rows = _slices(conn, wid)
        assert set(rows) == {
            ("C1", "impl"), ("C1", "verify"),
            ("C2", "impl"), ("C2", "verify"),
        }
        assert len({row["slice_id"] for row in rows.values()}) == 4
        loop_item_id = next(iter(rows.values()))["loop_item_id"]
        addresses = set()
        for (cycle_key, logical), row in rows.items():
            assert row["cycle_id"] == cycle_ids[cycle_key]
            assert row["cycle_key"] == cycle_key
            assert row["loop_item_id"] == loop_item_id
            assert row["logical_step_id"] == logical
            assert row["step_id"] == loop_item_id
            assert row["slice_index"] == (0 if logical == "impl" else 1)
            assert row["is_entry_slice"] == (1 if logical == "impl" else 0)
            address = context_packet.resolve_address(
                conn, workflow_id=wid, slice_id=row["slice_id"])
            assert address.slice_id == row["slice_id"]
            assert address.loop_item_id == loop_item_id
            assert address.cycle_id == row["cycle_id"]
            assert address.cycle_key == cycle_key
            assert address.logical_step_id == logical
            assert address.is_entry_slice is (logical == "impl")
            addresses.add(address.slice_id)
        assert len(addresses) == 4

        # Each Cycle's entry Slice builds its own first-Slice Context Packet
        # from its own Cycle materials (no sibling/cross-Cycle leakage).
        packets = {
            cycle_key: context_packet.build_context_packet(
                conn, task_id="T1", workflow_id=wid,
                slice_id=rows[(cycle_key, "impl")]["slice_id"],
                role_slug="developer")
            for cycle_key in ("C1", "C2")
        }
        for cycle_key, packet in packets.items():
            assert packet.address.address_type == (
                context_packet.ADDRESS_LOOP_FIRST_SLICE)
            assert packet.address.slice_id == rows[(cycle_key, "impl")]["slice_id"]
            assert packet.address.cycle_id == cycle_ids[cycle_key]
            assert packet.address.logical_step_id == "impl"
            assert f"brief-{cycle_key.lower()}" in packet.render()
        assert (packets["C1"].coordinates()["slice_id"]
                != packets["C2"].coordinates()["slice_id"])
        assert "brief-c2" not in packets["C1"].render()
        assert "brief-c1" not in packets["C2"].render()
    finally:
        conn.close()


# ---- Explicit graph edges + idempotent expansion --------------------------


def test_publish_materializes_explicit_cycle_lane_rework_and_policy_edges(
        tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        published = _publish(conn, wid)
        rows = _slices(conn, wid)
        c1_impl = rows[("C1", "impl")]["slice_id"]
        c1_verify = rows[("C1", "verify")]["slice_id"]
        c2_impl = rows[("C2", "impl")]["slice_id"]
        c2_verify = rows[("C2", "verify")]["slice_id"]

        by_kind = {
            kind: work_item_graph.load_edges(conn, wid, kind=kind)
            for kind in work_item_graph.EDGE_KINDS
        }
        assert set(by_kind) == {
            "dependency", "lane_sequence", "cycle_blocked_by",
            "rework", "failure_policy",
        }

        def pairs(edges):
            return {(e["source_id"], e["target_id"]) for e in edges}

        # Intra-cycle logical-step dependencies + external producer gate.
        dependency_pairs = pairs(by_kind["dependency"])
        assert (c1_impl, c1_verify) in dependency_pairs
        assert (c2_impl, c2_verify) in dependency_pairs
        assert ("P1", c1_impl) in dependency_pairs
        assert ("P1", c2_impl) in dependency_pairs

        # Same Logical Step across Cycles is an explicit Lane sequence.
        assert pairs(by_kind["lane_sequence"]) == {
            (c1_impl, c2_impl), (c1_verify, c2_verify),
        }
        for edge in by_kind["lane_sequence"]:
            assert edge["loop_item_id"] == rows[("C1", "impl")]["loop_item_id"]
            assert edge["logical_step_id"] in ("impl", "verify")

        # C2 is explicitly gated by every member of C1.
        blocked = pairs(by_kind["cycle_blocked_by"])
        assert blocked == {
            (src, dst)
            for src in (c1_impl, c1_verify)
            for dst in (c2_impl, c2_verify)
        }

        # Rework/failure policy is compiled into explicit edges.
        assert pairs(by_kind["rework"]) == {
            (c1_verify, c1_impl), (c2_verify, c2_impl),
        }
        for edge in by_kind["rework"]:
            assert json.loads(edge["policy_json"])["max_rework"] == 2
        policy_sources = {e["source_id"] for e in by_kind["failure_policy"]}
        assert {c1_impl, c1_verify, c2_impl, c2_verify} <= policy_sources

        # Duplicate publish / instantiate / re-expansion are idempotent.
        edge_count = len(work_item_graph.load_edges(conn, wid))
        plan_service.publish_split_plan(conn, published["plan_id"])
        assert loop_slices.instantiate_cycle_slices(
            conn, published["plan_id"]) == []
        from anvil.db import v18x_expand
        v18x_expand.shadow_execution_expand(conn, wid)
        assert len(_slices(conn, wid)) == 4
        assert len(work_item_graph.load_edges(conn, wid)) == edge_count
    finally:
        conn.close()


# ---- First-Slice admission, materials and Working Set ---------------------


def test_new_entry_slice_materials_and_working_set_are_verifiable(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        _publish(conn, wid)
        rows = _slices(conn, wid)
        c1_impl = rows[("C1", "impl")]
        c1_verify = rows[("C1", "verify")]
        c2_impl = rows[("C2", "impl")]

        first_materials = ws_service.entry_material_state(
            conn, c1_impl["slice_id"], attempt_id="A1")
        assert [m["ref"] for m in first_materials] == ["brief-c1"]
        assert first_materials[0]["must_read"] is True
        assert first_materials[0]["read"] is False

        ws_service.record_delivery(
            conn, material_id=first_materials[0]["material_id"],
            slice_id=c1_impl["slice_id"], attempt_id="A1", mode="inline",
            content={"text": "cycle brief c1"})
        ws_service.record_read(
            conn, material_id=first_materials[0]["material_id"],
            slice_id=c1_impl["slice_id"], attempt_id="A1")
        published = ws_service.submit_working_set(
            conn, c1_impl["slice_id"], WS_CONTENT, attempt_id="A1")
        assert published["version"] == 1
        assert published["source_slice_id"] == c1_impl["slice_id"]

        # Subsequent slice binds the published version; C2 stays independent.
        binding = ws_service.bind_working_set(
            conn, c1_verify["slice_id"],
            working_set_id=published["working_set_id"])
        assert binding["version"] == 1
        c2_materials = ws_service.entry_material_state(
            conn, c2_impl["slice_id"], attempt_id="A1")
        assert [m["ref"] for m in c2_materials] == ["brief-c2"]
        assert c2_materials[0]["delivered"] is False
        assert ws_service.resolve_bound_working_set(
            conn, c2_impl["slice_id"]) is None
    finally:
        conn.close()


# ---- Explicit edges drive readiness (not JSON inference) -------------------


def test_readiness_uses_explicit_lane_and_dependency_edges(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        _publish(conn, wid)
        rows = _slices(conn, wid)
        c1_impl = rows[("C1", "impl")]["slice_id"]
        c1_verify = rows[("C1", "verify")]["slice_id"]
        c2_impl = rows[("C2", "impl")]["slice_id"]
        c2_verify = rows[("C2", "verify")]["slice_id"]
        conn.execute(
            "UPDATE workflow_slices SET status='failed' WHERE slice_id=?",
            (c1_impl,))
        conn.execute(
            "UPDATE workflow_slices SET status='approved' WHERE slice_id=?",
            (c1_verify,))
        conn.execute(
            "UPDATE workflow_slices SET status='pending' WHERE slice_id IN (?,?)",
            (c2_impl, c2_verify))
        # Scrub the JSON/coordinate inferences: only explicit edges remain.
        conn.execute(
            "UPDATE workflow_slices SET depends_on_json='[]', "
            "cycle_blocked_by_json='[]', cycle_key=NULL, logical_step_id=NULL "
            "WHERE workflow_id=?", (wid,))
        conn.commit()

        verdicts = readiness.workflow_readiness(conn, wid)
        c2_impl_verdict = verdicts[c2_impl]
        assert isinstance(c2_impl_verdict, readiness.Blocked)
        assert c2_impl_verdict.reason == readiness.LANE_BARRIER
        assert c2_impl_verdict.object_id == c1_impl
        c2_verify_verdict = verdicts[c2_verify]
        assert isinstance(c2_verify_verdict, readiness.Blocked)
        # Explicit cycle_blocked_by edge surfaces the failed C1 member.
        assert c2_verify_verdict.reason == readiness.FAILED_DEPENDENCY
        assert c2_verify_verdict.object_id == c1_impl
    finally:
        conn.close()


def test_readiness_uses_explicit_dependency_edge(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        plan = _plan()
        plan["cycles"][1]["blocked_by"] = []
        submitted = plan_service.submit_split_plan(
            conn, wid, "deliver", "P1", plan)
        plan_service.publish_split_plan(conn, submitted["plan_id"])
        rows = _slices(conn, wid)
        c1_impl = rows[("C1", "impl")]["slice_id"]
        c1_verify = rows[("C1", "verify")]["slice_id"]
        c2_impl = rows[("C2", "impl")]["slice_id"]
        c2_verify = rows[("C2", "verify")]["slice_id"]
        conn.execute(
            "UPDATE workflow_slices SET status='approved' WHERE slice_id IN (?,?)",
            (c1_impl, c1_verify))
        conn.execute(
            "UPDATE workflow_slices SET status='approved' WHERE slice_id='P1'")
        conn.execute(
            "UPDATE workflow_slices SET status='pending' WHERE slice_id IN (?,?)",
            (c2_impl, c2_verify))
        conn.execute(
            "UPDATE workflow_slices SET depends_on_json='[]', "
            "cycle_blocked_by_json='[]', cycle_key=NULL, logical_step_id=NULL "
            "WHERE workflow_id=?", (wid,))
        conn.commit()

        verdicts = readiness.workflow_readiness(conn, wid)
        assert isinstance(verdicts[c2_impl], readiness.Ready)
        assert isinstance(verdicts[c2_verify], readiness.Blocked)
        assert verdicts[c2_verify].reason == readiness.DEPENDENCY
        assert verdicts[c2_verify].object_id == c2_impl
    finally:
        conn.close()


# ---- Nested Loops + first-Slice admission ---------------------------------


NESTED = {
    "steps": [{
        "id": "deliver",
        "title": "交付循环",
        "loop": {
            "concurrency": "serial",
            "cycles": [
                {"key": "c1", "title": "c1", "blocked_by": []},
                {"key": "c2", "title": "c2", "blocked_by": ["c1"]},
            ],
            "body": [
                {"id": "implement", "title": "实现", "role": "developer"},
                {
                    "id": "verify", "title": "验证", "role": "tester",
                    "depends_on": ["implement"],
                    "loop": {
                        "cycles": [
                            {"key": "m1", "title": "m1", "blocked_by": []},
                            {"key": "m2", "title": "m2",
                             "blocked_by": ["m1"]},
                        ],
                        "body": [{
                            "id": "check", "title": "子模块检查",
                            "role": "tester",
                        }],
                    },
                },
            ],
        },
    }],
}


def test_nested_loops_materialize_lane_cycle_edges_and_entry_admission(
        tmp_path):
    conn, wid = _conn(tmp_path, NESTED)
    try:
        rows = {row["slice_id"]: dict(row) for row in conn.execute(
            "SELECT * FROM workflow_slices WHERE workflow_id=? "
            "AND slice_kind='loop_slice'", (wid,))}
        c1_impl = "deliver.c1.implement"
        c2_impl = "deliver.c2.implement"
        c1_m1 = "deliver.c1.verify.m1.check"
        c1_m2 = "deliver.c1.verify.m2.check"
        c2_m1 = "deliver.c2.verify.m1.check"
        c2_m2 = "deliver.c2.verify.m2.check"
        assert set(rows) == {c1_impl, c2_impl, c1_m1, c1_m2, c2_m1, c2_m2}

        # Each Cycle (including nested Cycles) has exactly one entry Slice.
        per_cycle: dict[str, list[dict]] = {}
        for row in rows.values():
            per_cycle.setdefault(row["cycle_id"], []).append(row)
        assert len(per_cycle) == 6
        for members in per_cycle.values():
            entries = [m for m in members if m["is_entry_slice"]]
            assert len(entries) == 1
            assert entries[0]["slice_index"] == 0
        # Entry admission: nested first Slice waits for outer implement.
        assert c1_impl in json.loads(rows[c1_m1]["depends_on_json"])
        assert c2_impl in json.loads(rows[c2_m1]["depends_on_json"])

        edges = work_item_graph.load_edges(conn, wid)
        pairs = {(e["kind"], e["source_id"], e["target_id"]) for e in edges}
        # Lane sequencing inside the outer and both nested Loops.
        assert ("lane_sequence", c1_impl, c2_impl) in pairs
        assert ("lane_sequence", c1_m1, c1_m2) in pairs
        assert ("lane_sequence", c2_m1, c2_m2) in pairs
        # Explicit outer/nested cycle gates.
        assert ("cycle_blocked_by", c1_impl, c2_impl) in pairs
        assert ("cycle_blocked_by", c1_m1, c1_m2) in pairs
        assert ("cycle_blocked_by", c2_m1, c2_m2) in pairs
        # Nested Loop terminal members gate the next outer Cycle entry.
        dep_pairs = {(s, t) for k, s, t in pairs if k == "dependency"}
        assert (c1_impl, c1_m1) in dep_pairs
        assert (c2_impl, c2_m1) in dep_pairs
        assert any(t == c2_impl for s, t in dep_pairs if s in (c1_m1, c1_m2))
        # Every Slice carries a bounded failure policy edge.
        policy_sources = {e["source_id"] for e in edges
                          if e["kind"] == "failure_policy"}
        assert set(rows) <= policy_sources

        # Re-expansion is idempotent for Slices and explicit edges.
        edge_count = len(edges)
        from anvil.db import v18x_expand
        v18x_expand.shadow_execution_expand(conn, wid)
        assert conn.execute(
            "SELECT COUNT(*) FROM workflow_slices WHERE workflow_id=? "
            "AND slice_kind='loop_slice'", (wid,)).fetchone()[0] == 6
        assert len(work_item_graph.load_edges(conn, wid)) == edge_count
    finally:
        conn.close()


# ---- Publish rollback includes explicit edges -----------------------------


def test_publish_failure_rolls_back_slices_cycles_materials_and_edges(
        tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        submitted = plan_service.submit_split_plan(
            conn, wid, "deliver", "P1", _plan())
        before_edges = work_item_graph.load_edges(conn, wid)

        # Fail part-way through edge materialization (after the old P1 edge
        # was deleted and new loop edges began inserting): the whole publish
        # transaction must roll back to the pre-publish state.
        conn.execute(
            "CREATE TRIGGER trg_fail_edge_insert BEFORE INSERT ON "
            "work_item_edges BEGIN SELECT RAISE(ABORT, 'edge insert failed'); "
            "END")
        conn.commit()
        try:
            with pytest.raises(sqlite3.IntegrityError):
                plan_service.publish_split_plan(conn, submitted["plan_id"])
        finally:
            conn.execute("DROP TRIGGER IF EXISTS trg_fail_edge_insert")
            conn.commit()

        assert conn.execute(
            "SELECT COUNT(*) FROM cycles WHERE split_plan_id=?",
            (submitted["plan_id"],)).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM cycle_materials WHERE plan_id=?",
            (submitted["plan_id"],)).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM workflow_slices WHERE workflow_id=? "
            "AND slice_kind='loop_slice'", (wid,)).fetchone()[0] == 0
        after_edges = work_item_graph.load_edges(conn, wid)
        assert after_edges == before_edges
        assert not [
            e for e in after_edges
            if e["kind"] in ("dependency", "lane_sequence",
                             "cycle_blocked_by", "rework")
        ]
        state = conn.execute(
            "SELECT state FROM cycle_split_plans WHERE plan_id=?",
            (submitted["plan_id"],)).fetchone()["state"]
        assert state == "planned"

        # Once the fault is gone the same plan publishes cleanly.
        published = plan_service.publish_split_plan(conn, submitted["plan_id"])
        assert published["state"] == "published"
        assert len(_slices(conn, wid)) == 4
        assert work_item_graph.load_edges(conn, wid, kind="lane_sequence")
    finally:
        conn.close()
