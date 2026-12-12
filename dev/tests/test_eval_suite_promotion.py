"""Ticket #335: promotion suite contract.

The 8+8 starter set is only a startup smoke gate. A promotion suite must be
explicitly labelled ``promotion``, use the real-task family semantics
(success/failure/rework/handoff/negative_transfer), declare its primary metric
and guardrails, and be frozen with a digest. Only such a suite is qualified to
put a candidate on a production-pilot path; anything else is shadow-only.
"""
from __future__ import annotations

import pytest

from anvil import config
from anvil.services import eval_suite


def _item(item_id: int, split: str, family: str, *, fire: bool | None = None) -> dict:
    item = {
        "schema_version": 1,
        "item_id": f"R-{split}-{item_id}",
        "split": split,
        "family": family,
        "prompt": {"task_title": f"T{item_id}"},
        "workspace": {"kind": "git_snapshot"},
        "verifier": {"kind": "deterministic",
                     "checks": [{"id": "c1", "cmd": "true", "hard": True}]},
        "provenance": {"original_outcome": "done"},
    }
    if fire is not None:
        item["knowledge_should_fire"] = fire
    return item


def _smoke_suite(suite_id: str = "smoke") -> None:
    eval_suite.create_suite(suite_id)  # default gate is the startup smoke gate
    for i in range(8):
        eval_suite.add_item(suite_id, _item(i, "held_in", f"a;{i}"))
    for i in range(8):
        eval_suite.add_item(suite_id, _item(100 + i, "held_out", f"b;{i}"))
    eval_suite.freeze(suite_id)


def _promotion_suite(suite_id: str = "promo") -> None:
    eval_suite.create_suite(
        suite_id, gate="promotion",
        primary_metric="first_pass_acceptance",
        guardrails={"max_cost_ratio": 1.5, "no_paired_regression": True})
    for i, family in enumerate(
            ("success", "failure", "rework", "handoff", "success",
             "failure", "rework", "handoff")):
        eval_suite.add_item(suite_id, _item(i, "held_in", family, fire=True))
    for i in range(8):
        eval_suite.add_item(
            suite_id, _item(100 + i, "held_out", "negative_transfer", fire=False))


def test_8x8_starter_is_a_smoke_gate_not_a_promotion_gate(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_EVAL_DIR", tmp_path / "eval")
    _smoke_suite()
    status = eval_suite.status("smoke")
    assert status["gate"] == "smoke"
    assert status["ready"] is True          # still a useful startup smoke set
    assert status["qualified"] is False     # but it proves no promotion
    assert status["shadow_only"] is True
    gate = eval_suite.promotion_gate("smoke")
    assert gate["qualified"] is False
    assert gate["shadow_only"] is True
    assert "smoke" in gate["reason"]


def test_promotion_suite_requires_primary_metric_and_guardrails(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_EVAL_DIR", tmp_path / "eval")
    with pytest.raises(ValueError, match="primary_metric"):
        eval_suite.create_suite("p1", gate="promotion",
                                guardrails={"max_cost_ratio": 1.5})
    with pytest.raises(ValueError, match="guardrails"):
        eval_suite.create_suite(
            "p2", gate="promotion", primary_metric="human_rework")
    with pytest.raises(ValueError, match="primary_metric"):
        eval_suite.create_suite(
            "p3", gate="promotion", primary_metric="retrieval_hit_rate",
            guardrails={"max_cost_ratio": 1.5})


def test_promotion_items_carry_family_semantics(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_EVAL_DIR", tmp_path / "eval")
    eval_suite.create_suite(
        "p", gate="promotion", primary_metric="first_pass_acceptance",
        guardrails={"max_cost_ratio": 1.5})
    with pytest.raises(ValueError, match="family"):
        eval_suite.add_item("p", _item(1, "held_in", "misc", fire=True))
    # Negative-transfer items are where knowledge must NOT fire.
    with pytest.raises(ValueError, match="knowledge_should_fire"):
        eval_suite.add_item("p", _item(2, "held_out", "negative_transfer"))
    with pytest.raises(ValueError, match="knowledge_should_fire"):
        eval_suite.add_item(
            "p", _item(3, "held_out", "negative_transfer", fire=True))
    # Positive families must declare that knowledge may fire.
    with pytest.raises(ValueError, match="knowledge_should_fire"):
        eval_suite.add_item("p", _item(4, "held_in", "success", fire=False))
    eval_suite.add_item("p", _item(5, "held_in", "success", fire=True))
    eval_suite.add_item(
        "p", _item(6, "held_out", "negative_transfer", fire=False))


def test_freeze_refuses_an_unqualified_promotion_suite(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_EVAL_DIR", tmp_path / "eval")
    eval_suite.create_suite(
        "p", gate="promotion", primary_metric="first_pass_acceptance",
        guardrails={"max_cost_ratio": 1.5})
    for i in range(8):
        eval_suite.add_item("p", _item(i, "held_in", "success", fire=True))
    for i in range(8):
        eval_suite.add_item(
            "p", _item(100 + i, "held_out", "negative_transfer", fire=False))
    with pytest.raises(eval_suite.SuiteNotQualified, match="famil"):
        eval_suite.freeze("p")
    # Add the remaining real-task families (they may only live in one split).
    for i, family in enumerate(("failure", "rework", "handoff", "failure")):
        eval_suite.add_item(
            "p", _item(200 + i, "held_in", family, fire=True))
    digest = eval_suite.freeze("p")
    assert digest.startswith("sha256:")
    status = eval_suite.status("p")
    assert status["gate"] == "promotion"
    assert status["qualified"] is True
    assert status["shadow_only"] is False
    assert set(status["required_families"]) <= set(status["families"])
    assert status["digest"] == digest


def test_promotion_qualification_requires_a_frozen_digest(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_EVAL_DIR", tmp_path / "eval")
    eval_suite.create_suite(
        "p", gate="promotion", primary_metric="human_rework",
        guardrails={"max_cost_ratio": 1.5})
    for i, family in enumerate(
            ("success", "failure", "rework", "handoff", "success",
             "failure", "rework", "handoff")):
        eval_suite.add_item("p", _item(i, "held_in", family, fire=True))
    for i in range(8):
        eval_suite.add_item(
            "p", _item(100 + i, "held_out", "negative_transfer", fire=False))
    before = eval_suite.promotion_gate("p")
    assert before["qualified"] is False
    assert before["shadow_only"] is True
    assert "frozen" in before["reason"]
    eval_suite.freeze("p")
    after = eval_suite.promotion_gate("p")
    assert after["qualified"] is True
    assert after["primary_metric"] == "human_rework"


def test_missing_suite_is_shadow_only_not_an_exception(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_EVAL_DIR", tmp_path / "eval")
    gate = eval_suite.promotion_gate("does-not-exist")
    assert gate["qualified"] is False
    assert gate["shadow_only"] is True
    assert gate["reason"] == "suite_not_found"
