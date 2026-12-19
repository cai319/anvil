"""v1.84.1: dynamic ``enforce`` switch for lesson consolidation.

The tooling page exposes ``lesson_consolidation_enforce`` as a regular feature
flag. Flipping it must change the live mode without a restart, keep the
env-style mode string in sync, and show the auto-approval counter on the tile.
"""
from __future__ import annotations

from anvil import config, db
from anvil.services import features, ledger, lesson_consolidation
from anvil.util import jdumps, now_iso


def _conn(tmp_path):
    return db.connect(str(tmp_path / "flag.db"))


def test_flag_toggles_mode_immediately_and_syncs_the_mode_string(tmp_path):
    conn = _conn(tmp_path)
    try:
        assert lesson_consolidation.mode() == "enforce"

        features.set_flag(conn, "lesson_consolidation_enforce", False)
        assert config.LESSON_CONSOLIDATION_ENFORCE is False
        assert config.LESSON_CONSOLIDATION_MODE == "shadow"
        assert lesson_consolidation.mode() == "shadow"

        features.set_flag(conn, "lesson_consolidation_enforce", True)
        assert config.LESSON_CONSOLIDATION_MODE == "enforce"
        assert lesson_consolidation.mode() == "enforce"

        # Toggling an unrelated flag must not move the lesson mode.
        features.set_flag(conn, "experience_capture", False)
        assert config.LESSON_CONSOLIDATION_MODE == "enforce"
    finally:
        conn.close()


def test_flag_meta_reports_auto_approvals_and_pending_reviews(tmp_path):
    conn = _conn(tmp_path)
    try:
        ledger.emit_audit(
            conn, role_slug=None, task_id=None,
            action=lesson_consolidation.CONSOLIDATION_AUDIT_ACTION,
            payload={"outcome": "auto_approved"}, now=now_iso())
        conn.execute(
            "INSERT INTO lessons (id, content, title, tldr, tags_json, "
            "fields_json, repo, status, lifecycle, created_at, "
            "consolidation_state) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("NEEDS-REVIEW", "待审经验", "待审", "摘要", jdumps([]),
             jdumps({}), "repo-a", "pending", "active", now_iso(),
             "needs_review"))
        conn.commit()

        flags = features.list_flags(conn)
        flag = next(
            item for item in flags
            if item["key"] == "lesson_consolidation_enforce")
        assert flag["meta"]["auto_approved"] == 1
        assert flag["meta"]["pending_reviews"] == 1
        assert flag["meta"]["mode"] in ("shadow", "enforce")
    finally:
        conn.close()


def test_reset_flag_restores_the_env_default(tmp_path):
    conn = _conn(tmp_path)
    try:
        features.set_flag(conn, "lesson_consolidation_enforce", False)
        assert lesson_consolidation.mode() == "shadow"

        features.reset_flag(conn, "lesson_consolidation_enforce")
        assert config.LESSON_CONSOLIDATION_MODE == "enforce"
        assert lesson_consolidation.mode() == "enforce"
    finally:
        conn.close()
