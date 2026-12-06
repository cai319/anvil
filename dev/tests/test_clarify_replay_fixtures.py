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


def test_brief_drafts_pass_the_production_normalizer():
    """Seeds must be usable by the same normalizer the replay harness calls."""
    from anvil.services import clarification

    for case in _load().get("scenarios") or []:
        case_id = case.get("id")
        brief = (case.get("seed") or {}).get("brief_draft") or {}
        # Drafts are allowed to be partial; they must still be well-formed.
        clarification._normalize_brief(brief, strict=False)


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
