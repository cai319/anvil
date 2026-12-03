"""v1.8x one-command upgrade script."""
from __future__ import annotations

import sqlite3
from argparse import Namespace
from pathlib import Path

import pytest

from anvil.db import connect
from scripts import upgrade_to_v1_8x as up


def _v4_db(path, *, version=4):
    conn = connect(str(path))
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES "
        "('schema.version', ?, datetime('now')) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (str(version),))
    conn.commit()
    conn.close()
    return path


def _fake_migration(command, source, target, report, quarantine):
    up.backup_database(source, target)
    conn = sqlite3.connect(str(target))
    conn.execute("UPDATE settings SET value='5' WHERE key='schema.version'")
    conn.commit()
    conn.close()


def _args(tmp_path, **overrides):
    base = dict(
        data_dir=str(tmp_path), db=None, backup=None, yes=True,
        anvil_bin=None, port=0, skip_running_check=True,
    )
    base.update(overrides)
    return Namespace(**base)


def test_backup_database_is_readable(tmp_path):
    source = _v4_db(tmp_path / "anvil.db")
    backup = tmp_path / "backup.db"
    up.backup_database(source, backup)
    assert up.schema_version(backup) == 4


def test_no_backup_upgrade_deletes_original(tmp_path, monkeypatch):
    source = _v4_db(tmp_path / "anvil.db")
    monkeypatch.setattr(up, "run_migration", _fake_migration)
    result = up.upgrade(_args(tmp_path, backup=False))
    assert up.schema_version(source) == 5
    assert result["backup"] is None
    assert not list(tmp_path.glob(f"{up.BACKUP_PREFIX}*.db"))


def test_backup_upgrade_keeps_v4_copy(tmp_path, monkeypatch):
    source = _v4_db(tmp_path / "anvil.db")
    monkeypatch.setattr(up, "run_migration", _fake_migration)
    result = up.upgrade(_args(tmp_path, backup=True))
    assert up.schema_version(source) == 5
    assert result["backup"] is not None
    assert up.schema_version(Path(result["backup"])) == 4


def test_choose_backup_menu_default_is_backup(monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": "1")
    assert up.choose_backup(_args(None, backup=None, yes=False)) is True


def test_choose_backup_menu_no_backup(monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": "2")
    assert up.choose_backup(_args(None, backup=None, yes=False)) is False


def test_non_interactive_requires_explicit_flags(monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    with pytest.raises(up.UpgradeError):
        up.choose_backup(_args(None, backup=None, yes=False))


def test_migration_error_never_deletes_original(tmp_path, monkeypatch):
    source = _v4_db(tmp_path / "anvil.db")

    def boom(*args, **kwargs):
        raise up.UpgradeError("模拟迁移失败")

    monkeypatch.setattr(up, "run_migration", boom)
    with pytest.raises(up.UpgradeError):
        up.upgrade(_args(tmp_path, backup=False))
    assert source.is_file()
    assert up.schema_version(source) == 4
    assert not list(tmp_path.glob(f"{up.BACKUP_PREFIX}*.db"))


def test_post_swap_verification_failure_restores_original(tmp_path):
    source = _v4_db(tmp_path / "anvil.db")
    work = tmp_path / "work"
    work.mkdir()
    target = _v4_db(work / "anvil.db")  # deliberately not v5
    with pytest.raises(up.UpgradeError):
        up.install_target(source, target, work)
    assert source.is_file()
    assert up.schema_version(source) == 4


def test_failed_cleanup_keeps_original_copy(tmp_path, monkeypatch):
    """Even if deleting the temporary original fails, it must not be lost."""
    source = _v4_db(tmp_path / "anvil.db")
    monkeypatch.setattr(up, "run_migration", _fake_migration)
    real_unlink = Path.unlink

    def guarded(self, *args, **kwargs):
        if self.name == "original-live.db":
            raise OSError("denied")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", guarded)
    up.upgrade(_args(tmp_path, backup=False))
    assert up.schema_version(source) == 5
    kept = list(tmp_path.glob(".v18x-upgrade-*/original-live.db"))
    assert len(kept) == 1
    assert up.schema_version(kept[0]) == 4
