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


__all__ = ["get_step_row", "load_step_rows", "workflow_ids_for_steps"]
