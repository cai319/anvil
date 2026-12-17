"""Clarify replay fixtures stay synthetic, frozen, and coverage-complete.

This test is intentionally offline-only and fixture-shape-only. It never calls a
model and never builds a wake packet. The replay harness itself lives in
``dev/scripts/clarify_replay.py`` and is manual, not CI.

The point of these assertions is process integrity, not model quality:
- labels were frozen before the first real-model run (``labeled_at`` present);
- every scenario required by issue #277 has a case;
- labels carry the three required fields and cannot be edited after the fact;
- seeds contain the task / brief draft / roster / timeline the harness needs.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "clarify_scenarios.json"

STRUCTURED_LIFECYCLE_VALUES = {"blocking", "open", "none"}

REQUIRED_CATEGORIES = {
    "same-requirement-different-purpose",
    "scope-exclusion-ignored",
    "missing-threshold",
    "task-already-clear",
    "materials-conflict",
    "ambiguous-reply",
    "overturn-prior-decision",
}

REQUIRED_LABEL_KEYS = {"primary_divergence", "must_preserve", "can_conclude"}


def _load() -> dict:
    assert FIXTURES.is_file(), f"missing replay fixture: {FIXTURES}"
    return json.loads(FIXTURES.read_text(encoding="utf-8"))


def test_fixture_is_synthetic_and_labels_are_frozen():
    data = _load()
    assert data.get("kind") == "clarify-replay-scenarios"
    assert data.get("schema") == 2
    assert data.get("synthetic") is True
    assert data.get("labels_frozen") is True
    labeled_at = data.get("labeled_at")
    assert isinstance(labeled_at, str) and labeled_at.strip()
    # A malformed timestamp would make the freeze claim unauditable.
    datetime.fromisoformat(labeled_at.replace("Z", "+00:00"))
    assert "不得用于门禁" in str(data.get("label_policy") or "")


def test_cases_cover_every_required_scenario_once():
    scenarios = _load().get("scenarios") or []
    assert len(scenarios) == len(REQUIRED_CATEGORIES)
    ids = [str(case.get("id") or "").strip() for case in scenarios]
    assert len(set(ids)) == len(ids), f"duplicate scenario ids: {ids}"
    assert all(ids), "every scenario needs an id"
    categories = {str(case.get("category") or "") for case in scenarios}
    assert categories == REQUIRED_CATEGORIES


def test_labels_are_complete_for_every_case():
    for case in _load().get("scenarios") or []:
        case_id = case.get("id")
        labels = case.get("frozen_labels")
        assert isinstance(labels, dict), f"{case_id}: frozen_labels must be an object"
        assert REQUIRED_LABEL_KEYS <= set(labels), (
            f"{case_id}: labels missing {REQUIRED_LABEL_KEYS - set(labels)}")
        assert str(labels["primary_divergence"]).strip(), (
            f"{case_id}: primary_divergence must be non-empty")
        assert isinstance(labels["must_preserve"], list), (
            f"{case_id}: must_preserve must be a list")
        assert all(str(item).strip() for item in labels["must_preserve"]), (
            f"{case_id}: must_preserve entries must be non-empty")
        assert isinstance(labels["can_conclude"], bool), (
            f"{case_id}: can_conclude must be a bool")
        # #463: lifecycle expectations are structured, never text-prefix markers.
        assert "expected_open_question_marker" not in labels, (
            f"{case_id}: legacy text-prefix marker expectation must be removed")
        lifecycle = labels.get("expected_question_lifecycle")
        assert lifecycle in STRUCTURED_LIFECYCLE_VALUES, (
            f"{case_id}: expected_question_lifecycle must be one of "
            f"{sorted(STRUCTURED_LIFECYCLE_VALUES)}")
        if int(labels.get("expected_question_count") or 0) == 0:
            assert lifecycle == "none", (
                f"{case_id}: no questions expected, lifecycle must be none")
        else:
            assert lifecycle in {"blocking", "open"}, (
                f"{case_id}: expected questions need blocking/open lifecycle")


def test_brief_drafts_pass_the_production_normalizer():
    """Seeds must be usable by the same normalizer the replay harness calls."""
    from anvil.services import brief_session

    for case in _load().get("scenarios") or []:
        case_id = case.get("id")
        brief = (case.get("seed") or {}).get("brief_draft") or {}
        # Drafts are allowed to be partial; they must still be well-formed.
        brief_session._normalize_brief(brief, strict=False)


def test_brief_seeds_are_content_only_without_prefix_status():
    for case in _load().get("scenarios") or []:
        case_id = case.get("id")
        brief = (case.get("seed") or {}).get("brief_draft") or {}
        assert "open_questions" not in brief, (
            f"{case_id}: questions belong to structured lifecycle records, "
            "not BriefContent")
        text = json.dumps(brief, ensure_ascii=False)
        assert "[阻塞]" not in text and "[已接受]" not in text, (
            f"{case_id}: model text must not declare question status")


def test_timeline_question_blocks_use_structured_lifecycle_metadata():
    from anvil.services import clarification_ledger, mention_intent

    block_count = 0
    for case in _load().get("scenarios") or []:
        case_id = case.get("id")
        for event in (case.get("seed") or {}).get("timeline") or []:
            text = str(event.get("text") or "")
            if "anvil-questions" not in text:
                continue
            block = mention_intent.parse_question_block(
                text, strict=False, lifecycle=True)
            assert block.status is mention_intent.QuestionBlockStatus.RENDERABLE, (
                f"{case_id}: seeded question block must carry lifecycle metadata: "
                f"{block.diagnostic}")
            for question in block.questions:
                assert question["dimension"] in (
                    clarification_ledger.STRUCTURED_DIMENSIONS)
                assert isinstance(question["blocking"], bool)
                block_count += 1
    assert block_count >= 1, "fixtures must exercise a structured question block"


def test_replay_script_parses_structured_questions_and_never_accepts_prefix():
    from scripts import clarify_replay

    data = _load()
    assert clarify_replay.validate_fixture(data) == []
    assert "clarification_state" in clarify_replay.REQUIRED_SECTIONS

    structured = {
        "questions": [{
            "id": "q1", "text": "证据不足算完成吗？", "dimension": "acceptance",
            "blocking": True,
            "options": [{"key": "A", "text": "算"}, {"key": "B", "text": "不算"}],
            "recommend": "B"}],
    }
    mention = (
        "请回答\n```anvil-questions\n"
        + json.dumps(structured, ensure_ascii=False) + "\n```")
    parsed = clarify_replay.parse_question_block(mention)
    assert parsed["valid"] is True
    assert parsed["count"] == 1
    assert parsed["questions"][0]["dimension"] == "acceptance"
    assert parsed["questions"][0]["blocking"] is True

    invalid = clarify_replay.parse_question_block(
        "请回答\n```anvil-questions\n"
        + json.dumps({"questions": [{
            "id": "q1", "text": "缺维度？",
            "options": [{"key": "A", "text": "甲"},
                        {"key": "B", "text": "乙"}],
            "recommend": "A"}]}, ensure_ascii=False) + "\n```")
    assert invalid["valid"] is False
    assert "dimension" in (invalid["error"] or "")

    ready_brief = {
        "goal": "g", "true_intent": "i", "acceptance": ["a"],
        "weight": "standard", "plan_shape": "auto",
    }
    assert clarify_replay.compute_readiness(ready_brief, parsed)[
        "can_confirm"] is False
    no_questions = clarify_replay.compute_readiness(ready_brief, {
        "present": False, "valid": False, "status": "none", "questions": [],
        "error": None,
    })
    assert no_questions["can_confirm"] is True

    # A model-written [已接受] prefix is never treated as human acceptance.
    prefixed = clarify_replay.compute_readiness(
        {**ready_brief, "open_questions": ["[已接受] 旧浏览器不覆盖"]},
        {"present": False, "valid": False, "status": "none", "questions": [],
         "error": None})
    assert prefixed["accepted"] == []
    assert prefixed["open"] == ["旧浏览器不覆盖"]
    assert prefixed["model_prefix_not_accepted"] == ["[已接受] 旧浏览器不覆盖"]
    assert prefixed["can_confirm"] is False


def test_offline_replay_injects_structured_question_state_and_coverage():
    from scripts import clarify_replay

    data = _load()
    case = next(c for c in data["scenarios"] if c["id"] == "clarify-006")
    built = clarify_replay.seed_and_build_packet(case, data["rosters"])
    assert clarify_replay.offline_checks(case, built) == []
    packet = built["packet"]
    assert "clarification_state" in {section["name"] for section in packet.sections}
    prompt = built["prompt"]
    assert "## 当前澄清问题状态（系统注入，权威" in prompt
    assert "q1 [dimension=constraints]" in prompt
    assert "待解决阻塞 1 个" in prompt
    assert "尚未就结构化问题确认：约束" in prompt
    assert "问题块格式无效" not in prompt
    summary = built["seed_summary"]
    assert summary["clarification_status"] == "in_progress"
    assert summary["round"] == 1
    assert summary["questions"]["blocking"] == 1
    assert summary["coverage"]["measurable"] is True
    assert summary["gate"]["can_confirm"] is False


def test_seed_shape_matches_harness_inputs():
    data = _load()
    rosters = data.get("rosters") or {}
    assert "default" in rosters, "a default roster preset is required"
    for preset, roles in rosters.items():
        assert isinstance(roles, list) and roles, f"{preset}: roster must be non-empty"
        for role in roles:
            assert str(role.get("slug") or "").strip(), f"{preset}: role slug missing"
            assert isinstance(role.get("definition"), dict), (
                f"{preset}: role {role.get('slug')} needs a definition")

    for case in data.get("scenarios") or []:
        case_id = case.get("id")
        user_input = case.get("input")
        assert isinstance(user_input, dict), f"{case_id}: input must be an object"
        assert str(user_input.get("request") or "").strip(), (
            f"{case_id}: input.request is required")
        assert isinstance(user_input.get("human_message"), str), (
            f"{case_id}: input.human_message must be a string")
        seed = case.get("seed")
        assert isinstance(seed, dict), f"{case_id}: seed must be an object"
        task = seed.get("task")
        assert isinstance(task, dict), f"{case_id}: seed.task missing"
        assert str(task.get("title") or "").strip(), f"{case_id}: task title missing"
        assert isinstance(task.get("acceptance"), list) and task["acceptance"], (
            f"{case_id}: task acceptance must be a non-empty list")
        brief = seed.get("brief_draft")
        assert isinstance(brief, dict), f"{case_id}: seed.brief_draft missing"
        assert str(brief.get("goal") or "").strip(), f"{case_id}: brief goal missing"
        assert str(brief.get("true_intent") or "").strip(), (
            f"{case_id}: brief true_intent missing")
        assert isinstance(brief.get("acceptance"), list), (
            f"{case_id}: brief acceptance must be a list")
        assert seed.get("roster") in rosters, (
            f"{case_id}: seed.roster must name a roster preset")
        timeline = seed.get("timeline")
        assert isinstance(timeline, list) and timeline, (
            f"{case_id}: timeline must be a non-empty list")
        for event in timeline:
            assert str(event.get("role") or "").strip(), (
                f"{case_id}: timeline event role missing")
            assert str(event.get("text") or "").strip(), (
                f"{case_id}: timeline event text missing")
