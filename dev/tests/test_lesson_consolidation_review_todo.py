"""L5 (#324): the ``lesson_consolidation`` exception queue.

An ambiguous consolidation decision becomes exactly one L1 HumanTodo per
cluster. The source is registered in the catalogue, the producer helper is the
only writer, and the inbox projection carries the decision payload (cluster,
score, candidates, supersede ids, merged fields).
"""
from __future__ import annotations

import pytest

from anvil.db import connect
from anvil.services import human_todo_sources as sources
from anvil.services import human_todos as ht
from anvil.services import inbox, lesson_consolidation
from anvil.services.human_todos import HumanTodoState
from anvil.status_vocab import InboxKind

CLUSTER = "cluster-abc"

DECISION = {
    "reason": "ambiguous similarity with 2 lesson(s) in repo repo-a",
    "score": 0.72,
    "candidate_ids": ("L1", "L2"),
    "supersede_ids": (),
    "merged_fields": {"tags": ["a"], "field.trigger_point": "pm"},
}


@pytest.fixture
def conn():
    connection = connect(":memory:")
    try:
        yield connection
    finally:
        connection.close()


def _record(conn, cluster: str = CLUSTER):
    return lesson_consolidation.record_review_todo(
        conn, cluster_id=cluster, **DECISION)


def test_catalogue_registers_the_lesson_consolidation_gate_shape():
    definition = sources.get("lesson_consolidation")

    assert definition is not None
    assert definition.ownership == sources.PRODUCER
    assert definition.shapes == (
        sources.TodoShape(
            "l1_gate", "lesson_consolidation", "review", True, "lesson"),)
    assert definition.shapes[0].inbox_kind in {
        kind.value for kind in InboxKind}
    # Producer-owned: intake/pool wiring is a later ticket, so no derive.
    assert definition.derive is None
    assert definition.project is not None
    # Closing goes through the catalogue's generic seam, not a side effect.
    assert definition.close is None


def test_record_review_todo_writes_one_open_todo_per_cluster(conn):
    first = _record(conn)
    second = _record(conn)

    assert first.id == second.id
    count = conn.execute(
        "SELECT COUNT(*) AS n FROM human_todos WHERE object_type=? "
        "AND object_id=? AND action=?",
        ("lesson_consolidation", CLUSTER, "review")).fetchone()["n"]
    assert count == 1

    todo = ht.get(conn, first.id)
    assert todo is not None
    assert todo.state is HumanTodoState.OPEN
    assert todo.kind.value == "l1_gate"
    assert todo.source == "lesson_consolidation"
    assert todo.blocking is True
    assert todo.context["cluster_id"] == CLUSTER
    assert todo.context["score"] == pytest.approx(DECISION["score"])
    assert tuple(todo.context["candidate_ids"]) == DECISION["candidate_ids"]
    assert todo.context["merged_fields"] == DECISION["merged_fields"]


def test_record_review_todo_refreshes_the_open_context(conn):
    _record(conn)
    updated = lesson_consolidation.record_review_todo(
        conn, cluster_id=CLUSTER, reason="now stronger", score=0.9,
        candidate_ids=("L9",), supersede_ids=("L2",),
        merged_fields={"tags": ["b"]})

    assert conn.execute(
        "SELECT COUNT(*) AS n FROM human_todos").fetchone()["n"] == 1
    assert updated.context["score"] == pytest.approx(0.9)
    assert updated.context["reason"] == "now stronger"
    assert tuple(updated.context["supersede_ids"]) == ("L2",)
    assert updated.context["merged_fields"] == {"tags": ["b"]}


def test_resolve_review_todo_closes_through_the_catalogue(conn):
    todo = _record(conn)

    assert lesson_consolidation.resolve_review_todo(
        conn, CLUSTER, by="human", note="merged") is True
    assert ht.get(conn, todo.id).state is HumanTodoState.RESOLVED

    # Idempotent: a repeated resolve is a no-op, not an error.
    assert lesson_consolidation.resolve_review_todo(
        conn, CLUSTER, by="human") is False
    assert ht.get(conn, todo.id).state is HumanTodoState.RESOLVED


def test_inbox_projection_shows_the_cluster_payload(conn):
    _record(conn)

    body = inbox.collect(conn)
    item = next(
        candidate for candidate in body["items"]
        if candidate["id"] == f"lesson_consolidation:{CLUSTER}")

    assert item["kind"] == "lesson"
    assert item["blocking"] is True
    assert item["detail"]
    assert item["meta"]["cluster"] == {
        "cluster_id": CLUSTER,
        "submission_id": "",
        "submission_title": "",
        "repo": "",
        "reason": DECISION["reason"],
        "score": pytest.approx(DECISION["score"]),
        "candidate_ids": list(DECISION["candidate_ids"]),
        "supersede_ids": [],
        "merged_fields": DECISION["merged_fields"],
    }
    assert body["count"] == 1


def test_no_review_todo_means_no_inbox_item(conn):
    assert inbox.collect(conn)["items"] == []
