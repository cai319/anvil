"""Token 消耗统计：来自 CLI result.usage（输入/输出/cache），替代不准确的成本口径。"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from ..util import jdumps, now_iso
from . import ledger


def record(conn: sqlite3.Connection, role: str | None, task_id: str | None,
           run_id: str | None, usage: dict) -> None:
    def n(key: str) -> int:
        try:
            return int(usage.get(key) or 0)
        except (TypeError, ValueError):
            return 0

    conn.execute(
        "INSERT INTO token_usage (role_slug, task_id, run_id, input_tokens, output_tokens, "
        "cache_read_tokens, cache_creation_tokens, recorded_at) VALUES (?,?,?,?,?,?,?,?)",
        (role, task_id, run_id, n("input_tokens"), n("output_tokens"),
         n("cache_read_input_tokens"), n("cache_creation_input_tokens"),
         now_iso()),
    )
    conn.commit()


#: Token attribution dimensions accepted by :func:`breakdown`.
BREAKDOWN_GROUPS = ("origin", "status", "role", "stage", "day")

_SUM_COLUMNS = """COALESCE(SUM({t}input_tokens),0) AS input,
                     COALESCE(SUM({t}output_tokens),0) AS output,
                     COALESCE(SUM({t}cache_read_tokens),0) AS cache_read,
                     COALESCE(SUM({t}cache_creation_tokens),0) AS cache_creation,
                     COUNT(*) AS records"""


def _agg(row) -> dict:
    """Same accounting as :func:`summary`: input includes cache read/creation."""
    inp_raw = int(row["input"] or 0)
    cache_read = int(row["cache_read"] or 0)
    cache_creation = int(row["cache_creation"] or 0)
    inp = inp_raw + cache_read + cache_creation
    out = int(row["output"] or 0)
    prompt = inp
    return {"input_tokens": inp, "output_tokens": out, "total_tokens": inp + out,
            "cache_read_tokens": cache_read,
            "cache_creation_tokens": cache_creation,
            "cache_hit_rate": round(cache_read / prompt, 4) if prompt else 0.0}


def _filters(conn: sqlite3.Connection, *, prefix: str = "",
             scope: str | None = None, date_from: str | None = None,
             date_to: str | None = None,
             since_reset: bool = False) -> tuple[list[str], list, str | None]:
    clauses: list[str] = []
    params: list = []
    reset = reset_at(conn) if since_reset else None
    col = f"{prefix}recorded_at" if prefix else "recorded_at"
    if reset:
        clauses.append(f"{col} >= ?")
        params.append(reset)
    if scope:
        clauses.append(f"{prefix}role_slug=?")
        params.append(scope)
    if date_from:
        clauses.append(f"{col} >= ?")
        params.append(date_from)
    if date_to:
        clauses.append(f"{col} <= ?")
        params.append(date_to)
    return clauses, params, reset


def breakdown(conn: sqlite3.Connection, group_by: str, *, scope: str | None = None,
              date_from: str | None = None, date_to: str | None = None,
              since_reset: bool = False) -> dict:
    """Aggregate ``token_usage`` by origin/status/role/stage/day.

    Rows whose ``run_id`` has no matching ``runs`` row (or is NULL) fall into
    the ``unknown`` group rather than being dropped.
    """
    if group_by not in BREAKDOWN_GROUPS:
        raise ValueError(f"unsupported breakdown group: {group_by}")
    expressions = {
        "origin": "COALESCE(r.origin, 'unknown')",
        "status": "COALESCE(r.status, 'unknown')",
        "role": "COALESCE(t.role_slug, r.role_slug, 'unknown')",
        "stage": "COALESCE(r.stage, 'unknown')",
        "day": "substr(t.recorded_at,1,10)",
    }
    clauses, params, _ = _filters(
        conn, prefix="t.", scope=scope, date_from=date_from, date_to=date_to,
        since_reset=since_reset)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    order = ("grp ASC" if group_by == "day"
             else "(SUM(t.input_tokens)+SUM(t.output_tokens)+"
                  "SUM(t.cache_read_tokens)+SUM(t.cache_creation_tokens)) DESC, grp")
    rows = conn.execute(
        f"""SELECT {expressions[group_by]} AS grp,
                   {_SUM_COLUMNS.format(t="t.")},
                   COUNT(DISTINCT t.run_id) AS runs
              FROM token_usage t LEFT JOIN runs r ON r.id = t.run_id{where}
             GROUP BY grp ORDER BY {order}""", params)
    groups = [{
        group_by: r["grp"] or "unknown",
        **_agg(r),
        "records": int(r["records"] or 0),
        "runs": int(r["runs"] or 0),
    } for r in rows]
    return {"group_by": group_by, "groups": groups}


def top_runs(conn: sqlite3.Connection, limit: int = 20, since: str | None = None,
             *, scope: str | None = None, date_to: str | None = None,
             since_reset: bool = False) -> list[dict]:
    """Top Runs by cache-read tokens (the runaway-session signal)."""
    clauses, params, reset = _filters(
        conn, prefix="t.", scope=scope, date_from=since, date_to=date_to,
        since_reset=since_reset)
    clauses.insert(0, "t.run_id IS NOT NULL")
    where = " WHERE " + " AND ".join(clauses)
    rows = conn.execute(
        f"""SELECT t.run_id,
                   COALESCE(t.role_slug, r.role_slug, 'unknown') AS role,
                   COALESCE(r.task_id, t.task_id) AS task_id,
                   COALESCE(r.origin, 'unknown') AS origin,
                   COALESCE(r.status, 'unknown') AS status,
                   COALESCE(r.stage, 'unknown') AS stage,
                   r.started_at, r.ended_at,
                   {_SUM_COLUMNS.format(t="t.")},
                   COUNT(DISTINCT t.run_id) AS runs
              FROM token_usage t LEFT JOIN runs r ON r.id = t.run_id{where}
             GROUP BY t.run_id
             ORDER BY SUM(t.cache_read_tokens) DESC,
                      (SUM(t.input_tokens)+SUM(t.output_tokens)+
                       SUM(t.cache_read_tokens)+SUM(t.cache_creation_tokens)) DESC,
                      t.run_id
             LIMIT ?""", (*params, int(limit)))
    return [{
        "run_id": r["run_id"], "role": r["role"], "task_id": r["task_id"],
        "origin": r["origin"], "status": r["status"], "stage": r["stage"],
        "started_at": r["started_at"], "ended_at": r["ended_at"],
        **_agg(r), "records": int(r["records"] or 0),
        "runs": int(r["runs"] or 0),
    } for r in rows]


def run_total(conn: sqlite3.Connection, run_id: str) -> dict | None:
    """Token attribution for a single Run; ``None`` when nothing is recorded."""
    row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    usage = conn.execute(
        f"""SELECT {_SUM_COLUMNS.format(t="")} FROM token_usage
             WHERE run_id=?""", (run_id,)).fetchone()
    if row is None and int(usage["records"] or 0) == 0:
        return None
    return {
        "run_id": run_id,
        "role": (row["role_slug"] if row is not None else None),
        "task_id": (row["task_id"] if row is not None else None),
        "origin": (row["origin"] if row is not None else None),
        "status": (row["status"] if row is not None else None),
        "stage": (row["stage"] if row is not None else None),
        "started_at": (row["started_at"] if row is not None else None),
        "ended_at": (row["ended_at"] if row is not None else None),
        **_agg(usage), "records": int(usage["records"] or 0),
    }


def observability(conn: sqlite3.Connection, *, scope: str | None = None,
                  date_from: str | None = None, date_to: str | None = None,
                  since_reset: bool = False) -> dict:
    """Cost-health metrics: cache hit rate, per-wake size and dedupe availability.

    Per-wake context is read from ``context_manifests(kind='packet')``. Only
    character counts are recorded today, so ``avg_tokens`` is an explicit null
    placeholder instead of a fabricated estimate. Duplicate injection likewise
    has no write-side source yet; the read-side shape is exposed unavailable.
    """
    clauses, params, reset = _filters(
        conn, scope=scope, date_from=date_from, date_to=date_to,
        since_reset=since_reset)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    usage = conn.execute(
        f"""SELECT {_SUM_COLUMNS.format(t="")} FROM token_usage{where}""",
        params).fetchone()
    agg = _agg(usage)

    cm_clauses = ["kind='packet'"]
    cm_params: list = []
    if scope:
        cm_clauses.append("role_slug=?")
        cm_params.append(scope)
    for lower in (date_from, reset):
        if lower:
            cm_clauses.append("created_at >= ?")
            cm_params.append(lower)
    if date_to:
        cm_clauses.append("created_at <= ?")
        cm_params.append(date_to)
    wake = conn.execute(
        "SELECT COUNT(*) AS wakes, COALESCE(AVG(total_chars),0) AS avg_chars, "
        "COALESCE(MAX(total_chars),0) AS max_chars FROM context_manifests "
        "WHERE " + " AND ".join(cm_clauses), cm_params).fetchone()
    wakes = int(wake["wakes"] or 0)
    return {
        **agg,
        "per_wake_context": {
            "source": "context_manifests.total_chars",
            "wakes": wakes,
            "avg_chars": round(float(wake["avg_chars"] or 0), 1),
            "max_chars": int(wake["max_chars"] or 0),
            "avg_tokens": None,  # no token-count source recorded yet
        },
        "duplicate_injection": {
            "ratio": None,
            "available": False,
            "source": "not_recorded",
        },
    }


def reset_at(conn: sqlite3.Connection) -> str | None:
    row = conn.execute(
        "SELECT value FROM settings WHERE key='token_reset_at'").fetchone()
    return row["value"] if row and row["value"] else None


def reset(conn: sqlite3.Connection) -> dict:
    """Reset the displayed global counter without deleting usage history."""
    previous = reset_at(conn)
    now = now_iso()
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES ('token_reset_at', ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (now, now))
    ledger.emit_audit(
        conn, role_slug="human",
        task_id=None,
        action="tokens.reset",
        payload=jdumps({"previous_reset_at": previous, "reset_at": now}),
        now=now)
    conn.commit()
    return {"reset_at": now, "previous_reset_at": previous}


def summary(conn: sqlite3.Connection, scope: str | None = None,
            date_from: str | None = None, date_to: str | None = None,
            since_reset: bool = False) -> dict:
    clauses, params = [], []
    reset = reset_at(conn) if since_reset else None
    if reset:
        clauses.append("recorded_at >= ?")
        params.append(reset)
    if scope:
        clauses.append("role_slug=?")
        params.append(scope)
    if date_from:
        clauses.append("recorded_at >= ?")
        params.append(date_from)
    if date_to:
        clauses.append("recorded_at <= ?")
        params.append(date_to)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""

    def agg(row) -> dict:
        inp = int(row["input"] or 0) + int(row["cache_read"] or 0) + int(row["cache_creation"] or 0)
        out = int(row["output"] or 0)
        return {"input_tokens": inp, "output_tokens": out, "total_tokens": inp + out,
                "cache_read_tokens": int(row["cache_read"] or 0),
                "cache_creation_tokens": int(row["cache_creation"] or 0)}

    total_row = conn.execute(
        f"""SELECT COALESCE(SUM(input_tokens),0) AS input, COALESCE(SUM(output_tokens),0) AS output,
                   COALESCE(SUM(cache_read_tokens),0) AS cache_read,
                   COALESCE(SUM(cache_creation_tokens),0) AS cache_creation
              FROM token_usage{where}""", params).fetchone()
    by_role = [{"role": r["role_slug"] or "unknown", **agg(r)} for r in conn.execute(
        f"""SELECT role_slug, SUM(input_tokens) AS input, SUM(output_tokens) AS output,
                   SUM(cache_read_tokens) AS cache_read, SUM(cache_creation_tokens) AS cache_creation
              FROM token_usage{where} GROUP BY role_slug ORDER BY (SUM(input_tokens)+SUM(output_tokens)) DESC""",
        params)]
    by_day = [{"day": r["day"], **agg(r)} for r in conn.execute(
        f"""SELECT substr(recorded_at,1,10) AS day, SUM(input_tokens) AS input,
                   SUM(output_tokens) AS output, SUM(cache_read_tokens) AS cache_read,
                   SUM(cache_creation_tokens) AS cache_creation
              FROM token_usage{where} GROUP BY day ORDER BY day""", params)]
    today_key = datetime.now(timezone.utc).date().isoformat()
    today_row = next((d for d in by_day if d["day"] == today_key), None)
    return {"scope": scope, **agg(total_row),
            "today_total_tokens": today_row["total_tokens"] if today_row else 0,
            "reset_at": reset,
            "by_role": by_role, "by_day": by_day}
