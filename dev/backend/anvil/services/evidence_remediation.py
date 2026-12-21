"""Automatic evidence remediation fallback (#505).

When a running workflow's verify/downstream Slice is deterministically blocked
on missing upstream Agent Evidence, evidence requirements or immutable
candidate (legacy workflow without a structured contract, or a partial gap),
the scheduler creates a same-Slice new Attempt on the explicit approved/done
upstream source Slice(s) and re-dispatches the consuming verify automatically.

Design constraints (spec #500 / ticket #505):

* recovery cause ``evidence_remediation`` is not a rework cause and never
  increments ``rework_round`` / ``rework_count``;
* only runs while the workflow is running/active, the missing sources are
  same-workflow explicit upstream Slices in an approved/done state without an
  active run (or rebuildable derived gaps), no human gate blocks the reset
  set, and ``ANVIL_EVIDENCE_REMEDIATION_ENABLED`` is on;
* the target + explicit downstream closure are reset to ``pending`` preserving
  ``ever_done`` and audit history; a ``fresh_with_handoff`` Attempt is created
  with a structured handoff (missing requirements/blocks, source and consuming
  verify, original summary/deliverables, reconstructed legacy contract and
  real evidence/deliverable/candidate policy);
* no Agent Evidence is ever fabricated, the approved workflow definition and
  approvals are never rewritten, and human gates are never auto-passed or
  re-run;
* single-flight per workflow + missing set via the workflow lifecycle lock and
  a fenced lease; scans are restart-safe and idempotent;
* attempt budget is per strategy per Slice
  (``ANVIL_EVIDENCE_REMEDIATION_MAX_ATTEMPTS`` default 1). Exhaustion records
  state/events for the automatic escalation layer (#506) and never creates a
  HumanTodo or manual wait.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import sqlite3
import uuid
from datetime import timedelta
from typing import Any

from .. import config
from ..db.v18x_evidence_remediation import ensure_evidence_remediation_expand
from ..util import (
    ConflictError, jdumps, jloads, now_iso, now_utc, parse_utc,
)
from . import (
    canonical_steps, context_packet, context_preflight, context_repair,
    evidence_contract, failure_taxonomy, leases, ledger, readiness,
    remediation_read_model, step_recovery, workflow_state,
)
from .remediation_read_model import fallback_metrics
from .remediation_strategy import (
    STRATEGY, STRATEGY_BACKOFF, STRATEGY_CONTEXT, STRATEGY_EXPANDED,
    STRATEGY_MIXED, next_strategy, strategy_level,
)

# #506 escalation ladder: L1 same-Slice target Attempt -> L2 expanded to the
# target's upstream dependency closure / earlier producers (cold session +
# strengthened handoff) -> L3 persisted capped exponential backoff retries.
CAUSE = step_recovery.EVIDENCE_REMEDIATION
FRESH_WITH_HANDOFF = "fresh_with_handoff"
RUN_ORIGIN = "remediation"

EVENT_STARTED = "evidence.remediation.started"
EVENT_ATTEMPT = "evidence.remediation.attempt"
EVENT_ESCALATED = "evidence.remediation.escalated"
EVENT_SCHEDULED = "evidence.remediation.scheduled"
EVENT_ROUND_EXHAUSTED = "evidence.remediation.round_exhausted"
EVENT_COMPLETED = "evidence.remediation.completed"

STATUS_STARTED = "started"
STATUS_ATTEMPT_STARTED = "attempt_started"
STATUS_COMPLETED = "completed"
STATUS_BUDGET_EXHAUSTED = "budget_exhausted"
STATUS_EXHAUSTED = "exhausted"
STATUS_FAILED = "failed"
ACTIVE_STATUSES = (STATUS_STARTED, STATUS_ATTEMPT_STARTED)
SCHEDULED_STATUSES = (STATUS_BUDGET_EXHAUSTED, STATUS_EXHAUSTED)
SOURCE_DONE_STATUSES = ("approved", "skipped", "done")
HUMAN_GATE_KINDS = canonical_steps.HUMAN_GATE_KINDS
_workflow_row = canonical_steps.workflow_row
_is_human_gate = canonical_steps.is_human_gate
_has_active_run = canonical_steps.has_active_run


# ---------------------------------------------------------------------------
# Config / small helpers
# ---------------------------------------------------------------------------


def enabled() -> bool:
    return bool(getattr(config, "EVIDENCE_REMEDIATION_ENABLED", True))


def max_attempts() -> int:
    try:
        return max(0, int(getattr(
            config, "EVIDENCE_REMEDIATION_MAX_ATTEMPTS", 1)))
    except (TypeError, ValueError):
        return 1


def backoff_seconds(attempt: int) -> float:
    """Capped exponential backoff delay for the N-th scheduled retry."""
    try:
        base = max(0.0, float(getattr(
            config, "EVIDENCE_REMEDIATION_BACKOFF_SECONDS", 30.0)))
    except (TypeError, ValueError):
        base = 30.0
    try:
        cap = max(base, float(getattr(
            config, "EVIDENCE_REMEDIATION_MAX_BACKOFF_SECONDS", 1800.0)))
    except (TypeError, ValueError):
        cap = max(base, 1800.0)
    try:
        factor = max(1.0, float(getattr(
            config, "EVIDENCE_REMEDIATION_BACKOFF_FACTOR", 2.0)))
    except (TypeError, ValueError):
        factor = 2.0
    exponent = max(0, int(attempt) - 1)
    try:
        delay = base * (factor ** exponent)
    except OverflowError:
        delay = cap
    return min(cap, delay)


def _add_seconds(now: str | None, seconds: float) -> str:
    base = parse_utc(now) if now else None
    if base is None:
        base = parse_utc(now_iso()) or now_utc()
    return (base + timedelta(seconds=max(0.0, float(seconds)))).isoformat()


def _is_due(now: str | None, next_at: str | None) -> bool:
    if not next_at:
        return True
    due = parse_utc(next_at)
    if due is None:
        return True
    current = parse_utc(now) if now else None
    if current is None:
        current = parse_utc(now_iso()) or now_utc()
    return current >= due


def _ensure(conn: sqlite3.Connection) -> None:
    ensure_evidence_remediation_expand(conn)


def _task_active(conn: sqlite3.Connection, task_id: str | None) -> bool:
    if not task_id:
        return False
    row = conn.execute(
        "SELECT status, archived_at FROM tasks WHERE id=?",
        (task_id,)).fetchone()
    if row is None or row["archived_at"]:
        return False
    return str(row["status"] or "") not in ("done", "closed")


def _raw_slice(conn: sqlite3.Connection, wid: str,
               sid: str) -> dict | None:
    try:
        row = conn.execute(
            "SELECT * FROM workflow_slices WHERE workflow_id=? AND slice_id=? "
            "LIMIT 1", (wid, sid)).fetchone()
    except sqlite3.OperationalError:
        row = None
    if row is not None:
        return dict(row)
    step = canonical_steps.get_step_row(conn, wid, sid)
    return dict(step) if step is not None else None


def _slice_status(row: dict | None) -> str:
    return str((row or {}).get("status") or "")


def _workflow_paused(conn: sqlite3.Connection, wid: str) -> bool:
    try:
        row = conn.execute(
            "SELECT 1 FROM runs WHERE workflow_id=? AND status='suspended' "
            "AND suspend_kind='workflow_paused' LIMIT 1", (wid,)).fetchone()
    except sqlite3.OperationalError:
        return False
    return row is not None


def _slice_coords(conn: sqlite3.Connection, wid: str,
                  row: dict | None) -> dict:
    if not isinstance(row, dict):
        return {}
    sid = str(row.get("slice_id") or row.get("step_id") or "")
    summary = row.get("summary")
    deliverables = row.get("deliverables")
    if deliverables is None:
        raw = row.get("deliverables_json")
        deliverables = jloads(raw, []) if isinstance(raw, str) else (raw or [])
        if not isinstance(deliverables, list):
            deliverables = []
    artifact = row.get("artifact")
    if artifact is None:
        raw_artifact = row.get("artifact_json")
        artifact = jloads(raw_artifact, {}) if isinstance(
            raw_artifact, str) else (raw_artifact or {})
        if not isinstance(artifact, dict):
            artifact = {}
    return {
        "slice_id": sid,
        "step_id": sid,
        "title": str(row.get("title") or sid),
        "role_slug": str(row.get("role_slug") or ""),
        "cycle_id": row.get("cycle_id"),
        "cycle_key": row.get("cycle_key") or row.get("cycle_id"),
        "loop_item_id": row.get("loop_item_id") or row.get("loop_id"),
        "logical_step_id": row.get("logical_step_id")
        or row.get("body_step_id") or sid,
        "status": str(row.get("status") or ""),
        "summary": str(summary) if summary else None,
        "deliverables": list(deliverables),
        "artifact": dict(artifact),
    }


def _candidate_snapshot(conn: sqlite3.Connection, wid: str,
                        slice_ids: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for sid in dict.fromkeys(str(x) for x in slice_ids if x):
        try:
            row = conn.execute(
                "SELECT ref FROM candidate_versions WHERE workflow_id=? "
                "AND slice_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (wid, sid)).fetchone()
        except sqlite3.OperationalError:
            row = None
        if row is not None and row["ref"]:
            out[sid] = str(row["ref"])
    return out


# ---------------------------------------------------------------------------
# Eligibility / planning (read-only)
# ---------------------------------------------------------------------------


def _normalized_graph(conn: sqlite3.Connection, wid: str):
    units = readiness.load_slice_units(conn, wid)
    if not units:
        units = readiness.load_step_units(conn, wid)
    normalized = [readiness.normalize_unit(unit) for unit in units]
    try:
        graph = readiness._explicit_graph(conn, wid)
    except Exception:  # noqa: BLE001
        graph = None
    lane_override = readiness._apply_explicit_graph(normalized, graph)
    order = readiness.load_cycle_order(conn, wid)
    by_id, edges, _lane = readiness._graph(
        normalized, cycle_order=order, lane_pred_override=lane_override,
        include_lane=False)
    return units, normalized, by_id, edges, order


def _ancestors(start: str, edges: dict[str, list[str]]) -> set[str]:
    seen: set[str] = set()
    stack = [str(dep) for dep in edges.get(start, [])]
    while stack:
        cur = stack.pop()
        if cur in seen or cur == start:
            continue
        seen.add(cur)
        stack.extend(str(dep) for dep in edges.get(cur, []))
    return seen


def _cause_for_strategy(strategy: str | None) -> str:
    name = str(strategy or STRATEGY)
    if name.startswith("context") or name.startswith("mixed"):
        return step_recovery.CONTEXT_INPUT_REMEDIATION
    return CAUSE


def _context_entries(pf: dict) -> list[dict]:
    return context_repair.context_block_entries(pf)


def _all_entries(pf: dict) -> list[dict]:
    return [*_evidence_entries(pf), *_context_entries(pf)]


def _strategy_for_entries(evidence_entries: list[dict],
                          context_entries: list[dict]) -> str:
    if evidence_entries and context_entries:
        return STRATEGY_MIXED
    if context_entries:
        return STRATEGY_CONTEXT
    return STRATEGY


def _evidence_entries(pf: dict) -> list[dict]:
    entries = list(pf.get("missing") or [])
    if not entries:
        for item in pf.get("missing_requirements") or []:
            if isinstance(item, dict):
                entries.append({**item, "kind": "requirement"})
    out: list[dict] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or entry.get("block") or "")
        if (str(entry.get("category") or "") == "evidence"
                or str(entry.get("kind") or "") == "requirement"
                or name in context_preflight.EVIDENCE_BLOCKS):
            out.append(entry)
    return out


def _missing_requirements(pf: dict, evidence_entries: list[dict]) -> list[dict]:
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for item in list(pf.get("missing_requirements") or []) + evidence_entries:
        if not isinstance(item, dict):
            continue
        rid = str(item.get("requirement_id") or "")
        source_sid = str(item.get("source_slice_id") or "")
        if not rid or (rid, source_sid) in seen:
            continue
        seen.add((rid, source_sid))
        out.append({
            "requirement_id": rid,
            "source_slice_id": source_sid or None,
            "reason": str(item.get("reason") or "missing"),
            "kinds": list(item.get("kinds") or []),
            "description": str(item.get("description") or ""),
            "deliverables": list(item.get("deliverables") or []),
            "acceptance_refs": list(item.get("acceptance_refs") or []),
            "fallback_origin": item.get("fallback_origin"),
        })
    return out


def _missing_key(payload: dict) -> str:
    canonical = {
        "consuming": payload.get("slice_id"),
        "missing_blocks": sorted(payload.get("missing_blocks") or []),
        "targets": sorted(payload.get("target_slice_ids") or []),
        "requirements": sorted(
            f"{req.get('requirement_id')}@{req.get('source_slice_id')}:"
            f"{req.get('reason')}"
            for req in payload.get("missing_requirements") or []),
        "strategy": payload.get("strategy"),
    }
    raw = json.dumps(canonical, sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _contract_details(conn: sqlite3.Connection, wid: str,
                      target_ids: list[str], consuming_coords: dict
                      ) -> tuple[list[dict], dict[str, dict], list[dict]]:
    """Build source coordinates, runtime contracts and consumers for targets."""
    sources: list[dict] = []
    target_contracts: dict[str, dict] = {}
    for tid in target_ids:
        row = _raw_slice(conn, wid, tid)
        if row is None:
            continue
        coords = _slice_coords(conn, wid, row)
        try:
            contract = evidence_contract.runtime_slice_contract(conn, wid, tid)
        except Exception:  # noqa: BLE001
            contract = None
        if isinstance(contract, dict):
            coords["contract_origin"] = contract.get("origin")
            coords["contract_compat"] = bool(contract.get("compat"))
            target_contracts[tid] = {
                "contract": contract,
                "compat": bool(contract.get("compat")),
                "reconstructed": bool(contract.get("compat")),
                "render": context_packet._render_evidence_contract(contract),
            }
        sources.append(coords)
    consumers: list[dict] = [consuming_coords] if consuming_coords else []
    known_consumers = {
        str(consuming_coords.get("slice_id") or "")} if consuming_coords else set()
    for contract_info in target_contracts.values():
        for cid in (contract_info.get("contract") or {}).get("consumers") or []:
            cid = str(cid or "")
            if not cid or cid in known_consumers:
                continue
            crow = _raw_slice(conn, wid, cid)
            if crow is None:
                continue
            known_consumers.add(cid)
            consumers.append(_slice_coords(conn, wid, crow))
    return sources, target_contracts, consumers


def _is_evidence_producer(conn: sqlite3.Connection, wid: str,
                          slice_id: str) -> bool:
    """Whether a Slice has an evidence contract/requirement to re-emit.

    Structural ancestors (for example a ``plan_slices`` root with no
    requirements and no consumers) are upstream dependencies in the graph but
    not evidence producers; escalating an evidence gap must not rerun them.
    """
    try:
        contract = evidence_contract.runtime_slice_contract(conn, wid, slice_id)
    except Exception:  # noqa: BLE001
        return False
    if not isinstance(contract, dict):
        return False
    return bool(contract.get("requirements")) or bool(
        contract.get("evidence_required"))


def _expansion_targets(conn: sqlite3.Connection, wid: str,
                       consuming_slice_id: str,
                       base_target_ids: list[str],
                       *, require_evidence_producer: bool = False
                       ) -> tuple[list[str], list[str]]:
    """Widen targets to their explicit upstream dependency closure (#506 L2)."""
    try:
        units, normalized, by_id, edges, order = _normalized_graph(conn, wid)
    except Exception:  # noqa: BLE001
        return list(base_target_ids), []
    try:
        waiting = readiness.awaiting_human_ids(conn, wid, normalized)
    except Exception:  # noqa: BLE001
        waiting = set()
    order_index = {sid: idx for idx, sid in enumerate(by_id)}
    expanded = list(dict.fromkeys(str(x) for x in base_target_ids if x))
    added: list[str] = []
    for tid in list(expanded):
        ancestors = sorted(
            _ancestors(tid, edges),
            key=lambda sid: order_index.get(sid, len(order_index)))
        for aid in ancestors:
            if aid == consuming_slice_id or aid in expanded:
                continue
            row = _raw_slice(conn, wid, aid)
            if row is None:
                continue
            if _slice_status(row) not in SOURCE_DONE_STATUSES:
                continue
            if _has_active_run(conn, wid, aid):
                continue
            if _is_human_gate(row):
                continue
            if aid in waiting:
                continue
            if require_evidence_producer and not _is_evidence_producer(
                    conn, wid, aid):
                continue
            expanded.append(aid)
            added.append(aid)
    return expanded, added


def _remaining_target_ids(conn: sqlite3.Connection, wid: str,
                          consuming_row: dict, pf: dict,
                          fallback_targets: list[str]) -> list[str]:
    """Targets still referenced by the fresh preflight missing entries.

    An escalated round must not rebuild the stale target list: targets whose
    evidence gap is already resolved (for example one of two upstream audit
    Slices finished its remediation Attempt) are dropped, while failed
    targets stay so their cold-session retry can proceed.
    """
    slice_id = str(consuming_row.get("slice_id")
                   or consuming_row.get("step_id") or "")
    evidence_entries = _evidence_entries(pf)
    context_entries = _context_entries(pf)
    entries = [*evidence_entries, *context_entries]
    if not entries:
        return list(fallback_targets or [])
    ids: list[str] = []
    for entry in entries:
        source_sid = str(entry.get("source_slice_id") or "")
        if source_sid and source_sid != slice_id and source_sid not in ids:
            ids.append(source_sid)
        for tid in entry.get("target_slice_ids") or []:
            tid = str(tid or "")
            if tid and tid != slice_id and tid not in ids:
                ids.append(tid)
    try:
        _units, _normalized, by_id, edges, _order = _normalized_graph(conn, wid)
    except Exception:  # noqa: BLE001
        return list(fallback_targets or [])
    evidence_blocks = {
        str(entry.get("name") or entry.get("block") or "")
        for entry in evidence_entries}
    if not ids and evidence_blocks & {"agent_evidence", "candidate_version"}:
        for dep in edges.get(slice_id, []):
            if dep in by_id and dep != slice_id and dep not in ids:
                ids.append(dep)
    if context_entries:
        try:
            for tid in context_repair.rerun_targets(
                    conn, wid, consuming_row, context_entries):
                tid = str(tid or "")
                if tid and tid != slice_id and tid not in ids:
                    ids.append(tid)
        except Exception:  # noqa: BLE001
            pass
    if not ids:
        return list(fallback_targets or [])
    ancestors = _ancestors(slice_id, edges)
    kept = [sid for sid in ids
            if sid in ancestors and _raw_slice(conn, wid, sid) is not None]
    return kept or list(fallback_targets or [])


def _with_expanded_targets(conn: sqlite3.Connection, wf: dict,
                           consuming_row: dict, payload: dict,
                           *, base_targets: list[str] | None = None,
                           expand: bool = True) -> dict:
    """Return a copy of ``payload`` widened to the target dependency closure."""
    wid = str(wf["id"])
    consuming = _slice_coords(conn, wid, consuming_row)
    base = list(base_targets if base_targets is not None
                else (payload.get("target_slice_ids") or []))
    strategy = str(payload.get("strategy") or STRATEGY)
    expanded, added = (
        _expansion_targets(
            conn, wid, str(consuming_row.get("slice_id")
                           or consuming_row.get("step_id") or ""), base,
            require_evidence_producer=not strategy.startswith("context"))
        if expand else (list(dict.fromkeys(base)), []))
    if not expanded:
        return dict(payload)
    out = dict(payload)
    out["target_slice_ids"] = expanded
    out["source_slice_ids"] = list(expanded)
    out["expanded_slice_ids"] = list(added)
    try:
        units, _normalized, by_id, _edges, order = _normalized_graph(conn, wid)
    except Exception:  # noqa: BLE001
        units, by_id, order = [], {}, []
    if units:
        descendants = readiness.downstream_ids(
            units, expanded, cycle_order=order, include_lane=False)
        closure = [sid for sid in descendants if sid in by_id]
    else:
        closure = []
    consuming_sid = str(consuming_row.get("slice_id")
                        or consuming_row.get("step_id") or "")
    if consuming_sid and consuming_sid in by_id and consuming_sid not in closure:
        closure.append(consuming_sid)
    out["closure_slice_ids"] = closure
    out["reset_slice_ids"] = list(dict.fromkeys([*expanded, *closure]))
    sources, target_contracts, consumers = _contract_details(
        conn, wid, expanded, consuming)
    out["sources"] = sources
    out["consumers"] = consumers
    out["target_contracts"] = target_contracts
    out["consuming"] = consuming
    out["reconstructed_contract"] = {
        tid: info.get("contract")
        for tid, info in target_contracts.items()
        if info.get("reconstructed")}
    out["candidate_policies"] = {
        tid: (info.get("contract") or {}).get("candidate_policy")
        for tid, info in target_contracts.items()}
    return out


def _plan_payload(conn: sqlite3.Connection, wf: dict, consuming_row: dict,
                  pf: dict, *, trigger: str, now: str,
                  allow_running_slice: str | None = None
                  ) -> tuple[dict | None, dict]:
    """Build the structured remediation plan (read-only)."""
    wid = str(wf["id"])
    task_id = str(wf.get("task_id") or "")
    slice_id = str(consuming_row.get("slice_id") or consuming_row.get("step_id"))
    if str(wf.get("status") or "") != "running":
        return None, {"status": "noop", "reason": "workflow_not_running"}
    if not _task_active(conn, task_id):
        return None, {"status": "noop", "reason": "task_not_active"}
    if _workflow_paused(conn, wid):
        return None, {"status": "noop", "reason": "workflow_paused"}
    evidence_entries = _evidence_entries(pf)
    context_entries = _context_entries(pf)
    entries = [*evidence_entries, *context_entries]
    if not entries:
        return None, {"status": "noop", "reason": "no_evidence_gap"}
    context_summary = context_repair.compact_entries(context_entries)
    strategy = _strategy_for_entries(evidence_entries, context_entries)
    candidate_derivation: list[str] = []
    for entry in entries:
        if str(entry.get("action") or "") != "derive_candidate_from_evidence":
            continue
        for tid in entry.get("target_slice_ids") or []:
            sid = str(tid or "")
            if sid and sid not in candidate_derivation:
                candidate_derivation.append(sid)
    units, normalized, by_id, edges, order = _normalized_graph(conn, wid)
    if slice_id not in by_id:
        return None, {"status": "noop", "reason": "unknown_slice"}
    if _is_human_gate(consuming_row):
        return None, {"status": "noop", "reason": "human_gate"}
    try:
        waiting = readiness.awaiting_human_ids(conn, wid, normalized)
    except Exception:  # noqa: BLE001
        waiting = set()
    if slice_id in waiting:
        return None, {"status": "noop", "reason": "awaiting_human"}

    evidence_target_ids: list[str] = []
    for entry in evidence_entries:
        source_sid = str(entry.get("source_slice_id") or "")
        if source_sid and source_sid != slice_id:
            if source_sid not in evidence_target_ids:
                evidence_target_ids.append(source_sid)
        for tid in entry.get("target_slice_ids") or []:
            tid = str(tid or "")
            if tid and tid != slice_id and tid not in evidence_target_ids:
                evidence_target_ids.append(tid)
    evidence_blocks = {
        str(entry.get("name") or entry.get("block") or "")
        for entry in evidence_entries}
    if not evidence_target_ids and evidence_blocks & {
            "agent_evidence", "candidate_version"}:
        for dep in edges.get(slice_id, []):
            if dep in by_id and dep != slice_id and dep not in evidence_target_ids:
                evidence_target_ids.append(dep)
    context_target_ids = (
        context_repair.rerun_targets(conn, wid, consuming_row, context_entries)
        if context_entries else [])
    target_ids: list[str] = []
    for tid in [*evidence_target_ids, *context_target_ids]:
        if tid and tid != slice_id and tid not in target_ids:
            target_ids.append(tid)
    if not target_ids and not context_entries:
        return None, {"status": "noop", "reason": "no_explicit_upstream_source"}

    # Runtime contract must not be a structured-workflow structural defect.
    try:
        consuming_contract = evidence_contract.runtime_slice_contract(
            conn, wid, slice_id)
    except Exception:  # noqa: BLE001
        consuming_contract = None
    if isinstance(consuming_contract, dict) and consuming_contract.get(
            "missing_structured"):
        return None, {"status": "noop", "reason": "missing_structured_contract"}

    ancestors = _ancestors(slice_id, edges)
    evidence_target_set = set(evidence_target_ids)
    for tid in target_ids:
        if tid in evidence_target_set and tid not in ancestors:
            return None, {"status": "noop", "reason": "source_not_explicit_upstream",
                          "slice_id": tid}
        row = _raw_slice(conn, wid, tid)
        if row is None:
            return None, {"status": "noop", "reason": "source_missing",
                          "slice_id": tid}
        if _slice_status(row) not in SOURCE_DONE_STATUSES:
            return None, {"status": "noop", "reason": "source_not_done",
                          "slice_id": tid, "status": _slice_status(row)}
        if _has_active_run(conn, wid, tid):
            return None, {"status": "noop", "reason": "source_active_run",
                          "slice_id": tid}
        if _is_human_gate(row):
            return None, {"status": "noop", "reason": "source_human_gate",
                          "slice_id": tid}

    descendants = readiness.downstream_ids(
        units, target_ids, cycle_order=order, include_lane=False)
    closure = [sid for sid in descendants if sid in by_id]
    if slice_id not in closure and slice_id in by_id:
        closure.append(slice_id)
    reset_ids = list(dict.fromkeys([*target_ids, *closure]))
    for sid in reset_ids:
        row = _raw_slice(conn, wid, sid)
        if row is None:
            continue
        if _is_human_gate(row):
            return None, {"status": "noop", "reason": "human_gate",
                          "slice_id": sid}
        if sid in waiting:
            return None, {"status": "noop", "reason": "awaiting_human",
                          "slice_id": sid}
        if (_slice_status(row) == "running"
                and sid != allow_running_slice):
            return None, {"status": "noop", "reason": "closure_running",
                          "slice_id": sid}

    missing_requirements = _missing_requirements(pf, entries)
    missing_blocks = list(pf.get("missing_blocks") or [])
    sources: list[dict] = []
    target_contracts: dict[str, dict] = {}
    for tid in target_ids:
        row = _raw_slice(conn, wid, tid)
        coords = _slice_coords(conn, wid, row)
        try:
            contract = evidence_contract.runtime_slice_contract(conn, wid, tid)
        except Exception:  # noqa: BLE001
            contract = None
        if isinstance(contract, dict):
            coords["contract_origin"] = contract.get("origin")
            coords["contract_compat"] = bool(contract.get("compat"))
            target_contracts[tid] = {
                "contract": contract,
                "compat": bool(contract.get("compat")),
                "reconstructed": bool(contract.get("compat")),
                "render": context_packet._render_evidence_contract(contract),
            }
        sources.append(coords)

    consumers: list[dict] = [_slice_coords(conn, wid, consuming_row)]
    known_consumers = {slice_id}
    for contract_info in target_contracts.values():
        for cid in (contract_info.get("contract") or {}).get(
                "consumers") or []:
            cid = str(cid or "")
            if not cid or cid in known_consumers:
                continue
            crow = _raw_slice(conn, wid, cid)
            if crow is None:
                continue
            known_consumers.add(cid)
            consumers.append(_slice_coords(conn, wid, crow))

    consuming_render = ""
    if isinstance(consuming_contract, dict):
        consuming_render = context_packet._render_verification_contract(
            consuming_contract)
    fallback_origin = (pf.get("fallback_origin")
                       or context_preflight.FALLBACK_LEGACY)
    previous_candidates = _candidate_snapshot(conn, wid, reset_ids)
    payload = {
        "remediation_id": "evr_" + hashlib.sha1(
            f"{wid}|{task_id}|{slice_id}|{now}".encode("utf-8")
        ).hexdigest()[:20],
        "task_id": task_id,
        "execution_no": wf.get("execution_no"),
        "workflow_id": wid,
        "slice_id": slice_id,
        "consuming": _slice_coords(conn, wid, consuming_row),
        "strategy": strategy,
        "cause": _cause_for_strategy(strategy),
        "trigger": trigger,
        "fallback_origin": fallback_origin,
        "missing_requirements": missing_requirements,
        "missing_blocks": missing_blocks,
        "source_slice_ids": [s["slice_id"] for s in sources],
        "target_slice_ids": list(target_ids),
        "closure_slice_ids": list(closure),
        "reset_slice_ids": list(reset_ids),
        "consuming_slice_ids": [c["slice_id"] for c in consumers],
        "sources": sources,
        "consumers": consumers,
        "target_contracts": target_contracts,
        "consuming_contract": {
            "contract": consuming_contract,
            "render": consuming_render,
            "compat": bool((consuming_contract or {}).get("compat")),
        },
        "previous_candidates": previous_candidates,
        "reconstructed_contract": {
            tid: info.get("contract")
            for tid, info in target_contracts.items()
            if info.get("reconstructed")},
        "required_real_evidence": True,
        "candidate_policies": {
            tid: (info.get("contract") or {}).get("candidate_policy")
            for tid, info in target_contracts.items()},
        "fallback_reason": pf.get("strategy"),
        "context_entries": context_summary,
        "candidate_derivation": candidate_derivation,
        "rebuild_blocks": [item["block"] for item in context_summary],
        "rebuild_actions": [
            {"block": item["block"], "action": item["action"],
             "outcome": "planned",
             "reason": item.get("reason") or "missing_required_block"}
            for item in context_summary],
        "rebuilt_blocks": [],
        "now": now,
    }
    payload["missing_key"] = _missing_key(payload)
    return payload, {}


# ---------------------------------------------------------------------------
# Handoff + event payloads
# ---------------------------------------------------------------------------


def render_handoff(payload: dict) -> str:
    """Render the structured evidence-remediation handoff for the role."""
    strategy = str(payload.get("strategy") or STRATEGY)
    level = int(payload.get("strategy_level") or strategy_level(strategy))
    if strategy.startswith("context"):
        title = f"## 自动上下文补齐交接（{strategy}，第 {payload.get('round') or 1} 轮）"
    elif strategy.startswith("mixed"):
        title = f"## 自动证据/上下文补齐交接（{strategy}，第 {payload.get('round') or 1} 轮）"
    else:
        title = f"## 自动证据补齐交接（evidence_remediation，第 {payload.get('round') or 1} 轮）"
    lines = [
        title,
        f"- remediation_id：{payload.get('remediation_id') or '-'}",
        f"- 策略：{strategy}（L{level}）；fallback_origin："
        f"{payload.get('fallback_origin') or 'legacy'}；trigger："
        f"{payload.get('trigger') or 'scan'}",
        f"- 工作流：{payload.get('workflow_id')}；消费 verify："
        f"{payload.get('slice_id')}",
    ]
    expanded = list(payload.get("expanded_slice_ids") or [])
    previous_strategy = payload.get("previous_strategy")
    if (level >= 2 or expanded or previous_strategy
            or int(payload.get("round") or 1) > 1):
        lines.append("### 升级策略（冷会话 + 强化交接）")
        if level >= 2:
            lines.append(
                "- 本次使用全新冷会话（fresh_with_handoff）与强化结构化交接；"
                "不要依赖旧会话上下文。")
        if previous_strategy:
            lines.append(
                f"- 策略升级：{previous_strategy} -> {strategy}"
                f"（L{strategy_level(previous_strategy)} -> L{level}）；"
                "上一策略预算已耗尽/补齐仍缺证据。")
        if expanded:
            lines.append(
                "- 已扩大到上游依赖闭包/更早生产者："
                + "、".join(expanded)
                + "；请同时补齐这些来源 Slice 的真实证据。")
        failed_rounds = payload.get("failed_rounds") or []
        if failed_rounds:
            lines.append(
                "- 已失败轮次：" + "、".join(map(str, failed_rounds))
                + "；本轮按最新缺失清单重新执行。")
    consuming = payload.get("consuming") or {}
    if consuming:
        lines.append(
            f"- 消费 verify：{consuming.get('slice_id')}（"
            f"{consuming.get('title')}；role={consuming.get('role_slug')}）")
    lines.append("### 缺失 requirement / 块")
    requirements = payload.get("missing_requirements") or []
    if requirements:
        for req in requirements:
            kinds = ",".join(req.get("kinds") or []) or "file"
            lines.append(
                f"- requirement [{req.get('requirement_id')}] 来源 Slice "
                f"{req.get('source_slice_id') or '-'}；reason="
                f"{req.get('reason') or 'missing'}；kinds={kinds}")
            if req.get("description"):
                lines.append(f"  - 最小内容：{req['description']}")
            if req.get("deliverables"):
                lines.append("  - 交付件：" + "；".join(req["deliverables"]))
            if req.get("acceptance_refs"):
                lines.append("  - acceptance：" + "；".join(
                    map(str, req["acceptance_refs"])))
    else:
        lines.append("- （无结构化 requirement 条目；见缺失块）")
    for block in payload.get("missing_blocks") or []:
        lines.append(f"- 缺失块：{block}")

    if payload.get("context_entries"):
        lines.append("### 非证据 Context 缺失与自动重建")
        if payload.get("missing_blocks"):
            lines.append("- 缺失块：" + "、".join(
                map(str, payload.get("missing_blocks") or [])))
        for entry in payload.get("context_entries") or []:
            if not isinstance(entry, dict):
                continue
            lines.append(
                f"- 块 {entry.get('block') or entry.get('name')}：动作="
                f"{entry.get('action') or '—'}；原因="
                f"{entry.get('reason') or 'missing_required_block'}；"
                f"fallback_origin={entry.get('fallback_origin') or '—'}")
        for item in payload.get("rebuild_actions") or []:
            if isinstance(item, dict):
                lines.append(
                    f"- 重建结果 {item.get('block')}：{item.get('action')}"
                    f" -> {item.get('outcome')}（{item.get('reason') or '—'}）")
        lines.append(
            "- 系统已先尝试幂等重建 canonical Split Plan / entry_materials / "
            "Working Set / 派生块；仅当无法重建时才重跑对应生产者或前序 "
            "cycle 入口 Slice。不得修改已批准定义，不得绕过人工门。")

    lines.append("### 缺失来源与消费 verify")
    for source in payload.get("sources") or []:
        lines.append(
            f"- 来源 Slice {source.get('slice_id')}（{source.get('title')}；"
            f"role={source.get('role_slug')}；status={source.get('status')}）")
        if source.get("cycle_key") or source.get("logical_step_id"):
            lines.append(
                f"  - 坐标：cycle={source.get('cycle_key') or '-'} "
                f"logical_step={source.get('logical_step_id') or '-'}")
        if source.get("summary"):
            lines.append(f"  - 原 summary：{source['summary']}")
        if source.get("deliverables"):
            lines.append("  - 原交付件：" + "；".join(
                map(str, source["deliverables"])))
    for consumer in payload.get("consumers") or []:
        lines.append(
            f"- 消费 verify：{consumer.get('slice_id')}（"
            f"{consumer.get('title')}；role={consumer.get('role_slug')}；"
            f"cycle={consumer.get('cycle_key') or '-'}；logical_step="
            f"{consumer.get('logical_step_id') or '-'}）")

    lines.append("### 重建契约（旧 workflow 执行投影；不改写已批准定义）")
    for tid, info in (payload.get("target_contracts") or {}).items():
        if info.get("render"):
            lines.append(f"#### 来源 Slice {tid}")
            lines.append(str(info["render"]))
    if (payload.get("consuming_contract") or {}).get("render"):
        lines.append(str(payload["consuming_contract"]["render"]))

    lines.append("### 原 summary / 交付件")
    for source in payload.get("sources") or []:
        lines.append(
            f"- {source.get('slice_id')}：summary="
            f"{source.get('summary') or '（无）'}；deliverables="
            f"{'；'.join(map(str, source.get('deliverables') or [])) or '（无）'}")
        artifact = source.get("artifact") or {}
        if artifact:
            lines.append(f"  - artifact：{json.dumps(artifact, ensure_ascii=False)}")

    lines.append("### 必须提交的真实证据 / 交付件 / 候选策略")
    lines.extend([
        "- 必须通过标准提交路径（`anvil step submit --summary ... "
        "--evidence-file ... [--candidate-version-ref ...]`）提交真实、可解析的 "
        "Agent Evidence（file/artifact/job/url/deliverables）。",
        "- 绝不允许把 summary、问题板 finding、说明文字或空数组写成 Agent Evidence，"
        "系统也不会伪造证据。",
        "- 必须物化契约声明的交付件；候选必须来自真实不可变摘要"
        "（git:/artifact:/manifest:）或由真实交付件/证据派生。",
        "- 不得修改已批准 workflow 定义/审批，不得绕过或重跑任何人工门。",
        "- 补齐成功后 verify/下游会自动重新派发；候选变化按既有规则失效下游 "
        "Acceptance Evidence 并重新验证。",
    ])
    for tid, info in (payload.get("target_contracts") or {}).items():
        contract = info.get("contract") or {}
        policy = contract.get("candidate_policy")
        if isinstance(policy, dict):
            lines.append(
                f"- Slice {tid} candidate_policy：required="
                f"{bool(policy.get('required', True))}；allowed="
                f"{','.join(policy.get('allowed_kinds') or []) or '—'}；"
                f"preferred={policy.get('preferred_kind') or '—'}；"
                f"source={policy.get('source') or '—'}")
        for req in contract.get("requirements") or []:
            lines.append(
                f"- Slice {tid} requirement [{req.get('id')}] kind="
                f"{req.get('kind') or '?'} description="
                f"{req.get('description') or '—'} deliverables="
                f"{'；'.join(req.get('deliverables') or []) or '—'}")
    return "\n".join(lines)


def _event_payload(row: dict, *, outcome: str | None = None,
                   attempt: int | None = None,
                   attempt_runs: dict | None = None,
                   candidate_changed: bool | None = None,
                   strategy: str | None = None,
                   round_no: int | None = None,
                   next_at: str | None = None,
                   extra: dict | None = None) -> dict:
    chosen_strategy = str(strategy or row.get("strategy") or STRATEGY)
    resolved_level = (
        strategy_level(chosen_strategy) if strategy is not None
        else int(row.get("strategy_level")
                 or strategy_level(chosen_strategy)))
    handoff = row.get("handoff") if isinstance(
        row.get("handoff"), dict) else {}
    payload = {
        "remediation_id": row.get("remediation_id"),
        "strategy": chosen_strategy,
        "strategy_level": resolved_level,
        "round": int(round_no if round_no is not None
                     else row.get("round") or 0),
        "attempt": int(attempt if attempt is not None
                       else row.get("attempt_count") or 0),
        "trigger": row.get("trigger") or "scan",
        "target_slice_ids": list(row.get("target_slice_ids") or []),
        "source_slice_ids": list(row.get("source_slice_ids") or []),
        "expanded_slice_ids": list(
            row.get("expanded_slice_ids")
            or (row.get("handoff") or {}).get("expanded_slice_ids") or []),
        "missing_requirement_ids": [
            str(item.get("requirement_id") or "")
            for item in (row.get("missing_requirements") or [])
            if item.get("requirement_id")],
        "missing_blocks": list(row.get("missing_blocks") or []),
        "fallback_origin": row.get("fallback_origin") or "legacy",
        "candidate_changed": bool(
            row.get("candidate_changed") if candidate_changed is None
            else candidate_changed),
        "attempt_runs": dict(attempt_runs if attempt_runs is not None
                             else row.get("attempt_runs") or {}),
        "rebuild_actions": list(
            row.get("rebuild_actions")
            or handoff.get("rebuild_actions") or []),
        "rebuilt_blocks": list(
            row.get("rebuilt_blocks")
            or handoff.get("rebuilt_blocks") or []),
    }
    wait = next_at if next_at is not None else row.get("next_at")
    if wait:
        payload["next_at"] = wait
    else:
        payload["next_at"] = None
    if outcome:
        payload["outcome"] = outcome
    if extra:
        payload.update(extra)
    return payload


def _event_names(event_type: str, strategy: str | None) -> list[str]:
    prefix = "evidence.remediation."
    if not event_type.startswith(prefix):
        return [event_type]
    suffix = event_type[len(prefix):]
    name = str(strategy or STRATEGY)
    if name.startswith("context"):
        return [f"context.remediation.{suffix}"]
    if name.startswith("mixed"):
        return [event_type, f"context.remediation.{suffix}"]
    return [event_type]


def _emit_event(conn: sqlite3.Connection, event_type: str, *,
                task_id: str, workflow_id: str, execution_no: int | None,
                consuming: dict, payload: dict) -> None:
    enriched = dict(payload)
    enriched.setdefault("slice_id", str(consuming.get("slice_id") or ""))
    enriched.setdefault(
        "cycle_id", consuming.get("cycle_id"))
    enriched.setdefault(
        "cycle_key", consuming.get("cycle_key") or consuming.get("cycle_id"))
    enriched.setdefault(
        "loop_item_id",
        consuming.get("loop_item_id") or consuming.get("loop_id"))
    enriched.setdefault(
        "logical_step_id",
        consuming.get("logical_step_id") or consuming.get("slice_id"))
    for name in _event_names(event_type, payload.get("strategy")
                             or consuming.get("strategy")):
        ledger.emit(
            conn, name,
            task_id=task_id, workflow_id=workflow_id,
            execution_no=execution_no,
            slice_id=str(consuming.get("slice_id") or ""),
            cycle_id=consuming.get("cycle_id"),
            loop_item_id=consuming.get("loop_item_id")
            or consuming.get("loop_id"),
            actor_type="system", actor="evidence_remediation",
            payload=enriched, coords_resolved=True)


# ---------------------------------------------------------------------------
# Persistent state helpers
# ---------------------------------------------------------------------------


def _row_to_state(row: sqlite3.Row | dict | None) -> dict | None:
    if row is None:
        return None
    return remediation_read_model.parse_row(row)


def _get_state(conn: sqlite3.Connection, wid: str,
               missing_key: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM evidence_remediations WHERE workflow_id=? "
        "AND missing_key=?", (wid, missing_key)).fetchone()
    return _row_to_state(row)


def _get_state_by_id(conn: sqlite3.Connection,
                     remediation_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM evidence_remediations WHERE remediation_id=?",
        (remediation_id,)).fetchone()
    return _row_to_state(row)


def _active_for_slice(conn: sqlite3.Connection, wid: str,
                      slice_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM evidence_remediations WHERE workflow_id=? "
        "AND slice_id=? AND status IN (?,?) "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (wid, slice_id, *ACTIVE_STATUSES)).fetchone()
    return _row_to_state(row)


def _slice_attempt_count(conn: sqlite3.Connection, wid: str, sid: str,
                         strategy: str = STRATEGY) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM evidence_remediation_attempts "
        "WHERE workflow_id=? AND slice_id=? AND strategy=?",
        (wid, sid, strategy)).fetchone()
    return int(row["n"] or 0) if row is not None else 0


def _release_lease(conn: sqlite3.Connection, state: dict) -> None:
    lease_id = state.get("lease_id")
    if not lease_id:
        return
    try:
        leases.release(
            conn, str(lease_id), commit=False, ignore_inactive=True,
            owner="evidence_remediation",
            fence=state.get("fence_token"))
    except (ConflictError, sqlite3.Error):
        pass


def _insert_state(conn: sqlite3.Connection, payload: dict, *,
                  status: str, round_no: int, attempt_count: int,
                  lease_id: str | None = None, fence: int = 0,
                  trigger: str = "scan") -> dict:
    stamp = str(payload.get("now") or now_iso())
    remediation_id = payload["remediation_id"]
    chosen_strategy = str(payload.get("strategy") or STRATEGY)
    conn.execute(
        "INSERT INTO evidence_remediations ("
        "remediation_id, task_id, workflow_id, slice_id, missing_key, strategy, "
        "strategy_level, status, round, attempt_count, backoff_attempts, "
        "missing_json, source_slice_ids_json, target_slice_ids_json, "
        "closure_slice_ids_json, handoff_json, previous_candidates_json, "
        "attempt_runs_json, fallback_origin, candidate_changed, lease_id, "
        "fence_token, next_at, escalated_at, last_error, created_at, "
        "updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (remediation_id, payload["task_id"], payload["workflow_id"],
         payload["slice_id"], payload["missing_key"], chosen_strategy,
         int(payload.get("strategy_level") or strategy_level(chosen_strategy)),
         status, int(round_no), int(attempt_count),
         int(payload.get("backoff_attempts") or 0),
         jdumps(payload.get("missing_requirements") or []),
         jdumps(payload.get("source_slice_ids") or []),
         jdumps(payload.get("target_slice_ids") or []),
         jdumps(payload.get("closure_slice_ids") or []),
         jdumps(payload), jdumps(payload.get("previous_candidates") or {}),
         "{}", payload.get("fallback_origin"), 0, lease_id, int(fence),
         payload.get("next_at"), payload.get("escalated_at"),
         payload.get("last_error"), stamp, stamp))
    state = _get_state_by_id(conn, remediation_id) or {}
    state["trigger"] = trigger
    state["missing_blocks"] = list(payload.get("missing_blocks") or [])
    state["consuming"] = payload.get("consuming") or {}
    state["execution_no"] = payload.get("execution_no")
    return state


def _update_state(conn: sqlite3.Connection, remediation_id: str, *,
                  fields: dict, expressions: tuple = (), now: str) -> None:
    sets = [f"{key}=?" for key in fields] + [expr for expr, _ in expressions]
    values = list(fields.values())
    for _expr, params in expressions:
        values.extend(params)
    sets.append("updated_at=?")
    values.append(now)
    values.append(remediation_id)
    conn.execute(
        f"UPDATE evidence_remediations SET {', '.join(sets)} "
        "WHERE remediation_id=?", (*values,))


def _record_attempt_rows(conn: sqlite3.Connection, payload: dict, *,
                         remediation_id: str, round_no: int,
                         now: str) -> dict[str, str]:
    mapping: dict[str, str] = {}
    strategy = str(payload.get("strategy") or STRATEGY)
    for tid in payload.get("target_slice_ids") or []:
        attempt_no = _slice_attempt_count(
            conn, payload["workflow_id"], tid, strategy) + 1
        attempt_id = "evra_" + hashlib.sha1(
            f"{remediation_id}|{tid}|{attempt_no}|{round_no}".encode("utf-8")
        ).hexdigest()[:20]
        conn.execute(
            "INSERT INTO evidence_remediation_attempts ("
            "attempt_id, remediation_id, task_id, workflow_id, slice_id, "
            "strategy, attempt_no, round, status, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (attempt_id, remediation_id, payload["task_id"],
             payload["workflow_id"], tid, strategy, attempt_no, round_no,
             "started", now, now))
        mapping[tid] = attempt_id
    return mapping


def _reset_slice(conn: sqlite3.Connection, wid: str, sid: str, *,
                 feedback: str | None, now: str,
                 cause: str = CAUSE) -> None:
    row = _raw_slice(conn, wid, sid)
    if row is None:
        return
    status = _slice_status(row)
    if status == "pending" and not row.get("run_id") and not row.get("lease_id"):
        fields = step_recovery.pending_reset_fields(
            cause, feedback=feedback)
        workflow_state.update_step_fields(
            conn, wid, sid, fields, from_statuses=("pending",), now=now)
        return
    step_recovery.requeue_step(
        conn, wid, sid, cause=cause, feedback=feedback, now=now)


def _starter_for(conn: sqlite3.Connection, wid: str, remediation_id: str,
                 request_id: str | None = None):
    from . import runs as runs_service

    def starter(role, task_id, prompt, step, commit=True):
        slice_id = str(step.get("slice_id") or step.get("step_id") or "")
        return runs_service.create_run(
            conn, role, task_id, prompt=prompt, step_id=slice_id,
            workflow_id=wid, slice_key=step.get("cycle_key"),
            stage=step.get("stage"), origin=RUN_ORIGIN,
            request_id=request_id, commit=commit,
            requested_session_mode=FRESH_WITH_HANDOFF)

    return starter


def _start_attempts(conn: sqlite3.Connection, wid: str,
                    remediation_id: str, *, targets: set[str], starter=None,
                    now: str) -> dict[str, str]:
    """Dispatch the reset target Slice(s) via the plan/commit kernel."""
    from . import dispatch_plan

    wf = _workflow_row(conn, wid)
    if wf is None or str(wf.get("status") or "") != "running":
        return {}
    if starter is not None:
        # A four-argument starter can commit independently of the Attempt.
        try:
            inspect.signature(starter).bind(None, None, None, None, commit=False)
        except (TypeError, ValueError) as exc:
            raise ConflictError("remediation starter must accept commit=False") from exc
    chosen_starter = starter or _starter_for(
        conn, wid, remediation_id, wf.get("request_id"))
    # The ordinary legacy advance commits independently and can dispatch
    # unrelated work. Recovery always uses the targeted transaction kernel.
    plan = dispatch_plan.build_plan(conn, wid, now=now, target_ids=targets)
    committed = dispatch_plan.commit_plan(
        conn, plan, starter=chosen_starter, commit=False, now=now)
    started = committed["started"]
    runs: dict[str, str] = {}
    for sid in started:
        row = _raw_slice(conn, wid, sid) or {}
        run_id = str(row.get("run_id") or "")
        if not run_id:
            raise ConflictError("remediation starter did not bind a Run")
        runs[sid] = run_id
    return runs


def _latest_for_slice(conn: sqlite3.Connection, wid: str,
                      slice_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM evidence_remediations WHERE workflow_id=? AND slice_id=? "
        "AND status NOT IN (?,?) ORDER BY updated_at DESC, rowid DESC LIMIT 1",
        (wid, slice_id, STATUS_COMPLETED, STATUS_FAILED)).fetchone()
    return _row_to_state(row)


def _payload_from_state(conn: sqlite3.Connection, wf: dict,
                        consuming_row: dict, pf: dict, state: dict, *,
                        now: str) -> dict:
    """Rebuild a remediation payload from persisted state + latest preflight."""
    wid = str(wf["id"])
    task_id = str(wf.get("task_id") or "")
    slice_id = str(consuming_row.get("slice_id") or consuming_row.get("step_id"))
    entries = _evidence_entries(pf)
    context_entries = _context_entries(pf)
    context_summary = context_repair.compact_entries(context_entries)
    handoff = state.get("handoff") if isinstance(
        state.get("handoff"), dict) else {}
    consuming = _slice_coords(conn, wid, consuming_row)
    strategy = str(state.get("strategy") or STRATEGY)
    payload = {
        "remediation_id": state.get("remediation_id"),
        "task_id": task_id,
        "execution_no": wf.get("execution_no"),
        "workflow_id": wid,
        "slice_id": slice_id,
        "consuming": consuming,
        "strategy": strategy,
        "strategy_level": strategy_level(strategy),
        "cause": _cause_for_strategy(strategy),
        "trigger": str(state.get("trigger") or "scan"),
        "fallback_origin": (pf.get("fallback_origin")
                            or state.get("fallback_origin") or "legacy"),
        "missing_requirements": _missing_requirements(pf, entries),
        "missing_blocks": list(pf.get("missing_blocks") or []),
        "source_slice_ids": list(state.get("source_slice_ids") or []),
        "target_slice_ids": list(state.get("target_slice_ids") or []),
        "closure_slice_ids": list(state.get("closure_slice_ids") or []),
        "reset_slice_ids": list(dict.fromkeys([
            *list(state.get("target_slice_ids") or []),
            *list(state.get("closure_slice_ids") or [])])),
        "previous_candidates": dict(state.get("previous_candidates") or {}),
        "required_real_evidence": True,
        "context_entries": context_summary,
        "rebuild_blocks": [item["block"] for item in context_summary],
        "rebuild_actions": list(handoff.get("rebuild_actions") or []),
        "rebuilt_blocks": list(handoff.get("rebuilt_blocks") or []),
        "now": now,
    }
    payload["missing_key"] = state.get("missing_key")
    rebuild = _with_expanded_targets(
        conn, wf, consuming_row, payload,
        base_targets=list(state.get("target_slice_ids") or []), expand=False)
    rebuild["remediation_id"] = state.get("remediation_id")
    rebuild["missing_key"] = state.get("missing_key")
    rebuild["strategy"] = strategy
    rebuild["strategy_level"] = strategy_level(strategy)
    return rebuild


def _failed_rounds_from(state: dict | None) -> list[int]:
    if not isinstance(state, dict):
        return []
    handoff = state.get("handoff") if isinstance(state.get("handoff"), dict) else {}
    rounds = handoff.get("failed_rounds") or state.get("failed_rounds") or []
    out: list[int] = []
    for item in rounds if isinstance(rounds, list) else []:
        try:
            value = int(item)
        except (TypeError, ValueError):
            continue
        if value not in out:
            out.append(value)
    return out


def _reset_missing_slices(conn: sqlite3.Connection, wid: str,
                          slice_ids, *, now: str,
                          cause: str = CAUSE) -> None:
    for sid in dict.fromkeys(str(sid) for sid in slice_ids if sid):
        row = _raw_slice(conn, wid, sid)
        if row is None:
            continue
        if _slice_status(row) == "running":
            run_id = str(row.get("run_id") or "")
            if run_id:
                try:
                    from . import runs as runs_service
                    runs_service.set_status(
                        conn, run_id, "failed", ended_at=now,
                        failure_class="evidence_remediation", commit=False)
                except Exception:  # noqa: BLE001 — reset still proceeds
                    pass
        if _slice_status(row) != "pending":
            step_recovery.requeue_step(
                conn, wid, str(sid), cause=cause, now=now)


def _candidate_artifacts_for_slice(
        conn: sqlite3.Connection, wid: str, task_id: str, tid: str,
        contract: dict, row: dict) -> list[dict]:
    """Collect real immutable digests from deliverables + Agent Evidence."""
    from . import deliverables as deliverables_service

    refs: list[str] = []
    for req in contract.get("requirements") or []:
        for ref in req.get("deliverables") or []:
            if str(ref) not in refs:
                refs.append(str(ref))
    for ref in contract.get("step_deliverables") or []:
        if str(ref) not in refs:
            refs.append(str(ref))
    for item in jloads(row.get("deliverables_json"), []) or []:
        if isinstance(item, dict):
            item_ref = str(item.get("ref") or item.get("path") or "").strip()
        else:
            item_ref = str(item or "").strip()
        if item_ref and item_ref not in refs:
            refs.append(item_ref)
    artifacts: list[dict] = []
    seen: set[tuple[str, str]] = set()

    def add(kind: str, ref: str, digest: object) -> None:
        value = str(digest or "").strip().lower()
        if value.startswith("sha256:"):
            value = value[len("sha256:"):]
        if not value or not ref:
            return
        key = (str(ref), value)
        if key in seen:
            return
        seen.add(key)
        artifacts.append({"kind": str(kind or "file"), "ref": str(ref),
                          "digest": value})

    run_id = str(row.get("run_id") or "").strip() or None
    for ref in refs:
        try:
            state = deliverables_service.resolve_contract_deliverable(
                conn, task_id, ref, run_id=run_id)
        except Exception:  # noqa: BLE001 — missing deliverable is not derivable
            continue
        if state.get("exists") and state.get("digest"):
            add(str(state.get("kind") or "file"), ref, state.get("digest"))

    try:
        ev_rows = context_packet._agent_evidence_batch(
            conn, workflow_id=wid, slice_ids=[tid]).get(tid, [])
    except Exception:  # noqa: BLE001
        ev_rows = []
    evidence_service = None
    for ev_row in ev_rows:
        payload = jloads(ev_row.get("payload_json"), [])
        items = payload if isinstance(payload, list) else (
            [payload] if isinstance(payload, dict) else [])
        for item in items:
            if not isinstance(item, dict):
                continue
            ref = str(item.get("ref") or item.get("path") or item.get("url")
                      or item.get("job_id") or "").strip()
            kind = str(item.get("kind") or "file")
            digest = item.get("sha256") or item.get("digest")
            if digest and ref:
                add(kind, ref, digest)
                continue
            if not ref:
                continue
            try:
                if evidence_service is None:
                    from . import evidence as evidence_service_module
                    evidence_service = evidence_service_module
                resolved = evidence_service.resolve(
                    conn, [item], task_id=task_id,
                    run_id=run_id or ev_row.get("run_id"))
            except Exception:  # noqa: BLE001 — unresolvable evidence is skipped
                continue
            for entry in resolved.as_entries():
                got = entry.get("sha256") or entry.get("digest")
                if got:
                    add(str(entry.get("kind") or kind),
                        str(entry.get("ref") or ref), got)
    return artifacts


def _derive_candidate_for_slice(
        conn: sqlite3.Connection, wid: str, task_id: str, tid: str,
        contract: dict, now: str) -> dict | None:
    """Derive + register one immutable candidate from real evidence/deliverables."""
    from . import evidence_release

    row = _raw_slice(conn, wid, tid)
    if row is None:
        return None
    exists = conn.execute(
        "SELECT 1 FROM candidate_versions WHERE workflow_id=? "
        "AND COALESCE(slice_id,'')=? LIMIT 1", (wid, tid)).fetchone()
    if exists is not None:
        return None
    artifacts = _candidate_artifacts_for_slice(
        conn, wid, task_id, tid, contract, row)
    if not artifacts:
        return None
    policy = contract.get("candidate_policy")
    policy = policy if isinstance(policy, dict) else {}
    allowed = list(policy.get("allowed_kinds")
                   or evidence_release.CANDIDATE_KINDS)
    source = str(policy.get("source") or "")
    preferred = str(policy.get("preferred_kind") or "")
    kind = ref = digest = manifest_digest = None
    artifacts_used: list[dict] = []
    force_manifest = (
        source == "findings_report"
        or (preferred == "manifest" and len(artifacts) != 1))
    if len(artifacts) == 1 and not force_manifest and "artifact" in allowed:
        item = artifacts[0]
        kind = "artifact"
        ref = f"artifact:{item['digest']}"
        digest = item["digest"]
        artifacts_used = artifacts
    elif "manifest" in allowed:
        sorted_items = sorted(
            artifacts, key=lambda item: (item["ref"], item["digest"]))
        canonical = json.dumps(
            sorted_items, sort_keys=True, ensure_ascii=False)
        manifest_digest = hashlib.sha256(
            canonical.encode("utf-8")).hexdigest()
        kind = "manifest"
        ref = f"manifest:{manifest_digest}"
        artifacts_used = sorted_items
    if kind is None or ref is None:
        return None
    registered = evidence_release.register_candidate(
        conn, wid, kind=kind, ref=ref, digest=digest,
        manifest_digest=manifest_digest, artifacts=artifacts_used,
        slice_id=tid, created_by="system", now=now, commit=False)
    return {
        "slice_id": tid,
        "kind": kind,
        "ref": ref,
        "candidate_version_id": registered.get("candidate_version_id"),
    }


def _derive_missing_candidates(conn: sqlite3.Connection, wf: dict,
                               data: dict, *, now: str) -> list[dict]:
    """L0: mechanically derive candidates for preflight target Slices."""
    wid = str(wf["id"])
    task_id = str(wf.get("task_id") or "")
    derived: list[dict] = []
    target_contracts = data.get("target_contracts") or {}
    for tid in data.get("candidate_derivation") or []:
        tid = str(tid or "")
        if not tid:
            continue
        info = target_contracts.get(tid) or {}
        contract = info.get("contract")
        if not isinstance(contract, dict):
            try:
                contract = evidence_contract.runtime_slice_contract(
                    conn, wid, tid)
            except Exception:  # noqa: BLE001
                contract = None
        if not isinstance(contract, dict):
            continue
        item = _derive_candidate_for_slice(
            conn, wid, task_id, tid, contract, now)
        if item is not None:
            derived.append(item)
    return derived


def _begin_round(conn: sqlite3.Connection, wf: dict, payload: dict,
                 consuming: dict, existing: dict | None, *,
                 round_no: int, strategy: str, trigger: str, now: str,
                 starter=None, start_attempts: bool = True,
                 allow_running_slice: str | None = None) -> dict:
    """Acquire the fenced lease and start one remediation round/Attempts."""
    wid = str(wf["id"])
    task_id = str(wf.get("task_id") or "")
    slice_id = str(payload.get("slice_id")
                   or consuming.get("slice_id") or "")
    data = dict(payload)
    level = strategy_level(strategy)
    data.update({
        "workflow_id": wid,
        "task_id": task_id,
        "slice_id": slice_id,
        "execution_no": wf.get("execution_no"),
        "strategy": strategy,
        "strategy_level": level,
        "trigger": trigger,
        "round": round_no,
        "next_at": None,
        "consuming": consuming or data.get("consuming") or {},
        "missing_requirements": list(
            data.get("missing_requirements")
            or (existing or {}).get("missing_requirements") or []),
    })
    data["missing_blocks"] = list(
        data.get("missing_blocks")
        or (existing or {}).get("missing_blocks") or [])
    if existing is not None:
        data.setdefault("remediation_id", existing.get("remediation_id"))
        data.setdefault("missing_key", existing.get("missing_key"))
        if not data.get("failed_rounds"):
            data["failed_rounds"] = _failed_rounds_from(existing)
    data["cause"] = _cause_for_strategy(strategy)
    data["handoff"] = None
    data["handoff"] = render_handoff(data)
    targets = list(data.get("target_slice_ids") or [])
    reset_ids = list(data.get("reset_slice_ids") or [])

    lease = None
    if existing is not None and existing.get("lease_id"):
        _release_lease(conn, existing)
    try:
        lease = leases.acquire(
            conn, "workflow",
            f"evidence_remediation:{wid}:{data.get('missing_key')}",
            holder_type="system", holder="evidence_remediation",
            ttl_seconds=getattr(config, "LEASE_TTL_SECONDS", 600),
            meta={"task_id": task_id, "workflow_id": wid,
                  "slice_id": slice_id,
                  "remediation_id": data.get("remediation_id")},
            commit=False)
    except ConflictError:
        return {
            "status": "in_progress", "handled": True,
            "remediation_id": (existing or {}).get("remediation_id"),
            "target_slice_ids": targets,
            "round": round_no,
            "strategy": strategy,
            "strategy_level": level,
        }
    lease_id = lease.get("id")
    fence = int(lease.get("fence") or 0)
    previous_strategy = data.get("previous_strategy")
    escalated_at = ((existing or {}).get("escalated_at")
                    if previous_strategy else None)

    if existing is None:
        data["backoff_attempts"] = int(data.get("backoff_attempts") or 0)
        state = _insert_state(
            conn, data, status=STATUS_ATTEMPT_STARTED,
            round_no=round_no, attempt_count=1,
            lease_id=lease_id, fence=fence, trigger=trigger)
    else:
        fields = {
            "status": STATUS_ATTEMPT_STARTED,
            "strategy": strategy,
            "strategy_level": level,
            "round": round_no,
            "attempt_count": int(existing.get("attempt_count") or 0) + 1,
            "missing_json": jdumps(data.get("missing_requirements") or []),
            "source_slice_ids_json": jdumps(
                data.get("source_slice_ids") or []),
            "target_slice_ids_json": jdumps(targets),
            "closure_slice_ids_json": jdumps(
                data.get("closure_slice_ids") or []),
            "handoff_json": jdumps(data),
            "previous_candidates_json": jdumps(
                existing.get("previous_candidates")
                or data.get("previous_candidates") or {}),
            "fallback_origin": data.get("fallback_origin"),
            "lease_id": lease_id,
            "fence_token": fence,
            "next_at": None,
            "last_error": None,
        }
        if previous_strategy and not existing.get("escalated_at"):
            fields["escalated_at"] = now
        elif escalated_at:
            fields["escalated_at"] = escalated_at
        _update_state(
            conn, existing["remediation_id"], fields=fields, now=now)
        state = _get_state_by_id(conn, existing["remediation_id"]) or existing
        state["trigger"] = trigger
        state["missing_blocks"] = list(data.get("missing_blocks") or [])
        state["consuming"] = consuming
        state["execution_no"] = wf.get("execution_no")

    state["trigger"] = trigger
    state["missing_blocks"] = list(data.get("missing_blocks") or [])
    state["consuming"] = consuming
    state["execution_no"] = wf.get("execution_no")

    # #507: L0 mechanical rebuild for non-evidence Context gaps before any
    # Slice reset/rerun. Derived blocks/entry materials/split plan/working set
    # are rebuilt idempotently from canonical data; no extra Slice is needed
    # when the rebuild resolves the gap.
    rebuild = None
    if data.get("context_entries") or data.get("rebuild_actions"):
        try:
            fresh_row = _raw_slice(conn, wid, slice_id) or {}
            rebuild = context_repair.repair_context(
                conn, wid, fresh_row, data.get("context_entries") or [],
                now=now)
        except Exception as exc:  # noqa: BLE001 — rebuild errors escalate below
            rebuild = {"applied": [], "rebuilt_blocks": [], "changed": False,
                       "errors": [str(exc)[:300]]}
        data["rebuild_actions"] = list(rebuild.get("applied") or [])
        data["rebuilt_blocks"] = list(rebuild.get("rebuilt_blocks") or [])
        data["handoff"] = render_handoff(data)
        _update_state(
            conn, state["remediation_id"],
            fields={"handoff_json": jdumps(data)}, now=now)
        state["handoff"] = data
        state["rebuild_actions"] = data["rebuild_actions"]
        state["rebuilt_blocks"] = data["rebuilt_blocks"]

    if existing is None:
        _emit_event(
            conn, EVENT_STARTED, task_id=task_id, workflow_id=wid,
            execution_no=wf.get("execution_no"), consuming=consuming,
            payload=_event_payload(
                state, outcome="started", strategy=strategy,
                round_no=round_no, next_at=None))

    if rebuild is not None:
        pf_after = context_preflight.preflight_slice(
            conn, workflow_id=wid, slice_id=slice_id,
            task_id=task_id or None,
            role_slug=str(consuming.get("role_slug") or "") or None)
        if pf_after.get("ok"):
            # Repaired mechanically: return the consuming Slice to pending so
            # the scheduler/advance dispatches verify/downstream automatically.
            _reset_slice(
                conn, wid, slice_id, feedback=None, now=now,
                cause=_cause_for_strategy(strategy))
            current = _get_state_by_id(
                conn, state["remediation_id"]) or state
            current["trigger"] = trigger
            current["missing_blocks"] = list(data.get("missing_blocks") or [])
            current["consuming"] = consuming
            current["execution_no"] = wf.get("execution_no")
            current["handoff"] = data
            _emit_event(
                conn, EVENT_ATTEMPT, task_id=task_id, workflow_id=wid,
                execution_no=wf.get("execution_no"), consuming=consuming,
                payload=_event_payload(
                    state, outcome="rebuilt",
                    attempt=int(state.get("attempt_count") or 0),
                    strategy=strategy, round_no=round_no, next_at=None))
            completed = _complete_state(
                conn, current, wf,
                _raw_slice(conn, wid, slice_id) or {}, now=now)
            return {
                **completed,
                "handled": True,
                "rebuilt": True,
                "rebuild_actions": data.get("rebuild_actions") or [],
                "rebuilt_blocks": data.get("rebuilt_blocks") or [],
                "target_slice_ids": [],
            }
        if not targets:
            current = _get_state_by_id(
                conn, state["remediation_id"]) or state
            current["trigger"] = trigger
            current["missing_blocks"] = list(data.get("missing_blocks") or [])
            current["consuming"] = consuming
            current["execution_no"] = wf.get("execution_no")
            current["handoff"] = data
            exhausted = _budget_exhausted_result(
                conn, wf, data, consuming, existing=current, now=now,
                trigger=trigger, starter=starter,
                start_attempts=start_attempts,
                allow_running_slice=allow_running_slice,
                failure_reason="context_rebuild_unresolved")
            exhausted["rebuild_actions"] = data.get("rebuild_actions") or []
            exhausted["rebuilt_blocks"] = data.get("rebuilt_blocks") or []
            return exhausted

    # #500 L0: derive + register immutable candidates from real evidence /
    # deliverables when the preflight only lacks candidate_version. No fake
    # evidence and no new producer Slice/Attempt when the candidate resolves
    # the gap.
    if data.get("candidate_derivation"):
        try:
            derived = _derive_missing_candidates(conn, wf, data, now=now)
        except Exception as exc:  # noqa: BLE001 — fall through to rerun path
            derived = []
            _update_state(
                conn, state["remediation_id"],
                fields={"last_error": f"candidate_derivation_failed:{exc}"[:500]},
                now=now)
        if derived:
            data["derived_candidates"] = derived
            data["handoff"] = render_handoff(data)
            _update_state(
                conn, state["remediation_id"],
                fields={"handoff_json": jdumps(data)}, now=now)
            state["handoff"] = data
            pf_after = context_preflight.preflight_slice(
                conn, workflow_id=wid, slice_id=slice_id,
                task_id=task_id or None,
                role_slug=str(consuming.get("role_slug") or "") or None)
            if pf_after.get("ok"):
                _reset_slice(
                    conn, wid, slice_id, feedback=None, now=now,
                    cause=_cause_for_strategy(strategy))
                current = _get_state_by_id(
                    conn, state["remediation_id"]) or state
                current["trigger"] = trigger
                current["missing_blocks"] = list(data.get("missing_blocks") or [])
                current["consuming"] = consuming
                current["execution_no"] = wf.get("execution_no")
                current["handoff"] = data
                _emit_event(
                    conn, EVENT_ATTEMPT, task_id=task_id, workflow_id=wid,
                    execution_no=wf.get("execution_no"), consuming=consuming,
                    payload=_event_payload(
                        state, outcome="candidate_derived",
                        attempt=int(state.get("attempt_count") or 0),
                        strategy=strategy, round_no=round_no, next_at=None,
                        extra={"derived_candidates": derived}))
                completed = _complete_state(
                    conn, current, wf,
                    _raw_slice(conn, wid, slice_id) or {}, now=now)
                return {
                    **completed,
                    "handled": True,
                    "rebuilt": True,
                    "candidate_derived": True,
                    "derived_candidates": derived,
                    "target_slice_ids": [],
                }

    attempt_rows = _record_attempt_rows(
        conn, data, remediation_id=state["remediation_id"],
        round_no=round_no, now=now)

    target_set = set(targets)
    cause = _cause_for_strategy(strategy)
    for sid in reset_ids:
        feedback = data["handoff"] if sid in target_set else None
        _reset_slice(conn, wid, str(sid), feedback=feedback, now=now,
                     cause=cause)

    runs = (_start_attempts(
        conn, wid, state["remediation_id"], targets=target_set,
        starter=starter, now=now) if start_attempts and target_set else {})
    for sid, attempt_id in attempt_rows.items():
        run_id = runs.get(sid)
        if run_id:
            conn.execute(
                "UPDATE evidence_remediation_attempts SET run_id=?, "
                "status='dispatched', updated_at=? WHERE attempt_id=?",
                (run_id, now, attempt_id))
        else:
            conn.execute(
                "UPDATE evidence_remediation_attempts SET status=?, "
                "updated_at=? WHERE attempt_id=?",
                ("deferred" if start_attempts else "queued", now,
                 attempt_id))
    if runs:
        _update_state(
            conn, state["remediation_id"],
            fields={"attempt_runs_json": jdumps(runs)}, now=now)
        state["attempt_runs"] = runs
    _emit_event(
        conn, EVENT_ATTEMPT, task_id=task_id, workflow_id=wid,
        execution_no=wf.get("execution_no"), consuming=consuming,
        payload=_event_payload(
            state, outcome=("dispatched" if runs else "queued"),
            attempt=int(state.get("attempt_count") or 0),
            attempt_runs=runs, strategy=strategy, round_no=round_no,
            next_at=None,
            extra=({"previous_strategy": previous_strategy}
                   if previous_strategy else None)))
    result = {
        "status": STATUS_ATTEMPT_STARTED,
        "handled": True,
        "remediation_id": state["remediation_id"],
        "target_slice_ids": targets,
        "reset_slice_ids": reset_ids,
        "round": round_no,
        "strategy": strategy,
        "strategy_level": level,
        "attempts": runs or {sid: attempt_id
                             for sid, attempt_id in attempt_rows.items()},
        "rebuild_actions": data.get("rebuild_actions") or [],
        "rebuilt_blocks": data.get("rebuilt_blocks") or [],
    }
    if previous_strategy:
        result["escalated"] = True
        result["previous_strategy"] = previous_strategy
    return result


def _budget_exhausted_result(conn: sqlite3.Connection, wf: dict, payload: dict,
                             consuming: dict, *, existing: dict | None,
                             now: str, trigger: str,
                             starter=None, start_attempts: bool = True,
                             allow_running_slice: str | None = None,
                             failure_reason: str | None = None) -> dict:
    """Record round exhaustion, escalate the ladder or schedule backoff.

    Never creates a HumanTodo/manual wait and never fabricates evidence.
    """
    wid = str(wf["id"])
    task_id = str(wf.get("task_id") or "")
    base = dict(payload or {})
    base.setdefault("workflow_id", wid)
    base.setdefault("task_id", task_id)
    base.setdefault("slice_id", str(
        consuming.get("slice_id") if consuming else "") or (
            base.get("slice_id") or ""))
    if existing is not None:
        base["remediation_id"] = (existing.get("remediation_id")
                                  or base.get("remediation_id"))
        base["missing_key"] = (existing.get("missing_key")
                               or base.get("missing_key"))
        base.setdefault("missing_requirements",
                        existing.get("missing_requirements") or [])
        base.setdefault("missing_blocks", existing.get("missing_blocks") or [])
        base.setdefault("source_slice_ids", existing.get("source_slice_ids") or [])
        base.setdefault("target_slice_ids", existing.get("target_slice_ids") or [])
        base.setdefault("closure_slice_ids", existing.get("closure_slice_ids") or [])
        base.setdefault("fallback_origin", existing.get("fallback_origin"))
        base["consuming"] = consuming or existing.get("consuming") or {}
    base.setdefault("consuming", consuming or {})
    if not base.get("consuming"):
        base["consuming"] = _slice_coords(
            conn, wid, _raw_slice(conn, wid, str(base.get("slice_id") or "")))
    consuming = base.get("consuming") or consuming
    exhausted_strategy = str(
        (existing or {}).get("strategy") or base.get("strategy") or STRATEGY)
    exhausted_level = strategy_level(exhausted_strategy)
    exhausted_targets = list(
        base.get("target_slice_ids")
        or (existing or {}).get("target_slice_ids") or [])
    round_exhausted = int(
        (existing or {}).get("round") or base.get("round") or 1)
    attempt_no = int(
        (existing or {}).get("attempt_count")
        or base.get("attempt_count") or 0)

    if existing is None:
        base["strategy"] = exhausted_strategy
        base["strategy_level"] = exhausted_level
        state = _insert_state(
            conn, base, status=STATUS_BUDGET_EXHAUSTED,
            round_no=round_exhausted, attempt_count=0, trigger=trigger)
        state["trigger"] = trigger
        state["missing_blocks"] = list(base.get("missing_blocks") or [])
        state["consuming"] = consuming
        state["execution_no"] = wf.get("execution_no")
        _emit_event(
            conn, EVENT_STARTED, task_id=task_id, workflow_id=wid,
            execution_no=wf.get("execution_no"), consuming=consuming,
            payload=_event_payload(state, outcome="started"))
        _emit_event(
            conn, EVENT_ATTEMPT, task_id=task_id, workflow_id=wid,
            execution_no=wf.get("execution_no"), consuming=consuming,
            payload=_event_payload(
                state, outcome="budget_exhausted", attempt=0,
                strategy=exhausted_strategy, round_no=round_exhausted))
    else:
        state = existing
        _release_lease(conn, existing)
        if str(existing.get("status") or "") not in SCHEDULED_STATUSES:
            old_view = dict(existing)
            old_view["strategy"] = exhausted_strategy
            old_view["strategy_level"] = exhausted_level
            old_view["trigger"] = trigger
            old_view["missing_blocks"] = list(base.get("missing_blocks") or [])
            _emit_event(
                conn, EVENT_ATTEMPT, task_id=task_id, workflow_id=wid,
                execution_no=wf.get("execution_no"), consuming=consuming,
                payload=_event_payload(
                    old_view, outcome="budget_exhausted",
                    attempt=attempt_no, strategy=exhausted_strategy,
                    round_no=round_exhausted, next_at=None))

    if exhausted_level >= 3:
        next_strategy_name = STRATEGY_BACKOFF
        next_level = 3
        escalated = False
    else:
        next_strategy_name, next_level = next_strategy(exhausted_strategy)
        escalated = next_strategy_name != exhausted_strategy

    next_payload = dict(base)
    next_payload["strategy"] = next_strategy_name
    next_payload["strategy_level"] = next_level
    next_payload["round"] = round_exhausted + 1
    next_payload["trigger"] = trigger
    next_payload["previous_strategy"] = (
        exhausted_strategy if escalated
        else (existing or {}).get("handoff", {}).get("previous_strategy")
        if isinstance((existing or {}).get("handoff"), dict) else None)
    failed_rounds = _failed_rounds_from(existing)
    if round_exhausted not in failed_rounds:
        failed_rounds.append(round_exhausted)
    next_payload["failed_rounds"] = failed_rounds
    base_targets = exhausted_targets or list(next_payload.get("target_slice_ids") or [])
    if next_level >= 2:
        next_payload = _with_expanded_targets(
            conn, wf, _raw_slice(conn, wid, str(base.get("slice_id") or "")) or {},
            next_payload, base_targets=base_targets, expand=True)
    else:
        next_payload = _with_expanded_targets(
            conn, wf, _raw_slice(conn, wid, str(base.get("slice_id") or "")) or {},
            next_payload, base_targets=base_targets, expand=False)
    expanded_targets = list(next_payload.get("target_slice_ids") or [])
    expanded_added = list(next_payload.get("expanded_slice_ids") or [])
    immediate = bool(next_level == 2 and expanded_added and start_attempts)

    previous_backoff = int((existing or {}).get("backoff_attempts") or 0)
    if immediate:
        backoff_attempts = previous_backoff
        delay = 0.0
        schedule_at = None
    else:
        backoff_attempts = previous_backoff + 1
        delay = backoff_seconds(backoff_attempts)
        schedule_at = _add_seconds(now, delay)

    fields = {
        "status": STATUS_BUDGET_EXHAUSTED,
        "strategy": next_strategy_name,
        "strategy_level": next_level,
        "round": round_exhausted + 1,
        "attempt_count": attempt_no if existing is not None else 0,
        "backoff_attempts": backoff_attempts,
        "next_at": schedule_at,
        "missing_json": jdumps(next_payload.get("missing_requirements") or []),
        "source_slice_ids_json": jdumps(
            next_payload.get("source_slice_ids") or []),
        "target_slice_ids_json": jdumps(expanded_targets),
        "closure_slice_ids_json": jdumps(
            next_payload.get("closure_slice_ids") or []),
        "handoff_json": jdumps(next_payload),
        "fallback_origin": next_payload.get("fallback_origin"),
        "lease_id": None,
        "fence_token": 0,
        "last_error": (failure_reason or "max_attempts_exhausted")[:500],
    }
    if escalated:
        fields["escalated_at"] = now
    _update_state(
        conn, state["remediation_id"], fields=fields, now=now)
    updated = _get_state_by_id(conn, state["remediation_id"]) or state
    updated["trigger"] = trigger
    updated["missing_blocks"] = list(next_payload.get("missing_blocks") or [])
    updated["consuming"] = consuming
    updated["execution_no"] = wf.get("execution_no")

    _emit_event(
        conn, EVENT_ROUND_EXHAUSTED, task_id=task_id, workflow_id=wid,
        execution_no=wf.get("execution_no"), consuming=consuming,
        payload=_event_payload(
            updated, outcome="round_exhausted",
            attempt=attempt_no, strategy=exhausted_strategy,
            round_no=round_exhausted, next_at=schedule_at,
            extra={
                "failed_strategy": exhausted_strategy,
                "failed_strategy_level": exhausted_level,
                "exhausted_target_slice_ids": exhausted_targets,
                "next_strategy": next_strategy_name,
                "expanded_slice_ids": expanded_added,
                "backoff_seconds": delay,
                "backoff_attempts": backoff_attempts,
                "reason": failure_reason or "max_attempts_exhausted",
            }))
    if escalated:
        _emit_event(
            conn, EVENT_ESCALATED, task_id=task_id, workflow_id=wid,
            execution_no=wf.get("execution_no"), consuming=consuming,
            payload=_event_payload(
                updated, outcome="escalated",
                attempt=attempt_no, strategy=next_strategy_name,
                round_no=round_exhausted + 1, next_at=schedule_at,
                extra={
                    "previous_strategy": exhausted_strategy,
                    "previous_strategy_level": exhausted_level,
                    "exhausted_round": round_exhausted,
                    "expanded_slice_ids": expanded_added,
                    "next_at": schedule_at,
                }))
    if immediate:
        next_payload["failed_rounds"] = failed_rounds
        next_payload["previous_strategy"] = (
            exhausted_strategy if escalated else next_payload.get("previous_strategy"))
        result = _begin_round(
            conn, wf, next_payload, consuming, updated,
            round_no=round_exhausted + 1, strategy=next_strategy_name,
            trigger=trigger, now=now, starter=starter,
            start_attempts=start_attempts,
            allow_running_slice=allow_running_slice)
        result["escalated"] = bool(escalated or result.get("escalated"))
        if escalated:
            result["previous_strategy"] = exhausted_strategy
        return result

    _emit_event(
        conn, EVENT_SCHEDULED, task_id=task_id, workflow_id=wid,
        execution_no=wf.get("execution_no"), consuming=consuming,
        payload=_event_payload(
            updated, outcome="scheduled",
            attempt=attempt_no, strategy=next_strategy_name,
            round_no=round_exhausted + 1, next_at=schedule_at,
            extra={
                "failed_strategy": exhausted_strategy,
                "expanded_slice_ids": expanded_added,
                "backoff_seconds": delay,
                "backoff_attempts": backoff_attempts,
                "reason": failure_reason or "max_attempts_exhausted",
            }))
    _reset_missing_slices(
        conn, wid,
        [base.get("slice_id"), *expanded_targets,
         *(next_payload.get("closure_slice_ids") or [])],
        now=now, cause=_cause_for_strategy(next_strategy_name))
    return {
        "status": STATUS_BUDGET_EXHAUSTED,
        "handled": True,
        "remediation_id": updated.get("remediation_id"),
        "target_slice_ids": expanded_targets,
        "expanded_slice_ids": expanded_added,
        "round": round_exhausted + 1,
        "exhausted_round": round_exhausted,
        "strategy": next_strategy_name,
        "strategy_level": next_level,
        "previous_strategy": exhausted_strategy if escalated else None,
        "escalated": bool(escalated),
        "next_at": schedule_at,
        "backoff_attempts": backoff_attempts,
        "max_attempts": max_attempts(),
    }


# ---------------------------------------------------------------------------
# Core apply
# ---------------------------------------------------------------------------


def _apply_locked(conn: sqlite3.Connection, wf: dict, consuming_row: dict,
                  pf: dict, *, starter=None, trigger: str = "scan",
                  now: str | None = None, start_attempts: bool = True,
                  allow_running_slice: str | None = None) -> dict:
    stamp = now or now_iso()
    wid = str(wf["id"])
    task_id = str(wf.get("task_id") or "")
    slice_id = str(consuming_row.get("slice_id") or consuming_row.get("step_id"))
    if str(wf.get("status") or "") != "running":
        return {"status": "noop", "reason": "workflow_not_running",
                "handled": False, "slice_id": slice_id}
    if not _task_active(conn, task_id):
        return {"status": "noop", "reason": "task_not_active",
                "handled": False, "slice_id": slice_id}
    if _workflow_paused(conn, wid):
        return {"status": "noop", "reason": "workflow_paused",
                "handled": False, "slice_id": slice_id}
    # Single-flight: an active remediation for this consuming Slice determines
    # progress even if the target Slices are currently pending/running/failed.
    active = _active_for_slice(conn, wid, slice_id)
    if active is not None:
        active_strategy = str(active.get("strategy") or STRATEGY)
        active_level = strategy_level(active_strategy)
        active_targets = list(active.get("target_slice_ids") or [])
        target_rows = [_raw_slice(conn, wid, sid) for sid in active_targets]
        target_failed = any(
            _slice_status(row) in ("failed", "rejected")
            for row in target_rows if row is not None)
        if not target_failed and any(
                _slice_status(row) in ("pending", "running")
                for row in target_rows if row is not None):
            return {
                "status": "in_progress", "handled": True,
                "remediation_id": active.get("remediation_id"),
                "target_slice_ids": active_targets,
                "round": int(active.get("round") or 0),
                "strategy": active_strategy,
                "strategy_level": active_level,
                "next_at": None,
            }
        active_done = all(
            _slice_status(row) in SOURCE_DONE_STATUSES
            for row in target_rows if row is not None)
        if active_level >= 3:
            exhausted_now = True
        else:
            exhausted_now = (target_failed or not active_done) or any(
                _slice_attempt_count(
                    conn, wid, sid, active_strategy) >= max_attempts()
                for sid in active_targets)
        if exhausted_now:
            payload, _skip = _plan_payload(
                conn, wf, consuming_row, pf, trigger=trigger, now=stamp,
                allow_running_slice=allow_running_slice)
            fresh_targets = _remaining_target_ids(
                conn, wid, consuming_row, pf, active_targets)
            fresh_entries = [*_evidence_entries(pf), *_context_entries(pf)]
            fresh_missing = _missing_requirements(pf, fresh_entries)
            fresh_blocks = list(pf.get("missing_blocks") or [])
            base_payload = payload or {
                "remediation_id": active.get("remediation_id"),
                "task_id": task_id,
                "workflow_id": wid,
                "slice_id": slice_id,
                "consuming": _slice_coords(conn, wid, consuming_row),
                "missing_key": active.get("missing_key"),
                "missing_requirements": (
                    fresh_missing or active.get("missing_requirements") or []),
                "missing_blocks": (
                    fresh_blocks or active.get("missing_blocks") or []),
                "source_slice_ids": fresh_targets,
                "target_slice_ids": fresh_targets,
                "closure_slice_ids": active.get("closure_slice_ids") or [],
                "fallback_origin": active.get("fallback_origin"),
                "strategy": active_strategy,
                "now": stamp,
            }
            if payload is not None:
                base_payload["target_slice_ids"] = fresh_targets
                base_payload["source_slice_ids"] = fresh_targets
            return _budget_exhausted_result(
                conn, wf, base_payload, base_payload.get("consuming") or {},
                existing=active, now=stamp, trigger=trigger,
                starter=starter, start_attempts=start_attempts,
                allow_running_slice=allow_running_slice,
                failure_reason=("attempt_failed" if target_failed
                                else "round_exhausted"))

    scheduled_existing = _latest_for_slice(conn, wid, slice_id)
    if (scheduled_existing is not None
            and str(scheduled_existing.get("status") or "") in SCHEDULED_STATUSES):
        wait_at = scheduled_existing.get("next_at")
        if wait_at and not _is_due(stamp, wait_at):
            return {
                "status": "in_progress", "handled": True,
                "scheduled": True,
                "remediation_id": scheduled_existing.get("remediation_id"),
                "target_slice_ids": list(
                    scheduled_existing.get("target_slice_ids") or []),
                "round": int(scheduled_existing.get("round") or 0),
                "strategy": scheduled_existing.get("strategy"),
                "strategy_level": strategy_level(
                    scheduled_existing.get("strategy")),
                "next_at": wait_at,
            }
    payload, skip = _plan_payload(
        conn, wf, consuming_row, pf, trigger=trigger, now=stamp,
        allow_running_slice=allow_running_slice)
    if payload is None:
        if (scheduled_existing is not None
                and str(scheduled_existing.get("status") or "")
                in SCHEDULED_STATUSES):
            payload = _payload_from_state(
                conn, wf, consuming_row, pf, scheduled_existing, now=stamp)
        else:
            return {**skip, "handled": False, "slice_id": slice_id}
    consuming = payload.get("consuming") or {}
    existing = _latest_for_slice(conn, wid, slice_id)
    if existing is None:
        existing = _get_state(conn, wid, payload["missing_key"])
        if existing and existing["status"] in (STATUS_COMPLETED, STATUS_FAILED):
            # Preserve the old episode. The current locked preflight proves
            # the gap recurred, even at the same timestamp and coordinates.
            episode = uuid.uuid4().hex
            payload["missing_key"] += ":" + episode
            payload["remediation_id"] = "evr_" + episode[:20]
            existing = None
    if existing is not None:
        status = str(existing.get("status") or "")
        if status in ACTIVE_STATUSES:
            strategy = str(existing.get("strategy") or STRATEGY)
            level = strategy_level(strategy)
            payload["missing_key"] = existing.get("missing_key")
            payload["remediation_id"] = existing.get("remediation_id")
            payload["strategy"] = strategy
            payload["strategy_level"] = level
            base_targets = _remaining_target_ids(
                conn, wid, consuming_row, pf,
                list(existing.get("target_slice_ids")
                     or payload.get("target_slice_ids") or []))
            payload = _with_expanded_targets(
                conn, wf, consuming_row, payload,
                base_targets=base_targets, expand=(level >= 2))
            payload["strategy"] = strategy
            payload["strategy_level"] = level
            payload["previous_strategy"] = (
                (existing.get("handoff") or {}).get("previous_strategy")
                if isinstance(existing.get("handoff"), dict) else None)
            if level > 1 and not payload.get("previous_strategy"):
                payload["previous_strategy"] = STRATEGY
            payload["failed_rounds"] = _failed_rounds_from(existing)
            targets = list(payload.get("target_slice_ids") or [])
            if level < 3 and any(
                    _slice_attempt_count(conn, wid, sid, strategy)
                    >= max_attempts() for sid in targets):
                return _budget_exhausted_result(
                    conn, wf, payload, consuming, existing=existing,
                    now=stamp, trigger=trigger, starter=starter,
                    start_attempts=start_attempts,
                    allow_running_slice=allow_running_slice)
            return _begin_round(
                conn, wf, payload, consuming, existing,
                round_no=int(existing.get("round") or 0) + 1,
                strategy=strategy, trigger=trigger, now=stamp,
                starter=starter, start_attempts=start_attempts,
                allow_running_slice=allow_running_slice)
        if status in SCHEDULED_STATUSES:
            next_at = existing.get("next_at")
            if next_at and not _is_due(stamp, next_at):
                return {
                    "status": "in_progress", "handled": True,
                    "scheduled": True,
                    "remediation_id": existing.get("remediation_id"),
                    "target_slice_ids": list(
                        existing.get("target_slice_ids") or []),
                    "round": int(existing.get("round") or 0),
                    "strategy": existing.get("strategy"),
                    "strategy_level": strategy_level(existing.get("strategy")),
                    "next_at": next_at,
                }
            strategy = str(existing.get("strategy") or STRATEGY)
            level = strategy_level(strategy)
            payload["missing_key"] = existing.get("missing_key")
            payload["remediation_id"] = existing.get("remediation_id")
            payload["strategy"] = strategy
            payload["strategy_level"] = level
            base_targets = _remaining_target_ids(
                conn, wid, consuming_row, pf,
                list(existing.get("target_slice_ids")
                     or payload.get("target_slice_ids") or []))
            payload = _with_expanded_targets(
                conn, wf, consuming_row, payload,
                base_targets=base_targets, expand=(level >= 2))
            payload["strategy"] = strategy
            payload["strategy_level"] = level
            payload["previous_strategy"] = (
                (existing.get("handoff") or {}).get("previous_strategy")
                if isinstance(existing.get("handoff"), dict) else None)
            if level > 1 and not payload.get("previous_strategy"):
                payload["previous_strategy"] = STRATEGY
            payload["failed_rounds"] = _failed_rounds_from(existing)
            targets = list(payload.get("target_slice_ids") or [])
            if level < 3 and any(
                    _slice_attempt_count(conn, wid, sid, strategy)
                    >= max_attempts() for sid in targets):
                return _budget_exhausted_result(
                    conn, wf, payload, consuming, existing=existing,
                    now=stamp, trigger=trigger, starter=starter,
                    start_attempts=start_attempts,
                    allow_running_slice=allow_running_slice)
            return _begin_round(
                conn, wf, payload, consuming, existing,
                round_no=int(existing.get("round") or 0) + 1,
                strategy=strategy, trigger=trigger, now=stamp,
                starter=starter, start_attempts=start_attempts,
                allow_running_slice=allow_running_slice)

    strategy = str(payload.get("strategy") or STRATEGY)
    payload["strategy"] = strategy
    payload["strategy_level"] = strategy_level(strategy)
    payload["cause"] = _cause_for_strategy(strategy)
    targets = list(payload.get("target_slice_ids") or [])
    if any(_slice_attempt_count(conn, wid, sid, strategy)
           >= max_attempts() for sid in targets):
        return _budget_exhausted_result(
            conn, wf, payload, consuming, existing=existing,
            now=stamp, trigger=trigger, starter=starter,
            start_attempts=start_attempts,
            allow_running_slice=allow_running_slice)
    return _begin_round(
        conn, wf, payload, consuming, None, round_no=1,
        strategy=strategy, trigger=trigger, now=stamp,
        starter=starter, start_attempts=start_attempts,
        allow_running_slice=allow_running_slice)


# ---------------------------------------------------------------------------
# Completion / reconciliation
# ---------------------------------------------------------------------------


def _close_context_failure_cards(conn: sqlite3.Connection, wid: str, *,
                                 slice_id: str | None = None,
                                 now: str | None = None) -> list[str]:
    """Close historical deterministic-missing failure cards (#509)."""
    try:
        from . import step_failure
        return step_failure.resolve_context_missing_cards(
            conn, workflow_id=wid, slice_id=slice_id, by="system",
            note="auto_remediation_completed", now=now)
    except Exception:  # noqa: BLE001 — card cleanup must not break remediation
        return []


def _complete_state(conn: sqlite3.Connection, state: dict, wf: dict,
                    consuming_row: dict, *, now: str) -> dict:
    wid = str(state.get("workflow_id") or wf["id"])
    task_id = str(state.get("task_id") or wf.get("task_id") or "")
    previous = state.get("previous_candidates") or {}
    current = _candidate_snapshot(
        conn, wid, list(previous) or list(state.get("target_slice_ids") or []))
    candidate_changed = current != previous
    old_attempt = int(state.get("attempt_count") or 0)
    old_round = int(state.get("round") or 0)
    old_strategy = str(state.get("strategy") or STRATEGY)
    _release_lease(conn, state)
    # #506: success clears consecutive failure/backoff counters and pending
    # schedule while keeping historical round/strategy readable.
    _update_state(
        conn, state["remediation_id"],
        fields={"status": STATUS_COMPLETED,
                "candidate_changed": 1 if candidate_changed else 0,
                "lease_id": None, "fence_token": 0,
                "attempt_count": 0,
                "backoff_attempts": 0,
                "next_at": None,
                "last_error": None,
                "completed_at": now},
        now=now)
    updated = _get_state_by_id(conn, state["remediation_id"]) or state
    updated["consuming"] = (
        state.get("consuming") or _slice_coords(conn, wid, consuming_row))
    updated["trigger"] = state.get("trigger") or "scan"
    consuming = updated["consuming"]
    _emit_event(
        conn, EVENT_COMPLETED, task_id=task_id, workflow_id=wid,
        execution_no=wf.get("execution_no") or state.get("execution_no"),
        consuming=consuming,
        payload=_event_payload(
            updated, outcome="completed",
            attempt=old_attempt, strategy=old_strategy, round_no=old_round,
            next_at=None, candidate_changed=candidate_changed,
            extra={"backoff_cleared": True, "counters_cleared": True}))
    _close_context_failure_cards(
        conn, wid,
        slice_id=str(consuming_row.get("slice_id")
                     or state.get("slice_id") or "") or None,
        now=now)
    return {
        "status": STATUS_COMPLETED,
        "remediation_id": state["remediation_id"],
        "candidate_changed": candidate_changed,
        "round": old_round,
        "strategy": old_strategy,
    }


def on_step_approved(conn: sqlite3.Connection, workflow_id: str,
                     step_id: str, *, now: str | None = None) -> list[dict]:
    """Close active remediations whose consuming verify just passed."""
    if not enabled():
        return []
    _ensure(conn)
    wf = _workflow_row(conn, workflow_id)
    if wf is None:
        return []
    stamp = now or now_iso()
    rows = conn.execute(
        "SELECT * FROM evidence_remediations WHERE workflow_id=? "
        "AND slice_id=? AND status NOT IN (?,?) ORDER BY created_at",
        (workflow_id, step_id, STATUS_COMPLETED, STATUS_FAILED)).fetchall()
    published: list[dict] = []
    consuming_row = _raw_slice(conn, workflow_id, step_id) or {}
    for raw in rows:
        state = _row_to_state(raw) or {}
        published.append(_complete_state(
            conn, state, wf, consuming_row, now=stamp))
    # Historical deterministic-missing cards auto-close once the consuming
    # Slice is approved, even when no active remediation row remains.
    _close_context_failure_cards(conn, workflow_id, slice_id=step_id, now=stamp)
    return published


def _reconcile_workflow(conn: sqlite3.Connection, wf: dict, *,
                        now: str) -> list[dict]:
    wid = str(wf["id"])
    rows = conn.execute(
        "SELECT * FROM evidence_remediations WHERE workflow_id=? "
        "AND status NOT IN (?,?) ORDER BY created_at",
        (wid, STATUS_COMPLETED, STATUS_FAILED)).fetchall()
    events: list[dict] = []
    for raw in rows:
        state = _row_to_state(raw) or {}
        consuming_row = _raw_slice(
            conn, wid, str(state.get("slice_id") or ""))
        if consuming_row is None:
            continue
        if _slice_status(consuming_row) in ("approved", "skipped"):
            events.append(_complete_state(
                conn, state, wf, consuming_row, now=now))
    return events


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------


def try_remediate(conn: sqlite3.Connection, *, workflow_id: str,
                  slice_id: str, preflight_result: dict | None = None,
                  starter=None, now: str | None = None,
                  trigger: str = "scan",
                  start_attempts: bool = True,
                  allow_running_slice: str | None = None) -> dict:
    """Attempt one automatic evidence remediation (fenced, idempotent)."""
    if not enabled():
        return {"status": "disabled", "handled": False}
    _ensure(conn)
    wf = _workflow_row(conn, workflow_id)
    if wf is None:
        return {"status": "noop", "reason": "workflow_not_found",
                "handled": False}
    consuming_row = _raw_slice(conn, workflow_id, slice_id)
    if consuming_row is None:
        return {"status": "noop", "reason": "slice_not_found",
                "handled": False}
    pf = preflight_result
    if pf is None:
        pf = context_preflight.preflight_slice(
            conn, workflow_id=workflow_id, slice_id=slice_id,
            task_id=str(wf.get("task_id") or "") or None,
            role_slug=str(consuming_row.get("role_slug") or "") or None)
    if not context_preflight.should_intercept(pf):
        return {"status": "noop", "reason": "preflight_not_interceptable",
                "handled": False}
    from .workflow_common import workflow_lifecycle_lock
    stamp = now or now_iso()
    with workflow_lifecycle_lock(
            conn, str(wf.get("task_id") or "") or None,
            required=False, wait_seconds=0.0,
            operation="evidence_remediation") as acquired:
        if not acquired:
            return {"status": "busy", "reason": "workflow_locked",
                    "handled": False}
        try:
            wf = _workflow_row(conn, workflow_id) or wf
            consuming_row = _raw_slice(conn, workflow_id, slice_id) or consuming_row
            # Re-check preflight inside the lock for stale plans.
            pf_locked = context_preflight.preflight_slice(
                conn, workflow_id=workflow_id, slice_id=slice_id,
                task_id=str(wf.get("task_id") or "") or None,
                role_slug=str(consuming_row.get("role_slug") or "") or None)
            if not context_preflight.should_intercept(pf_locked):
                conn.commit()
                return {"status": "noop", "reason": "preflight_resolved",
                        "handled": False}
            result = _apply_locked(
                conn, wf, consuming_row, pf_locked, starter=starter,
                trigger=trigger, now=stamp,
                start_attempts=start_attempts,
                allow_running_slice=allow_running_slice)
            conn.commit()
            return result
        except Exception:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            raise


def try_remediate_failure(conn: sqlite3.Connection, *, workflow_id: str,
                          wf: dict, step: dict, failure_class: str | None,
                          reason: str, now: str | None = None,
                          daemon=None) -> dict:
    """Failure-path hook for deterministic missing-context Slice failures.

    Only repairable evidence gaps are handled. Returns ``handled=True`` when
    the failure must not fall through to a terminal HumanTodo escalation.
    """
    if not enabled():
        return {"status": "disabled", "handled": False}
    if str(failure_class or "") != failure_taxonomy.FAILURE_CONTEXT_INPUT_MISSING:
        return {"status": "noop", "handled": False}
    slice_id = str(step.get("step_id") or step.get("slice_id") or "")
    if not slice_id:
        return {"status": "noop", "handled": False}
    pf = context_preflight.preflight_slice(
        conn, workflow_id=workflow_id, slice_id=slice_id,
        task_id=str(wf.get("task_id") or "") or None,
        role_slug=str(step.get("role_slug") or "") or None)
    if not context_preflight.should_intercept(pf):
        return {"status": "noop", "handled": False}
    if not _all_entries(pf):
        return {"status": "noop", "handled": False}
    result = try_remediate(
        conn, workflow_id=workflow_id, slice_id=slice_id,
        preflight_result=pf, now=now, trigger="failure",
        allow_running_slice=slice_id)
    status = str(result.get("status") or "")
    handled = status in (
        STATUS_ATTEMPT_STARTED, "in_progress", STATUS_BUDGET_EXHAUSTED,
        STATUS_EXHAUSTED, STATUS_COMPLETED)
    if handled:
        # Never leave the deterministically-missing consuming Slice running
        # after the failed attempt was taken over by remediation.
        row = _raw_slice(conn, workflow_id, slice_id)
        if row is not None and _slice_status(row) == "running":
            cause = _cause_for_strategy(result.get("strategy")
                                        or pf.get("strategy"))
            step_recovery.requeue_step(
                conn, workflow_id, slice_id, cause=cause, now=now or now_iso())
            conn.commit()
        result = {**result, "handled": True}
    return result


def _active_rows_for_workflow(conn: sqlite3.Connection, wid: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM evidence_remediations WHERE workflow_id=? "
        "AND status IN (?,?) ORDER BY created_at, rowid",
        (wid, *ACTIVE_STATUSES)).fetchall()
    return [item for item in (_row_to_state(raw) for raw in rows)
            if item is not None]


def is_attempt_target(conn: sqlite3.Connection, workflow_id: str,
                      slice_id: str) -> bool:
    """Whether ``slice_id`` is a current evidence-remediation target."""
    if not enabled():
        return False
    _ensure(conn)
    for state in _active_rows_for_workflow(conn, workflow_id):
        if slice_id in (state.get("target_slice_ids") or []):
            return True
    return False


def handle_attempt_failure(conn: sqlite3.Connection, *, workflow_id: str,
                           wf: dict, step: dict, reason: str = "",
                           failure_class: str | None = None,
                           now: str | None = None) -> dict:
    """Record a failed remediation Attempt without creating a HumanTodo.

    The failure is exhausted/escalated by the automatic escalation layer
    (#506); this fallback resets the deterministic missing Slices to pending
    and never falls through to terminal step_failure escalation.
    """
    if not enabled():
        return {"status": "disabled", "handled": False}
    _ensure(conn)
    stamp = now or now_iso()
    slice_id = str(step.get("step_id") or step.get("slice_id") or "")
    matched = [
        state for state in _active_rows_for_workflow(conn, workflow_id)
        if slice_id in (state.get("target_slice_ids") or [])]
    if not matched:
        return {"status": "noop", "handled": False}
    results = []
    for state in matched:
        consuming_row = _raw_slice(
            conn, workflow_id, str(state.get("slice_id") or "")) or {}
        payload = {
            **state,
            "workflow_id": workflow_id,
            "task_id": str(state.get("task_id") or wf.get("task_id") or ""),
            "slice_id": str(state.get("slice_id") or ""),
            "missing_key": state.get("missing_key"),
            "consuming": state.get("consuming")
            or _slice_coords(conn, workflow_id, consuming_row),
            "missing_requirements": state.get("missing_requirements") or [],
            "missing_blocks": state.get("missing_blocks") or [],
            "target_slice_ids": list(state.get("target_slice_ids") or []),
            "source_slice_ids": list(state.get("source_slice_ids") or []),
            "closure_slice_ids": list(state.get("closure_slice_ids") or []),
            "fallback_origin": state.get("fallback_origin"),
            "last_error": str(failure_class or reason or "attempt_failed")[:500],
            "now": stamp,
        }
        results.append(_budget_exhausted_result(
            conn, wf, payload, payload["consuming"], existing=state,
            now=stamp, trigger="failure",
            failure_reason=str(failure_class or reason or "attempt_failed")))
    return {
        "status": STATUS_BUDGET_EXHAUSTED,
        "handled": True,
        "results": results,
    }


def _reconcile_context_failure_cards(conn: sqlite3.Connection, wid: str,
                                     *, now: str) -> list[str]:
    """Close historical cards whose deterministic context gap is resolved."""
    from ..util import jloads
    closed: list[str] = []
    try:
        rows = conn.execute(
            "SELECT context FROM human_todos WHERE state='open' AND "
            "source='step_failure'").fetchall()
    except sqlite3.Error:
        return closed
    seen: set[str] = set()
    for raw in rows:
        context = jloads(raw["context"], {}) or {}
        if not isinstance(context, dict):
            continue
        if str(context.get("workflow_id") or "") != str(wid):
            continue
        if str(context.get("failure_class") or "") != (
                failure_taxonomy.FAILURE_CONTEXT_INPUT_MISSING):
            continue
        sid = str(context.get("step_id") or context.get("slice_id") or "")
        if not sid or sid in seen:
            continue
        seen.add(sid)
        row = _raw_slice(conn, wid, sid)
        if row is None:
            continue
        if _slice_status(row) in ("approved", "skipped"):
            closed.extend(_close_context_failure_cards(
                conn, wid, slice_id=sid, now=now))
            continue
        pf = context_preflight.preflight_slice(
            conn, workflow_id=wid, slice_id=sid,
            task_id=str(context.get("task_id") or "") or None,
            role_slug=str(context.get("role_slug") or "") or None)
        if pf.get("ok"):
            closed.extend(_close_context_failure_cards(
                conn, wid, slice_id=sid, now=now))
    return closed


_SCAN_CURSOR = "scheduler.evidence_remediation.cursor"


def _scan_page(conn, workflow_ids, limit, stamp):
    """Reserve a rotating page before locking, even if some leases are busy."""
    clauses = ["w.status='running'", "t.archived_at IS NULL",
               "t.status NOT IN ('done','closed')"]
    params: list[Any] = []
    if workflow_ids is not None:
        ids = [str(wid) for wid in workflow_ids if wid]
        if not ids:
            return []
        clauses.append("w.id IN (" + ",".join("?" for _ in ids) + ")")
        params.extend(ids)
    query = (
        "SELECT w.id, w.task_id, w.created_at, w.rowid AS seq, s.version "
        "FROM workflows w JOIN tasks t ON t.id=w.task_id "
        "LEFT JOIN workflow_schedule s ON s.workflow_id=w.id WHERE "
        + " AND ".join(clauses))
    if workflow_ids is not None:
        return conn.execute(query + " ORDER BY w.created_at,w.rowid LIMIT ?",
                            (*params, limit)).fetchall()

    previous = conn.execute(
        "SELECT value FROM settings WHERE key=?", (_SCAN_CURSOR,)).fetchone()
    cursor = jloads(previous["value"], []) if previous else []
    if not isinstance(cursor, list) or len(cursor) != 2:
        cursor = ["", 0]
    # Reserve at least half the budget for the ring, so even a permanent
    # backlog of due retries cannot starve new gaps or missed notifications.
    due = conn.execute(
        query + " AND w.id IN (SELECT workflow_id FROM evidence_remediations "
        "WHERE next_at IS NOT NULL AND next_at<=? AND status IN (?,?)) "
        "ORDER BY w.created_at,w.rowid LIMIT ?",
        (stamp, *SCHEDULED_STATUSES, limit // 2)).fetchall()
    page = conn.execute(
        query + " ORDER BY (w.created_at,w.rowid) <= (?,?), "
        "w.created_at,w.rowid LIMIT ?", (*cursor, limit + 1)).fetchall()
    if len(page) <= limit:
        return page
    chosen = {row["id"]: row for row in due}
    for row in page:
        chosen[row["id"]] = row
        if len(chosen) == limit:
            break
    owned = not conn.in_transaction
    conn.execute(
        "INSERT INTO settings(key,value,updated_at) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
        "updated_at=excluded.updated_at",
        (_SCAN_CURSOR, jdumps([row["created_at"], row["seq"]]), stamp))
    if owned:
        conn.commit()
    return list(chosen.values())


def _candidate(row):
    return (_slice_status(row) == "pending" or (
        _slice_status(row) == "failed" and row.get("failure_reason")
        == failure_taxonomy.FAILURE_CONTEXT_INPUT_MISSING))


def _scan_candidates(conn, wid, task_id):
    units = (readiness.load_slice_units(conn, wid)
             or readiness.load_step_units(conn, wid))
    hints, clean = context_preflight.scan_slices(
        conn, workflow_id=wid, task_id=task_id,
        slices=[row for row in units if _candidate(row)])
    return [sid for sid, pf in hints.items()
            if context_preflight.should_intercept(pf) and _all_entries(pf)], clean


def scan_workflows(conn: sqlite3.Connection, *, starter=None,
                   now: str | None = None, workflow_ids=None,
                   start_attempts: bool = True,
                   limit: int = 100, quiet: dict | None = None) -> dict:
    """Restart-safe idempotent scan for running workflows needing remediation."""
    report: dict[str, Any] = {
        "enabled": enabled(), "started": [], "in_progress": [],
        "skipped": [], "completed": [], "budget_exhausted": [],
        "escalated": [], "scheduled": [],
        "busy": [], "errors": [],
    }
    if not enabled():
        return report
    _ensure(conn)
    stamp = now or now_iso()
    rows = _scan_page(conn, workflow_ids, max(1, int(limit)), stamp)
    report["scanned"] = len(rows)
    if not rows:
        return report
    # A workflow may need reconciliation even when no new preflight fails.
    reconcile = {row[0] for row in conn.execute(
        "SELECT DISTINCT workflow_id FROM evidence_remediations "
        "WHERE status NOT IN (?,?)", (STATUS_COMPLETED, STATUS_FAILED))}
    for card in conn.execute(
            "SELECT context FROM human_todos WHERE state='open' "
            "AND source='step_failure'"):
        context = jloads(card[0], {})
        if isinstance(context, dict):
            reconcile.add(context.get("workflow_id"))
    # Only retain the previous page. Active repairs and failure cards always
    # reconcile, even when the graph is unchanged. Direct calls scan eagerly.
    if workflow_ids is not None or not start_attempts:
        quiet = None
    previous = quiet.copy() if quiet is not None else {}
    if quiet is not None:
        quiet.clear()
    from .workflow_common import workflow_lifecycle_lock
    for raw in rows:
        wid = str(raw["id"])
        task_id = str(raw["task_id"])
        version = raw["version"]
        reusable = quiet is not None and version is not None and wid not in reconcile
        if reusable and previous.get(wid) == version:
            quiet[wid] = version
            continue
        try:
            candidates, clean = _scan_candidates(conn, wid, task_id)
            if reusable and clean:
                quiet[wid] = version
        except Exception as exc:
            report["errors"].append({"workflow_id": wid, "error": str(exc)[:300]})
            continue
        if not candidates and wid not in reconcile:
            continue
        with workflow_lifecycle_lock(
                conn, task_id, required=False, wait_seconds=0.0,
                operation="evidence_remediation") as acquired:
            if not acquired:
                report["busy"].append(wid)
                continue
            try:
                wf = _workflow_row(conn, wid)
                if wf is None or str(wf.get("status") or "") != "running":
                    conn.commit()
                    continue
                pending = {key: [] for key, value in report.items() if isinstance(value, list)}
                completed = _reconcile_workflow(conn, wf, now=stamp)
                for item in completed:
                    if item.get("status") == STATUS_COMPLETED:
                        pending["completed"].append(item["remediation_id"])
                _reconcile_context_failure_cards(conn, wid, now=stamp)
                for sid in candidates:
                    row = _raw_slice(conn, wid, sid)
                    if not row or not _candidate(row):
                        continue
                    pf = context_preflight.preflight_slice(
                        conn, workflow_id=wid, slice_id=sid, task_id=task_id,
                        role_slug=str(row.get("role_slug") or "") or None)
                    if not context_preflight.should_intercept(pf):
                        continue
                    if not _all_entries(pf):
                        continue
                    result = _apply_locked(
                        conn, wf, row, pf, starter=starter, trigger="scan",
                        now=stamp, start_attempts=start_attempts)
                    status = str(result.get("status") or "")
                    entry = {"slice_id": sid, **{
                        key: value for key, value in result.items()
                        if key in ("remediation_id", "target_slice_ids",
                                   "round", "reason", "attempts")}}
                    if status == STATUS_ATTEMPT_STARTED:
                        pending["started"].append(entry)
                        if result.get("escalated"):
                            pending["escalated"].append(entry)
                    elif status == "in_progress":
                        pending["in_progress"].append(entry)
                        if result.get("scheduled"):
                            pending["scheduled"].append(entry)
                    elif status == STATUS_COMPLETED:
                        pending["completed"].append(entry)
                    elif status in (STATUS_BUDGET_EXHAUSTED,
                                    STATUS_EXHAUSTED):
                        pending["budget_exhausted"].append(entry)
                        if result.get("escalated"):
                            pending["escalated"].append(entry)
                        if result.get("next_at"):
                            pending["scheduled"].append(entry)
                    else:
                        pending["skipped"].append(entry)
                conn.commit()
                for key, values in pending.items():
                    report[key].extend(values)
            except Exception as exc:  # noqa: BLE001 — one workflow must not stop scan
                report["errors"].append({"workflow_id": wid,
                                         "error": str(exc)[:300]})
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
    return report


def active_for_workflow(conn: sqlite3.Connection,
                        workflow_id: str) -> list[dict]:
    _ensure(conn)
    return [item for item in (
        _row_to_state(raw) for raw in conn.execute(
            "SELECT * FROM evidence_remediations WHERE workflow_id=? "
            "ORDER BY created_at, rowid", (workflow_id,)).fetchall())
        if item is not None]


# Backward-compatible alias for callers that used the old ``metrics`` name.
metrics = fallback_metrics


__all__ = [
    "CAUSE", "EVENT_ATTEMPT", "EVENT_COMPLETED", "EVENT_ESCALATED",
    "EVENT_ROUND_EXHAUSTED", "EVENT_SCHEDULED", "EVENT_STARTED",
    "FRESH_WITH_HANDOFF", "RUN_ORIGIN", "STRATEGY", "STRATEGY_BACKOFF",
    "STRATEGY_EXPANDED", "active_for_workflow", "backoff_seconds", "enabled",
    "fallback_metrics", "handle_attempt_failure", "is_attempt_target",
    "max_attempts", "metrics", "on_step_approved", "render_handoff",
    "scan_workflows", "strategy_level", "try_remediate",
    "try_remediate_failure",
]
