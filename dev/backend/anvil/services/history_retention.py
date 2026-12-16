"""History retention and orphan cleanup (#452).

The deep module owns two idempotent operations:

* :func:`prune` — delete expired history rows (``events``, ``audit``,
  ``leases``, ``lesson_retrieval_events``, terminal ``run_deliveries`` and
  terminal ``background_jobs``), reclaim terminal-run LangGraph
  checkpoints/writes, remove expired/orphan task workspaces, run homes, role
  logs, sandbox remnants and backups, then run SQLite space maintenance.
* :func:`cleanup_orphans` — remove only orphaned artifacts (no retention-age
  dependency) and is called once at startup.

Protected semantics:

* ADR-0020: lesson consolidation decision/rollback audit rows and their
  mirrored events are never pruned; ``lessons`` rows are never touched.
* Active task facts (non-terminal tasks and their active workflows/runs) and
  fresh rows/homes are never pruned.
* ADR-0021: published snapshot storage (``.anvil/space-versions`` /
  ``.anvil/space-cas`` and ``role_versions``) is never touched; only the
  disposable per-run materialized home is cleaned.
* Busy/active context slots and active runs are skipped by workspace, home,
  log, sandbox and checkpoint cleanup.
* Queued/delivering ``run_deliveries`` rows and queued/running
  ``background_jobs`` rows are never touched by retention.
* Documented exception to the append-only guardrail: ``prune`` is the sole
  runtime deleter of expired ``events``/``audit``/``leases`` (see
  ``dev/architecture-guardrails.md``). ``HISTORY_RETENTION_ENABLED=0``
  (rollback flag) disables both prune and startup orphan cleanup.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

from .. import config, run_status
from . import task_paths
from ..util import now_utc, parse_utc

logger = logging.getLogger("anvil.services.history_retention")

# Audit actions required by domain invariants. In particular ADR-0020 rollback
# reads the append-only ``lesson.consolidation`` supersede payload/created_at,
# and task deletion leaves a ``delete`` tombstone; snapshot GC/publish and
# sandbox approval decisions are destructive/HITL evidence.
PROTECTED_AUDIT_ACTIONS: tuple[str, ...] = (
    "lesson.consolidation",
    "delete",
    "cancel",
    "close_after_termination",
    "reopen",
    "role.publish",
    "role.rollback",
    "role.snapshot_gc",
    "knowledge.approve",
    "knowledge.clean.apply",
    "sandbox.job.approved",
    "sandbox.job.rejected",
)
PROTECTED_EVENT_TYPES: tuple[str, ...] = tuple(
    f"audit.{action}" for action in PROTECTED_AUDIT_ACTIONS)

_ACTIVE_TASK_STATUSES = ("todo", "in_progress", "in_review")
_TERMINAL_TASK_STATUSES = ("done", "closed")
_GRAPH_TABLES = ("checkpoints", "writes", "checkpoint_blobs")
_DELETE_CHUNK = 500
_INCREMENTAL_VACUUM_PAGES = 4096
_GRAPH_DB_PATHS: dict[str, str] = {}


def _db_path_key(path: str | None) -> str:
    if not path:
        return ""
    if path == ":memory:":
        return path
    try:
        return str(Path(path).resolve())
    except OSError:
        return str(path)


def register_graph_db_path(
    db_path: str | None, graph_db_path: str | None
) -> None:
    """Remember the app's graph DB for conn-only paths such as task deletion."""
    if db_path and db_path != ":memory:" and graph_db_path:
        _GRAPH_DB_PATHS[_db_path_key(db_path)] = str(graph_db_path)


def _as_utc(value: object) -> datetime:
    if value is None:
        return now_utc()
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    parsed = parse_utc(str(value))
    return parsed if parsed is not None else now_utc()


def _db_file_path(conn: sqlite3.Connection) -> str | None:
    try:
        for row in conn.execute("PRAGMA database_list"):
            try:
                name, path = row[1], row[2]
            except (IndexError, TypeError):
                name, path = row["name"], row["file"]
            if name == "main" and path:
                return str(path)
    except sqlite3.Error:
        return None
    return None


def _conn_file_path(conn: sqlite3.Connection) -> str | None:
    """Main database path from a sqlite3 connection's PRAGMA database_list."""
    return _db_file_path(conn)


def _checkpointer_path(checkpointer) -> str | None:
    conn = getattr(checkpointer, "conn", None)
    if conn is None:
        return None
    try:
        for row in conn.execute("PRAGMA database_list"):
            try:
                name, path = row[1], row[2]
            except (IndexError, TypeError):
                name, path = row["name"], row["file"]
            if name == "main" and path and path != ":memory:":
                return str(path)
    except (sqlite3.Error, AttributeError):
        return None
    return None


def resolve_graph_db_path(
    db_path: str | None = None,
    *,
    checkpointer=None,
    graph_db_path: str | None = None,
) -> str | None:
    """Resolve the independent LangGraph checkpoint database path."""
    if graph_db_path:
        return str(graph_db_path)
    explicit = _checkpointer_path(checkpointer)
    if explicit:
        return explicit
    if db_path:
        registered = _GRAPH_DB_PATHS.get(_db_path_key(db_path))
        if registered:
            return registered
    if not db_path:
        return None
    if db_path == ":memory:":
        return None
    try:
        if Path(db_path).resolve() == Path(config.SQLITE_PATH).resolve():
            return str(config.GRAPH_DB_PATH)
    except OSError:
        pass
    path = Path(db_path)
    return str(path.with_name(path.stem + "-graph.db"))


def _conn_graph_db_path(conn: sqlite3.Connection) -> str | None:
    db_path = _db_file_path(conn)
    candidate = resolve_graph_db_path(db_path)
    if candidate and Path(candidate).is_file():
        return candidate
    if db_path:
        # tests/graph fixtures use a sibling ``graph.db``; only fall back when
        # the conventionally derived path does not exist.
        for fallback in (Path(db_path).with_name("graph.db"),):
            if fallback.is_file():
                return str(fallback)
    return candidate


@dataclass
class RetentionPolicy:
    events_days: int = 90
    audit_days: int = 180
    leases_days: int = 30
    lesson_retrieval_days: int = 30
    deliveries_days: int = 30
    background_jobs_days: int = 30
    checkpoints_days: int = 30
    workspaces_days: int = 30
    run_homes_hours: int = 24
    role_logs_days: int = 30
    backups_days: int = 7
    sandbox_jobs_days: int = 180
    sandbox_instances_days: int = 7
    vacuum_enabled: bool = True
    analyze_enabled: bool = True
    protected_audit_actions: tuple[str, ...] = field(
        default_factory=lambda: PROTECTED_AUDIT_ACTIONS)

    @classmethod
    def from_config(cls) -> "RetentionPolicy":
        return cls(
            events_days=max(0, int(config.HISTORY_EVENT_RETENTION_DAYS)),
            audit_days=max(0, int(config.HISTORY_AUDIT_RETENTION_DAYS)),
            leases_days=max(0, int(config.HISTORY_LEASE_RETENTION_DAYS)),
            lesson_retrieval_days=max(
                0, int(config.LESSON_RETRIEVAL_EVENT_RETENTION_DAYS)),
            deliveries_days=max(
                0, int(config.HISTORY_DELIVERY_RETENTION_DAYS)),
            background_jobs_days=max(
                0, int(config.HISTORY_BACKGROUND_JOB_RETENTION_DAYS)),
            checkpoints_days=max(
                0, int(config.RUN_CHECKPOINT_RETENTION_DAYS)),
            workspaces_days=max(0, int(config.TASK_WORKSPACE_RETENTION_DAYS)),
            run_homes_hours=max(
                0, int(config.ROLE_RUN_HOME_RETENTION_HOURS)),
            role_logs_days=max(0, int(config.ROLE_LOG_RETENTION_DAYS)),
            backups_days=max(0, int(config.BACKUP_KEEP_DAYS)),
            sandbox_jobs_days=max(
                0, int(config.SANDBOX_JOB_RETENTION_DAYS)),
            sandbox_instances_days=max(
                0, int(config.SANDBOX_INSTANCE_RETENTION_DAYS)),
            vacuum_enabled=bool(config.HISTORY_RETENTION_VACUUM_ENABLED),
            analyze_enabled=bool(config.HISTORY_RETENTION_ANALYZE_ENABLED),
            protected_audit_actions=PROTECTED_AUDIT_ACTIONS,
        )


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    try:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table,)).fetchone() is not None
    except sqlite3.Error:
        return False


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def _blank_result(now_dt: datetime) -> dict:
    return {
        "now": now_dt.isoformat(),
        "events": 0,
        "audit": 0,
        "leases": 0,
        "lesson_retrieval_events": 0,
        "run_deliveries": 0,
        "background_jobs": 0,
        "checkpoints": 0,
        "writes": 0,
        "checkpoint_blobs": 0,
        "task_workspaces": 0,
        "worktrees": 0,
        "run_homes": 0,
        "role_logs": 0,
        "sandbox_jobs": 0,
        "sandbox_instances": 0,
        "backups": 0,
        "orphan_task_workspaces": 0,
        "orphan_worktrees": 0,
        "orphan_run_homes": 0,
        "orphan_role_logs": 0,
        "orphan_sandbox_jobs": 0,
        "orphan_sandbox_instances": 0,
        "removed": {
            "task_workspaces": [],
            "worktrees": [],
            "run_homes": [],
            "role_logs": [],
            "sandbox_jobs": [],
            "sandbox_instances": [],
            "backups": [],
        },
        "space": {},
    }


# ---------------------------------------------------------------------------
# SQLite maintenance / graph helpers
# ---------------------------------------------------------------------------

def _maintain_sqlite(
    conn: sqlite3.Connection,
    *,
    deleted: int,
    vacuum: bool,
    analyze: bool,
    analyze_tables: Iterable[str] = (),
) -> dict:
    """Reclaim free pages and refresh planner statistics after deletions."""
    stats: dict[str, object] = {
        "deleted": int(deleted), "vacuumed": False, "optimized": False}
    if deleted <= 0:
        return stats
    try:
        conn.commit()
    except sqlite3.Error:
        pass
    if vacuum:
        try:
            auto_row = conn.execute("PRAGMA auto_vacuum").fetchone()
            auto = int((auto_row[0] if auto_row is not None else 0) or 0)
        except (sqlite3.Error, TypeError, ValueError):
            auto = 0
        try:
            if auto == 2:
                # Consume the result rows so the pragma actually runs. Bound
                # each pass so a large backlog cannot hold the write lock for
                # tens of seconds while requests are waiting on the pool.
                conn.execute(
                    f"PRAGMA incremental_vacuum({_INCREMENTAL_VACUUM_PAGES})"
                ).fetchall()
                stats["vacuumed"] = True
                stats["auto_vacuum"] = 2
            else:
                # Switching auto_vacuum requires a full VACUUM that rewrites the
                # whole file under an exclusive lock. On large Windows DBs that
                # blocked every request (8-connection pool) for 30s+; keep
                # runtime maintenance online-safe and leave offline compaction
                # to the upgrade tooling.
                stats["vacuumed"] = False
                stats["vacuum_skipped"] = "offline_compaction_required"
        except sqlite3.OperationalError as exc:
            stats["vacuum_error"] = str(exc)
    if analyze:
        for table in analyze_tables:
            if not _table_exists(conn, table):
                continue
            try:
                conn.execute(f"ANALYZE {table}")
                stats["analyzed"] = list(analyze_tables)
            except sqlite3.OperationalError:
                pass
        try:
            conn.execute("PRAGMA optimize").fetchall()
            stats["optimized"] = True
        except sqlite3.OperationalError as exc:
            stats["optimize_error"] = str(exc)
    try:
        mode_row = conn.execute("PRAGMA journal_mode").fetchone()
        mode = str(mode_row[0] if mode_row is not None else "").lower()
        if mode == "wal":
            # PASSIVE never blocks behind readers and can release the main
            # lock immediately; TRUNCATE could stall for busy_timeout while
            # request connections are holding pooled leases.
            conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchall()
            stats["wal_checkpointed"] = True
    except sqlite3.OperationalError:
        pass
    if analyze and stats.get("vacuumed"):
        try:
            conn.execute("PRAGMA optimize").fetchall()
        except sqlite3.OperationalError:
            pass
    return stats


def _graph_thread_tables(conn: sqlite3.Connection) -> list[str]:
    present = []
    for table in _GRAPH_TABLES:
        if _table_exists(conn, table) and "thread_id" in _table_columns(
                conn, table):
            present.append(table)
    return present


def _delete_graph_threads(
    graph_path: str | None,
    thread_ids: Iterable[str],
    *,
    vacuum: bool = False,
    analyze: bool = False,
) -> tuple[dict[str, int], dict]:
    counts = {table: 0 for table in _GRAPH_TABLES}
    space: dict = {}
    ids = sorted({str(item) for item in thread_ids if item})
    if not graph_path or not ids or not Path(graph_path).is_file():
        return counts, space
    try:
        graph_conn = sqlite3.connect(str(graph_path))
    except sqlite3.Error:
        return counts, space
    deleted_total = 0
    try:
        graph_conn.execute("PRAGMA busy_timeout=5000")
        tables = _graph_thread_tables(graph_conn)
        for start in range(0, len(ids), _DELETE_CHUNK):
            chunk = ids[start:start + _DELETE_CHUNK]
            placeholders = ",".join("?" * len(chunk))
            for table in tables:
                cur = graph_conn.execute(
                    f"DELETE FROM {table} WHERE thread_id IN ({placeholders})",
                    chunk)
                removed = int(cur.rowcount or 0)
                counts[table] = counts.get(table, 0) + removed
                deleted_total += removed
            # Short transactions let live run checkpoints interleave instead
            # of blocking behind one huge graph transaction.
            graph_conn.commit()
        graph_conn.commit()
        if deleted_total:
            space = _maintain_sqlite(
                graph_conn, deleted=deleted_total, vacuum=vacuum,
                analyze=analyze,
                analyze_tables=[t for t in tables if counts.get(t, 0) > 0])
    except sqlite3.Error:
        logger.debug("graph checkpoint cleanup failed", exc_info=True)
        try:
            graph_conn.rollback()
        except sqlite3.Error:
            pass
    finally:
        try:
            graph_conn.close()
        except sqlite3.Error:
            pass
    return counts, space


def delete_task_run_checkpoints(
    conn: sqlite3.Connection,
    run_ids: Iterable[str],
    *,
    graph_db_path: str | None = None,
) -> dict:
    """Immediately remove checkpoint rows for task runs being physically deleted."""
    path = graph_db_path or _conn_graph_db_path(conn)
    counts, _space = _delete_graph_threads(
        path, run_ids, vacuum=False, analyze=False)
    return counts


def delete_run_checkpoints(
    conn: sqlite3.Connection,
    run_ids: Iterable[str],
    *,
    graph_db_path: str | None = None,
) -> dict:
    """Public checkpoint-thread cleanup primitive (thread ids = run ids)."""
    return delete_task_run_checkpoints(
        conn, run_ids, graph_db_path=graph_db_path)


# ---------------------------------------------------------------------------
# HistoryRetention
# ---------------------------------------------------------------------------

class HistoryRetention:
    """Idempotent retention/orphan cleanup over one database connection."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        graph_db_path: str | None = None,
        db_path: str | None = None,
        checkpointer=None,
        policy: RetentionPolicy | None = None,
        data_dir: str | Path | None = None,
        agents_dir: str | Path | None = None,
    ) -> None:
        self.conn = conn
        self.db_path = db_path or _db_file_path(conn)
        self.graph_db_path = resolve_graph_db_path(
            self.db_path, checkpointer=checkpointer,
            graph_db_path=graph_db_path)
        self.policy = policy
        self.data_dir = Path(config.DATA_DIR if data_dir is None else data_dir)
        self.agents_dir = Path(
            config.AGENTS_DIR if agents_dir is None else agents_dir)

    def _effective_policy(self) -> RetentionPolicy:
        return self.policy or RetentionPolicy.from_config()

    def _commit_quietly(self) -> None:
        try:
            self.conn.commit()
        except sqlite3.Error:
            pass

    # -- database retention -------------------------------------------------

    def _prune_events(self, cutoff: str, policy: RetentionPolicy) -> int:
        if not _table_exists(self.conn, "events"):
            return 0
        protected_actions = list(policy.protected_audit_actions)
        protected_events = [
            f"audit.{action}" for action in protected_actions]
        terminal = run_status.sql_list(run_status.TERMINAL_RUN_STATUSES)
        terminal_tasks = ",".join("?" * len(_TERMINAL_TASK_STATUSES))
        sql = (
            "DELETE FROM events WHERE ts < ? "
            "AND NOT (task_id IS NOT NULL AND task_id IN "
            f"(SELECT id FROM tasks WHERE status NOT IN ({terminal_tasks}))) "
            "AND NOT (workflow_id IS NOT NULL AND workflow_id IN "
            "(SELECT id FROM workflows WHERE task_id IN "
            f"(SELECT id FROM tasks WHERE status NOT IN ({terminal_tasks})))) "
            "AND NOT (run_id IS NOT NULL AND run_id IN "
            f"(SELECT id FROM runs WHERE status NOT IN ({terminal}))) "
        )
        params: list[object] = [cutoff, *_TERMINAL_TASK_STATUSES,
                                *_TERMINAL_TASK_STATUSES]
        if protected_events:
            sql += (
                "AND event_type NOT IN "
                f"({','.join('?' * len(protected_events))}) "
            )
            params.extend(protected_events)
        if protected_actions:
            sql += (
                "AND NOT (COALESCE(source,'') = 'audit' "
                "AND source_id IS NOT NULL AND source_id IN "
                f"(SELECT id FROM audit WHERE action IN "
                f"({','.join('?' * len(protected_actions))}))) "
            )
            params.extend(protected_actions)
        else:
            sql += "AND COALESCE(source,'') <> 'audit' "
        cur = self.conn.execute(sql, params)
        return int(cur.rowcount or 0)

    def _prune_audit(self, cutoff: str, policy: RetentionPolicy) -> int:
        if not _table_exists(self.conn, "audit"):
            return 0
        protected = list(policy.protected_audit_actions)
        terminal_tasks = ",".join("?" * len(_TERMINAL_TASK_STATUSES))
        sql = (
            "DELETE FROM audit WHERE created_at < ? "
        )
        params: list[object] = [cutoff]
        if protected:
            sql += f"AND action NOT IN ({','.join('?' * len(protected))}) "
            params.extend(protected)
        sql += (
            "AND NOT (task_id IS NOT NULL AND task_id IN "
            f"(SELECT id FROM tasks WHERE status NOT IN ({terminal_tasks})))"
        )
        params.extend(_TERMINAL_TASK_STATUSES)
        cur = self.conn.execute(sql, params)
        return int(cur.rowcount or 0)

    def _prune_leases(self, cutoff: str, policy: RetentionPolicy) -> int:
        if not _table_exists(self.conn, "leases"):
            return 0
        cur1 = self.conn.execute(
            "DELETE FROM leases WHERE status IN ('released','expired') "
            "AND expires_at IS NOT NULL AND expires_at < ?", (cutoff,))
        cur2 = self.conn.execute(
            "DELETE FROM leases WHERE status IN ('released','expired') "
            "AND expires_at IS NULL AND COALESCE(renewed_at, acquired_at) < ?",
            (cutoff,))
        return int(cur1.rowcount or 0) + int(cur2.rowcount or 0)

    def _prune_lesson_retrieval(self, cutoff: str) -> int:
        if not _table_exists(self.conn, "lesson_retrieval_events"):
            return 0
        cur = self.conn.execute(
            "DELETE FROM lesson_retrieval_events WHERE created_at < ?",
            (cutoff,))
        return int(cur.rowcount or 0)

    def _prune_run_deliveries(self, cutoff: str) -> int:
        if not _table_exists(self.conn, "run_deliveries"):
            return 0
        cur = self.conn.execute(
            "DELETE FROM run_deliveries WHERE "
            "(status='delivered' AND COALESCE(delivered_at, updated_at) < ?) "
            "OR (status='dropped' AND updated_at < ?)",
            (cutoff, cutoff))
        return int(cur.rowcount or 0)

    def _prune_background_jobs(self, cutoff: str) -> int:
        if not _table_exists(self.conn, "background_jobs"):
            return 0
        cur = self.conn.execute(
            "DELETE FROM background_jobs WHERE "
            "status IN ('succeeded','failed','timed_out','canceled') "
            "AND COALESCE(finished_at, updated_at) < ?", (cutoff,))
        return int(cur.rowcount or 0)

    # -- checkpoints --------------------------------------------------------

    def _terminal_run_ids(self, cutoff_dt: datetime) -> list[str]:
        terminal = run_status.sql_list(run_status.TERMINAL_RUN_STATUSES)
        cutoff_iso = cutoff_dt.isoformat()
        rows = self.conn.execute(
            "SELECT id, ended_at FROM runs WHERE status IN "
            f"({terminal}) AND ended_at IS NOT NULL AND ended_at < ?",
            (cutoff_iso,)).fetchall()
        ids: list[str] = []
        for row in rows:
            ended = parse_utc(row["ended_at"])
            if ended is not None and ended < cutoff_dt:
                ids.append(str(row["id"]))
        # Historical rows may lack ended_at; fall back to started_at only for
        # terminal statuses so active runs are never touched.
        fallback = self.conn.execute(
            "SELECT id, started_at FROM runs WHERE status IN "
            f"({terminal}) AND ended_at IS NULL AND started_at IS NOT NULL "
            "AND started_at < ?", (cutoff_iso,)).fetchall()
        for row in fallback:
            started = parse_utc(row["started_at"])
            if started is not None and started < cutoff_dt:
                ids.append(str(row["id"]))
        return ids

    def _orphan_checkpoint_threads(self, graph_path: str | None) -> list[str]:
        if not graph_path or not Path(graph_path).is_file():
            return []
        try:
            g = sqlite3.connect(str(graph_path))
            g.row_factory = sqlite3.Row
        except sqlite3.Error:
            return []
        try:
            g.execute("PRAGMA busy_timeout=5000")
            tables = _graph_thread_tables(g)
            threads: set[str] = set()
            for table in tables:
                for row in g.execute(
                        f"SELECT DISTINCT thread_id FROM {table}"):
                    value = row[0]
                    if value not in (None, ""):
                        threads.add(str(value))
            if not threads:
                return []
            run_ids = {str(row[0]) for row in self.conn.execute(
                "SELECT id FROM runs")}
            return sorted(threads - run_ids)
        except sqlite3.Error:
            return []
        finally:
            try:
                g.close()
            except sqlite3.Error:
                pass

    def _prune_checkpoints(
        self, now_dt: datetime, policy: RetentionPolicy
    ) -> tuple[dict[str, int], dict]:
        graph_path = self.graph_db_path
        if not graph_path or not Path(graph_path).is_file():
            return {table: 0 for table in _GRAPH_TABLES}, {}
        cutoff_dt = now_dt - timedelta(days=policy.checkpoints_days)
        terminal_ids = self._terminal_run_ids(cutoff_dt)
        orphan_ids = self._orphan_checkpoint_threads(graph_path)
        return _delete_graph_threads(
            graph_path, set(terminal_ids) | set(orphan_ids),
            vacuum=policy.vacuum_enabled,
            analyze=policy.analyze_enabled)

    def _cleanup_orphan_checkpoints(self) -> dict[str, int]:
        graph_path = self.graph_db_path
        orphan_ids = self._orphan_checkpoint_threads(graph_path)
        counts, _space = _delete_graph_threads(
            graph_path, orphan_ids, vacuum=False, analyze=False)
        return counts

    # -- filesystem retention / orphan cleanup -----------------------------

    def _workspace_root(self) -> Path:
        root = Path(config.task_workspaces_root())
        if not root.exists():
            configured = getattr(config, "TASK_WORKSPACES_DIR", None)
            if configured is not None and Path(configured).exists():
                return Path(configured)
        return root

    @staticmethod
    def _safe_resolve(path: str | Path | None) -> Path | None:
        if not path:
            return None
        try:
            return Path(path).resolve()
        except OSError:
            return None

    def _busy_workspace_refs(self) -> tuple[set[str], set[str]]:
        paths: set[str] = set()
        task_keys: set[str] = set()
        try:
            rows = self.conn.execute(
                "SELECT task_key, workspace_path, cwd FROM role_task_sessions"
            ).fetchall()
        except sqlite3.Error:
            rows = []
        for row in rows:
            task_keys.add(str(row["task_key"]))
            for key in ("workspace_path", "cwd"):
                resolved = self._safe_resolve(row[key])
                if resolved is not None:
                    paths.add(task_paths.norm_path_key(resolved))
        return paths, task_keys

    def _remove_directory(self, path: Path) -> bool:
        try:
            if path.is_symlink() or not path.is_dir():
                return False
            return task_paths.remove_tree_strict(path)
        except OSError:
            return False

    def _cleanup_expired_workspaces(
        self, now_dt: datetime, policy: RetentionPolicy
    ) -> list[str]:
        if not config.TASK_WORKSPACE_ENABLED or not config.TASK_WORKSPACE_CLEANUP_ENABLED:
            return []
        from . import task_workspace
        result = task_workspace.cleanup_stale(
            self.conn, retention_days=policy.workspaces_days, now=now_dt)
        return list(result.get("removed") or [])

    def _cleanup_orphan_workspaces(
        self, now_dt: datetime, policy: RetentionPolicy
    ) -> list[str]:
        if not config.TASK_WORKSPACE_ENABLED or not config.TASK_WORKSPACE_CLEANUP_ENABLED:
            return []
        root = self._workspace_root()
        if not root.is_dir():
            return []
        try:
            root_resolved = root.resolve()
        except OSError:
            return []
        referenced: set[str] = set()
        try:
            for row in self.conn.execute(
                    "SELECT path, status FROM task_workspaces WHERE path IS NOT NULL "
                    "AND path <> ''"):
                # #453: a deleted task workspace whose background cleanup job
                # failed is not a live reference; orphan cleanup is the
                # idempotent fallback that reclaims it.
                if str(row["status"] or "") == "deleted":
                    continue
                resolved = self._safe_resolve(row["path"])
                if resolved is not None:
                    referenced.add(task_paths.norm_path_key(resolved))
            for row in self.conn.execute(
                    "SELECT worktree_path FROM runs WHERE worktree_path IS NOT NULL "
                    "AND worktree_path <> ''"):
                resolved = self._safe_resolve(row["worktree_path"])
                if resolved is not None:
                    referenced.add(task_paths.norm_path_key(resolved))
        except sqlite3.Error:
            pass
        slot_paths, slot_task_keys = self._busy_workspace_refs()
        cutoff_ts = now_dt.timestamp() - max(0, policy.workspaces_days) * 86400
        removed: list[str] = []
        try:
            children = list(root_resolved.iterdir())
        except OSError:
            return []
        for child in children:
            if child.is_symlink() or not child.is_dir():
                continue
            try:
                resolved_child = child.resolve()
                resolved_child.relative_to(root_resolved)
            except (OSError, ValueError):
                continue
            child_key = task_paths.norm_path_key(resolved_child)
            if child_key in referenced or child_key in slot_paths:
                continue
            task_id = child.name
            meta_path = child / ".anvil" / "workspace.json"
            try:
                if meta_path.is_file():
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    if isinstance(meta, dict) and meta.get("task_id"):
                        task_id = str(meta["task_id"])
            except (OSError, json.JSONDecodeError):
                pass
            if task_id == "__global__" or task_id in slot_task_keys:
                continue
            task_row = None
            try:
                task_row = self.conn.execute(
                    "SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
            except sqlite3.Error:
                pass
            if task_row is not None:
                if str(task_row["status"]) in _ACTIVE_TASK_STATUSES:
                    continue  # active task fact: never delete its workspace
                try:
                    if child.stat().st_mtime >= cutoff_ts:
                        continue
                except OSError:
                    continue
            if self._remove_directory(child):
                removed.append(task_id)
        return removed

    def _cleanup_orphan_worktrees(
        self, now_dt: datetime, policy: RetentionPolicy
    ) -> list[str]:
        """#453 fallback: remove per-run worktree dirs whose run row is gone."""
        root = task_paths.worktrees_root(self.data_dir)
        if not root.is_dir():
            return []
        try:
            root_resolved = root.resolve()
        except OSError:
            return []
        try:
            run_ids = {str(row[0]) for row in self.conn.execute(
                "SELECT id FROM runs")}
        except sqlite3.Error:
            return []
        removed: list[str] = []
        try:
            children = list(root_resolved.iterdir())
        except OSError:
            return []
        for child in children:
            if child.is_symlink() or not child.is_dir():
                continue
            try:
                child.resolve().relative_to(root_resolved)
            except (OSError, ValueError):
                continue
            if child.name in run_ids:
                continue
            if self._remove_directory(child):
                removed.append(child.name)
        return removed

    def _cleanup_expired_run_homes(
        self, now_dt: datetime, policy: RetentionPolicy
    ) -> list[str]:
        from . import role_space
        result = role_space.cleanup_run_homes(
            self.conn, retention_hours=policy.run_homes_hours, now=now_dt)
        return [str(item) for item in (result.get("removed") or [])]

    def _cleanup_orphan_run_homes(self) -> list[str]:
        if not self.agents_dir.is_dir():
            return []
        try:
            run_ids = {str(row[0]) for row in self.conn.execute(
                "SELECT id FROM runs")}
        except sqlite3.Error:
            return []
        from . import role_space
        removed: list[str] = []
        try:
            role_dirs = list(self.agents_dir.iterdir())
        except OSError:
            return []
        for role_dir in role_dirs:
            if role_dir.is_symlink() or not role_dir.is_dir():
                continue
            homes = task_paths.run_homes_root(
                role_dir.name, agents_dir=self.agents_dir)
            if not homes.is_dir():
                continue
            try:
                targets = list(homes.iterdir())
            except OSError:
                continue
            for target in targets:
                if target.is_symlink() or not target.is_dir():
                    continue
                if target.name in run_ids:
                    continue
                try:
                    target.resolve().relative_to(homes.resolve())
                except (OSError, ValueError):
                    continue
                if self._remove_directory(target):
                    removed.append(target.name)
        return removed

    def _cleanup_role_logs(
        self, now_dt: datetime, policy: RetentionPolicy,
        *, include_expired: bool = True,
    ) -> tuple[list[str], list[str]]:
        removed: list[str] = []
        orphans: list[str] = []
        if not self.agents_dir.is_dir():
            return removed, orphans
        cutoff_dt = now_dt - timedelta(days=policy.role_logs_days)
        cutoff_ts = cutoff_dt.timestamp()
        try:
            rows = self.conn.execute(
                "SELECT id, role_slug, status, ended_at, started_at, log_path "
                "FROM runs"
            ).fetchall()
        except sqlite3.Error:
            rows = []
        run_ids: set[str] = set()
        active_roles: set[str] = set()
        terminal_logs: list[Path] = []
        for row in rows:
            run_id = str(row["id"])
            run_ids.add(run_id)
            role = str(row["role_slug"] or "")
            status = str(row["status"] or "")
            if status not in run_status.TERMINAL_RUN_STATUSES:
                if role:
                    active_roles.add(role)
                continue
            if not include_expired:
                continue
            ended = parse_utc(row["ended_at"] or row["started_at"])
            if ended is None or ended >= cutoff_dt:
                continue
            candidates = []
            if row["log_path"]:
                candidates.append(Path(str(row["log_path"])))
            if role:
                candidates.append(task_paths.run_log_path(
                    role, run_id, agents_dir=self.agents_dir))
            seen: set[Path] = set()
            for candidate in candidates:
                if candidate in seen:
                    continue
                seen.add(candidate)
                if candidate.is_file() and not candidate.is_symlink():
                    terminal_logs.append(candidate)
        for path in terminal_logs:
            try:
                if task_paths.unlink_file_strict(path):
                    removed.append(path.name)
            except OSError:
                pass
        # Busy role processes / context slots keep any non-run logs.
        try:
            for row in self.conn.execute(
                    "SELECT role_slug FROM role_sessions "
                    "WHERE status IN ('starting','busy')"):
                active_roles.add(str(row["role_slug"]))
            for row in self.conn.execute(
                    "SELECT role_slug FROM role_task_sessions WHERE status='busy'"):
                active_roles.add(str(row["role_slug"]))
        except sqlite3.Error:
            pass
        try:
            role_dirs = list(self.agents_dir.iterdir())
        except OSError:
            return removed, orphans
        for role_dir in role_dirs:
            if role_dir.is_symlink() or not role_dir.is_dir():
                continue
            logs_dir = role_dir / "logs"
            if not logs_dir.is_dir():
                continue
            try:
                files = list(logs_dir.iterdir())
            except OSError:
                continue
            for path in files:
                if path.is_symlink() or not path.is_file():
                    continue
                name = path.name
                run_id = task_paths.run_id_from_log_name(name)
                if run_id is not None:
                    if run_id not in run_ids:
                        try:
                            if task_paths.unlink_file_strict(path):
                                orphans.append(name)
                        except OSError:
                            pass
                    continue
                # Other role logs (e.g. role-session.log) expire only when old
                # and the role has no active run/session.
                if not include_expired:
                    continue
                if role_dir.name in active_roles:
                    continue
                try:
                    if path.stat().st_mtime >= cutoff_ts:
                        continue
                    if task_paths.unlink_file_strict(path):
                        removed.append(name)
                except OSError:
                    pass
        return removed, orphans

    def _cleanup_sandbox(
        self, now_dt: datetime, policy: RetentionPolicy
    ) -> dict[str, object]:
        from . import sandbox as sandbox_service
        result = {"jobs": 0, "instances": 0}
        try:
            cleaned = sandbox_service.cleanup_orphans(self.conn, now=now_dt)
            result["jobs"] = int(cleaned.get("jobs") or 0)
            result["instances"] = int(cleaned.get("instances") or 0)
        except Exception:  # noqa: BLE001 —— sandbox tables may be absent
            logger.debug("sandbox retention cleanup failed", exc_info=True)
        orphan_jobs = self._cleanup_orphan_sandbox_jobs()
        orphan_instances = self._cleanup_orphan_sandbox_instances()
        result["orphan_jobs"] = orphan_jobs
        result["orphan_instances"] = orphan_instances
        return result

    def _cleanup_orphan_sandbox_jobs(self) -> list[str]:
        root = Path(config.SANDBOX_JOBS_DIR)
        if not root.is_dir():
            return []
        try:
            known = {str(row[0]) for row in self.conn.execute(
                "SELECT id FROM sandbox_jobs")}
        except sqlite3.Error:
            known = set()
        removed: list[str] = []
        try:
            children = list(root.iterdir())
        except OSError:
            return removed
        for child in children:
            if child.is_symlink() or not child.is_dir():
                continue
            if child.name in known:
                continue
            if self._remove_directory(child):
                removed.append(child.name)
        return removed

    def _cleanup_orphan_sandbox_instances(self) -> list[str]:
        root = Path(config.SANDBOX_INSTANCES_DIR)
        if not root.is_dir():
            return []
        expected: set[Path] = set()
        try:
            rows = self.conn.execute(
                "SELECT id, role_slug, root_dir FROM sandbox_instances").fetchall()
        except sqlite3.Error:
            rows = []
        try:
            from ..sandbox.instances import instance_root
        except Exception:  # pragma: no cover - import fallback
            instance_root = None
        for row in rows:
            resolved = self._safe_resolve(row["root_dir"])
            if resolved is not None:
                expected.add(resolved)
            if instance_root is not None:
                resolved_default = self._safe_resolve(
                    instance_root(row["role_slug"], row["id"]))
                if resolved_default is not None:
                    expected.add(resolved_default)
        removed: list[str] = []
        try:
            role_dirs = list(root.iterdir())
        except OSError:
            return removed
        for role_dir in role_dirs:
            if role_dir.is_symlink() or not role_dir.is_dir():
                continue
            try:
                instance_dirs = list(role_dir.iterdir())
            except OSError:
                continue
            for inst_dir in instance_dirs:
                if inst_dir.is_symlink() or not inst_dir.is_dir():
                    continue
                try:
                    resolved = inst_dir.resolve()
                    resolved.relative_to(root.resolve())
                except (OSError, ValueError):
                    continue
                if resolved in expected:
                    continue
                if self._remove_directory(inst_dir):
                    removed.append(inst_dir.name)
        return removed

    def _cleanup_backups(
        self, now_dt: datetime, policy: RetentionPolicy
    ) -> list[str]:
        dirs: list[Path] = [self.data_dir / "backups"]
        if self.db_path:
            parent_backups = Path(self.db_path).parent / "backups"
            if parent_backups.resolve() != dirs[0].resolve():
                dirs.append(parent_backups)
        cutoff_ts = now_dt.timestamp() - max(0, policy.backups_days) * 86400
        removed: list[str] = []
        seen_dirs: set[str] = set()
        for backups in dirs:
            try:
                resolved_dir = backups.resolve()
            except OSError:
                continue
            dir_key = task_paths.norm_path_key(resolved_dir)
            if dir_key in seen_dirs or not backups.is_dir():
                continue
            seen_dirs.add(dir_key)
            try:
                entries = list(backups.iterdir())
            except OSError:
                continue
            for entry in entries:
                if entry.is_symlink() or not entry.is_file():
                    continue
                try:
                    if entry.stat().st_mtime >= cutoff_ts:
                        continue
                    if task_paths.unlink_file_strict(entry):
                        removed.append(entry.name)
                except OSError:
                    pass
        return removed

    # -- public operations --------------------------------------------------

    def prune(self, now: object = None) -> dict:
        now_dt = _as_utc(now)
        policy = self._effective_policy()
        result = _blank_result(now_dt)
        if not bool(getattr(config, "HISTORY_RETENTION_ENABLED", True)):
            return result
        events_cutoff = (
            now_dt - timedelta(days=policy.events_days)).isoformat()
        audit_cutoff = (
            now_dt - timedelta(days=policy.audit_days)).isoformat()
        lease_cutoff = (
            now_dt - timedelta(days=policy.leases_days)).isoformat()
        retrieval_cutoff = (
            now_dt - timedelta(days=policy.lesson_retrieval_days)).isoformat()
        delivery_cutoff = (
            now_dt - timedelta(days=policy.deliveries_days)).isoformat()
        job_cutoff = (
            now_dt - timedelta(days=policy.background_jobs_days)).isoformat()

        # Commit after each table so a large historical table cannot hold the
        # main DB write lock across the whole retention pass (Windows slow-disk
        # runs otherwise starve pooled request connections).
        result["events"] = self._prune_events(events_cutoff, policy)
        self._commit_quietly()
        result["audit"] = self._prune_audit(audit_cutoff, policy)
        self._commit_quietly()
        result["leases"] = self._prune_leases(lease_cutoff, policy)
        self._commit_quietly()
        result["lesson_retrieval_events"] = self._prune_lesson_retrieval(
            retrieval_cutoff)
        self._commit_quietly()
        result["run_deliveries"] = self._prune_run_deliveries(delivery_cutoff)
        self._commit_quietly()
        result["background_jobs"] = self._prune_background_jobs(job_cutoff)
        self._commit_quietly()

        cp_counts, graph_space = self._prune_checkpoints(now_dt, policy)
        for table in _GRAPH_TABLES:
            result[table] = int(cp_counts.get(table, 0))
        result["space"]["graph"] = graph_space

        expired_workspaces = self._cleanup_expired_workspaces(now_dt, policy)
        orphan_workspaces = self._cleanup_orphan_workspaces(now_dt, policy)
        self._commit_quietly()
        orphan_worktrees = self._cleanup_orphan_worktrees(now_dt, policy)
        expired_homes = self._cleanup_expired_run_homes(now_dt, policy)
        orphan_homes = self._cleanup_orphan_run_homes()
        self._commit_quietly()
        logs_removed, orphan_logs = self._cleanup_role_logs(now_dt, policy)
        sandbox = self._cleanup_sandbox(now_dt, policy)
        self._commit_quietly()
        backups = self._cleanup_backups(now_dt, policy)

        result["task_workspaces"] = len(expired_workspaces) + len(orphan_workspaces)
        result["orphan_task_workspaces"] = len(orphan_workspaces)
        result["removed"]["task_workspaces"] = (
            list(expired_workspaces) + list(orphan_workspaces))
        result["worktrees"] = len(orphan_worktrees)
        result["orphan_worktrees"] = len(orphan_worktrees)
        result["removed"]["worktrees"] = list(orphan_worktrees)
        result["run_homes"] = len(expired_homes) + len(orphan_homes)
        result["orphan_run_homes"] = len(orphan_homes)
        result["removed"]["run_homes"] = list(expired_homes) + list(orphan_homes)
        result["role_logs"] = len(logs_removed) + len(orphan_logs)
        result["orphan_role_logs"] = len(orphan_logs)
        result["removed"]["role_logs"] = list(logs_removed) + list(orphan_logs)
        result["sandbox_jobs"] = int(sandbox.get("jobs") or 0) + len(
            sandbox.get("orphan_jobs") or [])
        result["orphan_sandbox_jobs"] = len(
            sandbox.get("orphan_jobs") or [])
        result["removed"]["sandbox_jobs"] = list(
            sandbox.get("orphan_jobs") or [])
        result["sandbox_instances"] = int(
            sandbox.get("instances") or 0) + len(
            sandbox.get("orphan_instances") or [])
        result["orphan_sandbox_instances"] = len(
            sandbox.get("orphan_instances") or [])
        result["removed"]["sandbox_instances"] = list(
            sandbox.get("orphan_instances") or [])
        result["backups"] = len(backups)
        result["removed"]["backups"] = list(backups)

        deleted_rows = int(
            result["events"] + result["audit"] + result["leases"]
            + result["lesson_retrieval_events"]
            + result["run_deliveries"] + result["background_jobs"])
        try:
            self.conn.commit()
        except sqlite3.Error:
            pass
        result["space"]["database"] = _maintain_sqlite(
            self.conn, deleted=deleted_rows,
            vacuum=policy.vacuum_enabled,
            analyze=policy.analyze_enabled,
            analyze_tables=tuple(
                table for table in (
                    "events", "audit", "leases",
                    "lesson_retrieval_events", "run_deliveries",
                    "background_jobs")
                if int(result.get(table) or 0) > 0))
        return result

    def cleanup_orphans(self, now: object = None) -> dict:
        now_dt = _as_utc(now)
        policy = self._effective_policy()
        result = _blank_result(now_dt)
        if not bool(getattr(config, "HISTORY_RETENTION_ENABLED", True)):
            return result
        cp_counts = self._cleanup_orphan_checkpoints()
        for table in _GRAPH_TABLES:
            result[table] = int(cp_counts.get(table, 0))
        orphan_workspaces = self._cleanup_orphan_workspaces(now_dt, policy)
        orphan_worktrees = self._cleanup_orphan_worktrees(now_dt, policy)
        orphan_homes = self._cleanup_orphan_run_homes()
        _logs_removed, orphan_logs = self._cleanup_role_logs(
            now_dt, policy, include_expired=False)
        orphan_jobs = self._cleanup_orphan_sandbox_jobs()
        orphan_instances = self._cleanup_orphan_sandbox_instances()
        result["task_workspaces"] = len(orphan_workspaces)
        result["orphan_task_workspaces"] = len(orphan_workspaces)
        result["removed"]["task_workspaces"] = list(orphan_workspaces)
        result["worktrees"] = len(orphan_worktrees)
        result["orphan_worktrees"] = len(orphan_worktrees)
        result["removed"]["worktrees"] = list(orphan_worktrees)
        result["run_homes"] = len(orphan_homes)
        result["orphan_run_homes"] = len(orphan_homes)
        result["removed"]["run_homes"] = list(orphan_homes)
        result["role_logs"] = len(orphan_logs)
        result["orphan_role_logs"] = len(orphan_logs)
        result["removed"]["role_logs"] = list(orphan_logs)
        result["sandbox_jobs"] = len(orphan_jobs)
        result["orphan_sandbox_jobs"] = len(orphan_jobs)
        result["removed"]["sandbox_jobs"] = list(orphan_jobs)
        result["sandbox_instances"] = len(orphan_instances)
        result["orphan_sandbox_instances"] = len(orphan_instances)
        result["removed"]["sandbox_instances"] = list(orphan_instances)
        try:
            self.conn.commit()
        except sqlite3.Error:
            pass
        return result


def prune(
    conn: sqlite3.Connection,
    now: object = None,
    *,
    graph_db_path: str | None = None,
    db_path: str | None = None,
    checkpointer=None,
    policy: RetentionPolicy | None = None,
    data_dir: str | Path | None = None,
    agents_dir: str | Path | None = None,
) -> dict:
    """Idempotently prune expired history and orphan artifacts."""
    return HistoryRetention(
        conn, graph_db_path=graph_db_path, db_path=db_path,
        checkpointer=checkpointer, policy=policy, data_dir=data_dir,
        agents_dir=agents_dir).prune(now)


def cleanup_orphans(
    conn: sqlite3.Connection,
    now: object = None,
    *,
    graph_db_path: str | None = None,
    db_path: str | None = None,
    checkpointer=None,
    policy: RetentionPolicy | None = None,
    data_dir: str | Path | None = None,
    agents_dir: str | Path | None = None,
) -> dict:
    """Idempotently remove orphan artifacts (startup-safe, no age cutoff)."""
    return HistoryRetention(
        conn, graph_db_path=graph_db_path, db_path=db_path,
        checkpointer=checkpointer, policy=policy, data_dir=data_dir,
        agents_dir=agents_dir).cleanup_orphans(now)


def startup_cleanup(
    conn: sqlite3.Connection,
    now: object = None,
    **kwargs,
) -> dict:
    """Startup entry point: one idempotent orphan cleanup pass."""
    return cleanup_orphans(conn, now=now, **kwargs)
