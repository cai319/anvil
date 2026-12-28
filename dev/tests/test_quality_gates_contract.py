"""#492: drift-check manifest, CI wiring and quality-gate governance.

The manifest is the single machine-readable list of drift categories required
by tickets #492/#493 (contract / schema / vocab / SSE / CLI / canonical-name /
dependency / state-writer / docs). These checks fail when a category disappears,
a target stops existing, or CI/local gates stop invoking the runners.
"""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

import pytest

DEV_ROOT = Path(__file__).resolve().parents[1]
ROOT = DEV_ROOT.parent
sys.path.insert(0, str(DEV_ROOT))

from scripts import check_drift  # noqa: E402

MANIFEST_PATH = DEV_ROOT / "contracts" / "drift_checks.json"
CI_PATH = ROOT / ".github" / "workflows" / "ci.yml"
CONTRACTS_SCRIPT = DEV_ROOT / "scripts" / "check-contracts.sh"

REQUIRED_CATEGORIES = (
    "contract",
    "schema",
    "vocab",
    "sse",
    "cli",
    "canonical-name",
    "dependency",
    "state-writer",
    "docs",
)


def _function_names(path: Path) -> frozenset[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return frozenset(
        node.name for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    )


def _assert_target_exists(target: str) -> None:
    parts = target.split("::")
    path = DEV_ROOT / parts[0]
    assert path.is_file(), f"missing test target file: {target}"
    if len(parts) == 1:
        return
    assert len(parts) == 2, target
    assert parts[1] in _function_names(path), f"missing test function: {target}"


def test_drift_manifest_covers_required_categories_and_valid_targets():
    assert MANIFEST_PATH.is_file(), MANIFEST_PATH
    manifest = check_drift.load_manifest()
    assert manifest["version"] == 1
    assert manifest["ticket"] == 492

    errors = check_drift.validate_manifest(manifest)
    assert errors == [], errors

    categories = manifest["categories"]
    assert set(REQUIRED_CATEGORIES) <= set(categories)
    for category in REQUIRED_CATEGORIES:
        checks = categories[category]["checks"]
        assert checks, category
        for check in checks:
            if check["kind"] == "pytest":
                assert check["targets"], category
                for target in check["targets"]:
                    _assert_target_exists(target)
            elif check["kind"] == "command":
                assert check["cmd"], category
            else:
                raise AssertionError(f"unknown drift check kind: {check}")


def test_validate_manifest_flags_missing_category_and_bad_targets(tmp_path):
    manifest = check_drift.load_manifest()
    broken = json.loads(json.dumps(manifest))
    del broken["categories"]["sse"]
    broken["categories"]["vocab"]["checks"].append(
        {"kind": "pytest", "targets": ["tests/test_missing_drift_target.py"]})
    broken["categories"]["dependency"]["checks"].append(
        {"kind": "command", "cmd": ["scripts/does_not_exist.py"], "cwd": "dev"})
    errors = check_drift.validate_manifest(broken)
    joined = "\n".join(errors)
    assert "missing required categories" in joined
    assert "sse" in joined
    assert "missing test target file" in joined
    assert "scripts/does_not_exist.py" in joined


def test_run_manifest_records_pass_fail_and_exit_status(tmp_path):
    manifest = {
        "version": 1,
        "ticket": 492,
        "required_categories": ["contract", "vocab"],
        "categories": {
            "contract": {"checks": [
                {"kind": "pytest", "targets": ["tests/test_a.py"]}]},
            "vocab": {"checks": [
                {"kind": "command", "cmd": ["-m", "scripts.ok"]}]},
        },
    }
    calls: list[str] = []

    def fake_runner(check, *, dev_root, python_bin):
        calls.append(check.get("targets", check.get("cmd"))[0])
        return {"passed": check.get("kind") == "command",
                "detail": "ok" if check.get("kind") == "command" else "boom",
                "output": ""}

    report = check_drift.run_manifest(
        manifest, categories=["contract", "vocab"], runner=fake_runner)
    assert report["ok"] is False
    assert report["total"] == 2
    assert report["passed"] == 1
    assert report["failed"] == 1
    assert [result["category"] for result in report["results"]] == [
        "contract", "vocab"]
    assert calls == ["tests/test_a.py", "-m"]

    only_ok = check_drift.run_manifest(
        manifest, categories=["vocab"], runner=fake_runner)
    assert only_ok["ok"] is True
    assert only_ok["total"] == 1


def test_drift_runner_cli_validate_and_list(capsys):
    assert check_drift.main(["--validate-only"]) == 0
    assert check_drift.main(["--list"]) == 0
    out = capsys.readouterr().out
    for category in REQUIRED_CATEGORIES:
        assert category in out


def test_ci_quality_gate_wires_all_drift_and_quality_commands():
    text = CI_PATH.read_text(encoding="utf-8")
    assert "integration/**" in text
    assert "dev/scripts/test.sh -q tests/test_attempt_cleanup.py" in text
    for command in (
        "scripts/check_drift.py",
        "scripts/check_regression_coverage.py",
        "scripts/flaky_governance.py --check",
        "scripts/test_shard.py",
        "scripts/check_perf_gate.py",
    ):
        assert command in text, f"ci.yml missing quality gate command: {command}"
    assert "tests/runtime_model" in text
    # Backend tests run through the sharded entrypoint.
    assert "--shards" in text and "--shard" in text


def test_local_contract_gate_invokes_drift_runner():
    text = CONTRACTS_SCRIPT.read_text(encoding="utf-8")
    assert "scripts/check_drift.py" in text
    assert "scripts/check_perf_gate.py" in text or "perf" in text
