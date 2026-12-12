"""#345: retrieval knowledge is pinned to the published snapshot.

A published snapshot records a reproducible retrieval index (identity + content
hash for every Role note and shared lesson visible to the Role) plus the
retrieval configuration, and its digest participates in the publish content
identity. A pinned run retrieves only cards present in its snapshot index with
matching hashes; a card inserted or edited after publish is excluded. Task-,
channel- and repo-scoped knowledge are task context: they are deliberately not
part of the Role index and keep their live behavior.

The seams under test are the publish seam (``role_space.publish`` and the
immutable manifest) and the retrieval seams (``knowledge.search_knowledge`` and
``lesson_retrieval.resolve``), driven with a real run row created by
``runs.create_run``.
"""
from __future__ import annotations

import json

import pytest

from anvil import config, db
from anvil.services import knowledge, lesson_retrieval, memory, role_space, roles
from anvil.util import now_iso

ROLE = "rsi-role"

LESSON_FIELDS = {
    "use_when": "JWT 算法校验任务",
    "expected_effect": "避免算法混淆",
    "evidence": "任务中的复现记录",
    "observation": "未校验算法白名单",
    "lesson": "先验证算法白名单",
    "applicability": "JWT 校验",
    "counterexamples": "暂无",
}


@pytest.fixture(autouse=True)
def _publish_and_pin(monkeypatch):
    # Publishing and the pinned read path are the subjects of these tests.
    monkeypatch.setattr(config, "ROLE_RSI_STRATEGY_PUBLISHING", True)
    monkeypatch.setattr(config, "ROLE_SNAPSHOT_PINNING_ENABLED", True)


@pytest.fixture
def conn(tmp_path):
    c = db.connect(str(tmp_path / "snapshot-knowledge.db"))
    roles.create(
        c, slug=ROLE, display_name="RSI 角色",
        definition={"runtime": {"id": "claude-code"}})
    home = config.AGENTS_DIR / ROLE
    (home / "instruction.md").write_text(
        "<!-- ANVIL:CHARTER:BEGIN -->\n身份 v1\n<!-- ANVIL:CHARTER:END -->\n",
        encoding="utf-8")
    (home / "PRINCIPLES.md").write_text("准则 v1\n", encoding="utf-8")
    _insert_task(c, "TASK-1")
    c.commit()
    yield c
    c.close()


def _insert_task(conn, tid: str) -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,description,tags_json,repo,"
        "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
        (tid, "JWT 算法校验任务", "in_progress", "", '["jwt"]', "openssl",
         now, now))


def _role_note(conn, marker: str, path: str = "vulns/jwt.md") -> dict:
    return memory.write_note(
        conn, ROLE, path, f"{marker} jwt algorithm confusion pattern",
        kind="vulnerability_pattern", scope="role", tags=["jwt"],
        repo="openssl", confidence=0.8)


def _insert_lesson(conn, lid: str, *, content: str, repo: str = "shared",
                   status: str = "approved", lifecycle: str = "active") -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO lessons (id, content, title, tldr, fields_json, tags_json, "
        "repo, status, lifecycle, created_at, approved_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (lid, content, content, content,
         json.dumps(LESSON_FIELDS, ensure_ascii=False), '["jwt"]', repo,
         status, lifecycle, now, now))
    conn.commit()


def _pinned_run(conn, task_id: str | None = "TASK-1") -> dict:
    from anvil.services import runs
    run = runs.create_run(conn, ROLE, task_id, prompt="hello")
    assert run["role_snapshot_status"] == role_space.SNAPSHOT_PINNED
    assert run["role_snapshot_version"] is not None
    return run


def _index_rows(conn, version: int) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT source, card_id, content_hash FROM role_snapshot_knowledge "
        "WHERE role_slug=? AND snapshot_version=? ORDER BY source, card_id",
        (ROLE, version)).fetchall()]


# ---- publish records the index + participates in the content identity -----

def test_publish_records_retrieval_index_and_manifest_block(conn):
    note = _role_note(conn, "ROLE-JWT-PATTERN")
    _insert_lesson(conn, "L-OK", content="JWT 算法白名单 lesson")
    _insert_lesson(conn, "L-PENDING", content="JWT 待批准 lesson",
                   status="pending")
    # Task-scoped knowledge is task context, not Role content: not indexed.
    memory.write_note(
        conn, ROLE, "knowledge/TASK-1/decision.md", "jwt task decision",
        kind="decision", scope="task", task_id="TASK-1", tags=["jwt"])

    result = role_space.publish(conn, ROLE, actor="human")
    manifest = role_space.get_manifest(conn, ROLE, result["version"])

    retrieval = manifest["retrieval"]
    assert retrieval["index_digest"].startswith("sha256:")
    assert retrieval["schema_version"] == 1
    assert retrieval["counts"] == {"notes": 1, "lessons": 1, "total": 2,
                                   "truncated": False}
    # Retrieval configuration is part of the published fact.
    assert retrieval["config"]["lesson_mode"] == config.LESSON_RETRIEVAL_MODE
    assert retrieval["config"]["lesson_min_score"] == config.LESSON_RETRIEVAL_MIN_SCORE
    assert retrieval["config"]["lesson_limit"] == config.LESSON_RETRIEVAL_LIMIT
    assert retrieval["config"]["knowledge_min_score"] == config.KNOWLEDGE_MIN_SCORE

    rows = {(r["source"], r["card_id"]): r["content_hash"]
            for r in _index_rows(conn, result["version"])}
    assert set(rows) == {("note", note["id"]), ("lesson", "L-OK")}
    assert rows[("note", note["id"])]
    assert rows[("lesson", "L-OK")]


def test_retrieval_index_is_bounded_and_reports_truncation(conn, monkeypatch):
    monkeypatch.setattr(config, "ROLE_SNAPSHOT_KNOWLEDGE_MAX_ROWS", 1)
    _role_note(conn, "ROLE-JWT-PATTERN")
    _insert_lesson(conn, "L-OK", content="JWT 算法白名单 lesson")

    result = role_space.publish(conn, ROLE, actor="human")
    retrieval = role_space.get_manifest(
        conn, ROLE, result["version"])["retrieval"]

    assert retrieval["counts"]["total"] == 1
    assert retrieval["counts"]["truncated"] is True
    assert len(_index_rows(conn, result["version"])) == 1
    assert retrieval["config"]["max_rows"] == 1


def test_republish_without_knowledge_change_dedupes(conn):
    _role_note(conn, "ROLE-JWT-PATTERN")
    first = role_space.publish(conn, ROLE, actor="human")
    second = role_space.publish(conn, ROLE, actor="human")
    assert second["created"] is False
    assert second["version"] == first["version"]
    assert second["manifest_digest"] == first["manifest_digest"]


def test_publishing_after_knowledge_change_creates_new_snapshot(conn):
    _role_note(conn, "ROLE-JWT-PATTERN")
    first = role_space.publish(conn, ROLE, actor="human")
    first_manifest = role_space.get_manifest(conn, ROLE, first["version"])

    _insert_lesson(conn, "L-NEW", content="JWT 新增共享经验")
    second = role_space.publish(conn, ROLE, actor="human")
    second_manifest = role_space.get_manifest(conn, ROLE, second["version"])

    assert second["version"] != first["version"]
    assert second["manifest_digest"] != first["manifest_digest"]
    assert (second_manifest["retrieval"]["index_digest"]
            != first_manifest["retrieval"]["index_digest"])


# ---- a pinned run only retrieves what its snapshot indexed ----------------

def test_pinned_run_excludes_note_inserted_after_publish(conn):
    published_note = _role_note(conn, "PUBLISHED-JWT-MARKER")
    role_space.publish(conn, ROLE, actor="human")
    run = _pinned_run(conn)

    later = _role_note(conn, "AFTER-PUBLISH-JWT-MARKER", path="vulns/jwt-new.md")

    hits = knowledge.search_knowledge(
        conn, ROLE, "jwt", run_id=run["id"], scope="role")
    ids = {h["id"] for h in hits}
    assert published_note["id"] in ids
    assert later["id"] not in ids

    # An unpinned (legacy) run keeps the live retrieval behavior.
    live_ids = {h["id"] for h in knowledge.search_knowledge(
        conn, ROLE, "jwt", scope="role")}
    assert later["id"] in live_ids and published_note["id"] in live_ids


def test_pinned_run_excludes_note_edited_after_publish(conn):
    note = _role_note(conn, "ORIGINAL-JWT-MARKER")
    role_space.publish(conn, ROLE, actor="human")
    run = _pinned_run(conn)

    # Human edit of the same note: same id, new content, new stored hash.
    memory.write_note(
        conn, ROLE, "vulns/jwt.md", "EDITED-JWT-MARKER jwt rewritten",
        kind="vulnerability_pattern", scope="role", tags=["jwt"],
        repo="openssl", mode="replace")

    pinned_ids = {h["id"] for h in knowledge.search_knowledge(
        conn, ROLE, "jwt", run_id=run["id"], scope="role")}
    assert note["id"] not in pinned_ids  # hash mismatch, fail closed
    live_ids = {h["id"] for h in knowledge.search_knowledge(
        conn, ROLE, "jwt", scope="role")}
    assert note["id"] in live_ids


def test_wake_context_blocks_exclude_note_inserted_after_publish(conn):
    # End-to-end at the context-assembly seam: what the pinned run actually
    # puts in its knowledge block.
    from anvil.services import context_engine

    _role_note(conn, "PUBLISHED-JWT-MARKER")
    role_space.publish(conn, ROLE, actor="human")
    run = _pinned_run(conn)
    _role_note(conn, "AFTER-PUBLISH-JWT-MARKER", path="vulns/jwt-new.md")

    def knowledge_text(run_id):
        blocks = context_engine.build_context_blocks(
            conn, ROLE, "TASK-1", run_id=run_id)
        return "\n".join(
            str(block.get("text") or "") for block in blocks
            if block.get("kind") == "knowledge")

    pinned_text = knowledge_text(run["id"])
    assert "PUBLISHED-JWT-MARKER" in pinned_text
    assert "AFTER-PUBLISH-JWT-MARKER" not in pinned_text
    assert "AFTER-PUBLISH-JWT-MARKER" in knowledge_text(None)


def test_task_scoped_note_stays_live_for_pinned_run(conn):
    # Task context is not Role content: it is not pinned and not in the index.
    _role_note(conn, "ROLE-JWT-PATTERN")
    role_space.publish(conn, ROLE, actor="human")
    run = _pinned_run(conn)
    decision = memory.write_note(
        conn, ROLE, "knowledge/TASK-1/decision.md", "jwt task decision",
        kind="decision", scope="task", task_id="TASK-1", tags=["jwt"])

    hits = knowledge.search_knowledge(
        conn, ROLE, "jwt", task_id="TASK-1", run_id=run["id"], scope="auto")
    assert decision["id"] in {h["id"] for h in hits}


# ---- lessons are pinned the same way --------------------------------------

def _lesson_ids(conn, run_id: str | None) -> set[str]:
    resolved = lesson_retrieval.resolve(
        conn, task_id="TASK-1", run_id=run_id, mode="relevance")
    return {card["lesson"]["id"] for card in resolved["injected"]}


def test_pinned_run_excludes_lesson_inserted_after_publish(conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_RETRIEVAL_MODE", "relevance")
    _insert_lesson(conn, "L-PUBLISHED", content="JWT 算法白名单校验")
    role_space.publish(conn, ROLE, actor="human")
    run = _pinned_run(conn)

    _insert_lesson(conn, "L-AFTER", content="JWT 算法白名单校验 补充")

    pinned = _lesson_ids(conn, run["id"])
    assert "L-PUBLISHED" in pinned
    assert "L-AFTER" not in pinned
    # Unpinned legacy run sees the live pool.
    assert "L-AFTER" in _lesson_ids(conn, None)


def test_pinned_run_excludes_lesson_edited_after_publish(conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_RETRIEVAL_MODE", "relevance")
    _insert_lesson(conn, "L-EDIT", content="JWT 算法白名单校验")
    role_space.publish(conn, ROLE, actor="human")
    run = _pinned_run(conn)

    conn.execute(
        "UPDATE lessons SET content=?, title=?, tldr=? WHERE id=?",
        ("JWT 算法白名单校验（已改写）", "JWT 算法白名单校验（已改写）",
         "JWT 算法白名单校验（已改写）", "L-EDIT"))
    conn.commit()

    pinned = _lesson_ids(conn, run["id"])
    assert "L-EDIT" not in pinned
    assert "L-EDIT" in _lesson_ids(conn, None)


def test_tampered_retrieval_index_fails_snapshot_verification(conn):
    _role_note(conn, "ROLE-JWT-PATTERN")
    result = role_space.publish(conn, ROLE, actor="human")
    conn.execute(
        "UPDATE role_snapshot_knowledge SET content_hash='tampered' "
        "WHERE role_slug=? AND snapshot_version=?", (ROLE, result["version"]))
    conn.commit()

    with pytest.raises(role_space.SnapshotUnavailable):
        role_space.verify_run_snapshot(
            conn, ROLE, result["version"], result["manifest_digest"])


def test_lesson_stored_fingerprint_round_trips_through_publish(conn, monkeypatch):
    # Use the real lesson writer so the stored fingerprint (not the fallback)
    # is what publish indexes; retrieval must recompute the same identity.
    monkeypatch.setattr(config, "LESSON_RETRIEVAL_MODE", "relevance")
    lesson = memory.create_lesson(
        conn, "JWT 算法白名单校验", ["jwt"], repo="shared",
        source_role=ROLE, title="JWT 算法白名单", tldr="JWT 算法白名单",
        fields=LESSON_FIELDS)
    memory.approve_lesson(conn, lesson["id"])
    assert conn.execute(
        "SELECT fingerprint FROM lessons WHERE id=?",
        (lesson["id"],)).fetchone()["fingerprint"]

    role_space.publish(conn, ROLE, actor="human")
    run = _pinned_run(conn)
    assert lesson["id"] in _lesson_ids(conn, run["id"])


def test_pinned_run_with_empty_index_fails_closed(conn):
    # A legacy pinned snapshot (published before this feature) has no index
    # rows. Fail closed: no Role/shared knowledge, never live drift.
    _role_note(conn, "ROLE-JWT-PATTERN")
    result = role_space.publish(conn, ROLE, actor="human")
    run = _pinned_run(conn)
    conn.execute(
        "DELETE FROM role_snapshot_knowledge WHERE role_slug=? AND "
        "snapshot_version=?", (ROLE, result["version"]))
    conn.commit()

    assert knowledge.search_knowledge(
        conn, ROLE, "jwt", run_id=run["id"], scope="role") == []
    assert _lesson_ids(conn, run["id"]) == set()
