"""Role session token lifecycle (RTP-23F).

Role processes keep one long-lived CLI token in their environment. Historically
that token was issued with a fixed 30-day expiry and never renewed, so a
reminder/no-task run on a long-lived process started failing with 401 after the
window — and agents "fixed" it by writing ``sessions.expires_at`` directly.

Every scheduler pump now slides the role token expiry forward before the graph
runs. The token value itself does not change, so an already-running process
keeps working; no agent-side DB write is needed.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .. import config
from ..db import open_conn
from ..util import now_iso


def renew_role_session_for_run(db_path: str, run_id: str,
                               *, days: int | None = None) -> bool:
    """Slide the task-level role token expiry forward for ``run_id``.

    Returns ``False`` when the run or an active role token is missing; renewal
    is best-effort and must never block execution.
    """
    conn = open_conn(db_path)
    try:
        row = conn.execute(
            "SELECT role_slug FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None or not row["role_slug"]:
            return False
        expires = (
            datetime.now(timezone.utc)
            + timedelta(days=days or config.ROLE_SESSION_TOKEN_DAYS)
        ).isoformat()
        cur = conn.execute(
            "UPDATE sessions SET expires_at=? "
            "WHERE role_slug=? AND task_id IS NULL "
            "AND (expires_at IS NULL OR expires_at < ?)",
            (expires, row["role_slug"], expires),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()
