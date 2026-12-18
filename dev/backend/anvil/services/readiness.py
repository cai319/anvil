"""Single readiness oracle for pending Slices (#469).

Persistent execution state stays minimal (``pending``/``running``/...).
Whether a pending Slice may be dispatched, and why not, is derived here from a
snapshot of the Work Item Graph instead of being stored or re-implemented by
each scheduler/read-model caller.

The pure seam is :func:`readiness` plus :func:`evaluate`: callers supply the
normalized units and the few external facts (role/runtime/budget occupancy);
the module derives dependencies, same-Lane predecessors and transitive failed
dependencies deterministically.

Blocked reasons (fixed vocabulary, matching spec #467):

``dependency`` / ``failed_dependency`` / ``lane_barrier`` / ``cycle_gate`` /
``retry_backoff`` / ``awaiting_human`` / ``role_busy`` / ``runtime_busy`` /
``budget``.

Lane = the Slice sequence of the same Logical Step across Cycles inside one
Loop. A later Cycle's Slice in the same Lane waits for its predecessor in the
Lane to be approved/skipped; a failed/retrying predecessor keeps the
``lane_barrier`` explicit instead of letting the next Cycle race ahead.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterable, Mapping

from .. import run_status
from ..status_vocab import STEP_DONE_STATUSES
from ..util import parse_utc

# ---- blocked reason vocabulary --------------------------------------------

DEPENDENCY = "dependency"
FAILED_DEPENDENCY = "failed_dependency"
LANE_BARRIER = "lane_barrier"
CYCLE_GATE = "cycle_gate"
RETRY_BACKOFF = "retry_backoff"
AWAITING_HUMAN = "awaiting_human"
ROLE_BUSY = "role_busy"
RUNTIME_BUSY = "runtime_busy"
BUDGET = "budget"

BLOCKED_REASONS: tuple[str, ...] = (
    DEPENDENCY, FAILED_DEPENDENCY, LANE_BARRIER, CYCLE_GATE,
    RETRY_BACKOFF, AWAITING_HUMAN, ROLE_BUSY, RUNTIME_BUSY, BUDGET,
)

FAILED_STATUSES = frozenset({"failed", "rejected"})


@dataclass(frozen=True)
class Ready:
    """The pending unit may be dispatched (subject to concurrency guards)."""

    def as_dict(self) -> dict:
        return {"state": "ready", "reason": None}


@dataclass(frozen=True)
class Blocked:
    """The pending unit must not be dispatched; ``reason`` is the vocabulary."""

    reason: str
    object_id: str | None = None
    detail: str = ""
    evidence: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "state": "blocked",
            "reason": self.reason,
            "object_id": self.object_id,
            "detail": self.detail,
            "evidence": dict(self.evidence),
        }


Readiness = Ready | Blocked


# ---- unit normalization ----------------------------------------------------


def _as_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            value = json.loads(text)
        except (TypeError, ValueError):
            return [text]
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if str(item or "").strip()]
    return []


def _int(value: object) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _authority_for(step: Mapping) -> str:
    value = str(step.get("decision_authority") or "").strip()
    if value in ("ai", "human", "joint"):
        return value
    if step.get("gate"):
        return "human"
    return "ai" if str(step.get("kind") or "task") == "decision" else "human"


def normalize_unit(step: Mapping) -> dict:
    """Normalize a workflow step/Slice row or dict into the readiness shape."""
    # Canonical Slice rows carry both ``slice_id`` (the physical id) and the
    # legacy ``step_id`` projection (the loop id for loop Slices), so the
    # Slice coordinate wins when present.
    step_id = str(step.get("slice_id") or step.get("step_id") or step.get("id")
                  or "").strip()
    return {
        "id": step_id,
        "status": str(step.get("status") or "pending"),
        "kind": str(step.get("kind") or "task"),
        "role": str(step.get("role_slug") or step.get("role") or ""),
        "depends_on": _as_list(step.get("depends_on")
                               if step.get("depends_on") is not None
                               else step.get("depends_on_json")),
        "cycle_id": (str(step.get("cycle_id"))
                     if step.get("cycle_id") else None),
        "cycle_key": (str(step.get("cycle_key"))
                      if step.get("cycle_key") else None),
        "loop_key": str(step.get("loop_item_id") or step.get("loop_id")
                        or step.get("loop_header_id") or step.get("loop_key")
                        or "").strip() or None,
        "logical_step_id": str(step.get("logical_step_id")
                               or step.get("body_step_id") or "").strip() or None,
        "slice_kind": str(step.get("slice_kind") or "plain"),
        "cycle_blocked_by": _as_list(
            step.get("cycle_blocked_by")
            if step.get("cycle_blocked_by") is not None
            else step.get("cycle_blocked_by_json")),
        "recovery_count": _int(step.get("recovery_count")),
        "failure_reason": (str(step.get("failure_reason"))
                           if step.get("failure_reason") else None),
        "next_retry_at": (str(step.get("next_retry_at"))
                          if step.get("next_retry_at") else None),
        "awaiting_human": bool(step.get("awaiting_human")) or (
            str(step.get("kind") or "task") == "decision"
            and _authority_for(step) == "human"),
    }


# ---- graph construction ----------------------------------------------------


def _is_loop_slice(unit: Mapping) -> bool:
    if str(unit.get("slice_kind") or "") == "loop_header":
        return False
    return (
        unit.get("slice_kind") in ("loop_body", "loop_slice")
        or bool(unit.get("loop_key"))
    )


def lane_predecessors(units: Iterable[Mapping],
                      cycle_order: Iterable[str] | None = None) -> dict[str, str]:
    """Map each Loop Slice id to its same-Lane predecessor id.

    Cycles are ordered by ``cycle_order`` when supplied (canonical ``cycles``
    table insertion order), otherwise by first appearance in the unit list,
    which is the declaration order for expanded loop rows and canonical Slice
    reads.
    """
    ordered = [normalize_unit(unit) for unit in units]
    rank: dict[str, int] = {}
    for position, key in enumerate(cycle_order or ()):
        rank[str(key)] = position
    fallback_rank: dict[tuple[str, str], int] = {}
    groups: dict[tuple[str, str], list[tuple[int, int, str]]] = {}
    for index, unit in enumerate(ordered):
        if not _is_loop_slice(unit):
            continue
        loop_key = unit.get("loop_key")
        logical = unit.get("logical_step_id")
        cycle_key = unit.get("cycle_key") or unit.get("cycle_id")
        if not (loop_key and logical and cycle_key):
            continue
        cycle_key = str(cycle_key)
        if cycle_key in rank:
            cycle_rank = rank[cycle_key]
        else:
            group_cycle_key = (str(loop_key), cycle_key)
            if group_cycle_key not in fallback_rank:
                fallback_rank[group_cycle_key] = len(fallback_rank)
            cycle_rank = fallback_rank[group_cycle_key]
        groups.setdefault((str(loop_key), str(logical)), []).append(
            (cycle_rank, index, str(unit["id"])))
    predecessors: dict[str, str] = {}
    for members in groups.values():
        members.sort()
        for position in range(1, len(members)):
            predecessors[members[position][2]] = members[position - 1][2]
    return predecessors


def _cycle_members(units: list[dict]) -> dict[str, list[str]]:
    members: dict[str, list[str]] = {}
    for unit in units:
        cycle_id = unit.get("cycle_id")
        if cycle_id:
            members.setdefault(str(cycle_id), []).append(str(unit["id"]))
    return members


def _graph(units: list[dict], cycle_order: Iterable[str] | None = None, *,
           lane_pred_override: Mapping[str, str] | None = None,
           include_lane: bool = True
           ) -> tuple[dict[str, dict], dict[str, list[str]], dict[str, str]]:
    by_id = {str(unit["id"]): unit for unit in units}
    if lane_pred_override is not None:
        lane_pred = {
            str(target): str(source)
            for target, source in lane_pred_override.items()
            if str(target) in by_id and str(source) in by_id
            and str(target) != str(source)
        }
    else:
        lane_pred = lane_predecessors(units, cycle_order=cycle_order)
    cycle_members = _cycle_members(units)
    edges: dict[str, list[str]] = {}
    for unit in units:
        sid = str(unit["id"])
        deps: list[str] = []
        for dep in unit.get("depends_on") or []:
            dep = str(dep)
            if dep in by_id and dep != sid and dep not in deps:
                deps.append(dep)
        for cycle_id in unit.get("cycle_blocked_by") or []:
            for member in cycle_members.get(str(cycle_id), []):
                if member != sid and member not in deps:
                    deps.append(member)
        if include_lane:
            pred = lane_pred.get(sid)
            if pred and pred != sid and pred not in deps:
                deps.append(pred)
        edges[sid] = deps
    return by_id, edges, lane_pred


def _is_done(status: str) -> bool:
    return str(status or "pending") in STEP_DONE_STATUSES


def _failed_like(unit: Mapping | None) -> bool:
    if unit is None:
        return False
    status = str(unit.get("status") or "pending")
    if status in FAILED_STATUSES:
        return True
    if status == "pending" and unit.get("failure_reason") and (
            unit.get("recovery_count") or unit.get("next_retry_at")):
        return True
    return False


def _failed_ancestors(start: str, by_id: dict[str, dict],
                      edges: dict[str, list[str]]) -> dict[str, list[str]]:
    """Return failed dependency id -> shortest path from ``start``."""
    from collections import deque

    queue = deque([(start, [start])])
    visited = {start}
    found: dict[str, list[str]] = {}
    while queue:
        node, path = queue.popleft()
        for dep in edges.get(node, []):
            if dep in visited:
                continue
            visited.add(dep)
            next_path = path + [dep]
            if _failed_like(by_id.get(dep)):
                found.setdefault(dep, next_path)
            queue.append((dep, next_path))
    return found


# ---- pure readiness --------------------------------------------------------


def readiness(unit: Mapping, facts: Mapping | None = None) -> Readiness | None:
    """Derive ``Ready | Blocked(reason)`` for one normalized pending unit.

    Returns ``None`` for non-pending units (they are not dispatch candidates).
    ``facts`` accepts ``by_id``, ``edges``, ``lane_pred``, ``now``,
    ``role_busy``, ``runtime_busy``, ``budget_blocked`` and
    ``awaiting_human`` (ids). :func:`evaluate` builds these facts once for a
    whole workflow snapshot.
    """
    if str(unit.get("status") or "pending") != "pending":
        return None
    unit = normalize_unit(unit)
    facts = facts or {}
    sid = str(unit["id"])
    by_id: dict[str, dict] = facts.get("by_id") or {sid: dict(unit)}
    edges = facts.get("edges") or {}
    lane_pred = facts.get("lane_pred") or {}
    now_dt = facts.get("now") or datetime.now(timezone.utc)
    if isinstance(now_dt, str):
        now_dt = parse_utc(now_dt) or datetime.now(timezone.utc)

    # 1) A retry that is waiting for its backoff window cannot be dispatched.
    next_retry = parse_utc(unit.get("next_retry_at"))
    if next_retry is not None and next_retry > now_dt:
        return Blocked(
            RETRY_BACKOFF, object_id=sid,
            detail=f"next_retry_at={unit.get('next_retry_at')}",
            evidence={
                "next_retry_at": unit.get("next_retry_at"),
                "attempt": int(unit.get("recovery_count") or 0),
            })

    direct_deps = [str(dep) for dep in unit.get("depends_on") or []]
    if lane_pred.get(sid):
        lane_id = lane_pred[sid]
    else:
        lane_id = None

    # 2) Explicit/cycle dependencies already failed or are recovering.
    direct_failed = [dep for dep in direct_deps
                     if _failed_like(by_id.get(dep))]
    if direct_failed:
        primary = sorted(direct_failed)[0]
        return Blocked(
            FAILED_DEPENDENCY, object_id=primary,
            detail=f"dependency={primary}:{by_id[primary]['status']}",
            evidence={"failed_dependencies": sorted(direct_failed)})

    # 3) Same-Lane predecessor barrier (failed/retrying or simply not done).
    if lane_id:
        pred = by_id.get(lane_id)
        pred_status = str((pred or {}).get("status") or "pending")
        if not _is_done(pred_status):
            detail_status = pred_status
            evidence = {
                "lane_predecessor": lane_id,
                "predecessor_status": pred_status,
                "cycle_key": unit.get("cycle_key"),
                "logical_step_id": unit.get("logical_step_id"),
            }
            if pred and _failed_like(pred):
                evidence["predecessor_failure_reason"] = pred.get(
                    "failure_reason")
                evidence["predecessor_retrying"] = pred_status == "pending"
            return Blocked(
                LANE_BARRIER, object_id=lane_id,
                detail=(
                    f"lane_predecessor={lane_id}:{detail_status}"
                    if not _failed_like(pred) else
                    f"lane_predecessor={lane_id}:{detail_status}"
                    f":recovering"),
                evidence=evidence)

    # 4) Cycle-level blocked_by gate (canonical Slices).
    cycle_blockers = [str(dep) for dep in unit.get("cycle_blocked_by") or []]
    if cycle_blockers:
        cycle_members = facts.get("cycle_members") or {}
        pending_cycle_members: list[str] = []
        for cycle_id in cycle_blockers:
            for member in cycle_members.get(cycle_id, []):
                member_unit = by_id.get(member)
                if member == sid or member_unit is None:
                    continue
                if _failed_like(member_unit):
                    return Blocked(
                        FAILED_DEPENDENCY, object_id=member,
                        detail=f"cycle_blocked_by={cycle_id}",
                        evidence={"failed_dependencies": [member],
                                  "cycle_blocked_by": cycle_id})
                if not _is_done(member_unit.get("status")):
                    pending_cycle_members.append(member)
        if pending_cycle_members:
            return Blocked(
                CYCLE_GATE, object_id=cycle_blockers[0],
                detail=f"cycle_blocked_by={cycle_blockers[0]}",
                evidence={"pending_members": sorted(pending_cycle_members),
                          "cycle_blocked_by": cycle_blockers})

    # 5) Transitive failed dependency (e.g. downstream of a failed Lane Slice).
    failed = _failed_ancestors(sid, by_id, edges)
    if failed:
        failed_ids = sorted(failed)
        primary = failed_ids[0]
        return Blocked(
            FAILED_DEPENDENCY, object_id=primary,
            detail=f"failed_dependency={primary}",
            evidence={
                "failed_dependencies": failed_ids,
                "dependency_path": failed[primary],
            })

    # 6) Ordinary not-yet-done dependency.
    for dep in direct_deps:
        dep_unit = by_id.get(dep)
        if dep_unit is None:
            return Blocked(
                DEPENDENCY, object_id=dep,
                detail=f"dependency_missing={dep}",
                evidence={"dependency": dep, "missing": True})
        if not _is_done(dep_unit.get("status")):
            return Blocked(
                DEPENDENCY, object_id=dep,
                detail=f"dependency={dep}:{dep_unit.get('status')}",
                evidence={"dependency": dep,
                          "status": dep_unit.get("status")})

    # 7) Human authority decision waits for a human gate.
    awaiting = facts.get("awaiting_human")
    if unit.get("awaiting_human") or (
            awaiting is not None and sid in set(awaiting)):
        return Blocked(
            AWAITING_HUMAN, object_id=sid,
            detail="human_authority_decision=awaiting_human",
            evidence={"kind": unit.get("kind")})

    # 8) Resource / runtime / budget guards.
    role = str(unit.get("role") or "")
    role_busy = facts.get("role_busy") or set()
    if role and role in set(role_busy):
        return Blocked(
            ROLE_BUSY, object_id=role,
            detail=f"role_busy={role}",
            evidence={"role": role})
    runtime_busy = facts.get("runtime_busy") or set()
    if role and (role in set(runtime_busy) or "*" in set(runtime_busy)):
        return Blocked(
            RUNTIME_BUSY, object_id=role,
            detail=f"runtime_busy={role}",
            evidence={"role": role})
    budget_blocked = facts.get("budget_blocked") or set()
    if sid in set(budget_blocked):
        return Blocked(
            BUDGET, object_id=sid, detail="budget_exhausted",
            evidence={"slice_id": sid})

    return Ready()


def _apply_explicit_graph(normalized: list[dict],
                          graph: Mapping | None) -> dict[str, str] | None:
    """Fold materialized ``work_item_edges`` into normalized readiness units.

    Returns the explicit Lane predecessor map when the graph is present so the
    oracle does not fall back to inferring Lane order from JSON/coordinates.
    Returns ``None`` for legacy snapshots without explicit edges.
    """
    if not graph or not graph.get("available"):
        return None
    dependencies = graph.get("dependencies") or {}
    cycle_blocked = graph.get("cycle_blocked_by") or {}
    for unit in normalized:
        sid = str(unit["id"])
        # Explicit edges are authoritative: stale JSON/coordinate metadata is
        # replaced rather than merged.
        unit["depends_on"] = [
            str(dep) for dep in dependencies.get(sid, [])
            if str(dep) != sid
        ]
        unit["cycle_blocked_by"] = [
            str(item) for item in cycle_blocked.get(sid, [])
        ]
    lane = graph.get("lane_predecessors") or {}
    return {str(target): str(source) for target, source in lane.items()}


def evaluate(units: Iterable[Mapping], *,
             now: datetime | str | None = None,
             cycle_order: Iterable[str] | None = None,
             role_busy: Iterable[str] | None = None,
             runtime_busy: Iterable[str] | None = None,
             budget_blocked: Iterable[str] | None = None,
             awaiting_human: Iterable[str] | None = None,
             graph: Mapping | None = None,
             ) -> dict[str, Readiness]:
    """Evaluate readiness for every pending unit in a graph snapshot."""
    normalized = [normalize_unit(unit) for unit in units]
    lane_override = _apply_explicit_graph(normalized, graph)
    by_id, edges, lane_pred = _graph(
        normalized, cycle_order=cycle_order,
        lane_pred_override=lane_override)
    if now is None:
        now_dt = datetime.now(timezone.utc)
    elif isinstance(now, str):
        now_dt = parse_utc(now) or datetime.now(timezone.utc)
    else:
        now_dt = now
    facts = {
        "by_id": by_id,
        "edges": edges,
        "lane_pred": lane_pred,
        "cycle_members": _cycle_members(normalized),
        "now": now_dt,
        "role_busy": set(role_busy or ()),
        "runtime_busy": set(runtime_busy or ()),
        "budget_blocked": set(budget_blocked or ()),
        "awaiting_human": set(awaiting_human or ()),
    }
    out: dict[str, Readiness] = {}
    for unit in normalized:
        if unit["status"] != "pending":
            continue
        result = readiness(unit, facts)
        if result is not None:
            out[unit["id"]] = result
    return out


# ---- DB-backed workflow snapshot loader -----------------------------------


_STEP_COLUMNS = (
    "step_id, title, role_slug, status, kind, gate, decision_authority, "
    "slice_kind, cycle_key, loop_id, loop_header_id, body_step_id, "
    "depends_on_json, recovery_count, failure_reason, next_retry_at"
)


def load_step_units(conn: sqlite3.Connection, workflow_id: str) -> list[dict]:
    """Load executable step/Slice units in execution order.

    Canonical ``workflow_slices`` rows win; legacy ``workflow_steps`` rows are
    only used when they have no canonical Slice projection yet. Split Plan Loop
    Slices therefore appear in closure cleanup and reopen exactly like flat
    steps.
    """
    from . import canonical_steps

    rows = canonical_steps.load_step_rows(conn, workflow_id)
    units: list[dict] = []
    for data in rows:
        if str(data.get("slice_kind") or "") == "loop_header":
            continue
        sid = str(data.get("slice_id") or data.get("step_id") or "")
        if not sid:
            continue
        depends = data.get("depends_on")
        if depends is None:
            depends = data.get("depends_on_json")
        units.append({
            "id": sid,
            "step_id": sid,
            "slice_id": sid,
            "status": str(data.get("status") or "pending"),
            "kind": str(data.get("kind") or "task"),
            "role": str(data.get("role_slug") or ""),
            "role_slug": str(data.get("role_slug") or ""),
            "gate": bool(data.get("gate")),
            "decision_authority": data.get("decision_authority"),
            "slice_kind": str(data.get("slice_kind") or "plain"),
            "cycle_id": data.get("cycle_id"),
            "cycle_key": data.get("cycle_key"),
            "loop_id": data.get("loop_id"),
            "loop_header_id": data.get("loop_header_id"),
            "loop_item_id": data.get("loop_id") or data.get("loop_item_id"),
            "body_step_id": data.get("body_step_id"),
            "logical_step_id": data.get("logical_step_id"),
            "depends_on": _as_list(depends),
            "cycle_blocked_by": _as_list(
                data.get("cycle_blocked_by")
                if data.get("cycle_blocked_by") is not None
                else data.get("cycle_blocked_by_json")),
            "recovery_count": _int(data.get("recovery_count")),
            "failure_reason": data.get("failure_reason"),
            "next_retry_at": data.get("next_retry_at"),
        })
    return units


def active_busy_roles(conn: sqlite3.Connection,
                      role_slugs: Iterable[str]) -> set[str]:
    roles = sorted({str(role) for role in role_slugs if str(role or "").strip()})
    if not roles:
        return set()
    marks = ",".join("?" for _ in roles)
    rows = conn.execute(
        f"SELECT DISTINCT role_slug FROM runs WHERE role_slug IN ({marks}) "
        f"AND status IN ({run_status.sql_placeholders(run_status.EXECUTING_RUN_STATUSES)})",
        (*roles, *run_status.EXECUTING_RUN_STATUSES)).fetchall()
    return {str(row["role_slug"]) for row in rows}


_SLICE_UNIT_COLUMNS = (
    "slice_id, step_id, logical_step_id, cycle_id, cycle_key, loop_item_id, "
    "slice_kind, slice_index, is_entry_slice, title, role_slug, status, "
    "kind, gate, decision_authority, depends_on_json, "
    "cycle_blocked_by_json, recovery_count, failure_reason, next_retry_at"
)


def load_slice_units(conn: sqlite3.Connection,
                     workflow_id: str) -> list[dict]:
    """Load canonical Slice rows as normalized readiness units.

    ``workflow_slices`` is the single execution fact table (#474); readiness
    derives from this snapshot whenever Slice rows exist.
    """
    try:
        rows = conn.execute(
            f"SELECT {_SLICE_UNIT_COLUMNS} FROM workflow_slices "
            "WHERE workflow_id=? ORDER BY rowid", (workflow_id,)).fetchall()
    except sqlite3.OperationalError:
        return []
    units: list[dict] = []
    for row in rows:
        data = dict(row)
        if str(data.get("slice_kind") or "") == "loop_header":
            continue
        units.append(data)
    return units


def _busy_role_occupancy(conn: sqlite3.Connection, units: list[dict], *,
                         include_active_runs: bool) -> set[str]:
    role_busy: set[str] = set()
    for unit in units:
        if unit["status"] in ("running", "submitted") and unit["role"]:
            role_busy.add(unit["role"])
    if include_active_runs:
        role_busy |= active_busy_roles(
            conn, {unit["role"] for unit in units})
    return role_busy


def awaiting_human_ids(conn: sqlite3.Connection, workflow_id: str,
                       units: Iterable[Mapping]) -> set[str]:
    """Pending unit ids blocked by a human wait (unit authority + Wait Catalog)."""
    normalized = [normalize_unit(unit) for unit in units]
    ids = {str(unit["id"]) for unit in normalized if unit.get("awaiting_human")}
    pending_ids = [str(unit["id"]) for unit in normalized
                   if str(unit.get("status") or "pending") == "pending"]
    from . import wait_catalog

    ids |= wait_catalog.awaiting_human_step_ids(
        conn, workflow_id, pending_ids)
    return ids


def _explicit_graph(conn: sqlite3.Connection, workflow_id: str
                    ) -> Mapping | None:
    """Explicit Work Item Graph for a workflow, or None when unavailable."""
    try:
        from . import work_item_graph
        return work_item_graph.load_graph(conn, workflow_id)
    except Exception:  # noqa: BLE001 - legacy DBs may predate the table
        return None


def workflow_readiness(conn: sqlite3.Connection, workflow_id: str, *,
                       steps: Iterable[Mapping] | None = None,
                       now: datetime | str | None = None,
                       include_active_runs: bool = True
                       ) -> dict[str, Readiness]:
    """Evaluate readiness for every pending work unit of a workflow.

    Canonical ``workflow_slices`` rows are the single execution fact source.
    Only legacy databases with no Slice rows fall back to ``workflow_steps``.
    """
    canonical = load_slice_units(conn, workflow_id)
    if canonical:
        return slice_readiness(
            conn, workflow_id, canonical, now=now,
            include_active_runs=include_active_runs)
    source = list(steps) if steps is not None else load_step_units(
        conn, workflow_id)
    normalized = [normalize_unit(step) for step in source]
    role_busy = _busy_role_occupancy(
        conn, normalized, include_active_runs=include_active_runs)
    return evaluate(
        normalized, now=now, role_busy=role_busy,
        awaiting_human=awaiting_human_ids(conn, workflow_id, normalized),
        graph=_explicit_graph(conn, workflow_id))


def load_cycle_order(conn: sqlite3.Connection, workflow_id: str) -> list[str]:
    """Cycle order for Lane sequencing: canonical insertion order first."""
    try:
        rows = conn.execute(
            "SELECT cycle_key FROM cycles WHERE workflow_id=? ORDER BY rowid",
            (workflow_id,)).fetchall()
    except sqlite3.OperationalError:
        rows = []
    order = [str(row["cycle_key"]) for row in rows
             if str(row["cycle_key"] or "").strip()]
    if order:
        return order
    try:
        rows = conn.execute(
            "SELECT cycle_key FROM workflow_slices WHERE workflow_id=? "
            "AND cycle_key IS NOT NULL GROUP BY cycle_key ORDER BY MIN(rowid)",
            (workflow_id,)).fetchall()
    except sqlite3.OperationalError:
        return []
    return [str(row["cycle_key"]) for row in rows
            if str(row["cycle_key"] or "").strip()]


def slice_readiness(conn: sqlite3.Connection, workflow_id: str,
                    slices: Iterable[Mapping], *,
                    now: datetime | str | None = None,
                    include_active_runs: bool = True
                    ) -> dict[str, Readiness]:
    """Evaluate readiness for canonical Slice read-model rows."""
    rows = [dict(row) for row in slices]
    units = [normalize_unit(row) for row in rows]
    role_busy = _busy_role_occupancy(
        conn, units, include_active_runs=include_active_runs)
    return evaluate(
        units, now=now, cycle_order=load_cycle_order(conn, workflow_id),
        role_busy=role_busy,
        awaiting_human=awaiting_human_ids(conn, workflow_id, units),
        graph=_explicit_graph(conn, workflow_id))


def workflow_slice_readiness(
        conn: sqlite3.Connection, workflow_id: str,
        slices: Iterable[Mapping], *, now: datetime | str | None = None
) -> dict[str, Readiness]:
    """Readiness for Slice rows, derived from the full canonical Slice graph.

    ``workflow_steps`` is only a fallback for legacy databases without any
    canonical Slice rows. A caller passing a paginated subset still gets
    dependency/Lane-accurate verdicts because the oracle loads the whole
    workflow Slice snapshot.
    """
    rows = [dict(row) for row in slices]
    full = load_slice_units(conn, workflow_id)
    verdicts = (slice_readiness(conn, workflow_id, full, now=now)
                if full else workflow_readiness(conn, workflow_id, now=now))
    return {
        str(row.get("slice_id") or row.get("step_id")): verdicts[key]
        for row in rows
        for key in (str(row.get("slice_id") or row.get("step_id")),)
        if key in verdicts
    }


def downstream_ids(units: Iterable[Mapping], roots: Iterable[str], *,
                   cycle_order: Iterable[str] | None = None,
                   graph: Mapping | None = None,
                   include_lane: bool = True) -> list[str]:
    """Return every unit reachable downstream of ``roots`` (BFS order).

    Edges include explicit ``depends_on``, ``cycle_blocked_by`` and, when
    ``include_lane`` is true, same-Lane predecessor edges. Callers that own
    failure-closure cleanup pass ``include_lane=False``: a Lane edge is a
    scheduling barrier across Cycles, not proof that an independent later
    Cycle is unreachable when an earlier Cycle fails.
    """
    normalized = [normalize_unit(unit) for unit in units]
    lane_override = _apply_explicit_graph(normalized, graph)
    by_id, edges, _lane = _graph(
        normalized, cycle_order=cycle_order,
        lane_pred_override=lane_override, include_lane=include_lane)
    reverse: dict[str, list[str]] = {sid: [] for sid in by_id}
    for sid, deps in edges.items():
        for dep in deps:
            if dep in reverse and sid not in reverse[dep]:
                reverse[dep].append(sid)
    from collections import deque

    queue = deque(str(root) for root in roots if str(root) in by_id)
    seen = set(queue)
    out: list[str] = []
    while queue:
        node = queue.popleft()
        for child in reverse.get(node, []):
            if child in seen:
                continue
            seen.add(child)
            queue.append(child)
            out.append(child)
    return out


def annotate_steps(steps: list[dict], results: Mapping[str, Readiness]
                   ) -> None:
    """Attach ``ready`` / ``blocked_reason`` / ``blocked`` to step payloads."""
    for step in steps:
        step_id = str(step.get("slice_id") or step.get("step_id") or "")
        if str(step.get("status") or "pending") != "pending":
            step.setdefault("ready", False)
            step.setdefault("blocked_reason", None)
            step.setdefault("blocked", None)
            continue
        result = results.get(step_id)
        if result is None:
            step["ready"] = True
            step["blocked_reason"] = None
            step["blocked"] = None
        else:
            step["ready"] = isinstance(result, Ready)
            step["blocked_reason"] = (
                None if isinstance(result, Ready) else result.reason)
            step["blocked"] = (
                None if isinstance(result, Ready) else result.as_dict())


__all__ = [
    "AWAITING_HUMAN", "BLOCKED_REASONS", "BUDGET", "Blocked",
    "CYCLE_GATE", "DEPENDENCY", "FAILED_DEPENDENCY", "FAILED_STATUSES",
    "LANE_BARRIER", "RETRY_BACKOFF", "ROLE_BUSY", "RUNTIME_BUSY", "Ready",
    "Readiness", "active_busy_roles", "annotate_steps", "awaiting_human_ids",
    "downstream_ids", "evaluate", "lane_predecessors", "load_cycle_order",
    "load_slice_units", "load_step_units",
    "normalize_unit", "readiness", "slice_readiness", "workflow_readiness",
    "workflow_slice_readiness",
]
