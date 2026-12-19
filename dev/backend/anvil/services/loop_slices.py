"""Instantiate Loop Slices from a published Cycle Split Plan (#219).

Each ``cycle x Logical Step`` pair becomes a distinct Slice. Intra-cycle
dependencies point at sibling Slice IDs; cross-cycle blockers point at Cycle
IDs. Exactly one Slice per Cycle is the entry Slice.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3

from ..util import ConflictError, now_iso


def _hid(prefix: str, *parts: object) -> str:
    raw = "|".join(str(part or "") for part in parts)
    return prefix + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _loop_external_deps(conn: sqlite3.Connection, workflow_id: str,
                        loop_item_id: str) -> list[str]:
    """Return the loop step's external definition dependencies (e.g. ["S1"])."""
    try:
        row = conn.execute(
            "SELECT depends_on_json FROM workflow_nodes "
            "WHERE workflow_id=? AND loop_item_id=? AND node_kind='loop_step' "
            "LIMIT 1", (workflow_id, loop_item_id)).fetchone()
    except sqlite3.Error:
        row = None
    if row is not None:
        try:
            value = json.loads(row["depends_on_json"] or "[]")
        except (TypeError, ValueError):
            value = []
        if isinstance(value, list):
            return [str(dep) for dep in value if str(dep).strip()]
    # Pre-v5 workflows may not have workflow_nodes yet; match the legacy header
    # by reconstructing its loop_item_id from the step id.
    for header in conn.execute(
            "SELECT step_id, depends_on_json FROM workflow_steps "
            "WHERE workflow_id=? AND slice_kind='loop_header'",
            (workflow_id,)).fetchall():
        if _hid("loop_", workflow_id, header["step_id"]) != loop_item_id:
            continue
        try:
            value = json.loads(header["depends_on_json"] or "[]")
        except (TypeError, ValueError):
            value = []
        if isinstance(value, list):
            return [str(dep) for dep in value if str(dep).strip()]
    return []


def _step_slice_ids(conn: sqlite3.Connection, workflow_id: str,
                    step_id: str) -> list[str]:
    """Resolve a definition step dependency to existing Slice ids."""
    rows = conn.execute(
        "SELECT slice_id FROM workflow_slices WHERE workflow_id=? AND step_id=? "
        "ORDER BY slice_index, slice_id", (workflow_id, step_id)).fetchall()
    return [str(row["slice_id"]) for row in rows]


def _as_list(value: object) -> list:
    """Normalize a criteria value that may already be a JSON string.

    Cycle rows store ``entry_json``/``acceptance_json`` as JSON text. Treating
    that text as a value and calling ``json.dumps`` again double-encodes it, so
    context packets would render a quoted JSON blob instead of list items.
    """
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
        return [item for item in value]
    return [value]


def _logical_steps(cycle: dict) -> list[dict]:
    raw = cycle.get("logical_steps")
    if isinstance(raw, list) and raw:
        return [step for step in raw if isinstance(step, dict)]
    order = cycle.get("slice_order") or []
    return [
        {"logical_step_id": str(step_id), "title": str(step_id)}
        for step_id in order
    ]


def instantiate_cycle_slices(conn: sqlite3.Connection, plan_id: str) -> list[dict]:
    plan = conn.execute(
        "SELECT * FROM cycle_split_plans WHERE plan_id=?", (plan_id,)).fetchone()
    if plan is None:
        raise LookupError(plan_id)
    if plan["state"] != "published":
        raise ConflictError("plan must be published before instantiating slices")
    plan_data = json.loads(plan["plan_json"] or "{}")
    plan_cycles = {
        str(cycle.get("cycle_key") or cycle.get("key") or ""): cycle
        for cycle in (plan_data.get("cycles") or [])
        if isinstance(cycle, dict)
    }
    cycles = []
    for row in conn.execute(
            "SELECT * FROM cycles WHERE split_plan_id=? ORDER BY cycle_key",
            (plan_id,)):
        cycle = dict(row)
        source = plan_cycles.get(str(cycle["cycle_key"]), {})
        cycle.update({key: value for key, value in source.items()
                      if key not in cycle or cycle.get(key) in (None, "", "{}", "[]")})
        cycles.append(cycle)
    cycle_by_key = {cycle["cycle_key"]: cycle for cycle in cycles}
    now = now_iso()
    created: list[dict] = []
    for cycle in cycles:
        cycle_id = cycle["cycle_id"]
        workflow_id = cycle["workflow_id"]
        loop_item_id = cycle["loop_item_id"]
        blocked_by = [
            cycle_by_key[key]["cycle_id"]
            for key in (json.loads(cycle["blocked_by_json"] or "[]") or [])
            if key in cycle_by_key
        ]
        logical_steps = _logical_steps(cycle)
        if not logical_steps:
            continue
        entry_id = str(cycle.get("entry_logical_step_id") or "")
        if not entry_id or entry_id not in {str(s.get("logical_step_id")) for s in logical_steps}:
            entry_id = str(logical_steps[0].get("logical_step_id"))
        overrides = json.loads(cycle.get("role_overrides_json") or "{}") if cycle.get(
            "role_overrides_json") else {}
        if not isinstance(overrides, dict):
            overrides = {}
        # The loop step's own depends_on (e.g. the upstream plan step S1) must
        # gate every cycle's entry Slice; intra-cycle deps alone are not enough.
        external_step_ids = _loop_external_deps(conn, workflow_id, loop_item_id)
        external_slice_ids: list[str] = []
        for dep_step in external_step_ids:
            external_slice_ids.extend(
                _step_slice_ids(conn, workflow_id, dep_step))
        slice_ids: dict[str, str] = {}
        for index, logical in enumerate(logical_steps):
            lid = str(logical.get("logical_step_id") or "")
            if not lid:
                continue
            slice_id = _hid("sl_", workflow_id, cycle_id, lid)
            slice_ids[lid] = slice_id
        for index, logical in enumerate(logical_steps):
            lid = str(logical.get("logical_step_id") or "")
            if not lid:
                continue
            slice_id = slice_ids[lid]
            definition_deps = [
                str(dep) for dep in (logical.get("depends_on") or [])
                if str(dep) != lid
            ]
            deps = [
                slice_ids[str(dep)]
                for dep in definition_deps
                if str(dep) in slice_ids
            ]
            if lid == entry_id:
                # Entry Slice of each cycle waits for the loop's external
                # predecessors, resolved to canonical slice ids.
                deps = list(dict.fromkeys([*deps, *external_slice_ids]))
                definition_deps = list(dict.fromkeys(
                    [*definition_deps, *external_step_ids]))
            role = str(
                overrides.get(lid)
                or logical.get("role_slug")
                or cycle.get("default_role")
                or "unassigned")
            from .workflow_definition._shared import _validated_verifier
            verifier = _validated_verifier(
                conn, logical.get("verifier_role"), role,
                where=f"logical step {lid}")
            on_reject = _as_list(logical.get("on_reject"))
            raw_max_rework = logical.get("max_rework")
            try:
                max_rework = (
                    int(raw_max_rework) if raw_max_rework is not None else 2)
            except (TypeError, ValueError):
                max_rework = 2
            raw_reversible = logical.get("reversible")
            try:
                reversible = (
                    int(raw_reversible) if raw_reversible is not None else 1)
            except (TypeError, ValueError):
                reversible = 1
            projection = logical.get("slice_evidence_contract")
            contract_json = None
            contract_hash = None
            if isinstance(projection, dict):
                from . import evidence_contract
                contract_json, contract_hash = (
                    evidence_contract.dump_slice_evidence_contract(projection))
            values = (
                _hid("wfs_", workflow_id, slice_id, lid),
                workflow_id,
                slice_id,
                loop_item_id,
                lid,
                cycle_id,
                str(cycle.get("cycle_key") or ""),
                loop_item_id,
                "loop_slice",
                index,
                1 if lid == entry_id else 0,
                str(logical.get("title") or lid),
                role,
                "cycle" if overrides.get(lid) else "workflow",
                logical.get("instructions"),
                json.dumps(_as_list(
                    logical.get("entry") or (
                        cycle.get("entry_json") if lid == entry_id else None)),
                    ensure_ascii=False),
                json.dumps(_as_list(
                    logical.get("acceptance") or cycle.get("acceptance_json")),
                    ensure_ascii=False),
                json.dumps(deps, ensure_ascii=False),
                json.dumps(definition_deps, ensure_ascii=False),
                json.dumps(blocked_by, ensure_ascii=False),
                verifier,
                logical.get("contract"),
                1 if logical.get("gate") else 0,
                1 if logical.get("subagent_hint") else 0,
                "pending",
                now,
                now,
                str(logical.get("kind") or "task"),
                json.dumps(on_reject, ensure_ascii=False),
                max_rework,
                0,
                str(logical.get("decision_authority") or ""),
                str(logical.get("risk_level") or "normal"),
                reversible,
                json.dumps(_as_list(logical.get("escalate")),
                           ensure_ascii=False),
                logical.get("decision_question"),
                json.dumps(_as_list(logical.get("decision_options")),
                           ensure_ascii=False),
                1 if logical.get("evidence_required") else 0,
                json.dumps(_as_list(logical.get("deliverables")),
                           ensure_ascii=False),
                json.dumps(_as_list(logical.get("scope_paths")),
                           ensure_ascii=False),
                contract_json,
                contract_hash,
            )
            cur = conn.execute(
                "INSERT OR IGNORE INTO workflow_slices "
                "(id, workflow_id, slice_id, step_id, logical_step_id, cycle_id, "
                "cycle_key, loop_item_id, slice_kind, slice_index, is_entry_slice, "
                "title, role_slug, role_binding_source, instructions, entry_json, "
                "acceptance_json, depends_on_json, definition_depends_on_json, "
                "cycle_blocked_by_json, verifier_role, contract, gate, "
                "subagent_hint, status, created_at, updated_at, kind, "
                "on_reject_json, max_rework, rework_count, decision_authority, "
                "risk_level, reversible, escalate_json, decision_question, "
                "decision_options_json, evidence_required, deliverables_json, "
                "scope_paths_json, slice_evidence_contract_json, "
                "slice_evidence_contract_hash) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,"
                "?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                values,
            )
            if cur.rowcount:
                created.append({
                    "slice_id": slice_id,
                    "cycle_id": cycle_id,
                    "logical_step_id": lid,
                    "is_entry_slice": 1 if lid == entry_id else 0,
                    "depends_on": deps,
                    "cycle_blocked_by": blocked_by,
                })
    from . import work_item_graph
    work_item_graph.materialize_edges(conn, str(plan["workflow_id"]))
    return created


def reconcile_slice_lifecycle(conn: sqlite3.Connection,
                              workflow_id: str) -> list[str]:
    """Compatibility heal of stale canonical Slice rows.

    Lifecycle writes now go through :mod:`services.workflow_state` (the
    canonical writer for ``workflow_slices``); this function delegates there
    so the module keeps no second UPDATE entry for the Slice table.
    """
    from . import workflow_state
    return workflow_state.reconcile_slice_lifecycle(conn, workflow_id)

def discard_cycle_slices(conn: sqlite3.Connection, cycle_ids: list[str]) -> int:
    """Remove instantiated Slices for Cycles being replaced by a new plan.

    Callers must establish that the Cycles have not advanced. This stays in
    this module because ``workflow_slices`` has a single lifecycle writer.
    """
    ids = [str(cycle_id) for cycle_id in cycle_ids if str(cycle_id).strip()]
    if not ids:
        return 0
    marks = ",".join("?" for _ in ids)
    try:
        conn.execute(
            "DELETE FROM work_item_edges WHERE cycle_id IN (" + marks + ") "
            "OR source_cycle_id IN (" + marks + ") "
            "OR target_cycle_id IN (" + marks + ")",
            (*ids, *ids, *ids))
    except sqlite3.OperationalError:
        pass
    cur = conn.execute(
        f"DELETE FROM workflow_slices WHERE cycle_id IN ({marks})", ids)
    return int(cur.rowcount or 0)


def cycle_slices(conn: sqlite3.Connection, workflow_id: str, cycle_id: str) -> list[dict]:
    out: list[dict] = []
    for raw in conn.execute(
            "SELECT slice_id, step_id, logical_step_id, cycle_id, loop_item_id, "
            "slice_index, is_entry_slice, title, role_slug, role_binding_source, "
            "depends_on_json, cycle_blocked_by_json, status, run_id, lease_id, "
            "fence_token, slice_evidence_contract_json, "
            "slice_evidence_contract_hash FROM workflow_slices "
            "WHERE workflow_id=? AND cycle_id=? ORDER BY slice_index, slice_id",
            (workflow_id, cycle_id)):
        row = dict(raw)
        try:
            row["slice_evidence_contract"] = (
                json.loads(row["slice_evidence_contract_json"])
                if row.get("slice_evidence_contract_json") else None)
        except (TypeError, ValueError):
            row["slice_evidence_contract"] = None
        out.append(row)
    return out
