"""Shadow observation for context-fit failures (#382).

The service gathers evidence at a real failure, asks the pure ContextPolicy for
a classification and a proposed remedy, and persists both in the additive
``context_remediations`` ledger plus a ``context.fit_classified`` audit event.
It never changes a Run, Step, session, wake queue or retry decision.

Callers use :func:`observe_shadow`, which swallows observation errors: a
shadow-mode write must never turn a working failure path into a new outage.
The caller owns the transaction (the existing failure paths commit).
"""
from __future__ import annotations

import logging
import sqlite3
from dataclasses import asdict, replace

from .. import config
from ..util import jdumps, jloads, now_iso
from . import context_fit_policy, context_window_policy, ledger

log = logging.getLogger(__name__)

TRIGGER_ROTATION_LOOP = "context_rotation_loop"
TRIGGER_WAKE_BUDGET = "step_wake_budget_exhausted"
TRIGGER_OVERFLOW = "context_overflow"
TRIGGERS = frozenset({
    TRIGGER_ROTATION_LOOP, TRIGGER_WAKE_BUDGET, TRIGGER_OVERFLOW,
})

AUDIT_ACTION = "context.fit_classified"


def _row_get(row, name, default=None):
    if row is None:
        return default
    try:
        return row[name]
    except (IndexError, KeyError):
        return default


def _as_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _estimate_tokens(text) -> int:
    """Conservative token estimate for stored summaries (no model call)."""
    text = str(text or "")
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    return (ascii_chars + 3) // 4 + (len(text) - ascii_chars)


def _run_row(conn: sqlite3.Connection, run_id: str | None):
    if not run_id:
        return None
    return conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()


def _attempt(run, trigger: str) -> int:
    """Stable observation attempt so repeated scheduler ticks stay idempotent."""
    if trigger == TRIGGER_ROTATION_LOOP:
        return max(1, _as_int(_row_get(run, "context_rotation_count"), 1))
    if trigger == TRIGGER_OVERFLOW:
        return max(1, _as_int(_row_get(run, "context_reset_count"), 1))
    if trigger == TRIGGER_WAKE_BUDGET:
        return max(1, _as_int(_row_get(run, "recovery_count"), 0) + 1)
    return max(
        1,
        _as_int(_row_get(run, "context_rotation_count"), 0)
        or _as_int(_row_get(run, "context_reset_count"), 0)
        or 1)


def _latest_rotation_tokens(conn: sqlite3.Connection, run_id: str) -> int:
    rows = conn.execute(
        "SELECT payload_json FROM events "
        "WHERE event_type IN ('audit.session.context_rotation', "
        "'session.context_rotation') ORDER BY id DESC LIMIT 100").fetchall()
    for row in rows:
        payload = jloads(row["payload_json"], {})
        if str(payload.get("run_id") or "") != run_id:
            continue
        tokens = _as_int(payload.get("context_tokens"), 0)
        if tokens > 0:
            return tokens
    return 0


def _latest_manifest(conn: sqlite3.Connection, run_id: str):
    return conn.execute(
        "SELECT * FROM context_manifests WHERE run_id=? "
        "ORDER BY id DESC LIMIT 1", (run_id,)).fetchone()


def _blocks(manifest) -> list[dict]:
    if manifest is None:
        return []
    raw = jloads(_row_get(manifest, "blocks_json"), [])
    return [b for b in raw if isinstance(b, dict)] if isinstance(raw, list) else []


def _tool_output_tokens(blocks: list[dict]) -> int:
    """Tool-result chars from the manifest, converted conservatively to tokens."""
    chars = 0
    for block in blocks:
        text = " ".join(str(block.get(key) or "") for key in (
            "name", "tier", "kind", "source_id", "tags")).lower()
        if "tool" in text or str(block.get("kind") or "") in {
                "tool", "tool_result", "tool-output"}:
            chars += _as_int(block.get("chars"), 0)
    return chars // 2


def _repeated_signatures(blocks: list[dict]) -> int:
    counts: dict[str, int] = {}
    for block in blocks:
        key = block.get("source_id") or block.get("path") or block.get("name")
        if key:
            text = str(key)
            counts[text] = counts.get(text, 0) + 1
    if not counts:
        return 0
    return max(0, max(counts.values()) - 1)


def _step_row(conn: sqlite3.Connection, workflow_id, step_id):
    if not workflow_id or not step_id:
        return None
    return conn.execute(
        "SELECT * FROM workflow_steps WHERE workflow_id=? AND step_id=?",
        (workflow_id, step_id)).fetchone()


def _acceptance_count(step_row) -> int:
    if step_row is None:
        return 0
    acceptance = jloads(_row_get(step_row, "acceptance_json"), [])
    return len(acceptance) if isinstance(acceptance, list) else 0


def _artifact_count(conn: sqlite3.Connection, task_id) -> int:
    if not task_id:
        return 0
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM task_deliverables WHERE task_id=?",
            (task_id,)).fetchone()
        return _as_int(row[0] if row else 0, 0)
    except sqlite3.Error:
        return 0


def _subagent_rows(conn: sqlite3.Connection, run_id: str) -> list:
    try:
        return conn.execute(
            "SELECT status, result_summary, subagent_type FROM run_subagents "
            "WHERE run_id=?", (run_id,)).fetchall()
    except sqlite3.Error:
        return []


def _supports_subagents(conn: sqlite3.Connection, run, role_slug) -> bool:
    """Best-effort runtime capability check; unknown counts as unsupported.

    Uses the service-level seam so this layer never imports ``anvil.graph``.
    """
    try:
        from . import subagent_hint

        payload = dict(run)
        payload.setdefault("role_slug", role_slug)
        return bool(subagent_hint.supports_subagents(conn, payload))
    except Exception:  # noqa: BLE001 — shadow evidence must not depend on it
        return False


def _evidence(conn: sqlite3.Connection, run, *, workflow_id=None,
              step_id=None, task_id=None, role_slug=None,
              ) -> tuple[context_fit_policy.ContextFitEvidence, int, int]:
    run_id = str(_row_get(run, "id") or "")
    role = role_slug or _row_get(run, "role_slug")
    task = task_id or _row_get(run, "task_id")
    workflow = workflow_id or _row_get(run, "workflow_id")
    step = step_id or _row_get(run, "step_id")

    manifest = _latest_manifest(conn, run_id) if run_id else None
    blocks = _blocks(manifest)
    rotation_tokens = _latest_rotation_tokens(conn, run_id) if run_id else 0
    manifest_chars = _as_int(_row_get(manifest, "total_chars"), 0)
    # The manifest stores characters, not tokens. Prefer the exact
    # `context_tokens` audit when present; otherwise use a conservative proxy.
    cold_tokens = rotation_tokens or (manifest_chars // 2)

    hard = context_window_policy.hard_threshold(config.TASK_CONTEXT_BUDGET_TOKENS)
    tool_tokens = _tool_output_tokens(blocks)
    repeated = _repeated_signatures(blocks)
    step_row = _step_row(conn, workflow, step)
    acceptance = _acceptance_count(step_row)
    artifacts = _artifact_count(conn, task)
    joint = min(1.0, cold_tokens / hard) if hard > 0 else 0.0

    subagent_hint = bool(_row_get(step_row, "subagent_hint", 0))
    subagent_rows = _subagent_rows(conn, run_id) if run_id else []
    subagent_run_count = len(subagent_rows)
    summary_tokens = max(
        (_estimate_tokens(_row_get(row, "result_summary", ""))
         for row in subagent_rows), default=0)
    supports = _supports_subagents(conn, run, role) if run else False
    protocol_present = bool(subagent_hint and supports)
    catalog_items: tuple[str, ...] = ()
    try:
        from . import roles as roles_service
        tools = roles_service.get_tools(conn, role) or {}
        catalog_items = tuple(
            [str(item) for item in (tools.get("skills") or [])]
            + [f"mcp:{item}" for item in (tools.get("mcp") or [])])
    except Exception:  # noqa: BLE001 — catalog evidence is best-effort
        catalog_items = ()

    evidence = context_fit_policy.ContextFitEvidence(
        rotation_count=_as_int(_row_get(run, "context_rotation_count"), 0),
        cold_cic_tokens=cold_tokens,
        hard_threshold_tokens=hard,
        tool_output_tokens=tool_tokens,
        max_tool_output_tokens=tool_tokens,
        payload_chars=0,
        payload_limit_chars=config.PAYLOAD_HARD_RESET_CHARS,
        runtime_reported_window=0,
        model_window=config.TASK_CONTEXT_BUDGET_TOKENS,
        effective_window=config.TASK_CONTEXT_BUDGET_TOKENS,
        tool_catalog_tokens=0,
        tool_catalog_limit_tokens=0,
        tool_catalog_items=catalog_items,
        tool_catalog_limit_items=(
            context_fit_policy.DEFAULT_TOOL_CATALOG_LIMIT_ITEMS),
        repeated_file_signatures=repeated,
        repeated_tool_signatures=repeated,
        acceptance_item_count=acceptance,
        artifact_count=artifacts,
        task_context_budget=config.TASK_CONTEXT_BUDGET_TOKENS,
        runtime_supports_subagents=supports,
        subagent_hint=subagent_hint,
        subagent_protocol_present=protocol_present,
        subagent_run_count=subagent_run_count,
        subagent_summary_tokens=summary_tokens,
        parent_raw_tool_output_tokens=tool_tokens,
        parent_reread_after_subagent=0,
        joint_context_signal=joint,
    )
    return evidence, acceptance, artifacts


def _attempt_counts(conn: sqlite3.Connection, *, run_id: str, step_id,
                    task_id) -> tuple[int, int, bool, bool]:
    # Caps are per Slice, not per Run: an R0/R1/R2 retry creates a new run, so
    # counting by run_id would reset the budget on every retry.
    if step_id and task_id:
        scope_clause = "task_id=? AND step_id=?"
        scope_params = (task_id, step_id)
    elif step_id:
        scope_clause = "step_id=?"
        scope_params = (step_id,)
    else:
        scope_clause = "run_id=?"
        scope_params = (run_id,)
    row = conn.execute(
        "SELECT COUNT(*) FROM context_remediations WHERE " + scope_clause,
        scope_params).fetchone()
    step_attempts = _as_int(row[0] if row else 0, 0)
    task_attempts = 0
    if task_id:
        row = conn.execute(
            "SELECT COUNT(*) FROM context_remediations WHERE task_id=?",
            (task_id,)).fetchone()
        task_attempts = _as_int(row[0] if row else 0, 0)
    r1 = conn.execute(
        "SELECT 1 FROM context_remediations WHERE " + scope_clause +
        " AND suggested_level=? LIMIT 1",
        (*scope_params, context_fit_policy.CONTEXT_FIT_R1)).fetchone() is not None
    r2 = conn.execute(
        "SELECT 1 FROM context_remediations WHERE " + scope_clause +
        " AND suggested_level=? LIMIT 1",
        (*scope_params, context_fit_policy.CONTEXT_FIT_R2)).fetchone() is not None
    return step_attempts, task_attempts, r1, r2


def record_shadow_classification(
        conn: sqlite3.Connection, *, run_id: str | None, trigger: str,
        workflow_id: str | None = None, step_id: str | None = None,
        task_id: str | None = None, role_slug: str | None = None,
        now: str | None = None,
        return_existing: bool = False,
        requires_acceptance_change: bool = False,
        unattributable_ops: bool = False,
        ) -> context_fit_policy.ContextFitDecision | None:
    """Record one classification; the caller owns the transaction.

    Returns ``None`` when the run is missing or the observation already
    exists. The row's ``(run_id, cause, attempt)`` identity makes repeated
    scheduler/watchdog ticks idempotent.
    """
    if trigger not in TRIGGERS:
        return None
    run = _run_row(conn, run_id)
    if run is None:
        return None

    role = role_slug or _row_get(run, "role_slug")
    task = task_id or _row_get(run, "task_id")
    workflow = workflow_id or _row_get(run, "workflow_id")
    step = step_id or _row_get(run, "step_id")

    evidence, _, _ = _evidence(
        conn, run, workflow_id=workflow, step_id=step,
        task_id=task, role_slug=role)
    cause, confidence = context_fit_policy.classify_context_fit_with_confidence(
        evidence)
    step_attempts, task_attempts, r1_attempted, r2_attempted = (
        _attempt_counts(conn, run_id=str(run["id"]), step_id=step,
                        task_id=task))
    flags = context_fit_policy.parse_context_fit_flags()
    state = context_fit_policy.ContextFitState(
        confidence=confidence,
        evidence=evidence,
        flags=flags,
        step_attempts=step_attempts,
        task_attempts=task_attempts,
        r1_attempted=r1_attempted,
        r2_attempted=r2_attempted,
        requires_acceptance_change=bool(requires_acceptance_change),
        unattributable_ops=bool(unattributable_ops),
    )
    decision = context_fit_policy.choose_context_fit_remediation(cause, state)
    parameters = dict(decision.parameters or {})
    parameters["requires_acceptance_change"] = bool(
        requires_acceptance_change)
    parameters["unattributable_ops"] = bool(unattributable_ops)
    decision = replace(decision, parameters=parameters)
    attempt = _attempt(run, trigger)
    stamp = now or now_iso()
    cur = conn.execute(
        "INSERT OR IGNORE INTO context_remediations "
        "(run_id, task_id, workflow_id, step_id, role_slug, trigger, cause, "
        " confidence, suggested_level, attempt, mode, evidence_json, "
        " decision_json, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            str(run["id"]), task, workflow, step, role, trigger,
            cause.value, float(confidence), decision.level, attempt,
            flags.mode, jdumps(asdict(evidence)),
            jdumps({
                "level": decision.level,
                "reason": decision.reason,
                "parameters": dict(decision.parameters),
            }),
            stamp,
        ))
    if cur.rowcount == 0:
        return decision if return_existing else None
    ledger.emit_audit(
        conn, role_slug=role, task_id=task, action=AUDIT_ACTION,
        payload={
            "run_id": str(run["id"]),
            "task_id": task,
            "workflow_id": workflow,
            "step_id": step,
            "trigger": trigger,
            "cause": cause.value,
            "confidence": confidence,
            "suggested_level": decision.level,
            "attempt": attempt,
            "mode": flags.mode,
        },
        now=stamp)
    return decision


def observe_shadow(conn: sqlite3.Connection, *, run_id: str | None,
                   trigger: str, **coords) -> context_fit_policy.ContextFitDecision | None:
    """Never let a shadow observation affect the failure path."""
    try:
        return record_shadow_classification(
            conn, run_id=run_id, trigger=trigger, **coords)
    except Exception:  # noqa: BLE001 — shadow mode must be inert on failure
        log.debug("context-fit shadow observation failed", exc_info=True)
        return None


def list_remediations(conn: sqlite3.Connection, *, run_id: str | None = None,
                      task_id: str | None = None,
                      limit: int = 100) -> list[dict]:
    """Read-only history; additive and safe for existing callers."""
    clauses: list[str] = []
    params: list = []
    if run_id:
        clauses.append("run_id=?")
        params.append(run_id)
    if task_id:
        clauses.append("task_id=?")
        params.append(task_id)
    where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
    limit = max(1, min(500, _as_int(limit, 100)))
    rows = conn.execute(
        f"SELECT * FROM context_remediations {where}ORDER BY id DESC LIMIT ?",
        (*params, limit)).fetchall()
    out: list[dict] = []
    for row in rows:
        item = dict(row)
        item["evidence"] = jloads(item.pop("evidence_json", "{}"), {})
        item["decision"] = jloads(item.pop("decision_json", "{}"), {})
        out.append(item)
    return out


def replay_classification(conn: sqlite3.Connection, *, run_id: str,
                          ) -> dict | None:
    """Replay evidence/classification for a historical run without writing."""
    run = _run_row(conn, run_id)
    if run is None:
        return None
    evidence, _, _ = _evidence(conn, run)
    cause, confidence = context_fit_policy.classify_context_fit_with_confidence(
        evidence)
    flags = context_fit_policy.parse_context_fit_flags()
    state = context_fit_policy.ContextFitState(
        confidence=confidence, evidence=evidence, flags=flags)
    decision = context_fit_policy.choose_context_fit_remediation(cause, state)
    return {
        "run_id": run_id,
        "cause": cause.value,
        "confidence": confidence,
        "level": decision.level,
        "reason": decision.reason,
        "mode": flags.mode,
        "evidence": asdict(evidence),
    }
