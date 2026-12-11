"""Ticket #325 (L4): apply decisions, N:1 supersede, rollback, projection.

``plan_one`` / ``plan_pool`` stay read-only; ``apply_decision`` is the thin
writer that folds a decision into the existing ``memory`` writers. These tests
drive the writer through its public seam:

* ``update`` merges the deterministic proposal into the canonical card and
  disposes of the submitted duplicate (superseded_by = canonical);
* ``supersede`` approves the canonical and supersedes 1..N same-repo cards in
  one transaction, leaving every old body untouched;
* ``undo_supersede`` reverses the supersede from the audit ``merged_from``;
* ``needs_review`` writes exactly one exception card per cluster and reopens a
  resolved card when the same cluster re-triggers;
* ``shadow`` never writes ``lessons``;
* cross-repo cards are never superseded;
* the ``lessons.md`` projection tracks the active + approved set.

The similarity value is pinned through the documented ``lesson_similarity``
seam so the action is deterministic; the merge result itself is asserted from
independent literals, not recomputed from the implementation.
"""
from __future__ import annotations

import json

import pytest

from anvil import config, db, lesson_identity
from anvil.services import human_todos as ht
from anvil.services import lesson_consolidation, memory
from anvil.services.human_todos import HumanTodoState
from anvil.util import ConflictError, now_iso
from tests.lesson_fixtures import lesson_fields

FIELDS = lesson_fields()

CONTENT = "先核对 OpenSSL 版本与编译选项，再判断 X509 校验差异是否为漏洞。"
NEW_CONTENT = "先核对发行版 OpenSSL 版本与编译选项，再判断 X509 校验差异是否为漏洞。"


def _insert(conn, lid, *, content, title="标题", tldr="摘要", repo="repo-a",
            status="approved", lifecycle="active", fields=None, tags=None,
            created_at=None, approved_at=None, dedup=True) -> None:
    fields = dict(FIELDS) if fields is None else fields
    fp = lesson_identity.fingerprint(content, fields)
    conn.execute(
        "INSERT INTO lessons (id, content, title, tldr, fields_json, tags_json, "
        "source_task, source_role, repo, status, lifecycle, lifecycle_reason, "
        "created_at, approved_at, fingerprint, dedup_key) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (lid, content, title, tldr,
         json.dumps(fields, ensure_ascii=False),
         json.dumps(tags or [], ensure_ascii=False), None, None, repo, status,
         lifecycle, None, created_at or now_iso(), approved_at,
         fp, f"{repo}:{fp}" if dedup else None),
    )
    conn.commit()


def _candidate(*, lid=None, content=NEW_CONTENT, repo="repo-a",
               status="pending", lifecycle="active", fields=None, tags=None,
               created_at=None, approved_at=None) -> dict:
    fields = dict(FIELDS) if fields is None else fields
    item = {
        "content": content,
        "title": "标题",
        "tldr": "摘要",
        "repo": repo,
        "status": status,
        "lifecycle": lifecycle,
        "fields": dict(fields),
        "tags": list(tags or []),
        "created_at": created_at,
        "approved_at": approved_at,
        "fingerprint": lesson_identity.fingerprint(content, fields),
    }
    if lid:
        item["id"] = lid
    return item


def _row(conn, lid):
    return conn.execute("SELECT * FROM lessons WHERE id=?", (lid,)).fetchone()


def _audit(conn) -> list[dict]:
    return [
        json.loads(row["payload_json"])
        for row in conn.execute(
            "SELECT payload_json FROM audit "
            "WHERE action='lesson.consolidation' ORDER BY rowid")
    ]


def _lesson_file(conn, repo="repo-a") -> str:
    path = config.REPOS_DIR / repo / ".anvil" / "shared" / "lessons.md"
    return path.read_text(encoding="utf-8") if path.exists() else ""


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_MODE", "enforce")
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_AUTO_APPROVE", True)
    c = db.connect(str(tmp_path / "apply.db"))
    yield c
    c.close()


# -- update ----------------------------------------------------------------


def test_update_merges_into_the_canonical_and_retires_the_submission(conn,
                                                                     monkeypatch):
    _insert(conn, "L-1", content=CONTENT, title="旧标题", tldr="旧摘要",
            repo="repo-a", tags=["openssl"],
            approved_at="2025-01-01T00:00:00+00:00")
    _insert(conn, "L-2", content=NEW_CONTENT, title="新标题", tldr="新摘要",
            repo="repo-a", status="pending", tags=["x509"])
    monkeypatch.setattr(
        lesson_consolidation, "lesson_similarity", lambda _a, _b: 0.90)

    candidate = _candidate(lid="L-2", tags=["x509"])
    decision = lesson_consolidation.plan_one(conn, candidate, mode="enforce")
    assert decision.action == "update"

    result = lesson_consolidation.apply_decision(
        conn, decision, candidate=candidate, commit=True)

    canonical = _row(conn, "L-1")
    retired = _row(conn, "L-2")
    # The newest body and the tag union landed on the canonical card.
    assert canonical["content"] == NEW_CONTENT
    assert json.loads(canonical["tags_json"]) == ["openssl", "x509"]
    # An approved canonical keeps its status/lifecycle (content-only update).
    assert canonical["status"] == "approved"
    assert canonical["lifecycle"] == "active"
    assert canonical["superseded_by"] is None
    # The submitted duplicate is never deleted; it points at the canonical and
    # its dedup_key is released so the identity lives on the canonical only.
    assert retired is not None
    assert retired["lifecycle"] == "superseded"
    assert retired["superseded_by"] == "L-1"
    assert retired["dedup_key"] is None
    assert result["outcome"] == "updated"
    assert result["canonical_id"] == "L-1"

    row = _audit(conn)[-1]
    assert row["decision"] == "update"
    assert row["merged_from"] == ["L-2"]
    assert row["score"] == pytest.approx(0.90)

    # Projection: exactly the canonical card is exported.
    text = _lesson_file(conn)
    assert NEW_CONTENT in text
    assert text.count("- ") == 1


def test_merged_submission_cannot_be_approved_back_to_life(conn, monkeypatch):
    _insert(conn, "L-1", content=CONTENT, title="旧标题", tldr="旧摘要",
            repo="repo-a", approved_at="2025-01-01T00:00:00+00:00")
    _insert(conn, "L-2", content=NEW_CONTENT, title="新标题", tldr="新摘要",
            repo="repo-a", status="pending")
    monkeypatch.setattr(
        lesson_consolidation, "lesson_similarity", lambda _a, _b: 0.90)

    candidate = _candidate(lid="L-2")
    decision = lesson_consolidation.plan_one(conn, candidate, mode="enforce")
    lesson_consolidation.apply_decision(
        conn, decision, candidate=candidate, commit=True)
    assert _row(conn, "L-2")["lifecycle"] == "superseded"

    with pytest.raises(ConflictError):
        memory.approve_lesson(conn, "L-2")

    retired = _row(conn, "L-2")
    assert retired["status"] == "pending"
    assert retired["lifecycle"] == "superseded"
    assert retired["superseded_by"] == "L-1"


def test_update_approves_a_pending_canonical_once_it_is_complete(conn,
                                                                monkeypatch):
    _insert(conn, "L-1", content=CONTENT, repo="repo-a", status="pending",
            tags=["openssl"])
    _insert(conn, "L-2", content=NEW_CONTENT, repo="repo-a", status="pending",
            tags=["x509"])
    monkeypatch.setattr(
        lesson_consolidation, "lesson_similarity", lambda _a, _b: 0.90)

    candidate = _candidate(lid="L-2", tags=["x509"])
    decision = lesson_consolidation.plan_one(conn, candidate, mode="enforce")
    assert decision.action == "update"

    lesson_consolidation.apply_decision(
        conn, decision, candidate=candidate, commit=True)

    canonical = _row(conn, "L-1")
    assert canonical["status"] == "approved"
    assert canonical["lifecycle"] == "active"
    assert canonical["approved_at"]


# -- supersede (N:1) -------------------------------------------------------


def _supersede_decision(canonical="L-NEW", olds=("L-OLD1", "L-OLD2")):
    return lesson_consolidation.ConsolidationDecision(
        action="supersede",
        candidate_ids=(canonical,),
        supersede_ids=tuple(olds),
        score=0.93,
        reason="candidate is the stronger/newer similar lesson",
        merged_fields={"tags": ["openssl"]},
        mode="enforce",
    )


def test_supersede_links_every_old_card_to_the_canonical_in_one_go(conn):
    _insert(conn, "L-NEW", content=NEW_CONTENT, repo="repo-a")
    _insert(conn, "L-OLD1", content=CONTENT, repo="repo-a",
            tags=["legacy"])
    _insert(conn, "L-OLD2", content=CONTENT + "（旧补充）", repo="repo-a")

    result = lesson_consolidation.apply_decision(
        conn, _supersede_decision(), candidate=_candidate(lid="L-NEW"),
        commit=True)

    for lid in ("L-OLD1", "L-OLD2"):
        row = _row(conn, lid)
        assert row["lifecycle"] == "superseded"
        assert row["superseded_by"] == "L-NEW"
        # Old bodies are never rewritten by a supersede.
        assert row["content"].startswith(CONTENT)
    canonical = _row(conn, "L-NEW")
    assert canonical["lifecycle"] == "active"
    assert canonical["status"] == "approved"
    assert result["superseded_ids"] == ["L-OLD1", "L-OLD2"]

    payload = _audit(conn)[-1]
    assert payload["decision"] == "supersede"
    assert payload["merged_from"] == ["L-OLD1", "L-OLD2"]
    assert payload["score"] == pytest.approx(0.93)

    text = _lesson_file(conn)
    assert NEW_CONTENT in text
    assert CONTENT not in text
    assert text.count("- ") == 1


def test_supersede_releases_the_old_dedup_key_for_resubmission(conn,
                                                               monkeypatch):
    _insert(conn, "L-NEW", content=NEW_CONTENT, repo="repo-a")
    _insert(conn, "L-OLD1", content=CONTENT, repo="repo-a")
    lesson_consolidation.apply_decision(
        conn, _supersede_decision(olds=("L-OLD1",)),
        candidate=_candidate(lid="L-NEW"), commit=True)
    assert _row(conn, "L-OLD1")["dedup_key"] is None

    # Re-submitting the superseded body must create a fresh row instead of
    # colliding with the retired card's unique key or silently returning it.
    monkeypatch.setattr(
        lesson_consolidation, "lesson_similarity", lambda _a, _b: 0.0)
    created = memory.create_lesson(
        conn, CONTENT, [], repo="repo-a", title="重新提交",
        tldr="同样的结论再次提交", fields=FIELDS)

    assert created.get("deduped") is not True
    assert created["id"] != "L-OLD1"
    assert _row(conn, "L-OLD1")["lifecycle"] == "superseded"


def test_supersede_never_touches_a_cross_repo_card(conn):
    _insert(conn, "L-NEW", content=NEW_CONTENT, repo="repo-a")
    _insert(conn, "L-FAR", content=CONTENT, repo="repo-b")

    decision = lesson_consolidation.ConsolidationDecision(
        action="supersede", candidate_ids=("L-NEW",),
        supersede_ids=("L-FAR",), score=0.95, mode="enforce")

    result = lesson_consolidation.apply_decision(
        conn, decision, candidate=_candidate(lid="L-NEW"), commit=True)

    row = _row(conn, "L-FAR")
    assert row["lifecycle"] == "active"
    assert row["superseded_by"] is None
    assert result["superseded_ids"] == []


# -- rollback --------------------------------------------------------------


def test_undo_supersede_restores_old_cards_and_retires_the_canonical(conn):
    _insert(conn, "L-NEW", content=NEW_CONTENT, repo="repo-a")
    _insert(conn, "L-OLD1", content=CONTENT, repo="repo-a")
    _insert(conn, "L-OLD2", content=CONTENT + "（旧补充）", repo="repo-a")
    lesson_consolidation.apply_decision(
        conn, _supersede_decision(), candidate=_candidate(lid="L-NEW"),
        commit=True)

    result = lesson_consolidation.undo_supersede(conn, "L-NEW", by="human")

    assert sorted(result["restored_ids"]) == ["L-OLD1", "L-OLD2"]
    for lid in ("L-OLD1", "L-OLD2"):
        row = _row(conn, lid)
        assert row["lifecycle"] == "active"
        assert row["superseded_by"] is None
    canonical = _row(conn, "L-NEW")
    assert canonical["lifecycle"] == "superseded"
    assert canonical["lifecycle_reason"] == "consolidation_rolled_back"

    text = _lesson_file(conn)
    assert CONTENT in text
    assert NEW_CONTENT not in text

    assert _audit(conn)[-1]["outcome"] == "rolled_back"


def test_undo_supersede_is_idempotent_for_already_rolled_back_merges(conn):
    _insert(conn, "L-NEW", content=NEW_CONTENT, repo="repo-a")
    _insert(conn, "L-OLD1", content=CONTENT, repo="repo-a")
    lesson_consolidation.apply_decision(
        conn, _supersede_decision(olds=("L-OLD1",)),
        candidate=_candidate(lid="L-NEW"), commit=True)

    first = lesson_consolidation.undo_supersede(conn, "L-NEW", by="human")
    second = lesson_consolidation.undo_supersede(conn, "L-NEW", by="human")

    assert first["restored_ids"] == ["L-OLD1"]
    assert second["restored_ids"] == []
    assert _row(conn, "L-OLD1")["lifecycle"] == "active"


def test_undo_supersede_rejects_a_supersede_outside_the_revert_window(conn):
    _insert(conn, "L-NEW", content=NEW_CONTENT, repo="repo-a")
    _insert(conn, "L-OLD1", content=CONTENT, repo="repo-a")
    lesson_consolidation.apply_decision(
        conn, _supersede_decision(olds=("L-OLD1",)),
        candidate=_candidate(lid="L-NEW"), commit=True)

    with pytest.raises(ConflictError):
        lesson_consolidation.undo_supersede(
            conn, "L-NEW", now="2030-01-01T00:00:00+00:00")

    assert _row(conn, "L-OLD1")["lifecycle"] == "superseded"
    assert _row(conn, "L-NEW")["lifecycle"] == "active"


# -- needs_review ----------------------------------------------------------


def test_needs_review_writes_one_todo_per_cluster_and_reopens_it(conn):
    _insert(conn, "L-1", content=CONTENT, repo="repo-a", status="pending")
    decision = lesson_consolidation.ConsolidationDecision(
        action="needs_review", candidate_ids=("L-1",), score=0.72,
        reason="ambiguous similarity", mode="enforce")
    candidate = _candidate(lid="L-NEW")

    first = lesson_consolidation.apply_decision(
        conn, decision, candidate=candidate, commit=True)
    assert first["outcome"] == "needs_review"
    todos = conn.execute("SELECT COUNT(*) FROM human_todos").fetchone()[0]
    assert todos == 1
    todo = ht.get(conn, first["todo_id"])
    assert todo.state is HumanTodoState.OPEN
    assert todo.context["cluster_id"] == first["cluster_id"]
    assert tuple(todo.context["candidate_ids"]) == ("L-1",)

    # The human resolves the exception; a later re-trigger reopens the same key.
    lesson_consolidation.resolve_review_todo(conn, first["cluster_id"])
    conn.commit()
    assert ht.get(conn, first["todo_id"]).state is HumanTodoState.RESOLVED

    second = lesson_consolidation.apply_decision(
        conn, decision, candidate=candidate, commit=True)
    assert second["cluster_id"] == first["cluster_id"]
    assert second["todo_id"] == first["todo_id"]
    refreshed = ht.get(conn, first["todo_id"])
    assert refreshed.state is HumanTodoState.OPEN
    assert conn.execute("SELECT COUNT(*) FROM human_todos").fetchone()[0] == 1


# -- shadow ----------------------------------------------------------------


def test_shadow_apply_never_writes_lessons(conn, monkeypatch):
    _insert(conn, "L-1", content=CONTENT, repo="repo-a")
    _insert(conn, "L-2", content=NEW_CONTENT, repo="repo-a", status="pending")
    decision = lesson_consolidation.ConsolidationDecision(
        action="update", candidate_ids=("L-1",), score=0.9,
        merged_fields={"content": NEW_CONTENT}, mode="shadow")

    before = [tuple(r) for r in conn.execute(
        "SELECT id, content, status, lifecycle, superseded_by, dedup_key "
        "FROM lessons ORDER BY id")]
    result = lesson_consolidation.apply_decision(
        conn, decision, candidate=_candidate(lid="L-2"), commit=True)
    after = [tuple(r) for r in conn.execute(
        "SELECT id, content, status, lifecycle, superseded_by, dedup_key "
        "FROM lessons ORDER BY id")]

    assert after == before
    assert result["outcome"] == "shadow"
    payload = _audit(conn)[-1]
    assert payload["decision"] == "update"
    assert payload["mode"] == "shadow"
    assert payload["outcome"] == "shadow"


# -- intake wiring ---------------------------------------------------------


def test_enforce_intake_folds_a_near_duplicate_into_the_canonical(
        conn, monkeypatch):
    _insert(conn, "L-1", content=CONTENT, repo="repo-a", tags=["openssl"],
            approved_at="2025-01-01T00:00:00+00:00")
    monkeypatch.setattr(
        lesson_consolidation, "lesson_similarity", lambda _a, _b: 0.90)

    created = memory.create_lesson(
        conn, NEW_CONTENT, ["x509"], repo="repo-a", title="新标题",
        tldr="新摘要", fields=FIELDS)

    canonical = _row(conn, "L-1")
    assert canonical["content"] == NEW_CONTENT
    assert json.loads(canonical["tags_json"]) == ["openssl", "x509"]
    assert created["id"] != "L-1"
    assert _row(conn, created["id"])["lifecycle"] == "superseded"
    assert _row(conn, created["id"])["superseded_by"] == "L-1"
    active = conn.execute(
        "SELECT COUNT(*) FROM lessons WHERE status='approved' "
        "AND lifecycle='active'").fetchone()[0]
    assert active == 1
    assert _audit(conn)[-1]["decision"] == "update"


def test_enforce_intake_reopened_needs_review_stays_pending(conn, monkeypatch):
    _insert(conn, "L-1", content=CONTENT, repo="repo-a", status="pending")
    monkeypatch.setattr(
        lesson_consolidation, "lesson_similarity", lambda _a, _b: 0.70)

    created = memory.create_lesson(
        conn, NEW_CONTENT, [], repo="repo-a", title="新标题",
        tldr="新摘要", fields=FIELDS)

    assert created["status"] == "pending"
    assert created["lifecycle"] == "active"
    assert conn.execute("SELECT COUNT(*) FROM human_todos").fetchone()[0] == 1
    assert _audit(conn)[-1]["outcome"] == "needs_review"
