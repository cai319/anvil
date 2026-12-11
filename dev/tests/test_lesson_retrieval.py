"""Ticket #269: task-relevance retrieval for shared lessons.

These tests drive the public wake-packet seam (``build_wake_packet``) and assert
what an agent would actually see: which lessons are injected, in what order, and
whether a shared-lesson block is emitted at all. Retrieval events and counters
are verified through the database because they are observability state, not
prompt text.

The deterministic scorer is intentionally not re-implemented in the tests; they
use worked examples from the spec (old-but-relevant beats new-but-unrelated,
tags are a boost not a gate, repo boundaries are hard, etc.) and assert the
externally visible ordering/selection.
"""
from __future__ import annotations

import json

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import context_assembler, memory, roles as roles_service
from anvil.util import now_iso

pytest.importorskip("anvil.graph")


FIELDS = {
    "use_when": "JWT 算法校验任务",
    "expected_effect": "避免算法混淆",
    "evidence": "任务中的复现记录",
    "observation": "未校验算法白名单",
    "lesson": "先验证算法白名单",
    "applicability": "JWT 校验",
    "counterexamples": "暂无",
}


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "agents")
    home = tmp_path / "agents" / "dev"
    home.mkdir(parents=True)
    (home / "PRINCIPLES.md").write_text("先验证再提交。\n", encoding="utf-8")
    c = connect(str(tmp_path / "retrieval.db"))
    roles_service.create(c, slug="dev", display_name="Dev", definition={
        "runtime": {"id": "claude-code"},
        "capabilities": {"python": 0.9},
        "responsibilities": ["实现"],
        "concurrency": {"max_parallel": 2},
        "workspace": {"repos": ["repo-a"]},
    })
    yield c
    c.close()


def _create_task(conn, *, title="JWT 算法校验任务", description="", tags=None,
                 repo="openssl") -> dict:
    now = now_iso()
    tid = f"T-{len(conn.execute('SELECT id FROM tasks').fetchall()) + 1}"
    conn.execute(
        "INSERT INTO tasks (id,title,status,description,tags_json,repo,"
        "created_at,updated_at) VALUES (?,?,'in_progress',?,?,?,?,?)",
        (tid, title, description, json.dumps(tags or ["jwt"]), repo, now, now),
    )
    conn.commit()
    return {"id": tid, "title": title, "description": description,
            "tags": tags or ["jwt"], "repo": repo}


def _insert_lesson(conn, lid: str, *, title: str, content: str = "",
                   repo="shared", tags=None, fields=None, status="approved",
                   lifecycle="active", approved_at=None, hit_count=0) -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO lessons (id, content, title, tldr, fields_json, tags_json, "
        "source_task, source_role, repo, status, lifecycle, hit_count, "
        "created_at, approved_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (lid, content or title, title, title,
         json.dumps(fields if fields is not None else FIELDS, ensure_ascii=False),
         json.dumps(tags or []), None, None, repo, status, lifecycle,
         hit_count, approved_at or now, approved_at or now),
    )
    conn.commit()


def _packet_text(conn, task_id: str) -> str:
    packet = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task_id, stage="step",
        budget_chars=500_000)
    return packet.text


def _lesson_section(text: str) -> str | None:
    header = "## 共享经验（已批准）"
    start = text.find(header)
    if start < 0:
        return None
    rest = text[start + len(header):]
    end = rest.find("\n\n## ")
    return header + (rest if end < 0 else rest[:end])


def test_old_but_relevant_lesson_outranks_new_but_unrelated(conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_RETRIEVAL_MODE", "relevance")
    task = _create_task(conn)
    _insert_lesson(
        conn, "OLD-RELEVANT", title="JWT 算法白名单校验任务",
        content="OLDRELEVANTMARKER 先检查算法白名单",
        fields={**FIELDS, "lesson": "OLDRELEVANTMARKER 先验证算法白名单"},
        approved_at="2025-01-01T00:00:00+00:00", hit_count=100)
    _insert_lesson(
        conn, "NEW-UNRELATED", title="JWT 审计流程",
        content="NEWWEAKMARKER 记录审计流程",
        fields={**FIELDS, "use_when": "审计流程",
                "lesson": "NEWWEAKMARKER 整理审计记录"},
        approved_at="2026-01-01T00:00:00+00:00", hit_count=0)

    text = _packet_text(conn, task["id"])
    assert "OLDRELEVANTMARKER" in text
    assert "NEWWEAKMARKER" in text
    # Higher task relevance wins even though it is older and the other card is
    # newer; hit_count must not affect the order.
    assert text.index("OLDRELEVANTMARKER") < text.index("NEWWEAKMARKER")


def test_replacement_old_card_not_injected_new_card_injected(conn, monkeypatch):
    """#270: after an approve-as-replacement, only the new version is injected."""
    monkeypatch.setattr(config, "LESSON_RETRIEVAL_MODE", "relevance")
    task = _create_task(conn)
    _insert_lesson(
        conn, "OLD-VERSION", title="JWT 算法白名单旧版",
        content="OLDSUPERSEDEDMARKER 先验证算法白名单",
        fields={**FIELDS, "lesson": "OLDSUPERSEDEDMARKER 先验证算法白名单"})
    new = memory.create_lesson(
        conn, "NEWREPLACEMENTMARKER JWT 算法白名单新版",
        tags=["jwt"], repo="shared", title="JWT 算法白名单新版",
        tldr="JWT 算法白名单新版", fields={**FIELDS,
        "lesson": "NEWREPLACEMENTMARKER 先验证算法白名单"})
    memory.approve_lesson(conn, new["id"], replaces_lesson_id="OLD-VERSION")

    text = _packet_text(conn, task["id"])
    assert "NEWREPLACEMENTMARKER" in text
    assert "OLDSUPERSEDEDMARKER" not in text


def test_no_relevant_lesson_emits_no_shared_block(conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_RETRIEVAL_MODE", "relevance")
    task = _create_task(conn)
    _insert_lesson(
        conn, "UNRELATED", title="数据库连接池配置",
        content="UNRELATEDMARKER 连接池大小",
        fields={**FIELDS, "use_when": "数据库连接池",
                "applicability": "数据库连接池",
                "observation": "连接池过小",
                "lesson": "UNRELATEDMARKER 调整连接池"},
        tags=["database"])

    text = _packet_text(conn, task["id"])
    assert _lesson_section(text) is None
    assert "UNRELATEDMARKER" not in text


def test_archived_superseded_rejected_and_unready_lessons_are_never_injected(
        conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_RETRIEVAL_MODE", "relevance")
    task = _create_task(conn)
    common = {**FIELDS, "lesson": "先验证算法白名单"}
    _insert_lesson(conn, "ARCHIVED", title="JWT 算法白名单归档",
                   fields=common, lifecycle="archived")
    _insert_lesson(conn, "SUPERSEDED", title="JWT 算法白名单旧版",
                   fields=common, lifecycle="superseded")
    _insert_lesson(conn, "REJECTED", title="JWT 算法白名单被拒",
                   fields=common, status="rejected")
    # approved + active but not ready (legacy card): never injected.
    conn.execute(
        "INSERT INTO lessons (id, content, title, tldr, fields_json, tags_json, "
        "repo, status, lifecycle, created_at) VALUES "
        "('UNREADY','UNREADYMARKER 只有正文','JWT 算法白名单',"
        "'UNREADYMARKER','{}','[]','shared','approved','active',?)",
        (now_iso(),))
    conn.commit()

    text = _packet_text(conn, task["id"])
    assert _lesson_section(text) is None
    assert "UNREADYMARKER" not in text


def test_tag_mismatch_does_not_hard_exclude_a_strong_text_match(conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_RETRIEVAL_MODE", "relevance")
    task = _create_task(conn, tags=["jwt"])
    _insert_lesson(
        conn, "TAGMISMATCH", title="JWT 算法白名单校验",
        content="TAGMISMATCHMARKER",
        tags=["unrelated-tag"],
        fields={**FIELDS, "lesson": "TAGMISMATCHMARKER 先验证算法白名单"})

    text = _packet_text(conn, task["id"])
    assert "TAGMISMATCHMARKER" in text


def test_repo_boundary_is_hard_and_shared_remains_visible(conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_RETRIEVAL_MODE", "relevance")
    task = _create_task(conn, repo="openssl")
    fields = {**FIELDS, "lesson": "先验证算法白名单"}
    _insert_lesson(conn, "OTHER-REPO", title="JWT 算法白名单外仓",
                   fields=fields, repo="other-project")
    _insert_lesson(conn, "OWN-REPO", title="JWT 算法白名单本仓",
                   fields=fields, repo="openssl")
    _insert_lesson(conn, "SHARED--", title="JWT 算法白名单共享",
                   fields=fields, repo="shared")

    text = _packet_text(conn, task["id"])
    assert "JWT 算法白名单外仓" not in text
    assert "JWT 算法白名单本仓" in text
    assert "JWT 算法白名单共享" in text


def test_duplicate_cards_are_deduped_by_title_and_fingerprint(conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_RETRIEVAL_MODE", "relevance")
    task = _create_task(conn)
    fields = {**FIELDS, "lesson": "DEDUPEMARKER 先验证算法白名单"}
    _insert_lesson(conn, "DUP-A", title="JWT 算法白名单校验",
                   content="DEDUPEMARKER", fields=fields)
    _insert_lesson(conn, "DUP-B", title="  JWT   算法白名单校验 ",
                   content="DEDUPEMARKER", fields=fields)

    text = _packet_text(conn, task["id"])
    assert text.count("DEDUPEMARKER") == 1


def test_retrieval_dedupe_keeps_the_narrow_lesson_plus_content_identity(
        conn, monkeypatch):
    """#322 must not widen retrieval's dedupe key to every canonical field.

    The two cards share title, content and ``fields.lesson`` but differ in
    another canonical field; retrieval historically deduped them, and the
    similarity seam must preserve that behaviour.
    """
    monkeypatch.setattr(config, "LESSON_RETRIEVAL_MODE", "relevance")
    task = _create_task(conn)
    lesson_text = "DEDUPENARROW 先验证算法白名单"
    _insert_lesson(
        conn, "NARROW-A", title="JWT 算法白名单校验",
        content="DEDUPENARROW",
        fields={**FIELDS, "lesson": lesson_text, "use_when": "场景 A"})
    _insert_lesson(
        conn, "NARROW-B", title="JWT 算法白名单校验",
        content="DEDUPENARROW",
        fields={**FIELDS, "lesson": lesson_text, "use_when": "场景 B"})

    text = _packet_text(conn, task["id"])
    assert text.count("DEDUPENARROW") == 1


def test_verbatim_counterexample_phrase_in_task_excludes_card(conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_RETRIEVAL_MODE", "relevance")
    task = _create_task(conn, description="本次要迁移 legacy schema")
    _insert_lesson(
        conn, "COUNTERHIT", title="JWT 算法白名单校验",
        content="COUNTERHITMARKER",
        fields={**FIELDS,
                "lesson": "COUNTERHITMARKER 先验证算法白名单",
                "counterexamples": "迁移到“legacy schema”时不要复用本经验"})

    text = _packet_text(conn, task["id"])
    assert "COUNTERHITMARKER" not in text
    assert _lesson_section(text) is None


def test_block_budget_skips_oversized_card_and_preserves_counterexamples(
        conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_RETRIEVAL_MODE", "relevance")
    task = _create_task(conn)
    # Ranks first but cannot fit: its counterexample alone exceeds the budget.
    _insert_lesson(
        conn, "TOO-BIG", title="JWT 算法白名单校验 超大反例",
        content="TOOBIGMARKER",
        fields={**FIELDS,
                "lesson": "TOOBIGMARKER 先验证算法白名单",
                "counterexamples": "溢出" * 900 + "TOOBIGEND"})
    # Fits: counterexample is long but complete, and must not be truncated.
    _insert_lesson(
        conn, "FITS", title="JWT 算法白名单校验 可容纳",
        content="FITSMARKER",
        fields={**FIELDS,
                "lesson": "FITSMARKER 先验证算法白名单",
                "counterexamples": "边界" * 200 + "COUNTERFULLEND"})

    text = _packet_text(conn, task["id"])
    section = _lesson_section(text)
    assert section is not None
    assert len(section) <= config.LESSON_RETRIEVAL_BUDGET_CHARS
    assert "TOOBIGMARKER" not in section
    assert "FITSMARKER" in section
    # The whole counterexample is present, ending marker included.
    assert section.endswith("COUNTERFULLEND")


def test_selection_is_capped_at_four_cards(conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_RETRIEVAL_MODE", "relevance")
    task = _create_task(conn)
    for index in range(6):
        _insert_lesson(
            conn, f"CAP-{index}", title=f"JWT 算法白名单校验 {index}",
            content=f"CAPMARKER{index}",
            fields={**FIELDS, "lesson": f"CAPMARKER{index} 验证算法白名单"})

    text = _packet_text(conn, task["id"])
    section = _lesson_section(text)
    assert section is not None
    assert sum(1 for index in range(6)
               if f"CAPMARKER{index}" in section) == 4


def test_shadow_injects_legacy_and_records_new_candidates(conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_RETRIEVAL_MODE", "shadow")
    task = _create_task(conn, tags=["jwt"])
    # Legacy selection: newest approved with the task tag, but text-wise
    # unrelated to the task.
    _insert_lesson(
        conn, "LEGACY", title="数据库连接池配置",
        content="LEGACYINJECTMARKER 连接池大小",
        tags=["jwt"],
        fields={**FIELDS, "use_when": "数据库连接池",
                "applicability": "数据库连接池", "observation": "连接池过小",
                "lesson": "调整连接池"},
        approved_at="2026-02-01T00:00:00+00:00")
    # Task-relevant card without the exact tag: old selection drops it, the new
    # scorer selects it.
    _insert_lesson(
        conn, "RELEVANT", title="JWT 算法白名单校验",
        content="RELEVANTCANDMARKER",
        tags=["auth"],
        fields={**FIELDS,
                "lesson": "RELEVANTCANDMARKER 先验证算法白名单"},
        approved_at="2025-01-01T00:00:00+00:00")

    text = _packet_text(conn, task["id"])
    assert "LEGACYINJECTMARKER" in text
    assert "RELEVANTCANDMARKER" not in text

    event = conn.execute(
        "SELECT * FROM lesson_retrieval_events WHERE lesson_id='RELEVANT' "
        "AND mode='shadow'").fetchone()
    assert event is not None
    assert event["injected"] == 0
    assert event["score"] > 0
    recall = conn.execute(
        "SELECT recall_count FROM lessons WHERE id='RELEVANT'").fetchone()
    assert recall["recall_count"] >= 1
    legacy_hit = conn.execute(
        "SELECT hit_count, recall_count FROM lessons WHERE id='LEGACY'").fetchone()
    assert legacy_hit["hit_count"] == 1
    # Legacy-only injection is not a relevance recall.
    assert legacy_hit["recall_count"] == 0
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM lesson_retrieval_events "
        "WHERE lesson_id='LEGACY'").fetchone()["n"] == 0

    # Switching to relevance changes what the agent sees, without any caller
    # change: the task-relevant card is injected and the unrelated legacy card
    # is not.
    monkeypatch.setattr(config, "LESSON_RETRIEVAL_MODE", "relevance")
    text = _packet_text(conn, task["id"])
    assert "RELEVANTCANDMARKER" in text
    assert "LEGACYINJECTMARKER" not in text
    relevant_hit = conn.execute(
        "SELECT hit_count FROM lessons WHERE id='RELEVANT'").fetchone()
    assert relevant_hit["hit_count"] == 1
    legacy_hit = conn.execute(
        "SELECT hit_count FROM lessons WHERE id='LEGACY'").fetchone()
    assert legacy_hit["hit_count"] == 1


def test_legacy_mode_injects_without_recording_recall(conn, monkeypatch):
    """Legacy selection must not fabricate relevance recall counters (#269)."""
    monkeypatch.setattr(config, "LESSON_RETRIEVAL_MODE", "legacy")
    task = _create_task(conn, tags=["jwt"])
    _insert_lesson(
        conn, "LEGACY-ONLY", title="JWT 算法白名单旧选择",
        content="LEGACYONLYMARKER 旧选择正文", tags=["jwt"])

    text = _packet_text(conn, task["id"])
    assert "LEGACYONLYMARKER" in text

    counters = conn.execute(
        "SELECT hit_count, recall_count FROM lessons "
        "WHERE id='LEGACY-ONLY'").fetchone()
    assert counters["hit_count"] == 1
    assert counters["recall_count"] == 0
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM lesson_retrieval_events").fetchone()["n"] == 0


def test_task_repo_lesson_beats_shared_at_similar_score(conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_RETRIEVAL_MODE", "relevance")
    task = _create_task(conn, repo="openssl")
    _insert_lesson(
        conn, "SHARED-SIM", title="JWT 算法白名单共享版",
        fields={**FIELDS, "lesson": "SHAREDSIMMARKER 验证算法白名单"},
        repo="shared")
    _insert_lesson(
        conn, "OWN-SIM", title="JWT 算法白名单本仓版",
        fields={**FIELDS, "lesson": "OWNSIMMARKER 验证算法白名单"},
        repo="openssl")

    text = _packet_text(conn, task["id"])
    assert "OWNSIMMARKER" in text and "SHAREDSIMMARKER" in text
    assert text.index("OWNSIMMARKER") < text.index("SHAREDSIMMARKER")


def test_approval_time_only_breaks_ties(conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_RETRIEVAL_MODE", "relevance")
    task = _create_task(conn)
    _insert_lesson(
        conn, "OLDER", title="JWT 算法白名单旧审批",
        fields={**FIELDS, "lesson": "OLDERMARKER 验证算法白名单"},
        approved_at="2025-01-01T00:00:00+00:00")
    _insert_lesson(
        conn, "NEWER", title="JWT 算法白名单新审批",
        fields={**FIELDS, "lesson": "NEWERMARKER 验证算法白名单"},
        approved_at="2026-01-01T00:00:00+00:00")

    text = _packet_text(conn, task["id"])
    assert text.index("NEWERMARKER") < text.index("OLDERMARKER")


def test_query_uses_current_slice_step_title_and_instructions(conn, monkeypatch):
    monkeypatch.setattr(config, "LESSON_RETRIEVAL_MODE", "relevance")
    task = _create_task(conn, title="例行审计", description="",
                        tags=["audit"])
    now = now_iso()
    conn.execute(
        "INSERT INTO workflows (id,task_id,definition_json,status,created_at,"
        "updated_at) VALUES ('W1',?,'{}','running',?,?)",
        (task["id"], now, now))
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id,step_id,title,role_slug,"
        "instructions,status,cycle_key,updated_at) VALUES "
        "('W1','S1','检查算法白名单','dev','重点确认 alg=none','todo',"
        "'S1',?)", (now,))
    conn.commit()
    _insert_lesson(
        conn, "STEP-RELEVANT", title="算法白名单检查",
        fields={**FIELDS, "lesson": "STEPMARKER 检查算法白名单"})

    without_step = _packet_text(conn, task["id"])
    assert "STEPMARKER" not in without_step
    with_step = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="step",
        slice_key="S1", slice_id="S1", budget_chars=500_000).text
    assert "STEPMARKER" in with_step
