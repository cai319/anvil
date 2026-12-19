"""#492: fixed performance/soak gate and committed quality baseline."""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

DEV_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEV_ROOT))

from scripts import check_perf_gate as gate  # noqa: E402
from scripts.benchmarks import v18x_perf  # noqa: E402


def _passing_reports(baseline: dict) -> dict:
    recorded = baseline["recorded"]
    v18x_metrics = copy.deepcopy(recorded["v18x"]["metrics"])
    return {
        "v18x": {
            "metrics": v18x_metrics,
            "gate": {
                **{name[: -len("_p95_ms")]: True
                   for name in v18x_perf.BUDGETS_MS},
                "isolation": True,
            },
            "isolation": {"leaks": 0, "slices_checked": 200},
        },
        "execution": copy.deepcopy(recorded["execution"]),
        "slo": {
            "metrics": copy.deepcopy(recorded["slo"]["metrics"]),
            "thresholds": copy.deepcopy(recorded["slo"].get("thresholds", {})),
            "alerts": [],
        },
        "soak": {
            **copy.deepcopy(recorded["soak"]),
            "passed": True,
            "stuck_suspended_count": 0,
            "revived_terminal_count": 0,
            "hard_anomaly_count": 0,
            "orchestrator_errors": 0,
        },
    }


def test_manifest_and_committed_baseline_are_valid():
    manifest = gate.load_manifest()
    assert manifest["version"] == 1
    assert manifest["ticket"] == 492
    assert gate.validate_manifest(manifest) == []
    assert gate.BASELINE_PATH.is_file()

    baseline = json.loads(gate.BASELINE_PATH.read_text(encoding="utf-8"))
    assert baseline["meta"]["ticket"] == 492
    assert set(baseline["sources"]) >= {
        "execution", "slo", "historical", "p1_gate"}
    assert set(baseline["recorded"]) >= {"execution", "slo", "v18x", "soak"}
    # Budgets are fixed in the manifest and must stay aligned with the fixture.
    assert manifest["perf"]["v18x_perf"]["budgets_ms"] == v18x_perf.BUDGETS_MS


def test_validate_manifest_detects_budget_and_baseline_drift(tmp_path):
    manifest = gate.load_manifest()
    broken = copy.deepcopy(manifest)
    broken["perf"]["v18x_perf"]["budgets_ms"]["cold_packet_p95_ms"] = 0.0
    broken["soak"]["rounds"] = 0
    broken["baseline"] = "scripts/benchmarks/baselines/missing.json"
    errors = gate.validate_manifest(broken)
    joined = "\n".join(errors)
    assert "cold_packet_p95_ms" in joined
    assert "rounds" in joined
    assert "missing.json" in joined


def test_evaluate_gate_passes_and_flags_each_regression():
    manifest = gate.load_manifest()
    baseline = gate.load_baseline()
    reports = _passing_reports(baseline)
    result = gate.evaluate_gate(reports, baseline, manifest)
    assert result["ok"] is True, result["failures"]

    def failures_for(mutator) -> str:
        mutated = copy.deepcopy(reports)
        mutator(mutated)
        evaluated = gate.evaluate_gate(mutated, baseline, manifest)
        assert evaluated["ok"] is False
        return "\n".join(evaluated["failures"])

    def slow_v18x(reports):
        reports["v18x"]["metrics"]["cold_packet"]["p95_ms"] = (
            v18x_perf.BUDGETS_MS["cold_packet_p95_ms"] + 5.0)
        reports["v18x"]["gate"]["cold_packet"] = False

    assert "cold_packet" in failures_for(slow_v18x)

    def leak(reports):
        reports["v18x"]["isolation"]["leaks"] = 1

    assert "isolation" in failures_for(leak)

    def slow_tick(reports):
        reports["execution"]["scheduler_tick"]["tick"]["p95_ms"] *= 10.0

    assert "scheduler_tick.tick.p95_ms" in failures_for(slow_tick)

    def audit_violation(reports):
        reports["execution"]["invariant_audit"]["ok"] = False
        reports["execution"]["invariant_audit"]["total"] = 2

    assert "invariant" in failures_for(audit_violation)

    def lease_fence(reports):
        reports["slo"]["metrics"]["lease_fence_violations"] = 1.0

    assert "lease_fence_violations" in failures_for(lease_fence)

    def stuck_soak(reports):
        reports["soak"]["passed"] = False
        reports["soak"]["stuck_suspended_count"] = 1

    assert "soak" in failures_for(stuck_soak)


def test_v18x_context_packet_profile_is_recorded_and_gated():
    manifest = gate.load_manifest()
    baseline = gate.load_baseline()
    reports = _passing_reports(baseline)
    reports["v18x"]["context_packet"] = {
        "baseline": dict(v18x_perf.CONTEXT_PACKET_BASELINE),
        "targets": dict(v18x_perf.CONTEXT_PACKET_TARGETS),
        "comparison": {"assembly_queries_reduction_pct": 40.0},
        "gate": {"packet_size": True, "token_cost": True,
                 "assembly_queries": True, "assembly_time": True},
        "metrics": {
            "packet_chars": {"mean_ms": 538.45},
            "packet_tokens": {"mean_ms": 196.9},
            "assembly_queries": {"mean_ms": 48.75},
        },
        "cold_packet_p95_ms": 0.60,
    }
    recorded = gate.extract_v18x_recorded(reports["v18x"])
    context = recorded["context_packet"]
    assert context["metrics"]["assembly_queries"]["mean"] == 48.75
    assert context["targets"] == v18x_perf.CONTEXT_PACKET_TARGETS

    result = gate.evaluate_gate(reports, baseline, manifest)
    assert result["ok"] is True, result["failures"]

    reports["v18x"]["context_packet"]["gate"]["assembly_queries"] = False
    failed = gate.evaluate_gate(reports, baseline, manifest)
    assert failed["ok"] is False
    assert any("context_packet gate failed: assembly_queries" in msg
               for msg in failed["failures"])


def test_run_gate_uses_injectable_runners_and_reports_checks(tmp_path):
    manifest = gate.load_manifest()
    baseline = gate.load_baseline()
    reports = _passing_reports(baseline)
    calls: list[str] = []

    def fake_v18x(*args, **kwargs):
        calls.append("v18x")
        return reports["v18x"]

    def fake_execution(*args, **kwargs):
        calls.append("execution")
        return reports["execution"]

    def fake_slo(*args, **kwargs):
        calls.append("slo")
        return reports["slo"]

    def fake_soak(*args, **kwargs):
        calls.append("soak")
        return reports["soak"]

    result = gate.run_gate(
        manifest, baseline, workdir=tmp_path,
        v18x_runner=fake_v18x, execution_runner=fake_execution,
        slo_runner=fake_slo, soak_runner=fake_soak)
    assert result["ok"] is True, result["failures"]
    assert calls == ["v18x", "execution", "slo", "soak"]
    assert set(result["checks"]) == {"v18x", "execution", "slo", "soak"}


def test_cli_validate_only_and_list(capsys):
    assert gate.main(["--validate-only"]) == 0
    out = capsys.readouterr().out
    assert "perf/soak gate" in out
    assert gate.main(["--list"]) == 0
    listed = capsys.readouterr().out
    assert "quality-gate.json" in listed


def test_subprocess_env_isolates_runtime_data_from_workspace(
        tmp_path, monkeypatch):
    live = tmp_path / "live-data"
    live.mkdir()
    monkeypatch.setenv("ANVIL_DATA_DIR", str(live))
    monkeypatch.setenv("ANVIL_AGENTS_DIR", str(live / "agents"))
    root = tmp_path / "isolated-data"
    env = gate._subprocess_env(root)
    rels = dict(gate._ISOLATED_ENV_PATHS)
    assert Path(env["ANVIL_DATA_DIR"]) == root
    for key in ("ANVIL_AGENTS_DIR", "ANVIL_REPOS_DIR",
                "ANVIL_TASK_WORKSPACES_DIR", "ANVIL_KNOWLEDGE_REPOS_DIR",
                "ANVIL_CHANNELS_DIR", "ANVIL_ROLE_EVAL_DIR",
                "ANVIL_RUNTIME_PROPOSALS_DIR", "ANVIL_ROLE_IMPORTS_DIR"):
        value = Path(env[key])
        assert value == root / rels[key], (key, value)
        assert value.is_dir()
        assert not str(value).startswith(str(live))
    assert Path(env["ANVIL_SQLITE_PATH"]) == root / "anvil.db"
    assert Path(env["ANVIL_GRAPH_DB_PATH"]) == root / "anvil-graph.db"
