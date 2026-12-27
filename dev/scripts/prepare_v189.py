#!/usr/bin/env python3
"""Check an Anvil v5 database, optionally preparing a private, offline copy."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import time

if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(root / "backend"), str(root)]

from scripts.v189_tasks import inspect_tasks
from anvil.services.template_upgrade_189 import inspect_template_pins, prepare_templates


class PreparationError(RuntimeError):
    pass


def _check(conn: sqlite3.Connection) -> None:
    row = conn.execute("SELECT value FROM settings WHERE key='schema.version'").fetchone()
    if not row or str(row[0]) != "5":
        raise PreparationError("Expected schema 5. Convert v4 offline first.")
    if conn.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
        raise PreparationError("Database integrity check failed")
    if conn.execute("PRAGMA foreign_key_check").fetchone():
        raise PreparationError("Foreign key check failed")


def _protected_counts(conn: sqlite3.Connection) -> dict[str, int]:
    return {
        table: conn.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
        for table in ("tasks", "workflows", "workflow_steps", "runs", "task_reviewers",
                      "workflow_slices", "events", "run_deliveries")
    }


def _prepare(conn: sqlite3.Connection, *, apply: bool) -> dict:
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
    _check(conn)
    counts = _protected_counts(conn)
    tasks = inspect_tasks(conn, apply=apply)
    templates = prepare_templates(conn, apply=apply)
    pin_risks = inspect_template_pins(conn)
    if apply:
        if not conn.in_transaction or _protected_counts(conn) != counts:
            raise PreparationError("Unexpected transaction or history change")
        _check(conn)
        conn.commit()
    # Consumers form one extra group. Count each template once across
    # its draft, current publication and explicitly selectable history.
    reviews = tasks["review_count"] + bool(pin_risks) + sum(
        t["status"] == "review" or t["published_review"] or bool(t.get("historical_risks"))
        for t in templates)
    return {"mode": "staged" if apply else "read-only", "schema": 5,
            "review_groups": reviews, "template_pin_risks": pin_risks,
            "counts": counts, "tasks": tasks, "templates": templates}


def prepare(source: Path, stage: Path | None = None) -> dict:
    """Never write to the source or replace an existing output."""
    uri = source.resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as src:
        src.execute("PRAGMA query_only=ON")
        if stage is None:
            return _prepare(src, apply=False)
        stage.mkdir(mode=0o700)
        partial = stage / "incomplete.db"
        partial.touch(mode=0o600, exist_ok=False)
        deadline = time.monotonic() + 300

        def progress(status: int, remaining: int, total: int) -> None:
            if remaining and time.monotonic() >= deadline:
                raise PreparationError("Backup timed out. Stop writers and retry.")

        with closing(sqlite3.connect(partial)) as dst:
            src.backup(dst, pages=512, progress=progress)
            # Keep one self-contained output even if the live database uses WAL.
            dst.execute("PRAGMA journal_mode=DELETE")
            result = _prepare(dst, apply=True)
        report = stage / "report.json"
        report.touch(mode=0o600, exist_ok=False)
        report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        partial.rename(stage / "candidate.db")
        return result


def _summary(report: dict) -> dict:
    """Allow only counters and fixed labels, including for detached sources."""
    tasks = report["tasks"]
    templates = report["templates"]

    def counts(key: str) -> Counter:
        total = Counter()
        for template in templates:
            total.update(template.get(key, {}))
        return total

    return {
        **{key: report[key] for key in ("schema", "mode", "counts", "review_groups")},
        **{key: tasks[key] for key in ("tables", "repairable_count", "repaired_count")},
        "template_pin_risks": report["template_pin_risks"],
        "reconciliation": tasks["reconciliation"],
        "missing_tasks": len(tasks["missing_task_ids"]),
        "detached_tables": len(tasks["unowned_sources"]),
        "unowned_workflows": len(tasks["unowned_workflows"]),
        "template_status": Counter(t["status"] for t in templates),
        "template_risks": Counter(reason for t in templates
                                  if t["status"] == "review" for reason in t["reasons"]),
        "published_template_risks": Counter(
            reason for t in templates for reason in t["published_reasons"]),
        "historical_template_risks": counts("historical_risks"),
        "template_preview": counts("preview"),
        "published_rule_counts": counts("published_counts"),
        "draft_rule_counts": counts("draft_counts"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--stage", type=Path, help="new private directory, never the live data directory")
    parser.add_argument("--summary-only", action="store_true",
                        help="print counts without identifiers, keep the staged report private")
    args = parser.parse_args()
    try:
        result = prepare(args.source, args.stage)
    except (PreparationError, OSError, sqlite3.Error) as exc:
        print(f"Preparation failed ({type(exc).__name__}). Source unchanged. "
              "Do not use incomplete output.", file=sys.stderr)
        return 1
    print(json.dumps(_summary(result) if args.summary_only else result, indent=2))
    return 2 if result["review_groups"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
