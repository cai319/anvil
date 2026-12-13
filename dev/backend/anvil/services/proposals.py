"""Candidate archive (proposals kind=strategy) and CAS state machine (P3)."""
from __future__ import annotations

import sqlite3

from ..util import ConflictError, jdumps, jloads, new_id, now_iso
from . import rsi_operators

ACTIVE_STATUSES = ("draft", "queued", "evaluating", "pending", "applied")
TRANSITIONS = {
    "draft": {"pending", "queued", "evaluating", "rejected", "inconclusive"},
    "queued": {"evaluating", "pending", "rejected", "inconclusive"},
    "evaluating": {"pending", "rejected", "inconclusive", "superseded"},
    "inconclusive": {"evaluating", "pending", "rejected"},
    "pending": {"applied", "rejected", "rolled_back"},
    "applied": {"rolled_back"},
}


def _eval_summary(conn: sqlite3.Connection, eval_id: str | None) -> dict | None:
    if not eval_id:
        return None
    row = conn.execute(
        "SELECT verdict,status,held_in_json,held_out_json,cost_json,"
        "diagnosis_json,baseline_digest,candidate_digest,suite_digest,"
        "eval_config_digest FROM eval_runs WHERE id=?", (eval_id,)).fetchone()
    if row is None:
        return None
    diagnosis = jloads(row["diagnosis_json"], {})
    return {
        "id": eval_id,
        "verdict": row["verdict"],
        "status": row["status"],
        "held_in": jloads(row["held_in_json"], {}),
        "held_out": jloads(row["held_out_json"], {}),
        "cost": jloads(row["cost_json"], {}),
        "reason": diagnosis.get("reason") if isinstance(diagnosis, dict) else None,
        "baseline_digest": row["baseline_digest"] or "",
        "candidate_digest": row["candidate_digest"] or "",
        "suite_digest": row["suite_digest"] or "",
        "eval_config_digest": row["eval_config_digest"] or "",
    }


def _row(row, conn: sqlite3.Connection | None = None) -> dict:
    d = dict(row)
    for key in ("proposed_json", "evidence_json", "manifest_json",
                "predictions_json", "diagnosis_json"):
        d[key.removesuffix("_json")] = jloads(d.pop(key, None), [] if key == "evidence_json" else {})
    d["edits"] = (d.get("proposed") or {}).get("edits", [])
    d["eval"] = _eval_summary(conn, d.get("eval_id")) if conn is not None else None
    return d


def get_candidate(conn: sqlite3.Connection, candidate_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM proposals WHERE id=?", (candidate_id,)).fetchone()
    return _row(row, conn) if row else None


def list_candidates(conn: sqlite3.Connection, *, role: str | None = None,
                    status: str | None = None) -> list[dict]:
    clauses = ["kind='strategy'"]
    params: list[object] = []
    if role:
        clauses.append("role_slug=?")
        params.append(role)
    if status:
        clauses.append("status=?")
        params.append(status)
    rows = conn.execute(
        "SELECT * FROM proposals WHERE " + " AND ".join(clauses) +
        " ORDER BY created_at DESC", params).fetchall()
    return [_row(r, conn) for r in rows]


def create_candidate(conn: sqlite3.Connection, role_slug: str, *,
                     cycle_id: str | None = None,
                     edits: list[dict],
                     tier: str = "human_approval",
                     base_version: int | None = None,
                     candidate_id: str | None = None,
                     dedupe_key: str | None = None,
                     evidence: list | None = None,
                     predictions: dict | None = None,
                     diagnosis: dict | None = None,
                     rationale: str | None = None,
                     risk: str | None = None,
                     status: str = "draft") -> dict:
    edits = rsi_operators.validate_edits(edits)
    if dedupe_key:
        found = conn.execute(
            "SELECT id FROM proposals WHERE role_slug=? AND dedupe_key=? "
            "AND status IN (" + ",".join("?" * len(ACTIVE_STATUSES)) + ")",
            (role_slug, dedupe_key, *ACTIVE_STATUSES)).fetchone()
        if found is not None:
            raise ValueError(f"duplicate active candidate: {found['id']}")
    pid = candidate_id or new_id()
    now = now_iso()
    manifest = {"schema_version": 1, "role_slug": role_slug, "edits": edits}
    conn.execute(
        "INSERT INTO proposals (id, role_slug, field, current_json, proposed_json, "
        "rationale, risk, status, created_at, decided_at, kind, tier, cycle_id, "
        "dedupe_key, base_version, applied_version, parent_id, evidence_json, "
        "manifest_json, predictions_json, diagnosis_json, eval_id, updated_at, "
        "decided_by, decision_note) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (pid, role_slug, "strategy", None, jdumps({"edits": edits}),
         rationale, risk, status, now, None, "strategy", tier, cycle_id,
         dedupe_key, base_version, None, None, jdumps(evidence or []),
         jdumps(manifest), jdumps(predictions or {}), jdumps(diagnosis or {}),
         None, now, None, None))
    conn.commit()
    return get_candidate(conn, pid)  # type: ignore[return-value]


def attach_eval(conn: sqlite3.Connection, candidate_id: str, run_id: str) -> None:
    """Attach an evaluation and freeze its four digests on the approval row.

    The approval (candidate) records the same ``baseline_digest +
    candidate_digest + suite_digest + eval_config_digest`` as the evaluation it
    was decided on, so a later baseline change leaves an auditable stale record.
    """
    row = conn.execute(
        "SELECT baseline_digest,candidate_digest,suite_digest,eval_config_digest "
        "FROM eval_runs WHERE id=?", (run_id,)).fetchone()
    digests = tuple((row[k] or "") for k in (
        "baseline_digest", "candidate_digest", "suite_digest",
        "eval_config_digest")) if row is not None else ("", "", "", "")
    conn.execute(
        "UPDATE proposals SET eval_id=?, baseline_digest=?, candidate_digest=?, "
        "suite_digest=?, eval_config_digest=?, updated_at=? WHERE id=?",
        (run_id, *digests, now_iso(), candidate_id))
    conn.commit()


def transition_candidate(conn: sqlite3.Connection, candidate_id: str,
                         status: str, *, decided_by: str | None = None,
                         decision_note: str | None = None) -> dict:
    current = get_candidate(conn, candidate_id)
    if current is None:
        raise LookupError(candidate_id)
    if status not in TRANSITIONS.get(current["status"], set()):
        raise ConflictError(
            f"candidate {candidate_id} cannot go {current['status']} -> {status}")
    now = now_iso()
    cur = conn.execute(
        "UPDATE proposals SET status=?, updated_at=?, decided_at=?, "
        "decided_by=?, decision_note=? WHERE id=? AND status=?",
        (status, now, now if status in ("applied", "rejected", "inconclusive",
                                        "rolled_back", "superseded") else None,
         decided_by, decision_note, candidate_id, current["status"]))
    if cur.rowcount == 0:
        raise ConflictError("candidate status changed; refresh")
    if current.get("kind") == "strategy" and status in (
            "rejected", "inconclusive", "superseded", "rolled_back"):
        from . import human_todo_sources
        human_todo_sources.close(
            conn, "rsi_candidate", object_id=candidate_id, action="approve",
            by=decided_by or "system", note=f"candidate_{status}")
    conn.commit()
    return get_candidate(conn, candidate_id)  # type: ignore[return-value]


def mark_applied(conn: sqlite3.Connection, candidate_id: str, version: int,
                 *, decided_by: str = "human", commit: bool = True) -> dict:
    now = now_iso()
    cur = conn.execute(
        "UPDATE proposals SET status='applied', applied_version=?, decided_at=?, "
        "decided_by=?, updated_at=? WHERE id=? AND status IN ('pending','draft')",
        (version, now, decided_by, now, candidate_id))
    if cur.rowcount == 0:
        raise ConflictError("candidate is not pending/draft")
    if commit:
        conn.commit()
    return get_candidate(conn, candidate_id)  # type: ignore[return-value]
