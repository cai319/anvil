"""Offline operator review for lost shell/monitor completion receipts.

Inspection opens an existing file read-only. Applying an explicit review
never starts a run, approves evidence or retries the step.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from anvil.services import canonical_steps, ledger, run_delivery  # noqa: E402
from anvil.util import ConflictError  # noqa: E402


def review(database: Path, workflow_id: str, step_id: str, run_id: str, *,
           confirm: str | None = None, evidence: str | None = None) -> dict:
    mode = "rw" if confirm else "ro"
    uri = database.resolve(strict=True).as_uri()
    conn = sqlite3.connect(f"{uri}?mode={mode}", uri=True, timeout=1)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("BEGIN IMMEDIATE" if confirm else "BEGIN")
        step = canonical_steps.get_step_row(conn, workflow_id, step_id)
        run = conn.execute(
            "SELECT r.task_id, r.ended_at, w.execution_no FROM runs r "
            "JOIN workflows w ON w.id=? AND w.task_id=r.task_id "
            "WHERE r.id=? AND r.workflow_id=w.id AND r.step_id=? "
            "AND r.status IN ('failed','abandoned','completed')",
            (workflow_id, run_id, step_id)).fetchone()
        if (not step or step.get("status") != "failed" or step.get("run_id") != run_id
                or not run or run_delivery.active_for_run(conn, run_id)
                or conn.execute("SELECT 1 FROM leases WHERE resource_type='step' "
                                "AND resource_key=? AND status='active'",
                                (f"{workflow_id}:{step_id}",)).fetchone()):
            raise ConflictError("expected the same stopped run and failed step without active delivery or lease")
        markers = conn.execute(
            "SELECT reader,job FROM run_cleanup_pending WHERE run_id=? ORDER BY reader,job",
            (run_id,)).fetchall()
        if not markers:
            raise ConflictError("no outstanding cleanup evidence")
        facts = [workflow_id, step_id, run_id, tuple(run), step.get("updated_at"),
                 [tuple(row) for row in markers]]
        token = hashlib.sha256(json.dumps(facts).encode()).hexdigest()
        summary = dict(workflow_id=workflow_id, step_id=step_id, run_id=run_id,
                       outstanding=len(markers), review_token=token)
        if not confirm:
            return summary
        if confirm != token or not (evidence or "").strip() or len(evidence) > 512:
            raise ConflictError("review changed or missing evidence reference")
        conn.execute("DELETE FROM run_cleanup_pending WHERE run_id=?", (run_id,))
        ledger.emit_audit(conn, role_slug="human", task_id=run["task_id"],
                          action="step_cleanup_verified",
                          payload={**summary, "evidence": evidence.strip()})
        conn.commit()
        return {**summary, "cleared": len(markers)}
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--workflow", required=True)
    parser.add_argument("--step", required=True)
    parser.add_argument("--run", required=True)
    parser.add_argument("--confirm-stopped", metavar="REVIEW_TOKEN",
                        help="Only after stopping the service and verifying all old writers are gone")
    parser.add_argument("--evidence", help="Operator ticket or evidence reference without secrets")
    args = parser.parse_args()
    if (args.confirm_stopped is None) != (args.evidence is None):
        parser.error("confirmation and evidence must be supplied together")
    try:
        result = review(args.db, args.workflow, args.step, args.run,
                        confirm=args.confirm_stopped, evidence=args.evidence)
    except (ConflictError, OSError, sqlite3.Error) as exc:
        parser.error(str(exc))
    print(json.dumps(result))


if __name__ == "__main__":
    main()
