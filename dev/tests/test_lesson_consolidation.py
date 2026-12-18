"""Ticket #322 (L2): consolidation core seam.

The public seam is ``plan_one`` / ``plan_pool``: they read the pending + active
lesson pool and return a pure :class:`ConsolidationDecision`. In shadow mode
they also append one audit record per decision, but they never touch the
``lessons`` table -- applying a decision belongs to a later ticket.

Similarity is a normalized 0..1 hybrid score. These tests drive it through the
decision surface (action, score, candidate ids) rather than re-implementing the
scorer, and use monkeypatch only on the documented ``lesson_similarity`` seam
to pin the 0.60 / 0.85 threshold boundaries.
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


def _insert(conn, lid, *, content, title="标题", tldr="摘要", repo="repo-a",
            status="approved", lifecycle="active", fields=None, tags=None,
            created_at=None, approved_at=None) -> None:
    fields = fields if fields is not None else dict(FIELDS)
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
         f"{repo}:{fp}"),
    )
    conn.commit()


def _candidate(*, content, title="标题", tldr="摘要", repo="repo-a",
               status="pending", lifecycle="active", fields=None, tags=None,
               lid=None, created_at=None, approved_at=None) -> dict:
    fields = fields if fields is not None else dict(FIELDS)
    item = {
        "content": content,
        "title": title,
        "tldr": tldr,
        "repo": repo,
        "status": status,
        "lifecycle": lifecycle,
        "fields": dict(fields),
        "tags": list(tags or []),
        "fingerprint": lesson_identity.fingerprint(content, fields),
    }
    if lid:
        item["id"] = lid
    if created_at:
        item["created_at"] = created_at
    if approved_at:
        item["approved_at"] = approved_at
    return item


@pytest.fixture(autouse=True)
def _shadow_default(monkeypatch):
    # These tests pin the shadow decision contract; default enforce is covered
    # by test_lesson_intake / test_lesson_consolidation_pool / #484 tests.
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_MODE", "shadow")


@pytest.fixture
def conn(tmp_path):
    c = db.connect(str(tmp_path / "consolidation.db"))
    yield c
    c.close()


def test_exact_duplicate_is_decided_as_duplicate(conn):
    _insert(conn, "L-1", content=CONTENT, title="标题 A", tldr="摘要 A",
            repo="repo-a")

    # Title is not part of the exact identity: different headline, same lesson.
    decision = lesson_consolidation.plan_one(
        conn, _candidate(content=CONTENT, title="完全不同的标题", tldr="另一个摘要"))

    assert decision.action == "duplicate"
    assert decision.score == 1.0
    assert decision.candidate_ids == ("L-1",)
    assert decision.supersede_ids == ()
    assert decision.merged_fields == {}
    assert decision.mode == "shadow"


def test_near_duplicate_is_update_or_supersede_with_merged_proposal(conn):
    near = "然后判断 X509 校验差异是否真的是漏洞（已在任务中复现）。"
    _insert(conn, "L-1", content=CONTENT + near, title="OpenSSL X509 差异",
            repo="repo-a", tags=["openssl"])

    decision = lesson_consolidation.plan_one(
        conn,
        _candidate(
            content="先核对 OpenSSL 版本与编译选项，" + near + "补充说明。",
            title="OpenSSL X509 差异（补充）", repo="repo-a",
            tags=["x509"]))

    assert decision.action in ("update", "supersede")
    assert decision.score >= config.LESSON_CONSOLIDATION_AUTO_MERGE_SCORE
    assert "L-1" in decision.candidate_ids
    assert decision.supersede_ids == ()
    # Deterministic merge proposal: tags are unioned and provenance is kept.
    assert decision.merged_fields["tags"] == ["openssl", "x509"]
    assert decision.merged_fields["sources"]["content"] == "new"
    assert set(decision.merged_fields["fields"]) == set(FIELDS)


def test_partial_overlap_is_needs_review(conn):
    # Same scenario/lesson text and a long shared body, but the applicability
    # and observation disagree: close enough to be related, too different to
    # merge automatically. The mid-band score must route to review.
    long_content = (
        CONTENT + " 这一步需要在任务开始前完成，并保留复现记录作为证据，"
        "避免把环境差异误判为漏洞。")
    shared = {
        **FIELDS,
        "use_when": "JWT 算法校验任务",
        "applicability": "JWT 校验",
        "observation": "未校验算法白名单",
    }
    _insert(conn, "L-1", content=long_content, title="OpenSSL X509 差异",
            repo="repo-a", fields=shared)
    different = {
        **FIELDS,
        "use_when": "数据库迁移评审任务",
        "applicability": "schema 变更",
        "observation": "迁移脚本缺少回滚步骤",
    }

    decision = lesson_consolidation.plan_one(
        conn,
        _candidate(content=long_content, title="OpenSSL X509 差异",
                   repo="repo-a", fields=different))

    assert config.LESSON_CONSOLIDATION_AMBIGUOUS_SCORE <= decision.score < \
        config.LESSON_CONSOLIDATION_AUTO_MERGE_SCORE
    assert decision.action == "needs_review"
    assert decision.candidate_ids == ("L-1",)
    assert decision.merged_fields == {}


def test_unrelated_lesson_is_new(conn):
    _insert(conn, "L-1", content="数据库迁移必须先备份再执行回滚脚本。",
            title="数据库迁移回滚", repo="repo-a",
            fields={**FIELDS, "use_when": "数据库迁移",
                    "applicability": "schema 变更",
                    "observation": "缺少回滚脚本",
                    "lesson": "迁移前先备份"})

    decision = lesson_consolidation.plan_one(
        conn, _candidate(content=CONTENT, title="OpenSSL X509 差异",
                         repo="repo-a"))

    assert decision.action == "new"
    assert decision.score < config.LESSON_CONSOLIDATION_AMBIGUOUS_SCORE
    assert decision.candidate_ids == ()
    assert decision.supersede_ids == ()
    assert decision.merged_fields == {}


def test_shadow_mode_audits_each_decision_and_never_writes_lessons(conn):
    _insert(conn, "L-1", content=CONTENT, repo="repo-a")
    before = [
        tuple(row) for row in conn.execute(
            "SELECT id, content, status, lifecycle, superseded_by, fingerprint "
            "FROM lessons ORDER BY id")
    ]

    decision = lesson_consolidation.plan_one(
        conn, _candidate(content=CONTENT, repo="repo-a"))

    after = [
        tuple(row) for row in conn.execute(
            "SELECT id, content, status, lifecycle, superseded_by, fingerprint "
            "FROM lessons ORDER BY id")
    ]
    assert after == before

    rows = conn.execute(
        "SELECT action, payload_json FROM audit WHERE action='lesson.consolidation'"
    ).fetchall()
    assert len(rows) == 1
    payload = json.loads(rows[0]["payload_json"])
    assert payload["decision"] == decision.action == "duplicate"
    assert payload["planned_action"] == decision.action
    assert payload["score"] == decision.score
    assert payload["candidate_ids"] == list(decision.candidate_ids)
    assert payload["mode"] == "shadow"
    # The audit row is mirrored into the append-only event ledger.
    assert conn.execute(
        "SELECT COUNT(*) FROM events "
        "WHERE event_type='audit.lesson.consolidation'").fetchone()[0] == 1


def test_enforce_mode_is_still_plan_only_until_apply_is_wired(conn):
    _insert(conn, "L-1", content=CONTENT, repo="repo-a")

    decision = lesson_consolidation.plan_one(
        conn, _candidate(content=CONTENT, repo="repo-a"), mode="enforce")

    assert decision.mode == "enforce"
    assert decision.action == "duplicate"
    assert conn.execute(
        "SELECT COUNT(*) FROM audit WHERE action='lesson.consolidation'"
    ).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM lessons").fetchone()[0] == 1


@pytest.mark.parametrize(
    "score,expected",
    [
        (0.85, "update"),
        (0.849999, "needs_review"),
        (0.60, "needs_review"),
        (0.599999, "new"),
    ],
)
def test_threshold_boundaries(conn, monkeypatch, score, expected):
    _insert(conn, "L-1", content="完全不同但可比较的经验。", repo="repo-a")
    monkeypatch.setattr(
        lesson_consolidation, "lesson_similarity", lambda _a, _b: score)

    decision = lesson_consolidation.plan_one(
        conn, _candidate(content="另一条待整合经验。", repo="repo-a"))

    assert decision.action == expected
    assert decision.score == score


def test_pool_includes_pending_and_active_but_not_archived_or_rejected(
        conn, monkeypatch):
    _insert(conn, "L-PENDING", content="待审经验一。", status="pending")
    _insert(conn, "L-ACTIVE", content="活跃经验二。", status="approved")
    _insert(conn, "L-ARCHIVED", content="归档经验三。", status="approved",
            lifecycle="archived")
    _insert(conn, "L-REJECTED", content="拒绝经验四。", status="rejected")
    monkeypatch.setattr(
        lesson_consolidation, "lesson_similarity", lambda _a, _b: 0.70)

    decision = lesson_consolidation.plan_one(
        conn, _candidate(content="新的待整合经验。", repo="repo-a"))

    assert decision.action == "needs_review"
    assert set(decision.candidate_ids) == {"L-PENDING", "L-ACTIVE"}


def test_cross_repo_similarity_is_link_suggestion_not_supersede(
        conn, monkeypatch):
    _insert(conn, "L-OTHER", content=CONTENT, repo="repo-b")
    monkeypatch.setattr(
        lesson_consolidation, "lesson_similarity", lambda _a, _b: 0.95)

    decision = lesson_consolidation.plan_one(
        conn,
        _candidate(content=CONTENT + "补充", repo="repo-a",
                   status="approved", lifecycle="active",
                   created_at="2026-12-01T00:00:00+00:00"))

    assert decision.action == "needs_review"
    assert decision.score == 0.95
    assert "L-OTHER" in decision.candidate_ids
    assert decision.supersede_ids == ()
    assert "another repo" in decision.reason


def test_same_repo_newer_live_candidate_supersedes_older_card(
        conn, monkeypatch):
    _insert(conn, "L-OLD", content="旧版经验。", repo="repo-a",
            created_at="2025-01-01T00:00:00+00:00")
    monkeypatch.setattr(
        lesson_consolidation, "lesson_similarity", lambda _a, _b: 0.90)

    decision = lesson_consolidation.plan_one(
        conn,
        _candidate(content="新版经验（更新）。", repo="repo-a",
                   status="approved", lifecycle="active",
                   created_at="2026-12-01T00:00:00+00:00"))

    assert decision.action == "supersede"
    assert decision.supersede_ids == ("L-OLD",)
    assert "L-OLD" in decision.candidate_ids
    assert decision.merged_fields["sources"]["content"] == "new"


def test_plan_pool_scans_pending_and_active_only_and_audits_each(conn):
    _insert(conn, "L-PENDING", content="待审经验一。", status="pending")
    _insert(conn, "L-ACTIVE", content="活跃经验二。", status="approved")
    _insert(conn, "L-ARCHIVED", content="归档经验三。", status="approved",
            lifecycle="archived")
    _insert(conn, "L-REJECTED", content="拒绝经验四。", status="rejected")

    decisions = lesson_consolidation.plan_pool(conn, None)

    assert len(decisions) == 2
    assert {item.mode for item in decisions} == {"shadow"}
    assert all(item.action in lesson_consolidation.ACTIONS for item in decisions)
    audits = conn.execute(
        "SELECT COUNT(*) FROM audit WHERE action='lesson.consolidation'"
    ).fetchone()[0]
    assert audits == len(decisions)


def test_plan_pool_scope_limits_the_repo(conn):
    _insert(conn, "L-A", content="仓库 A 经验。", repo="repo-a",
            status="pending")
    _insert(conn, "L-B", content="仓库 B 经验。", repo="repo-b",
            status="pending")

    decisions = lesson_consolidation.plan_pool(conn, "repo-a")

    assert len(decisions) == 1
