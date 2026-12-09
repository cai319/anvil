"""Runtime compatibility matrix and release gate (#44).

The matrix is derived from runtime definitions, capabilities and canary rows;
it is never hand-maintained. A release gate passes only when every enabled
runtime has a successful canary for its current detected CLI version.
"""
from __future__ import annotations

import sqlite3

from ..sandbox.policy import ENV_CONTRACT_VERSION
from ..util import jloads, now_iso


def _version_key(value: str | None) -> str:
    """Normalize CLI version strings before matching.

    Runtime probes may store ``2.1.334 (Claude Code)`` while canaries store
    ``2.1.334`` (or the reverse). Matching them verbatim hides successful
    canaries and can mark the runtime failed because of one transient probe.
    """
    text = str(value or "").strip()
    return text.split()[0] if text else ""


def _status(entries: list[dict], detected_version: str | None) -> str:
    if not entries:
        return "missing"
    # 只认可当前环境契约版本的金丝雀；旧契约证据继续展示，但不能让门禁报绿。
    current_contract = [
        e for e in entries
        if str(e.get("env_contract") or "") == ENV_CONTRACT_VERSION]
    if not current_contract:
        return "stale"
    detected_key = _version_key(detected_version)
    current = [e for e in current_contract
               if not detected_key
               or _version_key(e["cli_version"]) == detected_key]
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
        "env_contract, ok, skipped, detail, checked_at FROM runtime_canaries "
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
