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
            os_name="Darwin-25.0.0", backend="seatbelt",
            env_contract=None):
    if env_contract is None:
        env_contract = compat.ENV_CONTRACT_VERSION
    conn.execute(
        "INSERT INTO runtime_canaries (id, runtime_id, cli_version, policy_digest, "
        "os, sandbox_backend, env_contract, ok, skipped, detail, checked_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (f"{rid}-{version}-{os_name}-{backend}-{env_contract}", rid, version,
         "sha", os_name, backend, env_contract, ok, skipped, "probe", NOW))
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


def test_version_key_extracts_full_version_with_prefix_and_suffix():
    assert compat._version_key("codex-cli 0.174.0-alpha.17") == "0.174.0-alpha.17"
    assert compat._version_key("2.1.334 (Claude Code)") == "2.1.334"
    assert compat._version_key("v1.2.3+build.5") == "1.2.3+build.5"
    assert compat._version_key("release 0.174.0-alpha.17 (build abc)") == "0.174.0-alpha.17"
    assert compat._version_key("no version here") == ""
    assert compat._version_key(None) == ""


def test_matrix_matches_prefixed_codex_probe_with_full_canary(tmp_path):
    """#310：运行时装 `codex-cli 0.174.0-alpha.17`，金丝雀也存完整版本 -> ok。"""
    conn = connect(str(tmp_path / "codex-prefixed.db"))
    try:
        _runtime(conn, "codex-full", detected="codex-cli 0.174.0-alpha.17")
        _canary(conn, "codex-full", version="codex-cli 0.174.0-alpha.17", ok=1)

        by_id = {r["runtime_id"]: r for r in compat.matrix(conn)["runtimes"]}
        assert by_id["codex-full"]["compatibility"] == "ok"
    finally:
        conn.close()


def test_matrix_does_not_reuse_truncated_prerelease_evidence(tmp_path):
    """历史金丝雀只存了 ``0.174.0``，不能为预发布版本背书；必须重跑。"""
    conn = connect(str(tmp_path / "codex-truncated.db"))
    try:
        _runtime(conn, "codex-truncated", detected="codex-cli 0.174.0-alpha.17")
        _canary(conn, "codex-truncated", version="codex-cli 0.174.0", ok=1)

        result = compat.matrix(conn)
        by_id = {r["runtime_id"]: r for r in result["runtimes"]}
        assert by_id["codex-truncated"]["compatibility"] == "stale"
        assert result["gate"]["stale"] == ["codex-truncated"]
    finally:
        conn.close()


def test_matrix_keeps_different_prereleases_distinct(tmp_path):
    conn = connect(str(tmp_path / "codex-prerelease.db"))
    try:
        _runtime(conn, "codex-next-pre", detected="codex-cli 0.174.0-alpha.17")
        _canary(conn, "codex-next-pre", version="codex-cli 0.174.0-alpha.18", ok=1)

        _runtime(conn, "codex-stable", detected="codex-cli 0.174.0")
        _canary(conn, "codex-stable", version="codex-cli 0.174.0-alpha.17", ok=1)

        by_id = {r["runtime_id"]: r for r in compat.matrix(conn)["runtimes"]}
        assert by_id["codex-next-pre"]["compatibility"] == "stale"
        assert by_id["codex-stable"]["compatibility"] == "stale"
    finally:
        conn.close()


def test_matrix_matches_stable_codex_version(tmp_path):
    conn = connect(str(tmp_path / "codex-stable-ok.db"))
    try:
        _runtime(conn, "codex-stable-ok", detected="codex-cli 0.174.0")
        _canary(conn, "codex-stable-ok", version="codex-cli 0.174.0", ok=1)

        by_id = {r["runtime_id"]: r for r in compat.matrix(conn)["runtimes"]}
        assert by_id["codex-stable-ok"]["compatibility"] == "ok"
    finally:
        conn.close()


def test_matrix_ignores_evidence_from_other_env_contract(tmp_path):
    conn = connect(str(tmp_path / "env-contract.db"))
    try:
        _runtime(conn, "old-contract")
        _canary(conn, "old-contract", env_contract="2026-12-01-old")
        _runtime(conn, "current-contract")
        _canary(conn, "current-contract")

        result = compat.matrix(conn)
        by_id = {r["runtime_id"]: r for r in result["runtimes"]}
        assert by_id["old-contract"]["compatibility"] == "stale"
        assert by_id["current-contract"]["compatibility"] == "ok"
        assert result["gate"]["stale"] == ["old-contract"]
        assert result["gate"]["ok"] is False
        # 旧行仍保留在展示中，便于诊断。
        assert by_id["old-contract"]["canaries"][0]["env_contract"] == "2026-12-01-old"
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
