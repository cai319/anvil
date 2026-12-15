#!/usr/bin/env python3
"""Backfill missing ``l1_gate`` rework escalation HumanTodos.

Older builds could record a failed step with
``failure_reason='rework_escalated'`` without materialising the escalation
HumanTodo (shadow-only). This tool lists such steps (dry-run, default) and,
with ``--apply``, repairs them idempotently through
``rework_closure.record_step_escalation`` keyed by ``(workflow_id, step_id)``.
It never writes ``hitl.rework_escalation_shadow`` rows.

Usage (from ``dev/``)::

    python scripts/backfill_rework_escalations.py --db ../data/anvil.db
    python scripts/backfill_rework_escalations.py --db ../data/anvil.db --apply

``--db`` defaults to ``ANVIL_SQLITE_PATH``, else ``ANVIL_DATA_DIR/anvil.db``.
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
from anvil.services import rework_closure  # noqa: E402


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
        description="Backfill missing rework escalation l1_gate HumanTodos")
    parser.add_argument(
        "--db", default=None,
        help="SQLite path (default: ANVIL_SQLITE_PATH / ANVIL_DATA_DIR)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true",
                      help="apply repairs (default is dry-run)")
    mode.add_argument("--dry-run", action="store_true",
                      help="list candidates only (default)")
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
    except Exception as exc:  # noqa: BLE001 - surface the open error verbatim
        print(f"cannot open database {db_path}: {exc}", file=sys.stderr)
        return 2
    try:
        report = rework_closure.backfill_step_escalations(
            conn, apply=bool(args.apply))
        if args.apply:
            conn.commit()
    finally:
        conn.close()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        mode = "apply" if not report["dry_run"] else "dry-run"
        print(
            f"rework escalation backfill ({mode}): "
            f"{len(report['candidates'])} candidate(s), "
            f"applied {report['applied']}")
        for item in report["candidates"]:
            print(
                f"- {item['workflow_id']}:{item['step_id']} "
                f"task={item['task_id'] or '-'} role={item['role_slug']} "
                f"rework_count={item['rework_count']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
