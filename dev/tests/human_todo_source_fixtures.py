"""Shared seed for the HumanTodo source catalogue tests.

The fixture is the same one frozen for S3 parity (#314): every swept source
plus the producer-owned inbox sources. Both the parity test and the per-source
contract test seed it so they observe the same catalogue inputs.

Import name: ``human_todo_source_fixtures`` (the ``tests`` directory is on
``sys.path`` under pytest's default import mode).
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

_OLD = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
_NOW = datetime.now(timezone.utc).isoformat()


def _task(conn, tid, *, status="in_progress", clarification="none",
          archived=None):
    conn.execute(
        "INSERT INTO tasks (id, title, status, clarification_status, archived_at, "
        "scope_paths_json, acceptance_json, created_at, updated_at) "
        "VALUES (?,?,?,?,?,'[]','[]',?,?)",
        (tid, f"task {tid}", status, clarification, archived, _OLD, _OLD))


def _workflow(conn, wid, tid, *, status="running", definition=None):
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?)",
        (wid, tid, json.dumps(definition or {}), status, _OLD, _OLD))


def _step(conn, wid, sid, *, status="submitted", gate=0, kind="task"):
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "status, gate, kind, submitted_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (wid, sid, f"step {sid}", "dev", status, gate, kind,
         _OLD if status == "submitted" else None, _OLD))


def _packet(conn, pid, wid, tid, sid, *, kind="decision",
            status="pending_human"):
    conn.execute(
        "INSERT INTO gate_packets (id, task_id, workflow_id, execution_no, "
        "step_id, kind, revision, status, authority, question, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (pid, tid, wid, 1, sid, kind, 1, status, "human", "approve?", _OLD))


def _decision_request(conn, did, tid, wid, sid):
    conn.execute(
        "INSERT INTO decision_requests (id, task_id, workflow_id, execution_no, "
        "slice_id, questions_json, state, created_at) VALUES (?,?,?,?,?,?,?,?)",
        (did, tid, wid, 1, sid, "[]", "pending", _OLD))


def _finding(conn, fid, tid, *, status="submitted",
             severity="high", risk_type="injection"):
    conn.execute(
        "INSERT INTO task_findings (id, task_id, author_role, status, "
        "severity, risk_type, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (fid, tid, "reviewer", status, severity, risk_type, _OLD, _OLD))


def _board(conn, tid, *, status="completed"):
    conn.execute(
        "INSERT INTO task_finding_boards (task_id, status, summary, "
        "created_at, updated_at) VALUES (?,?,?,?,?)",
        (tid, status, "summary", _OLD, _OLD))


def _draft(conn, did, *, source_task=None, status="pending"):
    conn.execute(
        "INSERT INTO board_drafts (id, workspace_id, goal, tree_json, status, "
        "source_task, created_at) VALUES (?,?,?,?,?,?,?)",
        (did, None, f"goal {did}", "{}", status, source_task, _OLD))


def _mention(conn, tid, role, message, *, reply_required):
    conn.execute(
        "INSERT INTO activities (task_id, role_slug, kind, payload_json, created_at) "
        "VALUES (?,?,?,?,?)",
        (tid, role, "mention",
         json.dumps({"target": "human", "message": message,
                     "reply_required": reply_required}), _OLD))


def seed_parity_fixture(conn):
    """Every swept source plus the producer-owned inbox sources."""
    from unittest.mock import patch

    from anvil import config
    from anvil.services import blocker_escalation, hitl_metrics, quality_reviews
    from anvil.services import human_todos as ht

    # slice_decision
    _task(conn, "T-SLICE")
    _workflow(conn, "W-SLICE", "T-SLICE")
    _decision_request(conn, "D-SLICE", "T-SLICE", "W-SLICE", "STEP-S")
    # decision + packet evidence
    _task(conn, "T-DEC")
    _workflow(conn, "W-DEC", "T-DEC")
    _step(conn, "W-DEC", "STEP-D", status="running", kind="decision")
    _packet(conn, "P-DEC", "W-DEC", "T-DEC", "STEP-D")
    conn.execute("UPDATE gate_packets SET evidence_json=? WHERE id='P-DEC'",
                 (json.dumps([{"kind": "log", "ref": "dec"}]),))
    # gate + packet evidence
    _task(conn, "T-GATE")
    _workflow(conn, "W-GATE", "T-GATE")
    _step(conn, "W-GATE", "STEP-G", status="submitted", gate=1)
    _packet(conn, "P-GATE", "W-GATE", "T-GATE", "STEP-G", kind="gate")
    conn.execute("UPDATE gate_packets SET evidence_json=? WHERE id='P-GATE'",
                 (json.dumps([{"kind": "diff", "ref": "gate"}]),))
    # legacy boardless finding at final review: one synthesized summary card
    _task(conn, "T-FIND", status="in_review")
    _finding(conn, "F-HIGH", "T-FIND", severity="high")
    conn.execute("UPDATE task_findings SET evidence_json=? WHERE id='F-HIGH'",
                 (json.dumps([{"kind": "scan", "ref": "finding"}]),))
    # completed finding board
    _task(conn, "T-BOARD", status="in_review")
    _board(conn, "T-BOARD")
    _finding(conn, "F-1", "T-BOARD")
    # pending board draft
    _task(conn, "T-DRAFT", status="in_progress")
    _draft(conn, "DRAFT-1", source_task="T-DRAFT")
    # human delegation review
    _task(conn, "T-PARENT", status="in_progress")
    conn.execute(
        "INSERT INTO tasks (id, title, status, type, parent_id, parent_step_id, "
        "assignee, created_at, updated_at) VALUES "
        "('D1','修复登录页','in_review','delegation','T-PARENT','S3','dev',?,?)",
        (_OLD, _OLD))
    # final task review
    _task(conn, "T-REVIEW", status="in_review")
    # clarification
    _task(conn, "T-CLAR", clarification="in_progress")
    # governance approvals
    conn.execute(
        "INSERT INTO lessons (id, content, title, tldr, fields_json, "
        "tags_json, source_task, source_role, repo, status, lifecycle, "
        "hit_count, created_at, approved_at) "
        "VALUES ('L1','经验正文','共享经验','tldr','{}','[]',NULL,'dev',"
        "'shared','pending','active',0,?,NULL)", (_OLD,))
    conn.execute(
        "INSERT INTO proposals (id, role_slug, field, proposed_json, "
        "rationale, status, created_at) "
        "VALUES ('P1','dev','style','{}','r','pending',?)", (_OLD,))
    conn.execute(
        "INSERT INTO action_cards (id, role_slug, task_id, kind, "
        "payload_json, reason, status, created_at) "
        "VALUES ('C1','dev','T-GATE','task.cancel','{}','r','pending',?)",
        (_OLD,))
    conn.execute(
        "INSERT INTO sandbox_jobs (id, kind, task_id, created_by, spec_json, "
        "spec_hash, status, created_at, updated_at) "
        "VALUES ('J1','poc','T-GATE','dev','{}','h','waiting_approval',?,?)",
        (_OLD, _OLD))
    conn.execute(
        "INSERT INTO proposals (id, role_slug, field, proposed_json, "
        "rationale, status, created_at, kind, tier, eval_id) "
        "VALUES ('RS1','dev','x','{}','r','pending',?,'strategy',"
        "'human_approval','E-RS1')", (_OLD,))
    conn.execute(
        "INSERT INTO eval_runs (id, role_slug, candidate_id, suite_id, "
        "suite_digest, verdict, status, held_in_json, held_out_json, "
        "cost_json, diagnosis_json, created_at, finished_at) "
        "VALUES ('E-RS1','dev','RS1','s','d','promote','done',"
        "'{\"delta\": 0.12}','{\"delta\": 0.08}','{}',"
        "'{\"reason\": \"held-in/held-out paired gain\"}',?,?)",
        (_OLD, _OLD))
    conn.execute(
        "INSERT INTO runtime_proposals (id, dedupe_sig, component_type, "
        "component_key, title, status, summary, proposed_change_md, "
        "created_at, updated_at) "
        "VALUES ('RTP1','sig-1','skill','skill:x','提案','open','s','p',?,?)",
        (_OLD, _OLD))
    # mentions: reply, notice, brief-card heuristic, payload evidence
    _task(conn, "T-REPLY", status="in_progress")
    _mention(conn, "T-REPLY", "dev", "please decide", reply_required=True)
    _task(conn, "T-NOTICE", status="in_progress")
    _mention(conn, "T-NOTICE", "dev", "just informing", reply_required=False)
    _task(conn, "T-BRIEF", status="in_progress", clarification="in_progress")
    _mention(conn, "T-BRIEF", "dev", "请在简报卡确认或跳过", reply_required=True)
    conn.execute(
        "INSERT INTO activities (task_id, role_slug, kind, payload_json, created_at) "
        "VALUES ('T-REPLY','dev','mention',?,?)",
        (json.dumps({"target": "human", "message": "second evidence",
                     "reply_required": True,
                     "evidence": [{"kind": "run", "ref": "m1"}]}), _OLD))
    # producer-owned blocker (L2), rework escalations (both shapes), SLA notice
    _task(conn, "T-BLOCK", status="in_progress")
    blocker_escalation.escalate(
        conn, "T-BLOCK", sender="system", reason="并发受限",
        level="l2", require_evidence=False, now=_OLD,
        evidence_refs=[{"kind": "blockage_record", "ref": "b1"}])
    conn.execute("UPDATE tasks SET review_escalated_at=? WHERE id='T-REVIEW'",
                 (_OLD,))
    _workflow(conn, "W-ESC", "T-REVIEW")
    _step(conn, "W-ESC", "STEP-ESC", status="failed")
    conn.execute(
        "UPDATE workflow_steps SET failure_reason='rework_escalated' "
        "WHERE workflow_id='W-ESC' AND step_id='STEP-ESC'")
    ht.upsert(
        conn, "workflow_step", "W-ESC:STEP-ESC", "rework_escalation", "l1_gate",
        source="rework_escalation", blocking=True, title="返工升级：step",
        context={"recent_rejections": [
            {"at": _OLD, "actor": "dev", "feedback": "bad diff"},
            {"at": _NOW, "actor": "dev", "feedback": "still bad"}],
            "recommendation": {"recommended_default": "continue",
                               "action": "continue"},
            "role_slug": "dev", "detail": "返工 2 次"},
        expected_action="选择继续返工、调整范围或终止",
        provenance="rework_closure:step", task_id="T-REVIEW", now=_OLD)
    ht.upsert(
        conn, "task", "T-REVIEW", "rework_escalation", "l1_gate",
        source="rework_escalation", blocking=True, title="返工升级：task",
        context={"recent_rejections": [
            {"at": _OLD, "actor": "pm", "feedback": "redo"}],
            "recommendation": {"action": "terminate"},
            "role_slug": "pm", "detail": "任务返工"},
        expected_action="选择继续返工、调整范围或终止",
        provenance="rework_closure:task", task_id="T-REVIEW", now=_OLD)
    # Producer-owned quality decision. Keep its real projection and stable object id.
    _task(conn, "T-QUALITY")
    with patch.object(quality_reviews, "new_id", return_value="Q1"):
        quality_reviews.create(conn, "T-QUALITY", "human", {
            "title": "确认统计范围", "scope": "按月报规则确定统计范围",
            "mode": "delegated", "owner_role": "human",
        })
    _task(conn, "T-SLA", status="in_progress")
    hitl_metrics._sla_notice(conn, ["x"], "T-SLA", _OLD[:10], _OLD)
    conn.commit()
