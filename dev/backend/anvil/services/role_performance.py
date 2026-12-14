"""Deterministic role performance ledger (v1.85).

One interface, many consumers: candidate preview, promotion gate, SOAKING
rollback and the Evolution UI all read ``performance(conn, role, ...)`` instead
of each computing "success" from a different table.

Signals are intentionally task/step based, not LLM judged. Hidden replay
evaluation remains an optional adapter behind this seam.
"""
from __future__ import annotations

import sqlite3


def _rate(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 4) if denominator else 0.0


def _runs(conn: sqlite3.Connection, role: str, *, version: int | None,
          since: str | None, until: str | None) -> list[dict]:
    # #339: unpinned/migration runs cannot be attributed to a Role version and
    # are excluded from performance, promotion and rollback evidence.
    clauses = ["role_slug=?", "COALESCE(role_snapshot_status, '') != 'unpinned'"]
    params: list[object] = [role]
    if version is not None:
        clauses.append("role_space_version=?")
        params.append(int(version))
    if since:
        clauses.append("COALESCE(started_at, '') >= ?")
        params.append(since)
    if until:
        clauses.append("COALESCE(started_at, '') <= ?")
        params.append(until)
    rows = conn.execute(
        "SELECT id, task_id, status FROM runs WHERE " + " AND ".join(clauses),
        params,
    ).fetchall()
    return [dict(row) for row in rows]


def performance(conn: sqlite3.Connection, role: str, *,
                version: int | None = None,
                since: str | None = None,
                until: str | None = None) -> dict:
    """Return one bounded performance snapshot for a role (optionally a version).

    ``version`` matches ``runs.role_space_version``; omitting it aggregates the
    role's whole history in the window. ``since``/``until`` are ISO strings on
    ``runs.started_at``.
    """
    runs = _runs(conn, role, version=version, since=since, until=until)
    run_ids = [str(row["id"]) for row in runs]
    task_ids = sorted({str(row["task_id"]) for row in runs if row["task_id"]})

    task_status: list[str] = []
    review_rejected = 0
    if task_ids:
        marks = ",".join("?" * len(task_ids))
        rows = conn.execute(
            f"SELECT id, status, review_rejected_at FROM tasks WHERE id IN ({marks})",
            task_ids,
        ).fetchall()
        task_status = [str(row["status"]) for row in rows]
        review_rejected = sum(1 for row in rows if row["review_rejected_at"])

    step_total = 0
    step_failed = 0
    step_approved = 0
    step_rework = 0
    first_pass = 0
    if task_ids:
        marks = ",".join("?" * len(task_ids))
        rows = conn.execute(
            f"SELECT s.status, s.rework_count FROM workflow_steps s "
            f"JOIN workflows w ON w.id=s.workflow_id "
            f"WHERE s.role_slug=? AND w.task_id IN ({marks}) "
            # #339: legacy/unpinned workflows are not promotion evidence.
            f"AND COALESCE(w.role_snapshot_status, '') != 'unpinned'",
            (role, *task_ids),
        ).fetchall()
        step_total = len(rows)
        for row in rows:
            status = str(row["status"])
            rework = int(row["rework_count"] or 0)
            if status == "failed":
                step_failed += 1
            if status == "approved":
                step_approved += 1
                if rework == 0:
                    first_pass += 1
            if rework > 0:
                step_rework += 1

    tokens = 0
    if run_ids:
        marks = ",".join("?" * len(run_ids))
        row = conn.execute(
            f"SELECT COALESCE(SUM(input_tokens + output_tokens + "
            f"cache_read_tokens + cache_creation_tokens), 0) "
            f"FROM token_usage WHERE run_id IN ({marks})",
            run_ids,
        ).fetchone()
        tokens = int(row[0] or 0)

    done = sum(1 for status in task_status if status == "done")
    return {
        "role": role,
        "version": version,
        "window": {"since": since, "until": until},
        "runs": len(runs),
        "tasks": len(task_ids),
        "success_rate": _rate(done, len(task_ids)),
        "review_reject_rate": _rate(review_rejected, len(task_ids)),
        "steps": {
            "total": step_total,
            "failed": step_failed,
            "approved": step_approved,
            "rework": step_rework,
        },
        "step_failure_rate": _rate(step_failed, step_total),
        # Backward-compatible name: historical "rework_rate" is per task.
        "rework_steps": step_rework,
        "rework_rate": _rate(step_rework, len(task_ids)),
        "rework_step_rate": _rate(step_rework, step_total),
        "first_pass_yield": _rate(first_pass, step_approved),
        "tokens": tokens,
        "cost_per_task": int(tokens / len(task_ids)) if task_ids else 0,
    }
