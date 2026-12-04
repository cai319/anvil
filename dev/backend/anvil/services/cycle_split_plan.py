"""Cycle Split Plan submit/validate/publish (#216).

The plan is produced by a plain split_plan Slice before a loop. Publishing is a
single transaction: cycles and materials appear together, or nothing changes.
Slice instantiation is handled by #218/#219.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3

from ..util import ConflictError, now_iso

MAX_CYCLES = 50
MAX_SLICES = 200


def _hid(prefix: str, *parts: object) -> str:
    raw = "|".join(str(part or "") for part in parts)
    return prefix + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _plan_hash(plan: dict) -> str:
    raw = json.dumps(plan, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def canonical_loop_item_id(conn: sqlite3.Connection, workflow_id: str,
                           value: object) -> str:
    """Resolve a loop step id or canonical loop id to the read model id.

    The execution read model identifies a loop as
    ``_hid("loop_", workflow_id, loop_id)``. Producers and the UI may know the
    readable step id (``deliver``); publishing with that raw value would orphan
    the cycles/slices from the loop read model, so normalize at the boundary.
    Unknown ids are rejected when the workflow actually declares loops.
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
    if headers:
        raise ConflictError(
            f"unknown loop_item_id {raw!r} for workflow {workflow_id}; "
            "use a loop header step id or its canonical loop_item_id")
    # Legacy workflows without a loop header keep the producer-provided id.
    return raw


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


def validate_split_plan(conn: sqlite3.Connection, workflow_id: str,
                        loop_item_id: str, producer_slice_id: str,
                        plan: dict) -> list[str]:
    errors: list[str] = []
    if not loop_item_id:
        errors.append("loop_item_id is required")
    _producer(conn, workflow_id, producer_slice_id)
    cycles = plan.get("cycles") if isinstance(plan, dict) else None
    if not isinstance(cycles, list) or not cycles:
        return errors + ["plan.cycles must be a non-empty list"]
    if len(cycles) > MAX_CYCLES:
        errors.append(f"plan has {len(cycles)} cycles; max is {MAX_CYCLES}")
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
                if material.get("must_read") and not (
                        material.get("ref") or material.get("digest")
                        or material.get("archived_path")):
                    errors.append(f"{where}.materials must_read needs ref/digest/archive")
        raw_order = cycle.get("slice_order") or cycle.get("logical_steps")
        if not isinstance(raw_order, list) or not raw_order:
            errors.append(f"{where}.slice_order must be non-empty")
        else:
            logical_ids: list[str] = []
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
        blocked = cycle.get("blocked_by") or []
        if not isinstance(blocked, list):
            errors.append(f"{where}.blocked_by must be a list")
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


def submit_split_plan(conn: sqlite3.Connection, workflow_id: str,
                      loop_item_id: str, producer_slice_id: str,
                      plan: dict, *, created_by: str = "role") -> dict:
    loop_item_id = canonical_loop_item_id(conn, workflow_id, loop_item_id)
    errors = validate_split_plan(
        conn, workflow_id, loop_item_id, producer_slice_id, plan)
    if errors:
        raise ConflictError("; ".join(errors[:3]))
    plan_hash = _plan_hash(plan)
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
             "planned", json.dumps(plan, ensure_ascii=False), created_by, now),
        )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return dict(conn.execute(
        "SELECT * FROM cycle_split_plans WHERE plan_id=?", (plan_id,)).fetchone())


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
    try:
        loop_item_id = canonical_loop_item_id(
            conn, row["workflow_id"], row["loop_item_id"])
        if loop_item_id != row["loop_item_id"]:
            conn.execute(
                "UPDATE cycle_split_plans SET loop_item_id=? WHERE plan_id=?",
                (loop_item_id, plan_id))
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
            for material in cycle.get("materials") or []:
                ref = str(material.get("ref") or "")
                material_id = _hid(
                    "mat_", cycle_id, material.get("kind") or "file", ref,
                    material.get("digest") or "")
                conn.execute(
                    "INSERT OR IGNORE INTO cycle_materials "
                    "(material_id, plan_id, cycle_id, kind, ref, digest, "
                    "archived_path, must_read, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (material_id, plan_id, cycle_id,
                     str(material.get("kind") or "file"), ref,
                     material.get("digest"), material.get("archived_path"),
                     1 if material.get("must_read") else 0, now),
                )
        conn.execute(
            "UPDATE cycle_split_plans SET state='published', published_at=? "
            "WHERE plan_id=?", (now, plan_id))
        # Every other plan for this loop is stale: a revised plan replaced its
        # cycles, and older planned revisions would now conflict. Never leave
        # one permanently in ``planned`` or claiming to own deleted cycles.
        alias_marks = ",".join("?" for _ in loop_aliases)
        conn.execute(
            "UPDATE cycle_split_plans SET state='rejected', rejection_reason=? "
            f"WHERE workflow_id=? AND loop_item_id IN ({alias_marks}) "
            "AND plan_id<>? AND state IN ('planned','validated','published')",
            (f"superseded by {plan_id}", row["workflow_id"],
             *loop_aliases, plan_id))
        from .loop_slices import instantiate_cycle_slices
        instantiate_cycle_slices(conn, plan_id)
        conn.commit()
    except ConflictError as exc:
        conn.rollback()
        conn.execute(
            "UPDATE cycle_split_plans SET state='rejected', rejection_reason=? "
            "WHERE plan_id=? AND state IN ('planned','validated')",
            (str(exc), plan_id))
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
