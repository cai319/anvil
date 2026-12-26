"""HITL source catalogue: each HumanTodo source is described exactly once.

``SourceDef`` is the single descriptor for a producer category. ``sync``,
the inbox adapter and the vocabulary all read it; a source is never described
independently in three backend files again (spec #311).

Vocabulary note: kinds are plain strings here so this module stays
dependency-free at import time. Every service/db dependency (including
``human_todos`` itself) is imported lazily inside a source body, which keeps
``human_todos -> human_todo_sources`` a one-way import edge.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

# Ownership: the todo is materialized by ``human_todos.sync`` (swept) or
# written by the source's own business action (producer).
SWEPT = "swept"
PRODUCER = "producer"
OWNERSHIPS: frozenset[str] = frozenset({SWEPT, PRODUCER})

#: Display names for pseudo senders (workflow engine / system notices).
SYSTEM_SENDERS = {"workflow": "工作流引擎", "system": "系统"}


@dataclass(frozen=True)
class TodoShape:
    """One ``(kind, object_type, action)`` a source is allowed to produce."""

    # Deliberately a plain ``str`` (not ``HumanTodoKind``): this module stays
    # importable without services/human_todos, which imports it back.
    kind: str
    object_type: str
    action: str
    blocking: bool = True
    inbox_kind: str | None = None

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.kind, self.object_type, self.action)


@dataclass(frozen=True)
class TodoDraft:
    """What a source's ``derive(conn)`` yields for one object."""

    shape: TodoShape
    object_id: str
    title: str = ""
    task_id: str | None = None
    context: Any = None
    evidence_refs: tuple[dict, ...] = ()
    due_at: str | None = None
    expected_action: str = ""


@dataclass(frozen=True)
class InboxProjection:
    """The source-specific half of an inbox item; the adapter adds the rest."""

    item_id: str
    inbox_kind: str
    title: str = ""
    detail: str = ""
    evidence: tuple[dict, ...] = ()
    recommended_default: Any = None
    history: tuple[dict, ...] = ()
    actor: str | None = None
    meta_extra: dict = field(default_factory=dict)


@dataclass(frozen=True)
class SourceDef:
    """The only description of one HumanTodo source."""

    id: str
    ownership: str
    shapes: tuple[TodoShape, ...]
    derive: Callable[..., Any] | None = None
    project: Callable[..., Any] | None = None
    close: Callable[..., Any] | None = None
    terminal: Callable[..., Any] | None = None
    successor: Callable[..., Any] | None = None


# ===========================================================================
# Shared plumbing (lazy imports only)
# ===========================================================================


def _kind_value(todo) -> str:
    kind = getattr(todo, "kind", "")
    return str(getattr(kind, "value", kind) or "")


def _resolve_source(todo) -> str:
    """The canonical source id for a todo (projection-only legacy fallback).

    ``project`` still reads legacy rows, so the column wins, then
    ``context["source"]`` and finally the ``human_todo_sync:`` provenance
    prefix. ``sync`` deliberately does not use this: ownership and terminal
    semantics come from the persisted ``source`` column alone (spec #311).
    """
    column = str(getattr(todo, "source", "") or "")
    if column:
        return column
    context = todo.context if isinstance(todo.context, dict) else {}
    source = context.get("source")
    if source:
        return str(source)
    provenance = str(getattr(todo, "provenance", "") or "")
    return provenance.split(":", 1)[1] if ":" in provenance else ""


def _context(todo) -> dict:
    return todo.context if isinstance(todo.context, dict) else {}


def _actor(context: dict) -> str | None:
    return context.get("role_slug") or context.get("sender")


def _generic_detail(context: dict, todo) -> str:
    return (context.get("detail") or context.get("question")
            or context.get("message") or getattr(todo, "expected_action", "")
            or "")


def _history(context: dict) -> list[dict]:
    """Small folded history (last rejections/events), newest last."""
    recent = context.get("recent_rejections")
    if isinstance(recent, list) and recent:
        return [
            {"at": item.get("at"), "actor": item.get("actor"),
             "text": str(item.get("feedback") or "")[:240]}
            for item in recent[-3:] if isinstance(item, dict)
        ][-3:]
    history = context.get("history")
    if isinstance(history, list):
        return [item for item in history[-3:] if isinstance(item, dict)]
    return []


def _recommended_default(context: dict) -> str | None:
    recommendation = context.get("recommendation")
    if isinstance(recommendation, dict):
        for key in ("recommended_default", "action", "recommended_action"):
            if recommendation.get(key):
                return str(recommendation[key])
    for key in ("recommended_default", "recommended_action"):
        if context.get(key):
            return str(context[key])
    return None


def _context_evidence(todo, context: dict) -> list[dict]:
    refs = [dict(item) for item in getattr(todo, "evidence_refs", ())
            if isinstance(item, dict)]
    if refs:
        return refs[:20]
    from_context = context.get("evidence_refs") or context.get("evidence")
    if isinstance(from_context, list):
        refs = [item for item in from_context if isinstance(item, dict)]
    return refs[:20]


def _finding_evidence(conn: sqlite3.Connection, finding_id: str) -> list[dict]:
    from ..util import jloads

    try:
        row = conn.execute(
            "SELECT evidence_json FROM task_findings WHERE id=?",
            (str(finding_id),)).fetchone()
    except sqlite3.OperationalError:
        return []
    if row is None:
        return []
    return [entry for entry in jloads(row["evidence_json"] or "[]", [])
            if isinstance(entry, dict)]


def _mention_payload(conn: sqlite3.Connection, activity_id: str) -> dict:
    from ..util import jloads

    try:
        row = conn.execute(
            "SELECT payload_json FROM activities WHERE id=?",
            (str(activity_id),)).fetchone()
    except sqlite3.OperationalError:
        return {}
    if row is None:
        return {}
    payload = jloads(row["payload_json"] or "{}", {})
    return payload if isinstance(payload, dict) else {}


def _mention_evidence(conn: sqlite3.Connection, activity_id: str) -> list[dict]:
    payload = _mention_payload(conn, activity_id)
    refs = payload.get("evidence")
    return [entry for entry in (refs or []) if isinstance(entry, dict)]


def _packet_evidence(conn: sqlite3.Connection, object_id: str) -> list[dict]:
    """Evidence recorded on the latest gate packet of a workflow step."""
    from ..util import jloads

    workflow_id, _, step_id = str(object_id).partition(":")
    if not workflow_id or not step_id:
        return []
    try:
        row = conn.execute(
            "SELECT evidence_json FROM gate_packets WHERE workflow_id=? "
            "AND step_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (workflow_id, step_id)).fetchone()
    except sqlite3.OperationalError:
        return []
    if row is None:
        return []
    return [entry for entry in jloads(row["evidence_json"] or "[]", [])
            if isinstance(entry, dict)]


def _workflow_step_evidence(conn: sqlite3.Connection, todo,
                            context: dict) -> list[dict]:
    refs = _context_evidence(todo, context)
    if not refs and getattr(todo, "object_type", "") == "workflow_step":
        refs = _packet_evidence(conn, getattr(todo, "object_id", ""))
    return refs[:20]


def _finding_evidence_for(conn: sqlite3.Connection, todo,
                          context: dict) -> list[dict]:
    refs = _context_evidence(todo, context)
    if not refs:
        refs = _finding_evidence(conn, getattr(todo, "object_id", ""))
    return refs[:20]




def _draft(*, kind: str, object_type: str, action: str, object_id: Any,
           title: str = "", task_id: str | None = None,
           context: dict | None = None, evidence_refs: Iterable[dict] = (),
           expected_action: str = "",
           due_at: str | None = None) -> TodoDraft:
    return TodoDraft(
        shape=TodoShape(kind, object_type, action),
        object_id=str(object_id),
        title=title,
        task_id=task_id,
        context=dict(context or {}),
        evidence_refs=tuple(evidence_refs),
        due_at=due_at,
        expected_action=expected_action,
    )


def _base_projection(conn: sqlite3.Connection, todo, *, item_id: str,
                     inbox_kind: str, evidence: Iterable[dict] | None = None,
                     detail: str | None = None,
                     meta_extra: dict | None = None,
                     title: str | None = None) -> InboxProjection:
    context = _context(todo)
    refs = (list(evidence) if evidence is not None
            else _context_evidence(todo, context))
    return InboxProjection(
        item_id=item_id,
        inbox_kind=inbox_kind,
        title=(title if title is not None
               else str(getattr(todo, "title", "") or "")),
        detail=(detail if detail is not None
                else _generic_detail(context, todo)),
        evidence=tuple(refs),
        recommended_default=_recommended_default(context),
        history=tuple(_history(context)),
        actor=_actor(context),
        meta_extra=dict(meta_extra or {}),
    )


# ===========================================================================
# derive bodies (swept sources)
# ===========================================================================


def _catalog_drafts(conn: sqlite3.Connection, source_id: str):
    """Wait sources are derived once by the Wait Catalog (#477)."""
    from . import wait_catalog

    return wait_catalog.drafts(conn, source_id)


def _derive_slice_decisions(conn: sqlite3.Connection):
    return _catalog_drafts(conn, "slice_decision")




def _derive_decisions(conn: sqlite3.Connection):
    return _catalog_drafts(conn, "decision")


def _derive_gates(conn: sqlite3.Connection):
    return _catalog_drafts(conn, "gate")


def _derive_findings(conn: sqlite3.Connection) -> list[TodoDraft]:
    """v1.87.7: no per-finding inbox cards at any stage.

    Legacy ``finding`` rows stay readable/validatable through the catalogue
    (terminal/project/close), but the inbox only surfaces one board-level
    final summary card per task (see ``_derive_finding_boards``).
    """
    return []




def _derive_finding_boards(conn: sqlite3.Connection):
    return _catalog_drafts(conn, "finding_board")


def _derive_board_drafts(conn: sqlite3.Connection):
    return _catalog_drafts(conn, "board_draft")






def _derive_delegations(conn: sqlite3.Connection):
    return _catalog_drafts(conn, "delegation")


def _derive_task_reviews(conn: sqlite3.Connection):
    return _catalog_drafts(conn, "task_review")


def _derive_clarifications(conn: sqlite3.Connection):
    return _catalog_drafts(conn, "clarification")


def _derive_lessons(conn: sqlite3.Connection) -> list[TodoDraft]:
    from . import memory as memory_service

    try:
        # Only genuine pending submissions become the generic approval card.
        # Consolidation-managed rows are excluded so an ambiguous submission
        # shows up exactly once, as its ``lesson_consolidation`` exception card;
        # a merged submission (status stays pending, lifecycle superseded) is
        # likewise ineligible.
        lesson_rows = conn.execute(
            "SELECT * FROM lessons WHERE status='pending' "
            "AND lifecycle='active' "
            "AND COALESCE(consolidation_state,'')='' "
            "ORDER BY created_at").fetchall()
    except sqlite3.OperationalError:
        lesson_rows = []
    out: list[TodoDraft] = []
    for row in lesson_rows:
        lesson = memory_service.lesson_view(row, conn)
        # ``evaluate_quality`` stamps ``checked_at`` with the current time on
        # every projection. The HITL card snapshot must be stable across sync
        # ticks, otherwise the same open card emits human_todo.updated forever
        # (and buries real audits). Keep the deterministic quality fields only.
        quality = lesson.get("quality")
        if isinstance(quality, dict):
            lesson["quality"] = {
                key: value for key, value in quality.items()
                if key != "checked_at"}
        out.append(_draft(
            object_type="lesson", object_id=lesson["id"], action="approve",
            kind="l1_gate", title=lesson["title"] or "待审批共享经验",
            expected_action="批准或驳回该经验",
            context={"lesson_id": lesson["id"],
                     "tldr": lesson["tldr"],
                     "tags": lesson["tags"],
                     "repo": lesson["repo"],
                     "source_role": lesson["source_role"],
                     "source_task": lesson["source_task"],
                     "lesson": lesson,
                     "role_slug": lesson.get("source_role"),
                     "detail": lesson.get("tldr") or "知识库升格提案"}))
    return out


def _derive_proposals(conn: sqlite3.Connection) -> list[TodoDraft]:
    try:
        proposal_rows = conn.execute(
            "SELECT id, role_slug, field, rationale, created_at FROM proposals "
            "WHERE status='pending' AND COALESCE(kind,'')!='strategy' "
            "ORDER BY created_at").fetchall()
    except sqlite3.OperationalError:
        proposal_rows = []
    out: list[TodoDraft] = []
    for row in proposal_rows:
        detail = f"by {row['role_slug']} · 字段 {row['field']}"
        if row["rationale"]:
            detail += f" · 依据：{str(row['rationale'])[:40]}"
        out.append(_draft(
            object_type="proposal", object_id=row["id"], action="approve",
            kind="l1_gate", title=f"角色自改提案 — {row['field']}",
            expected_action="批准或驳回该提案",
            context={"role_slug": row["role_slug"], "field": row["field"],
                     "rationale": row["rationale"], "detail": detail}))
    return out


def _derive_actions(conn: sqlite3.Connection) -> list[TodoDraft]:
    from . import actions as actions_service

    try:
        cards = actions_service.pending_for_inbox(conn)
    except sqlite3.OperationalError:
        cards = []
    out: list[TodoDraft] = []
    for card in cards:
        detail = f"by {card['role_slug']} · 任务 {card['task_id']}"
        if card.get("reason"):
            detail += f" · {str(card['reason'])[:50]}"
        out.append(_draft(
            object_type="action_card", object_id=card["id"], action="approve",
            kind="l1_gate", title=f"操作申请：{card['label']}",
            task_id=card.get("task_id"), expected_action="执行或拒绝该操作",
            context={"role_slug": card.get("role_slug"),
                     "reason": card.get("reason"), "detail": detail}))
    return out


def _derive_poc_jobs(conn: sqlite3.Connection) -> list[TodoDraft]:
    try:
        poc_rows = conn.execute(
            "SELECT j.id, j.task_id, j.finding_id, j.profile, "
            "       json_extract(j.spec_json, '$.network') AS network, "
            "       j.created_by, j.created_at, t.title "
            "FROM sandbox_jobs j LEFT JOIN tasks t ON t.id=j.task_id "
            "WHERE j.status='waiting_approval' ORDER BY j.created_at"
        ).fetchall()
    except sqlite3.OperationalError:
        poc_rows = []
    out: list[TodoDraft] = []
    for row in poc_rows:
        label = row["title"] or row["finding_id"] or row["id"]
        out.append(_draft(
            object_type="sandbox_job", object_id=row["id"], action="approve",
            kind="l1_gate", title=f"PoC 作业待批准 — {label}",
            task_id=row["task_id"], expected_action="批准或拒绝该 PoC 作业",
            context={"job_id": row["id"], "finding_id": row["finding_id"],
                     "profile": row["profile"], "network": row["network"],
                     "created_by": row["created_by"],
                     "role_slug": row["created_by"],
                     "detail": (f"profile {row['profile']} · "
                                f"network {row['network']} · "
                                f"by {row['created_by']}")}))
    return out


def _derive_rsi_candidates(conn: sqlite3.Connection) -> list[TodoDraft]:
    # Governance follow-ups: human decisions that do not block a task. Only
    # human-actionable states are materialized; automated evaluation/queue
    # stages stay out of the inbox.
    from ..util import jloads
    try:
        rsi_rows = conn.execute(
            "SELECT p.id, p.role_slug, p.status, p.tier, p.created_at, "
            "       e.id AS eval_id, e.verdict, e.held_in_json, "
            "       e.held_out_json, e.cost_json, e.diagnosis_json "
            "FROM proposals p JOIN eval_runs e ON e.id=p.eval_id "
            "WHERE p.kind='strategy' AND p.status='pending' "
            "AND e.verdict='promote' AND e.status='done' ORDER BY p.created_at"
        ).fetchall()
    except sqlite3.OperationalError:
        rsi_rows = []
    out: list[TodoDraft] = []
    for row in rsi_rows:
        held_in = jloads(row["held_in_json"], {})
        held_out = jloads(row["held_out_json"], {})
        diagnosis = jloads(row["diagnosis_json"], {})
        out.append(_draft(
            object_type="rsi_candidate", object_id=row["id"], action="approve",
            kind="l1_gate",
            title=f"角色演化候选 — {row['role_slug']}（评估通过）",
            expected_action="批准或驳回角色演化",
            context={
                "candidate_id": row["id"], "role": row["role_slug"],
                "status": row["status"], "tier": row["tier"],
                "role_slug": row["role_slug"],
                "eval_id": row["eval_id"], "eval_verdict": row["verdict"],
                "held_in": held_in, "held_out": held_out,
                "cost": jloads(row["cost_json"], {}),
                "eval_reason": (diagnosis or {}).get("reason"),
                "detail": (
                    f"评估通过 · held-in Δ{held_in.get('delta', 0)} · "
                    f"held-out Δ{held_out.get('delta', 0)}"),
            }))
    return out


def _derive_runtime_proposals(conn: sqlite3.Connection) -> list[TodoDraft]:
    from ..util import jloads

    try:
        runtime_rows = conn.execute(
            "SELECT id, component_type, component_key, title, severity, status, "
            "       origin, origin_role, summary, proposed_change_md, "
            "       evidence_count, runtime_id, created_at "
            "FROM runtime_proposals WHERE status IN ('draft','open','triaged') "
            "ORDER BY created_at").fetchall()
    except sqlite3.OperationalError:
        runtime_rows = []
    evidence_by_id: dict[str, dict] = {}
    for row in runtime_rows:
        event = conn.execute(
            "SELECT payload_json FROM events "
            "WHERE event_type='runtime_proposal.evidence' AND correlation_id=? "
            "ORDER BY id DESC LIMIT 1", (str(row["id"]),)).fetchone()
        if event is not None:
            payload = jloads(event["payload_json"], {}) or {}
            evidence_by_id[str(row["id"])] = payload.get("evidence") or {}
    out: list[TodoDraft] = []
    for row in runtime_rows:
        evidence = evidence_by_id.get(str(row["id"])) or {}
        audit = evidence.get("audit_row") or {}
        event_row = evidence.get("event_row") or {}
        related_task_id = (evidence.get("task_id") or audit.get("task_id")
                           or event_row.get("task_id"))
        related_task_title = (
            evidence.get("task_title") or (audit.get("payload") or {}).get("title")
            or (evidence.get("task") or {}).get("title"))
        related_task_deleted = False
        if related_task_id:
            task = conn.execute(
                "SELECT title FROM tasks WHERE id=?",
                (str(related_task_id),)).fetchone()
            if task is not None:
                related_task_title = task["title"]
            else:
                related_task_deleted = True
        out.append(_draft(
            object_type="runtime_proposal", object_id=row["id"],
            action="transition", kind="l1_gate",
            title=f"运行时提案 — {row['title']}",
            expected_action="分流、接受或驳回该提案",
            context={"proposal_id": row["id"],
                     "component_type": row["component_type"],
                     "component_key": row["component_key"],
                     "severity": row["severity"], "status": row["status"],
                     "origin": row["origin"], "origin_role": row["origin_role"],
                     "runtime_id": row["runtime_id"], "summary": row["summary"],
                     "proposed_change_md": row["proposed_change_md"],
                     "evidence_count": row["evidence_count"],
                     "related_task_id": (str(related_task_id)
                                         if related_task_id else None),
                     "related_task_title": (str(related_task_title)
                                            if related_task_title else None),
                     "related_task_deleted": related_task_deleted,
                     "role_slug": row["origin_role"],
                     "detail": (f"{row['component_type']} · "
                                f"{row['component_key']} · "
                                f"{row['severity']} · {row['status']}")}))
    return out






def _derive_mention_replies(conn: sqlite3.Connection):
    return _catalog_drafts(conn, "mention_reply")


def _derive_notices(conn: sqlite3.Connection):
    return _catalog_drafts(conn, "notice")


# ===========================================================================
# project bodies
# ===========================================================================


def _project_plain(conn: sqlite3.Connection, todo, *, item_id: str,
                   inbox_kind: str) -> InboxProjection:
    return _base_projection(conn, todo, item_id=item_id,
                            inbox_kind=inbox_kind)


def _simple_project(prefix: str, inbox_kind: str | None = None):
    """A projector for ``<prefix>:<object_id>`` with the usual inbox kind."""
    kind = inbox_kind or prefix

    def project(conn, todo) -> InboxProjection:
        return _project_plain(
            conn, todo, item_id=f"{prefix}:{todo.object_id}", inbox_kind=kind)

    return project


def _project_decision_packet(conn, todo) -> InboxProjection:
    context = _context(todo)
    return _base_projection(
        conn, todo, item_id=f"decision:{todo.object_id}", inbox_kind="decision",
        evidence=_workflow_step_evidence(conn, todo, context))


def _project_quality_review(conn, todo) -> InboxProjection:
    return _base_projection(conn, todo, item_id=f"quality_review:{todo.object_id}",
                            inbox_kind="quality_review")


def _project_gate(conn, todo) -> InboxProjection:
    context = _context(todo)
    return _base_projection(
        conn, todo, item_id=f"gate:{todo.object_id}", inbox_kind="gate",
        evidence=_workflow_step_evidence(conn, todo, context))


def _project_finding(conn, todo) -> InboxProjection:
    context = _context(todo)
    return _base_projection(
        conn, todo, item_id=f"finding_item:{todo.object_id}",
        inbox_kind="finding",
        evidence=_finding_evidence_for(conn, todo, context))


_project_decision = _project_decision_packet

_project_slice_decision = _simple_project("slice_decision")
# Keep the legacy ``finding:<task_id>`` item-id prefix for confirmation/dedup
# compatibility, but expose a distinct inbox kind so the UI can tell a board
# from a per-finding card.
_project_finding_board = _simple_project("finding", "finding_board")
_project_board_draft = _simple_project("draft")
_project_delegation = _simple_project("delegation")
_project_task_review = _simple_project("review")
_project_clarification = _simple_project("clarification")
_project_lesson = _simple_project("lesson")


def _project_lesson_consolidation(conn, todo) -> InboxProjection:
    """One exception card per ambiguous consolidation cluster (L5, #324).

    The title/detail/meta all come from the decision payload written by
    ``lesson_consolidation.record_review_todo``; the frontend reuses the
    existing ``lesson`` inbox card, so no new inbox kind is introduced.
    """
    context = _context(todo)
    cluster_id = str(context.get("cluster_id") or todo.object_id)
    submission_id = str(context.get("submission_id") or "")
    submission_title = str(context.get("submission_title") or "")
    repo = str(context.get("repo") or "")
    score = context.get("score")
    candidate_ids = [str(item) for item in (context.get("candidate_ids") or [])]
    supersede_ids = [str(item) for item in (context.get("supersede_ids") or [])]
    raw_fields = context.get("merged_fields")
    merged_fields = dict(raw_fields) if isinstance(raw_fields, dict) else {}
    reason = str(context.get("reason") or "")

    parts: list[str] = []
    if submission_title:
        parts.append(f"提交：{submission_title}")
    if reason:
        parts.append(reason)
    if isinstance(score, (int, float)):
        parts.append(f"相似度 {float(score):.3f}")
    if candidate_ids:
        parts.append(f"候选经验 {len(candidate_ids)} 条")
    if supersede_ids:
        parts.append("拟替换 " + ", ".join(supersede_ids))
    if merged_fields:
        parts.append("拟合并字段 " + ", ".join(sorted(merged_fields)))
    detail = " · ".join(parts) or _generic_detail(context, todo) or (
        "相似经验需要人工确认合并或替换")

    meta = {
        "cluster": {
            "cluster_id": cluster_id,
            "submission_id": submission_id,
            "submission_title": submission_title,
            "repo": repo,
            "reason": reason,
            "score": score,
            "candidate_ids": candidate_ids,
            "supersede_ids": supersede_ids,
            "merged_fields": merged_fields,
        },
    }
    if repo:
        meta["repo"] = repo
    return _base_projection(
        conn, todo, item_id=f"lesson_consolidation:{todo.object_id}",
        inbox_kind="lesson", detail=detail, meta_extra=meta,
        title=str(getattr(todo, "title", "") or "") or (
            f"经验整合例外 — {cluster_id}"))


_project_proposal = _simple_project("proposal")
_project_action = _simple_project("action")
_project_rsi_candidate = _simple_project("rsi_candidate")
_project_runtime_proposal = _simple_project("runtime_proposal")
_project_poc_job = _simple_project("poc_job")


def _project_mention(conn, todo, *, notice: bool) -> InboxProjection:
    from . import mention_intent

    context = _context(todo)
    payload = _mention_payload(conn, todo.object_id)
    message = str(payload.get("message") or "")
    sender = _actor(context)
    clarification_status = None
    if todo.task_id:
        row = conn.execute(
            "SELECT clarification_status FROM tasks WHERE id=?",
            (todo.task_id,)).fetchone()
        if row is not None:
            clarification_status = row["clarification_status"]
    resolved = mention_intent.resolve(
        payload, message, clarification_status=clarification_status,
        sender=sender)
    meta: dict = {}
    try:
        activity_id = int(todo.object_id)
    except (TypeError, ValueError):
        activity_id = None
    if activity_id is not None:
        request = conn.execute(
            "SELECT id FROM mention_deliveries WHERE activity_id=? "
            "AND role_slug='human' AND reply_required=1 LIMIT 1",
            (activity_id,)).fetchone()
        if request is not None:
            meta["request_id"] = str(request["id"])
    meta.setdefault("reply_required", resolved.reply_required)
    if "park_run" in payload:
        meta.setdefault("park_run", payload["park_run"])
    if resolved.invalid_question:
        meta.setdefault("invalid_question", resolved.invalid_question)
    is_system = sender in SYSTEM_SENDERS
    if notice:
        detail = ("系统通知，仅告知" if is_system
                  else "仅通知，无需回复")
    else:
        needs_brief = (
            clarification_status == "in_progress"
            and "简报卡" in message
            and ("确认" in message or "跳过" in message))
        detail = (
            "系统通知，请处理" if is_system
            else "请在任务简报卡确认或跳过" if needs_brief
            else "需要你回复后 agent 才继续")
    evidence = _context_evidence(todo, context) or _mention_evidence(
        conn, todo.object_id)
    if notice:
        item_id = f"notification:{todo.task_id}:{todo.object_id}"
        inbox_kind = "notification"
    else:
        item_id = f"mention:{todo.task_id}:{todo.object_id}"
        inbox_kind = "mention"
    return _base_projection(
        conn, todo, item_id=item_id, inbox_kind=inbox_kind,
        evidence=evidence, detail=detail, meta_extra=meta)


def _project_mention_reply(conn, todo) -> InboxProjection:
    return _project_mention(conn, todo, notice=False)


def _project_notice(conn, todo) -> InboxProjection:
    return _project_mention(conn, todo, notice=True)


def _failure_card_meta(conn: sqlite3.Connection, todo) -> dict:
    """#509: read-only auto-remediation progress / runtime recovery meta."""
    from . import retry_gate

    context = _context(todo)
    meta: dict = {}
    auto = retry_gate.auto_remediation_meta(conn, context)
    if auto:
        meta["auto_remediation"] = auto
        meta["read_only"] = bool(auto.get("read_only"))
    recovery = retry_gate.runtime_recovery_meta(conn, context)
    if recovery:
        meta["runtime_recovery"] = recovery
    return meta


def _project_blocker_escalation(conn, todo) -> InboxProjection:
    return _base_projection(
        conn, todo, item_id=f"blocker:{todo.object_id}",
        inbox_kind="blocker", meta_extra=_failure_card_meta(conn, todo))


def _project_rework_escalation(conn, todo) -> InboxProjection:
    context = _context(todo)
    return _base_projection(
        conn, todo, item_id=f"gate:{todo.object_id}", inbox_kind="gate",
        evidence=_workflow_step_evidence(conn, todo, context))


def _project_context_fit_r4(conn, todo) -> InboxProjection:
    return _project_plain(
        conn, todo, item_id=f"context-fit:{todo.object_id}",
        inbox_kind="blocker")


def _project_step_failure(conn, todo) -> InboxProjection:
    return _base_projection(
        conn, todo, item_id=f"step_failure:{todo.object_id}",
        inbox_kind="blocker", meta_extra=_failure_card_meta(conn, todo))


def _project_sla_overdue(conn, todo) -> InboxProjection:
    # Legacy fallback id: the pre-extraction adapter had no explicit branch
    # for this producer source, so the id is ``<kind>:<todo id>``.
    kind = _kind_value(todo)
    return _project_plain(
        conn, todo, item_id=f"{kind}:{todo.id}", inbox_kind="notification")


def _fallback_projection(conn, todo) -> InboxProjection:
    """Defensive shape for NULL/unknown legacy sources.

    Reproduces the pre-S3 generic adapter: the inbox kind is the HumanTodo
    kind and the item id falls back to ``<kind>:<todo id>``. No registered
    source relies on this path.
    """
    kind = _kind_value(todo)
    return _project_plain(
        conn, todo, item_id=f"{kind}:{todo.id}", inbox_kind=kind)


# ===========================================================================
# terminal / successor overrides
# ===========================================================================


def _terminal_row(table: str, *, task_column: str | None = None):
    """Source terminal: the object row is gone and/or its task is terminal.

    The generic task/workflow graph terminal check stays in ``human_todos``;
    this covers the source's own object table (and, when the table carries a
    task link, the task behind it). ``task_column=None`` means the source only
    dies with its own row (spec #311 / S7).
    """

    def terminal(conn: sqlite3.Connection, object_type: str, object_id: str,
                 task_id: str | None) -> str | None:
        select = (f"SELECT {task_column} AS related_id"
                  if task_column else "SELECT 1")
        try:
            row = conn.execute(
                f"{select} FROM {table} WHERE id=?", (str(object_id),)
            ).fetchone()
        except sqlite3.OperationalError:
            return None
        if row is None:
            return "object_missing"
        if task_column:
            from . import human_todos

            related = row["related_id"]
            if related and human_todos._task_is_terminal(conn, str(related)):
                return "task_terminal"
        return None

    return terminal


def _terminal_slice_decision(conn: sqlite3.Connection, object_type: str,
                             object_id: str,
                             task_id: str | None) -> str | None:
    """A slice decision also dies with its workflow (or that workflow's task)."""
    from . import human_todos

    try:
        row = conn.execute(
            "SELECT task_id, workflow_id FROM decision_requests WHERE id=?",
            (str(object_id),)).fetchone()
    except sqlite3.OperationalError:
        return None
    if row is None:
        return "object_missing"
    if row["workflow_id"] and human_todos._workflow_is_terminal(
            conn, str(row["workflow_id"])):
        return "workflow_terminal"
    if row["task_id"] and human_todos._task_is_terminal(
            conn, str(row["task_id"])):
        return "task_terminal"
    return None


def _successor_board_draft(conn: sqlite3.Connection,
                           todo) -> tuple[str, str, str] | None:
    """A newer pending draft of the same (source task, kind) replaced this one."""
    try:
        row = conn.execute(
            "SELECT source_task, kind, status FROM board_drafts WHERE id=?",
            (str(todo.object_id),)).fetchone()
    except sqlite3.OperationalError:
        return None
    if row is None or str(row["status"]) != "pending":
        return None
    newest = conn.execute(
        "SELECT d.id FROM board_drafts d "
        "WHERE d.status='pending' AND d.id<>? "
        "AND COALESCE(d.source_task,'')=COALESCE(?, '') "
        "AND COALESCE(d.kind,'tasks')=COALESCE(?, 'tasks') "
        "ORDER BY d.created_at DESC, d.rowid DESC LIMIT 1",
        (str(todo.object_id), row["source_task"] or "",
         row["kind"] or "tasks")).fetchone()
    if newest is not None:
        return ("board_draft", str(newest["id"]), "approve")
    return None


def _successor_slice_decision(conn: sqlite3.Connection,
                              todo) -> tuple[str, str, str] | None:
    """A superseded decision request points at the decision that replaced it."""
    try:
        row = conn.execute(
            "SELECT state, superseded_by FROM decision_requests WHERE id=?",
            (str(todo.object_id),)).fetchone()
    except sqlite3.OperationalError:
        return None
    if (row is not None and str(row["state"]) == "superseded"
            and row["superseded_by"]):
        return ("decision_request", str(row["superseded_by"]), "answer")
    return None


# ===========================================================================
# catalogue
# ===========================================================================

# Entries are declared in a stable order (swept sources first, then producers);
# ``derive_all`` iterates this order so materialization is deterministic.
SOURCE_CATALOGUE: tuple[SourceDef, ...] = (
    SourceDef(
        id="slice_decision",
        ownership=SWEPT,
        shapes=(TodoShape("l1_gate", "decision_request", "answer",
                          True, "slice_decision"),),
        derive=_derive_slice_decisions,
        project=_project_slice_decision,
        terminal=_terminal_slice_decision,
        successor=_successor_slice_decision),
    SourceDef(
        id="decision",
        ownership=SWEPT,
        shapes=(TodoShape("l1_gate", "workflow_step", "review",
                          True, "decision"),),
        derive=_derive_decisions,
        project=_project_decision),
    SourceDef(
        id="gate",
        ownership=SWEPT,
        shapes=(TodoShape("l1_gate", "workflow_step", "review",
                          True, "gate"),),
        derive=_derive_gates,
        project=_project_gate),
    SourceDef(
        id="finding",
        ownership=SWEPT,
        shapes=(
            TodoShape("l1_gate", "finding", "confirm", True, "finding"),
            TodoShape("l1_gate", "finding", "mark_false_positive",
                      True, "finding"),
            TodoShape("l1_gate", "finding", "request_changes",
                      True, "finding"),
        ),
        derive=_derive_findings,
        project=_project_finding,
        terminal=_terminal_row("task_findings", task_column="task_id")),
    SourceDef(
        id="finding_board",
        ownership=SWEPT,
        shapes=(TodoShape("l1_gate", "finding_board", "confirm_board",
                          True, "finding_board"),),
        derive=_derive_finding_boards,
        project=_project_finding_board),
    SourceDef(
        id="board_draft",
        ownership=SWEPT,
        shapes=(TodoShape("l1_gate", "board_draft", "approve",
                          True, "draft"),),
        derive=_derive_board_drafts,
        project=_project_board_draft,
        terminal=_terminal_row("board_drafts", task_column="source_task"),
        successor=_successor_board_draft),
    SourceDef(
        id="delegation",
        ownership=SWEPT,
        shapes=(TodoShape("l1_gate", "task", "review", True, "delegation"),),
        derive=_derive_delegations,
        project=_project_delegation),
    SourceDef(
        id="task_review",
        ownership=SWEPT,
        shapes=(TodoShape("l1_gate", "task", "review", True, "review"),),
        derive=_derive_task_reviews,
        project=_project_task_review),
    SourceDef(
        id="clarification",
        ownership=SWEPT,
        shapes=(
            TodoShape("l1_gate", "clarification", "confirm_brief",
                      True, "clarification"),
            TodoShape("l1_gate", "clarification", "skip_brief",
                      True, "clarification"),
        ),
        derive=_derive_clarifications,
        project=_project_clarification),
    SourceDef(
        id="lesson",
        ownership=SWEPT,
        shapes=(TodoShape("l1_gate", "lesson", "approve", True, "lesson"),),
        derive=_derive_lessons,
        project=_project_lesson,
        terminal=_terminal_row("lessons")),
    SourceDef(
        id="proposal",
        ownership=SWEPT,
        shapes=(TodoShape("l1_gate", "proposal", "approve",
                          True, "proposal"),),
        derive=_derive_proposals,
        project=_project_proposal,
        terminal=_terminal_row("proposals")),
    SourceDef(
        id="action",
        ownership=SWEPT,
        shapes=(TodoShape("l1_gate", "action_card", "approve",
                          True, "action"),),
        derive=_derive_actions,
        project=_project_action,
        terminal=_terminal_row("action_cards")),
    SourceDef(
        id="poc_job",
        ownership=SWEPT,
        shapes=(TodoShape("l1_gate", "sandbox_job", "approve",
                          True, "poc_job"),),
        derive=_derive_poc_jobs,
        project=_project_poc_job,
        terminal=_terminal_row("sandbox_jobs")),
    SourceDef(
        id="rsi_candidate",
        ownership=SWEPT,
        shapes=(TodoShape("l1_gate", "rsi_candidate", "approve",
                          False, "rsi_candidate"),),
        derive=_derive_rsi_candidates,
        project=_project_rsi_candidate,
        terminal=_terminal_row("proposals")),
    SourceDef(
        id="runtime_proposal",
        ownership=SWEPT,
        shapes=(TodoShape("l1_gate", "runtime_proposal", "transition",
                          False, "runtime_proposal"),),
        derive=_derive_runtime_proposals,
        project=_project_runtime_proposal,
        terminal=_terminal_row("runtime_proposals")),
    SourceDef(
        id="mention_reply",
        ownership=SWEPT,
        shapes=(TodoShape("l2_request", "mention", "reply",
                          True, "mention"),),
        derive=_derive_mention_replies,
        project=_project_mention_reply,
        terminal=_terminal_row("activities", task_column="task_id")),
    SourceDef(
        id="notice",
        ownership=SWEPT,
        shapes=(TodoShape("l4_notice", "mention", "acknowledge_notice",
                          False, "notification"),),
        derive=_derive_notices,
        project=_project_notice,
        terminal=_terminal_row("activities", task_column="task_id")),
    SourceDef(
        id="quality_review",
        ownership=PRODUCER,
        shapes=(TodoShape("l2_request", "quality_review", "handle", False, "quality_review"),),
        project=_project_quality_review,
        terminal=_terminal_row("quality_reviews")),
    SourceDef(
        id="lesson_consolidation",
        ownership=PRODUCER,
        shapes=(TodoShape("l1_gate", "lesson_consolidation", "review",
                          True, "lesson"),),
        project=_project_lesson_consolidation),
    SourceDef(
        id="blocker_escalation",
        ownership=PRODUCER,
        shapes=(
            TodoShape("l2_request", "blocker", "escalate", True, "blocker"),
            TodoShape("l3_ops", "blocker", "escalate", False, None),
        ),
        project=_project_blocker_escalation),
    SourceDef(
        id="rework_escalation",
        ownership=PRODUCER,
        shapes=(
            TodoShape("l1_gate", "workflow_step", "rework_escalation",
                      True, "gate"),
            TodoShape("l1_gate", "task", "rework_escalation", True, "gate"),
        ),
        project=_project_rework_escalation),
    SourceDef(
        id="mention_delivery",
        ownership=PRODUCER,
        shapes=(TodoShape("l3_ops", "mention_delivery", "repair",
                          False, None),)),
    SourceDef(
        id="child_handoff",
        ownership=PRODUCER,
        shapes=(TodoShape("l3_ops", "task", "repair", False, None),)),
    SourceDef(
        id="reconcile_self_heal",
        ownership=PRODUCER,
        shapes=(
            TodoShape("l3_ops", "run", "repair", False, None),
            TodoShape("l3_ops", "workflow", "repair", False, None),
            TodoShape("l3_ops", "task", "repair", False, None),
        )),
    SourceDef(
        id="closeout_repair",
        ownership=PRODUCER,
        shapes=(TodoShape("l3_ops", "task", "repair", False, None),)),
    SourceDef(
        id="run_budget",
        ownership=PRODUCER,
        shapes=(
            TodoShape("l3_ops", "run", "raise_budget", False, None),
            TodoShape("l3_ops", "slice", "raise_budget", False, None),
            TodoShape("l3_ops", "logical_step", "raise_budget", False, None),
        )),
    SourceDef(
        id="step_wake_budget",
        ownership=PRODUCER,
        shapes=(TodoShape("l3_ops", "workflow_step", "escalate", False, None),)),
    SourceDef(
        id="step_failure",
        ownership=PRODUCER,
        shapes=(TodoShape("l2_request", "workflow_step", "escalate",
                          False, "blocker"),),
        project=_project_step_failure),
    SourceDef(
        id="context_fit_r4",
        ownership=PRODUCER,
        shapes=(
            TodoShape("l2_request", "workflow_step", "escalate", False,
                      "blocker"),
            TodoShape("l3_ops", "workflow_step", "escalate", False, None),
        ),
        project=_project_context_fit_r4),
    SourceDef(
        id="sla_overdue",
        ownership=PRODUCER,
        shapes=(TodoShape("l4_notice", "task", "acknowledge_notice",
                          False, "notification"),),
        project=_project_sla_overdue),
)

_BY_ID: dict[str, SourceDef] = {entry.id: entry for entry in SOURCE_CATALOGUE}

# The controlled vocabulary is the union of every declared shape. It must stay
# exactly equal to the pre-catalogue ``human_todos.VOCABULARY``.
VOCABULARY: frozenset[tuple[str, str, str]] = frozenset(
    shape.key
    for entry in SOURCE_CATALOGUE
    for shape in entry.shapes)

_ACTIONABLE_KINDS: frozenset[str] = frozenset({"l1_gate", "l2_request",
                                               "l4_notice"})


def _check_invariants(entries: tuple[SourceDef, ...] = SOURCE_CATALOGUE) -> None:
    """Fail import when a source is under-described.

    Every rule always applies so a malformed shape can never reach the
    catalogue.
    """
    seen_ids: set[str] = set()
    for entry in entries:
        if entry.id in seen_ids:
            raise ValueError(f"duplicate human todo source id {entry.id!r}")
        seen_ids.add(entry.id)
        if entry.ownership not in OWNERSHIPS:
            raise ValueError(
                f"source {entry.id!r} has invalid ownership "
                f"{entry.ownership!r}; expected one of {sorted(OWNERSHIPS)}")
        if not entry.shapes:
            raise ValueError(f"source {entry.id!r} declares no shape")
        seen_shapes: set[tuple[str, str, str]] = set()
        for shape in entry.shapes:
            if shape.key in seen_shapes:
                raise ValueError(
                    f"source {entry.id!r} declares duplicate shape "
                    f"{shape.key}")
            seen_shapes.add(shape.key)
            if shape.kind in _ACTIONABLE_KINDS:
                if not shape.inbox_kind:
                    raise ValueError(
                        f"source {entry.id!r} shape {shape.key} is actionable "
                        "and must declare inbox_kind")
                if entry.project is None:
                    raise ValueError(
                        f"source {entry.id!r} shape {shape.key} is actionable "
                        "and must declare project")
            elif shape.inbox_kind is not None:
                raise ValueError(
                    f"source {entry.id!r} shape {shape.key} is L3 and must "
                    "not declare inbox_kind")
        if entry.ownership == SWEPT and entry.derive is None:
            raise ValueError(
                f"swept source {entry.id!r} must declare derive")


_check_invariants()


def sources() -> tuple[SourceDef, ...]:
    """Every registered source, in deterministic declaration order."""
    return SOURCE_CATALOGUE


def get(source_id: str) -> SourceDef | None:
    """The definition for ``source_id``, or ``None`` when unregistered."""
    return _BY_ID.get(str(source_id))


def derive_all(conn: sqlite3.Connection) -> Iterable[tuple[SourceDef, TodoDraft]]:
    """Yield ``(definition, draft)`` for every swept predicate, in order."""
    for entry in SOURCE_CATALOGUE:
        if entry.derive is None:
            continue
        for draft in entry.derive(conn):
            yield entry, draft


def project(conn: sqlite3.Connection, todo) -> InboxProjection:
    """Project one HumanTodo through its registered source.

    Selection is by the persisted source (column, then legacy context /
    provenance). Unknown or project-less sources use a defensive generic
    fallback so a stale legacy row can never crash the inbox.
    """
    definition = get(_resolve_source(todo))
    if definition is None or definition.project is None:
        return _fallback_projection(conn, todo)
    return definition.project(conn, todo)


def validate(source: str | SourceDef, shape: TodoShape) -> TodoShape:
    """Return the declared shape matching ``(kind, object_type, action)``.

    ``shape`` is matched by key, so a caller may pass just the triple and get
    the declaration (with its ``blocking`` / ``inbox_kind``) back. Raises
    ``ValueError`` when the source is unknown or does not declare the shape.
    """
    definition = get(source) if isinstance(source, str) else source
    if definition is None:
        raise ValueError(f"unknown human todo source {source!r}")
    key = shape.key
    for declared in definition.shapes:
        if declared.key == key:
            return declared
    allowed = sorted(declared.key for declared in definition.shapes)
    raise ValueError(
        f"human todo shape {key} is not declared by source "
        f"{definition.id!r}; declared shapes: {allowed}")


def close(conn: sqlite3.Connection, source_id: str | SourceDef, *,
          object_id: Any, action: str, by: str = "human",
          note: str | None = None, now: str | None = None) -> bool:
    """Close the human todo a business action just completed.

    The catalogue is the single close seam: validate the source and its
    declared ``(kind, object_type, action)`` shape, resolve the keyed todo
    idempotently, then run the descriptor's optional ``close`` side effect.
    An absent or already-closed todo is a no-op, not an error. The caller owns
    the transaction; this helper never commits.
    """
    definition = get(source_id) if isinstance(source_id, str) else source_id
    if definition is None:
        raise ValueError(f"unknown human todo source {source_id!r}")
    action = str(action)
    object_id = str(object_id)
    candidates = [shape for shape in definition.shapes
                  if shape.action == action]
    if not candidates:
        allowed = sorted({shape.action for shape in definition.shapes})
        raise ValueError(
            f"source {definition.id!r} does not declare action {action!r}; "
            f"declared actions: {allowed}")
    from . import human_todos

    todo = None
    for shape in candidates:
        candidate = human_todos.get(
            conn, (shape.object_type, object_id, action))
        if candidate is None:
            continue
        # Validate the persisted row too, so a legacy or mismatched kind can
        # never be closed through the wrong source.
        validate(definition, TodoShape(
            _kind_value(candidate), candidate.object_type, candidate.action))
        todo = candidate
        break
    if todo is None or todo.state is not human_todos.HumanTodoState.OPEN:
        return False
    resolved = human_todos.resolve(
        conn, todo.id, by=str(by or "human"), note=note, now=now)
    if definition.close is not None:
        definition.close(conn, resolved, by=str(by or "human"), note=note)
    return True


def close_open(conn: sqlite3.Connection, *, object_type: str, object_id: Any,
               actions: tuple[str, ...] | list[str] | None = None,
               by: str = "human", note: str | None = None,
               now: str | None = None) -> int:
    """Resolve every open HumanTodo for an object through its persisted source.

    Business actions that complete a wait object (clarification confirmed,
    draft approved, decision recorded, board confirmed, task reviewed) call
    this without naming a source id: the persisted ``source`` column owns the
    close contract, so the catalogue remains the only lifecycle authority.
    The caller owns the transaction.
    """
    from . import human_todos

    sql = ("SELECT id, object_type, object_id, action, kind, source "
           "FROM human_todos WHERE state=? AND object_type=? AND object_id=?")
    params: list = [human_todos.HumanTodoState.OPEN.value,
                    str(object_type), str(object_id)]
    if actions:
        wanted = [str(action) for action in actions]
        sql += " AND action IN (" + ",".join("?" for _ in wanted) + ")"
        params.extend(wanted)
    sql += " ORDER BY id"
    resolved = 0
    for row in conn.execute(sql, params).fetchall():
        source_id = str(row["source"] or "")
        definition = get(source_id)
        if definition is None:
            continue
        shape = TodoShape(str(row["kind"]), str(row["object_type"]),
                          str(row["action"]))
        try:
            validate(definition, shape)
        except ValueError:
            continue
        if close(conn, definition, object_id=row["object_id"],
                 action=row["action"], by=by, note=note, now=now):
            resolved += 1
    return resolved


def supersede_open(conn: sqlite3.Connection, *, object_type: str,
                   object_id: Any, action: str, successor_key: Any,
                   by: str = "system", now: str | None = None) -> bool:
    """Mark the open HumanTodo for a replaced object as superseded."""
    from . import human_todos

    todo = human_todos.get(
        conn, (str(object_type), str(object_id), str(action)))
    if todo is None or todo.state is not human_todos.HumanTodoState.OPEN:
        return False
    definition = get(todo.source)
    if definition is None:
        return False
    try:
        validate(definition, TodoShape(
            todo.kind.value, todo.object_type, todo.action))
    except ValueError:
        return False
    human_todos.supersede(conn, todo.id, by_key=successor_key, now=now)
    return True
