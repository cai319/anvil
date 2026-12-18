"""Task-scoped context helpers shared by task/mention use cases."""
from __future__ import annotations

from .. import agent_inbox
from .errors import Conflict
from .principal import Principal


def auth_run_context(conn, principal: Principal | None, tid: str) -> dict:
    """Current run-level session's run/slice/step, or empty for humans."""
    empty = {"run_id": None, "slice_key": None, "step_id": None}
    if principal is None or principal.test_bypass or not principal.run_id:
        return empty
    row = conn.execute(
        "SELECT task_id, cycle_key, step_id FROM runs WHERE id=?",
        (principal.run_id,)).fetchone()
    if row is None or row["task_id"] != tid:
        return empty
    return {"run_id": principal.run_id,
            "slice_key": row["cycle_key"],
            "step_id": row["step_id"]}


def held_conflict(conn, tid: str, principal: Principal | None,
                  data: dict) -> Conflict | None:
    """Held Draft (simplified): an agent write based on a stale revision."""
    if principal is None or principal.is_human or data.get("force"):
        return None
    expect = data.get("expect_activity_id")
    if expect is None:
        return None
    try:
        expect = int(expect)
    except (TypeError, ValueError):
        return None
    latest = conn.execute(
        "SELECT COALESCE(MAX(id),0) AS m FROM activities WHERE task_id=?", (tid,)
    ).fetchone()["m"]
    if latest <= expect:
        return None
    rows = conn.execute(
        "SELECT id, role_slug, kind, payload_json, created_at FROM activities "
        "WHERE task_id=? AND id>? ORDER BY id LIMIT 3", (tid, expect)
    ).fetchall()
    return Conflict(
        "held",
        detail="held",
        extra_body={
            "latest_activity_id": latest,
            "items": [
                {"id": r["id"], "role": r["role_slug"] or "system",
                 "kind": r["kind"], "text": agent_inbox._text(r)}
                for r in rows
            ],
        },
    )
