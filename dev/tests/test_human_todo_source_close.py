"""S4 (#316): close contract for every source that declares a close hook.

``human_todo_sources.close`` is exercised synthetically in
``test_human_todo_close_contract.py`` (the descriptor callback path) while no
production source needs a close side effect. This harness activates per source
as soon as one declares ``close``; business actions cover the real paths today.
"""
from __future__ import annotations

import pytest

from anvil.db import connect
from anvil.services import human_todo_sources as sources
from anvil.services import human_todos as ht
from anvil.services.human_todos import HumanTodoState

_ACTIONABLE_KINDS = frozenset({"l1_gate", "l2_request", "l4_notice"})
_ALL_SOURCES = sources.sources()
_ALL_SOURCE_IDS = [definition.id for definition in _ALL_SOURCES]


@pytest.fixture
def conn():
    connection = connect(":memory:")
    try:
        yield connection
    finally:
        connection.close()


def _fixture_shape(definition: sources.SourceDef) -> sources.TodoShape:
    actionable = [shape for shape in definition.shapes
                  if shape.kind in _ACTIONABLE_KINDS]
    return (actionable or list(definition.shapes))[0]


@pytest.mark.parametrize("definition", _ALL_SOURCES, ids=_ALL_SOURCE_IDS)
def test_close_resolves_the_open_todo(definition, conn):
    """open -> close -> resolved for every source that declares ``close``."""
    if definition.close is None:
        pytest.skip(f"{definition.id} does not declare close")

    close = getattr(sources, "close", None)
    assert close is not None, (
        f"{definition.id} declares close but human_todo_sources.close is "
        "missing")

    shape = _fixture_shape(definition)
    todo = ht.upsert(
        conn, shape.object_type, f"close-fixture-{definition.id}",
        shape.action, shape.kind, source=definition.id,
        title=f"{definition.id} close fixture",
        expected_action="处理 close fixture",
        context={"detail": "close fixture"})
    assert todo.state is HumanTodoState.OPEN

    close(conn, definition.id, object_id=todo.object_id, action=todo.action,
          by="human", note="contract")

    closed = ht.get(conn, todo.id)
    assert closed is not None
    assert closed.state is HumanTodoState.RESOLVED

    # Idempotent: a repeated close must not raise or reopen the todo.
    close(conn, definition.id, object_id=todo.object_id, action=todo.action,
          by="human", note="contract")
    again = ht.get(conn, todo.id)
    assert again is not None
    assert again.state is HumanTodoState.RESOLVED
