"""#463: end-to-end clarification invariants through BriefSession.

Covers the invariant acceptance list from ticket #463 / spec #458 through the
public ``BriefSession`` interface and the mention write seam. These tests never
assert prompt compliance or model behaviour: state, gate, action hint, question
lifecycle and coverage come only from server-owned data.
"""
from __future__ import annotations

import json

import pytest

from anvil.db import connect
from anvil.services import (
    brief_session, clarification_ledger, roles, tasks)
from anvil.services.brief_session import BriefSession
from anvil.util import ConflictError, now_iso


def _task(conn, tid: str = "T1", **fields) -> dict:
    now = now_iso()
    planner = fields.pop("planner", "cindy")
    workflow_weight = fields.pop("workflow_weight", None)
    columns = ["id", "title", "type", "status", "created_at", "updated_at",
               "tags_json", "planner"]
    values = [tid, fields.pop("title", "任务"), "feature", "todo", now, now,
              json.dumps([]), planner]
    if workflow_weight is not None:
        columns.append("workflow_weight")
        values.append(workflow_weight)
    marks = ",".join("?" for _ in columns)
    conn.execute(
        f"INSERT INTO tasks ({','.join(columns)}) VALUES ({marks})", values)
    conn.commit()
    return tasks.get(conn, tid)


def _brief(**overrides) -> dict:
    brief = {
        "goal": "实现登录",
        "true_intent": "让用户能安全登录",
        "non_goals": ["不做注册"],
        "constraints": ["沿用现有会话表"],
        "acceptance": ["登录成功返回 token"],
        "assumptions": ["已有用户表"],
        "weight": "standard",
        "weight_rationale": "中等风险",
        "plan_shape": "auto",
        "plan_shape_rationale": "按 scope 判断",
        "risks": ["会话固定"],
    }
    brief.update(overrides)
    return brief


def _question(qid: str, text: str, *, dimension: str = "constraints",
              blocking: bool = False, **overrides) -> dict:
    question = {
        "id": qid,
        "text": text,
        "dimension": dimension,
        "blocking": blocking,
        "options": [{"key": "A", "text": "甲"}, {"key": "B", "text": "乙"}],
        "recommend": "A",
    }
    question.update(overrides)
    return question


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "clarify-invariants.db"))
    roles.ensure_onboarding(c)
    try:
        yield c
    finally:
        c.close()


def test_all_accepted_enables_confirm_without_unaccepted_reason(conn):
    _task(conn)
    session = BriefSession(conn, "T1")
    session.start(actor="human")
    session.save_draft(_brief(), actor="cindy")
    session.propose_questions([
        _question("q1", "旧浏览器不覆盖", dimension="constraints"),
        _question("q2", "是否保留导出", dimension="risks"),
    ], actor="cindy")
    before = session.state()
    assert before["status"] == "in_progress"
    assert before["gate"]["can_confirm"] is True
    assert [r["code"] for r in before["gate"]["reasons"]] == [
        "unaccepted_questions"]
    assert before["gate"]["reasons"][0]["question_ids"] == ["q1", "q2"]

    accepted = session.accept_open_questions(
        question_ids=["q1", "q2"], actor="human")
    assert accepted["gate"]["can_confirm"] is True
    assert accepted["gate"]["reasons"] == []
    assert [q["status"] for q in accepted["questions"]["accepted"]] == [
        "accepted", "accepted"]
    assert all(
        q["decided_by"] == "human" and q["decided_at"]
        for q in accepted["questions"]["accepted"])
    assert accepted["action_hint"] == {"kind": "confirm", "question_ids": []}
    assert accepted["questions"]["open"] == []

    confirmed = session.confirm(actor="human")
    assert confirmed["status"] == "confirmed"


def test_confirmed_acceptance_survives_refresh_stale_reentry_and_in_progress(
        tmp_path):
    path = tmp_path / "clarify-invariants-reentry.db"
    conn = connect(str(path))
    roles.ensure_onboarding(conn)
    try:
        _task(conn)
        session = BriefSession(conn, "T1")
        session.start(actor="human")
        session.save_draft(_brief(), actor="cindy")
        session.propose_questions([
            _question("q1", "旧浏览器不覆盖", dimension="constraints"),
        ], actor="cindy")
        confirmed = session.confirm(accept_open=True, actor="human")
        assert confirmed["status"] == "confirmed"
        assert confirmed["questions"]["accepted"][0]["decided_by"] == "human"

        # Material change marks the confirmed brief stale; re-entering
        # clarification must not re-arm already accepted questions.
        tasks.update(conn, "T1", description="任务定义变更")
        assert session.state()["status"] == "stale"
        reentered = session.start(actor="human", reason="重新澄清")
        assert reentered["status"] == "in_progress"
    finally:
        conn.close()

    # Refresh/re-open the DB: decisions are persisted.
    fresh = connect(str(path))
    try:
        state = BriefSession(fresh, "T1").state()
        assert state["status"] == "in_progress"
        assert [q["id"] for q in state["questions"]["accepted"]] == ["q1"]
        assert state["questions"]["accepted"][0]["decided_by"] == "human"
        assert state["questions"]["accepted"][0]["decided_at"]
        assert state["questions"]["open"] == []
        assert state["gate"]["can_confirm"] is True
        assert state["gate"]["reasons"] == []

        # Even if the status is explicitly stepped back to in_progress, the
        # persisted human acceptance stays terminal and the gate stays open.
        fresh.execute(
            "UPDATE tasks SET clarification_status='in_progress' WHERE id='T1'")
        fresh.commit()
        again = BriefSession(fresh, "T1").state()
        assert again["gate"]["can_confirm"] is True
        assert again["questions"]["open"] == []
        assert [q["status"] for q in again["questions"]["accepted"]] == [
            "accepted"]
    finally:
        fresh.close()


def test_model_written_accepted_prefix_is_not_human_acceptance(conn):
    _task(conn)
    session = BriefSession(conn, "T1")
    session.start(actor="human")
    session.save_draft(
        _brief(open_questions=["[已接受] 旧浏览器不覆盖", "无前缀 legacy 项"]),
        actor="cindy")
    state = session.state()
    assert [q["text"] for q in state["questions"]["open"]] == [
        "旧浏览器不覆盖", "无前缀 legacy 项"]
    assert state["questions"]["accepted"] == []
    assert all(
        q["decided_by"] is None and q["decided_at"] is None
        for q in state["questions"]["open"])
    assert state["gate"]["can_confirm"] is True
    assert [r["code"] for r in state["gate"]["reasons"]] == [
        "unaccepted_questions"]

    # Later brief text edits cannot fabricate acceptance either.
    edited = session.save_draft(
        _brief(open_questions=["[已接受] 编辑写入的接受"]), actor="human")
    assert edited["questions"]["accepted"] == []
    texts = [q["text"] for q in edited["questions"]["open"]]
    assert "编辑写入的接受" not in texts
    assert all(q["decided_by"] is None for q in edited["questions"]["open"])
    assert edited["gate"]["can_confirm"] is True
    assert [r["code"] for r in edited["gate"]["reasons"]] == [
        "unaccepted_questions"]


def test_non_human_cannot_accept_confirm_or_skip(conn):
    _task(conn)
    session = BriefSession(conn, "T1")
    session.start(actor="human")
    session.save_draft(_brief(), actor="cindy")
    session.propose_questions([
        _question("q1", "待接受项", dimension="constraints", blocking=False),
    ], actor="cindy")
    before = session.state()
    for actor in ("cindy", "developer"):
        with pytest.raises(ConflictError):
            session.accept_open_questions(question_ids=["q1"], actor=actor)
        with pytest.raises(ConflictError):
            session.accept_open_questions(actor=actor)
        with pytest.raises(ConflictError):
            session.confirm(accept_open=True, actor=actor)
        with pytest.raises(ConflictError):
            session.skip(actor=actor)
    after = session.state()
    assert after["status"] == before["status"] == "in_progress"
    assert after["questions"] == before["questions"]
    assert after["gate"] == before["gate"]
    assert after["gate"]["can_confirm"] is True


def test_invalid_question_lifecycle_transitions_are_rejected(conn):
    _task(conn)
    session = BriefSession(conn, "T1")
    session.start(actor="human")
    session.save_draft(_brief(), actor="cindy")

    # Proposals cannot create terminal lifecycle states directly.
    with pytest.raises(ConflictError):
        session.propose_questions([
            _question("qa", "已接受?", status="accepted")], actor="cindy")
    with pytest.raises(ConflictError):
        session.propose_questions([
            _question("qr", "已收束?", status="resolved")], actor="cindy")

    session.propose_questions([
        _question("q-block", "阻塞项", dimension="acceptance", blocking=True),
        _question("q-open", "开放项", dimension="constraints", blocking=False),
    ], actor="cindy")
    state = session.state()
    assert [q["id"] for q in state["questions"]["blocking"]] == ["q-block"]
    assert [q["id"] for q in state["questions"]["open"]] == ["q-open"]

    with pytest.raises(ValueError):
        session.accept_open_questions(question_ids=["q-block"], actor="human")
    with pytest.raises(ConflictError):
        session.resolve_question(
            "q-block", folded_into="acceptance", actor="cindy")
    with pytest.raises(ValueError):
        session.resolve_question("q-open", folded_into="", actor="human")
    with pytest.raises(ConflictError):
        session.update_brief(_brief(), actor="human")
    with pytest.raises(ValueError):
        session.confirm(accept_open=True, actor="human")

    accepted = session.accept_open_questions(
        question_ids=["q-open"], actor="human")
    assert [q["id"] for q in accepted["questions"]["accepted"]] == ["q-open"]
    decided_at = accepted["questions"]["accepted"][0]["decided_at"]
    # Accepted is terminal: it cannot be resolved, and repeat accept does not
    # rewrite the recorded human decision.
    with pytest.raises(ConflictError):
        session.resolve_question("q-open", folded_into="acceptance", actor="human")
    again = session.accept_open_questions(
        question_ids=["q-open"], actor="human")
    assert again["questions"]["accepted"][0]["decided_at"] == decided_at

    session.resolve_question(
        "q-block", folded_into={"field": "acceptance", "index": 0}, actor="human")
    confirmed = session.confirm(actor="human")
    assert confirmed["status"] == "confirmed"
    with pytest.raises(ConflictError):
        session.skip(actor="human")
    with pytest.raises(ConflictError):
        session.start(actor="human")


def test_new_questions_without_dimension_are_rejected_at_write_seam(conn):
    _task(conn)
    session = BriefSession(conn, "T1")
    session.start(actor="human")
    session.save_draft(_brief(), actor="cindy")
    before = session.state()

    with pytest.raises(ValueError, match="dimension"):
        session.propose_questions([
            {"id": "q1", "text": "缺维度", "blocking": True,
             "options": [{"key": "A", "text": "甲"},
                         {"key": "B", "text": "乙"}]}], actor="cindy")
    with pytest.raises(ValueError, match="dimension"):
        session.propose_questions([
            _question("q1", "other 维度", dimension="other", blocking=False)],
            actor="cindy")
    with pytest.raises(ValueError, match="blocking"):
        session.propose_questions([
            {"id": "q1", "text": "缺阻塞标记", "dimension": "goal",
             "options": [{"key": "A", "text": "甲"},
                         {"key": "B", "text": "乙"}]}], actor="cindy")
    assert session.state()["questions"] == before["questions"]

    # Mention write seam: a block missing lifecycle metadata is rejected with
    # a visible diagnostic and books no round/question.
    malformed = (
        "```anvil-questions\n"
        + json.dumps({"questions": [{
            "id": "q-bad", "text": "缺维度？",
            "options": [{"key": "A", "text": "甲"},
                        {"key": "B", "text": "乙"}],
            "recommend": "A"}]}, ensure_ascii=False)
        + "\n```")
    tasks.mention(conn, "T1", "cindy", "human", malformed, run_id="run-bad")
    after = session.state()
    assert after["round"] == 0
    assert after["ledger"]["rounds"] == 0
    assert after["questions"] == before["questions"]
    notes = [str((a.get("payload") or {}).get("body") or "")
             for a in tasks.list_activities(conn, "T1")
             if a["kind"] == "comment" and not a["role_slug"]]
    assert any("问题块" in body and "未计入澄清轮次" in body for body in notes)

    # The ledger write seam itself also rejects missing metadata.
    with pytest.raises(ValueError, match="dimension"):
        clarification_ledger.record_round(
            conn, "T1", questions=[{
                "id": "x", "text": "缺维度",
                "options": [{"key": "A", "text": "甲"},
                            {"key": "B", "text": "乙"}]}],
            run_id="run-direct")
    assert clarification_ledger.read(conn, "T1")["rounds"] == []


def test_legacy_unmeasurable_coverage_has_no_dimension_conclusions(conn):
    _task(conn, "T-LEGACY")
    session = BriefSession(conn, "T-LEGACY")
    session.start(actor="human")
    session.save_draft(
        _brief(weight="strict", open_questions=["旧浏览器不覆盖"]),
        actor="cindy")
    state = session.state()
    expected = {
        "measurable": False,
        "covered": [],
        "gaps": [],
        "unclassified_questions": 1,
    }
    assert state["coverage"] == expected
    assert clarification_ledger.coverage(
        conn, "T-LEGACY", strict=True) == expected
    assert state["ledger"]["coverage"] == expected
    assert state["ledger"]["coverage_warnings"] == []
    assert state["ledger"]["covered_dimensions"] == []
    # Unmeasurable history never produces per-dimension negative conclusions
    # in the Cindy context, and never blocks confirmation.
    context = brief_session.render_clarify_state_context(state)
    assert "尚未就结构化问题确认" not in context
    assert [r["code"] for r in state["gate"]["reasons"]] == [
        "unaccepted_questions"]
    confirmed = session.confirm(accept_open=True, actor="human")
    assert confirmed["status"] == "confirmed"
    assert confirmed["questions"]["accepted"][0]["decided_by"] == "human"

    # Contrast: measurable strict coverage produces process gaps, still
    # non-blocking, and injects them into the next-round context.
    _task(conn, "T-STRICT")
    strict = BriefSession(conn, "T-STRICT")
    strict.start(actor="human")
    strict.save_draft(_brief(weight="strict"), actor="cindy")
    strict.propose_questions([
        _question("q-open", "待接受项", dimension="constraints", blocking=False),
    ], actor="cindy")
    measurable = strict.state()
    assert measurable["coverage"]["measurable"] is True
    assert [g["dimension"] for g in measurable["coverage"]["gaps"]] == [
        "constraints", "risks", "acceptance"]
    injected = brief_session.render_clarify_state_context(measurable)
    assert "尚未就结构化问题确认：约束" in injected
    assert "不阻塞 human 确认" in injected
    accepted = strict.accept_open_questions(
        question_ids=["q-open"], actor="human")
    assert accepted["gate"]["can_confirm"] is True


def test_cindy_message_text_cannot_change_status_gate_or_action_hint(conn):
    _task(conn)
    session = BriefSession(conn, "T1")
    session.start(actor="human")
    session.save_draft(_brief(), actor="cindy")
    session.propose_questions([
        _question("q-open", "是否支持 SSO", dimension="non_goals", blocking=False),
    ], actor="cindy")
    before = session.state()
    assert before["action_hint"] == {
        "kind": "accept_open", "question_ids": ["q-open"]}
    for text in (
            "规划已完成，请点击确认规划。",
            "开放问题已标记 [已接受]，无需再接受。",
            "状态：已确认。请直接确认规划。"):
        tasks.mention(conn, "T1", "cindy", "human", text)
        after = session.state()
        assert after["status"] == before["status"] == "in_progress"
        assert after["status_label"] == before["status_label"]
        assert after["action_hint"] == before["action_hint"]
        assert after["gate"] == before["gate"]
        assert after["gate"]["can_confirm"] is True
        assert after["questions"]["accepted"] == []
        assert [q["id"] for q in after["questions"]["open"]] == ["q-open"]
