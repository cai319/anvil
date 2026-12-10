"""v1.8x expand: execution identity shadow tables (#208).

This module is additive. It creates ``workflow_slices`` and ``workflow_nodes``
beside the v1.7x ``workflow_steps`` table and populates them from the existing
rows at workflow creation time. Old reads remain authoritative.
"""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3

from .constants import _add_column, _has_column, _set_setting, _setting
from .v18x_split_plan import ensure_split_plan_expand

logger = logging.getLogger("anvil.db.v18x_expand")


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
    """Create the additive v1.8x execution tables if they do not exist."""
    for statement in _EXECUTION_SCHEMA:
        conn.execute(statement)
    if not _has_column(conn, "workflow_slices", "cycle_blocked_by_json"):
        _add_column(conn, "workflow_slices",
                    "cycle_blocked_by_json TEXT NOT NULL DEFAULT '[]'")
    if not _has_column(conn, "workflow_slices", "cycle_key"):
        _add_column(conn, "workflow_slices", "cycle_key TEXT")
    # #240: legacy-expanded workflows have no ``cycles`` row yet, so the
    # readable Cycle key lives on the Slice. Backfill it from the definition /
    # compatibility column once; loop Slices only (flat Slices have no Cycle).
    try:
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


def shadow_execution_expand(conn: sqlite3.Connection, workflow_id: str,
                            skip_step_ids: set[str] | None = None) -> None:
    """Mirror v1.7x workflow_steps into the additive execution tables.

    Idempotent for a workflow: the shadow rows are replaced from the current
    workflow_steps snapshot. This is called from workflow creation/expansion;
    it does not change any v1.7x read path.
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
    conn.execute("DELETE FROM workflow_slices WHERE workflow_id=?", (workflow_id,))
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

    for row in rows:
        step_id = str(row.get("step_id") or "")
        old_slice_kind = str(row.get("slice_kind") or "plain")
        if old_slice_kind == "loop_header":
            continue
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
        conn.execute(
            "INSERT INTO workflow_slices (id, workflow_id, slice_id, step_id, "
            "logical_step_id, cycle_id, cycle_key, loop_item_id, slice_kind, "
            "slice_index, is_entry_slice, title, role_slug, meeple_key, "
            "role_binding_source, instructions, entry_json, acceptance_json, "
            "depends_on_json, definition_depends_on_json, verifier_role, "
            "contract, gate, subagent_hint, status, run_id, lease_id, "
            "fence_token, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                _hid("wfs_", workflow_id, step_id),
                workflow_id,
                step_id,
                loop_id or step_id,
                logical_step_id or None,
                cycle_id,
                cycle_key or None,
                loop_item_id,
                slice_kind,
                slice_index,
                is_entry,
                row.get("title") or step_id,
                row.get("role_slug") or "",
                None,
                "workflow",
                row.get("instructions"),
                _entry_from_cycle_spec(row.get("cycle_spec_json")),
                _json(row.get("acceptance_json"), []),
                _json(row.get("depends_on_json"), []),
                "[]",
                row.get("reviewer"),
                row.get("contract"),
                int(row.get("gate") or 0),
                int(row.get("subagent_hint") or 0),
                row.get("status") or "pending",
                row.get("run_id"),
                row.get("lease_id"),
                int(row.get("fence_token") or 0),
                row.get("created_at") or row.get("updated_at") or "",
                row.get("updated_at") or row.get("created_at") or "",
            ),
        )
    _persist_cycle_rows(conn, workflow_id, rows)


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
            conn.execute(
                "UPDATE workflow_steps SET depends_on_json=? "
                "WHERE workflow_id=? AND step_id=?",
                (json.dumps(merged, ensure_ascii=False), wid, row["step_id"]))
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
            if merged == deps:
                continue
            conn.execute(
                "UPDATE workflow_slices SET depends_on_json=? "
                "WHERE workflow_id=? AND slice_id=?",
                (json.dumps(merged, ensure_ascii=False), wid, row["slice_id"]))
            if row["logical_step_id"]:
                node_deps = list(dict.fromkeys([*external]))
                conn.execute(
                    "UPDATE workflow_nodes SET depends_on_json=? "
                    "WHERE workflow_id=? AND loop_item_id=? "
                    "AND logical_step_id=? AND node_kind='logical_step'",
                    (json.dumps(node_deps, ensure_ascii=False), wid,
                     row["loop_item_id"], row["logical_step_id"]))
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

    _set_setting(conn, marker, str(len(workflows)))
    return {
        "skipped": False,
        "workflows": len(workflows),
        "quarantined": quarantined,
        "old_count": old_count,
        "new_count": new_count,
    }


def sync_flat_slice(conn: sqlite3.Connection, workflow_id: str,
                    slice_id: str) -> None:
    """Mirror a step's lifecycle fields into its canonical Slice row.

    v1.8x #242: the legacy ``workflow_steps`` table remains the scheduler's
    write surface for compatibility, but reads come from ``workflow_slices``.
    Every lifecycle write therefore mirrors status/run/lease/fence for every
    work-unit Slice (flat, loop, decision, split-plan and external); the
    function name is kept for the existing call sites (``workflow_state`` is
    the single writer).

    The schema is normally initialized by ``db.connect``. If a raw connection
    or an older database lacks it, the table is created and the mirror retried.
    A missing Slice row (legacy fixture / pre-v5 workflow) rebuilds the shadow
    rows from the authoritative step snapshot and retries. The hot business
    write still never fails on mirror problems; the lag is logged instead.
    """
    row = conn.execute(
        "SELECT status, run_id, lease_id, fence_token, updated_at "
        "FROM workflow_steps WHERE workflow_id=? AND step_id=?",
        (workflow_id, slice_id)).fetchone()
    if row is None:
        return
    values = (row["status"], row["run_id"], row["lease_id"],
              int(row["fence_token"] or 0), row["updated_at"],
              workflow_id, slice_id)
    sql = (
        "UPDATE workflow_slices SET status=?, run_id=?, lease_id=?, "
        "fence_token=?, updated_at=? WHERE workflow_id=? AND slice_id=?"
        " AND COALESCE(slice_kind,'')!='loop_header'")
    try:
        cur = conn.execute(sql, values)
    except sqlite3.OperationalError:
        try:
            ensure_execution_expand(conn)
            cur = conn.execute(sql, values)
        except sqlite3.Error:
            logger.error(
                "sync_flat_slice could not initialize or reach the canonical "
                "Slice table for workflow=%s slice=%s",
                workflow_id, slice_id, exc_info=True)
            return
    if cur.rowcount:
        return
    # No canonical row yet: rebuild this workflow's shadow rows from the step
    # snapshot, then mirror the lifecycle again.
    try:
        shadow_execution_expand(conn, workflow_id)
        conn.execute(sql, values)
    except sqlite3.Error:
        logger.error(
            "sync_flat_slice could not rebuild the canonical Slice row for "
            "workflow=%s slice=%s", workflow_id, slice_id, exc_info=True)


def reconcile_execution_expand(conn: sqlite3.Connection, workflow_id: str) -> dict:
    """Compare old execution rows with the shadow slices for one workflow."""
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
    return {
        "old_count": len(old),
        "new_count": len(new),
        "missing_in_shadow": sorted(old_set - new_set),
        "extra_in_shadow": sorted(new_set - old_set),
    }
