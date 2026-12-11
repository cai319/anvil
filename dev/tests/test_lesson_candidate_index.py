"""v1.84.1: sparse candidate generation for lesson consolidation.

The token index is the blocking half of the similarity seam: it decides which
cards are worth scoring, while ``lesson_similarity`` still owns the score and
the 0.60/0.85 thresholds. These tests pin the behaviour that matters:

* a similar card older than the newest 200 is still compared;
* Chinese bigrams, cross-repo suggestions and unindexed legacy rows work;
* the token writer follows create/update/delete;
* the identity helpers moved into ``lesson_identity`` are byte-equivalent;
* the symmetric scorer has direct numeric coverage.
"""
from __future__ import annotations

import json

import pytest

from anvil import config, db, lesson_identity
from anvil.services import lesson_consolidation, lesson_retrieval, memory
from anvil.util import now_iso
from tests.lesson_fixtures import lesson_fields

FIELDS = lesson_fields()
OPENSSL = "先核对 OpenSSL 版本与编译选项，再判断 X509 校验差异是否为漏洞。"
OPENSSL_FIELDS = lesson_fields(
    lesson="先核对 OpenSSL 版本与编译选项",
    observation="发行版与自编译版本行为不同")


def _insert(conn, lid, *, content, repo="repo-a", status="approved",
            title="标题", fields=None, tags=None, created_at=None,
            approved_at=None, dedup=True, tokens=True) -> None:
    fields = dict(FIELDS) if fields is None else fields
    fp = lesson_identity.fingerprint(content, fields)
    conn.execute(
        "INSERT INTO lessons (id, content, title, tldr, fields_json, tags_json, "
        "source_task, source_role, repo, status, lifecycle, created_at, "
        "approved_at, fingerprint, dedup_key) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (lid, content, title, "摘要",
         json.dumps(fields, ensure_ascii=False),
         json.dumps(tags or [], ensure_ascii=False), None, None, repo, status,
         "active", created_at or now_iso(), approved_at, fp,
         f"{repo}:{fp}" if dedup else None),
    )
    if tokens:
        memory.refresh_lesson_tokens(conn, lid)
    conn.commit()


def _candidate(content, *, repo="repo-a", fields=None) -> dict:
    return {
        "content": content,
        "title": "候选经验",
        "tldr": "摘要",
        "fields": dict(fields or FIELDS),
        "tags": [],
        "repo": repo,
        "status": "pending",
        "lifecycle": "active",
    }


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_MODE", "shadow")
    c = db.connect(str(tmp_path / "candidates.db"))
    yield c
    c.close()


def test_candidate_generation_sees_a_similar_card_outside_the_newest_200(conn):
    _insert(conn, "OLD-SIMILAR", content=OPENSSL, fields=OPENSSL_FIELDS,
            created_at="2025-01-01T00:00:00+00:00",
            approved_at="2025-01-01T00:00:00+00:00")
    for index in range(240):
        stamp = f"2026-01-01T00:00:{index % 60:02d}+00:00"
        _insert(conn, f"NEW-{index:03d}",
                content=f"独立经验 {index}：发布前演练数据库迁移脚本的回滚步骤。",
                fields=lesson_fields(lesson=f"独立经验 {index}",
                                     observation=f"独立观察 {index}"),
                created_at=stamp, approved_at=stamp)

    newest = [row["id"] for row in conn.execute(
        "SELECT id FROM lessons WHERE status IN ('pending','approved') "
        "AND lifecycle='active' "
        "ORDER BY COALESCE(approved_at, created_at) DESC, id ASC LIMIT 200")]
    assert "OLD-SIMILAR" not in newest

    decision = lesson_consolidation.plan_one(
        conn, _candidate(OPENSSL + "补充说明。", fields=OPENSSL_FIELDS))

    assert decision.action in ("update", "supersede", "needs_review")
    assert "OLD-SIMILAR" in decision.candidate_ids


def test_candidate_set_is_bounded(conn, monkeypatch):
    monkeypatch.setattr(
        config, "LESSON_CONSOLIDATION_CANDIDATE_LIMIT", 5)
    monkeypatch.setattr(
        config, "LESSON_CONSOLIDATION_CROSS_REPO_LIMIT", 2)
    for index in range(20):
        _insert(conn, f"SIM-{index:02d}", content=OPENSSL + f" {index}。")

    ids = lesson_consolidation._candidate_ids(
        conn, _candidate(OPENSSL + " 补充。"))

    assert len(ids) <= 7


def test_candidate_generation_matches_chinese_bigrams(conn):
    _insert(conn, "CJK-OLD", content="先核对版本再判断漏洞。")

    decision = lesson_consolidation.plan_one(
        conn, _candidate("核对版本后判断漏洞。"))

    assert "CJK-OLD" in decision.candidate_ids


def test_unindexed_rows_still_participate(conn):
    _insert(conn, "RAW-UNINDEXED", content=OPENSSL, tokens=False)

    decision = lesson_consolidation.plan_one(
        conn, _candidate(OPENSSL + "补充说明。"))

    assert "RAW-UNINDEXED" in decision.candidate_ids


def test_cross_repo_match_is_a_link_suggestion(conn):
    _insert(conn, "OTHER-REPO", content=OPENSSL, repo="repo-b",
            fields=OPENSSL_FIELDS)

    decision = lesson_consolidation.plan_one(
        conn, _candidate(OPENSSL + "补充说明。", repo="repo-a",
                         fields=OPENSSL_FIELDS))

    assert decision.action == "needs_review"
    assert "OTHER-REPO" in decision.candidate_ids


def test_create_update_delete_maintain_the_token_index(conn):
    created = memory.create_lesson(
        conn, "先核对版本再判断漏洞。", ["alpha-tag"], repo="repo-a",
        title="OpenSSL 版本核对", tldr="摘要", fields=FIELDS)
    lid = created["id"]

    def _tokens():
        return {
            row["token"] for row in conn.execute(
                "SELECT token FROM lesson_tokens WHERE lesson_id=?", (lid,))
        }

    assert _tokens()
    assert "alpha-tag" in _tokens()

    memory.update_lesson(conn, lid, content="数据库迁移前先演练回滚。",
                         tags=["beta-tag"])
    assert "beta-tag" in _tokens()
    assert "alpha-tag" not in _tokens()

    memory.delete_lesson(conn, lid)
    assert conn.execute(
        "SELECT COUNT(*) FROM lesson_tokens WHERE lesson_id=?",
        (lid,)).fetchone()[0] == 0


def test_retrieval_identity_delegates_to_the_core_module():
    lesson = {
        "title": "OpenSSL 版本核对",
        "tldr": "先核对版本",
        "content": OPENSSL,
        "fields": OPENSSL_FIELDS,
        "tags": ["openssl"],
    }
    assert lesson_retrieval.normalize_text("  A  B ") == (
        lesson_identity.normalize_text("  A  B "))
    assert lesson_retrieval.tokens("OpenSSL 版本校验") == (
        lesson_identity.tokens("OpenSSL 版本校验"))
    assert lesson_retrieval._retrieval_dedupe_key(lesson) == (
        lesson_identity.retrieval_dedupe_key(lesson))


def test_lesson_similarity_is_symmetric_and_bounded():
    base = {
        "title": "OpenSSL 版本核对",
        "tldr": "先核对版本",
        "content": OPENSSL,
        "fields": OPENSSL_FIELDS,
        "tags": ["openssl"],
    }
    same = dict(base)
    assert lesson_retrieval.lesson_similarity(base, same) == 1.0

    disjoint = {
        "title": "alpha",
        "tldr": "",
        "content": "alpha",
        "fields": {},
        "tags": [],
    }
    assert lesson_retrieval.lesson_similarity(base, disjoint) == 0.0

    near = dict(base)
    near["content"] = "核对 OpenSSL 版本后判断 X509 校验差异。"
    score = lesson_retrieval.lesson_similarity(base, near)
    assert 0.0 < score < 1.0
    assert score == lesson_retrieval.lesson_similarity(near, base)


def test_similar_lessons_uses_the_symmetric_scorer(conn):
    pending = {
        "title": "OpenSSL 版本核对",
        "tldr": "先核对版本",
        "content": OPENSSL,
        "fields": OPENSSL_FIELDS,
        "tags": ["openssl"],
        "repo": "repo-a",
        "status": "pending",
        "lifecycle": "active",
    }
    _insert(conn, "NEAR", content=OPENSSL, fields=OPENSSL_FIELDS,
            repo="repo-a")
    _insert(conn, "DISTINCT",
            content="发布前演练数据库迁移脚本的回滚步骤，确认可以安全恢复。",
            fields=lesson_fields(lesson="先演练回滚",
                                 observation="回滚脚本缺失",
                                 use_when="数据库迁移",
                                 applicability="数据库迁移"),
            repo="repo-a")

    cards = lesson_retrieval.similar_lessons(conn, pending, limit=3)
    ids = [card["lesson"]["id"] for card in cards]
    assert "NEAR" in ids
    assert "DISTINCT" not in ids


def test_token_migration_backfills_and_is_idempotent(tmp_path):
    path = str(tmp_path / "tokens.db")
    conn = db.connect(path)
    try:
        fp = lesson_identity.fingerprint(OPENSSL, OPENSSL_FIELDS)
        conn.execute(
            "INSERT INTO lessons (id, content, title, tldr, fields_json, "
            "tags_json, repo, status, lifecycle, created_at, fingerprint, "
            "dedup_key) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            ("LEGACY", OPENSSL, "标题", "摘要",
             json.dumps(OPENSSL_FIELDS, ensure_ascii=False), "[]", "repo-a",
             "approved", "active", now_iso(), fp, f"repo-a:{fp}"))
        conn.execute("DROP TABLE lesson_tokens")
        conn.execute(
            "DELETE FROM settings WHERE key='schema.lesson_tokens_v1'")
        conn.commit()
    finally:
        conn.close()

    conn = db.connect(path)
    try:
        count = conn.execute(
            "SELECT COUNT(*) FROM lesson_tokens WHERE lesson_id='LEGACY'"
        ).fetchone()[0]
        assert count > 0
    finally:
        conn.close()

    conn = db.connect(path)
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM lesson_tokens WHERE lesson_id='LEGACY'"
        ).fetchone()[0] == count
    finally:
        conn.close()
