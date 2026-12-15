"""Batched task status summaries for lobby cards (#449).

Keeps the workflow + latest-run-per-role read model in the service layer so
list reads stay O(1) in SQL and can be covered by bounded-query tests.
"""
from __future__ import annotations

import sqlite3


def status_summaries(conn: sqlite3.Connection, ids: list[str]) -> list[dict]:
    """Return ``[{task_id, workflow, run_statuses}]`` in ``ids`` order.

    Three grouped reads plus one chunked Slice-progress read; never one query
    per task or per historical row.
    """
    if not ids:
        return []
    placeholders = ",".join("?" for _ in ids)
    workflow_rows = conn.execute(
        f"""SELECT id, task_id, status FROM (
                SELECT id, task_id, status,
                       ROW_NUMBER() OVER (
                           PARTITION BY task_id
                           ORDER BY created_at DESC, rowid DESC) AS rn
                FROM workflows
                WHERE task_id IN ({placeholders})
            ) WHERE rn=1""", ids,
    ).fetchall()
    workflow_by_task = {row["task_id"]: row for row in workflow_rows}
    workflow_ids = [row["id"] for row in workflow_rows]
    steps_by_workflow: dict[str, list[dict]] = {wid: [] for wid in workflow_ids}
    if workflow_ids:
        wf_placeholders = ",".join("?" for _ in workflow_ids)
        for row in conn.execute(
                f"SELECT workflow_id, step_id, role_slug, status, "
                f"cycle_key, slice_kind, "
                f"recovery_count, next_retry_at FROM workflow_steps "
                f"WHERE workflow_id IN ({wf_placeholders}) ORDER BY rowid",
                workflow_ids,
        ).fetchall():
            steps_by_workflow[row["workflow_id"]].append({
                key: row[key] for key in (
                    "step_id", "role_slug", "status", "cycle_key",
                    "slice_kind", "recovery_count", "next_retry_at")
            })
    run_rows = conn.execute(
        f"""SELECT task_id, role_slug, status, started_at FROM (
                SELECT task_id, role_slug, status, started_at,
                       ROW_NUMBER() OVER (
                           PARTITION BY task_id, role_slug
                           ORDER BY COALESCE(started_at,'') DESC, rowid DESC) AS rn
                FROM runs
                WHERE task_id IN ({placeholders}) AND role_slug IS NOT NULL
            ) WHERE rn=1""", ids,
    ).fetchall()
    statuses_by_task: dict[str, dict[str, dict]] = {tid: {} for tid in ids}
    for row in run_rows:
        statuses_by_task[row["task_id"]][row["role_slug"]] = {
            "status": row["status"],
            "started_at": row["started_at"],
        }
    out = []
    from .. import slice_state
    progress_by_workflow = slice_state.summaries(conn, workflow_ids)
    for tid in ids:
        wf = workflow_by_task.get(tid)
        wf_summary = None
        if wf is not None:
            steps = steps_by_workflow.get(wf["id"], [])
            step_statuses = [
                step["status"] for step in steps
                if str(step.get("slice_kind") or "") != "loop_header"
            ]
            progress = progress_by_workflow.get(wf["id"]) or {
                "done_count": 0, "total_count": 0,
                "aggregate_status": "pending",
            }
            if progress["total_count"] == 0 and step_statuses:
                progress = slice_state.progress(step_statuses)
            wf_summary = {
                "id": wf["id"],
                "status": wf["status"],
                "steps": steps,
                **progress,
            }
        out.append({
            "task_id": tid,
            "workflow": wf_summary,
            "run_statuses": statuses_by_task.get(tid, {}),
        })
    return out
