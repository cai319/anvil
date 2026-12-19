"""Entry materials + Cycle Working Set (#223).

A Cycle is the material-sharing boundary. Its first Slice (``is_entry_slice``)
receives the Cycle's entry materials, records what it actually read, and
submits a structured Working Set. The engine publishes an immutable version
after structural validation only — Cycle acceptance is decided by later
Slices, so requiring it here would deadlock the Cycle.

Rules implemented here (spec §4.7/4.8, master plan §7.2.2, errata #12/#36):

- deliveries and reads are separate facts keyed by material + slice + attempt;
  a listed reference is not a read;
- the first Slice cannot submit without a delivery *and* a read for every
  ``must_read`` material, so missing material blocks instead of publishing;
- every Cycle (including a defensive single-Slice Cycle) publishes a Working
  Set; a failed first Slice writes nothing and a successful re-run is
  idempotent;
- a subsequent Slice binds one published version explicitly and resolvers
  never auto-follow the latest version.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3

from ..util import ConflictError, jloads, now_iso

DELIVERY_MODES = ("inline", "reference")
WORKING_SET_REQUIRED = (
    "scope", "constraints", "open_questions", "artifacts", "next_steps")


def _hid(prefix: str, *parts: object) -> str:
    raw = "|".join(str(part or "") for part in parts)
    return prefix + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _digest(content: object) -> str:
    raw = json.dumps(content, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _slice(conn: sqlite3.Connection, slice_id: str) -> dict:
    row = conn.execute(
        "SELECT * FROM workflow_slices WHERE slice_id=? ORDER BY created_at "
        "LIMIT 1", (slice_id,)).fetchone()
    if row is None:
        raise LookupError(slice_id)
    return dict(row)


def _require_attempt(attempt_id: str | None, slice_row: dict) -> str:
    attempt = str(attempt_id or slice_row.get("run_id") or "").strip()
    if not attempt:
        raise ConflictError("attempt_id is required (attempt_id=run_id)")
    return attempt


def _material(conn: sqlite3.Connection, material_id: str) -> dict:
    row = conn.execute(
        "SELECT * FROM cycle_materials WHERE material_id=?",
        (material_id,)).fetchone()
    if row is None:
        raise ConflictError(f"entry material {material_id} not found")
    return dict(row)


def _delivery(conn: sqlite3.Connection, material_id: str, slice_id: str,
              attempt_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM entry_material_deliveries WHERE material_id=? "
        "AND slice_id=? AND attempt_id=?",
        (material_id, slice_id, attempt_id)).fetchone()
    return dict(row) if row is not None else None


def _read(conn: sqlite3.Connection, material_id: str, slice_id: str,
          attempt_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM entry_material_reads WHERE material_id=? "
        "AND slice_id=? AND attempt_id=?",
        (material_id, slice_id, attempt_id)).fetchone()
    return dict(row) if row is not None else None


# ---------------------------------------------------------------------------
# Deliveries / reads
# ---------------------------------------------------------------------------

def record_delivery(conn: sqlite3.Connection, *, material_id: str,
                    slice_id: str, attempt_id: str | None, mode: str,
                    content: object | None = None, ref: str | None = None,
                    digest: str | None = None,
                    delivered_by: str | None = None) -> dict:
    """Record one engine delivery; same material+slice+attempt is idempotent."""
    slice_row = _slice(conn, slice_id)
    cycle_id = str(slice_row.get("cycle_id") or "")
    if not cycle_id:
        raise ConflictError("entry materials apply to Loop Slices only")
    material = _material(conn, material_id)
    if str(material.get("cycle_id") or "") != cycle_id:
        raise ConflictError(
            f"material {material_id} does not belong to this Slice's Cycle")
    attempt = _require_attempt(attempt_id, slice_row)
    mode = str(mode or "").strip()
    if mode not in DELIVERY_MODES:
        raise ConflictError("delivery mode must be inline or reference")
    if mode == "inline" and content is None:
        raise ConflictError("inline delivery requires content")
    effective_ref = ref or material.get("ref")
    effective_digest = digest or material.get("digest")
    if mode == "reference" and not (effective_ref or effective_digest):
        raise ConflictError("reference delivery requires ref or digest")

    existing = _delivery(conn, material_id, slice_id, attempt)
    if existing is not None:
        if existing["delivery_mode"] != mode:
            raise ConflictError(
                "delivery mode already recorded for this material/attempt")
        return existing

    now = now_iso()
    delivery_id = _hid("emd_", material_id, slice_id, attempt)
    conn.execute(
        "INSERT INTO entry_material_deliveries "
        "(delivery_id, material_id, cycle_id, workflow_id, slice_id, "
        " attempt_id, delivery_mode, ref, digest, content_json, delivered_by, "
        " delivered_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (delivery_id, material_id, cycle_id, slice_row.get("workflow_id"),
         slice_id, attempt, mode, effective_ref, effective_digest,
         json.dumps(content, ensure_ascii=False, default=str)
         if content is not None else None,
         delivered_by, now),
    )
    conn.commit()
    return _delivery(conn, material_id, slice_id, attempt) or {}


def record_read(conn: sqlite3.Connection, *, material_id: str,
                slice_id: str, attempt_id: str | None,
                mode: str | None = None, version: str | None = None,
                digest: str | None = None,
                read_by: str | None = None) -> dict:
    """Record an actual read; a delivery must already exist for the attempt."""
    slice_row = _slice(conn, slice_id)
    attempt = _require_attempt(attempt_id, slice_row)
    delivered = _delivery(conn, material_id, slice_id, attempt)
    if delivered is None:
        raise ConflictError(
            f"entry material {material_id} was not delivered before reading")
    read_mode = str(mode or delivered["delivery_mode"]).strip()
    if read_mode != delivered["delivery_mode"]:
        raise ConflictError("read mode must match the delivery mode")
    existing = _read(conn, material_id, slice_id, attempt)
    if existing is not None:
        return existing

    now = now_iso()
    read_id = _hid("emr_", material_id, slice_id, attempt)
    conn.execute(
        "INSERT INTO entry_material_reads "
        "(read_id, material_id, cycle_id, workflow_id, slice_id, attempt_id, "
        " delivery_id, delivery_mode, version, digest, read_by, read_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (read_id, material_id, delivered["cycle_id"],
         delivered.get("workflow_id"), slice_id, attempt,
         delivered["delivery_id"], read_mode, version,
         digest or delivered.get("digest"), read_by, now),
    )
    conn.commit()
    return _read(conn, material_id, slice_id, attempt) or {}


def entry_material_state(conn: sqlite3.Connection, slice_id: str, *,
                         attempt_id: str | None = None) -> list[dict]:
    """Cycle entry materials with this Slice/attempt's delivery/read facts."""
    slice_row = _slice(conn, slice_id)
    cycle_id = str(slice_row.get("cycle_id") or "")
    if not cycle_id:
        return []
    attempt = str(attempt_id or "")
    rows = conn.execute(
        "SELECT m.material_id, m.kind, m.ref, m.digest, m.archived_path, "
        " m.must_read, d.delivery_id, d.delivery_mode, d.delivered_at, "
        " r.read_id, r.read_at "
        "FROM cycle_materials m "
        "LEFT JOIN entry_material_deliveries d "
        " ON d.material_id=m.material_id AND d.slice_id=? AND d.attempt_id=? "
        "LEFT JOIN entry_material_reads r "
        " ON r.material_id=m.material_id AND r.slice_id=? AND r.attempt_id=? "
        "WHERE m.cycle_id=? ORDER BY m.must_read DESC, m.material_id",
        (slice_id, attempt, slice_id, attempt, cycle_id)).fetchall()
    return [
        {**dict(row),
         "must_read": bool(row["must_read"]),
         "delivered": row["delivery_id"] is not None,
         "read": row["read_id"] is not None}
        for row in rows
    ]


def missing_required_materials(conn: sqlite3.Connection, slice_id: str,
                               attempt_id: str) -> list[dict]:
    """``must_read`` materials lacking a delivery/read for this attempt."""
    missing: list[dict] = []
    for row in entry_material_state(
            conn, slice_id, attempt_id=attempt_id):
        if row["must_read"] and not (row["delivered"] and row["read"]):
            missing.append({
                "material_id": row["material_id"],
                "reason": (
                    "not_delivered" if not row["delivered"]
                    else "not_read"),
            })
    return missing


# ---------------------------------------------------------------------------
# Working Set publication
# ---------------------------------------------------------------------------

def validate_working_set_content(content: object) -> list[str]:
    """Structural validation only; Cycle acceptance is never consulted."""
    if not isinstance(content, dict):
        return ["working_set.content must be an object"]
    errors: list[str] = []
    for key in WORKING_SET_REQUIRED:
        if key not in content or content[key] is None:
            errors.append(f"working_set.content.{key} is required")
    scope = content.get("scope")
    if isinstance(scope, str) and not scope.strip():
        errors.append("working_set.content.scope must not be empty")
    elif isinstance(scope, (list, dict)) and not scope:
        errors.append("working_set.content.scope must not be empty")
    return errors


def _latest_working_set(conn: sqlite3.Connection, cycle_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM cycle_working_sets WHERE cycle_id=? "
        "ORDER BY version DESC LIMIT 1", (cycle_id,)).fetchone()
    return dict(row) if row is not None else None


def submit_working_set(conn: sqlite3.Connection, slice_id: str,
                       content: object, *, attempt_id: str | None = None,
                       submitter: str | None = None) -> dict:
    """First-Slice completion gate + engine publication.

    Missing required reads block before anything is written; re-running with
    identical content returns the already published version.
    """
    slice_row = _slice(conn, slice_id)
    cycle_id = str(slice_row.get("cycle_id") or "")
    if not cycle_id:
        raise ConflictError(
            "a Flat Slice does not submit a Cycle Working Set")
    if not int(slice_row.get("is_entry_slice") or 0):
        raise ConflictError("only the Cycle entry Slice submits a Working Set")

    content_digest = _digest(content)
    latest = _latest_working_set(conn, cycle_id)
    if latest is not None:
        if (latest["status"] == "published"
                and latest.get("content_digest") == content_digest
                and latest["source_slice_id"] == slice_id):
            return latest
        raise ConflictError(
            "working set already published for this Cycle; "
            "publish an explicit new version instead")

    attempt = _require_attempt(attempt_id, slice_row)
    missing = missing_required_materials(conn, slice_id, attempt)
    if missing:
        detail = ", ".join(
            f"{item['material_id']}({item['reason']})" for item in missing)
        raise ConflictError(f"missing required entry material/read: {detail}")

    errors = validate_working_set_content(content)
    if errors:
        raise ConflictError("; ".join(errors))
    return publish_working_set(
        conn, cycle_id, content, source_slice_id=slice_id,
        submitter=submitter)


def publish_working_set(conn: sqlite3.Connection, cycle_id: str,
                        content: object, *, source_slice_id: str,
                        submitter: str | None = None,
                        reason: str | None = None,
                        commit: bool = True) -> dict:
    """Publish the next immutable version; engine is the only publisher."""
    cycle = conn.execute("SELECT * FROM cycles WHERE cycle_id=?",
                         (cycle_id,)).fetchone()
    if cycle is None:
        raise LookupError(cycle_id)
    errors = validate_working_set_content(content)
    if errors:
        raise ConflictError("; ".join(errors))
    latest = _latest_working_set(conn, cycle_id)
    version = int(latest["version"]) + 1 if latest else 1
    working_set_id = _hid("ws_", cycle_id, version, _digest(content))
    now = now_iso()
    try:
        if latest is not None and latest["status"] == "published":
            conn.execute(
                "UPDATE cycle_working_sets SET status='superseded', "
                "superseded_by=? WHERE working_set_id=?",
                (working_set_id, latest["working_set_id"]))
        conn.execute(
            "INSERT INTO cycle_working_sets "
            "(working_set_id, cycle_id, workflow_id, version, status, "
            " content_json, content_digest, source_slice_id, submitter, reason, "
            " published_by, published_at, created_at) "
            "VALUES (?,?,?,?,'published',?,?,?,?,?,?,?,?)",
            (working_set_id, cycle_id, cycle["workflow_id"], version,
             json.dumps(content, ensure_ascii=False, default=str),
             _digest(content), source_slice_id, submitter, reason,
             "engine", now, now))
        if commit:
            conn.commit()
    except BaseException:
        if commit:
            conn.rollback()
        raise
    return get_working_set(conn, working_set_id) or {}


def get_working_set(conn: sqlite3.Connection,
                    working_set_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM cycle_working_sets WHERE working_set_id=?",
        (working_set_id,)).fetchone()
    return dict(row) if row is not None else None


def list_working_sets(conn: sqlite3.Connection, cycle_id: str) -> list[dict]:
    return [dict(row) for row in conn.execute(
        "SELECT * FROM cycle_working_sets WHERE cycle_id=? "
        "ORDER BY version", (cycle_id,))]


# ---------------------------------------------------------------------------
# Bindings
# ---------------------------------------------------------------------------

def bind_working_set(conn: sqlite3.Connection, slice_id: str, *,
                     working_set_id: str | None = None,
                     version: int | None = None,
                     bound_by: str | None = None,
                     commit: bool = True) -> dict:
    """Bind one published version; never resolves the latest implicitly."""
    slice_row = _slice(conn, slice_id)
    cycle_id = str(slice_row.get("cycle_id") or "")
    if not cycle_id:
        raise ConflictError("only Loop Slices bind a Working Set")
    if int(slice_row.get("is_entry_slice") or 0):
        raise ConflictError("the Cycle entry Slice does not bind a Working Set")

    if working_set_id:
        working_set = get_working_set(conn, working_set_id)
    elif version is not None:
        row = conn.execute(
            "SELECT * FROM cycle_working_sets WHERE cycle_id=? AND version=?",
            (cycle_id, int(version))).fetchone()
        working_set = dict(row) if row is not None else None
    else:
        raise ConflictError("working_set_id or version is required")
    if working_set is None:
        raise LookupError("working set not found")
    if working_set["cycle_id"] != cycle_id:
        raise ConflictError("working set belongs to another Cycle")
    # A version that was published remains explicitly bindable after a newer
    # version supersedes it; that is what "never auto-follow latest" requires.
    if working_set["status"] not in ("published", "superseded"):
        raise ConflictError("only a published Working Set can be bound")

    active = conn.execute(
        "SELECT * FROM working_set_bindings WHERE slice_id=? "
        "AND superseded_at IS NULL", (slice_id,)).fetchone()
    if active is not None and active["working_set_id"] == working_set["working_set_id"]:
        return dict(active)

    now = now_iso()
    try:
        if active is not None:
            conn.execute(
                "UPDATE working_set_bindings SET superseded_at=? "
                "WHERE binding_id=?", (now, active["binding_id"]))
        existing = conn.execute(
            "SELECT * FROM working_set_bindings WHERE slice_id=? "
            "AND working_set_id=?",
            (slice_id, working_set["working_set_id"])).fetchone()
        if existing is not None:
            conn.execute(
                "UPDATE working_set_bindings SET superseded_at=NULL, "
                "bound_at=?, bound_by=?, version=? WHERE binding_id=?",
                (now, bound_by, int(working_set["version"]),
                 existing["binding_id"]))
            binding_id = existing["binding_id"]
        else:
            binding_id = _hid("wsb_", slice_id, working_set["working_set_id"])
            conn.execute(
                "INSERT INTO working_set_bindings "
                "(binding_id, workflow_id, cycle_id, slice_id, "
                " working_set_id, version, bound_by, bound_at, superseded_at) "
                "VALUES (?,?,?,?,?,?,?,?,NULL)",
                (binding_id, slice_row.get("workflow_id"), cycle_id, slice_id,
                 working_set["working_set_id"], int(working_set["version"]),
                 bound_by, now))
        if commit:
            conn.commit()
    except BaseException:
        if commit:
            conn.rollback()
        raise
    row = conn.execute(
        "SELECT * FROM working_set_bindings WHERE binding_id=?",
        (binding_id,)).fetchone()
    return dict(row) if row is not None else {}


def resolve_bound_working_set(conn: sqlite3.Connection,
                              slice_id: str) -> dict | None:
    """The explicitly bound version for a Slice, or ``None`` (never latest)."""
    try:
        row = conn.execute(
            "SELECT b.*, w.status AS working_set_status, "
            " w.source_slice_id AS source_slice_id "
            "FROM working_set_bindings b "
            "JOIN cycle_working_sets w "
            " ON w.working_set_id=b.working_set_id "
            "WHERE b.slice_id=? AND b.superseded_at IS NULL",
            (slice_id,)).fetchone()
    except sqlite3.OperationalError:  # legacy DB before the expand tables
        return None
    return dict(row) if row is not None else None

# ---------------------------------------------------------------------------
# #507 idempotent canonical repair
# ---------------------------------------------------------------------------


def current_bound_working_set(conn: sqlite3.Connection,
                              slice_id: str) -> dict | None:
    """Raw active binding row for a Slice (repair/read helpers)."""
    try:
        row = conn.execute(
            "SELECT * FROM working_set_bindings WHERE slice_id=? "
            "AND superseded_at IS NULL LIMIT 1", (slice_id,)).fetchone()
    except sqlite3.OperationalError:
        return None
    return dict(row) if row is not None else None


def _latest_cycle_working_set(
        conn: sqlite3.Connection, cycle_id: str) -> dict | None:
    """Newest published Working Set, else the newest existing version."""
    try:
        row = conn.execute(
            "SELECT * FROM cycle_working_sets WHERE cycle_id=? "
            "ORDER BY CASE WHEN status='published' THEN 0 ELSE 1 END, "
            "version DESC LIMIT 1", (cycle_id,)).fetchone()
    except sqlite3.OperationalError:
        return None
    return dict(row) if row is not None else None


def canonical_working_set_content(
        conn: sqlite3.Connection, cycle_id: str) -> tuple[dict | None, str | None]:
    """Derive a Working Set from canonical Cycle/entry-Slice records only.

    Used as the L0 idempotent rebuild when the Cycle's entry Slice completed
    but its published Working Set row/binding is missing. The content is a
    deterministic projection of the persisted Cycle spec (title/delivers/
    entry/acceptance) and the entry Slice's summary/deliverables; it never
    invents new findings or Agent Evidence.
    """
    cycle_row = conn.execute(
        "SELECT * FROM cycles WHERE cycle_id=?", (cycle_id,)).fetchone()
    if cycle_row is None:
        return None, None
    cycle = dict(cycle_row)
    entry_row = conn.execute(
        "SELECT * FROM workflow_slices WHERE cycle_id=? AND is_entry_slice=1 "
        "ORDER BY slice_index, slice_id LIMIT 1", (cycle_id,)).fetchone()
    if entry_row is None:
        return None, None
    entry = dict(entry_row)
    scope_parts: list[str] = []
    title = str(cycle.get("title") or cycle.get("cycle_key") or "").strip()
    if title:
        scope_parts.append(title)
    scope_parts.extend(
        str(item).strip() for item in jloads(cycle.get("delivers_json"), [])
        if str(item).strip())
    scope_parts.extend(
        str(item).strip() for item in jloads(cycle.get("entry_json"), [])
        if str(item).strip())
    scope = "；".join(dict.fromkeys(scope_parts)) or str(
        cycle.get("cycle_key") or cycle_id)
    constraints = [
        str(item).strip() for item in jloads(cycle.get("acceptance_json"), [])
        if str(item).strip()]
    artifacts = [
        str(item).strip() for item in jloads(
            entry.get("deliverables_json"), [])
        if str(item).strip()]
    summary = str(entry.get("summary") or "").strip()
    if summary:
        artifacts.append("summary:" + summary)
    other_steps = [
        str(row["logical_step_id"] or row["slice_id"])
        for row in conn.execute(
            "SELECT logical_step_id, slice_id FROM workflow_slices "
            "WHERE cycle_id=? AND slice_id<>? "
            "ORDER BY slice_index, slice_id",
            (cycle_id, entry["slice_id"])).fetchall()
        if str(row["logical_step_id"] or row["slice_id"] or "").strip()
    ]
    content = {
        "scope": scope,
        "constraints": constraints,
        "open_questions": [],
        "artifacts": artifacts,
        "next_steps": other_steps,
        "derived_from": "canonical_cycle",
        "source_slice_id": str(entry["slice_id"]),
    }
    return content, str(entry["slice_id"])


def repair_working_set_for_slice(
        conn: sqlite3.Connection, slice_id: str, *,
        now: str | None = None) -> dict:
    """#507: idempotently restore a subsequent Loop Slice's Working Set.

    * an active binding is already present -> no-op;
    * a canonical published (or superseded) Working Set exists for the Cycle
      -> restore the explicit binding;
    * otherwise derive + publish a canonical Working Set from persisted Cycle
      and entry-Slice records, then bind it (no extra Slice/run).
    """
    stamp = now or now_iso()
    row = conn.execute(
        "SELECT * FROM workflow_slices WHERE slice_id=? LIMIT 1",
        (slice_id,)).fetchone()
    if row is None:
        return {"repaired": False, "changed": False,
                "reason": "slice_missing", "working_set_id": None}
    slice_row = dict(row)
    cycle_id = str(slice_row.get("cycle_id") or "")
    if not cycle_id:
        return {"repaired": False, "changed": False,
                "reason": "not_a_loop_slice", "working_set_id": None}
    bound = current_bound_working_set(conn, slice_id)
    if bound is not None:
        return {"repaired": True, "changed": False,
                "reason": "binding_present",
                "working_set_id": bound.get("working_set_id"),
                "version": bound.get("version"), "derived": False}
    if int(slice_row.get("is_entry_slice") or 0):
        return {"repaired": False, "changed": False,
                "reason": "entry_slice_does_not_bind", "working_set_id": None}
    existing = _latest_cycle_working_set(conn, cycle_id)
    derived = False
    if existing is not None:
        ws = existing
    else:
        content, source_slice_id = canonical_working_set_content(
            conn, cycle_id)
        if content is None or not source_slice_id:
            return {"repaired": False, "changed": False,
                    "reason": "no_canonical_source", "working_set_id": None}
        ws = publish_working_set(
            conn, cycle_id, content, source_slice_id=source_slice_id,
            submitter="context_remediation",
            reason="context_remediation_rebuild",
            commit=False)
        derived = True
    binding = bind_working_set(
        conn, slice_id, working_set_id=str(ws["working_set_id"]),
        bound_by="context_remediation", commit=False)
    return {
        "repaired": True,
        "changed": True,
        "reason": "derived_canonical_working_set" if derived
        else "reattached_working_set",
        "working_set_id": ws.get("working_set_id"),
        "version": ws.get("version"),
        "binding_id": binding.get("binding_id"),
        "derived": derived,
    }
