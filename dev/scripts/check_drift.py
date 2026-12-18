#!/usr/bin/env python3
"""#492: drift-check runner for contract/schema/vocab/SSE/CLI/canonical/...

Reads ``dev/contracts/drift_checks.json`` and runs each category's checks:

* ``pytest`` checks run through ``dev/scripts/test.sh`` with ``ANVIL_BIN``
  resolved to the checkout's CLI when available (so the CLI contract is not
  silently skipped);
* ``command`` checks run the checkout's Python with ``dev/`` as the working
  directory.

Usage (from repo root or dev/)::

    python dev/scripts/check_drift.py
    python dev/scripts/check_drift.py --category sse --category cli
    python dev/scripts/check_drift.py --validate-only
    python dev/scripts/check_drift.py --list
    python dev/scripts/check_drift.py --json
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

DEV_ROOT = Path(__file__).resolve().parents[1]
ROOT = DEV_ROOT.parent
MANIFEST_PATH = DEV_ROOT / "contracts" / "drift_checks.json"

REQUIRED_CATEGORIES: tuple[str, ...] = (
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


def load_manifest(path: Path | str | None = None) -> dict:
    target = Path(path) if path else MANIFEST_PATH
    return json.loads(target.read_text(encoding="utf-8"))


def _function_names(path: Path) -> frozenset[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return frozenset()
    return frozenset(
        node.name for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    )


def _validate_test_target(target: str, dev_root: Path) -> list[str]:
    parts = str(target).split("::")
    if len(parts) > 2 or not parts[0]:
        return [f"invalid pytest target: {target}"]
    path = dev_root / parts[0]
    if not path.is_file():
        return [f"missing test target file: {target}"]
    if len(parts) == 2 and parts[1] not in _function_names(path):
        return [f"missing test function: {target}"]
    return []


def _validate_command(check: dict, dev_root: Path) -> list[str]:
    cmd = check.get("cmd")
    if not isinstance(cmd, list) or not cmd:
        return ["command check requires a non-empty cmd list"]
    cwd = check.get("cwd") or "."
    base = dev_root.parent / cwd if cwd not in (".", "dev") else dev_root
    errors: list[str] = []
    first = str(cmd[0])
    if first.endswith(".py"):
        candidate = (base / first).resolve()
        if not candidate.is_file():
            errors.append(f"missing command script: {first}")
    elif first == "-m" and len(cmd) > 1:
        module = str(cmd[1]).replace(".", "/")
        candidate = base / f"{module}.py"
        package = base / module / "__init__.py"
        if not candidate.is_file() and not package.is_file():
            errors.append(f"missing command module: {cmd[1]}")
    return errors


def validate_manifest(manifest: dict, *,
                      dev_root: Path = DEV_ROOT) -> list[str]:
    errors: list[str] = []
    if not isinstance(manifest, dict):
        return ["manifest must be a JSON object"]
    if manifest.get("version") != 1:
        errors.append("manifest version must be 1")
    if manifest.get("ticket") != 492:
        errors.append("manifest ticket must be 492")
    categories = manifest.get("categories")
    if not isinstance(categories, dict):
        return errors + ["manifest categories must be an object"]
    required = manifest.get("required_categories") or list(REQUIRED_CATEGORIES)
    missing = [name for name in REQUIRED_CATEGORIES if name not in categories]
    if missing:
        errors.append(
            "missing required categories: " + ", ".join(missing))
    missing_declared = [name for name in required if name not in categories]
    if missing_declared:
        errors.append(
            "required_categories not present in categories: "
            + ", ".join(missing_declared))
    for name, spec in categories.items():
        if not isinstance(spec, dict):
            errors.append(f"{name}: category must be an object")
            continue
        checks = spec.get("checks")
        if not isinstance(checks, list) or not checks:
            errors.append(f"{name}: category must declare at least one check")
            continue
        for index, check in enumerate(checks):
            where = f"{name}[{index}]"
            kind = check.get("kind")
            if kind == "pytest":
                targets = check.get("targets")
                if not isinstance(targets, list) or not targets:
                    errors.append(f"{where}: pytest check requires targets")
                    continue
                for target in targets:
                    errors.extend(_validate_test_target(target, dev_root))
            elif kind == "command":
                errors.extend(_validate_command(check, dev_root))
            else:
                errors.append(f"{where}: unknown check kind {kind!r}")
    return errors


def resolve_python() -> str:
    configured = os.environ.get("PYTHON")
    if configured:
        return configured
    for candidate in (
            DEV_ROOT / ".venv" / "bin" / "python",
            ROOT / "dev" / ".venv" / "bin" / "python"):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return shutil.which("python3") or sys.executable


def resolve_anvil_bin() -> str | None:
    configured = os.environ.get("ANVIL_BIN")
    if configured:
        return configured
    for candidate in (
            DEV_ROOT / ".venv" / "bin" / "anvil",
            ROOT / "dev" / ".venv" / "bin" / "anvil"):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return shutil.which("anvil")


def _python_env(*, include_anvil: bool) -> dict[str, str]:
    env = os.environ.copy()
    pythonpath = f"{DEV_ROOT / 'backend'}:{DEV_ROOT / 'agentcli'}"
    if env.get("PYTHONPATH"):
        pythonpath += ":" + env["PYTHONPATH"]
    env["PYTHONPATH"] = pythonpath
    if include_anvil:
        anvil_bin = resolve_anvil_bin()
        if anvil_bin:
            env.setdefault("ANVIL_BIN", anvil_bin)
    return env


def run_check(check: dict, *, dev_root: Path = DEV_ROOT,
              python_bin: str | None = None) -> dict:
    python_bin = python_bin or resolve_python()
    kind = check.get("kind")
    if kind == "pytest":
        cmd = [
            str(dev_root / "scripts" / "test.sh"), "-q",
            *[str(target) for target in check.get("targets") or []],
        ]
        env = _python_env(include_anvil=True)
        cwd = dev_root
    elif kind == "command":
        cwd = check.get("cwd") or "."
        base = ROOT / cwd if cwd not in (".", "dev") else DEV_ROOT
        raw = [str(part) for part in check.get("cmd") or []]
        if raw and raw[0].endswith(".py"):
            raw[0] = str((base / raw[0]).resolve())
        cmd = [python_bin, *raw]
        env = _python_env(include_anvil=False)
        cwd = base
    else:
        return {"passed": False, "detail": f"unknown kind {kind!r}",
                "output": ""}
    proc = subprocess.run(
        cmd, cwd=str(cwd), env=env, capture_output=True, text=True)
    output = (proc.stdout or "") + (
        "\n" + proc.stderr if proc.stderr else "")
    lines = [line for line in output.splitlines() if line.strip()]
    detail = lines[-1] if lines else f"exit {proc.returncode}"
    return {
        "passed": proc.returncode == 0,
        "detail": detail,
        "output": output,
        "returncode": proc.returncode,
    }


def run_manifest(manifest: dict, *, categories: list[str] | None = None,
                 dev_root: Path = DEV_ROOT,
                 python_bin: str | None = None,
                 runner=None, fail_fast: bool = False) -> dict:
    runner = runner or run_check
    all_categories = manifest.get("categories") or {}
    selected = list(categories) if categories else list(all_categories)
    results: list[dict] = []
    passed = failed = 0
    for category in selected:
        spec = all_categories.get(category)
        if spec is None:
            results.append({
                "category": category, "label": "", "passed": False,
                "detail": f"unknown category: {category}", "output": "",
            })
            failed += 1
            if fail_fast:
                break
            continue
        for index, check in enumerate(spec.get("checks") or []):
            result = runner(check, dev_root=dev_root, python_bin=python_bin)
            passed_flag = bool(result.get("passed"))
            entry = {
                "category": category,
                "index": index,
                "kind": check.get("kind"),
                "label": check.get("label") or ", ".join(
                    [*[str(t) for t in check.get("targets") or []],
                     *[str(c) for c in check.get("cmd") or []]]),
                "passed": passed_flag,
                "detail": result.get("detail") or "",
                "output": result.get("output") or "",
            }
            results.append(entry)
            if passed_flag:
                passed += 1
            else:
                failed += 1
            if fail_fast and not passed_flag:
                break
        if fail_fast and failed:
            break
    return {
        "ok": failed == 0,
        "total": len(results),
        "passed": passed,
        "failed": failed,
        "results": results,
    }


def print_summary(report: dict) -> None:
    for entry in report["results"]:
        status = "PASS" if entry["passed"] else "FAIL"
        label = entry.get("label") or entry.get("kind") or ""
        print(
            f"[{status}] {entry['category']}: {label}"
            f" ({entry.get('detail') or ''})")
    print(
        f"drift summary: {report['passed']}/{report['total']} passed, "
        f"{report['failed']} failed")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the #492 drift-check manifest.")
    parser.add_argument("--manifest", type=Path, default=MANIFEST_PATH)
    parser.add_argument("--category", action="append", default=[],
                        help="run only this category (repeatable)")
    parser.add_argument("--list", action="store_true",
                        help="print categories/checks without running")
    parser.add_argument("--validate-only", action="store_true",
                        help="validate manifest targets/commands only")
    parser.add_argument("--json", action="store_true",
                        help="print machine-readable JSON report")
    parser.add_argument("--fail-fast", action="store_true")
    args = parser.parse_args(argv)

    manifest = load_manifest(args.manifest)
    errors = validate_manifest(manifest)
    if errors:
        for error in errors:
            print(f"drift manifest error: {error}", file=sys.stderr)
        return 2
    if args.validate_only:
        if args.json:
            print(json.dumps({"ok": True, "errors": []}))
        else:
            print(f"drift manifest ok: {args.manifest}")
        return 0
    if args.list:
        if args.json:
            print(json.dumps(manifest, ensure_ascii=False, indent=2))
            return 0
        for name, spec in manifest["categories"].items():
            print(f"{name}: {spec.get('description', '')}")
            for check in spec.get("checks") or []:
                target = check.get("targets") or check.get("cmd") or []
                print(f"  - {check['kind']}: {' '.join(map(str, target))}")
        return 0

    report = run_manifest(
        manifest,
        categories=args.category or None,
        fail_fast=args.fail_fast)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print_summary(report)
    for entry in report["results"]:
        if not entry["passed"] and not args.json:
            print(f"--- {entry['category']} output ---")
            print("\n".join((entry.get("output") or "").splitlines()[-40:]))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
