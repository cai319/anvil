"""Shared runtime path discovery for runs, task cleanup and retention.

A run's disposable artifacts use three conventional locations; keeping the
naming/root formulas here prevents task-delete cleanup and history retention
from drifting when discovering the same workspace/worktree/log/run-home paths.
"""
from __future__ import annotations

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
