"""v1.8x expand: structured ReworkPacket persistence and Attempt provenance (#481).

Additive tables/columns only; ``SCHEMA_VERSION`` stays 5 so existing v5
databases open without an offline conversion. A rework packet records the
confirmed brief snapshot, acceptance gaps, deliverable/completeness gaps,
gating findings, evidence gaps, human feedback, round and target Slices; the
targets table links each affected physical Slice to the new work Attempt run.
"""
from __future__ import annotations

import sqlite3

from .constants import _add_column

_REWORK_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS rework_packets (
        packet_id TEXT PRIMARY KEY,
        task_id TEXT NOT NULL,
        workflow_id TEXT,
        round INTEGER NOT NULL DEFAULT 1,
        brief_version INTEGER,
        brief_digest TEXT,
        acceptance_json TEXT NOT NULL DEFAULT '[]',
        unmet_acceptance_json TEXT NOT NULL DEFAULT '[]',
        deliverables_json TEXT NOT NULL DEFAULT '{}',
        gating_findings_json TEXT NOT NULL DEFAULT '[]',
        evidence_gaps_json TEXT NOT NULL DEFAULT '[]',
        human_feedback TEXT NOT NULL DEFAULT '',
        target_slices_json TEXT NOT NULL DEFAULT '[]',
        required_evidence_json TEXT NOT NULL DEFAULT '[]',
        routing_json TEXT NOT NULL DEFAULT '{}',
        selection TEXT,
        fallback INTEGER NOT NULL DEFAULT 0,
        escalated INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'open',
        created_by TEXT,
        created_at TEXT NOT NULL,
        verified_at TEXT,
        verified_candidate_version_id TEXT,
        verified_release_id TEXT,
        resolved_at TEXT,
        resolved_by TEXT,
        superseded_by TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_rework_packets_task "
    "ON rework_packets(task_id, round DESC, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_rework_packets_workflow "
    "ON rework_packets(workflow_id, status, created_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS rework_packet_targets (
        id TEXT PRIMARY KEY,
        packet_id TEXT NOT NULL,
        task_id TEXT NOT NULL,
        workflow_id TEXT,
        slice_id TEXT NOT NULL,
        step_id TEXT,
        title TEXT,
        role_slug TEXT,
        cycle_id TEXT,
        cycle_key TEXT,
        loop_item_id TEXT,
        logical_step_id TEXT,
        depends_on_json TEXT NOT NULL DEFAULT '[]',
        selection TEXT,
        matched_by_json TEXT NOT NULL DEFAULT '[]',
        required_evidence_json TEXT NOT NULL DEFAULT '[]',
        previous_run_id TEXT,
        attempt_run_id TEXT,
        status TEXT NOT NULL DEFAULT 'pending',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_rework_targets_packet "
    "ON rework_packet_targets(packet_id, slice_id)",
    "CREATE INDEX IF NOT EXISTS idx_rework_targets_slice "
    "ON rework_packet_targets(workflow_id, slice_id, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_rework_targets_attempt "
    "ON rework_packet_targets(attempt_run_id)",
)


def ensure_rework_expand(conn: sqlite3.Connection) -> None:
    for statement in _REWORK_SCHEMA:
        conn.execute(statement)
    _add_column(conn, "runs", "rework_packet_id TEXT")
    _add_column(conn, "runs", "requested_session_mode TEXT")
