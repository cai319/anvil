"""P1: Cindy 规划前澄清的状态服务。

覆盖：触发条件、状态迁移、简报版本/投影、流程强度衔接、stale、确认权。
失败测试先行；实现见 ``anvil/services/clarification.py``。
"""
from __future__ import annotations

from tests.inbox_support import collect_inbox

import json

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import (
    brief_session, clarification, inbox, ledger as ledger_service, roles,
    task_workspace, tasks)
from anvil.util import ConflictError, new_id, now_iso

from tests.mention_test_support import assert_mention_intent, last_mention_payload

# 合法问题批次：至少一题、每题至少两个带 key 的选项（#348/#10）。
_VALID_BATCH = (
    "```anvil-questions\n"
    '{"questions":[{"id":"scope","text":"范围？","dimension":"constraints",'
    '"blocking":false,'
    '"options":[{"key":"A","text":"甲"},{"key":"B","text":"乙"}],'
    '"recommend":"A"}]}\n```')


def _task(conn, tid: str = "T1", **fields) -> dict:
    now = now_iso()
    planner = fields.pop("planner", "cindy")
    status = fields.pop("status", "todo")
    task_type = fields.pop("type", "feature")
    parent_id = fields.pop("parent_id", None)
    conn.execute(
        "INSERT INTO tasks (id,title,type,status,created_at,updated_at,tags_json,"
        "planner,parent_id) VALUES (?,?,?,?,?,?,?,?,?)",
        (tid, fields.pop("title", "任务"), task_type, status, now, now,
         json.dumps(fields.pop("tags", [])), planner, parent_id))
    for key, value in fields.items():
        col = f"{key}_json" if key in ("scope_paths", "acceptance") else key
        stored = json.dumps(value) if col.endswith("_json") else value
        conn.execute(f"UPDATE tasks SET {col}=? WHERE id=?", (stored, tid))
    conn.commit()
    return tasks.get(conn, tid)


def _workflow(conn, tid: str = "T1", status: str = "done") -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO workflows (id,task_id,definition_json,status,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?)",
        (new_id(), tid, "{}", status, now, now))
    conn.commit()


def _pending_draft(conn, tid: str = "T1", kind: str = "workflow") -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO board_drafts (id,goal,tree_json,status,created_at,source_task,kind) "
        "VALUES (?,?,?,?,?,?,?)",
        (new_id(), "g", "{}", "pending", now, tid, kind))
    conn.commit()


def _run(conn, tid: str = "T1", *, status: str = "running",
         origin: str | None = "mention", step_id: str | None = None) -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO runs (id,role_slug,task_id,status,origin,step_id,started_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (new_id(), "dev", tid, status, origin, step_id, now))
    conn.commit()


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


def _confirm_legacy_brief(conn, tid: str = "T1", plan_shape: str = "slices") -> None:
    """模拟升级前已确认的旧简报：直接落库，绕过新写入校验。"""
    brief = _brief(plan_shape=plan_shape, plan_shape_rationale="旧版切片闭环")
    conn.execute(
        "UPDATE tasks SET clarification_status='confirmed', intent_brief_json=? "
        "WHERE id=?", (json.dumps(brief, ensure_ascii=False), tid))
    conn.commit()


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "c.db"))
    roles.ensure_onboarding(c)
    return c


# ---- 触发条件 -------------------------------------------------------------


def test_start_from_none(conn):
    _task(conn)
    state = clarification.start(conn, "T1", actor="human", reason="先对齐需求")
    assert state["status"] == "in_progress"
    assert state["round"] == 0
    row = conn.execute(
        "SELECT clarification_status FROM tasks WHERE id='T1'").fetchone()
    assert row["clarification_status"] == "in_progress"
    events = [r["event_type"] for r in conn.execute(
        "SELECT event_type FROM events WHERE task_id='T1'")]
    assert "clarification.started" in events


def test_start_rejects_non_cindy_planner(conn):
    _task(conn, planner="dev")
    assert clarification.can_clarify(conn, "T1", planner="dev") is False
    with pytest.raises(ConflictError):
        clarification.start(conn, "T1", planner="dev")


def test_start_rejects_when_workflow_exists(conn):
    _task(conn)
    _workflow(conn)
    assert clarification.can_clarify(conn, "T1") is False
    with pytest.raises(ConflictError):
        clarification.start(conn, "T1")


def test_start_rejects_pending_draft(conn):
    _task(conn)
    _pending_draft(conn)
    with pytest.raises(ConflictError):
        clarification.start(conn, "T1")


def test_start_rejects_active_execution_run(conn):
    _task(conn)
    _run(conn, status="running", origin="mention")
    with pytest.raises(ConflictError):
        clarification.start(conn, "T1")


def test_start_rejects_completed_execution_run(conn):
    _task(conn)
    _run(conn, status="completed", origin="mention")
    with pytest.raises(ConflictError):
        clarification.start(conn, "T1")


def test_start_rejects_dispatch_child(conn):
    _task(conn, type="dispatch", parent_id="P1")
    with pytest.raises(ConflictError):
        clarification.start(conn, "T1")


def test_start_rejects_non_todo_task(conn):
    _task(conn, status="in_progress")
    with pytest.raises(ConflictError):
        clarification.start(conn, "T1")


def test_start_rejects_when_flag_off(conn, monkeypatch):
    _task(conn)
    monkeypatch.setattr(config, "CINDY_CLARIFICATION_ENABLED", False, raising=False)
    assert clarification.can_clarify(conn, "T1") is False
    with pytest.raises(ConflictError):
        clarification.start(conn, "T1")


# ---- 草稿与确认 -----------------------------------------------------------


def test_save_draft_records_version_and_projection(conn):
    _task(conn)
    clarification.start(conn, "T1")
    state = clarification.save_draft(conn, "T1", _brief(), actor="cindy")
    assert state["brief"]["goal"] == "实现登录"
    assert state["brief_version"] == 1
    rows = clarification.versions(conn, "T1")
    assert [r["kind"] for r in rows] == ["draft"]
    path = task_workspace.path_for("T1") / ".anvil" / "intent-brief.json"
    assert path.exists()
    assert json.loads(path.read_text(encoding="utf-8"))["goal"] == "实现登录"


def test_confirm_requires_ready_brief(conn):
    _task(conn)
    clarification.start(conn, "T1")
    clarification.save_draft(conn, "T1", _brief(goal=""), actor="cindy")
    with pytest.raises(ValueError):
        clarification.confirm(conn, "T1", actor="human")


def test_confirm_requires_open_question_accept_intent(conn):
    _task(conn)
    clarification.start(conn, "T1")
    clarification.save_draft(
        conn, "T1", _brief(open_questions=["是否支持 SSO"]), actor="cindy")
    with pytest.raises(ValueError):
        clarification.confirm(conn, "T1", actor="human")
    state = clarification.confirm(
        conn, "T1", actor="human", accept_open=True)
    assert state["status"] == "confirmed"
    assert [q["status"] for q in state["questions"]["accepted"]] == ["accepted"]
    assert state["questions"]["accepted"][0]["decided_by"] == "human"


def test_confirm_sets_weight_version_and_projection(conn):
    _task(conn)
    clarification.start(conn, "T1")
    clarification.save_draft(conn, "T1", _brief(), actor="cindy")
    state = clarification.confirm(conn, "T1", actor="human")
    assert state["status"] == "confirmed"
    assert state["brief_version"] == 2
    task = tasks.get(conn, "T1")
    assert task["workflow_weight"] == "standard"
    assert task["workflow_weight_source"] == "human"
    assert task["workflow_weight_reason"].startswith("澄清阶段确认")
    assert task["clarification_basis_hash"]
    assert [r["kind"] for r in clarification.versions(conn, "T1")] == [
        "draft", "confirmed"]
    path = task_workspace.path_for("T1") / ".anvil" / "intent-brief.json"
    assert json.loads(path.read_text(encoding="utf-8"))["confirmed_by"] == "human"


def test_confirm_is_cas(conn):
    _task(conn)
    clarification.start(conn, "T1")
    clarification.save_draft(conn, "T1", _brief(), actor="cindy")
    clarification.confirm(conn, "T1", actor="human")
    with pytest.raises(ConflictError):
        clarification.confirm(conn, "T1", actor="human")


def test_skip_records_state_without_brief(conn):
    _task(conn)
    clarification.start(conn, "T1")
    state = clarification.skip(conn, "T1", actor="human", reason="需求明确")
    assert state["status"] == "skipped"
    task = tasks.get(conn, "T1")
    assert task["clarification_basis_hash"]
    assert task["workflow_weight"] is None


def test_state_flags(conn):
    _task(conn)
    state = clarification.start(conn, "T1")
    assert state["status"] == "in_progress"
    assert state["thinking"] is False
    assert state["can_skip"] is True
    assert state["can_confirm"] is False
    clarification.save_draft(conn, "T1", _brief(), actor="cindy")
    state = clarification.get_state(conn, "T1")
    assert state["ready"] is True
    assert state["can_confirm"] is True
    clarification.confirm(conn, "T1", actor="human")
    state = clarification.get_state(conn, "T1")
    assert state["status"] == "confirmed"
    assert state["can_start"] is False
    assert state["can_edit"] is True


# ---- 编辑与 stale ---------------------------------------------------------


def test_update_brief_after_confirm(conn):
    _task(conn)
    clarification.start(conn, "T1")
    clarification.save_draft(conn, "T1", _brief(), actor="cindy")
    clarification.confirm(conn, "T1", actor="human")
    state = clarification.update_brief(
        conn, "T1", _brief(goal="新目标", weight="light"), actor="human")
    assert state["status"] == "confirmed"
    assert state["brief"]["goal"] == "新目标"
    assert state["brief_version"] == 3
    task = tasks.get(conn, "T1")
    assert task["workflow_weight"] == "light"
    assert [r["kind"] for r in clarification.versions(conn, "T1")] == [
        "draft", "confirmed", "human_edit"]


def test_update_brief_blocked_by_active_planner_run(conn):
    _task(conn)
    clarification.start(conn, "T1")
    clarification.save_draft(conn, "T1", _brief(), actor="cindy")
    clarification.confirm(conn, "T1", actor="human")
    _run(conn, status="running", origin=None)
    with pytest.raises(ConflictError):
        clarification.update_brief(conn, "T1", _brief(goal="新目标"), actor="human")


def test_brief_changed_notice_is_an_actionable_todo(conn):
    """E4b: brief-changed is a reply-required todo with a persisted event."""
    from anvil.services import inbox

    _task(conn)
    _run(conn, status="running")
    run = dict(conn.execute("SELECT * FROM runs").fetchone())
    clarification.notify_brief_changed(conn, run, "简报在规划开始后已变更")

    payload = last_mention_payload(conn, "T1")
    assert_mention_intent(payload, reply_required=True, park_run=True,
                          event="run.brief_changed")

    body = collect_inbox(conn)
    item = next(i for i in body["items"] if i["kind"] == "mention"
                and i["meta"].get("event") == "run.brief_changed")
    assert item["meta"]["reply_required"] is True
    assert body["count"] >= 1


def test_mark_stale_after_task_change(conn):
    _task(conn)
    clarification.start(conn, "T1")
    clarification.save_draft(conn, "T1", _brief(), actor="cindy")
    clarification.confirm(conn, "T1", actor="human")
    # tasks.update 的材料性变更钩子会自动标 stale。
    tasks.update(conn, "T1", description="新的描述")
    state = clarification.get_state(conn, "T1")
    assert state["status"] == "stale"
    events = [r["event_type"] for r in conn.execute(
        "SELECT event_type FROM events WHERE task_id='T1'")]
    assert "clarification.stale" in events
    payload = last_mention_payload(conn, "T1")
    # E4b: stale reminder is an actionable todo (CLARIFICATION_STALE context).
    assert_mention_intent(payload, reply_required=True, park_run=True)
    body = collect_inbox(conn)
    item = next(i for i in body["items"] if i["kind"] == "mention")
    assert item["meta"]["reply_required"] is True


def test_restart_from_skipped(conn):
    _task(conn)
    clarification.start(conn, "T1")
    clarification.skip(conn, "T1", actor="human")
    state = clarification.start(conn, "T1", actor="human", reason="重新澄清")
    assert state["status"] == "in_progress"
    assert state["round"] == 0


def test_mark_stale_ignores_tags(conn):
    _task(conn)
    clarification.start(conn, "T1")
    clarification.save_draft(conn, "T1", _brief(), actor="cindy")
    clarification.confirm(conn, "T1", actor="human")
    tasks.update(conn, "T1", tags=["new-tag"])
    assert clarification.mark_stale(conn, "T1") is None
    state = clarification.get_state(conn, "T1")
    assert state["status"] == "confirmed"


def test_mark_stale_noop_when_workflow_exists(conn):
    _task(conn)
    clarification.start(conn, "T1")
    clarification.save_draft(conn, "T1", _brief(), actor="cindy")
    clarification.confirm(conn, "T1", actor="human")
    _workflow(conn)
    tasks.update(conn, "T1", description="新的描述")
    assert clarification.mark_stale(conn, "T1") is None
    state = clarification.get_state(conn, "T1")
    assert state["status"] == "confirmed"


# ---- 门禁与 clarify run ---------------------------------------------------


def test_assert_workflow_allowed(conn):
    _task(conn)
    clarification.start(conn, "T1")
    with pytest.raises(ConflictError):
        clarification.assert_workflow_allowed(conn, "T1")
    clarification.skip(conn, "T1", actor="human")
    clarification.assert_workflow_allowed(conn, "T1")


def test_confirmed_weight_overrides_draft_tree(conn):
    _task(conn)
    clarification.start(conn, "T1")
    clarification.save_draft(conn, "T1", _brief(), actor="cindy")
    clarification.confirm(
        conn, "T1", weight="light", plan_shape="flat", actor="human")
    tree = {"weight": "strict", "steps": [
        {"id": "S1", "title": "实现", "role": "dev"}]}
    out = clarification.apply_confirmed_weight(conn, "T1", tree)
    assert out["weight"] == "light"
    assert out["weight_rationale"].startswith("澄清阶段确认")
    clarification.enforce_plan_shape(conn, "T1", tree)  # flat: 允许扁平
    with pytest.raises(ConflictError):
        clarification.enforce_plan_shape(
            conn, "T1", {**tree, "loop": {"execute": {"role": "dev"}}})


def test_new_writes_reject_legacy_slices_shape(conn):
    """新写入只接受 flat/loop/auto；slices 只是历史只读值。"""
    _task(conn)
    clarification.start(conn, "T1")
    with pytest.raises(ValueError):
        clarification.save_draft(
            conn, "T1", _brief(plan_shape="slices"), actor="cindy")
    clarification.save_draft(conn, "T1", _brief(), actor="cindy")
    with pytest.raises(ValueError):
        clarification.confirm(conn, "T1", plan_shape="slices", actor="human")


def test_plan_shape_loop_is_accepted(conn):
    _task(conn)
    clarification.start(conn, "T1")
    clarification.save_draft(conn, "T1", _brief(), actor="cindy")
    state = clarification.confirm(conn, "T1", plan_shape="loop", actor="human")
    assert state["plan_shape"] == "loop"
    assert state["brief"]["plan_shape"] == "loop"


def test_legacy_slices_maps_to_loop_on_read(conn):
    """旧简报的 slices 在读取时呈现为 loop，且仍可继续规划。"""
    _task(conn)
    _confirm_legacy_brief(conn, "T1", "slices")
    state = clarification.get_state(conn, "T1")
    assert state["plan_shape"] == "loop"
    assert state["brief"]["plan_shape"] == "loop"
    assert state["ready"] is True


def test_legacy_slices_brief_requires_plan_slices_and_loop(conn):
    """旧简报仍走 plan_slices + 顶层 loop 的旧规划路径。"""
    _task(conn)
    _confirm_legacy_brief(conn, "T1", "slices")
    flat = {"steps": [{"id": "S1", "title": "实现", "role": "dev"}]}
    with pytest.raises(ConflictError):
        clarification.enforce_plan_shape(conn, "T1", flat)
    sliced = {
        "steps": [{"id": "P", "title": "切片计划", "kind": "plan_slices",
                   "role": "dev"}],
        "loop": {"execute": {"role": "dev"}},
    }
    clarification.enforce_plan_shape(conn, "T1", sliced)


def test_loop_shape_does_not_demand_legacy_structure(conn):
    """新 loop 形态不强制旧 plan_slices 结构（结构化校验留待后续）。"""
    _task(conn)
    clarification.start(conn, "T1")
    clarification.save_draft(conn, "T1", _brief(), actor="cindy")
    clarification.confirm(conn, "T1", plan_shape="loop", actor="human")
    tree = {"steps": [{"id": "L1", "title": "交付循环", "role": "dev",
                       "loop": {"kind": "delivery"}}]}
    clarification.enforce_plan_shape(conn, "T1", tree)


def test_plan_shape_auto_allows_any(conn):
    _task(conn)
    clarification.start(conn, "T1")
    clarification.save_draft(conn, "T1", _brief(), actor="cindy")
    clarification.confirm(conn, "T1", plan_shape="auto", actor="human")
    clarification.enforce_plan_shape(
        conn, "T1", {"steps": [{"id": "S1", "title": "实现", "role": "dev"}]})
    clarification.enforce_plan_shape(conn, "T1", {
        "steps": [{"id": "P", "kind": "plan_slices", "role": "dev"}],
        "loop": {"execute": {"role": "dev"}}})


def test_weight_override_only_after_confirmation(conn):
    _task(conn)
    clarification.start(conn, "T1")
    tree = {"weight": "strict"}
    out = clarification.apply_confirmed_weight(conn, "T1", tree)
    assert out["weight"] == "strict"


def test_planning_conflict_during_clarification(conn):
    _task(conn)
    clarification.start(conn, "T1")
    task = tasks.get(conn, "T1")
    conflict = tasks.planning_conflict(conn, task)
    assert conflict and "clarified" in conflict


def test_start_clarify_run_prompt_and_round(conn, tmp_path):
    _task(conn)
    clarification.start(conn, "T1")
    run = clarification.start_clarify_run(
        conn, str(tmp_path / "c.db"), None, "T1", "cindy")
    assert run["origin"] == "clarify"
    assert run["prompt"].startswith("[anvil:clarify]")
    assert "规划前澄清" in run["prompt"]
    assert "[anvil:plan]" not in run["prompt"]
    # run 本身不消耗轮次；只有 Cindy 发出结构化问题时才推进。
    assert tasks.get(conn, "T1")["clarification_round"] == 0
    assert clarification.get_state(conn, "T1")["thinking"] is True

    run2 = clarification.start_clarify_run(
        conn, str(tmp_path / "c.db"), None, "T1", "cindy",
        human_message="补充：必须支持 SSO", replace_active=True)
    assert "human 本轮回复" in run2["prompt"]
    assert "补充：必须支持 SSO" in run2["prompt"]
    assert "请回答这一题" in run2["prompt"]
    assert "最终确认不计轮" in run2["prompt"]
    assert tasks.get(conn, "T1")["clarification_round"] == 0


def test_question_batches_count_as_rounds_by_default(conn):
    """默认只统计带合法 anvil-questions 的问题批次；确认/进度 mention 不计轮。"""
    _task(conn)
    clarification.start(conn, "T1")
    marker = _VALID_BATCH
    tasks.mention(conn, "T1", "cindy", "human", "没有结构化问题")
    assert clarification.get_state(conn, "T1")["round"] == 0
    # human 主动发言/追问，即使正文提到问题块，也不计数。
    tasks.mention(conn, "T1", "human", "cindy", marker)
    assert clarification.get_state(conn, "T1")["round"] == 0
    tasks.mention(conn, "T1", "cindy", "human", marker)
    assert clarification.get_state(conn, "T1")["round"] == 1
    # 最终确认/普通进度 mention 不消耗问题预算。
    tasks.mention(conn, "T1", "cindy", "human", "请点击「确认规划」")
    assert clarification.get_state(conn, "T1")["round"] == 1
    assert tasks.get(conn, "T1")["clarification_round"] == 1


def test_same_turn_question_batches_count_once(conn):
    """同一回合（同一 run）的多个问题块按最近序号去重，只计一轮。"""
    _task(conn)
    clarification.start(conn, "T1")
    marker = _VALID_BATCH
    tasks.mention(conn, "T1", "cindy", "human", marker, run_id="run-A")
    tasks.mention(conn, "T1", "cindy", "human", marker, run_id="run-A")
    assert clarification.get_state(conn, "T1")["round"] == 1
    tasks.mention(conn, "T1", "cindy", "human", marker, run_id="run-B")
    assert clarification.get_state(conn, "T1")["round"] == 2


def test_switch_on_restores_any_mention_counting(conn, monkeypatch):
    """打开回滚开关后恢复旧规则：任意 planner→human mention 计轮。"""
    monkeypatch.setattr(config, "CLARIFY_ROUNDS_ANY_MENTION", True)
    _task(conn)
    clarification.start(conn, "T1")
    marker = _VALID_BATCH
    tasks.mention(conn, "T1", "cindy", "human", "没有结构化问题")
    assert clarification.get_state(conn, "T1")["round"] == 1
    tasks.mention(conn, "T1", "cindy", "human", marker)
    assert clarification.get_state(conn, "T1")["round"] == 2


def test_round_counting_uses_shared_question_block_parser(conn):
    """Only a renderable question batch counts as a round.

    Malformed JSON, an empty question list, and a non-empty list whose
    questions all fail to render (e.g. missing options) are all invalid: no
    round, but a diagnostic/system note is kept so the problem is visible.
    """
    _task(conn)
    clarification.start(conn, "T1")
    valid = _VALID_BATCH
    malformed = "```anvil-questions\n{不是 JSON}\n```"
    empty = "```anvil-questions\n{\"questions\":[]}\n```"
    optionless = "```anvil-questions\n{\"questions\":[{\"text\":\"范围？\"}]}\n```"

    tasks.mention(conn, "T1", "cindy", "human", malformed, run_id="r-bad")
    tasks.mention(conn, "T1", "cindy", "human", empty, run_id="r-empty")
    assert clarification.get_state(conn, "T1")["round"] == 0
    tasks.mention(conn, "T1", "cindy", "human", optionless,
                  run_id="r-optionless")
    assert clarification.get_state(conn, "T1")["round"] == 0
    assert _ledger(conn)["rounds"] == []
    tasks.mention(conn, "T1", "cindy", "human", valid, run_id="r-valid")
    assert clarification.get_state(conn, "T1")["round"] == 1

    # The shared parser distinguishes "no block" from "invalid block"; a
    # non-empty but unrenderable list is invalid, not a count-able batch.
    assert brief_session._question_block_questions(malformed) is None
    assert brief_session._question_block_questions(empty) is None
    assert brief_session._question_block_questions(optionless) is None
    assert brief_session._has_malformed_question_block(malformed) is True
    assert brief_session._has_malformed_question_block(empty) is True
    assert brief_session._has_malformed_question_block(optionless) is True


def test_malformed_question_block_warns_without_counting(conn):
    """格式错误的问题块不计轮，仍追加一条系统提醒说明未计入。"""
    _task(conn)
    clarification.start(conn, "T1")
    malformed = "```anvil-questions\n{这条不是合法 JSON}\n```"
    tasks.mention(conn, "T1", "cindy", "human", malformed)
    round_no = clarification.record_question_round(
        conn, "T1", actor="cindy", message=malformed)
    assert round_no == 0
    bodies = [str((a["payload"] or {}).get("body") or "")
              for a in tasks.list_activities(conn, "T1")
              if a["kind"] == "comment" and not a["role_slug"]]
    assert any("问题块" in body for body in bodies)
    note = next(body for body in bodies if "问题块" in body)
    assert "未计入澄清轮次" in note
    assert "仍计入澄清轮次" not in note


def test_malformed_question_block_note_reflects_rollback_mode(conn, monkeypatch):
    """回滚模式下任意 mention 计轮，提醒应说明本轮仍被计入。"""
    monkeypatch.setattr(config, "CLARIFY_ROUNDS_ANY_MENTION", True)
    _task(conn)
    clarification.start(conn, "T1")
    malformed = "```anvil-questions\n{这条不是合法 JSON}\n```"
    tasks.mention(conn, "T1", "cindy", "human", malformed)
    round_no = clarification.record_question_round(
        conn, "T1", actor="cindy", message=malformed)
    assert round_no == 1
    bodies = [str((a["payload"] or {}).get("body") or "")
              for a in tasks.list_activities(conn, "T1")
              if a["kind"] == "comment" and not a["role_slug"]]
    note = next(body for body in bodies if "问题块" in body)
    assert "本轮仍计入澄清轮次" in note
    assert "未计入澄清轮次" not in note


def test_start_clarify_run_must_conclude(conn, tmp_path):
    _task(conn)
    clarification.start(conn, "T1")
    marker = _VALID_BATCH
    for _ in range(9):
        tasks.mention(conn, "T1", "cindy", "human", marker)
    run = clarification.start_clarify_run(
        conn, str(tmp_path / "c.db"), None, "T1", "cindy")
    assert "must_conclude：false" in run["prompt"]
    assert "已消耗的澄清轮次：9/10" in run["prompt"]

    tasks.mention(conn, "T1", "cindy", "human", marker)
    run = clarification.start_clarify_run(
        conn, str(tmp_path / "c.db"), None, "T1", "cindy")
    assert "must_conclude：true" in run["prompt"]
    assert "已达 grill 问题上限" in run["prompt"]
    assert "若系统注入的当前问题状态仍有阻塞性问题（blocking）" in run["prompt"]
    assert "[阻塞]" not in run["prompt"]


def test_clarify_max_rounds_defaults_to_ten(conn):
    """#371: without env override the round budget stays at the legacy 10."""
    assert config.CLARIFY_MAX_ROUNDS == 10
    _task(conn)
    clarification.start(conn, "T1")
    assert clarification.get_state(conn, "T1")["max_rounds"] == 10


def test_clarify_max_rounds_is_configurable(conn, tmp_path, monkeypatch):
    """#371: the configured budget drives state and the final-round draft."""
    monkeypatch.setattr(config, "CLARIFY_MAX_ROUNDS", 6)
    _task(conn)
    clarification.start(conn, "T1")

    assert clarification.get_state(conn, "T1")["max_rounds"] == 6

    for _ in range(5):
        tasks.mention(conn, "T1", "cindy", "human", _VALID_BATCH)
    run = clarification.start_clarify_run(
        conn, str(tmp_path / "c.db"), None, "T1", "cindy")
    assert "已消耗的澄清轮次：5/6" in run["prompt"]
    assert "must_conclude：false" in run["prompt"]

    # The configured maximum is still the last round that must produce a
    # complete draft (must_conclude), not a truncated 10th.
    tasks.mention(conn, "T1", "cindy", "human", _VALID_BATCH)
    run = clarification.start_clarify_run(
        conn, str(tmp_path / "c.db"), None, "T1", "cindy")
    assert "已消耗的澄清轮次：6/6" in run["prompt"]
    assert "must_conclude：true" in run["prompt"]
    assert "已达 grill 问题上限" in run["prompt"]


def test_thinking_stops_when_waiting_for_human(conn, tmp_path):
    _task(conn)
    clarification.start(conn, "T1")
    run = clarification.start_clarify_run(
        conn, str(tmp_path / "c.db"), None, "T1", "cindy")
    conn.execute("UPDATE runs SET status='running' WHERE id=?", (run["id"],))
    conn.commit()
    assert clarification.get_state(conn, "T1")["thinking"] is True

    tasks.mention(conn, "T1", "cindy", "human", "请确认任务简报",
                  need_reply=True)
    state = clarification.get_state(conn, "T1")
    assert state["waiting_for_human"] is True
    assert state["thinking"] is False


def test_clarify_protocol_has_structured_questions():
    from anvil.graph import render
    protocol = render.CLARIFY_PROTOCOL
    assert "anvil-questions" in protocol
    assert '"recommend"' in protocol
    assert "2–4" in protocol
    assert "文字回答" in protocol
    assert "Roster 为空不是阻塞项" in protocol
    assert "Meeple/能力需求" in protocol
    assert "工作流模板页调整绑定" in protocol
    assert "投入角色 base" in protocol


def test_clarify_protocol_describes_lifecycle_fields_resolve_and_injected_state():
    from anvil.graph import render
    protocol = render.CLARIFY_PROTOCOL
    for needle in (
            '"dimension"', '"blocking"', "delivery_basis", "true_intent",
            "folded_into", "--resolve", "anvil task clarify",
            "系统注入", "当前问题状态"):
        assert needle in protocol, needle
    # Text-prefix state rules and model-driven accept reminders are gone (#461).
    for legacy in ("[阻塞]", "[已接受]", "无前缀按 legacy", "提醒 human 在简报卡"):
        assert legacy not in protocol, legacy


# ---- 阻塞性开放问题（v1.80.6） -------------------------------------------


def test_blocking_open_question_allows_draft_but_rejects_confirm(conn):
    _task(conn)
    clarification.start(conn, "T1")
    brief = _brief(open_questions=["[阻塞] 证据不足时任务算完成吗？"])
    clarification.save_draft(conn, "T1", brief, actor="cindy")
    state = clarification.get_state(conn, "T1")
    assert state["blocking_open_questions"] == ["证据不足时任务算完成吗？"]
    assert [q["status"] for q in state["questions"]["blocking"]] == ["blocking"]
    assert state["ready"] is True
    assert state["can_confirm"] is False
    assert state["gate"]["reasons"][0]["code"] == "blocking_questions"
    with pytest.raises(ValueError, match="阻塞性开放问题"):
        clarification.confirm(
            conn, "T1", actor="human", accept_open=True)

    # 仅从草稿文本删除不能关闭阻塞项；必须由命令收束。
    clarification.save_draft(
        conn, "T1", _brief(acceptance=["报告区分已有证据与无法判断事项"]),
        actor="cindy")
    still = clarification.get_state(conn, "T1")
    assert still["blocking_open_questions"] == ["证据不足时任务算完成吗？"]
    assert still["can_confirm"] is False

    blocking_id = still["questions"]["blocking"][0]["id"]
    brief_session.resolve_question(
        conn, "T1", blocking_id, folded_into="acceptance", actor="human")
    state = clarification.confirm(conn, "T1", actor="human")
    assert state["status"] == "confirmed"
    assert state["blocking_open_questions"] == []
    assert [q["folded_into"] for q in state["questions"]["resolved"]] == [
        "acceptance"]


def test_model_accepted_prefix_is_not_human_acceptance(conn):
    _task(conn)
    clarification.start(conn, "T1")
    clarification.save_draft(
        conn, "T1", _brief(open_questions=[
            "[已接受] 旧浏览器不覆盖", "legacy 未标记"]), actor="cindy")
    before = clarification.get_state(conn, "T1")
    assert before["accepted_open_questions"] == []
    assert [q["text"] for q in before["questions"]["open"]] == [
        "旧浏览器不覆盖", "legacy 未标记"]
    assert all(q["decided_by"] is None for q in before["questions"]["open"])
    # Open-only confirmation stays reachable (confirm will atomically accept),
    # while the unaccepted reason remains visible.
    assert before["can_confirm"] is True
    assert [r["code"] for r in before["gate"]["reasons"]] == [
        "unaccepted_questions"]
    with pytest.raises(ValueError):
        clarification.confirm(conn, "T1", actor="human")
    state = clarification.confirm(
        conn, "T1", actor="human", accept_open=True)
    assert state["status"] == "confirmed"
    assert state["accepted_open_questions"] == [
        "旧浏览器不覆盖", "legacy 未标记"]
    assert state["legacy_open_questions"] == []
    assert all(q["decided_by"] == "human"
               for q in state["questions"]["accepted"])


def test_update_brief_rejects_blocking_open_question(conn):
    _task(conn)
    clarification.start(conn, "T1")
    clarification.save_draft(conn, "T1", _brief(), actor="cindy")
    clarification.confirm(conn, "T1", actor="human")
    with pytest.raises(ValueError, match="阻塞性开放问题"):
        clarification.update_brief(
            conn, "T1", _brief(open_questions=["[阻塞] 新发现的风险"]),
            actor="human")


def test_skip_does_not_approve_unresolved_open_questions(conn):
    _task(conn)
    clarification.start(conn, "T1")
    clarification.save_draft(
        conn, "T1", _brief(open_questions=["[阻塞] 未决"]), actor="cindy")
    state = clarification.skip(conn, "T1", actor="human")
    assert state["status"] == "skipped"
    assert state["blocking_open_questions"] == ["未决"]
    assert clarification.confirmed_brief(conn, "T1") is None
    audit = conn.execute(
        "SELECT payload_json FROM events WHERE task_id='T1' "
        "AND event_type='clarification.skipped' "
        "ORDER BY id DESC LIMIT 1").fetchone()
    payload = json.loads(audit["payload_json"])
    assert payload["unresolved_not_approved"] is True
    assert payload["open_questions"] == ["未决"]


def test_skip_without_open_questions_marks_nothing_unresolved(conn):
    """没有开放问题时，跳过审计不应声称存在未批准事项。"""
    _task(conn)
    clarification.start(conn, "T1")
    state = clarification.skip(conn, "T1", actor="human", reason="需求明确")
    assert state["status"] == "skipped"
    audit = conn.execute(
        "SELECT payload_json FROM events WHERE task_id='T1' "
        "AND event_type='clarification.skipped' "
        "ORDER BY id DESC LIMIT 1").fetchone()
    payload = json.loads(audit["payload_json"])
    assert payload["unresolved_not_approved"] is False
    assert payload["open_questions"] == []


def test_open_question_marker_prefers_blocking_when_both_appear():
    assert clarification.open_question_marker("[阻塞] 未决") == "blocking"
    assert clarification.open_question_marker("[已接受][阻塞] 冲突") == "blocking"
    assert clarification.open_question_marker("  [已接受] 旧格式") == "accepted"
    assert clarification.open_question_marker("legacy") == "legacy"


# ---- #348 Clarification Ledger：问题批次与轮次 ------------------------------

_LEDGER_MARKER = (
    "```anvil-questions\n"
    '{"questions":[{"id":"scope","text":"范围？","dimension":"constraints",'
    '"blocking":false,'
    '"options":[{"key":"A","text":"甲"},{"key":"B","text":"乙"}],'
    '"recommend":"A","why":"先定边界"}]}\n'
    "```")


def _ledger(conn, tid: str = "T1") -> dict:
    return clarification.read_ledger(conn, tid)


def test_valid_question_batch_records_one_round_and_questions(conn):
    _task(conn)
    clarification.start(conn, "T1")
    tasks.mention(conn, "T1", "cindy", "human", _LEDGER_MARKER, run_id="run-1")

    ledger = _ledger(conn)
    assert ledger["summary"]["rounds"] == 1
    assert ledger["summary"]["has_records"] is True
    assert len(ledger["rounds"]) == 1
    round_ = ledger["rounds"][0]
    assert round_["round"] == 1
    assert round_["run_id"] == "run-1"
    assert round_["questions"] == [{
        "question_id": "scope",
        "ordinal": 1,
        "text": "范围？",
        "dimension": "constraints",
        "blocking": False,
        "options": [{"key": "A", "text": "甲"}, {"key": "B", "text": "乙"}],
        "recommended": "A",
        "why": "先定边界",
        # #349：读模型为每题附带已关联回答（未回答时为 None）。
        "answer": None,
    }]
    # Clarification state carries the lightweight summary.
    assert clarification.get_state(conn, "T1")["ledger"]["rounds"] == 1


def test_duplicate_batch_delivery_is_idempotent(conn):
    """同一 run 的重复投递只记录一轮，不新增第二行。"""
    _task(conn)
    clarification.start(conn, "T1")
    tasks.mention(conn, "T1", "cindy", "human", _LEDGER_MARKER, run_id="run-1")
    tasks.mention(conn, "T1", "cindy", "human", _LEDGER_MARKER, run_id="run-1")

    ledger = _ledger(conn)
    assert len(ledger["rounds"]) == 1
    assert ledger["summary"]["rounds"] == 1
    assert ledger["summary"]["questions"] == 1
    assert clarification.get_state(conn, "T1")["round"] == 1


def test_malformed_question_block_records_no_round_but_keeps_diagnostic(conn):
    _task(conn)
    clarification.start(conn, "T1")
    malformed = "```anvil-questions\n{不是合法 JSON}\n```"
    tasks.mention(conn, "T1", "cindy", "human", malformed, run_id="run-bad")

    ledger = _ledger(conn)
    assert ledger["summary"]["has_records"] is False
    assert ledger["rounds"] == []
    assert clarification.get_state(conn, "T1")["round"] == 0
    bodies = [str((a["payload"] or {}).get("body") or "")
              for a in tasks.list_activities(conn, "T1")
              if a["kind"] == "comment" and not a["role_slug"]]
    assert any("问题块" in body and "未计入澄清轮次" in body
               for body in bodies)


def test_ledger_failure_rolls_back_mention(conn, monkeypatch):
    """ledger 写入失败时 mention 事务整体回滚，不出现静默漂移。"""
    _task(conn)
    clarification.start(conn, "T1")

    def _boom(*args, **kwargs):
        raise RuntimeError("ledger write failed")

    from anvil.services import clarification_ledger
    monkeypatch.setattr(clarification_ledger, "record_round", _boom)
    with pytest.raises(RuntimeError):
        tasks.mention(
            conn, "T1", "cindy", "human", _LEDGER_MARKER, run_id="run-x")
    conn.rollback()
    count = conn.execute(
        "SELECT COUNT(*) AS n FROM activities WHERE task_id='T1' "
        "AND kind='mention'").fetchone()["n"]
    assert count == 0


def test_round_projection_rolls_back_with_the_mention(conn, monkeypatch):
    """The mention transaction owns the commit: a later failure rolls back the
    staged round projection and ledger rows with the mention."""
    _task(conn)
    clarification.start(conn, "T1")
    original = clarification.record_question_round

    def _fail_after_round(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("failure after round projection")

    monkeypatch.setattr(
        clarification, "record_question_round", _fail_after_round)
    with pytest.raises(RuntimeError):
        tasks.mention(
            conn, "T1", "cindy", "human", _LEDGER_MARKER, run_id="run-x")
    conn.rollback()
    mention_count = conn.execute(
        "SELECT COUNT(*) AS n FROM activities WHERE task_id='T1' "
        "AND kind='mention'").fetchone()["n"]
    assert mention_count == 0
    projection = conn.execute(
        "SELECT clarification_round FROM tasks WHERE id='T1'").fetchone()
    assert projection["clarification_round"] == 0
    round_count = conn.execute(
        "SELECT COUNT(*) AS n FROM clarification_rounds WHERE task_id='T1'"
    ).fetchone()["n"]
    assert round_count == 0


def test_mention_owner_persists_the_round_projection(conn):
    """The owning mention caller commits the staged projection exactly once."""
    _task(conn)
    clarification.start(conn, "T1")
    tasks.mention(conn, "T1", "cindy", "human", _LEDGER_MARKER, run_id="run-1")
    conn.rollback()  # the mention caller already committed
    projection = conn.execute(
        "SELECT clarification_round FROM tasks WHERE id='T1'").fetchone()
    assert projection["clarification_round"] == 1
    round_count = conn.execute(
        "SELECT COUNT(*) AS n FROM clarification_rounds WHERE task_id='T1'"
    ).fetchone()["n"]
    assert round_count == 1


def test_recorded_round_count_is_authoritative_for_must_conclude(conn, tmp_path):
    """有记录时轮次以 ledger 为准，不再看聊天里的派生轮次。"""
    from anvil.services import clarification_ledger
    _task(conn)
    clarification.start(conn, "T1")
    questions = [{"text": "范围？", "dimension": "goal", "blocking": False}]
    for i in range(1, 10):
        clarification_ledger.record_round(
            conn, "T1", questions=questions, run_id=f"seed-{i}")
    conn.commit()
    state = clarification.get_state(conn, "T1")
    assert state["round"] == 9
    run = clarification.start_clarify_run(
        conn, str(tmp_path / "c.db"), None, "T1", "cindy")
    assert "must_conclude：false" in run["prompt"]
    assert "已消耗的澄清轮次：9/10" in run["prompt"]

    clarification_ledger.record_round(
        conn, "T1", questions=questions, run_id="seed-10")
    conn.commit()
    run = clarification.start_clarify_run(
        conn, str(tmp_path / "c.db"), None, "T1", "cindy")
    assert "must_conclude：true" in run["prompt"]


def test_tasks_without_records_fall_back_to_derived_count(conn):
    """没有 ledger 记录的历史任务继续使用旧派生轮次。"""
    from anvil.services import ledger as ledger_service
    _task(conn)
    clarification.start(conn, "T1")
    for i in range(2):
        ledger_service.emit_activity(
            conn, kind="mention", task_id="T1", role_slug="cindy",
            run_id=f"legacy-{i}",
            payload={"target": "human", "message": _LEDGER_MARKER})
    conn.commit()

    assert _ledger(conn)["summary"]["has_records"] is False
    assert clarification.get_state(conn, "T1")["round"] == 2


# ---- #349 结构化回答：选择归因、未回答与 unlinked ---------------------------

_LEDGER_TWO = (
    "```anvil-questions\n"
    '{"questions":['
    '{"id":"scope","text":"范围？","dimension":"constraints","blocking":false,'
    '"options":[{"key":"A","text":"甲"},{"key":"B","text":"乙"}],'
    '"recommend":"A","why":"先定边界"},'
    '{"id":"stack","text":"技术栈？","dimension":"acceptance",'
    '"blocking":false,'
    '"options":[{"key":"C","text":"丙"},{"key":"D","text":"丁"}],'
    '"recommend":"C"}'
    "]}\n```")


def _ask(conn, message: str = _LEDGER_MARKER, run_id: str = "run-1") -> None:
    tasks.mention(conn, "T1", "cindy", "human", message, run_id=run_id)


def _answer(conn, message: str = "回答", **kwargs) -> None:
    tasks.mention(conn, "T1", "human", "cindy", message, **kwargs)


_LIFECYCLE_BLOCK = (
    "```anvil-questions\n"
    '{"questions":['
    '{"id":"scope","text":"范围？","dimension":"constraints",'
    '"blocking":true,"options":[{"key":"A","text":"甲"},'
    '{"key":"B","text":"乙"}],"recommend":"A","why":"先定边界"},'
    '{"id":"style","text":"风格？","dimension":"non_goals",'
    '"blocking":false,"options":[{"key":"C","text":"丙"},'
    '{"key":"D","text":"丁"}],"recommend":"C"}'
    "]}\n```")


def test_lifecycle_question_block_persists_dimension_and_blocking(conn):
    _task(conn)
    clarification.start(conn, "T1")
    _ask(conn, _LIFECYCLE_BLOCK, run_id="run-life")

    ledger = _ledger(conn)
    assert ledger["summary"]["rounds"] == 1
    first, second = ledger["rounds"][0]["questions"]
    assert first["dimension"] == "constraints"
    assert first["blocking"] is True
    assert second["dimension"] == "non_goals"
    assert second["blocking"] is False

    state = clarification.get_state(conn, "T1")
    assert [q["id"] for q in state["questions"]["blocking"]] == ["scope"]
    assert [q["id"] for q in state["questions"]["open"]] == ["style"]
    assert state["questions"]["blocking"][0]["dimension"] == "constraints"
    assert state["questions"]["open"][0]["dimension"] == "non_goals"


@pytest.mark.parametrize("bad_question, needle", [
    ({"id": "q1", "text": "范围？", "blocking": True,
      "options": [{"key": "A", "text": "甲"}, {"key": "B", "text": "乙"}]},
     "dimension"),
    ({"id": "q1", "text": "范围？", "dimension": "other", "blocking": True,
      "options": [{"key": "A", "text": "甲"}, {"key": "B", "text": "乙"}]},
     "dimension"),
    ({"id": "q1", "text": "范围？", "dimension": "mystery", "blocking": False,
      "options": [{"key": "A", "text": "甲"}, {"key": "B", "text": "乙"}]},
     "dimension"),
    ({"id": "q1", "text": "范围？", "dimension": "goal",
      "options": [{"key": "A", "text": "甲"}, {"key": "B", "text": "乙"}]},
     "blocking"),
    ({"id": "q1", "text": "范围？", "dimension": "goal", "blocking": "yes",
      "options": [{"key": "A", "text": "甲"}, {"key": "B", "text": "乙"}]},
     "blocking"),
])
def test_invalid_lifecycle_question_block_is_rejected_with_diagnostic(
        conn, bad_question, needle):
    _task(conn)
    clarification.start(conn, "T1")
    message = "```anvil-questions\n" + json.dumps(
        {"questions": [bad_question]}, ensure_ascii=False) + "\n```"
    _ask(conn, message, run_id="run-bad-life")

    assert _ledger(conn)["rounds"] == []
    assert clarification.get_state(conn, "T1")["round"] == 0
    assert clarification.get_state(conn, "T1")["questions"]["blocking"] == []
    assert clarification.get_state(conn, "T1")["questions"]["open"] == []
    payloads = [a["payload"] or {} for a in tasks.list_activities(conn, "T1")
                if a["kind"] == "mention"]
    assert payloads and payloads[-1]["invalid_question"]
    assert needle in payloads[-1]["invalid_question"]
    bodies = [str((a["payload"] or {}).get("body") or "")
              for a in tasks.list_activities(conn, "T1")
              if a["kind"] == "comment" and not a["role_slug"]]
    note = next(body for body in bodies if "问题块" in body)
    assert "未计入澄清轮次" in note
    assert needle in note


def test_propose_questions_requires_lifecycle_metadata(conn):
    _task(conn)
    brief_session.start(conn, "T1", actor="human")
    with pytest.raises(ValueError, match="dimension"):
        brief_session.propose_questions(
            conn, "T1",
            [{"id": "q1", "text": "问题", "blocking": True,
              "options": [{"key": "A", "text": "甲"},
                          {"key": "B", "text": "乙"}]}],
            actor="cindy")
    with pytest.raises(ValueError, match="blocking"):
        brief_session.propose_questions(
            conn, "T1",
            [{"id": "q1", "text": "问题", "dimension": "goal",
              "options": [{"key": "A", "text": "甲"},
                          {"key": "B", "text": "乙"}]}],
            actor="cindy")
    state = brief_session.propose_questions(
        conn, "T1",
        [{"id": "q1", "text": "问题", "dimension": "risks",
          "blocking": False,
          "options": [{"key": "A", "text": "甲"},
                      {"key": "B", "text": "乙"}]}],
        actor="cindy")
    record = state["questions"]["open"][0]
    assert record["id"] == "q1"
    assert record["dimension"] == "risks"
    assert record["blocking"] is False


def test_structured_answer_records_choice_and_acceptance(conn):
    _task(conn)
    clarification.start(conn, "T1")
    _ask(conn)
    _answer(conn, answers=[{"question_id": "scope", "option": "A"}])

    ledger = _ledger(conn)
    summary = ledger["summary"]
    assert summary["answered"] == 1
    assert summary["unanswered"] == 0
    assert summary["unlinked"] == 0
    assert summary["recommended_questions"] == 1
    assert summary["recommendations_answered"] == 1
    assert summary["recommendations_accepted"] == 1
    [question] = ledger["rounds"][0]["questions"]
    assert question["answer"] == {
        "question_id": "scope",
        "chosen_option": "A",
        "free_text": None,
        "accepted_recommendation": True,
        "unlinked": False,
        "source_activity_id": question["answer"]["source_activity_id"],
        "created_at": question["answer"]["created_at"],
    }


def test_partial_answers_leave_unselected_question_unanswered(conn):
    _task(conn)
    clarification.start(conn, "T1")
    _ask(conn, _LEDGER_TWO)
    # 只回答第一题，且选择非推荐项 B。
    _answer(conn, answers=[{"question_id": "scope", "option": "B"}])

    ledger = _ledger(conn)
    summary = ledger["summary"]
    assert summary["questions"] == 2
    assert summary["answered"] == 1
    assert summary["unanswered"] == 1
    assert summary["recommendations_answered"] == 1
    assert summary["recommendations_accepted"] == 0
    first, second = ledger["rounds"][0]["questions"]
    assert first["answer"]["chosen_option"] == "B"
    assert first["answer"]["accepted_recommendation"] is False
    # 未选中的题绝不默认成“接受推荐”。
    assert second["answer"] is None
    assert second["recommended"] == "C"


def test_free_text_only_answer_is_unlinked_not_guessed(conn):
    _task(conn)
    clarification.start(conn, "T1")
    _ask(conn)
    _answer(conn, "我觉得用 PostgreSQL，范围先按最小可用来")

    ledger = _ledger(conn)
    summary = ledger["summary"]
    assert summary["answered"] == 0
    assert summary["unanswered"] == 1
    assert summary["unlinked"] == 1
    assert ledger["rounds"][0]["questions"][0]["answer"] is None
    [unlinked] = ledger["rounds"][0]["unlinked_answers"]
    assert unlinked["unlinked"] is True
    assert "PostgreSQL" in unlinked["free_text"]


def test_unknown_question_id_is_marked_unlinked(conn):
    _task(conn)
    clarification.start(conn, "T1")
    _ask(conn)
    _answer(conn, answers=[
        {"question_id": "does-not-exist", "option": "A", "text": "补充"}])

    ledger = _ledger(conn)
    assert ledger["summary"]["answered"] == 0
    assert ledger["summary"]["unlinked"] == 1
    assert ledger["rounds"][0]["questions"][0]["answer"] is None


def test_duplicate_answer_delivery_is_idempotent(conn):
    """同一来源消息重复投递只记一条回答。"""
    from anvil.services import clarification_ledger
    _task(conn)
    clarification.start(conn, "T1")
    _ask(conn)
    for _ in range(2):
        result = clarification_ledger.record_answers(
            conn, "T1",
            answers=[{"question_id": "scope", "option": "A"}],
            source_activity_id=999)
    conn.commit()
    assert result["recorded"] == 0
    ledger = _ledger(conn)
    assert ledger["summary"]["answered"] == 1
    # 仍只有一行已关联回答。
    count = conn.execute(
        "SELECT COUNT(*) AS n FROM clarification_answers WHERE task_id='T1'"
    ).fetchone()["n"]
    assert count == 1


def test_reanswering_same_question_uses_latest_and_does_not_double_count(conn):
    """同一题重答：只算一次，采纳/拒绝以最近一次回答为口径。"""
    _task(conn)
    clarification.start(conn, "T1")
    _ask(conn)  # scope，推荐 A
    _answer(conn, answers=[{"question_id": "scope", "option": "A"}])  # 采纳
    _answer(conn, answers=[{"question_id": "scope", "option": "B"}])  # 改选，拒绝

    ledger = _ledger(conn)
    summary = ledger["summary"]
    assert summary["answered"] == 1
    assert summary["unanswered"] == 0
    assert summary["recommendations_answered"] == 1
    assert summary["recommendations_accepted"] == 0
    assert summary["recommendations_declined"] == 1
    assert ledger["metrics"]["recommended"]["acceptance_rate"] == 0.0
    [question] = ledger["rounds"][0]["questions"]
    assert question["answer"]["chosen_option"] == "B"
    assert question["answer"]["accepted_recommendation"] is False


def test_answer_to_earlier_round_links_to_that_round(conn):
    """结构化回答指向较早轮次的题时，挂到该轮，而不是最新轮/ unlinked。"""
    _task(conn)
    clarification.start(conn, "T1")
    _ask(conn, run_id="run-1")  # 第 1 轮：scope
    later = (
        "```anvil-questions\n"
        '{"questions":[{"id":"later","text":"后来？","dimension":"risks",'
        '"blocking":false,'
        '"options":[{"key":"C","text":"丙"},{"key":"D","text":"丁"}],'
        '"recommend":"C"}]}\n```')
    _ask(conn, later, run_id="run-2")  # 第 2 轮：later
    _answer(conn, answers=[{"question_id": "scope", "option": "A"}])

    ledger = _ledger(conn)
    first, second = ledger["rounds"]
    assert first["questions"][0]["answer"]["chosen_option"] == "A"
    assert second["questions"][0]["answer"] is None
    assert ledger["summary"]["answered"] == 1
    assert ledger["summary"]["unlinked"] == 0


def test_restart_keeps_new_answers_and_deltas_out_of_previous_cycle(conn):
    """重新开始澄清后，旧周期最后一轮不再接收新周期的回答/简报变化。"""
    _task(conn)
    clarification.start(conn, "T1")
    _ask(conn)  # 旧周期第 1 轮
    clarification.start(conn, "T1")  # 重新开始：新的 clarification.started

    # 新周期还没有问题轮次：回答不能挂到旧轮；草稿差异保持未归属。
    _answer(conn, answers=[{"question_id": "scope", "option": "A"}])
    clarification.save_draft(conn, "T1", {"goal": "实现登录"})

    ledger = _ledger(conn)
    [old_round] = ledger["rounds"]
    assert old_round["questions"][0]["answer"] is None
    assert old_round["brief_changes"] == []
    assert {c["field"] for c in ledger["unattached_brief_changes"]} == {"goal"}
    assert ledger["summary"]["answered"] == 0


def test_non_planner_question_block_does_not_create_round(conn):
    """非 planner/onboarding 角色的合法问题块不建权威轮次。"""
    _task(conn)
    clarification.start(conn, "T1")
    tasks.mention(conn, "T1", "coder", "human", _VALID_BATCH, run_id="run-x")

    ledger = _ledger(conn)
    assert ledger["rounds"] == []
    assert ledger["summary"]["has_records"] is False
    assert clarification.get_state(conn, "T1")["round"] == 0


def test_free_text_supplement_with_structured_choice(conn):
    """有结构化选择时，补充文本单独记 unlinked，不摊派给某题。"""
    _task(conn)
    clarification.start(conn, "T1")
    _ask(conn)
    _answer(conn, answers=[{"question_id": "scope", "option": "A"}],
            free_text="另外注意多租户隔离")

    ledger = _ledger(conn)
    assert ledger["summary"]["answered"] == 1
    assert ledger["summary"]["unlinked"] == 1
    [unlinked] = ledger["rounds"][0]["unlinked_answers"]
    assert unlinked["free_text"] == "另外注意多租户隔离"


# ---- #352 维度覆盖与 strict 未覆盖警告 -------------------------------------

_DIMENSION_QUESTIONS = (
    "```anvil-questions\n"
    '{"questions":['
    '{"id":"goal-q","text":"目标？","dimension":"goal","blocking":false,'
    '"options":[{"key":"A","text":"甲"},{"key":"B","text":"乙"}],"recommend":"A"},'
    '{"id":"con-q","text":"约束？","dimension":"constraints","blocking":false,'
    '"options":[{"key":"C","text":"丙"},{"key":"D","text":"丁"}],"recommend":"C"},'
    '{"id":"risk-q","text":"风险？","dimension":"risks","blocking":false,'
    '"options":[{"key":"E","text":"戊"},{"key":"F","text":"己"}],"recommend":"E"}'
    "]}\n```")


def test_answered_questions_yield_dimension_coverage_without_unanswered(conn):
    """覆盖度只来自已回答题；未回答的题不计入。"""
    _task(conn)
    clarification.start(conn, "T1")
    _ask(conn, _DIMENSION_QUESTIONS)
    _answer(conn, answers=[
        {"question_id": "goal-q", "option": "A"},
        {"question_id": "con-q", "option": "C"},
    ])

    summary = _ledger(conn)["summary"]
    assert summary["covered_dimensions"] == ["goal", "constraints"]


def test_unanswered_question_does_not_add_coverage(conn):
    _task(conn)
    clarification.start(conn, "T1")
    _ask(conn, _DIMENSION_QUESTIONS)

    summary = _ledger(conn)["summary"]
    assert summary["covered_dimensions"] == []


def test_unknown_dimension_is_rejected_not_recorded_as_other(conn):
    _task(conn)
    clarification.start(conn, "T1")
    mystery = (
        "```anvil-questions\n"
        '{"questions":[{"id":"mystery","text":"这是什么？","dimension":"mystery",'
        '"blocking":false,'
        '"options":[{"key":"A","text":"甲"},{"key":"B","text":"乙"}],'
        '"recommend":"A"}]}\n```')
    _ask(conn, mystery)
    _answer(conn, answers=[{"question_id": "mystery", "option": "A"}])

    ledger = _ledger(conn)
    assert ledger["rounds"] == []
    assert ledger["summary"]["covered_dimensions"] == []
    state = clarification.get_state(conn, "T1")
    assert state["questions"]["blocking"] == []
    assert state["questions"]["open"] == []


def test_strict_task_warns_for_each_uncovered_required_dimension(conn):
    """strict 任务缺约束/风险/验收时，逐项暴露非阻塞警告。"""
    _task(conn, workflow_weight="strict")
    clarification.start(conn, "T1")
    _ask(conn, _DIMENSION_QUESTIONS)
    _answer(conn, answers=[{"question_id": "goal-q", "option": "A"}])

    ledger = _ledger(conn)
    assert ledger["summary"]["covered_dimensions"] == ["goal"]
    assert ledger["summary"]["coverage_warnings"] == [
        "constraints", "risks", "acceptance"]

    # 澄清状态里的轻量汇总与完整记录口径一致。
    state = clarification.get_state(conn, "T1")
    assert state["ledger"]["coverage_warnings"] == [
        "constraints", "risks", "acceptance"]


def test_strict_task_with_required_coverage_has_no_warning(conn):
    _task(conn, workflow_weight="strict")
    clarification.start(conn, "T1")
    questions = (
        "```anvil-questions\n"
        '{"questions":['
        '{"id":"c","text":"约束？","dimension":"constraints","blocking":false,'
        '"options":[{"key":"A","text":"甲"},{"key":"B","text":"乙"}],"recommend":"A"},'
        '{"id":"r","text":"风险？","dimension":"risks","blocking":false,'
        '"options":[{"key":"C","text":"丙"},{"key":"D","text":"丁"}],"recommend":"C"},'
        '{"id":"a","text":"验收？","dimension":"acceptance","blocking":false,'
        '"options":[{"key":"E","text":"戊"},{"key":"F","text":"己"}],"recommend":"E"}'
        "]}\n```")
    _ask(conn, questions)
    _answer(conn, answers=[
        {"question_id": "c", "option": "A"},
        {"question_id": "r", "option": "C"},
        {"question_id": "a", "option": "E"},
    ])

    summary = _ledger(conn)["summary"]
    assert summary["coverage_warnings"] == []
    with pytest.raises(ValueError, match="risks"):
        clarification.confirm(conn, "T1", brief=_brief(weight="strict", risks=[]), accept_open=True)
    state = clarification.confirm(conn, "T1", brief=_brief(weight="strict"), accept_open=True)
    assert state["status"] == "confirmed"
    from anvil.services import workflow
    brief = clarification.confirmed_brief(conn, "T1")
    assert brief["risk_review_version"] == 1
    step = {"id": "verify", "instructions": "核对结果"}
    tree = {"steps": [{"id": "delivery", "loop": {"body": [step]}}]}
    with pytest.raises(ConflictError, match="R1"):
        workflow.expand_brief_refs(conn, "T1", tree)
    control = {"risk_ref": 1, "trigger": "现有会话失效", "action": "暂停并请求人工判断"}
    step["risk_controls"] = [control]
    with pytest.raises(ConflictError, match="residual"):
        workflow.expand_brief_refs(conn, "T1", tree)
    control["residual"] = "等待人工期间延期"
    for _ in range(2):
        workflow.expand_brief_refs(conn, "T1", tree)
    assert step["instructions"].count("[R1] 会话固定") == 1
    assert control["action"] in step["instructions"]
    control["risk_ref"] = 2
    with pytest.raises(ConflictError, match="out of range"):
        workflow.expand_brief_refs(conn, "T1", tree)


def test_non_strict_task_has_no_coverage_warning(conn):
    _task(conn, workflow_weight="standard")
    clarification.start(conn, "T1")
    _ask(conn, _DIMENSION_QUESTIONS)
    _answer(conn, answers=[{"question_id": "goal-q", "option": "A"}])

    summary = _ledger(conn)["summary"]
    assert summary["coverage_warnings"] == []


def test_strict_coverage_blocks_blanket_confirmation(conn):
    """填写简报和批量接受都不能替代逐项回答。"""
    _task(conn, workflow_weight="strict")
    clarification.start(conn, "T1")
    _ask(conn, _DIMENSION_QUESTIONS)
    _answer(conn, answers=[{"question_id": "goal-q", "option": "A"}])
    assert _ledger(conn)["summary"]["coverage_warnings"]

    with pytest.raises(ValueError, match="约束.*风险.*验收"):
        clarification.confirm(conn, "T1", brief=_brief(weight="strict"), accept_open=True)
    assert clarification.get_state(conn, "T1")["status"] == "in_progress"


# ---- #462 覆盖度可度量性与历史数据诚实展示 ---------------------------------

def _historical_ledger_round(conn, *, round_no: int = 1,
                             dimensions=("other", "other", "other"),
                             answered=(0,), tid: str = "T1") -> None:
    """Insert a legacy ledger round directly (old writes could lack dimensions)."""
    round_id = new_id()
    stamp = now_iso()
    conn.execute(
        "INSERT INTO clarification_rounds "
        "(id,task_id,round_no,run_id,source_activity_id,format_valid,"
        " diagnostic,created_at) VALUES (?,?,?,?,?,?,?,?)",
        (round_id, tid, round_no, f"legacy-{round_no}", None, 1, None, stamp))
    for ordinal, dimension in enumerate(dimensions, start=1):
        qid = f"old{ordinal}"
        conn.execute(
            "INSERT INTO clarification_questions "
            "(id,round_id,task_id,question_id,ordinal,text,dimension,blocking,"
            " options_json,recommended,why,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (new_id(), round_id, tid, qid, ordinal, f"历史问题{ordinal}",
             dimension, None,
             '[{"key":"A","text":"甲"},{"key":"B","text":"乙"}]',
             "A", None, stamp))
        if (ordinal - 1) in answered:
            conn.execute(
                "INSERT INTO clarification_answers "
                "(id,task_id,round_id,question_id,answer_key,chosen_option,"
                " free_text,source_activity_id,accepted_recommendation,"
                " unlinked,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (new_id(), tid, round_id, qid, f"q:{qid}", "A", None, None,
                 1, 0, stamp))
    conn.commit()


def test_coverage_exposes_structured_object_and_compat_fields(conn):
    _task(conn, workflow_weight="strict")
    clarification.start(conn, "T1")
    _ask(conn, _DIMENSION_QUESTIONS)
    _answer(conn, answers=[{"question_id": "goal-q", "option": "A"}])

    summary = _ledger(conn)["summary"]
    assert summary["coverage"] == {
        "measurable": True,
        "covered": ["goal"],
        "gaps": [
            {"dimension": "constraints", "reason": "no_answered_question"},
            {"dimension": "risks", "reason": "no_answered_question"},
            {"dimension": "acceptance", "reason": "no_answered_question"},
        ],
        "unclassified_questions": 0,
    }
    assert summary["covered_dimensions"] == ["goal"]
    assert summary["coverage_warnings"] == [
        "constraints", "risks", "acceptance"]
    state = clarification.get_state(conn, "T1")
    assert state["coverage"] == summary["coverage"]
    assert state["ledger"]["coverage"] == summary["coverage"]


def test_historical_other_questions_make_coverage_unmeasurable(conn):
    _task(conn, workflow_weight="strict")
    clarification.start(conn, "T1")
    _historical_ledger_round(
        conn, dimensions=("other", "other", "other"), answered=(0, 1, 2))

    ledger = _ledger(conn)
    assert ledger["summary"]["coverage"] == {
        "measurable": False,
        "covered": [],
        "gaps": [],
        "unclassified_questions": 3,
    }
    assert ledger["summary"]["covered_dimensions"] == []
    assert ledger["summary"]["coverage_warnings"] == []

    state = clarification.get_state(conn, "T1")
    assert state["coverage"] == ledger["summary"]["coverage"]
    assert state["ledger"]["coverage_warnings"] == []


def test_missing_dimension_history_is_unclassified_with_structured_answers(conn):
    _task(conn, workflow_weight="strict")
    clarification.start(conn, "T1")
    _ask(conn, _DIMENSION_QUESTIONS)
    _answer(conn, answers=[{"question_id": "goal-q", "option": "A"}])
    _historical_ledger_round(conn, round_no=2, dimensions=(None,), answered=())

    summary = _ledger(conn)["summary"]
    assert summary["coverage"]["measurable"] is False
    assert summary["coverage"]["unclassified_questions"] == 1
    # Covered dimensions remain factual, but no per-dimension gap conclusions.
    assert summary["coverage"]["covered"] == ["goal"]
    assert summary["coverage"]["gaps"] == []
    assert summary["coverage_warnings"] == []


def test_legacy_brief_questions_make_coverage_unmeasurable(conn):
    _task(conn, workflow_weight="strict")
    clarification.start(conn, "T1")
    clarification.save_draft(
        conn, "T1", _brief(open_questions=["旧浏览器不覆盖"]), actor="cindy")

    state = clarification.get_state(conn, "T1")
    assert state["coverage"]["measurable"] is False
    assert state["coverage"]["unclassified_questions"] == 1
    assert state["coverage"]["gaps"] == []
    assert state["ledger"]["coverage_warnings"] == []


# ---- #353 历史回填与轮次投影 -----------------------------------------------

_BACKFILL_BAD = "```anvil-questions\n{不是合法 JSON}\n```"
_MISSING_IDS = (
    "```anvil-questions\n"
    '{"questions":['
    '{"text":"范围？","dimension":"constraints","blocking":false,'
    '"options":[{"key":"A","text":"甲"},{"key":"B","text":"乙"}]},'
    '{"text":"技术栈？","dimension":"acceptance","blocking":false,'
    '"options":[{"key":"C","text":"丙"},{"key":"D","text":"丁"}]}'
    "]}\n```")


def _ts(second: int) -> str:
    return f"2026-01-01T00:{second // 60:02d}:{second % 60:02d}+00:00"


def _historical_start(conn, tid: str = "T1",
                      ts: str = "2026-01-01T00:00:00+00:00") -> None:
    """Simulate a pre-ledger clarification start without invoking the service."""
    conn.execute(
        "UPDATE tasks SET clarification_status='in_progress', clarification_round=0 "
        "WHERE id=?", (tid,))
    conn.execute(
        "INSERT INTO events (ts,event_type,task_id,actor_type,actor,payload_json) "
        "VALUES (?,?,?,?,?,?)",
        (ts, "clarification.started", tid, "human", "human", "{}"))
    conn.commit()


def _historical_mention(conn, role: str, target: str, message: str, *,
                        run_id: str | None = None, ts: str,
                        tid: str = "T1") -> int:
    """Insert a pre-ledger mention activity (bypasses the live ledger write)."""
    activity_id = ledger_service.emit_activity(
        conn, kind="mention", task_id=tid, role_slug=role, run_id=run_id,
        payload={"target": target, "message": message}, now=ts)
    conn.commit()
    return activity_id


def _ledger_row_counts(conn) -> tuple[int, int, int]:
    return tuple(
        conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]
        for table in ("clarification_rounds", "clarification_questions",
                      "clarification_answers"))


def test_backfill_history_records_rounds_and_diagnostics(conn):
    _task(conn)
    _historical_start(conn)
    _historical_mention(conn, "cindy", "human", _LEDGER_MARKER,
                        run_id="r1", ts=_ts(1))
    _historical_mention(conn, "cindy", "human", _BACKFILL_BAD,
                        run_id="r2", ts=_ts(2))
    _historical_mention(conn, "cindy", "human", _LEDGER_TWO,
                        run_id="r3", ts=_ts(3))

    stats = clarification.backfill_ledger(conn)
    ledger = _ledger(conn)
    assert stats["rounds"] == 2
    assert stats["diagnostics"] == 1
    assert ledger["summary"]["rounds"] == 2
    assert ledger["summary"]["questions"] == 3
    # The malformed block is recorded as a diagnostic, never as a round.
    diagnostics = conn.execute(
        "SELECT payload_json FROM events "
        "WHERE event_type='clarification.backfill_diagnostic'").fetchall()
    assert len(diagnostics) == 1
    assert "JSON" in json.loads(diagnostics[0]["payload_json"])["diagnostic"]
    assert [round_["round"] for round_ in ledger["rounds"]] == [1, 2]
    # tasks.clarification_round is projected from the ledger.
    row = conn.execute(
        "SELECT clarification_round FROM tasks WHERE id='T1'").fetchone()
    assert row["clarification_round"] == 2


def test_backfill_rerun_is_idempotent(conn):
    _task(conn)
    _historical_start(conn)
    _historical_mention(conn, "cindy", "human", _LEDGER_MARKER,
                        run_id="r1", ts=_ts(1))
    _historical_mention(conn, "cindy", "human", _BACKFILL_BAD,
                        run_id="r2", ts=_ts(2))
    _historical_mention(conn, "human", "cindy",
                        "回答 Cindy 的问题：\nQ1 范围？ → A. 甲", ts=_ts(3))

    first = clarification.backfill_ledger(conn)
    assert first["rounds"] == 1
    before = _ledger_row_counts(conn)
    second = clarification.backfill_ledger(conn)
    assert second["rounds"] == 0
    assert second["questions"] == 0
    assert second["answers"] == 0
    assert second["diagnostics"] == 0
    assert _ledger_row_counts(conn) == before
    diagnostic_count = conn.execute(
        "SELECT COUNT(*) AS n FROM events "
        "WHERE event_type='clarification.backfill_diagnostic'").fetchone()["n"]
    assert diagnostic_count == 1


def test_backfill_dedupes_same_run_to_earliest_valid_batch(conn):
    _task(conn)
    _historical_start(conn)
    # Malformed first, then valid in the same run: the valid batch is earliest.
    _historical_mention(conn, "cindy", "human", _BACKFILL_BAD,
                        run_id="dup", ts=_ts(1))
    _historical_mention(conn, "cindy", "human", _LEDGER_TWO,
                        run_id="dup", ts=_ts(2))
    # Two valid batches in the same run: the earliest one wins.
    _historical_mention(conn, "cindy", "human", _LEDGER_MARKER,
                        run_id="dup2", ts=_ts(3))
    _historical_mention(conn, "cindy", "human", _LEDGER_TWO,
                        run_id="dup2", ts=_ts(4))

    stats = clarification.backfill_ledger(conn)
    rounds = _ledger(conn)["rounds"]
    assert stats["rounds"] == 2
    assert [q["question_id"] for q in rounds[0]["questions"]] == [
        "scope", "stack"]
    assert [q["question_id"] for q in rounds[1]["questions"]] == ["scope"]


def test_backfill_missing_question_ids_get_stable_generated_ids(conn):
    _task(conn)
    _historical_start(conn)
    _historical_mention(conn, "cindy", "human", _MISSING_IDS,
                        run_id="r1", ts=_ts(1))

    clarification.backfill_ledger(conn)
    first = [q["question_id"] for q in _ledger(conn)["rounds"][0]["questions"]]
    assert first == ["q1", "q2"]
    clarification.backfill_ledger(conn)
    second = [q["question_id"] for q in _ledger(conn)["rounds"][0]["questions"]]
    assert second == first


def test_backfill_links_legacy_answers_and_marks_unlinkable(conn):
    _task(conn)
    _historical_start(conn)
    _historical_mention(conn, "cindy", "human", _LEDGER_TWO,
                        run_id="r1", ts=_ts(1))
    _historical_mention(
        conn, "human", "cindy",
        "回答 Cindy 的问题：\nQ1 范围？ → B. 乙\n补充：先做最小可用", ts=_ts(2))
    # Same ordinal but different question text: never guessed.
    _historical_mention(conn, "human", "cindy",
                        "Q1 这是别的题干 → C. 丙", ts=_ts(3))
    _historical_mention(conn, "human", "cindy",
                        "我就想用 PostgreSQL", ts=_ts(4))

    stats = clarification.backfill_ledger(conn)
    ledger = _ledger(conn)
    assert stats["unlinked"] == 3
    assert ledger["summary"]["answered"] == 1
    assert ledger["summary"]["unanswered"] == 1
    assert ledger["summary"]["unlinked"] == 3
    scope, stack = ledger["rounds"][0]["questions"]
    assert scope["answer"]["chosen_option"] == "B"
    assert scope["answer"]["accepted_recommendation"] is False
    assert stack["answer"] is None


def test_backfill_projects_ledger_round_and_audits_mismatch(conn):
    from anvil.services import clarification_ledger

    _task(conn)
    _historical_start(conn)
    # A ledger round with no matching chat message (e.g. recorded before a
    # crash) makes the ledger count authoritative over the derived count.
    clarification_ledger.record_round(
        conn, "T1",
        questions=[{"text": "种子？", "dimension": "goal", "blocking": False}],
        run_id="seed")
    conn.commit()
    _historical_mention(conn, "cindy", "human", _LEDGER_MARKER,
                        run_id="r1", ts=_ts(1))
    conn.execute("UPDATE tasks SET clarification_round=0 WHERE id='T1'")
    conn.commit()

    clarification.backfill_ledger(conn)
    row = conn.execute(
        "SELECT clarification_round FROM tasks WHERE id='T1'").fetchone()
    assert row["clarification_round"] == 2
    event = conn.execute(
        "SELECT payload_json FROM events WHERE event_type=? AND task_id='T1'",
        (clarification.ROUND_MISMATCH_EVENT,)).fetchone()
    assert event is not None
    payload = json.loads(event["payload_json"])
    assert payload["ledger_rounds"] == 2
    assert payload["derived_rounds"] == 1
    assert payload["authoritative"] == "ledger"

    # The audit is emitted at most once per task.
    clarification.backfill_ledger(conn)
    count = conn.execute(
        "SELECT COUNT(*) AS n FROM events WHERE event_type=? AND task_id='T1'",
        (clarification.ROUND_MISMATCH_EVENT,)).fetchone()["n"]
    assert count == 1


def test_backfill_never_overwrites_recorded_answer(conn):
    from anvil.services import clarification_ledger

    _task(conn)
    _historical_start(conn)
    _historical_mention(conn, "cindy", "human", _LEDGER_MARKER,
                        run_id="r1", ts=_ts(1))
    # First backfill creates the round, then a human correction is recorded
    # against the source message before the next backfill run.
    clarification.backfill_ledger(conn)
    answer_id = _historical_mention(
        conn, "human", "cindy",
        "回答 Cindy 的问题：\nQ1 范围？ → A. 甲", ts=_ts(2))
    clarification_ledger.record_answers(
        conn, "T1", answers=[{"question_id": "scope", "option": "B"}],
        source_activity_id=answer_id)
    conn.commit()

    clarification.backfill_ledger(conn)
    [question] = _ledger(conn)["rounds"][0]["questions"]
    assert question["answer"]["chosen_option"] == "B"
    count = conn.execute(
        "SELECT COUNT(*) AS n FROM clarification_answers "
        "WHERE source_activity_id=?", (answer_id,)).fetchone()["n"]
    assert count == 1


def test_backfill_recreates_ledger_tables_on_old_db(tmp_path):
    """An upgraded DB without the ledger tables is migrated then backfilled."""
    path = str(tmp_path / "old.db")
    conn = connect(path)
    try:
        _task(conn)
        _historical_start(conn)
        _historical_mention(conn, "cindy", "human", _LEDGER_MARKER,
                            run_id="r1", ts=_ts(1))
        for table in ("clarification_answers", "clarification_questions",
                      "clarification_rounds"):
            conn.execute(f"DROP TABLE IF EXISTS {table}")
        conn.commit()
    finally:
        conn.close()

    conn = connect(path)  # startup migration recreates the ledger tables
    try:
        tables = {row["name"] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"clarification_rounds", "clarification_questions",
                "clarification_answers"} <= tables
        stats = clarification.backfill_ledger(conn)
        assert stats["rounds"] == 1
        row = conn.execute(
            "SELECT clarification_round FROM tasks WHERE id='T1'").fetchone()
        assert row["clarification_round"] == 1
    finally:
        conn.close()


# ---- #350 简报字段变化：服务端 diff、归一化、归属与无轮次 -------------------


def test_brief_draft_delta_records_changes_on_current_round(conn):
    """保存草稿时服务端字段级 diff，挂到当前轮；旧版本差异不伪造轮次。"""
    _task(conn)
    clarification.start(conn, "T1")
    # v1 还没有问题轮次：差异保持未归属，不能凭空造一轮。
    clarification.save_draft(conn, "T1", {
        "goal": "实现登录",
        "assumptions": ["已有用户表"],
        "risks": ["会话固定"],
    })
    _ask(conn)  # 第 1 轮
    clarification.save_draft(conn, "T1", {
        "goal": "实现登录",
        "assumptions": ["已有用户表", "支持 SSO"],
        "risks": [],
    })

    ledger = _ledger(conn)
    [round_] = ledger["rounds"]
    changes = {c["field"]: c for c in round_["brief_changes"]}
    assert set(changes) == {"assumptions", "risks"}
    assert changes["assumptions"]["change_type"] == "changed"
    assert changes["assumptions"]["from_version"] == 1
    assert changes["assumptions"]["to_version"] == 2
    assert changes["assumptions"]["old_value"] == ["已有用户表"]
    assert changes["assumptions"]["new_value"] == ["已有用户表", "支持 SSO"]
    assert changes["risks"]["change_type"] == "removed"
    assert changes["risks"]["old_value"] == ["会话固定"]
    assert changes["risks"]["new_value"] == []

    # v1 的差异没有当前轮次，保持未归属。
    assert {c["field"] for c in ledger["unattached_brief_changes"]} == {
        "goal", "assumptions", "risks"}

    summary = ledger["summary"]
    assert summary["brief_changes"] == 5
    assert summary["assumption_changes"] == 2
    assert summary["risk_changes"] == 2
    # 澄清状态里的轻量汇总同样可见。
    assert clarification.get_state(conn, "T1")["ledger"]["brief_changes"] == 5


def test_brief_delta_ignores_whitespace_and_order_only_changes(conn):
    """空白归一化与列表纯顺序变化不算内容变化。"""
    _task(conn)
    clarification.start(conn, "T1")
    _ask(conn)
    clarification.save_draft(conn, "T1", {
        "goal": "实现 登录",
        "assumptions": ["已有用户表", "支持 SSO"],
        "constraints": ["A", "B"],
    })
    clarification.save_draft(conn, "T1", {
        "goal": "实现    登录",
        "assumptions": ["支持 SSO", "已有用户表"],
        "constraints": ["A", "B"],
    })

    ledger = _ledger(conn)
    to_v2 = [c for r in ledger["rounds"] for c in r["brief_changes"]
             if c["to_version"] == 2]
    assert to_v2 == []
    assert ledger["summary"]["brief_changes"] == 3  # 只有 v1 的三处新增


def test_brief_delta_without_current_round_stays_unattached(conn):
    """没有当前轮次时只保留版本 diff，不发明轮次。"""
    _task(conn)
    clarification.start(conn, "T1")
    clarification.save_draft(conn, "T1", {
        "goal": "实现登录",
        "risks": ["会话固定"],
    })

    ledger = _ledger(conn)
    assert ledger["rounds"] == []
    by_field = {c["field"]: c for c in ledger["unattached_brief_changes"]}
    assert set(by_field) == {"goal", "risks"}
    assert by_field["goal"]["change_type"] == "added"
    assert by_field["goal"]["old_value"] is None
    assert by_field["goal"]["new_value"] == "实现登录"
    assert by_field["risks"]["change_type"] == "added"
    assert ledger["summary"]["brief_changes"] == 2
    assert ledger["summary"]["risk_changes"] == 1


def test_confirm_records_brief_delta_from_previous_version(conn):
    """确认时 human 直接改简报也要做字段级 diff，不能静默漏记。"""
    _task(conn)
    clarification.start(conn, "T1")
    _ask(conn)  # 第 1 轮
    clarification.confirm(conn, "T1", brief=_brief(), accept_open=True)

    ledger = _ledger(conn)
    [round_] = ledger["rounds"]
    fields = {c["field"] for c in round_["brief_changes"]}
    assert {"goal", "assumptions", "risks"} <= fields
    assert ledger["summary"]["assumption_changes"] >= 1
    assert ledger["summary"]["risk_changes"] >= 1


def test_brief_delta_text_change_records_changed_type(conn):
    """文本字段真实内容变化记为 changed，保留前后值。"""
    _task(conn)
    clarification.start(conn, "T1")
    _ask(conn)
    clarification.save_draft(conn, "T1", {"true_intent": "让用户能登录"})
    clarification.save_draft(conn, "T1", {"true_intent": "让用户安全登录"})

    ledger = _ledger(conn)
    [round_] = ledger["rounds"]
    change = [c for c in round_["brief_changes"]
              if c["field"] == "true_intent" and c["to_version"] == 2][0]
    assert change["change_type"] == "changed"
    assert change["old_value"] == "让用户能登录"
    assert change["new_value"] == "让用户安全登录"


# ---- #354 任务级澄清指标：从 ledger 派生、可解释、无总分 -------------------


def test_clarification_metrics_empty_task_has_zero_counts(conn):
    _task(conn)
    metrics = clarification.read_ledger(conn, "T1")["metrics"]
    assert metrics["rounds"] == 0
    assert metrics["recorded_rounds"] == 0
    assert metrics["questions_by_dimension"] == {
        "goal": 0, "true_intent": 0, "non_goals": 0, "constraints": 0,
        "acceptance": 0, "assumptions": 0, "risks": 0,
        "delivery_basis": 0, "other": 0}
    assert metrics["answered"] == 0
    assert metrics["unanswered"] == 0
    assert metrics["unlinked"] == 0
    assert metrics["recommended"]["acceptance_rate"] is None
    assert metrics["brief_changes_by_round"] == []
    assert metrics["unattached_brief_fields"] == []
    assert metrics["assumptions_at_confirmation"] is None
    assert metrics["risks_at_confirmation"] is None
    # 可解释计数，不做总分/排行榜。
    assert "score" not in metrics
    assert "quality_score" not in metrics


_LEDGER_DIMENSIONS = (
    "```anvil-questions\n"
    '{"questions":['
    '{"id":"scope","text":"范围？","dimension":"constraints","blocking":false,'
    '"options":[{"key":"A","text":"甲"},{"key":"B","text":"乙"}],'
    '"recommend":"A"},'
    '{"id":"success","text":"验收？","dimension":"acceptance","blocking":false,'
    '"options":[{"key":"C","text":"丙"},{"key":"D","text":"丁"}],'
    '"recommend":"C"}'
    "]}\n```")


def test_clarification_metrics_counts_questions_by_dimension(conn):
    _task(conn)
    clarification.start(conn, "T1")
    _ask(conn, _LEDGER_DIMENSIONS, run_id="run-dims")

    metrics = clarification.read_ledger(conn, "T1")["metrics"]
    assert metrics["rounds"] == 1
    assert metrics["recorded_rounds"] == 1
    assert metrics["questions_by_dimension"] == {
        "goal": 0, "true_intent": 0, "non_goals": 0, "constraints": 1,
        "acceptance": 1, "assumptions": 0, "risks": 0,
        "delivery_basis": 0, "other": 0}
    assert metrics["answered"] == 0
    assert metrics["unanswered"] == 2
    assert metrics["recommended"]["acceptance_rate"] is None


def test_clarification_metrics_report_acceptance_rate_and_brief_changes(conn):
    _task(conn)
    clarification.start(conn, "T1")
    _ask(conn, _LEDGER_TWO, run_id="run-1")
    _answer(conn, answers=[
        {"question_id": "scope", "option": "A"},      # 采纳推荐
        {"question_id": "stack", "option": "D"},      # 未采纳推荐
    ])
    clarification.save_draft(conn, "T1", {
        "goal": "实现登录",
        "assumptions": ["已有用户表"],
        "risks": ["会话固定"],
    })
    _ask(conn, _LEDGER_MARKER, run_id="run-2")        # 第 2 轮，留一题未答
    clarification.save_draft(conn, "T1", {
        "goal": "实现安全登录",
        "assumptions": ["已有用户表", "支持 SSO"],
        "risks": [],
    })

    metrics = clarification.read_ledger(conn, "T1")["metrics"]
    assert metrics["rounds"] == 2
    assert metrics["questions_by_dimension"]["constraints"] == 2
    assert metrics["questions_by_dimension"]["acceptance"] == 1
    assert metrics["questions_by_dimension"]["other"] == 0
    assert metrics["answered"] == 2
    assert metrics["unanswered"] == 1
    assert metrics["unlinked"] == 0
    recommended = metrics["recommended"]
    assert recommended == {
        "questions": 3,
        "answered": 2,
        "accepted": 1,
        "declined": 1,
        "acceptance_rate": 0.5,
    }
    # 每轮只统计「不同的简报字段」，同一字段多次变化只算一次。
    assert metrics["brief_changes_by_round"] == [
        {"round": 1, "fields": ["assumptions", "goal", "risks"], "count": 3},
        {"round": 2, "fields": ["assumptions", "goal", "risks"], "count": 3},
    ]
    assert metrics["unattached_brief_fields"] == []


def test_clarification_metrics_confirmation_counts_come_from_confirmed_brief(conn):
    _task(conn)
    clarification.start(conn, "T1")
    _ask(conn)
    clarification.save_draft(conn, "T1", _brief())
    before = clarification.read_ledger(conn, "T1")["metrics"]
    assert before["assumptions_at_confirmation"] is None
    assert before["risks_at_confirmation"] is None

    clarification.confirm(conn, "T1", actor="human", accept_open=True)
    metrics = clarification.read_ledger(conn, "T1")["metrics"]
    assert metrics["assumptions_at_confirmation"] == 1
    assert metrics["risks_at_confirmation"] == 1


def test_clarification_metrics_are_task_scoped(conn):
    _task(conn, "T1")
    _task(conn, "T2", title="另一个任务")
    for tid in ("T1", "T2"):
        clarification.start(conn, tid)
    _ask(conn, _LEDGER_DIMENSIONS, run_id="run-t1")
    # T2 单独发一轮：指标不能跨任务混算。
    tasks.mention(conn, "T2", "cindy", "human", _LEDGER_DIMENSIONS,
                  run_id="run-t2")

    t1 = clarification.read_ledger(conn, "T1")["metrics"]
    t2 = clarification.read_ledger(conn, "T2")["metrics"]
    assert t1["rounds"] == 1 and t2["rounds"] == 1
    assert t1["questions_by_dimension"]["constraints"] == 1
    assert t2["questions_by_dimension"]["constraints"] == 1
    assert t1["questions_by_dimension"]["acceptance"] == 1
    assert t2["questions_by_dimension"]["acceptance"] == 1


def test_clarification_metrics_exposed_in_state_and_summary(conn):
    _task(conn)
    clarification.start(conn, "T1")
    _ask(conn, _LEDGER_DIMENSIONS, run_id="run-dims")
    state = clarification.get_state(conn, "T1")
    assert state["ledger"]["metrics"]["questions_by_dimension"]["constraints"] == 1
    ledger = clarification.read_ledger(conn, "T1")
    assert ledger["metrics"]["rounds"] == 1
    assert ledger["summary"]["metrics"]["rounds"] == 1


# ---- #458 review fixes: historical blocks without lifecycle metadata -------

_LEGACY_BLOCK_NO_META = (
    "```anvil-questions\n"
    '{"questions":[{"id":"old1","text":"旧问题？",'
    '"options":[{"key":"A","text":"甲"},{"key":"B","text":"乙"}],'
    '"recommend":"A"}]}\n```')


def test_backfill_preserves_historical_block_without_lifecycle_metadata(conn):
    _task(conn, workflow_weight="strict")
    _historical_start(conn)
    _historical_mention(conn, "cindy", "human", _LEGACY_BLOCK_NO_META,
                        run_id="r-legacy", ts=_ts(1))
    _historical_mention(conn, "human", "cindy", "文字回答：先做最小可用",
                        ts=_ts(2))

    stats = clarification.backfill_ledger(conn)
    assert stats["rounds"] == 1
    assert stats["questions"] == 1
    assert stats["diagnostics"] == 0
    ledger = _ledger(conn)
    question = ledger["rounds"][0]["questions"][0]
    assert question["question_id"] == "old1"
    assert question["dimension"] in (None, "other")
    assert question["blocking"] is None
    assert ledger["summary"]["coverage"] == {
        "measurable": False,
        "covered": [],
        "gaps": [],
        "unclassified_questions": 1,
    }
    assert ledger["summary"]["coverage_warnings"] == []
    # The historical reply remains in the record.
    assert ledger["summary"]["unlinked"] == 1


def test_historical_block_without_lifecycle_metadata_still_counts_round(conn):
    _task(conn)
    _historical_start(conn)
    _historical_mention(conn, "cindy", "human", _LEGACY_BLOCK_NO_META,
                        run_id="r-legacy", ts=_ts(1))
    state = clarification.get_state(conn, "T1")
    assert state["round"] == 1


def test_clarify_protocol_direct_planning_records_unapproved_facts():
    from anvil.graph import render

    text = render.CLARIFY_PROTOCOL
    assert "丢弃未决项" not in text
    assert "记录为未批准事实" in text


def test_strict_gate_rejects_invalid_answers_and_answers_before_restart(conn):
    _task(conn, workflow_weight="strict")
    clarification.start(conn, "T1")
    clarification.save_draft(conn, "T1", _brief(weight="strict"), actor="cindy")
    _ask(conn, _VALID_BATCH)
    _answer(conn, answers=[{"question_id": "scope", "option": "INVALID"}])
    assert "constraints" not in clarification.get_state(conn, "T1")["coverage"]["covered"]
    _answer(conn, answers=[{"question_id": "scope", "option": "A"}])
    assert "constraints" in clarification.get_state(conn, "T1")["coverage"]["covered"]
    with pytest.raises(ValueError, match="不能跳过"):
        clarification.skip(conn, "T1")
    restarted = clarification.start(conn, "T1", actor="human")
    assert "constraints" not in restarted["coverage"]["covered"]
