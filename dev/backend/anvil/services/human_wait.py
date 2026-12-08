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

S8 takes precedence over the generic decision reason for the same packet, so the
display reads 「待最终验收」 instead of 「待决策」.

The module is dependency-light: it only imports ``sqlite3``/``dataclasses`` and
the config flag holder at module import time, and lazily reaches for the
task/slice services inside the legacy signal. The batch entry point groups the SQL signals into a constant
number of queries so list callers (the lobby read model) do not issue N+1
queries; the legacy mention fallback is only evaluated for workflows that have
no cheaper signal.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass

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

# --- Reasons exposed by the task read model / display layer -----------------
REASON_DECISION = "decision"
REASON_GATE = "gate"
REASON_MENTION = "mention"
REASON_SLICE_DECISION = "slice_decision"
REASON_FINDINGS = "findings"
REASON_ACCEPTANCE = "acceptance"

_SIGNAL_REASON = {
    SIGNAL_ACCEPTANCE: REASON_ACCEPTANCE,
    SIGNAL_DECISION_PACKET: REASON_DECISION,
    SIGNAL_GATE: REASON_GATE,
    SIGNAL_SUSPENDED: REASON_MENTION,
    SIGNAL_SLICE_DECISION: REASON_SLICE_DECISION,
    SIGNAL_LEGACY_MENTION: REASON_MENTION,
    SIGNAL_FINDINGS: REASON_FINDINGS,
}

_WORKFLOW_SIGNALS = frozenset({
    SIGNAL_ACCEPTANCE, SIGNAL_DECISION_PACKET, SIGNAL_GATE, SIGNAL_SUSPENDED,
    SIGNAL_SLICE_DECISION, SIGNAL_LEGACY_MENTION,
})
ALL_SIGNALS = _WORKFLOW_SIGNALS | {SIGNAL_FINDINGS}

# Reconcile must not terminate a workflow that is waiting on a human (#288).
# It honours every workflow-level signal: an acceptance step (S8), pending
# decision packets (S1/S3), submitted gate steps (S2), suspended waiting_human
# runs (S4), pending slice decisions (S5) and legacy @human mentions (S6). S7
# is board/task-level and never applies to a running workflow, so it is not
# selected here.
RECONCILE_SIGNALS = frozenset({
    SIGNAL_ACCEPTANCE, SIGNAL_DECISION_PACKET, SIGNAL_GATE, SIGNAL_SUSPENDED,
    SIGNAL_SLICE_DECISION, SIGNAL_LEGACY_MENTION,
})

# Ascending precedence used when several signals coexist; earlier wins.
# S8 must precede S1/S3 or an acceptance packet would read as a generic
# decision wait.
_SIGNAL_ORDER = (
    SIGNAL_ACCEPTANCE, SIGNAL_DECISION_PACKET, SIGNAL_GATE, SIGNAL_SUSPENDED,
    SIGNAL_SLICE_DECISION, SIGNAL_LEGACY_MENTION, SIGNAL_FINDINGS,
)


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


def _as_dict(value) -> dict | None:
    if value is None:
        return None
    return value if isinstance(value, dict) else dict(value)


def _task_active(task: dict | sqlite3.Row | None) -> bool:
    task = _as_dict(task)
    if not task:
        return False
    status = str(task.get("status") or "")
    if status in ("done", "closed"):
        return False
    if task.get("archived_at"):
        return False
    return True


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
        "FROM gate_packets p "
        "JOIN workflow_steps s ON s.workflow_id=p.workflow_id "
        "     AND s.step_id=p.step_id "
        "JOIN workflows w ON w.id=p.workflow_id "
        "LEFT JOIN tasks t ON t.id=p.task_id "
        "WHERE p.status='pending_human' AND w.status='running' "
        "  AND COALESCE(s.kind,'task')='decision'"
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
        "s.kind, s.updated_at, w.task_id, t.title AS task_title "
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


def workflow_has_pending_slice_decision(conn: sqlite3.Connection,
                                        workflow_id: str) -> bool:
    from . import slice_decisions
    return bool(slice_decisions.pending_for_workflow(conn, workflow_id))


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


def legacy_mention_wait(conn: sqlite3.Connection, workflow_id: str,
                        task_id: str | None) -> bool:
    """S6: role last said @human and no human activity followed (legacy path)."""
    if not workflow_id or not task_id:
        return False
    runs = conn.execute(
        "SELECT role_slug, step_id, cycle_key, started_at FROM runs "
        "WHERE workflow_id=? AND status IN ('running','submitted')",
        (workflow_id,)).fetchall()
    return legacy_mention_wait_for_runs(conn, task_id, runs)


def completed_boards_with_submitted_findings(
        conn: sqlite3.Connection, *,
        task_ids: list[str] | tuple[str, ...] | None = None,
        task_statuses: tuple[str, ...] | None = None) -> list[dict]:
    """S7: completed issue boards with at least one *gating* submitted finding.

    A board with a finding still in ``changes_requested`` means role rework is
    pending, so it is not a human confirmation wait even if a stale completed
    flag (or a direct DB edit) leaves the board marked completed.

    H6: non-gating low/info findings do not create a human wait; they are
    batch/board-coverable and must not delay final review. Gating is computed by
    the findings module's single ``gates_task`` seam.
    """
    from . import findings as findings_service

    sql = (
        "SELECT b.task_id, b.completed_at, b.summary, t.title, "
        "       t.status AS task_status "
        "FROM task_finding_boards b "
        "JOIN tasks t ON t.id=b.task_id "
        "WHERE b.status='completed' "
        "  AND NOT EXISTS ("
        "      SELECT 1 FROM task_findings x WHERE x.task_id=b.task_id "
        "      AND x.status='changes_requested')"
    )
    params: list = []
    if task_ids is not None:
        ids = list(task_ids)
        if not ids:
            return []
        sql += " AND b.task_id IN (" + ",".join("?" for _ in ids) + ")"
        params.extend(ids)
    if task_statuses:
        sql += " AND t.status IN (" + ",".join("?" for _ in task_statuses) + ")"
        params.extend(task_statuses)
    sql += " ORDER BY b.completed_at"
    boards = [dict(r) for r in conn.execute(sql, params).fetchall()]
    if not boards:
        return []
    board_ids = [str(b["task_id"]) for b in boards]
    gating = findings_service.gating_pending_batch(
        conn, board_ids, statuses=("submitted",))
    counts: dict[str, dict[str, int]] = {}
    for chunk in _chunks(board_ids):
        marks = ",".join("?" for _ in chunk)
        for row in conn.execute(
                "SELECT task_id, status, COUNT(*) AS n FROM task_findings "
                f"WHERE task_id IN ({marks}) "
                "AND status IN ('confirmed','false_positive') "
                "GROUP BY task_id, status", chunk).fetchall():
            counts.setdefault(str(row["task_id"]), {})[str(row["status"])] = (
                int(row["n"]))
    out: list[dict] = []
    for board in boards:
        tid = str(board["task_id"])
        pending = len(gating.get(tid) or [])
        if not pending:
            continue
        board["pending"] = pending
        board["confirmed"] = counts.get(tid, {}).get("confirmed", 0)
        board["false_positive"] = counts.get(tid, {}).get("false_positive", 0)
        out.append(board)
    return out


def _chunks(items: list[str], size: int = 500):
    for start in range(0, len(items), size):
        yield items[start:start + size]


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
    selected = ALL_SIGNALS if signals is None else frozenset(signals)
    if not workflow_id:
        return NOT_WAITING
    if check_task and task_id is not None:
        task = conn.execute(
            "SELECT status, archived_at FROM tasks WHERE id=?",
            (task_id,)).fetchone()
        if task is None or not _task_active(dict(task)):
            return NOT_WAITING

    for signal in _SIGNAL_ORDER:
        if signal not in selected or signal == SIGNAL_FINDINGS:
            continue
        if signal == SIGNAL_ACCEPTANCE:
            if pending_acceptance_packets(conn, workflow_id=workflow_id):
                return HumanWait(True, _SIGNAL_REASON[signal], workflow_id, signal)
        elif signal == SIGNAL_DECISION_PACKET:
            if pending_decision_packets(conn, workflow_id=workflow_id):
                return HumanWait(True, _SIGNAL_REASON[signal], workflow_id, signal)
        elif signal == SIGNAL_GATE:
            if submitted_gate_steps(conn, workflow_id=workflow_id):
                return HumanWait(True, _SIGNAL_REASON[signal], workflow_id, signal)
        elif signal == SIGNAL_SUSPENDED:
            if workflow_id in suspended_waiting_human_ids(conn, [workflow_id]):
                return HumanWait(True, _SIGNAL_REASON[signal], workflow_id, signal)
        elif signal == SIGNAL_SLICE_DECISION:
            if workflow_has_pending_slice_decision(conn, workflow_id):
                return HumanWait(True, _SIGNAL_REASON[signal], workflow_id, signal)
        elif signal == SIGNAL_LEGACY_MENTION:
            if legacy_mention_wait(conn, workflow_id, task_id):
                return HumanWait(True, _SIGNAL_REASON[signal], workflow_id, signal)
    return NOT_WAITING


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
    selected = ALL_SIGNALS if signals is None else frozenset(signals)
    task = _as_dict(task)
    if not _task_active(task):
        return NOT_WAITING
    if require_in_progress and str(task.get("status") or "") != "in_progress":
        return NOT_WAITING

    task_id = str(task.get("id") or "") if task is not None else ""
    latest = latest_workflow(conn, task_id) if task_id else None
    latest_id = str(latest["id"]) if latest is not None else None

    if latest is not None and str(latest["status"]) == "running":
        wait = workflow_awaiting_human(
            conn, latest_id, task_id, signals=selected - {SIGNAL_FINDINGS},
            check_task=False)
        if wait.awaiting:
            return wait

    if SIGNAL_FINDINGS in selected and task_id:
        if completed_boards_with_submitted_findings(conn, task_ids=[task_id]):
            return HumanWait(True, REASON_FINDINGS, latest_id, SIGNAL_FINDINGS)
    return NOT_WAITING


def task_awaiting_human_batch(
        conn: sqlite3.Connection, tasks: list[dict], *,
        signals: frozenset[str] | set[str] | None = None,
        require_in_progress: bool = True) -> dict[str, HumanWait]:
    """Batched form of :func:`task_awaiting_human` for list read models.

    SQL signals are pre-fetched with a constant number of grouped queries. The
    legacy mention heuristic (S6) is fallback-only: its active-run lookup is one
    more grouped query, and the bounded per-run semantic check is skipped
    entirely for workflows with no active run. It therefore runs only for
    workflows that have neither a cheaper signal nor active work, not for every
    task in the list.
    """
    selected = ALL_SIGNALS if signals is None else frozenset(signals)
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
    placeholders = ",".join("?" for _ in ids)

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
    running_ids = [wf["id"] for wf in latest.values()
                   if str(wf["status"]) == "running"]

    acceptance_wfs: set[str] = set()
    decision_wfs: set[str] = set()
    gate_wfs: set[str] = set()
    suspended_wfs: set[str] = set()
    slice_wfs: set[str] = set()
    legacy_runs: dict[str, list[dict]] = {}
    if running_ids:
        ph = ",".join("?" for _ in running_ids)
        if SIGNAL_ACCEPTANCE in selected and getattr(
                config, "ACCEPTANCE_STEP_ENABLED", False):
            from .workflow_common import definition_accepts_task_ids
            accepts_cache: dict[str, set[str]] = {}
            for r in conn.execute(
                "SELECT p.workflow_id, p.step_id, w.definition_json "
                "FROM gate_packets p "
                "JOIN workflow_steps s ON s.workflow_id=p.workflow_id "
                "     AND s.step_id=p.step_id "
                "JOIN workflows w ON w.id=p.workflow_id "
                "WHERE p.status='pending_human' AND w.status='running' "
                "  AND COALESCE(s.kind,'task')='decision' "
                f" AND p.workflow_id IN ({ph})", running_ids).fetchall():
                wid = str(r["workflow_id"])
                if wid not in accepts_cache:
                    accepts_cache[wid] = definition_accepts_task_ids(
                        jloads(r["definition_json"], {}))
                if str(r["step_id"]) in accepts_cache[wid]:
                    acceptance_wfs.add(wid)
        if SIGNAL_DECISION_PACKET in selected:
            decision_wfs = {str(r["workflow_id"]) for r in conn.execute(
                "SELECT DISTINCT p.workflow_id FROM gate_packets p "
                "JOIN workflow_steps s ON s.workflow_id=p.workflow_id "
                "     AND s.step_id=p.step_id "
                "JOIN workflows w ON w.id=p.workflow_id "
                "WHERE p.status='pending_human' AND w.status='running' "
                "  AND COALESCE(s.kind,'task')='decision' "
                f" AND p.workflow_id IN ({ph})", running_ids).fetchall()}
        if SIGNAL_GATE in selected:
            gate_wfs = {str(r["workflow_id"]) for r in conn.execute(
                "SELECT DISTINCT workflow_id FROM workflow_steps "
                "WHERE gate=1 AND status='submitted' "
                f" AND workflow_id IN ({ph})", running_ids).fetchall()}
        if SIGNAL_SUSPENDED in selected:
            suspended_wfs = suspended_waiting_human_ids(conn, running_ids)
        if SIGNAL_SLICE_DECISION in selected:
            slice_wfs = pending_slice_decision_ids(conn, running_ids)
        if SIGNAL_LEGACY_MENTION in selected:
            # S6 fallback: one grouped lookup for every active run, so workflows
            # with no active run never trigger a per-task query below.
            for r in conn.execute(
                    "SELECT workflow_id, role_slug, step_id, cycle_key, "
                    "started_at FROM runs WHERE status IN "
                    f"('running','submitted') AND workflow_id IN ({ph})",
                    running_ids).fetchall():
                legacy_runs.setdefault(str(r["workflow_id"]), []).append(
                    dict(r))

    board_tasks: set[str] = set()
    if SIGNAL_FINDINGS in selected:
        board_tasks = {str(r["task_id"])
                       for r in completed_boards_with_submitted_findings(
                           conn, task_ids=ids)}

    for tid in ids:
        wf = latest.get(tid)
        wid = str(wf["id"]) if wf is not None else None
        signal = None
        if wf is not None and str(wf["status"]) == "running":
            if SIGNAL_ACCEPTANCE in selected and wid in acceptance_wfs:
                signal = SIGNAL_ACCEPTANCE
            elif SIGNAL_DECISION_PACKET in selected and wid in decision_wfs:
                signal = SIGNAL_DECISION_PACKET
            elif SIGNAL_GATE in selected and wid in gate_wfs:
                signal = SIGNAL_GATE
            elif SIGNAL_SUSPENDED in selected and wid in suspended_wfs:
                signal = SIGNAL_SUSPENDED
            elif SIGNAL_SLICE_DECISION in selected and wid in slice_wfs:
                signal = SIGNAL_SLICE_DECISION
            elif (SIGNAL_LEGACY_MENTION in selected
                  and legacy_runs.get(wid)
                  and legacy_mention_wait_for_runs(
                      conn, tid, legacy_runs[wid])):
                signal = SIGNAL_LEGACY_MENTION
        if signal is None and SIGNAL_FINDINGS in selected and tid in board_tasks:
            signal = SIGNAL_FINDINGS
        if signal is not None:
            out[tid] = HumanWait(True, _SIGNAL_REASON[signal], wid, signal)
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
