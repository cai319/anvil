"""Mention lifecycle: one answer for "does this ``@human`` mention still matter?".

The pre-v1.82 code answered this question in four places with two different
levels of strictness: the inbox only accepted a *direct* human response, while
the scheduler accepted *any* later human activity in the same scope.  This deep
module owns the resolution so callers stop re-deriving it from raw timeline
rows.

Interface
---------
:func:`resolve_mention_lifecycle` takes one activity id (plus optional
``slice_key``/``step_id`` evidence scope) and returns a frozen
:class:`MentionLifecycle`:

* ``state`` -- ``live`` / ``answered`` / ``superseded`` / ``suppressed``;
* ``reason`` -- the deciding evidence, or ``None`` for ``live``;
* ``responded`` -- narrow fact: a direct human reply/decision/board decision
  (what the inbox means by "handled");
* ``human_activity`` -- broad fact: any later human-authored activity in scope
  (what the scheduler means by "not waiting any more").

The two facts are deliberately separate: switching a caller from one to the
other must be an explicit decision, never an accident.  ``human_activity`` is
only an observation; it never changes ``state``.

State precedence
----------------
``suppressed(withdrawn)`` -> ``suppressed(delivery/terminal/archived)`` ->
``answered(delivery)`` -> ``answered(evidence)`` -> ``superseded`` ->
``suppressed(event clear)`` -> ``live``.

For a human recipient the materialised ``mention_deliveries`` row is the
authoritative modern signal: ``read``/``answered`` map to ``answered`` and
``suppressed`` maps to ``suppressed``.  Legacy activities without a delivery
row (and the pre-upgrade backfill itself) fall back to ``payload.target`` and
the evidence queries below.

Evidence scope
--------------
Activity evidence (human replies, decisions, mention-backs, broad human
activity) is narrowed by the caller's ``slice_key``/``step_id`` using the same
semantics as the timeline (``_mention_scope_sql``).  ``task_scoped=True``
drops those clauses entirely for task-level consumers such as the inbox.
Audit rows and board drafts are always task-level.  "After" uses the timeline
ordering (``_activity_after_sql``: ``created_at`` then ``activity-<id>``), not
a bare ``id >``.

Boundaries
----------
* Only human-target mentions are resolved here.  A non-human target with no
  human delivery row returns ``live`` with both facts false and runs no
  evidence queries.
* Slice-level human decisions remain owned by ADR-0008's state machine; this
  module does not interpret ``reply_required`` / ``park_run`` / ``decision_id``.
* Inbox ``in_review`` routing, acknowledgements, and the legacy workflow
  "all steps complete" clear stay in the inbox (pure routing concerns).
* The ``"执行失败"`` text heuristic and step-status checks are legacy rules
  copied verbatim so an upgrade does not make old reminders appear/disappear.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Final

# The wire vocabulary lives in the single source (``status_vocab``); importing
# it here keeps ``mention_lifecycle.MentionState`` available to consumers while
# the frontend generator derives the same enum.
from ..status_vocab import MentionState
from ..util import jloads
# Internal SQL fragments shared with the timeline.  They live in their own
# module so ``timeline`` can import this module (for ``waiting_for_human``)
# without an import cycle.
from .tasks.timeline_sql import _activity_after_sql, _mention_scope_sql


# --- answered ---------------------------------------------------------------
HUMAN_REPLY: Final = "human_reply"          # target=role or reply_to=mention id
HUMAN_DECISION: Final = "human_decision"    # human decision/review on the step
BOARD_DECISION: Final = "board_decision"    # board draft approved/rejected
HUMAN_COMMENT: Final = "human_comment"      # any human comment
# --- delivery state (human recipient) ---------------------------------------
DELIVERY_ANSWERED: Final = "delivery_answered"  # human delivery moved to answered
DELIVERY_READ: Final = "delivery_read"          # human delivery acknowledged/read
DELIVERY_SUPPRESSED: Final = "delivery_suppressed"  # delivery cancelled
# --- superseded -------------------------------------------------------------
MENTION_BACK: Final = "mention_back"        # human re-addressed the sender, or
                                            # the sender re-asked the human
# --- suppressed -------------------------------------------------------------
WITHDRAWN: Final = "withdrawn"              # author withdrew the mention
TERMINAL: Final = "terminal"                # task done/closed
ARCHIVED: Final = "archived"                # task archived
BRIEF_CONFIRMED: Final = "brief_confirmed"  # human confirmed/skipped the brief
ROLE_BOUND: Final = "role_bound"            # rejected role suggestion was bound
STEP_RECOVERED: Final = "step_recovered"    # failed step was retried/recovered
REWORK_STEP_NOT_FAILED: Final = "rework_step_not_failed"


@dataclass(frozen=True)
class MentionLifecycle:
    """Resolved lifecycle for one human-target mention activity."""

    state: MentionState
    reason: str | None
    responded: bool
    human_activity: bool


@dataclass(frozen=True)
class _Anchor:
    """The mention row that evidence must come strictly after."""

    task_id: str
    ts: str
    key: str


@dataclass(frozen=True)
class _Scope:
    """Pre-computed slice/step evidence clauses (empty for task scope)."""

    clauses: tuple[str, ...] = ()
    params: tuple = ()


def _exists(conn: sqlite3.Connection, table: str, clauses: list[str],
            params: list) -> bool:
    sql = f"SELECT 1 FROM {table} WHERE " + " AND ".join(clauses) + " LIMIT 1"
    return conn.execute(sql, tuple(params)).fetchone() is not None


def _task_row(conn: sqlite3.Connection, task_id: str | None):
    if not task_id:
        return None
    return conn.execute(
        "SELECT status, archived_at, clarification_confirmed_at "
        "FROM tasks WHERE id=?", (task_id,)).fetchone()


def _activity_after_exists(conn: sqlite3.Connection, anchor: _Anchor,
                           scope: _Scope, *, clauses: tuple[str, ...] = (),
                           params: tuple = ()) -> bool:
    """Any activity after ``anchor`` matching ``clauses`` and ``scope``.

    ``clauses``/``params`` are inserted after ``task_id`` and before the
    timeline "after" predicate, preserving the pre-refactor SQL exactly.
    """
    return _exists(
        conn, "activities",
        ["task_id=?", *clauses, _activity_after_sql(), *scope.clauses],
        [anchor.task_id, *params, anchor.ts, anchor.ts, anchor.key,
         *scope.params])


def _human_activity_after(conn: sqlite3.Connection, anchor: _Anchor,
                          scope: _Scope, *, clauses: tuple[str, ...] = (),
                          params: tuple = ()) -> bool:
    """Like :func:`_activity_after_exists`, restricted to human actors."""
    return _activity_after_exists(
        conn, anchor, scope,
        clauses=("role_slug='human'", *clauses), params=params)


def _reply_target_exists(conn: sqlite3.Connection, anchor: _Anchor,
                         role_slug: str | None, scope: _Scope) -> bool:
    return _human_activity_after(
        conn, anchor, scope,
        clauses=("json_extract(payload_json, '$.target')=?",),
        params=(role_slug,))


def _reply_to_exists(conn: sqlite3.Connection, anchor: _Anchor,
                     mention_id: int, scope: _Scope) -> bool:
    # The canonical reply endpoint stores ``reply_to=str(mention_id)``; compare
    # textually so both legacy integer and modern string payloads match.
    return _human_activity_after(
        conn, anchor, scope,
        clauses=("CAST(json_extract(payload_json, '$.reply_to') AS TEXT)=?",),
        params=(str(mention_id),))


def _human_comment_exists(conn: sqlite3.Connection, anchor: _Anchor,
                          scope: _Scope) -> bool:
    return _human_activity_after(
        conn, anchor, scope, clauses=("kind='comment'",))


def _decision_exists(conn: sqlite3.Connection, task_id: str, ts: str,
                     key: str, role_slug: str | None,
                     mention_created_at: str,
                     scope: list[str], scope_params: list) -> bool:
    """Later human decision/review on a decision-or-gate step of this role.

    ``scope``/``scope_params`` are pre-computed for alias ``d`` so a
    task-scoped caller can pass empty clauses and ignore slice boundaries.
    """
    clauses = [
        "d.task_id=?", _activity_after_sql("d"), "d.role_slug='human'",
        "d.kind IN ('decision','review')", "ws.role_slug=?",
        "(ws.kind='decision' OR ws.gate=1)",
        "(ws.submitted_at IS NULL OR ws.submitted_at <= ?)", *scope,
    ]
    params = [task_id, ts, ts, key, role_slug or "", mention_created_at,
              *scope_params]
    sql = (
        "SELECT 1 FROM activities d JOIN workflow_steps ws "
        "ON ws.workflow_id=d.workflow_id AND ws.step_id=d.step_id "
        "WHERE " + " AND ".join(clauses) + " LIMIT 1")
    return conn.execute(sql, tuple(params)).fetchone() is not None


def _board_decision_exists(conn: sqlite3.Connection, task_id: str,
                           mention_created_at: str) -> bool:
    return _exists(
        conn, "board_drafts",
        ["source_task=?", "status IN ('approved','rejected')",
         "decided_at IS NOT NULL", "decided_at > ?"],
        [task_id, mention_created_at])


def _mention_back_exists(conn: sqlite3.Connection, anchor: _Anchor,
                         role_slug: str | None, scope: _Scope, *,
                         blocking: bool) -> bool:
    """Whether a newer mention involving the human replaced this request.

    A blocking ``@human`` request (the human must answer before work continues)
    is superseded only by human involvement: the human re-addressed the sender
    elsewhere, or the sender asked the human again with a newer request. Pure
    role-to-role traffic that happens to mention the sender back must not
    dismiss a decision the human still owes — it would let the parked sender
    resume and act without the answer.

    A non-blocking mention keeps the legacy scheduler heuristic: any role
    mentioning the sender back means the role has newer work and is no longer
    waiting for the human.
    """
    if not role_slug:
        return False
    human_back = _activity_after_exists(
        conn, anchor, scope,
        clauses=("kind='mention'", "role_slug='human'",
                 "json_extract(payload_json, '$.target')=?"),
        params=(role_slug,))
    if human_back:
        return True
    # The sender re-asked the human: the newer *request* owns the matter. A
    # later notice from the same sender is not a replacement question.
    if _activity_after_exists(
            conn, anchor, scope,
            clauses=("kind='mention'", "role_slug=?",
                     "json_extract(payload_json, '$.target')='human'",
                     "COALESCE(json_extract(payload_json, "
                     "'$.reply_required'), 0)=1"),
            params=(role_slug,)):
        return True
    if blocking:
        return False
    return _activity_after_exists(
        conn, anchor, scope,
        clauses=("kind='mention'",
                 "json_extract(payload_json, '$.target')=?"),
        params=(role_slug,))


def resolve_mention_lifecycle(
        conn: sqlite3.Connection, mention_id: int, *,
        slice_key: str | None = None,
        step_id: str | None = None,
        task_scoped: bool = False) -> MentionLifecycle:
    """Resolve one mention activity into a :class:`MentionLifecycle`.

    ``mention_id`` is an ``activities.id`` row.  A missing row raises
    ``LookupError``.  Only ``target="human"`` mentions are resolved; other
    targets return ``live`` immediately with both facts false.

    ``task_scoped=True`` drops every activity slice/step clause, so evidence
    carrying any ``cycle_key`` counts (the inbox is task-level).  The default
    keeps the timeline semantics: ``slice_key=step_id=None`` still means "only
    cycle-level activities" (``cycle_key IS NULL``).
    """
    row = conn.execute(
        "SELECT id, task_id, role_slug, payload_json, created_at "
        "FROM activities WHERE id=?", (mention_id,)).fetchone()
    if row is None:
        raise LookupError(mention_id)

    payload = jloads(row["payload_json"], {})
    activity_id = int(row["id"])
    # The human delivery row is the modern authority; ``payload.target`` stays
    # as the legacy/backfill fallback for activities written before deliveries.
    try:
        delivery = conn.execute(
            "SELECT state FROM mention_deliveries "
            "WHERE activity_id=? AND role_slug='human'",
            (activity_id,)).fetchone()
    except sqlite3.OperationalError:  # pragma: no cover - pre-migration schema
        delivery = None
    delivery_state = str(delivery["state"]) if delivery is not None else None
    if payload.get("target") != "human" and delivery_state is None:
        return MentionLifecycle(MentionState.LIVE, None, False, False)

    task_id = row["task_id"]
    role_slug = row["role_slug"]
    ts = row["created_at"]
    key = f"activity-{activity_id}"
    if task_scoped:
        scope, scope_params = [], []
        decision_scope, decision_scope_params = [], []
    else:
        scope, scope_params = _mention_scope_sql(slice_key, step_id)
        decision_scope, decision_scope_params = _mention_scope_sql(
            slice_key, step_id, alias="d")
    task = _task_row(conn, task_id)
    anchor = _Anchor(task_id=task_id, ts=ts, key=key)
    evidence_scope = _Scope(tuple(scope), tuple(scope_params))

    # --- narrow: direct response (inbox parity) ----------------------------
    reply_target = _reply_target_exists(
        conn, anchor, role_slug, evidence_scope)
    reply_to = _reply_to_exists(conn, anchor, activity_id, evidence_scope)
    comment = _human_comment_exists(conn, anchor, evidence_scope)
    decision = _decision_exists(
        conn, task_id, ts, key, role_slug, ts,
        decision_scope, decision_scope_params)
    board = bool(task_id) and _board_decision_exists(conn, task_id, ts)

    delivery_answered = delivery_state in ("read", "answered")
    delivery_suppressed = delivery_state == "suppressed"
    responded = (reply_target or reply_to or decision or board or comment
                 or delivery_answered)
    if reply_target or reply_to:
        answered_reason: str | None = HUMAN_REPLY
    elif decision:
        answered_reason = HUMAN_DECISION
    elif board:
        answered_reason = BOARD_DECISION
    elif comment:
        answered_reason = HUMAN_COMMENT
    else:
        answered_reason = None

    # --- broad: any later human action (scheduler parity) ------------------
    human_activity = _human_activity_after(conn, anchor, evidence_scope)
    if not human_activity and task_id:
        # audit is task-level and, at equal timestamps, sorts after activities.
        human_activity = _exists(
            conn, "audit",
            ["task_id=?", "role_slug='human'", "created_at >= ?"],
            [task_id, ts])

    # --- superseded: a newer mention involving the human -------------------
    # ``reply_required`` is the producer's blocking marker: the human must
    # answer before the parked role may continue.
    mention_back = _mention_back_exists(
        conn, anchor, role_slug, evidence_scope,
        blocking=bool(payload.get("reply_required")))

    # --- suppressed: terminal/archived and event-specific clears -----------
    terminal = task is not None and task["status"] in ("done", "closed")
    archived = task is not None and bool(task["archived_at"])
    brief_confirmed = bool(
        task is not None
        and task["clarification_confirmed_at"]
        and str(task["clarification_confirmed_at"]) > str(ts))

    event = payload.get("event")
    role_bound = bool(
        event == "role_suggestion_rejected" and task_id
        and _exists(conn, "task_assignees",
                    ["task_id=?", "joined_at > ?"], [task_id, ts]))
    rework_step_not_failed = False
    if event == "rework_exhausted":
        st = conn.execute(
            "SELECT status FROM workflow_steps WHERE workflow_id=? AND "
            "step_id=?", (payload.get("workflow_id"),
                          payload.get("step_id"))).fetchone()
        rework_step_not_failed = st is not None and st["status"] != "failed"

    message = str(payload.get("message") or "")
    step_recovered = False
    if event == "step_failed" or "执行失败" in message:
        if event == "step_failed":
            step = conn.execute(
                "SELECT status FROM workflow_steps WHERE workflow_id=? AND "
                "step_id=?", (payload.get("workflow_id"),
                              payload.get("step_id"))).fetchone()
            step_recovered = step is None or step["status"] != "failed"
        elif task_id:
            # Legacy rows carry no structured fields; recovered means the
            # task currently has no failed step.
            failed = conn.execute(
                "SELECT 1 FROM workflow_steps s JOIN workflows w "
                "ON w.id=s.workflow_id WHERE w.task_id=? AND "
                "s.status='failed' LIMIT 1", (task_id,)).fetchone()
            step_recovered = failed is None

    # An explicit author retraction wins over every other fact: the payload
    # marker is the authoritative record that the mention no longer needs an
    # answer, even if the task later became terminal or a human had replied.
    withdrawn = bool(payload.get("withdrawn_at"))

    state = MentionState.LIVE
    reason: str | None = None
    if withdrawn:
        state, reason = MentionState.SUPPRESSED, WITHDRAWN
    elif delivery_suppressed:
        # A suppressed delivery is a settled cancellation.  Reuse the concrete
        # legacy reasons when they are observable so existing consumers keep
        # their meaning; otherwise report the delivery fact itself.
        if terminal:
            state, reason = MentionState.SUPPRESSED, TERMINAL
        elif archived:
            state, reason = MentionState.SUPPRESSED, ARCHIVED
        else:
            state, reason = MentionState.SUPPRESSED, DELIVERY_SUPPRESSED
    elif terminal:
        state, reason = MentionState.SUPPRESSED, TERMINAL
    elif archived:
        state, reason = MentionState.SUPPRESSED, ARCHIVED
    elif delivery_state == "answered":
        state, reason = MentionState.ANSWERED, DELIVERY_ANSWERED
    elif delivery_state == "read":
        state, reason = MentionState.ANSWERED, DELIVERY_READ
    elif responded:
        state, reason = MentionState.ANSWERED, answered_reason
    elif mention_back:
        state, reason = MentionState.SUPERSEDED, MENTION_BACK
    elif brief_confirmed:
        state, reason = MentionState.SUPPRESSED, BRIEF_CONFIRMED
    elif role_bound:
        state, reason = MentionState.SUPPRESSED, ROLE_BOUND
    elif rework_step_not_failed:
        state, reason = MentionState.SUPPRESSED, REWORK_STEP_NOT_FAILED
    elif step_recovered:
        state, reason = MentionState.SUPPRESSED, STEP_RECOVERED

    return MentionLifecycle(
        state=state, reason=reason, responded=responded,
        human_activity=human_activity)


# ---------------------------------------------------------------------------
# Batch resolution (#447)
#
# The timeline read model resolves a page of mentions at once.  ``resolve``
# above remains the single-mention oracle; the batch entry point loads the
# same evidence sets once per task/page and evaluates the exact same rules in
# Python so query counts stay constant instead of growing per mention.
# ---------------------------------------------------------------------------

def _after_anchor(anchor_ts: str, anchor_key: str, activity: dict) -> bool:
    """Same ordering as ``_activity_after_sql``: ``(created_at, activity-<id>)``."""
    ts = activity.get("created_at")
    if ts is None:
        return False
    if ts > anchor_ts:
        return True
    if ts < anchor_ts:
        return False
    return f"activity-{activity['id']}" > anchor_key


def _scope_matches(activity: dict, *, slice_key: str | None,
                   step_id: str | None) -> bool:
    """Python mirror of ``timeline_sql._mention_scope_sql`` for activity rows."""
    if step_id:
        if activity.get("step_id") is not None and activity["step_id"] != step_id:
            return False
        if slice_key:
            return not (
                activity.get("step_id") is None
                and activity.get("cycle_key") is not None
                and activity["cycle_key"] != slice_key)
        return True
    if slice_key:
        return not (
            activity.get("cycle_key") is not None
            and activity["cycle_key"] != slice_key)
    return activity.get("cycle_key") is None


def _sql_cast_text(value) -> str | None:
    """Mirror SQLite ``CAST(json_extract(...) AS TEXT)`` for reply_to matching."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float, str)):
        return str(value)
    return str(value)


def _sql_eq_one(value) -> bool:
    """Mirror ``COALESCE(json_extract(...), 0) = 1`` for JSON booleans/ints."""
    return value is True or value == 1


def resolve_mention_lifecycles(
        conn: sqlite3.Connection, mention_ids,
        *, slice_key: str | None = None,
        step_id: str | None = None,
        task_scoped: bool = False) -> dict[int, MentionLifecycle]:
    """Resolve many mention activities into their lifecycle, batched per task.

    Returns the same :class:`MentionLifecycle` values as calling
    :func:`resolve_mention_lifecycle` for each id, while issuing a constant
    number of SQL statements independent of the number of mentions selected.
    Missing ids raise ``LookupError`` like the single-mention function.
    """
    ids: list[int] = []
    seen: set[int] = set()
    for raw in mention_ids:
        mid = int(raw)
        if mid not in seen:
            seen.add(mid)
            ids.append(mid)
    if not ids:
        return {}

    id_ph = ",".join("?" * len(ids))
    rows = conn.execute(
        "SELECT id, task_id, role_slug, payload_json, created_at "
        f"FROM activities WHERE id IN ({id_ph})", tuple(ids)).fetchall()
    by_id: dict[int, dict] = {}
    for row in rows:
        mid = int(row["id"])
        by_id[mid] = {
            "id": mid,
            "task_id": row["task_id"],
            "role_slug": row["role_slug"],
            "payload": jloads(row["payload_json"], {}),
            "created_at": row["created_at"],
        }
    for mid in ids:
        if mid not in by_id:
            raise LookupError(mid)

    task_ids = sorted({
        info["task_id"] for info in by_id.values() if info["task_id"]})
    task_ph = ",".join("?" * len(task_ids))

    tasks: dict[str, dict] = {}
    if task_ids:
        for row in conn.execute(
                "SELECT id, status, archived_at, clarification_confirmed_at "
                f"FROM tasks WHERE id IN ({task_ph})", tuple(task_ids)):
            tasks[str(row["id"])] = {
                "status": row["status"],
                "archived_at": row["archived_at"],
                "clarification_confirmed_at":
                    row["clarification_confirmed_at"],
            }

    delivery_states: dict[int, str | None] = {}
    try:
        for row in conn.execute(
                "SELECT activity_id, state FROM mention_deliveries "
                f"WHERE role_slug='human' AND activity_id IN ({id_ph})",
                tuple(ids)):
            delivery_states[int(row["activity_id"])] = (
                str(row["state"]) if row["state"] is not None else None)
    except sqlite3.OperationalError:  # pragma: no cover - pre-migration schema
        delivery_states = {}

    evidence_by_task: dict[str, list[dict]] = {
        tid: [] for tid in task_ids}
    if task_ids:
        for row in conn.execute(
                "SELECT id, task_id, role_slug, kind, payload_json, created_at, "
                "cycle_key, step_id FROM activities "
                f"WHERE task_id IN ({task_ph}) "
                "AND (role_slug='human' OR kind='mention')", tuple(task_ids)):
            evidence_by_task.setdefault(row["task_id"], []).append({
                "id": int(row["id"]),
                "task_id": row["task_id"],
                "role_slug": row["role_slug"],
                "kind": row["kind"],
                "payload": jloads(row["payload_json"], {}),
                "created_at": row["created_at"],
                "cycle_key": row["cycle_key"],
                "step_id": row["step_id"],
            })
    if task_scoped:
        scoped_by_task = evidence_by_task
    else:
        scoped_by_task = {
            tid: [
                entry for entry in entries
                if _scope_matches(
                    entry, slice_key=slice_key, step_id=step_id)
            ]
            for tid, entries in evidence_by_task.items()
        }

    audit_human_max: dict[str, str] = {}
    if task_ids:
        for row in conn.execute(
                "SELECT task_id, MAX(created_at) AS max_ts FROM audit "
                "WHERE role_slug='human' "
                f"AND task_id IN ({task_ph}) GROUP BY task_id",
                tuple(task_ids)):
            if row["max_ts"] is not None:
                audit_human_max[row["task_id"]] = str(row["max_ts"])

    boards_by_task: dict[str, list[str]] = {
        tid: [] for tid in task_ids}
    if task_ids:
        for row in conn.execute(
                "SELECT source_task, decided_at FROM board_drafts "
                f"WHERE source_task IN ({task_ph}) "
                "AND status IN ('approved','rejected') "
                "AND decided_at IS NOT NULL", tuple(task_ids)):
            boards_by_task.setdefault(row["source_task"], []).append(
                str(row["decided_at"]))

    assignees_by_task: dict[str, list[str]] = {
        tid: [] for tid in task_ids}
    if task_ids:
        for row in conn.execute(
                "SELECT task_id, joined_at FROM task_assignees "
                f"WHERE task_id IN ({task_ph})", tuple(task_ids)):
            if row["joined_at"] is not None:
                assignees_by_task.setdefault(row["task_id"], []).append(
                    str(row["joined_at"]))

    decisions_by_task: dict[str, list[dict]] = {
        tid: [] for tid in task_ids}
    if task_ids:
        for row in conn.execute(
                "SELECT d.id, d.task_id, d.created_at, d.cycle_key, d.step_id, "
                "ws.role_slug AS ws_role_slug, ws.kind AS ws_kind, "
                "ws.gate AS ws_gate, ws.submitted_at AS ws_submitted_at "
                "FROM activities d JOIN workflow_steps ws "
                "ON ws.workflow_id=d.workflow_id AND ws.step_id=d.step_id "
                f"WHERE d.task_id IN ({task_ph}) AND d.role_slug='human' "
                "AND d.kind IN ('decision','review')", tuple(task_ids)):
            decisions_by_task.setdefault(row["task_id"], []).append({
                "id": int(row["id"]),
                "created_at": row["created_at"],
                "cycle_key": row["cycle_key"],
                "step_id": row["step_id"],
                "ws_role_slug": row["ws_role_slug"],
                "ws_kind": row["ws_kind"],
                "ws_gate": row["ws_gate"],
                "ws_submitted_at": row["ws_submitted_at"],
            })

    referenced_wf_ids = sorted({
        str(info["payload"].get("workflow_id"))
        for info in by_id.values()
        if info["payload"].get("workflow_id") is not None})
    step_status: dict[tuple[str, str], str] = {}
    task_has_failed_step: dict[str, bool] = {}
    ws_conditions: list[str] = []
    ws_params: list = []
    if task_ids:
        ws_conditions.append(f"w.task_id IN ({task_ph})")
        ws_params.extend(task_ids)
    if referenced_wf_ids:
        wf_ph = ",".join("?" * len(referenced_wf_ids))
        ws_conditions.append(f"ws.workflow_id IN ({wf_ph})")
        ws_params.extend(referenced_wf_ids)
    if ws_conditions:
        for row in conn.execute(
                "SELECT ws.workflow_id, ws.step_id, ws.status, w.task_id AS task_id "
                "FROM workflow_steps ws LEFT JOIN workflows w "
                "ON w.id=ws.workflow_id WHERE " + " OR ".join(ws_conditions),
                tuple(ws_params)):
            wf = str(row["workflow_id"])
            st = str(row["step_id"])
            step_status[(wf, st)] = row["status"]
            if row["task_id"] is not None and row["status"] == "failed":
                task_has_failed_step[str(row["task_id"])] = True

    def _step_status(workflow_id, step_id_value) -> str | None:
        if workflow_id is None or step_id_value is None:
            return None
        return step_status.get((str(workflow_id), str(step_id_value)))

    out: dict[int, MentionLifecycle] = {}
    for aid in ids:
        info = by_id[aid]
        payload = info["payload"]
        delivery_state = delivery_states.get(aid)
        if payload.get("target") != "human" and delivery_state is None:
            out[aid] = MentionLifecycle(
                MentionState.LIVE, None, False, False)
            continue

        task_id = info["task_id"]
        role_slug = info["role_slug"]
        ts = info["created_at"]
        anchor_key = f"activity-{aid}"
        task = tasks.get(task_id) if task_id else None
        blocking = bool(payload.get("reply_required"))
        evidence = scoped_by_task.get(task_id, []) if task_id else []

        reply_target = False
        reply_to = False
        comment = False
        human_activity = False
        human_back = False
        sender_ask = False
        nonblocking_back = False
        for entry in evidence:
            if not _after_anchor(ts, anchor_key, entry):
                continue
            ep = entry["payload"]
            ek = entry["kind"]
            er = entry["role_slug"]
            if er == "human":
                human_activity = True
                target_value = ep.get("target")
                if role_slug is not None and target_value == role_slug:
                    reply_target = True
                if _sql_cast_text(ep.get("reply_to")) == str(aid):
                    reply_to = True
                if ek == "comment":
                    comment = True
                if ek == "mention" and role_slug and target_value == role_slug:
                    human_back = True
            if ek == "mention" and role_slug:
                if (er == role_slug and ep.get("target") == "human"
                        and _sql_eq_one(ep.get("reply_required"))):
                    sender_ask = True
                if not blocking and ep.get("target") == role_slug:
                    nonblocking_back = True

        if not human_activity and task_id:
            max_ts = audit_human_max.get(task_id)
            if max_ts is not None and max_ts >= str(ts):
                human_activity = True

        decision = False
        if task_id:
            for entry in decisions_by_task.get(task_id, []):
                if not _after_anchor(ts, anchor_key, entry):
                    continue
                if not task_scoped and not _scope_matches(
                        entry, slice_key=slice_key, step_id=step_id):
                    continue
                if entry["ws_role_slug"] != (role_slug or ""):
                    continue
                if not (entry["ws_kind"] == "decision"
                        or int(entry["ws_gate"] or 0) == 1):
                    continue
                submitted_at = entry["ws_submitted_at"]
                if submitted_at is not None and str(submitted_at) > str(ts):
                    continue
                decision = True
                break

        board = bool(task_id) and any(
            decided > str(ts)
            for decided in boards_by_task.get(task_id, []))
        mention_back = human_back or sender_ask or (
            not blocking and nonblocking_back)

        terminal = task is not None and task["status"] in ("done", "closed")
        archived = task is not None and bool(task["archived_at"])
        brief_confirmed = bool(
            task is not None
            and task["clarification_confirmed_at"]
            and str(task["clarification_confirmed_at"]) > str(ts))

        event = payload.get("event")
        role_bound = bool(
            event == "role_suggestion_rejected" and task_id
            and any(joined > str(ts)
                    for joined in assignees_by_task.get(task_id, [])))
        rework_step_not_failed = False
        if event == "rework_exhausted":
            status = _step_status(
                payload.get("workflow_id"), payload.get("step_id"))
            rework_step_not_failed = status is not None and status != "failed"

        message = str(payload.get("message") or "")
        step_recovered = False
        if event == "step_failed" or "执行失败" in message:
            if event == "step_failed":
                status = _step_status(
                    payload.get("workflow_id"), payload.get("step_id"))
                step_recovered = status is None or status != "failed"
            elif task_id:
                step_recovered = not task_has_failed_step.get(task_id, False)

        withdrawn = bool(payload.get("withdrawn_at"))
        delivery_answered = delivery_state in ("read", "answered")
        delivery_suppressed = delivery_state == "suppressed"
        responded = bool(
            reply_target or reply_to or decision or board or comment
            or delivery_answered)
        if reply_target or reply_to:
            answered_reason: str | None = HUMAN_REPLY
        elif decision:
            answered_reason = HUMAN_DECISION
        elif board:
            answered_reason = BOARD_DECISION
        elif comment:
            answered_reason = HUMAN_COMMENT
        else:
            answered_reason = None

        state = MentionState.LIVE
        reason: str | None = None
        if withdrawn:
            state, reason = MentionState.SUPPRESSED, WITHDRAWN
        elif delivery_suppressed:
            if terminal:
                state, reason = MentionState.SUPPRESSED, TERMINAL
            elif archived:
                state, reason = MentionState.SUPPRESSED, ARCHIVED
            else:
                state, reason = MentionState.SUPPRESSED, DELIVERY_SUPPRESSED
        elif terminal:
            state, reason = MentionState.SUPPRESSED, TERMINAL
        elif archived:
            state, reason = MentionState.SUPPRESSED, ARCHIVED
        elif delivery_state == "answered":
            state, reason = MentionState.ANSWERED, DELIVERY_ANSWERED
        elif delivery_state == "read":
            state, reason = MentionState.ANSWERED, DELIVERY_READ
        elif responded:
            state, reason = MentionState.ANSWERED, answered_reason
        elif mention_back:
            state, reason = MentionState.SUPERSEDED, MENTION_BACK
        elif brief_confirmed:
            state, reason = MentionState.SUPPRESSED, BRIEF_CONFIRMED
        elif role_bound:
            state, reason = MentionState.SUPPRESSED, ROLE_BOUND
        elif rework_step_not_failed:
            state, reason = MentionState.SUPPRESSED, REWORK_STEP_NOT_FAILED
        elif step_recovered:
            state, reason = MentionState.SUPPRESSED, STEP_RECOVERED

        out[aid] = MentionLifecycle(
            state=state, reason=reason, responded=responded,
            human_activity=human_activity)
    return out
