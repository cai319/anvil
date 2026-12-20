"""#507: automatic self-heal for non-evidence deterministic Context gaps."""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

from anvil import config
from anvil.db import connect
from anvil.db.v18x_evidence import (
    shadow_agent_evidence,
    shadow_candidate_version,
)
from anvil.services import context_packet
from anvil.services import context_preflight as preflight
from anvil.services import cycle_split_plan as plan_service
from anvil.services import evidence_remediation as remed
from anvil.services import human_todos
from anvil.services import loop_slices
from anvil.services import roles as roles_service
from anvil.services import workflow as wf_service
from anvil.services import workflow_state
from anvil.util import now_iso, parse_utc

from tests.conftest import seed_task_row as _task


def _producer_contract(**overrides) -> dict:
    req = {
        "id": "E1",
        "kind": "file",
        "description": "核心实现证据：变更文件:行号与测试复现输出",
        "acceptance_refs": ["实现完成", "验证通过"],
        "deliverables": ["reports/s1.md"],
    }
    req.update(overrides.pop("requirement", {}))
    policy = {
        "required": True,
        "allowed_kinds": ["artifact", "manifest"],
        "preferred_kind": "artifact",
        "source": "deliverables",
    }
    policy.update(overrides.pop("candidate_policy", {}))
    contract = {"contract_version": 1, "requirements": [req],
                "candidate_policy": policy}
    contract.update(overrides)
    return contract


def _verify_contract(**overrides) -> dict:
    contract = {
        "required_evidence_refs": [
            {"step_id": "S1", "requirement_id": "E1"}],
        "acceptance_refs": ["验证通过"],
        "method": "独立复现并打开交付件核对文件:行号",
    }
    contract.update(overrides)
    return contract


def _structured_loop_definition() -> dict:
    return {
        "weight": "standard",
        "steps": [
            {"id": "P1", "title": "切片计划", "role": "lead",
             "kind": "plan_slices", "acceptance": ["切片计划完整"]},
            {
                "id": "deliver", "title": "交付循环", "role": "dev",
                "depends_on": ["P1"], "entry": ["计划已发布"],
                "acceptance": ["本轮交付完成"],
                "loop": {
                    "loop_key": "L1", "kind": "delivery",
                    "cycles": ["seed"],
                    "body": [
                        {"id": "impl", "title": "实现", "role": "dev",
                         "depends_on": [], "entry": ["拿到切片"],
                         "acceptance": ["实现完成", "验证通过"],
                         "evidence_contract": _producer_contract(
                             requirement={
                                 "deliverables": ["reports/slice.md"]})},
                        {"id": "polish", "title": "整理交付", "role": "dev",
                         "depends_on": ["impl"], "entry": ["实现完成"],
                         "acceptance": ["实现完成", "验证通过"],
                         "deliverables": ["reports/polish.md"],
                         "evidence_contract": _producer_contract(
                             requirement={
                                 "deliverables": ["reports/polish.md"]})},
                        {"id": "verify", "title": "独立验证", "role": "qa",
                         "depends_on": ["impl", "polish"],
                         "entry": ["实现完成"],
                         "acceptance": ["验证通过"],
                         "verification_contract": _verify_contract(
                             required_evidence_refs=[
                                 {"step_id": "impl", "requirement_id": "E1"},
                                 {"step_id": "polish",
                                  "requirement_id": "E1"}])},
                    ],
                },
            },
        ],
    }


def _flat_definition() -> dict:
    return {
        "weight": "standard",
        "steps": [
            {
                "id": "S1", "title": "实现登录", "role": "dev",
                "depends_on": [], "acceptance": ["实现完成", "验证通过"],
                "evidence_contract": _producer_contract(),
            },
            {
                "id": "S2", "title": "独立验证", "role": "qa",
                "depends_on": ["S1"], "acceptance": ["验证通过"],
                "verification_contract": _verify_contract(),
            },
        ],
    }


@pytest.fixture
def conn(tmp_path, monkeypatch):
    data = tmp_path / "runtime-context-repair-data"
    monkeypatch.setattr(config, "TASK_WORKSPACES_DIR",
                        data / "task-workspaces")
    monkeypatch.setattr(config, "ROLE_SNAPSHOT_PINNING_ENABLED", False)
    c = connect(str(tmp_path / "runtime-context-repair.db"))
    _task(c)
    roles_service.create(
        c, slug="dev", display_name="dev",
        definition={"concurrency": {"max_parallel": 4}})
    for slug in ("qa", "lead"):
        roles_service.create(c, slug=slug, display_name=slug, definition={})
    yield c
    c.close()


def _approve(conn, wid: str, slice_id: str, *, summary: str = "") -> None:
    now = now_iso()
    workflow_state.transition_step(
        conn, wid, slice_id, "approved", from_statuses=("pending",),
        fields={"ended_at": now, "summary": summary or f"完成 {slice_id}"},
        now=now)
    conn.commit()


def _publish_two_cycle_loop(conn):
    wf = wf_service.create_workflow(conn, "T1", _structured_loop_definition())
    plan = plan_service.submit_split_plan(conn, wf["id"], "L1", "P1", {
        "cycles": [
            {
                "cycle_key": "C1", "title": "C1",
                "delivers": ["C1 交付"], "acceptance": ["C1 验收通过"],
                "materials": [{"kind": "note", "ref": "C1 scope"}],
                "slice_order": ["impl", "polish", "verify"],
                "logical_steps": [
                    {"logical_step_id": "impl"},
                    {"logical_step_id": "polish"},
                    {"logical_step_id": "verify"},
                ],
            },
            {
                "cycle_key": "C2", "title": "C2",
                "delivers": ["C2 交付"], "acceptance": ["C2 验收通过"],
                "materials": [{"kind": "note", "ref": "C2 scope"}],
                "slice_order": ["impl", "polish", "verify"],
                "logical_steps": [
                    {"logical_step_id": "impl"},
                    {"logical_step_id": "polish"},
                    {"logical_step_id": "verify"},
                ],
            },
        ],
    })
    published = plan_service.publish_split_plan(conn, plan["plan_id"])
    by_key = {
        cycle["cycle_key"]: cycle for cycle in published["cycles"]
    }
    slices = {}
    for key, cycle in by_key.items():
        slices[key] = {
            row["logical_step_id"]: row["slice_id"]
            for row in loop_slices.cycle_slices(conn, wf["id"],
                                                cycle["cycle_id"])
        }
    return wf, by_key, slices


def _runtime_loop_definition() -> dict:
    return {
        "schema_version": 2,
        "steps": [
            {"id": "P1", "title": "切片计划", "role": "lead",
             "kind": "plan_slices", "acceptance": ["切片计划完整"]},
            {
                "id": "deliver", "title": "交付循环", "depends_on": ["P1"],
                "acceptance": ["本轮交付完成"],
                "loop": {
                    "loop_key": "L1", "kind": "delivery",
                    "concurrency": "serial",
                    "roles": {"impl": "dev", "verify": "qa"},
                    "cycles": {"from_step": "P1"},
                    "body": [
                        {"id": "impl", "title": "实现", "role": "dev",
                         "acceptance": ["实现完成", "验证通过"],
                         "evidence_contract": _producer_contract(
                             requirement={
                                 "deliverables": ["reports/slice.md"]})},
                        {"id": "verify", "title": "独立验证", "role": "qa",
                         "depends_on": ["impl"],
                         "acceptance": ["验证通过"],
                         "verification_contract": _verify_contract(
                             required_evidence_refs=[
                                 {"step_id": "impl",
                                  "requirement_id": "E1"}])},
                    ],
                },
            },
        ],
    }


def _runtime_loop_setup(conn):
    from tests.conftest import advance_workflow as _advance
    wf = wf_service.create_workflow(conn, "T1", _runtime_loop_definition())
    started = _advance(conn, wf)
    assert started == ["P1"]
    wf = wf_service.apply_slice_plan(
        conn, wf["id"], "P1", "lead",
        {"rationale": "按模块盘点", "cycles": [{
            "key": "C1", "title": "切片 C1",
            "delivers": ["C1 交付"], "acceptance": ["C1 验收通过"],
            "entry": ["C1 基线快照可读"],
            "materials": [{"kind": "note", "ref": "C1 scope"}],
        }]})
    cycles = {row["cycle_key"]: dict(row) for row in conn.execute(
        "SELECT * FROM cycles WHERE workflow_id=?", (wf["id"],)).fetchall()}
    cycle = cycles["C1"]
    slices = {
        row["logical_step_id"]: row["slice_id"]
        for row in loop_slices.cycle_slices(
            conn, wf["id"], cycle["cycle_id"])
    }
    return wf, cycle, slices


class _Starter:
    def __init__(self, conn, wid: str):
        self.conn = conn
        self.wid = wid
        self.calls: list[dict] = []

    def __call__(self, role, task_id, prompt, step, commit=True):
        sid = str(step.get("slice_id") or step.get("step_id"))
        run_id = f"ctx-run-{sid}-{len(self.calls) + 1}"
        self.calls.append({"role": role, "slice_id": sid,
                           "run_id": run_id, "prompt": prompt})
        self.conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
            "step_id, stage, started_at, origin, requested_session_mode) "
            "VALUES (?,?,?,'created',?,?,?,?,?,?)",
            (run_id, role, task_id, self.wid, sid, "work",
             now_iso(), "remediation", "fresh_with_handoff"))
        return {"id": run_id}


def _starter(conn, wid: str) -> _Starter:
    return _Starter(conn, wid)


def _slices(conn, wid: str) -> dict[str, dict]:
    return {str(r["slice_id"]): dict(r) for r in conn.execute(
        "SELECT * FROM workflow_slices WHERE workflow_id=?", (wid,)).fetchall()}


def _runs(conn) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM runs ORDER BY rowid").fetchall()]


def _events(conn, event_type: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM events WHERE event_type=? ORDER BY id",
        (event_type,)).fetchall()
    out = []
    for row in rows:
        data = dict(row)
        data["payload"] = json.loads(row["payload_json"] or "{}")
        out.append(data)
    return out


def _definition_snapshot(conn, wid: str) -> dict:
    row = conn.execute(
        "SELECT definition_json, definition_hash, status FROM workflows "
        "WHERE id=?", (wid,)).fetchone()
    return dict(row)


def test_missing_split_plan_and_entry_materials_rebuilt_idempotently(conn):
    wf, cycles, slices = _publish_two_cycle_loop(conn)
    _approve(conn, wf["id"], "P1", summary="切片计划完成")
    cycle_id = cycles["C1"]["cycle_id"]
    slice_id = slices["C1"]["impl"]
    plan_id = cycles["C1"]["split_plan_id"]
    conn.execute(
        "UPDATE cycles SET split_plan_id='PLAN-MISSING', entry_json='[]' "
        "WHERE cycle_id=?", (cycle_id,))
    conn.execute("DELETE FROM cycle_materials WHERE cycle_id=?", (cycle_id,))
    conn.commit()
    for row in conn.execute(
            "SELECT slice_id FROM workflow_slices WHERE workflow_id=? "
            "AND slice_id<>? AND status='pending'", (wf["id"], slice_id)
    ).fetchall():
        _skip(conn, wf["id"], row["slice_id"])
    conn.commit()
    definition_before = _definition_snapshot(conn, wf["id"])
    starter = _starter(conn, wf["id"])

    before = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id=slice_id, task_id="T1",
        role_slug="dev")
    assert before["status"] == "missing_required"
    assert {"split_plan", "entry_materials"} <= set(before["missing_blocks"])

    report = remed.scan_workflows(conn, starter=starter)

    assert any(item.get("slice_id") == slice_id
               for item in report["completed"])
    assert starter.calls == []
    assert _runs(conn) == []
    cycle_row = conn.execute(
        "SELECT split_plan_id FROM cycles WHERE cycle_id=?",
        (cycle_id,)).fetchone()
    assert cycle_row["split_plan_id"] == plan_id
    assert conn.execute(
        "SELECT COUNT(*) FROM cycle_materials WHERE cycle_id=?",
        (cycle_id,)).fetchone()[0] > 0
    after = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id=slice_id, task_id="T1",
        role_slug="dev")
    assert after["status"] == "ok", after
    packet = context_packet.build_context_packet(
        conn, task_id="T1", workflow_id=wf["id"], slice_id=slice_id,
        role_slug="dev")
    names = {block.get("name") for block in packet.blocks}
    assert {"split_plan", "entry_materials", "cycle_spec"} <= names
    # Context remediation read model populated and consistent.
    state = remed.active_for_workflow(conn, wf["id"])[0]
    assert state["status"] == remed.STATUS_COMPLETED
    assert state["strategy"] == "context_remediation"
    assert int(state["round"]) == 1
    assert state["next_at"] is None
    started = _events(conn, "context.remediation.started")
    completed = _events(conn, "context.remediation.completed")
    assert started and completed
    assert started[0]["payload"]["strategy"] == "context_remediation"
    assert "split_plan" in started[0]["payload"]["missing_blocks"]
    assert _events(conn, "evidence.remediation.started") == []
    # Approved definition and approvals untouched; no fabricated evidence or
    # HumanTodo.
    assert _definition_snapshot(conn, wf["id"]) == definition_before
    assert human_todos.list_todos(conn) == []
    assert conn.execute(
        "SELECT COUNT(*) FROM agent_evidence WHERE workflow_id=?",
        (wf["id"],)).fetchone()[0] == 0

    from anvil.services import slices as slices_service
    body = slices_service.read_model(conn, wf["id"])
    by_id = {s["slice_id"]: s for s in body["slices"]}
    assert by_id[slice_id]["context_remediation_in_progress"] is False
    assert by_id[slice_id]["context_remediation_count"] == 1
    assert by_id[slice_id]["context_remediation_strategy"] == (
        "context_remediation")
    assert by_id[slice_id]["evidence_remediation_count"] == 0
    cycle = {c["cycle_key"]: c for c in body["cycles"]}["C1"]
    assert cycle["context_remediation_in_progress"] is False
    assert cycle["context_remediation_count"] == 1

    # Repair is restart-safe/idempotent and the repaired Slice auto-continues.
    events_before = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    again = remed.scan_workflows(conn, starter=starter)
    assert again["started"] == [] and again["completed"] == []
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == (
        events_before)
    advance = wf_service.advance(conn, wf["id"], starter=starter)
    assert slice_id in advance["started"]


def _skip(conn, wid: str, slice_id: str) -> None:
    now = now_iso()
    workflow_state.transition_step(
        conn, wid, slice_id, "skipped", from_statuses=("pending",),
        fields={"ended_at": now}, now=now)
    conn.commit()


def test_missing_entry_materials_rebuilt_from_canonical_loop_data(conn):
    wf, cycles, slices = _publish_two_cycle_loop(conn)
    _approve(conn, wf["id"], "P1", summary="切片计划完成")
    cycle_id = cycles["C1"]["cycle_id"]
    slice_id = slices["C1"]["impl"]
    conn.execute("DELETE FROM cycle_materials WHERE cycle_id=?", (cycle_id,))
    conn.commit()
    for row in conn.execute(
            "SELECT slice_id FROM workflow_slices WHERE workflow_id=? "
            "AND slice_id<>? AND status='pending'", (wf["id"], slice_id)
    ).fetchall():
        _skip(conn, wf["id"], row["slice_id"])
    conn.commit()
    definition_before = _definition_snapshot(conn, wf["id"])
    starter = _starter(conn, wf["id"])

    before = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id=slice_id, task_id="T1",
        role_slug="dev")
    assert before["status"] == "missing_required"
    assert before["missing_blocks"] == ["entry_materials"]

    report = remed.scan_workflows(conn, starter=starter)

    assert any(item.get("slice_id") == slice_id
               for item in report["completed"])
    assert starter.calls == []
    assert _runs(conn) == []
    refs = [row["ref"] for row in conn.execute(
        "SELECT ref FROM cycle_materials WHERE cycle_id=?", (cycle_id,))]
    assert "C1 scope" in refs
    after = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id=slice_id, task_id="T1",
        role_slug="dev")
    assert after["status"] == "ok", after
    state = remed.active_for_workflow(conn, wf["id"])[0]
    assert state["strategy"] == "context_remediation"
    assert state["status"] == remed.STATUS_COMPLETED
    started = _events(conn, "context.remediation.started")
    assert started and started[0]["payload"]["missing_blocks"] == [
        "entry_materials"]
    actions = started[0]["payload"]["rebuild_actions"]
    assert any(item.get("action") == "rebuild_entry_materials"
               for item in actions)
    assert "entry_materials" in started[0]["payload"]["rebuilt_blocks"]
    assert _definition_snapshot(conn, wf["id"]) == definition_before
    assert human_todos.list_todos(conn) == []

    # Same gap, same physical Slice, new occurrence. History is immutable.
    conn.execute("DELETE FROM cycle_materials WHERE cycle_id=?", (cycle_id,))
    conn.commit()
    again = remed.scan_workflows(conn, starter=starter)
    assert len(again["completed"]) == 1
    assert preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id=slice_id, task_id="T1",
        role_slug="dev")["status"] == "ok"
    assert not remed.scan_workflows(conn, starter=starter)["completed"]
    history = remed.active_for_workflow(conn, wf["id"])
    assert len(history) == 2
    assert history[0]["remediation_id"] == state["remediation_id"]
    assert history[1]["remediation_id"] != state["remediation_id"]
    assert all(row["status"] == remed.STATUS_COMPLETED for row in history)
    assert not starter.calls


def test_missing_working_set_rebuilt_canonically_and_auto_continues(conn):
    from anvil.services import working_set as ws_service
    wf, cycles, slices = _publish_two_cycle_loop(conn)
    _approve(conn, wf["id"], "P1", summary="切片计划完成")
    _approve(conn, wf["id"], slices["C1"]["impl"],
             summary="实现完成，交付 reports/slice.md")
    slice_id = slices["C1"]["polish"]
    for row in conn.execute(
            "SELECT slice_id FROM workflow_slices WHERE workflow_id=? "
            "AND slice_id<>? AND status='pending'", (wf["id"], slice_id)
    ).fetchall():
        _skip(conn, wf["id"], row["slice_id"])
    conn.commit()
    definition_before = _definition_snapshot(conn, wf["id"])
    starter = _starter(conn, wf["id"])

    before = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id=slice_id, task_id="T1",
        role_slug="dev")
    assert before["status"] == "missing_required"
    assert "working_set" in before["missing_blocks"]

    report = remed.scan_workflows(conn, starter=starter)

    assert any(item.get("slice_id") == slice_id
               for item in report["completed"])
    assert starter.calls == []
    assert _runs(conn) == []
    bound = ws_service.resolve_bound_working_set(conn, slice_id)
    assert bound is not None
    assert bound["version"] == 1
    ws = ws_service.get_working_set(conn, bound["working_set_id"])
    assert ws is not None and ws["status"] == "published"
    content = json.loads(ws["content_json"])
    assert content["derived_from"] == "canonical_cycle"
    assert content["source_slice_id"] == slices["C1"]["impl"]
    assert "C1" in content["scope"]
    assert any("reports/slice.md" in str(item)
               for item in content["artifacts"])
    assert "C1 验收通过" in content["constraints"]
    after = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id=slice_id, task_id="T1",
        role_slug="dev")
    assert after["status"] == "ok", after
    packet = context_packet.build_context_packet(
        conn, task_id="T1", workflow_id=wf["id"], slice_id=slice_id,
        role_slug="dev")
    assert "working_set" in {b.get("name") for b in packet.blocks}
    assert "已发布 Working Set" in packet.text
    state = remed.active_for_workflow(conn, wf["id"])[0]
    assert state["strategy"] == "context_remediation"
    started = _events(conn, "context.remediation.started")
    assert any(item.get("action") == "rebuild_working_set"
               for item in started[0]["payload"]["rebuild_actions"])
    assert "working_set" in started[0]["payload"]["rebuilt_blocks"]
    # No fabricated evidence/candidate, definition unchanged, no HumanTodo.
    assert _definition_snapshot(conn, wf["id"]) == definition_before
    assert human_todos.list_todos(conn) == []
    assert conn.execute(
        "SELECT COUNT(*) FROM agent_evidence WHERE workflow_id=?",
        (wf["id"],)).fetchone()[0] == 0
    # Read model context fields populated on Slice/Cycle/Task.
    from anvil.services import slices as slices_service
    from anvil.services import tasks as tasks_service
    body = slices_service.read_model(conn, wf["id"])
    polish = {s["slice_id"]: s for s in body["slices"]}[slice_id]
    assert polish["context_remediation_count"] == 1
    assert polish["context_remediation_in_progress"] is False
    assert polish["context_remediation_strategy"] == "context_remediation"
    assert polish["context_remediation_next_at"] is None
    task = tasks_service.get(conn, "T1")
    assert task["context_remediation_count"] >= 1
    assert task["context_remediation_in_progress"] is False

    # Repaired Slice auto-continues through scheduler advance.
    advance = wf_service.advance(conn, wf["id"], starter=starter)
    assert slice_id in advance["started"]
    assert starter.calls[0]["slice_id"] == slice_id


def _shadow_evidence(conn, wid: str, slice_id: str, payload: list) -> None:
    shadow_agent_evidence(
        conn, task_id="T1", workflow_id=wid, slice_id=slice_id,
        payload=payload, submitted_at=now_iso())
    conn.commit()


def _shadow_candidate(conn, wid: str, slice_id: str) -> None:
    shadow_candidate_version(
        conn, workflow_id=wid, slice_id=slice_id, kind="artifact",
        ref="artifact:" + "a" * 64, digest="a" * 64, created_at=now_iso())
    conn.commit()


def test_derived_acceptance_rules_rebuilt_without_extra_slice(conn,
                                                              monkeypatch):
    wf = wf_service.create_workflow(conn, "T1", _flat_definition())
    _approve(conn, wf["id"], "S1", summary="实现完成")
    _shadow_evidence(conn, wf["id"], "S1",
                     [{"kind": "file", "ref": "reports/s1.md",
                       "requirement_id": "E1"}])
    _shadow_candidate(conn, wf["id"], "S1")
    original = context_packet._render_acceptance_rules

    def strict_rules(row, cycle):
        rules = json.loads(((row or {}).get("acceptance_json")) or "[]")
        if not rules and cycle:
            rules = cycle.get("acceptance") or []
        if not rules:
            return ""
        return original(row, cycle)

    monkeypatch.setattr(context_packet, "_render_acceptance_rules",
                        strict_rules)
    workflow_state.update_step_fields(
        conn, wf["id"], "S2", {"acceptance_json": "[]"}, now=now_iso())
    conn.commit()
    definition_before = _definition_snapshot(conn, wf["id"])
    slice_count_before = conn.execute(
        "SELECT COUNT(*) FROM workflow_slices WHERE workflow_id=?",
        (wf["id"],)).fetchone()[0]
    starter = _starter(conn, wf["id"])

    before = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id="S2", task_id="T1",
        role_slug="qa")
    assert before["status"] == "missing_required"
    assert "acceptance_rules" in before["missing_blocks"]
    assert before["fallback_origin"] == "integrity_repair"
    assert before["strategy"] == "context_remediation"
    action = next(item for item in before["missing"]
                  if item["name"] == "acceptance_rules")
    assert action["category"] == "derived"
    assert action["action"] == "rebuild_derived_blocks"

    report = remed.scan_workflows(conn, starter=starter)

    assert any(item.get("slice_id") == "S2"
               for item in report["completed"])
    assert starter.calls == []
    assert _runs(conn) == []
    row = conn.execute(
        "SELECT acceptance_json FROM workflow_slices WHERE workflow_id=? "
        "AND slice_id='S2'", (wf["id"],)).fetchone()
    assert json.loads(row["acceptance_json"]) == ["验证通过"]
    after = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id="S2", task_id="T1",
        role_slug="qa")
    assert after["status"] == "ok", after
    assert conn.execute(
        "SELECT COUNT(*) FROM workflow_slices WHERE workflow_id=?",
        (wf["id"],)).fetchone()[0] == slice_count_before
    assert _definition_snapshot(conn, wf["id"]) == definition_before
    assert human_todos.list_todos(conn) == []
    started = _events(conn, "context.remediation.started")
    assert started
    actions = started[0]["payload"]["rebuild_actions"]
    assert any(item.get("action") == "rebuild_derived_blocks"
               for item in actions)
    assert "acceptance_rules" in started[0]["payload"]["rebuilt_blocks"]
    assert _events(conn, "evidence.remediation.started") == []


def test_derived_dependency_outputs_rebuilt_without_extra_slice(conn,
                                                                monkeypatch):
    from anvil.services import working_set as ws_service
    wf, cycles, slices = _publish_two_cycle_loop(conn)
    _approve(conn, wf["id"], "P1", summary="切片计划完成")
    _approve(conn, wf["id"], slices["C1"]["impl"], summary="实现完成")
    slice_id = slices["C1"]["polish"]
    for row in conn.execute(
            "SELECT slice_id FROM workflow_slices WHERE workflow_id=? "
            "AND slice_id<>? AND status='pending'", (wf["id"], slice_id)
    ).fetchall():
        _skip(conn, wf["id"], row["slice_id"])
    conn.commit()
    cycle_id = cycles["C1"]["cycle_id"]
    published = ws_service.publish_working_set(
        conn, cycle_id,
        {"scope": "C1 scope", "constraints": ["C1 验收通过"],
         "open_questions": [], "artifacts": ["reports/slice.md"],
         "next_steps": ["verify"]},
        source_slice_id=slices["C1"]["impl"], submitter="test")
    ws_service.bind_working_set(
        conn, slice_id, working_set_id=published["working_set_id"],
        bound_by="test")
    original = context_packet._render_dependencies

    def strict_deps(deps):
        return original(deps) if deps else ""

    monkeypatch.setattr(context_packet, "_render_dependencies",
                        strict_deps)
    workflow_state.update_step_fields(
        conn, wf["id"], slice_id, {"depends_on_json": "[]"},
        now=now_iso())
    conn.commit()
    definition_before = _definition_snapshot(conn, wf["id"])
    slice_count_before = conn.execute(
        "SELECT COUNT(*) FROM workflow_slices WHERE workflow_id=?",
        (wf["id"],)).fetchone()[0]
    starter = _starter(conn, wf["id"])

    before = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id=slice_id, task_id="T1",
        role_slug="dev")
    assert before["status"] == "missing_required"
    assert "dependency_outputs" in before["missing_blocks"]
    assert before["strategy"] == "context_remediation"
    assert before["fallback_origin"] == "integrity_repair"

    report = remed.scan_workflows(conn, starter=starter)

    assert any(item.get("slice_id") == slice_id
               for item in report["completed"])
    assert starter.calls == []
    assert _runs(conn) == []
    after = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id=slice_id, task_id="T1",
        role_slug="dev")
    assert after["status"] == "ok", after
    deps = json.loads(conn.execute(
        "SELECT depends_on_json FROM workflow_slices WHERE workflow_id=? "
        "AND slice_id=?", (wf["id"], slice_id)).fetchone()["depends_on_json"])
    assert deps == [slices["C1"]["impl"]]
    assert conn.execute(
        "SELECT COUNT(*) FROM workflow_slices WHERE workflow_id=?",
        (wf["id"],)).fetchone()[0] == slice_count_before
    assert _definition_snapshot(conn, wf["id"]) == definition_before
    assert human_todos.list_todos(conn) == []


def test_derived_prior_findings_rebuild_creates_no_slice_or_run(conn):
    from anvil.services import context_repair
    wf = wf_service.create_workflow(conn, "T1", _flat_definition())
    slice_row = conn.execute(
        "SELECT * FROM workflow_slices WHERE workflow_id=? AND slice_id='S2'",
        (wf["id"],)).fetchone()
    runs_before = len(_runs(conn))
    slices_before = conn.execute(
        "SELECT COUNT(*) FROM workflow_slices WHERE workflow_id=?",
        (wf["id"],)).fetchone()[0]
    result = context_repair.repair_context(
        conn, wf["id"], dict(slice_row),
        [{"name": "prior_findings", "block": "prior_findings",
          "category": "derived", "action": "rebuild_derived_blocks"}],
        now=now_iso())
    conn.commit()
    assert result["applied"]
    assert result["applied"][0]["action"] == "rebuild_derived_blocks"
    assert len(_runs(conn)) == runs_before
    assert conn.execute(
        "SELECT COUNT(*) FROM workflow_slices WHERE workflow_id=?",
        (wf["id"],)).fetchone()[0] == slices_before


def _finish_attempt_failed(conn, wid: str, sid: str, *,
                           status: str = "failed") -> None:
    row = _slices(conn, wid)[sid]
    if row.get("run_id"):
        conn.execute("UPDATE runs SET status='failed' WHERE id=?",
                     (row["run_id"],))
    workflow_state.transition_step(
        conn, wid, sid, status, from_statuses=("running",),
        fields={"ended_at": now_iso(), "failure_reason": "agent_error"},
        now=now_iso())
    conn.commit()


def _future(seconds: float = 120.0) -> str:
    from anvil.util import now_utc
    return (now_utc() + timedelta(seconds=seconds)).isoformat()


def test_missing_split_plan_reruns_producer_then_escalates_with_backoff(
        conn, monkeypatch):
    monkeypatch.setattr(config, "EVIDENCE_REMEDIATION_BACKOFF_SECONDS", 10.0)
    monkeypatch.setattr(config, "EVIDENCE_REMEDIATION_MAX_BACKOFF_SECONDS", 30.0)
    wf, cycle, slices = _runtime_loop_setup(conn)
    entry_slice = slices["impl"]
    cycle_id = cycle["cycle_id"]
    # No persisted Split Plan anywhere: mechanical rebuild cannot recover it,
    # so the engine must rerun the approved Split Planner producer Slice.
    conn.execute("DELETE FROM cycle_split_plans WHERE workflow_id=?",
                 (wf["id"],))
    conn.execute(
        "UPDATE cycles SET split_plan_id='PLAN-MISSING' WHERE cycle_id=?",
        (cycle_id,))
    conn.execute(
        "UPDATE workflow_steps SET plan_json=NULL WHERE workflow_id=? "
        "AND step_id='P1'", (wf["id"],))
    conn.execute(
        "UPDATE workflow_slices SET plan_json=NULL WHERE workflow_id=? "
        "AND slice_id='P1'", (wf["id"],))
    conn.commit()
    definition_before = _definition_snapshot(conn, wf["id"])
    starter = _starter(conn, wf["id"])

    first = remed.try_remediate(
        conn, workflow_id=wf["id"], slice_id=entry_slice,
        starter=starter, now=now_iso())

    assert first["status"] == remed.STATUS_ATTEMPT_STARTED
    assert first["strategy"] == "context_remediation"
    assert [call["slice_id"] for call in starter.calls] == ["P1"]
    assert starter.calls[0]["prompt"].find("context_remediation") >= 0
    prompt = starter.calls[0]["prompt"]
    assert "split_plan" in prompt
    assert "不得" in prompt or "禁止" in prompt
    slices_after = _slices(conn, wf["id"])
    assert slices_after["P1"]["status"] == "running"
    assert slices_after["P1"]["last_cause"] == "context_input_remediation"
    assert int(slices_after["P1"]["rework_round"]) == 0
    assert int(slices_after["P1"]["rework_count"]) == 0
    feedback = slices_after["P1"]["feedback"] or ""
    assert "context_remediation" in feedback
    assert "split_plan" in feedback
    assert int(slices_after["P1"]["ever_done"]) == 1
    assert slices_after[entry_slice]["status"] == "pending"
    assert _definition_snapshot(conn, wf["id"]) == definition_before
    assert human_todos.list_todos(conn) == []
    state = remed.active_for_workflow(conn, wf["id"])[0]
    assert state["strategy"] == "context_remediation"
    assert int(state["round"]) == 1
    assert {"P1"} <= set(state["target_slice_ids"])
    from anvil.services import slices as slices_service
    body = slices_service.read_model(conn, wf["id"])
    p1 = {s["slice_id"]: s for s in body["slices"]}["P1"]
    assert p1["context_remediation_in_progress"] is True
    assert p1["context_remediation_strategy"] == "context_remediation"
    assert p1["context_remediation_round"] == 1
    assert p1["evidence_remediation_in_progress"] is False

    # Failed producer Attempt -> automatic escalation + persisted capped backoff.
    _finish_attempt_failed(conn, wf["id"], "P1")
    second = remed.try_remediate(
        conn, workflow_id=wf["id"], slice_id=entry_slice,
        starter=starter, now=now_iso())
    assert second["status"] == remed.STATUS_BUDGET_EXHAUSTED
    assert second["strategy"] == "context_remediation_expanded"
    assert second["next_at"]
    state = remed.active_for_workflow(conn, wf["id"])[0]
    assert state["strategy"] == "context_remediation_expanded"
    assert int(state["strategy_level"]) == 2
    assert int(state["backoff_attempts"]) >= 1
    assert state["next_at"]
    exhausted = _events(conn, "context.remediation.round_exhausted")
    escalated = _events(conn, "context.remediation.escalated")
    scheduled = _events(conn, "context.remediation.scheduled")
    assert exhausted and escalated and scheduled
    assert scheduled[-1]["payload"]["next_at"] == state["next_at"]
    assert scheduled[-1]["payload"]["strategy"] == (
        "context_remediation_expanded")
    assert scheduled[-1]["payload"]["strategy_level"] == 2
    assert _events(conn, "evidence.remediation.round_exhausted") == []
    assert human_todos.list_todos(conn) == []
    body = slices_service.read_model(conn, wf["id"])
    p1 = {s["slice_id"]: s for s in body["slices"]}["P1"]
    assert p1["context_remediation_in_progress"] is True
    assert p1["context_remediation_next_at"] == state["next_at"]
    assert p1["context_remediation_strategy"] == (
        "context_remediation_expanded")

    # Before next_at: idempotent no-op, no tight loop.
    runs_before = len(_runs(conn))
    early = remed.try_remediate(
        conn, workflow_id=wf["id"], slice_id=entry_slice,
        starter=starter, now=now_iso())
    assert early["status"] == "in_progress"
    assert early.get("scheduled") is True
    assert len(_runs(conn)) == runs_before

    # Due -> escalated cold-session round starts automatically.
    due = (parse_utc(state["next_at"]) + timedelta(seconds=1)).isoformat()
    third = remed.try_remediate(
        conn, workflow_id=wf["id"], slice_id=entry_slice,
        starter=starter, now=due)
    assert third["status"] == remed.STATUS_ATTEMPT_STARTED
    assert third["strategy"] == "context_remediation_expanded"
    assert len(starter.calls) == 2
    assert starter.calls[1]["slice_id"] == "P1"
    assert "冷会话" in (starter.calls[1]["prompt"] or "") or (
        "fresh_with_handoff" in (starter.calls[1]["prompt"] or ""))
    state = remed.active_for_workflow(conn, wf["id"])[0]
    assert state["next_at"] is None
    assert int(state["round"]) >= 2

    # L2 failure escalates to L3 continuous capped backoff (never terminal).
    _finish_attempt_failed(conn, wf["id"], "P1")
    scan_at = (parse_utc(due) + timedelta(seconds=1)).isoformat()
    fourth = remed.try_remediate(
        conn, workflow_id=wf["id"], slice_id=entry_slice,
        starter=starter, now=scan_at)
    assert fourth["status"] == remed.STATUS_BUDGET_EXHAUSTED
    state = remed.active_for_workflow(conn, wf["id"])[0]
    assert state["strategy"] == "context_remediation_backoff"
    assert int(state["strategy_level"]) == 3
    assert state["next_at"]
    assert _events(conn, "context.remediation.scheduled")[-1]["payload"][
        "strategy"] == "context_remediation_backoff"
    assert human_todos.list_todos(conn) == []
    assert _definition_snapshot(conn, wf["id"]) == definition_before


def test_context_switch_off_makes_zero_automatic_state_changes(conn,
                                                                monkeypatch):
    wf, cycles, slices = _publish_two_cycle_loop(conn)
    _approve(conn, wf["id"], "P1", summary="切片计划完成")
    cycle_id = cycles["C1"]["cycle_id"]
    slice_id = slices["C1"]["impl"]
    conn.execute(
        "UPDATE cycles SET split_plan_id='PLAN-MISSING', entry_json='[]' "
        "WHERE cycle_id=?", (cycle_id,))
    conn.execute("DELETE FROM cycle_materials WHERE cycle_id=?", (cycle_id,))
    conn.commit()
    monkeypatch.setattr(config, "EVIDENCE_REMEDIATION_ENABLED", False)
    slices_before = _slices(conn, wf["id"])
    runs_before = len(_runs(conn))
    events_before = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    starter = _starter(conn, wf["id"])

    report = remed.scan_workflows(conn, starter=starter)
    direct = remed.try_remediate(
        conn, workflow_id=wf["id"], slice_id=slice_id, starter=starter)
    failure = remed.try_remediate_failure(
        conn, workflow_id=wf["id"],
        wf=dict(conn.execute("SELECT * FROM workflows WHERE id=?",
                             (wf["id"],)).fetchone()),
        step={"step_id": slice_id}, failure_class="context_input_missing",
        reason="missing")

    assert report["enabled"] is False
    assert report["started"] == [] and report["completed"] == []
    assert direct["status"] == "disabled"
    assert failure["status"] == "disabled"
    assert starter.calls == []
    assert _runs(conn) == []
    assert _slices(conn, wf["id"]) == slices_before
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == (
        events_before)
    assert conn.execute(
        "SELECT COUNT(*) FROM cycle_materials WHERE cycle_id=?",
        (cycle_id,)).fetchone()[0] == 0
    assert conn.execute(
        "SELECT split_plan_id FROM cycles WHERE cycle_id=?",
        (cycle_id,)).fetchone()["split_plan_id"] == "PLAN-MISSING"
    assert human_todos.list_todos(conn) == []
    assert remed.active_for_workflow(conn, wf["id"]) == []


def test_invalid_and_forbidden_context_stay_hard_fail_closed(conn,
                                                             monkeypatch):
    wf = wf_service.create_workflow(conn, "T1", _flat_definition())
    starter = _starter(conn, wf["id"])
    slices_before = _slices(conn, wf["id"])
    events_before = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    runs_before = len(_runs(conn))

    bad = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id="S-MISSING", task_id="T1",
        role_slug="dev")
    assert bad["status"] == "invalid_address"
    assert bad["repairable"] is False and bad["intercept"] is False
    bad_result = remed.try_remediate(
        conn, workflow_id=wf["id"], slice_id="S-MISSING",
        starter=starter)
    assert bad_result["status"] == "noop"
    assert bad_result["handled"] is False

    monkeypatch.setitem(
        context_packet.FORBIDDEN_BLOCKS,
        context_packet.ADDRESS_FLAT_SLICE,
        ("slice_contract",))
    forbidden = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id="S1", task_id="T1",
        role_slug="dev")
    assert forbidden["status"] == "forbidden_block"
    assert forbidden["repairable"] is False
    assert forbidden["intercept"] is False
    forbidden_result = remed.try_remediate(
        conn, workflow_id=wf["id"], slice_id="S1",
        preflight_result=forbidden, starter=starter)
    assert forbidden_result["status"] == "noop"
    assert forbidden_result["handled"] is False

    # Scan also skips every hard fail-closed address with zero state changes.
    report = remed.scan_workflows(conn, starter=starter)
    assert report["started"] == [] and report["completed"] == []
    assert starter.calls == []
    assert len(_runs(conn)) == runs_before
    assert _slices(conn, wf["id"]) == slices_before
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == (
        events_before)
    assert human_todos.list_todos(conn) == []
    assert remed.active_for_workflow(conn, wf["id"]) == []


def test_runtime_split_plan_rebuilt_from_persisted_producer_inputs(conn):
    wf, cycle, slices = _runtime_loop_setup(conn)
    entry_slice = slices["impl"]
    cycle_id = cycle["cycle_id"]
    _skip(conn, wf["id"], slices["verify"])
    conn.execute("DELETE FROM cycle_split_plans WHERE workflow_id=?",
                 (wf["id"],))
    conn.execute(
        "UPDATE cycles SET split_plan_id='PLAN-MISSING', entry_json='[]' "
        "WHERE cycle_id=?", (cycle_id,))
    conn.execute("DELETE FROM cycle_materials WHERE cycle_id=?", (cycle_id,))
    conn.commit()
    definition_before = _definition_snapshot(conn, wf["id"])
    starter = _starter(conn, wf["id"])

    before = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id=entry_slice, task_id="T1",
        role_slug="dev")
    assert before["status"] == "missing_required"
    assert {"split_plan", "entry_materials"} <= set(before["missing_blocks"])

    report = remed.scan_workflows(conn, starter=starter)

    assert any(item.get("slice_id") == entry_slice
               for item in report["completed"])
    assert starter.calls == []
    assert _runs(conn) == []
    plans = plan_service.list_split_plans(conn, wf["id"])
    published = [p for p in plans if p["state"] == "published"]
    assert len(published) == 1
    assert [c["split_plan_id"] for c in published[0]["cycles"]] == [
        published[0]["plan_id"]]
    assert connected_cycle_split_plan(conn, cycle_id) == published[0]["plan_id"]
    assert conn.execute(
        "SELECT COUNT(*) FROM cycle_materials WHERE cycle_id=?",
        (cycle_id,)).fetchone()[0] > 0
    after = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id=entry_slice, task_id="T1",
        role_slug="dev")
    assert after["status"] == "ok", after
    assert _definition_snapshot(conn, wf["id"]) == definition_before
    assert human_todos.list_todos(conn) == []
    state = remed.active_for_workflow(conn, wf["id"])[0]
    assert state["strategy"] == "context_remediation"
    assert state["status"] == remed.STATUS_COMPLETED


def connected_cycle_split_plan(conn, cycle_id: str) -> str:
    return str(conn.execute(
        "SELECT split_plan_id FROM cycles WHERE cycle_id=?",
        (cycle_id,)).fetchone()["split_plan_id"])


def test_missing_working_set_binding_reattaches_canonical_version(conn):
    from anvil.services import working_set as ws_service
    wf, cycles, slices = _publish_two_cycle_loop(conn)
    _approve(conn, wf["id"], "P1", summary="切片计划完成")
    _approve(conn, wf["id"], slices["C1"]["impl"], summary="实现完成")
    slice_id = slices["C1"]["polish"]
    for row in conn.execute(
            "SELECT slice_id FROM workflow_slices WHERE workflow_id=? "
            "AND slice_id<>? AND status='pending'", (wf["id"], slice_id)
    ).fetchall():
        _skip(conn, wf["id"], row["slice_id"])
    conn.commit()
    published = ws_service.publish_working_set(
        conn, cycles["C1"]["cycle_id"],
        {"scope": "C1 scope", "constraints": ["C1 验收通过"],
         "open_questions": [], "artifacts": ["reports/slice.md"],
         "next_steps": ["verify"]},
        source_slice_id=slices["C1"]["impl"], submitter="test")
    assert ws_service.resolve_bound_working_set(conn, slice_id) is None
    starter = _starter(conn, wf["id"])

    report = remed.scan_workflows(conn, starter=starter)

    assert any(item.get("slice_id") == slice_id
               for item in report["completed"])
    assert starter.calls == []
    bound = ws_service.resolve_bound_working_set(conn, slice_id)
    assert bound is not None
    assert bound["working_set_id"] == published["working_set_id"]
    assert bound["version"] == 1
    assert len(ws_service.list_working_sets(
        conn, cycles["C1"]["cycle_id"])) == 1
    assert _runs(conn) == []
    assert human_todos.list_todos(conn) == []


def test_mixed_evidence_and_context_gap_reuses_single_engine(conn,
                                                             monkeypatch):
    wf = wf_service.create_workflow(conn, "T1", _flat_definition())
    _approve(conn, wf["id"], "S1", summary="实现完成但未提交证据")
    _shadow_candidate(conn, wf["id"], "S1")
    original = context_packet._render_acceptance_rules

    def strict_rules(row, cycle):
        rules = json.loads(((row or {}).get("acceptance_json")) or "[]")
        if not rules and cycle:
            rules = cycle.get("acceptance") or []
        if not rules:
            return ""
        return original(row, cycle)

    monkeypatch.setattr(context_packet, "_render_acceptance_rules",
                        strict_rules)
    workflow_state.update_step_fields(
        conn, wf["id"], "S2", {"acceptance_json": "[]"}, now=now_iso())
    conn.commit()
    definition_before = _definition_snapshot(conn, wf["id"])
    starter = _starter(conn, wf["id"])

    before = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id="S2", task_id="T1",
        role_slug="qa")
    assert before["strategy"] == "mixed_remediation"
    assert "acceptance_rules" in before["missing_blocks"]
    assert "agent_evidence" in before["missing_blocks"]

    report = remed.scan_workflows(conn, starter=starter)

    assert report["started"]
    assert [call["slice_id"] for call in starter.calls] == ["S1"]
    assert "mixed_remediation" in (starter.calls[0]["prompt"] or "")
    state = remed.active_for_workflow(conn, wf["id"])[0]
    assert state["strategy"] == "mixed_remediation"
    assert state["status"] == remed.STATUS_ATTEMPT_STARTED
    # Context part was rebuilt mechanically in the same round; evidence part
    # reran the upstream producer.
    started = _events(conn, "evidence.remediation.started")
    ctx_started = _events(conn, "context.remediation.started")
    assert started and ctx_started
    assert started[0]["payload"]["strategy"] == "mixed_remediation"
    assert ctx_started[0]["payload"]["strategy"] == "mixed_remediation"
    assert "acceptance_rules" in ctx_started[0]["payload"]["rebuilt_blocks"]
    assert json.loads(conn.execute(
        "SELECT acceptance_json FROM workflow_slices WHERE workflow_id=? "
        "AND slice_id='S2'", (wf["id"],)).fetchone()["acceptance_json"]) == [
        "验证通过"]
    from anvil.services import slices as slices_service
    body = slices_service.read_model(conn, wf["id"])
    by_id = {s["slice_id"]: s for s in body["slices"]}
    assert by_id["S1"]["evidence_remediation_in_progress"] is True
    assert by_id["S1"]["context_remediation_in_progress"] is True
    assert by_id["S1"]["evidence_remediation_strategy"] == "mixed_remediation"
    assert by_id["S1"]["context_remediation_strategy"] == "mixed_remediation"
    assert _definition_snapshot(conn, wf["id"]) == definition_before
    assert human_todos.list_todos(conn) == []
    assert conn.execute(
        "SELECT COUNT(*) FROM agent_evidence WHERE workflow_id=?",
        (wf["id"],)).fetchone()[0] == 0


def test_failure_path_context_gap_repaired_without_human_todo(conn):
    wf, cycles, slices = _publish_two_cycle_loop(conn)
    _approve(conn, wf["id"], "P1", summary="切片计划完成")
    cycle_id = cycles["C1"]["cycle_id"]
    slice_id = slices["C1"]["impl"]
    for row in conn.execute(
            "SELECT slice_id FROM workflow_slices WHERE workflow_id=? "
            "AND slice_id<>? AND status='pending'", (wf["id"], slice_id)
    ).fetchall():
        _skip(conn, wf["id"], row["slice_id"])
    conn.execute(
        "UPDATE cycles SET split_plan_id='PLAN-MISSING', entry_json='[]' "
        "WHERE cycle_id=?", (cycle_id,))
    conn.execute("DELETE FROM cycle_materials WHERE cycle_id=?", (cycle_id,))
    now = now_iso()
    workflow_state.transition_step(
        conn, wf["id"], slice_id, "running", from_statuses=("pending",),
        fields={"started_at": now}, now=now)
    conn.commit()
    wf_row = dict(conn.execute(
        "SELECT * FROM workflows WHERE id=?", (wf["id"],)).fetchone())
    starter = _starter(conn, wf["id"])

    outcome = remed.try_remediate_failure(
        conn, workflow_id=wf["id"], wf=wf_row,
        step={"step_id": slice_id, "role_slug": "dev"},
        failure_class="context_input_missing",
        reason="missing context", now=now_iso(), daemon=None)

    assert outcome["handled"] is True
    row = _slices(conn, wf["id"])[slice_id]
    assert row["status"] == "pending"
    assert row["last_cause"] == "context_input_remediation"
    assert preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id=slice_id, task_id="T1",
        role_slug="dev")["status"] == "ok"
    assert starter.calls == []
    assert _runs(conn) == []
    assert human_todos.list_todos(conn) == []
    state = remed.active_for_workflow(conn, wf["id"])[0]
    assert state["strategy"] == "context_remediation"
    assert state["status"] == remed.STATUS_COMPLETED
    assert _events(conn, "context.remediation.completed")
