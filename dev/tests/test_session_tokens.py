"""RTP-23F: role session tokens renew on every scheduler pump."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from anvil.db import connect
from anvil.services.session_tokens import renew_role_session_for_run
from anvil.util import now_iso


def _seed(path):
    conn = connect(str(path))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
        "VALUES ('R-RENEW', 'dev', 'T1', 'running', ?)", (now_iso(),))
    old = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    conn.execute(
        "INSERT INTO sessions (token, role_slug, run_id, task_id, created_at, "
        "expires_at) VALUES ('tok-renew', 'dev', NULL, NULL, ?, ?)",
        (now_iso(), old))
    conn.commit()
    return conn, old


def test_renew_role_session_for_run_extends_expiry(tmp_path):
    conn, old = _seed(tmp_path / "renew.db")
    try:
        assert renew_role_session_for_run(str(tmp_path / "renew.db"),
                                          "R-RENEW", days=7) is True
        expires = conn.execute(
            "SELECT expires_at FROM sessions WHERE token='tok-renew'"
        ).fetchone()["expires_at"]
        assert expires > old
        assert expires > now_iso()
    finally:
        conn.close()


def test_renew_missing_run_is_a_noop(tmp_path):
    connect(str(tmp_path / "empty.db")).close()
    assert renew_role_session_for_run(
        str(tmp_path / "empty.db"), "missing") is False
