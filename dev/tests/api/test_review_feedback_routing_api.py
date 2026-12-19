"""#481: final-review rejection creates structured ReworkPacket + new Attempts.

Public seams:
- ``POST /tasks/{tid}/review`` reject persists a ReworkPacket and maps targets
  (explicit first, then matched, then fallback last physical Slice);
- affected Slice gets a new work Attempt (fresh_with_handoff) without mutating
  the workflow definition/structure; no reply run or generic assignee wake;
- invalid explicit targets fail closed; direct/empty-workflow tasks keep the
  assignee rework notification fallback;
- submit bypass is blocked while the rework packet is open and re-verification
  is required before returning to final review.
"""
from __future__ import annotations

import json

import pytest

from anvil.db import open_conn
from anvil.db.v18x_evidence import shadow_agent_evidence, shadow_candidate_version
from anvil.services import evidence_release as ev
from anvil.services import rework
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
            "UPDATE workflow_slices SET status='approved', updated_at=? "
            "WHERE workflow_id=?", (now, wf["id"]))
        conn.execute(
            "UPDATE workflows SET status='done', finished_at=?, updated_at=? "
            "WHERE id=?", (now, now, wf["id"]))
        conn.execute("UPDATE tasks SET status='in_review' WHERE id=?", (tid,))
        conn.commit()
    finally:
        conn.close()
    return wf


def _snapshot(app, tid: str, wid: str) -> dict:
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


def _audit(app, tid: str, action: str) -> dict | None:
    conn = open_conn(app.state.db_path)
    try:
        row = conn.execute(
            "SELECT payload_json FROM audit WHERE task_id=? "
            "AND action=? ORDER BY id DESC LIMIT 1", (tid, action)).fetchone()
        return json.loads(row["payload_json"]) if row else None
    finally:
        conn.close()


def _packets(app, tid: str) -> list[dict]:
    conn = open_conn(app.state.db_path)
    try:
        return rework.list_packets(conn, task_id=tid)
    finally:
        conn.close()


def _work_runs(app, tid: str, slice_id: str) -> list[dict]:
    conn = open_conn(app.state.db_path)
    try:
        return [
            dict(row) for row in conn.execute(
                "SELECT * FROM runs WHERE task_id=? AND step_id=? "
                "AND COALESCE(run_kind,'work')='work' ORDER BY rowid",
                (tid, slice_id)).fetchall()
        ]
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


async def test_workflow_reject_creates_rework_packet_and_attempt(client, app):
    tid = "T-RF-LAST"
    wf = await _seed(client, app, tid, WF_TWO)
    wf_def = _snapshot(app, tid, wf["id"])["definition_json"]

    r = await client.post(
        f"{API}/tasks/{tid}/review",
        json={"approve": False, "feedback": "证据不足，请补复现日志"},
        headers=human_headers(),
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "in_progress"

    packets = _packets(app, tid)
    assert len(packets) == 1
    packet = packets[0]
    assert packet["selection"] == "last_analysis"
    assert packet["fallback"] is True
    assert [t["slice_id"] for t in packet["target_slices"]] == ["S2"]
    assert "证据不足" in packet["human_feedback"]
    snap = _snapshot(app, tid, wf["id"])
    assert snap["definition_json"] == wf_def  # structure untouched
    assert snap["status"] == "running"
    statuses = {s["step_id"]: s["status"] for s in snap["steps"]}
    assert statuses["S1"] == "approved"
    assert statuses["S2"] in ("pending", "running")

    runs = _work_runs(app, tid, "S2")
    assert runs and runs[-1]["rework_packet_id"] == packet["packet_id"]
    assert runs[-1]["origin"] == "rework"
    assert runs[-1]["requested_session_mode"] == "fresh_with_handoff"
    assert _reply_runs(app, tid) == []
    conn = open_conn(app.state.db_path)
    try:
        generic = conn.execute(
            "SELECT COUNT(*) AS n FROM wake_requests WHERE task_id=? "
            "AND reason='task.review_rejected'", (tid,)).fetchone()["n"]
        assert generic == 0
    finally:
        conn.close()

    audit = _audit(app, tid, "review.feedback_routed")
    assert audit is not None
    assert audit["mode"] == "rework_attempt"
    assert audit["packet_id"] == packet["packet_id"]
    assert audit["target_slice_id"] == "S2"
    assert audit["target_role"] == "analyst"
    assert audit["selection"] == "last_analysis"

    # Submit cannot bypass the new Attempt / re-verification gate.
    bypass = await client.post(
        f"{API}/tasks/{tid}/submit", json={"summary": "bypass"},
        headers=auth_headers("analyst"))
    assert bypass.status_code == 409, bypass.text

    # Scheduler must not bounce task back to review while unverified.
    from anvil.scheduler import Scheduler
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "UPDATE workflow_steps SET status='approved' WHERE workflow_id=?",
            (wf["id"],))
        conn.execute(
            "UPDATE workflow_slices SET status='approved' WHERE workflow_id=?",
            (wf["id"],))
        conn.execute(
            "UPDATE workflows SET status='done', finished_at=? WHERE id=?",
            (now_iso(), wf["id"]))
        conn.commit()
        Scheduler.__new__(Scheduler)._finalize_ready_tasks(conn)
        task = conn.execute(
            "SELECT status, review_rejected_at FROM tasks WHERE id=?",
            (tid,)).fetchone()
        assert task["status"] == "in_progress"
        assert task["review_rejected_at"]
    finally:
        conn.close()

    # New immutable candidate + engine Acceptance Evidence unblocks final review.
    conn = open_conn(app.state.db_path)
    try:
        candidate = ev.register_candidate(
            conn, wf["id"], kind="git", ref="git:" + "b" * 40, slice_id="S2")
        ev.record_acceptance_evidence(
            conn, wf["id"], slice_id="S2", rule_id="rule-1", scope="S2",
            result="passed", verified_by="engine", verifier_role="dev",
            candidate_version_id=candidate["candidate_version_id"])
        assert rework.get_packet(conn, packet["packet_id"])["status"] == "verified"
        Scheduler.__new__(Scheduler)._finalize_ready_tasks(conn)
        back = conn.execute(
            "SELECT status, review_rejected_at FROM tasks WHERE id=?",
            (tid,)).fetchone()
        assert back["status"] == "in_review"
        assert back["review_rejected_at"] is None
    finally:
        conn.close()


async def test_workflow_reject_explicit_target_starts_fresh_handoff_attempt(
        client, app):
    tid = "T-RF-EXPLICIT"
    wf = await _seed(client, app, tid, WF_TWO)

    conn = open_conn(app.state.db_path)
    try:
        work_slot = session_slots.bind(
            conn, role_slug="dev", task_id=tid, workflow_id=wf["id"],
            slice_id="S1", stage="work", session_id="sess-s1",
            runtime_id="claude-code", cwd="/tmp/ws", model_id="m1")
        conn.execute(
            "INSERT INTO role_task_sessions (role_slug, task_key, task_id, "
            "slice_key, cycle_key, slice_id, session_id, status, created_at, "
            "updated_at) VALUES ('dev', ?, ?, 'S1', 'S1', 'S1', 'sess-s1', "
            "'idle', ?, ?)", (f"{tid}:S1", tid, now_iso(), now_iso()))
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
    packet = _packets(app, tid)[0]
    assert packet["selection"] == "explicit"
    assert [t["slice_id"] for t in packet["target_slices"]] == ["S1"]
    run = _work_runs(app, tid, "S1")[-1]
    assert run["role_slug"] == "dev"
    assert run["rework_packet_id"] == packet["packet_id"]
    assert run["requested_session_mode"] == "fresh_with_handoff"
    assert _reply_runs(app, tid) == []
    audit = _audit(app, tid, "review.feedback_routed")
    assert audit["selection"] == "explicit"
    assert audit["target_slice_id"] == "S1"
    assert audit["target_role"] == "dev"

    conn = open_conn(app.state.db_path)
    try:
        # Old Slice native session is discarded, not resumed by rework.
        reply = conn.execute(
            "SELECT session_id FROM role_task_sessions WHERE task_id=? "
            "AND slice_id='S1'", (tid,)).fetchone()
        assert reply is None or not reply["session_id"]
        slot = session_slots.get(conn, work_slot)
        assert slot is None or not slot["session_id"]
        message = conn.execute(
            "SELECT payload_json FROM activities WHERE task_id=? "
            "AND kind='mention' ORDER BY id DESC LIMIT 1", (tid,)).fetchone()
        assert message is None  # no old reply-run mention
    finally:
        conn.close()


async def test_workflow_reject_loop_targets_physical_cycle_slice(client, app):
    tid = "T-RF-LOOP"
    wf = await _seed(client, app, tid, LOOP_WF,
                     assignees=["dev", "tester"])
    # #504: the legacy approved upstream Slices carry real evidence + an
    # immutable candidate so the rework Attempt passes read-only preflight.
    conn = open_conn(app.state.db_path)
    try:
        stamp = now_iso()
        for cycle in ("c1", "c2"):
            sid = f"deliver.{cycle}.implement"
            shadow_agent_evidence(
                conn, task_id=tid, workflow_id=wf["id"], slice_id=sid,
                payload=[{"kind": "file", "ref": "reports/evidence.md",
                          "requirement_id": "E1"}],
                submitted_at=stamp)
            shadow_candidate_version(
                conn, workflow_id=wf["id"], slice_id=sid, kind="artifact",
                ref="artifact:" + "a" * 64, digest="a" * 64,
                created_at=stamp)
        conn.commit()
    finally:
        conn.close()

    r = await client.post(
        f"{API}/tasks/{tid}/review",
        json={"approve": False, "feedback": "最后一轮测试不足"},
        headers=human_headers(),
    )
    assert r.status_code == 200, r.text
    packet = _packets(app, tid)[0]
    assert [t["slice_id"] for t in packet["target_slices"]] == [
        "deliver.c2.test"]
    target = packet["target_slices"][0]
    assert target["cycle_key"] == "c2"
    assert target["logical_step_id"] == "test"
    assert target["role_slug"] == "tester"
    run = _work_runs(app, tid, "deliver.c2.test")[-1]
    assert run["role_slug"] == "tester"
    assert run["requested_session_mode"] == "fresh_with_handoff"

    # Explicitly targeting an earlier cycle's physical slice routes there.
    conn = open_conn(app.state.db_path)
    try:
        conn.execute("UPDATE tasks SET status='in_review' WHERE id=?", (tid,))
        conn.execute(
            "UPDATE workflow_steps SET status='approved' WHERE workflow_id=?",
            (wf["id"],))
        conn.execute(
            "UPDATE workflow_slices SET status='approved' WHERE workflow_id=?",
            (wf["id"],))
        conn.execute(
            "UPDATE workflows SET status='done' WHERE id=?", (wf["id"],))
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
    packet2 = _packets(app, tid)[0]
    assert packet2["packet_id"] != packet["packet_id"]
    assert [t["slice_id"] for t in packet2["target_slices"]] == [
        "deliver.c1.implement"]
    assert packet2["target_slices"][0]["cycle_key"] == "c1"
    assert packet2["target_slices"][0]["role_slug"] == "dev"


async def test_workflow_reject_rejects_target_outside_latest_workflow(client, app):
    tid = "T-RF-BAD"
    wf = await _seed(client, app, tid, WF_TWO)
    before = _snapshot(app, tid, wf["id"])

    r = await client.post(
        f"{API}/tasks/{tid}/review",
        json={"approve": False, "feedback": "x", "target_slice_id": "NOPE"},
        headers=human_headers(),
    )
    assert r.status_code == 409, r.text
    assert "NOPE" in r.json()["detail"]
    assert _snapshot(app, tid, wf["id"]) == before
    assert _packets(app, tid) == []
    assert _reply_runs(app, tid) == []
    assert _audit(app, tid, "review.feedback_routed") is None
    task = (await client.get(f"{API}/tasks/{tid}", headers=human_headers())).json()
    assert task["status"] == "in_review"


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
    audit = _audit(app, "T-RF-EMPTY-WF", "review.feedback_routed")
    assert audit is not None
    assert audit["mode"] == "assignee_fallback"
    assert audit["workflow_id"] == "WF-EMPTY"


async def test_service_workflow_reject_starts_rework_attempt(app):
    """Service seam: review rejection creates the packet + new Attempt."""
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
            "UPDATE workflow_slices SET status='approved', updated_at=? "
            "WHERE workflow_id=?", (now, wf["id"]))
        conn.execute(
            "UPDATE workflows SET status='done', finished_at=?, updated_at=? "
            "WHERE id=?", (now, now, wf["id"]))
        conn.execute("UPDATE tasks SET status='in_review' WHERE id='T-SVC-WF'")
        conn.commit()

        result = tasks_service.review(
            conn, "T-SVC-WF", False, "human", feedback="service 反馈")

        assert result["status"] == "in_progress"
        packet = rework.list_packets(conn, task_id="T-SVC-WF")[0]
        run = conn.execute(
            "SELECT role_slug, rework_packet_id, requested_session_mode "
            "FROM runs WHERE task_id='T-SVC-WF' AND step_id='S2' "
            "AND COALESCE(run_kind,'work')='work'").fetchone()
        assert run is not None
        assert run["role_slug"] == "analyst"
        assert run["rework_packet_id"] == packet["packet_id"]
        assert run["requested_session_mode"] == "fresh_with_handoff"
    finally:
        conn.close()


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
    await _seed(client, app, tid, wf_definition,
                assignees=["dev", "analyst", "reviewer"])
    rejected = await client.post(
        f"{API}/tasks/{tid}/review",
        json={"approve": False, "feedback": "请补分析"},
        headers=human_headers())
    assert rejected.status_code == 200, rejected.text
    packet = _packets(app, tid)[0]
    assert packet["selection"] == "last_analysis"
    assert [t["slice_id"] for t in packet["target_slices"]] == ["S2"]
    assert packet["target_slices"][0]["role_slug"] == "analyst"
    assert _work_runs(app, tid, "S2")[-1]["role_slug"] == "analyst"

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


async def test_default_route_skips_plan_slices_rows(client, app):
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
    packet = _packets(app, tid)[0]
    assert [t["slice_id"] for t in packet["target_slices"]] == ["S2"]
    assert packet["target_slices"][0]["role_slug"] == "analyst"


async def test_reject_loop_logical_target_ambiguity_fails_closed(client, app):
    tid = "T-RF-AMBIG"
    wf = await _seed(client, app, tid, LOOP_WF,
                     assignees=["dev", "tester"])
    before = _snapshot(app, tid, wf["id"])

    r = await client.post(
        f"{API}/tasks/{tid}/review",
        json={"approve": False, "feedback": "返工实现",
              "target_step_id": "implement"},
        headers=human_headers(),
    )
    assert r.status_code == 409, r.text
    assert "ambiguous" in r.json()["detail"]
    assert _packets(app, tid) == []
    assert _snapshot(app, tid, wf["id"]) == before
    task = (await client.get(f"{API}/tasks/{tid}", headers=human_headers())).json()
    assert task["status"] == "in_review"


async def test_reject_matches_path_and_deliverable_gaps(client, app):
    path_wf = {
        "steps": [
            {"id": "API", "title": "接口实现", "role": "dev",
             "scope_paths": ["src/api/"]},
            {"id": "UI", "title": "界面实现", "role": "analyst",
             "scope_paths": ["src/ui/"]},
        ],
    }
    await _seed(client, app, "T-RF-PATH", path_wf)
    r = await client.post(
        f"{API}/tasks/T-RF-PATH/review",
        json={"approve": False, "feedback": "请修复 src/ui 页面问题"},
        headers=human_headers(),
    )
    assert r.status_code == 200, r.text
    packet = _packets(app, "T-RF-PATH")[0]
    assert packet["selection"] == "matched"
    assert [t["slice_id"] for t in packet["target_slices"]] == ["UI"]
    assert any(str(m).startswith("path:")
               for m in packet["target_slices"][0]["matched_by"])

    deliv_wf = {
        "steps": [
            {"id": "API", "title": "接口实现", "role": "dev",
             "deliverables": [
                 {"category": "source", "ref": "src/api/login.py",
                  "required": True}]},
            {"id": "UI", "title": "界面实现", "role": "analyst"},
        ],
    }
    await _seed(client, app, "T-RF-DELIV", deliv_wf)
    r2 = await client.post(
        f"{API}/tasks/T-RF-DELIV/review",
        json={"approve": False, "feedback": "请补齐缺失的交付件"},
        headers=human_headers(),
    )
    assert r2.status_code == 200, r2.text
    packet2 = _packets(app, "T-RF-DELIV")[0]
    assert packet2["selection"] == "matched"
    assert [t["slice_id"] for t in packet2["target_slices"]] == ["API"]
    assert "deliverable_missing:source" in (
        packet2["target_slices"][0]["matched_by"])


async def test_multiple_rejections_rounds_and_structured_escalation(
        client, app, monkeypatch):
    from anvil import config
    from anvil.services import human_todos

    monkeypatch.setattr(config, "HITL_REWORK_ESCALATE_AFTER", 2)
    tid = "T-RF-MULTI"
    wf = await _seed(client, app, tid, WF_TWO)
    definition_before = _snapshot(app, tid, wf["id"])["definition_json"]

    first = await client.post(
        f"{API}/tasks/{tid}/review",
        json={"approve": False, "feedback": "第一轮返工"},
        headers=human_headers(),
    )
    assert first.status_code == 200, first.text
    packet1 = _packets(app, tid)[0]
    assert packet1["round"] == 1
    assert packet1["escalated"] is False

    # Finish the rework Attempt, bind new evidence to a new candidate and
    # return the task to final review before the second rejection.
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "UPDATE workflow_steps SET status='approved' WHERE workflow_id=?",
            (wf["id"],))
        conn.execute(
            "UPDATE workflow_slices SET status='approved' WHERE workflow_id=?",
            (wf["id"],))
        conn.execute(
            "UPDATE workflows SET status='done', finished_at=? WHERE id=?",
            (now_iso(), wf["id"]))
        candidate = ev.register_candidate(
            conn, wf["id"], kind="git", ref="git:" + "c" * 40, slice_id="S2")
        ev.record_acceptance_evidence(
            conn, wf["id"], slice_id="S2", rule_id="rule-1", scope="S2",
            result="passed", verified_by="engine", candidate_version_id=
            candidate["candidate_version_id"])
        conn.execute(
            "UPDATE tasks SET status='in_review', review_rejected_at=NULL "
            "WHERE id=?", (tid,))
        conn.commit()
    finally:
        conn.close()

    second = await client.post(
        f"{API}/tasks/{tid}/review",
        json={"approve": False, "feedback": "第二轮仍未通过"},
        headers=human_headers(),
    )
    assert second.status_code == 200, second.text
    packets = _packets(app, tid)
    assert [p["round"] for p in packets] == [2, 1]
    newest, older = packets
    assert newest["escalated"] is True
    assert newest["round"] == 2
    assert older["status"] == "superseded"
    assert older["superseded_by"] == newest["packet_id"]
    assert newest["workflow_id"] == wf["id"]
    assert (newest["brief_version"], newest["brief_digest"]) == (
        older["brief_version"], older["brief_digest"])
    assert _snapshot(app, tid, wf["id"])["definition_json"] == (
        definition_before)

    conn = open_conn(app.state.db_path)
    try:
        todo = human_todos.get(
            conn, ("task", tid, "rework_escalation"))
        assert todo is not None
        assert todo.source == "rework_escalation"
        context = todo.context
        assert context["rework_count"] == 2
        assert len(context["recent_rejections"]) >= 2
        task = conn.execute(
            "SELECT status, review_rework_count, review_escalated_at "
            "FROM tasks WHERE id=?", (tid,)).fetchone()
        assert task["status"] == "in_progress"
        assert task["review_rework_count"] == 2
        assert task["review_escalated_at"]
    finally:
        conn.close()
