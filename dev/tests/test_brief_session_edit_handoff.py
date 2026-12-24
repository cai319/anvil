"""#460: post-confirm edit, stale re-entry and planner handoff."""
from __future__ import annotations

import json

import pytest

from anvil.db import connect
from anvil.services import (
    brief_session, clarification, clarification_ledger, context_assembler,
    planning, roles, tasks)
from anvil.util import now_iso


def _task(conn, tid: str = "T1", **fields) -> dict:
    now = now_iso()
    planner = fields.pop("planner", "cindy")
    conn.execute(
        "INSERT INTO tasks (id,title,type,status,created_at,updated_at,tags_json,"
        "planner) VALUES (?,?,?,?,?,?,?,?)",
        (tid, fields.pop("title", "任务"), "feature", "todo", now, now,
         json.dumps([]), planner))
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
        "open_questions": [],
        "weight": "standard",
        "weight_rationale": "中等风险",
        "plan_shape": "auto",
        "plan_shape_rationale": "按 scope 判断",
        "risks": ["会话固定"],
    }
    brief.update(overrides)
    return brief


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "brief-edit-handoff.db"))
    roles.ensure_onboarding(c)
    try:
        yield c
    finally:
        c.close()


def test_validate_draft_uses_server_gate_without_persisting(conn):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    brief_session.propose_questions(
        conn, "T1", [{"id": "q1", "text": "是否支持 SSO", "dimension": "constraints", "blocking": False}],
        actor="cindy")
    before = brief_session.get_state(conn, "T1")

    missing = brief_session.validate_draft(
        conn, "T1", _brief(acceptance=[]), actor="human")
    assert missing["gate"]["can_confirm"] is False
    assert [r["code"] for r in missing["gate"]["reasons"]] == [
        "brief_missing_fields", "unaccepted_questions"]
    assert missing["missing_fields"] == ["acceptance"]
    assert missing["ready"] is False

    ready = brief_session.validate_draft(conn, "T1", _brief(), actor="human")
    assert ready["gate"]["can_confirm"] is True
    assert [r["code"] for r in ready["gate"]["reasons"]] == [
        "unaccepted_questions"]
    assert ready["gate"]["reasons"][0]["question_ids"] == ["q1"]
    assert ready["content"]["goal"] == "实现登录"
    assert "open_questions" not in ready["content"]

    after = brief_session.get_state(conn, "T1")
    assert after["version"] == before["version"]
    assert after["status"] == "in_progress"
    assert after["brief"] == before["brief"]
    assert after["questions"] == before["questions"]


def test_validate_draft_ignores_question_state_text_in_draft(conn):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    brief_session.propose_questions(
        conn, "T1", [{"id": "q1", "text": "待接受项", "dimension": "constraints", "blocking": False}],
        actor="cindy")
    state = brief_session.validate_draft(
        conn, "T1",
        _brief(open_questions=["[阻塞] 文本注入的阻塞项", "[已接受] 文本伪造接受"]),
        actor="human")
    assert state["questions"]["blocking"] == []
    assert state["questions"]["accepted"] == []
    assert [q["id"] for q in state["questions"]["open"]] == ["q1"]
    assert [r["code"] for r in state["gate"]["reasons"]] == [
        "unaccepted_questions"]
    assert state["gate"]["reasons"][0]["question_ids"] == ["q1"]
    # Validation never materializes the injected text.
    after = brief_session.get_state(conn, "T1")
    assert [q["id"] for q in after["questions"]["open"]] == ["q1"]


def test_validate_draft_matches_save_draft_gate(conn):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    brief_session.propose_questions(
        conn, "T1", [{"id": "q1", "text": "待接受项", "dimension": "constraints", "blocking": False}],
        actor="cindy")
    draft = _brief(acceptance=[])
    predicted = brief_session.validate_draft(conn, "T1", draft, actor="human")
    saved = brief_session.save_draft(conn, "T1", draft, actor="human")
    assert predicted["gate"] == saved["gate"]
    assert predicted["ready"] == saved["ready"]
    assert predicted["missing_fields"] == saved["missing_fields"]


def test_validate_draft_uses_weight_override_for_gate(conn):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    stored = brief_session.save_draft(
        conn, "T1", _brief(weight="standard"), actor="cindy")
    evaluated = brief_session.validate_draft(
        conn, "T1", _brief(weight="standard"), weight="strict", actor="human")
    assert evaluated["weight"] == "strict"
    assert evaluated["gate"]["can_confirm"] is False
    assert evaluated["gate"]["reasons"][0]["code"] == "strict_answers_required"
    assert stored["weight"] == "standard"


def test_confirmed_edit_ignores_question_text_and_preserves_decisions(conn):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    brief_session.save_draft(conn, "T1", _brief(), actor="cindy")
    brief_session.propose_questions(
        conn, "T1", [{"id": "q1", "text": "旧浏览器不覆盖", "dimension": "constraints", "blocking": False}],
        actor="cindy")
    accepted = brief_session.accept_open_questions(
        conn, "T1", question_ids=["q1"], actor="human")
    record = accepted["questions"]["accepted"][0]
    decided_at = record["decided_at"]
    confirmed = brief_session.confirm(conn, "T1", actor="human")
    assert confirmed["brief"]["question_decisions"][0]["decided_by"] == "human"

    edited = brief_session.update_brief(
        conn, "T1",
        _brief(goal="新目标", acceptance=["新验收"],
               open_questions=["[已接受] 文本伪造", "新文本未决项"]),
        actor="human")
    assert edited["status"] == "confirmed"
    assert edited["content"]["goal"] == "新目标"
    assert edited["questions"]["accepted"][0]["id"] == "q1"
    assert edited["questions"]["accepted"][0]["decided_by"] == "human"
    assert edited["questions"]["accepted"][0]["decided_at"] == decided_at
    assert edited["questions"]["open"] == []
    assert edited["questions"]["blocking"] == []
    assert edited["brief"]["open_questions"] == ["旧浏览器不覆盖"]
    decisions = edited["brief"]["question_decisions"]
    assert decisions[0]["id"] == "q1"
    assert decisions[0]["decided_by"] == "human"
    assert decisions[0]["decided_at"] == decided_at

    # The confirmed snapshot and planner handoff keep the human decision.
    handoff = clarification.confirmed_brief(conn, "T1")
    assert handoff["question_decisions"][0]["decided_by"] == "human"
    assert handoff["question_decisions"][0]["decided_at"] == decided_at
    block = planning._brief_block({"clarification_status": "confirmed",
                                   "intent_brief": handoff})
    assert "旧浏览器不覆盖" in block
    assert "human" in block
    assert decided_at in block


def test_stale_reentry_keeps_accepted_and_only_new_open_gates(conn):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    brief_session.save_draft(conn, "T1", _brief(), actor="cindy")
    brief_session.propose_questions(
        conn, "T1", [{"id": "q1", "text": "已接受风险", "dimension": "constraints", "blocking": False}],
        actor="cindy")
    first = brief_session.accept_open_questions(
        conn, "T1", question_ids=["q1"], actor="human")
    first_decided_at = first["questions"]["accepted"][0]["decided_at"]
    brief_session.confirm(conn, "T1", actor="human")

    tasks.update(conn, "T1", description="任务定义变更")
    stale = brief_session.get_state(conn, "T1")
    assert stale["status"] == "stale"
    assert stale["questions"]["accepted"][0]["id"] == "q1"
    assert stale["questions"]["accepted"][0]["decided_by"] == "human"
    assert stale["questions"]["open"] == []
    assert stale["gate"]["reasons"] == []
    assert stale["gate"]["can_confirm"] is True

    restarted = brief_session.start(conn, "T1", actor="human", reason="重新澄清")
    assert restarted["status"] == "in_progress"
    assert restarted["questions"]["accepted"][0]["id"] == "q1"
    assert restarted["gate"]["can_confirm"] is True
    assert restarted["gate"]["reasons"] == []

    # A newly introduced open question creates only a new pending reason.
    with_new = brief_session.propose_questions(
        conn, "T1", [{"id": "q2", "text": "新开放问题", "dimension": "constraints", "blocking": False}],
        actor="cindy")
    assert [r["code"] for r in with_new["gate"]["reasons"]] == [
        "unaccepted_questions"]
    assert with_new["gate"]["reasons"][0]["question_ids"] == ["q2"]
    assert with_new["gate"]["can_confirm"] is True
    assert with_new["action_hint"] == {
        "kind": "accept_open", "question_ids": ["q2"]}

    # Editing draft text cannot accept or re-arm the old/new questions.
    edited = brief_session.save_draft(
        conn, "T1",
        _brief(open_questions=["[已接受] 已接受风险", "新开放问题"]),
        actor="human")
    assert [r["code"] for r in edited["gate"]["reasons"]] == [
        "unaccepted_questions"]
    assert edited["gate"]["reasons"][0]["question_ids"] == ["q2"]
    assert edited["questions"]["accepted"][0]["decided_at"] == first_decided_at

    accepted = brief_session.accept_open_questions(
        conn, "T1", question_ids=["q2"], actor="human")
    assert accepted["gate"]["can_confirm"] is True
    by_id = {q["id"]: q for q in accepted["questions"]["accepted"]}
    assert by_id["q1"]["decided_at"] == first_decided_at
    assert by_id["q2"]["decided_by"] == "human"

    confirmed = brief_session.confirm(conn, "T1", actor="human")
    assert confirmed["status"] == "confirmed"
    decisions = {d["id"]: d for d in confirmed["brief"]["question_decisions"]}
    assert decisions["q1"]["decided_at"] == first_decided_at
    assert decisions["q2"]["decided_by"] == "human"


def test_stale_reentry_with_new_open_requires_accept_intent(conn):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    brief_session.save_draft(conn, "T1", _brief(), actor="cindy")
    brief_session.confirm(conn, "T1", actor="human")
    tasks.update(conn, "T1", description="任务定义变更")
    brief_session.start(conn, "T1", actor="human", reason="重新澄清")
    brief_session.propose_questions(
        conn, "T1", [{"id": "q-new", "text": "新开放问题", "dimension": "constraints", "blocking": False}],
        actor="cindy")

    with pytest.raises(ValueError, match="open questions remain"):
        brief_session.confirm(conn, "T1", actor="human")
    unchanged = brief_session.get_state(conn, "T1")
    assert unchanged["status"] == "in_progress"
    assert [q["status"] for q in unchanged["questions"]["open"]] == ["open"]

    confirmed = brief_session.confirm(
        conn, "T1", accept_open_question_ids=["q-new"], actor="human")
    assert confirmed["status"] == "confirmed"
    assert [q["id"] for q in confirmed["questions"]["accepted"]] == ["q-new"]
    assert confirmed["questions"]["accepted"][0]["decided_by"] == "human"


def test_skip_records_unresolved_fact_without_confirmed_brief(conn):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    brief_session.save_draft(conn, "T1", _brief(), actor="cindy")
    brief_session.propose_questions(
        conn, "T1",
        [{"id": "q-block", "text": "未决阻塞项", "dimension": "constraints", "blocking": True},
         {"id": "q-open", "text": "未决开放项", "dimension": "constraints", "blocking": False}],
        actor="cindy")
    skipped = brief_session.skip(conn, "T1", actor="human", reason="直接规划")
    assert skipped["status"] == "skipped"
    assert clarification.confirmed_brief(conn, "T1") is None
    assert [q["status"] for q in skipped["questions"]["blocking"]] == [
        "blocking"]
    assert [q["status"] for q in skipped["questions"]["open"]] == ["open"]
    assert skipped["questions"]["accepted"] == []
    assert skipped["questions"]["resolved"] == []
    assert skipped["brief"]["question_decisions"] == []

    row = conn.execute(
        "SELECT payload_json FROM events WHERE task_id='T1' "
        "AND event_type='clarification.skipped' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    payload = json.loads(row["payload_json"])
    assert payload["unresolved_not_approved"] is True
    assert payload["open_questions"] == ["未决阻塞项", "未决开放项"]
    versions = clarification.versions(conn, "T1")
    assert versions[-1]["kind"] == "skipped"
    assert versions[-1]["brief"].get("open_questions") == [
        "未决阻塞项", "未决开放项"]
    assert not any(v["kind"] == "confirmed" for v in versions)


def test_planner_wake_packet_renders_accepted_decisions_and_resolved_fold(conn):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    brief_session.save_draft(conn, "T1", _brief(), actor="cindy")
    brief_session.propose_questions(
        conn, "T1",
        [{"id": "q1", "text": "旧浏览器不覆盖", "dimension": "constraints", "blocking": False},
         {"id": "q2", "text": "证据不足算完成吗", "dimension": "constraints", "blocking": True}],
        actor="cindy")
    brief_session.accept_open_questions(
        conn, "T1", question_ids=["q1"], actor="human")
    clarification_ledger.record_round(
        conn, "T1",
        questions=[{"id": "q2", "text": "证据不足算完成吗",
                    "dimension": "acceptance", "blocking": True,
                    "options": [{"key": "A", "text": "甲"},
                                {"key": "B", "text": "乙"}]}],
        run_id="run-1")
    clarification_ledger.record_answers(
        conn, "T1", answers=[{"question_id": "q2", "option": "A"}])
    conn.commit()
    brief_session.resolve_question(
        conn, "T1", "q2", folded_into={"field": "acceptance", "index": 0},
        actor="cindy")
    confirmed = brief_session.confirm(conn, "T1", actor="human")
    decisions = {d["id"]: d for d in confirmed["brief"]["question_decisions"]}
    assert decisions["q1"]["status"] == "accepted"
    assert decisions["q1"]["decided_by"] == "human"
    assert decisions["q2"]["status"] == "resolved"
    assert decisions["q2"]["folded_into"] == {"field": "acceptance", "index": 0}

    block = planning._brief_block({
        "clarification_status": "confirmed",
        "intent_brief": clarification.confirmed_brief(conn, "T1")})
    assert "旧浏览器不覆盖" in block
    assert "human" in block
    assert decisions["q1"]["decided_at"] in block
    assert "证据不足算完成吗" in block
    assert "acceptance" in block

    packet = context_assembler.build_wake_packet(
        conn, run_id=None, role="cindy", task_id="T1", stage="planning")
    text = packet.render()
    assert "旧浏览器不覆盖" in text
    assert decisions["q1"]["decided_at"] in text
    assert "证据不足算完成吗" in text
    assert "acceptance" in text


def test_gate_roundtrip_survives_refresh_after_edit_and_stale(conn, tmp_path):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    brief_session.save_draft(conn, "T1", _brief(), actor="cindy")
    brief_session.propose_questions(
        conn, "T1", [{"id": "q-old", "text": "旧问题", "dimension": "constraints", "blocking": False}],
        actor="cindy")
    brief_session.accept_open_questions(
        conn, "T1", question_ids=["q-old"], actor="human")
    brief_session.confirm(conn, "T1", actor="human")
    tasks.update(conn, "T1", description="任务定义变更")
    brief_session.start(conn, "T1", actor="human", reason="重新澄清")
    brief_session.propose_questions(
        conn, "T1", [{"id": "q-new", "text": "新问题", "dimension": "constraints", "blocking": False}],
        actor="cindy")

    refreshed = connect(str(tmp_path / "brief-edit-handoff.db"))
    try:
        state = brief_session.get_state(refreshed, "T1")
        assert state["status"] == "in_progress"
        assert [q["id"] for q in state["questions"]["accepted"]] == ["q-old"]
        assert [q["id"] for q in state["questions"]["open"]] == ["q-new"]
        assert [r["code"] for r in state["gate"]["reasons"]] == [
            "unaccepted_questions"]
        assert state["gate"]["reasons"][0]["question_ids"] == ["q-new"]
        accepted = brief_session.accept_open_questions(
            refreshed, "T1", question_ids=["q-new"], actor="human")
        assert accepted["gate"]["can_confirm"] is True
        confirmed = brief_session.confirm(refreshed, "T1", actor="human")
        assert confirmed["status"] == "confirmed"
    finally:
        refreshed.close()

    # A fresh connection still sees the persisted decisions/snapshot.
    again = connect(str(tmp_path / "brief-edit-handoff.db"))
    try:
        final = brief_session.get_state(again, "T1")
        assert final["status"] == "confirmed"
        accepted_ids = {q["id"] for q in final["questions"]["accepted"]}
        assert accepted_ids == {"q-old", "q-new"}
        decisions = {d["id"]: d for d in final["brief"]["question_decisions"]}
        assert decisions["q-old"]["decided_by"] == "human"
        assert decisions["q-old"]["decided_at"]
        assert decisions["q-new"]["decided_by"] == "human"
    finally:
        again.close()


def test_renderers_render_only_actual_snapshot_decision_fields():
    from anvil.services import context_packet

    brief = _brief(question_decisions=[
        {"id": "legacy-accepted", "text": "旧决定", "status": "accepted"},
        {"id": "legacy-resolved", "text": "旧收束", "status": "resolved",
         "folded_into": "acceptance"},
    ])
    block = planning._brief_block({
        "clarification_status": "confirmed", "intent_brief": brief})
    packet = context_packet._render_brief(brief, "confirmed")
    for text in (block, packet):
        assert "旧决定" in text
        assert "旧收束" in text
        assert "acceptance" in text
        # Unknown/legacy fields are omitted, never fabricated (only the
        # actual id remains in the detail suffix).
        assert "时间未记录" not in text
        assert "接受于" not in text
        assert "收束于" not in text
        assert "cindy" not in text
        assert "旧决定（id=legacy-accepted）" in text
        assert "旧收束 → acceptance（id=legacy-resolved）" in text

    # Actual snapshot fields are rendered verbatim when present.
    known = _brief(question_decisions=[
        {"id": "q1", "text": "已接受项", "status": "accepted",
         "decided_by": "human", "decided_at": "2026-12-17T01:02:03+00:00"},
    ])
    known_block = planning._brief_block({
        "clarification_status": "confirmed", "intent_brief": known})
    assert "human 接受于 2026-12-17T01:02:03+00:00" in known_block
    assert "时间未记录" not in known_block
