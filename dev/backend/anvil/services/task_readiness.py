"""Task readiness: phase-aware blockers for entering/finishing a task.

A deep read-only module that answers "can this task move into ``enter_review`` /
``final_review`` / ``acceptance`` right now, and if not, why?". It owns the
phase differences that used to be spread across ``tasks.transition``,
``workflow_review`` and ``findings``. Board/finding rules stay owned by
``findings`` (lazy import to avoid a package cycle); this module only
orchestrates, queries the task/workflow tables directly and never writes or
commits.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from enum import Enum
from typing import Any

from .. import config
from ..util import jloads
from .workflow_common import STEP_DONE


class ReadinessPhase(str, Enum):
    ENTER_REVIEW = "enter_review"
    FINAL_REVIEW = "final_review"
    ACCEPTANCE = "acceptance"


@dataclass(frozen=True)
class ReadinessBlocker:
    code: str
    message: str
    evidence: dict[str, Any]


@dataclass(frozen=True)
class TaskReadiness:
    phase: ReadinessPhase
    blockers: tuple[ReadinessBlocker, ...]

    @property
    def ready(self) -> bool:
        return not self.blockers


def _blocker(code: str, message: str, **evidence: Any) -> ReadinessBlocker:
    return ReadinessBlocker(code=code, message=message, evidence=evidence)


def _latest_workflow(conn: sqlite3.Connection, task_id: str):
    return conn.execute(
        "SELECT id, status FROM workflows WHERE task_id=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (task_id,),
    ).fetchone()


def _running_workflow(conn: sqlite3.Connection, task_id: str,
                      exclude_workflow_id: str | None):
    sql = "SELECT id FROM workflows WHERE task_id=? AND status='running'"
    params: list = [task_id]
    if exclude_workflow_id:
        sql += " AND id<>?"
        params.append(exclude_workflow_id)
    return conn.execute(
        sql + " ORDER BY created_at DESC, rowid DESC LIMIT 1", params
    ).fetchone()


def _pending_child(conn: sqlite3.Connection, task_id: str,
                   workflow_id: str | None):
    sql = ("SELECT id, status FROM tasks WHERE parent_id=? "
           "AND COALESCE(type,'') NOT IN ('dispatch','dispatched') "
           "AND status NOT IN ('done','closed')")
    params: list = [task_id]
    if workflow_id:
        sql += " AND (parent_workflow_id IS NULL OR parent_workflow_id=?)"
        params.append(workflow_id)
    return conn.execute(sql + " LIMIT 1", params).fetchone()


def _board_blockers(conn: sqlite3.Connection, task_id: str, *,
                    require_decided: bool) -> list[ReadinessBlocker]:
    from . import findings as findings_service  # lazy: findings owns board rules
    return [
        ReadinessBlocker(
            code=item["code"], message=item["message"], evidence=item["evidence"])
        for item in findings_service.task_review_blockers(
            conn, task_id, require_decided=require_decided)
    ]


def _task_wait_blockers(conn: sqlite3.Connection,
                        task_id: str) -> list[ReadinessBlocker]:
    """Pre-execution human waits derived by the Wait Catalog (#477).

    Clarification and pending planning drafts are human-only L1 gates: the task
    must not enter final review while either is still waiting. Workflow and
    final-review waits are handled by their own phases/read models.
    """
    from . import wait_catalog

    blockers: list[ReadinessBlocker] = []
    seen: set[str] = set()
    for source, label in (("clarification", "clarification"),
                          ("board_draft", "plan draft")):
        for entry in wait_catalog.entries_for_source(
                conn, source, task_ids=[task_id]):
            if not entry.signal or not entry.derived_awaiting:
                continue
            if entry.signal in seen:
                continue
            seen.add(entry.signal)
            blockers.append(_blocker(
                "awaiting_human",
                f"task {task_id} is waiting on human {label} "
                f"({entry.signal})",
                task_id=task_id,
                source=entry.source,
                signal=entry.signal,
                waiting_since=entry.since,
            ))
    return blockers


def _pending_child_blocker(conn: sqlite3.Connection, task_id: str,
                           workflow_id: str | None):
    child = _pending_child(conn, task_id, workflow_id)
    if child is None:
        return None
    return _blocker(
        "pending_child",
        f"task {task_id} still has open child task {child['id']}; "
        "finish or close it before final review",
        task_id=task_id,
        child_task_id=child["id"],
        child_status=child["status"],
        workflow_id=workflow_id,
    )


def _running_workflow_blocker(conn: sqlite3.Connection, task_id: str,
                              exclude_workflow_id: str | None):
    running = _running_workflow(conn, task_id, exclude_workflow_id)
    if running is None:
        return None
    return _blocker(
        "workflow_running",
        f"task {task_id} still has a running workflow {running['id']}; "
        "terminate it before final review",
        task_id=task_id,
        workflow_id=running["id"],
        status="running",
    )


def _child_and_board_blockers(conn: sqlite3.Connection, task_id: str,
                              workflow_id: str | None, *,
                              require_decided: bool) -> list[ReadinessBlocker]:
    """Shared child-then-board sequence; only the board depth differs by phase."""
    blockers: list[ReadinessBlocker] = []
    child = _pending_child_blocker(conn, task_id, workflow_id)
    if child is not None:
        blockers.append(child)
    from . import quality_reviews
    pending = quality_reviews.pending(conn, task_id)
    if pending:
        blockers.append(_blocker(
            "quality_review_pending", f"决策与复核尚未完成 · {pending['title']}",
            task_id=task_id, review_id=pending["id"], assignee=pending["assignee"]))
    blockers.extend(_board_blockers(
        conn, task_id, require_decided=require_decided))
    return blockers


def _sibling_steps_blocker(conn: sqlite3.Connection, workflow_id: str):
    wf = conn.execute(
        "SELECT definition_json FROM workflows WHERE id=?", (workflow_id,)
    ).fetchone()
    if wf is None:
        return None
    from . import slice_state
    statuses = slice_state.readiness_statuses(conn, workflow_id)
    if statuses is None:
        # Legacy fixture / pre-v5 rows: no canonical Slices to read yet.
        statuses = [
            {"step_id": row["step_id"], "status": row["status"]}
            for row in conn.execute(
                "SELECT step_id, status FROM workflow_steps WHERE workflow_id=? "
                "ORDER BY rowid", (workflow_id,)).fetchall()
        ]
    remaining = [
        step for step in statuses
        if step["status"] not in STEP_DONE
    ]
    if not remaining:
        return None
    return _blocker(
        "sibling_steps_incomplete",
        "workflow still has incomplete steps: "
        + ", ".join(f"{step['step_id']} ({step['status']})" for step in remaining),
        workflow_id=workflow_id,
        steps=remaining,
    )


def _has_confirmed_brief_acceptance(conn: sqlite3.Connection,
                                    task_id: str) -> bool:
    row = conn.execute(
        "SELECT clarification_status, intent_brief_json FROM tasks WHERE id=?",
        (task_id,)).fetchone()
    if row is None or str(row["clarification_status"] or "") != "confirmed":
        return False
    brief = jloads(row["intent_brief_json"] or "", {})
    return isinstance(brief, dict) and bool(brief.get("acceptance"))


def _rework_verification_blocker(conn: sqlite3.Connection, task_id: str,
                                 workflow_id: str | None):
    """#481: after final-review rejection, block return to final review until
    every targeted physical Slice is re-done and new passing engine Acceptance
    Evidence is bound to the latest immutable candidate version."""
    try:
        from . import rework
        info = rework.readiness_blocker(conn, task_id, workflow_id)
    except Exception:  # noqa: BLE001 —— legacy fixtures without rework tables
        return None
    if info is None:
        return None
    evidence = dict(info.get("evidence") or {})
    evidence.setdefault("task_id", task_id)
    evidence.setdefault("workflow_id", workflow_id)
    return _blocker(info["code"], info["message"], **evidence)


def _verifier_acceptance_blocker(conn: sqlite3.Connection, task_id: str,
                                  workflow_id: str | None):
    """Standard/strict: independent AI verifier acceptance before human review.

    A workflow that declares an independent verifier_role (or a confirmed brief
    with acceptance) may enter final review only when the engine recorded
    passing Acceptance Evidence bound to the latest immutable candidate and the
    approved revision/rules. Implementer self-reports are Agent Evidence only
    and cannot satisfy this gate.
    """
    if not workflow_id:
        return None
    try:
        row = conn.execute(
            "SELECT weight FROM workflows WHERE id=?", (workflow_id,)
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    if row is None:
        return None
    from . import weights as weights_service

    weight = weights_service.normalize(row["weight"])
    if weight not in ("standard", "strict"):
        return None
    from . import roles as roles_service

    declared_verifiers: set[str] = set()
    for table, column in (("workflow_steps", "reviewer"),
                          ("workflow_slices", "verifier_role")):
        try:
            rows = conn.execute(
                f"SELECT DISTINCT {column} FROM {table} WHERE workflow_id=? "
                f"AND {column} IS NOT NULL AND TRIM({column})<>''",
                (workflow_id,)).fetchall()
        except sqlite3.OperationalError:
            rows = []
        declared_verifiers.update(
            str(row[column]).strip() for row in rows
            if str(row[column] or "").strip())
    has_verifier = bool({
        slug for slug in declared_verifiers
        if slug not in roles_service.RESERVED_SLUGS
    })
    if not has_verifier:
        return _blocker(
            "verifier_acceptance_missing",
            f"{weight} workflow {workflow_id} requires an independent AI "
            "verifier step before final review",
            task_id=task_id, workflow_id=workflow_id, weight=weight,
            reason="no_verifier_coverage")
    try:
        candidate = conn.execute(
            "SELECT candidate_version_id, slice_id FROM candidate_versions "
            "WHERE workflow_id=? "
            "ORDER BY created_at DESC, candidate_version_id DESC LIMIT 1",
            (workflow_id,)).fetchone()
    except sqlite3.OperationalError:
        candidate = None
    if candidate is None:
        return _blocker(
            "verifier_acceptance_missing",
            f"{weight} workflow {workflow_id} requires passing independent AI "
            "verifier Acceptance Evidence bound to an immutable candidate "
            "version before final review",
            task_id=task_id, workflow_id=workflow_id, weight=weight)
    from . import evidence_release
    from ..util import ConflictError

    try:
        evidence_release._evaluate_release(
            conn, workflow_id, str(candidate["candidate_version_id"]),
            candidate["slice_id"])
    except (ConflictError, LookupError) as exc:
        return _blocker(
            "verifier_acceptance_missing",
            f"{weight} workflow {workflow_id} requires passing independent AI "
            "verifier Acceptance Evidence bound to the latest candidate "
            f"version, approved revision and acceptance rules: {exc}",
            task_id=task_id, workflow_id=workflow_id, weight=weight,
            candidate_version_id=str(candidate["candidate_version_id"]),
            detail=str(exc))
    return None


def evaluate_task_readiness(
    conn: sqlite3.Connection,
    task_id: str,
    phase: ReadinessPhase,
    *,
    workflow_id: str | None = None,
    exclude_workflow_id: str | None = None,
) -> TaskReadiness:
    """Return the phase's blockers, in the exact order callers rely on.

    Read-only: never writes or commits. ``workflow_id`` narrows child-task
    checks to one execution (defaults to the latest workflow);
    ``exclude_workflow_id`` lets acceptance ignore the workflow being accepted.
    """
    phase = ReadinessPhase(phase)
    task = conn.execute(
        "SELECT status, issue_board_enabled FROM tasks WHERE id=?", (task_id,)
    ).fetchone()
    if task is None:
        blockers = [_blocker("task_missing", f"task {task_id} not found",
                             task_id=task_id)]
        return TaskReadiness(phase=phase, blockers=tuple(blockers))

    latest = _latest_workflow(conn, task_id)
    latest_id = latest["id"] if latest is not None else None
    scoped_id = workflow_id or latest_id
    blockers: list[ReadinessBlocker] = []

    if phase is ReadinessPhase.ENTER_REVIEW:
        if task["status"] not in ("in_progress", "todo"):
            blockers.append(_blocker(
                "task_not_in_progress",
                f"task {task_id} is not in progress",
                task_id=task_id, status=task["status"]))
        blockers.extend(_task_wait_blockers(conn, task_id))
        blockers.extend(_child_and_board_blockers(
            conn, task_id, scoped_id, require_decided=False))
        if latest is not None and latest["status"] != "done":
            blockers.append(_blocker(
                "workflow_not_done",
                f"workflow {latest['id']} is not done",
                task_id=task_id, workflow_id=latest["id"],
                status=latest["status"]))
        elif latest is not None:
            rework_blocker = _rework_verification_blocker(
                conn, task_id, str(latest["id"]))
            if rework_blocker is not None:
                blockers.append(rework_blocker)
            verified = _verifier_acceptance_blocker(
                conn, task_id, str(latest["id"]))
            if verified is not None:
                blockers.append(verified)
    else:
        running = _running_workflow_blocker(
            conn, task_id, exclude_workflow_id)
        if running is not None:
            blockers.append(running)
        blockers.extend(_child_and_board_blockers(
            conn, task_id, scoped_id, require_decided=True))
        if phase in (ReadinessPhase.FINAL_REVIEW, ReadinessPhase.ACCEPTANCE):
            rework_blocker = _rework_verification_blocker(
                conn, task_id, scoped_id)
            if rework_blocker is not None:
                blockers.append(rework_blocker)
            verified = _verifier_acceptance_blocker(conn, task_id, scoped_id)
            if verified is not None:
                blockers.append(verified)
        if phase is ReadinessPhase.ACCEPTANCE and scoped_id:
            siblings = _sibling_steps_blocker(conn, scoped_id)
            if siblings is not None:
                blockers.append(siblings)
        # 放行/终验前必须能看到核心交付件覆盖：源码/设计/测试/运行说明。
        from . import deliverables as deliverables_service

        for blocker in deliverables_service.deliverable_blockers(
                conn, task_id, workflow_id=scoped_id):
            blockers.append(_blocker(
                blocker.code, blocker.message, task_id=task_id,
                **blocker.evidence))

    return TaskReadiness(phase=phase, blockers=tuple(blockers))
