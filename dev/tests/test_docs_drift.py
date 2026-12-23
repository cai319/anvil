"""#493: tracked documentation drift checks (README/CLI/frozen/local docs)."""
from __future__ import annotations

import json
from pathlib import Path

from scripts import check_docs_drift

DEV = Path(__file__).resolve().parents[1]
ROOT = DEV.parent


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _policy():
    return {
        "version": 1,
        "ticket": 493,
        "readme": {
            "config_heading": "## 4. 配置",
            "config_end_heading": "### 4.1",
            "feature_heading": "### 4.1",
            "feature_count_pattern": r"功能开关共 \*\*(\d+)\s*项\*\*",
            "flag_default_labels": {"开": True, "关": False},
        },
        "env_allowlist": {"ANVIL_ENDPOINT": "cli"},
        "env_prefix_allowlist": ["CONTEXT_FIT_"],
        "removed_env_paragraph_markers": ["已删除", "removed"],
        "default_aliases": {
            "ANVIL_DATA_DIR": {"<项目根>/data": "<ROOT_DIR>/../data"},
        },
        "frozen_docs": {
            "manifest": "dev/contracts/frozen_docs.json",
            "patterns": ["docs/v*-release.md", "docs/v*-acceptance.md"],
            "marker": "FROZEN-HISTORICAL",
            "banner": "> historical snapshot",
        },
        "deprecated_docs": [
            {"path": "docs/deprecated.md", "marker": "历史文档"},
        ],
        "local_docs": {
            "manifest": "dev/contracts/local_docs_digest.json",
            "patterns": ["GLOSSARY.md", "docs/design/**/*.md"],
        },
    }


def _registry():
    return {
        "env": {
            "ANVIL_PORT": {"default": 7317, "kind": "int"},
            "ANVIL_AUTO_RECOVER_MAX_ATTEMPTS": {"default": 3, "kind": "int"},
            "ANVIL_DATA_DIR": {"default": "<ROOT_DIR>/../data", "kind": "path"},
            "ANVIL_FLAG_A": {"default": True, "kind": "bool"},
            "ANVIL_FLAG_B": {"default": False, "kind": "bool"},
        },
        "flags": {
            "flag_a": {"title": "开关 A", "default": True, "env": "ANVIL_FLAG_A"},
            "flag_b": {"title": "开关 B", "default": False, "env": "ANVIL_FLAG_B"},
        },
        "removed": {
            "ANVIL_OLD_SWITCH": "removed in v1.88.0",
        },
    }


def _readme(default_max: str = "3", count: int = 2,
            flag_a_label: str = "开") -> str:
    return f"""# Demo

## 4. 配置

| 变量 | 默认值 | 说明 |
|---|---|---|
| `ANVIL_PORT` | `7317` | port |
| `ANVIL_AUTO_RECOVER_MAX_ATTEMPTS` | `{default_max}` | retries |
| `ANVIL_DATA_DIR` | `<项目根>/data` | data |
| `ANVIL_FLAG_A` | `1` | flag |
| `ANVIL_FLAG_B` | `0` | flag |

### 4.1 工具治理 → 功能开关

功能开关共 **{count} 项**：

| 开关 | 默认 | 作用 |
|---|---|---|
| 开关 A | {flag_a_label} | demo |
| 开关 B | 关 | demo |

API：`GET /api/v1/features`
"""


def test_linked_guide_config_is_checked(tmp_path):
    policy = _policy()
    policy["readme"]["reference"] = "docs/guide.md"
    _write(tmp_path, "README.md", "[使用手册](docs/guide.md)")
    _write(tmp_path, "docs/guide.md", _readme(default_max="10"))
    problems = check_docs_drift.check_readme_config(tmp_path, policy, _registry())
    assert any("docs/guide.md:" in p and "ANVIL_AUTO_RECOVER" in p for p in problems)


def test_defaults_match_normalizes_bool_float_and_aliases():
    assert check_docs_drift.defaults_match("bool", "1", True)
    assert check_docs_drift.defaults_match("bool", "0", False)
    assert not check_docs_drift.defaults_match("bool", "1", False)
    assert check_docs_drift.defaults_match("float", "600", 600.0)
    assert check_docs_drift.defaults_match(
        "path", "<项目根>/data", "<ROOT_DIR>/../data",
        {"<项目根>/data": "<ROOT_DIR>/../data"})
    assert not check_docs_drift.defaults_match("int", "10", 3)


def test_readme_config_check_passes_and_flags_stale_default_and_flag_drift(
        tmp_path):
    policy = _policy()
    _write(tmp_path, "README.md", _readme())
    assert check_docs_drift.check_readme_config(
        tmp_path, policy, _registry()) == []

    _write(tmp_path, "README.md", _readme(default_max="10"))
    problems = check_docs_drift.check_readme_config(
        tmp_path, policy, _registry())
    assert any("ANVIL_AUTO_RECOVER_MAX_ATTEMPTS" in p for p in problems)

    _write(tmp_path, "README.md", _readme(count=43, flag_a_label="关"))
    problems = check_docs_drift.check_readme_config(
        tmp_path, policy, _registry())
    assert any("feature flag count 43" in p for p in problems)
    assert any("flag_a" in p and "default" in p for p in problems)


def test_env_reference_check_rejects_unknown_and_unnoticed_removed_switch(
        tmp_path):
    policy = _policy()
    _write(tmp_path, "README.md", "# Demo\n\nUnknown `ANVIL_NOT_REAL`.\n")
    _write(tmp_path, "docs/ops.md",
           "# Ops\n\n## Removed\n\n`ANVIL_OLD_SWITCH` is removed in v1.88.0.\n")
    problems = check_docs_drift.check_env_references(
        tmp_path, policy, _registry())
    assert any("unknown env reference ANVIL_NOT_REAL" in p for p in problems)
    assert not any("ANVIL_OLD_SWITCH" in p for p in problems)

    _write(tmp_path, "docs/guide.md",
           "# Guide\n\nSet `ANVIL_OLD_SWITCH=1` to enable.\n")
    problems = check_docs_drift.check_env_references(
        tmp_path, policy, _registry())
    assert any("removed env described without removal notice" in p
               for p in problems)
    # CLI-only and CONTEXT_FIT_* family vars are allowlisted; overwrite README
    # so only the valid references remain.
    _write(tmp_path, "README.md", "# Demo\n")
    _write(tmp_path, "docs/guide.md",
           "# Guide\n\n`ANVIL_ENDPOINT` and `CONTEXT_FIT_REMEDIATION`.\n")
    problems = check_docs_drift.check_env_references(
        tmp_path, policy, _registry())
    assert problems == []


def test_stale_claims_check_matches_policy_patterns(tmp_path):
    policy = {"stale_claims": [{
        "path": "README.md",
        "pattern": r"MAX_ATTEMPTS[^\n]*`10`",
        "reason": "registry default is 3",
    }]}
    _write(tmp_path, "README.md", "`MAX_ATTEMPTS` default `10`\n")
    assert check_docs_drift.check_stale_claims(tmp_path, policy)
    _write(tmp_path, "README.md", "`MAX_ATTEMPTS` default `3`\n")
    assert check_docs_drift.check_stale_claims(tmp_path, policy) == []


def test_freeze_manifest_detects_edits_missing_marker_and_new_release(tmp_path):
    policy = _policy()
    release = _write(tmp_path, "docs/v1.0.0-release.md", "# v1.0.0\n\nnotes\n")
    acceptance = _write(tmp_path, "docs/v1.0.0-acceptance.md", "# Acceptance\n")
    manifest = check_docs_drift.freeze_release_docs(tmp_path, policy)
    assert set(manifest["docs"]) == {
        "docs/v1.0.0-release.md", "docs/v1.0.0-acceptance.md"}
    assert "FROZEN-HISTORICAL" in release.read_text(encoding="utf-8")
    assert "historical snapshot" in acceptance.read_text(encoding="utf-8")
    assert check_docs_drift.check_frozen_docs(tmp_path, policy) == []

    release.write_text(release.read_text(encoding="utf-8") + "\nedit\n",
                       encoding="utf-8")
    problems = check_docs_drift.check_frozen_docs(tmp_path, policy)
    assert any("frozen digest drift" in p for p in problems)

    # Refreeze then remove the marker: still caught.
    check_docs_drift.freeze_release_docs(tmp_path, policy)
    release.write_text("# v1.0.0\n\nnotes\n", encoding="utf-8")
    problems = check_docs_drift.check_frozen_docs(tmp_path, policy)
    assert any("missing frozen marker" in p for p in problems)

    # A new release note not listed in the manifest is caught.
    check_docs_drift.freeze_release_docs(tmp_path, policy)
    _write(tmp_path, "docs/v1.1.0-release.md", "# v1.1.0\n")
    problems = check_docs_drift.check_frozen_docs(tmp_path, policy)
    assert any("missing from frozen manifest" in p for p in problems)


def test_frozen_banner_is_idempotent(tmp_path):
    policy = _policy()
    path = _write(tmp_path, "docs/v1.0.0-release.md", "# v1.0.0\n\nnotes\n")
    check_docs_drift.freeze_release_docs(tmp_path, policy)
    first = path.read_text(encoding="utf-8")
    check_docs_drift.freeze_release_docs(tmp_path, policy)
    assert path.read_text(encoding="utf-8") == first
    assert first.count("FROZEN-HISTORICAL") == 1


def test_deprecated_docs_require_historical_marker(tmp_path):
    policy = _policy()
    _write(tmp_path, "docs/deprecated.md", "# Old\n\nstill active\n")
    problems = check_docs_drift.check_deprecated_docs(tmp_path, policy)
    assert any("must be marked historical" in p for p in problems)
    _write(tmp_path, "docs/deprecated.md",
           "# Old\n\n<!-- DEPRECATED -->\n> 历史文档：superseded\n")
    assert check_docs_drift.check_deprecated_docs(tmp_path, policy) == []


def test_committed_registry_exposes_expected_defaults_flags_and_removed():
    registry = check_docs_drift.load_registry(ROOT)
    assert registry["env"]["ANVIL_AUTO_RECOVER_MAX_ATTEMPTS"]["default"] == 3
    assert len(registry["flags"]) == 43
    removed = set(registry["removed"])
    assert {
        "ANVIL_DISPATCH_CIRCUIT_BREAKER",
        "ANVIL_INTERRUPT_POLICY_MENTION_ENFORCE",
        "ANVIL_INTERRUPT_POLICY_REPLAN_ENFORCE",
        "ANVIL_INTERRUPT_POLICY_REVISION_ENFORCE",
        "ANVIL_INTERRUPT_POLICY_SLICE_DECISION_ENFORCE",
        "ANVIL_ROLE_RSI_EVALUATION",
        "ANVIL_ROLE_RSI_REPLAY_L2",
        "ANVIL_HUMAN_TODO_WRITE",
        "ANVIL_ACCEPTANCE_STEP",
    } <= removed


def test_committed_docs_drift_checks_pass():
    report = check_docs_drift.check(ROOT)
    assert report["ok"] is True, "\n".join(report["problems"])
    assert "readme_defaults" in report["checked"]
    assert "frozen_docs" in report["checked"]
    assert "local_docs_digest" in report["checked"]


def test_committed_frozen_manifest_covers_all_release_and_acceptance_docs():
    policy = check_docs_drift.load_policy(ROOT)
    target = check_docs_drift.frozen_manifest_path(ROOT, policy)
    manifest = json.loads(target.read_text(encoding="utf-8"))
    pattern_docs = {
        path.relative_to(ROOT).as_posix()
        for path in check_docs_drift._match_glob_docs(
            ROOT, policy["frozen_docs"]["patterns"])
    }
    assert set(manifest["docs"]) == pattern_docs
    assert len(pattern_docs) >= 70
    for rel in pattern_docs:
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "FROZEN-HISTORICAL" in text[:4000], rel
