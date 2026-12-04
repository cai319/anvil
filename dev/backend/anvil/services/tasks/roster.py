"""Canonical task Roster resolution (GLOSSARY: 角色名单 / Roster).

A task's Roster is the set of concrete Roles bound to the task:

- ``task_assignees`` is authoritative when it has any rows;
- a historical single-owner ``tasks.assignee`` is used only when there are no
  ``task_assignees`` rows (legacy tasks);
- a claim-time ``assignee`` must never be added to a team Roster.

All planning, contract, coverage, and blocker read paths must use this resolver
so they cannot disagree about which roles are required to participate.
"""
from __future__ import annotations

import sqlite3


def roster_roles(conn: sqlite3.Connection, task_id: str) -> list[str]:
    rows = conn.execute(
        "SELECT role_slug FROM task_assignees WHERE task_id=? "
        "ORDER BY joined_at, role_slug",
        (task_id,),
    ).fetchall()
    if rows:
        return [str(row["role_slug"]) for row in rows]
    row = conn.execute(
        "SELECT assignee FROM tasks WHERE id=? AND assignee IS NOT NULL AND assignee<>''",
        (task_id,),
    ).fetchone()
    return [str(row["assignee"])] if row is not None else []


def roster_role_set(conn: sqlite3.Connection, task_id: str) -> set[str]:
    return set(roster_roles(conn, task_id))
