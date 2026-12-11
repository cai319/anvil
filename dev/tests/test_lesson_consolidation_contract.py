"""Ticket #327 (L7): backlog consolidation acceptance contract.

This suite pins the ten invariants from the parent consolidation spec (#320) at
the public seams: ``memory.create_lesson`` (intake), ``plan_one`` /
``apply_decision`` (one card), ``consolidate_pool`` (backlog pass),
``undo_supersede`` (rollback) and the ``lessons.md`` projection. Synthetic
similarity is injected through the documented ``lesson_similarity`` seam so the
action is deterministic; every expected value is an independent literal.

1. exact duplicate -> ``duplicate``, no new approved row;
2. near duplicate -> ``update``/``supersede``, old row retained,
   ``superseded_by`` points at the canonical;
3. ambiguous -> exactly one ``lesson_consolidation`` exception card;
4. quality-complete unambiguous new card -> auto approved;
5. quality-incomplete -> completion, never auto-approved before ready;
6. cross-repo match is never auto-superseded;
7. shadow mode writes nothing but audits every decision;
8. fail-open keeps a pending card when consolidation raises;
9. ``undo_supersede`` restores old cards without rewriting their content;
10. ``lessons.md`` projection equals the active approved set.
"""
from __future__ import annotations

import json

import pytest

from anvil import config, db, lesson_identity
from anvil.services import human_todos, lesson_consolidation, memory
from anvil.util import now_iso
from tests.lesson_fixtures import lesson_fields

FIELDS = lesson_fields()

CONTENT = "先核对 OpenSSL 版本与编译选项，再判断 X509 校验差异是否为漏洞。"
NEAR = "先核对发行版 OpenSSL 版本与编译选项，再判断 X509 校验差异是否为漏洞。"
DISTINCT = "发布前演练数据库迁移脚本的回滚步骤，确认可以安全恢复。"
DISTINCT_2 = "评审前先复算证据哈希，确认交付件与结论一一对应。"


def _insert(conn, lid, *, content, title="标题", tldr="摘要", repo="repo-a",
            status="approved", lifecycle="active", fields=None, tags=None,
            created_at=None, approved_at=None, superseded_by=None) -> None:
    fields = dict(FIELDS) if fields is None else fields
    fp = lesson_identity.fingerprint(content, fields)
    conn.execute(
        "INSERT INTO lessons (id, content, title, tldr, fields_json, tags_json, "
        "source_task, source_role, repo, status, lifecycle, created_at, "
        "approved_at, superseded_by, fingerprint, dedup_key) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (lid, content, title, tldr,
         json.dumps(fields, ensure_ascii=False),
         json.dumps(tags or [], ensure_ascii=False), None, None, repo, status,
         lifecycle, created_at or now_iso(), approved_at, superseded_by, fp,
         f"{repo}:{fp}"),
    )
    conn.commit()


def _row(conn, lid):
    return conn.execute("SELECT * FROM lessons WHERE id=?", (lid,)).fetchone()


def _audit(conn) -> list[dict]:
    return [
        json.loads(row["payload_json"])
        for row in conn.execute(
            "SELECT payload_json FROM audit "
            "WHERE action='lesson.consolidation' ORDER BY rowid")
    ]


def _lessons(conn) -> list[tuple]:
    return [tuple(row) for row in conn.execute(
        "SELECT * FROM lessons ORDER BY id")]


def _pin_similarity(monkeypatch, score: float, *, repo: str = "repo-a") -> None:
    monkeypatch.setattr(
        lesson_consolidation, "lesson_similarity",
        lambda a, b: score if a.get("repo") == repo == b.get("repo") else 0.0)


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_MODE", "enforce")
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_AUTO_APPROVE", True)
    c = db.connect(str(tmp_path / "contract.db"))
    yield c
    c.close()


# -- 1. exact duplicate ----------------------------------------------------


def test_exact_duplicate_adds_no_new_approved_row(conn):
    _insert(conn, "L-1", content=CONTENT, repo="repo-a",
            approved_at="2025-01-01T00:00:00+00:00")

    created = memory.create_lesson(
        conn, CONTENT, [], repo="repo-a", title="重复提交",
        tldr="同一结论", fields=FIELDS)

    assert created["id"] == "L-1"
    assert created["deduped"] is True
    rows = conn.execute(
        "SELECT COUNT(*) FROM lessons WHERE status='approved' "
        "AND lifecycle='active'").fetchone()[0]
    assert rows == 1
    assert conn.execute("SELECT COUNT(*) FROM lessons").fetchone()[0] == 1
    assert _audit(conn)[-1]["decision"] == "duplicate"


# -- 2. near duplicate -----------------------------------------------------


def test_near_duplicate_is_superseded_and_old_row_points_at_canonical(
        conn, monkeypatch):
    _pin_similarity(monkeypatch, 0.92)
    _insert(conn, "L-OLD", content=CONTENT, repo="repo-a",
            approved_at="2025-01-01T00:00:00+00:00")
    _insert(conn, "L-NEW", content=NEAR, repo="repo-a",
            approved_at="2025-02-01T00:00:00+00:00")
    candidate = memory.get_lesson(conn, "L-NEW")

    decision = lesson_consolidation.plan_one(conn, candidate, mode="enforce")
    assert decision.action == "supersede"

    lesson_consolidation.apply_decision(
        conn, decision, candidate=candidate, commit=True)

    old = _row(conn, "L-OLD")
    assert old is not None  # never physically deleted
    assert old["lifecycle"] == "superseded"
    assert old["superseded_by"] == "L-NEW"
    assert old["content"] == CONTENT  # body untouched by a supersede
    new = _row(conn, "L-NEW")
    assert new["status"] == "approved"
    assert new["lifecycle"] == "active"
    assert conn.execute("SELECT COUNT(*) FROM lessons").fetchone()[0] == 2


# -- 3. ambiguous ----------------------------------------------------------


def test_ambiguous_match_creates_exactly_one_exception_card(conn, monkeypatch):
    _pin_similarity(monkeypatch, 0.70)
    _insert(conn, "L-OLD", content=CONTENT, repo="repo-a",
            approved_at="2025-01-01T00:00:00+00:00")
    _insert(conn, "L-NEW", content=NEAR, repo="repo-a", status="pending")
    candidate = memory.get_lesson(conn, "L-NEW")

    decision = lesson_consolidation.plan_one(conn, candidate, mode="enforce")
    assert decision.action == "needs_review"

    lesson_consolidation.apply_decision(
        conn, decision, candidate=candidate, commit=True)
    lesson_consolidation.apply_decision(
        conn, decision, candidate=candidate, commit=True)

    cards = conn.execute(
        "SELECT COUNT(*) FROM human_todos "
        "WHERE source='lesson_consolidation'").fetchone()[0]
    assert cards == 1


def test_ambiguous_submission_produces_only_the_exception_card(conn,
                                                               monkeypatch):
    _pin_similarity(monkeypatch, 0.70)
    _insert(conn, "L-OLD", content=CONTENT, repo="repo-a",
            approved_at="2025-01-01T00:00:00+00:00")

    created = memory.create_lesson(
        conn, NEAR, [], repo="repo-a", title="歧义提交", tldr="需要人工确认",
        fields=FIELDS)
    assert created["status"] == "pending"
    assert _row(conn, created["id"])["consolidation_state"] == "needs_review"

    # The scheduled sync materializes the swept generic lesson source. The
    # consolidation-managed submission must not add a second card on top of its
    # exception card.
    human_todos.sync(conn)
    generic = conn.execute(
        "SELECT COUNT(*) FROM human_todos WHERE source='lesson' AND state=?",
        (human_todos.HumanTodoState.OPEN.value,)).fetchone()[0]
    exceptions = conn.execute(
        "SELECT COUNT(*) FROM human_todos "
        "WHERE source='lesson_consolidation' AND state=?",
        (human_todos.HumanTodoState.OPEN.value,)).fetchone()[0]
    assert generic == 0
    assert exceptions == 1


# -- 4. quality-complete new -----------------------------------------------


def test_quality_complete_unambiguous_new_card_is_auto_approved(conn):
    created = memory.create_lesson(
        conn, DISTINCT, ["release"], repo="repo-a", title="迁移前演练回滚",
        tldr="发布前验证回滚可用", fields=FIELDS)

    row = _row(conn, created["id"])
    assert row["status"] == "approved"
    assert row["lifecycle"] == "active"
    assert row["approved_at"]
    assert _audit(conn)[-1]["outcome"] == "auto_approved"


# -- 5. quality-incomplete -------------------------------------------------


def test_quality_incomplete_card_enters_completion_not_auto_approved(conn):
    incomplete = lesson_fields(evidence="")
    created = memory.create_lesson(
        conn, DISTINCT_2, [], repo="repo-a", title="证据缺失的新卡",
        tldr="先保持待补全", fields=incomplete)

    row = _row(conn, created["id"])
    assert row["status"] == "pending"  # not approved before it is ready
    assert created["submission_errors"]  # completion queue still owes evidence
    outcomes = [item["outcome"] for item in _audit(conn)]
    assert "needs_completion" in outcomes
    assert "auto_approved" not in outcomes


# -- 6. cross-repo ---------------------------------------------------------


def test_cross_repo_match_is_never_auto_superseded(conn, monkeypatch):
    # Any pair is "similar": the repo boundary alone must block an auto-supersede.
    monkeypatch.setattr(
        lesson_consolidation, "lesson_similarity", lambda _a, _b: 0.95)
    _insert(conn, "L-FAR", content=CONTENT, repo="repo-b",
            approved_at="2025-01-01T00:00:00+00:00")

    created = memory.create_lesson(
        conn, NEAR, [], repo="repo-a", title="同结论跨仓提交",
        tldr="只做链接建议", fields=FIELDS)

    far = _row(conn, "L-FAR")
    assert far["lifecycle"] == "active"
    assert far["superseded_by"] is None
    assert _row(conn, created["id"])["status"] == "pending"
    assert _audit(conn)[-1]["decision"] == "needs_review"
    assert conn.execute(
        "SELECT COUNT(*) FROM lessons WHERE lifecycle='superseded'"
    ).fetchone()[0] == 0


# -- 7. shadow -------------------------------------------------------------


def test_shadow_mode_writes_nothing_but_audits_the_decisions(
        conn, monkeypatch):
    _pin_similarity(monkeypatch, 0.92)
    _insert(conn, "L-1", content=CONTENT, repo="repo-a",
            approved_at="2025-01-01T00:00:00+00:00")
    _insert(conn, "L-2", content=NEAR, repo="repo-a", status="pending")
    before = _lessons(conn)

    result = lesson_consolidation.consolidate_pool(conn, mode="shadow")

    assert result["mode"] == "shadow"
    assert result["scanned"] == 2
    assert _lessons(conn) == before  # zero lesson writes in shadow mode
    decisions = {item["decision"] for item in _audit(conn)}
    assert decisions & {"update", "supersede"}
    assert all(item["mode"] == "shadow" for item in _audit(conn))


# -- 8. fail-open ----------------------------------------------------------


def test_fail_open_still_creates_a_pending_card(conn, monkeypatch):
    def explode(*_args, **_kwargs):
        raise RuntimeError("consolidation backend unavailable")

    monkeypatch.setattr(lesson_consolidation, "plan_one", explode)

    created = memory.create_lesson(
        conn, DISTINCT, [], repo="repo-a", title="整合失败仍保留",
        tldr="提交不丢失", fields=FIELDS)

    row = _row(conn, created["id"])
    assert row["status"] == "pending"
    assert row["lifecycle"] == "active"
    audit = _audit(conn)
    assert audit[-1]["outcome"] == "failed_open"
    assert "consolidation backend unavailable" in audit[-1]["warning"]


# -- 9. rollback -----------------------------------------------------------


def test_undo_supersede_restores_old_cards_and_keeps_their_content(
        conn, monkeypatch):
    _pin_similarity(monkeypatch, 0.92)
    _insert(conn, "L-OLD", content=CONTENT, repo="repo-a",
            approved_at="2025-01-01T00:00:00+00:00")
    _insert(conn, "L-NEW", content=NEAR, repo="repo-a",
            approved_at="2025-02-01T00:00:00+00:00")
    old_before = dict(_row(conn, "L-OLD"))

    lesson_consolidation.consolidate_pool(conn, mode="enforce")
    assert _row(conn, "L-OLD")["lifecycle"] == "superseded"

    result = lesson_consolidation.undo_supersede(conn, "L-NEW", by="human")

    assert result["restored_ids"] == ["L-OLD"]
    old = _row(conn, "L-OLD")
    assert old["lifecycle"] == "active"
    assert old["superseded_by"] is None
    assert old["content"] == old_before["content"]
    assert old["fields_json"] == old_before["fields_json"]
    assert old["title"] == old_before["title"]
    assert _row(conn, "L-NEW")["lifecycle"] == "superseded"


# -- 10. projection --------------------------------------------------------


def test_lessons_md_projection_matches_the_active_approved_set(conn):
    _insert(conn, "L-A", content=DISTINCT, repo="repo-a",
            approved_at="2025-01-01T00:00:00+00:00")
    _insert(conn, "L-B", content=DISTINCT_2, repo="repo-a",
            approved_at="2025-01-02T00:00:00+00:00")
    _insert(conn, "L-OLD", content=CONTENT, repo="repo-a",
            lifecycle="superseded", superseded_by="L-A",
            approved_at="2024-01-01T00:00:00+00:00")
    _insert(conn, "L-PENDING", content="未批准的经验正文。", repo="repo-a",
            status="pending")

    memory.rebuild_lesson_file(conn, "repo-a")

    path = config.REPOS_DIR / "repo-a" / ".anvil" / "shared" / "lessons.md"
    lines = [line for line in path.read_text(encoding="utf-8").splitlines()
             if line.startswith("- ")]
    exported = {line[2:] for line in lines}
    assert exported == {DISTINCT, DISTINCT_2}
    assert CONTENT not in exported  # superseded cards are excluded
    assert "未批准的经验正文。" not in exported  # pending cards are excluded
