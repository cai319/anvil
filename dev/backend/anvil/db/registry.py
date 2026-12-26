"""Single schema/migration registry for the SQLite state layer (#475).

The registry is the one place that declares schema creation and every ordered
migration. ``init_schema`` delegates to :data:`MIGRATION_REGISTRY`; every run is
idempotent, records per-migration state in ``schema_migrations``, and reports
pending/failed migrations for startup and upgrade diagnostics.

Phases follow expand-migrate-contract:

* ``bootstrap`` — base v5 schema creation and FTS/token baseline;
* ``expand`` — additive tables/columns/backfills (safe to rerun);
* ``migrate`` — aggregate backfills and verification/readiness steps;
* ``contract`` — destructive/removal steps; never run by default.

Existing built-in migrations keep their own idempotent guards and are declared
with ``skip_if_applied=False`` so legacy repair semantics (for example,
recreating a manually dropped index or ledger table on restart) are preserved.
Callers registering new migrations through :class:`MigrationRegistry` get
skip-once behavior by default.
"""
from __future__ import annotations

import hashlib
import inspect
import sqlite3
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from .bootstrap import apply_base_schema
from .constants import (
    SCHEMA_VERSION,
    SCHEMA_VERSION_KEY,
    TARGET_SCHEMA_VERSION,
    _setting,
)
from . import queries
from .migrations import (
    _migrate_deliverable_contract_v1,
    _ensure_notes_path_unique,
    _migrate_artifact_gate_v1,
    _migrate_background_jobs_v1,
    _migrate_brief_pin_v1,
    _migrate_blockage_gate_facts_v1,
    _migrate_draft_brief_version_v1,
    _migrate_channel_knowledge_harvest_v2,
    _migrate_channel_knowledge_v1,
    _migrate_check_ledger_v1,
    _migrate_claim_release_v1,
    _migrate_clarification_v1,
    _migrate_clarification_ledger_v1,
    _migrate_clarification_brief_deltas_v1,
    _migrate_clarification_question_lifecycle_v1,
    _migrate_clarification_question_lifecycle_v2,
    _migrate_clarification_scope_ack_v1,
    _migrate_context_handoff_v1,
    _migrate_run_autoheal_v1,
    _migrate_context_packet_v1,
    _migrate_context_packet_v2,
    _migrate_context_remediations_v1,
    _migrate_context_fit_step_overrides_v1,
    _migrate_context_fit_anomalies_v1,
    _migrate_context_return_v1,
    _migrate_context_return_v2,
    _migrate_context_return_v3,
    _migrate_context_stage_v1,
    _migrate_decision_rework_v1,
    _migrate_decision_verdicts_v1,
    _migrate_delegation_request_v1,
    _migrate_delegation_scope_v1,
    _migrate_dispatch_child_v1,
    _migrate_dispatch_notify_v1,
    _migrate_eval_digest_binding_v1,
    _migrate_eval_replay_cache_v1,
    _migrate_finding_evidence_v1,
    _migrate_finding_external_submit_v1,
    _migrate_human_todos_v1,
    _migrate_human_todos_source_v1,
    _migrate_inbox_cursor_cycle_v1,
    _migrate_issue_board_v1,
    _migrate_knowledge_completion_v1,
    _migrate_knowledge_completion_v2,
    _migrate_knowledge_hits_v1,
    _migrate_knowledge_quality_v1,
    _migrate_knowledge_repos_v1,
    _migrate_legacy_note_scopes,
    _migrate_lesson_consolidation_v1,
    _migrate_lesson_consolidation_shadow_v1,
    _migrate_lesson_identity_v1,
    _migrate_lesson_tokens_v1,
    _migrate_lessons_lifecycle_v1,
    _migrate_lessons_projection_v1,
    _migrate_lessons_retrieval_v1,
    _migrate_lobby_indexes_v1,
    _migrate_run_deliveries_v1,
    _migrate_mention_deliveries_v1,
    _migrate_mention_requests_v1,
    _migrate_notes_metadata,
    _migrate_notes_repo_ids_v2,
    _migrate_quality_reviews_v1,
    _migrate_repo_split_v1,
    _migrate_request_trace_v1,
    _migrate_retention_indexes_v1,
    _migrate_schema_v170,
    _migrate_schema_v171,
    _migrate_schema_v172,
    _migrate_role_evaluations_v1,
    _migrate_role_publish_v1,
    _migrate_role_publish_rollback_v1,
    _migrate_role_slice_context_v1,
    _migrate_role_snapshot_knowledge_v1,
    _migrate_rsi_observations_v1,
    _migrate_rsi_v150,
    _migrate_run_completion_policy_v1,
    _migrate_run_recovery_v1,
    _migrate_run_snapshot_pin_v1,
    _migrate_workflow_failure_note_v1,
    _migrate_workflow_snapshot_map_v1,
    _migrate_unpinned_legacy_v1,
    _migrate_runtime_canary_v162,
    _migrate_runtime_canary_v170,
    _migrate_sandbox_jobs_v160,
    _migrate_sandbox_v160,
    _migrate_slice_context_v1,
    _migrate_slice_context_v2,
    _migrate_slice_cycle_v1,
    _migrate_slice_cycle_v2,
    _migrate_slice_lock_v1,
    _migrate_slice_replan_v1,
    _migrate_slice_spec_v1,
    _migrate_stage_slot_v1,
    _migrate_subagent_hint_v1,
    _migrate_subagents_v1,
    _migrate_subagents_v2,
    _migrate_task_blockage_v1,
    _migrate_task_deliverables_v1,
    _migrate_task_knowledge_version_v1,
    _migrate_task_list_indexes_v1,
    _migrate_task_rework_v1,
    _migrate_task_starvation_v1,
    _migrate_task_workspace_v1,
    _migrate_wake_requests_v1,
    _migrate_wake_requests_v2,
    _migrate_work_queue_contract_v1,
    _reset_legacy_token_usage_once,
)

from .v18x_expand import backfill_execution_expand, ensure_execution_expand
from .v18x_context import ensure_context_expand
from .v18x_inbox import ensure_inbox_ack, ensure_inbox_expand
from .v18x_visibility import ensure_visibility_expand
from .v18x_revision import ensure_revision_expand
from .v18x_evidence import ensure_evidence_expand
from .v18x_rework import ensure_rework_expand, ensure_rework_observability
from .v18x_evidence_remediation import ensure_evidence_remediation_expand
from .v18x_split_plan import ensure_split_plan_expand
from .workflow_schedule import ensure_workflow_schedule
from .v18x_working_set import ensure_working_set_expand
from .v18x_sandbox import ensure_sandbox_expand
from .v18x_reply import ensure_reply_expand
from .v18x_deliverable_coords import ensure_deliverable_coords
from .v18x_event_coords import ensure_event_coords
from .fts import (
    _ensure_notes_fts,
    _rebuild_memory_fts_once,
    _rebuild_notes_fts_once,
)

PHASES: tuple[str, ...] = ("bootstrap", "expand", "migrate", "contract")
DEFAULT_PHASES: tuple[str, ...] = ("bootstrap", "expand", "migrate")
STATE_TABLE = "schema_migrations"


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def _migration_checksum(migration: "Migration") -> str:
    try:
        source = inspect.getsource(migration.apply)
    except (OSError, TypeError):
        source = migration.description or migration.id
    raw = (
        f"{migration.id}|{migration.phase}|{migration.version}|{source}"
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _readonly_uri(path: Path) -> str:
    resolved = path.expanduser().resolve()
    return "file:" + urllib.parse.quote(
        resolved.as_posix(), safe="/:") + "?mode=ro"


@dataclass(frozen=True)
class Migration:
    """One declared schema or migration step."""

    id: str
    apply: Callable[[sqlite3.Connection], Any]
    phase: str = "expand"
    version: int = SCHEMA_VERSION
    description: str = ""
    marker: str | None = None
    skip_if_applied: bool = True

    def __post_init__(self) -> None:
        if not self.id or not str(self.id).strip():
            raise ValueError("migration id must be non-empty")
        if self.phase not in PHASES:
            raise ValueError(
                f"unknown migration phase {self.phase!r}; expected one of "
                f"{', '.join(PHASES)}")
        if not callable(self.apply):
            raise TypeError("migration apply must be callable")


class MigrationRegistry:
    """Ordered, idempotent migration registry with persisted state."""

    def __init__(self, migrations: Iterable[Migration] | None = None):
        self._migrations: list[Migration] = []
        self._by_id: dict[str, Migration] = {}
        for migration in migrations or ():
            self.register(migration)

    @property
    def migrations(self) -> tuple[Migration, ...]:
        return tuple(self._migrations)

    @property
    def entries(self) -> tuple[Migration, ...]:
        return tuple(self._migrations)

    def __iter__(self):
        return iter(self._migrations)

    def __len__(self) -> int:
        return len(self._migrations)

    def ids(self) -> list[str]:
        return [migration.id for migration in self._migrations]

    def register(self, migration: Migration) -> None:
        if not isinstance(migration, Migration):
            raise TypeError("register expects a Migration instance")
        if migration.id in self._by_id:
            raise ValueError(f"duplicate migration id: {migration.id}")
        self._by_id[migration.id] = migration
        self._migrations.append(migration)

    def _ensure_state_table(self, conn: sqlite3.Connection) -> None:
        conn.execute(f"""
            CREATE TABLE IF NOT EXISTS {STATE_TABLE} (
                migration_id       TEXT PRIMARY KEY,
                sequence           INTEGER NOT NULL,
                version            INTEGER NOT NULL,
                phase              TEXT NOT NULL,
                checksum           TEXT NOT NULL,
                status             TEXT NOT NULL DEFAULT 'applied',
                attempts           INTEGER NOT NULL DEFAULT 0,
                first_applied_at   TEXT,
                last_applied_at    TEXT,
                last_error         TEXT
            )""")
        conn.commit()

    @staticmethod
    def _has_table(conn: sqlite3.Connection, table: str) -> bool:
        try:
            return conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                (table,)).fetchone() is not None
        except sqlite3.Error:
            return False

    @staticmethod
    def _any_tables(conn: sqlite3.Connection) -> bool:
        try:
            return conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' AND name<>? LIMIT 1",
                (STATE_TABLE,)).fetchone() is not None
        except sqlite3.Error:
            return False

    @staticmethod
    def _current_version(conn: sqlite3.Connection) -> int | None:
        if not MigrationRegistry._has_table(conn, "settings"):
            return None
        try:
            raw = _setting(conn, SCHEMA_VERSION_KEY)
        except sqlite3.Error:
            return None
        if raw is None:
            return None
        try:
            return int(str(raw).strip())
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _marker_set(conn: sqlite3.Connection, marker: str | None) -> bool:
        if not marker:
            return False
        try:
            return bool(_setting(conn, marker))
        except sqlite3.Error:
            return False

    @staticmethod
    def _state_rows(conn: sqlite3.Connection) -> dict[str, dict]:
        if not MigrationRegistry._has_table(conn, STATE_TABLE):
            return {}
        columns = (
            "migration_id", "sequence", "version", "phase", "checksum",
            "status", "attempts", "first_applied_at", "last_applied_at",
            "last_error",
        )
        try:
            rows = conn.execute(
                "SELECT migration_id, sequence, version, phase, checksum, "
                "status, attempts, first_applied_at, last_applied_at, "
                f"last_error FROM {STATE_TABLE}").fetchall()
        except sqlite3.Error:
            return {}
        result: dict[str, dict] = {}
        for row in rows:
            if isinstance(row, sqlite3.Row):
                data = {key: row[key] for key in columns}
            else:
                data = dict(zip(columns, row))
            result[str(data["migration_id"])] = data
        return result

    @staticmethod
    def _is_applied(conn: sqlite3.Connection, migration: Migration,
                    row: sqlite3.Row | None, checksum: str) -> bool:
        if row is not None and str(row["status"]) == "failed":
            return False
        if migration.marker is not None:
            return MigrationRegistry._marker_set(conn, migration.marker)
        return bool(
            row is not None
            and str(row["status"]) == "applied"
            and str(row["checksum"]) == checksum
        )

    @staticmethod
    def _rollback(conn: sqlite3.Connection) -> None:
        try:
            if conn.in_transaction:
                conn.rollback()
        except sqlite3.Error:
            pass

    def _record_applied(self, conn: sqlite3.Connection, migration: Migration,
                        checksum: str, *, sequence: int,
                        ran: bool) -> None:
        now = _utcnow()
        row = self._state_rows(conn).get(migration.id)
        attempts = int(row["attempts"] or 0) if row is not None else 0
        if ran:
            attempts += 1
        if row is None:
            conn.execute(
                f"INSERT INTO {STATE_TABLE} (migration_id, sequence, version, "
                "phase, checksum, status, attempts, first_applied_at, "
                "last_applied_at, last_error) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (migration.id, sequence, migration.version, migration.phase,
                 checksum, "applied", attempts, now, now, None))
        else:
            conn.execute(
                f"UPDATE {STATE_TABLE} SET sequence=?, version=?, phase=?, "
                "checksum=?, status='applied', attempts=?, "
                "first_applied_at=COALESCE(first_applied_at, ?), "
                "last_applied_at=?, last_error=NULL WHERE migration_id=?",
                (sequence, migration.version, migration.phase, checksum,
                 attempts, now, now, migration.id))
        conn.commit()

    def _record_failed(self, conn: sqlite3.Connection, migration: Migration,
                       checksum: str, *, sequence: int, error: BaseException,
                       row: sqlite3.Row | None) -> None:
        now = _utcnow()
        attempts = int(row["attempts"] or 0) if row is not None else 0
        message = f"{type(error).__name__}: {error}"
        try:
            if row is None:
                conn.execute(
                    f"INSERT INTO {STATE_TABLE} (migration_id, sequence, "
                    "version, phase, checksum, status, attempts, "
                    "first_applied_at, last_applied_at, last_error) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (migration.id, sequence, migration.version,
                     migration.phase, checksum, "failed", attempts + 1,
                     None, now, message))
            else:
                conn.execute(
                    f"UPDATE {STATE_TABLE} SET sequence=?, version=?, "
                    "phase=?, checksum=?, status='failed', attempts=?, "
                    "last_applied_at=?, last_error=? WHERE migration_id=?",
                    (sequence, migration.version, migration.phase, checksum,
                     attempts + 1, now, message, migration.id))
            conn.commit()
        except sqlite3.Error:
            self._rollback(conn)

    def apply(self, conn: sqlite3.Connection, *,
              phases: Iterable[str] | None = None) -> dict:
        """Execute the selected phases in declaration order and return state."""
        selected_phases = tuple(DEFAULT_PHASES if phases is None else phases)
        unknown = [phase for phase in selected_phases if phase not in PHASES]
        if unknown:
            raise ValueError(f"unknown migration phase(s): {', '.join(unknown)}")
        self._ensure_state_table(conn)
        rows = self._state_rows(conn)
        for sequence, migration in enumerate(self._migrations, 1):
            if migration.phase not in selected_phases:
                continue
            checksum = _migration_checksum(migration)
            row = rows.get(migration.id)
            if migration.skip_if_applied and self._is_applied(
                    conn, migration, row, checksum):
                if row is None or str(row["checksum"]) != checksum:
                    self._record_applied(
                        conn, migration, checksum, sequence=sequence, ran=False)
                continue
            started_tx = False
            if not conn.in_transaction:
                try:
                    # Acquire the write lock up front. A deferred BEGIN that
                    # reads and then writes can fail immediately with
                    # "database is locked" on lock upgrade instead of waiting
                    # on busy_timeout, which broke concurrent connect() /
                    # init_schema() runs.
                    conn.execute("BEGIN IMMEDIATE")
                    started_tx = True
                except sqlite3.OperationalError as exc:
                    if "within a transaction" not in str(exc).lower():
                        raise
                    started_tx = False
            try:
                if migration.skip_if_applied:
                    # Re-read under the write lock so a concurrent bootstrap
                    # that already applied this migration is observed.
                    row = self._state_rows(conn).get(migration.id)
                    if self._is_applied(conn, migration, row, checksum):
                        if row is None or str(row["checksum"]) != checksum:
                            self._record_applied(
                                conn, migration, checksum,
                                sequence=sequence, ran=False)
                        elif started_tx:
                            conn.commit()
                        continue
                migration.apply(conn)
            except BaseException as exc:
                self._rollback(conn)
                self._record_failed(
                    conn, migration, checksum, sequence=sequence,
                    error=exc, row=row)
                raise
            if (row is not None and str(row["status"]) == "applied"
                    and str(row["checksum"]) == checksum):
                # Built-ins re-run for repair semantics; do not churn the state
                # table when the migration was already recorded as applied.
                if started_tx:
                    conn.commit()
                continue
            self._record_applied(
                conn, migration, checksum, sequence=sequence, ran=True)
        return self.report(conn)

    run = apply

    def report(self, source: sqlite3.Connection | str | Path) -> dict:
        """Return a read-only schema/migration state report.

        ``source`` may be an open connection or a database path; paths are
        opened read-only and never created or mutated (legacy v4 databases can
        be inspected safely).
        """
        conn: sqlite3.Connection
        close = False
        path_missing = False
        if isinstance(source, sqlite3.Connection):
            conn = source
        else:
            path = Path(source).expanduser()
            if not path.exists():
                path_missing = True
                conn = sqlite3.connect(":memory:")
                close = True
            else:
                try:
                    conn = sqlite3.connect(
                        _readonly_uri(path), uri=True)
                    conn.row_factory = sqlite3.Row
                    conn.execute("PRAGMA query_only=ON")
                    close = True
                except sqlite3.Error:
                    conn = sqlite3.connect(":memory:")
                    close = True
                    path_missing = True
        try:
            if path_missing:
                current = None
                has_tables = False
                has_settings = False
                rows: dict[str, dict] = {}
            else:
                current = self._current_version(conn)
                has_tables = self._any_tables(conn)
                has_settings = self._has_table(conn, "settings")
                rows = self._state_rows(conn)
                if not has_settings:
                    current = None
            applied: list[str] = []
            pending: list[str] = []
            failed: list[dict] = []
            entries: list[dict] = []
            for sequence, migration in enumerate(self._migrations, 1):
                checksum = _migration_checksum(migration)
                row = rows.get(migration.id)
                marker_set = self._marker_set(conn, migration.marker)
                is_applied = self._is_applied(
                    conn, migration, row, checksum)
                row_failed = bool(
                    row is not None and str(row["status"]) == "failed")
                if row_failed:
                    failed.append({
                        "id": migration.id,
                        "phase": migration.phase,
                        "error": row["last_error"] if row is not None else "",
                    })
                elif is_applied:
                    applied.append(migration.id)
                else:
                    pending.append(migration.id)
                entries.append({
                    "id": migration.id,
                    "sequence": sequence,
                    "version": migration.version,
                    "phase": migration.phase,
                    "checksum": checksum,
                    "marker": migration.marker,
                    "marker_set": marker_set,
                    "status": (
                        "failed" if row_failed
                        else "applied" if is_applied else "pending"),
                    "attempts": int(row["attempts"] or 0) if row is not None else 0,
                    "first_applied_at": (
                        row["first_applied_at"] if row is not None else None),
                    "last_applied_at": (
                        row["last_applied_at"] if row is not None else None),
                    "last_error": (
                        row["last_error"] if row is not None else None),
                })
            if failed:
                state = "failed"
            elif has_settings and current is None:
                state = "requires_conversion"
            elif current is not None and current < TARGET_SCHEMA_VERSION:
                state = "requires_conversion"
            elif current is not None and current > SCHEMA_VERSION:
                state = "newer"
            elif pending:
                state = "pending"
            elif not has_tables and not applied:
                state = "missing" if path_missing else "pending"
            else:
                state = "up_to_date"
            conversion_required = bool(
                (has_settings and current is None)
                or (current is not None and current < TARGET_SCHEMA_VERSION))
            conversion_status = (
                "up-to-date" if state == "up_to_date"
                else "requires-1.8x-conversion" if state == "requires_conversion"
                else state)
            return {
                "state": state,
                "migration_state": state,
                "schema_version": SCHEMA_VERSION,
                "current_version": current,
                "database_schema_version": current,
                "target_version": TARGET_SCHEMA_VERSION,
                "conversion_required": conversion_required,
                "conversion_status": conversion_status,
                "applied": applied,
                "pending": pending,
                "failed": failed,
                "entries": entries,
                "total": len(self._migrations),
            }
        finally:
            if close:
                conn.close()


def _warn_missing_cycle_keys(conn: sqlite3.Connection) -> dict:
    """Resolve the sentinel through the module so startup spies see the call."""
    return queries.warn_missing_cycle_keys(conn)


MIGRATION_REGISTRY = MigrationRegistry([
    Migration(
        "schema.base", apply_base_schema, phase="bootstrap",
        marker=None, skip_if_applied=False,
        description="base v5 schema, FTS and legacy column bootstrap"),
    Migration('_ensure_notes_fts', _ensure_notes_fts, phase='bootstrap', marker=None, skip_if_applied=False, description='_ensure_notes_fts'),
    Migration('_rebuild_notes_fts_once', _rebuild_notes_fts_once, phase='bootstrap', marker=None, skip_if_applied=False, description='_rebuild_notes_fts_once'),
    Migration('_migrate_notes_metadata', _migrate_notes_metadata, phase='expand', marker='schema.notes_metadata_v1', skip_if_applied=False, description='_migrate_notes_metadata'),
    Migration('_migrate_legacy_note_scopes', _migrate_legacy_note_scopes, phase='expand', marker='schema.notes_metadata_v2', skip_if_applied=False, description='_migrate_legacy_note_scopes'),
    Migration('_ensure_notes_path_unique', _ensure_notes_path_unique, phase='bootstrap', marker=None, skip_if_applied=False, description='_ensure_notes_path_unique'),
    Migration('_rebuild_memory_fts_once', _rebuild_memory_fts_once, phase='bootstrap', marker=None, skip_if_applied=False, description='_rebuild_memory_fts_once'),
    Migration('_reset_legacy_token_usage_once', _reset_legacy_token_usage_once, phase='expand', marker='schema.token_usage_reset_v1', skip_if_applied=False, description='_reset_legacy_token_usage_once'),
    Migration('_migrate_channel_knowledge_v1', _migrate_channel_knowledge_v1, phase='expand', marker='schema.channel_knowledge_v1', skip_if_applied=False, description='_migrate_channel_knowledge_v1'),
    Migration('_migrate_channel_knowledge_harvest_v2', _migrate_channel_knowledge_harvest_v2, phase='expand', marker='schema.workspace_knowledge_harvest_v2', skip_if_applied=False, description='_migrate_channel_knowledge_harvest_v2'),
    Migration('_migrate_issue_board_v1', _migrate_issue_board_v1, phase='expand', marker='schema.issue_board_v1', skip_if_applied=False, description='_migrate_issue_board_v1'),
    Migration('_migrate_human_todos_v1', _migrate_human_todos_v1, phase='expand', marker='schema.human_todos_v1', skip_if_applied=False, description='_migrate_human_todos_v1'),
    Migration('_migrate_human_todos_source_v1', _migrate_human_todos_source_v1, phase='expand', marker='schema.human_todos_source_v1', skip_if_applied=False, description='_migrate_human_todos_source_v1'),
    Migration('_migrate_run_deliveries_v1', _migrate_run_deliveries_v1, phase='expand', marker='schema.run_deliveries_v1', skip_if_applied=False, description='_migrate_run_deliveries_v1'),
    Migration('_migrate_mention_deliveries_v1', _migrate_mention_deliveries_v1, phase='expand', marker='schema.mention_deliveries_v1', skip_if_applied=False, description='_migrate_mention_deliveries_v1'),
    Migration('_migrate_mention_requests_v1', _migrate_mention_requests_v1, phase='expand', marker='schema.mention_requests_v1', skip_if_applied=False, description='_migrate_mention_requests_v1'),
    Migration('_migrate_task_deliverables_v1', _migrate_task_deliverables_v1, phase='expand', marker='schema.task_deliverables_v1', skip_if_applied=False, description='_migrate_task_deliverables_v1'),
    Migration('_migrate_finding_external_submit_v1', _migrate_finding_external_submit_v1, phase='expand', marker='schema.finding_external_submit_v1', skip_if_applied=False, description='_migrate_finding_external_submit_v1'),
    Migration('_migrate_finding_evidence_v1', _migrate_finding_evidence_v1, phase='expand', marker='schema.finding_evidence_v1', skip_if_applied=False, description='_migrate_finding_evidence_v1'),
    Migration('_migrate_decision_rework_v1', _migrate_decision_rework_v1, phase='expand', marker='schema.decision_rework_v1', skip_if_applied=False, description='_migrate_decision_rework_v1'),
    Migration('_migrate_task_rework_v1', _migrate_task_rework_v1, phase='expand', marker='schema.task_rework_v1', skip_if_applied=False, description='_migrate_task_rework_v1'),
    Migration('_migrate_knowledge_hits_v1', _migrate_knowledge_hits_v1, phase='expand', marker='schema.knowledge_hits_v1', skip_if_applied=False, description='_migrate_knowledge_hits_v1'),
    Migration('_migrate_task_workspace_v1', _migrate_task_workspace_v1, phase='expand', marker='schema.task_workspace_v1', skip_if_applied=False, description='_migrate_task_workspace_v1'),
    Migration('_migrate_slice_context_v1', _migrate_slice_context_v1, phase='expand', marker='schema.slice_context_v1', skip_if_applied=False, description='_migrate_slice_context_v1'),
    Migration('_migrate_slice_context_v2', _migrate_slice_context_v2, phase='expand', marker='schema.slice_context_v2', skip_if_applied=False, description='_migrate_slice_context_v2'),
    Migration('_migrate_context_handoff_v1', _migrate_context_handoff_v1, phase='expand', marker='schema.context_handoff_v1', skip_if_applied=False, description='_migrate_context_handoff_v1'),
    Migration('_migrate_run_autoheal_v1', _migrate_run_autoheal_v1, phase='expand', marker='schema.run_autoheal_v1', skip_if_applied=False, description='_migrate_run_autoheal_v1'),
    Migration('_migrate_context_packet_v1', _migrate_context_packet_v1, phase='expand', marker='schema.context_packet_v1', skip_if_applied=False, description='_migrate_context_packet_v1'),
    Migration('_migrate_context_stage_v1', _migrate_context_stage_v1, phase='expand', marker='schema.context_stage_v1', skip_if_applied=False, description='_migrate_context_stage_v1'),
    Migration('_migrate_run_recovery_v1', _migrate_run_recovery_v1, phase='expand', marker='schema.run_recovery_v1', skip_if_applied=False, description='_migrate_run_recovery_v1'),
    Migration('_migrate_run_completion_policy_v1', _migrate_run_completion_policy_v1, phase='expand', marker='schema.run_completion_policy_v1', skip_if_applied=False, description='_migrate_run_completion_policy_v1'),
    Migration('_migrate_run_snapshot_pin_v1', _migrate_run_snapshot_pin_v1, phase='expand', marker='schema.run_snapshot_pin_v1', skip_if_applied=False, description='_migrate_run_snapshot_pin_v1'),
    Migration('_migrate_workflow_snapshot_map_v1', _migrate_workflow_snapshot_map_v1, phase='expand', marker='schema.workflow_snapshot_map_v1', skip_if_applied=False, description='_migrate_workflow_snapshot_map_v1'),
    Migration('_migrate_workflow_failure_note_v1', _migrate_workflow_failure_note_v1, phase='expand', marker='schema.workflow_failure_note_v1', skip_if_applied=False, description='_migrate_workflow_failure_note_v1'),
    Migration('_migrate_dispatch_child_v1', _migrate_dispatch_child_v1, phase='expand', marker='schema.dispatch_child_v1', skip_if_applied=False, description='_migrate_dispatch_child_v1'),
    Migration('_migrate_delegation_scope_v1', _migrate_delegation_scope_v1, phase='expand', marker='schema.delegation_scope_v1', skip_if_applied=False, description='_migrate_delegation_scope_v1'),
    Migration('_migrate_delegation_request_v1', _migrate_delegation_request_v1, phase='expand', marker='schema.delegation_request_v1', skip_if_applied=False, description='_migrate_delegation_request_v1'),
    Migration('_migrate_wake_requests_v1', _migrate_wake_requests_v1, phase='expand', marker='schema.wake_requests_v1', skip_if_applied=False, description='_migrate_wake_requests_v1'),
    Migration('_migrate_wake_requests_v2', _migrate_wake_requests_v2, phase='expand', marker='schema.wake_requests_v2', skip_if_applied=False, description='_migrate_wake_requests_v2'),
    Migration('_migrate_task_starvation_v1', _migrate_task_starvation_v1, phase='expand', marker='schema.task_starvation_v1', skip_if_applied=False, description='_migrate_task_starvation_v1'),
    Migration('_migrate_task_blockage_v1', _migrate_task_blockage_v1, phase='expand', marker='schema.task_blockage_v1', skip_if_applied=False, description='_migrate_task_blockage_v1'),
    Migration('_migrate_blockage_gate_facts_v1', _migrate_blockage_gate_facts_v1, phase='expand', marker='schema.blockage_gate_facts_v1', skip_if_applied=False, description='_migrate_blockage_gate_facts_v1'),
    Migration('_migrate_dispatch_notify_v1', _migrate_dispatch_notify_v1, phase='expand', marker='schema.dispatch_notify_v1', skip_if_applied=False, description='_migrate_dispatch_notify_v1'),
    Migration('_migrate_context_return_v1', _migrate_context_return_v1, phase='expand', marker='schema.context_return_v1', skip_if_applied=False, description='_migrate_context_return_v1'),
    Migration('_migrate_context_return_v2', _migrate_context_return_v2, phase='expand', marker='schema.context_return_v2', skip_if_applied=False, description='_migrate_context_return_v2'),
    Migration('_migrate_context_return_v3', _migrate_context_return_v3, phase='expand', marker='schema.context_return_v3', skip_if_applied=False, description='_migrate_context_return_v3'),
    Migration('_migrate_claim_release_v1', _migrate_claim_release_v1, phase='expand', marker='schema.claim_release_v1', skip_if_applied=False, description='_migrate_claim_release_v1'),
    Migration('_migrate_subagents_v1', _migrate_subagents_v1, phase='expand', marker='schema.subagents_v1', skip_if_applied=False, description='_migrate_subagents_v1'),
    Migration('_migrate_subagents_v2', _migrate_subagents_v2, phase='expand', marker='schema.subagents_v2', skip_if_applied=False, description='_migrate_subagents_v2'),
    Migration('_migrate_subagent_hint_v1', _migrate_subagent_hint_v1, phase='expand', marker='schema.subagent_hint_v1', skip_if_applied=False, description='_migrate_subagent_hint_v1'),
    Migration('_migrate_knowledge_repos_v1', _migrate_knowledge_repos_v1, phase='expand', marker='schema.knowledge_repos_v1', skip_if_applied=False, description='_migrate_knowledge_repos_v1'),
    Migration('_migrate_notes_repo_ids_v2', _migrate_notes_repo_ids_v2, phase='expand', marker='schema.notes_repo_id_v2', skip_if_applied=False, description='_migrate_notes_repo_ids_v2'),
    Migration('_migrate_knowledge_quality_v1', _migrate_knowledge_quality_v1, phase='expand', marker='schema.knowledge_quality_v1', skip_if_applied=False, description='_migrate_knowledge_quality_v1'),
    Migration('_migrate_task_knowledge_version_v1', _migrate_task_knowledge_version_v1, phase='expand', marker='schema.task_knowledge_version_v1', skip_if_applied=False, description='_migrate_task_knowledge_version_v1'),
    Migration('_migrate_repo_split_v1', _migrate_repo_split_v1, phase='expand', marker='schema.repo_split_v1', skip_if_applied=False, description='_migrate_repo_split_v1'),
    Migration('_migrate_knowledge_completion_v1', _migrate_knowledge_completion_v1, phase='expand', marker='schema.knowledge_completion_v1', skip_if_applied=False, description='_migrate_knowledge_completion_v1'),
    Migration('_migrate_knowledge_completion_v2', _migrate_knowledge_completion_v2, phase='expand', marker='schema.knowledge_completion_v2', skip_if_applied=False, description='_migrate_knowledge_completion_v2'),
    Migration('_migrate_lessons_lifecycle_v1', _migrate_lessons_lifecycle_v1, phase='expand', marker='schema.lessons_lifecycle_v1', skip_if_applied=False, description='_migrate_lessons_lifecycle_v1'),
    Migration('_migrate_lessons_projection_v1', _migrate_lessons_projection_v1, phase='expand', marker='schema.lessons_projection_v1', skip_if_applied=False, description='_migrate_lessons_projection_v1'),
    Migration('_migrate_lessons_retrieval_v1', _migrate_lessons_retrieval_v1, phase='expand', marker='schema.lessons_retrieval_v1', skip_if_applied=False, description='_migrate_lessons_retrieval_v1'),
    Migration('_migrate_rsi_v150', _migrate_rsi_v150, phase='expand', marker=None, skip_if_applied=False, description='_migrate_rsi_v150'),
    Migration('_migrate_rsi_observations_v1', _migrate_rsi_observations_v1, phase='expand', marker='schema.rsi_observations_v1', skip_if_applied=False, description='_migrate_rsi_observations_v1'),
    Migration('_migrate_role_evaluations_v1', _migrate_role_evaluations_v1, phase='expand', marker='schema.role_evaluations_v1', skip_if_applied=False, description='_migrate_role_evaluations_v1'),
    Migration('_migrate_role_publish_v1', _migrate_role_publish_v1, phase='expand', marker='schema.role_publish_v1', skip_if_applied=False, description='_migrate_role_publish_v1'),
    Migration('_migrate_role_publish_rollback_v1', _migrate_role_publish_rollback_v1, phase='expand', marker='schema.role_publish_rollback_v1', skip_if_applied=False, description='_migrate_role_publish_rollback_v1'),
    Migration('_migrate_role_snapshot_knowledge_v1', _migrate_role_snapshot_knowledge_v1, phase='expand', marker='schema.role_snapshot_knowledge_v1', skip_if_applied=False, description='_migrate_role_snapshot_knowledge_v1'),
    Migration('_migrate_eval_digest_binding_v1', _migrate_eval_digest_binding_v1, phase='expand', marker='schema.eval_digest_binding_v1', skip_if_applied=False, description='_migrate_eval_digest_binding_v1'),
    Migration('_migrate_eval_replay_cache_v1', _migrate_eval_replay_cache_v1, phase='expand', marker='schema.eval_replay_cache_v1', skip_if_applied=False, description='_migrate_eval_replay_cache_v1'),
    Migration('_migrate_context_remediations_v1', _migrate_context_remediations_v1, phase='expand', marker='schema.context_remediations_v1', skip_if_applied=False, description='_migrate_context_remediations_v1'),
    Migration('_migrate_context_fit_step_overrides_v1', _migrate_context_fit_step_overrides_v1, phase='expand', marker='schema.context_fit_step_overrides_v1', skip_if_applied=False, description='_migrate_context_fit_step_overrides_v1'),
    Migration('_migrate_context_fit_anomalies_v1', _migrate_context_fit_anomalies_v1, phase='expand', marker='schema.context_fit_anomalies_v1', skip_if_applied=False, description='_migrate_context_fit_anomalies_v1'),
    Migration('_migrate_unpinned_legacy_v1', _migrate_unpinned_legacy_v1, phase='expand', marker='schema.unpinned_legacy_v1', skip_if_applied=False, description='_migrate_unpinned_legacy_v1'),
    Migration('_migrate_clarification_v1', _migrate_clarification_v1, phase='expand', marker=None, skip_if_applied=False, description='_migrate_clarification_v1'),
    Migration('_migrate_clarification_ledger_v1', _migrate_clarification_ledger_v1, phase='expand', marker=None, skip_if_applied=False, description='_migrate_clarification_ledger_v1'),
    Migration('_migrate_clarification_brief_deltas_v1', _migrate_clarification_brief_deltas_v1, phase='expand', marker=None, skip_if_applied=False, description='_migrate_clarification_brief_deltas_v1'),
    Migration('_migrate_clarification_question_lifecycle_v1', _migrate_clarification_question_lifecycle_v1, phase='expand', marker='schema.clarification_question_lifecycle_v1', skip_if_applied=False, description='_migrate_clarification_question_lifecycle_v1'),
    Migration('_migrate_clarification_question_lifecycle_v2', _migrate_clarification_question_lifecycle_v2, phase='expand', marker='schema.clarification_question_lifecycle_v2', skip_if_applied=False, description='_migrate_clarification_question_lifecycle_v2'),
    Migration('_migrate_clarification_scope_ack_v1', _migrate_clarification_scope_ack_v1, phase='expand', marker=None, skip_if_applied=False, description='_migrate_clarification_scope_ack_v1'),
    Migration('_migrate_lobby_indexes_v1', _migrate_lobby_indexes_v1, phase='expand', marker=None, skip_if_applied=False, description='_migrate_lobby_indexes_v1'),
    Migration('_migrate_task_list_indexes_v1', _migrate_task_list_indexes_v1, phase='expand', marker=None, skip_if_applied=False, description='_migrate_task_list_indexes_v1'),
    Migration('_migrate_retention_indexes_v1', _migrate_retention_indexes_v1, phase='expand', marker=None, skip_if_applied=False, description='_migrate_retention_indexes_v1'),
    Migration('_migrate_request_trace_v1', _migrate_request_trace_v1, phase='expand', marker='schema.request_trace_v1', skip_if_applied=False, description='_migrate_request_trace_v1'),
    Migration('_migrate_background_jobs_v1', _migrate_background_jobs_v1, phase='expand', marker=None, skip_if_applied=False, description='_migrate_background_jobs_v1'),
    Migration('_migrate_work_queue_contract_v1', _migrate_work_queue_contract_v1, phase='expand', marker='schema.work_queue_contract_v1', skip_if_applied=False, description='_migrate_work_queue_contract_v1'),
    Migration('_migrate_sandbox_v160', _migrate_sandbox_v160, phase='expand', marker=None, skip_if_applied=False, description='_migrate_sandbox_v160'),
    Migration('_migrate_sandbox_jobs_v160', _migrate_sandbox_jobs_v160, phase='expand', marker=None, skip_if_applied=False, description='_migrate_sandbox_jobs_v160'),
    Migration('_migrate_slice_spec_v1', _migrate_slice_spec_v1, phase='expand', marker='schema.slice_spec_v1', skip_if_applied=False, description='_migrate_slice_spec_v1'),
    Migration('_migrate_slice_lock_v1', _migrate_slice_lock_v1, phase='expand', marker='schema.slice_lock_v1', skip_if_applied=False, description='_migrate_slice_lock_v1'),
    Migration('_migrate_slice_replan_v1', _migrate_slice_replan_v1, phase='expand', marker='schema.slice_replan_v1', skip_if_applied=False, description='_migrate_slice_replan_v1'),
    Migration('_migrate_decision_verdicts_v1', _migrate_decision_verdicts_v1, phase='expand', marker='schema.decision_verdicts_v1', skip_if_applied=False, description='_migrate_decision_verdicts_v1'),
    Migration('_migrate_context_packet_v2', _migrate_context_packet_v2, phase='expand', marker='schema.context_packet_v2', skip_if_applied=False, description='_migrate_context_packet_v2'),
    Migration('_migrate_stage_slot_v1', _migrate_stage_slot_v1, phase='expand', marker='schema.stage_slot_v1', skip_if_applied=False, description='_migrate_stage_slot_v1'),
    Migration('_migrate_slice_cycle_v1', _migrate_slice_cycle_v1, phase='expand', marker=None, skip_if_applied=False, description='_migrate_slice_cycle_v1'),
    Migration('_migrate_role_slice_context_v1', _migrate_role_slice_context_v1, phase='expand', marker='schema.role_slice_context_v1', skip_if_applied=False, description='_migrate_role_slice_context_v1'),
    Migration('_migrate_slice_cycle_v2', _migrate_slice_cycle_v2, phase='expand', marker=None, skip_if_applied=False, description='_migrate_slice_cycle_v2'),
    Migration('_migrate_check_ledger_v1', _migrate_check_ledger_v1, phase='expand', marker='schema.check_ledger_v1', skip_if_applied=False, description='_migrate_check_ledger_v1'),
    Migration('_migrate_runtime_canary_v162', _migrate_runtime_canary_v162, phase='expand', marker='schema.runtime_canary_v162', skip_if_applied=False, description='_migrate_runtime_canary_v162'),
    Migration('_migrate_runtime_canary_v170', _migrate_runtime_canary_v170, phase='expand', marker='schema.runtime_canary_v170', skip_if_applied=False, description='_migrate_runtime_canary_v170'),
    Migration('_migrate_artifact_gate_v1', _migrate_artifact_gate_v1, phase='expand', marker='schema.artifact_gate_v1', skip_if_applied=False, description='_migrate_artifact_gate_v1'),
    Migration('_migrate_deliverable_contract_v1', _migrate_deliverable_contract_v1, phase='expand', marker='schema.deliverable_contract_v1', skip_if_applied=False, description='_migrate_deliverable_contract_v1'),
    Migration('_migrate_schema_v170', _migrate_schema_v170, phase='migrate', marker='schema.v170', skip_if_applied=False, description='_migrate_schema_v170'),
    Migration('_migrate_schema_v171', _migrate_schema_v171, phase='migrate', marker='schema.v171', skip_if_applied=False, description='_migrate_schema_v171'),
    Migration('_migrate_inbox_cursor_cycle_v1', _migrate_inbox_cursor_cycle_v1, phase='expand', marker=None, skip_if_applied=False, description='_migrate_inbox_cursor_cycle_v1'),
    Migration('_migrate_schema_v172', _migrate_schema_v172, phase='migrate', marker='schema.v172', skip_if_applied=False, description='_migrate_schema_v172'),
    Migration('_migrate_brief_pin_v1', _migrate_brief_pin_v1, phase='expand', marker='schema.brief_pin_v1', skip_if_applied=False, description='_migrate_brief_pin_v1'),
    Migration('_migrate_draft_brief_version_v1', _migrate_draft_brief_version_v1, phase='expand', marker='schema.draft_brief_version_v1', skip_if_applied=False, description='_migrate_draft_brief_version_v1'),
    Migration('_migrate_lesson_identity_v1', _migrate_lesson_identity_v1, phase='expand', marker='schema.lesson_identity_v1', skip_if_applied=False, description='_migrate_lesson_identity_v1'),
    Migration('_migrate_lesson_tokens_v1', _migrate_lesson_tokens_v1, phase='expand', marker='schema.lesson_tokens_v1', skip_if_applied=False, description='_migrate_lesson_tokens_v1'),
    Migration('_migrate_lesson_consolidation_v1', _migrate_lesson_consolidation_v1, phase='expand', marker='schema.lesson_consolidation_v1', skip_if_applied=False, description='_migrate_lesson_consolidation_v1'),
    Migration('_migrate_lesson_consolidation_shadow_v1', _migrate_lesson_consolidation_shadow_v1, phase='expand', marker='schema.lesson_consolidation_shadow_v1', skip_if_applied=False, description='_migrate_lesson_consolidation_shadow_v1'),
    Migration('ensure_execution_expand', ensure_execution_expand, phase='expand', marker=None, skip_if_applied=False, description='ensure_execution_expand'),
    Migration('backfill_execution_expand', backfill_execution_expand, phase='expand', marker='schema.v18x_execution_backfill_v1', skip_if_applied=False, description='backfill_execution_expand'),
    Migration('ensure_context_expand', ensure_context_expand, phase='expand', marker=None, skip_if_applied=False, description='ensure_context_expand'),
    Migration('ensure_inbox_expand', ensure_inbox_expand, phase='expand', marker=None, skip_if_applied=False, description='ensure_inbox_expand'),
    Migration('ensure_inbox_ack', ensure_inbox_ack, phase='expand', marker=None, skip_if_applied=False, description='ensure_inbox_ack'),
    Migration('ensure_visibility_expand', ensure_visibility_expand, phase='expand', marker='schema.visibility_v1', skip_if_applied=False, description='ensure_visibility_expand'),
    Migration('ensure_revision_expand', ensure_revision_expand, phase='expand', marker=None, skip_if_applied=False, description='ensure_revision_expand'),
    Migration('ensure_evidence_expand', ensure_evidence_expand, phase='expand', marker=None, skip_if_applied=False, description='ensure_evidence_expand'),
    Migration('ensure_rework_expand', ensure_rework_expand, phase='expand', marker=None, skip_if_applied=False, description='ensure_rework_expand'),
    Migration('ensure_evidence_remediation_expand', ensure_evidence_remediation_expand, phase='expand', marker=None, skip_if_applied=False, description='ensure_evidence_remediation_expand'),
    Migration('ensure_split_plan_expand', ensure_split_plan_expand, phase='expand', marker=None, skip_if_applied=False, description='ensure_split_plan_expand'),
    Migration("ensure_workflow_schedule", ensure_workflow_schedule,
              phase="expand", marker=None, skip_if_applied=False,
              description="Workflow dispatch invalidation tokens"),
    Migration('ensure_working_set_expand', ensure_working_set_expand, phase='expand', marker=None, skip_if_applied=False, description='ensure_working_set_expand'),
    Migration('ensure_deliverable_coords', ensure_deliverable_coords, phase='expand', marker=None, skip_if_applied=False, description='ensure_deliverable_coords'),
    Migration('ensure_sandbox_expand', ensure_sandbox_expand, phase='expand', marker=None, skip_if_applied=False, description='ensure_sandbox_expand'),
    Migration('ensure_reply_expand', ensure_reply_expand, phase='expand', marker=None, skip_if_applied=False, description='ensure_reply_expand'),
    Migration('ensure_event_coords', ensure_event_coords, phase='expand', marker=None, skip_if_applied=False, description='ensure_event_coords'),
    Migration('ensure_rework_observability', ensure_rework_observability, phase='expand', marker='schema.v18x_rework_observability_v1', skip_if_applied=False, description='ensure_rework_observability'),
    Migration(
        "queries.warn_missing_cycle_keys", _warn_missing_cycle_keys,
        phase="migrate", marker=None, skip_if_applied=False,
        description="startup sentinel for legacy slice-to-cycle key drift"),
    Migration(
        "_migrate_quality_reviews_v1", _migrate_quality_reviews_v1,
        phase="expand", marker="schema.quality_reviews_v1", skip_if_applied=False,
        description="Task review decisions, workflow links and review history"),
])
SCHEMA_REGISTRY = MIGRATION_REGISTRY
REGISTRY = MIGRATION_REGISTRY


def get_registry() -> MigrationRegistry:
    return MIGRATION_REGISTRY


def apply_migrations(conn: sqlite3.Connection, *,
                     phases: Iterable[str] | None = None) -> dict:
    return MIGRATION_REGISTRY.apply(conn, phases=phases)


apply_all = apply_migrations


def migration_report(
        source: sqlite3.Connection | str | Path) -> dict:
    return MIGRATION_REGISTRY.report(source)


def migration_state(source: sqlite3.Connection | str | Path) -> str:
    return migration_report(source)["state"]


def migration_status(source: sqlite3.Connection | str | Path) -> dict:
    return migration_report(source)


def pending_migrations(source: sqlite3.Connection | str | Path) -> list[str]:
    return migration_report(source)["pending"]


def applied_migrations(source: sqlite3.Connection | str | Path) -> list[str]:
    return migration_report(source)["applied"]
