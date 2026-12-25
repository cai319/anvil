"""#502: Loop Split Plan evidence contract inheritance, refinement and projection."""
from __future__ import annotations

import hashlib
import json

import pytest

from anvil.db import connect
from anvil.services import cycle_split_plan as plan_service
from anvil.services import roles as roles_service
from anvil.services import slices as slices_service
from anvil.services import workflow as wf_service
from anvil.services.weights import definition_hash
from anvil.util import ConflictError, now_iso

from tests.conftest import seed_task_row as _task


def _producer_contract(**overrides) -> dict:
    req = {
        "id": "E1",
        "kind": "file",
        "description": "核心审查结论、复现依据与文件:行号",
        "acceptance_refs": ["实现完成", "验证通过"],
        "deliverables": ["reports/base.md"],
    }
    req.update(overrides.pop("requirement", {}))
    policy = {
        "required": True,
        "allowed_kinds": ["artifact", "manifest"],
        "preferred_kind": "manifest",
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
            {"step_id": "impl", "requirement_id": "E1"}],
        "acceptance_refs": ["验证通过"],
        "method": "独立复现并打开交付件核对文件:行号",
    }
    contract.update(overrides)
    return contract


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "evidence-split-plan.db"))
    _task(c)
    for slug in ("dev", "qa", "lead", "pm"):
        roles_service.create(c, slug=slug, display_name=slug, definition={})
    return c


def _loop_workflow(conn, *, producer_contract=None, verify_contract=None,
                   extra_body: list[dict] | None = None,
                   enforce_contracts: bool = True) -> str:
    body = [
        {
            "id": "impl", "title": "实现", "role": "dev",
            "depends_on": [], "entry": ["拿到切片"],
            "acceptance": ["实现完成", "验证通过"],
            "deliverables": ["reports/template.md"],
            "evidence_contract": (
                producer_contract if producer_contract is not None
                else _producer_contract()),
        },
        {
            "id": "verify", "title": "独立验证", "role": "qa",
            "depends_on": ["impl"],
            "entry": ["实现完成"], "acceptance": ["验证通过"],
            "verification_contract": (
                verify_contract if verify_contract is not None
                else _verify_contract()),
        },
    ]
    if extra_body:
        body = [*body, *extra_body]
    definition = {
        "weight": "standard",
        "steps": [
            {"id": "P1", "title": "切片计划", "role": "dev",
             "kind": "plan_slices", "acceptance": ["切片计划完整"]},
            {
                "id": "deliver", "title": "交付循环", "depends_on": ["P1"],
                "entry": ["计划已发布"], "acceptance": ["本轮交付完成"],
                "loop": {"loop_key": "L1", "kind": "delivery",
                         "cycles": ["seed"], "body": body},
            },
        ],
    }
    wf = wf_service.create_workflow(
        conn, "T1", definition,
        enforce_evidence_contracts=enforce_contracts)
    return wf["id"]


def _cycle(key: str, *, impl: dict | None = None,
           verify: dict | None = None, blocked_by: list[str] | None = None,
           acceptance: list[str] | None = None) -> dict:
    return {
        "cycle_key": key,
        "title": f"切片 {key}",
        "delivers": [f"{key} 交付"],
        "acceptance": acceptance or [f"{key} 验收通过"],
        "materials": [{"kind": "note", "ref": f"{key} scope"}],
        "slice_order": ["impl", "verify"],
        "logical_steps": [
            {"logical_step_id": "impl", **(impl or {})},
            {"logical_step_id": "verify", **(verify or {})},
        ],
        **({"blocked_by": blocked_by} if blocked_by else {}),
    }


def _plan(*cycles: dict) -> dict:
    return {"cycles": list(cycles)}


def _slice_row(conn, wid: str, cycle_key: str, logical_id: str) -> dict:
    row = conn.execute(
        "SELECT * FROM workflow_slices WHERE workflow_id=? AND cycle_key=? "
        "AND logical_step_id=? AND slice_kind='loop_slice'",
        (wid, cycle_key, logical_id)).fetchone()
    assert row is not None, f"missing slice {cycle_key}/{logical_id}"
    return dict(row)


def _contract_of(row: dict) -> dict:
    return json.loads(row["slice_evidence_contract_json"])


def _sha256(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ---- inheritance + cycle-specific refinement ------------------------------


def test_cycle_inherits_template_contract_and_refines_cycle_details(conn):
    wid = _loop_workflow(conn)
    before_definition = conn.execute(
        "SELECT definition_json, definition_hash FROM workflows WHERE id=?",
        (wid,)).fetchone()
    before_hash = definition_hash(json.loads(before_definition["definition_json"]))

    refined_impl = {
        "scope_paths": ["src/auth/", "tests/auth/"],
        "deliverables": ["reports/auth/c1.md"],
        "evidence_contract": {
            "requirements": [
                {
                    "id": "E1",
                    "kind": "file",
                    "description": (
                        "核心审查结论、复现依据与文件:行号；"
                        "C1 聚焦 auth 模块 FIND-1"),
                    "acceptance_refs": ["实现完成", "验证通过"],
                    "deliverables": [
                        "reports/base.md", "reports/auth/c1.md"],
                },
                {
                    "id": "E2",
                    "kind": "file",
                    "description": "C1 auth 模块 FIND-1 修复验证记录与文件:行号",
                    "acceptance_refs": ["实现完成"],
                    "deliverables": ["reports/auth/c1-fix.md"],
                },
            ],
            "candidate_policy": {
                "required": True,
                "allowed_kinds": ["artifact", "manifest"],
                "preferred_kind": "manifest",
                "source": "deliverables",
            },
        },
    }
    refined_verify = {
        "verification_contract": {
            "required_evidence_refs": [
                {"step_id": "impl", "requirement_id": "E1"},
                {"step_id": "impl", "requirement_id": "E2"},
            ],
            "acceptance_refs": ["验证通过"],
            "method": (
                "独立复现并打开交付件核对文件:行号；C1 复跑 auth 用例"),
        },
    }
    plan = _plan(
        _cycle("C1", impl=refined_impl, verify=refined_verify),
        _cycle("C2", blocked_by=["C1"]),
    )
    submitted = plan_service.submit_split_plan(
        conn, wid, "deliver", "P1", plan)
    published = plan_service.publish_split_plan(conn, submitted["plan_id"])
    assert published["state"] == "published"

    c1_impl = _slice_row(conn, wid, "C1", "impl")
    c1_contract = _contract_of(c1_impl)
    ids = [req["id"] for req in c1_contract["requirements"]]
    assert ids == ["E1", "E2"]
    assert c1_contract["requirements"][0]["deliverables"] == [
        "reports/base.md", "reports/auth/c1.md"]
    assert "C1 聚焦 auth" in c1_contract["requirements"][0]["description"]
    assert c1_contract["requirements"][1]["kind"] == "file"
    assert c1_contract["candidate_policy"]["source"] == "deliverables"
    assert c1_contract["lineage"]["template_logical_step_id"] == "impl"
    assert c1_contract["lineage"]["inherited_requirement_ids"] == ["E1"]
    assert c1_contract["lineage"]["added_requirement_ids"] == ["E2"]
    assert c1_contract["lineage"]["refined_requirement_ids"] == ["E1"]
    assert c1_impl["slice_evidence_contract_hash"] == _sha256(
        c1_impl["slice_evidence_contract_json"])
    assert c1_impl["evidence_required"] == 1
    assert json.loads(c1_impl["deliverables_json"]) == [
        "reports/template.md", "reports/auth/c1.md"]
    assert json.loads(c1_impl["scope_paths_json"]) == [
        "src/auth/", "tests/auth/"]

    c1_verify = _slice_row(conn, wid, "C1", "verify")
    c1_vc = _contract_of(c1_verify)["verification_contract"]
    assert c1_vc["required_evidence_refs"] == [
        {"step_id": "impl", "requirement_id": "E1"},
        {"step_id": "impl", "requirement_id": "E2"},
    ]
    assert "C1 复跑 auth" in c1_vc["method"]
    assert c1_verify["slice_evidence_contract_hash"] == _sha256(
        c1_verify["slice_evidence_contract_json"])

    # C2 did not refine: it inherits the approved template contract verbatim.
    c2_impl = _slice_row(conn, wid, "C2", "impl")
    c2_contract = _contract_of(c2_impl)
    assert [req["id"] for req in c2_contract["requirements"]] == ["E1"]
    assert c2_contract["lineage"]["added_requirement_ids"] == []
    assert c2_contract["requirements"][0]["deliverables"] == [
        "reports/base.md"]
    assert json.loads(c2_impl["deliverables_json"]) == ["reports/template.md"]

    after_definition = conn.execute(
        "SELECT definition_json, definition_hash FROM workflows WHERE id=?",
        (wid,)).fetchone()
    assert after_definition["definition_json"] == before_definition["definition_json"]
    assert after_definition["definition_hash"] == before_definition["definition_hash"]
    assert definition_hash(json.loads(after_definition["definition_json"])) == (
        before_hash)
    assert "slice_evidence_contract" not in after_definition["definition_json"]

    public = slices_service.read_model(conn, wid)
    assert public is not None
    public_c1 = next(
        item for item in public["slices"]
        if item["cycle_key"] == "C1" and item["logical_step_id"] == "impl")
    assert public_c1["slice_evidence_contract"]["requirements"][1]["id"] == "E2"
    assert public_c1["slice_evidence_contract_hash"] == _sha256(
        c1_impl["slice_evidence_contract_json"])


# ---- missing contract / weakening rejection ------------------------------


def _expect_rejected(conn, wid: str, plan: dict) -> str:
    with pytest.raises(ConflictError) as exc:
        plan_service.submit_split_plan(conn, wid, "deliver", "P1", plan)
    return str(exc.value)


def test_split_plan_rejects_cycle_without_resolved_contract(conn):
    wid = _loop_workflow(conn, enforce_contracts=False, extra_body=[{
        "id": "index", "title": "准备索引", "role": "dev",
        "depends_on": [], "entry": ["拿到任务"], "acceptance": ["索引可用"],
    }])
    plan = _plan({
        "cycle_key": "C1", "title": "C1",
        "delivers": ["d1"], "acceptance": ["a1"],
        "materials": [{"kind": "note", "ref": "n1"}],
        "slice_order": ["impl", "verify", "index"],
        "logical_steps": [
            {"logical_step_id": "impl"},
            {"logical_step_id": "verify"},
            {"logical_step_id": "index"},
        ],
    })
    message = _expect_rejected(conn, wid, plan)
    assert "missing_evidence_contract" in message
    assert "C1" in message
    assert "index" in message
    assert conn.execute(
        "SELECT COUNT(*) FROM cycle_split_plans").fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM cycles WHERE workflow_id=? AND cycle_key='C1'",
        (wid,)).fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM workflow_slices WHERE workflow_id=? "
        "AND cycle_key='C1'", (wid,)).fetchone()[0] == 0


def test_split_plan_rejects_clearing_inherited_contract(conn):
    wid = _loop_workflow(conn)
    plan = _plan(_cycle(
        "C1",
        impl={"evidence_contract": None},
        verify={"verification_contract": None}))
    message = _expect_rejected(conn, wid, plan)
    assert "weakened_template_contract" in message
    assert "C1" in message
    assert "clearing" in message or "clear inherited" in message


def test_split_plan_rejects_deleting_inherited_requirement(conn):
    wid = _loop_workflow(conn)
    plan = _plan(_cycle("C1", impl={
        "evidence_contract": {
            "requirements": [{
                "id": "E2",
                "kind": "file",
                "description": "C1 新增审查记录与文件:行号",
                "acceptance_refs": ["实现完成"],
                "deliverables": ["reports/c1.md"],
            }],
        },
    }, verify={
        "verification_contract": {
            "required_evidence_refs": [
                {"step_id": "impl", "requirement_id": "E2"}],
        },
    }))
    message = _expect_rejected(conn, wid, plan)
    assert "weakened_template_contract" in message
    assert "E1" in message
    assert "C1" in message
    assert "impl" in message
    assert "弱化模板契约" in message


def test_split_plan_rejects_required_to_optional_weakening(conn):
    wid = _loop_workflow(conn)
    plan = _plan(_cycle("C1", impl={
        "evidence_contract": {
            "candidate_policy": {"required": False},
        },
    }))
    message = _expect_rejected(conn, wid, plan)
    assert "weakened_template_contract" in message
    assert "required" in message
    assert "C1" in message
    assert "impl" in message


def test_split_plan_rejects_narrowed_kinds_and_dropped_deliverables(conn):
    wid = _loop_workflow(conn)
    narrowed = _plan(_cycle("C1", impl={
        "evidence_contract": {
            "requirements": [{
                "id": "E1",
                "kind": "artifact",
                "deliverables": ["reports/other.md"],
            }],
        },
    }))
    message = _expect_rejected(conn, wid, narrowed)
    assert "weakened_template_contract" in message
    assert "kind" in message
    assert "E1" in message
    assert "deliverables" in message
    assert "reports/base.md" in message


def test_split_plan_rejects_broken_verify_consumption_mapping(conn):
    wid = _loop_workflow(conn)
    plan = _plan(_cycle("C1", verify={
        "verification_contract": {
            "required_evidence_refs": [],
        },
    }))
    message = _expect_rejected(conn, wid, plan)
    assert "weakened_template_contract" in message
    assert "verify consumption mapping" in message
    assert "E1" in message
    assert "C1" in message
    assert "verify" in message


def test_split_plan_rejects_weakened_verify_method_and_acceptance(conn):
    wid = _loop_workflow(conn)
    method_plan = _plan(_cycle("C1", verify={
        "verification_contract": {"method": "看一眼通过"},
    }))
    message = _expect_rejected(conn, wid, method_plan)
    assert "weakened_template_contract" in message
    assert "method" in message

    acc_plan = _plan(_cycle("C1", verify={
        "verification_contract": {
            "required_evidence_refs": [
                {"step_id": "impl", "requirement_id": "E1"}],
            "acceptance_refs": [],
        },
    }))
    message = _expect_rejected(conn, wid, acc_plan)
    assert "weakened_template_contract" in message
    assert "acceptance_refs" in message


def test_split_plan_rejects_uncovered_verify_acceptance(conn):
    wid = _loop_workflow(conn)
    plan = _plan(_cycle("C1", verify={
        "verification_contract": {
            "acceptance_refs": ["验证通过", "C1 验收通过"],
        },
    }))
    message = _expect_rejected(conn, wid, plan)
    assert "verify_acceptance_uncovered" in message
    assert "C1 验收通过" in message
    assert "C1" in message
    assert "verify" in message


def test_split_plan_rejects_unknown_verify_requirement(conn):
    wid = _loop_workflow(conn)
    plan = _plan(_cycle("C1", verify={
        "verification_contract": {
            "required_evidence_refs": [
                {"step_id": "impl", "requirement_id": "E1"},
                {"step_id": "impl", "requirement_id": "E9"},
            ],
        },
    }))
    message = _expect_rejected(conn, wid, plan)
    assert "verify_unknown_evidence_requirement" in message
    assert "E9" in message
    assert "verify" in message


def test_split_plan_rejects_missing_deliverables_for_candidate_source(conn):
    contract = _producer_contract(candidate_policy={
        "source": "evidence", "allowed_kinds": ["artifact", "manifest"],
        "preferred_kind": "artifact"})
    contract["requirements"][0].pop("deliverables", None)
    verify = _verify_contract()
    # The template loop declares an evidence-source policy; the cycle refines
    # it to deliverables without declaring any concrete deliverable path.
    wid = _workflow_with_body_contracts(
        conn, producer_contract=contract, verify_contract=verify,
        body_impl_extra={"deliverables": []})
    plan = _plan(_cycle("C1", impl={
        "evidence_contract": {
            "candidate_policy": {"source": "deliverables"},
        },
    }))
    message = _expect_rejected(conn, wid, plan)
    assert "verify_consumer_missing_candidate_source" in message
    assert "deliverables" in message
    assert "C1" in message
    assert "impl" in message


# ---- versioning / immutability -------------------------------------------


def test_published_contract_requires_new_plan_version_and_never_silently_rewrites(
        conn):
    wid = _loop_workflow(conn)
    first = plan_service.submit_split_plan(
        conn, wid, "deliver", "P1",
        _plan(_cycle("C1", impl={
            "evidence_contract": {
                "requirements": [{
                    "id": "E1",
                    "description": "核心审查结论、复现依据与文件:行号 v1",
                }],
            },
        })))
    plan_service.publish_split_plan(conn, first["plan_id"])
    row_v1 = _slice_row(conn, wid, "C1", "impl")
    hash_v1 = row_v1["slice_evidence_contract_hash"]
    assert "v1" in _contract_of(row_v1)["requirements"][0]["description"]

    revised = plan_service.submit_split_plan(
        conn, wid, "deliver", "P1",
        _plan(_cycle("C1", impl={
            "evidence_contract": {
                "requirements": [
                    {"id": "E1",
                     "description": "核心审查结论、复现依据与文件:行号 v2"},
                    {"id": "E2", "kind": "file",
                     "description": "C1 新增缺陷记录与文件:行号",
                     "acceptance_refs": ["实现完成"],
                     "deliverables": ["reports/c1.md"]},
                ],
            },
        }, verify={
            "verification_contract": {
                "required_evidence_refs": [
                    {"step_id": "impl", "requirement_id": "E1"},
                    {"step_id": "impl", "requirement_id": "E2"}],
            },
        })))
    assert revised["plan_id"] != first["plan_id"]
    plan_service.publish_split_plan(conn, revised["plan_id"])
    old = conn.execute(
        "SELECT state, rejection_reason FROM cycle_split_plans WHERE plan_id=?",
        (first["plan_id"],)).fetchone()
    assert old["state"] == "rejected"
    assert revised["plan_id"] in old["rejection_reason"]
    row_v2 = _slice_row(conn, wid, "C1", "impl")
    hash_v2 = row_v2["slice_evidence_contract_hash"]
    assert hash_v2 != hash_v1
    assert "v2" in _contract_of(row_v2)["requirements"][0]["description"]
    assert [r["id"] for r in _contract_of(row_v2)["requirements"]] == [
        "E1", "E2"]

    # Once a slice advanced, a revision cannot silently overwrite its contract.
    conn.execute(
        "UPDATE workflow_slices SET status='running' WHERE slice_id=?",
        (row_v2["slice_id"],))
    conn.commit()
    third = plan_service.submit_split_plan(
        conn, wid, "deliver", "P1",
        _plan(_cycle("C1", impl={
            "evidence_contract": {
                "requirements": [{
                    "id": "E1",
                    "description": "核心审查结论、复现依据与文件:行号 v3",
                }, {
                    "id": "E2", "kind": "file",
                    "description": "C1 新增缺陷记录与文件:行号",
                    "acceptance_refs": ["实现完成"],
                    "deliverables": ["reports/c1.md"],
                }],
            },
        }, verify={
            "verification_contract": {
                "required_evidence_refs": [
                    {"step_id": "impl", "requirement_id": "E1"},
                    {"step_id": "impl", "requirement_id": "E2"}],
            },
        })))
    with pytest.raises(ConflictError, match="already advanced"):
        plan_service.publish_split_plan(conn, third["plan_id"])
    row_after = _slice_row(conn, wid, "C1", "impl")
    assert row_after["slice_evidence_contract_hash"] == hash_v2
    assert "v2" in _contract_of(row_after)["requirements"][0]["description"]
    assert "v3" not in row_after["slice_evidence_contract_json"]
    state = conn.execute(
        "SELECT state FROM cycle_split_plans WHERE plan_id=?",
        (third["plan_id"],)).fetchone()
    assert state["state"] == "rejected"


# ---- runtime Split Plan producer path ------------------------------------


def _workflow_with_body_contracts(conn, *, producer_contract=None,
                                  verify_contract=None,
                                  body_impl_extra: dict | None = None) -> str:
    impl = {
        "id": "impl", "title": "实现", "role": "dev",
        "depends_on": [], "entry": ["拿到切片"],
        "acceptance": ["实现完成", "验证通过"],
        "evidence_contract": (
            producer_contract if producer_contract is not None
            else _producer_contract()),
    }
    if body_impl_extra:
        impl.update(body_impl_extra)
    verify = {
        "id": "verify", "title": "独立验证", "role": "qa",
        "depends_on": ["impl"], "entry": ["实现完成"],
        "acceptance": ["验证通过"],
        "verification_contract": (
            verify_contract if verify_contract is not None
            else _verify_contract()),
    }
    definition = {
        "weight": "standard",
        "steps": [
            {"id": "P1", "title": "切片计划", "role": "lead",
             "kind": "plan_slices", "acceptance": ["切片计划完整"]},
            {
                "id": "deliver", "title": "交付循环", "depends_on": ["P1"],
                "entry": ["计划已发布"], "acceptance": ["本轮交付完成"],
                "loop": {"loop_key": "L1", "kind": "delivery",
                         "cycles": {"from_step": "P1"},
                         "body": [impl, verify]},
            },
        ],
    }
    wf = wf_service.create_workflow(conn, "T1", definition)
    return wf["id"]


def _runtime_cycles() -> list[dict]:
    return [{
        "key": "auth",
        "title": "切片 auth",
        "delivers": ["auth 审查结论"],
        "acceptance": ["auth 验收通过"],
        "entry": ["auth 基线快照可读"],
        "blocked_by": [],
        "materials": [{"kind": "note", "ref": "auth scope"}],
        "slice_order": ["impl", "verify"],
        "logical_steps": [
            {
                "logical_step_id": "impl",
                "scope_paths": ["src/auth/"],
                "deliverables": ["reports/auth.md"],
                "evidence_contract": {
                    "requirements": [
                        {
                            "id": "E1",
                            "kind": "file",
                            "description": (
                                "核心审查结论、复现依据与文件:行号；"
                                "auth 模块 FIND-1"),
                            "acceptance_refs": ["实现完成", "验证通过"],
                            "deliverables": [
                                "reports/base.md", "reports/auth.md"],
                        },
                        {
                            "id": "E2",
                            "kind": "file",
                            "description": "auth 模块 FIND-1 复现记录与文件:行号",
                            "acceptance_refs": ["实现完成"],
                            "deliverables": ["reports/auth-find-1.md"],
                        },
                    ],
                },
            },
            {
                "logical_step_id": "verify",
                "verification_contract": {
                    "required_evidence_refs": [
                        {"step_id": "impl", "requirement_id": "E1"},
                        {"step_id": "impl", "requirement_id": "E2"},
                    ],
                },
            },
        ],
    }]


def test_runtime_split_plan_materializes_cycle_contracts_without_touching_definition(
        conn):
    from tests.conftest import advance_workflow as _advance

    wid = _workflow_with_body_contracts(conn)
    wf = wf_service.get_workflow(conn, wid)
    before = conn.execute(
        "SELECT definition_json, definition_hash FROM workflows WHERE id=?",
        (wid,)).fetchone()
    assert _advance(conn, wf) == ["P1"]
    wf = wf_service.apply_slice_plan(
        conn, wid, "P1", "lead", {"cycles": _runtime_cycles()})
    assert next(s for s in wf["steps"] if s["step_id"] == "P1")["status"] == (
        "approved")

    row = conn.execute(
        "SELECT * FROM workflow_slices WHERE workflow_id=? AND cycle_key='auth' "
        "AND logical_step_id='impl' AND slice_kind='loop_slice'",
        (wid,)).fetchone()
    assert row is not None
    contract = json.loads(row["slice_evidence_contract_json"])
    assert [r["id"] for r in contract["requirements"]] == ["E1", "E2"]
    assert row["slice_evidence_contract_hash"] == _sha256(
        row["slice_evidence_contract_json"])
    assert json.loads(row["scope_paths_json"]) == ["src/auth/"]
    assert json.loads(row["deliverables_json"]) == ["reports/auth.md"]

    verify_row = conn.execute(
        "SELECT * FROM workflow_slices WHERE workflow_id=? AND cycle_key='auth' "
        "AND logical_step_id='verify' AND slice_kind='loop_slice'",
        (wid,)).fetchone()
    assert verify_row is not None
    vc = json.loads(verify_row["slice_evidence_contract_json"])[
        "verification_contract"]
    assert {ref["requirement_id"] for ref in vc["required_evidence_refs"]} == {
        "E1", "E2"}

    after = conn.execute(
        "SELECT definition_json, definition_hash FROM workflows WHERE id=?",
        (wid,)).fetchone()
    assert after["definition_json"] == before["definition_json"]
    assert after["definition_hash"] == before["definition_hash"]


def test_runtime_split_plan_rejects_weakened_cycle_contract(conn):
    from tests.conftest import advance_workflow as _advance

    wid = _workflow_with_body_contracts(conn)
    wf = wf_service.get_workflow(conn, wid)
    assert _advance(conn, wf) == ["P1"]
    cycles = _runtime_cycles()
    cycles[0]["logical_steps"][0]["evidence_contract"] = {
        "requirements": [{
            "id": "E2",
            "kind": "file",
            "description": "auth 模块 FIND-1 复现记录与文件:行号",
            "acceptance_refs": ["实现完成"],
            "deliverables": ["reports/auth-find-1.md"],
        }],
    }
    with pytest.raises(ConflictError) as exc:
        wf_service.apply_slice_plan(
            conn, wid, "P1", "lead", {"cycles": cycles})
    message = str(exc.value)
    assert "weakened_template_contract" in message
    assert "E1" in message
    assert "auth" in message
    assert "impl" in message
    # Nothing expanded on failure.
    assert conn.execute(
        "SELECT COUNT(*) FROM workflow_slices WHERE workflow_id=? "
        "AND slice_kind='loop_slice'", (wid,)).fetchone()[0] == 0


def test_split_plan_rejects_invalid_cycle_requirement_shape(conn):
    wid = _loop_workflow(conn)
    plan = _plan(_cycle("C1", impl={
        "evidence_contract": {
            "requirements": [{
                "id": "E1",
                "description": "相关证据",
            }],
        },
    }))
    message = _expect_rejected(conn, wid, plan)
    assert "placeholder_requirement_description" in message
    assert "C1" in message
    assert "impl" in message
    assert "E1" in message


def test_cycle_can_refine_deliverable_without_restating_requirement(conn):
    wid = _loop_workflow(conn)
    plan = _plan(_cycle("C1", impl={
        "evidence_contract": {
            "requirements": [{
                "id": "E1",
                "deliverables": ["reports/base.md", "reports/c1.md"],
            }],
        },
    }))
    submitted = plan_service.submit_split_plan(
        conn, wid, "deliver", "P1", plan)
    plan_service.publish_split_plan(conn, submitted["plan_id"])
    row = _slice_row(conn, wid, "C1", "impl")
    contract = _contract_of(row)
    assert len(contract["requirements"]) == 1
    req = contract["requirements"][0]
    assert req["id"] == "E1"
    assert req["kind"] == "file"
    assert req["description"] == "核心审查结论、复现依据与文件:行号"
    assert req["deliverables"] == ["reports/base.md", "reports/c1.md"]
    assert contract["lineage"]["refined_requirement_ids"] == ["E1"]


def _loop_template():
    return {
        "schema_version": 2,
        "meeple_slots": [
            {"meeple_key": "meeple_impl", "label": "实现者"},
            {"meeple_key": "meeple_verify", "label": "验证者"},
            {"meeple_key": "meeple_decide", "label": "决策者"},
        ],
        "meeple_role_binding": {
            "meeple_impl": "dev", "meeple_verify": "qa", "meeple_decide": "pm"},
        "steps": [
            {"step_id": "P1", "kind": "split_plan", "title": "切片计划",
             "meeple_slot": "meeple_impl", "depends_on": [],
             "entry": ["需求已确认"], "acceptance": ["切片清单完整"],
             "subagent_hint": False},
            {
                "step_id": "S2", "kind": "loop", "title": "交付循环",
                "split_plan_producer_step_id": "P1", "depends_on": ["P1"],
                "entry": ["切片已发布"], "acceptance": ["本轮交付完成"],
                "loop": {
                    "loop_key": "L1", "loop_kind": "delivery",
                    "body": [
                        {"logical_step_id": "L1_impl", "kind": "task",
                         "title": "实现", "meeple_slot": "meeple_impl",
                         "depends_on": [], "entry": ["拿到切片"],
                         "acceptance": ["实现完成", "验证通过"],
                         "subagent_hint": False,
                         "evidence_contract": _producer_contract()},
                        {"logical_step_id": "L1_verify", "kind": "task",
                         "title": "验证", "meeple_slot": "meeple_verify",
                         "depends_on": ["L1_impl"], "entry": ["实现完成"],
                         "acceptance": ["验证通过"], "subagent_hint": True,
                         "verification_contract": _verify_contract(
                             required_evidence_refs=[{
                                 "step_id": "L1_impl",
                                 "requirement_id": "E1"}])},
                    ],
                },
            },
        ],
    }


def test_template_v2_loop_body_contract_is_inherited_by_cycle_slice(conn):
    wf = wf_service.create_workflow(conn, "T1", _loop_template())
    plan = _plan({
        "cycle_key": "C1", "title": "C1",
        "delivers": ["d"], "acceptance": ["a"],
        "materials": [{"kind": "note", "ref": "n"}],
        "slice_order": ["L1_impl", "L1_verify"],
        "logical_steps": [
            {"logical_step_id": "L1_impl",
             "deliverables": ["reports/c1.md"]},
            {"logical_step_id": "L1_verify"},
        ],
    })
    submitted = plan_service.submit_split_plan(
        conn, wf["id"], "S2", "P1", plan)
    plan_service.publish_split_plan(conn, submitted["plan_id"])
    row = _slice_row(conn, wf["id"], "C1", "L1_impl")
    contract = _contract_of(row)
    assert [req["id"] for req in contract["requirements"]] == ["E1"]
    assert contract["lineage"]["template_logical_step_id"] == "L1_impl"
    assert contract["lineage"]["template_step_id"] == "S2"
    assert contract["loop_item_id"]
    assert row["slice_evidence_contract_hash"] == _sha256(
        row["slice_evidence_contract_json"])
    verify_row = _slice_row(conn, wf["id"], "C1", "L1_verify")
    assert _contract_of(verify_row)["verification_contract"][
        "required_evidence_refs"] == [
            {"step_id": "L1_impl", "requirement_id": "E1"}]


def test_split_plan_contract_failure_rate_is_recorded(conn):
    from anvil.services import remediation_read_model

    wid = _loop_workflow(conn)
    plan = _plan(_cycle(
        "C1",
        impl={"evidence_contract": None},
        verify={"verification_contract": None}))
    _expect_rejected(conn, wid, plan)

    metrics = remediation_read_model.fallback_metrics(conn, task_id="T1")
    planning = metrics["planning"]
    assert planning["split_plan_contract"]["total"] >= 1
    assert planning["split_plan_contract"]["contract_failed"] >= 1
    assert planning["split_plan_contract"]["contract_failure_rate"] == 1.0
    assert metrics["split_plan_contract_failure_rate"] == 1.0


def test_split_contracts_merge_once_per_step_and_preserve_projection_shape(conn):
    from unittest.mock import patch
    from anvil.services import evidence_contract as ec

    wid = _loop_workflow(conn)
    with patch.object(ec, "merge_cycle_contract_node",
                      wraps=ec.merge_cycle_contract_node) as merge:
        submitted = plan_service.submit_split_plan(
            conn, wid, "deliver", "P1", _plan(_cycle("C1"), _cycle("C2")))
        assert merge.call_count == 4
    for cycle in json.loads(submitted["plan_json"])["cycles"]:
        for node in cycle["logical_steps"]:
            projected = node["slice_evidence_contract"]
            assert "slice_id" not in projected
            assert "step_deliverables" not in projected
            assert ec.contract_hash(projected) == node["slice_evidence_contract_hash"]


def test_contract_projection_reads_once_and_rejects_late_digest_conflict(conn):
    from tests.conftest import advance_workflow

    wid = _workflow_with_body_contracts(conn)
    assert advance_workflow(conn, wf_service.get_workflow(conn, wid)) == ["P1"]
    cycles = _runtime_cycles()
    cycles.append({**cycles[0], "key": "pay"})
    wf_service.apply_slice_plan(conn, wid, "P1", "lead", {"cycles": cycles})
    lid, raw = conn.execute(
        "SELECT loop_item_id, plan_json FROM cycle_split_plans WHERE workflow_id=?",
        (wid,)).fetchone()
    plan = json.loads(raw)
    queries = []
    conn.set_trace_callback(queries.append)
    try:
        updates = plan_service._runtime_contract_projection_updates(conn, wid, lid, plan)
    finally:
        conn.set_trace_callback(None)
    assert not updates
    assert len([q for q in queries if "FROM workflow_slices" in q]) == 1
    plan["cycles"][-1]["logical_steps"][-1]["slice_evidence_contract"]["cycle_key"] = "other"
    before = conn.total_changes
    with pytest.raises(ConflictError, match="immutable.*pay.*verify"):
        plan_service._runtime_contract_projection_updates(conn, wid, lid, plan)
    assert conn.total_changes == before


def _legacy_bad_loop(conn):
    wid = _workflow_with_body_contracts(conn)
    definition = wf_service.get_workflow(conn, wid)["definition"]
    body = definition["steps"][1]["loop"]["body"]
    body[1]["verification_contract"]["acceptance_refs"] = ["1", "2"]
    conn.execute("UPDATE workflows SET definition_json=?, definition_hash=? WHERE id=?",
                 (json.dumps(definition), definition_hash(definition), wid))
    conn.commit()
    return wid


def _ref_repair():
    return {"repair_acceptance_refs": [
        {"loop_step_id": "deliver", "logical_step_id": "verify",
         "acceptance_refs": ["1"]}]}


def test_pre_split_repair_requires_approval_and_preserves_execution(conn):
    from anvil.services import board
    from tests.conftest import advance_workflow

    wid = _legacy_bad_loop(conn)
    before = wf_service.get_workflow(conn, wid)
    intent = _ref_repair()
    assert wf_service.preview_revision(conn, wid, intent)["safe"]
    with pytest.raises(ConflictError, match="human approval"):
        wf_service.apply_revision(conn, wid, intent)
    draft = board.create_revision_draft(conn, wid, intent, "修正越界引用", "lead")
    assert wf_service.get_workflow(conn, wid)["definition"] == before["definition"]
    board.approve(conn, [draft["id"]], by="human")
    after = wf_service.get_workflow(conn, wid)
    assert after["execution_no"] == before["execution_no"]
    assert after["definition_hash"] != before["definition_hash"]
    assert after["approved_revision_id"] != before["approved_revision_id"]
    revision = conn.execute(
        "SELECT * FROM workflow_revisions WHERE revision_id=?",
        (after["approved_revision_id"],)).fetchone()
    assert revision["definition_hash"] == after["definition_hash"]
    assert json.loads(revision["evidence_coverage_matrix_json"])["ok"]
    assert not wf_service.preview_revision(conn, wid, intent)["safe"]
    assert advance_workflow(conn, after) == ["P1"]
    wf_service.apply_slice_plan(conn, wid, "P1", "lead", {"cycles": _runtime_cycles()})
    assert _slice_row(conn, wid, "auth", "verify")


def test_pre_split_repair_is_narrow_and_rechecks_at_approval(conn):
    from anvil.services import board
    wid = _legacy_bad_loop(conn)
    intent = _ref_repair()
    for extra in ({"role": "other"}, {"acceptance_refs": ["9"]},
                  {"logical_step_id": "not-here"}):
        attempt = {"repair_acceptance_refs": [{**intent["repair_acceptance_refs"][0], **extra}]}
        assert not wf_service.preview_revision(conn, wid, attempt)["safe"]
    assert not wf_service.preview_revision(conn, wid, {**intent, "patch_steps": []})["safe"]
    draft = board.create_revision_draft(conn, wid, intent, "修正引用", "lead")
    conn.execute("UPDATE workflow_steps SET status='approved' WHERE workflow_id=? AND step_id='P1'", (wid,))
    conn.commit()
    with pytest.raises(ConflictError):
        board.approve(conn, [draft["id"]], by="human")
    assert board.get_draft(conn, draft["id"])["status"] == "pending"


def test_gated_plan_checks_local_bounds_before_human_review(conn):
    from tests.conftest import advance_workflow
    wid = _workflow_with_body_contracts(conn)
    conn.execute("UPDATE workflow_steps SET gate=1 WHERE workflow_id=? AND step_id='P1'", (wid,))
    conn.commit()
    assert advance_workflow(conn, wf_service.get_workflow(conn, wid)) == ["P1"]
    cycles = _runtime_cycles()
    cycles[0]["logical_steps"][0]["evidence_contract"]["requirements"][0]["acceptance_refs"].append("3")
    with pytest.raises(ConflictError, match="invalid_acceptance_ref"):
        wf_service.apply_slice_plan(conn, wid, "P1", "lead", {"cycles": cycles})
    row = conn.execute("SELECT status,plan_json FROM workflow_steps WHERE workflow_id=? AND step_id='P1'",
                       (wid,)).fetchone()
    assert row["status"] == "running" and not row["plan_json"]
    assert not plan_service.list_split_plans(conn, wid)


def test_mixed_refs_rejected_at_template_draft_even_if_brief_is_longer(conn):
    from anvil.services import board
    tree = _loop_template()
    producer, verify = tree["steps"][1]["loop"]["body"]
    producer["acceptance"].append("交付齐全")
    producer["evidence_contract"]["requirements"][0]["acceptance_refs"] = [
        "1", "2", "3", "复核完成"]
    verify["acceptance"] = ["验证通过", "复核完成"]
    verify["verification_contract"]["acceptance_refs"] = ["1", "2", "3", "验证通过"]
    brief = {"weight": "light", "acceptance": producer["acceptance"]}
    conn.execute("UPDATE tasks SET clarification_status='confirmed', intent_brief_json=?",
                 (json.dumps(brief),))
    with pytest.raises(ConflictError, match=r"invalid_verification_acceptance_ref.*S2.L1_verify"):
        board.validate_draft(conn, kind="workflow", source_task="T1",
                             created_by="agent:cindy", tree=tree)


def test_pre_split_producer_repair_keeps_template_and_execution_in_sync(conn):
    from anvil.services import board
    wf = wf_service.create_workflow(conn, "T1", _loop_template())
    definition = wf["definition"]
    for layer in [definition, definition["logical_definition"]]:
        req = layer["steps"][1]["loop"]["body"][0]["evidence_contract"]["requirements"][0]
        req["acceptance_refs"].append("3")
    conn.execute("UPDATE workflows SET definition_json=?, definition_hash=? WHERE id=?",
                 (json.dumps(definition), definition_hash(definition), wf["id"]))
    conn.commit()
    patch = {"loop_step_id": "S2", "logical_step_id": "L1_impl",
             "requirement_id": "E1", "acceptance_refs": ["2"]}
    intent = {"repair_acceptance_refs": [patch]}
    assert not wf_service.preview_revision(conn, wf["id"], intent)["safe"]
    patch["acceptance_refs"] = ["1", "2"]
    draft = board.create_revision_draft(conn, wf["id"], intent, "校正证据编号", "lead")
    board.approve(conn, [draft["id"]])
    current = wf_service.get_workflow(conn, wf["id"])["definition"]
    for layer in [current, current["logical_definition"]]:
        req = layer["steps"][1]["loop"]["body"][0]["evidence_contract"]["requirements"][0]
        assert req["acceptance_refs"] == ["1", "2"]


def test_rejects_unresolved_reference_in_additional_cycle_outputs(conn):
    wid = _loop_workflow(conn)
    cycle = _cycle("C1", impl={"evidence_contract": _producer_contract(
        requirement={"deliverables": ["reports/base.md", "book/{edition}.md"]})})
    assert "unresolved_deliverable_ref" in _expect_rejected(conn, wid, _plan(cycle))


@pytest.mark.parametrize("token", ["other.impl", "deliver.C2.impl", "wrong:C1:impl"])
def test_handoff_rejects_foreign_qualifier_even_if_local_suffix_matches(conn, token):
    wid = _loop_workflow(conn)
    cycle = _cycle("C1", verify={"verification_contract": _verify_contract(
        required_evidence_refs=[{"step_id": token, "requirement_id": "E1"}])})
    assert "verify_unknown_evidence_source" in _expect_rejected(conn, wid, _plan(cycle))


@pytest.mark.parametrize("token", ["deliver.impl", "C1:impl", "deliver.C1.impl"])
def test_current_qualified_handoff_remains_valid(conn, token):
    from anvil.services.evidence_contract import runtime_slice_contract

    wid = _loop_workflow(conn)
    cycle = _cycle("C1", verify={"verification_contract": _verify_contract(
        required_evidence_refs=[{"step_id": token, "requirement_id": "E1"}])})
    # Both cycles have an "impl" producer. The receiver must see its own.
    plan = _plan(_cycle("intro"), cycle)
    submitted = plan_service.submit_split_plan(conn, wid, "deliver", "P1", plan)
    plan_service.publish_split_plan(conn, submitted["plan_id"])
    receiver = _slice_row(conn, wid, "C1", "verify")
    sender = _slice_row(conn, wid, "C1", "impl")
    contract = runtime_slice_contract(conn, wid, receiver["slice_id"])
    [expected] = contract["expected_evidence"]
    assert expected["slice_id"] == sender["slice_id"]
    assert expected["deliverables"] == ["reports/base.md"]


def test_agreement_on_nonexistent_acceptance_does_not_create_a_requirement(conn):
    wid = _loop_workflow(conn)
    extra = "未声明的出版要求"
    cycle = _cycle("C1", impl={"evidence_contract": _producer_contract(
        requirement={"acceptance_refs": ["实现完成", "验证通过", extra]})},
        verify={"verification_contract": _verify_contract(
            acceptance_refs=["验证通过", extra])})
    assert "invalid_acceptance_ref" in _expect_rejected(conn, wid, _plan(cycle))
