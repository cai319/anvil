"""Offline Template v2 planning replays. No tools or model calls."""
import json

import pytest

from anvil.services import board
from anvil.util import ConflictError
from tests.test_evidence_contract_planning import (
    _producer_contract, _template_slots, _verify_contract, conn,
)


@pytest.mark.parametrize("goal,criterion,artifact,method,weight", [
    ("开发审计日志", "导出保留操作者和时间", "export.csv", "独立核对导出字段", "standard"),
    ("游戏存档", "载入后保留关卡进度", "save.json", "读取存档并比对关卡", "standard"),
    ("特性测试设计", "每条需求都有用例和预期", "cases.csv", "逐项比对需求编号", "light"),
    ("特性测试执行", "列明版本和每条用例结果", "results.xml", "按用例汇总结果", "standard"),
    ("安全测试记录复核", "记录包含授权范围和结论", "review.md", "核对批准范围", "strict"),
    ("只读审计范围复核", "清单区分已查与未查模块", "scope.csv", "按模块核查范围", "strict"),
    ("白盒 fuzz 报告归档", "报告标注构建版本和日期", "archive.md", "比对归档索引", "strict"),
    ("可靠性复盘", "故障时间线可追溯到记录", "timeline.csv", "按时间核对事件", "standard"),
], ids=["software", "game", "design", "execution", "security-report",
        "scope-review", "report-archive", "reliability"])
@pytest.mark.parametrize("case", ["accepted", "unlinked", "unauthorized"])
def test_planning_replay(conn, goal, criterion, artifact, method, weight, case):
    brief = dict(goal=goal, true_intent=goal, acceptance=[criterion],
                 plan_shape="auto", weight=weight)
    conn.execute("UPDATE tasks SET clarification_status='confirmed', "
                 "intent_brief_json=? WHERE id='T1'", (json.dumps(brief),))
    slots, mapping = _template_slots()
    checked = "已记录交付版本" if case == "unlinked" else criterion
    requirement = dict(acceptance_refs=[checked], deliverables=[artifact],
                       description=f"保留 {artifact} 的版本和逐条核对结果")
    policy = (dict(source="git", allowed_kinds=["git"], preferred_kind="git")
              if artifact == "export.csv" else {})
    steps = [
        dict(step_id="S1", kind="flat", title=goal, meeple_slot="meeple_impl",
             verifier_meeple="meeple_verify", acceptance=[checked], entry=["范围已确认"],
             depends_on=[], subagent_hint=False, evidence_contract=_producer_contract(
                 requirement=requirement, candidate_policy=policy)),
        dict(step_id="S2", kind="flat", title="独立验证", meeple_slot="meeple_verify",
             verifier_meeple="meeple_decide", acceptance=["核对结果有记录"], brief_refs=[1],
             entry=["已交付"], depends_on=["S1"], subagent_hint=False,
             verification_contract=_verify_contract(acceptance_refs=[checked], method=method)),
        dict(step_id="S3", kind="decision", title="批准交付", meeple_slot="meeple_decide",
             acceptance=["批准记录可查"], depends_on=["S2"], on_reject=["S1"],
             decision_authority="ai" if case == "unauthorized" else "human",
             risk_level="high", evidence_required=True, subagent_hint=False),
    ]
    tree = dict(schema_version=2, meeple_slots=slots, meeple_role_binding=mapping, steps=steps)
    args = dict(kind="workflow", tree=tree, source_task="T1", created_by="agent:cindy")
    if case == "accepted":
        result = board.validate_draft(conn, **args)
        row, = result["evidence_coverage_matrix"]["rows"]
        assert row["acceptance"] == criterion
        assert row["verify_slices"] == ["S2"]
        assert row["verification_methods"] == [method]
        assert row["deliverables"] == [artifact]
        assert board.create_draft(conn, goal=goal, **args)["status"] == "pending"
    else:
        reason = "brief_evidence_unlinked" if case == "unlinked" else "high"
        with pytest.raises(ConflictError, match=reason):
            board.validate_draft(conn, **args)
        with pytest.raises(ConflictError, match=reason):
            board.create_draft(conn, goal=goal, **args)
        assert not conn.execute("SELECT 1 FROM board_drafts").fetchone()
