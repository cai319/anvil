"""Exercise the gate against real pytest collection, filters and report phases."""
from __future__ import annotations

import ast
import json
import os
import re
from pathlib import Path
import subprocess
import sys

import pytest

DEV = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEV))

from scripts.workflow_regressions import required_targets  # noqa: E402


@pytest.mark.parametrize("mode", [
    "pass", "skip", "fail", "xfail", "xpass", "deselect", "missing", "collect-only",
])
def test_replay_requires_every_instance_to_run_and_pass(tmp_path, mode):
    (tmp_path / "conftest.py").write_text("""
from scripts.workflow_regressions import ReplayGate

def pytest_configure(config):
    config.pluginmanager.register(ReplayGate({
        "test_sample.py::test_required": {"incident"}
    }))
""", encoding="utf-8")
    source = """
import pytest

@pytest.mark.parametrize("mode", ["control", MODE])
def test_required(mode):
    if mode == "skip":
        pytest.skip("not executed")
    if mode == "fail":
        assert False
    if mode == "xfail":
        pytest.xfail("known problem")

def test_unmapped():
    pytest.skip("outside gate")
""".replace("MODE", repr(mode))
    if mode == "missing":
        source = source.replace("def test_required", "def test_unlisted")
    if mode == "xpass":
        source = source.replace("def test_required", "@pytest.mark.xfail\ndef test_required")
    (tmp_path / "test_sample.py").write_text(source, encoding="utf-8")
    args = {"deselect": ["-k", "control"], "collect-only": ["--collect-only"]}
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", *args.get(mode, [])],
        cwd=tmp_path, capture_output=True, text=True,
        env={**os.environ, "PYTHONPATH": str(DEV), "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
             "PYTEST_ADDOPTS": ""})
    output = proc.stdout + proc.stderr
    assert proc.returncode == (0 if mode == "pass" else 1), output
    assert ("NOT PASSED [incident] test_sample.py::test_required" in output) == (
        mode != "pass"), output


def test_missing_required_file_cannot_disappear_from_shard(tmp_path):
    contracts = tmp_path / "contracts"
    contracts.mkdir()
    manifest = {"version": 1, "entries": [{"id": "lost",
                 "verification": ["tests/test_gone.py::test_missing"]}]}
    (contracts / "historical_regression_map.json").write_text(
        json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="missing target"):
        required_targets(tmp_path)


def test_ci_applies_replay_gate_to_backend_shards():
    workflow = (DEV.parent / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "-p scripts.workflow_regressions --workflow-shard ${{ matrix.shard }}/4" in workflow
    assert "REGRESSION_BASE_SHA: ${{ github.event.pull_request.base.sha }}" in workflow
    assert "dev/scripts/test.sh -q tests/test_workflow_regression_gate.py" in workflow
    targets = required_targets()
    ids = set().union(*targets.values())
    assert {"system-restart-suspend-adr-0007", "C09-background-idle-rss",
            "C10-handoff-ownership", "C10-stream-error", "C10-empty-resume",
            "S3-wake-budget-manual-retry", "interrupted-writer-527"} <= ids


def test_every_incident_replay_is_registered():
    required = set(required_targets())
    for module in ("runtime_continuity", "wake_accounting", "workflow_incidents"):
        rel = f"tests/test_{module}.py"
        tree = ast.parse((DEV / rel).read_text(encoding="utf-8"))
        discovered = {f"{rel}::{node.name}" for node in tree.body
                      if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                      and node.name.startswith("test_")}
        assert discovered and discovered <= required, discovered - required


def test_historical_topics_retain_the_replay_inventory():
    manifest = json.loads((DEV / "contracts/workflow_regressions.json").read_text(encoding="utf-8"))
    topics = {e["id"]: e for e in manifest["entries"] if e["id"].startswith("history-topic-")}
    assert {f"history-topic-{i:02d}" for i in range(1, 34)} <= topics.keys()
    assert len({n for e in topics.values() for n in e["related_issues"]}) >= 463
    # First rollout has no workflow manifest on the target branch yet.
    targets = required_targets()
    assert len(targets) >= 748
    assert len(set().union(*targets.values())) >= 95

    base = os.environ.get("REGRESSION_BASE_SHA")
    if base:
        _check_base(base, targets)


def _missing_links(entries, targets):
    return sorted((e["id"], node) for e in entries for node in e["verification"]
                  if not node.startswith("frontend/") and e["id"] not in targets.get(node, ()))


def _check_base(base, targets):
    # The quality job fetches the PR base for OpenAPI before running this check.
    # Only the new manifest may be absent on first rollout. A fetch error fails closed.
    assert re.fullmatch(r"[a-f0-9]{40}", base)

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=DEV.parent, text=True)

    original = "dev/contracts/historical_regression_map.json"
    added = "dev/contracts/workflow_regressions.json"
    paths = git("ls-tree", "--name-only", base, "--", original, added).splitlines()
    assert original in paths
    for path in paths:
        entries = json.loads(git("show", f"{base}:{path}"))["entries"]
        removed = _missing_links(entries, targets)
        assert not removed, f"removed historical regressions: {removed}"


def test_swapping_equal_numbers_of_regressions_does_not_preserve_coverage():
    old = [{"id": "A", "verification": ["test_a", "frontend/example"]},
           {"id": "B", "verification": ["test_b"]}]
    assert _missing_links(old, {"test_a": {"A"}, "test_b": {"B"}, "new": {"A"}}) == []
    assert _missing_links(old, {"test_a": {"B"}, "test_b": {"A"}}) == [
        ("A", "test_a"), ("B", "test_b")]
    assert _missing_links(old, {"test_a": {"A"}, "unrelated": {"B"}}) == [("B", "test_b")]
