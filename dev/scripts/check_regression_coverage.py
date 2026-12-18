#!/usr/bin/env python3
"""#492: auditable historical bug -> permanent regression scenario coverage.

Extends the #443 manifest integrity check with automated coverage validation:

* every verification target exists (file, or Python test function);
* entries in the #492 quality areas declare a deterministic ``scenario``
  (kind, faults/mechanisms, repro command);
* every required fault kind (SQLite busy, commit fail, crash point, restart,
  lease expiry, queue overflow, migration recovery) and governance mechanism
  is mapped to at least one existing test target;
* every test function in the declared regression files is referenced by the
  mapping (bidirectional coverage, so new regression tests cannot be added
  without an auditable bug mapping).

Usage (from repo root or dev/)::

    python dev/scripts/check_regression_coverage.py --check
    python dev/scripts/check_regression_coverage.py --check --json
"""
from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path

DEV_ROOT = Path(__file__).resolve().parents[1]
ROOT = DEV_ROOT.parent
MAP_PATH = DEV_ROOT / "contracts" / "historical_regression_map.json"
BASELINE_PATH = DEV_ROOT / "contracts" / "acceptance_baseline.json"

VALID_STATUSES = frozenset({"covered", "gap-filled"})


def load_map(path: Path | str | None = None) -> dict:
    target = Path(path) if path else MAP_PATH
    return json.loads(target.read_text(encoding="utf-8"))


def load_baseline(path: Path | str | None = None) -> dict:
    target = Path(path) if path else BASELINE_PATH
    return json.loads(target.read_text(encoding="utf-8"))


def _function_names(path: Path) -> frozenset[str]:
    if path.suffix != ".py":
        return frozenset()
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return frozenset()
    return frozenset(
        node.name for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    )


def _test_function_names(path: Path) -> frozenset[str]:
    return frozenset(
        name for name in _function_names(path) if name.startswith("test_"))


def _validate_target(target: str, dev_root: Path) -> list[str]:
    if not isinstance(target, str) or not target.strip():
        return ["empty verification target"]
    parts = target.split("::")
    if len(parts) == 1:
        path = dev_root / parts[0]
        if not path.is_file():
            return [f"missing test target file: {target}"]
        return []
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return [f"invalid verification target: {target}"]
    path = dev_root / parts[0]
    if not path.is_file():
        return [f"missing test target file: {target}"]
    if path.suffix != ".py":
        return [f"function target requires a Python test file: {target}"]
    if parts[1] not in _function_names(path):
        return [f"missing test function: {target}"]
    return []


def _scenario_errors(entry: dict) -> list[str]:
    entry_id = entry.get("id")
    scenario = entry.get("scenario")
    if not isinstance(scenario, dict):
        return [f"{entry_id}: missing scenario for quality area entry"]
    errors: list[str] = []
    if scenario.get("deterministic") is not True:
        errors.append(
            f"{entry_id}: scenario.deterministic must be true")
    if not str(scenario.get("repro") or "").strip():
        errors.append(f"{entry_id}: scenario.repro must be non-empty")
    if not str(scenario.get("kind") or "").strip():
        errors.append(f"{entry_id}: scenario.kind must be non-empty")
    for key in ("faults", "mechanisms"):
        value = scenario.get(key)
        if value is not None and not isinstance(value, list):
            errors.append(f"{entry_id}: scenario.{key} must be a list")
    return errors


def audit_coverage(mapping: dict, baseline: dict | None = None, *,
                   dev_root: Path = DEV_ROOT) -> dict:
    errors: list[str] = []
    if not isinstance(mapping, dict):
        return {"ok": False, "errors": ["mapping must be a JSON object"],
                "summary": {}}
    if mapping.get("version") != 1:
        errors.append("mapping version must be 1")
    if mapping.get("deterministic") is not True:
        errors.append("mapping deterministic must be true")
    areas = mapping.get("areas")
    if not isinstance(areas, list) or not areas:
        errors.append("mapping areas must be a non-empty list")
        areas = []
    entries = mapping.get("entries")
    if not isinstance(entries, list) or not entries:
        errors.append("mapping entries must be a non-empty list")
        entries = []
    baseline_areas: set[str] = set()
    if baseline is not None:
        baseline_areas = {
            str(area.get("id"))
            for area in baseline.get("areas") or []
            if isinstance(area, dict)
        }

    quality = mapping.get("quality_gate_coverage")
    if quality is not None and not isinstance(quality, dict):
        errors.append("quality_gate_coverage must be an object")
        quality = None
    quality_areas: set[str] = set()
    if quality:
        if quality.get("ticket") != 492:
            errors.append("quality_gate_coverage.ticket must be 492")
        qa = quality.get("quality_areas") or []
        if not isinstance(qa, list):
            errors.append("quality_gate_coverage.quality_areas must be a list")
        else:
            quality_areas = {str(item) for item in qa}
            for area in sorted(quality_areas):
                if area not in areas:
                    errors.append(
                        f"quality_gate_coverage area not declared: {area}")

    ids: set[str] = set()
    covered_faults: set[str] = set()
    covered_mechanisms: set[str] = set()
    referenced_by_file: dict[str, set[str]] = {}
    for index, entry in enumerate(entries):
        where = f"entries[{index}]"
        if not isinstance(entry, dict):
            errors.append(f"{where} must be an object")
            continue
        entry_id = str(entry.get("id") or "")
        if not entry_id:
            errors.append(f"{where}: missing id")
        elif entry_id in ids:
            errors.append(f"{where}: duplicate id {entry_id}")
        else:
            ids.add(entry_id)
        where = entry_id or where
        for field in ("area", "historical_fix", "source"):
            if not str(entry.get(field) or "").strip():
                errors.append(f"{where}: missing {field}")
        area = str(entry.get("area") or "")
        if area and area not in areas:
            errors.append(f"{where}: area {area!r} not declared in areas")
        status = entry.get("status")
        if status not in VALID_STATUSES:
            errors.append(f"{where}: invalid status {status!r}")
        acceptance_area = str(entry.get("acceptance_area") or "")
        if not acceptance_area:
            errors.append(f"{where}: missing acceptance_area")
        elif baseline is not None and acceptance_area not in baseline_areas:
            errors.append(
                f"{where}: acceptance_area {acceptance_area} not in "
                "acceptance baseline")
        verification = entry.get("verification")
        if not isinstance(verification, list) or not verification:
            errors.append(f"{where}: verification must be a non-empty list")
            verification = []
        for target in verification:
            errors.extend(
                f"{where}: {problem}"
                for problem in _validate_target(target, dev_root))
            if isinstance(target, str) and "::" in target:
                rel, func = target.split("::", 1)
                referenced_by_file.setdefault(rel, set()).add(func)
        scenario = entry.get("scenario")
        if area in quality_areas:
            errors.extend(_scenario_errors(entry))
        if isinstance(scenario, dict):
            faults = scenario.get("faults")
            if isinstance(faults, list):
                covered_faults.update(str(item) for item in faults)
            mechanisms = scenario.get("mechanisms")
            if isinstance(mechanisms, list):
                covered_mechanisms.update(str(item) for item in mechanisms)

    regression_files: list[str] = []
    if quality:
        required_faults = quality.get("required_fault_kinds") or []
        if not isinstance(required_faults, list):
            errors.append(
                "quality_gate_coverage.required_fault_kinds must be a list")
            required_faults = []
        missing_faults = [
            str(item) for item in required_faults
            if str(item) not in covered_faults
        ]
        if missing_faults:
            errors.append(
                "missing required fault coverage: " + ", ".join(missing_faults))
        required_mechanisms = quality.get("required_mechanisms") or []
        if not isinstance(required_mechanisms, list):
            errors.append(
                "quality_gate_coverage.required_mechanisms must be a list")
            required_mechanisms = []
        missing_mechanisms = [
            str(item) for item in required_mechanisms
            if str(item) not in covered_mechanisms
        ]
        if missing_mechanisms:
            errors.append(
                "missing required mechanism coverage: "
                + ", ".join(missing_mechanisms))
        files = quality.get("regression_files") or []
        if not isinstance(files, list):
            errors.append(
                "quality_gate_coverage.regression_files must be a list")
            files = []
        for rel in files:
            rel = str(rel)
            regression_files.append(rel)
            path = dev_root / rel
            if not path.is_file():
                errors.append(f"missing regression file: {rel}")
                continue
            expected = _test_function_names(path)
            referenced = referenced_by_file.get(rel, set())
            uncovered = sorted(expected - referenced)
            if uncovered:
                errors.append(
                    f"uncovered regression test functions in {rel}: "
                    + ", ".join(uncovered))
            if not expected:
                errors.append(
                    f"regression file has no test functions: {rel}")

    return {
        "ok": not errors,
        "errors": errors,
        "summary": {
            "entries": len(entries),
            "areas": len(areas),
            "quality_areas": len(quality_areas),
            "covered_faults": sorted(covered_faults),
            "covered_mechanisms": sorted(covered_mechanisms),
            "regression_files": len(regression_files),
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Audit historical bug -> regression scenario coverage (#492).")
    parser.add_argument("--map", type=Path, default=MAP_PATH)
    parser.add_argument("--baseline", type=Path, default=BASELINE_PATH)
    parser.add_argument("--check", action="store_true",
                        help="validate the mapping (default)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    try:
        mapping = load_map(args.map)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"regression coverage: cannot read map: {exc}", file=sys.stderr)
        return 2
    baseline = None
    if args.baseline.is_file():
        try:
            baseline = load_baseline(args.baseline)
        except (OSError, json.JSONDecodeError):
            baseline = None
    report = audit_coverage(mapping, baseline)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif report["ok"]:
        summary = report["summary"]
        print(
            f"regression coverage ok: {summary['entries']} entries, "
            f"{summary['regression_files']} regression files, faults="
            f"{len(summary['covered_faults'])}, mechanisms="
            f"{len(summary['covered_mechanisms'])}")
    else:
        for error in report["errors"]:
            print(f"regression coverage error: {error}", file=sys.stderr)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
