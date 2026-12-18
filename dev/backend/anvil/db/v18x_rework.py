"""v1.8x expand: structured ReworkPacket persistence and Attempt provenance (#481).

Additive tables/columns only; ``SCHEMA_VERSION`` stays 5 so existing v5
databases open without an offline conversion. A rework packet records the
confirmed brief snapshot, acceptance gaps, deliverable/completeness gaps,
gating findings, evidence gaps, human feedback, round and target Slices; the
targets table links each affected physical Slice to the new work Attempt run.
"""
from __future__ import annotations

import sqlite3

from .constants import _add_column, _has_column, _set_setting, _setting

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


OBSERVABILITY_MARKER = "schema.v18x_rework_observability_v1"


def _ensure_obs_columns(conn: sqlite3.Connection) -> None:
    for table in ("workflow_slices", "workflow_steps"):
        if not _has_column(conn, table, "slice_id") \
                and not _has_column(conn, table, "step_id"):
            continue
        for column, ddl in (
            ("last_cause", "TEXT"),
            ("rework_round", "INTEGER NOT NULL DEFAULT 0"),
            ("ever_done", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if not _has_column(conn, table, column):
                _add_column(conn, table, f"{column} {ddl}")


def backfill_rework_observability(conn: sqlite3.Connection, *,
                                  force: bool = True) -> dict:
    """Idempotently backfill monotonic ``ever_done`` (#496).

    Only traceable facts are backfilled:
    * Slices whose current status is ``approved``/``skipped``;
    * Slices with an immutable ``decisions`` row recording ``approve`` in the
      same workflow execution.
    Untraceable legacy history stays ``ever_done=0`` (no inflation).
    """
    _ensure_obs_columns(conn)
    marker = _setting(conn, OBSERVABILITY_MARKER)
    if marker and not force:
        return {"skipped": True, "slices": 0, "steps": 0}
    counts = {"slices": 0, "steps": 0}
    for table, key in (("workflow_slices", "slice_id"),
                       ("workflow_steps", "step_id")):
        if not _has_column(conn, table, key):
            continue
        cur = conn.execute(
            f"UPDATE {table} SET ever_done=1 "
            "WHERE COALESCE(ever_done,0)=0 AND status IN ('approved','skipped')")
        counts["slices" if table == "workflow_slices" else "steps"] += int(
            cur.rowcount or 0)
        try:
            cur = conn.execute(
                f"UPDATE {table} SET ever_done=1 "
                "WHERE COALESCE(ever_done,0)=0 AND workflow_id IN ("
                "  SELECT id FROM workflows) AND EXISTS ("
                "  SELECT 1 FROM decisions d JOIN workflows w "
                "    ON w.id=d.workflow_id "
                f"  WHERE d.workflow_id={table}.workflow_id "
                f"    AND d.step_id={table}.{key} "
                "    AND d.decision='approve' "
                "    AND d.execution_no=COALESCE(w.execution_no,1))")
            counts["slices" if table == "workflow_slices" else "steps"] += int(
                cur.rowcount or 0)
        except sqlite3.OperationalError:
            pass
        if _has_column(conn, "events", "workflow_id") \
                and _has_column(conn, "events", "event_type"):
            try:
                cur = conn.execute(
                    f"UPDATE {table} SET ever_done=1 "
                    "WHERE COALESCE(ever_done,0)=0 AND EXISTS ("
                    "  SELECT 1 FROM events e JOIN workflows w "
                    "    ON w.id=e.workflow_id "
                    "  WHERE e.workflow_id=" + table + ".workflow_id "
                    "    AND e.event_type IN ('step.approved','step.skipped') "
                    + (f"    AND COALESCE(NULLIF(e.slice_id,''), e.step_id)={table}.{key} "
                       if _has_column(conn, "events", "slice_id")
                       else f"    AND e.step_id={table}.{key} ")
                    + "    AND COALESCE(e.execution_no, w.execution_no, 1)"
                      "=COALESCE(w.execution_no,1))")
                counts["slices" if table == "workflow_slices" else "steps"] += int(
                    cur.rowcount or 0)
            except sqlite3.OperationalError:
                pass
    if not marker:
        try:
            _set_setting(conn, OBSERVABILITY_MARKER, "1")
        except sqlite3.OperationalError:
            pass
    return {"skipped": False, **counts}


def ensure_rework_observability(conn: sqlite3.Connection) -> None:
    """Expand columns + one-time idempotent ``ever_done`` backfill (#496)."""
    _ensure_obs_columns(conn)
    if _setting(conn, OBSERVABILITY_MARKER) is not None:
        return
    backfill_rework_observability(conn, force=True)
