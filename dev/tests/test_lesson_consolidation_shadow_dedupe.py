"""#451 Lesson Consolidation shadow dedupe + enforce rollback semantics.

Shadow mode records one audit/event per unchanged decision fingerprint and
batches the pass into a single commit. A changed candidate is audited again.
Enforce keeps ADR-0020: real decisions append to audit, old rows are never
physically deleted, supersede rollback still restores them, and the HumanTodo
exception queue is unchanged.
"""
from __future__ import annotations

import json

import pytest

from anvil import config, db, lesson_identity
from anvil.services import lesson_consolidation, memory
from anvil.util import now_iso
from tests.lesson_fixtures import lesson_fields

FIELDS = lesson_fields()
CONTENT = "先核对 OpenSSL 版本与编译选项，再判断 X509 校验差异是否为漏洞。"
NEAR = "先核对发行版 OpenSSL 版本与编译选项，再判断 X509 校验差异是否为漏洞。"
DISTINCT = "发布前演练数据库迁移脚本的回滚步骤，确认可以安全恢复。"


def _insert(conn, lid, *, content, title="标题", tldr="摘要", repo="repo-a",
            status="approved", lifecycle="active", fields=None, tags=None,
            created_at=None, approved_at=None, dedup=True) -> None:
    fields = dict(FIELDS) if fields is None else fields
    fp = lesson_identity.fingerprint(content, fields)
    conn.execute(
        "INSERT INTO lessons (id, content, title, tldr, fields_json, tags_json, "
        "source_task, source_role, repo, status, lifecycle, created_at, "
        "approved_at, fingerprint, dedup_key) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (lid, content, title, tldr,
         json.dumps(fields, ensure_ascii=False),
         json.dumps(tags or [], ensure_ascii=False), None, None, repo, status,
         lifecycle, created_at or now_iso(), approved_at, fp,
         f"{repo}:{fp}" if dedup else None),
    )
    conn.commit()


def _audit(conn) -> list[dict]:
    return [
        json.loads(row["payload_json"])
        for row in conn.execute(
            "SELECT payload_json FROM audit "
            "WHERE action='lesson.consolidation' ORDER BY rowid")
    ]


def _event_count(conn) -> int:
    return int(conn.execute(
        "SELECT COUNT(*) FROM events "
        "WHERE event_type='audit.lesson.consolidation'").fetchone()[0])


class _CommitCounter:
    """Delegate to a sqlite connection while counting explicit commits."""

    def __init__(self, conn):
        self._conn = conn
        self.commits = 0

    def commit(self):
        self.commits += 1
        return self._conn.commit()

    def __getattr__(self, name):
        return getattr(self._conn, name)


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_MODE", "shadow")
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_AUTO_APPROVE", True)
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_POOL_LIMIT", 200)
    c = db.connect(str(tmp_path / "dedupe.db"))
    yield c
    c.close()


def test_repeated_shadow_pass_skips_unchanged_decisions_and_events(
        conn, monkeypatch):
    monkeypatch.setattr(
        lesson_consolidation, "lesson_similarity", lambda _a, _b: 0.0)
    _insert(conn, "L-1", content=CONTENT)
    _insert(conn, "L-2", content=DISTINCT)

    first = lesson_consolidation.consolidate_pool(conn, scope="repo-a")
    assert first["scanned"] == 2
    assert first["audited"] == 2
    assert first["skipped"] == 0
    assert len(_audit(conn)) == 2
    assert _event_count(conn) == 2

    second = lesson_consolidation.consolidate_pool(conn, scope="repo-a")
    assert second["scanned"] == 2
    assert second["audited"] == 0
    assert second["skipped"] == 2
    assert len(_audit(conn)) == 2
    assert _event_count(conn) == 2


def test_changed_candidate_is_audited_again(conn, monkeypatch):
    monkeypatch.setattr(
        lesson_consolidation, "lesson_similarity", lambda _a, _b: 0.0)
    _insert(conn, "L-1", content=CONTENT)
    _insert(conn, "L-2", content=DISTINCT)
    lesson_consolidation.consolidate_pool(conn, scope="repo-a")
    assert len(_audit(conn)) == 2

    updated = memory.update_lesson(conn, "L-2", title="改变后的标题")
    assert updated is not None and updated["title"] == "改变后的标题"

    result = lesson_consolidation.consolidate_pool(conn, scope="repo-a")
    assert result["scanned"] == 2
    # L-2's candidate view changed and L-1's comparison pool input changed, so
    # both decisions are re-audited (pool content/status is part of the
    # shadow decision fingerprint).
    assert result["audited"] == 2
    assert result["skipped"] == 0
    audits = _audit(conn)
    assert len(audits) == 4
    assert {row["lesson_id"] for row in audits[-2:]} == {"L-1", "L-2"}
    assert _event_count(conn) == 4


def test_shadow_dedupe_state_persists_across_connections(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_MODE", "shadow")
    monkeypatch.setattr(
        lesson_consolidation, "lesson_similarity", lambda _a, _b: 0.0)
    path = str(tmp_path / "persisted.db")
    first = db.connect(path)
    try:
        _insert(first, "L-1", content=CONTENT)
        lesson_consolidation.consolidate_pool(first, scope="repo-a")
        assert len(_audit(first)) == 1
    finally:
        first.close()

    second = db.connect(path)
    try:
        result = lesson_consolidation.consolidate_pool(second, scope="repo-a")
        assert result["audited"] == 0
        assert result["skipped"] == 1
        assert len(_audit(second)) == 1
    finally:
        second.close()


def test_shadow_pass_batches_into_one_commit_including_cursor(conn, monkeypatch):
    monkeypatch.setattr(
        lesson_consolidation, "lesson_similarity", lambda _a, _b: 0.0)
    for idx in range(3):
        _insert(conn, f"L-{idx}", content=f"{DISTINCT}{idx}。",
                repo=f"repo-{idx}")
    counter = _CommitCounter(conn)

    result = lesson_consolidation.consolidate_pool(counter)

    assert result["scanned"] == 3
    assert result["audited"] == 3
    assert counter.commits == 1
    cursor = conn.execute(
        "SELECT value FROM settings WHERE key=?",
        (lesson_consolidation.POOL_CURSOR_KEY,)).fetchone()
    assert cursor is not None
    assert json.loads(cursor["value"])["repo"] == "repo-2"


def test_enforce_supersede_audits_rolls_back_and_never_deletes_old_rows(
        conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_MODE", "enforce")
    monkeypatch.setattr(
        lesson_consolidation, "lesson_similarity",
        lambda a, b: 0.90 if a.get("repo") == b.get("repo") == "repo-a"
        else 0.0)
    # L-A-NEW is processed first (approved, newer) and supersedes L-Z-OLD.
    _insert(conn, "L-A-NEW", content=NEAR, approved_at="2025-02-01T00:00:00+00:00")
    _insert(conn, "L-Z-OLD", content=CONTENT, approved_at="2025-01-01T00:00:00+00:00",
            dedup=False)

    result = lesson_consolidation.consolidate_pool(conn, scope="repo-a")

    assert result["applied"] >= 1
    old = conn.execute(
        "SELECT lifecycle, superseded_by, content FROM lessons WHERE id='L-Z-OLD'"
    ).fetchone()
    assert old is not None
    assert old["lifecycle"] == "superseded"
    assert old["superseded_by"] == "L-A-NEW"
    assert old["content"] == CONTENT
    supersede_rows = [
        row for row in _audit(conn)
        if row["lesson_id"] == "L-A-NEW" and row["decision"] == "supersede"]
    assert supersede_rows and supersede_rows[-1]["outcome"] == "superseded"
    assert supersede_rows[-1]["merged_from"] == ["L-Z-OLD"]
    assert supersede_rows[-1]["mode"] == "enforce"

    # Repeating the pass adds no duplicate decision audit for the unchanged pool.
    before = len(_audit(conn))
    lesson_consolidation.consolidate_pool(conn, scope="repo-a")
    assert len(_audit(conn)) == before

    rolled = lesson_consolidation.undo_supersede(conn, "L-A-NEW", by="human")
    assert rolled["restored_ids"] == ["L-Z-OLD"]
    assert conn.execute(
        "SELECT lifecycle, superseded_by FROM lessons WHERE id='L-Z-OLD'"
    ).fetchone()[:] == ("active", None)
    canonical = conn.execute(
        "SELECT lifecycle, lifecycle_reason FROM lessons WHERE id='L-A-NEW'"
    ).fetchone()
    assert canonical["lifecycle"] == "superseded"
    assert canonical["lifecycle_reason"] == "consolidation_rolled_back"
    assert _audit(conn)[-1]["outcome"] == "rolled_back"
    # ADR-0020: the old row still exists (never physically deleted).
    assert conn.execute(
        "SELECT COUNT(*) FROM lessons WHERE id IN ('L-A-NEW','L-Z-OLD')"
    ).fetchone()[0] == 2


def test_enforce_exception_queue_semantics_unchanged(conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_MODE", "enforce")
    monkeypatch.setattr(
        lesson_consolidation, "lesson_similarity",
        lambda a, b: 0.70 if a.get("repo") == b.get("repo") == "repo-a"
        else 0.0)
    _insert(conn, "L-1", content=CONTENT, status="approved",
            approved_at="2025-01-01T00:00:00+00:00")
    _insert(conn, "L-2", content=NEAR, status="pending")

    lesson_consolidation.consolidate_pool(conn, scope="repo-a")
    todos = conn.execute(
        "SELECT id, source, state, object_type, object_id, action "
        "FROM human_todos WHERE source='lesson_consolidation' "
        "ORDER BY object_id").fetchall()
    assert todos
    assert {row["object_type"] for row in todos} == {"lesson_consolidation"}
    assert {row["action"] for row in todos} == {"review"}
    assert {row["state"] for row in todos} == {"open"}
    count_before = len(todos)
    # The ambiguous submission stays pending/active and is not auto-approved
    # or removed; repeating the pass refreshes, not stacks, exception cards.
    lesson = conn.execute(
        "SELECT status, lifecycle FROM lessons WHERE id='L-2'").fetchone()
    assert tuple(lesson) == ("pending", "active")
    lesson_consolidation.consolidate_pool(conn, scope="repo-a")
    assert conn.execute(
        "SELECT COUNT(*) FROM human_todos WHERE source='lesson_consolidation'"
    ).fetchone()[0] == count_before


def test_comparison_pool_content_or_status_change_reaudits_unchanged_candidate(
        conn, monkeypatch):
    monkeypatch.setattr(
        lesson_consolidation, "lesson_similarity", lambda _a, _b: 0.0)
    _insert(conn, "L-1", content=CONTENT)
    _insert(conn, "L-2", content=DISTINCT)
    first = lesson_consolidation.consolidate_pool(conn, scope="repo-a")
    assert first["audited"] == 2
    assert len(_audit(conn)) == 2

    # Change only L-1's content metadata: L-2 itself is unchanged, but its
    # comparison pool input changed, so both decisions must be re-audited.
    updated = memory.update_lesson(conn, "L-1", title="比较池内容变更")
    assert updated is not None
    second = lesson_consolidation.consolidate_pool(conn, scope="repo-a")
    assert second["scanned"] == 2
    assert second["audited"] == 2
    assert second["skipped"] == 0
    assert len(_audit(conn)) == 4

    # A comparison candidate status change (approved -> pending, still in the
    # eligible pool) also changes the fingerprint and triggers re-audit.
    conn.execute("UPDATE lessons SET status='pending' WHERE id='L-1'")
    conn.commit()
    third = lesson_consolidation.consolidate_pool(conn, scope="repo-a")
    assert third["audited"] == 2
    assert third["skipped"] == 0
    assert len(_audit(conn)) == 6

    # An unchanged pool still dedupes.
    fourth = lesson_consolidation.consolidate_pool(conn, scope="repo-a")
    assert fourth["audited"] == 0
    assert fourth["skipped"] == 2
    assert len(_audit(conn)) == 6
