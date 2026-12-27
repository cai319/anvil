"""Offline v5 rehearsal. The caller owns the snapshot and the transaction."""
from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict

from anvil.db.constants import _has_column
from anvil.db.queries import _SLICE_CYCLE_COMPAT_TABLES, _cycle_column
from anvil.db.v18x_expand import reconcile_execution_expand


# A deleted task ID can be allocated again. A matching ID is insufficient to
# assign an old row to the replacement task, even during offline staging.
_OWNERS = "SELECT id FROM tasks WHERE id<>'' EXCEPT SELECT task_id FROM audit WHERE action='delete'"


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
    reconciliation = Counter()
    review = set()
    unowned = []
    repaired = repairable = 0

    def record(table, tid, reason, count, *, check=False):
        if not count:
            return
        target = tables[table] if table else reconciliation
        target[reason] += count
        tasks[tid][reason] += count
        if check:
            review.add(tid)

    def flag(tid, reason, count):
        # Cross-cutting diagnostics overlap the table totals.
        record(None, tid, reason, count, check=True)

    # Keep one source of truth for the old-to-new column mapping. The normal
    # bootstrap helper commits, so it is unsuitable inside a rehearsal.
    for table, source in _SLICE_CYCLE_COMPAT_TABLES:
        target = _cycle_column(source)
        owner = {"tasks": "m.id", "task_dispatches": "m.source_task_id",
                 "workflow_steps": "(SELECT w.task_id FROM workflows w "
                                   "WHERE w.id=m.workflow_id)"}.get(table, "m.task_id")
        missing = f"COALESCE(m.{target}, '')=''"
        owned = f"{owner} IN ({_OWNERS})"
        if table == "tasks":
            owned += f" AND m.source_task_id IN ({_OWNERS})"
        eligible = f"m.{source}<>'' AND {missing} AND {owned}"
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
                    WHEN {missing} THEN CASE WHEN {owned} THEN 'mirror_missing'
                        ELSE 'mirror_owner_unresolved' END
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

    for tid, n in conn.execute("""
            SELECT w.task_id, count(*) FROM workflows w
            LEFT JOIN tasks t ON t.id=w.task_id WHERE t.id IS NULL GROUP BY 1"""):
        record("workflows", tid, "workflow_missing_task", n, check=True)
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
    # Some converted v5 databases include extra run coordinates. A shared
    # cycle key cannot disambiguate two physical Slices within one Loop.
    extra = "".join(
        f" AND (r.{field} IS NULL OR r.{field}=s.{field})"
        for field in ("slice_id", "cycle_id", "loop_item_id")
        if _has_column(conn, "runs", field))
    # session_slots.reap writes a physical Slice ID into slice_key and leaves
    # the slot for audit. Only this event type has that fallback semantics.
    for tid, reason, n in conn.execute(f"""
            SELECT e.task_id, CASE
              WHEN e.task_id IS NULL OR e.task_id NOT IN ({_OWNERS})
                THEN 'events_legacy_coordinate'
              WHEN e.execution_no IS NOT NULL
                AND (w.execution_no IS NULL OR e.execution_no<>w.execution_no)
                THEN 'events_legacy_coordinate'
              WHEN e.attempt_id IS NOT NULL AND e.attempt_id IS NOT e.run_id
                THEN 'events_legacy_coordinate'
              WHEN e.step_id IS NOT NULL AND e.step_id IS NOT s.slice_id
                AND e.step_id IS NOT s.step_id
                THEN 'events_legacy_coordinate'
              WHEN e.run_id IS NOT NULL AND NOT coalesce((
                r.task_id=e.task_id
                AND (e.workflow_id IS NULL OR e.workflow_id=r.workflow_id)
                AND (r.workflow_id IS NULL OR w.task_id=e.task_id)
                AND r.step_id IS s.slice_id
                AND (r.slice_key IS NULL OR r.slice_key=r.cycle_key)
                AND (s.slice_id IS NULL OR r.cycle_key IS NULL
                     OR r.cycle_key=coalesce(s.cycle_key,s.slice_id)) {extra}), 0)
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
              WHEN e.slice_id IS NOT NULL AND w.task_id=e.task_id
                AND e.slice_key IN (s.slice_id, s.cycle_key)
                AND (e.cycle_id IS NULL OR e.cycle_id=s.cycle_id)
                AND (e.loop_item_id IS NULL OR e.loop_item_id=s.loop_item_id)
                THEN 'events_confirmed_by_slice'
              WHEN e.slice_id IS NULL AND e.cycle_id IS NULL AND e.loop_item_id IS NULL
                AND r.cycle_key=e.slice_key
                THEN 'events_confirmed_by_run'
              ELSE 'events_legacy_coordinate' END, COUNT(*)
            FROM events e LEFT JOIN runs r ON r.id=e.run_id
            LEFT JOIN workflows w ON w.id=coalesce(e.workflow_id, r.workflow_id)
            LEFT JOIN workflow_slices s
              ON s.workflow_id=w.id AND s.slice_id=coalesce(e.slice_id,r.step_id)
            WHERE e.slice_key<>'' GROUP BY 1,2"""):
        record("events", tid, reason, n, check=reason == "events_legacy_coordinate")

    # run_delivery uses runs.step_id as the physical ID, even in a Loop.
    # This establishes coordinates only. It never retries a delivery.
    for tid, reason, n in conn.execute(f"""
            SELECT d.task_id, CASE WHEN
              ((d.status='delivered' AND trim(d.delivered_at)<>'' AND d.dropped_reason IS NULL) OR
               (d.status='dropped' AND trim(d.dropped_reason)<>'' AND d.delivered_at IS NULL))
              AND d.task_id IN ({_OWNERS}) AND d.task_id=r.task_id AND d.task_id=w.task_id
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

    # A missing Run requires external reconciliation even without a legacy
    # key, a local terminal status or an audit entry for the former task.
    for tid, n, overlap in conn.execute("""
            SELECT d.task_id, count(*), count(*) FILTER (WHERE d.slice_key<>'')
            FROM run_deliveries d
            LEFT JOIN runs r ON r.id=d.run_id WHERE r.id IS NULL GROUP BY 1"""):
        flag(tid, "delivery_missing_run", n)
        record(None, tid, "delivery_missing_run_with_legacy_key", overlap)

    # check_ledger.run_id may refer to a check job. Corroborate its scope
    # separately and retain *all* old ledger keys for review.
    for tid, reason, n in conn.execute(f"""
            SELECT l.task_id, CASE WHEN l.task_id IN ({_OWNERS})
              AND w.task_id=l.task_id AND w.execution_no=l.execution_no
              AND (l.step_id IS NULL OR l.step_id=s.slice_id)
              AND s.cycle_key=l.slice_key THEN 'check_scope_matched'
              ELSE 'check_scope_unresolved' END, count(*)
            FROM check_ledger l LEFT JOIN workflows w ON w.id=l.workflow_id
            LEFT JOIN workflow_slices s ON s.workflow_id=w.id
              AND s.slice_id=coalesce(l.scope_step_id,l.step_id)
            WHERE l.slice_key<>'' GROUP BY 1,2"""):
        record("check_ledger", tid, "check_ledger_legacy_coordinate", n, check=True)
        flag(tid, reason, n)

    # These fields have no guaranteed one-to-one cycle mirror on v5.
    for table, owner, field in (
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
    for (tid,) in conn.execute("SELECT DISTINCT task_id FROM audit WHERE action='delete'"):
        if tid in present:
            flag(tid, "task_id_reuse_risk", 1)
        elif tid is not None and tid in tasks:
            flag(tid, "missing_task_with_delete_audit", 1)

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
        "reconciliation": dict(reconciliation),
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
