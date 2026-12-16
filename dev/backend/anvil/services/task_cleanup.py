"""Task-delete filesystem cleanup plan and background execution (#453).

Task deletion commits its database transition immediately and returns.  The
potentially large workspace / worktree / log / checkpoint / sandbox cleanup is
captured before the cascade and executed by a retryable background job.  If the
job fails, :mod:`anvil.services.history_retention` orphan cleanup is the
idempotent fallback.
"""
from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Any, Callable

from .. import config
from ..db import open_conn

logger = logging.getLogger("anvil.services.task_cleanup")


def _add_unique(items: list[str], value: object) -> None:
    text = str(value or "").strip()
    if text and text not in items:
        items.append(text)


def _allowed_roots() -> tuple[str, ...]:
    names = (
        "DATA_DIR", "TASK_WORKSPACES_DIR", "AGENTS_DIR", "REPOS_DIR",
        "SANDBOX_JOBS_DIR", "SANDBOX_INSTANCES_DIR", "CHANNELS_DIR",
        "KNOWLEDGE_REPOS_DIR", "ROLE_EVAL_DIR",
    )
    roots: list[str] = []
    for name in names:
        value = getattr(config, name, None)
        if value:
            roots.append(str(value))
    return tuple(roots)


def _safe_path_ok(path: str) -> bool:
    text = str(path or "").strip()
    if not text or text in ("/", "\\"):
        return False
    from . import task_paths
    return task_paths.path_within_roots(text, _allowed_roots())


def capture_delete_plan(
    conn: sqlite3.Connection,
    tid: str,
    *,
    runs: list[sqlite3.Row] | list[dict] | None = None,
) -> dict:
    """Collect everything the background cleanup job needs before rows vanish."""
    from . import history_retention, task_paths, task_workspace

    tid = str(tid)
    if runs is None:
        runs = conn.execute(
            "SELECT id, role_slug, worktree_path, log_path FROM runs "
            "WHERE task_id=?", (tid,)).fetchall()
    run_rows = [dict(row) for row in runs]
    run_ids = [str(r.get("id")) for r in run_rows if r.get("id")]
    plan: dict[str, Any] = {
        "task_id": tid,
        "run_ids": run_ids,
        "workspace_paths": [],
        "worktree_paths": [],
        "log_paths": [],
        "run_home_paths": [],
        "sandbox_job_ids": [],
        "sandbox_job_dirs": [],
        "sandbox_cleanup": True,
    }

    # Workspace is only deleted for the owner task; dispatch children share the
    # source task's workspace and must not remove it.
    try:
        owner = task_workspace.owner_task_id(conn, tid)
    except Exception:  # noqa: BLE001
        owner = tid
    if owner == tid:
        row = task_workspace.get(conn, tid)
        if row and row.get("path"):
            _add_unique(plan["workspace_paths"], row["path"])
        try:
            default_path = task_workspace.path_for(tid)
        except ValueError:
            default_path = None
        if default_path is not None and default_path.exists():
            if not plan["workspace_paths"]:
                _add_unique(plan["workspace_paths"], str(default_path))
            elif str(default_path) not in plan["workspace_paths"]:
                # Only include the conventional path when its metadata belongs
                # to this task (guards against unrelated path collisions).
                meta = default_path / ".anvil" / "workspace.json"
                try:
                    import json
                    data = json.loads(meta.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    data = {}
                if not isinstance(data, dict) or data.get("task_id") in (None, tid):
                    _add_unique(plan["workspace_paths"], str(default_path))

    for run in run_rows:
        run_id = str(run.get("id") or "")
        role_slug = str(run.get("role_slug") or "")
        if run.get("worktree_path"):
            _add_unique(plan["worktree_paths"], run["worktree_path"])
        if run_id:
            candidate_wt = task_paths.run_worktree_path(run_id)
            if candidate_wt.exists():
                _add_unique(plan["worktree_paths"], str(candidate_wt))
        if run.get("log_path"):
            _add_unique(plan["log_paths"], run["log_path"])
        if role_slug and run_id:
            candidate_log = task_paths.run_log_path(role_slug, run_id)
            if candidate_log.exists():
                _add_unique(plan["log_paths"], str(candidate_log))
            home = task_paths.run_home_path(role_slug, run_id)
            if home.exists():
                _add_unique(plan["run_home_paths"], str(home))

    try:
        for row in conn.execute(
                "SELECT id FROM sandbox_jobs WHERE task_id=?", (tid,)).fetchall():
            job_id = str(row["id"])
            plan["sandbox_job_ids"].append(job_id)
            job_dir = Path(config.SANDBOX_JOBS_DIR) / job_id
            _add_unique(plan["sandbox_job_dirs"], str(job_dir))
    except sqlite3.OperationalError:
        pass

    try:
        db_path = history_retention._conn_file_path(conn)
        graph_path = history_retention.resolve_graph_db_path(db_path)
        if graph_path:
            plan["graph_db_path"] = graph_path
    except Exception:  # noqa: BLE001
        pass
    return plan


def remove_path(path: str | Path) -> bool:
    """Remove one file/directory strictly (raising on failure, idempotent)."""
    from . import task_paths
    target = Path(path)
    if not target.exists() and not target.is_symlink():
        return False
    if target.is_symlink() or target.is_file():
        return task_paths.unlink_file_strict(target)
    return task_paths.remove_tree_strict(target)


def execute_delete_cleanup_plan(
    payload: dict,
    *,
    db_path: str | None = None,
    graph_db_path: str | None = None,
    timeout_check: Callable[[], None] | None = None,
) -> dict:
    """Execute a captured cleanup plan; raises when any removal fails so the
    background job is visible as failed and can be retried."""
    payload = payload if isinstance(payload, dict) else {}
    task_id = str(payload.get("task_id") or "")
    result: dict[str, Any] = {
        "task_id": task_id,
        "removed": [],
        "missing": [],
        "checkpoints": {},
        "sandbox_jobs": 0,
    }

    run_ids = [str(x) for x in (payload.get("run_ids") or []) if x]
    graph_path = graph_db_path or payload.get("graph_db_path")
    if run_ids and db_path:
        try:
            from . import history_retention
            conn = open_conn(db_path)
            try:
                result["checkpoints"] = (
                    history_retention.delete_task_run_checkpoints(
                        conn, run_ids, graph_db_path=graph_path))
            finally:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
        except Exception:  # noqa: BLE001 —— retention fallback covers failures
            logger.debug("task delete checkpoint cleanup failed task=%s",
                         task_id, exc_info=True)

    if payload.get("sandbox_cleanup") and task_id and db_path:
        try:
            from . import sandbox as sandbox_service
            conn = open_conn(db_path)
            try:
                result["sandbox_jobs"] = int(
                    sandbox_service.cleanup_task_jobs(conn, task_id) or 0)
            finally:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
        except Exception:  # noqa: BLE001 —— best-effort metadata cleanup
            logger.debug("task delete sandbox cleanup failed task=%s",
                         task_id, exc_info=True)

    paths: list[str] = []
    for key in ("sandbox_job_dirs", "log_paths", "run_home_paths",
                "worktree_paths", "workspace_paths"):
        for path in payload.get(key) or []:
            text = str(path or "").strip()
            if text and text not in paths:
                paths.append(text)

    errors: list[str] = []
    for index, path in enumerate(paths):
        if timeout_check is not None and index % 8 == 0:
            timeout_check()
        if not _safe_path_ok(path):
            continue
        try:
            if remove_path(path):
                result["removed"].append(path)
            else:
                result["missing"].append(path)
        except Exception as exc:  # noqa: BLE001 —— collect and retry whole plan
            errors.append(f"{path}: {type(exc).__name__}: {exc}")
    if errors:
        raise OSError("task delete cleanup failed: " + "; ".join(errors))
    return result
