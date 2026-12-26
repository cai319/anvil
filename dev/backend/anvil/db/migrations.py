"""Idempotent schema migrations for the SQLite state layer."""
from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
from datetime import datetime, timezone

from .constants import _add_column, _has_column, _set_setting, _setting
from .ddl import (
    CONTEXT_FIT_ANOMALIES_SCHEMA,
    CONTEXT_FIT_STEP_OVERRIDES_SCHEMA,
    CONTEXT_REMEDIATIONS_SCHEMA,
    EVAL_REPLAY_CACHE_SCHEMA,
    HUMAN_TODOS_SCHEMA,
    ISSUE_BOARD_SCHEMA,
    QUALITY_REVIEW_DDL,
    MENTION_DELIVERIES_SCHEMA,
    ROLE_EVALUATIONS_SCHEMA,
    RSI_OBSERVATIONS_SCHEMA,
    RUN_DELIVERIES_SCHEMA,
    TASK_DELIVERABLES_SCHEMA,
)
from .fts import (
    _ensure_repo_knowledge_fts,
    _ensure_task_knowledge_fts,
    _ensure_workspace_knowledge_fts,
)
from .queries import (
    _SLICE_CYCLE_COMPAT_TABLES,
    _cycle_column,
    backfill_slice_cycle_keys,
)
from .. import lesson_identity
from ..lesson_files import rebuild_all_lesson_files
from ..source_ids import (
    PROVENANCE_ALIASES,
    SOURCE_IDS,
    UNIQUE_SHAPE_SOURCES,
)

logger = logging.getLogger("anvil.db")


def _migrate_channel_knowledge_v1(conn: sqlite3.Connection) -> None:
    """v1.30 频道知识作用域基座：列、参与者、知识表与 FTS。"""
    if _setting(conn, "schema.channel_knowledge_v1"):
        return
    column_specs = [
        ("workspaces", "knowledge_repo TEXT"),
        ("tasks", "archived_at TEXT"),
        ("notes", "title TEXT"),
        ("notes", "tldr TEXT"),
        ("notes", "fields_json TEXT NOT NULL DEFAULT '{}'"),
        ("notes", "practice_task_id TEXT"),
        ("notes", "practice_run_id TEXT"),
        ("notes", "outcome TEXT"),
        ("notes", "verified_at TEXT"),
        ("notes", "status TEXT NOT NULL DEFAULT 'active'"),
        ("notes", "source_knowledge_json TEXT NOT NULL DEFAULT '[]'"),
        ("lessons", "title TEXT"),
        ("lessons", "tldr TEXT"),
        ("lessons", "fields_json TEXT NOT NULL DEFAULT '{}'"),
        ("memories", "title TEXT"),
        ("memories", "tldr TEXT"),
        ("memories", "fields_json TEXT NOT NULL DEFAULT '{}'"),
        ("memories", "practice_task_id TEXT"),
        ("memories", "practice_run_id TEXT"),
        ("memories", "outcome TEXT"),
        ("memories", "verified_at TEXT"),
        ("memories", "status TEXT NOT NULL DEFAULT 'active'"),
        ("memories", "source_knowledge_json TEXT NOT NULL DEFAULT '[]'"),
    ]
    for table, spec in column_specs:
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {spec}")
        except sqlite3.OperationalError:
            pass
    try:
        conn.execute(
            "INSERT OR IGNORE INTO workspace_participants (workspace_id, role_slug, joined_at) "
            "SELECT workspace_id, role_slug, joined_at FROM workspace_members"
        )
    except sqlite3.OperationalError:
        pass
    # 旧知识回填可读标题/摘要；正文仍是 content。
    for table in ("notes", "lessons", "memories"):
        try:
            rows = conn.execute(
                f"SELECT id, content FROM {table} WHERE title IS NULL OR title=''"
            ).fetchall()
            for row in rows:
                text = (row["content"] or "").strip()
                title = text.splitlines()[0][:80] if text else ""
                tldr = " ".join(text.split())[:200]
                conn.execute(
                    f"UPDATE {table} SET title=?, tldr=? WHERE id=?",
                    (title, tldr, row["id"]),
                )
        except sqlite3.OperationalError:
            pass
    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_tasks_status_archived ON tasks(status, archived_at)",
        "CREATE INDEX IF NOT EXISTS idx_notes_role_status ON notes(role_slug, status, updated_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_workspace_knowledge_ws_status "
        "ON workspace_knowledge(workspace_id, status, kind, created_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_workspace_knowledge_repo_status "
        "ON workspace_knowledge(repo, status)",
        "CREATE INDEX IF NOT EXISTS idx_task_knowledge_task_status "
        "ON task_knowledge(task_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_task_knowledge_parent_status "
        "ON task_knowledge(parent_task_id, status)",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass
    _ensure_workspace_knowledge_fts(conn)
    _ensure_task_knowledge_fts(conn)
    _set_setting(conn, "schema.channel_knowledge_v1", "1")
    conn.commit()


def _migrate_channel_knowledge_harvest_v2(conn: sqlite3.Connection) -> None:
    """v2：唯一索引只约束“收割行”（supersedes_id IS NULL）。

    必须独立于 v1 标记执行：v1.30.0–v1.30.8 的库已有 `schema.channel_knowledge_v1`
    标记，但旧唯一索引没有谓词；若放进 v1 的早退分支，升级库永远不会重建索引，
    已批准卡生成同内容新提案时会撞 UNIQUE 约束。
    """
    if _setting(conn, "schema.workspace_knowledge_harvest_v2"):
        return
    try:
        conn.execute("DROP INDEX IF EXISTS idx_workspace_knowledge_harvest")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_workspace_knowledge_harvest "
            "ON workspace_knowledge(workspace_id, source_task_id, kind, content_hash) "
            "WHERE source_task_id IS NOT NULL AND content_hash IS NOT NULL "
            "AND supersedes_id IS NULL")
    except sqlite3.OperationalError:
        pass
    _set_setting(conn, "schema.workspace_knowledge_harvest_v2", "1")
    conn.commit()


def _migrate_finding_external_submit_v1(conn: sqlite3.Connection) -> None:
    """问题板 finding → 外部问题跟踪服务器的提交历史与最新外部引用。"""
    if _setting(conn, "schema.finding_external_submit_v1"):
        return
    for spec in (
        "external_id TEXT",
        "external_source TEXT",
        "external_submitted_at TEXT",
    ):
        try:
            conn.execute(f"ALTER TABLE task_findings ADD COLUMN {spec}")
        except sqlite3.OperationalError:
            pass
    try:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS task_finding_submissions (
                id           TEXT PRIMARY KEY,
                task_id      TEXT NOT NULL,
                finding_id   TEXT NOT NULL,
                source       TEXT NOT NULL,
                external_id  TEXT,
                status       TEXT NOT NULL,
                error        TEXT,
                request_json TEXT NOT NULL DEFAULT '{}',
                response_json TEXT NOT NULL DEFAULT '{}',
                submitted_by TEXT,
                created_at   TEXT NOT NULL
            )""")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_task_finding_submissions "
            "ON task_finding_submissions(task_id, finding_id, created_at DESC)")
    except sqlite3.OperationalError:
        pass
    _set_setting(conn, "schema.finding_external_submit_v1", "1")
    conn.commit()


def _migrate_issue_board_v1(conn: sqlite3.Connection) -> None:
    """问题板：tasks 开关 + reviewers/board/findings 表。"""
    if _setting(conn, "schema.issue_board_v1"):
        return
    try:
        conn.execute(
            "ALTER TABLE tasks ADD COLUMN issue_board_enabled "
            "INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    conn.executescript(ISSUE_BOARD_SCHEMA)
    _set_setting(conn, "schema.issue_board_v1", "1")
    conn.commit()


def _migrate_quality_reviews_v1(conn: sqlite3.Connection) -> None:
    """Repair v5 boards and accept databases that already have review data."""
    # executescript would commit the registry transaction before executing DDL.
    for statement in QUALITY_REVIEW_DDL:
        conn.execute(statement)
    if not _setting(conn, "schema.quality_reviews_v1"):
        _set_setting(conn, "schema.quality_reviews_v1", "1")


def _migrate_human_todos_v1(conn: sqlite3.Connection) -> None:
    """v1.83 H3: additive ``human_todos`` table, indexes and unique key.

    Idempotent (``CREATE ... IF NOT EXISTS`` behind a settings marker), additive
    only, and deliberately does **not** bump ``SCHEMA_VERSION``: existing v5
    databases must keep opening without an offline conversion.
    """
    if _setting(conn, "schema.human_todos_v1"):
        return
    conn.executescript(HUMAN_TODOS_SCHEMA)
    _set_setting(conn, "schema.human_todos_v1", "1")
    conn.commit()


# S2 (#313): provenance prefixes written before ``human_todos.source`` existed.
# The alias map lives in layer-0 ``anvil.source_ids`` because the db layer must
# not import services (the catalogue keeps the ids authoritative). The suffix
# after the colon is state (step|task|l2|...) or empty, not a source id.
def _human_todo_source_from_provenance(provenance: object,
                                       known: frozenset[str]) -> str | None:
    text = str(provenance or "")
    if not text:
        return None
    if text.startswith("human_todo_sync:"):
        candidate = text.split(":", 1)[1]
        return candidate if candidate in known else None
    head = text.split(":", 1)[0]
    alias = PROVENANCE_ALIASES.get(head)
    if alias in known:
        return alias
    if head in known:
        return head
    return text if text in known else None


def _migrate_human_todos_source_v1(conn: sqlite3.Connection) -> None:
    """S2 (#313): additive ``human_todos.source`` column and backfill.

    ``context["source"]`` wins; rows written by a producer without it fall back
    to their provenance prefix, then to the declared shape when exactly one
    source declares it (a shared shape stays NULL). Idempotent and additive
    only — ``SCHEMA_VERSION`` stays 5.
    """
    if _setting(conn, "schema.human_todos_source_v1"):
        return
    _add_column(conn, "human_todos", "source TEXT")
    # The db layer may not import services, so the migration reads the
    # layer-0 snapshot (``anvil.source_ids``); the catalogue stays authoritative
    # and a contract test fails if the snapshot drifts.
    known = SOURCE_IDS
    try:
        rows = conn.execute(
            "SELECT id, kind, object_type, action, context, provenance "
            "FROM human_todos WHERE source IS NULL OR source=''").fetchall()
    except sqlite3.OperationalError:
        rows = []
    for row in rows:
        try:
            context = json.loads(row["context"] or "null")
        except (TypeError, ValueError):
            context = None
        source = None
        if isinstance(context, dict) and context.get("source") in known:
            source = str(context["source"])
        if source is None:
            source = _human_todo_source_from_provenance(
                row["provenance"], known)
        if source is None:
            # A shape shared by several sources is ambiguous: leave NULL
            # instead of guessing the first catalogue entry.
            source = UNIQUE_SHAPE_SOURCES.get(
                (str(row["kind"]), str(row["object_type"]),
                 str(row["action"])))
        if source is not None:
            conn.execute("UPDATE human_todos SET source=? WHERE id=?",
                         (source, row["id"]))
    _set_setting(conn, "schema.human_todos_source_v1", "1")
    conn.commit()


def _migrate_run_autoheal_v1(conn: sqlite3.Connection) -> None:
    """A5/P6: additive counter for consecutive idle suspensions of a run.

    Lets the idle-run reaper abandon a step-less run that keeps being
    suspended idle without new messages. Additive and idempotent;
    ``SCHEMA_VERSION`` stays 5.
    """
    if _setting(conn, "schema.run_autoheal_v1"):
        return
    _add_column(
        conn, "runs",
        "idle_suspend_count INTEGER NOT NULL DEFAULT 0")
    _set_setting(conn, "schema.run_autoheal_v1", "1")
    conn.commit()


def _migrate_context_handoff_v1(conn: sqlite3.Connection) -> None:
    """Recovery Phase 4: additive seen-interval state for bounded handoff.

    Lets newest-first handoff delivery advance only over events actually
    represented, keeping older unseen events pending for the next resume.
    Additive and idempotent; ``SCHEMA_VERSION`` stays 5.
    """
    if _setting(conn, "schema.context_handoff_v1"):
        return
    _add_column(
        conn, "role_task_sessions",
        "handoff_seen_intervals TEXT NOT NULL DEFAULT '[]'")
    _set_setting(conn, "schema.context_handoff_v1", "1")
    conn.commit()


def _migrate_run_deliveries_v1(conn: sqlite3.Connection) -> None:
    """#444: additive ``run_deliveries`` persistent queue table and indexes.

    Idempotent (``CREATE ... IF NOT EXISTS`` behind a settings marker), additive
    only, and deliberately does **not** bump ``SCHEMA_VERSION``: existing v5
    databases keep opening without an offline conversion.
    """
    if _setting(conn, "schema.run_deliveries_v1"):
        return
    conn.executescript(RUN_DELIVERIES_SCHEMA)
    _set_setting(conn, "schema.run_deliveries_v1", "1")
    conn.commit()


def _migrate_mention_deliveries_v1(conn: sqlite3.Connection) -> None:
    """v1.84: additive ``mention_deliveries`` outbox table and indexes.

    Idempotent (``CREATE ... IF NOT EXISTS`` behind a settings marker), additive
    only, and deliberately does **not** bump ``SCHEMA_VERSION``: existing v5
    databases must keep opening without an offline conversion.  Existing
    mention activities are backfilled by ``services.mentions.backfill`` at app
    startup (the db layer must not import services).
    """
    if _setting(conn, "schema.mention_deliveries_v1"):
        return
    conn.executescript(MENTION_DELIVERIES_SCHEMA)
    _set_setting(conn, "schema.mention_deliveries_v1", "1")
    conn.commit()


def _migrate_mention_requests_v1(conn: sqlite3.Connection) -> None:
    """v1.86.1: one mention_deliveries row is one reply request.

    Adds the request identity/address columns and backfills existing reply-
    required mentions. Additive only; ``SCHEMA_VERSION`` stays 5 so existing v5
    databases keep opening without an offline conversion.
    """
    if _setting(conn, "schema.mention_requests_v1"):
        return
    for ddl in (
        "reply_required INTEGER NOT NULL DEFAULT 0",
        "source_context_address TEXT",
        "target_context_address TEXT",
        "reply_scope TEXT",
        "answered_by_activity_id INTEGER",
        "handled_in_context_address TEXT",
    ):
        _add_column(conn, "mention_deliveries", ddl)
    # Legacy rows: a mention that required a reply (or was a formal decision)
    # is a request. The address is the best-effort sending context that the
    # activity row still carries; legacy replies without an address fall back
    # to the latest-open-request rule at reply time.
    # This migration runs before the later activities-coordinate migrations, so
    # the backfill only uses columns present in the base table. Legacy requests
    # get a task-level address; the reply path falls back to task scope.
    conn.execute(
        "UPDATE mention_deliveries SET "
        "  reply_required = COALESCE(("
        "    SELECT CASE WHEN json_extract(a.payload_json, '$.reply_required')=1 "
        "      OR json_extract(a.payload_json, '$.decision_id') IS NOT NULL "
        "      THEN 1 ELSE 0 END FROM activities a "
        "    WHERE a.id=mention_deliveries.activity_id), 0), "
        "  source_context_address = ("
        "    SELECT json_object('task_id', a.task_id) FROM activities a "
        "    WHERE a.id=mention_deliveries.activity_id), "
        "  target_context_address = ("
        "    SELECT json_object('task_id', a.task_id) FROM activities a "
        "    WHERE a.id=mention_deliveries.activity_id), "
        "  reply_scope = 'task' "
        "WHERE EXISTS (SELECT 1 FROM activities a "
        "  WHERE a.id=mention_deliveries.activity_id)")
    _set_setting(conn, "schema.mention_requests_v1", "1")
    conn.commit()


def _migrate_role_evaluations_v1(conn: sqlite3.Connection) -> None:
    """v1.85 ticket 03: append-only role evaluation + annotation tables.

    Idempotent, additive only, and deliberately does **not** bump
    ``SCHEMA_VERSION``: existing v5 databases keep opening without an offline
    conversion. No runtime write path exists in the db layer.
    """
    if _setting(conn, "schema.role_evaluations_v1"):
        return
    conn.executescript(ROLE_EVALUATIONS_SCHEMA)
    _set_setting(conn, "schema.role_evaluations_v1", "1")
    conn.commit()


def _migrate_context_remediations_v1(conn: sqlite3.Connection) -> None:
    """#382: additive shadow ledger for context-fit classification.

    Stores one observation per ``(run, cause, attempt)``; it never mutates a
    run, step or session, so shadow mode cannot change behaviour. Idempotent;
    ``SCHEMA_VERSION`` stays 5.
    """
    if _setting(conn, "schema.context_remediations_v1"):
        return
    conn.executescript(CONTEXT_REMEDIATIONS_SCHEMA)
    _set_setting(conn, "schema.context_remediations_v1", "1")
    conn.commit()


def _migrate_context_fit_step_overrides_v1(conn: sqlite3.Connection) -> None:
    """#386: additive per-step window/catalog override for the next retry."""
    if _setting(conn, "schema.context_fit_step_overrides_v1"):
        return
    conn.executescript(CONTEXT_FIT_STEP_OVERRIDES_SCHEMA)
    _set_setting(conn, "schema.context_fit_step_overrides_v1", "1")
    conn.commit()


def _migrate_context_fit_anomalies_v1(conn: sqlite3.Connection) -> None:
    """#391: additive PlanningFeedback ledger; advisory only."""
    if _setting(conn, "schema.context_fit_anomalies_v1"):
        return
    conn.executescript(CONTEXT_FIT_ANOMALIES_SCHEMA)
    _set_setting(conn, "schema.context_fit_anomalies_v1", "1")
    conn.commit()


def _migrate_eval_replay_cache_v1(conn: sqlite3.Connection) -> None:
    """#367: additive cache for baseline replay results in paired evaluation.

    Rows are keyed by the immutable comparison identity (role, suite digest,
    baseline version, item digest, eval-config digest, baseline working-set
    hash). Candidate replays are never stored. Idempotent and additive; a
    digest change simply produces a new key, so stale rows remain readable
    but unreachable. ``SCHEMA_VERSION`` stays 5.
    """
    if _setting(conn, "schema.eval_replay_cache_v1"):
        return
    conn.executescript(EVAL_REPLAY_CACHE_SCHEMA)
    _set_setting(conn, "schema.eval_replay_cache_v1", "1")
    conn.commit()


def _migrate_role_publish_v1(conn: sqlite3.Connection) -> None:
    """#331: CAS-protected publish pointer for immutable role snapshots.

    A human save only writes draft/config history; an explicit publish freezes
    the currently effective content into an immutable ``role_versions``
    manifest and moves this pointer with a compare-and-swap. Additive and
    idempotent; ``SCHEMA_VERSION`` stays 5.
    """
    if _setting(conn, "schema.role_publish_v1"):
        return
    conn.execute(
        "CREATE TABLE IF NOT EXISTS role_publish_pointers ("
        "role_slug TEXT PRIMARY KEY, "
        "version INTEGER NOT NULL, "
        "manifest_digest TEXT NOT NULL, "
        "published_at TEXT NOT NULL, "
        "published_by TEXT)")
    _set_setting(conn, "schema.role_publish_v1", "1")
    conn.commit()


def _migrate_role_publish_rollback_v1(conn: sqlite3.Connection) -> None:
    """#340: bind a publish's rollback target at publish time.

    The pointer row records the version/digest it replaced, so an automatic
    rollback uses the target that was true when the release was published
    instead of re-inferring one later. Additive and idempotent;
    ``SCHEMA_VERSION`` stays 5.
    """
    if _setting(conn, "schema.role_publish_rollback_v1"):
        return
    _add_column(conn, "role_publish_pointers", "rollback_version INTEGER")
    _add_column(conn, "role_publish_pointers", "rollback_digest TEXT")
    _set_setting(conn, "schema.role_publish_rollback_v1", "1")
    conn.commit()


def _migrate_role_snapshot_knowledge_v1(conn: sqlite3.Connection) -> None:
    """#345: retrieval index recorded by each published snapshot.

    Each row is ``(Role, snapshot version, source, card id, content hash)`` for
    a Role note or a shared lesson visible at publish time. The published
    manifest carries the index digest; the rows are the reproducible reference
    a pinned run filters against. Task/channel/repo-scoped knowledge is task
    context and is deliberately not indexed here. Additive and idempotent;
    ``SCHEMA_VERSION`` stays 5. Legacy snapshots have no rows and pinned runs
    fail closed for Role/shared knowledge.
    """
    if _setting(conn, "schema.role_snapshot_knowledge_v1"):
        return
    conn.execute(
        "CREATE TABLE IF NOT EXISTS role_snapshot_knowledge ("
        "role_slug TEXT NOT NULL, "
        "snapshot_version INTEGER NOT NULL, "
        "source TEXT NOT NULL, "
        "card_id TEXT NOT NULL, "
        "content_hash TEXT NOT NULL, "
        "PRIMARY KEY (role_slug, snapshot_version, source, card_id))")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_role_snapshot_knowledge_version "
        "ON role_snapshot_knowledge(role_slug, snapshot_version)")
    _set_setting(conn, "schema.role_snapshot_knowledge_v1", "1")
    conn.commit()


def _migrate_eval_digest_binding_v1(conn: sqlite3.Connection) -> None:
    """#342: bind an evaluation/approval to four immutable digests.

    ``baseline_digest + candidate_digest + suite_digest + eval_config_digest``
    are recorded on both the evaluation (``eval_runs``) and the approval
    (``proposals``). A stale baseline digest makes the approval unusable.
    Additive and idempotent; ``SCHEMA_VERSION`` stays 5. Legacy rows keep empty
    digests and are treated as digest-unbound (not silently rebound).
    """
    if _setting(conn, "schema.eval_digest_binding_v1"):
        return
    for table in ("eval_runs", "proposals"):
        _add_column(conn, table, "baseline_digest TEXT NOT NULL DEFAULT ''")
        _add_column(conn, table, "candidate_digest TEXT NOT NULL DEFAULT ''")
        if not _has_column(conn, table, "suite_digest"):
            _add_column(conn, table, "suite_digest TEXT NOT NULL DEFAULT ''")
        _add_column(conn, table, "eval_config_digest TEXT NOT NULL DEFAULT ''")
    _set_setting(conn, "schema.eval_digest_binding_v1", "1")
    conn.commit()


def _migrate_rsi_observations_v1(conn: sqlite3.Connection) -> None:
    """v1.85.1 #332: business-key identity for RSI observations.

    The identity is ``(role, task, completion_key)``; the ``rsi.observation``
    event remains the evidence and its ``source_id`` hash remains an index.
    Existing observation events are adopted (earliest event wins) so a
    post-upgrade retry of an already-recorded completion does not duplicate
    evidence. Idempotent, additive only; ``SCHEMA_VERSION`` stays 5.
    """
    if _setting(conn, "schema.rsi_observations_v1"):
        return
    conn.executescript(RSI_OBSERVATIONS_SCHEMA)
    rows = conn.execute(
        "SELECT id, ts, task_id, actor, payload_json FROM events "
        "WHERE event_type='rsi.observation' ORDER BY id").fetchall()
    for row in rows:
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except (TypeError, ValueError):
            continue
        role = payload.get("role") or row["actor"]
        task_id = payload.get("task_id") or row["task_id"]
        completion_key = payload.get("completion_key")
        if not role or not task_id or completion_key in (None, ""):
            continue
        conn.execute(
            "INSERT OR IGNORE INTO rsi_observations "
            "(role_slug, task_id, completion_key, event_id, created_at) "
            "VALUES (?,?,?,?,?)",
            (str(role), str(task_id), str(completion_key), int(row["id"]),
             row["ts"]))
    _set_setting(conn, "schema.rsi_observations_v1", "1")
    conn.commit()


def _migrate_decision_rework_v1(conn: sqlite3.Connection) -> None:
    """v1.83 H9: structured acceptance criteria on reject decisions.

    Idempotent and additive only; ``SCHEMA_VERSION`` deliberately stays 5.
    """
    if _setting(conn, "schema.decision_rework_v1"):
        return
    try:
        conn.execute(
            "ALTER TABLE decisions ADD COLUMN acceptance_criteria_json "
            "TEXT NOT NULL DEFAULT '[]'")
    except sqlite3.OperationalError:
        pass
    _set_setting(conn, "schema.decision_rework_v1", "1")
    conn.commit()


def _migrate_task_rework_v1(conn: sqlite3.Connection) -> None:
    """v1.83 H9: consecutive final-review rejection counter and escalation mark.

    Idempotent and additive only; ``SCHEMA_VERSION`` deliberately stays 5.
    """
    if _setting(conn, "schema.task_rework_v1"):
        return
    for column, ddl in (
            ("review_rework_count", "INTEGER NOT NULL DEFAULT 0"),
            ("review_escalated_at", "TEXT")):
        try:
            conn.execute(f"ALTER TABLE tasks ADD COLUMN {column} {ddl}")
        except sqlite3.OperationalError:
            pass
    _set_setting(conn, "schema.task_rework_v1", "1")
    conn.commit()


def _migrate_finding_evidence_v1(conn: sqlite3.Connection) -> None:
    """v1.83 H2: additive ``task_findings.evidence_json`` for resolved refs.

    Idempotent, additive only; existing v5 databases keep opening without an
    offline conversion (no ``SCHEMA_VERSION`` bump).
    """
    if _setting(conn, "schema.finding_evidence_v1"):
        return
    _add_column(conn, "task_findings", "evidence_json TEXT NOT NULL DEFAULT '[]'")
    _set_setting(conn, "schema.finding_evidence_v1", "1")
    conn.commit()


def _migrate_task_deliverables_v1(conn: sqlite3.Connection) -> None:
    """任务交付件显式登记表（幂等建表，不升全局 SCHEMA_VERSION）。"""
    if _setting(conn, "schema.task_deliverables_v1"):
        return
    conn.executescript(TASK_DELIVERABLES_SCHEMA)
    _set_setting(conn, "schema.task_deliverables_v1", "1")
    conn.commit()


def _migrate_task_deliverables_v2(conn: sqlite3.Connection) -> None:
    """v1.72: explicit deliverable -> finding link (idempotent add column/index).

    A deliverable links to at most one finding (task-scoped uniqueness of
    ``(kind, ref)``); deleting the finding clears the link and keeps the row.
    Both operations are naturally idempotent, so this runs on every startup and
    can repair a dropped index; the marker is bookkeeping only.
    """
    _add_column(conn, "task_deliverables", "finding_id TEXT")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_task_deliverables_finding "
        "ON task_deliverables(task_id, finding_id, created_at)")
    _set_setting(conn, "schema.task_deliverables_v2", "1")
    conn.commit()


def _migrate_knowledge_hits_v1(conn: sqlite3.Connection) -> None:
    """单条知识命中计数：notes/lessons/task_knowledge 增加 hit_count/last_hit_at。"""
    if _setting(conn, "schema.knowledge_hits_v1"):
        return
    column_specs = [
        ("notes", "hit_count INTEGER NOT NULL DEFAULT 0"),
        ("notes", "last_hit_at TEXT"),
        ("lessons", "hit_count INTEGER NOT NULL DEFAULT 0"),
        ("task_knowledge", "hit_count INTEGER NOT NULL DEFAULT 0"),
        ("task_knowledge", "last_hit_at TEXT"),
    ]
    for table, spec in column_specs:
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {spec}")
        except sqlite3.OperationalError:
            pass
    _set_setting(conn, "schema.knowledge_hits_v1", "1")
    conn.commit()


def _migrate_task_workspace_v1(conn: sqlite3.Connection) -> None:
    """任务工作空间：role_task_sessions 增加 workspace_kind / 最近投影 run。

    task_workspaces / context_manifests 由 SCHEMA 的 CREATE IF NOT EXISTS 创建，
    这里只补既有表的列，保持旧库可升级。
    """
    if _setting(conn, "schema.task_workspace_v1"):
        return
    for spec in (
        "workspace_kind TEXT",              # task_workspace|exec_worktree|role_home
        "last_projected_run_id TEXT",
    ):
        try:
            conn.execute(f"ALTER TABLE role_task_sessions ADD COLUMN {spec}")
        except sqlite3.OperationalError:
            pass
    _set_setting(conn, "schema.task_workspace_v1", "1")
    conn.commit()


def _migrate_slice_context_v1(conn: sqlite3.Connection) -> None:
    """Slice-scoped role contexts + independent dispatched tasks.

    `role_task_sessions.task_key` becomes an opaque context key; explicit
    task_id/slice_key columns keep task-scoped cleanup from parsing it.
    """
    if _setting(conn, "schema.slice_context_v1"):
        return

    for table, specs in (
        ("runs", (
            "slice_key TEXT",
            "wake_note TEXT",
            "dispatch_id TEXT",
            "origin TEXT",
            "context_return_context_key TEXT",
            "context_return_run_id TEXT",
            "context_return_after_turn INTEGER NOT NULL DEFAULT 0",
            "context_returned_at TEXT",
        )),
        ("tasks", (
            "source_task_id TEXT",
            "source_slice_key TEXT",
            "source_step_id TEXT",
            "source_workflow_id TEXT",
            "requested_by TEXT",
            "dispatch_status TEXT NOT NULL DEFAULT 'none'",
            "dispatch_reason TEXT",
            "dispatch_reason_json TEXT",
        )),
        ("role_sessions", (
            "current_context_key TEXT",
            "current_slice_key TEXT",
        )),
        ("role_task_sessions", (
            "task_id TEXT",
            "slice_key TEXT",
        )),
        ("notes", (
            "slice_key TEXT",
        )),
    ):
        for spec in specs:
            try:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {spec}")
            except sqlite3.OperationalError:
                pass

    for row in conn.execute(
            "SELECT role_slug, task_key FROM role_task_sessions "
            "WHERE task_id IS NULL").fetchall():
        key = str(row["task_key"] or "")
        if key == "__global__":
            task_id, slice_key = None, None
        elif "::slice::" in key:
            task_id, slice_key = key.split("::slice::", 1)
        else:
            task_id, slice_key = key, None
        conn.execute(
            "UPDATE role_task_sessions SET task_id=?, "
            "slice_key=COALESCE(slice_key, ?) WHERE role_slug=? AND task_key=?",
            (task_id, slice_key, row["role_slug"], key))
    conn.execute(
        "UPDATE role_sessions SET current_context_key = current_task_id "
        "WHERE current_context_key IS NULL AND current_task_id IS NOT NULL")
    conn.execute(
        "UPDATE runs SET slice_key = ("
        " SELECT ws.slice_key FROM workflow_steps ws "
        " WHERE ws.workflow_id=runs.workflow_id AND ws.step_id=runs.step_id) "
        "WHERE slice_key IS NULL AND workflow_id IS NOT NULL AND step_id IS NOT NULL")
    # Legacy static slices: infer `<slice>.<phase>` only when the suffix is a
    # known loop phase. Arbitrary dotted step ids stay task-level.
    phases = {"scope", "execute", "verify", "fix", "verify2", "decide"}
    rows = conn.execute(
        "SELECT workflow_id, step_id FROM workflow_steps "
        "WHERE (slice_key IS NULL OR slice_key='') "
        "AND (source_step_id IS NULL OR source_step_id='')").fetchall()
    for row in rows:
        base, sep, phase = str(row["step_id"]).rpartition(".")
        if (sep and (phase in phases or re.fullmatch(r"execute\d+", phase)) and base
                and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", base)
                and "::slice::" not in base):
            conn.execute(
                "UPDATE workflow_steps SET slice_key=? WHERE workflow_id=? AND step_id=?",
                (base, row["workflow_id"], row["step_id"]))

    # Static slice inference runs after the first backfill; fill those runs too.
    conn.execute(
        "UPDATE runs SET slice_key = ("
        " SELECT ws.slice_key FROM workflow_steps ws "
        " WHERE ws.workflow_id=runs.workflow_id AND ws.step_id=runs.step_id) "
        "WHERE slice_key IS NULL AND workflow_id IS NOT NULL AND step_id IS NOT NULL")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS task_dispatches (
            id TEXT PRIMARY KEY,
            source_task_id TEXT NOT NULL,
            source_workflow_id TEXT,
            source_step_id TEXT,
            source_slice_key TEXT,
            requester_run_id TEXT,
            requested_by TEXT,
            target_task_id TEXT NOT NULL,
            target_role TEXT,
            request_hash TEXT,
            return_context_key TEXT,
            return_run_id TEXT,
            return_step_id TEXT,
            reason_code TEXT NOT NULL,
            reason_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            attempts INTEGER NOT NULL DEFAULT 0,
            returned_at TEXT,
            result_notified_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """)
    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_runs_task_role_slice_status "
        "ON runs(task_id, role_slug, slice_key, status)",
        "CREATE INDEX IF NOT EXISTS idx_role_task_sessions_task "
        "ON role_task_sessions(role_slug, task_id)",
        "CREATE INDEX IF NOT EXISTS idx_notes_task_slice "
        "ON notes(role_slug, task_id, slice_key)",
        "CREATE INDEX IF NOT EXISTS idx_tasks_source_slice "
        "ON tasks(source_task_id, source_slice_key)",
        "CREATE INDEX IF NOT EXISTS idx_tasks_dispatch_status "
        "ON tasks(dispatch_status)",
        "CREATE INDEX IF NOT EXISTS idx_task_dispatches_source "
        "ON task_dispatches(source_task_id, source_slice_key)",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_task_dispatches_active_target "
        "ON task_dispatches(target_task_id) "
        "WHERE status IN ('open','return_ready','returning')",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_task_dispatches_active_request "
        "ON task_dispatches(source_task_id, source_slice_key, target_role, request_hash) "
        "WHERE status IN ('open','return_ready','returning')",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass

    _set_setting(conn, "schema.slice_context_v1", "1")
    conn.commit()


def _migrate_slice_context_v2(conn: sqlite3.Connection) -> None:
    """补齐 v1 之后新增的切片列，并迁移 inbox cursor 到 (role, task, slice)。

    不能把新列塞回已发布的 v1：已有库的 `schema.slice_context_v1` 已经置 1，
    early-return 会让新列永远缺失。
    """
    if _setting(conn, "schema.slice_context_v2"):
        return
    for table, spec in (
        ("notes", "slice_key TEXT"),
        ("context_manifests", "slice_key TEXT"),
    ):
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {spec}")
        except sqlite3.OperationalError:
            pass

    cols = {row[1] for row in conn.execute("PRAGMA table_info(role_inbox_cursors)")}
    if "slice_key" not in cols:
        conn.execute("ALTER TABLE role_inbox_cursors RENAME TO role_inbox_cursors_v1")
        conn.execute(
            "CREATE TABLE role_inbox_cursors ("
            " role_slug TEXT NOT NULL, task_id TEXT NOT NULL,"
            " slice_key TEXT NOT NULL DEFAULT '',"
            " last_activity_id INTEGER NOT NULL DEFAULT 0,"
            " updated_at TEXT NOT NULL,"
            " PRIMARY KEY (role_slug, task_id, slice_key))")
        conn.execute(
            "INSERT INTO role_inbox_cursors "
            "(role_slug, task_id, slice_key, last_activity_id, updated_at) "
            "SELECT role_slug, task_id, '', last_activity_id, updated_at "
            "FROM role_inbox_cursors_v1")
        conn.execute("DROP TABLE role_inbox_cursors_v1")

    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_role_inbox_cursors_task "
        "ON role_inbox_cursors(role_slug, task_id)",
        "CREATE INDEX IF NOT EXISTS idx_notes_task_slice "
        "ON notes(role_slug, task_id, slice_key)",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass
    _set_setting(conn, "schema.slice_context_v2", "1")
    conn.commit()


def _migrate_context_packet_v1(conn: sqlite3.Connection) -> None:
    """上下文包清单：为 context_manifests 增加 stage 列（kind=packet 时记录阶段）。

    只做幂等加列，不升 SCHEMA_VERSION，不影响旧库回滚；旧行 stage 保持 NULL。
    """
    if _setting(conn, "schema.context_packet_v1"):
        return
    _add_column(conn, "context_manifests", "stage TEXT")
    _set_setting(conn, "schema.context_packet_v1", "1")
    conn.commit()


def _migrate_context_packet_v2(conn: sqlite3.Connection) -> None:
    """Context Packet manifest (#221): full address + delivery/session/recovery.

    Additive columns only; legacy ``kind=cic|projection|packet`` rows keep NULL
    in the new columns. Idempotent and does not bump SCHEMA_VERSION.
    """
    if _setting(conn, "schema.context_packet_v2"):
        return
    for spec in (
        "workflow_id TEXT",
        "loop_item_id TEXT",
        "cycle_id TEXT",
        "slice_id TEXT",
        "logical_step_id TEXT",
        "attempt_id TEXT",
        "address_type TEXT",
        "context_packet_json TEXT NOT NULL DEFAULT '{}'",
        "requested_session_mode TEXT",
        "actual_session_mode TEXT",
        "recovery_point_verified INTEGER NOT NULL DEFAULT 0",
        "recovery_location TEXT",
        "candidate_version_id TEXT",
        "missing_required_json TEXT NOT NULL DEFAULT '[]'",
        "delivery_status TEXT",
    ):
        _add_column(conn, "context_manifests", spec)
    _set_setting(conn, "schema.context_packet_v2", "1")
    conn.commit()


def _migrate_context_stage_v1(conn: sqlite3.Connection) -> None:
    """上下文键可选 stage 维度：显式列 + 从已写入的 key 回填。幂等。

    `role_task_sessions.task_key` 仍是唯一槽 key（opaque），stage 后缀随 key
    持久化；显式列让清理/观测不必解析 key。旧键没有 stage，列保持 NULL。
    """
    if _setting(conn, "schema.context_stage_v1"):
        return
    _add_column(conn, "role_task_sessions", "stage TEXT")
    _add_column(conn, "role_sessions", "current_stage TEXT")

    def _parse_stage_key(key: str) -> tuple[str | None, str | None, str | None]:
        text = str(key or "")
        if text == "__global__":
            return None, None, None
        stage = None
        if "::stage::" in text:
            text, stage = text.split("::stage::", 1)
            stage = stage or None
        if "::slice::" in text:
            task_id, slice_key = text.split("::slice::", 1)
            return task_id or None, slice_key or None, stage
        return text or None, None, stage

    for row in conn.execute(
            "SELECT role_slug, task_key FROM role_task_sessions "
            "WHERE stage IS NULL").fetchall():
        task_id, slice_key, stage = _parse_stage_key(row["task_key"])
        if stage is None:
            continue
        conn.execute(
            "UPDATE role_task_sessions SET task_id=COALESCE(task_id, ?), "
            "slice_key=COALESCE(slice_key, ?), stage=? "
            "WHERE role_slug=? AND task_key=?",
            (task_id, slice_key, stage, row["role_slug"], row["task_key"]))
    _set_setting(conn, "schema.context_stage_v1", "1")
    conn.commit()


def _migrate_subagents_v1(conn: sqlite3.Connection) -> None:
    """运行时原生 subagent 的观测记录（不是 Anvil 任务）。"""
    if _setting(conn, "schema.subagents_v1"):
        return
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS run_subagents (
            id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            role_slug TEXT NOT NULL,
            task_id TEXT,
            tool_use_id TEXT NOT NULL,
            tool_name TEXT,
            description TEXT,
            prompt_summary TEXT,
            status TEXT NOT NULL DEFAULT 'running',
            started_at TEXT NOT NULL,
            ended_at TEXT,
            result_summary TEXT,
            context_available INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        )
        """)
    for stmt in (
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_run_subagents_tool "
        "ON run_subagents(run_id, tool_use_id)",
        "CREATE INDEX IF NOT EXISTS idx_run_subagents_run "
        "ON run_subagents(run_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_run_subagents_role "
        "ON run_subagents(role_slug, status)",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass
    _set_setting(conn, "schema.subagents_v1", "1")
    conn.commit()


def _migrate_subagents_v2(conn: sqlite3.Connection) -> None:
    """运行时 subagent 完整归属：父进程代次/会话/sidechain/上下文 + 中断原因。"""
    if _setting(conn, "schema.subagents_v2"):
        return
    for spec in (
        "subagent_type TEXT",
        "proc_generation INTEGER",
        "native_session_id TEXT",
        "parent_tool_use_id TEXT",
        "slice_key TEXT",
        "step_id TEXT",
        "interrupt_reason TEXT",
    ):
        try:
            conn.execute(f"ALTER TABLE run_subagents ADD COLUMN {spec}")
        except sqlite3.OperationalError:
            pass
    conn.execute(
        "UPDATE run_subagents SET "
        "native_session_id=COALESCE(native_session_id, ("
        "  SELECT r.native_session_id FROM runs r WHERE r.id=run_subagents.run_id)), "
        "slice_key=COALESCE(slice_key, ("
        "  SELECT r.slice_key FROM runs r WHERE r.id=run_subagents.run_id)), "
        "step_id=COALESCE(step_id, ("
        "  SELECT r.step_id FROM runs r WHERE r.id=run_subagents.run_id))")
    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_run_subagents_task_time "
        "ON run_subagents(task_id, started_at)",
        "CREATE INDEX IF NOT EXISTS idx_run_subagents_role_time "
        "ON run_subagents(role_slug, started_at)",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass
    _set_setting(conn, "schema.subagents_v2", "1")
    conn.commit()


def _migrate_subagent_hint_v1(conn: sqlite3.Connection) -> None:
    """workflow step 是否注入只读 subagent 调查提示。"""
    if _setting(conn, "schema.subagent_hint_v1"):
        return
    try:
        conn.execute(
            "ALTER TABLE workflow_steps ADD COLUMN subagent_hint INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    _set_setting(conn, "schema.subagent_hint_v1", "1")
    conn.commit()


def _migrate_dispatch_notify_v1(conn: sqlite3.Connection) -> None:
    """派遣结果回流幂等标记。"""
    if _setting(conn, "schema.dispatch_notify_v1"):
        return
    try:
        conn.execute("ALTER TABLE task_dispatches ADD COLUMN result_notified_at TEXT")
    except sqlite3.OperationalError:
        pass
    _set_setting(conn, "schema.dispatch_notify_v1", "1")
    conn.commit()


def _migrate_context_return_v1(conn: sqlite3.Connection) -> None:
    """跨切片临时回切的尝试次数/退避元数据。"""
    if _setting(conn, "schema.context_return_v1"):
        return
    for spec in (
        "context_return_attempts INTEGER NOT NULL DEFAULT 0",
        "context_return_last_attempt_at TEXT",
    ):
        try:
            conn.execute(f"ALTER TABLE runs ADD COLUMN {spec}")
        except sqlite3.OperationalError:
            pass
    _set_setting(conn, "schema.context_return_v1", "1")
    conn.commit()


def _migrate_context_return_v2(conn: sqlite3.Connection) -> None:
    """修复历史二次 arm 死标记：armed 但 returned_at 非空的记录对 resolver 不可见。"""
    if _setting(conn, "schema.context_return_v2"):
        return
    conn.execute(
        "UPDATE runs SET context_returned_at=NULL "
        "WHERE context_return_after_turn=1 AND context_returned_at IS NOT NULL")
    _set_setting(conn, "schema.context_return_v2", "1")
    conn.commit()


def _migrate_knowledge_completion_v1(conn: sqlite3.Connection) -> None:
    """知识智能补全请求：记录目标、角色、run/wake 与进度，供看板展示。"""
    if _setting(conn, "schema.knowledge_completion_v1"):
        return
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS knowledge_completion_jobs (
            id TEXT PRIMARY KEY,
            target_type TEXT NOT NULL,       -- lesson | role_note
            target_id TEXT NOT NULL,
            role_slug TEXT,
            run_id TEXT,
            wake_request_id INTEGER,
            status TEXT NOT NULL DEFAULT 'queued', -- queued|running|completed|failed
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            completed_at TEXT
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_knowledge_completion_target "
        "ON knowledge_completion_jobs(target_type, target_id, created_at DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_knowledge_completion_wake "
        "ON knowledge_completion_jobs(wake_request_id)"
    )
    _set_setting(conn, "schema.knowledge_completion_v1", "1")
    conn.commit()


def _migrate_knowledge_completion_v2(conn: sqlite3.Connection) -> None:
    """#366: completion request hash for content-level idempotency.

    Additive only; ``SCHEMA_VERSION`` stays 5 so existing databases keep
    opening without an offline conversion. Legacy rows keep a NULL hash and
    simply do not dedupe.
    """
    if _setting(conn, "schema.knowledge_completion_v2"):
        return
    try:
        conn.execute(
            "ALTER TABLE knowledge_completion_jobs ADD COLUMN request_hash TEXT")
    except sqlite3.OperationalError:
        pass
    _set_setting(conn, "schema.knowledge_completion_v2", "1")
    conn.commit()


def _lesson_has_value(value) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, dict, set)):
        return bool(value)
    return True


def _lesson_quality_text(value) -> str:
    if isinstance(value, (list, tuple)):
        return " ".join(str(item) for item in value)
    if isinstance(value, dict):
        return " ".join(f"{key} {val}" for key, val in value.items())
    return str(value or "").strip()


def _lesson_incomplete(title: str, tldr: str, content: str,
                       fields: dict) -> bool:
    """Mirror the readiness gate for insight cards inside the db layer.

    Migrations must not import services (layer lint), so the small contract is
    restated here. It only decides the one-time legacy archival; normal runtime
    reads still use ``knowledge_card.submission_errors``.
    """
    if not title or len(title) > 80:
        return True
    if not tldr or len(tldr) > 200:
        return True
    if not content.strip() or len(content) > 4000:
        return True
    for aliases in (
        ("use_when", "scope", "applicability", "reuse_scope", "when"),
        ("expected_effect", "effect", "outcome", "consequences"),
        ("evidence",),
    ):
        if not any(_lesson_has_value(fields.get(key)) for key in aliases):
            return True
    for key in ("observation", "evidence", "lesson", "applicability"):
        if not _lesson_has_value(fields.get(key)):
            return True
    if not (_lesson_has_value(fields.get("counterexamples"))
            or _lesson_has_value(fields.get("exclusions"))):
        return True
    for value in fields.values():
        if len(_lesson_quality_text(value)) > 2000:
            return True
    return False


def _migrate_lessons_lifecycle_v1(conn: sqlite3.Connection) -> None:
    """Ticket #267: lessons lifecycle columns + archive completed-legacy gaps.

    Existing approved cards that never met the completeness gate are archived once
    as ``needs_completion`` so they stop counting toward the shared soft cap. No
    row is deleted and content is left untouched; this is the only automatic
    archival allowed by the spec.

    v1.8x exception: these additive online migrations do NOT bump
    ``SCHEMA_VERSION`` (stays 5). Bumping it would make ``connect`` reject every
    existing v5 database and require an offline conversion for an additive
    schema change; see ``db/constants.py``.
    """
    if _setting(conn, "schema.lessons_lifecycle_v1"):
        return
    _add_column(conn, "lessons", "lifecycle TEXT NOT NULL DEFAULT 'active'")
    _add_column(conn, "lessons", "lifecycle_reason TEXT")
    _add_column(conn, "lessons", "superseded_by TEXT")
    _add_column(conn, "lessons", "archived_at TEXT")

    now = datetime.now(timezone.utc).isoformat()
    rows = conn.execute(
        "SELECT id, title, tldr, content, fields_json FROM lessons "
        "WHERE status='approved' AND lifecycle='active'").fetchall()
    for row in rows:
        content = str(row["content"] or "")
        title = str(row["title"] or "").strip()
        first_line = content.strip().splitlines()[0] if content.strip() else ""
        # Mirror _lesson_row(): old migrations truncated titles to 80 chars.
        if len(title) == 80 and first_line.startswith(title):
            title = first_line
        title = title or first_line
        tldr = str(row["tldr"] or "").strip() or " ".join(content.split())[:200]
        try:
            fields = json.loads(row["fields_json"] or "{}")
        except (TypeError, json.JSONDecodeError):
            fields = {}
        if not isinstance(fields, dict):
            fields = {}
        if _lesson_incomplete(title, tldr, content, fields):
            conn.execute(
                "UPDATE lessons SET lifecycle='archived', "
                "lifecycle_reason='needs_completion', archived_at=? WHERE id=?",
                (now, row["id"]),
            )
    _set_setting(conn, "schema.lessons_lifecycle_v1", "1")
    conn.commit()


def _migrate_lessons_retrieval_v1(conn: sqlite3.Connection) -> None:
    """Ticket #269: recall counters + retrieval event ledger.

    ``hit_count`` keeps its strict meaning (final injection). ``recall_count``
    and ``last_recall_at`` record candidates considered by the relevance scorer.
    Events are retained for a bounded window by the service layer.
    """
    if _setting(conn, "schema.lessons_retrieval_v1"):
        return
    _add_column(conn, "lessons", "recall_count INTEGER NOT NULL DEFAULT 0")
    _add_column(conn, "lessons", "last_recall_at TEXT")
    conn.executescript(
        "CREATE TABLE IF NOT EXISTS lesson_retrieval_events ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " lesson_id TEXT NOT NULL,"
        " task_id TEXT,"
        " run_id TEXT,"
        " query TEXT NOT NULL DEFAULT '',"
        " score REAL NOT NULL DEFAULT 0,"
        " matched_fields_json TEXT NOT NULL DEFAULT '[]',"
        " injected INTEGER NOT NULL DEFAULT 0,"
        " mode TEXT NOT NULL,"
        " created_at TEXT NOT NULL);"
        "CREATE INDEX IF NOT EXISTS idx_lesson_retrieval_events_created"
        " ON lesson_retrieval_events(created_at);"
        "CREATE INDEX IF NOT EXISTS idx_lesson_retrieval_events_lesson"
        " ON lesson_retrieval_events(lesson_id);")
    _set_setting(conn, "schema.lessons_retrieval_v1", "1")
    conn.commit()


def _migrate_lessons_projection_v1(conn: sqlite3.Connection) -> None:
    """Ticket #268: rebuild lessons.md exports from the database once.

    The old append-only projection drifts from the DB (deleted rows keep their
    lines, duplicate approvals append duplicates). The first rebuild replaces
    each affected repo file with the approved + active set. Failure keeps the
    marker unset so the next startup retries; it never rolls back DB state.
    """
    if _setting(conn, "schema.lessons_projection_v1"):
        return
    if not rebuild_all_lesson_files(conn):
        return
    _set_setting(conn, "schema.lessons_projection_v1", "1")
    conn.commit()


def _migrate_wake_requests_v1(conn: sqlite3.Connection) -> None:
    """持久化唤醒队列：delegation 等事件由 scheduler 统一解析目标并投递。"""
    if _setting(conn, "schema.wake_requests_v1"):
        return
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS wake_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT NOT NULL,
            role_slug TEXT NOT NULL,
            workflow_id TEXT,
            step_id TEXT,
            slice_key TEXT,
            reason TEXT NOT NULL,
            note TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            claimed_at TEXT,
            detail TEXT,
            created_at TEXT NOT NULL
        )
        """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_wake_requests_pending "
        "ON wake_requests(status, id)")
    _set_setting(conn, "schema.wake_requests_v1", "1")
    conn.commit()


def _migrate_wake_requests_v2(conn: sqlite3.Connection) -> None:
    """唤醒请求重试计数 + 同目标 pending 唯一（并发 enqueue 去重）。"""
    if _setting(conn, "schema.wake_requests_v2"):
        return
    try:
        conn.execute(
            "ALTER TABLE wake_requests ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_wake_requests_pending "
            "ON wake_requests(task_id, role_slug, COALESCE(workflow_id,''), "
            "COALESCE(step_id,''), reason) WHERE status='pending'")
    except sqlite3.OperationalError:
        # 旧 SQLite 不支持表达式索引时退化为普通索引（enqueue 仍有 check-then-insert）。
        try:
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_wake_requests_target "
                "ON wake_requests(task_id, role_slug, reason, status)")
        except sqlite3.OperationalError:
            pass
    _set_setting(conn, "schema.wake_requests_v2", "1")
    conn.commit()


def _migrate_task_starvation_v1(conn: sqlite3.Connection) -> None:
    """委派饥饿追踪：首次被治理闸门阻塞的时刻与原因，供阈值告警/状态展示。"""
    if _setting(conn, "schema.task_starvation_v1"):
        return
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS task_starvation (
            task_id       TEXT PRIMARY KEY,
            reason        TEXT NOT NULL DEFAULT '',
            first_seen_at TEXT NOT NULL,
            last_seen_at  TEXT NOT NULL,
            alerted_at    TEXT
        )
        """)
    _set_setting(conn, "schema.task_starvation_v1", "1")
    conn.commit()


#: Default blocker fingerprint when a task carries no parent step.
BLOCKAGE_DEFAULT_FINGERPRINT = "task"


def blockage_fingerprint_for_task(conn: sqlite3.Connection, task_id: str) -> str:
    """Stable ``(task, fingerprint)`` key for the blockage record.

    The parent step is the natural blocker identity for a delegation/dispatch
    child: a gate denial (run never started) and a run failure (run started and
    failed) for the same child must land on one record. Tasks without a parent
    step fall back to a task-level fingerprint.
    """
    try:
        row = conn.execute(
            "SELECT parent_workflow_id, parent_step_id FROM tasks WHERE id=?",
            (task_id,)).fetchone()
    except sqlite3.OperationalError:
        return BLOCKAGE_DEFAULT_FINGERPRINT
    if row is None:
        return BLOCKAGE_DEFAULT_FINGERPRINT
    step_id = str(row["parent_step_id"] or "").strip()
    if not step_id:
        return BLOCKAGE_DEFAULT_FINGERPRINT
    wf_id = str(row["parent_workflow_id"] or "").strip() or "-"
    return f"step:{wf_id}:{step_id}"


def _blockage_reason_hash(reason: str) -> str:
    return hashlib.sha256(" ".join(str(reason or "").split()).encode("utf-8")).hexdigest()


def _migrate_task_blockage_v1(conn: sqlite3.Connection) -> None:
    """#304: additive blockage record keyed by ``(task_id, fingerprint)``.

    Keeps the legacy ``task_starvation`` table untouched and copies its rows into
    the new table. Old rows therefore stay readable (both in place and through
    the copy) and continue to drive the legacy alert path during the transition.
    """
    if _setting(conn, "schema.task_blockage_v1"):
        return
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS task_blockage (
            task_id                  TEXT NOT NULL,
            blocker_fingerprint      TEXT NOT NULL DEFAULT 'task',
            kind                     TEXT NOT NULL DEFAULT 'gate',
            reason                   TEXT NOT NULL DEFAULT '',
            reason_hash              TEXT NOT NULL DEFAULT '',
            reason_history_json      TEXT NOT NULL DEFAULT '[]',
            first_seen_at            TEXT NOT NULL,
            last_seen_at             TEXT NOT NULL,
            gate_blocked_at          TEXT,
            last_run_failed_at       TEXT,
            last_failure_class       TEXT,
            failure_log_tail_ref     TEXT,
            alert_state              TEXT NOT NULL DEFAULT 'pending',
            alerted_at               TEXT,
            last_alert_reason_hash   TEXT,
            PRIMARY KEY (task_id, blocker_fingerprint)
        )
        """)
    try:
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_task_blockage_task "
            "ON task_blockage(task_id)")
        legacy_rows = conn.execute("SELECT * FROM task_starvation").fetchall()
    except sqlite3.OperationalError:
        legacy_rows = []
    for row in legacy_rows:
        try:
            task_id = row["task_id"]
        except (IndexError, KeyError):
            continue
        reason = str(row["reason"] or "")
        reason_hash = _blockage_reason_hash(reason)
        first_seen = row["first_seen_at"]
        alerted_at = row["alerted_at"]
        fingerprint = blockage_fingerprint_for_task(conn, task_id)
        history = json.dumps(
            [{"at": first_seen, "kind": "gate", "reason": reason,
              "hash": reason_hash}],
            ensure_ascii=False, sort_keys=True)
        conn.execute(
            "INSERT OR IGNORE INTO task_blockage "
            "(task_id, blocker_fingerprint, kind, reason, reason_hash, "
            " reason_history_json, first_seen_at, last_seen_at, gate_blocked_at, "
            " last_run_failed_at, last_failure_class, failure_log_tail_ref, "
            " alert_state, alerted_at, last_alert_reason_hash) "
            "VALUES (?,?,'gate',?,?,?,?,?,?,NULL,NULL,NULL,?,?,?)",
            (task_id, fingerprint, reason, reason_hash, history,
             first_seen, row["last_seen_at"], first_seen,
             "alerted" if alerted_at else "pending", alerted_at,
             reason_hash if alerted_at else None))
    _set_setting(conn, "schema.task_blockage_v1", "1")
    conn.commit()


def _migrate_blockage_gate_facts_v1(conn: sqlite3.Connection) -> None:
    """#306: structured claim-denial facts on the blockage record (additive).

    The gate alert and the HTTP 409 render the same facts object; storing it on
    the record means the alert never has to parse the human-readable reason.
    """
    if _setting(conn, "schema.blockage_gate_facts_v1"):
        return
    _add_column(conn, "task_blockage", "gate_facts_json TEXT")
    _set_setting(conn, "schema.blockage_gate_facts_v1", "1")
    conn.commit()


def _migrate_delegation_scope_v1(conn: sqlite3.Connection) -> None:
    """委派工单绑定创建时的 workflow/execution，避免旧 execution 的委派卡住新执行。"""
    if _setting(conn, "schema.delegation_scope_v1"):
        return
    for spec in ("parent_workflow_id TEXT", "parent_execution_no INTEGER"):
        try:
            conn.execute(f"ALTER TABLE tasks ADD COLUMN {spec}")
        except sqlite3.OperationalError:
            pass
    _set_setting(conn, "schema.delegation_scope_v1", "1")
    conn.commit()


def _migrate_delegation_request_v1(conn: sqlite3.Connection) -> None:
    """结构化委派请求 + 工单血缘（#35）：请求表 + tasks 血缘列。"""
    if _setting(conn, "schema.delegation_request_v1"):
        return
    for spec in ("artifact_step_id TEXT", "blocking_step_id TEXT", "reason TEXT"):
        try:
            conn.execute(f"ALTER TABLE tasks ADD COLUMN {spec}")
        except sqlite3.OperationalError:
            pass
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS delegation_requests (
            id                TEXT PRIMARY KEY,
            task_id           TEXT NOT NULL,
            workflow_id       TEXT,
            parent_step_id    TEXT NOT NULL,
            assignee          TEXT NOT NULL,
            artifact_step_id  TEXT,
            blocking_step_id  TEXT,
            scope_paths_json  TEXT NOT NULL DEFAULT '[]',
            acceptance_json   TEXT NOT NULL DEFAULT '[]',
            title             TEXT,
            description       TEXT,
            reason            TEXT,
            ttl_seconds       INTEGER,
            due_at            TEXT,
            requested_by      TEXT NOT NULL,
            status            TEXT NOT NULL DEFAULT 'pending',
            created_task_id   TEXT,
            consumed_at       TEXT,
            consumed_by       TEXT,
            created_at        TEXT NOT NULL,
            updated_at        TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_delegation_requests_task
            ON delegation_requests(task_id, status, created_at);
        """
    )
    _set_setting(conn, "schema.delegation_request_v1", "1")
    conn.commit()


def _migrate_context_return_v3(conn: sqlite3.Connection) -> None:
    """arm 时间/代际锚点：TTL 只看 armed_at，不被重试 attempts 延长；
    同目标重复 arm 也不刷新它，避免高频 mention 无限续命。"""
    if _setting(conn, "schema.context_return_v3"):
        return
    try:
        conn.execute("ALTER TABLE runs ADD COLUMN context_return_armed_at TEXT")
    except sqlite3.OperationalError:
        pass
    conn.execute(
        "UPDATE runs SET context_return_armed_at=COALESCE("
        "context_return_armed_at, context_return_last_attempt_at, started_at) "
        "WHERE context_return_after_turn=1 AND context_return_armed_at IS NULL")
    _set_setting(conn, "schema.context_return_v3", "1")
    conn.commit()


def _migrate_claim_release_v1(conn: sqlite3.Connection) -> None:
    """claim 延迟释放：有活跃 run 时先登记请求，run 结束后再 released。"""
    if _setting(conn, "schema.claim_release_v1"):
        return
    try:
        conn.execute(
            "ALTER TABLE task_role_claims ADD COLUMN release_requested_at TEXT")
    except sqlite3.OperationalError:
        pass
    # 旧数据里单负责人任务 claim 只写在 tasks.assignee 上；补一条 claim 记录，
    # 让 unclaim/submit/review 与团队任务使用同一套状态。
    conn.execute(
        "INSERT OR IGNORE INTO task_role_claims "
        "(task_id, role_slug, status, claimed_at, lease_expires_at, updated_at) "
        "SELECT id, assignee, 'working', COALESCE(claimed_at, updated_at), "
        "lease_expires_at, updated_at FROM tasks "
        "WHERE status='in_progress' AND assignee IS NOT NULL AND assignee<>''"
    )
    conn.execute(
        "INSERT OR IGNORE INTO task_role_claims "
        "(task_id, role_slug, status, claimed_at, lease_expires_at, submitted_at, updated_at) "
        "SELECT id, assignee, 'submitted', COALESCE(claimed_at, updated_at), "
        "NULL, updated_at, updated_at FROM tasks "
        "WHERE status='in_review' AND assignee IS NOT NULL AND assignee<>''"
    )
    _set_setting(conn, "schema.claim_release_v1", "1")
    conn.commit()


def _migrate_dispatch_child_v1(conn: sqlite3.Connection) -> None:
    """把旧的顶层 dispatched task 收敛为来源任务下的派遣子任务，并修复 NULL 去重。"""
    if _setting(conn, "schema.dispatch_child_v1"):
        return
    now = datetime.now(timezone.utc).isoformat()
    rows = conn.execute(
        "SELECT id, source_task_id FROM tasks "
        "WHERE COALESCE(type,'')='dispatched' AND parent_id IS NULL"
    ).fetchall()
    for row in rows:
        tid = row["id"]
        source_id = row["source_task_id"]
        source = conn.execute(
            "SELECT id FROM tasks WHERE id=? AND id<>?", (source_id, tid)
        ).fetchone() if source_id else None
        if source is not None:
            conn.execute(
                "UPDATE tasks SET parent_id=?, type='dispatch', updated_at=? WHERE id=?",
                (source_id, now, tid))
        else:
            # 找不到来源：不再作为顶层任务存在，保留审计但关闭。
            conn.execute(
                "UPDATE tasks SET status='closed', archived_at=?, "
                "dispatch_status='cancelled', updated_at=? WHERE id=?",
                (now, now, tid))
            conn.execute(
                "UPDATE task_dispatches SET status='cancelled', updated_at=? "
                "WHERE target_task_id=?", (now, tid))

    # 同一个请求在 source_slice_key 为 NULL 时曾被唯一索引放过；保留最早一条。
    active = conn.execute(
        "SELECT id, source_task_id, source_slice_key, target_role, request_hash, "
        "target_task_id FROM task_dispatches "
        "WHERE status IN ('open','return_ready','returning') "
        "ORDER BY created_at, rowid"
    ).fetchall()
    seen: set[tuple] = set()
    for row in active:
        key = (row["source_task_id"], row["source_slice_key"] or "",
               row["target_role"], row["request_hash"])
        if key in seen:
            conn.execute(
                "UPDATE task_dispatches SET status='cancelled', updated_at=? WHERE id=?",
                (now, row["id"]))
            conn.execute(
                "UPDATE tasks SET dispatch_status='cancelled', updated_at=? WHERE id=?",
                (now, row["target_task_id"]))
        else:
            seen.add(key)

    conn.execute("DROP INDEX IF EXISTS uq_task_dispatches_active_request")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_task_dispatches_active_request "
        "ON task_dispatches(source_task_id, COALESCE(source_slice_key,''), "
        "target_role, request_hash) "
        "WHERE status IN ('open','return_ready','returning')"
    )
    _set_setting(conn, "schema.dispatch_child_v1", "1")
    conn.commit()


def _migrate_run_recovery_v1(conn: sqlite3.Connection) -> None:
    """非 workflow run 失败后的自动恢复元数据。"""
    if _setting(conn, "schema.run_recovery_v1"):
        return
    for spec in (
        "recovery_count INTEGER NOT NULL DEFAULT 0",
        "next_retry_at TEXT",
        "recovered_by TEXT",
        "recovery_of_run_id TEXT",
        "recovery_exhausted INTEGER NOT NULL DEFAULT 0",
    ):
        try:
            conn.execute(f"ALTER TABLE runs ADD COLUMN {spec}")
        except sqlite3.OperationalError:
            pass
    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_runs_recovery "
        "ON runs(status, ended_at)",
        "CREATE INDEX IF NOT EXISTS idx_runs_recovered_by "
        "ON runs(recovered_by)",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass
    _set_setting(conn, "schema.run_recovery_v1", "1")
    conn.commit()


def _repo_key(name: str | None) -> str:
    """与 services.repo_catalog.repo_key 保持一致的 canonical key（避免 db→services 依赖）。"""
    import unicodedata
    text = unicodedata.normalize("NFKC", str(name or "")).strip().replace("\\", "/")
    text = text.rstrip("/").split("/")[-1]
    if text.endswith(".git"):
        text = text[:-4]
    return re.sub(r"[\s_]+", "-", text.casefold()).strip("-")


def _display_repo(name: str | None) -> str:
    import unicodedata
    text = unicodedata.normalize("NFKC", str(name or "")).strip().replace("\\", "/")
    text = text.rstrip("/").split("/")[-1]
    if text.endswith(".git"):
        text = text[:-4]
    return text or "shared"


def _collect_repo_names(conn: sqlite3.Connection) -> set[str]:
    names: set[str] = set()
    queries = (
        "SELECT DISTINCT repo FROM notes WHERE repo IS NOT NULL AND repo<>''",
        "SELECT DISTINCT repo FROM lessons WHERE repo IS NOT NULL AND repo<>''",
        "SELECT DISTINCT repo FROM workspace_knowledge WHERE repo IS NOT NULL AND repo<>''",
        "SELECT DISTINCT repo FROM workspaces WHERE repo IS NOT NULL AND repo<>''",
        "SELECT DISTINCT knowledge_repo FROM workspaces WHERE knowledge_repo IS NOT NULL AND knowledge_repo<>''",
        "SELECT DISTINCT repo FROM task_knowledge_repos WHERE repo IS NOT NULL AND repo<>''",
    )
    for sql in queries:
        try:
            for row in conn.execute(sql).fetchall():
                name = _display_repo(row[0])
                if name and _repo_key(name) != "shared":
                    names.add(name)
        except sqlite3.OperationalError:
            continue
    try:
        from .. import config
        root = config.REPOS_DIR
        if root.exists():
            for p in root.iterdir():
                if p.is_dir() and not p.name.startswith("."):
                    name = _display_repo(p.name)
                    if name and _repo_key(name) != "shared":
                        names.add(name)
    except Exception:  # noqa: BLE001
        pass
    return names


def _migrate_knowledge_quality_v1(conn: sqlite3.Connection) -> None:
    """知识质量门：质量缓存列 + 使用反馈表。"""
    if _setting(conn, "schema.knowledge_quality_v1"):
        return
    for table, spec in (
        ("repo_knowledge", "quality_json TEXT NOT NULL DEFAULT '{}'"),
        ("repo_knowledge", "quality_score REAL NOT NULL DEFAULT 0"),
        ("repo_knowledge", "quality_checked_at TEXT"),
        ("task_knowledge", "quality_json TEXT NOT NULL DEFAULT '{}'"),
        ("task_knowledge", "quality_score REAL NOT NULL DEFAULT 0"),
        ("task_knowledge", "quality_checked_at TEXT"),
        ("task_knowledge", "completeness REAL NOT NULL DEFAULT 0"),
        ("task_knowledge", "content_hash TEXT"),
        ("task_knowledge", "review_at TEXT"),
        ("workspace_knowledge", "quality_json TEXT NOT NULL DEFAULT '{}'"),
        ("workspace_knowledge", "quality_score REAL NOT NULL DEFAULT 0"),
        ("workspace_knowledge", "quality_checked_at TEXT"),
    ):
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {spec}")
        except sqlite3.OperationalError:
            pass
    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_repo_knowledge_quality "
        "ON repo_knowledge(status, quality_score DESC)",
        "CREATE INDEX IF NOT EXISTS idx_task_knowledge_quality "
        "ON task_knowledge(status, quality_score DESC)",
        "CREATE INDEX IF NOT EXISTS idx_workspace_knowledge_quality "
        "ON workspace_knowledge(status, quality_score DESC)",
        """CREATE TABLE IF NOT EXISTS knowledge_feedback (
            id TEXT PRIMARY KEY,
            card_table TEXT NOT NULL,
            card_id TEXT NOT NULL,
            task_id TEXT,
            run_id TEXT,
            role_slug TEXT,
            signal TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )""",
        "CREATE INDEX IF NOT EXISTS idx_knowledge_feedback_card "
        "ON knowledge_feedback(card_table, card_id, created_at DESC)",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass
    _set_setting(conn, "schema.knowledge_quality_v1", "1")
    conn.commit()


def _migrate_notes_repo_ids_v2(conn: sqlite3.Connection) -> None:
    """回填迁移后新产生的 notes.repo_id（v1 只回填了当时已有行）。

    解析顺序：alias 表 → 注册表 canonical id。仍无法解析的名称保持 NULL，
    不自动创建主题库，避免把历史杂项写成正式主题。
    """
    if _setting(conn, "schema.notes_repo_id_v2"):
        return
    try:
        rows = conn.execute(
            "SELECT rowid, repo FROM notes "
            "WHERE repo IS NOT NULL AND repo<>'' "
            "AND (repo_id IS NULL OR repo_id='')"
        ).fetchall()
        for row in rows:
            key = _repo_key(row["repo"])
            if not key or key == "shared":
                continue
            hit = conn.execute(
                "SELECT repo_id FROM knowledge_repo_aliases WHERE alias_key=?",
                (key,)).fetchone()
            repo_id = hit["repo_id"] if hit is not None else None
            if not repo_id:
                hit = conn.execute(
                    "SELECT id FROM knowledge_repos WHERE id=?", (key,)).fetchone()
                repo_id = hit["id"] if hit is not None else None
            if repo_id:
                conn.execute(
                    "UPDATE notes SET repo_id=? WHERE rowid=?",
                    (repo_id, row[0]))
    except sqlite3.OperationalError:
        pass
    _set_setting(conn, "schema.notes_repo_id_v2", "1")
    conn.commit()


def _migrate_task_knowledge_version_v1(conn: sqlite3.Connection) -> None:
    """任务知识版本号：expected_version 必须真实生效，而不是静默跳过。"""
    if _setting(conn, "schema.task_knowledge_version_v1"):
        return
    try:
        conn.execute(
            "ALTER TABLE task_knowledge ADD COLUMN version INTEGER NOT NULL DEFAULT 1")
    except sqlite3.OperationalError:
        pass
    _set_setting(conn, "schema.task_knowledge_version_v1", "1")
    conn.commit()


def _migrate_knowledge_repos_v1(conn: sqlite3.Connection) -> None:
    """主题知识库注册表 + repo_id 回填 + repo_knowledge FTS。"""
    if _setting(conn, "schema.knowledge_repos_v1"):
        return
    for table, spec in (
        ("notes", "repo_id TEXT"),
        ("lessons", "repo_id TEXT"),
        ("workspace_knowledge", "repo_id TEXT"),
        ("tasks", "knowledge_mode TEXT NOT NULL DEFAULT 'auto'"),
        ("task_knowledge_repos", "scope TEXT NOT NULL DEFAULT 'shared'"),
        ("task_knowledge_repos", "repo_id TEXT"),
        ("task_knowledge_repos", "path TEXT"),
        ("task_knowledge_repos", "is_primary INTEGER NOT NULL DEFAULT 0"),
        ("task_knowledge", "repo_id TEXT"),
        ("task_knowledge", "repo_key TEXT"),
        ("task_knowledge", "path TEXT"),
    ):
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {spec}")
        except sqlite3.OperationalError:
            pass
    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_task_knowledge_repos_scope "
        "ON task_knowledge_repos(task_id, scope, status)",
        "CREATE INDEX IF NOT EXISTS idx_notes_repo_id ON notes(repo_id)",
        "CREATE INDEX IF NOT EXISTS idx_lessons_repo_id ON lessons(repo_id)",
        "CREATE INDEX IF NOT EXISTS idx_workspace_knowledge_repo_id "
        "ON workspace_knowledge(repo_id)",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass
    now = datetime.now(timezone.utc).isoformat()
    for name in sorted(_collect_repo_names(conn)):
        key = _repo_key(name)
        if not key or key == "shared":
            continue
        conn.execute(
            "INSERT OR IGNORE INTO knowledge_repos "
            "(id, display_name, description, status, created_by, needs_review, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (key, name, "", "active", "migration", 1, now, now),
        )
        conn.execute(
            "INSERT OR IGNORE INTO knowledge_repo_aliases "
            "(alias_key, repo_id, alias, created_at) VALUES (?,?,?,?)",
            (key, key, name, now),
        )
    for table in ("notes", "lessons", "workspace_knowledge"):
        try:
            rows = conn.execute(
                f"SELECT rowid, repo FROM {table} WHERE repo IS NOT NULL AND repo<>''"
            ).fetchall()
            for row in rows:
                key = _repo_key(row[1])
                if key and key != "shared":
                    conn.execute(
                        f"UPDATE {table} SET repo_id=? WHERE rowid=?", (key, row[0]))
        except sqlite3.OperationalError:
            pass
    try:
        conn.execute(
            "UPDATE task_knowledge_repos SET scope='shared' "
            "WHERE scope IS NULL OR scope=''")
        rows = conn.execute(
            "SELECT task_id, repo FROM task_knowledge_repos "
            "WHERE repo IS NOT NULL AND repo<>''").fetchall()
        for row in rows:
            key = _repo_key(row[1])
            if key and key != "shared":
                conn.execute(
                    "UPDATE task_knowledge_repos SET repo_id=? "
                    "WHERE task_id=? AND repo=?", (key, row[0], row[1]))
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute(
            "UPDATE workspaces SET knowledge_repo=repo "
            "WHERE (knowledge_repo IS NULL OR knowledge_repo='') "
            "AND repo IS NOT NULL AND repo<>''")
    except sqlite3.OperationalError:
        pass
    _ensure_repo_knowledge_fts(conn)
    _set_setting(conn, "schema.knowledge_repos_v1", "1")
    conn.commit()


def _migrate_repo_split_v1(conn: sqlite3.Connection) -> None:
    """旧 `tasks.repo`（执行仓库）→ task_workspaces.source_repo + 主知识主题。"""
    if _setting(conn, "schema.repo_split_v1"):
        return
    try:
        from .. import config
    except Exception:  # noqa: BLE001
        config = None
    now = datetime.now(timezone.utc).isoformat()
    tasks = conn.execute(
        "SELECT id, repo, base_branch, parent_id FROM tasks ORDER BY created_at"
    ).fetchall()
    for task in tasks:
        tid = str(task["id"])
        old = str(task["repo"] or "").strip() or None
        source_repo = old
        # 为旧任务登记 task workspace（目录仍按需创建）。
        has_ws = conn.execute(
            "SELECT 1 FROM task_workspaces WHERE task_id=?", (tid,)).fetchone()
        ws_path = ""
        if config is not None:
            ws_path = str(config.TASK_WORKSPACES_DIR / _safe_task_segment(tid))
        if not has_ws:
            conn.execute(
                "INSERT OR IGNORE INTO task_workspaces "
                "(id, task_id, path, kind, source_repo, base_branch, status, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (hashlib.sha1(tid.encode("utf-8")).hexdigest()[:16], tid,
                 ws_path, "git_worktree" if old else "data", source_repo,
                 task["base_branch"], "active", now, now),
            )
        elif old:
            conn.execute(
                "UPDATE task_workspaces SET source_repo=COALESCE(source_repo, ?), "
                "kind=CASE WHEN kind='data' AND ? IS NOT NULL THEN 'git_worktree' ELSE kind END, "
                "updated_at=? WHERE task_id=?",
                (old, old, now, tid),
            )
        # 已有 applied 绑定优先；否则旧 repo 若在注册表则作为主题；否则任务级 local。
        binding = conn.execute(
            "SELECT repo, repo_id FROM task_knowledge_repos "
            "WHERE task_id=? AND status='applied' ORDER BY score DESC, repo LIMIT 1",
            (tid,)).fetchone()
        registry_old = None
        if old:
            registry_old = conn.execute(
                "SELECT id FROM knowledge_repos WHERE id=? AND status='active'",
                (_repo_key(old),)).fetchone()
        if binding is not None:
            primary = str(binding["repo"])
            rule, mode = "binding", "bound"
        elif registry_old is not None:
            primary = old
            rule, mode = "topic", "bound"
        elif old:
            primary = old
            rule, mode = "local", "local"
        else:
            primary = None
            rule, mode = "temp", "temp"
        conn.execute(
            "UPDATE tasks SET repo=?, knowledge_mode=?, updated_at=? WHERE id=?",
            (primary, mode, now, tid))
        if primary:
            existing = conn.execute(
                "SELECT 1 FROM task_knowledge_repos WHERE task_id=? AND repo=?",
                (tid, primary)).fetchone()
            key = _repo_key(primary)
            if existing is None:
                conn.execute(
                    "INSERT INTO task_knowledge_repos "
                    "(task_id, repo, source, status, confidence, score, matched_tags_json, "
                    " reason, scope, repo_id, path, is_primary, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (tid, primary, "migrated", "applied", 1.0, 1.0, "[]",
                     f"migrated:{rule}", "local" if mode == "local" else "shared",
                     key, (f"{ws_path}/knowledge/{key}" if mode == "local" else None),
                     1, now, now),
                )
            else:
                conn.execute(
                    "UPDATE task_knowledge_repos SET repo_id=COALESCE(repo_id, ?), "
                    "scope=?, path=COALESCE(path, ?), is_primary=1, updated_at=? "
                    "WHERE task_id=? AND repo=?",
                    (key, "local" if mode == "local" else "shared",
                     (f"{ws_path}/knowledge/{key}" if mode == "local" else None),
                     now, tid, primary),
                )
            conn.execute(
                "UPDATE task_knowledge_repos SET is_primary=0 "
                "WHERE task_id=? AND repo<>?", (tid, primary))
    _set_setting(conn, "schema.repo_split_v1", "1")
    conn.commit()


def _safe_task_segment(task_id: str) -> str:
    """与 services.knowledge.task_path_segment 保持一致的目录段算法。"""
    raw = str(task_id or "")
    safe = re.sub(r"[^\w.+-]", "_", raw)[:64]
    if safe in ("", ".", "..") or not safe.strip("."):
        safe = "task"
    if safe != raw:
        safe = f"{safe[:64]}-{hashlib.sha1(raw.encode('utf-8')).hexdigest()[:8]}"
    return safe


def _migrate_notes_metadata(conn: sqlite3.Connection) -> None:
    """一次性回填旧 notes 的 scope/task/kind/updated_at/hash，并重建 notes_fts。"""
    marker = _setting(conn, "schema.notes_metadata_v1")
    if marker:
        return
    tasks = conn.execute("SELECT id, tags_json, repo FROM tasks").fetchall()
    seg_to_task: dict[str, str | None] = {}
    task_meta: dict[str, dict] = {}
    for task in tasks:
        tid = str(task["id"])
        seg = _safe_task_segment(tid)
        if seg in seg_to_task and seg_to_task[seg] != tid:
            seg_to_task[seg] = None  # 目录名冲突：无法唯一恢复
        else:
            seg_to_task[seg] = tid
        task_meta[tid] = {"tags": task["tags_json"] or "[]", "repo": task["repo"]}
    rows = conn.execute(
        "SELECT rowid, path, content, created_at FROM notes").fetchall()
    for row in rows:
        path = str(row["path"] or "")
        content = str(row["content"] or "")
        values = {
            "updated_at": row["created_at"],
            "content_hash": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        }
        update = (
            "UPDATE notes SET updated_at=COALESCE(updated_at, ?), "
            "content_hash=COALESCE(content_hash, ?)"
        )
        params: list = [values["updated_at"], values["content_hash"]]
        if path.startswith("knowledge/"):
            parts = path.split("/")
            seg = parts[1] if len(parts) > 1 else ""
            tid = seg_to_task.get(seg)
            update += ", kind='task_snapshot', scope=?"
            params.append("task" if tid else "unclassified")
            # 目录名就是旧快照唯一可用的任务标识：匹配不到现存任务时把目录名
            # 保留在 source_task（scope 仍为 unclassified，不会自动注入）。
            update += ", task_id=?"
            params.append(tid)
            if tid:
                update += ", source_task=?, tags_json=?, repo=?"
                params.extend([tid,
                               task_meta.get(tid, {}).get("tags", "[]"),
                               task_meta.get(tid, {}).get("repo")])
            elif seg:
                update += ", source_task=?"
                params.append(seg)
        update += " WHERE rowid=?"
        params.append(row["rowid"])
        conn.execute(update, params)
    # 重建 notes_fts（触发器可能已同步过，最终以 notes 为准）
    try:
        conn.execute("DELETE FROM notes_fts")
        conn.execute(
            "INSERT INTO notes_fts(rowid, note_id, role_slug, kind, tags, content) "
            "SELECT rowid, id, role_slug, kind, tags_json, content FROM notes")
    except sqlite3.OperationalError:
        pass
    _set_setting(conn, "schema.notes_metadata_v1", "1")
    conn.commit()


def _migrate_legacy_note_scopes(conn: sqlite3.Connection) -> None:
    """旧 notes/ 笔记回填为 role scope（可跨任务复用），knowledge/ 快照保持原判。

    v1 迁移把未知 scope 的旧行留在 unclassified；那会让角色已有的普通笔记
    从检索/CIC 里消失。普通 notes 位于角色 home 内，默认就是角色可复用知识。
    """
    marker = _setting(conn, "schema.notes_metadata_v2")
    if marker:
        return
    conn.execute(
        "UPDATE notes SET scope='role' "
        "WHERE scope='unclassified' AND path NOT LIKE 'knowledge/%'")
    _set_setting(conn, "schema.notes_metadata_v2", "1")
    conn.commit()


def _ensure_notes_path_unique(conn: sqlite3.Connection) -> None:
    """确保 `(role_slug, path)` 唯一：一个笔记文件对应一行索引。

    - 旧库可能因 append 多次写入留下同 path 多行：按文件是真相合并内容，
      保留最新一行的元数据/id，再删除其余行；
    - 唯一索引是 write_note upsert 的冲突目标；
    - 旧的普通索引被唯一索引取代。
    """
    marker = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' "
        "AND name='idx_notes_role_path_unique'").fetchone()
    unique_ok = marker is not None
    if not unique_ok:
        groups = conn.execute(
            "SELECT role_slug, path FROM notes GROUP BY role_slug, path "
            "HAVING COUNT(*) > 1").fetchall()
        for group in groups:
            rows = conn.execute(
                "SELECT rowid, content, created_at, updated_at FROM notes "
                "WHERE role_slug=? AND path=? "
                "ORDER BY COALESCE(created_at, ''), rowid",
                (group["role_slug"], group["path"])).fetchall()
            if not rows:
                continue
            keep = max(
                rows,
                key=lambda r: (str(r["updated_at"] or r["created_at"] or ""), r["rowid"]))
            parts: list[str] = []
            seen: set[str] = set()
            for r in rows:
                text = str(r["content"] or "")
                if not text:
                    continue
                digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
                if digest in seen:
                    continue
                seen.add(digest)
                parts.append(text)
            merged = "\n".join(parts)
            conn.execute(
                "UPDATE notes SET content=?, content_hash=?, "
                "updated_at=COALESCE(updated_at, ?) WHERE rowid=?",
                (merged, hashlib.sha256(merged.encode("utf-8")).hexdigest(),
                 keep["updated_at"] or keep["created_at"], keep["rowid"]))
            conn.execute(
                "DELETE FROM notes WHERE role_slug=? AND path=? AND rowid<>?",
                (group["role_slug"], group["path"], keep["rowid"]))
        try:
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_notes_role_path_unique "
                "ON notes(role_slug, path)")
            unique_ok = True
        except sqlite3.OperationalError:
            # 极端异常数据下保留非唯一索引；write_note 会退化为 DELETE+INSERT。
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_notes_role_path "
                "ON notes(role_slug, path)")
    if unique_ok:
        try:
            conn.execute("DROP INDEX IF EXISTS idx_notes_role_path")
        except sqlite3.OperationalError:
            pass
    conn.commit()


def _reset_legacy_token_usage_once(conn: sqlite3.Connection) -> None:
    """一次性清空旧版 token 记账。

    旧逻辑在每条 assistant 事件上记账：同一轮会重复累计完整 input/cache，且
    assistant.usage.output_tokens 恒为 0（真实输出在 result 事件里）。这些行
    无法恢复真实输出，清空后由 result 事件重新开始准确统计。
    """
    if _setting(conn, "schema.token_usage_reset_v1"):
        return
    conn.execute("DELETE FROM token_usage")
    _set_setting(conn, "schema.token_usage_reset_v1", "1")
    conn.commit()


def _notes_path_is_unique(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' "
        "AND name='idx_notes_role_path_unique'").fetchone() is not None


def _migrate_rsi_v150(conn: sqlite3.Connection) -> None:
    """v1.50 角色 RSI 地基迁移（幂等）。

    - role_versions: evolution/config 版本、存档 manifest、完整性、软删
    - proposals: 候选归档字段与 active dedupe 索引
    - eval_runs / runtime_proposals: 仅新增的 2 个持久状态家族
    - runs.role_space_version / notes provenance
    """
    # ---- role_versions -------------------------------------------------
    _add_column(conn, "role_versions", "kind TEXT NOT NULL DEFAULT 'config'")
    _add_column(conn, "role_versions", "status TEXT NOT NULL DEFAULT 'archived'")
    _add_column(conn, "role_versions", "parent_version INTEGER")
    _add_column(conn, "role_versions", "space_manifest_path TEXT")
    _add_column(conn, "role_versions", "space_manifest_hash TEXT")
    _add_column(conn, "role_versions", "charter_digest TEXT")
    _add_column(conn, "role_versions", "eval_run_id TEXT")
    _add_column(conn, "role_versions", "origin_candidate_id TEXT")
    _add_column(conn, "role_versions", "promoted_at TEXT")
    _add_column(conn, "role_versions", "promoted_by TEXT")
    _add_column(conn, "role_versions", "note TEXT")
    _add_column(conn, "role_versions", "content_hash TEXT")
    _add_column(conn, "role_versions", "updated_at TEXT")
    _add_column(conn, "role_versions", "coalesced_count INTEGER NOT NULL DEFAULT 1")
    _add_column(conn, "role_versions", "deleted_at TEXT")
    _add_column(conn, "role_versions", "purged_at TEXT")
    _add_column(conn, "role_versions", "integrity_status TEXT")
    _add_column(conn, "role_versions", "last_verified_at TEXT")
    _add_column(conn, "role_versions", "role_tools_json TEXT")
    # 历史行：一律 config/archived，不冒充 evolution active；保留可审计。
    rows = conn.execute(
        "SELECT slug, version, definition_json, created_at, content_hash "
        "FROM role_versions").fetchall()
    for row in rows:
        digest = row["content_hash"] or hashlib.sha256(
            (row["definition_json"] or "").encode("utf-8")).hexdigest()
        conn.execute(
            "UPDATE role_versions SET kind=COALESCE(NULLIF(kind,''), 'config'), "
            "status=COALESCE(NULLIF(status,''), 'archived'), content_hash=?, "
            "updated_at=COALESCE(NULLIF(updated_at,''), created_at), "
            "coalesced_count=COALESCE(coalesced_count, 1), "
            "integrity_status=COALESCE(NULLIF(integrity_status,''), 'unverified') "
            "WHERE slug=? AND version=?",
            (digest, row["slug"], row["version"]))
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_role_versions_list "
        "ON role_versions(slug, kind, status, created_at DESC)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_role_versions_hash "
        "ON role_versions(slug, kind, content_hash)")

    # ---- proposals（候选归档；legacy 行保持 portrait/proposal_only） ----
    _add_column(conn, "proposals", "kind TEXT NOT NULL DEFAULT 'portrait'")
    _add_column(conn, "proposals", "tier TEXT NOT NULL DEFAULT 'proposal_only'")
    _add_column(conn, "proposals", "cycle_id TEXT")
    _add_column(conn, "proposals", "dedupe_key TEXT")
    _add_column(conn, "proposals", "base_version INTEGER")
    _add_column(conn, "proposals", "applied_version INTEGER")
    _add_column(conn, "proposals", "parent_id TEXT")
    _add_column(conn, "proposals", "evidence_json TEXT NOT NULL DEFAULT '[]'")
    _add_column(conn, "proposals", "manifest_json TEXT NOT NULL DEFAULT '{}'")
    _add_column(conn, "proposals", "predictions_json TEXT NOT NULL DEFAULT '{}'")
    _add_column(conn, "proposals", "diagnosis_json TEXT")
    _add_column(conn, "proposals", "eval_id TEXT")
    _add_column(conn, "proposals", "updated_at TEXT")
    _add_column(conn, "proposals", "decided_by TEXT")
    _add_column(conn, "proposals", "decision_note TEXT")
    conn.execute(
        "UPDATE proposals SET updated_at=COALESCE(NULLIF(updated_at,''), created_at)")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_proposals_active_dedupe "
        "ON proposals(role_slug, dedupe_key) "
        "WHERE status IN ('draft','queued','evaluating','pending','applied')")

    # ---- eval_runs（新家族，单写者 services.role_eval） -----------------
    conn.execute(
        """CREATE TABLE IF NOT EXISTS eval_runs (
            id                TEXT PRIMARY KEY,
            role_slug         TEXT NOT NULL,
            candidate_id      TEXT,
            baseline_version  INTEGER,
            candidate_version INTEGER,
            baseline_working_set_hash TEXT,
            candidate_working_set_hash TEXT,
            suite_id          TEXT NOT NULL,
            suite_digest      TEXT NOT NULL,
            held_in_json      TEXT NOT NULL DEFAULT '{}',
            held_out_json     TEXT NOT NULL DEFAULT '{}',
            diagnosis_json    TEXT NOT NULL DEFAULT '{}',
            integrity_json    TEXT NOT NULL DEFAULT '{}',
            cost_json         TEXT NOT NULL DEFAULT '{}',
            request_json      TEXT NOT NULL DEFAULT '{}',
            verdict           TEXT NOT NULL DEFAULT 'inconclusive',
            status            TEXT NOT NULL DEFAULT 'queued',
            error             TEXT,
            created_at        TEXT NOT NULL,
            started_at        TEXT,
            finished_at       TEXT
        )""")
    _add_column(conn, "eval_runs", "baseline_working_set_hash TEXT")
    _add_column(conn, "eval_runs", "candidate_working_set_hash TEXT")
    _add_column(conn, "eval_runs", "request_json TEXT NOT NULL DEFAULT '{}'")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_eval_runs_role "
        "ON eval_runs(role_slug, created_at DESC)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_eval_runs_candidate "
        "ON eval_runs(candidate_id)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_eval_runs_status ON eval_runs(status)")

    # ---- runtime_proposals（新家族，单写者 services.runtime_proposals） --
    conn.execute(
        """CREATE TABLE IF NOT EXISTS runtime_proposals (
            id                    TEXT PRIMARY KEY,
            dedupe_sig            TEXT NOT NULL,
            component_type        TEXT NOT NULL,
            component_key         TEXT NOT NULL,
            runtime_id            TEXT,
            title                 TEXT NOT NULL,
            severity              TEXT NOT NULL DEFAULT 'medium',
            status                TEXT NOT NULL DEFAULT 'draft',
            origin                TEXT NOT NULL DEFAULT 'agent',
            origin_role           TEXT,
            summary               TEXT NOT NULL,
            root_cause_hypothesis TEXT,
            proposed_change_md    TEXT NOT NULL,
            verification_md       TEXT,
            risk_md               TEXT,
            evidence_count        INTEGER NOT NULL DEFAULT 1,
            markdown_path         TEXT,
            export_path           TEXT,
            decision_note         TEXT,
            decided_by            TEXT,
            decided_at            TEXT,
            applied_ref           TEXT,
            verified_at           TEXT,
            created_at            TEXT NOT NULL,
            updated_at            TEXT NOT NULL
        )""")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_runtime_proposals_active "
        "ON runtime_proposals(dedupe_sig) "
        "WHERE status IN ('draft','open','triaged','accepted','implemented')")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_runtime_proposals_status "
        "ON runtime_proposals(status, created_at DESC)")

    # ---- runs / notes ---------------------------------------------------
    _add_column(conn, "runs", "role_space_version INTEGER")
    _add_column(conn, "runs", "working_set_hash TEXT")
    _add_column(conn, "notes", "origin TEXT NOT NULL DEFAULT 'system'")
    _add_column(conn, "notes", "source_cycle_id TEXT")
    _add_column(conn, "notes", "source_role_version INTEGER")
    _add_column(conn, "notes", "last_modified_by TEXT")


def _migrate_run_completion_policy_v1(conn: sqlite3.Connection) -> None:
    """v1.85: explicit turn-end completion policy for one-shot runs.

    ``submit`` is the historical task-run contract. ``turn`` closes the run at
    the first turn boundary (reminder/RSI reflection/eval jobs); it is the
    interface fact that replaces the old ``reminder_wakes`` side-table special
    case. Existing reflection runs are backfilled so a restart can finish them.
    """
    if _setting(conn, "schema.run_completion_policy_v1"):
        return
    _add_column(conn, "runs", "completion_policy TEXT NOT NULL DEFAULT 'submit'")
    conn.execute(
        "UPDATE runs SET completion_policy='turn' WHERE origin='rsi_reflect'")
    _set_setting(conn, "schema.run_completion_policy_v1", "1")
    conn.commit()


def _migrate_run_snapshot_pin_v1(conn: sqlite3.Connection) -> None:
    """#337: record the published snapshot each run executes.

    Additive columns only; existing runs keep NULL (legacy/unpinned) and the
    read path stays on live files until ``ROLE_SNAPSHOT_PINNING_ENABLED`` is
    switched on after the initial per-Role publish. Idempotent and does not
    bump ``SCHEMA_VERSION``.
    """
    if _setting(conn, "schema.run_snapshot_pin_v1"):
        return
    _add_column(conn, "runs", "role_snapshot_version INTEGER")
    _add_column(conn, "runs", "role_snapshot_digest TEXT")
    _add_column(conn, "runs", "role_snapshot_status TEXT")
    _set_setting(conn, "schema.run_snapshot_pin_v1", "1")
    conn.commit()


def _migrate_workflow_snapshot_map_v1(conn: sqlite3.Connection) -> None:
    """#338: persist a workflow's fixed ``role -> published snapshot`` map.

    Additive column only; legacy workflows keep NULL (no fixed map) and keep
    resolving the publish pointer per run. Idempotent; no ``SCHEMA_VERSION``
    bump.
    """
    if _setting(conn, "schema.workflow_snapshot_map_v1"):
        return
    _add_column(conn, "workflows", "role_snapshot_map TEXT")
    _set_setting(conn, "schema.workflow_snapshot_map_v1", "1")
    conn.commit()


def _workflow_status_from_map(raw_map: str | None) -> str:
    """Attribution state of an existing workflow row (#339)."""
    if not raw_map:
        return "unpinned"
    try:
        snapshot_map = json.loads(raw_map)
    except (TypeError, ValueError):
        return "unpinned"
    if not isinstance(snapshot_map, dict):
        return "unpinned"
    for entry in snapshot_map.values():
        if isinstance(entry, dict) and entry.get("status") == "pinned":
            return "pinned"
    return "unpinned"


def _migrate_unpinned_legacy_v1(conn: sqlite3.Connection) -> None:
    """#339: mark pre-existing records that cannot be reproduced as ``unpinned``.

    Legacy workflows get an explicit state, never a fabricated role map, and
    existing runs/evaluations are labelled instead of being backfilled with
    today's files or digests. Idempotent; no ``SCHEMA_VERSION`` bump.
    """
    if _setting(conn, "schema.unpinned_legacy_v1"):
        return
    _add_column(conn, "workflows", "role_snapshot_status TEXT")
    _add_column(conn, "role_evaluations", "role_snapshot_status TEXT")
    for row in conn.execute(
            "SELECT id, role_snapshot_map FROM workflows "
            "WHERE role_snapshot_status IS NULL").fetchall():
        conn.execute(
            "UPDATE workflows SET role_snapshot_status=? WHERE id=?",
            (_workflow_status_from_map(row["role_snapshot_map"]), row["id"]))
    conn.execute(
        "UPDATE runs SET role_snapshot_status='unpinned' "
        "WHERE role_snapshot_status IS NULL")
    conn.execute(
        "UPDATE role_evaluations SET role_snapshot_status='unpinned' "
        "WHERE role_snapshot_status IS NULL")
    _set_setting(conn, "schema.unpinned_legacy_v1", "1")
    conn.commit()


def _migrate_lobby_indexes_v1(conn: sqlite3.Connection) -> None:
    """任务大厅热路径索引：每任务最新 workflow / 每角色最新 run（幂等）。"""
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_workflows_task_created "
        "ON workflows(task_id, created_at DESC)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_runs_task_role_started "
        "ON runs(task_id, role_slug, started_at DESC)")


def _migrate_background_jobs_v1(conn: sqlite3.Connection) -> None:
    """#453: additive background job ledger (idempotent; SCHEMA_VERSION stays 5).

    Stores the unified background job records so job status/idempotency/retry
    survive process restarts; handlers never hold a connection across work.
    """
    conn.execute("""
        CREATE TABLE IF NOT EXISTS background_jobs (
            id               TEXT PRIMARY KEY,
            kind             TEXT NOT NULL,
            status           TEXT NOT NULL,
            idempotency_key  TEXT,
            payload_json     TEXT NOT NULL DEFAULT '{}',
            result_json      TEXT,
            error            TEXT,
            attempts         INTEGER NOT NULL DEFAULT 0,
            max_attempts     INTEGER NOT NULL DEFAULT 1,
            timeout_seconds  REAL,
            owner_role       TEXT,
            owner_task_id    TEXT,
            created_at       TEXT NOT NULL,
            started_at       TEXT,
            finished_at      TEXT,
            updated_at       TEXT NOT NULL
        )""")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_background_jobs_idempotency "
        "ON background_jobs(kind, idempotency_key) "
        "WHERE idempotency_key IS NOT NULL")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_background_jobs_status "
        "ON background_jobs(status, created_at)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_background_jobs_owner "
        "ON background_jobs(owner_role, created_at DESC)")


def _migrate_work_queue_contract_v1(conn: sqlite3.Connection) -> None:
    """#487: unified durable work-queue contract columns (additive; v5 safe).

    Adds claim token, monotonic fence, heartbeat/lease expiry, next-available
    time and idempotency key to the three durable queue tables. Existing
    domains keep their authoritative tables/status vocabularies; the shared
    contract lives in ``anvil.services.work_queue``. Idempotent and additive:
    ``SCHEMA_VERSION`` stays 5 so existing v5 databases open unchanged.
    """
    if _setting(conn, "schema.work_queue_contract_v1"):
        return
    table_specs = (
        ("background_jobs", (
            "claim_token TEXT",
            "fence INTEGER NOT NULL DEFAULT 0",
            "heartbeat_at TEXT",
            "lease_expires_at TEXT",
            "next_available_at TEXT",
        )),
        ("run_deliveries", (
            "idempotency_key TEXT",
            "max_attempts INTEGER NOT NULL DEFAULT 3",
            "claim_token TEXT",
            "fence INTEGER NOT NULL DEFAULT 0",
            "heartbeat_at TEXT",
            "lease_expires_at TEXT",
            "next_available_at TEXT",
        )),
        ("wake_requests", (
            "updated_at TEXT",
            "idempotency_key TEXT",
            "max_attempts INTEGER NOT NULL DEFAULT 24",
            "claim_token TEXT",
            "fence INTEGER NOT NULL DEFAULT 0",
            "heartbeat_at TEXT",
            "lease_expires_at TEXT",
            "next_available_at TEXT",
        )),
    )
    existing = {
        str(row[0]) for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    for table, columns in table_specs:
        if table not in existing:
            continue
        for ddl in columns:
            _add_column(conn, table, ddl)
    if "run_deliveries" in existing:
        conn.execute(
            "UPDATE run_deliveries SET next_available_at="
            "COALESCE(next_available_at, next_delivery_at, enqueued_at) "
            "WHERE next_available_at IS NULL")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_run_deliveries_idempotency "
            "ON run_deliveries(idempotency_key) "
            "WHERE idempotency_key IS NOT NULL")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_run_deliveries_queue_due "
            "ON run_deliveries(status, next_available_at, lease_expires_at)")
    if "wake_requests" in existing:
        conn.execute(
            "UPDATE wake_requests SET updated_at="
            "COALESCE(updated_at, claimed_at, created_at) "
            "WHERE updated_at IS NULL")
        conn.execute(
            "UPDATE wake_requests SET next_available_at="
            "COALESCE(next_available_at, created_at) "
            "WHERE next_available_at IS NULL")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_wake_requests_idempotency "
            "ON wake_requests(idempotency_key) "
            "WHERE idempotency_key IS NOT NULL")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_wake_requests_queue_due "
            "ON wake_requests(status, next_available_at, lease_expires_at)")
    if "background_jobs" in existing:
        conn.execute(
            "UPDATE background_jobs SET next_available_at="
            "COALESCE(next_available_at, created_at) "
            "WHERE next_available_at IS NULL")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_background_jobs_queue_due "
            "ON background_jobs(status, next_available_at, lease_expires_at)")
    _set_setting(conn, "schema.work_queue_contract_v1", "1")
    conn.commit()


def _migrate_task_list_indexes_v1(conn: sqlite3.Connection) -> None:
    """#449: cursor-paginated task list window indexes (idempotent).

    Additive only (no schema-version bump, ADR-0009); same-v5 restarts re-run
    the ``IF NOT EXISTS`` statements so a dropped index is restored. Covers
    the lobby's ``archived_at``/status/workspace filters plus the deterministic
    ``created_at DESC, id DESC`` cursor order.
    """
    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_tasks_list_created "
        "ON tasks(archived_at, created_at DESC, id DESC)",
        "CREATE INDEX IF NOT EXISTS idx_tasks_list_status "
        "ON tasks(archived_at, status, created_at DESC, id DESC)",
        "CREATE INDEX IF NOT EXISTS idx_tasks_list_workspace "
        "ON tasks(workspace_id, archived_at, created_at DESC, id DESC)",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass


def _migrate_retention_indexes_v1(conn: sqlite3.Connection) -> None:
    """#452: history retention cutoff / rollback lookup indexes (idempotent).

    Additive only (no schema-version bump, ADR-0009); same-version restarts
    re-run the ``IF NOT EXISTS`` statements so a manually dropped index is
    restored. Covers:

    - ``events(ts)`` and ``audit(created_at)`` retention cutoffs (including
      global rows where ``task_id IS NULL``);
    - ``audit(action, created_at)`` ADR-0020 consolidation decision lookups;
    - ``runs(status, ended_at)`` terminal-run checkpoint retention;
    - ``runs(status, started_at)`` status/start-time run list reads.
    """
    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts)",
        "CREATE INDEX IF NOT EXISTS idx_audit_created_at "
        "ON audit(created_at)",
        "CREATE INDEX IF NOT EXISTS idx_audit_action_created "
        "ON audit(action, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_runs_status_ended "
        "ON runs(status, ended_at)",
        "CREATE INDEX IF NOT EXISTS idx_runs_status_started "
        "ON runs(status, started_at)",
    ):
        conn.execute(stmt)


def _migrate_clarification_v1(conn: sqlite3.Connection) -> None:
    """v1.51 Cindy 规划前澄清：任务简报、澄清状态与版本历史（幂等）。

    只新增 tasks 字段与 task_brief_versions；不改 5 态任务状态机。
    存量任务默认 clarification_status='none'，澄清子系统对它们保持惰性。
    """
    for ddl in (
        "clarification_status TEXT NOT NULL DEFAULT 'none'",
        "intent_brief_json TEXT",
        "intent_brief_version INTEGER NOT NULL DEFAULT 0",
        "clarification_round INTEGER NOT NULL DEFAULT 0",
        "clarification_confirmed_at TEXT",
        "clarification_basis_hash TEXT",
    ):
        _add_column(conn, "tasks", ddl)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS task_brief_versions (
            id         TEXT PRIMARY KEY,
            task_id    TEXT NOT NULL,
            version    INTEGER NOT NULL,
            kind       TEXT NOT NULL,   -- draft | confirmed | human_edit | skipped
            brief_json TEXT NOT NULL,
            actor      TEXT NOT NULL,   -- cindy | human | system
            reason     TEXT,
            created_at TEXT NOT NULL,
            UNIQUE (task_id, version)
        )""")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_task_brief_versions_task "
        "ON task_brief_versions(task_id, version DESC)")
    conn.commit()


def _migrate_clarification_ledger_v1(conn: sqlite3.Connection) -> None:
    """澄清记录：轮次、问题与结构化回答（幂等建表，不升 SCHEMA_VERSION）。

    #348 建 rounds/questions；#349 追加 answers，引用 ``round_id`` /
    ``question_id``，不改前两张表。回答幂等键 ``(source_activity_id,
    answer_key)``：已关联题用 ``q:<question_id>``，无法关联的自由文本/未知题
    用 ``u:<n>``，重复投递不新增行。``unlinked=1`` 表示无法逐题归因。
    """
    conn.execute("""
        CREATE TABLE IF NOT EXISTS clarification_rounds (
            id                 TEXT PRIMARY KEY,
            task_id            TEXT NOT NULL,
            round_no           INTEGER NOT NULL,
            run_id             TEXT,
            source_activity_id INTEGER,
            format_valid       INTEGER NOT NULL DEFAULT 1,
            diagnostic         TEXT,
            created_at         TEXT NOT NULL,
            UNIQUE (task_id, round_no)
        )""")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_clarification_rounds_task_run "
        "ON clarification_rounds(task_id, run_id) WHERE run_id IS NOT NULL")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_clarification_rounds_source "
        "ON clarification_rounds(source_activity_id) "
        "WHERE source_activity_id IS NOT NULL")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_clarification_rounds_task "
        "ON clarification_rounds(task_id, round_no)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS clarification_questions (
            id           TEXT PRIMARY KEY,
            round_id     TEXT NOT NULL,
            task_id      TEXT NOT NULL,
            question_id  TEXT NOT NULL,
            ordinal      INTEGER NOT NULL,
            text         TEXT NOT NULL,
            dimension    TEXT,
            options_json TEXT NOT NULL DEFAULT '[]',
            recommended  TEXT,
            why          TEXT,
            created_at   TEXT NOT NULL,
            UNIQUE (round_id, question_id),
            UNIQUE (round_id, ordinal)
        )""")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_clarification_questions_task "
        "ON clarification_questions(task_id)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_clarification_questions_round "
        "ON clarification_questions(round_id, ordinal)")
    # #349 结构化回答：一行对应「一题的一次选择」或一条无法关联的自由文本。
    # ``answer_key`` 是消息内的幂等键（已关联 q:<id>，未关联 u:<ordinal>）。
    conn.execute("""
        CREATE TABLE IF NOT EXISTS clarification_answers (
            id                     TEXT PRIMARY KEY,
            task_id                TEXT NOT NULL,
            round_id               TEXT,
            question_id            TEXT,
            answer_key             TEXT NOT NULL,
            chosen_option          TEXT,
            free_text              TEXT,
            source_activity_id     INTEGER,
            accepted_recommendation INTEGER,
            unlinked               INTEGER NOT NULL DEFAULT 0,
            created_at             TEXT NOT NULL,
            UNIQUE (source_activity_id, answer_key)
        )""")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_clarification_answers_task "
        "ON clarification_answers(task_id, created_at)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_clarification_answers_round "
        "ON clarification_answers(round_id, question_id)")
    conn.commit()


def _migrate_clarification_brief_deltas_v1(conn: sqlite3.Connection) -> None:
    """简报字段变化（#350）：每次草稿保存的服务端字段级 diff。

    差异挂到当前澄清轮次（``round_id``）；没有当前轮次时保持未归属（NULL），
    不发明轮次。幂等键 ``(task_id, from_version, to_version, field)``：同一
    版本对重复写入不新增行。``change_type`` 取值 ``added`` / ``removed`` /
    ``changed``；值以 JSON 文本保存，列表前后值可还原。
    """
    conn.execute("""
        CREATE TABLE IF NOT EXISTS clarification_brief_deltas (
            id             TEXT PRIMARY KEY,
            task_id        TEXT NOT NULL,
            round_id       TEXT,
            from_version   INTEGER NOT NULL,
            to_version     INTEGER NOT NULL,
            field          TEXT NOT NULL,
            change_type    TEXT NOT NULL,
            old_value_json TEXT,
            new_value_json TEXT,
            created_at     TEXT NOT NULL,
            UNIQUE (task_id, from_version, to_version, field)
        )""")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_clarification_brief_deltas_task "
        "ON clarification_brief_deltas(task_id, to_version)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_clarification_brief_deltas_round "
        "ON clarification_brief_deltas(round_id)")
    conn.commit()


def _migrate_clarification_question_lifecycle_v1(conn: sqlite3.Connection) -> None:
    """#459: task-scoped question lifecycle records for BriefSession (additive).

    A Question record is the authoritative lifecycle state for a clarification
    question: status in ``blocking|open|accepted|resolved``, the human/cindy
    decision actor and timestamp, and the brief field it was folded into.
    Legacy ``brief.open_questions`` strings are materialized into these rows by
    the read adapter; the ledger tables remain the append-only history. Does
    not bump SCHEMA_VERSION (v1.8x additive migration convention).
    """
    if _setting(conn, "schema.clarification_question_lifecycle_v1"):
        return
    conn.execute("""
        CREATE TABLE IF NOT EXISTS clarification_question_records (
            id               TEXT NOT NULL,
            task_id          TEXT NOT NULL,
            source           TEXT NOT NULL,   -- legacy | ledger | command
            source_key       TEXT NOT NULL,   -- idempotent materialization key
            question_id      TEXT,
            round_id         TEXT,
            ordinal          INTEGER NOT NULL DEFAULT 0,
            text             TEXT NOT NULL,
            raw_text         TEXT,
            dimension        TEXT,
            options_json     TEXT NOT NULL DEFAULT '[]',
            recommend        TEXT,
            why              TEXT,
            status           TEXT NOT NULL,   -- blocking|open|accepted|resolved
            blocking         INTEGER NOT NULL DEFAULT 0,
            proposed_by      TEXT NOT NULL DEFAULT 'cindy',
            decided_by       TEXT,
            decided_at       TEXT,
            folded_into_json TEXT,
            created_at       TEXT NOT NULL,
            updated_at       TEXT NOT NULL,
            PRIMARY KEY (task_id, id),
            UNIQUE (task_id, source_key)
        )""")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_clarification_question_records_task "
        "ON clarification_question_records(task_id, created_at, ordinal)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_clarification_question_records_status "
        "ON clarification_question_records(task_id, status)")
    _set_setting(conn, "schema.clarification_question_lifecycle_v1", "1")
    conn.commit()


def _migrate_clarification_question_lifecycle_v2(conn: sqlite3.Connection) -> None:
    """#461: structured question metadata on ledger rows + resolution evidence.

    ``clarification_questions.blocking`` records the structured blocking flag
    (NULL only on historical rows); ``clarification_question_records.evidence_json``
    keeps the human answer/edit evidence used to resolve a question so the
    confirmed snapshot stays auditable. Additive; SCHEMA_VERSION unchanged.
    """
    # Column adds are cheap/idempotent; always run so a table recreated by the
    # base ledger migration keeps its schema even when the marker already exists.
    _add_column(conn, "clarification_questions", "blocking INTEGER")
    _add_column(
        conn, "clarification_question_records",
        "evidence_json TEXT NOT NULL DEFAULT '[]'")
    if not _setting(conn, "schema.clarification_question_lifecycle_v2"):
        _set_setting(conn, "schema.clarification_question_lifecycle_v2", "1")
    conn.commit()


def _migrate_clarification_scope_ack_v1(conn: sqlite3.Connection) -> None:
    """#351 确认前假设/风险范围影响勾选：记录是谁、何时接受（幂等）。

    DEPRECATED (v1.86.0): the scope-ack checkbox was removed; the assumption/
    risk changes are now highlighted in the brief itself and the answers live
    in the clarification ledger. The two columns are created only so existing
    databases keep the same physical schema; no business code reads or writes
    them. Do not add new readers.
    """
    for ddl in (
        "clarification_scope_ack_at TEXT",
        "clarification_scope_ack_by TEXT",
    ):
        _add_column(conn, "tasks", ddl)
    conn.commit()


def _migrate_sandbox_v160(conn: sqlite3.Connection) -> None:
    """v1.60 执行沙箱 M0：实例表与 run/角色槽实例引用（幂等）。

    M0 只记录进程生命周期；策略/能力/作业表在后续迁移追加。实例表缺失时
    sandbox service 会静默跳过记录，不阻断角色执行。
    """
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sandbox_instances (
            id               TEXT PRIMARY KEY,
            scope_kind       TEXT NOT NULL,   -- role_session|one_shot|mcp_probe|poc_job
            scope_id         TEXT NOT NULL,
            role_slug        TEXT,
            backend          TEXT NOT NULL,
            tier             TEXT NOT NULL DEFAULT 'standard',
            profile          TEXT NOT NULL DEFAULT 'standard',
            capabilities_json TEXT NOT NULL DEFAULT '{}',
            status           TEXT NOT NULL DEFAULT 'starting',
            native_handle    TEXT,
            pid              INTEGER,
            root_dir         TEXT,
            generation       INTEGER NOT NULL DEFAULT 1,
            exit_reason      TEXT,
            peak_json        TEXT NOT NULL DEFAULT '{}',
            created_at       TEXT NOT NULL,
            updated_at       TEXT NOT NULL,
            ended_at         TEXT
        )""")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_sandbox_instances_scope "
        "ON sandbox_instances(scope_kind, scope_id, created_at)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_sandbox_instances_status "
        "ON sandbox_instances(status, updated_at)")
    _add_column(conn, "sandbox_instances", "rss_limit_mib INTEGER")
    _add_column(conn, "sandbox_instances", "pids_limit INTEGER")
    _add_column(conn, "sandbox_instances", "disk_limit_mib INTEGER")
    _add_column(conn, "sandbox_instances", "workspace_path TEXT")
    _add_column(conn, "runs", "sandbox_instance_id TEXT")
    _add_column(conn, "role_sessions", "sandbox_instance_id TEXT")
    _add_column(conn, "role_task_sessions", "sandbox_instance_id TEXT")
    _add_column(conn, "tasks", "sandbox_json TEXT NOT NULL DEFAULT '{}'")
    conn.commit()


def _migrate_sandbox_jobs_v160(conn: sqlite3.Connection) -> None:
    """v1.60 严格档作业表（M2）：job / phase / artifact。幂等。"""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sandbox_jobs (
            id                 TEXT PRIMARY KEY,
            kind               TEXT NOT NULL DEFAULT 'poc',
            task_id            TEXT,
            finding_id         TEXT,
            role_slug          TEXT,
            created_by         TEXT NOT NULL,
            created_by_type    TEXT NOT NULL DEFAULT 'human',
            tier               TEXT NOT NULL DEFAULT 'strict',
            profile            TEXT NOT NULL DEFAULT 'safe',
            spec_json          TEXT NOT NULL,
            spec_hash          TEXT NOT NULL,
            status             TEXT NOT NULL DEFAULT 'queued',
            approval_status    TEXT NOT NULL DEFAULT 'not_required',
            approved_by        TEXT,
            approved_at        TEXT,
            approval_note      TEXT,
            backend            TEXT,
            sandbox_instance_id TEXT,
            native_job_id      TEXT,
            timeout_seconds    INTEGER,
            started_at         TEXT,
            finished_at        TEXT,
            exit_code          INTEGER,
            signal             TEXT,
            failure_reason     TEXT,
            evidence_json      TEXT,
            log_dir            TEXT,
            artifact_dir       TEXT,
            created_at         TEXT NOT NULL,
            updated_at         TEXT NOT NULL
        )""")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_sandbox_jobs_task "
        "ON sandbox_jobs(task_id, created_at DESC)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_sandbox_jobs_finding "
        "ON sandbox_jobs(finding_id, created_at DESC)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_sandbox_jobs_status "
        "ON sandbox_jobs(status, created_at)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sandbox_job_phases (
            job_id       TEXT NOT NULL,
            seq          INTEGER NOT NULL,
            phase        TEXT NOT NULL,
            name         TEXT NOT NULL,
            cmd          TEXT NOT NULL,
            status       TEXT NOT NULL,
            exit_code    INTEGER,
            signal       TEXT,
            timed_out    INTEGER NOT NULL DEFAULT 0,
            duration_ms  INTEGER,
            stdout_path  TEXT,
            stderr_path  TEXT,
            started_at   TEXT,
            finished_at  TEXT,
            PRIMARY KEY (job_id, seq)
        )""")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sandbox_job_artifacts (
            job_id     TEXT NOT NULL,
            rel_path   TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            sha256     TEXT NOT NULL,
            removed_at TEXT,
            created_at TEXT NOT NULL,
            PRIMARY KEY (job_id, rel_path)
        )""")
    conn.commit()


def _migrate_slice_spec_v1(conn: sqlite3.Connection) -> None:
    """v1.62：scope 步骤持久化结构化切片 spec。幂等。"""
    if _setting(conn, "schema.slice_spec_v1"):
        return
    try:
        conn.execute("ALTER TABLE workflow_steps ADD COLUMN slice_spec_json TEXT")
    except sqlite3.OperationalError:
        pass
    _set_setting(conn, "schema.slice_spec_v1", "1")
    conn.commit()


def _migrate_slice_lock_v1(conn: sqlite3.Connection) -> None:
    """v1.62：scope 步骤持久化锁定集合（路径/配置/签名/测试数基线）。幂等。"""
    if _setting(conn, "schema.slice_lock_v1"):
        return
    try:
        conn.execute("ALTER TABLE workflow_steps ADD COLUMN slice_lock_json TEXT")
    except sqlite3.OperationalError:
        pass
    _set_setting(conn, "schema.slice_lock_v1", "1")
    conn.commit()


def _migrate_slice_replan_v1(conn: sqlite3.Connection) -> None:
    """v1.62 #10：scope 步骤持久化 replan 次数与审计（原因/新旧 spec 哈希）。幂等。"""
    if _setting(conn, "schema.slice_replan_v1"):
        return
    try:
        conn.execute(
            "ALTER TABLE workflow_steps ADD COLUMN slice_replan_json TEXT")
    except sqlite3.OperationalError:
        pass
    _set_setting(conn, "schema.slice_replan_v1", "1")
    conn.commit()


def _migrate_decision_verdicts_v1(conn: sqlite3.Connection) -> None:
    """v1.62：decisions 持久化 decide 的逐项 verdict 与证据引用。幂等。"""
    if _setting(conn, "schema.decision_verdicts_v1"):
        return
    try:
        conn.execute(
            "ALTER TABLE decisions ADD COLUMN verdicts_json TEXT NOT NULL DEFAULT '[]'")
    except sqlite3.OperationalError:
        pass
    _set_setting(conn, "schema.decision_verdicts_v1", "1")
    conn.commit()


def _migrate_stage_slot_v1(conn: sqlite3.Connection) -> None:
    """v1.62：存量 decide==verify 模板的 stage 上下文槽。幂等。

    stage 随步骤与 run 持久化，按 (role, task, slice, stage) 隔离会话槽；
    上下文隔离不等于模型错误隔离。
    """
    if _setting(conn, "schema.stage_slot_v1"):
        return
    _add_column(conn, "workflow_steps", "stage TEXT")
    _add_column(conn, "runs", "stage TEXT")
    # 已展开的存量 workflow：loop 中 decide 与验证角色相同时，把尚未执行的
    # decide 步骤补标 stage，升级后不再复用验证会话自判。只影响 decide 步骤。
    try:
        rows = conn.execute("SELECT id, definition_json FROM workflows").fetchall()
    except sqlite3.OperationalError:
        rows = []
    for row in rows:
        try:
            definition = json.loads(row["definition_json"] or "{}")
        except (TypeError, ValueError):
            continue
        loop = definition.get("loop") if isinstance(definition, dict) else None
        if not isinstance(loop, dict):
            continue

        def _phase_role(phase: str) -> str:
            spec = loop.get(phase)
            return str(spec.get("role") or "").strip() if isinstance(spec, dict) else ""

        decide = _phase_role("decide")
        verify = _phase_role("verify")
        verify2 = _phase_role("verify2") or verify
        if decide and decide in {verify, verify2}:
            conn.execute(
                "UPDATE workflow_steps SET stage='decide' WHERE workflow_id=? "
                "AND kind='decision' AND step_id LIKE '%.decide' "
                "AND COALESCE(stage,'')=''", (row["id"],))
    _set_setting(conn, "schema.stage_slot_v1", "1")
    conn.commit()


def _migrate_slice_cycle_v1(conn: sqlite3.Connection) -> None:
    """v1.62：slice/cycle 读模型列与旧数据回填。幂等。

    领域模型：``workflow_steps`` 的每一行是一个 slice；同一 ``slice_key`` 的行
    组成一个 cycle。``cycle_key`` 是显式列，``slice_key`` 保留兼容；无 slice_key
    的平铺步骤自成一个 cycle（cycle_key=step_id）。
    """
    for ddl in (
        "cycle_key TEXT",
        "slice_kind TEXT NOT NULL DEFAULT 'plain'",
        "body_step_id TEXT",
        "parent_slice_id TEXT",
        "loop_id TEXT",
        "loop_header_id TEXT",
        "slice_index INTEGER",
        # T15：loop body 行保存所属 cycle 规格（迭代准则 + 阶段 + 阻塞）。
        # 幂等加列，不升全局 SCHEMA_VERSION，回滚旧版本时列可忽略。
        "cycle_spec_json TEXT",
    ):
        _add_column(conn, "workflow_steps", ddl)
    # 旧行回填。只用 NULL/空值条件，重复执行不覆盖已写入的新模型数据。
    conn.execute(
        "UPDATE workflow_steps SET cycle_key = "
        "COALESCE(NULLIF(slice_key,''), step_id) "
        "WHERE cycle_key IS NULL OR cycle_key=''")
    conn.execute(
        "UPDATE workflow_steps SET body_step_id = step_id "
        "WHERE body_step_id IS NULL OR body_step_id=''")
    conn.execute(
        "UPDATE workflow_steps SET slice_kind = 'plain' "
        "WHERE slice_kind IS NULL OR slice_kind=''")
    # slice_index 按 (workflow, cycle) 内的行序（rowid）回填。
    conn.execute(
        "UPDATE workflow_steps SET slice_index = ("
        " SELECT COUNT(*) FROM workflow_steps w2"
        " WHERE w2.workflow_id = workflow_steps.workflow_id"
        "   AND w2.cycle_key = workflow_steps.cycle_key"
        "   AND w2.rowid < workflow_steps.rowid) "
        "WHERE slice_index IS NULL")
    conn.commit()


def _migrate_role_slice_context_v1(conn: sqlite3.Connection) -> None:
    """Per-slice 上下文（issue #24）：角色上下文槽增加 slice/cycle 查询列。

    ``role_task_sessions.task_key`` 仍是唯一槽 key（opaque）。新代码把 key 的
    slice 段写成 ``workflow_steps.step_id``（per-slice），并显式记录 ``slice_id``
    与 ``cycle_key``。旧行的 slice 段语义是 cycle，因此回填 ``cycle_key=slice_key``；
    ``slice_id`` 留空表示 legacy（旧 per-cycle 上下文不破坏性迁移）。
    """
    if _setting(conn, "schema.role_slice_context_v1"):
        return
    for spec in (
        "slice_id TEXT",     # workflow_steps.step_id；NULL = 旧 per-cycle 槽
        "cycle_key TEXT",    # 所属 cycle（旧 per-cycle 槽回填为 key 的 slice 段）
        "loop_id TEXT",      # 所属 loop（后续 ticket 填充）
    ):
        _add_column(conn, "role_task_sessions", spec)
    conn.execute(
        "UPDATE role_task_sessions SET cycle_key = slice_key "
        "WHERE cycle_key IS NULL AND slice_key IS NOT NULL")
    _set_setting(conn, "schema.role_slice_context_v1", "1")
    conn.commit()


def _migrate_slice_cycle_v2(conn: sqlite3.Connection) -> None:
    """v1.67 expand：补 cycle_key 兼容列、回填旧行、加读取回退索引。幂等。"""
    for table, source in _SLICE_CYCLE_COMPAT_TABLES:
        _add_column(conn, table, f"{_cycle_column(source)} TEXT")
    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_runs_task_role_cycle_status "
        "ON runs(task_id, role_slug, cycle_key, status)",
        "CREATE INDEX IF NOT EXISTS idx_notes_task_cycle "
        "ON notes(role_slug, task_id, cycle_key)",
        "CREATE INDEX IF NOT EXISTS idx_role_inbox_cursors_cycle "
        "ON role_inbox_cursors(role_slug, task_id, cycle_key)",
        "CREATE INDEX IF NOT EXISTS idx_tasks_source_cycle "
        "ON tasks(source_task_id, source_cycle_key)",
        "CREATE INDEX IF NOT EXISTS idx_task_dispatches_source_cycle "
        "ON task_dispatches(source_task_id, source_cycle_key)",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass
    backfill_slice_cycle_keys(conn)


def _migrate_check_ledger_v1(conn: sqlite3.Connection) -> None:
    """v1.62：引擎检查运行与 decide verdict 的结构化台账（append-only）。幂等。"""
    if _setting(conn, "schema.check_ledger_v1"):
        return
    conn.execute("""
        CREATE TABLE IF NOT EXISTS check_ledger (
            id                   INTEGER PRIMARY KEY AUTOINCREMENT,
            record_type          TEXT NOT NULL,          -- run | verdict | audit
            task_id              TEXT,
            workflow_id          TEXT,
            execution_no         INTEGER,
            slice_key            TEXT,
            step_id              TEXT,
            scope_step_id        TEXT,
            check_id             TEXT,
            kind                 TEXT,
            source               TEXT,                   -- red|green|counterfactual|standalone|engine|manual
            command              TEXT,
            exit_code            INTEGER,
            signal               TEXT,
            timed_out            INTEGER NOT NULL DEFAULT 0,
            red_exit_code        INTEGER,
            collected_count      INTEGER,
            collected_baseline   INTEGER,
            junit_summary_json   TEXT NOT NULL DEFAULT '{}',
            failure_types_json   TEXT NOT NULL DEFAULT '[]',
            classification       TEXT,                   -- passed|valid_red|trivial_red|harness_error
            cause                TEXT,
            env_hash             TEXT,
            dependency_digest    TEXT,
            run_id               TEXT,
            verdict_status       TEXT,                   -- met|unmet|n.a.|unknown
            evidence_refs_json   TEXT NOT NULL DEFAULT '[]',
            decision_id          TEXT,
            detail_json          TEXT NOT NULL DEFAULT '{}',
            created_at           TEXT NOT NULL
        )""")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_check_ledger_workflow "
        "ON check_ledger(workflow_id, record_type, id)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_check_ledger_task "
        "ON check_ledger(task_id, created_at)")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_check_ledger_run "
        "ON check_ledger(run_id) WHERE record_type='run'")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_check_ledger_verdict "
        "ON check_ledger(decision_id, check_id) WHERE record_type='verdict'")
    _set_setting(conn, "schema.check_ledger_v1", "1")
    conn.commit()


def _migrate_runtime_canary_v162(conn: sqlite3.Connection) -> None:
    """v1.62.2 运行时环境金丝雀与 suspend 分类（幂等）。

    - runtime_canaries：按 (runtime, cli_version, policy_digest, os, sandbox_backend)
      缓存金丝雀结果；任一键变化得到新行，同键覆盖为最新结果。
    - runs.failure_message：失败原因（例如 runtime_env_error 的 EPERM 现场），
      供运行/任务卡直接展示，不再只给一个分类枚举。
    - runs.suspend_kind：区分 waiting_human（不走自动恢复）与 environment/system_restart
      （修复后可恢复）。
    """
    _add_column(conn, "runs", "failure_message TEXT")
    _add_column(conn, "runs", "suspend_kind TEXT")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS runtime_canaries (
            id               TEXT PRIMARY KEY,
            runtime_id       TEXT NOT NULL,
            cli_version      TEXT NOT NULL,
            policy_digest    TEXT NOT NULL,
            os               TEXT NOT NULL,
            sandbox_backend  TEXT NOT NULL,
            ok               INTEGER NOT NULL,
            skipped          INTEGER NOT NULL DEFAULT 0,
            detail           TEXT,
            output_tail      TEXT,
            duration_ms      INTEGER,
            checked_at       TEXT NOT NULL,
            UNIQUE (runtime_id, cli_version, policy_digest, os, sandbox_backend)
        )""")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_runtime_canaries_runtime "
        "ON runtime_canaries(runtime_id, checked_at DESC)")
    _set_setting(conn, "schema.runtime_canary_v162", "1")
    conn.commit()


def _migrate_runtime_canary_v170(conn: sqlite3.Connection) -> None:
    """#134 P0-7 / #144：金丝雀缓存键加入运行时环境契约版本。

    升级后恢复的 run 复用停机前冻结的 ``sandbox_policy``（policy_digest 是升级前
    计算的值），若缓存只按 digest 匹配就会沿用旧证据。这里给缓存行加
    ``env_contract`` 标记：读取时按运行时代码**当前**版本匹配，旧行（空串/旧版本）
    不命中，下一次检查覆盖为新版本结果。幂等加列，不升全局 SCHEMA_VERSION。
    """
    _add_column(conn, "runtime_canaries",
                "env_contract TEXT NOT NULL DEFAULT ''")
    _set_setting(conn, "schema.runtime_canary_v170", "1")
    conn.commit()


def _migrate_deliverable_contract_v1(conn: sqlite3.Connection) -> None:
    """交付件契约：步骤声明 deliverables + 语义类别快照。幂等、只增列。"""
    if _setting(conn, "schema.deliverable_contract_v1"):
        return
    _add_column(conn, "workflow_steps",
                "deliverables_json TEXT NOT NULL DEFAULT '[]'")
    _add_column(conn, "task_deliverables", "deliverable_category TEXT")
    _set_setting(conn, "schema.deliverable_contract_v1", "1")
    conn.commit()


def _migrate_artifact_gate_v1(conn: sqlite3.Connection) -> None:
    """#33 设计步骤产物门禁：共享分支 canonical + 文件指纹。幂等、只增列。

    - workflow_steps.artifact_json：步骤声明的 artifact spec。
    - workflow_steps.artifact_verify_json：最近一次共享分支校验结果。
    - gate_packets.artifact_json：评审包冻结的 spec + 校验快照。
    """
    _add_column(conn, "workflow_steps",
                "artifact_json TEXT NOT NULL DEFAULT '{}'")
    _add_column(conn, "workflow_steps",
                "artifact_verify_json TEXT NOT NULL DEFAULT '{}'")
    _add_column(conn, "gate_packets",
                "artifact_json TEXT NOT NULL DEFAULT '{}'")
    _set_setting(conn, "schema.artifact_gate_v1", "1")
    conn.commit()


def _migrate_manifest_overrun_v1(conn: sqlite3.Connection) -> None:
    """#155 / v1.70 P1-3：上下文包 manifest 记录超出预算的字符数。

    预算从“只约束知识+时间线”改为覆盖整包（stage/protocol/brief/roster/
    contract），超出的部分写入 ``overrun_chars`` 供调优观测。旧库补列即可。
    该列纳入 v1.70 的 SCHEMA_VERSION=2 升级步骤（``_migrate_schema_v170``），
    因此 v1.68.6 库升级前会先自动备份。
    """
    if _setting(conn, "schema.manifest_overrun_v1"):
        return
    try:
        conn.execute(
            "ALTER TABLE context_manifests "
            "ADD COLUMN overrun_chars INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    _set_setting(conn, "schema.manifest_overrun_v1", "1")
    conn.commit()


def _migrate_query_indexes_v1(conn: sqlite3.Connection) -> None:
    """#150 / v1.70 P1-1：高频扫描热路径索引（幂等、只增索引）。

    - activities(run_id, created_at)：scheduler tick 每轮按 run 取最新活动
      （``MAX(created_at)`` 相关子查询），此前只有 task_id 索引 → 全表扫。
    - audit(task_id, id)：任务时间线按 task 读取，此前无任何索引 → 全表扫。
    - token_usage(recorded_at)：治理/预算按时间窗口聚合，此前无索引 → 全表扫。

    ``IF NOT EXISTS`` 保证重复启动与旧库升级都安全（与
    ``_migrate_lobby_indexes_v1`` 同模式）。v1.70 把这批增量与 SCHEMA_VERSION=2
    绑定（见 ``_migrate_schema_v170``），以便升级前自动备份；函数本身仍幂等，
    同版本重启时也会补回被删掉的索引。
    """
    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_activities_run_created "
        "ON activities(run_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_audit_task_id "
        "ON audit(task_id, id)",
        "CREATE INDEX IF NOT EXISTS idx_token_usage_recorded_at "
        "ON token_usage(recorded_at)",
    ):
        conn.execute(stmt)


def _migrate_schema_v170(conn: sqlite3.Connection) -> None:
    """v1.70 aggregate schema step (SCHEMA_VERSION 1 -> 2).

    v1.70's only schema changes are additive (three hot-path indexes and
    ``context_manifests.overrun_chars``). They used to run against an unchanged
    ``schema.version=1``, so ``db.connect`` never treated an upgrade as pending
    and never backed up first. This step is called from ``init_schema`` and is
    deliberately **not** short-circuited by its own marker: the underlying
    migrations are idempotent, and a same-version restart must still recreate a
    manually dropped index. The marker is bookkeeping only.
    """
    _migrate_query_indexes_v1(conn)
    _migrate_manifest_overrun_v1(conn)
    _set_setting(conn, "schema.v170", "1")
    conn.commit()


def _migrate_schema_v171(conn: sqlite3.Connection) -> None:
    """v1.71 aggregate schema step (SCHEMA_VERSION 2 -> 3, #179).

    Completes the expand half of the ``slice_key`` -> ``cycle_key`` contract by
    backfilling every legacy compat table. The older ``slice_key`` columns stay
    in place and readable for the v1.7x compatibility window (removed in the 1.8x
    data-model cut); application read/write paths are unchanged by this ticket.

    Called from ``init_schema`` and deliberately **not** short-circuited by its
    own marker, mirroring the v1.70 step: the backfill only fills empty values,
    so re-running it updates 0 rows, while a restart can repair rows that lost
    their ``cycle_key``. The marker is bookkeeping only.
    """
    _migrate_slice_cycle_v2(conn)
    backfill_slice_cycle_keys(conn)
    _set_setting(conn, "schema.v171", "1")
    conn.commit()


def _migrate_schema_v172(conn: sqlite3.Connection) -> None:
    """v1.72 aggregate schema step (SCHEMA_VERSION 3 -> 4).

    v1.72 adds ``task_deliverables.finding_id`` plus its lookup index so an
    explicit deliverable can be shown under a single finding. Called from
    ``init_schema`` and deliberately **not** short-circuited by its own marker,
    mirroring the v1.70/v1.71 steps: the underlying migration is idempotent, so
    a same-version restart can recreate a manually dropped index. The marker is
    bookkeeping only.
    """
    _migrate_task_deliverables_v2(conn)
    _set_setting(conn, "schema.v172", "1")
    conn.commit()


def _migrate_workflow_failure_note_v1(conn: sqlite3.Connection) -> None:
    """#368: add ``workflow_steps.failure_note`` for technical-failure retries.

    Additive only: legacy rows keep NULL. The note is written by ``fail_step``
    when a technical failure clears the Slice session, rendered once into the
    retry Run's cold CIC by ``step_prompt``, then consumed. Does not bump
    ``SCHEMA_VERSION`` and does not edit the base DDL.
    """
    if _setting(conn, "schema.workflow_failure_note_v1"):
        return
    _add_column(conn, "workflow_steps", "failure_note TEXT")
    _set_setting(conn, "schema.workflow_failure_note_v1", "1")
    conn.commit()


def _migrate_brief_pin_v1(conn: sqlite3.Connection) -> None:
    """v1.81 #282: nullable ``runs.brief_version`` for planner provenance/expiry.

    Additive only: legacy runs keep NULL and retain today's live brief read.
    Does not bump SCHEMA_VERSION, does not edit the base DDL, and adds no
    foreign key -- the value is a plain version scalar compared with
    ``tasks.intent_brief_version`` at wake/recovery time.
    """
    if _setting(conn, "schema.brief_pin_v1"):
        return
    _add_column(conn, "runs", "brief_version INTEGER")
    _set_setting(conn, "schema.brief_pin_v1", "1")
    conn.commit()


def _migrate_draft_brief_version_v1(conn: sqlite3.Connection) -> None:
    """v1.81 #281: nullable ``board_drafts.brief_version`` for approval compare.

    The server stamps the task's current confirmed brief version when creating
    a workflow/workflow_revision draft and compares it at approval. Additive
    only: legacy drafts and templates keep NULL and retain today's behaviour.
    Does not bump SCHEMA_VERSION, does not edit the base DDL, and adds no
    foreign key -- the value is a plain version scalar compared with
    ``tasks.intent_brief_version``.
    """
    if _setting(conn, "schema.draft_brief_version_v1"):
        return
    _add_column(conn, "board_drafts", "brief_version INTEGER")
    _set_setting(conn, "schema.draft_brief_version_v1", "1")
    conn.commit()


def _migrate_inbox_cursor_cycle_v1(conn: sqlite3.Connection) -> None:
    """v1.71 contract: inbox cursor identity moves from ``slice_key`` to ``cycle_key``.

    ``role_inbox_cursors`` used ``(role, task, slice_key)`` as its primary key.
    Once application writes stop populating the legacy alias (#180), keeping that
    key would collapse every cycle cursor of a task into one row and cross-advance
    A/B cursors. Rebuild the table with ``cycle_key`` as the identity; the legacy
    ``slice_key`` column stays readable for the v1.7x compatibility window
    (removed in the 1.8x data-model cut). Idempotent: returns once the new
    primary key is present.
    """
    pk_cols = [row[1] for row in conn.execute("PRAGMA table_info(role_inbox_cursors)")
               if row[5]]
    if pk_cols == ["role_slug", "task_id", "cycle_key"]:
        return
    conn.execute("ALTER TABLE role_inbox_cursors RENAME TO role_inbox_cursors_v170")
    conn.execute(
        "CREATE TABLE role_inbox_cursors ("
        " role_slug TEXT NOT NULL, task_id TEXT NOT NULL,"
        " slice_key TEXT,"
        " cycle_key TEXT NOT NULL DEFAULT '',"
        " last_activity_id INTEGER NOT NULL DEFAULT 0,"
        " updated_at TEXT NOT NULL,"
        " PRIMARY KEY (role_slug, task_id, cycle_key))")
    conn.execute(
        "INSERT INTO role_inbox_cursors "
        "(role_slug, task_id, slice_key, cycle_key, last_activity_id, updated_at) "
        "SELECT role_slug, task_id, slice_key,"
        " COALESCE(NULLIF(cycle_key,''), slice_key, ''),"
        " last_activity_id, updated_at FROM role_inbox_cursors_v170")
    conn.execute("DROP TABLE role_inbox_cursors_v170")
    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_role_inbox_cursors_task "
        "ON role_inbox_cursors(role_slug, task_id)",
        "CREATE INDEX IF NOT EXISTS idx_role_inbox_cursors_cycle "
        "ON role_inbox_cursors(role_slug, task_id, cycle_key)",
    ):
        conn.execute(stmt)
    conn.commit()


def _migrate_lesson_consolidation_v1(conn: sqlite3.Connection) -> None:
    """#324 (L5): additive ``lessons.consolidation_state`` marker.

    A ``needs_review`` submission stays pending + active so it is preserved and
    still resolvable, but it must not also produce the generic swept ``lesson``
    approval card. The durable marker lets ``_derive_lessons`` exclude exactly
    those rows. Additive and idempotent; ``SCHEMA_VERSION`` stays 5.
    """
    if _setting(conn, "schema.lesson_consolidation_v1"):
        return
    _add_column(conn, "lessons", "consolidation_state TEXT")
    _set_setting(conn, "schema.lesson_consolidation_v1", "1")
    conn.commit()


def _migrate_lesson_identity_v1(conn: sqlite3.Connection) -> None:
    """#321 (L1): add ``lessons.fingerprint`` / ``dedup_key`` + partial unique index.

    Additive and idempotent; ``SCHEMA_VERSION`` deliberately stays 5. Historical
    rows get a fingerprint backfill so consolidation can compare them, but their
    ``dedup_key`` is left NULL: a partial unique index never treats NULL as a
    conflict, so pre-existing duplicates cannot fail the upgrade. The report is
    logged and recorded under ``schema.lesson_identity_v1.backfill``.
    """
    if _setting(conn, "schema.lesson_identity_v1"):
        return
    _add_column(conn, "lessons", "fingerprint TEXT")
    _add_column(conn, "lessons", "dedup_key TEXT")

    computed = 0
    malformed_fields = 0
    rows = conn.execute(
        "SELECT id, content, fields_json FROM lessons WHERE fingerprint IS NULL"
    ).fetchall()
    for row in rows:
        try:
            fields = json.loads(row["fields_json"] or "{}")
        except (TypeError, ValueError):
            fields = {}
            malformed_fields += 1
        fp = lesson_identity.fingerprint(row["content"], fields)
        conn.execute(
            "UPDATE lessons SET fingerprint=? WHERE id=?", (fp, row["id"]))
        computed += 1

    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_lessons_repo_dedup_key "
        "ON lessons(repo, dedup_key) WHERE dedup_key IS NOT NULL")
    _set_setting(conn, "schema.lesson_identity_v1.backfill", str(computed))
    logger.info(
        "lesson identity backfill: %d fingerprint(s) computed, %d malformed "
        "fields_json; legacy dedup_key left NULL", computed, malformed_fields)
    _set_setting(conn, "schema.lesson_identity_v1", "1")
    conn.commit()


def _migrate_lesson_tokens_v1(conn: sqlite3.Connection) -> None:
    """Build the sparse lesson candidate token index (v1.84.1).

    Additive and idempotent; ``SCHEMA_VERSION`` stays 5. Every lesson is
    tokenized (including archived/superseded rows, so a restore keeps its
    index), and the ``(repo, fingerprint)`` lookup backs exact duplicate
    detection without promoting legacy NULL ``dedup_key`` values.
    """
    if _setting(conn, "schema.lesson_tokens_v1"):
        return
    conn.execute(
        "CREATE TABLE IF NOT EXISTS lesson_tokens ("
        "lesson_id TEXT NOT NULL, token TEXT NOT NULL, "
        "PRIMARY KEY (lesson_id, token), "
        "FOREIGN KEY (lesson_id) REFERENCES lessons(id) ON DELETE CASCADE)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_lesson_tokens_token "
        "ON lesson_tokens(token)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_lessons_repo_fingerprint "
        "ON lessons(repo, fingerprint)")
    conn.execute("DELETE FROM lesson_tokens")
    rows = conn.execute(
        "SELECT id, title, tldr, content, fields_json, tags_json FROM lessons"
    ).fetchall()
    for row in rows:
        try:
            fields = json.loads(row["fields_json"] or "{}")
        except (TypeError, ValueError):
            fields = {}
        try:
            tags = json.loads(row["tags_json"] or "[]")
        except (TypeError, ValueError):
            tags = []
        if not isinstance(tags, list):
            tags = []
        lesson = {
            "title": row["title"] or "",
            "tldr": row["tldr"] or "",
            "content": row["content"] or "",
            "fields": lesson_identity.canonical_fields(fields),
            "tags": tags,
        }
        tokens = sorted(lesson_identity.lesson_token_set(lesson))
        if tokens:
            conn.executemany(
                "INSERT OR IGNORE INTO lesson_tokens (lesson_id, token) "
                "VALUES (?,?)",
                [(row["id"], token) for token in tokens])
    logger.info("lesson token index: %d lesson(s) tokenized", len(rows))
    _set_setting(conn, "schema.lesson_tokens_v1", "1")
    conn.commit()


def _migrate_lesson_consolidation_shadow_v1(conn: sqlite3.Connection) -> None:
    """#451: compact shadow-decision fingerprint state for pool dedupe.

    Additive and idempotent; ``SCHEMA_VERSION`` stays 5. One row per lesson
    stores the last shadow decision fingerprint so repeated hourly passes skip
    unchanged audits/events. This is not an audit table: the append-only
    ``audit``/``events`` ledger stays authoritative (ADR-0020).
    """
    if _setting(conn, "schema.lesson_consolidation_shadow_v1"):
        return
    conn.execute(
        "CREATE TABLE IF NOT EXISTS lesson_consolidation_shadow ("
        "lesson_id TEXT PRIMARY KEY, "
        "fingerprint TEXT NOT NULL, "
        "updated_at TEXT NOT NULL)")
    _set_setting(conn, "schema.lesson_consolidation_shadow_v1", "1")
    conn.commit()


def _migrate_request_trace_v1(conn: sqlite3.Connection) -> None:
    """#491: additive ``request_id`` trace columns for API -> scheduler -> Run.

    Additive and idempotent; ``SCHEMA_VERSION`` stays 5. Legacy rows keep
    NULL. The id is a bounded opaque correlation token, never a security
    credential.
    """
    if _setting(conn, "schema.request_trace_v1"):
        return
    _add_column(conn, "runs", "request_id TEXT")
    _add_column(conn, "workflows", "request_id TEXT")
    _add_column(conn, "wake_requests", "request_id TEXT")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_runs_request_id "
        "ON runs(request_id) WHERE request_id IS NOT NULL")
    _set_setting(conn, "schema.request_trace_v1", "1")
    conn.commit()
