"""Shared helpers for the task service package (#190).

Low-level constants, audit emission, and path/ignore helpers used by more
than one responsibility module. Not part of the public service surface.
"""
from __future__ import annotations

import fnmatch
import sqlite3
import subprocess
from pathlib import Path

from ... import config
from ...util import (ConflictError, read_text_file, safe_repo_segment,
                     validate_repo_name)
from .. import ledger

LEASE_SECONDS = 1800  # design §5.5 租期 30 分钟
TERMINAL_TASK_STATUSES = ("done", "closed")
NON_TERMINAL_TASK_STATUSES = ("todo", "in_progress", "in_review")

# P2#6 预留：M1 用内置 deny 清单；M2 三交集 = scope_paths ∩ role access ∩ .anvilignore。
DENIED_PREFIXES = (".anvil/", ".git/", ".env", "secrets/")

def _is_anvil_managed(path: str) -> bool:
    p = path[2:] if path.startswith("./") else path
    # 只排除投影产物与沙箱 HOME；其余 `.anvil/` 仍是受保护目录（改它必须被拒）。
    return (p in ("CLAUDE.md", "AGENTS.md", "GEMINI.md", ".mcp.json")
            or p.startswith((".claude/", ".gemini/", ".anvil/home/")))

def _init_role_claims(conn: sqlite3.Connection, tid: str, roles: list[str], now: str) -> None:
    for role in roles:
        conn.execute(
            "INSERT OR IGNORE INTO task_role_claims (task_id, role_slug, status, updated_at) "
            "VALUES (?,?,?,?)",
            (tid, role, "pending", now),
        )

def _audit(conn: sqlite3.Connection, role: str | None, task_id: str, action: str, payload: dict | None = None) -> None:
    ledger.emit(
        conn, f"audit.{action}", task_id=task_id,
        actor_type="human" if role == "human" else ("role" if role else "system"),
        actor=role, payload=payload or {}, mirror_audit=True, audit_action=action,
    )

def _denied(path: str, patterns: list[str] | None = None) -> bool:
    p = path[2:] if path.startswith("./") else path
    for prefix in (patterns or DENIED_PREFIXES):
        if "/" in prefix or "*" in prefix or "?" in prefix:
            if fnmatch.fnmatchcase(p, prefix):
                return True
        if p == prefix or p.startswith(prefix.rstrip("/") + "/"):
            return True
        if ("/" + prefix) in p:
            return True
    return False

def _validate_task_repo(*, repo: str | None = None,
                        source_repo: str | None = None) -> None:
    """任务仓库名入口校验：拒绝 `.`/`..`/绝对/穿越路径（与产物门禁一致）。"""
    for label, value in (("repo", repo), ("source_repo", source_repo)):
        try:
            validate_repo_name(value, label=label)
        except ValueError as exc:
            raise ConflictError(str(exc)) from exc

def _ignore_patterns(t: dict) -> list[str]:
    """`.anvilignore`（仓库根 + 数据目录）叠加内置 deny 清单。"""
    patterns = list(DENIED_PREFIXES)
    bases: list[Path] = [config.DATA_DIR]
    if t.get("repo"):
        bases.insert(0, config.REPOS_DIR / safe_repo_segment(t["repo"]))
    for base in bases:
        p = base / ".anvilignore"
        try:
            lines = read_text_file(p).splitlines()
        except OSError:
            continue
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            patterns.append(line)
    return patterns

def _git_lines(root: Path, args: list[str]) -> list[str]:
    try:
        r = subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=20
        )
        return (r.stdout or "").splitlines() if r.returncode == 0 else []
    except Exception:  # noqa: BLE001
        return []

def _collect_changed_paths(conn: sqlite3.Connection, t: dict, role: str | None,
                           provided: list[str] | None = None) -> list[str]:
    """合并 Agent 自报 + worktree 的 git status + 分支相对 base 的 diff。"""
    changed: set[str] = {p for p in (provided or []) if p}

    # worktree 未提交改动
    run = conn.execute(
        "SELECT worktree_path FROM runs WHERE task_id=? AND role_slug=? "
        "ORDER BY started_at DESC LIMIT 1", (t["id"], role or "")
    ).fetchone()
    wt = Path(run["worktree_path"]) if run and run["worktree_path"] else None
    if wt and wt.exists():
        # -uall 展开未跟踪目录为具体文件，避免 "src/" 这种目录级路径掩盖越界判断。
        for line in _git_lines(wt, ["status", "--porcelain", "-uall"]):
            path = line[3:] if len(line) > 3 else ""
            if " -> " in path:  # rename: old -> new
                path = path.split(" -> ", 1)[1]
            if path:
                changed.add(path.strip().strip('"'))

    # 已提交改动：base...agent/<slug>/<task>
    repo_name = t.get("repo")
    base = t.get("base_branch")
    if repo_name and base and role:
        repo = config.REPOS_DIR / safe_repo_segment(repo_name)
        branch = f"agent/{role}/{t['id']}"
        if (repo / ".git").exists():
            for path in _git_lines(repo, ["diff", "--name-only", f"{base}...{branch}"]):
                if path.strip():
                    changed.add(path.strip())
    return sorted(p for p in changed if not _is_anvil_managed(p))

def _in_scope(path: str, scope: list[str], access: list[str] | None = None) -> bool:
    # access 参数为三交集预留（M2：scope ∩ role access ∩ .anvilignore），M1 暂不启用。
    if not scope:
        return True
    return any(fnmatch.fnmatchcase(path, pat) for pat in scope)
