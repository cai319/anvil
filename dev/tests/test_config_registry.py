"""#471: typed config/feature registry, profiles, validation and CONFIG docs."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from anvil import config, config_registry
from anvil.db import connect
from anvil.services import features

ROOT = Path(__file__).resolve().parents[2]
DEV = ROOT / "dev"
BACKEND = DEV / "backend"


def _config_env_names() -> set[str]:
    src = (BACKEND / "anvil" / "config.py").read_text(encoding="utf-8")
    return set(re.findall(r'_(?:env|json_map)\(\s*"(ANVIL_[A-Z0-9_]+)"', src))


def test_every_runtime_env_key_is_registered():
    registered = {e.env for e in config_registry.entries() if e.env}
    assert _config_env_names() <= registered
    # Direct env readers outside config.py are registered too.
    for env in ("ANVIL_PLANNING_EVAL_DIR", "ANVIL_SANDBOX_SKIP_IMAGE_BUILD",
                "ANVIL_SANDBOX_CANARY", "ANVIL_TOKEN", "ANVIL_TASK_WORKSPACE",
                "ANVIL_PROFILE"):
        assert env in registered, env


def test_registry_entries_are_typed_and_carry_governance_metadata():
    assert config_registry.entries()
    for entry in config_registry.entries():
        assert entry.kind in {
            "bool", "int", "float", "str", "path", "choice", "json",
            "csv_int", "csv_float", "csv_str",
        }, entry
        assert entry.owner.strip(), entry
        assert entry.scope in {"process", "runtime", "agent", "test"}, entry
        assert entry.consumer.strip(), entry
        assert entry.test.strip() and "test" in entry.test, entry
        assert entry.summary.strip(), entry
        if entry.kind == "choice":
            assert entry.choices, entry
            assert entry.default in entry.choices, entry
            assert entry.default.lower() in {c.lower() for c in entry.choices}


def test_registry_defaults_match_interactive_config():
    """Compare registry defaults against a clean import of anvil.config.

    Run in a subprocess with ANVIL_* stripped: API test fixtures call
    create_app(test_auth=True), which sets a synthetic config.AUTH_TOKEN, and
    some tests toggle feature attrs directly for the duration of a case. Those
    process-level mutations must not be mistaken for default drift.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANVIL_")}
    env["PYTHONPATH"] = str(BACKEND)
    code = (
        "import json\n"
        "from pathlib import Path\n"
        "from anvil import config, config_registry\n"
        "mismatches = []\n"
        "for entry in config_registry.config_entries():\n"
        "    if not hasattr(config, entry.attr):\n"
        "        continue\n"
        "    value = getattr(config, entry.attr)\n"
        "    if entry.kind == 'bool':\n"
        "        ok = value is entry.default\n"
        "    elif entry.kind == 'int':\n"
        "        ok = value == entry.default\n"
        "    elif entry.kind == 'float':\n"
        "        ok = float(value) == float(entry.default)\n"
        "    elif entry.kind in ('choice', 'str'):\n"
        "        ok = str(value) == str(entry.default)\n"
        "    elif entry.kind in ('csv_int', 'csv_float', 'csv_str'):\n"
        "        ok = tuple(value) == tuple(entry.default)\n"
        "    elif entry.kind == 'path':\n"
        "        ok = isinstance(value, Path)\n"
        "    elif entry.kind == 'json':\n"
        "        ok = isinstance(value, dict)\n"
        "    else:\n"
        "        ok = False\n"
        "    if not ok:\n"
        "        mismatches.append([entry.env, str(value), str(entry.default)])\n"
        "print(json.dumps({'profile': config.ACTIVE_PROFILE,\n"
        "                  'mismatches': mismatches}))\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], env=env,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result["profile"] == config_registry.PROFILE_INTERACTIVE
    assert result["mismatches"] == []


def test_feature_flags_are_derived_from_the_same_registry():
    registry_flags = {e.flag_key: e for e in config_registry.feature_entries()}
    by_key = {f.key: f for f in features.FLAGS}
    assert set(by_key) == set(registry_flags)
    assert len(by_key) == 42
    for key, entry in registry_flags.items():
        flag = by_key[key]
        assert entry.env and entry.attr == flag.attr
        assert flag.title and flag.summary and flag.description
        assert flag.owner == entry.owner
        assert flag.scope == "runtime"
        assert flag.consumer == entry.consumer
        assert flag.test == entry.test
    # Removed switches are gone from the runtime flag catalog.
    for removed in ("dispatch_circuit_breaker", "role_rsi_evaluation",
                    "role_rsi_replay_l2", "acceptance_step"):
        assert removed not in by_key
        assert removed in config_registry.REMOVED_FEATURE_KEYS


def test_feature_flag_api_payload_exposes_registry_metadata(tmp_path):
    conn = connect(str(tmp_path / "flags.db"))
    try:
        payload = {item["key"]: item for item in features.list_flags(conn)}
        capture = payload["experience_capture"]
        assert capture["owner"] == "knowledge"
        assert capture["scope"] == "runtime"
        assert capture["consumer"].startswith("anvil.")
        assert capture["test"]
        assert capture["default"] is True
        # Defaults carried by the registry also match the live config.
        assert config_registry.entry_for_flag("experience_capture").default is True
    finally:
        conn.close()


def test_validate_env_accepts_clean_environment():
    assert config_registry.validate_env({}) == "interactive"
    assert config_registry.validate_env({"PATH": "/usr/bin"}) == "interactive"
    assert config_registry.validate_env({
        "ANVIL_PROFILE": "ci",
        "ANVIL_SANDBOX": "host-unsafe",
        "ANVIL_SANDBOX_IT": "1",
        "ANVIL_PERF": "1",
        "ANVIL_MODEL_CONTEXT_WINDOWS": '{"m1": 1000000}',
    }) == "ci"


def test_unknown_env_key_fails_with_actionable_error():
    with pytest.raises(config_registry.ConfigValidationError) as exc:
        config_registry.validate_env({"ANVIL_TYPO_KEY": "1"})
    message = str(exc.value)
    assert "ANVIL_TYPO_KEY" in message
    assert "unknown configuration key" in message
    assert "remove" in message or "did you mean" in message


def test_removed_switches_are_rejected_with_migration_hint():
    for removed in config_registry.removed_entries():
        with pytest.raises(config_registry.ConfigValidationError) as exc:
            config_registry.validate_env({removed.env: "1"})
        message = str(exc.value)
        assert removed.env in message
        assert "v1.88.0" in message
        assert "Delete the variable" in message or "delete" in message.lower()


def test_context_compat_noop_switches_are_removed():
    """#494: legacy context compatibility switches are gone, not dormant."""
    removed_envs = {entry.env for entry in config_registry.removed_entries()}
    for env, attr in (
        ("ANVIL_CONTEXT_PACKET_V18X", "CONTEXT_PACKET_V18X"),
        ("ANVIL_CONTEXT_ASSEMBLER_V2", "CONTEXT_ASSEMBLER_V2"),
        ("ANVIL_WARM_DELTA_GENERIC", "WARM_DELTA_GENERIC"),
    ):
        assert config_registry.entry_for_env(env) is None, env
        assert env in removed_envs, env
        assert not hasattr(config, attr), attr
        with pytest.raises(config_registry.ConfigValidationError) as exc:
            config_registry.validate_env({env: "0"})
        assert env in str(exc.value)
        assert "Delete the variable" in str(exc.value)


@pytest.mark.parametrize("env,value,needle", [
    ("ANVIL_PORT", "abc", "integer"),
    ("ANVIL_BACKUP", "maybe", "boolean"),
    ("ANVIL_SANDBOX", "off", "choice"),
    ("ANVIL_HITL_SLA_HOURS", "[1,2]", "JSON object"),
    ("ANVIL_HITL_SLA_HOURS", "{bad", "valid JSON"),
    ("ANVIL_MENTION_DELIVERY_BACKOFF", "30,x", "integers"),
])
def test_malformed_values_fail_with_actionable_error(env, value, needle):
    with pytest.raises(config_registry.ConfigValidationError) as exc:
        config_registry.validate_env({env: value})
    message = str(exc.value)
    assert env in message
    assert needle in message


def test_unknown_profile_fails():
    with pytest.raises(config_registry.ConfigValidationError) as exc:
        config_registry.active_profile({"ANVIL_PROFILE": "turbo"})
    assert "ANVIL_PROFILE" in str(exc.value)
    assert "interactive" in str(exc.value)


def test_profiles_declare_distinct_effective_overrides():
    assert tuple(config_registry.PROFILES) == ("interactive", "autonomous", "ci")
    assert config_registry.PROFILES["interactive"] == {}
    autonomous = config_registry.PROFILES["autonomous"]
    ci = config_registry.PROFILES["ci"]
    assert autonomous and ci and autonomous != ci
    for profile, overrides in config_registry.PROFILES.items():
        for env_name, raw in overrides.items():
            entry = config_registry.entry_for_env(env_name)
            assert entry is not None, (profile, env_name)
            assert config_registry._validate_value(entry, raw) is None, (
                profile, env_name, raw)


def _run_config(env_overrides: dict[str, str]) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANVIL_")}
    env.update(env_overrides)
    env["PYTHONPATH"] = str(BACKEND)
    code = (
        "import json; from anvil import config; "
        "print(json.dumps({"
        "'profile': config.ACTIVE_PROFILE, "
        "'auto_dispatch': config.AUTO_DISPATCH, "
        "'backup': config.BACKUP_ENABLED, "
        "'sandbox': config.SANDBOX_MODE, "
        "'lesson_mode': config.LESSON_CONSOLIDATION_MODE, "
        "'lesson_enforce': config.LESSON_CONSOLIDATION_ENFORCE, "
        "'jit': config.JIT_MEMORY_TIERS, "
        "'history': config.HISTORY_RETENTION_ENABLED, "
        "'daily_review': config.DAILY_REVIEW_ENABLED}))"
    )
    proc = subprocess.run([sys.executable, "-c", code], env=env,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_profiles_switch_effective_defaults_and_explicit_env_wins():
    interactive = _run_config({})
    assert interactive["profile"] == "interactive"
    assert interactive["auto_dispatch"] is False
    assert interactive["backup"] is True
    assert interactive["sandbox"] == "enforce"
    assert interactive["lesson_mode"] == "enforce"

    autonomous = _run_config({"ANVIL_PROFILE": "autonomous"})
    assert autonomous["profile"] == "autonomous"
    assert autonomous["auto_dispatch"] is True
    assert autonomous["lesson_mode"] == "enforce"
    assert autonomous["lesson_enforce"] is True
    assert autonomous["jit"] is True
    assert autonomous["sandbox"] == "enforce"  # not overridden

    ci = _run_config({"ANVIL_PROFILE": "ci"})
    assert ci["profile"] == "ci"
    assert ci["backup"] is False
    assert ci["sandbox"] == "host-unsafe"
    assert ci["history"] is False
    assert ci["daily_review"] is False
    assert ci["auto_dispatch"] is False

    # Explicit environment variables always override profile defaults.
    override = _run_config({
        "ANVIL_PROFILE": "autonomous", "ANVIL_AUTO_DISPATCH": "0",
        "ANVIL_LESSON_CONSOLIDATION_MODE": "shadow",
        "ANVIL_LESSON_CONSOLIDATION_ENFORCE": "0",
    })
    assert override["auto_dispatch"] is False
    assert override["lesson_mode"] == "shadow"
    assert override["lesson_enforce"] is False


def test_config_doc_is_generated_from_registry():
    doc = config_registry.render_config_doc()
    assert "AUTO-GENERATED FILE" in doc
    assert "dev/backend/anvil/config_registry.py" in doc
    assert "`interactive`" in doc and "`autonomous`" in doc and "`ci`" in doc
    assert "`ANVIL_HOST`" in doc
    assert "`experience_capture`" in doc
    assert "`ANVIL_DISPATCH_CIRCUIT_BREAKER`" in doc
    assert "已移除的 shadow / no-op / deprecated 开关" in doc
    checked_in = (ROOT / "docs" / "CONFIG.md").read_text(encoding="utf-8")
    assert checked_in == doc


def test_apply_overrides_migrates_removed_settings_and_rejects_unknown(tmp_path):
    conn = connect(str(tmp_path / "migrate.db"))
    try:
        for key in ("feature.dispatch_circuit_breaker",
                    "feature.role_rsi_evaluation",
                    "feature.role_rsi_replay_l2"):
            conn.execute(
                "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?)",
                (key, "1", "2026-01-01T00:00:00Z"))
        conn.commit()
        features.apply_overrides(conn)
        remaining = conn.execute(
            "SELECT key FROM settings WHERE key LIKE 'feature.%'").fetchall()
        assert remaining == []
        # Live behavior is unchanged for registered flags.
        assert config.EXPERIENCE_CAPTURE_ENABLED is True

        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?)",
            ("feature.not_registered", "1", "2026-01-01T00:00:00Z"))
        conn.commit()
        with pytest.raises(config_registry.ConfigValidationError) as exc:
            features.apply_overrides(conn)
        assert "feature.not_registered" in str(exc.value)
    finally:
        conn.close()


def test_create_app_fails_closed_on_unknown_env_key(monkeypatch):
    from anvil.main import create_app

    monkeypatch.setenv("ANVIL_NOT_A_REAL_KEY", "1")
    with pytest.raises(config_registry.ConfigValidationError) as exc:
        create_app({"db_url": "sqlite:///:memory:", "test_auth": True})
    assert "ANVIL_NOT_A_REAL_KEY" in str(exc.value)
