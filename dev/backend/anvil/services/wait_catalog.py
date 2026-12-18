"""Single Wait Catalog (#477): one derivation for wait facts and HumanTodos.

The catalog owns every human-wait source: workflow decision packets, gates,
slice decisions, mentions, issue-board confirmation, final review, planning
drafts, clarification and rework escalation. Each source yields a
:class:`WaitEntry` carrying both the stable WaitFact metadata and the swept
``HumanTodo`` draft; ``human_todo_sources``, ``human_todos.sync``, the inbox,
the task read model, readiness and closeout all consume this one catalogue.

Signals covered (spec ticket 2 / S1-S8):

S1  ``gate_packets.status='pending_human'`` on a running workflow, decision step
S2  gate step (``gate=1``) in ``submitted`` status
S3  decision step in ``submitted`` status with a pending packet
S4  run ``suspended`` with ``suspend_kind='waiting_human'``
S5  pending slice-level ``decision_requests`` row
S6  legacy role->human mention with no human activity after it
S7  issue board genuinely waiting on a human: completed board with gating
    submitted findings, or a no-reviewer enabled board awaiting human
    completion/decision (empty no-reviewer boards auto-pass and never wait)
S8  acceptance step (``accepts_task``) waiting on a pending human packet
S9  failed step escalated after exhausting reworks (``rework_escalated``)

S8 takes precedence over the generic decision reason for the same packet, so the
display reads 「待最终验收」 instead of 「待决策」.

The signal catalogue at the bottom of this module is the only place that knows
a signal's id, reason, precedence, scope and reconcile eligibility. The scalar
entry point (``workflow_awaiting_human`` / ``task_awaiting_human``) and the
batched one (``task_awaiting_human_batch``) both fold that same table, so they
cannot drift: each detector accepts a list of ids, which makes the scalar call
a one-element batch. Detectors run in precedence order and only for ids not yet
matched, which keeps the SQL grouped (no N+1) while preserving the "legacy
mention is a fallback" cost model.

WaitFacts (#424 / #433)
------------------------
``WaitFact`` is the per-step / per-run read model consumed by workflow/slices
APIs and the workflow UI.  ``waiting_reason`` is a stable enum equal to the
matching ``SIGNALS`` id: ``acceptance``, ``decision_packet``, ``gate``,
``suspended``, ``slice_decision``, ``legacy_mention``, ``findings``,
``rework_escalation``.  ``waiting_since`` is always a stable anchor
(packet/decision/mention/board ``created_at``, gate ``submitted_at``, step
``ended_at/updated_at``) and never the mutable ``run.started_at``.  A generic
suspended wait without underlying evidence leaves ``waiting_since`` null.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Callable

from .. import config
from ..util import jloads

# --- Signal ids (selector keys for callers that only care about a subset) ----
SIGNAL_ACCEPTANCE = "acceptance"             # S8 (before generic decision)
SIGNAL_DECISION_PACKET = "decision_packet"   # S1 + S3
SIGNAL_GATE = "gate"                         # S2
SIGNAL_SUSPENDED = "suspended"               # S4
SIGNAL_SLICE_DECISION = "slice_decision"     # S5
SIGNAL_LEGACY_MENTION = "legacy_mention"     # S6
SIGNAL_FINDINGS = "findings"                 # S7
SIGNAL_REWORK_ESCALATION = "rework_escalation"  # S9
# Catalog sources outside the legacy workflow-signal fold (task-level waits).
SIGNAL_CLARIFICATION = "clarification"
SIGNAL_PLAN_DRAFT = "plan_draft"
SIGNAL_TASK_REVIEW = "task_review"
SIGNAL_DELEGATION = "delegation"

# --- Reasons exposed by the task read model / display layer -----------------
REASON_DECISION = "decision"
REASON_GATE = "gate"
REASON_MENTION = "mention"
REASON_SLICE_DECISION = "slice_decision"
REASON_FINDINGS = "findings"
REASON_ACCEPTANCE = "acceptance"
REASON_CLARIFICATION = "clarification"
REASON_PLAN_DRAFT = "draft"
REASON_REVIEW = "review"


@dataclass(frozen=True)
class HumanWait:
    """Result of the shared predicate. ``reason`` is None when not waiting."""

    awaiting: bool = False
    reason: str | None = None
    workflow_id: str | None = None
    signal: str | None = None

    def as_fields(self) -> dict:
        """Additive task read-model fields (display only; status is untouched)."""
        return {
            "awaiting_human": self.awaiting,
            "awaiting_human_reason": self.reason,
        }


NOT_WAITING = HumanWait()


@dataclass(frozen=True)
class WaitFact:
    """Per-step / per-run wait fact (the three additive read-model fields).

    ``waiting_reason`` is one of ``ALL_SIGNALS`` when ``waiting_for_human`` is
    true; ``waiting_since`` is the stable evidence anchor or ``None``.
    """

    waiting_for_human: bool = False
    waiting_reason: str | None = None
    waiting_since: str | None = None

    def as_fields(self) -> dict:
        return {
            "waiting_for_human": self.waiting_for_human,
            "waiting_reason": self.waiting_reason,
            "waiting_since": self.waiting_since,
        }


NOT_WAITING_FACT = WaitFact()


def _as_dict(value) -> dict | None:
    if value is None:
        return None
    return value if isinstance(value, dict) else dict(value)


def _task_active(task: dict | sqlite3.Row | None) -> bool:
    from . import board_facts

    task = _as_dict(task)
    if not task:
        return False
    return board_facts.task_is_active(
        task.get("status"), task.get("archived_at"))


def latest_workflow(conn: sqlite3.Connection, task_id: str) -> dict | None:
    """The task's latest workflow row (execution history is newest-first)."""
    row = conn.execute(
        "SELECT id, task_id, status FROM workflows WHERE task_id=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (task_id,)).fetchone()
    return dict(row) if row is not None else None


# ---------------------------------------------------------------------------
# Signal probes. Each returns the raw evidence so callers (inbox) can render
# the same rows; the combined predicate only needs truthiness.
# ---------------------------------------------------------------------------

# Shared S1/S3 clause: the evidence probe (inbox) and the lean detectors must
# agree on what counts as a pending decision packet.
_PENDING_DECISION_JOINS = (
    "FROM gate_packets p "
    "JOIN workflow_steps s ON s.workflow_id=p.workflow_id "
    "     AND s.step_id=p.step_id "
    "JOIN workflows w ON w.id=p.workflow_id "
)
_PENDING_DECISION_WHERE = (
    "WHERE p.status='pending_human' AND w.status='running' "
    "  AND COALESCE(s.kind,'task')='decision' "
)


def pending_decision_packets(conn: sqlite3.Connection, *,
                             workflow_id: str | None = None) -> list[dict]:
    """S1/S3: ``pending_human`` packet on a running workflow's decision step.

    Covers both a running decision step (S1) and a submitted decision step
    whose packet is still pending (S3). Shape matches the former
    ``reviews.human_decision_items`` row so the inbox can keep rendering it.
    """
    sql = (
        "SELECT p.id, p.task_id, p.workflow_id, p.execution_no, p.step_id, "
        "p.kind, p.revision, p.status, p.authority, p.question, "
        "p.options_json, p.acceptance_json, p.evidence_json, p.upstream_json, "
        "p.risks_json, p.recommendation_json, p.plan_review_json, "
        "p.artifact_json, p.evidence_digest, p.sla_seconds, p.deadline_at, "
        "p.created_by, p.created_at, p.superseded_by, "
        "s.title, s.role_slug, s.status AS step_status, s.kind AS step_kind, "
        "t.title AS task_title, w.definition_json AS workflow_definition_json "
        + _PENDING_DECISION_JOINS
        + "LEFT JOIN tasks t ON t.id=p.task_id "
        + _PENDING_DECISION_WHERE
    )
    params: list = []
    if workflow_id is not None:
        sql += " AND p.workflow_id=?"
        params.append(workflow_id)
    sql += " ORDER BY p.created_at"
    out: list[dict] = []
    acceptance_enabled = getattr(config, "ACCEPTANCE_STEP_ENABLED", False)
    accepts_by_workflow: dict[str, set[str]] = {}
    for row in conn.execute(sql, params).fetchall():
        d = dict(row)
        for key in ("options", "acceptance", "evidence", "upstream", "risks"):
            d[key] = jloads(d.pop(key + "_json"), [])
        for key in ("recommendation", "plan_review"):
            d[key] = jloads(d.pop(key + "_json"), {})
        definition_json = d.pop("workflow_definition_json", None)
        wid = str(d.get("workflow_id") or "")
        if wid not in accepts_by_workflow:
            # ``accepts_task`` lives in the workflow definition JSON (ADR-0010),
            # never on ``workflow_steps``.
            from .workflow_common import definition_accepts_task_ids
            accepts_by_workflow[wid] = definition_accepts_task_ids(
                jloads(definition_json, {}))
        # Additive evidence for the S8 probe and the inbox copy. Flag off keeps
        # accepts_task inert so the UI does not promise 「通过即结项」 while the
        # approval still follows the old task-level review path.
        d["accepts_task"] = (
            acceptance_enabled
            and str(d.get("step_id") or "") in accepts_by_workflow[wid])
        out.append(d)
    return out


def pending_acceptance_packets(conn: sqlite3.Connection, *,
                               workflow_id: str | None = None) -> list[dict]:
    """S8: pending human packet on a step declared ``accepts_task``."""
    return [p for p in pending_decision_packets(conn, workflow_id=workflow_id)
            if p.get("accepts_task")]


def submitted_gate_steps(conn: sqlite3.Connection, *,
                         workflow_id: str | None = None,
                         kinds: tuple[str, ...] | None = None) -> list[dict]:
    """S2: ``gate=1`` step submitted and waiting for human review."""
    sql = (
        "SELECT s.workflow_id, s.step_id, s.title, s.role_slug, s.summary, "
        "s.kind, s.submitted_at, s.updated_at, w.task_id, t.title AS task_title "
        "FROM workflow_steps s "
        "JOIN workflows w ON w.id=s.workflow_id "
        "LEFT JOIN tasks t ON t.id=w.task_id "
        "WHERE s.gate=1 AND s.status='submitted' AND w.status='running'"
    )
    params: list = []
    if workflow_id is not None:
        sql += " AND s.workflow_id=?"
        params.append(workflow_id)
    if kinds:
        placeholders = ",".join("?" for _ in kinds)
        sql += f" AND COALESCE(s.kind,'task') IN ({placeholders})"
        params.extend(kinds)
    sql += " ORDER BY s.updated_at"
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def suspended_waiting_human_ids(conn: sqlite3.Connection,
                                workflow_ids: list[str] | tuple[str, ...] | None = None
                                ) -> set[str]:
    """S4: workflow ids that have a ``suspended/waiting_human`` run."""
    sql = ("SELECT DISTINCT workflow_id FROM runs "
           "WHERE status='suspended' AND suspend_kind='waiting_human' "
           "AND workflow_id IS NOT NULL")
    params: list = []
    if workflow_ids is not None:
        ids = list(workflow_ids)
        if not ids:
            return set()
        sql += " AND workflow_id IN (" + ",".join("?" for _ in ids) + ")"
        params.extend(ids)
    return {str(r["workflow_id"]) for r in conn.execute(sql, params).fetchall()}


def pending_slice_decision_ids(conn: sqlite3.Connection,
                               workflow_ids: list[str] | tuple[str, ...] | None = None
                               ) -> set[str]:
    """S5: workflow ids that have a pending slice-level decision request."""
    sql = ("SELECT DISTINCT workflow_id FROM decision_requests "
           "WHERE state='pending'")
    params: list = []
    if workflow_ids is not None:
        ids = list(workflow_ids)
        if not ids:
            return set()
        sql += " AND workflow_id IN (" + ",".join("?" for _ in ids) + ")"
        params.extend(ids)
    return {str(r["workflow_id"]) for r in conn.execute(sql, params).fetchall()}


def pending_slice_decisions(conn: sqlite3.Connection, *,
                            workflow_id: str | None = None,
                            active_only: bool = True) -> list[dict]:
    """S5 inbox view: pending slice decisions (delegates to slice service)."""
    from . import slice_decisions
    decisions = slice_decisions.list_pending(conn, active_only=active_only)
    if workflow_id is not None:
        decisions = [d for d in decisions
                     if str(d.get("workflow_id")) == str(workflow_id)]
    return decisions


def legacy_mention_wait_for_runs(conn: sqlite3.Connection, task_id: str,
                                 runs) -> bool:
    """S6 over a pre-fetched run set: last role @human with no human reply.

    Only running/submitted runs can be waiting; a new execution supersedes an
    older wait. ``tasks.waiting_for_human`` is the canonical scoped check.
    """
    if not task_id:
        return False
    from . import tasks as tasks_service
    for run in runs:
        if not run["role_slug"]:
            continue
        if tasks_service.waiting_for_human(
                conn, task_id, run["role_slug"],
                slice_key=run["cycle_key"], step_id=run["step_id"],
                since=run["started_at"]):
            return True
    return False


def completed_boards_with_submitted_findings(
        conn: sqlite3.Connection, *,
        task_ids: list[str] | tuple[str, ...] | None = None,
        task_statuses: tuple[str, ...] | None = None) -> list[dict]:
    """S7: issue boards genuinely waiting on a human decision.

    Delegates the wait predicate to :mod:`services.board_facts`, the single
    owner of board-wait facts (task status/flag, board status, reviewers,
    gating submitted/pending findings, changes_requested, empty auto-pass,
    archived/terminal state). Kept as a thin compatibility adapter for callers
    that still read the legacy dict shape.
    """
    from . import board_facts

    ids = None
    if task_ids is not None:
        ids = [str(t) for t in task_ids]
        if not ids:
            return []
    return [
        fact.as_board_dict()
        for fact in board_facts.waiting_boards(
            conn, task_ids=ids, task_statuses=task_statuses)
    ]


# ---------------------------------------------------------------------------
# Signal probes. Each canonical evidence probe powers both the detector fold
# and the WaitFacts evidence collection, so the two can never drift.
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SignalEvidence:
    """One piece of wait evidence for a workflow/step or task."""

    item_id: str
    step_id: str | None = None
    since: str | None = None


def _placeholders(ids: list[str]) -> str:
    return ",".join("?" for _ in ids)


def _ids_from_evidence(items: list[SignalEvidence]) -> set[str]:
    return {item.item_id for item in items}


def _pending_packet_evidence(
        conn: sqlite3.Connection,
        workflow_ids: list[str],
) -> list[tuple[SignalEvidence, bool]]:
    """S1/S3/S8: pending human packets on running decision steps."""
    ids = [str(w) for w in workflow_ids]
    if not ids:
        return []
    rows = conn.execute(
        "SELECT p.workflow_id, p.step_id, p.created_at, w.definition_json "
        + _PENDING_DECISION_JOINS
        + _PENDING_DECISION_WHERE
        + f" AND p.workflow_id IN ({_placeholders(ids)}) "
        "ORDER BY p.created_at", ids).fetchall()
    acceptance_enabled = getattr(config, "ACCEPTANCE_STEP_ENABLED", False)
    accepts: dict[str, set[str]] = {}
    out: list[tuple[SignalEvidence, bool]] = []
    for row in rows:
        wid = str(row["workflow_id"])
        sid = str(row["step_id"]) if row["step_id"] else None
        accepted = False
        if acceptance_enabled and sid:
            if wid not in accepts:
                # ``accepts_task`` lives in the workflow definition JSON
                # (ADR-0010), never on ``workflow_steps``.
                from .workflow_common import definition_accepts_task_ids
                accepts[wid] = definition_accepts_task_ids(
                    jloads(row["definition_json"], {}))
            accepted = sid in accepts[wid]
        out.append((SignalEvidence(wid, sid, row["created_at"]), accepted))
    return out


def _acceptance_evidence(conn: sqlite3.Connection,
                         workflow_ids: list[str]) -> list[SignalEvidence]:
    if not getattr(config, "ACCEPTANCE_STEP_ENABLED", False):
        return []
    return [
        hit for hit, accepted in _pending_packet_evidence(conn, workflow_ids)
        if accepted
    ]


def _decision_packet_evidence(conn: sqlite3.Connection,
                              workflow_ids: list[str]) -> list[SignalEvidence]:
    return [hit for hit, _accepted in _pending_packet_evidence(
        conn, workflow_ids)]


def _gate_evidence(conn: sqlite3.Connection,
                   workflow_ids: list[str]) -> list[SignalEvidence]:
    ids = [str(w) for w in workflow_ids]
    if not ids:
        return []
    rows = conn.execute(
        "SELECT s.workflow_id, s.step_id, s.submitted_at, s.updated_at "
        "FROM workflow_steps s JOIN workflows w ON w.id=s.workflow_id "
        "WHERE s.gate=1 AND s.status='submitted' AND w.status='running' "
        f" AND s.workflow_id IN ({_placeholders(ids)}) "
        "ORDER BY s.updated_at", ids).fetchall()
    return [
        SignalEvidence(
            str(row["workflow_id"]),
            str(row["step_id"]) if row["step_id"] else None,
            row["submitted_at"] or row["updated_at"])
        for row in rows
    ]


def _slice_decision_evidence(
        conn: sqlite3.Connection,
        workflow_ids: list[str],
) -> list[SignalEvidence]:
    ids = [str(w) for w in workflow_ids]
    if not ids:
        return []
    rows = conn.execute(
        "SELECT workflow_id, slice_id, created_at FROM decision_requests "
        "WHERE state='pending' "
        f"AND workflow_id IN ({_placeholders(ids)}) "
        "ORDER BY created_at, rowid", ids).fetchall()
    return [
        SignalEvidence(
            str(row["workflow_id"]),
            str(row["slice_id"]) if row["slice_id"] else None,
            row["created_at"])
        for row in rows
    ]


def _legacy_mention_evidence(
        conn: sqlite3.Connection,
        workflow_ids: list[str],
) -> list[SignalEvidence]:
    ids = [str(w) for w in workflow_ids]
    if not ids:
        return []
    from . import tasks as tasks_service

    rows = conn.execute(
        "SELECT r.workflow_id, r.role_slug, r.step_id, r.cycle_key, "
        "w.task_id FROM runs r JOIN workflows w ON w.id=r.workflow_id "
        "WHERE r.status IN ('running','submitted') "
        f"AND r.workflow_id IN ({_placeholders(ids)})", ids).fetchall()
    out: list[SignalEvidence] = []
    seen: set[tuple] = set()
    for row in rows:
        wid = str(row["workflow_id"])
        role = str(row["role_slug"] or "")
        if not role:
            continue
        scope = (wid, role, row["step_id"], row["cycle_key"])
        if scope in seen:
            continue
        seen.add(scope)
        mention = tasks_service.pending_human_mention(
            conn, str(row["task_id"]), role, row["cycle_key"],
            step_id=row["step_id"])
        if mention is None:
            continue
        sid = str(row["step_id"] or mention.get("step_id") or "") or None
        out.append(SignalEvidence(wid, sid, mention.get("created_at")))
    return out


def _suspended_evidence(conn: sqlite3.Connection,
                        workflow_ids: list[str]) -> list[SignalEvidence]:
    ids = [str(w) for w in workflow_ids]
    if not ids:
        return []
    from . import slice_decisions
    from . import tasks as tasks_service

    rows = conn.execute(
        "SELECT r.workflow_id, r.step_id, r.cycle_key, r.role_slug, w.task_id "
        "FROM runs r JOIN workflows w ON w.id=r.workflow_id "
        "WHERE r.status='suspended' AND r.suspend_kind='waiting_human' "
        f"AND r.workflow_id IN ({_placeholders(ids)})", ids).fetchall()
    if not rows:
        return []
    wf_ids = sorted({str(row["workflow_id"]) for row in rows})
    decision_anchor: dict[tuple[str, str], str] = {}
    for wid in wf_ids:
        for decision in slice_decisions.pending_facts_for_workflow(
                conn, wid):
            sid = str(decision.get("slice_id") or "") or None
            since = decision.get("created_at")
            if sid and since:
                decision_anchor.setdefault((wid, sid), since)
    mention_anchor: dict[tuple[str, str], str] = {}
    for hit in _legacy_mention_evidence(conn, wf_ids):
        if hit.step_id and hit.since:
            mention_anchor.setdefault((hit.item_id, hit.step_id), hit.since)
    out: list[SignalEvidence] = []
    for row in rows:
        wid = str(row["workflow_id"])
        sid = str(row["step_id"] or "") or None
        since = decision_anchor.get((wid, sid)) if sid else None
        if since is None and sid:
            since = mention_anchor.get((wid, sid))
        if since is None and row["role_slug"] and row["task_id"]:
            mention = tasks_service.pending_human_mention(
                conn, str(row["task_id"]), str(row["role_slug"]),
                row["cycle_key"], step_id=row["step_id"])
            if mention is not None:
                since = mention.get("created_at")
        out.append(SignalEvidence(wid, sid, since))
    return out


def _findings_evidence(conn: sqlite3.Connection,
                       task_ids: list[str]) -> list[SignalEvidence]:
    from . import board_facts

    ids = [str(t) for t in task_ids if t]
    if not ids:
        return []
    return [
        SignalEvidence(fact.task_id, None, fact.completed_at)
        for fact in board_facts.waiting_boards(conn, task_ids=ids)
    ]


def _rework_escalation_evidence(
        conn: sqlite3.Connection,
        workflow_ids: list[str],
) -> list[SignalEvidence]:
    """S9: a failed step escalated for a human rework decision."""
    ids = [str(w) for w in workflow_ids]
    if not ids:
        return []
    rows = conn.execute(
        "SELECT s.workflow_id, s.step_id, "
        "COALESCE(s.ended_at, s.updated_at) AS since "
        "FROM workflow_steps s JOIN workflows w ON w.id=s.workflow_id "
        "WHERE s.status='failed' AND s.failure_reason='rework_escalated' "
        "AND w.status='running' "
        f"AND s.workflow_id IN ({_placeholders(ids)})", ids).fetchall()
    return [
        SignalEvidence(
            str(row["workflow_id"]),
            str(row["step_id"]) if row["step_id"] else None,
            row["since"])
        for row in rows
    ]


# Detectors fold the same evidence probes to the matching ids.
def _detect_acceptance(conn: sqlite3.Connection,
                       workflow_ids: list[str]) -> set[str]:
    return _ids_from_evidence(_acceptance_evidence(conn, workflow_ids))


def _detect_decision_packet(conn: sqlite3.Connection,
                            workflow_ids: list[str]) -> set[str]:
    return _ids_from_evidence(_decision_packet_evidence(conn, workflow_ids))


def _detect_gate(conn: sqlite3.Connection,
                 workflow_ids: list[str]) -> set[str]:
    return _ids_from_evidence(_gate_evidence(conn, workflow_ids))


def _detect_suspended(conn: sqlite3.Connection,
                      workflow_ids: list[str]) -> set[str]:
    return _ids_from_evidence(_suspended_evidence(conn, workflow_ids))


def _detect_slice_decision(conn: sqlite3.Connection,
                           workflow_ids: list[str]) -> set[str]:
    return _ids_from_evidence(_slice_decision_evidence(conn, workflow_ids))


def _detect_legacy_mention(conn: sqlite3.Connection,
                           workflow_ids: list[str]) -> set[str]:
    return _ids_from_evidence(_legacy_mention_evidence(conn, workflow_ids))


def _detect_findings(conn: sqlite3.Connection,
                     task_ids: list[str]) -> set[str]:
    return _ids_from_evidence(_findings_evidence(conn, task_ids))


def _detect_rework_escalation(conn: sqlite3.Connection,
                              workflow_ids: list[str]) -> set[str]:
    return _ids_from_evidence(_rework_escalation_evidence(
        conn, workflow_ids))


# ---------------------------------------------------------------------------
# Signal catalogue: id, display reason, precedence, scope, reconcile flag and
# the one detector that implements it. Order matters: earlier entries win.
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SignalDef:
    id: str
    reason: str
    precedence: int
    scope: str            # "workflow" (S1-S6, S8) or "task" (S7 findings)
    reconcile: bool       # may a waiting workflow be exempt from reconcile?
    detect: Callable[[sqlite3.Connection, list[str]], set[str]]
    evidence: Callable[
        [sqlite3.Connection, list[str]], list[SignalEvidence]] | None = None


SIGNALS: tuple[SignalDef, ...] = (
    # S8 must precede S1/S3 or an acceptance packet would read as a generic
    # decision wait.
    SignalDef(SIGNAL_ACCEPTANCE, REASON_ACCEPTANCE, 0, "workflow", True,
              _detect_acceptance, _acceptance_evidence),
    SignalDef(SIGNAL_DECISION_PACKET, REASON_DECISION, 1, "workflow", True,
              _detect_decision_packet, _decision_packet_evidence),
    SignalDef(SIGNAL_GATE, REASON_GATE, 2, "workflow", True, _detect_gate,
              _gate_evidence),
    SignalDef(SIGNAL_SUSPENDED, REASON_MENTION, 3, "workflow", True,
              _detect_suspended, _suspended_evidence),
    SignalDef(SIGNAL_SLICE_DECISION, REASON_SLICE_DECISION, 4, "workflow",
              True, _detect_slice_decision, _slice_decision_evidence),
    SignalDef(SIGNAL_LEGACY_MENTION, REASON_MENTION, 5, "workflow", True,
              _detect_legacy_mention, _legacy_mention_evidence),
    # S7 is board/task-level: a completed board waits on a human even after
    # the workflow finished, and it never applies to a running workflow.
    SignalDef(SIGNAL_FINDINGS, REASON_FINDINGS, 6, "task", False,
              _detect_findings, _findings_evidence),
    # S9: a rework-exhausted failed step is a human decision gate, not an
    # execution failure that should keep the lobby badge red.
    SignalDef(SIGNAL_REWORK_ESCALATION, REASON_DECISION, 7, "workflow", True,
              _detect_rework_escalation, _rework_escalation_evidence),
)

ALL_SIGNALS = frozenset(s.id for s in SIGNALS)

#: Stable ``waiting_reason`` vocabulary = the signal catalogue ids.
WAIT_REASONS: frozenset[str] = ALL_SIGNALS

# Reconcile must not terminate a workflow that is waiting on a human (#288).
# Derived from the table so a new workflow-level signal cannot be forgotten.
RECONCILE_SIGNALS = frozenset(s.id for s in SIGNALS if s.reconcile)


def _selected_signals(signals) -> frozenset[str]:
    return ALL_SIGNALS if signals is None else frozenset(signals)


def _evaluate(conn: sqlite3.Connection, ids: list[str], *, scope: str,
              signals) -> dict[str, SignalDef]:
    """Fold the catalogue once: first matching signal (by precedence) wins.

    Each detector is called with the ids still unmatched and returns the
    subset it owns. Grouping at every step keeps the batch path at a constant
    number of queries and makes the scalar path a list of one.
    """
    selected = _selected_signals(signals)
    remaining = {str(i) for i in ids if i}
    matched: dict[str, SignalDef] = {}
    for sig in SIGNALS:
        if not remaining:
            break
        if sig.scope != scope or sig.id not in selected:
            continue
        hits = sig.detect(conn, sorted(remaining))
        for item_id in hits:
            if item_id in remaining:
                matched[item_id] = sig
                remaining.discard(item_id)
    return matched


def evaluate_workflow_signals(
        conn: sqlite3.Connection, workflow_ids: list[str], *,
        signals: frozenset[str] | set[str] | None = None,
) -> dict[str, SignalDef]:
    """``workflow_id -> SignalDef`` for the first waiting signal, if any."""
    return _evaluate(conn, workflow_ids, scope="workflow", signals=signals)


def evaluate_task_signals(
        conn: sqlite3.Connection, task_ids: list[str], *,
        signals: frozenset[str] | set[str] | None = None,
) -> dict[str, SignalDef]:
    """``task_id -> SignalDef`` for task-level signals (S7)."""
    return _evaluate(conn, task_ids, scope="task", signals=signals)


# ---------------------------------------------------------------------------
# Combined predicate
# ---------------------------------------------------------------------------

def workflow_awaiting_human(conn: sqlite3.Connection, workflow_id: str,
                            task_id: str | None = None, *,
                            signals: frozenset[str] | set[str] | None = None,
                            check_task: bool = True) -> HumanWait:
    """Is *this* workflow waiting on a human under the selected signals?

    ``check_task`` re-reads the task's active status; callers that already
    filtered the task (the batched read-model path) can skip that query.
    """
    if not workflow_id:
        return NOT_WAITING
    if check_task and task_id is not None:
        task = conn.execute(
            "SELECT status, archived_at FROM tasks WHERE id=?",
            (task_id,)).fetchone()
        if task is None or not _task_active(dict(task)):
            return NOT_WAITING

    matched = evaluate_workflow_signals(
        conn, [workflow_id], signals=signals).get(str(workflow_id))
    if matched is None:
        return NOT_WAITING
    return HumanWait(True, matched.reason, str(workflow_id), matched.id)


def task_awaiting_human(
        conn: sqlite3.Connection, task: dict | sqlite3.Row | None, *,
        signals: frozenset[str] | set[str] | None = None,
        require_in_progress: bool = True) -> HumanWait:
    """Is the task's latest workflow waiting on a human?

    By default workflow signals (S1-S6, S8/S9) only exist for ``in_progress``
    tasks whose latest workflow is still running. S7 (board/finding waiting)
    is final-review scoped: it applies to ``in_review`` tasks (and is already
    restricted to actionable board states by :mod:`services.board_facts`),
    even when the latest workflow has finished.
    """
    selected = _selected_signals(signals)
    task = _as_dict(task)
    if not _task_active(task):
        return NOT_WAITING
    status = str(task.get("status") or "") if task is not None else ""
    if require_in_progress and status not in (
            "todo", "in_progress", "in_review"):
        return NOT_WAITING

    task_id = str(task.get("id") or "") if task is not None else ""
    latest = latest_workflow(conn, task_id) if task_id else None
    latest_id = str(latest["id"]) if latest is not None else None

    # Workflow-scoped waits remain in_progress-only in the default read model;
    # an in_review task is already at the task-level human review gate.
    workflow_scope = (not require_in_progress) or status == "in_progress"
    if (workflow_scope and latest is not None
            and str(latest["status"]) == "running"):
        matched = evaluate_workflow_signals(
            conn, [latest_id], signals=selected).get(latest_id)
        if matched is not None:
            return HumanWait(True, matched.reason, latest_id, matched.id)

    if SIGNAL_FINDINGS in selected and task_id:
        matched = evaluate_task_signals(
            conn, [task_id], signals=selected).get(task_id)
        if matched is not None:
            return HumanWait(True, matched.reason, latest_id, matched.id)
    if task_id and status in ("todo", "in_progress", "in_review"):
        extra = _extra_task_waits(
            conn, [task_id], {task_id: status}).get(task_id)
        if extra is not None:
            return HumanWait(
                True, extra.reason or REASON_MENTION,
                extra.workflow_id or latest_id, extra.signal)
    return NOT_WAITING


def task_awaiting_human_batch(
        conn: sqlite3.Connection, tasks: list[dict], *,
        signals: frozenset[str] | set[str] | None = None,
        require_in_progress: bool = True) -> dict[str, HumanWait]:
    """Batched form of :func:`task_awaiting_human` for list read models.

    It folds the same catalogue as the scalar path: one grouped query per
    signal, each detector called only for ids no earlier signal matched. The
    legacy mention heuristic (S6) therefore remains fallback-only: the grouped
    run lookup skips workflows with no active run, and the bounded per-run
    semantic check runs only for workflows with no cheaper signal.
    """
    selected = _selected_signals(signals)
    out: dict[str, HumanWait] = {
        str(t.get("id")): NOT_WAITING for t in tasks if t.get("id")}
    eligible = [
        t for t in tasks
        if t.get("id") and _task_active(t)
        and (not require_in_progress
             or str(t.get("status") or "") in (
                 "todo", "in_progress", "in_review"))
    ]
    if not eligible:
        return out
    status_by_id = {str(t["id"]): str(t.get("status") or "")
                    for t in eligible}
    ids = [str(t["id"]) for t in eligible]
    placeholders = _placeholders(ids)

    latest: dict[str, dict] = {}
    for row in conn.execute(
            f"""SELECT id, task_id, status FROM (
                    SELECT id, task_id, status,
                           ROW_NUMBER() OVER (
                               PARTITION BY task_id
                               ORDER BY created_at DESC, rowid DESC) AS rn
                    FROM workflows WHERE task_id IN ({placeholders})
                ) WHERE rn=1""", ids).fetchall():
        latest[str(row["task_id"])] = dict(row)
    # Workflow-scoped signals keep the in_progress-only default scope.
    workflow_ids = [
        str(wf["id"]) for tid, wf in latest.items()
        if str(wf["status"]) == "running"
        and (not require_in_progress or status_by_id.get(tid) == "in_progress")
    ]

    workflow_matches = evaluate_workflow_signals(
        conn, workflow_ids, signals=selected)
    task_matches = evaluate_task_signals(conn, ids, signals=selected)
    extra_matches = _extra_task_waits(conn, ids, status_by_id)

    for tid in ids:
        wf = latest.get(tid)
        wid = str(wf["id"]) if wf is not None else None
        matched = None
        if (wid is not None
                and (not require_in_progress
                     or status_by_id.get(tid) == "in_progress")):
            matched = workflow_matches.get(wid)
        if matched is None:
            matched = task_matches.get(tid)
        if matched is not None:
            out[tid] = HumanWait(True, matched.reason, wid, matched.id)
            continue
        extra = extra_matches.get(tid)
        if extra is not None:
            out[tid] = HumanWait(
                True, extra.reason or REASON_MENTION,
                extra.workflow_id or wid, extra.signal)
    return out


def attach_awaiting_human(
        conn: sqlite3.Connection, tasks: list[dict], *,
        signals: frozenset[str] | set[str] | None = None,
        require_in_progress: bool = True) -> list[dict]:
    """Attach the additive ``awaiting_human`` fields to a task list in place."""
    waits = task_awaiting_human_batch(
        conn, tasks, signals=signals, require_in_progress=require_in_progress)
    for task in tasks:
        wait = waits.get(str(task.get("id"))) or NOT_WAITING
        task.update(wait.as_fields())
    return tasks


# ---------------------------------------------------------------------------
# WaitFacts: per-step / per-run read model (#424 / #433)
# ---------------------------------------------------------------------------

_PRECEDENCE = {sig.id: sig.precedence for sig in SIGNALS}


@dataclass(frozen=True)
class _WaitEvidence:
    signal: str
    step_id: str | None
    since: str | None


def _workflow_row(conn: sqlite3.Connection, workflow_id: str) -> dict | None:
    row = conn.execute(
        "SELECT id, task_id, status FROM workflows WHERE id=?",
        (str(workflow_id),)).fetchone()
    return dict(row) if row is not None else None


def _task_active_by_id(conn: sqlite3.Connection, task_id: str | None) -> bool:
    if not task_id:
        return False
    row = conn.execute(
        "SELECT status, archived_at FROM tasks WHERE id=?",
        (str(task_id),)).fetchone()
    return row is not None and _task_active(dict(row))


def _known_step_ids(conn: sqlite3.Connection, workflow_id: str) -> set[str]:
    """All executable slice/step ids known for a workflow (no loop headers)."""
    ids: set[str] = set()
    for row in conn.execute(
            "SELECT step_id, slice_kind FROM workflow_steps WHERE workflow_id=?",
            (workflow_id,)).fetchall():
        if str(row["slice_kind"] or "") != "loop_header":
            ids.add(str(row["step_id"]))
    try:
        for row in conn.execute(
                "SELECT slice_id FROM workflow_slices WHERE workflow_id=?",
                (workflow_id,)).fetchall():
            ids.add(str(row["slice_id"]))
    except sqlite3.OperationalError:  # pragma: no cover - pre-v1.8x schema
        pass
    for row in conn.execute(
            "SELECT DISTINCT step_id FROM runs WHERE workflow_id=? "
            "AND step_id IS NOT NULL AND step_id<>''",
            (workflow_id,)).fetchall():
        ids.add(str(row["step_id"]))
    for row in conn.execute(
            "SELECT DISTINCT slice_id FROM decision_requests WHERE workflow_id=?",
            (workflow_id,)).fetchall():
        if row["slice_id"]:
            ids.add(str(row["slice_id"]))
    for row in conn.execute(
            "SELECT DISTINCT step_id FROM gate_packets WHERE workflow_id=?",
            (workflow_id,)).fetchall():
        if row["step_id"]:
            ids.add(str(row["step_id"]))
    return ids


def _collect_wait_evidence(conn: sqlite3.Connection, workflow_id: str,
                           task_id: str | None
                           ) -> tuple[list[_WaitEvidence], set[str]]:
    """Gather per-step wait evidence from the canonical signal catalogue.

    Each entry in :data:`SIGNALS` owns both its detector and its evidence probe,
    so this collection cannot introduce a second predicate.  Workflow-scoped
    probes take the workflow id; the task-scoped findings probe takes the task
    id.
    """
    evidence: list[_WaitEvidence] = []
    step_ids: set[str] = set()
    accepted_packets: set[tuple[str, str | None]] = set()
    for sig in SIGNALS:
        if sig.evidence is None:
            continue
        if sig.scope == "workflow":
            ids = [str(workflow_id)]
        else:
            ids = [str(task_id)] if task_id else []
        if not ids:
            continue
        hits = sig.evidence(conn, ids)
        if sig.id == SIGNAL_ACCEPTANCE:
            accepted_packets.update(
                (hit.item_id, hit.step_id) for hit in hits)
        elif sig.id == SIGNAL_DECISION_PACKET and accepted_packets:
            # An acceptance packet is reported as S8, not also as S1/S3.
            hits = [
                hit for hit in hits
                if (hit.item_id, hit.step_id) not in accepted_packets
            ]
        for hit in hits:
            if hit.item_id != ids[0]:
                continue
            if hit.step_id:
                step_ids.add(hit.step_id)
            evidence.append(_WaitEvidence(sig.id, hit.step_id, hit.since))
    return evidence, step_ids

def _fact_from_evidence(items: list[_WaitEvidence]) -> WaitFact:
    if not items:
        return NOT_WAITING_FACT
    winner = min(
        items, key=lambda item: _PRECEDENCE.get(item.signal, 1_000_000))
    anchors = [
        item.since for item in items
        if item.signal == winner.signal and item.since]
    return WaitFact(
        waiting_for_human=True,
        waiting_reason=winner.signal,
        waiting_since=min(anchors) if anchors else None,
    )


def _signal_since(evidence: list[_WaitEvidence], signal: str) -> str | None:
    anchors = [
        item.since for item in evidence
        if item.signal == signal and item.since]
    return min(anchors) if anchors else None


def step_wait_facts(conn: sqlite3.Connection,
                    workflow_id: str) -> dict[str, WaitFact]:
    """``step_id/slice_id -> WaitFact`` for every known step of a workflow.

    Steps without waiting evidence map to ``NOT_WAITING_FACT`` (so callers can
    index directly).  Inactive tasks/archived tasks report no waits.
    """
    wf = _workflow_row(conn, workflow_id)
    if wf is None:
        return {}
    task_id = str(wf["task_id"]) if wf.get("task_id") else None
    known = _known_step_ids(conn, str(workflow_id))
    if not _task_active_by_id(conn, task_id):
        return {sid: NOT_WAITING_FACT for sid in known}
    evidence, evidence_steps = _collect_wait_evidence(
        conn, str(workflow_id), task_id)
    known = known | evidence_steps
    grouped: dict[str, list[_WaitEvidence]] = {}
    for item in evidence:
        if item.step_id:
            grouped.setdefault(item.step_id, []).append(item)
    out = {sid: NOT_WAITING_FACT for sid in known}
    for sid, items in grouped.items():
        out[sid] = _fact_from_evidence(items)
    return out


def workflow_wait_fact(conn: sqlite3.Connection, workflow_id: str, *,
                       task_id: str | None = None) -> WaitFact:
    """Workflow-level WaitFact (workflow signals first, then BoardFacts S7)."""
    wf = _workflow_row(conn, workflow_id)
    if wf is None:
        return NOT_WAITING_FACT
    tid = str(task_id or wf.get("task_id") or "")
    if not _task_active_by_id(conn, tid):
        return NOT_WAITING_FACT

    matched = evaluate_workflow_signals(
        conn, [str(workflow_id)]).get(str(workflow_id))
    evidence, _ = _collect_wait_evidence(conn, str(workflow_id), tid)
    if matched is not None:
        return WaitFact(
            waiting_for_human=True,
            waiting_reason=matched.id,
            waiting_since=_signal_since(evidence, matched.id),
        )

    findings = [
        item for item in evidence if item.signal == SIGNAL_FINDINGS]
    if findings:
        return WaitFact(
            waiting_for_human=True,
            waiting_reason=SIGNAL_FINDINGS,
            waiting_since=_signal_since(findings, SIGNAL_FINDINGS),
        )
    return NOT_WAITING_FACT


def run_wait_fact(conn: sqlite3.Connection,
                  run: dict | sqlite3.Row | None) -> WaitFact:
    """Per-run wait fact shared by mention wake/scheduling callers.

    Pending slice decisions take priority; otherwise the legacy mention anchor
    decides.  Never derives from ``run.started_at``.
    """
    run = _as_dict(run)
    if not run:
        return NOT_WAITING_FACT
    try:
        from . import slice_decisions
        pending = slice_decisions.pending_for_run(conn, run)
    except Exception:  # noqa: BLE001 —— 分类失败按普通挂起处理
        pending = None
    if pending is not None:
        return WaitFact(
            waiting_for_human=True,
            waiting_reason=SIGNAL_SLICE_DECISION,
            waiting_since=pending.get("created_at"),
        )
    task_id = run.get("task_id")
    role = run.get("role_slug")
    if not task_id or not role:
        return NOT_WAITING_FACT
    try:
        from . import tasks as tasks_service
        mention = tasks_service.pending_human_mention(
            conn, str(task_id), str(role), run.get("cycle_key"),
            step_id=run.get("step_id"))
    except Exception:  # noqa: BLE001 —— 分类失败按普通挂起处理
        return NOT_WAITING_FACT
    if mention is None:
        return NOT_WAITING_FACT
    return WaitFact(
        waiting_for_human=True,
        waiting_reason=SIGNAL_LEGACY_MENTION,
        waiting_since=mention.get("created_at"),
    )


def attach_wait_facts(conn: sqlite3.Connection, workflow_id: str,
                      items: list[dict]) -> list[dict]:
    """Attach the three additive WaitFact fields to steps/slices in place."""
    facts = step_wait_facts(conn, workflow_id)
    for item in items:
        key = item.get("step_id") or item.get("slice_id")
        fact = facts.get(str(key)) if key is not None else None
        item.update((fact or NOT_WAITING_FACT).as_fields())
    return items


# ===========================================================================
# Wait Catalog entries: one derivation for WaitFacts + swept HumanTodos (#477)
# ===========================================================================

@dataclass(frozen=True)
class WaitEntry:
    """One derived wait object: its WaitFact identity and HumanTodo draft.

    ``signal`` is the stable ``waiting_reason`` (``None`` for non-wait
    notices); ``reason`` is the task read-model display reason.  A swept
    source's ``as_todo_draft`` produces the exact ``TodoDraft`` materialized
    by ``human_todos.sync`` and projected by the inbox.
    """

    source: str
    signal: str | None
    reason: str | None
    object_type: str
    object_id: str
    action: str
    kind: str
    blocking: bool = True
    title: str = ""
    task_id: str | None = None
    workflow_id: str | None = None
    step_id: str | None = None
    since: str | None = None
    context: dict = field(default_factory=dict)
    evidence_refs: tuple[dict, ...] = ()
    due_at: str | None = None
    expected_action: str = ""
    sweep: bool = True
    derived_awaiting: bool = True
    precedence: int = 50

    @property
    def is_wait(self) -> bool:
        return bool(self.signal)

    def as_todo_draft(self):
        from .human_todo_sources import TodoDraft, TodoShape

        return TodoDraft(
            shape=TodoShape(self.kind, self.object_type, self.action,
                            self.blocking),
            object_id=str(self.object_id),
            title=self.title,
            task_id=self.task_id,
            context=dict(self.context or {}),
            evidence_refs=tuple(self.evidence_refs),
            due_at=self.due_at,
            expected_action=self.expected_action,
        )

    @property
    def waiting_for_human(self) -> bool:
        return bool(self.signal)

    @property
    def waiting_reason(self) -> str | None:
        return self.signal

    @property
    def waiting_since(self) -> str | None:
        return self.since

    def as_fact(self) -> WaitFact:
        return WaitFact(
            waiting_for_human=bool(self.signal),
            waiting_reason=self.signal,
            waiting_since=self.since,
        )

    def as_fields(self) -> dict:
        return self.as_fact().as_fields()


@dataclass(frozen=True)
class WaitSourceDef:
    """One authoritative wait source in the Wait Catalog."""

    id: str
    description: str
    sweep: bool = True


def _entry(**kwargs) -> WaitEntry:
    return WaitEntry(**kwargs)


def _waiting_seconds(stamp) -> int:
    from ..util import seconds_since

    if not stamp:
        return 0
    elapsed = seconds_since(stamp)
    return max(0, int(elapsed)) if elapsed is not None else 0


def _clarification_anchors(conn: sqlite3.Connection,
                           task_ids: list[str]) -> dict[str, str]:
    """Earliest clarification activity per task (stable anchor)."""
    ids = sorted({str(t) for t in task_ids if str(t)})
    if not ids:
        return {}
    anchors: dict[str, str] = {}
    marks = _placeholders(ids)
    for table in ("clarification_rounds", "clarification_questions",
                  "clarification_question_records", "task_brief_versions"):
        try:
            rows = conn.execute(
                f"SELECT task_id, MIN(created_at) AS since FROM {table} "
                f"WHERE task_id IN ({marks}) AND created_at IS NOT NULL "
                "GROUP BY task_id", ids).fetchall()
        except sqlite3.OperationalError:
            continue
        for row in rows:
            tid = str(row["task_id"])
            since = row["since"]
            if since and (tid not in anchors or since < anchors[tid]):
                anchors[tid] = since
    return anchors


def _clarification_entries(conn: sqlite3.Connection, *,
                           task_ids=None, workflow_ids=None) -> list[WaitEntry]:
    del workflow_ids
    sql = (
        "SELECT id, title, created_at, updated_at FROM tasks "
        "WHERE clarification_status IN ('in_progress','stale') "
        "AND status NOT IN ('done','closed') AND archived_at IS NULL")
    params: list = []
    if task_ids is not None:
        ids = [str(t) for t in task_ids if str(t)]
        if not ids:
            return []
        sql += f" AND id IN ({_placeholders(ids)})"
        params.extend(ids)
    sql += " ORDER BY updated_at"
    rows = conn.execute(sql, params).fetchall()
    anchors = _clarification_anchors(conn, [str(r["id"]) for r in rows])
    out: list[WaitEntry] = []
    for row in rows:
        tid = str(row["id"])
        out.append(_entry(
            source="clarification",
            signal=SIGNAL_CLARIFICATION,
            reason=REASON_CLARIFICATION,
            object_type="clarification", object_id=tid,
            action="confirm_brief", kind="l1_gate",
            title=f"简报确认：{row['title']}", task_id=tid,
            since=anchors.get(tid) or row["created_at"],
            expected_action="确认或跳过简报", context={},
            sweep=True, derived_awaiting=True, precedence=8,
        ))
    return out


def _board_draft_entries(conn: sqlite3.Connection, *,
                         task_ids=None, workflow_ids=None) -> list[WaitEntry]:
    del workflow_ids
    from . import human_todos

    sql = (
        "SELECT d.id, d.goal, d.source_task, d.kind, d.created_at "
        "FROM board_drafts d "
        "LEFT JOIN tasks t ON t.id=d.source_task "
        "WHERE d.status='pending' AND (d.source_task IS NULL OR "
        "(t.id IS NOT NULL AND t.status NOT IN ('done','closed') "
        "AND t.archived_at IS NULL))")
    params: list = []
    if task_ids is not None:
        ids = [str(t) for t in task_ids if str(t)]
        if not ids:
            return []
        sql += f" AND d.source_task IN ({_placeholders(ids)})"
        params.extend(ids)
    sql += " ORDER BY d.created_at, d.rowid"
    draft_rows = conn.execute(sql, params).fetchall()
    newest_drafts: dict[tuple[str, str], sqlite3.Row] = {}
    for row in draft_rows:
        group = (str(row["source_task"] or ""), str(row["kind"] or "tasks"))
        newest_drafts[group] = row
    out: list[WaitEntry] = []
    for row in newest_drafts.values():
        fields = human_todos.draft_todo_fields(conn, str(row["id"]))
        if fields is None:
            continue
        out.append(_entry(
            source="board_draft",
            signal=SIGNAL_PLAN_DRAFT,
            reason=REASON_PLAN_DRAFT,
            object_type="board_draft", object_id=row["id"],
            action="approve", kind="l1_gate", title=fields["title"],
            task_id=fields["task_id"],
            since=row["created_at"],
            expected_action="批准或驳回该草案",
            context=fields["context"],
            sweep=True, derived_awaiting=True, precedence=9,
        ))
    return out


def _decision_packet_entries(conn: sqlite3.Connection, *, accepts: bool,
                             task_ids=None, workflow_ids=None) -> list[WaitEntry]:
    out: list[WaitEntry] = []
    tasks = ({str(t) for t in task_ids if str(t)}
             if task_ids is not None else None)
    flows = ({str(w) for w in workflow_ids if str(w)}
             if workflow_ids is not None else None)
    for packet in pending_decision_packets(conn):
        if bool(packet.get("accepts_task")) != accepts:
            continue
        if tasks is not None and str(packet.get("task_id") or "") not in tasks:
            continue
        if flows is not None and str(packet.get("workflow_id") or "") not in flows:
            continue
        action = "approve_acceptance" if accepts else "review"
        recommendation = packet.get("recommendation") or {}
        if accepts:
            title = (f"最终验收（通过即结项）："
                     f"{packet.get('title') or packet['step_id']}")
            detail = (
                "通过即结项：批准后任务直接完成，不再进行任务级最终评审。 "
                + (packet.get("question")
                   or f"{packet.get('role_slug')} 的最终验收等待人工确认"))
        else:
            title = f"待决策：{packet.get('title') or packet['step_id']}"
            detail = (packet.get("question")
                      or f"{packet.get('role_slug')} 的决策等待人工确认")
        if recommendation.get("decision"):
            detail += f" · AI 建议：{recommendation['decision']}"
            if recommendation.get("feedback"):
                detail += f"（{str(recommendation['feedback'])[:60]}）"
        context = {"workflow_id": packet.get("workflow_id"),
                   "step_id": packet.get("step_id"),
                   "packet_id": packet.get("id"),
                   "role_slug": packet.get("role_slug"),
                   "question": packet.get("question") or "",
                   "accepts_task": accepts,
                   "authority": packet.get("authority") or "human",
                   "deadline_at": packet.get("deadline_at"),
                   "recommendation": recommendation,
                   "evidence_count": len(packet.get("evidence") or []),
                   "waiting_seconds": _waiting_seconds(packet.get("created_at")),
                   "detail": detail}
        out.append(_entry(
            source="acceptance" if accepts else "decision",
            signal=SIGNAL_ACCEPTANCE if accepts else SIGNAL_DECISION_PACKET,
            reason=REASON_ACCEPTANCE if accepts else REASON_DECISION,
            object_type="workflow_step",
            object_id=f"{packet['workflow_id']}:{packet['step_id']}",
            action=action, kind="l1_gate", title=title,
            task_id=packet.get("task_id"),
            workflow_id=packet.get("workflow_id"),
            step_id=packet.get("step_id"),
            since=packet.get("created_at"),
            context=context,
            expected_action="通过或驳回该决策",
            sweep=True, derived_awaiting=True,
            precedence=0 if accepts else 1,
        ))
    return out


def _gate_entries(conn: sqlite3.Connection, *, task_ids=None,
                  workflow_ids=None) -> list[WaitEntry]:
    from . import reviews as review_service

    tasks = ({str(t) for t in task_ids if str(t)}
             if task_ids is not None else None)
    flows = ({str(w) for w in workflow_ids if str(w)}
             if workflow_ids is not None else None)
    out: list[WaitEntry] = []
    for step in submitted_gate_steps(conn):
        if tasks is not None and str(step.get("task_id") or "") not in tasks:
            continue
        if flows is not None and str(step.get("workflow_id") or "") not in flows:
            continue
        kind = str(step.get("kind") or "task")
        sweep = kind in ("task", "plan_slices")
        packet = (review_service.latest_packet(
            conn, step["workflow_id"], step["step_id"]) if sweep else None)
        if sweep:
            question = (packet or {}).get("question") or ""
            summary = step.get("summary") or ""
            detail = question or (
                f"{step.get('role_slug')} 已提交 · {step.get('task_title') or ''}"
                + (f" · {summary[:40]}" if summary else ""))
            title = f"步骤审核：{step['title']}"
            context = {"workflow_id": step.get("workflow_id"),
                       "step_id": step.get("step_id"),
                       "role_slug": step.get("role_slug"),
                       "summary": summary,
                       "packet_id": (packet or {}).get("id"),
                       "authority": (packet or {}).get("authority") or "human",
                       "question": question,
                       "evidence_count": len((packet or {}).get("evidence") or []),
                       "waiting_seconds": _waiting_seconds(
                           (packet or {}).get("created_at")),
                       "detail": detail}
            expected = "审核该步骤"
        else:
            title = f"步骤审核：{step['title']}"
            context = {"workflow_id": step.get("workflow_id"),
                       "step_id": step.get("step_id"),
                       "role_slug": step.get("role_slug"),
                       "detail": step.get("summary") or ""}
            expected = "审核该步骤"
        out.append(_entry(
            source="gate", signal=SIGNAL_GATE, reason=REASON_GATE,
            object_type="workflow_step",
            object_id=f"{step['workflow_id']}:{step['step_id']}",
            action="review", kind="l1_gate", title=title,
            task_id=step.get("task_id"),
            workflow_id=step.get("workflow_id"),
            step_id=step.get("step_id"),
            since=step.get("submitted_at") or step.get("updated_at"),
            context=context, expected_action=expected,
            sweep=sweep, derived_awaiting=True, precedence=2,
        ))
    return out


def _slice_decision_entries(conn: sqlite3.Connection, *, task_ids=None,
                            workflow_ids=None) -> list[WaitEntry]:
    from . import slice_decisions

    tasks = ({str(t) for t in task_ids if str(t)}
             if task_ids is not None else None)
    flows = ({str(w) for w in workflow_ids if str(w)}
             if workflow_ids is not None else None)
    out: list[WaitEntry] = []
    for decision in slice_decisions.list_pending(conn):
        if tasks is not None and str(decision.get("task_id") or "") not in tasks:
            continue
        if flows is not None and str(decision.get("workflow_id") or "") not in flows:
            continue
        questions = decision.get("questions") or []
        first = questions[0].get("text") if questions else ""
        detail = first or (f"{decision.get('role_slug') or '角色'} 已在该块发起"
                           "人工决策，等待你答复")
        context = {"decision_id": decision["id"],
                   "workflow_id": decision.get("workflow_id"),
                   "slice_id": decision.get("slice_id"),
                   "cycle_key": decision.get("cycle_key"),
                   "loop_item_id": decision.get("loop_item_id"),
                   "group": (decision.get("loop_item_id")
                             or decision.get("cycle_key")
                             or decision["slice_id"]),
                   "role_slug": decision.get("role_slug"),
                   "question_count": len(questions),
                   "state": decision.get("state"),
                   "detail": detail}
        out.append(_entry(
            source="slice_decision", signal=SIGNAL_SLICE_DECISION,
            reason=REASON_SLICE_DECISION,
            object_type="decision_request", object_id=decision["id"],
            action="answer", kind="l1_gate",
            title=f"待决策：{decision.get('slice_title') or decision['slice_id']}",
            task_id=decision.get("task_id"),
            workflow_id=decision.get("workflow_id"),
            step_id=decision.get("slice_id"),
            since=decision.get("created_at"),
            context=context,
            expected_action="答复该 slice 决策",
            sweep=True, derived_awaiting=True, precedence=4,
        ))
    return out


def _finding_summary_text(fact) -> str:
    summary = str(fact.summary or "").strip()
    if summary:
        return summary
    if not fact.total_active:
        return ""
    return (
        f"共 {fact.total_active} 条 finding · "
        f"{fact.pending_findings} 条待处理，"
        f"{fact.confirmed} 条已确认，"
        f"{fact.false_positive} 条误报")


def _finding_board_entries(conn: sqlite3.Connection, *, task_ids=None,
                           workflow_ids=None) -> list[WaitEntry]:
    del workflow_ids
    from . import board_facts

    ids = None
    if task_ids is not None:
        ids = [str(t) for t in task_ids if str(t)]
        if not ids:
            return []
    boards = board_facts.waiting_boards(conn, task_ids=ids)
    return [
        _finding_board_entry(board) for board in boards
    ]


def _finding_board_entry(board) -> WaitEntry:
    task_id = board.task_id
    reviewers = list(board.reviewers)
    pending = board.pending_findings
    summary_text = _finding_summary_text(board)
    detail = f"共 {board.total_active} 条 finding · {pending} 条待确认"
    if reviewers:
        detail += f" · reviewer: {', '.join(reviewers)}"
    elif board.issue_board_enabled and not board.auto_passed:
        detail += " · 无 reviewer，人工确认并结单"
    if summary_text:
        detail += f" · 汇总：{summary_text[:160]}"
    context = {
        "pending": pending,
        "pending_gating": board.gating_pending,
        "gating_pending": board.gating_pending,
        "confirmed": board.confirmed,
        "false_positive": board.false_positive,
        "total": board.total_active,
        # Legacy inbox field names survive the adapter.
        "finding_pending": pending,
        "finding_confirmed": board.confirmed,
        "finding_false_positive": board.false_positive,
        "finding_total": board.total_active,
        "finding_summary": summary_text,
        "final_summary": str(board.summary or ""),
        "reviewers": reviewers,
        "has_reviewers": board.has_reviewers,
        "human_can_complete": board.human_can_complete,
        "empty": board.empty,
        "auto_passed": board.auto_passed,
        "legacy": (not board.has_board
                   and not board.issue_board_enabled),
        "detail": detail,
    }
    return _entry(
        source="finding_board", signal=SIGNAL_FINDINGS,
        reason=REASON_FINDINGS,
        object_type="finding_board", object_id=task_id,
        action="confirm_board", kind="l1_gate",
        title=f"问题板待确认 — {board.title}",
        task_id=task_id,
        since=board.completed_at,
        context=context, expected_action="确认问题板",
        sweep=True, derived_awaiting=True, precedence=6,
    )


def _review_candidate_rows(conn: sqlite3.Connection,
                           task_ids=None) -> list[sqlite3.Row]:
    sql = (
        "SELECT t.id, t.title, t.type, t.parent_id, t.parent_step_id, "
        "       t.parent_workflow_id, t.artifact_step_id, t.blocking_step_id, "
        "       t.assignee, t.created_by, t.status, t.updated_at, "
        "       ws.title AS step_title "
        "FROM tasks t "
        "LEFT JOIN workflow_steps ws ON ws.workflow_id=t.parent_workflow_id "
        "     AND ws.step_id=t.parent_step_id "
        "WHERE t.status='in_review'")
    params: list = []
    if task_ids is not None:
        ids = [str(t) for t in task_ids if str(t)]
        if not ids:
            return []
        sql += f" AND t.id IN ({_placeholders(ids)})"
        params.extend(ids)
    sql += " ORDER BY t.updated_at"
    return conn.execute(sql, params).fetchall()


def _board_wait_task_ids(conn: sqlite3.Connection) -> set[str]:
    from . import board_facts

    return {fact.task_id for fact in board_facts.waiting_boards(conn)}


def _delegation_entries(conn: sqlite3.Connection, *, task_ids=None,
                        workflow_ids=None) -> list[WaitEntry]:
    del workflow_ids
    from . import child_handoff

    board_task_ids = _board_wait_task_ids(conn)
    out: list[WaitEntry] = []
    for row in _review_candidate_rows(conn, task_ids=task_ids):
        if str(row["id"]) in board_task_ids:
            continue
        if str(row["type"] or "") != "delegation":
            continue
        handoff = child_handoff.route(conn, dict(row))
        if not handoff.is_human:
            continue
        assignee = str(row["assignee"] or "负责人")
        step = row["step_title"] or row["parent_step_id"] or "-"
        context = {
            "parent_id": row["parent_id"],
            "parent_step_id": row["parent_step_id"],
            "step_title": row["step_title"],
            "artifact_step_id": row["artifact_step_id"],
            "blocking_step_id": row["blocking_step_id"],
            "assignee": row["assignee"],
            "role_slug": row["assignee"],
            "handoff_audience": handoff.audience,
            "handoff_reason": handoff.reason,
            "detail": f"父步骤 {step} · {assignee} 已提交 · 等你通过或打回",
        }
        out.append(_entry(
            source="delegation", signal=SIGNAL_DELEGATION,
            reason=REASON_REVIEW,
            object_type="task", object_id=row["id"], action="review",
            kind="l1_gate", title=f"委派待验收：{row['title']}",
            task_id=row["id"],
            workflow_id=row["parent_workflow_id"],
            step_id=row["parent_step_id"],
            since=row["updated_at"],
            context=context, expected_action="通过或打回委派",
            sweep=True, derived_awaiting=False, precedence=11,
        ))
    return out


def _task_review_entries(conn: sqlite3.Connection, *, task_ids=None,
                         workflow_ids=None) -> list[WaitEntry]:
    del workflow_ids
    from . import board_facts

    rows = _review_candidate_rows(conn, task_ids=task_ids)
    task_id_list = [str(row["id"]) for row in rows]
    facts = {
        fact.task_id: fact
        for fact in board_facts.derive_facts(conn, task_ids=task_id_list)
    } if task_id_list else {}
    out: list[WaitEntry] = []
    for row in rows:
        if str(row["type"] or "") == "delegation":
            continue
        fact = facts.get(str(row["id"]))
        if fact is not None and (
                fact.final_review_blocked or fact.final_summary_card):
            continue
        out.append(_entry(
            source="task_review", signal=SIGNAL_TASK_REVIEW,
            reason=REASON_REVIEW,
            object_type="task", object_id=row["id"], action="review",
            kind="l1_gate", title=f"最终评审：{row['title']}",
            task_id=row["id"],
            workflow_id=row["parent_workflow_id"],
            step_id=row["parent_step_id"],
            since=row["updated_at"],
            expected_action="通过或驳回任务",
            sweep=True, derived_awaiting=False, precedence=10,
        ))
    return out


def _acknowledged_item_ids(conn: sqlite3.Connection) -> set[str]:
    try:
        return {str(row["item_id"]) for row in conn.execute(
            "SELECT item_id FROM inbox_acknowledgements")}
    except sqlite3.OperationalError:
        return set()


def _mention_entries(conn: sqlite3.Connection, *, task_ids=None,
                     workflow_ids=None,
                     replies_only: bool = False) -> list[WaitEntry]:
    """Live reply-required human mentions (wait) and notices (non-wait).

    The inbox's latest-per-(task, sender) selection and lifecycle suppression
    live here once; both the HumanTodo drafts and the WaitFacts consume it.
    """
    from ..util import jloads
    from . import human_todo_sources
    from . import mention_intent, mention_lifecycle, slice_criteria

    tasks = ({str(t) for t in task_ids if str(t)}
             if task_ids is not None else None)
    flows = ({str(w) for w in workflow_ids if str(w)}
             if workflow_ids is not None else None)

    def display(row, payload) -> tuple[str, str, str]:
        sender = str(row["role_slug"] or "human")
        who = human_todo_sources.SYSTEM_SENDERS.get(sender, sender)
        raw = str(payload.get("message") or "")
        shown = slice_criteria.strip_block(raw) or "（已记录本 slice 准则）"
        return sender, f"{who}：{shown}", shown

    sql = (
        "SELECT a.id AS aid, a.task_id, a.role_slug, a.payload_json, "
        "       a.created_at, a.workflow_id, a.step_id, a.cycle_key, "
        "       t.title, t.status AS task_status, "
        "       t.clarification_status, d.state AS delivery_state "
        "FROM activities a JOIN tasks t ON t.id=a.task_id "
        "LEFT JOIN mention_deliveries d "
        "       ON d.activity_id=a.id AND d.role_slug='human' "
        "WHERE a.kind='mention' "
        "  AND (d.id IS NOT NULL "
        "       OR json_extract(a.payload_json, '$.target')='human')")
    params: list = []
    if tasks is not None:
        if not tasks:
            return []
        sql += f" AND a.task_id IN ({_placeholders(sorted(tasks))})"
        params.extend(sorted(tasks))
    if flows is not None:
        if not flows:
            return []
        sql += f" AND a.workflow_id IN ({_placeholders(sorted(flows))})"
        params.extend(sorted(flows))
    sql += " ORDER BY a.id"
    rows = conn.execute(sql, params).fetchall()

    latest_reply: dict[tuple[str, str], sqlite3.Row] = {}
    latest_notice: dict[tuple[str, str], sqlite3.Row] = {}
    for row in rows:
        payload = jloads(row["payload_json"], {})
        if payload.get("decision_id"):
            continue
        message = str(payload.get("message") or "")
        key = (str(row["task_id"]), str(row["role_slug"] or ""))
        resolved = mention_intent.resolve(
            payload, message, clarification_status=row["clarification_status"])
        if resolved.reply_required:
            latest_reply[key] = row
        else:
            latest_notice[key] = row

    acked = _acknowledged_item_ids(conn)
    out: list[WaitEntry] = []
    for row in latest_reply.values():
        if row["task_status"] in ("done", "closed"):
            continue
        lifecycle = mention_lifecycle.resolve_mention_lifecycle(
            conn, int(row["aid"]), task_scoped=True)
        if lifecycle.responded or lifecycle.state in (
                mention_lifecycle.MentionState.SUPPRESSED,
                mention_lifecycle.MentionState.SUPERSEDED):
            continue
        payload = jloads(row["payload_json"], {})
        sender, title, shown = display(row, payload)
        out.append(_entry(
            source="mention_reply", signal=SIGNAL_LEGACY_MENTION,
            reason=REASON_MENTION,
            object_type="mention", object_id=str(row["aid"]),
            action="reply", kind="l2_request", title=title,
            task_id=row["task_id"],
            workflow_id=row["workflow_id"],
            step_id=row["step_id"],
            since=row["created_at"],
            context={"activity_id": str(row["aid"]),
                     "sender": sender,
                     "message": shown,
                     "event": payload.get("event")},
            expected_action="回复该角色",
            sweep=True, derived_awaiting=True, precedence=10,
        ))
    if replies_only:
        return out
    for row in latest_notice.values():
        if row["task_status"] == "in_review" or row["task_status"] in ("done", "closed"):
            continue
        item_id = f"notification:{row['task_id']}:{row['aid']}"
        if item_id in acked:
            continue
        lifecycle = mention_lifecycle.resolve_mention_lifecycle(
            conn, int(row["aid"]), task_scoped=True)
        if lifecycle.responded or lifecycle.reason in (
                mention_lifecycle.WITHDRAWN, mention_lifecycle.TERMINAL,
                mention_lifecycle.ARCHIVED, mention_lifecycle.BRIEF_CONFIRMED):
            continue
        payload = jloads(row["payload_json"], {})
        sender, title, shown = display(row, payload)
        out.append(_entry(
            source="notice", signal=None, reason=None,
            object_type="mention", object_id=str(row["aid"]),
            action="acknowledge_notice", kind="l4_notice",
            blocking=False, title=title,
            task_id=row["task_id"],
            workflow_id=row["workflow_id"],
            step_id=row["step_id"],
            since=row["created_at"],
            context={"activity_id": str(row["aid"]),
                     "sender": sender,
                     "message": shown,
                     "event": payload.get("event")},
            expected_action="已阅该通知",
            sweep=True, derived_awaiting=False, precedence=100,
        ))
    return out


def _rework_escalation_entries(conn: sqlite3.Connection, *, task_ids=None,
                               workflow_ids=None) -> list[WaitEntry]:
    from . import human_todos

    tasks = ({str(t) for t in task_ids if str(t)}
             if task_ids is not None else None)
    flows = ({str(w) for w in workflow_ids if str(w)}
             if workflow_ids is not None else None)
    out: list[WaitEntry] = []

    sql = (
        "SELECT s.workflow_id, s.step_id, s.title, s.role_slug, "
        "       COALESCE(s.ended_at, s.updated_at) AS since, w.task_id "
        "FROM workflow_steps s JOIN workflows w ON w.id=s.workflow_id "
        "WHERE s.status='failed' AND s.failure_reason='rework_escalated' "
        "AND w.status='running'")
    params: list = []
    if tasks is not None:
        if not tasks:
            return []
        sql += f" AND w.task_id IN ({_placeholders(sorted(tasks))})"
        params.extend(sorted(tasks))
    if flows is not None:
        if not flows:
            return []
        sql += f" AND s.workflow_id IN ({_placeholders(sorted(flows))})"
        params.extend(sorted(flows))
    sql += " ORDER BY s.workflow_id, s.step_id"
    for row in conn.execute(sql, params).fetchall():
        wid = str(row["workflow_id"])
        sid = str(row["step_id"])
        object_id = f"{wid}:{sid}"
        existing = human_todos.get(
            conn, ("workflow_step", object_id, "rework_escalation"))
        context = (dict(existing.context)
                   if existing is not None
                   and isinstance(existing.context, dict)
                   else {"workflow_id": wid, "step_id": sid,
                         "role_slug": row["role_slug"],
                         "detail": "返工次数达到阈值，升级人工决策"})
        out.append(_entry(
            source="rework_escalation", signal=SIGNAL_REWORK_ESCALATION,
            reason=REASON_DECISION,
            object_type="workflow_step", object_id=object_id,
            action="rework_escalation", kind="l1_gate",
            title=(existing.title if existing is not None
                   else f"返工升级：{row['title'] or sid}"),
            task_id=row["task_id"], workflow_id=wid, step_id=sid,
            since=row["since"], context=context,
            expected_action=(existing.expected_action if existing is not None
                             else "选择继续返工、调整范围或终止"),
            sweep=True, derived_awaiting=True, precedence=7,
        ))

    sql = (
        "SELECT id, title, review_escalated_at FROM tasks "
        "WHERE status='in_review' AND review_escalated_at IS NOT NULL "
        "AND archived_at IS NULL")
    params = []
    if tasks is not None:
        if not tasks:
            return out
        sql += f" AND id IN ({_placeholders(sorted(tasks))})"
        params.extend(sorted(tasks))
    sql += " ORDER BY review_escalated_at, id"
    for row in conn.execute(sql, params).fetchall():
        tid = str(row["id"])
        if flows is not None:
            # A task-level escalation has no workflow coordinate; skip only
            # when the caller explicitly scopes to a different workflow set.
            wf_row = conn.execute(
                "SELECT id FROM workflows WHERE task_id=? ORDER BY created_at "
                "DESC, rowid DESC LIMIT 1", (tid,)).fetchone()
            if wf_row is None or str(wf_row["id"]) not in flows:
                continue
        existing = human_todos.get(
            conn, ("task", tid, "rework_escalation"))
        context = (dict(existing.context)
                   if existing is not None
                   and isinstance(existing.context, dict)
                   else {"detail": "最终评审返工次数达到阈值"})
        out.append(_entry(
            source="rework_escalation", signal=SIGNAL_REWORK_ESCALATION,
            reason=REASON_DECISION,
            object_type="task", object_id=tid,
            action="rework_escalation", kind="l1_gate",
            title=(existing.title if existing is not None
                   else f"返工升级：{row['title']}"),
            task_id=tid, since=row["review_escalated_at"],
            context=context,
            expected_action=(existing.expected_action if existing is not None
                             else "选择继续返工、调整范围或终止"),
            sweep=True, derived_awaiting=False, precedence=7,
        ))
    return out


def _suspended_entries(conn: sqlite3.Connection, *, task_ids=None,
                       workflow_ids=None) -> list[WaitEntry]:
    flows = ({str(w) for w in workflow_ids if str(w)}
             if workflow_ids is not None else None)
    tasks = ({str(t) for t in task_ids if str(t)}
             if task_ids is not None else None)
    sql = (
        "SELECT r.workflow_id, r.step_id, r.task_id, r.role_slug, w.task_id "
        "AS wf_task_id FROM runs r JOIN workflows w ON w.id=r.workflow_id "
        "WHERE r.status='suspended' AND r.suspend_kind='waiting_human'")
    params: list = []
    if flows is not None:
        if not flows:
            return []
        sql += f" AND r.workflow_id IN ({_placeholders(sorted(flows))})"
        params.extend(sorted(flows))
    if tasks is not None:
        if not tasks:
            return []
        sql += f" AND w.task_id IN ({_placeholders(sorted(tasks))})"
        params.extend(sorted(tasks))
    rows = conn.execute(sql, params).fetchall()
    if not rows:
        return []
    wids = sorted({str(row["workflow_id"]) for row in rows})
    anchors: dict[tuple[str, str | None], str | None] = {}
    for wid in wids:
        for hit in _suspended_evidence(conn, [wid]):
            key = (wid, hit.step_id)
            if key not in anchors or (
                    hit.since and (anchors[key] is None
                                   or hit.since < anchors[key])):
                anchors[key] = hit.since
    out: list[WaitEntry] = []
    seen: set[tuple[str, str | None]] = set()
    for row in rows:
        wid = str(row["workflow_id"])
        sid = str(row["step_id"] or "") or None
        key = (wid, sid)
        if key in seen:
            continue
        seen.add(key)
        out.append(_entry(
            source="suspended", signal=SIGNAL_SUSPENDED,
            reason=REASON_MENTION,
            object_type="workflow", object_id=wid,
            action="waiting_human", kind="l2_request",
            task_id=row["wf_task_id"] or row["task_id"],
            workflow_id=wid, step_id=sid,
            since=anchors.get(key), context={},
            sweep=False, derived_awaiting=True, precedence=3,
        ))
    return out


#: Declaration order matches the HumanTodo source catalogue so draft
#: materialization is deterministic.
WAIT_SOURCES: tuple[WaitSourceDef, ...] = (
    WaitSourceDef("slice_decision", "slice-level pending decision requests"),
    WaitSourceDef("decision", "pending human decision packets"),
    WaitSourceDef("acceptance", "pending acceptance packets"),
    WaitSourceDef("gate", "submitted human gate steps"),
    WaitSourceDef("finding_board", "issue-board human confirmation"),
    WaitSourceDef("board_draft", "pending planning/workflow drafts"),
    WaitSourceDef("delegation", "delegation reviews awaiting a human"),
    WaitSourceDef("task_review", "task-level final review"),
    WaitSourceDef("clarification", "intent brief clarification"),
    WaitSourceDef("mention_reply", "reply-required human mentions"),
    WaitSourceDef("notice", "mention notices"),
    WaitSourceDef("rework_escalation", "rework escalation decisions",
                  sweep=False),
    WaitSourceDef("suspended", "suspended runs waiting on a human",
                  sweep=False),
)

_SOURCE_IDS = frozenset(source.id for source in WAIT_SOURCES)


def entries_for_source(conn: sqlite3.Connection, source_id: str, *,
                       task_ids=None, workflow_ids=None) -> list[WaitEntry]:
    """Derive every WaitEntry for one catalog source (filters are optional)."""
    if source_id == "slice_decision":
        return _slice_decision_entries(
            conn, task_ids=task_ids, workflow_ids=workflow_ids)
    if source_id == "decision":
        return _decision_packet_entries(
            conn, accepts=False, task_ids=task_ids,
            workflow_ids=workflow_ids)
    if source_id == "acceptance":
        return _decision_packet_entries(
            conn, accepts=True, task_ids=task_ids,
            workflow_ids=workflow_ids)
    if source_id == "gate":
        return _gate_entries(
            conn, task_ids=task_ids, workflow_ids=workflow_ids)
    if source_id == "finding_board":
        return _finding_board_entries(
            conn, task_ids=task_ids, workflow_ids=workflow_ids)
    if source_id == "board_draft":
        return _board_draft_entries(
            conn, task_ids=task_ids, workflow_ids=workflow_ids)
    if source_id == "delegation":
        return _delegation_entries(
            conn, task_ids=task_ids, workflow_ids=workflow_ids)
    if source_id == "task_review":
        return _task_review_entries(
            conn, task_ids=task_ids, workflow_ids=workflow_ids)
    if source_id == "clarification":
        return _clarification_entries(
            conn, task_ids=task_ids, workflow_ids=workflow_ids)
    if source_id == "mention_reply":
        return _mention_entries(
            conn, task_ids=task_ids, workflow_ids=workflow_ids,
            replies_only=True)
    if source_id == "notice":
        all_mentions = _mention_entries(
            conn, task_ids=task_ids, workflow_ids=workflow_ids)
        return [entry for entry in all_mentions
                if entry.source == "notice"]
    if source_id == "rework_escalation":
        return _rework_escalation_entries(
            conn, task_ids=task_ids, workflow_ids=workflow_ids)
    if source_id == "suspended":
        return _suspended_entries(
            conn, task_ids=task_ids, workflow_ids=workflow_ids)
    raise KeyError(f"unknown wait catalog source {source_id!r}")


def drafts(conn: sqlite3.Connection, source_id: str, *,
           task_ids=None, workflow_ids=None):
    """Swept HumanTodo drafts for one catalog source, in catalogue order."""
    return [
        entry.as_todo_draft()
        for entry in entries_for_source(
            conn, source_id, task_ids=task_ids, workflow_ids=workflow_ids)
        if entry.sweep
    ]


def all_entries(conn: sqlite3.Connection, *, task_ids=None,
                workflow_ids=None) -> list[WaitEntry]:
    """Every WaitEntry from every source in deterministic catalogue order."""
    out: list[WaitEntry] = []
    for source in WAIT_SOURCES:
        out.extend(entries_for_source(
            conn, source.id, task_ids=task_ids, workflow_ids=workflow_ids))
    return out


def _entry_is_workflow_scoped(entry: WaitEntry) -> bool:
    if entry.source in (
            "decision", "acceptance", "gate", "slice_decision", "suspended"):
        return True
    if entry.source == "rework_escalation" \
            and entry.object_type == "workflow_step":
        return True
    return entry.source in ("mention_reply", "notice") and bool(
        entry.workflow_id)


def task_wait_entries(conn: sqlite3.Connection, task_id: str) -> list[WaitEntry]:
    """All wait/notice entries for one task, matching the latest-workflow rule.

    Workflow-scoped waits only count for the task's latest workflow while it is
    running; task-level waits (clarification, drafts, board, final review) are
    independent of workflow history.
    """
    if not task_id:
        return []
    entries = all_entries(conn, task_ids=[str(task_id)])
    latest = latest_workflow(conn, str(task_id))
    latest_id = str(latest["id"]) if latest is not None else None
    latest_running = (
        latest is not None and str(latest.get("status") or "") == "running")
    out: list[WaitEntry] = []
    for entry in entries:
        if _entry_is_workflow_scoped(entry):
            if not latest_running or str(entry.workflow_id or "") != (
                    latest_id or ""):
                continue
        out.append(entry)
    return out


def workflow_wait_entries(conn: sqlite3.Connection,
                          workflow_id: str) -> list[WaitEntry]:
    """Wait entries scoped to a workflow (including its task-level gates)."""
    wf = _workflow_row(conn, workflow_id)
    if wf is None:
        return []
    task_id = str(wf.get("task_id") or "")
    if not task_id:
        return []
    entries = all_entries(conn, task_ids=[task_id])
    wid = str(workflow_id)
    return [entry for entry in entries
            if entry.workflow_id in (None, wid)]


def task_wait_fact(conn: sqlite3.Connection, task_id: str) -> WaitFact:
    """Highest-precedence WaitFact across every catalog source for a task."""
    entries = [entry for entry in task_wait_entries(conn, task_id)
               if entry.signal]
    if not entries:
        return NOT_WAITING_FACT
    winner = min(entries, key=lambda entry: (
        entry.precedence, entry.since or "", entry.source, entry.object_id))
    anchors = [entry.since for entry in entries
               if entry.signal == winner.signal and entry.since]
    return WaitFact(
        waiting_for_human=True,
        waiting_reason=winner.signal,
        waiting_since=min(anchors) if anchors else None,
    )


def awaiting_human_step_ids(conn: sqlite3.Connection, workflow_id: str,
                            unit_ids: list[str] | tuple[str, ...] | set[str]
                            | None = None) -> set[str]:
    """Slice/step ids in *workflow_id* with a live wait fact.

    Readiness consumes this single set for the ``awaiting_human`` blocked
    reason, so the scheduler and read models cannot disagree about which
    pending work is waiting on a human.  When ``unit_ids`` is supplied only
    pending units are probed (two grouped queries instead of the full signal
    catalogue), keeping scheduler ticks bounded.
    """
    if not workflow_id:
        return set()
    wf = _workflow_row(conn, workflow_id)
    if wf is None:
        return set()
    task_id = str(wf.get("task_id") or "") or None
    if not _task_active_by_id(conn, task_id):
        return set()
    if unit_ids is None:
        evidence, _ = _collect_wait_evidence(conn, str(workflow_id), task_id)
        return {item.step_id for item in evidence
                if item.step_id and item.signal != SIGNAL_FINDINGS}
    ids = sorted({str(unit_id) for unit_id in unit_ids
                  if str(unit_id or "").strip()})
    if not ids:
        return set()
    marks = _placeholders(ids)
    found: set[str] = set()
    for row in conn.execute(
            "SELECT DISTINCT p.step_id FROM gate_packets p "
            "JOIN workflows w ON w.id=p.workflow_id "
            "WHERE p.workflow_id=? AND p.status='pending_human' "
            "AND w.status='running' AND p.step_id IN (" + marks + ")",
            (str(workflow_id), *ids)).fetchall():
        if row["step_id"]:
            found.add(str(row["step_id"]))
    for row in conn.execute(
            "SELECT DISTINCT slice_id FROM decision_requests "
            "WHERE workflow_id=? AND state='pending' "
            "AND slice_id IN (" + marks + ")",
            (str(workflow_id), *ids)).fetchall():
        if row["slice_id"]:
            found.add(str(row["slice_id"]))
    return found


def _extra_task_waits(conn: sqlite3.Connection, task_ids: list[str],
                      status_by_id: dict[str, str]
                      ) -> dict[str, WaitEntry]:
    """Task-level catalog waits outside the legacy SIGNALS fold.

    Covers clarification, pending planning drafts and reply-required mentions.
    The legacy workflow signals (including S6 mentions scoped to running runs)
    still win when they match, preserving existing read-model behaviour.
    """
    ids = [str(t) for t in task_ids if str(t)]
    if not ids:
        return {}
    candidates: list[WaitEntry] = []
    candidates.extend(_clarification_entries(conn, task_ids=ids))
    candidates.extend(_board_draft_entries(conn, task_ids=ids))
    candidates.extend(
        entry for entry in _mention_entries(
            conn, task_ids=ids, replies_only=True)
        if status_by_id.get(str(entry.task_id)) != "in_review")
    best: dict[str, WaitEntry] = {}
    for entry in candidates:
        if not entry.signal or not entry.derived_awaiting or not entry.task_id:
            continue
        tid = str(entry.task_id)
        current = best.get(tid)
        if current is None or (
                entry.precedence, entry.since or "", entry.source,
                entry.object_id) < (
                    current.precedence, current.since or "", current.source,
                    current.object_id):
            best[tid] = entry
    return best


def catalog() -> tuple[WaitSourceDef, ...]:
    """Registered wait sources in deterministic order."""
    return WAIT_SOURCES


SOURCES = WAIT_SOURCES
CATALOGUE = WAIT_SOURCES


def sources() -> tuple[WaitSourceDef, ...]:
    return WAIT_SOURCES


def derive_all(conn: sqlite3.Connection, *, task_ids=None, workflow_ids=None):
    """Yield ``(source_id, TodoDraft)`` for every swept wait source."""
    for source in WAIT_SOURCES:
        for entry in entries_for_source(
                conn, source.id, task_ids=task_ids,
                workflow_ids=workflow_ids):
            if entry.sweep:
                yield source.id, entry.as_todo_draft()


def task_wait_facts(conn: sqlite3.Connection, task_id: str) -> list[WaitEntry]:
    """All wait entries for a task (alias for :func:`task_wait_entries`)."""
    return task_wait_entries(conn, task_id)


__all__ = [
    "ALL_SIGNALS", "HumanWait", "NOT_WAITING", "NOT_WAITING_FACT",
    "RECONCILE_SIGNALS", "SIGNALS", "SIGNAL_ACCEPTANCE",
    "SIGNAL_CLARIFICATION", "SIGNAL_DELEGATION", "SIGNAL_DECISION_PACKET",
    "SIGNAL_FINDINGS", "SIGNAL_GATE", "SIGNAL_LEGACY_MENTION",
    "SIGNAL_PLAN_DRAFT", "SIGNAL_REWORK_ESCALATION", "SIGNAL_SLICE_DECISION",
    "SIGNAL_SUSPENDED", "SIGNAL_TASK_REVIEW", "WAIT_REASONS", "WAIT_SOURCES",
    "CATALOGUE", "SOURCES", "WaitEntry", "WaitFact", "WaitSourceDef",
    "all_entries", "derive_all", "sources", "task_wait_facts",
    "attach_awaiting_human", "awaiting_human_step_ids",
    "attach_wait_facts", "catalog", "completed_boards_with_submitted_findings",
    "drafts", "entries_for_source", "evaluate_task_signals",
    "evaluate_workflow_signals", "latest_workflow", "pending_acceptance_packets",
    "pending_decision_packets", "pending_slice_decision_ids",
    "pending_slice_decisions", "run_wait_fact", "step_wait_facts",
    "submitted_gate_steps", "suspended_waiting_human_ids", "task_awaiting_human",
    "task_awaiting_human_batch", "task_wait_entries", "task_wait_fact",
    "workflow_awaiting_human", "workflow_wait_entries", "workflow_wait_fact",
]
