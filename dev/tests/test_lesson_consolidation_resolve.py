"""Human exception resolution: merge the cluster or keep the submission.

``resolve_cluster`` is the closed loop the inbox card calls: it applies a
human-approved N:1 merge, retires the folded cards through the lifecycle
writer, clears the ``needs_review`` marker, closes the exception todo and
writes a labeled audit row. ``keep_separate`` only releases the submission so
it returns to the normal approval flow.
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
OLD = "先核对 OpenSSL 版本与编译选项，再判断 X509 校验差异是否为漏洞。"
NEW = "先核对发行版 OpenSSL 版本与编译选项，再判断 X509 校验差异是否为漏洞。"
CLUSTER = "repo-a:C-OLD"


def _insert(conn, lid, *, content, status="approved", repo="repo-a",
            tags=None, created_at=None, approved_at=None) -> None:
    fields = dict(FIELDS)
    fp = lesson_identity.fingerprint(content, fields)
    conn.execute(
        "INSERT INTO lessons (id, content, title, tldr, fields_json, tags_json, "
        "source_task, source_role, repo, status, lifecycle, created_at, "
        "approved_at, fingerprint, dedup_key) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (lid, content, f"标题 {lid}", "摘要",
         json.dumps(fields, ensure_ascii=False),
         json.dumps(tags or [], ensure_ascii=False), None, None, repo, status,
         "active", created_at or now_iso(), approved_at, fp,
         f"{repo}:{fp}"))
    memory.refresh_lesson_tokens(conn, lid)
    conn.commit()


def _exception(conn, *, submission_id, candidate_ids, cluster=CLUSTER,
               repo="repo-a"):
    memory.set_lesson_consolidation_state(conn, submission_id, "needs_review")
    todo = lesson_consolidation.record_review_todo(
        conn, cluster_id=cluster, reason="ambiguous similarity", score=0.72,
        candidate_ids=candidate_ids, submission_id=submission_id,
        submission_title="提交标题", repo=repo)
    conn.commit()
    return todo


def _row(conn, lid):
    return conn.execute("SELECT * FROM lessons WHERE id=?", (lid,)).fetchone()


def _audit(conn) -> list[dict]:
    return [
        json.loads(row["payload_json"])
        for row in conn.execute(
            "SELECT payload_json FROM audit "
            "WHERE action='lesson.consolidation' ORDER BY rowid")
    ]


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "REPOS_DIR", tmp_path / "repos")
    c = db.connect(str(tmp_path / "resolve.db"))
    yield c
    c.close()


def test_merge_folds_the_cluster_and_closes_the_exception(conn):
    _insert(conn, "C-OLD", content=OLD, tags=["openssl"],
            approved_at="2025-01-01T00:00:00+00:00")
    _insert(conn, "S-NEW", content=NEW, status="pending", tags=["x509"])
    todo = _exception(conn, submission_id="S-NEW", candidate_ids=("C-OLD",))

    result = lesson_consolidation.resolve_cluster(conn, CLUSTER, "merge")

    assert result["resolved"] is True
    assert result["canonical_id"] == "C-OLD"
    assert result["merged_from"] == ["S-NEW"]
    canonical = _row(conn, "C-OLD")
    assert canonical["content"] == NEW
    assert json.loads(canonical["tags_json"]) == ["openssl", "x509"]
    retired = _row(conn, "S-NEW")
    assert retired["lifecycle"] == "superseded"
    assert retired["superseded_by"] == "C-OLD"
    assert retired["consolidation_state"] is None
    assert ht.get(conn, todo.id).state is HumanTodoState.RESOLVED
    assert _audit(conn)[-1]["outcome"] == "review_merge"
    assert _audit(conn)[-1]["merged_from"] == ["S-NEW"]


def test_keep_separate_releases_the_submission_without_merging(conn):
    _insert(conn, "C-OLD", content=OLD)
    _insert(conn, "S-NEW", content=NEW, status="pending")
    todo = _exception(conn, submission_id="S-NEW", candidate_ids=("C-OLD",))

    result = lesson_consolidation.resolve_cluster(
        conn, CLUSTER, "keep-separate", note="not the same lesson")

    assert result["resolved"] is True
    assert result["canonical_id"] is None
    submission = _row(conn, "S-NEW")
    assert submission["status"] == "pending"
    assert submission["lifecycle"] == "active"
    assert submission["consolidation_state"] is None
    assert _row(conn, "C-OLD")["lifecycle"] == "active"
    assert ht.get(conn, todo.id).state is HumanTodoState.RESOLVED
    assert _audit(conn)[-1]["outcome"] == "review_keep_separate"


def test_resolving_an_already_closed_cluster_is_a_noop(conn):
    _insert(conn, "C-OLD", content=OLD)
    _insert(conn, "S-NEW", content=NEW, status="pending")
    _exception(conn, submission_id="S-NEW", candidate_ids=("C-OLD",))
    lesson_consolidation.resolve_cluster(conn, CLUSTER, "keep_separate")

    second = lesson_consolidation.resolve_cluster(
        conn, CLUSTER, "merge")

    assert second["resolved"] is False
    assert second["state"] == "resolved"
    assert _row(conn, "S-NEW")["lifecycle"] == "active"


def test_legacy_card_without_submission_id_infers_the_only_marker(conn):
    _insert(conn, "C-OLD", content=OLD)
    _insert(conn, "S-NEW", content=NEW, status="pending")
    memory.set_lesson_consolidation_state(conn, "S-NEW", "needs_review")
    lesson_consolidation.record_review_todo(
        conn, cluster_id=CLUSTER, reason="legacy ambiguous", score=0.72,
        candidate_ids=("C-OLD",), repo="repo-a")
    conn.commit()

    result = lesson_consolidation.resolve_cluster(
        conn, CLUSTER, "keep_separate")

    assert result["submission_id"] == "S-NEW"
    assert _row(conn, "S-NEW")["consolidation_state"] is None


def test_unknown_cluster_raises_lookup_error(conn):
    with pytest.raises(LookupError):
        lesson_consolidation.resolve_cluster(conn, "missing", "merge")


def test_merge_without_an_active_card_is_a_conflict(conn):
    _exception(conn, submission_id="S-MISSING", candidate_ids=())

    with pytest.raises(ConflictError):
        lesson_consolidation.resolve_cluster(conn, CLUSTER, "merge")
