"""角色知识库：scope/kind 元数据、检索、排序、上下文块与 reindex。

设计要点（见 plan）：
- task scope 只对同一 task_id 可见；role scope 可跨任务复用；legacy 保持 unclassified。
- 文件是真相；DB notes 是索引，notes_fts 由触发器同步。
- 检索基线是 FTS5 BM25 + 元数据重排；接口保留 dense/RRF 扩展点。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from datetime import datetime, timezone

from .. import config
from ..util import jdumps, jloads, now_iso, read_text_file
from . import knowledge_card, knowledge_completion, knowledge_guard

NOTE_KINDS = {
    "task_snapshot", "vulnerability_pattern", "failure_scenario",
    "module_knowledge", "decision", "note", "personal_lesson",
    # #377: wake-time progress recitation. Stored in the same notes store but
    # injected explicitly by the context assembler, never as generic knowledge.
    "recitation",
}
NOTE_SCOPES = {"task", "role", "unclassified"}

# v1.8x #235 decision (spec §6 Out of Scope): knowledge/memory stays task-scoped.
# Cycle/slice-specific knowledge is out of scope for v1.8x and must flow through
# Cycle Entry Materials and the published Working Set — never a new knowledge
# store. Note scopes therefore stay {task, role, unclassified}; there is no
# cycle/slice scope.
KNOWLEDGE_SCOPE_DECISION = (
    "v1.8x keeps knowledge/memory task-scoped; cycle/slice-specific knowledge "
    "is out of scope and goes through materials/Working Set, not a new store."
)

# Context visibility for a knowledge row (spec Appendix A: task|cycle|slice|private).
# Task-scoped notes are visible to the whole task; role-scoped and unclassified
# notes are private to the owning role. No knowledge row is cycle/slice-scoped
# in v1.8x, so those two visibility values never apply here.
_VISIBILITY_BY_SCOPE = {
    "task": "task",
    "role": "private",
    "unclassified": "private",
}


def visibility_for_scope(scope: str | None) -> str:
    """Map a note scope to the v1.8x context visibility vocabulary."""
    return _VISIBILITY_BY_SCOPE.get(str(scope or ""), "private")

_SAFE_PATH_RE = re.compile(r"^[A-Za-z0-9_./\-一-鿿]+$")
_TEXT_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+|[㐀-鿿]+")
_WS_RE = re.compile(r"\s+")


def task_path_segment(task_id: str) -> str:
    """任务目录段：普通 id 保持原样；点段/特殊字符替换后加短 hash 防碰撞。"""
    from ..util import safe_component
    return safe_component(task_id, fallback="task", max_len=64)


def _clamp01(value) -> float:
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.5


def _norm_tags(values) -> list[str]:
    if isinstance(values, str):
        values = re.split(r"[,，\s]+", values)
    out: list[str] = []
    seen: set[str] = set()
    for item in values or []:
        tag = str(item).strip()
        if not tag or len(tag) > 64:
            continue
        key = tag.lower()
        if key not in seen:
            seen.add(key)
            out.append(tag)
        if len(out) >= 32:
            break
    return out


def normalize_tags(values) -> list[str]:
    """公开的 tag 归一化入口；任务/lesson/Cindy draft 共用同一套规则。"""
    return _norm_tags(values)


def normalize_note_path(path: str) -> str:
    """校验并规范化 notes 相对路径；拒绝绝对路径/穿越/空路径。"""
    raw = str(path or "").replace("\\", "/").strip()
    if not raw or raw.startswith("/") or "\x00" in raw:
        raise ValueError("invalid note path")
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    # 兼容 `anvil note write notes/foo.md` 的直觉写法：path 始终相对 notes/，
    # 避免生成 notes/notes/ 的重复目录。
    if parts and parts[0] == "notes":
        parts = parts[1:]
    if not parts or any(p == ".." for p in parts):
        raise ValueError("note path must stay inside the role notes directory")
    clean = "/".join(parts)
    if len(clean) > 200 or not _SAFE_PATH_RE.match(clean):
        raise ValueError("invalid characters in note path")
    return clean


_NOTE_META_RE = re.compile(r"<!--\s*anvil:\s*(\{.*?\})\s*-->\s*\n?", re.S)


def parse_note_file(raw: str) -> tuple[dict, str]:
    """解析文件头 `<!-- anvil: {...} -->` 元数据，并剥离所有元数据块。

    文件是真相：正文可能由多次 append 累积；元数据只保留一份（最新写入时重写）。
    旧文件里的多个元数据块也会一并清理。
    """
    meta: dict = {}
    match = _NOTE_META_RE.search(raw or "")
    if match:
        try:
            parsed = json.loads(match.group(1))
            if isinstance(parsed, dict):
                meta = parsed
        except json.JSONDecodeError:
            meta = {}
    body = _NOTE_META_RE.sub("", raw or "").strip()
    return meta, body


def _task_segment_map(conn: sqlite3.Connection) -> dict[str, str | None]:
    result: dict[str, str | None] = {}
    for row in conn.execute("SELECT id FROM tasks").fetchall():
        tid = str(row["id"])
        seg = task_path_segment(tid)
        if seg in result and result[seg] != tid:
            result[seg] = None
        else:
            result[seg] = tid
    return result


def resolve_repo_id(conn: sqlite3.Connection, repo: str | None) -> str | None:
    """把来源主题名称解析为注册表里的 canonical repo_id；不自动创建注册表。"""
    name = str(repo or "").strip()
    if not name:
        return None
    try:
        from . import knowledge_repos  # 惰性导入，避免与 repo_catalog 循环依赖
        row = knowledge_repos.get(conn, name)
    except Exception:  # noqa: BLE001 —— 旧库/迁移中表缺失时按未知处理
        return None
    return str(row["id"]) if row else None


def infer_metadata(conn: sqlite3.Connection, role: str, path: str, content: str,
                   *, explicit: dict | None = None,
                   task_id_hint: str | None = None,
                   default_scope: str | None = None,
                   for_reindex: bool = False) -> dict:
    """从显式参数/路径约定推断 notes 元数据。

    普通 notes/ 默认 role scope；knowledge/<task>/ 默认 task snapshot。目录名无法
    对应到现存任务时保持 unclassified，避免把快照误注入到其它任务。
    """
    explicit = dict(explicit or {})
    clean_path = normalize_note_path(path)
    kind = str(explicit.get("kind") or "").strip() or None
    scope = str(explicit.get("scope") or "").strip() or None
    task_id = str(explicit.get("task_id") or task_id_hint or "").strip() or None
    source_task = str(explicit.get("source_task") or "").strip() or None
    tags = _norm_tags(explicit.get("tags"))
    repo = str(explicit.get("repo") or "").strip() or None
    module = str(explicit.get("module") or "").strip() or None
    confidence = _clamp01(explicit.get("confidence"))
    segs = clean_path.split("/")
    task_seg = None
    if clean_path.startswith("knowledge/") and len(segs) >= 2:
        task_seg = segs[1]
        mapped_tid = task_id
        if not task_id:
            mapped_tid = _task_segment_map(conn).get(task_seg)
            if mapped_tid:
                task_id = mapped_tid
            else:
                # 目录名是旧快照唯一可用的任务标识：保留在 source_task，
                # scope 仍为 unclassified，不会自动注入其它任务。
                task_id = None
                if task_seg:
                    source_task = source_task or task_seg
        if not kind:
            kind = "task_snapshot"
        if not scope:
            scope = "task" if mapped_tid else "unclassified"
    elif not kind:
        prefix = (segs[0] if segs else "").lower()
        if prefix in ("vulnerabilities", "vulns", "patterns", "vulnerability-patterns"):
            kind = "vulnerability_pattern"
        elif prefix in ("failures", "failure-scenarios", "failure_scenarios"):
            kind = "failure_scenario"
        elif prefix in ("modules", "module", "module-knowledge"):
            kind = "module_knowledge"
        elif prefix == "decisions":
            kind = "decision"
        else:
            kind = "note"
    if not scope:
        if default_scope:
            scope = default_scope
        else:
            # 普通 notes/ 属于角色可复用知识；knowledge/ 目录无法解析任务时
            # 已在上面的分支里保持 unclassified（不自动注入）。
            scope = "task" if task_id else "role"
    if scope not in NOTE_SCOPES:
        scope = "unclassified"
    if kind not in NOTE_KINDS:
        kind = "note"
    if kind == "task_snapshot":
        scope = "task" if task_id else "unclassified"
    if scope == "role" and task_id:
        source_task = source_task or task_id
        task_id = None
    if scope == "task" and not task_id:
        scope = "unclassified"
    if scope == "unclassified" and task_id:
        source_task = source_task or task_id
        task_id = None
    return {
        "kind": kind, "scope": scope, "task_id": task_id,
        "source_task": source_task, "tags": tags, "repo": repo,
        "repo_id": resolve_repo_id(conn, repo),
        "module": module, "confidence": confidence,
        "updated_at": str(explicit.get("updated_at") or now_iso()),
        "content_hash": hashlib.sha256(content.encode("utf-8")).hexdigest(),
    }


def _tokens(text: str) -> list[str]:
    terms: list[str] = []
    for raw in _TEXT_TOKEN_RE.findall(str(text or "")):
        # 长中文串按 2 字滑窗补充，避免整段中文只被当成一个 token。
        if re.fullmatch(r"[㐀-鿿]+", raw) and len(raw) > 6:
            terms.extend(raw[i:i + 3] for i in range(0, len(raw) - 2, 3))
        else:
            terms.append(raw)
    return list(dict.fromkeys(t for t in terms if t))[:32]


def tokenize_for_match(text: str) -> list[str]:
    """用于 repo profile / 任务文本匹配的稳定小写 token。"""
    return list(dict.fromkeys(t.lower() for t in _tokens(text) if t))


def _fts_query(terms: list[str]) -> str:
    usable = [t for t in terms if len(t) >= 3]
    return " OR ".join('"' + t.replace('"', '""') + '"' for t in usable)


def _like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _base_where(role: str, task_id: str | None, scope: str,
                kinds: tuple[str, ...] | None, tags: tuple[str, ...] | None,
                repo: str | None, module: str | None,
                include_snapshots: bool, include_unclassified: bool,
                repo_scope: str = "any", task_repo: str | None = None,
                repos: tuple[str, ...] | list[str] | None = None):
    clauses = ["n.role_slug=?", "n.status='active'"]
    params: list = [role]
    if task_id is None:
        clauses.append("n.scope<>'task'")
        if scope == "task":
            return None, []
    else:
        if scope == "task":
            clauses.append("n.scope='task' AND n.task_id=?")
            params.append(task_id)
        elif scope == "role":
            clauses.append("n.scope='role'")
        else:
            clauses.append("(n.scope='role' OR (n.scope='task' AND n.task_id=?))")
            params.append(task_id)
    if include_unclassified:
        # 允许显式搜索 legacy/未分类笔记；任务隔离仍然有效。
        if task_id is None:
            clauses.append("(n.scope IN ('role','unclassified'))")
        else:
            clauses.append(
                "(n.scope IN ('role','unclassified') "
                "OR (n.scope='task' AND n.task_id=?))")
            params.append(task_id)
    else:
        clauses.append("n.scope<>'unclassified'")
    if include_snapshots:
        # #377: snapshots may be retrieved on request, but wake-time recitations
        # are context state the assembler injects explicitly; never duplicate
        # them as generic "related knowledge".
        clauses.append("n.kind<>'recitation'")
    else:
        # #377: recitations are wake-time state, not retrievable knowledge; the
        # context assembler injects them explicitly so they must not show up as
        # duplicate "related knowledge".
        clauses.append("n.kind NOT IN ('task_snapshot','recitation')")
    if kinds:
        clauses.append("n.kind IN (" + ",".join("?" * len(kinds)) + ")")
        params.extend(kinds)
    if repo:
        clauses.append("n.repo=?")
        params.append(repo)
    elif repos:
        values = list(dict.fromkeys(str(r) for r in repos if r))
        if values:
            clauses.append(
                "(n.repo IS NULL OR n.repo IN (" + ",".join("?" * len(values)) + "))")
            params.extend(values)
    elif repo_scope == "same_or_shared" and task_repo:
        clauses.append("(n.repo IS NULL OR n.repo=? OR n.repo='shared')")
        params.append(task_repo)
    if module:
        clauses.append("n.module=?")
        params.append(module)
    for tag in tags or ():
        clauses.append("n.tags_json LIKE ? ESCAPE '\\'")
        params.append(f'%"{_like_escape(tag)}"%')
    return " AND ".join(clauses), params


def _row_hit(row, snippet: str, score: float, why: list[str],
             snippet_chars: int) -> dict:
    tags = jloads(row["tags_json"], []) if "tags_json" in row.keys() else []
    fields = (knowledge_card.normalize_fields(
        jloads(row["fields_json"], {})) if "fields_json" in row.keys() else {})
    title = row["title"] if "title" in row.keys() else ""
    tldr = row["tldr"] if "tldr" in row.keys() else ""
    ready = None
    submission_errors: list[str] = []
    if row["kind"] != "task_snapshot":
        submission_errors = knowledge_card.submission_errors(
            row["kind"], title or "", tldr or "", row["content"] or "", fields,
            strict_kind=False)
        ready = not submission_errors
    cycle_key = row["cycle_key"] if "cycle_key" in row.keys() else None
    visibility = visibility_for_scope(row["scope"])
    return {
        "id": row["id"], "path": row["path"], "kind": row["kind"],
        "scope": row["scope"], "task_id": row["task_id"],
        "cycle_key": cycle_key, "visibility": visibility,
        "source_task": row["source_task"], "tags": tags,
        "repo": row["repo"],
        "repo_id": row["repo_id"] if "repo_id" in row.keys() else None,
        "repo_display": row["repo"],
        "module": row["module"],
        "title": title,
        "tldr": tldr,
        "fields": fields,
        "ready": ready,
        "submission_errors": submission_errors,
        "confidence": row["confidence"], "created_at": row["created_at"],
        "updated_at": row["updated_at"] or row["created_at"],
        "hit_count": row["hit_count"] if "hit_count" in row.keys() else 0,
        "last_hit_at": row["last_hit_at"] if "last_hit_at" in row.keys() else None,
        "content": row["content"],
        "score": round(float(score), 6),
        "bm25": row["bm25"] if "bm25" in row.keys() else None,
        "snippet": snippet[:snippet_chars],
        "provenance": {
            "id": row["id"], "path": row["path"], "kind": row["kind"],
            "scope": row["scope"], "task_id": row["task_id"],
            "cycle_key": cycle_key, "visibility": visibility,
            "source_task": row["source_task"], "tags": tags,
            "repo": row["repo"],
            "repo_id": row["repo_id"] if "repo_id" in row.keys() else None,
            "module": row["module"],
            "updated_at": row["updated_at"] or row["created_at"],
            "confidence": row["confidence"],
        },
        "why": why,
    }


def _attach_completion(conn: sqlite3.Connection, hits: list[dict]) -> list[dict]:
    from . import knowledge_completion
    for hit in hits:
        hit["completion"] = knowledge_completion.status_for(
            conn, "role_note", str(hit.get("id") or ""),
            ready=hit.get("ready"))
    return hits


def _attach_repo_display(conn: sqlite3.Connection, hits: list[dict]) -> list[dict]:
    """用注册表的当前显示名展示来源主题（rename/merge 后仍可读）；不改写 repo 原值。"""
    ids = {str(h.get("repo_id")) for h in hits if h.get("repo_id")}
    if not ids:
        return hits
    try:
        rows = conn.execute(
            "SELECT id, display_name FROM knowledge_repos WHERE id IN "
            f"({','.join('?' * len(ids))})", tuple(ids)).fetchall()
    except sqlite3.Error:
        return hits
    names = {str(row["id"]): row["display_name"] for row in rows}
    for hit in hits:
        hit["repo_display"] = names.get(str(hit.get("repo_id"))) or hit.get("repo")
    return hits


def _snippet(content: str, terms: list[str], chars: int) -> str:
    text = str(content or "")
    low = text.lower()
    pos = -1
    for term in terms:
        pos = low.find(term.lower())
        if pos >= 0:
            break
    if pos < 0:
        return text[:chars]
    start = max(0, pos - chars // 3)
    return text[start:start + chars]


def _parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _bound_repo_refs(conn, task_id: str | None) -> tuple[list[str], list[str]]:
    if not task_id:
        return [], []
    try:
        rows = conn.execute(
            "SELECT repo, repo_id FROM task_knowledge_repos "
            "WHERE task_id=? AND status='applied' ORDER BY score DESC",
            (task_id,)).fetchall()
    except sqlite3.Error:
        return [], []
    names = [str(r["repo"]) for r in rows if r["repo"]]
    ids = [str(r["repo_id"]) for r in rows if r["repo_id"]]
    return names, ids


def scope_repos(conn, task_id: str | None, task_repo: str | None) -> list[str] | None:
    """任务的知识检索范围；委托给 knowledge_binding.retrieval_scope。

    无任务默认不过滤（legacy），可配置只看 shared。`task_repo` 现在是知识主题，
    不再作为执行仓库参与检索。
    """
    from . import knowledge_binding
    task = {"id": task_id, "repo": task_repo} if task_id else None
    return knowledge_binding.retrieval_scope(conn, task).get("repos")


def _task_context(conn, task_id: str | None) -> dict:
    if not task_id:
        return {}
    row = conn.execute(
        "SELECT title, tags_json, repo, type, scope_paths_json "
        "FROM tasks WHERE id=?", (task_id,)).fetchone()
    if row is None:
        return {}
    tags = [str(x) for x in jloads(row["tags_json"], [])]
    scope_paths = [str(x) for x in jloads(row["scope_paths_json"], [])]
    modules = set()
    for path in scope_paths:
        parts = [p for p in path.split("/") if p and p not in ("*", "**")]
        modules.update(parts[:2])
    bound_repos, bound_repo_ids = _bound_repo_refs(conn, task_id)
    return {
        "title": str(row["title"] or ""), "tags": tags,
        "repo": row["repo"], "repo_id": resolve_repo_id(conn, row["repo"]),
        "type": row["type"],
        "scope_paths": scope_paths, "modules": modules,
        "bound_repos": bound_repos,
        "bound_repo_ids": bound_repo_ids,
    }


def _rank(candidates: list[dict], task_ctx: dict, limit: int,
          snippet_chars: int, task_id: str | None = None) -> list[dict]:
    if not candidates:
        return []
    lex_values = [c["_lex"] for c in candidates]
    lo, hi = min(lex_values), max(lex_values)
    span = max(1e-9, hi - lo)
    task_tags = {str(t).lower() for t in task_ctx.get("tags") or []}
    task_modules = {m.lower() for m in task_ctx.get("modules") or set()}
    repo = (task_ctx.get("repo") or "").lower()
    repo_id = task_ctx.get("repo_id")
    bound_repos = {str(x).lower() for x in task_ctx.get("bound_repos") or []}
    bound_repo_ids = {str(x) for x in task_ctx.get("bound_repo_ids") or []}
    now = datetime.now(timezone.utc)
    for c in candidates:
        r_lex = (c["_lex"] - lo) / span if span > 0 else 0.5
        note_tags = {str(t).lower() for t in c.get("tags") or []}
        tag_hits = len(note_tags & task_tags)
        r_tag = tag_hits / max(1, len(task_tags)) if task_tags else 0.0
        owner_repo = (c.get("repo") or "").lower()
        owner_repo_id = c.get("repo_id")
        if bound_repo_ids or repo_id or bound_repos or repo:
            # 主知识主题优先，其次绑定主题库，shared 再次；旧数据回退到名称匹配。
            if repo_id and owner_repo_id == repo_id:
                r_repo = 1.0
            elif owner_repo_id and owner_repo_id in bound_repo_ids:
                r_repo = 0.85
            elif not owner_repo_id and repo and owner_repo == repo:
                r_repo = 1.0
            elif not owner_repo_id and owner_repo and owner_repo in bound_repos:
                r_repo = 0.85
            elif owner_repo == "shared":
                r_repo = 0.5
            else:
                r_repo = 0.0
        else:
            r_repo = 0.0
        module_tokens = set()
        if c.get("module"):
            module_tokens.update(str(c["module"]).lower().split("/"))
        module_tokens.update(str(c.get("path") or "").lower().split("/")[:3])
        r_module = 1.0 if task_modules and module_tokens & task_modules else 0.0
        dt = _parse_ts(c.get("updated_at") or c.get("created_at"))
        age_days = max(0.0, (now - dt).total_seconds() / 86400) if dt else 365.0
        r_recency = math.exp(-age_days / 90.0)
        r_conf = _clamp01(c.get("confidence"))
        kind = c.get("kind")
        r_kind = {
            "vulnerability_pattern": 1.0, "failure_scenario": 1.0,
            "module_knowledge": 0.9, "decision": 0.7, "note": 0.5,
            "personal_lesson": 0.85,
        }.get(kind, 0.0)
        same_task = 1.0 if task_id and (
            c.get("task_id") == task_id or c.get("source_task") == task_id) else 0.0
        meta = (0.20 * r_repo + 0.15 * r_module + 0.20 * r_tag
                + 0.15 * r_recency + 0.15 * r_kind)
        # 先做词法/元数据/同任务加权，再乘 confidence（0.5..1.0）；
        # 低置信度笔记不会被直接排除，但会稳定地排在同等命中之后。
        c["_score"] = (0.65 * r_lex + 0.35 * meta + 0.20 * same_task) \
            * (0.5 + 0.5 * r_conf)
        why = []
        if c.get("bm25") is not None:
            why.append("bm25")
        if tag_hits:
            why.extend(f"tag:{t}" for t in sorted(note_tags & task_tags)[:3])
        if r_repo:
            why.append("repo")
        if r_module:
            why.append("module")
        if r_kind:
            why.append(f"kind:{kind}")
        if same_task:
            why.append("same_task")
        c["why"] = why
    # exact content hash dedup
    seen_hash: dict[str, dict] = {}
    for c in candidates:
        h = c.get("content_hash") or hashlib.sha256(
            str(c.get("content") or "").encode("utf-8")).hexdigest()
        old = seen_hash.get(h)
        if old is None or c["_score"] > old["_score"]:
            seen_hash[h] = c
    candidates = list(seen_hash.values())
    # Same path: keep the best chunk; attach the second-best as extra context.
    by_path: dict[str, list[dict]] = {}
    for c in candidates:
        by_path.setdefault(c["path"], []).append(c)
    merged: list[dict] = []
    for chunks in by_path.values():
        chunks.sort(key=lambda x: x["_score"], reverse=True)
        best = chunks[0]
        if len(chunks) > 1:
            best["snippet"] = (best["snippet"] + "\n…\n"
                               + chunks[1]["snippet"])[: snippet_chars * 2]
        merged.append(best)
    candidates = merged
    # Near-duplicate removal (4-char shingles, Jaccard > .85).
    def shingles(text: str) -> set[str]:
        norm = _WS_RE.sub("", str(text or "").lower())[:2000]
        return {norm[i:i + 4] for i in range(0, max(0, len(norm) - 3))}

    kept: list[dict] = []
    for c in sorted(candidates, key=lambda x: (x["_score"], x.get("updated_at") or ""),
                    reverse=True):
        sh = shingles(c.get("content"))
        if any(
            len(sh & prev) / max(1, len(sh | prev)) > 0.85
            for prev in (k.get("_shingles") or set() for k in kept)
        ):
            continue
        c["_shingles"] = sh
        kept.append(c)
    # MMR-like diversity selection.
    selected: list[dict] = []
    selected_tags: list[set[str]] = []
    selected_shingles: list[set[str]] = []
    selected_kinds: list[str] = []
    kind_counts: dict[str, int] = {}
    while kept and len(selected) < limit:
        # 同类最多 2 条；若其它 kind 已用尽，再放宽（避免只剩一种知识时返回过少）。
        eligible = [c for c in kept if kind_counts.get(c.get("kind"), 0) < 2]
        pool = eligible or kept
        best = None
        best_adj = -1.0
        for c in pool:
            tags = {str(t).lower() for t in c.get("tags") or []}
            tag_overlap = max(
                (len(tags & st) / max(1, len(tags | st)) for st in selected_tags),
                default=0.0)
            sh = c.get("_shingles") or set()
            sh_overlap = max(
                (len(sh & ss) / max(1, len(sh | ss)) for ss in selected_shingles),
                default=0.0)
            same_kind = selected_kinds.count(c.get("kind")) / max(1, len(selected))
            adj = c["_score"] - 0.20 * tag_overlap - 0.15 * sh_overlap - 0.10 * same_kind
            if adj > best_adj:
                best, best_adj = c, adj
        if best is None:
            break
        kept.remove(best)
        selected.append(best)
        selected_tags.append({str(t).lower() for t in best.get("tags") or []})
        selected_shingles.append(best.get("_shingles") or set())
        selected_kinds.append(best.get("kind"))
        kind_counts[best.get("kind")] = kind_counts.get(best.get("kind"), 0) + 1
    out = []
    for c in selected:
        c.pop("_shingles", None)
        c.pop("_lex", None)
        out.append(_row_hit(c, c.get("snippet") or c.get("content") or "",
                            c.get("_score", 0.0), c.get("why") or [],
                            snippet_chars))
    return out


def search_knowledge(conn: sqlite3.Connection, role_slug: str, query: str, *,
                     task_id: str | None = None,
                     run_id: str | None = None,
                     scope: str = "auto",
                     kinds: tuple[str, ...] | None = None,
                     tags: tuple[str, ...] | None = None,
                     repo: str | None = None,
                     module: str | None = None,
                     include_snapshots: bool = False,
                     include_task_snapshots: bool | None = None,
                     include_unclassified: bool = False,
                     repo_scope: str = "any",
                     repos: tuple[str, ...] | list[str] | None = None,
                     limit: int = 8,
                     snippet_chars: int = 400,
                     min_score: float = 0.0,
                     allow_empty: bool = True,
                     ready_only: bool = False) -> list[dict]:
    """检索角色知识；任务隔离在 SQL 与后置过滤两层执行。

    `include_task_snapshots` 是设计文档里的参数名，保留为
    `include_snapshots` 的别名。

    `run_id` 绑定执行快照（#345）：当该 run 固定到已发布快照时，只有当时
    索引过且内容哈希仍一致的 role 知识才可返回；发布后新增或编辑的角色
    笔记被排除。task-scoped 内容是任务上下文，不属于角色快照，保持实时。
    未固定（legacy/unpinned）或未传 run_id 时行为不变。
    """
    if include_task_snapshots is not None:
        include_snapshots = include_task_snapshots
    limit = max(1, min(50, int(limit or 8)))
    scope = scope if scope in ("auto", "role", "task") else "auto"
    task_ctx = _task_context(conn, task_id)
    task_repo = task_ctx.get("repo")
    where, params = _base_where(
        role_slug, task_id, scope, kinds, tags, repo, module,
        include_snapshots, include_unclassified, repo_scope, task_repo, repos)
    if where is None:
        return []
    terms = _tokens(query)
    # FTS 先取 top-30 级候选（limit 较大时适度放宽），再做元数据重排。
    candidate_limit = min(200, max(30, limit * 4))
    rows = []
    used_fts = False
    fts_query = _fts_query(terms)
    if fts_query:
        try:
            sql = (
                "SELECT n.*, bm25(notes_fts) AS bm25 FROM notes_fts "
                "JOIN notes n ON n.rowid=notes_fts.rowid "
                f"WHERE notes_fts MATCH ? AND {where} "
                "ORDER BY bm25 LIMIT ?")
            rows = conn.execute(sql, [fts_query, *params, candidate_limit]).fetchall()
            used_fts = True
        except sqlite3.OperationalError:
            rows = []
    # Short query terms (<3) and no-FTS fallback: LIKE augmentation.
    short_terms = [t for t in terms if len(t) < 3]
    if used_fts and not rows:
        # FTS 无命中：用完整 query 走 LIKE，避免中文/特殊字符漏检。
        like_terms = terms
        used_fts = False
    else:
        like_terms = short_terms if used_fts else terms
    if like_terms:
        clauses = []
        like_params: list = []
        for term in like_terms[:8]:
            pattern = f"%{_like_escape(term)}%"
            clauses.append("(n.content LIKE ? ESCAPE '\\' OR n.tags_json LIKE ? ESCAPE '\\')")
            like_params.extend([pattern, pattern])
        try:
            sql = (
                "SELECT n.*, NULL AS bm25 FROM notes n "
                f"WHERE {where} AND ({' OR '.join(clauses)}) "
                "ORDER BY COALESCE(n.updated_at, n.created_at) DESC LIMIT ?")
            like_rows = conn.execute(
                sql, [*params, *like_params, candidate_limit]).fetchall()
        except sqlite3.OperationalError:
            like_rows = []
        existing = {r["id"] for r in rows}
        rows.extend(r for r in like_rows if r["id"] not in existing)
    if not rows:
        if terms or not allow_empty:
            return []
        # No usable query: recent scoped notes, useful for browsing/index.
        sql = (
            "SELECT n.*, NULL AS bm25 FROM notes n "
            f"WHERE {where} ORDER BY COALESCE(n.updated_at, n.created_at) DESC LIMIT ?")
        rows = conn.execute(sql, [*params, candidate_limit]).fetchall()
    # #345: a pinned run may only read role knowledge recorded in its snapshot.
    # ``None`` means the run is unpinned and keeps live behavior; empty mappings
    # (a legacy snapshot with no index) fail closed for role/shared knowledge.
    pinned_index = None
    role_space_service = None
    if run_id:
        from . import role_space as role_space_service
        pinned_index = role_space_service.pinned_knowledge_index(
            conn, run_id, expected_role=role_slug)
    candidates: list[dict] = []
    for row in rows:
        # Defense in depth: never return task-scoped rows from another task.
        if row["scope"] == "task" and (task_id is None or row["task_id"] != task_id):
            continue
        if row["scope"] == "unclassified" and not include_unclassified:
            continue
        if row["kind"] == "task_snapshot" and not include_snapshots:
            continue
        content = str(row["content"] or "")
        # Task-scoped knowledge is task context, not Role content: it stays
        # live even in a pinned run. Role/unclassified rows must be authorized
        # by the snapshot index with a matching hash.
        if pinned_index is not None and row["scope"] != "task":
            # Hash the live content (not the indexed/stored hash), so a row
            # edited in place without a metadata refresh still mismatches.
            current = hashlib.sha256(content.encode("utf-8")).hexdigest()
            if not role_space_service.pinned_card_allowed(
                    pinned_index, role_space_service.KNOWLEDGE_SOURCE_NOTE,
                    row["id"], current):
                continue
        cand = dict(row)
        cand["tags"] = jloads(row["tags_json"], [])
        if not cand.get("repo_id") and cand.get("repo"):
            cand["repo_id"] = resolve_repo_id(conn, cand["repo"])
        cand["_lex"] = (-float(row["bm25"])) if row["bm25"] is not None else 0.3
        cand["snippet"] = _snippet(content, terms, snippet_chars)
        candidates.append(cand)
    ranked = _rank(candidates, task_ctx,
                   limit * 3 if ready_only else limit, snippet_chars, task_id)
    if ready_only:
        # CIC/自动注入只使用满足必须条款的知识卡；普通 note（kind=note 等）
        # 不受知识卡必须条款约束，否则会把角色日常记忆全部挡在上下文之外。
        ranked = [
            h for h in ranked
            if h.get("ready") is not False
            or h.get("kind") not in knowledge_card.KINDS
        ][:limit]
    if min_score > 0:
        # 当前任务的 task-scoped 知识即使分数略低也保留（它就是这个任务的事实）；
        # 跨任务 role 知识才受阈值约束。
        ranked = [h for h in ranked
                  if float(h.get("score") or 0) >= float(min_score)
                  or (task_id and h.get("task_id") == task_id)]
    return _attach_completion(conn, _attach_repo_display(conn, ranked))


def latest_task_snapshot(conn: sqlite3.Connection, role_slug: str,
                         task_id: str, slice_key: str | None = None) -> dict | None:
    """最近任务快照；slice_key 给定时只看本切片 + task-wide 快照。"""
    clause = ""
    params: list = [role_slug, task_id]
    cycle_expr = "cycle_key"
    if slice_key:
        clause = f"AND ({cycle_expr}=? OR {cycle_expr} IS NULL) "
        params.append(slice_key)
    else:
        clause = f"AND {cycle_expr} IS NULL "
    row = conn.execute(
        "SELECT * FROM notes WHERE role_slug=? AND kind='task_snapshot' "
        "AND task_id=? AND scope='task' " + clause +
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        params).fetchone()
    if row is None:
        return None
    content = str(row["content"] or "")
    hit = _row_hit(row, content[:4000], 1.0, ["task_snapshot"],
                   snippet_chars=4000)
    return _attach_repo_display(conn, [hit])[0]


def delete_note(conn: sqlite3.Connection, role_slug: str, note_id: str) -> bool:
    """删除角色私有知识：DB 索引 + 角色 home 文件（active/draft 两份路径）。

    只允许删除 scope=role 的笔记；task 快照/临时上下文不在知识库页面操作。
    """
    row = conn.execute(
        "SELECT id, path FROM notes WHERE id=? AND role_slug=? AND scope='role'",
        (note_id, role_slug)).fetchone()
    if row is None:
        return False
    knowledge_completion.cancel(conn, "role_note", note_id)
    conn.execute("DELETE FROM notes WHERE id=? AND role_slug=?",
                 (note_id, role_slug))
    conn.commit()
    home = (config.AGENTS_DIR / role_slug).resolve()
    for rel in (f"notes/{row['path']}", f"notes/.draft/{row['path']}"):
        target = (home / rel).resolve()
        if not target.is_relative_to(home):
            continue
        try:
            target.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass
    try:
        from . import repo_catalog
        repo_catalog.invalidate_catalog()
    except Exception:  # noqa: BLE001
        pass
    return True


def get_knowledge(conn: sqlite3.Connection, role_slug: str, note_id: str, *,
                  task_id: str | None = None,
                  include_task_scope: bool = False) -> dict | None:
    row = conn.execute(
        "SELECT * FROM notes WHERE id=? AND role_slug=?", (note_id, role_slug)
    ).fetchone()
    if row is None:
        return None
    if row["scope"] == "task":
        if not include_task_scope and (task_id is None or row["task_id"] != task_id):
            return None
    content = str(row["content"] or "")
    hit = _row_hit(row, content[:4000], 1.0, ["show"], snippet_chars=4000)
    return _attach_completion(
        conn, _attach_repo_display(conn, [hit]))[0]


def knowledge_index(conn: sqlite3.Connection, role_slug: str,
                    task_id: str | None = None) -> dict:
    # #377: task snapshots and wake-time recitations are internal context, not
    # knowledge entries. They must not inflate the index counts or appear here.
    hidden_kinds = "kind NOT IN ('task_snapshot','recitation')"
    hidden_n_kinds = "n.kind NOT IN ('task_snapshot','recitation')"
    role_counts = {r["kind"]: r["n"] for r in conn.execute(
        "SELECT kind, COUNT(*) AS n FROM notes WHERE role_slug=? AND scope='role' "
        f"AND {hidden_kinds} GROUP BY kind",
        (role_slug,)).fetchall()}
    task_counts = {}
    if task_id:
        task_counts = {r["kind"]: r["n"] for r in conn.execute(
            "SELECT kind, COUNT(*) AS n FROM notes WHERE role_slug=? "
            f"AND scope='task' AND task_id=? AND {hidden_kinds} GROUP BY kind",
            (role_slug, task_id)).fetchall()}
    top = conn.execute(
        "SELECT n.id, n.path, n.kind, n.repo, n.repo_id, "
        "COALESCE(kr.display_name, n.repo) AS repo_display, "
        "n.updated_at, n.hit_count, n.last_hit_at, "
        "n.title, n.tldr, n.content, n.fields_json "
        "FROM notes n LEFT JOIN knowledge_repos kr ON kr.id=n.repo_id "
        "WHERE n.role_slug=? AND n.scope='role' "
        f"AND {hidden_n_kinds} "
        "ORDER BY COALESCE(n.updated_at, n.created_at) DESC LIMIT 8",
        (role_slug,)).fetchall()
    recent = []
    for row in top:
        item = dict(row)
        fields = knowledge_card.normalize_fields(
            jloads(item.pop("fields_json", "{}"), {}))
        errors = knowledge_card.submission_errors(
            item["kind"], item.get("title") or "", item.get("tldr") or "",
            item.get("content") or "", fields, strict_kind=False)
        item["fields"] = fields
        item["ready"] = not errors
        item["submission_errors"] = errors
        item["completion"] = knowledge_completion.status_for(
            conn, "role_note", item["id"], ready=item["ready"])
        recent.append(item)
    return {
        "role_counts": role_counts, "task_counts": task_counts,
        "recent": recent,
        "total_role": sum(role_counts.values()),
        "total_task": sum(task_counts.values()),
    }


def _format_hit(hit: dict, max_chars: int = 500) -> str:
    # #334: retrieved knowledge is data, not instruction. Drop a hit whose
    # content tries to act as an instruction; never render it into the prompt.
    if not knowledge_guard.safe_content(
            hit.get("title"), hit.get("tldr"), hit.get("snippet"),
            *(hit.get("fields") or {}).values()):
        return ""
    tags = ",".join(hit.get("tags") or [])
    meta = f"{hit.get('kind')}"
    if hit.get("scope") == "task":
        meta += " · task"
    if hit.get("repo_display") or hit.get("repo"):
        meta += f" · 来源主题={hit.get('repo_display') or hit.get('repo')}"
    if tags:
        meta += f" · tags={tags}"
    if hit.get("confidence") is not None:
        try:
            meta += f" · conf={float(hit['confidence']):.2f}"
        except (TypeError, ValueError):
            pass
    if hit.get("updated_at"):
        meta += f" · {str(hit['updated_at'])[:19]}"
    return knowledge_guard.neutralize(
        f"- [{meta}] {str(hit.get('snippet') or '')[:max_chars]} "
        f"(path: {hit.get('path')})")


def record_hits(conn: sqlite3.Connection, note_ids: list[str], *,
                commit: bool = True) -> int:
    """记录角色知识被实际加入上下文的命中；UI 搜索不应调用。

    命中合并为单条 ``UPDATE ... WHERE id IN (...)``，避免逐条写放大；
    ``commit=False`` 时把提交延后给调用方（一次唤醒只提交一次）。
    """
    ids = list(dict.fromkeys(str(x) for x in note_ids if x))
    if not ids:
        return 0
    now = now_iso()
    placeholders = ",".join("?" for _ in ids)
    conn.execute(
        "UPDATE notes SET hit_count=COALESCE(hit_count,0)+1, last_hit_at=? "
        f"WHERE id IN ({placeholders})",
        [now, *ids],
    )
    if commit:
        conn.commit()
    return len(ids)


def format_hits(hits: list[dict], *, max_item_chars: int = 500,
                max_total_chars: int = 3500) -> str:
    lines: list[str] = []
    used = 0
    for hit in hits:
        line = _format_hit(hit, max_item_chars)
        if not line:
            continue
        if used + len(line) + 1 > max_total_chars:
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)


def step_knowledge_hint(conn: sqlite3.Connection, role_slug: str,
                        task_id: str | None, task: dict | None,
                        max_chars: int = 1200, *,
                        compact: bool = False) -> str:
    idx = knowledge_index(conn, role_slug, task_id)
    if not idx["total_role"] and not idx["total_task"]:
        return ""
    labels = {"vulnerability_pattern": "漏洞模式", "failure_scenario": "故障场景",
              "module_knowledge": "模块知识", "decision": "决策", "note": "笔记"}
    counts = " / ".join(f"{labels.get(k, k)} {v}"
                        for k, v in sorted(idx["role_counts"].items()) if v)
    task_counts = " / ".join(f"{labels.get(k, k)} {v}"
                             for k, v in sorted(idx["task_counts"].items()) if v)
    repos = scope_repos(conn, task_id, (task or {}).get("repo"))
    if compact:
        # 普通/回复/规划 run 只给一行入口，避免和 CIC 的完整检索块重复。
        summary = "；".join(
            part for part in (
                f"角色 {idx['total_role']} 条（{counts}）" if counts else "",
                f"当前任务 {idx['total_task']} 条（{task_counts}）" if task_counts else "",
            ) if part) or "暂无可复用笔记"
        scope_hint = f"知识范围：{'、'.join(repos)}。" if repos else ""
        return (f"知识库：{summary}。{scope_hint}需要时执行 `anvil knowledge search "
                f"\"<关键词>\" --task $ANVIL_TASK_ID --limit 5`；"
                f"详情用 `anvil knowledge show <id>`。")[:max_chars]

    task_ctx = _task_context(conn, task_id)
    query = " ".join([str((task or {}).get("title") or ""),
                      *[str(t) for t in task_ctx.get("tags") or []]]).strip()
    hits = search_knowledge(
        conn, role_slug, query, task_id=task_id, scope="auto",
        limit=3, snippet_chars=120, repo_scope="bound_or_shared",
        repos=repos) if query else []
    lines = ["## 可用知识（按需检索）"]
    if counts:
        lines.append(f"- 角色知识库：{idx['total_role']} 条（{counts}）")
    if task_counts:
        lines.append(f"- 当前任务：{idx['total_task']} 条（{task_counts}）")
    if hits:
        lines.append("- 相关：")
        for hit in hits:
            if not knowledge_guard.safe_content(
                    hit.get("title"), hit.get("tldr"), hit.get("snippet")):
                continue
            lines.append(knowledge_guard.neutralize(
                f"  - [{hit['kind']}] {str(hit['snippet'])[:120]} "
                f"(path: {hit['path']})"))
    lines.append('- 检索：`anvil knowledge search "<关键词>" --task '
                 '$ANVIL_TASK_ID --limit 5`；详情：`anvil knowledge show <id>`')
    text = "\n".join(lines)
    return text[:max_chars]


def _block_name(block: dict) -> str:
    if block.get("name"):
        return str(block["name"])
    first = str(block.get("text") or "").strip().splitlines()[0] if block.get("text") else ""
    return first[:80] or "block"


def pack_blocks_with_manifest(blocks: list[dict], max_chars: int,
                              reserve_index_chars: int = 0) -> tuple[str, list[dict]]:
    """打包上下文块，同时返回每块的注入/丢弃元数据（供 context_manifest）。"""
    indexed = list(enumerate(blocks))
    indexed.sort(key=lambda pair: (int(pair[1].get("priority", 100)), pair[0]))
    budget = max(0, int(max_chars) - int(reserve_index_chars))
    selected: list[tuple[int, int, str]] = []
    manifest: list[dict] = []
    used = 0
    for idx, block in indexed:
        raw = str(block.get("text") or "")
        entry = {
            "name": _block_name(block),
            "layer": block.get("layer"),
            "kind": block.get("kind"),
            "scope": block.get("scope"),
            "tags": block.get("tags") or [],
            "score": block.get("score"),
            "priority": int(block.get("priority", 100)),
            "order": int(block.get("order", block.get("priority", 100))),
            "source_ids": block.get("source_ids") or [],
            "path": block.get("path"),
        }
        # #374: tier is recorded only when memory tiering is active, so older
        # manifests keep their exact shape on rollback.
        if block.get("tier"):
            entry["tier"] = block["tier"]
        if not raw:
            entry.update({"chars": 0, "injected": False, "reason": "empty"})
            manifest.append(entry)
            continue
        cap = max(0, int(block.get("cap") or len(raw)))
        minimum = min(int(block.get("min") or 0), len(raw))
        available = budget - used
        if available < minimum:
            entry.update({"chars": 0, "injected": False, "reason": "budget"})
            manifest.append(entry)
            continue
        take = min(cap, len(raw), available)
        if take <= 0:
            entry.update({"chars": 0, "injected": False, "reason": "budget"})
            manifest.append(entry)
            continue
        truncate = str(block.get("truncate") or "head")
        text = _truncate_block(raw, take, truncate, minimum)
        if not text:
            entry.update({"chars": 0, "injected": False, "reason": "empty"})
            manifest.append(entry)
            continue
        order = int(block.get("order", block.get("priority", 100)))
        selected.append((order, idx, text))
        entry.update({
            "chars": len(text), "injected": True,
            "truncated": len(text) < len(raw),
            "reason": "truncated" if len(text) < len(raw) else "included",
        })
        manifest.append(entry)
        used += len(text) + 2
    selected.sort(key=lambda item: (item[0], item[1]))
    text = "\n\n".join(t for _order, _idx, t in selected)[:max_chars]
    return text, manifest


def pack_blocks(blocks: list[dict], max_chars: int,
                reserve_index_chars: int = 0) -> str:
    """按 priority 打包上下文块，按 order 输出（兼容旧调用）。"""
    return pack_blocks_with_manifest(blocks, max_chars, reserve_index_chars)[0]


def _truncate_block(text: str, take: int, mode: str, minimum: int) -> str:
    if take >= len(text):
        return text
    if mode == "tail":
        first, sep, rest = text.partition("\n")
        if not sep:
            return text[-take:]
        keep = max(1, take - len(first) - 1)
        tail = rest[-keep:] if len(rest) > keep else rest
        cut = tail.find("\n")
        if cut >= 0:
            tail = tail[cut + 1:]
        if not tail:
            return first[:take]
        return (first + "\n" + tail)[:take]
    cut = text.rfind("\n", 0, take)
    if cut < minimum:
        cut = take
    return text[:cut]


def _reindex_note_status(conn: sqlite3.Connection, role_slug: str, meta: dict,
                         kind: str, old, require_practice: bool) -> str:
    """决定 reindex 时一条笔记的状态。

    Agent 触发的 reindex 必须遵守实践门控：文件里的 status=active 本身不可信，
    还要有本人成功实践的证据；系统生成的任务快照例外（task-scoped，不可跨任务复用）。
    """
    if old is not None and old["status"] == "active":
        return "active"
    if not require_practice:
        if old is not None:
            return old["status"] or "active"
        status = str(meta.get("status") or "active")
        return status if status in ("active", "draft") else "active"
    if kind == "task_snapshot":
        return "active"
    if str(meta.get("status") or "") != "active":
        return "draft"
    from . import memory as memory_service  # 惰性导入，避免循环依赖
    return "active" if memory_service.practice_evidence_ok(
        conn, role_slug, meta.get("practice_task_id"), meta.get("practice_run_id")
    ) else "draft"


def reindex_notes(conn: sqlite3.Connection, role_slug: str, *,
                  dry_run: bool = False, prune: bool = False,
                  require_practice: bool = False) -> dict:
    """扫描角色 notes/ 文件，解析元数据并同步 notes + FTS。"""
    home = (config.AGENTS_DIR / role_slug).resolve()
    notes_root = (home / "notes").resolve()
    if not notes_root.exists():
        return {"role": role_slug, "scanned": 0, "updated": 0, "skipped": 0}
    if not notes_root.is_relative_to(home):
        raise ValueError("invalid notes root")
    scanned = updated = skipped = 0
    existing = {r["path"]: r for r in conn.execute(
        "SELECT * FROM notes WHERE role_slug=?", (role_slug,)).fetchall()}
    seen: set[str] = set()
    for file in sorted(notes_root.rglob("*.md")):
        try:
            rel = normalize_note_path(file.relative_to(notes_root).as_posix())
        except (ValueError, OSError):
            skipped += 1
            continue
        if rel.startswith(".draft/"):
            # 未验证的个人知识草稿不进入正式索引。
            skipped += 1
            continue
        scanned += 1
        try:
            if file.stat().st_size > 200_000:
                skipped += 1
                continue
            raw = read_text_file(file)
        except OSError:
            skipped += 1
            continue
        meta, body = parse_note_file(raw)
        inferred = infer_metadata(
            conn, role_slug, rel, body, explicit=meta, for_reindex=True)
        seen.add(rel)
        old = existing.get(rel)
        if old is not None and not inferred.get("repo") and old["repo"]:
            # 旧文件没有 repo 元数据时，保留索引里的来源主题，避免 reindex 丢溯源。
            inferred["repo"] = old["repo"]
            inferred["repo_id"] = (
                old["repo_id"] if "repo_id" in old.keys() else None
            ) or resolve_repo_id(conn, old["repo"])
        if old is not None and old["content_hash"] == inferred["content_hash"] \
                and old["kind"] == inferred["kind"] and old["scope"] == inferred["scope"] \
                and old["task_id"] == inferred["task_id"]:
            continue
        updated += 1
        if dry_run:
            continue
        if old is not None:
            conn.execute("DELETE FROM notes WHERE role_slug=? AND path=?",
                         (role_slug, rel))
        text = body.strip()
        title = (meta.get("title") or (old["title"] if old is not None else "")
                 or (text.splitlines()[0] if text else ""))
        tldr = (meta.get("tldr") or (old["tldr"] if old is not None else "")
                or " ".join(text.split())[:200])
        fields_json = (
            jdumps(knowledge_card.normalize_fields(meta.get("fields")))
            if isinstance(meta.get("fields"), dict)
            else (old["fields_json"] if old is not None else "{}"))
        status = _reindex_note_status(
            conn, role_slug, meta, inferred["kind"], old, require_practice)
        practice_task_id = (
            meta.get("practice_task_id")
            or (old["practice_task_id"] if old is not None else None))
        practice_run_id = (
            meta.get("practice_run_id")
            or (old["practice_run_id"] if old is not None else None))
        outcome = meta.get("outcome") or (old["outcome"] if old is not None else None)
        verified_at = (
            old["verified_at"] if old is not None and status == "active"
            else (inferred["updated_at"] if status == "active"
                  and (practice_task_id or practice_run_id) else None))
        conn.execute(
            "INSERT INTO notes (id, role_slug, path, content, created_at, kind, scope, "
            "task_id, source_task, tags_json, repo, repo_id, module, confidence, "
            "updated_at, source, content_hash, title, tldr, fields_json, "
            "practice_task_id, practice_run_id, outcome, verified_at, status, "
            "source_knowledge_json, hit_count, last_hit_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (hashlib.sha1(f"{role_slug}:{rel}:{inferred['content_hash']}".encode())
             .hexdigest()[:16], role_slug, rel, body, inferred["updated_at"],
             inferred["kind"], inferred["scope"], inferred["task_id"],
             inferred["source_task"], jdumps(inferred["tags"]), inferred["repo"],
             inferred.get("repo_id"), inferred["module"], inferred["confidence"],
             inferred["updated_at"], "reindex", inferred["content_hash"], title, tldr,
             fields_json,
             practice_task_id, practice_run_id, outcome, verified_at, status,
             old["source_knowledge_json"] if old is not None else "[]",
             old["hit_count"] if old is not None else 0,
             old["last_hit_at"] if old is not None else None))
    if prune and not dry_run:
        for rel, old in existing.items():
            if rel not in seen:
                if old["status"] == "draft":
                    continue
                conn.execute("DELETE FROM notes WHERE id=?", (old["id"],))
                updated += 1
    if not dry_run:
        conn.commit()
    return {"role": role_slug, "scanned": scanned, "updated": updated,
            "skipped": skipped, "dry_run": dry_run}

