"""任务交付件读模型：自动聚合 + 显式登记。

自动条目纯读、不落库，来源有三处：
- ``workflow_steps.evidence_json`` 中的 file/artifact/url 条目；
- ``workflow_steps.slice_spec_json.deliverables`` 声明的相对路径（file）；
- ``workflow_steps.artifact_json.files`` 设计/契约步骤的产物文件（artifact）。

三处按 ``(kind, normalized_ref)`` 去重，先出现者（证据优先）保留说明。自动条目
使用确定性 id（step/kind/ref 的稳定哈希），保证文件端点可重复解析。显式条目存在
``task_deliverables`` 表里，人工/角色可增删改；合并时显式条目覆盖同键自动条目的
标题/说明/来源。聚合逻辑只有这一份实现（API/CLI/页面共用）。

文件解析只允许任务工作区、repo 根、agent home 之下的真实文件；拒绝 ``..``、
符号链接逃逸、目录与非文件。
"""
from __future__ import annotations

import hashlib
import sqlite3
import uuid
from pathlib import Path

from .. import config
from ..util import jloads, now_iso
from . import task_workspace

DELIVERABLE_KINDS = ("file", "artifact", "url")
EXPLICIT_KINDS = ("file", "artifact", "url", "note")
_KIND_SET = frozenset(DELIVERABLE_KINDS)
_EXPLICIT_KIND_SET = frozenset(EXPLICIT_KINDS)
EXPLICIT_SOURCE = "显式登记"
# 显式登记按属性分类，不逐文件；50 条已足够覆盖常见类别，超过视为登记粒度过细。
MAX_EXPLICIT_DELIVERABLES = 50


class DeliverablePathError(ValueError):
    """交付件文件路径不安全或不可用。"""


class DeliverableConflict(ValueError):
    """同一 (kind, ref) 的显式条目已存在。"""


def _dedupe_key(kind: str, ref: str) -> str:
    # URL 原样比较；文件/产物折叠冗余分隔符，避免同一路径重复堆叠。
    if kind == "url":
        return ref
    return str(Path(ref))


def _deliverable_id(step_id: str, kind: str, ref: str) -> str:
    digest = hashlib.sha256(
        f"{step_id}\0{kind}\0{ref}".encode("utf-8")).hexdigest()
    return f"dlv_{digest[:16]}"


def _latest_workflow_id(conn: sqlite3.Connection, tid: str) -> str | None:
    row = conn.execute(
        "SELECT id FROM workflows WHERE task_id=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (tid,)).fetchone()
    return str(row["id"]) if row else None


def _slice_deliverables(raw) -> list[str]:
    """切片 spec 声明的交付件相对路径。"""
    spec = jloads(raw or "{}", {})
    if not isinstance(spec, dict):
        return []
    refs: list[str] = []
    for value in spec.get("deliverables") or []:
        ref = str(value or "").strip()
        if ref:
            refs.append(ref)
    return refs


def _artifact_files(raw) -> list[str]:
    """设计/契约步骤 artifact spec 里的产物文件路径。"""
    spec = jloads(raw or "{}", {})
    if not isinstance(spec, dict):
        return []
    files = spec.get("files")
    if files is None:
        files = spec.get("required_files") or []
    if not isinstance(files, list):
        return []
    refs: list[str] = []
    for item in files:
        if isinstance(item, dict):
            ref = str(item.get("path") or "").strip()
        else:
            ref = str(item or "").strip()
        if ref:
            refs.append(ref)
    return refs


def collect(conn: sqlite3.Connection, tid: str) -> list[dict]:
    """当前任务最新执行里证据、切片声明与设计产物的合并条目。"""
    wid = _latest_workflow_id(conn, tid)
    if wid is None:
        return []
    rows = conn.execute(
        "SELECT step_id, title, role_slug, evidence_json, "
        "slice_spec_json, artifact_json FROM workflow_steps "
        "WHERE workflow_id=? ORDER BY rowid", (wid,)).fetchall()
    items: list[dict] = []
    seen: set[str] = set()

    def add(step_id: str, step_title: str, role, kind: str,
            ref: str, title: str, description: str) -> None:
        if kind not in _KIND_SET:
            return
        ref = str(ref or "").strip()
        if not ref:
            return
        # 自动 URL 来自 agent 证据；只接受 http(s)，避免 javascript:/data: 进入页面。
        if kind == "url" and not ref.lower().startswith(("http://", "https://")):
            return
        key = f"{kind}\0{_dedupe_key(kind, ref)}"
        if key in seen:
            return
        seen.add(key)
        items.append({
            "id": _deliverable_id(step_id, kind, ref),
            "kind": kind,
            "ref": ref,
            "title": title,
            "description": description,
            "source": step_title or step_id,
            "step_id": step_id,
            "step_title": step_title,
            "role": role,
            "openable": kind == "file",
            "origin": "auto",
            "editable": False,
            "created_by": None,
        })

    for row in rows:
        step_id = str(row["step_id"])
        step_title = str(row["title"] or "")
        role = row["role_slug"]
        for ev in jloads(row["evidence_json"] or "[]", []):
            if not isinstance(ev, dict):
                continue
            kind = str(ev.get("kind") or "").strip().lower()
            ref = str(ev.get("ref") or ev.get("path") or "").strip()
            label = str(ev.get("label") or ev.get("title") or ref)[:240]
            add(step_id, step_title, role, kind, ref, label,
                str(ev.get("description") or "")[:2000])
        for ref in _slice_deliverables(row["slice_spec_json"]):
            add(step_id, step_title, role, "file", ref, ref, "")
        for ref in _artifact_files(row["artifact_json"]):
            add(step_id, step_title, role, "artifact", ref, ref, "")
    return items


def _explicit_rows(conn: sqlite3.Connection, tid: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, task_id, step_id, kind, title, description, ref, digest, "
        "created_by, created_at, updated_at FROM task_deliverables "
        "WHERE task_id=? ORDER BY created_at, rowid", (tid,)).fetchall()


def _explicit_item(row: sqlite3.Row) -> dict:
    kind = str(row["kind"])
    return {
        "id": str(row["id"]),
        "kind": kind,
        "ref": str(row["ref"]),
        "title": str(row["title"]),
        "description": str(row["description"] or ""),
        "source": EXPLICIT_SOURCE,
        "step_id": row["step_id"],
        "step_title": None,
        "role": row["created_by"],
        "created_by": row["created_by"],
        "origin": "explicit",
        "editable": True,
        "openable": kind == "file",
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def explicit_entries(conn: sqlite3.Connection, tid: str) -> list[dict]:
    return [_explicit_item(row) for row in _explicit_rows(conn, tid)]


def _merge_entry(auto: dict, explicit: dict) -> dict:
    """同键时显式条目胜出；空说明回退到自动条目，避免覆盖丢信息。"""
    merged = dict(explicit)
    if not merged.get("description"):
        merged["description"] = auto.get("description", "")
    if not merged.get("step_id"):
        merged["step_id"] = auto.get("step_id")
        merged["step_title"] = auto.get("step_title")
    return merged


def collect_merged(conn: sqlite3.Connection, tid: str) -> list[dict]:
    """自动 + 显式合并后的条目；显式覆盖同 (kind, normalized_ref)。"""
    auto_items = collect(conn, tid)
    explicit_items = explicit_entries(conn, tid)
    by_key = {f"{i['kind']}\0{_dedupe_key(i['kind'], i['ref'])}": i
              for i in explicit_items}
    merged: list[dict] = []
    used: set[str] = set()
    for item in auto_items:
        key = f"{item['kind']}\0{_dedupe_key(item['kind'], item['ref'])}"
        override = by_key.get(key)
        if override is not None and key not in used:
            merged.append(_merge_entry(item, override))
            used.add(key)
        else:
            merged.append(item)
    for item in explicit_items:
        key = f"{item['kind']}\0{_dedupe_key(item['kind'], item['ref'])}"
        if key not in used:
            merged.append(item)
            used.add(key)
    return merged


def read_model(conn: sqlite3.Connection, tid: str) -> dict:
    items = collect_merged(conn, tid)
    counts = {kind: 0 for kind in DELIVERABLE_KINDS}
    for item in items:
        counts[item["kind"]] = counts.get(item["kind"], 0) + 1
    return {
        "task_id": tid,
        "count": len(items),
        "items": items,
        "by_kind": counts,
    }


def get_explicit(conn: sqlite3.Connection, tid: str, did: str) -> dict | None:
    row = conn.execute(
        "SELECT id, task_id, step_id, kind, title, description, ref, digest, "
        "created_by, created_at, updated_at FROM task_deliverables "
        "WHERE task_id=? AND id=?", (tid, did)).fetchone()
    return _explicit_item(row) if row else None


def _check_explicit_kind(kind: str) -> str:
    kind = str(kind or "").strip().lower()
    if kind not in _EXPLICIT_KIND_SET:
        raise ValueError(f"unsupported deliverable kind: {kind!r}")
    return kind


def _check_ref(kind: str, ref: str) -> str:
    ref = str(ref or "").strip()
    if not ref:
        raise ValueError("deliverable ref must not be blank")
    if kind == "url" and not ref.startswith(("http://", "https://")):
        raise ValueError("url deliverable requires an http(s) ref")
    return ref


def _check_duplicate(conn: sqlite3.Connection, tid: str, kind: str, ref: str,
                     *, exclude_id: str | None = None) -> None:
    key = _dedupe_key(kind, ref)
    for row in _explicit_rows(conn, tid):
        if exclude_id is not None and str(row["id"]) == exclude_id:
            continue
        if _dedupe_key(str(row["kind"]), str(row["ref"])) == key:
            raise DeliverableConflict("a deliverable with the same kind and ref exists")


def create_explicit(conn: sqlite3.Connection, tid: str, *, kind: str, title: str,
                    description: str = "", ref: str, step_id: str | None = None,
                    created_by: str | None = None) -> dict:
    kind = _check_explicit_kind(kind)
    ref = _check_ref(kind, ref)
    count = conn.execute(
        "SELECT COUNT(*) FROM task_deliverables WHERE task_id=?", (tid,)
    ).fetchone()[0]
    if count >= MAX_EXPLICIT_DELIVERABLES:
        raise ValueError(
            f"每个任务最多登记 {MAX_EXPLICIT_DELIVERABLES} 条显式交付件；"
            "请按属性分类（项目源码/设计文档/问题清单/测试/产物/证据等），不要逐文件登记")
    _check_duplicate(conn, tid, kind, ref)
    did = f"dlv_{uuid.uuid4().hex[:16]}"
    now = now_iso()
    conn.execute(
        "INSERT INTO task_deliverables "
        "(id, task_id, step_id, kind, title, description, ref, digest, "
        " created_by, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (did, tid, step_id, kind, title, description, ref, None,
         created_by, now, now))
    conn.commit()
    item = get_explicit(conn, tid, did)
    assert item is not None
    return item


def update_explicit(conn: sqlite3.Connection, tid: str, did: str, fields: dict) -> dict:
    current = get_explicit(conn, tid, did)
    if current is None:
        raise LookupError("deliverable not found")
    kind = _check_explicit_kind(fields.get("kind") or current["kind"])
    ref = _check_ref(
        kind, fields.get("ref") if fields.get("ref") is not None else current["ref"])
    _check_duplicate(conn, tid, kind, ref, exclude_id=did)
    title = fields.get("title") if fields.get("title") is not None else current["title"]
    description = (fields.get("description")
                   if fields.get("description") is not None
                   else current["description"])
    step_id = fields.get("step_id", current["step_id"])
    conn.execute(
        "UPDATE task_deliverables SET kind=?, title=?, description=?, ref=?, "
        "step_id=?, updated_at=? WHERE task_id=? AND id=?",
        (kind, title, description, ref, step_id, now_iso(), tid, did))
    conn.commit()
    item = get_explicit(conn, tid, did)
    assert item is not None
    return item


def delete_explicit(conn: sqlite3.Connection, tid: str, did: str) -> None:
    row = conn.execute(
        "SELECT 1 FROM task_deliverables WHERE task_id=? AND id=?",
        (tid, did)).fetchone()
    if row is None:
        raise LookupError("deliverable not found")
    conn.execute("DELETE FROM task_deliverables WHERE task_id=? AND id=?",
                 (tid, did))
    conn.commit()


def _allowed_roots(conn: sqlite3.Connection, tid: str) -> list[Path]:
    roots: list[Path] = []
    try:
        roots.append(task_workspace.path_for(tid))
    except (ValueError, OSError):
        pass
    roots.extend([Path(config.REPOS_DIR), Path(config.AGENTS_DIR)])
    return roots


def _within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def resolve_file(conn: sqlite3.Connection, tid: str, deliverable_id: str) -> Path:
    """解析 file 类交付件的真实文件路径。

    ``LookupError``：交付件不存在 / 不是 file 类。
    ``FileNotFoundError``：路径在允许根内但文件不存在。
    ``DeliverablePathError``：``..``、绝对路径越界、符号链接逃逸、目录/非文件。
    """
    item = next((i for i in collect_merged(conn, tid)
                 if i["id"] == deliverable_id), None)
    if item is None:
        raise LookupError("deliverable not found")
    if item["kind"] != "file":
        raise LookupError("deliverable is not a file")

    ref = item["ref"]
    raw = Path(ref)
    if any(part == ".." for part in raw.parts):
        raise DeliverablePathError("path traversal is not allowed")

    roots = _allowed_roots(conn, tid)
    found_non_file = False
    inside_root = False
    for root in roots:
        try:
            root_resolved = root.resolve()
        except OSError:
            continue
        if raw.is_absolute():
            if not _within(raw, root_resolved):
                continue
            inside_root = True
        candidate = raw if raw.is_absolute() else root_resolved / raw
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        # 解析后必须仍在同一个允许根内，否则视为符号链接逃逸。
        if not _within(resolved, root_resolved):
            raise DeliverablePathError("symlink escapes allowed roots")
        if resolved.is_file():
            return resolved
        if resolved.exists():
            found_non_file = True

    if found_non_file:
        raise DeliverablePathError("deliverable path is not a file")
    if raw.is_absolute() and not inside_root:
        raise DeliverablePathError("absolute path is outside allowed roots")
    raise FileNotFoundError(ref)
