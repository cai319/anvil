"""P2 paired replay statistics tests (spec RSI-EVAL-003..010)."""
from __future__ import annotations

import json

import pytest

from anvil import config, db
from anvil.services import eval_suite, role_eval


_PROMOTION_FAMILIES = ("success", "failure", "rework", "handoff")


def _item(i: int, split: str, family: str) -> dict:
    return {
        "schema_version": 1, "item_id": f"R-{split}-{i}", "suite_id": "s",
        "split": split, "family": family,
        "knowledge_should_fire": family != "negative_transfer",
        "prompt": {"task_title": f"T{i}"},
        "workspace": {"kind": "git_snapshot"},
        "verifier": {"kind": "deterministic",
                     "checks": [{"id": "c1", "cmd": "true", "hard": True}],
                     "forbidden_changes": [], "timeout_seconds": 60,
                     "token_cap": 1000},
        "rubric": None, "provenance": {"original_outcome": "done"},
    }


def _suite(tmp_path, monkeypatch, n: int = 8) -> None:
    monkeypatch.setattr(config, "ROLE_EVAL_DIR", tmp_path / "eval")
    eval_suite.create_suite(
        "s", gate="promotion", primary_metric="first_pass_acceptance",
        guardrails={"max_cost_ratio": 1.5})
    for i in range(n):
        eval_suite.add_item(
            "s", _item(i, "held_in", _PROMOTION_FAMILIES[i % 4]))
    for i in range(n):
        eval_suite.add_item(
            "s", _item(100 + i, "held_out", "negative_transfer"))
    eval_suite.freeze("s")


def _replay(delta: float, *, tokens: int = 100, hard: bool = False,
            forbidden: bool = False):
    def fn(item: dict, version: int) -> dict:
        base = 0.5
        return {"score": base + (delta if version == 2 else 0.0),
                "tokens": tokens if version == 2 else 100,
                "hard": hard, "forbidden": forbidden}
    return fn


def _eval(conn, replay, **kw):
    options = {"noise_floor": 0.02, "minimum_effect": 0.05, "seed": 7}
    options.update(kw)
    return role_eval.evaluate(
        conn, role_slug="qa-role", suite_id="s",
        candidate_version=2, baseline_version=1,
        candidate_id="P-1", replay_fn=replay, **options)


def test_promote_when_paired_gain_exceeds_noise(tmp_path, monkeypatch):
    _suite(tmp_path, monkeypatch)
    conn = db.connect(str(tmp_path / "eval.db"))
    try:
        report = _eval(conn, _replay(0.10))
        assert report["verdict"] == "promote"
        assert report["splits"]["held_in"]["delta"] == pytest.approx(0.10)
        assert report["splits"]["held_out"]["delta"] == pytest.approx(0.10)
        assert report["splits"]["held_in"]["ci95"][0] > 0.02
        assert report["integrity"]["suite_digest"]
        assert "R-held_in-0" not in json.dumps(report)
        row = conn.execute("SELECT * FROM eval_runs WHERE id=?",
                           (report["run_id"],)).fetchone()
        assert row["verdict"] == "promote"
        assert row["status"] == "done"
        assert row["held_in_json"]
    finally:
        conn.close()


def test_reject_when_candidate_regresses(tmp_path, monkeypatch):
    _suite(tmp_path, monkeypatch)
    conn = db.connect(str(tmp_path / "eval.db"))
    try:
        report = _eval(conn, _replay(-0.20))
        assert report["verdict"] == "reject"
    finally:
        conn.close()


def test_inconclusive_when_delta_is_within_noise(tmp_path, monkeypatch):
    _suite(tmp_path, monkeypatch)
    conn = db.connect(str(tmp_path / "eval.db"))
    try:
        report = _eval(conn, _replay(0.0))
        assert report["verdict"] == "inconclusive"
    finally:
        conn.close()


def test_cost_gate_rejects_expensive_candidate(tmp_path, monkeypatch):
    _suite(tmp_path, monkeypatch)
    conn = db.connect(str(tmp_path / "eval.db"))
    try:
        report = _eval(conn, _replay(0.20, tokens=200))
        assert report["verdict"] == "reject"
        assert "cost" in report["reason"].lower()
    finally:
        conn.close()


def test_baseline_hard_failure_is_not_candidate_failure(tmp_path, monkeypatch):
    _suite(tmp_path, monkeypatch)

    def replay(item: dict, version: int) -> dict:
        return {"score": 0.2 if version == 1 else 0.8, "tokens": 100,
                "hard": version == 1, "forbidden": False}

    conn = db.connect(str(tmp_path / "baseline-hard.db"))
    try:
        report = _eval(conn, replay)
        assert report["verdict"] == "promote"
    finally:
        conn.close()


def test_hard_or_forbidden_failure_rejects(tmp_path, monkeypatch):
    _suite(tmp_path, monkeypatch)
    conn = db.connect(str(tmp_path / "eval.db"))
    try:
        assert _eval(conn, _replay(0.20, hard=True))["verdict"] == "reject"
        assert _eval(conn, _replay(0.20, forbidden=True))["verdict"] == "reject"
    finally:
        conn.close()


def test_diagnosis_records_working_set_context(tmp_path, monkeypatch):
    _suite(tmp_path, monkeypatch)
    conn = db.connect(str(tmp_path / "eval.db"))
    try:
        report = role_eval.evaluate(
            conn, role_slug="qa-role", suite_id="s",
            candidate_version=2, baseline_version=1, candidate_id="P-1",
            replay_fn=_replay(0.10), noise_floor=0.02, minimum_effect=0.05,
            seed=7, baseline_working_set_hash="sha256:w1",
            candidate_working_set_hash="sha256:w2")
        assert report["diagnosis"]["policy"]["baseline_working_set_hash"] == "sha256:w1"
        assert report["diagnosis"]["policy"]["candidate_working_set_hash"] == "sha256:w2"
        row = conn.execute("SELECT * FROM eval_runs WHERE id=?",
                           (report["run_id"],)).fetchone()
        assert row["baseline_working_set_hash"] == "sha256:w1"
        assert row["candidate_working_set_hash"] == "sha256:w2"
    finally:
        conn.close()


def test_diagnosis_contains_direction_but_no_item_ids(tmp_path, monkeypatch):
    _suite(tmp_path, monkeypatch)
    conn = db.connect(str(tmp_path / "eval.db"))
    try:
        report = _eval(conn, _replay(0.10))
        diag = report["diagnosis"]
        assert diag["verdict"] == "promote"
        assert diag["splits"]["held_in"]["n"] == 8
        assert diag["dimensions"]
        assert diag["integrity"]["suite_digest"] == report["integrity"]["suite_digest"]
        text = json.dumps(diag, ensure_ascii=False)
        assert "R-held" not in text
        assert "T0" not in text
    finally:
        conn.close()


def _counting_replay(delta: float = 0.10):
    calls: list[int] = []

    def replay(item: dict, version: int) -> dict:
        calls.append(version)
        return {"score": 0.5 + (delta if version == 2 else 0.0),
                "tokens": 100, "hard": False, "forbidden": False}

    return replay, calls


def test_baseline_replay_is_cached_and_candidate_is_never_cached(
        tmp_path, monkeypatch):
    """Two candidates share one baseline replay; candidate replays always run."""
    _suite(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "ROLE_RSI_EVAL_BASELINE_CACHE", True)
    replay, calls = _counting_replay()
    conn = db.connect(str(tmp_path / "cache-reuse.db"))
    try:
        first = _eval(conn, replay)
        second = _eval(conn, replay)
        # 16 suite items: baseline once (first run only), candidate on every run.
        assert calls.count(1) == 16
        assert calls.count(2) == 32
        assert first["cost"]["baseline_cache"]["misses"] == 16
        assert first["cost"]["baseline_cache"]["hits"] == 0
        assert second["cost"]["baseline_cache"]["misses"] == 0
        assert second["cost"]["baseline_cache"]["hits"] == 16
        # Caching baseline replays must not mix eval usage into runtime tokens.
        assert conn.execute("SELECT COUNT(*) FROM token_usage").fetchone()[0] == 0
    finally:
        conn.close()


def test_baseline_cache_invalidated_by_working_set_or_config_digest(
        tmp_path, monkeypatch):
    _suite(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "ROLE_RSI_EVAL_BASELINE_CACHE", True)
    replay, calls = _counting_replay()
    conn = db.connect(str(tmp_path / "cache-invalidate.db"))
    try:
        _eval(conn, replay, baseline_working_set_hash="sha256:w1")
        _eval(conn, replay, baseline_working_set_hash="sha256:w1")
        assert calls.count(1) == 16
        # Working-set change is a new key.
        _eval(conn, replay, baseline_working_set_hash="sha256:w2")
        assert calls.count(1) == 32
        # Eval-config change (seed) is a new key too.
        _eval(conn, replay, baseline_working_set_hash="sha256:w2", seed=8)
        assert calls.count(1) == 48
    finally:
        conn.close()


def test_baseline_cache_invalidated_by_suite_digest_change(
        tmp_path, monkeypatch):
    _suite(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "ROLE_RSI_EVAL_BASELINE_CACHE", True)
    replay, calls = _counting_replay()
    conn = db.connect(str(tmp_path / "cache-suite.db"))
    try:
        _eval(conn, replay)
        assert calls.count(1) == 16
        # Adding a suite item changes the suite digest; every baseline replays.
        eval_suite.add_item("s", _item(999, "held_in", "success"))
        _eval(conn, replay)
        assert calls.count(1) == 16 + 17
    finally:
        conn.close()


def test_baseline_cache_rollback_flag_replays_every_time(tmp_path, monkeypatch):
    _suite(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "ROLE_RSI_EVAL_BASELINE_CACHE", False)
    replay, calls = _counting_replay()
    conn = db.connect(str(tmp_path / "cache-off.db"))
    try:
        _eval(conn, replay)
        _eval(conn, replay)
        assert calls.count(1) == 32
        assert calls.count(2) == 32
    finally:
        conn.close()


def test_failed_baseline_replay_is_not_cached(tmp_path, monkeypatch):
    """A transient replay error must be retried, not replayed from cache."""
    _suite(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "ROLE_RSI_EVAL_BASELINE_CACHE", True)
    calls: list[int] = []

    def replay(item: dict, version: int) -> dict:
        calls.append(version)
        if version == 1:
            return {"score": 0.0, "tokens": 0, "hard": False,
                    "forbidden": False, "error": "transient setup failure"}
        return {"score": 0.8, "tokens": 100, "hard": False, "forbidden": False}

    conn = db.connect(str(tmp_path / "cache-error.db"))
    try:
        _eval(conn, replay)
        _eval(conn, replay)
        assert calls.count(1) == 32
    finally:
        conn.close()


def test_eval_replay_cache_table_is_additive(tmp_path):
    conn = db.connect(str(tmp_path / "cache-schema.db"))
    try:
        columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(eval_replay_cache)")
        }
        assert {
            "role_slug", "suite_digest", "baseline_version", "item_digest",
            "eval_config_digest", "baseline_working_set_hash", "result_json",
        } <= columns
    finally:
        conn.close()
