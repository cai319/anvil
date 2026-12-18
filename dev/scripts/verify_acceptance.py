#!/usr/bin/env python3
"""Deterministic acceptance baseline entry point (#411).

Runs the curated acceptance suites from
``dev/contracts/acceptance_baseline.json`` and prints a coverage checklist
(areas ①-㉓) plus the historical bug -> regression mapping (#443) with
per-check results and a summary. The suites never start a real CLI or touch
external network; API tests use the in-process ASGI client, process-exit tests
use a fake process manager, and CLI tests mock ``_call``.

Works from the main checkout and linked git worktrees:
- backend tests go through ``dev/scripts/test.sh`` (resolves venv/PYTHONPATH);
- contract commands use the checkout's ``dev/.venv`` or the main checkout's;
- frontend checks go through ``dev/scripts/frontend-check.sh`` (links the main
  checkout's node_modules when needed).

Usage:
    dev/scripts/verify-acceptance.sh
    dev/scripts/verify-acceptance.sh --list
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

SCRIPT = Path(__file__).resolve()
DEV = SCRIPT.parents[1]
ROOT = DEV.parent
MANIFEST = DEV / "contracts" / "acceptance_baseline.json"
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _python_bin() -> str:
    configured = os.environ.get("PYTHON")
    if configured:
        return configured
    local = DEV / ".venv" / "bin" / "python"
    if local.is_file() and os.access(local, os.X_OK):
        return str(local)
    try:
        common = subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse",
             "--path-format=absolute", "--git-common-dir"],
            text=True, stderr=subprocess.DEVNULL).strip()
        if common:
            candidate = Path(common).parent / "dev" / ".venv" / "bin" / "python"
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
    except (OSError, subprocess.SubprocessError):
        pass
    return shutil.which("python3") or sys.executable


def _junit_counts(xml_path: Path) -> dict[str, int]:
    counts = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    if not xml_path.is_file():
        return counts
    try:
        root = ET.parse(xml_path).getroot()
    except ET.ParseError:
        return counts
    suites = (root.findall("testsuite")
              if root.tag == "testsuites" else [root])
    for suite in suites:
        for key in counts:
            try:
                counts[key] += int(suite.attrib.get(key, 0) or 0)
            except ValueError:
                pass
    return counts


def _tail(text: str, lines: int = 80) -> str:
    parts = (text or "").strip().splitlines()
    return "\n".join(parts[-lines:])


def _summary_line(output: str) -> str:
    for line in reversed((output or "").splitlines()):
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


def _run_subprocess(cmd: list[str], *, cwd: Path | None = None,
                    env: dict | None = None
                    ) -> tuple[subprocess.CompletedProcess, str]:
    proc = subprocess.run(
        cmd, cwd=str(cwd or ROOT), env=env, capture_output=True, text=True)
    output = (proc.stdout or "") + (
        "\n" + proc.stderr if proc.stderr else "")
    return proc, output


def _run_pytest(targets: list[str], tmp_dir: Path) -> dict:
    xml_path = tmp_dir / f"junit-{uuid.uuid4().hex}.xml"
    cmd = [
        str(DEV / "scripts" / "test.sh"),
        "-q",
        f"--junitxml={xml_path}",
        *targets,
    ]
    proc, output = _run_subprocess(cmd)
    counts = _junit_counts(xml_path)
    passed = proc.returncode == 0
    return {
        "passed": passed,
        "counts": counts,
        "detail": _summary_line(proc.stdout or ""),
        "output": output,
    }


def _run_command(cmd: list[str], cwd: Path) -> dict:
    python_bin = _python_bin()
    env = os.environ.copy()
    path_prefix = f"{DEV / 'backend'}:{DEV / 'agentcli'}"
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = (
        f"{path_prefix}:{existing}" if existing else path_prefix)
    proc, output = _run_subprocess([python_bin, *cmd], cwd=cwd, env=env)
    return {
        "passed": proc.returncode == 0,
        "counts": None,
        "detail": _summary_line(proc.stdout or ""),
        "output": output,
    }


def _run_script(script: Path, args: list[str] | None = None) -> dict:
    proc, output = _run_subprocess([str(script), *(args or [])])
    clean = ANSI_RE.sub("", proc.stdout or "")
    match = re.search(r"Tests\s+(\d+)\s+passed", clean)
    frontend_tests = int(match.group(1)) if match else None
    detail = ""
    for line in clean.splitlines():
        if re.search(r"Tests\s+\d+\s+passed", line):
            detail = line.strip()
            break
    return {
        "passed": proc.returncode == 0,
        "counts": None,
        "frontend_tests": frontend_tests,
        "detail": detail or _summary_line(clean),
        "output": output,
    }


def _run_check(check: dict, tmp_dir: Path) -> dict:
    kind = check.get("kind")
    if kind == "pytest":
        return _run_pytest(list(check.get("targets") or []), tmp_dir)
    if kind == "command":
        cwd = check.get("cwd")
        base = ROOT / cwd if cwd else ROOT
        return _run_command(list(check.get("cmd") or []), base)
    if kind == "script":
        return _run_script(
            ROOT / str(check.get("script") or ""),
            [str(arg) for arg in check.get("args") or []])
    return {
        "passed": False,
        "counts": None,
        "detail": f"unknown check kind: {kind!r}",
        "output": "",
    }


def _circle(number: str) -> str:
    return {
        "1": "①", "2": "②", "3": "③", "4": "④", "5": "⑤", "6": "⑥",
        "7": "⑦", "8": "⑧", "9": "⑨", "10": "⑩", "11": "⑪", "12": "⑫",
        "13": "⑬", "14": "⑭", "15": "⑮", "16": "⑯", "17": "⑰",
        "18": "⑱", "19": "⑲", "20": "⑳", "21": "㉑",
        "22": "㉒", "23": "㉓", "24": "㉔", "25": "㉕", "26": "㉖",
        "27": "㉗", "28": "㉘", "29": "㉙", "30": "㉚",
    }.get(str(number), str(number))


def _print_check_result(check: dict, result: dict, indent: str = "  ") -> None:
    status = "PASS" if result["passed"] else "FAIL"
    label = check.get("label") or check.get("kind") or "check"
    bits: list[str] = []
    counts = result.get("counts")
    if counts:
        bits.append(f"{counts['tests']} tests")
        if counts["skipped"]:
            bits.append(f"{counts['skipped']} skipped")
        if counts["failures"] or counts["errors"]:
            bits.append(
                f"{counts['failures'] + counts['errors']} failed/error")
    elif result.get("frontend_tests") is not None:
        bits.append(f"{result['frontend_tests']} tests")
    if result.get("detail"):
        bits.append(result["detail"])
    suffix = f" ({'; '.join(bits)})" if bits else ""
    print(f"{indent}[{status}] {label}{suffix}")
    if not result["passed"]:
        if check.get("kind") == "pytest" and check.get("targets"):
            print(f"{indent}       targets: {' '.join(check['targets'])}")
        print(_indent_block(_tail(result.get("output") or ""), indent + "       "))


def _indent_block(text: str, prefix: str) -> str:
    return "\n".join(prefix + line for line in text.splitlines())


def _load_historical_map(manifest: dict) -> tuple[Path | None, dict | None]:
    ref = manifest.get("historical_regression_map")
    if not ref:
        return None, None
    path = Path(ref)
    if not path.is_absolute():
        path = DEV / path
    if not path.is_file():
        return path, None
    try:
        return path, json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return path, None


def _print_historical_map(manifest: dict) -> None:
    path, mapping = _load_historical_map(manifest)
    if path is None:
        return
    print("Historical regression map (#443)")
    try:
        shown = path.relative_to(ROOT)
    except ValueError:
        shown = path
    print(f"Manifest: {shown}")
    if mapping is None:
        print(f"  (missing or unreadable: {path})")
        print()
        return
    entries = mapping.get("entries", [])
    areas = sorted({str(entry.get("area") or "") for entry in entries})
    gap_filled = sum(
        1 for entry in entries if entry.get("status") == "gap-filled")
    print(
        f"Entries: {len(entries)} | Spec areas: {len(areas)} | "
        f"Gap-filled: {gap_filled}")
    for entry in entries:
        label = entry.get("id") or "?"
        area = entry.get("area") or "-"
        acceptance_area = _circle(entry.get("acceptance_area") or "-")
        checks = entry.get("verification") or []
        tags = []
        if entry.get("status"):
            tags.append(str(entry["status"]))
        suffix = f" [{', '.join(tags)}]" if tags else ""
        print(
            f"    - [{area}] {label}: "
            f"{entry.get('historical_fix', '')} -> "
            f"acceptance {acceptance_area} / {len(checks)} target(s){suffix}")
    perf = manifest.get("performance_baseline")
    if perf:
        print("Performance baseline prerequisites (#443)")
        print(f"    fixture: {perf.get('fixture_script')}")
        print(f"    results: {perf.get('results')}")
        print(f"    opt-in gate: {perf.get('opt_in_gate')}")
    print()


def print_checklist(manifest: dict) -> None:
    print(f"Acceptance baseline (#{manifest.get('ticket', 411)})")
    print(f"Manifest: {MANIFEST.relative_to(ROOT)}")
    print(f"Description: {manifest.get('description', '')}")
    print()
    for area in manifest.get("areas", []):
        title = area.get("title", "")
        print(f"{_circle(area['id'])} {title} — {area.get('summary', '')}")
        for criterion in area.get("criteria", []):
            print(f"    - {criterion}")
        checks = area.get("checks", [])
        if not checks:
            print("    (no checks)")
        for check in checks:
            label = check.get("label") or check.get("kind")
            if check.get("kind") == "pytest":
                print(f"    * {label}: {len(check.get('targets') or [])} targets")
            else:
                print(f"    * {label}")
        for note in area.get("notes", []):
            print(f"    note: {note}")
        print()
    _print_historical_map(manifest)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the deterministic acceptance baseline (#411).")
    parser.add_argument(
        "--list", action="store_true",
        help="print the coverage checklist without running checks")
    args = parser.parse_args(argv)

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    print_checklist(manifest)
    if args.list:
        return 0

    areas = manifest.get("areas", [])
    total_checks = 0
    passed_checks = 0
    failed_checks = 0
    backend_tests = 0
    frontend_tests = 0
    areas_passed = 0
    failures: list[str] = []

    with tempfile.TemporaryDirectory(prefix="anvil-acceptance-") as tmp:
        tmp_dir = Path(tmp)
        for index, area in enumerate(areas, start=1):
            area_label = f"{_circle(area['id'])} {area.get('title', '')}"
            print(f"=== [{index}/{len(areas)}] {area_label} ===")
            area_ok = True
            for check in area.get("checks", []):
                total_checks += 1
                result = _run_check(check, tmp_dir)
                if check.get("kind") == "pytest":
                    counts = result.get("counts") or {}
                    backend_tests += int(counts.get("tests") or 0)
                if result.get("frontend_tests") is not None:
                    frontend_tests += int(result["frontend_tests"])
                if result["passed"]:
                    passed_checks += 1
                else:
                    failed_checks += 1
                    area_ok = False
                    failures.append(
                        f"{area_label}: {check.get('label')}")
                _print_check_result(check, result, indent="  ")
            if area_ok:
                areas_passed += 1
            print()

    print("=== Summary ===")
    print(
        f"Areas: {areas_passed}/{len(areas)} passed | "
        f"Checks: {passed_checks}/{total_checks} passed | "
        f"Backend tests: {backend_tests} | "
        f"Frontend tests: {frontend_tests}")
    if failures:
        print("Failures:")
        for item in failures:
            print(f"  - {item}")
        return 1
    print("All deterministic acceptance checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
