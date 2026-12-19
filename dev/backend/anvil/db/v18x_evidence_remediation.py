"""v1.8x expand: automatic evidence remediation state (#505).

Additive tables only; SCHEMA_VERSION stays unchanged. ``evidence_remediations``
records one single-flight remediation transaction per workflow + missing set
(lifecycle lock + lease/fence, round/status/events), and
``evidence_remediation_attempts`` records each per-Slice attempt for the
per-strategy/per-Slice attempt budget and restart-safe idempotent scans.
"""
from __future__ import annotations

import sqlite3

_EVIDENCE_REMEDIATION_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS evidence_remediations (
        remediation_id TEXT PRIMARY KEY,
        task_id TEXT NOT NULL,
        workflow_id TEXT NOT NULL,
        slice_id TEXT NOT NULL,
        missing_key TEXT NOT NULL,
        strategy TEXT NOT NULL DEFAULT 'evidence_remediation',
        status TEXT NOT NULL DEFAULT 'started',
        round INTEGER NOT NULL DEFAULT 0,
        attempt_count INTEGER NOT NULL DEFAULT 0,
        missing_json TEXT NOT NULL DEFAULT '[]',
        source_slice_ids_json TEXT NOT NULL DEFAULT '[]',
        target_slice_ids_json TEXT NOT NULL DEFAULT '[]',
        closure_slice_ids_json TEXT NOT NULL DEFAULT '[]',
        handoff_json TEXT NOT NULL DEFAULT '{}',
        previous_candidates_json TEXT NOT NULL DEFAULT '{}',
        attempt_runs_json TEXT NOT NULL DEFAULT '{}',
        fallback_origin TEXT,
        candidate_changed INTEGER NOT NULL DEFAULT 0,
        lease_id TEXT,
        fence_token INTEGER NOT NULL DEFAULT 0,
        next_at TEXT,
        last_error TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        completed_at TEXT,
        UNIQUE(workflow_id, missing_key)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_evidence_remediations_workflow "
    "ON evidence_remediations(workflow_id, status, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_evidence_remediations_slice "
    "ON evidence_remediations(workflow_id, slice_id, created_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS evidence_remediation_attempts (
        attempt_id TEXT PRIMARY KEY,
        remediation_id TEXT NOT NULL,
        task_id TEXT NOT NULL,
        workflow_id TEXT NOT NULL,
        slice_id TEXT NOT NULL,
        strategy TEXT NOT NULL DEFAULT 'evidence_remediation',
        attempt_no INTEGER NOT NULL,
        round INTEGER NOT NULL DEFAULT 0,
        run_id TEXT,
        status TEXT NOT NULL DEFAULT 'started',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_evidence_remediation_attempts_scope "
    "ON evidence_remediation_attempts(workflow_id, slice_id, strategy)",
    "CREATE INDEX IF NOT EXISTS idx_evidence_remediation_attempts_rem "
    "ON evidence_remediation_attempts(remediation_id, slice_id)",
)


def ensure_evidence_remediation_expand(conn: sqlite3.Connection) -> None:
    for statement in _EVIDENCE_REMEDIATION_SCHEMA:
        conn.execute(statement)
