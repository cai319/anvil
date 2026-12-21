"""#504: read-only Context Preflight and dispatch/delivery interception."""
from __future__ import annotations

import json

import pytest

from anvil.db import connect
from anvil.db.v18x_evidence import (
    shadow_agent_evidence,
    shadow_candidate_version,
)
from anvil.services import (
    context_delivery,
    context_packet,
    context_preflight as preflight,
    dispatch_plan,
    evidence_contract,
    loop_slices,
)
from anvil.services import cycle_split_plan as plan_service
from anvil.services import roles as roles_service
from anvil.services import workflow as wf_service
from anvil.services import workflow_state
from anvil.util import now_iso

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


def _flat_definition(*, producer=None, verify=None,
                     producer_requirement=None,
                     producer_policy=None) -> dict:
    contract = producer if producer is not None else _producer_contract(
        requirement=producer_requirement or {},
        candidate_policy=producer_policy or {})
    verify_contract = verify if verify is not None else _verify_contract()
    return {
        "weight": "standard",
        "steps": [
            {
                "id": "S1", "title": "实现登录", "role": "dev",
                "depends_on": [], "acceptance": ["实现完成", "验证通过"],
                "evidence_contract": contract,
            },
            {
                "id": "S2", "title": "独立验证", "role": "qa",
                "depends_on": ["S1"], "acceptance": ["验证通过"],
                "verification_contract": verify_contract,
            },
        ],
    }


def _legacy_definition() -> dict:
    return {
        "weight": "light",
        "steps": [
            {"id": "S1", "title": "实现", "role": "dev",
             "acceptance": ["实现完成"]},
            {"id": "S2", "title": "独立验证", "role": "qa",
             "depends_on": ["S1"], "acceptance": ["验证完成"]},
        ],
    }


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
                         "deliverables": ["reports/slice.md"],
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


@pytest.fixture
def conn(tmp_path, monkeypatch):
    from anvil import config

    data = tmp_path / "runtime-preflight-data"
    monkeypatch.setattr(config, "TASK_WORKSPACES_DIR",
                        data / "task-workspaces")
    c = connect(str(tmp_path / "runtime-preflight.db"))
    _task(c)
    for slug in ("dev", "qa", "lead"):
        roles_service.create(c, slug=slug, display_name=slug, definition={})
    yield c
    c.close()


class _ReadOnlyConnection:
    """Proxy that fails on any non-SELECT or commit/rollback."""

    def __init__(self, conn):
        self._conn = conn
        self.queries: list[str] = []

    def execute(self, sql, *args, **kwargs):
        text = str(sql).strip()
        self.queries.append(text)
        first = text.split(None, 1)[0].upper() if text else ""
        if first not in ("SELECT", "PRAGMA", "WITH", "EXPLAIN"):
            raise AssertionError(f"preflight must be read-only, got: {text}")
        return self._conn.execute(sql, *args, **kwargs)

    def executemany(self, sql, *args, **kwargs):
        raise AssertionError(f"preflight must not executemany: {sql}")

    def commit(self):
        raise AssertionError("preflight must not commit")

    def rollback(self):
        raise AssertionError("preflight must not rollback")

    def __getattr__(self, name):
        return getattr(self._conn, name)


def _run(conn, wid: str, slice_id: str, *, run_id: str = "R1",
         role: str = "dev") -> str:
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, step_id,"
        " stage, started_at) VALUES (?,?,?,?,?,?,?,?)",
        (run_id, role, "T1", "running", wid, slice_id, "work", now_iso()))
    conn.commit()
    return run_id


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


def _approve(conn, wid: str, slice_id: str) -> None:
    workflow_state.transition_step(
        conn, wid, slice_id, "approved", from_statuses=("pending",),
        fields={"ended_at": now_iso()}, now=now_iso())
    conn.commit()


def _counts(conn) -> dict:
    return {
        "manifests": conn.execute(
            "SELECT COUNT(*) FROM context_manifests").fetchone()[0],
        "runs": conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0],
        "audit": conn.execute("SELECT COUNT(*) FROM audit").fetchone()[0],
        "events": conn.execute("SELECT COUNT(*) FROM events").fetchone()[0],
    }


# ---- pure read-only contract ---------------------------------------------


def test_preflight_ok_is_read_only_and_has_no_side_effects(conn, monkeypatch):
    wf = wf_service.create_workflow(conn, "T1", _flat_definition())
    before = _counts(conn)
    calls = {"record": 0, "knowledge": 0}

    def _boom_record(*args, **kwargs):
        calls["record"] += 1
        raise AssertionError("preflight must not record manifests")

    from anvil.services import task_knowledge

    def _boom_knowledge(*args, **kwargs):
        calls["knowledge"] += 1
        raise AssertionError("preflight must not render/record task knowledge")

    monkeypatch.setattr(context_packet, "record", _boom_record)
    monkeypatch.setattr(task_knowledge, "render_for_task", _boom_knowledge)
    readonly = _ReadOnlyConnection(conn)

    result = preflight.preflight_slice(
        readonly, workflow_id=wf["id"], slice_id="S1", task_id="T1",
        role_slug="dev")

    assert result["status"] == "ok"
    assert result["ok"] is True
    assert result["missing_blocks"] == []
    assert result["missing_requirements"] == []
    assert result["repairable"] is False
    assert result["intercept"] is False
    assert result["fallback_origin"] is None
    assert result["source"]["slice_id"] == "S1"
    assert result["source"]["workflow_id"] == wf["id"]
    assert result["source"]["address_type"] == (
        context_packet.ADDRESS_FLAT_SLICE)
    assert readonly.queries
    assert calls == {"record": 0, "knowledge": 0}
    assert _counts(conn) == before


def test_preflight_reports_legacy_missing_evidence_and_compat_origin(conn):
    wf = wf_service.create_workflow(
        conn, "T1", _legacy_definition(), enforce_evidence_contracts=False)
    before = _counts(conn)

    result = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id="S2", task_id="T1",
        role_slug="qa")

    assert result["status"] == "missing_required"
    assert result["ok"] is False
    assert result["repairable"] is True
    assert result["intercept"] is True
    assert result["fallback_origin"] == "legacy"
    assert result["strategy"] == "evidence_remediation"
    assert set(result["missing_blocks"]) >= {
        "agent_evidence", "candidate_version"}
    assert result["missing_requirements"], result
    requirement = result["missing_requirements"][0]
    assert requirement["requirement_id"] == "E1"
    assert requirement["source_slice_id"] == "S1"
    assert requirement["fallback_origin"] == "legacy"
    assert requirement["kinds"]
    assert result["repair"]["executable"] is True
    assert result["repair"]["strategy"] == "evidence_remediation"
    actions = {a["action"]: a for a in result["repair"]["actions"]}
    assert "rerun_upstream_producer" in actions
    target_ids = {t["slice_id"] for t in result["repair"]["targets"]}
    assert "S1" in target_ids
    assert result["source"]["address_type"] == (
        context_packet.ADDRESS_VERIFY_SLICE)
    assert _counts(conn) == before
    # Compat contract derivation never rewrites the approved definition.
    definition = json.loads(conn.execute(
        "SELECT definition_json FROM workflows WHERE id=?", (wf["id"],)
    ).fetchone()[0])
    assert "evidence_contract" not in json.dumps(definition)

    _shadow_evidence(conn, wf["id"], "S1",
                     [{"kind": "file", "ref": "reports/legacy.md"}])
    _shadow_candidate(conn, wf["id"], "S1")
    after = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id="S2", task_id="T1",
        role_slug="qa")
    assert after["status"] == "ok", after
    assert after["fallback_origin"] is None


def test_preflight_structured_partial_gap_reports_missing_requirement(conn):
    definition = {
        "weight": "standard",
        "steps": [
            {"id": "S1", "title": "实现登录", "role": "dev",
             "acceptance": ["实现完成", "验证通过"],
             "evidence_contract": _producer_contract()},
            {"id": "S3", "title": "实现支付", "role": "dev",
             "acceptance": ["实现完成", "验证通过"],
             "evidence_contract": _producer_contract(
                 requirement={"deliverables": ["reports/s3.md"]})},
            {"id": "S2", "title": "独立验证", "role": "qa",
             "depends_on": ["S1", "S3"], "acceptance": ["验证通过"],
             "verification_contract": _verify_contract(
                 required_evidence_refs=[
                     {"step_id": "S1", "requirement_id": "E1"},
                     {"step_id": "S3", "requirement_id": "E1"}])},
        ],
    }
    wf = wf_service.create_workflow(conn, "T1", definition)
    _shadow_evidence(conn, wf["id"], "S1",
                     [{"kind": "file", "ref": "reports/s1.md",
                       "requirement_id": "E1"}])
    _shadow_candidate(conn, wf["id"], "S1")

    result = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id="S2", task_id="T1",
        role_slug="qa")

    assert result["status"] == "missing_required"
    assert result["fallback_origin"] == "partial_gap"
    assert result["strategy"] == "evidence_remediation"
    assert result["missing_blocks"] == []
    ids = {(r["requirement_id"], r["source_slice_id"])
           for r in result["missing_requirements"]}
    assert ("E1", "S3") in ids
    missing = result["missing_requirements"][0]
    assert missing["category"] == "evidence"
    assert missing["fallback_origin"] == "partial_gap"
    assert missing["source"]["slice_id"] == "S3"
    targets = {t["slice_id"]: t for t in result["repair"]["targets"]}
    assert "S3" in targets
    assert "E1" in targets["S3"]["requirement_ids"]
    assert "rerun_upstream_producer" in targets["S3"]["actions"]


def test_preflight_structured_verify_missing_candidate(conn):
    wf = wf_service.create_workflow(conn, "T1", _flat_definition())
    _shadow_evidence(conn, wf["id"], "S1",
                     [{"kind": "file", "ref": "reports/s1.md",
                       "requirement_id": "E1"}])

    result = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id="S2", task_id="T1",
        role_slug="qa")

    assert result["status"] == "missing_required"
    assert result["missing_blocks"] == ["candidate_version"]
    assert result["fallback_origin"] == "partial_gap"
    assert result["missing_requirements"] == []
    actions = {a["action"] for a in result["repair"]["actions"]}
    assert "derive_candidate_from_evidence" in actions
    targets = {t["slice_id"] for t in result["repair"]["targets"]}
    assert "S1" in targets

    _shadow_candidate(conn, wf["id"], "S1")
    ok = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id="S2", task_id="T1",
        role_slug="qa")
    assert ok["status"] == "ok"


# ---- planning / loop / working set / derived blocks -----------------------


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


def test_preflight_loop_first_ok_reports_source_coordinates(conn):
    wf, cycles, slices = _publish_two_cycle_loop(conn)
    slice_id = slices["C1"]["impl"]
    result = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id=slice_id, task_id="T1",
        role_slug="dev")
    assert result["status"] == "ok", result
    source = result["source"]
    assert source["slice_id"] == slice_id
    assert source["cycle_id"] == cycles["C1"]["cycle_id"]
    assert source["logical_step_id"] == "impl"
    assert source["loop_item_id"] == cycles["C1"]["loop_item_id"]
    assert source["address_type"] == (
        context_packet.ADDRESS_LOOP_FIRST_SLICE)


def test_preflight_planning_missing_split_plan_and_entry_materials(conn):
    wf, cycles, slices = _publish_two_cycle_loop(conn)
    cycle_id = cycles["C1"]["cycle_id"]
    slice_id = slices["C1"]["impl"]
    conn.execute(
        "UPDATE cycles SET split_plan_id='PLAN-MISSING', entry_json='[]' "
        "WHERE cycle_id=?", (cycle_id,))
    conn.execute("DELETE FROM cycle_materials WHERE cycle_id=?", (cycle_id,))
    conn.commit()

    result = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id=slice_id, task_id="T1",
        role_slug="dev")

    assert result["status"] == "missing_required"
    assert set(result["missing_blocks"]) >= {
        "split_plan", "entry_materials"}
    assert result["fallback_origin"] == "split_plan_error"
    assert result["strategy"] == "context_remediation"
    actions = {a["action"] for a in result["repair"]["actions"]}
    assert {"rebuild_split_plan", "rebuild_entry_materials"} <= actions
    for item in result["missing"]:
        assert item["category"] == "planning"
        assert item["fallback_origin"] == "split_plan_error"
        assert item["source"]["cycle_id"] == cycle_id
        assert item["source"]["slice_id"] == slice_id
    targets = {t["slice_id"]: t for t in result["repair"]["targets"]}
    assert slice_id in targets
    assert targets[slice_id]["cycle_id"] == cycle_id
    assert "rebuild_split_plan" in targets[slice_id]["actions"]
    assert "rebuild_entry_materials" in targets[slice_id]["actions"]


def test_preflight_loop_subsequent_missing_working_set(conn):
    wf, cycles, slices = _publish_two_cycle_loop(conn)
    slice_id = slices["C2"]["polish"]
    result = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id=slice_id, task_id="T1",
        role_slug="dev")

    assert result["status"] == "missing_required"
    assert "working_set" in result["missing_blocks"]
    assert result["source"]["address_type"] == (
        context_packet.ADDRESS_LOOP_SUBSEQUENT_SLICE)
    assert result["source"]["cycle_id"] == cycles["C2"]["cycle_id"]
    assert result["source"]["logical_step_id"] == "polish"
    assert result["fallback_origin"] == "split_plan_error"
    actions = {a["action"] for a in result["repair"]["actions"]}
    assert "rebuild_working_set" in actions


def test_preflight_missing_derived_block_is_integrity_repair(conn,
                                                              monkeypatch):
    wf = wf_service.create_workflow(conn, "T1", _flat_definition())
    monkeypatch.setattr(
        context_packet, "_render_dependencies", lambda deps: "")
    result = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id="S1", task_id="T1",
        role_slug="dev")
    assert result["status"] == "missing_required"
    assert "dependency_evidence" in result["missing_blocks"]
    assert result["fallback_origin"] == "integrity_repair"
    assert result["strategy"] == "context_remediation"
    actions = {a["action"] for a in result["repair"]["actions"]}
    assert "rebuild_derived_blocks" in actions
    entry = next(
        item for item in result["missing"]
        if item["kind"] == "block" and item["name"] == "dependency_evidence")
    assert entry["category"] == "derived"
    assert entry["fallback_origin"] == "integrity_repair"


def test_preflight_planning_missing_brief_is_not_intercepted(conn):
    result = preflight.preflight_context(
        conn, task_id="T1", stage="planning", role_slug="dev")
    assert result["status"] == "missing_required"
    assert "intent_brief" in result["missing_blocks"]
    assert result["intercept"] is False
    assert result["source"]["address_type"] == (
        context_packet.ADDRESS_TASK_CLARIFY)


def test_preflight_clarify_without_draft_brief_is_ok(conn):
    result = preflight.preflight_context(
        conn, task_id="T1", stage="clarify", role_slug="dev")
    assert result["status"] == "ok"
    assert result["source"]["address_type"] == (
        context_packet.ADDRESS_TASK_CLARIFY)


def test_preflight_derived_block_classification_is_integrity_repair(conn):
    wf = wf_service.create_workflow(conn, "T1", _flat_definition())
    for name in ("acceptance_rules", "prior_findings", "dependency_outputs"):
        info = preflight.classify_block(name, legacy=False)
        assert info["category"] == "derived"
        assert info["fallback_origin"] == "integrity_repair"
        assert info["strategy"] == "context_remediation"
        assert info["action"] == "rebuild_derived_blocks"
    # Unknown/rebuildable context blocks are also integrity repairs.
    info = preflight.classify_block("some_derived_block", legacy=False)
    assert info["fallback_origin"] == "integrity_repair"
    assert info["action"] == "rebuild_context_block"
    # No side effects from classification helpers.
    assert preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id="S1", task_id="T1",
        role_slug="dev")["status"] == "ok"


def test_legacy_static_loop_uses_compat_planning_blocks(conn):
    definition = {
        "steps": [{
            "id": "deliver", "title": "交付循环",
            "loop": {
                "cycles": ["c1"],
                "body": [
                    {"id": "implement", "title": "实现", "role": "dev"},
                    {"id": "polish", "title": "整理", "role": "dev",
                     "depends_on": ["implement"]},
                ],
            },
        }],
    }
    wf = wf_service.create_workflow(
        conn, "T1", definition, enforce_evidence_contracts=False)
    first = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id="deliver.c1.implement",
        task_id="T1", role_slug="dev")
    assert first["status"] == "ok", first
    assert first["source"]["address_type"] == (
        context_packet.ADDRESS_LOOP_FIRST_SLICE)
    second = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id="deliver.c1.polish",
        task_id="T1", role_slug="dev")
    assert second["status"] == "ok", second
    assert second["source"]["address_type"] == (
        context_packet.ADDRESS_LOOP_SUBSEQUENT_SLICE)
    packet = context_packet.build_context_packet(
        conn, task_id="T1", workflow_id=wf["id"],
        slice_id="deliver.c1.implement", role_slug="dev")
    names = {b.get("name") for b in packet.blocks}
    assert {"split_plan", "entry_materials", "evidence_contract"} <= names


# ---- hard fail-closed classifications ------------------------------------


def test_preflight_invalid_and_forbidden_are_not_repairable_missing(conn,
                                                                   monkeypatch):
    wf = wf_service.create_workflow(conn, "T1", _flat_definition())

    bad = preflight.preflight_slice(
        conn, workflow_id="WF-NOPE", slice_id="S1", task_id="T1",
        role_slug="dev")
    assert bad["status"] == "invalid_address"
    assert bad["ok"] is False
    assert bad["missing"] == []
    assert bad["missing_blocks"] == []
    assert bad["repairable"] is False
    assert bad["intercept"] is False
    assert bad["fallback_origin"] is None
    assert bad["repair"]["executable"] is False
    assert bad["hard_failure"]["type"] == "invalid_address"
    assert bad["hard_failure"]["errors"]

    _task(conn, "T2")
    other = wf_service.create_workflow(conn, "T2", {
        "steps": [{"id": "S-OTHER", "title": "other", "role": "dev",
                   "acceptance": ["ok"]}],
    }, enforce_evidence_contracts=False)
    cross = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id="S-OTHER", task_id="T1",
        role_slug="dev")
    assert cross["status"] == "invalid_address"
    assert cross["repairable"] is False
    assert cross["missing"] == []
    assert not cross["repair"]["executable"]
    assert other["id"]

    monkeypatch.setitem(
        context_packet.FORBIDDEN_BLOCKS,
        context_packet.ADDRESS_FLAT_SLICE,
        ("slice_contract",))
    forbidden = preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id="S1", task_id="T1",
        role_slug="dev")
    assert forbidden["status"] == "forbidden_block"
    assert forbidden["ok"] is False
    assert forbidden["missing"] == []
    assert forbidden["missing_blocks"] == []
    assert forbidden["repairable"] is False
    assert forbidden["intercept"] is False
    assert forbidden["fallback_origin"] is None
    assert forbidden["forbidden"] == ["slice_contract"]
    assert forbidden["hard_failure"]["type"] == "forbidden_block"


# ---- scheduler / dispatch interception -----------------------------------


def test_dispatch_plan_intercepts_missing_context_before_run_creation(conn):
    wf = wf_service.create_workflow(
        conn, "T1", _legacy_definition(), enforce_evidence_contracts=False)
    _approve(conn, wf["id"], "S1")
    before_runs = conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]

    plan = dispatch_plan.build_plan(conn, wf["id"])
    assert plan["dispatches"] == []
    pending = {item["slice_id"]: item for item in plan["pending"]}
    assert pending["S2"]["action"] == "defer"
    assert pending["S2"]["decision_reason"] == "context_preflight_missing"
    assert pending["S2"]["preflight"]["status"] == "missing_required"

    calls = []
    committed = dispatch_plan.commit_plan(
        conn, plan,
        starter=lambda *args: calls.append(args) or {"id": "run-should-not"},
        commit=True)

    assert committed["started"] == []
    assert calls == []
    assert conn.execute(
        "SELECT COUNT(*) FROM runs").fetchone()[0] == before_runs
    step = conn.execute(
        "SELECT status, run_id, lease_id FROM workflow_steps "
        "WHERE workflow_id=? AND step_id='S2'", (wf["id"],)).fetchone()
    assert step["status"] == "pending"
    assert step["run_id"] is None
    assert step["lease_id"] is None
    assert conn.execute(
        "SELECT COUNT(*) FROM context_manifests").fetchone()[0] == 0


def test_dispatch_commit_rechecks_preflight_before_creating_run(conn):
    wf = wf_service.create_workflow(
        conn, "T1", _legacy_definition(), enforce_evidence_contracts=False)
    _approve(conn, wf["id"], "S1")
    _shadow_evidence(conn, wf["id"], "S1",
                     [{"kind": "file", "ref": "reports/legacy.md"}])
    _shadow_candidate(conn, wf["id"], "S1")

    plan = dispatch_plan.build_plan(conn, wf["id"])
    assert [d["slice_id"] for d in plan["dispatches"]] == ["S2"]

    # The context gap appears between plan build and commit.
    conn.execute("DELETE FROM agent_evidence WHERE workflow_id=?",
                 (wf["id"],))
    conn.execute("DELETE FROM candidate_versions WHERE workflow_id=?",
                 (wf["id"],))
    conn.commit()

    calls = []
    committed = dispatch_plan.commit_plan(
        conn, plan,
        starter=lambda *args: calls.append(args) or {"id": "run-should-not"},
        commit=True)
    assert committed["started"] == []
    assert "S2" in committed["preflight_blocked"]
    assert calls == []
    assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
    step = conn.execute(
        "SELECT status FROM workflow_steps WHERE workflow_id=? "
        "AND step_id='S2'", (wf["id"],)).fetchone()
    assert step["status"] == "pending"


def test_legacy_advance_intercepts_missing_context_before_run_creation(
        conn, monkeypatch):
    from anvil import config

    monkeypatch.setattr(config, "SCHEDULER_PLAN_COMMIT_ENABLED", False)
    wf = wf_service.create_workflow(
        conn, "T1", _legacy_definition(), enforce_evidence_contracts=False)
    _approve(conn, wf["id"], "S1")
    calls = []

    result = wf_service.advance(
        conn, wf["id"],
        starter=lambda *args: calls.append(args) or {"id": "run-should-not"})

    assert "S2" not in result["started"]
    assert calls == []
    assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
    step = conn.execute(
        "SELECT status, run_id FROM workflow_steps WHERE workflow_id=? "
        "AND step_id='S2'", (wf["id"],)).fetchone()
    assert step["status"] == "pending"
    assert step["run_id"] is None


# ---- delivery interception keeps fail-closed last line --------------------


def test_context_delivery_preflight_missing_skips_blocked_manifest(conn):
    wf = wf_service.create_workflow(conn, "T1", _flat_definition())
    _approve(conn, wf["id"], "S1")
    _shadow_evidence(conn, wf["id"], "S1",
                     [{"kind": "file", "ref": "reports/s1.md",
                       "requirement_id": "E1"}])
    # No candidate version: verify packet would be missing candidate_version.
    run_id = _run(conn, wf["id"], "S2", run_id="R-VERIFY", role="qa")
    before = _counts(conn)

    with pytest.raises(context_packet.MissingRequiredInput) as exc:
        context_delivery.ContextDelivery().build(
            conn,
            context_delivery.ContextDeliveryRequest(
                role="qa", run_id=run_id, task_id="T1", workflow_id=wf["id"],
                slice_id="S2", cic_pending=True))

    assert "candidate_version" in exc.value.missing
    assert getattr(exc.value, "preflight", None)["status"] == "missing_required"
    assert _counts(conn)["manifests"] == before["manifests"]
    assert conn.execute(
        "SELECT COUNT(*) FROM audit WHERE action='context_packet.blocked'"
    ).fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM context_manifests").fetchone()[0] == 0


def test_batch_preflight_shares_graph_but_observes_next_transaction(conn):
    wf = wf_service.create_workflow(
        conn, "T1", _legacy_definition(), enforce_evidence_contracts=False)
    wid = wf["id"]
    rows = [dict(slice_id="S1", role_slug="dev"), dict(slice_id="S2", role_slug="qa")]
    expected = {r["slice_id"]: preflight.preflight_slice(
        conn, workflow_id=wid, task_id="T1", **r) for r in rows}
    conn.commit()
    trace = []
    conn.set_trace_callback(trace.append)
    try:
        actual = preflight.preflight_slices(conn, workflow_id=wid, task_id="T1", slices=rows)
    finally:
        conn.set_trace_callback(None)
    assert not conn.in_transaction
    assert actual == expected
    assert actual["S2"]["missing_requirements"]
    assert sum("SELECT * FROM workflow_slices WHERE workflow_id=" in sql and
               "ORDER BY rowid" in sql for sql in trace) == 1
    assert sum("SELECT * FROM agent_evidence WHERE" in sql for sql in trace) == 1
    _shadow_evidence(conn, wid, "S1", [{"kind": "file", "ref": "reports/file.md"}])
    _shadow_candidate(conn, wid, "S1")
    conn.execute("BEGIN")
    try:
        result = preflight.preflight_slices(conn, workflow_id=wid, task_id="T1", slices=rows)
        assert result["S2"]["status"] == "ok"
        assert conn.in_transaction
    finally:
        conn.rollback()


def test_large_verify_uses_bounded_sql_parameters_and_ordered_sources(conn):
    import sqlite3

    tree = _legacy_definition()
    ids = [f"p{i}" for i in range(32)]
    tree["steps"] = [dict(tree["steps"][0], id=sid) for sid in ids] + [
        dict(tree["steps"][1], depends_on=ids),
        dict(id="D", title="决策", role="dev", kind="decision",
             depends_on=["S2"], on_reject=["S2"], acceptance=["放行"])]
    wf = wf_service.create_workflow(conn, "T1", tree, enforce_evidence_contracts=False)
    limit = conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 16)
    try:
        result = preflight.preflight_slice(
            conn, workflow_id=wf["id"], slice_id="S2", task_id="T1", role_slug="qa")
    finally:
        conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, limit)
    assert result["status"] == "missing_required"
    assert [r["source_slice_id"] for r in result["missing_requirements"]] == ids


def _compare_batch(conn, wid, rows, task="T1"):
    expected = {r["slice_id"]: preflight.preflight_slice(
        conn, workflow_id=wid, task_id=task, **r) for r in rows}
    trace = []
    conn.set_trace_callback(trace.append)
    try:
        result = preflight.preflight_slices(conn, workflow_id=wid, task_id=task, slices=rows)
    finally:
        conn.set_trace_callback(None)
    assert result == expected
    return result, trace


def test_batch_flat_cost_independent_of_producer_count(conn):
    steps = [dict(id=f"P{i}", role="dev", title="输入", acceptance=["提交"],
                  depends_on=[f"P{i-1}"] if i else []) for i in range(32)]
    wid = wf_service.create_workflow(
        conn, "T1", {"steps": steps}, enforce_evidence_contracts=False)["id"]
    rows = [dict(slice_id=s["id"], role_slug="dev") for s in steps]
    _, small = _compare_batch(conn, wid, rows[:2])
    result, large = _compare_batch(conn, wid, rows)
    assert all(pf["ok"] for pf in result.values())
    assert len(large) == len(small) <= 10
    assert not any("task_findings" in sql for sql in large)


def test_batch_rechecks_ownership_missing_rows_and_evidence_revocation(conn):
    wid = wf_service.create_workflow(conn, "T1", _flat_definition())["id"]
    rows = [dict(slice_id="S1", role_slug="dev"), dict(slice_id="S2", role_slug="qa")]
    _approve(conn, wid, "S1")
    _shadow_evidence(conn, wid, "S1", [{"kind": "file", "ref": "reports/s1.md",
                                       "requirement_id": "E1"}])
    _shadow_candidate(conn, wid, "S1")
    assert _compare_batch(conn, wid, rows)[0]["S2"]["ok"]
    _task(conn, "T2")
    other = wf_service.create_workflow(conn, "T2", _flat_definition())["id"]
    for w, task in ((wid, "T2"), (other, "T1"), (wid, "absent")):
        results, _ = _compare_batch(conn, w, rows, task)
        assert all(r["status"] == "invalid_address" for r in results.values())
    conn.execute("DELETE FROM agent_evidence WHERE workflow_id=?", (wid,))
    assert _compare_batch(conn, wid, rows)[0]["S2"]["missing_requirements"]
    conn.execute("DELETE FROM workflow_slices WHERE workflow_id=? AND slice_id='S1'", (wid,))
    result, _ = _compare_batch(conn, wid, rows)
    assert result["S1"]["status"] == "invalid_address"
    assert conn.in_transaction
    conn.rollback()


def test_batch_preserves_cycle_identity_and_invalid_coordinate_errors(conn):
    wf, cycles, slices = _publish_two_cycle_loop(conn)
    rows = [dict(slice_id=sid) for cycle in slices.values() for sid in cycle.values()]
    _compare_batch(conn, wf["id"], rows)
    conn.execute("UPDATE cycles SET workflow_id='another' WHERE cycle_id=?",
                 (cycles["C2"]["cycle_id"],))
    result, _ = _compare_batch(conn, wf["id"], rows)
    assert result[slices["C2"]["impl"]]["status"] == "invalid_address"


def test_verifier_and_loop_never_reuse_clean_producer_scan(conn):
    wid = wf_service.create_workflow(conn, "T1", _flat_definition())["id"]
    _approve(conn, wid, "S1")
    _shadow_evidence(conn, wid, "S1", [{"kind": "file", "ref": "reports/s1.md",
                                       "requirement_id": "E1"}])
    _shadow_candidate(conn, wid, "S1")
    rows = [{"slice_id": "S2", "role_slug": "qa"}]
    result, reusable = preflight.scan_slices(
        conn, workflow_id=wid, task_id="T1", slices=rows)
    assert result["S2"]["ok"] and not reusable
    conn.execute("DELETE FROM candidate_versions WHERE workflow_id=?", (wid,))
    result, reusable = preflight.scan_slices(
        conn, workflow_id=wid, task_id="T1", slices=rows)
    assert not reusable and "candidate_version" in result["S2"]["missing_blocks"]


def test_entry_materials_and_split_plan_are_always_rechecked(conn):
    wf, cycles, slices = _publish_two_cycle_loop(conn)
    sid = slices["C1"]["impl"]
    rows = [dict(slice_id=sid, role_slug="dev")]
    result, reusable = preflight.scan_slices(
        conn, workflow_id=wf["id"], task_id="T1", slices=rows)
    assert result[sid]["ok"] and not reusable
    conn.execute("DELETE FROM cycle_materials WHERE cycle_id=?", (cycles["C1"]["cycle_id"],))
    conn.execute("DELETE FROM cycle_split_plans WHERE workflow_id=?", (wf["id"],))
    result, reusable = preflight.scan_slices(
        conn, workflow_id=wf["id"], task_id="T1", slices=rows)
    assert not reusable and "split_plan" in result[sid]["missing_blocks"]
