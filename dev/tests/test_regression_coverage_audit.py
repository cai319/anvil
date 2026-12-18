"""#492: automated historical bug -> permanent regression scenario coverage."""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

DEV_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEV_ROOT))

from scripts import check_regression_coverage as coverage  # noqa: E402


def _write_test_file(root: Path, rel: str, names: list[str]) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "\n\n".join(f"def {name}():\n    pass" for name in names)
    path.write_text(body + "\n", encoding="utf-8")


def _minimal_map() -> dict:
    return {
        "version": 1,
        "ticket": 443,
        "parent_spec": 442,
        "deterministic": True,
        "areas": ["quality_area"],
        "entries": [{
            "id": "quality-fault",
            "area": "quality_area",
            "historical_fix": "inject fault and recover",
            "source": "#492",
            "status": "covered",
            "acceptance_area": "24",
            "scenario": {
                "kind": "fault_injection",
                "deterministic": True,
                "faults": ["sqlite_busy"],
                "mechanisms": ["random_interleaving"],
                "repro": "dev/scripts/test.sh tests/test_x.py -q",
            },
            "verification": ["tests/test_x.py::test_alpha"],
        }],
        "quality_gate_coverage": {
            "ticket": 492,
            "quality_areas": ["quality_area"],
            "required_fault_kinds": ["sqlite_busy"],
            "required_mechanisms": ["random_interleaving"],
            "regression_files": ["tests/test_x.py"],
        },
    }


def test_committed_map_passes_audit_and_covers_all_required_scenarios():
    mapping = coverage.load_map()
    baseline = coverage.load_baseline()
    report = coverage.audit_coverage(mapping, baseline)
    assert report["ok"] is True, report["errors"]
    summary = report["summary"]
    qgc = mapping["quality_gate_coverage"]
    assert set(qgc["required_fault_kinds"]) <= set(summary["covered_faults"])
    assert set(qgc["required_mechanisms"]) <= set(
        summary["covered_mechanisms"])
    assert summary["regression_files"] >= 5
    assert summary["entries"] >= 45


def test_audit_detects_uncovered_test_function_and_missing_targets(tmp_path):
    _write_test_file(tmp_path, "tests/test_x.py", ["test_alpha", "test_beta"])
    mapping = _minimal_map()
    report = coverage.audit_coverage(mapping, dev_root=tmp_path)
    assert report["ok"] is False
    assert any(
        "uncovered regression test functions" in error
        and "test_beta" in error for error in report["errors"])

    mapping["entries"][0]["verification"].append(
        "tests/test_x.py::test_missing")
    report = coverage.audit_coverage(mapping, dev_root=tmp_path)
    assert any("missing test function" in error for error in report["errors"])


def test_audit_detects_missing_required_fault_and_mechanism(tmp_path):
    _write_test_file(tmp_path, "tests/test_x.py", ["test_alpha"])
    mapping = _minimal_map()
    mapping["quality_gate_coverage"]["required_fault_kinds"].append(
        "migration_recovery")
    mapping["quality_gate_coverage"]["required_mechanisms"].append(
        "contract_drift")
    report = coverage.audit_coverage(mapping, dev_root=tmp_path)
    joined = "\n".join(report["errors"])
    assert "missing required fault coverage" in joined
    assert "migration_recovery" in joined
    assert "missing required mechanism coverage" in joined
    assert "contract_drift" in joined


def test_audit_requires_deterministic_scenario_for_quality_areas(tmp_path):
    _write_test_file(tmp_path, "tests/test_x.py", ["test_alpha"])
    mapping = _minimal_map()
    mapping["entries"][0]["scenario"]["deterministic"] = False
    mapping["entries"][0]["scenario"]["repro"] = ""
    errors = "\n".join(
        [e for e in coverage.audit_coverage(
            mapping, dev_root=tmp_path)["errors"]])
    assert "scenario.deterministic" in errors
    assert "scenario.repro" in errors

    del mapping["entries"][0]["scenario"]
    errors = "\n".join(
        coverage.audit_coverage(mapping, dev_root=tmp_path)["errors"])
    assert "missing scenario" in errors


def test_cli_json_reports_success_and_failure(tmp_path, capsys):
    assert coverage.main(["--check", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["summary"]["regression_files"] >= 5

    mapping = _minimal_map()
    mapping["entries"][0]["verification"] = ["tests/does_not_exist.py"]
    bad = tmp_path / "bad-map.json"
    bad.write_text(json.dumps(mapping), encoding="utf-8")
    assert coverage.main(["--map", str(bad), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["errors"]


def test_fixture_map_copy_keeps_existing_entries_untouched():
    mapping = coverage.load_map()
    original_ids = {entry["id"] for entry in mapping["entries"]}
    assert "subagent-hint-default-wake" in original_ids
    assert "final-review-feedback-routing-physical-slices" in original_ids
    # Existing #443 metadata stays intact while #492 extends the manifest.
    assert mapping["ticket"] == 443
    assert mapping["parent_spec"] == 442
    assert mapping["quality_gate_coverage"]["ticket"] == 492
    assert copy.deepcopy(mapping) == mapping
