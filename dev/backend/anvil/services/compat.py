"""Runtime compatibility matrix and release gate (#44).

The matrix is derived from runtime definitions, capabilities and canary rows;
it is never hand-maintained. A release gate passes only when every enabled
runtime has a successful canary for its current detected CLI version.
"""
from __future__ import annotations

import sqlite3

from ..util import jloads, now_iso


def _status(entries: list[dict], detected_version: str | None) -> str:
    if not entries:
        return "missing"
    current = [e for e in entries
               if not detected_version or e["cli_version"] == detected_version]
    if not current:
        return "stale"
    if not any(e["ok"] and not e["skipped"] for e in current):
        return "failed"
    return "ok"


def matrix(conn: sqlite3.Connection) -> dict:
    runtimes = conn.execute(
        "SELECT id, display_name, detected_version, status, enabled, capabilities "
        "FROM runtimes ORDER BY id").fetchall()
    rows = conn.execute(
        "SELECT runtime_id, cli_version, policy_digest, os, sandbox_backend, "
        "ok, skipped, detail, checked_at FROM runtime_canaries "
        "ORDER BY runtime_id, checked_at DESC").fetchall()
    by_runtime: dict[str, list[dict]] = {}
    for row in rows:
        by_runtime.setdefault(str(row["runtime_id"]), []).append(dict(row))

    items: list[dict] = []
    for rt in runtimes:
        rid = str(rt["id"])
        entries = by_runtime.get(rid, [])
        detected = rt["detected_version"]
        status = _status(entries, detected)
        items.append({
            "runtime_id": rid,
            "display_name": rt["display_name"],
            "enabled": bool(rt["enabled"]),
            "runtime_status": rt["status"],
            "detected_version": detected,
            "capabilities": jloads(rt["capabilities"] or "{}", {}),
            "compatibility": status,
            "canaries": entries,
        })

    enabled = [i for i in items if i["enabled"]]
    missing = [i["runtime_id"] for i in enabled if i["compatibility"] == "missing"]
    stale = [i["runtime_id"] for i in enabled if i["compatibility"] == "stale"]
    failed = [i["runtime_id"] for i in enabled if i["compatibility"] == "failed"]
    return {
        "generated_at": now_iso(),
        "runtimes": items,
        "gate": {
            "ok": not (missing or stale or failed),
            "missing": missing,
            "stale": stale,
            "failed": failed,
        },
    }
