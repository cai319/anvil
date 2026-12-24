"""Role space versions: evolution snapshots, compressed CAS, manifest integrity.

v1.50 P0 implementation. Files are the source of truth for role space; the CAS
stores compressed content-addressed blobs, and each version has a manifest with
per-file hashes. The DB row only indexes the manifest (no content mirror).
"""
from __future__ import annotations

import hashlib
import json
import logging
import shutil
import sqlite3
import zlib
from pathlib import Path
from typing import Iterable

from .. import config, diagnostics, lesson_identity, run_status
from ..util import (jdumps, jloads, now_iso, now_utc, parse_utc,
                    safe_component)
from .execution_snapshot import (
    ExecutionSnapshotRef,
    InvalidSnapshotRef,
    SNAPSHOT_PINNED,
    SNAPSHOT_UNAVAILABLE,
    SNAPSHOT_UNPINNED,
)

logger = logging.getLogger("anvil.services.role_space")

CAS_VERSION = "v1"
CAS_DIRNAME = ".anvil/space-cas"
VERSIONS_DIRNAME = ".anvil/space-versions"
MANIFEST_NAME = "manifest.json"
MANIFEST_HASH_NAME = "manifest.sha256"

# ``kind`` of an immutable published snapshot. Drafts/config revisions stay
# ``kind=config``; only an explicit publish writes this kind and moves the
# CAS-protected pointer.
PUBLISHED_KIND = "published"

# Snapshot attribution states live in ``execution_snapshot`` and are re-exported
# here so existing ``role_space.SNAPSHOT_*`` importers keep working.

# Distinguishes "caller omitted the expected pointer" (read it at entry) from
# "caller expects the pointer to be empty" (first publish).
_UNSET = object()


class PublishConflict(Exception):
    """A concurrent/stale publish lost the pointer compare-and-swap."""


class SnapshotUnavailable(Exception):
    """A run's pinned published snapshot is missing, unreadable, or drifted.

    Execution must fail closed on this; there is no fallback to live role files.
    """


# Per-run materialized snapshots live under the role's hidden ``.anvil`` tree so
# the same role-home sandbox allowances still cover them, and they never appear
# in a manifest (versioned paths are enumerated explicitly).
RUN_HOMES_DIRNAME = ".anvil/run-homes"
# Completion marker inside each materialized run home (#445).  Records the
# exact role snapshot version + manifest digest the home was built from so
# reuse can verify identity without re-copying; it is written last (atomically)
# after every snapshot file is in place.
RUN_HOME_MARKER_NAME = ".anvil-run-home.json"

# 版本化面：只含 Strategy + Experience；不含 logs/scratch/任务快照/MEMORY.md。
DEFAULT_VERSIONED_PATHS = (
    "instruction.md",
    "PRINCIPLES.md",
)
DEFAULT_VERSIONED_DIRS = (
    "playbooks",
    "notes/playbooks",
    "notes/memory/cards",
    "notes/knowledge",
)


def _canonical(obj: object) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_text(text: str) -> str:
    return _sha256_bytes(text.encode("utf-8"))


def role_home(slug: str) -> Path:
    return config.AGENTS_DIR / slug


def cas_dir(slug: str) -> Path:
    return role_home(slug) / CAS_DIRNAME / CAS_VERSION


def versions_dir(slug: str) -> Path:
    return role_home(slug) / VERSIONS_DIRNAME


def version_dir(slug: str, version: int) -> Path:
    return versions_dir(slug) / f"v{int(version)}"


def _role_row(conn: sqlite3.Connection, slug: str):
    return conn.execute(
        "SELECT slug, display_name, definition_json FROM roles WHERE slug=?",
        (slug,)).fetchone()


def _charter_block(instruction: str) -> str:
    begin = "<!-- ANVIL:CHARTER:BEGIN -->"
    end = "<!-- ANVIL:CHARTER:END -->"
    if begin in instruction and end in instruction:
        return instruction.split(begin, 1)[1].split(end, 1)[0].strip()
    # 未标记时整份 instruction 视为 Charter（RSI 不得编辑）。
    return instruction.strip()


def charter_digest(conn: sqlite3.Connection, slug: str,
                   definition: dict | None = None,
                   instruction: str | None = None) -> str:
    """Charter 摘要：definition 规范化 + instruction 的 Charter 段。"""
    row = _role_row(conn, slug)
    if row is None:
        raise ValueError(f"role not found: {slug}")
    definition = definition if definition is not None else jloads(row["definition_json"], {})
    if instruction is None:
        path = role_home(slug) / "instruction.md"
        try:
            instruction = path.read_text(encoding="utf-8")
        except OSError:
            instruction = ""
    tools_row = conn.execute(
        "SELECT preset, max_tool_tokens, allowlist_json, skills_json, mcp_json "
        "FROM role_tools WHERE role_slug=?", (slug,)).fetchone()
    tools = dict(tools_row) if tools_row is not None else {}
    payload = _canonical({"definition": definition, "tools": tools}) + \
        "\n" + _charter_block(instruction)
    return "sha256:" + _sha256_text(payload)


def _iter_versioned_files(slug: str) -> Iterable[str]:
    home = role_home(slug)
    for rel in DEFAULT_VERSIONED_PATHS:
        if (home / rel).is_file():
            yield rel
    for dirname in DEFAULT_VERSIONED_DIRS:
        root = home / dirname
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if path.is_file():
                yield str(path.relative_to(home)).replace("\\", "/")


def _task_path_segments(conn: sqlite3.Connection) -> set[str]:
    """Known task directory segments (raw id + sanitized path segment)."""
    try:
        rows = conn.execute("SELECT id FROM tasks").fetchall()
    except sqlite3.Error:
        return set()
    out: set[str] = set()
    for row in rows:
        tid = str(row["id"] or "")
        if not tid:
            continue
        out.add(tid)
        out.add(safe_component(tid, fallback="task", max_len=64))
    return out


def _note_meta(conn: sqlite3.Connection, slug: str, rel: str):
    row = conn.execute(
        "SELECT scope, kind, status, origin, last_modified_by FROM notes "
        "WHERE role_slug=? AND path=?", (slug, rel)).fetchone()
    if row is None and str(rel).startswith("notes/"):
        row = conn.execute(
            "SELECT scope, kind, status, origin, last_modified_by FROM notes "
            "WHERE role_slug=? AND path=?",
            (slug, str(rel)[len("notes/"):])).fetchone()
    return row


def _is_role_content_file(conn: sqlite3.Connection, slug: str, rel: str,
                          task_segments: set[str]) -> bool:
    """Whether a versioned role-home file belongs in a Role snapshot.

    Strategy files always belong. For Experience files the DB note scope is
    authoritative: task-scoped notes and task snapshots (which the runtime
    writes under ``notes/knowledge/<task>/`` in the same Role home) are task
    context, not Role content. Files without an index row (legacy/direct role
    files) are kept unless they sit in a known task directory.
    """
    rel = str(rel or "").replace("\\", "/")
    if not (rel.startswith("notes/memory/cards/")
            or rel.startswith("notes/knowledge/")):
        return True
    row = _note_meta(conn, slug, rel)
    if row is not None:
        if str(row["scope"] or "") != "role":
            return False
        if str(row["kind"] or "") == "task_snapshot":
            return False
        return True
    if rel.startswith("notes/knowledge/"):
        rest = rel[len("notes/knowledge/"):]
        parts = rest.split("/")
        if len(parts) >= 2 and parts[0] in task_segments:
            return False
    return True


def _read_relative(home: Path, rel: str) -> bytes | None:
    target = (home / rel).resolve()
    try:
        target.relative_to(home.resolve())
    except ValueError:
        raise ValueError(f"path escapes role home: {rel}")
    if not target.is_file():
        return None
    return target.read_bytes()


def _compress(data: bytes) -> tuple[bytes, str, int]:
    packed = zlib.compress(data, 6)
    if len(packed) < int(len(data) * 0.9):
        return packed, "zlib", len(packed)
    return data, "raw", len(data)


def _write_blob(cas: Path, data: bytes) -> dict:
    stored, encoding, compressed_size = _compress(data)
    stored_sha = _sha256_bytes(stored)
    cas.mkdir(parents=True, exist_ok=True)
    path = cas / f"{stored_sha}.z"
    if not path.exists():
        path.write_bytes(stored)
    return {
        "sha256": _sha256_bytes(data),
        "size": len(data),
        "stored_sha256": stored_sha,
        "encoding": encoding,
        "compressed_size": compressed_size,
    }


def _read_blob(cas: Path, item: dict) -> bytes:
    path = cas / f"{item['stored_sha256']}.z"
    stored = path.read_bytes()
    if _sha256_bytes(stored) != item["stored_sha256"]:
        raise ValueError(f"blob hash mismatch: {path.name}")
    encoding = item.get("encoding") or "raw"
    if encoding == "zlib":
        try:
            data = zlib.decompress(stored)
        except zlib.error as exc:
            raise ValueError(f"blob decompress failed: {path.name}") from exc
    elif encoding == "raw":
        data = stored
    else:
        raise ValueError(f"unknown blob encoding: {encoding}")
    if _sha256_bytes(data) != item["sha256"]:
        raise ValueError(f"content hash mismatch: {path.name}")
    return data


def _content_hash(files: list[dict], cards: list[dict], charter: str,
                  retrieval_digest: str | None = None) -> str:
    payload = {
        "files": sorted((f["path"], f["sha256"]) for f in files),
        "cards": sorted((c["id"], c["sha256"]) for c in cards),
        "charter_digest": charter,
    }
    # #345: the retrieval index is part of the publish content identity, so a
    # knowledge change that leaves Role files untouched still yields a new
    # snapshot instead of deduplicating to the old one.
    if retrieval_digest is not None:
        payload["retrieval_digest"] = retrieval_digest
    return "sha256:" + _sha256_text(_canonical(payload))


def _manifest_hash(manifest: dict) -> str:
    body = {k: v for k, v in manifest.items() if k != "manifest_hash"}
    return "sha256:" + _sha256_text(_canonical(body))


# ---- #345 retrieval index --------------------------------------------------

#: Sources recorded in the snapshot retrieval index. Task-, channel- and
#: repo-scoped knowledge is task context, not Role content, and is not indexed.
KNOWLEDGE_SOURCE_NOTE = "note"
KNOWLEDGE_SOURCE_LESSON = "lesson"
KNOWLEDGE_SOURCES = (KNOWLEDGE_SOURCE_NOTE, KNOWLEDGE_SOURCE_LESSON)


def note_content_digest(content_hash: str | None, content: str | None) -> str:
    """Canonical note identity: the stored hash, or sha256(content) if absent."""
    stored = str(content_hash or "").strip()
    return stored or _sha256_text(str(content or ""))


def lesson_content_digest(fingerprint_value: str | None, content: str | None,
                         fields: dict | None) -> str:
    """Canonical lesson identity: stored fingerprint, else the canonical hash."""
    stored = str(fingerprint_value or "").strip()
    return stored or lesson_identity.fingerprint(content, fields)


def _retrieval_config() -> dict:
    """Retrieval configuration actually used when a pinned run reads knowledge."""
    return {
        "notes_scope": "role",
        "notes_kinds": "all",
        "lessons_status": "approved",
        "lessons_lifecycle": "active",
        "lesson_mode": str(config.LESSON_RETRIEVAL_MODE),
        "lesson_min_score": float(config.LESSON_RETRIEVAL_MIN_SCORE),
        "lesson_limit": int(config.LESSON_RETRIEVAL_LIMIT),
        "lesson_budget_chars": int(config.LESSON_RETRIEVAL_BUDGET_CHARS),
        "knowledge_min_score": float(config.KNOWLEDGE_MIN_SCORE),
        "max_rows": int(config.ROLE_SNAPSHOT_KNOWLEDGE_MAX_ROWS),
    }


def _role_workspace_repos(conn: sqlite3.Connection, slug: str) -> set[str]:
    """Repositories this Role is scoped to (``definition.workspace.repos``).

    Shared lessons belonging to an unrelated repository are not Role content:
    indexing them would copy irrelevant experience into every snapshot and
    make any lesson edit churn every Role's snapshot.
    """
    row = conn.execute(
        "SELECT definition_json FROM roles WHERE slug=?", (slug,)).fetchone()
    if row is None:
        return set()
    definition = jloads(row["definition_json"], {})
    workspace = definition.get("workspace") if isinstance(definition, dict) else {}
    raw = workspace.get("repos") if isinstance(workspace, dict) else []
    out: set[str] = set()
    for item in raw or []:
        if isinstance(item, str):
            name = item.strip()
        elif isinstance(item, dict):
            name = str(item.get("name") or item.get("repo")
                       or item.get("slug") or "").strip()
        else:
            name = ""
        if name:
            out.add(name)
            out.add(name.lower())
    return out


def _lesson_in_role_scope(row, slug: str, role_repos: set[str]) -> bool:
    repo = str(row["repo"] or "shared").strip()
    if repo.lower() == "shared":
        return True
    if repo in role_repos or repo.lower() in role_repos:
        return True
    return str(row["source_role"] or "").strip() == slug


def _collect_retrieval_rows(
        conn: sqlite3.Connection, slug: str) -> tuple[list[tuple], bool]:
    """Collect ``(source, card_id, content_hash)`` and whether it was truncated.

    Role content is the Role's active, role-scoped notes plus the approved +
    active shared lessons in the Role's repo scope (``shared``, its
    ``workspace.repos`` and lessons authored by it). Task-scoped notes and
    unrelated repo lessons stay live task context and are not copied into the
    snapshot index. Rows are sorted deterministically before the size cap.
    """
    rows: list[tuple] = []
    for row in conn.execute(
            "SELECT id, content_hash, content FROM notes "
            "WHERE role_slug=? AND status='active' AND scope='role' "
            "ORDER BY id", (slug,)).fetchall():
        rows.append((KNOWLEDGE_SOURCE_NOTE, str(row["id"]),
                     note_content_digest(row["content_hash"], row["content"])))
    role_repos = _role_workspace_repos(conn, slug)
    for row in conn.execute(
            "SELECT id, fingerprint, content, fields_json, repo, source_role "
            "FROM lessons WHERE status='approved' AND lifecycle='active' "
            "ORDER BY id").fetchall():
        if not _lesson_in_role_scope(row, slug, role_repos):
            continue
        rows.append((KNOWLEDGE_SOURCE_LESSON, str(row["id"]),
                     lesson_content_digest(
                         row["fingerprint"], row["content"],
                         jloads(row["fields_json"], {}))))
    rows.sort(key=lambda item: (item[0], item[1]))
    cap = max(0, int(config.ROLE_SNAPSHOT_KNOWLEDGE_MAX_ROWS))
    truncated = len(rows) > cap
    return (rows[:cap] if truncated else rows), truncated


def _retrieval_index_digest(rows: Iterable[tuple],
                            retrieval_config: dict) -> str:
    """Digest over the recorded retrieval config plus the sorted index rows.

    Verification re-hashes the *recorded* config, not the process's current
    config, so a later configuration change does not invalidate old snapshots.
    """
    ordered = sorted(rows, key=lambda item: (item[0], item[1]))
    return "sha256:" + _sha256_text(_canonical({
        "config": retrieval_config,
        "rows": [[source, card_id, content_hash]
                 for source, card_id, content_hash in ordered],
    }))


def _retrieval_block(rows: list[tuple], *, truncated: bool) -> dict:
    """Manifest ``retrieval`` block: config, counts and the index digest."""
    counts = {"notes": 0, "lessons": 0}
    for source, _card_id, _hash in rows:
        if source == KNOWLEDGE_SOURCE_NOTE:
            counts["notes"] += 1
        elif source == KNOWLEDGE_SOURCE_LESSON:
            counts["lessons"] += 1
    retrieval_config = _retrieval_config()
    return {
        "schema_version": 1,
        "index_digest": _retrieval_index_digest(rows, retrieval_config),
        "counts": {**counts, "total": len(rows), "truncated": bool(truncated)},
        "config": retrieval_config,
    }


def _write_snapshot_knowledge(conn: sqlite3.Connection, slug: str,
                              version: int, rows: list[tuple]) -> None:
    conn.execute(
        "DELETE FROM role_snapshot_knowledge WHERE role_slug=? AND "
        "snapshot_version=?", (slug, int(version)))
    if rows:
        conn.executemany(
            "INSERT INTO role_snapshot_knowledge "
            "(role_slug, snapshot_version, source, card_id, content_hash) "
            "VALUES (?,?,?,?,?)",
            [(slug, int(version), source, card_id, content_hash)
             for source, card_id, content_hash in rows])


def pinned_knowledge_index(
        conn: sqlite3.Connection, run_id: str | None, *,
        expected_role: str | None = None) -> dict[str, dict[str, str]] | None:
    """The knowledge index a run's pinned snapshot authorizes, or ``None``.

    ``None`` means the run is not pinned (legacy/unpinned) and retrieval keeps
    live behavior. For a pinned run the result is ``{source: {card_id: hash}}``;
    membership plus a matching current hash is the only way a Role/shared card
    may enter that run's prompt. A legacy pinned snapshot with no index rows
    yields empty mappings, so retrieval fails closed to no Role/shared
    knowledge rather than reading live drift.
    """
    if not run_id:
        return None
    row = conn.execute(
        "SELECT role_slug, role_snapshot_version, role_snapshot_status "
        "FROM runs WHERE id=?", (str(run_id),)).fetchone()
    if row is None:
        return None
    if str(row["role_snapshot_status"] or "") != SNAPSHOT_PINNED:
        return None
    version = row["role_snapshot_version"]
    if version is None:
        return None
    if expected_role is not None and str(row["role_slug"]) != str(expected_role):
        # Asking for another Role's cards under this run cannot be authorized.
        return {source: {} for source in KNOWLEDGE_SOURCES}
    index: dict[str, dict[str, str]] = {source: {} for source in KNOWLEDGE_SOURCES}
    for entry in conn.execute(
            "SELECT source, card_id, content_hash FROM role_snapshot_knowledge "
            "WHERE role_slug=? AND snapshot_version=?",
            (str(row["role_slug"]), int(version))).fetchall():
        source = str(entry["source"])
        index.setdefault(source, {})[str(entry["card_id"])] = str(
            entry["content_hash"])
    return index


def pinned_card_allowed(index: dict[str, dict[str, str]] | None, source: str,
                        card_id: str | None, current_hash: str | None) -> bool:
    """Whether a card is present in the snapshot index with a matching hash."""
    if index is None:
        return True  # not pinned: legacy live behavior
    expected = index.get(source, {}).get(str(card_id or ""))
    return bool(expected) and bool(current_hash) and expected == current_hash


def _row_dict(row) -> dict:
    d = dict(row)
    d["definition"] = jloads(d.pop("definition_json", None), {})
    return d


def snapshot(conn: sqlite3.Connection, slug: str, *, kind: str,
             source: str, status: str = "archived",
             files: list[str] | None = None,
             note: str | None = None,
             parent_version: int | None = None,
             charter_definition: dict | None = None,
             charter: str | None = None,
             eval_run_id: str | None = None,
             file_overrides: dict[str, bytes] | None = None,
             force: bool = False, commit: bool = True) -> dict:
    """Create an immutable role-space snapshot and its manifest/CAS blobs.

    Returns the version row plus `created` and `manifest_hash`. A no-op content
    hash returns the latest matching version with `created=False`.
    ``commit=False`` stages every DB write in the caller's transaction so a
    larger operation (for example RSI promotion) can commit exactly once; the
    manifest/CAS files are written regardless and are idempotent by content.
    """
    if kind not in ("evolution", "config", PUBLISHED_KIND):
        raise ValueError(f"invalid kind: {kind}")
    row = _role_row(conn, slug)
    if row is None:
        raise ValueError(f"role not found: {slug}")
    definition = charter_definition if charter_definition is not None else jloads(
        row["definition_json"], {})
    home = role_home(slug)
    raw_rels = (list(files) if files is not None
                else sorted(set(_iter_versioned_files(slug))))
    task_segments = _task_path_segments(conn)
    # Snapshot content is role-scoped Strategy + Experience only. Task-scoped
    # notes/snapshots written into the role home are excluded so task activity
    # neither leaks into role snapshots nor churns them.
    rels = [rel for rel in raw_rels
            if _is_role_content_file(conn, slug, rel, task_segments)]
    # Explicit paths are still constrained to the role home.
    file_items: list[dict] = []
    card_items: list[dict] = []
    cas = cas_dir(slug)
    for rel in rels:
        data = (file_overrides or {}).get(rel)
        if data is None:
            data = _read_relative(home, rel)
        if data is None:
            continue
        blob = _write_blob(cas, data)
        item = {
            "path": rel,
            **blob,
            "mode": "100644",
            "origin": "experience" if rel.startswith("notes/") else "strategy",
        }
        file_items.append(item)
        if rel.startswith("notes/memory/cards/") or rel.startswith("notes/knowledge/"):
            card_items.append({
                "id": rel,
                "path": rel,
                "sha256": blob["sha256"],
                "origin": item["origin"],
            })
    charter = charter or charter_digest(
        conn, slug, definition=definition,
        instruction=(home / "instruction.md").read_text(encoding="utf-8")
        if (home / "instruction.md").is_file() else "")
    # #345: a published snapshot is the execution fact for retrieval knowledge
    # too. Draft/config revisions do not carry a retrieval index.
    retrieval = None
    retrieval_rows: list[tuple] = []
    if kind == PUBLISHED_KIND:
        retrieval_rows, retrieval_truncated = _collect_retrieval_rows(conn, slug)
        retrieval = _retrieval_block(
            retrieval_rows, truncated=retrieval_truncated)
    content = _content_hash(
        file_items, card_items, charter,
        retrieval_digest=(retrieval["index_digest"]
                          if retrieval is not None else None))

    existing = None if force else conn.execute(
        "SELECT * FROM role_versions WHERE slug=? AND kind=? AND content_hash=? "
        "AND status != 'deleted' ORDER BY version DESC LIMIT 1",
        (slug, kind, content)).fetchone()
    if existing is not None:
        if retrieval is not None:
            # The identity matched, so the rows are identical; rewriting keeps
            # a dedupe hit from reviving a snapshot whose index rows were lost.
            _write_snapshot_knowledge(
                conn, slug, int(existing["version"]), retrieval_rows)
            if commit:
                conn.commit()
        d = _row_dict(existing)
        d["created"] = False
        d["manifest_hash"] = d.get("space_manifest_hash")
        return d

    row_max = conn.execute(
        "SELECT COALESCE(MAX(version),0) AS v FROM role_versions WHERE slug=?",
        (slug,)).fetchone()
    version = int(row_max["v"]) + 1
    created_at = now_iso()
    if kind == "evolution" and status == "active":
        conn.execute(
            "UPDATE role_versions SET status='archived' "
            "WHERE slug=? AND kind='evolution' AND status='active'", (slug,))
    manifest = {
        "schema_version": 1,
        "role": slug,
        "version": version,
        "kind": kind,
        "source": source,
        "status": status,
        "parent_version": parent_version,
        "created_at": created_at,
        "charter_digest": charter,
        "content_hash": content,
        "files": file_items,
        "knowledge_cards": card_items,
    }
    if retrieval is not None:
        manifest["retrieval"] = retrieval
    manifest["manifest_hash"] = _manifest_hash(manifest)
    vdir = version_dir(slug, version)
    vdir.mkdir(parents=True, exist_ok=True)
    (vdir / MANIFEST_NAME).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8")
    (vdir / MANIFEST_HASH_NAME).write_text(
        manifest["manifest_hash"] + "\n", encoding="utf-8")
    manifest_path = str(vdir / MANIFEST_NAME)
    conn.execute(
        "INSERT INTO role_versions (slug, version, display_name, definition_json, "
        "source, created_at, kind, status, parent_version, space_manifest_path, "
        "space_manifest_hash, charter_digest, eval_run_id, note, content_hash, "
        "updated_at, coalesced_count, integrity_status) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (slug, version, row["display_name"], json.dumps(definition, ensure_ascii=False),
         source, created_at, kind, status, parent_version, manifest_path,
         manifest["manifest_hash"], charter, eval_run_id, note, content,
         created_at, 1, "unverified"))
    if retrieval is not None:
        # Same transaction as the version row and manifest: a published
        # snapshot never points at a missing retrieval index.
        _write_snapshot_knowledge(conn, slug, version, retrieval_rows)
    if commit:
        conn.commit()
    created = conn.execute(
        "SELECT * FROM role_versions WHERE slug=? AND version=?",
        (slug, version)).fetchone()
    d = _row_dict(created)
    d["created"] = True
    d["manifest_hash"] = manifest["manifest_hash"]
    return d


def snapshot_config(conn: sqlite3.Connection, slug: str, *,
                    source: str = "update", note: str | None = None) -> dict:
    """Manual config revision: hidden from the evolution view, never active."""
    return snapshot(conn, slug, kind="config", source=source,
                    status="archived", note=note)


def _publish_pointer(conn: sqlite3.Connection, slug: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM role_publish_pointers WHERE role_slug=?", (slug,)
    ).fetchone()
    return dict(row) if row is not None else None


def publish_pointer(conn: sqlite3.Connection, slug: str) -> dict | None:
    """Public read of a Role's CAS publish pointer (``None`` before first publish).

    Callers outside this module (for example the soak/rollback seam) must use
    this accessor rather than reaching into ``_publish_pointer``.
    """
    return _publish_pointer(conn, slug)


def delete_publish_pointer(conn: sqlite3.Connection, slug: str, *,
                           commit: bool = True) -> None:
    """Clear a Role's publish pointer before the Role row is deleted."""
    conn.execute("DELETE FROM role_publish_pointers WHERE role_slug=?", (slug,))
    if commit:
        conn.commit()


def _set_publish_pointer(conn: sqlite3.Connection, slug: str, *,
                         expected: int | None, version: int, digest: str,
                         actor: str, published_at: str,
                         rollback_version: int | None = None,
                         rollback_digest: str | None = None) -> bool:
    """Compare-and-swap the publish pointer. False means the expected value lost.

    ``rollback_version``/``rollback_digest`` bind the snapshot this publish
    replaced; an automatic rollback uses that target instead of re-inferring
    one later (#340).
    """
    if expected is None:
        try:
            conn.execute(
                "INSERT INTO role_publish_pointers "
                "(role_slug, version, manifest_digest, published_at, "
                "published_by, rollback_version, rollback_digest) "
                "VALUES (?,?,?,?,?,?,?)",
                (slug, int(version), digest, published_at, actor,
                 rollback_version, rollback_digest))
        except sqlite3.IntegrityError:
            conn.rollback()
            return False
        return True
    cur = conn.execute(
        "UPDATE role_publish_pointers SET version=?, manifest_digest=?, "
        "published_at=?, published_by=?, rollback_version=?, rollback_digest=? "
        "WHERE role_slug=? AND version=?",
        (int(version), digest, published_at, actor, rollback_version,
         rollback_digest, slug, int(expected)))
    if cur.rowcount == 1:
        return True
    conn.rollback()
    return False


def _capture_role_tools(conn: sqlite3.Connection, slug: str,
                        version: int, *, commit: bool = True) -> None:
    """Bind the live ``role_tools`` row to an immutable version as its config.

    A pinned run resolves its tools from ``role_versions.role_tools_json``, so a
    later live tools edit must not change what an already-published snapshot
    executes with.
    """
    tools_row = conn.execute(
        "SELECT * FROM role_tools WHERE role_slug=?", (slug,)).fetchone()
    if tools_row is None:
        return
    conn.execute(
        "UPDATE role_versions SET role_tools_json=? "
        "WHERE slug=? AND version=?",
        (jdumps(dict(tools_row)), slug, int(version)))
    if commit:
        conn.commit()


def publish(conn: sqlite3.Connection, slug: str, *, actor: str = "human",
            expected_version: int | None | object = _UNSET,
            note: str | None = None) -> dict:
    """Freeze the currently effective Role content and move the publish pointer.

    The immutable manifest is persisted and its digest verified before the
    pointer is CAS-switched, so a failed publish leaves the previous pointer
    usable and never exposes a half-reference. ``expected_version`` defaults to
    the pointer read at entry; pass it explicitly to reject a stale publish.

    This is the human/administrative freeze of existing content (#331), not a
    Strategy-candidate apply. The ``role_rsi_strategy_publishing`` gate (#333)
    lives on the candidate/direct-Strategy-write entries; gating this entry
    would block the migration baseline and the draft-vs-publish workflow.
    """
    row = _role_row(conn, slug)
    if row is None:
        raise ValueError(f"role not found: {slug}")
    # #343: an operator "stop publishing" switch refuses new publishes without
    # terminating or switching any in-flight workflow. This is independent of
    # the #333 Strategy-candidate gate, which lives on the candidate entries.
    from . import operations
    operations.guard_publishing(conn, role=slug, entry="role_space.publish")
    current = _publish_pointer(conn, slug)
    expected = (int(current["version"]) if current is not None else None) \
        if expected_version is _UNSET else (
            int(expected_version) if expected_version is not None else None)

    snap = snapshot(conn, slug, kind=PUBLISHED_KIND, source="publish",
                    status="published", note=note)
    version = int(snap["version"])
    digest = snap["manifest_hash"]
    # Capture the tool/config reference on the version row (the manifest's
    # charter digest already binds the same values).
    _capture_role_tools(conn, slug, version)

    checked = verify_version(conn, slug, version)
    if not checked.get("ok"):
        raise ValueError(
            f"publish verification failed: {checked.get('reason')}")

    if (current is not None and int(current["version"]) == version
            and str(current["manifest_digest"]) == digest
            and expected == int(current["version"])):
        # Republishing the current snapshot: no pointer transition and no
        # duplicate audit record. In particular do not bind the pointer's own
        # version as its rollback target.
        return {"role": slug, "version": version,
                "manifest_digest": digest,
                "previous_version": int(current["version"]),
                "created": False,
                "published_at": current["published_at"],
                "published_by": current["published_by"]}

    published_at = now_iso()
    # Bind the snapshot this publish replaces at publish time; automatic
    # rollback must use this target, not one inferred later (#340).
    bound_version = int(current["version"]) if current is not None else None
    bound_digest = str(current["manifest_digest"]) if current is not None else None
    if not _set_publish_pointer(
            conn, slug, expected=expected, version=version, digest=digest,
            actor=actor, published_at=published_at,
            rollback_version=bound_version, rollback_digest=bound_digest):
        latest = _publish_pointer(conn, slug)
        if (latest is not None and int(latest["version"]) == version
                and latest["manifest_digest"] == digest):
            # Identical content already published: idempotent success, no
            # second pointer transition and no duplicate audit record.
            return {"role": slug, "version": version,
                    "manifest_digest": digest,
                    "previous_version": expected, "created": False,
                    "published_at": latest["published_at"],
                    "published_by": latest["published_by"]}
        raise PublishConflict(
            f"publish pointer changed: expected {expected}")

    from . import ledger
    ledger.emit_audit(
        conn, role_slug=slug, task_id=None, action="role.publish",
        payload={"role": slug, "version": version,
                 "manifest_digest": digest,
                 "previous_version": expected, "actor": actor},
        now=published_at)
    conn.commit()
    return {"role": slug, "version": version, "manifest_digest": digest,
            "previous_version": expected,
            "created": bool(snap.get("created", True)),
            "published_at": published_at, "published_by": actor}


def publish_in_transaction(
        conn: sqlite3.Connection, slug: str, *, actor: str = "human",
        note: str | None = None, source: str = "rsi_promote",
        parent_version: int | None = None) -> dict:
    """Freeze the current Role content into a published snapshot (no commit).

    Used by RSI candidate promotion so an approved improvement enters a new
    published snapshot in the same transaction as the applied edits. In-flight
    workflows keep their fixed role -> snapshot map and retrieval index; only
    workflows created afterwards resolve the new pointer. The caller owns the
    transaction (commit or rollback).
    """
    row = _role_row(conn, slug)
    if row is None:
        raise ValueError(f"role not found: {slug}")
    current = _publish_pointer(conn, slug)
    expected = int(current["version"]) if current is not None else None
    snap = snapshot(conn, slug, kind=PUBLISHED_KIND, source=source,
                    status="published", note=note,
                    parent_version=parent_version, commit=False)
    version = int(snap["version"])
    digest = str(snap["manifest_hash"])
    _capture_role_tools(conn, slug, version, commit=False)
    checked = verify_version(conn, slug, version, commit=False)
    if not checked.get("ok"):
        raise ValueError(
            f"publish verification failed: {checked.get('reason')}")
    if (current is not None and int(current["version"]) == version
            and str(current["manifest_digest"]) == digest):
        return {"role": slug, "version": version,
                "manifest_digest": digest,
                "previous_version": version, "created": False,
                "published_at": current["published_at"],
                "published_by": current["published_by"]}
    published_at = now_iso()
    bound_version = int(current["version"]) if current is not None else None
    bound_digest = (str(current["manifest_digest"])
                    if current is not None else None)
    if not _set_publish_pointer(
            conn, slug, expected=expected, version=version, digest=digest,
            actor=actor, published_at=published_at,
            rollback_version=bound_version, rollback_digest=bound_digest):
        raise PublishConflict(f"publish pointer changed: expected {expected}")
    from . import ledger
    ledger.emit_audit(
        conn, role_slug=slug, task_id=None, action="role.publish",
        payload={"role": slug, "version": version,
                 "manifest_digest": digest,
                 "previous_version": expected, "actor": actor,
                 "source": source},
        now=published_at)
    return {"role": slug, "version": version, "manifest_digest": digest,
            "previous_version": expected,
            "created": bool(snap.get("created", True)),
            "published_at": published_at, "published_by": actor}


def publish_version(conn: sqlite3.Connection, slug: str, version: int, *,
                    actor: str = "human",
                    expected_version: int | None | object = _UNSET,
                    reason: str | None = None) -> dict:
    """Turn any verified immutable version into the published execution fact.

    v1.86 correctness seam: ``switch``/``rollback`` used to move the publish
    pointer straight to an ``evolution`` snapshot. Evolution snapshots carry no
    retrieval index (only ``kind=PUBLISHED_KIND`` gets one in :func:`snapshot`)
    and no ``role_tools_json`` (only :func:`publish` captured it), so runs
    pinned to them authorized zero knowledge and fell back to live tools. This
    seam freezes the target's manifest content into a *published* snapshot (with
    its retrieval index and captured tools), then CAS-moves the pointer and
    binds the replaced published version as the rollback target, exactly like
    :func:`publish`.

    The response keeps :func:`publish`'s keys; ``version`` is the new published
    snapshot and ``target_version`` is the immutable version that was applied.
    Calling it again for the same content is idempotent.
    """
    row = conn.execute(
        "SELECT * FROM role_versions WHERE slug=? AND version=? "
        "AND status != 'deleted'", (slug, int(version))).fetchone()
    if row is None:
        raise ValueError(f"version not found: {slug}@{version}")
    if row["kind"] not in ("evolution", PUBLISHED_KIND):
        raise ValueError(
            f"version {slug}@{version} is not an immutable execution snapshot")
    checked = verify_version(conn, slug, int(version))
    if not checked.get("ok"):
        raise ValueError(f"snapshot is corrupt: {checked.get('reason')}")

    manifest = get_manifest(conn, slug, int(version))
    cas = cas_dir(slug)
    overrides: dict[str, bytes] = {}
    files: list[str] = []
    for item in manifest.get("files", []):
        rel = str(item["path"])
        # Read and hash-verify every blob before writing the new snapshot.
        overrides[rel] = _read_blob(cas, item)
        files.append(rel)
    definition = jloads(row["definition_json"], {})
    # Bind the *target's* instruction into the charter digest, not the live
    # home: a live edit between promote and switch must not leak into the
    # published snapshot (and repeated switches stay content-idempotent).
    instruction = overrides.get("instruction.md")
    charter = charter_digest(
        conn, slug, definition=definition,
        instruction=(instruction.decode("utf-8")
                     if instruction is not None else ""))

    source = "switch" if reason == "version_switch" else "rollback"
    snap = snapshot(
        conn, slug, kind=PUBLISHED_KIND, source=source, status="published",
        files=files, file_overrides=overrides,
        charter_definition=definition, charter=charter,
        parent_version=int(version),
        note=f"published from {row['kind']} v{int(version)}")
    published_version = int(snap["version"])
    digest = str(snap["manifest_hash"])
    # Capture tools for a fresh snapshot, or to repair a legacy published row
    # that never captured them. Never overwrite tools an existing published
    # snapshot already exposes to pinned runs (that would mutate its fact).
    existing_tools = conn.execute(
        "SELECT role_tools_json FROM role_versions WHERE slug=? AND version=?",
        (slug, published_version)).fetchone()
    if snap.get("created") or not (existing_tools
                                   and existing_tools["role_tools_json"]):
        _capture_role_tools(conn, slug, published_version)

    checked = verify_version(conn, slug, published_version)
    if not checked.get("ok"):
        raise ValueError(
            f"publish verification failed: {checked.get('reason')}")

    current = _publish_pointer(conn, slug)
    expected = (int(current["version"]) if current is not None else None) \
        if expected_version is _UNSET else (
            int(expected_version) if expected_version is not None else None)
    previous_version = int(current["version"]) if current is not None else None

    if (current is not None and int(current["version"]) == published_version
            and str(current["manifest_digest"]) == digest
            and expected == int(current["version"])):
        # The target content already is the pointer target: no transition and
        # no duplicate audit record.
        return {"role": slug, "version": published_version,
                "target_version": int(version), "manifest_digest": digest,
                "previous_version": previous_version, "created": False,
                "published_at": current["published_at"],
                "published_by": current["published_by"]}

    published_at = now_iso()
    bound_version = int(current["version"]) if current is not None else None
    bound_digest = str(current["manifest_digest"]) if current is not None else None
    if not _set_publish_pointer(
            conn, slug, expected=expected, version=published_version,
            digest=digest, actor=actor, published_at=published_at,
            rollback_version=bound_version, rollback_digest=bound_digest):
        latest = _publish_pointer(conn, slug)
        if (latest is not None and int(latest["version"]) == published_version
                and latest["manifest_digest"] == digest):
            return {"role": slug, "version": published_version,
                    "target_version": int(version), "manifest_digest": digest,
                    "previous_version": expected, "created": False,
                    "published_at": latest["published_at"],
                    "published_by": latest["published_by"]}
        raise PublishConflict(
            f"publish pointer changed: expected {expected}")

    from . import ledger
    ledger.emit_audit(
        conn, role_slug=slug, task_id=None, action="role.rollback",
        payload={"role": slug, "version": published_version,
                 "target_version": int(version), "manifest_digest": digest,
                 "previous_version": expected, "actor": actor,
                 "reason": reason},
        now=published_at)
    conn.commit()
    return {"role": slug, "version": published_version,
            "target_version": int(version), "manifest_digest": digest,
            "previous_version": expected,
            "created": bool(snap.get("created", True)),
            "published_at": published_at, "published_by": actor}


def rollback(conn: sqlite3.Connection, slug: str, version: int, *,
             actor: str = "human",
             expected_version: int | None | object = _UNSET,
             reason: str | None = None) -> dict:
    """Move the default snapshot for **new** workflows to an immutable version.

    A ``published`` target is already an execution fact, so the pointer-only
    fast path is enough there. An ``evolution`` target is not: evolution
    snapshots lack a retrieval index and captured tools, so it is frozen into a
    published snapshot through :func:`publish_version` first. In-flight
    workflows keep their ``role -> snapshot`` map fixed at creation; this seam
    never writes the live role home or marks an evolution version active.

    ``expected_version`` defaults to the pointer read at entry; pass it to reject
    a stale rollback (for example an automatic rollback whose watched release
    has already been superseded).
    """
    row = conn.execute(
        "SELECT * FROM role_versions WHERE slug=? AND version=? "
        "AND status != 'deleted'", (slug, int(version))).fetchone()
    if row is None:
        raise ValueError(f"version not found: {slug}@{version}")
    if row["kind"] not in ("evolution", PUBLISHED_KIND):
        raise ValueError(
            f"version {slug}@{version} is not an immutable execution snapshot")

    if row["kind"] == "evolution":
        kwargs: dict = {}
        if expected_version is not _UNSET:
            kwargs["expected_version"] = expected_version
        return publish_version(conn, slug, int(version), actor=actor,
                               reason=reason, **kwargs)

    digest = str(row["space_manifest_hash"] or "")
    if not row["space_manifest_path"] or not digest:
        raise ValueError(f"version has no manifest: {slug}@{version}")
    current = _publish_pointer(conn, slug)
    expected = (int(current["version"]) if current is not None else None) \
        if expected_version is _UNSET else (
            int(expected_version) if expected_version is not None else None)
    previous_version = int(current["version"]) if current is not None else None

    checked = verify_version(conn, slug, int(version))
    if not checked.get("ok"):
        raise ValueError(f"snapshot is corrupt: {checked.get('reason')}")

    if (current is not None and int(current["version"]) == int(version)
            and str(current["manifest_digest"]) == digest
            and expected == int(current["version"])):
        # Already the default snapshot: no pointer transition, no duplicate
        # audit record. A stale explicit expectation still loses the CAS.
        return {"role": slug, "version": int(version),
                "target_version": int(version), "manifest_digest": digest,
                "previous_version": previous_version, "created": False,
                "published_at": current["published_at"],
                "published_by": current["published_by"]}

    published_at = now_iso()
    # A rollback consumes any bound target: the restored snapshot is not
    # immediately eligible for another automatic rollback (which would
    # otherwise oscillate between the same two releases).
    if not _set_publish_pointer(
            conn, slug, expected=expected, version=int(version), digest=digest,
            actor=actor, published_at=published_at,
            rollback_version=None, rollback_digest=None):
        raise PublishConflict(f"publish pointer changed: expected {expected}")

    from . import ledger
    ledger.emit_audit(
        conn, role_slug=slug, task_id=None, action="role.rollback",
        payload={"role": slug, "version": int(version),
                 "target_version": int(version), "manifest_digest": digest,
                 "previous_version": previous_version, "actor": actor,
                 "reason": reason},
        now=published_at)
    conn.commit()
    return {"role": slug, "version": int(version),
            "target_version": int(version), "manifest_digest": digest,
            "previous_version": previous_version, "created": True,
            "published_at": published_at, "published_by": actor}


def publish_status(conn: sqlite3.Connection, slug: str) -> dict:
    """What is published/effective vs what draft was saved last."""
    if _role_row(conn, slug) is None:
        raise ValueError(f"role not found: {slug}")
    pointer = _publish_pointer(conn, slug)
    published = None if pointer is None else {
        "version": int(pointer["version"]),
        "manifest_digest": pointer["manifest_digest"],
        "published_at": pointer["published_at"],
        "published_by": pointer["published_by"],
    }
    draft_row = conn.execute(
        "SELECT version, source, created_at, content_hash FROM role_versions "
        "WHERE slug=? AND kind='config' AND status != 'deleted' "
        "ORDER BY version DESC LIMIT 1", (slug,)).fetchone()
    draft = None if draft_row is None else {
        "version": int(draft_row["version"]),
        "source": draft_row["source"],
        "created_at": draft_row["created_at"],
        "content_hash": draft_row["content_hash"],
    }
    active = conn.execute(
        "SELECT version FROM role_versions WHERE slug=? AND kind='evolution' "
        "AND status='active' ORDER BY version DESC LIMIT 1", (slug,)).fetchone()
    return {
        "role": slug,
        "active_evolution": int(active["version"]) if active else None,
        "published": published,
        "draft": draft,
    }


def version_digest(conn: sqlite3.Connection, slug: str, version: int) -> str:
    """Immutable manifest digest for one role version; ``""`` when absent.

    ``space_manifest_hash`` is the published/immutable digest; ``content_hash``
    is the version-independent fallback for rows predating manifests.
    """
    row = conn.execute(
        "SELECT space_manifest_hash, content_hash FROM role_versions "
        "WHERE slug=? AND version=? AND status != 'deleted'",
        (slug, int(version))).fetchone()
    if row is None:
        return ""
    return str(row["space_manifest_hash"] or row["content_hash"] or "")


def version_content_digest(conn: sqlite3.Connection, slug: str,
                           version: int) -> str:
    """Content identity of one version, independent of kind/version metadata.

    Two snapshots of the same kind with the same content share this digest.
    The knowledge retrieval index digest is part of a published snapshot's
    identity (#345), so a knowledge change also changes this digest while Role
    files stay untouched; evolution/config snapshots cover files/cards only.
    ``""`` when the version is absent.
    """
    row = conn.execute(
        "SELECT content_hash FROM role_versions "
        "WHERE slug=? AND version=? AND status != 'deleted'",
        (slug, int(version))).fetchone()
    if row is None:
        return ""
    return str(row["content_hash"] or "")


def baseline_snapshot(conn: sqlite3.Connection, slug: str) -> dict | None:
    """The Role's current execution baseline (what a candidate would replace).

    Once a published snapshot exists its CAS pointer is the execution fact;
    otherwise the active evolution baseline is used. ``content_digest`` is the
    representation-independent content identity used to detect a real baseline
    change; ``manifest_digest`` is the immutable snapshot digest.
    """
    pointer = _publish_pointer(conn, slug)
    if pointer is not None:
        return {"version": int(pointer["version"]),
                "manifest_digest": str(pointer["manifest_digest"]),
                "content_digest": version_content_digest(
                    conn, slug, int(pointer["version"])),
                "kind": PUBLISHED_KIND}
    row = conn.execute(
        "SELECT version, space_manifest_hash, content_hash FROM role_versions "
        "WHERE slug=? AND kind='evolution' AND status='active' "
        "ORDER BY version DESC LIMIT 1", (slug,)).fetchone()
    if row is None:
        return None
    return {"version": int(row["version"]),
            "manifest_digest": str(row["space_manifest_hash"] or ""),
            "content_digest": str(row["content_hash"] or ""),
            "kind": "evolution"}


def get_manifest(conn: sqlite3.Connection, slug: str, version: int) -> dict:
    row = conn.execute(
        "SELECT space_manifest_path FROM role_versions WHERE slug=? AND version=?",
        (slug, version)).fetchone()
    if row is None or not row["space_manifest_path"]:
        raise ValueError(f"manifest not found: {slug}@{version}")
    return json.loads(Path(row["space_manifest_path"]).read_text(encoding="utf-8"))


def materialize_version(conn: sqlite3.Connection, slug: str, version: int,
                        target_home: Path) -> list[str]:
    """Restore a version's Strategy/Experience files into a disposable home.

    Used by the shadow evaluator; never writes the real role home. Integrity is
    checked per blob before the file is written.
    """
    manifest = get_manifest(conn, slug, version)
    cas = cas_dir(slug)
    restored: list[str] = []
    for item in manifest.get("files", []):
        data = _read_blob(cas, item)
        _write_role_file(target_home, item["path"], data)
        restored.append(str(item["path"]))
    return restored


def verify_version(conn: sqlite3.Connection, slug: str, version: int,
                   *, commit: bool = True) -> dict:
    row = conn.execute(
        "SELECT * FROM role_versions WHERE slug=? AND version=?",
        (slug, version)).fetchone()
    if row is None:
        return {"ok": False, "reason": "version not found", "checked": 0}
    path = row["space_manifest_path"]
    ok = False
    checked = 0
    reason = ""
    try:
        if not path:
            raise ValueError("no manifest")
        manifest = json.loads(Path(path).read_text(encoding="utf-8"))
        expected = _manifest_hash(manifest)
        if expected != manifest.get("manifest_hash") or expected != row["space_manifest_hash"]:
            raise ValueError("manifest hash mismatch")
        cas = cas_dir(slug)
        for item in manifest.get("files", []):
            _read_blob(cas, item)
            checked += 1
        retrieval = manifest.get("retrieval")
        if isinstance(retrieval, dict):
            recorded = _retrieval_index_digest(
                _snapshot_knowledge_rows(conn, slug, int(version)),
                retrieval.get("config") or {})
            if recorded != str(retrieval.get("index_digest") or ""):
                raise ValueError("retrieval index hash mismatch")
        ok = True
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        reason = str(exc)
    conn.execute(
        "UPDATE role_versions SET integrity_status=?, last_verified_at=? "
        "WHERE slug=? AND version=?",
        ("ok" if ok else "corrupt", now_iso(), slug, version))
    if commit:
        conn.commit()
    return {"ok": ok, "checked": checked, "reason": reason}


def _verify_snapshot(conn: sqlite3.Connection, slug: str, version: int,
                     digest: str) -> None:
    """Verify a pinned snapshot without mutating state; raise SnapshotUnavailable."""
    try:
        row = conn.execute(
            "SELECT space_manifest_hash FROM role_versions "
            "WHERE slug=? AND version=? AND status != 'deleted'",
            (slug, int(version))).fetchone()
    except sqlite3.OperationalError as exc:  # pragma: no cover - schema guard
        raise SnapshotUnavailable(f"snapshot lookup failed: {slug}@{version}") from exc
    if row is None:
        raise SnapshotUnavailable(f"snapshot version missing: {slug}@{version}")
    if str(row["space_manifest_hash"] or "") != str(digest):
        raise SnapshotUnavailable(f"snapshot digest mismatch: {slug}@{version}")
    try:
        manifest = get_manifest(conn, slug, int(version))
        actual = _manifest_hash(manifest)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise SnapshotUnavailable(
            f"snapshot manifest unreadable: {slug}@{version}: {exc}") from exc
    if actual != manifest.get("manifest_hash") or actual != str(digest):
        raise SnapshotUnavailable(f"snapshot manifest digest mismatch: {slug}@{version}")
    cas = cas_dir(slug)
    try:
        for item in manifest.get("files", []):
            _read_blob(cas, item)
    except (OSError, ValueError) as exc:
        raise SnapshotUnavailable(
            f"snapshot content unreadable: {slug}@{version}: {exc}") from exc
    # #345: the retrieval index is part of the immutable fact. If the recorded
    # rows no longer re-hash to the manifest digest, the snapshot is unavailable
    # (fail closed) rather than silently authorizing drifted knowledge.
    retrieval = manifest.get("retrieval")
    if isinstance(retrieval, dict):
        recorded = _retrieval_index_digest(
            _snapshot_knowledge_rows(conn, slug, int(version)),
            retrieval.get("config") or {})
        if recorded != str(retrieval.get("index_digest") or ""):
            raise SnapshotUnavailable(
                f"snapshot retrieval index mismatch: {slug}@{version}")


def _snapshot_knowledge_rows(conn: sqlite3.Connection, slug: str,
                             version: int) -> list[tuple]:
    return [(str(r["source"]), str(r["card_id"]), str(r["content_hash"]))
            for r in conn.execute(
                "SELECT source, card_id, content_hash FROM "
                "role_snapshot_knowledge WHERE role_slug=? AND snapshot_version=?",
                (slug, int(version))).fetchall()]


def has_published_snapshot(conn: sqlite3.Connection, slug: str) -> bool:
    """Whether this Role has a CAS publish pointer (published execution fact)."""
    return _publish_pointer(conn, slug) is not None


def pin_workflow_map(conn: sqlite3.Connection, role_slugs) -> dict:
    """Capture the ``role -> published snapshot`` map for a new workflow.

    Every routable Role gets an explicit entry: pinned to its current CAS
    publish pointer, or marked ``unpinned`` when it has never been published
    (migration compatibility). The map is fixed at creation; later publishes do
    not change it. A Role outside the map fails explicitly at run creation.

    The pinned read path is an explicit cutover: it is on by default in
    v1.88.0. A Role that has never been published is sealed into an initial
    published snapshot here so new workflows never produce ``unpinned``
    records (unpinned is reserved for migration/legacy records). While
    ``ROLE_SNAPSHOT_PINNING_ENABLED`` is explicitly turned off as a rollback,
    new workflows keep explicit ``unpinned`` entries for the legacy live path.
    """
    out: dict[str, dict] = {}
    pinning_enabled = bool(getattr(config, "ROLE_SNAPSHOT_PINNING_ENABLED", False))
    for slug in sorted({str(r).strip() for r in role_slugs if str(r or "").strip()}):
        pointer = _publish_pointer(conn, slug) if pinning_enabled else None
        if pinning_enabled and pointer is None and _role_row(conn, slug) is not None:
            publish(conn, slug, actor="workflow-pin",
                    note="initial published snapshot (workflow pin)")
            pointer = _publish_pointer(conn, slug)
        ref = (ExecutionSnapshotRef.unpinned(slug) if pointer is None
               else ExecutionSnapshotRef.from_publish_pointer(slug, pointer))
        # Persisted shape is owned by ``to_map_entry`` and stays unchanged.
        out[slug] = ref.to_map_entry()
    return out


def workflow_snapshot_status(snapshot_map: dict | None) -> str:
    """Attribution state of a workflow from its fixed role map.

    A workflow with no fixed map, or with no pinned entry, is ``unpinned``: its
    runs may finish on the legacy live path but are not evidence. A workflow
    with at least one pinned entry is ``pinned``; individual Roles that were
    never published remain explicit ``unpinned`` entries in the map, and their
    runs are caught by the per-run status.
    """
    if not snapshot_map:
        return SNAPSHOT_UNPINNED
    if any(str(entry.get("status") or "") == SNAPSHOT_PINNED
           for entry in snapshot_map.values() if isinstance(entry, dict)):
        return SNAPSHOT_PINNED
    return SNAPSHOT_UNPINNED


def seal_initial_published_snapshots(conn: sqlite3.Connection, *,
                                     actor: str = "migration") -> dict:
    """Seal each Role's currently effective content as its initial snapshot.

    This is the one-time migration operation that must run *before* the pinned
    read path opens for new workflows. Roles that already have a publish pointer
    are left untouched: a later human edit must never be re-published silently
    by a migration retry. Failures are reported per Role, not fatal, so one
    unreadable Role does not block sealing the rest.

    The migration seals content that is *already effective*, not a new Strategy
    candidate: ``publish`` is the administrative freeze seam, so the #333
    candidate gate does not apply here.
    """
    sealed: list[dict] = []
    skipped: list[str] = []
    failed: list[dict] = []
    rows = conn.execute("SELECT slug FROM roles ORDER BY slug").fetchall()
    for row in rows:
        slug = str(row["slug"])
        if _publish_pointer(conn, slug) is not None:
            skipped.append(slug)
            continue
        try:
            result = publish(
                conn, slug, actor=actor,
                note="initial published snapshot (migration)")
        except Exception as exc:  # noqa: BLE001 — one Role must not block the rest
            failed.append({"role": slug, "error": str(exc)})
            continue
        sealed.append({
            "role": slug,
            "version": int(result["version"]),
            "manifest_digest": result["manifest_digest"],
        })
    return {"sealed": sealed, "skipped": skipped, "failed": failed}


_INITIAL_PUBLISH_KEY = "schema.role_initial_publish_v1"


def ensure_initial_published_snapshots(conn: sqlite3.Connection, *,
                                       actor: str = "migration") -> dict:
    """Startup entry point for the #339 initial publish seal.

    The db migration layer only owns schema shape; this services-layer seam
    performs the one-time data seal so ``db`` never imports ``services``. App
    startup calls it after schema init. Idempotent: a completed seal sets
    ``schema.role_initial_publish_v1``; a partial failure leaves the marker
    unset so the next startup retries before pinning opens.
    """
    if conn.execute("SELECT 1 FROM settings WHERE key=?",
                    (_INITIAL_PUBLISH_KEY,)).fetchone() is not None:
        return {"sealed": [], "skipped": [], "failed": [], "already_done": True}
    result = seal_initial_published_snapshots(conn, actor=actor)
    if result["failed"]:
        logger.warning(
            "initial role snapshot seal failed for %d role(s): %s",
            len(result["failed"]),
            ", ".join(str(item.get("role")) for item in result["failed"]))
    else:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
            "updated_at=excluded.updated_at",
            (_INITIAL_PUBLISH_KEY, "1", now_iso()))
    conn.commit()
    result["already_done"] = False
    return result


def version_effective_config(conn: sqlite3.Connection, slug: str,
                             version: int) -> dict | None:
    """Effective runtime config bound to one immutable snapshot version.

    Definition and tools come from the pinned ``role_versions`` row
    (``definition_json`` + ``role_tools_json``), so a live profile/tools edit
    cannot change a pinned run while it still reports the old digest. A legacy
    snapshot without a captured tools row falls back to the live tools; every
    published snapshot captures them at publish time.
    """
    row = conn.execute(
        "SELECT definition_json, role_tools_json FROM role_versions "
        "WHERE slug=? AND version=? AND status != 'deleted'",
        (slug, int(version))).fetchone()
    if row is None:
        return None
    from . import roles  # lazy: roles reads role_space for snapshots
    definition = jloads(row["definition_json"], {})
    tools = roles.tools_from_snapshot(row["role_tools_json"])
    if tools is None:
        tools = roles.get_tools(conn, slug)
    return roles.effective_config(conn, slug, definition=definition, tools=tools)


def resolve_run_snapshot(
        conn: sqlite3.Connection, slug: str, *,
        workflow_map: dict | None = None) -> ExecutionSnapshotRef | None:
    """Pick exactly one published snapshot for a new run (the run-creation seam).

    ``workflow_map`` is the #338 seam: a persisted ``role -> snapshot`` mapping
    supplied by workflow creation. When present it is authoritative: a Role
    outside the map fails explicitly, and an explicit ``unpinned`` entry (Role
    never published when the workflow was created) returns ``None`` so the run
    keeps the legacy live path. The publish pointer is never re-read when a map
    is supplied.

    Returns an immutable :class:`ExecutionSnapshotRef`; ``None`` is only the
    explicit-unpinned case. Raises :class:`SnapshotUnavailable` when no snapshot
    exists, its entry is invalid, its manifest is unreadable, or its digest does
    not match. Callers must fail the run; there is deliberately no fallback to
    the active/live Role files.
    """
    if workflow_map is not None:
        entry = workflow_map.get(slug)
        if entry is None:
            raise SnapshotUnavailable(
                f"role {slug} is not in the workflow snapshot map")
        try:
            ref = ExecutionSnapshotRef.from_map_entry(slug, entry)
        except InvalidSnapshotRef as exc:
            raise SnapshotUnavailable(str(exc)) from exc
        if not ref.is_pinned:
            return None  # explicitly unpinned at workflow creation
    else:
        pointer = _publish_pointer(conn, slug)
        if pointer is None:
            raise SnapshotUnavailable(f"role {slug} has no published snapshot")
        try:
            ref = ExecutionSnapshotRef.from_publish_pointer(slug, pointer)
        except InvalidSnapshotRef as exc:
            raise SnapshotUnavailable(str(exc)) from exc
    _verify_snapshot(conn, slug, int(ref.version), str(ref.manifest_digest))
    return ref


def verify_run_snapshot(conn: sqlite3.Connection, slug: str, version: int,
                        digest: str) -> None:
    """Re-verify a run's pinned snapshot before model invocation."""
    _verify_snapshot(conn, slug, int(version), str(digest))


def run_home_path(slug: str, run_id: str) -> Path:
    return role_home(slug) / RUN_HOMES_DIRNAME / str(run_id)


def _missing_skill_target(link: Path) -> bool:
    """Check the target directly. Windows can deny traversal of a dangling SYMLINKD."""
    if not link.is_symlink():
        return False
    # Relative targets are resolved from the link, not the server's cwd.
    # stat (unlike exists) distinguishes a missing target from an ACL error.
    target = link.parent / link.readlink()
    try:
        target.stat()
    except (FileNotFoundError, NotADirectoryError):
        return True
    return False


def _copy_unversioned_home(source: Path, target: Path) -> None:
    """Copy non-versioned runtime files (skills/MCP/tool config) into a run home.

    Versioned Strategy/Experience paths are deliberately excluded; they are
    overlaid from the immutable snapshot afterwards. Logs, scratch, the hidden
    ``.anvil`` tree and generated CLI configs are not runtime role content.
    Skip missing optional skill links before copytree follows them. Keep
    copying valid links as files/directories so the run has its own copy.
    """
    versioned_files = set(DEFAULT_VERSIONED_PATHS)
    versioned_dirs = set(DEFAULT_VERSIONED_DIRS)
    skip_root = {"logs", "scratch", ".anvil", "CLAUDE.md", "AGENTS.md", ".mcp.json"}
    skip_prefixes = {"notes/archive", "notes/.draft"}

    def _ignore(dirpath: str, names: list[str]) -> set[str]:
        directory = Path(dirpath)
        relative = directory.relative_to(source)
        rel = relative.as_posix()
        skill_catalog = relative.name.casefold() == "skills" and (
            len(relative.parts) == 1 or
            (len(relative.parts) == 2 and relative.parts[0].startswith(".")))
        ignored: set[str] = set()
        for name in names:
            relpath = name if rel == "." else f"{rel}/{name}"
            if (relpath in versioned_files
                    or any(relpath == d or relpath.startswith(d + "/")
                           for d in versioned_dirs)
                    or any(relpath == p or relpath.startswith(p + "/")
                           for p in skip_prefixes)):
                ignored.add(name)
            elif rel == "." and name in skip_root:
                ignored.add(name)
            elif skill_catalog and _missing_skill_target(directory / name):
                ignored.add(name)
                logger.warning("Skipping dangling skill link role=%s run=%s skill=%r",
                               source.name, target.name, name)
                diagnostics.record("WARNING", "runtime", "skill_link_skipped",
                                   role=source.name, run_id=target.name,
                                   phase="run_home", reason="missing_target", operation=name)
        return ignored

    if source.is_dir():
        shutil.copytree(source, target, ignore=_ignore, dirs_exist_ok=True)


def _materialize_manifest_files(manifest: dict, cas: Path, target: Path) -> None:
    """Extract every versioned file from a verified manifest's CAS blobs."""
    for item in manifest.get("files", []):
        data = _read_blob(cas, item)
        _write_role_file(target, item["path"], data)


def materialize_snapshot(conn: sqlite3.Connection, slug: str, version: int,
                         digest: str, target: Path) -> Path:
    """Write a pinned snapshot's versioned files into ``target`` (verified).

    Non-versioned runtime files are not copied here; use :func:`ensure_run_home`
    for the full execution home. This variant builds an isolated prompt home.
    """
    _verify_snapshot(conn, slug, int(version), str(digest))
    target = Path(target)
    target.mkdir(parents=True, exist_ok=True)
    manifest = get_manifest(conn, slug, int(version))
    _materialize_manifest_files(manifest, cas_dir(slug), target)
    return target


def cleanup_run_homes(conn: sqlite3.Connection, *,
                      retention_hours: int | None = None,
                      limit: int | None = None,
                      now: object = None) -> dict:
    """Delete disposable per-run snapshot homes for terminal runs (#337).

    Homes are materialized from the snapshot and can be recreated on demand, so
    removing them bounds ``.anvil/run-homes`` without breaking reproducibility.
    Only terminal runs whose ``ended_at`` is older than the retention window are
    swept; ``limit`` bounds one sweep.
    """
    from datetime import timedelta

    hours = max(0, int(retention_hours if retention_hours is not None
                      else config.ROLE_RUN_HOME_RETENTION_HOURS))
    now_dt = parse_utc(now) if now is not None else None
    if now_dt is None:
        now_dt = now_utc()
    cutoff = now_dt - timedelta(hours=hours)
    terminal = run_status.TERMINAL_RUN_STATUSES
    sql = (
        "SELECT id, role_slug, ended_at, started_at FROM runs WHERE status IN ("
        + run_status.sql_list(terminal) + ") "
        "AND COALESCE(ended_at, started_at) IS NOT NULL "
        "ORDER BY COALESCE(ended_at, started_at) LIMIT ?")
    params: list[object] = [max(1, int(limit)) if limit is not None else 500]
    removed: list[str] = []
    for row in conn.execute(sql, params).fetchall():
        ended = parse_utc(row["ended_at"] or row["started_at"])
        if ended is None or ended >= cutoff:
            continue
        target = run_home_path(str(row["role_slug"]), str(row["id"]))
        if not target.is_dir():
            continue
        shutil.rmtree(target, ignore_errors=True)
        removed.append(str(row["id"]))
    return {"removed": removed, "count": len(removed)}


def run_home_for_row(conn: sqlite3.Connection, run: dict) -> Path | None:
    """Materialize the snapshot pinned on a run row (``None`` when unpinned)."""
    ref = ExecutionSnapshotRef.from_run_row(run)
    if not ref.is_pinned:
        return None
    return ensure_run_home(
        conn, run["role_slug"], int(ref.version), str(ref.manifest_digest),
        run["id"])


def _read_run_home_marker(target: Path) -> dict | None:
    path = target / RUN_HOME_MARKER_NAME
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _run_home_marker_matches(marker: dict | None, slug: str, version: int,
                             digest: str) -> bool:
    if not marker:
        return False
    try:
        return (str(marker.get("role") or "") == str(slug)
                and int(marker.get("version")) == int(version)
                and str(marker.get("digest") or "") == str(digest))
    except (TypeError, ValueError):
        return False


def _write_run_home_marker(target: Path, slug: str, version: int,
                           digest: str) -> None:
    payload = {
        "schema_version": 1,
        "role": str(slug),
        "version": int(version),
        "digest": str(digest),
        "materialized_at": now_iso(),
    }
    marker = target / RUN_HOME_MARKER_NAME
    tmp = target / (RUN_HOME_MARKER_NAME + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True),
                   encoding="utf-8")
    tmp.replace(marker)


def _run_home_files_match(target: Path, manifest: dict) -> bool:
    """Whether ``target``'s versioned content exactly matches the manifest.

    Detects missing, drifted *and extra unmanifested* files under versioned
    paths so reuse rebuilds from the verified snapshot and consumed content
    always matches the immutable manifest (ADR-0021).
    """
    try:
        root = target.resolve()
    except OSError:
        return False
    expected: set[str] = set()
    for item in manifest.get("files", []):
        rel = str(item.get("path") or "")
        if not rel or rel in expected:
            return False
        expected.add(rel)
        candidate = (target / rel).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            return False
        try:
            data = candidate.read_bytes()
        except OSError:
            return False
        if _sha256_bytes(data) != str(item.get("sha256") or ""):
            return False
    return set(_iter_home_versioned_files(target)) == expected


def _iter_home_versioned_files(home: Path) -> Iterable[str]:
    for rel in DEFAULT_VERSIONED_PATHS:
        if (home / rel).is_file():
            yield rel
    for dirname in DEFAULT_VERSIONED_DIRS:
        root = home / dirname
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if path.is_file():
                yield str(path.relative_to(home)).replace("\\", "/")


def _prune_stale_versioned_files(target: Path, keep: set[str]) -> None:
    """Remove versioned files left by an earlier snapshot/version on rebuild."""
    for rel in _iter_home_versioned_files(target):
        if rel in keep:
            continue
        try:
            (target / rel).unlink()
        except OSError:
            pass


def ensure_run_home(conn: sqlite3.Connection, slug: str, version: int,
                    digest: str, run_id: str) -> Path:
    """Materialize (or reuse) the pinned snapshot in a disposable per-run home.

    Always re-verifies the snapshot manifest/digest/CAS first (fail closed on
    missing or drifted snapshots).  Reuse requires the completion marker to
    match this role's version+digest *and* the materialized versioned files to
    still match the manifest; otherwise non-versioned live runtime files are
    copied and every versioned file is rebuilt from the snapshot's CAS blobs.
    Live Strategy/Experience edits therefore never reach a pinned run.
    """
    target = run_home_path(slug, str(run_id))
    version = int(version)
    digest = str(digest)
    _verify_snapshot(conn, slug, version, digest)
    manifest = get_manifest(conn, slug, version)
    marker = _read_run_home_marker(target)
    if (_run_home_marker_matches(marker, slug, version, digest)
            and _run_home_files_match(target, manifest)):
        return target
    target.mkdir(parents=True, exist_ok=True)
    try:
        _copy_unversioned_home(role_home(slug), target)
    except OSError:
        # copytree aggregates source/target paths. Keep those out of diagnostics.
        diagnostics.record("ERROR", "runtime", "run_home_copy_failed",
                           role=slug, run_id=str(run_id), phase="run_home")
        raise
    _materialize_manifest_files(manifest, cas_dir(slug), target)
    _prune_stale_versioned_files(
        target, {str(item["path"]) for item in manifest.get("files", [])})
    _write_run_home_marker(target, slug, version, digest)
    return target


def list_versions(conn: sqlite3.Connection, slug: str, *, kind: str | None = None,
                  status: str | None = None, limit: int = 50,
                  offset: int = 0) -> list[dict]:
    clauses = ["slug=?", "status != 'deleted'"]
    params: list[object] = [slug]
    if kind:
        clauses.append("kind=?")
        params.append(kind)
    if status:
        clauses.append("status=?")
        params.append(status)
    sql = (f"SELECT * FROM role_versions WHERE {' AND '.join(clauses)} "
           f"ORDER BY version DESC LIMIT ? OFFSET ?")
    params.extend([max(1, int(limit)), max(0, int(offset))])
    rows = conn.execute(sql, params).fetchall()
    return [_row_dict(r) for r in rows]


CARD_DIRS = ("notes/memory/cards/", "notes/knowledge/")


def _is_card(rel: str) -> bool:
    return rel.startswith(CARD_DIRS)


def _note_row(conn: sqlite3.Connection, slug: str, rel: str):
    """Look up a home-relative path, tolerating the legacy DB-relative form.

    ``memory.write_note`` stores paths relative to ``notes/`` (e.g.
    ``memory/cards/x.md``), while role-space manifests use home-relative paths
    (``notes/memory/cards/x.md``). Without the fallback, RSI cards written
    through the shared intake disappear from the working set and lose their
    human-modified marker on switch.
    """
    row = conn.execute(
        "SELECT origin, last_modified_by FROM notes WHERE role_slug=? AND path=?",
        (slug, rel)).fetchone()
    if row is None and str(rel).startswith("notes/"):
        row = conn.execute(
            "SELECT origin, last_modified_by FROM notes WHERE role_slug=? AND path=?",
            (slug, str(rel)[len("notes/"):])).fetchone()
    return row


def _write_role_file(home: Path, rel: str, data: bytes) -> None:
    target = (home / rel).resolve()
    try:
        target.relative_to(home.resolve())
    except ValueError:
        raise ValueError(f"path escapes role home: {rel}")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(target)


def _current_cards(slug: str) -> set[str]:
    home = role_home(slug)
    cards: set[str] = set()
    for rel in _iter_versioned_files(slug):
        if _is_card(rel):
            cards.add(rel)
    return cards


def switch(conn: sqlite3.Connection, slug: str, version: int, *,
           restore_charter: bool = False,
           preserve_human_modified: bool = True) -> dict:
    """Apply an evolution snapshot as the default for **new** workflows.

    v1.85.1 #340: the published snapshot is the execution fact, so applying a
    version moves the CAS publish pointer instead of rewriting the live role
    home or marking an evolution row active. v1.86: the target is first frozen
    into a published snapshot (retrieval index + captured tools) via
    :func:`publish_version`, so a pinned run on the new pointer authorizes the
    target's knowledge and does not fall back to live tools. In-flight
    workflows keep the ``role -> snapshot`` map fixed at creation. Use
    :func:`preview_switch` to preview and :func:`restore_config` for an explicit
    human config restore.
    """
    row = conn.execute(
        "SELECT * FROM role_versions WHERE slug=? AND version=?",
        (slug, version)).fetchone()
    if row is None:
        raise ValueError(f"version not found: {slug}@{version}")
    if row["kind"] != "evolution":
        raise ValueError("only evolution versions can be switched")
    result = publish_version(conn, slug, int(version), actor="human",
                             reason="version_switch")
    result.update({
        "role": slug,
        "slug": slug,
        "switched": bool(result.get("created", True)),
        "charter_restored": False,
        # Legacy response keys retained for wire compatibility; this seam no
        # longer touches live files or knowledge cards.
        "restored_cards": 0,
        "preserved_cards": 0,
        "archived_cards": 0,
        "partial_restore": False,
        "restore_charter_requested": bool(restore_charter),
        "preserve_human_modified": bool(preserve_human_modified),
    })
    return result


def _predicted_published_content(conn: sqlite3.Connection, slug: str,
                                 definition: dict, manifest: dict,
                                 overrides: dict[str, bytes]) -> str:
    """Content identity a publish of ``manifest`` would produce (no writes)."""
    file_items = [{"path": str(item["path"]), "sha256": str(item["sha256"])}
                  for item in manifest.get("files", [])]
    card_items = [{"id": str(item["path"]), "sha256": str(item["sha256"])}
                  for item in manifest.get("files", [])
                  if _is_card(str(item["path"]))]
    instruction = overrides.get("instruction.md")
    charter = charter_digest(
        conn, slug, definition=definition,
        instruction=(instruction.decode("utf-8")
                     if instruction is not None else ""))
    rows, truncated = _collect_retrieval_rows(conn, slug)
    retrieval = _retrieval_block(rows, truncated=truncated)
    return _content_hash(file_items, card_items, charter,
                         retrieval_digest=retrieval["index_digest"])


def preview_switch(conn: sqlite3.Connection, slug: str, version: int) -> dict:
    """Read-only diff for publishing an evolution version as the default.

    v1.86: ``switch`` only freezes the target into a published snapshot and
    moves the publish pointer; it never touches the live role home. The diff
    therefore compares the target manifest against the **currently published
    snapshot**, not against live files, and predicts whether switching will
    create a new published version.
    """
    row = conn.execute(
        "SELECT * FROM role_versions WHERE slug=? AND version=?",
        (slug, int(version))).fetchone()
    if row is None:
        raise ValueError(f"version not found: {slug}@{version}")
    if row["kind"] != "evolution" or row["status"] == "deleted":
        raise ValueError("only non-deleted evolution versions can be applied")
    manifest = get_manifest(conn, slug, int(version))
    if _manifest_hash(manifest) != manifest.get("manifest_hash") or \
            manifest.get("manifest_hash") != row["space_manifest_hash"]:
        raise ValueError("manifest hash mismatch")
    cas = cas_dir(slug)
    overrides: dict[str, bytes] = {}
    for item in manifest.get("files", []):
        overrides[str(item["path"])] = _read_blob(cas, item)

    pointer = _publish_pointer(conn, slug)
    current = None
    current_files: dict[str, str] = {}
    current_def: dict | None = None
    if pointer is not None:
        current = {"version": int(pointer["version"]),
                   "manifest_digest": str(pointer["manifest_digest"])}
        try:
            current_manifest = get_manifest(conn, slug, int(pointer["version"]))
        except (OSError, ValueError, json.JSONDecodeError):
            current_manifest = {}
        for item in current_manifest.get("files", []):
            current_files[str(item["path"])] = str(item["sha256"])
        current_row = conn.execute(
            "SELECT definition_json FROM role_versions WHERE slug=? AND version=?",
            (slug, int(pointer["version"]))).fetchone()
        current_def = (jloads(current_row["definition_json"], {})
                       if current_row is not None else None)

    target_def = jloads(row["definition_json"], {})
    files: list[dict] = []
    for item in manifest.get("files", []):
        rel = str(item["path"])
        target_sha = str(item["sha256"])
        current_sha = current_files.get(rel)
        status = ("added" if current_sha is None else
                  "unchanged" if current_sha == target_sha else "modified")
        files.append({"path": rel, "status": status,
                      "target_sha256": target_sha,
                      "current_sha256": current_sha})

    predicted = _predicted_published_content(
        conn, slug, target_def, manifest, overrides)
    existing = conn.execute(
        "SELECT 1 FROM role_versions WHERE slug=? AND kind=? AND content_hash=? "
        "AND status != 'deleted' LIMIT 1",
        (slug, PUBLISHED_KIND, predicted)).fetchone()
    retrieval_block = manifest.get("retrieval")
    if isinstance(retrieval_block, dict):
        counts = retrieval_block.get("counts") or {}
        retrieval = {
            "total": int(counts.get("total", 0)),
            "notes": int(counts.get("notes", 0)),
            "lessons": int(counts.get("lessons", 0)),
            "truncated": bool(counts.get("truncated", False)),
        }
    else:
        retrieval = {"will_index_on_publish": True}
    return {
        "role": slug,
        "current": current,
        "target_version": int(version),
        "target_kind": row["kind"],
        "target_source": row["source"],
        "target_created_at": row["created_at"],
        "will_create_published": existing is None,
        "files": files,
        "retrieval": retrieval,
        "tools_snapshot": bool(row["role_tools_json"]),
        "will_capture": row["kind"] == "evolution",
        "charter_changed": (current_def is None
                            or _canonical(current_def) != _canonical(target_def)),
        "manifest_hash": row["space_manifest_hash"],
    }


def restore_config(conn: sqlite3.Connection, slug: str, version: int, *,
                   dry_run: bool = False) -> dict:
    """Restore a config revision (definition + captured strategy files + tools).

    Legacy revisions without a manifest/tools snapshot restore only what they
    captured; the response carries explicit warnings instead of pretending a
    full restore.
    """
    row = conn.execute(
        "SELECT * FROM role_versions WHERE slug=? AND version=?",
        (slug, int(version))).fetchone()
    if row is None:
        raise ValueError(f"version not found: {slug}@{version}")
    if row["kind"] != "config":
        raise ValueError("only config revisions can be restored here; "
                         "evolution versions use switch")
    if row["status"] == "deleted":
        raise ValueError("version is deleted")
    warnings: list[str] = []
    files: list[str] = []
    manifest = None
    if row["space_manifest_path"]:
        try:
            manifest = get_manifest(conn, slug, int(version))
        except (OSError, ValueError) as exc:
            raise ValueError(f"manifest unreadable: {exc}") from exc
        checked = verify_version(conn, slug, int(version))
        if not checked.get("ok"):
            raise ValueError(f"version is corrupt: {checked.get('reason')}")
        files = [item["path"] for item in manifest.get("files", [])]
    else:
        warnings.append("legacy revision: only definition_json is restorable")
    tools = jloads(row["role_tools_json"], None) if row["role_tools_json"] else None
    if tools is None:
        warnings.append("no role_tools snapshot: tools/catalog left unchanged")
    if dry_run:
        return {"role": slug, "version": int(version), "dry_run": True,
                "restored_files": files, "tools_restored": tools is not None,
                "warnings": warnings}
    home = role_home(slug)
    cas = cas_dir(slug)
    for item in (manifest or {}).get("files", []):
        data = _read_blob(cas, item)
        _write_role_file(home, item["path"], data)
    definition = jloads(row["definition_json"], {})
    conn.execute(
        "UPDATE roles SET display_name=?, definition_json=?, updated_at=? "
        "WHERE slug=?",
        (row["display_name"], row["definition_json"], now_iso(), slug))
    if "avatar" in definition:
        conn.execute("UPDATE roles SET avatar=? WHERE slug=?",
                     (definition.get("avatar"), slug))
    if isinstance(tools, dict):
        now = now_iso()
        conn.execute(
            "INSERT INTO role_tools (role_slug, preset, max_tool_tokens, "
            "allowlist_json, skills_json, mcp_json, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(role_slug) DO UPDATE SET "
            "preset=excluded.preset, max_tool_tokens=excluded.max_tool_tokens, "
            "allowlist_json=excluded.allowlist_json, "
            "skills_json=excluded.skills_json, mcp_json=excluded.mcp_json, "
            "updated_at=excluded.updated_at",
            (slug, tools.get("preset"), tools.get("max_tool_tokens"),
             tools.get("allowlist_json") or "[]", tools.get("skills_json") or "[]",
             tools.get("mcp_json") or "[]", tools.get("created_at") or now, now))
    from . import ledger
    ledger.emit(
        conn, "role.config_restored", actor_type="human", actor="human",
        payload={"role": slug, "version": int(version),
                 "restored_files": files,
                 "tools_restored": isinstance(tools, dict),
                 "warnings": warnings},
        source="role_config_restore",
        source_id=_stable_event_id(f"restore-config|{slug}|{version}|{now_iso()}"))
    conn.commit()
    return {"role": slug, "version": int(version), "dry_run": False,
            "restored_files": files, "tools_restored": isinstance(tools, dict),
            "warnings": warnings}


def _stable_event_id(text: str) -> int:
    return int.from_bytes(hashlib.sha1(text.encode("utf-8")).digest()[:8],
                          "big", signed=True)


def working_set(conn: sqlite3.Connection, slug: str) -> dict:
    """Unversioned RSI knowledge deltas on top of the active evolution baseline.

    Daily harvest writes origin=rsi cards/playbooks; they are not part of the
    active manifest until the next promotion snapshots them. Runs record this
    hash so evaluation can separate version effect from working-set effect.
    """
    active = conn.execute(
        "SELECT version, space_manifest_path FROM role_versions "
        "WHERE slug=? AND kind='evolution' AND status='active' "
        "ORDER BY version DESC LIMIT 1", (slug,)).fetchone()
    base_version = int(active["version"]) if active else None
    manifest_cards: set[str] = set()
    if active and active["space_manifest_path"]:
        try:
            manifest = json.loads(
                Path(active["space_manifest_path"]).read_text(encoding="utf-8"))
            manifest_cards = {c["path"] for c in manifest.get("knowledge_cards", [])}
        except (OSError, json.JSONDecodeError):
            manifest_cards = set()
    cards = []
    home = role_home(slug)
    for rel in sorted(_current_cards(slug) - manifest_cards):
        note = _note_row(conn, slug, rel)
        if note is None or note["origin"] != "rsi":
            continue
        path = home / rel
        if not path.is_file():
            continue
        cards.append({
            "path": rel,
            "sha256": _sha256_bytes(path.read_bytes()),
            "human_modified": note["last_modified_by"] == "human",
        })
    payload = {
        "base_version": base_version,
        "cards": cards,
        "count": len(cards),
    }
    payload["hash"] = "sha256:" + _sha256_text(_canonical(payload))
    return payload


def actual_performance(conn: sqlite3.Connection, slug: str, version: int) -> dict:
    """Backward-compatible seam over the shared performance ledger."""
    from . import role_performance
    return role_performance.performance(conn, slug, version=version)


def list_versions_page(conn: sqlite3.Connection, slug: str, *,
                       kind: str | None = None, status: str | None = None,
                       source: str | None = None, limit: int = 50,
                       offset: int = 0, include_deleted: bool = False) -> dict:
    clauses = ["slug=?"]
    params: list[object] = [slug]
    if kind:
        clauses.append("kind=?")
        params.append(kind)
    if status:
        clauses.append("status=?")
        params.append(status)
    if source:
        clauses.append("source=?")
        params.append(source)
    if not include_deleted:
        clauses.append("status != 'deleted'")
    where = " AND ".join(clauses)
    total = int(conn.execute(
        f"SELECT COUNT(*) FROM role_versions WHERE {where}", params).fetchone()[0])
    rows = conn.execute(
        f"SELECT * FROM role_versions WHERE {where} ORDER BY version DESC "
        f"LIMIT ? OFFSET ?",
        (*params, max(1, min(int(limit), 200)), max(0, int(offset)))).fetchall()
    items = []
    for row in rows:
        item = _row_dict(row)
        item["eval"] = None
        if row["eval_run_id"]:
            ev = conn.execute(
                "SELECT verdict, held_in_json, held_out_json FROM eval_runs WHERE id=?",
                (row["eval_run_id"],)).fetchone()
            if ev is not None:
                item["eval"] = {"verdict": ev["verdict"],
                                "run_id": row["eval_run_id"]}
        items.append(item)
    return {"items": items, "total": total, "limit": int(limit),
            "offset": int(offset)}


def ensure_baseline(conn: sqlite3.Connection, slug: str) -> dict:
    """Create the first active evolution baseline from the current role space."""
    row = conn.execute(
        "SELECT version FROM role_versions WHERE slug=? AND kind='evolution' "
        "AND status='active' ORDER BY version DESC LIMIT 1", (slug,)).fetchone()
    if row is not None:
        found = conn.execute(
            "SELECT * FROM role_versions WHERE slug=? AND version=?",
            (slug, row["version"])).fetchone()
        result = _row_dict(found)
        result["created"] = False
        return result
    if _role_row(conn, slug) is None:
        raise ValueError(f"role not found: {slug}")
    version = snapshot(
        conn, slug, kind="evolution", source="baseline", status="active",
        note="baseline: current role space", force=True)
    version["created"] = bool(version.get("created", True))
    return version


def version_summary(conn: sqlite3.Connection, slug: str) -> dict:
    kinds: dict[str, int] = {}
    statuses: dict[str, int] = {}
    sources: dict[str, int] = {}
    # Soft-deleted revisions remain auditable but must not inflate user counts.
    for row in conn.execute(
            "SELECT kind, status, source FROM role_versions WHERE slug=? "
            "AND status != 'deleted'", (slug,)).fetchall():
        kinds[row["kind"]] = kinds.get(row["kind"], 0) + 1
        statuses[row["status"]] = statuses.get(row["status"], 0) + 1
        sources[row["source"]] = sources.get(row["source"], 0) + 1
    deleted = int(conn.execute(
        "SELECT COUNT(*) FROM role_versions WHERE slug=? AND status='deleted'",
        (slug,)).fetchone()[0])
    active = conn.execute(
        "SELECT version FROM role_versions WHERE slug=? AND kind='evolution' "
        "AND status='active' ORDER BY version DESC LIMIT 1", (slug,)).fetchone()
    pointer = _publish_pointer(conn, slug)
    published = None if pointer is None else {
        "version": int(pointer["version"]),
        "manifest_digest": pointer["manifest_digest"],
        "published_at": pointer["published_at"],
        "published_by": pointer["published_by"],
    }
    draft_row = conn.execute(
        "SELECT version, source, created_at, content_hash FROM role_versions "
        "WHERE slug=? AND kind='config' AND status != 'deleted' "
        "ORDER BY version DESC LIMIT 1", (slug,)).fetchone()
    draft = None if draft_row is None else {
        "version": int(draft_row["version"]),
        "source": draft_row["source"],
        "created_at": draft_row["created_at"],
        "content_hash": draft_row["content_hash"],
    }
    return {
        "role": slug,
        "active_evolution": int(active["version"]) if active else None,
        "published": published,
        "draft": draft,
        "counts": {"kind": kinds, "status": statuses, "source": sources,
                   "deleted": deleted},
    }


def version_duplicates(conn: sqlite3.Connection, slug: str, *,
                       kind: str | None = None) -> dict:
    clauses = ["slug=?", "content_hash IS NOT NULL", "status != 'deleted'"]
    params: list[object] = [slug]
    if kind:
        clauses.append("kind=?")
        params.append(kind)
    rows = conn.execute(
        "SELECT version, kind, content_hash, status, created_at FROM role_versions "
        "WHERE " + " AND ".join(clauses) + " ORDER BY version", params).fetchall()
    groups: dict[str, list] = {}
    for row in rows:
        groups.setdefault(row["content_hash"], []).append(dict(row))
    dup = [{"content_hash": k, "versions": v} for k, v in groups.items()
           if len(v) > 1]
    return {"role": slug, "groups": dup, "count": len(dup)}


def dedupe_config_versions(conn: sqlite3.Connection, slug: str, *,
                           dry_run: bool = True) -> dict:
    """Soft-delete older config revisions sharing the same content hash.

    Keeps the newest row of each duplicate group (the current manual config)
    and defers to purge_versions' active/baseline/reference protections.
    """
    duplicates = version_duplicates(conn, slug, kind="config")
    stale: list[int] = []
    kept: list[int] = []
    for group in duplicates["groups"]:
        versions = sorted((int(v["version"]) for v in group["versions"]),
                          reverse=True)
        if not versions:
            continue
        kept.append(versions[0])
        stale.extend(versions[1:])
    result = purge_versions(conn, slug, stale, dry_run=dry_run)
    result.update({"kept": kept, "duplicate_groups": duplicates["count"],
                   "candidates": len(stale)})
    return result


def purge_versions(conn: sqlite3.Connection, slug: str, versions: list[int], *,
                   dry_run: bool = False) -> dict:
    deleted: list[int] = []
    skipped: list[dict] = []
    # v1.86: a direct purge must honor the same protection set as GC — the
    # pointer's bound rollback target, in-flight workflow maps and non-terminal
    # pinned runs — not only the current publish pointer.
    protected = _protected_snapshot_versions(conn, slug)
    for version in versions:
        row = conn.execute(
            "SELECT * FROM role_versions WHERE slug=? AND version=?",
            (slug, int(version))).fetchone()
        if row is None:
            skipped.append({"version": int(version), "reason": "not_found"})
            continue
        if row["status"] == "active":
            skipped.append({"version": int(version), "reason": "active"})
            continue
        pointer = _publish_pointer(conn, slug)
        if pointer is not None and int(pointer["version"]) == int(version):
            # The publish pointer is an execution fact; deleting its snapshot
            # would leave a dangling reference for new workflows.
            skipped.append({"version": int(version), "reason": "published"})
            continue
        if row["kind"] == "evolution" and row["source"] == "baseline":
            skipped.append({"version": int(version), "reason": "baseline"})
            continue
        if row["status"] == "deleted":
            skipped.append({"version": int(version), "reason": "already_deleted"})
            continue
        referenced = conn.execute(
            "SELECT 1 FROM proposals WHERE role_slug=? AND base_version=? "
            "AND status IN ('draft','queued','evaluating','pending') LIMIT 1",
            (slug, int(version))).fetchone()
        if referenced is not None:
            skipped.append({"version": int(version), "reason": "referenced_by_candidate"})
            continue
        running_eval = conn.execute(
            "SELECT 1 FROM eval_runs WHERE role_slug=? AND "
            "(candidate_version=? OR baseline_version=?) "
            "AND status IN ('queued','running') LIMIT 1",
            (slug, int(version), int(version))).fetchone()
        if running_eval is not None:
            skipped.append({"version": int(version), "reason": "referenced_by_eval"})
            continue
        if int(version) in protected:
            # Bound rollback target, in-flight workflow map entry, or a
            # non-terminal pinned run still needs this snapshot.
            skipped.append({"version": int(version), "reason": "protected"})
            continue
        if dry_run:
            deleted.append(int(version))
            continue
        conn.execute(
            "UPDATE role_versions SET status='deleted', deleted_at=? "
            "WHERE slug=? AND version=?", (now_iso(), slug, int(version)))
        # #345: the retrieval index belongs to the manifest; drop it with it.
        conn.execute(
            "DELETE FROM role_snapshot_knowledge WHERE role_slug=? AND "
            "snapshot_version=?", (slug, int(version)))
        vdir = version_dir(slug, int(version))
        if vdir.is_dir():
            shutil.rmtree(vdir, ignore_errors=True)
        from . import ledger
        ledger.emit(
            conn, "role_version.purged", actor_type="human", actor="human",
            payload={"role": slug, "version": int(version),
                     "source": row["source"]})
        deleted.append(int(version))
    conn.commit()
    return {"role": slug, "dry_run": dry_run, "deleted": deleted,
            "skipped": skipped}


def _published_snapshot_rows(conn: sqlite3.Connection, slug: str):
    """Immutable published manifests eligible for GC (newest version last)."""
    return conn.execute(
        "SELECT version, created_at FROM role_versions "
        "WHERE slug=? AND kind=? AND status != 'deleted' "
        "AND space_manifest_path IS NOT NULL ORDER BY version",
        (slug, PUBLISHED_KIND)).fetchall()


def _protected_snapshot_versions(conn: sqlite3.Connection,
                                 slug: str) -> set[int]:
    """Versions a run/workflow/operator still needs (#344 protection set).

    Protected references are the publish pointer and its publish-time bound
    rollback target, every in-flight workflow's fixed ``role -> snapshot``
    entry, non-terminal runs pinned to a snapshot, and every evaluation
    reference (``eval_runs`` and candidate/approval ``proposals``). ``unpinned``
    diagnostic rows carry a NULL version, so they contribute no protection and
    are never deleted here. Role-execution evaluation evidence is deliberately
    not a decision input for this surface (REE-BOUNDARY).
    """
    protected: set[int] = set()
    pointer = _publish_pointer(conn, slug)
    if pointer is not None:
        protected.add(int(pointer["version"]))
        if pointer.get("rollback_version") is not None:
            protected.add(int(pointer["rollback_version"]))

    terminal = run_status.TERMINAL_RUN_STATUSES
    terminal_sql = run_status.sql_list(terminal)
    from .workflow_state import TERMINAL_WORKFLOW_STATUSES
    # In-flight workflows keep the map fixed at creation; their entries are the
    # execution fact for every later step/retry/handoff.
    for row in conn.execute(
            "SELECT role_snapshot_map FROM workflows WHERE status NOT IN "
            f"({run_status.sql_list(TERMINAL_WORKFLOW_STATUSES)})").fetchall():
        raw = row["role_snapshot_map"]
        if not raw:
            continue
        try:
            snapshot_map = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if not isinstance(snapshot_map, dict):
            continue
        entry = snapshot_map.get(slug)
        if isinstance(entry, dict) and entry.get("version") is not None:
            protected.add(int(entry["version"]))

    # Non-terminal runs pinned to a snapshot (workflow or standalone).
    for row in conn.execute(
            "SELECT role_snapshot_version FROM runs WHERE role_slug=? "
            "AND role_snapshot_version IS NOT NULL AND status NOT IN "
            f"({terminal_sql})", (slug,)).fetchall():
        protected.add(int(row["role_snapshot_version"]))

    # Evaluations bind the baseline/candidate versions they compared.
    for row in conn.execute(
            "SELECT baseline_version, candidate_version FROM eval_runs "
            "WHERE role_slug=?", (slug,)).fetchall():
        for key in ("baseline_version", "candidate_version"):
            if row[key] is not None:
                protected.add(int(row[key]))
    for row in conn.execute(
            "SELECT base_version, applied_version FROM proposals "
            "WHERE role_slug=?", (slug,)).fetchall():
        for key in ("base_version", "applied_version"):
            if row[key] is not None:
                protected.add(int(row[key]))
    return protected


def _retained_snapshot_versions(rows, retention_days: int) -> set[int]:
    """Version ids inside the retention window (never GC'd)."""
    from datetime import timedelta
    cutoff = now_utc() - timedelta(days=max(0, int(retention_days)))
    retained: set[int] = set()
    for row in rows:
        created = parse_utc(row["created_at"])
        if created is not None and created >= cutoff:
            retained.add(int(row["version"]))
    return retained


def _unpinned_diagnostic_counts(conn: sqlite3.Connection, slug: str) -> dict:
    """Diagnostic rows kept by GC: they carry no snapshot reference."""
    runs = int(conn.execute(
        "SELECT COUNT(*) FROM runs WHERE role_slug=? "
        "AND role_snapshot_status=?", (slug, SNAPSHOT_UNPINNED)).fetchone()[0])
    return {"runs": runs}


def collect_garbage(conn: sqlite3.Connection, slug: str, *,
                    retention_days: int | None = None,
                    limit: int | None = None,
                    dry_run: bool = False,
                    actor: str = "human") -> dict:
    """Reclaim unpublished-reference manifests only (#344).

    The candidate set is the Role's immutable published manifests; a candidate
    is deleted only when no publish pointer, bound rollback target, in-flight
    workflow map, non-terminal run, evaluation reference, or retention window
    protects it. Deletion reuses :func:`purge_versions` so the version row is
    soft-deleted and its manifest directory removed. ``limit`` bounds how many
    manifests one invocation may delete; the result reports counts and whether
    work remains. A dry run never mutates storage or emits the audit record.

    This is an explicit operator operation. Nothing calls it automatically:
    destructive GC must be requested, never scheduled implicitly.
    """
    if _role_row(conn, slug) is None:
        raise ValueError(f"role not found: {slug}")
    days = max(0, int(retention_days if retention_days is not None
                      else config.ROLE_SNAPSHOT_GC_RETENTION_DAYS))
    bounded = None if limit is None else max(0, int(limit))

    rows = _published_snapshot_rows(conn, slug)
    versions = [int(row["version"]) for row in rows]
    protected = _protected_snapshot_versions(conn, slug) & set(versions)
    retained = _retained_snapshot_versions(rows, days) & set(versions)
    candidates = [v for v in versions
                  if v not in protected and v not in retained]
    attempted = candidates if bounded is None else candidates[:bounded]
    remaining = len(candidates) - len(attempted)

    if dry_run:
        deleted = list(attempted)
        skipped: list[dict] = []
    else:
        purged = purge_versions(conn, slug, attempted, dry_run=False)
        deleted = purged["deleted"]
        skipped = purged["skipped"]

    counts = {
        "scanned": len(versions),
        "candidates": len(candidates),
        "attempted": len(attempted),
        "deleted": len(deleted),
        "protected": len(protected),
        "retained": len(retained),
        "remaining": remaining,
    }
    result = {
        "role": slug,
        "dry_run": dry_run,
        "retention_days": days,
        "limit": bounded,
        "deleted": deleted,
        "skipped": skipped,
        "counts": counts,
        "truncated": remaining > 0,
        "retained_unpinned": _unpinned_diagnostic_counts(conn, slug),
    }
    if not dry_run:
        from . import ledger
        ledger.emit_audit(
            conn, role_slug=slug, task_id=None, action="role.snapshot_gc",
            payload={"role": slug, "actor": actor,
                     "retention_days": days, "limit": bounded,
                     "deleted": deleted, "skipped": skipped,
                     "counts": counts,
                     "retained_unpinned": result["retained_unpinned"]})
        conn.commit()
    return result


