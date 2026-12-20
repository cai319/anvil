"""v1.8x #221: per-address Context Packet hierarchy and manifest.

Public seams under test:
- ``context_packet.build_context_packet`` assembles a packet for each of the
  six address types (flat Slice, loop first Slice, loop subsequent Slice,
  verify Slice, task clarify, reply run);
- required blocks are always delivered whole, optional blocks are trimmed with
  a manifest reason; missing required input blocks (or raises when
  ``allow_blocked`` is false);
- ``context_packet.record`` writes the public ``context_packet`` manifest with
  full address, session/recovery/candidate metadata;
- the HTTP API exposes ``GET /runs/{rid}/context-packet``.
"""
from __future__ import annotations

import json

import pytest

from anvil import config
from anvil.db import connect, open_conn
from anvil.db.v18x_evidence import (
    shadow_agent_evidence,
    shadow_candidate_version,
)
from anvil.services import context_packet
from anvil.services import cycle_split_plan as plan_service
from anvil.services import loop_slices
from anvil.services import roles as roles_service
from anvil.services import workflow as wf_service
from anvil.util import now_iso

pytest.importorskip("anvil.graph")


PLAN = {
    "cycles": [
        {
            "cycle_key": "C1", "title": "C1",
            "delivers": ["impl-done"], "acceptance": ["impl accepted"],
            "entry": ["read cycle brief"],
            "materials": [
                {"kind": "note", "ref": "cycle-brief", "must_read": True},
            ],
            "slice_order": ["impl", "build", "verify"],
            "entry_logical_step_id": "impl",
            "role_overrides": {
                "impl": "developer", "build": "developer", "verify": "tester"},
            "logical_steps": [
                {"logical_step_id": "impl", "title": "实现",
                 "acceptance": ["impl ok"]},
                {"logical_step_id": "build", "title": "构建",
                 "depends_on": ["impl"], "acceptance": ["build ok"]},
                {"logical_step_id": "verify", "title": "验证",
                 "depends_on": ["build"], "acceptance": ["verify ok"],
                 "verifier_role": "auditor"},
            ],
        },
    ]
}

BRIEF = {
    "goal": "让审计员能快速定位 JWT 算法缺陷",
    "true_intent": "降低误报",
    "acceptance": ["覆盖 alg=none"],
    "plan_shape": "loop",
    "weight": "standard",
}


@pytest.fixture
def conn(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "agents").mkdir(parents=True)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    c = connect(str(tmp_path / "packet.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,description,acceptance_json,"
        " created_at,updated_at) VALUES ('T1','ctx','todo','desc','[\"a1\"]',?,?)",
        (now, now))
    for slug in ("developer", "tester", "auditor"):
        roles_service.create(c, slug=slug, display_name=slug, definition={})
    c.commit()
    yield c
    c.close()


def _flat(conn) -> dict:
    return wf_service.create_workflow(conn, "T1", {
        "steps": [{"id": "S1", "title": "flat slice", "role": "developer",
                   "acceptance": ["flat ok"]}],
    })


def _run(conn, wid: str, slice_id: str, *, run_id: str = "R1",
         status: str = "running", stage: str = "work",
         working_set_hash: str | None = None) -> str:
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, step_id,"
        " stage, started_at, working_set_hash) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (run_id, "developer", "T1", status, wid, slice_id, stage,
         now_iso(), working_set_hash))
    conn.commit()
    return run_id


def _loop(conn) -> tuple[str, dict[str, str], str]:
    wid = wf_service.create_workflow(conn, "T1", {
        "steps": [{"id": "P1", "title": "split", "role": "developer",
                   "kind": "plan_slices"}],
    })["id"]
    plan = plan_service.submit_split_plan(conn, wid, "L1", "P1", PLAN)
    published = plan_service.publish_split_plan(conn, plan["plan_id"])
    cycle_id = published["cycles"][0]["cycle_id"]
    slices = {
        row["logical_step_id"]: row["slice_id"]
        for row in loop_slices.cycle_slices(conn, wid, cycle_id)
    }
    return wid, slices, cycle_id


def _confirmed_brief(conn) -> None:
    conn.execute(
        "UPDATE tasks SET clarification_status='confirmed', intent_brief_json=? "
        "WHERE id='T1'", (json.dumps(BRIEF, ensure_ascii=False),))
    conn.commit()


def _names(packet) -> set[str]:
    return {str(block.get("name")) for block in packet.blocks}


def _block(packet, name: str) -> dict:
    return next(b for b in packet.blocks if b.get("name") == name)


# ---- Flat Slice -----------------------------------------------------------


def test_flat_slice_packet_delivers_required_blocks(conn):
    wf = _flat(conn)
    run = _run(conn, wf["id"], "S1")
    packet = context_packet.build_context_packet(
        conn, run_id=run, role_slug="developer")

    assert packet.address.address_type == context_packet.ADDRESS_FLAT_SLICE
    assert packet.address.slice_id == "S1"
    assert packet.address.workflow_id == wf["id"]
    names = _names(packet)
    assert {"slice_contract", "step_entry_acceptance",
            "dependency_evidence", "task_shared"} <= names
    # Flat Slice must not receive cycle fields/materials.
    assert "cycle_spec" not in names
    assert "entry_materials" not in names
    text = packet.render()
    assert "S1" in text and "flat slice" in text and "flat ok" in text


def test_required_blocks_never_trimmed_optional_trimmed_with_reason(conn):
    wf = _flat(conn)
    run = _run(conn, wf["id"], "S1")
    # Optional knowledge/timeline content gives us something to trim.
    from anvil.services import memory
    memory.write_note(
        conn, "developer", "knowledge/T1/snapshot.md",
        "OPTIONALUNIQUE " + "x" * 500, kind="task_snapshot",
        scope="task", task_id="T1")
    conn.commit()

    packet = context_packet.build_context_packet(
        conn, run_id=run, role_slug="developer", budget_chars=60)

    required = [b for b in packet.blocks if b.get("required")]
    assert required
    for block in required:
        assert block["injected"] is True
        assert block["truncated"] is False
    # Budget is too small for optional blocks: dropped blocks live in omitted
    # (and trims) with a reason; packet.blocks is what was actually delivered.
    assert packet.blocks
    assert all(b["injected"] is True for b in packet.blocks)
    assert packet.omitted
    assert any(b["injected"] is False and b["reason"] == "budget"
               for b in packet.omitted)
    assert any(b["reason"] == "budget" for b in packet.trims)
    assert packet.budget_chars == 60
    # Required blocks survive even when their total exceeds the budget.
    assert packet.total_chars > packet.budget_chars or packet.overrun_chars >= 0


# ---- Loop first / subsequent ---------------------------------------------


def test_loop_first_slice_gets_cycle_spec_entry_materials_and_split_plan(conn):
    wid, slices, _cycle_id = _loop(conn)
    packet = context_packet.build_context_packet(
        conn, task_id="T1", workflow_id=wid, slice_id=slices["impl"],
        role_slug="developer")

    assert packet.address.address_type == (
        context_packet.ADDRESS_LOOP_FIRST_SLICE)
    names = _names(packet)
    assert {"cycle_spec", "entry_materials", "split_plan",
            "task_shared"} <= names
    text = packet.render()
    assert "C1" in text and "cycle-brief" in text
    # Sibling Slice raw conversation is forbidden.
    assert "sibling" not in text


def test_loop_subsequent_slice_gets_working_set_and_logical_step_contract(conn):
    wid, slices, _cycle_id = _loop(conn)
    # The entry Slice published a versioned Working Set.
    _run(conn, wid, slices["impl"], run_id="R-IMPL", status="completed",
         working_set_hash="ws-v1")

    packet = context_packet.build_context_packet(
        conn, task_id="T1", workflow_id=wid, slice_id=slices["build"],
        role_slug="developer")

    assert packet.address.address_type == (
        context_packet.ADDRESS_LOOP_SUBSEQUENT_SLICE)
    names = _names(packet)
    assert {"working_set", "logical_step_contract",
            "dependency_outputs"} <= names
    assert "entry_materials" not in names
    assert "ws-v1" in packet.render()


def test_loop_subsequent_slice_is_blocked_without_published_working_set(conn):
    wid, slices, _cycle_id = _loop(conn)
    with pytest.raises(context_packet.MissingRequiredInput) as exc:
        context_packet.build_context_packet(
            conn, task_id="T1", workflow_id=wid, slice_id=slices["build"],
            role_slug="developer")
    assert "working_set" in exc.value.missing

    packet = context_packet.build_context_packet(
        conn, task_id="T1", workflow_id=wid, slice_id=slices["build"],
        role_slug="developer", allow_blocked=True)
    assert packet.blocked is True
    assert "working_set" in packet.missing_required


# ---- Verify Slice ---------------------------------------------------------


def test_verify_slice_gets_candidate_acceptance_and_agent_evidence(conn):
    wid, slices, _cycle_id = _loop(conn)
    verify_id = slices["verify"]
    shadow_candidate_version(
        conn, workflow_id=wid, slice_id=verify_id, kind="git",
        ref="git:abc123", created_at=now_iso())
    shadow_agent_evidence(
        conn, task_id="T1", workflow_id=wid, slice_id=verify_id,
        payload=[{"check": "suite passed"}], submitted_at=now_iso())
    conn.commit()

    packet = context_packet.build_context_packet(
        conn, task_id="T1", workflow_id=wid, slice_id=verify_id,
        role_slug="tester")

    assert packet.address.address_type == context_packet.ADDRESS_VERIFY_SLICE
    names = _names(packet)
    assert {"candidate_version", "acceptance_rules",
            "agent_evidence", "prior_findings"} <= names
    text = packet.render()
    assert "git:abc123" in text and "suite passed" in text
    # Implementer raw conversation is not injected.
    assert "raw implementer" not in text


def test_verify_slice_reads_candidate_and_evidence_from_dependencies(conn):
    wid, slices, _cycle_id = _loop(conn)
    build_id = slices["build"]
    verify_id = slices["verify"]
    shadow_candidate_version(
        conn, workflow_id=wid, slice_id=build_id, kind="git",
        ref="git:dependency123", created_at=now_iso())
    shadow_agent_evidence(
        conn, task_id="T1", workflow_id=wid, slice_id=build_id,
        payload=[{"check": "dependency suite passed"}],
        submitted_at=now_iso())
    conn.commit()

    packet = context_packet.build_context_packet(
        conn, task_id="T1", workflow_id=wid, slice_id=verify_id,
        role_slug="tester")

    assert packet.address.address_type == context_packet.ADDRESS_VERIFY_SLICE
    assert packet.missing_required == ()
    names = _names(packet)
    assert {"candidate_version", "acceptance_rules",
            "agent_evidence", "prior_findings"} <= names
    text = packet.render()
    assert "git:dependency123" in text
    assert "dependency suite passed" in text
    assert build_id in text
    assert "raw implementer" not in text


def test_verify_slice_blocks_without_candidate_instead_of_fail_open(conn):
    wid, slices, _cycle_id = _loop(conn)
    build_id = slices["build"]
    verify_id = slices["verify"]
    shadow_agent_evidence(
        conn, task_id="T1", workflow_id=wid, slice_id=build_id,
        payload=[{"check": "evidence without immutable candidate"}],
        submitted_at=now_iso())
    conn.commit()

    with pytest.raises(context_packet.MissingRequiredInput) as exc:
        context_packet.build_context_packet(
            conn, task_id="T1", workflow_id=wid, slice_id=verify_id,
            role_slug="tester")
    assert "candidate_version" in exc.value.missing

    packet = context_packet.build_context_packet(
        conn, task_id="T1", workflow_id=wid, slice_id=verify_id,
        role_slug="tester", allow_blocked=True)
    assert packet.blocked is True
    assert "candidate_version" in packet.missing_required
    assert "evidence without immutable candidate" in packet.render()


def test_verify_slice_still_blocks_without_any_evidence(conn):
    wid, slices, _cycle_id = _loop(conn)
    with pytest.raises(context_packet.MissingRequiredInput) as exc:
        context_packet.build_context_packet(
            conn, task_id="T1", workflow_id=wid,
            slice_id=slices["verify"], role_slug="tester")
    assert "agent_evidence" in exc.value.missing


# ---- Task clarify / Reply Run --------------------------------------------


def test_task_clarify_packet_delivers_brief_roster_and_plan_shape(conn):
    _confirmed_brief(conn)
    packet = context_packet.build_context_packet(
        conn, task_id="T1", role_slug="developer", stage="clarify")

    assert packet.address.address_type == context_packet.ADDRESS_TASK_CLARIFY
    names = _names(packet)
    assert {"intent_brief", "understanding_contract", "roster",
            "plan_shape"} <= names
    text = packet.render()
    assert BRIEF["goal"] in text and "loop" in text


def test_task_clarify_first_run_allows_missing_draft_brief(conn):
    packet = context_packet.build_context_packet(
        conn, task_id="T1", role_slug="developer", stage="clarify")

    assert packet.address.address_type == context_packet.ADDRESS_TASK_CLARIFY
    assert "intent_brief" in _names(packet)
    assert "尚无；本轮开始建立" in packet.render()


def test_task_planning_is_blocked_when_brief_missing(conn):
    with pytest.raises(context_packet.MissingRequiredInput) as exc:
        context_packet.build_context_packet(
            conn, task_id="T1", role_slug="developer", stage="planning")
    assert "intent_brief" in exc.value.missing


def test_reply_run_packet_delivers_addresses_message_and_scope(conn):
    reply = {
        "source": {"task_id": "T1", "slice_id": "S1", "stage": "work"},
        "target": {"task_id": "T1", "slice_id": "S1", "stage": "work"},
        "handled": {"task_id": "T1", "slice_id": "S1", "stage": "work"},
        "message": "REPLYUNIQUE 请补充复现步骤",
        "reply_scope": "slice",
        "candidate_version_id": "git:def456",
    }
    packet = context_packet.build_context_packet(
        conn, task_id="T1", role_slug="developer", stage="reply",
        reply=reply)

    assert packet.address.address_type == context_packet.ADDRESS_REPLY_RUN
    names = _names(packet)
    assert {"reply_addresses", "message", "authorized_candidate",
            "reply_scope"} <= names
    text = packet.render()
    assert "REPLYUNIQUE" in text and "git:def456" in text
    assert packet.candidate_version == "git:def456"


def test_reply_run_is_blocked_without_reply_context(conn):
    with pytest.raises(context_packet.MissingRequiredInput) as exc:
        context_packet.build_context_packet(
            conn, task_id="T1", role_slug="developer", stage="reply")
    assert "reply_addresses" in exc.value.missing
    assert "message" in exc.value.missing


# ---- Warm packet ----------------------------------------------------------


def test_warm_packet_only_delivers_increment(conn):
    wf = _flat(conn)
    run = _run(conn, wf["id"], "S1")
    packet = context_packet.build_context_packet(
        conn, run_id=run, role_slug="developer", warm=True,
        wake_note="WARMNOTE 从安全等待点继续")

    assert packet.warm is True
    assert "WARMNOTE" in packet.render()
    # No cold-only required blocks are repeated.
    assert "slice_contract" not in _names(packet)


# ---- Manifest -------------------------------------------------------------

def test_manifest_records_address_blocks_trims_session_recovery_candidate(conn):
    wf = _flat(conn)
    run = _run(conn, wf["id"], "S1")
    shadow_candidate_version(
        conn, workflow_id=wf["id"], slice_id="S1", kind="git",
        ref="git:candidate1", created_at=now_iso())
    conn.commit()
    packet = context_packet.build_context_packet(
        conn, run_id=run, role_slug="developer", budget_chars=60,
        requested_session_mode="fresh", actual_session_mode="fresh",
        recovery_location="checkpoint:42", recovery_point_verified=True,
        candidate_version_id="git:candidate1")

    manifest_id = context_packet.record(conn, packet)
    assert manifest_id is not None
    row = conn.execute(
        "SELECT * FROM context_manifests WHERE id=?", (manifest_id,)).fetchone()
    assert row["kind"] == "context_packet"
    assert row["address_type"] == context_packet.ADDRESS_FLAT_SLICE
    assert row["workflow_id"] == wf["id"]
    assert row["slice_id"] == "S1"
    assert row["run_id"] == "R1"
    assert row["requested_session_mode"] == "fresh"
    assert row["actual_session_mode"] == "fresh"
    assert row["recovery_location"] == "checkpoint:42"
    assert row["recovery_point_verified"] == 1
    assert row["candidate_version_id"] == "git:candidate1"

    payload = json.loads(row["context_packet_json"])
    assert payload["address"]["slice_id"] == "S1"
    blocks = json.loads(row["blocks_json"])
    omitted = json.loads(row["omitted_json"])
    assert any(b.get("required") for b in blocks)
    assert all(b.get("injected") is True for b in blocks)
    assert any(b.get("reason") == "budget" for b in omitted)
    assert any(b.get("reason") == "budget" for b in payload["trims"])
    assert payload["omitted"] == omitted
    # Text bodies are never persisted.
    assert all("text" not in b for b in blocks + omitted)


@pytest.mark.asyncio
async def test_context_packet_api_returns_public_packet(client, app):
    from tests.conftest import human_headers

    conn = open_conn(app.state.db_path)
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES ('T-API','api','todo',?,?)", (now, now))
        roles_service.create(conn, slug="developer", display_name="dev",
                             definition={})
        conn.execute(
            "INSERT INTO runs (id,role_slug,task_id,status,started_at) "
            "VALUES ('R-API','developer','T-API','running',?)", (now,))
        conn.commit()
        packet = context_packet.build_context_packet(
            conn, run_id="R-API", task_id="T-API", role_slug="developer",
            stage="clarify", allow_blocked=True)
        context_packet.record(conn, packet)
        conn.commit()
    finally:
        conn.close()

    response = await client.get(
        "/api/v1/runs/R-API/context-packet", headers=human_headers())
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["kind"] == "context_packet"
    assert body["address_type"] == context_packet.ADDRESS_TASK_CLARIFY
    assert body["context_packet"]["address"]["address_type"] == (
        context_packet.ADDRESS_TASK_CLARIFY)

    missing = await client.get(
        "/api/v1/runs/NOPE/context-packet", headers=human_headers())
    assert missing.status_code == 404


# ---- #482: canonical address validation, forbidden blocks, fail-closed ----


def test_context_address_validate_reports_illegal_coordinates():
    flat = context_packet.ContextAddress(
        address_type=context_packet.ADDRESS_FLAT_SLICE,
        task_id="T1", workflow_id="W1", slice_id="S1",
        cycle_id="C1", logical_step_id="LS")
    errors = flat.validate()
    assert any("cycle" in err or "loop" in err for err in errors)
    assert any("logical_step_id" in err for err in errors)

    verify = context_packet.ContextAddress(
        address_type=context_packet.ADDRESS_VERIFY_SLICE, slice_id="S1")
    errors = verify.validate()
    assert any("task_id" in err for err in errors)
    assert any("workflow_id" in err for err in errors)

    unknown = context_packet.ContextAddress(address_type="mystery")
    assert any("unknown address type" in err for err in unknown.validate())


def test_cross_workflow_slice_address_is_rejected_with_actionable_error(conn):
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T2','other','todo',?,?)", (now, now))
    conn.commit()
    wf_a = wf_service.create_workflow(conn, "T1", {
        "steps": [{"id": "SA", "title": "a", "role": "developer",
                   "acceptance": ["ok"]}]})
    wf_b = wf_service.create_workflow(conn, "T2", {
        "steps": [{"id": "SB", "title": "b", "role": "developer",
                   "acceptance": ["ok"]}]})
    # Run belongs to workflow A but claims a Slice from workflow B.
    _run(conn, wf_a["id"], "SB", run_id="R-CROSS")
    conn.commit()

    with pytest.raises(context_packet.InvalidContextAddress) as exc:
        context_packet.build_context_packet(
            conn, run_id="R-CROSS", role_slug="developer")
    message = str(exc.value)
    assert "SB" in message and wf_b["id"] in message
    assert "rejected" in message.lower()

    with pytest.raises(context_packet.InvalidContextAddress):
        context_packet.build_context_packet(
            conn, task_id="T1", workflow_id=wf_a["id"], slice_id="SB",
            role_slug="developer")


def test_cross_task_and_cross_workflow_run_coordinates_are_rejected(conn):
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T2','other','todo',?,?)", (now, now))
    conn.commit()
    wf_a = wf_service.create_workflow(conn, "T1", {
        "steps": [{"id": "SA", "title": "a", "role": "developer",
                   "acceptance": ["ok"]}]})
    wf_b = wf_service.create_workflow(conn, "T2", {
        "steps": [{"id": "SB", "title": "b", "role": "developer",
                   "acceptance": ["ok"]}]})
    with pytest.raises(context_packet.InvalidContextAddress) as exc:
        context_packet.build_context_packet(
            conn, task_id="T1", workflow_id=wf_b["id"], slice_id="SB",
            role_slug="developer")
    assert "T2" in str(exc.value) or "task" in str(exc.value).lower()
    # Valid workflow on T1 still works.
    packet = context_packet.build_context_packet(
        conn, task_id="T1", workflow_id=wf_a["id"], slice_id="SA",
        role_slug="developer")
    assert packet.address.workflow_id == wf_a["id"]


def test_forbidden_blocks_fail_closed(conn, monkeypatch):
    wf = _flat(conn)
    run = _run(conn, wf["id"], "S1")
    monkeypatch.setitem(
        context_packet.FORBIDDEN_BLOCKS,
        context_packet.ADDRESS_FLAT_SLICE,
        ("cycle_spec", "slice_contract"))
    with pytest.raises(context_packet.ForbiddenBlockIncluded) as exc:
        context_packet.build_context_packet(conn, run_id=run,
                                            role_slug="developer")
    message = str(exc.value)
    assert "slice_contract" in message
    assert "forbidden" in message.lower()


def test_missing_required_error_is_actionable(conn):
    wid, slices, _cycle = _loop(conn)
    with pytest.raises(context_packet.MissingRequiredInput) as exc:
        context_packet.build_context_packet(
            conn, task_id="T1", workflow_id=wid, slice_id=slices["build"],
            role_slug="developer")
    message = str(exc.value)
    assert "working_set" in message
    assert "required" in message.lower()
    assert "retry" in message.lower() or "provide" in message.lower()


def test_manifest_explain_records_sources_versions_trims_and_degrade_reason(conn):
    wf = _flat(conn)
    run = _run(conn, wf["id"], "S1")
    from anvil.services import memory
    memory.write_note(
        conn, "developer", "knowledge/T1/snapshot.md",
        "MANIFEST-OPTIONAL " + "x" * 500, kind="task_snapshot",
        scope="task", task_id="T1")
    conn.commit()
    packet = context_packet.build_context_packet(
        conn, run_id=run, role_slug="developer", budget_chars=60,
        requested_session_mode="resume", actual_session_mode="fresh")
    manifest_id = context_packet.record(conn, packet)
    rows = context_packet.list_for_run(conn, run)
    row = next(r for r in rows if r["id"] == manifest_id)
    doc = context_packet.explain_manifest(row)

    # Delivered blocks record source + version; omitted/trims record budget.
    blocks = {b["name"]: b for b in doc["blocks"]}
    assert blocks["slice_contract"]["source"] == "S1"
    assert blocks["slice_contract"]["version"]
    assert blocks["task_shared"]["source"] == "T1"
    assert doc["omitted"]
    assert doc["trims"]
    assert all(b["injected"] is True for b in doc["blocks"])
    # Session degrade reason is recorded both top-level and inside session.
    assert doc["degrade_reason"]
    assert doc["session"]["reason"] == doc["degrade_reason"]
    assert doc["session"]["requested_mode"] == "resume"
    assert doc["session"]["actual_mode"] == "fresh"


def test_planning_rotation_keeps_brief_indices_and_run_checkpoint(conn):
    from anvil.services import runs
    brief = dict(BRIEF, acceptance=["甲；乙", "丙"])
    conn.execute("UPDATE tasks SET clarification_status='confirmed', "
                 "intent_brief_json=? WHERE id='T1'", (json.dumps(brief),))
    run = runs.create_run(conn, "developer", "T1", stage="planning",
                          prompt="[anvil:plan]")
    def render():
        return context_packet.build_context_packet(
            conn, run_id=run["id"], budget_chars=800).render()

    path = f"work/workflow-{run['id']}.json"
    first = render()
    assert "1. 甲；乙" in first and "2. 丙" in first
    assert "brief_refs" in first and path in first
    assert "board validate" in first
    conn.execute("UPDATE runs SET context_rotation_count=1 WHERE id=?", (run["id"],))
    resumed = render()
    assert path in resumed and "第 1 次轮换" in resumed
    assert "board drafts" in resumed and "board validate" in resumed
    assert path not in context_packet.build_context_packet(
        conn, task_id="T1", role_slug="developer", stage="clarify").render()


def test_planning_upgrade_preserves_extra_constraint_without_stale_protocol():
    protocol = context_packet.stage_protocol("planning")
    first, rest = protocol.split("\n", 1)
    old = first + "\n旧规则\n" + rest
    prompt = "[anvil:plan]\n" + old + "\n\n## 规划约束\n只读"
    assert context_packet.strip_stage_input(
        prompt, "planning", protocol) == "## 规划约束\n只读"
    assert context_packet.strip_stage_input(
        "[anvil:plan]\n保留自定义输入", "planning", protocol) == "保留自定义输入"


def test_slice_rotation_reconciles_only_matching_cold_manifest(conn):
    from anvil.services import ledger

    wid = _flat(conn)["id"]
    rid = _run(conn, wid, "S1")

    def packet(candidate="candidate-A", **kwargs):
        return context_packet.build_context_packet(
            conn, run_id=rid, candidate_version_id=candidate, **kwargs)

    first = packet()
    assert "rotation_progress" not in _names(first)
    assert context_packet.record(conn, first)
    conn.execute("UPDATE runs SET context_rotation_count=1 WHERE id=?", (rid,))
    ledger.emit(conn, "message.comment", task_id="T1", workflow_id=wid,
                slice_id="S1", run_id=rid, attempt_id=rid, actor_type="role",
                actor="developer", payload={"body": "private-progress-body"})
    resumed = packet(budget_chars=1)
    assert "本轮输入与上次交付一致" in resumed.render()
    assert "本轮已记录评论 1 条" in resumed.render()
    assert "private-progress-body" not in resumed.render()
    assert not resumed.recovery_point_verified
    assert "rotation_progress" not in _names(packet(warm=True))
    for stale in [packet("candidate-B"), packet("candidate-C")]:
        assert "输入已变化" in stale.render()
        assert "本轮已记录评论" not in stale.render()
    conn.execute("UPDATE runs SET role_snapshot_digest='changed' WHERE id=?", (rid,))
    assert "输入已变化" in packet().render()
    other = _run(conn, wid, "S1", run_id="R2")
    conn.execute("UPDATE runs SET context_rotation_count=1 WHERE id=?", (other,))
    fresh = context_packet.build_context_packet(conn, run_id=other)
    assert "无可核对的交付记录" in fresh.render()


@pytest.mark.parametrize("blocked", [True, False])
def test_rotation_does_not_skip_a_broken_cold_delivery(conn, blocked):
    rid = _run(conn, _flat(conn)["id"], "S1")
    original = context_packet.build_context_packet(conn, run_id=rid)
    assert context_packet.record(conn, original)
    latest = context_packet.record(conn, original)
    if blocked:
        conn.execute("UPDATE context_manifests SET delivery_status='blocked' WHERE id=?", (latest,))
    else:
        conn.execute("UPDATE context_manifests SET context_packet_json='{' WHERE id=?", (latest,))
    conn.execute("UPDATE runs SET context_rotation_count=1 WHERE id=?", (rid,))
    resumed = context_packet.build_context_packet(conn, run_id=rid)
    assert "无可核对的交付记录" in resumed.render()


def test_rotation_rechecks_new_upstream_run_even_if_working_set_is_unchanged(conn):
    wid, slices, _ = _loop(conn)

    def publish(run_id):
        _run(conn, wid, slices["impl"], run_id=run_id, status="completed",
             working_set_hash="ws-v1")

    publish("initial")
    rid = _run(conn, wid, slices["build"])
    packet = context_packet.build_context_packet(conn, run_id=rid)
    context_packet.record(conn, packet)
    conn.execute("UPDATE runs SET context_rotation_count=1 WHERE id=?", (rid,))
    assert "输入与上次交付一致" in context_packet.build_context_packet(
        conn, run_id=rid).render()
    publish("replacement")
    assert "输入已变化" in context_packet.build_context_packet(conn, run_id=rid).render()


def test_warm_loop_packet_skips_cold_dependency_reads(conn):
    wid, slices, _ = _loop(conn)
    rid = _run(conn, wid, slices["build"])
    queries = []
    conn.set_trace_callback(queries.append)
    try:
        packet = context_packet.build_context_packet(conn, run_id=rid, warm=True)
    finally:
        conn.set_trace_callback(None)
    assert packet.warm
    assert not any("step_id IN (SELECT value FROM json_each" in q for q in queries)
    assert sum(q.startswith("SELECT * FROM runs WHERE id=") for q in queries) == 1
