"""Single source of truth for "is the latest workflow waiting on a human?".

This module owns the HITL waiting-human predicate (#286). Reconcile, the human
inbox and the task read model all call into it, so the definition cannot drift
into a second heuristic.

Signals covered (spec ticket 2 / S1-S8):

S1  ``gate_packets.status='pending_human'`` on a running workflow, decision step
S2  gate step (``gate=1``) in ``submitted`` status
S3  decision step in ``submitted`` status with a pending packet
S4  run ``suspended`` with ``suspend_kind='waiting_human'``
S5  pending slice-level ``decision_requests`` row
S6  legacy role->human mention with no human activity after it
S7  issue board ``completed`` with at least one ``submitted`` finding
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
from dataclasses import dataclass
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

# --- Reasons exposed by the task read model / display layer -----------------
REASON_DECISION = "decision"
REASON_GATE = "gate"
REASON_MENTION = "mention"
REASON_SLICE_DECISION = "slice_decision"
REASON_FINDINGS = "findings"
REASON_ACCEPTANCE = "acceptance"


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
    """S7: completed issue boards with at least one *gating* submitted finding.

    Delegates the wait predicate to :mod:`services.board_facts`, the single
    owner of board-wait facts (task status, board status, gating submitted
    findings, changes_requested, archived/terminal state). Kept as a thin
    compatibility adapter for callers that still read the legacy dict shape.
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
# Detectors. Every detector answers the same question for a set of ids, so the
# scalar fold is just a batch of one. They return only ids that matched.
# ---------------------------------------------------------------------------

def _placeholders(ids: list[str]) -> str:
    return ",".join("?" for _ in ids)


def _pending_decision_rows(conn: sqlite3.Connection,
                           workflow_ids: list[str]) -> list[sqlite3.Row]:
    """S1/S3 evidence rows (with definition) for the given workflows."""
    ids = [str(w) for w in workflow_ids]
    if not ids:
        return []
    return conn.execute(
        "SELECT p.workflow_id, p.step_id, w.definition_json "
        + _PENDING_DECISION_JOINS
        + _PENDING_DECISION_WHERE
        + f" AND p.workflow_id IN ({_placeholders(ids)}) "
        "ORDER BY p.created_at", ids).fetchall()


def _detect_acceptance(conn: sqlite3.Connection,
                       workflow_ids: list[str]) -> set[str]:
    if not getattr(config, "ACCEPTANCE_STEP_ENABLED", False):
        return set()
    from .workflow_common import definition_accepts_task_ids
    accepts: dict[str, set[str]] = {}
    hits: set[str] = set()
    for row in _pending_decision_rows(conn, workflow_ids):
        wid = str(row["workflow_id"])
        if wid not in accepts:
            # ``accepts_task`` lives in the workflow definition JSON
            # (ADR-0010), never on ``workflow_steps``.
            accepts[wid] = definition_accepts_task_ids(
                jloads(row["definition_json"], {}))
        if str(row["step_id"]) in accepts[wid]:
            hits.add(wid)
    return hits


def _detect_decision_packet(conn: sqlite3.Connection,
                            workflow_ids: list[str]) -> set[str]:
    ids = [str(w) for w in workflow_ids]
    if not ids:
        return set()
    return {str(r["workflow_id"]) for r in conn.execute(
        "SELECT DISTINCT p.workflow_id "
        + _PENDING_DECISION_JOINS
        + _PENDING_DECISION_WHERE
        + f" AND p.workflow_id IN ({_placeholders(ids)})", ids).fetchall()}


def _detect_gate(conn: sqlite3.Connection,
                 workflow_ids: list[str]) -> set[str]:
    ids = [str(w) for w in workflow_ids]
    if not ids:
        return set()
    return {str(r["workflow_id"]) for r in conn.execute(
        "SELECT DISTINCT s.workflow_id FROM workflow_steps s "
        "JOIN workflows w ON w.id=s.workflow_id "
        "WHERE s.gate=1 AND s.status='submitted' AND w.status='running' "
        f" AND s.workflow_id IN ({_placeholders(ids)})", ids).fetchall()}


def _detect_suspended(conn: sqlite3.Connection,
                      workflow_ids: list[str]) -> set[str]:
    return suspended_waiting_human_ids(conn, workflow_ids)


def _detect_slice_decision(conn: sqlite3.Connection,
                           workflow_ids: list[str]) -> set[str]:
    return pending_slice_decision_ids(conn, workflow_ids)


def _detect_legacy_mention(conn: sqlite3.Connection,
                           workflow_ids: list[str]) -> set[str]:
    ids = [str(w) for w in workflow_ids]
    if not ids:
        return set()
    runs_by_workflow: dict[str, list[dict]] = {}
    task_by_workflow: dict[str, str] = {}
    for row in conn.execute(
            "SELECT r.workflow_id, r.role_slug, r.step_id, r.cycle_key, "
            "r.started_at, w.task_id FROM runs r "
            "JOIN workflows w ON w.id=r.workflow_id "
            "WHERE r.status IN ('running','submitted') "
            f" AND r.workflow_id IN ({_placeholders(ids)})", ids).fetchall():
        wid = str(row["workflow_id"])
        runs_by_workflow.setdefault(wid, []).append(dict(row))
        task_by_workflow[wid] = str(row["task_id"])
    return {
        wid for wid, runs in runs_by_workflow.items()
        if legacy_mention_wait_for_runs(conn, task_by_workflow.get(wid), runs)
    }


def _detect_findings(conn: sqlite3.Connection,
                     task_ids: list[str]) -> set[str]:
    from . import board_facts

    ids = [str(t) for t in task_ids if t]
    if not ids:
        return set()
    return {fact.task_id for fact in board_facts.waiting_boards(
        conn, task_ids=ids)}


def _detect_rework_escalation(conn: sqlite3.Connection,
                              workflow_ids: list[str]) -> set[str]:
    """S9: a failed step escalated for a human rework decision."""
    ids = [str(w) for w in workflow_ids]
    if not ids:
        return set()
    return {str(row["workflow_id"]) for row in conn.execute(
        "SELECT DISTINCT s.workflow_id FROM workflow_steps s "
        "JOIN workflows w ON w.id=s.workflow_id "
        "WHERE s.status='failed' AND s.failure_reason='rework_escalated' "
        "AND w.status='running' "
        f"AND s.workflow_id IN ({_placeholders(ids)})", ids).fetchall()}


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


SIGNALS: tuple[SignalDef, ...] = (
    # S8 must precede S1/S3 or an acceptance packet would read as a generic
    # decision wait.
    SignalDef(SIGNAL_ACCEPTANCE, REASON_ACCEPTANCE, 0, "workflow", True,
              _detect_acceptance),
    SignalDef(SIGNAL_DECISION_PACKET, REASON_DECISION, 1, "workflow", True,
              _detect_decision_packet),
    SignalDef(SIGNAL_GATE, REASON_GATE, 2, "workflow", True, _detect_gate),
    SignalDef(SIGNAL_SUSPENDED, REASON_MENTION, 3, "workflow", True,
              _detect_suspended),
    SignalDef(SIGNAL_SLICE_DECISION, REASON_SLICE_DECISION, 4, "workflow",
              True, _detect_slice_decision),
    SignalDef(SIGNAL_LEGACY_MENTION, REASON_MENTION, 5, "workflow", True,
              _detect_legacy_mention),
    # S7 is board/task-level: a completed board waits on a human even after
    # the workflow finished, and it never applies to a running workflow.
    SignalDef(SIGNAL_FINDINGS, REASON_FINDINGS, 6, "task", False,
              _detect_findings),
    # S9: a rework-exhausted failed step is a human decision gate, not an
    # execution failure that should keep the lobby badge red.
    SignalDef(SIGNAL_REWORK_ESCALATION, REASON_DECISION, 7, "workflow", True,
              _detect_rework_escalation),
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

    By default the derived state only exists for ``in_progress`` tasks whose
    latest workflow is still running (S1-S6). S7 is board/task-level and keeps
    applying when the latest workflow has already finished, because the human
    still has to confirm the findings before the task can be reviewed.
    """
    selected = _selected_signals(signals)
    task = _as_dict(task)
    if not _task_active(task):
        return NOT_WAITING
    if require_in_progress and str(task.get("status") or "") != "in_progress":
        return NOT_WAITING

    task_id = str(task.get("id") or "") if task is not None else ""
    latest = latest_workflow(conn, task_id) if task_id else None
    latest_id = str(latest["id"]) if latest is not None else None

    if latest is not None and str(latest["status"]) == "running":
        matched = evaluate_workflow_signals(
            conn, [latest_id], signals=selected).get(latest_id)
        if matched is not None:
            return HumanWait(True, matched.reason, latest_id, matched.id)

    if SIGNAL_FINDINGS in selected and task_id:
        matched = evaluate_task_signals(
            conn, [task_id], signals=selected).get(task_id)
        if matched is not None:
            return HumanWait(True, matched.reason, latest_id, matched.id)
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
             or str(t.get("status") or "") == "in_progress")
    ]
    if not eligible:
        return out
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
    running_ids = [str(wf["id"]) for wf in latest.values()
                   if str(wf["status"]) == "running"]

    workflow_matches = evaluate_workflow_signals(
        conn, running_ids, signals=selected)
    task_matches = evaluate_task_signals(conn, ids, signals=selected)

    for tid in ids:
        wf = latest.get(tid)
        wid = str(wf["id"]) if wf is not None else None
        matched = workflow_matches.get(wid) if wid is not None else None
        if matched is None:
            matched = task_matches.get(tid)
        if matched is not None:
            out[tid] = HumanWait(True, matched.reason, wid, matched.id)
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
    """Gather per-step wait evidence once, reusing the signal probes.

    Each probe is the same one the workflow/task predicate and inbox consume:
    ``pending_decision_packets`` / ``submitted_gate_steps`` (which delegate to
    ``slice_decisions`` and ``mention_lifecycle`` through the shared helpers),
    ``BoardFacts`` for task-level findings, and the stable mention anchor.
    """
    from . import slice_decisions, tasks as tasks_service

    evidence: list[_WaitEvidence] = []
    step_ids: set[str] = set()
    decision_anchor: dict[str, str] = {}
    mention_anchor: dict[str, str] = {}

    # S5: pending slice-level decision requests.
    for decision in slice_decisions.pending_facts_for_workflow(
            conn, workflow_id):
        sid = str(decision.get("slice_id") or "") or None
        since = decision.get("created_at")
        if sid:
            step_ids.add(sid)
            if since:
                decision_anchor.setdefault(sid, since)
        evidence.append(_WaitEvidence(SIGNAL_SLICE_DECISION, sid, since))

    # S1/S3/S8: pending human decision/acceptance packets.
    for packet in pending_decision_packets(conn, workflow_id=workflow_id):
        sid = str(packet.get("step_id") or "") or None
        if not sid:
            continue
        step_ids.add(sid)
        signal = (SIGNAL_ACCEPTANCE if packet.get("accepts_task")
                  else SIGNAL_DECISION_PACKET)
        evidence.append(_WaitEvidence(signal, sid, packet.get("created_at")))

    # S2: submitted gate steps.
    for step in submitted_gate_steps(conn, workflow_id=workflow_id):
        sid = str(step.get("step_id") or "") or None
        if not sid:
            continue
        step_ids.add(sid)
        evidence.append(_WaitEvidence(
            SIGNAL_GATE, sid,
            step.get("submitted_at") or step.get("updated_at")))

    # S6: legacy parked @human mention anchored on the mention identity.
    runs = conn.execute(
        "SELECT r.role_slug, r.task_id, r.step_id, r.cycle_key "
        "FROM runs r JOIN workflows w ON w.id=r.workflow_id "
        "WHERE r.status IN ('running','submitted') AND r.workflow_id=?",
        (workflow_id,)).fetchall()
    coords = tasks_service.waiting_human_mention_coords(conn, task_id)
    roles_with_mentions = {
        str(coord.get("role_slug")) for coord in coords
        if coord.get("role_slug")}
    seen_scopes: set[tuple] = set()
    for run in runs:
        role = str(run["role_slug"] or "")
        if not role or role not in roles_with_mentions:
            continue
        scope = (role, run["step_id"], run["cycle_key"])
        if scope in seen_scopes:
            continue
        seen_scopes.add(scope)
        mention = tasks_service.pending_human_mention(
            conn, task_id, role, run["cycle_key"],
            step_id=run["step_id"])
        if mention is None:
            continue
        sid = str(run["step_id"] or mention.get("step_id") or "") or None
        since = mention.get("created_at")
        evidence.append(_WaitEvidence(SIGNAL_LEGACY_MENTION, sid, since))
        if sid:
            step_ids.add(sid)
            if since:
                mention_anchor.setdefault(sid, since)

    # S9: failed step escalated after exhausting reworks.
    for row in conn.execute(
            "SELECT s.step_id, COALESCE(s.ended_at, s.updated_at) AS since "
            "FROM workflow_steps s JOIN workflows w ON w.id=s.workflow_id "
            "WHERE s.status='failed' AND s.failure_reason='rework_escalated' "
            "AND w.status='running' AND s.workflow_id=?",
            (workflow_id,)).fetchall():
        sid = str(row["step_id"] or "") or None
        if not sid:
            continue
        step_ids.add(sid)
        evidence.append(_WaitEvidence(
            SIGNAL_REWORK_ESCALATION, sid, row["since"]))

    # S4: suspended run parked on a human wait.  A generic suspension has no
    # stable timestamp of its own; reuse the underlying decision/mention anchor
    # when present, never the mutable run.started_at.
    for row in conn.execute(
            "SELECT id, step_id, cycle_key, role_slug FROM runs "
            "WHERE workflow_id=? AND status='suspended' "
            "AND suspend_kind='waiting_human'",
            (workflow_id,)).fetchall():
        sid = str(row["step_id"] or "") or None
        since = decision_anchor.get(sid) if sid else None
        if since is None and sid:
            since = mention_anchor.get(sid)
        if since is None and row["role_slug"] and task_id:
            mention = tasks_service.pending_human_mention(
                conn, task_id, str(row["role_slug"]), row["cycle_key"],
                step_id=row["step_id"])
            if mention is not None:
                since = mention.get("created_at")
                if sid and since:
                    mention_anchor.setdefault(sid, since)
        if sid:
            step_ids.add(sid)
        evidence.append(_WaitEvidence(SIGNAL_SUSPENDED, sid, since))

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
    if matched is not None:
        evidence, _ = _collect_wait_evidence(conn, str(workflow_id), tid)
        return WaitFact(
            waiting_for_human=True,
            waiting_reason=matched.id,
            waiting_since=_signal_since(evidence, matched.id),
        )

    from . import board_facts
    boards = board_facts.waiting_boards(conn, task_ids=[tid]) if tid else []
    if boards:
        return WaitFact(
            waiting_for_human=True,
            waiting_reason=SIGNAL_FINDINGS,
            waiting_since=boards[0].completed_at,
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
