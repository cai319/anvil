"""Shared runtime path discovery for runs, task cleanup and retention.

A run's disposable artifacts use three conventional locations; keeping the
naming/root formulas here prevents task-delete cleanup and history retention
from drifting when discovering the same workspace/worktree/log/run-home paths.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path

from .. import config

RUN_LOG_PREFIX = "run-"
RUN_LOG_SUFFIX = ".log"


def worktrees_root(data_dir: str | Path | None = None) -> Path:
    return Path(config.DATA_DIR if data_dir is None else data_dir) / "worktrees"


def run_worktree_path(run_id: str, *,
                      data_dir: str | Path | None = None) -> Path:
    return worktrees_root(data_dir) / str(run_id)


def run_log_filename(run_id: str) -> str:
    return f"{RUN_LOG_PREFIX}{run_id}{RUN_LOG_SUFFIX}"


def run_id_from_log_name(name: str) -> str | None:
    if not (name.startswith(RUN_LOG_PREFIX) and name.endswith(RUN_LOG_SUFFIX)):
        return None
    return name[len(RUN_LOG_PREFIX):-len(RUN_LOG_SUFFIX)]


def run_log_path(role_slug: str, run_id: str, *,
                 agents_dir: str | Path | None = None) -> Path:
    root = Path(config.AGENTS_DIR if agents_dir is None else agents_dir)
    return root / str(role_slug) / "logs" / run_log_filename(str(run_id))


def run_homes_root(role_slug: str, *,
                   agents_dir: str | Path | None = None) -> Path:
    from . import role_space
    root = Path(config.AGENTS_DIR if agents_dir is None else agents_dir)
    return root / str(role_slug) / role_space.RUN_HOMES_DIRNAME


def run_home_path(role_slug: str, run_id: str, *,
                  agents_dir: str | Path | None = None) -> Path:
    return run_homes_root(role_slug, agents_dir=agents_dir) / str(run_id)


def norm_path_key(path: str | Path) -> str:
    """Case-normalized path key (Windows drive letters/paths are case-insensitive)."""
    return os.path.normcase(os.path.abspath(str(path)))


def path_within_roots(path: str | Path,
                      roots: tuple[str | Path, ...] | list[str | Path]) -> bool:
    """Whether ``path`` is strictly inside one of ``roots`` (case-safe)."""
    try:
        target = norm_path_key(Path(path).resolve())
    except OSError:
        return False
    for root in roots:
        try:
            root_key = norm_path_key(Path(root).resolve())
        except OSError:
            continue
        if target == root_key:
            return False
        try:
            if os.path.commonpath([target, root_key]) == root_key:
                return True
        except ValueError:
            continue
    return False


def _is_link_like(path: Path) -> bool:
    if path.is_symlink():
        return True
    checker = getattr(path, "is_junction", None)
    if callable(checker):
        try:
            return bool(checker())
        except OSError:
            return False
    return False


def _remove_link(target: Path) -> None:
    """Remove a symlink/junction itself without traversing into its target."""
    try:
        os.unlink(target)
    except OSError:
        try:
            os.rmdir(target)
        except OSError:
            os.unlink(target)


def _remove_dir_tree(root: Path) -> None:
    """Post-order removal with read-only retries; never follows directory
    symlinks/junctions inside the tree (Windows-safe)."""
    with os.scandir(root) as iterator:
        entries = list(iterator)
    for entry in entries:
        path = Path(entry.path)
        if _is_link_like(path):
            _remove_link(path)
        elif entry.is_dir(follow_symlinks=False):
            _remove_dir_tree(path)
        else:
            unlink_file_strict(path)
    try:
        os.rmdir(root)
    except OSError:
        os.chmod(root, stat.S_IWRITE | stat.S_IREAD)
        os.rmdir(root)


def remove_tree_strict(path: str | Path) -> bool:
    """Remove a directory tree with Windows read-only reparse/junction handling.

    Returns False when the path does not exist (idempotent), True after removal,
    and raises OSError on real removal failures so callers can retry/record.
    Symlinks/junctions (root or nested) are unlinked as links instead of
    traversing into their targets.
    """
    target = Path(path)
    if not target.exists() and not target.is_symlink():
        return False
    if _is_link_like(target):
        _remove_link(target)
        return True
    if target.is_file():
        return unlink_file_strict(target)
    if not target.is_dir():
        return False
    _remove_dir_tree(target)
    return True


def unlink_file_strict(path: str | Path) -> bool:
    target = Path(path)
    if not target.exists() and not target.is_symlink():
        return False
    try:
        target.unlink()
    except OSError:
        try:
            os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass
        target.unlink()
    return True
