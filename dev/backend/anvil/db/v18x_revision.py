"""v1.8x expand: approved workflow revisions and Meeple bindings (#212).

Additive tables beside the v1.7x ``workflows`` row. Each workflow creation gets
an immutable revision snapshot; the old ``definition_json`` read path is
unchanged.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3

from .constants import _add_column, _has_column


_REVISION_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS workflow_revisions (
        revision_id TEXT PRIMARY KEY,
        workflow_id TEXT NOT NULL,
        revision_no INTEGER NOT NULL,
        template_id TEXT,
        template_version INTEGER,
        intent_brief_version INTEGER,
        definition_json TEXT NOT NULL,
        definition_schema_version INTEGER,
        definition_hash TEXT,
        meeple_role_binding_json TEXT NOT NULL DEFAULT '{}',
        entry_json TEXT NOT NULL DEFAULT '[]',
        acceptance_json TEXT NOT NULL DEFAULT '[]',
        approved_by TEXT,
        approved_at TEXT,
        rejection_reason TEXT,
        status TEXT NOT NULL DEFAULT 'approved',
        created_at TEXT NOT NULL,
        UNIQUE(workflow_id, revision_no)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS workflow_meeple_bindings (
        workflow_id TEXT NOT NULL,
        meeple_key TEXT NOT NULL,
        role_slug TEXT NOT NULL,
        binding_actor TEXT NOT NULL DEFAULT 'auto',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (workflow_id, meeple_key)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS workflow_revision_meeple_bindings (
        revision_id TEXT NOT NULL,
        meeple_key TEXT NOT NULL,
        role_slug TEXT NOT NULL,
        binding_actor TEXT NOT NULL DEFAULT 'auto',
        role_binding_source TEXT NOT NULL DEFAULT 'workflow',
        created_at TEXT NOT NULL,
        PRIMARY KEY (revision_id, meeple_key)
    )
    """,
)


def ensure_revision_expand(conn: sqlite3.Connection) -> None:
    for statement in _REVISION_SCHEMA:
        conn.execute(statement)
    if not _has_column(conn, "workflows", "approved_revision_id"):
        _add_column(conn, "workflows", "approved_revision_id TEXT")
    # #229: human rejection reason lives on the revision for the contract view.
    _add_column(conn, "workflow_revisions", "rejection_reason TEXT")


def _hid(prefix: str, *parts: object) -> str:
    raw = "|".join(str(part or "") for part in parts)
    return prefix + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _binding_map(definition: dict) -> dict[str, str]:
    raw = definition.get("meeple_role_binding")
    if not isinstance(raw, dict):
        template = definition.get("template")
        raw = template.get("role_mapping") if isinstance(template, dict) else {}
    if not isinstance(raw, dict):
        return {}
    return {
        str(key): str(value)
        for key, value in raw.items()
        if str(key).strip() and str(value).strip()
    }


def shadow_workflow_revision(
    conn: sqlite3.Connection,
    workflow_id: str,
    definition: dict,
    *,
    template_id: str | None,
    template_version: int | None,
    created_by: str,
    created_at: str,
    approved_at: str,
    definition_hash: str | None = None,
) -> str:
    """Create an additive approved-revision snapshot for a workflow."""
    ensure_revision_expand(conn)
    row = conn.execute(
        "SELECT COALESCE(MAX(revision_no), 0) + 1 AS n "
        "FROM workflow_revisions WHERE workflow_id=?",
        (workflow_id,),
    ).fetchone()
    revision_no = int(row["n"])
    revision_id = _hid("rev_", workflow_id, revision_no, definition_hash or "")
    brief = conn.execute(
        "SELECT intent_brief_version FROM tasks WHERE id=("
        "SELECT task_id FROM workflows WHERE id=?)", (workflow_id,)
    ).fetchone()
    intent_brief_version = int(brief["intent_brief_version"] or 0) if brief else 0
    bindings = _binding_map(definition)
    binding_json = json.dumps(bindings, ensure_ascii=False)
    entry = definition.get("entry")
    acceptance = definition.get("acceptance")
    if not isinstance(entry, list):
        entry = []
    if not isinstance(acceptance, list):
        acceptance = []
    conn.execute(
        "INSERT INTO workflow_revisions (revision_id, workflow_id, revision_no, "
        "template_id, template_version, intent_brief_version, definition_json, "
        "definition_schema_version, definition_hash, meeple_role_binding_json, "
        "entry_json, acceptance_json, approved_by, approved_at, status, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (revision_id, workflow_id, revision_no, template_id, template_version,
         intent_brief_version, json.dumps(definition, ensure_ascii=False),
         definition.get("schema_version"), definition_hash, binding_json,
         json.dumps(entry, ensure_ascii=False),
         json.dumps(acceptance, ensure_ascii=False),
         created_by, approved_at, "approved", created_at),
    )
    for meeple_key, role_slug in bindings.items():
        conn.execute(
            "INSERT INTO workflow_revision_meeple_bindings "
            "(revision_id, meeple_key, role_slug, binding_actor, "
            "role_binding_source, created_at) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(revision_id, meeple_key) DO UPDATE SET "
            "role_slug=excluded.role_slug, binding_actor=excluded.binding_actor",
            (revision_id, meeple_key, role_slug, "auto", "workflow", created_at),
        )
        conn.execute(
            "INSERT INTO workflow_meeple_bindings "
            "(workflow_id, meeple_key, role_slug, binding_actor, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(workflow_id, meeple_key) DO UPDATE SET "
            "role_slug=excluded.role_slug, binding_actor=excluded.binding_actor, "
            "updated_at=excluded.updated_at",
            (workflow_id, meeple_key, role_slug, "auto", created_at, created_at),
        )
    conn.execute(
        "UPDATE workflows SET approved_revision_id=? WHERE id=?",
        (revision_id, workflow_id),
    )
    return revision_id
