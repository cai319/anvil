"""#331: an explicit publish is the execution fact; a save is only a draft.

These tests exercise the RoleSpace publish seam: saving content leaves the
publish pointer unchanged, publishing persists and verifies an immutable
manifest before moving the pointer, CAS rejects a stale/concurrent publish,
and a failed publish leaves the previous pointer usable.
"""
from __future__ import annotations

import pytest

from anvil import config, db
from anvil.services import governance, role_space, roles


@pytest.fixture(autouse=True)
def _strategy_publishing(monkeypatch):
    # Publishing is gated by #333; these tests exercise the publish seam.
    monkeypatch.setattr(config, "ROLE_RSI_STRATEGY_PUBLISHING", True)


def _seed(conn) -> None:
    roles.create(
        conn, slug="rsi-role", display_name="RSI 角色",
        definition={"runtime": {"id": "claude-code"}})
    home = config.AGENTS_DIR / "rsi-role"
    (home / "instruction.md").write_text(
        "<!-- ANVIL:CHARTER:BEGIN -->\n身份\n<!-- ANVIL:CHARTER:END -->\n"
        "<!-- ANVIL:STRATEGY:BEGIN -->\n策略 v1\n<!-- ANVIL:STRATEGY:END -->\n",
        encoding="utf-8")
    (home / "PRINCIPLES.md").write_text("准则 v1\n", encoding="utf-8")


def _conn(tmp_path):
    return db.connect(str(tmp_path / "publish.db"))


def _draft_version(conn) -> int | None:
    row = conn.execute(
        "SELECT MAX(version) AS v FROM role_versions WHERE slug='rsi-role' "
        "AND kind='config' AND status != 'deleted'").fetchone()
    return int(row["v"]) if row and row["v"] is not None else None


def test_publish_persists_verified_manifest_before_moving_pointer(tmp_path):
    conn = _conn(tmp_path)
    try:
        _seed(conn)
        result = role_space.publish(conn, "rsi-role", actor="human")

        assert result["created"] is True
        assert result["version"] > 0
        status = role_space.publish_status(conn, "rsi-role")
        pointer = status["published"]
        assert pointer["version"] == result["version"]
        assert pointer["manifest_digest"] == result["manifest_digest"]

        manifest = role_space.get_manifest(conn, "rsi-role", result["version"])
        assert manifest["manifest_hash"] == result["manifest_digest"]
        assert (role_space.version_dir("rsi-role", result["version"])
                / role_space.MANIFEST_NAME).is_file()
        assert role_space.verify_version(
            conn, "rsi-role", result["version"])["ok"] is True
    finally:
        conn.close()


def test_saving_role_content_creates_draft_without_moving_pointer(tmp_path):
    conn = _conn(tmp_path)
    try:
        _seed(conn)
        published = role_space.publish(conn, "rsi-role", actor="human")
        before = role_space.publish_status(conn, "rsi-role")
        draft_before = _draft_version(conn)

        # Human edit: a config/draft revision is recorded, live content changes.
        roles.update_profile(conn, "rsi-role", "新的系统提示", ["新职责"])

        after = role_space.publish_status(conn, "rsi-role")
        assert after["published"] == before["published"]
        assert after["published"]["version"] == published["version"]
        assert after["draft"]["version"] != published["version"]
        assert _draft_version(conn) > draft_before
        # The published snapshot content is not rewritten by the draft.
        manifest = role_space.get_manifest(conn, "rsi-role", published["version"])
        assert manifest["manifest_hash"] == published["manifest_digest"]
    finally:
        conn.close()


def test_stale_publish_is_rejected_by_cas_and_keeps_current_pointer(tmp_path):
    conn = _conn(tmp_path)
    try:
        _seed(conn)
        first = role_space.publish(conn, "rsi-role", actor="human")

        home = config.AGENTS_DIR / "rsi-role"
        (home / "PRINCIPLES.md").write_text("准则 v2\n", encoding="utf-8")
        second = role_space.publish(conn, "rsi-role", actor="human")
        assert second["version"] != first["version"]

        (home / "PRINCIPLES.md").write_text("准则 v3\n", encoding="utf-8")
        # A caller that saw v1 tries to publish after v2 already won: CAS loses.
        with pytest.raises(role_space.PublishConflict):
            role_space.publish(conn, "rsi-role", actor="human",
                               expected_version=first["version"])

        status = role_space.publish_status(conn, "rsi-role")
        assert status["published"]["version"] == second["version"]
        assert status["published"]["manifest_digest"] == second["manifest_digest"]
    finally:
        conn.close()


def test_failed_publish_leaves_previous_snapshot_usable(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    try:
        _seed(conn)
        first = role_space.publish(conn, "rsi-role", actor="human")

        home = config.AGENTS_DIR / "rsi-role"
        (home / "PRINCIPLES.md").write_text("准则 v2\n", encoding="utf-8")

        def _broken_verify(conn, slug, version):
            return {"ok": False, "checked": 0, "reason": "simulated digest mismatch"}

        original_verify = role_space.verify_version
        monkeypatch.setattr(role_space, "verify_version", _broken_verify)
        try:
            with pytest.raises(ValueError):
                role_space.publish(conn, "rsi-role", actor="human")
        finally:
            # Restore only this attribute: monkeypatch.undo() would also undo
            # the autouse data-dir isolation.
            monkeypatch.setattr(role_space, "verify_version", original_verify)

        status = role_space.publish_status(conn, "rsi-role")
        assert status["published"]["version"] == first["version"]
        assert status["published"]["manifest_digest"] == first["manifest_digest"]
        assert role_space.verify_version(
            conn, "rsi-role", first["version"])["ok"] is True
        manifest = role_space.get_manifest(conn, "rsi-role", first["version"])
        assert manifest["manifest_hash"] == first["manifest_digest"]
    finally:
        conn.close()


def test_publish_is_recorded_in_the_audit_timeline(tmp_path):
    conn = _conn(tmp_path)
    try:
        _seed(conn)
        result = role_space.publish(conn, "rsi-role", actor="human")

        rows = governance.list_audit(conn, role="rsi-role")
        published = [r for r in rows if r["action"] == "role.publish"]
        assert published, "publish must appear in the audit timeline"
        assert published[0]["payload"]["version"] == result["version"]
        assert published[0]["payload"]["manifest_digest"] == result["manifest_digest"]
    finally:
        conn.close()


def test_published_version_cannot_be_purged(tmp_path):
    conn = _conn(tmp_path)
    try:
        _seed(conn)
        published = role_space.publish(conn, "rsi-role", actor="human")
        result = role_space.purge_versions(
            conn, "rsi-role", [published["version"]], dry_run=False)
        assert result["deleted"] == []
        assert result["skipped"] == [
            {"version": published["version"], "reason": "published"}]
        assert role_space.publish_status(
            conn, "rsi-role")["published"]["version"] == published["version"]
    finally:
        conn.close()


def test_publish_pointer_table_exists_on_fresh_database(tmp_path):
    conn = _conn(tmp_path)
    try:
        tables = {row["name"] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        assert "role_publish_pointers" in tables
    finally:
        conn.close()


def test_deleting_a_published_role_clears_publish_and_observation_rows(tmp_path):
    """A sealed (published) Role can be deleted without a FOREIGN KEY failure,
    and task-scoped RSI observation identity is cleared with it."""
    conn = _conn(tmp_path)
    try:
        _seed(conn)
        role_space.publish(conn, "rsi-role", actor="human")
        conn.execute(
            "INSERT INTO rsi_observations "
            "(role_slug, task_id, completion_key, event_id, created_at) "
            "VALUES ('rsi-role','T-OLD','done:1',1,'2026-01-01T00:00:00+00:00')")
        conn.commit()

        assert roles.delete(conn, "rsi-role") is True

        assert conn.execute(
            "SELECT COUNT(*) FROM role_publish_pointers "
            "WHERE role_slug='rsi-role'").fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM rsi_observations "
            "WHERE role_slug='rsi-role'").fetchone()[0] == 0
        assert roles.get(conn, "rsi-role") is None
    finally:
        conn.close()
