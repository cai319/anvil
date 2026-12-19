"""最终评审状态机：驳回唤醒/不回弹；通过收尾 run。"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from anvil import config as app_config
from anvil.db import open_conn
from anvil.services import human_todos
from anvil.util import now_iso
from tests.conftest import API, auth_headers, human_headers, role_payload, runtime_payload, task_payload

pytestmark = pytest.mark.usefixtures("client")


async def _seed(client):
    await client.post(f"{API}/runtimes", json=runtime_payload())
    await client.post(f"{API}/roles", json=role_payload("qa-role"))


async def _make_review_task(client, app, tid: str = "T-RJ", *,
                            with_workflow: bool = False) -> None:
    await _seed(client)
    r = await client.post(
        f"{API}/tasks",
        json=task_payload(id_=tid, assignees=["qa-role"]),
        headers=human_headers())
    assert r.status_code == 201, r.text
    assert (await client.post(
        f"{API}/tasks/{tid}/claim", json={}, headers=auth_headers("qa-role"))).status_code == 200
    assert (await client.post(
        f"{API}/tasks/{tid}/submit", json={"summary": "done"},
        headers=auth_headers("qa-role"))).status_code == 200
    if with_workflow:
        conn = open_conn(app.state.db_path)
        try:
            conn.execute(
                "INSERT INTO workflows (id, task_id, definition_json, status, weight, "
                "created_by, created_at, approved_at, updated_at, execution_no) "
                "VALUES (?,?,?,?,?,?,?,?,?,1)",
                ("WF-RJ", tid, "{}", "done", "light", "human",
                 now_iso(), now_iso(), now_iso()))
            conn.commit()
        finally:
            conn.close()


async def test_review_reject_wakes_and_does_not_bounce(client, app):
    await _make_review_task(client, app)
    rejected = await client.post(
        f"{API}/tasks/T-RJ/review",
        json={"approve": False, "feedback": "证据不足，请补复现"},
        headers=human_headers())
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["status"] == "in_progress"

    conn = open_conn(app.state.db_path)
    try:
        task = conn.execute(
            "SELECT status, review_rejected_at FROM tasks WHERE id='T-RJ'").fetchone()
        assert task["review_rejected_at"]
        wake = conn.execute(
            "SELECT status, note FROM wake_requests WHERE task_id='T-RJ' "
            "AND role_slug='qa-role' AND reason='task.review_rejected'").fetchone()
        assert wake is not None and "证据不足" in wake["note"]
    finally:
        conn.close()

    # scheduler 兜底 phase 不应把驳回任务立刻推回 in_review；标记保留。
    from anvil.scheduler import Scheduler
    conn = open_conn(app.state.db_path)
    try:
        Scheduler.__new__(Scheduler)._finalize_ready_tasks(conn)
        marker = conn.execute(
            "SELECT review_rejected_at FROM tasks WHERE id='T-RJ'").fetchone()
    finally:
        conn.close()
    task = (await client.get(f"{API}/tasks/T-RJ", headers=human_headers())).json()
    assert task["status"] == "in_progress"
    assert marker["review_rejected_at"]

    # 再次提交清除驳回标记，允许进入下一轮评审
    assert (await client.post(
        f"{API}/tasks/T-RJ/submit", json={"summary": "rework"},
        headers=auth_headers("qa-role"))).status_code == 200
    conn = open_conn(app.state.db_path)
    try:
        marker = conn.execute(
            "SELECT review_rejected_at FROM tasks WHERE id='T-RJ'").fetchone()
    finally:
        conn.close()
    task = (await client.get(f"{API}/tasks/T-RJ", headers=human_headers())).json()
    assert task["status"] == "in_review"
    assert not marker["review_rejected_at"]


async def test_review_reject_records_rework_targets_and_acceptance_criteria(client, app):
    """H9: final-review reject persists the structured rework contract."""
    await _make_review_task(client, app, "T-RJ-STRUCT")
    rejected = await client.post(
        f"{API}/tasks/T-RJ-STRUCT/review",
        json={"approve": False, "feedback": "证据不足",
              "rework_targets": ["qa-role"],
              "acceptance_criteria": ["补复现日志", "回归通过"]},
        headers=human_headers())
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["status"] == "in_progress"

    conn = open_conn(app.state.db_path)
    try:
        row = conn.execute(
            "SELECT payload_json FROM events WHERE task_id='T-RJ-STRUCT' "
            "AND event_type='audit.review' ORDER BY id DESC LIMIT 1").fetchone()
        payload = json.loads(row["payload_json"])
    finally:
        conn.close()
    assert payload["approve"] is False
    assert payload["rework_targets"] == ["qa-role"]
    assert payload["acceptance_criteria"] == ["补复现日志", "回归通过"]
    assert payload["review_rework_count"] == 1


async def _submit_rework(client, tid: str) -> None:
    r = await client.post(
        f"{API}/tasks/{tid}/submit", json={"summary": "rework"},
        headers=auth_headers("qa-role"))
    assert r.status_code == 200, r.text


async def test_repeated_final_review_rejects_escalate_once(client, app, monkeypatch):
    """H9: threshold creates one l1_gate todo; later rejects keep one row."""
    monkeypatch.setattr(app_config, "HITL_REWORK_ESCALATE_AFTER", 2)
    monkeypatch.delenv("HUMAN_TODO_WRITE", raising=False)
    tid = "T-RJ-ESC"
    await _make_review_task(client, app, tid)

    for feedback in ("第一次驳回", "第二次驳回"):
        assert (await client.post(
            f"{API}/tasks/{tid}/review",
            json={"approve": False, "feedback": feedback},
            headers=human_headers())).status_code == 200
        if feedback != "第二次驳回":
            await _submit_rework(client, tid)

    conn = open_conn(app.state.db_path)
    try:
        task = conn.execute(
            "SELECT review_rework_count, review_escalated_at FROM tasks WHERE id=?",
            (tid,)).fetchone()
        open_escalations = human_todos.list_open(
            conn, task_id=tid, kinds=["l1_gate"])
        open_escalations = [
            todo for todo in open_escalations
            if todo.action == "rework_escalation"]
        shadow = conn.execute(
            "SELECT COUNT(*) AS n FROM audit "
            "WHERE action='hitl.rework_escalation_shadow'").fetchone()["n"]
    finally:
        conn.close()

    assert shadow == 0
    assert task["review_rework_count"] == 2
    assert task["review_escalated_at"]
    assert len(open_escalations) == 1
    todo = open_escalations[0]
    assert todo.object_type == "task"
    assert todo.object_id == tid
    context = todo.context
    assert [item["feedback"] for item in context["recent_rejections"]] == [
        "第一次驳回", "第二次驳回"]
    assert context["recommended_action"] in (
        "continue_rework", "adjust_scope", "terminate")

    # Repeated rejects after escalation keep the same single todo.
    await _submit_rework(client, tid)
    assert (await client.post(
        f"{API}/tasks/{tid}/review",
        json={"approve": False, "feedback": "第三次驳回"},
        headers=human_headers())).status_code == 200
    conn = open_conn(app.state.db_path)
    try:
        rows = conn.execute(
            "SELECT COUNT(*) AS n FROM human_todos WHERE task_id=? "
            "AND action='rework_escalation'", (tid,)).fetchone()["n"]
    finally:
        conn.close()
    assert rows == 1

    # Continue to review and approve: the decision todo resolves.
    await _submit_rework(client, tid)
    approved = await client.post(
        f"{API}/tasks/{tid}/review", json={"approve": True},
        headers=human_headers())
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "done"
    conn = open_conn(app.state.db_path)
    try:
        state = conn.execute(
            "SELECT state FROM human_todos WHERE task_id=? "
            "AND action='rework_escalation'", (tid,)).fetchone()["state"]
    finally:
        conn.close()
    assert state == "resolved"


async def test_final_review_escalation_expires_on_task_termination(client, app, monkeypatch):
    monkeypatch.setattr(app_config, "HITL_REWORK_ESCALATE_AFTER", 1)
    tid = "T-RJ-TERM"
    await _make_review_task(client, app, tid)
    assert (await client.post(
        f"{API}/tasks/{tid}/review",
        json={"approve": False, "feedback": "终止前驳回"},
        headers=human_headers())).status_code == 200

    cancelled = await client.post(
        f"{API}/tasks/{tid}/cancel", json={}, headers=human_headers())
    assert cancelled.status_code == 200, cancelled.text

    conn = open_conn(app.state.db_path)
    try:
        state = conn.execute(
            "SELECT state FROM human_todos WHERE task_id=? "
            "AND action='rework_escalation'", (tid,)).fetchone()["state"]
    finally:
        conn.close()
    assert state == "expired"


async def test_rejected_task_reenters_review_when_workflow_completes_after_rejection(
        client, app):
    """返工 workflow 在驳回后再次完成 → 标记收敛，任务回到待评审。"""
    await _make_review_task(client, app, "T-RWW", with_workflow=True)
    rejected = await client.post(
        f"{API}/tasks/T-RWW/review",
        json={"approve": False, "feedback": "补证据"},
        headers=human_headers())
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["status"] == "in_progress"

    later = (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
    from anvil.scheduler import Scheduler
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "UPDATE workflows SET status='done', finished_at=? WHERE task_id='T-RWW'",
            (later,))
        conn.commit()
        Scheduler.__new__(Scheduler)._finalize_ready_tasks(conn)
        marker = conn.execute(
            "SELECT review_rejected_at FROM tasks WHERE id='T-RWW'").fetchone()
        assert marker["review_rejected_at"]
    finally:
        conn.close()

    # Structured rework gate: workflow completion alone is not convergence.
    task = (await client.get(f"{API}/tasks/T-RWW", headers=human_headers())).json()
    assert task["status"] == "in_progress"

    from anvil.services import evidence_release as ev
    conn = open_conn(app.state.db_path)
    try:
        wf_row = conn.execute(
            "SELECT id FROM workflows WHERE task_id='T-RWW'").fetchone()
        candidate = ev.register_candidate(
            conn, wf_row["id"], kind="git", ref="git:" + "7" * 40)
        ev.record_acceptance_evidence(
            conn, wf_row["id"], rule_id="rule-rww", scope=None,
            result="passed", verified_by="engine", verifier_role="qa-role",
            candidate_version_id=candidate["candidate_version_id"])
        Scheduler.__new__(Scheduler)._finalize_ready_tasks(conn)
        marker = conn.execute(
            "SELECT review_rejected_at FROM tasks WHERE id='T-RWW'").fetchone()
    finally:
        conn.close()

    task = (await client.get(f"{API}/tasks/T-RWW", headers=human_headers())).json()
    assert task["status"] == "in_review"
    assert not marker["review_rejected_at"]


async def test_rejected_task_stays_in_progress_while_rework_workflow_running(
        client, app):
    """返工 workflow 仍在跑 → 不清除标记，任务保持 in_progress。"""
    await _make_review_task(client, app, "T-RWP", with_workflow=True)
    rejected = await client.post(
        f"{API}/tasks/T-RWP/review",
        json={"approve": False, "feedback": "返工"},
        headers=human_headers())
    assert rejected.status_code == 200, rejected.text

    from anvil.scheduler import Scheduler
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "UPDATE workflows SET status='running', finished_at=NULL "
            "WHERE task_id='T-RWP'")
        conn.commit()
        Scheduler.__new__(Scheduler)._finalize_ready_tasks(conn)
        marker = conn.execute(
            "SELECT review_rejected_at FROM tasks WHERE id='T-RWP'").fetchone()
    finally:
        conn.close()

    task = (await client.get(f"{API}/tasks/T-RWP", headers=human_headers())).json()
    assert task["status"] == "in_progress"
    assert marker["review_rejected_at"]


async def test_review_approve_closes_active_runs(client, app):
    await _make_review_task(client, app, "T-RA")
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at, ended_at) "
            "VALUES ('R-SUSP','qa-role','T-RA','suspended',?,'')", (now_iso(),))
        conn.commit()
    finally:
        conn.close()
    approved = await client.post(
        f"{API}/tasks/T-RA/review", json={"approve": True}, headers=human_headers())
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "done"
    conn = open_conn(app.state.db_path)
    try:
        status = conn.execute("SELECT status FROM runs WHERE id='R-SUSP'").fetchone()["status"]
        assert status == "completed"
    finally:
        conn.close()


async def _insert_workflow(app, tid: str, wid: str, status: str,
                           execution_no: int) -> None:
    conn = open_conn(app.state.db_path)
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO workflows (id, task_id, definition_json, status, created_by, "
            "created_at, approved_at, updated_at, execution_no) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (wid, tid, "{}", status, "human", now, now, now, execution_no))
        conn.commit()
    finally:
        conn.close()


async def test_review_approve_blocked_by_running_workflow(client, app):
    await _make_review_task(client, app, "T-RBLK-WF")
    await _insert_workflow(app, "T-RBLK-WF", "WF-RUN", "running", 2)

    r = await client.post(
        f"{API}/tasks/T-RBLK-WF/review", json={"approve": True},
        headers=human_headers())

    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert isinstance(detail, str) and detail


async def test_review_approve_blocked_by_pending_child(client, app):
    await _make_review_task(client, app, "T-RBLK-CHILD")
    conn = open_conn(app.state.db_path)
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO tasks (id,title,status,parent_id,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?)",
            ("T-RBLK-CHILD-1", "child", "todo", "T-RBLK-CHILD", now, now))
        conn.commit()
    finally:
        conn.close()

    r = await client.post(
        f"{API}/tasks/T-RBLK-CHILD/review", json={"approve": True},
        headers=human_headers())

    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert isinstance(detail, str) and detail


async def test_review_approve_blocked_by_undecided_findings(client, app):
    await _make_review_task(client, app, "T-RBLK-FIND")
    conn = open_conn(app.state.db_path)
    try:
        now = now_iso()
        conn.execute(
            "UPDATE tasks SET issue_board_enabled=1 WHERE id='T-RBLK-FIND'")
        conn.execute(
            "INSERT INTO task_finding_boards (task_id,status,created_at,updated_at) "
            "VALUES (?,?,?,?)", ("T-RBLK-FIND", "completed", now, now))
        conn.execute(
            "INSERT INTO task_findings (id,task_id,author_role,title,status,"
            "created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
            ("F-RBLK", "T-RBLK-FIND", "qa-role", "未确认问题", "submitted",
             now, now))
        conn.commit()
    finally:
        conn.close()

    r = await client.post(
        f"{API}/tasks/T-RBLK-FIND/review", json={"approve": True},
        headers=human_headers())

    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert isinstance(detail, str) and detail


async def test_review_approve_proceeds_when_board_and_findings_decided(client, app):
    await _make_review_task(client, app, "T-READY")
    conn = open_conn(app.state.db_path)
    try:
        now = now_iso()
        conn.execute("UPDATE tasks SET issue_board_enabled=1 WHERE id='T-READY'")
        conn.execute(
            "INSERT INTO task_finding_boards (task_id,status,created_at,updated_at) "
            "VALUES (?,?,?,?)", ("T-READY", "completed", now, now))
        conn.execute(
            "INSERT INTO task_findings (id,task_id,author_role,title,status,"
            "created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
            ("F-READY", "T-READY", "qa-role", "已确认问题", "confirmed",
             now, now))
        conn.commit()
    finally:
        conn.close()

    r = await client.post(
        f"{API}/tasks/T-READY/review", json={"approve": True},
        headers=human_headers())

    assert r.status_code == 200, r.text
    assert r.json()["status"] == "done"


async def test_review_approve_applies_shared_completion_side_effects(client, app):
    """通过最终评审后走共享完成副作用：经验捕获 + 下游交接通知。"""
    await _make_review_task(client, app, "T-CS")
    created = await client.post(
        f"{API}/tasks",
        json=task_payload(id_="T-DOWN", assignees=["qa-role"]),
        headers=human_headers())
    assert created.status_code == 201, created.text
    assert (await client.post(
        f"{API}/tasks/T-DOWN/deps", json={"depends_on": ["T-CS"]},
        headers=human_headers())).status_code == 200

    approved = await client.post(
        f"{API}/tasks/T-CS/review", json={"approve": True}, headers=human_headers())
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "done"

    conn = open_conn(app.state.db_path)
    try:
        mentions = [json.loads(row["payload_json"]) for row in conn.execute(
            "SELECT payload_json FROM events WHERE task_id='T-DOWN' "
            "AND event_type='message.mention' ORDER BY id")]
        assert any(
            item.get("target") == "qa-role"
            and "上游任务 T-CS 已完成" in str(item.get("message") or "")
            for item in mentions), mentions
        assert conn.execute(
            "SELECT 1 FROM knowledge_captures WHERE task_id='T-CS' "
            "AND trigger='completion'").fetchone() is not None
    finally:
        conn.close()
