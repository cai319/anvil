"""知识卡服务的共享骨架。

三个知识卡服务（repo / workspace / task）共用这里的实现：行映射、卡片文件写入、
版本快照、LIKE 模式与作用域渲染。各服务只保留自己的作用域查询、排序与状态语义。
"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

from ..util import jdumps, jloads, now_iso
from . import knowledge_card, knowledge_guard, knowledge_quality

# JSON 列 → (输出字段名, 空值工厂)
_JSON_COLUMNS: dict[str, tuple[str, type]] = {
    "fields_json": ("fields", dict),
    "tags_json": ("tags", list),
    "related_json": ("related", list),
    "conflicts_json": ("conflicts", list),
    "source_knowledge_json": ("source_knowledge", list),
}

_DEFAULT_JSON_COLUMNS = ("fields_json", "tags_json")

# 已生效状态下文件放在 cards/，其余（草稿/提案/驳回）放在 proposed/。
ACTIVE_STATUSES = ("approved", "active")


def card_subdir(status: str | None) -> str:
    return "cards" if str(status or "") in ACTIVE_STATUSES else "proposed"


def map_row(row: sqlite3.Row | None, *, table: str,
            json_columns: tuple[str, ...] = _DEFAULT_JSON_COLUMNS,
            completeness_fallback: bool = False) -> dict | None:
    """SQLite 行 → 知识卡 dict：解码 JSON 列、评估质量、标记 legacy。"""
    if row is None:
        return None
    d = dict(row)
    for column in json_columns:
        name, factory = _JSON_COLUMNS[column]
        d[name] = jloads(d.pop(column, None), factory())
    stored_quality = jloads(d.pop("quality_json", "{}"), {})
    d["quality"] = knowledge_quality.evaluate_row(d, table)
    if isinstance(stored_quality, dict) and stored_quality.get("llm"):
        d["quality"]["llm"] = stored_quality["llm"]
    d["legacy"] = bool(d["quality"].get("legacy"))
    if completeness_fallback:
        d["completeness"] = d.get("completeness") or knowledge_card.completeness(
            d.get("kind") or "", d["fields"])
    return d


def like_pattern(text: str) -> str:
    """构造可配合 `ESCAPE '\\'` 使用的 LIKE 模式。"""
    escaped = (str(text).replace("\\", "\\\\")
               .replace("%", "\\%").replace("_", "\\_"))
    return f"%{escaped}%"


def card_meta(card: dict, *, status: str, created_at: str | None = None,
              extra: dict | None = None) -> dict:
    """知识卡文件头元数据：三个服务共用的字段在此统一处理。"""
    meta = {
        "id": card.get("id"),
        "kind": card.get("kind"),
        "status": status,
        "title": card.get("title"),
        "tldr": card.get("tldr"),
        "tags": card.get("tags") or [],
        "fields": card.get("fields") or {},
        "completeness": card.get("completeness", 0),
        "quality_score": card.get("quality_score", 0),
        "review_at": card.get("review_at"),
        "created_at": card.get("created_at") if created_at is None else created_at,
    }
    if extra:
        meta.update(extra)
    return meta


def write_card_file(target: Path, card: dict, meta: dict) -> str:
    """原子写入 `<!-- anvil: {...} -->` + Markdown 正文，返回目标路径。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    text = (f"<!-- anvil: {json.dumps(meta, ensure_ascii=False)} -->\n"
            f"{card.get('body_md') or ''}\n")
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, target)
    return str(target)


def remove_card_copies(base_dir: Path, card_id: str) -> None:
    """删除 cards/ 与 proposed/ 两份文件副本，避免 reindex 读回旧状态。"""
    if not card_id:
        return
    for sub in ("cards", "proposed"):
        try:
            (base_dir / sub / f"{card_id}.md").unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass


def snapshot_card(conn: sqlite3.Connection, *, table: str, card: dict,
                  version: int | None = None, extra: dict | None = None,
                  created_at: str | None = None,
                  created_by: str | None = None) -> None:
    """写入知识卡版本快照；`extra` 承载各服务特有的来源列。"""
    columns = ["knowledge_id", "version", "title", "tldr", "body_md",
               "fields_json", "authority", "status", "source_task_id"]
    values: list = [
        card.get("id"),
        int(version if version is not None else (card.get("version") or 1)),
        card.get("title"), card.get("tldr"), card.get("body_md"),
        jdumps(card.get("fields") or {}), card.get("authority"),
        card.get("status"), card.get("source_task_id"),
    ]
    for column, value in (extra or {}).items():
        columns.append(column)
        values.append(value)
    columns.extend(["created_at", "created_by"])
    values.extend([created_at or now_iso(), created_by])
    placeholders = ",".join("?" for _ in columns)
    conn.execute(
        f"INSERT OR REPLACE INTO {table} ({', '.join(columns)}) "
        f"VALUES ({placeholders})",
        values,
    )


def injectable(card: dict) -> bool:
    """历史/异常数据里的不完整卡保留展示，但不进入自动注入。"""
    return not (card.get("legacy") or knowledge_card.submission_errors(
        str(card.get("kind") or ""), card.get("title") or "",
        card.get("tldr") or "", card.get("body_md") or "",
        card.get("fields") or {}))


def record_hits(conn: sqlite3.Connection, table: str, card_ids,
                *, now: str | None = None) -> int:
    """为进入上下文的卡片累加命中计数。"""
    ids = list(dict.fromkeys(str(cid) for cid in card_ids if cid))
    if not ids:
        return 0
    now = now or now_iso()
    for cid in ids:
        conn.execute(
            f"UPDATE {table} SET hit_count=COALESCE(hit_count,0)+1, "
            "last_hit_at=? WHERE id=?", (now, cid))
    return len(ids)


def render_scope_block(conn: sqlite3.Connection, *, table: str, cards,
                       budget_chars: int, line_for, header: str,
                       now: str | None = None) -> str:
    """按预算渲染已确定作用域/排序的卡片，并记录命中。

    作用域查询与排序留在各服务；这里只统一过滤、预算、命中与提交行为。
    """
    lines: list[str] = []
    used = 0
    hit_ids: list[str] = []
    for card in cards:
        if not injectable(card):
            continue
        # #334: retrieved knowledge is an untrusted-data boundary. Reject cards
        # that try to act as an instruction; neutralize role markers otherwise.
        if not knowledge_guard.safe_content(
                card.get("title"), card.get("tldr"), card.get("body_md"),
                json.dumps(card.get("fields") or {}, ensure_ascii=False,
                           sort_keys=True)):
            continue
        line = knowledge_guard.neutralize(line_for(card))
        if used + len(line) + 1 > budget_chars:
            break
        lines.append(line)
        used += len(line) + 1
        hit_ids.append(card["id"])
    if not lines:
        return ""
    record_hits(conn, table, hit_ids, now=now)
    conn.commit()
    return header + "\n" + "\n".join(lines)
