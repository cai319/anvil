"""Ticket #326 (L6): bounded pool consolidation job + dry-run report.

The hourly pool seam is ``consolidate_pool`` (bounded, repo-rotating) and the
review seam is ``dry_run_report`` (read-only, zero writes). These tests drive
both through their public interface:

* shadow mode audits the planned decisions and never touches ``lessons``;
* enforce mode applies the same decisions intake would apply (update /
  supersede / needs_review) and auto-approves complete ``new`` pending cards;
* the scan is bounded by ``LESSON_CONSOLIDATION_POOL_LIMIT`` and rotates repos
  through the persisted settings cursor;
* the dry-run report groups decisions per repo and writes nothing at all.

The similarity value is pinned through the documented ``lesson_similarity``
seam so the actions are deterministic.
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


def _lessons(conn) -> list[dict]:
    return [dict(row) for row in conn.execute(
        "SELECT id, status, lifecycle, content, title, tldr, fields_json, "
        "tags_json, superseded_by FROM lessons ORDER BY id")]


def _audit(conn) -> list[dict]:
    return [
        json.loads(row["payload_json"])
        for row in conn.execute(
            "SELECT payload_json FROM audit "
            "WHERE action='lesson.consolidation' ORDER BY rowid")
    ]


def _settings(conn) -> list[tuple]:
    return [tuple(row) for row in conn.execute(
        "SELECT key, value FROM settings ORDER BY key")]


def _candidate(conn, lid) -> dict:
    lesson = memory.get_lesson(conn, lid)
    assert lesson is not None
    return lesson


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_MODE", "shadow")
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_AUTO_APPROVE", True)
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_POOL_LIMIT", 200)
    c = db.connect(str(tmp_path / "pool.db"))
    yield c
    c.close()


def _same_repo_score(monkeypatch, repo="repo-a", score=0.90):
    monkeypatch.setattr(
        lesson_consolidation, "lesson_similarity",
        lambda a, b: score if a.get("repo") == repo == b.get("repo") else 0.0)


# -- rotate / bound --------------------------------------------------------


def test_candidates_are_bounded_by_the_configured_limit(conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_POOL_LIMIT", 2)
    for idx, repo in enumerate(("repo-a", "repo-b", "repo-c")):
        _insert(conn, f"L-{idx}", content=f"{DISTINCT}{idx}。", repo=repo,
                status="pending")

    result = lesson_consolidation.consolidate_pool(conn)

    assert result["scanned"] == 2
    assert result["mode"] == "shadow"
    assert len(_audit(conn)) == 2


def test_scan_rotates_repos_through_the_settings_cursor(conn):
    _insert(conn, "L-A", content=f"{DISTINCT}A。", repo="repo-a",
            status="pending")
    _insert(conn, "L-B", content=f"{DISTINCT}B。", repo="repo-b",
            status="pending")

    first = lesson_consolidation.consolidate_pool(conn, limit=1)
    assert first["scanned"] == 1
    assert [row["repo"] for row in _audit(conn)] == ["repo-a"]
    cursor = conn.execute(
        "SELECT value FROM settings WHERE key=?",
        (lesson_consolidation.POOL_CURSOR_KEY,)).fetchone()
    assert cursor is not None
    assert json.loads(cursor["value"])["repo"] == "repo-a"

    second = lesson_consolidation.consolidate_pool(conn, limit=1)
    assert second["scanned"] == 1
    assert [row["repo"] for row in _audit(conn)] == ["repo-a", "repo-b"]


def test_wrap_around_scan_does_not_duplicate_candidates(conn):
    _insert(conn, "L-A", content=f"{DISTINCT}A。", repo="repo-a",
            status="pending")
    _insert(conn, "L-B", content=f"{DISTINCT}B。", repo="repo-b",
            status="pending")
    lesson_consolidation.consolidate_pool(conn, limit=1)  # cursor after L-A
    before = len(_audit(conn))

    result = lesson_consolidation.consolidate_pool(conn, limit=10)  # wraps

    assert result["scanned"] == 2
    # L-A was already audited on the previous pass and is unchanged; L-B is new.
    assert result["audited"] == 1
    assert result["skipped"] == 1
    audits = _audit(conn)
    assert len(audits) == before + 1
    lesson_ids = [row["lesson_id"] for row in audits]
    assert lesson_ids.count("L-A") == 1
    assert lesson_ids.count("L-B") == 1


# -- shadow ----------------------------------------------------------------


def test_shadow_pool_audits_decisions_but_never_writes_lessons(
        conn, monkeypatch):
    _same_repo_score(monkeypatch)
    _insert(conn, "L-1", content=CONTENT, approved_at="2025-01-01T00:00:00")
    _insert(conn, "L-2", content=NEAR, status="pending")
    before = _lessons(conn)

    result = lesson_consolidation.consolidate_pool(conn)

    assert result["mode"] == "shadow"
    assert result["scanned"] == 2
    assert _lessons(conn) == before
    decisions = [row["decision"] for row in _audit(conn)]
    assert "update" in decisions or "supersede" in decisions
    assert all(row["mode"] == "shadow" for row in _audit(conn))


# -- enforce ---------------------------------------------------------------


def test_enforce_pool_applies_the_same_decision_as_intake(conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_MODE", "enforce")
    _same_repo_score(monkeypatch)
    _insert(conn, "L-1", content=CONTENT, approved_at="2025-01-01T00:00:00")
    _insert(conn, "L-2", content=NEAR, status="pending")

    expected = lesson_consolidation.plan_one(
        conn, _candidate(conn, "L-2"), mode="enforce")

    lesson_consolidation.consolidate_pool(conn)

    rows = {row["lesson_id"]: row for row in _audit(conn)}
    assert rows["L-2"]["decision"] == expected.action
    assert rows["L-2"]["candidate_ids"] == list(expected.candidate_ids)
    assert rows["L-2"]["outcome"] == "updated"
    retired = conn.execute(
        "SELECT lifecycle, superseded_by FROM lessons WHERE id='L-2'").fetchone()
    assert retired["lifecycle"] == "superseded"
    assert retired["superseded_by"] == "L-1"


def test_enforce_pool_auto_approves_a_complete_new_pending_card(
        conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_MODE", "enforce")
    _insert(conn, "L-NEW", content=DISTINCT, status="pending")

    lesson_consolidation.consolidate_pool(conn)

    row = conn.execute(
        "SELECT status, lifecycle FROM lessons WHERE id='L-NEW'").fetchone()
    assert row["status"] == "approved"
    assert row["lifecycle"] == "active"
    assert _audit(conn)[-1]["outcome"] == "auto_approved"


def test_enforce_pool_skips_noop_audits_for_approved_unrelated_cards(
        conn, monkeypatch):
    """Hourly re-scans of unchanged approved cards must not write noop audits."""
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_MODE", "enforce")
    monkeypatch.setattr(
        lesson_consolidation, "lesson_similarity", lambda _a, _b: 0.0)
    _insert(conn, "L-A", content=CONTENT, status="approved")
    _insert(conn, "L-B", content=DISTINCT, status="approved")
    before = len(_audit(conn))

    result = lesson_consolidation.consolidate_pool(conn)

    assert result["scanned"] == 2
    assert result["audited"] == 0
    assert len(_audit(conn)) == before


def test_enforce_pool_routes_ambiguous_matches_to_one_exception_queue(
        conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_MODE", "enforce")
    _same_repo_score(monkeypatch, score=0.70)
    _insert(conn, "L-1", content=CONTENT, approved_at="2025-01-01T00:00:00")
    _insert(conn, "L-2", content=NEAR, status="pending")

    lesson_consolidation.consolidate_pool(conn)

    outcomes = [row["outcome"] for row in _audit(conn)]
    assert "needs_review" in outcomes
    todos = conn.execute(
        "SELECT COUNT(*) FROM human_todos WHERE source='lesson_consolidation'"
    ).fetchone()[0]
    assert todos >= 1


def test_enforce_pool_retires_a_legacy_exact_duplicate_into_the_canonical(
        conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_MODE", "enforce")
    # Legacy rows: same exact identity but NULL dedup_key, so the unique index
    # never fired and both stayed active.
    _insert(conn, "L-1", content=CONTENT, approved_at="2025-01-01T00:00:00",
            dedup=False)
    _insert(conn, "L-2", content=CONTENT, approved_at="2025-02-01T00:00:00",
            dedup=False)

    result = lesson_consolidation.consolidate_pool(conn)

    rows = {row["id"]: row for row in conn.execute(
        "SELECT id, status, lifecycle, superseded_by, dedup_key FROM lessons")}
    active = [lid for lid, row in rows.items() if row["lifecycle"] == "active"]
    retired = [lid for lid, row in rows.items() if row["lifecycle"] == "superseded"]
    assert active == ["L-2"]  # newer card is the canonical
    assert retired == ["L-1"]
    assert rows["L-1"]["superseded_by"] == "L-2"
    assert rows["L-1"]["dedup_key"] is None
    assert result["applied"] == 1
    payload = [row for row in _audit(conn)
               if row["lesson_id"] == "L-1" and row["decision"] == "duplicate"]
    assert payload and payload[-1]["outcome"] == "deduped"
    assert payload[-1]["merged_from"] == ["L-1"]


def test_dry_run_proposes_the_legacy_duplicate_retirement(conn):
    _insert(conn, "L-1", content=CONTENT, approved_at="2025-01-01T00:00:00",
            dedup=False)
    _insert(conn, "L-2", content=CONTENT, approved_at="2025-02-01T00:00:00",
            dedup=False)
    before = _lessons(conn)

    report = lesson_consolidation.dry_run_report(conn)

    assert _lessons(conn) == before
    assert report["writes"] == 0
    clusters = report["repos"][0]["clusters"]
    duplicate = next(row for row in clusters if row["action"] == "duplicate")
    assert duplicate["retire_ids"] == ["L-1"]
    assert duplicate["merged_fields"] == {}


def test_enforce_pool_never_supersedes_across_repos(conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_MODE", "enforce")
    _same_repo_score(monkeypatch, repo="repo-a")
    _insert(conn, "L-B", content=CONTENT, repo="repo-b",
            approved_at="2025-01-01T00:00:00")
    _insert(conn, "L-A", content=NEAR, repo="repo-b", status="pending")

    lesson_consolidation.consolidate_pool(conn)

    superseded = conn.execute(
        "SELECT COUNT(*) FROM lessons WHERE lifecycle='superseded'").fetchone()[0]
    assert superseded == 0


# -- dry run ---------------------------------------------------------------


def test_dry_run_report_groups_clusters_per_repo_without_writing(
        conn, monkeypatch):
    monkeypatch.setattr(lesson_consolidation, "lesson_similarity",
                        lambda a, b: 0.90 if a.get("repo") == b.get("repo")
                        == "repo-a" else 0.0)
    _insert(conn, "L-A1", content=CONTENT, repo="repo-a",
            approved_at="2025-01-01T00:00:00")
    _insert(conn, "L-A2", content=NEAR, repo="repo-a", status="pending")
    _insert(conn, "L-B1", content=DISTINCT, repo="repo-b", status="pending")
    before_lessons = _lessons(conn)
    before_audit = len(_audit(conn))
    before_settings = _settings(conn)

    report = lesson_consolidation.dry_run_report(conn)

    assert report["dry_run"] is True
    assert report["writes"] == 0
    assert report["scanned"] == 3
    assert _lessons(conn) == before_lessons
    assert len(_audit(conn)) == before_audit
    assert _settings(conn) == before_settings

    repos = {item["repo"]: item for item in report["repos"]}
    assert set(repos) == {"repo-a", "repo-b"}
    repo_a_actions = {row["action"] for row in repos["repo-a"]["clusters"]}
    assert repo_a_actions & {"update", "supersede"}
    # #326: each cluster carries the merge proposal and supersede/retire ids.
    for row in repos["repo-a"]["clusters"]:
        assert "merged_fields" in row
        assert "supersede_ids" in row
        assert "retire_ids" in row
        if row["action"] in ("update", "supersede"):
            assert row["merged_fields"]
    repo_b = repos["repo-b"]["clusters"]
    assert len(repo_b) == 1
    assert repo_b[0]["action"] == "new"
    assert repo_b[0]["auto_approve"] is True
    assert repo_b[0]["candidate_id"] == "L-B1"
    assert report["totals"]["auto_approve"] == 1
