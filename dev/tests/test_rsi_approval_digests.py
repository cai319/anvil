"""Ticket #342: approvals/evaluations bound to four digests.

An approval is only valid for the exact ``baseline_digest + candidate_digest +
suite_digest + eval_config_digest`` it was decided on. Re-pinning the baseline
makes the prior approval stale; apply rejects it until the candidate is
re-evaluated and re-approved against the new baseline. Hidden suite material
(prompts, verifiers, per-item results) never enters the Role-facing prompt.
"""
from __future__ import annotations

import json

import pytest

from anvil import config, db
from anvil.services import eval_suite, proposals, role_eval, role_space, roles, rsi


@pytest.fixture(autouse=True)
def _rsi_enabled(monkeypatch):
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)
    # Ticket #333: role snapshot publishing is a Strategy publishing entry.
    monkeypatch.setattr(config, "ROLE_RSI_STRATEGY_PUBLISHING", True)


def _seed(conn, slug: str = "bind-role") -> None:
    roles.create(
        conn, slug=slug, display_name="Bind",
        definition={"runtime": {"id": "claude-code"},
                    "rsi": {"enabled": True},
                    "responsibilities": ["backend"]})
    home = config.AGENTS_DIR / slug
    (home / "instruction.md").write_text(
        "<!-- ANVIL:CHARTER:BEGIN -->\n身份\n<!-- ANVIL:CHARTER:END -->\n"
        "<!-- ANVIL:STRATEGY:BEGIN -->\n策略 v1\n<!-- ANVIL:STRATEGY:END -->\n",
        encoding="utf-8")
    (home / "PRINCIPLES.md").write_text("准则\n", encoding="utf-8")


def _edit() -> dict:
    return {
        "operator": "append_principle", "tier": "human_approval",
        "target": "principles", "content_md": "提交前必须跑验收。",
        "portrait_refs": ["responsibilities[0]"],
        "diagnosis_ref": "verification_discipline",
        "predicted_effect": {"dimension": "verification_discipline",
                             "direction": "up", "magnitude": 0.1},
    }


def _candidate(conn, slug: str = "bind-role") -> dict:
    return proposals.create_candidate(
        conn, slug, cycle_id="C-1", edits=[_edit()],
        tier="human_approval", base_version=1)


_PROMOTION_FAMILIES = ("success", "failure", "rework", "handoff")


def _item(i: int, split: str, family: str, *,
          sentinel: str = "") -> dict:
    return {
        "item_id": f"I-{split}-{i}", "split": split, "family": family,
        "knowledge_should_fire": family != "negative_transfer",
        "prompt": {"task_title": f"{sentinel}t{i}"},
        "verifier": {"checks": [{"id": "c", "cmd": f"true {sentinel}",
                                 "expect_exit": 0, "weight": 1}]},
    }


def _suite(tmp_path, monkeypatch, *, sentinel: str = "") -> str:
    monkeypatch.setattr(config, "ROLE_EVAL_DIR", tmp_path / "eval")
    eval_suite.create_suite(
        "bind-suite", gate="promotion",
        primary_metric="first_pass_acceptance",
        guardrails={"max_cost_ratio": 1.5})
    for i in range(8):
        eval_suite.add_item(
            "bind-suite",
            _item(i, "held_in", _PROMOTION_FAMILIES[i % 4],
                  sentinel=sentinel))
    for i in range(8):
        eval_suite.add_item(
            "bind-suite",
            _item(100 + i, "held_out", "negative_transfer",
                  sentinel=sentinel))
    return eval_suite.freeze("bind-suite")


def _replay(candidate_version: int, delta: float = 0.10):
    def fn(item: dict, version: int) -> dict:
        return {"score": 0.5 + (delta if version == candidate_version else 0.0),
                "tokens": 100}
    return fn


def _evaluate(conn, candidate_id: str, candidate_version: int,
              baseline_version: int) -> dict:
    return role_eval.evaluate(
        conn, role_slug="bind-role", suite_id="bind-suite",
        candidate_version=candidate_version,
        baseline_version=baseline_version,
        candidate_id=candidate_id,
        replay_fn=_replay(candidate_version),
        noise_floor=0.02, minimum_effect=0.05)


def test_digest_binding_columns_exist_and_migration_is_idempotent(tmp_path):
    conn = db.connect(str(tmp_path / "schema.db"))
    try:
        eval_cols = {row[1] for row in conn.execute(
            "PRAGMA table_info(eval_runs)")}
        assert {"baseline_digest", "candidate_digest", "suite_digest",
                "eval_config_digest"} <= eval_cols
        proposal_cols = {row[1] for row in conn.execute(
            "PRAGMA table_info(proposals)")}
        assert {"baseline_digest", "candidate_digest", "suite_digest",
                "eval_config_digest"} <= proposal_cols
        # Idempotent re-run (additive migration, SCHEMA_VERSION unchanged).
        from anvil.db import migrations
        migrations._migrate_eval_digest_binding_v1(conn)
        migrations._migrate_eval_digest_binding_v1(conn)
    finally:
        conn.close()


def test_evaluation_and_approval_record_four_digests(tmp_path, monkeypatch):
    suite_digest = _suite(tmp_path, monkeypatch)
    conn = db.connect(str(tmp_path / "digests.db"))
    try:
        _seed(conn)
        baseline = role_space.snapshot(
            conn, "bind-role", kind="evolution", source="baseline",
            status="active")
        cand = _candidate(conn)
        cand_ver = rsi.candidate_version_snapshot(conn, cand["id"])

        report = _evaluate(conn, cand["id"], cand_ver["version"],
                           baseline["version"])
        assert report["verdict"] == "promote"

        run = role_eval.get_run(conn, report["run_id"])
        assert run["baseline_digest"] == baseline["content_hash"]
        assert run["candidate_digest"] == cand_ver["manifest_hash"]
        assert run["suite_digest"] == suite_digest
        assert run["eval_config_digest"].startswith("sha256:")

        # The approval (candidate pending) binds the same four digests.
        approval = proposals.get_candidate(conn, cand["id"])
        assert approval["status"] == "pending"
        assert approval["baseline_digest"] == run["baseline_digest"]
        assert approval["candidate_digest"] == run["candidate_digest"]
        assert approval["suite_digest"] == run["suite_digest"]
        assert approval["eval_config_digest"] == run["eval_config_digest"]
        assert approval["eval"]["baseline_digest"] == run["baseline_digest"]
    finally:
        conn.close()


def test_eval_config_digest_covers_policy_noise_floor_and_options():
    base = role_eval.eval_config_digest(
        noise_floor=0.10, minimum_effect=0.05, seed=7,
        runtime_id="claude-code", model_id="m1")
    assert base.startswith("sha256:")
    assert base == role_eval.eval_config_digest(
        noise_floor=0.10, minimum_effect=0.05, seed=7,
        runtime_id="claude-code", model_id="m1")
    assert base != role_eval.eval_config_digest(
        noise_floor=0.20, minimum_effect=0.05, seed=7,
        runtime_id="claude-code", model_id="m1")
    assert base != role_eval.eval_config_digest(
        noise_floor=0.10, minimum_effect=0.15, seed=7,
        runtime_id="claude-code", model_id="m1")
    assert base != role_eval.eval_config_digest(
        noise_floor=0.10, minimum_effect=0.05, seed=9,
        runtime_id="claude-code", model_id="m1")
    assert base != role_eval.eval_config_digest(
        noise_floor=0.10, minimum_effect=0.05, seed=7,
        runtime_id="other-runtime", model_id="m1")


def test_baseline_change_invalidates_the_prior_approval(tmp_path, monkeypatch):
    _suite(tmp_path, monkeypatch)
    conn = db.connect(str(tmp_path / "stale.db"))
    try:
        _seed(conn)
        baseline = role_space.snapshot(
            conn, "bind-role", kind="evolution", source="baseline",
            status="active")
        cand = _candidate(conn)
        cand_ver = rsi.candidate_version_snapshot(conn, cand["id"])
        report = _evaluate(conn, cand["id"], cand_ver["version"],
                           baseline["version"])
        assert report["verdict"] == "promote"
        assert proposals.get_candidate(conn, cand["id"])["status"] == "pending"

        # Publish/re-pin a new effective baseline B after the approval.
        (config.AGENTS_DIR / "bind-role" / "PRINCIPLES.md").write_text(
            "准则 B\n", encoding="utf-8")
        role_space.publish(conn, "bind-role", actor="human")
        new_baseline = role_space.baseline_snapshot(conn, "bind-role")
        assert new_baseline["content_digest"] != baseline["content_hash"]

        with pytest.raises(rsi.StaleApproval):
            rsi.promote_candidate(conn, cand["id"], actor="human")

        # The stale approval is not consumed and no edit reached the role home.
        assert proposals.get_candidate(conn, cand["id"])["status"] == "pending"
        principles = (config.AGENTS_DIR / "bind-role"
                      / "PRINCIPLES.md").read_text(encoding="utf-8")
        assert "提交前必须跑验收" not in principles
    finally:
        conn.close()


def test_noop_republish_keeps_the_baseline_content_identity(
        tmp_path, monkeypatch):
    """Baseline binding is by *content* identity, not the immutable manifest
    digest: republishing identical content leaves the approval valid."""
    _suite(tmp_path, monkeypatch)
    conn = db.connect(str(tmp_path / "noop.db"))
    try:
        _seed(conn)
        role_space.snapshot(
            conn, "bind-role", kind="evolution", source="baseline",
            status="active")
        role_space.publish(conn, "bind-role", actor="human")
        baseline = role_space.baseline_snapshot(conn, "bind-role")
        cand = _candidate(conn)
        cand_ver = rsi.candidate_version_snapshot(conn, cand["id"])
        report = _evaluate(conn, cand["id"], cand_ver["version"],
                           baseline["version"])
        run = role_eval.get_run(conn, report["run_id"])
        assert run["baseline_digest"] == baseline["content_digest"]

        # Republish the same content: same pointer version and content digest.
        republished = role_space.publish(conn, "bind-role", actor="human")
        after = role_space.baseline_snapshot(conn, "bind-role")
        assert republished["version"] == baseline["version"]
        assert after["content_digest"] == run["baseline_digest"]

        # The approval is still valid: only the content identity is compared.
        approval = proposals.get_candidate(conn, cand["id"])
        rsi._verify_approval_digests(conn, approval, run)
    finally:
        conn.close()


def test_candidate_manifest_drift_invalidates_the_approval(
        tmp_path, monkeypatch):
    """The candidate is compared by immutable manifest digest, so a real
    snapshot change invalidates the approval even though the digest scheme
    intentionally differs from the baseline."""
    _suite(tmp_path, monkeypatch)
    conn = db.connect(str(tmp_path / "candidate-drift.db"))
    try:
        _seed(conn)
        baseline = role_space.snapshot(
            conn, "bind-role", kind="evolution", source="baseline",
            status="active")
        cand = _candidate(conn)
        cand_ver = rsi.candidate_version_snapshot(conn, cand["id"])
        report = _evaluate(conn, cand["id"], cand_ver["version"],
                           baseline["version"])
        run = role_eval.get_run(conn, report["run_id"])
        approval = proposals.get_candidate(conn, cand["id"])
        assert run["candidate_digest"] == cand_ver["manifest_hash"]

        # Simulate the referenced candidate snapshot's manifest being changed
        # after the decision (immutable rows are the invariant being guarded).
        conn.execute(
            "UPDATE role_versions SET space_manifest_hash=? "
            "WHERE slug='bind-role' AND version=?",
            ("sha256:drifted", cand_ver["version"]))
        conn.commit()
        assert role_space.version_digest(
            conn, "bind-role", cand_ver["version"]) == "sha256:drifted"

        with pytest.raises(rsi.StaleApproval, match="candidate"):
            rsi._verify_approval_digests(conn, approval, run)
    finally:
        conn.close()


def test_suite_change_invalidates_the_prior_approval(tmp_path, monkeypatch):
    _suite(tmp_path, monkeypatch)
    conn = db.connect(str(tmp_path / "suite-stale.db"))
    try:
        _seed(conn)
        baseline = role_space.snapshot(
            conn, "bind-role", kind="evolution", source="baseline",
            status="active")
        cand = _candidate(conn)
        cand_ver = rsi.candidate_version_snapshot(conn, cand["id"])
        report = _evaluate(conn, cand["id"], cand_ver["version"],
                           baseline["version"])
        assert report["verdict"] == "promote"

        # Re-freezing a changed suite yields a new suite digest.
        eval_suite.add_item(
            "bind-suite", _item(999, "held_in", "success"))
        eval_suite.freeze("bind-suite")

        with pytest.raises(rsi.StaleApproval, match="suite"):
            rsi.promote_candidate(conn, cand["id"], actor="human")
    finally:
        conn.close()


def test_reevaluation_after_baseline_change_rebinds_and_applies(
        tmp_path, monkeypatch):
    _suite(tmp_path, monkeypatch)
    conn = db.connect(str(tmp_path / "rebind.db"))
    try:
        _seed(conn)
        baseline = role_space.snapshot(
            conn, "bind-role", kind="evolution", source="baseline",
            status="active")
        cand = _candidate(conn)
        cand_ver = rsi.candidate_version_snapshot(conn, cand["id"])
        _evaluate(conn, cand["id"], cand_ver["version"], baseline["version"])

        (config.AGENTS_DIR / "bind-role" / "PRINCIPLES.md").write_text(
            "准则 B\n", encoding="utf-8")
        role_space.publish(conn, "bind-role", actor="human")
        new_baseline = role_space.baseline_snapshot(conn, "bind-role")
        with pytest.raises(rsi.StaleApproval):
            rsi.promote_candidate(conn, cand["id"], actor="human")

        # Re-evaluate against the new baseline; the fresh approval rebinds.
        report = _evaluate(conn, cand["id"], cand_ver["version"],
                           new_baseline["version"])
        assert report["verdict"] == "promote"
        run = role_eval.get_run(conn, report["run_id"])
        assert run["baseline_digest"] == new_baseline["content_digest"]
        approval = proposals.get_candidate(conn, cand["id"])
        assert approval["eval_id"] == run["id"]
        assert approval["baseline_digest"] == new_baseline["content_digest"]

        version = rsi.promote_candidate(conn, cand["id"], actor="human")
        assert version["status"] == "active"
        principles = (config.AGENTS_DIR / "bind-role"
                      / "PRINCIPLES.md").read_text(encoding="utf-8")
        assert "提交前必须跑验收" in principles
    finally:
        conn.close()


def test_legacy_digest_unbound_approval_is_rejected_fail_closed(
        tmp_path, monkeypatch):
    """An approval that predates digest binding must not silently bypass
    staleness checks; it requires re-evaluation."""
    _suite(tmp_path, monkeypatch)
    conn = db.connect(str(tmp_path / "legacy.db"))
    try:
        _seed(conn)
        baseline = role_space.snapshot(
            conn, "bind-role", kind="evolution", source="baseline",
            status="active")
        cand = _candidate(conn)
        cand_ver = rsi.candidate_version_snapshot(conn, cand["id"])
        report = _evaluate(conn, cand["id"], cand_ver["version"],
                           baseline["version"])
        assert report["verdict"] == "promote"

        # Simulate a pre-#342 evaluation row: no digest binding was recorded.
        conn.execute(
            "UPDATE eval_runs SET baseline_digest='', candidate_digest='', "
            "suite_digest='', eval_config_digest='' WHERE id=?",
            (report["run_id"],))
        conn.commit()

        with pytest.raises(rsi.StaleApproval, match="re-evaluat"):
            rsi.promote_candidate(conn, cand["id"], actor="human")

        # Fail closed: the stale approval is not consumed and no edit applied.
        assert proposals.get_candidate(conn, cand["id"])["status"] == "pending"
        principles = (config.AGENTS_DIR / "bind-role"
                      / "PRINCIPLES.md").read_text(encoding="utf-8")
        assert "提交前必须跑验收" not in principles
    finally:
        conn.close()


def test_hidden_eval_material_never_enters_role_prompt(tmp_path, monkeypatch):
    sentinel = "HIDDEN-EVAL-7f3a"
    _suite(tmp_path, monkeypatch, sentinel=sentinel)
    conn = db.connect(str(tmp_path / "hidden.db"))
    try:
        _seed(conn)
        baseline = role_space.snapshot(
            conn, "bind-role", kind="evolution", source="baseline",
            status="active")
        cand = _candidate(conn)
        cand_ver = rsi.candidate_version_snapshot(conn, cand["id"])
        report = _evaluate(conn, cand["id"], cand_ver["version"],
                           baseline["version"])
        assert report["verdict"] == "promote"

        # The evaluator's own report is aggregate-only: no per-item data.
        assert sentinel not in json.dumps(report, ensure_ascii=False)

        # The Role-facing prompt and evidence never contain hidden material.
        prompt = rsi.build_reflection_prompt(conn, "bind-role", cycle_key="C-1")
        evidence = json.dumps(rsi.build_evidence(conn, "bind-role"),
                              ensure_ascii=False)
        for blob in (prompt, evidence):
            assert sentinel not in blob
    finally:
        conn.close()
