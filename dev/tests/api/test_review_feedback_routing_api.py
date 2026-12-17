"""v1.87.7 final-review rejection feedback routing into workflow slice sessions.

Public seams:
- ``POST /tasks/{tid}/review`` reject on a workflow task routes feedback to the
  workflow's last physical analysis slice/step (or an explicitly selected
  physical slice/step), without mutating the workflow definition or steps;
- the target role run is addressed to the physical slice session (reply run +
  mention coordinates) and the audit records workflow/slice/role/mode;
- no generic ``task.review_rejected`` wake is sent to all assignees for routed
  workflow feedback;
- invalid explicit targets fail closed; direct/no-physical-slice tasks keep
  the assignee rework fallback;
- the task returns to final review once the feedback reply run completes.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from anvil.db import open_conn
from anvil.services import session_slots
from anvil.services import tasks as tasks_service
from anvil.util import now_iso
from tests.api.conftest import create_workflow
from tests.conftest import (
    API, auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)

pytestmark = pytest.mark.usefixtures("client")

WF_TWO = {
    "steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "S2", "title": "最终分析与汇总", "role": "analyst"},
    ],
}

LOOP_WF = {
    "steps": [
        {
            "id": "deliver",
            "title": "交付循环",
            "loop": {
                "cycles": ["c1", "c2"],
                "body": [
                    {"id": "implement", "title": "实现", "role": "dev"},
                    {"id": "test", "title": "验证", "role": "tester",
                     "depends_on": ["implement"]},
                ],
            },
        }
    ]
}


async def _seed(client, app, tid: str, definition: dict,
                assignees: list[str] | None = None):
    assignees = assignees or ["dev", "analyst"]
    await client.post(f"{API}/runtimes", json=runtime_payload(),
                      headers=auth_headers())
    for slug in assignees:
        await client.post(f"{API}/roles", json=role_payload(slug),
                          headers=auth_headers())
    r = await client.post(
        f"{API}/tasks",
        json=task_payload(id_=tid, assignees=assignees),
        headers=human_headers(),
    )
    assert r.status_code == 201, r.text
    wf = create_workflow(app, tid, definition)
    conn = open_conn(app.state.db_path)
    try:
        now = now_iso()
        conn.execute(
            "UPDATE workflow_steps SET status='approved', updated_at=? "
            "WHERE workflow_id=?", (now, wf["id"]))
        conn.execute(
            "UPDATE workflows SET status='done', finished_at=?, updated_at=? "
            "WHERE id=?", (now, now, wf["id"]))
        conn.execute("UPDATE tasks SET status='in_review' WHERE id=?", (tid,))
        conn.commit()
    finally:
        conn.close()
    return wf


def _task_review_snapshot(app, tid: str, wid: str) -> dict:
    conn = open_conn(app.state.db_path)
    try:
        wf = conn.execute(
            "SELECT definition_json, status, execution_no FROM workflows "
            "WHERE id=?", (wid,)).fetchone()
        steps = conn.execute(
            "SELECT step_id, status, run_id, feedback, rework_count "
            "FROM workflow_steps WHERE workflow_id=? ORDER BY rowid",
            (wid,)).fetchall()
        return {
            "definition_json": wf["definition_json"],
            "status": wf["status"],
            "execution_no": wf["execution_no"],
            "steps": [dict(row) for row in steps],
        }
    finally:
        conn.close()


def _feedback_audit(app, tid: str) -> dict | None:
    conn = open_conn(app.state.db_path)
    try:
        row = conn.execute(
            "SELECT payload_json FROM audit WHERE task_id=? "
            "AND action='review.feedback_routed' ORDER BY id DESC LIMIT 1",
            (tid,)).fetchone()
        return json.loads(row["payload_json"]) if row else None
    finally:
        conn.close()


def _reply_runs(app, tid: str) -> list[dict]:
    conn = open_conn(app.state.db_path)
    try:
        return [
            dict(row) for row in conn.execute(
                "SELECT * FROM runs WHERE task_id=? AND run_kind='reply' "
                "ORDER BY rowid", (tid,)).fetchall()
        ]
    finally:
        conn.close()


async def test_workflow_reject_routes_to_last_analysis_slice_without_resetting_workflow(
        client, app):
    tid = "T-RF-LAST"
    wf = await _seed(client, app, tid, WF_TWO)
    before = _task_review_snapshot(app, tid, wf["id"])

    r = await client.post(
        f"{API}/tasks/{tid}/review",
        json={"approve": False, "feedback": "证据不足，请补复现日志"},
        headers=human_headers(),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "in_progress"

    after = _task_review_snapshot(app, tid, wf["id"])
    assert after == before  # workflow definition and physical steps untouched

    conn = open_conn(app.state.db_path)
    try:
        task = conn.execute(
            "SELECT review_rejected_at FROM tasks WHERE id=?", (tid,)).fetchone()
        assert task["review_rejected_at"]
        # No generic task-submit wake for all assignees.
        generic = conn.execute(
            "SELECT COUNT(*) AS n FROM wake_requests WHERE task_id=? "
            "AND reason='task.review_rejected'", (tid,)).fetchone()["n"]
        assert generic == 0
        mentions = [
            dict(row) for row in conn.execute(
                "SELECT role_slug, step_id, cycle_key, payload_json FROM activities "
                "WHERE task_id=? AND kind='mention' ORDER BY id", (tid,)).fetchall()
        ]
    finally:
        conn.close()

    route_mentions = [
        m for m in mentions
        if json.loads(m["payload_json"]).get("target") == "analyst"
    ]
    assert route_mentions, mentions
    assert route_mentions[-1]["step_id"] == "S2"
    assert route_mentions[-1]["cycle_key"] == "S2"
    payload = json.loads(route_mentions[-1]["payload_json"])
    assert "证据不足" in payload["message"]
    assert "最短" in payload["message"] or "shortest" in payload["message"]
    assert "@human" in payload["message"] or "human" in payload["message"]
    assert "task submit" not in payload["message"].lower()

    reply = _reply_runs(app, tid)
    assert len(reply) == 1
    run = reply[0]
    assert run["role_slug"] == "analyst"
    assert run["reply_scope"] == "slice"
    assert run["target_role_slug"] == "analyst"
    target = json.loads(run["target_context_address"] or "{}")
    assert target["task_id"] == tid
    assert target["workflow_id"] == wf["id"]
    assert target["slice_id"] == "S2"
    assert target["cycle_id"] == "S2"

    audit = _feedback_audit(app, tid)
    assert audit is not None
    assert audit["workflow_id"] == wf["id"]
    assert audit["target_slice_id"] == "S2"
    assert audit["target_step_id"] == "S2"
    assert audit["target_role"] == "analyst"
    assert audit["mode"] == "slice_session"
    assert audit["selection"] == "last_analysis"
    assert audit["reply_run_id"] == run["id"]
    assert "证据不足" in audit["feedback"]

    # Task submit must not bypass the routed feedback work / step state machine.
    bypass = await client.post(
        f"{API}/tasks/{tid}/submit", json={"summary": "bypass"},
        headers=auth_headers("analyst"))
    assert bypass.status_code == 409, bypass.text
    assert "step state machine" in bypass.json()["detail"]
    still_task = (await client.get(
        f"{API}/tasks/{tid}", headers=human_headers())).json()
    assert still_task["status"] == "in_progress"
    assert _task_review_snapshot(app, tid, wf["id"]) == before

    # While the routed feedback run is still active the scheduler must not
    # bounce the task back into review; once it completes, the task returns to
    # final review without task.submit.
    from anvil.scheduler import Scheduler
    conn = open_conn(app.state.db_path)
    try:
        # A board completing after rejection must not converge the task while
        # the routed feedback run is still active.
        rejected_at = conn.execute(
            "SELECT review_rejected_at FROM tasks WHERE id=?", (tid,)).fetchone()[0]
        board_done = (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
        conn.execute(
            "UPDATE tasks SET issue_board_enabled=1 WHERE id=?", (tid,))
        conn.execute(
            "INSERT INTO task_finding_boards (task_id, status, summary, "
            "created_at, updated_at, completed_at) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(task_id) DO UPDATE SET status='completed', "
            "completed_at=excluded.completed_at",
            (tid, "completed", "board done", rejected_at, rejected_at,
             board_done))
        conn.commit()
        Scheduler.__new__(Scheduler)._finalize_ready_tasks(conn)
        still = conn.execute(
            "SELECT status, review_rejected_at FROM tasks WHERE id=?",
            (tid,)).fetchone()
        assert still["status"] == "in_progress"
        assert still["review_rejected_at"]
        done_at = board_done
        conn.execute(
            "UPDATE runs SET status='completed', ended_at=? WHERE id=?",
            (done_at, run["id"]))
        conn.commit()
        Scheduler.__new__(Scheduler)._finalize_ready_tasks(conn)
        back = conn.execute(
            "SELECT status, review_rejected_at FROM tasks WHERE id=?",
            (tid,)).fetchone()
        assert back["status"] == "in_review"
        assert back["review_rejected_at"] is None
    finally:
        conn.close()


async def test_workflow_reject_explicit_target_slice_resumes_slice_session(
        client, app):
    tid = "T-RF-EXPLICIT"
    wf = await _seed(client, app, tid, WF_TWO)

    # Bind a native work session for S1's role; explicit S1 targeting must
    # resume that physical slice session instead of the last analysis slice.
    conn = open_conn(app.state.db_path)
    try:
        work_slot = session_slots.bind(
            conn, role_slug="dev", task_id=tid, workflow_id=wf["id"],
            slice_id="S1", stage="work", session_id="sess-s1",
            runtime_id="claude-code", cwd="/tmp/ws", model_id="m1")
        conn.commit()
    finally:
        conn.close()

    r = await client.post(
        f"{API}/tasks/{tid}/review",
        json={"approve": False, "feedback": "请补充实现细节",
              "target_slice_id": "S1"},
        headers=human_headers(),
    )
    assert r.status_code == 200, r.text

    reply = _reply_runs(app, tid)
    assert len(reply) == 1
    run = reply[0]
    assert run["role_slug"] == "dev"
    target = json.loads(run["target_context_address"] or "{}")
    assert target["slice_id"] == "S1"
    assert target["cycle_id"] == "S1"

    conn = open_conn(app.state.db_path)
    try:
        # The reply slot inherits S1's work session.
        reply_slot = conn.execute(
            "SELECT * FROM context_slots WHERE reply_run_id=?",
            (run["id"],)).fetchone()
        work = conn.execute(
            "SELECT * FROM context_slots WHERE slot_id=?",
            (work_slot,)).fetchone()
        assert reply_slot is not None
        assert reply_slot["session_id"] == work["session_id"] == "sess-s1"
    finally:
        conn.close()

    audit = _feedback_audit(app, tid)
    assert audit["selection"] == "explicit"
    assert audit["target_slice_id"] == "S1"
    assert audit["target_role"] == "dev"

    conn = open_conn(app.state.db_path)
    try:
        row = conn.execute(
            "SELECT payload_json FROM activities WHERE task_id=? "
            "AND kind='mention' ORDER BY id DESC LIMIT 1", (tid,)).fetchone()
    finally:
        conn.close()
    message = json.loads(row["payload_json"])["message"]
    assert "指定" in message
    assert "最后一个物理切片" not in message
    assert "最终交付件" in message
    assert "最终事物" not in message


async def test_workflow_reject_loop_targets_physical_cycle_slice(client, app):
    tid = "T-RF-LOOP"
    wf = await _seed(client, app, tid, LOOP_WF,
                    assignees=["dev", "tester"])

    # Default route picks the last physical slice of the last cycle.
    r = await client.post(
        f"{API}/tasks/{tid}/review",
        json={"approve": False, "feedback": "最后一轮测试不足"},
        headers=human_headers(),
    )
    assert r.status_code == 200, r.text
    audit = _feedback_audit(app, tid)
    assert audit["target_slice_id"] == "deliver.c2.test"
    assert audit["target_cycle_id"] == "c2"
    assert audit["target_loop_item_id"] == "deliver"
    assert audit["target_role"] == "tester"
    run = _reply_runs(app, tid)[-1]
    target = json.loads(run["target_context_address"] or "{}")
    assert target["slice_id"] == "deliver.c2.test"
    assert target["cycle_id"] == "c2"
    assert target["loop_item_id"] == "deliver"

    # Explicitly targeting an earlier cycle's physical slice routes there.
    conn = open_conn(app.state.db_path)
    try:
        conn.execute("UPDATE tasks SET status='in_review' WHERE id=?", (tid,))
        conn.commit()
    finally:
        conn.close()
    r2 = await client.post(
        f"{API}/tasks/{tid}/review",
        json={"approve": False, "feedback": "第一轮实现返工",
              "target_step_id": "deliver.c1.implement"},
        headers=human_headers(),
    )
    assert r2.status_code == 200, r2.text
    audit2 = _feedback_audit(app, tid)
    assert audit2["target_slice_id"] == "deliver.c1.implement"
    assert audit2["target_cycle_id"] == "c1"
    assert audit2["target_role"] == "dev"
    latest = _reply_runs(app, tid)[-1]
    t2 = json.loads(latest["target_context_address"] or "{}")
    assert t2["slice_id"] == "deliver.c1.implement"
    assert t2["cycle_id"] == "c1"


async def test_workflow_reject_rejects_target_outside_latest_workflow(client, app):
    tid = "T-RF-BAD"
    wf = await _seed(client, app, tid, WF_TWO)
    before = _task_review_snapshot(app, tid, wf["id"])

    r = await client.post(
        f"{API}/tasks/{tid}/review",
        json={"approve": False, "feedback": "x", "target_slice_id": "NOPE"},
        headers=human_headers(),
    )
    assert r.status_code == 409, r.text
    assert "NOPE" in r.json()["detail"]
    assert _task_review_snapshot(app, tid, wf["id"]) == before
    task = (await client.get(f"{API}/tasks/{tid}", headers=human_headers())).json()
    assert task["status"] == "in_review"
    assert _reply_runs(app, tid) == []
    assert _feedback_audit(app, tid) is None


async def test_direct_task_reject_keeps_assignee_rework_fallback(client, app):
    await client.post(f"{API}/runtimes", json=runtime_payload())
    await client.post(f"{API}/roles", json=role_payload("qa-role"))
    r = await client.post(
        f"{API}/tasks",
        json=task_payload(id_="T-RF-DIRECT", assignees=["qa-role"]),
        headers=human_headers(),
    )
    assert r.status_code == 201, r.text
    assert (await client.post(
        f"{API}/tasks/T-RF-DIRECT/claim", json={},
        headers=auth_headers("qa-role"))).status_code == 200
    assert (await client.post(
        f"{API}/tasks/T-RF-DIRECT/submit", json={"summary": "done"},
        headers=auth_headers("qa-role"))).status_code == 200

    rejected = await client.post(
        f"{API}/tasks/T-RF-DIRECT/review",
        json={"approve": False, "feedback": "请补测试"},
        headers=human_headers(),
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["status"] == "in_progress"
    assert _reply_runs(app, "T-RF-DIRECT") == []
    conn = open_conn(app.state.db_path)
    try:
        wake = conn.execute(
            "SELECT note FROM wake_requests WHERE task_id='T-RF-DIRECT' "
            "AND role_slug='qa-role' AND reason='task.review_rejected'").fetchone()
        assert wake is not None
        assert "请补测试" in wake["note"]
        assert "task submit" in wake["note"]
    finally:
        conn.close()


async def test_workflow_without_physical_slice_falls_back_to_assignees(client, app):
    await client.post(f"{API}/runtimes", json=runtime_payload())
    await client.post(f"{API}/roles", json=role_payload("qa-role"))
    r = await client.post(
        f"{API}/tasks",
        json=task_payload(id_="T-RF-EMPTY-WF", assignees=["qa-role"]),
        headers=human_headers(),
    )
    assert r.status_code == 201, r.text
    conn = open_conn(app.state.db_path)
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO workflows (id, task_id, definition_json, status, "
            "created_by, created_at, approved_at, updated_at, execution_no) "
            "VALUES (?,?,?,?,?,?,?,?,1)",
            ("WF-EMPTY", "T-RF-EMPTY-WF", "{}", "done", "human",
             now, now, now))
        conn.execute(
            "UPDATE tasks SET status='in_review' WHERE id='T-RF-EMPTY-WF'")
        conn.commit()
    finally:
        conn.close()
    rejected = await client.post(
        f"{API}/tasks/T-RF-EMPTY-WF/review",
        json={"approve": False, "feedback": "请返工"},
        headers=human_headers(),
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["status"] == "in_progress"
    conn = open_conn(app.state.db_path)
    try:
        wake = conn.execute(
            "SELECT note FROM wake_requests WHERE task_id='T-RF-EMPTY-WF' "
            "AND role_slug='qa-role' AND reason='task.review_rejected'").fetchone()
        assert wake is not None and "请返工" in wake["note"]
    finally:
        conn.close()
    audit = _feedback_audit(app, "T-RF-EMPTY-WF")
    assert audit is not None
    assert audit["mode"] == "assignee_fallback"
    assert audit["workflow_id"] == "WF-EMPTY"


async def test_service_reject_direct_without_workflow_keeps_task_submit_flow(app):
    """Service-level seam: direct task reject still wakes assignees."""
    from anvil.services import workflow as wf_service  # noqa: F401
    conn = open_conn(app.state.db_path)
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO tasks (id, title, status, assignee, created_at, updated_at) "
            "VALUES ('T-SVC', 'svc', 'in_review', 'dev', ?, ?)", (now, now))
        conn.execute(
            "INSERT INTO task_assignees (task_id, role_slug, joined_at) "
            "VALUES ('T-SVC', 'dev', ?)", (now,))
        conn.commit()
        result = tasks_service.review(
            conn, "T-SVC", False, "human", feedback="补证据")
        assert result["status"] == "in_progress"
    finally:
        conn.close()


async def test_service_workflow_reject_routes_to_last_slice(app):
    """Service seam: review routing works without an HTTP request."""
    from anvil.services import roles as roles_service
    from anvil.services import workflow as wf_service

    conn = open_conn(app.state.db_path)
    try:
        now = now_iso()
        for slug in ("dev", "analyst"):
            roles_service.create(
                conn, slug=slug, display_name=slug, definition={})
        conn.execute(
            "INSERT INTO tasks (id, title, status, created_at, updated_at) "
            "VALUES ('T-SVC-WF', 'svc workflow', 'todo', ?, ?)", (now, now))
        wf = wf_service.create_workflow(
            conn, "T-SVC-WF",
            {"steps": [
                {"id": "S1", "title": "实现", "role": "dev"},
                {"id": "S2", "title": "最终分析", "role": "analyst"},
            ]})
        conn.execute(
            "UPDATE workflow_steps SET status='approved', updated_at=? "
            "WHERE workflow_id=?", (now, wf["id"]))
        conn.execute(
            "UPDATE workflows SET status='done', finished_at=?, updated_at=? "
            "WHERE id=?", (now, now, wf["id"]))
        conn.execute("UPDATE tasks SET status='in_review' WHERE id='T-SVC-WF'")
        conn.commit()

        result = tasks_service.review(
            conn, "T-SVC-WF", False, "human", feedback="service 反馈")

        assert result["status"] == "in_progress"
        run = conn.execute(
            "SELECT role_slug, target_context_address, completion_policy "
            "FROM runs WHERE task_id='T-SVC-WF' AND run_kind='reply'").fetchone()
        assert run is not None
        assert run["role_slug"] == "analyst"
        assert run["completion_policy"] == "turn"
        assert json.loads(run["target_context_address"])["slice_id"] == "S2"
        audit = conn.execute(
            "SELECT payload_json FROM audit WHERE task_id='T-SVC-WF' "
            "AND action='review.feedback_routed'").fetchone()
        payload = json.loads(audit["payload_json"])
        assert payload["target_slice_id"] == "S2"
        assert payload["target_role"] == "analyst"
    finally:
        conn.close()

async def test_task_submit_allowed_once_feedback_run_completed(client, app):
    """The submit bypass guard is scoped to active feedback processing only."""
    tid = "T-RF-SUBMIT-DONE"
    await _seed(client, app, tid, WF_TWO)
    rejected = await client.post(
        f"{API}/tasks/{tid}/review",
        json={"approve": False, "feedback": "补日志"},
        headers=human_headers())
    assert rejected.status_code == 200, rejected.text
    run = _reply_runs(app, tid)[-1]
    done_at = (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "UPDATE runs SET status='completed', ended_at=? WHERE id=?",
            (done_at, run["id"]))
        conn.commit()
    finally:
        conn.close()
    from anvil.services import review_feedback
    conn = open_conn(app.state.db_path)
    try:
        task = conn.execute(
            "SELECT review_rejected_at FROM tasks WHERE id=?", (tid,)).fetchone()
        assert review_feedback.feedback_route_active(
            conn, tid, task["review_rejected_at"]) is False
        assert review_feedback.rework_completed_after_rejection(
            conn, tid, task["review_rejected_at"]) is True
    finally:
        conn.close()

    conn = open_conn(app.state.db_path)
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO task_role_claims (task_id, role_slug, status, "
            "claimed_at, updated_at) VALUES (?, 'analyst', 'working', ?, ?) "
            "ON CONFLICT(task_id, role_slug) DO UPDATE SET status='working', "
            "updated_at=excluded.updated_at",
            (tid, now, now))
        conn.commit()
    finally:
        conn.close()
    submitted = await client.post(
        f"{API}/tasks/{tid}/submit", json={"summary": "rework done"},
        headers=auth_headers("analyst"))
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["id"] == tid


async def test_default_route_skips_terminal_decision_step(client, app):
    tid = "T-RF-DECISION-END"
    wf_definition = {
        "steps": [
            {"id": "S1", "title": "实现", "role": "dev"},
            {"id": "S2", "title": "最终分析", "role": "analyst",
             "depends_on": ["S1"]},
            {"id": "D1", "title": "最终决策", "role": "reviewer",
             "kind": "decision", "depends_on": ["S2"],
             "on_reject": ["S2"]},
        ],
    }
    wf = await _seed(client, app, tid, wf_definition,
                     assignees=["dev", "analyst", "reviewer"])
    rejected = await client.post(
        f"{API}/tasks/{tid}/review",
        json={"approve": False, "feedback": "请补分析"},
        headers=human_headers())
    assert rejected.status_code == 200, rejected.text
    audit = _feedback_audit(app, tid)
    assert audit["selection"] == "last_analysis"
    assert audit["target_slice_id"] == "S2"
    assert audit["target_role"] == "analyst"
    assert _reply_runs(app, tid)[-1]["role_slug"] == "analyst"

    # Explicitly targeting a terminal decision step fails closed as non-executable.
    conn = open_conn(app.state.db_path)
    try:
        conn.execute("UPDATE tasks SET status='in_review' WHERE id=?", (tid,))
        conn.commit()
    finally:
        conn.close()
    bad = await client.post(
        f"{API}/tasks/{tid}/review",
        json={"approve": False, "feedback": "返工决策",
              "target_slice_id": "D1"},
        headers=human_headers())
    assert bad.status_code == 409, bad.text
    assert "not an executable physical slice" in bad.json()["detail"]


async def test_default_route_skips_plan_slices_and_acceptance_rows(client, app):
    """Terminal plan_slices/accepts_task rows are never default feedback targets."""
    tid = "T-RF-PLAN-END"
    wf = await _seed(client, app, tid, WF_TWO)
    conn = open_conn(app.state.db_path)
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
            "status, kind, cycle_key, slice_kind, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (wf["id"], "P1", "规划切片", "planner", "approved",
             "plan_slices", "P1", "plain", now))
        conn.commit()
    finally:
        conn.close()
    rejected = await client.post(
        f"{API}/tasks/{tid}/review",
        json={"approve": False, "feedback": "补分析"},
        headers=human_headers())
    assert rejected.status_code == 200, rejected.text
    audit = _feedback_audit(app, tid)
    assert audit["target_slice_id"] == "S2"
    assert audit["target_role"] == "analyst"
