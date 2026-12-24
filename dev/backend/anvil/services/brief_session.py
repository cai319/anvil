"""BriefSession：任务简报（Intent Brief）与开放问题生命周期的深模块（#458/#459）。

唯一真相源在 DB：
- ``tasks.intent_brief_json`` + ``task_brief_versions``：可编辑的简报内容与服务端字段；
- ``clarification_question_records``：任务级问题生命周期（blocking/open/accepted/resolved）；
- ``clarification_rounds/questions/answers/brief_deltas``：澄清过程历史（append-only）。

命令（``start`` / ``save_draft`` / ``accept_open_questions`` / ``resolve_question``
/ ``confirm`` / ``skip`` / ``update_brief`` / ``mark_stale``）是状态迁移的唯一入口；
读取统一走 :func:`get_state` 返回的 ``BriefState`` 投影。``status_label``、
``action_hint`` 与 ``gate`` 只依赖系统状态，不接收 Cindy 的消息文本。

历史简报的 ``open_questions`` 字符串通过读适配器幂等物化：
``[阻塞]`` → ``blocking``；``[已接受]`` 与无前缀 legacy → ``open``（绝不产生
human 接受）。模型写入的文本前缀不再是状态。
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .. import config, run_status
from ..util import ConflictError, jdumps, jloads, new_id, now_iso
from . import (clarification_ledger, ledger, mention_intent,
               roles as roles_service, task_workspace,
               tasks as tasks_service, weights)
from .mention_intent import MentionContext, payload_with_intent

STATUSES = ("none", "in_progress", "confirmed", "skipped", "stale")
ACTIVE_STATUSES = ("in_progress", "stale")
QUESTION_STATUSES = ("blocking", "open", "accepted", "resolved")
OPEN_QUESTION_STATUSES = ("blocking", "open")
CLARIFY_MARKER = "[anvil:clarify]"
BLOCKING_OPEN_PREFIX = "[阻塞]"
ACCEPTED_OPEN_PREFIX = "[已接受]"
QUESTION_BLOCK_RE = re.compile(
    r"```anvil-questions\s*\n?(.*?)```", re.IGNORECASE | re.DOTALL)

PLAN_SHAPES = ("flat", "loop", "auto")
LEGACY_PLAN_SHAPES = ("slices",)
CONTENT_LIST_FIELDS = (
    "non_goals", "constraints", "acceptance", "assumptions", "risks")
# ``open_questions`` is accepted on legacy input and exposed as a read-only
# compatibility projection; it is never part of editable BriefContent state.
LIST_FIELDS = CONTENT_LIST_FIELDS + ("open_questions",)
TEXT_FIELDS = ("goal", "true_intent", "weight_rationale", "plan_shape_rationale")
SERVER_BRIEF_FIELDS = (
    "basis_hash", "confirmed_at", "confirmed_by", "question_decisions", "risk_review_version")
BRIEF_KEYS = set(TEXT_FIELDS) | set(LIST_FIELDS) | {
    "weight", "plan_shape"} | set(SERVER_BRIEF_FIELDS)
BASIS_FIELDS = (
    "title", "description", "type", "repo", "scope_paths", "acceptance", "base_branch")
CONFIRM_REQUIRED_TEXT = ("goal", "true_intent")
CONFIRM_REQUIRED_LIST = ("acceptance",)
CONFIRM_REQUIRED_FIELDS = ("goal", "true_intent", "acceptance", "weight")

STATUS_LABELS = {
    "none": "待澄清",
    "in_progress": "澄清中",
    "confirmed": "简报已确认",
    "skipped": "已直接规划",
    "stale": "简报已过期",
}

DIMENSION_LABELS = {
    "goal": "目标",
    "true_intent": "真实意图",
    "non_goals": "非目标",
    "constraints": "约束",
    "acceptance": "验收",
    "assumptions": "假设",
    "risks": "风险",
    "delivery_basis": "交付基础",
    "other": "其他",
}

_QUESTION_RECORD_TABLE = "clarification_question_records"


def _max_rounds() -> int:
    return max(1, int(getattr(config, "CLARIFY_MAX_ROUNDS", 10) or 10))


# ---- 触发条件与任务状态辅助 -------------------------------------------------


def _require_task(conn: sqlite3.Connection, task_id: str) -> dict:
    task = tasks_service.get(conn, task_id)
    if task is None:
        raise LookupError(task_id)
    return task


def _is_strict_weight(weight: object) -> bool:
    return weights.normalize(weight) == "strict"


def _task_effective_weight(task: dict) -> object:
    brief = task.get("intent_brief")
    brief = brief if isinstance(brief, dict) else {}
    return brief.get("weight") or task.get("workflow_weight")


def _flag_on() -> bool:
    return bool(getattr(config, "CINDY_CLARIFICATION_ENABLED", True))


def has_workflow(conn: sqlite3.Connection, task_id: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM workflows WHERE task_id=? LIMIT 1", (task_id,)
    ).fetchone() is not None


def _has_pending_draft(conn: sqlite3.Connection, task_id: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM board_drafts WHERE source_task=? AND status='pending' "
        "AND kind IN ('workflow','workflow_revision') LIMIT 1", (task_id,)
    ).fetchone() is not None


def _has_active_non_clarify_run(conn: sqlite3.Connection, task_id: str) -> bool:
    placeholders = run_status.sql_placeholders(run_status.ACTIVE_RUN_STATUSES)
    return conn.execute(
        f"SELECT 1 FROM runs WHERE task_id=? AND status IN ({placeholders}) "
        "AND COALESCE(origin,'') != 'clarify' LIMIT 1",
        (task_id, *run_status.ACTIVE_RUN_STATUSES),
    ).fetchone() is not None


def _has_active_run(conn: sqlite3.Connection, task_id: str) -> bool:
    placeholders = run_status.sql_placeholders(run_status.ACTIVE_RUN_STATUSES)
    return conn.execute(
        f"SELECT 1 FROM runs WHERE task_id=? AND status IN ({placeholders}) LIMIT 1",
        (task_id, *run_status.ACTIVE_RUN_STATUSES),
    ).fetchone() is not None


def _is_thinking(conn: sqlite3.Connection, task: dict, status: str) -> bool:
    planner = str(task.get("planner") or "cindy")
    placeholders = run_status.sql_placeholders(run_status.EXECUTING_RUN_STATUSES)
    if status == "in_progress":
        return conn.execute(
            f"SELECT 1 FROM runs WHERE task_id=? AND role_slug=? "
            f"AND origin='clarify' AND status IN ({placeholders}) LIMIT 1",
            (task["id"], planner, *run_status.EXECUTING_RUN_STATUSES),
        ).fetchone() is not None
    if status == "confirmed":
        return conn.execute(
            f"SELECT 1 FROM runs WHERE task_id=? AND role_slug=? "
            f"AND COALESCE(origin,'') != 'clarify' "
            f"AND status IN ({placeholders}) LIMIT 1",
            (task["id"], planner, *run_status.EXECUTING_RUN_STATUSES),
        ).fetchone() is not None
    return False


def _has_execution_run(conn: sqlite3.Connection, task_id: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM runs WHERE task_id=? AND ("
        "step_id IS NOT NULL OR workflow_id IS NOT NULL "
        "OR origin IN ('mention','dispatch') "
        "OR (origin IS NULL AND prompt IS NULL "
        f"    AND status IN ({run_status.sql_list(run_status.TERMINAL_RUN_STATUSES)}))"
        ") LIMIT 1", (task_id,)
    ).fetchone() is not None


def _is_subtask(task: dict) -> bool:
    return bool(task.get("parent_id")) or str(task.get("type") or "") in (
        "dispatch", "dispatched")


def _resolve_planner(task: dict, planner: str | None) -> str:
    return str(planner or task.get("planner") or "cindy")


def can_clarify(conn: sqlite3.Connection, task_id: str,
                planner: str | None = None) -> bool:
    try:
        task = _require_task(conn, task_id)
    except LookupError:
        return False
    if not _flag_on():
        return False
    if str(task.get("status") or "") != "todo":
        return False
    if _is_subtask(task):
        return False
    if not roles_service.is_onboarding(conn, _resolve_planner(task, planner)):
        return False
    if has_workflow(conn, task_id):
        return False
    if _has_pending_draft(conn, task_id):
        return False
    if _has_active_non_clarify_run(conn, task_id):
        return False
    if _has_execution_run(conn, task_id):
        return False
    return True


# ---- 简报校验与哈希 --------------------------------------------------------


def basis_hash(task: dict) -> str:
    payload: dict[str, Any] = {}
    for field in BASIS_FIELDS:
        value = task.get(field)
        if isinstance(value, list):
            value = sorted(str(x) for x in value)
        payload[field] = value if value is not None else ""
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _normalize_brief(brief: dict | None, *, strict: bool,
                     allow_legacy_shape: bool = False) -> dict:
    if brief is None:
        brief = {}
    if not isinstance(brief, dict):
        raise ValueError("brief must be a JSON object")
    unknown = sorted(set(brief) - BRIEF_KEYS)
    if unknown:
        raise ValueError("unknown brief fields: " + ", ".join(unknown))

    out: dict[str, Any] = {}
    for key in TEXT_FIELDS:
        if key in brief and brief[key] is not None:
            if not isinstance(brief[key], str):
                raise ValueError(f"brief.{key} must be a string")
            out[key] = brief[key].strip()
    for key in LIST_FIELDS:
        if key in brief and brief[key] is not None:
            value = brief[key]
            if not isinstance(value, list) or any(
                    not isinstance(item, str) for item in value):
                raise ValueError(f"brief.{key} must be a list of strings")
            out[key] = [item.strip() for item in value if item.strip()]
    if brief.get("weight") is not None:
        weight = weights.normalize(brief.get("weight"))
        if weight is None:
            raise ValueError(f"invalid brief.weight: {brief.get('weight')!r}")
        out["weight"] = weight
    if brief.get("plan_shape") is not None:
        shape = str(brief["plan_shape"]).strip().lower()
        if shape in PLAN_SHAPES:
            out["plan_shape"] = shape
        elif allow_legacy_shape and shape in LEGACY_PLAN_SHAPES:
            out["plan_shape"] = shape
        else:
            raise ValueError(
                f"invalid brief.plan_shape: {brief['plan_shape']!r}; expected one "
                f"of {', '.join(PLAN_SHAPES)}")

    if strict:
        missing = [key for key in CONFIRM_REQUIRED_TEXT if not out.get(key)]
        missing += [key for key in CONFIRM_REQUIRED_LIST if not out.get(key)]
        if missing:
            raise ValueError("brief missing required fields: " + ", ".join(missing))
        if "weight" not in out:
            raise ValueError("brief.weight is required")
        out.setdefault("plan_shape", "auto")
    return out


def _strip_leading_markers(text: Any) -> tuple[str, str]:
    """Return ``(clean_text, marker_kind)`` for a legacy open-question string.

    ``marker_kind`` is ``blocking`` / ``accepted`` / ``legacy``; blocking wins
    when both markers appear. Markers are display metadata only.
    """
    value = str(text or "").lstrip()
    markers: list[str] = []
    while True:
        if value.startswith(BLOCKING_OPEN_PREFIX):
            markers.append("blocking")
            value = value[len(BLOCKING_OPEN_PREFIX):].lstrip()
        elif value.startswith(ACCEPTED_OPEN_PREFIX):
            markers.append("accepted")
            value = value[len(ACCEPTED_OPEN_PREFIX):].lstrip()
        else:
            break
    clean = value.strip() or str(text or "").strip()
    if "blocking" in markers:
        return clean, "blocking"
    if "accepted" in markers:
        return clean, "accepted"
    return clean, "legacy"


def open_question_marker(text: Any) -> str:
    """Legacy read-adapter classification (blocking|accepted|legacy)."""
    return _strip_leading_markers(text)[1]


def split_open_questions(brief: dict | None) -> dict[str, list[str]]:
    out = {"blocking": [], "accepted": [], "legacy": []}
    for item in (brief or {}).get("open_questions") or []:
        text = str(item)
        out[open_question_marker(text)].append(text)
    return out


def _present_plan_shape(shape: Any) -> Any:
    value = str(shape).strip().lower() if shape is not None else None
    return "loop" if value in LEGACY_PLAN_SHAPES else shape


def brief_ready(brief: dict | None) -> bool:
    try:
        normalized = _normalize_brief(brief, strict=True, allow_legacy_shape=True)
        return not _missing_fields(normalized)
    except ValueError:
        return False


def _require_human(actor: str) -> None:
    if str(actor) != "human":
        raise ConflictError(
            "only human can accept questions, confirm, skip, or edit the intent brief")


def _next_version(task: dict) -> int:
    return int(task.get("intent_brief_version") or 0) + 1


def _record_version(conn: sqlite3.Connection, task_id: str, version: int,
                    kind: str, brief: dict, actor: str,
                    reason: str | None = None) -> None:
    conn.execute(
        "INSERT INTO task_brief_versions "
        "(id,task_id,version,kind,brief_json,actor,reason,created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (new_id(), task_id, version, kind, jdumps(brief), actor,
         reason, now_iso()))


@contextmanager
def _atomic(conn: sqlite3.Connection):
    """Nested-safe transaction guard: validation/CAS failures roll back.

    When the caller has no open transaction, acquire the SQLite write lock up
    front (``BEGIN IMMEDIATE``) so a savepoint snapshot cannot fail mid-command
    with SQLITE_BUSY_SNAPSHOT while a background wake job commits.
    """
    started = not conn.in_transaction
    if started:
        conn.execute("BEGIN IMMEDIATE")
    name = f"brief_session_{new_id().replace('-', '_')}"
    conn.execute(f"SAVEPOINT {name}")
    try:
        yield
    except BaseException:
        try:
            conn.execute(f"ROLLBACK TO {name}")
            conn.execute(f"RELEASE {name}")
        except sqlite3.Error:
            pass
        if started and conn.in_transaction:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
        raise
    else:
        conn.execute(f"RELEASE {name}")


def _close_clarification_todo(conn: sqlite3.Connection, task_id: str, *,
                              actor: str, note: str, now: str | None = None) -> int:
    """Close the clarification wait card through the catalogue seam."""
    from . import human_todo_sources

    return human_todo_sources.close_open(
        conn, object_type="clarification", object_id=task_id,
        actions=("confirm_brief", "skip_brief"), by=actor, note=note, now=now)


# ---- 投影 -----------------------------------------------------------------


def _render_markdown(brief: dict) -> str:
    lines = ["# 任务简报（Intent Brief）", ""]
    if brief.get("goal"):
        lines.append(f"**目标**：{brief['goal']}")
    if brief.get("true_intent"):
        lines.append(f"**真实意图**：{brief['true_intent']}")
    for key, label in (
            ("non_goals", "非目标"), ("constraints", "约束"),
            ("acceptance", "验收标准"), ("assumptions", "假设"),
            ("open_questions", "开放问题"), ("risks", "风险")):
        values = brief.get(key) or []
        if values:
            lines.append("")
            lines.append(f"**{label}**：")
            lines.extend(f"- {value}" for value in values)
    if brief.get("weight"):
        lines.append("")
        lines.append(f"**流程强度**：{brief['weight']}")
    if brief.get("weight_rationale"):
        lines.append(f"**强度理由**：{brief['weight_rationale']}")
    if brief.get("plan_shape"):
        lines.append(f"**计划形态**：{brief['plan_shape']}")
    if brief.get("plan_shape_rationale"):
        lines.append(f"**形态理由**：{brief['plan_shape_rationale']}")
    if brief.get("confirmed_at"):
        lines.append("")
        lines.append(
            f"_已由 {brief.get('confirmed_by') or 'human'} 于 "
            f"{brief['confirmed_at']} 确认；DB 为真相源。_")
    lines.append("")
    return "\n".join(lines)


def project_brief(conn: sqlite3.Connection, task_id: str, brief: dict) -> Path:
    target = task_workspace.path_for(task_id) / ".anvil"
    target.mkdir(parents=True, exist_ok=True)
    json_path = target / "intent-brief.json"
    json_path.write_text(
        json.dumps(brief, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8")
    (target / "intent-brief.md").write_text(
        _render_markdown(brief), encoding="utf-8")
    return json_path


def _content_from_brief(brief: dict | None) -> dict:
    raw = brief if isinstance(brief, dict) else {}
    content: dict[str, Any] = {}
    for key in TEXT_FIELDS:
        if raw.get(key) is not None:
            content[key] = raw[key]
    for key in CONTENT_LIST_FIELDS:
        if raw.get(key) is not None:
            content[key] = list(raw[key])
    if raw.get("weight") is not None:
        content["weight"] = raw["weight"]
    if raw.get("plan_shape") is not None:
        content["plan_shape"] = _present_plan_shape(raw["plan_shape"])
    return content


def _compat_brief(brief: dict | None, derived_open: list[str],
                  snapshot: list[dict] | None = None) -> dict | None:
    if not isinstance(brief, dict):
        return None
    out = dict(brief)
    out["open_questions"] = derived_open
    if "plan_shape" in out:
        out["plan_shape"] = _present_plan_shape(out["plan_shape"])
    if snapshot is not None:
        out["question_decisions"] = snapshot
    return out


# ---- 问题生命周期持久化 ----------------------------------------------------


def _public_question(row: sqlite3.Row | dict) -> dict:
    options = jloads(row["options_json"], [])
    if not isinstance(options, list):
        options = []
    evidence = jloads(row["evidence_json"], []) if "evidence_json" in row.keys() else []
    if not isinstance(evidence, list):
        evidence = []
    return {
        "id": row["id"],
        "task_id": row["task_id"],
        "text": row["text"],
        "raw_text": row["raw_text"],
        "dimension": row["dimension"],
        "options": options,
        "recommend": row["recommend"],
        "why": row["why"],
        "status": row["status"],
        "blocking": bool(row["blocking"]),
        "proposed_by": row["proposed_by"],
        "decided_by": row["decided_by"],
        "decided_at": row["decided_at"],
        "folded_into": jloads(row["folded_into_json"], None),
        "evidence": evidence,
        "source": row["source"],
        "question_id": row["question_id"],
        "round_id": row["round_id"],
        "ordinal": int(row["ordinal"] or 0),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _question_rows(conn: sqlite3.Connection, task_id: str) -> list[dict]:
    rows = conn.execute(
        f"SELECT * FROM {_QUESTION_RECORD_TABLE} WHERE task_id=? "
        "ORDER BY created_at, ordinal, id", (task_id,)).fetchall()
    return [_public_question(row) for row in rows]


def _group_questions(questions: list[dict]) -> dict[str, list[dict]]:
    grouped = {status: [] for status in QUESTION_STATUSES}
    for question in questions:
        grouped.setdefault(str(question["status"]), []).append(question)
    return grouped


def _derive_open_questions(questions: list[dict]) -> list[str]:
    return [q["text"] for q in questions if q["status"] != "resolved"]


def _question_decisions(questions: list[dict]) -> list[dict]:
    return [q for q in questions if q["status"] in ("accepted", "resolved")]


def _decision_detail(item: dict, *, verb: str) -> str:
    """Honest decision detail: only fields actually present in the snapshot."""
    parts: list[str] = []
    who = item.get("decided_by")
    when = item.get("decided_at")
    if who and when:
        parts.append(f"{who} {verb}于 {when}")
    elif who:
        parts.append(f"{who} {verb}")
    elif when:
        parts.append(f"{verb}于 {when}")
    qid = item.get("id")
    if qid:
        parts.append(f"id={qid}")
    return f"（{'；'.join(parts)}）" if parts else ""


def render_question_decisions(brief: dict | None) -> tuple[list[str], list[str]]:
    """Render accepted/resolved decision bodies from the confirmed snapshot.

    Shared by the planner prompt and context packet so both read the same
    snapshot fields and omit unknown/legacy fields instead of fabricating
    ``decided_by``/``decided_at``.
    """
    accepted: list[str] = []
    resolved: list[str] = []
    decisions = (brief or {}).get("question_decisions") or []
    if not isinstance(decisions, list):
        return accepted, resolved
    for item in decisions:
        if not isinstance(item, dict):
            continue
        status_value = item.get("status")
        text = str(item.get("text") or "")
        if status_value == "accepted":
            accepted.append(
                f"{text}{_decision_detail(item, verb='接受')}")
        elif status_value == "resolved":
            folded = item.get("folded_into")
            if isinstance(folded, (dict, list)):
                folded_text = json.dumps(folded, ensure_ascii=False)
            else:
                folded_text = str(folded or "")
            resolved.append(
                f"{text} → {folded_text}"
                f"{_decision_detail(item, verb='收束')}")
    return accepted, resolved


def _insert_question_record(
        conn: sqlite3.Connection, task_id: str, *,
        question_id: str, source: str, source_key: str,
        text: str, raw_text: str | None, status: str,
        blocking: bool, ordinal: int = 0,
        dimension: str | None = None,
        options: list | None = None, recommend: str | None = None,
        why: str | None = None, proposed_by: str = "cindy",
        round_id: str | None = None, created_at: str | None = None,
        ledger_question_id: str | None = None) -> None:
    stamp = created_at or now_iso()
    conn.execute(
        f"INSERT INTO {_QUESTION_RECORD_TABLE} "
        "(id, task_id, source, source_key, question_id, round_id, ordinal, "
        " text, raw_text, dimension, options_json, recommend, why, status, "
        " blocking, proposed_by, decided_by, decided_at, folded_into_json, "
        " evidence_json, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (question_id, task_id, source, source_key,
         ledger_question_id if ledger_question_id is not None else question_id,
         round_id, int(ordinal), text, raw_text, dimension,
         jdumps(options or []), recommend, why, status,
         1 if blocking else 0, proposed_by, None, None, None, "[]",
         stamp, stamp))


def _legacy_question_id(task_id: str, source_key: str,
                        used_ids: set[str]) -> str:
    digest = hashlib.sha1(
        f"{task_id}:{source_key}".encode("utf-8")).hexdigest()[:10]
    base = f"legacy-{digest}"
    candidate = base
    suffix = 2
    while candidate in used_ids:
        candidate = f"{base}-{suffix}"
        suffix += 1
    used_ids.add(candidate)
    return candidate


def _materialize_ledger_questions(conn: sqlite3.Connection, task_id: str,
                                  existing_sources: set[str],
                                  used_ids: set[str]) -> bool:
    """Import structured ledger questions when they carry lifecycle metadata.

    #459 keeps the historical ledger rows as read history; when a question row
    exposes the structured ``blocking`` column (#461) it becomes a lifecycle
    record too. Legacy rows without that metadata are not turned into gates
    that never existed.
    """
    columns = {row["name"] for row in conn.execute(
        "PRAGMA table_info(clarification_questions)").fetchall()}
    if "blocking" not in columns:
        return False
    rows = conn.execute(
        "SELECT q.question_id, q.ordinal, q.text, q.dimension, q.options_json, "
        "q.recommended, q.why, q.blocking, q.round_id, q.created_at "
        "FROM clarification_questions q "
        "JOIN clarification_rounds r ON r.id=q.round_id "
        "WHERE q.task_id=? ORDER BY r.round_no, q.ordinal", (task_id,)).fetchall()
    existing_pairs = {
        (str(existing["question_id"] or ""), str(existing["text"] or "").strip())
        for existing in conn.execute(
            f"SELECT question_id, text FROM {_QUESTION_RECORD_TABLE} "
            "WHERE task_id=?", (task_id,)).fetchall()
        if existing["question_id"]
    }
    created = False
    for row in rows:
        source_key = f"ledger:{row['round_id']}:{row['question_id']}"
        if source_key in existing_sources:
            continue
        raw_text = str(row["text"] or "")
        clean, marker = _strip_leading_markers(raw_text)
        if row["blocking"] is None and marker != "blocking":
            # Historical ledger rows without lifecycle metadata are history,
            # not new gates (their status stays unclassified/other).
            continue
        if (str(row["question_id"] or ""), clean) in existing_pairs:
            # Same question already materialized from another source/proposal.
            existing_sources.add(source_key)
            continue
        blocking = bool(row["blocking"]) or marker == "blocking"
        base = str(row["question_id"] or f"q{int(row['ordinal'] or 0)}")
        qid = base
        suffix = 2
        while qid in used_ids:
            qid = f"{base}-{suffix}"
            suffix += 1
        used_ids.add(qid)
        _insert_question_record(
            conn, task_id, question_id=qid, source="ledger",
            source_key=source_key, text=clean, raw_text=raw_text,
            status="blocking" if blocking else "open", blocking=blocking,
            ordinal=int(row["ordinal"] or 0), dimension=row["dimension"],
            options=jloads(row["options_json"], []),
            recommend=row["recommended"], why=row["why"],
            proposed_by="cindy", round_id=row["round_id"],
            created_at=row["created_at"],
            ledger_question_id=str(row["question_id"]))
        existing_sources.add(source_key)
        created = True
    return created


def _materialize_legacy_brief(conn: sqlite3.Connection, task_id: str,
                              brief: dict | None,
                              existing_sources: set[str],
                              used_ids: set[str],
                              known_texts: dict[str, int] | None = None) -> bool:
    if not isinstance(brief, dict):
        return False
    raw_items = brief.get("open_questions") or []
    if not isinstance(raw_items, list):
        return False
    created = False
    text_counts = known_texts if known_texts is not None else {}
    counts: dict[str, int] = {}
    # Legacy rows must sort after every already-materialized record (ledger or
    # earlier legacy rows); otherwise ordinal 0-based indexing collides.
    max_row = conn.execute(
        f"SELECT COALESCE(MAX(ordinal), 0) AS n FROM {_QUESTION_RECORD_TABLE} "
        "WHERE task_id=?", (task_id,)).fetchone()
    base_ordinal = int(max_row["n"] or 0) if max_row is not None else 0
    for index, raw in enumerate(raw_items, start=1):
        if not isinstance(raw, str):
            raw = str(raw)
        clean, marker = _strip_leading_markers(raw)
        counts[clean] = counts.get(clean, 0) + 1
        occurrence = counts[clean]
        source_key = (f"legacy:{clean}" if occurrence == 1
                      else f"legacy:{clean}#{occurrence}")
        if source_key in existing_sources:
            continue
        # Avoid duplicating a record already materialized from another source
        # (for example a structured question copied into the legacy projection).
        if text_counts.get(clean, 0) >= occurrence:
            continue
        status = "blocking" if marker == "blocking" else "open"
        qid = _legacy_question_id(task_id, source_key, used_ids)
        _insert_question_record(
            conn, task_id, question_id=qid, source="legacy",
            source_key=source_key, text=clean, raw_text=raw,
            status=status, blocking=(status == "blocking"),
            ordinal=index + base_ordinal, dimension=None, proposed_by="cindy")
        existing_sources.add(source_key)
        text_counts[clean] = text_counts.get(clean, 0) + 1
        created = True
    return created


def materialize_questions(conn: sqlite3.Connection, task_id: str, *,
                          stored_brief: dict | None = None,
                          brief_override: dict | None = None) -> bool:
    """Idempotently materialize legacy brief open questions into records.

    Never fabricates ``decided_by``/``decided_at`` and never overwrites an
    existing record (accepted/resolved are terminal). Caller owns the commit.
    """
    rows = conn.execute(
        f"SELECT source_key, id, text FROM {_QUESTION_RECORD_TABLE} "
        "WHERE task_id=?", (task_id,)).fetchall()
    existing_sources = {str(row["source_key"]) for row in rows}
    used_ids = {str(row["id"]) for row in rows}
    known_texts: dict[str, int] = {}
    for row in rows:
        known_texts[str(row["text"])] = known_texts.get(str(row["text"]), 0) + 1
    created = _materialize_ledger_questions(
        conn, task_id, existing_sources, used_ids)
    for brief in (stored_brief, brief_override):
        created = _materialize_legacy_brief(
            conn, task_id, brief, existing_sources, used_ids,
            known_texts) or created
    return created


def _find_question(questions: list[dict], token: str) -> dict:
    for question in questions:
        if question["id"] == token:
            return question
    matches = [q for q in questions if q.get("question_id") == token]
    if len(matches) == 1:
        return matches[0]
    raise ValueError(f"unknown clarification question: {token}")


def _check_expected_version(version: int, expected_version: object) -> None:
    if expected_version is None:
        return
    try:
        expected = int(expected_version)
    except (TypeError, ValueError):
        raise ValueError("expected_version must be an integer")
    if version != expected:
        raise ConflictError(
            f"clarification version changed (expected {expected}, current {version}); retry")


def propose_questions(conn: sqlite3.Connection, task_id: str,
                      questions: list[dict], *, actor: str = "cindy",
                      round_id: str | None = None,
                      commit: bool = True) -> dict:
    """Cindy records structured questions as blocking/open lifecycle records.

    Accepted/resolved cannot be proposed directly; those are human/command
    decisions. #461 tightens dimension/blocking validation at the parser seam.
    """
    task = _require_task(conn, task_id)
    if str(task.get("clarification_status") or "none") not in ACTIVE_STATUSES:
        raise ConflictError("clarification is not active")
    if not isinstance(questions, list) or not questions:
        raise ValueError("questions must be a non-empty list")
    stamp = now_iso()
    records: list[dict] = []
    used_ids = {row["id"] for row in conn.execute(
        f"SELECT id FROM {_QUESTION_RECORD_TABLE} WHERE task_id=?",
        (task_id,)).fetchall()}
    with _atomic(conn):
        for ordinal, raw in enumerate(questions, start=1):
            if not isinstance(raw, dict):
                raise ValueError("each question must be a JSON object")
            text = str(raw.get("text") or "").strip()
            if not text:
                raise ValueError("question.text is required")
            dimension, blocking_flag = (
                clarification_ledger.validate_question_lifecycle(
                    raw, ordinal))
            assert dimension is not None and blocking_flag is not None
            status = str(raw.get("status") or "").strip().lower()
            if status in ("accepted", "resolved"):
                raise ConflictError(f"cannot propose a question already {status}")
            expected_status = "blocking" if blocking_flag else "open"
            if status and status not in ("blocking", "open"):
                raise ValueError(f"invalid question.status: {status!r}")
            if status and status != expected_status:
                raise ValueError(
                    "question.status must match blocking boolean "
                    f"({expected_status})")
            status = expected_status
            blocking = blocking_flag
            base = str(raw.get("id") or raw.get("question_id") or f"q{ordinal}").strip()
            qid = base
            suffix = 2
            while qid in used_ids:
                qid = f"{base}-{suffix}"
                suffix += 1
            used_ids.add(qid)
            source_key = f"proposal:{qid}:{new_id()}"
            _insert_question_record(
                conn, task_id, question_id=qid, source="command",
                source_key=source_key, text=text,
                raw_text=raw.get("raw_text"),
                status=status, blocking=blocking, ordinal=ordinal,
                dimension=dimension,
                options=raw.get("options") or [],
                recommend=raw.get("recommend"), why=raw.get("why"),
                proposed_by="human" if actor == "human" else "cindy",
                round_id=round_id, created_at=stamp)
            records.append({"id": qid, "status": status})
    ledger.emit(
        conn, "clarification.questions_proposed", task_id=task_id,
        actor_type="role" if actor != "human" else "human", actor=actor,
        payload={"question_ids": [r["id"] for r in records],
                 "blocking": [r["id"] for r in records if r["status"] == "blocking"]})
    if commit:
        conn.commit()
        return get_state(conn, task_id)
    return {"task_id": task_id, "questions": records}


# ---- 状态投影 -------------------------------------------------------------


def _missing_fields(content: dict) -> list[str]:
    missing: list[str] = []
    required = CONFIRM_REQUIRED_FIELDS
    if _is_strict_weight(content.get("weight")):
        required += ("constraints", "risks")
    for field in required:
        value = content.get(field)
        if value is None or value == "" or value == []:
            missing.append(field)
    return missing


def _missing_answers(coverage: dict) -> list[str]:
    # A historical unclassified question cannot grant a waiver.
    return [dim for dim in clarification_ledger.STRICT_COVERAGE_DIMENSIONS
            if dim not in coverage["covered"]]


def _require_strict_decisions(conn: sqlite3.Connection, task_id: str, brief: dict) -> None:
    if not _is_strict_weight(brief.get("weight")):
        return
    missing = _missing_answers(clarification_ledger.coverage(conn, task_id, strict=True))
    if missing:
        raise ValueError("严格任务需由 Cindy 补问并由人工逐项回答结构化问题，随后写入简报。待确认项为"
                         + "、".join(DIMENSION_LABELS[dim] for dim in missing))
    fields = _missing_fields(brief)
    if fields:
        raise ValueError("brief missing required fields: " + ", ".join(fields))


def _build_gate(status: str, ready: bool, missing: list[str],
                blocking: list[dict], open_questions: list[dict],
                missing_answers: list[str]) -> dict:
    reasons: list[dict] = []
    if status in ACTIVE_STATUSES:
        if missing_answers:
            reasons.append({"code": "strict_answers_required", "fields": missing_answers})
        if missing:
            reasons.append({"code": "brief_missing_fields", "fields": missing})
        if blocking:
            reasons.append({
                "code": "blocking_questions",
                "question_ids": [q["id"] for q in blocking]})
        if open_questions:
            reasons.append({
                "code": "unaccepted_questions",
                "question_ids": [q["id"] for q in open_questions]})
    # Unaccepted non-blocking open questions do not disable confirm: the UI
    # sends explicit accept intent and the backend accepts + confirms atomically.
    # The reason stays in the projection as a visible notice.
    blocking_reasons = [
        reason for reason in reasons if reason["code"] != "unaccepted_questions"]
    can_confirm = status in ACTIVE_STATUSES and ready and not blocking_reasons
    return {"can_confirm": can_confirm, "reasons": reasons}


def _action_hint(status: str, gate: dict, blocking: list[dict],
                 open_questions: list[dict]) -> dict:
    if status not in ACTIVE_STATUSES:
        kind = {"none": "start_clarification", "confirmed": "confirmed",
                "skipped": "skipped"}.get(status, "wait_human")
        return {"kind": kind, "question_ids": []}
    if any(r["code"] == "strict_answers_required" for r in gate["reasons"]):
        return {"kind": "ask_structured_questions", "question_ids": []}
    if blocking:
        return {"kind": "resolve_blocking",
                "question_ids": [q["id"] for q in blocking]}
    if open_questions:
        return {"kind": "accept_open",
                "question_ids": [q["id"] for q in open_questions]}
    if gate["can_confirm"]:
        return {"kind": "confirm", "question_ids": []}
    missing = next((r.get("fields") for r in gate["reasons"]
                    if r.get("code") == "brief_missing_fields"), None)
    if missing:
        return {"kind": "complete_brief", "question_ids": []}
    return {"kind": "wait_human", "question_ids": []}


def _build_state(conn: sqlite3.Connection, task: dict, *,
                 round_no: int, brief_override: dict | None = None,
                 include_ledger: bool = True) -> dict:
    task_id = str(task["id"])
    status = str(task.get("clarification_status") or "none")
    raw_brief = brief_override if brief_override is not None else task.get("intent_brief")
    if not isinstance(raw_brief, dict):
        raw_brief = None
    ready = brief_ready(raw_brief)
    content = _content_from_brief(raw_brief)
    missing = _missing_fields(content)
    questions = _question_rows(conn, task_id)
    grouped = _group_questions(questions)
    derived_open = _derive_open_questions(questions)
    snapshot = _question_decisions(questions)
    brief = _compat_brief(raw_brief, derived_open, snapshot)
    weight = content.get("weight") or task.get("workflow_weight")
    weight_source = task.get("workflow_weight_source")
    if weight and not weight_source:
        weight_source = "cindy" if raw_brief else None
    plan_shape = _present_plan_shape(
        (raw_brief or {}).get("plan_shape"))
    can_edit = status in ("in_progress", "stale")
    if status == "confirmed":
        can_edit = (not _has_active_run(conn, task_id)
                    and not _has_pending_draft(conn, task_id))
    waiting_for_human = (
        status == "in_progress"
        and tasks_service.waiting_for_human(
            conn, task_id, str(task.get("planner") or "cindy")))
    has_active_run = _has_active_run(conn, task_id)
    can_retry = (status == "in_progress" and not has_active_run
                 and can_clarify(conn, task_id))
    max_rounds = _max_rounds()
    strict = _is_strict_weight(weight)
    ledger_summary = clarification_ledger.summary(
        conn, task_id, strict=strict) if include_ledger else {}
    ledger_summary["max_rounds"] = max_rounds
    coverage_data = (
        ledger_summary["coverage"] if include_ledger
        else clarification_ledger.coverage(conn, task_id, strict=strict))
    gate = _build_gate(
        status, ready, missing, grouped["blocking"], grouped["open"],
        _missing_answers(coverage_data) if strict else [])
    hint = _action_hint(status, gate, grouped["blocking"], grouped["open"])
    version = int(task.get("intent_brief_version") or 0)
    return {
        "task_id": task_id,
        "status": status,
        "version": version,
        "round": round_no,
        "max_rounds": max_rounds,
        "ledger": ledger_summary,
        "coverage": coverage_data,
        "brief": brief,
        "content": content,
        "brief_version": version,
        "ready": ready,
        "missing_fields": missing,
        "questions": grouped,
        "gate": gate,
        "status_label": STATUS_LABELS.get(status, status),
        "action_hint": hint,
        # Legacy compatibility projections (read-only; do not use for gating).
        "blocking_open_questions": [
            q["text"] for q in grouped["blocking"]],
        "accepted_open_questions": [
            q["text"] for q in grouped["accepted"]],
        "legacy_open_questions": [
            q["text"] for q in grouped["open"] if q["source"] == "legacy"],
        "weight": weight,
        "weight_source": weight_source,
        "plan_shape": plan_shape,
        "stale_reason": "任务定义已变更" if status == "stale" else None,
        "waiting_for_human": waiting_for_human,
        "has_active_run": has_active_run,
        "thinking": _is_thinking(conn, task, status) and not waiting_for_human,
        "can_start": status in ("none", "stale", "skipped")
        and can_clarify(conn, task_id),
        "can_retry": can_retry,
        "can_confirm": gate["can_confirm"],
        "can_skip": status in ACTIVE_STATUSES and not strict,
        "can_edit": can_edit,
    }


def render_clarify_state_context(state: dict) -> str:
    """Render server-authoritative remaining questions + summary for Cindy.

    Injected into every clarification-round wake packet (cold and warm) so the
    model never has to infer question state from its own previous prose.
    """
    status = str(state.get("status") or "none")
    gate = state.get("gate") or {}
    questions = state.get("questions") or {}
    blocking = list(questions.get("blocking") or [])
    opening = list(questions.get("open") or [])
    accepted = list(questions.get("accepted") or [])
    resolved = list(questions.get("resolved") or [])
    lines = [
        "## 当前澄清问题状态（系统注入，权威；不要从历史话术推断）",
        f"- 澄清状态：{status}（{state.get('status_label') or status}）；"
        f"简报版本 v{int(state.get('version') or 0)}；"
        f"轮次 {int(state.get('round') or 0)}/{int(state.get('max_rounds') or 0)}",
        f"- 确认门控：can_confirm="
        f"{'true' if gate.get('can_confirm') else 'false'}",
    ]
    for reason in gate.get("reasons") or []:
        code = reason.get("code")
        detail = ""
        if reason.get("fields"):
            detail = "fields=" + ",".join(str(f) for f in reason["fields"])
        elif reason.get("question_ids"):
            detail = "question_ids=" + ",".join(
                str(q) for q in reason["question_ids"])
        lines.append(f"  - 原因：{code}" + (f"（{detail}）" if detail else ""))
    hint = state.get("action_hint") or {}
    if hint.get("kind"):
        ids = ",".join(str(q) for q in (hint.get("question_ids") or []))
        lines.append(f"- 系统行动提示：{hint['kind']}" + (
            f"（question_ids={ids}）" if ids else ""))
    lines.append(
        f"- 状态摘要：待解决阻塞 {len(blocking)} 个；待 human 接受 {len(opening)} 个；"
        f"human 已接受 {len(accepted)} 个；已收束 {len(resolved)} 个")

    def _render(label: str, items: list[dict], *, suffix=None) -> None:
        if not items:
            lines.append(f"- {label}：无")
            return
        lines.append(f"- {label}：")
        for question in items:
            dim = question.get("dimension") or "unclassified"
            text = str(question.get("text") or "")
            extra = suffix(question) if suffix else ""
            lines.append(
                f"  - {question.get('id')} [dimension={dim}] {text}{extra}")

    _render("待解决阻塞问题（blocking=true，需 human 答复或 human 编辑后按 id 收束）",
            blocking)
    _render("待接受的开放问题（blocking=false，不得由 Cindy 代为接受）",
            opening)
    _render("human 已接受（accepted，终态）", accepted)
    _render(
        "已收束（resolved，不再待处理）", resolved,
        suffix=lambda q: (
            f"（folded_into={q.get('folded_into')}）"
            if q.get("folded_into") is not None else ""))
    coverage = state.get("coverage") or {}
    gaps = coverage.get("gaps") or []
    if coverage.get("measurable") and gaps:
        lines.append("")
        lines.append("## 澄清覆盖缺口（系统注入，strict 任务；确认前必须补齐）")
        for gap in gaps:
            dim = str(gap.get("dimension") or "")
            label = DIMENSION_LABELS.get(dim, dim)
            lines.append(f"- 尚未就结构化问题确认：{label}（{dim}）")
        lines.append(
            "- 必须先向 human 补问缺失维度的结构化问题，再将逐项答复和风险处置写入简报。"
            "检查资源边界、验收口径和中断策略，残余风险未决时继续提问。")
    return "\n".join(lines)


def readonly_state(conn: sqlite3.Connection, task_id: str) -> dict:
    """Read-only BriefState projection for context assembly (no writes/commit).

    Used by wake-packet builders so background jobs never take a write lock;
    callers that mutate state still go through :func:`get_state`.
    """
    task = _require_task(conn, task_id)
    return _build_state(
        conn, task, round_no=int(task.get("clarification_round") or 0),
        include_ledger=False)


def get_state(conn: sqlite3.Connection, task_id: str) -> dict:
    task = _require_task(conn, task_id)
    status = str(task.get("clarification_status") or "none")
    if status == "in_progress":
        owned = owns_transaction(conn)
        round_no = sync_question_rounds(conn, task)
        if owned and conn.in_transaction:
            conn.commit()
    else:
        round_no = int(task.get("clarification_round") or 0)
    # Materialize legacy brief questions on read; idempotent and commit only
    # when this read path owns the transaction.
    owned = owns_transaction(conn)
    materialize_questions(
        conn, task_id, stored_brief=task.get("intent_brief")
        if isinstance(task.get("intent_brief"), dict) else None)
    if owned and conn.in_transaction:
        conn.commit()
    task = _require_task(conn, task_id)
    return _build_state(conn, task, round_no=round_no)


class _ValidationRollback(Exception):
    """Carry the read-only validation result out of a rolled-back savepoint."""

    def __init__(self, result: dict):
        super().__init__("validation rollback")
        self.result = result


def _has_historical_decision(conn: sqlite3.Connection, task_id: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM task_brief_versions WHERE task_id=? "
        "AND kind IN ('confirmed','human_edit','skipped') LIMIT 1",
        (task_id,)).fetchone() is not None


def _allow_incoming_legacy_questions(
        conn: sqlite3.Connection, task: dict, previous_version: int) -> bool:
    """Only the initial legacy draft may import open-question strings.

    Once a draft exists (or after confirmation/stale re-entry), question state
    is server-owned: edits to brief text can neither add nor re-arm questions.
    """
    if previous_version != 0:
        return False
    if str(task.get("clarification_status") or "none") != "in_progress":
        return False
    task_id = str(task["id"])
    if _has_historical_decision(conn, task_id):
        return False
    existing = conn.execute(
        f"SELECT 1 FROM {_QUESTION_RECORD_TABLE} WHERE task_id=? LIMIT 1",
        (task_id,)).fetchone()
    return existing is None


def validate_draft(conn: sqlite3.Connection, task_id: str, brief: dict, *,
                   weight: str | None = None, plan_shape: str | None = None,
                   actor: str = "human") -> dict:
    """Validate proposed brief content with the same gate used by confirm.

    Read-only: no version bump, event, projection or question transition is
    persisted. Question state comes from server-owned records; incoming
    ``open_questions`` text is ignored except for the initial legacy draft
    import (matching :func:`save_draft`). Returns the ``BriefState`` projection
    with the proposed content so callers can show authoritative reasons.
    """
    task = _require_task(conn, task_id)
    if not isinstance(brief, dict):
        raise ValueError("brief must be a JSON object")
    merged: dict[str, Any] = dict(brief)
    if weight is not None:
        merged["weight"] = weight
    if plan_shape is not None:
        merged["plan_shape"] = plan_shape
    for server_field in SERVER_BRIEF_FIELDS:
        merged.pop(server_field, None)
    normalized = _normalize_brief(merged, strict=False)
    previous_version = int(task.get("intent_brief_version") or 0)
    round_no = int(task.get("clarification_round") or 0)
    try:
        with _atomic(conn):
            stored = task.get("intent_brief")
            materialize_questions(
                conn, task_id,
                stored_brief=stored if isinstance(stored, dict) else None)
            if (normalized.get("open_questions")
                    and _allow_incoming_legacy_questions(
                        conn, task, previous_version)):
                materialize_questions(
                    conn, task_id, brief_override=normalized)
            fresh = _require_task(conn, task_id)
            result = _build_state(
                conn, fresh, round_no=round_no, brief_override=normalized)
            raise _ValidationRollback(result)
    except _ValidationRollback as rollback:
        return rollback.result


# ---- 状态迁移命令 ---------------------------------------------------------


def recover_after_failed_run(conn: sqlite3.Connection, task_id: str, *,
                             run_id: str, reason: str | None = None) -> dict | None:
    task = _require_task(conn, task_id)
    if str(task.get("clarification_status") or "none") != "in_progress":
        return None
    placeholders = run_status.sql_placeholders(run_status.ACTIVE_RUN_STATUSES)
    other = conn.execute(
        f"SELECT 1 FROM runs WHERE task_id=? AND origin='clarify' AND id<>? "
        f"AND status IN ({placeholders}) LIMIT 1",
        (task_id, run_id, *run_status.ACTIVE_RUN_STATUSES)).fetchone()
    if other is not None:
        return None
    brief = task.get("intent_brief")
    target = "stale" if isinstance(brief, dict) and brief else "none"
    now = now_iso()
    changed = tasks_service.update_task_fields(
        conn, task_id,
        fields={"clarification_status": target},
        extra_where="clarification_status='in_progress'", now=now)
    if changed != 1:
        return None
    ledger.emit(
        conn, "clarification.run_failed", task_id=task_id, run_id=run_id,
        actor_type="system", actor="system",
        payload={"run_id": run_id, "reason": reason or "clarify run failed",
                 "from_status": "in_progress", "status": target})
    conn.commit()
    return get_state(conn, task_id)


def start(conn: sqlite3.Connection, task_id: str, *,
          planner: str | None = None, actor: str = "human",
          reason: str | None = None) -> dict:
    task = _require_task(conn, task_id)
    resolved = _resolve_planner(task, planner)
    if not can_clarify(conn, task_id, planner=resolved):
        raise ConflictError(
            "clarification is not available for this task: only Cindy's first "
            "planning phase on a fresh, non-executed task can be clarified")
    status = str(task.get("clarification_status") or "none")
    active_run = _has_active_run(conn, task_id)
    if status not in ("none", "stale", "skipped") and not (
            status == "in_progress" and not active_run):
        raise ConflictError(f"task {task_id} clarification is {status}")
    now = now_iso()
    version = int(task.get("intent_brief_version") or 0)
    changed = tasks_service.update_task_fields(
        conn, task_id,
        fields={
            "clarification_status": "in_progress",
            "clarification_round": 0,
            "clarification_confirmed_at": None,
        },
        extra_where=(
            "COALESCE(clarification_status,'none')=? AND intent_brief_version=?"),
        extra_params=(status, version),
        now=now)
    if changed != 1:
        raise ConflictError("clarification state changed; retry")
    ledger.emit(
        conn, "clarification.started", task_id=task_id,
        actor_type="human" if actor == "human" else "system", actor=actor,
        payload={"reason": reason, "from_status": status, "planner": resolved})
    conn.commit()
    return get_state(conn, task_id)


def save_draft(conn: sqlite3.Connection, task_id: str, brief: dict, *,
               actor: str = "cindy", reason: str | None = None,
               expected_version: int | None = None) -> dict:
    task = _require_task(conn, task_id)
    status = str(task.get("clarification_status") or "none")
    if status != "in_progress":
        raise ConflictError(
            f"task {task_id} clarification is {status}; "
            "brief drafts are only accepted while in_progress")
    previous_version = int(task.get("intent_brief_version") or 0)
    _check_expected_version(previous_version, expected_version)
    normalized = _normalize_brief(brief, strict=False)
    version = _next_version(task)
    now = now_iso()
    with _atomic(conn):
        materialize_questions(
            conn, task_id,
            stored_brief=task.get("intent_brief")
            if isinstance(task.get("intent_brief"), dict) else None)
        if (normalized.get("open_questions")
                and _allow_incoming_legacy_questions(
                    conn, task, previous_version)):
            materialize_questions(
                conn, task_id, brief_override=normalized)
        questions = _question_rows(conn, task_id)
        normalized["open_questions"] = _derive_open_questions(questions)
        normalized["basis_hash"] = basis_hash(task)
        changed = tasks_service.update_task_fields(
            conn, task_id,
            fields={"intent_brief_json": jdumps(normalized),
                    "intent_brief_version": version},
            extra_where=(
                "clarification_status='in_progress' AND intent_brief_version=?"),
            extra_params=(previous_version,), now=now)
        if changed != 1:
            raise ConflictError("clarification state changed; retry")
        _record_version(conn, task_id, version, "draft", normalized, actor, reason)
        previous = task.get("intent_brief")
        clarification_ledger.record_brief_delta(
            conn, task_id,
            from_version=previous_version,
            to_version=version,
            old_brief=previous if isinstance(previous, dict) else None,
            new_brief=normalized)
        ledger.emit(
            conn, "clarification.brief_drafted", task_id=task_id,
            actor_type="role" if actor != "human" else "human", actor=actor,
            payload={"version": version, "ready": brief_ready(normalized)})
    conn.commit()
    project_brief(conn, task_id, normalized)
    return get_state(conn, task_id)


def _accept_records(conn: sqlite3.Connection, task_id: str,
                    question_ids: list[str], *, now: str) -> list[str]:
    """Transition open questions to accepted (caller owns transaction)."""
    accepted: list[str] = []
    for qid in question_ids:
        cur = conn.execute(
            f"UPDATE {_QUESTION_RECORD_TABLE} "
            "SET status='accepted', decided_by='human', decided_at=?, "
            "updated_at=? WHERE task_id=? AND id=? AND status='open'",
            (now, now, task_id, qid))
        if int(cur.rowcount or 0) != 1:
            raise ConflictError(
                f"question state changed while accepting {qid}; retry")
        accepted.append(qid)
    return accepted


def accept_open_questions(conn: sqlite3.Connection, task_id: str, *,
                          question_ids: list[str] | None = None,
                          actor: str = "human",
                          reason: str | None = None,
                          expected_version: int | None = None) -> dict:
    """Human explicitly accepts non-blocking open questions (persisted).

    Contract: ``question_ids=None`` accepts every currently open question;
    an explicit empty list ``[]`` accepts none (no-op); a list of tokens
    accepts exactly those open questions. Accepted is terminal; blocking and
    resolved questions cannot be accepted. Materialization, validation and
    status transitions share one transaction/savepoint so failures write
    nothing.
    """
    _require_human(actor)
    task = _require_task(conn, task_id)
    status = str(task.get("clarification_status") or "none")
    if status not in ACTIVE_STATUSES:
        raise ConflictError(
            f"task {task_id} clarification is {status}; no open questions to accept")
    previous_version = int(task.get("intent_brief_version") or 0)
    _check_expected_version(previous_version, expected_version)
    if question_ids is not None and (
            not isinstance(question_ids, list)
            or any(not isinstance(item, str) for item in question_ids)):
        raise ValueError("question_ids must be a list of strings")
    now = now_iso()
    with _atomic(conn):
        materialize_questions(
            conn, task_id,
            stored_brief=task.get("intent_brief")
            if isinstance(task.get("intent_brief"), dict) else None)
        questions = _question_rows(conn, task_id)
        opening = [q for q in questions if q["status"] == "open"]
        if question_ids is None:
            targets = [q["id"] for q in opening]
        else:
            targets = []
            for token in question_ids:
                question = _find_question(questions, token)
                if question["status"] == "blocking":
                    raise ValueError(
                        f"blocking question cannot be accepted: {question['id']}")
                if question["status"] == "resolved":
                    raise ValueError(
                        f"resolved question is terminal: {question['id']}")
                if question["status"] == "accepted":
                    continue
                if question["id"] not in targets:
                    targets.append(question["id"])
        accepted = _accept_records(conn, task_id, targets, now=now)
        if accepted:
            ledger.emit(
                conn, "clarification.questions_accepted", task_id=task_id,
                actor_type="human", actor=actor,
                payload={"question_ids": accepted, "reason": reason})
    conn.commit()
    return get_state(conn, task_id)


FOLD_TARGET_FIELDS = (
    CONTENT_LIST_FIELDS + TEXT_FIELDS + ("weight", "plan_shape"))


def _validate_folded_into(folded_into: Any) -> Any:
    """Validate that ``folded_into`` names a brief content field."""
    if folded_into is None:
        raise ValueError("folded_into is required to resolve a question")
    if isinstance(folded_into, str):
        value = folded_into.strip()
        if not value:
            raise ValueError("folded_into is required to resolve a question")
        field = re.split(r"[.\[]", value, maxsplit=1)[0].strip()
        if field not in FOLD_TARGET_FIELDS:
            raise ValueError(
                "folded_into must reference a brief content field: "
                f"{', '.join(FOLD_TARGET_FIELDS)} (got {folded_into!r})")
        return value
    if isinstance(folded_into, dict):
        if not folded_into:
            raise ValueError("folded_into is required to resolve a question")
        field = folded_into.get("field")
        if not isinstance(field, str) or field.strip() not in FOLD_TARGET_FIELDS:
            raise ValueError(
                "folded_into.field must reference a brief content field: "
                f"{', '.join(FOLD_TARGET_FIELDS)} (got {field!r})")
        return folded_into
    raise ValueError("folded_into must be a field reference string or object")


def _human_evidence(conn: sqlite3.Connection, task_id: str,
                    question: dict, *, actor: str) -> list[dict]:
    """Collect audit evidence for resolving a question.

    Human answers come from the append-only clarification ledger (linked to
    the question id). Human edits come from human-authored brief versions
    created after the question was recorded. Neither is fabricated.
    """
    evidence: list[dict] = []
    qid = question.get("question_id") or question.get("id")
    if qid:
        sql = (
            "SELECT question_id, chosen_option, free_text, "
            "accepted_recommendation, source_activity_id, created_at "
            "FROM clarification_answers "
            "WHERE task_id=? AND unlinked=0 AND question_id=?")
        params: list[Any] = [task_id, str(qid)]
        if question.get("round_id"):
            sql += " AND round_id=?"
            params.append(str(question["round_id"]))
        sql += " ORDER BY rowid"
        for row in conn.execute(sql, params).fetchall():
            evidence.append({
                "kind": "human_answer",
                "question_id": row["question_id"],
                "answer": row["chosen_option"],
                "free_text": row["free_text"],
                "accepted_recommendation": (
                    None if row["accepted_recommendation"] is None
                    else bool(row["accepted_recommendation"])),
                "source_activity_id": row["source_activity_id"],
                "created_at": row["created_at"],
            })
    created_at = question.get("created_at")
    # Free-text / plain-text human replies are stored as unlinked answers; they
    # still count as human-answer evidence when they arrived after the question
    # was recorded.
    free_sql = (
        "SELECT question_id, chosen_option, free_text, "
        "accepted_recommendation, source_activity_id, created_at "
        "FROM clarification_answers "
        "WHERE task_id=? AND unlinked=1 AND free_text IS NOT NULL "
        "AND TRIM(free_text) <> ''")
    free_params: list[Any] = [task_id]
    if created_at:
        free_sql += " AND created_at>=?"
        free_params.append(str(created_at))
    free_sql += " ORDER BY rowid"
    for row in conn.execute(free_sql, free_params).fetchall():
        evidence.append({
            "kind": "human_answer",
            "question_id": row["question_id"],
            "answer": None,
            "free_text": row["free_text"],
            "unlinked": True,
            "accepted_recommendation": None,
            "source_activity_id": row["source_activity_id"],
            "created_at": row["created_at"],
        })
    if created_at:
        row = conn.execute(
            "SELECT version, kind, created_at FROM task_brief_versions "
            "WHERE task_id=? AND actor='human' "
            "AND kind IN ('draft','human_edit','confirmed') "
            "AND created_at>=? ORDER BY version DESC LIMIT 1",
            (task_id, str(created_at))).fetchone()
        if row is not None:
            evidence.append({
                "kind": "human_edit",
                "version": int(row["version"]),
                "brief_version_kind": row["kind"],
                "created_at": row["created_at"],
            })
    if actor == "human":
        evidence.append({"kind": "human_decision", "actor": "human"})
    return evidence


def resolve_question(conn: sqlite3.Connection, task_id: str,
                     question_id: str, *, folded_into: Any,
                     actor: str = "cindy", reason: str | None = None) -> dict:
    """Resolve an open/blocking question into the brief (must cite fold field).

    A blocking question may only be resolved by Cindy when a human answer
    exists or a human edited the brief after the question was recorded (or by
    a human decision); Cindy cannot close unanswered blocking questions on its
    own. The evidence used is stored on the record and retained in the
    confirmed snapshot.
    """
    task = _require_task(conn, task_id)
    if str(task.get("clarification_status") or "none") not in ACTIVE_STATUSES:
        raise ConflictError("clarification is not active")
    folded_into = _validate_folded_into(folded_into)
    now = now_iso()
    decided_by = "human" if actor == "human" else "cindy"
    with _atomic(conn):
        materialize_questions(
            conn, task_id,
            stored_brief=task.get("intent_brief")
            if isinstance(task.get("intent_brief"), dict) else None)
        questions = _question_rows(conn, task_id)
        question = _find_question(questions, question_id)
        if question["status"] == "accepted":
            raise ConflictError("accepted question is terminal and cannot be resolved")
        if question["status"] == "resolved":
            raise ConflictError("question is already resolved")
        evidence = _human_evidence(conn, task_id, question, actor=actor)
        human_evidence = [e for e in evidence
                          if e.get("kind") in ("human_answer", "human_edit")]
        if (question["status"] == "blocking" and actor != "human"
                and not human_evidence):
            raise ConflictError(
                "blocking question requires a human answer or human edit before Cindy can resolve it")
        cur = conn.execute(
            f"UPDATE {_QUESTION_RECORD_TABLE} "
            "SET status='resolved', decided_by=?, decided_at=?, "
            "folded_into_json=?, evidence_json=?, updated_at=? "
            "WHERE task_id=? AND id=? AND status IN ('blocking','open')",
            (decided_by, now, jdumps(folded_into), jdumps(evidence), now,
             task_id, question["id"]))
        if int(cur.rowcount or 0) != 1:
            raise ConflictError("question state changed; retry")
        ledger.emit(
            conn, "clarification.question_resolved", task_id=task_id,
            actor_type="human" if actor == "human" else "role", actor=actor,
            payload={"question": question["id"], "folded_into": folded_into,
                     "evidence": evidence, "reason": reason})
    conn.commit()
    return get_state(conn, task_id)



def _validate_accept_ids(questions: list[dict],
                         accept_open_question_ids: list[str] | None) -> list[str]:
    if accept_open_question_ids is None:
        return []
    if not isinstance(accept_open_question_ids, list) or any(
            not isinstance(item, str) for item in accept_open_question_ids):
        raise ValueError("accept_open_question_ids must be a list of strings")
    targets: list[str] = []
    for token in accept_open_question_ids:
        question = _find_question(questions, token)
        if question["status"] == "blocking":
            raise ValueError(
                f"blocking question cannot be accepted: {question['id']}")
        if question["status"] == "resolved":
            raise ValueError(
                f"resolved question is terminal: {question['id']}")
        if question["status"] == "open" and question["id"] not in targets:
            targets.append(question["id"])
    return targets


def confirm(conn: sqlite3.Connection, task_id: str, *,
            brief: dict | None = None, weight: str | None = None,
            plan_shape: str | None = None,
            accept_open: bool = False,
            accept_open_question_ids: list[str] | None = None,
            actor: str = "human", reason: str | None = None,
            expected_version: int | None = None) -> dict:
    """Confirm the brief (human only).

    Canonical accept intent: ``accept_open=True`` (accept every open question)
    or ``accept_open_question_ids=[...]``. Legacy aliases live only at the API
    boundary. Legacy materialization and validation share the write
    transaction so failures leave no partial rows.
    """
    _require_human(actor)
    task = _require_task(conn, task_id)
    status = str(task.get("clarification_status") or "none")
    if status not in ACTIVE_STATUSES:
        raise ConflictError(f"task {task_id} clarification is {status}; cannot confirm")
    previous_version = int(task.get("intent_brief_version") or 0)
    _check_expected_version(previous_version, expected_version)
    merged: dict[str, Any] = dict(brief if brief is not None else (
        task.get("intent_brief") if isinstance(task.get("intent_brief"), dict) else {}))
    if weight is not None:
        merged["weight"] = weight
    if plan_shape is not None:
        merged["plan_shape"] = plan_shape
    for server_field in SERVER_BRIEF_FIELDS:
        merged.pop(server_field, None)
    normalized = _normalize_brief(merged, strict=True)
    now = now_iso()
    version = _next_version(task)
    with _atomic(conn):
        materialize_questions(
            conn, task_id,
            stored_brief=task.get("intent_brief")
            if isinstance(task.get("intent_brief"), dict) else None)
        questions = _question_rows(conn, task_id)
        blocking = [q for q in questions if q["status"] == "blocking"]
        opening = [q for q in questions if q["status"] == "open"]
        if blocking:
            raise ValueError(
                "阻塞性开放问题未解决，不能点击「确认规划」："
                + "；".join(q["text"] for q in blocking[:3])
                + ("…" if len(blocking) > 3 else ""))
        _require_strict_decisions(conn, task_id, normalized)
        target_ids = _validate_accept_ids(
            questions, accept_open_question_ids)
        if accept_open:
            target_ids = [q["id"] for q in opening]
        remaining = [q for q in opening if q["id"] not in set(target_ids)]
        if remaining:
            raise ValueError(
                "open questions remain; pass accept_open=true or "
                "accept_open_question_ids covering every open question")
        accepted_ids = _accept_records(conn, task_id, target_ids, now=now)
        questions = _question_rows(conn, task_id)
        normalized["open_questions"] = _derive_open_questions(questions)
        normalized["question_decisions"] = _question_decisions(questions)
        if _is_strict_weight(normalized.get("weight")):
            normalized["risk_review_version"] = 1
        normalized["basis_hash"] = basis_hash(task)
        normalized["confirmed_at"] = now
        normalized["confirmed_by"] = "human"
        weight_value = normalized["weight"]
        weight_reason = "澄清阶段确认：" + (
            normalized.get("weight_rationale") or "human 在澄清阶段确认")
        changed = tasks_service.update_task_fields(
            conn, task_id,
            fields={
                "clarification_status": "confirmed",
                "intent_brief_json": jdumps(normalized),
                "intent_brief_version": version,
                "clarification_confirmed_at": now,
                "clarification_basis_hash": normalized["basis_hash"],
                "workflow_weight": weight_value,
                "workflow_weight_source": "human",
                "workflow_weight_reason": weight_reason,
            },
            extra_where=(
                "clarification_status=? AND intent_brief_version=?"),
            extra_params=(status, previous_version), now=now)
        if changed != 1:
            raise ConflictError("clarification state changed; retry")
        if accepted_ids:
            ledger.emit(
                conn, "clarification.questions_accepted", task_id=task_id,
                actor_type="human", actor=actor,
                payload={"question_ids": accepted_ids, "reason": reason})
        _record_version(conn, task_id, version, "confirmed", normalized, actor, reason)
        previous = task.get("intent_brief")
        clarification_ledger.record_brief_delta(
            conn, task_id,
            from_version=previous_version,
            to_version=version,
            old_brief=previous if isinstance(previous, dict) else None,
            new_brief=normalized)
        ledger.emit(
            conn, "clarification.confirmed", task_id=task_id,
            actor_type="human", actor=actor,
            payload={"version": version, "weight": weight_value,
                     "plan_shape": normalized.get("plan_shape")})
        _close_clarification_todo(
            conn, task_id, actor=actor, note="clarification_confirmed", now=now)
    conn.commit()
    project_brief(conn, task_id, normalized)
    return get_state(conn, task_id)


def skip(conn: sqlite3.Connection, task_id: str, *,
         actor: str = "human", reason: str | None = None,
         expected_version: int | None = None) -> dict:
    _require_human(actor)
    task = _require_task(conn, task_id)
    status = str(task.get("clarification_status") or "none")
    if status not in ACTIVE_STATUSES:
        raise ConflictError(f"task {task_id} clarification is {status}; cannot skip")
    if _is_strict_weight(_task_effective_weight(task)):
        raise ValueError("严格任务需确认简报，不能跳过澄清")
    previous_version = int(task.get("intent_brief_version") or 0)
    _check_expected_version(previous_version, expected_version)
    now = now_iso()
    brief = task.get("intent_brief")
    if not isinstance(brief, dict):
        brief = {}
    version = _next_version(task)
    with _atomic(conn):
        materialize_questions(
            conn, task_id,
            stored_brief=brief if brief else None)
        questions = _question_rows(conn, task_id)
        unresolved = [q for q in questions
                      if q["status"] in OPEN_QUESTION_STATUSES]
        unresolved_texts = [q["text"] for q in unresolved]
        # Skipping never approves unresolved questions: record them in the
        # skipped snapshot/audit rather than fabricating a confirmed brief.
        skipped_brief = dict(brief)
        skipped_brief["open_questions"] = _derive_open_questions(questions)
        skipped_brief["question_decisions"] = _question_decisions(questions)
        changed = tasks_service.update_task_fields(
            conn, task_id,
            fields={
                "clarification_status": "skipped",
                "intent_brief_version": version,
                "clarification_confirmed_at": now,
                "clarification_basis_hash": basis_hash(task),
            },
            extra_where=(
                "clarification_status=? AND intent_brief_version=?"),
            extra_params=(status, previous_version), now=now)
        if changed != 1:
            raise ConflictError("clarification state changed; retry")
        _record_version(
            conn, task_id, version, "skipped", skipped_brief, actor, reason)
        ledger.emit(
            conn, "clarification.skipped", task_id=task_id,
            actor_type="human", actor=actor,
            payload={"version": version, "reason": reason,
                     "open_questions": unresolved_texts,
                     "unresolved_not_approved": bool(unresolved)})
        _close_clarification_todo(
            conn, task_id, actor=actor, note="clarification_skipped", now=now)
    conn.commit()
    return get_state(conn, task_id)


def update_brief(conn: sqlite3.Connection, task_id: str, brief: dict, *,
                 actor: str = "human", reason: str | None = None,
                 expected_version: int | None = None) -> dict:
    """human 在确认后编辑简报内容；服务端持有问题状态不被文本改写。"""
    _require_human(actor)
    task = _require_task(conn, task_id)
    if str(task.get("clarification_status") or "none") != "confirmed":
        raise ConflictError(
            f"task {task_id} clarification is {task.get('clarification_status')}; "
            "only confirmed briefs can be edited")
    if _has_active_run(conn, task_id):
        raise ConflictError("a run is active; wait for it to finish before editing the brief")
    if _has_pending_draft(conn, task_id):
        raise ConflictError("a workflow draft is pending; decide it before editing the brief")
    previous_version = int(task.get("intent_brief_version") or 0)
    _check_expected_version(previous_version, expected_version)
    normalized = _normalize_brief(brief, strict=True)
    _require_strict_decisions(conn, task_id, normalized)
    # Content-only edit: a text prefix cannot introduce/close question state.
    if split_open_questions(normalized)["blocking"]:
        raise ValueError(
            "阻塞性开放问题未解决，不能点击「确认规划」："
            + "；".join(split_open_questions(normalized)["blocking"][:3]))
    now = now_iso()
    version = _next_version(task)
    with _atomic(conn):
        materialize_questions(
            conn, task_id,
            stored_brief=task.get("intent_brief")
            if isinstance(task.get("intent_brief"), dict) else None)
        questions = _question_rows(conn, task_id)
        normalized["open_questions"] = _derive_open_questions(questions)
        normalized["question_decisions"] = _question_decisions(questions)
        if _is_strict_weight(normalized.get("weight")):
            normalized["risk_review_version"] = 1
        normalized["basis_hash"] = basis_hash(task)
        normalized["confirmed_at"] = now
        normalized["confirmed_by"] = "human"
        weight_value = normalized["weight"]
        weight_reason = "澄清阶段确认：" + (
            normalized.get("weight_rationale") or "human 编辑简报后确认")
        changed = tasks_service.update_task_fields(
            conn, task_id,
            fields={
                "intent_brief_json": jdumps(normalized),
                "intent_brief_version": version,
                "clarification_confirmed_at": now,
                "clarification_basis_hash": normalized["basis_hash"],
                "workflow_weight": weight_value,
                "workflow_weight_source": "human",
                "workflow_weight_reason": weight_reason,
            },
            extra_where=(
                "clarification_status='confirmed' AND intent_brief_version=?"),
            extra_params=(previous_version,), now=now)
        if changed != 1:
            raise ConflictError("clarification state changed; retry")
        _record_version(conn, task_id, version, "human_edit", normalized, actor, reason)
        ledger.emit(
            conn, "clarification.brief_edited", task_id=task_id,
            actor_type="human", actor=actor,
            payload={"version": version, "weight": weight_value})
    conn.commit()
    project_brief(conn, task_id, normalized)
    return get_state(conn, task_id)


def mark_stale(conn: sqlite3.Connection, task_id: str, *,
               reason: str | None = None, actor: str = "system") -> dict | None:
    task = _require_task(conn, task_id)
    status = str(task.get("clarification_status") or "none")
    if status not in ("confirmed", "skipped"):
        return None
    if has_workflow(conn, task_id):
        return None
    current = basis_hash(task)
    if current == task.get("clarification_basis_hash"):
        return None
    now = now_iso()
    changed = tasks_service.update_task_fields(
        conn, task_id,
        fields={"clarification_status": "stale"},
        extra_where="clarification_status=?", extra_params=(status,), now=now)
    if changed != 1:
        return None
    ledger.emit(
        conn, "clarification.stale", task_id=task_id,
        actor_type="system", actor=actor,
        payload={"reason": reason or "任务定义已变更", "basis_hash": current})
    try:
        # System pseudo-senders are notification-only (human cannot reply to
        # them), so the actionable stale reminder comes from the planner.
        planner = str(task.get("planner") or "cindy")
        tasks_service.mention(
            conn, task_id, planner, "human",
            f"任务定义已变更，请在任务简报卡点击「确认规划」或「直接规划」：{reason or '任务定义已变更'}",
            context=MentionContext.CLARIFICATION_STALE)
    except Exception:  # noqa: BLE001 —— 提醒失败不阻断 stale 状态
        pass
    conn.commit()
    return get_state(conn, task_id)


# ---- 轮次统计（从 clarification 抽出的共享只读/投影辅助） -------------------


def _question_block_questions(message: str) -> list[Any] | None:
    # Historical round counting reads old blocks that predate lifecycle fields.
    block = mention_intent.parse_question_block(
        message, strict=False, lifecycle=True, allow_legacy=True)
    if block.status is not mention_intent.QuestionBlockStatus.RENDERABLE:
        return None
    return block.questions


def _has_malformed_question_block(message: str, *,
                                  allow_legacy: bool = False) -> bool:
    if QUESTION_BLOCK_RE.search(message or "") is None:
        return False
    block = mention_intent.parse_question_block(
        message, strict=False, lifecycle=True, allow_legacy=allow_legacy)
    return block.status is mention_intent.QuestionBlockStatus.INVALID


def _rounds_any_mention() -> bool:
    return bool(getattr(config, "CLARIFY_ROUNDS_ANY_MENTION", False))


def _mention_rows(conn: sqlite3.Connection, task: dict) -> list[Any]:
    started = conn.execute(
        "SELECT ts FROM events WHERE task_id=? AND event_type='clarification.started' "
        "ORDER BY ts DESC LIMIT 1", (task["id"],)).fetchone()
    since = str(started["ts"]) if started else ""
    planner = str(task.get("planner") or "cindy")
    rows = conn.execute(
        "SELECT id, role_slug, run_id, payload_json, created_at FROM activities "
        "WHERE task_id=? AND kind='mention' AND created_at>=? "
        "ORDER BY created_at, id", (task["id"], since)).fetchall()
    out: list[Any] = []
    for row in rows:
        role = str(row["role_slug"] or "")
        if role != planner and not roles_service.is_onboarding(conn, role):
            continue
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict) or payload.get("target") != "human":
            continue
        out.append((row, str(payload.get("message") or ""), payload))
    return out


def count_question_rounds(conn: sqlite3.Connection, task: dict) -> int:
    any_mention = _rounds_any_mention()
    count = 0
    seen_turns: set[str] = set()
    for row, message, payload in _mention_rows(conn, task):
        # New invalid blocks are rejected at the write seam and carry a
        # persisted diagnostic; they must not count via the read-side
        # legacy-tolerant parser. Historical blocks carry no diagnostic and
        # are still counted.
        if not any_mention and payload.get("invalid_question"):
            continue
        counts = any_mention or _question_block_questions(message) is not None
        if not counts:
            continue
        run_id = row["run_id"]
        turn = f"run:{run_id}" if run_id else f"mention:{row['id']}"
        if turn in seen_turns:
            continue
        seen_turns.add(turn)
        count += 1
    return min(count, _max_rounds())


def question_round_count(conn: sqlite3.Connection, task: dict) -> int:
    if _rounds_any_mention():
        return count_question_rounds(conn, task)
    recorded = clarification_ledger.recorded_round_count(conn, task["id"])
    if recorded > 0:
        return recorded
    return count_question_rounds(conn, task)


ROUND_MISMATCH_EVENT = "clarification.round_mismatch"


def _audit_round_mismatch_once(conn: sqlite3.Connection, task_id: str,
                               ledger_rounds: int, derived_rounds: int) -> int:
    existing = conn.execute(
        "SELECT 1 FROM events WHERE event_type=? AND task_id=? LIMIT 1",
        (ROUND_MISMATCH_EVENT, task_id)).fetchone()
    if existing is not None:
        return 0
    ledger.emit(
        conn, ROUND_MISMATCH_EVENT, task_id=task_id,
        actor_type="system", actor="system",
        payload={"ledger_rounds": int(ledger_rounds),
                 "derived_rounds": int(derived_rounds),
                 "authoritative": "ledger"})
    return 1


def _project_round_from_ledger(conn: sqlite3.Connection,
                               task: dict) -> int | None:
    if _rounds_any_mention():
        return None
    recorded = clarification_ledger.recorded_round_count(conn, task["id"])
    if recorded <= 0:
        return None
    derived = count_question_rounds(conn, task)
    if derived != recorded:
        _audit_round_mismatch_once(conn, task["id"], recorded, derived)
    if int(task.get("clarification_round") or 0) != recorded:
        tasks_service.update_task_fields(
            conn, task["id"],
            fields={"clarification_round": recorded},
            touch_updated_at=False)
    return recorded


def owns_transaction(conn: sqlite3.Connection) -> bool:
    return not conn.in_transaction


def sync_question_rounds(conn: sqlite3.Connection, task: dict) -> int:
    current = int(task.get("clarification_round") or 0)
    if str(task.get("clarification_status") or "none") != "in_progress":
        return current
    recorded = clarification_ledger.recorded_round_count(conn, task["id"])
    actual = question_round_count(conn, task)
    if recorded > 0 and not _rounds_any_mention():
        derived = count_question_rounds(conn, task)
        if derived != recorded:
            _audit_round_mismatch_once(conn, task["id"], recorded, derived)
    if actual != current:
        tasks_service.update_task_fields(
            conn, task["id"],
            fields={"clarification_round": actual},
            extra_where="clarification_status='in_progress'",
            touch_updated_at=False)
    return actual


# ---- 任务删除级联 ----------------------------------------------------------


def delete_for_task(conn: sqlite3.Connection, task_id: str) -> None:
    """Delete a task's question lifecycle records (physical task deletion).

    Owning-module seam for the hard-delete cleanup; ``clarification_ledger``
    deletes its own append-only ledger tables and ``tasks.transition.delete``
    calls both. The caller owns the transaction; this never commits.
    """
    conn.execute(
        f"DELETE FROM {_QUESTION_RECORD_TABLE} WHERE task_id=?", (str(task_id),))


class BriefSession:
    """Task-scoped facade over the BriefSession commands (thin convenience).

    Module-level functions remain the canonical interface; this class binds a
    connection + task id so callers (and tests) can exercise the lifecycle
    without repeating the coordinates::

        session = BriefSession(conn, task_id)
        session.start()
        session.save_draft(brief)
        session.accept_open_questions(question_ids=[qid])
        session.confirm(accept_open=True)
        state = session.state()
    """

    def __init__(self, conn: sqlite3.Connection, task_id: str):
        self.conn = conn
        self.task_id = task_id

    def state(self) -> dict:
        return get_state(self.conn, self.task_id)

    get_state = state

    def start(self, *, planner: str | None = None, actor: str = "human",
              reason: str | None = None) -> dict:
        return start(self.conn, self.task_id, planner=planner, actor=actor,
                     reason=reason)

    def save_draft(self, brief: dict, *, actor: str = "cindy",
                   reason: str | None = None,
                   expected_version: int | None = None) -> dict:
        return save_draft(self.conn, self.task_id, brief, actor=actor,
                          reason=reason, expected_version=expected_version)

    def propose_questions(self, questions: list[dict], *, actor: str = "cindy",
                          round_id: str | None = None,
                          commit: bool = True) -> dict:
        return propose_questions(self.conn, self.task_id, questions,
                                 actor=actor, round_id=round_id, commit=commit)

    def resolve_question(self, question_id: str, *, folded_into: Any,
                         actor: str = "cindy",
                         reason: str | None = None) -> dict:
        return resolve_question(self.conn, self.task_id, question_id,
                                folded_into=folded_into, actor=actor,
                                reason=reason)

    def accept_open_questions(self, *, question_ids: list[str] | None = None,
                              actor: str = "human",
                              reason: str | None = None,
                              expected_version: int | None = None) -> dict:
        return accept_open_questions(
            self.conn, self.task_id, question_ids=question_ids, actor=actor,
            reason=reason, expected_version=expected_version)

    def confirm(self, *, brief: dict | None = None, weight: str | None = None,
                plan_shape: str | None = None, accept_open: bool = False,
                accept_open_question_ids: list[str] | None = None,
                actor: str = "human", reason: str | None = None,
                expected_version: int | None = None) -> dict:
        return confirm(self.conn, self.task_id, brief=brief, weight=weight,
                       plan_shape=plan_shape, accept_open=accept_open,
                       accept_open_question_ids=accept_open_question_ids,
                       actor=actor, reason=reason,
                       expected_version=expected_version)

    def skip(self, *, actor: str = "human", reason: str | None = None,
             expected_version: int | None = None) -> dict:
        return skip(self.conn, self.task_id, actor=actor, reason=reason,
                    expected_version=expected_version)

    def update_brief(self, brief: dict, *, actor: str = "human",
                     reason: str | None = None,
                     expected_version: int | None = None) -> dict:
        return update_brief(self.conn, self.task_id, brief, actor=actor,
                            reason=reason, expected_version=expected_version)

    def validate_draft(self, brief: dict, *, weight: str | None = None,
                       plan_shape: str | None = None,
                       actor: str = "human") -> dict:
        return validate_draft(self.conn, self.task_id, brief, weight=weight,
                              plan_shape=plan_shape, actor=actor)

    def mark_stale(self, *, reason: str | None = None,
                   actor: str = "system") -> dict | None:
        return mark_stale(self.conn, self.task_id, reason=reason, actor=actor)
