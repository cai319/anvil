"""Task-level execution gates (v1.87.7).

Service-layer guards shared by task claim/submit/planner: active clarification
blocks direct execution, plan_first todo tasks require a confirmed/skipped brief,
and claim honors the existing planning lock. Kept in its own module so the task
transition service stays within the split-size budget.
"""
from __future__ import annotations

import sqlite3

from ...util import ConflictError
from .query import get, planning_conflict

#: Marker the removed late-enable planner prompt carried (commit c41b42b6).
_LEGACY_LATE_BOARD_MARKER = "[anvil:late-board]"


def legacy_late_enabled_board(conn: sqlite3.Connection, t: dict) -> bool:
    """Pre-upgrade tasks whose ``plan_first=1`` came from the removed late-enable path."""
    if not t.get("issue_board_enabled") or not t.get("plan_first"):
        return False
    tid = str(t.get("id") or "")
    if not tid:
        return False
    if conn.execute(
            "SELECT 1 FROM audit WHERE task_id=? "
            "AND action='finding_board.enable' LIMIT 1", (tid,)).fetchone():
        return True
    if conn.execute(
            "SELECT 1 FROM events WHERE task_id=? "
            "AND event_type IN ('finding_board.enable', "
            "'audit.finding_board.enable') LIMIT 1", (tid,)).fetchone():
        return True
    if conn.execute(
            "SELECT 1 FROM runs WHERE task_id=? AND prompt LIKE ? LIMIT 1",
            (tid, f"%{_LEGACY_LATE_BOARD_MARKER}%")).fetchone():
        return True
    return False


def assert_claimable(conn: sqlite3.Connection, t: dict) -> None:
    """§5.4 认领守卫：depends_on 前置依赖须全部 done。"""
    for dep in t["depends_on"]:
        dt = get(conn, dep)
        if dt is None or dt["status"] != "done":
            raise ConflictError(f"dependency {dep} not done")


def assert_clarification_gate(t: dict, action: str) -> None:
    """活跃澄清期间拒绝执行动作（claim/submit），错误信息须可执行。"""
    from .. import clarification as clarification_service
    status = str(t.get("clarification_status") or "none")
    if status in clarification_service.ACTIVE_STATUSES:
        raise ConflictError(
            f"task {t['id']} clarification is {status}; "
            f"confirm or skip the intent brief first before {action}")


def assert_claim_gate(conn: sqlite3.Connection, t: dict, tid: str) -> None:
    assert_clarification_gate(t, "claiming")
    if (t["status"] == "todo" and t.get("plan_first")
            and not legacy_late_enabled_board(conn, t)):
        status = str(t.get("clarification_status") or "none")
        if status not in ("confirmed", "skipped"):
            raise ConflictError(
                f"task {tid} is plan_first and still todo (clarification is "
                f"{status}); go through clarification/planning first via "
                "`/plan` or `/dispatch`, or confirm or skip the intent brief, "
                "instead of direct claim")
    conflict = planning_conflict(conn, t)
    if conflict:
        raise ConflictError(conflict)
