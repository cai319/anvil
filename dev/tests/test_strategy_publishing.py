"""Strategy publishing defaults off and is gated at every apply/publish entry (#333).

Knowledge-card evolution stays available; only Strategy content (principles,
instruction strategy block, playbooks) is gated. Disabled attempts must audit
and leave the Role content untouched, even when the service is called directly.
"""
from __future__ import annotations

import pytest

from anvil import config, db
from anvil.services import features, memory, proposals, role_space, roles, rsi
from anvil.util import now_iso

BLOCKED_ACTION = "rsi.strategy_publish_blocked"


def _seed(conn, slug: str = "rsi-role") -> None:
    roles.create(conn, slug=slug, display_name="RSI",
                 definition={"runtime": {"id": "claude-code"},
                             "rsi": {"enabled": True},
                             "responsibilities": ["backend"]})
    home = config.AGENTS_DIR / slug
    (home / "instruction.md").write_text(
        "<!-- ANVIL:CHARTER:BEGIN -->\n身份\n<!-- ANVIL:CHARTER:END -->\n"
        "<!-- ANVIL:STRATEGY:BEGIN -->\n策略 v1\n<!-- ANVIL:STRATEGY:END -->\n",
        encoding="utf-8")
    (home / "PRINCIPLES.md").write_text("旧准则\n", encoding="utf-8")


def _card_edit(**kw) -> dict:
    base = {
        "operator": "append_knowledge_card", "tier": "autonomous",
        "target": "memory_card",
        "path": "notes/memory/cards/rsi-new.md",
        "content_md": "先跑验收再提交",
        "portrait_refs": ["responsibilities[0]"],
        "diagnosis_ref": "verification_discipline",
        "predicted_effect": {"dimension": "verification_discipline"},
    }
    base.update(kw)
    return base


def _principle_edit(**kw) -> dict:
    base = {
        "operator": "append_principle", "tier": "human_approval",
        "target": "principles", "content_md": "提交前必须跑验收。",
        "portrait_refs": ["responsibilities[0]"],
        "diagnosis_ref": "verification_discipline",
        "predicted_effect": {"dimension": "verification_discipline"},
    }
    base.update(kw)
    return base


def _pending_candidate(conn, role: str, edit: dict) -> dict:
    base = role_space.snapshot(conn, role, kind="evolution", source="baseline",
                               status="active")
    cand = proposals.create_candidate(
        conn, role, cycle_id="C-1", edits=[edit],
        tier="human_approval", base_version=base["version"])
    return proposals.transition_candidate(conn, cand["id"], "pending")


def _promote_eval(conn, role: str, candidate_id: str) -> None:
    rid = f"E-{candidate_id}"
    baseline = role_space.baseline_snapshot(conn, role)
    if baseline is None:
        role_space.snapshot(conn, role, kind="evolution", source="baseline",
                            status="active")
        baseline = role_space.baseline_snapshot(conn, role)
    baseline_digest = (baseline or {}).get("content_digest") or "sha256:none"
    conn.execute(
        "INSERT INTO eval_runs (id, role_slug, candidate_id, suite_id, "
        "baseline_digest, candidate_digest, suite_digest, eval_config_digest, "
        "verdict, status, created_at, finished_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (rid, role, candidate_id, "", baseline_digest, "sha256:candidate",
         "sha256:suite", "sha256:config", "promote", "done",
         now_iso(), now_iso()))
    conn.commit()
    proposals.attach_eval(conn, candidate_id, rid)


def _blocked_audits(conn) -> list:
    return conn.execute(
        "SELECT role_slug, payload_json FROM audit WHERE action=?",
        (BLOCKED_ACTION,)).fetchall()


@pytest.fixture(autouse=True)
def _rsi_enabled(monkeypatch):
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)
    # Production default: Strategy publishing off.
    monkeypatch.setattr(config, "ROLE_RSI_STRATEGY_PUBLISHING", False)


def test_strategy_publishing_flag_defaults_off(tmp_path):
    conn = db.connect(str(tmp_path / "flags.db"))
    try:
        flag = {f["key"]: f for f in features.list_flags(conn)}[
            "role_rsi_strategy_publishing"]
        assert flag["default"] is False
        assert flag["value"] is False
        assert flag["category"] == "evolution"
    finally:
        conn.close()


def test_promote_rejects_strategy_edit_when_disabled(tmp_path):
    conn = db.connect(str(tmp_path / "block-strategy.db"))
    try:
        _seed(conn)
        cand = _pending_candidate(conn, "rsi-role", _principle_edit())
        with pytest.raises(ValueError, match="strategy publishing is disabled"):
            rsi.promote_candidate(conn, cand["id"], actor="human")
        home = config.AGENTS_DIR / "rsi-role"
        assert (home / "PRINCIPLES.md").read_text(encoding="utf-8") == "旧准则\n"
        audits = _blocked_audits(conn)
        assert len(audits) == 1
        assert "rsi-role" in (audits[0]["payload_json"] or "")
        # Candidate is untouched, still awaiting a future published apply.
        assert proposals.get_candidate(conn, cand["id"])["status"] == "pending"
    finally:
        conn.close()


def test_promote_still_applies_knowledge_card_when_disabled(tmp_path):
    conn = db.connect(str(tmp_path / "allow-card.db"))
    try:
        _seed(conn)
        cand = _pending_candidate(conn, "rsi-role", _card_edit())
        _promote_eval(conn, "rsi-role", cand["id"])
        version = rsi.promote_candidate(conn, cand["id"], actor="human")
        card = (config.AGENTS_DIR / "rsi-role"
                / "notes/memory/cards/rsi-new.md")
        assert "先跑验收再提交" in card.read_text(encoding="utf-8")
        assert version["status"] == "active"
        assert proposals.get_candidate(conn, cand["id"])["status"] == "applied"
        assert _blocked_audits(conn) == []
    finally:
        conn.close()


def test_write_instruction_rejected_and_audited_when_disabled(tmp_path):
    conn = db.connect(str(tmp_path / "block-instruction.db"))
    try:
        _seed(conn)
        home = config.AGENTS_DIR / "rsi-role"
        content = (
            "<!-- ANVIL:CHARTER:BEGIN -->\n身份\n<!-- ANVIL:CHARTER:END -->\n"
            "<!-- ANVIL:STRATEGY:BEGIN -->\n策略 v2\n"
            "<!-- ANVIL:STRATEGY:END -->\n")
        with pytest.raises(ValueError, match="strategy publishing is disabled"):
            memory.write_instruction(conn, "rsi-role", content)
        assert "策略 v1" in (home / "instruction.md").read_text(encoding="utf-8")
        assert len(_blocked_audits(conn)) == 1
    finally:
        conn.close()


def test_write_principles_rejected_and_audited_when_disabled(tmp_path):
    conn = db.connect(str(tmp_path / "block-principles.db"))
    try:
        _seed(conn)
        home = config.AGENTS_DIR / "rsi-role"
        with pytest.raises(ValueError, match="strategy publishing is disabled"):
            memory.write_principles(conn, "rsi-role", "新准则", mode="replace")
        assert (home / "PRINCIPLES.md").read_text(encoding="utf-8") == "旧准则\n"
        assert len(_blocked_audits(conn)) == 1
    finally:
        conn.close()


def test_strategy_promotion_applies_when_publishing_enabled(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_RSI_STRATEGY_PUBLISHING", True)
    conn = db.connect(str(tmp_path / "allow-strategy.db"))
    try:
        _seed(conn)
        cand = _pending_candidate(conn, "rsi-role", _principle_edit())
        _promote_eval(conn, "rsi-role", cand["id"])
        version = rsi.promote_candidate(conn, cand["id"], actor="human")
        assert "提交前必须跑验收" in (
            config.AGENTS_DIR / "rsi-role" / "PRINCIPLES.md"
        ).read_text(encoding="utf-8")
        assert version["status"] == "active"
        assert _blocked_audits(conn) == []
    finally:
        conn.close()


def test_role_publish_allowed_when_strategy_publishing_disabled(tmp_path):
    """A human/administrative freeze is not a Strategy-candidate apply (#333)."""
    conn = db.connect(str(tmp_path / "allow-publish.db"))
    try:
        _seed(conn)
        published = role_space.publish(conn, "rsi-role", actor="human")
        assert published["version"] >= 1
        status = role_space.publish_status(conn, "rsi-role")
        assert status["published"]["version"] == published["version"]
        assert conn.execute(
            "SELECT COUNT(*) FROM role_versions WHERE kind='published'"
        ).fetchone()[0] == 1
        assert _blocked_audits(conn) == []
    finally:
        conn.close()


def test_migration_refuses_before_archiving_when_disabled(tmp_path):
    conn = db.connect(str(tmp_path / "migrate.db"))
    try:
        home = config.AGENTS_DIR / "mig-role"
        home.mkdir(parents=True)
        (home / "MEMORY.md").write_text(
            "## 工作准则\n- 提交前必须跑验收\n", encoding="utf-8")
        with pytest.raises(ValueError, match="strategy publishing is disabled"):
            memory.migrate_memory_file(conn, "mig-role", dry_run=False)
        assert not (home / "memory" / "archive").exists()
    finally:
        conn.close()
