"""v1.8x expand: Cycle Split Plan / Cycle / materials (#216)."""
from __future__ import annotations

import copy
import hashlib
import json
import sqlite3

from .constants import _add_column, _has_column, _set_setting, _setting
from .v18x_edges import ensure_edge_expand
from ..util import now_iso as _now_stamp

RUNTIME_SPLIT_PLAN_REPAIR_MARKER = "schema.v18x_runtime_split_plans_v1"


_SPLIT_PLAN_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS cycle_split_plans (
        plan_id TEXT PRIMARY KEY,
        workflow_id TEXT NOT NULL,
        loop_item_id TEXT NOT NULL,
        producer_slice_id TEXT NOT NULL,
        plan_hash TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'planned',
        plan_json TEXT NOT NULL,
        created_by TEXT,
        created_at TEXT NOT NULL,
        validated_at TEXT,
        published_at TEXT,
        rejection_reason TEXT,
        UNIQUE(workflow_id, loop_item_id, plan_hash)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS cycles (
        cycle_id TEXT PRIMARY KEY,
        workflow_id TEXT NOT NULL,
        loop_item_id TEXT NOT NULL,
        cycle_key TEXT NOT NULL,
        title TEXT NOT NULL,
        delivers_json TEXT NOT NULL DEFAULT '[]',
        acceptance_json TEXT NOT NULL DEFAULT '[]',
        entry_json TEXT NOT NULL DEFAULT '[]',
        blocked_by_json TEXT NOT NULL DEFAULT '[]',
        role_overrides_json TEXT NOT NULL DEFAULT '{}',
        state TEXT NOT NULL DEFAULT 'published',
        split_plan_id TEXT NOT NULL,
        entry_logical_step_id TEXT,
        created_at TEXT NOT NULL,
        UNIQUE(loop_item_id, cycle_key)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS cycle_materials (
        material_id TEXT PRIMARY KEY,
        plan_id TEXT NOT NULL,
        cycle_id TEXT,
        kind TEXT NOT NULL,
        ref TEXT NOT NULL,
        digest TEXT,
        archived_path TEXT,
        must_read INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        UNIQUE(cycle_id, ref, digest)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS loop_items (
        loop_item_id TEXT PRIMARY KEY,
        workflow_id TEXT NOT NULL,
        parent_loop_item_id TEXT,
        containing_cycle_id TEXT,
        parent_slice_id TEXT,
        depth INTEGER NOT NULL,
        loop_key TEXT NOT NULL,
        loop_kind TEXT NOT NULL,
        path TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        created_at TEXT NOT NULL,
        UNIQUE(workflow_id, path),
        UNIQUE(workflow_id, parent_loop_item_id, loop_key)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_split_plans_workflow "
    "ON cycle_split_plans(workflow_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_cycles_loop "
    "ON cycles(workflow_id, loop_item_id, cycle_key)",
    "CREATE INDEX IF NOT EXISTS idx_loop_items_workflow "
    "ON loop_items(workflow_id, path)",
)


def ensure_split_plan_expand(conn: sqlite3.Connection) -> None:
    for statement in _SPLIT_PLAN_SCHEMA:
        conn.execute(statement)
    if not _has_column(conn, "cycles", "role_overrides_json"):
        _add_column(conn, "cycles",
                    "role_overrides_json TEXT NOT NULL DEFAULT '{}'")
    ensure_edge_expand(conn)


def _hid(prefix: str, *parts: object) -> str:
    raw = "|".join(str(part or "") for part in parts)
    return prefix + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _plan_hash(plan: dict) -> str:
    raw = json.dumps(plan, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _json_list(value: object) -> list:
    if isinstance(value, list):
        return list(value)
    try:
        parsed = json.loads(value or "[]")
    except (TypeError, ValueError):
        return []
    return list(parsed) if isinstance(parsed, list) else []


def _definition_loops(definition: dict) -> list[dict]:
    steps = definition.get("steps") or definition.get("children") or []
    loops: list[dict] = []
    for step in steps if isinstance(steps, list) else []:
        if not isinstance(step, dict) or not isinstance(step.get("loop"), dict):
            continue
        step_id = str(step.get("id") or step.get("step_id") or "").strip()
        if step_id:
            loops.append({"step_id": step_id, "loop": step["loop"]})
    return loops


def _loop_body_specs(loop: dict) -> tuple[list[str], dict[str, dict]]:
    order: list[str] = []
    by_id: dict[str, dict] = {}
    for raw in loop.get("body") or []:
        if not isinstance(raw, dict):
            continue
        lid = str(raw.get("logical_step_id") or raw.get("id") or "").strip()
        if lid and lid not in by_id:
            order.append(lid)
            by_id[lid] = raw
    return order, by_id


def _runtime_plan_payload(workflow_id: str, loop_item_id: str,
                          definition: dict, cycles: list[dict], *,
                          rationale: str | None = None) -> dict:
    """Build a coherent Split Plan payload from legacy runtime cycles."""
    body_order: list[str] = []
    body_by_id: dict[str, dict] = {}
    for loop in _definition_loops(definition):
        if _hid("loop_", workflow_id, loop["step_id"]) == loop_item_id:
            body_order, body_by_id = _loop_body_specs(loop["loop"])
            break
    prepared: list[dict] = []
    for raw in cycles:
        if not isinstance(raw, dict):
            continue
        key = str(raw.get("key") or raw.get("cycle_key") or "").strip()
        if not key:
            continue
        materials = raw.get("materials")
        item = {
            "cycle_key": key,
            "title": str(raw.get("title") or key),
            "delivers": list(raw.get("delivers") or []),
            "acceptance": list(raw.get("acceptance") or []),
            "entry": list(raw.get("entry") or []),
            "blocked_by": list(raw.get("blocked_by") or []),
            "materials": (copy.deepcopy(materials)
                          if isinstance(materials, list) else []),
        }
        for field in ("slice_order", "logical_steps",
                      "entry_logical_step_id", "role_overrides"):
            if raw.get(field) is not None:
                item[field] = copy.deepcopy(raw[field])
        order = item.get("slice_order")
        if not isinstance(order, list) or not order:
            logical = item.get("logical_steps")
            if isinstance(logical, list):
                order = [
                    str(entry.get("logical_step_id") or entry.get("id") or "")
                    if isinstance(entry, dict) else str(entry)
                    for entry in logical
                ]
                order = [lid for lid in order if lid]
            if not order:
                order = list(body_order)
        item["slice_order"] = order
        if order and not item.get("entry_logical_step_id"):
            item["entry_logical_step_id"] = order[0]
        logical_steps = item.get("logical_steps")
        if not isinstance(logical_steps, list) or not logical_steps:
            entries: list[dict] = []
            for lid in order:
                if lid not in body_by_id:
                    continue
                body = body_by_id[lid]
                entry = {
                    "logical_step_id": lid,
                    "title": str(body.get("title") or lid),
                    "depends_on": list(body.get("depends_on") or []),
                }
                for field in (
                        "kind", "instructions", "contract", "entry",
                        "acceptance", "deliverables", "scope_paths", "gate",
                        "subagent_hint", "decision_authority", "risk_level",
                        "reversible", "escalate", "decision_question",
                        "decision_options", "evidence_required", "artifact",
                        "on_reject", "max_rework"):
                    if body.get(field) is not None:
                        entry[field] = copy.deepcopy(body[field])
                role = str(body.get("role") or body.get("role_slug") or "")
                if role:
                    entry["role_slug"] = role
                verifier = str(
                    body.get("verifier_role") or body.get("reviewer") or "")
                if verifier:
                    entry["verifier_role"] = verifier
                entries.append(entry)
            item["logical_steps"] = entries
        prepared.append(item)
    payload: dict = {"schema_version": 2, "cycles": prepared}
    if rationale:
        payload["rationale"] = rationale
    return payload


def _ensure_loop_item_row(conn: sqlite3.Connection, workflow_id: str,
                          loop_item_id: str, raw_loop_id: str, *,
                          loop_kind: str, now: str) -> None:
    try:
        row = conn.execute(
            "SELECT status, created_at FROM workflow_steps "
            "WHERE workflow_id=? AND step_id=? AND slice_kind='loop_header'",
            (workflow_id, raw_loop_id)).fetchone()
    except sqlite3.Error:
        row = None
    status = str(row["status"] or "pending") if row is not None else "pending"
    created_at = str((row["created_at"] if row is not None else "") or now)
    conn.execute(
        "INSERT OR IGNORE INTO loop_items "
        "(loop_item_id, workflow_id, parent_loop_item_id, containing_cycle_id, "
        " parent_slice_id, depth, loop_key, loop_kind, path, status, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (loop_item_id, workflow_id, None, None, None, 1,
         raw_loop_id.rsplit(".", 1)[-1], loop_kind or "delivery",
         f"loop/{raw_loop_id}", status, created_at or now))


def repair_runtime_split_plans(
        conn: sqlite3.Connection, workflow_id: str | None = None) -> int:
    """Heal runtime-produced loops whose Cycles lack a canonical Split Plan.

    DB-layer repair used by the startup migration and the service repair entry.
    Existing legacy static/artifact loops keep their historical read-compatible
    rows; only their canonical loop item is ensured. Idempotent; no commit.
    """
    repaired = 0
    wids = ([str(workflow_id)] if workflow_id else [
        str(row[0]) for row in conn.execute(
            "SELECT DISTINCT workflow_id FROM cycles ORDER BY workflow_id")
    ])
    for wid in wids:
        wf_row = conn.execute(
            "SELECT definition_json FROM workflows WHERE id=?", (wid,)
        ).fetchone()
        try:
            definition = json.loads(
                (wf_row["definition_json"] if wf_row is not None else "") or "{}")
        except (TypeError, ValueError):
            definition = {}
        if not isinstance(definition, dict):
            definition = {}
        loop_defs = {
            _hid("loop_", wid, item["step_id"]): item
            for item in _definition_loops(definition)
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
                _ensure_loop_item_row(
                    conn, wid, loop_item_id, raw_loop_id,
                    loop_kind=loop_kind, now=_now_stamp())
                continue
            step_row = conn.execute(
                "SELECT plan_json FROM workflow_steps WHERE workflow_id=? "
                "AND step_id=?", (wid, producer)).fetchone()
            if step_row is None:
                continue
            try:
                stored = json.loads(step_row["plan_json"] or "{}")
            except (TypeError, ValueError):
                continue
            cycles = stored.get("cycles") if isinstance(stored, dict) else None
            if not isinstance(cycles, list) or not cycles:
                continue
            payload = _runtime_plan_payload(
                wid, loop_item_id, definition, cycles,
                rationale=(stored.get("rationale")
                           if isinstance(stored, dict) else None))
            if not payload["cycles"]:
                continue
            plan_hash = _plan_hash(payload)
            plan_id = _hid("plan_", wid, loop_item_id, plan_hash)
            stamp = _now_stamp()
            plan_json = json.dumps(payload, ensure_ascii=False)
            existing = conn.execute(
                "SELECT 1 FROM cycle_split_plans WHERE plan_id=?",
                (plan_id,)).fetchone()
            if existing is None:
                conn.execute(
                    "INSERT INTO cycle_split_plans "
                    "(plan_id, workflow_id, loop_item_id, producer_slice_id, "
                    " plan_hash, state, plan_json, created_by, created_at, "
                    " published_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (plan_id, wid, loop_item_id, producer, plan_hash,
                     "published", plan_json, "repair", stamp, stamp))
            else:
                conn.execute(
                    "UPDATE cycle_split_plans SET producer_slice_id=?, "
                    "plan_hash=?, state='published', plan_json=?, "
                    "published_at=COALESCE(published_at, ?) WHERE plan_id=?",
                    (producer, plan_hash, plan_json, stamp, plan_id))
            conn.execute(
                "UPDATE cycle_split_plans SET state='rejected', "
                "rejection_reason=? WHERE workflow_id=? AND loop_item_id=? "
                "AND plan_id<>? AND state IN "
                "('planned','validated','published')",
                (f"superseded by {plan_id}", wid, loop_item_id, plan_id))
            by_key = {str(row["cycle_key"]): row for row in cycle_rows}
            for cycle in payload["cycles"]:
                key = str(cycle.get("cycle_key") or "")
                row = by_key.get(key)
                if row is None:
                    continue
                cycle_id = str(row["cycle_id"])
                conn.execute(
                    "UPDATE cycles SET title=?, delivers_json=?, "
                    "acceptance_json=?, entry_json=?, blocked_by_json=?, "
                    "role_overrides_json=?, state='published', "
                    "split_plan_id=?, entry_logical_step_id=? "
                    "WHERE cycle_id=?",
                    (str(cycle.get("title") or key),
                     json.dumps(cycle.get("delivers") or [],
                                ensure_ascii=False),
                     json.dumps(cycle.get("acceptance") or [],
                                ensure_ascii=False),
                     json.dumps(cycle.get("entry") or [],
                                ensure_ascii=False),
                     json.dumps(cycle.get("blocked_by") or [],
                                ensure_ascii=False),
                     json.dumps(cycle.get("role_overrides") or {},
                                ensure_ascii=False),
                     plan_id,
                     str(cycle.get("entry_logical_step_id") or "") or None,
                     cycle_id))
                conn.execute(
                    "DELETE FROM cycle_materials WHERE cycle_id=? AND "
                    "plan_id<>?", (cycle_id, plan_id))
                seen: set[str] = set()
                for material in cycle.get("materials") or []:
                    if not isinstance(material, dict):
                        continue
                    kind = str(material.get("kind") or "file")
                    ref = str(material.get("ref") or "").strip()
                    if not ref:
                        continue
                    digest = material.get("digest")
                    material_id = _hid(
                        "mat_", cycle_id, kind, ref, digest or "")
                    if material_id in seen:
                        continue
                    seen.add(material_id)
                    conn.execute(
                        "INSERT OR IGNORE INTO cycle_materials "
                        "(material_id, plan_id, cycle_id, kind, ref, digest, "
                        " archived_path, must_read, created_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?)",
                        (material_id, plan_id, cycle_id, kind, ref, digest,
                         material.get("archived_path"),
                         1 if material.get("must_read") else 0, stamp))
            _ensure_loop_item_row(
                conn, wid, loop_item_id, raw_loop_id,
                loop_kind=loop_kind, now=stamp)
            repaired += 1
    return repaired


def ensure_runtime_split_plans(conn: sqlite3.Connection) -> int:
    """Startup repair migration wrapper (one-time, marker-guarded)."""
    ensure_split_plan_expand(conn)
    if _setting(conn, RUNTIME_SPLIT_PLAN_REPAIR_MARKER) is not None:
        return 0
    repaired = repair_runtime_split_plans(conn)
    _set_setting(conn, RUNTIME_SPLIT_PLAN_REPAIR_MARKER, "1")
    return repaired
