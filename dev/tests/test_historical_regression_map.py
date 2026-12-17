"""#443: historical bug -> deterministic regression mapping integrity.

Guards the traceable mapping manifest, the preserved acceptance baseline areas
and the single acceptance entry point's checklist output.
"""
from __future__ import annotations

import ast
import importlib.util
import json
from functools import lru_cache
from pathlib import Path

DEV_ROOT = Path(__file__).resolve().parents[1]
ROOT = DEV_ROOT.parent
MAP_PATH = DEV_ROOT / "contracts" / "historical_regression_map.json"
BASELINE_PATH = DEV_ROOT / "contracts" / "acceptance_baseline.json"

REQUIRED_SPEC_AREAS = {
    "subagent_hint",
    "issue_board_inbox",
    "evidence_ttl",
    "quota_failure",
    "run_lifecycle_queue_recovery",
    "prompt_wake_context",
    "human_mention_lifecycle",
    "human_todo_inbox",
    "lesson_consolidation",
    "published_snapshot_pinning",
    "task_workflow_timeline_reads",
    "refusals_permissions_contracts",
    "workspace_lease_and_managed_paths",
    "task_delete_and_termination",
    "planning_brief_pin_and_reconcile",
    "recent_recovery_hitl_and_loop",
    "clarification_brief_lifecycle",
    "task_execution_board_inbox_v1877",
}

# Areas ①-⑥ are the pre-#443 deterministic baseline and must not shrink.
MIN_CHECKS_BY_AREA = {"1": 1, "2": 2, "3": 3, "4": 8, "5": 6, "6": 6}


@lru_cache(maxsize=None)
def _function_names(path: Path) -> frozenset[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return frozenset(
        node.name for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    )


def _assert_target_exists(target: str) -> None:
    parts = target.split("::")
    path = DEV_ROOT / parts[0]
    assert path.is_file(), f"missing test file for {target}: {path}"
    if len(parts) == 1:
        return
    assert len(parts) == 2, f"unsupported target path: {target}"
    assert parts[1] in _function_names(path), (
        f"missing test function for {target}")


def _load_map() -> dict:
    assert MAP_PATH.is_file(), f"missing mapping manifest: {MAP_PATH}"
    return json.loads(MAP_PATH.read_text(encoding="utf-8"))


def _load_baseline() -> dict:
    return json.loads(BASELINE_PATH.read_text(encoding="utf-8"))


def test_historical_map_covers_all_spec_areas_and_targets_exist():
    mapping = _load_map()
    baseline = _load_baseline()
    baseline_area_ids = {str(area["id"]) for area in baseline["areas"]}

    assert mapping["ticket"] == 443
    assert mapping["parent_spec"] == 442
    assert mapping["deterministic"] is True
    assert set(mapping["areas"]) >= REQUIRED_SPEC_AREAS

    entries = mapping["entries"]
    assert entries
    ids = [entry["id"] for entry in entries]
    assert len(ids) == len(set(ids)), "duplicate historical bug ids"
    covered_areas = {entry["area"] for entry in entries}
    assert REQUIRED_SPEC_AREAS <= covered_areas

    for entry in entries:
        assert entry["area"] in mapping["areas"], entry["id"]
        assert entry["historical_fix"].strip(), entry["id"]
        assert entry["source"].strip(), entry["id"]
        assert entry["status"] in {"covered", "gap-filled"}, entry["id"]
        assert str(entry["acceptance_area"]) in baseline_area_ids, entry["id"]
        verification = entry.get("verification") or []
        assert verification, entry["id"]
        for target in verification:
            _assert_target_exists(target)


def test_gap_filled_entries_are_referenced_by_new_acceptance_area():
    mapping = _load_map()
    baseline = _load_baseline()
    area7 = next(area for area in baseline["areas"] if area["id"] == "7")
    targets = {
        target
        for check in area7["checks"] if check.get("kind") == "pytest"
        for target in check.get("targets") or []
    }
    gap_entries = [
        entry for entry in mapping["entries"]
        if entry["status"] == "gap-filled"
    ]
    assert gap_entries
    missing = [
        entry["id"] for entry in gap_entries
        if not (set(entry.get("verification") or []) & targets)
    ]
    assert not missing, missing


def test_acceptance_baseline_keeps_prior_areas_and_all_targets_exist():
    baseline = _load_baseline()
    areas = {str(area["id"]): area for area in baseline["areas"]}
    for area_id, minimum in MIN_CHECKS_BY_AREA.items():
        assert area_id in areas, f"missing preserved area {area_id}"
        assert len(areas[area_id].get("checks") or []) >= minimum

    assert "7" in areas
    assert len(areas["7"].get("checks") or []) >= 7
    assert "23" in areas
    assert len(areas["23"].get("checks") or []) >= 5
    total_checks = sum(len(area.get("checks") or [])
                       for area in baseline["areas"])
    assert total_checks >= sum(MIN_CHECKS_BY_AREA.values()) + 7
    assert baseline["historical_regression_map"] == (
        "contracts/historical_regression_map.json")
    assert baseline["performance_baseline"]["results"].endswith(
        "historical-baseline.json")

    for area in baseline["areas"]:
        for check in area.get("checks") or []:
            if check.get("kind") == "pytest":
                for target in check.get("targets") or []:
                    _assert_target_exists(target)
            elif check.get("kind") == "script":
                assert (ROOT / str(check["script"])).is_file(), check


def test_verify_acceptance_list_prints_mapping_and_new_area(capsys):
    script = DEV_ROOT / "scripts" / "verify_acceptance.py"
    spec = importlib.util.spec_from_file_location(
        "verify_acceptance_under_test", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.main(["--list"]) == 0
    out = capsys.readouterr().out
    assert "Historical regression map (#443)" in out
    assert "projected-mcp-json-managed-path" in out
    assert "clarify-accepted-prefix-and-persisted-gate" in out
    assert "clarification brief lifecycle & interaction (#458)" in out
    assert "task execution gates, board closeout & inbox convergence (#465)" in out
    assert "task-execution-gates-and-creation-only-board" in out
    assert "issue-board-empty-autopass-human-completion-h6-deadend" in out
    assert "inbox-decision-only-board-bucket-and-final-summary" in out
    assert "final-review-feedback-routing-physical-slices" in out
    assert "historical regression & performance prerequisites (#443)" in out
    assert "⑦" in out
    assert "㉒" in out
    assert "㉓" in out
    assert "Performance baseline prerequisites (#443)" in out
