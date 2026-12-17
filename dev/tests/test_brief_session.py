"""#459: BriefSession question lifecycle and human confirmation gate."""
from __future__ import annotations

import json

import pytest

from anvil.db import connect
from anvil.services import brief_session, clarification, roles, tasks
from anvil.util import ConflictError, now_iso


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
    c = connect(str(tmp_path / "brief-session.db"))
    roles.ensure_onboarding(c)
    try:
        yield c
    finally:
        c.close()


def test_state_projection_groups_questions_and_derives_system_gate(conn):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    brief_session.save_draft(
        conn, "T1",
        _brief(open_questions=[
            "[阻塞] 证据不足时任务算完成吗？",
            "[已接受] 旧浏览器不覆盖",
            "legacy 未标记",
        ]),
        actor="cindy")
    state = brief_session.get_state(conn, "T1")
    assert state["status"] == "in_progress"
    assert state["version"] == state["brief_version"] == 1
    assert "goal" in state["content"]
    assert "open_questions" not in state["content"]
    assert [q["text"] for q in state["questions"]["blocking"]] == [
        "证据不足时任务算完成吗？"]
    assert [q["text"] for q in state["questions"]["open"]] == [
        "旧浏览器不覆盖", "legacy 未标记"]
    assert state["questions"]["accepted"] == []
    assert state["questions"]["resolved"] == []
    # A model-written [已接受] prefix is NOT a human acceptance decision.
    assert all(q["decided_by"] is None for q in state["questions"]["open"])
    assert state["gate"]["can_confirm"] is False
    codes = [reason["code"] for reason in state["gate"]["reasons"]]
    assert codes == ["blocking_questions", "unaccepted_questions"]
    assert state["gate"]["reasons"][0]["question_ids"] == [
        state["questions"]["blocking"][0]["id"]]
    assert state["gate"]["reasons"][1]["question_ids"] == [
        q["id"] for q in state["questions"]["open"]]
    assert state["status_label"] == "澄清中"
    assert state["action_hint"]["kind"] == "resolve_blocking"
    assert state["action_hint"]["question_ids"] == [
        state["questions"]["blocking"][0]["id"]]
    # Re-read is idempotent: legacy strings are not duplicated.
    again = brief_session.get_state(conn, "T1")
    assert [q["id"] for q in again["questions"]["blocking"]] == [
        state["questions"]["blocking"][0]["id"]]
    assert [q["id"] for q in again["questions"]["open"]] == [
        q["id"] for q in state["questions"]["open"]]


def test_cindy_message_text_does_not_change_status_label_hint_or_gate(conn):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    brief_session.save_draft(
        conn, "T1", _brief(open_questions=["是否支持 SSO"]), actor="cindy")
    before = brief_session.get_state(conn, "T1")
    tasks.mention(
        conn, "T1", "cindy", "human",
        "规划已完成，请点击确认规划，无需再接受开放问题。")
    after = brief_session.get_state(conn, "T1")
    assert after["status_label"] == before["status_label"]
    assert after["action_hint"] == before["action_hint"]
    assert after["gate"] == before["gate"]
    # Open-only confirmation stays reachable (confirm atomically accepts);
    # the unaccepted reason remains visible in the gate projection.
    assert after["can_confirm"] is True
    assert [r["code"] for r in after["gate"]["reasons"]] == [
        "unaccepted_questions"]


def test_accept_open_questions_persists_human_decision_across_refresh(conn, tmp_path):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    brief_session.save_draft(
        conn, "T1", _brief(open_questions=["是否支持 SSO", "旧浏览器不覆盖"]),
        actor="cindy")
    state = brief_session.get_state(conn, "T1")
    qid = state["questions"]["open"][0]["id"]
    accepted = brief_session.accept_open_questions(
        conn, "T1", question_ids=[qid], actor="human")
    assert [r["code"] for r in accepted["gate"]["reasons"]] == [
        "unaccepted_questions"]
    assert accepted["gate"]["can_confirm"] is True
    assert [q["id"] for q in accepted["questions"]["accepted"]] == [qid]
    assert accepted["questions"]["accepted"][0]["decided_by"] == "human"
    assert accepted["questions"]["accepted"][0]["decided_at"]
    assert accepted["questions"]["accepted"][0]["status"] == "accepted"
    assert accepted["action_hint"] == {"kind": "accept_open",
                                       "question_ids": [
                                           accepted["questions"]["open"][0]["id"]]}

    # Reopen the database (simulate refresh/re-enter) and accept the rest.
    reopened = connect(str(tmp_path / "brief-session.db"))
    try:
        fresh = brief_session.get_state(reopened, "T1")
        assert [q["id"] for q in fresh["questions"]["accepted"]] == [qid]
        assert len(fresh["questions"]["open"]) == 1
        rest = fresh["questions"]["open"][0]["id"]
        final = brief_session.accept_open_questions(
            reopened, "T1", question_ids=[rest], actor="human")
        assert final["gate"]["can_confirm"] is True
        assert [q["status"] for q in final["questions"]["accepted"]] == [
            "accepted", "accepted"]
        # accepted is terminal; refresh/back to in_progress never re-arms.
        conn.execute(
            "UPDATE tasks SET clarification_status='in_progress' WHERE id='T1'")
        conn.commit()
        again = brief_session.get_state(conn, "T1")
        assert again["gate"]["can_confirm"] is True
        assert again["questions"]["open"] == []
        assert all(q["decided_by"] == "human"
                   for q in again["questions"]["accepted"])
    finally:
        reopened.close()


def test_non_human_cannot_accept_confirm_or_skip(conn):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    brief_session.save_draft(
        conn, "T1", _brief(open_questions=["是否支持 SSO"]), actor="cindy")
    state = brief_session.get_state(conn, "T1")
    qid = state["questions"]["open"][0]["id"]
    with pytest.raises(ConflictError):
        brief_session.accept_open_questions(
            conn, "T1", question_ids=[qid], actor="cindy")
    with pytest.raises(ConflictError):
        brief_session.accept_open_questions(
            conn, "T1", question_ids=None, actor="cindy")
    with pytest.raises(ConflictError):
        brief_session.confirm(conn, "T1", accept_open=True, actor="cindy")
    with pytest.raises(ConflictError):
        brief_session.skip(conn, "T1", actor="cindy")
    unchanged = brief_session.get_state(conn, "T1")
    assert unchanged["status"] == "in_progress"
    assert len(unchanged["questions"]["open"]) == 1


def test_accept_rejects_blocking_and_resolved_questions(conn):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    brief_session.save_draft(
        conn, "T1",
        _brief(open_questions=["[阻塞] 阻塞项", "可接受项"]), actor="cindy")
    state = brief_session.get_state(conn, "T1")
    blocking = state["questions"]["blocking"][0]["id"]
    opening = state["questions"]["open"][0]["id"]
    with pytest.raises(ValueError):
        brief_session.accept_open_questions(
            conn, "T1", question_ids=[blocking], actor="human")
    brief_session.resolve_question(
        conn, "T1", opening, folded_into="acceptance", actor="human")
    with pytest.raises(ValueError):
        brief_session.accept_open_questions(
            conn, "T1", question_ids=[opening], actor="human")
    with pytest.raises(ConflictError):
        brief_session.resolve_question(
            conn, "T1", opening, folded_into="acceptance", actor="human")


def test_confirm_atomically_accepts_open_questions_and_persists(conn):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    brief_session.save_draft(
        conn, "T1", _brief(open_questions=["是否支持 SSO"]), actor="cindy")
    state = brief_session.get_state(conn, "T1")
    qid = state["questions"]["open"][0]["id"]
    confirmed = brief_session.confirm(
        conn, "T1", accept_open=True, actor="human")
    assert confirmed["status"] == "confirmed"
    assert confirmed["gate"]["can_confirm"] is False
    assert [q["id"] for q in confirmed["questions"]["accepted"]] == [qid]
    record = confirmed["questions"]["accepted"][0]
    assert record["decided_by"] == "human"
    assert record["decided_at"]
    assert confirmed["brief"]["open_questions"] == ["是否支持 SSO"]
    assert confirmed["brief"]["question_decisions"][0]["id"] == qid
    # Refresh/status return to in_progress does not re-arm accepted questions.
    conn.execute(
        "UPDATE tasks SET clarification_status='in_progress', "
        "workflow_weight_source=NULL WHERE id='T1'")
    conn.commit()
    again = brief_session.get_state(conn, "T1")
    assert again["questions"]["accepted"][0]["id"] == qid
    assert again["gate"]["can_confirm"] is True
    assert [r["code"] for r in again["gate"]["reasons"]] == []


def test_confirm_without_accept_intent_rejects_without_partial_writes(conn):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    brief_session.save_draft(
        conn, "T1", _brief(open_questions=["[阻塞] 阻塞项", "待接受项"]),
        actor="cindy")
    before = brief_session.get_state(conn, "T1")
    with pytest.raises(ValueError, match="阻塞性开放问题"):
        brief_session.confirm(conn, "T1", accept_open=True, actor="human")
    after = brief_session.get_state(conn, "T1")
    assert after["status"] == "in_progress"
    assert after["version"] == before["version"]
    assert after["questions"] == before["questions"]
    # Only open (no blocking) still requires explicit accept intent.
    _task(conn, "T2")
    brief_session.start(conn, "T2", actor="human")
    brief_session.save_draft(
        conn, "T2", _brief(open_questions=["待接受项"]), actor="cindy")
    before = brief_session.get_state(conn, "T2")
    with pytest.raises(ValueError, match="open questions remain"):
        brief_session.confirm(conn, "T2", actor="human")
    after = brief_session.get_state(conn, "T2")
    assert after["version"] == before["version"]
    assert after["questions"] == before["questions"]
    assert all(q["decided_by"] is None for q in after["questions"]["open"])


def test_confirm_accepts_only_specified_ids_and_rejects_partial_subset(conn):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    brief_session.save_draft(
        conn, "T1", _brief(open_questions=["问题一", "问题二"]), actor="cindy")
    state = brief_session.get_state(conn, "T1")
    first, second = [q["id"] for q in state["questions"]["open"]]
    with pytest.raises(ValueError, match="open questions remain"):
        brief_session.confirm(
            conn, "T1", accept_open_question_ids=[first], actor="human")
    after = brief_session.get_state(conn, "T1")
    assert after["version"] == state["version"]
    assert all(q["status"] == "open" for q in after["questions"]["open"])
    confirmed = brief_session.confirm(
        conn, "T1", accept_open_question_ids=[first, second], actor="human")
    assert confirmed["status"] == "confirmed"
    assert [q["id"] for q in confirmed["questions"]["accepted"]] == [first, second]


def test_confirm_rejects_concurrent_version_change(conn):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    brief_session.save_draft(conn, "T1", _brief(), actor="cindy")
    state = brief_session.get_state(conn, "T1")
    with pytest.raises(ConflictError):
        brief_session.confirm(
            conn, "T1", actor="human", expected_version=state["version"] - 1)
    assert brief_session.get_state(conn, "T1")["status"] == "in_progress"


def test_resolve_blocking_requires_human_evidence_or_human_actor(conn):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    brief_session.save_draft(
        conn, "T1", _brief(open_questions=["[阻塞] 缺证据算完成吗？"]),
        actor="cindy")
    state = brief_session.get_state(conn, "T1")
    qid = state["questions"]["blocking"][0]["id"]
    with pytest.raises(ValueError):
        brief_session.resolve_question(
            conn, "T1", qid, folded_into="", actor="human")
    with pytest.raises(ConflictError):
        brief_session.resolve_question(
            conn, "T1", qid, folded_into="acceptance", actor="cindy")
    # Human can resolve with an explicit fold target.
    resolved = brief_session.resolve_question(
        conn, "T1", qid, folded_into={"field": "acceptance", "index": 0},
        actor="human")
    assert resolved["questions"]["blocking"] == []
    record = resolved["questions"]["resolved"][0]
    assert record["folded_into"] == {"field": "acceptance", "index": 0}
    assert record["decided_by"] == "human"
    assert resolved["gate"]["can_confirm"] is True


def test_cindy_can_resolve_blocking_only_after_human_answer(conn):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    proposed = brief_session.propose_questions(
        conn, "T1",
        [{"id": "q1", "text": "阻塞问题", "dimension": "constraints",
          "blocking": True,
          "options": [{"key": "A", "text": "甲"}, {"key": "B", "text": "乙"}]}],
        actor="cindy")
    assert [q["status"] for q in proposed["questions"]["blocking"]] == [
        "blocking"]
    with pytest.raises(ConflictError):
        brief_session.resolve_question(
            conn, "T1", "q1", folded_into="acceptance", actor="cindy")
    from anvil.services import clarification_ledger
    clarification_ledger.record_round(
        conn, "T1",
        questions=[{"id": "q1", "text": "阻塞问题",
                    "dimension": "constraints", "blocking": True,
                    "options": [{"key": "A", "text": "甲"},
                                {"key": "B", "text": "乙"}]}],
        run_id="run-1")
    clarification_ledger.record_answers(
        conn, "T1", answers=[{"question_id": "q1", "option": "A"}])
    conn.commit()
    resolved = brief_session.resolve_question(
        conn, "T1", "q1", folded_into="acceptance", actor="cindy")
    record = resolved["questions"]["resolved"][0]
    assert record["id"] == "q1"
    assert record["decided_by"] == "cindy"
    assert record["folded_into"] == "acceptance"
    assert resolved["questions"]["blocking"] == []


def test_legacy_question_remains_gated_after_refresh_without_human_accept(conn):
    _task(conn)
    conn.execute(
        "UPDATE tasks SET clarification_status='in_progress', "
        "intent_brief_json=? WHERE id='T1'",
        (json.dumps(_brief(open_questions=[
            "[已接受] 旧浏览器不覆盖", "[阻塞] 证据不足"])),))
    conn.commit()
    state = brief_session.get_state(conn, "T1")
    assert [q["text"] for q in state["questions"]["open"]] == ["旧浏览器不覆盖"]
    assert [q["text"] for q in state["questions"]["blocking"]] == ["证据不足"]
    assert state["questions"]["accepted"] == []
    assert state["can_confirm"] is False
    again = brief_session.get_state(conn, "T1")
    assert [q["id"] for q in again["questions"]["open"]] == [
        state["questions"]["open"][0]["id"]]


def _propose_blocking(conn, task_id: str = "T1") -> dict:
    brief_session.propose_questions(
        conn, task_id,
        [{"id": "q1", "text": "证据不足算完成吗？", "dimension": "acceptance",
          "blocking": True,
          "options": [{"key": "A", "text": "算"}, {"key": "B", "text": "不算"}]}],
        actor="cindy")
    return brief_session.get_state(conn, task_id)


@pytest.mark.parametrize("folded_into", [
    "", "   ", "open_questions", "unknown_field", "question_decisions",
    {}, {"index": 0}, {"field": "unknown_field"}, 123,
])
def test_resolve_rejects_folded_into_outside_brief_content(conn, folded_into):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    _propose_blocking(conn)
    with pytest.raises(ValueError):
        brief_session.resolve_question(
            conn, "T1", "q1", folded_into=folded_into, actor="human")
    state = brief_session.get_state(conn, "T1")
    assert [q["id"] for q in state["questions"]["blocking"]] == ["q1"]


def test_cindy_cannot_resolve_blocking_before_human_edit_or_answer(conn):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    # A human edit *before* the question exists is not evidence for it.
    brief_session.save_draft(
        conn, "T1", _brief(constraints=["沿用现有会话表"]), actor="human")
    _propose_blocking(conn)
    with pytest.raises(ConflictError, match="human"):
        brief_session.resolve_question(
            conn, "T1", "q1",
            folded_into={"field": "acceptance", "index": 0}, actor="cindy")
    assert [q["id"] for q in brief_session.get_state(
        conn, "T1")["questions"]["blocking"]] == ["q1"]


def test_human_edit_evidence_allows_cindy_to_resolve_blocking(conn):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    _propose_blocking(conn)
    edited = brief_session.save_draft(
        conn, "T1",
        _brief(acceptance=["登录成功返回 token", "证据不足时写明无法判断"]),
        actor="human")
    assert edited["version"] == 1
    resolved = brief_session.resolve_question(
        conn, "T1", "q1",
        folded_into={"field": "acceptance", "index": 1}, actor="cindy")
    assert resolved["questions"]["blocking"] == []
    record = resolved["questions"]["resolved"][0]
    assert record["id"] == "q1"
    assert record["decided_by"] == "cindy"
    assert record["folded_into"] == {"field": "acceptance", "index": 1}
    assert any(e.get("kind") == "human_edit" for e in record["evidence"])
    assert resolved["gate"]["can_confirm"] is True


def test_resolved_question_evidence_retained_in_confirmed_snapshot_and_planner(
        conn):
    from anvil.services import planning

    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    block = (
        "```anvil-questions\n"
        '{"questions":[{"id":"q1","text":"证据不足算完成吗？",'
        '"dimension":"acceptance","blocking":true,"options":['
        '{"key":"A","text":"算"},{"key":"B","text":"不算"}],'
        '"recommend":"B"}]}\n```')
    tasks.mention(conn, "T1", "cindy", "human", block, run_id="run-1")
    tasks.mention(
        conn, "T1", "human", "cindy", "回答",
        answers=[{"question_id": "q1", "option": "B"}])
    resolved = brief_session.resolve_question(
        conn, "T1", "q1", folded_into="acceptance", actor="cindy")
    record = resolved["questions"]["resolved"][0]
    assert any(e.get("kind") == "human_answer" and e.get("answer") == "B"
               for e in record["evidence"])

    brief_session.save_draft(
        conn, "T1",
        _brief(acceptance=["登录成功返回 token", "证据不足时写明无法判断"]),
        actor="human")
    confirmed = brief_session.confirm(conn, "T1", accept_open=True, actor="human")
    assert confirmed["status"] == "confirmed"
    decisions = confirmed["brief"]["question_decisions"]
    assert len(decisions) == 1
    decision = decisions[0]
    assert decision["id"] == "q1"
    assert decision["status"] == "resolved"
    assert decision["folded_into"] == "acceptance"
    assert decision["decided_by"] == "cindy"
    assert decision["evidence"]

    task = tasks.get(conn, "T1")
    block = planning._brief_block(task)
    assert "已决定的澄清问题" in block
    assert "q1" in block
    assert "acceptance" in block


# ---- Code-review fixes (#458) ---------------------------------------------


def test_accept_empty_question_ids_accepts_none_and_none_accepts_all(conn):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    brief_session.save_draft(
        conn, "T1", _brief(open_questions=["问题一", "问题二"]), actor="cindy")
    before = brief_session.get_state(conn, "T1")
    empty = brief_session.accept_open_questions(
        conn, "T1", question_ids=[], actor="human")
    assert empty["questions"] == before["questions"]
    assert empty["questions"]["accepted"] == []
    assert empty["questions"]["open"] == before["questions"]["open"]
    # Explicit None keeps the "accept every open question" meaning.
    accepted_all = brief_session.accept_open_questions(
        conn, "T1", question_ids=None, actor="human")
    assert [q["id"] for q in accepted_all["questions"]["accepted"]] == [
        q["id"] for q in before["questions"]["open"]]


def test_accept_and_resolve_roll_back_materialization_on_validation_error(conn):
    _task(conn)
    conn.execute(
        "UPDATE tasks SET clarification_status='in_progress', intent_brief_json=? "
        "WHERE id='T1'", (json.dumps(_brief(open_questions=["待接受项"])),))
    conn.commit()
    with pytest.raises(ValueError):
        brief_session.accept_open_questions(
            conn, "T1", question_ids=["missing"], actor="human")
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM clarification_question_records"
    ).fetchone()["n"] == 0

    # A shared connection with an outer transaction must not leak the INSERTs.
    conn.execute("BEGIN")
    with pytest.raises(ValueError):
        brief_session.accept_open_questions(
            conn, "T1", question_ids=["missing"], actor="human")
    conn.commit()
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM clarification_question_records"
    ).fetchone()["n"] == 0

    with pytest.raises(ValueError):
        brief_session.resolve_question(
            conn, "T1", "missing", folded_into="acceptance", actor="human")
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM clarification_question_records"
    ).fetchone()["n"] == 0

    # Confirm rolls back its legacy materialization on a validation failure too.
    conn.execute(
        "UPDATE tasks SET intent_brief_json=? WHERE id='T1'",
        (json.dumps(_brief(open_questions=["[阻塞] 阻塞项"])),))
    conn.commit()
    with pytest.raises(ValueError, match="阻塞性开放问题"):
        brief_session.confirm(conn, "T1", accept_open=True, actor="human")
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM clarification_question_records"
    ).fetchone()["n"] == 0


def test_accept_enforces_expected_version_when_supplied(conn):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    brief_session.save_draft(
        conn, "T1", _brief(open_questions=["是否支持 SSO"]), actor="cindy")
    state = brief_session.get_state(conn, "T1")
    qid = state["questions"]["open"][0]["id"]
    with pytest.raises(ConflictError):
        brief_session.accept_open_questions(
            conn, "T1", question_ids=[qid], actor="human",
            expected_version=state["version"] - 1)
    unchanged = brief_session.get_state(conn, "T1")
    assert unchanged["questions"]["open"][0]["id"] == qid
    accepted = brief_session.accept_open_questions(
        conn, "T1", question_ids=[qid], actor="human",
        expected_version=state["version"])
    assert [q["id"] for q in accepted["questions"]["accepted"]] == [qid]


def test_free_text_human_reply_is_evidence_for_cindy_resolve(conn):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    block = (
        "```anvil-questions\n"
        '{"questions":[{"id":"q1","text":"证据不足算完成吗？",'
        '"dimension":"acceptance","blocking":true,"options":['
        '{"key":"A","text":"算"},{"key":"B","text":"不算"}],'
        '"recommend":"B"}]}\n```')
    tasks.mention(conn, "T1", "cindy", "human", block, run_id="run-1")
    tasks.mention(
        conn, "T1", "human", "cindy", "文字回答：证据不足不算完成")
    rows = conn.execute(
        "SELECT unlinked, free_text FROM clarification_answers WHERE task_id='T1'"
    ).fetchall()
    assert any(row["unlinked"] == 1 and row["free_text"] for row in rows)
    resolved = brief_session.resolve_question(
        conn, "T1", "q1", folded_into="acceptance", actor="cindy")
    record = resolved["questions"]["resolved"][0]
    assert record["decided_by"] == "cindy"
    assert any(
        e.get("kind") == "human_answer" and e.get("free_text")
        for e in record["evidence"])


def test_free_text_before_question_is_not_evidence(conn):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    clarification_ledger = __import__(
        "anvil.services.clarification_ledger", fromlist=["x"])
    clarification_ledger.record_round(
        conn, "T1",
        questions=[{"id": "seed", "text": "种子题", "dimension": "goal",
                    "blocking": False,
                    "options": [{"key": "A", "text": "甲"},
                                {"key": "B", "text": "乙"}]}],
        run_id="run-seed")
    tasks.mention(conn, "T1", "human", "cindy", "较早的文字回答")
    conn.execute(
        "UPDATE clarification_answers SET created_at='2000-01-01T00:00:00+00:00' "
        "WHERE task_id='T1'")
    conn.commit()
    brief_session.propose_questions(
        conn, "T1",
        [{"id": "q2", "text": "新阻塞题", "dimension": "acceptance",
          "blocking": True,
          "options": [{"key": "A", "text": "甲"}, {"key": "B", "text": "乙"}]}],
        actor="cindy")
    with pytest.raises(ConflictError, match="human"):
        brief_session.resolve_question(
            conn, "T1", "q2", folded_into="acceptance", actor="cindy")


def test_materialize_legacy_brief_ordinals_follow_existing_records(conn):
    from anvil.services import clarification_ledger

    _task(conn)
    conn.execute(
        "UPDATE tasks SET clarification_status='in_progress', intent_brief_json=? "
        "WHERE id='T1'",
        (json.dumps(_brief(open_questions=["旧题一", "旧题二"])),))
    conn.commit()
    clarification_ledger.record_round(
        conn, "T1",
        questions=[{"id": "led", "text": "账本题", "dimension": "constraints",
                    "blocking": False,
                    "options": [{"key": "A", "text": "甲"},
                                {"key": "B", "text": "乙"}]}],
        run_id="run-1")
    conn.commit()
    brief_session.get_state(conn, "T1")
    rows = conn.execute(
        "SELECT ordinal, source FROM clarification_question_records "
        "WHERE task_id='T1' ORDER BY ordinal, id").fetchall()
    assert len(rows) == 3
    assert [int(row["ordinal"]) for row in rows] == [1, 2, 3]
