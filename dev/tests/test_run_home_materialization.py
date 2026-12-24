"""#445: idempotent pinned snapshot run-home materialization (ADR-0021).

The per-run home must be materialized once per role snapshot version+digest,
re-verified on reuse, and still fail closed when the snapshot is missing or
drifted. Live role files are never a fallback.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil

import pytest

from anvil import config, db, diagnostics
from anvil.services import role_space, roles, runs


def _enable_pinning(monkeypatch):
    monkeypatch.setattr(config, "ROLE_SNAPSHOT_PINNING_ENABLED", True)
    monkeypatch.setattr(config, "ROLE_RSI_STRATEGY_PUBLISHING", True)


def _seed(conn, slug: str = "rsi-role") -> None:
    roles.create(
        conn, slug=slug, display_name="RSI 角色",
        definition={"runtime": {"id": "claude-code"},
                    "rsi": {"enabled": True}})
    home = config.AGENTS_DIR / slug
    (home / "instruction.md").write_text(
        "<!-- ANVIL:CHARTER:BEGIN -->\n身份 v1\n<!-- ANVIL:CHARTER:END -->\n"
        "<!-- ANVIL:STRATEGY:BEGIN -->\n策略 v1\n<!-- ANVIL:STRATEGY:END -->\n",
        encoding="utf-8")
    (home / "PRINCIPLES.md").write_text("准则 v1\n", encoding="utf-8")
    (home / "profile.yaml").write_text("slug: rsi-role\n", encoding="utf-8")


def _setup(tmp_path, monkeypatch):
    _enable_pinning(monkeypatch)
    conn = db.connect(str(tmp_path / "pin.db"))
    _seed(conn)
    published = role_space.publish(conn, "rsi-role", actor="human")
    run = runs.create_run(conn, "rsi-role", None, prompt="hello")
    return conn, published, run


def test_same_run_home_is_materialized_once_and_marker_identifies_snapshot(
        tmp_path, monkeypatch):
    conn, published, run = _setup(tmp_path, monkeypatch)
    try:
        calls = {"copy": 0, "write": 0}
        orig_copy = role_space._copy_unversioned_home
        orig_write = role_space._write_role_file

        def copy(source, target):
            calls["copy"] += 1
            return orig_copy(source, target)

        def write(home, rel, data):
            calls["write"] += 1
            return orig_write(home, rel, data)

        monkeypatch.setattr(role_space, "_copy_unversioned_home", copy)
        monkeypatch.setattr(role_space, "_write_role_file", write)

        first = role_space.run_home_for_row(conn, run)
        assert calls == {"copy": 1, "write": 2}
        marker = json.loads(
            (first / role_space.RUN_HOME_MARKER_NAME).read_text(encoding="utf-8"))
        assert marker["role"] == "rsi-role"
        assert marker["version"] == published["version"]
        assert marker["digest"] == published["manifest_digest"]

        second = role_space.run_home_for_row(conn, run)
        assert second == first
        assert calls == {"copy": 1, "write": 2}
        assert (second / "instruction.md").is_file()
        assert (second / "PRINCIPLES.md").read_text(encoding="utf-8") == "准则 v1\n"
        assert (second / "profile.yaml").is_file()
    finally:
        conn.close()


def test_reuse_fails_closed_when_snapshot_is_missing_or_drifts(
        tmp_path, monkeypatch):
    conn, published, run = _setup(tmp_path, monkeypatch)
    try:
        home = role_space.run_home_for_row(conn, run)
        assert (home / role_space.RUN_HOME_MARKER_NAME).is_file()

        # Manifest drift after materialization: the run home marker is still
        # present, but reuse must re-verify the digest and refuse.
        manifest_path = (
            role_space.version_dir("rsi-role", published["version"])
            / role_space.MANIFEST_NAME)
        original = manifest_path.read_text(encoding="utf-8")
        tampered = json.loads(original)
        tampered["files"][0]["sha256"] = "0" * 64
        manifest_path.write_text(json.dumps(tampered), encoding="utf-8")
        with pytest.raises(role_space.SnapshotUnavailable):
            role_space.run_home_for_row(conn, run)

        # Manifest unreadable is also missing/drift (fail closed).
        manifest_path.unlink()
        with pytest.raises(role_space.SnapshotUnavailable):
            role_space.run_home_for_row(conn, run)

        # Snapshot row gone (purged) fails closed even with a cached home.
        manifest_path.write_text(original, encoding="utf-8")
        conn.execute(
            "UPDATE role_versions SET status='deleted' WHERE slug=? AND version=?",
            ("rsi-role", published["version"]))
        conn.commit()
        with pytest.raises(role_space.SnapshotUnavailable):
            role_space.run_home_for_row(conn, run)

        # Explicit digest mismatch fails closed too.
        with pytest.raises(role_space.SnapshotUnavailable):
            role_space.ensure_run_home(
                conn, "rsi-role", published["version"], "sha256:bad", run["id"])
    finally:
        conn.close()


def test_drifted_run_home_is_rebuilt_from_verified_snapshot(
        tmp_path, monkeypatch):
    conn, published, run = _setup(tmp_path, monkeypatch)
    try:
        calls = {"copy": 0}
        orig_copy = role_space._copy_unversioned_home

        def copy(source, target):
            calls["copy"] += 1
            return orig_copy(source, target)

        monkeypatch.setattr(role_space, "_copy_unversioned_home", copy)

        home = role_space.run_home_for_row(conn, run)
        assert calls["copy"] == 1
        # Corrupt a materialized versioned file; reuse must detect drift,
        # re-materialize from the verified snapshot, and restore content.
        (home / "instruction.md").write_text("TAMPERED\n", encoding="utf-8")
        rebuilt = role_space.run_home_for_row(conn, run)
        assert rebuilt == home
        assert calls["copy"] == 2
        assert "身份 v1" in (home / "instruction.md").read_text(encoding="utf-8")
        assert published["manifest_digest"] == json.loads(
            (home / role_space.RUN_HOME_MARKER_NAME).read_text(encoding="utf-8")
        )["digest"]
    finally:
        conn.close()


def test_marker_version_mismatch_rematerializes_without_using_stale_home(
        tmp_path, monkeypatch):
    conn, published, run = _setup(tmp_path, monkeypatch)
    try:
        home = role_space.run_home_for_row(conn, run)
        marker_path = home / role_space.RUN_HOME_MARKER_NAME
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
        stale_marker = dict(marker, version=int(marker["version"]) + 1)
        marker_path.write_text(json.dumps(stale_marker), encoding="utf-8")

        calls = {"copy": 0}
        orig_copy = role_space._copy_unversioned_home

        def copy(source, target):
            calls["copy"] += 1
            return orig_copy(source, target)

        monkeypatch.setattr(role_space, "_copy_unversioned_home", copy)
        rebuilt = role_space.run_home_for_row(conn, run)
        assert rebuilt == home
        assert calls["copy"] == 1
        refreshed = json.loads(marker_path.read_text(encoding="utf-8"))
        assert refreshed["version"] == published["version"]
        assert refreshed["digest"] == published["manifest_digest"]
    finally:
        conn.close()


def test_reuse_rebuilds_when_extra_unmanifested_versioned_file_is_injected(
        tmp_path, monkeypatch):
    conn, published, run = _setup(tmp_path, monkeypatch)
    try:
        calls = {"copy": 0}
        orig_copy = role_space._copy_unversioned_home

        def copy(source, target):
            calls["copy"] += 1
            return orig_copy(source, target)

        monkeypatch.setattr(role_space, "_copy_unversioned_home", copy)
        home = role_space.run_home_for_row(conn, run)
        assert calls["copy"] == 1
        extra = home / "playbooks" / "injected.md"
        extra.parent.mkdir(parents=True, exist_ok=True)
        extra.write_text("not in manifest\n", encoding="utf-8")
        card_extra = home / "notes" / "memory" / "cards" / "injected.md"
        card_extra.parent.mkdir(parents=True, exist_ok=True)
        card_extra.write_text("not in manifest\n", encoding="utf-8")

        # Reuse must fail closed on extra versioned content and rebuild from
        # the verified snapshot, pruning the unmanifested files.
        rebuilt = role_space.run_home_for_row(conn, run)
        assert rebuilt == home
        assert calls["copy"] == 2
        assert not extra.exists()
        assert not card_extra.exists()
        manifest = role_space.get_manifest(conn, "rsi-role",
                                           published["version"])
        for item in manifest["files"]:
            assert (home / item["path"]).is_file()
        assert (home / "instruction.md").read_text(encoding="utf-8").count(
            "身份 v1") == 1
    finally:
        conn.close()


@pytest.mark.parametrize("missing", [True, False], ids=["dangling", "access-denied"])
def test_windows_skill_link_access_denied(tmp_path, monkeypatch, caplog, missing):
    # Model a SYMLINKD even on hosts without symlink privilege. Traversing the
    # entry raises EACCES in both cases. Only the actual target distinguishes them.
    source = tmp_path / "cindy"
    link = source / ".claude" / "skills" / "obsolete"
    link.mkdir(parents=True)
    relative = Path("../catalog")
    target = tmp_path / "run"
    is_link, readlink, scandir = Path.is_symlink, Path.readlink, os.scandir
    monkeypatch.setattr(Path, "is_symlink", lambda p: p == link or is_link(p))
    monkeypatch.setattr(Path, "readlink", lambda p: relative if p == link else readlink(p))

    def windows_scandir(p):
        if not isinstance(p, int) and Path(p) == link:
            raise PermissionError(13, "Permission denied")
        return scandir(p)

    monkeypatch.setattr(os, "scandir", windows_scandir)
    if missing:
        role_space._copy_unversioned_home(source, target)
        assert not (target / link.relative_to(source)).exists()
        assert "obsolete" in caplog.text
        assert str(tmp_path) not in caplog.text
    else:
        (link.parent / relative).mkdir()
        with pytest.raises(shutil.Error, match="Permission denied"):
            role_space._copy_unversioned_home(source, target)
        assert "Skipping" not in caplog.text


def test_broken_link_outside_skill_catalog_still_blocks_run_home(tmp_path, monkeypatch):
    conn, _, run = _setup(tmp_path, monkeypatch)
    try:
        home = role_space.role_home("rsi-role")
        try:
            (home / "required-config").symlink_to("missing")
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                pytest.skip("symlink privilege unavailable")
            raise
        with pytest.raises(shutil.Error):
            role_space.run_home_for_row(conn, run)
        target = role_space.run_home_path("rsi-role", run["id"])
        assert not (target / role_space.RUN_HOME_MARKER_NAME).exists()
        items = diagnostics.snapshot("ERROR", "runtime", run["id"], 10)["items"]
        assert any(item["event"] == "run_home_copy_failed" for item in items)
        assert str(tmp_path) not in json.dumps(items)
    finally:
        conn.close()
