"""Shared-lesson markdown projection helpers (core layer).

The database is the source of truth; each repo's ``lessons.md`` is a
rebuildable export of the approved + active lesson set. These helpers live in
the core layer (not ``services.memory``) so migrations can rebuild the export
without importing the service layer.

Callers must treat a rebuild failure as non-fatal: a failed export never rolls
back the database change, and the next mutation or explicit reindex retries.
"""
from __future__ import annotations

import logging
import os
import sqlite3
import tempfile
from pathlib import Path

from . import config
from .util import jloads, safe_component

logger = logging.getLogger(__name__)


def safe_repo(repo: str) -> str:
    """Repo names come from the API/agent; keep them one safe path segment."""
    return safe_component(repo or "shared", fallback="shared", max_len=120)


def lesson_path(repo: str) -> Path:
    if repo in (None, "", "shared"):
        return config.DATA_DIR / "shared" / "lessons.md"
    root = Path(config.REPOS_DIR).resolve()
    path = (root / safe_repo(repo) / ".anvil" / "shared" / "lessons.md").resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise ValueError("lesson path escapes repos root") from exc
    return path


def lesson_line(row) -> str:
    tags = jloads(row["tags_json"], [])
    tag_text = " ".join(f"#{t}" for t in tags)
    source = f" (source: {row['source_task']})" if row["source_task"] else ""
    trailing = f" {tag_text}" if tag_text else ""
    return f"- {row['content']}{trailing}{source}"


def atomic_write_text(target: Path, text: str) -> None:
    """Same-directory temp file + ``os.replace``; readers never see a half file."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        prefix=".lessons-", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def rebuild_lesson_file(conn: sqlite3.Connection, repo: str) -> bool:
    """Rebuild one repo's ``lessons.md`` from approved + active rows."""
    normalized = str(repo or "shared")
    target = lesson_path(normalized)
    rows = [
        row for row in conn.execute(
            "SELECT * FROM lessons WHERE status='approved' AND lifecycle='active' "
            "ORDER BY COALESCE(approved_at, created_at), id"
        ).fetchall()
        if str(row["repo"] or "shared") == normalized
    ]
    if not rows and not target.exists():
        return True
    text = "\n".join(lesson_line(row) for row in rows)
    atomic_write_text(target, text + "\n" if text else "")
    return True


def rebuild_lesson_file_safe(conn: sqlite3.Connection, repo: str) -> bool:
    """Rebuild but only log failures: the database remains the source of truth."""
    try:
        return rebuild_lesson_file(conn, repo)
    except Exception:  # noqa: BLE001 —— export failure must not affect DB state
        logger.warning("lesson projection rebuild failed for repo %s",
                       repo, exc_info=True)
        return False


def lesson_repos_with_files() -> set[str]:
    repos: set[str] = set()
    if lesson_path("shared").exists():
        repos.add("shared")
    root = Path(config.REPOS_DIR)
    if root.exists():
        for path in root.glob("*/.anvil/shared/lessons.md"):
            repos.add(path.parents[2].name)
    return repos


def rebuild_all_lesson_files(conn: sqlite3.Connection) -> bool:
    """Rebuild every affected repo once (migration cleanup of stale lines)."""
    rows = conn.execute("SELECT DISTINCT repo FROM lessons").fetchall()
    repos = {str(row["repo"] or "shared") for row in rows}
    repos |= lesson_repos_with_files()
    ok = True
    for repo in sorted(repos):
        ok = rebuild_lesson_file_safe(conn, repo) and ok
    return ok


__all__ = [
    "atomic_write_text",
    "lesson_line",
    "lesson_path",
    "lesson_repos_with_files",
    "rebuild_all_lesson_files",
    "rebuild_lesson_file",
    "rebuild_lesson_file_safe",
    "safe_repo",
]
