"""Canonical Slice/step row loader shared by scheduler, recovery and wait paths.

``workflow_slices`` is the execution fact table (#474/#478). Flat Steps are
projected to the legacy ``workflow_steps`` compatibility view, but Split Plan
Loop Slices live **only** in ``workflow_slices``. Every subsystem that scans
executable units must therefore read the canonical table first and fall back to
legacy rows that have no canonical Slice yet.

The returned dicts keep the legacy step field names (``step_id``, ``loop_id``,
``body_step_id``, ``reviewer``) so existing recovery/wait/closeout logic can be
unified without a second schema.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3


# Run queries alias runs as r. Match on identity before checking ownership:
# a present but unbound Slice must never inherit a stale projection's owner.
RUN_BINDING_JOINS = """
    LEFT JOIN workflow_slices c
      ON c.workflow_id=r.workflow_id AND c.slice_id=r.step_id
    LEFT JOIN workflow_steps s
      ON c.slice_id IS NULL AND s.workflow_id=r.workflow_id AND s.step_id=r.step_id
"""


def owns_running_slice(conn: sqlite3.Connection, run_id: str, step_id: str) -> bool:
    """A return may resume only the live owner in a running Workflow."""
    return conn.execute(
        f"SELECT 1 FROM runs r JOIN workflows w ON w.id=r.workflow_id {RUN_BINDING_JOINS} "
        "WHERE r.id=? AND r.step_id=? AND w.status='running' "
        "AND COALESCE(c.status,s.status)='running' AND COALESCE(c.run_id,s.run_id)=r.id",
        (run_id, step_id)).fetchone() is not None


def _loop_aliases(conn: sqlite3.Connection, workflow_id: str) -> dict[str, str]:
    """Map canonical ``loop_<hash>`` / raw loop ids to the readable loop step id."""
    try:
        rows = conn.execute(
            "SELECT step_id FROM workflow_steps WHERE workflow_id=? "
            "AND slice_kind='loop_header'", (workflow_id,)).fetchall()
    except sqlite3.OperationalError:
        rows = []
    aliases: dict[str, str] = {}
    for row in rows:
        sid = str(row["step_id"] or "")
        if not sid:
            continue
        aliases[sid] = sid
        aliases["loop_" + hashlib.sha1(
            f"{workflow_id}|{sid}".encode("utf-8")).hexdigest()[:20]] = sid
    return aliases


def _normalize_slice(row: sqlite3.Row | dict, aliases: dict[str, str]) -> dict:
    d = dict(row)
    sid = str(d.get("slice_id") or "")
    raw_loop = d.get("loop_item_id")
    loop = aliases.get(str(raw_loop), raw_loop) if raw_loop else None
    d["slice_id"] = sid
    d["step_id"] = sid
    d["loop_id"] = loop
    d["loop_header_id"] = loop
    d["loop_item_id"] = loop
    d["loop_key"] = loop
    d["body_step_id"] = d.get("logical_step_id")
    d["logical_step_id"] = d.get("logical_step_id")
    d["verifier_role"] = d.get("verifier_role") or d.get("reviewer")
    d["reviewer"] = d.get("reviewer") or d.get("verifier_role")
    d.setdefault("acceptance_json", "[]")
    d.setdefault("depends_on_json", "[]")
    raw_contract = d.get("slice_evidence_contract_json")
    if raw_contract:
        try:
            d["slice_evidence_contract"] = json.loads(raw_contract)
        except (TypeError, ValueError):
            d["slice_evidence_contract"] = None
    else:
        d["slice_evidence_contract"] = None
    return d


def _normalize_legacy(row: sqlite3.Row | dict) -> dict:
    d = dict(row)
    sid = str(d.get("step_id") or "")
    d["slice_id"] = str(d.get("slice_id") or sid)
    d["step_id"] = sid
    d["loop_header_id"] = d.get("loop_header_id") or d.get("loop_id")
    d["logical_step_id"] = d.get("logical_step_id") or d.get("body_step_id")
    d["verifier_role"] = d.get("verifier_role") or d.get("reviewer")
    d["reviewer"] = d.get("reviewer") or d.get("verifier_role")
    d.setdefault("acceptance_json", "[]")
    d.setdefault("depends_on_json", "[]")
    return d


def load_step_rows(conn: sqlite3.Connection, workflow_id: str, *,
                   include_headers: bool = False) -> list[dict]:
    """Executable step/Slice rows in execution order (canonical first)."""
    wid = str(workflow_id)
    try:
        legacy_rows = conn.execute(
            "SELECT * FROM workflow_steps WHERE workflow_id=? ORDER BY rowid",
            (wid,)).fetchall()
    except sqlite3.OperationalError:
        legacy_rows = []
    aliases = _loop_aliases(conn, wid)
    rows: list[dict] = []
    seen: set[str] = set()
    try:
        slice_rows = conn.execute(
            "SELECT * FROM workflow_slices WHERE workflow_id=? ORDER BY rowid",
            (wid,)).fetchall()
    except sqlite3.OperationalError:
        slice_rows = []
    for raw in slice_rows:
        d = _normalize_slice(raw, aliases)
        if str(d.get("slice_kind") or "") == "loop_header" and not include_headers:
            continue
        sid = str(d.get("slice_id") or "")
        if not sid or sid in seen:
            continue
        rows.append(d)
        seen.add(sid)
    for raw in legacy_rows:
        d = _normalize_legacy(raw)
        if str(d.get("slice_kind") or "") == "loop_header" and not include_headers:
            continue
        sid = str(d.get("step_id") or "")
        if not sid or sid in seen:
            continue
        rows.append(d)
        seen.add(sid)
    return rows


def get_step_row(conn: sqlite3.Connection, workflow_id: str,
                 step_id: str) -> dict | None:
    """Canonical-first single step/Slice lookup (legacy fallback)."""
    wid = str(workflow_id)
    sid = str(step_id or "")
    if not wid or not sid:
        return None
    aliases = _loop_aliases(conn, wid)
    try:
        row = conn.execute(
            "SELECT * FROM workflow_slices WHERE workflow_id=? AND slice_id=? "
            "LIMIT 1", (wid, sid)).fetchone()
    except sqlite3.OperationalError:
        row = None
    if row is not None:
        return _normalize_slice(row, aliases)
    try:
        row = conn.execute(
            "SELECT * FROM workflow_steps WHERE workflow_id=? AND step_id=? "
            "LIMIT 1", (wid, sid)).fetchone()
    except sqlite3.OperationalError:
        row = None
    return _normalize_legacy(row) if row is not None else None


_LEASED_STEPS = """
    WITH candidates AS (
        SELECT workflow_id, slice_id AS step_id, lease_id, run_id, role_slug, fence_token,
               0 AS source, rowid AS seq FROM workflow_slices
         WHERE status='running' AND slice_kind IS NOT 'loop_header' AND lease_id IS NOT NULL
        UNION ALL
        SELECT workflow_id, step_id, lease_id, run_id, role_slug, fence_token,
               1, rowid FROM workflow_steps s
         WHERE status='running' AND slice_kind IS NOT 'loop_header' AND lease_id IS NOT NULL
           AND NOT EXISTS (SELECT 1 FROM workflow_slices c
                            WHERE c.workflow_id=s.workflow_id AND c.slice_id=s.step_id
                              AND c.slice_kind IS NOT 'loop_header'))
"""


# Keep the candidate set as the outer loop even with a long expired history.
_RENEWAL_BINDINGS = """
      FROM candidates c CROSS JOIN runs r ON r.id=c.run_id
      CROSS JOIN leases l ON l.id=c.lease_id
     WHERE c.workflow_id<>'' AND c.step_id<>'' AND c.lease_id<>'' AND c.run_id<>''
       AND r.status IN ('running','suspended')"""
_RENEWAL_PROBE = _LEASED_STEPS + "SELECT 1" + _RENEWAL_BINDINGS + " AND l.status='active' LIMIT 1"
_RENEWAL_ROWS = _LEASED_STEPS + """
    SELECT c.workflow_id, c.step_id, c.role_slug AS owner, c.fence_token,
           c.run_id AS step_run_id, r.role_slug, r.native_session_id,
           l.id, l.holder, l.run_id, l.fence, l.resource_key, l.resource_type,
           l.status, l.expires_at""" + _RENEWAL_BINDINGS


def renewal_rows(conn: sqlite3.Connection, *, stalled: bool, probe: bool = False):
    """Read the current Run and lease together, in the old per-workflow order."""
    if probe:
        return conn.execute(_RENEWAL_PROBE).fetchall()
    statuses = " AND l.status IN ('active','expired')" if stalled else " AND l.status='active'"
    return conn.execute(_RENEWAL_ROWS + statuses + " ORDER BY c.workflow_id, c.source, c.seq").fetchall()


def expired_lease_steps(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    return [(wid, sid) for wid, sid, _ in expired_attempts(conn)]


def expired_attempts(conn: sqlite3.Connection) -> list[tuple[str, str, str]]:
    """Snapshot affected identities before fail_step mutates the workflow."""
    if not conn.execute("SELECT 1 FROM leases WHERE status='expired' LIMIT 1").fetchone():
        return []
    rows = conn.execute(_LEASED_STEPS + """
        SELECT workflow_id, step_id, run_id FROM candidates
         WHERE workflow_id<>'' AND step_id<>'' AND EXISTS (
            SELECT 1 FROM leases l WHERE l.id=candidates.lease_id AND l.status='expired')""")
    # Sorting only matches avoids an ordered full-index walk over closed Slices.
    return sorted((row[0], row[1], row[2] or "") for row in rows)


def watchdog_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Snapshot running units and their Run before any watchdog callbacks.

    A matching Slice shadows the old Step even when the Slice stopped running.
    Keep orphaned units for requeue and retain canonical-first dispatch order.
    """
    fields = ("workflow_id, slice_kind, role_slug, failure_reason, run_id, last_nudge_at, "
              "nudge_count, recovery_count, started_at")
    return conn.execute(f"""
        WITH running AS (
            SELECT slice_id AS step_id, {fields}, 0 AS source, rowid AS seq
              FROM workflow_slices
             WHERE status='running' AND slice_kind IS NOT 'loop_header'
            UNION ALL
            SELECT step_id, {fields}, 1, rowid FROM workflow_steps s
             WHERE status='running' AND slice_kind IS NOT 'loop_header'
               AND NOT EXISTS (
                   SELECT 1 FROM workflow_slices c
                    WHERE c.workflow_id=s.workflow_id AND c.slice_id=s.step_id
                      AND c.slice_kind IS NOT 'loop_header'))
        SELECT u.*, w.task_id, r.status AS run_status, r.cycle_key AS run_cycle_key,
               r.suspend_kind AS run_suspend_kind, r.failure_class AS run_failure_class,
               r.recovery_exhausted AS run_recovery_exhausted,
               (SELECT MAX(created_at) FROM activities WHERE run_id=r.id) AS last_act
          FROM running u JOIN workflows w ON w.id=u.workflow_id
          JOIN tasks t ON t.id=w.task_id LEFT JOIN runs r ON r.id=u.run_id
         WHERE t.status NOT IN ('done','closed') AND t.archived_at IS NULL
           AND (r.status IS NULL OR r.status IN ('completed','suspended'))
         ORDER BY w.rowid, u.source, u.seq""").fetchall()


def workflow_ids_for_steps(conn: sqlite3.Connection, sql: str,
                           params: tuple = ()) -> list[str]:
    """Distinct workflow ids from a query selecting a ``workflow_id`` column."""
    try:
        return sorted({
            str(row["workflow_id"]) for row in conn.execute(sql, params).fetchall()
            if row["workflow_id"]
        })
    except sqlite3.OperationalError:
        return []


# ---- shared read helpers (remediation / repair planning) -----------------

HUMAN_GATE_KINDS = ("decision",)


def workflow_row(conn: sqlite3.Connection,
                 workflow_id: str) -> dict | None:
    """Load a workflow row as a dict (None when absent/unavailable)."""
    try:
        row = conn.execute(
            "SELECT * FROM workflows WHERE id=?", (str(workflow_id),)).fetchone()
    except sqlite3.Error:
        return None
    return dict(row) if row is not None else None


def is_human_gate(row: dict | None) -> bool:
    """Whether a Slice/Step row is a human-authority gate or decision.

    Decision slices with ``decision_authority="ai"`` are ordinary automated
    results and may be reset as part of a remediation closure; only explicit
    human/joint decisions or gate steps are never re-run automatically.
    """
    if not isinstance(row, dict):
        return False
    if int(row.get("gate") or 0):
        return True
    authority = str(row.get("decision_authority") or "").strip().lower()
    return authority in ("human", "joint")


def has_active_run(conn: sqlite3.Connection, workflow_id: str,
                   slice_id: str) -> bool:
    """Whether a Slice has an active Run (directly or via its bound run_id)."""
    from .. import run_status

    wid = str(workflow_id)
    sid = str(slice_id)
    if not wid or not sid:
        return False
    placeholders = run_status.sql_placeholders(run_status.ACTIVE_RUN_STATUSES)
    try:
        row = conn.execute(
            f"SELECT 1 FROM runs WHERE workflow_id=? AND "
            f"COALESCE(NULLIF(step_id,''), slice_key)=? "
            f"AND status IN ({placeholders}) LIMIT 1",
            (wid, sid, *run_status.ACTIVE_RUN_STATUSES)).fetchone()
    except sqlite3.OperationalError:
        row = None
    if row is not None:
        return True
    slice_row = get_step_row(conn, wid, sid) or {}
    run_id = str(slice_row.get("run_id") or "").strip()
    if not run_id:
        return False
    run = conn.execute("SELECT status FROM runs WHERE id=?",
                       (run_id,)).fetchone()
    return run is not None and str(run["status"] or "") in (
        run_status.ACTIVE_RUN_STATUSES)


__all__ = [
    "RUN_BINDING_JOINS", "owns_running_slice", "expired_lease_steps", "renewal_rows",
    "HUMAN_GATE_KINDS", "get_step_row", "has_active_run", "is_human_gate",
    "load_step_rows", "workflow_ids_for_steps", "workflow_row",
]
