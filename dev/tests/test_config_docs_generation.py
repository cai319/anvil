"""Ticket #485: generated CONFIG documentation and drift checks."""
from __future__ import annotations

from pathlib import Path

from scripts import config_docs

DEV = Path(__file__).resolve().parents[1]
ROOT = DEV.parent

CONFIG_SOURCE = '''
import os

PORT = int(_env("ANVIL_PORT", "7317"))
ENABLED = _env("ANVIL_ENABLED", "1") == "1"
WINDOWS = _env("ANVIL_WINDOWS", "{}")
QUIET = _env("ANVIL_QUIET", "0") != "0"


def helper_enabled():
    return _env("ANVIL_HELPER", "1") != "0"
'''

FEATURES_SOURCE = '''
FLAGS = (
    FeatureFlag(
        key="enabled",
        attr="ENABLED",
        title="Enabled feature",
        summary="Turns the demo feature on.",
        description="Longer explanation for the demo feature.",
        category="demo",
    ),
)
'''


def _registry():
    return {
        "version": 1,
        "default_owner": "platform",
        "owner_prefixes": {"ANVIL_": "demo-owner"},
        "env_overrides": {"ANVIL_PORT": "network"},
        "display_attrs": {"ANVIL_WINDOWS": "WINDOWS_MAP"},
    }


def test_parse_config_extracts_env_attrs_defaults_and_helpers():
    entries = config_docs.parse_config_source(CONFIG_SOURCE)
    by_env = {entry["env"]: entry for entry in entries}
    assert set(by_env) == {
        "ANVIL_PORT", "ANVIL_ENABLED", "ANVIL_WINDOWS",
        "ANVIL_QUIET", "ANVIL_HELPER",
    }
    assert "PORT" in by_env["ANVIL_PORT"]["attrs"]
    assert by_env["ANVIL_PORT"]["default"] == "'7317'"
    assert by_env["ANVIL_ENABLED"]["default"] == "'1'"
    assert "helper_enabled()" in by_env["ANVIL_HELPER"]["attrs"]


def test_parse_feature_flags_extracts_registry_fields():
    flags = config_docs.parse_feature_flags_source(FEATURES_SOURCE)
    assert len(flags) == 1
    flag = flags[0]
    assert flag["key"] == "enabled"
    assert flag["attr"] == "ENABLED"
    assert flag["title"] == "Enabled feature"
    assert flag["category"] == "demo"
    assert flag["description"].startswith("Longer explanation")


def test_validate_rejects_missing_flag_attr_and_stale_overrides():
    env_entries = config_docs.parse_config_source(CONFIG_SOURCE)
    flags = config_docs.parse_feature_flags_source(FEATURES_SOURCE)
    registry = _registry()
    assert config_docs.validate_registry(registry, env_entries, flags) == []

    registry["env_overrides"]["ANVIL_MISSING"] = "x"
    registry["display_attrs"]["ANVIL_MISSING"] = "Y"
    flags[0]["attr"] = "NO_SUCH_ATTR"
    problems = config_docs.validate_registry(registry, env_entries, flags)
    joined = "\n".join(problems)
    assert "ANVIL_MISSING" in joined
    assert "NO_SUCH_ATTR" in joined


def test_render_config_doc_includes_env_vars_flags_and_owners():
    env_entries = config_docs.parse_config_source(CONFIG_SOURCE)
    flags = config_docs.parse_feature_flags_source(FEATURES_SOURCE)
    doc = config_docs.render_document(env_entries, flags, _registry())
    assert "AUTO-GENERATED" in doc
    assert "Runtime feature flags" in doc
    assert "Environment configuration" in doc
    assert "ANVIL_PORT" in doc
    assert "7317" in doc
    assert "ENABLED" in doc
    assert "enabled" in doc
    assert "demo-owner" in doc
    assert "network" in doc
    assert "WINDOWS_MAP" in doc
    assert "ANVIL_HELPER" in doc
    assert "helper_enabled()" in doc


def test_write_and_check_document_detects_drift(tmp_path):
    docs = {"docs/CONFIG.md": config_docs.render_document(
        config_docs.parse_config_source(CONFIG_SOURCE),
        config_docs.parse_feature_flags_source(FEATURES_SOURCE),
        _registry(),
    )}
    assert config_docs.check_documents(docs, tmp_path) != []
    config_docs.write_documents(docs, tmp_path)
    assert config_docs.check_documents(docs, tmp_path) == []
    target = tmp_path / "docs/CONFIG.md"
    target.write_text(target.read_text(encoding="utf-8") + "\nmanual\n",
                      encoding="utf-8")
    assert config_docs.check_documents(docs, tmp_path) != []


def test_committed_config_registry_and_docs_are_in_sync():
    env_entries, flags = config_docs.load_sources(ROOT)
    registry = config_docs.load_registry()
    problems = config_docs.validate_registry(registry, env_entries, flags)
    assert problems == [], "\n".join(problems)
    assert len(env_entries) >= 250
    assert len(flags) >= 30

    docs = config_docs.render_documents(ROOT)
    assert config_docs.check_documents(docs, ROOT) == [], (
        "generated CONFIG docs drifted; run dev/.venv/bin/python "
        "dev/scripts/gen_config_docs.py"
    )
    text = (ROOT / "docs/CONFIG.md").read_text(encoding="utf-8")
    for env in ("ANVIL_PORT", "ANVIL_SANDBOX", "ANVIL_ROLE_RSI",
                "ANVIL_TASK_WORKSPACES_DIR"):
        assert env in text, env
    for key in ("experience_capture", "planning_v2", "role_rsi"):
        assert key in text, key
    assert "7317" in text
