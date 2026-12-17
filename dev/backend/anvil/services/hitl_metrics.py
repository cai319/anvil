"""H11: HITL metrics, SLA and the noise report (read models).

Everything here is derived from the authoritative ``human_todos`` rows plus
``audit``/ledger history. The module never changes todo state and never creates
a decision: the scheduler SLA phase only computes overdue state and records at
most one reminder audit per todo per day.

The public seams are :func:`snapshot`, :func:`noise_report` and
:func:`mark_overdue`; :func:`sla_hours` / :func:`due_at_for` are the SLA policy
used by ``human_todos.upsert`` when a producer does not supply ``due_at``.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from .. import config
from ..util import jloads, now_iso, parse_utc

# --- SLA policy -------------------------------------------------------------

# Hours until due, by kind. ``l1_gate`` is refined by severity/irreversibility
# below; ``l3_ops`` and ``l4_notice`` have no SLA by default.
DEFAULT_SLA_HOURS: dict[str, float | None] = {
    "l1_gate": 24.0,
    "l2_request": 24.0,
    "l3_ops": None,
    "l4_notice": None,
}
CRITICAL_SLA_HOURS = 8.0
IRREVERSIBLE_SLA_HOURS = 8.0


def _parse(value: Any) -> datetime | None:
    return parse_utc(value) if value else None


def _flag(context: Any, key: str) -> bool:
    return bool((context or {}).get(key)) if isinstance(context, dict) else False


def _override_map() -> dict[str, float | None]:
    raw = getattr(config, "HITL_SLA_HOURS", None) or {}
    out: dict[str, float | None] = {}
    for key, value in raw.items():
        out[str(key)] = None if value is None else float(value)
    return out


def sla_hours(kind: str, *, action: str | None = None,
              context: Any = None) -> float | None:
    """Return the SLA window in hours for a todo, or ``None`` when it has none.

    Precedence (highest first): ``kind:action`` override, ``critical``
    override, ``irreversible`` override, ``kind`` override, built-in default.
    ``critical`` applies to a critical-severity L1 gate (e.g. a finding);
    ``irreversible`` applies when the producer flags the gate as irreversible.
    """
    kind = str(kind)
    overrides = _override_map()
    severity = str((context or {}).get("severity") or "") if isinstance(
        context, dict) else ""
    irreversible = _flag(context, "irreversible")

    candidates: list[str] = []
    if action:
        candidates.append(f"{kind}:{action}")
    if kind == "l1_gate" and severity == "critical":
        candidates.append("critical")
    if kind == "l1_gate" and irreversible:
        candidates.append("irreversible")
    candidates.append(kind)
    for candidate in candidates:
        if candidate in overrides:
            return overrides[candidate]

    if kind == "l1_gate" and severity == "critical":
        return CRITICAL_SLA_HOURS
    if kind == "l1_gate" and irreversible:
        return IRREVERSIBLE_SLA_HOURS
    return DEFAULT_SLA_HOURS.get(kind)


def due_at_for(created_at: str, kind: str, *, action: str | None = None,
               context: Any = None) -> str | None:
    """Derive a ``due_at`` from a creation stamp and the SLA policy."""
    hours = sla_hours(kind, action=action, context=context)
    if hours is None:
        return None
    start = _parse(created_at)
    if start is None:
        return None
    return (start + timedelta(hours=float(hours))).isoformat()


# --- read model -------------------------------------------------------------

_HUMAN_ACTION_KINDS = frozenset({"l1_gate", "l2_request", "l3_ops"})
_MAIN_LIST_KINDS = frozenset({"l1_gate", "l2_request"})
#: Issue-board / finding confirmation lives in its own inbox bucket (v1.87.7)
#: and is never part of the main decision list.
_BOARD_OBJECT_TYPES = frozenset({"finding", "finding_board"})


def _in_main_list(row: sqlite3.Row) -> bool:
    """Whether an open todo is delivered in the /inbox main decision list.

    v1.87.7: L4 notices are excluded from /inbox entirely, and board/finding
    confirmation cards live in the separate ``board`` bucket.
    """
    return (str(row["kind"]) in _MAIN_LIST_KINDS
            and str(row["object_type"]) not in _BOARD_OBJECT_TYPES)
_AGE_BUCKETS = (("<8h", 8.0), ("8-24h", 24.0), ("24-72h", 72.0))


def _rows(conn: sqlite3.Connection, *, since: str | None = None,
          until: str | None = None, task_id: str | None = None,
          kinds: list[str] | None = None) -> list[sqlite3.Row]:
    sql = "SELECT * FROM human_todos WHERE 1=1"
    params: list[Any] = []
    if task_id is not None:
        sql += " AND task_id=?"
        params.append(str(task_id))
    if kinds:
        normalized = [str(kind) for kind in kinds]
        sql += " AND kind IN (" + ",".join("?" for _ in normalized) + ")"
        params.extend(normalized)
    if since is not None:
        sql += " AND created_at>=?"
        params.append(str(since))
    if until is not None:
        sql += " AND created_at<?"
        params.append(str(until))
    sql += " ORDER BY created_at, id"
    return conn.execute(sql, params).fetchall()


def _age_hours(created_at: str, now: datetime) -> float:
    start = _parse(created_at)
    if start is None:
        return 0.0
    return max(0.0, (now - start).total_seconds() / 3600.0)


def _age_bucket(hours: float) -> str:
    for label, upper in _AGE_BUCKETS:
        if hours < upper:
            return label
    return ">=72h"


def _round(value: float, digits: int = 3) -> float:
    return round(float(value), digits)


def _latency_block(values: list[float]) -> dict:
    if not values:
        return {"count": 0, "avg_seconds": 0.0, "max_seconds": 0.0}
    return {
        "count": len(values),
        "avg_seconds": _round(sum(values) / len(values), 1),
        "max_seconds": _round(max(values), 1),
    }


def _terminal_reason(conn: sqlite3.Connection, row: sqlite3.Row) -> str | None:
    from . import human_todos

    return human_todos._terminal_reason(
        conn, str(row["object_type"]), str(row["object_id"]),
        row["task_id"])


def snapshot(conn: sqlite3.Connection, *, now: str | None = None,
             since: str | None = None, until: str | None = None,
             task_id: str | None = None,
             kinds: list[str] | None = None) -> dict:
    """Derive all H11 metrics from ``human_todos`` + audit.

    Pure read model: nothing is written. ``since``/``until`` filter the
    ``created_at`` window (inclusive start, exclusive end); ``task_id`` and
    ``kinds`` narrow the population.
    """
    stamp = now or now_iso()
    current = _parse(stamp) or datetime.now(timezone.utc)
    rows = _rows(conn, since=since, until=until, task_id=task_id, kinds=kinds)
    opened = [row for row in rows if str(row["state"]) == "open"]
    resolved = [row for row in rows if str(row["state"]) == "resolved"]

    by_kind: dict[str, int] = {}
    by_age = {label: 0 for label, _ in _AGE_BUCKETS}
    by_age[">=72h"] = 0
    ages: list[float] = []
    blocking = 0
    for row in opened:
        kind = str(row["kind"])
        by_kind[kind] = by_kind.get(kind, 0) + 1
        age = _age_hours(str(row["created_at"]), current)
        ages.append(age)
        by_age[_age_bucket(age)] += 1
        if bool(row["blocking"]):
            blocking += 1
    open_total = len(opened)

    # Duplicate rate: extra open todos for the same object (different actions).
    per_object: dict[tuple[str, str], int] = {}
    for row in opened:
        key = (str(row["object_type"]), str(row["object_id"]))
        per_object[key] = per_object.get(key, 0) + 1
    objects_with_multiple = sum(1 for count in per_object.values() if count > 1)
    extra_open = sum(count - 1 for count in per_object.values() if count > 1)

    # Transfer rate: platform-ops share of all human-action todos.
    l3_ops = sum(1 for row in rows if str(row["kind"]) == "l3_ops")
    human_actions = sum(1 for row in rows
                        if str(row["kind"]) in _HUMAN_ACTION_KINDS)

    # Decision latency: time from creation to resolution, by kind.
    latency_by_kind: dict[str, list[float]] = {}
    all_latency: list[float] = []
    for row in resolved:
        started, ended = _parse(row["created_at"]), _parse(row["resolved_at"])
        if started is None or ended is None:
            continue
        seconds = max(0.0, (ended - started).total_seconds())
        all_latency.append(seconds)
        latency_by_kind.setdefault(str(row["kind"]), []).append(seconds)

    # Autonomy: resolved without a human actor.
    autonomous = sum(
        1 for row in resolved
        if str(row["resolved_by"] or "") in ("", "system"))
    resolved_total = len(resolved)

    # Orphans: open todos whose object graph is terminal or missing.
    orphan_open = sum(1 for row in opened if _terminal_reason(conn, row) is not None)

    # Noise: L4 notices never enter /inbox (v1.87.7). ``l4_in_main`` counts
    # any L4 row that would be delivered in the main list; because /inbox
    # filters L4 out completely it is structurally 0. ``main_total`` mirrors
    # the delivered main decision list (L1/L2 minus the separate board bucket).
    l4_open = sum(1 for row in opened if str(row["kind"]) == "l4_notice")
    l4_in_main = sum(1 for row in opened
                     if str(row["kind"]) == "l4_notice" and _in_main_list(row))
    main_total = sum(1 for row in opened if _in_main_list(row))

    # SLA: computed overdue state; no state change.
    due_rows = [row for row in opened if row["due_at"]]
    overdue_rows = [row for row in due_rows
                    if (_parse(row["due_at"]) or current) < current]
    overdue_by_kind: dict[str, int] = {}
    for row in overdue_rows:
        kind = str(row["kind"])
        overdue_by_kind[kind] = overdue_by_kind.get(kind, 0) + 1

    return {
        "generated_at": stamp,
        "window": {"since": since, "until": until, "task_id": task_id},
        "open": {
            "total": open_total,
            "by_kind": by_kind,
            "blocking": blocking,
            "by_age_bucket": by_age,
            "avg_age_hours": _round(sum(ages) / len(ages), 1) if ages else 0.0,
            "max_age_hours": _round(max(ages), 1) if ages else 0.0,
        },
        "duplicate": {
            "objects_with_multiple": objects_with_multiple,
            "extra_open": extra_open,
            "rate": _round(extra_open / open_total) if open_total else 0.0,
        },
        "transfer": {
            "l3_ops": l3_ops,
            "human_actions": human_actions,
            "rate": _round(l3_ops / human_actions) if human_actions else 0.0,
        },
        "decision_latency": {
            "overall": _latency_block(all_latency),
            "by_kind": {kind: _latency_block(values)
                        for kind, values in sorted(latency_by_kind.items())},
        },
        "autonomy": {
            "resolved": resolved_total,
            "autonomous": autonomous,
            "human": resolved_total - autonomous,
            "rate": (_round(autonomous / resolved_total)
                     if resolved_total else 0.0),
        },
        "orphan": {
            "open": orphan_open,
            "total_open": open_total,
            "rate": _round(orphan_open / open_total) if open_total else 0.0,
        },
        "noise": {
            "l4_open_notices": l4_open,
            "l4_in_main": l4_in_main,
            "main_total": main_total,
            "rate": (_round(l4_in_main / (main_total + l4_in_main))
                     if (main_total + l4_in_main) else 0.0),
        },
        "sla": {
            "due": len(due_rows),
            "overdue": len(overdue_rows),
            "overdue_by_kind": overdue_by_kind,
            "rate": (_round(len(overdue_rows) / len(due_rows))
                     if due_rows else 0.0),
        },
    }


# --- noise report -----------------------------------------------------------


def _producer(row: sqlite3.Row) -> str:
    provenance = str(row["provenance"] or "")
    if provenance:
        return provenance
    source = str(row["source"] or "") if "source" in row.keys() else ""
    if source:
        return source
    context = jloads(row["context"], None)
    if isinstance(context, dict) and context.get("source"):
        return str(context["source"])
    return "unknown"


def _root_cause(row: sqlite3.Row) -> str:
    return f"{row['object_type']}:{row['action']}"


def noise_report(conn: sqlite3.Connection, *, now: str | None = None,
                 since: str | None = None, until: str | None = None,
                 task_id: str | None = None) -> dict:
    """Aggregate L4 notice producers/root causes into actionable counts.

    Only ``l4_notice`` todos are noise; L1/L2 decisions never appear here.
    Groups are sorted by volume so the largest producer is first.
    """
    stamp = now or now_iso()
    rows = _rows(conn, since=since, until=until, task_id=task_id,
                 kinds=["l4_notice"])
    by_producer: dict[str, dict] = {}
    by_cause: dict[str, dict] = {}
    open_total = 0
    for row in rows:
        is_open = str(row["state"]) == "open"
        if is_open:
            open_total += 1
        producer = _producer(row)
        cause = _root_cause(row)
        p = by_producer.setdefault(producer, {
            "producer": producer, "count": 0, "open": 0, "resolved": 0,
            "root_causes": {}, "sample_keys": []})
        p["count"] += 1
        p["open" if is_open else "resolved"] += 1
        p["root_causes"][cause] = p["root_causes"].get(cause, 0) + 1
        if len(p["sample_keys"]) < 5:
            p["sample_keys"].append(
                f"{row['object_type']}::{row['object_id']}::{row['action']}")
        c = by_cause.setdefault(cause, {
            "root_cause": cause, "count": 0, "open": 0, "resolved": 0,
            "producers": {}})
        c["count"] += 1
        c["open" if is_open else "resolved"] += 1
        c["producers"][producer] = c["producers"].get(producer, 0) + 1

    producers = sorted(by_producer.values(),
                       key=lambda item: (-item["count"], item["producer"]))
    causes = sorted(by_cause.values(),
                    key=lambda item: (-item["count"], item["root_cause"]))
    return {
        "generated_at": stamp,
        "total": len(rows),
        "open": open_total,
        "resolved": len(rows) - open_total,
        "by_producer": producers,
        "by_root_cause": causes,
    }


def open_ops(conn: sqlite3.Connection, *, task_id: str | None = None,
             limit: int = 50) -> list[dict]:
    """Open L3 platform-ops todos for the governance surface."""
    from .human_todos import _row_to_todo

    rows = _rows(conn, task_id=task_id, kinds=["l3_ops"])
    opened = [row for row in rows if str(row["state"]) == "open"]
    return [_row_to_todo(row).as_dict() for row in opened[:max(0, int(limit))]]


# --- scheduler SLA phase ----------------------------------------------------


def _reminded_today(conn: sqlite3.Connection, today: str) -> set[str]:
    try:
        rows = conn.execute(
            "SELECT payload_json FROM audit WHERE action='hitl.sla_overdue' "
            "AND created_at LIKE ?", (f"{today}%",)).fetchall()
    except sqlite3.OperationalError:  # pragma: no cover - audit absent
        return set()
    reminded: set[str] = set()
    for row in rows:
        payload = jloads(row["payload_json"], {})
        if isinstance(payload, dict) and payload.get("id"):
            reminded.add(str(payload["id"]))
    return reminded


def _sla_notice(conn: sqlite3.Connection, todo_ids: list[str],
                task_id: str | None, today: str,
                stamp: str) -> bool:
    """Create/refresh today's L4 reminder for a task; never auto-decides.

    One ``l4_notice`` per task per day, acknowledged through the normal ack
    path. A resolved notice from an earlier day is reopened with the new day's
    context; no L1/L2 todo is created.
    """
    if not task_id:
        return False
    from . import human_todos

    key = ("task", str(task_id), "acknowledge_notice")
    existing = human_todos.get(conn, key)
    reopen = False
    if existing is not None:
        previous = existing.context if isinstance(existing.context, dict) else {}
        reopen = (existing.state is human_todos.HumanTodoState.RESOLVED
                  and str(previous.get("date") or "") != today)
    context = {"date": today, "todo_ids": sorted(todo_ids)}
    human_todos.upsert(
        conn, key[0], key[1], key[2], "l4_notice",
        source="sla_overdue", blocking=False,
        title=f"SLA 提醒：{len(todo_ids)} 项人工待办已超时",
        context=context,
        expected_action="已阅该提醒；超时项仍需通过各自业务动作处理",
        provenance="hitl_metrics:sla", task_id=str(task_id),
        reopen=reopen, now=stamp)
    return True


def mark_overdue(conn: sqlite3.Connection, *, now: str | None = None) -> dict:
    """Compute overdue todos, emit one audit per todo per day, and remind.

    State, ``due_at`` and decisions are never changed. Each task with overdue
    todos also gets one ``l4_notice`` todo per day so the reminder is visible
    in the notice area;
    it never creates an L1/L2 decision and never auto-resolves anything.
    """
    from . import human_todos, ledger

    stamp = now or now_iso()
    current = _parse(stamp) or datetime.now(timezone.utc)
    today = stamp[:10]
    overdue = human_todos.list_open(conn, overdue=True, now=stamp)
    reminded = _reminded_today(conn, today)
    emitted = 0
    by_kind: dict[str, int] = {}
    by_task: dict[str, list[str]] = {}
    for todo in overdue:
        by_kind[todo.kind.value] = by_kind.get(todo.kind.value, 0) + 1
        if todo.task_id:
            by_task.setdefault(str(todo.task_id), []).append(str(todo.id))
        if str(todo.id) in reminded:
            continue
        due = _parse(todo.due_at) or current
        ledger.emit_audit(
            conn, role_slug=None, task_id=todo.task_id,
            action="hitl.sla_overdue",
            payload={
                "id": str(todo.id),
                "date": today,
                "kind": todo.kind.value,
                "object_type": todo.object_type,
                "object_id": todo.object_id,
                "action": todo.action,
                "due_at": todo.due_at,
                "overdue_hours": _round(
                    max(0.0, (current - due).total_seconds() / 3600.0), 2),
            },
            now=stamp)
        emitted += 1
    notices = 0
    for task_id, todo_ids in by_task.items():
        if _sla_notice(conn, todo_ids, task_id, today, stamp):
            notices += 1
    return {
        "overdue": len(overdue),
        "reminders": emitted,
        "notices": notices,
        "overdue_by_kind": by_kind,
    }
