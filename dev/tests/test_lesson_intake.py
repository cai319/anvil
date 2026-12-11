"""Ticket #323 (L3): lesson intake consolidation.

The single intake seam is ``memory.create_lesson`` (API POST, harvest promotion,
CLI and the Knowledge modal all funnel through it). These tests drive that seam:

* ``shadow`` mode keeps the existing pending-insert behavior and only audits the
  decision;
* ``enforce`` mode applies the decision -- duplicate returns the existing card
  with a ``deduped`` marker, a complete unambiguous ``new`` card is auto
  approved in the same transaction as the insert, and everything else is kept
  as a pending card for the later apply steps (#324/#325);
* incomplete cards are accepted, left pending and re-evaluated after the
  existing completion/fill writer makes them complete;
* a consolidation failure is fail-open: the submission still becomes pending
  and a warning is audited.

The decision vocabulary itself is covered by ``test_lesson_consolidation.py``.
"""
from __future__ import annotations

import json

import pytest

from anvil import config, db
from anvil.services import (harvest, lesson_consolidation, memory,
                            repo_knowledge)
from anvil.util import ConflictError
from tests.lesson_fixtures import lesson_fields

FIELDS = lesson_fields()
CONTENT = "先核对 OpenSSL 版本与编译选项，再判断 X509 校验差异是否为漏洞。"


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_MODE", "shadow")
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_AUTO_APPROVE", True)
    c = db.connect(str(tmp_path / "intake.db"))
    yield c
    c.close()


def _create(conn, content=CONTENT, *, title="标题", tldr="摘要", repo="repo-a",
            fields=None, source_task=None, source_role=None) -> dict:
    return memory.create_lesson(
        conn, content, [], repo=repo, source_task=source_task,
        source_role=source_role, title=title, tldr=tldr,
        fields=FIELDS if fields is None else fields)


def _audit(conn) -> list[dict]:
    return [
        json.loads(row["payload_json"])
        for row in conn.execute(
            "SELECT payload_json FROM audit "
            "WHERE action='lesson.consolidation' ORDER BY rowid")
    ]


def _lesson_count(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM lessons").fetchone()[0]


# -- shadow ----------------------------------------------------------------


def test_shadow_intake_stays_pending_and_audits_the_decision(conn):
    lesson = _create(conn)

    assert lesson["status"] == "pending"
    rows = _audit(conn)
    assert len(rows) == 1
    assert rows[0]["decision"] == "new"
    assert rows[0]["mode"] == "shadow"
    assert rows[0]["lesson_id"] == lesson["id"]


def test_shadow_intake_rejects_an_exact_duplicate_without_extra_rows(conn):
    first = _create(conn)
    with pytest.raises(ConflictError):
        _create(conn, title="另一个标题")

    assert _lesson_count(conn) == 1
    assert first["status"] == "pending"


def test_shadow_intake_still_rejects_incomplete_submissions(conn):
    from anvil.services import knowledge_card

    with pytest.raises(knowledge_card.IncompleteKnowledgeError):
        _create(conn, fields={})
    assert _lesson_count(conn) == 0


# -- enforce: duplicate ----------------------------------------------------


def test_enforce_duplicate_returns_the_existing_card_with_deduped_marker(
        conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_MODE", "enforce")

    first = _create(conn)
    assert first["status"] == "approved"
    assert first.get("deduped") is not True

    second = _create(conn, title="完全不同的标题", tldr="另一个摘要")

    assert second["deduped"] is True
    assert second["id"] == first["id"]
    assert _lesson_count(conn) == 1
    assert _audit(conn)[-1]["outcome"] == "deduped"


# -- enforce: auto approve -------------------------------------------------


def test_enforce_new_complete_card_is_auto_approved(conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_MODE", "enforce")

    lesson = _create(conn)

    assert lesson["status"] == "approved"
    assert lesson["lifecycle"] == "active"
    row = _audit(conn)[-1]
    assert row["decision"] == "new"
    assert row["outcome"] == "auto_approved"


def test_enforce_new_complete_card_stays_pending_when_auto_approve_is_off(
        conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_MODE", "enforce")
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_AUTO_APPROVE", False)

    lesson = _create(conn)

    assert lesson["status"] == "pending"
    assert _audit(conn)[-1]["outcome"] == "pending"


# -- enforce: incomplete -> completion -> re-evaluation --------------------


def test_incomplete_intake_stays_pending_then_auto_approves_after_fill(
        conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_MODE", "enforce")

    lesson = _create(conn, fields={})
    assert lesson["status"] == "pending"
    assert _audit(conn)[-1]["outcome"] == "needs_completion"
    assert memory.lesson_missing_fields(lesson)

    # The existing completion writer (fill) makes the card complete.
    filled = memory.update_lesson(
        conn, lesson["id"], title="补全后的标题", tldr="补全后的摘要",
        fields=FIELDS)

    assert filled["status"] == "approved"
    assert _audit(conn)[-1]["outcome"] == "auto_approved"


# -- fail-open -------------------------------------------------------------


def test_fail_open_still_creates_a_pending_card_and_audits_a_warning(
        conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_MODE", "enforce")

    def boom(*_args, **_kwargs):
        raise RuntimeError("similarity exploded")

    monkeypatch.setattr(lesson_consolidation, "plan_one", boom)

    lesson = _create(conn)

    assert lesson["status"] == "pending"
    assert _lesson_count(conn) == 1
    row = _audit(conn)[-1]
    assert row["decision"] is None
    assert row["outcome"] == "failed_open"
    assert "similarity exploded" in row["warning"]


# -- harvest promotion -----------------------------------------------------


def test_harvest_promotion_goes_through_the_intake_seam(conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_MODE", "enforce")

    card = repo_knowledge.create(
        conn, "openssl", kind="insight", title="Harvest 经验",
        tldr="从主题知识卡晋升的共享经验。",
        body_md="先核对版本，再判断差异。", fields=FIELDS, tags=["openssl"])
    repo_knowledge.approve(conn, card["id"], actor="human")

    lesson = harvest.repo_card_to_shared(conn, card["id"], actor="dev")

    assert lesson["repo"] == "shared"
    assert lesson["status"] == "approved"  # enforce + quality gate + auto approve
    row = _audit(conn)[-1]
    assert row["repo"] == "shared"
    assert row["outcome"] == "auto_approved"
