"""v1.89 planner checks under production contract enforcement."""
import json

import pytest

from anvil.services import board, template_v2
from anvil.util import ConflictError
from tests.test_evidence_contract_planning import (
    _producer_contract, _template_slots, _verify_contract, conn,
)


def _tree(conn, refs, criterion="登录可用", *, producer=None, verifier=None, goal="登录"):
    brief = dict(goal=goal, true_intent="登录", acceptance=[criterion],
                 plan_shape="auto", weight="light")
    conn.execute("UPDATE tasks SET clarification_status='confirmed', "
                 "intent_brief_json=? WHERE id='T1'", (json.dumps(brief),))
    slots, mapping = _template_slots()
    tree = dict(schema_version=2, meeple_slots=slots,
                meeple_role_binding=mapping, steps=[
        dict(step_id="S1", kind="flat", title="实现登录", meeple_slot="meeple_impl",
             verifier_meeple="meeple_verify", acceptance=["登录可用"], entry=["已确认"],
             depends_on=[], subagent_hint=False, evidence_contract=producer or _producer_contract()),
        dict(step_id="S2", kind="flat", title="独立验证", meeple_slot="meeple_verify",
             acceptance=["验证通过"], entry=["已交付"], depends_on=["S1"],
             brief_refs=refs, verifier_meeple="meeple_decide", subagent_hint=False,
             verification_contract=verifier or _verify_contract()),
    ])
    return tree


def _draft(conn, refs, *args, **kwargs):
    tree = _tree(conn, refs, *args, **kwargs)
    return board.validate_draft(conn, kind="workflow", source_task="T1",
                                created_by="agent:cindy", tree=tree)


def test_valid_reference_cannot_hide_stale_text(conn):
    with pytest.raises(ConflictError, match="brief_refs.*旧验收"):
        _draft(conn, [1, "旧验收"])
    assert _draft(conn, [" 登录可用 "])["ok"]
    assert not conn.execute("SELECT 1 FROM board_drafts").fetchone()


def test_unlinked_brief_is_rejected_before_writing_a_draft(conn):
    with pytest.raises(ConflictError, match="brief_evidence_unlinked.*支持断线重连"):
        _draft(conn, [1], "支持断线重连")
    assert not conn.execute("SELECT 1 FROM board_drafts").fetchone()
    assert _draft(conn, [1])["ok"]


def test_one_requirement_does_not_mark_unchecked_criteria_as_verified(conn):
    producer = _producer_contract(requirement={"acceptance_refs": ["登录可用", "支持断线重连"]})
    with pytest.raises(ConflictError, match="brief_evidence_unlinked"):
        _draft(conn, [1], "支持断线重连", producer=producer)
    out = _draft(conn, [1], "支持断线重连", producer=producer,
                 verifier=_verify_contract(acceptance_refs=["支持断线重连"]))
    rows = out["evidence_coverage_matrix"]["rows"]
    assert {r["acceptance"]: r["verify_slices"] for r in rows} == {
        "登录可用": [], "支持断线重连": ["S2"]}


def test_audit_log_feature_is_not_a_read_only_review(conn):
    producer = _producer_contract(candidate_policy={
        "source": "git", "allowed_kinds": ["git"], "preferred_kind": "git"})
    for goal in ["开发审计日志", "Implement audit logs"]:
        assert _draft(conn, [1], goal=goal, producer=producer)["ok"]
    for goal in ["只读审计日志", "审计日志", "Read-only audit logs", "审计新增的审计日志"]:
        with pytest.raises(ConflictError, match="read_only_audit"):
            _draft(conn, [1], goal=goal, producer=producer)


def test_author_is_not_authentication():
    from anvil.services.weights import infer
    assert infer({"title": "增加 author 字段"}, {})[0] == "light"
    for title in ["oauth2", "auth", "authentication", "authorization", "auth_token"]:
        assert infer({"title": title}, {})[0] == "strict"


@pytest.mark.parametrize("authority", [None, "ai", "human", "joint"])
def test_high_risk_policy_is_consistent_in_planning_dispatch_and_review(authority):
    from anvil.services import definition_contract, dispatch_plan, reviews
    step = dict(kind="decision", risk_level="high", reversible=True)
    if authority:
        step["decision_authority"] = authority
    errors = definition_contract.validate_metadata(step, kind="decision")
    if authority in ("ai", None):
        assert "ai_high_decision" in {item["code"] for item in errors}
    else:
        assert not errors
    expected = "joint" if authority == "joint" else "human"
    assert dispatch_plan._step_to_unit(step, 0)["decision_authority"] == expected
    assert reviews.authority_of(step) == expected


def test_loop_diagnostic_distinguishes_transitive_and_plan_only_dependencies():
    steps = [
        dict(step_id="P", kind="split_plan"),
        dict(step_id="L", kind="loop", split_plan_producer_step_id="P", depends_on=["P"]),
        dict(step_id="B", kind="loop", split_plan_producer_step_id="P", depends_on=["P"]),
        dict(step_id="M", depends_on=["L"]),
        dict(step_id="F", depends_on=["P", "M"]),
    ]
    warnings = template_v2.loop_dependency_warnings(steps)
    assert len(warnings) == 1 and "F" in warnings[0] and "B" in warnings[0]
    assert steps[-1]["depends_on"] == ["P", "M"]
    steps[-1]["depends_on"].append("B")
    assert not template_v2.loop_dependency_warnings(steps)


def test_cli_shows_warning_without_changing_json(monkeypatch, tmp_path, capsys):
    from anvil_cli import board_cmds

    path = tmp_path / "draft.json"
    path.write_text("{}")
    response = {"ok": True, "planning_warnings": ["检查汇总依赖"]}
    monkeypatch.setattr(board_cmds, "_call", lambda *_: response)
    board_cmds.board_validate("T1", str(path), "workflow", False)
    message = capsys.readouterr().out
    assert "检查汇总依赖" in message and "现在可以执行" not in message
    board_cmds.board_validate("T1", str(path), "workflow", True)
    assert json.loads(capsys.readouterr().out) == response


def test_historical_expansion_keeps_valid_refs_and_does_not_rewrite_contract(conn):
    from anvil.services.workflow_definition.validate import expand_brief_refs

    tree = {"steps": [{"id": "A", "brief_refs": [1, "过期"]}]}
    expanded = expand_brief_refs(conn, None, tree, brief={"acceptance": ["已确认"]})
    assert expanded["steps"][0]["acceptance"] == ["已确认"]
    assert expanded["steps"][0]["brief_refs"] == [1, "过期"]


def test_step_level_loop_is_not_flat_even_with_few_top_level_steps():
    from anvil.services.weights import infer

    loop = {"body": [{"role": "pm", "decision_authority": "human"}]}
    tree = {"steps": [{"id": "P"}, {"id": "L", "loop": loop}]}
    assert infer({}, tree)[0] == "standard"
    assert infer({"tags": ["security"]}, tree)[0] == "strict"
    assert infer({}, {"steps": [{"id": "F"}]})[0] == "light"


def test_unlinked_pending_draft_cannot_be_edited_or_approved(conn):
    from copy import deepcopy

    tree = _tree(conn, [1])
    draft = board.create_draft(conn, goal="登录", tree=tree, kind="workflow",
                               source_task="T1", created_by="agent:cindy")
    changed = deepcopy(draft["tree"])
    producer, verifier = changed["steps"]
    producer["acceptance"].append("生成截图")
    producer["evidence_contract"]["requirements"][0]["acceptance_refs"] = ["生成截图"]
    verifier["verification_contract"]["acceptance_refs"] = ["生成截图"]
    with pytest.raises(ConflictError, match="brief_evidence_unlinked"):
        board.update_draft(conn, draft["id"], changed)
    assert board.get_draft(conn, draft["id"])["tree"] == draft["tree"]
    # Simulate an older pending draft that predates the stricter check.
    conn.execute("UPDATE board_drafts SET tree_json=? WHERE id=?",
                 (json.dumps(changed), draft["id"]))
    conn.commit()
    with pytest.raises(ConflictError, match="brief_evidence_unlinked"):
        board.approve(conn, [draft["id"]])
    assert board.get_draft(conn, draft["id"])["status"] == "pending"
    assert not conn.execute("SELECT 1 FROM workflows").fetchone()


def test_specific_deferral_and_human_acknowledgement_are_distinct(conn):
    tree = _tree(conn, [], "支持断线重连")
    args = dict(kind="workflow", source_task="T1", tree=tree)
    tree["deferred"] = [{"ref": 1, "reason": "等待下个版本的离线存储协议获批"}]
    assert board.validate_draft(conn, **args, created_by="agent:cindy")["ok"]
    tree.pop("deferred")
    tree["brief_coverage_acknowledged"] = True
    with pytest.raises(ConflictError, match="human-only"):
        board.validate_draft(conn, **args, created_by="agent:cindy")
    assert board.validate_draft(conn, **args, created_by="human")["ok"]


def test_implicit_ai_cannot_enter_a_new_high_risk_workflow(conn):
    tree = _tree(conn, [1])
    tree["steps"].append(dict(
        step_id="S3", title="交付决策", kind="decision", meeple_slot="meeple_decide",
        depends_on=["S2"], on_reject=["S1"], acceptance=["决策有记录"],
        risk_level="high", evidence_required=True, subagent_hint=False))
    with pytest.raises(ConflictError, match="high"):
        board.validate_draft(conn, kind="workflow", source_task="T1",
                             tree=tree, created_by="agent:cindy")


def test_template_risk_controls_survive_compilation_and_approval(conn):
    tree = _tree(conn, [1])
    brief = {"goal": "登录", "true_intent": "登录", "weight": "strict",
             "acceptance": ["登录可用"], "constraints": ["保留会话"],
             "risks": ["超时"], "risk_review_version": 1}
    conn.execute("UPDATE tasks SET intent_brief_json=? WHERE id='T1'", (json.dumps(brief),))
    conn.commit()
    with pytest.raises(ConflictError, match="risk_controls"):
        board.create_draft(conn, goal="g", tree=tree, source_task="T1",
                           kind="workflow", created_by="human")
    tree["steps"][0]["risk_controls"] = [
        {"risk_ref": 1, "trigger": "达到时限", "action": "保存进度并暂停", "residual": "延期"}]
    draft = board.create_draft(conn, goal="g", tree=tree, source_task="T1",
                               kind="workflow", created_by="human")
    board.approve(conn, [draft["id"]])
    row = conn.execute("SELECT instructions FROM workflow_steps WHERE step_id='S1'").fetchone()
    assert row["instructions"].count("[R1] 超时") == 1


def _summary_template():
    slots, mapping = _template_slots()
    def step(name, *deps, kind="flat"):
        return dict(step_id=name, kind=kind, meeple_slot="meeple_impl",
                    title=name, depends_on=list(deps), subagent_hint=False)
    def loop(name):
        return dict(step_id=name, kind="loop", title=name, depends_on=["P"],
                    split_plan_producer_step_id="P",
                    loop=dict(loop_key=name, loop_kind="delivery", body=[
                        dict(logical_step_id="make", kind="task", meeple_slot="meeple_impl",
                             title="make", subagent_hint=False),
                        dict(logical_step_id="verify", kind="task", meeple_slot="meeple_verify",
                             title="verify", depends_on=["make"], subagent_hint=False)]))
    return dict(schema_version=2, meeple_slots=slots, meeple_role_binding=mapping,
                steps=[step("P", kind="split_plan"), loop("A"), loop("B"),
                       step("afterA", "A"), step("summary", "P", "afterA")])


def test_declared_summary_must_wait_for_all_required_loops_without_rewriting_graph():
    tree = _summary_template()
    summary = tree["steps"][-1]
    # A plan-only reader is legal without an explicit delivery contract.
    assert not [i for i in template_v2.validate_template_v2(tree) if i["severity"] == "error"]
    summary["aggregate_loop_ids"] = ["A", "B"]
    with pytest.raises(ConflictError, match="summary.*B"):
        template_v2.compile_template_v2(tree, tree["meeple_role_binding"])
    assert summary["depends_on"] == ["P", "afterA"]
    summary["depends_on"].append("B")
    out = template_v2.compile_template_v2(tree, tree["meeple_role_binding"])
    assert out["steps"][-1]["depends_on"] == ["P", "afterA", "B"]


@pytest.mark.parametrize("ids", [[], None, ["A", "A"], ["P"], ["unknown"], "A", [{}]])
def test_declared_summary_rejects_unknown_or_ambiguous_loops(ids):
    tree = _summary_template()
    tree["steps"][-1]["aggregate_loop_ids"] = ids
    assert "invalid_aggregate_loops" in {
        issue["code"] for issue in template_v2.validate_template_v2(tree)}


def test_sparse_brief_positions_never_point_to_the_next_criterion():
    from anvil.services.workflow_definition.validate import expand_brief_refs
    brief = {"acceptance": ["登录", {}, {"criterion": "重连"}]}
    def resolve(position):
        tree = {"steps": [{"id": "check", "brief_refs": [position]}]}
        return expand_brief_refs(None, None, tree, brief=brief, strict_text=True)
    with pytest.raises(ConflictError, match="brief_refs"):
        resolve(2)
    assert resolve(3)["steps"][0]["acceptance"] == ["重连"]
    assert resolve("０３")["steps"][0]["acceptance"] == ["重连"]
    assert resolve("۰۱")["steps"][0]["acceptance"] == ["登录"]
    for invalid in ("²", "9" * 5000):
        with pytest.raises(ConflictError, match="brief_refs"):
            resolve(invalid)
