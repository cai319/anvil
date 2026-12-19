"""Planning-time contract validation observability (#500).

Records durable pass/fail observations so the planning gate can report:

* draft / approval / creation evidence-contract validation failure rate;
* Split Plan contract validation failure rate;

alongside the runtime fallback trigger rate/source distribution in
``remediation_read_model.fallback_metrics``.
"""
from __future__ import annotations

import sqlite3
from collections import Counter

from ..util import jloads, now_iso

ACTION_CONTRACT_VALIDATION = "planning.contract_validation"
ACTION_SPLIT_PLAN_VALIDATION = "planning.split_plan_contract_validation"


def _record(conn: sqlite3.Connection, *, action: str, task_id: str | None,
            payload: dict, now: str | None = None) -> None:
    try:
        from . import ledger

        ledger.emit_audit(
            conn, role_slug=None, task_id=task_id, action=action,
            payload=payload, now=now or now_iso())
    except Exception:  # noqa: BLE001 — metrics must never block validation
        pass


def record_contract_validation(
    conn: sqlite3.Connection, *, task_id: str | None,
    source: str | None, failed: bool,
    error_codes: list[str] | None = None, now: str | None = None,
) -> None:
    """Record one draft/approval/creation contract validation attempt."""
    _record(
        conn, action=ACTION_CONTRACT_VALIDATION, task_id=task_id,
        payload={
            "outcome": "failed" if failed else "passed",
            "source": str(source or "workflow_draft"),
            "error_codes": list(error_codes or []),
        }, now=now)


def record_split_plan_validation(
    conn: sqlite3.Connection, *, task_id: str | None,
    workflow_id: str | None = None, loop_step_id: str | None = None,
    failed: bool, contract_failed: bool,
    error_codes: list[str] | None = None, now: str | None = None,
) -> None:
    """Record one Split Plan validation attempt (with contract failure flag)."""
    _record(
        conn, action=ACTION_SPLIT_PLAN_VALIDATION, task_id=task_id,
        payload={
            "outcome": "failed" if failed else "passed",
            "contract_failed": bool(contract_failed),
            "workflow_id": workflow_id,
            "loop_step_id": loop_step_id,
            "error_codes": list(error_codes or []),
        }, now=now)


def _rate(numerator: int, denominator: int) -> float:
    return round(float(numerator) / float(denominator), 4) if denominator else 0.0


def _rows(conn: sqlite3.Connection, action: str,
          task_id: str | None) -> list[dict]:
    try:
        rows = conn.execute(
            "SELECT task_id, payload_json FROM audit WHERE action=? ORDER BY id",
            (action,)).fetchall()
    except sqlite3.OperationalError:
        return []
    out: list[dict] = []
    for row in rows:
        if task_id and str(row["task_id"] or "") != str(task_id):
            continue
        payload = jloads(row["payload_json"], {})
        out.append(payload if isinstance(payload, dict) else {})
    return out


def summary(conn: sqlite3.Connection, *,
            task_id: str | None = None) -> dict:
    """Aggregate planning-time contract validation failure rates."""
    validations = _rows(conn, ACTION_CONTRACT_VALIDATION, task_id)
    by_source_total: Counter = Counter()
    by_source_failed: Counter = Counter()
    failed_codes: Counter = Counter()
    for item in validations:
        source = str(item.get("source") or "unknown")
        by_source_total[source] += 1
        if str(item.get("outcome") or "") == "failed":
            by_source_failed[source] += 1
            for code in item.get("error_codes") or []:
                failed_codes[str(code)] += 1
    validation_total = len(validations)
    validation_failed = sum(by_source_failed.values())

    plans = _rows(conn, ACTION_SPLIT_PLAN_VALIDATION, task_id)
    plan_failed = sum(
        1 for item in plans if str(item.get("outcome") or "") == "failed")
    plan_contract_failed = sum(
        1 for item in plans if bool(item.get("contract_failed")))
    for item in plans:
        if bool(item.get("contract_failed")):
            for code in item.get("error_codes") or []:
                failed_codes[str(code)] += 1
    plan_total = len(plans)
    return {
        "contract_validation": {
            "total": validation_total,
            "failed": validation_failed,
            "failure_rate": _rate(validation_failed, validation_total),
            "by_source": {
                source: {
                    "total": by_source_total[source],
                    "failed": by_source_failed.get(source, 0),
                    "failure_rate": _rate(
                        by_source_failed.get(source, 0), by_source_total[source]),
                }
                for source in sorted(by_source_total)
            },
        },
        "split_plan_contract": {
            "total": plan_total,
            "failed": plan_failed,
            "contract_failed": plan_contract_failed,
            "failure_rate": _rate(plan_failed, plan_total),
            "contract_failure_rate": _rate(plan_contract_failed, plan_total),
        },
        "error_codes": dict(failed_codes),
        # Flat aliases for dashboards/alerts.
        "contract_validation_total": validation_total,
        "contract_validation_failed": validation_failed,
        "contract_validation_failure_rate": _rate(
            validation_failed, validation_total),
        "split_plan_total": plan_total,
        "split_plan_failed": plan_failed,
        "split_plan_contract_failed": plan_contract_failed,
        "split_plan_failure_rate": _rate(plan_failed, plan_total),
        "split_plan_contract_failure_rate": _rate(
            plan_contract_failed, plan_total),
    }


__all__ = [
    "ACTION_CONTRACT_VALIDATION", "ACTION_SPLIT_PLAN_VALIDATION",
    "record_contract_validation", "record_split_plan_validation", "summary",
]
