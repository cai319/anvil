"""Cycle Split Plan submit/validate/publish (#216, #473).

The plan is produced by a task-specific Split Planner (a plain ``split_plan``
Slice) before a loop. New workflows declare the Loop Body's Logical Steps as the
single source of truth: publishing validates exact Logical Step coverage,
dependencies, materials, the first slice, limits and role overrides. Publishing
is a single transaction: cycles, materials and Slices appear together, or
nothing changes. Legacy static/artifact loops remain read-compatible with the
historical loose validation.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import sqlite3

from ..util import ConflictError, now_iso, hid as _hid
from . import evidence_contract

_ResolvedContracts = dict[tuple[str, str], evidence_contract.CycleContract]

MAX_CYCLES = 50
MAX_SLICES = 200
_CYCLE_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")




def _plan_hash(plan: dict) -> str:
    raw = json.dumps(plan, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


#: Canonical Split Plan lifecycle. ``published`` is terminal apart from being
#: superseded by a newer plan (``rejected``); an explicit repair may re-issue
#: the same deterministic plan hash from ``rejected`` back through ``planned``.
PLAN_STATE_TRANSITIONS: dict[str, frozenset[str]] = {
    "planned": frozenset({"validated", "published", "rejected"}),
    "validated": frozenset({"published", "rejected"}),
    "published": frozenset({"rejected"}),
    "rejected": frozenset({"planned"}),
}


def _transition_plan_state(
    conn: sqlite3.Connection,
    plan_id: str,
    target: str,
    *,
    from_states: tuple[str, ...] | None = None,
    rejection_reason: str | None = None,
    published_at: str | None = None,
) -> bool:
    """CAS a Split Plan state through the canonical transition table."""
    row = conn.execute(
        "SELECT state FROM cycle_split_plans WHERE plan_id=?",
        (plan_id,)).fetchone()
    if row is None:
        return False
    current = str(row["state"] or "")
    if current == target:
        return True
    allowed_from = tuple(from_states) if from_states is not None else tuple(
        PLAN_STATE_TRANSITIONS.get(current, ()))
    if (current not in allowed_from
            or target not in PLAN_STATE_TRANSITIONS.get(current, ())):
        raise ConflictError(
            f"cycle split plan {plan_id} cannot transition "
            f"{current or '?'} -> {target}")
    sets = ["state=?"]
    params: list[object] = [target]
    if rejection_reason is not None:
        sets.append("rejection_reason=?")
        params.append(rejection_reason)
    if published_at is not None:
        sets.append("published_at=?")
        params.append(published_at)
    cur = conn.execute(
        f"UPDATE cycle_split_plans SET {', '.join(sets)} "
        "WHERE plan_id=? AND state=?",
        (*params, plan_id, current))
    return cur.rowcount == 1


def _persist_cycle_materials(
    conn: sqlite3.Connection,
    *,
    plan_id: str,
    cycle_id: str,
    materials: list | None,
    stamp: str,
) -> None:
    """Attach the plan's entry materials to one Cycle (idempotent)."""
    conn.execute(
        "DELETE FROM cycle_materials WHERE cycle_id=? AND plan_id<>?",
        (cycle_id, plan_id))
    seen: set[str] = set()
    for material in materials or []:
        if not isinstance(material, dict):
            continue
        kind = str(material.get("kind") or "file")
        ref = str(material.get("ref") or "").strip()
        if not ref:
            continue
        digest = material.get("digest")
        archived_path = material.get("archived_path")
        material_id = _hid("mat_", cycle_id, kind, ref, digest or "")
        if material_id in seen:
            continue
        seen.add(material_id)
        conn.execute(
            "INSERT OR IGNORE INTO cycle_materials "
            "(material_id, plan_id, cycle_id, kind, ref, digest, "
            " archived_path, must_read, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (material_id, plan_id, cycle_id, kind, ref, digest,
             archived_path, 1 if material.get("must_read") else 0, stamp))


def _workflow_definition(conn: sqlite3.Connection, workflow_id: str) -> dict:
    try:
        row = conn.execute(
            "SELECT definition_json FROM workflows WHERE id=?",
            (workflow_id,)).fetchone()
    except sqlite3.Error:
        return {}
    if row is None:
        return {}
    try:
        value = json.loads(row["definition_json"] or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _definition_loops(conn: sqlite3.Connection,
                      workflow_id: str) -> list[dict]:
    """Loop steps from the approved workflow definition (execution layer)."""
    definition = _workflow_definition(conn, workflow_id)
    steps = definition.get("steps") or definition.get("children") or []
    loops: list[dict] = []
    for step in steps if isinstance(steps, list) else []:
        if not isinstance(step, dict):
            continue
        loop = step.get("loop")
        if not isinstance(loop, dict):
            continue
        step_id = str(step.get("id") or step.get("step_id") or "").strip()
        if not step_id:
            continue
        loops.append({
            "step_id": step_id,
            "loop_key": str(loop.get("loop_key") or "").strip(),
            "loop": loop,
            "depends_on": [str(dep).strip() for dep in
                           (step.get("depends_on") or []) if str(dep).strip()],
        })
    return loops


def _match_loop(loops: list[dict], workflow_id: str,
                raw: str) -> dict | None:
    for item in loops:
        canonical = _hid("loop_", workflow_id, item["step_id"])
        aliases = {item["step_id"], canonical}
        if item["loop_key"]:
            aliases.add(item["loop_key"])
            aliases.add(_hid("loop_", workflow_id, item["loop_key"]))
        if raw in aliases:
            return item
    return None


def canonical_loop_item_id(conn: sqlite3.Connection, workflow_id: str,
                           value: object) -> str:
    """Resolve a loop step id, loop key or canonical loop id to the read model id.

    The execution read model identifies a loop as
    ``_hid("loop_", workflow_id, loop_id)``. Producers and the UI may know the
    readable step id (``deliver``) or template loop key (``L1``); publishing with
    that raw value would orphan the cycles/slices from the loop read model, so
    normalize at the boundary. Unknown ids are rejected when the workflow
    actually declares loops.
    """
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        row = conn.execute(
            "SELECT 1 FROM workflow_nodes WHERE workflow_id=? AND "
            "loop_item_id=? AND node_kind='loop_step' LIMIT 1",
            (workflow_id, raw)).fetchone()
        if row is not None:
            return raw
    except sqlite3.Error:
        pass
    loops = _definition_loops(conn, workflow_id)
    matched = _match_loop(loops, workflow_id, raw)
    if matched is not None:
        return _hid("loop_", workflow_id, matched["step_id"])
    headers: list[str] = []
    try:
        headers = [
            str(row["step_id"]) for row in conn.execute(
                "SELECT step_id FROM workflow_steps WHERE workflow_id=? "
                "AND slice_kind='loop_header' ORDER BY step_id",
                (workflow_id,))
            if row["step_id"]
        ]
    except sqlite3.Error:
        pass
    for step_id in headers:
        canonical = _hid("loop_", workflow_id, step_id)
        if raw in (step_id, canonical):
            return canonical
    try:
        row = conn.execute(
            "SELECT 1 FROM cycles WHERE workflow_id=? AND loop_item_id=? "
            "LIMIT 1", (workflow_id, raw)).fetchone()
        if row is not None:
            return raw
    except sqlite3.Error:
        pass
    if loops or headers:
        raise ConflictError(
            f"unknown loop_item_id {raw!r} for workflow {workflow_id}; "
            "use a loop step id, loop key or its canonical loop_item_id")
    # Legacy workflows without a loop header keep the producer-provided id.
    return raw


def _loop_body_specs(loop: dict) -> tuple[list[str], dict[str, dict]]:
    order: list[str] = []
    by_id: dict[str, dict] = {}
    raw_body = loop.get("body")
    for raw in raw_body if isinstance(raw_body, list) else []:
        if not isinstance(raw, dict):
            continue
        lid = str(raw.get("logical_step_id") or raw.get("id") or "").strip()
        if not lid or lid in by_id:
            continue
        order.append(lid)
        by_id[lid] = raw
    return order, by_id


def _body_deps(spec: dict) -> list[str]:
    raw = spec.get("depends_on")
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        dep = str(item).strip()
        if dep and dep not in out:
            out.append(dep)
    return out


def _body_verifier(spec: dict) -> str:
    for key in ("verifier_role", "reviewer", "verifier"):
        value = str(spec.get(key) or "").strip()
        if value:
            return value
    return ""


def _strict_loop_context(conn: sqlite3.Connection, workflow_id: str,
                         loop_item_id: str) -> dict | None:
    """Return the approved Loop Body contract for a Split Plan target (#473).

    Any loop that declares a Loop Body is the source of truth for exact
    coverage. ``from_step`` additionally pins the task-specific Split Planner
    producer; legacy static/artifact loops without a declared body keep the
    historical loose validation.
    """
    loops = _definition_loops(conn, workflow_id)
    for item in loops:
        if _hid("loop_", workflow_id, item["step_id"]) != loop_item_id:
            continue
        raw_cycles = item["loop"].get("cycles")
        from_step = (str(raw_cycles.get("from_step") or "").strip()
                     if isinstance(raw_cycles, dict) else "")
        order, by_id = _loop_body_specs(item["loop"])
        if not order:
            return None
        return {
            "step_id": item["step_id"],
            "from_step": from_step,
            "body_order": order,
            "body_by_id": by_id,
            "depends_on": item["depends_on"],
        }
    return None


def _authorized_roles(conn: sqlite3.Connection, workflow_id: str) -> set[str]:
    """Roles already approved by the workflow (plus the task roster)."""
    definition = _workflow_definition(conn, workflow_id)
    roles: set[str] = set()

    def add(role: object) -> None:
        value = str(role or "").strip()
        if value:
            roles.add(value)

    steps = definition.get("steps") or definition.get("children") or []
    for step in steps if isinstance(steps, list) else []:
        if not isinstance(step, dict):
            continue
        add(step.get("role") or step.get("role_slug"))
        add(step.get("reviewer") or step.get("verifier_role"))
        loop = step.get("loop")
        if isinstance(loop, dict):
            for role in (loop.get("roles") or {}).values():
                add(role)
            for spec in loop.get("body") or []:
                if not isinstance(spec, dict):
                    continue
                add(spec.get("role") or spec.get("role_slug"))
                add(_body_verifier(spec))
    loop = definition.get("loop")
    if isinstance(loop, dict):
        for phase in ("scope", "execute", "verify", "fix", "verify2", "decide"):
            spec = loop.get(phase)
            if isinstance(spec, dict):
                add(spec.get("role"))
    try:
        row = conn.execute(
            "SELECT task_id FROM workflows WHERE id=?",
            (workflow_id,)).fetchone()
        if row is not None:
            from . import tasks as tasks_service
            for role in tasks_service.roster_roles(conn, str(row["task_id"])):
                add(role)
    except Exception:  # noqa: BLE001 - roster is best effort
        pass
    return roles


def _normalize_order(raw_order: object) -> list[str]:
    if not isinstance(raw_order, list):
        return []
    out: list[str] = []
    for entry in raw_order:
        if isinstance(entry, dict):
            lid = str(entry.get("logical_step_id") or entry.get("id")
                      or entry.get("step_id") or "").strip()
        else:
            lid = str(entry).strip()
        out.append(lid)
    return out


def _plan_logical_entries(cycle: dict) -> dict[str, dict]:
    raw = cycle.get("logical_steps")
    entries: dict[str, dict] = {}
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        lid = str(item.get("logical_step_id") or item.get("id") or "").strip()
        if lid:
            entries.setdefault(lid, item)
    return entries


def _plan_verifier(entries: dict[str, dict], lid: str) -> str:
    item = entries.get(lid) or {}
    for key in ("verifier_role", "verifier"):
        value = str(item.get(key) or "").strip()
        if value:
            return value
    return ""


def _producer(conn: sqlite3.Connection, workflow_id: str,
              producer_slice_id: str) -> None:
    row = conn.execute(
        "SELECT slice_kind, cycle_id FROM workflow_slices "
        "WHERE workflow_id=? AND slice_id=?",
        (workflow_id, producer_slice_id)).fetchone()
    if row is not None:
        if row["slice_kind"] != "split_plan" or row["cycle_id"] is not None:
            raise ConflictError("producer must be a plain split_plan Slice")
        return
    # Legacy producer row (pre-#208) is a plan_slices workflow step.
    legacy = conn.execute(
        "SELECT kind FROM workflow_steps WHERE workflow_id=? AND step_id=?",
        (workflow_id, producer_slice_id)).fetchone()
    if legacy is None or legacy["kind"] != "plan_slices":
        raise ConflictError("producer Slice not found or not a split_plan step")


def _validate_role_override(conn: sqlite3.Connection, *, where: str,
                            logical_id: str, role: str,
                            approved_ids: set[str], body_by_id: dict[str, dict],
                            plan_verifier: str,
                            authorized: set[str]) -> str:
    from . import roles as roles_service

    if logical_id not in approved_ids:
        return (f"{where}.role_overrides {logical_id!r} is not an approved "
                "Loop Body Logical Step")
    value = str(role or "").strip()
    if not value:
        return f"{where}.role_overrides.{logical_id} must be a non-empty role slug"
    if value == "human":
        return f"{where}.role_overrides.{logical_id}: human is not a role_slug"
    if value.startswith("meeple_"):
        return (f"{where}.role_overrides.{logical_id}: {value!r} must not use "
                "meeple_ prefix")
    row = roles_service.get(conn, value)
    if row is None:
        return f"{where}.role_overrides.{logical_id}: role does not exist: {value}"
    if not row.get("enabled", True):
        return f"{where}.role_overrides.{logical_id}: role is disabled: {value}"
    if roles_service.is_onboarding(conn, value):
        return (f"{where}.role_overrides.{logical_id}: onboarding assistant "
                f"cannot execute work: {value}")
    verifier = plan_verifier or _body_verifier(body_by_id.get(logical_id) or {})
    if verifier and value == verifier:
        return (f"{where}.role_overrides.{logical_id}: role {value!r} must differ "
                f"from verifier_role {verifier!r}")
    if authorized and value not in authorized:
        return (f"{where}.role_overrides.{logical_id}: role {value!r} is not "
                "authorized by the approved workflow or task roster")
    return ""


def validate_split_plan(conn: sqlite3.Connection, workflow_id: str,
                        loop_item_id: str, producer_slice_id: str,
                        plan: dict, *,
                        resolved: _ResolvedContracts | None = None,
                        contract_errors_out: list[str] | None = None
                        ) -> list[str]:
    errors: list[str] = []
    if not loop_item_id:
        errors.append("loop_item_id is required")
    _producer(conn, workflow_id, producer_slice_id)
    strict = _strict_loop_context(conn, workflow_id, loop_item_id)
    if strict is not None and strict.get("from_step"):
        if producer_slice_id != strict["from_step"]:
            errors.append(
                f"producer_slice_id {producer_slice_id!r} must match the "
                f"approved Split Planner {strict['from_step']!r} declared by "
                f"loop {strict['step_id']} (cycles.from_step)")
    cycles = plan.get("cycles") if isinstance(plan, dict) else None
    if not isinstance(cycles, list) or not cycles:
        return errors + ["plan.cycles must be a non-empty list"]
    if len(cycles) > MAX_CYCLES:
        errors.append(f"plan has {len(cycles)} cycles; max is {MAX_CYCLES}")

    approved_order = strict["body_order"] if strict is not None else []
    approved_ids = set(approved_order)
    body_by_id = strict["body_by_id"] if strict is not None else {}
    body_deps = {lid: _body_deps(body_by_id.get(lid) or {})
                 for lid in approved_order}
    authorized = (_authorized_roles(conn, workflow_id)
                  if strict is not None else set())

    key_index: dict[str, int] = {}
    total = 0
    for index, cycle in enumerate(cycles):
        where = f"cycles[{index}]"
        if not isinstance(cycle, dict):
            errors.append(f"{where} must be an object")
            continue
        key = str(cycle.get("cycle_key") or cycle.get("key") or "").strip()
        if not key:
            errors.append(f"{where} is missing cycle_key")
        elif key in key_index:
            errors.append(f"{where} duplicate cycle_key {key}")
        else:
            key_index[key] = index
            if strict is not None and not _CYCLE_KEY_RE.match(key):
                errors.append(
                    f"{where} invalid cycle_key {key!r}: use letters/digits/_/-, "
                    "max 64 chars")
        materials = cycle.get("materials")
        if not isinstance(materials, list) or not materials:
            errors.append(f"{where} must declare at least one material")
        else:
            for material in materials:
                if not isinstance(material, dict):
                    errors.append(f"{where}.materials must be objects")
                    continue
                if not str(material.get("ref") or "").strip():
                    errors.append(f"{where}.materials ref is required")
                if material.get("must_read"):
                    if strict is not None:
                        archived = (material.get("digest")
                                    or material.get("archived_path"))
                    else:
                        archived = (material.get("ref")
                                    or material.get("digest")
                                    or material.get("archived_path"))
                    if not archived:
                        errors.append(
                            f"{where}.materials must_read needs digest or "
                            "archived_path")

        raw_order = cycle.get("slice_order")
        if raw_order is None:
            raw_order = cycle.get("logical_steps")
        logical_ids: list[str] = []
        if not isinstance(raw_order, list) or not raw_order:
            errors.append(f"{where}.slice_order must be non-empty")
        else:
            for entry in raw_order:
                if isinstance(entry, dict):
                    logical_id = str(
                        entry.get("logical_step_id") or entry.get("id") or "").strip()
                else:
                    logical_id = str(entry).strip()
                if not logical_id:
                    errors.append(f"{where}.slice_order has an empty logical step id")
                elif logical_id in logical_ids:
                    errors.append(
                        f"{where}.slice_order duplicate logical step id {logical_id}")
                else:
                    logical_ids.append(logical_id)
            total += len(logical_ids)
            entry_id = str(cycle.get("entry_logical_step_id") or "").strip()
            if entry_id and entry_id not in logical_ids:
                errors.append(
                    f"{where}.entry_logical_step_id {entry_id} is not in slice_order")

        overrides = cycle.get("role_overrides")
        if overrides is not None and not isinstance(overrides, dict):
            errors.append(f"{where}.role_overrides must be an object")
            overrides = None
        blocked = cycle.get("blocked_by") or []
        if not isinstance(blocked, list):
            errors.append(f"{where}.blocked_by must be a list")

        if strict is None:
            continue

        entries = _plan_logical_entries(cycle)
        for item in cycle.get("logical_steps") or []:
            if not isinstance(item, dict):
                continue
            lid = str(item.get("logical_step_id") or item.get("id") or "").strip()
            for field in ("role", "role_slug", "execute_role", "verify_role",
                          "decision_role", "lead_role", "roles"):
                if field not in item:
                    continue
                body_role = str(
                    (body_by_id.get(lid) or {}).get("role")
                    or (body_by_id.get(lid) or {}).get("role_slug") or "").strip()
                if field == "role_slug" and str(item.get(field) or "").strip() == body_role:
                    continue
                errors.append(
                    f"{where}.logical_steps {lid or '?'}.{field} is not "
                    "allowed; assign roles only via role_overrides")
        if logical_ids:
            missing = [lid for lid in approved_order if lid not in logical_ids]
            extra = [lid for lid in logical_ids if lid not in approved_ids]
            if missing:
                errors.append(
                    f"{where}.slice_order missing approved Logical Step(s): "
                    + ", ".join(missing))
            if extra:
                errors.append(
                    f"{where}.slice_order has extra Logical Step(s) not in the "
                    "approved Loop Body: " + ", ".join(extra))
            order_pos = {lid: pos for pos, lid in enumerate(logical_ids)}
            for lid in logical_ids:
                if lid not in approved_ids:
                    continue
                for dep in body_deps.get(lid, []):
                    if dep not in approved_ids:
                        errors.append(
                            f"{where}: approved dependency {dep!r} of {lid!r} "
                            "is not in the Loop Body")
                    elif dep in order_pos and order_pos[dep] > order_pos[lid]:
                        errors.append(
                            f"{where}.slice_order dependency {dep!r} must "
                            f"precede {lid!r}")
            first = logical_ids[0]
            if first in approved_ids and body_deps.get(first):
                errors.append(
                    f"{where}: first slice {first!r} must not depend on another "
                    "Logical Step")
            entry_id = str(cycle.get("entry_logical_step_id") or "").strip()
            if entry_id:
                if entry_id not in approved_ids:
                    errors.append(
                        f"{where}.entry_logical_step_id {entry_id!r} is not an "
                        "approved Loop Body Logical Step")
                elif entry_id != first:
                    errors.append(
                        f"{where}.entry_logical_step_id {entry_id!r} must be "
                        f"the first slice {first!r}")
        for lid, item in entries.items():
            if lid not in approved_ids:
                continue
            if "depends_on" in item:
                raw_deps = item.get("depends_on")
                if not isinstance(raw_deps, list):
                    errors.append(
                        f"{where}.logical_steps {lid}.depends_on must be a list")
                    continue
                declared = []
                for dep in raw_deps:
                    text = str(dep).strip()
                    if not text:
                        errors.append(
                            f"{where}.logical_steps {lid}.depends_on has an "
                            "empty dependency")
                    elif text == lid:
                        errors.append(
                            f"{where}.logical_steps {lid}.depends_on cannot "
                            "reference itself")
                    elif text not in declared:
                        declared.append(text)
                expected = body_deps.get(lid, [])
                if sorted(declared) != sorted(expected):
                    errors.append(
                        f"{where}.logical_steps {lid}.depends_on must match "
                        f"approved Loop Body dependencies {expected}; "
                        f"got {declared}")
        if isinstance(overrides, dict):
            for lid, role in overrides.items():
                message = _validate_role_override(
                    conn, where=where, logical_id=str(lid), role=str(role),
                    approved_ids=approved_ids, body_by_id=body_by_id,
                    plan_verifier=_plan_verifier(entries, str(lid)),
                    authorized=authorized)
                if message:
                    errors.append(message)
        for lid, item in entries.items():
            verifier = str(item.get("verifier_role") or "").strip()
            if verifier:
                from . import roles as roles_service
                row = roles_service.get(conn, verifier)
                if row is None or not row.get("enabled", True):
                    errors.append(
                        f"{where}.logical_steps {lid}.verifier_role is unknown "
                        f"or disabled: {verifier}")
                elif roles_service.is_onboarding(conn, verifier):
                    errors.append(
                        f"{where}.logical_steps {lid}.verifier_role cannot be "
                        f"onboarding assistant: {verifier}")

    if strict is not None:
        contract_errors = evidence_contract.validate_cycle_contract_plan(
            loop_step_id=str(strict.get("step_id") or ""),
            body_order=approved_order,
            body_by_id=body_by_id,
            body_deps=body_deps,
            cycles=cycles, resolved=resolved)
        if contract_errors_out is not None:
            contract_errors_out.extend(contract_errors)
        errors.extend(contract_errors)
    if total > MAX_SLICES:
        errors.append(f"plan expands to {total} slices; max is {MAX_SLICES}")
    for index, cycle in enumerate(cycles):
        if not isinstance(cycle, dict):
            continue
        seen_deps: set[str] = set()
        for dep in cycle.get("blocked_by") or []:
            dep_key = str(dep).strip()
            if not dep_key or dep_key not in key_index:
                errors.append(f"cycles[{index}] blocked_by {dep} is not in this plan")
            elif key_index[dep_key] >= index:
                errors.append(
                    f"cycles[{index}] blocked_by {dep_key} must reference an earlier cycle")
            elif dep_key in seen_deps:
                errors.append(f"cycles[{index}] duplicate blocked_by {dep_key}")
            else:
                seen_deps.add(dep_key)
    return errors


def _normalize_plan(conn: sqlite3.Connection, workflow_id: str,
                    loop_item_id: str, plan: dict, *,
                    resolved: _ResolvedContracts) -> dict:
    """Enrich a validated Split Plan with approved Loop Body metadata.

    Strict plans inherit title/entry/acceptance/role/dependencies from the
    approved Loop Body, so the Split Planner only chooses Cycle boundaries,
    materials and explicit role overrides. Legacy plans are stored untouched.
    """
    stored = copy.deepcopy(plan)
    strict = _strict_loop_context(conn, workflow_id, loop_item_id)
    if strict is None or not isinstance(stored, dict):
        return stored
    order_by_body = strict["body_order"]
    by_id = strict["body_by_id"]
    for cycle in stored.get("cycles") or []:
        if not isinstance(cycle, dict):
            continue
        raw_order = cycle.get("slice_order")
        if raw_order is None:
            raw_order = cycle.get("logical_steps")
        order = _normalize_order(raw_order)
        if not order:
            continue
        if isinstance(cycle.get("slice_order"), list):
            cycle["slice_order"] = order
        elif "slice_order" in cycle or "logical_steps" in cycle:
            cycle["slice_order"] = order
        cycle.setdefault("entry_logical_step_id", order[0])
        entries = _plan_logical_entries(cycle)
        normalized: list[dict] = []
        for lid in order:
            body = by_id.get(lid) or {}
            source = entries.get(lid) or {}
            item: dict = {
                "logical_step_id": lid,
                "title": str(source.get("title") or body.get("title") or lid),
                "depends_on": _body_deps(body),
            }
            for field in ("kind", "instructions", "contract", "entry",
                          "acceptance", "deliverables", "scope_paths",
                          "gate", "subagent_hint", "decision_authority",
                          "risk_level", "reversible", "escalate",
                          "decision_question", "decision_options",
                          "evidence_required", "artifact", "on_reject",
                          "max_rework"):
                value = source.get(field)
                if value is None:
                    value = body.get(field)
                if value is not None:
                    item[field] = copy.deepcopy(value)
            cycle_key = str(cycle.get("cycle_key") or cycle.get("key")
                            or "").strip()
            contract_mode = (
                evidence_contract.node_has_contract_fields(body)
                or evidence_contract.node_has_contract_fields(source))
            if contract_mode:
                contract = resolved.get((cycle_key, lid))
                if contract is None or contract.template != body or contract.source != source:
                    contract = evidence_contract.resolve_cycle_contract(
                        body, source, lid=lid,
                        label=f"cycle {cycle_key} logical step {lid}")
                for field in ("deliverables", "scope_paths", "evidence_contract",
                              "verification_contract"):
                    if contract.node.get(field) is not None:
                        item[field] = copy.deepcopy(contract.node[field])
                projection = contract.projection(
                    workflow_id=workflow_id,
                    loop_item_id=loop_item_id,
                    loop_step_id=str(strict.get("step_id") or ""),
                    cycle_key=cycle_key,
                    logical_step_id=lid)
                if projection is not None:
                    item["slice_evidence_contract"] = projection
                    item["slice_evidence_contract_hash"] = (
                        evidence_contract.contract_hash(projection))
                    if projection.get("requirements"):
                        item["evidence_required"] = True
            role = str(body.get("role") or body.get("role_slug") or "").strip()
            if role:
                item["role_slug"] = role
            verifier = (_plan_verifier(entries, lid)
                        or _body_verifier(body))
            if verifier:
                item["verifier_role"] = verifier
            normalized.append(item)
        cycle["logical_steps"] = normalized
        # Keep only approved body ids in role overrides in deterministic order.
        overrides = cycle.get("role_overrides")
        if isinstance(overrides, dict):
            cycle["role_overrides"] = {
                lid: str(overrides[lid]).strip()
                for lid in order if lid in overrides
            }
    return stored


def _task_id_for_workflow(conn: sqlite3.Connection,
                          workflow_id: str) -> str | None:
    try:
        row = conn.execute(
            "SELECT task_id FROM workflows WHERE id=?",
            (str(workflow_id),)).fetchone()
    except sqlite3.Error:
        return None
    return str(row["task_id"] or "") or None if row is not None else None


def _record_split_plan_metric(conn: sqlite3.Connection, workflow_id: str,
                              loop_item_id: str | None,
                              errors: list[str],
                              contract_errors: list[str]) -> None:
    from . import planning_metrics

    codes: list[str] = []
    for text in [*(contract_errors or []), *(errors or [])]:
        for match in re.findall(r"\[([a-z][a-z0-9_]+)\]", str(text)):
            if match not in codes:
                codes.append(match)
    planning_metrics.record_split_plan_validation(
        conn, task_id=_task_id_for_workflow(conn, workflow_id),
        workflow_id=workflow_id, loop_step_id=loop_item_id,
        failed=bool(errors), contract_failed=bool(contract_errors),
        error_codes=codes)


def submit_split_plan(conn: sqlite3.Connection, workflow_id: str,
                      loop_item_id: str, producer_slice_id: str,
                      plan: dict, *, created_by: str = "role") -> dict:
    loop_item_id = canonical_loop_item_id(conn, workflow_id, loop_item_id)
    contract_errors: list[str] = []
    resolved: _ResolvedContracts = {}
    errors = validate_split_plan(
        conn, workflow_id, loop_item_id, producer_slice_id, plan,
        contract_errors_out=contract_errors, resolved=resolved)
    _record_split_plan_metric(
        conn, workflow_id, loop_item_id, errors, contract_errors)
    if errors:
        raise ConflictError("; ".join(errors[:3]))
    stored_plan = _normalize_plan(
        conn, workflow_id, loop_item_id, plan, resolved=resolved)
    plan_hash = _plan_hash(stored_plan)
    existing = conn.execute(
        "SELECT * FROM cycle_split_plans WHERE workflow_id=? AND loop_item_id=? "
        "AND plan_hash=?", (workflow_id, loop_item_id, plan_hash)).fetchone()
    if existing is not None:
        return dict(existing)
    plan_id = _hid("plan_", workflow_id, loop_item_id, plan_hash)
    now = now_iso()
    try:
        conn.execute(
            "INSERT INTO cycle_split_plans "
            "(plan_id, workflow_id, loop_item_id, producer_slice_id, plan_hash, state, "
            "plan_json, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (plan_id, workflow_id, loop_item_id, producer_slice_id, plan_hash,
             "planned", json.dumps(stored_plan, ensure_ascii=False), created_by, now),
        )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return dict(conn.execute(
        "SELECT * FROM cycle_split_plans WHERE plan_id=?", (plan_id,)).fetchone())


def list_split_plans(conn: sqlite3.Connection, workflow_id: str,
                     *, loop_item_id: str | None = None) -> list[dict]:
    clauses = ["workflow_id=?"]
    params: list = [workflow_id]
    if loop_item_id:
        canonical = canonical_loop_item_id(conn, workflow_id, loop_item_id)
        clauses.append("loop_item_id=?")
        params.append(canonical)
    rows = conn.execute(
        "SELECT * FROM cycle_split_plans WHERE " + " AND ".join(clauses)
        + " ORDER BY created_at DESC, rowid DESC", params).fetchall()
    out: list[dict] = []
    for row in rows:
        item = dict(row)
        item["cycles"] = [
            dict(cycle) for cycle in conn.execute(
                "SELECT * FROM cycles WHERE split_plan_id=? ORDER BY cycle_key",
                (item["plan_id"],))]
        item["materials"] = [
            dict(material) for material in conn.execute(
                "SELECT * FROM cycle_materials WHERE plan_id=? ORDER BY material_id",
                (item["plan_id"],))]
        out.append(item)
    return out


def split_plan_context(conn: sqlite3.Connection, workflow_id: str) -> dict:
    """Read-only contract for Split Planners/UI: approved Loop Body steps."""
    wf = conn.execute(
        "SELECT id, task_id FROM workflows WHERE id=?", (workflow_id,)).fetchone()
    if wf is None:
        raise LookupError(workflow_id)
    loops: list[dict] = []
    for item in _definition_loops(conn, workflow_id):
        raw_cycles = item["loop"].get("cycles")
        from_step = (str(raw_cycles.get("from_step") or "").strip()
                     if isinstance(raw_cycles, dict) else "")
        source_kind = (
            "from_step" if from_step else
            "artifact" if isinstance(raw_cycles, dict) and raw_cycles.get("artifact")
            else "literal" if isinstance(raw_cycles, list) else "none")
        order, by_id = _loop_body_specs(item["loop"])
        loops.append({
            "loop_item_id": _hid("loop_", workflow_id, item["step_id"]),
            "step_id": item["step_id"],
            "loop_key": item["loop_key"] or None,
            "loop_kind": str(item["loop"].get("kind") or "") or None,
            "cycles_source": {"kind": source_kind, "from_step": from_step or None},
            "split_plan_producer_step_id": from_step or None,
            "legacy_cycle_source": source_kind in ("artifact", "literal"),
            "logical_steps": [{
                "logical_step_id": lid,
                "title": str((by_id.get(lid) or {}).get("title") or lid),
                "depends_on": _body_deps(by_id.get(lid) or {}),
                "role_slug": str((by_id.get(lid) or {}).get("role")
                                 or (by_id.get(lid) or {}).get("role_slug") or "")
                or None,
                "verifier_role": _body_verifier(by_id.get(lid) or {}) or None,
                # #502: approved template-level evidence contract (lower bound
                # each cycle Slice inherits and may only refine, never weaken).
                **evidence_contract.canonical_contract_fields(
                    by_id.get(lid) or {}),
            } for lid in order],
        })
    return {
        "workflow_id": workflow_id,
        "task_id": str(wf["task_id"]),
        "loops": loops,
        "limits": {"max_cycles": MAX_CYCLES, "max_slices": MAX_SLICES},
    }


def _advanced_reason(conn: sqlite3.Connection, cycle_id: str) -> str:
    """Return a human-readable reason a Cycle cannot be replaced, if any."""
    row = conn.execute(
        "SELECT slice_id, status FROM workflow_slices WHERE cycle_id=? AND ("
        "COALESCE(status,'') NOT IN ('pending','skipped') "
        "OR run_id IS NOT NULL OR lease_id IS NOT NULL) LIMIT 1",
        (cycle_id,)).fetchone()
    if row is not None:
        return f"slice {row['slice_id']} is {row['status']}"
    for table in ("cycle_working_sets", "candidate_versions",
                  "agent_evidence", "acceptance_evidence"):
        try:
            found = conn.execute(
                f"SELECT 1 FROM {table} WHERE cycle_id=? LIMIT 1",
                (cycle_id,)).fetchone()
        except sqlite3.Error:
            continue
        if found is not None:
            return f"{table} exists"
    try:
        pending = conn.execute(
            "SELECT 1 FROM decision_requests WHERE state='pending' AND slice_id IN "
            "(SELECT slice_id FROM workflow_slices WHERE cycle_id=?) LIMIT 1",
            (cycle_id,)).fetchone()
    except sqlite3.Error:
        pending = None
    if pending is not None:
        return "human decision is pending"
    return ""


def _loop_item_aliases(conn: sqlite3.Connection, workflow_id: str,
                       loop_item_id: str) -> list[str]:
    """Canonical loop id plus legacy raw loop-step ids for the same loop."""
    aliases = {loop_item_id}
    try:
        rows = conn.execute(
            "SELECT step_id FROM workflow_steps WHERE workflow_id=? "
            "AND slice_kind='loop_header'", (workflow_id,)).fetchall()
    except sqlite3.Error:
        rows = []
    for row in rows:
        step_id = str(row["step_id"] or "")
        if step_id and _hid("loop_", workflow_id, step_id) == loop_item_id:
            aliases.add(step_id)
    for item in _definition_loops(conn, workflow_id):
        if _hid("loop_", workflow_id, item["step_id"]) == loop_item_id:
            aliases.add(item["step_id"])
            if item["loop_key"]:
                aliases.add(item["loop_key"])
    return sorted(aliases)


def _drop_revised_cycles(conn: sqlite3.Connection, workflow_id: str,
                         loop_item_ids: list[str]) -> None:
    """Replace an earlier plan's Cycles for the same loop, only if untouched."""
    marks = ",".join("?" for _ in loop_item_ids)
    rows = conn.execute(
        f"SELECT cycle_id, cycle_key FROM cycles WHERE workflow_id=? AND "
        f"loop_item_id IN ({marks}) ORDER BY cycle_key",
        (workflow_id, *loop_item_ids)).fetchall()
    if not rows:
        return
    blocked = [
        f"{row['cycle_key']} ({reason})"
        for row in rows
        if (reason := _advanced_reason(conn, row["cycle_id"]))
    ]
    if blocked:
        raise ConflictError(
            "cannot replace cycles that already advanced: "
            + ", ".join(blocked)
            + "; publish a revision before execution starts")
    ids = [str(row["cycle_id"]) for row in rows]
    marks = ",".join("?" for _ in ids)
    conn.execute(
        f"DELETE FROM cycle_materials WHERE cycle_id IN ({marks})", ids)
    from .loop_slices import discard_cycle_slices
    discard_cycle_slices(conn, ids)
    conn.execute(f"DELETE FROM cycles WHERE cycle_id IN ({marks})", ids)


def publish_split_plan(conn: sqlite3.Connection, plan_id: str) -> dict:
    row = conn.execute(
        "SELECT * FROM cycle_split_plans WHERE plan_id=?", (plan_id,)).fetchone()
    if row is None:
        raise LookupError(plan_id)
    if row["state"] == "published":
        return _published(conn, plan_id)
    if row["state"] not in ("planned", "validated"):
        raise ConflictError(f"plan is {row['state']}, not publishable")
    plan = json.loads(row["plan_json"])
    now = now_iso()
    contract_errors: list[str] = []
    try:
        loop_item_id = canonical_loop_item_id(
            conn, row["workflow_id"], row["loop_item_id"])
        if loop_item_id != row["loop_item_id"]:
            conn.execute(
                "UPDATE cycle_split_plans SET loop_item_id=? WHERE plan_id=?",
                (loop_item_id, plan_id))
        # Revalidate against the current approved Loop Body before any write.
        errors = validate_split_plan(
            conn, row["workflow_id"], loop_item_id,
            str(row["producer_slice_id"] or ""), plan,
            contract_errors_out=contract_errors)
        _record_split_plan_metric(
            conn, row["workflow_id"], loop_item_id, errors, contract_errors)
        if errors:
            raise ConflictError("; ".join(errors[:3]))
        # A revised plan for the same loop replaces its Cycles atomically.
        # Advanced Cycles are never discarded; the conflict names the blocker.
        loop_aliases = _loop_item_aliases(
            conn, row["workflow_id"], loop_item_id)
        _drop_revised_cycles(conn, row["workflow_id"], loop_aliases)
        for cycle in plan.get("cycles") or []:
            key = str(cycle.get("cycle_key") or cycle.get("key") or "")
            cycle_id = _hid("cyc_", row["workflow_id"], loop_item_id, key)
            order = cycle.get("slice_order") or cycle.get("logical_steps") or []
            conn.execute(
                "INSERT INTO cycles "
                "(cycle_id, workflow_id, loop_item_id, cycle_key, title, "
                "delivers_json, acceptance_json, entry_json, blocked_by_json, "
                "role_overrides_json, state, split_plan_id, "
                "entry_logical_step_id, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (cycle_id, row["workflow_id"], loop_item_id, key,
                 str(cycle.get("title") or key),
                 json.dumps(cycle.get("delivers") or [], ensure_ascii=False),
                 json.dumps(cycle.get("acceptance") or [], ensure_ascii=False),
                 json.dumps(cycle.get("entry") or [], ensure_ascii=False),
                 json.dumps(cycle.get("blocked_by") or [], ensure_ascii=False),
                 json.dumps(cycle.get("role_overrides") or {}, ensure_ascii=False),
                 "published", plan_id,
                 str(cycle.get("entry_logical_step_id")
                     or (order[0] if order else "") or "") or None, now),
            )
            _persist_cycle_materials(
                conn, plan_id=plan_id, cycle_id=cycle_id,
                materials=cycle.get("materials") or [], stamp=now)
        _transition_plan_state(
            conn, plan_id, "published",
            from_states=("planned", "validated"), published_at=now)
        # Every other plan for this loop is stale: a revised plan replaced its
        # cycles, and older planned revisions would now conflict. Never leave
        # one permanently in ``planned`` or claiming to own deleted cycles.
        alias_marks = ",".join("?" for _ in loop_aliases)
        stale_rows = conn.execute(
            "SELECT plan_id, state FROM cycle_split_plans "
            f"WHERE workflow_id=? AND loop_item_id IN ({alias_marks}) "
            "AND plan_id<>? AND state IN ('planned','validated','published')",
            (row["workflow_id"], *loop_aliases, plan_id)).fetchall()
        for stale in stale_rows:
            _transition_plan_state(
                conn, str(stale["plan_id"]), "rejected",
                from_states=(str(stale["state"]),),
                rejection_reason=f"superseded by {plan_id}")
        from .loop_slices import instantiate_cycle_slices
        instantiate_cycle_slices(conn, plan_id)
        conn.commit()
    except ConflictError as exc:
        conn.rollback()
        # The rollback above also discards any metric written inside the
        # validation transaction; record the failure after rollback.
        _record_split_plan_metric(
            conn, row["workflow_id"], row["loop_item_id"], [str(exc)],
            contract_errors)
        _transition_plan_state(
            conn, plan_id, "rejected",
            from_states=("planned", "validated"),
            rejection_reason=str(exc))
        conn.commit()
        raise
    except BaseException:
        conn.rollback()
        raise
    return _published(conn, plan_id)


def _published(conn: sqlite3.Connection, plan_id: str) -> dict:
    row = conn.execute(
        "SELECT * FROM cycle_split_plans WHERE plan_id=?", (plan_id,)).fetchone()
    if row is None:
        raise LookupError(plan_id)
    plan = dict(row)
    plan["cycles"] = [
        dict(row) for row in conn.execute(
            "SELECT * FROM cycles WHERE split_plan_id=? ORDER BY cycle_key",
            (plan_id,))
    ]
    plan["materials"] = [
        dict(row) for row in conn.execute(
            "SELECT * FROM cycle_materials WHERE plan_id=? ORDER BY material_id",
            (plan_id,))
    ]
    return plan




# ---- #507: idempotent cycle context repair ---------------------------------


def _raw_loop_id_for_loop_item(
        conn: sqlite3.Connection, workflow_id: str,
        loop_item_id: str) -> str:
    for item in _definition_loops(conn, workflow_id):
        if _hid("loop_", workflow_id, item["step_id"]) == loop_item_id:
            return item["step_id"]
    try:
        for row in conn.execute(
                "SELECT step_id FROM workflow_steps WHERE workflow_id=? "
                "AND slice_kind='loop_header'", (workflow_id,)):
            step_id = str(row["step_id"] or "")
            if step_id and _hid("loop_", workflow_id, step_id) == loop_item_id:
                return step_id
    except sqlite3.Error:
        pass
    return ""


def _cycle_spec_from_plan_row(plan_row, cycle_key: str) -> dict:
    if plan_row is None:
        return {}
    payload = _load_dict(plan_row["plan_json"] if isinstance(
        plan_row, sqlite3.Row) else (plan_row or {}).get("plan_json"))
    for cycle in payload.get("cycles") or []:
        if not isinstance(cycle, dict):
            continue
        key = str(cycle.get("cycle_key") or cycle.get("key") or "")
        if key == str(cycle_key or ""):
            return dict(cycle)
    return {}


def _apply_cycle_spec_fields(
        conn: sqlite3.Connection, cycle_row: dict, spec: dict,
        plan_id: str, *, stamp: str) -> bool:
    """Attach a canonical Split Plan + fill empty cycle fields/materials."""
    cycle_id = str(cycle_row.get("cycle_id") or "")
    if not cycle_id or not plan_id:
        return False
    changed = False
    sets = ["split_plan_id=?", "state='published'"]
    params: list[object] = [plan_id]
    if str(cycle_row.get("split_plan_id") or "") != plan_id:
        changed = True
    if str(cycle_row.get("state") or "") != "published":
        changed = True
    if not str(cycle_row.get("title") or "").strip() and spec.get("title"):
        sets.append("title=?")
        params.append(str(spec.get("title")))
        changed = True
    for field, column in (
            ("delivers", "delivers_json"),
            ("acceptance", "acceptance_json"),
            ("entry", "entry_json"),
            ("blocked_by", "blocked_by_json")):
        existing = _load_list(cycle_row.get(column))
        raw = spec.get(field)
        if not existing and isinstance(raw, list) and raw:
            sets.append(f"{column}=?")
            params.append(json.dumps(raw, ensure_ascii=False))
            changed = True
    if not cycle_row.get("role_overrides_json") or _load_dict(
            cycle_row.get("role_overrides_json")) == {}:
        raw_overrides = spec.get("role_overrides")
        if isinstance(raw_overrides, dict) and raw_overrides:
            sets.append("role_overrides_json=?")
            params.append(json.dumps(raw_overrides, ensure_ascii=False))
            changed = True
    if not str(cycle_row.get("entry_logical_step_id") or "").strip():
        entry_id = str(spec.get("entry_logical_step_id") or "").strip()
        if not entry_id:
            order = _normalize_order(spec.get("slice_order")
                                     or spec.get("logical_steps"))
            entry_id = order[0] if order else ""
        if entry_id:
            sets.append("entry_logical_step_id=?")
            params.append(entry_id)
            changed = True
    if changed:
        conn.execute(
            f"UPDATE cycles SET {', '.join(sets)} WHERE cycle_id=?",
            (*params, cycle_id))
    count = conn.execute(
        "SELECT COUNT(*) FROM cycle_materials WHERE cycle_id=?",
        (cycle_id,)).fetchone()[0]
    wrong_plan = conn.execute(
        "SELECT 1 FROM cycle_materials WHERE cycle_id=? AND plan_id<>? LIMIT 1",
        (cycle_id, plan_id)).fetchone() is not None
    materials = spec.get("materials") or []
    if isinstance(materials, list) and materials and (count == 0 or wrong_plan):
        _persist_cycle_materials(
            conn, plan_id=plan_id, cycle_id=cycle_id,
            materials=materials, stamp=stamp)
        changed = True
    # The updated cycle row counts as a repair even if fields matched.
    if str(cycle_row.get("split_plan_id") or "") != plan_id:
        changed = True
    return changed


def repair_cycle_split_plan(
        conn: sqlite3.Connection, workflow_id: str, cycle_id: str, *,
        now: str | None = None) -> dict:
    """#507: idempotently restore a Cycle's canonical Split Plan + materials.

    Resolution order:
    1. the referenced plan row is a published plan (ensure fields/materials);
    2. another published plan exists for the same loop (re-attach canonically);
    3. runtime loop repair rebuilds the plan from persisted producer plan_json
       / loop definition inputs (``repair_runtime_split_plans``);
    4. otherwise report ``no_persisted_plan`` so the remediation engine can
       rerun the Split Planner producer Slice instead.
    """
    stamp = now or now_iso()
    row = conn.execute(
        "SELECT * FROM cycles WHERE cycle_id=? AND workflow_id=?",
        (cycle_id, workflow_id)).fetchone()
    if row is None:
        return {"repaired": False, "changed": False,
                "reason": "cycle_missing", "plan_id": None}
    cycle = dict(row)
    plan_id = str(cycle.get("split_plan_id") or "").strip()
    plan_row = None
    if plan_id:
        plan_row = conn.execute(
            "SELECT * FROM cycle_split_plans WHERE plan_id=? AND workflow_id=?",
            (plan_id, workflow_id)).fetchone()
    if plan_row is not None and str(plan_row["state"] or "") == "published":
        spec = _cycle_spec_from_plan_row(plan_row, cycle["cycle_key"])
        changed = _apply_cycle_spec_fields(
            conn, cycle, spec, plan_id, stamp=stamp)
        return {"repaired": True, "changed": bool(changed),
                "reason": "plan_present", "plan_id": plan_id}
    try:
        loop_item_id = canonical_loop_item_id(
            conn, workflow_id, cycle.get("loop_item_id"))
    except ConflictError:
        loop_item_id = str(cycle.get("loop_item_id") or "")
    aliases = _loop_item_aliases(conn, workflow_id, loop_item_id)
    marks = ",".join("?" for _ in aliases)
    published_rows = conn.execute(
        f"SELECT * FROM cycle_split_plans WHERE workflow_id=? "
        f"AND loop_item_id IN ({marks}) AND state='published' "
        "ORDER BY COALESCE(published_at, created_at) DESC, rowid DESC",
        (workflow_id, *aliases)).fetchall()
    for candidate in published_rows:
        spec = _cycle_spec_from_plan_row(candidate, cycle["cycle_key"])
        if not spec:
            continue
        changed = _apply_cycle_spec_fields(
            conn, cycle, spec, str(candidate["plan_id"]), stamp=stamp)
        raw_loop_id = _raw_loop_id_for_loop_item(
            conn, workflow_id, loop_item_id)
        if raw_loop_id:
            loop_spec = next(
                (item["loop"] for item in _definition_loops(conn, workflow_id)
                 if item["step_id"] == raw_loop_id), {})
            ensure_loop_item(
                conn, workflow_id, loop_item_id, raw_loop_id,
                now=stamp, loop_kind=str(
                    (loop_spec or {}).get("kind") or "delivery"))
        return {"repaired": True, "changed": True,
                "reason": "reattached_published_plan",
                "plan_id": str(candidate["plan_id"])}
    # Runtime loops: rebuild the published plan from persisted producer inputs.
    try:
        repaired_runtime = repair_runtime_split_plans(conn, workflow_id)
    except (ConflictError, sqlite3.Error):
        repaired_runtime = 0
    fresh = conn.execute(
        "SELECT * FROM cycles WHERE cycle_id=? AND workflow_id=?",
        (cycle_id, workflow_id)).fetchone()
    fresh_plan_id = str((fresh or {})["split_plan_id"] or "").strip() if fresh else ""
    fresh_plan = None
    if fresh_plan_id:
        fresh_plan = conn.execute(
            "SELECT * FROM cycle_split_plans WHERE plan_id=? AND workflow_id=?",
            (fresh_plan_id, workflow_id)).fetchone()
    if (fresh_plan is not None
            and str(fresh_plan["state"] or "") == "published"):
        spec = _cycle_spec_from_plan_row(
            fresh_plan, str(fresh["cycle_key"] or ""))
        changed = _apply_cycle_spec_fields(
            conn, dict(fresh), spec, fresh_plan_id, stamp=stamp)
        return {"repaired": True, "changed": True,
                "reason": "runtime_repaired", "plan_id": fresh_plan_id,
                "runtime_repaired": int(repaired_runtime or 0)}
    return {"repaired": False, "changed": False,
            "reason": "no_persisted_plan", "plan_id": None}


def repair_cycle_materials(
        conn: sqlite3.Connection, workflow_id: str, cycle_id: str, *,
        now: str | None = None) -> dict:
    """#507: idempotently rebuild missing Cycle entry materials from canonical data."""
    stamp = now or now_iso()
    row = conn.execute(
        "SELECT * FROM cycles WHERE cycle_id=? AND workflow_id=?",
        (cycle_id, workflow_id)).fetchone()
    if row is None:
        return {"repaired": False, "changed": False,
                "reason": "cycle_missing", "material_count": 0}
    cycle = dict(row)
    existing_count = conn.execute(
        "SELECT COUNT(*) FROM cycle_materials WHERE cycle_id=?",
        (cycle_id,)).fetchone()[0]
    if existing_count:
        return {"repaired": True, "changed": False,
                "reason": "already_present",
                "material_count": int(existing_count)}
    plan_id = str(cycle.get("split_plan_id") or "").strip()
    plan_row = conn.execute(
        "SELECT * FROM cycle_split_plans WHERE plan_id=? AND workflow_id=?",
        (plan_id, workflow_id)).fetchone() if plan_id else None
    raw = _cycle_spec_from_plan_row(plan_row, cycle["cycle_key"]) if plan_row else {}
    if not raw:
        raw = {
            "cycle_key": cycle["cycle_key"],
            "entry": _load_list(cycle.get("entry_json")),
            "materials": [],
        }
    loop_item_id = str(cycle.get("loop_item_id") or "")
    raw_loop_id = _raw_loop_id_for_loop_item(
        conn, workflow_id, loop_item_id)
    materials = _recover_cycle_materials(
        conn, workflow_id=workflow_id, raw_loop_id=raw_loop_id,
        cycle_key=str(cycle["cycle_key"] or ""), raw=raw,
        existing_row=cycle, existing_materials=[])
    if not materials:
        return {"repaired": False, "changed": False,
                "reason": "no_canonical_materials", "material_count": 0}
    _persist_cycle_materials(
        conn, plan_id=plan_id or str((plan_row or {}).get("plan_id") or ""),
        cycle_id=cycle_id, materials=materials, stamp=stamp)
    # Normalize cycle entry criteria from the canonical plan when empty.
    entry_list = _load_list(cycle.get("entry_json"))
    spec_entry = raw.get("entry")
    if not entry_list and isinstance(spec_entry, list) and spec_entry:
        conn.execute(
            "UPDATE cycles SET entry_json=? WHERE cycle_id=?",
            (json.dumps(spec_entry, ensure_ascii=False), cycle_id))
    return {"repaired": True, "changed": True,
            "reason": "recovered", "material_count": len(materials)}


# ---- runtime Split Plan producer (step-level loop ``cycles.from_step``) -----

RUNTIME_SPLIT_PLAN_REPAIR_MARKER = "schema.v18x_runtime_split_plans_v2"


def _load_list(value: object) -> list:
    if isinstance(value, list):
        return list(value)
    if value is None:
        return []
    try:
        parsed = json.loads(value) if isinstance(value, str) else value
    except (TypeError, ValueError):
        return []
    return list(parsed) if isinstance(parsed, list) else []


def _load_dict(value: object) -> dict:
    if isinstance(value, dict):
        return dict(value)
    if not isinstance(value, str) or not value.strip():
        return {}
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _coerce_material(value: object) -> dict | None:
    if isinstance(value, str):
        ref = value.strip()
        if not ref:
            return None
        return {"kind": "note", "ref": ref, "must_read": False}
    if not isinstance(value, dict):
        return None
    ref = str(value.get("ref") or value.get("path")
              or value.get("label") or "").strip()
    if not ref:
        return None
    return {
        "kind": str(value.get("kind") or "file"),
        "ref": ref,
        "digest": value.get("digest") or value.get("sha256"),
        "archived_path": value.get("archived_path"),
        "must_read": bool(value.get("must_read")),
    }


def _as_material_dicts(value: object) -> list[dict]:
    if isinstance(value, list):
        out: list[dict] = []
        for item in value:
            material = _coerce_material(item)
            if material is not None:
                out.append(material)
        return out
    material = _coerce_material(value)
    return [material] if material is not None else []


def _materials_for_cycle_value(value: object, cycle_key: str) -> list[dict]:
    if isinstance(value, dict):
        if any(key in value for key in ("ref", "path", "label")):
            return _as_material_dicts(value)
        keyed = value.get(cycle_key)
        return _as_material_dicts(keyed) if keyed is not None else []
    if isinstance(value, list):
        keyed_entries = [
            item for item in value
            if isinstance(item, dict) and str(
                item.get("cycle_key") or item.get("key") or "").strip()
        ]
        if keyed_entries:
            matched = [
                item for item in keyed_entries
                if str(item.get("cycle_key") or item.get("key") or "").strip()
                == cycle_key
            ]
            return _as_material_dicts(matched)
        return _as_material_dicts(value)
    return _as_material_dicts(value)


def _definition_materials_for_cycle(
        conn: sqlite3.Connection, workflow_id: str, raw_loop_id: str,
        cycle_key: str) -> list[dict]:
    definition = _workflow_definition(conn, workflow_id)
    steps = definition.get("steps") or definition.get("children") or []
    for step in steps if isinstance(steps, list) else []:
        if not isinstance(step, dict):
            continue
        loop = step.get("loop")
        if not isinstance(loop, dict):
            continue
        step_id = str(step.get("id") or step.get("step_id") or "").strip()
        loop_key = str(loop.get("loop_key") or "").strip()
        if raw_loop_id not in (step_id, loop_key):
            continue
        candidates: list[object] = [loop.get("materials"), step.get("materials")]
        for spec in loop.get("body") or []:
            if isinstance(spec, dict):
                candidates.append(spec.get("materials"))
        for value in candidates:
            materials = _materials_for_cycle_value(value, cycle_key)
            if materials:
                return materials
    return _materials_for_cycle_value(definition.get("materials"), cycle_key)


def _existing_cycle_context(
        conn: sqlite3.Connection, workflow_id: str, loop_item_id: str
) -> tuple[dict[str, dict], dict[str, list[dict]]]:
    cycles: dict[str, dict] = {}
    try:
        rows = conn.execute(
            "SELECT * FROM cycles WHERE workflow_id=? AND loop_item_id=?",
            (workflow_id, loop_item_id)).fetchall()
    except sqlite3.Error:
        return {}, {}
    for row in rows:
        key = str(row["cycle_key"] or "")
        if key:
            cycles[key] = dict(row)
    materials: dict[str, list[dict]] = {}
    for key, row in cycles.items():
        try:
            rows = conn.execute(
                "SELECT * FROM cycle_materials WHERE cycle_id=? "
                "ORDER BY material_id", (row["cycle_id"],)).fetchall()
        except sqlite3.Error:
            rows = []
        if rows:
            materials[key] = [dict(item) for item in rows]
    return cycles, materials


def _recover_cycle_materials(
    conn: sqlite3.Connection,
    *,
    workflow_id: str,
    raw_loop_id: str,
    cycle_key: str,
    raw: dict,
    existing_row: dict | None,
    existing_materials: list[dict],
) -> list[dict]:
    raw_materials = raw.get("materials")
    if raw_materials is not None:
        materials = _materials_for_cycle_value(raw_materials, cycle_key)
        if materials:
            return materials
    if existing_materials:
        materials = _as_material_dicts(
            [dict(row) for row in existing_materials])
        if materials:
            return materials
    definition_materials = _definition_materials_for_cycle(
        conn, workflow_id, raw_loop_id, cycle_key)
    if definition_materials:
        return definition_materials
    # Real pre-fix plan_json lost materials but kept the cycle entry criteria;
    # keep those as non-blocking note materials so cycle_materials and the
    # context packet entry_materials block are restored where possible.
    entries = raw.get("entry")
    if not isinstance(entries, list) or not entries:
        entries = _load_list((existing_row or {}).get("entry_json"))
    return [
        {"kind": "note", "ref": str(item).strip(), "must_read": False}
        for item in entries or []
        if str(item or "").strip()
    ]


def _runtime_loop_identity(
        conn: sqlite3.Connection, workflow_id: str,
        loop_id: str) -> tuple[str, str]:
    """Resolve a raw loop header id or canonical loop_item_id to both forms."""
    raw = str(loop_id or "").strip()
    candidates: list[str] = []
    try:
        candidates = [
            str(row["step_id"]) for row in conn.execute(
                "SELECT step_id FROM workflow_steps WHERE workflow_id=? "
                "AND slice_kind='loop_header'", (workflow_id,))
            if str(row["step_id"] or "").strip()
        ]
    except sqlite3.Error:
        candidates = []
    for item in _definition_loops(conn, workflow_id):
        if item["step_id"] not in candidates:
            candidates.append(item["step_id"])
    for step_id in candidates:
        canonical = _hid("loop_", workflow_id, step_id)
        if raw in (step_id, canonical):
            return canonical, step_id
    return canonical_loop_item_id(conn, workflow_id, raw), raw


def _runtime_cycle_plan_payload(
        conn: sqlite3.Connection, workflow_id: str, loop_item_id: str,
        cycles: list[dict], *, rationale: str | None = None,
        raw_loop_id: str | None = None) -> dict:
    """Build the canonical Split Plan shape from runtime ``plan_json`` cycles.

    Runtime cycles carry the Loop Body Logical Steps from the consumer loop; the
    approved body is the single source of truth, so the payload is enriched via
    ``_normalize_plan`` exactly like a submitted Split Plan. Pre-fix rows that
    lost materials recover them from the producer plan, loop definition or the
    cycle entry criteria.
    """
    strict = _strict_loop_context(conn, workflow_id, loop_item_id)
    body_order = list(strict["body_order"]) if strict is not None else []
    if raw_loop_id is None:
        raw_loop_id = ""
        for item in _definition_loops(conn, workflow_id):
            if _hid("loop_", workflow_id, item["step_id"]) == loop_item_id:
                raw_loop_id = item["step_id"]
                break
    existing_cycles, existing_materials = _existing_cycle_context(
        conn, workflow_id, loop_item_id)
    id_to_key = {
        str(row.get("cycle_id")): key
        for key, row in existing_cycles.items()
        if row.get("cycle_id")
    }
    prepared: list[dict] = []
    for raw in cycles or []:
        if not isinstance(raw, dict):
            continue
        key = str(raw.get("key") or raw.get("cycle_key") or "").strip()
        if not key:
            continue
        existing_row = existing_cycles.get(key)

        def _text_list(field: str, json_field: str) -> list:
            value = raw.get(field)
            if isinstance(value, list):
                return list(value)
            return _load_list((existing_row or {}).get(json_field))

        raw_blocked = raw.get("blocked_by")
        if isinstance(raw_blocked, list):
            blocked_by = list(raw_blocked)
        elif existing_row is not None:
            blocked_by = [
                id_to_key.get(str(item), str(item))
                for item in _load_list(existing_row.get("blocked_by_json"))
            ]
        else:
            blocked_by = []
        raw_overrides = raw.get("role_overrides")
        if isinstance(raw_overrides, dict):
            role_overrides = dict(raw_overrides)
        elif existing_row is not None:
            role_overrides = _load_dict(
                existing_row.get("role_overrides_json"))
        else:
            role_overrides = {}
        item: dict = {
            "cycle_key": key,
            "title": str(raw.get("title")
                         or (existing_row or {}).get("title") or key),
            "delivers": _text_list("delivers", "delivers_json"),
            "acceptance": _text_list("acceptance", "acceptance_json"),
            "entry": _text_list("entry", "entry_json"),
            "blocked_by": blocked_by,
            "materials": _recover_cycle_materials(
                conn, workflow_id=workflow_id, raw_loop_id=raw_loop_id,
                cycle_key=key, raw=raw, existing_row=existing_row,
                existing_materials=existing_materials.get(key, [])),
        }
        if role_overrides:
            item["role_overrides"] = role_overrides
        for field in ("slice_order", "logical_steps",
                      "entry_logical_step_id"):
            if raw.get(field) is not None:
                item[field] = copy.deepcopy(raw[field])
        if body_order:
            raw_order = (
                item.get("slice_order")
                if item.get("slice_order") is not None
                else item.get("logical_steps"))
            order = _normalize_order(raw_order) if raw_order is not None else []
            if not order:
                item["slice_order"] = list(body_order)
                order = list(body_order)
            if not item.get("entry_logical_step_id"):
                item["entry_logical_step_id"] = order[0]
        if not item.get("entry_logical_step_id"):
            existing_entry = str(
                (existing_row or {}).get("entry_logical_step_id") or "").strip()
            if existing_entry:
                item["entry_logical_step_id"] = existing_entry
        prepared.append(item)
    resolved: _ResolvedContracts = {}
    payload: dict = {"schema_version": 2, "cycles": prepared}
    if rationale:
        payload["rationale"] = rationale
    if strict is not None:
        body_deps = {
            lid: _body_deps((strict.get("body_by_id") or {}).get(lid) or {})
            for lid in body_order
        }
        errors = evidence_contract.validate_cycle_contract_plan(
            loop_step_id=str(strict.get("step_id") or ""),
            body_order=body_order,
            body_by_id=strict.get("body_by_id") or {},
            body_deps=body_deps,
            cycles=prepared, resolved=resolved)
        _record_split_plan_metric(
            conn, workflow_id, loop_item_id, errors, errors)
        if errors:
            raise ConflictError("; ".join(errors[:3]))
    return _normalize_plan(
        conn, workflow_id, loop_item_id, payload, resolved=resolved)


def ensure_loop_item(
    conn: sqlite3.Connection,
    workflow_id: str,
    loop_item_id: str,
    raw_loop_id: str,
    *,
    now: str | None = None,
    loop_kind: str | None = None,
) -> None:
    """Canonical ``loop_items`` writer for runtime-produced Split Plan loops."""
    stamp = now or now_iso()
    try:
        row = conn.execute(
            "SELECT status, created_at FROM workflow_steps "
            "WHERE workflow_id=? AND step_id=? AND slice_kind='loop_header'",
            (workflow_id, raw_loop_id)).fetchone()
    except sqlite3.Error:
        row = None
    if loop_kind is None:
        loop_def = next(
            (item for item in _definition_loops(conn, workflow_id)
             if item["step_id"] == raw_loop_id), None)
        loop_kind = str(
            ((loop_def or {}).get("loop") or {}).get("kind") or "delivery")
    status = str(row["status"] or "pending") if row is not None else "pending"
    created_at = str(
        (row["created_at"] if row is not None else "") or stamp)
    loop_key = raw_loop_id.rsplit(".", 1)[-1]
    conn.execute(
        "INSERT OR IGNORE INTO loop_items "
        "(loop_item_id, workflow_id, parent_loop_item_id, containing_cycle_id, "
        " parent_slice_id, depth, loop_key, loop_kind, path, status, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (loop_item_id, workflow_id, None, None, None, 1, loop_key,
         loop_kind or "delivery", f"loop/{raw_loop_id}", status,
         created_at or stamp))


def _runtime_contract_projection_updates(
        conn: sqlite3.Connection, workflow_id: str, loop_item_id: str,
        payload: dict) -> list[tuple[str, str, str, str]]:
    """Resolve runtime cycle Slice contract projections before any writes.

    Existing published projections are immutable: a differing contract must
    go through a new Split Plan version instead of being silently rewritten.
    Returns ``(slice_id, cycle_key, logical_step_id, contract_json)`` updates.
    """
    updates: list[tuple[str, str, str, str]] = []
    for cycle in payload.get("cycles") or []:
        if not isinstance(cycle, dict):
            continue
        key = str(cycle.get("cycle_key") or cycle.get("key") or "")
        for item in cycle.get("logical_steps") or []:
            if not isinstance(item, dict):
                continue
            lid = str(item.get("logical_step_id") or item.get("id") or "")
            projection = item.get("slice_evidence_contract")
            if not lid or not isinstance(projection, dict):
                continue
            raw_json, contract_hash = (
                evidence_contract.dump_slice_evidence_contract(projection))
            rows = conn.execute(
                "SELECT slice_id, slice_evidence_contract_json, "
                "slice_evidence_contract_hash FROM workflow_slices "
                "WHERE workflow_id=? AND loop_item_id=? AND cycle_key=? "
                "AND logical_step_id=? AND slice_kind='loop_slice'",
                (workflow_id, loop_item_id, key, lid)).fetchall()
            for row in rows:
                existing = row["slice_evidence_contract_json"]
                if existing:
                    existing_hash = row["slice_evidence_contract_hash"]
                    if existing_hash != contract_hash:
                        raise ConflictError(
                            "slice "
                            f"{row['slice_id']} published evidence contract "
                            "is immutable; revise through a new Split Plan "
                            f"version (cycle {key} logical step {lid})")
                    continue
                updates.append(
                    (str(row["slice_id"]), key, lid, raw_json))
    return updates


def _persist_runtime_plan(
    conn: sqlite3.Connection,
    *,
    workflow_id: str,
    loop_item_id: str,
    raw_loop_id: str,
    producer_slice_id: str,
    payload: dict,
    created_by: str,
    stamp: str,
    loop_kind: str | None = None,
) -> dict | None:
    if not isinstance(payload, dict) or not payload.get("cycles"):
        return None
    contract_updates = _runtime_contract_projection_updates(
        conn, workflow_id, loop_item_id, payload)
    plan_hash = _plan_hash(payload)
    plan_id = _hid("plan_", workflow_id, loop_item_id, plan_hash)
    plan_json = json.dumps(payload, ensure_ascii=False)
    existing = conn.execute(
        "SELECT state FROM cycle_split_plans WHERE plan_id=?",
        (plan_id,)).fetchone()
    if existing is None:
        conn.execute(
            "INSERT INTO cycle_split_plans "
            "(plan_id, workflow_id, loop_item_id, producer_slice_id, plan_hash, "
            " state, plan_json, created_by, created_at, published_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,NULL)",
            (plan_id, workflow_id, loop_item_id,
             str(producer_slice_id or ""), plan_hash, "planned", plan_json,
             created_by, stamp))
    else:
        state = str(existing["state"] or "")
        if state == "rejected":
            _transition_plan_state(
                conn, plan_id, "planned", from_states=("rejected",))
        conn.execute(
            "UPDATE cycle_split_plans SET loop_item_id=?, producer_slice_id=?, "
            "plan_hash=?, plan_json=? WHERE plan_id=?",
            (loop_item_id, str(producer_slice_id or ""), plan_hash, plan_json,
             plan_id))
    others = conn.execute(
        "SELECT plan_id, state FROM cycle_split_plans "
        "WHERE workflow_id=? AND loop_item_id=? AND plan_id<>? "
        "AND state IN ('planned','validated','published')",
        (workflow_id, loop_item_id, plan_id)).fetchall()
    for row in others:
        _transition_plan_state(
            conn, str(row["plan_id"]), "rejected",
            from_states=(str(row["state"]),),
            rejection_reason=f"superseded by {plan_id}")
    cycle_rows = {
        str(row["cycle_key"]): dict(row) for row in conn.execute(
            "SELECT * FROM cycles WHERE workflow_id=? AND loop_item_id=?",
            (workflow_id, loop_item_id)).fetchall()
    }
    for cycle in payload.get("cycles") or []:
        key = str(cycle.get("cycle_key") or cycle.get("key") or "")
        row = cycle_rows.get(key)
        if row is None:
            continue
        cycle_id = str(row["cycle_id"])
        conn.execute(
            "UPDATE cycles SET title=?, delivers_json=?, acceptance_json=?, "
            "entry_json=?, blocked_by_json=?, role_overrides_json=?, "
            "state='published', split_plan_id=?, entry_logical_step_id=? "
            "WHERE cycle_id=?",
            (str(cycle.get("title") or key),
             json.dumps(cycle.get("delivers") or [], ensure_ascii=False),
             json.dumps(cycle.get("acceptance") or [], ensure_ascii=False),
             json.dumps(cycle.get("entry") or [], ensure_ascii=False),
             json.dumps(cycle.get("blocked_by") or [], ensure_ascii=False),
             json.dumps(cycle.get("role_overrides") or {}, ensure_ascii=False),
             plan_id,
             str(cycle.get("entry_logical_step_id") or "") or None,
             cycle_id))
        _persist_cycle_materials(
            conn, plan_id=plan_id, cycle_id=cycle_id,
            materials=cycle.get("materials") or [], stamp=stamp)
    if contract_updates:
        from . import workflow_state
        for slice_id, _key, _lid, raw_json in contract_updates:
            projection = json.loads(raw_json)
            contract_hash = evidence_contract.contract_hash(projection)
            workflow_state.update_step_fields(
                conn, workflow_id, slice_id,
                {"slice_evidence_contract_json": raw_json,
                 "slice_evidence_contract_hash": contract_hash},
                now=stamp, touch_updated_at=False)
    # #502: cycle-specific scope/deliverables from the Split Plan also refine
    # the existing runtime-generated Slice fields (inherited values unchanged).
    from . import workflow_state
    for cycle in payload.get("cycles") or []:
        if not isinstance(cycle, dict):
            continue
        key = str(cycle.get("cycle_key") or cycle.get("key") or "")
        for item in cycle.get("logical_steps") or []:
            if not isinstance(item, dict):
                continue
            if not isinstance(item.get("slice_evidence_contract"), dict):
                continue
            lid = str(item.get("logical_step_id") or item.get("id") or "")
            if not lid:
                continue
            rows = conn.execute(
                "SELECT slice_id FROM workflow_slices WHERE workflow_id=? "
                "AND loop_item_id=? AND cycle_key=? AND logical_step_id=? "
                "AND slice_kind='loop_slice'",
                (workflow_id, loop_item_id, key, lid)).fetchall()
            fields: dict[str, object] = {}
            if item.get("scope_paths") is not None:
                fields["scope_paths_json"] = json.dumps(
                    list(item.get("scope_paths") or []), ensure_ascii=False)
            if item.get("deliverables") is not None:
                fields["deliverables_json"] = json.dumps(
                    list(item.get("deliverables") or []), ensure_ascii=False)
            if item.get("evidence_required") is not None:
                fields["evidence_required"] = (
                    1 if item.get("evidence_required") else 0)
            if not fields:
                continue
            for row in rows:
                workflow_state.update_step_fields(
                    conn, workflow_id, str(row["slice_id"]), fields,
                    now=stamp, touch_updated_at=False)
    ensure_loop_item(
        conn, workflow_id, loop_item_id, raw_loop_id,
        now=stamp, loop_kind=loop_kind)
    _transition_plan_state(
        conn, plan_id, "published",
        from_states=("planned", "validated"), published_at=stamp)
    return _published(conn, plan_id)


def persist_runtime_split_plan(
        conn: sqlite3.Connection, workflow_id: str, loop_id: str,
        producer_slice_id: str, cycles: list[dict], *,
        rationale: str | None = None, created_by: str = "role",
        now: str | None = None) -> dict | None:
    """Persist the canonical published plan for a runtime-produced loop.

    Used by ``anvil step plan`` runtime cycle production (and its repair pass):
    the consumer loop's runtime expansion already owns the legacy step-backed
    Slice ids, so this attaches one coherent published Split Plan, its entry
    materials and loop item to those existing Cycles without changing Slice
    identity. No commit; callers own the transaction.
    """
    loop_item_id, raw_loop_id = _runtime_loop_identity(
        conn, workflow_id, loop_id)
    payload = _runtime_cycle_plan_payload(
        conn, workflow_id, loop_item_id, cycles, rationale=rationale,
        raw_loop_id=raw_loop_id)
    if not payload.get("cycles"):
        return None
    return _persist_runtime_plan(
        conn, workflow_id=workflow_id, loop_item_id=loop_item_id,
        raw_loop_id=raw_loop_id, producer_slice_id=producer_slice_id,
        payload=payload, created_by=created_by, stamp=now or now_iso())


def _runtime_loop_plan_cycles(conn: sqlite3.Connection,
                              plan_id: str) -> dict[str, dict]:
    row = conn.execute(
        "SELECT plan_json FROM cycle_split_plans WHERE plan_id=?",
        (plan_id,)).fetchone()
    if row is None:
        return {}
    data = _load_dict(row["plan_json"] or "{}")
    out: dict[str, dict] = {}
    for cycle in data.get("cycles") or []:
        if not isinstance(cycle, dict):
            continue
        key = str(cycle.get("cycle_key") or cycle.get("key") or "")
        if key:
            out[key] = cycle
    return out


def _runtime_loop_needs_material_repair(
        conn: sqlite3.Connection, cycle_rows: list[dict],
        plan_cycles: dict[str, dict]) -> bool:
    """Detect pre-fix published plans whose materials/entry block were lost."""
    for row in cycle_rows:
        cycle_id = str(row["cycle_id"])
        key = str(row["cycle_key"] or "")
        count = conn.execute(
            "SELECT COUNT(*) FROM cycle_materials WHERE cycle_id=?",
            (cycle_id,)).fetchone()[0]
        raw_materials = (plan_cycles.get(key) or {}).get("materials")
        has_plan_materials = isinstance(raw_materials, list) and bool(
            raw_materials)
        has_entry = bool(_load_list(row.get("entry_json")))
        if count == 0 and (has_plan_materials or has_entry):
            return True
        if raw_materials is not None and not has_plan_materials and count > 0:
            return True
    return False


def repair_runtime_split_plans(
        conn: sqlite3.Connection, workflow_id: str | None = None) -> int:
    """Heal runtime-produced loops whose Cycles lack a canonical Split Plan.

    Service-layer canonical repair (db/ only keeps schema/bootstrap):
    rebuilds missing/pre-fix published plans through the same normalized
    payload and state transitions as ``persist_runtime_split_plan``. Idempotent;
    callers own the transaction.
    """
    repaired = 0
    wids = ([str(workflow_id)] if workflow_id else [
        str(row[0]) for row in conn.execute(
            "SELECT DISTINCT workflow_id FROM cycles ORDER BY workflow_id")
    ])
    for wid in wids:
        loops = _definition_loops(conn, wid)
        loop_defs = {
            _hid("loop_", wid, item["step_id"]): item for item in loops
        }
        header_ids: dict[str, str] = {}
        try:
            for row in conn.execute(
                    "SELECT step_id FROM workflow_steps WHERE workflow_id=? "
                    "AND slice_kind='loop_header'", (wid,)):
                sid = str(row["step_id"] or "")
                if sid:
                    header_ids.setdefault(_hid("loop_", wid, sid), sid)
        except sqlite3.Error:
            pass
        groups = [str(row[0]) for row in conn.execute(
            "SELECT DISTINCT loop_item_id FROM cycles WHERE workflow_id=? "
            "ORDER BY loop_item_id", (wid,))]
        for loop_item_id in groups:
            cycle_rows = [dict(row) for row in conn.execute(
                "SELECT * FROM cycles WHERE workflow_id=? AND loop_item_id=?",
                (wid, loop_item_id)).fetchall()]
            plan_ids = {str(row["split_plan_id"] or "") for row in cycle_rows}
            published = {str(row["plan_id"]) for row in conn.execute(
                "SELECT plan_id FROM cycle_split_plans WHERE workflow_id=? "
                "AND loop_item_id=? AND state='published'",
                (wid, loop_item_id)).fetchall()}
            has_loop_item = conn.execute(
                "SELECT 1 FROM loop_items WHERE workflow_id=? AND loop_item_id=?",
                (wid, loop_item_id)).fetchone() is not None
            if len(plan_ids) == 1 and plan_ids <= published and has_loop_item:
                plan_id = next(iter(plan_ids))
                plan_cycles = _runtime_loop_plan_cycles(conn, plan_id)
                if not _runtime_loop_needs_material_repair(
                        conn, cycle_rows, plan_cycles):
                    continue
            loop_def = loop_defs.get(loop_item_id)
            raw_loop_id = (
                loop_def["step_id"] if loop_def is not None
                else header_ids.get(loop_item_id))
            if not raw_loop_id:
                continue
            loop_spec = loop_def["loop"] if loop_def is not None else {}
            raw_cycles = (loop_spec.get("cycles")
                          if isinstance(loop_spec, dict) else None)
            producer = (str(raw_cycles.get("from_step") or "").strip()
                        if isinstance(raw_cycles, dict) else "")
            loop_kind = str(
                (loop_spec.get("kind") if isinstance(loop_spec, dict) else "")
                or "delivery")
            if not producer:
                ensure_loop_item(
                    conn, wid, loop_item_id, raw_loop_id,
                    now=now_iso(), loop_kind=loop_kind)
                continue
            step_row = conn.execute(
                "SELECT plan_json FROM workflow_steps WHERE workflow_id=? "
                "AND step_id=?", (wid, producer)).fetchone()
            if step_row is None:
                try:
                    step_row = conn.execute(
                        "SELECT plan_json FROM workflow_slices "
                        "WHERE workflow_id=? AND slice_id=?",
                        (wid, producer)).fetchone()
                except sqlite3.Error:
                    step_row = None
            if step_row is None:
                continue
            stored = _load_dict(step_row["plan_json"] or "{}")
            cycles = stored.get("cycles")
            if not isinstance(cycles, list) or not cycles:
                continue
            payload = _runtime_cycle_plan_payload(
                conn, wid, loop_item_id, cycles,
                rationale=(stored.get("rationale")
                           if isinstance(stored, dict) else None),
                raw_loop_id=raw_loop_id)
            if not payload.get("cycles"):
                continue
            _persist_runtime_plan(
                conn, workflow_id=wid, loop_item_id=loop_item_id,
                raw_loop_id=raw_loop_id, producer_slice_id=producer,
                payload=payload, created_by="repair", stamp=now_iso(),
                loop_kind=loop_kind)
            repaired += 1
    return repaired


def ensure_runtime_split_plans(conn: sqlite3.Connection) -> int:
    """Startup repair entry (service layer, marker-guarded, idempotent).

    Replaces the former db-layer repair migration: ``connect()`` only creates
    schema; the compose/startup layer calls this canonical service entry so
    canonical tables are never rewritten from ``db/``.
    """
    from ..db import _setting, set_setting
    from ..db.v18x_split_plan import ensure_split_plan_expand

    ensure_split_plan_expand(conn)
    if _setting(conn, RUNTIME_SPLIT_PLAN_REPAIR_MARKER) is not None:
        return 0
    repaired = repair_runtime_split_plans(conn)
    set_setting(conn, RUNTIME_SPLIT_PLAN_REPAIR_MARKER, "1")
    return repaired
