"""Evidence seam: validate submitted references and autofill from run artifacts.

A reference has the shape ``{kind: file|artifact|job|url, ref, sha256?, summary?}``.
``resolve`` checks that each reference is accessible from the current task's
sources (run worktree, sandbox job artifacts, explicit deliverables, or existing
packet evidence). URLs are format-checked only -- nothing is fetched.

``autofill`` derives candidate references from exactly those same sources so an
agent that already produced artifacts is not blocked on a formatting technicality.
It never invents external URLs.
"""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from .. import config
from ..util import jloads, now_iso
from . import decision_packet

REF_KINDS = ("file", "artifact", "job", "url")
LEGACY_KINDS = ("test", "command", "note")
_ACCEPTED_KINDS = frozenset((*REF_KINDS, *LEGACY_KINDS))
MAX_ITEMS = 50
MAX_REF = 1000
MAX_HASH_BYTES = 5 * 1024 * 1024
_WORKTREE_SCAN_DIRS = ("evidence", "reports", "artifacts", "output")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$", re.IGNORECASE)


class EvidenceResolutionError(ValueError):
    """Structured, agent-actionable evidence failure.

    Carries a stable ``code`` plus the offending ``ref`` so callers can build a
    conflict/HTTP response without this module depending on either.
    """

    def __init__(self, code: str, message: str, *, ref: str | None = None,
                 kind: str | None = None,
                 suggestions: list[str] | None = None) -> None:
        self.code = str(code)
        self.message = str(message)
        self.ref = ref
        self.kind = kind
        self.suggestions = list(suggestions or [])
        super().__init__(f"{self.code}: {self.message}")

    def as_dict(self) -> dict:
        payload: dict = {"code": self.code, "message": self.message}
        if self.ref is not None:
            payload["ref"] = self.ref
        if self.kind is not None:
            payload["kind"] = self.kind
        if self.suggestions:
            payload["suggestions"] = list(self.suggestions)
        return payload


@dataclass
class ResolvedEvidence:
    """Validated evidence entries in packet-compatible shape."""

    entries: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.entries)

    def __iter__(self):
        return iter(self.entries)

    def __len__(self) -> int:
        return len(self.entries)

    def as_entries(self) -> list[dict]:
        return [dict(entry) for entry in self.entries]


# ---- reference parsing ---------------------------------------------------


def _raw_items(refs) -> list:
    if refs is None:
        return []
    if isinstance(refs, (str, dict)):
        refs = [refs]
    if not isinstance(refs, list):
        raise EvidenceResolutionError(
            "evidence_not_a_list", "evidence must be a list of references")
    if len(refs) > MAX_ITEMS:
        raise EvidenceResolutionError(
            "evidence_too_many", f"too many evidence items (max {MAX_ITEMS})")
    return refs


def _parse_item(raw, index: int) -> dict:
    if isinstance(raw, str):
        raw = {"kind": "note", "ref": raw}
    if not isinstance(raw, dict):
        raise EvidenceResolutionError(
            "evidence_invalid_item", "evidence item must be an object or string")
    kind = str(raw.get("kind") or "note").strip().lower()
    if kind not in _ACCEPTED_KINDS:
        raise EvidenceResolutionError(
            "evidence_invalid_kind",
            f"invalid evidence kind: {kind}; expected one of "
            f"{', '.join(REF_KINDS)}",
            kind=kind)
    ref = str(raw.get("ref") or raw.get("path") or raw.get("url")
              or raw.get("job_id") or "").strip()
    if not ref:
        raise EvidenceResolutionError(
            "evidence_missing_ref", "evidence item requires ref/path", kind=kind)
    if len(ref) > MAX_REF:
        raise EvidenceResolutionError(
            "evidence_ref_too_long", "evidence ref is too long", ref=ref,
            kind=kind)
    return {"index": index, "kind": kind, "ref": ref, "raw": raw}


def _provided_sha(raw: dict) -> str | None:
    digest = raw.get("sha256") or raw.get("digest")
    if digest in (None, ""):
        return None
    value = str(digest).strip().lower()
    if value.startswith("sha256:"):
        value = value[len("sha256:"):]
    if not _SHA256_RE.match(value):
        raise EvidenceResolutionError(
            "evidence_sha256_invalid",
            "sha256 must be a 64-char hex digest",
            ref=str(raw.get("ref") or raw.get("path") or ""),
            kind=str(raw.get("kind") or ""))
    return value


def _captured(raw: dict) -> tuple[str, bool]:
    now = datetime.now(timezone.utc)
    supplied = raw.get("captured_at")
    captured = now
    if supplied:
        try:
            captured = datetime.fromisoformat(str(supplied))
            if captured.tzinfo is None:
                captured = captured.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            captured = now
    captured_iso = captured.isoformat()
    fresh = decision_packet.captured_is_fresh(
        captured_iso, marked_fresh=raw.get("fresh", True), now=now)
    return captured_iso, fresh


def _entry(item: dict, *, digest: str | None,
           source: str) -> dict:
    raw = item["raw"]
    captured_at, fresh = _captured(raw)
    summary = raw.get("summary")
    label = str(summary or raw.get("label") or raw.get("title")
                or item["ref"])
    extra = {"sha256": digest, "source": source}
    if summary:
        extra["summary"] = str(summary)[:240]
    for key in ("requirement_id", "requirement_ids"):
        value = raw.get(key)
        if value not in (None, "", []):
            extra[key] = value
    return decision_packet.build_entry(
        entry_id=str(raw.get("id") or f"ev_{item['index'] + 1}"),
        kind=item["kind"],
        ref=item["ref"],
        label=label,
        label_limit=240,
        digest=digest,
        captured_at=captured_at,
        fresh=fresh,
        extra=extra,
    )


# ---- path helpers --------------------------------------------------------


def _safe_relpath(ref: str) -> Path | None:
    path = Path(ref)
    if path.is_absolute():
        raise EvidenceResolutionError(
            "evidence_unsafe_path",
            f"absolute evidence paths are not allowed: {ref}", ref=ref)
    if any(part == ".." for part in path.parts):
        raise EvidenceResolutionError(
            "evidence_unsafe_path", f"unsafe evidence path: {ref}", ref=ref)
    return path


def _task_repo_roots(conn: sqlite3.Connection, task_id: str) -> list[Path]:
    """Repos/knowledge bindings that belong to this task.

    Only ``status='applied'`` bindings count. A ``local`` binding is a path
    inside the task workspace; a ``shared`` binding is the registered knowledge
    repo directory. Nothing global (``REPOS_DIR``/``AGENTS_DIR``) is scanned:
    another task's files are never evidence for this task.
    """
    try:
        rows = conn.execute(
            "SELECT repo, repo_id, scope, path FROM task_knowledge_repos "
            "WHERE task_id=? AND status='applied'", (str(task_id),)).fetchall()
    except sqlite3.OperationalError:
        return []
    roots: list[Path] = []
    for row in rows:
        if str(row["scope"] or "shared") == "local":
            if not row["path"]:
                continue
            try:
                from . import task_workspace
                workspace = task_workspace.path_for(task_id).resolve()
                candidate = Path(str(row["path"])).resolve()
                candidate.relative_to(workspace)
            except (ValueError, OSError):
                continue
            roots.append(candidate)
            continue
        try:
            from . import repo_knowledge, repo_catalog
            repo_id = row["repo_id"] or repo_catalog.repo_key(row["repo"])
            root = repo_knowledge.repo_dir(str(repo_id))
        except (ValueError, OSError):
            continue
        if root.is_dir():
            roots.append(root)
    return roots


def _file_roots(conn: sqlite3.Connection, task_id: str,
                run_id: str | None) -> list[Path]:
    roots: list[Path] = []
    if run_id:
        row = conn.execute(
            "SELECT worktree_path FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is not None and row["worktree_path"]:
            roots.append(Path(row["worktree_path"]))
    try:
        from . import task_workspace
        workspace = task_workspace.path_for(task_id)
        roots.extend([workspace / "work", workspace])
    except (ValueError, OSError):
        pass
    roots.extend(_task_repo_roots(conn, task_id))
    return roots


def _find_file(roots: list[Path], rel: Path) -> Path | None:
    for root in roots:
        try:
            root_resolved = root.resolve()
            candidate = (root / rel).resolve()
        except OSError:
            continue
        try:
            candidate.relative_to(root_resolved)
        except ValueError:
            continue
        if candidate.is_file():
            return candidate
    return None


def _file_digest(path: Path) -> str | None:
    try:
        if path.stat().st_size > MAX_HASH_BYTES:
            return None
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(65536), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def _check_digest(expected: str | None, actual: str | None,
                  *, item: dict) -> None:
    if expected is None:
        return
    if actual is None:
        raise EvidenceResolutionError(
            "evidence_sha256_unavailable",
            "cannot verify sha256 for this evidence source",
            ref=item["ref"], kind=item["kind"])
    if expected != actual.lower():
        raise EvidenceResolutionError(
            "evidence_sha256_mismatch",
            f"sha256 mismatch for {item['ref']}: expected {expected}, "
            f"got {actual.lower()}",
            ref=item["ref"], kind=item["kind"])


def _packet_match(conn: sqlite3.Connection, task_id: str, kind: str,
                  ref: str) -> dict | None:
    rows = conn.execute(
        "SELECT evidence_json FROM gate_packets WHERE task_id=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 20", (task_id,)).fetchall()
    for row in rows:
        for entry in jloads(row["evidence_json"] or "[]", []):
            if not isinstance(entry, dict):
                continue
            if str(entry.get("kind") or "") != kind:
                continue
            if str(entry.get("ref") or entry.get("path") or "") != ref:
                continue
            return entry
    return None


def _packet_digest(entry: dict) -> str | None:
    value = entry.get("digest") or entry.get("sha256")
    if not value:
        return None
    value = str(value).strip().lower()
    if value.startswith("sha256:"):
        value = value[len("sha256:"):]
    return value or None


# ---- per-kind resolution -------------------------------------------------


def _resolve_file(conn: sqlite3.Connection, task_id: str, run_id: str | None,
                  item: dict) -> dict:
    rel = _safe_relpath(item["ref"])
    expected = _provided_sha(item["raw"])
    path = _find_file(_file_roots(conn, task_id, run_id), rel)
    if path is not None:
        digest = _file_digest(path)
        _check_digest(expected, digest, item=item)
        return _entry(item, digest=digest, source="file")
    packet = _packet_match(conn, task_id, "file", item["ref"])
    if packet is not None:
        digest = _packet_digest(packet)
        _check_digest(expected, digest, item=item)
        return _entry(item, digest=digest, source="packet_evidence")
    raise EvidenceResolutionError(
        "evidence_not_found",
        f"file evidence {item['ref']} was not found in the run worktree, "
        "task workspace, task-bound repos, or existing packet evidence",
        ref=item["ref"], kind="file")


def _resolve_artifact(conn: sqlite3.Connection, task_id: str,
                      run_id: str | None, item: dict) -> dict:
    _safe_relpath(item["ref"])  # artifact refs still must be safe/relative
    expected = _provided_sha(item["raw"])
    row = conn.execute(
        "SELECT ref, digest FROM task_deliverables WHERE task_id=? "
        "AND kind IN ('artifact','file') AND ref=? "
        "ORDER BY created_at DESC LIMIT 1", (task_id, item["ref"])).fetchone()
    if row is not None:
        digest = _packet_digest({"digest": row["digest"]})
        _check_digest(expected, digest, item=item)
        return _entry(item, digest=digest, source="deliverable")
    rows = conn.execute(
        "SELECT s.artifact_json FROM workflow_steps s "
        "JOIN workflows w ON w.id=s.workflow_id WHERE w.task_id=?", (task_id,)
    ).fetchall()
    for artifact_row in rows:
        spec = jloads(artifact_row["artifact_json"] or "{}", {})
        for artifact in spec.get("files") or []:
            if not isinstance(artifact, dict):
                continue
            if str(artifact.get("path") or "") != item["ref"]:
                continue
            digest = _packet_digest({"digest": artifact.get("sha256")})
            _check_digest(expected, digest, item=item)
            return _entry(item, digest=digest, source="artifact_spec")
    path = _find_file(_file_roots(conn, task_id, run_id),
                      Path(item["ref"]))
    if path is not None:
        digest = _file_digest(path)
        _check_digest(expected, digest, item=item)
        return _entry(item, digest=digest, source="file")
    packet = _packet_match(conn, task_id, "artifact", item["ref"])
    if packet is not None:
        digest = _packet_digest(packet)
        _check_digest(expected, digest, item=item)
        return _entry(item, digest=digest, source="packet_evidence")
    raise EvidenceResolutionError(
        "evidence_artifact_not_found",
        f"artifact evidence {item['ref']} was not found in task deliverables, "
        "artifact specs, or existing packet evidence",
        ref=item["ref"], kind="artifact")


def _split_job_ref(ref: str) -> tuple[str, str | None]:
    for separator in ("/", ":"):
        if separator in ref:
            job_id, _, rel_path = ref.partition(separator)
            if job_id and rel_path:
                return job_id, rel_path
    return ref, None


def _resolve_job(conn: sqlite3.Connection, task_id: str, item: dict) -> dict:
    expected = _provided_sha(item["raw"])
    job_id, rel_path = _split_job_ref(item["ref"])
    row = conn.execute(
        "SELECT id, task_id FROM sandbox_jobs WHERE id=? AND task_id=?",
        (job_id, task_id)).fetchone()
    if row is None:
        packet = _packet_match(conn, task_id, "job", item["ref"])
        if packet is not None:
            digest = _packet_digest(packet)
            _check_digest(expected, digest, item=item)
            return _entry(item, digest=digest, source="packet_evidence")
        raise EvidenceResolutionError(
            "evidence_job_not_found",
            f"sandbox job {job_id} does not belong to task {task_id}",
            ref=item["ref"], kind="job")
    if rel_path is None:
        if expected is not None:
            raise EvidenceResolutionError(
                "evidence_sha256_not_supported",
                "sha256 verification requires a job artifact path "
                "(<job_id>/<rel_path>)",
                ref=item["ref"], kind="job")
        return _entry(item, digest=None, source="sandbox_job")
    artifact = conn.execute(
        "SELECT sha256 FROM sandbox_job_artifacts WHERE job_id=? AND rel_path=? "
        "AND (removed_at IS NULL OR removed_at='')",
        (job_id, rel_path)).fetchone()
    if artifact is None:
        raise EvidenceResolutionError(
            "evidence_artifact_not_found",
            f"sandbox job {job_id} has no artifact {rel_path}",
            ref=item["ref"], kind="job")
    digest = _packet_digest({"digest": artifact["sha256"]})
    _check_digest(expected, digest, item=item)
    return _entry(item, digest=digest, source="sandbox_job")


def _valid_url(ref: str) -> bool:
    if any(ch.isspace() for ch in ref):
        return False
    try:
        parts = urlsplit(ref)
    except ValueError:
        return False
    return parts.scheme.lower() in ("http", "https") and bool(parts.netloc)


def _resolve_url(item: dict) -> dict:
    if _provided_sha(item["raw"]) is not None:
        raise EvidenceResolutionError(
            "evidence_sha256_not_supported",
            "sha256 is not checked for URL evidence", ref=item["ref"],
            kind="url")
    if not _valid_url(item["ref"]):
        raise EvidenceResolutionError(
            "evidence_url_invalid",
            f"URL evidence must be http(s): {item['ref']}",
            ref=item["ref"], kind="url")
    return _entry(item, digest=None, source="url")


_PATH_LIKE_RE = re.compile(r"^[^\s]+/[^\s]+$")


def _legacy_path_like(ref: str) -> bool:
    """A legacy ref is a path only when it looks like a relative path.

    ``test``/``command``/``note`` values are usually free text (``pytest -q``)
    and stay valid as text. Anything with a ``/`` and no whitespace must be a
    file inside a task-owned root; that keeps the trust boundary honest
    without rejecting existing textual evidence.
    """
    return bool(_PATH_LIKE_RE.match(ref)) and not ref.startswith("/")


def _resolve_legacy(conn: sqlite3.Connection, task_id: str,
                    run_id: str | None, item: dict) -> dict:
    expected = _provided_sha(item["raw"])
    if _legacy_path_like(item["ref"]):
        rel = _safe_relpath(item["ref"])
        path = _find_file(_file_roots(conn, task_id, run_id), rel)
        if path is None:
            raise EvidenceResolutionError(
                "evidence_not_found",
                f"legacy evidence {item['ref']} is not a file in a task-owned root",
                ref=item["ref"], kind=item["kind"])
        digest = _file_digest(path)
        _check_digest(expected, digest, item=item)
        return _entry(item, digest=digest, source="legacy_file")
    if expected is not None:
        raise EvidenceResolutionError(
            "evidence_sha256_unavailable",
            "cannot verify sha256 for textual legacy evidence; point the ref "
            "at a task-owned file or drop the digest",
            ref=item["ref"], kind=item["kind"])
    return _entry(item, digest=None, source="legacy")


# ---- public seam ---------------------------------------------------------


def resolve(conn: sqlite3.Connection, refs, *, task_id: str,
            run_id: str | None = None) -> ResolvedEvidence:
    """Validate every reference and return resolved evidence entries.

    Raises :class:`EvidenceResolutionError` for the first unusable reference so
    the agent receives one actionable correction rather than a silent drop.
    """
    entries: list[dict] = []
    for index, raw in enumerate(_raw_items(refs)):
        item = _parse_item(raw, index)
        kind = item["kind"]
        if kind == "file":
            entries.append(_resolve_file(conn, task_id, run_id, item))
        elif kind == "artifact":
            entries.append(_resolve_artifact(conn, task_id, run_id, item))
        elif kind == "job":
            entries.append(_resolve_job(conn, task_id, item))
        elif kind == "url":
            entries.append(_resolve_url(item))
        else:
            entries.append(_resolve_legacy(conn, task_id, run_id, item))
    return ResolvedEvidence(entries)


def resolve_best_effort(conn: sqlite3.Connection, refs, *, task_id: str,
                        run_id: str | None = None) -> ResolvedEvidence:
    """Resolve each reference independently, keeping the valid ones.

    Autofill candidates are derived from possibly-stale sources; one stale
    artifact must not hide the other usable evidence.
    """
    entries: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for raw in _raw_items(refs):
        try:
            # Re-use the strict resolver so every kept entry is validated.
            resolved = resolve(conn, [raw], task_id=task_id, run_id=run_id)
        except EvidenceResolutionError:
            continue
        for entry in resolved.entries:
            key = (str(entry.get("kind")), str(entry.get("ref")))
            if key in seen:
                continue
            seen.add(key)
            entries.append(entry)
    return ResolvedEvidence(entries)


# ---- autofill ------------------------------------------------------------


def _append_relevant(root: Path, rel: str,
                     out: list[tuple[str, str | None]]) -> None:
    rel = str(rel or "").strip().replace(os.sep, "/")
    if not rel or rel in (".", ".."):
        return
    if rel.startswith(".git/") or rel == ".git" or rel.startswith(".anvil/"):
        return
    path = root / rel
    try:
        resolved = path.resolve()
        resolved.relative_to(root.resolve())
    except (OSError, ValueError):
        return
    if not resolved.is_file() or resolved.is_symlink():
        return
    out.append((rel, _file_digest(resolved)))


def _git_changed_files(root: Path) -> list[tuple[str, str | None]]:
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain",
             "--untracked-files=all", "-z"],
            capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    out: list[tuple[str, str | None]] = []
    for chunk in proc.stdout.decode("utf-8", "replace").split("\0"):
        if not chunk:
            continue
        # -z status is "XY PATH"; rename/copy may append the old path.
        rel = chunk[3:] if len(chunk) > 3 else ""
        if " -> " in rel:
            rel = rel.split(" -> ")[-1]
        _append_relevant(root, rel, out)
        if len(out) >= MAX_ITEMS:
            break
    return out


def _conventional_files(root: Path) -> list[tuple[str, str | None]]:
    out: list[tuple[str, str | None]] = []
    for dirname in _WORKTREE_SCAN_DIRS:
        base = root / dirname
        if not base.is_dir():
            continue
        try:
            candidates = sorted(base.rglob("*"))
        except OSError:
            continue
        for path in candidates:
            try:
                rel = path.relative_to(root).as_posix()
            except ValueError:
                continue
            _append_relevant(root, rel, out)
            if len(out) >= MAX_ITEMS:
                return out
    return out


def _relevant_worktree_files(root: Path) -> list[tuple[str, str | None]]:
    if (root / ".git").exists():
        changed = _git_changed_files(root)
        if changed:
            return changed
    return _conventional_files(root)


def autofill(conn: sqlite3.Connection, *, task_id: str,
             step_id: str | None = None,
             run_id: str | None = None, run_only: bool = False) -> list[dict]:
    """A contract Loop must opt in explicitly to reusing shared task evidence."""
    if run_only and not run_id:
        return []
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()

    def add(kind: str, ref, sha=None, summary=None) -> None:
        ref = str(ref or "").strip()
        if not ref or len(ref) > MAX_REF or kind not in REF_KINDS:
            return
        if kind == "url" and not _valid_url(ref):
            return
        key = (kind, ref.replace(os.sep, "/"))
        if key in seen:
            return
        seen.add(key)
        item: dict = {"kind": kind, "ref": ref}
        digest = str(sha).strip().lower() if sha else None
        if digest and _SHA256_RE.match(digest):
            item["sha256"] = digest
        if summary:
            item["summary"] = str(summary)[:240]
        out.append(item)

    # 1. Run worktree (or the task workspace when no run is bound).
    worktree: Path | None = None
    if run_id:
        row = conn.execute(
            "SELECT worktree_path, task_id, step_id FROM runs WHERE id=?", (run_id,)).fetchone()
        if run_only and (not row or row["task_id"] != task_id or row["step_id"] != step_id):
            return []
        if row is not None and row["worktree_path"]:
            worktree = Path(row["worktree_path"])
    if worktree is None and not run_only:
        try:
            from . import task_workspace
            workspace = task_workspace.path_for(task_id)
            worktree = workspace / "work" if (workspace / "work").is_dir() \
                else workspace
        except (ValueError, OSError):
            worktree = None
    if worktree is not None and worktree.is_dir():
        for rel, digest in _relevant_worktree_files(worktree):
            add("file", rel, digest, summary=f"run worktree: {rel}")

    # 2. Sandbox job artifacts.
    sql = (
        "SELECT j.id AS job_id, a.rel_path, a.sha256 FROM sandbox_jobs j "
        "JOIN sandbox_job_artifacts a ON a.job_id=j.id "
        "WHERE j.task_id=? AND (a.removed_at IS NULL OR a.removed_at='')")
    params: list = [task_id]
    if run_id:
        sql += " AND j.run_id=?" if run_only else " AND (j.run_id=? OR j.run_id IS NULL)"
        params.append(run_id)
    sql += " ORDER BY j.created_at DESC, j.id DESC, a.rel_path LIMIT ?"
    params.append(MAX_ITEMS)
    for row in conn.execute(sql, params).fetchall():
        rel = str(row["rel_path"])
        add("job", f"{row['job_id']}/{rel}", row["sha256"],
            summary=f"sandbox job {row['job_id']}")

    if run_only:
        return out[:MAX_ITEMS]

    # 3. Explicit task deliverables and artifact specs.
    for row in conn.execute(
            "SELECT kind, ref, digest, title FROM task_deliverables "
            "WHERE task_id=? ORDER BY created_at DESC, rowid DESC", (task_id,)
    ).fetchall():
        add(str(row["kind"]), row["ref"], row["digest"], row["title"])
    for row in conn.execute(
            "SELECT s.artifact_json FROM workflow_steps s "
            "JOIN workflows w ON w.id=s.workflow_id WHERE w.task_id=?",
            (task_id,)).fetchall():
        spec = jloads(row["artifact_json"] or "{}", {})
        for artifact in spec.get("files") or []:
            if isinstance(artifact, dict):
                add("artifact", artifact.get("path"), artifact.get("sha256"))

    # 4. Existing packet evidence (explicitly recorded, never fetched).
    sql = "SELECT evidence_json FROM gate_packets WHERE task_id=?"
    params = [task_id]
    if step_id:
        sql += " AND step_id=?"
        params.append(step_id)
    sql += " ORDER BY created_at DESC, rowid DESC LIMIT 20"
    for row in conn.execute(sql, params).fetchall():
        for entry in jloads(row["evidence_json"] or "[]", []):
            if not isinstance(entry, dict):
                continue
            kind = str(entry.get("kind") or "").strip().lower()
            if kind not in REF_KINDS:
                continue
            ref = entry.get("ref") or entry.get("path")
            add(kind, ref, entry.get("digest") or entry.get("sha256"),
                entry.get("label") or entry.get("summary"))

    return out[:MAX_ITEMS]
