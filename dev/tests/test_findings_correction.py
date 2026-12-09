"""H2 finding correction/adjudication service seam.

Actor x state rules for edit/withdraw/contest/resubmit live in
``services.findings``; board counts and task-review readiness must ignore the
terminal ``withdrawn`` finding state.
"""
from __future__ import annotations

import pytest

from anvil.db import connect
from anvil.services import findings as findings_service
from anvil.services import human_wait
from anvil.util import ConflictError, now_iso

REQUIRED = {
    "title": "命令注入",
    "risk_type": "injection",
    "severity": "high",
    "module": "backend/api",
    "function_name": "run",
    "file_path": "backend/anvil/api/tasks.py",
    "line_numbers": "1-2",
    "preconditions": "可控输入",
    "reasoning_chain": "输入进入 shell",
    "risk_description": "任意命令执行",
    "attack_path": "title -> shell",
    "trigger_point": "创建任务",
    "poc_status": "provided",
    "poc": "curl -s ...",
    "fix_priority": "P1",
    "fix_suggestion": "不要用 shell",
    "confidence": 80,
}


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "findings-correction.db"))
    yield c
    c.close()


def _task(conn, tid="T1", *, status="in_progress", board=True,
          reviewers=("author", "reviewer")):
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,issue_board_enabled,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?)",
        (tid, "t", status, 1 if board else 0, now, now),
    )
    for role in reviewers:
        conn.execute(
            "INSERT INTO task_reviewers (task_id, role_slug, source, added_at) "
            "VALUES (?,?,?,?)", (tid, role, "human", now))
    conn.execute(
        "INSERT INTO task_finding_boards (task_id,status,created_at,updated_at) "
        "VALUES (?,?,?,?)", (tid, "in_progress", now, now))
    conn.commit()


def _finding(conn, fid="F1", tid="T1", *, author="author", status="submitted",
             **over):
    fields = dict(REQUIRED)
    fields.update(over)
    now = now_iso()
    values = {
        "id": fid, "task_id": tid, "author_role": author, "status": status,
        "version": 1, "created_at": now, "updated_at": now,
    }
    values.update({k: fields.get(k, 0 if k == "confidence" else "")
                   for k in findings_service.FIELD_ORDER})
    cols = ", ".join(values)
    conn.execute(
        f"INSERT INTO task_findings ({cols}) VALUES ({','.join('?' for _ in values)})",
        tuple(values.values()))
    conn.commit()


def _audit_actions(conn, tid="T1"):
    return [r["action"] for r in conn.execute(
        "SELECT action FROM audit WHERE task_id=? ORDER BY id", (tid,)).fetchall()]


# ---- Slice A: terminal withdrawn state ----------------------------------


def test_withdrawn_is_a_terminal_status():
    assert "withdrawn" in findings_service.STATUSES


def test_board_totals_and_severity_ignore_withdrawn(conn):
    _task(conn, "T-total")
    _finding(conn, "F-sub", "T-total", status="submitted", severity="high")
    _finding(conn, "F-conf", "T-total", status="confirmed", severity="medium")
    _finding(conn, "F-wd", "T-total", status="withdrawn", severity="critical")

    summary = findings_service.board_summary(conn, "T-total")

    assert summary["counts"]["withdrawn"] == 1
    assert summary["total"] == 2
    assert summary["severity_counts"]["critical"] == 0
    assert summary["severity_counts"]["high"] == 1
    assert summary["severity_counts"]["medium"] == 1
    assert summary["pending"] == 1
    assert summary["all_decided"] is False


def test_only_withdrawn_findings_do_not_block_final_review(conn):
    _task(conn, "T-wd")
    conn.execute(
        "UPDATE task_finding_boards SET status='completed', completed_at=? "
        "WHERE task_id=?", (now_iso(), "T-wd"))
    _finding(conn, "F-wd", "T-wd", status="withdrawn")

    assert findings_service.task_review_blockers(
        conn, "T-wd", require_decided=True) == []
    assert human_wait.completed_boards_with_submitted_findings(
        conn, task_ids=["T-wd"]) == []


def test_withdrawn_does_not_count_as_undecided_blocker(conn):
    _task(conn, "T-mixed")
    conn.execute(
        "UPDATE task_finding_boards SET status='completed', completed_at=? "
        "WHERE task_id=?", (now_iso(), "T-mixed"))
    _finding(conn, "F-sub", "T-mixed", status="submitted")
    _finding(conn, "F-wd", "T-mixed", status="withdrawn")

    blockers = findings_service.task_review_blockers(
        conn, "T-mixed", require_decided=True)
    assert [b["code"] for b in blockers] == ["findings_not_decided"]
    assert blockers[0]["evidence"]["pending"] == {"submitted": 1}


# ---- Slice B-E: correction verbs and actor rules ------------------------

VERBS = {
    "edit": lambda conn, fid, actor: findings_service.update_finding(
        conn, "T1", fid, actor, {"module": "updated"}),
    "withdraw": lambda conn, fid, actor: findings_service.withdraw_finding(
        conn, "T1", fid, actor, "作者撤回"),
    "contest": lambda conn, fid, actor: findings_service.contest_finding(
        conn, "T1", fid, actor, "请补证"),
    "resubmit": lambda conn, fid, actor: findings_service.resubmit_finding(
        conn, "T1", fid, actor),
    "confirm": lambda conn, fid, actor: findings_service.confirm_finding(
        conn, "T1", fid, actor, "确认"),
    "false_positive": lambda conn, fid, actor: findings_service.mark_false_positive(
        conn, "T1", fid, actor, "误报"),
    "request_changes": lambda conn, fid, actor: findings_service.request_changes(
        conn, "T1", fid, actor, "请修改"),
}

# expected result per (verb, actor, status): "ok" | 401(PermissionError)
# | 409(ConflictError)
OK, DENIED, CONFLICT = "ok", PermissionError, ConflictError
_MATRIX = {
    "edit": {
        "author": {"draft": OK, "submitted": OK, "changes_requested": OK,
                   "confirmed": CONFLICT, "false_positive": CONFLICT,
                   "withdrawn": CONFLICT},
        "reviewer": {"draft": OK, "submitted": DENIED,
                     "changes_requested": OK, "confirmed": CONFLICT,
                     "false_positive": CONFLICT, "withdrawn": CONFLICT},
        "human": {status: DENIED for status in
                  ("draft", "submitted", "changes_requested", "confirmed",
                   "false_positive", "withdrawn")},
    },
    "withdraw": {
        "author": {"submitted": OK, "draft": CONFLICT,
                   "changes_requested": CONFLICT, "confirmed": CONFLICT,
                   "false_positive": CONFLICT, "withdrawn": OK},
        "reviewer": {status: DENIED for status in
                     ("draft", "submitted", "changes_requested", "confirmed",
                      "false_positive", "withdrawn")},
        "human": {status: DENIED for status in
                  ("draft", "submitted", "changes_requested", "confirmed",
                   "false_positive", "withdrawn")},
    },
    "contest": {
        "author": {"submitted": CONFLICT, "draft": CONFLICT,
                   "changes_requested": CONFLICT, "confirmed": CONFLICT,
                   "false_positive": CONFLICT, "withdrawn": CONFLICT},
        "reviewer": {"submitted": OK, "draft": CONFLICT,
                     "changes_requested": CONFLICT, "confirmed": CONFLICT,
                     "false_positive": CONFLICT, "withdrawn": CONFLICT},
        "human": {status: DENIED for status in
                  ("draft", "submitted", "changes_requested", "confirmed",
                   "false_positive", "withdrawn")},
    },
    "resubmit": {
        "author": {"submitted": OK, "changes_requested": OK,
                   "draft": CONFLICT, "confirmed": CONFLICT,
                   "false_positive": CONFLICT, "withdrawn": CONFLICT},
        "reviewer": {status: DENIED for status in
                     ("draft", "submitted", "changes_requested", "confirmed",
                      "false_positive", "withdrawn")},
        "human": {status: DENIED for status in
                  ("draft", "submitted", "changes_requested", "confirmed",
                   "false_positive", "withdrawn")},
    },
    "confirm": {
        "human": {"submitted": OK, "draft": CONFLICT,
                  "changes_requested": CONFLICT, "confirmed": CONFLICT,
                  "false_positive": CONFLICT, "withdrawn": CONFLICT},
        "author": {status: DENIED for status in
                   ("draft", "submitted", "changes_requested", "confirmed",
                    "false_positive", "withdrawn")},
        "reviewer": {status: DENIED for status in
                     ("draft", "submitted", "changes_requested", "confirmed",
                      "false_positive", "withdrawn")},
    },
    "false_positive": {
        "human": {"submitted": OK, "draft": CONFLICT,
                  "changes_requested": CONFLICT, "confirmed": CONFLICT,
                  "false_positive": CONFLICT, "withdrawn": CONFLICT},
        "author": {status: DENIED for status in
                   ("draft", "submitted", "changes_requested", "confirmed",
                    "false_positive", "withdrawn")},
        "reviewer": {status: DENIED for status in
                     ("draft", "submitted", "changes_requested", "confirmed",
                      "false_positive", "withdrawn")},
    },
    "request_changes": {
        "human": {"submitted": OK, "confirmed": OK, "false_positive": OK,
                  "draft": CONFLICT, "changes_requested": CONFLICT,
                  "withdrawn": CONFLICT},
        "author": {status: DENIED for status in
                   ("draft", "submitted", "changes_requested", "confirmed",
                    "false_positive", "withdrawn")},
        "reviewer": {status: DENIED for status in
                     ("draft", "submitted", "changes_requested", "confirmed",
                      "false_positive", "withdrawn")},
    },
}


@pytest.mark.parametrize("verb", sorted(VERBS))
@pytest.mark.parametrize("actor", ("author", "reviewer", "human"))
@pytest.mark.parametrize(
    "status",
    ("draft", "submitted", "changes_requested", "confirmed",
     "false_positive", "withdrawn"),
)
def test_actor_state_matrix(conn, verb, actor, status):
    expected = _MATRIX[verb][actor][status]
    _task(conn, "T1")
    _finding(conn, "F1", "T1", author="author", status=status)
    if status == "withdrawn":
        # The matrix covers the terminal state; seed it without side effects.
        pass

    if expected == OK:
        result = VERBS[verb](conn, "F1", actor)
        assert result["id"] == "F1"
    else:
        with pytest.raises(expected):
            VERBS[verb](conn, "F1", actor)


def test_author_edit_submitted_is_versioned_and_audited(conn):
    _task(conn, "T1")
    _finding(conn, "F1", "T1", author="author", status="submitted")

    updated = findings_service.update_finding(
        conn, "T1", "F1", "author", {"title": "新标题"})

    assert updated["title"] == "新标题"
    assert updated["status"] == "submitted"
    assert updated["version"] == 2
    assert "finding.update" in _audit_actions(conn)


def test_withdraw_is_audited_and_idempotent(conn):
    _task(conn, "T1")
    _finding(conn, "F1", "T1", author="author", status="submitted")

    withdrawn = findings_service.withdraw_finding(
        conn, "T1", "F1", "author", "假阳性，撤回")
    again = findings_service.withdraw_finding(
        conn, "T1", "F1", "author", "假阳性，撤回")

    assert withdrawn["status"] == "withdrawn"
    assert again["status"] == "withdrawn"
    assert again["version"] == withdrawn["version"]
    assert _audit_actions(conn).count("finding.withdraw") == 1


def test_contest_shares_compound_side_effects_with_request_changes(conn):
    _task(conn, "T1", status="in_review")
    conn.execute("UPDATE task_finding_boards SET status='completed' WHERE task_id='T1'")
    _finding(conn, "F1", "T1", author="author", status="submitted")

    contested = findings_service.contest_finding(
        conn, "T1", "F1", "reviewer", "source 不可达，请复核")

    assert contested["status"] == "changes_requested"
    assert contested["decided_by"] == "reviewer"
    assert contested["version"] == 2
    assert "finding.contest" in _audit_actions(conn)
    board = conn.execute(
        "SELECT status, completed_at FROM task_finding_boards WHERE task_id='T1'"
    ).fetchone()
    assert board["status"] == "in_progress" and board["completed_at"] is None
    task = conn.execute("SELECT status FROM tasks WHERE id='T1'").fetchone()
    assert task["status"] == "in_progress"
    mention = conn.execute(
        "SELECT role_slug, payload_json FROM activities WHERE task_id='T1' "
        "AND kind='mention' ORDER BY id DESC LIMIT 1").fetchone()
    assert mention is not None and mention["role_slug"] == "reviewer"
    assert '"target": "author"' in mention["payload_json"]


def test_contest_requires_a_note(conn):
    _task(conn, "T1")
    _finding(conn, "F1", "T1", author="author", status="submitted")

    with pytest.raises(findings_service.FindingValidationError):
        findings_service.contest_finding(conn, "T1", "F1", "reviewer", "  ")


def test_resubmit_returns_to_submitted_and_clears_decision(conn):
    _task(conn, "T1")
    _finding(conn, "F1", "T1", author="author", status="changes_requested")
    conn.execute(
        "UPDATE task_findings SET decided_by='human', decided_at=?, "
        "decision_note='请补证' WHERE id='F1'", (now_iso(),))
    conn.commit()

    resubmitted = findings_service.resubmit_finding(conn, "T1", "F1", "author")

    assert resubmitted["status"] == "submitted"
    assert resubmitted["decided_by"] is None
    assert resubmitted["decision_note"] is None
    assert resubmitted["submitted_at"]
    assert resubmitted["version"] == 2
    assert "finding.resubmit" in _audit_actions(conn)


def test_human_only_boundaries_are_enforced_in_the_service(conn):
    _task(conn, "T1")
    _finding(conn, "F1", "T1", author="author", status="submitted")

    for actor in ("author", "reviewer"):
        with pytest.raises(PermissionError):
            findings_service.confirm_finding(conn, "T1", "F1", actor)
        with pytest.raises(PermissionError):
            findings_service.mark_false_positive(conn, "T1", "F1", actor)
        with pytest.raises(PermissionError):
            findings_service.request_changes(conn, "T1", "F1", actor, "nope")

    confirmed = findings_service.confirm_finding(conn, "T1", "F1", "human")
    assert confirmed["status"] == "confirmed"


# ---- Slice F: evidence ---------------------------------------------------


def test_create_finding_persists_resolved_evidence(conn, tmp_path):
    from anvil.services import task_workspace

    rel = "reports/h2-evidence.txt"
    path = task_workspace.path_for("T1") / "work" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("proof", encoding="utf-8")
    _task(conn, "T1")

    created = findings_service.create_finding(
        conn, "T1", "author", REQUIRED,
        evidence=[{"kind": "file", "ref": rel}])

    assert created["evidence"][0]["kind"] == "file"
    assert created["evidence"][0]["ref"] == rel


def test_create_finding_rejects_unresolvable_evidence(conn):
    from anvil.services import evidence

    _task(conn, "T1")

    with pytest.raises(evidence.EvidenceResolutionError):
        findings_service.create_finding(
            conn, "T1", "author", REQUIRED,
            evidence=[{"kind": "file", "ref": "reports/missing.txt"}])


def test_edit_can_attach_and_preserve_evidence(conn):
    from anvil.services import task_workspace

    rel = "reports/h2-edit.txt"
    path = task_workspace.path_for("T1") / "work" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("proof", encoding="utf-8")
    _task(conn, "T1")
    _finding(conn, "F1", "T1", author="author", status="submitted")

    updated = findings_service.update_finding(
        conn, "T1", "F1", "author", {"module": "m2"},
        evidence=[{"kind": "file", "ref": rel}])
    assert updated["evidence"][0]["ref"] == rel

    preserved = findings_service.update_finding(
        conn, "T1", "F1", "author", {"module": "m3"})
    assert preserved["evidence"][0]["ref"] == rel


def test_autofill_derives_finding_evidence_from_deliverables(conn):
    _task(conn, "T1")
    now = now_iso()
    conn.execute(
        "INSERT INTO task_deliverables (id,task_id,kind,ref,title,digest,created_at,updated_at) "
        "VALUES ('D1','T1','artifact','reports/auto.txt','auto',?,?,?)",
        ("a" * 64, now, now))
    conn.commit()

    created = findings_service.create_finding(
        conn, "T1", "author", REQUIRED, autofill_evidence=True)

    assert any(item["kind"] == "artifact" and item["ref"] == "reports/auto.txt"
               for item in created["evidence"])
