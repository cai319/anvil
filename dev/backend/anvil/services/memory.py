"""Memory / notes / lessons / proposals (design §8 / §9).

立场（§8.1）：**文件是真相，SQLite FTS5 是索引**。MEMORY.md / notes 由角色自主维护，
DB 里的 memories/notes 只是检索索引；写入时两者同步。

lesson 升格（§8.3）：pending → 人工审批 → approved，写入共享仓库的
`.anvil/shared/lessons.md`。approval 不再受条数阻断；shared 的 80 条是软阈值，
只统计 approved + active + ready 并提示复审。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .. import config, lesson_files, lesson_identity
from ..util import (ConflictError, jdumps, jloads, new_id, now_iso,
                    read_text_file)
from . import ledger
from . import knowledge as knowledge_service
from . import wake_context
from . import (knowledge_binding, knowledge_card, knowledge_completion,
               knowledge_repos, lesson_consolidation, repo_catalog,
               repo_knowledge)

logger = logging.getLogger(__name__)

ARCHIVE_REASONS = ("manual", "stale")


def _invalidate_repo_catalog() -> None:
    try:
        repo_catalog.invalidate_catalog()
    except Exception:  # noqa: BLE001 —— 缓存失效失败不影响知识写入
        pass


def _mark_human_todo_sync_dirty(conn: sqlite3.Connection) -> None:
    """Lesson changes feed swept HumanTodo sources; mark the sync phase dirty."""
    from .. import scheduler_dirty  # lazy: keeps import graph flat
    scheduler_dirty.mark_human_todo_sync(conn)


def invalidate_repo_catalog() -> None:
    """Public seam for the non-fatal repo-catalog cache invalidation."""
    _invalidate_repo_catalog()


# ---- MEMORY.md / notes ----------------------------------------------------


def practice_evidence_ok(conn: sqlite3.Connection, role: str | None,
                         task_id: str | None, run_id: str | None) -> bool:
    """成功实践证据：本人参与且 done 的任务，或本人的 successful run。

    - `closed` 是人工终止/取消，不是成功，不能作为证据；
    - 任务证据必须来自该角色参与（assignee/assignees/planner）的任务；
    - run 证据必须属于该角色，且其任务没有被取消。
    """
    if task_id:
        row = conn.execute(
            "SELECT status, assignee, planner FROM tasks WHERE id=?", (task_id,)
        ).fetchone()
        if row is not None and row["status"] == "done":
            if not role:
                return True
            from . import tasks as tasks_service  # 惰性导入，避免循环依赖
            if (tasks_service.is_task_participant(conn, task_id, role)
                    or row["planner"] == role):
                return True
    if run_id:
        row = conn.execute(
            "SELECT status, role_slug, task_id FROM runs WHERE id=?", (run_id,)
        ).fetchone()
        if row is not None and row["status"] == "completed" \
                and (not role or row["role_slug"] == role):
            if not row["task_id"]:
                return True  # 无任务 run（reminder/直聊）本身就是一次成功执行
            task = conn.execute(
                "SELECT status FROM tasks WHERE id=?", (row["task_id"],)
            ).fetchone()
            if task is not None and task["status"] != "closed":
                return True
    return False


def resolve_practice_status(conn: sqlite3.Connection, *,
                            role: str | None = None,
                            practice_task_id: str | None = None,
                            practice_run_id: str | None = None,
                            force: bool = False) -> str:
    if force:
        return "active"
    return "active" if practice_evidence_ok(
        conn, role, practice_task_id, practice_run_id) else "draft"


def append_memory(conn: sqlite3.Connection, role: str, content: str, *,
                  practice_task_id: str | None = None,
                  practice_run_id: str | None = None,
                  outcome: str | None = None,
                  source_knowledge: list | None = None,
                  status: str = "active",
                  durable: bool = False,
                  tags: list | None = None,
                  kind: str = "personal_lesson",
                  repo: str | None = None) -> dict:
    """写入角色记忆。

    - 默认：写一张角色经验卡（notes scope=role + notes_fts），不做全量注入；
    - `durable=True`：写 `PRINCIPLES.md` 耐久准则（≤ MEMORY_PRINCIPLES_MAX_CHARS）；
    - 相同内容（content hash）在同一角色下只保留一份，重复写入返回已有卡片。
    """
    text = (content or "").strip()
    if not text:
        raise ValueError("memory content is empty")
    if durable:
        return write_principles(conn, role, text, mode="append")

    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    existing = conn.execute(
        "SELECT id, path, status FROM notes WHERE role_slug=? AND content_hash=? "
        "AND scope='role' AND status='active' LIMIT 1",
        (role, digest),
    ).fetchone()
    if existing is not None:
        return {
            "id": existing["id"], "card_id": existing["id"],
            "role_slug": role, "content": text, "owner": role,
            "status": existing["status"], "path": existing["path"],
            "scope": "role", "cycle_key": None,
            "visibility": knowledge_service.visibility_for_scope("role"),
            "deduped": True,
        }

    # 经验卡落入 notes（文件真相 + notes_fts），默认不被整段注入。
    card_path = f"memory/cards/{new_id()}.md"
    note = write_note(
        conn, role, card_path, text,
        kind=kind if kind else "personal_lesson", scope="role",
        tags=tags or [], repo=repo, confidence=0.6, source="agent",
        practice_task_id=practice_task_id,
        practice_run_id=practice_run_id,
        outcome=outcome,
        source_knowledge=source_knowledge,
        status=status,
    )

    # legacy memories/memory_fts 仅用于兼容 anvil memory search；不再追加 MEMORY.md。
    mid = new_id()
    now = now_iso()
    title = text.splitlines()[0][:80] if text else ""
    tldr = " ".join(text.split())[:200]
    conn.execute(
        "INSERT INTO memories (id, role_slug, content, owner, created_at, title, tldr, "
        "fields_json, practice_task_id, practice_run_id, outcome, verified_at, status, "
        "source_knowledge_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            mid, role, text, role, now, title, tldr, "{}",
            practice_task_id, practice_run_id, outcome,
            now if status == "active" and (practice_task_id or practice_run_id) else None,
            status, jdumps(source_knowledge or []),
        ),
    )
    if status == "active":
        _index_fts(conn, role, text)
    conn.commit()
    return {
        **note, "id": mid, "card_id": note["id"], "owner": role,
        "deduped": False,
        "verified_at": now if status == "active" else None,
    }


def write_note(conn: sqlite3.Connection, role: str, path: str, content: str,
               *, kind: str | None = None, scope: str | None = None,
               task_id: str | None = None, source_task: str | None = None,
               tags=None, repo: str | None = None, module: str | None = None,
               slice_key: str | None = None,
               confidence: float = 0.5, mode: str = "append",
               source: str = "agent", updated_at: str | None = None,
               practice_task_id: str | None = None,
               practice_run_id: str | None = None,
               outcome: str | None = None,
               source_knowledge: list | None = None,
               status: str = "active",
               title: str | None = None, tldr: str | None = None,
               fields: dict | None = None, commit: bool = True) -> dict:
    """写角色笔记：文件 + notes 索引 + notes_fts（触发器同步）。

    - path 必须是 notes/ 下的安全相对路径；
    - scope=task 必须绑定 task_id；scope=role 可跨任务复用；
    - 一个 path 只有一行索引：append 累积文件正文后 upsert 同一行，
      replace 用新内容覆盖文件和索引；
    - 元数据只保留在文件头部的一份 `<!-- anvil: {...} -->` 注释里。
    """
    clean_path = knowledge_service.normalize_note_path(path)
    existing = conn.execute(
        "SELECT id, content, created_at, status, verified_at, title, tldr, "
        "fields_json FROM notes WHERE role_slug=? AND path=?",
        (role, clean_path)).fetchone()
    # 已验证笔记不能被无证据写入直接覆盖/降级：拒绝并提示改用草稿路径。
    if existing is not None and existing["status"] == "active" and status != "active":
        raise ValueError(
            f"note {clean_path} is already active; provide successful practice "
            "evidence, or write unverified content to a different draft path")
    rel_path = f"notes/.draft/{clean_path}" if status == "draft" else f"notes/{clean_path}"
    if mode == "replace":
        body = content
    else:
        raw = _read_home_file(role, rel_path)
        _old_meta, old_body = knowledge_service.parse_note_file(raw)
        if not old_body and existing is not None:
            # 文件缺失/为空时以索引内容为底，避免 append 丢历史。
            old_body = str(existing["content"] or "")
        body = (old_body.rstrip("\n") + "\n\n" + content.lstrip("\n")).strip() \
            if old_body else content
    body = body.strip()

    meta = knowledge_service.infer_metadata(
        conn, role, clean_path, body,
        explicit={
            "kind": kind, "scope": scope, "task_id": task_id,
            "source_task": source_task, "tags": tags, "repo": repo,
            "module": module, "confidence": confidence,
            "updated_at": updated_at,
        },
        task_id_hint=task_id, for_reindex=False)
    if kind is None and clean_path.startswith("knowledge/") and not meta.get("task_id"):
        # 无法解析任务目录：保守地不进入自动注入。
        meta["scope"] = "unclassified"
    now = updated_at or now_iso()
    meta["updated_at"] = now
    meta["slice_key"] = slice_key or None
    text = body.strip()
    card_title = str(title or "").strip() or _derive_lesson_title(text)
    card_tldr = str(tldr or "").strip() or _derive_lesson_tldr(text)
    card_fields = knowledge_card.normalize_fields(
        fields if fields is not None else (
            jloads(existing["fields_json"], {}) if existing is not None else {}))
    payload = json.dumps({
        "kind": meta["kind"], "scope": meta["scope"],
        "task_id": meta.get("task_id"), "source_task": meta.get("source_task"),
        "slice_key": meta.get("slice_key"),
        "tags": meta.get("tags") or [], "repo": meta.get("repo"),
        "repo_id": meta.get("repo_id"),
        "module": meta.get("module"), "confidence": meta.get("confidence"),
        "updated_at": now, "source": source, "status": status,
        "practice_task_id": practice_task_id, "practice_run_id": practice_run_id,
        "outcome": outcome, "title": card_title, "tldr": card_tldr,
        "fields": card_fields,
    }, ensure_ascii=False)
    file_content = f"<!-- anvil: {payload} -->\n{body.strip()}\n"
    _replace_home_file(role, rel_path, file_content)

    nid = existing["id"] if existing is not None else new_id()
    created_at = existing["created_at"] if existing is not None else now
    verified_at = (
        now if status == "active" and (practice_task_id or practice_run_id)
        else (existing["verified_at"] if existing is not None and status == "active"
              else None))
    values = (
        nid, role, clean_path, body, created_at, meta["kind"], meta["scope"],
        meta.get("task_id"), meta.get("source_task"),
        jdumps(meta.get("tags") or []), meta.get("repo"), meta.get("repo_id"),
        meta.get("module"), meta.get("confidence"), now, source,
        meta.get("content_hash"), card_title, card_tldr, jdumps(card_fields),
        practice_task_id, practice_run_id, outcome, verified_at, status,
        jdumps(source_knowledge or []), meta.get("slice_key"),
    )
    columns = (
        "id, role_slug, path, content, created_at, kind, scope, "
        "task_id, source_task, tags_json, repo, repo_id, module, confidence, updated_at, "
        "source, content_hash, title, tldr, fields_json, practice_task_id, "
        "practice_run_id, outcome, verified_at, status, source_knowledge_json, "
        "cycle_key"
    )
    placeholders = ",".join("?" for _ in values)
    if _notes_path_is_unique(conn):
        conn.execute(
            f"INSERT INTO notes ({columns}) VALUES ({placeholders}) "
            "ON CONFLICT(role_slug, path) DO UPDATE SET "
            "content=excluded.content, kind=excluded.kind, scope=excluded.scope, "
            "task_id=excluded.task_id, source_task=excluded.source_task, "
            "tags_json=excluded.tags_json, repo=excluded.repo, "
            "repo_id=excluded.repo_id, module=excluded.module, "
            "confidence=excluded.confidence, updated_at=excluded.updated_at, "
            "source=excluded.source, content_hash=excluded.content_hash, "
            "title=excluded.title, tldr=excluded.tldr, fields_json=excluded.fields_json, "
            "practice_task_id=excluded.practice_task_id, "
            "practice_run_id=excluded.practice_run_id, outcome=excluded.outcome, "
            "verified_at=excluded.verified_at, status=excluded.status, "
            "source_knowledge_json=excluded.source_knowledge_json, "
            "cycle_key=excluded.cycle_key",
            values)
    else:
        conn.execute("DELETE FROM notes WHERE role_slug=? AND path=?",
                     (role, clean_path))
        conn.execute(
            f"INSERT INTO notes ({columns}) VALUES ({placeholders})",
            values)
    if commit:
        conn.commit()
    _invalidate_repo_catalog()
    row = conn.execute(
        "SELECT id, created_at FROM notes WHERE role_slug=? AND path=?",
        (role, clean_path)).fetchone()
    return {
        "id": row["id"] if row else nid, "role_slug": role, "path": clean_path,
        "kind": meta["kind"], "scope": meta["scope"],
        "visibility": knowledge_service.visibility_for_scope(meta["scope"]),
        "task_id": meta.get("task_id"), "source_task": meta.get("source_task"),
        "slice_key": meta.get("slice_key"),
        "cycle_key": meta.get("slice_key"),
        "tags": meta.get("tags") or [], "repo": meta.get("repo"),
        "repo_id": meta.get("repo_id"),
        "module": meta.get("module"), "confidence": meta.get("confidence"),
        "updated_at": now, "created_at": row["created_at"] if row else created_at,
        "content_hash": meta.get("content_hash"), "status": status,
        "verified_at": verified_at, "title": card_title, "tldr": card_tldr,
        "fields": card_fields,
    }


def _notes_path_is_unique(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' "
        "AND name='idx_notes_role_path_unique'").fetchone() is not None


def _index_fts(conn: sqlite3.Connection, role: str, content: str) -> None:
    """MEMORY 专用 FTS；notes 走 notes_fts（由触发器同步）。"""
    if not content:
        return
    try:
        conn.execute("INSERT INTO memory_fts (role_slug, content) VALUES (?,?)", (role, content))
    except sqlite3.OperationalError:
        # FTS5 未编译进该 Python 构建：检索回退 LIKE。
        pass


def _fts_query(q: str) -> str:
    tokens = [t for t in re.split(r"\s+", q.strip()) if t]
    return " OR ".join('"' + t.replace('"', '""') + '"' for t in tokens)


def search_memory(conn: sqlite3.Connection, role: str, q: str,
                  limit: int = 8, *, task_id: str | None = None,
                  scope: str | None = None,
                  include_task_snapshots: bool = False) -> list[dict]:
    """兼容入口：MEMORY 条目 + 角色知识库笔记合并检索。

    默认只返回 role-scoped 笔记；显式传 task_id 时才包含该任务的 task-scoped
    内容（快照仍需 include_task_snapshots=True）。MEMORY 与 notes 都严格按
    role_slug 隔离，绝不混入其它角色或其它任务的内容。
    """
    if not q.strip():
        return []
    limit = max(1, int(limit or 8))
    try:
        rows = conn.execute(
            "SELECT role_slug, content, bm25(memory_fts) AS score FROM memory_fts "
            "WHERE memory_fts MATCH ? AND role_slug = ? "
            "ORDER BY score LIMIT ?",
            (_fts_query(q), role, limit),
        ).fetchall()
        memories = [{"role_slug": r["role_slug"], "content": r["content"],
                     "score": r["score"], "owner": "self",
                     "visibility": knowledge_service.visibility_for_scope("role")}
                    for r in rows]
    except sqlite3.OperationalError:
        like = f"%{q}%"
        memories = [
            {"role_slug": r["role_slug"], "content": r["content"],
             "score": None, "owner": "self",
             "visibility": knowledge_service.visibility_for_scope("role")}
            for r in conn.execute(
                "SELECT role_slug, content, created_at FROM memories "
                "WHERE owner = ? AND status='active' AND content LIKE ? "
                "ORDER BY created_at DESC LIMIT ?",
                (role, like, limit),
            ).fetchall()
        ]

    note_hits: list[dict] = []
    effective_scope = scope or ("auto" if task_id else "role")
    repos = None
    if task_id:
        task_row = conn.execute("SELECT repo FROM tasks WHERE id=?", (task_id,)).fetchone()
        repos = knowledge_service.scope_repos(
            conn, task_id, task_row["repo"] if task_row else None)
    try:
        hits = knowledge_service.search_knowledge(
            conn, role, q, task_id=task_id,
            scope=effective_scope if effective_scope in ("auto", "role", "task") else "role",
            repo_scope="bound_or_shared", repos=repos,
            limit=limit, include_snapshots=include_task_snapshots)
        note_hits = [{
            "role_slug": role, "content": h["content"], "score": h["score"],
            "owner": "self", "kind": h["kind"], "path": h["path"],
            "scope": h["scope"], "task_id": h["task_id"],
            "cycle_key": h.get("cycle_key"), "visibility": h.get("visibility"),
            "snippet": h["snippet"],
        } for h in hits]
    except sqlite3.OperationalError:
        # 知识索引不可用（FTS5 缺失等）时仍返回 MEMORY 命中。
        note_hits = []

    merged: list[dict] = []
    seen: set[str] = set()
    for item in [*memories, *note_hits]:
        content = str(item.get("content") or "")
        if content in seen:
            continue
        seen.add(content)
        merged.append(item)
        if len(merged) >= limit:
            break
    return merged


def principles_path(role: str, home: Path | None = None) -> Path:
    base = home if home is not None else config.AGENTS_DIR / role
    return Path(base) / "PRINCIPLES.md"


def read_principles(role: str, max_chars: int | None = None, *,
                    memo=None, home: Path | None = None) -> str:
    """读角色耐久准则；缺失时回退 MEMORY.md 的**头部** 2KB（legacy）。

    与旧的 read_memory_file（尾部）不同：准则文件是整理过的固定块，取全文；
    legacy MEMORY.md 取头部，避免把最近追加的任务流水账当成准则。

    ``home`` points at the run's materialized published snapshot so a pinned
    run reads the snapshot's principles, not a live PRINCIPLES.md edited after
    creation. ``memo``（``WakeMemo``）在同一唤醒内复用首次读取结果：投影与
    上下文包共享一次文件读取；只在默认上限时启用，显式 ``max_chars`` 保持旧语义。
    """
    if memo is not None and max_chars is None:
        return memo.cached(
            ("principles", str(role), str(home) if home is not None else ""),
            lambda: read_principles(role, home=home))
    limit = int(max_chars or config.MEMORY_PRINCIPLES_MAX_CHARS)
    base = home if home is not None else config.AGENTS_DIR / role
    p = principles_path(role, home)
    try:
        text = read_text_file(p)
    except OSError:
        legacy = Path(base) / "MEMORY.md"
        try:
            text = read_text_file(legacy)[:limit]
        except OSError:
            return ""
    return text[:limit] if len(text) > limit else text


def _snapshot_config(conn: sqlite3.Connection, role: str, source: str) -> None:
    """Human/direct strategy writes still leave a deduped config revision."""
    from . import roles as roles_service
    role_row = roles_service.get(conn, role)
    if role_row is None:
        return
    roles_service._snapshot_version(
        conn, role, role_row["display_name"],
        jloads(role_row["definition_json"], {}), source=source)


def write_principles(conn: sqlite3.Connection, role: str, content: str, *,
                     mode: str = "replace", actor: str | None = None) -> dict:
    """写 `PRINCIPLES.md`：耐久准则，容量受限、去重、可审计。"""
    from . import rsi as rsi_service
    rsi_service.guard_strategy_publishing(
        conn, role=role, entry="memory.write_principles",
        targets=["principles"])
    limit = int(config.MEMORY_PRINCIPLES_MAX_CHARS)
    text = (content or "").strip()
    if not text:
        raise ValueError("principles content is empty")
    if mode == "append":
        current = read_principles(role, max_chars=0)
        lines = [line for line in current.splitlines() if line.strip()]
        if text not in lines:
            lines.append(text)
        text = "\n".join(lines).strip()
    if len(text) > limit:
        raise ValueError(
            f"principles exceed {limit} chars; move details to memory cards")
    _replace_home_file(role, "PRINCIPLES.md", text + "\n")
    _snapshot_config(conn, role, "principles")
    now = now_iso()
    ledger.emit_audit(
        conn, role_slug=actor or role,
        task_id=None,
        action="memory.principles",
        payload=jdumps({"chars": len(text), "mode": mode}),
        now=now)
    conn.commit()
    return {
        "role_slug": role, "content": text, "chars": len(text),
        "status": "principles", "path": "PRINCIPLES.md", "updated_at": now,
    }


_PRINCIPLE_RE = re.compile(
    r"(必须|禁止|不要|务必|一律|始终|绝不|原则|规则|约定|准则|never|always|must|do not)",
    re.IGNORECASE)
_PRINCIPLE_HEADINGS = ("工作准则", "快速判定", "原则", "准则", "规则", "rules", "principles")


def _dedupe_lines(text: str) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in str(text or "").splitlines():
        line = raw.rstrip()
        if not line.strip():
            if out and out[-1] != "":
                out.append("")
            continue
        key = line.strip()
        if key in seen:
            continue
        seen.add(key)
        out.append(line)
    return out


def _split_blocks(lines: list[str]) -> list[str]:
    blocks: list[str] = []
    current: list[str] = []
    for line in lines:
        if not line.strip():
            if current:
                blocks.append("\n".join(current).strip())
                current = []
            continue
        current.append(line)
    if current:
        blocks.append("\n".join(current).strip())
    return [b for b in blocks if b]


def migrate_memory_file(conn: sqlite3.Connection, role: str, *,
                        dry_run: bool = False) -> dict:
    """把 legacy MEMORY.md 拆成 PRINCIPLES.md + 经验卡，并去重。

    - 优先提取 `## 工作准则/快速判定/原则/规则` 等章节作为准则；
    - 没有章节时，提取短小、含规则关键词的行；
    - 其余按空行分块写经验卡（相同 content hash 自动去重）；
    - 原文归档到 `memory/archive/MEMORY-<timestamp>.md`；
    - `dry_run=True` 只返回预览，不写任何文件/DB。
    """
    home = config.AGENTS_DIR / role
    source = home / "MEMORY.md"
    if not source.exists():
        return {"role": role, "skipped": "no MEMORY.md", "dry_run": dry_run}
    raw = read_text_file(source)
    lines = _dedupe_lines(raw)
    blocks = _split_blocks(lines)

    principle_parts: list[str] = []
    used_blocks: set[str] = set()
    in_principle = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("## "):
            title = stripped[3:].strip().lower()
            in_principle = any(h.lower() in title for h in _PRINCIPLE_HEADINGS)
            continue
        if in_principle and stripped and not stripped.startswith("#"):
            principle_parts.append(stripped)
    if not principle_parts:
        principle_parts = [
            b for b in blocks
            if len(b) <= 240 and _PRINCIPLE_RE.search(b)
        ]
    principles = "\n".join(principle_parts).strip()
    limit = int(config.MEMORY_PRINCIPLES_MAX_CHARS)
    if len(principles) > limit:
        principles = principles[:limit].rstrip()
    principle_set = {p.strip() for p in principle_parts}
    used_blocks.update(principle_set)

    card_blocks = [
        b for b in blocks
        if b not in used_blocks and len(b) >= 20
    ]
    # Keep migration bounded; remaining content stays in the archived file.
    card_blocks = card_blocks[:200]
    preview = {
        "role": role,
        "dry_run": bool(dry_run),
        "source_lines": len(raw.splitlines()),
        "deduped_lines": len(lines),
        "principles_chars": len(principles),
        "cards": len(card_blocks),
        "principles_preview": principles[:800],
        "card_titles": [b.splitlines()[0][:100] for b in card_blocks[:10]],
    }
    if dry_run:
        return preview

    # Refuse before archiving so a disabled publication cannot leave a partial
    # migration (archive written, PRINCIPLES.md rejected).
    if principles:
        from . import rsi as rsi_service
        rsi_service.guard_strategy_publishing(
            conn, role=role, entry="memory.migrate", targets=["principles"])

    now = now_iso()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    archive_path = f"memory/archive/MEMORY-{stamp}.md"
    _replace_home_file(role, archive_path, raw)
    if principles:
        write_principles(conn, role, principles, mode="replace", actor=role)

    created = 0
    deduped = 0
    for block in card_blocks:
        result = append_memory(
            conn, role, block, kind="personal_lesson",
            tags=["migrated"], status="active")
        if result.get("deduped"):
            deduped += 1
        else:
            created += 1

    # 原文件替换为指针，避免 legacy 内容被再次当成准则；归档保留全文。
    # 没有提取到准则时保留原文件，作为 read_principles 的 legacy 回退。
    if principles:
        _replace_home_file(
            role, "MEMORY.md",
            "# MEMORY.md 已迁移\n\n"
            "- 耐久准则：`PRINCIPLES.md`\n"
            "- 经验卡：`notes/memory/cards/`\n"
            f"- 原文归档：`{archive_path}`\n")
    ledger.emit_audit(
        conn, role_slug=role,
        task_id=None,
        action="memory.migrate",
        payload=jdumps({"principles_chars": len(principles), "cards": created,
                 "deduped": deduped, "archive": archive_path}),
        now=now)
    conn.commit()
    return {
        **preview, "dry_run": False, "cards_created": created,
        "cards_deduped": deduped, "archive": archive_path,
    }


def consolidate_context(conn: sqlite3.Connection, role: str, task_id: str | None,
                        trigger: str, run_id: str | None = None,
                        slice_key: str | None = None) -> dict | None:
    """把任务的决策/进度快照写入 notes/knowledge/（文件 + FTS 索引）。

    用于上下文即将被清空（CIC/主动换会话）的场景：新会话不依赖旧对话历史，
    也能从 MEMORY.md + FTS 检索 + 最近快照恢复对历史判断的理解。
    纯 DB 生成，不调用模型，幂等成本低。

    slice_key 给定时只固化本切片 + task-wide 的消息/步骤；其他切片的原始对话
    不进入快照（蒸馏后的知识仍按 task 范围共享）。
    """
    if not task_id:
        return None
    task = conn.execute(
        "SELECT id, title, status, tags_json, repo FROM tasks WHERE id=?",
        (task_id,)).fetchone()
    if task is None:
        return None

    now = now_iso()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    safe_trigger = re.sub(r"[^A-Za-z0-9_.-]", "_", trigger or "manual")[:32]
    # 目录段与 knowledge.task_path_segment 一致；真正的任务绑定靠 notes.task_id，
    # 不再依赖 path LIKE（避免特殊字符/通配符误匹配）。
    safe_task = knowledge_service.task_path_segment(task_id)
    run_suffix = re.sub(r"[^A-Za-z0-9]", "", str(run_id or ""))[:8]
    safe_slice = re.sub(r"[^A-Za-z0-9_-]", "_", str(slice_key or ""))[:64]
    path = f"knowledge/{safe_task}/{stamp}-{safe_trigger}"
    if safe_slice:
        path += f"-s-{safe_slice}"
    if run_suffix:
        path += f"-{run_suffix}"
    path += ".md"

    lines = [
        "# 任务知识快照",
        f"- 任务：{task['title']}（{task_id}）",
        f"- 状态：{task['status']}",
        f"- 时间：{now}",
        f"- 触发：{safe_trigger}",
    ]
    if slice_key:
        lines.append(f"- 切片：{slice_key}")
    # 最近结论放在工作流进度之前：快照有长度上限时，优先保住角色自己的判断。
    cycle_expr = "cycle_key"
    act_clause, act_params = (
        (f"task_id=? AND ({cycle_expr}=? OR {cycle_expr} IS NULL)",
         (task_id, slice_key)) if slice_key else ("task_id=?", (task_id,)))
    acts = conn.execute(
        "SELECT role_slug, kind, payload_json FROM activities "
        f"WHERE {act_clause} AND kind IN ('comment','mention') "
        "ORDER BY id DESC LIMIT 30",
        act_params).fetchall()
    if acts:
        lines += ["", "## 最近结论与交接"]
        for a in reversed(acts):
            payload = jloads(a["payload_json"], {})
            if a["kind"] == "comment":
                text = str(payload.get("body") or "")
            else:
                text = f"@{payload.get('target', '')}: {payload.get('message', '')}"
            lines.append(f"- [{a['role_slug'] or 'system'}] {text[:300]}")

    wf = conn.execute(
        "SELECT id FROM workflows WHERE task_id=? ORDER BY created_at DESC LIMIT 1",
        (task_id,)).fetchone()
    if wf is not None:
        step_clause = ""
        step_params: list = [wf["id"]]
        if slice_key:
            step_expr = "cycle_key"
            step_clause = (f" AND ({step_expr}=? OR {step_expr} IS NULL "
                           f"OR {step_expr}='' OR kind='plan_slices')")
            step_params.append(slice_key)
        steps = conn.execute(
            "SELECT step_id, title, role_slug, status, summary, feedback "
            "FROM workflow_steps WHERE workflow_id=?" + step_clause +
            " ORDER BY updated_at DESC, step_id DESC LIMIT 60",
            step_params).fetchall()
        if steps:
            lines += ["", "## 工作流进度"]
            for s in reversed(steps):
                line = (f"- [{s['status']}] {s['step_id']} {s['title']}"
                        f"（{s['role_slug']}）")
                if s["summary"]:
                    line += f"：{str(s['summary'])[:160]}"
                if s["feedback"]:
                    line += f"；反馈：{str(s['feedback'])[:160]}"
                lines.append(line)

    content = "\n".join(lines)[:12000]
    task_tags = [str(t) for t in jloads(task["tags_json"], [])]
    note = write_note(
        conn, role, path, content,
        kind="task_snapshot", scope="task", task_id=task_id,
        slice_key=slice_key,
        tags=[*task_tags, "snapshot"], repo=task["repo"],
        confidence=0.9, source="consolidate")
    ledger.emit_audit(
        conn, role_slug=role,
        task_id=task_id,
        action="session.context_digest",
        payload=jdumps({"path": path, "trigger": safe_trigger, "run_id": run_id,
                 "slice_key": slice_key, "chars": len(content)}),
        now=now)
    conn.commit()
    return {**note, "chars": len(content), "trigger": safe_trigger}


def record_cycle_summary(conn: sqlite3.Connection, task_id: str | None,
                         workflow_id: str | None, cycle_key: str | None,
                         role: str, *, trigger: str = "slice-approved",
                         loop_id: str | None = None) -> dict | None:
    """把一个 cycle 的已完成 slice 压缩成可种子化的 cycle 摘要（issue #24）。

    slice 完成时调用：确定性路径 + replace，重复完成同一 cycle 只更新同一份摘要。
    摘要以 ``task_snapshot`` 写入并带 ``slice_key=cycle_key``，新 slice 的 CIC
    会按 cycle 注入它（以及工作流进度块）完成种子化。

    多个/嵌套 loop 里不同 loop 可能出现同名 cycle；``loop_id`` 用于把摘要限定
    在所属 loop，避免不同 loop 的进度互相覆盖。
    """
    cycle = str(cycle_key or "").strip()
    if not task_id or not workflow_id or not cycle:
        return None
    loop = str(loop_id or "").strip()
    sql = (
        "SELECT step_id, title, role_slug, status, summary, feedback "
        "FROM workflow_steps WHERE workflow_id=? "
        "AND COALESCE(NULLIF(cycle_key,''), step_id)=?")
    params: list = [workflow_id, cycle]
    if loop:
        sql += " AND COALESCE(loop_id,'')=?"
        params.append(loop)
    sql += " ORDER BY COALESCE(slice_index, 0), rowid"
    rows = conn.execute(sql, params).fetchall()
    done = [r for r in rows if str(r["status"] or "") in ("approved", "skipped")]
    if not done:
        return None
    task = conn.execute(
        "SELECT title, tags_json, repo FROM tasks WHERE id=?", (task_id,)).fetchone()
    task_tags = [str(t) for t in jloads(task["tags_json"], [])] if task else []
    safe_task = knowledge_service.task_path_segment(task_id)
    safe_cycle = re.sub(r"[^A-Za-z0-9_-]", "_", cycle)[:64]
    safe_loop = re.sub(r"[^A-Za-z0-9_-]", "_", loop)[:64] if loop else ""
    lines = [
        "# Cycle 摘要",
        f"- 任务：{task['title'] if task else task_id}（{task_id}）",
        f"- Cycle：{cycle}",
        f"- 完成：{len(done)}/{len(rows)} slice",
        "",
        "## 已完成的 slice",
    ]
    for r in rows:
        line = f"- [{r['status']}] {r['step_id']} {r['title']}（{r['role_slug']}）"
        if r["summary"]:
            line += f"：{str(r['summary'])[:400]}"
        if r["feedback"]:
            line += f"；反馈：{str(r['feedback'])[:200]}"
        lines.append(line)
    content = "\n".join(lines)[:12000]
    suffix = f"{safe_loop}-{safe_cycle}" if safe_loop else safe_cycle
    return write_note(
        conn, role, f"knowledge/{safe_task}/cycle-{suffix}-summary.md",
        content, kind="task_snapshot", scope="task", task_id=task_id,
        slice_key=cycle, tags=[*task_tags, "cycle-summary"],
        repo=task["repo"] if task else None, mode="replace",
        source="consolidate")


def context_for_task(conn: sqlite3.Connection, role: str, task: dict | None,
                     *, task_id: str | None = None, memo=None,
                     slice_key: str | None = None, step_id: str | None = None,
                     run_id: str | None = None,
                     home: Path | None = None) -> dict:
    """组装投影上下文：MEMORY + 可复用知识 + 共享经验。

    任务隔离：task-scoped 只取当前 task；其它任务的行绝不进入投影。任务快照不进
    投影（one-shot 无 CIC 时由步骤 prompt 的检索提示覆盖），避免把历史快照当成
    当前事实。

    ``memo``（``WakeMemo``）与投递上下文包共享：同一唤醒内原则、能力、知识
    渲染与共享经验只计算一次；命中先累积，唤醒末尾统一批量写回。
    """
    task = dict(task or {})
    task_id = task_id or task.get("id")
    title = task.get("title") or ""
    tags = task.get("tags") or []
    scope = knowledge_binding.retrieval_scope(
        conn, task if task.get("id") else None)
    repos = scope.get("repos")
    query = " ".join([title, *[str(t) for t in tags]]).strip()
    task_hits = wake_context.search(
        conn, memo, role, query, task_id=task_id, scope="auto",
        limit=6, snippet_chars=800, repo_scope="bound_or_shared",
        repos=repos, min_score=config.KNOWLEDGE_MIN_SCORE,
        allow_empty=False) if query else []
    role_hits = wake_context.search(
        conn, memo, role, query, task_id=None, scope="role",
        limit=6, snippet_chars=800, repo_scope="bound_or_shared",
        repos=repos, min_score=config.KNOWLEDGE_MIN_SCORE,
        allow_empty=False) if query else []
    merged: list[dict] = []
    seen: set[str] = set()
    for hit in [*task_hits, *role_hits]:
        if hit["id"] in seen:
            continue
        seen.add(hit["id"])
        merged.append(hit)
        if len(merged) >= 8:
            break
    if merged:
        wake_context.add_note_hits(memo, conn, [hit["id"] for hit in merged])
    notes_text = knowledge_service.format_hits(
        merged, max_item_chars=800, max_total_chars=4000)
    channel_knowledge = ""
    task_knowledge = ""
    topic_knowledge = ""
    if task_id:
        try:
            from . import task_knowledge as task_knowledge_service
            from . import workspace_knowledge as workspace_knowledge_service
            channel_budget = config.CHANNEL_KNOWLEDGE_CIC_CHARS
            channel_knowledge = wake_context.cached(
                memo, wake_context.channel_key(task, channel_budget),
                lambda: workspace_knowledge_service.render_for_task(
                    conn, task, budget_chars=channel_budget))
            task_knowledge = wake_context.cached(
                memo, wake_context.task_knowledge_key(task_id, 800),
                lambda: task_knowledge_service.render_for_task(
                    conn, task_id, budget_chars=800))
            repo_ids = []
            for name in repos or []:
                if not name or name == "shared":
                    continue
                repo_row = knowledge_repos.get(conn, name)
                if repo_row is not None:
                    repo_ids.append(repo_row["id"])
            topic_knowledge = wake_context.cached(
                memo, wake_context.topic_knowledge_key(task_id, repo_ids, 2000),
                lambda: repo_knowledge.render_for_task(
                    conn, task, repo_ids, budget_chars=2000))
        except Exception:  # noqa: BLE001 —— 投影失败不阻断 run
            pass
    from . import lesson_retrieval
    resolved = lesson_retrieval.resolve(
        conn, task_id=task_id, repo=task.get("repo"), repos=repos,
        tags=tags, slice_key=slice_key, step_id=step_id, run_id=run_id,
        memo=memo)
    lesson_lines: list[str] = []
    lesson_ids: list[str] = []
    if resolved["mode"] == "relevance":
        used = 0
        for card in resolved["injected"]:
            line = lesson_retrieval.render_card(card)
            if used + len(line) + 1 > 2000:
                break
            lesson_lines.append(line)
            lesson_ids.append(card["lesson"]["id"])
            used += len(line) + 1
    else:
        # legacy / shadow: what the agent sees is unchanged (old selection).
        used = 0
        for card in resolved["injected"]:
            lesson = card["lesson"]
            line = f"- {str(lesson.get('content') or '')[:600]}"
            if used + len(line) + 1 > 2000:
                break
            lesson_lines.append(line)
            lesson_ids.append(lesson["id"])
            used += len(line) + 1
    wake_context.add_lesson_hits(memo, conn, lesson_ids)
    capabilities = ""
    try:
        from . import roles as roles_service
        capabilities = wake_context.cached(
            memo, wake_context.capabilities_key(role),
            lambda: roles_service.capability_summary(conn, role))
    except Exception:  # noqa: BLE001 —— 能力清单失败不阻断投影
        pass
    # 投影只注入耐久准则；完整 MEMORY.md 不再进入上下文（经验卡按相关性检索）。
    # 一次调用只读一次：memory/principles 两个键复用同一文本。
    principles = read_principles(role, memo=memo, home=home)
    return {
        "memory": principles,
        "capabilities": capabilities,
        "principles": principles,
        # 保留键位以兼容 project_instruction 调用方；按计划投影不注入任务快照。
        "snapshot": "",
        "notes": [notes_text] if notes_text else [],
        "lessons": lesson_lines,
        "channel_knowledge": channel_knowledge,
        "task_knowledge": task_knowledge,
        "topic_knowledge": topic_knowledge,
        "knowledge_repos": repos or [],
        "retrieval_scope": scope.get("mode"),
    }


def record_lesson_hits(conn: sqlite3.Connection, lesson_ids: list[str], *,
                       commit: bool = True) -> int:
    """记录共享经验被实际加入上下文的命中；列表浏览/搜索不应调用。

    与知识命中一致：单条 ``UPDATE ... WHERE id IN (...)``；``commit=False``
    时由调用方在唤醒末尾统一提交。
    """
    ids = list(dict.fromkeys(str(x) for x in lesson_ids if x))
    if not ids:
        return 0
    now = now_iso()
    placeholders = ",".join("?" for _ in ids)
    conn.execute(
        "UPDATE lessons SET hit_count=COALESCE(hit_count,0)+1, last_hit_at=? "
        f"WHERE id IN ({placeholders})",
        [now, *ids],
    )
    if commit:
        conn.commit()
    return len(ids)


def record_lesson_recall(conn: sqlite3.Connection, lesson_ids: list[str], *,
                         commit: bool = True) -> int:
    """Record relevance-scorer recall (candidate considered, not necessarily injected).

    Only the relevance candidates reach this helper. Legacy-only injection and
    shadow-mode legacy selection must never increment ``recall_count``.
    """
    ids = list(dict.fromkeys(str(x) for x in lesson_ids if x))
    if not ids:
        return 0
    now = now_iso()
    placeholders = ",".join("?" for _ in ids)
    conn.execute(
        "UPDATE lessons SET recall_count=COALESCE(recall_count,0)+1, "
        f"last_recall_at=? WHERE id IN ({placeholders})",
        [now, *ids],
    )
    if commit:
        conn.commit()
    return len(ids)


# ---- shared lessons（升格审批） -------------------------------------------


def _derive_lesson_title(content: str) -> str:
    """旧 lesson 只有正文：用首行做标题，不在收件箱/详情里截断可读信息。"""
    text = str(content or "").strip()
    return text.splitlines()[0] if text else ""


def _derive_lesson_tldr(content: str) -> str:
    return " ".join(str(content or "").split())[:200]


def _canonical_lesson_fields(fields: dict | None) -> dict:
    """lesson 统一用 insight 的 counterexamples；exclusions 是同一语义的别名。

    规范化定义在 :mod:`anvil.lesson_identity`（核心层），迁移与写入共用同一份，
    避免身份指纹与存储字段漂移。
    """
    return lesson_identity.canonical_fields(fields)


def lesson_view(row, conn: sqlite3.Connection | None = None) -> dict:
    """Public lesson projection used by services/API/retrieval.

    ``source_repo`` is resolved from ``source_task`` when a connection is
    available so the approval UI can offer "keep in the original repo".
    ``fingerprint`` / ``dedup_key`` are storage identity and
    ``consolidation_state`` is an internal exception marker, not display data;
    they stay out of this public projection (and out of the HITL lesson context
    snapshots).
    """
    d = dict(row)
    d.pop("fingerprint", None)
    d.pop("dedup_key", None)
    d.pop("consolidation_state", None)
    d["tags"] = jloads(d.pop("tags_json", "[]"), [])
    d["fields"] = _canonical_lesson_fields(
        jloads(d.pop("fields_json", "{}"), {}))
    content = str(d.get("content") or "")
    title = str(d.get("title") or "").strip()
    first_line = content.strip().splitlines()[0] if content.strip() else ""
    # 旧迁移把标题截到 80 字；正文首行更长时恢复完整标题，避免审批人看不到主张。
    if len(title) == 80 and first_line.startswith(title):
        title = first_line
    d["title"] = title or first_line
    d["tldr"] = str(d.get("tldr") or "").strip() or _derive_lesson_tldr(content)
    # 共享经验也按统一质量门展示缺项/警告；lessons 没有 kind 列，只检查通用质量字段。
    d["quality"] = knowledge_card.evaluate_quality(
        "", d["title"], d["tldr"], content, d["fields"],
        status=str(d.get("status") or "pending"),
        source_task_id=d.get("source_task"),
        source_role=d.get("source_role"),
        legacy=(str(d.get("status") or "") == "approved" and not d["fields"]),
    )
    d["submission_errors"] = knowledge_card.submission_errors(
        "insight", d["title"], d["tldr"], content, d["fields"])
    d["ready"] = not d["submission_errors"]
    # 历史已批准但不达标：标记 legacy（保留数据与补全入口，排除自动注入）。
    d["legacy"] = bool(
        str(d.get("status") or "") == "approved" and not d["ready"])
    if d["legacy"]:
        d["quality"]["legacy"] = True
    d["source_repo"] = None
    source_task = str(d.get("source_task") or "").strip()
    if conn is not None and source_task:
        task_row = conn.execute(
            "SELECT repo FROM tasks WHERE id=?", (source_task,)).fetchone()
        if task_row is not None:
            d["source_repo"] = str(task_row["repo"] or "").strip() or None
    if conn is not None:
        # 已批准的历史知识只要满足入库标准就视为补全完成；
        # 待审仍保留“可入库”提示（无 completion），由前端展示。
        inferred_ready = d["ready"] if str(d.get("status") or "") == "approved" else None
        d["completion"] = knowledge_completion.status_for(
            conn, "lesson", d["id"], ready=inferred_ready)
    return d


# Internal alias kept for existing callers/tests; new code uses lesson_view.
_lesson_row = lesson_view


_UNSET = object()


def _transition_lesson(
    conn: sqlite3.Connection, lid: str, *,
    where_status: str | None = None,
    where_lifecycle: str | None = None,
    where_reason: str | None = None,
    status=_UNSET,
    lifecycle=_UNSET,
    lifecycle_reason=_UNSET,
    superseded_by=_UNSET,
    archived_at=_UNSET,
    approved_at=_UNSET,
) -> bool:
    """CAS lifecycle/status transition for one lesson row.

    Every lifecycle write goes through this helper so concurrent approvers /
    archivists cannot double-apply a transition: the UPDATE carries the
    expected status/lifecycle in its WHERE clause and returns ``False`` when the
    row moved. ``archived_at`` and ``approved_at`` are set only when passed.
    """
    assignments: list[str] = []
    params: list = []
    columns = (
        ("status", status),
        ("lifecycle", lifecycle),
        ("lifecycle_reason", lifecycle_reason),
        ("superseded_by", superseded_by),
        ("archived_at", archived_at),
        ("approved_at", approved_at),
    )
    for column, value in columns:
        if value is not _UNSET:
            assignments.append(f"{column}=?")
            params.append(value)
    if not assignments:
        return False
    sql = f"UPDATE lessons SET {', '.join(assignments)} WHERE id=?"
    params.append(lid)
    if where_status is not None:
        sql += " AND status=?"
        params.append(where_status)
    if where_lifecycle is not None:
        sql += " AND lifecycle=?"
        params.append(where_lifecycle)
    if where_reason is not None:
        sql += " AND lifecycle_reason=?"
        params.append(where_reason)
    changed = conn.execute(sql, params).rowcount > 0
    if changed:
        _mark_human_todo_sync_dirty(conn)
    return changed


def transition_lesson(conn: sqlite3.Connection, lid: str, **kwargs) -> bool:
    """Public seam for the CAS lesson lifecycle writer (non-committing)."""
    return _transition_lesson(conn, lid, **kwargs)


def _resolve_lesson_repo(conn: sqlite3.Connection, repo: str | None,
                         source_task: str | None) -> str:
    """归属优先级：显式 repo（含 shared）> 来源任务 repo > shared。"""
    explicit = str(repo or "").strip()
    if explicit:
        return explicit
    if source_task:
        row = conn.execute(
            "SELECT repo FROM tasks WHERE id=?", (source_task,)).fetchone()
        task_repo = str(row["repo"] or "").strip() if row else ""
        if task_repo:
            return task_repo
    return "shared"


def _lesson_identity_values(repo: str, text: str,
                            fields: dict | None) -> tuple[str, str]:
    """The one place that computes ``(fingerprint, dedup_key)`` for a lesson."""
    return lesson_identity.identity(repo, text, fields)


def refresh_lesson_tokens(conn: sqlite3.Connection, lid: str) -> None:
    """Rebuild the sparse candidate tokens for one lesson (non-committing).

    The token vocabulary lives in :mod:`anvil.lesson_identity`; this is the one
    writer of ``lesson_tokens``. Callers that change content, title, tldr,
    fields or tags must call it before committing.
    """
    row = conn.execute(
        "SELECT title, tldr, content, fields_json, tags_json FROM lessons "
        "WHERE id=?", (str(lid),)).fetchone()
    if row is None:
        return
    fields = lesson_identity.canonical_fields(jloads(row["fields_json"], {}))
    tags = jloads(row["tags_json"], [])
    if not isinstance(tags, list):
        tags = []
    lesson = {
        "title": row["title"] or "",
        "tldr": row["tldr"] or "",
        "content": row["content"] or "",
        "fields": fields,
        "tags": tags,
    }
    tokens = sorted(lesson_identity.lesson_token_set(lesson))
    conn.execute("DELETE FROM lesson_tokens WHERE lesson_id=?", (str(lid),))
    if tokens:
        conn.executemany(
            "INSERT OR IGNORE INTO lesson_tokens (lesson_id, token) "
            "VALUES (?,?)",
            [(str(lid), token) for token in tokens])


def set_lesson_identity(conn: sqlite3.Connection, lid: str, *,
                        repo: str, content: str,
                        fields: dict | None = None) -> tuple[str, str]:
    """Canonical writer for ``lessons.fingerprint`` / ``dedup_key`` + tokens.

    Consolidation calls this instead of touching the identity columns directly;
    the caller owns the transaction. Tokens follow the same identity write so a
    content/field change cannot leave the candidate index stale.
    """
    fingerprint, dedup_key = _lesson_identity_values(repo, content, fields)
    conn.execute(
        "UPDATE lessons SET fingerprint=?, dedup_key=? WHERE id=?",
        (fingerprint, dedup_key, str(lid)))
    refresh_lesson_tokens(conn, lid)
    return fingerprint, dedup_key


def clear_lesson_dedup_key(conn: sqlite3.Connection, lid: str) -> None:
    """Release a lesson's repo-scoped exact key (non-committing)."""
    conn.execute("UPDATE lessons SET dedup_key=NULL WHERE id=?", (str(lid),))


def set_lesson_consolidation_state(conn: sqlite3.Connection, lid: str,
                                   state: str | None) -> None:
    """Mark a submission as consolidation-managed (non-committing).

    Used for ``needs_review`` submissions so the swept generic ``lesson`` card
    can exclude them while the submission stays pending + active.
    """
    conn.execute(
        "UPDATE lessons SET consolidation_state=? WHERE id=?",
        (None if state is None else str(state), str(lid)))
    _mark_human_todo_sync_dirty(conn)


def _insert_lesson_row(
    conn: sqlite3.Connection, *, lid: str, text: str, title: str, tldr: str,
    normalized_fields: dict, tags: list[str], source_task: str | None,
    source_role: str | None, repo: str,
) -> None:
    """Insert one pending lesson row; the caller owns the transaction."""
    fingerprint, dedup_key = _lesson_identity_values(
        repo, text, normalized_fields)
    conn.execute(
        "INSERT INTO lessons (id, content, title, tldr, fields_json, tags_json, "
        "source_task, source_role, repo, status, created_at, fingerprint, dedup_key) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (lid, text, title, tldr, jdumps(normalized_fields), jdumps(tags),
         source_task, source_role, repo, "pending", now_iso(),
         fingerprint, dedup_key),
    )
    # Re-enter through the single identity+tokens seam; the INSERT above still
    # carries the key so the unique index rejects a concurrent exact duplicate.
    set_lesson_identity(
        conn, lid, repo=repo, content=text, fields=normalized_fields)
    _mark_human_todo_sync_dirty(conn)


def _restore_lesson_submission(
    conn: sqlite3.Connection, *, lid: str, text: str, title: str, tldr: str,
    normalized_fields: dict, tags: list[str], source_task: str | None,
    source_role: str | None, repo: str,
) -> None:
    """Re-insert the pending submission after a rolled-back apply/approval.

    The insert and the failed writer share one transaction; a rollback may have
    removed the just-inserted row, so restore it exactly once.
    """
    if conn.execute("SELECT 1 FROM lessons WHERE id=?", (lid,)).fetchone():
        return
    _insert_lesson_row(
        conn, lid=lid, text=text, title=title, tldr=tldr,
        normalized_fields=normalized_fields, tags=tags,
        source_task=source_task, source_role=source_role, repo=repo)


def _lesson_candidate(*, text: str, title: str, tldr: str,
                      normalized_fields: dict, tags: list[str],
                      source_task: str | None, source_role: str | None,
                      repo: str) -> dict:
    """Unpersisted lesson view used as the consolidation candidate."""
    return {
        "content": text,
        "title": title,
        "tldr": tldr,
        "fields": dict(normalized_fields),
        "tags": list(tags or []),
        "source_task": source_task,
        "source_role": source_role,
        "repo": repo,
        "status": "pending",
        "lifecycle": "active",
        "fingerprint": _lesson_identity_values(
            repo, text, normalized_fields)[0],
    }


def _existing_lesson(conn: sqlite3.Connection, ids) -> dict | None:
    for lid in ids:
        row = conn.execute(
            "SELECT * FROM lessons WHERE id=?", (str(lid),)).fetchone()
        if row is not None:
            return _lesson_row(row, conn)
    return None


def _lesson_by_dedup_key(conn: sqlite3.Connection, repo: str,
                         fingerprint: str) -> dict | None:
    key = lesson_identity.dedup_key(repo, fingerprint)
    row = conn.execute(
        "SELECT * FROM lessons WHERE repo=? AND dedup_key=? LIMIT 1",
        (repo, key)).fetchone()
    return _lesson_row(row, conn) if row is not None else None


def _safe_record_shadow(conn: sqlite3.Connection, lesson: dict) -> None:
    """Audit the shadow decision; a planning failure must not lose the card."""
    try:
        lesson_consolidation.plan_one(conn, lesson, mode="shadow")
    except Exception as exc:  # noqa: BLE001 -- fail-open
        try:
            lesson_consolidation.record_failure(conn, lesson, exc, commit=True)
        except Exception:  # noqa: BLE001 -- audit is best effort
            conn.rollback()


def _safe_record_decision(conn: sqlite3.Connection, decision, candidate: dict,
                          *, outcome: str, warning: str | None = None) -> None:
    if decision is None:
        try:
            lesson_consolidation.record_failure(conn, candidate, warning or "",
                                                commit=True)
        except Exception:  # noqa: BLE001
            conn.rollback()
        return
    try:
        lesson_consolidation.record_decision(
            conn, decision, candidate, outcome=outcome, warning=warning,
            commit=True)
    except Exception:  # noqa: BLE001
        conn.rollback()


def _reevaluate_pending_safe(conn: sqlite3.Connection, lesson: dict) -> None:
    try:
        lesson_consolidation.reevaluate_pending(conn, lesson)
    except Exception:  # noqa: BLE001 -- fail-open: keep the pending card
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass


def _create_lesson_enforced(
    conn: sqlite3.Connection, *, repo: str, text: str, title: str, tldr: str,
    normalized_fields: dict, tags: list[str], source_task: str | None,
    source_role: str | None,
) -> dict:
    """L3/L4 enforce intake: plan, then apply through the consolidation writer.

    ``duplicate`` returns the existing card, a complete unambiguous ``new`` card
    is auto-approved, and ``update``/``supersede``/``needs_review`` are applied
    by ``lesson_consolidation.apply_decision`` in the same transaction as the
    insert (#325). A consolidation failure is fail-open: the submission is kept
    as a pending card and the failure is audited.
    """
    candidate = _lesson_candidate(
        text=text, title=title, tldr=tldr, normalized_fields=normalized_fields,
        tags=tags, source_task=source_task, source_role=source_role, repo=repo)
    decision = None
    warning = None
    try:
        decision = lesson_consolidation.plan_one(
            conn, candidate, mode="enforce")
    except Exception as exc:  # noqa: BLE001 -- fail-open
        warning = str(exc)

    if decision is not None and decision.action == "duplicate":
        existing = _existing_lesson(conn, decision.candidate_ids)
        if existing is not None:
            _safe_record_decision(
                conn, decision, candidate, outcome="deduped")
            return {**existing, "deduped": True}

    ready, _reasons = lesson_consolidation.quality_gate(candidate)
    auto = (decision is not None and decision.action == "new" and ready
            and config.LESSON_CONSOLIDATION_AUTO_APPROVE)

    lid = new_id()
    try:
        _insert_lesson_row(
            conn, lid=lid, text=text, title=title, tldr=tldr,
            normalized_fields=normalized_fields, tags=tags,
            source_task=source_task, source_role=source_role, repo=repo)
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        # A concurrent identical submission won the race; return it unchanged.
        existing = _lesson_by_dedup_key(conn, repo, candidate["fingerprint"])
        if existing is not None:
            _safe_record_decision(
                conn, decision, candidate, outcome="deduped")
            return {**existing, "deduped": True}
        raise ConflictError(
            "an identical lesson already exists in this repo") from exc

    if auto:
        try:
            _approve_lesson_tx(conn, lid, by="system",
                               note="lesson_auto_approved")
        except Exception as exc:  # noqa: BLE001 -- fail-open to pending
            # Approval shares the insert transaction; drop any partial write and
            # restore the pending submission so nothing is lost.
            conn.rollback()
            _restore_lesson_submission(
                conn, lid=lid, text=text, title=title, tldr=tldr,
                normalized_fields=normalized_fields, tags=tags,
                source_task=source_task, source_role=source_role, repo=repo)
            outcome, warning = "pending_auto_approve_failed", str(exc)
        else:
            outcome = "auto_approved"
        conn.commit()
        _invalidate_repo_catalog()
        if outcome == "auto_approved":
            _rebuild_lesson_file_safe(conn, repo)
    else:
        outcome = "needs_completion" if not ready else "pending"
        if decision is not None:
            # #325: apply update/supersede/needs_review in the insert transaction
            # (create + merge/supersede + audit commit atomically).
            try:
                applied = lesson_consolidation.apply_decision(
                    conn, decision, candidate={**candidate, "id": lid},
                    by="system", outcome=outcome)
            except Exception as exc:  # noqa: BLE001 -- fail-open to pending
                conn.rollback()
                _restore_lesson_submission(
                    conn, lid=lid, text=text, title=title, tldr=tldr,
                    normalized_fields=normalized_fields, tags=tags,
                    source_task=source_task, source_role=source_role, repo=repo)
                outcome, warning = "apply_failed", str(exc)
                conn.commit()
                _invalidate_repo_catalog()
            else:
                conn.commit()
                _invalidate_repo_catalog()
                for affected in sorted(
                        {str(item or "shared")
                         for item in (applied.get("repos") or ())}):
                    _rebuild_lesson_file_safe(conn, affected)
                # Apply already wrote the audit (decision + merged_from).
                return get_lesson(conn, lid)  # type: ignore[return-value]
        else:
            conn.commit()
            _invalidate_repo_catalog()

    lesson = get_lesson(conn, lid)
    _safe_record_decision(conn, decision, candidate, outcome=outcome,
                          warning=warning)
    return lesson  # type: ignore[return-value]


def create_lesson(conn: sqlite3.Connection, content: str, tags: list[str],
                  repo: str | None = None, source_task: str | None = None,
                  source_role: str | None = None,
                  title: str | None = None, tldr: str | None = None,
                  fields: dict | None = None, *,
                  require_complete: bool = False) -> dict:
    """Single lesson intake seam, routed through the consolidation decision.

    Shadow (rollback) keeps the pre-#323 behaviour: the must-clauses are
    enforced and an exact duplicate still conflicts; the decision is audit-only.
    Enforce (v1.88.0 default) applies the safe parts (duplicate dedupe +
    auto-approve) and leaves merges/exceptions pending for later tickets.
    ``require_complete`` enforces the submission must-clauses even in enforce
    mode (the API submit boundary); internal completion-flow callers may keep
    submitting incomplete drafts.
    """
    repo = _resolve_lesson_repo(conn, repo, source_task)
    text = str(content or "")
    # 标题必须由提交者概括（≤80 字）；不从正文首行自动生成，避免长标题/标题党。
    title = str(title or "").strip()
    tldr = str(tldr or "").strip() or _derive_lesson_tldr(text)
    normalized_fields = _canonical_lesson_fields(fields)
    enforce = lesson_consolidation.mode() == "enforce"
    if require_complete or not enforce:
        # 共享经验按 insight 知识卡提交；缺字段即格式不合法（必须条款）。
        knowledge_card.assert_submittable(
            "insight", title, tldr, text, normalized_fields)

    if not enforce:
        lid = new_id()
        try:
            _insert_lesson_row(
                conn, lid=lid, text=text, title=title, tldr=tldr,
                normalized_fields=normalized_fields, tags=tags,
                source_task=source_task, source_role=source_role, repo=repo)
        except sqlite3.IntegrityError as exc:
            raise ConflictError(
                "an identical lesson already exists in this repo") from exc
        conn.commit()
        _invalidate_repo_catalog()
        lesson = get_lesson(conn, lid)
        if lesson is not None:
            _safe_record_shadow(conn, lesson)
        return lesson  # type: ignore[return-value]

    return _create_lesson_enforced(
        conn, repo=repo, text=text, title=title, tldr=tldr,
        normalized_fields=normalized_fields, tags=tags,
        source_task=source_task, source_role=source_role)


def get_lesson(conn: sqlite3.Connection, lid: str) -> dict | None:
    row = conn.execute("SELECT * FROM lessons WHERE id=?", (lid,)).fetchone()
    return _lesson_row(row, conn) if row else None


def list_lessons(conn: sqlite3.Connection, status: str | None = None,
                 repo: str | None = None, q: str | None = None,
                 lifecycle: str | None = None) -> list[dict]:
    clauses, params = [], []
    if status:
        clauses.append("status=?")
        params.append(status)
    if lifecycle:
        clauses.append("lifecycle=?")
        params.append(lifecycle)
    if repo:
        clauses.append("repo=?")
        params.append(repo)
    if q:
        clauses.append("content LIKE ?")
        params.append(f"%{q}%")
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = conn.execute(
        f"SELECT * FROM lessons{where} ORDER BY created_at DESC", params
    ).fetchall()
    return [_lesson_row(r, conn) for r in rows]


def lesson_missing_fields(lesson: dict) -> list[str]:
    """共享经验按 insight 知识卡提交时缺少的完整知识信息。"""
    return knowledge_card.submission_errors(
        "insight", lesson.get("title") or "", lesson.get("tldr") or "",
        lesson.get("content") or "", lesson.get("fields") or {})


def lesson_completion_message(lesson: dict) -> str:
    """给收割角色（source_role）的补全指令：带上知识上下文与必须条款。"""
    missing = lesson_missing_fields(lesson)
    fields = json.dumps(lesson.get("fields") or {}, ensure_ascii=False, indent=2)
    return (
        f"请补全共享经验待审知识卡 lesson={lesson['id']}。\n"
        f"来源任务：{lesson.get('source_task') or '无'}；收割角色：{lesson.get('source_role') or '未知'}。\n"
        f"当前标题：{lesson.get('title') or '（空）'}\n"
        f"当前 TLDR：{lesson.get('tldr') or '（空）'}\n"
        f"当前正文：\n{lesson.get('content') or '（空）'}\n"
        f"当前字段：\n{fields}\n\n"
        "请使用你对该来源任务/知识产生过程的上下文与证据补全，不要编造；"
        "无法确认的边界写明确（例如“暂无已知反例”）。\n"
        "请同时优化长度：标题必须概括且 ≤80 字（不是正文首行）、TLDR ≤200 字、"
        "正文 ≤4000 字、单个字段 ≤2000 字；优先写结论与证据路径，不要复制大段日志。\n"
        "知识提交前的必须条款：title、TLDR、正文、use_when、expected_effect、evidence、"
        "observation、lesson、applicability、counterexamples 必须一次给全。\n"
        f"缺少：{('；'.join(missing) if missing else '无')}\n"
        f"完成后执行：anvil lesson fill {lesson['id']} --title \"...\" --tldr \"...\" "
        "--field use_when=\"...\" --field expected_effect=\"...\" --field evidence=\"...\" "
        "--field observation=\"...\" --field lesson=\"...\" --field applicability=\"...\" "
        "--field counterexamples=\"...\"\n"
        "提交成功后回复一句“已补全”，不要修改 status。"
    )


def update_lesson(conn: sqlite3.Connection, lid: str, *, content: str | None = None,
                  tags: list[str] | None = None, repo: str | None = None,
                  title: str | None = None, tldr: str | None = None,
                  fields: dict | None = None) -> dict | None:
    lesson = get_lesson(conn, lid)
    if lesson is None:
        return None
    old_repo = str(lesson.get("repo") or "shared")
    updates: dict = {}
    if content is not None:
        updates["content"] = content
    if tags is not None:
        updates["tags_json"] = jdumps(tags)
    if repo is not None:
        updates["repo"] = repo
    if title is not None:
        updates["title"] = str(title).strip() or _derive_lesson_title(
            content if content is not None else lesson.get("content") or "")
    if tldr is not None:
        updates["tldr"] = str(tldr).strip() or _derive_lesson_tldr(
            content if content is not None else lesson.get("content") or "")
    new_fields = (_canonical_lesson_fields(fields) if fields is not None else None)
    if new_fields is not None:
        updates["fields_json"] = jdumps(new_fields)
    if updates:
        # Identity always reflects the post-update state; a title-only edit
        # therefore keeps the same exact key. Content/fields go in the same
        # update as the identity write so the unique index still guards it.
        final_repo = str(updates.get("repo", old_repo) or "shared")
        final_content = updates.get("content", lesson.get("content") or "")
        final_fields = (new_fields if new_fields is not None
                        else lesson.get("fields") or {})
        cols = ", ".join(f"{k}=?" for k in updates)
        try:
            conn.execute(f"UPDATE lessons SET {cols} WHERE id=?",
                         (*updates.values(), lid))
            set_lesson_identity(
                conn, lid, repo=final_repo, content=final_content,
                fields=final_fields)
        except sqlite3.IntegrityError as exc:
            conn.rollback()
            raise ConflictError(
                "an identical lesson already exists in this repo") from exc
        _mark_human_todo_sync_dirty(conn)
        conn.commit()
        _invalidate_repo_catalog()
        _auto_restore_completed_lesson(conn, lid)
    updated = get_lesson(conn, lid)
    if updated is not None:
        status = str(updated.get("status") or "")
        if status == "approved":
            new_repo = str(updated.get("repo") or "shared")
            _rebuild_lesson_file_safe(conn, old_repo)
            if new_repo != old_repo:
                _rebuild_lesson_file_safe(conn, new_repo)
        elif status == "pending":
            # #323: a fill may have completed an incomplete intake card; in
            # enforce mode re-run the decision so a clean `new` can auto-approve.
            _reevaluate_pending_safe(conn, updated)
            refreshed = get_lesson(conn, lid)
            if refreshed is not None:
                updated = refreshed
    return updated


def _auto_restore_completed_lesson(conn: sqlite3.Connection, lid: str) -> bool:
    """``needs_completion`` 归档卡补全达标后自动回到 active；manual 不自动恢复。"""
    row = conn.execute("SELECT * FROM lessons WHERE id=?", (lid,)).fetchone()
    if row is None:
        return False
    if str(row["status"] or "") != "approved":
        return False
    if str(row["lifecycle"] or "active") != "archived":
        return False
    if str(row["lifecycle_reason"] or "") != "needs_completion":
        return False
    if not _lesson_row(row, None).get("ready"):
        return False
    changed = _transition_lesson(
        conn, lid, where_status="approved", where_lifecycle="archived",
        where_reason="needs_completion", lifecycle="active",
        lifecycle_reason=None, archived_at=None)
    if changed:
        conn.commit()
    return changed


def archive_lesson(conn: sqlite3.Connection, lid: str,
                   reason: str | None = None) -> dict | None:
    """Human 归档：移出检索与投影，但保留正文、来源与审批历史。"""
    row = conn.execute("SELECT * FROM lessons WHERE id=?", (lid,)).fetchone()
    if row is None:
        return None
    lesson = _lesson_row(row, conn)
    if str(lesson.get("status") or "") != "approved":
        raise ConflictError("only approved lessons can be archived")
    lifecycle = str(row["lifecycle"] or "active")
    if lifecycle == "superseded":
        raise ConflictError("superseded lessons cannot be archived")
    normalized = str(reason or "manual").strip() or "manual"
    if normalized not in ARCHIVE_REASONS:
        raise ConflictError(
            "archive reason must be one of: " + ", ".join(ARCHIVE_REASONS))
    if lifecycle == "archived":
        return lesson
    changed = _transition_lesson(
        conn, lid, where_status="approved", where_lifecycle="active",
        lifecycle="archived", lifecycle_reason=normalized,
        archived_at=now_iso())
    if not changed:
        conn.rollback()
        current = get_lesson(conn, lid)
        if current is not None and current.get("lifecycle") == "archived":
            return current
        raise ConflictError("lesson lifecycle changed; retry archive")
    conn.commit()
    _invalidate_repo_catalog()
    _rebuild_lesson_file_safe(conn, str(row["repo"] or "shared"))
    return get_lesson(conn, lid)


def restore_lesson(conn: sqlite3.Connection, lid: str) -> dict | None:
    """只有 ready 的归档卡可以恢复；非 ready 明确拒绝，提示需先补全。"""
    row = conn.execute("SELECT * FROM lessons WHERE id=?", (lid,)).fetchone()
    if row is None:
        return None
    if str(row["status"] or "") != "approved":
        raise ConflictError("only approved lessons can be restored")
    if str(row["lifecycle"] or "active") != "archived":
        raise ConflictError("lesson is not archived")
    if not _lesson_row(row, None).get("ready"):
        missing = "；".join(_lesson_row(row, None).get("submission_errors") or [])
        message = "archived lesson is not ready to restore"
        if missing:
            message += f"; missing: {missing}"
        raise ConflictError(message)
    changed = _transition_lesson(
        conn, lid, where_status="approved", where_lifecycle="archived",
        lifecycle="active", lifecycle_reason=None, superseded_by=None,
        archived_at=None)
    if not changed:
        conn.rollback()
        raise ConflictError("lesson lifecycle changed; retry restore")
    conn.commit()
    _invalidate_repo_catalog()
    _rebuild_lesson_file_safe(conn, str(row["repo"] or "shared"))
    return get_lesson(conn, lid)


def _approve_lesson_tx(conn: sqlite3.Connection, lid: str,
                       replaces_lesson_id: str | None = None, *,
                       by: str = "human",
                       note: str = "lesson_approved") -> dict | None:
    """Non-committing approval of one pending lesson.

    The caller owns the transaction: the public :func:`approve_lesson` commits
    and rebuilds the file projection, while consolidation auto-approval commits
    the insert and approval together. The CAS, replacement and todo-close
    semantics are identical for both callers.
    """
    row = conn.execute("SELECT * FROM lessons WHERE id=?", (lid,)).fetchone()
    if row is None:
        return None
    # A merged/retired submission keeps status='pending' (the contract preserves
    # the old row and points superseded_by at the canonical), so it must never be
    # approvable: otherwise approval would resurrect it and clear superseded_by.
    if (str(row["lifecycle"] or "active") != "active"
            or str(row["superseded_by"] or "").strip()):
        raise ConflictError(
            "retired or superseded lessons cannot be approved")
    lesson = _lesson_row(row, conn)
    if lesson["status"] == "approved":
        from . import human_todo_sources
        human_todo_sources.close(
            conn, "lesson", object_id=lid, action="approve", by=by,
            note="lesson_already_approved")
        return lesson
    # 入库也必须完整：旧待审数据缺字段时先补全，不能直接批准。
    knowledge_card.assert_submittable(
        "insight", lesson["title"], lesson["tldr"], lesson["content"],
        lesson["fields"])
    repo = row["repo"] or "shared"
    replaces = str(replaces_lesson_id or "").strip()
    old_row = None
    if replaces:
        if replaces == lid:
            raise ConflictError("a lesson cannot replace itself")
        old_row = conn.execute(
            "SELECT * FROM lessons WHERE id=?", (replaces,)).fetchone()
        if old_row is None:
            raise ConflictError("replacement target not found")
        if str(old_row["status"] or "") != "approved":
            raise ConflictError("replacement target must be approved")
        if str(old_row["lifecycle"] or "active") != "active":
            raise ConflictError("replacement target must be active")
        if str(old_row["repo"] or "shared") != repo:
            raise ConflictError("cross-repo replacement is not allowed")
    approved_at = now_iso()
    changed = _transition_lesson(
        conn, lid, where_status="pending", status="approved", lifecycle="active",
        lifecycle_reason=None, superseded_by=None, approved_at=approved_at)
    if not changed:
        current = get_lesson(conn, lid)
        if current is not None and current.get("status") == "approved":
            return current
        raise ConflictError("lesson is no longer pending; retry approval")
    if old_row is not None:
        superseded = _transition_lesson(
            conn, replaces, where_status="approved", where_lifecycle="active",
            lifecycle="superseded", lifecycle_reason="superseded",
            superseded_by=lid, archived_at=None)
        if not superseded:
            raise ConflictError("replacement target is no longer active")
    from . import human_todo_sources
    human_todo_sources.close(conn, "lesson", object_id=lid, action="approve",
                             by=by, note=note)
    return get_lesson(conn, lid)


def approve_lesson_tx(conn: sqlite3.Connection, lid: str,
                      replaces_lesson_id: str | None = None, *,
                      by: str = "human",
                      note: str = "lesson_approved") -> dict | None:
    """Public seam for the non-committing approval writer.

    Consolidation auto-approval commits the insert and approval together, so it
    must call this (the caller owns the transaction) rather than the committing
    :func:`approve_lesson`.
    """
    return _approve_lesson_tx(
        conn, lid, replaces_lesson_id, by=by, note=note)


def approve_lesson(conn: sqlite3.Connection, lid: str,
                   replaces_lesson_id: str | None = None) -> dict | None:
    """Approve a pending lesson, optionally superseding an active card.

    When ``replaces_lesson_id`` is provided the new card becomes active and the
    old card becomes ``superseded`` / ``superseded_by`` in the same transaction.
    The old card must be approved, active, in the same repo, and not itself;
    anything else is a 409-style conflict. The old card keeps its body and
    approval history — replacement never deletes or rewrites it.
    """
    row = conn.execute(
        "SELECT repo FROM lessons WHERE id=?", (lid,)).fetchone()
    if row is None:
        return None
    # 单事务提交：新卡 active 与旧卡 superseded 同时生效，检索不会看到两版并存。
    try:
        lesson = _approve_lesson_tx(conn, lid, replaces_lesson_id)
    except Exception:
        conn.rollback()
        raise
    conn.commit()
    _invalidate_repo_catalog()
    # 文件是 DB 的导出：提交后再重建；重建失败不回滚批准。新旧卡同 repo。
    _rebuild_lesson_file_safe(conn, str(row["repo"] or "shared"))
    return lesson


def reject_lesson(conn: sqlite3.Connection, lid: str) -> dict | None:
    row = conn.execute("SELECT * FROM lessons WHERE id=?", (lid,)).fetchone()
    if row is None:
        return None
    knowledge_completion.cancel(conn, "lesson", lid)
    conn.execute("UPDATE lessons SET status='rejected' WHERE id=?", (lid,))
    from . import human_todo_sources
    human_todo_sources.close(conn, "lesson", object_id=lid, action="approve",
                             by="human", note="lesson_rejected")
    _mark_human_todo_sync_dirty(conn)
    conn.commit()
    _invalidate_repo_catalog()
    return get_lesson(conn, lid)


def delete_lesson(conn: sqlite3.Connection, lid: str) -> bool:
    row = conn.execute("SELECT repo FROM lessons WHERE id=?", (lid,)).fetchone()
    knowledge_completion.cancel(conn, "lesson", lid)
    # Explicit even though the token table declares ON DELETE CASCADE: some
    # test/legacy connections do not enable foreign keys.
    conn.execute("DELETE FROM lesson_tokens WHERE lesson_id=?", (str(lid),))
    cur = conn.execute("DELETE FROM lessons WHERE id=?", (lid,))
    conn.commit()
    _invalidate_repo_catalog()
    if cur.rowcount > 0 and row is not None:
        _rebuild_lesson_file_safe(conn, str(row["repo"] or "shared"))
    return cur.rowcount > 0


def shared_lessons(conn: sqlite3.Connection, tags: list[str] | None = None,
                   limit: int = 20, *, repo: str | None = None,
                   repos: list[str] | tuple[str, ...] | None = None) -> list[dict]:
    """按任务标签/repo 筛选已批准的共享经验；无标签时取最近批准的。

    repos 是任务的知识检索范围（绑定仓库 + 执行仓库 + shared）。
    """
    rows = conn.execute(
        "SELECT * FROM lessons WHERE status='approved' AND lifecycle='active' "
        "ORDER BY COALESCE(approved_at, created_at) DESC"
    ).fetchall()
    wanted = {str(t).lower() for t in (tags or [])}
    allowed = {str(x) for x in repos} if repos is not None else None
    out: list[dict] = []
    for r in rows:
        item_repo = r["repo"] or "shared"
        if repo and item_repo not in (repo, "shared"):
            continue
        if allowed is not None and item_repo != "shared" and item_repo not in allowed:
            continue
        item_tags = {str(t).lower() for t in jloads(r["tags_json"], [])}
        if wanted and item_tags and not (wanted & item_tags):
            continue
        item = _lesson_row(r, conn)
        # 历史不完整知识标记 legacy、保留数据，但不进入自动注入；补全达标后恢复。
        if not item.get("ready"):
            continue
        out.append(item)
        if len(out) >= limit:
            break
    return out


def lesson_health(conn: sqlite3.Connection, *,
                  soft_cap: int | None = None) -> dict:
    """每个 repo 的共享经验健康读模型（approval 不读取它做阻断）。

    ``ready`` 只统计 approved + active + ready，也就是真正会被注入的经验；
    shared 达到软阈值时 ``over_threshold`` 为 true，仅用于提示复审。
    """
    cap = config.SHARED_LESSON_SOFT_CAP if soft_cap is None else int(soft_cap)
    rows = conn.execute(
        "SELECT * FROM lessons WHERE status='approved'").fetchall()
    metrics: dict[str, dict] = {}
    for row in rows:
        repo = row["repo"] or "shared"
        item = metrics.setdefault(
            repo, {"repo": repo, "active": 0, "archived": 0,
                   "superseded": 0, "ready": 0})
        lifecycle = str(row["lifecycle"] or "active")
        if lifecycle not in ("active", "archived", "superseded"):
            lifecycle = "active"
        item[lifecycle] += 1
        if lifecycle == "active" and _lesson_row(row, None).get("ready"):
            item["ready"] += 1
    metrics.setdefault(
        "shared", {"repo": "shared", "active": 0, "archived": 0,
                   "superseded": 0, "ready": 0})
    repos = []
    for repo in sorted(metrics):
        item = dict(metrics[repo])
        item["over_threshold"] = repo == "shared" and item["ready"] >= cap
        repos.append(item)
    return {"soft_cap": cap, "repos": repos}


# ---- lessons.md projection（core helpers live in anvil.lesson_files） ------

_safe_repo = lesson_files.safe_repo
_lesson_path = lesson_files.lesson_path
_lesson_line = lesson_files.lesson_line
_atomic_write_text = lesson_files.atomic_write_text
rebuild_lesson_file = lesson_files.rebuild_lesson_file
_rebuild_lesson_file_safe = lesson_files.rebuild_lesson_file_safe


def rebuild_lesson_file_safe(conn: sqlite3.Connection, repo: str) -> None:
    """Public seam for the non-fatal ``lessons.md`` projection rebuild."""
    return lesson_files.rebuild_lesson_file_safe(conn, repo)
_lesson_repos_with_files = lesson_files.lesson_repos_with_files
rebuild_all_lesson_files = lesson_files.rebuild_all_lesson_files


# ---- proposals（角色演化审批，§9） ----------------------------------------

# v1.50：提案只允许审批档字段；Charter/runtime/permissions 等不得经提案写入。
ALLOWED_PROPOSAL_FIELDS = frozenset({
    "capabilities", "tools", "responsibilities", "claim",
})
FORBIDDEN_PROPOSAL_FIELDS = frozenset({
    "description", "runtime", "permissions", "workspace", "concurrency",
    "system_prompt", "display_name", "tools.skills", "tools.mcp",
})


def validate_proposal_field(field: str) -> str:
    field = str(field or "").strip()
    if field in FORBIDDEN_PROPOSAL_FIELDS or field.startswith("portrait:"):
        raise ValueError(
            f"proposal field '{field}' is charter/runtime-owned; use role_suggestion "
            "or runtime proposal instead")
    if field not in ALLOWED_PROPOSAL_FIELDS:
        raise ValueError(
            f"proposal field '{field}' is not allowed; allowed: "
            f"{', '.join(sorted(ALLOWED_PROPOSAL_FIELDS))}")
    return field


def create_proposal(conn: sqlite3.Connection, role: str, field: str, proposed: dict,
                    rationale: str | None, risk: str | None) -> dict:
    field = validate_proposal_field(field)
    pid = new_id()
    conn.execute(
        "INSERT INTO proposals (id, role_slug, field, proposed_json, rationale, risk, status, created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (pid, role, field, jdumps(proposed), rationale, risk, "pending", now_iso()),
    )
    conn.commit()
    r = conn.execute("SELECT * FROM proposals WHERE id=?", (pid,)).fetchone()
    return _proposal_row(r)


def list_proposals(conn: sqlite3.Connection, status: str | None = None) -> list[dict]:
    if status:
        rows = conn.execute(
            "SELECT * FROM proposals WHERE status=? ORDER BY created_at DESC", (status,)
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM proposals ORDER BY created_at DESC").fetchall()
    return [_proposal_row(r) for r in rows]


def approve_proposal(conn: sqlite3.Connection, pid: str) -> dict | None:
    r = conn.execute("SELECT * FROM proposals WHERE id=?", (pid,)).fetchone()
    if r is None:
        return None
    if r["status"] != "approved":
        _apply_proposal(conn, r)
        conn.execute("UPDATE proposals SET status='approved', decided_at=? WHERE id=?", (now_iso(), pid))
        conn.commit()
    from . import human_todo_sources
    if human_todo_sources.close(
            conn, "proposal", object_id=pid, action="approve",
            by="human", note="proposal_approved"):
        conn.commit()
    r = conn.execute("SELECT * FROM proposals WHERE id=?", (pid,)).fetchone()
    return _proposal_row(r)


def reject_proposal(conn: sqlite3.Connection, pid: str) -> dict | None:
    r = conn.execute("SELECT * FROM proposals WHERE id=?", (pid,)).fetchone()
    if r is None:
        return None
    conn.execute("UPDATE proposals SET status='rejected', decided_at=? WHERE id=?", (now_iso(), pid))
    from . import human_todo_sources
    human_todo_sources.close(conn, "proposal", object_id=pid, action="approve",
                             by="human", note="proposal_rejected")
    conn.commit()
    r = conn.execute("SELECT * FROM proposals WHERE id=?", (pid,)).fetchone()
    return _proposal_row(r)


def _proposal_row(row) -> dict:
    d = dict(row)
    d["proposed"] = jloads(d.pop("proposed_json"), {})
    return d


def _apply_proposal(conn: sqlite3.Connection, row) -> None:
    """审批通过后把提案落到角色配置（§9.2 审批档字段）。"""
    from . import roles as roles_service  # 惰性导入避免循环

    slug = row["role_slug"]
    field = validate_proposal_field(row["field"])
    proposed = jloads(row["proposed_json"], {})
    role = roles_service.get(conn, slug)
    if role is None:
        return

    if field == "tools":
        roles_service.update_tools(
            conn, slug,
            proposed.get("preset") if isinstance(proposed, dict) else None,
            proposed.get("allowlist") if isinstance(proposed, dict) else None,
            proposed.get("max_tool_tokens") if isinstance(proposed, dict) else None,
        )
        return

    definition = jloads(role["definition_json"], {})
    if field == "capabilities" and isinstance(proposed, dict) and isinstance(definition.get("capabilities"), dict):
        definition["capabilities"] = {**definition["capabilities"], **proposed}
    else:
        definition[field] = proposed
    roles_service.update(conn, slug, definition=definition)


def write_instruction(conn: sqlite3.Connection, role: str, content: str) -> dict:
    """`anvil self edit-instruction`（自主档）：直接写 instruction.md。"""
    from . import rsi as rsi_service
    rsi_service.guard_strategy_publishing(
        conn, role=role, entry="memory.write_instruction",
        targets=["instruction.strategy"])
    home = config.AGENTS_DIR / role
    home.mkdir(parents=True, exist_ok=True)
    (home / "instruction.md").write_text(content, encoding="utf-8")
    _snapshot_config(conn, role, "instruction")
    ledger.emit_audit(
        conn, role_slug=role,
        task_id=None,
        action="self.edit_instruction",
        payload=jdumps({"chars": len(content)}),
        now=now_iso())
    conn.commit()
    return {"role": role, "accepted": True, "path": str(home / "instruction.md")}


def _read_home_file(role: str, rel_path: str) -> str:
    """读角色 home 内文件；不存在/不可读时返回空串（调用方回退 DB）。"""
    home = (config.AGENTS_DIR / role).resolve()
    target = (home / rel_path).resolve()
    if not target.is_relative_to(home):
        raise ValueError("path escapes role home")
    try:
        return read_text_file(target)
    except OSError:
        return ""


def _replace_home_file(role: str, rel_path: str, content: str) -> None:
    """原子替换文件（replace 模式）；先写同目录临时文件再 os.replace。"""
    home = (config.AGENTS_DIR / role).resolve()
    target = (home / rel_path).resolve()
    if not target.is_relative_to(home):
        raise ValueError("path escapes role home")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(content)
    os.replace(tmp, target)
