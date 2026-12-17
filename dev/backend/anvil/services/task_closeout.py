"""Task closeout: one decision for done / review / wait / recovery.

``task_readiness`` stays the read-only blocker oracle. This module consumes it
once, classifies who owns each blocker, and either performs the closeout
transition or dispatches an idempotent recovery to the responsible role.

Human action is reserved for genuine L1 gates (finding confirmation, final
review, acceptance). Missing/stale deliverables and an unfinished issue board
belong to the producing roles; platform state inconsistencies belong to ops.
"""
from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from enum import Enum

from ..util import parse_utc
from . import task_readiness
from .task_readiness import ReadinessBlocker, ReadinessPhase, TaskReadiness

logger = logging.getLogger("anvil.closeout")

MAX_RECOVERY_ATTEMPTS = 3

HUMAN_CODES = frozenset({"findings_not_decided"})
RECOVER_CODES = frozenset({
    "issue_board_not_completed", "deliverables_missing", "deliverables_stale",
})
WAIT_CODES = frozenset({
    "workflow_running", "pending_child", "workflow_not_done",
    "sibling_steps_incomplete",
})
PLATFORM_CODES = frozenset({"task_missing", "task_not_in_progress"})


class CloseoutAction(str, Enum):
    DONE = "done"
    ENTER_REVIEW = "enter_review"
    READY_FOR_HUMAN = "ready_for_human"
    AWAIT_HUMAN = "await_human"
    WAIT = "wait"
    RECOVER_AGENT = "recover_agent"
    RECOVER_PLATFORM = "recover_platform"
    NOOP = "noop"


@dataclass(frozen=True)
class RecoveryRequest:
    codes: tuple[str, ...]
    roles: tuple[str, ...]
    step_ids: tuple[str, ...]
    refs: tuple[str, ...]
    reviewer_roles: tuple[str, ...] = ()
    deliverable_roles: tuple[str, ...] = ()


@dataclass(frozen=True)
class CloseoutOutcome:
    moved: bool
    task_id: str
    phase: ReadinessPhase | None
    readiness: TaskReadiness | None
    action: CloseoutAction
    owner: str
    blockers: tuple[ReadinessBlocker, ...]
    recovery: RecoveryRequest | None = None
    note: str = ""

    @property
    def ready(self) -> bool:
        return not self.blockers


def blocker_summary(outcome: CloseoutOutcome) -> str:
    """All blockers with their codes; used for API errors and logs."""
    if not outcome.blockers:
        return outcome.note or "task is not ready to close"
    return "; ".join(f"{b.code}: {b.message}" for b in outcome.blockers)


def task_requires_final_review(conn: sqlite3.Connection, task_id: str) -> bool:
    """唯一判决点：任务是否还需要任务级最终评审。"""
    from .. import config
    from .workflow_common import get_workflow

    if not getattr(config, "ACCEPTANCE_STEP_ENABLED", False):
        return True
    latest = conn.execute(
        "SELECT id FROM workflows WHERE task_id=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (task_id,)).fetchone()
    if latest is None:
        return True
    wf = get_workflow(conn, latest["id"])
    if wf is None:
        return True
    for step in wf.get("steps") or []:
        if step.get("accepts_task") and step.get("status") == "approved":
            return False
    return True


def _completed_after(value, since) -> bool:
    completed = parse_utc(value)
    rejected = parse_utc(since)
    return completed is not None and rejected is not None and completed > rejected


def _rework_completed_after_rejection(
        conn: sqlite3.Connection, task_id: str, rejected_at) -> bool:
    from . import review_feedback

    latest = conn.execute(
        "SELECT status, COALESCE(finished_at, updated_at) AS completed_at "
        "FROM workflows WHERE task_id=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (task_id,)).fetchone()
    if (latest is not None and latest["status"] == "done"
            and _completed_after(latest["completed_at"], rejected_at)):
        return True
    board = conn.execute(
        "SELECT status, completed_at FROM task_finding_boards WHERE task_id=?",
        (task_id,)).fetchone()
    if (board is not None and board["status"] == "completed"
            and _completed_after(board["completed_at"], rejected_at)):
        return True
    # v1.87.7: workflow tasks route rejection feedback to a physical slice
    # reply run without resetting workflow steps; convergence is the completed
    # feedback run rather than a workflow/board completion timestamp.
    return review_feedback.rework_completed_after_rejection(
        conn, task_id, rejected_at)


def _latest_workflow_id(conn: sqlite3.Connection, task_id: str) -> str | None:
    row = conn.execute(
        "SELECT id FROM workflows WHERE task_id=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (task_id,)).fetchone()
    return str(row["id"]) if row else None


def _recovery_attempts(conn: sqlite3.Connection, task_id: str,
                       codes: set[str]) -> int:
    if not codes:
        return 0
    placeholders = ",".join("?" for _ in codes)
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM events "
        "WHERE event_type='closeout.recovery' AND task_id=? "
        f"AND json_extract(payload_json,'$.code') IN ({placeholders})",
        (task_id, *sorted(codes))).fetchone()
    return int(row["n"] or 0) if row is not None else 0


def _build_recovery(conn: sqlite3.Connection, task_id: str,
                    blockers: list[ReadinessBlocker]) -> RecoveryRequest | None:
    """Map recoverable blockers onto roles, steps and refs.

    Deliverables are owned by the role of the step that declared them; board
    completion is owned by the task's reviewer roles. When a declaration is
    missing (inferred contract), fall back to the task's assignee.
    """
    from . import deliverables as deliverables_service
    from . import findings as findings_service

    codes = {b.code for b in blockers}
    reviewer_roles: set[str] = set()
    deliverable_roles: set[str] = set()
    roles: set[str] = set()
    steps: set[str] = set()
    refs: set[str] = set()

    if "issue_board_not_completed" in codes:
        reviewer_roles.update(findings_service.reviewer_roles(conn, task_id))
        roles.update(reviewer_roles)

    deliverable_codes = codes & {"deliverables_missing", "deliverables_stale"}
    if deliverable_codes:
        wid = next(
            (str(b.evidence.get("workflow_id"))
             for b in blockers if b.evidence.get("workflow_id")), None)
        wid = wid or _latest_workflow_id(conn, task_id)
        declarations = (deliverables_service.declarations_for_workflow(conn, wid)
                        if wid else [])
        wanted_categories: set[str] = set()
        wanted_refs: set[str] = set()
        for blocker in blockers:
            if blocker.code == "deliverables_missing":
                wanted_categories.update(blocker.evidence.get("missing") or [])
            elif blocker.code == "deliverables_stale":
                wanted_refs.update(blocker.evidence.get("stale") or [])
        for decl in declarations:
            if not (
                    decl.get("category") in wanted_categories
                    or decl.get("ref") in wanted_refs):
                continue
            step_id = str(decl.get("step_id") or "").strip()
            if step_id:
                steps.add(step_id)
            ref = str(decl.get("ref") or "").strip()
            if ref:
                refs.add(ref)
        if steps:
            placeholders = ",".join("?" for _ in steps)
            rows = conn.execute(
                "SELECT DISTINCT role_slug FROM workflow_steps "
                f"WHERE workflow_id=? AND step_id IN ({placeholders})",
                (wid, *sorted(steps))).fetchall()
            deliverable_roles.update(
                str(r["role_slug"]) for r in rows if r["role_slug"])
        if not deliverable_roles:
            row = conn.execute(
                "SELECT assignee FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is not None and row["assignee"]:
                deliverable_roles.add(str(row["assignee"]))
        roles.update(deliverable_roles)

    if not roles:
        return None
    return RecoveryRequest(
        codes=tuple(sorted(codes)),
        roles=tuple(sorted(roles)),
        step_ids=tuple(sorted(steps)),
        refs=tuple(sorted(refs)),
        reviewer_roles=tuple(sorted(reviewer_roles)),
        deliverable_roles=tuple(sorted(deliverable_roles)),
    )


def _classify(conn: sqlite3.Connection, task_id: str,
              phase: ReadinessPhase,
              readiness: TaskReadiness) -> CloseoutOutcome:
    from . import findings as findings_service

    blockers = list(readiness.blockers)
    codes = {b.code for b in blockers}
    recover = [b for b in blockers if b.code in RECOVER_CODES]
    human = [b for b in blockers if b.code in HUMAN_CODES]
    platform = [b for b in blockers if b.code in PLATFORM_CODES]
    wait = [b for b in blockers if b.code in WAIT_CODES]

    # v1.87.7: an incomplete issue board with no bound reviewer is human-
    # resolvable (human can safely complete it), never a platform recovery.
    if recover and not findings_service.reviewer_roles(conn, task_id):
        human_board = [
            b for b in recover
            if b.code == "issue_board_not_completed"]
        if human_board:
            human.extend(human_board)
            recover = [b for b in recover if b not in human_board]

    recovery = _build_recovery(conn, task_id, recover) if recover else None
    if recover and (_recovery_attempts(conn, task_id, {b.code for b in recover})
                    >= MAX_RECOVERY_ATTEMPTS):
        return CloseoutOutcome(
            moved=False, task_id=task_id, phase=phase, readiness=readiness,
            action=CloseoutAction.RECOVER_PLATFORM, owner="platform",
            blockers=tuple(blockers),
            note="recovery attempts exhausted; routed to ops")

    if wait:
        # The object graph is still changing (child/workflow/sibling steps).
        # Recoverable blockers are re-evaluated after it settles; dispatching
        # recovery now would create work against a moving target.
        return CloseoutOutcome(
            moved=False, task_id=task_id, phase=phase, readiness=readiness,
            action=CloseoutAction.WAIT, owner="none",
            blockers=tuple(blockers))
    if human:
        owner = "human"
        if recovery is not None:
            owner += "," + ",".join(f"role:{r}" for r in recovery.roles)
        return CloseoutOutcome(
            moved=False, task_id=task_id, phase=phase, readiness=readiness,
            action=CloseoutAction.AWAIT_HUMAN, owner=owner,
            blockers=tuple(blockers), recovery=recovery)
    if recover:
        if recovery is None:
            return CloseoutOutcome(
                moved=False, task_id=task_id, phase=phase, readiness=readiness,
                action=CloseoutAction.RECOVER_PLATFORM, owner="platform",
                blockers=tuple(blockers),
                note="recoverable blocker has no responsible role")
        return CloseoutOutcome(
            moved=False, task_id=task_id, phase=phase, readiness=readiness,
            action=CloseoutAction.RECOVER_AGENT,
            owner=",".join(f"role:{r}" for r in recovery.roles),
            blockers=tuple(blockers), recovery=recovery)
    if platform:
        return CloseoutOutcome(
            moved=False, task_id=task_id, phase=phase, readiness=readiness,
            action=CloseoutAction.RECOVER_PLATFORM, owner="platform",
            blockers=tuple(blockers))
    return CloseoutOutcome(
        moved=False, task_id=task_id, phase=phase, readiness=readiness,
        action=CloseoutAction.NOOP, owner="none", blockers=tuple(blockers))


def classify_readiness(conn: sqlite3.Connection, task_id: str,
                       phase: ReadinessPhase,
                       readiness: TaskReadiness) -> CloseoutOutcome:
    """Classify an already-evaluated readiness set (e.g. ACCEPTANCE)."""
    return _classify(conn, task_id, phase, readiness)


def decide_closeout(conn: sqlite3.Connection, task_id: str, *,
                    direct_done: bool = False) -> CloseoutOutcome:
    """Read-only: what should happen next for this task's closeout.

    ``direct_done`` forces the FINAL_REVIEW direct-done branch; the public
    closeout uses ``task_requires_final_review`` to choose it.
    """
    task = conn.execute(
        "SELECT status, review_rejected_at FROM tasks WHERE id=?",
        (task_id,)).fetchone()
    if task is None:
        blocker = ReadinessBlocker(
            code="task_missing", message=f"task {task_id} not found",
            evidence={"task_id": task_id})
        return CloseoutOutcome(
            moved=False, task_id=task_id, phase=None, readiness=None,
            action=CloseoutAction.NOOP, owner="none", blockers=(blocker,))
    status = str(task["status"])
    if status in ("done", "closed"):
        return CloseoutOutcome(
            moved=False, task_id=task_id, phase=None, readiness=None,
            action=CloseoutAction.NOOP, owner="none", blockers=(),
            note=f"task is {status}")

    if status == "in_review":
        phase = ReadinessPhase.FINAL_REVIEW
        readiness = task_readiness.evaluate_task_readiness(
            conn, task_id, phase)
        if readiness.ready:
            return CloseoutOutcome(
                moved=False, task_id=task_id, phase=phase, readiness=readiness,
                action=CloseoutAction.READY_FOR_HUMAN, owner="human",
                blockers=())
        return _classify(conn, task_id, phase, readiness)

    if direct_done or not task_requires_final_review(conn, task_id):
        phase = ReadinessPhase.FINAL_REVIEW
        readiness = task_readiness.evaluate_task_readiness(
            conn, task_id, phase)
        if readiness.ready:
            return CloseoutOutcome(
                moved=False, task_id=task_id, phase=phase, readiness=readiness,
                action=CloseoutAction.DONE, owner="none", blockers=())
        return _classify(conn, task_id, phase, readiness)

    phase = ReadinessPhase.ENTER_REVIEW
    readiness = task_readiness.evaluate_task_readiness(conn, task_id, phase)
    if readiness.ready:
        rejected_at = task["review_rejected_at"]
        if rejected_at and not _rework_completed_after_rejection(
                conn, task_id, rejected_at):
            return CloseoutOutcome(
                moved=False, task_id=task_id, phase=phase, readiness=readiness,
                action=CloseoutAction.WAIT, owner="none", blockers=(),
                note="rework has not completed after the last rejection")
        return CloseoutOutcome(
            moved=False, task_id=task_id, phase=phase, readiness=readiness,
            action=CloseoutAction.ENTER_REVIEW, owner="none", blockers=())
    return _classify(conn, task_id, phase, readiness)


def _complete_done(conn: sqlite3.Connection, task_id: str, *,
                   actor: str | None) -> bool:
    from . import tasks as tasks_service
    from ..util import now_iso

    now = now_iso()
    moved = tasks_service.transition_task(
        conn, task_id, "done", from_statuses=("in_progress", "todo"),
        fields={"lease_expires_at": None, "review_rejected_at": None}, now=now)
    if not moved:
        return False
    conn.execute(
        "UPDATE task_role_claims SET status='approved', updated_at=? "
        "WHERE task_id=? AND status IN ('pending','working','claimed','submitted')",
        (now, task_id))
    conn.commit()
    tasks_service.complete_task_side_effects(
        conn, task_id, actor=actor, rsi_source="acceptance",
        completion_prefix="acceptance", terminal_status="done")
    return True


def _enter_review(conn: sqlite3.Connection, task_id: str, *,
                  actor: str | None) -> bool:
    from . import roles as roles_service
    from . import tasks as tasks_service
    from .mention_intent import MentionContext
    from .workflow_common import _mention
    from ..util import now_iso

    task = conn.execute(
        "SELECT title, issue_board_enabled FROM tasks WHERE id=?",
        (task_id,)).fetchone()
    now = now_iso()
    moved = tasks_service.transition_task(
        conn, task_id, "in_review", from_statuses=("in_progress", "todo"),
        fields={"lease_expires_at": None, "review_rejected_at": None}, now=now)
    if not moved:
        return False
    conn.commit()
    sender = roles_service.notification_sender(conn, task_id)
    title = (task["title"] if task else "") or "当前任务"
    board_note = ("问题板（安全发现清单）已就绪。"
                  if task and task["issue_board_enabled"] else "")
    _mention(conn, task_id, "human",
             f"任务「{title}」工作流全部步骤完成。{board_note}"
             "请打开任务会话核对最终产出与交付件清单，然后做最终评审：通过或驳回；"
             "驳回时请写明具体原因。",
             sender=sender, context=MentionContext.FINAL_REVIEW)
    conn.commit()
    return True


def _ops_todo(conn: sqlite3.Connection, task_id: str,
              outcome: CloseoutOutcome) -> None:
    from . import human_todos
    from ..util import now_iso

    human_todos.upsert(
        conn, object_type="task", object_id=task_id, action="repair",
        kind="l3_ops", source="closeout_repair", blocking=False,
        title=f"任务收口状态异常：{task_id}",
        context={"detail": blocker_summary(outcome),
                 "codes": [b.code for b in outcome.blockers]},
        expected_action="平台对账/自愈",
        provenance="closeout", now=now_iso())


def dispatch_recovery(conn: sqlite3.Connection, outcome: CloseoutOutcome, *,
                      actor: str | None = None) -> None:
    """Dispatch the recovery for agent-owned blockers; ops for platform ones."""
    from . import ledger
    from . import wake as wake_service

    recovery = outcome.recovery
    if recovery is None:
        _ops_todo(conn, outcome.task_id, outcome)
        conn.commit()
        return

    wid = None
    for blocker in outcome.blockers:
        wid = wid or blocker.evidence.get("workflow_id")
    if "issue_board_not_completed" in recovery.codes:
        from . import runs as runs_service
        from . import tasks as tasks_service
        from ..run_status import ACTIVE_RUN_STATUSES

        for role in recovery.reviewer_roles:
            tasks_service.mention(
                conn, outcome.task_id, "system", role,
                "工作流已完成，但问题板尚未完成；请补齐 findings 并执行 "
                "`anvil finding complete --task ... --summary ...`。")
            placeholders = ",".join("?" for _ in ACTIVE_RUN_STATUSES)
            active = conn.execute(
                "SELECT 1 FROM runs WHERE task_id=? AND role_slug=? "
                f"AND status IN ({placeholders}) LIMIT 1",
                (outcome.task_id, role, *ACTIVE_RUN_STATUSES)).fetchone()
            if active is None:
                runs_service.create_run(
                    conn, role, outcome.task_id,
                    prompt=("[anvil:findings] 工作流已完成，但问题板尚未完成。"
                            "请补齐/复核 findings，冲突或遗漏要与其他角色确认；"
                            "完成后执行 `anvil finding complete --task "
                            "$ANVIL_TASK_ID --summary \"...\"`。"))

    deliverable_codes = [c for c in recovery.codes
                         if c in ("deliverables_missing", "deliverables_stale")]
    if deliverable_codes:
        note = (
            "任务收口检查发现交付契约未满足："
            + ", ".join(deliverable_codes)
            + (f"；缺失/过期引用：{', '.join(recovery.refs)}" if recovery.refs else "")
            + "。请补齐或重新登记声明中的交付件，然后重新提交/验证。"
        )
        for role in recovery.deliverable_roles:
            wake_service.enqueue(
                conn, task_id=outcome.task_id, role_slug=role,
                reason="closeout.recover_deliverables", note=note,
                workflow_id=wid,
                step_id=(recovery.step_ids[0] if len(recovery.step_ids) == 1
                         else None))

    for code in recovery.codes:
        ledger.emit(
            conn, "closeout.recovery", task_id=outcome.task_id,
            actor_type="system", actor=actor or "closeout",
            payload={"code": code, "roles": list(recovery.roles),
                     "steps": list(recovery.step_ids),
                     "refs": list(recovery.refs)})
    conn.commit()


def apply_closeout(conn: sqlite3.Connection, outcome: CloseoutOutcome, *,
                   actor: str | None = None) -> bool:
    """Apply the decided action. Returns whether the task state moved."""
    if outcome.action is CloseoutAction.DONE:
        return _complete_done(conn, outcome.task_id, actor=actor)
    if outcome.action is CloseoutAction.ENTER_REVIEW:
        return _enter_review(conn, outcome.task_id, actor=actor)
    if outcome.action in (CloseoutAction.RECOVER_AGENT,
                          CloseoutAction.AWAIT_HUMAN):
        if outcome.recovery is not None:
            dispatch_recovery(conn, outcome, actor=actor)
        return False
    if outcome.action is CloseoutAction.RECOVER_PLATFORM:
        _ops_todo(conn, outcome.task_id, outcome)
        conn.commit()
        return False
    return False
