"""Workflow 执行引擎：依赖推进、同角色串行、gate 人工审核、全部完成进入评审。"""
from __future__ import annotations

from tests.inbox_support import collect_inbox

import json
import os
import sqlite3
import tempfile
import threading
import time

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import board as board_service
from anvil.services import findings as findings_service
from anvil.services import human_todos as human_todos_service
from anvil.services import inbox
from anvil.services import leases as leases_service
from anvil.services import reviews
from anvil.services import tasks as tasks_service
from anvil.services import workflow as wf_service
from anvil.services import workflow_state
from anvil.util import ConflictError, now_iso

from tests.conftest import advance_workflow as _advance, find_step as _step
from tests.mention_test_support import assert_mention_intent, last_mention_payload

pytest.importorskip("anvil.graph")

WF = {
    "weight": "light",
    "feedback_rules": ["阻塞 @pm"],
    "steps": [
        {"id": "S1", "title": "需求基线", "role": "pm", "depends_on": [], "gate": True,
         "acceptance": ["PRD"]},
        {"id": "S2", "title": "实现", "role": "developer", "depends_on": ["S1"]},
        {"id": "S3", "title": "测试用例", "role": "tester", "depends_on": ["S1"]},
        {"id": "S4", "title": "回归", "role": "developer", "depends_on": ["S2", "S3"]},
    ],
}


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "wf.db"))
    now = now_iso()
    c.execute("INSERT INTO tasks (id,title,status,created_at,updated_at) VALUES ('T1','跳棋','todo',?,?)",
              (now, now))
    c.commit()
    yield c
    c.close()


def test_dependency_progression_and_gate(conn):
    wf = wf_service.create_workflow(conn, "T1", WF)
    assert conn.execute("SELECT status FROM tasks WHERE id='T1'").fetchone()["status"] == "in_progress"

    assert _advance(conn, wf) == ["S1"]          # 只有无依赖的 S1
    wf = wf_service.submit_step(conn, wf["id"], "S1", "pm", "PRD 完成")
    step1 = next(s for s in wf["steps"] if s["step_id"] == "S1")
    assert step1["status"] == "submitted"        # gate 步骤等待人工

    assert _advance(conn, wf) == []              # gate 未通过，下游不动
    wf = wf_service.review_step(conn, wf["id"], "S1", approve=True)
    assert _advance(conn, wf) == ["S2", "S3"]    # 不同角色可并行
    wf = wf_service.submit_step(conn, wf["id"], "S2", "developer", "实现完成")
    step2 = next(s for s in wf["steps"] if s["step_id"] == "S2")
    assert step2["status"] == "approved"         # 非 gate 自动通过
    assert _advance(conn, wf) == []              # S3 未完成，S4 依赖未满足
    wf = wf_service.submit_step(conn, wf["id"], "S3", "tester", "用例完成")
    assert _advance(conn, wf) == ["S4"]
    wf = wf_service.submit_step(conn, wf["id"], "S4", "developer", "回归完成")
    assert wf["status"] == "done"
    assert conn.execute("SELECT status FROM tasks WHERE id='T1'").fetchone()["status"] == "in_review"
    # 完成时 @human 通知必须让自然人看懂：任务名 + 交付件清单 + 明确动作
    row = conn.execute(
        "SELECT payload_json FROM activities WHERE task_id='T1' AND kind='mention' "
        "ORDER BY id DESC LIMIT 1").fetchone()
    assert row is not None
    message = json.loads(row["payload_json"])["message"]
    assert "跳棋" in message
    assert "交付件清单" in message
    assert "通过或驳回" in message
    assert "问题板" not in message  # 未启用问题板时不得谎称问题板已就绪


def test_finalize_task_review_is_idempotent(conn):
    """重复收口不得重复 @human（transition CAS 失败时直接返回 False）。"""
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    conn.execute("UPDATE workflows SET status='done' WHERE id=?", (wf["id"],))
    conn.commit()

    def mention_count() -> int:
        return conn.execute(
            "SELECT COUNT(*) AS n FROM activities WHERE task_id='T1' AND kind='mention'"
        ).fetchone()["n"]

    assert wf_service.finalize_task_review_if_ready(conn, "T1") is True
    first = mention_count()
    assert first == 1
    assert wf_service.finalize_task_review_if_ready(conn, "T1") is False
    assert mention_count() == first


def test_same_role_steps_are_serialized(conn):
    definition = {
        "steps": [
            {"id": "S1", "title": "A", "role": "developer", "depends_on": []},
            {"id": "S2", "title": "B", "role": "developer", "depends_on": []},
        ]
    }
    wf = wf_service.create_workflow(conn, "T1", definition)
    started = _advance(conn, wf)
    assert started == ["S1"]  # 同一角色一次只跑一个步骤
    wf_service.submit_step(conn, wf["id"], "S1", "developer", "done")
    assert _advance(conn, wf) == ["S2"]


def test_gate_reject_resets_step(conn):
    wf = wf_service.create_workflow(conn, "T1", WF)
    _advance(conn, wf)
    wf_service.submit_step(conn, wf["id"], "S1", "pm", "v1")
    wf = wf_service.review_step(conn, wf["id"], "S1", approve=False, feedback="补充验收标准")
    step1 = next(s for s in wf["steps"] if s["step_id"] == "S1")
    assert step1["status"] == "pending"
    assert _advance(conn, wf) == ["S1"]  # 重新调度


def test_reviewer_must_differ_from_implementer(conn):
    """builder 永不是 verifier：reviewer 不得等于执行角色。"""
    from anvil.util import ConflictError
    bad = {"steps": [{"id": "S1", "title": "x", "role": "dev", "reviewer": "dev"}]}
    with pytest.raises(ConflictError):
        wf_service.create_workflow(conn, "T1", bad)
    from anvil.services import roles as roles_service
    roles_service.create(conn, slug="qa", display_name="qa", definition={})
    good = {"steps": [{"id": "S1", "title": "x", "role": "dev", "reviewer": "qa"}]}
    wf = wf_service.create_workflow(conn, "T1", good)
    assert wf["steps"][0]["reviewer"] == "qa"


def test_contract_flows_to_downstream_prompt(conn):
    definition = {
        "verification": [{"cell": "功能路径", "method": "E2E", "verifier_role": "qa"}],
        "steps": [
            {"id": "S1", "title": "接口", "role": "dev",
             "contract": "Facts live apart from whims; API v1 字段不可删除"},
            {"id": "S2", "title": "实现", "role": "dev", "depends_on": ["S1"],
             "contract": "所有金额用 Decimal"},
        ],
    }
    wf = wf_service.create_workflow(conn, "T1", definition)
    assert wf["definition"]["verification"][0]["cell"] == "功能路径"
    s2 = next(s for s in wf["steps"] if s["step_id"] == "S2")
    assert s2["contract"] == "所有金额用 Decimal"
    prompt = wf_service.step_prompt(wf, s2, {"title": "t", "description": "d"})
    assert "上游契约" in prompt and "API v1 字段不可删除" in prompt
    assert "所有金额用 Decimal" in prompt


def test_fail_step_auto_requeues_without_human(conn):
    """技术性失败先自动退避重试，不 @human（人类可能不在场）。"""
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})
    wf_service.fail_step(conn, wf["id"], "S1", "platform_timeout", "environment")
    step = next(s for s in wf_service.get_workflow(conn, wf["id"])["steps"] if s["step_id"] == "S1")
    assert step["status"] == "pending"
    assert step["failure_reason"] == "environment"
    assert step["recovery_count"] == 1
    assert step["next_retry_at"]
    assert conn.execute(
        "SELECT 1 FROM activities WHERE task_id='T1' AND kind='mention'").fetchone() is None


def test_fail_step_ends_bound_run_so_advance_can_redispatch(conn, monkeypatch):
    """失败重排必须结束关联 run：残留 running 会占住角色，advance 永远不重派。"""
    # v1.88.0 (#471): the task-role transient backoff is enforced separately
    # from the step's next_retry_at. Neutralize that independent gate so this
    # test isolates step-level retry gating after the old run is ended.
    monkeypatch.setattr(config, "DISPATCH_TRANSIENT_BACKOFF_SECONDS", (0.0,))
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, step_id, workflow_id, started_at) "
        "VALUES ('r1','dev','T1','running','S1',?,?)", (wf["id"], now_iso()))
    conn.commit()

    wf_service.fail_step(conn, wf["id"], "S1", "lease_expired", "environment")
    run = conn.execute("SELECT status, ended_at FROM runs WHERE id='r1'").fetchone()
    assert run["status"] == "failed"
    assert run["ended_at"]

    # 退避窗口结束后，同一角色必须能被重新派发（旧 run 不再是活跃 run）。
    conn.execute(
        "UPDATE workflow_steps SET next_retry_at='2000-01-01T00:00:00+00:00' "
        "WHERE workflow_id=? AND step_id='S1'", (wf["id"],))
    conn.commit()
    started = []
    wf_service.advance(conn, wf["id"],
                       starter=lambda *a: started.append(a) or {"id": "r2"})
    assert len(started) == 1
    step = next(s for s in wf_service.get_workflow(conn, wf["id"])["steps"]
                if s["step_id"] == "S1")
    assert step["status"] == "running"
    assert step["run_id"] == "r2"


def test_fail_step_preserves_suspend_kind_and_system_workflow_actor(conn):
    """#184 回归：步骤失败结束 suspended run 时保留 suspend_kind，actor=system/workflow。"""
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, step_id, workflow_id, "
        "suspend_kind, started_at) VALUES "
        "('r1','dev','T1','suspended','S1',?,'environment',?)",
        (wf["id"], now_iso()))
    conn.commit()

    wf_service.fail_step(conn, wf["id"], "S1", "lease_expired", "environment")

    run = conn.execute(
        "SELECT status, suspend_kind FROM runs WHERE id='r1'").fetchone()
    assert run["status"] == "failed"
    # 旧语义：步骤失败结束 run 不清除 suspend_kind。
    assert run["suspend_kind"] == "environment"

    event = conn.execute(
        "SELECT actor_type, actor FROM events "
        "WHERE event_type='run.status_changed'").fetchone()
    assert event["actor_type"] == "system"
    assert event["actor"] == "workflow"


def test_fail_step_exhausted_marks_failed_without_human(conn, monkeypatch):
    """恢复预算耗尽后判失败，但只留非阻塞 comment，不产生待回复的 @human。"""
    monkeypatch.setattr(config, "AUTO_RECOVER_MAX_ATTEMPTS", 1)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})
    conn.execute(
        "UPDATE workflow_steps SET recovery_count=1 WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],))
    conn.commit()
    wf_service.fail_step(conn, wf["id"], "S1", "platform_timeout", "environment")
    step = next(s for s in wf_service.get_workflow(conn, wf["id"])["steps"] if s["step_id"] == "S1")
    assert step["status"] == "failed"
    assert conn.execute(
        "SELECT 1 FROM activities WHERE task_id='T1' AND kind='mention'").fetchone() is None
    row = conn.execute(
        "SELECT payload_json FROM activities WHERE task_id='T1' AND kind='comment' "
        "ORDER BY id DESC LIMIT 1").fetchone()
    assert row is not None and "step_failed" in row["payload_json"]


def test_advance_respects_retry_backoff(conn):
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    conn.execute(
        "UPDATE workflow_steps SET next_retry_at='2999-01-01T00:00:00+00:00' "
        "WHERE workflow_id=? AND step_id='S1'", (wf["id"],))
    conn.commit()
    started = []
    wf_service.advance(conn, wf["id"], starter=lambda *a: started.append(a) or {"id": "r1"})
    assert started == []
    conn.execute(
        "UPDATE workflow_steps SET next_retry_at='2000-01-01T00:00:00+00:00' "
        "WHERE workflow_id=? AND step_id='S1'", (wf["id"],))
    conn.commit()
    wf_service.advance(conn, wf["id"], starter=lambda *a: started.append(a) or {"id": "r1"})
    assert len(started) == 1


def test_explain_dispatch_reports_pending_blockers(conn):
    """pending 步骤未激活时，诊断应给出依赖、角色忙、活跃 run、lease 等原因。"""
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "a", "role": "dev"},
        {"id": "S2", "title": "b", "role": "dev", "depends_on": ["S1"]},
        {"id": "S3", "title": "c", "role": "qa"},
    ]})
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
        "VALUES ('r-qa','qa','T1','created',?)", (now_iso(),))
    conn.commit()
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})
    current = wf_service.get_workflow(conn, wf["id"])
    diag = wf_service.explain_dispatch(conn, current)
    reasons = {p["step_id"]: p["reasons"] for p in diag["pending"]}
    assert any(x.startswith("dependency=S1:") for x in reasons["S2"])
    assert any(x.startswith("role_busy_step=S1:") for x in reasons["S2"])
    assert any(x.startswith("active_run=r-qa:created") for x in reasons["S3"])


def test_reopen_resumes_running_workflow_without_replan(conn):
    """人工终止后重开：接回运行中的执行，任务回到 in_progress。"""
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})
    tasks_service.cancel(conn, "T1")
    reopened = tasks_service.reopen(conn, "T1")
    assert reopened["status"] == "in_progress"
    current = wf_service.get_workflow(conn, wf["id"])
    assert current and current["status"] == "running"


def test_reopen_done_workflow_goes_to_review(conn):
    """终止期间工作流已完成：重开进入最终评审，不重新规划。"""
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    conn.execute("UPDATE workflows SET status='done' WHERE id=?", (wf["id"],))
    conn.commit()
    tasks_service.cancel(conn, "T1")
    reopened = tasks_service.reopen(conn, "T1")
    assert reopened["status"] == "in_review"


def _insert_role(conn, slug: str, kind: str = "member") -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO roles (slug, display_name, home_path, definition_json, "
        "created_at, updated_at, enabled) VALUES (?,?,?,?,?,?,1)",
        (slug, slug, os.path.join(tempfile.gettempdir(), slug), json.dumps({"kind": kind}), now, now))
    conn.commit()


def _issue_board_task(conn, reviewer: str = "auditor") -> None:
    """把 T1 切到启用问题板，并指定 reviewer（workflow 必须覆盖该角色）。"""
    now = now_iso()
    conn.execute(
        "UPDATE tasks SET issue_board_enabled=1, status='in_progress' WHERE id='T1'")
    conn.execute(
        "INSERT INTO task_reviewers (task_id, role_slug, source, added_at) VALUES (?,?,?,?)",
        ("T1", reviewer, "human", now))
    conn.commit()
    findings_service.ensure_board(conn, "T1")
    conn.commit()


def _board_completed(conn) -> None:
    now = now_iso()
    conn.execute(
        "UPDATE task_finding_boards SET status='completed', summary='未发现安全问题', "
        "completed_by='auditor', completed_at=?, updated_at=? WHERE task_id='T1'",
        (now, now))
    conn.commit()


def test_issue_board_gate_waits_for_board_after_workflow(conn):
    """workflow 先完成：问题板未完成时任务保持 in_progress；完成后进入 in_review。"""
    _issue_board_task(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "安全审计", "role": "auditor"}]})
    conn.execute(
        "UPDATE workflow_steps SET status='approved' WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],))
    conn.commit()

    wf_service._finalize_if_done(conn, wf["id"])
    task = conn.execute("SELECT status FROM tasks WHERE id='T1'").fetchone()
    assert task["status"] == "in_progress"
    run = conn.execute(
        "SELECT prompt FROM runs WHERE task_id='T1' AND role_slug='auditor' "
        "ORDER BY rowid DESC LIMIT 1").fetchone()
    assert run is not None and "[anvil:findings]" in (run["prompt"] or "")

    _board_completed(conn)
    assert wf_service.finalize_task_review_if_ready(conn, "T1") is True
    task = conn.execute("SELECT status FROM tasks WHERE id='T1'").fetchone()
    assert task["status"] == "in_review"
    row = conn.execute(
        "SELECT payload_json FROM activities WHERE task_id='T1' AND kind='mention' "
        "ORDER BY id DESC LIMIT 1").fetchone()
    message = json.loads(row["payload_json"])["message"]
    assert "问题板（安全发现清单）" in message


def test_issue_board_gate_allows_review_when_board_finished_first(conn):
    """问题板先完成：workflow 完成时直接进入 in_review。"""
    _issue_board_task(conn)
    _board_completed(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "安全审计", "role": "auditor"}]})
    conn.execute(
        "UPDATE workflow_steps SET status='approved' WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],))
    conn.commit()

    wf_service._finalize_if_done(conn, wf["id"])
    task = conn.execute("SELECT status FROM tasks WHERE id='T1'").fetchone()
    assert task["status"] == "in_review"


def test_finalize_does_not_dispatch_findings_for_pending_child(conn):
    """非问题板的阻塞原因（未完成子任务）不得给 reviewer 派 findings run。"""
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,parent_id,created_at,updated_at) "
        "VALUES ('C-FINAL','child','todo','T1',?,?)", (now, now))
    conn.commit()
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    conn.execute(
        "UPDATE workflow_steps SET status='approved' WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],))
    conn.commit()

    wf_service._finalize_if_done(conn, wf["id"])

    assert conn.execute(
        "SELECT status FROM tasks WHERE id='T1'").fetchone()["status"] == "in_progress"
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM runs WHERE task_id='T1'").fetchone()["n"] == 0


def test_finalize_does_not_dispatch_findings_when_child_blocks_before_board(conn):
    """pending_child 在 phase 顺序上先于问题板：两者同时阻塞时不得派 findings。"""
    _issue_board_task(conn)
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,parent_id,created_at,updated_at) "
        "VALUES ('C-PRIORITY','child','todo','T1',?,?)", (now, now))
    conn.commit()
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "安全审计", "role": "auditor"}]})
    conn.execute(
        "UPDATE workflow_steps SET status='approved' WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],))
    conn.commit()

    wf_service._finalize_if_done(conn, wf["id"])

    assert conn.execute(
        "SELECT status FROM tasks WHERE id='T1'").fetchone()["status"] == "in_progress"
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM runs WHERE task_id='T1'").fetchone()["n"] == 0


def test_issue_board_requires_reviewer_in_workflow(conn):
    """reviewer 必须被 workflow 覆盖，否则草案直接拒绝。"""
    _issue_board_task(conn)
    with pytest.raises(ConflictError):
        wf_service.create_workflow(conn, "T1", {"steps": [
            {"id": "S1", "title": "实现", "role": "dev"}]})


def test_issue_board_cannot_complete_while_workflow_running(conn):
    """多切片/多步骤执行中不得提前 complete，否则后续切片无法写入 finding。"""
    _issue_board_task(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "安全审计", "role": "auditor"}]})
    with pytest.raises(ConflictError):
        findings_service.complete_board(conn, "T1", "auditor", "第一轮就收口")

    conn.execute("UPDATE workflows SET status='done' WHERE id=?", (wf["id"],))
    conn.commit()
    board = findings_service.complete_board(conn, "T1", "auditor", "全部切片完成")
    assert board["status"] == "completed"


def test_late_finding_reopens_prematurely_completed_board(conn):
    """历史/异常数据：流程未完成但问题板已 completed，写入 finding 时自动重开。"""
    _issue_board_task(conn)
    now = now_iso()
    conn.execute(
        "UPDATE task_finding_boards SET status='completed', summary='过早完成', "
        "completed_by='auditor', completed_at=?, updated_at=? WHERE task_id='T1'",
        (now, now))
    conn.commit()

    finding = findings_service.create_finding(
        conn, "T1", "auditor", {"title": "第二片新发现"})
    assert finding["status"] == "draft"
    assert findings_service.board_status(conn, "T1") == "in_progress"
    row = conn.execute(
        "SELECT reopened_by, summary FROM task_finding_boards WHERE task_id='T1'"
    ).fetchone()
    assert row["reopened_by"] == "auditor"
    assert row["summary"] == "过早完成"


def test_final_review_notification_uses_real_sender(conn):
    """@human 的最终评审通知由 planner/Cindy 发出，human 才能 @ 回去答复。"""
    _insert_role(conn, "cindy", "onboarding")
    _insert_role(conn, "dev")
    conn.execute("UPDATE tasks SET planner='cindy' WHERE id='T1'")
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [{"id": "S1", "title": "x", "role": "dev"}]})
    conn.execute(
        "UPDATE workflow_steps SET status='approved' WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],))
    conn.commit()
    wf_service._finalize_if_done(conn, wf["id"])
    row = conn.execute(
        "SELECT role_slug, payload_json FROM activities "
        "WHERE task_id='T1' AND kind='mention' ORDER BY id DESC LIMIT 1").fetchone()
    assert row is not None
    assert row["role_slug"] == "cindy"
    # E4a: final review is a parked notification, not an inbox todo.
    assert_mention_intent(
        json.loads(row["payload_json"]), reply_required=False, park_run=True)


def test_notification_sender_prefers_assignee_creator(conn):
    from anvil.services import roles as roles_service

    _insert_role(conn, "cindy", "onboarding")
    _insert_role(conn, "dev")
    conn.execute(
        "INSERT INTO task_assignees (task_id, role_slug, joined_at) VALUES ('T1','dev',?)",
        (now_iso(),))
    conn.commit()
    assert roles_service.notification_sender(conn, "T1", "agent:dev") == "dev"
    # 未绑定/未知的 creator 回退到 Cindy
    assert roles_service.notification_sender(conn, "T1", "orchestrator") == "cindy"


def test_create_workflow_rejects_terminal_task(conn):
    """done/closed 任务不能被批准启动新 workflow。"""
    conn.execute("UPDATE tasks SET status='closed' WHERE id='T1'")
    conn.commit()
    with pytest.raises(ConflictError):
        wf_service.create_workflow(conn, "T1", {"steps": [
            {"id": "S1", "title": "x", "role": "dev"}]})


def test_retry_prompt_includes_recovery_reason(conn):
    """自动恢复重跑时，步骤提示要带上次失败原因，避免 agent 重复踩坑。"""
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    conn.execute(
        "UPDATE workflow_steps SET recovery_count=2, failure_reason='platform_timeout' "
        "WHERE workflow_id=? AND step_id='S1'", (wf["id"],))
    conn.commit()
    step = next(s for s in wf_service.get_workflow(conn, wf["id"])["steps"]
                if s["step_id"] == "S1")
    prompt = wf_service.step_prompt(wf_service.get_workflow(conn, wf["id"]), step,
                                    {"title": "t", "description": "d"})
    assert "自动恢复" in prompt and "platform_timeout" in prompt


def test_human_retry_rejects_non_failed_step(conn):
    """只有 failed/rejected 步骤可以人工重试，避免把已批准/运行中步骤打回。"""
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    conn.execute(
        "UPDATE workflow_steps SET status='approved' WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],))
    conn.commit()
    with pytest.raises(ConflictError):
        wf_service.retry_step(conn, wf["id"], "S1")


def test_human_retry_resets_recovery_budget(conn):
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    conn.execute(
        "UPDATE workflow_steps SET status='failed', recovery_count=5, "
        "next_retry_at='2999-01-01T00:00:00+00:00' "
        "WHERE workflow_id=? AND step_id='S1'", (wf["id"],))
    conn.commit()
    wf_service.retry_step(conn, wf["id"], "S1")
    step = next(s for s in wf_service.get_workflow(conn, wf["id"])["steps"] if s["step_id"] == "S1")
    assert step["status"] == "pending"
    assert step["recovery_count"] == 0
    assert step["next_retry_at"] is None


# ---- 切片闭环：scope → execute[...] → verify → fix → verify2 → decide ----

SLICED = {
    "feedback_rules": ["审计风险升级 @human"],
    "slices": [
        {
            "id": "A",
            "title": "认证模块",
            "execute_role": "auditor",
            "verify_role": "reviewer",
            "fix_role": "developer",
            "decision_role": "lead",
            "execute_steps": [
                {"id": "static", "title": "静态审计", "acceptance": ["覆盖入口"]},
                {"id": "poc", "title": "PoC 复现", "acceptance": ["可复现"]},
            ],
            "verify": {"acceptance": ["独立复现"]},
        },
        {
            "id": "B",
            "title": "支付模块",
            "execute_role": "auditor",
            "verify_role": "reviewer",
            "fix_role": "developer",
            "decision_role": "lead",
        },
    ],
}


def _finish(conn, wf: dict, sid: str, summary: str = "done") -> dict:
    step = _step(wf_service.get_workflow(conn, wf["id"]), sid)
    task_id = str(wf.get("task_id") or "T1")
    root = config.TASK_WORKSPACES_DIR / task_id
    evidence_file = root / ".anvil" / "contract-evidence.md"
    if not evidence_file.exists():
        evidence_file.parent.mkdir(parents=True, exist_ok=True)
        evidence_file.write_text("evidence", encoding="utf-8")
    return wf_service.submit_step(
        conn, wf["id"], sid, step["role_slug"], summary,
        evidence=[{"kind": "file", "ref": ".anvil/contract-evidence.md"}])


def test_slices_expand_to_per_slice_loop(conn):
    wf = wf_service.create_workflow(conn, "T1", SLICED)
    assert [s["step_id"] for s in wf["steps"]] == [
        "A.scope", "A.static", "A.poc", "A.verify", "A.fix", "A.verify2", "A.decide",
        "B.scope", "B.execute", "B.verify", "B.fix", "B.verify2", "B.decide",
    ]
    assert _step(wf, "A.poc")["depends_on"] == ["A.static"]
    assert _step(wf, "A.verify")["depends_on"] == ["A.static", "A.poc"]
    assert _step(wf, "A.decide")["kind"] == "decision"
    assert _step(wf, "A.decide")["role_slug"] == "lead"
    assert _step(wf, "A.decide")["on_reject"] == ["A.fix", "A.verify2"]
    # 切片决策未显式给上限时默认不限（-1）。
    assert _step(wf, "A.decide")["max_rework"] == -1
    # 下一片只在上一片决策之后开工
    assert _step(wf, "B.scope")["depends_on"] == ["A.decide"]


def test_decision_reject_loops_fix_and_verify2_then_unlocks_next_slice(conn):
    wf = wf_service.create_workflow(conn, "T1", SLICED)
    assert _advance(conn, wf) == ["A.scope"]
    started: list[str] = []
    for sid in ("A.scope", "A.static", "A.poc", "A.verify", "A.fix", "A.verify2"):
        wf = _finish(conn, wf, sid)
        started = _advance(conn, wf)
    assert started == ["A.decide"]

    # 决策打回：fix/verify2/decide 回到 pending，计数 +1
    wf = wf_service.decide_step(conn, wf["id"], "A.decide", "lead", False, "证据不足")
    assert _step(wf, "A.fix")["status"] == "pending"
    assert _step(wf, "A.verify2")["status"] == "pending"
    assert _step(wf, "A.decide")["status"] == "pending"
    assert _step(wf, "A.decide")["rework_count"] == 1

    # 返工闭环重跑 fix → verify2 → decide
    assert _advance(conn, wf) == ["A.fix"]
    wf = _finish(conn, wf, "A.fix")
    assert _advance(conn, wf) == ["A.verify2"]
    wf = _finish(conn, wf, "A.verify2")
    assert _advance(conn, wf) == ["A.decide"]

    # 通过后下一片才解锁
    wf = wf_service.decide_step(conn, wf["id"], "A.decide", "lead", True, "通过")
    assert _advance(conn, wf) == ["B.scope"]
    assert _step(wf_service.get_workflow(conn, wf["id"]), "B.scope")["status"] == "running"


def test_step_transitions_publish_activities(conn):
    wf = wf_service.create_workflow(conn, "T1", SLICED)
    _advance(conn, wf)
    payloads = [json.loads(r["payload_json"]) for r in conn.execute(
        "SELECT payload_json FROM activities WHERE task_id='T1' AND kind='step' ORDER BY id"
    ).fetchall()]
    # slice_id 是 cycle_key（切片 A），不再写 step_id（A.scope）。
    assert any(p["slice_id"] == "A" and p["status"] == "running" for p in payloads)

    wf = _finish(conn, wf, "A.scope", "范围确认")
    payloads = [json.loads(r["payload_json"]) for r in conn.execute(
        "SELECT payload_json FROM activities WHERE task_id='T1' AND kind='step' ORDER BY id"
    ).fetchall()]
    assert any(p["slice_id"] == "A" and p["status"] == "approved"
               and p.get("summary") == "范围确认" for p in payloads)


def test_step_activity_slice_id_is_cycle_key_not_step_id(conn):
    """活动 payload 的 slice_id 是切片坐标；loop/切片步骤的 step_id 不同。"""
    from anvil.services.workflow_common import _step_activity

    _step_activity(
        conn, "T1", "developer",
        {"step_id": "S1", "cycle_key": "A.implement", "title": "实现"},
        "running")
    row = conn.execute(
        "SELECT payload_json FROM activities WHERE task_id='T1' AND kind='step' "
        "ORDER BY id DESC LIMIT 1").fetchone()
    payload = json.loads(row["payload_json"])
    assert payload["slice_id"] == "A.implement"
    assert payload["slice_id"] != "S1"


def test_large_flat_workflow_without_decision_is_rejected(conn):
    steps = [
        {"id": f"S{i}", "title": f"step {i}",
         "role": ("pm", "developer", "tester")[i % 3],
         "depends_on": [f"S{i - 1}"] if i > 1 else []}
        for i in range(1, 9)
    ]
    with pytest.raises(ConflictError, match="flat serial chain"):
        wf_service.create_workflow(conn, "T1", {"steps": steps})


def test_delete_task_cascades_workflow(conn):
    wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    assert conn.execute("SELECT COUNT(*) AS n FROM workflows").fetchone()["n"] == 1
    tasks_service.delete(conn, "T1", force=True)
    assert tasks_service.get(conn, "T1") is None
    assert conn.execute("SELECT COUNT(*) AS n FROM workflows").fetchone()["n"] == 0
    assert conn.execute("SELECT COUNT(*) AS n FROM workflow_steps").fetchone()["n"] == 0


def test_startup_cleanup_removes_orphan_workflow(conn):
    """历史 delete 遗留的 workflow 在启动清理时被移除。"""
    from anvil.main import _cleanup_orphans

    wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    # 模拟旧版本：直接删 task，未级联 workflow
    conn.execute("DELETE FROM tasks WHERE id='T1'")
    conn.commit()
    _cleanup_orphans(conn)
    assert conn.execute("SELECT COUNT(*) AS n FROM workflows").fetchone()["n"] == 0
    assert conn.execute("SELECT COUNT(*) AS n FROM workflow_steps").fetchone()["n"] == 0


DYNAMIC_WF = {
    "feedback_rules": ["P0 立即 @human"],
    "steps": [
        {"id": "P1", "title": "项目盘点与切片", "role": "lead", "kind": "plan_slices",
         "instructions": "盘点项目并切片", "acceptance": ["切片可独立闭环"]},
        {"id": "F1", "title": "最终报告", "role": "lead", "depends_on": ["P1"],
         "instructions": "汇总所有切片结论", "acceptance": ["报告完整"]},
    ],
    "loop": {
        "from": "P1",
        "execute": {"role": "auditor", "instructions": "执行审计"},
        "verify": {"role": "reviewer", "instructions": "独立复核"},
        "fix": {"role": "developer", "instructions": "修复与补证"},
        "verify2": {"role": "reviewer", "instructions": "复验"},
        "decide": {"role": "lead", "instructions": "切片决策", "max_rework": 2},
    },
}

DYNAMIC_PLAN = {
    "rationale": "按模块切片",
    "slices": [
        {"id": "auth", "title": "认证模块", "scope_paths": ["src/auth/**"],
         "acceptance": ["认证入口覆盖"],
         "execute_steps": [
             {"id": "static", "title": "静态审计", "acceptance": ["覆盖入口"]},
             {"id": "poc", "title": "PoC 复现", "acceptance": ["可复现"]},
         ]},
        {"id": "pay", "title": "支付模块", "scope_paths": ["src/pay/**"]},
    ],
}


def test_dynamic_slice_plan_expands_loops_and_rewires_final_step(conn):
    wf = wf_service.create_workflow(conn, "T1", DYNAMIC_WF)
    assert _advance(conn, wf) == ["P1"]  # 先跑切片计划

    wf = wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", DYNAMIC_PLAN)
    by_id = {s["step_id"]: s for s in wf["steps"]}
    # 静态步骤先落库，切片步骤在计划提交后追加（rowid 顺序）
    assert [s["step_id"] for s in wf["steps"]] == [
        "P1", "F1",
        "P1.auth.static", "P1.auth.poc", "P1.auth.verify", "P1.auth.fix",
        "P1.auth.verify2", "P1.auth.decide",
        "P1.pay.execute", "P1.pay.verify", "P1.pay.fix",
        "P1.pay.verify2", "P1.pay.decide",
    ]
    assert by_id["P1"]["status"] == "approved"
    assert "2 片" in by_id["P1"]["summary"]
    assert by_id["P1.auth.verify"]["depends_on"] == ["P1.auth.static", "P1.auth.poc"]
    assert by_id["P1.auth.decide"]["kind"] == "decision"
    assert by_id["P1.auth.decide"]["on_reject"] == ["P1.auth.fix", "P1.auth.verify2"]
    assert by_id["P1.auth.decide"]["source_step_id"] == "P1"
    assert by_id["P1.auth.decide"]["cycle_key"] == "auth"
    # 下一片在上一片 decide 之后；最终步骤改挂到最后一片 decide
    assert by_id["P1.pay.execute"]["depends_on"] == ["P1.auth.decide"]
    assert by_id["F1"]["depends_on"] == ["P1.pay.decide"]
    # 决策 prompt 汇总整片（按 slice_key 而非 plan 步骤前缀）
    prompt = wf_service.step_prompt(
        wf, by_id["P1.auth.decide"], {"title": "审计", "description": "大型项目"})
    assert "所属切片 auth" in prompt
    assert "P1.auth.static" in prompt and "P1.auth.verify2" in prompt
    assert "P1.pay" not in prompt
    assert _advance(conn, wf) == ["P1.auth.static"]


def test_dynamic_slice_loop_reject_then_next_slice(conn):
    wf = wf_service.create_workflow(conn, "T1", DYNAMIC_WF)
    _advance(conn, wf)
    wf = wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", DYNAMIC_PLAN)
    assert _advance(conn, wf) == ["P1.auth.static"]

    for sid in ("P1.auth.static", "P1.auth.poc", "P1.auth.verify",
                "P1.auth.fix", "P1.auth.verify2"):
        wf = _finish(conn, wf, sid)
        _advance(conn, wf)
    assert _step(wf_service.get_workflow(conn, wf["id"]), "P1.auth.decide")["status"] == "running"

    wf = wf_service.decide_step(conn, wf["id"], "P1.auth.decide", "lead", False, "证据不足")
    assert _step(wf, "P1.auth.fix")["status"] == "pending"
    assert _step(wf, "P1.auth.verify2")["status"] == "pending"
    assert _step(wf, "P1.auth.decide")["rework_count"] == 1

    assert _advance(conn, wf) == ["P1.auth.fix"]
    wf = _finish(conn, wf, "P1.auth.fix")
    assert _advance(conn, wf) == ["P1.auth.verify2"]
    wf = _finish(conn, wf, "P1.auth.verify2")
    assert _advance(conn, wf) == ["P1.auth.decide"]
    wf = wf_service.decide_step(conn, wf["id"], "P1.auth.decide", "lead", True, "通过")
    assert _advance(conn, wf) == ["P1.pay.execute"]
    # 最终报告仍要等最后一片决策通过
    assert _step(wf_service.get_workflow(conn, wf["id"]), "F1")["status"] == "pending"


def test_slice_plan_blocked_while_workflow_revision_pending(conn):
    """Cindy 的新 workflow 待审时，旧 loop 下不得继续展开切片。"""
    wf = wf_service.create_workflow(conn, "T1", DYNAMIC_WF)
    _advance(conn, wf)
    board_service.create_draft(
        conn, goal="修订 loop", source_task="T1", kind="workflow",
        tree={"steps": [{"id": "S1", "title": "新结构", "role": "lead"}]})
    with pytest.raises(ConflictError, match="revision is pending"):
        wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", DYNAMIC_PLAN)
    assert _step(wf_service.get_workflow(conn, wf["id"]), "P1")["status"] == "running"


def test_dynamic_slice_plan_is_idempotent(conn):
    wf = wf_service.create_workflow(conn, "T1", DYNAMIC_WF)
    _advance(conn, wf)
    first = wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", DYNAMIC_PLAN)
    second = wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", DYNAMIC_PLAN)
    assert len(first["steps"]) == len(second["steps"])


def test_dynamic_plan_with_zero_slices_unblocks_final_step(conn):
    wf = wf_service.create_workflow(conn, "T1", DYNAMIC_WF)
    _advance(conn, wf)
    wf = wf_service.apply_slice_plan(
        conn, wf["id"], "P1", "lead", {"slices": [], "rationale": "项目为空"})
    assert _step(wf, "P1")["status"] == "approved"
    assert _step(wf, "F1")["depends_on"] == []
    assert _advance(conn, wf) == ["F1"]


def test_dynamic_slice_plan_rejects_role_overrides(conn):
    """运行期切片计划不能重新分配角色；loop 角色只能由 Cindy 定义。"""
    wf = wf_service.create_workflow(conn, "T1", DYNAMIC_WF)
    _advance(conn, wf)
    bad = {"slices": [{"id": "auth", "title": "认证", "execute_role": "auditor",
                       "verify_role": "auditor"}]}
    with pytest.raises(ConflictError, match="role fields are not allowed"):
        wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", bad)
    # execute_steps 也不能携带 role
    bad_step = {"slices": [{"id": "auth", "title": "认证", "execute_steps": [
        {"id": "static", "title": "静态审计", "role": "auditor"}]}]}
    with pytest.raises(ConflictError, match="must not specify a role"):
        wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", bad_step)
    # 校验失败不应把计划步骤标记完成，角色可修正后重试
    step = _step(wf_service.get_workflow(conn, wf["id"]), "P1")
    assert step["status"] == "running"


def test_dynamic_slice_plan_uses_loop_roles(conn):
    """切片只提供工作粒度，生成步骤的角色必须来自 loop 模板。"""
    wf = wf_service.create_workflow(conn, "T1", DYNAMIC_WF)
    _advance(conn, wf)
    wf = wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", DYNAMIC_PLAN)
    by_id = {s["step_id"]: s for s in wf["steps"]}
    assert by_id["P1.auth.static"]["role_slug"] == "auditor"
    assert by_id["P1.auth.verify"]["role_slug"] == "reviewer"
    assert by_id["P1.auth.fix"]["role_slug"] == "developer"
    assert by_id["P1.auth.verify2"]["role_slug"] == "reviewer"
    assert by_id["P1.auth.decide"]["role_slug"] == "lead"


def test_dynamic_workflow_must_cover_all_bound_roles(conn):
    """loop workflow 必须让任务绑定的每个角色都出现在步骤/阶段中。"""
    from anvil.services import roles as roles_service
    for slug in ("pm", "developer", "tester"):
        roles_service.create(conn, slug=slug, display_name=slug, definition={})
    task = tasks_service.create(conn, title="覆盖检查", assignees=["pm", "developer", "tester"])
    definition = {
        "steps": [
            {"id": "P1", "title": "盘点", "role": "pm", "kind": "plan_slices"},
            {"id": "F1", "title": "报告", "role": "pm", "depends_on": ["P1"]},
        ],
        "loop": {
            "from": "P1",
            "execute": {"role": "developer"},
            "verify": {"role": "pm"},
            # decide 必须与 verify 分离（v1.62）；这里用未绑定角色，只为验证
            # 任务绑定角色覆盖检查仍会报告 tester。
            "decide": {"role": "lead"},
        },
    }
    with pytest.raises(ConflictError, match="missing: tester"):
        wf_service.create_workflow(conn, task["id"], definition)


def test_plan_slices_prompt_uses_step_plan(conn):
    wf = wf_service.create_workflow(conn, "T1", DYNAMIC_WF)
    prompt = wf_service.step_prompt(
        wf, _step(wf, "P1"), {"title": "审计", "description": "大型项目"})
    assert "切片计划职责" in prompt
    assert "anvil step plan" in prompt
    assert "execute → verify → fix → verify2 → decide" in prompt
    assert "不得指定角色" in prompt
    assert "--to cindy" in prompt


def test_dynamic_slice_plan_rejects_unknown_dependency(conn):
    wf = wf_service.create_workflow(conn, "T1", DYNAMIC_WF)
    _advance(conn, wf)
    bad = {"slices": [{"id": "auth", "title": "认证", "execute_steps": [
        {"id": "static", "title": "静态审计", "depends_on": ["missing"]}]}]}
    with pytest.raises(ConflictError, match="unknown dependency"):
        wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", bad)
    assert _step(wf_service.get_workflow(conn, wf["id"]), "P1")["status"] == "running"


def test_plan_slices_step_cannot_submit(conn):
    wf = wf_service.create_workflow(conn, "T1", DYNAMIC_WF)
    _advance(conn, wf)
    with pytest.raises(ConflictError, match="use `anvil step plan`"):
        wf_service.submit_step(conn, wf["id"], "P1", "lead", "done")


def test_decision_prompt_lists_whole_slice_outputs(conn):
    wf = wf_service.create_workflow(conn, "T1", SLICED)
    for sid, summary in (("A.scope", "范围已确认"), ("A.static", "静态审计完成"),
                         ("A.poc", "PoC 已复现")):
        conn.execute(
            "UPDATE workflow_steps SET status='approved', summary=? "
            "WHERE workflow_id=? AND step_id=?", (summary, wf["id"], sid))
    conn.commit()
    wf = wf_service.get_workflow(conn, wf["id"])
    prompt = wf_service.step_prompt(wf, _step(wf, "A.decide"),
                                    {"title": "代码审计", "description": "审计大型项目"})
    for sid, summary in (("A.scope", "范围已确认"), ("A.static", "静态审计完成"),
                         ("A.poc", "PoC 已复现")):
        assert sid in prompt
        assert summary in prompt
    assert "anvil step decide" in prompt


def test_role_busy_on_another_task_blocks_new_step(conn):
    """角色在别的任务上仍有活跃 run 时，本任务的步骤保持 pending；空出后再派发。"""
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T2','另一个任务','todo',?,?)", (now, now))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
        "VALUES ('R-OTHER', 'developer', 'T1', 'running', ?)", (now,))
    conn.commit()

    wf = wf_service.create_workflow(conn, "T2", {
        "steps": [{"id": "S1", "title": "实现", "role": "developer", "depends_on": []}]
    })
    assert _advance(conn, wf) == []  # developer 正在 T1 上工作

    conn.execute("UPDATE runs SET status='suspended' WHERE id='R-OTHER'")
    conn.commit()
    assert _advance(conn, wf) == ["S1"]  # 角色空出后本任务才能开始

def test_advance_is_serialized(conn):
    """scheduler 与 API 同时 advance 时，同一步骤只能被 starter 拉起一次。"""
    db_path = conn.execute("PRAGMA database_list").fetchone()["file"]
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [{"id": "S1", "title": "基线", "role": "pm", "depends_on": []}]
    })
    conn.commit()
    started: list[str] = []
    barrier = threading.Barrier(2)

    def starter(role, task_id, prompt, step):
        started.append(step["step_id"])
        time.sleep(0.05)
        return {"id": "run-S1"}

    def run():
        barrier.wait()
        # 每个线程独立连接：真实 scheduler/API 也是各自 open_conn。
        other = connect(db_path)
        try:
            wf_service.advance(other, wf["id"], starter=starter)
        finally:
            other.close()

    threads = [threading.Thread(target=run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert started == ["S1"]


def test_static_slice_steps_persist_cycle_key(conn):
    """静态 slices 也写 cycle_key；source_step_id 只属于运行期动态切片。"""
    definition = {"slices": [{
        "id": "A", "title": "模块 A",
        "execute_role": "developer", "verify_role": "tester",
        "decision_role": "pm",
    }]}
    wf = wf_service.create_workflow(
        conn, "T1", definition, enforce_role_coverage=False)
    assert wf["steps"]
    for step in wf["steps"]:
        assert step["cycle_key"] == "A"
        assert not step.get("source_step_id")


def test_advance_skips_when_task_lifecycle_lease_held(conn):
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    lease = leases_service.acquire(
        conn, "workflow", "lifecycle:T1", holder_type="system",
        holder="workflow", commit=True)
    started: list = []
    result = wf_service.advance(
        conn, wf["id"],
        starter=lambda *a: started.append(a) or {"id": "r1"})
    assert result["busy"] is True
    assert started == []
    leases_service.release(conn, lease["id"])
    result = wf_service.advance(
        conn, wf["id"],
        starter=lambda *a: started.append(a) or {"id": "r1"})
    assert result["busy"] is False
    assert started


def test_advance_busy_across_connections(conn):
    """另一个连接持有 task 生命周期 lease 时，advance 必须跳过。"""
    path = conn.execute("PRAGMA database_list").fetchone()["file"]
    other = connect(path)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    lease = leases_service.acquire(
        other, "workflow", "lifecycle:T1", holder_type="system",
        holder="workflow", commit=True)
    try:
        started: list = []
        result = wf_service.advance(
            conn, wf["id"],
            starter=lambda *a: started.append(a) or {"id": "r1"})
        assert result["busy"] is True
        assert started == []
    finally:
        leases_service.release(other, lease["id"], commit=True)
        other.close()
    result = wf_service.advance(
        conn, wf["id"], starter=lambda *a: {"id": "r1"})
    assert result["busy"] is False


def test_create_workflow_reopens_in_review_task(conn):
    now = now_iso()
    conn.execute("UPDATE tasks SET status='in_review' WHERE id='T1'")
    conn.execute(
        "INSERT INTO task_role_claims (task_id, role_slug, status, updated_at) "
        "VALUES ('T1','dev','submitted',?)", (now,))
    conn.commit()
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    assert wf["status"] == "running"
    assert conn.execute(
        "SELECT status FROM tasks WHERE id='T1'").fetchone()["status"] == "in_progress"
    claim = conn.execute(
        "SELECT status FROM task_role_claims WHERE task_id='T1' AND role_slug='dev'"
    ).fetchone()
    assert claim["status"] == "working"


def test_task_submit_requires_force_to_terminate_running_workflow(conn):
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})
    with pytest.raises(ConflictError):
        tasks_service.submit(conn, "T1", summary="x", role=None)
    task = tasks_service.submit(
        conn, "T1", summary="x", role=None, force_terminate_workflow=True)
    assert task["status"] == "in_review"
    assert wf_service.get_workflow(conn, wf["id"])["status"] == "terminated"


def test_task_submit_notifies_human_as_parked_review_request(conn):
    """E4a: submit-for-review is a notification (not a todo) that parks the run."""
    conn.execute("UPDATE tasks SET status='in_progress' WHERE id='T1'")
    conn.execute(
        "INSERT INTO task_assignees (task_id, role_slug, joined_at) VALUES ('T1','dev',?)",
        (now_iso(),))
    conn.commit()
    tasks_service.submit(conn, "T1", summary="完成", role=None)

    payload = last_mention_payload(conn, "T1")
    assert_mention_intent(payload, reply_required=False, park_run=True)


def test_task_review_rejects_running_workflow(conn):
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})
    conn.execute("UPDATE tasks SET status='in_review' WHERE id='T1'")
    conn.commit()
    with pytest.raises(ConflictError):
        tasks_service.review(conn, "T1", True)


def test_max_rework_ceiling_defaults_to_off(conn):
    """#371: default config leaves unlimited (-1) rework untouched."""
    assert config.MAX_REWORK_CEILING == 0
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "D1", "title": "决策", "role": "lead", "kind": "decision",
         "depends_on": ["S1"], "on_reject": ["S1"], "max_rework": -1},
    ]})
    assert _steps_by_id(conn, wf["id"])["D1"]["max_rework"] == -1


def test_max_rework_ceiling_clamps_unlimited_on_create(conn, monkeypatch):
    """#371: a configured ceiling rewrites -1 to the ceiling at creation time."""
    monkeypatch.setattr(config, "MAX_REWORK_CEILING", 2)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "D1", "title": "决策", "role": "lead", "kind": "decision",
         "depends_on": ["S1"], "on_reject": ["S1"], "max_rework": -1},
    ]})
    assert _steps_by_id(conn, wf["id"])["D1"]["max_rework"] == 2
    event = conn.execute(
        "SELECT payload_json FROM events WHERE event_type='workflow.rework_ceiling_clamped' "
        "AND workflow_id=? AND step_id='D1'", (wf["id"],)).fetchone()
    assert event is not None
    payload = json.loads(event["payload_json"])
    assert payload["requested_max_rework"] == -1
    assert payload["effective_max_rework"] == 2


def test_max_rework_ceiling_does_not_touch_finite_limits(conn, monkeypatch):
    """#371: the ceiling only clamps unlimited (-1), never finite budgets."""
    monkeypatch.setattr(config, "MAX_REWORK_CEILING", 2)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "D1", "title": "决策", "role": "lead", "kind": "decision",
         "depends_on": ["S1"], "on_reject": ["S1"], "max_rework": 5},
    ]})
    assert _steps_by_id(conn, wf["id"])["D1"]["max_rework"] == 5


def test_max_rework_ceiling_clamps_existing_unlimited_on_advance(conn, monkeypatch):
    """#371: existing -1 rows are clamped when the workflow next advances."""
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "D1", "title": "决策", "role": "lead", "kind": "decision",
         "depends_on": ["S1"], "on_reject": ["S1"], "max_rework": -1},
    ]})
    assert _steps_by_id(conn, wf["id"])["D1"]["max_rework"] == -1

    monkeypatch.setattr(config, "MAX_REWORK_CEILING", 2)
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})

    assert _steps_by_id(conn, wf["id"])["D1"]["max_rework"] == 2
    event = conn.execute(
        "SELECT payload_json FROM events WHERE event_type='workflow.rework_ceiling_clamped' "
        "AND workflow_id=? AND step_id='D1'", (wf["id"],)).fetchone()
    assert event is not None
    assert json.loads(event["payload_json"])["effective_max_rework"] == 2


def test_unlimited_rework_never_exhausts(conn, monkeypatch):
    """max_rework=-1 表示不限次数：关闭 H9 阈值后一直自动打回返工。"""
    monkeypatch.setattr(config, "HITL_REWORK_ESCALATE_AFTER", 0)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "D1", "title": "决策", "role": "lead", "kind": "decision",
         "depends_on": ["S1"], "on_reject": ["S1"], "max_rework": -1},
    ]})
    conn.execute(
        "UPDATE workflow_steps SET status='approved' WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],))
    conn.execute(
        "UPDATE workflow_steps SET status='running', rework_count=7 "
        "WHERE workflow_id=? AND step_id='D1'", (wf["id"],))
    conn.commit()
    wf_service.decide_step(conn, wf["id"], "D1", "lead", False, "继续改")
    steps = _steps_by_id(conn, wf["id"])
    assert steps["D1"]["status"] == "pending"
    assert steps["D1"]["failure_reason"] is None
    assert steps["D1"]["rework_count"] == 8
    assert steps["S1"]["status"] == "pending"


def test_decision_reject_records_rework_targets_and_acceptance_criteria(conn):
    """H9: a reject carries structured targets and acceptance criteria."""
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "D1", "title": "决策", "role": "lead", "kind": "decision",
         "depends_on": ["S1"], "on_reject": ["S1"], "max_rework": -1,
         "acceptance": ["回归测试通过"]},
    ]})
    conn.execute(
        "UPDATE workflow_steps SET status='approved' WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],))
    conn.execute(
        "UPDATE workflow_steps SET status='running' WHERE workflow_id=? AND step_id='D1'",
        (wf["id"],))
    conn.commit()

    wf_service.decide_step(
        conn, wf["id"], "D1", "lead", False, "证据不足",
        rework_targets=["S1"], acceptance_criteria=["补回归测试并附日志"])

    decision = reviews.decisions_for_step(conn, wf["id"], "D1")[-1]
    assert decision["decision"] == "reject"
    assert decision["rework_targets"] == ["S1"]
    assert decision["acceptance_criteria"] == ["补回归测试并附日志"]


def test_decision_reject_uses_explicit_target_and_resets_downstream(conn):
    """H9: an explicit target drives the reset, including its downstream closure."""
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "基线", "role": "dev"},
        {"id": "S2", "title": "实现", "role": "dev", "depends_on": ["S1"]},
        {"id": "D1", "title": "决策", "role": "lead", "kind": "decision",
         "depends_on": ["S2"], "on_reject": ["S1"], "max_rework": -1},
    ]})
    conn.execute(
        "UPDATE workflow_steps SET status='approved' WHERE workflow_id=? AND step_id IN ('S1','S2')",
        (wf["id"],))
    conn.execute(
        "UPDATE workflow_steps SET status='running' WHERE workflow_id=? AND step_id='D1'",
        (wf["id"],))
    conn.commit()

    wf_service.decide_step(
        conn, wf["id"], "D1", "lead", False, "只重做实现",
        rework_targets=["S2"], acceptance_criteria=["实现覆盖新口径"])

    steps = _steps_by_id(conn, wf["id"])
    assert steps["S2"]["status"] == "pending"
    assert steps["S1"]["status"] == "approved"  # not part of the affected scope
    assert steps["D1"]["status"] == "pending"
    assert steps["D1"]["rework_count"] == 1


def test_review_step_records_targets_and_acceptance_criteria(conn):
    """H9: human gate rejects record the same structured contract."""
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "S2", "title": "审核", "role": "qa", "gate": True,
         "depends_on": ["S1"], "acceptance": ["覆盖异常路径"]},
    ]})
    conn.execute(
        "UPDATE workflow_steps SET status='approved' WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],))
    conn.execute(
        "UPDATE workflow_steps SET status='submitted' WHERE workflow_id=? AND step_id='S2'",
        (wf["id"],))
    conn.commit()

    wf_service.review_step(
        conn, wf["id"], "S2", False, "缺少异常路径",
        rework_targets=["S1"], acceptance_criteria=["补异常路径用例"])

    decision = reviews.decisions_for_step(conn, wf["id"], "S2")[-1]
    assert decision["decision"] == "reject"
    assert decision["rework_targets"] == ["S1", "S2"]
    assert decision["acceptance_criteria"] == ["补异常路径用例"]
    steps = _steps_by_id(conn, wf["id"])
    assert steps["S2"]["rework_count"] == 1


def _decision_workflow(conn, *, max_rework=-1):
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "D1", "title": "决策", "role": "lead", "kind": "decision",
         "depends_on": ["S1"], "on_reject": ["S1"],
         "max_rework": max_rework},
    ]})
    conn.execute(
        "UPDATE workflow_steps SET status='approved' WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],))
    conn.commit()
    return wf


def _escalation_todos(conn, wid):
    return [todo for todo in human_todos_service.list_open(conn, kinds=["l1_gate"])
            if todo.action == "rework_escalation"
            and todo.object_id.startswith(f"{wid}:")]


def test_rework_below_threshold_keeps_the_automatic_loop(conn, monkeypatch):
    """H9: fewer consecutive rejects than the threshold behave as before."""
    monkeypatch.setattr(config, "HITL_REWORK_ESCALATE_AFTER", 3)
    wf = _decision_workflow(conn)
    conn.execute(
        "UPDATE workflow_steps SET status='running', rework_count=1 "
        "WHERE workflow_id=? AND step_id='D1'", (wf["id"],))
    conn.commit()

    wf_service.decide_step(
        conn, wf["id"], "D1", "lead", False, "还需要补一处",
        acceptance_criteria=["补齐边界用例"])

    steps = _steps_by_id(conn, wf["id"])
    assert steps["D1"]["status"] == "pending"
    assert steps["S1"]["status"] == "pending"
    assert steps["D1"]["failure_reason"] is None
    assert _escalation_todos(conn, wf["id"]) == []


def test_rework_threshold_creates_one_l1_escalation_todo(conn, monkeypatch):
    """H9: reaching the threshold stops the loop and raises one decision todo."""
    monkeypatch.setattr(config, "HITL_REWORK_ESCALATE_AFTER", 2)
    wf = _decision_workflow(conn)
    conn.execute(
        "UPDATE workflow_steps SET status='running', rework_count=1 "
        "WHERE workflow_id=? AND step_id='D1'", (wf["id"],))
    conn.commit()

    wf_service.decide_step(
        conn, wf["id"], "D1", "lead", False, "仍然缺回归证据",
        acceptance_criteria=["补回归证据"])

    steps = _steps_by_id(conn, wf["id"])
    assert steps["D1"]["status"] == "failed"
    assert steps["D1"]["failure_reason"] == "rework_escalated"
    assert steps["S1"]["status"] == "pending"
    todos = _escalation_todos(conn, wf["id"])
    assert len(todos) == 1
    todo = todos[0]
    assert todo.kind.value == "l1_gate"
    assert todo.object_type == "workflow_step"
    assert todo.object_id == f"{wf['id']}:D1"
    context = todo.context
    assert context["recent_rejections"]
    assert context["recent_rejections"][-1]["feedback"] == "仍然缺回归证据"
    assert context["recent_rejections"][-1]["acceptance_criteria"] == [
        "补回归证据"]
    assert context["current_state"]["status"] == "failed"
    assert context["recommended_action"] in (
        "continue_rework", "adjust_scope", "terminate")
    assert context["options"] == [
        "continue_rework", "adjust_scope", "terminate"]

    # Repeated rejections at the same decision point do not add a second todo.
    conn.execute(
        "UPDATE workflow_steps SET status='running' WHERE workflow_id=? AND step_id='D1'",
        (wf["id"],))
    conn.commit()
    wf_service.decide_step(conn, wf["id"], "D1", "lead", False, "同一个问题")
    assert len(_escalation_todos(conn, wf["id"])) == 1


def test_gate_review_threshold_stops_loop_and_escalates(conn, monkeypatch):
    monkeypatch.setattr(config, "HITL_REWORK_ESCALATE_AFTER", 2)
    monkeypatch.delenv("HUMAN_TODO_WRITE", raising=False)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "S2", "title": "审核", "role": "qa", "gate": True,
         "depends_on": ["S1"]},
    ]})
    conn.execute(
        "UPDATE workflow_steps SET status='approved' WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],))
    conn.execute(
        "UPDATE workflow_steps SET status='submitted', rework_count=1 "
        "WHERE workflow_id=? AND step_id='S2'", (wf["id"],))
    conn.commit()

    wf_service.review_step(
        conn, wf["id"], "S2", False, "仍然缺证据",
        rework_targets=["S1"], acceptance_criteria=["补证据"])

    steps = _steps_by_id(conn, wf["id"])
    assert steps["S2"]["status"] == "failed"
    assert steps["S2"]["failure_reason"] == "rework_escalated"
    assert steps["S1"]["status"] == "pending"
    todos = _escalation_todos(conn, wf["id"])
    assert len(todos) == 1
    assert todos[0].object_id == f"{wf['id']}:S2"
    assert todos[0].context["recent_rejections"][-1][
        "acceptance_criteria"] == ["补证据"]
    shadow = conn.execute(
        "SELECT COUNT(*) AS n FROM audit "
        "WHERE action='hitl.rework_escalation_shadow'").fetchone()["n"]
    assert shadow == 0


def test_rework_escalation_retry_continues_and_resolves_todo(conn, monkeypatch):
    """H9 continue path: the existing retry action restarts the loop."""
    monkeypatch.setattr(config, "HITL_REWORK_ESCALATE_AFTER", 2)
    wf = _decision_workflow(conn)
    conn.execute(
        "UPDATE workflow_steps SET status='running', rework_count=1 "
        "WHERE workflow_id=? AND step_id='D1'", (wf["id"],))
    conn.commit()
    wf_service.decide_step(conn, wf["id"], "D1", "lead", False, "缺证据")
    todo = _escalation_todos(conn, wf["id"])[0]

    wf_service.retry_step(conn, wf["id"], "D1")

    steps = _steps_by_id(conn, wf["id"])
    assert steps["D1"]["status"] == "pending"
    assert steps["D1"]["rework_count"] == 0
    assert human_todos_service.get(conn, todo.id).state.value == "resolved"


def test_rework_escalation_terminate_expires_todo(conn, monkeypatch):
    """H9 terminate path: ending the execution expires the pending decision."""
    monkeypatch.setattr(config, "HITL_REWORK_ESCALATE_AFTER", 2)
    wf = _decision_workflow(conn)
    conn.execute(
        "UPDATE workflow_steps SET status='running', rework_count=1 "
        "WHERE workflow_id=? AND step_id='D1'", (wf["id"],))
    conn.commit()
    wf_service.decide_step(conn, wf["id"], "D1", "lead", False, "缺证据")
    todo = _escalation_todos(conn, wf["id"])[0]

    wf_service.terminate_running_workflows(conn, "T1", "human terminated")

    assert human_todos_service.get(conn, todo.id).state.value == "expired"


@pytest.mark.parametrize("escalate", [False, True])
def test_decision_reject_cancels_pending_slice_decisions(
        conn, monkeypatch, escalate):
    """#430: reject cancels pending slice decisions on both pending and escalate."""
    from anvil.services import slice_decisions
    monkeypatch.setattr(
        config, "HITL_REWORK_ESCALATE_AFTER", 1 if escalate else 0)
    monkeypatch.setattr(
        slice_decisions, "blocked_for_slice", lambda *args, **kwargs: None)
    wf = _decision_workflow(conn)
    conn.execute(
        "UPDATE workflow_steps SET status='running', rework_count=0 "
        "WHERE workflow_id=? AND step_id='D1'", (wf["id"],))
    conn.execute(
        "INSERT INTO decision_requests (id, task_id, workflow_id, execution_no, "
        "slice_id, state, created_at) VALUES "
        "('DR-D1','T1',?,1,'D1','pending',?), "
        "('DR-OTHER','T1',?,1,'OTHER','pending',?)",
        (wf["id"], now_iso(), wf["id"], now_iso()))
    conn.commit()

    wf_service.decide_step(conn, wf["id"], "D1", "lead", False, "缺证据")

    steps = _steps_by_id(conn, wf["id"])
    if escalate:
        assert steps["D1"]["status"] == "failed"
        assert steps["D1"]["failure_reason"] == "rework_escalated"
    else:
        assert steps["D1"]["status"] == "pending"
    states = {row["id"]: row["state"] for row in conn.execute(
        "SELECT id, state FROM decision_requests")}
    assert states == {"DR-D1": "cancelled", "DR-OTHER": "pending"}


def test_rework_exhausted_retry_resets_on_reject_targets(conn):
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "D1", "title": "决策", "role": "lead", "kind": "decision",
         "depends_on": ["S1"], "on_reject": ["S1"], "max_rework": 1},
    ]})
    conn.execute(
        "UPDATE workflow_steps SET status='approved' WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],))
    conn.execute(
        "UPDATE workflow_steps SET status='running', rework_count=1 "
        "WHERE workflow_id=? AND step_id='D1'", (wf["id"],))
    conn.commit()
    wf_service.decide_step(conn, wf["id"], "D1", "lead", False, "打回")
    steps = _steps_by_id(conn, wf["id"])
    assert steps["D1"]["status"] == "failed"
    assert steps["D1"]["failure_reason"] == "rework_exhausted"
    assert steps["S1"]["status"] == "approved"
    payload = last_mention_payload(conn, "T1")
    message = payload["message"]
    assert "跳棋" in message
    assert "继续返工" in message and "最近反馈" in message
    # E4b: rework-exhausted escalation is an actionable todo with a persisted event.
    assert_mention_intent(payload, reply_required=True, park_run=True,
                          event="rework_exhausted")
    body = collect_inbox(conn)
    item = next(i for i in body["items"] if i["kind"] == "mention"
                and i["meta"].get("event") == "rework_exhausted")
    assert item["meta"]["reply_required"] is True
    assert body["count"] >= 1
    wf_service.retry_step(conn, wf["id"], "D1")
    steps = _steps_by_id(conn, wf["id"])
    assert steps["D1"]["status"] == "pending"
    assert steps["S1"]["status"] == "pending"
    assert steps["D1"]["rework_count"] == 0


def test_final_review_reject_without_assignee_is_an_actionable_todo(conn):
    """E4b: no-assignee final rejection asks a human to pick a rework role."""
    conn.execute("UPDATE tasks SET status='in_review' WHERE id='T1'")
    conn.commit()

    tasks_service.review(conn, "T1", False, role="human", feedback="请返工")

    payload = last_mention_payload(conn, "T1")
    assert_mention_intent(payload, reply_required=True, park_run=True)

    body = collect_inbox(conn)
    item = next(i for i in body["items"] if i["kind"] == "mention")
    assert item["meta"]["reply_required"] is True
    assert body["count"] >= 1


def test_self_delegation_submit_to_human_is_an_actionable_todo(conn):
    """E4b: same-role delegation submit asks the human delegator to accept."""
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,type,parent_id,parent_step_id,assignee,"
        "created_by,created_at,updated_at) VALUES "
        "('C-DEL','构造 PoC','in_progress','delegation','T1','S1','pm',"
        "'agent:pm',?,?)", (now, now))
    conn.commit()

    tasks_service.submit(conn, "C-DEL", summary="PoC 完成", role="pm")

    payload = last_mention_payload(conn, "C-DEL")
    assert_mention_intent(payload, reply_required=True, park_run=True)

    # The child task is in_review, so the surface is its review todo.
    body = collect_inbox(conn)
    assert any(i["task_id"] == "C-DEL" for i in body["items"])
    assert body["count"] >= 1


def test_review_step_rejects_plan_slice_as_rework_target(conn):
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [
            {"id": "P1", "title": "计划", "role": "dev",
             "kind": "plan_slices"},
            {"id": "S2", "title": "审核", "role": "qa", "gate": True,
             "depends_on": ["P1"]},
        ],
        "loop": {
            "from": "P1",
            "execute": {"role": "dev"},
            "verify": {"role": "qa"},
            "fix": {"role": "dev"},
            "verify2": {"role": "qa"},
            "decide": {"role": "lead"},
        },
    })
    conn.execute(
        "UPDATE workflow_steps SET status='approved' WHERE workflow_id=? AND step_id='P1'",
        (wf["id"],))
    conn.execute(
        "UPDATE workflow_steps SET status='submitted' WHERE workflow_id=? AND step_id='S2'",
        (wf["id"],))
    conn.commit()
    with pytest.raises(ConflictError) as exc:
        wf_service.review_step(
            conn, wf["id"], "S2", False, "返工", rework_targets=["P1"])
    assert "plan_slices" in str(exc.value)


def test_review_step_rejects_running_rework_target(conn):
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "S2", "title": "审核", "role": "qa", "gate": True,
         "depends_on": ["S1"]},
    ]})
    conn.execute(
        "UPDATE workflow_steps SET status='running' WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],))
    conn.execute(
        "UPDATE workflow_steps SET status='submitted' WHERE workflow_id=? AND step_id='S2'",
        (wf["id"],))
    conn.commit()
    with pytest.raises(ConflictError) as exc:
        wf_service.review_step(
            conn, wf["id"], "S2", False, "返工", rework_targets=["S1"])
    assert "running" in str(exc.value)


def test_review_step_resets_downstream_closure(conn):
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "S2", "title": "审核", "role": "qa", "gate": True,
         "depends_on": ["S1"]},
        {"id": "S3", "title": "收口", "role": "lead", "depends_on": ["S2"]},
    ]})
    conn.execute(
        "UPDATE workflow_steps SET status='approved' WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],))
    conn.execute(
        "UPDATE workflow_steps SET status='submitted' WHERE workflow_id=? AND step_id='S2'",
        (wf["id"],))
    conn.execute(
        "UPDATE workflow_steps SET status='approved' WHERE workflow_id=? AND step_id='S3'",
        (wf["id"],))
    conn.commit()
    wf_service.review_step(
        conn, wf["id"], "S2", False, "返工", rework_targets=["S1"])
    steps = _steps_by_id(conn, wf["id"])
    assert steps["S1"]["status"] == "pending"
    assert steps["S2"]["status"] == "pending"
    assert steps["S3"]["status"] == "pending"


def _steps_by_id(conn, wid):
    return {s["step_id"]: s for s in wf_service.get_workflow(conn, wid)["steps"]}


def test_review_step_rolls_back_when_decision_record_fails(conn, monkeypatch):
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "S2", "title": "审核", "role": "qa", "gate": True,
         "depends_on": ["S1"]},
    ]})
    conn.execute(
        "UPDATE workflow_steps SET status='approved' "
        "WHERE workflow_id=? AND step_id='S1'", (wf["id"],))
    conn.execute(
        "UPDATE workflow_steps SET status='submitted' "
        "WHERE workflow_id=? AND step_id='S2'", (wf["id"],))
    conn.commit()

    def boom(*args, **kwargs):
        raise ConflictError("packet_superseded")

    monkeypatch.setattr(wf_service.reviews, "record_decision", boom)
    with pytest.raises(ConflictError):
        wf_service.review_step(
            conn, wf["id"], "S2", False, "返工", rework_targets=["S1"])
    steps = _steps_by_id(conn, wf["id"])
    assert steps["S1"]["status"] == "approved"
    assert steps["S2"]["status"] == "submitted"


def test_finalize_skips_when_lifecycle_lease_held(conn):
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    conn.execute(
        "UPDATE workflow_steps SET status='approved' WHERE workflow_id=?", (wf["id"],))
    conn.commit()
    lease = leases_service.acquire(
        conn, "workflow", "lifecycle:T1", holder_type="system",
        holder="workflow", commit=True)
    try:
        wf_service._finalize_if_done(conn, wf["id"])
        assert wf_service.get_workflow(conn, wf["id"])["status"] == "running"
    finally:
        leases_service.release(conn, lease["id"])
    wf_service._finalize_if_done(conn, wf["id"])
    assert wf_service.get_workflow(conn, wf["id"])["status"] == "done"


def test_finalize_does_not_overwrite_terminated_workflow(conn):
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    conn.execute(
        "UPDATE workflow_steps SET status='approved' WHERE workflow_id=?", (wf["id"],))
    conn.execute("UPDATE workflows SET status='terminated' WHERE id=?", (wf["id"],))
    conn.commit()
    wf_service._finalize_if_done(conn, wf["id"])
    assert wf_service.get_workflow(conn, wf["id"])["status"] == "terminated"


def test_finalize_task_review_ignores_closed_child(conn):
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at,parent_id) "
        "VALUES ('C1','child','closed',?,?,'T1')", (now, now))
    conn.commit()
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    conn.execute(
        "UPDATE workflow_steps SET status='approved' WHERE workflow_id=?", (wf["id"],))
    conn.commit()
    wf_service._finalize_if_done(conn, wf["id"])
    assert conn.execute(
        "SELECT status FROM tasks WHERE id='T1'").fetchone()["status"] == "in_review"


def test_task_review_rejects_open_child(conn):
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at,parent_id) "
        "VALUES ('C1','child','in_progress',?,?,'T1')", (now, now))
    conn.execute("UPDATE tasks SET status='in_review' WHERE id='T1'")
    conn.commit()
    with pytest.raises(ConflictError):
        tasks_service.review(conn, "T1", True)


def test_board_approve_rejects_non_pending_draft(conn):
    draft = board_service.create_draft(
        conn, "x", {"children": [{"id": "C1", "title": "c", "role": "dev"}]},
        created_by="human")
    board_service.approve(conn, [draft["id"]])
    with pytest.raises(ConflictError):
        board_service.approve(conn, [draft["id"]])


def test_board_concurrent_approve_and_reject_only_one_wins(conn):
    db_path = conn.execute("PRAGMA database_list").fetchone()["file"]
    draft = board_service.create_draft(
        conn, "concurrent", {"children": [
            {"id": "C1", "title": "c", "role": "dev"}]},
        created_by="human")
    barrier = threading.Barrier(2)
    results: list[str] = []

    def run(action: str):
        c = connect(db_path)
        try:
            barrier.wait(timeout=5)
            try:
                if action == "approve":
                    board_service.approve(c, [draft["id"]])
                else:
                    board_service.reject(c, draft["id"])
                results.append(action)
            except ConflictError:
                results.append(f"{action}_conflict")
        finally:
            c.close()

    threads = [
        threading.Thread(target=run, args=("approve",)),
        threading.Thread(target=run, args=("reject",)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert not any(t.is_alive() for t in threads)
    assert set(results) in (
        {"approve", "reject_conflict"},
        {"reject", "approve_conflict"},
    ), results
    status = conn.execute(
        "SELECT status FROM board_drafts WHERE id=?", (draft["id"],)).fetchone()["status"]
    assert status in ("approved", "rejected")


def test_decision_reject_clears_target_leases(conn):
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "D1", "title": "决策", "role": "lead", "kind": "decision",
         "depends_on": ["S1"], "on_reject": ["S1"], "max_rework": 2},
    ]})
    conn.execute(
        "UPDATE workflow_steps SET status='approved', lease_id='lease-s1', "
        "fence_token=2 WHERE workflow_id=? AND step_id='S1'", (wf["id"],))
    conn.execute(
        "UPDATE workflow_steps SET status='submitted', lease_id='lease-d1', "
        "fence_token=3 WHERE workflow_id=? AND step_id='D1'", (wf["id"],))
    conn.commit()
    wf_service.decide_step(
        conn, wf["id"], "D1", "human", False, "打回", override_reason="test")
    steps = _steps_by_id(conn, wf["id"])
    assert steps["S1"]["status"] == "pending" and steps["S1"]["lease_id"] is None
    assert steps["D1"]["status"] == "pending" and steps["D1"]["lease_id"] is None


def test_advance_fails_disabled_role_step(conn):
    now = now_iso()
    conn.execute(
        "INSERT INTO roles (slug, display_name, home_path, definition_json, "
        "created_at, updated_at, enabled) VALUES ('dev','Dev','','{}',?,?,0)",
        (now, now))
    conn.commit()
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    started: list = []
    wf_service.advance(
        conn, wf["id"],
        starter=lambda *a: started.append(a) or {"id": "r1"})
    step = _steps_by_id(conn, wf["id"])["S1"]
    assert step["status"] == "failed"
    assert step["failure_reason"] == "role_unavailable"
    assert started == []


def test_archive_rejects_already_archived(conn):
    conn.execute("UPDATE tasks SET status='done' WHERE id='T1'")
    conn.commit()
    tasks_service.archive(conn, "T1")
    with pytest.raises(ConflictError):
        tasks_service.archive(conn, "T1")


def test_one_running_workflow_per_task_constraint(conn):
    wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    now = now_iso()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO workflows (id, task_id, definition_json, status, "
            "created_at, updated_at) VALUES ('wf-dup','T1','{}','running',?,?)",
            (now, now))
    conn.rollback()


def test_rework_escalation_creates_one_todo(conn, monkeypatch):
    """H9: the Nth reject creates one escalation todo; there is no shadow-only path."""
    monkeypatch.setattr(config, "HITL_REWORK_ESCALATE_AFTER", 2)
    monkeypatch.delenv("HUMAN_TODO_WRITE", raising=False)
    wf = _decision_workflow(conn)
    conn.execute(
        "UPDATE workflow_steps SET status='running', rework_count=1 "
        "WHERE workflow_id=? AND step_id='D1'", (wf["id"],))
    conn.commit()

    wf_service.decide_step(conn, wf["id"], "D1", "lead", False, "缺证据")

    steps = _steps_by_id(conn, wf["id"])
    assert steps["D1"]["status"] == "failed"
    assert steps["D1"]["failure_reason"] == "rework_escalated"
    assert len(_escalation_todos(conn, wf["id"])) == 1
    shadow = conn.execute(
        "SELECT COUNT(*) AS n FROM audit "
        "WHERE action='hitl.rework_escalation_shadow'").fetchone()["n"]
    assert shadow == 0


def test_step_approval_resets_rework_counter(conn):
    """H9: a later reject must not inherit a pre-approval reject streak."""
    wf = _decision_workflow(conn)
    conn.execute(
        "UPDATE workflow_steps SET status='running', rework_count=2 "
        "WHERE workflow_id=? AND step_id='D1'", (wf["id"],))
    conn.commit()

    wf_service.decide_step(conn, wf["id"], "D1", "lead", True, "通过")

    steps = _steps_by_id(conn, wf["id"])
    assert steps["D1"]["status"] == "approved"
    assert steps["D1"]["rework_count"] == 0


def test_workflow_payload_exposes_canonical_progress(conn):
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "a", "role": "dev"},
        {"id": "S2", "title": "b", "role": "dev"},
        {"id": "S3", "title": "c", "role": "dev"},
    ]})
    # Lifecycle writes go through the single writer, which mirrors the
    # canonical Slice row; progress is read from those rows.
    assert workflow_state.transition_step(
        conn, wf["id"], "S1", "approved", from_statuses=("pending",))
    assert workflow_state.transition_step(
        conn, wf["id"], "S2", "skipped", from_statuses=("pending",))
    conn.commit()

    payload = wf_service.get_workflow(conn, wf["id"])

    assert payload["done_count"] == 2
    assert payload["total_count"] == 3
    assert payload["aggregate_status"] == "pending"


class _FreshContextManager:
    """Capture fresh-context requests without touching a real daemon."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def mark_needs_fresh_context(self, role, note="", task_id=None,
                                 slice_key=None, slice_id=None, stage=None,
                                 all_slices=False):
        self.calls.append({
            "role": role, "note": note, "task_id": task_id,
            "slice_key": slice_key, "slice_id": slice_id, "stage": stage,
            "all_slices": all_slices,
        })


def _insert_slice_session(conn, task_id, step, session_id="native-1"):
    """Persist a Slice Native Session row for the step's work slot."""
    from anvil.services import daemon_common

    key = daemon_common.context_key(
        task_id, step.get("cycle_key"), stage=step.get("stage"),
        slice_id=step["step_id"])
    now = now_iso()
    conn.execute(
        "INSERT INTO role_task_sessions "
        "(role_slug,task_key,task_id,slice_key,slice_id,stage,session_id,"
        " status,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?, 'idle', ?, ?)",
        (step["role_slug"], key, task_id, step.get("cycle_key"),
         step["step_id"], step.get("stage"), session_id, now, now))
    conn.commit()
    return key


def _start_failed_step(conn, tmp_path, log_text="boom: provider timeout\n"):
    """Create a running step with a bound failed run that has a log tail."""
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})
    log_path = tmp_path / "r1.log"
    log_path.write_text(log_text, encoding="utf-8")
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, step_id, workflow_id, "
        "log_path, started_at) VALUES ('r1','dev','T1','running','S1',?,?,?)",
        (wf["id"], str(log_path), now_iso()))
    conn.commit()
    step = _step(wf_service.get_workflow(conn, wf["id"]), "S1")
    return wf, step


def test_technical_failure_clears_slice_session_and_injects_failure_note(
        conn, tmp_path, monkeypatch):
    """#368: a technical failure clears the Slice session and retries cold."""
    monkeypatch.setattr(config, "AUTO_RECOVER_BACKOFF_SECONDS", 1.0)
    # v1.88.0 (#471): the failed run also arms the enforced task-role backoff;
    # neutralize it so the step-level next_retry_at gate is what's exercised.
    monkeypatch.setattr(config, "DISPATCH_TRANSIENT_BACKOFF_SECONDS", (0.0,))
    wf, step = _start_failed_step(conn, tmp_path)
    key = _insert_slice_session(conn, "T1", step)
    mgr = _FreshContextManager()

    wf_service.fail_step(
        conn, wf["id"], "S1", "platform_timeout", "environment",
        failure_class="platform_timeout", daemon=mgr)

    step = _step(wf_service.get_workflow(conn, wf["id"]), "S1")
    # The Slice Native Session is gone before the retry Run.
    assert conn.execute(
        "SELECT 1 FROM role_task_sessions WHERE role_slug=? AND task_key=?",
        (step["role_slug"], key)).fetchone() is None
    assert mgr.calls and mgr.calls[0]["task_id"] == "T1"
    assert mgr.calls[0]["slice_id"] == "S1"
    # A structured, bounded failure note is stored for the cold retry CIC.
    assert step["failure_note"]
    assert len(step["failure_note"]) <= 2000
    assert "platform_timeout" in step["failure_note"]
    assert "错误尾部" in step["failure_note"]
    assert "boom: provider timeout" in step["failure_note"]
    assert step["status"] == "pending" and step["recovery_count"] == 1
    prompt = wf_service.step_prompt(
        wf_service.get_workflow(conn, wf["id"]), step,
        {"title": "t", "description": "d"})
    assert "上次技术失败注记" in prompt
    assert "platform_timeout" in prompt
    # The next advance renders that note into the retry Run's cold CIC once.
    conn.execute(
        "UPDATE workflow_steps SET next_retry_at='2000-01-01T00:00:00+00:00' "
        "WHERE workflow_id=? AND step_id='S1'", (wf["id"],))
    conn.commit()
    started: list[str] = []
    wf_service.advance(
        conn, wf["id"],
        starter=lambda role, task_id, text, s: started.append(text) or {"id": "r2"})
    assert started and "上次技术失败注记" in started[0]
    assert "platform_timeout" in started[0]
    retried = _step(wf_service.get_workflow(conn, wf["id"]), "S1")
    assert not retried["failure_note"]


def test_technical_failure_flag_rolls_back_to_session_reuse(conn, tmp_path, monkeypatch):
    """Env rollback: disabling the change preserves the session (old behavior)."""
    monkeypatch.setattr(config, "TECHNICAL_FAILURE_FRESH_CONTEXT", False)
    wf, step = _start_failed_step(conn, tmp_path)
    key = _insert_slice_session(conn, "T1", step)
    mgr = _FreshContextManager()

    wf_service.fail_step(
        conn, wf["id"], "S1", "platform_timeout", "environment",
        failure_class="platform_timeout", daemon=mgr)

    step = _step(wf_service.get_workflow(conn, wf["id"]), "S1")
    assert conn.execute(
        "SELECT 1 FROM role_task_sessions WHERE role_slug=? AND task_key=?",
        (step["role_slug"], key)).fetchone() is not None
    assert mgr.calls == []
    assert not step["failure_note"]
    assert step["status"] == "pending"


def test_human_failure_preserves_slice_session_and_never_injects_note(conn, tmp_path):
    """Human rejection/rework/clarification keep the existing session."""
    wf, step = _start_failed_step(conn, tmp_path)
    key = _insert_slice_session(conn, "T1", step)
    mgr = _FreshContextManager()

    wf_service.fail_step(
        conn, wf["id"], "S1", "human_rejected", "agent_error",
        failure_class="human_rejected", daemon=mgr)

    step = _step(wf_service.get_workflow(conn, wf["id"]), "S1")
    assert conn.execute(
        "SELECT 1 FROM role_task_sessions WHERE role_slug=? AND task_key=?",
        (step["role_slug"], key)).fetchone() is not None
    assert mgr.calls == []
    assert not step["failure_note"]


def test_token_budget_exceeded_is_not_a_technical_failure(conn, tmp_path):
    """#369: a budget breach waits for a human and must not clear the session."""
    wf, step = _start_failed_step(conn, tmp_path)
    key = _insert_slice_session(conn, "T1", step)
    mgr = _FreshContextManager()

    wf_service.fail_step(
        conn, wf["id"], "S1", "token_budget_exceeded", "agent_error",
        failure_class="token_budget_exceeded", daemon=mgr)

    step = _step(wf_service.get_workflow(conn, wf["id"]), "S1")
    assert conn.execute(
        "SELECT 1 FROM role_task_sessions WHERE role_slug=? AND task_key=?",
        (step["role_slug"], key)).fetchone() is not None
    assert mgr.calls == []
    assert not step["failure_note"]
    # Non-retryable: the step fails for a human decision instead of respawning.
    assert step["status"] == "failed"


def test_system_restart_does_not_consume_failure_budget_or_clear_session(
        conn, tmp_path, monkeypatch):
    """ADR-0007: backend restart is not agent failure."""
    monkeypatch.setattr(config, "AUTO_RECOVER_BACKOFF_SECONDS", 1.0)
    wf, step = _start_failed_step(conn, tmp_path)
    conn.execute(
        "UPDATE workflow_steps SET recovery_count=2 "
        "WHERE workflow_id=? AND step_id='S1'", (wf["id"],))
    conn.commit()
    step = _step(wf_service.get_workflow(conn, wf["id"]), "S1")
    key = _insert_slice_session(conn, "T1", step)
    mgr = _FreshContextManager()

    wf_service.fail_step(
        conn, wf["id"], "S1", "system_restart", "environment",
        failure_class="system_restart", daemon=mgr)

    step = _step(wf_service.get_workflow(conn, wf["id"]), "S1")
    assert conn.execute(
        "SELECT 1 FROM role_task_sessions WHERE role_slug=? AND task_key=?",
        (step["role_slug"], key)).fetchone() is not None
    assert mgr.calls == []
    assert not step["failure_note"]
    assert step["recovery_count"] == 2  # no failure budget consumed
    assert step["status"] == "pending"


def _plan_draft(conn, plan):
    now = now_iso()
    for role in ("pm", "developer", "tester"):
        conn.execute("INSERT OR IGNORE INTO roles(slug,display_name,home_path,created_at,updated_at)"
                     " VALUES(?,?,?,?,?)", (role, role, "", now, now))
    conn.commit()
    return board_service.create_draft(
        conn, "验收交付包", dict(WF, quality_review_plan=plan),
        created_by="agent:cindy", source_task="T1", kind="workflow")


def _approve_plan(conn, draft, plan):
    return board_service.approve(
        conn, [draft["id"]], quality_review_plan=plan,
        expected_draft_revision=draft["draft_revision"])


def test_planned_review_dispatches_after_workflow_and_resumes_closeout(conn):
    from anvil.services import quality_reviews
    plan = [dict(title="核对交付报告", scope="本次交付包", owner_role="developer",
                 mode="independent", peer_roles=["tester"], trigger="completion")]
    _approve_plan(conn, _plan_draft(conn, plan), plan)
    wid = conn.execute("SELECT id FROM workflows").fetchone()[0]
    wf = wf_service.get_workflow(conn, wid)

    def review():
        return quality_reviews.list_reviews(conn, "T1", "human")["items"][0]

    assert review()["status"] == "scheduled" and not review()["assignee"]
    assert _advance(conn, wf) == ["S1"]
    wf_service.submit_step(conn, wid, "S1", "pm", "PRD")
    wf_service.review_step(conn, wid, "S1", approve=True)
    assert _advance(conn, wf) == ["S2", "S3"]
    wf_service.submit_step(conn, wid, "S2", "developer", "已实现")
    wf_service.submit_step(conn, wid, "S3", "tester", "已测试")
    assert _advance(conn, wf) == ["S4"]
    assert review()["status"] == "scheduled"
    wf_service.submit_step(conn, wid, "S4", "developer", "已回归")
    assert review()["assignee"] == "developer"
    assert review()["version"] == 2
    assert tasks_service.get(conn, "T1")["status"] == "in_progress"
    quality_reviews.act(conn, "T1", review()["id"], "developer", "respond", 2, "同版构建")
    assert review()["assignee"] == "tester"
    quality_reviews.act(conn, "T1", review()["id"], "tester", "endorse", 3, "复算一致")
    assert tasks_service.get(conn, "T1")["status"] == "in_review"


def test_review_plan_stale_approval_and_removal(conn):
    from anvil.services import quality_reviews
    plan = [dict(title="排期", scope="仅可选交付项", owner_role="pm", mode="delegated")]
    draft = _plan_draft(conn, plan)
    changed = board_service.update_draft(conn, draft["id"], draft["tree"], goal="改后范围")
    with pytest.raises(ConflictError, match="已更新"):
        _approve_plan(conn, draft, plan)
    _approve_plan(conn, changed, [])
    assert not quality_reviews.list_reviews(conn, "T1", "human")["items"]


def test_review_plan_restarts_keep_existing_authorization(conn):
    from anvil.services import quality_reviews
    plan = [dict(title="排期", scope="仅可选交付项", owner_role="pm", mode="delegated")]
    _approve_plan(conn, _plan_draft(conn, plan), plan)
    original, = quality_reviews.list_reviews(conn, "T1", "human")["items"]
    wf_service.create_workflow(conn, "T1", dict(WF, quality_review_plan=plan),
                               created_by="human", restart_running=True)
    assert quality_reviews.list_reviews(conn, "T1", "human")["items"] == [original]
    wf_service.terminate_running_workflows(conn, "T1", "结束")
    assert not quality_reviews.pending(conn, "T1")
    assert quality_reviews.list_reviews(conn, "T1", "human")["items"][0]["status"] == "cancelled"


def test_review_plan_failure_rolls_back_workflow_and_delivery(conn, monkeypatch):
    from anvil.services import finding_delivery
    plan = [dict(title="排期", scope="可选项", owner_role="pm", mode="delegated")]
    draft = _plan_draft(conn, plan)

    def fail(*args, **kwargs):
        raise RuntimeError("outbox unavailable")

    monkeypatch.setattr(finding_delivery, "enqueue", fail)
    with pytest.raises(RuntimeError, match="outbox unavailable"):
        _approve_plan(conn, draft, plan)
    assert board_service.get_draft(conn, draft["id"])["status"] == "pending"
    for table in ("workflows", "quality_reviews", "mention_deliveries"):
        assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
