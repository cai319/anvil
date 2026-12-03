"""Workflow contract layer: Meeple->Role binding and human-approved revision (#215).

The execution workflow still has no cycle instance. This module operates on the
revision snapshot created by #212 and the current Meeple binding table.
"""
from __future__ import annotations

import json
import sqlite3

from ..util import ConflictError, now_iso
from . import roles as roles_service
from . import workflow_state


def _workflow(conn: sqlite3.Connection, workflow_id: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM workflows WHERE id=?", (workflow_id,)).fetchone()
    if row is None:
        raise LookupError(workflow_id)
    return row


def _latest_revision(conn: sqlite3.Connection, workflow_id: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM workflow_revisions WHERE workflow_id=? "
        "ORDER BY revision_no DESC LIMIT 1", (workflow_id,)).fetchone()
    if row is None:
        raise ConflictError("workflow has no revision; create it first")
    return row


def _roster(conn: sqlite3.Connection, task_id: str) -> set[str]:
    return {
        str(row["role_slug"]) for row in conn.execute(
            "SELECT role_slug FROM task_assignees WHERE task_id=?", (task_id,))
    }


def _validate_binding(conn: sqlite3.Connection, task_id: str,
                      mapping: dict[str, str]) -> None:
    if not isinstance(mapping, dict) or not mapping:
        raise ConflictError("meeple_role_binding must be a non-empty object")
    roster = _roster(conn, task_id)
    for meeple_key, role_slug in mapping.items():
        key = str(meeple_key or "")
        role = str(role_slug or "")
        if not key.startswith("meeple_"):
            raise ConflictError(f"invalid Meeple key: {key}")
        if not role:
            raise ConflictError(f"Meeple {key} has no role")
        row = roles_service.get(conn, role)
        if row is None:
            raise ConflictError(f"role does not exist: {role}")
        if not row.get("enabled", True):
            raise ConflictError(f"role is disabled: {role}")
        if roles_service.is_onboarding(conn, role):
            raise ConflictError(f"onboarding assistant cannot execute work: {role}")
        if role not in roster:
            raise ConflictError(
                f"role {role} is not in the task roster; bind it first "
                "(Role Suggestion) before approving the contract")


def bind_roles(conn: sqlite3.Connection, workflow_id: str,
               meeple_role_binding: dict[str, str], *,
               actor: str = "human") -> dict:
    """Write the single canonical Meeple->Role binding for a workflow."""
    wf = _workflow(conn, workflow_id)
    rev = _latest_revision(conn, workflow_id)
    _validate_binding(conn, str(wf["task_id"]), meeple_role_binding)
    now = now_iso()
    for meeple_key, role_slug in meeple_role_binding.items():
        conn.execute(
            "INSERT INTO workflow_meeple_bindings "
            "(workflow_id, meeple_key, role_slug, binding_actor, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(workflow_id, meeple_key) DO UPDATE SET "
            "role_slug=excluded.role_slug, binding_actor=excluded.binding_actor, "
            "updated_at=excluded.updated_at",
            (workflow_id, str(meeple_key), str(role_slug), "human", now, now),
        )
        conn.execute(
            "INSERT INTO workflow_revision_meeple_bindings "
            "(revision_id, meeple_key, role_slug, binding_actor, "
            "role_binding_source, created_at) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(revision_id, meeple_key) DO UPDATE SET "
            "role_slug=excluded.role_slug, binding_actor=excluded.binding_actor",
            (rev["revision_id"], str(meeple_key), str(role_slug), "human",
             "workflow", now),
        )
    conn.execute(
        "UPDATE workflow_revisions SET meeple_role_binding_json=?, status='draft', "
        "approved_by=NULL, approved_at=NULL WHERE revision_id=?",
        (json.dumps(meeple_role_binding, ensure_ascii=False),
         rev["revision_id"]),
    )
    conn.commit()
    return contract_read_model(conn, workflow_id)


def approve_revision(conn: sqlite3.Connection, workflow_id: str, *,
                     actor: str = "human") -> dict:
    """Approve the latest revision. The caller must be a human."""
    if not str(actor).startswith("human"):
        raise PermissionError("workflow approval requires a human actor")
    _workflow(conn, workflow_id)
    rev = _latest_revision(conn, workflow_id)
    bindings = {
        str(row["meeple_key"]): str(row["role_slug"]) for row in conn.execute(
            "SELECT meeple_key, role_slug FROM workflow_meeple_bindings "
            "WHERE workflow_id=?", (workflow_id,))
    }
    if bindings:
        _validate_binding(conn, str(_workflow(conn, workflow_id)["task_id"]),
                          bindings)
    now = now_iso()
    conn.execute(
        "UPDATE workflow_revisions SET status='approved', approved_by=?, "
        "approved_at=? WHERE revision_id=?",
        (actor, now, rev["revision_id"]),
    )
    workflow_state.update_workflow_fields(
        conn, workflow_id,
        {"approved_revision_id": rev["revision_id"]}, now=now)
    conn.commit()
    return contract_read_model(conn, workflow_id)


def contract_read_model(conn: sqlite3.Connection, workflow_id: str) -> dict:
    wf = _workflow(conn, workflow_id)
    rev = _latest_revision(conn, workflow_id)
    definition = json.loads(rev["definition_json"] or "{}")
    bindings = {
        str(row["meeple_key"]): str(row["role_slug"]) for row in conn.execute(
            "SELECT meeple_key, role_slug FROM workflow_meeple_bindings "
            "WHERE workflow_id=?", (workflow_id,))
    }
    steps = []
    for raw in definition.get("steps") or []:
        if not isinstance(raw, dict):
            continue
        step = {
            "step_id": raw.get("id") or raw.get("step_id"),
            "title": raw.get("title"),
            "role_slug": raw.get("role"),
            "entry": list(raw.get("entry") or []),
            "acceptance": list(raw.get("acceptance") or []),
            "logical_steps": [],
        }
        loop = raw.get("loop")
        if isinstance(loop, dict):
            step["loop_key"] = loop.get("loop_key")
            step["logical_steps"] = [
                {
                    "logical_step_id": logical.get("id")
                    or logical.get("logical_step_id"),
                    "title": logical.get("title"),
                    "role_slug": logical.get("role"),
                    "entry": list(logical.get("entry") or []),
                    "acceptance": list(logical.get("acceptance") or []),
                }
                for logical in (loop.get("body") or [])
                if isinstance(logical, dict)
            ]
        steps.append(step)
    return {
        "workflow_id": workflow_id,
        "task_id": wf["task_id"],
        "approved_revision_id": wf["approved_revision_id"],
        "revision_status": rev["status"],
        "meeple_role_binding": bindings,
        "steps": steps,
        "has_cycles": False,
    }
