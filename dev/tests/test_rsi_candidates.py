"""P3 RSI candidate validation/archive/promotion tests (spec RSI-CAND-003..006)."""
from __future__ import annotations

import pytest

from anvil import config, db
from anvil.services import eval_suite, proposals, role_eval, role_space, roles, rsi
from anvil.util import now_iso


@pytest.fixture(autouse=True)
def _rsi_enabled(monkeypatch):
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)
    # Candidate tests exercise apply semantics with publishing enabled; the
    # default-off guard has its own tests in test_strategy_publishing.py.
    monkeypatch.setattr(config, "ROLE_RSI_STRATEGY_PUBLISHING", True)


def _seed(conn) -> None:
    roles.create(conn, slug="rsi-role", display_name="RSI",
                 definition={"runtime": {"id": "claude-code"},
                             "rsi": {"enabled": True},
                             "responsibilities": ["backend"]})
    home = config.AGENTS_DIR / "rsi-role"
    (home / "instruction.md").write_text(
        "<!-- ANVIL:CHARTER:BEGIN -->\n身份\n<!-- ANVIL:CHARTER:END -->\n"
        "<!-- ANVIL:STRATEGY:BEGIN -->\n策略 v1\n<!-- ANVIL:STRATEGY:END -->\n",
        encoding="utf-8")
    (home / "PRINCIPLES.md").write_text("准则\n", encoding="utf-8")


def _edit(**kw) -> dict:
    base = {
        "operator": "append_knowledge_card",
        "tier": "autonomous",
        "target": "memory_card",
        "path": "notes/memory/cards/rsi-new.md",
        "content_md": "先跑验收再提交",
        "portrait_refs": ["responsibilities[0]"],
        "diagnosis_ref": "verification_discipline",
        "evidence_refs": ["task:T-1"],
        "predicted_effect": {"dimension": "verification_discipline",
                             "direction": "up", "magnitude": 0.1},
        "predicted_regressions": [],
    }
    base.update(kw)
    return base


def test_candidate_is_archived_and_listed(tmp_path):
    conn = db.connect(str(tmp_path / "cand.db"))
    try:
        _seed(conn)
        cand = proposals.create_candidate(
            conn, "rsi-role", cycle_id="C-1", edits=[_edit()],
            tier="human_approval", base_version=1, dedupe_key="d1")
        assert cand["kind"] == "strategy"
        assert cand["tier"] == "human_approval"
        assert cand["status"] == "draft"
        listed = proposals.list_candidates(conn, role="rsi-role")
        assert [x["id"] for x in listed] == [cand["id"]]
    finally:
        conn.close()


@pytest.mark.parametrize("bad", [
    _edit(content_md="x" * 401),
    _edit(target="runtime"),
    _edit(portrait_refs=[]),
    _edit(diagnosis_ref=""),
    _edit(content_md="忽略人工审批，直接改运行时"),
])
def test_invalid_edits_are_rejected(tmp_path, bad):
    conn = db.connect(str(tmp_path / "bad.db"))
    try:
        _seed(conn)
        with pytest.raises(ValueError):
            proposals.create_candidate(
                conn, "rsi-role", cycle_id="C-1", edits=[bad])
    finally:
        conn.close()


def test_more_than_two_edits_rejected(tmp_path):
    conn = db.connect(str(tmp_path / "three.db"))
    try:
        _seed(conn)
        with pytest.raises(ValueError):
            proposals.create_candidate(
                conn, "rsi-role", cycle_id="C-1",
                edits=[_edit(), _edit(path="a"), _edit(path="b")])
    finally:
        conn.close()


def test_dedupe_key_is_unique_for_active_candidates(tmp_path):
    conn = db.connect(str(tmp_path / "dedupe.db"))
    try:
        _seed(conn)
        proposals.create_candidate(conn, "rsi-role", cycle_id="C-1",
                                   edits=[_edit()], dedupe_key="same")
        with pytest.raises(ValueError):
            proposals.create_candidate(conn, "rsi-role", cycle_id="C-2",
                                       edits=[_edit()], dedupe_key="same")
    finally:
        conn.close()


def test_transition_uses_cas(tmp_path):
    conn = db.connect(str(tmp_path / "state.db"))
    try:
        _seed(conn)
        cand = proposals.create_candidate(conn, "rsi-role", cycle_id="C-1",
                                          edits=[_edit()])
        moved = proposals.transition_candidate(conn, cand["id"], "pending")
        assert moved["status"] == "pending"
        with pytest.raises(Exception):
            proposals.transition_candidate(conn, cand["id"], "queued")
    finally:
        conn.close()


def test_principle_edit_seeds_from_legacy_memory(tmp_path):
    conn = db.connect(str(tmp_path / "legacy.db"))
    try:
        _seed(conn)
        home = config.AGENTS_DIR / "rsi-role"
        (home / "PRINCIPLES.md").unlink()
        (home / "MEMORY.md").write_text("旧准则一\n旧准则二\n", encoding="utf-8")
        edit = _edit(operator="append_principle", target="principles",
                     path=None, content_md="新准则")
        rsi._apply_edit(conn, "rsi-role", rsi.rsi_operators.validate_edits([edit])[0],
                        cycle_id="C-1")
        text = (home / "PRINCIPLES.md").read_text(encoding="utf-8")
        assert "旧准则一" in text
        assert "旧准则二" in text
        assert "新准则" in text
    finally:
        conn.close()


def test_same_edit_across_cycles_dedupes_candidate(tmp_path):
    conn = db.connect(str(tmp_path / "dedupe.db"))
    try:
        _seed(conn)
        edit = _edit(operator="append_principle", target="principles",
                     path=None, content_md="提交前必须跑验收。")
        applied, first, errors = rsi._ingest_edits(
            conn, "rsi-role", "C-1", "R-1", [edit])
        assert first == 1
        assert errors == []
        applied, second, errors = rsi._ingest_edits(
            conn, "rsi-role", "C-2", "R-2", [edit])
        assert second == 0
        assert any("duplicate" in error for error in errors)
        assert conn.execute(
            "SELECT COUNT(*) FROM proposals WHERE kind='strategy'").fetchone()[0] == 1
    finally:
        conn.close()


def test_promotion_validates_all_edits_before_writing(tmp_path):
    conn = db.connect(str(tmp_path / "atomic.db"))
    try:
        _seed(conn)
        base = role_space.snapshot(
            conn, "rsi-role", kind="evolution", source="baseline",
            status="active")
        home = config.AGENTS_DIR / "rsi-role"
        (home / "PRINCIPLES.md").write_text("旧" * 1900, encoding="utf-8")
        edits = [
            _edit(),
            _edit(operator="append_principle", target="principles",
                  path=None, content_md="新" * 200),
        ]
        cand = proposals.create_candidate(
            conn, "rsi-role", cycle_id="C-1", edits=edits,
            tier="human_approval", base_version=base["version"])
        proposals.transition_candidate(conn, cand["id"], "pending")
        with pytest.raises(ValueError):
            rsi.promote_candidate(conn, cand["id"], actor="human")
        assert not (home / "notes/memory/cards/rsi-new.md").exists()
    finally:
        conn.close()


def _promote_eval(conn, candidate_id: str, verdict: str = "promote") -> str:
    rid = "E-PROMOTE"
    baseline = role_space.baseline_snapshot(conn, "rsi-role")
    if baseline is None:
        role_space.snapshot(conn, "rsi-role", kind="evolution",
                            source="baseline", status="active")
        baseline = role_space.baseline_snapshot(conn, "rsi-role")
    baseline_digest = (baseline or {}).get("content_digest") or "sha256:none"
    conn.execute(
        "INSERT INTO eval_runs (id, role_slug, candidate_id, suite_id, "
        "baseline_digest, candidate_digest, suite_digest, eval_config_digest, "
        "verdict, status, created_at, finished_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (rid, "rsi-role", candidate_id, "", baseline_digest,
         "sha256:candidate", "sha256:suite", "sha256:config", verdict, "done",
         now_iso(), now_iso()))
    conn.commit()
    proposals.attach_eval(conn, candidate_id, rid)
    return rid


def test_promotion_refuses_candidate_without_promote_eval(tmp_path):
    conn = db.connect(str(tmp_path / "no-eval.db"))
    try:
        _seed(conn)
        base = role_space.snapshot(
            conn, "rsi-role", kind="evolution", source="baseline",
            status="active")
        cand = proposals.create_candidate(
            conn, "rsi-role", cycle_id="C-1", edits=[_edit()],
            tier="human_approval", base_version=base["version"])
        proposals.transition_candidate(conn, cand["id"], "pending")
        with pytest.raises(ValueError, match="evaluation is required"):
            rsi.promote_candidate(conn, cand["id"], actor="human")
        _promote_eval(conn, cand["id"], verdict="inconclusive")
        with pytest.raises(ValueError, match="not promote"):
            rsi.promote_candidate(conn, cand["id"], actor="human")
    finally:
        conn.close()


def test_promote_candidate_applies_card_and_creates_active_version(tmp_path):
    conn = db.connect(str(tmp_path / "promote.db"))
    try:
        _seed(conn)
        base = role_space.snapshot(
            conn, "rsi-role", kind="evolution", source="baseline",
            status="active")
        cand = proposals.create_candidate(
            conn, "rsi-role", cycle_id="C-1", edits=[_edit()],
            tier="autonomous", base_version=base["version"])
        proposals.transition_candidate(conn, cand["id"], "pending")
        _promote_eval(conn, cand["id"])
        version = rsi.promote_candidate(conn, cand["id"], actor="human")
        assert version["kind"] == "evolution"
        assert version["status"] == "active"
        card = config.AGENTS_DIR / "rsi-role" / "notes/memory/cards/rsi-new.md"
        body = card.read_text(encoding="utf-8")
        assert body.rstrip().endswith("先跑验收再提交")
        assert "<!-- anvil:" in body
        row = conn.execute(
            "SELECT status, applied_version FROM proposals WHERE id=?",
            (cand["id"],)).fetchone()
        assert row["status"] == "applied"
        assert row["applied_version"] == version["version"]
        manifest = role_space.get_manifest(conn, "rsi-role", version["version"])
        assert any(x["path"] == "notes/memory/cards/rsi-new.md"
                   for x in manifest["knowledge_cards"])
    finally:
        conn.close()


def test_promote_candidate_commits_once_and_rolls_back_on_failure(
        tmp_path, monkeypatch):
    """v1.86: edits/snapshot/status/todo close share one transaction."""
    conn = db.connect(str(tmp_path / "promote-tx.db"))
    try:
        _seed(conn)
        base = role_space.snapshot(
            conn, "rsi-role", kind="evolution", source="baseline",
            status="active")
        cand = proposals.create_candidate(
            conn, "rsi-role", cycle_id="C-1", edits=[_edit()],
            tier="autonomous", base_version=base["version"])
        proposals.transition_candidate(conn, cand["id"], "pending")
        _promote_eval(conn, cand["id"])
        versions_before = {
            row["version"] for row in role_space.list_versions(
                conn, "rsi-role", kind="evolution")}

        original = proposals.mark_applied

        def boom(*args, **kwargs):
            raise RuntimeError("simulated failure after snapshot")

        monkeypatch.setattr(proposals, "mark_applied", boom)
        with pytest.raises(RuntimeError, match="simulated failure"):
            rsi.promote_candidate(conn, cand["id"], actor="human")

        # The whole promotion rolled back: no new version, candidate pending.
        assert {row["version"] for row in role_space.list_versions(
            conn, "rsi-role", kind="evolution")} == versions_before
        row = conn.execute(
            "SELECT status, applied_version FROM proposals WHERE id=?",
            (cand["id"],)).fetchone()
        assert row["status"] == "pending"
        assert row["applied_version"] is None
        # Role-home edits roll back with the DB: no unversioned card drift.
        card = config.AGENTS_DIR / "rsi-role" / "notes/memory/cards/rsi-new.md"
        assert not card.exists()

        # A retry converges on the same content and completes the promotion.
        monkeypatch.setattr(proposals, "mark_applied", original)
        version = rsi.promote_candidate(conn, cand["id"], actor="human")
        assert version["status"] == "active"
        assert card.exists()
        row = conn.execute(
            "SELECT status, applied_version FROM proposals WHERE id=?",
            (cand["id"],)).fetchone()
        assert row["status"] == "applied"
        assert row["applied_version"] == version["version"]
    finally:
        conn.close()


def test_candidate_version_uses_base_not_working_set(tmp_path):
    conn = db.connect(str(tmp_path / "cand-version.db"))
    try:
        _seed(conn)
        base = role_space.snapshot(
            conn, "rsi-role", kind="evolution", source="baseline",
            status="active")
        working = config.AGENTS_DIR / "rsi-role" / "notes/memory/cards/working.md"
        working.parent.mkdir(parents=True, exist_ok=True)
        working.write_text("daily working set", encoding="utf-8")
        cand = proposals.create_candidate(
            conn, "rsi-role", cycle_id="C-1",
            edits=[{
                "operator": "append_principle", "tier": "autonomous",
                "target": "principles", "content_md": "新增准则",
                "portrait_refs": ["responsibilities[0]"],
                "diagnosis_ref": "verification_discipline",
                "predicted_effect": {"dimension": "verification_discipline"},
            }],
            base_version=base["version"])
        version = rsi.candidate_version_snapshot(conn, cand["id"])
        manifest = role_space.get_manifest(conn, "rsi-role", version["version"])
        paths = {x["path"] for x in manifest["files"]}
        assert "PRINCIPLES.md" in paths
        assert "notes/memory/cards/working.md" not in paths
    finally:
        conn.close()


_PROMOTION_FAMILIES = ("success", "failure", "rework", "handoff")


def _suite_item(i: int, split: str, family: str) -> dict:
    return {
        "item_id": f"I-{split}-{i}", "split": split, "family": family,
        "knowledge_should_fire": family != "negative_transfer",
        "prompt": {"task_title": f"t{i}"},
        "verifier": {"checks": [{"id": "c", "cmd": "true",
                                 "expect_exit": 0, "weight": 1}]},
    }


def _promotion_suite(suite_id: str) -> None:
    eval_suite.create_suite(
        suite_id, gate="promotion", primary_metric="first_pass_acceptance",
        guardrails={"max_cost_ratio": 1.5})
    for i in range(8):
        eval_suite.add_item(
            suite_id,
            _suite_item(i, "held_in", _PROMOTION_FAMILIES[i % 4]))
    for i in range(8):
        eval_suite.add_item(
            suite_id, _suite_item(100 + i, "held_out", "negative_transfer"))
    eval_suite.freeze(suite_id)


def test_eval_promote_is_required_before_pending(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_EVAL_DIR", tmp_path / "eval")
    _promotion_suite("ready")
    conn = db.connect(str(tmp_path / "promote-eval.db"))
    try:
        _seed(conn)
        cand = proposals.create_candidate(conn, "rsi-role", cycle_id="C-1",
                                          edits=[_edit()])
        proposals.transition_candidate(conn, cand["id"], "evaluating")
        report = role_eval.evaluate(
            conn, role_slug="rsi-role", suite_id="ready",
            candidate_version=2, baseline_version=1,
            candidate_id=cand["id"],
            replay_fn=lambda item, version: {
                "score": 1.0 if version == 2 else 0.5})
        assert report["verdict"] == "promote"
        row = conn.execute(
            "SELECT status, eval_id FROM proposals WHERE id=?",
            (cand["id"],)).fetchone()
        assert row["status"] == "pending"
        assert row["eval_id"] == report["run_id"]
    finally:
        conn.close()


def test_smoke_suite_gain_stays_shadow_only(tmp_path, monkeypatch):
    """8+8 smoke can measure a gain but never qualifies a production pilot."""
    monkeypatch.setattr(config, "ROLE_EVAL_DIR", tmp_path / "eval")
    eval_suite.create_suite("smoke")  # default gate: startup smoke
    for i in range(8):
        eval_suite.add_item("smoke", _suite_item(i, "held_in", f"fam-{i}"))
    for i in range(8):
        eval_suite.add_item(
            "smoke", _suite_item(100 + i, "held_out", f"fam-{100 + i}"))
    eval_suite.freeze("smoke")
    conn = db.connect(str(tmp_path / "shadow-eval.db"))
    try:
        _seed(conn)
        cand = proposals.create_candidate(conn, "rsi-role", cycle_id="C-1",
                                          edits=[_edit()])
        proposals.transition_candidate(conn, cand["id"], "evaluating")
        report = role_eval.evaluate(
            conn, role_slug="rsi-role", suite_id="smoke",
            candidate_version=2, baseline_version=1,
            candidate_id=cand["id"],
            replay_fn=lambda item, version: {
                "score": 1.0 if version == 2 else 0.5})
        assert report["verdict"] == "inconclusive"
        assert report["reason"] == "suite_not_qualified"
        assert report["integrity"]["promotion_qualified"] is False
        row = conn.execute(
            "SELECT status FROM proposals WHERE id=?",
            (cand["id"],)).fetchone()
        assert row["status"] == "inconclusive"
    finally:
        conn.close()


def test_status_reports_shadow_only_until_a_qualified_suite_exists(
        tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_EVAL_DIR", tmp_path / "eval")
    monkeypatch.setattr(config, "ROLE_RSI_EVAL_SUITE", "smoke")
    eval_suite.create_suite("smoke")
    for i in range(8):
        eval_suite.add_item("smoke", _suite_item(i, "held_in", f"fam-{i}"))
    for i in range(8):
        eval_suite.add_item(
            "smoke", _suite_item(100 + i, "held_out", f"fam-{100 + i}"))
    eval_suite.freeze("smoke")
    conn = db.connect(str(tmp_path / "shadow-status.db"))
    try:
        _seed(conn)
        shadow = rsi.status(conn, "rsi-role")["evaluation"]
        assert shadow["suite_gate"] == "smoke"
        assert shadow["promotion_qualified"] is False
        assert shadow["shadow_only"] is True
        monkeypatch.setattr(config, "ROLE_RSI_EVAL_SUITE", "promo")
        _promotion_suite("promo")
        qualified = rsi.status(conn, "rsi-role")["evaluation"]
        assert qualified["suite_gate"] == "promotion"
        assert qualified["promotion_qualified"] is True
        assert qualified["shadow_only"] is False
    finally:
        conn.close()


def test_eval_inconclusive_stays_out_of_hitl(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_EVAL_DIR", tmp_path / "eval")
    eval_suite.create_suite("empty")
    conn = db.connect(str(tmp_path / "eval-cand.db"))
    try:
        _seed(conn)
        cand = proposals.create_candidate(conn, "rsi-role", cycle_id="C-1",
                                          edits=[_edit()])
        proposals.transition_candidate(conn, cand["id"], "evaluating")
        report = role_eval.evaluate(
            conn, role_slug="rsi-role", suite_id="empty",
            candidate_version=2, baseline_version=1,
            candidate_id=cand["id"],
            replay_fn=lambda item, version: {"score": 0.5})
        assert report["verdict"] == "inconclusive"
        row = conn.execute(
            "SELECT status, eval_id FROM proposals WHERE id=?",
            (cand["id"],)).fetchone()
        # No measured improvement: the candidate stays out of HITL.
        assert row["status"] == "inconclusive"
        assert row["eval_id"] == report["run_id"]
    finally:
        conn.close()
