"""Per-step context-fit overrides (#386).

A window mismatch or an oversized tool catalog is a configuration problem:
the fix applies to the next retry, never to the role's effective permissions
or to the persisted ``workflow_steps.subagent_hint``/tool configuration.
"""
from __future__ import annotations

import sqlite3

from ..util import jdumps, jloads, now_iso


def get_step_override(conn: sqlite3.Connection, workflow_id,
                      step_id) -> dict | None:
    if not workflow_id or not step_id:
        return None
    row = conn.execute(
        "SELECT * FROM context_fit_step_overrides "
        "WHERE workflow_id=? AND step_id=?",
        (workflow_id, step_id)).fetchone()
    if row is None:
        return None
    catalog = jloads(row["catalog_json"], {})
    if not isinstance(catalog, dict):
        catalog = {}
    return {
        "workflow_id": row["workflow_id"],
        "step_id": row["step_id"],
        "window_tokens": row["window_tokens"],
        "skills": catalog.get("skills"),
        "mcp": catalog.get("mcp"),
        "updated_at": row["updated_at"],
    }


def set_step_override(conn: sqlite3.Connection, workflow_id: str,
                      step_id: str, *, window_tokens=None,
                      skills=None, mcp=None,
                      now: str | None = None) -> dict:
    """Merge an override for one step; ``None`` keeps the existing value."""
    existing = get_step_override(conn, workflow_id, step_id) or {}
    window = (int(window_tokens) if window_tokens is not None
              else existing.get("window_tokens"))
    catalog_skills = (list(skills) if skills is not None
                      else existing.get("skills"))
    catalog_mcp = (list(mcp) if mcp is not None else existing.get("mcp"))
    stamp = now or now_iso()
    catalog = {"skills": catalog_skills or [], "mcp": catalog_mcp or []}
    conn.execute(
        "INSERT INTO context_fit_step_overrides "
        "(workflow_id, step_id, window_tokens, catalog_json, updated_at) "
        "VALUES (?,?,?,?,?) "
        "ON CONFLICT(workflow_id, step_id) DO UPDATE SET "
        "window_tokens=excluded.window_tokens, "
        "catalog_json=excluded.catalog_json, updated_at=excluded.updated_at",
        (workflow_id, step_id, window, jdumps(catalog), stamp))
    return {"window_tokens": window, **catalog, "updated_at": stamp}


def clear_step_override(conn: sqlite3.Connection, workflow_id: str,
                        step_id: str) -> None:
    conn.execute(
        "DELETE FROM context_fit_step_overrides "
        "WHERE workflow_id=? AND step_id=?", (workflow_id, step_id))
