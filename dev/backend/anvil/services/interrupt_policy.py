"""Interrupt necessity: decide whether a proposed interruption is warranted.

This is a deep, read-only policy module. Producers describe *what* they want to
interrupt with (:class:`InterruptRequest`); the module reads the authoritative
task/workflow/run/finding/packet facts itself and returns an
:class:`InterruptDecision`. It never executes recovery and never changes
business state.

Rule order (v1)
---------------
1. task missing -> ``ask`` / ``task_missing``.
2. an unresolved workflow/step/run/finding/packet reference (or any read error)
   -> ``ask`` / ``policy_insufficient_facts`` (fail open).
3. collect substantive gating facts: ``irreversible_action``, ``high_risk``,
   ``core_deliverable`` and packet escalation triggers.
4. gating -> ``decide`` only when the producer asked for ``decide``, else
   ``ask``; the first gating fact is the reason.
5. no gating -> first available recovery candidate -> ``local_recovery``.
6. no gating and no available recovery -> if recovery candidates were offered
   they are exhausted and the request fails open to ``ask`` /
   ``recovery_exhausted``; with no candidates at all it falls back to
   ``notify`` / ``no_escalation_required`` (an explicit ``ask``/``decide`` is
   downgraded).
7. the policy never raises a request to ``decide`` on its own.

Budget exhaustion is therefore not a human-gating fact: it never justifies a
formal decision by itself, but it also never silently drops an interruption.

Hints are producer self-reports and can only escalate: only ``irreversible``,
``core_deliverable`` and ``risk_level`` are honoured, a true hint may add a
gating fact, and a false hint never removes a database fact. Unknown keys or
values stay unknown (fail open).

Boundaries
----------
Acceptance approval, final task review, finding confirm/false-positive and
task cancel/reopen/delete are protected human-only actions and deliberately
have no ``InterruptKind`` here. The policy does not drive the mention/slice/
finding state machines and does not write ``decision_requests``.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping

from .. import config
from ..util import ConflictError
from . import decision_packet, ledger

# Bump when the decision matrix changes; recorded on every decision/audit.
POLICY_VERSION = "v1"

# Producer self-report keys the policy is willing to honour (escalate only).
HINT_KEYS = frozenset({"irreversible", "core_deliverable", "risk_level"})


class InterruptKind(str, Enum):
    MENTION = "mention"
    SLICE_DECISION = "slice_decision"
    REPLAN = "replan"
    WORKFLOW_REVISION = "workflow_revision"


class InterruptStrength(str, Enum):
    NOTIFY = "notify"
    ASK = "ask"
    DECIDE = "decide"


class InterruptDisposition(str, Enum):
    LOCAL_RECOVERY = "local_recovery"
    NOTIFY = "notify"
    ASK = "ask"
    DECIDE = "decide"


class RecoveryAction(str, Enum):
    RETRY = "retry"
    REPLAN = "replan"


@dataclass(frozen=True)
class InterruptRequest:
    task_id: str
    producer: str
    kind: InterruptKind
    requested_strength: InterruptStrength
    workflow_id: str | None = None
    slice_id: str | None = None
    step_id: str | None = None
    run_id: str | None = None
    finding_id: str | None = None
    packet_id: str | None = None
    message: str = ""
    hints: Mapping[str, Any] = field(default_factory=dict)
    recovery_candidates: tuple[RecoveryAction, ...] = ()


@dataclass(frozen=True)
class InterruptDecision:
    disposition: InterruptDisposition
    recovery: RecoveryAction | None
    reason: str
    evidence: dict
    policy_version: str


class _InsufficientFacts(Exception):
    """A supplied reference could not be resolved or a read failed."""

    def __init__(self, missing_refs: tuple[str, ...] = (), error: str | None = None):
        super().__init__(error or "policy_insufficient_facts")
        self.missing_refs = missing_refs
        self.error = error


def _value(value: Any) -> Any:
    return value.value if isinstance(value, Enum) else value


def _decision(disposition: InterruptDisposition,
              recovery: RecoveryAction | None, reason: str,
              evidence: dict) -> InterruptDecision:
    return InterruptDecision(
        disposition=disposition,
        recovery=recovery,
        reason=reason,
        evidence=dict(evidence),
        policy_version=POLICY_VERSION,
    )


def _base_evidence(request: InterruptRequest) -> dict:
    return {
        "task_id": request.task_id,
        "producer": request.producer,
        "kind": _value(request.kind),
        "requested_strength": _value(request.requested_strength),
        "workflow_id": request.workflow_id,
        "slice_id": request.slice_id,
        "step_id": request.step_id,
        "run_id": request.run_id,
        "finding_id": request.finding_id,
        "packet_id": request.packet_id,
        "gating_facts": [],
        "recovery_candidates": [],
    }


# ---- fact resolution -----------------------------------------------------


def _task_exists(conn: sqlite3.Connection, task_id: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone() is not None


def _resolve_facts(conn: sqlite3.Connection, request: InterruptRequest):
    """Load every supplied reference; raise ``_InsufficientFacts`` on a miss.

    References are task-scoped: a workflow/step/run/finding/packet belonging to
    another task does not count as resolved.
    """
    missing: list[str] = []
    workflow = step = run = finding = packet = None

    if request.workflow_id:
        row = conn.execute(
            "SELECT * FROM workflows WHERE id=? AND task_id=?",
            (request.workflow_id, request.task_id)).fetchone()
        if row is None:
            missing.append("workflow_id")
        else:
            workflow = dict(row)

    if request.step_id:
        if request.workflow_id:
            if workflow is None:
                missing.append("step_id")
            else:
                row = conn.execute(
                    "SELECT * FROM workflow_steps WHERE workflow_id=? AND step_id=?",
                    (request.workflow_id, request.step_id)).fetchone()
                if row is None:
                    missing.append("step_id")
                else:
                    step = dict(row)
        else:
            row = conn.execute(
                "SELECT s.* FROM workflow_steps s "
                "JOIN workflows w ON w.id=s.workflow_id "
                "WHERE s.step_id=? AND w.task_id=? "
                "ORDER BY w.created_at DESC, w.rowid DESC LIMIT 1",
                (request.step_id, request.task_id)).fetchone()
            if row is None:
                missing.append("step_id")
            else:
                step = dict(row)

    if request.run_id:
        row = conn.execute(
            "SELECT * FROM runs WHERE id=? "
            "AND (task_id IS NULL OR task_id=?)",
            (request.run_id, request.task_id)).fetchone()
        if row is None:
            missing.append("run_id")
        else:
            run = dict(row)

    if request.finding_id:
        row = conn.execute(
            "SELECT * FROM task_findings WHERE id=? AND task_id=?",
            (request.finding_id, request.task_id)).fetchone()
        if row is None:
            missing.append("finding_id")
        else:
            finding = dict(row)

    if request.packet_id:
        row = conn.execute(
            "SELECT * FROM gate_packets WHERE id=? AND task_id=?",
            (request.packet_id, request.task_id)).fetchone()
        if row is None:
            missing.append("packet_id")
        else:
            # DecisionPacket owns packet normalization (parsed or raw row) and
            # the evidence/acceptance judgments below.
            packet = decision_packet.normalize_packet(dict(row))

    if missing:
        raise _InsufficientFacts(missing_refs=tuple(missing))
    return workflow, step, run, finding, packet


# ---- gating facts --------------------------------------------------------


def _hint_true(hints: Mapping[str, Any], key: str) -> bool:
    value = hints.get(key)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value == 1
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return False


def _hint_risk_critical(hints: Mapping[str, Any]) -> bool:
    return str(hints.get("risk_level") or "").strip().lower() == "critical"


def _gating_facts(conn: sqlite3.Connection, request: InterruptRequest,
                  step: dict | None,
                  packet: dict | None) -> list[str]:
    facts: list[str] = []
    reversible_db = step is not None and not bool(step.get("reversible", 1))
    if reversible_db or _hint_true(request.hints, "irreversible"):
        facts.append("irreversible_action")
    risk_db = (step is not None
               and str(step.get("risk_level") or "normal") == "critical")
    if risk_db or _hint_risk_critical(request.hints):
        facts.append("high_risk")
    if _hint_true(request.hints, "core_deliverable"):
        facts.append("core_deliverable")
    if request.packet_id:
        # Lazy import: ``reviews`` imports the ledger, and producers import this
        # module; keep the package edge out of the import-time graph.
        from . import reviews

        # reviews delegates packet evidence/acceptance facts to DecisionPacket.
        for trigger in reviews.escalation_triggers(
                step or {}, packet, conn=conn, task_id=request.task_id,
                run_id=request.run_id):
            if trigger not in facts:
                facts.append(trigger)
    return facts


# ---- recovery availability ----------------------------------------------


def _retry_available(request: InterruptRequest, step: dict | None,
                     run: dict | None) -> tuple[bool, str, list[dict]]:
    checks: list[dict] = []
    if request.run_id and run is not None:
        count = int(run.get("recovery_count") or 0)
        cap = int(config.RUN_AUTO_RECOVER_MAX_ATTEMPTS)
        checks.append({"source": "run", "count": count, "cap": cap,
                       "available": count < cap})
    if request.step_id and step is not None:
        count = int(step.get("recovery_count") or 0)
        cap = int(config.AUTO_RECOVER_MAX_ATTEMPTS)
        checks.append({"source": "step", "count": count, "cap": cap,
                       "available": count < cap})
    if not checks:
        return False, "retry_requires_run_or_step", checks
    if any(check["available"] for check in checks):
        return True, "retry_available", checks
    return False, "retry_budget_exhausted", checks


def _replan_available(step: dict | None) -> tuple[bool, str, dict]:
    if step is None:
        return False, "replan_requires_step", {}
    raw = step.get("slice_replan_json")
    if raw:
        try:
            record = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise _InsufficientFacts(
                error=f"slice_replan_json: {exc}") from exc
        if not isinstance(record, dict):
            raise _InsufficientFacts(
                error="slice_replan_json is not an object")
        count = int(record.get("count") or 0)
    else:
        count = 0
    if count == 0:
        return True, "replan_available", {"count": count}
    return False, "replan_already_used", {"count": count}


def _availability(request: InterruptRequest, step: dict | None, run: dict | None,
                  raw_action: Any) -> tuple[RecoveryAction | None, bool, str, dict]:
    try:
        action = (raw_action if isinstance(raw_action, RecoveryAction)
                  else RecoveryAction(str(raw_action)))
    except ValueError:
        return None, False, "unknown_recovery_action", {}
    if action == RecoveryAction.RETRY:
        available, reason, checks = _retry_available(request, step, run)
        return action, available, reason, {"checks": checks}
    if action == RecoveryAction.REPLAN:
        available, reason, detail = _replan_available(step)
        return action, available, reason, detail
    return action, False, "unknown_recovery_action", {}


# ---- public interface ----------------------------------------------------


def evaluate_interrupt(conn: sqlite3.Connection,
                       request: InterruptRequest) -> InterruptDecision:
    """Return the interrupt disposition. Read-only: writes and commits nothing."""
    try:
        return _evaluate(conn, request)
    except _InsufficientFacts as exc:
        evidence = _base_evidence(request)
        evidence["missing_refs"] = list(exc.missing_refs)
        if exc.error:
            evidence["error"] = exc.error
        return _decision(InterruptDisposition.ASK, None,
                         "policy_insufficient_facts", evidence)
    except Exception as exc:  # fail open on any read error
        evidence = _base_evidence(request)
        evidence["error"] = f"{type(exc).__name__}: {exc}"
        return _decision(InterruptDisposition.ASK, None,
                         "policy_insufficient_facts", evidence)


def _evaluate(conn: sqlite3.Connection,
              request: InterruptRequest) -> InterruptDecision:
    evidence = _base_evidence(request)

    if not _task_exists(conn, request.task_id):
        return _decision(InterruptDisposition.ASK, None,
                         "task_missing", evidence)

    _workflow, step, run, _finding, packet = _resolve_facts(conn, request)

    gating = _gating_facts(conn, request, step, packet)

    candidate_results: list[dict] = []
    first_available: RecoveryAction | None = None
    for raw_action in request.recovery_candidates:
        action, available, reason, detail = _availability(
            request, step, run, raw_action)
        candidate_results.append({
            "action": _value(action) if action is not None else str(_value(raw_action)),
            "available": available,
            "reason": reason,
            **detail,
        })
        if available and first_available is None and action is not None:
            first_available = action

    exhausted = bool(request.recovery_candidates) and first_available is None

    evidence["gating_facts"] = gating
    evidence["recovery_candidates"] = candidate_results
    evidence["recovery_exhausted"] = exhausted

    if gating:
        # The only path to ``decide``: a substantive gating fact plus an
        # explicit decide.
        disposition = (InterruptDisposition.DECIDE
                       if request.requested_strength == InterruptStrength.DECIDE
                       else InterruptDisposition.ASK)
        return _decision(disposition, None, gating[0], evidence)

    if first_available is not None:
        return _decision(InterruptDisposition.LOCAL_RECOVERY, first_available,
                         "local_recovery_available", evidence)

    if exhausted:
        # Local recovery was attempted but its budget is spent. Ask rather
        # than silently downgrade to a notification.
        return _decision(InterruptDisposition.ASK, None,
                         "recovery_exhausted", evidence)

    return _decision(InterruptDisposition.NOTIFY, None,
                     "no_escalation_required", evidence)


def local_recovery_error(decision: InterruptDecision, *, prefix: str,
                         suffix: str) -> ConflictError | None:
    """Return the actionable 409-style error for a ``local_recovery`` outcome.

    Callers own the transaction: commit the audit first when the raise must
    survive request-level rollback, then ``raise`` the returned error.
    """
    if decision.disposition is not InterruptDisposition.LOCAL_RECOVERY:
        return None
    action = (_value(decision.recovery)
              if decision.recovery is not None else "local_recovery")
    return ConflictError(f"{prefix}: {action} {suffix}".strip())


def record_interrupt_decision(conn: sqlite3.Connection,
                              request: InterruptRequest,
                              decision: InterruptDecision) -> None:
    """Write only the ``interrupt.decision`` audit; the caller owns the commit."""
    ledger.emit_audit(
        conn,
        # System-authored: ``request.producer`` is a function path, not a role.
        role_slug=None,
        task_id=request.task_id,
        action="interrupt.decision",
        payload={
            "producer": request.producer,
            "kind": _value(request.kind),
            "requested_strength": _value(request.requested_strength),
            "disposition": _value(decision.disposition),
            "recovery_action": _value(decision.recovery)
            if decision.recovery is not None else None,
            "reason": decision.reason,
            "policy_version": decision.policy_version,
            "evidence": dict(decision.evidence),
        },
    )
