"""Fail closed on missing or unexecuted historical backend regressions.

Run locally with python dev/scripts/workflow_regressions.py. CI loads this
as a pytest plugin on the existing backend shards, without a second replay.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

DEV = Path(__file__).resolve().parents[1]
NODE = re.compile(r"tests/(?:\w+/)*test_\w+\.py::test_\w+")


def required_targets(dev: Path = DEV) -> dict[str, set[str]]:
    """Map function selectors to incidents; only frontend entries run elsewhere."""
    required: dict[str, set[str]] = {}
    ids: set[str] = set()
    for name in ("historical_regression_map", "workflow_regressions"):
        path = dev / "contracts" / f"{name}.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        if manifest["version"] != 1 or not manifest["entries"]:
            raise ValueError(f"{path}: expected a non-empty v1 manifest")
        for entry in manifest["entries"]:
            incident = entry["id"]
            if not incident or incident in ids:
                raise ValueError(f"{path}: empty or duplicate incident {incident!r}")
            ids.add(incident)
            targets = entry["verification"]
            if name == "historical_regression_map":
                targets = [t for t in targets if not t.startswith("frontend/")]
            if not targets:
                raise ValueError(f"{incident}: no backend regressions")
            for target in targets:
                if not NODE.fullmatch(target) or not (dev / target.split("::")[0]).is_file():
                    raise ValueError(f"{incident}: invalid or missing target {target}")
                required.setdefault(target, set()).add(incident)
    return required


class ReplayGate:
    """Require a full successful pytest protocol for each parameter instance."""

    def __init__(self, targets: dict[str, set[str]]):
        self.targets = targets
        self.missing = set(targets)
        self.pending: dict[str, set[str]] = {}
        self.rejected: set[str] = set()

    def pytest_itemcollected(self, item):
        # Before -k, -m and custom collection filters can discard any instances.
        target = item.nodeid.partition("[")[0]
        if target in self.targets:
            self.missing.discard(target)
            self.pending[item.nodeid] = {"setup", "call", "teardown"}

    def pytest_runtest_logreport(self, report):
        if report.nodeid not in self.pending:
            return
        if not report.passed or hasattr(report, "wasxfail"):
            self.rejected.add(report.nodeid)
        self.pending[report.nodeid].discard(report.when)

    def pytest_sessionfinish(self, session, exitstatus):
        incomplete = {key for key, phases in self.pending.items() if phases}
        problems = self.missing | incomplete | self.rejected
        terminal = session.config.pluginmanager.get_plugin("terminalreporter")
        if terminal:
            terminal.ensure_newline()
            terminal.write_sep("=", f"Historical regression gate: {len(self.targets)} "
                               f"functions, {len(self.pending)} instances")
            for node in sorted(problems):
                ids = ", ".join(sorted(self.targets[node.partition("[")[0]]))
                terminal.write_line(f"NOT PASSED [{ids}] {node}", red=True)
        if problems and exitstatus == pytest.ExitCode.OK:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_addoption(parser):
    parser.addoption("--workflow-shard", help="Required backend shard, INDEX/COUNT")


def pytest_configure(config):
    from scripts.test_shard import assign_shards, discover_test_files

    targets = required_targets()
    shard = config.getoption("--workflow-shard")
    if shard:
        index, count = map(int, shard.split("/"))
        if not 1 <= index <= count:
            raise pytest.UsageError("invalid --workflow-shard")
        files = set(assign_shards(discover_test_files(), count)[index - 1])
        targets = {key: ids for key, ids in targets.items() if key.split("::")[0] in files}
    if not targets:
        raise pytest.UsageError("empty historical regression gate")
    config.pluginmanager.register(ReplayGate(targets))


if __name__ == "__main__":
    raise SystemExit(subprocess.call(
        [str(DEV / "scripts/test.sh"), "-p", "scripts.workflow_regressions",
         "-q", "-rsxX", "--tb=short", *sorted(required_targets())], cwd=DEV,
        env={**os.environ, "ANVIL_PERF": "1"}))
