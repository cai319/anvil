"""Interrupt necessity policy: the v1 decision matrix.

Service-layer tests only. ``evaluate_interrupt`` is read-only; every test
calls it inside the fixture database and never commits on its behalf.
"""
from __future__ import annotations

import json
import sqlite3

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


def test_retry_run_budget_exhausted(conn):
    _task(conn)
    _run(conn, recovery_count=config.RUN_AUTO_RECOVER_MAX_ATTEMPTS)
    decision = ip.evaluate_interrupt(conn, _req(
        run_id="R1", recovery_candidates=(ip.RecoveryAction.RETRY,)))
    assert decision.disposition == ASK
    assert decision.reason == "recovery_exhausted"
    candidate = decision.evidence["recovery_candidates"][0]
    assert candidate["available"] is False
    assert candidate["reason"] == "retry_budget_exhausted"


def test_retry_step_budget_exhausted(conn):
    _task(conn)
    _workflow(conn)
    _step(conn, recovery_count=config.AUTO_RECOVER_MAX_ATTEMPTS)
    decision = ip.evaluate_interrupt(conn, _req(
        workflow_id="W1", step_id="S1",
        recovery_candidates=(ip.RecoveryAction.RETRY,)))
    assert decision.disposition == ASK
    assert decision.reason == "recovery_exhausted"


def test_retry_requires_run_or_step(conn):
    _task(conn)
    decision = ip.evaluate_interrupt(conn, _req(
        recovery_candidates=(ip.RecoveryAction.RETRY,)))
    assert decision.disposition == ASK
    assert decision.reason == "recovery_exhausted"
    assert (decision.evidence["recovery_candidates"][0]["reason"]
            == "retry_requires_run_or_step")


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
        workflow_id="W1", step_id="S1",
        recovery_candidates=(ip.RecoveryAction.REPLAN,)))
    assert decision.disposition == ASK
    assert decision.reason == "recovery_exhausted"
    assert (decision.evidence["recovery_candidates"][0]["reason"]
            == "replan_already_used")


def test_replan_requires_step(conn):
    _task(conn)
    decision = ip.evaluate_interrupt(conn, _req(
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


def test_recovery_exhausted_downgrades_requested_decide(conn):
    """Exhaustion is not a substantive gating fact: ask instead of deciding."""
    _task(conn)
    decision = ip.evaluate_interrupt(conn, _req(
        strength=ip.InterruptStrength.DECIDE,
        recovery_candidates=(ip.RecoveryAction.RETRY,)))
    assert decision.disposition == ASK
    assert decision.reason == "recovery_exhausted"
    assert decision.evidence["recovery_exhausted"] is True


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
