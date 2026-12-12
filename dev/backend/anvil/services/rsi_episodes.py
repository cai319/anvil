"""Deterministic episode evidence for role RSI reflection.

This module owns one interface: ``build_evidence(conn, role, ...)`` returns a
bounded, redacted case file. It is a deep module: the reflection prompt and the
tests both cross this seam, while the SQL joining tasks, workflow steps, runs,
reviews, findings, deliverables, cost and existing role knowledge stays here.

Design rules:
- Evidence is untrusted data. Every free-text field is redacted before it
  leaves the task context.
- Output is deterministic for a fixed database snapshot (stable ordering).
- Bounds are part of the interface: at most ``limit`` episodes, 8 steps per
  episode, 3 reviews/findings/deliverables, 8 knowledge cards.
"""
from __future__ import annotations

import json
import sqlite3

from ..util import now_iso

KNOWLEDGE_KINDS = {
    "personal_lesson", "insight", "convention", "decision", "failure_scenario",
    "module_knowledge", "vulnerability_pattern", "task_finding",
}

MAX_EPISODES = 20
MAX_STEPS = 8
MAX_REVIEWS = 3
MAX_FINDINGS = 3
MAX_DELIVERABLES = 3
MAX_KNOWLEDGE = 8


def _redact(value, limit: int = 1000) -> str:
    from . import rsi as rsi_service
    return rsi_service.redact(value, limit)


def _rows(conn: sqlite3.Connection, sql: str, params=()) -> list[dict]:
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def _payload(row: dict) -> dict:
    try:
        value = json.loads(row.get("payload_json") or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _tags(raw) -> list[str]:
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [str(item) for item in value] if isinstance(value, list) else []


def _observation_rows(conn: sqlite3.Connection, role: str, limit: int) -> list[dict]:
    rows = _rows(
        conn,
        "SELECT id, ts, task_id, payload_json FROM events "
        "WHERE event_type='rsi.observation' AND actor=? "
        "ORDER BY id DESC LIMIT ?",
        (role, max(1, int(limit) * 4)),
    )
    out: list[dict] = []
    for row in rows:
        payload = _payload(row)
        if payload.get("role") not in (None, role):
            continue
        out.append({
            "event_id": int(row["id"]),
            "ts": row["ts"],
            "task_id": row.get("task_id"),
            **payload,
        })
        if len(out) >= limit:
            break
    return out


def _workflow(conn: sqlite3.Connection, task_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM workflows WHERE task_id=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (task_id,)).fetchone()
    return dict(row) if row else None


def _step_rows(conn: sqlite3.Connection, workflow_id: str) -> list[dict]:
    return _rows(
        conn,
        "SELECT step_id, title, role_slug, status, rework_count, summary, "
        "feedback, failure_reason, run_id, kind, gate, started_at, ended_at "
        "FROM workflow_steps WHERE workflow_id=? "
        "ORDER BY COALESCE(started_at, '') ASC, step_id ASC LIMIT ?",
        (workflow_id, MAX_STEPS),
    )


def _run_row(conn: sqlite3.Connection, run_id: str | None) -> dict | None:
    if not run_id:
        return None
    row = conn.execute(
        "SELECT id, status, failure_class, failure_message, started_at, ended_at "
        "FROM runs WHERE id=?", (run_id,)).fetchone()
    return dict(row) if row else None


def _reviews(conn: sqlite3.Connection, task_id: str) -> list[dict]:
    rows = _rows(
        conn,
        "SELECT id, action, payload_json, created_at FROM audit "
        "WHERE task_id=? AND action='review' ORDER BY id DESC LIMIT ?",
        (task_id, MAX_REVIEWS),
    )
    out = []
    for row in rows:
        payload = _payload(row)
        out.append({
            "event_id": int(row["id"]),
            "ts": row["created_at"],
            "decision": str(payload.get("decision") or payload.get("approve")
                            or payload.get("verdict") or ""),
            "summary": _redact(payload.get("summary") or "", 300),
            "feedback": _redact(payload.get("feedback") or "", 600),
        })
    return out


def _findings(conn: sqlite3.Connection, task_id: str, role: str) -> list[dict]:
    rows = _rows(
        conn,
        "SELECT title, risk_type, severity, module, status, decision_note "
        "FROM task_findings WHERE task_id=? AND author_role=? "
        "ORDER BY COALESCE(updated_at, created_at) DESC LIMIT ?",
        (task_id, role, MAX_FINDINGS),
    )
    return [{
        "title": _redact(row.get("title") or "", 200),
        "risk_type": row.get("risk_type"),
        "severity": row.get("severity"),
        "module": _redact(row.get("module") or "", 120),
        "status": row.get("status"),
        "decision_note": _redact(row.get("decision_note") or "", 300),
    } for row in rows]


def _deliverables(conn: sqlite3.Connection, task_id: str) -> list[dict]:
    rows = _rows(
        conn,
        "SELECT kind, title, ref FROM task_deliverables WHERE task_id=? "
        "ORDER BY created_at DESC LIMIT ?",
        (task_id, MAX_DELIVERABLES),
    )
    return [{
        "kind": row.get("kind"),
        "title": _redact(row.get("title") or "", 160),
        "ref": _redact(row.get("ref") or "", 240),
    } for row in rows]


def _cost(conn: sqlite3.Connection, task_id: str, role: str) -> dict:
    row = conn.execute(
        "SELECT COUNT(DISTINCT r.id) AS runs, "
        "COALESCE(SUM(t.input_tokens + t.output_tokens + t.cache_read_tokens "
        "+ t.cache_creation_tokens), 0) AS tokens "
        "FROM runs r LEFT JOIN token_usage t ON t.run_id=r.id "
        "WHERE r.task_id=? AND r.role_slug=?",
        (task_id, role),
    ).fetchone()
    return {"runs": int(row["runs"] or 0) if row else 0,
            "tokens": int(row["tokens"] or 0) if row else 0}


def _episode(conn: sqlite3.Connection, role: str, task_id: str,
             observations: list[dict]) -> dict:
    task = conn.execute(
        "SELECT id,title,type,status,tags_json,repo,description,"
        "review_rejected_at,updated_at FROM tasks WHERE id=?", (task_id,)
    ).fetchone()
    if task is None:
        return {}
    task = dict(task)
    workflow = _workflow(conn, task_id)
    steps = []
    if workflow is not None:
        for step in _step_rows(conn, str(workflow["id"])):
            step["title"] = _redact(step.get("title") or "", 200)
            step["summary"] = _redact(step.get("summary") or "", 600)
            step["feedback"] = _redact(step.get("feedback") or "", 800)
            step["failure_reason"] = _redact(
                step.get("failure_reason") or "", 600)
            run = _run_row(conn, step.get("run_id"))
            if run is not None:
                run["failure_message"] = _redact(
                    run.get("failure_message") or "", 600)
            step["run"] = run
            steps.append(step)
    return {
        "task_id": task_id,
        "title": _redact(task.get("title") or "", 200),
        "type": task.get("type"),
        "status": task.get("status"),
        "repo": task.get("repo"),
        "tags": [_redact(tag, 80) for tag in _tags(task.get("tags_json"))],
        "description": _redact(task.get("description") or "", 800),
        "review_rejected": bool(task.get("review_rejected_at")),
        "triggers": sorted({str(o.get("trigger") or "") for o in observations
                            if o.get("trigger")}),
        "observations": [{
            "trigger": o.get("trigger"),
            "source": o.get("source"),
            "step_id": o.get("step_id"),
            "failure_class": o.get("failure_class"),
            "feedback": _redact(o.get("feedback") or "", 800),
            "ts": o.get("observed_at") or o.get("ts"),
        } for o in observations[:5]],
        "steps": steps,
        "reviews": _reviews(conn, task_id),
        "findings": _findings(conn, task_id, role),
        "deliverables": _deliverables(conn, task_id),
        "cost": _cost(conn, task_id, role),
    }


def _knowledge_index(conn: sqlite3.Connection, role: str) -> list[dict]:
    rows = _rows(
        conn,
        "SELECT path, title, tldr, kind, content FROM notes "
        "WHERE role_slug=? AND scope='role' AND status='active' "
        "AND kind IN (" + ",".join("?" * len(KNOWLEDGE_KINDS)) + ") "
        "ORDER BY COALESCE(updated_at, created_at) DESC LIMIT ?",
        (role, *sorted(KNOWLEDGE_KINDS), MAX_KNOWLEDGE),
    )
    out = []
    for row in rows:
        title = str(row.get("title") or "").strip()
        tldr = str(row.get("tldr") or "").strip()
        if not title:
            title = (str(row.get("content") or "").strip().splitlines() or [""])[0][:80]
        if not tldr:
            tldr = " ".join(str(row.get("content") or "").split())[:160]
        out.append({"path": row.get("path"), "kind": row.get("kind"),
                    "title": _redact(title, 120), "tldr": _redact(tldr, 240)})
    return out


def build_evidence(conn: sqlite3.Connection, role: str, *,
                   limit: int = 20) -> dict:
    """Assemble one bounded, redacted evidence bundle for a reflection cycle."""
    limit = max(1, min(int(limit), MAX_EPISODES))
    observations = _observation_rows(conn, role, limit)
    grouped: dict[str, list[dict]] = {}
    for obs in observations:
        task_id = str(obs.get("task_id") or "").strip()
        if task_id:
            grouped.setdefault(task_id, []).append(obs)
    episodes = []
    for task_id, task_obs in grouped.items():
        episode = _episode(conn, role, task_id, task_obs)
        if episode:
            episodes.append(episode)
        if len(episodes) >= limit:
            break

    retrospectives = []
    for row in conn.execute(
            "SELECT payload_json, ts FROM events WHERE event_type=? AND actor=? "
            "ORDER BY id DESC LIMIT 5",
            ("rsi.retrospective", role)).fetchall():
        payload = _payload(dict(row))
        retrospectives.append({
            "task_id": payload.get("task_id"),
            "content": _redact(payload.get("content") or "", 1200),
            "ts": row["ts"],
        })

    from . import role_space
    try:
        working_set = role_space.working_set(conn, role)
    except Exception:  # noqa: BLE001 —— 工作集不可用不应阻断反思
        working_set = {"base_version": None, "count": 0, "hash": None,
                       "cards": []}

    diagnosis: dict = {}
    try:
        from . import role_eval
        recent = role_eval.list_runs(conn, role, limit=1)
        if recent:
            diagnosis = recent[0].get("diagnosis") or {}
    except Exception:  # noqa: BLE001
        diagnosis = {}

    from . import governance
    try:
        focus = governance.get_setting(conn, f"rsi.focus.{role}", {}) or {}
    except Exception:  # noqa: BLE001
        focus = {}

    stats = [
        {"status": str(r["status"]), "count": int(r["c"])}
        for r in conn.execute(
            "SELECT status, COUNT(*) AS c FROM proposals WHERE role_slug=? "
            "AND kind='strategy' GROUP BY status", (role,)).fetchall()
    ]
    negative = [
        {"candidate_id": r["id"], "reason": _redact(r["decision_note"] or "", 300)}
        for r in conn.execute(
            "SELECT id, decision_note FROM proposals WHERE role_slug=? "
            "AND kind='strategy' AND status IN ('rejected','inconclusive','rolled_back') "
            "ORDER BY COALESCE(updated_at, created_at) DESC LIMIT 5",
            (role,)).fetchall()
    ]

    base_version = None
    row = conn.execute(
        "SELECT version FROM role_versions WHERE slug=? AND kind='evolution' "
        "AND status='active' ORDER BY version DESC LIMIT 1", (role,)).fetchone()
    if row is not None:
        base_version = int(row["version"])

    result = {
        "role_slug": role,
        "window": {
            "from": observations[-1]["ts"] if observations else None,
            "to": now_iso(),
        },
        "base_version": base_version,
        "working_set": {
            "base_version": working_set.get("base_version"),
            "count": working_set.get("count", 0),
            "hash": working_set.get("hash"),
            "cards": [c.get("path") for c in working_set.get("cards", [])],
        },
        "episodes": episodes,
        "knowledge_index": _knowledge_index(conn, role),
        "retrospectives": retrospectives,
        "diagnosis": diagnosis,
        "operator_stats": stats,
        "negative_results": negative,
        "focus": focus if isinstance(focus, dict) else {},
    }
    # REE-SHADOW-4: Phase 4 adds a redacted evaluation aggregate when enabled.
    # Only aggregate system scores and recent task-level policy/score/confidence
    # cross this seam; human comments, rater identity and raw annotation text
    # stay in role_evaluation. A failure here never blocks reflection.
    try:
        from . import role_evaluation
        if role_evaluation.rsi_evidence_enabled():
            result["evaluations"] = role_evaluation.rsi_evidence_block(
                conn, role)
    except Exception:  # noqa: BLE001 —— 评价块不可用不应阻断反思
        pass
    return result
