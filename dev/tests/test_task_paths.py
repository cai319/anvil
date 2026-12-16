"""Windows-safe path helpers and cleanup allowlist (v1.87.5 hardening)."""
from __future__ import annotations

import os
import stat

from anvil.services import task_cleanup, task_paths


def test_path_within_roots_rejects_root_escape_and_sibling(tmp_path):
    root = tmp_path / "data"
    child = root / "task-workspaces" / "T1" / "work"
    sibling = tmp_path / "other"
    child.mkdir(parents=True)
    sibling.mkdir()
    assert task_paths.path_within_roots(child, [root]) is True
    assert task_paths.path_within_roots(root, [root]) is False
    assert task_paths.path_within_roots(sibling, [root]) is False
    assert task_paths.path_within_roots(child / ".." / ".." / "..", [root]) is False


def test_remove_tree_strict_removes_readonly_nested_tree(tmp_path):
    target = tmp_path / "tree"
    nested = target / "a" / "b"
    nested.mkdir(parents=True)
    file_path = nested / "readonly.txt"
    file_path.write_text("x", encoding="utf-8")
    try:
        os.chmod(file_path, stat.S_IREAD)
    except OSError:
        pass
    assert task_paths.remove_tree_strict(target) is True
    assert not target.exists()
    assert task_paths.remove_tree_strict(target) is False


def test_task_cleanup_allowlist_limits_paths_to_configured_roots(tmp_path,
                                                                monkeypatch):
    from anvil import config

    data = tmp_path / "data"
    agents = data / "agents"
    workspaces = data / "task-workspaces"
    for path in (data, agents, workspaces):
        path.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", agents)
    monkeypatch.setattr(config, "TASK_WORKSPACES_DIR", workspaces)
    ok_path = workspaces / "T1" / "work"
    ok_path.mkdir(parents=True)
    assert task_cleanup._safe_path_ok(str(ok_path)) is True
    assert task_cleanup._safe_path_ok(str(data)) is False
    assert task_cleanup._safe_path_ok(str(tmp_path / "outside")) is False
