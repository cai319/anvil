"""v1.8x expand: candidate versions, agent evidence, acceptance evidence (#213).

Additive tables beside the v1.7x evidence fields. The old submit/check read
paths remain authoritative.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3

from .constants import _add_column, _has_column


_EVIDENCE_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS candidate_versions (
        candidate_version_id TEXT PRIMARY KEY,
        workflow_id TEXT,
        slice_id TEXT,
        kind TEXT NOT NULL,
        ref TEXT NOT NULL,
        digest TEXT,
        manifest_digest TEXT,
        created_at TEXT NOT NULL,
        created_by TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS agent_evidence (
        evidence_id TEXT PRIMARY KEY,
        task_id TEXT,
        workflow_id TEXT,
        slice_id TEXT,
        cycle_id TEXT,
        loop_item_id TEXT,
        run_id TEXT,
        attempt_id TEXT,
        candidate_version_id TEXT,
        kind TEXT NOT NULL DEFAULT 'agent',
        payload_json TEXT NOT NULL DEFAULT '[]',
        submitted_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS acceptance_evidence (
        evidence_id TEXT PRIMARY KEY,
        task_id TEXT,
        workflow_id TEXT,
        slice_id TEXT,
        cycle_id TEXT,
        loop_item_id TEXT,
        run_id TEXT,
        attempt_id TEXT,
        candidate_version_id TEXT,
        rule_id TEXT,
        scope TEXT,
        result TEXT NOT NULL,
        source_evidence_ids_json TEXT NOT NULL DEFAULT '[]',
        verified_by TEXT NOT NULL,
        verified_at TEXT NOT NULL,
        invalidated_at TEXT,
        details_json TEXT NOT NULL DEFAULT '{}'
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_candidate_versions_workflow "
    "ON candidate_versions(workflow_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_agent_evidence_slice "
    "ON agent_evidence(workflow_id, slice_id, submitted_at)",
    "CREATE INDEX IF NOT EXISTS idx_acceptance_evidence_slice "
    "ON acceptance_evidence(workflow_id, slice_id, verified_at)",
    # #226: release transaction receipts. Only a fully verified candidate gets
    # a row; rejected attempts leave no half-written state.
    """
    CREATE TABLE IF NOT EXISTS evidence_releases (
        release_id TEXT PRIMARY KEY,
        workflow_id TEXT NOT NULL,
        slice_id TEXT,
        candidate_version_id TEXT NOT NULL,
        revision_id TEXT NOT NULL,
        rule_ids_json TEXT NOT NULL DEFAULT '[]',
        evidence_ids_json TEXT NOT NULL DEFAULT '[]',
        checks_json TEXT NOT NULL DEFAULT '{}',
        status TEXT NOT NULL DEFAULT 'released',
        digest TEXT,
        released_by TEXT NOT NULL,
        released_at TEXT NOT NULL,
        invalidated_at TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_evidence_releases_workflow "
    "ON evidence_releases(workflow_id, released_at)",
)


def ensure_evidence_expand(conn: sqlite3.Connection) -> None:
    for statement in _EVIDENCE_SCHEMA:
        conn.execute(statement)
    # v1.8x #226 additive columns on the #213 shadow tables.
    _add_column(conn, "candidate_versions", "revision_id TEXT")
    _add_column(conn, "candidate_versions",
                "artifacts_json TEXT NOT NULL DEFAULT '[]'")
    _add_column(conn, "acceptance_evidence", "release_id TEXT")
    _add_column(conn, "workflow_steps", "candidate_version_id TEXT")


def _hid(prefix: str, *parts: object) -> str:
    raw = "|".join(str(part or "") for part in parts)
    return prefix + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def shadow_candidate_version(conn: sqlite3.Connection, *,
                             workflow_id: str | None,
                             slice_id: str | None,
                             kind: str,
                             ref: str,
                             digest: str | None = None,
                             manifest_digest: str | None = None,
                             created_at: str,
                             created_by: str | None = None) -> str:
    """Register an immutable candidate reference; repeated refs are a no-op."""
    ensure_evidence_expand(conn)
    candidate_id = _hid("cand_", workflow_id, slice_id, kind, ref, digest,
                        manifest_digest)
    conn.execute(
        "INSERT OR IGNORE INTO candidate_versions "
        "(candidate_version_id, workflow_id, slice_id, kind, ref, digest, "
        "manifest_digest, created_at, created_by) VALUES (?,?,?,?,?,?,?,?,?)",
        (candidate_id, workflow_id, slice_id, kind, ref, digest,
         manifest_digest, created_at, created_by),
    )
    return candidate_id


def shadow_agent_evidence(conn: sqlite3.Connection, *,
                          task_id: str | None,
                          workflow_id: str | None,
                          slice_id: str | None,
                          payload: object,
                          submitted_at: str,
                          run_id: str | None = None,
                          attempt_id: str | None = None,
                          cycle_id: str | None = None,
                          loop_item_id: str | None = None,
                          candidate_version_id: str | None = None,
                          kind: str = "agent") -> str:
    ensure_evidence_expand(conn)
    evidence_id = _hid("aev_", workflow_id, slice_id, run_id, submitted_at,
                       json.dumps(payload, ensure_ascii=False, default=str))
    conn.execute(
        "INSERT OR IGNORE INTO agent_evidence "
        "(evidence_id, task_id, workflow_id, slice_id, cycle_id, loop_item_id, "
        "run_id, attempt_id, candidate_version_id, kind, payload_json, submitted_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (evidence_id, task_id, workflow_id, slice_id, cycle_id, loop_item_id,
         run_id, attempt_id, candidate_version_id, kind,
         json.dumps(payload, ensure_ascii=False, default=str), submitted_at),
    )
    return evidence_id


def shadow_acceptance_evidence(conn: sqlite3.Connection, *,
                               task_id: str | None,
                               workflow_id: str | None,
                               slice_id: str | None,
                               rule_id: str | None,
                               scope: str | None,
                               result: str,
                               verified_at: str,
                               verified_by: str = "engine",
                               run_id: str | None = None,
                               attempt_id: str | None = None,
                               cycle_id: str | None = None,
                               loop_item_id: str | None = None,
                               candidate_version_id: str | None = None,
                               source_evidence_ids: list | None = None,
                               details: object | None = None) -> str:
    ensure_evidence_expand(conn)
    evidence_id = _hid("acc_", workflow_id, slice_id, run_id, rule_id,
                       candidate_version_id or "", verified_at)
    conn.execute(
        "INSERT OR IGNORE INTO acceptance_evidence "
        "(evidence_id, task_id, workflow_id, slice_id, cycle_id, loop_item_id, "
        "run_id, attempt_id, candidate_version_id, rule_id, scope, result, "
        "source_evidence_ids_json, verified_by, verified_at, invalidated_at, "
        "details_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (evidence_id, task_id, workflow_id, slice_id, cycle_id, loop_item_id,
         run_id, attempt_id, candidate_version_id, rule_id, scope, result,
         json.dumps(source_evidence_ids or [], ensure_ascii=False),
         verified_by, verified_at, None,
         json.dumps(details or {}, ensure_ascii=False, default=str)),
    )
    return evidence_id
