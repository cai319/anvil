"""Skip repeated planning only while the *entire* plan is structurally blocked."""
from datetime import datetime

from ..services import dispatch_plan, readiness
from ..util import parse_utc


_STRUCTURAL = {readiness.DEPENDENCY, readiness.FAILED_DEPENDENCY,
               readiness.CYCLE_GATE, readiness.LANE_BARRIER, readiness.RETRY_BACKOFF}


class WorkflowCandidates:
    def __init__(self):
        # Acknowledgements are local. A new scheduler always checks every workflow.
        self._seen: dict[str, tuple[bytes, datetime | None]] = {}
        self._sweep: list[str] = []
        self._busy: set[str] = set()

    def select(self, conn, now: datetime):
        rows = conn.execute(
            "SELECT w.id, w.request_id, s.version FROM workflows w "
            "JOIN tasks t ON t.id=w.task_id "
            "LEFT JOIN workflow_schedule s ON s.workflow_id=w.id "
            "WHERE w.status='running' "
            "AND t.status NOT IN ('done','closed','in_review') "
            "AND t.archived_at IS NULL").fetchall()
        if not rows or dispatch_plan.dispatch_mode() != dispatch_plan.MODE_PLAN:
            self._sweep.clear()
            self._seen.clear()
            self._busy.clear()
            return rows

        # Freeze the sweep membership for one round. Newly inserted IDs
        # are still planned immediately but cannot keep cutting in line.
        ids = {row["id"] for row in rows}
        while self._sweep and self._sweep[-1] not in ids:
            self._sweep.pop()
        if not self._sweep:
            self._sweep = sorted(ids, reverse=True)
        sweep_id = self._sweep.pop()
        selected = []
        sleeping = {}
        for row in rows:
            wid = row["id"]
            seen = self._seen.get(wid)
            if (wid != sweep_id and seen and seen[0] == row["version"]
                    and (seen[1] is None or seen[1] > now)):
                sleeping[wid] = seen
            else:
                selected.append(row)
        # Forget before advancing: an exception, busy lock or partial pass
        # must leave no stale acknowledgement, even on the fallback slot.
        self._seen = sleeping
        if self._busy:
            selected.sort(key=lambda row: row["id"] in self._busy)
            self._busy.clear()
        return selected

    def observe(self, conn, row, result):
        wid = row["id"]
        if result.get("busy"):
            self._busy.add(wid)
            return
        if row["version"] is None or "shadow" in result or any(result.get(k) for k in (
                "started", "waiting_human", "failed", "skipped", "deferred",
                "done")):
            return
        summary = result.get("plan_summary") or {}
        reasons = summary.get("blocked_by_reason") or {}
        pending = summary.get("pending_count")
        if (not pending or pending != summary.get("blocked_count")
                or sum(reasons.values()) != pending or not _STRUCTURAL.issuperset(reasons)):
            return
        deadline = None
        if readiness.RETRY_BACKOFF in reasons:
            # Compare normalized timestamps, never lexical MIN on mixed offsets.
            # A stale projection can cause an extra wake, never a later retry.
            due = conn.execute(
                "SELECT next_retry_at FROM workflow_slices WHERE workflow_id=? "
                "AND next_retry_at IS NOT NULL UNION ALL "
                "SELECT next_retry_at FROM workflow_steps WHERE workflow_id=? "
                "AND next_retry_at IS NOT NULL", (wid, wid))
            deadline = min(filter(None, (parse_utc(r[0]) for r in due)), default=None)
            if deadline is None:
                return
        # Never re-read the token here: a concurrent change must stay visible.
        self._seen[wid] = (row["version"], deadline)
