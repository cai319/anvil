"""Runtime compatibility matrix and release gate (#44)."""
from __future__ import annotations

from anvil.db import connect
from anvil.services import compat

NOW = "2026-11-29T00:00:00+00:00"


def _runtime(conn, rid: str, *, detected="1.2.3", enabled=1):
    conn.execute(
        "INSERT INTO runtimes (id, display_name, executable_path, detected_version, "
        "status, enabled, capabilities) VALUES (?,?,?,?,?,?,?)",
        (rid, rid, f"/bin/{rid}", detected, "ready", enabled, '{"streaming_output": true}'))
    conn.commit()


def _canary(conn, rid: str, *, version="1.2.3", ok=1, skipped=0,
            os_name="Darwin-25.0.0", backend="seatbelt"):
    conn.execute(
        "INSERT INTO runtime_canaries (id, runtime_id, cli_version, policy_digest, "
        "os, sandbox_backend, ok, skipped, detail, checked_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (f"{rid}-{version}-{os_name}-{backend}", rid, version, "sha", os_name,
         backend, ok, skipped, "probe", NOW))
    conn.commit()


def test_matrix_classifies_ok_missing_stale_failed_and_ignores_disabled(tmp_path):
    conn = connect(str(tmp_path / "c.db"))
    try:
        _runtime(conn, "ok-rt")
        _canary(conn, "ok-rt")
        _runtime(conn, "missing-rt")
        _runtime(conn, "stale-rt")
        _canary(conn, "stale-rt", version="1.0.0")
        _runtime(conn, "failed-rt")
        _canary(conn, "failed-rt", ok=0)
        _runtime(conn, "disabled-rt", enabled=0)

        result = compat.matrix(conn)
        by_id = {r["runtime_id"]: r for r in result["runtimes"]}
        assert by_id["ok-rt"]["compatibility"] == "ok"
        assert by_id["ok-rt"]["capabilities"]["streaming_output"] is True
        assert by_id["missing-rt"]["compatibility"] == "missing"
        assert by_id["stale-rt"]["compatibility"] == "stale"
        assert by_id["failed-rt"]["compatibility"] == "failed"
        assert by_id["disabled-rt"]["compatibility"] == "missing"

        gate = result["gate"]
        assert gate["ok"] is False
        assert gate["missing"] == ["missing-rt"]
        assert gate["stale"] == ["stale-rt"]
        assert gate["failed"] == ["failed-rt"]
    finally:
        conn.close()


def test_matrix_normalizes_cli_version_suffix(tmp_path):
    """Runtime probes store ``2.1.332 (Claude Code)``; canaries store ``2.1.332``.

    A successful canary for the same numeric version must still count even when
    one older probe of that version failed (transient missing executable).
    """
    conn = connect(str(tmp_path / "suffix.db"))
    try:
        _runtime(conn, "cc-suffix", detected="2.1.332 (Claude Code)")
        _canary(conn, "cc-suffix", version="2.1.332", ok=0)
        _canary(conn, "cc-suffix", version="2.1.332 (Claude Code)", ok=1)

        _runtime(conn, "cc-plain-canary", detected="2.1.334 (Claude Code)")
        _canary(conn, "cc-plain-canary", version="2.1.334", ok=1)

        by_id = {r["runtime_id"]: r for r in compat.matrix(conn)["runtimes"]}
        assert by_id["cc-suffix"]["compatibility"] == "ok"
        assert by_id["cc-plain-canary"]["compatibility"] == "ok"
    finally:
        conn.close()


def test_matrix_gate_passes_when_every_enabled_runtime_is_ok(tmp_path):
    conn = connect(str(tmp_path / "ok.db"))
    try:
        _runtime(conn, "rt-a")
        _canary(conn, "rt-a")
        result = compat.matrix(conn)
        assert result["gate"] == {
            "ok": True, "missing": [], "stale": [], "failed": []}
    finally:
        conn.close()
