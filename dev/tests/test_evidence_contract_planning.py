"""#501: planning-time Slice Evidence Contract, draft validation and coverage matrix."""
from __future__ import annotations

import json

import pytest

from anvil.db import connect
from anvil.services import board
from anvil.services import evidence_contract as ec
from anvil.services import roles
from anvil.services import workflow as wf_service
from anvil.services.weights import definition_hash
from anvil.util import ConflictError

from tests.conftest import seed_task_row as _task


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "evidence-contract.db"))
    _task(c)
    for slug in ("dev", "qa", "lead", "pm"):
        roles.create(c, slug=slug, display_name=slug, definition={})
    return c


def _draft(conn, tree, *, created_by: str = "human", tid: str = "T1",
           kind: str = "workflow"):
    return board.create_draft(
        conn, goal="g", tree=tree, created_by=created_by,
        source_task=tid, kind=kind)


def _flat_tree(*, producer_contract=None, verify_contract=None,
               verify_role: str = "qa", verify_extra: dict | None = None,
               producer_extra: dict | None = None) -> dict:
    producer = {
        "id": "S1", "title": "实现登录", "role": "dev",
        "depends_on": [], "acceptance": ["登录可用"],
        "verifier_role": verify_role,
    }
    if producer_contract is not None:
        producer["evidence_contract"] = producer_contract
    if producer_extra:
        producer.update(producer_extra)
    verify = {
        "id": "S2", "title": "独立验证", "role": verify_role,
        "depends_on": ["S1"], "acceptance": ["验证通过"],
    }
    if verify_contract is not None:
        verify["verification_contract"] = verify_contract
    if verify_extra:
        verify.update(verify_extra)
    return {"weight": "standard", "steps": [producer, verify]}


def _producer_contract(**overrides) -> dict:
    req = {
        "id": "E1",
        "kind": "file",
        "description": "登录测试输出、复现命令与文件:行号",
        "acceptance_refs": ["登录可用"],
        "deliverables": ["reports/login-test.log"],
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
            {"step_id": "S1", "requirement_id": "E1"}],
        "acceptance_refs": ["登录可用"],
        "method": "独立复现并打开交付件核对文件:行号",
    }
    contract.update(overrides)
    return contract


# ---- legal drafts ---------------------------------------------------------


def test_valid_flat_contract_draft_is_accepted(conn):
    tree = _flat_tree(
        producer_contract=_producer_contract(),
        verify_contract=_verify_contract())
    draft = _draft(conn, tree)
    assert draft["status"] == "pending"
    assert draft["evidence_coverage_matrix"]["ok"] is True
    row = draft["evidence_coverage_matrix"]["rows"][0]
    assert row["acceptance"] == "登录可用"
    assert row["producer_slice"] == "S1"
    assert row["requirement_id"] == "E1"
    assert row["requirement_kind"] == "file"
    assert row["requirement_description"].startswith("登录测试输出")
    assert row["deliverables"] == ["reports/login-test.log"]
    assert row["candidate_source"]["source"] == "deliverables"
    assert row["verify_slices"] == ["S2"]
    assert row["verification_methods"] == ["独立复现并打开交付件核对文件:行号"]
    assert draft["evidence_coverage_matrix"]["blocking"] == []


def test_validate_draft_returns_evidence_matrix(conn):
    tree = _flat_tree(
        producer_contract=_producer_contract(),
        verify_contract=_verify_contract())
    result = board.validate_draft(
        conn, kind="workflow", tree=tree, created_by="agent:cindy",
        source_task="T1")
    assert result["ok"] is True
    matrix = result["evidence_coverage_matrix"]
    assert matrix["ok"] is True
    assert matrix["rows"][0]["requirement_id"] == "E1"


# ---- illegal drafts: hard failure before human approval -------------------


def test_verify_upstream_missing_evidence_requirement_fails(conn):
    tree = _flat_tree(
        producer_contract=None,
        verify_contract=_verify_contract())
    with pytest.raises(ConflictError) as exc:
        _draft(conn, tree)
    message = str(exc.value)
    assert "verify_upstream_missing_evidence_requirement" in message
    assert "S1" in message
    assert "evidence_contract.requirements" in message


def test_verify_acceptance_not_covered_by_evidence_fails(conn):
    contract = _producer_contract(requirement={
        "acceptance_refs": ["其他验收"]})
    # Add the other acceptance so the ref itself is valid but does not cover
    # what verify checks.
    tree = _flat_tree(
        producer_contract=contract,
        verify_contract=_verify_contract(acceptance_refs=["验证通过"]),
        producer_extra={"acceptance": ["登录可用", "其他验收"]})
    with pytest.raises(ConflictError) as exc:
        _draft(conn, tree)
    message = str(exc.value)
    assert "verify_acceptance_uncovered" in message
    assert "验证通过" in message


def test_consumed_slice_without_candidate_source_fails(conn):
    contract = _producer_contract()
    contract.pop("candidate_policy")
    tree = _flat_tree(
        producer_contract=contract,
        verify_contract=_verify_contract())
    with pytest.raises(ConflictError) as exc:
        _draft(conn, tree)
    message = str(exc.value)
    assert "verify_consumer_missing_candidate_source" in message
    assert "S1" in message
    assert "candidate_policy" in message


def test_requirement_placeholder_description_fails(conn):
    tree = _flat_tree(
        producer_contract=_producer_contract(requirement={
            "description": "相关证据"}),
        verify_contract=_verify_contract())
    with pytest.raises(ConflictError) as exc:
        _draft(conn, tree)
    message = str(exc.value)
    assert "placeholder_requirement_description" in message
    assert "E1" in message


def test_empty_requirements_fails(conn):
    contract = _producer_contract()
    contract["requirements"] = []
    tree = _flat_tree(
        producer_contract=contract,
        verify_contract=_verify_contract())
    with pytest.raises(ConflictError) as exc:
        _draft(conn, tree)
    assert "empty_evidence_requirements" in str(exc.value)


def test_verifier_not_independent_same_as_producer_role_fails(conn):
    tree = _flat_tree(
        producer_contract=_producer_contract(),
        verify_contract=_verify_contract(),
        verify_role="dev")
    # S1 verifier_role must also not equal executor; drop that for this case.
    tree["steps"][0].pop("verifier_role")
    tree["weight"] = "light"
    with pytest.raises(ConflictError) as exc:
        _draft(conn, tree)
    message = str(exc.value)
    assert "verifier_not_independent" in message
    assert "dev" in message


def test_verifier_role_equal_to_executor_fails(conn):
    contract = _verify_contract(verifier_role="qa")
    tree = _flat_tree(
        producer_contract=_producer_contract(),
        verify_contract=contract)
    with pytest.raises(ConflictError) as exc:
        _draft(conn, tree)
    assert "verifier_not_independent" in str(exc.value)


def test_contract_bypass_field_is_rejected(conn):
    tree = _flat_tree(
        producer_contract=_producer_contract(),
        verify_contract=_verify_contract(
            auto_approve=True))
    with pytest.raises(ConflictError) as exc:
        _draft(conn, tree)
    assert "contract_bypass_field" in str(exc.value)


def test_read_only_audit_without_deliverables_fails(conn):
    conn.execute(
        "UPDATE tasks SET title='只读安全审计', tags_json=? WHERE id='T1'",
        (json.dumps(["audit"]),))
    conn.commit()
    contract = _producer_contract(
        requirement={
            "description": "列出审计发现的文件:行号与复现结论",
            "deliverables": []},
        candidate_policy={
            "allowed_kinds": ["manifest"], "preferred_kind": "manifest",
            "source": "findings_report"})
    tree = _flat_tree(
        producer_contract=contract,
        verify_contract=_verify_contract())
    with pytest.raises(ConflictError) as exc:
        _draft(conn, tree)
    message = str(exc.value)
    assert ("verify_consumer_missing_candidate_source" in message
            or "read_only_audit_missing" in message)
    assert "deliverable" in message.lower() or "manifest" in message.lower()


def test_read_only_audit_with_report_deliverables_is_accepted(conn):
    conn.execute(
        "UPDATE tasks SET title='只读安全审计', tags_json=? WHERE id='T1'",
        (json.dumps(["audit"]),))
    conn.commit()
    contract = _producer_contract(
        requirement={
            "description": "列出审计发现的文件:行号与复现结论",
            "deliverables": ["reports/audit.md"]},
        candidate_policy={
            "allowed_kinds": ["artifact", "manifest"],
            "preferred_kind": "manifest",
            "source": "findings_report"})
    tree = _flat_tree(
        producer_contract=contract,
        verify_contract=_verify_contract())
    draft = _draft(conn, tree)
    assert draft["status"] == "pending"
    row = draft["evidence_coverage_matrix"]["rows"][0]
    assert row["candidate_source"]["source"] == "findings_report"
    assert row["deliverables"] == ["reports/audit.md"]


# ---- Template v2 flat / static slices / loop logical steps ----------------


def _template_slots() -> tuple[list[dict], dict[str, str]]:
    slots = [
        {"meeple_key": "meeple_impl", "label": "实现者"},
        {"meeple_key": "meeple_verify", "label": "验证者"},
        {"meeple_key": "meeple_decide", "label": "决策者"},
    ]
    mapping = {
        "meeple_impl": "dev",
        "meeple_verify": "qa",
        "meeple_decide": "pm",
    }
    return slots, mapping


def test_template_v2_flat_contract_compiles_into_definition(conn):
    from anvil.services import template_workflow

    slots, mapping = _template_slots()
    tree = {
        "schema_version": 2,
        "meeple_slots": slots,
        "meeple_role_binding": mapping,
        "steps": [
            {
                "step_id": "S1", "kind": "flat", "title": "实现登录",
                "meeple_slot": "meeple_impl",
                "verifier_meeple": "meeple_verify",
                "depends_on": [], "acceptance": ["登录可用"],
                "evidence_contract": _producer_contract(
                    requirement={"acceptance_refs": ["登录可用"]}),
            },
            {
                "step_id": "S2", "kind": "flat", "title": "独立验证",
                "meeple_slot": "meeple_verify",
                "depends_on": ["S1"], "acceptance": ["验证通过"],
                "verification_contract": _verify_contract(),
            },
        ],
    }
    draft = _draft(conn, tree)
    assert draft["status"] == "pending"
    assert draft["template_mode"] is True
    assert draft["evidence_coverage_matrix"]["rows"][0]["verify_slices"] == ["S2"]

    compiled = template_workflow.compile_workflow_draft(
        conn, tree, source_task="T1", created_by="human")
    by_id = {step["id"]: step for step in compiled["steps"]}
    assert by_id["S1"]["evidence_contract"]["requirements"][0]["id"] == "E1"
    assert by_id["S1"]["evidence_contract"]["candidate_policy"]["source"] == (
        "deliverables")
    assert by_id["S2"]["verification_contract"]["required_evidence_refs"] == [
        {"step_id": "S1", "requirement_id": "E1"}]
    assert by_id["S2"]["verification_contract"]["method"].startswith("独立复现")


def test_template_v2_loop_body_contract_is_validated_and_compiled(conn):
    from anvil.services import template_workflow

    slots, mapping = _template_slots()
    tree = {
        "schema_version": 2,
        "meeple_slots": slots,
        "meeple_role_binding": mapping,
        "steps": [
            {
                "step_id": "P1", "kind": "split_plan", "title": "切片计划",
                "meeple_slot": "meeple_impl", "depends_on": [],
                "entry": ["需求已确认"], "acceptance": ["切片清单完整"],
                "subagent_hint": False,
            },
            {
                "step_id": "S2", "kind": "loop", "title": "交付循环",
                "split_plan_producer_step_id": "P1", "depends_on": ["P1"],
                "entry": ["切片已发布"], "acceptance": ["本轮交付完成"],
                "loop": {
                    "loop_key": "L1", "loop_kind": "delivery",
                    "body": [
                        {
                            "logical_step_id": "L1_impl", "kind": "task",
                            "title": "实现", "meeple_slot": "meeple_impl",
                            "depends_on": [], "entry": ["拿到切片"],
                            "acceptance": ["实现完成", "验证通过"],
                            "subagent_hint": False,
                            "evidence_contract": _producer_contract(
                                requirement={
                                    "acceptance_refs": ["实现完成", "验证通过"],
                                    "deliverables": ["reports/slice.md"]}),
                        },
                        {
                            "logical_step_id": "L1_verify", "kind": "task",
                            "title": "验证", "meeple_slot": "meeple_verify",
                            "depends_on": ["L1_impl"], "entry": ["实现完成"],
                            "acceptance": ["验证通过"],
                            "subagent_hint": False,
                            "verification_contract": _verify_contract(
                                required_evidence_refs=[{
                                    "step_id": "L1_impl",
                                    "requirement_id": "E1"}],
                                acceptance_refs=["验证通过"]),
                        },
                    ],
                },
            },
        ],
    }
    verifier = tree["steps"][1]["loop"]["body"][1]
    contract = verifier.pop("verification_contract")
    with pytest.raises(ConflictError) as exc:
        board.validate_draft(conn, kind="workflow", source_task="T1",
                             created_by="agent:lead", tree=tree)
    assert '"step_id": "L1_impl"' in str(exc.value)
    verifier["verification_contract"] = contract
    checked = board.validate_draft(conn, kind="workflow", source_task="T1",
                                   created_by="agent:lead", tree=tree)
    assert checked["evidence_coverage_matrix"]["ok"]
    draft = _draft(conn, tree)
    assert draft["status"] == "pending"
    matrix = draft["evidence_coverage_matrix"]
    assert matrix["ok"] is True
    rows = {row["acceptance"]: row for row in matrix["rows"]}
    assert rows["实现完成"]["producer_slice"] == "S2.L1_impl"
    assert not rows["实现完成"]["covered_by_verify"]
    assert rows["验证通过"]["verify_slices"] == ["S2.L1_verify"]

    compiled = template_workflow.compile_workflow_draft(
        conn, tree, source_task="T1", created_by="human")
    loop = next(s for s in compiled["steps"] if s["id"] == "S2")
    body = {item["id"]: item for item in loop["loop"]["body"]}
    assert body["L1_impl"]["evidence_contract"]["requirements"][0]["id"] == "E1"
    assert body["L1_verify"]["verification_contract"][
        "required_evidence_refs"][0]["requirement_id"] == "E1"


def test_template_loop_missing_upstream_evidence_contract_fails(conn):
    slots, mapping = _template_slots()
    tree = {
        "schema_version": 2,
        "meeple_slots": slots,
        "meeple_role_binding": mapping,
        "steps": [
            {
                "step_id": "P1", "kind": "split_plan", "title": "切片计划",
                "meeple_slot": "meeple_impl", "depends_on": [],
                "entry": ["需求已确认"], "acceptance": ["切片清单完整"],
                "subagent_hint": False,
            },
            {
                "step_id": "S2", "kind": "loop", "title": "交付循环",
                "split_plan_producer_step_id": "P1", "depends_on": ["P1"],
                "entry": ["切片已发布"], "acceptance": ["本轮交付完成"],
                "loop": {
                    "loop_key": "L1", "loop_kind": "delivery",
                    "body": [
                        {
                            "logical_step_id": "L1_impl", "kind": "task",
                            "title": "实现", "meeple_slot": "meeple_impl",
                            "depends_on": [], "entry": ["拿到切片"],
                            "acceptance": ["实现完成"],
                            "subagent_hint": False,
                        },
                        {
                            "logical_step_id": "L1_verify", "kind": "task",
                            "title": "验证", "meeple_slot": "meeple_verify",
                            "depends_on": ["L1_impl"], "entry": ["实现完成"],
                            "acceptance": ["验证通过"],
                            "subagent_hint": False,
                            "verification_contract": _verify_contract(
                                required_evidence_refs=[{
                                    "step_id": "L1_impl",
                                    "requirement_id": "E1"}]),
                        },
                    ],
                },
            },
        ],
    }
    with pytest.raises(ConflictError) as exc:
        _draft(conn, tree)
    message = str(exc.value)
    assert "verify_upstream_missing_evidence_requirement" in message
    assert "L1_impl" in message


def test_static_slice_contracts_expand_and_validate(conn):
    tree = {
        "schema_version": 2,
        "slices": [
            {
                "id": "A", "title": "登录切片",
                "execute_role": "dev", "verify_role": "qa",
                "decision_role": "pm",
                "acceptance": ["登录可用"],
                "evidence_contract": _producer_contract(
                    requirement={"acceptance_refs": ["登录可用"]}),
                "verification_contract": _verify_contract(
                    required_evidence_refs=[{
                        "step_id": "A", "requirement_id": "E1"}],
                    acceptance_refs=["登录可用"]),
            },
        ],
    }
    draft = _draft(conn, tree)
    assert draft["status"] == "pending"
    steps = {step["id"]: step for step in draft["tree"]["steps"]}
    assert steps["A.execute"]["evidence_contract"]["requirements"][0]["id"] == "E1"
    assert steps["A.verify"]["verification_contract"][
        "required_evidence_refs"][0]["step_id"] == "A"
    matrix = draft["evidence_coverage_matrix"]
    assert matrix["ok"] is True
    row = next(r for r in matrix["rows"] if r["requirement_id"] == "E1")
    assert row["producer_slice"] == "A.execute"
    assert row["verify_slices"] == ["A.verify"]


def test_template_shape_validation_reports_contract_issues():
    from anvil.services import template_v2

    slots, mapping = _template_slots()
    tree = {
        "schema_version": 2,
        "meeple_slots": slots,
        "meeple_role_binding": mapping,
        "steps": [
            {
                "step_id": "S1", "kind": "flat", "title": "实现",
                "meeple_slot": "meeple_impl",
                "depends_on": [], "acceptance": ["登录可用"],
                "evidence_contract": _producer_contract(requirement={
                    "description": "相关证据", "id": ""}),
            },
            {
                "step_id": "S2", "kind": "flat", "title": "验证",
                "meeple_slot": "meeple_verify",
                "depends_on": ["S1"], "acceptance": ["验证通过"],
                "verification_contract": _verify_contract(
                    verifier_role="qa"),
            },
        ],
    }
    issues = template_v2.validate_template_v2(tree)
    codes = {issue["code"] for issue in issues if issue["severity"] == "error"}
    assert "placeholder_requirement_description" in codes
    assert "missing_requirement_id" in codes
    assert "forbidden_v2_field" in codes


# ---- definition hash / approval snapshot / legacy compatibility -----------


def test_contract_enters_definition_hash_and_approval_snapshot(conn):
    tree = _flat_tree(
        producer_contract=_producer_contract(),
        verify_contract=_verify_contract())
    tree["weight"] = "light"
    draft = _draft(conn, tree)
    result = board.approve(conn, [draft["id"]], by="human")
    assert draft["id"] in result["landed"]
    wf_row = conn.execute(
        "SELECT id, definition_json, definition_hash FROM workflows "
        "WHERE task_id='T1' ORDER BY created_at DESC LIMIT 1").fetchone()
    assert wf_row is not None
    definition = json.loads(wf_row["definition_json"])
    steps = {step["id"]: step for step in definition["steps"]}
    assert steps["S1"]["evidence_contract"]["requirements"][0]["id"] == "E1"
    assert steps["S2"]["verification_contract"]["required_evidence_refs"][0][
        "requirement_id"] == "E1"
    assert wf_row["definition_hash"] == definition_hash(definition)

    rev = conn.execute(
        "SELECT definition_json, definition_hash FROM workflow_revisions "
        "WHERE workflow_id=? ORDER BY revision_no DESC LIMIT 1",
        (wf_row["id"],)).fetchone()
    assert rev is not None
    assert rev["definition_hash"] == wf_row["definition_hash"]
    rev_definition = json.loads(rev["definition_json"])
    assert "evidence_contract" in json.dumps(
        rev_definition, ensure_ascii=False)

    changed = json.loads(json.dumps(definition))
    changed_steps = {step["id"]: step for step in changed["steps"]}
    changed_steps["S1"]["evidence_contract"]["requirements"][0][
        "description"] = "列出新的复现依据与文件:行号"
    assert definition_hash(changed) != wf_row["definition_hash"]


def test_contract_immutable_after_approval_and_legacy_readable(conn):
    tree = _flat_tree(
        producer_contract=_producer_contract(),
        verify_contract=_verify_contract())
    tree["weight"] = "light"
    draft = _draft(conn, tree)
    board.approve(conn, [draft["id"]], by="human")
    wf_row = conn.execute(
        "SELECT id, definition_json, definition_hash FROM workflows "
        "WHERE task_id='T1' ORDER BY created_at DESC LIMIT 1").fetchone()
    approved_definition = json.loads(wf_row["definition_json"])
    # Editing the approved draft row/pending tree cannot rewrite the approved
    # workflow snapshot; the stored definition remains byte-stable.
    assert conn.execute(
        "SELECT status FROM board_drafts WHERE id=?", (draft["id"],)
    ).fetchone()["status"] == "approved"
    again = wf_service.get_workflow(conn, wf_row["id"])
    assert definition_hash(again["definition"]) == wf_row["definition_hash"]
    assert definition_hash(approved_definition) == wf_row["definition_hash"]

    # Historical definitions without contract fields stay readable and valid.
    legacy = {"steps": [
        {"id": "S1", "title": "实现", "role": "dev", "depends_on": [],
         "acceptance": ["完成"]},
        {"id": "S2", "title": "验证", "role": "qa", "depends_on": ["S1"],
         "acceptance": ["通过"]},
    ]}
    assert ec.tree_has_contract_fields(legacy) is False
    analysis = ec.analyze_tree(
        legacy, task={"title": "普通任务"}, enforce_contracts=False)
    assert analysis["issues"] == []
    assert analysis["matrix"]["rows"] == []
    # Historical read path is explicit; default planning validation rejects a
    # contract-less new workflow definition instead.
    analysis = ec.analyze_tree(legacy, task={"title": "普通任务"})
    assert any(i["code"] == "missing_verification_contract"
               for i in analysis["issues"])


# ---- plan review Evidence Coverage Matrix ---------------------------------


def test_build_plan_review_includes_evidence_matrix_and_blocking(conn):
    from anvil.services.workflow_definition.slice_plan import build_plan_review

    wf = wf_service.create_workflow(conn, "T1", {
        "weight": "light",
        "steps": [
            {
                "id": "S1", "title": "实现登录", "role": "dev",
                "depends_on": [], "acceptance": ["登录可用"],
                "evidence_contract": _producer_contract(
                    requirement={"acceptance_refs": ["登录可用"]}),
            },
            {
                "id": "S2", "title": "独立验证", "role": "qa",
                "depends_on": ["S1"], "acceptance": ["验证通过"],
                "verification_contract": _verify_contract(),
            },
        ],
    })
    review = build_plan_review(conn, wf, {"slices": [
        {"id": "slice-1", "title": "登录", "acceptance": ["登录可用"]}]})
    matrix = review["evidence_coverage_matrix"]
    assert matrix["ok"] is True
    assert matrix["rows"][0]["requirement_id"] == "E1"
    assert matrix["rows"][0]["verify_slices"] == ["S2"]
    assert review["blocking"] == []

    # Synthetic invalid definition surfaces blocking entries in plan review.
    bad_wf = {**wf, "definition": {"steps": [
        {
            "id": "S1", "title": "实现登录", "role": "dev",
            "depends_on": [], "acceptance": ["登录可用"],
            "evidence_contract": _producer_contract(
                requirement={"description": "相关证据"}),
        },
        {
            "id": "S2", "title": "独立验证", "role": "qa",
            "depends_on": ["S1"], "acceptance": ["验证通过"],
            "verification_contract": _verify_contract(),
        },
    ]}}
    bad_review = build_plan_review(conn, bad_wf, {"slices": [
        {"id": "slice-1", "title": "登录", "acceptance": ["登录可用"]}]})
    assert bad_review["evidence_coverage_matrix"]["ok"] is False
    assert any("placeholder_requirement_description" in item
               for item in bad_review["blocking"])


def test_planning_prompt_requires_contracts_before_flat_or_loop():
    from anvil.prompts import prompt_text

    text = prompt_text("stages/planning")
    assert "先写验证方案与证据契约，再选格式" in text
    assert "evidence_contract" in text
    assert "verification_contract" in text
    assert "candidate_policy" in text
    assert "不要依赖 planner 手工写 `evidence_required=true`" in text
    assert text.index("evidence_contract") < text.index("先判断任务规模再选格式")


def test_template_draft_approval_snapshot_contains_contract(conn):
    slots, mapping = _template_slots()
    tree = {
        "schema_version": 2,
        "meeple_slots": slots,
        "meeple_role_binding": mapping,
        "steps": [
            {
                "step_id": "S1", "kind": "flat", "title": "实现登录",
                "meeple_slot": "meeple_impl",
                "verifier_meeple": "meeple_verify",
                "depends_on": [], "acceptance": ["登录可用"],
                "evidence_contract": _producer_contract(
                    requirement={"acceptance_refs": ["登录可用"]}),
            },
            {
                "step_id": "S2", "kind": "flat", "title": "独立验证",
                "meeple_slot": "meeple_verify",
                "depends_on": ["S1"], "acceptance": ["验证通过"],
                "verification_contract": _verify_contract(),
            },
        ],
    }
    draft = _draft(conn, tree)
    result = board.approve(conn, [draft["id"]], by="human")
    assert draft["id"] in result["landed"]
    wf_row = conn.execute(
        "SELECT id, definition_json, definition_hash FROM workflows "
        "WHERE task_id='T1' ORDER BY created_at DESC LIMIT 1").fetchone()
    definition = json.loads(wf_row["definition_json"])
    steps = {step["id"]: step for step in definition["steps"]}
    assert steps["S1"]["evidence_contract"]["requirements"][0]["id"] == "E1"
    assert steps["S2"]["verification_contract"]["required_evidence_refs"][0][
        "step_id"] == "S1"
    assert wf_row["definition_hash"] == definition_hash(definition)
    rev = conn.execute(
        "SELECT definition_json, definition_hash FROM workflow_revisions "
        "WHERE workflow_id=? ORDER BY revision_no DESC LIMIT 1",
        (wf_row["id"],)).fetchone()
    assert rev["definition_hash"] == wf_row["definition_hash"]
    assert "evidence_contract" in rev["definition_json"]


def test_evidence_requirements_alias_is_canonicalized(conn):
    tree = _flat_tree(
        verify_contract=_verify_contract())
    contract = _producer_contract()
    tree["steps"][0]["evidence_requirements"] = contract["requirements"]
    tree["steps"][0]["candidate_policy"] = contract["candidate_policy"]
    draft = _draft(conn, tree)
    assert draft["status"] == "pending"
    producer = next(
        step for step in draft["tree"]["steps"] if step["id"] == "S1")
    assert producer["evidence_contract"]["requirements"][0]["id"] == "E1"
    assert "evidence_requirements" not in producer
    assert "candidate_policy" not in producer


# ---- default enforcement (not opt-in) -------------------------------------


def test_contractless_new_workflow_draft_is_rejected(conn):
    tree = _flat_tree()  # deliberately omits all contract fields
    with pytest.raises(ConflictError) as exc:
        _draft(conn, tree)
    message = str(exc.value)
    assert "missing_verification_contract" in message
    assert "verification_contract" in message


def test_contractless_new_workflow_creation_is_rejected(conn):
    contractless = {"weight": "light", "steps": [
        {"id": "S1", "title": "实现登录", "role": "dev", "depends_on": [],
         "acceptance": ["登录可用"]},
        {"id": "S2", "title": "独立验证", "role": "qa", "depends_on": ["S1"],
         "acceptance": ["验证通过"]},
    ]}
    with pytest.raises(ConflictError) as exc:
        wf_service.create_workflow(conn, "T1", contractless)
    assert "missing_verification_contract" in str(exc.value)


def test_verify_contract_without_upstream_evidence_requirement_rejected_by_default(conn):
    tree = _flat_tree(
        producer_contract=None,
        verify_contract=_verify_contract())
    with pytest.raises(ConflictError) as exc:
        _draft(conn, tree)
    assert "verify_upstream_missing_evidence_requirement" in str(exc.value)


def test_historical_draft_read_matrix_remains_compatible(conn):
    """Explicit legacy mode keeps historical definition reads non-blocking."""
    legacy = {"steps": [
        {"id": "S1", "title": "实现", "role": "dev", "depends_on": [],
         "acceptance": ["完成"]},
        {"id": "S2", "title": "验证", "role": "qa", "depends_on": ["S1"],
         "acceptance": ["通过"]},
    ]}
    matrix = ec.build_coverage_matrix(legacy, enforce_contracts=False)
    assert matrix["ok"] is True
    assert matrix["blocking"] == []


def test_contractless_pending_draft_rejected_at_approval(conn):
    from anvil.util import jdumps, new_id, now_iso

    tree = _flat_tree()  # contract-less new workflow draft
    did = new_id()
    stamp = now_iso()
    conn.execute(
        "INSERT INTO board_drafts (id, workspace_id, goal, tree_json, status, "
        "created_by, created_at, source_task, kind) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (did, None, "g", jdumps(tree), "pending", "human", stamp, "T1",
         "workflow"))
    conn.commit()
    with pytest.raises(ConflictError) as exc:
        board.approve(conn, [did], by="human")
    assert "evidence contract validation failed" in str(exc.value)
    assert board.get_draft(conn, did)["status"] == "pending"
    assert wf_service.get_for_task(conn, "T1") is None


def test_historical_explicit_legacy_create_path_stays_compatible(conn):
    legacy = {"weight": "light", "steps": [
        {"id": "S1", "title": "实现", "role": "dev", "depends_on": [],
         "acceptance": ["完成"]},
        {"id": "S2", "title": "验证", "role": "qa", "depends_on": ["S1"],
         "acceptance": ["通过"]},
    ]}
    wf = wf_service.create_workflow(
        conn, "T1", legacy, enforce_evidence_contracts=False)
    assert wf["id"]
    matrix = ec.matrix_for_definition(
        conn, "T1", wf["definition"], enforce_contracts=False)
    assert matrix["ok"] is True


def test_contract_bearing_draft_rejects_contractless_non_verify_step(conn):
    tree = _flat_tree(
        producer_contract=_producer_contract(),
        verify_contract=_verify_contract())
    tree["steps"].append({
        "id": "S3", "title": "文档", "role": "dev",
        "depends_on": ["S1"], "acceptance": ["登录可用"],
    })
    with pytest.raises(ConflictError) as exc:
        _draft(conn, tree)
    message = str(exc.value)
    assert "missing_evidence_contract" in message
    assert "S3" in message


def test_approval_snapshot_persists_evidence_coverage_matrix(conn, monkeypatch):
    from anvil.services import workflow_contract

    tree = _flat_tree(
        producer_contract=_producer_contract(),
        verify_contract=_verify_contract())
    tree["weight"] = "light"
    draft = _draft(conn, tree)
    result = board.approve(conn, [draft["id"]], by="human")
    assert draft["id"] in result["landed"]

    wf_row = conn.execute(
        "SELECT id FROM workflows WHERE task_id='T1' "
        "ORDER BY created_at DESC LIMIT 1").fetchone()
    rev = conn.execute(
        "SELECT evidence_coverage_matrix_json FROM workflow_revisions "
        "WHERE workflow_id=? ORDER BY revision_no DESC LIMIT 1",
        (wf_row["id"],)).fetchone()
    persisted = json.loads(rev["evidence_coverage_matrix_json"])
    assert persisted["ok"] is True
    assert persisted["rows"][0]["requirement_id"] == "E1"

    contract = workflow_contract.contract_read_model(conn, wf_row["id"])
    assert contract["evidence_coverage_matrix"]["rows"] == persisted["rows"]

    # The approved draft read uses the persisted snapshot instead of a
    # best-effort recomputation that could silently vanish.
    def _boom(*_args, **_kwargs):
        raise AssertionError("approved draft must not recompute matrix")

    monkeypatch.setattr(board, "_matrix_for_tree", _boom)
    read_back = board.get_draft(conn, draft["id"])
    assert read_back["evidence_coverage_matrix"]["rows"] == persisted["rows"]


def test_planning_contract_validation_failure_rate_is_recorded(conn):
    from anvil.services import remediation_read_model

    with pytest.raises(ConflictError):
        _draft(conn, _flat_tree())  # contract-less draft fails
    _draft(conn, _flat_tree(
        producer_contract=_producer_contract(),
        verify_contract=_verify_contract()))

    metrics = remediation_read_model.fallback_metrics(conn, task_id="T1")
    planning = metrics["planning"]
    assert planning["contract_validation"]["total"] == 2
    assert planning["contract_validation"]["failed"] == 1
    assert planning["contract_validation"]["failure_rate"] == 0.5
    assert planning["contract_validation"]["by_source"]
    assert metrics["contract_validation_failure_rate"] == 0.5


def test_workflow_create_contract_failure_metric_is_persisted(conn):
    from anvil.services import remediation_read_model

    contractless = {"weight": "light", "steps": [
        {"id": "S1", "title": "实现登录", "role": "dev", "depends_on": [],
         "acceptance": ["登录可用"]},
        {"id": "S2", "title": "独立验证", "role": "qa", "depends_on": ["S1"],
         "acceptance": ["验证通过"]},
    ]}
    with pytest.raises(ConflictError):
        wf_service.create_workflow(conn, "T1", contractless)

    metrics = remediation_read_model.fallback_metrics(conn, task_id="T1")
    planning = metrics["planning"]
    assert planning["contract_validation"]["failed"] >= 1
    assert planning["contract_validation"]["failure_rate"] > 0
    assert any(
        entry["failed"] >= 1
        for entry in planning["contract_validation"]["by_source"].values())


def test_board_gate_uses_single_analysis_and_rechecks_on_creation(conn, monkeypatch):
    tree = _flat_tree(producer_contract=_producer_contract(),
                      verify_contract=_verify_contract())
    tree["weight"] = "light"
    draft = _draft(conn, tree)
    analyses = []
    analyze = ec.analyze_tree
    create = wf_service.create_workflow

    def spy(*args, **kwargs):
        result = analyze(*args, **kwargs)
        analyses.append(result)
        return result

    def create_after_approval(*args, **kwargs):
        assert len(analyses) == 1
        assert kwargs["evidence_coverage_matrix"] == analyses[0]["matrix"]
        result = create(*args, **kwargs)
        assert len(analyses) > 1
        return result

    monkeypatch.setattr(ec, "analyze_tree", spy)
    monkeypatch.setattr(wf_service, "create_workflow", create_after_approval)
    assert draft["id"] in board.approve(conn, [draft["id"]], by="human")["landed"]
    assert analyses


def test_missing_verification_reports_real_dependencies_and_requirement_ids(conn):
    tree = _flat_tree(producer_contract=_producer_contract(requirement={"id": "proof7"}))
    with pytest.raises(ConflictError) as exc:
        _draft(conn, tree)
    message = str(exc.value)
    assert '"step_id": "S1"' in message and '"requirement_id": "proof7"' in message
    assert not conn.execute("SELECT 1 FROM board_drafts").fetchone()
    tree["steps"][1]["verification_contract"] = _verify_contract(
        required_evidence_refs=[{"step_id": "S1", "requirement_id": "proof7"}])
    assert _draft(conn, tree)["status"] == "pending"


@pytest.mark.parametrize("ref", ["2", 2])
def test_numeric_refs_are_local_at_draft_and_approval(conn, monkeypatch, ref):
    from anvil.services import evidence_contract
    from anvil.util import jdumps, new_id, now_iso
    monkeypatch.setattr(evidence_contract, "_confirmed_brief",
                        lambda *_: {"acceptance": ["登录可用", "验证通过"]})
    tree = _flat_tree(
        producer_contract=_producer_contract(requirement={"acceptance_refs": ["登录可用", ref]}),
        verify_contract=_verify_contract(acceptance_refs=[ref]))
    with pytest.raises(ConflictError, match="invalid_requirement_acceptance_ref"):
        _draft(conn, tree)
    tree["steps"][0]["evidence_contract"]["requirements"][0]["acceptance_refs"] = ["验证通过"]
    did = new_id()
    conn.execute(
        "INSERT INTO board_drafts (id,goal,tree_json,status,created_by,created_at,source_task,kind) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (did, "g", jdumps(tree), "pending", "human", now_iso(), "T1", "workflow"))
    conn.commit()
    with pytest.raises(ConflictError, match="invalid_verification_acceptance_ref"):
        board.approve(conn, [did], by="human")
    assert board.get_draft(conn, did)["status"] == "pending"


@pytest.mark.parametrize("ref", [
    "docs/{edition}/cover.md", "docs/{{ volume }}.pdf",
    {"path": "docs/${locale}.md"}, {"ref": "docs/<chapter>.md"},
])
def test_unresolved_output_blocks_draft_even_with_other_valid_outputs(conn, ref):
    tree = _flat_tree(
        producer_contract=_producer_contract(requirement={
            "deliverables": ["docs/book.md", ref]}),
        verify_contract=_verify_contract())
    with pytest.raises(ConflictError) as error:
        _draft(conn, tree)
    assert "unresolved_deliverable_ref" in str(error.value)
    assert "S1" in str(error.value) and "deliverables[1]" in str(error.value)
    assert wf_service.get_for_task(conn, "T1") is None


def test_reapproval_rechecks_stored_draft_before_terminating_current_execution(conn):
    from anvil.util import jdumps

    valid = _flat_tree(producer_contract=_producer_contract(),
                       verify_contract=_verify_contract())
    draft = _draft(conn, valid)
    current = wf_service.create_workflow(conn, "T1", valid, enforce_evidence_contracts=True)
    # Simulate an old pending draft that predates the path checks.
    valid["steps"][0]["deliverables"] = [
        {"category": "tests", "ref": "docs/{{edition}}.md"}]
    conn.execute("UPDATE board_drafts SET tree_json=? WHERE id=?",
                 (jdumps(valid), draft["id"]))
    conn.commit()
    with pytest.raises(ConflictError, match="unresolved_deliverable_ref"):
        board.approve(conn, [draft["id"]], by="human", restart_running=True)
    assert board.get_draft(conn, draft["id"])["status"] == "pending"
    assert wf_service.get_for_task(conn, "T1")["id"] == current["id"]
    assert wf_service.get_workflow(conn, current["id"])["status"] == "running"


@pytest.mark.parametrize("extra,code", [
    ({"source": "S3"}, "conflicting_evidence_ref"),
    ({"requirement": "E2"}, "conflicting_evidence_ref"),
    ({"deliverables": ["book/index.md"]}, "unsupported_evidence_ref_field"),
])
def test_handoff_cannot_silently_drop_a_constraint(conn, extra, code):
    ref = {"step_id": "S1", "requirement_id": "E1", **extra}
    tree = _flat_tree(producer_contract=_producer_contract(),
                      verify_contract=_verify_contract(required_evidence_refs=[ref]))
    with pytest.raises(ConflictError, match=code) as exc:
        _draft(conn, tree)
    assert "S2.verification_contract.required_evidence_refs[0]" in str(exc.value)


def test_equivalent_handoff_aliases_and_literal_punctuation_remain_valid(conn):
    tree = _flat_tree(
        producer_contract=_producer_contract(requirement={
            "deliverables": ["book/author--index.md"],
            "description": "说明 {chapter} 的语法"}),
        verify_contract=_verify_contract(required_evidence_refs=[{
            "step_id": "S1", "from": " S1 ", "requirement_id": "E1", "id": "E1"}]))
    assert _draft(conn, tree)["status"] == "pending"


def test_competing_requirement_lists_rejected_before_normalization(conn):
    tree = _flat_tree(producer_contract=_producer_contract(),
                      verify_contract=_verify_contract(),
                      producer_extra={"evidence_requirements": [{"id": "E2"}]})
    with pytest.raises(ConflictError, match="conflicting_contract_alias"):
        _draft(conn, tree)


def test_conflicting_file_references_must_not_select_the_first_path(conn):
    tree = _flat_tree(
        producer_contract=_producer_contract(requirement={
            "deliverables": [{"ref": "book/a.md", "path": "book/b.md"}]}),
        verify_contract=_verify_contract())
    with pytest.raises(ConflictError, match="conflicting_deliverable_ref"):
        _draft(conn, tree)


def test_static_slice_must_not_discard_conflicting_aliases(conn):
    tree = {"schema_version": 2, "slices": [{
        "id": "A", "title": "撰写", "execute_role": "dev", "verify_role": "qa",
        "decision_role": "pm", "acceptance": ["目录完整"],
        "evidence_contract": _producer_contract(requirement={"acceptance_refs": ["目录完整"]}),
        "evidence_requirements": [{"id": "E2"}],
        "verification_contract": _verify_contract(
            required_evidence_refs=[{"step_id": "A", "requirement_id": "E1"}],
            acceptance_refs=["目录完整"]),
    }]}
    with pytest.raises(ConflictError, match="conflicting_contract_alias"):
        _draft(conn, tree)
