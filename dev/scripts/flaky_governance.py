#!/usr/bin/env python3
"""#492: flaky test quarantine governance and pytest marker application.

``dev/contracts/flaky_tests.json`` is the auditable quarantine register. Each
entry must name the test node id, owner, tracking issue, reason, reproduction
command, observation count and an expiry (``fix_by``). CI runs ``--check`` to
reject expired, stale, unowned, over-budget or dangling entries.

At pytest collection time ``load_entries_for_pytest`` + ``apply_quarantine``
mark matching items with non-strict ``xfail`` so a quarantined test is visible
but does not fail the suite while its fix is in flight. The default manifest is
empty, so normal runs are unaffected.

Usage::

    python dev/scripts/flaky_governance.py --check
    python dev/scripts/flaky_governance.py --check --today 2026-12-18
    python dev/scripts/flaky_governance.py --json
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from datetime import date
from pathlib import Path

DEV_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = DEV_ROOT / "contracts" / "flaky_tests.json"

_ISSUE_RE = re.compile(r"^(#\d+|https?://\S+/issues/\d+)$")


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


def _parse_date(value: object) -> date | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if len(text) >= 10:
        text = text[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _validate_target(nodeid: str, dev_root: Path) -> list[str]:
    if not isinstance(nodeid, str) or "::" not in nodeid:
        return [f"nodeid must be path::test_function: {nodeid!r}"]
    parts = nodeid.split("::")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return [f"invalid nodeid: {nodeid!r}"]
    path = dev_root / parts[0]
    if not path.is_file():
        return [f"missing test target file: {nodeid}"]
    if parts[1] not in _function_names(path):
        return [
            f"missing test function: {nodeid} "
            f"(parametrized tests are not quarantinable by id)"]
    return []


def validate_manifest(manifest: dict, *, today: str | date | None = None,
                      dev_root: Path = DEV_ROOT) -> list[str]:
    errors: list[str] = []
    if not isinstance(manifest, dict):
        return ["manifest must be a JSON object"]
    if manifest.get("version") != 1:
        errors.append("manifest version must be 1")
    if manifest.get("ticket") != 492:
        errors.append("manifest ticket must be 492")
    policy = manifest.get("policy")
    if not isinstance(policy, dict):
        return errors + ["manifest policy must be an object"]
    if not isinstance(policy.get("max_active"), int) or policy["max_active"] < 0:
        errors.append("policy.max_active must be a non-negative int")
    if not isinstance(policy.get("max_age_days"), int) or policy["max_age_days"] < 0:
        errors.append("policy.max_age_days must be a non-negative int")
    entries = manifest.get("quarantined")
    if not isinstance(entries, list):
        return errors + ["manifest quarantined must be a list"]
    reference = today if isinstance(today, date) else _parse_date(
        today or date.today().isoformat())
    if reference is None:
        return errors + [f"invalid --today date: {today!r}"]
    if isinstance(policy.get("max_active"), int) and (
            len(entries) > policy["max_active"]):
        errors.append(
            f"quarantined count {len(entries)} exceeds max_active "
            f"{policy['max_active']}")
    seen: set[str] = set()
    for index, entry in enumerate(entries):
        where = f"quarantined[{index}]"
        if not isinstance(entry, dict):
            errors.append(f"{where} must be an object")
            continue
        nodeid = entry.get("nodeid")
        errors.extend(_validate_target(nodeid, dev_root))
        if nodeid in seen:
            errors.append(f"{where}: duplicate nodeid {nodeid}")
        seen.add(nodeid)
        if policy.get("require_owner", True) and not str(
                entry.get("owner") or "").strip():
            errors.append(f"{where}: owner is required")
        if not str(entry.get("reason") or "").strip():
            errors.append(f"{where}: reason is required")
        if policy.get("require_issue", True):
            issue = str(entry.get("issue") or "").strip()
            if not issue:
                errors.append(f"{where}: issue is required")
            elif not _ISSUE_RE.match(issue):
                errors.append(
                    f"{where}: issue must be #<n> or an issue URL, got {issue!r}")
        if policy.get("require_repro_command", True) and not str(
                entry.get("repro_command") or "").strip():
            errors.append(f"{where}: repro_command is required")
        if policy.get("require_fix_by", True) and not str(
                entry.get("fix_by") or "").strip():
            errors.append(f"{where}: fix_by is required")
        runs = entry.get("runs_observed")
        if not isinstance(runs, int) or runs < 1:
            errors.append(f"{where}: runs_observed must be an int >= 1")
        quarantined_at = _parse_date(entry.get("quarantined_at"))
        if quarantined_at is None:
            errors.append(f"{where}: quarantined_at must be YYYY-MM-DD")
        fix_by = _parse_date(entry.get("fix_by"))
        if entry.get("fix_by") and fix_by is None:
            errors.append(f"{where}: fix_by must be YYYY-MM-DD")
        if quarantined_at and fix_by:
            if fix_by < quarantined_at:
                errors.append(f"{where}: fix_by predates quarantined_at")
            if reference > fix_by:
                errors.append(
                    f"{where}: quarantine expired on {fix_by.isoformat()}")
            age = (reference - quarantined_at).days
            max_age = int(policy.get("max_age_days") or 0)
            if max_age and age > max_age:
                errors.append(
                    f"{where}: quarantine older than {max_age} days "
                    f"({age} days)")
    return errors


def load_entries_for_pytest() -> list[dict]:
    path = os.environ.get("ANVIL_FLAKY_MANIFEST")
    try:
        manifest = load_manifest(path)
    except (OSError, json.JSONDecodeError):
        return []
    entries = manifest.get("quarantined")
    if not isinstance(entries, list):
        return []
    return [entry for entry in entries
            if isinstance(entry, dict) and entry.get("nodeid")]


def apply_quarantine(items, entries: list[dict]) -> int:
    """Attach non-strict xfail markers to items matching quarantined nodeids."""
    if not entries:
        return 0
    import pytest

    by_nodeid = {
        str(entry["nodeid"]): str(entry.get("reason") or "quarantined flaky test")
        for entry in entries
    }
    marked = 0
    for item in items:
        reason = by_nodeid.get(str(getattr(item, "nodeid", "")))
        if reason is None:
            continue
        item.add_marker(pytest.mark.xfail(
            reason=f"quarantined: {reason}", strict=False))
        marked += 1
    return marked


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check flaky quarantine governance (#492).")
    parser.add_argument("--manifest", type=Path, default=MANIFEST_PATH)
    parser.add_argument("--today", default=None,
                        help="reference date YYYY-MM-DD for expiry checks")
    parser.add_argument("--check", action="store_true",
                        help="validate the quarantine register (default)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    try:
        manifest = load_manifest(args.manifest)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"flaky governance: cannot read manifest: {exc}", file=sys.stderr)
        return 2
    errors = validate_manifest(manifest, today=args.today)
    active = len(manifest.get("quarantined") or []) \
        if isinstance(manifest.get("quarantined"), list) else 0
    payload = {
        "ok": not errors,
        "errors": errors,
        "active": active,
        "policy": manifest.get("policy") or {},
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    elif errors:
        for error in errors:
            print(f"flaky governance error: {error}", file=sys.stderr)
    else:
        print(
            f"flaky governance ok: {active} active quarantined test(s), "
            f"max_active={payload['policy'].get('max_active')}")
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
