"""S2 (#313): ``human_todos.source`` column, validation and inbox fallback.

The source catalogue makes the source a first-class attribute of a HumanTodo.
These tests pin the public seams: the additive migration, ``upsert(source=)``
validation, the read models and the inbox adapter's legacy fallback.
"""
from __future__ import annotations

import json
import sqlite3

import pytest

from anvil.db import connect
from anvil.db import schema as db_schema
from anvil.services import human_todo_sources as sources
from anvil.services import human_todos as ht
from anvil.services import inbox


# The pre-S2 table exactly as shipped by S1; rows in such a database must be
# backfilled in place without an offline conversion.
_LEGACY_HUMAN_TODOS = """
CREATE TABLE human_todos (
    id                TEXT PRIMARY KEY,
    object_type       TEXT NOT NULL,
    object_id         TEXT NOT NULL,
    action            TEXT NOT NULL,
    kind              TEXT NOT NULL,
    state             TEXT NOT NULL DEFAULT 'open',
    blocking          INTEGER NOT NULL DEFAULT 1,
    title             TEXT NOT NULL DEFAULT '',
    context           TEXT NOT NULL DEFAULT 'null',
    expected_action   TEXT NOT NULL DEFAULT '',
    evidence_refs_json TEXT NOT NULL DEFAULT '[]',
    provenance        TEXT NOT NULL DEFAULT '',
    task_id           TEXT,
    due_at            TEXT,
    resolved_at       TEXT,
    resolved_by       TEXT,
    superseded_by     TEXT,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);
CREATE UNIQUE INDEX uq_human_todos_key
    ON human_todos(object_type, object_id, action);
"""


def _insert_legacy(conn: sqlite3.Connection, row_id: str, *, context,
                   provenance: str = "", kind: str = "l1_gate",
                   object_type: str = "workflow_step",
                   action: str = "review") -> None:
    conn.execute(
        "INSERT INTO human_todos (id, object_type, object_id, action, kind, "
        "state, blocking, title, context, expected_action, "
        "evidence_refs_json, provenance, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (row_id, object_type, f"obj-{row_id}", action, kind, "open", 1, "",
         context, "", "[]", provenance, "2026-01-01", "2026-01-01"))


def _column_names(conn: sqlite3.Connection) -> set[str]:
    return {row["name"] for row in conn.execute(
        "PRAGMA table_info(human_todos)")}


def _sources_by_id(conn: sqlite3.Connection) -> dict[str, str]:
    return {str(row["id"]): row["source"] for row in conn.execute(
        "SELECT id, source FROM human_todos")}


@pytest.fixture
def conn():
    connection = connect(":memory:")
    try:
        yield connection
    finally:
        connection.close()


# ---------------------------------------------------------------------------
# Schema / migration
# ---------------------------------------------------------------------------

def test_fresh_database_has_a_nullable_source_column():
    fresh = sqlite3.connect(":memory:")
    fresh.row_factory = sqlite3.Row
    try:
        db_schema.init_schema(fresh)
        assert "source" in _column_names(fresh)
    finally:
        fresh.close()


def test_fresh_and_upgraded_schemas_have_the_same_columns():
    fresh = sqlite3.connect(":memory:")
    upgraded = sqlite3.connect(":memory:")
    fresh.row_factory = upgraded.row_factory = sqlite3.Row
    try:
        db_schema.init_schema(fresh)
        upgraded.executescript(_LEGACY_HUMAN_TODOS)
        db_schema.init_schema(upgraded)

        def columns(conn):
            return [row["name"] for row in conn.execute(
                "PRAGMA table_info(human_todos)")]

        assert columns(fresh) == columns(upgraded)
        assert columns(fresh)[-1] == "source"
    finally:
        fresh.close()
        upgraded.close()


def test_legacy_rows_are_backfilled_once_and_idempotently():
    legacy = sqlite3.connect(":memory:")
    legacy.row_factory = sqlite3.Row
    try:
        legacy.executescript(_LEGACY_HUMAN_TODOS)
        # Ordinary sync-derived row: the producer wrote context["source"].
        _insert_legacy(legacy, "ctx", context=json.dumps({"source": "gate"}))
        # Producer rows from before the catalogue: provenance is the only hint.
        _insert_legacy(legacy, "rework", context="null",
                       provenance="rework_closure:step", object_type="task",
                       kind="l1_gate", action="rework_escalation")
        _insert_legacy(legacy, "reconcile", context=json.dumps({"action": "x"}),
                       provenance="reconcile:self_heal", object_type="run",
                       kind="l3_ops", action="repair")
        _insert_legacy(legacy, "sla", context="null",
                       provenance="hitl_metrics:sla", object_type="task",
                       kind="l4_notice", action="acknowledge_notice")
        # A stale/invalid context source must not defeat the provenance map.
        _insert_legacy(legacy, "closeout",
                       context=json.dumps({"source": "removed_source"}),
                       provenance="closeout", object_type="task",
                       kind="l3_ops", action="repair")
        # No provenance alias: the unique shape still identifies the source.
        _insert_legacy(legacy, "lesson", context="null", object_type="lesson",
                       kind="l1_gate", action="approve")

        db_schema.init_schema(legacy)
        first = _sources_by_id(legacy)

        assert first == {
            "ctx": "gate",
            "rework": "rework_escalation",
            "reconcile": "reconcile_self_heal",
            "sla": "sla_overdue",
            "closeout": "closeout_repair",
            "lesson": "lesson",
        }
        assert legacy.execute(
            "SELECT COUNT(*) AS n FROM human_todos "
            "WHERE source IS NULL OR source=''").fetchone()["n"] == 0
        assert set(first.values()) <= {definition.id
                                       for definition in sources.sources()}

        # Re-running the whole bootstrap is a no-op for populated rows.
        legacy.execute(
            "UPDATE human_todos SET source='sentinel' WHERE id='ctx'")
        db_schema.init_schema(legacy)
        assert _sources_by_id(legacy)["ctx"] == "sentinel"
    finally:
        legacy.close()


def test_ambiguous_shape_without_provenance_stays_null():
    """S1 (#314 review): a shape shared by several sources is not a guess.

    ``(l3_ops, task, repair)`` is declared by child_handoff, reconcile_self_heal
    and closeout_repair. A provenance-less legacy row must stay NULL rather than
    silently picking the first catalogue entry; only unique shapes may backfill.
    """
    legacy = sqlite3.connect(":memory:")
    legacy.row_factory = sqlite3.Row
    try:
        legacy.executescript(_LEGACY_HUMAN_TODOS)
        _insert_legacy(legacy, "ambiguous", context="null",
                       object_type="task", kind="l3_ops", action="repair")
        _insert_legacy(legacy, "unambiguous", context="null",
                       object_type="run", kind="l3_ops", action="repair")

        db_schema.init_schema(legacy)
        sources_by_id = _sources_by_id(legacy)
        assert sources_by_id["ambiguous"] is None
        assert sources_by_id["unambiguous"] == "reconcile_self_heal"
    finally:
        legacy.close()


# ---------------------------------------------------------------------------
# upsert(source=...) validation and read model
# ---------------------------------------------------------------------------

def _upsert(conn, **overrides) -> ht.HumanTodo:
    data = {
        "object_type": "workflow_step",
        "object_id": "W1:S1",
        "action": "review",
        "kind": "l1_gate",
        "source": "gate",
        "title": "review",
    }
    data.update(overrides)
    return ht.upsert(conn, **data)


def test_source_is_required(conn):
    with pytest.raises(TypeError, match="source"):
        ht.upsert(conn, "workflow_step", "W1:S1", "review", "l1_gate")


def test_source_is_exposed_on_the_todo_and_read_model(conn):
    todo = _upsert(conn)

    assert todo.source == "gate"
    assert todo.as_dict()["source"] == "gate"
    assert ht.get(conn, todo.id).source == "gate"
    assert ht.list_open(conn)[0].source == "gate"


def test_unknown_source_error_is_clear(conn):
    with pytest.raises(ValueError, match="unknown human todo source"):
        _upsert(conn, source="not_a_source")


def test_shape_must_belong_to_the_source(conn):
    with pytest.raises(ValueError, match="not declared by source"):
        _upsert(conn, source="task_review")  # task_review declares task review only

    # The same vocabulary shape is valid for its own source.
    todo = _upsert(conn, object_type="task", object_id="T1",
                   action="review", source="task_review")
    assert todo.source == "task_review"


# ---------------------------------------------------------------------------
# No new context["source"] writes; inbox reads the column first
# ---------------------------------------------------------------------------

def test_sync_writes_the_column_and_not_the_context(conn):
    from anvil.util import now_iso

    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','review me','in_review',?,?)", (now_iso(), now_iso()))
    ht.sync(conn)

    todo = ht.get(conn, ("task", "T1", "review"))
    assert todo is not None
    assert todo.source == "task_review"
    assert "source" not in (todo.context or {})


def test_inbox_prefers_the_source_column_over_legacy_context(conn):
    todo = _upsert(conn)
    conn.execute(
        "UPDATE human_todos SET context=? WHERE id=?",
        (json.dumps({"source": "legacy_wrong"}), todo.id))

    item = next(item for item in inbox.collect(conn)["items"]
                if item["todo_id"] == todo.id)
    assert item["kind"] == "gate"
    assert item["id"] == f"gate:{todo.object_id}"


def test_inbox_falls_back_to_legacy_context_for_unmigrated_rows(conn):
    todo = _upsert(conn)
    conn.execute("UPDATE human_todos SET source=NULL WHERE id=?", (todo.id,))
    conn.execute(
        "UPDATE human_todos SET context=? WHERE id=?",
        (json.dumps({"source": "gate"}), todo.id))

    item = next(item for item in inbox.collect(conn)["items"]
                if item["todo_id"] == todo.id)
    assert item["kind"] == "gate"
    assert item["id"] == f"gate:{todo.object_id}"


def test_sync_runs_only_the_generic_terminal_check_for_a_null_source(conn):
    """S2 (#314 review): sync reads the column, not the legacy context.

    A NULL-source row still expires when the generic task graph is terminal.
    It must *not* pick up a source-specific ``terminal`` from a legacy
    ``context["source"]``: only the catalogue-owned column selects one, so an
    unknown legacy row whose source object vanished stays for its producer.
    """
    from anvil.services.human_todos import HumanTodoState
    from anvil.util import now_iso

    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T-DONE','done','done',?,?)", (now_iso(), now_iso()))
    terminal = _upsert(conn, object_type="task", object_id="T-DONE",
                       action="review", source="task_review")
    legacy = _upsert(conn, object_type="finding", object_id="F-GONE",
                     action="confirm", source="finding")
    conn.execute(
        "UPDATE human_todos SET source=NULL, context=? WHERE id=?",
        (json.dumps({"source": "finding"}), legacy.id))
    conn.execute(
        "UPDATE human_todos SET source=NULL WHERE id=?", (terminal.id,))
    conn.commit()

    ht.sync(conn)

    assert ht.get(conn, terminal.id).state is HumanTodoState.EXPIRED
    # ``finding`` declares a source-specific terminal check for a deleted row;
    # with no source column that check must not run.
    assert ht.get(conn, legacy.id).state is HumanTodoState.OPEN
