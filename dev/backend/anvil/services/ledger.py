"""流程语义事件账本（append-only）。

状态表（workflows/workflow_steps/runs/tasks）仍是权威状态；events 只记录
流程语义变化，供时间线、指标、审计和执行档案消费。activities/audit 继续
保留为会话与治理投影，账本通过 source/source_id 支持幂等回填。
"""
from __future__ import annotations

import sqlite3

from .. import event_catalog, request_context
from ..event_catalog import EVENT_SCHEMA_VERSION
from ..util import jdumps, jloads, now_iso


ACTIVITY_ROLE_NULL = object()  # 显式写入 activities.role_slug=NULL（system 作者）


def _has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    try:
        return any(
            row[1] == column
            for row in conn.execute(f"PRAGMA table_info({table})"))
    except sqlite3.OperationalError:  # pragma: no cover - table absent
        return False


def _resolve_event_coords(
        conn: sqlite3.Connection, *,
        workflow_id: str | None, step_id: str | None,
        slice_id: str | None, cycle_id: str | None,
        loop_item_id: str | None, run_id: str | None,
        attempt_id: str | None) -> dict:
    """Project legacy step/slice_key into canonical event coordinates.

    ``slice_id`` is the execution identity and equals the legacy ``step_id``
    for pre-v1.8x rows (spec Appendix F.1). Cycle/loop are copied only from an
    unambiguous ``workflow_slices`` row; ``attempt_id`` is the work run id and
    is never set for reply runs.
    """
    slice_id = slice_id or step_id
    coords = {
        "slice_id": slice_id,
        "cycle_id": cycle_id,
        "loop_item_id": loop_item_id,
        "attempt_id": attempt_id,
    }
    if workflow_id and slice_id and (
            coords["cycle_id"] is None or coords["loop_item_id"] is None):
        try:
            row = conn.execute(
                "SELECT slice_id, cycle_id, loop_item_id FROM workflow_slices "
                "WHERE workflow_id=? AND slice_id=? LIMIT 1",
                (workflow_id, slice_id)).fetchone()
        except sqlite3.OperationalError:  # pragma: no cover - pre-#208 db
            row = None
        if row is not None:
            coords["slice_id"] = row["slice_id"] or slice_id
            if coords["cycle_id"] is None:
                coords["cycle_id"] = row["cycle_id"]
            if coords["loop_item_id"] is None:
                coords["loop_item_id"] = row["loop_item_id"]
    if coords["attempt_id"] is None and run_id:
        is_reply = False
        if _has_column(conn, "runs", "run_kind"):
            try:
                row = conn.execute(
                    "SELECT run_kind FROM runs WHERE id=?", (run_id,)).fetchone()
            except sqlite3.OperationalError:  # pragma: no cover
                row = None
            is_reply = row is not None and row["run_kind"] == "reply"
        if not is_reply:
            coords["attempt_id"] = run_id
    return coords


def _assert_canonical_event(
        event_type: str, *, payload: dict | None,
        coords: dict) -> None:
    """Fail closed when an event would publish a forbidden legacy name.

    Full required-coordinate/payload validation is available through
    :func:`publish_event`; ordinary legacy emit sites only need the forbidden
    checks so the expand phase does not break old callers.
    """
    spec = event_catalog.spec_for(event_type)
    if spec is None:
        return
    payload = payload or {}
    for key in spec.forbidden_payload():
        if key in payload:
            raise event_catalog.EventContractError(
                f"{event_type} ({spec.surface}) must not publish {key!r}")
    for key in spec.forbidden_coordinates():
        if coords.get(key):
            raise event_catalog.EventContractError(
                f"{spec.surface} event {event_type} must not carry {key!r}")


def emit(conn: sqlite3.Connection, event_type: str, *,
         task_id: str | None = None,
         workflow_id: str | None = None,
         execution_no: int | None = None,
         step_id: str | None = None,
         slice_key: str | None = None,
         run_id: str | None = None,
         # v1.8x canonical coordinates (#231). ``step_id`` remains the legacy
         # definition coordinate and a write-only alias during the expand.
         slice_id: str | None = None,
         cycle_id: str | None = None,
         loop_item_id: str | None = None,
         attempt_id: str | None = None,
         event_schema_version: int = EVENT_SCHEMA_VERSION,
         strict: bool = False,
         actor_type: str = "system",
         actor: str | None = None,
         payload: dict | None = None,
         causation_id: int | None = None,
         correlation_id: str | None = None,
         source: str | None = None,
         source_id: int | None = None,
         mirror_activity: bool = False,
         activity_kind: str | None = None,
         activity_role: str | None = None,
         visibility: str | None = None,
         mirror_audit: bool = False,
         audit_action: str | None = None,
         coords_resolved: bool = False) -> int:
    """写入一条事件；可选同步写 activities 旧投影。

    The published surface is canonical: ``slice_id``/``cycle_id``/
    ``loop_item_id``/``attempt_id`` are persisted and returned, while the
    legacy ``step_id``/``slice_key`` arguments are only mapped into
    compatibility columns. ``strict=True`` (or :func:`publish_event`) runs the
    full catalog validation (required coordinates + payload schema).

    ``coords_resolved=True`` tells the writer that the caller already resolved
    canonical coordinates (including an intentional ``None`` cycle/loop for a
    flat Slice), so no per-event lookup is needed (batch dispatch commit).
    """
    if correlation_id is None:
        correlation_id = request_context.get_request_id()
    if coords_resolved:
        coords = {
            "slice_id": slice_id or step_id,
            "cycle_id": cycle_id,
            "loop_item_id": loop_item_id,
            "attempt_id": attempt_id,
        }
        if coords["attempt_id"] is None and run_id:
            coords["attempt_id"] = run_id
    else:
        coords = _resolve_event_coords(
            conn, workflow_id=workflow_id, step_id=step_id, slice_id=slice_id,
            cycle_id=cycle_id, loop_item_id=loop_item_id, run_id=run_id,
            attempt_id=attempt_id)
    spec = event_catalog.spec_for(event_type)
    if spec is not None and spec.surface == "definition":
        # Definition events keep step_id (a definition node) but must not
        # carry physical execution coordinates.
        coords.update(slice_id=None, cycle_id=None, loop_item_id=None,
                      attempt_id=None)
    if strict:
        event_catalog.validate_event(
            event_type, payload=payload,
            coordinates={**coords, "task_id": task_id,
                         "workflow_id": workflow_id,
                         "run_id": run_id, "step_id": step_id})
    else:
        _assert_canonical_event(event_type, payload=payload, coords=coords)
    now = now_iso()
    cur = conn.execute(
        "INSERT INTO events (ts, event_type, task_id, workflow_id, execution_no, "
        "step_id, slice_key, run_id, actor_type, actor, causation_id, correlation_id, "
        "source, source_id, payload_json, slice_id, cycle_id, loop_item_id, "
        "attempt_id, schema_version) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (now, event_type, task_id, workflow_id, execution_no, step_id, slice_key,
         run_id, actor_type, actor, causation_id, correlation_id, source, source_id,
         jdumps(payload or {}), coords["slice_id"], coords["cycle_id"],
         coords["loop_item_id"], coords["attempt_id"],
         int(event_schema_version)),
    )
    event_id = int(cur.lastrowid)
    if mirror_activity:
        role_value = (
            None if activity_role is ACTIVITY_ROLE_NULL else
            (activity_role or (actor if actor_type == "role" else "workflow")))
        from .visibility import default_activity_visibility, normalize
        vis = normalize(
            visibility,
            default=default_activity_visibility(
                step_id=step_id, cycle_key=slice_key))
        conn.execute(
            "INSERT INTO activities (task_id, role_slug, run_id, kind, payload_json, "
            "created_at, event_id, workflow_id, step_id, cycle_key, execution_no, "
            "visibility) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (task_id, role_value,
             run_id, activity_kind or event_type.split(".", 1)[0], jdumps(payload or {}),
             now, event_id, workflow_id, step_id, slice_key, execution_no, vis),
        )
    if mirror_audit:
        cur_audit = conn.execute(
            "INSERT INTO audit (role_slug, task_id, action, payload_json, created_at) "
            "VALUES (?,?,?,?,?)",
            (actor, task_id, audit_action or event_type, jdumps(payload or {}), now),
        )
        conn.execute(
            "UPDATE events SET source='audit', source_id=? WHERE id=?",
            (int(cur_audit.lastrowid), event_id),
        )
    return event_id


def publish_event(conn: sqlite3.Connection, event_type: str, *,
                  task_id: str | None = None,
                  workflow_id: str | None = None,
                  slice_id: str | None = None,
                  cycle_id: str | None = None,
                  loop_item_id: str | None = None,
                  logical_step_id: str | None = None,
                  run_id: str | None = None,
                  attempt_id: str | None = None,
                  payload: dict | None = None,
                  **kwargs) -> int:
    """Canonical publish entry point for v1.8x event types.

    Runs the full catalog validation (required coordinates + payload schema)
    before writing. New code should prefer this over the legacy ``emit``;
    existing v1.7x call sites continue to use ``emit`` during the expand.
    """
    coords = {
        "task_id": task_id,
        "workflow_id": workflow_id,
        "slice_id": slice_id,
        "cycle_id": cycle_id,
        "loop_item_id": loop_item_id,
        "logical_step_id": logical_step_id,
        "run_id": run_id,
        "attempt_id": attempt_id,
    }
    event_catalog.validate_event(event_type, payload=payload,
                                 coordinates=coords)
    return emit(conn, event_type, task_id=task_id, workflow_id=workflow_id,
                slice_id=slice_id, cycle_id=cycle_id,
                loop_item_id=loop_item_id, run_id=run_id,
                attempt_id=attempt_id, payload=payload, strict=True,
                **kwargs)


def _row(r: sqlite3.Row) -> dict:
    """Project an event row onto the canonical published surface.

    Execution events expose ``slice_id``/``cycle_id``/``loop_item_id``/
    ``attempt_id`` and never ``step_id``/``slice_key``. Definition events keep
    ``step_id`` (a definition node, clearly separated from execution).
    """
    d = dict(r)
    payload = jloads(d.pop("payload_json", "{}"), {})
    surface = event_catalog.surface_for(d.get("event_type"))
    out = {
        "id": d.get("id"),
        "ts": d.get("ts"),
        "event_type": d.get("event_type"),
        "event_schema_version": int(d.get("schema_version") or 1),
        "task_id": d.get("task_id"),
        "workflow_id": d.get("workflow_id"),
        "execution_no": d.get("execution_no"),
        "run_id": d.get("run_id"),
        "slice_id": d.get("slice_id"),
        "cycle_id": d.get("cycle_id"),
        "loop_item_id": d.get("loop_item_id"),
        "attempt_id": d.get("attempt_id"),
        "actor_type": d.get("actor_type"),
        "actor": d.get("actor"),
        "causation_id": d.get("causation_id"),
        "correlation_id": d.get("correlation_id"),
        "source": d.get("source"),
        "source_id": d.get("source_id"),
        "payload": payload,
    }
    if surface == "definition":
        out["step_id"] = d.get("step_id")
    return out


def list_task_events(conn: sqlite3.Connection, task_id: str, *,
                     after_id: int = 0, limit: int = 100,
                     kinds: list[str] | None = None,
                     workflow_id: str | None = None) -> dict:
    limit = max(1, min(int(limit), 500))
    clauses = ["task_id=?", "id>?"]
    params: list = [task_id, int(after_id or 0)]
    if workflow_id:
        clauses.append("workflow_id=?")
        params.append(workflow_id)
    if kinds:
        clauses.append("(" + " OR ".join("event_type LIKE ?" for _ in kinds) + ")")
        params.extend(f"{k}%" for k in kinds)
    q = ("SELECT * FROM events WHERE " + " AND ".join(clauses) +
         " ORDER BY id LIMIT ?")
    rows = conn.execute(q, (*params, limit + 1)).fetchall()
    has_more = len(rows) > limit
    rows = rows[:limit]
    return {
        "items": [_row(r) for r in rows],
        "next_after_id": rows[-1]["id"] if rows else int(after_id or 0),
        "has_more": has_more,
    }


def list_events(conn: sqlite3.Connection, *, task_id: str | None = None,
                workflow_id: str | None = None, event_type: str | None = None,
                after_id: int = 0, limit: int = 100) -> dict:
    limit = max(1, min(int(limit), 500))
    clauses = ["id>?"]
    params: list = [int(after_id or 0)]
    if task_id:
        clauses.append("task_id=?")
        params.append(task_id)
    if workflow_id:
        clauses.append("workflow_id=?")
        params.append(workflow_id)
    if event_type:
        clauses.append("event_type=?")
        params.append(event_type)
    rows = conn.execute(
        "SELECT * FROM events WHERE " + " AND ".join(clauses) +
        " ORDER BY id LIMIT ?", (*params, limit + 1)).fetchall()
    has_more = len(rows) > limit
    rows = rows[:limit]
    return {
        "items": [_row(r) for r in rows],
        "next_after_id": rows[-1]["id"] if rows else int(after_id or 0),
        "has_more": has_more,
    }


def _activity_event_type(kind: str, payload: dict) -> str:
    if kind in ("step", "run"):
        status = str(payload.get("status") or "").strip()
        return f"{kind}.{status}" if status else kind
    if kind in ("comment", "mention"):
        event = str(payload.get("event") or "").strip()
        return f"message.{event or kind}"
    return kind


def _payload_json(payload) -> str:
    if payload is None:
        return "{}"
    if isinstance(payload, str):
        return payload or "{}"
    return jdumps(payload)


def emit_activity(conn: sqlite3.Connection, *, kind: str,
                  task_id: str | None = None, role_slug: str | None = None,
                  payload=None, now: str | None = None,
                  run_id: str | None = None,
                  workflow_id: str | None = None,
                  step_id: str | None = None,
                  slice_key: str | None = None,
                  execution_no: int | None = None,
                  visibility: str | None = None) -> int:
    """activities 的唯一写者：先写 events，再写带 event_id 的投影。

    activities 仍是会话时间线的权威投影；events 是全局 append-only 事实账本。
    """
    stamp = now or now_iso()
    payload_json = _payload_json(payload)
    event_type = _activity_event_type(kind, jloads(payload_json, {}))
    coords = _resolve_event_coords(
        conn, workflow_id=workflow_id, step_id=step_id, slice_id=None,
        cycle_id=None, loop_item_id=None, run_id=run_id, attempt_id=None)
    # Humans are ``actor_type=human`` (never a role_slug); system pseudo-actors
    # (workflow/system) stay system. See v1.8x #48.
    actor_type = (
        "human" if role_slug == "human"
        else "role" if role_slug and role_slug not in ("workflow", "system")
        else "system")
    cur = conn.execute(
        "INSERT INTO events (ts, event_type, task_id, workflow_id, execution_no, "
        "step_id, slice_key, run_id, actor_type, actor, payload_json, slice_id, "
        "cycle_id, loop_item_id, attempt_id, schema_version) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (stamp, event_type, task_id, workflow_id, execution_no, step_id,
         slice_key, run_id, actor_type, role_slug, payload_json,
         coords["slice_id"], coords["cycle_id"], coords["loop_item_id"],
         coords["attempt_id"], EVENT_SCHEMA_VERSION),
    )
    event_id = int(cur.lastrowid)
    from .visibility import default_activity_visibility, normalize
    vis = normalize(
        visibility,
        default=default_activity_visibility(step_id=step_id, cycle_key=slice_key))
    cur = conn.execute(
        "INSERT INTO activities (task_id, role_slug, run_id, kind, payload_json, "
        "created_at, event_id, workflow_id, step_id, cycle_key, execution_no, "
        "visibility) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (task_id, role_slug, run_id, kind, payload_json, stamp, event_id,
         workflow_id, step_id, slice_key, execution_no, vis),
    )
    return int(cur.lastrowid)


_UNSET_EVENT_TASK = object()


def emit_audit(conn: sqlite3.Connection, *, role_slug: str | None,
               task_id: str | None, action: str, payload=None,
               now: str | None = None,
               event_task_id=_UNSET_EVENT_TASK) -> int:
    """audit 的唯一写者：写 audit 后同步 events（source='audit' 幂等回链）。

    `event_task_id` 默认与 audit 的 task_id 一致；任务删除审计需要保留 tombstone
    但不能再把已删除的 task_id 写回 events 时显式传 None。
    """
    stamp = now or now_iso()
    payload_json = _payload_json(payload)
    cur = conn.execute(
        "INSERT INTO audit (role_slug, task_id, action, payload_json, created_at) "
        "VALUES (?,?,?,?,?)",
        (role_slug, task_id, action, payload_json, stamp),
    )
    audit_id = int(cur.lastrowid)
    actor_type = ("human" if role_slug == "human"
                  else "role" if role_slug else "system")
    event_task = task_id if event_task_id is _UNSET_EVENT_TASK else event_task_id
    conn.execute(
        "INSERT INTO events (ts, event_type, task_id, actor_type, actor, source, "
        "source_id, payload_json, schema_version) VALUES (?,?,?,?,?,?,?,?,?)",
        (stamp, f"audit.{action}", event_task, actor_type, role_slug, "audit",
         audit_id, payload_json, EVENT_SCHEMA_VERSION),
    )
    return audit_id


def backfill(conn: sqlite3.Connection) -> int:
    """把历史 activities/audit 幂等回填到 events。返回新增数量。"""
    added = 0
    for r in conn.execute(
        "SELECT id, task_id, role_slug, run_id, kind, payload_json, created_at "
        "FROM activities WHERE event_id IS NULL ORDER BY id"
    ).fetchall():
        payload = jloads(r["payload_json"], {})
        event_type = _activity_event_type(str(r["kind"]), payload)
        cur = conn.execute(
            "INSERT OR IGNORE INTO events (ts, event_type, task_id, run_id, actor_type, "
            "actor, source, source_id, payload_json) VALUES (?,?,?,?,?,?,?,?,?)",
            (r["created_at"], event_type, r["task_id"], r["run_id"],
             "role" if r["role_slug"] and r["role_slug"] not in ("workflow", "human", "system") else "system",
             r["role_slug"], "activity", r["id"], jdumps(payload)),
        )
        if cur.rowcount:
            added += 1
    for r in conn.execute(
        "SELECT id, task_id, role_slug, action, payload_json, created_at "
        "FROM audit ORDER BY id"
    ).fetchall():
        payload = jloads(r["payload_json"], {})
        cur = conn.execute(
            "INSERT OR IGNORE INTO events (ts, event_type, task_id, actor_type, actor, "
            "source, source_id, payload_json) VALUES (?,?,?,?,?,?,?,?)",
            (r["created_at"], f"audit.{r['action']}", r["task_id"],
             "human" if r["role_slug"] == "human" else "role", r["role_slug"],
             "audit", r["id"], jdumps(payload)),
        )
        if cur.rowcount:
            added += 1
    conn.commit()
    return added


def backfill_once(conn: sqlite3.Connection) -> int:
    try:
        marker = conn.execute(
            "SELECT value FROM settings WHERE key='schema.events_backfill_v1'"
        ).fetchone()
        if marker:
            return 0
        added = backfill(conn)
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            ("schema.events_backfill_v1", "1", now_iso()),
        )
        conn.commit()
        return added
    except sqlite3.OperationalError:
        return 0
