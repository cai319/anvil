"""v1.8x expand: canonical Slice and definition Node tables (#208/#474).

``workflow_slices`` is the canonical execution fact table for Flat Step Slices
(no ``cycle_id``); ``workflow_nodes`` is the read-only definition tree. The
legacy ``workflow_steps`` table is kept as a same-transaction compatibility
projection/view and mirrored both ways by compatibility triggers.
"""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3

from .constants import _add_column, _has_column, _set_setting, _setting
from .v18x_edges import materialize_edges
from .v18x_split_plan import ensure_split_plan_expand

logger = logging.getLogger("anvil.db.v18x_expand")

# #474: ``workflow_slices`` is the canonical execution fact table for Flat
# Step Slices. The legacy ``workflow_steps`` table is a same-transaction
# compatibility projection, so the canonical table carries the same mutable
# lifecycle/readiness/definition columns as the step row. Column names are the
# canonical ones (no ``slice_key`` / ``body_step_id`` / ``loop_id`` aliases).
_PROJECTION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("kind", "TEXT NOT NULL DEFAULT 'task'"),
    ("reviewer", "TEXT"),
    ("failure_reason", "TEXT"),
    ("last_nudge_at", "TEXT"),
    ("nudge_count", "INTEGER NOT NULL DEFAULT 0"),
    ("recovery_count", "INTEGER NOT NULL DEFAULT 0"),
    ("next_retry_at", "TEXT"),
    ("on_reject_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("max_rework", "INTEGER NOT NULL DEFAULT 2"),
    ("rework_count", "INTEGER NOT NULL DEFAULT 0"),
    ("last_cause", "TEXT"),
    ("rework_round", "INTEGER NOT NULL DEFAULT 0"),
    ("ever_done", "INTEGER NOT NULL DEFAULT 0"),
    ("feedback", "TEXT"),
    ("source_step_id", "TEXT"),
    ("parent_slice_id", "TEXT"),
    ("plan_json", "TEXT"),
    ("cycle_spec_json", "TEXT"),
    ("slice_spec_json", "TEXT"),
    ("slice_lock_json", "TEXT"),
    ("slice_replan_json", "TEXT"),
    ("diff_stats_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("artifact_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("artifact_verify_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("decision_authority", "TEXT NOT NULL DEFAULT ''"),
    ("risk_level", "TEXT NOT NULL DEFAULT 'normal'"),
    ("reversible", "INTEGER NOT NULL DEFAULT 1"),
    ("escalate_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("decision_question", "TEXT"),
    ("decision_options_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("evidence_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("evidence_required", "INTEGER NOT NULL DEFAULT 0"),
    ("deliverables_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("packet_id", "TEXT"),
    ("submitted_at", "TEXT"),
    ("scope_paths_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("summary", "TEXT"),
    ("started_at", "TEXT"),
    ("ended_at", "TEXT"),
    ("failure_note", "TEXT"),
    ("stage", "TEXT"),
    ("candidate_version_id", "TEXT"),
    # #502: materialized Split Plan Slice Evidence Contract execution projection.
    ("slice_evidence_contract_json", "TEXT"),
    ("slice_evidence_contract_hash", "TEXT"),
)

# Shared scalar columns projected between ``workflow_steps`` and
# ``workflow_slices``. Coordinates are structure and handled separately.
_SHARED_COLUMNS: tuple[str, ...] = (
    "title", "role_slug", "instructions", "depends_on_json",
    "acceptance_json", "gate", "reviewer", "contract", "failure_reason",
    "last_nudge_at", "nudge_count", "recovery_count", "next_retry_at",
    "kind", "on_reject_json", "max_rework", "rework_count", "last_cause",
    "rework_round", "ever_done", "feedback",
    "source_step_id", "parent_slice_id", "slice_index", "plan_json",
    "cycle_spec_json", "slice_spec_json", "slice_lock_json",
    "slice_replan_json", "diff_stats_json", "artifact_json",
    "artifact_verify_json", "decision_authority", "risk_level",
    "reversible", "escalate_json", "decision_question",
    "decision_options_json", "evidence_json", "evidence_required",
    "deliverables_json", "subagent_hint", "packet_id", "submitted_at",
    "scope_paths_json", "lease_id", "fence_token", "status", "run_id",
    "summary", "started_at", "ended_at", "failure_note", "stage",
    "candidate_version_id", "updated_at",
)

_SYNC_TRIGGERS = (
    "trg_workflow_steps_sync_slice_v1",
    "trg_workflow_slices_sync_step_v1",
)


def _step_sync_trigger_sql() -> str:
    shared = " OR ".join(f"s.{col} IS NOT NEW.{col}" for col in _SHARED_COLUMNS)
    sets = ", ".join(f"{col}=NEW.{col}" for col in _SHARED_COLUMNS)
    return f"""
    CREATE TRIGGER IF NOT EXISTS trg_workflow_steps_sync_slice_v1
    AFTER UPDATE ON workflow_steps
    WHEN EXISTS (
        SELECT 1 FROM workflow_slices s
        WHERE s.workflow_id=NEW.workflow_id AND s.slice_id=NEW.step_id
        AND ({shared}
             OR (NEW.slice_kind='loop_body' AND (
                 s.logical_step_id IS NOT NEW.body_step_id
                 OR s.cycle_key IS NOT NEW.cycle_key
                 OR s.slice_index IS NOT NEW.slice_index
                 OR s.is_entry_slice IS NOT (CASE WHEN NEW.slice_index=0 THEN 1 ELSE 0 END)))
        )
    )
    BEGIN
        UPDATE workflow_slices SET {sets},
            logical_step_id = CASE WHEN NEW.slice_kind='loop_body'
                THEN NEW.body_step_id ELSE workflow_slices.logical_step_id END,
            cycle_key = CASE WHEN NEW.slice_kind='loop_body'
                THEN NEW.cycle_key ELSE workflow_slices.cycle_key END,
            is_entry_slice = CASE WHEN NEW.slice_kind='loop_body'
                THEN (CASE WHEN NEW.slice_index=0 THEN 1 ELSE 0 END)
                ELSE workflow_slices.is_entry_slice END,
            definition_depends_on_json = CASE
                WHEN workflow_slices.slice_kind='flat'
                THEN NEW.depends_on_json
                ELSE workflow_slices.definition_depends_on_json END,
            ever_done = CASE WHEN NEW.status IN ('approved','skipped')
                THEN 1 ELSE workflow_slices.ever_done END
        WHERE workflow_id=NEW.workflow_id AND slice_id=NEW.step_id;
    END
    """


def _slice_sync_trigger_sql() -> str:
    shared = " OR ".join(f"w.{col} IS NOT NEW.{col}" for col in _SHARED_COLUMNS)
    sets = ", ".join(f"{col}=NEW.{col}" for col in _SHARED_COLUMNS)
    return f"""
    CREATE TRIGGER IF NOT EXISTS trg_workflow_slices_sync_step_v1
    AFTER UPDATE ON workflow_slices
    WHEN EXISTS (
        SELECT 1 FROM workflow_steps w
        WHERE w.workflow_id=NEW.workflow_id AND w.step_id=NEW.slice_id
        AND ({shared}
             OR (NEW.slice_kind='loop_slice' AND (
                 w.body_step_id IS NOT NEW.logical_step_id
                 OR w.cycle_key IS NOT NEW.cycle_key)))
    )
    BEGIN
        UPDATE workflow_steps SET {sets},
            slice_kind = CASE WHEN NEW.slice_kind='loop_slice' THEN 'loop_body'
                WHEN (SELECT slice_kind FROM workflow_steps
                      WHERE workflow_id=NEW.workflow_id
                        AND step_id=NEW.slice_id)='loop_header' THEN 'loop_header'
                ELSE 'plain' END,
            body_step_id = CASE WHEN NEW.slice_kind='loop_slice'
                THEN NEW.logical_step_id ELSE body_step_id END,
            cycle_key = CASE WHEN NEW.slice_kind='loop_slice'
                THEN NEW.cycle_key ELSE cycle_key END,
            ever_done = CASE WHEN NEW.status IN ('approved','skipped')
                THEN 1 ELSE ever_done END
        WHERE workflow_id=NEW.workflow_id AND step_id=NEW.slice_id;
    END
    """


def _ensure_sync_triggers(conn: sqlite3.Connection) -> None:
    try:
        if _setting(conn, "schema.v18x_slice_triggers_v2") is None:
            for name in _SYNC_TRIGGERS:
                conn.execute(f"DROP TRIGGER IF EXISTS {name}")
            conn.execute(_step_sync_trigger_sql())
            conn.execute(_slice_sync_trigger_sql())
            _set_setting(conn, "schema.v18x_slice_triggers_v2", "1")
            if _setting(conn, "schema.v18x_slice_ssot_v1") is not None:
                _set_setting(conn, "schema.v18x_slice_triggers_v1", "1")
        else:
            names = {
                str(row[0]) for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='trigger' "
                    "AND name IN (?, ?)", tuple(_SYNC_TRIGGERS)).fetchall()
            }
            if not set(_SYNC_TRIGGERS) <= names:
                conn.execute(_step_sync_trigger_sql())
                conn.execute(_slice_sync_trigger_sql())
    except sqlite3.OperationalError:
        logger.warning("v18x slice projection triggers unavailable", exc_info=True)


def _sync_existing_projection(conn: sqlite3.Connection) -> None:
    """One-time upgrade sync of new canonical Slice columns from step rows."""
    marker = "schema.v18x_slice_ssot_v1"
    if _setting(conn, marker):
        return
    try:
        conn.execute(
            "UPDATE workflow_slices SET "
            + ", ".join(f"{col}=w.{col}" for col in _SHARED_COLUMNS)
            + " FROM workflow_steps w"
            " WHERE workflow_slices.workflow_id=w.workflow_id"
            " AND workflow_slices.slice_id=w.step_id")
    except sqlite3.OperationalError:
        # Older SQLite builds may lack UPDATE FROM; do a correlated fallback.
        for col in _SHARED_COLUMNS:
            try:
                conn.execute(
                    f"UPDATE workflow_slices SET {col}=("
                    f" SELECT w.{col} FROM workflow_steps w"
                    " WHERE w.workflow_id=workflow_slices.workflow_id"
                    " AND w.step_id=workflow_slices.slice_id)"
                    " WHERE EXISTS (SELECT 1 FROM workflow_steps w"
                    " WHERE w.workflow_id=workflow_slices.workflow_id"
                    " AND w.step_id=workflow_slices.slice_id)")
            except sqlite3.OperationalError:
                break
    try:
        _set_setting(conn, marker, "1")
    except sqlite3.OperationalError:
        pass


_EXECUTION_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS workflow_slices (
        id TEXT PRIMARY KEY,
        workflow_id TEXT NOT NULL,
        slice_id TEXT NOT NULL,
        step_id TEXT NOT NULL,
        logical_step_id TEXT,
        cycle_id TEXT,
        cycle_key TEXT,
        loop_item_id TEXT,
        slice_kind TEXT NOT NULL,
        slice_index INTEGER,
        is_entry_slice INTEGER NOT NULL DEFAULT 0,
        title TEXT NOT NULL,
        role_slug TEXT NOT NULL,
        meeple_key TEXT,
        role_binding_source TEXT NOT NULL DEFAULT 'workflow',
        instructions TEXT,
        entry_json TEXT NOT NULL DEFAULT '[]',
        acceptance_json TEXT NOT NULL DEFAULT '[]',
        depends_on_json TEXT NOT NULL DEFAULT '[]',
        definition_depends_on_json TEXT NOT NULL DEFAULT '[]',
        cycle_blocked_by_json TEXT NOT NULL DEFAULT '[]',
        verifier_role TEXT,
        contract TEXT,
        gate INTEGER NOT NULL DEFAULT 0,
        subagent_hint INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'pending',
        run_id TEXT,
        lease_id TEXT,
        fence_token INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        slice_evidence_contract_json TEXT,
        slice_evidence_contract_hash TEXT,
        UNIQUE(workflow_id, slice_id)
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS uq_workflow_slices_cycle_logical
        ON workflow_slices(cycle_id, logical_step_id)
        WHERE cycle_id IS NOT NULL AND logical_step_id IS NOT NULL
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS uq_workflow_slices_cycle_index
        ON workflow_slices(cycle_id, slice_index)
        WHERE cycle_id IS NOT NULL AND slice_index IS NOT NULL
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS uq_workflow_slices_entry
        ON workflow_slices(cycle_id)
        WHERE is_entry_slice=1
    """,
    """
    CREATE TABLE IF NOT EXISTS workflow_nodes (
        node_id TEXT PRIMARY KEY,
        workflow_id TEXT NOT NULL,
        node_kind TEXT NOT NULL,
        step_id TEXT NOT NULL,
        logical_step_id TEXT,
        loop_item_id TEXT,
        parent_node_id TEXT,
        path TEXT NOT NULL,
        title TEXT NOT NULL,
        meeple_key TEXT,
        entry_json TEXT NOT NULL DEFAULT '[]',
        acceptance_json TEXT NOT NULL DEFAULT '[]',
        depends_on_json TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL,
        UNIQUE(workflow_id, path)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS workflow_shadow_quarantine (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        workflow_id TEXT NOT NULL,
        source_table TEXT NOT NULL,
        source_pk TEXT NOT NULL,
        reason TEXT NOT NULL,
        raw_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_workflow_shadow_quarantine_workflow
        ON workflow_shadow_quarantine(workflow_id, id)
    """,
)


def ensure_execution_expand(conn: sqlite3.Connection) -> None:
    """Create/expand the additive v1.8x execution tables if needed."""
    for statement in _EXECUTION_SCHEMA:
        conn.execute(statement)
    if not _has_column(conn, "workflow_slices", "cycle_blocked_by_json"):
        _add_column(conn, "workflow_slices",
                    "cycle_blocked_by_json TEXT NOT NULL DEFAULT '[]'")
    if not _has_column(conn, "workflow_slices", "cycle_key"):
        _add_column(conn, "workflow_slices", "cycle_key TEXT")
    if _has_column(conn, "workflow_steps", "step_id"):
        for column, ddl in (
            ("last_cause", "TEXT"),
            ("rework_round", "INTEGER NOT NULL DEFAULT 0"),
            ("ever_done", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if not _has_column(conn, "workflow_steps", column):
                _add_column(conn, "workflow_steps", f"{column} {ddl}")
    for column, ddl in _PROJECTION_COLUMNS:
        if not _has_column(conn, "workflow_slices", column):
            _add_column(conn, "workflow_slices", f"{column} {ddl}")
    # #240: legacy-expanded workflows have no ``cycles`` row yet, so the
    # readable Cycle key lives on the Slice. Backfill it from the definition /
    # compatibility column once; loop Slices only (flat Slices have no Cycle).
    # Probe first: an unconditional UPDATE opens a write transaction even when
    # it matches zero rows, and this helper runs on every Slice transition.
    try:
        pending = conn.execute(
            "SELECT 1 FROM workflow_slices WHERE slice_kind='loop_slice' "
            "AND cycle_key IS NULL LIMIT 1").fetchone()
        if pending is not None:
            conn.execute(
                "UPDATE workflow_slices SET cycle_key = ("
                " SELECT CASE WHEN ws.cycle_key IS NOT NULL AND ws.cycle_key<>''"
                "             THEN ws.cycle_key ELSE ws.slice_key END"
                " FROM workflow_steps ws"
                " WHERE ws.workflow_id=workflow_slices.workflow_id"
                "   AND ws.step_id=workflow_slices.slice_id)"
                " WHERE slice_kind='loop_slice' AND cycle_key IS NULL")
    except sqlite3.OperationalError:
        pass
    _sync_existing_projection(conn)
    _ensure_sync_triggers(conn)


def _hid(prefix: str, *parts: object) -> str:
    raw = "|".join(str(part or "") for part in parts)
    return prefix + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _json(value: object, default: list | dict) -> str:
    if isinstance(value, str):
        try:
            return json.dumps(json.loads(value), ensure_ascii=False)
        except (TypeError, ValueError):
            pass
    return json.dumps(default, ensure_ascii=False)


def _entry_from_cycle_spec(value: object) -> str:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return "[]"
    if isinstance(value, dict) and isinstance(value.get("entry"), list):
        return json.dumps(value["entry"], ensure_ascii=False)
    return "[]"


def _slice_values_for_step(workflow_id: str, row: dict) -> dict:
    """Build the canonical Slice row for one step/Slice-definition row."""
    step_id = str(row.get("step_id") or "")
    old_slice_kind = str(row.get("slice_kind") or "plain")
    loop_id = str(row.get("loop_id") or "")
    logical_step_id = str(row.get("body_step_id") or "")
    cycle_key = str(row.get("cycle_key") or row.get("slice_key") or "")
    if old_slice_kind != "loop_body":
        loop_id = ""
        logical_step_id = ""
        # Flat Slices have no Cycle (``cycle_id`` stays null). A legacy
        # ``slice_key`` grouping (static slices) is preserved as a label so
        # the public Slice/Cycle read model keeps grouping them; a standalone
        # step's self-key is omitted to keep the canonical API's flat
        # Slice ``cycle_key`` null.
        label = str(row.get("cycle_key") or row.get("slice_key") or "")
        cycle_key = label if label and label != step_id else ""
    loop_item_id = _hid("loop_", workflow_id, loop_id) if loop_id else None
    cycle_id = (
        _hid("cyc_", workflow_id, loop_id, cycle_key)
        if loop_id and cycle_key else None
    )
    cycle_spec = _cycle_spec(row)
    blocked_cycle_ids: list[str] = []
    if loop_id and cycle_key:
        for blocker in cycle_spec.get("blocked_by") or []:
            blocker_key = str(blocker or "").strip()
            if not blocker_key:
                continue
            blocker_id = _hid("cyc_", workflow_id, loop_id, blocker_key)
            if blocker_id not in blocked_cycle_ids:
                blocked_cycle_ids.append(blocker_id)
    kind = str(row.get("kind") or "task")
    if old_slice_kind == "loop_body":
        slice_kind = "loop_slice"
    elif kind == "decision":
        slice_kind = "decision_gate"
    elif kind == "plan_slices":
        slice_kind = "split_plan"
    elif kind == "external":
        slice_kind = "external"
    else:
        slice_kind = "flat"
    slice_index = row.get("slice_index")
    is_entry = 1 if (
        slice_kind == "loop_slice" and slice_index is not None
        and int(slice_index) == 0
    ) else 0
    depends_json = _json(row.get("depends_on_json"), [])
    defaults: dict[str, object] = {
        "title": row.get("title") or step_id,
        "role_slug": row.get("role_slug") or "",
        "instructions": row.get("instructions"),
        "depends_on_json": depends_json,
        "acceptance_json": _json(row.get("acceptance_json"), []),
        "gate": int(row.get("gate") or 0),
        "reviewer": row.get("reviewer"),
        "contract": row.get("contract"),
        "failure_reason": row.get("failure_reason"),
        "last_nudge_at": row.get("last_nudge_at"),
        "nudge_count": int(row.get("nudge_count") or 0),
        "recovery_count": int(row.get("recovery_count") or 0),
        "next_retry_at": row.get("next_retry_at"),
        "kind": kind,
        "on_reject_json": _json(row.get("on_reject_json"), []),
        "max_rework": int(row.get("max_rework") if row.get("max_rework")
                          is not None else 2),
        "rework_count": int(row.get("rework_count") or 0),
        "last_cause": row.get("last_cause"),
        "rework_round": int(row.get("rework_round") or 0),
        "ever_done": int(row.get("ever_done") or (
            1 if str(row.get("status") or "") in ("approved", "skipped")
            else 0)),
        "feedback": row.get("feedback"),
        "source_step_id": row.get("source_step_id"),
        "parent_slice_id": row.get("parent_slice_id"),
        "plan_json": row.get("plan_json"),
        "cycle_spec_json": row.get("cycle_spec_json"),
        "slice_spec_json": row.get("slice_spec_json"),
        "slice_lock_json": row.get("slice_lock_json"),
        "slice_replan_json": row.get("slice_replan_json"),
        "diff_stats_json": _json(row.get("diff_stats_json"), {}),
        "artifact_json": _json(row.get("artifact_json"), {}),
        "artifact_verify_json": _json(row.get("artifact_verify_json"), {}),
        "decision_authority": row.get("decision_authority") or "",
        "risk_level": row.get("risk_level") or "normal",
        "reversible": int(row.get("reversible")
                          if row.get("reversible") is not None else 1),
        "escalate_json": _json(row.get("escalate_json"), []),
        "decision_question": row.get("decision_question"),
        "decision_options_json": _json(row.get("decision_options_json"), []),
        "evidence_json": _json(row.get("evidence_json"), []),
        "evidence_required": int(row.get("evidence_required") or 0),
        "deliverables_json": _json(row.get("deliverables_json"), []),
        "subagent_hint": int(row.get("subagent_hint") or 0),
        "packet_id": row.get("packet_id"),
        "submitted_at": row.get("submitted_at"),
        "scope_paths_json": _json(row.get("scope_paths_json"), []),
        "summary": row.get("summary"),
        "started_at": row.get("started_at"),
        "ended_at": row.get("ended_at"),
        "failure_note": row.get("failure_note"),
        "stage": row.get("stage"),
        "candidate_version_id": row.get("candidate_version_id"),
    }
    return {
        "id": _hid("wfs_", workflow_id, step_id),
        "workflow_id": workflow_id,
        "slice_id": step_id,
        "step_id": loop_id or step_id,
        "logical_step_id": logical_step_id or None,
        "cycle_id": cycle_id,
        "cycle_key": cycle_key or None,
        "loop_item_id": loop_item_id,
        "slice_kind": slice_kind,
        "slice_index": slice_index,
        "is_entry_slice": is_entry,
        "meeple_key": None,
        "role_binding_source": "workflow",
        "entry_json": _entry_from_cycle_spec(row.get("cycle_spec_json")),
        "definition_depends_on_json": depends_json,
        "cycle_blocked_by_json": json.dumps(
            blocked_cycle_ids, ensure_ascii=False),
        "verifier_role": row.get("reviewer"),
        "lease_id": row.get("lease_id"),
        "fence_token": int(row.get("fence_token") or 0),
        "status": row.get("status") or "pending",
        "run_id": row.get("run_id"),
        "created_at": row.get("created_at") or row.get("updated_at") or "",
        "updated_at": row.get("updated_at") or row.get("created_at") or "",
        **defaults,
    }


def _upsert_slice_row(conn: sqlite3.Connection, values: dict) -> None:
    columns = list(values)
    updates = ", ".join(
        f"{col}=excluded.{col}" for col in columns
        if col not in ("id", "workflow_id", "slice_id"))
    conn.execute(
        "INSERT INTO workflow_slices ("
        + ", ".join(columns) + ") VALUES ("
        + ",".join("?" for _ in columns) + ") "
        "ON CONFLICT(workflow_id, slice_id) DO UPDATE SET " + updates,
        tuple(values[col] for col in columns))


def _preserved_canonical_slice_ids(conn: sqlite3.Connection,
                                   workflow_id: str,
                                   existing_ids: set[str],
                                   desired_ids: set[str]) -> set[str]:
    """Canonical Slice rows with no step projection (Split Plan loop Slices)."""
    extra = existing_ids - desired_ids
    if not extra:
        return set()
    marks = ",".join("?" for _ in extra)
    rows = conn.execute(
        "SELECT slice_id, slice_kind, logical_step_id FROM workflow_slices "
        f"WHERE workflow_id=? AND slice_id IN ({marks})",
        (workflow_id, *sorted(extra))).fetchall()
    preserved: set[str] = set()
    for row in rows:
        sid = str(row["slice_id"] or "")
        if (str(row["slice_kind"] or "") == "loop_slice"
                and row["logical_step_id"] and sid.startswith("sl_")):
            preserved.add(sid)
    # Canonical Split Plan loop Slices also exist in loop_items.
    try:
        loop_rows = conn.execute(
            "SELECT slice_id FROM workflow_slices ws "
            f"WHERE ws.workflow_id=? AND ws.slice_id IN ({marks}) "
            "AND ws.slice_kind='loop_slice' AND ws.logical_step_id IS NOT NULL "
            "AND EXISTS (SELECT 1 FROM loop_items li "
            "            WHERE li.loop_item_id=ws.loop_item_id)",
            (workflow_id, *sorted(extra))).fetchall()
        preserved.update(str(row["slice_id"]) for row in loop_rows)
    except sqlite3.OperationalError:
        pass
    return preserved


def ensure_slice_from_step(conn: sqlite3.Connection, workflow_id: str,
                           step_id: str) -> bool:
    """Create the canonical Slice for a legacy step row when it is missing.

    Idempotent. Returns True when a canonical row exists afterwards.
    """
    ensure_execution_expand(conn)
    exists = conn.execute(
        "SELECT 1 FROM workflow_slices WHERE workflow_id=? AND slice_id=?",
        (workflow_id, step_id)).fetchone()
    if exists is not None:
        return True
    row = conn.execute(
        "SELECT * FROM workflow_steps WHERE workflow_id=? AND step_id=?",
        (workflow_id, step_id)).fetchone()
    if row is None:
        return False
    # Loop headers are aggregates, not Slices; they stay in the compatibility
    # view only and are never instantiated as canonical Slice rows.
    if str(row["slice_kind"] or "plain") == "loop_header":
        return False
    values = _slice_values_for_step(workflow_id, dict(row))
    _upsert_slice_row(conn, values)
    return True


def shadow_execution_expand(conn: sqlite3.Connection, workflow_id: str,
                            skip_step_ids: set[str] | None = None) -> None:
    """Project ``workflow_steps`` rows into the canonical execution tables.

    Non-destructive for canonical Slice rows that have no step projection
    (Cycles instantiated from a Split Plan): those are preserved. Step-backed
    Slices are upserted and stale step-backed Slices are removed.
    """
    ensure_execution_expand(conn)
    ensure_split_plan_expand(conn)
    rows = [
        dict(row) for row in conn.execute(
            "SELECT * FROM workflow_steps WHERE workflow_id=? ORDER BY rowid",
            (workflow_id,),
        )
    ]
    if skip_step_ids:
        rows = [row for row in rows if row.get("step_id") not in skip_step_ids]
    conn.execute("DELETE FROM workflow_nodes WHERE workflow_id=?", (workflow_id,))

    node_ids: dict[tuple[str, str], str] = {}
    seen_paths: set[str] = set()

    def node_id(kind: str, step_id: str, logical_step_id: str | None = None) -> str:
        key = (kind, step_id if not logical_step_id else f"{step_id}::{logical_step_id}")
        if key not in node_ids:
            node_ids[key] = _hid("node_", workflow_id, kind, key[1])
        return node_ids[key]

    # Definition projection first, so logical nodes can point at their loop node.
    for row in rows:
        step_id = str(row.get("step_id") or "")
        slice_kind = str(row.get("slice_kind") or "plain")
        loop_id = str(row.get("loop_id") or "")
        logical_step_id = str(row.get("body_step_id") or "")
        if slice_kind == "loop_header":
            path = f"loop/{loop_id or step_id}"
            if path in seen_paths:
                continue
            seen_paths.add(path)
            nid = node_id("loop_step", loop_id or step_id)
            conn.execute(
                "INSERT INTO workflow_nodes (node_id, workflow_id, node_kind, step_id, "
                "logical_step_id, loop_item_id, parent_node_id, path, title, meeple_key, "
                "entry_json, acceptance_json, depends_on_json, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (nid, workflow_id, "loop_step", loop_id or step_id, None,
                 _hid("loop_", workflow_id, loop_id or step_id), None,
                 path, row.get("title") or step_id, None,
                 "[]", _json(row.get("acceptance_json"), []),
                 _json(row.get("depends_on_json"), []),
                 row.get("created_at") or row.get("updated_at") or ""),
            )
        elif slice_kind == "loop_body" and loop_id and logical_step_id:
            path = f"loop/{loop_id}/logical/{logical_step_id}"
            if path in seen_paths:
                continue
            seen_paths.add(path)
            nid = node_id("logical_step", loop_id, logical_step_id)
            parent = node_id("loop_step", loop_id)
            conn.execute(
                "INSERT INTO workflow_nodes (node_id, workflow_id, node_kind, step_id, "
                "logical_step_id, loop_item_id, parent_node_id, path, title, meeple_key, "
                "entry_json, acceptance_json, depends_on_json, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (nid, workflow_id, "logical_step", loop_id, logical_step_id,
                 _hid("loop_", workflow_id, loop_id), parent,
                 path, row.get("title") or logical_step_id, None,
                 _entry_from_cycle_spec(row.get("cycle_spec_json")),
                 _json(row.get("acceptance_json"), []),
                 _json(row.get("depends_on_json"), []),
                 row.get("created_at") or row.get("updated_at") or ""),
            )
        else:
            path = f"step/{step_id}"
            if path in seen_paths:
                continue
            seen_paths.add(path)
            nid = node_id("flat_step", step_id)
            conn.execute(
                "INSERT INTO workflow_nodes (node_id, workflow_id, node_kind, step_id, "
                "logical_step_id, loop_item_id, parent_node_id, path, title, meeple_key, "
                "entry_json, acceptance_json, depends_on_json, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (nid, workflow_id, "flat_step", step_id, None, None, None,
                 path, row.get("title") or step_id, None,
                 "[]", _json(row.get("acceptance_json"), []),
                 _json(row.get("depends_on_json"), []),
                 row.get("created_at") or row.get("updated_at") or ""),
            )

    desired: dict[str, dict] = {}
    for row in rows:
        if str(row.get("slice_kind") or "plain") == "loop_header":
            continue
        values = _slice_values_for_step(workflow_id, row)
        desired[str(values["slice_id"])] = values
    existing = {
        str(row["slice_id"]) for row in conn.execute(
            "SELECT slice_id FROM workflow_slices WHERE workflow_id=?",
            (workflow_id,)).fetchall()
    }
    preserved = _preserved_canonical_slice_ids(
        conn, workflow_id, existing, set(desired))
    stale = existing - set(desired) - preserved
    if stale:
        marks = ",".join("?" for _ in stale)
        conn.execute(
            f"DELETE FROM workflow_slices WHERE workflow_id=? "
            f"AND slice_id IN ({marks})", (workflow_id, *sorted(stale)))
    for values in desired.values():
        _upsert_slice_row(conn, values)
    _persist_cycle_rows(conn, workflow_id, rows)
    try:
        materialize_edges(conn, workflow_id)
    except Exception:  # noqa: BLE001 - legacy schema/bootstrap best effort
        logger.warning("work item edge materialization skipped workflow=%s",
                       workflow_id, exc_info=True)

def _cycle_spec(row: dict) -> dict:
    try:
        value = json.loads(row.get("cycle_spec_json") or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _persist_cycle_rows(conn: sqlite3.Connection, workflow_id: str,
                        rows: list[dict]) -> None:
    """Persist canonical ``cycles`` metadata for loop Slices (#242).

    The offline converter writes these rows for v4 data; fresh v1.8x workflows
    get them here so the Slice/Cycle read model never has to fall back to the
    legacy ``workflow_steps`` table for delivers/acceptance/blocked_by.
    """
    groups: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        if str(row.get("slice_kind") or "") != "loop_body":
            continue
        loop_id = str(row.get("loop_id") or "")
        cycle_key = str(row.get("cycle_key") or row.get("slice_key") or "")
        if loop_id and cycle_key:
            groups.setdefault((loop_id, cycle_key), []).append(row)
    if not groups:
        return
    known = {key for key in groups}
    for (loop_id, cycle_key), members in groups.items():
        spec = _cycle_spec(members[0])
        cycle_id = _hid("cyc_", workflow_id, loop_id, cycle_key)
        blocked_by = [
            _hid("cyc_", workflow_id, loop_id, str(blocker))
            for blocker in (spec.get("blocked_by") or [])
            if (loop_id, str(blocker)) in known
        ]
        entry = next(
            (row for row in members
             if row.get("slice_index") is not None
             and int(row.get("slice_index")) == 0), None)
        created_at = next(
            (str(row.get("created_at") or row.get("updated_at") or "")
             for row in members if row.get("created_at") or row.get("updated_at")),
            "")
        loop_item_id = _hid("loop_", workflow_id, loop_id)
        split_plan_id = _hid("sp_", workflow_id, loop_id, cycle_key)
        values = (
            cycle_id,
            workflow_id,
            loop_item_id,
            cycle_key,
            str(spec.get("title") or cycle_key),
            json.dumps(spec.get("delivers") or [], ensure_ascii=False),
            json.dumps(spec.get("acceptance") or [], ensure_ascii=False),
            json.dumps(spec.get("entry") or [], ensure_ascii=False),
            json.dumps(blocked_by, ensure_ascii=False),
            "{}",
            "published",
            split_plan_id,
            (str(entry.get("body_step_id") or "") if entry else None),
            created_at,
        )
        # A real Split Plan already owns ``(loop_item_id, cycle_key)``. Never
        # delete or overwrite it: shadow cycles are best-effort labels for
        # legacy workflows, so ignore uniqueness conflicts and only refresh a
        # row that this shadow path created.
        conn.execute(
            "INSERT OR IGNORE INTO cycles (cycle_id, workflow_id, loop_item_id, "
            "cycle_key, title, delivers_json, acceptance_json, entry_json, "
            "blocked_by_json, role_overrides_json, state, split_plan_id, "
            "entry_logical_step_id, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", values)
        conn.execute(
            "UPDATE cycles SET title=?, delivers_json=?, acceptance_json=?, "
            "entry_json=?, blocked_by_json=?, entry_logical_step_id=? "
            "WHERE cycle_id=? AND split_plan_id=?",
            (values[4], values[5], values[6], values[7], values[8], values[12],
             cycle_id, split_plan_id),
        )


def _dep_list(value: object) -> list[str]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return []
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item).strip()]


def repair_loop_entry_dependencies(conn: sqlite3.Connection,
                                   workflow_id: str | None = None,
                                   *, include_running: bool = False) -> int:
    """Restore loop external dependencies on already-expanded entry Slices.

    Older expansion dropped a loop step's ``depends_on`` (e.g. S2 waits for
    S1) whenever the producer wrote ``blocked_by: []``. Pending entry rows are
    repaired idempotently; running/approved rows are left untouched unless
    explicitly requested.
    """
    ensure_execution_expand(conn)
    wids = [workflow_id] if workflow_id else [
        row[0] for row in conn.execute(
            "SELECT DISTINCT workflow_id FROM workflow_steps "
            "UNION SELECT DISTINCT workflow_id FROM workflow_slices")
    ]
    statuses = ("pending", "running", "submitted", "rejected", "failed") \
        if include_running else ("pending",)
    status_sql = ",".join("?" for _ in statuses)
    repaired = 0
    for wid in wids:
        headers = {
            str(row["step_id"]): _dep_list(row["depends_on_json"])
            for row in conn.execute(
                "SELECT step_id, depends_on_json FROM workflow_steps "
                "WHERE workflow_id=? AND slice_kind='loop_header'", (wid,))
        }
        for row in conn.execute(
                "SELECT step_id, loop_id, depends_on_json FROM workflow_steps "
                "WHERE workflow_id=? AND slice_kind='loop_body' "
                f"AND COALESCE(slice_index,0)=0 AND status IN ({status_sql})",
                (wid, *statuses)).fetchall():
            external = [str(dep) for dep in (
                headers.get(str(row["loop_id"] or "")) or []) if str(dep).strip()]
            if not external:
                continue
            deps = _dep_list(row["depends_on_json"])
            merged = list(dict.fromkeys([*deps, *external]))
            if merged == deps:
                continue
            before_slice = conn.execute(
                "SELECT depends_on_json FROM workflow_slices "
                "WHERE workflow_id=? AND slice_id=?",
                (wid, row["step_id"])).fetchone()
            conn.execute(
                "UPDATE workflow_steps SET depends_on_json=? "
                "WHERE workflow_id=? AND step_id=?",
                (json.dumps(merged, ensure_ascii=False), wid, row["step_id"]))
            repaired += 1
            # The step update triggers a canonical Slice mirror; count the
            # compatibility repair per table so the return value stays the
            # number of repaired rows across both representations.
            if (before_slice is not None
                    and _dep_list(before_slice["depends_on_json"]) != merged):
                repaired += 1
        for row in conn.execute(
                "SELECT slice_id, loop_item_id, logical_step_id, depends_on_json "
                "FROM workflow_slices WHERE workflow_id=? AND is_entry_slice=1 "
                f"AND status IN ({status_sql})",
                (wid, *statuses)).fetchall():
            node = conn.execute(
                "SELECT depends_on_json FROM workflow_nodes "
                "WHERE workflow_id=? AND loop_item_id=? AND node_kind='loop_step' "
                "LIMIT 1", (wid, row["loop_item_id"])).fetchone()
            external = _dep_list(
                node["depends_on_json"] if node else None)
            if not external:
                continue
            resolved: list[str] = []
            for step_id in external:
                resolved.extend(
                    str(item["slice_id"]) for item in conn.execute(
                        "SELECT slice_id FROM workflow_slices "
                        "WHERE workflow_id=? AND step_id=?",
                        (wid, step_id)).fetchall())
            deps = _dep_list(row["depends_on_json"])
            merged = list(dict.fromkeys([*deps, *resolved]))
            slice_changed = merged != deps
            if slice_changed:
                conn.execute(
                    "UPDATE workflow_slices SET depends_on_json=? "
                    "WHERE workflow_id=? AND slice_id=?",
                    (json.dumps(merged, ensure_ascii=False), wid,
                     row["slice_id"]))
            node_changed = False
            if row["logical_step_id"]:
                node_deps = list(dict.fromkeys([*external]))
                cur = conn.execute(
                    "UPDATE workflow_nodes SET depends_on_json=? "
                    "WHERE workflow_id=? AND loop_item_id=? "
                    "AND logical_step_id=? AND node_kind='logical_step' "
                    "AND depends_on_json<>?",
                    (json.dumps(node_deps, ensure_ascii=False), wid,
                     row["loop_item_id"], row["logical_step_id"],
                     json.dumps(node_deps, ensure_ascii=False)))
                node_changed = bool(cur.rowcount)
            if slice_changed or node_changed:
                repaired += 1
    return repaired


def backfill_execution_expand(conn: sqlite3.Connection, *,
                              force: bool = False) -> dict:
    """One-time idempotent backfill of the additive execution tables.

    Rows that cannot be mapped without guessing (loop_body without loop_id or
    cycle key) are written to ``workflow_shadow_quarantine`` and skipped. The
    v1.7x ``workflow_steps`` table is never modified.
    """
    ensure_execution_expand(conn)
    repair_marker = "schema.v18x_loop_entry_deps_v1"
    if not _setting(conn, repair_marker):
        repair_loop_entry_dependencies(conn)
        _set_setting(conn, repair_marker, "1")
    approver_marker = "schema.v18x_revision_approvers_v1"
    if not _setting(conn, approver_marker):
        from .v18x_migrate import repair_revision_approvers
        repair_revision_approvers(conn)
        _set_setting(conn, approver_marker, "1")
    # #476: one-time explicit Work Item Graph edge backfill for databases
    # converted/upgraded before the edge table existed.
    edge_marker = "schema.v18x_work_item_edges_v1"
    if not _setting(conn, edge_marker):
        ensure_split_plan_expand(conn)
        for row in conn.execute(
                "SELECT DISTINCT workflow_id FROM workflow_slices "
                "ORDER BY workflow_id").fetchall():
            workflow_id = str(row["workflow_id"] or "")
            if workflow_id:
                materialize_edges(conn, workflow_id)
        _set_setting(conn, edge_marker, "1")
    marker = "schema.v18x_execution_backfill_v1"
    if _setting(conn, marker) and not force:
        return {"skipped": True, "workflows": 0, "quarantined": 0}

    workflows = [
        row[0] for row in conn.execute(
            "SELECT DISTINCT workflow_id FROM workflow_steps ORDER BY workflow_id")
    ]
    quarantined = 0
    old_count = 0
    new_count = 0
    for workflow_id in workflows:
        rows = [
            dict(row) for row in conn.execute(
                "SELECT * FROM workflow_steps WHERE workflow_id=? ORDER BY rowid",
                (workflow_id,),
            )
        ]
        ambiguous: list[dict] = []
        for row in rows:
            if (str(row.get("slice_kind") or "plain") == "loop_body"
                    and (not row.get("loop_id")
                         or not (row.get("cycle_key") or row.get("slice_key")))):
                ambiguous.append(row)
        conn.execute(
            "DELETE FROM workflow_shadow_quarantine WHERE workflow_id=?",
            (workflow_id,),
        )
        for row in ambiguous:
            conn.execute(
                "INSERT INTO workflow_shadow_quarantine "
                "(workflow_id, source_table, source_pk, reason, raw_json, created_at) "
                "VALUES (?,?,?,?,?,datetime('now'))",
                (workflow_id, "workflow_steps", str(row.get("step_id") or ""),
                 "loop_body missing loop_id or cycle_key",
                 json.dumps(row, ensure_ascii=False, default=str)),
            )
        quarantined += len(ambiguous)
        shadow_execution_expand(
            conn, workflow_id,
            skip_step_ids={str(row.get("step_id") or "") for row in ambiguous},
        )
        report = reconcile_execution_expand(conn, workflow_id)
        old_count += report["old_count"]
        new_count += report["new_count"]

    from .v18x_rework import backfill_rework_observability
    if _has_column(conn, "workflow_steps", "candidate_version_id"):
        backfill_rework_observability(conn, force=True)
    _set_setting(conn, marker, str(len(workflows)))
    return {
        "skipped": False,
        "workflows": len(workflows),
        "quarantined": quarantined,
        "old_count": old_count,
        "new_count": new_count,
    }


_SLICE_TO_STEP_KIND = {
    "loop_slice": "loop_body",
    "flat": "plain",
    "decision_gate": "plain",
    "split_plan": "plain",
    "external": "plain",
}


def _copy_shared_from_slice(slice_row: sqlite3.Row | dict) -> dict:
    data = dict(slice_row)
    return {col: data.get(col) for col in _SHARED_COLUMNS}


def project_slice_to_step(conn: sqlite3.Connection, workflow_id: str,
                          slice_id: str, *, create_missing: bool = False) -> bool:
    """Project one canonical Slice row into the legacy ``workflow_steps`` view.

    The canonical Slice is authoritative. Existing step rows are overwritten;
    when ``create_missing`` is set, a missing Flat-step projection is rebuilt
    (loop Slices instantiated only by a Split Plan stay Slice-only).
    """
    ensure_execution_expand(conn)
    row = conn.execute(
        "SELECT * FROM workflow_slices WHERE workflow_id=? AND slice_id=?",
        (workflow_id, slice_id)).fetchone()
    if row is None:
        return False
    data = _copy_shared_from_slice(row)
    step_kind = _SLICE_TO_STEP_KIND.get(str(row["slice_kind"] or "flat"), "plain")
    existing = conn.execute(
        "SELECT 1 FROM workflow_steps WHERE workflow_id=? AND step_id=?",
        (workflow_id, slice_id)).fetchone()
    if existing is None:
        if not create_missing or step_kind == "loop_body":
            return False
        data.update({
            "workflow_id": workflow_id,
            "step_id": slice_id,
            "slice_kind": step_kind,
            "cycle_key": slice_id,
        })
        columns = list(data)
        conn.execute(
            "INSERT INTO workflow_steps ("
            + ", ".join(columns) + ") VALUES ("
            + ",".join("?" for _ in columns) + ")",
            tuple(data[col] for col in columns))
        return True
    sets = ", ".join(f"{col}=?" for col in _SHARED_COLUMNS)
    values: list[object] = [data[col] for col in _SHARED_COLUMNS]
    extra_sets = ["slice_kind=?"]
    values.append(step_kind)
    if str(row["slice_kind"] or "") == "loop_slice":
        extra_sets.extend(["body_step_id=?", "cycle_key=?"])
        values.extend([row["logical_step_id"], row["cycle_key"]])
    conn.execute(
        f"UPDATE workflow_steps SET {sets}, {', '.join(extra_sets)} "
        "WHERE workflow_id=? AND step_id=?",
        (*values, workflow_id, slice_id))
    return True


def sync_slice_from_step(conn: sqlite3.Connection, workflow_id: str,
                         step_id: str | None = None) -> list[str]:
    """Legacy compatibility heal: copy step projection columns to Slices."""
    ensure_execution_expand(conn)
    cols = ", ".join(f"w.{col}" for col in _SHARED_COLUMNS)
    sql = (
        "SELECT s.slice_id, w.slice_kind AS step_slice_kind, "
        f"w.body_step_id, w.cycle_key AS step_cycle_key, {cols} "
        "FROM workflow_slices s JOIN workflow_steps w "
        "  ON w.workflow_id=s.workflow_id AND w.step_id=s.slice_id "
        "WHERE s.workflow_id=?")
    params: list[object] = [workflow_id]
    if step_id is not None:
        sql += " AND s.slice_id=?"
        params.append(step_id)
    rows = conn.execute(sql, params).fetchall()
    repaired: list[str] = []
    for row in rows:
        data = dict(row)
        sid = str(data["slice_id"])
        current = conn.execute(
            "SELECT * FROM workflow_slices WHERE workflow_id=? AND slice_id=?",
            (workflow_id, sid)).fetchone()
        if current is None:
            continue
        is_loop = str(data.get("step_slice_kind") or "") == "loop_body"
        changed = any(
            current[col] != data.get(col) for col in _SHARED_COLUMNS)
        if is_loop:
            changed = changed or (
                current["logical_step_id"] != data.get("body_step_id")
                or current["cycle_key"] != data.get("step_cycle_key")
                or int(current["is_entry_slice"] or 0) != (
                    1 if (data.get("slice_index") is not None
                          and int(data.get("slice_index")) == 0) else 0))
        if not changed:
            continue
        sets = ", ".join(f"{col}=?" for col in _SHARED_COLUMNS)
        values = [data.get(col) for col in _SHARED_COLUMNS]
        extra: list[str] = []
        if is_loop:
            extra = ["logical_step_id=?", "cycle_key=?", "is_entry_slice=?"]
            values.extend([
                data.get("body_step_id"), data.get("step_cycle_key"),
                1 if (data.get("slice_index") is not None
                      and int(data.get("slice_index")) == 0) else 0,
            ])
        conn.execute(
            f"UPDATE workflow_slices SET {sets}"
            + (", " + ", ".join(extra) if extra else "")
            + " WHERE workflow_id=? AND slice_id=?",
            (*values, workflow_id, sid))
        repaired.append(sid)
    return repaired

def sync_flat_slice(conn: sqlite3.Connection, workflow_id: str,
                    slice_id: str) -> None:
    """Compatibility helper: mirror step fields into the canonical Slice row."""
    try:
        ensure_slice_from_step(conn, workflow_id, slice_id)
        sync_slice_from_step(conn, workflow_id, slice_id)
    except sqlite3.Error:
        logger.error(
            "sync_flat_slice failed workflow=%s slice=%s",
            workflow_id, slice_id, exc_info=True)


_PARITY_FIELDS: tuple[str, ...] = (
    "status", "run_id", "lease_id", "fence_token", "recovery_count",
    "failure_reason", "next_retry_at", "failure_note", "decision_authority",
    "submitted_at", "started_at", "ended_at", "kind", "slice_index",
    "parent_slice_id", "candidate_version_id", "last_cause", "rework_round",
    "ever_done",
)


def reconcile_execution_expand(conn: sqlite3.Connection, workflow_id: str) -> dict:
    """Compare step projection and canonical Slices for one workflow."""
    old = [
        row["step_id"] for row in conn.execute(
            "SELECT step_id FROM workflow_steps WHERE workflow_id=? "
            "AND COALESCE(slice_kind,'plain') <> 'loop_header'",
            (workflow_id,),
        )
    ]
    new = [
        row["slice_id"] for row in conn.execute(
            "SELECT slice_id FROM workflow_slices WHERE workflow_id=?",
            (workflow_id,),
        )
    ]
    old_set, new_set = set(old), set(new)
    drift: list[dict] = []
    for row in conn.execute(
            "SELECT s.slice_id, s.slice_kind, s.logical_step_id, s.cycle_key, "
            + ", ".join(f"s.{col} AS canon_{col}" for col in _PARITY_FIELDS)
            + ", " + ", ".join(f"w.{col} AS proj_{col}" for col in _PARITY_FIELDS)
            + ", w.body_step_id, w.cycle_key AS step_cycle_key, "
              "w.slice_kind AS step_slice_kind "
            "FROM workflow_slices s JOIN workflow_steps w "
            "  ON w.workflow_id=s.workflow_id AND w.step_id=s.slice_id "
            "WHERE s.workflow_id=?", (workflow_id,)).fetchall():
        diffs = [col for col in _PARITY_FIELDS
                 if row[f"canon_{col}"] != row[f"proj_{col}"]]
        if str(row["step_slice_kind"] or "") == "loop_body":
            if str(row["logical_step_id"] or "") != str(
                    row["body_step_id"] or ""):
                diffs.append("logical_step_id")
            if str(row["cycle_key"] or "") != str(
                    row["step_cycle_key"] or ""):
                diffs.append("cycle_key")
        if diffs:
            drift.append({"slice_id": str(row["slice_id"]), "fields": diffs})
    return {
        "old_count": len(old),
        "new_count": len(new),
        "missing_in_shadow": sorted(old_set - new_set),
        "extra_in_shadow": sorted(new_set - old_set),
        "parity_ok": not drift,
        "projection_drift": sorted(drift, key=lambda item: item["slice_id"]),
    }
