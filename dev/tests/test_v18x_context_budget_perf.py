"""#483: Context Packet budget-ordered trimming and batched source loading.

Public seams under test:
- ``context_packet.build_context_packet`` builds optional blocks per source with
  priorities, trims/omits the lowest-priority sources first under budget
  pressure, and never truncates required blocks;
- ``context_packet.record`` / ``explain_manifest`` preserve each source's
  priority, source/version metadata and per-item trim/omission record;
- dependency, material and evidence loading is batched (query count does not
  grow with row count) and duplicate source assembly is avoided.
"""
from __future__ import annotations

import json

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import context_packet, ledger, memory
from anvil.services import roles as roles_service
from anvil.services import workflow as wf_service
from anvil.util import now_iso

pytest.importorskip("anvil.graph")


@pytest.fixture
def env(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "agents" / "developer").mkdir(parents=True)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    conn = connect(str(tmp_path / "budget-perf.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,description,acceptance_json,"
        " created_at,updated_at) VALUES ('T1','ctx','todo','desc','[\"a1\"]',?,?)",
        (now, now))
    roles_service.create(conn, slug="developer", display_name="developer",
                         definition={})
    roles_service.create(conn, slug="auditor", display_name="auditor",
                         definition={})
    conn.commit()
    yield conn
    conn.close()


def _flat_flow(conn) -> dict:
    return wf_service.create_workflow(conn, "T1", {
        "steps": [{"id": "S1", "title": "flat slice", "role": "developer",
                   "acceptance": ["flat ok"]}],
    })


def _run(conn, workflow_id: str, slice_id: str, *, run_id: str = "R1",
         stage: str = "work") -> str:
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, step_id,"
        " stage, started_at) VALUES (?,?,?,?,?,?,?,?)",
        (run_id, "developer", "T1", "running", workflow_id, slice_id, stage,
         now_iso()))
    conn.commit()
    return run_id


def _seed_optional_sources(conn, tmp_path) -> None:
    """Create deterministic optional sources with distinct raw priorities."""
    principles = config.AGENTS_DIR / "developer" / "PRINCIPLES.md"
    principles.write_text("PRINCIPLE-KEEP 准则正文", encoding="utf-8")
    memory.write_note(
        conn, "developer", "knowledge/T1/snapshot.md",
        "SNAPSHOT-LOW " + "x" * 1200, kind="task_snapshot",
        scope="task", task_id="T1")
    ledger.emit_activity(
        conn, kind="comment", task_id="T1", role_slug="pm",
        payload={"body": "MESSAGE-TIMELINE"})
    conn.commit()


def _required_baseline(conn, workflow_id: str) -> int:
    """Required-block delivery size at budget 0 (required blocks always ship)."""
    packet = context_packet.build_context_packet(
        conn, task_id="T1", workflow_id=workflow_id, slice_id="S1",
        role_slug="developer", budget_chars=0)
    assert packet.blocks
    assert all(block.get("required") for block in packet.blocks)
    return packet.total_chars


def test_budget_shortage_trims_optional_sources_by_priority(env, tmp_path):
    conn = env
    wf = _flat_flow(conn)
    _run(conn, wf["id"], "S1")
    _seed_optional_sources(conn, tmp_path)
    required_chars = _required_baseline(conn, wf["id"])

    # Enough for the highest-priority optional source (role_principles,
    # priority 8) but not the large lower-priority snapshot (priority 20).
    packet = context_packet.build_context_packet(
        conn, run_id="R1", role_slug="developer",
        budget_chars=required_chars + 40)

    delivered = {b["name"]: b for b in packet.blocks}
    omitted = {b["name"]: b for b in packet.omitted}
    assert delivered["role_principles"]["injected"] is True
    assert delivered["role_principles"]["priority"] == 8
    assert "PRINCIPLE-KEEP" in packet.render()
    # Lower-priority sources are omitted individually, never as one giant
    # truncated knowledge/timeline blob.
    assert "task_snapshot" in omitted
    assert omitted["task_snapshot"]["priority"] == 20
    assert omitted["task_snapshot"]["reason"] == "budget"
    assert omitted["task_snapshot"]["injected"] is False
    assert "workflow" in omitted and omitted["workflow"]["priority"] == 50
    assert "recent_messages" in omitted
    assert omitted["recent_messages"]["priority"] == 30
    # No single aggregated knowledge/timeline block swallowed the budget.
    assert not ({"knowledge", "timeline"} & set(delivered))
    # Required blocks remain intact.
    for block in packet.blocks:
        if block.get("required"):
            assert block["injected"] is True
            assert block["truncated"] is False


def test_budget_truncation_records_per_source_priority_and_manifest(env, tmp_path):
    conn = env
    wf = _flat_flow(conn)
    _run(conn, wf["id"], "S1")
    _seed_optional_sources(conn, tmp_path)
    required_chars = _required_baseline(conn, wf["id"])

    # After role_principles (32 chars incl. separator) there is room for 700
    # chars of the snapshot, which is larger than its 600-char minimum.
    packet = context_packet.build_context_packet(
        conn, run_id="R1", role_slug="developer",
        budget_chars=required_chars + 32 + 700)

    delivered = {b["name"]: b for b in packet.blocks}
    omitted = {b["name"]: b for b in packet.omitted}
    assert delivered["role_principles"]["reason"] == "included"
    snapshot = delivered["task_snapshot"]
    assert snapshot["injected"] is True
    assert snapshot["truncated"] is True
    assert snapshot["reason"] == "truncated"
    assert snapshot["priority"] == 20
    assert snapshot["source"] == "task_snapshot"
    assert snapshot["chars"] < 1200
    assert "SNAPSHOT-LOW" in packet.render()

    # Every optional source keeps its priority and source metadata in both
    # delivered and omitted manifest entries; trims mirror the same records.
    all_optional = {
        **{k: v for k, v in delivered.items() if not v.get("required")},
        **omitted,
    }
    expected_priorities = {
        "role_principles": 8, "task_snapshot": 20, "unread_inbox": 25,
        "recent_messages": 30, "workflow": 50, "workflow_status": 50,
    }
    for name, priority in expected_priorities.items():
        assert name in all_optional, name
        assert all_optional[name]["priority"] == priority, name
        assert all_optional[name]["source"], name
    assert omitted["unread_inbox"]["reason"] == "budget"
    trims = {b["name"]: b for b in packet.trims}
    assert trims["task_snapshot"]["priority"] == 20
    assert trims["unread_inbox"]["priority"] == 25

    manifest_id = context_packet.record(conn, packet)
    row = next(r for r in context_packet.list_for_run(conn, "R1")
               if r["id"] == manifest_id)
    doc = context_packet.explain_manifest(row)
    doc_delivered = {b["name"]: b for b in doc["blocks"]}
    doc_omitted = {b["name"]: b for b in doc["omitted"]}
    assert doc_delivered["task_snapshot"]["priority"] == 20
    assert doc_delivered["task_snapshot"]["truncated"] is True
    assert doc_omitted["recent_messages"]["priority"] == 30
    assert any(t["name"] == "task_snapshot" and t["priority"] == 20
               for t in doc["trims"])
    # Manifest still stores no body text.
    assert all("text" not in b for b in doc["blocks"] + doc["omitted"])


def test_zero_budget_delivers_required_whole_and_records_overrun(env, tmp_path):
    conn = env
    wf = _flat_flow(conn)
    _run(conn, wf["id"], "S1")
    _seed_optional_sources(conn, tmp_path)
    required_chars = _required_baseline(conn, wf["id"])

    packet = context_packet.build_context_packet(
        conn, run_id="R1", role_slug="developer", budget_chars=0)

    assert packet.budget_chars == 0
    assert packet.total_chars == required_chars
    assert packet.overrun_chars == required_chars
    assert {b["name"] for b in packet.blocks} == {
        "task_shared", "slice_contract", "step_entry_acceptance",
        "dependency_evidence", "evidence_contract"}
    assert all(b["required"] and not b["truncated"] for b in packet.blocks)
    assert packet.omitted
    assert all(b["injected"] is False and b["reason"] == "budget"
               for b in packet.omitted)
    assert all(b["priority"] is not None for b in packet.omitted)
    assert "PRINCIPLE-KEEP" not in packet.render()


def test_exact_remaining_budget_keeps_highest_priority_source_whole(
        env, tmp_path):
    conn = env
    wf = _flat_flow(conn)
    _run(conn, wf["id"], "S1")
    _seed_optional_sources(conn, tmp_path)
    required_chars = _required_baseline(conn, wf["id"])

    # role_principles renders as heading + line (31 chars), plus the 2-char
    # separator before it.
    packet = context_packet.build_context_packet(
        conn, run_id="R1", role_slug="developer",
        budget_chars=required_chars + 31 + 2)

    delivered = {b["name"]: b for b in packet.blocks}
    assert delivered["role_principles"]["reason"] == "included"
    assert delivered["role_principles"]["truncated"] is False
    assert delivered["role_principles"]["chars"] == 31
    assert packet.total_chars == packet.budget_chars
    assert {b["name"] for b in packet.omitted} >= {"task_snapshot", "workflow"}


def test_warm_budget_keeps_delta_by_priority_and_records_omission(env):
    conn = env
    wf = _flat_flow(conn)
    _run(conn, wf["id"], "S1")

    full = context_packet.build_context_packet(
        conn, run_id="R1", role_slug="developer", warm=True,
        wake_note="WARMNOTE 从安全等待点继续",
        recovery_point_verified=True, recovery_location="sess-1")
    assert {b["name"] for b in full.blocks} == {"wake_note", "task_state"}

    packet = context_packet.build_context_packet(
        conn, run_id="R1", role_slug="developer", warm=True,
        wake_note="WARMNOTE 从安全等待点继续",
        recovery_point_verified=True, recovery_location="sess-1",
        budget_chars=50)

    delivered = {b["name"]: b for b in packet.blocks}
    omitted = {b["name"]: b for b in packet.omitted}
    assert delivered["wake_note"]["priority"] == 10
    assert delivered["wake_note"]["reason"] == "included"
    assert "WARMNOTE" in packet.render()
    assert omitted["task_state"]["priority"] == 40
    assert omitted["task_state"]["reason"] == "budget"
    assert packet.overrun_chars == 0
    assert packet.trims


# ---- batched source loading and duplicate-assembly guards -----------------


def _record_queries(conn, fn):
    statements: list[str] = []
    conn.set_trace_callback(statements.append)
    try:
        result = fn()
    finally:
        conn.set_trace_callback(None)
    return result, statements


def _multi_step_flat(conn, task_id: str, step_count: int) -> dict:
    if task_id != "T1":
        now = now_iso()
        conn.execute(
            "INSERT INTO tasks (id,title,status,description,acceptance_json,"
            " created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (task_id, "ctx", "todo", "desc", '["a1"]', now, now))
        conn.commit()
    return wf_service.create_workflow(conn, task_id, {
        "steps": [
            {"id": f"S{i}", "title": f"step {i}", "role": "developer",
             "acceptance": ["ok"]}
            for i in range(1, step_count + 1)
        ],
    })


def _flat_packet_with_deps(conn, task_id: str, dep_count: int
                           ) -> tuple[dict, int]:
    wf = _multi_step_flat(conn, task_id, dep_count + 1)
    deps = [f"S{i}" for i in range(2, dep_count + 2)]
    conn.execute(
        "UPDATE workflow_slices SET depends_on_json=? "
        "WHERE workflow_id=? AND slice_id='S1'",
        (json.dumps(deps), wf["id"]))
    conn.commit()
    # Warm one-time lazy schema/index initialization before counting.
    context_packet.build_context_packet(
        conn, task_id=task_id, workflow_id=wf["id"], slice_id="S1",
        role_slug="developer")
    packet, statements = _record_queries(
        conn,
        lambda: context_packet.build_context_packet(
            conn, task_id=task_id, workflow_id=wf["id"], slice_id="S1",
            role_slug="developer"))
    return packet, len(statements)


def test_dependency_loading_query_count_is_constant_in_dependency_count(env):
    conn = env
    small_packet, small_queries = _flat_packet_with_deps(conn, "T1", 1)
    large_packet, large_queries = _flat_packet_with_deps(conn, "T2", 8)

    assert "S2" in small_packet.render()
    for dep in ("S2", "S3", "S8", "S9"):
        assert dep in large_packet.render()
    # Per-dependency slice/run queries would add at least 2*7 statements.
    assert large_queries == small_queries, (
        f"dependency N+1: {large_queries} queries for 8 deps vs "
        f"{small_queries} for 1")


def test_task_shared_packet_assembles_task_knowledge_once(env):
    conn = env
    wf = _flat_flow(conn)
    _run(conn, wf["id"], "S1")
    _seed_optional_sources(conn, tmp_path=None)

    packet, statements = _record_queries(
        conn,
        lambda: context_packet.build_context_packet(
            conn, run_id="R1", role_slug="developer"))
    assert "task_shared" in {b["name"] for b in packet.blocks}
    list_queries = [
        sql for sql in statements
        if "FROM task_knowledge WHERE task_id IN" in sql
    ]
    # Task knowledge is rendered into task_shared once; the optional context
    # builder must not assemble the same source a second time.
    assert len(list_queries) == 1, list_queries


def _ensure_task(conn, task_id: str) -> None:
    if conn.execute("SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone():
        return
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,description,acceptance_json,"
        " created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
        (task_id, "ctx", "todo", "desc", '["a1"]', now, now))
    conn.commit()


def _loop_plan(material_count: int, extra_steps: int = 0) -> dict:
    materials = [
        {"kind": "note", "ref": f"brief-{i}", "must_read": i == 0}
        for i in range(material_count)
    ]
    logical_steps = [
        {"logical_step_id": "impl", "title": "实现",
         "acceptance": ["impl ok"]},
        {"logical_step_id": "verify", "title": "验证",
         "depends_on": ["impl"], "acceptance": ["verify ok"],
         "verifier_role": "auditor"},
    ]
    role_overrides = {"impl": "developer", "verify": "developer"}
    slice_order = ["impl", "verify"]
    for i in range(extra_steps):
        step_id = f"extra{i}"
        logical_steps.append({
            "logical_step_id": step_id, "title": f"extra {i}",
            "depends_on": ["impl"], "acceptance": [f"extra{i} ok"],
        })
        role_overrides[step_id] = "developer"
        slice_order.append(step_id)
    return {
        "cycles": [{
            "cycle_key": "C1", "title": "C1",
            "delivers": ["impl-done"], "acceptance": ["impl accepted"],
            "entry": ["read cycle brief"],
            "materials": materials,
            "slice_order": slice_order,
            "entry_logical_step_id": "impl",
            "role_overrides": role_overrides,
            "logical_steps": logical_steps,
        }],
    }


def _loop_fixture(conn, task_id: str, *, material_count: int,
                  extra_steps: int = 0) -> tuple[str, dict, str]:
    from anvil.services import cycle_split_plan as plan_service
    from anvil.services import loop_slices

    _ensure_task(conn, task_id)
    wid = wf_service.create_workflow(conn, task_id, {
        "steps": [{"id": "P1", "title": "split", "role": "developer",
                   "kind": "plan_slices"}],
    })["id"]
    plan = plan_service.submit_split_plan(
        conn, wid, f"L-{task_id}", "P1",
        _loop_plan(material_count, extra_steps))
    published = plan_service.publish_split_plan(conn, plan["plan_id"])
    cycle_id = published["cycles"][0]["cycle_id"]
    slices = {
        row["logical_step_id"]: row["slice_id"]
        for row in loop_slices.cycle_slices(conn, wid, cycle_id)
    }
    return wid, slices, cycle_id


def test_material_loading_query_count_is_constant_in_material_count(env):
    conn = env
    small = _loop_fixture(conn, "T1", material_count=1)
    large = _loop_fixture(conn, "T2", material_count=10)

    def _build(task_id, wid, slice_id):
        return lambda: context_packet.build_context_packet(
            conn, task_id=task_id, workflow_id=wid, slice_id=slice_id,
            role_slug="developer")

    # Warm one-time lazy schema/index initialization before counting.
    _build("T1", small[0], small[1]["impl"])()
    small_packet, small_statements = _record_queries(
        conn, _build("T1", small[0], small[1]["impl"]))
    large_packet, large_statements = _record_queries(
        conn, _build("T2", large[0], large[1]["impl"]))

    assert "brief-0" in small_packet.render()
    assert "brief-9" in large_packet.render()
    assert len(large_statements) == len(small_statements)


def test_evidence_loading_query_count_is_constant_in_row_count(env):
    from anvil.db.v18x_evidence import (
        shadow_agent_evidence, shadow_candidate_version,
    )

    conn = env
    small = _loop_fixture(conn, "T1", material_count=1)
    large = _loop_fixture(conn, "T2", material_count=1)
    now = now_iso()
    for task_id, fixture, count in (
            ("T1", small, 1), ("T2", large, 10)):
        wid, slices, _cycle = fixture
        verify_id = slices["verify"]
        shadow_candidate_version(
            conn, workflow_id=wid, slice_id=verify_id, kind="git",
            ref=f"git:{verify_id}", created_at=now)
        for i in range(count):
            shadow_agent_evidence(
                conn, task_id=task_id, workflow_id=wid, slice_id=verify_id,
                payload=[{"check": f"suite {i}"}], submitted_at=now)
    conn.commit()

    def _build(task_id, fixture):
        wid, slices, _cycle = fixture
        return lambda: context_packet.build_context_packet(
            conn, task_id=task_id, workflow_id=wid,
            slice_id=slices["verify"], role_slug="developer")

    # Warm one-time lazy schema/index initialization before counting.
    _build("T1", small)()
    small_packet, small_statements = _record_queries(
        conn, _build("T1", small))
    large_packet, large_statements = _record_queries(
        conn, _build("T2", large))

    assert "suite 0" in small_packet.render()
    assert "agent_evidence" in {b["name"] for b in large_packet.blocks}
    assert len(large_statements) == len(small_statements)


def test_loop_subsequent_working_set_query_count_is_constant_in_deps(env):
    conn = env
    loop_wid, slices, _cycle = _loop_fixture(
        conn, "T1", material_count=1, extra_steps=7)
    target = slices["verify"]
    dep_ids = [slices["impl"]] + [
        slices[f"extra{i}"] for i in range(7)]
    for index, dep_id in enumerate(dep_ids):
        conn.execute(
            "UPDATE workflow_slices SET status='approved' WHERE workflow_id=? "
            "AND slice_id=?", (loop_wid, dep_id))
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, workflow_id,"
            " step_id, stage, started_at, working_set_hash) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (f"R-DEP-{index}", "developer", "T1", "completed", loop_wid,
             dep_id, "work", now_iso(), f"ws-dep-{index}"))
    conn.commit()

    def _count(dep_count: int) -> int:
        conn.execute(
            "UPDATE workflow_slices SET depends_on_json=? WHERE workflow_id=? "
            "AND slice_id=?",
            (json.dumps(dep_ids[:dep_count]), loop_wid, target))
        conn.commit()
        packet, statements = _record_queries(
            conn,
            lambda: context_packet.build_context_packet(
                conn, task_id="T1", workflow_id=loop_wid, slice_id=target,
                role_slug="developer", allow_blocked=True))
        assert packet
        return len(statements)

    # Warm one-time lazy initialization, then compare independent counts.
    _count(1)
    assert _count(8) == _count(1)
