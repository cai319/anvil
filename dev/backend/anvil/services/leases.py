"""Database-backed leases and fencing tokens.

SQLite 状态表仍是权威；leases 只负责“谁现在有权执行/写入”。唯一活跃租约
（partial unique index）保证多进程/多线程不会同时启动同一步骤或占用同一路径。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from .. import config, slo_metrics
from ..util import ConflictError, jdumps, new_id, now_iso

RESOURCE_TYPES = ("step", "slice", "path", "task", "workflow")


def _ttl(ttl_seconds: float | None) -> int:
    return max(1, int(ttl_seconds or config.LEASE_TTL_SECONDS))


def _expiry(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def _row(row: sqlite3.Row | None) -> dict | None:
    return dict(row) if row else None


def active(conn: sqlite3.Connection, resource_type: str,
           resource_key: str, *, commit: bool = True) -> dict | None:
    row = conn.execute(
        "SELECT * FROM leases WHERE resource_type=? AND resource_key=? "
        "AND status='active'", (resource_type, resource_key)).fetchone()
    if row is None:
        return None
    d = dict(row)
    if d.get("expires_at") and d["expires_at"] <= now_iso():
        conn.execute("UPDATE leases SET status='expired' WHERE id=?", (d["id"],))
        # 默认立即落库。外层事务拥有提交权时，回滚后仍按 expires_at 拒绝过期租约。
        if commit:
            conn.commit()
        slo_metrics.note_lease(
            "expired", resource_type=resource_type, resource_key=resource_key,
            kind="active_detected")
        return None
    return d


def acquire(conn: sqlite3.Connection, resource_type: str, resource_key: str, *,
            holder_type: str = "role", holder: str | None = None,
            run_id: str | None = None, ttl_seconds: float | None = None,
            meta: dict | None = None, commit: bool = True) -> dict:
    if resource_type not in RESOURCE_TYPES:
        raise ConflictError(f"invalid lease resource type: {resource_type}")
    now = now_iso()
    seconds = _ttl(ttl_seconds)
    existing = active(conn, resource_type, resource_key, commit=commit)
    if existing is not None:
        slo_metrics.note_lease(
            "conflict", resource_type=resource_type, resource_key=resource_key,
            kind="held")
        raise ConflictError(
            f"lease_held: {resource_type} {resource_key} is held by "
            f"{existing.get('holder') or existing.get('holder_type')} "
            f"until {existing.get('expires_at')}")
    fence = conn.execute(
        "SELECT COALESCE(MAX(fence), 0) + 1 AS f FROM leases "
        "WHERE resource_type=? AND resource_key=?", (resource_type, resource_key)
    ).fetchone()["f"]
    lease_id = new_id()
    try:
        conn.execute(
            "INSERT INTO leases (id, resource_type, resource_key, holder_type, holder, "
            "run_id, fence, status, acquired_at, renewed_at, expires_at, meta_json) "
            "VALUES (?,?,?,?,?,?,?, 'active', ?,?,?,?)",
            (lease_id, resource_type, resource_key, holder_type, holder, run_id,
             fence, now, now, _expiry(seconds), jdumps(meta or {})))
    except sqlite3.IntegrityError:
        slo_metrics.note_lease(
            "conflict", resource_type=resource_type, resource_key=resource_key,
            kind="integrity")
        raise ConflictError(
            f"lease_held: {resource_type} {resource_key} was acquired concurrently")
    if commit:
        conn.commit()
    slo_metrics.note_lease(
        "acquired", resource_type=resource_type, resource_key=resource_key)
    return _row(conn.execute("SELECT * FROM leases WHERE id=?", (lease_id,)).fetchone()) or {}


def _credentials(row, *, owner=None, holder=None, run_id=None,
                 fence=None, fence_token=None) -> None:
    """Validate caller credentials against one lease row.

    ``owner``/``holder`` may name the role holder or the bound run id; the
    holder **type** (``role``/``run``/``path``) is never a valid owner. ``run_id``
    must match the bound run when supplied; ``fence``/``fence_token`` must match
    the monotonic fence. Omitting every credential keeps system/internal callers
    working, but any supplied credential is enforced.
    """
    if row is None:
        raise ConflictError("lease_not_active")
    resource_key = str(row["resource_key"] or "")
    expected_fence = fence if fence is not None else fence_token
    if expected_fence is not None:
        if int(expected_fence) != int(row["fence"]):
            slo_metrics.note_lease(
                "fence_violation", resource_type=row["resource_type"],
                resource_key=resource_key, kind="fence_mismatch",
                detail=f"token {expected_fence} != {row['fence']}")
            raise ConflictError(
                f"lease_fenced: {row['resource_type']} {resource_key} "
                "fence mismatch")
    caller_owner = owner if owner is not None else holder
    if caller_owner is not None:
        candidates = {
            str(row["holder"] or ""), str(row["run_id"] or ""),
        }
        if str(caller_owner) not in candidates:
            slo_metrics.note_lease(
                "owner_mismatch", resource_type=row["resource_type"],
                resource_key=resource_key, kind="owner_mismatch",
                detail=f"owner {caller_owner} != {row['holder']}/{row['run_id']}")
            raise ConflictError(
                f"lease_fenced: {row['resource_type']} {resource_key} "
                f"owner mismatch: {caller_owner}")
    if run_id is not None and row["run_id"]:
        if str(row["run_id"]) != str(run_id):
            slo_metrics.note_lease(
                "owner_mismatch", resource_type=row["resource_type"],
                resource_key=resource_key, kind="owner_mismatch",
                detail=f"run {run_id} != {row['run_id']}")
            raise ConflictError(
                f"lease_fenced: {row['resource_type']} {resource_key} "
                f"run changed: {row['run_id']}")


def _load_active(conn: sqlite3.Connection, lease_id: str, *,
                 operation: str, commit: bool) -> dict:
    """Load an active lease; persist expiry if its TTL already elapsed."""
    row = conn.execute("SELECT * FROM leases WHERE id=?", (lease_id,)).fetchone()
    if row is None or row["status"] != "active":
        slo_metrics.note_lease(
            operation, resource_type=(row["resource_type"] if row else None),
            resource_key=(row["resource_key"] if row else None),
            kind="not_active")
        if row is not None and row["status"] == "expired":
            raise ConflictError(
                f"lease_expired: {row['resource_type']} "
                f"{row['resource_key']} lease expired")
        raise ConflictError(f"lease_not_active: {lease_id}")
    _check_expiry(conn, row, commit=commit)
    return dict(row)


def _check_expiry(conn, row, *, commit: bool) -> None:
    if row["expires_at"] and row["expires_at"] <= now_iso():
        lease_id = row["id"]
        conn.execute(
            "UPDATE leases SET status='expired' WHERE id=? AND status='active'",
            (lease_id,))
        if commit:
            conn.commit()
        slo_metrics.note_lease(
            "expired", resource_type=row["resource_type"],
            resource_key=row["resource_key"], kind="lease_expired",
            detail=f"lease {lease_id} expired at {row['expires_at']}")
        raise ConflictError(
            f"lease_expired: {row['resource_type']} {row['resource_key']} "
            "lease expired")


def renew(conn: sqlite3.Connection, lease_id: str,
          ttl_seconds: float | None = None, *,
          owner: str | None = None, holder: str | None = None,
          run_id: str | None = None, fence: int | None = None,
          fence_token: int | None = None,
          commit: bool = True) -> dict:
    row = _load_active(conn, lease_id, operation="renew_rejected",
                       commit=commit)
    _credentials(row, owner=owner, holder=holder, run_id=run_id,
                 fence=fence, fence_token=fence_token)
    _extend(conn, row, ttl_seconds, commit=commit)
    return _row(conn.execute("SELECT * FROM leases WHERE id=?", (lease_id,)).fetchone()) or {}


def renew_step_in_batch(conn: sqlite3.Connection, row: sqlite3.Row) -> None:
    """The scheduler selected this active lease in its current write transaction."""
    if not conn.in_transaction or row["status"] != "active":
        raise ConflictError("lease_not_active")
    _check_expiry(conn, row, commit=False)
    _credentials(row, owner=row["owner"], run_id=row["step_run_id"], fence=row["fence_token"])
    _extend(conn, row, None, commit=False)


def _extend(conn, row, ttl_seconds, *, commit: bool) -> None:
    lease_id = row["id"]
    now = now_iso()
    cur = conn.execute(
        "UPDATE leases SET renewed_at=?, expires_at=? "
        "WHERE id=? AND status='active' AND fence=? AND holder IS ? AND run_id IS ?",
        (now, _expiry(_ttl(ttl_seconds)), lease_id, int(row["fence"]),
         row["holder"], row["run_id"]))
    if not cur.rowcount:
        slo_metrics.note_lease(
            "renew_rejected", resource_type=row["resource_type"],
            resource_key=row["resource_key"], kind="fence_cas")
        raise ConflictError(f"lease_fenced: {lease_id} changed while renewing")
    if commit:
        conn.commit()
    slo_metrics.note_lease(
        "renewed", resource_type=row["resource_type"],
        resource_key=row["resource_key"])


def reconcile_after_stall(conn: sqlite3.Connection, lease_id: str,
                          ttl_seconds: float | None = None, *,
                          owner: str | None = None, holder: str | None = None,
                          run_id: str | None = None, fence: int | None = None,
                          fence_token: int | None = None,
                          commit: bool = True) -> dict:
    """Re-activate an expired lease after a scheduler/host suspension stall.

    Normal :func:`renew` must reject expired leases. This explicit recovery
    path is only for a lease that is still the latest fence for its resource
    and is still bound to the same running step/run: a later holder could not
    have acquired it (no active lease and no higher fence), so re-granting the
    same fence preserves fencing invariants. Callers must supply evidence that
    the process/scheduler was suspended rather than the holder simply dying.
    """
    row = conn.execute(
        "SELECT * FROM leases WHERE id=?", (lease_id,)).fetchone()
    if row is None:
        raise ConflictError("lease_not_active")
    if str(row["status"]) not in ("active", "expired"):
        raise ConflictError(f"lease_not_active: {lease_id}")
    _credentials(row, owner=owner, holder=holder, run_id=run_id,
                 fence=fence, fence_token=fence_token)
    max_fence = conn.execute(
        "SELECT COALESCE(MAX(fence), 0) AS f FROM leases "
        "WHERE resource_type=? AND resource_key=?",
        (row["resource_type"], row["resource_key"])).fetchone()["f"]
    if int(max_fence) != int(row["fence"]):
        slo_metrics.note_lease(
            "fence_violation", resource_type=row["resource_type"],
            resource_key=row["resource_key"], kind="stall_reconcile_superseded")
        raise ConflictError(
            f"lease_fenced: {row['resource_type']} {row['resource_key']} "
            "fence superseded")
    other = conn.execute(
        "SELECT id FROM leases WHERE resource_type=? AND resource_key=? "
        "AND status='active' AND id<>? LIMIT 1",
        (row["resource_type"], row["resource_key"], lease_id)).fetchone()
    if other is not None:
        slo_metrics.note_lease(
            "conflict", resource_type=row["resource_type"],
            resource_key=row["resource_key"], kind="stall_reconcile_held")
        raise ConflictError(
            f"lease_held: {row['resource_type']} {row['resource_key']} "
            "is active")
    now = now_iso()
    try:
        cur = conn.execute(
            "UPDATE leases SET status='active', renewed_at=?, expires_at=? "
            "WHERE id=? AND fence=? AND status IN ('active','expired')",
            (now, _expiry(_ttl(ttl_seconds)), lease_id, int(row["fence"])))
    except sqlite3.IntegrityError as exc:
        raise ConflictError(
            f"lease_held: {row['resource_type']} {row['resource_key']} "
            "was acquired concurrently") from exc
    if not cur.rowcount:
        raise ConflictError(f"lease_fenced: {lease_id} changed while reconciling")
    if commit:
        conn.commit()
    slo_metrics.note_lease(
        "renewed", resource_type=row["resource_type"],
        resource_key=row["resource_key"], kind="stall_reconcile")
    return _row(conn.execute(
        "SELECT * FROM leases WHERE id=?", (lease_id,)).fetchone()) or {}


def release(conn: sqlite3.Connection, lease_id: str | None,
            status: str = "released", *,
            owner: str | None = None, holder: str | None = None,
            run_id: str | None = None, fence: int | None = None,
            fence_token: int | None = None,
            commit: bool = True, ignore_inactive: bool = False) -> None:
    if not lease_id:
        return
    row = conn.execute("SELECT * FROM leases WHERE id=?", (lease_id,)).fetchone()
    if row is None:
        return
    has_credentials = any(
        value is not None
        for value in (owner, holder, run_id, fence, fence_token))
    if has_credentials:
        if row["status"] != "active":
            slo_metrics.note_lease(
                "release_rejected", resource_type=row["resource_type"],
                resource_key=row["resource_key"], kind="not_active")
            if ignore_inactive:
                return
            if row["status"] == "expired":
                raise ConflictError(
                    f"lease_expired: {row['resource_type']} "
                    f"{row['resource_key']} lease expired")
            raise ConflictError(f"lease_not_active: {lease_id}")
        if row["expires_at"] and row["expires_at"] <= now_iso():
            conn.execute(
                "UPDATE leases SET status='expired' WHERE id=? AND status='active'",
                (lease_id,))
            if commit:
                conn.commit()
            slo_metrics.note_lease(
                "expired", resource_type=row["resource_type"],
                resource_key=row["resource_key"], kind="lease_expired")
            if ignore_inactive:
                return
            raise ConflictError(
                f"lease_expired: {row['resource_type']} {row['resource_key']} "
                "lease expired")
        _credentials(row, owner=owner, holder=holder, run_id=run_id,
                     fence=fence, fence_token=fence_token)
    cur = conn.execute(
        "UPDATE leases SET status=? WHERE id=? AND status='active'",
        (status, lease_id))
    if commit:
        conn.commit()
    if cur.rowcount:
        slo_metrics.note_lease(
            "released" if status == "released" else "expired",
            resource_type=row["resource_type"],
            resource_key=row["resource_key"],
            kind=status)


def complete(conn: sqlite3.Connection, lease_id: str, *,
             owner: str | None = None, holder: str | None = None,
             run_id: str | None = None, fence: int | None = None,
             fence_token: int | None = None,
             commit: bool = True) -> dict:
    """Mark an active lease completed after owner+fence validation."""
    row = _load_active(conn, lease_id, operation="complete_rejected",
                       commit=commit)
    _credentials(row, owner=owner, holder=holder, run_id=run_id,
                 fence=fence, fence_token=fence_token)
    cur = conn.execute(
        "UPDATE leases SET status='completed' "
        "WHERE id=? AND status='active' AND fence=?",
        (lease_id, int(row["fence"])))
    if not cur.rowcount:
        raise ConflictError(
            f"lease_fenced: {row['resource_type']} {row['resource_key']} "
            "changed while completing")
    if commit:
        conn.commit()
    slo_metrics.note_lease(
        "completed", resource_type=row["resource_type"],
        resource_key=row["resource_key"])
    return _row(conn.execute("SELECT * FROM leases WHERE id=?", (lease_id,)).fetchone()) or {}


def assert_step(conn: sqlite3.Connection, step: dict,
                run_id: str | None = None) -> None:
    """Validate the step lease/fence/owner when dispatched with one."""
    lease_id = step.get("lease_id")
    if not lease_id:
        return
    row = conn.execute("SELECT * FROM leases WHERE id=?", (lease_id,)).fetchone()
    resource_key = str(step.get("step_id") or "")
    if row is None or row["status"] != "active":
        slo_metrics.note_lease(
            "expired", resource_type="step", resource_key=resource_key,
            kind="step_inactive",
            detail=f"lease {lease_id} not active")
        raise ConflictError(f"lease_expired: step {step.get('step_id')} lease is not active")
    if row["expires_at"] and row["expires_at"] <= now_iso():
        conn.execute("UPDATE leases SET status='expired' WHERE id=?", (lease_id,))
        # 过期标记必须持久化：外层 lifecycle lock 的异常回滚不应把 expired 改回 active。
        conn.commit()
        slo_metrics.note_lease(
            "expired", resource_type="step", resource_key=resource_key,
            kind="step_expired",
            detail=f"lease {lease_id} expired at {row['expires_at']}")
        raise ConflictError(f"lease_expired: step {step.get('step_id')} lease expired")
    if int(step.get("fence_token") or 0) != int(row["fence"]):
        slo_metrics.note_lease(
            "fence_violation", resource_type="step", resource_key=resource_key,
            kind="fence_mismatch",
            detail=f"token {step.get('fence_token')} != {row['fence']}")
        raise ConflictError(f"lease_fenced: step {step.get('step_id')} fence mismatch")
    workflow_id = str(step.get("workflow_id") or "")
    if workflow_id and str(row["resource_key"]) != f"{workflow_id}:{resource_key}":
        slo_metrics.note_lease(
            "fence_violation", resource_type="step", resource_key=resource_key,
            kind="resource_mismatch",
            detail=f"lease key {row['resource_key']} != {workflow_id}:{resource_key}")
        raise ConflictError(
            f"lease_fenced: step {step.get('step_id')} lease resource mismatch")
    role = str(step.get("role_slug") or "")
    if role and row["holder"] and str(row["holder"]) != role:
        slo_metrics.note_lease(
            "owner_mismatch", resource_type="step", resource_key=resource_key,
            kind="owner_mismatch",
            detail=f"role {role} != holder {row['holder']}")
        raise ConflictError(
            f"lease_fenced: step {step.get('step_id')} owner mismatch")
    if run_id and row["run_id"] and str(row["run_id"]) != str(run_id):
        slo_metrics.note_lease(
            "owner_mismatch", resource_type="step", resource_key=resource_key,
            kind="owner_mismatch",
            detail=f"run {run_id} != {row['run_id']}")
        raise ConflictError(f"lease_fenced: step {step.get('step_id')} run changed")


def bind_run(conn: sqlite3.Connection, lease_id: str | None,
             run_id: str | None, *, owner: str | None = None,
             fence: int | None = None, commit: bool = False) -> None:
    if not lease_id or not run_id:
        return
    if owner is not None or fence is not None:
        row = conn.execute(
            "SELECT * FROM leases WHERE id=?", (lease_id,)).fetchone()
        if row is None or row["status"] != "active":
            raise ConflictError(f"lease_not_active: {lease_id}")
        _credentials(row, owner=owner, fence=fence)
    conn.execute("UPDATE leases SET run_id=? WHERE id=? AND status='active'",
                 (run_id, lease_id))
    if commit:
        conn.commit()


def reap_expired(conn: sqlite3.Connection, *, commit: bool = True) -> int:
    cur = conn.execute(
        "UPDATE leases SET status='expired' WHERE status='active' "
        "AND expires_at IS NOT NULL AND expires_at <= ?", (now_iso(),))
    if commit:
        conn.commit()
    count = int(cur.rowcount or 0)
    if count:
        slo_metrics.note_lease("reaped", kind="reap_expired", detail=str(count))
    return count


def for_workflow(conn: sqlite3.Connection, workflow_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM leases WHERE resource_type IN ('step','slice') "
        "AND resource_key LIKE ? ORDER BY acquired_at DESC",
        (f"{workflow_id}:%",)).fetchall()
    return [dict(r) for r in rows]


def for_task(conn: sqlite3.Connection, task_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM leases WHERE resource_type='path' AND resource_key LIKE ? "
        "ORDER BY acquired_at DESC", (f"{task_id}:%",)).fetchall()
    return [dict(r) for r in rows]


def normalize_path(path: str) -> str:
    value = str(path or "").strip().replace("\\", "/")
    if not value or value.startswith("/") or any(p == ".." for p in value.split("/")):
        raise ConflictError(f"unsafe path reservation: {path!r}")
    while value.startswith("./"):
        value = value[2:]
    return value


def _path_key(task_id: str, path: str) -> str:
    return f"{task_id}:{normalize_path(path)}"


def check_paths(conn: sqlite3.Connection, task_id: str, paths: list[str],
                holder: str | None = None) -> list[dict]:
    requested = [normalize_path(p) for p in paths]
    conflicts = []
    for row in for_task(conn, task_id):
        if row["status"] != "active":
            continue
        if row["expires_at"] and row["expires_at"] <= now_iso():
            continue
        if holder and row.get("holder") == holder:
            continue
        reserved = str(row["resource_key"]).split(":", 1)[1]
        for path in requested:
            if (path == reserved or path.startswith(reserved.rstrip("/") + "/")
                    or reserved.startswith(path.rstrip("/") + "/")):
                conflicts.append({"path": path, "reserved": reserved,
                                  "holder": row.get("holder"),
                                  "expires_at": row.get("expires_at")})
    return conflicts


def reserve_paths(conn: sqlite3.Connection, task_id: str, paths: list[str], *,
                  holder: str, ttl_seconds: float | None = None) -> list[dict]:
    unique = list(dict.fromkeys(normalize_path(p) for p in paths))
    if not unique:
        return []
    conflicts = check_paths(conn, task_id, unique, holder=holder)
    if conflicts:
        raise ConflictError(f"path_conflict: {conflicts[0]}")
    out = []
    try:
        for path in unique:
            out.append(acquire(
                conn, "path", _path_key(task_id, path), holder_type="role",
                holder=holder, ttl_seconds=ttl_seconds,
                meta={"task_id": task_id, "path": path}, commit=False))
    except ConflictError:
        for lease in out:
            release(conn, lease["id"], commit=False, owner=holder,
                    fence=lease.get("fence"))
        raise
    conn.commit()
    return out


def release_paths(conn: sqlite3.Connection, task_id: str, paths: list[str],
                  holder: str) -> int:
    count = 0
    for path in paths:
        row = active(conn, "path", _path_key(task_id, path))
        if row and row.get("holder") == holder:
            release(conn, row["id"], commit=False, owner=holder,
                    fence=row.get("fence"))
            count += 1
    conn.commit()
    return count
