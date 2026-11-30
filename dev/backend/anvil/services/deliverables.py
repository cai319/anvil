"""任务交付件读模型：聚合工作流步骤证据、切片声明与设计产物。

纯读模型，不落库，来源有三处：
- ``workflow_steps.evidence_json`` 中的 file/artifact/url 条目；
- ``workflow_steps.slice_spec_json.deliverables`` 声明的相对路径（file）；
- ``workflow_steps.artifact_json.files`` 设计/契约步骤的产物文件（artifact）。

三处按 ``(kind, normalized_ref)`` 去重，先出现者（证据优先）保留说明。自动条目
使用确定性 id（step/kind/ref 的稳定哈希），保证文件端点可重复解析；显式登记
不在本模块范围内（见后续 ticket）。

文件解析只允许任务工作区、repo 根、agent home 之下的真实文件；拒绝 ``..``、
符号链接逃逸、目录与非文件。
"""
from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

from .. import config
from ..util import jloads
from . import task_workspace

DELIVERABLE_KINDS = ("file", "artifact", "url")
_KIND_SET = frozenset(DELIVERABLE_KINDS)


class DeliverablePathError(ValueError):
    """交付件文件路径不安全或不可用。"""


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


def read_model(conn: sqlite3.Connection, tid: str) -> dict:
    items = collect(conn, tid)
    counts = {kind: 0 for kind in DELIVERABLE_KINDS}
    for item in items:
        counts[item["kind"]] = counts.get(item["kind"], 0) + 1
    return {
        "task_id": tid,
        "count": len(items),
        "items": items,
        "by_kind": counts,
    }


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
    item = next((i for i in collect(conn, tid) if i["id"] == deliverable_id), None)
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
