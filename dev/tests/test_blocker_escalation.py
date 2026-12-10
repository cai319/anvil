"""#307: one escalation per blocker.

Service-level tests for the blockage escalation seam: the blocker (task,
parent step, normalized fingerprint) is the HumanTodo key, later senders join
the open card, L2 requires structured run evidence, and L3 stays out of the
human inbox.
"""
from __future__ import annotations

import pytest

from anvil.db import connect
from anvil.services import blocker_escalation as be
from anvil.services import human_todos, inbox, starvation
from anvil.services.human_todos import HumanTodoKind, HumanTodoState
from anvil.util import now_iso


@pytest.fixture
def conn(tmp_path):
    connection = connect(str(tmp_path / "blockers.db"))
    now = now_iso()
    connection.execute(
        "INSERT INTO tasks (id, title, status, parent_step_id, created_at, "
        "updated_at) VALUES ('T1','修复登录页','todo','S1',?,?)", (now, now))
    connection.execute(
        "INSERT INTO tasks (id, title, status, created_at, updated_at) "
        "VALUES ('T2','普通任务','todo',?,?)", (now, now))
    connection.commit()
    try:
        yield connection
    finally:
        connection.close()


def _log_ref(run_id: str = "R1") -> dict:
    return {"kind": "run_log", "run_id": run_id,
            "log_path": f"/tmp/{run_id}.log", "offset": 0}


def _escalate(conn, sender="pm", run_id="R1", *, task_id="T1",
              reason="run failed: quota exhausted (TPD)",
              failure_class="quota_exhausted", **overrides):
    kwargs = {
        "sender": sender,
        "run_id": run_id,
        "reason": reason,
        "failure_class": failure_class,
        "failure_log_tail_ref": _log_ref(run_id),
    }
    kwargs.update(overrides)
    return be.escalate(conn, task_id, **kwargs)


# ---------------------------------------------------------------------------
# One card per blocker; later senders join
# ---------------------------------------------------------------------------

def test_three_senders_join_one_open_card(conn):
    first = _escalate(conn, "pm", "R1")
    second = _escalate(conn, "qa", "R2", reason="quota exhausted again")
    third = _escalate(conn, "owner", "R3")

    assert first["created"] is True
    assert second["joined"] is True and third["joined"] is True
    # Same blocker identity -> same HumanTodo row.
    assert first["todo_id"] == second["todo_id"] == third["todo_id"]
    assert first["object_id"] == "T1:S1:provider_limit"

    rows = conn.execute(
        "SELECT * FROM human_todos WHERE object_type='blocker' "
        "AND object_id='T1:S1:provider_limit'").fetchall()
    assert len(rows) == 1
    todo = human_todos.get(conn, first["todo_id"])
    assert todo.state is HumanTodoState.OPEN
    assert todo.kind is HumanTodoKind.L2_REQUEST
    contributors = todo.context["contributors"]
    assert [c["sender"] for c in contributors] == ["pm", "qa", "owner"]
    # Every contribution keeps its own run evidence.
    assert {c["run_id"] for c in contributors} == {"R1", "R2", "R3"}
    assert len(todo.evidence_refs) >= 3


def test_same_sender_same_event_does_not_duplicate_contribution(conn):
    first = _escalate(conn, "pm", "R1")
    _escalate(conn, "pm", "R1")

    todo = human_todos.get(conn, first["todo_id"])
    assert len(todo.context["contributors"]) == 1
    assert len(todo.context["history"]) == 1


def test_changed_reason_refreshes_the_same_open_todo(conn):
    first = _escalate(conn, "pm", "R1", reason="quota exhausted")
    second = _escalate(conn, "pm", "R1",
                       reason="quota exhausted: provider reset pending")
    # A changed exact reason still shares the coarse blocker fingerprint.
    assert second["todo_id"] == first["todo_id"]
    assert second["reason_hash"] != first["reason_hash"]
    todo = human_todos.get(conn, first["todo_id"])
    assert todo.context["reason"] == "quota exhausted: provider reset pending"
    assert len(todo.context["history"]) == 2


def test_different_fingerprint_is_a_different_blocker(conn):
    quota = _escalate(conn, "pm", "R1")
    concurrency = be.escalate(
        conn, "T1", sender="system",
        reason="role pm concurrency limit 2 reached")
    assert concurrency["object_id"] != quota["object_id"]
    assert concurrency["created"] is True
    assert len(be.get_open(conn, "T1")) == 2


# ---------------------------------------------------------------------------
# Evidence requirement / L2 vs L3 routing
# ---------------------------------------------------------------------------

def test_l2_without_run_evidence_is_rejected_structurally(conn):
    with pytest.raises(be.BlockerEscalationError) as exc:
        be.escalate(
            conn, "T1", sender="pm",
            reason="HTTP 409 Conflict: permission deadlock")
    payload = exc.value.as_dict()
    assert payload["code"] == "insufficient_evidence"
    assert payload["details"]["reason_kind"] == "http_conflict_transcript"
    assert "log-tail" in payload["required"]
    assert be.get_open(conn, "T1") == []


def test_bare_http_409_transcript_is_not_evidence(conn):
    with pytest.raises(be.BlockerEscalationError):
        be.escalate(
            conn, "T1", sender="pm", reason="HTTP 409 conflict",
            evidence_refs=[{"kind": "http_transcript",
                            "message": "HTTP 409 Conflict"}])
    assert be.get_open(conn, "T1") == []


def test_evidence_from_another_run_is_rejected(conn):
    with pytest.raises(be.BlockerEscalationError):
        be.escalate(
            conn, "T1", sender="pm", run_id="R1",
            reason="HTTP 409 conflict",
            evidence_refs=[{"kind": "run_log", "run_id": "OTHER",
                            "log_path": "/tmp/other.log"}])


def test_failure_class_plus_log_tail_is_accepted_for_l2(conn):
    result = be.escalate(
        conn, "T1", sender="pm", run_id="R1",
        reason="HTTP 409 conflict", failure_class="rate_limited",
        failure_log_tail_ref=_log_ref("R1"))
    assert result["level"] == "l2"
    todo = human_todos.get(conn, result["todo_id"])
    assert todo.kind is HumanTodoKind.L2_REQUEST
    assert todo.evidence_refs[0]["failure_class"] == "rate_limited"


def test_platform_defect_without_evidence_routes_to_l3(conn):
    result = be.escalate(
        conn, "T1", sender="pm",
        reason="runtime environment broken: spawn EPERM",
        failure_class="runtime_env_error")
    assert result["level"] == "l3"
    todo = human_todos.get(conn, result["todo_id"])
    assert todo.kind is HumanTodoKind.L3_OPS
    assert todo.blocking is False
    # Governance-only: not in the human inbox.
    assert inbox.collect(conn)["items"] == []
    assert human_todos.list_open(conn, kinds=["l3_ops"]) != []


def test_explicit_l2_platform_defect_routes_to_l3(conn):
    result = be.escalate(
        conn, "T1", sender="pm", level="l2",
        reason="platform defect in dispatch", failure_class="platform_timeout")
    assert result["level"] == "l3"
    assert inbox.collect(conn)["items"] == []


def test_explicit_l3_stays_out_of_the_inbox(conn):
    result = be.escalate(
        conn, "T1", sender="pm", level="l3",
        reason="ops should fix the scheduler")
    assert result["level"] == "l3"
    assert inbox.collect(conn)["items"] == []
    assert [t.object_type for t in human_todos.list_open(conn, kinds=["l3_ops"])] \
        == ["blocker"]


def test_l2_escalation_appears_in_the_inbox(conn):
    result = _escalate(conn, "pm", "R1")
    items = inbox.collect(conn)["items"]
    assert [item["id"] for item in items] == [f"blocker:{result['object_id']}"]
    assert items[0]["kind"] == "blocker"
    assert items[0]["todo_kind"] == "l2_request"


# ---------------------------------------------------------------------------
# Inbox rendering: contributor history and evidence
# ---------------------------------------------------------------------------

def test_inbox_renders_contributors_history_and_evidence(conn):
    _escalate(conn, "pm", "R1", reason="quota exhausted")
    _escalate(conn, "qa", "R2")
    _escalate(conn, "owner", "R3")

    item = inbox.collect(conn)["items"][0]
    assert item["kind"] == "blocker"
    assert item["task_id"] == "T1"
    assert item["actor"] == "owner"
    assert item["actor_kind"] == "agent"
    assert item["expected_action"]
    assert item["detail"]
    # Folded history (bounded) and per-sender contributions are visible.
    assert len(item["history"]) >= 1
    assert [c["sender"] for c in item["meta"]["contributors"]] == [
        "pm", "qa", "owner"]
    # Evidence travels with the card, including each sender's own run.
    run_ids = {ref.get("run_id")
               for ref in item["evidence_refs"] if isinstance(ref, dict)}
    assert {"R1", "R2", "R3"} <= run_ids
    # The latest reason is the blocker's reason, not a mention transcript.
    assert item["meta"]["blocker_fingerprint"] == "provider_limit"
    assert item["meta"]["parent_step_id"] == "S1"


# ---------------------------------------------------------------------------
# Lifecycle: level change, clear and task terminal
# ---------------------------------------------------------------------------

def test_open_card_can_be_rerouted_from_l2_to_l3(conn):
    l2 = _escalate(conn, "pm", "R1")
    # Same blocker fingerprint (provider_limit), explicit L3 routing: the open
    # row changes kind instead of spawning a second card.
    l3 = _escalate(conn, "pm", "R1", level="l3")
    assert l3["todo_id"] == l2["todo_id"]
    todo = human_todos.get(conn, l2["todo_id"])
    assert todo.kind is HumanTodoKind.L3_OPS
    assert inbox.collect(conn)["items"] == []


def test_blocker_clear_resolves_the_open_escalation(conn):
    result = _escalate(conn, "pm", "R1")
    starvation.clear(conn, "T1")
    todo = human_todos.get(conn, result["todo_id"])
    assert todo.state is HumanTodoState.RESOLVED


def test_resolved_card_reopens_with_the_new_level(conn):
    l2 = _escalate(conn, "pm", "R1")
    human_todos.resolve(conn, l2["todo_id"], by="human", note="handled")

    l3 = _escalate(conn, "pm", "R1", level="l3")

    assert l3["todo_id"] == l2["todo_id"]
    todo = human_todos.get(conn, l3["todo_id"])
    assert todo.state is HumanTodoState.OPEN
    assert todo.kind is HumanTodoKind.L3_OPS
    assert inbox.collect(conn)["items"] == []


def test_sync_expires_escalation_when_task_is_terminal(conn):
    result = _escalate(conn, "pm", "R1")
    conn.execute("UPDATE tasks SET status='done' WHERE id='T1'")
    conn.commit()

    report = human_todos.sync(conn)

    assert report["expired"] >= 1
    assert human_todos.get(conn, result["todo_id"]).state is HumanTodoState.EXPIRED


# ---------------------------------------------------------------------------
# Scheduler blockage record integration
# ---------------------------------------------------------------------------

def test_escalate_from_record_creates_one_system_card(conn):
    record = {
        "task_id": "T1",
        "blocker_fingerprint": "step:W1:S1",
        "kind": "both",
        "reason": "run failed: quota_exhausted",
        "reason_hash": starvation.reason_hash("run failed: quota_exhausted"),
        "first_seen_at": now_iso(),
        "last_seen_at": now_iso(),
        "last_failure_class": "quota_exhausted",
        "failure_log_tail_ref": _log_ref("R9"),
        "gate_blocked_at": now_iso(),
    }
    first = be.escalate_from_record(conn, "T1", record)
    second = be.escalate_from_record(conn, "T1", record)

    assert first["created"] is True
    assert second["todo_id"] == first["todo_id"]
    todo = human_todos.get(conn, first["todo_id"])
    assert todo.kind is HumanTodoKind.L2_REQUEST
    assert len(todo.context["contributors"]) == 1
    assert todo.context["sender"] == "system"
    ref = todo.evidence_refs[0]
    assert ref["failure_class"] == "quota_exhausted"
    assert ref["failure_log_tail_ref"]["run_id"] == "R9"
