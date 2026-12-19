"""v1.8x #226: candidate versions, evidence separation, release transaction.

Additive layer beside the v1.7x step ``evidence`` field and the #213 shadow
tables. Agent Evidence is input only; Acceptance Evidence is written by the
engine and is the only thing that can release work.

Candidate references are immutable: ``git:<sha>``, ``artifact:<digest>`` or
``manifest:<sha256>``. Mutable paths, branch/tag names and bare paths are
rejected. Multi-artifact candidates must carry a manifest digest.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3

from ..util import ConflictError, now_iso
from ..db.v18x_evidence import (
    _hid,
    ensure_evidence_expand,
    shadow_acceptance_evidence,
    shadow_agent_evidence,
)

CANDIDATE_KINDS = ("git", "artifact", "manifest")
_ENGINE_ACTORS = ("engine", "system")
_PASS_RESULTS = frozenset({
    "passed", "pass", "ok", "green", "success", "succeeded",
    "verified", "met", "accepted",
})

_HEX_RE = re.compile(r"^(?:sha256:)?[0-9a-fA-F]{7,128}$")
_SHA256_RE = re.compile(r"^(?:sha256:)?[0-9a-fA-F]{64}$")


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _loads(value, default):
    if value in (None, ""):
        return default
    if isinstance(value, (list, dict)):
        return value
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return default
    return parsed if isinstance(parsed, type(default)) else default


def _approved_revision_id(conn: sqlite3.Connection,
                          workflow_id: str) -> str | None:
    row = conn.execute(
        "SELECT approved_revision_id FROM workflows WHERE id=?",
        (workflow_id,)).fetchone()
    if row is None:
        raise LookupError(workflow_id)
    return str(row["approved_revision_id"] or "") or None


def _revision_exists(conn: sqlite3.Connection, workflow_id: str,
                     revision_id: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM workflow_revisions WHERE revision_id=? AND workflow_id=?",
        (revision_id, workflow_id)).fetchone()
    return row is not None


def _affected_slice_scope(conn: sqlite3.Connection, workflow_id: str,
                          scope: str) -> list[str]:
    """A candidate change affects the producer Slice and its downstream slices."""
    affected = [str(scope)]
    try:
        rows = conn.execute(
            "SELECT slice_id, depends_on_json FROM workflow_slices "
            "WHERE workflow_id=?", (str(workflow_id),)).fetchall()
    except sqlite3.OperationalError:
        rows = []
    depends: dict[str, list[str]] = {}
    for row in rows:
        sid = str(row["slice_id"] or "")
        if not sid:
            continue
        raw = row["depends_on_json"]
        try:
            deps = json.loads(raw) if raw else []
        except (TypeError, ValueError):
            deps = []
        depends[sid] = [str(dep) for dep in deps if str(dep).strip()]
    stack = [str(scope)]
    seen = {str(scope)}
    while stack:
        current = stack.pop()
        for sid, deps in depends.items():
            if current in deps and sid not in seen:
                seen.add(sid)
                affected.append(sid)
                stack.append(sid)
    return affected


def parse_candidate_ref(kind: str, ref: str) -> tuple[str, str]:
    """Validate an immutable candidate reference and return (kind, canonical).

    A branch name, tag, relative path, absolute path or ``file:`` URI is
    mutable and therefore rejected. The canonical form always carries the
    kind prefix (``git:...``, ``artifact:...``, ``manifest:...``).
    """
    kind = str(kind or "").strip().lower()
    if kind not in CANDIDATE_KINDS:
        raise ConflictError(
            f"candidate_kind_invalid: {kind or '(empty)'}; expected one of "
            f"{', '.join(CANDIDATE_KINDS)}")
    raw = str(ref or "").strip()
    if not raw:
        raise ConflictError("candidate_ref_required")
    prefix = f"{kind}:"
    if raw.lower().startswith(prefix):
        value = raw[len(prefix):].strip()
    else:
        if ":" in raw:
            raise ConflictError(
                f"candidate_ref_mutable: {raw!r} does not match kind {kind}")
        value = raw
    if (not value or "/" in value or "\\" in value or value in (".", "..")
            or value.startswith("~") or value.startswith("file:")
            or ".." in value):
        raise ConflictError(
            f"candidate_ref_mutable: {raw!r} is a path, not an immutable "
            f"{kind} reference")
    if kind == "git":
        if not re.fullmatch(r"[0-9a-fA-F]{7,64}", value):
            raise ConflictError(
                "candidate_ref_mutable: git candidate must be a commit SHA, "
                "not a branch/tag")
    elif kind == "artifact":
        if not _HEX_RE.fullmatch(value):
            raise ConflictError(
                "candidate_ref_mutable: artifact candidate must be a digest")
    elif kind == "manifest":
        if not _SHA256_RE.fullmatch(value):
            raise ConflictError(
                "candidate_ref_mutable: manifest candidate must be a sha256")
    return kind, f"{kind}:{value}"


def _normalize_digest(value, *, label: str, sha256: bool = False) -> str | None:
    if value in (None, ""):
        return None
    text = str(value).strip()
    pattern = _SHA256_RE if sha256 else _HEX_RE
    if not pattern.fullmatch(text):
        raise ConflictError(f"{label}_invalid: expected a hexadecimal digest")
    return text


def _artifact_refs(artifacts) -> list:
    if artifacts is None:
        return []
    if not isinstance(artifacts, list):
        raise ConflictError("candidate_artifacts_invalid: expected a list")
    return artifacts


def register_candidate(
    conn: sqlite3.Connection,
    workflow_id: str,
    *,
    kind: str,
    ref: str,
    digest: str | None = None,
    manifest_digest: str | None = None,
    artifacts: list | None = None,
    slice_id: str | None = None,
    revision_id: str | None = None,
    created_by: str | None = None,
    now: str | None = None,
    commit: bool = True,
) -> dict:
    """Register an immutable candidate version. Repeated refs are idempotent."""
    ensure_evidence_expand(conn)
    if conn.execute("SELECT 1 FROM workflows WHERE id=?",
                    (workflow_id,)).fetchone() is None:
        raise LookupError(workflow_id)
    if conn.execute("SELECT 1 FROM tasks WHERE id=("
                    "SELECT task_id FROM workflows WHERE id=?)",
                    (workflow_id,)).fetchone() is None:
        raise LookupError(workflow_id)
    kind, canonical = parse_candidate_ref(kind, ref)
    digest = _normalize_digest(digest, label="candidate_digest")
    manifest_digest = _normalize_digest(
        manifest_digest, label="candidate_manifest_digest", sha256=True)
    artifact_list = _artifact_refs(artifacts)
    if kind == "manifest" and not (manifest_digest or digest):
        raise ConflictError(
            "candidate_manifest_digest_required: a manifest candidate needs "
            "a sha256 manifest digest")
    if kind == "artifact" and not digest:
        raise ConflictError(
            "candidate_digest_required: an artifact candidate needs a digest")
    if len(artifact_list) > 1 and not manifest_digest:
        raise ConflictError(
            "candidate_manifest_digest_required: multi-artifact candidates "
            "must include a manifest digest")

    if revision_id:
        revision_id = str(revision_id)
        if not _revision_exists(conn, workflow_id, revision_id):
            raise ConflictError(
                f"candidate_revision_unknown: {revision_id} is not a revision "
                "of this workflow")
    else:
        revision_id = _approved_revision_id(conn, workflow_id)

    scope = str(slice_id) if slice_id else None
    existing = conn.execute(
        "SELECT * FROM candidate_versions WHERE workflow_id=? AND ref=? "
        "AND COALESCE(slice_id,'')=COALESCE(?,'')",
        (workflow_id, canonical, scope)).fetchone()
    if existing is not None:
        same = (str(existing["digest"] or "") == str(digest or "")
                and str(existing["manifest_digest"] or "")
                == str(manifest_digest or "")
                and str(existing["kind"] or "") == kind)
        if not same:
            raise ConflictError(
                "candidate_ref_immutable: this ref is already registered with "
                "a different candidate digest")
        return _candidate_dict(existing)

    candidate_id = _hid("cand_", workflow_id, scope, kind, canonical, digest,
                        manifest_digest)
    stamp = now or now_iso()
    conn.execute(
        "INSERT OR IGNORE INTO candidate_versions "
        "(candidate_version_id, workflow_id, slice_id, kind, ref, digest, "
        "manifest_digest, revision_id, artifacts_json, created_at, created_by) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (candidate_id, workflow_id, scope, kind, canonical, digest,
         manifest_digest, revision_id, _json(artifact_list), stamp,
         created_by),
    )
    # A new candidate makes earlier evidence unusable: old reports are kept for
    # audit but can no longer release anything.
    if scope is None:
        conn.execute(
            "UPDATE acceptance_evidence SET invalidated_at=? "
            "WHERE workflow_id=? AND slice_id IS NULL "
            "AND candidate_version_id IS NOT NULL "
            "AND candidate_version_id<>? AND invalidated_at IS NULL",
            (stamp, workflow_id, candidate_id))
        conn.execute(
            "UPDATE evidence_releases SET status='invalidated', "
            "invalidated_at=? WHERE workflow_id=? "
            "AND candidate_version_id<>? AND invalidated_at IS NULL",
            (stamp, workflow_id, candidate_id))
    else:
        affected = _affected_slice_scope(conn, workflow_id, scope)
        marks = ",".join("?" for _ in affected)
        conn.execute(
            "UPDATE acceptance_evidence SET invalidated_at=? "
            "WHERE workflow_id=? AND invalidated_at IS NULL "
            "AND candidate_version_id IS NOT NULL "
            "AND candidate_version_id<>? "
            f"AND (slice_id IN ({marks}) OR scope IN ({marks}))",
            (stamp, workflow_id, candidate_id, *affected, *affected))
        conn.execute(
            "UPDATE evidence_releases SET status='invalidated', "
            "invalidated_at=? WHERE workflow_id=? "
            "AND candidate_version_id<>? AND invalidated_at IS NULL "
            f"AND slice_id IN ({marks})",
            (stamp, workflow_id, candidate_id, *affected))
    if commit:
        conn.commit()
    row = conn.execute(
        "SELECT * FROM candidate_versions WHERE candidate_version_id=?",
        (candidate_id,)).fetchone()
    return _candidate_dict(row)


def invalidate_for_deliverable_change(
    conn: sqlite3.Connection,
    *,
    task_id: str | None = None,
    workflow_id: str | None = None,
    now: str | None = None,
    commit: bool = True,
) -> int:
    """Invalidate Acceptance Evidence and releases after deliverables change.

    Deliverables belong to the task workspace: a create/update/delete (explicit
    or materialized on submit) changes the candidate's content, so every
    passing conclusion bound to the old content is stale. Rows stay for audit
    with ``invalidated_at`` set and releases move to ``invalidated``.
    """
    ensure_evidence_expand(conn)
    stamp = now or now_iso()
    workflow_ids: list[str]
    if workflow_id:
        workflow_ids = [str(workflow_id)]
    elif task_id:
        workflow_ids = [
            str(row["id"]) for row in conn.execute(
                "SELECT id FROM workflows WHERE task_id=?", (str(task_id),)
            ).fetchall()
        ]
    else:
        workflow_ids = []
    invalidated = 0
    for wid in workflow_ids:
        cur = conn.execute(
            "UPDATE acceptance_evidence SET invalidated_at=? "
            "WHERE workflow_id=? AND invalidated_at IS NULL",
            (stamp, wid))
        invalidated += max(0, int(cur.rowcount or 0))
        conn.execute(
            "UPDATE evidence_releases SET status='invalidated', "
            "invalidated_at=? WHERE workflow_id=? AND invalidated_at IS NULL",
            (stamp, wid))
    if commit and workflow_ids:
        conn.commit()
    return invalidated


def register_candidate_ref(
    conn: sqlite3.Connection,
    workflow_id: str,
    candidate_version_ref: str,
    *,
    slice_id: str | None = None,
    created_by: str | None = None,
    now: str | None = None,
    commit: bool = True,
) -> dict:
    """Register a candidate from a prefixed ref such as ``git:<sha>``."""
    raw = str(candidate_version_ref or "").strip()
    if ":" not in raw:
        raise ConflictError(
            "candidate_version_ref_invalid: use git:<sha>, artifact:<digest> "
            "or manifest:<sha256>")
    kind = raw.split(":", 1)[0].strip().lower()
    digest = None
    manifest_digest = None
    if kind in ("artifact", "manifest"):
        _kind, canonical = parse_candidate_ref(kind, raw)
        value = canonical.split(":", 1)[1].strip().lower()
        if value.startswith("sha256:"):
            value = value[len("sha256:"):]
        if kind == "artifact":
            digest = value
        else:
            manifest_digest = value
    return register_candidate(
        conn, workflow_id, kind=kind, ref=raw, digest=digest,
        manifest_digest=manifest_digest, slice_id=slice_id,
        created_by=created_by, now=now, commit=commit)


def _candidate_dict(row: sqlite3.Row) -> dict:
    data = dict(row)
    data["artifacts"] = _loads(data.get("artifacts_json"), [])
    return data


def get_candidate(conn: sqlite3.Connection, candidate_version_id: str) -> dict:
    ensure_evidence_expand(conn)
    row = conn.execute(
        "SELECT * FROM candidate_versions WHERE candidate_version_id=?",
        (candidate_version_id,)).fetchone()
    if row is None:
        raise LookupError(candidate_version_id)
    return _candidate_dict(row)


def list_candidates(conn: sqlite3.Connection, workflow_id: str,
                    slice_id: str | None = None) -> list[dict]:
    ensure_evidence_expand(conn)
    if slice_id:
        rows = conn.execute(
            "SELECT * FROM candidate_versions WHERE workflow_id=? "
            "AND slice_id=? ORDER BY created_at, candidate_version_id",
            (workflow_id, slice_id)).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM candidate_versions WHERE workflow_id=? "
            "ORDER BY created_at, candidate_version_id",
            (workflow_id,)).fetchall()
    return [_candidate_dict(row) for row in rows]


def _evidence_dict(row: sqlite3.Row) -> dict:
    data = dict(row)
    data["payload"] = _loads(data.get("payload_json"), [])
    data["source_evidence_ids"] = _loads(
        data.get("source_evidence_ids_json"), [])
    data["details"] = _loads(data.get("details_json"), {})
    verifier = data["details"].get("verifier_role") if isinstance(
        data["details"], dict) else None
    if verifier:
        data["verifier_role"] = verifier
    return data


def _candidate_for(
    conn: sqlite3.Connection, workflow_id: str,
    candidate_version_id: str | None = None,
    candidate_version_ref: str | None = None,
    slice_id: str | None = None,
) -> dict:
    if candidate_version_id:
        candidate = get_candidate(conn, str(candidate_version_id))
        if str(candidate["workflow_id"] or "") != str(workflow_id):
            raise ConflictError(
                "candidate_workflow_mismatch: candidate belongs to another "
                "workflow")
    elif candidate_version_ref:
        raw = str(candidate_version_ref)
        kind = raw.split(":", 1)[0] if ":" in raw else ""
        kind, canonical = parse_candidate_ref(kind, raw)
        if slice_id:
            row = conn.execute(
                "SELECT * FROM candidate_versions WHERE workflow_id=? AND ref=? "
                "AND (slice_id=? OR slice_id IS NULL) "
                "ORDER BY (slice_id=?) DESC, created_at DESC LIMIT 1",
                (workflow_id, canonical, str(slice_id), str(slice_id))
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM candidate_versions WHERE workflow_id=? AND ref=? "
                "ORDER BY created_at DESC LIMIT 1",
                (workflow_id, canonical)).fetchone()
        if row is None:
            raise ConflictError(
                "candidate_unknown: register the candidate version before "
                "recording evidence")
        candidate = _candidate_dict(row)
    else:
        raise ConflictError("candidate_version_required")
    if slice_id and candidate.get("slice_id") not in (None, str(slice_id)):
        raise ConflictError(
            "candidate_scope_mismatch: candidate belongs to another slice")
    return candidate


def record_agent_evidence(
    conn: sqlite3.Connection,
    workflow_id: str,
    *,
    payload: object,
    slice_id: str | None = None,
    task_id: str | None = None,
    candidate_version_id: str | None = None,
    candidate_version_ref: str | None = None,
    run_id: str | None = None,
    attempt_id: str | None = None,
    cycle_id: str | None = None,
    loop_item_id: str | None = None,
    kind: str = "agent",
    submitted_at: str | None = None,
) -> dict:
    """Record Agent Evidence. It is input only and never changes gate state."""
    ensure_evidence_expand(conn)
    candidate = None
    if candidate_version_id or candidate_version_ref:
        candidate = _candidate_for(
            conn, workflow_id, candidate_version_id, candidate_version_ref,
            slice_id)
    evidence_id = shadow_agent_evidence(
        conn,
        task_id=task_id,
        workflow_id=workflow_id,
        slice_id=slice_id,
        cycle_id=cycle_id,
        loop_item_id=loop_item_id,
        run_id=run_id,
        attempt_id=attempt_id,
        candidate_version_id=(candidate or {}).get("candidate_version_id"),
        payload=payload,
        submitted_at=submitted_at or now_iso(),
        kind=kind,
    )
    conn.commit()
    row = conn.execute(
        "SELECT * FROM agent_evidence WHERE evidence_id=?",
        (evidence_id,)).fetchone()
    return _evidence_dict(row)


def _slice_roles(conn: sqlite3.Connection, workflow_id: str,
                 slice_id: str | None) -> tuple[str, str]:
    """Return (executor_role, declared_verifier_role) for a slice."""
    if not slice_id:
        return "", ""
    try:
        row = conn.execute(
            "SELECT role_slug, verifier_role FROM workflow_slices "
            "WHERE workflow_id=? AND slice_id=? LIMIT 1",
            (workflow_id, str(slice_id))).fetchone()
    except sqlite3.OperationalError:
        row = None
    if row is not None:
        return (str(row["role_slug"] or "").strip(),
                str(row["verifier_role"] or "").strip())
    try:
        step = conn.execute(
            "SELECT role_slug, reviewer FROM workflow_steps "
            "WHERE workflow_id=? AND step_id=? LIMIT 1",
            (workflow_id, str(slice_id))).fetchone()
    except sqlite3.OperationalError:
        step = None
    if step is not None:
        return (str(step["role_slug"] or "").strip(),
                str(step["reviewer"] or "").strip())
    return "", ""


def _independent_verifier_role(
    conn: sqlite3.Connection, workflow_id: str, slice_id: str | None,
    declared: str | None,
) -> str | None:
    """Validate and return the independent AI verifier role for a slice."""
    from . import roles as roles_service

    executor, declared_role = _slice_roles(conn, workflow_id, slice_id)
    provided = str(declared or "").strip()
    if provided and declared_role and provided != declared_role:
        raise ConflictError(
            "verifier_role_mismatch: the acceptance verifier "
            f"{provided!r} differs from the slice verifier {declared_role!r}")
    verifier = provided or declared_role
    if not verifier:
        return None
    if verifier in roles_service.RESERVED_SLUGS:
        raise ConflictError(
            "verifier_not_independent: verifier_role "
            f"{verifier!r} is a natural person/system actor, not an AI Role")
    if executor and verifier == executor:
        raise ConflictError(
            "verifier_not_independent: verifier_role "
            f"{verifier!r} equals the executor role {executor!r}")
    return verifier


def record_acceptance_evidence(
    conn: sqlite3.Connection,
    workflow_id: str,
    *,
    rule_id: str,
    scope: str | None,
    result: str,
    verified_by: str = "engine",
    slice_id: str | None = None,
    task_id: str | None = None,
    candidate_version_id: str | None = None,
    candidate_version_ref: str | None = None,
    source_evidence_ids: list | None = None,
    run_id: str | None = None,
    attempt_id: str | None = None,
    cycle_id: str | None = None,
    loop_item_id: str | None = None,
    verifier_role: str | None = None,
    details: object | None = None,
    verified_at: str | None = None,
) -> dict:
    """Record engine Acceptance Evidence bound to rule, scope and candidate.

    Agent self-reports cannot become acceptance evidence: only the engine may
    write here, and every source evidence item must belong to the same
    candidate. The recorded verifier (when declared/provided) must be an
    independent AI Role, never the implementing executor.
    """
    ensure_evidence_expand(conn)
    actor = str(verified_by or "").strip().lower()
    if not any(actor.startswith(prefix) for prefix in _ENGINE_ACTORS):
        raise ConflictError(
            "acceptance_evidence_engine_only: only the engine records "
            "acceptance evidence")
    if not str(rule_id or "").strip():
        raise ConflictError("acceptance_rule_required")
    if not str(result or "").strip():
        raise ConflictError("acceptance_result_required")
    candidate = _candidate_for(
        conn, workflow_id, candidate_version_id, candidate_version_ref,
        slice_id)
    resolved_verifier = _independent_verifier_role(
        conn, workflow_id, slice_id, verifier_role)
    wf = _workflow_row(conn, workflow_id)
    if wf["approved_revision_id"]:
        revision = _approved_revision_row(conn, wf)
        declared = _declared_rule_ids(conn, workflow_id, revision, slice_id)
        if declared and str(rule_id) not in declared:
            raise ConflictError(
                "acceptance_rule_mismatch: rule is not declared by the "
                f"approved revision {revision['revision_id']}")
    source_ids = [str(item) for item in (source_evidence_ids or []) if item]
    for source_id in source_ids:
        row = conn.execute(
            "SELECT * FROM agent_evidence WHERE evidence_id=?",
            (source_id,)).fetchone()
        if row is None:
            raise ConflictError(
                f"source_evidence_unknown: {source_id} is not agent evidence")
        if str(row["workflow_id"] or "") not in ("", str(workflow_id)):
            raise ConflictError(
                "source_evidence_scope_mismatch: source evidence belongs to "
                "another workflow")
        if (row["candidate_version_id"]
                and str(row["candidate_version_id"])
                != str(candidate["candidate_version_id"])):
            raise ConflictError(
                "source_evidence_candidate_mismatch: source evidence is bound "
                "to a different candidate")
    details_payload = {
        **(details if isinstance(details, dict) else {}),
        "revision_id": candidate.get("revision_id"),
    }
    if resolved_verifier:
        details_payload["verifier_role"] = resolved_verifier
    try:
        from . import evidence_contract
        details_payload.update(evidence_contract.acceptance_contract_binding(
            conn, workflow_id, slice_id or scope))
    except Exception:  # noqa: BLE001 — contract binding is best-effort
        pass
    evidence_id = shadow_acceptance_evidence(
        conn,
        task_id=task_id,
        workflow_id=workflow_id,
        slice_id=slice_id,
        cycle_id=cycle_id,
        loop_item_id=loop_item_id,
        run_id=run_id,
        attempt_id=attempt_id,
        candidate_version_id=candidate["candidate_version_id"],
        rule_id=str(rule_id),
        scope=scope,
        result=str(result),
        verified_at=verified_at or now_iso(),
        verified_by=actor,
        source_evidence_ids=source_ids,
        details=details_payload,
    )
    conn.commit()
    row = conn.execute(
        "SELECT * FROM acceptance_evidence WHERE evidence_id=?",
        (evidence_id,)).fetchone()
    result = _evidence_dict(row)
    try:
        from . import rework
        rework.on_evidence_recorded(
            conn, workflow_id, result, now=result.get("verified_at"))
    except sqlite3.OperationalError:
        pass
    return result


def _rule_token(value) -> str | None:
    """Machine-checkable rule id, or None for prose-only rules."""
    if isinstance(value, dict):
        for key in ("id", "rule_id", "key"):
            token = str(value.get(key) or "").strip()
            if token:
                return token
        return None
    text = str(value or "").strip()
    if text and not any(ch.isspace() for ch in text):
        return text
    return None


def _declared_rule_ids(
    conn: sqlite3.Connection,
    workflow_id: str,
    revision: sqlite3.Row,
    slice_id: str | None,
) -> set[str]:
    raw_rules: list = _loads(revision["acceptance_json"], [])
    if slice_id:
        step = None
        try:
            step = conn.execute(
                "SELECT acceptance_json FROM workflow_slices "
                "WHERE workflow_id=? AND slice_id=? LIMIT 1",
                (workflow_id, slice_id)).fetchone()
        except sqlite3.OperationalError:
            step = None
        if step is None:
            step = conn.execute(
                "SELECT acceptance_json FROM workflow_steps "
                "WHERE workflow_id=? AND step_id=?",
                (workflow_id, slice_id)).fetchone()
        if step is not None:
            raw_rules = list(raw_rules) + list(
                _loads(step["acceptance_json"], []))
    return {token for token in (_rule_token(rule) for rule in raw_rules)
            if token}


def _workflow_row(conn: sqlite3.Connection, workflow_id: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM workflows WHERE id=?", (workflow_id,)).fetchone()
    if row is None:
        raise LookupError(workflow_id)
    return row


def _approved_revision_row(conn: sqlite3.Connection, wf: sqlite3.Row) -> sqlite3.Row:
    approved = str(wf["approved_revision_id"] or "")
    if not approved:
        raise ConflictError(
            "release_revision_missing: workflow has no approved revision")
    rev = conn.execute(
        "SELECT * FROM workflow_revisions WHERE revision_id=? AND workflow_id=?",
        (approved, str(wf["id"]))).fetchone()
    if rev is None or str(rev["status"] or "") != "approved":
        raise ConflictError(
            "release_revision_mismatch: workflow does not point at an approved "
            "revision")
    return rev


def _evidence_rows(
    conn: sqlite3.Connection, workflow_id: str, candidate_id: str,
    scope: str | None,
) -> list[sqlite3.Row]:
    clause = (
        "SELECT * FROM acceptance_evidence WHERE workflow_id=? "
        "AND candidate_version_id=? AND invalidated_at IS NULL")
    params: list = [workflow_id, candidate_id]
    if scope is None:
        clause += " AND slice_id IS NULL"
    else:
        clause += " AND (slice_id=? OR slice_id IS NULL)"
        params.append(scope)
    return conn.execute(
        clause + " ORDER BY verified_at, evidence_id", params).fetchall()


def _evaluate_release(
    conn: sqlite3.Connection,
    workflow_id: str,
    candidate_version_id: str,
    slice_id: str | None,
) -> dict:
    """Validate candidate = approved revision = rules = engine evidence."""
    ensure_evidence_expand(conn)
    wf = _workflow_row(conn, workflow_id)
    candidate = get_candidate(conn, candidate_version_id)
    if str(candidate["workflow_id"] or "") != str(workflow_id):
        raise ConflictError(
            "release_candidate_mismatch: candidate belongs to another workflow")
    if slice_id and candidate.get("slice_id") not in (None, str(slice_id)):
        raise ConflictError(
            "release_candidate_mismatch: candidate belongs to another slice")
    revision = _approved_revision_row(conn, wf)
    approved_id = str(revision["revision_id"])
    if str(candidate.get("revision_id") or "") != approved_id:
        raise ConflictError(
            "release_revision_mismatch: candidate is bound to a different "
            "revision than the approved one")
    scope = str(slice_id) if slice_id else (
        str(candidate["slice_id"]) if candidate.get("slice_id") else None)
    rows = _evidence_rows(conn, workflow_id, candidate_version_id, scope)
    if not rows:
        raise ConflictError(
            "release_evidence_missing: no Acceptance Evidence is bound to "
            "this candidate")
    evidence_ids: list[str] = []
    rule_ids: set[str] = set()
    passing_rules: set[str] = set()
    for row in rows:
        result = str(row["result"] or "").strip().lower()
        passing = any(result == value or result.startswith(value)
                      for value in _PASS_RESULTS)
        actor = str(row["verified_by"] or "").strip().lower()
        if not any(actor.startswith(prefix) for prefix in _ENGINE_ACTORS):
            raise ConflictError(
                "release_evidence_not_engine: Acceptance Evidence must be "
                "recorded by the engine")
        row_details = _loads(row["details_json"], {})
        verifier = str(row_details.get("verifier_role") or "").strip()
        if verifier:
            executor, declared = _slice_roles(
                conn, workflow_id, row["slice_id"] or scope)
            if executor and verifier == executor:
                raise ConflictError(
                    "release_verifier_not_independent: verifier_role "
                    f"{verifier!r} equals executor role {executor!r}")
            if declared and verifier != declared:
                raise ConflictError(
                    "release_verifier_mismatch: evidence verifier "
                    f"{verifier!r} differs from slice verifier {declared!r}")
        if row["scope"] and scope and str(row["scope"]) not in (
                scope, workflow_id):
            raise ConflictError(
                "release_scope_mismatch: Acceptance Evidence scope "
                f"{row['scope']!r} does not match {scope!r}")
        evidence_ids.append(str(row["evidence_id"]))
        rule = str(row["rule_id"] or "")
        if rule:
            rule_ids.add(rule)
            if passing:
                passing_rules.add(rule)
        elif passing:
            # Rule-less engine evidence can still attest a green run.
            passing_rules.add("")
    if not passing_rules:
        raise ConflictError(
            "release_evidence_not_passing: no passing Acceptance Evidence is "
            "bound to this candidate")
    declared = _declared_rule_ids(conn, workflow_id, revision, scope)
    if declared:
        unknown = sorted(rule_ids - declared)
        if unknown:
            raise ConflictError(
                "release_rules_mismatch: evidence references undeclared rule "
                f"{unknown[0]}")
        uncovered = sorted(declared - passing_rules)
        if uncovered:
            raise ConflictError(
                "release_rules_mismatch: no passing evidence for rule "
                f"{uncovered[0]}")
    checks = {
        "candidate": {
            "candidate_version_id": candidate["candidate_version_id"],
            "kind": candidate["kind"],
            "ref": candidate["ref"],
            "digest": candidate["digest"],
            "manifest_digest": candidate["manifest_digest"],
            "revision_id": candidate["revision_id"],
            "slice_id": candidate["slice_id"],
        },
        "revision_id": approved_id,
        "rule_ids": sorted(declared),
        "evidence_ids": sorted(evidence_ids),
    }
    canonical = _json(checks)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return {
        "workflow_id": workflow_id,
        "candidate": candidate,
        "revision_id": approved_id,
        "scope": scope,
        "evidence_ids": sorted(evidence_ids),
        "rule_ids": sorted(declared),
        "checks": checks,
        "digest": digest,
    }


def release_candidate(
    conn: sqlite3.Connection,
    workflow_id: str,
    candidate_version_id: str,
    *,
    slice_id: str | None = None,
    released_by: str = "human",
    now: str | None = None,
) -> dict:
    """Atomically release work only when every check matches; else write nothing."""
    evaluation = _evaluate_release(
        conn, workflow_id, candidate_version_id, slice_id)
    stamp = now or now_iso()
    candidate_id = evaluation["candidate"]["candidate_version_id"]
    release_id = _hid(
        "rel_", workflow_id, candidate_id, evaluation["revision_id"],
        evaluation["digest"])
    existing = conn.execute(
        "SELECT * FROM evidence_releases WHERE release_id=?",
        (release_id,)).fetchone()
    if existing is not None:
        return _release_dict(existing)
    try:
        conn.execute(
            "INSERT INTO evidence_releases "
            "(release_id, workflow_id, slice_id, candidate_version_id, "
            "revision_id, rule_ids_json, evidence_ids_json, checks_json, status, "
            "digest, released_by, released_at, invalidated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,NULL)",
            (release_id, workflow_id, evaluation["scope"], candidate_id,
             evaluation["revision_id"], _json(evaluation["rule_ids"]),
             _json(evaluation["evidence_ids"]), _json(evaluation["checks"]),
             "released", evaluation["digest"], str(released_by), stamp))
        for evidence_id in evaluation["evidence_ids"]:
            conn.execute(
                "UPDATE acceptance_evidence SET release_id=? WHERE evidence_id=?",
                (release_id, evidence_id))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    row = conn.execute(
        "SELECT * FROM evidence_releases WHERE release_id=?",
        (release_id,)).fetchone()
    return _release_dict(row)


def _release_dict(row: sqlite3.Row) -> dict:
    data = dict(row)
    data["rule_ids"] = _loads(data.get("rule_ids_json"), [])
    data["evidence_ids"] = _loads(data.get("evidence_ids_json"), [])
    data["checks"] = _loads(data.get("checks_json"), {})
    return data


def verify_release(
    conn: sqlite3.Connection, workflow_id: str, release_id: str,
) -> dict:
    """Re-check the release target before merge/publish; drift rejects."""
    ensure_evidence_expand(conn)
    row = conn.execute(
        "SELECT * FROM evidence_releases WHERE release_id=?",
        (release_id,)).fetchone()
    if row is None or str(row["workflow_id"] or "") != str(workflow_id):
        raise LookupError(release_id)
    if str(row["status"] or "") != "released" or row["invalidated_at"]:
        raise ConflictError("release_invalidated")
    evaluation = _evaluate_release(
        conn, workflow_id, str(row["candidate_version_id"]),
        row["slice_id"])
    if evaluation["revision_id"] != str(row["revision_id"]):
        raise ConflictError("release_revision_drift")
    current_ids = set(evaluation["evidence_ids"])
    receipt_ids = set(_loads(row["evidence_ids_json"], []))
    if not receipt_ids <= current_ids:
        raise ConflictError(
            "release_evidence_drift: released evidence is no longer valid")
    return {"ok": True, **_release_dict(row)}


def list_releases(conn: sqlite3.Connection, workflow_id: str) -> list[dict]:
    ensure_evidence_expand(conn)
    rows = conn.execute(
        "SELECT * FROM evidence_releases WHERE workflow_id=? "
        "ORDER BY released_at, release_id", (workflow_id,)).fetchall()
    return [_release_dict(row) for row in rows]


def evidence_view(
    conn: sqlite3.Connection,
    workflow_id: str,
    *,
    slice_id: str | None = None,
    include_invalidated: bool = False,
) -> dict:
    """Return Agent and Acceptance evidence as separate lists."""
    ensure_evidence_expand(conn)
    clause = "workflow_id=?"
    params: list = [workflow_id]
    if slice_id:
        clause += " AND slice_id=?"
        params.append(slice_id)
    agent_rows = conn.execute(
        f"SELECT * FROM agent_evidence WHERE {clause} "
        "ORDER BY submitted_at, evidence_id", params).fetchall()
    acceptance_clause = clause
    if not include_invalidated:
        acceptance_clause += " AND invalidated_at IS NULL"
    acceptance_rows = conn.execute(
        f"SELECT * FROM acceptance_evidence WHERE {acceptance_clause} "
        "ORDER BY verified_at, evidence_id", params).fetchall()
    return {
        "workflow_id": workflow_id,
        "slice_id": slice_id,
        "agent_evidence": [_evidence_dict(row) for row in agent_rows],
        "acceptance_evidence": [_evidence_dict(row)
                                for row in acceptance_rows],
    }
