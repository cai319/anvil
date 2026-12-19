"""Interrupt necessity policy: the v1 decision matrix.

Service-layer tests only. ``evaluate_interrupt`` is read-only; every test
calls it inside the fixture database and never commits on its behalf.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import interrupt_policy as ip
from anvil.util import now_iso


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "interrupt.db"))
    yield c
    c.close()


# ---- minimal seed helpers -------------------------------------------------


def _insert(conn, table: str, **fields) -> None:
    cols = ", ".join(fields)
    marks = ", ".join("?" for _ in fields)
    conn.execute(
        f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(fields.values()))
    conn.commit()


def _task(conn, tid: str = "T1") -> None:
    now = now_iso()
    _insert(conn, "tasks", id=tid, title="t", status="in_progress",
            created_at=now, updated_at=now)


def _workflow(conn, wid: str = "W1", tid: str = "T1") -> None:
    now = now_iso()
    _insert(conn, "workflows", id=wid, task_id=tid, definition_json="{}",
            status="running", created_at=now, updated_at=now)


def _step(conn, wid: str = "W1", sid: str = "S1", **fields) -> None:
    now = now_iso()
    base = dict(workflow_id=wid, step_id=sid, title=sid, role_slug="dev",
                status="running", updated_at=now)
    base.update(fields)
    _insert(conn, "workflow_steps", **base)


def _run(conn, rid: str = "R1", tid: str = "T1",
         recovery_count: int = 0) -> None:
    _insert(conn, "runs", id=rid, role_slug="dev", task_id=tid,
            status="failed", recovery_count=recovery_count)


def _packet(conn, pid: str = "P1", tid: str = "T1", wid: str = "W1",
            sid: str = "S1", **fields) -> None:
    now = now_iso()
    base = dict(id=pid, task_id=tid, workflow_id=wid, execution_no=1,
                step_id=sid, kind="gate", authority="human", question="q",
                created_at=now)
    base.update(fields)
    _insert(conn, "gate_packets", **base)


def _finding(conn, fid: str = "F1", tid: str = "T1") -> None:
    now = now_iso()
    _insert(conn, "task_findings", id=fid, task_id=tid, author_role="dev",
            title="f", created_at=now, updated_at=now)


def _req(task: str = "T1", *, kind=None, strength=None, **kw):
    return ip.InterruptRequest(
        task_id=task,
        producer="producer-role",
        kind=kind or ip.InterruptKind.MENTION,
        requested_strength=strength or ip.InterruptStrength.ASK,
        **kw,
    )


ASK = ip.InterruptDisposition.ASK
NOTIFY = ip.InterruptDisposition.NOTIFY
DECIDE = ip.InterruptDisposition.DECIDE
LOCAL = ip.InterruptDisposition.LOCAL_RECOVERY


# ---- rule 1: task missing ------------------------------------------------


def test_missing_task_asks(conn):
    decision = ip.evaluate_interrupt(conn, _req(task="missing"))
    assert decision.disposition == ASK
    assert decision.reason == "task_missing"
    assert decision.recovery is None
    assert decision.policy_version == ip.POLICY_VERSION


# ---- rule 2: unresolved references fail open -----------------------------


@pytest.mark.parametrize(
    "ref", ["workflow_id", "step_id", "run_id", "finding_id", "packet_id"])
def test_unresolved_reference_asks(conn, ref):
    _task(conn)
    decision = ip.evaluate_interrupt(conn, _req(**{ref: "does-not-exist"}))
    assert decision.disposition == ASK
    assert decision.reason == "policy_insufficient_facts"
    assert ref in decision.evidence["missing_refs"]


def test_read_error_asks(conn):
    class _Broken:
        def execute(self, *args, **kwargs):
            raise sqlite3.OperationalError("boom")

    decision = ip.evaluate_interrupt(_Broken(), _req())
    assert decision.disposition == ASK
    assert decision.reason == "policy_insufficient_facts"
    assert "boom" in decision.evidence["error"]


def test_resolvable_references_do_not_fail_open(conn):
    _task(conn)
    _workflow(conn)
    _step(conn)
    _run(conn)
    _finding(conn)
    _packet(conn)
    decision = ip.evaluate_interrupt(conn, _req(
        workflow_id="W1", step_id="S1", run_id="R1",
        finding_id="F1", packet_id="P1"))
    assert decision.reason != "policy_insufficient_facts"


# ---- rule 3+4: gating facts ----------------------------------------------


def test_db_irreversible_gates(conn):
    _task(conn)
    _workflow(conn)
    _step(conn, reversible=0)
    decision = ip.evaluate_interrupt(conn, _req(workflow_id="W1", step_id="S1"))
    assert decision.disposition == ASK
    assert decision.reason == "irreversible_action"
    assert "irreversible_action" in decision.evidence["gating_facts"]


def test_db_critical_risk_gates(conn):
    _task(conn)
    _workflow(conn)
    _step(conn, risk_level="critical")
    decision = ip.evaluate_interrupt(conn, _req(workflow_id="W1", step_id="S1"))
    assert decision.disposition == ASK
    assert decision.reason == "high_risk"


def test_hint_irreversible_gates(conn):
    _task(conn)
    decision = ip.evaluate_interrupt(conn, _req(hints={"irreversible": True}))
    assert decision.disposition == ASK
    assert decision.reason == "irreversible_action"


def test_hint_critical_risk_gates(conn):
    _task(conn)
    decision = ip.evaluate_interrupt(
        conn, _req(hints={"risk_level": "critical"}))
    assert decision.disposition == ASK
    assert decision.reason == "high_risk"


def test_core_deliverable_hint_gates(conn):
    _task(conn)
    decision = ip.evaluate_interrupt(
        conn, _req(hints={"core_deliverable": True}))
    assert decision.disposition == ASK
    assert decision.reason == "core_deliverable"


@pytest.mark.parametrize("hints", [
    {"irreversible": False},
    {"irreversible": "false"},
])
def test_hint_false_does_not_downgrade_db_irreversible(conn, hints):
    _task(conn)
    _workflow(conn)
    _step(conn, reversible=0)
    decision = ip.evaluate_interrupt(conn, _req(
        workflow_id="W1", step_id="S1", hints=hints))
    assert decision.disposition == ASK
    assert decision.reason == "irreversible_action"


def test_hint_normal_does_not_downgrade_db_critical_risk(conn):
    _task(conn)
    _workflow(conn)
    _step(conn, risk_level="critical")
    decision = ip.evaluate_interrupt(conn, _req(
        workflow_id="W1", step_id="S1", hints={"risk_level": "normal"}))
    assert decision.disposition == ASK
    assert decision.reason == "high_risk"


def test_unknown_hint_is_ignored(conn):
    _task(conn)
    decision = ip.evaluate_interrupt(
        conn, _req(hints={"not_a_fact": True}))
    assert decision.disposition == NOTIFY
    assert decision.reason == "no_escalation_required"


def test_gating_keeps_requested_decide(conn):
    _task(conn)
    _workflow(conn)
    _step(conn, reversible=0)
    decision = ip.evaluate_interrupt(conn, _req(
        workflow_id="W1", step_id="S1", strength=ip.InterruptStrength.DECIDE))
    assert decision.disposition == DECIDE
    assert decision.reason == "irreversible_action"


@pytest.mark.parametrize("strength", [
    ip.InterruptStrength.ASK, ip.InterruptStrength.NOTIFY])
def test_gating_without_decide_requests_ask(conn, strength):
    _task(conn)
    _workflow(conn)
    _step(conn, reversible=0)
    decision = ip.evaluate_interrupt(conn, _req(
        workflow_id="W1", step_id="S1", strength=strength))
    assert decision.disposition == ASK
    assert decision.reason == "irreversible_action"


def test_gating_fact_order_is_stable(conn):
    _task(conn)
    _workflow(conn)
    _step(conn, reversible=0, risk_level="critical")
    decision = ip.evaluate_interrupt(
        conn, _req(workflow_id="W1", step_id="S1",
                   hints={"core_deliverable": True}))
    assert decision.evidence["gating_facts"][:3] == [
        "irreversible_action", "high_risk", "core_deliverable"]
    assert decision.reason == "irreversible_action"


# ---- packet escalation triggers -----------------------------------------


def test_packet_trigger_gates(conn):
    _task(conn)
    _workflow(conn)
    _step(conn)
    _packet(conn, evidence_json=json.dumps(
        [{"kind": "note", "ref": "r", "fresh": False}]))
    decision = ip.evaluate_interrupt(conn, _req(
        workflow_id="W1", step_id="S1", packet_id="P1"))
    assert decision.disposition == ASK
    assert decision.reason == "evidence_stale"
    assert "evidence_stale" in decision.evidence["gating_facts"]


def test_packet_acceptance_trigger_gates(conn):
    _task(conn)
    _workflow(conn)
    _step(conn)
    _packet(conn, acceptance_json=json.dumps(
        [{"criterion": "c", "status": "unmet"}]))
    decision = ip.evaluate_interrupt(conn, _req(
        workflow_id="W1", step_id="S1", packet_id="P1"))
    assert decision.disposition == ASK
    assert decision.reason == "acceptance_unmet"


def test_packet_trigger_keeps_requested_decide(conn):
    _task(conn)
    _workflow(conn)
    _step(conn)
    _packet(conn, evidence_json=json.dumps(
        [{"kind": "note", "ref": "r", "fresh": False}]))
    decision = ip.evaluate_interrupt(conn, _req(
        workflow_id="W1", step_id="S1", packet_id="P1",
        strength=ip.InterruptStrength.DECIDE))
    assert decision.disposition == DECIDE
    assert decision.reason == "evidence_stale"


def test_packet_historical_upstream_prefix_stale_is_exempt(conn):
    _task(conn)
    _workflow(conn)
    _step(conn)
    old = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    _packet(conn, evidence_json=json.dumps(
        [{"id": "S1:ev_1", "kind": "test", "ref": "pytest",
          "captured_at": old, "fresh": False}],
    ), upstream_json=json.dumps([{"step_id": "S1"}]))
    decision = ip.evaluate_interrupt(conn, _req(
        workflow_id="W1", step_id="S1", packet_id="P1"))
    assert "evidence_stale" not in decision.evidence["gating_facts"]


def test_packet_raw_risks_does_not_change_interrupt_gating(conn):
    _task(conn)
    _workflow(conn)
    _step(conn)
    _packet(conn, risks_json=json.dumps(["diff_cap_exceeded"]))
    decision = ip.evaluate_interrupt(conn, _req(
        workflow_id="W1", step_id="S1", packet_id="P1"))
    assert "diff_cap_exceeded" not in decision.evidence["gating_facts"]


# ---- rule 5: local recovery ---------------------------------------------


def test_retry_available_via_step(conn):
    _task(conn)
    _workflow(conn)
    _step(conn, recovery_count=0)
    decision = ip.evaluate_interrupt(conn, _req(
        workflow_id="W1", step_id="S1",
        recovery_candidates=(ip.RecoveryAction.RETRY,)))
    assert decision.disposition == LOCAL
    assert decision.recovery == ip.RecoveryAction.RETRY
    assert decision.reason == "local_recovery_available"


def test_retry_available_via_run(conn):
    _task(conn)
    _run(conn, recovery_count=0)
    decision = ip.evaluate_interrupt(conn, _req(
        run_id="R1", recovery_candidates=(ip.RecoveryAction.RETRY,)))
    assert decision.disposition == LOCAL
    assert decision.recovery == ip.RecoveryAction.RETRY


def test_retry_run_budget_exhausted_downgrades_mention_to_notify(conn):
    """#479: exhausted local retry is not a human gate for an L2 mention."""
    _task(conn)
    _run(conn, recovery_count=config.RUN_AUTO_RECOVER_MAX_ATTEMPTS)
    decision = ip.evaluate_interrupt(conn, _req(
        run_id="R1", recovery_candidates=(ip.RecoveryAction.RETRY,)))
    assert decision.disposition == NOTIFY
    assert decision.reason == "recovery_exhausted"
    candidate = decision.evidence["recovery_candidates"][0]
    assert candidate["available"] is False
    assert candidate["reason"] == "retry_budget_exhausted"


def test_retry_step_budget_exhausted_downgrades_mention_to_notify(conn):
    _task(conn)
    _workflow(conn)
    _step(conn, recovery_count=config.AUTO_RECOVER_MAX_ATTEMPTS)
    decision = ip.evaluate_interrupt(conn, _req(
        workflow_id="W1", step_id="S1",
        recovery_candidates=(ip.RecoveryAction.RETRY,)))
    assert decision.disposition == NOTIFY
    assert decision.reason == "recovery_exhausted"


def test_retry_requires_run_or_step_downgrades_mention_to_notify(conn):
    _task(conn)
    decision = ip.evaluate_interrupt(conn, _req(
        recovery_candidates=(ip.RecoveryAction.RETRY,)))
    assert decision.disposition == NOTIFY
    assert decision.reason == "recovery_exhausted"
    assert (decision.evidence["recovery_candidates"][0]["reason"]
            == "retry_requires_run_or_step")


def test_replan_and_revision_exhaustion_keeps_human_gate(conn):
    """Formal replan/revision gates keep asking when recovery is spent."""
    _task(conn)
    _run(conn, recovery_count=config.RUN_AUTO_RECOVER_MAX_ATTEMPTS)
    replan = ip.evaluate_interrupt(conn, _req(
        kind=ip.InterruptKind.REPLAN, run_id="R1",
        recovery_candidates=(ip.RecoveryAction.RETRY,)))
    assert replan.disposition == ASK
    assert replan.reason == "recovery_exhausted"

    revision = ip.evaluate_interrupt(conn, _req(
        kind=ip.InterruptKind.WORKFLOW_REVISION,
        recovery_candidates=(ip.RecoveryAction.REPLAN,)))
    assert revision.disposition == ASK
    assert revision.reason == "recovery_exhausted"


def test_replan_available(conn):
    _task(conn)
    _workflow(conn)
    _step(conn, slice_replan_json=None)
    decision = ip.evaluate_interrupt(conn, _req(
        workflow_id="W1", step_id="S1",
        recovery_candidates=(ip.RecoveryAction.REPLAN,)))
    assert decision.disposition == LOCAL
    assert decision.recovery == ip.RecoveryAction.REPLAN


def test_replan_used_is_unavailable(conn):
    _task(conn)
    _workflow(conn)
    _step(conn, slice_replan_json=json.dumps({"count": 1}))
    decision = ip.evaluate_interrupt(conn, _req(
        kind=ip.InterruptKind.REPLAN,
        workflow_id="W1", step_id="S1",
        recovery_candidates=(ip.RecoveryAction.REPLAN,)))
    assert decision.disposition == ASK
    assert decision.reason == "recovery_exhausted"
    assert (decision.evidence["recovery_candidates"][0]["reason"]
            == "replan_already_used")


def test_replan_requires_step(conn):
    _task(conn)
    decision = ip.evaluate_interrupt(conn, _req(
        kind=ip.InterruptKind.REPLAN,
        recovery_candidates=(ip.RecoveryAction.REPLAN,)))
    assert decision.disposition == ASK
    assert decision.reason == "recovery_exhausted"


def test_exhausted_retry_falls_through_to_replan(conn):
    _task(conn)
    _workflow(conn)
    _run(conn, recovery_count=config.RUN_AUTO_RECOVER_MAX_ATTEMPTS)
    _step(conn, recovery_count=config.AUTO_RECOVER_MAX_ATTEMPTS,
          slice_replan_json=None)
    decision = ip.evaluate_interrupt(conn, _req(
        workflow_id="W1", step_id="S1", run_id="R1",
        recovery_candidates=(ip.RecoveryAction.RETRY,
                             ip.RecoveryAction.REPLAN)))
    assert decision.disposition == LOCAL
    assert decision.recovery == ip.RecoveryAction.REPLAN
    candidates = decision.evidence["recovery_candidates"]
    assert [c["action"] for c in candidates] == ["retry", "replan"]
    assert [c["available"] for c in candidates] == [False, True]


def test_recovery_exhausted_downgrades_mention_requested_decide(conn):
    """#479: exhaustion is not gating; an L2 mention is never escalated."""
    _task(conn)
    decision = ip.evaluate_interrupt(conn, _req(
        strength=ip.InterruptStrength.DECIDE,
        recovery_candidates=(ip.RecoveryAction.RETRY,)))
    assert decision.disposition == NOTIFY
    assert decision.reason == "recovery_exhausted"
    assert decision.evidence["recovery_exhausted"] is True


def test_recovery_exhausted_replan_requested_decide_still_asks(conn):
    _task(conn)
    decision = ip.evaluate_interrupt(conn, _req(
        kind=ip.InterruptKind.REPLAN,
        strength=ip.InterruptStrength.DECIDE,
        recovery_candidates=(ip.RecoveryAction.RETRY,)))
    assert decision.disposition == ASK
    assert decision.reason == "recovery_exhausted"


# ---- #479: peer negotiation + autonomy policy matrix ---------------------


def _planner(conn, slug: str, tid: str = "T1") -> None:
    conn.execute("UPDATE tasks SET planner=? WHERE id=?", (slug, tid))
    conn.commit()


def _assignee(conn, slug: str, tid: str = "T1") -> None:
    _insert(conn, "task_assignees", task_id=tid, role_slug=slug,
            joined_at=now_iso())


def _reviewer(conn, slug: str, tid: str = "T1") -> None:
    _insert(conn, "task_reviewers", task_id=tid, role_slug=slug,
            source="human", added_at=now_iso())


def test_peer_negotiation_prefers_step_reviewer_then_planner(conn):
    _task(conn)
    _workflow(conn)
    _step(conn, reviewer="qa")
    _planner(conn, "pm")
    _assignee(conn, "dev")
    decision = ip.evaluate_interrupt(conn, _req(
        workflow_id="W1", step_id="S1", actor_role="dev",
        recovery_candidates=(ip.RecoveryAction.NEGOTIATE,)))
    assert decision.disposition == ip.InterruptDisposition.PEER_NEGOTIATION
    assert decision.recovery == ip.RecoveryAction.NEGOTIATE
    assert decision.peer_role == "qa"
    assert decision.evidence["peer_role"] == "qa"


def test_peer_negotiation_falls_back_to_planner_assignee_or_reviewer(conn):
    _task(conn)
    _planner(conn, "cindy")
    _assignee(conn, "dev")
    _assignee(conn, "qa")
    decision = ip.evaluate_interrupt(conn, _req(
        actor_role="dev",
        recovery_candidates=(ip.RecoveryAction.NEGOTIATE,)))
    assert decision.peer_role == "cindy"

    _planner(conn, "dev")
    decision = ip.evaluate_interrupt(conn, _req(
        actor_role="dev",
        recovery_candidates=(ip.RecoveryAction.NEGOTIATE,)))
    assert decision.peer_role == "qa"

    conn.execute("DELETE FROM task_assignees WHERE role_slug='qa'")
    _reviewer(conn, "auditor")
    conn.commit()
    decision = ip.evaluate_interrupt(conn, _req(
        actor_role="dev",
        recovery_candidates=(ip.RecoveryAction.NEGOTIATE,)))
    assert decision.peer_role == "auditor"


def test_peer_negotiation_ignores_self_and_reserved_roles(conn):
    _task(conn)
    _planner(conn, "pm")
    _assignee(conn, "pm")
    _assignee(conn, "human")
    _assignee(conn, "system")
    decision = ip.evaluate_interrupt(conn, _req(
        actor_role="pm",
        recovery_candidates=(ip.RecoveryAction.NEGOTIATE,)))
    assert decision.disposition == NOTIFY
    assert decision.reason == "recovery_exhausted"
    assert decision.peer_role is None


def test_mention_candidate_order_can_negotiate_before_retry(conn):
    _task(conn)
    _run(conn, recovery_count=0)
    _planner(conn, "pm")
    decision = ip.evaluate_interrupt(conn, _req(
        actor_role="dev", run_id="R1",
        recovery_candidates=(ip.RecoveryAction.NEGOTIATE,
                             ip.RecoveryAction.RETRY)))
    assert decision.disposition == ip.InterruptDisposition.PEER_NEGOTIATION
    assert decision.recovery == ip.RecoveryAction.NEGOTIATE
    actions = [c["action"] for c in decision.evidence["recovery_candidates"]]
    assert actions == ["negotiate", "retry"]
    assert [c["available"] for c in decision.evidence["recovery_candidates"]] \
        == [True, True]


def test_peer_negotiation_error_names_the_responsible_role(conn):
    _task(conn)
    _planner(conn, "pm")
    request = _req(actor_role="dev",
                   recovery_candidates=(ip.RecoveryAction.NEGOTIATE,))
    decision = ip.evaluate_interrupt(conn, request)
    error = ip.peer_negotiation_error(
        decision, prefix="mention_peer_negotiation",
        suffix="instead of a human mention")
    assert error is not None
    assert "mention_peer_negotiation: negotiate pm" in str(error)
    assert "human mention" in str(error)


def test_peer_negotiation_error_is_none_for_other_dispositions(conn):
    _task(conn)
    decision = ip.evaluate_interrupt(conn, _req(
        recovery_candidates=(ip.RecoveryAction.RETRY,)))
    assert ip.peer_negotiation_error(
        decision, prefix="x", suffix="y") is None


# ---- rule 6: no gating, no recovery -------------------------------------


@pytest.mark.parametrize("strength", [
    ip.InterruptStrength.NOTIFY,
    ip.InterruptStrength.ASK,
    ip.InterruptStrength.DECIDE,
])
def test_no_gating_no_recovery_downgrades_to_notify(conn, strength):
    _task(conn)
    decision = ip.evaluate_interrupt(conn, _req(strength=strength))
    assert decision.disposition == NOTIFY
    assert decision.reason == "no_escalation_required"
    assert decision.recovery is None


def test_empty_candidates_are_not_exhaustion(conn):
    _task(conn)
    decision = ip.evaluate_interrupt(conn, _req(
        recovery_candidates=()))
    assert decision.disposition == NOTIFY
    assert decision.reason == "no_escalation_required"


# ---- formal L1 gates bypass the policy (H12) -----------------------------


def test_formal_gate_paths_never_consult_interrupt_policy(conn, monkeypatch):
    """Gate/acceptance/final review/findings/draft approval never downgrade.

    Monkeypatching the policy entry points to fail proves the formal gate
    paths do not consult them at all: a decision packet, finding disposition,
    final review or draft approval must have no ask/notify/local fallback.
    """
    from anvil.services import board as board_service
    from anvil.services import findings as findings_service
    from anvil.services import roles as roles_service
    from anvil.services import tasks as tasks_service
    from anvil.services import workflow as wf_service

    consulted: list[str] = []

    def forbidden(*args, **kwargs):
        consulted.append("interrupt_policy")
        raise AssertionError("formal gate consulted interrupt policy")

    monkeypatch.setattr(ip, "evaluate_interrupt", forbidden)
    monkeypatch.setattr(ip, "record_interrupt_decision", forbidden)

    _task(conn)  # T1
    for slug in ("dev", "qa"):
        roles_service.create(conn, slug=slug, display_name=slug, definition={})

    # Gate step: packet creation, human approval, and a decision/acceptance
    # step all go through reviews.ensure_packet / record_decision.
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S0", "title": "实现", "role": "dev"},
        {"id": "S1", "title": "设计评审", "role": "dev", "gate": True,
         "reviewer": "qa", "depends_on": ["S0"],
         "acceptance": ["覆盖接口契约"]},
        {"id": "D1", "title": "验收决策", "role": "qa", "kind": "decision",
         "depends_on": ["S1"], "on_reject": ["S0"]},
    ]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})
    wf_service.submit_step(conn, wf["id"], "S0", "dev", "实现完成")
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r2"})
    wf_service.submit_step(conn, wf["id"], "S1", "dev", "设计完成")
    wf_service.review_step(conn, wf["id"], "S1", True, "通过")
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r3"})
    wf_service.decide_step(conn, wf["id"], "D1", "qa", True, "通过")

    # Finding confirm / false-positive are human-only formal dispositions.
    conn.execute("UPDATE tasks SET issue_board_enabled=1 WHERE id='T1'")
    now = now_iso()
    for fid in ("F1", "F2"):
        conn.execute(
            "INSERT INTO task_findings "
            "(id, task_id, author_role, status, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?)",
            (fid, "T1", "qa", "submitted", now, now))
    conn.commit()
    findings_service.confirm_finding(conn, "T1", "F1", "human")
    findings_service.mark_false_positive(conn, "T1", "F2", "human")

    # Final task review (reject avoids the readiness/board coupling).
    conn.execute(
        "INSERT INTO tasks (id, title, status, created_at, updated_at) "
        "VALUES ('T2', 't', 'in_review', ?, ?)", (now, now))
    conn.commit()
    with pytest.raises(PermissionError, match="only a human"):
        tasks_service.review(conn, "T2", False, "dev",
                             notify_rework=False, notify_parent=False)
    tasks_service.review(conn, "T2", False, "human",
                         notify_rework=False, notify_parent=False)

    # Brief confirmation is the human-only L1 gate for pre-execution intent.
    from anvil.services import brief_session
    from anvil.util import ConflictError

    brief = {"goal": "g", "true_intent": "i", "acceptance": ["a"],
             "weight": "standard", "plan_shape": "flat"}
    conn.execute(
        "INSERT INTO tasks (id, title, status, clarification_status, "
        "created_at, updated_at) VALUES ('T3','t','in_progress',"
        "'in_progress',?,?)", (now, now))
    conn.execute(
        "INSERT INTO tasks (id, title, status, clarification_status, "
        "created_at, updated_at) VALUES ('T4','t','in_progress',"
        "'in_progress',?,?)", (now, now))
    conn.commit()
    confirmed = brief_session.confirm(conn, "T3", brief=brief, actor="human")
    assert confirmed["status"] == "confirmed"
    with pytest.raises(ConflictError, match="only human"):
        brief_session.confirm(conn, "T4", brief=brief, actor="dev")

    # Real risk gate: an AI decision role must not approve a triggered gate;
    # only the human can override and release it.
    conn.execute(
        "INSERT INTO tasks (id, title, status, created_at, updated_at) "
        "VALUES ('T5', 'risk', 'in_progress', ?, ?)", (now, now))
    conn.commit()
    risk_wf = wf_service.create_workflow(conn, "T5", {"steps": [
        {"id": "S0", "title": "实现", "role": "dev"},
        {"id": "D1", "title": "安全放行", "role": "qa", "kind": "decision",
         "depends_on": ["S0"], "on_reject": ["S0"],
         "escalate": ["policy_or_security"]},
    ]})
    wf_service.advance(conn, risk_wf["id"], starter=lambda *a: {"id": "r-risk1"})
    wf_service.submit_step(conn, risk_wf["id"], "S0", "dev", "实现完成")
    wf_service.advance(conn, risk_wf["id"], starter=lambda *a: {"id": "r-risk2"})
    with pytest.raises(ConflictError, match="escalation_required"):
        wf_service.decide_step(conn, risk_wf["id"], "D1", "qa", True, "AI 通过")
    wf_service.decide_step(
        conn, risk_wf["id"], "D1", "human", True, "人工确认放行",
        override_reason="安全负责人人工确认")

    # Draft approval is the human L1 gate for planning artifacts.
    draft = board_service.create_draft(
        conn, goal="g",
        tree={"id": "root", "title": "g", "type": "epic", "children": []},
        created_by="agent:pm")
    with pytest.raises(PermissionError, match="only a human"):
        board_service.approve(conn, [draft["id"]], by="agent:pm")
    board_service.approve(conn, [draft["id"]])

    assert consulted == []


# ---- audit ---------------------------------------------------------------


def test_record_interrupt_decision_writes_audit_payload(conn):
    _task(conn)
    _workflow(conn)
    _step(conn, reversible=0)
    request = _req(workflow_id="W1", step_id="S1",
                   strength=ip.InterruptStrength.DECIDE)
    decision = ip.evaluate_interrupt(conn, request)
    ip.record_interrupt_decision(conn, request, decision)

    rows = conn.execute(
        "SELECT * FROM audit WHERE action='interrupt.decision'").fetchall()
    assert len(rows) == 1
    row = rows[0]
    # System-authored audit; the producer path stays in the payload (fix 5).
    assert row["role_slug"] is None
    assert row["task_id"] == "T1"
    payload = json.loads(row["payload_json"])
    assert payload["producer"] == "producer-role"
    assert payload["kind"] == "mention"
    assert payload["requested_strength"] == "decide"
    assert payload["disposition"] == "decide"
    assert payload["recovery_action"] is None
    assert payload["reason"] == "irreversible_action"
    assert payload["policy_version"] == ip.POLICY_VERSION
    assert isinstance(payload["evidence"], dict)


def test_record_interrupt_decision_does_not_commit(conn):
    _task(conn)
    request = _req()
    decision = ip.evaluate_interrupt(conn, request)
    ip.record_interrupt_decision(conn, request, decision)
    assert conn.execute(
        "SELECT COUNT(*) FROM audit WHERE action='interrupt.decision'"
    ).fetchone()[0] == 1
    conn.rollback()
    assert conn.execute(
        "SELECT COUNT(*) FROM audit WHERE action='interrupt.decision'"
    ).fetchone()[0] == 0


# ---- read-only -----------------------------------------------------------


def test_evaluate_is_read_only(conn):
    _task(conn)
    _workflow(conn)
    _run(conn)
    _step(conn, recovery_count=0)
    _packet(conn)

    def counts():
        return tuple(
            conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("activities", "audit", "events", "runs",
                          "workflow_steps", "gate_packets")
        )

    before = counts()
    ip.evaluate_interrupt(conn, _req(
        workflow_id="W1", step_id="S1", run_id="R1", packet_id="P1",
        recovery_candidates=(ip.RecoveryAction.RETRY,)))
    assert counts() == before
