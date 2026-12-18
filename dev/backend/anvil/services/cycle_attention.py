"""Cycle attention and derived concurrency facts (#497).

Turns existing Slice facts (status, readiness/``Blocked(reason)``, rework
metadata and the explicit Cycle/Lane graph) into a read-only prose-free view:
which Cycles need human attention, why, which failed predecessor blocks a Lane
queued Cycle, and whether the Loop can actually run Cycles concurrently.

Nothing here persists state or changes scheduling semantics; the read models
call these pure helpers once per workflow snapshot so there is no N+1 query
growth.
"""
from __future__ import annotations

from typing import Iterable

from ..util import parse_utc

FAILED_STATUSES = frozenset({"failed", "rejected"})

ATTENTION_KIND_ORDER: tuple[str, ...] = (
    "failed", "retrying", "lane_queued", "rework", "active",
)

LANE_QUEUE_REASONS = frozenset({"lane_barrier", "failed_dependency"})


def _dict(value: object) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            import json
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _evidence(row: dict) -> dict:
    return _dict(_dict(row.get("blocked")).get("evidence"))


def _predecessor_id(row: dict) -> str | None:
    blocked = _dict(row.get("blocked"))
    evidence = _evidence(row)
    candidates = [
        blocked.get("object_id"),
        blocked.get("objectId"),
        evidence.get("lane_predecessor"),
        (evidence.get("failed_dependencies") or [None])[0]
        if isinstance(evidence.get("failed_dependencies"), list) else None,
        evidence.get("dependency"),
    ]
    for value in candidates:
        text = str(value or "").strip()
        if text:
            return text
    return None


def slice_failure_state(row: dict) -> str | None:
    """``failed`` for terminal failures, ``retrying`` for pending backoff."""
    status = str(row.get("status") or "pending")
    if status in FAILED_STATUSES:
        return "failed"
    if status == "pending":
        if str(row.get("blocked_reason") or "") == "retry_backoff":
            return "retrying"
        failure_reason = row.get("failure_reason")
        recovery_count = int(row.get("recovery_count") or 0)
        next_retry_at = row.get("next_retry_at")
        if failure_reason and (recovery_count > 0 or next_retry_at):
            return "retrying"
    return None


def failed_like(row: dict | None) -> bool:
    return row is not None and slice_failure_state(row) is not None


def _retry_time(value: object) -> str | None:
    text = str(value or "").strip()
    return text or None


def _earliest_retry(values: Iterable[object]) -> str | None:
    items = [text for text in (_retry_time(value) for value in values) if text]
    if not items:
        return None

    def key(value: str) -> float:
        parsed = parse_utc(value)
        return parsed.timestamp() if parsed is not None else float("inf")

    return min(items, key=key)


def _placeholder(slice_id: str) -> dict:
    return {"slice_id": slice_id, "status": None, "cycle_key": None,
            "logical_step_id": None, "failure_reason": None,
            "next_retry_at": None}


def _resolve_failed_source(item: dict, by_id: dict[str, dict]) -> dict | None:
    """Follow the direct blocked predecessor chain to a failed/retrying Slice."""
    direct_id = _predecessor_id(item)
    direct = by_id.get(direct_id) if direct_id else None
    if failed_like(direct):
        return direct
    seen: set[str] = {str(item.get("slice_id") or "")}
    current = direct
    current_id = direct_id
    while current is not None and current_id and current_id not in seen:
        seen.add(current_id)
        if failed_like(current):
            return current
        if str(current.get("status") or "") != "pending":
            return None
        reason = str(current.get("blocked_reason") or "")
        if reason not in LANE_QUEUE_REASONS:
            return None
        next_id = _predecessor_id(current)
        if not next_id:
            return None
        next_row = by_id.get(next_id)
        if next_row is None:
            if reason == "failed_dependency":
                return _placeholder(next_id)
            return None
        current = next_row
        current_id = next_id
    return None


def _lane_queue_entry(item: dict, by_id: dict[str, dict]) -> dict | None:
    if str(item.get("status") or "pending") != "pending":
        return None
    reason = str(item.get("blocked_reason") or "")
    if reason not in LANE_QUEUE_REASONS:
        return None
    loop_id = item.get("loop_item_id") or item.get("loop_id")
    if not loop_id:
        return None
    direct_id = _predecessor_id(item)
    direct = by_id.get(direct_id) if direct_id else None
    failed = _resolve_failed_source(item, by_id)
    if failed is None:
        # A failed_dependency verdict always names a failed ancestor, even if a
        # legacy snapshot lost the predecessor row.
        if reason == "failed_dependency" and direct_id:
            failed = _placeholder(direct_id)
        else:
            return None
    item_cycle = str(item.get("cycle_key") or "")
    failed_cycle = str(failed.get("cycle_key") or "")
    direct_cycle = str(direct.get("cycle_key") or "") if direct else ""
    if item_cycle and failed_cycle and item_cycle == failed_cycle:
        # Same-Cycle downstream of a failure is part of that failed Cycle, not
        # a later Cycle queued in the Lane.
        return None
    evidence = _evidence(item)
    failed_status = failed.get("status")
    if failed_status is None:
        failed_status = evidence.get("predecessor_status")
    return {
        "slice_id": str(item.get("slice_id") or item.get("step_id") or ""),
        "logical_step_id": item.get("logical_step_id"),
        "reason": reason,
        "direct_slice_id": direct_id,
        "direct_cycle_key": direct.get("cycle_key") if direct else None,
        "direct_logical_step_id": direct.get("logical_step_id") if direct else None,
        "direct_status": direct.get("status") if direct else None,
        "failed_slice_id": (
            str(failed.get("slice_id") or "") or None),
        "failed_cycle_key": failed.get("cycle_key"),
        "failed_logical_step_id": failed.get("logical_step_id"),
        "failed_status": failed_status,
        "failed_failure_reason": failed.get("failure_reason"),
        "failed_next_retry_at": failed.get("next_retry_at"),
        "failed_retrying": (
            failed_like(failed)
            and str(failed.get("status") or "") == "pending"
        ) or bool(evidence.get("predecessor_retrying")),
    }


def annotate_slice_attention(
    items: list[dict],
    *,
    context_by_id: dict[str, dict] | None = None,
) -> None:
    """Attach failure/attention/predecessor annotations to Slice dicts in place.

    ``items`` must already carry readiness fields (``ready``,
    ``blocked_reason``, ``blocked``) and failure/rework metadata.
    ``context_by_id`` is the full-workflow Slice snapshot when ``items`` is a
    filtered/paginated page, so Lane predecessor chains still resolve.
    """
    by_id = dict(context_by_id or {})
    for item in items:
        key = str(item.get("slice_id") or item.get("step_id") or "")
        if key:
            by_id[key] = item
    for item in items:
        failure_state = slice_failure_state(item)
        entry = _lane_queue_entry(item, by_id)
        if failure_state == "failed":
            attention_kind = "failed"
        elif failure_state == "retrying":
            attention_kind = "retrying"
        elif entry is not None:
            attention_kind = "lane_queued"
        else:
            attention_kind = None
        item["failure_state"] = failure_state
        item["attention_kind"] = attention_kind
        item["blocked_predecessor"] = entry


def _dedup_predecessors(entries: Iterable[dict]) -> list[dict]:
    seen: set[tuple] = set()
    out: list[dict] = []
    for entry in entries:
        key = (
            entry.get("slice_id"), entry.get("reason"),
            entry.get("direct_slice_id"), entry.get("failed_slice_id"),
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(entry)
    return out


def cycle_metrics(items: list[dict], *, cycle_rework: bool = False) -> dict:
    """Derive attention/count facts for one Cycle from annotated Slice dicts."""
    failed = [item for item in items
              if item.get("failure_state") == "failed"]
    retrying = [item for item in items
                if item.get("failure_state") == "retrying"]
    lane_entries = [
        item["blocked_predecessor"] for item in items
        if item.get("blocked_predecessor")
    ]
    rework = [
        item for item in items
        if item.get("rework_in_progress") is True
    ]
    active = [
        item for item in items
        if str(item.get("status") or "") in ("running", "submitted")
    ]
    ready = [
        item for item in items
        if str(item.get("status") or "") == "pending"
        and item.get("ready") is True
    ]
    states: list[str] = []
    if failed:
        states.append("failed")
    if retrying:
        states.append("retrying")
    if lane_entries:
        states.append("lane_queued")
    if rework or cycle_rework:
        states.append("rework")
    if active:
        states.append("active")
    kind = next(
        (state for state in ATTENTION_KIND_ORDER if state in states), None)
    next_retry_at = _earliest_retry(
        item.get("next_retry_at") for item in retrying)
    return {
        "attention": bool(states),
        "attention_kind": kind,
        "attention_states": states,
        "active": bool(active),
        "failed": bool(failed),
        "retrying": bool(retrying),
        "lane_queued": bool(lane_entries),
        "failed_slice_count": len(failed),
        "retrying_slice_count": len(retrying),
        "lane_queued_slice_count": len(lane_entries),
        "active_slice_count": len(active),
        "ready_slice_count": len(ready),
        "ready": bool(ready),
        "failed_slice_ids": [str(item.get("slice_id") or "") for item in failed],
        "retrying_slice_ids": [
            str(item.get("slice_id") or "") for item in retrying],
        "lane_queued_slice_ids": [
            str(entry.get("slice_id") or "") for entry in lane_entries],
        "active_slice_ids": [str(item.get("slice_id") or "") for item in active],
        "next_retry_at": next_retry_at,
        "blocked_predecessors": lane_entries,
    }


def loop_metrics(cycles: list[dict], *,
                 parallel_capable: bool | None = None) -> dict:
    """Aggregate attention Cycle lists/counts and readiness facts for a Loop."""
    attention = [cycle for cycle in cycles if cycle.get("attention")]
    failed = [cycle for cycle in attention if cycle.get("failed")]
    retrying = [cycle for cycle in attention if cycle.get("retrying")]
    lane_queued = [cycle for cycle in attention if cycle.get("lane_queued")]
    rework = [
        cycle for cycle in attention
        if cycle.get("rework_in_progress") is True
        or "rework" in (cycle.get("attention_states") or [])
    ]
    running = [
        cycle for cycle in cycles
        if cycle.get("active") is True
        or str(cycle.get("status") or "") in ("running", "submitted")
    ]
    ready = [
        cycle for cycle in cycles
        if cycle.get("ready") is True
        or int(cycle.get("ready_slice_count") or 0) > 0
    ]

    def keys(rows: list[dict]) -> list[str]:
        return [
            str(cycle.get("cycle_key") or "")
            for cycle in rows if cycle.get("cycle_key") is not None
        ]

    def count_int(cycle: dict, field: str) -> int:
        try:
            return int(cycle.get(field) or 0)
        except (TypeError, ValueError):
            return 0

    attention_keys = keys(attention)
    failed_keys = keys(failed)
    retrying_keys = keys(retrying)
    lane_keys = keys(lane_queued)
    rework_keys = keys(rework)
    running_keys = keys(running)
    ready_keys = keys(ready)
    live = set(running_keys) | set(ready_keys)
    parallel_capable = bool(parallel_capable) or len(live) >= 2
    predecessors = _dedup_predecessors(
        entry
        for cycle in cycles
        for entry in (cycle.get("blocked_predecessors") or [])
    )
    return {
        "attention_cycle_keys": attention_keys,
        "active_cycle_keys": list(attention_keys),
        "attention_cycle_count": len(attention_keys),
        "active_cycle_count": len(attention_keys),
        "failed_cycle_keys": failed_keys,
        "retrying_cycle_keys": retrying_keys,
        "lane_queued_cycle_keys": lane_keys,
        "rework_cycle_keys": rework_keys,
        "running_cycle_keys": running_keys,
        "ready_cycle_keys": ready_keys,
        "failed_cycle_count": len(failed_keys),
        "retrying_cycle_count": len(retrying_keys),
        "lane_queued_cycle_count": len(lane_keys),
        "rework_cycle_count": len(rework_keys),
        "running_cycle_count": len(running_keys),
        "ready_cycle_count": len(ready_keys),
        "ready_slice_count": sum(
            count_int(cycle, "ready_slice_count") for cycle in cycles),
        "parallel_capable": bool(parallel_capable),
        "blocked_predecessors": predecessors,
    }


def workflow_metrics(cycles: list[dict], loops: list[dict] | None = None) -> dict:
    """Workflow-level attention counts/lists derived from all Cycles."""
    base = loop_metrics(cycles)
    loop_rows = loops or []
    return {
        "attention_cycle_keys": base["attention_cycle_keys"],
        "active_cycle_keys": list(base["attention_cycle_keys"]),
        "attention_cycle_count": base["attention_cycle_count"],
        "active_cycle_count": base["active_cycle_count"],
        "failed_cycle_count": base["failed_cycle_count"],
        "retrying_cycle_count": base["retrying_cycle_count"],
        "lane_queued_cycle_count": base["lane_queued_cycle_count"],
        "rework_cycle_count": base["rework_cycle_count"],
        "running_cycle_count": base["running_cycle_count"],
        "ready_cycle_count": base["ready_cycle_count"],
        "parallel_capable": bool(base["parallel_capable"])
        or any(bool(loop.get("parallel_capable")) for loop in loop_rows),
    }


def structural_parallel_by_loop(
    cycle_entries: Iterable[dict],
    slice_entries: Iterable[dict],
    cycle_ref_map: dict[str, str] | None = None,
) -> dict[str, bool]:
    """Whether each Loop has at least two Cycles the DAG can run together.

    Only explicit cross-Cycle Slice ``depends_on`` and ``cycle_blocked_by``
    edges count here; same-Lane predecessors allow pipelining and are not
    treated as cycle-wide serialization. Legacy implicit-serial expansion emits
    cross-Cycle ``depends_on`` edges, so it stays serial; explicit
    ``blocked_by: []`` or ``concurrency=parallel`` stays parallel-capable.
    """
    ref_map = {
        str(source): str(target)
        for source, target in (cycle_ref_map or {}).items()
        if str(source) and str(target)
    }
    nodes_by_loop: dict[str, set[str]] = {}
    for cycle in cycle_entries:
        loop_id = str(cycle.get("loop_id") or cycle.get("loop_item_id") or "")
        cycle_key = str(cycle.get("cycle_key") or "")
        if not loop_id or not cycle_key:
            continue
        nodes_by_loop.setdefault(loop_id, set()).add(cycle_key)

    slice_cycles: dict[str, tuple[str, str]] = {}
    depends_map: dict[str, list[str]] = {}
    blocked_map: dict[str, list[str]] = {}
    for entry in slice_entries:
        slice_id = str(entry.get("slice_id") or "")
        loop_id = str(entry.get("loop_id") or entry.get("loop_item_id") or "")
        cycle_key = str(entry.get("cycle_key") or "")
        if not slice_id or not loop_id or not cycle_key:
            continue
        slice_cycles[slice_id] = (loop_id, cycle_key)
        depends_map[slice_id] = [
            str(dep) for dep in (entry.get("depends_on") or [])
            if str(dep).strip()
        ]
        blocked_map[slice_id] = [
            str(ref) for ref in (entry.get("cycle_blocked_by") or [])
            if str(ref).strip()
        ]

    edges_by_loop: dict[str, dict[str, set[str]]] = {}
    for slice_id, (loop_id, cycle_key) in slice_cycles.items():
        edges = edges_by_loop.setdefault(loop_id, {})
        for dep in depends_map.get(slice_id, []):
            target_cycle = slice_cycles.get(dep)
            if target_cycle is None:
                continue
            dep_loop, dep_cycle = target_cycle
            if dep_loop != loop_id or dep_cycle == cycle_key:
                continue
            edges.setdefault(dep_cycle, set()).add(cycle_key)
        for ref in blocked_map.get(slice_id, []):
            blocker_key = ref_map.get(ref, ref)
            if blocker_key == cycle_key:
                continue
            if blocker_key not in nodes_by_loop.get(loop_id, set()):
                continue
            edges.setdefault(blocker_key, set()).add(cycle_key)

    out: dict[str, bool] = {}
    for loop_id, nodes in nodes_by_loop.items():
        if len(nodes) < 2:
            out[loop_id] = False
            continue
        adjacency = edges_by_loop.get(loop_id, {})
        reachable: dict[str, set[str]] = {}
        for start in nodes:
            seen: set[str] = set()
            stack = [start]
            while stack:
                current = stack.pop()
                for nxt in adjacency.get(current, ()):
                    if nxt in nodes and nxt not in seen:
                        seen.add(nxt)
                        stack.append(nxt)
            reachable[start] = seen
        parallel = False
        ordered = sorted(nodes)
        for index, left in enumerate(ordered):
            for right in ordered[index + 1:]:
                if right not in reachable.get(left, set()) and (
                        left not in reachable.get(right, set())):
                    parallel = True
                    break
            if parallel:
                break
        out[loop_id] = parallel
    return out
