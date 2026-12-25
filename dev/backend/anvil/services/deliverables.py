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
import stat
import uuid
from dataclasses import dataclass
from pathlib import Path

from .. import config
from ..definition_schema import DELIVERABLE_CATEGORIES
from ..util import ConflictError, jloads, now_iso
from . import task_workspace

DELIVERABLE_KINDS = ("file", "artifact", "url")
EXPLICIT_KINDS = ("file", "artifact", "url", "note")
_KIND_SET = frozenset(DELIVERABLE_KINDS)
_EXPLICIT_KIND_SET = frozenset(EXPLICIT_KINDS)
EXPLICIT_SOURCE = "显式登记"
# 显式登记按属性分类，不逐文件；50 条已足够覆盖常见类别，超过视为登记粒度过细。
MAX_EXPLICIT_DELIVERABLES = 50


@dataclass(frozen=True)
class DeliverableBlocker:
    """Structured readiness blocker raised by the deliverable contract."""

    code: str
    message: str
    evidence: dict


class DeliverablePathError(ValueError):
    """交付件文件路径不安全或不可用。"""


class DeliverableConflict(ValueError):
    """同一 (kind, ref) 的显式条目已存在。"""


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


def _workflow_for_task(conn: sqlite3.Connection, tid: str,
                       workflow_id: str | None = None) -> str | None:
    """Resolve an explicit workflow scoped to the task, else the latest one."""
    if not workflow_id:
        return _latest_workflow_id(conn, tid)
    row = conn.execute(
        "SELECT id FROM workflows WHERE id=? AND task_id=?",
        (str(workflow_id), tid)).fetchone()
    if row is None:
        raise LookupError(
            f"workflow {workflow_id} does not belong to task {tid}")
    return str(row["id"])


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


def normalize_declarations(raw) -> list[dict]:
    """Canonical deliverable declaration IR.

    Accepts both shapes written over time: legacy bare path strings and the
    ``{category, ref, required}`` objects introduced by ADR-0019. Non-object
    entries are ignored, keeping legacy definitions on their previous
    (non-gating) behaviour.
    """
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for decl in raw:
        if not isinstance(decl, dict):
            continue
        category = str(decl.get("category") or "").strip().lower()
        ref = str(decl.get("ref") or "").strip()
        if category not in DELIVERABLE_CATEGORIES or not ref:
            continue
        item: dict = {
            "category": category,
            "ref": ref,
            "required": bool(decl.get("required", True)),
        }
        kind = str(decl.get("kind") or "").strip().lower()
        if kind in _EXPLICIT_KIND_SET:
            item["kind"] = kind
        for key in ("title", "description"):
            value = str(decl.get(key) or "").strip()
            if value:
                item[key] = value
        out.append(item)
    return out


def _declaration_keys(raw) -> set[tuple[str, str]]:
    return {(item["category"], item["ref"])
            for item in normalize_declarations(raw)}


def uncarried_declarations(source_steps, compiled_steps, *,
                           source_id, compiled_id) -> list[str]:
    """返回声明没有被编译行完整携带的 source step id。

    展开可能把一个逻辑步骤复制成多行（loop 的每个 cycle 一行），因此每个
    对应编译行都必须携带同一份声明。缺少任何一行、或任一行声明不一致，都
    视为未携带。
    """
    carried: dict[str, list[set[tuple[str, str]]]] = {}
    for step in compiled_steps:
        sid = str(compiled_id(step) or "")
        if not sid:
            continue
        carried.setdefault(sid, []).append(
            _declaration_keys(step.get("deliverables")))
    missing: list[str] = []
    for step in source_steps:
        declarations = normalize_declarations(step.get("deliverables"))
        if not declarations:
            continue
        sid = str(source_id(step) or "")
        expected = {(item["category"], item["ref"]) for item in declarations}
        rows = carried.get(sid)
        if not rows or any(row != expected for row in rows):
            missing.append(sid or "<unknown>")
    return missing


def _source_declaration_keys(definition) -> set[tuple[str, str]]:
    """definitions 中可执行叶子步骤声明的交付件键集合。

    只统计最终会提交产出的 step：loop-mode step 自身不是产出者（其声明在
    schema 层被拒绝），loop body 递归统计；静态切片的 execute 步骤单独统计。
    """
    keys: set[tuple[str, str]] = set()
    if not isinstance(definition, dict):
        return keys

    def walk(step) -> None:
        if not isinstance(step, dict):
            return
        loop = step.get("loop")
        if isinstance(loop, dict):
            body = loop.get("body")
            if isinstance(body, list):
                for nested in body:
                    walk(nested)
            return
        keys.update(_declaration_keys(step.get("deliverables")))

    roots = definition.get("steps")
    if roots is None:
        roots = definition.get("children")
    if isinstance(roots, list):
        for step in roots:
            walk(step)
    slices = definition.get("slices")
    if isinstance(slices, list):
        for raw_slice in slices:
            if not isinstance(raw_slice, dict):
                continue
            specs = raw_slice.get("execute_steps") or raw_slice.get("tasks") or []
            if isinstance(specs, dict):
                specs = [specs]
            if isinstance(specs, list):
                for spec in specs:
                    if isinstance(spec, dict):
                        keys.update(_declaration_keys(
                            spec.get("deliverables")))
    return keys


def lost_source_declarations(definition,
                             compiled_steps) -> list[tuple[str, str]]:
    """创建期 backstop：源定义里声明过、但落库步骤中完全不存在的键。"""
    compiled: set[tuple[str, str]] = set()
    for step in compiled_steps:
        if isinstance(step, dict):
            compiled.update(_declaration_keys(step.get("deliverables")))
    return sorted(_source_declaration_keys(definition) - compiled)


def collect(conn: sqlite3.Connection, tid: str, *,
            workflow_id: str | None = None) -> list[dict]:
    """当前任务执行里证据、切片声明与设计产物的合并条目。

    默认取最新执行；传入 ``workflow_id`` 时只看该执行（门禁验收旧执行时用）。
    分类在读取时计算：URL 证据、切片声明、设计/契约产物是 core；其余 step
    evidence 的 file/artifact 是 process。同一 (kind, ref) 先出现 process、后出现
    core 时把已有条目就地提升为 core，保留先出现的标题/说明/位置与稳定 id。
    """
    wid = _workflow_for_task(conn, tid, workflow_id)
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
            "digest": None,
            "deliverable_category": None,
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
            add(step_id, step_title, role, kind, ref, label,
                str(ev.get("description") or "")[:2000],
                "core" if kind == "url" else "process", coords)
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
        "deliverable_category, finding_id, created_by, created_at, updated_at "
        "FROM task_deliverables WHERE task_id=? ORDER BY created_at, rowid",
        (tid,)).fetchall()


def _explicit_item(row: sqlite3.Row) -> dict:
    kind = str(row["kind"])
    return {
        "id": str(row["id"]),
        "deliverable_id": str(row["id"]),
        "kind": kind,
        "ref": str(row["ref"]),
        "title": str(row["title"]),
        "description": str(row["description"] or ""),
        "digest": row["digest"],
        "deliverable_category": row["deliverable_category"],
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
                     finding_id: str | None = None,
                     workflow_id: str | None = None) -> list[dict]:
    """显式条目；可按 finding 或执行范围过滤。

    任务级登记（``workflow_id`` 为空）在所有执行范围内都有效；绑定到其他
    执行的显式条目不能为当前执行的完整性门禁充数。
    """
    rows = _explicit_rows(conn, tid)
    if finding_id is not None:
        rows = [row for row in rows if row["finding_id"] == finding_id]
    if workflow_id is not None:
        rows = [row for row in rows
                if not row["workflow_id"]
                or str(row["workflow_id"]) == str(workflow_id)]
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


def collect_merged(conn: sqlite3.Connection, tid: str, *,
                   workflow_id: str | None = None) -> list[dict]:
    """自动 + 显式合并后的条目；显式覆盖同 (kind, normalized_ref)。"""
    auto_items = collect(conn, tid, workflow_id=workflow_id)
    explicit_items = explicit_entries(conn, tid, workflow_id=workflow_id)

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
            merged.append(by_key[key])
            used.add(key)
    return merged


def read_model(conn: sqlite3.Connection, tid: str) -> dict:
    merged = collect_merged(conn, tid)
    # finding 关联条目只在 finding 详情展示，从任务交付件页移出。
    items = [item for item in merged if not item.get("finding_id")]
    # 目录级核心交付件吸收其下的逐文件自动条目，避免 core + process 双份。
    core_dirs = [
        str(item["ref"]).rstrip("/") for item in items
        if item.get("category") == "core" and item.get("kind") == "artifact"
        and any(part in str(item["ref"]).lower() for part in ("/", "."))
    ]
    if core_dirs:
        items = [
            item for item in items
            if not (item.get("origin") == "auto"
                    and item.get("category") == "process"
                    and any(str(item["ref"]) == directory
                            or str(item["ref"]).startswith(directory + "/")
                            for directory in core_dirs))
        ]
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
        "deliverable_category, finding_id, created_by, created_at, updated_at "
        "FROM task_deliverables WHERE task_id=? AND id=?", (tid, did)).fetchone()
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



def _check_category(value: str | None) -> str | None:
    if value is None or str(value).strip() == "":
        return None
    category = str(value).strip().lower()
    if category not in DELIVERABLE_CATEGORIES:
        raise ValueError(
            f"unsupported deliverable category: {value!r}; expected one of "
            f"{', '.join(DELIVERABLE_CATEGORIES)}")
    return category


def _contract_roots(conn: sqlite3.Connection, tid: str) -> list[Path]:
    """Roots a declared contract deliverable may live in (task workspace only).

    Shared REPOS_DIR/AGENTS_DIR are intentionally excluded: another task's or
    role's files must never satisfy a contract deliverable fingerprint.
    """
    try:
        return [task_workspace.path_for(tid)]
    except (ValueError, OSError):
        return []


def _resolve_ref_path(conn: sqlite3.Connection, tid: str,
                      ref: str, *, roots: list[Path] | None = None
                      ) -> Path | None:
    """Resolve a file/dir ref inside an allowed root; None when missing."""
    raw = Path(str(ref))
    if any(part == ".." for part in raw.parts):
        return None
    for root in (roots if roots is not None else _allowed_roots(conn, tid)):
        try:
            root_resolved = root.resolve()
        except OSError:
            continue
        candidate = raw if raw.is_absolute() else root_resolved / raw
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if _within(resolved, root_resolved):
            return resolved
    return None


def _snapshot_digest(path: Path | None) -> str | None:
    """sha256 of a file, or a stable manifest hash for a directory."""
    if path is None:
        return None
    try:
        if path.is_file():
            digest = hashlib.sha256()
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(65536), b""):
                    digest.update(chunk)
            return digest.hexdigest()
        if path.is_dir():
            # rglob may silently skip unreadable directories. Enumerate every
            # regular file without following links, preserving manifest order.
            pending = [path]
            files: list[Path] = []
            while pending:
                for child in pending.pop().iterdir():
                    mode = child.lstat().st_mode
                    if stat.S_ISDIR(mode):
                        pending.append(child)
                    elif stat.S_ISREG(mode):
                        files.append(child)
            lines: list[str] = []
            for child in sorted(files):
                rel = child.relative_to(path).as_posix()
                file_digest = _snapshot_digest(child)
                if file_digest is None:
                    return None
                lines.append(f"{rel} {file_digest}")
            return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()
    except OSError:
        return None
    return None


def _category_for_ref(ref: str, *, kind: str = "",
                      process: bool = False) -> str:
    """Best-effort semantic category for auto/legacy entries."""
    text = str(ref or "").replace("\\", "/").lower()
    if "/tests/" in text or text.endswith((".test.mjs", ".test.js", ".spec.ts")):
        return "tests"
    if ("docs/spec" in text or "rules.md" in text or "ui-contract" in text
            or "topology.json" in text):
        return "design"
    if ("release-note" in text or "runbook" in text or "readme" in text
            or "运行" in text):
        return "run_instructions"
    if ("/src/" in text or "/work/game/" in text
            or text.endswith((".js", ".mjs", ".ts", ".tsx", ".py", ".html",
                              ".css", ".vue", ".go", ".rs"))):
        return "source"
    if process or "/.anvil/" in text or "evidence" in text or "/work/s" in text:
        return "evidence"
    return "other"


def _invalidate_evidence_for_task(
    conn: sqlite3.Connection, tid: str, *,
    workflow_id: str | None = None, commit: bool,
) -> int:
    """A deliverable change invalidates earlier Acceptance Evidence/releases."""
    from . import evidence_release
    return evidence_release.invalidate_for_deliverable_change(
        conn, task_id=tid, workflow_id=workflow_id, commit=commit)


def materialize_declared(conn: sqlite3.Connection, tid: str, step: dict, *,
                         created_by: str | None = None,
                         workflow_id: str | None = None,
                         run_id: str | None = None,
                         contract_states: dict[str, dict] | None = None
                         ) -> list[dict]:
    """Persist the same content snapshots used for Candidate derivation.

    The caller owns the transaction. Keep historical versions, but never
    duplicate a replay of the current submission. Declarations supply display
    metadata even when the same path is also required by the contract.
    """
    step_id = str(step.get("step_id") or "")
    declarations = normalize_declarations(step.get("deliverables"))
    states = dict(contract_states or {})
    declared_refs = {decl["ref"] for decl in declarations}
    for ref, state in states.items():
        if state["exists"] and ref not in declared_refs:
            declarations.append({
                "ref": ref, "kind": state["kind"],
                "category": _category_for_ref(ref, kind=state["kind"]),
            })
    if not declarations:
        return []
    wid = _workflow_for_task(conn, tid, workflow_id or step.get("workflow_id"))
    run_id = run_id or step.get("run_id")
    coords = _slice_coordinates(conn, wid, step_id, run_id)
    if run_id and coords["run_id"] != run_id:
        raise ValueError("deliverable Run no longer owns this Slice")
    # Resolve every source before writing, even when the caller catches a
    # conflict and continues its transaction. Reuse the supplied snapshots.
    for decl in declarations:
        ref = decl["ref"]
        if ref not in states:
            states[ref] = resolve_contract_deliverable(
                conn, tid, ref, run_id=run_id)
    created: list[dict] = []
    for decl in declarations:
        ref = decl["ref"]
        state = states[ref]
        kind = decl.get("kind") or (
            state["kind"] if state["exists"] else "artifact")
        previous = conn.execute(
            "SELECT digest, run_id FROM task_deliverables WHERE task_id=? "
            "AND workflow_id IS ? AND step_id=? AND kind=? AND ref=? "
            "AND finding_id IS NULL ORDER BY rowid DESC LIMIT 1",
            (tid, wid, step_id, kind, ref)).fetchone()
        if (previous is not None and previous["digest"] == state["digest"]
                and previous["run_id"] == coords["run_id"]):
            continue
        did = f"dlv_{uuid.uuid4().hex[:16]}"
        now = now_iso()
        conn.execute(
            "INSERT INTO task_deliverables "
            "(id, task_id, step_id, workflow_id, slice_id, cycle_id, loop_item_id, "
            " run_id, kind, title, description, ref, digest, deliverable_category, "
            " finding_id, created_by, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (did, tid, step_id, coords["workflow_id"], coords["slice_id"],
             coords["cycle_id"], coords["loop_item_id"], coords["run_id"], kind,
             str(decl.get("title") or ref), str(decl.get("description") or ""),
             ref, state["digest"], _check_category(decl.get("category")),
             None, created_by, now, now))
        created.append({"id": did, "ref": ref})
    if created:
        _invalidate_evidence_for_task(conn, tid, commit=False)
    return created


def declarations_for_workflow(conn: sqlite3.Connection,
                              workflow_id: str) -> list[dict]:
    """Canonical declarations for one execution, each annotated with its step."""
    from . import canonical_steps

    out: list[dict] = []
    for row in canonical_steps.load_step_rows(conn, workflow_id):
        for decl in normalize_declarations(
                jloads(row.get("deliverables_json") or "[]", [])):
            out.append({"step_id": str(row.get("step_id") or ""), **decl})
    return out


def completeness(conn: sqlite3.Connection, tid: str, *,
                 workflow_id: str | None = None) -> dict:
    """Coverage/staleness report for one execution (default: the latest)."""
    wid = _workflow_for_task(conn, tid, workflow_id)
    required: set[str] = set()
    declared = declarations_for_workflow(conn, wid) if wid else []
    for decl in declared:
        if decl.get("required", True):
            required.add(str(decl["category"]))
    if not required:
        required = _infer_required_categories(conn, tid)

    covered: dict[str, list[str]] = {category: [] for category in required}
    stale: list[dict] = []
    for item in collect_merged(conn, tid, workflow_id=wid):
        if item.get("finding_id"):
            continue
        category = (item.get("deliverable_category")
                    or _category_for_ref(item["ref"], kind=item["kind"],
                                         process=item.get("category") == "process"))
        if category not in required:
            continue
        is_stale, reason = item_stale(conn, tid, item)
        if is_stale:
            stale.append({"ref": item["ref"], "reason": reason})
            continue
        covered[category].append(item["ref"])
    missing = [category for category in DELIVERABLE_CATEGORIES
               if category in required and not covered.get(category)]
    return {
        "task_id": tid,
        "workflow_id": wid,
        "required": [c for c in DELIVERABLE_CATEGORIES if c in required],
        "covered": {c: sorted(set(covered.get(c, []))) for c in required},
        "missing": missing,
        "stale": stale,
        "declared": declared,
        "complete": not missing and not stale,
    }


# Inputs/evidence that must never turn into "required product deliverables".
_NON_PRODUCT_SEGMENTS = (
    ".anvil", "input", "inputs", "target", "targets", "repo", "repos",
    "vendor", "node_modules", "base-game", "base-tests", "red-baseline",
    "s4-", "s5-", "verify", "evidence", "fixtures", "tests", "docs",
)


def _product_output_dirs(root: Path) -> list[Path]:
    """Candidate product-output roots (never input/evidence/test dirs)."""
    candidates: list[Path] = []
    for child in (root / "src", root / "app", root / "work"):
        if child.is_dir():
            candidates.append(child)
    products: list[Path] = []
    for candidate in candidates:
        for path in candidate.iterdir():
            if not path.is_dir():
                continue
            rel = path.relative_to(root).as_posix().lower()
            if any(segment in rel for segment in _NON_PRODUCT_SEGMENTS):
                continue
            if (path / "src").is_dir() or (path / "package.json").is_file() \
                    or (path / "pyproject.toml").is_file() \
                    or (path / "index.html").is_file():
                products.append(path)
    return products


def _infer_required_categories(conn: sqlite3.Connection, tid: str) -> set[str]:
    """Fallback contract for legacy software workflows.

    Deliberately conservative: only tasks that own a product-output root get
    required source/design/tests/run-instruction categories. Assessment/audit
    tasks (target repos, PoC scripts, evidence dirs) infer nothing, so the
    gate does not demand "source" for someone else's code or for test scripts.
    """
    try:
        root = task_workspace.path_for(tid)
    except (ValueError, OSError):
        return set()
    if not root.exists():
        return set()
    products = _product_output_dirs(root)
    if not products:
        return set()
    found: set[str] = {"source"}
    if (root / "docs" / "spec").is_dir():
        found.add("design")
    if (root / "work" / "tests").is_dir() or (root / "tests").is_dir():
        found.add("tests")
    docs = root / "docs"
    if docs.is_dir() and any(
            "release" in p.name.lower() or "readme" in p.name.lower()
            for p in docs.rglob("*.md")):
        found.add("run_instructions")
    return found


def item_stale(conn: sqlite3.Connection, tid: str,
               item: dict) -> tuple[bool, str | None]:
    """Require local refs to exist, comparing contents only for snapshots."""
    expected = item.get("digest")
    if not expected and item.get("kind") not in ("file", "artifact"):
        return False, None
    path = _resolve_ref_path(conn, tid, item["ref"])
    if path is None:
        return True, "missing"
    if not expected:
        return (False, None) if path.exists() else (True, "missing")
    current = _snapshot_digest(path)
    if current is None:
        return True, "unreadable"
    if str(current) != str(expected):
        return True, "changed"
    return False, None


def deliverable_blockers(conn: sqlite3.Connection, tid: str, *,
                         workflow_id: str | None = None) -> list[DeliverableBlocker]:
    """Structured blockers for the scoped execution's required deliverables."""
    report = completeness(conn, tid, workflow_id=workflow_id)
    blockers: list[DeliverableBlocker] = []
    if report["missing"]:
        blockers.append(DeliverableBlocker(
            code="deliverables_missing",
            message="deliverables_missing: " + ", ".join(report["missing"]),
            evidence={"workflow_id": report["workflow_id"],
                      "missing": list(report["missing"])}))
    if report["stale"]:
        refs = [entry["ref"] for entry in report["stale"][:5]]
        blockers.append(DeliverableBlocker(
            code="deliverables_stale",
            message="deliverables_stale: " + ", ".join(refs),
            evidence={"workflow_id": report["workflow_id"], "stale": refs}))
    return blockers


def create_explicit(conn: sqlite3.Connection, tid: str, *, kind: str, title: str,
                    description: str = "", ref: str, step_id: str | None = None,
                    finding_id: str | None = None,
                    created_by: str | None = None,
                    deliverable_category: str | None = None,
                    digest: str | None = None) -> dict:
    kind = _check_explicit_kind(kind)
    ref = _check_ref(kind, ref)
    category = _check_category(deliverable_category)
    if digest is None and kind != "url":
        path = _resolve_ref_path(conn, tid, ref)
        digest = _snapshot_digest(path) if path is not None else None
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
        " run_id, kind, title, description, ref, digest, deliverable_category, "
        " finding_id, created_by, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (did, tid, step_id, coords["workflow_id"], coords["slice_id"],
         coords["cycle_id"], coords["loop_item_id"], coords["run_id"],
         kind, title, description, ref, digest, category, checked_finding,
         created_by, now, now))
    _invalidate_evidence_for_task(conn, tid, commit=False)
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
    category = (fields.get("deliverable_category")
                if fields.get("deliverable_category") is not None
                else current.get("deliverable_category"))
    category = _check_category(category)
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
        "deliverable_category=?, step_id=?, workflow_id=?, slice_id=?, "
        "cycle_id=?, loop_item_id=?, run_id=?, finding_id=?, updated_at=? "
        "WHERE task_id=? AND id=?",
        (kind, title, description, ref, category, step_id, coords["workflow_id"],
         coords["slice_id"], coords["cycle_id"], coords["loop_item_id"],
         coords["run_id"], finding_id, now_iso(), tid, did))
    _invalidate_evidence_for_task(conn, tid, commit=False)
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
    _invalidate_evidence_for_task(conn, tid, commit=False)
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


def resolve_directory(conn: sqlite3.Connection, tid: str,
                      deliverable_id: str) -> Path:
    """Resolve an artifact deliverable that points at a directory."""
    item = next((i for i in collect_merged(conn, tid)
                 if i["id"] == deliverable_id), None)
    if item is None:
        raise LookupError("deliverable not found")
    if item["kind"] != "artifact":
        raise LookupError("deliverable is not an artifact")
    path = _resolve_ref_path(conn, tid, item["ref"])
    if path is None:
        raise FileNotFoundError(item["ref"])
    if not path.is_dir():
        raise DeliverablePathError("artifact is not a directory")
    return path


def list_entries(conn: sqlite3.Connection, tid: str, deliverable_id: str,
                 *, limit: int = 500) -> dict:
    """Read-only directory index for an artifact deliverable."""
    root = resolve_directory(conn, tid, deliverable_id)
    entries: list[dict] = []
    total = 0
    total_bytes = 0
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        total += 1
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        total_bytes += size
        if len(entries) < max(1, limit):
            entries.append({
                "path": path.relative_to(root).as_posix(),
                "size": size,
            })
    return {
        "task_id": tid,
        "deliverable_id": deliverable_id,
        "root": str(root),
        "count": total,
        "total_bytes": total_bytes,
        "truncated": total > len(entries),
        "entries": entries,
    }


def archive_directory(conn: sqlite3.Connection, tid: str,
                      deliverable_id: str) -> tuple[Path, str]:
    """Build a temporary zip of an artifact directory; caller deletes it."""
    import tempfile
    import zipfile

    root = resolve_directory(conn, tid, deliverable_id)
    handle = tempfile.NamedTemporaryFile(
        prefix="anvil-deliverable-", suffix=".zip", delete=False)
    handle.close()
    target = Path(handle.name)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.is_symlink():
                continue
            try:
                resolved = path.resolve()
                resolved.relative_to(root.resolve())
            except (OSError, ValueError):
                continue
            archive.write(resolved, resolved.relative_to(root).as_posix())
    return target, f"{root.name}.zip"


# ---- #503: evidence-contract deliverables ---------------------------------


def resolve_contract_deliverable(conn: sqlite3.Connection, tid: str,
                                 ref: str, *, run_id: str | None = None) -> dict:
    """Resolve a contract-declared deliverable to a real path + fingerprint.

    Returns ``{ref, exists, kind, digest, path}``; never raises for a missing
    path (callers turn it into an actionable contract error). Relative refs
    must identify a single source across the task and its run worktree.
    """
    text = str(ref or "").strip()
    path = (_resolve_ref_path(
        conn, tid, text, roots=_contract_roots(conn, tid)) if text else None)
    raw = Path(text)
    if text and run_id and not raw.is_absolute() and ".." not in raw.parts:
        try:
            row = conn.execute(
                "SELECT worktree_path FROM runs WHERE id=? AND task_id=?",
                (str(run_id), tid)).fetchone()
        except sqlite3.OperationalError:
            row = None
        if row is not None and row["worktree_path"]:
            run_path = _resolve_ref_path(
                conn, tid, text, roots=[Path(row["worktree_path"])])
            if run_path is not None and run_path != path and run_path.exists():
                if path is not None and path.exists():
                    raise ConflictError(
                        f"deliverable_source_ambiguous: {text} 在任务工作区与运行目录"
                        "各有一份，无法确定要验收的文件。请保留两份原件并核实来源。")
                path = run_path
    if path is None or not path.exists():
        return {"ref": text, "exists": False, "kind": "file",
                "digest": None, "path": str(path) if path else None}
    kind = "file" if path.is_file() else "artifact"
    digest = _snapshot_digest(path)
    return {"ref": text, "exists": bool(digest), "kind": kind,
            "digest": digest, "path": str(path)}


def materialize_contract_deliverables(conn: sqlite3.Connection, tid: str,
                                      step_id: str, refs,
                                      *, created_by: str | None = None,
                                      run_id: str | None = None,
                                      workflow_id: str | None = None
                                      ) -> list[dict]:
    """Compatibility entry for callers supplying contract references only."""
    states = {
        ref: resolve_contract_deliverable(conn, tid, ref, run_id=run_id)
        for ref in dict.fromkeys(str(r).strip() for r in refs or [])
    }
    return materialize_declared(
        conn, tid, {"step_id": step_id}, created_by=created_by,
        workflow_id=workflow_id, run_id=run_id, contract_states=states)
