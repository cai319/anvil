"""#503: Slice context contracts, submit hard checks and immutable candidates."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from anvil.db import connect
from anvil.db.v18x_evidence import (
    shadow_agent_evidence,
    shadow_candidate_version,
)
from anvil.services import context_packet
from anvil.services import cycle_split_plan as plan_service
from anvil.services import evidence_contract
from anvil.services import loop_slices
from anvil.services import evidence_release as ev
from anvil.services import roles as roles_service
from anvil.services import task_workspace
from anvil.services import workflow as wf_service
from anvil.util import ConflictError, now_iso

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


@pytest.fixture
def conn(tmp_path, monkeypatch):
    from anvil import config

    data = tmp_path / "runtime-contract-data"
    monkeypatch.setattr(config, "TASK_WORKSPACES_DIR",
                        data / "task-workspaces")
    c = connect(str(tmp_path / "runtime-contract.db"))
    _task(c)
    for slug in ("dev", "qa", "lead"):
        roles_service.create(c, slug=slug, display_name=slug, definition={})
    yield c
    c.close()


def _workspace_file(conn, rel: str, content: str = "evidence-body") -> str:
    root = task_workspace.path_for("T1")
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _run(conn, wid: str, slice_id: str, *, run_id: str = "R1",
         role: str = "dev") -> str:
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, step_id,"
        " stage, started_at) VALUES (?,?,?,?,?,?,?,?)",
        (run_id, role, "T1", "running", wid, slice_id, "work", now_iso()))
    conn.commit()
    return run_id


def _block(packet, name: str) -> dict:
    return next(b for b in packet.blocks if b.get("name") == name)


def _names(packet) -> set[str]:
    return {str(b.get("name")) for b in packet.blocks}


def _started(conn, wid: str) -> dict:
    wf = wf_service.get_workflow(conn, wid)
    step = next(s for s in wf["steps"] if s["status"] == "pending")
    wf_service.advance(conn, wid, starter=lambda *a: {"id": f"run-{step['step_id']}"})
    return next(s for s in wf_service.get_workflow(conn, wid)["steps"]
                if s["step_id"] == step["step_id"])


# ---- Context Packet required blocks --------------------------------------


def test_structured_producer_context_has_evidence_contract_and_manifest(conn):
    wf = wf_service.create_workflow(conn, "T1", _flat_definition())
    run = _run(conn, wf["id"], "S1")
    packet = context_packet.build_context_packet(
        conn, run_id=run, role_slug="dev")

    assert packet.address.address_type == context_packet.ADDRESS_FLAT_SLICE
    assert "evidence_contract" in context_packet.REQUIRED_BLOCKS[
        context_packet.ADDRESS_FLAT_SLICE]
    assert "evidence_contract" in _names(packet)
    block = _block(packet, "evidence_contract")
    assert block["required"] is True
    text = packet.render()
    assert "E1" in text
    assert "reports/s1.md" in text
    assert "核心实现证据" in text
    assert "artifact" in text and "manifest" in text
    assert "S2" in text  # downstream consuming verify

    manifest_id = context_packet.record(conn, packet)
    row = conn.execute(
        "SELECT * FROM context_manifests WHERE id=?", (manifest_id,)).fetchone()
    blocks = json.loads(row["blocks_json"])
    assert any(b["name"] == "evidence_contract" for b in blocks)


def test_structured_verify_context_has_verification_contract_block(conn):
    wf = wf_service.create_workflow(conn, "T1", _flat_definition())
    shadow_candidate_version(
        conn, workflow_id=wf["id"], slice_id="S1", kind="artifact",
        ref="artifact:" + "a" * 64, digest="a" * 64, created_at=now_iso())
    shadow_agent_evidence(
        conn, task_id="T1", workflow_id=wf["id"], slice_id="S1",
        payload=[{"kind": "file", "ref": "reports/s1.md",
                  "requirement_id": "E1"}],
        submitted_at=now_iso())
    conn.commit()
    run = _run(conn, wf["id"], "S2", run_id="R2", role="qa")
    packet = context_packet.build_context_packet(
        conn, run_id=run, role_slug="qa")

    assert packet.address.address_type == (
        context_packet.ADDRESS_VERIFY_SLICE)
    assert "verification_contract" in context_packet.REQUIRED_BLOCKS[
        context_packet.ADDRESS_VERIFY_SLICE]
    assert "verification_contract" in _names(packet)
    assert "agent_evidence" in _names(packet)
    assert "candidate_version" in _names(packet)
    text = packet.render()
    assert "S1" in text and "E1" in text
    assert "reports/s1.md" in text
    assert "独立复现" in text
    assert "artifact:" + "a" * 64 in text


def test_verify_context_without_candidate_blocks_fail_closed(conn):
    wf = wf_service.create_workflow(conn, "T1", _flat_definition())
    shadow_agent_evidence(
        conn, task_id="T1", workflow_id=wf["id"], slice_id="S1",
        payload=[{"kind": "file", "ref": "reports/s1.md"}],
        submitted_at=now_iso())
    conn.commit()
    run = _run(conn, wf["id"], "S2", run_id="R2", role="qa")
    with pytest.raises(context_packet.MissingRequiredInput) as exc:
        context_packet.build_context_packet(conn, run_id=run, role_slug="qa")
    assert "candidate_version" in exc.value.missing
    assert "verification_contract" not in exc.value.missing


# ---- Submit contract validation & same-run retry -------------------------


def test_submit_rejects_missing_requirement_and_allows_same_run_resubmit(conn):
    wf = wf_service.create_workflow(conn, "T1", _flat_definition())
    step = _started(conn, wf["id"])
    assert step["status"] == "running"

    with pytest.raises(ConflictError) as exc:
        wf_service.submit_step(conn, wf["id"], "S1", "dev", "完成")
    message = str(exc.value)
    assert "evidence_contract_missing" in message
    assert "E1" in message
    assert "reports/s1.md" in message and "实现完成" in message
    assert "kind" in message and "ref" in message
    after = next(s for s in wf_service.get_workflow(conn, wf["id"])["steps"]
                 if s["step_id"] == "S1")
    assert after["status"] == "running"

    _workspace_file(conn, "reports/s1.md")
    wf = wf_service.submit_step(
        conn, wf["id"], "S1", "dev", "补齐证据",
        run_id=step["run_id"],
        evidence=[{"kind": "file", "ref": "reports/s1.md",
                   "requirement_id": "E1"}])
    after = next(s for s in wf["steps"] if s["step_id"] == "S1")
    assert after["status"] == "approved"


def test_submit_rejects_wrong_kind_and_missing_deliverable(conn):
    wf = wf_service.create_workflow(conn, "T1", _flat_definition(
        producer_requirement={"deliverables": ["reports/s1.md"]}))
    _started(conn, wf["id"])
    _workspace_file(conn, "reports/other.md")

    with pytest.raises(ConflictError) as exc:
        wf_service.submit_step(
            conn, wf["id"], "S1", "dev", "错误形态",
            evidence=[{"kind": "url", "ref": "https://example.test/e",
                       "requirement_id": "E1"}])
    message = str(exc.value)
    assert "evidence_contract_missing" in message
    assert "E1" in message and "file" in message

    # Right kind but the declared deliverable was never materialized.
    with pytest.raises(ConflictError) as exc:
        wf_service.submit_step(
            conn, wf["id"], "S1", "dev", "缺交付件",
            evidence=[{"kind": "file", "ref": "reports/other.md",
                       "requirement_id": "E1"}])
    message = str(exc.value)
    assert "evidence_contract_missing" in message
    assert "reports/s1.md" in message


def test_submit_derives_single_artifact_candidate(conn):
    wf = wf_service.create_workflow(conn, "T1", _flat_definition())
    step = _started(conn, wf["id"])
    digest = _workspace_file(conn, "reports/s1.md", "single-deliverable")
    wf = wf_service.submit_step(
        conn, wf["id"], "S1", "dev", "完成", run_id=step["run_id"],
        evidence=[{"kind": "file", "ref": "reports/s1.md",
                   "requirement_id": "E1"}])
    after = next(s for s in wf["steps"] if s["step_id"] == "S1")
    assert after["status"] == "approved"
    candidate_id = conn.execute(
        "SELECT candidate_version_id FROM workflow_slices "
        "WHERE workflow_id=? AND slice_id='S1'", (wf["id"],)).fetchone()[0]
    candidate = ev.get_candidate(conn, candidate_id)
    assert candidate["kind"] == "artifact"
    assert candidate["ref"] == f"artifact:{digest}"
    assert candidate["digest"] == digest
    deliverable = conn.execute(
        "SELECT * FROM task_deliverables WHERE task_id='T1' AND "
        "step_id='S1' AND ref='reports/s1.md'").fetchone()
    assert deliverable is not None
    assert deliverable["digest"] == digest


def test_submit_derives_manifest_candidate_for_multiple_deliverables(conn):
    wf = wf_service.create_workflow(conn, "T1", _flat_definition(
        producer_requirement={
            "deliverables": ["reports/s1.md", "reports/s1-extra.md"]}))
    step = _started(conn, wf["id"])
    d1 = _workspace_file(conn, "reports/s1.md", "one")
    d2 = _workspace_file(conn, "reports/s1-extra.md", "two")
    wf_service.submit_step(
        conn, wf["id"], "S1", "dev", "完成", run_id=step["run_id"],
        evidence=[{"kind": "file", "ref": "reports/s1.md",
                   "requirement_id": "E1"}])
    candidate_id = conn.execute(
        "SELECT candidate_version_id FROM workflow_slices "
        "WHERE workflow_id=? AND slice_id='S1'", (wf["id"],)).fetchone()[0]
    candidate = ev.get_candidate(conn, candidate_id)
    assert candidate["kind"] == "manifest"
    assert candidate["ref"].startswith("manifest:")
    assert candidate["manifest_digest"] == candidate["ref"].split(":", 1)[1]
    refs = {item["ref"] for item in candidate["artifacts"]}
    assert refs == {"reports/s1.md", "reports/s1-extra.md"}
    assert {item["digest"] for item in candidate["artifacts"]} == {d1, d2}


def test_submit_prefers_explicit_candidate_and_enforces_allowed_kinds(conn):
    wf = wf_service.create_workflow(conn, "T1", _flat_definition(
        producer_policy={"allowed_kinds": ["artifact", "manifest"],
                         "preferred_kind": "artifact"}))
    step = _started(conn, wf["id"])
    _workspace_file(conn, "reports/s1.md")
    sha = "b" * 64
    wf = wf_service.submit_step(
        conn, wf["id"], "S1", "dev", "完成", run_id=step["run_id"],
        evidence=[{"kind": "file", "ref": "reports/s1.md",
                   "requirement_id": "E1"}],
        candidate_version_ref=f"artifact:{sha}")
    after = next(s for s in wf["steps"] if s["step_id"] == "S1")
    assert after["status"] == "approved"
    candidate_id = conn.execute(
        "SELECT candidate_version_id FROM workflow_slices "
        "WHERE workflow_id=? AND slice_id='S1'", (wf["id"],)).fetchone()[0]
    candidate = ev.get_candidate(conn, candidate_id)
    assert candidate["ref"] == f"artifact:{sha}"


def test_submit_rejects_disallowed_explicit_candidate_kind_before_write(conn):
    wf = wf_service.create_workflow(conn, "T1", _flat_definition(
        producer_policy={"allowed_kinds": ["artifact", "manifest"],
                         "preferred_kind": "artifact"}))
    step = _started(conn, wf["id"])
    _workspace_file(conn, "reports/s1.md")
    with pytest.raises(ConflictError) as exc:
        wf_service.submit_step(
            conn, wf["id"], "S1", "dev", "完成", run_id=step["run_id"],
            evidence=[{"kind": "file", "ref": "reports/s1.md",
                       "requirement_id": "E1"}],
            candidate_version_ref="git:" + "c" * 40)
    assert "candidate" in str(exc.value).lower()
    step_row = conn.execute(
        "SELECT status FROM workflow_steps WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],)).fetchone()
    assert step_row["status"] == "running"
    assert conn.execute(
        "SELECT COUNT(*) FROM candidate_versions WHERE workflow_id=?",
        (wf["id"],)).fetchone()[0] == 0


def test_submit_fails_closed_when_candidate_cannot_be_derived(conn):
    """A URL-only evidence entry has no immutable digest to derive."""
    contract = _producer_contract(requirement={
        "kind": "url",
        "description": "可访问的公开复现链接与结论"})
    contract["requirements"][0].pop("deliverables", None)
    contract["candidate_policy"] = {
        "required": True, "allowed_kinds": ["artifact", "manifest"],
        "preferred_kind": "artifact", "source": "evidence"}
    wf = wf_service.create_workflow(
        conn, "T1", _flat_definition(producer=contract))
    _started(conn, wf["id"])
    with pytest.raises(ConflictError) as exc:
        wf_service.submit_step(
            conn, wf["id"], "S1", "dev", "完成",
            evidence=[{"kind": "url", "ref": "https://example.test/repro",
                       "requirement_id": "E1"}])
    assert "candidate" in str(exc.value).lower()
    step_row = conn.execute(
        "SELECT status FROM workflow_steps WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],)).fetchone()
    assert step_row["status"] == "running"
    assert conn.execute(
        "SELECT COUNT(*) FROM candidate_versions WHERE workflow_id=?",
        (wf["id"],)).fetchone()[0] == 0


def test_read_only_audit_report_derives_real_manifest_candidate(conn):
    conn.execute(
        "UPDATE tasks SET title='只读安全审计', tags_json=? WHERE id='T1'",
        (json.dumps(["audit"]),))
    conn.commit()
    contract = _producer_contract(
        requirement={
            "description": "列出只读审计发现的文件:行号与复现结论",
            "deliverables": ["reports/audit.md"]},
        candidate_policy={
            "allowed_kinds": ["artifact", "manifest"],
            "preferred_kind": "manifest",
            "source": "findings_report"})
    wf = wf_service.create_workflow(conn, "T1", _flat_definition(
        producer=contract))
    step = _started(conn, wf["id"])
    digest = _workspace_file(conn, "reports/audit.md", "audit-report")
    wf_service.submit_step(
        conn, wf["id"], "S1", "dev", "审计完成", run_id=step["run_id"],
        evidence=[{"kind": "file", "ref": "reports/audit.md",
                   "requirement_id": "E1"}])
    candidate_id = conn.execute(
        "SELECT candidate_version_id FROM workflow_slices "
        "WHERE workflow_id=? AND slice_id='S1'", (wf["id"],)).fetchone()[0]
    candidate = ev.get_candidate(conn, candidate_id)
    assert candidate["kind"] == "manifest"
    assert candidate["manifest_digest"]
    assert {item["digest"] for item in candidate["artifacts"]} == {digest}


# ---- Legacy compatibility ------------------------------------------------


def test_structured_loop_cycle_context_renders_inherited_contracts(conn):
    definition = {
        "weight": "standard",
        "steps": [
            {"id": "P1", "title": "切片计划", "role": "dev",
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
                        {"id": "verify", "title": "独立验证", "role": "qa",
                         "depends_on": ["impl"], "entry": ["实现完成"],
                         "acceptance": ["验证通过"],
                         "verification_contract": _verify_contract(
                             required_evidence_refs=[{
                                 "step_id": "impl", "requirement_id": "E1"}])},
                    ],
                },
            },
        ],
    }
    wf = wf_service.create_workflow(conn, "T1", definition)
    plan = plan_service.submit_split_plan(conn, wf["id"], "L1", "P1", {
        "cycles": [{
            "cycle_key": "C1", "title": "C1",
            "delivers": ["C1 交付"], "acceptance": ["C1 验收通过"],
            "materials": [{"kind": "note", "ref": "C1 scope"}],
            "slice_order": ["impl", "verify"],
            "logical_steps": [
                {"logical_step_id": "impl"},
                {"logical_step_id": "verify"},
            ],
        }],
    })
    published = plan_service.publish_split_plan(conn, plan["plan_id"])
    cycle_id = published["cycles"][0]["cycle_id"]
    slices = {
        row["logical_step_id"]: row["slice_id"]
        for row in loop_slices.cycle_slices(conn, wf["id"], cycle_id)
    }
    first = context_packet.build_context_packet(
        conn, task_id="T1", workflow_id=wf["id"],
        slice_id=slices["impl"], role_slug="dev")
    assert first.address.address_type == (
        context_packet.ADDRESS_LOOP_FIRST_SLICE)
    assert {"evidence_contract", "cycle_spec", "entry_materials",
            "split_plan"} <= _names(first)
    text = first.render()
    assert "E1" in text and "reports/slice.md" in text and "verify" in text

    shadow_candidate_version(
        conn, workflow_id=wf["id"], slice_id=slices["impl"], kind="artifact",
        ref="artifact:" + "e" * 64, digest="e" * 64, created_at=now_iso())
    shadow_agent_evidence(
        conn, task_id="T1", workflow_id=wf["id"], slice_id=slices["impl"],
        payload=[{"kind": "file", "ref": "reports/slice.md",
                  "requirement_id": "E1"}],
        submitted_at=now_iso())
    conn.commit()
    verify = context_packet.build_context_packet(
        conn, task_id="T1", workflow_id=wf["id"],
        slice_id=slices["verify"], role_slug="qa")
    assert verify.address.address_type == context_packet.ADDRESS_VERIFY_SLICE
    assert {"verification_contract", "agent_evidence",
            "candidate_version"} <= _names(verify)
    vtext = verify.render()
    assert "reports/slice.md" in vtext
    assert "E1" in vtext and slices["impl"] in vtext
    assert "独立复现" in vtext
    assert "artifact:" + "e" * 64 in vtext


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


def test_legacy_workflow_context_derives_compat_contracts(conn):
    wf = wf_service.create_workflow(
        conn, "T1", _legacy_definition(), enforce_evidence_contracts=False)
    run = _run(conn, wf["id"], "S1", run_id="R-L1", role="dev")
    producer = context_packet.build_context_packet(
        conn, run_id=run, role_slug="dev")
    assert "evidence_contract" in _names(producer)
    assert "E1" in producer.render() and "S2" in producer.render()

    shadow_candidate_version(
        conn, workflow_id=wf["id"], slice_id="S1", kind="artifact",
        ref="artifact:" + "d" * 64, digest="d" * 64, created_at=now_iso())
    shadow_agent_evidence(
        conn, task_id="T1", workflow_id=wf["id"], slice_id="S1",
        payload=[{"kind": "file", "ref": "reports/legacy.md"}],
        submitted_at=now_iso())
    conn.commit()
    run2 = _run(conn, wf["id"], "S2", run_id="R-L2", role="qa")
    verify = context_packet.build_context_packet(
        conn, run_id=run2, role_slug="qa")
    assert verify.address.address_type == context_packet.ADDRESS_VERIFY_SLICE
    assert "verification_contract" in _names(verify)
    assert "S1" in verify.render() and "E1" in verify.render()
    # Historical definition is never rewritten.
    definition = json.loads(conn.execute(
        "SELECT definition_json FROM workflows WHERE id=?", (wf["id"],)
    ).fetchone()[0])
    assert "evidence_contract" not in json.dumps(definition)


def test_legacy_verify_dependent_submit_requires_non_empty_real_evidence(conn):
    wf = wf_service.create_workflow(
        conn, "T1", _legacy_definition(), enforce_evidence_contracts=False)
    _started(conn, wf["id"])
    with pytest.raises(ConflictError) as exc:
        wf_service.submit_step(conn, wf["id"], "S1", "dev", "完成")
    assert "evidence_contract_missing" in str(exc.value)
    assert "E1" in str(exc.value)
    digest = _workspace_file(conn, "reports/legacy.md")
    wf_service.submit_step(
        conn, wf["id"], "S1", "dev", "完成",
        evidence=[{"kind": "file", "ref": "reports/legacy.md",
                   "sha256": digest}])
    candidate = conn.execute(
        "SELECT kind, ref FROM candidate_versions WHERE workflow_id=? "
        "AND slice_id='S1'", (wf["id"],)).fetchone()
    assert candidate is not None
    assert candidate["kind"] == "artifact"
    assert candidate["ref"] == f"artifact:{digest}"


# ---- Acceptance Evidence binding / invalidation ---------------------------


def test_acceptance_evidence_binds_contract_and_candidate_change_invalidates(conn):
    wf = wf_service.create_workflow(conn, "T1", _flat_definition())
    first = ev.register_candidate(
        conn, wf["id"], kind="artifact", ref=f"artifact:{'1' * 64}",
        digest="1" * 64, slice_id=None)
    accepted = ev.record_acceptance_evidence(
        conn, wf["id"], slice_id="S2", rule_id="验证通过", scope="S1",
        result="passed", verified_by="engine",
        candidate_version_id=first["candidate_version_id"])
    details = accepted["details"]
    assert details.get("contract_hash")
    assert details.get("contract_refs", {}).get("verification_contract")
    assert details.get("candidate_version_id") in (
        None, first["candidate_version_id"])
    assert accepted["candidate_version_id"] == first["candidate_version_id"]

    # A new candidate for the upstream producer invalidates the downstream
    # Acceptance Evidence bound to the old candidate.
    second = ev.register_candidate(
        conn, wf["id"], kind="artifact", ref=f"artifact:{'2' * 64}",
        digest="2" * 64, slice_id="S1")
    assert second["candidate_version_id"] != first["candidate_version_id"]
    row = conn.execute(
        "SELECT invalidated_at FROM acceptance_evidence WHERE evidence_id=?",
        (accepted["evidence_id"],)).fetchone()
    assert row["invalidated_at"]


def _chain_definition() -> dict:
    return {
        "weight": "standard",
        "steps": [
            {
                "id": "A", "title": "审计一", "role": "dev",
                "depends_on": [], "acceptance": ["审计完成"],
                "evidence_contract": _producer_contract(
                    requirement={"id": "E1", "acceptance_refs": ["验证通过"],
                                 "deliverables": ["reports/a.md"]}),
            },
            {
                "id": "B", "title": "整合二", "role": "dev",
                "depends_on": ["A"], "acceptance": ["整合完成"],
                "evidence_contract": _producer_contract(
                    requirement={"id": "E1", "acceptance_refs": ["验证通过"],
                                 "deliverables": ["reports/b.md"]}),
            },
            {
                "id": "V", "title": "独立验证", "role": "qa",
                "depends_on": ["B"], "acceptance": ["验证通过"],
                "verification_contract": _verify_contract(
                    required_evidence_refs=[
                        {"step_id": "A", "requirement_id": "E1"},
                        {"step_id": "B", "requirement_id": "E1"}],
                    acceptance_refs=["验证通过"]),
            },
        ],
    }


def test_verify_context_delivers_transitive_upstream_evidence_and_candidate(conn):
    from anvil.services import context_preflight
    from anvil.services import workflow_state

    wf = wf_service.create_workflow(conn, "T1", _chain_definition())
    shadow_candidate_version(
        conn, workflow_id=wf["id"], slice_id="A", kind="artifact",
        ref="artifact:" + "a" * 64, digest="a" * 64, created_at=now_iso())
    shadow_agent_evidence(
        conn, task_id="T1", workflow_id=wf["id"], slice_id="A",
        payload=[{"kind": "file", "ref": "reports/a.md",
                  "requirement_id": "E1"}],
        submitted_at=now_iso())
    conn.commit()

    # Preflight sees A's transitive evidence/candidate but still reports B's
    # missing requirement (A is not dropped just because it is indirect).
    pf = context_preflight.preflight_slice(
        conn, workflow_id=wf["id"], slice_id="V", task_id="T1",
        role_slug="qa")
    assert "agent_evidence" not in pf.get("missing_blocks", [])
    assert [r["source_slice_id"] for r in pf["missing_requirements"]] == ["B"]

    run = _run(conn, wf["id"], "V", run_id="R-CHAIN", role="qa")
    packet = context_packet.build_context_packet(
        conn, run_id=run, role_slug="qa")
    text = packet.render()
    assert "reports/a.md" in text
    assert "artifact:" + "a" * 64 in text
    assert "A" in text and "E1" in text


def test_contract_bearing_workflow_non_producer_contractless_is_not_legacy_compat(
        conn):
    definition = {
        "weight": "standard",
        "steps": [
            {"id": "S1", "title": "实现", "role": "dev",
             "depends_on": [], "acceptance": ["验证通过"],
             "evidence_contract": _producer_contract(
                 requirement={"acceptance_refs": ["验证通过"]})},
            {"id": "S2", "title": "独立验证", "role": "qa",
             "depends_on": ["S1"], "acceptance": ["验证通过"],
             "verification_contract": _verify_contract(
                 acceptance_refs=["验证通过"])},
            {"id": "S3", "title": "收尾", "role": "dev",
             "depends_on": ["S2"], "acceptance": ["验证通过"]},
        ],
    }
    wf = wf_service.create_workflow(
        conn, "T1", definition, enforce_evidence_contracts=False)
    contract = evidence_contract.runtime_slice_contract(conn, wf["id"], "S3")
    assert contract["compat"] is False
    assert contract["origin"] == "missing_structured"
    assert contract["missing_structured"] is True


@pytest.mark.parametrize("sources", [0, 1, 2])
def test_cycle_handoff_requires_unique_local_ancestor_despite_global_name(conn, sources):
    from anvil.services.evidence_contract_runtime import ContractSnapshot

    def manuscript(sid, cycle):
        return {
            "slice_id": sid, "logical_step_id": "editor", "cycle_id": cycle,
            "slice_evidence_contract": {"requirements": [
                {"id": "E1", "deliverables": [sid + ".md"]}]},
        }

    upstream = [manuscript(f"local-{i}", "chapter") for i in range(sources)]
    receiver = {
        "slice_id": "proof", "cycle_id": "chapter", "logical_step_id": "reader",
        "depends_on_json": json.dumps([r["slice_id"] for r in upstream]),
        "slice_evidence_contract": {
            "loop_step_id": "book", "cycle_key": "one",
            "verification_contract": {"required_evidence_refs": [
                {"step_id": "editor", "requirement_id": "E1"}]},
        },
    }
    rows = [manuscript("editor", None), manuscript("unrelated", "chapter"),
            *upstream, receiver]
    contract = ContractSnapshot(conn, "W", canonical=rows).resolve("proof")
    if sources == 1:
        [expected] = contract["expected_evidence"]
        assert expected["slice_id"] == "local-0"
        assert expected["deliverables"] == ["local-0.md"]
    else:
        assert contract["missing_structured"]
        assert not contract["expected_evidence"]
