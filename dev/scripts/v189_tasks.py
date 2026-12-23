"""Offline v5 rehearsal. The caller owns the snapshot and the transaction."""
from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict

from anvil.db.constants import _has_column
from anvil.db.queries import _SLICE_CYCLE_COMPAT_TABLES, _cycle_column
from anvil.db.v18x_expand import reconcile_execution_expand


def _unowned_sources(conn: sqlite3.Connection) -> dict:
    """Inventory detached history, including intentionally retained audit rows."""
    result = {}
    for (table,) in conn.execute("""
            SELECT m.name FROM sqlite_schema m
            JOIN pragma_table_info(m.name) p ON p.name='workflow_id'
            WHERE m.type='table' AND m.name NOT IN
              ('migration_quarantine', 'workflow_shadow_quarantine')
            ORDER BY m.name"""):
        # Only catalog identifiers are interpolated, always as quoted names.
        quoted = table.replace('"', '""')
        workflows, rows = conn.execute(f"""
            SELECT count(distinct r.workflow_id), count(*)
            FROM "{quoted}" r LEFT JOIN workflows w ON w.id=r.workflow_id
            WHERE r.workflow_id<>'' AND w.id IS NULL""").fetchone()
        if rows:
            result[table] = {"workflows": workflows, "rows": rows}
    return result


def inspect_tasks(conn: sqlite3.Connection, *, apply: bool) -> dict:
    """Account for legacy references without exporting payloads or guessing IDs.

    Only documented, empty cycle mirrors can be populated on an isolated copy.
    A review flag blocks dropping old columns. It never authorizes removing a
    task or changing a grant, historical event, delivery or execution state.
    """
    if apply and not conn.in_transaction:
        raise ValueError("begin an explicit transaction on the staging copy")
    tables = defaultdict(Counter)
    tasks = defaultdict(Counter)
    review = set()
    unowned = []
    repaired = repairable = 0

    def record(table, tid, reason, count, *, check=False):
        if not count:
            return
        tables[table][reason] += count
        tasks[tid][reason] += count
        if check:
            review.add(tid)

    # Keep one source of truth for the old-to-new column mapping. The normal
    # bootstrap helper commits, so it is unsuitable inside a rehearsal.
    for table, source in _SLICE_CYCLE_COMPAT_TABLES:
        target = _cycle_column(source)
        owner = {"tasks": "id", "task_dispatches": "source_task_id",
                 "workflow_steps": "(SELECT w.task_id FROM workflows w "
                                   "WHERE w.id=m.workflow_id)"}.get(table, "task_id")
        missing = f"COALESCE(m.{target}, '')=''"
        eligible = f"m.{source}<>'' AND {missing}"
        special = ""
        if table == "role_task_sessions":
            # Per-Slice sessions store the physical Slice ID in the old key.
            special = f"""WHEN COALESCE(m.slice_id,'')<>'' THEN CASE
                WHEN m.slice_id=m.{source} AND NOT ({missing}) THEN 'session_slice'
                ELSE 'session_ambiguous' END"""
            eligible += " AND COALESCE(m.slice_id,'')=''"
        elif table == "workflow_steps":
            # Updating this projection can propagate stale fields via triggers.
            special = f"WHEN {missing} THEN 'projection_ambiguous'"
            eligible = "0"
        elif table == "role_inbox_cursors":
            # A key collision must not collapse independent read watermarks.
            collision = f"""EXISTS (SELECT 1 FROM role_inbox_cursors other
                WHERE other.role_slug=m.role_slug AND other.task_id=m.task_id
                AND other.cycle_key=m.{source})"""
            special = f"WHEN {missing} AND {collision} THEN 'cursor_collision'"
            eligible += f" AND NOT {collision}"

        expected = 0
        for tid, kind, n in conn.execute(f"""
                SELECT {owner}, CASE {special}
                    WHEN {missing} THEN 'mirror_missing'
                    WHEN m.{target}=m.{source} THEN 'mirror_equal'
                    ELSE 'mirror_conflict' END, COUNT(*)
                FROM {table} m WHERE m.{source}<>'' GROUP BY 1,2"""):
            if kind == "mirror_missing":
                expected += n
                if apply:
                    kind = "mirror_repaired"
            record(table, tid, kind, n, check=kind not in {
                "mirror_equal", "mirror_missing", "mirror_repaired", "session_slice"})
        repairable += expected
        if apply and expected:
            changed = conn.execute(
                f"UPDATE {table} AS m SET {target}=m.{source} WHERE {eligible}"
            ).rowcount
            if changed != expected:
                raise RuntimeError(f"mirror count changed during rehearsal: {table}")
            repaired += changed

    for wid, tid in conn.execute("""
            SELECT ids.wid, w.task_id FROM (
                SELECT workflow_id AS wid FROM workflow_steps
                UNION SELECT workflow_id FROM workflow_slices
            ) ids LEFT JOIN workflows w ON w.id=ids.wid"""):
        parity = reconcile_execution_expand(conn, wid)
        record("workflow_steps", tid, "step_checked", parity["old_count"])
        for name in ("missing_in_shadow", "extra_in_shadow", "projection_drift"):
            record("workflow_steps", tid, name, len(parity[name]), check=True)
        if tid is None:
            unowned.append({"workflow_id": wid, "steps": parity["old_count"],
                            "slices": parity["new_count"]})
            record("workflow_steps", tid, "workflow_unowned", 1, check=True)
    for tid, n in conn.execute("""
            SELECT w.task_id, COUNT(*) FROM workflow_steps s
            LEFT JOIN workflows w ON w.id=s.workflow_id
            WHERE s.slice_kind='loop_header' GROUP BY w.task_id"""):
        record("workflow_steps", tid, "loop_header_preserved", n)

    for tid, valid, n in conn.execute("""
            SELECT rv.task_id, t.id IS NOT NULL AND r.slug IS NOT NULL, COUNT(*)
            FROM task_reviewers rv LEFT JOIN tasks t ON t.id=rv.task_id
            LEFT JOIN roles r ON r.slug=rv.role_slug GROUP BY 1,2"""):
        record("task_reviewers", tid, "reviewer_preserved" if valid else
               "reviewer_unresolved", n, check=not valid)

    # A matched old key is corroborated, never used to guess a new ID.
    # An explicit Slice must agree with its workflow and all available
    # execution coordinates. A run alone can explain an unscoped event.
    # Some converted v5 databases include an extra run coordinate.
    run_slice = "r.slice_id" if _has_column(conn, "runs", "slice_id") else "NULL"
    # session_slots.reap writes a physical Slice ID into slice_key and leaves
    # the slot for audit. Only this event type has that fallback semantics.
    for tid, reason, n in conn.execute(f"""
            SELECT e.task_id, CASE
              WHEN e.execution_no IS NOT NULL
                AND (w.execution_no IS NULL OR e.execution_no<>w.execution_no)
                THEN 'events_legacy_coordinate'
              WHEN e.attempt_id IS NOT NULL AND e.attempt_id IS NOT e.run_id
                THEN 'events_legacy_coordinate'
              WHEN e.event_type='context_slot.reaped' AND e.actor_type='system'
                AND e.step_id IS NULL AND e.slice_id IS NULL AND e.run_id IS NULL
                AND e.attempt_id IS NULL AND e.cycle_id IS NULL AND e.loop_item_id IS NULL
                AND w.task_id=e.task_id AND EXISTS (
                  SELECT 1 FROM context_slots c JOIN workflow_slices physical
                    ON physical.workflow_id=c.workflow_id AND physical.slice_id=c.slice_id
                  WHERE c.slot_id=CASE WHEN json_valid(e.payload_json)
                                       THEN json_extract(e.payload_json,'$.slot_id') END
                    AND c.task_id=e.task_id AND c.workflow_id=e.workflow_id
                    AND c.status='reaped' AND c.scope='slice' AND c.slice_id=e.slice_key
                    AND c.role_slug=physical.role_slug
                    AND c.cycle_key=coalesce(physical.cycle_key,physical.slice_id)
                    AND (c.cycle_id IS NULL OR c.cycle_id=physical.cycle_id)
                    AND (c.loop_item_id IS NULL OR c.loop_item_id=physical.loop_item_id)
                    AND CASE WHEN json_valid(e.payload_json) THEN
                        json_extract(e.payload_json,'$.reason')='ttl_expired' AND
                        json_extract(e.payload_json,'$.scope')=c.scope AND
                        json_extract(e.payload_json,'$.role_slug')=c.role_slug END)
                THEN 'events_confirmed_by_slot'
              WHEN w.task_id=e.task_id AND e.slice_key IN (s.slice_id, s.cycle_key)
                AND (e.cycle_id IS NULL OR e.cycle_id=s.cycle_id)
                AND (e.loop_item_id IS NULL OR e.loop_item_id=s.loop_item_id)
                AND (e.run_id IS NULL OR (r.task_id=e.task_id
                     AND r.workflow_id=e.workflow_id
                     AND ({run_slice} IS NULL OR {run_slice}=s.slice_id)))
                THEN 'events_confirmed_by_slice'
              WHEN e.slice_id IS NULL AND e.cycle_id IS NULL AND e.loop_item_id IS NULL
                AND r.task_id=e.task_id AND r.cycle_key=e.slice_key
                AND (e.workflow_id IS NULL OR
                     (e.workflow_id=r.workflow_id AND w.task_id=e.task_id))
                THEN 'events_confirmed_by_run'
              ELSE 'events_legacy_coordinate' END, COUNT(*)
            FROM events e LEFT JOIN runs r ON r.id=e.run_id
            LEFT JOIN workflows w ON w.id=coalesce(e.workflow_id, r.workflow_id)
            LEFT JOIN workflow_slices s
              ON s.workflow_id=e.workflow_id AND s.slice_id=e.slice_id
            WHERE e.slice_key<>'' GROUP BY 1,2"""):
        record("events", tid, reason, n, check=reason == "events_legacy_coordinate")

    # run_delivery uses runs.step_id as the physical ID, even in a Loop.
    # This establishes coordinates only. It never retries a delivery.
    extra = "".join(
        f" AND (r.{field} IS NULL OR r.{field}=s.{field})"
        for field in ("slice_id", "cycle_id", "loop_item_id")
        if _has_column(conn, "runs", field))
    for tid, reason, n in conn.execute(f"""
            SELECT d.task_id, CASE WHEN
              ((d.status='delivered' AND trim(d.delivered_at)<>'' AND d.dropped_reason IS NULL) OR
               (d.status='dropped' AND trim(d.dropped_reason)<>'' AND d.delivered_at IS NULL))
              AND d.task_id=r.task_id AND d.task_id=w.task_id
              AND d.role_slug=r.role_slug AND d.role_slug=s.role_slug
              AND d.stage IS r.stage AND d.slice_id=r.step_id
              AND d.slice_key=r.cycle_key AND (r.slice_key IS NULL OR r.slice_key=d.slice_key)
              AND d.slice_key=coalesce(s.cycle_key,s.slice_id) {extra}
              THEN 'delivery_confirmed_by_run'
              ELSE 'run_deliveries_legacy_coordinate' END, COUNT(*)
            FROM run_deliveries d LEFT JOIN runs r ON r.id=d.run_id
            LEFT JOIN workflows w ON w.id=r.workflow_id
            LEFT JOIN workflow_slices s ON s.workflow_id=w.id AND s.slice_id=d.slice_id
            WHERE d.slice_key<>'' GROUP BY 1,2"""):
        record("run_deliveries", tid, reason, n, check=reason != "delivery_confirmed_by_run")

    # These fields have no guaranteed one-to-one cycle mirror on v5.
    for table, owner, field in (
        ("check_ledger", "task_id", "slice_key"),
        ("wake_requests", "task_id", "slice_key"),
        ("role_sessions", "current_task_id", "current_slice_key"),
        ("decision_requests", "task_id", "loop_id"),
        ("role_task_sessions", "task_id", "loop_id"),
    ):
        for tid, n in conn.execute(
                f"SELECT {owner}, COUNT(*) FROM {table} WHERE {field}<>'' GROUP BY 1"):
            record(table, tid, f"{table}_legacy_coordinate", n, check=True)

    unowned_sources = _unowned_sources(conn)
    if unowned_sources:
        review.add(None)
        tasks[None]["detached_sources"] = len(unowned_sources)
    present = {row[0] for row in conn.execute("SELECT id FROM tasks")}
    missing = sorted(tid for tid in tasks if tid is not None and tid not in present)
    review.update(missing)

    def status(tid, counts):
        if tid in review:
            return "review"
        if counts["mirror_repaired"]:
            return "repaired"
        if counts["mirror_missing"]:
            return "ready"
        return "preserved"

    return {
        "tables": {table: dict(counts) for table, counts in tables.items()},
        "tasks": [{"task_id": tid, "status": status(tid, tasks[tid]),
                   "reasons": dict(tasks[tid])}
                  for tid in sorted(tasks, key=lambda value: (value is None, value))],
        "unowned_workflows": unowned,
        "unowned_sources": unowned_sources,
        "missing_task_ids": missing,
        "review_count": len(review),
        "repairable_count": repairable,
        "repaired_count": repaired,
    }
