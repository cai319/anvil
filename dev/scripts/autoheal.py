#!/usr/bin/env python3
"""Run or preview the scheduler auto-heal pass for stale recovery state.

Usage (from ``dev/``)::

    python scripts/autoheal.py --db ../data/anvil.db --dry-run
    python scripts/autoheal.py --db ../data/anvil.db --apply

``--db`` defaults to ``ANVIL_SQLITE_PATH``, else ``ANVIL_DATA_DIR/anvil.db``.
Dry-run prints stale provider escalation cards, provider-failed steps eligible
for automatic requeue, and idle step-less runs that would be reaped.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from anvil import config  # noqa: E402
from anvil.db import connect  # noqa: E402
from anvil.services import autoheal  # noqa: E402


def _default_db_path() -> str:
    sqlite_env = os.environ.get("ANVIL_SQLITE_PATH")
    if sqlite_env:
        return sqlite_env
    data_dir = os.environ.get("ANVIL_DATA_DIR")
    if data_dir:
        return str(Path(data_dir).expanduser() / "anvil.db")
    return str(config.SQLITE_PATH)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run/preview stale recovery auto-heal")
    parser.add_argument("--db", default=None, help="SQLite path")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true",
                      help="apply auto-heal actions (default is dry-run)")
    mode.add_argument("--dry-run", action="store_true",
                      help="preview candidates only (default)")
    parser.add_argument("--limit", type=int, default=None,
                        help="cap actions in this run")
    parser.add_argument("--json", action="store_true",
                        help="print the report as JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    db_path = Path(args.db or _default_db_path())
    if str(db_path) != ":memory:" and not db_path.exists():
        print(f"database not found: {db_path}", file=sys.stderr)
        return 2
    try:
        conn = connect(str(db_path))
    except Exception as exc:  # noqa: BLE001
        print(f"cannot open database {db_path}: {exc}", file=sys.stderr)
        return 2
    try:
        report = autoheal.run(
            conn, dry_run=not args.apply, limit=args.limit)
        if args.apply:
            conn.commit()
    finally:
        conn.close()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    mode = "apply" if args.apply else "dry-run"
    print(
        f"autoheal ({mode}): actions={report['actions']} "
        f"daily={report['daily_used']}/{report['daily_limit']}")
    for item in report["stale_cards"]["candidates"]:
        print(f"- stale card {item['todo_id']} task={item['task_id']} "
              f"runtime={item['runtime_id']} reason={item['reason']}")
    for item in report["provider_steps"]["candidates"]:
        print(f"- provider step {item['workflow_id']}:{item['step_id']} "
              f"task={item['task_id']} role={item['role_slug']} "
              f"class={item['failure_reason']}")
    for item in report["idle_runs"]["candidates"]:
        print(f"- idle run {item['run_id']} task={item['task_id']} "
              f"role={item['role_slug']} reason={item['reason']} "
              f"suspends={item['idle_suspend_count']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
