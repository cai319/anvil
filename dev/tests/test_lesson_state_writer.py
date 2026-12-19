"""Single-writer / CAS invariants for the shared-lesson lifecycle (#265).

The ``lessons`` table is registered in ``anvil.state_writers`` with
``anvil.services.memory`` as its canonical writer. These tests pin the CAS
guard: stale transitions return ``False`` and never overwrite a newer state.
"""
from __future__ import annotations

import pytest

from anvil import config, state_writers
from anvil.db import connect
from anvil.services import memory
from tests.lesson_fixtures import LESSON_FIELDS


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "REPOS_DIR", tmp_path / "repos")
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_MODE", "shadow")
    c = connect(str(tmp_path / "lessons.db"))
    yield c
    c.close()


def _pending(conn) -> str:
    lesson = memory.create_lesson(
        conn, "CASINVARIANT 生命周期正文", tags=["jwt"], repo="shared",
        title="CAS 生命周期不变量", tldr="CAS", fields=LESSON_FIELDS)
    return lesson["id"]


def test_lessons_has_one_canonical_runtime_writer():
    entry = state_writers.entry("lessons")
    assert entry["modules"] == ("anvil.services.memory",)
    assert entry["writer"] == "anvil.services.memory"
    assert "recall_count" in entry["state_columns"]
    # #321/#324: identity and the consolidation exception marker are persistent
    # columns with the same single writer; consolidation must use the memory
    # seams rather than UPDATE the columns itself.
    for column in ("fingerprint", "dedup_key", "consolidation_state"):
        assert column in entry["state_columns"]
        assert column in entry["columns"]
    for seam in ("set_lesson_identity", "clear_lesson_dedup_key",
                 "set_lesson_consolidation_state"):
        assert callable(getattr(memory, seam, None))


def test_transition_helper_rejects_a_stale_where_clause(conn):
    lid = _pending(conn)
    assert memory._transition_lesson(
        conn, lid, where_status="approved", status="approved") is False
    assert memory.get_lesson(conn, lid)["status"] == "pending"

    assert memory._transition_lesson(
        conn, lid, where_status="pending", status="approved",
        lifecycle="active", approved_at="2026-01-01T00:00:00+00:00") is True
    conn.commit()
    assert memory.get_lesson(conn, lid)["status"] == "approved"

    # A second stale attempt must not rewrite approval into rejection.
    assert memory._transition_lesson(
        conn, lid, where_status="pending", status="rejected") is False
    assert memory.get_lesson(conn, lid)["status"] == "approved"


def test_public_lifecycle_transitions_are_idempotent(conn):
    lid = _pending(conn)
    assert memory.approve_lesson(conn, lid)["lifecycle"] == "active"

    archived = memory.archive_lesson(conn, lid, "stale")
    assert archived["lifecycle"] == "archived"
    assert archived["lifecycle_reason"] == "stale"
    assert memory.archive_lesson(conn, lid, "stale")["lifecycle"] == "archived"

    restored = memory.restore_lesson(conn, lid)
    assert restored["lifecycle"] == "active"
    assert restored["archived_at"] is None
