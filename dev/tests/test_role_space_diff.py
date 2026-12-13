"""Read-only evolution version apply diff (RSI-VER-016)."""
from __future__ import annotations

from pathlib import Path

import pytest

from anvil import config, db
from anvil.services import role_space, roles


def _seed(conn):
    roles.create(conn, slug="qa", display_name="QA",
                 definition={"runtime": {"id": "claude-code"}})
    home = config.AGENTS_DIR / "qa"
    (home / "instruction.md").write_text("v1", encoding="utf-8")
    (home / "PRINCIPLES.md").write_text("p1", encoding="utf-8")
    (home / "notes/memory/cards").mkdir(parents=True, exist_ok=True)
    (home / "notes/memory/cards/target.md").write_text("target", encoding="utf-8")
    return home


def test_preview_switch_compares_target_to_published_snapshot(tmp_path):
    conn = db.connect(str(tmp_path / "diff.db"))
    try:
        home = _seed(conn)
        baseline = role_space.snapshot(
            conn, "qa", kind="evolution", source="baseline", status="active")
        # The diff compares against the published snapshot, not live files.
        published = role_space.publish(conn, "qa", actor="human")
        candidate = role_space.snapshot(
            conn, "qa", kind="evolution", source="rsi_candidate",
            status="candidate", force=True,
            files=["instruction.md", "PRINCIPLES.md",
                   "notes/memory/cards/target.md", "notes/playbooks/new.md"],
            file_overrides={
                "instruction.md": b"v2",
                "notes/playbooks/new.md": b"new playbook",
            })
        # Unversioned live files must not leak into the pointer-only diff.
        (home / "notes/memory/cards/rsi-extra.md").write_text(
            "rsi extra", encoding="utf-8")

        diff = role_space.preview_switch(conn, "qa", candidate["version"])
        assert diff["current"] == {
            "version": published["version"],
            "manifest_digest": published["manifest_digest"]}
        assert diff["target_version"] == candidate["version"]
        assert diff["target_kind"] == "evolution"
        assert diff["will_create_published"] is True
        files = {f["path"]: f for f in diff["files"]}
        assert files["instruction.md"]["status"] == "modified"
        assert files["PRINCIPLES.md"]["status"] == "unchanged"
        assert files["notes/memory/cards/target.md"]["status"] == "unchanged"
        assert files["notes/playbooks/new.md"]["status"] == "added"
        assert "notes/memory/cards/rsi-extra.md" not in files
        assert diff["retrieval"] == {"will_index_on_publish": True}
        assert diff["tools_snapshot"] is False
        assert diff["will_capture"] is True
        assert diff["charter_changed"] is False
        assert diff["manifest_hash"] == candidate["manifest_hash"]
        # Read-only: no role files changed.
        assert (home / "instruction.md").read_text(encoding="utf-8") == "v1"

        # The baseline content is already the pointer target: switching it
        # would not create a new published snapshot, and every file is
        # unchanged relative to the published snapshot.
        replay = role_space.preview_switch(conn, "qa", baseline["version"])
        assert replay["will_create_published"] is False
        assert replay["current"]["version"] == published["version"]
        assert {f["status"] for f in replay["files"]} == {"unchanged"}
    finally:
        conn.close()


def test_preview_prediction_matches_switch(tmp_path):
    conn = db.connect(str(tmp_path / "predict.db"))
    try:
        _seed(conn)
        role_space.snapshot(
            conn, "qa", kind="evolution", source="baseline", status="active")
        role_space.publish(conn, "qa", actor="human")
        candidate = role_space.snapshot(
            conn, "qa", kind="evolution", source="rsi_candidate",
            status="candidate",
            file_overrides={"instruction.md": b"v2"})
        before = role_space.preview_switch(conn, "qa", candidate["version"])
        assert before["will_create_published"] is True

        result = role_space.switch(conn, "qa", candidate["version"])
        assert result["created"] is True
        assert result["target_version"] == candidate["version"]
        assert result["version"] != candidate["version"]

        after = role_space.preview_switch(conn, "qa", candidate["version"])
        assert after["will_create_published"] is False
        assert after["current"] == {
            "version": result["version"],
            "manifest_digest": result["manifest_digest"]}
        assert {f["status"] for f in after["files"]} == {"unchanged"}
    finally:
        conn.close()


def test_preview_switch_rejects_corrupt_manifest(tmp_path):
    conn = db.connect(str(tmp_path / "corrupt.db"))
    try:
        _seed(conn)
        version = role_space.snapshot(
            conn, "qa", kind="evolution", source="baseline", status="active")
        row = conn.execute(
            "SELECT space_manifest_path FROM role_versions WHERE slug='qa' "
            "AND version=?", (version["version"],)).fetchone()
        Path(row["space_manifest_path"]).write_text('{"tampered": true}',
                                                    encoding="utf-8")
        with pytest.raises(ValueError):
            role_space.preview_switch(conn, "qa", version["version"])
    finally:
        conn.close()
