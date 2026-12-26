"""Single-recipient board work on the existing mention outbox.

The business transition owns the transaction. Delivery never resumes a Slice,
steals an unrelated reply, or interprets a message as a completed decision.
"""
from __future__ import annotations

import sqlite3

from ..util import jdumps, jloads
from . import ledger, mention_intent, mentions, runs, step_less_admission


def _binding(conn, tid, fid):
    # A new quality decision can supersede an already queued publisher wake
    # without editing the finding. Both generation checks must then hold.
    from . import quality_reviews

    row = quality_reviews._linked(conn, tid, fid)
    if row:
        return {"id": row["id"], "version": row["version"], "status": row["status"]}
    return None


def enqueue(conn: sqlite3.Connection, task_id: str, sender: str, target: str,
            message: str, *, version: int, finding_id: str | None = None,
            review_id: str | None = None) -> str:
    """Record one versioned request, without committing the caller’s transaction."""
    if not target or target in mentions.PSEUDO_ROLES or target == mentions.HUMAN:
        raise ValueError("a role recipient is required")
    if bool(finding_id) == bool(review_id):
        raise ValueError("choose one delivery scope")
    source = {"task_id": task_id, "role_slug": sender}
    address = {"task_id": task_id}
    request = {"finding_id": finding_id, "review_id": review_id, "version": version}
    if finding_id:
        request["binding"] = _binding(conn, task_id, finding_id)
    event = ledger.emit(
        conn, "message.mention", task_id=task_id,
        actor_type="human" if sender == "human" else "role", actor=sender,
        payload=mention_intent.payload_with_intent({
            "message": message, "target": target, "target_role_slug": target,
            "source_context_address": source, "target_context_address": address,
            "reply_scope": "task", "review_request": request,
        }, target=target, message=message, sender=sender, notify=True),
        mirror_activity=True, activity_kind="mention", activity_role=sender)
    activity = conn.execute(
        "SELECT id FROM activities WHERE event_id=? AND kind='mention'",
        (event,)).fetchone()
    delivery = mentions.record_delivery_for_activity(
        conn, activity["id"], task_id, target, state=mentions.PENDING,
        source_address=jdumps(source), target_address=jdumps(address),
        reply_scope="task")
    if not delivery:
        raise RuntimeError("review request could not be enqueued")
    return delivery


def _current(conn, task_id, target, request):
    from . import findings, quality_reviews

    task = conn.execute("SELECT status, archived_at, issue_board_enabled FROM tasks WHERE id=?",
                        (task_id,)).fetchone()
    if not task or task["archived_at"] or task["status"] in ("closed", "done"):
        return False
    version = request["version"]
    if review_id := request.get("review_id"):
        return quality_reviews.delivery_current(conn, task_id, review_id, target, version)
    if not task["issue_board_enabled"]:
        return False
    if findings.board_status(conn, task_id) != "in_progress":
        return False
    fid = request["finding_id"]
    binding = _binding(conn, task_id, fid)
    if binding != request.get("binding") or (binding and binding["status"] != "resolved"):
        return False
    item = conn.execute(
        "SELECT author_role FROM task_findings WHERE task_id=? AND id=? "
        "AND version=? AND status IN ('draft','changes_requested')",
        (task_id, fid, version)).fetchone()
    if not item or (quality_reviews.publisher(conn, task_id, fid)
                    or item["author_role"]) != target:
        return False
    if not findings.is_reviewer(conn, task_id, target):
        raise PermissionError("提交人已失去问题板写权限，请先改派")
    return True


def superseded(conn, run) -> bool:
    """Do not clone a failed attempt after its owner, version or task changed."""
    if run.get("origin") not in ("mention", "findings"):
        return False
    # Recovery chains are short and bounded. Match the original delivery only,
    # rather than inferring the request from free-form text.
    row = conn.execute(
        "WITH RECURSIVE chain(id) AS (SELECT ? UNION "
        "SELECT r.recovery_of_run_id FROM runs r JOIN chain c ON c.id=r.id "
        "WHERE r.recovery_of_run_id IS NOT NULL) "
        "SELECT a.payload_json FROM mention_deliveries d "
        "JOIN activities a ON a.id=d.activity_id WHERE d.task_id=? "
        "AND d.role_slug=? AND d.wake_ref IN (SELECT id FROM chain) LIMIT 1",
        (run["id"], run["task_id"], run["role_slug"])).fetchone()
    request = jloads(row["payload_json"], {}).get("review_request") if row else None
    if not request:
        return False
    try:
        return not _current(conn, run["task_id"], run["role_slug"], request)
    except PermissionError:
        return True


def _admit(conn, row, payload, previous):
    """Bind one durable run per delivery before any external pump."""
    role, tid = row["role_slug"], row["task_id"]
    body = payload["message"]
    reply = None
    if payload["review_request"].get("review_id"):
        reply = step_less_admission.ReplySlotRequest(
            message=body, source_address=payload["source_context_address"],
            target_address=payload["target_context_address"],
            bind_slot=False, reply_scope="task")
    return step_less_admission.admit_and_wake(
        conn, task_id=tid, role_slug=role, surface="mention.review_request",
        origin="mention" if reply else "findings",
        stage="reply" if reply else None, reply=reply,
        prompt=("[anvil:reply]" if reply else "[anvil:findings]") + body,
        reuse_existing=False, existing_run=previous, gate_existing=True,
        completion_policy="turn", commit=False)


def dispatch(conn, row, payload, *, orchestrator, db_path, now):
    """Lease a due delivery and persist the run pointer in the same commit.

    A crash before pumping leaves a resumable claim. A failed pump retries the
    same created run. Once that run has advanced it owns further recovery.
    """
    delivery_id = row["id"]
    lease = mentions._add_seconds(now, 120)
    with conn:
        claimed = conn.execute(
            "UPDATE mention_deliveries SET next_attempt_at=? WHERE id=? "
            "AND state IN ('pending','notified') AND attempts=? "
            "AND (next_attempt_at IS NULL OR next_attempt_at<=?)",
            (lease, delivery_id, row["attempts"], now))
        if not claimed.rowcount:
            return mentions.DEFERRED_OUTCOME
        row = mentions._delivery(conn, delivery_id)
        role = row["role_slug"]
        previous = runs.get_run(conn, row["wake_ref"]) if row["wake_ref"] else None
        try:
            if not _current(conn, row["task_id"], role, payload["review_request"]):
                _abandon_created(conn, previous, now)
                mentions.mark(conn, delivery_id, mentions.SUPPRESSED,
                              note="review request superseded", now=now)
                return mentions.SUPPRESSED
            if not mentions._target_available(conn, role):
                raise PermissionError("处理角色缺失或停用，请改派")
        except PermissionError as exc:
            _abandon_created(conn, previous, now)
            return mentions._fail_delivery(conn, row, str(exc), now, permanent=True)
        if previous and previous["status"] != "created":
            return _woken(conn, row, now)
        if not orchestrator:
            return mentions._defer_delivery(conn, row, "no orchestrator", now)
        admitted = _admit(conn, row, payload, previous)
        if not admitted.allowed:
            reason = admitted.reason or "review admission denied"
            if admitted.blocked_by == "runtime_env":
                outcome = mentions._fail_delivery(conn, row, reason, now)
                if outcome == mentions.UNDELIVERABLE:
                    _abandon_created(conn, previous, now)
                return outcome
            return mentions._defer_delivery(conn, row, reason, now)
        run = admitted.run
        if not run or run["status"] != "created":
            if run:
                runs.mark_recovery_exhausted(conn, run["id"], from_statuses=("failed",))
            cause = (run or {}).get("failure_class") or "run creation failed"
            return mentions._fail_delivery(conn, row, cause, now, permanent=True)
        conn.execute("UPDATE mention_deliveries SET wake_ref=? WHERE id=?",
                     (run["id"], delivery_id))

    error = None
    try:
        if orchestrator.pump(db_path, run["id"], "wake", {}) is False:
            error = "pump returned False"
    except Exception as exc:  # transient pump failure, preserve the run binding
        error = type(exc).__name__
    with conn:
        owned = conn.execute(
            "UPDATE mention_deliveries SET next_attempt_at=NULL WHERE id=? "
            "AND state IN ('pending','notified') AND next_attempt_at=?",
            (delivery_id, lease))
        if not owned.rowcount:
            return mentions.DEFERRED_OUTCOME
        if error and runs.get_run(conn, run["id"])["status"] == "created":
            outcome = mentions._fail_delivery(conn, row, error, now)
            if outcome == mentions.UNDELIVERABLE:
                _abandon_created(conn, run, now)
            return outcome
        return _woken(conn, row, now)


def _woken(conn, row, now):
    conn.execute(
        "UPDATE mention_deliveries SET attempts=attempts+1, last_error=NULL, "
        "next_attempt_at=NULL WHERE id=?", (row["id"],))
    mentions.mark(conn, row["id"], mentions.WOKEN, now=now)
    return mentions.WOKEN


def _abandon_created(conn, run, now):
    if run and run["status"] == "created":
        runs.set_status(conn, run["id"], "abandoned", ended_at=now,
                        failure_class="cancelled", from_statuses=("created",), commit=False)
