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
    keys: list[str] = []
    total = 0
    for index, cycle in enumerate(cycles):
        where = f"cycles[{index}]"
        if not isinstance(cycle, dict):
            errors.append(f"{where} must be an object")
            continue
        key = str(cycle.get("cycle_key") or cycle.get("key") or "").strip()
        if not key:
            errors.append(f"{where} is missing cycle_key")
        elif key in keys:
            errors.append(f"{where} duplicate cycle_key {key}")
        keys.append(key)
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
        order = cycle.get("slice_order") or cycle.get("logical_steps")
        if not isinstance(order, list) or not order:
            errors.append(f"{where}.slice_order must be non-empty")
        else:
            total += len(order)
        overrides = cycle.get("role_overrides")
        if overrides is not None and not isinstance(overrides, dict):
            errors.append(f"{where}.role_overrides must be an object")
        blocked = cycle.get("blocked_by") or []
        if not isinstance(blocked, list):
            errors.append(f"{where}.blocked_by must be a list")
    if total > MAX_SLICES:
        errors.append(f"plan expands to {total} slices; max is {MAX_SLICES}")
    known = set(keys)
    for index, cycle in enumerate(cycles):
        for dep in (cycle.get("blocked_by") or []) if isinstance(cycle, dict) else []:
            if str(dep) not in known:
                errors.append(f"cycles[{index}] blocked_by {dep} is not in this plan")
    return errors


def submit_split_plan(conn: sqlite3.Connection, workflow_id: str,
                      loop_item_id: str, producer_slice_id: str,
                      plan: dict, *, created_by: str = "role") -> dict:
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
        for cycle in plan.get("cycles") or []:
            key = str(cycle.get("cycle_key") or cycle.get("key") or "")
            cycle_id = _hid("cyc_", row["workflow_id"], row["loop_item_id"], key)
            order = cycle.get("slice_order") or cycle.get("logical_steps") or []
            conn.execute(
                "INSERT INTO cycles "
                "(cycle_id, workflow_id, loop_item_id, cycle_key, title, "
                "delivers_json, acceptance_json, entry_json, blocked_by_json, "
                "role_overrides_json, state, split_plan_id, "
                "entry_logical_step_id, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (cycle_id, row["workflow_id"], row["loop_item_id"], key,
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
        from .loop_slices import instantiate_cycle_slices
        instantiate_cycle_slices(conn, plan_id)
        conn.commit()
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
