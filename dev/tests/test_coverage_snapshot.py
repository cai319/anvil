"""v1.70 基准设施：覆盖率快照可重复生成、保存与比较基线。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

# dev/tests/test_coverage_snapshot.py -> dev
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.benchmarks import coverage_snapshot as cov  # noqa: E402


def _payload() -> dict:
    return {
        "totals": {
            "percent_covered": 82.5,
            "num_statements": 400,
            "missing_lines": 70,
        },
        "files": {
            "anvil/a.py": {
                "summary": {
                    "percent_covered": 90.0,
                    "num_statements": 100,
                    "missing_lines": 10,
                },
            },
            "anvil/b.py": {
                "summary": {
                    "percent_covered": 75.0,
                    "num_statements": 300,
                    "missing_lines": 60,
                },
            },
        },
    }


def test_summarize_coverage_keeps_totals_and_files():
    summary = cov.summarize_coverage(_payload())

    assert summary["totals"]["percent_covered"] == 82.5
    assert summary["totals"]["num_statements"] == 400
    assert summary["files"]["anvil/a.py"]["percent_covered"] == 90.0
    assert set(summary["files"]) == {"anvil/a.py", "anvil/b.py"}


def test_build_snapshot_is_repeatable_for_same_input():
    first = cov.build_snapshot(_payload(), command="pytest", generated_at="T1")
    second = cov.build_snapshot(_payload(), command="pytest", generated_at="T1")

    assert first == second
    assert first["schema"] == 1
    assert first["command"] == "pytest"
    assert first["totals"]["percent_covered"] == 82.5


def test_compare_snapshots_reports_regressions():
    baseline = cov.build_snapshot(_payload(), generated_at="T1")
    lower = _payload()
    lower["totals"]["percent_covered"] = 80.0
    lower["files"]["anvil/a.py"]["summary"]["percent_covered"] = 70.0
    current = cov.build_snapshot(lower, generated_at="T2")

    result = cov.compare_snapshots(current, baseline)

    assert result["ok"] is False
    assert result["overall_delta"] == -2.5
    assert [item["file"] for item in result["regressions"]] == ["anvil/a.py"]


def test_compare_snapshots_within_tolerance_is_ok():
    baseline = cov.build_snapshot(_payload(), generated_at="T1")
    slightly_lower = _payload()
    slightly_lower["totals"]["percent_covered"] = 82.0
    current = cov.build_snapshot(slightly_lower, generated_at="T2")

    result = cov.compare_snapshots(current, baseline, tolerance=0.5)

    assert result["ok"] is True
    assert result["regressions"] == []


def test_coverage_available_returns_bool():
    assert isinstance(cov.coverage_available(), bool)


def test_generate_coverage_json_explains_missing_dependency(tmp_path, monkeypatch):
    monkeypatch.setattr(cov, "coverage_available", lambda: False)

    with pytest.raises(RuntimeError, match="coverage is not installed"):
        cov.generate_coverage_json(
            ["tests"], data_file=tmp_path / ".coverage",
            json_out=tmp_path / "coverage.json", cwd=tmp_path)
