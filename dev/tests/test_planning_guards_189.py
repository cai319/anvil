"""v1.89 planner checks under production contract enforcement."""
import json

import pytest

from anvil.services import board, template_v2
from anvil.util import ConflictError
from tests.test_evidence_contract_planning import (
    _producer_contract, _template_slots, _verify_contract, conn,
)


def _draft(conn, refs, criterion="登录可用"):
    brief = dict(goal="登录", true_intent="登录", acceptance=[criterion],
                 plan_shape="auto", weight="light")
    conn.execute("UPDATE tasks SET clarification_status='confirmed', "
                 "intent_brief_json=? WHERE id='T1'", (json.dumps(brief),))
    slots, mapping = _template_slots()
    tree = dict(schema_version=2, meeple_slots=slots,
                meeple_role_binding=mapping, steps=[
        dict(step_id="S1", kind="flat", title="实现登录", meeple_slot="meeple_impl",
             verifier_meeple="meeple_verify", acceptance=["登录可用"], entry=["已确认"],
             depends_on=[], subagent_hint=False, evidence_contract=_producer_contract()),
        dict(step_id="S2", kind="flat", title="独立验证", meeple_slot="meeple_verify",
             acceptance=["验证通过"], entry=["已交付"], depends_on=["S1"],
             brief_refs=refs, verifier_meeple="meeple_decide", subagent_hint=False,
             verification_contract=_verify_contract()),
    ])
    return board.validate_draft(conn, kind="workflow", source_task="T1",
                                created_by="agent:cindy", tree=tree)


def test_valid_reference_cannot_hide_stale_text(conn):
    with pytest.raises(ConflictError, match="brief_refs.*旧验收"):
        _draft(conn, [1, "旧验收"])
    assert _draft(conn, [" 登录可用 "])["ok"]
    assert not conn.execute("SELECT 1 FROM board_drafts").fetchone()


def test_unlinked_brief_is_visible_even_when_requirements_pass(conn):
    out = _draft(conn, [1], "支持断线重连")
    assert out["evidence_coverage_matrix"]["ok"]
    assert any("支持断线重连" in w for w in out["planning_warnings"])
    assert not _draft(conn, [1]).get("planning_warnings")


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
