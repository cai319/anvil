"""Offline v4 -> v5 migration converter (#238).

The converter reads a standalone v4 SQLite database with a *read-only*
connection and writes a separate v5 target database.  It never mutates the
source.  The target receives:

* a byte-for-byte structural clone of the source tables (legacy rows stay
  readable, definition rows are never executed again);
* the explicit v1.8x execution model derived from the legacy rows:
  ``loop_items`` / ``cycles`` / ``workflow_slices`` / ``workflow_nodes``
  (definition vs. execution split), ``workflow_revisions``;
* explicit ``context_slots`` / ``context_inbox_cursors`` addresses;
* explicit follow-up coordinates on ``runs`` and ``context_manifests``.

Rows whose legacy ``slice_key`` cannot be resolved deterministically are
written to ``migration_quarantine`` with a reason instead of being guessed.
Re-running against the same target is idempotent: all generated identities are
deterministic hashes of the source coordinates and the writes are conflict
tolerant.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .constants import _add_column, _setting
from .ddl import SCHEMA as _BASE_SCHEMA_DDL
from .v18x_context import ensure_context_expand, slot_expiry
from .v18x_expand import (
    _entry_from_cycle_spec,
    _hid,
    _json,
    _slice_values_for_step,
    ensure_execution_expand,
)
from .v18x_inbox import ensure_inbox_expand
from .v18x_revision import ensure_revision_expand
from .v18x_split_plan import ensure_split_plan_expand

#: Version marker written into the target's ``settings`` table.
TARGET_VERSION = 5
BASE_MARKER = "migrate.v18x.base_copied"
TARGET_MARKER = "migrate.v18x.target_version"
NATIVE_SESSION_MARKER = "migrate.v18x.native_sessions"
STATE_MARKER = "migrate.v18x.state"
SOURCE_MARKER = "migrate.v18x.source_sha256"
QUARANTINE_TABLE = "migration_quarantine"

#: Tables created/expanded by the v1.8x execution model (allowed in a target
#: that predates marker completion, e.g. an interrupted/manual partial run).
_KNOWN_V5_TABLES: frozenset[str] = frozenset(
    set(re.findall(r"CREATE TABLE IF NOT EXISTS\s+([a-zA-Z_][a-zA-Z0-9_]*)",
                   _BASE_SCHEMA_DDL))
    | {
        "loop_items", "cycles", "workflow_nodes", "workflow_slices",
        "workflow_revisions", "workflow_meeple_bindings",
        "workflow_revision_meeple_bindings", "cycle_split_plans",
        "cycle_materials", "cycle_working_sets", "entry_material_deliveries",
        "entry_material_reads", "working_set_bindings", "context_slots",
        "context_inbox_cursors", "inbox_acknowledgements", "candidate_versions",
        "agent_evidence", "acceptance_evidence", "evidence_releases",
        "workflow_shadow_quarantine", "migration_quarantine",
        "schema_migrations",
    }
)

#: Credentials and environment variables are never copied into the target.
#: Keyed by table so unrelated columns (``fence_token``, ``token_usage``) stay.
SECRET_COLUMNS: dict[str, set[str]] = {
    "sessions": {"token"},
    "role_sessions": {"token"},
    "mcp_servers": {"env_json"},
}

#: Keys removed from quarantined raw rows (network/session credentials).
_RAW_SECRET_KEYS = frozenset({
    "token", "secret", "password", "credential", "credentials", "api_key",
    "apikey", "env", "env_json", "session_id", "runtime_id",
})

#: A synthesised, stable timestamp for rows the v4 source does not carry one
#: for.  It must not be ``now()``: re-running would otherwise change the target.
_STABLE_TS = "1970-01-01T00:00:00+00:00"


class MigrationError(RuntimeError):
    """The offline migration could not be performed."""


# ---------------------------------------------------------------------------
# Read-only source access
# ---------------------------------------------------------------------------


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _uri_path(text: str) -> str:
    """Normalize a path to a SQLite URI path component.

    Windows inputs may arrive with backslashes and a drive letter; POSIX paths
    with spaces/Unicode/URI metacharacters must be percent-encoded.  The drive
    colon stays literal so ``file:C:/...`` works with SQLite on Windows.
    """
    value = str(text)
    if len(value) >= 2 and value[1] == ":":
        value = value[0].upper() + value[1:]
        value = value.replace("\\", "/")
    return urllib.parse.quote(value, safe="/:")


def _readonly_uri(path: Path) -> str:
    """Return a ``mode=ro`` URI that is safe for spaces/Unicode/Windows paths."""
    resolved = Path(path).expanduser().resolve()
    return "file:" + _uri_path(resolved.as_posix()) + "?mode=ro"


def _connect_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(_readonly_uri(path), uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


def _table_names(conn: sqlite3.Connection) -> list[str]:
    return [
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name")
    ]


def _skipped_schema_names(conn: sqlite3.Connection) -> set[str]:
    """Virtual (FTS) tables and their shadow tables are rebuilt, not cloned."""
    skipped: set[str] = set()
    for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND UPPER(COALESCE(sql,'')) LIKE '%VIRTUAL TABLE%'"):
        name = row[0]
        skipped.add(name)
        for candidate in _table_names(conn):
            if candidate.startswith(name + "_"):
                skipped.add(candidate)
    return skipped


def _mentions_skipped(sql: str, skipped: set[str]) -> bool:
    """True when a view/trigger/index body references a skipped FTS table.

    FTS virtual/shadow tables are rebuilt by ``init_schema`` on first open, so
    their indexes and sync triggers must not be cloned into the target before
    the virtual table exists.
    """
    lowered = sql.lower()
    return any(
        re.search(rf"(?<![a-z0-9_]){re.escape(name.lower())}(?![a-z0-9_])",
                  lowered)
        for name in skipped
    )


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')]


# ---------------------------------------------------------------------------
# Target validation / state (#475)
# ---------------------------------------------------------------------------


def _target_has_rows(conn: sqlite3.Connection, table: str) -> bool:
    try:
        return conn.execute(
            f'SELECT 1 FROM "{table}" LIMIT 1').fetchone() is not None
    except sqlite3.Error:
        return True


def _validate_partial_target_rows(src: sqlite3.Connection,
                                  tgt: sqlite3.Connection,
                                  table: str) -> None:
    """An unmarked pre-existing target must be a row-subset of the source.

    This rejects unrelated databases (or a target from another source) before
    any write while still allowing a genuinely interrupted/partial clone to
    resume. Known v5 derived tables are allowed to carry rows generated by a
    previous attempt.
    """
    src_cols = _columns(src, table)
    tgt_cols = set(_columns(tgt, table))
    if not tgt_cols:
        return
    missing = [col for col in src_cols if col not in tgt_cols]
    if missing:
        raise MigrationError(
            f"invalid target: table {table} is missing source columns: "
            + ", ".join(sorted(missing)))
    if not src_cols or not _target_has_rows(tgt, table):
        return
    src_quoted = ",".join(f'"{c}"' for c in src_cols)
    available = [c for c in src_cols if c in tgt_cols]
    if len(available) != len(src_cols):
        return
    src_rows = {
        tuple(row) for row in src.execute(
            f'SELECT {src_quoted} FROM "{table}"')
    }
    cursor = tgt.execute(f'SELECT {src_quoted} FROM "{table}"')
    while True:
        batch = cursor.fetchmany(1000)
        if not batch:
            break
        for row in batch:
            if tuple(row) not in src_rows:
                raise MigrationError(
                    f"invalid target: table {table} has rows that do not "
                    "belong to this source")


def validate_target(target: str | Path, source: str | Path,
                    fingerprint: str) -> dict:
    """Validate an existing target read-only before any write (#475).

    Raises :class:`MigrationError` (fail-closed) for non-SQLite files,
    incompatible schemas, unexpected tables/rows, or a target converted from a
    different source. Never mutates source or target.
    """
    target_path = Path(target).expanduser()
    if not target_path.exists():
        return {"exists": False, "empty": True, "resumable": True}
    if not target_path.is_file():
        raise MigrationError(f"invalid target: not a file: {target_path}")
    if target_path.stat().st_size == 0:
        return {"exists": True, "empty": True, "resumable": True}
    try:
        tgt = _connect_ro(target_path)
    except sqlite3.Error as exc:
        raise MigrationError(
            f"invalid target database (unreadable): {exc}") from exc
    try:
        try:
            tables = set(_table_names(tgt))
        except sqlite3.DatabaseError as exc:
            raise MigrationError(
                f"invalid target database: {exc}") from exc
        if not tables:
            return {"exists": True, "empty": True, "resumable": True}
        settings_present = "settings" in tables
        source_marker = _setting(tgt, SOURCE_MARKER) if settings_present else None
        base_marker = _setting(tgt, BASE_MARKER) if settings_present else None
        target_version_raw = (
            _setting(tgt, "schema.version") if settings_present else None)
        target_version = None
        if target_version_raw is not None:
            try:
                target_version = int(str(target_version_raw).strip())
            except (TypeError, ValueError) as exc:
                raise MigrationError(
                    f"invalid target: bad schema.version value "
                    f"{target_version_raw!r}") from exc
            if target_version > TARGET_VERSION:
                raise MigrationError(
                    f"invalid target: schema.version={target_version} is "
                    f"newer than v{TARGET_VERSION}")
        if source_marker is not None and source_marker != fingerprint:
            raise MigrationError(
                "invalid target: target was converted from a different "
                "source database")
        if base_marker is not None and base_marker.split("|", 1)[0] != fingerprint:
            raise MigrationError(
                "invalid target: target base fingerprint does not match the "
                "source database")
        if source_marker is not None or base_marker is not None:
            return {
                "exists": True, "empty": False, "resumable": True,
                "markers": True, "schema_version": target_version,
            }
        # Unmarked target: only allow a compatible partial clone of this source.
        src = _connect_ro(Path(source).expanduser())
        try:
            source_tables = set(_table_names(src))
            for table in sorted(tables):
                if table.startswith("sqlite_"):
                    continue
                if table not in source_tables:
                    if table not in _KNOWN_V5_TABLES:
                        raise MigrationError(
                            f"invalid target: unexpected table {table!r}")
                    continue
                _validate_partial_target_rows(src, tgt, table)
        finally:
            src.close()
        return {
            "exists": True, "empty": False, "resumable": True,
            "markers": False, "schema_version": target_version,
        }
    finally:
        tgt.close()


def offline_migration_state(source: str | Path) -> dict:
    """Read-only report of the v1.8x offline migration markers (#475)."""
    path = Path(source).expanduser()
    if not path.exists():
        return {
            "state": "missing", "status": "missing", "ok": False,
            "source_sha256": None, "target_version": None,
            "schema_version": None, "target_schema_version": None,
        }
    conn = _connect_ro(path)
    try:
        tables = set(_table_names(conn))
        settings = {}
        if "settings" in tables:
            try:
                settings = {
                    str(row["key"]): row["value"]
                    for row in conn.execute(
                        "SELECT key, value FROM settings "
                        "WHERE key LIKE 'migrate.v18x.%' OR key='schema.version'")
                }
            except sqlite3.Error:
                settings = {}
        raw_version = settings.get("schema.version")
        try:
            schema_version = int(str(raw_version).strip()) if raw_version is not None else None
        except (TypeError, ValueError):
            schema_version = None
        status = settings.get(STATE_MARKER)
        if status is None:
            status = "partial" if tables else "empty"
        return {
            "state": status,
            "status": status,
            "source_sha256": settings.get(SOURCE_MARKER),
            "base_fingerprint": settings.get(BASE_MARKER),
            "target_version": TARGET_VERSION if status == "applied" else None,
            "schema_version": schema_version,
            "target_schema_version": schema_version,
            "native_sessions": settings.get(NATIVE_SESSION_MARKER),
            "ok": bool(status == "applied" and schema_version == TARGET_VERSION),
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Target bootstrap
# ---------------------------------------------------------------------------


_LOOP_ITEMS_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS loop_items (
        loop_item_id TEXT PRIMARY KEY,
        workflow_id TEXT NOT NULL,
        parent_loop_item_id TEXT,
        containing_cycle_id TEXT,
        parent_slice_id TEXT,
        depth INTEGER NOT NULL,
        loop_key TEXT NOT NULL,
        loop_kind TEXT NOT NULL,
        path TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        created_at TEXT NOT NULL,
        UNIQUE(workflow_id, path),
        UNIQUE(workflow_id, parent_loop_item_id, loop_key)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_loop_items_workflow "
    "ON loop_items(workflow_id, path)",
)

_QUARANTINE_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS migration_quarantine (
        quarantine_id TEXT PRIMARY KEY,
        workflow_id TEXT,
        source_table TEXT NOT NULL,
        source_pk TEXT NOT NULL,
        reason TEXT NOT NULL,
        raw_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL,
        UNIQUE(source_table, source_pk, reason)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_migration_quarantine_source "
    "ON migration_quarantine(source_table, source_pk)",
)


def _ensure_target_schema(conn: sqlite3.Connection) -> None:
    """Create the additive v5 tables on top of the cloned v4 schema."""
    for statement in _LOOP_ITEMS_SCHEMA + _QUARANTINE_SCHEMA:
        conn.execute(statement)
    ensure_execution_expand(conn)
    ensure_split_plan_expand(conn)
    ensure_context_expand(conn)
    ensure_inbox_expand(conn)
    ensure_revision_expand(conn)
    existing = set(_table_names(conn))
    # Explicit execution coordinates for runs (Appendix F.1).
    if "runs" in existing:
        for column in ("slice_id TEXT", "cycle_id TEXT", "loop_item_id TEXT",
                       "brief_version INTEGER", "request_id TEXT"):
            _add_column(conn, "runs", column)
    if "workflows" in existing:
        _add_column(conn, "workflows", "request_id TEXT")
    if "wake_requests" in existing:
        for column in (
                "request_id TEXT", "updated_at TEXT", "idempotency_key TEXT",
                "max_attempts INTEGER NOT NULL DEFAULT 24",
                "claim_token TEXT", "fence INTEGER NOT NULL DEFAULT 0",
                "heartbeat_at TEXT", "lease_expires_at TEXT",
                "next_available_at TEXT"):
            _add_column(conn, "wake_requests", column)
    if "run_deliveries" in existing:
        for column in (
                "idempotency_key TEXT",
                "max_attempts INTEGER NOT NULL DEFAULT 3",
                "claim_token TEXT", "fence INTEGER NOT NULL DEFAULT 0",
                "heartbeat_at TEXT", "lease_expires_at TEXT",
                "next_available_at TEXT"):
            _add_column(conn, "run_deliveries", column)
    if "background_jobs" in existing:
        for column in (
                "claim_token TEXT", "fence INTEGER NOT NULL DEFAULT 0",
                "heartbeat_at TEXT", "lease_expires_at TEXT",
                "next_available_at TEXT"):
            _add_column(conn, "background_jobs", column)
    # v1.81 #281: draft brief version for approval compare (additive).
    if "board_drafts" in existing:
        _add_column(conn, "board_drafts", "brief_version INTEGER")
    # Explicit addresses for manifests that predate #221.
    if "context_manifests" in existing:
        for column in ("slice_id TEXT", "cycle_id TEXT", "loop_item_id TEXT"):
            _add_column(conn, "context_manifests", column)


def _clone_source(src: sqlite3.Connection, tgt: sqlite3.Connection,
                  fingerprint: str) -> bool:
    """Clone schema + rows into an empty/partial target.

    Returns ``True`` when the clone actually ran.  When the target already
    carries the same source fingerprint the clone is skipped entirely, which
    keeps a second migration run free of writes.
    """
    if _setting(tgt, BASE_MARKER) == fingerprint:
        return False

    skipped = _skipped_schema_names(src)
    objects = [
        dict(row) for row in src.execute(
            "SELECT type, name, sql FROM sqlite_master "
            "WHERE type IN ('table','index','view','trigger') "
            "AND sql IS NOT NULL ORDER BY "
            "CASE type WHEN 'table' THEN 0 WHEN 'index' THEN 1 "
            "WHEN 'view' THEN 2 ELSE 3 END, name")
    ]
    for obj in objects:
        if str(obj["name"]).startswith("sqlite_"):
            continue  # sqlite_sequence / internal autoindex objects
        if obj["type"] == "table" and obj["name"] in skipped:
            continue
        if obj["type"] != "table" and _mentions_skipped(
                str(obj["sql"]), skipped):
            # FTS indexes/triggers/views are recreated by init_schema once the
            # virtual table exists; cloning them now fails on a missing table.
            continue
        try:
            tgt.execute(obj["sql"])
        except sqlite3.OperationalError as exc:
            # A target that already has the object (pre-seeded by a previous
            # partial run) is fine; anything else is a real failure.
            message = str(exc).lower()
            if "already exists" not in message:
                raise

    for table in _table_names(src):
        if table in skipped:
            continue
        src_cols = _columns(src, table)
        tgt_cols = _columns(tgt, table)
        if not tgt_cols:
            continue  # table could not be created (e.g. incompatible object)
        cols = [c for c in src_cols if c in tgt_cols]
        if not cols:
            continue
        # Row-wise ``INSERT OR IGNORE`` (rather than skipping a non-empty
        # table) makes an interrupted/partially seeded target converge to the
        # full source without duplicating rows a previous attempt wrote.
        placeholders = ",".join("?" for _ in cols)
        quoted = ",".join(f'"{c}"' for c in cols)
        insert = (
            f'INSERT OR IGNORE INTO "{table}" ({quoted}) '
            f"VALUES ({placeholders})"
        )
        cursor = src.execute(f'SELECT {quoted} FROM "{table}"')
        while True:
            batch = cursor.fetchmany(1000)
            if not batch:
                break
            tgt.executemany(insert, [tuple(row) for row in batch])

    _set_setting(tgt, BASE_MARKER, fingerprint)
    _set_setting(tgt, TARGET_MARKER, str(TARGET_VERSION))
    return True


def _set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
        "updated_at=excluded.updated_at",
        (key, value, _STABLE_TS),
    )


# ---------------------------------------------------------------------------
# Source index + slice_key predicate (Appendix F.2)
# ---------------------------------------------------------------------------


class _SourceIndex:
    def __init__(self, src: sqlite3.Connection):
        self.workflows: dict[str, dict] = {
            row["id"]: dict(row)
            for row in src.execute("SELECT * FROM workflows")
        }
        self.steps: dict[str, list[dict]] = {wid: [] for wid in self.workflows}
        for row in src.execute("SELECT * FROM workflow_steps ORDER BY step_id"):
            item = dict(row)
            wid = item.get("workflow_id")
            if wid in self.steps:
                self.steps[wid].append(item)
        self.step_by_key: dict[tuple[str, str], dict] = {}
        self.step_workflows: dict[str, set[str]] = {}
        self.non_header: dict[str, set[str]] = {wid: set() for wid in self.workflows}
        self.header: dict[str, set[str]] = {wid: set() for wid in self.workflows}
        self.cycle_loops: dict[str, dict[str, set[str]]] = {
            wid: {} for wid in self.workflows}
        self.loop_ids: dict[str, set[str]] = {wid: set() for wid in self.workflows}
        self.loop_headers: dict[str, dict[str, dict]] = {
            wid: {} for wid in self.workflows}
        for wid, rows in self.steps.items():
            for row in rows:
                step_id = str(row.get("step_id") or "")
                kind = str(row.get("slice_kind") or "plain")
                self.step_by_key[(wid, step_id)] = row
                self.step_workflows.setdefault(step_id, set()).add(wid)
                if kind == "loop_header":
                    self.header[wid].add(step_id)
                    loop_id = str(row.get("loop_id") or step_id)
                    self.loop_ids[wid].add(loop_id)
                    self.loop_headers[wid][loop_id] = row
                else:
                    self.non_header[wid].add(step_id)
                if kind == "loop_body":
                    loop_id = str(row.get("loop_id") or "")
                    cycle_key = str(row.get("cycle_key") or row.get("slice_key") or "")
                    if loop_id and cycle_key:
                        self.loop_ids[wid].add(loop_id)
                        self.cycle_loops[wid].setdefault(cycle_key, set()).add(loop_id)
        self.workflows_by_task: dict[str, list[str]] = {}
        for wid, row in self.workflows.items():
            task_id = str(row.get("task_id") or "")
            self.workflows_by_task.setdefault(task_id, []).append(wid)
        # v4 board.approve audit rows carry the real approver (usually human);
        # the workflow row itself only has approved_at, so match by task+time.
        self.approvals_by_task: dict[str, list[tuple[str, str]]] = {}
        try:
            rows = src.execute(
                "SELECT task_id, role_slug, created_at FROM audit "
                "WHERE action='board.approve' ORDER BY created_at").fetchall()
        except sqlite3.Error:
            rows = []
        for row in rows:
            task_id = str(row["task_id"] or "")
            if task_id:
                self.approvals_by_task.setdefault(task_id, []).append(
                    (str(row["created_at"] or ""),
                     str(row["role_slug"] or "")))

    def cycle_id(self, workflow_id: str, loop_id: str, cycle_key: str) -> str:
        return _hid("cyc_", workflow_id, loop_id, cycle_key)

    def loop_item_id(self, workflow_id: str, loop_id: str) -> str:
        return _hid("loop_", workflow_id, loop_id)

    def _cycle(self, workflow_id: str, loop_id: str | None,
               cycle_key: str) -> tuple[str, Any]:
        loops = self.cycle_loops.get(workflow_id, {}).get(cycle_key) or set()
        if loop_id and loop_id in loops:
            return "cycle", (loop_id, cycle_key)
        if len(loops) == 1:
            return "cycle", (next(iter(loops)), cycle_key)
        if not loops:
            return "quarantine", "unresolved: slice_key is not a known cycle_key"
        return "quarantine", "ambiguous: cycle_key belongs to multiple loops"

    def resolve(self, workflow_id: str | None, *,
                slice_key: str | None,
                cycle_key: str | None = None,
                step_id: str | None = None,
                slice_kind: str | None = None,
                loop_id: str | None = None,
                loop_header_id: str | None = None) -> tuple[str, Any]:
        """Apply the deterministic Appendix F.2 predicate.

        Returns ``(kind, value)`` where kind is one of ``none``, ``slice``,
        ``cycle``, ``loop`` or ``quarantine`` (value then is the reason).
        """
        key = str(slice_key or "").strip()
        if not key:
            return "none", None
        if slice_kind == "loop_header" or (
                step_id and loop_header_id and step_id == loop_header_id):
            return "loop", loop_id or step_id
        if workflow_id not in self.workflows:
            return "quarantine", "unresolved: workflow for slice_key not found"
        matches_cycle = key in self.cycle_loops.get(workflow_id, {})
        matches_step = (
            key in self.non_header.get(workflow_id, set())
            or key in self.header.get(workflow_id, set())
        )
        if slice_kind == "loop_body" and cycle_key and key == cycle_key:
            return self._cycle(workflow_id, loop_id, cycle_key)
        if step_id and key == step_id and (not cycle_key or slice_kind == "plain"):
            return "slice", key
        if matches_cycle and matches_step:
            return ("quarantine",
                    "ambiguous: slice_key matches both a cycle_key and a step_id")
        if matches_step:
            return "slice", key
        if matches_cycle:
            return self._cycle(workflow_id, loop_id, key)
        return "quarantine", "unresolved: slice_key matches no step or cycle"


# ---------------------------------------------------------------------------
# Analysis: derive the v5 rows without writing anything
# ---------------------------------------------------------------------------


def _row_json(row: dict) -> str:
    """Canonical JSON for a quarantined row, with credentials removed.

    Quarantine is a machine-readable diagnostic surface; it must never carry
    tokens, environment variables or native-session identities copied out of
    the source database.
    """
    scrubbed = {
        key: value for key, value in row.items()
        if str(key).lower() not in _RAW_SECRET_KEYS
    }
    return json.dumps(scrubbed, ensure_ascii=False, default=str, sort_keys=True)


def _q(plan: dict, *, workflow_id: str | None, source_table: str,
       source_pk: str, reason: str, row: dict) -> None:
    plan["quarantine"].append({
        "quarantine_id": _hid("q_", source_table, source_pk, reason),
        "workflow_id": workflow_id,
        "source_table": source_table,
        "source_pk": source_pk,
        "reason": reason,
        "raw_json": _row_json(row),
        "created_at": str(row.get("updated_at") or row.get("created_at")
                          or _STABLE_TS),
    })


def _loop_kind_map(definition_json: str | None) -> dict[str, str]:
    """Best-effort definition loop-kind lookup for migrated loop items."""
    kinds: dict[str, str] = {}
    try:
        definition = json.loads(definition_json or "{}")
    except (TypeError, ValueError):
        return kinds

    def visit_loops(steps: Iterable[Any]) -> None:
        for step in steps or []:
            if not isinstance(step, dict):
                continue
            loop = step.get("loop")
            if isinstance(loop, dict):
                step_id = str(step.get("id") or "")
                kind = str(loop.get("kind") or "delivery")
                if step_id:
                    kinds[step_id] = kind
                body = loop.get("body")
                if isinstance(body, list):
                    visit_loops(body)

    visit_loops(definition.get("steps") if isinstance(definition, dict) else [])
    return kinds


def _definition_loops(definition_json: str | None) -> list[dict]:
    """Flatten the definition tree's loop specs (id/kind/cycles/body)."""
    loops: list[dict] = []
    try:
        definition = json.loads(definition_json or "{}")
    except (TypeError, ValueError):
        return loops

    def visit(steps: Iterable[Any], prefix: str) -> None:
        for step in steps or []:
            if not isinstance(step, dict):
                continue
            loop = step.get("loop")
            if not isinstance(loop, dict):
                continue
            step_id = str(step.get("id") or "")
            loop_id = f"{prefix}{step_id}" if prefix else step_id
            loops.append({"loop_id": loop_id, "loop": loop})
            body = loop.get("body")
            if isinstance(body, list):
                # Nested loop coordinates are `<outer>.<cycle>.<body step>`;
                # the exact cycle key is only known at expansion time, so the
                # nested lookup uses the body step id as a suffix.
                for body_step in body:
                    if isinstance(body_step, dict) and isinstance(
                            body_step.get("loop"), dict):
                        nested_id = str(body_step.get("id") or "")
                        loops.append({
                            "loop_id_suffix": nested_id,
                            "loop": body_step["loop"],
                        })

    if isinstance(definition, dict):
        visit(definition.get("steps"), "")
    return loops


def _loop_kind_for(loop_id: str, kinds: dict[str, str],
                   loops: list[dict]) -> str:
    if loop_id in kinds:
        return kinds[loop_id]
    for spec in loops:
        if spec.get("loop_id") == loop_id:
            return str(spec["loop"].get("kind") or "delivery")
    # Nested loops carry a dotted coordinate; match a unique body-step suffix.
    suffix = loop_id.rsplit(".", 1)[-1]
    candidates = {
        str(item["loop"].get("kind") or "delivery")
        for item in loops if item.get("loop_id_suffix") == suffix
    }
    if len(candidates) == 1:
        return next(iter(candidates))
    return "delivery"


def _build_loop_items(index: _SourceIndex, plan: dict) -> None:
    for wid, rows in index.steps.items():
        if not rows:
            continue
        definition = index.workflows.get(wid, {}).get("definition_json")
        kinds = _loop_kind_map(definition)
        loops = _definition_loops(definition)
        body_by_loop: dict[str, list[dict]] = {}
        for row in rows:
            if str(row.get("slice_kind") or "") != "loop_body":
                continue
            loop_id = str(row.get("loop_id") or "")
            if loop_id:
                body_by_loop.setdefault(loop_id, []).append(row)

        loop_ids = sorted(index.loop_ids.get(wid, set()) | set(body_by_loop))
        # Parent edges come from the header's parent_slice_id (nested loops).
        parent_loop: dict[str, str | None] = {}
        for loop_id in loop_ids:
            header = index.loop_headers[wid].get(loop_id)
            parent = None
            if header is not None:
                parent = str(header.get("parent_slice_id") or "") or None
            parent_loop[loop_id] = parent
        depth: dict[str, int] = {}
        for loop_id in sorted(loop_ids, key=lambda value: value.count(".")):
            parent = parent_loop.get(loop_id)
            depth[loop_id] = depth.get(parent, 0) + 1 if parent else 1

        for loop_id in loop_ids:
            header = index.loop_headers[wid].get(loop_id)
            body_rows = body_by_loop.get(loop_id, [])
            parent = parent_loop.get(loop_id)
            containing_cycle_id = None
            parent_slice_id = str(header.get("parent_slice_id") or "") or None \
                if header is not None else None
            if parent and header is not None:
                enclosing_cycle = str(header.get("cycle_key") or "")
                if enclosing_cycle:
                    containing_cycle_id = index.cycle_id(
                        wid, parent, enclosing_cycle)
            created_at = ""
            status = "pending"
            if header is not None:
                created_at = str(header.get("created_at")
                                 or header.get("updated_at") or "")
                status = str(header.get("status") or "pending")
            if not created_at and body_rows:
                created_at = str(min(
                    (str(row.get("created_at") or row.get("updated_at") or "")
                     for row in body_rows), default=""))
            plan["loop_items"].append({
                "loop_item_id": index.loop_item_id(wid, loop_id),
                "workflow_id": wid,
                "parent_loop_item_id": (
                    index.loop_item_id(wid, parent) if parent else None),
                "containing_cycle_id": containing_cycle_id,
                "parent_slice_id": parent_slice_id,
                "depth": depth.get(loop_id, 1),
                "loop_key": loop_id.rsplit(".", 1)[-1],
                "loop_kind": _loop_kind_for(loop_id, kinds, loops),
                "path": loop_id,
                "status": status,
                "created_at": created_at or _STABLE_TS,
            })


def _cycle_spec(row: dict) -> dict:
    try:
        value = json.loads(row.get("cycle_spec_json") or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _build_cycles(index: _SourceIndex, plan: dict) -> None:
    for wid, rows in index.steps.items():
        groups: dict[tuple[str, str], list[dict]] = {}
        for row in rows:
            if str(row.get("slice_kind") or "") != "loop_body":
                continue
            loop_id = str(row.get("loop_id") or "")
            cycle_key = str(row.get("cycle_key") or row.get("slice_key") or "")
            if loop_id and cycle_key:
                groups.setdefault((loop_id, cycle_key), []).append(row)
        for (loop_id, cycle_key), members in sorted(groups.items()):
            spec = _cycle_spec(members[0])
            cycle_id = index.cycle_id(wid, loop_id, cycle_key)
            blocked_by = []
            for blocker in spec.get("blocked_by") or []:
                blocker_key = str(blocker)
                if (loop_id, blocker_key) in groups:
                    blocked_by.append(index.cycle_id(wid, loop_id, blocker_key))
            entry = next(
                (row for row in sorted(members, key=lambda r: str(r.get("step_id")))
                 if row.get("slice_index") == 0), None)
            created_at = str(min(
                (str(row.get("created_at") or row.get("updated_at") or "")
                 for row in members), default=""))
            plan["cycles"].append({
                "cycle_id": cycle_id,
                "workflow_id": wid,
                "loop_item_id": index.loop_item_id(wid, loop_id),
                "cycle_key": cycle_key,
                "title": str(spec.get("title") or cycle_key),
                "delivers_json": json.dumps(
                    spec.get("delivers") or [], ensure_ascii=False),
                "acceptance_json": json.dumps(
                    spec.get("acceptance") or [], ensure_ascii=False),
                "entry_json": json.dumps(
                    spec.get("entry") or [], ensure_ascii=False),
                "blocked_by_json": json.dumps(blocked_by, ensure_ascii=False),
                "role_overrides_json": "{}",
                "state": "published",
                "split_plan_id": _hid("sp_", wid, loop_id, cycle_key),
                "entry_logical_step_id": (
                    str(entry.get("body_step_id") or "") if entry else None),
                "created_at": created_at or _STABLE_TS,
            })


def _node_id(wid: str, kind: str, key: str) -> str:
    return _hid("node_", wid, kind, key)


def _build_nodes(index: _SourceIndex, plan: dict) -> None:
    for wid, rows in index.steps.items():
        seen_paths: set[str] = set()
        for row in rows:
            step_id = str(row.get("step_id") or "")
            slice_kind = str(row.get("slice_kind") or "plain")
            loop_id = str(row.get("loop_id") or "")
            logical_step_id = str(row.get("body_step_id") or "")
            if slice_kind == "loop_header":
                loop = loop_id or step_id
                path = f"loop/{loop}"
                node_id = _node_id(wid, "loop_step", loop)
                node = {
                    "node_id": node_id,
                    "workflow_id": wid,
                    "node_kind": "loop_step",
                    "step_id": loop,
                    "logical_step_id": None,
                    "loop_item_id": index.loop_item_id(wid, loop),
                    "parent_node_id": None,
                    "path": path,
                    "title": row.get("title") or loop,
                    "meeple_key": None,
                    "entry_json": "[]",
                    "acceptance_json": _json(row.get("acceptance_json"), []),
                    "depends_on_json": _json(row.get("depends_on_json"), []),
                    "created_at": str(row.get("created_at")
                                      or row.get("updated_at") or _STABLE_TS),
                }
            elif slice_kind == "loop_body" and loop_id and logical_step_id:
                path = f"loop/{loop_id}/logical/{logical_step_id}"
                node_id = _node_id(
                    wid, "logical_step", f"{loop_id}::{logical_step_id}")
                node = {
                    "node_id": node_id,
                    "workflow_id": wid,
                    "node_kind": "logical_step",
                    "step_id": loop_id,
                    "logical_step_id": logical_step_id,
                    "loop_item_id": index.loop_item_id(wid, loop_id),
                    "parent_node_id": _node_id(wid, "loop_step", loop_id),
                    "path": path,
                    "title": row.get("title") or logical_step_id,
                    "meeple_key": None,
                    "entry_json": _entry_from_cycle_spec(
                        row.get("cycle_spec_json")),
                    "acceptance_json": _json(row.get("acceptance_json"), []),
                    "depends_on_json": _json(row.get("depends_on_json"), []),
                    "created_at": str(row.get("created_at")
                                      or row.get("updated_at") or _STABLE_TS),
                }
            else:
                path = f"step/{step_id}"
                node_id = _node_id(wid, "flat_step", step_id)
                node = {
                    "node_id": node_id,
                    "workflow_id": wid,
                    "node_kind": "flat_step",
                    "step_id": step_id,
                    "logical_step_id": None,
                    "loop_item_id": None,
                    "parent_node_id": None,
                    "path": path,
                    "title": row.get("title") or step_id,
                    "meeple_key": None,
                    "entry_json": "[]",
                    "acceptance_json": _json(row.get("acceptance_json"), []),
                    "depends_on_json": _json(row.get("depends_on_json"), []),
                    "created_at": str(row.get("created_at")
                                      or row.get("updated_at") or _STABLE_TS),
                }
            if path in seen_paths:
                continue  # duplicate definition coordinate; keep the first
            seen_paths.add(path)
            plan["nodes"].append(node)


def _build_slices(index: _SourceIndex, plan: dict) -> None:
    for wid, rows in index.steps.items():
        entry_cycles: set[str] = set()
        coord_logical: set[tuple[str, str]] = set()
        coord_index: set[tuple[str, int]] = set()
        for row in rows:
            step_id = str(row.get("step_id") or "")
            old_kind = str(row.get("slice_kind") or "plain")
            if old_kind == "loop_header":
                continue
            loop_id = str(row.get("loop_id") or "")
            logical_step_id = str(row.get("body_step_id") or "")
            cycle_key = str(row.get("cycle_key") or row.get("slice_key") or "")
            cycle_id = None
            loop_item_id = None
            if old_kind == "loop_body":
                if not loop_id or not cycle_key:
                    _q(
                        plan, workflow_id=wid, source_table="workflow_steps",
                        source_pk=f"{wid}:{step_id}",
                        reason="loop_body missing loop_id or cycle_key",
                        row=row)
                    continue
                if row.get("slice_index") is None:
                    _q(
                        plan, workflow_id=wid, source_table="workflow_steps",
                        source_pk=f"{wid}:{step_id}",
                        reason="loop_slice missing slice_index",
                        row=row)
                    continue
                loop_item_id = index.loop_item_id(wid, loop_id)
                cycle_id = index.cycle_id(wid, loop_id, cycle_key)
            else:
                loop_id = ""
                logical_step_id = ""
                cycle_key = ""

            kind = str(row.get("kind") or "task")
            if old_kind == "loop_body":
                slice_kind = "loop_slice"
            elif kind == "decision":
                slice_kind = "decision_gate"
            elif kind == "plan_slices":
                slice_kind = "split_plan"
            elif kind == "external":
                slice_kind = "external"
            else:
                slice_kind = "flat"
            slice_index = row.get("slice_index")
            if slice_kind != "loop_slice":
                slice_index = None
            is_entry = 0
            if slice_kind == "loop_slice" and slice_index == 0:
                if cycle_id in entry_cycles:
                    _q(
                        plan, workflow_id=wid, source_table="workflow_steps",
                        source_pk=f"{wid}:{step_id}",
                        reason="duplicate entry slice (slice_index=0)",
                        row=row)
                    continue
                entry_cycles.add(cycle_id)
                is_entry = 1
            if slice_kind == "loop_slice":
                logical_key = (cycle_id, logical_step_id)
                index_key = (cycle_id, int(slice_index))
                if logical_key in coord_logical or index_key in coord_index:
                    _q(
                        plan, workflow_id=wid, source_table="workflow_steps",
                        source_pk=f"{wid}:{step_id}",
                        reason="duplicate loop slice coordinate",
                        row=row)
                    continue
                coord_logical.add(logical_key)
                coord_index.add(index_key)

            spec = _cycle_spec(row)
            blocked_by = []
            if loop_id:
                for blocker in spec.get("blocked_by") or []:
                    blocked_by.append(index.cycle_id(wid, loop_id, str(blocker)))
            values = _slice_values_for_step(wid, row)
            values.update({
                "id": _hid("wfs_", wid, step_id),
                "workflow_id": wid,
                "slice_id": step_id,
                "step_id": loop_id or step_id,
                "logical_step_id": logical_step_id or None,
                "cycle_id": cycle_id,
                "cycle_key": cycle_key or None,
                "loop_item_id": loop_item_id,
                "slice_kind": slice_kind,
                "slice_index": slice_index,
                "is_entry_slice": is_entry,
                "cycle_blocked_by_json": json.dumps(
                    blocked_by, ensure_ascii=False),
                "created_at": str(row.get("created_at")
                                  or row.get("updated_at") or _STABLE_TS),
                "updated_at": str(row.get("updated_at")
                                  or row.get("created_at") or _STABLE_TS),
            })
            plan["slices"].append(values)

def _parse_ts(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _approver_for(index: _SourceIndex, workflow: dict) -> str:
    """Recover the human/agent who approved the workflow from v4 audit rows."""
    task_id = str(workflow.get("task_id") or "")
    approved_raw = str(workflow.get("approved_at")
                       or workflow.get("created_at") or "")
    approved_at = _parse_ts(approved_raw)
    candidates = index.approvals_by_task.get(task_id) or []
    best: tuple[float, str] | None = None
    for raw, role in candidates:
        when = _parse_ts(raw)
        if when is None or approved_at is None:
            continue
        delta = abs((when - approved_at).total_seconds())
        if best is None or delta < best[0]:
            best = (delta, role)
    # Approval and workflow creation happen in one transaction; allow a small
    # clock/audit write skew, otherwise fall back to the migration sentinel.
    if best is None or best[0] > 120 or not best[1]:
        return "migration"
    role = best[1]
    return "human" if role == "human" else f"agent:{role}"


def _build_revisions(index: _SourceIndex, plan: dict) -> None:
    for wid, workflow in index.workflows.items():
        definition = workflow.get("definition_json") or "{}"
        definition_hash = workflow.get("definition_hash")
        if not definition_hash:
            definition_hash = hashlib.sha256(
                definition.encode("utf-8")).hexdigest()
        plan["revisions"].append({
            "revision_id": _hid("rev_", wid, "1"),
            "workflow_id": wid,
            "revision_no": 1,
            "template_id": workflow.get("template_id"),
            "template_version": workflow.get("template_version"),
            "intent_brief_version": None,
            "definition_json": definition,
            "definition_schema_version": workflow.get(
                "definition_schema_version"),
            "definition_hash": definition_hash,
            "meeple_role_binding_json": "{}",
            "entry_json": "[]",
            "acceptance_json": "[]",
            "approved_by": _approver_for(index, workflow),
            "approved_at": workflow.get("approved_at")
            or workflow.get("created_at") or _STABLE_TS,
            "rejection_reason": None,
            "status": "approved",
            "created_at": workflow.get("created_at") or _STABLE_TS,
        })


def _run_workflow(index: _SourceIndex, run: dict) -> tuple[str | None, str | None]:
    """Return ``(workflow_id, quarantine_reason)`` for a run row."""
    wid = str(run.get("workflow_id") or "") or None
    if wid:
        return wid, None
    step_id = str(run.get("step_id") or "")
    if step_id:
        candidates = index.step_workflows.get(step_id) or set()
        if len(candidates) == 1:
            return next(iter(candidates)), None
        if len(candidates) > 1:
            return None, "ambiguous: step_id exists in multiple workflows"
    task_id = str(run.get("task_id") or "")
    if task_id:
        candidates = index.workflows_by_task.get(task_id) or []
        if len(candidates) == 1:
            return candidates[0], None
        if len(candidates) > 1:
            return None, "ambiguous: task has multiple workflows"
    return None, "unresolved: run workflow cannot be determined"


def _build_runs(index: _SourceIndex, src: sqlite3.Connection, plan: dict) -> None:
    for raw in src.execute("SELECT * FROM runs ORDER BY id"):
        run = dict(raw)
        run_id = str(run.get("id") or "")
        step_id = str(run.get("step_id") or "")
        slice_key = str(run.get("slice_key") or "")
        cycle_key = str(run.get("cycle_key") or "")
        workflow_id, reason = _run_workflow(index, run)
        if reason:
            _q(plan, workflow_id=None, source_table="runs",
               source_pk=run_id, reason=reason, row=run)
            continue
        if not workflow_id:
            # A task-level run (reminder/reply without a slice) has no address.
            continue
        slice_id = cycle_id = loop_item_id = None
        step = index.step_by_key.get((workflow_id, step_id)) if step_id else None
        if step is not None:
            step_kind = str(step.get("slice_kind") or "plain")
            if step_kind == "loop_header":
                _q(plan, workflow_id=workflow_id, source_table="runs",
                   source_pk=run_id,
                   reason="run targets a loop_header definition node", row=run)
                continue
            slice_id = step_id
            if step_kind == "loop_body":
                loop_id = str(step.get("loop_id") or "")
                step_cycle = str(step.get("cycle_key")
                                 or step.get("slice_key") or "")
                if not loop_id or not step_cycle:
                    _q(plan, workflow_id=workflow_id, source_table="runs",
                       source_pk=run_id,
                       reason="loop_body slice missing loop_id or cycle_key",
                       row=run)
                    continue
                loop_item_id = index.loop_item_id(workflow_id, loop_id)
                cycle_id = index.cycle_id(
                    workflow_id, loop_id, step_cycle)
            plan["runs"].append({
                "id": run_id,
                "slice_id": slice_id,
                "cycle_id": cycle_id,
                "loop_item_id": loop_item_id,
            })
            continue
        if step_id and step_id in index.non_header.get(workflow_id, set()):
            plan["runs"].append({
                "id": run_id, "slice_id": step_id,
                "cycle_id": None, "loop_item_id": None,
            })
            continue
        if not slice_key and not cycle_key:
            continue  # no execution address; nothing to convert
        kind, value = index.resolve(
            workflow_id, slice_key=slice_key or cycle_key,
            cycle_key=cycle_key or None, step_id=step_id or None,
            slice_kind=None, loop_id=None)
        if kind == "slice":
            slice_id = value
        elif kind == "cycle":
            loop_id, ck = value
            loop_item_id = index.loop_item_id(workflow_id, loop_id)
            cycle_id = index.cycle_id(workflow_id, loop_id, ck)
        elif kind == "loop":
            _q(plan, workflow_id=workflow_id, source_table="runs",
               source_pk=run_id,
               reason="run targets a loop definition node", row=run)
            continue
        elif kind == "quarantine":
            _q(plan, workflow_id=workflow_id, source_table="runs",
               source_pk=run_id, reason=value, row=run)
            continue
        else:
            continue
        plan["runs"].append({
            "id": run_id, "slice_id": slice_id,
            "cycle_id": cycle_id, "loop_item_id": loop_item_id,
        })


def _parse_task_key(task_key: str) -> tuple[str | None, str | None, str | None]:
    """Parse ``T[::slice::X][::stage::S]`` into (task_id, component, stage)."""
    text = str(task_key or "")
    stage = None
    if "::stage::" in text:
        text, stage = text.split("::stage::", 1)
        stage = stage or None
    if "::slice::" in text:
        task_id, component = text.split("::slice::", 1)
        return task_id or None, component or None, stage
    return (text or None), None, stage


def _build_slots(index: _SourceIndex, src: sqlite3.Connection, plan: dict) -> None:
    claimed: dict[str, str] = {}
    for raw in src.execute(
            "SELECT * FROM role_task_sessions ORDER BY role_slug, task_key"):
        slot = dict(raw)
        role_slug = str(slot.get("role_slug") or "")
        task_key = str(slot.get("task_key") or "")
        source_pk = f"{role_slug}:{task_key}"
        task_id, component, key_stage = _parse_task_key(task_key)
        task_id = str(slot.get("task_id") or "") or task_id
        stage = str(slot.get("stage") or "") or key_stage
        slice_id = str(slot.get("slice_id") or "") or None
        slice_key = str(slot.get("slice_key") or "") or component
        cycle_key = str(slot.get("cycle_key") or "") or None
        loop_id = str(slot.get("loop_id") or "") or None

        if task_key == "__rsi_reflect__":
            _q(plan, workflow_id=None, source_table="role_task_sessions",
               source_pk=source_pk,
               reason="unsupported legacy special slot __rsi_reflect__", row=slot)
            continue

        scope = "task"
        workflow_id = None
        cycle_id = None
        loop_item_id = None
        if task_key == "__global__" or (not task_id and not slice_id and not slice_key):
            scope = "global"
            task_id = None
            stage = None
        elif slice_id or slice_key:
            workflow_id, cycle_id, loop_item_id, reason = _resolve_slot_address(
                index, task_id, slice_id, slice_key, cycle_key, loop_id)
            if reason:
                _q(plan, workflow_id=None, source_table="role_task_sessions",
                   source_pk=source_pk, reason=reason, row=slot)
                continue
            if cycle_id and not slice_id:
                _q(plan, workflow_id=workflow_id,
                   source_table="role_task_sessions", source_pk=source_pk,
                   reason="per-cycle legacy slot (no session slot for a cycle)",
                   row=slot)
                continue
            scope = "slice"
            stage = "work"

        if scope == "global":
            slot_id = "ctx_" + hashlib.sha1(
                f"global|{role_slug}".encode("utf-8")).hexdigest()[:20]
        elif scope == "slice":
            slot_id = "ctx_" + hashlib.sha1(
                f"slice|{workflow_id or ''}|{slice_id}|{stage or 'work'}"
                .encode("utf-8")).hexdigest()[:20]
        else:
            slot_id = "ctx_" + hashlib.sha1(
                f"task|{role_slug}|{task_id}|{stage or ''}"
                .encode("utf-8")).hexdigest()[:20]

        if slot_id in claimed and claimed[slot_id] != source_pk:
            _q(plan, workflow_id=workflow_id,
               source_table="role_task_sessions", source_pk=source_pk,
               reason=f"duplicate slot address (already used by "
                      f"{claimed[slot_id]})", row=slot)
            continue
        claimed[slot_id] = source_pk

        updated_at = str(slot.get("updated_at")
                         or slot.get("created_at") or _STABLE_TS)
        created_at = str(slot.get("created_at")
                         or slot.get("updated_at") or _STABLE_TS)
        expires_at = None
        try:
            expires_at = slot_expiry(scope, updated_at)
        except (TypeError, ValueError):
            expires_at = None
        plan["slots"].append({
            "slot_id": slot_id,
            "role_slug": role_slug,
            "scope": scope,
            "task_id": task_id if scope != "global" else None,
            "workflow_id": workflow_id,
            "slice_id": slice_id if scope == "slice" else None,
            "stage": stage,
            "cycle_id": cycle_id,
            "cycle_key": cycle_key,
            "loop_item_id": loop_item_id,
            "reply_run_id": None,
            "session_id": str(slot.get("session_id") or ""),
            "runtime_id": slot.get("runtime_id"),
            "cwd": slot.get("cwd"),
            "workspace_path": slot.get("workspace_path"),
            "model_id": slot.get("model_id"),
            "permissions_json": None,
            "status": str(slot.get("status") or "idle"),
            "context_tokens": slot.get("context_tokens"),
            "last_seen_activity_id": int(
                slot.get("last_seen_activity_id") or 0),
            "last_active_at": slot.get("last_active_at"),
            "last_used_at": updated_at,
            "expires_at": expires_at,
            "last_error": slot.get("last_error"),
            "created_at": created_at,
            "updated_at": updated_at,
        })


def _task_workflow_candidates(index: _SourceIndex, workflow_ids: Iterable[str],
                              task_id: str | None) -> set[str]:
    candidates = set(workflow_ids)
    if task_id:
        same_task = {
            wid for wid in candidates
            if str((index.workflows.get(wid) or {}).get("task_id") or "") == task_id
        }
        if same_task:
            candidates = same_task
    return candidates


def _resolve_slot_address(index: _SourceIndex, task_id: str | None,
                          slice_id: str | None, slice_key: str | None,
                          cycle_key: str | None, loop_id: str | None
                          ) -> tuple[str | None, str | None, str | None, str | None]:
    """Resolve a session slot to ``(workflow_id, cycle_id, loop_item_id, reason)``."""
    if slice_id:
        candidates = _task_workflow_candidates(
            index, index.step_workflows.get(slice_id) or set(), task_id)
        if len(candidates) == 1:
            wid = next(iter(candidates))
            step = index.step_by_key.get((wid, slice_id))
            if step is not None and str(step.get("slice_kind") or "") != "loop_header":
                loop_id = str(step.get("loop_id") or "") or None
                step_cycle = str(step.get("cycle_key")
                                 or step.get("slice_key") or "") or None
                cycle_id = (index.cycle_id(wid, loop_id, step_cycle)
                            if loop_id and step_cycle else None)
                loop_item_id = (index.loop_item_id(wid, loop_id)
                                if loop_id else None)
                return wid, cycle_id, loop_item_id, None
        elif len(candidates) > 1:
            return None, None, None, "ambiguous: slice_id exists in multiple workflows"
        return None, None, None, "unresolved: slice_id not found"

    if not slice_key:
        return None, None, None, "unresolved: slot has no slice coordinate"
    wid = None
    candidates = _task_workflow_candidates(
        index, index.step_workflows.get(slice_key) or set(), task_id)
    if len(candidates) == 1:
        wid = next(iter(candidates))
    elif len(candidates) > 1:
        return None, None, None, "ambiguous: slice_key exists in multiple workflows"
    if wid is None and task_id:
        task_workflows = index.workflows_by_task.get(task_id) or []
        if len(task_workflows) == 1:
            wid = task_workflows[0]
        elif len(task_workflows) > 1:
            return None, None, None, "ambiguous: task has multiple workflows"
    if wid is None:
        return None, None, None, "unresolved: workflow for slot not found"
    kind, value = index.resolve(
        wid, slice_key=slice_key, cycle_key=cycle_key, slice_kind=None,
        loop_id=loop_id)
    if kind == "slice":
        step = index.step_by_key.get((wid, value))
        loop_id = str(step.get("loop_id") or "") or None if step else None
        step_cycle = (str(step.get("cycle_key") or step.get("slice_key") or "")
                      if step else "")
        return wid, (index.cycle_id(wid, loop_id, step_cycle)
                     if loop_id and step_cycle else None), (
            index.loop_item_id(wid, loop_id) if loop_id else None), None
    if kind == "cycle":
        loop_id, ck = value
        return wid, index.cycle_id(wid, loop_id, ck), index.loop_item_id(
            wid, loop_id), None
    if kind == "loop":
        return None, None, None, "slot targets a loop definition node"
    return None, None, None, str(value)


def _build_cursors(index: _SourceIndex, src: sqlite3.Connection,
                   plan: dict) -> None:
    for raw in src.execute(
            "SELECT * FROM role_inbox_cursors "
            "ORDER BY role_slug, task_id, cycle_key"):
        cursor = dict(raw)
        role_slug = str(cursor.get("role_slug") or "")
        task_id = str(cursor.get("task_id") or "")
        cycle_key = str(cursor.get("cycle_key") or "")
        slice_key = str(cursor.get("slice_key") or "")
        source_pk = f"{role_slug}:{task_id}:{cycle_key}"
        workflow_id = None
        slice_id = None
        cycle_id = None
        if cycle_key:
            scope = "cycle"
            task_workflows = index.workflows_by_task.get(task_id) or []
            loops = set()
            for wid in task_workflows:
                loops |= index.cycle_loops.get(wid, {}).get(cycle_key) or set()
            if len(loops) == 1 and len(task_workflows) == 1:
                workflow_id = task_workflows[0]
                cycle_id = index.cycle_id(
                    workflow_id, next(iter(loops)), cycle_key)
            raw_key = f"cycle|{role_slug}|{task_id}|{cycle_key}"
        elif slice_key:
            wid = None
            candidates = _task_workflow_candidates(
                index, index.step_workflows.get(slice_key) or set(), task_id)
            if len(candidates) == 1:
                wid = next(iter(candidates))
            elif len(candidates) > 1:
                _q(plan, workflow_id=None, source_table="role_inbox_cursors",
                   source_pk=source_pk,
                   reason="ambiguous: slice_key exists in multiple workflows",
                   row=cursor)
                continue
            if wid is None:
                task_workflows = index.workflows_by_task.get(task_id) or []
                if len(task_workflows) == 1:
                    wid = task_workflows[0]
                elif len(task_workflows) > 1:
                    _q(plan, workflow_id=None,
                       source_table="role_inbox_cursors", source_pk=source_pk,
                       reason="ambiguous: task has multiple workflows",
                       row=cursor)
                    continue
            if wid is None:
                _q(plan, workflow_id=None, source_table="role_inbox_cursors",
                   source_pk=source_pk,
                   reason="unresolved: workflow for cursor not found",
                   row=cursor)
                continue
            kind, value = index.resolve(
                wid, slice_key=slice_key, cycle_key=None, slice_kind=None)
            if kind == "slice":
                scope = "slice"
                slice_id = value
                workflow_id = wid
                raw_key = f"slice|{role_slug}|{slice_id}"
            elif kind == "cycle":
                loop_id, resolved_key = value
                scope = "cycle"
                workflow_id = wid
                cycle_key = resolved_key
                cycle_id = index.cycle_id(wid, loop_id, resolved_key)
                raw_key = f"cycle|{role_slug}|{task_id}|{cycle_key}"
            elif kind == "loop":
                _q(plan, workflow_id=wid, source_table="role_inbox_cursors",
                   source_pk=source_pk,
                   reason="cursor targets a loop definition node", row=cursor)
                continue
            elif kind == "quarantine":
                _q(plan, workflow_id=wid, source_table="role_inbox_cursors",
                   source_pk=source_pk, reason=value, row=cursor)
                continue
            else:
                scope = "task"
                raw_key = f"task|{role_slug}|{task_id}"
        else:
            scope = "task"
            raw_key = f"task|{role_slug}|{task_id}"
        plan["cursors"].append({
            "cursor_id": "cur_" + hashlib.sha1(
                raw_key.encode("utf-8")).hexdigest()[:20],
            "role_slug": role_slug,
            "scope": scope,
            "task_id": task_id,
            "workflow_id": workflow_id,
            "slice_id": slice_id,
            "cycle_id": cycle_id,
            "cycle_key": cycle_key or None,
            "last_activity_id": int(cursor.get("last_activity_id") or 0),
            "updated_at": str(cursor.get("updated_at") or _STABLE_TS),
        })


def _build_manifests(index: _SourceIndex, src: sqlite3.Connection,
                     plan: dict) -> None:
    columns = {row[1] for row in src.execute("PRAGMA table_info(context_manifests)")}
    has_coords = {"slice_id", "cycle_id", "loop_item_id"} <= columns
    for raw in src.execute("SELECT * FROM context_manifests ORDER BY id"):
        manifest = dict(raw)
        source_pk = str(manifest.get("id"))
        if has_coords and (manifest.get("slice_id")
                           or manifest.get("cycle_id")
                           or manifest.get("loop_item_id")):
            continue  # already carries an explicit address
        slice_key = str(manifest.get("slice_key") or "")
        cycle_key = str(manifest.get("cycle_key") or "")
        if not slice_key and not cycle_key:
            continue  # a task/cic manifest legitimately has no slice address
        workflow_id = str(manifest.get("workflow_id") or "") or None
        task_id = str(manifest.get("task_id") or "") or None
        if workflow_id is None:
            candidates = index.workflows_by_task.get(task_id or "") or []
            if len(candidates) == 1:
                workflow_id = candidates[0]
        if workflow_id is None:
            _q(plan, workflow_id=None, source_table="context_manifests",
               source_pk=source_pk,
               reason="unresolved: manifest workflow cannot be determined",
               row=manifest)
            continue
        kind, value = index.resolve(
            workflow_id, slice_key=slice_key or cycle_key,
            cycle_key=cycle_key or None, slice_kind=None)
        slice_id = cycle_id = loop_item_id = None
        if kind == "slice":
            slice_id = value
        elif kind == "cycle":
            loop_id, ck = value
            loop_item_id = index.loop_item_id(workflow_id, loop_id)
            cycle_id = index.cycle_id(workflow_id, loop_id, ck)
        elif kind == "loop":
            _q(plan, workflow_id=workflow_id, source_table="context_manifests",
               source_pk=source_pk, reason="manifest targets a loop definition node",
               row=manifest)
            continue
        elif kind == "quarantine":
            _q(plan, workflow_id=workflow_id, source_table="context_manifests",
               source_pk=source_pk, reason=value, row=manifest)
            continue
        else:
            continue
        plan["manifests"].append({
            "id": manifest["id"],
            "slice_id": slice_id,
            "cycle_id": cycle_id,
            "loop_item_id": loop_item_id,
        })


def _analyze(src: sqlite3.Connection) -> dict:
    index = _SourceIndex(src)
    plan: dict = {
        "loop_items": [], "cycles": [], "nodes": [], "slices": [],
        "revisions": [], "runs": [], "slots": [], "cursors": [],
        "manifests": [], "quarantine": [],
    }
    _build_loop_items(index, plan)
    _build_cycles(index, plan)
    _build_nodes(index, plan)
    _build_slices(index, plan)
    _build_revisions(index, plan)
    _build_runs(index, src, plan)
    _build_slots(index, src, plan)
    _build_cursors(index, src, plan)
    _build_manifests(index, src, plan)
    return plan


# ---------------------------------------------------------------------------
# Native sessions + secrets policy (Appendix F.5.6)
# ---------------------------------------------------------------------------

_ACTIVE_RUNTIME_STATUSES = frozenset({"starting", "busy"})


def _native_session_state(conn: sqlite3.Connection) -> dict:
    """Describe runtime/native CLI sessions present in the source."""
    tables = set(_table_names(conn))
    state: dict = {"present": False, "source_sessions": 0, "active": []}

    def _column(table: str, name: str, alias: str | None = None) -> str:
        cols = set(_columns(conn, table))
        return f'"{name}" AS "{alias or name}"' if name in cols else \
            f'NULL AS "{alias or name}"'

    if "role_sessions" in tables:
        for row in conn.execute(
                "SELECT role_slug, "
                + _column("role_sessions", "session_id") + ", "
                + _column("role_sessions", "status") + ", "
                + _column("role_sessions", "pid") +
                " FROM role_sessions ORDER BY role_slug"):
            session_id = str(row["session_id"] or "")
            if not session_id:
                continue
            state["present"] = True
            state["source_sessions"] += 1
            status = str(row["status"] or "")
            if status in _ACTIVE_RUNTIME_STATUSES or row["pid"] is not None:
                state["active"].append({
                    "table": "role_sessions",
                    "key": str(row["role_slug"]),
                    "status": status or "unknown",
                    "pid": row["pid"],
                })
    if "role_task_sessions" in tables:
        for row in conn.execute(
                "SELECT role_slug, task_key, "
                + _column("role_task_sessions", "session_id") + ", "
                + _column("role_task_sessions", "status") +
                " FROM role_task_sessions ORDER BY role_slug, task_key"):
            session_id = str(row["session_id"] or "")
            if not session_id:
                continue
            state["present"] = True
            state["source_sessions"] += 1
            status = str(row["status"] or "")
            if status == "busy":
                state["active"].append({
                    "table": "role_task_sessions",
                    "key": f"{row['role_slug']}:{row['task_key']}",
                    "status": status,
                    "pid": None,
                })
    return state


def _native_session_report(state: dict, *, import_native_sessions: bool,
                           verify_native_sessions: bool) -> dict:
    if import_native_sessions and verify_native_sessions:
        mode = "imported_verified"
    elif import_native_sessions:
        mode = "imported"
    else:
        mode = "excluded"
    return {
        "mode": mode,
        "imported": bool(import_native_sessions),
        "verified": bool(import_native_sessions and verify_native_sessions),
        "source_sessions": int(state["source_sessions"]),
        "active_sessions": len(state["active"]),
        "active": list(state["active"]),
        "secrets_excluded": [
            "sessions.token", "role_sessions.token", "mcp_servers.env_json",
            "quarantine.raw_json.session_id",
            "quarantine.raw_json.runtime_id",
        ],
    }


def _apply_plan_session_policy(plan: dict, *,
                               import_native_sessions: bool) -> None:
    """Mirror the target-side native-session policy in the derived slot rows."""
    for slot in plan["slots"]:
        if str(slot.get("status") or "") == "busy":
            # A source process is never alive in the target; require a fresh
            # (or explicitly verified) resume instead of reporting busy.
            slot["status"] = "idle"
        if not import_native_sessions:
            slot["session_id"] = ""
            slot["runtime_id"] = None


def _apply_secret_and_session_policy(conn: sqlite3.Connection, *,
                                     import_native_sessions: bool) -> dict:
    """Scrub cloned credentials and gate native session state.

    Runs only when the base clone actually executed, so a completed migration
    re-run never clears tokens a live v5 target created for itself.
    """
    tables = set(_table_names(conn))
    excluded: list[dict] = []
    imported_sessions = 0
    if "sessions" in tables:
        count = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
        conn.execute("DELETE FROM sessions")
        if count:
            excluded.append({
                "table": "sessions", "column": "token",
                "action": "rows_deleted", "count": count,
            })
    if "role_sessions" in tables:
        if import_native_sessions:
            imported_sessions += conn.execute(
                "SELECT COUNT(*) FROM role_sessions "
                "WHERE COALESCE(session_id,'')<>''").fetchone()[0]
            conn.execute(
                "UPDATE role_sessions SET token=NULL, pid=NULL, "
                "busy_since=NULL, "
                "status=CASE WHEN status IN ('starting','busy') "
                "THEN 'idle' ELSE status END")
        else:
            conn.execute(
                "UPDATE role_sessions SET token=NULL, session_id='', "
                "pid=NULL, busy_since=NULL, status='dead'")
        excluded.append({
            "table": "role_sessions", "column": "token",
            "action": "nulled", "count": None,
        })
    if "role_task_sessions" in tables:
        if import_native_sessions:
            imported_sessions += conn.execute(
                "SELECT COUNT(*) FROM role_task_sessions "
                "WHERE COALESCE(session_id,'')<>''").fetchone()[0]
            conn.execute(
                "UPDATE role_task_sessions SET "
                "status=CASE WHEN status='busy' THEN 'idle' ELSE status END")
        else:
            conn.execute(
                "UPDATE role_task_sessions SET session_id='', runtime_id=NULL, "
                "status=CASE WHEN status='busy' THEN 'idle' ELSE status END")
    if "mcp_servers" in tables:
        conn.execute("UPDATE mcp_servers SET env_json='{}'")
        excluded.append({
            "table": "mcp_servers", "column": "env_json",
            "action": "cleared", "count": None,
        })
    return {"excluded": excluded, "imported_sessions": imported_sessions}


# ---------------------------------------------------------------------------
# Apply
# ---------------------------------------------------------------------------


def _insert_rows(conn: sqlite3.Connection, table: str,
                 rows: list[dict]) -> int:
    written = 0
    for row in rows:
        cols = list(row)
        quoted = ",".join(f'"{c}"' for c in cols)
        placeholders = ",".join("?" for _ in cols)
        cursor = conn.execute(
            f'INSERT INTO "{table}" ({quoted}) VALUES ({placeholders}) '
            "ON CONFLICT DO NOTHING",
            tuple(row[c] for c in cols),
        )
        if cursor.rowcount > 0:
            written += 1
    return written


def _update_run_coords(conn: sqlite3.Connection, rows: list[dict]) -> int:
    written = 0
    for row in rows:
        cursor = conn.execute(
            "UPDATE runs SET slice_id=?, cycle_id=?, loop_item_id=? "
            "WHERE id=? AND NOT (slice_id IS ? AND cycle_id IS ? "
            "AND loop_item_id IS ?)",
            (row["slice_id"], row["cycle_id"], row["loop_item_id"],
             row["id"], row["slice_id"], row["cycle_id"], row["loop_item_id"]),
        )
        if cursor.rowcount > 0:
            written += 1
    return written


def _update_manifest_coords(conn: sqlite3.Connection,
                            rows: list[dict]) -> int:
    written = 0
    for row in rows:
        cursor = conn.execute(
            "UPDATE context_manifests SET slice_id=?, cycle_id=?, "
            "loop_item_id=? WHERE id=? AND NOT (slice_id IS ? AND "
            "cycle_id IS ? AND loop_item_id IS ?)",
            (row["slice_id"], row["cycle_id"], row["loop_item_id"],
             row["id"], row["slice_id"], row["cycle_id"], row["loop_item_id"]),
        )
        if cursor.rowcount > 0:
            written += 1
    return written


def _apply(conn: sqlite3.Connection, plan: dict) -> dict:
    written = {
        "loop_items": _insert_rows(conn, "loop_items", plan["loop_items"]),
        "cycles": _insert_rows(conn, "cycles", plan["cycles"]),
        "workflow_nodes": _insert_rows(conn, "workflow_nodes", plan["nodes"]),
        "workflow_slices": _insert_rows(
            conn, "workflow_slices", plan["slices"]),
        "workflow_revisions": _insert_rows(
            conn, "workflow_revisions", plan["revisions"]),
        "runs": _update_run_coords(conn, plan["runs"]),
        "context_slots": _insert_rows(conn, "context_slots", plan["slots"]),
        "context_inbox_cursors": _insert_rows(
            conn, "context_inbox_cursors", plan["cursors"]),
        "context_manifests": _update_manifest_coords(
            conn, plan["manifests"]),
        QUARANTINE_TABLE: _insert_rows(
            conn, QUARANTINE_TABLE, plan["quarantine"]),
    }
    # Point workflows at the migrated revision when nothing authoritative is
    # set yet.  COALESCE keeps any newer revision binding untouched.
    conn.execute(
        "UPDATE workflows SET approved_revision_id=("
        "  SELECT revision_id FROM workflow_revisions r "
        "  WHERE r.workflow_id=workflows.id AND r.revision_no=1) "
        "WHERE approved_revision_id IS NULL"
    )
    return written


# ---------------------------------------------------------------------------
# Reconciliation (Appendix F.5: row counts, relationships, logical digest)
# ---------------------------------------------------------------------------

#: Additive v5 tables.  A legacy v4 source does not own these rows; when this
#: codebase's v4 schema happens to create them empty they must not be compared
#: as cloned source tables (the conversion plan writes the target's rows).
_V5_TARGET_ONLY_TABLES = frozenset({
    "acceptance_evidence", "agent_evidence", "candidate_versions",
    "cycle_materials", "cycle_split_plans", "cycle_working_sets", "cycles",
    "entry_material_deliveries", "entry_material_reads", "evidence_releases",
    "loop_items", "workflow_meeple_bindings", "workflow_nodes",
    "workflow_revision_meeple_bindings", "workflow_revisions",
    "workflow_shadow_quarantine", "workflow_slices", "work_item_edges",
    "working_set_bindings", "context_slots", "context_inbox_cursors",
    QUARANTINE_TABLE,
})

_LOGICAL_TABLE_SPECS = (
    ("loop_items", "loop_item_id", "loop_items"),
    ("cycles", "cycle_id", "cycles"),
    ("workflow_nodes", "node_id", "nodes"),
    ("workflow_slices", "id", "slices"),
    ("workflow_revisions", "revision_id", "revisions"),
    ("context_slots", "slot_id", "slots"),
    ("context_inbox_cursors", "cursor_id", "cursors"),
    (QUARANTINE_TABLE, "quarantine_id", "quarantine"),
)

_RELATIONSHIP_CHECKS = (
    (
        "loop_items.parent_loop_item_id -> loop_items.loop_item_id",
        'SELECT COUNT(*) FROM loop_items c LEFT JOIN loop_items p '
        'ON c.parent_loop_item_id=p.loop_item_id '
        'WHERE c.parent_loop_item_id IS NOT NULL AND p.loop_item_id IS NULL',
    ),
    (
        "loop_items.containing_cycle_id -> cycles.cycle_id",
        'SELECT COUNT(*) FROM loop_items c LEFT JOIN cycles p '
        'ON c.containing_cycle_id=p.cycle_id '
        'WHERE c.containing_cycle_id IS NOT NULL AND p.cycle_id IS NULL',
    ),
    (
        "loop_items.workflow_id -> workflows.id",
        'SELECT COUNT(*) FROM loop_items c LEFT JOIN workflows p '
        'ON c.workflow_id=p.id WHERE p.id IS NULL',
    ),
    (
        "cycles.loop_item_id -> loop_items.loop_item_id",
        'SELECT COUNT(*) FROM cycles c LEFT JOIN loop_items p '
        'ON c.loop_item_id=p.loop_item_id WHERE p.loop_item_id IS NULL',
    ),
    (
        "cycles.workflow_id -> workflows.id",
        'SELECT COUNT(*) FROM cycles c LEFT JOIN workflows p '
        'ON c.workflow_id=p.id WHERE p.id IS NULL',
    ),
    (
        "workflow_nodes.parent_node_id -> workflow_nodes.node_id",
        'SELECT COUNT(*) FROM workflow_nodes c LEFT JOIN workflow_nodes p '
        'ON c.parent_node_id=p.node_id '
        'WHERE c.parent_node_id IS NOT NULL AND p.node_id IS NULL',
    ),
    (
        "workflow_nodes.loop_item_id -> loop_items.loop_item_id",
        'SELECT COUNT(*) FROM workflow_nodes c LEFT JOIN loop_items p '
        'ON c.loop_item_id=p.loop_item_id '
        'WHERE c.loop_item_id IS NOT NULL AND p.loop_item_id IS NULL',
    ),
    (
        "workflow_slices.workflow_id -> workflows.id",
        'SELECT COUNT(*) FROM workflow_slices c LEFT JOIN workflows p '
        'ON c.workflow_id=p.id WHERE p.id IS NULL',
    ),
    (
        "workflow_slices.cycle_id -> cycles.cycle_id",
        'SELECT COUNT(*) FROM workflow_slices c LEFT JOIN cycles p '
        'ON c.cycle_id=p.cycle_id '
        'WHERE c.cycle_id IS NOT NULL AND p.cycle_id IS NULL',
    ),
    (
        "workflow_slices.loop_item_id -> loop_items.loop_item_id",
        'SELECT COUNT(*) FROM workflow_slices c LEFT JOIN loop_items p '
        'ON c.loop_item_id=p.loop_item_id '
        'WHERE c.loop_item_id IS NOT NULL AND p.loop_item_id IS NULL',
    ),
    (
        "workflow_slices.loop_slice_requires_cycle_and_loop",
        "SELECT COUNT(*) FROM workflow_slices WHERE slice_kind='loop_slice' "
        "AND (cycle_id IS NULL OR loop_item_id IS NULL)",
    ),
    (
        "workflow_revisions.workflow_id -> workflows.id",
        'SELECT COUNT(*) FROM workflow_revisions c LEFT JOIN workflows p '
        'ON c.workflow_id=p.id WHERE p.id IS NULL',
    ),
    (
        "runs.slice_id -> workflow_slices.slice_id",
        'SELECT COUNT(*) FROM runs c LEFT JOIN workflow_slices p '
        'ON c.slice_id=p.slice_id '
        'WHERE c.slice_id IS NOT NULL AND p.slice_id IS NULL',
    ),
    (
        "runs.cycle_id -> cycles.cycle_id",
        'SELECT COUNT(*) FROM runs c LEFT JOIN cycles p '
        'ON c.cycle_id=p.cycle_id '
        'WHERE c.cycle_id IS NOT NULL AND p.cycle_id IS NULL',
    ),
    (
        "runs.loop_item_id -> loop_items.loop_item_id",
        'SELECT COUNT(*) FROM runs c LEFT JOIN loop_items p '
        'ON c.loop_item_id=p.loop_item_id '
        'WHERE c.loop_item_id IS NOT NULL AND p.loop_item_id IS NULL',
    ),
    (
        "context_slots.workflow_id -> workflows.id",
        'SELECT COUNT(*) FROM context_slots c LEFT JOIN workflows p '
        'ON c.workflow_id=p.id '
        'WHERE c.workflow_id IS NOT NULL AND p.id IS NULL',
    ),
    (
        "context_slots.slice_id -> workflow_slices.slice_id",
        'SELECT COUNT(*) FROM context_slots c LEFT JOIN workflow_slices p '
        'ON c.slice_id=p.slice_id '
        'WHERE c.slice_id IS NOT NULL AND p.slice_id IS NULL',
    ),
    (
        "context_slots.cycle_id -> cycles.cycle_id",
        'SELECT COUNT(*) FROM context_slots c LEFT JOIN cycles p '
        'ON c.cycle_id=p.cycle_id '
        'WHERE c.cycle_id IS NOT NULL AND p.cycle_id IS NULL',
    ),
    (
        "context_slots.loop_item_id -> loop_items.loop_item_id",
        'SELECT COUNT(*) FROM context_slots c LEFT JOIN loop_items p '
        'ON c.loop_item_id=p.loop_item_id '
        'WHERE c.loop_item_id IS NOT NULL AND p.loop_item_id IS NULL',
    ),
    (
        "context_inbox_cursors.slice_id -> workflow_slices.slice_id",
        'SELECT COUNT(*) FROM context_inbox_cursors c '
        'LEFT JOIN workflow_slices p ON c.slice_id=p.slice_id '
        'WHERE c.slice_id IS NOT NULL AND p.slice_id IS NULL',
    ),
    (
        "context_inbox_cursors.cycle_id -> cycles.cycle_id",
        'SELECT COUNT(*) FROM context_inbox_cursors c '
        'LEFT JOIN cycles p ON c.cycle_id=p.cycle_id '
        'WHERE c.cycle_id IS NOT NULL AND p.cycle_id IS NULL',
    ),
    (
        "context_manifests.slice_id -> workflow_slices.slice_id",
        'SELECT COUNT(*) FROM context_manifests c '
        'LEFT JOIN workflow_slices p ON c.slice_id=p.slice_id '
        'WHERE c.slice_id IS NOT NULL AND p.slice_id IS NULL',
    ),
    (
        "context_manifests.cycle_id -> cycles.cycle_id",
        'SELECT COUNT(*) FROM context_manifests c '
        'LEFT JOIN cycles p ON c.cycle_id=p.cycle_id '
        'WHERE c.cycle_id IS NOT NULL AND p.cycle_id IS NULL',
    ),
    (
        "context_manifests.loop_item_id -> loop_items.loop_item_id",
        'SELECT COUNT(*) FROM context_manifests c '
        'LEFT JOIN loop_items p ON c.loop_item_id=p.loop_item_id '
        'WHERE c.loop_item_id IS NOT NULL AND p.loop_item_id IS NULL',
    ),
)


def _canonical_digest(name: str, rows: Iterable[dict]) -> str:
    digest = hashlib.sha256()
    lines: list[str] = []
    columns: set[str] = set()
    rows = list(rows)
    for row in rows:
        columns.update(row.keys())
    ordered = sorted(columns)
    for row in rows:
        lines.append(json.dumps(
            {column: row.get(column) for column in ordered},
            ensure_ascii=False, sort_keys=True, default=str))
    lines.sort()
    digest.update(f"{name}|{len(lines)}\n".encode("utf-8"))
    for line in lines:
        digest.update(line.encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def _logical_digest(payload: dict[str, list[dict]]) -> str:
    digest = hashlib.sha256()
    for name in sorted(payload):
        digest.update(
            f"{name}:{_canonical_digest(name, payload[name])}\n".encode("utf-8"))
    return digest.hexdigest()


def _plan_logical_payload(plan: dict) -> dict[str, list[dict]]:
    payload = {
        table: plan[plan_key]
        for table, _pk, plan_key in _LOGICAL_TABLE_SPECS
    }
    payload["runs"] = plan["runs"]
    payload["context_manifests"] = plan["manifests"]
    return payload


def _target_logical_payload(tgt: sqlite3.Connection,
                            plan: dict) -> dict[str, list[dict]]:
    payload: dict[str, list[dict]] = {}
    for table, pk, plan_key in _LOGICAL_TABLE_SPECS:
        expected = plan[plan_key]
        ids = {str(row[pk]) for row in expected}
        columns = sorted(expected[0].keys()) if expected else []
        rows = []
        if ids and columns:
            for row in tgt.execute(f'SELECT * FROM "{table}"'):
                if str(row[pk]) in ids:
                    rows.append({column: row[column] for column in columns})
        payload[table] = rows
    for table, plan_key in (("runs", "runs"),
                            ("context_manifests", "manifests")):
        expected = plan[plan_key]
        ids = {str(row["id"]) for row in expected}
        columns = ["id", "slice_id", "cycle_id", "loop_item_id"]
        rows = []
        if ids:
            for row in tgt.execute(f'SELECT * FROM "{table}"'):
                if str(row["id"]) in ids:
                    rows.append({column: row[column] for column in columns})
        payload[table] = rows
    return payload


def _relationship_report(tgt: sqlite3.Connection) -> dict:
    checks: list[dict] = []
    orphans: list[dict] = []
    errors: list[dict] = []
    for name, sql in _RELATIONSHIP_CHECKS:
        try:
            count = int(tgt.execute(sql).fetchone()[0])
        except sqlite3.Error as exc:
            errors.append({"relationship": name, "error": str(exc)})
            checks.append({
                "name": name, "checked": False,
                "reason": f"check failed: {exc}",
            })
            continue
        checks.append({"name": name, "checked": True, "orphans": count})
        if count:
            orphans.append({"relationship": name, "orphans": count})
    return {
        "ok": not orphans and not errors,
        "checks": checks,
        "orphans": orphans,
        "errors": errors,
    }


def _source_comparison(src: sqlite3.Connection, tgt: sqlite3.Connection, *,
                       import_native_sessions: bool) -> dict:
    skipped = _skipped_schema_names(src) | _V5_TARGET_ONLY_TABLES
    source_tables = [t for t in _table_names(src) if t not in skipped]
    target_tables = set(_table_names(tgt))
    excluded: dict[str, set[str]] = {
        "workflows": {"approved_revision_id"},
        # Cloning Steps/Slices invalidates dispatch. Compare ownership, not
        # the source process's obsolete invalidation token.
        "workflow_schedule": {"version"},
        "mcp_servers": set(SECRET_COLUMNS["mcp_servers"]),
    }
    if import_native_sessions:
        excluded["role_sessions"] = {"token", "pid", "busy_since", "status"}
        excluded["role_task_sessions"] = {"status"}
    else:
        excluded["role_sessions"] = {
            "token", "session_id", "pid", "busy_since", "status"}
        excluded["role_task_sessions"] = {
            "session_id", "runtime_id", "status"}
    for table in ("runs", "context_manifests"):
        excluded[table] = {"slice_id", "cycle_id", "loop_item_id"}

    row_counts: dict[str, dict] = {}
    row_digests: dict[str, dict] = {}
    mismatches: list[dict] = []
    for table in source_tables:
        source_rows = [dict(row) for row in src.execute(f'SELECT * FROM "{table}"')]
        if table == "sessions":
            # Tokens are credentials: source rows must never be copied.
            source_tokens = {
                str(row.get("token")) for row in source_rows
                if row.get("token")
            }
            target_rows = []
            if "sessions" in target_tables:
                target_rows = [
                    dict(row) for row in tgt.execute('SELECT * FROM "sessions"')]
            leaked = sum(
                1 for row in target_rows
                if str(row.get("token")) in source_tokens)
            ok = leaked == 0
            row_counts[table] = {
                "source": len(source_rows), "target": len(target_rows),
                "ok": ok, "policy": "secrets-excluded",
            }
            if not ok:
                mismatches.append({
                    "table": table, "kind": "secret_leak",
                    "leaked_rows": leaked,
                    "message": "source session tokens were copied to the target",
                })
            continue
        if table not in target_tables:
            row_counts[table] = {
                "source": len(source_rows), "target": 0, "ok": False}
            mismatches.append({
                "table": table, "kind": "missing_table",
                "message": "source table was not created in the target",
            })
            continue
        target_rows = [dict(row) for row in tgt.execute(f'SELECT * FROM "{table}"')]
        skipped_columns = excluded.get(table, set())
        target_columns = set(_columns(tgt, table))
        source_columns = [
            column for column in _columns(src, table)
            if column in target_columns and column not in skipped_columns
        ]

        if table == "settings":
            # The target adds migration markers and (by design) bumps
            # schema.version; every source key/value must still survive.
            target_map = {row["key"]: row["value"] for row in target_rows}
            missing = [
                row["key"] for row in source_rows
                if row["key"] != "schema.version"
                and target_map.get(row["key"]) != row["value"]
            ]
            ok = not missing
            row_counts[table] = {
                "source": len(source_rows), "target": len(target_rows),
                "ok": ok,
            }
            if not ok:
                mismatches.append({
                    "table": table, "kind": "missing_settings",
                    "keys": sorted(missing),
                })
            continue

        ok = len(source_rows) == len(target_rows)
        row_counts[table] = {
            "source": len(source_rows), "target": len(target_rows), "ok": ok,
        }
        if not ok:
            mismatches.append({
                "table": table, "kind": "row_count",
                "source": len(source_rows), "target": len(target_rows),
            })
        if not source_columns:
            continue
        source_digest = _canonical_digest(
            table, (
                {column: row.get(column) for column in source_columns}
                for row in source_rows))
        target_digest = _canonical_digest(
            table, (
                {column: row.get(column) for column in source_columns}
                for row in target_rows))
        digest_ok = source_digest == target_digest
        row_digests[table] = {
            "source": source_digest, "target": target_digest,
            "ok": digest_ok, "columns": source_columns,
        }
        if not digest_ok:
            mismatches.append({
                "table": table, "kind": "row_digest",
                "message": "source row content was not preserved in the target",
            })
    return {
        "ok": not mismatches,
        "row_counts": row_counts,
        "row_digests": row_digests,
        "mismatches": mismatches,
    }


def reconcile_target(src: sqlite3.Connection, tgt: sqlite3.Connection, *,
                     plan: dict, fingerprint: str,
                     import_native_sessions: bool) -> dict:
    """Compare a converted target with its source and the migration plan."""
    source_report = _source_comparison(
        src, tgt, import_native_sessions=import_native_sessions)
    relationship_report = _relationship_report(tgt)
    expected_payload = _plan_logical_payload(plan)
    target_payload = _target_logical_payload(tgt, plan)
    expected_digest = _logical_digest(expected_payload)
    target_digest = _logical_digest(target_payload)
    digest_ok = expected_digest == target_digest
    mismatches = list(source_report["mismatches"])
    if not relationship_report["ok"]:
        mismatches.extend(
            {"kind": "orphan_relationship", **item}
            for item in relationship_report["orphans"])
        mismatches.extend(
            {"kind": "relationship_check_failed", **item}
            for item in relationship_report["errors"])
    missing_tables = [
        table for table, _pk, _key in _LOGICAL_TABLE_SPECS
        if table not in set(_table_names(tgt))
    ]
    target_version_raw = _setting(tgt, "schema.version")
    try:
        target_version = (
            int(str(target_version_raw).strip())
            if target_version_raw is not None else None)
    except (TypeError, ValueError):
        target_version = None
    version_ok = target_version == TARGET_VERSION
    if not version_ok:
        mismatches.append({
            "kind": "schema_version",
            "expected": TARGET_VERSION,
            "target": target_version,
            "message": "target schema.version does not match the target model",
        })
    target_state = _setting(tgt, STATE_MARKER)
    state_ok = target_state == "applied"
    if not state_ok:
        mismatches.append({
            "kind": "migration_state",
            "expected": "applied",
            "target": target_state,
            "message": "target is missing the completed migration marker",
        })
    target_source = _setting(tgt, SOURCE_MARKER)
    source_ok = target_source is None or target_source == fingerprint
    if not source_ok:
        mismatches.append({
            "kind": "source_fingerprint",
            "expected": fingerprint,
            "target": target_source,
            "message": "target was converted from a different source",
        })
    if digest_ok:
        expected_ids = {
            (table, str(row[pk]))
            for table, pk, plan_key in _LOGICAL_TABLE_SPECS
            for row in plan[plan_key]
        }
        target_ids = {
            (table, str(row[pk]))
            for table, pk, _key in _LOGICAL_TABLE_SPECS
            for row in target_payload[table]
        }
        if expected_ids != target_ids:
            digest_ok = False
    if not digest_ok:
        mismatches.append({
            "kind": "logical_digest",
            "expected": expected_digest,
            "target": target_digest,
            "missing_tables": missing_tables,
            "message": "derived v5 rows did not match the conversion plan",
        })
    derived_counts = {
        table: int(tgt.execute(
            f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
        for table, _pk, _key in _LOGICAL_TABLE_SPECS
    }
    return {
        "ok": (source_report["ok"] and relationship_report["ok"] and digest_ok
               and version_ok and state_ok and source_ok),
        "source_sha256": fingerprint,
        "target_schema_version": target_version,
        "migration_state": target_state,
        "row_counts": source_report["row_counts"],
        "derived_counts": derived_counts,
        "row_digests": source_report["row_digests"],
        "relationships": relationship_report,
        "logical_digest": {
            "algorithm": "sha256",
            "expected": expected_digest,
            "target": target_digest,
            "ok": digest_ok,
            "tables": [table for table, _pk, _key in _LOGICAL_TABLE_SPECS]
            + ["runs", "context_manifests"],
        },
        "mismatches": mismatches,
    }


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def _validate_source(path: Path) -> None:
    if not path.exists():
        raise MigrationError(f"source database does not exist: {path}")
    if not path.is_file():
        raise MigrationError(f"source is not a file: {path}")
    try:
        conn = _connect_ro(path)
    except sqlite3.Error as exc:
        raise MigrationError(f"cannot open source read-only: {exc}") from exc
    try:
        tables = set(_table_names(conn))
        missing = {"workflows", "workflow_steps"} - tables
        if missing:
            raise MigrationError(
                "source is not a v4 Anvil database (missing: "
                + ", ".join(sorted(missing)) + ")")
        version = _setting(conn, "schema.version")
        if version is not None:
            try:
                numeric = int(version)
            except (TypeError, ValueError):
                raise MigrationError(f"invalid source schema.version: {version}")
            if numeric > 4:
                raise MigrationError(
                    f"source schema.version={numeric} is newer than v4")
    finally:
        conn.close()


def _write_json(path: str | None, payload: Any) -> None:
    if not path:
        return
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2,
                  default=str, sort_keys=True)
        handle.write("\n")


def _summary(source: Path, target: Path, plan: dict, written: dict | None,
             dry_run: bool, fingerprint: str, *,
             native_sessions: dict, reconciliation: dict) -> dict:
    counts: dict[str, dict] = {}
    written_keys = {
        "loop_items": "loop_items", "cycles": "cycles",
        "nodes": "workflow_nodes", "slices": "workflow_slices",
        "revisions": "workflow_revisions", "runs": "runs",
        "slots": "context_slots", "cursors": "context_inbox_cursors",
        "manifests": "context_manifests",
    }
    for key, written_key in written_keys.items():
        counts[key] = {"planned": len(plan[key])}
        if written is not None:
            counts[key]["written"] = written.get(written_key, 0)
    if dry_run:
        migration_status = "planned"
    elif reconciliation.get("ok", True):
        migration_status = "applied"
    else:
        migration_status = "reconcile_failed"
    migration_state = {
        "status": migration_status,
        "state": migration_status,
        "source_sha256": fingerprint,
        "target_version": TARGET_VERSION,
        "target_schema_version": (
            None if dry_run
            else reconciliation.get("target_schema_version", TARGET_VERSION)),
        "source_unchanged": True,
        "reconciled": bool(reconciliation.get("ok", True)),
    }
    return {
        "source": str(source),
        "target": str(target),
        "dry_run": dry_run,
        "source_sha256": fingerprint,
        "target_version": TARGET_VERSION,
        "counts": counts,
        "quarantined": len(plan["quarantine"]),
        "quarantine": [
            {
                "source_table": item["source_table"],
                "source_pk": item["source_pk"],
                "workflow_id": item["workflow_id"],
                "reason": item["reason"],
            }
            for item in plan["quarantine"]
        ],
        "native_sessions": native_sessions,
        "reconciliation": reconciliation,
        "migration_state": migration_state,
        "ok": bool(reconciliation.get("ok", True)),
    }


def _quarantine_payload(plan: dict) -> list[dict]:
    return [
        {
            "source_table": item["source_table"],
            "source_pk": item["source_pk"],
            "workflow_id": item["workflow_id"],
            "reason": item["reason"],
            "raw": json.loads(item["raw_json"]),
        }
        for item in plan["quarantine"]
    ]


def migrate_offline(source: str | Path, target: str | Path, *,
                    dry_run: bool = False,
                    report_path: str | Path | None = None,
                    quarantine_path: str | Path | None = None,
                    reconcile: bool = True,
                    import_native_sessions: bool = False,
                    verify_native_sessions: bool = False) -> dict:
    """Convert a standalone v4 Anvil database into a v5 target.

    ``source`` is opened read-only and is never modified.  ``target`` is
    created (or reused) and only written when ``dry_run`` is false.  The
    returned summary is also written to ``report_path`` when supplied;
    quarantined rows are written to ``quarantine_path``.

    Native CLI session identities are *excluded* by default.  Passing
    ``import_native_sessions`` copies restorable session ids as a best-effort
    import, but refuses to proceed while a source session is active unless
    ``verify_native_sessions`` explicitly confirms the resume.  Credentials
    (session tokens, MCP environment variables) are never copied.

    ``reconcile`` compares source/target row counts, key relationships and a
    stable logical digest; ``summary["ok"]`` is ``False`` on mismatches so the
    CLI can exit non-zero.
    """
    if verify_native_sessions and not import_native_sessions:
        raise MigrationError(
            "verify_native_sessions requires import_native_sessions")
    source_path = Path(source).expanduser()
    target_path = Path(target).expanduser()
    if source_path.resolve() == target_path.resolve():
        raise MigrationError("source and target must be different files")
    _validate_source(source_path)

    fingerprint = _file_sha256(source_path)
    src = _connect_ro(source_path)
    try:
        native_state = _native_session_state(src)
        plan = _analyze(src)
    finally:
        src.close()
    if _file_sha256(source_path) != fingerprint:
        raise MigrationError("source database changed while it was read")
    target_info = validate_target(target_path, source_path, fingerprint)
    if (import_native_sessions and native_state["active"]
            and not verify_native_sessions):
        raise MigrationError(
            "source has active native sessions; pass "
            "--verify-native-sessions (verify_native_sessions=True) to confirm "
            "that resuming them is intended, or leave native session import "
            "disabled")
    _apply_plan_session_policy(
        plan, import_native_sessions=import_native_sessions)
    native_sessions = _native_session_report(
        native_state, import_native_sessions=import_native_sessions,
        verify_native_sessions=verify_native_sessions)

    written = None
    pre_reconciliation: dict | None = None
    if not dry_run:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_existed = bool(
            target_info.get("exists") and not target_info.get("empty"))
        created_target = not target_existed
        failed_write = False
        try:
            tgt = sqlite3.connect(str(target_path))
        except sqlite3.Error as exc:
            if created_target:
                for suffix in ("", "-wal", "-shm", "-journal"):
                    try:
                        Path(f"{target_path}{suffix}").unlink()
                    except FileNotFoundError:
                        pass
            raise MigrationError(
                f"cannot open target database: {exc}") from exc
        tgt.row_factory = sqlite3.Row
        try:
            tgt.execute("PRAGMA foreign_keys=OFF")
            tgt.execute("BEGIN IMMEDIATE")
            prior_state = _setting(tgt, STATE_MARKER)
            prior_source = _setting(tgt, SOURCE_MARKER)
            # A previously completed target from this source is a resume or a
            # re-run; reconciliation mismatches are reported (fail-closed via
            # summary/exit code) rather than aborting an already-applied target.
            is_resume = bool(
                prior_state == "applied"
                and (prior_source is None or prior_source == fingerprint))
            # Clone from a fresh read-only handle inside the transaction.
            # The fingerprint includes the session policy so a policy change
            # re-runs the (idempotent) clone and re-applies scrubbing.
            clone_fingerprint = (
                fingerprint + "|native="
                + ("import" if import_native_sessions else "off"))
            clone_src = _connect_ro(source_path)
            try:
                clone_ran = _clone_source(
                    clone_src, tgt, clone_fingerprint)
            finally:
                clone_src.close()
            _ensure_target_schema(tgt)
            if clone_ran:
                policy = _apply_secret_and_session_policy(
                    tgt, import_native_sessions=import_native_sessions)
                native_sessions["excluded_rows"] = policy["excluded"]
                native_sessions["imported_sessions"] = policy[
                    "imported_sessions"]
                _set_setting(tgt, NATIVE_SESSION_MARKER, native_sessions["mode"])
            _set_setting(tgt, "schema.version", str(TARGET_VERSION))
            _set_setting(tgt, TARGET_MARKER, str(TARGET_VERSION))
            _set_setting(tgt, SOURCE_MARKER, fingerprint)
            _set_setting(tgt, STATE_MARKER, "applied")
            written = _apply(tgt, plan)
            if _file_sha256(source_path) != fingerprint:
                raise MigrationError(
                    "source database changed during migration")
            if reconcile and not is_resume:
                # Fresh/partial target: reconcile inside the same transaction
                # so an unreconciled conversion rolls back fail-closed.
                rec_src = _connect_ro(source_path)
                try:
                    pre_reconciliation = reconcile_target(
                        rec_src, tgt, plan=plan, fingerprint=fingerprint,
                        import_native_sessions=import_native_sessions)
                finally:
                    rec_src.close()
                if not pre_reconciliation.get("ok"):
                    kinds = sorted({
                        str(item.get("kind") or "mismatch")
                        for item in pre_reconciliation.get("mismatches", [])})
                    raise MigrationError(
                        "reconciliation failed; target was not committed ("
                        + ", ".join(kinds) + ")")
            tgt.commit()
        except MigrationError:
            failed_write = True
            try:
                tgt.rollback()
            except sqlite3.Error:
                pass
            raise
        except sqlite3.Error as exc:
            failed_write = True
            try:
                tgt.rollback()
            except sqlite3.Error:
                pass
            raise MigrationError(f"target write failed: {exc}") from exc
        except BaseException:
            failed_write = True
            try:
                tgt.rollback()
            except sqlite3.Error:
                pass
            raise
        finally:
            tgt.close()
            if failed_write and created_target:
                for suffix in ("", "-wal", "-shm", "-journal"):
                    try:
                        Path(f"{target_path}{suffix}").unlink()
                    except FileNotFoundError:
                        pass

        after = _file_sha256(source_path)
        if after != fingerprint:
            raise MigrationError("source database changed during migration")

    if dry_run:
        reconciliation = {
            "ok": True,
            "mode": "dry-run",
            "skipped": "dry-run has no target to reconcile",
            "logical_digest": {
                "algorithm": "sha256",
                "expected": _logical_digest(_plan_logical_payload(plan)),
            },
        }
    elif pre_reconciliation is not None:
        reconciliation = pre_reconciliation
        reconciliation["mode"] = "applied"
        reconciliation.setdefault("atomic", True)
    elif reconcile:
        src = _connect_ro(source_path)
        tgt = sqlite3.connect(str(target_path))
        try:
            tgt.row_factory = sqlite3.Row
            reconciliation = reconcile_target(
                src, tgt, plan=plan, fingerprint=fingerprint,
                import_native_sessions=import_native_sessions)
            reconciliation["mode"] = "applied"
            if _file_sha256(source_path) != fingerprint:
                raise MigrationError(
                    "source database changed during reconciliation")
        except sqlite3.Error as exc:
            reconciliation = {
                "ok": False, "mode": "applied",
                "target_schema_version": TARGET_VERSION,
                "migration_state": "applied",
                "mismatches": [{
                    "kind": "reconciliation_failed", "message": str(exc)}],
            }
        finally:
            tgt.close()
            src.close()
    else:
        reconciliation = {
            "ok": True, "mode": "applied", "skipped": "reconcile disabled"}

    summary = _summary(source_path, target_path, plan, written, dry_run,
                       fingerprint, native_sessions=native_sessions,
                       reconciliation=reconciliation)
    _write_json(report_path, summary)
    _write_json(quarantine_path, _quarantine_payload(plan))
    return summary


def repair_revision_approvers(conn: sqlite3.Connection,
                              workflow_id: str | None = None) -> int:
    """Backfill ``approved_by='migration'`` sentinels from v4 audit rows.

    The converter used to synthesize revisions without an approver identity.
    This idempotently recovers it for already-converted databases.
    """
    try:
        index = _SourceIndex(conn)
    except sqlite3.Error:
        return 0
    sql = ("SELECT revision_id, workflow_id FROM workflow_revisions "
           "WHERE approved_by='migration'")
    params: tuple[Any, ...] = ()
    if workflow_id:
        sql += " AND workflow_id=?"
        params = (workflow_id,)
    repaired = 0
    try:
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.Error:
        return 0
    for row in rows:
        workflow = index.workflows.get(str(row["workflow_id"]))
        if workflow is None:
            continue
        approver = _approver_for(index, workflow)
        if approver == "migration":
            continue
        conn.execute(
            "UPDATE workflow_revisions SET approved_by=? WHERE revision_id=? "
            "AND approved_by='migration'",
            (approver, row["revision_id"]))
        repaired += 1
    return repaired
