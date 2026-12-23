"""One escalation per blocker (#307).

The escalation object is the blocker, not the mention activity.  A blocker is
identified by ``(task_id, parent_step_id when present, normalized blocker
fingerprint)``; the fingerprint is a coarse *reason class* (provider limit,
concurrency, budget, permission, platform defect, ...), while the exact
``reason_hash`` stays on the record so a changed reason still re-alerts (#304)
without opening a second card.

One open HumanTodo exists per blocker key.  A second or third sender JOINS the
existing escalation: its contribution and evidence are folded into the row's
``context``/``evidence_refs`` instead of creating another card.  HumanTodo is
still keyed by ``(object_type, object_id, action)``; this module only chooses
an ``object_id`` that encodes the blocker key.

Routing:

* **L2** — a human decision is needed.  The todo is ``l2_request`` and appears
  in the human inbox.
* **L3** — a platform defect that ops should fix.  The todo is ``l3_ops`` and
  is visible on the governance ``/human-todos`` surface but *not* in the human
  inbox (the cutover already excludes L3 from the inbox adapter).

An agent-originated L2 escalation must carry at least one structured evidence
reference from the sender's own run (failure class plus log-tail reference, or
an equivalent run-scoped ref).  A bare HTTP 409 transcript is rejected with a
structured :class:`BlockerEscalationError`; if the report describes a platform
defect it is routed to L3 instead.
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone

from ..util import jdumps, now_iso
from . import human_todo_sources, human_todos, ledger
from . import starvation

#: Escalation level values.
L2 = "l2"
L3 = "l3"

#: Object type / action used for every blocker escalation todo.
OBJECT_TYPE = "blocker"
ACTION = "escalate"
PROVENANCE = "blocker_escalation"

#: canonical failure classes assigned by the platform (see failure_taxonomy).
PLATFORM_FAILURE_CLASSES = frozenset({
    "platform_env", "platform_timeout", "runtime_env_error", "spawn_error",
})

#: Failure classes that are a provider/resource limit rather than a code bug.
PROVIDER_LIMIT_FAILURE_CLASSES = frozenset({
    "quota_exhausted", "rate_limited",
})

#: Reason text that describes a platform/ops defect (not a human decision).
_PLATFORM_REASON_RE = re.compile(
    r"platform[\s_-]*(?:defect|bug|error|failure)|"
    r"runtime[\s_-]*env|"
    r"spawn[\s_-]*error|"
    r"infrastructure|"
    r"anvil[\s_-]*bug",
    re.IGNORECASE,
)

#: A bare HTTP conflict transcript (the incident's "three agents quote each
#: other's 409s") is not evidence.
_HTTP_CONFLICT_RE = re.compile(r"\b409\b|http[\s_-]*conflict", re.IGNORECASE)

_MAX_CONTRIBUTORS = 20
_MAX_HISTORY = 30
_MAX_EVIDENCE = 20


class BlockerEscalationError(ValueError):
    """Structured rejection for an invalid blocker escalation.

    ``as_dict`` is the HTTP adapter's ``detail`` payload, mirroring
    ``evidence.EvidenceResolutionError``.
    """

    def __init__(self, code: str, message: str, *,
                 required: str | None = None,
                 details: dict | None = None) -> None:
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)
        self.required = required
        self.details = dict(details or {})

    def as_dict(self) -> dict:
        payload = {"code": self.code, "message": self.message}
        if self.required:
            payload["required"] = self.required
        if self.details:
            payload["details"] = self.details
        return payload


# ---------------------------------------------------------------------------
# Blocker identity
# ---------------------------------------------------------------------------


def _normalize_reason(reason: str | None) -> str:
    return " ".join(str(reason or "").split()) or "blocked by governance"


def _reason_hash(reason: str | None) -> str:
    return starvation.reason_hash(reason)


def _slug(value: str) -> str:
    text = re.sub(r"[^a-z0-9]+", "_", str(value or "").strip().lower())
    return text.strip("_") or "blocker"


def normalize_fingerprint(reason: str | None,
                          failure_class: str | None = None) -> str:
    """Coarse, stable blocker class used in the escalation key.

    The fingerprint deliberately ignores the exact message wording so three
    senders reporting the same underlying blocker coalesce onto one card.  The
    exact reason hash is stored separately and still drives re-alerting.
    """
    failure_class = str(failure_class or "").strip().lower()
    if failure_class:
        if failure_class in PROVIDER_LIMIT_FAILURE_CLASSES:
            return "provider_limit"
        if failure_class in PLATFORM_FAILURE_CLASSES:
            return "platform_defect"
        if failure_class.startswith("agent_exit_"):
            return "run_failure"
        return _slug(failure_class)

    text = _normalize_reason(reason)
    if _HTTP_CONFLICT_RE.search(text):
        return "http_conflict_transcript"
    if re.search(r"concurren|parallel|concurrency limit|并发", text, re.I):
        return "concurrency"
    if re.search(r"token budget|daily budget|预算|budget", text, re.I):
        return "budget"
    if re.search(r"\bfrozen\b|\bfreeze\b|冻结", text, re.I):
        return "freeze"
    if (re.search(r"quota|\bTPD\b|429|rate[_\s-]?limit|too many requests",
                  text, re.I)):
        return "provider_limit"
    if re.search(r"permission|forbidden|denied|\b403\b", text, re.I):
        return "permission_denied"
    if _PLATFORM_REASON_RE.search(text):
        return "platform_defect"
    # A genuinely novel blocker keeps its own identity.
    return f"reason:{_reason_hash(text)[:16]}"


def escalation_object_id(task_id: str, parent_step_id: str | None,
                         fingerprint: str) -> str:
    """Stable ``object_id`` for the blocker key (part of the HumanTodo key)."""
    step = str(parent_step_id or "").strip() or "-"
    return f"{task_id}:{step}:{fingerprint}"


def escalation_key(task_id: str, *, parent_step_id: str | None = None,
                   reason: str | None = None,
                   failure_class: str | None = None,
                   fingerprint: str | None = None) -> dict:
    """Return the blocker identity and its HumanTodo key (read-only helper)."""
    fp = str(fingerprint or normalize_fingerprint(reason, failure_class))
    object_id = escalation_object_id(task_id, parent_step_id, fp)
    return {
        "task_id": str(task_id),
        "parent_step_id": str(parent_step_id or "").strip() or None,
        "blocker_fingerprint": fp,
        "object_type": OBJECT_TYPE,
        "object_id": object_id,
        "action": ACTION,
        "key": [OBJECT_TYPE, object_id, ACTION],
    }


# ---------------------------------------------------------------------------
# Evidence
# ---------------------------------------------------------------------------


def _nested_log_ref(ref: dict) -> dict:
    nested = ref.get("failure_log_tail_ref") or ref.get("log_tail_ref")
    return nested if isinstance(nested, dict) else {}


def _has_log_location(ref: dict, nested: dict) -> bool:
    for source in (ref, nested):
        if source.get("log_path") or source.get("url"):
            return True
        if source.get("offset") is not None:
            return True
    return False


def _has_sender_run_evidence(refs: list, expected_run_id: str | None) -> bool:
    """Whether any ref is structured and attributable to the sender's run."""
    for ref in refs:
        if not isinstance(ref, dict):
            continue
        nested = _nested_log_ref(ref)
        ref_run = ref.get("run_id") or nested.get("run_id")
        if expected_run_id:
            if str(ref_run or "") != str(expected_run_id):
                continue
        elif not ref_run:
            # Without a run context we still accept a ref that names the run
            # it came from; an anonymous dict is not "from the sender's run".
            continue
        has_class = bool(ref.get("failure_class") or nested.get("failure_class"))
        has_log = _has_log_location(ref, nested)
        kind = str(ref.get("kind") or "").strip().lower()
        if has_class or has_log or kind in (
                "run_failure", "run_log", "failure_class", "blockage_record"):
            return True
    return False


def _implicit_evidence(failure_class: str | None,
                       failure_log_tail_ref: dict | None,
                       run_id: str | None,
                       reason_hash: str) -> dict | None:
    if not failure_class and not failure_log_tail_ref:
        return None
    ref = {
        "kind": "run_failure" if failure_class else "run_log",
        "reason_hash": reason_hash,
    }
    if failure_class:
        ref["failure_class"] = str(failure_class)
    if isinstance(failure_log_tail_ref, dict):
        ref["failure_log_tail_ref"] = dict(failure_log_tail_ref)
        if failure_log_tail_ref.get("run_id"):
            ref["run_id"] = str(failure_log_tail_ref["run_id"])
    if run_id:
        ref.setdefault("run_id", str(run_id))
    return ref


def _looks_like_platform_defect(reason: str | None,
                                failure_class: str | None) -> bool:
    fc = str(failure_class or "").strip().lower()
    if fc in PLATFORM_FAILURE_CLASSES:
        return True
    return bool(_PLATFORM_REASON_RE.search(_normalize_reason(reason)))


def _merge_dicts(existing: list, new: list) -> list:
    """Order-preserving, JSON-identity dedupe with a bounded tail."""
    seen: set[str] = set()
    out: list = []
    for item in [*existing, *new]:
        try:
            sig = json.dumps(item, sort_keys=True, default=str, ensure_ascii=False)
        except (TypeError, ValueError):
            continue
        if sig in seen:
            continue
        seen.add(sig)
        out.append(item)
    return out[-_MAX_EVIDENCE:]


# ---------------------------------------------------------------------------
# Todo plumbing
# ---------------------------------------------------------------------------


def _task_info(conn: sqlite3.Connection, task_id: str) -> dict:
    row = conn.execute(
        "SELECT id, title, type, status, parent_id, parent_step_id, "
        "       parent_workflow_id, assignee FROM tasks WHERE id=?",
        (str(task_id),)).fetchone()
    return dict(row) if row is not None else {"id": str(task_id)}


def _existing_context(todo) -> dict:
    return todo.context if isinstance(todo.context, dict) else {}


def _contribution_signature(entry: dict) -> tuple:
    return (
        str(entry.get("sender") or ""),
        str(entry.get("run_id") or ""),
        str(entry.get("reason_hash") or ""),
        str(entry.get("failure_class") or ""),
        str(entry.get("level") or ""),
    )


def _append_contributor(contributors: list, entry: dict) -> list:
    """Append a sender contribution, refreshing an identical one in place."""
    sig = _contribution_signature(entry)
    for existing in contributors:
        if isinstance(existing, dict) and _contribution_signature(existing) == sig:
            existing.update(entry)
            return contributors[-_MAX_CONTRIBUTORS:]
    contributors.append(entry)
    return contributors[-_MAX_CONTRIBUTORS:]


def _history_event(entry: dict) -> dict:
    return {"at": entry.get("at"), "actor": entry.get("sender"),
            "level": entry.get("level"), "text": entry.get("reason")}


def _object_id_for(task_info: dict, parent_step_id: str | None,
                   fingerprint: str) -> str:
    return escalation_object_id(task_info["id"], parent_step_id, fingerprint)


def _level_for(reason: str, failure_class: str | None,
               requested: str | None) -> str:
    requested = str(requested or "").strip().lower()
    if requested in (L2, L3):
        return requested
    if requested:
        raise BlockerEscalationError(
            "invalid_level",
            f"unknown escalation level {requested!r}; expected 'l2' or 'l3'",
            required="l2|l3",
            details={"level": requested})
    return L3 if _looks_like_platform_defect(reason, failure_class) else L2


def _todo_fields(*, level: str, task_info: dict, parent_step_id: str | None,
                 fingerprint: str, object_id: str, reason: str,
                 reason_hash: str, failure_class: str | None,
                 log_ref: dict | None, run_id: str | None, sender: str,
                 contributors: list, history: list, evidence_refs: list,
                 detail_extra: dict | None = None) -> dict:
    title = str(task_info.get("title") or task_info.get("id") or "task")
    count = len(contributors)
    detail = (f"父步骤 {parent_step_id} · " if parent_step_id else "")
    detail += f"{failure_class or fingerprint} · {count} 位贡献者 · {reason[:160]}"
    context = {
        "task_id": str(task_info["id"]),
        "parent_step_id": parent_step_id,
        "parent_id": task_info.get("parent_id"),
        "parent_workflow_id": task_info.get("parent_workflow_id"),
        "delegation_child_id": (
            str(task_info["id"])
            if str(task_info.get("type") or "") == "delegation" else None),
        "task_type": task_info.get("type"),
        "blocker_fingerprint": fingerprint,
        "blocker_object_id": object_id,
        "reason": reason,
        "reason_hash": reason_hash,
        "level": level,
        "failure_class": failure_class,
        "failure_log_tail_ref": log_ref,
        "run_id": run_id,
        "sender": sender,
        "contributors": contributors,
        "history": history,
        "detail": detail,
    }
    if detail_extra:
        context.update(detail_extra)
    kind = human_todos.HumanTodoKind.L2_REQUEST if level == L2 else (
        human_todos.HumanTodoKind.L3_OPS)
    return {
        "kind": kind,
        "source": PROVENANCE,
        "blocking": level == L2,
        "title": (f"阻塞升级：{title}" if level == L2
                  else f"平台阻塞：{title}"),
        "context": context,
        "expected_action": ("判断是否需要人工介入并解除阻塞" if level == L2
                            else "由运维修复平台缺陷"),
        "evidence_refs": evidence_refs,
        "provenance": f"{PROVENANCE}:{level}",
        "task_id": str(task_info["id"]),
    }


# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------


def escalate(conn: sqlite3.Connection, task_id: str,
             sender: str | None = None, reason: str | None = None, *,
             level: str | None = None,
             parent_step_id: str | None = None,
             failure_class: str | None = None,
             failure_log_tail_ref: dict | None = None,
             log_ref: dict | None = None,
             evidence_refs: list | None = None,
             evidence: list | None = None,
             run_id: str | None = None,
             fingerprint: str | None = None,
             require_evidence: bool | None = None,
             extra_context: dict | None = None,
             now: str | None = None) -> dict:
    """Create or join the one open escalation for this blocker.

    Returns the todo, whether it was newly created (``joined`` is the inverse)
    and the blocker identity.  The caller owns the transaction.

    ``require_evidence`` defaults to True for agent senders (anything other
    than ``system``/``human``) and to False for the system/human paths.
    """
    task_info = _task_info(conn, str(task_id))
    if not task_info.get("id"):
        raise BlockerEscalationError(
            "task_not_found", f"task {task_id!r} does not exist",
            details={"task_id": str(task_id)})

    reason = _normalize_reason(reason)
    reason_hash = _reason_hash(reason)
    failure_class = str(failure_class or "").strip() or None
    if not isinstance(failure_log_tail_ref, dict):
        failure_log_tail_ref = log_ref if isinstance(log_ref, dict) else None
    if evidence_refs is None:
        evidence_refs = evidence
    run_id = str(run_id or "").strip() or None

    sender = str(sender or "system").strip() or "system"
    if require_evidence is None:
        require_evidence = sender not in ("system", "human")

    requested_level = str(level or "").strip().lower() or None
    effective_level = _level_for(reason, failure_class, requested_level)

    # Build the evidence set: explicit refs plus the implicit
    # (failure_class + log tail) reference.
    raw_refs = evidence_refs or []
    if isinstance(raw_refs, dict):
        raw_refs = [raw_refs]
    refs = [dict(item) for item in raw_refs if isinstance(item, dict)]
    implicit = _implicit_evidence(
        failure_class, failure_log_tail_ref, run_id, reason_hash)
    if implicit is not None:
        refs.insert(0, implicit)

    if effective_level == L2 and require_evidence:
        if not _has_sender_run_evidence(refs, run_id):
            platform = _looks_like_platform_defect(reason, failure_class)
            if platform:
                # A platform defect that needs ops is L3, not a rejected L2.
                effective_level = L3
            else:
                raise BlockerEscalationError(
                    "insufficient_evidence",
                    "L2 escalation requires structured evidence from the "
                    "sender's own run (failure class plus log-tail reference, "
                    "or an equivalent run-scoped evidence ref); a bare HTTP "
                    "409 transcript is not sufficient",
                    required=("failure class plus log-tail reference "
                              "(or an equivalent structured evidence ref)"),
                    details={
                        "reason_kind": (
                            "http_conflict_transcript"
                            if _HTTP_CONFLICT_RE.search(reason)
                            else "missing_run_evidence"),
                        "sender": sender,
                        "run_id": run_id,
                    })

    step = str(parent_step_id or task_info.get("parent_step_id")
               or "").strip() or None
    fingerprint = str(fingerprint or "").strip() or normalize_fingerprint(
        reason, failure_class)
    object_id = _object_id_for(task_info, step, fingerprint)

    existing = human_todos.get(conn, (OBJECT_TYPE, object_id, ACTION))
    if existing is not None and existing.state in (
            human_todos.HumanTodoState.EXPIRED,
            human_todos.HumanTodoState.SUPERSEDED):
        # Terminal rows never reopen; this is a fresh occurrence under a fresh
        # key so the new escalation is still visible.
        object_id = f"{object_id}:r{int(datetime.now(timezone.utc).timestamp())}"
        existing = None
    existing_ctx = _existing_context(existing) if existing is not None else {}

    contributors = list(existing_ctx.get("contributors") or [])
    # Bound the evidence merged onto the todo; refs already belong to the
    # blocker, not to a single mention.
    merged_evidence = _merge_dicts(
        list(existing.evidence_refs if existing is not None else []), refs)

    stamp = now or now_iso()
    contribution = {
        "sender": sender,
        "run_id": run_id,
        "at": stamp,
        "level": effective_level,
        "reason": reason,
        "reason_hash": reason_hash,
        "failure_class": failure_class,
        "evidence": refs[:_MAX_EVIDENCE],
    }
    contributors = _append_contributor(contributors, contribution)

    history = list(existing_ctx.get("history") or [])
    event = _history_event(contribution)
    last = history[-1] if history else None
    if not isinstance(last, dict) or (
            last.get("actor"), last.get("level"), last.get("text")) != (
            event["actor"], event["level"], event["text"]):
        history.append(event)
        history = history[-_MAX_HISTORY:]

    fields = _todo_fields(
        level=effective_level, task_info=task_info, parent_step_id=step,
        fingerprint=fingerprint, object_id=object_id, reason=reason,
        reason_hash=reason_hash, failure_class=failure_class,
        log_ref=failure_log_tail_ref, run_id=run_id, sender=sender,
        contributors=contributors, history=history,
        evidence_refs=merged_evidence, detail_extra=extra_context)

    created = existing is None
    reopen = (existing is not None
              and existing.state is human_todos.HumanTodoState.RESOLVED)
    todo = human_todos.upsert(
        conn, OBJECT_TYPE, object_id, ACTION, fields["kind"],
        source=fields["source"],
        blocking=fields["blocking"], title=fields["title"],
        context=fields["context"], expected_action=fields["expected_action"],
        evidence_refs=fields["evidence_refs"],
        provenance=fields["provenance"], task_id=fields["task_id"],
        reopen=reopen, now=stamp)

    ledger.emit_audit(
        conn, role_slug=(None if sender in ("system", "human") else sender),
        task_id=str(task_info["id"]), action="blocker.escalated",
        payload=jdumps({
            "object_id": object_id,
            "level": effective_level,
            "blocker_fingerprint": fingerprint,
            "parent_step_id": step,
            "reason_hash": reason_hash,
            "failure_class": failure_class,
            "run_id": run_id,
            "sender": sender,
            "joined": not created,
            "contributor_count": len(contributors),
            "evidence_count": len(merged_evidence),
        }), now=stamp)

    return {
        "todo": todo.as_dict(),
        "todo_id": todo.id,
        "key": [OBJECT_TYPE, object_id, ACTION],
        "object_id": object_id,
        "blocker_fingerprint": fingerprint,
        "parent_step_id": step,
        "level": effective_level,
        "created": created,
        "joined": not created,
        "contributors": len(contributors),
        "evidence_count": len(merged_evidence),
        "reason_hash": reason_hash,
    }


def escalate_from_record(conn: sqlite3.Connection, task_id: str,
                         record: dict | None, *, now: str | None = None) -> dict | None:
    """Create/refresh the human escalation for a #304 blockage record.

    Used by the scheduler's blockage alert path.  The record itself is
    structured evidence; the system sender does not need a run-scoped ref.
    """
    if not record:
        return None
    reason = str(record.get("reason") or "blocked by governance")
    failure_class = record.get("last_failure_class")
    log_ref = record.get("failure_log_tail_ref")
    reason_hash = str(record.get("reason_hash") or _reason_hash(reason))
    refs: list[dict] = []
    if failure_class or log_ref:
        ref = {
            "kind": "run_failure" if failure_class else "run_log",
            "task_id": str(task_id),
            "failure_class": failure_class,
            "failure_log_tail_ref": log_ref,
            "reason_hash": reason_hash,
        }
        if isinstance(log_ref, dict) and log_ref.get("run_id"):
            ref["run_id"] = str(log_ref["run_id"])
        refs.append(ref)
    else:
        refs.append({
            "kind": "blockage_record",
            "task_id": str(task_id),
            "blocker_fingerprint": record.get("blocker_fingerprint"),
            "reason_hash": reason_hash,
            "gate_blocked_at": record.get("gate_blocked_at"),
        })
    level = L3 if _looks_like_platform_defect(reason, failure_class) else L2
    return escalate(
        conn, str(task_id), sender="system", reason=reason, level=level,
        failure_class=failure_class, failure_log_tail_ref=log_ref,
        evidence_refs=refs,
        run_id=(log_ref or {}).get("run_id") if isinstance(log_ref, dict) else None,
        require_evidence=False, now=now,
        extra_context={
            "blockage_record": {
                "blocker_fingerprint": record.get("blocker_fingerprint"),
                "kind": record.get("kind"),
                "first_seen_at": record.get("first_seen_at"),
                "last_seen_at": record.get("last_seen_at"),
                "reason_hash": reason_hash,
            }})


def resolve_for_task(conn: sqlite3.Connection, task_id: str, *,
                     by: str = "system", note: str | None = None,
                     now: str | None = None) -> int:
    """Resolve every open blocker escalation for a task (blocker cleared)."""
    try:
        rows = conn.execute(
            "SELECT object_id FROM human_todos WHERE object_type=? AND action=? "
            "AND state='open' AND task_id=?",
            (OBJECT_TYPE, ACTION, str(task_id))).fetchall()
    except sqlite3.OperationalError:
        return 0
    resolved = 0
    for row in rows:
        # Business actions close through the catalogue seam, never by row id.
        if human_todo_sources.close(
                conn, "blocker_escalation", object_id=str(row["object_id"]),
                action=ACTION, by=by, note=note or "blocker_cleared", now=now):
            resolved += 1
    return resolved


def get_open(conn: sqlite3.Connection, task_id: str) -> list:
    """Open blocker escalations for a task (read model)."""
    return human_todos.list_todos(
        conn, kinds=[human_todos.HumanTodoKind.L2_REQUEST,
                     human_todos.HumanTodoKind.L3_OPS],
        states=[human_todos.HumanTodoState.OPEN],
        task_id=str(task_id))


def is_blocker_escalation(todo: human_todos.HumanTodo) -> bool:
    """Only this producer owns the generic blocker dismissal action."""
    return (todo.source == PROVENANCE and todo.object_type == OBJECT_TYPE
            and todo.action == ACTION)


def runtime_quota_cards(conn: sqlite3.Connection) -> list:
    """All open provider-limit escalation cards (across runtimes)."""
    cards = []
    for todo in human_todos.list_open(conn):
        if not is_blocker_escalation(todo):
            continue
        context = _existing_context(todo)
        incident = context.get("runtime_quota_incident")
        if (isinstance(incident, dict)
                and str(incident.get("runtime_id") or "").strip()):
            cards.append(todo)
    return cards


def _runtime_quota_cards(conn: sqlite3.Connection, runtime_id: str) -> list:
    """Open provider-limit escalation cards belonging to a runtime incident."""
    runtime_key = str(runtime_id or "").strip()
    if not runtime_key:
        return []
    cards = []
    for todo in runtime_quota_cards(conn):
        context = _existing_context(todo)
        incident = context.get("runtime_quota_incident")
        if (isinstance(incident, dict)
                and str(incident.get("runtime_id") or "") == runtime_key):
            cards.append(todo)
    return cards


def resolve_escalation_todo(conn: sqlite3.Connection, todo_id: str, *,
                            by: str = "system", note: str | None = None,
                            now: str | None = None) -> bool:
    """Close one blocker escalation through the catalogue seam (by row id)."""
    todo = human_todos.get(conn, str(todo_id))
    if todo is None:
        raise LookupError(todo_id)
    if not is_blocker_escalation(todo):
        raise ValueError(
            f"human todo {todo_id} is not a blocker escalation shape")
    return human_todo_sources.close(
        conn, "blocker_escalation", object_id=todo.object_id,
        action=ACTION, by=by, note=note or "blocker_resolved", now=now)


def resolve_runtime_quota_cards(
        conn: sqlite3.Connection, runtime_id: str, *,
        by: str = "system", note: str = "runtime_circuit_resumed",
        now: str | None = None) -> list[str]:
    """Resolve every open provider-limit card for a runtime.

    Runtime quota is runtime-scoped, not task-scoped: resuming the runtime (or
    a successful recovery run) clears all cards left by older incidents of
    that runtime, including cards whose incident row has since been replaced.
    """
    resolved: list[str] = []
    for todo in _runtime_quota_cards(conn, runtime_id):
        if human_todo_sources.close(
                conn, "blocker_escalation", object_id=todo.object_id,
                action=ACTION, by=by, note=note, now=now):
            resolved.append(todo.id)
    return resolved


def supersede_runtime_quota_cards(
        conn: sqlite3.Connection, runtime_id: str, *,
        successor_key: list | tuple, now: str | None = None) -> list[str]:
    """Point older open provider-limit cards at the new incident's card."""
    successor = tuple(str(part) for part in successor_key)
    superseded: list[str] = []
    for todo in _runtime_quota_cards(conn, runtime_id):
        if todo.key == successor:
            continue
        human_todos.supersede(
            conn, todo.id, by_key=successor_key, now=now)
        superseded.append(todo.id)
    return superseded


__all__ = [
    "is_blocker_escalation",
    "ACTION", "BlockerEscalationError", "L2", "L3", "OBJECT_TYPE",
    "PLATFORM_FAILURE_CLASSES", "PROVIDER_LIMIT_FAILURE_CLASSES",
    "escalate", "escalate_from_record", "escalation_key",
    "escalation_object_id", "get_open", "normalize_fingerprint",
    "resolve_escalation_todo",
    "resolve_for_task",
    "resolve_runtime_quota_cards",
    "runtime_quota_cards",
    "supersede_runtime_quota_cards",
]
