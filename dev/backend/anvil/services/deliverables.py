"""任务交付件读模型：自动聚合 + 显式登记。

自动条目纯读、不落库，来源有三处：
- ``workflow_steps.evidence_json`` 中的 file/artifact/url 条目；
- ``workflow_steps.slice_spec_json.deliverables`` 声明的相对路径（file）；
- ``workflow_steps.artifact_json.files`` 设计/契约步骤的产物文件（artifact）。

三处按 ``(kind, normalized_ref)`` 去重，先出现者（证据优先）保留说明。证据里的
file/artifact 只要不在 ``work/``、``tests/``、``logs/`` 等过程区，就归为核心交付件。
自动条目使用确定性 id（step/kind/ref 的稳定哈希），保证文件端点可重复解析。显式
条目存在 ``task_deliverables`` 表里，人工/角色可增删改；合并时显式条目覆盖同键自动
条目的标题/说明/来源。聚合逻辑只有这一份实现（API/CLI/页面共用）。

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


# 过程区路径：工作日志、测试夹具、依赖与运行数据不应进入核心交付件。
_PROCESS_PREFIXES = (
    "work/", "tests/", "node_modules/", ".git/", "data/", "tmp/", "logs/",
)


def _is_process_ref(ref: str) -> bool:
    normalized = str(Path(str(ref).replace("\\", "/")))
    if normalized.startswith("./"):
        normalized = normalized[2:]
    return (normalized in {p.rstrip("/") for p in _PROCESS_PREFIXES}
            or normalized.startswith(_PROCESS_PREFIXES))


def _dedupe_key(kind: str, ref: str) -> str:
    # URL 原样比较；文件/产物折叠冗余分隔符，避免同一路径重复堆叠。
    if kind == "url":
        return ref
    return str(Path(ref))


def _task_relative_ref(conn: sqlite3.Connection, tid: str, kind: str,
                       ref: str) -> str:
    """显式登记的绝对路径折叠为任务工作区相对路径，供去重使用。"""
    if kind == "url":
        return ref
    path = Path(ref)
    if not path.is_absolute():
        return str(path)
    try:
        row = task_workspace.get(conn, tid)
        root = (Path(row["path"]) if row and row.get("path")
                else task_workspace.path_for(tid)).resolve()
        return str(path.resolve().relative_to(root))
    except (OSError, ValueError):
        return str(path)


# v1.8x #232: canonical execution coordinate returned with every deliverable.
# ``step_id`` stays as the legacy alias; ``slice_id`` is the execution identity.
COORD_FIELDS = ("workflow_id", "slice_id", "cycle_id", "loop_item_id", "run_id")


def _deliverable_id(slice_id: str, kind: str, ref: str) -> str:
    """Stable auto-entry id from the canonical execution identity.

    ``slice_id`` equals the legacy ``step_id`` for existing rows, so ids stay
    unchanged across the step_id -> slice_id rename (spec Appendix F.4).
    """
    digest = hashlib.sha256(
        f"{slice_id}\0{kind}\0{ref}".encode("utf-8")).hexdigest()
    return f"dlv_{digest[:16]}"


def _slice_coordinates(conn: sqlite3.Connection, workflow_id: str | None,
                       step_id: str | None,
                       run_id: str | None = None) -> dict:
    """Project workflow/slice/cycle/loop/run coordinates for an execution row.

    The shadow ``workflow_slices`` row is authoritative; if it is missing (a
    pre-#208 row or a partial database) fall back to the flat address
    ``slice_id = step_id`` with no cycle/loop rather than guessing.
    """
    slice_id = str(step_id or "") or None
    coords = {"workflow_id": workflow_id, "slice_id": slice_id,
              "cycle_id": None, "loop_item_id": None, "run_id": run_id}
    if not workflow_id or not slice_id:
        return coords
    try:
        row = conn.execute(
            "SELECT slice_id, cycle_id, loop_item_id, run_id FROM workflow_slices "
            "WHERE workflow_id=? AND slice_id=? LIMIT 1",
            (workflow_id, slice_id)).fetchone()
    except sqlite3.OperationalError:
        row = None
    if row is not None:
        coords["slice_id"] = row["slice_id"] or slice_id
        coords["cycle_id"] = row["cycle_id"]
        coords["loop_item_id"] = row["loop_item_id"]
        coords["run_id"] = row["run_id"] or run_id
    return coords


def _finding_coordinates(conn: sqlite3.Connection, tid: str,
                         finding_id: str) -> dict | None:
    try:
        row = conn.execute(
            "SELECT workflow_id, slice_id, cycle_id, loop_item_id, run_id "
            "FROM task_findings WHERE task_id=? AND id=?",
            (tid, finding_id)).fetchone()
    except sqlite3.OperationalError:
        return None
    if row is None:
        return None
    return {field: row[field] for field in COORD_FIELDS}


def _resolve_explicit_coordinates(conn: sqlite3.Connection, tid: str,
                                  step_id: str | None,
                                  finding_id: str | None) -> dict:
    """Coordinates for an explicit deliverable.

    An explicit ``step_id`` wins (latest workflow); otherwise the deliverable
    inherits the linked finding's coordinate. Task-level entries stay NULL.
    """
    if step_id:
        return _slice_coordinates(
            conn, _latest_workflow_id(conn, tid), step_id)
    if finding_id:
        inherited = _finding_coordinates(conn, tid, finding_id)
        if inherited is not None:
            return inherited
    return {field: None for field in COORD_FIELDS}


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
    """当前任务最新执行里证据、切片声明与设计产物的合并条目。

    分类在读取时计算：URL 证据、切片声明、设计/契约产物，以及不在过程区
    （``_PROCESS_PREFIXES``）的 file/artifact 证据是 core；过程区里的证据是
    process。同一 (kind, ref) 先出现 process、后出现 core 时把已有条目就地提升
    为 core，保留先出现的标题/说明/位置与稳定 id。
    """
    wid = _latest_workflow_id(conn, tid)
    if wid is None:
        return []
    rows = conn.execute(
        "SELECT step_id, title, role_slug, evidence_json, "
        "slice_spec_json, artifact_json, run_id FROM workflow_steps "
        "WHERE workflow_id=? ORDER BY rowid", (wid,)).fetchall()
    items: list[dict] = []
    seen: dict[str, int] = {}
    coords_cache: dict[str, dict] = {}

    def add(step_id: str, step_title: str, role, kind: str,
            ref: str, title: str, description: str, category: str,
            coords: dict) -> None:
        if kind not in _KIND_SET:
            return
        ref = str(ref or "").strip()
        if not ref:
            return
        # 自动 URL 来自 agent 证据；只接受 http(s)，避免 javascript:/data: 进入页面。
        if kind == "url" and not ref.lower().startswith(("http://", "https://")):
            return
        key = f"{kind}\0{_dedupe_key(kind, ref)}"
        index = seen.get(key)
        if index is not None:
            # core 优先：后续声明把它提升为核心，但不覆盖先出现者的元数据。
            if category == "core":
                items[index]["category"] = "core"
            return
        seen[key] = len(items)
        slice_id = str(coords.get("slice_id") or step_id)
        items.append({
            "id": _deliverable_id(slice_id, kind, ref),
            "deliverable_id": _deliverable_id(slice_id, kind, ref),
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
            "category": category,
            "finding_id": None,
            "workflow_id": coords.get("workflow_id"),
            "slice_id": coords.get("slice_id"),
            "cycle_id": coords.get("cycle_id"),
            "loop_item_id": coords.get("loop_item_id"),
            "run_id": coords.get("run_id"),
        })

    for row in rows:
        step_id = str(row["step_id"])
        step_title = str(row["title"] or "")
        role = row["role_slug"]
        coords = coords_cache.get(step_id)
        if coords is None:
            coords = _slice_coordinates(conn, wid, step_id, row["run_id"])
            coords_cache[step_id] = coords
        for ev in jloads(row["evidence_json"] or "[]", []):
            if not isinstance(ev, dict):
                continue
            kind = str(ev.get("kind") or "").strip().lower()
            ref = str(ev.get("ref") or ev.get("path") or "").strip()
            label = str(ev.get("label") or ev.get("title") or ref)[:240]
            normalized = _task_relative_ref(conn, tid, kind, ref)
            add(step_id, step_title, role, kind, ref, label,
                str(ev.get("description") or "")[:2000],
                "core" if kind == "url" or not _is_process_ref(normalized)
                else "process", coords)
        for ref in _slice_deliverables(row["slice_spec_json"]):
            add(step_id, step_title, role, "file", ref, ref, "", "core", coords)
        for ref in _artifact_files(row["artifact_json"]):
            add(step_id, step_title, role, "artifact", ref, ref, "", "core",
                coords)
    return items


def _explicit_rows(conn: sqlite3.Connection, tid: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, task_id, step_id, workflow_id, slice_id, cycle_id, "
        "loop_item_id, run_id, kind, title, description, ref, digest, "
        "finding_id, created_by, created_at, updated_at FROM task_deliverables "
        "WHERE task_id=? ORDER BY created_at, rowid", (tid,)).fetchall()


def _explicit_item(row: sqlite3.Row) -> dict:
    kind = str(row["kind"])
    return {
        "id": str(row["id"]),
        "deliverable_id": str(row["id"]),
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
        "category": "core",
        "finding_id": row["finding_id"],
        "workflow_id": row["workflow_id"],
        "slice_id": row["slice_id"],
        "cycle_id": row["cycle_id"],
        "loop_item_id": row["loop_item_id"],
        "run_id": row["run_id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def explicit_entries(conn: sqlite3.Connection, tid: str, *,
                     finding_id: str | None = None) -> list[dict]:
    """显式条目；传 ``finding_id`` 时只返回挂在该 finding 下的条目。"""
    rows = _explicit_rows(conn, tid)
    if finding_id is not None:
        rows = [row for row in rows if row["finding_id"] == finding_id]
    return [_explicit_item(row) for row in rows]


def _merge_entry(auto: dict, explicit: dict) -> dict:
    """同键时显式条目胜出；空说明回退到自动条目，避免覆盖丢信息。

    显式条目一律算 core（人工登记即核心交付件），并保留显式行的 finding 关联。
    """
    merged = dict(explicit)
    merged["category"] = "core"
    merged["finding_id"] = explicit.get("finding_id")
    if not merged.get("description"):
        merged["description"] = auto.get("description", "")
    if not merged.get("step_id"):
        merged["step_id"] = auto.get("step_id")
        merged["step_title"] = auto.get("step_title")
    # Explicit entries may be task-level (no step); borrow the auto row's
    # execution coordinate so the merged entry still traces to its slice.
    for field in COORD_FIELDS:
        if not merged.get(field):
            merged[field] = auto.get(field)
    return merged


def collect_merged(conn: sqlite3.Connection, tid: str) -> list[dict]:
    """自动 + 显式合并后的条目；显式覆盖同 (kind, normalized_ref)。"""
    auto_items = collect(conn, tid)
    explicit_items = explicit_entries(conn, tid)

    def key_of(item: dict) -> str:
        return (f"{item['kind']}\0"
                f"{_task_relative_ref(conn, tid, item['kind'], item['ref'])}")

    by_key = {key_of(item): item for item in explicit_items}
    merged: list[dict] = []
    used: set[str] = set()
    for item in auto_items:
        key = key_of(item)
        override = by_key.get(key)
        if override is not None and key not in used:
            merged.append(_merge_entry(item, override))
            used.add(key)
        else:
            merged.append(item)
    for item in explicit_items:
        key = key_of(item)
        if key not in used:
            merged.append(item)
            used.add(key)
    return merged


def read_model(conn: sqlite3.Connection, tid: str) -> dict:
    merged = collect_merged(conn, tid)
    # finding 关联条目只在 finding 详情展示，从任务交付件页移出。
    items = [item for item in merged if not item.get("finding_id")]
    counts = {kind: 0 for kind in DELIVERABLE_KINDS}
    core_count = 0
    for item in items:
        counts[item["kind"]] = counts.get(item["kind"], 0) + 1
        if item.get("category") == "core":
            core_count += 1
    process_count = len(items) - core_count
    return {
        "task_id": tid,
        "count": len(items),
        "core_count": core_count,
        "process_count": process_count,
        "items": items,
        "by_kind": counts,
        "by_category": {"core": core_count, "process": process_count},
    }


def get_explicit(conn: sqlite3.Connection, tid: str, did: str) -> dict | None:
    row = conn.execute(
        "SELECT id, task_id, step_id, workflow_id, slice_id, cycle_id, "
        "loop_item_id, run_id, kind, title, description, ref, digest, "
        "finding_id, created_by, created_at, updated_at FROM task_deliverables "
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


def _check_finding(conn: sqlite3.Connection, tid: str,
                   finding_id: str | None) -> str | None:
    """校验 finding 存在且属于同一任务；空值表示不关联。"""
    fid = str(finding_id or "").strip()
    if not fid:
        return None
    row = conn.execute(
        "SELECT task_id FROM task_findings WHERE id=?", (fid,)).fetchone()
    if row is None or str(row["task_id"]) != str(tid):
        raise ValueError("finding not found for this task")
    return fid


def create_explicit(conn: sqlite3.Connection, tid: str, *, kind: str, title: str,
                    description: str = "", ref: str, step_id: str | None = None,
                    finding_id: str | None = None,
                    created_by: str | None = None) -> dict:
    kind = _check_explicit_kind(kind)
    ref = _check_ref(kind, ref)
    checked_finding = _check_finding(conn, tid, finding_id)
    count = conn.execute(
        "SELECT COUNT(*) FROM task_deliverables WHERE task_id=?", (tid,)
    ).fetchone()[0]
    if count >= MAX_EXPLICIT_DELIVERABLES:
        raise ValueError(
            f"每个任务最多登记 {MAX_EXPLICIT_DELIVERABLES} 条显式交付件；"
            "请按属性分类（项目源码/设计文档/问题清单/测试/产物/证据等），不要逐文件登记")
    _check_duplicate(conn, tid, kind, ref)
    coords = _resolve_explicit_coordinates(conn, tid, step_id, checked_finding)
    did = f"dlv_{uuid.uuid4().hex[:16]}"
    now = now_iso()
    conn.execute(
        "INSERT INTO task_deliverables "
        "(id, task_id, step_id, workflow_id, slice_id, cycle_id, loop_item_id, "
        " run_id, kind, title, description, ref, digest, finding_id, created_by, "
        " created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (did, tid, step_id, coords["workflow_id"], coords["slice_id"],
         coords["cycle_id"], coords["loop_item_id"], coords["run_id"],
         kind, title, description, ref, None, checked_finding, created_by,
         now, now))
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
    # 用 ``in fields`` 区分“未提供”和“显式清空”：PATCH null 表示解除关联。
    if "finding_id" in fields:
        finding_id = _check_finding(conn, tid, fields.get("finding_id"))
    else:
        finding_id = current["finding_id"]
    # 坐标随 step/finding 关联重算，保证写入与返回一致。
    coords = _resolve_explicit_coordinates(conn, tid, step_id, finding_id)
    conn.execute(
        "UPDATE task_deliverables SET kind=?, title=?, description=?, ref=?, "
        "step_id=?, workflow_id=?, slice_id=?, cycle_id=?, loop_item_id=?, "
        "run_id=?, finding_id=?, updated_at=? WHERE task_id=? AND id=?",
        (kind, title, description, ref, step_id, coords["workflow_id"],
         coords["slice_id"], coords["cycle_id"], coords["loop_item_id"],
         coords["run_id"], finding_id, now_iso(), tid, did))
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
