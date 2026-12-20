"""Read-only Context Preflight (#504).

The preflight seam inspects a Context Address and answers, with **zero side
effects**, whether the canonical Context Packet could be delivered:

* ``status == "ok"`` – all required blocks and upstream evidence
  requirements are present;
* ``status == "missing_required"`` – one or more required blocks and/or
  upstream evidence requirements are missing.  The result lists the missing
  blocks/requirements, the source Slice/cycle/loop coordinates, an executable
  auto-repair strategy and ``fallback_origin``
  (``legacy``/``split_plan_error``/``partial_gap``/``integrity_repair``);
* ``status == "invalid_address"`` / ``"forbidden_block"`` – hard fail-closed
  integrity/authorisation errors.  These are intentionally **not** classified
  as auto-repairable missing inputs.

Nothing in this module writes to the database, records a manifest, creates a
run, emits events or commits: it only issues SELECTs and pure render/compute
helpers.  Scheduler/run-creation and delivery callers use
:func:`should_intercept` + :func:`missing_error` to avoid creating doomed runs
or blocked manifests, while the actual Context Packet build stays the final
fail-closed boundary.
"""
from __future__ import annotations

import sqlite3
from typing import Any

from ..util import jloads
from . import context_packet, evidence_contract, evidence_contract_runtime as runtime
from .remediation_strategy import (
    STRATEGY_CONTEXT, STRATEGY_EVIDENCE, STRATEGY_MIXED,
)

STATUS_OK = "ok"
STATUS_MISSING = "missing_required"
STATUS_INVALID_ADDRESS = "invalid_address"
STATUS_FORBIDDEN = "forbidden_block"
STATUS_ERROR = "preflight_error"

FALLBACK_LEGACY = "legacy"
FALLBACK_SPLIT_PLAN = "split_plan_error"
FALLBACK_PARTIAL_GAP = "partial_gap"
FALLBACK_INTEGRITY = "integrity_repair"
FALLBACK_ORDER = (
    FALLBACK_LEGACY,
    FALLBACK_SPLIT_PLAN,
    FALLBACK_PARTIAL_GAP,
    FALLBACK_INTEGRITY,
)


SLICE_ADDRESS_TYPES = frozenset({
    context_packet.ADDRESS_FLAT_SLICE,
    context_packet.ADDRESS_LOOP_FIRST_SLICE,
    context_packet.ADDRESS_LOOP_SUBSEQUENT_SLICE,
    context_packet.ADDRESS_VERIFY_SLICE,
})

EVIDENCE_BLOCKS = frozenset({
    "agent_evidence",
    "candidate_version",
    "evidence_contract",
    "verification_contract",
})
PLANNING_BLOCKS = frozenset({
    "split_plan",
    "cycle_spec",
    "entry_materials",
    "working_set",
})
DERIVED_BLOCKS = frozenset({
    "acceptance_rules",
    "prior_findings",
    "dependency_outputs",
    "dependency_evidence",
    "logical_step_contract",
    "slice_contract",
    "step_entry_acceptance",
})

_PLANNING_ACTIONS = {
    "split_plan": "rebuild_split_plan",
    "cycle_spec": "rebuild_split_plan",
    "entry_materials": "rebuild_entry_materials",
    "working_set": "rebuild_working_set",
}
_EVIDENCE_ACTIONS = {
    "agent_evidence": "rerun_upstream_producer",
    "candidate_version": "derive_candidate_from_evidence",
    "evidence_contract": "rebuild_contract_projection",
    "verification_contract": "rebuild_contract_projection",
}


def classify_block(name: str, *, legacy: bool = False) -> dict:
    """Classify one missing required block for remediation/fallback origin."""
    block = str(name or "")
    if block in EVIDENCE_BLOCKS:
        return {
            "category": "evidence",
            "fallback_origin": (
                FALLBACK_LEGACY if legacy else FALLBACK_PARTIAL_GAP),
            "strategy": STRATEGY_EVIDENCE,
            "action": _EVIDENCE_ACTIONS.get(
                block, "rerun_upstream_producer"),
        }
    if block in PLANNING_BLOCKS:
        return {
            "category": "planning",
            "fallback_origin": FALLBACK_SPLIT_PLAN,
            "strategy": STRATEGY_CONTEXT,
            "action": _PLANNING_ACTIONS.get(block, "rebuild_context_block"),
        }
    if block in DERIVED_BLOCKS:
        return {
            "category": "derived",
            "fallback_origin": FALLBACK_INTEGRITY,
            "strategy": STRATEGY_CONTEXT,
            "action": "rebuild_derived_blocks",
        }
    return {
        "category": "context",
        "fallback_origin": FALLBACK_INTEGRITY,
        "strategy": STRATEGY_CONTEXT,
        "action": "rebuild_context_block",
    }


# ---- pure read helpers ----------------------------------------------------


class _PreflightSnapshot(runtime.ContractSnapshot):
    def dependencies(self, conn):
        if not hasattr(self, "_dependencies"):
            self._dependencies = context_packet._workflow_dependencies(conn, self.workflow_id)
        return self._dependencies


def _slice_row(conn: sqlite3.Connection, workflow_id: str | None,
               slice_id: str | None) -> dict | None:
    if not slice_id:
        return None
    try:
        return context_packet._slice_row(
            conn, workflow_id=workflow_id, slice_id=slice_id)
    except sqlite3.Error:
        return None


def _slice_source(conn: sqlite3.Connection, *, workflow_id: str | None,
                  slice_id: str | None, task_id: str | None,
                  address: context_packet.ContextAddress | None = None,
                  snapshot: _PreflightSnapshot | None = None
                  ) -> dict:
    row = (snapshot.by_id.get(slice_id) if snapshot else
           _slice_row(conn, workflow_id, slice_id))
    same = bool(address and address.slice_id == slice_id)
    if same and address is not None:
        cycle_id = address.cycle_id
        loop_item_id = address.loop_item_id
        logical_step_id = address.logical_step_id
        cycle_key = address.cycle_key
    else:
        cycle_id = (row or {}).get("cycle_id")
        loop_item_id = (row or {}).get("loop_item_id")
        logical_step_id = (row or {}).get("physical_logical_step_id", (row or {}).get("logical_step_id"))
        cycle_key = (row or {}).get("cycle_key")
        if cycle_id and not cycle_key:
            try:
                cycle_row = conn.execute(
                    "SELECT cycle_key FROM cycles WHERE cycle_id=?",
                    (cycle_id,)).fetchone()
            except sqlite3.Error:
                cycle_row = None
            if cycle_row is not None:
                cycle_key = cycle_row["cycle_key"]
    return {
        "workflow_id": workflow_id,
        "task_id": task_id,
        "slice_id": slice_id,
        "cycle_id": cycle_id,
        "cycle_key": cycle_key,
        "loop_item_id": loop_item_id,
        "logical_step_id": logical_step_id or slice_id,
    }


def _address_source(address: context_packet.ContextAddress) -> dict:
    return {
        "workflow_id": address.workflow_id,
        "task_id": address.task_id,
        "slice_id": address.slice_id,
        "cycle_id": address.cycle_id,
        "cycle_key": address.cycle_key,
        "loop_item_id": address.loop_item_id,
        "logical_step_id": address.logical_step_id,
        "role_slug": address.role_slug,
        "stage": address.stage,
        "address_type": address.address_type,
        "run_id": address.run_id,
        "attempt_id": address.attempt_id,
    }


def _empty_repair(strategy: str | None = None, *,
                  executable: bool = False) -> dict:
    return {
        "executable": executable,
        "strategy": strategy,
        "actions": [],
        "targets": [],
    }


def _base_result(address: context_packet.ContextAddress | None, *,
                 status: str, ok: bool,
                 role_slug: str | None = None) -> dict:
    source = {
        "workflow_id": None,
        "task_id": None,
        "slice_id": None,
        "cycle_id": None,
        "cycle_key": None,
        "loop_item_id": None,
        "logical_step_id": None,
        "role_slug": role_slug,
        "stage": None,
        "address_type": None,
        "run_id": None,
        "attempt_id": None,
    }
    if address is not None:
        source = _address_source(address)
        if role_slug and not source.get("role_slug"):
            source["role_slug"] = role_slug
    return {
        "status": status,
        "ok": ok,
        "address": address.as_dict() if address is not None else None,
        "source": source,
        "missing": [],
        "missing_blocks": [],
        "missing_required": [],
        "missing_requirements": [],
        "repairable": False,
        "intercept": False,
        "fallback_origin": None,
        "strategy": None,
        "repair": _empty_repair(),
        "hard_failure": None,
        "errors": [],
        "forbidden": [],
    }


def _hard_result(address: context_packet.ContextAddress | None, *,
                 status: str, role_slug: str | None = None,
                 errors: list[str] | None = None,
                 forbidden: list[str] | None = None) -> dict:
    result = _base_result(
        address, status=status, ok=False, role_slug=role_slug)
    result["errors"] = list(errors or [])
    result["forbidden"] = list(forbidden or [])
    result["hard_failure"] = {
        "type": status,
        "errors": list(errors or []),
        "blocks": list(forbidden or []),
    }
    return result


def _evidence_entries(conn: sqlite3.Connection, extra: dict, *,
                      workflow_id: str | None,
                      slice_id: str | None) -> tuple[list[dict], bool]:
    """Return flattened Agent Evidence entries and whether any payload exists."""
    if not workflow_id or not slice_id:
        return [], False
    batch = extra.setdefault("evidence_by_slice", {})
    if slice_id not in batch:
        try:
            batch.update(context_packet._agent_evidence_batch(
                conn, workflow_id=workflow_id, slice_ids=[slice_id]))
        except sqlite3.Error:
            return [], False
    rows = batch.get(slice_id, [])
    entries: list[dict] = []
    nonempty = False
    for row in rows:
        payload = jloads(row.get("payload_json"), [])
        if isinstance(payload, dict):
            if payload:
                nonempty = True
                entries.append(payload)
            continue
        if not isinstance(payload, list) or not payload:
            continue
        nonempty = True
        for item in payload:
            if isinstance(item, dict):
                entries.append(item)
            elif isinstance(item, str) and item.strip():
                entries.append({"kind": "note", "ref": item.strip()})
    return entries, nonempty


def _required_blocks_for(address_type: str) -> tuple[str, ...]:
    try:
        return tuple(context_packet.REQUIRED_BLOCKS.get(address_type, ()))
    except Exception:  # noqa: BLE001
        return ()


# ---- core preflight -------------------------------------------------------


def preflight_context(
        conn: sqlite3.Connection, *,
        run_id: str | None = None,
        task_id: str | None = None,
        workflow_id: str | None = None,
        slice_id: str | None = None,
        stage: str | None = None,
        role_slug: str | None = None,
        reply_run_id: str | None = None,
        reply: dict | None = None,
        address_type: str | None = None,
        candidate_version_id: str | None = None,
        working_set_version: str | None = None,
        warm: bool = False,
        _snapshot: _PreflightSnapshot | None = None,
) -> dict:
    """Pure read-only Context Preflight for one Context Address."""
    try:
        address = context_packet.resolve_address(
            conn, run_id=run_id, task_id=task_id, workflow_id=workflow_id,
            slice_id=slice_id, stage=stage, role_slug=role_slug,
            reply_run_id=reply_run_id, address_type=address_type)
    except Exception as exc:  # noqa: BLE001 — fail closed, no side effects
        return _hard_result(
            None, status=STATUS_INVALID_ADDRESS, role_slug=role_slug,
            errors=[f"address resolution failed: {exc}"])

    resolved_role = role_slug or address.role_slug
    try:
        address_errors = address.validate(conn)
    except Exception as exc:  # noqa: BLE001
        address_errors = [f"address validation failed: {exc}"]
    if address_errors:
        return _hard_result(
            address, status=STATUS_INVALID_ADDRESS, role_slug=resolved_role,
            errors=address_errors)

    # Warm packets carry no required blocks (handoff/wake delta only).
    if warm:
        return _base_result(
            address, status=STATUS_OK, ok=True, role_slug=resolved_role)

    if (address.address_type in SLICE_ADDRESS_TYPES and address.slice_id
            and _slice_row(conn, address.workflow_id, address.slice_id)
            is None):
        return _hard_result(
            address, status=STATUS_INVALID_ADDRESS,
            role_slug=resolved_role,
            errors=[f"slice {address.slice_id} not found in workflow "
                    f"{address.workflow_id}"])

    try:
        return _evaluate_address(
            conn, address, role_slug=resolved_role, reply=reply, snapshot=_snapshot,
            candidate_version_id=candidate_version_id,
            working_set_version=working_set_version)
    except Exception as exc:  # noqa: BLE001 — never break scheduler reads
        return _hard_result(
            address, status=STATUS_ERROR, role_slug=resolved_role,
            errors=[f"preflight failed: {exc}"])


def _evaluate_address(conn: sqlite3.Connection,
                      address: context_packet.ContextAddress, *,
                      role_slug: str | None,
                      reply: dict | None,
                      snapshot: _PreflightSnapshot | None,
                      candidate_version_id: str | None,
                      working_set_version: str | None) -> dict:
    required = _required_blocks_for(address.address_type)
    present: dict[str, bool] = {name: False for name in required}
    extra: dict[str, Any] = {}
    if address.address_type in SLICE_ADDRESS_TYPES:
        if snapshot is None or snapshot.workflow_id != address.workflow_id:
            snapshot = _PreflightSnapshot(conn, address.workflow_id)
        extra["snapshot"] = snapshot
        contract_tree = snapshot.structured
    else:
        contract_tree = bool(address.workflow_id and evidence_contract.tree_has_contract_fields(
            runtime.workflow_definition(conn, address.workflow_id)))

    def mark(name: str, value: Any) -> None:
        present[name] = bool(present.get(name)) or bool(value)

    if address.address_type in SLICE_ADDRESS_TYPES:
        slice_row = _slice_row(
            conn, address.workflow_id, address.slice_id)
        task = context_packet._task(conn, address.task_id)
        cycle = context_packet._cycle(conn, address.cycle_id)
        deps = context_packet._dependency_rows(conn, slice_row)
        contract = snapshot.resolve(address.slice_id)
        legacy_static_loop = False
        if (not contract_tree and slice_row is not None
                and str(slice_row.get("slice_kind") or "") == "loop_slice"):
            try:
                embedded = jloads(slice_row.get("cycle_spec_json"), {})
            except Exception:  # noqa: BLE001
                embedded = {}
            legacy_static_loop = isinstance(embedded, dict) and bool(embedded)
        extra.update({
            "slice_row": slice_row,
            "task": task,
            "cycle": cycle,
            "deps": deps,
            "contract": contract,
            "legacy_static_loop": legacy_static_loop,
        })
        # Common derived/rebuildable block presence (pure renderers only).
        if slice_row is not None:
            mark("slice_contract",
                 context_packet._render_slice_contract(slice_row))
            mark("logical_step_contract",
                 context_packet._render_slice_contract(slice_row))
            mark("step_entry_acceptance",
                 context_packet._render_entry_acceptance(slice_row))
        mark("dependency_evidence", context_packet._render_dependencies(deps))
        mark("dependency_outputs", context_packet._render_dependencies(deps))
        try:
            findings = context_packet._prior_findings(
                conn, task_id=address.task_id,
                workflow_id=address.workflow_id,
                slice_id=address.slice_id)
            mark("prior_findings", context_packet._render_findings(findings))
        except sqlite3.Error:
            mark("prior_findings", False)
        mark("acceptance_rules",
             context_packet._render_acceptance_rules(slice_row, cycle))
        mark("task_shared", task is not None)

        contract_valid = bool(
            isinstance(contract, dict)
            and not contract.get("missing_structured"))
        present["evidence_contract"] = bool(
            contract_valid
            and context_packet._render_evidence_contract(contract))
        present["verification_contract"] = bool(
            contract_valid
            and context_packet._render_verification_contract(contract))

        if address.address_type == context_packet.ADDRESS_FLAT_SLICE:
            present["slice_contract"] = bool(
                slice_row is not None
                and context_packet._render_slice_contract(slice_row))
            present["step_entry_acceptance"] = bool(
                slice_row is not None
                and context_packet._render_entry_acceptance(slice_row))
            present["dependency_evidence"] = bool(
                context_packet._render_dependencies(deps))

        elif address.address_type == (
                context_packet.ADDRESS_LOOP_FIRST_SLICE):
            present["task_shared"] = task is not None
            present["cycle_spec"] = bool(
                context_packet._render_cycle_spec(cycle))
            try:
                materials = context_packet._materials_by_cycle(
                    conn, [address.cycle_id]).get(
                        address.cycle_id or "", [])
            except sqlite3.Error:
                materials = []
            present["entry_materials"] = bool(
                context_packet._render_entry_materials(materials, cycle))
            try:
                plan = context_packet._split_plan(conn, cycle)
            except sqlite3.Error:
                plan = None
            present["split_plan"] = bool(
                context_packet._render_split_plan(plan))
            if legacy_static_loop and cycle is not None:
                present["entry_materials"] = True
                present["split_plan"] = True

        elif address.address_type == (
                context_packet.ADDRESS_LOOP_SUBSEQUENT_SLICE):
            try:
                ws_version, ws_source = context_packet._resolve_working_set(
                    conn, slice_row, deps, working_set_version)
            except sqlite3.Error:
                ws_version, ws_source = None, None
            present["working_set"] = bool(
                ws_version and context_packet._render_working_set(
                    conn, ws_version, source=ws_source))
            if legacy_static_loop:
                present["working_set"] = True
            present["logical_step_contract"] = bool(
                slice_row is not None
                and context_packet._render_slice_contract(slice_row))
            present["dependency_outputs"] = bool(
                context_packet._render_dependencies(deps))

        elif address.address_type == context_packet.ADDRESS_VERIFY_SLICE:
            dep_slice_ids = [
                str(dep.get("slice_id") or "")
                for dep in deps
                if not dep.get("missing") and str(dep.get("slice_id") or "")
            ]
            if legacy_static_loop:
                ancestors = snapshot.ordered_ancestors(address.slice_id)
                if ancestors:
                    dep_slice_ids = ancestors
            # Direct + transitive upstream producers (V1 ancestry): verify
            # context must carry evidence/candidates from every referenced
            # upstream producer, not only direct dependencies.
            dep_slice_ids = context_packet._transitive_upstream_slice_ids(
                conn, address.workflow_id, address.slice_id, dep_slice_ids,
                dependencies=snapshot.dependencies(conn))
            try:
                candidates = context_packet._verify_candidates(
                    conn, workflow_id=address.workflow_id,
                    slice_id=address.slice_id,
                    dependency_ids=dep_slice_ids)
            except sqlite3.Error:
                candidates = []
            primary = candidates[0] if candidates else None
            candidate_ref = candidate_version_id or (
                str(primary.get("ref") or "") if primary else "")
            present["candidate_version"] = bool(
                context_packet._render_candidate(
                    candidates, candidate_ref or None))
            present["verification_contract"] = bool(
                contract_valid
                and context_packet._render_verification_contract(contract))
            present["acceptance_rules"] = bool(
                context_packet._render_acceptance_rules(slice_row, cycle))
            evidence_ids = [address.slice_id or "", *dep_slice_ids]
            try:
                evidence_by_slice = context_packet._agent_evidence_batch(
                    conn, workflow_id=address.workflow_id,
                    slice_ids=evidence_ids)
            except sqlite3.Error:
                evidence_by_slice = {}
            evidence = [
                item
                for sid in dict.fromkeys(evidence_ids) if sid
                for item in evidence_by_slice.get(sid, [])
                if jloads(item.get("payload_json"), [])
            ]
            present["agent_evidence"] = bool(evidence)
            present["prior_findings"] = bool(
                context_packet._render_findings(
                    context_packet._prior_findings(
                        conn, task_id=address.task_id,
                        workflow_id=address.workflow_id,
                        slice_id=address.slice_id)))
            extra.update({
                "candidates": candidates,
                "dep_slice_ids": dep_slice_ids,
                "evidence_by_slice": evidence_by_slice,
            })

    elif address.address_type == context_packet.ADDRESS_TASK_CLARIFY:
        task = context_packet._task(conn, address.task_id)
        status = str((task or {}).get("clarification_status") or "none")
        brief = jloads((task or {}).get("intent_brief_json"), None)
        if status == "confirmed":
            try:
                from . import clarification
                brief = clarification.confirmed_brief(
                    conn, address.task_id) or brief
            except Exception:  # noqa: BLE001
                pass
        present["intent_brief"] = isinstance(brief, dict) or (
            address.stage == "clarify" and status != "confirmed")
        present["understanding_contract"] = bool(
            context_packet._render_understanding(task, brief))
        present["roster"] = True
        present["plan_shape"] = True
        extra.update({"task": task, "brief": brief})

    elif address.address_type == context_packet.ADDRESS_TASK_WAKE:
        task = context_packet._task(conn, address.task_id)
        present["task_shared"] = task is not None
        present["understanding_contract"] = task is not None
        extra.update({"task": task})

    elif address.address_type == context_packet.ADDRESS_REPLY_RUN:
        reply_data = dict(reply or {})
        if address.run_id and not reply_data:
            try:
                run = context_packet._fetch_run(conn, address.run_id) or {}
            except sqlite3.Error:
                run = {}
            for key in ("source_context_address", "target_context_address",
                        "handled_in_context_address", "message",
                        "reply_scope", "candidate_version_id"):
                if run.get(key):
                    reply_data[key] = run[key]
            if run.get("source_context_address"):
                reply_data.setdefault("source",
                                      run["source_context_address"])
            if run.get("target_context_address"):
                reply_data.setdefault("target",
                                      run["target_context_address"])
            if run.get("handled_in_context_address"):
                reply_data.setdefault("handled",
                                      run["handled_in_context_address"])
        addresses = all(reply_data.get(k)
                        for k in ("source", "target", "handled"))
        present["reply_addresses"] = bool(addresses)
        present["message"] = bool(reply_data.get("message"))
        candidate_ref = (
            candidate_version_id or reply_data.get("candidate_version_id")
            or reply_data.get("authorized_candidate"))
        present["authorized_candidate"] = bool(candidate_ref)
        present["reply_scope"] = bool(reply_data.get("reply_scope"))
        extra.update({"reply": reply_data})

    # Hard forbidden-block check mirrors packet assembly: only blocks that
    # would actually be delivered can violate the address boundary.
    delivered_names = [
        name for name in required if present.get(name)
    ]
    forbidden = context_packet._forbidden_present(
        address.address_type,
        [{"name": name} for name in delivered_names])
    if forbidden:
        return _hard_result(
            address, status=STATUS_FORBIDDEN, role_slug=role_slug,
            forbidden=forbidden,
            errors=[
                f"forbidden blocks for {address.address_type}: "
                f"{', '.join(forbidden)}"])

    missing_blocks = [
        name for name in required if not present.get(name)
    ]

    legacy = not contract_tree
    contract = extra.get("contract")
    if isinstance(contract, dict) and contract.get("compat"):
        legacy = True

    requirement_missing = _missing_requirements(
        conn, address, contract, extra, legacy=legacy,
        contract_tree=contract_tree)

    if not missing_blocks and not requirement_missing:
        return _base_result(
            address, status=STATUS_OK, ok=True, role_slug=role_slug)

    source = _address_source(address)
    if role_slug and not source.get("role_slug"):
        source["role_slug"] = role_slug
    entries: list[dict] = []

    expected_source_ids = _expected_source_ids(contract, extra)
    verify_evidence_targets = expected_source_ids or [
        sid for sid in (extra.get("dep_slice_ids") or [])
        if sid] or ([address.slice_id] if address.slice_id else [])
    upstream_has_evidence = any(
        _evidence_entries(
            conn, extra, workflow_id=address.workflow_id,
            slice_id=sid)[1]
        for sid in verify_evidence_targets)

    for name in missing_blocks:
        info = classify_block(name, legacy=legacy)
        action = info["action"]
        if name == "candidate_version" and not upstream_has_evidence:
            action = "rerun_upstream_producer"
        if (address.address_type == context_packet.ADDRESS_VERIFY_SLICE
                and name in ("agent_evidence", "candidate_version")):
            target_ids = list(verify_evidence_targets)
        else:
            target_ids = [address.slice_id] if address.slice_id else []
        entries.append({
            "kind": "block",
            "name": name,
            "block": name,
            "reason": "missing_required_block",
            "category": info["category"],
            "fallback_origin": info["fallback_origin"],
            "strategy": info["strategy"],
            "action": action,
            "repairable": True,
            "source": dict(source),
            "target_slice_ids": target_ids,
            "requirement_ids": [],
        })

    for item in requirement_missing:
        entries.append({
            "kind": "requirement",
            "name": item["requirement_id"],
            "requirement_id": item["requirement_id"],
            "reason": item["reason"],
            "category": "evidence",
            "fallback_origin": item["fallback_origin"],
            "strategy": STRATEGY_EVIDENCE,
            "action": "rerun_upstream_producer",
            "repairable": True,
            "source": item["source"],
            "source_slice_id": item["source_slice_id"],
            "target_slice_ids": [item["source_slice_id"]],
            "requirement_ids": [item["requirement_id"]],
            "kinds": item.get("kinds") or [],
            "description": item.get("description") or "",
            "deliverables": item.get("deliverables") or [],
            "acceptance_refs": item.get("acceptance_refs") or [],
        })

    result = _base_result(
        address, status=STATUS_MISSING, ok=False, role_slug=role_slug)
    result["missing"] = entries
    result["missing_blocks"] = list(missing_blocks)
    result["missing_required"] = list(missing_blocks)
    result["missing_requirements"] = [
        {
            "kind": "requirement",
            "requirement_id": item["requirement_id"],
            "source_slice_id": item["source_slice_id"],
            "source": item["source"],
            "reason": item["reason"],
            "category": "evidence",
            "fallback_origin": item["fallback_origin"],
            "strategy": STRATEGY_EVIDENCE,
            "action": "rerun_upstream_producer",
            "repairable": True,
            "kinds": item.get("kinds") or [],
            "description": item.get("description") or "",
            "deliverables": item.get("deliverables") or [],
            "acceptance_refs": item.get("acceptance_refs") or [],
        }
        for item in requirement_missing
    ]
    origins = [entry["fallback_origin"] for entry in entries]
    fallback_origin = next(
        (origin for origin in FALLBACK_ORDER if origin in origins),
        FALLBACK_INTEGRITY)

    actions_map: dict[str, dict] = {}
    seen_targets = set()
    targets_map: dict[str, dict] = {}
    for entry in entries:
        action_name = entry["action"]
        action = actions_map.setdefault(action_name, {
            "action": action_name,
            "strategy": entry["strategy"],
            "fallback_origin": entry["fallback_origin"],
            "fallback_origins": [],
            "target_slice_ids": [],
            "requirement_ids": [],
            "reasons": [],
        })
        if entry["fallback_origin"] not in action["fallback_origins"]:
            action["fallback_origins"].append(entry["fallback_origin"])
        if entry["reason"] not in action["reasons"]:
            action["reasons"].append(entry["reason"])
        for sid in entry["target_slice_ids"]:
            coords = _slice_source(
                conn, workflow_id=address.workflow_id, slice_id=sid,
                task_id=address.task_id, address=address, snapshot=snapshot)
            target = targets_map.setdefault(sid, {
                **coords,
                "actions": [],
                "strategies": [],
                "fallback_origins": [],
                "requirement_ids": [],
                "reasons": [],
            })
            if action_name not in target["actions"]:
                target["actions"].append(action_name)
            if entry["strategy"] not in target["strategies"]:
                target["strategies"].append(entry["strategy"])
            if entry["fallback_origin"] not in target["fallback_origins"]:
                target["fallback_origins"].append(entry["fallback_origin"])
            if entry["reason"] not in target["reasons"]:
                target["reasons"].append(entry["reason"])
            if (action_name, sid) not in seen_targets:
                seen_targets.add((action_name, sid))
                action["target_slice_ids"].append(sid)
            for rid in entry["requirement_ids"]:
                if rid not in target["requirement_ids"]:
                    target["requirement_ids"].append(rid)
                if rid not in action["requirement_ids"]:
                    action["requirement_ids"].append(rid)

    strategies = list(dict.fromkeys(
        action["strategy"] for action in actions_map.values()))
    if len(strategies) == 1:
        strategy = strategies[0]
    elif strategies:
        strategy = STRATEGY_MIXED
    else:
        strategy = None

    result["fallback_origin"] = fallback_origin
    result["strategy"] = strategy
    result["repairable"] = True
    result["intercept"] = bool(
        address.address_type in SLICE_ADDRESS_TYPES and entries)
    result["repair"] = {
        "executable": True,
        "strategy": strategy,
        "actions": list(actions_map.values()),
        "targets": list(targets_map.values()),
    }
    return result


def _expected_source_ids(contract: dict | None,
                         extra: dict) -> list[str]:
    if not isinstance(contract, dict):
        return []
    out: list[str] = []
    for item in contract.get("expected_evidence") or []:
        if not isinstance(item, dict):
            continue
        sid = str(item.get("slice_id") or item.get("step_id") or "")
        if sid and sid not in out:
            out.append(sid)
    return out


def _missing_requirements(
        conn: sqlite3.Connection,
        address: context_packet.ContextAddress,
        contract: dict | None,
        extra: dict,
        *,
        legacy: bool,
        contract_tree: bool) -> list[dict]:
    if not isinstance(contract, dict) or contract.get("missing_structured"):
        return []
    if address.address_type != context_packet.ADDRESS_VERIFY_SLICE and not (
            contract.get("is_verify")
            or contract.get("verification_contract")):
        return []
    expected = contract.get("expected_evidence") or []
    if not expected:
        return []
    source_cache: dict[str, dict] = {}
    missing: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for item in expected:
        if not isinstance(item, dict):
            continue
        rid = str(item.get("requirement_id") or "")
        source_sid = str(item.get("slice_id") or item.get("step_id") or "")
        key = (source_sid, rid)
        if key in seen:
            continue
        seen.add(key)
        if source_sid not in source_cache:
            source_contract = extra["snapshot"].resolve(source_sid)
            entries, nonempty = _evidence_entries(
                conn, extra, workflow_id=address.workflow_id, slice_id=source_sid)
            source_cache[source_sid] = {
                "contract": source_contract,
                "entries": entries,
                "nonempty": nonempty,
            }
        cached = source_cache[source_sid]
        source_contract = cached.get("contract")
        compat = bool(
            (source_contract or {}).get("compat")
            or (contract or {}).get("compat"))
        req = item.get("requirement")
        if not isinstance(req, dict) and isinstance(source_contract, dict):
            req = next(
                (r for r in source_contract.get("requirements") or []
                 if str(r.get("id") or "") == rid), None)
        if not isinstance(req, dict):
            req = item.get("requirement") if isinstance(
                item.get("requirement"), dict) else None
        violation_reason = None
        if compat:
            if not cached.get("nonempty"):
                violation_reason = "missing"
        elif not isinstance(req, dict):
            violation_reason = "missing_requirement_definition"
        else:
            violations = evidence_contract.evaluate_requirement_coverage(
                [req], cached.get("entries") or [])
            if violations:
                violation_reason = str(
                    violations[0].get("reason") or "missing")
        if violation_reason is None:
            continue
        kinds = list((req or {}).get("kinds") or [])
        description = str((req or {}).get("description") or "")
        deliverables = list((req or {}).get("deliverables") or [])
        acceptance_refs = list((req or {}).get("acceptance_refs") or [])
        origin = (
            FALLBACK_LEGACY
            if (legacy or compat or not contract_tree)
            else FALLBACK_PARTIAL_GAP)
        missing.append({
            "requirement_id": rid,
            "source_slice_id": source_sid,
            "reason": violation_reason,
            "fallback_origin": origin,
            "kinds": kinds,
            "description": description,
            "deliverables": deliverables,
            "acceptance_refs": acceptance_refs,
            "source": _slice_source(
                conn, workflow_id=address.workflow_id,
                slice_id=source_sid, task_id=address.task_id, snapshot=extra["snapshot"]),
        })
    return missing


# ---- public convenience aliases / caller helpers --------------------------


def preflight_slices(conn: sqlite3.Connection, *, workflow_id: str,
                     task_id: str, slices: list[dict]) -> dict[str, dict]:
    """Read a candidate batch together. Never use these hints to authorize writes."""
    if not slices:
        return {}
    owned = not conn.in_transaction
    if owned:
        conn.execute("BEGIN")
    try:
        snapshot = _PreflightSnapshot(conn, workflow_id)
        return {
            row["slice_id"]: preflight_slice(
                conn, workflow_id=workflow_id, task_id=task_id,
                slice_id=row["slice_id"], role_slug=row.get("role_slug") or None,
                _snapshot=snapshot)
            for row in slices
        }
    finally:
        if owned:
            conn.rollback()


def preflight_slice(conn: sqlite3.Connection, *, workflow_id: str,
                    slice_id: str, task_id: str | None = None,
                    role_slug: str | None = None,
                    stage: str | None = "work", **kwargs) -> dict:
    return preflight_context(
        conn, workflow_id=workflow_id, slice_id=slice_id, task_id=task_id,
        role_slug=role_slug, stage=stage, **kwargs)


def preflight_step(conn: sqlite3.Connection, workflow_id: str,
                   step: dict | Any, *, task_id: str | None = None,
                   role_slug: str | None = None,
                   stage: str | None = "work") -> dict:
    data = dict(step) if step is not None else {}
    slice_id = str(
        data.get("slice_id") or data.get("step_id") or data.get("id") or "")
    role = role_slug or data.get("role_slug") or data.get("role")
    return preflight_slice(
        conn, workflow_id=workflow_id, slice_id=slice_id, task_id=task_id,
        role_slug=str(role) if role else None, stage=stage)


def preflight_run(conn: sqlite3.Connection, run_id: str, *,
                  role_slug: str | None = None) -> dict:
    return preflight_context(
        conn, run_id=run_id, role_slug=role_slug)


def preflight(conn: sqlite3.Connection, **kwargs) -> dict:
    """Generic public alias for downstream remediation callers (#505/#509)."""
    return preflight_context(conn, **kwargs)


def should_intercept(result: dict | None) -> bool:
    """Whether scheduler/delivery must stop before run/manifest creation."""
    if not isinstance(result, dict):
        return False
    return bool(
        result.get("status") == STATUS_MISSING
        and result.get("repairable")
        and result.get("intercept"))


def missing_error(conn: sqlite3.Connection | None, result: dict, *,
                  role_slug: str | None = None) -> context_packet.MissingRequiredInput:
    """Build the fail-closed ``MissingRequiredInput`` error for a result."""
    data = dict(result.get("address") or {})
    address_type = data.get("address_type") or data.get("type") or (
        result.get("source") or {}).get("address_type") or (
            context_packet.ADDRESS_GLOBAL)
    address = context_packet.ContextAddress(
        address_type=address_type,
        task_id=data.get("task_id") or (result.get("source") or {}).get(
            "task_id"),
        workflow_id=data.get("workflow_id") or (result.get("source") or {}).get(
            "workflow_id"),
        loop_item_id=data.get("loop_item_id"),
        cycle_id=data.get("cycle_id"),
        slice_id=data.get("slice_id"),
        logical_step_id=data.get("logical_step_id"),
        stage=data.get("stage") or "work",
        role_slug=(role_slug or data.get("role_slug")
                   or (result.get("source") or {}).get("role_slug")),
        run_id=data.get("run_id"),
        attempt_id=data.get("attempt_id"),
        reply_run_id=data.get("reply_run_id"),
        is_entry_slice=bool(data.get("is_entry_slice")),
        cycle_key=data.get("cycle_key"),
    )
    missing = list(result.get("missing_blocks") or [])
    for item in result.get("missing_requirements") or []:
        rid = item.get("requirement_id") or "?"
        sid = item.get("source_slice_id") or "?"
        label = f"requirement:{rid}@{sid}"
        if label not in missing:
            missing.append(label)
    if not missing:
        missing = ["context_required"]
    exc = context_packet.MissingRequiredInput(address, missing)
    exc.preflight = result  # type: ignore[attr-defined]
    return exc


__all__ = [
    "DERIVED_BLOCKS",
    "EVIDENCE_BLOCKS",
    "FALLBACK_INTEGRITY",
    "FALLBACK_LEGACY",
    "FALLBACK_PARTIAL_GAP",
    "FALLBACK_SPLIT_PLAN",
    "PLANNING_BLOCKS",
    "SLICE_ADDRESS_TYPES",
    "STATUS_ERROR",
    "STATUS_FORBIDDEN",
    "STATUS_INVALID_ADDRESS",
    "STATUS_MISSING",
    "STATUS_OK",
    "STRATEGY_CONTEXT",
    "STRATEGY_EVIDENCE",
    "STRATEGY_MIXED",
    "classify_block",
    "missing_error",
    "preflight",
    "preflight_context",
    "preflight_run",
    "preflight_slice",
    "preflight_step",
    "should_intercept",
]
