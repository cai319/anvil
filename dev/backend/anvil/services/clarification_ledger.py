"""Clarification Ledger：澄清阶段问题批次的持久事实层（#348）。

每次 Cindy 发出合法的 ``anvil-questions`` 批次时，服务端在 mention 写入的同一
事务内记录一轮（``clarification_rounds``）及本轮题目（``clarification_questions``）。
后续 ticket 在此基础上增量补充回答（answers）与简报变化（brief deltas），
因此这里的表以稳定 id 与 ``round_id`` / ``question_id`` 为锚点，不重写。

写入幂等键：
- 轮：``(task, run)``；没有 run 时退化为来源 activity id。
- 题：``(round, question_id)``。

轮次是「一次合法问题批次」的身份（ADR-0004）。读侧只暴露记录，不重新解析聊天。
"""
from __future__ import annotations

import re
import sqlite3

from ..util import jdumps, jloads, new_id, now_iso

# 防御上限：v1 全量返回，超出截断并标注。
MAX_LEDGER_ROUNDS = 50
MAX_LEDGER_QUESTIONS = 200
MAX_LEDGER_BRIEF_DELTAS = 1000

# #353 历史回填：升级前的 ClarifyQuestions 只发纯文本，回传格式固定为
# ``Q<n> <题干> → <选项 key>. <选项文本>``；``补充：`` 是轮级自由文本。
_LEGACY_ANSWER_LINE_RE = re.compile(
    r"^Q(?P<ordinal>\d+)\s+(?P<text>.+?)\s+→\s*(?P<option>[^.\s]+)\.\s*(?P<label>.*)$")
_LEGACY_SUPPLEMENT_RE = re.compile(r"^补充[：:]\s*(?P<text>.*)$")
_LEGACY_HEADER_RE = re.compile(r"^回答\s+.+\s+的问题[：:]\s*$")

#: ``other`` 表示没有可归因的方面，不计入覆盖度（#352）。
NON_COVERING_DIMENSION = "other"
#: strict 确认必须具备本次澄清周期的结构化答复。
STRICT_COVERAGE_DIMENSIONS = ("constraints", "risks", "acceptance")


_ROUND_COLUMNS = (
    "id, task_id, round_no, run_id, source_activity_id, format_valid, "
    "diagnostic, created_at")
_QUESTION_COLUMNS = (
    "id, round_id, question_id, ordinal, text, dimension, blocking, "
    "options_json, recommended, why, created_at")
_ANSWER_COLUMNS = (
    "id, task_id, round_id, question_id, chosen_option, free_text, "
    "source_activity_id, accepted_recommendation, unlinked, created_at")
_BRIEF_DELTA_COLUMNS = (
    "id, task_id, round_id, from_version, to_version, field, change_type, "
    "old_value_json, new_value_json, created_at")

# 简报字段变化（#350）覆盖的字段：文本字段按值比较，列表字段忽略纯顺序变化。
# ``open_questions`` 是问题生命周期的只读兼容投影（#458/#459），不再作为简报
# 内容字段产生字段 diff。
_LIST_BRIEF_FIELDS = (
    "non_goals", "constraints", "acceptance", "assumptions", "risks")
_TEXT_BRIEF_FIELDS = (
    "goal", "true_intent", "weight_rationale", "plan_shape_rationale",
    "weight", "plan_shape")
BRIEF_DELTA_FIELDS = _TEXT_BRIEF_FIELDS + _LIST_BRIEF_FIELDS

# 澄清维度固定枚举（#354/#461）。新问题必须声明结构化维度；``other`` 只保留
# 给历史未分类数据（读侧映射），新写入不得使用。
STRUCTURED_DIMENSIONS = (
    "goal", "true_intent", "non_goals", "constraints", "acceptance",
    "assumptions", "risks", "delivery_basis")
CLARIFICATION_DIMENSIONS = STRUCTURED_DIMENSIONS + ("other",)


def _dimension_key(value: object) -> str:
    key = str(value).strip().lower() if value is not None else ""
    return key if key in CLARIFICATION_DIMENSIONS else "other"


def validate_question_lifecycle(
        question: object, index: int = 1, *,
        allow_legacy: bool = False) -> tuple[str | None, bool | None]:
    """Single contract helper for clarification question lifecycle metadata (#461).

    New questions must declare a fixed-enum ``dimension`` (never ``other``)
    and a boolean ``blocking`` flag. Historical/backfill rows may predate that
    contract: with ``allow_legacy=True`` missing/unknown metadata is preserved
    as ``None`` (unclassified) instead of rejected, so historical rounds and
    answers stay readable and coverage is honestly unmeasurable.
    """
    if not isinstance(question, dict):
        raise ValueError(f"question {index} must be an object")
    raw_dimension = question.get("dimension")
    dimension = str(raw_dimension or "").strip().lower()
    raw_blocking = question.get("blocking")
    if allow_legacy:
        if dimension in CLARIFICATION_DIMENSIONS:
            safe_dimension: str | None = dimension
        else:
            safe_dimension = None
        safe_blocking: bool | None = (
            raw_blocking if isinstance(raw_blocking, bool) else None)
        return safe_dimension, safe_blocking
    if dimension not in STRUCTURED_DIMENSIONS:
        raise ValueError(
            f"question {index} dimension must be one of "
            f"{', '.join(STRUCTURED_DIMENSIONS)} (got "
            f"{raw_dimension!r})")
    if not isinstance(raw_blocking, bool):
        raise ValueError(
            f"question {index} blocking must be a boolean (got {raw_blocking!r})")
    return dimension, raw_blocking


def _lifecycle_question(
        question: object, index: int, *,
        allow_legacy: bool = False) -> tuple[str | None, bool | None]:
    return validate_question_lifecycle(
        question, index, allow_legacy=allow_legacy)


def _collapse_whitespace(value: object) -> str:
    """Collapse runs of whitespace; the single normalizer for text compares."""
    return " ".join(str(value).split())


def _option_key_set(options: object) -> set[str]:
    """Stored option keys; tolerates legacy/malformed ``options_json`` values."""
    if not isinstance(options, list):
        return set()
    return {str(opt.get("key")) for opt in options
            if isinstance(opt, dict) and opt.get("key") is not None}


def _canonical_scalar(value: object) -> str | None:
    if value is None:
        return None
    text = _collapse_whitespace(value)
    return text or None


def _canonical_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    items: list[str] = []
    for item in value:
        if item is None:
            continue
        text = _collapse_whitespace(item)
        if text:
            items.append(text)
    return items


def _is_empty(value: object) -> bool:
    return value is None or value == "" or value == []


def _change_type(old: object, new: object) -> str:
    if _is_empty(old) and not _is_empty(new):
        return "added"
    if _is_empty(new) and not _is_empty(old):
        return "removed"
    return "changed"


def brief_field_deltas(old_brief: dict | None,
                       new_brief: dict | None) -> list[dict]:
    """服务端字段级 diff：空白归一化、列表忽略纯顺序变化。

    返回 ``[{field, change_type, old_value, new_value}]``。文本字段按归一化后
    的值比较；列表字段按排序后的多重集合比较，只有真实条目增删/改才记录。
    """
    old_brief = old_brief if isinstance(old_brief, dict) else {}
    new_brief = new_brief if isinstance(new_brief, dict) else {}
    deltas: list[dict] = []
    for field in BRIEF_DELTA_FIELDS:
        if field in _LIST_BRIEF_FIELDS:
            old = _canonical_list(old_brief.get(field))
            new = _canonical_list(new_brief.get(field))
            if sorted(old) == sorted(new):
                continue
        else:
            old = _canonical_scalar(old_brief.get(field))
            new = _canonical_scalar(new_brief.get(field))
            if old == new:
                continue
        deltas.append({
            "field": field,
            "change_type": _change_type(old, new),
            "old_value": old,
            "new_value": new,
        })
    return deltas


def record_brief_delta(conn: sqlite3.Connection, task_id: str, *,
                       from_version: int, to_version: int,
                       old_brief: dict | None,
                       new_brief: dict | None) -> dict:
    """记录一次草稿保存的字段变化；挂到当前轮次，幂等，不提交事务。

    当前轮次是任务已有记录中的最新一轮；没有轮次时 ``round_id`` 为 NULL，
    只保留版本 diff，绝不发明轮次。
    """
    deltas = brief_field_deltas(old_brief, new_brief)
    round_row = _latest_round(conn, task_id)
    round_id = round_row["id"] if round_row is not None else None
    if not deltas:
        return {"round_id": round_id, "recorded": 0, "changes": []}
    created_at = now_iso()
    inserted = 0
    for delta in deltas:
        cur = conn.execute(
            "INSERT OR IGNORE INTO clarification_brief_deltas "
            "(id, task_id, round_id, from_version, to_version, field, "
            " change_type, old_value_json, new_value_json, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (new_id(), task_id, round_id, int(from_version), int(to_version),
             delta["field"], delta["change_type"],
             jdumps(delta["old_value"]), jdumps(delta["new_value"]),
             created_at))
        inserted += max(int(cur.rowcount or 0), 0)
    return {"round_id": round_id, "recorded": inserted, "changes": deltas}


def delete_for_task(conn: sqlite3.Connection, task_id: str) -> None:
    """Delete a task's clarification ledger rows (physical task deletion).

    Clarification rows are append-only for the life of the task; hard task
    deletion is the only cleanup path. ``clarification_answers`` can also be
    tied to activities, which the task-deletion cascade removes separately.
    The caller owns the transaction; this never commits.
    """
    tid = str(task_id)
    # ``clarification_question_records`` is owned by ``brief_session``; task
    # deletion calls ``brief_session.delete_for_task`` alongside this helper.
    conn.execute("DELETE FROM clarification_brief_deltas WHERE task_id=?", (tid,))
    conn.execute("DELETE FROM clarification_answers WHERE task_id=?", (tid,))
    conn.execute("DELETE FROM clarification_questions WHERE task_id=?", (tid,))
    conn.execute("DELETE FROM clarification_rounds WHERE task_id=?", (tid,))


def _existing_round(conn: sqlite3.Connection, task_id: str, *,
                    run_id: str | None,
                    source_activity_id: int | None) -> sqlite3.Row | None:
    if run_id:
        return conn.execute(
            f"SELECT {_ROUND_COLUMNS} FROM clarification_rounds "
            "WHERE task_id=? AND run_id=? ORDER BY round_no LIMIT 1",
            (task_id, str(run_id))).fetchone()
    if source_activity_id is not None:
        return conn.execute(
            f"SELECT {_ROUND_COLUMNS} FROM clarification_rounds "
            "WHERE source_activity_id=? LIMIT 1",
            (int(source_activity_id),)).fetchone()
    return None


def _next_round_no(conn: sqlite3.Connection, task_id: str,
                   hint: int | None) -> int:
    row = conn.execute(
        "SELECT COALESCE(MAX(round_no),0) AS n FROM clarification_rounds "
        "WHERE task_id=?", (task_id,)).fetchone()
    current = int(row["n"] or 0)
    if hint is not None:
        return max(current + 1, int(hint))
    return current + 1


def _question_identity(question: dict, ordinal: int,
                       used: set[str]) -> str:
    raw = question.get("id")
    base = str(raw).strip() if raw is not None else ""
    if not base:
        base = f"q{ordinal}"
    candidate = base
    suffix = 2
    while candidate in used:
        candidate = f"{base}-{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def record_round(conn: sqlite3.Connection, task_id: str, *,
                 questions: list[dict] | None = None,
                 run_id: str | None = None,
                 source_activity_id: int | None = None,
                 round_no: int | None = None,
                 format_valid: bool = True,
                 diagnostic: str | None = None,
                 created_at: str | None = None,
                 allow_legacy_lifecycle: bool = False) -> dict:
    """Record one clarification round and its questions; idempotent.

    The caller must own the transaction: this function never commits.  A
    duplicate delivery for the same ``run_id`` (or source activity) returns the
    existing round instead of inserting a second one.
    """
    existing = _existing_round(
        conn, task_id, run_id=run_id, source_activity_id=source_activity_id)
    if existing is not None:
        return {
            "id": existing["id"],
            "round": int(existing["round_no"]),
            "created": False,
            "question_count": int(conn.execute(
                "SELECT COUNT(*) AS n FROM clarification_questions "
                "WHERE round_id=?", (existing["id"],)).fetchone()["n"]),
        }

    validated: list[tuple[dict, str | None, bool | None]] = []
    for ordinal, question in enumerate(questions or [], start=1):
        dimension, blocking = _lifecycle_question(
            question, ordinal, allow_legacy=allow_legacy_lifecycle)
        validated.append((question, dimension, blocking))
    resolved_no = _next_round_no(conn, task_id, round_no)
    round_id = new_id()
    stamp = created_at or now_iso()
    conn.execute(
        "INSERT INTO clarification_rounds "
        "(id, task_id, round_no, run_id, source_activity_id, format_valid, "
        " diagnostic, created_at) VALUES (?,?,?,?,?,?,?,?)",
        (round_id, task_id, resolved_no,
         str(run_id) if run_id else None,
         int(source_activity_id) if source_activity_id is not None else None,
         1 if format_valid else 0, diagnostic, stamp))

    used: set[str] = set()
    for ordinal, (question, dimension, blocking) in enumerate(
            validated, start=1):
        question_id = _question_identity(question, ordinal, used)
        conn.execute(
            "INSERT INTO clarification_questions "
            "(id, round_id, task_id, question_id, ordinal, text, dimension, "
            " blocking, options_json, recommended, why, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (new_id(), round_id, task_id, question_id, ordinal,
             str(question.get("text") or ""),
             dimension,
             None if blocking is None else (1 if blocking else 0),
             jdumps(question.get("options") or []),
             question.get("recommend"),
             question.get("why"),
             stamp))
    return {
        "id": round_id,
        "round": resolved_no,
        "created": True,
        "question_count": len(questions or []),
    }


def _latest_round(conn: sqlite3.Connection, task_id: str) -> sqlite3.Row | None:
    """Most recent round in the current clarification cycle.

    A restart emits a new ``clarification.started`` event; rounds recorded
    before it belong to the previous cycle and must not receive answers or
    brief deltas from the new cycle. With no start event, all rounds are
    eligible (legacy/unit-test callers).
    """
    since = _cycle_started_at(conn, task_id)
    if since is None:
        return conn.execute(
            f"SELECT {_ROUND_COLUMNS} FROM clarification_rounds "
            "WHERE task_id=? ORDER BY round_no DESC, id DESC LIMIT 1",
            (task_id,)).fetchone()
    return conn.execute(
        f"SELECT {_ROUND_COLUMNS} FROM clarification_rounds "
        "WHERE task_id=? AND created_at>=? "
        "ORDER BY round_no DESC, id DESC LIMIT 1",
        (task_id, since)).fetchone()


def _cycle_started_at(conn: sqlite3.Connection,
                      task_id: str) -> str | None:
    """Timestamp of the latest ``clarification.started`` for this task."""
    row = conn.execute(
        "SELECT ts FROM events WHERE task_id=? "
        "AND event_type='clarification.started' ORDER BY ts DESC LIMIT 1",
        (task_id,)).fetchone()
    return str(row["ts"]) if row is not None else None


def _question_index(conn: sqlite3.Connection,
                    task_id: str) -> dict[str, dict]:
    """Question metadata across the current clarification cycle.

    An answer may target a question from an earlier round in the same cycle;
    the lookup therefore spans every current-cycle round, not just the latest.
    A duplicate ``question_id`` resolves to the most recent round.
    """
    since = _cycle_started_at(conn, task_id)
    sql = (
        "SELECT q.question_id, q.round_id, q.recommended, q.options_json, "
        "r.round_no FROM clarification_questions q "
        "JOIN clarification_rounds r ON r.id=q.round_id "
        "WHERE q.task_id=?")
    params: list[object] = [task_id]
    if since is not None:
        sql += " AND r.created_at>=?"
        params.append(since)
    sql += " ORDER BY r.round_no, q.ordinal"
    index: dict[str, dict] = {}
    for row in conn.execute(sql, params).fetchall():
        index[str(row["question_id"])] = {
            "round_id": row["round_id"],
            "recommended": row["recommended"],
            "options": _option_key_set(jloads(row["options_json"], [])),
        }
    return index


def _normalize_choice(raw: object, options: set[str]) -> str | None:
    choice = str(raw).strip() if raw is not None else ""
    if not choice:
        return None
    # 未知选项不当作选择：宁可留空，也不猜测，避免伪造“采纳推荐”。
    if options and choice not in options:
        return None
    return choice


def legacy_answer_payload(conn: sqlite3.Connection, task_id: str,
                          message: str | None) -> dict:
    """Translate a pre-#349 plain reply into :func:`record_answers` kwargs.

    The old ``ClarifyQuestions`` card sent plain text in a fixed shape::

        回答 Cindy 的问题：
        Q1 范围？ → B. 乙
        补充：先做最小可用

    A line becomes a linked answer only when its ordinal exists in the latest
    round, its question text matches exactly (whitespace-normalised) and its
    key names a stored option. Everything else is kept as an unlinked
    supplement — never guessed onto a question.
    """
    round_row = _latest_round(conn, task_id)
    if round_row is None:
        return {"answers": None, "free_text": None, "message": message}
    rows = conn.execute(
        "SELECT question_id, ordinal, text, options_json "
        "FROM clarification_questions WHERE round_id=? ORDER BY ordinal",
        (round_row["id"],)).fetchall()
    by_ordinal = {int(row["ordinal"]): row for row in rows}
    answers: list[dict] = []
    supplements: list[str] = []
    for raw_line in str(message or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _LEGACY_ANSWER_LINE_RE.match(line)
        if match is not None:
            row = by_ordinal.get(int(match.group("ordinal")))
            option = match.group("option")
            if (row is not None
                    and _collapse_whitespace(row["text"])
                    == _collapse_whitespace(match.group("text"))
                    and option in _option_key_set(
                        jloads(row["options_json"], []))):
                answers.append({
                    "question_id": str(row["question_id"]),
                    "option": option})
            else:
                supplements.append(line)
            continue
        if _LEGACY_HEADER_RE.match(line):
            continue
        supplement = _LEGACY_SUPPLEMENT_RE.match(line)
        supplements.append(
            supplement.group("text") if supplement is not None else line)
    if not answers:
        # Nothing attributes deterministically: one unlinked row.
        return {"answers": None, "free_text": None, "message": message}
    return {
        "answers": answers,
        "free_text": "\n".join(part for part in supplements if part) or None,
        "message": None,
    }


def record_answers(conn: sqlite3.Connection, task_id: str, *,
                   answers: list[dict] | None = None,
                   free_text: str | None = None,
                   message: str | None = None,
                   source_activity_id: int | None = None,
                   created_at: str | None = None) -> dict:
    """Record a human answer batch against the current clarification cycle.

    ``answers`` entries carry ``question_id`` + optional ``option`` (chosen key)
    and optional ``text``. A ``question_id`` is resolved across every round of
    the current cycle, so an answer to an earlier round links to that round's
    question instead of being forced onto the latest round. Only an id that is
    unknown within the cycle is stored as ``unlinked`` — never guessed onto
    another question. A round-level ``free_text`` supplement is also
    ``unlinked`` and attaches to the latest current-cycle round.

    With no structured answers (legacy plain-text reply), ``message`` is stored
    as one unlinked answer so old answers remain readable but unattributed.

    The caller owns the transaction; this function never commits. Duplicate
    delivery of the same source message does not add rows.
    """
    round_row = _latest_round(conn, task_id)
    # 没有当前周期的题目批次时，任何回复都不属于本周期：不记录，避免把
    # 上一周期的题当成当前轮的题，或产生读侧看不到的孤儿 unlinked 行。
    if round_row is None:
        return {"task_id": task_id, "round": 0, "recorded": 0, "unlinked": 0}
    structured = answers or []
    latest_round_id = round_row["id"]
    index = _question_index(conn, task_id)
    stamp = created_at or now_iso()

    rows: list[tuple[str, str, str | None, str | None, str | None,
                     int | None, int]] = []

    def _add_unlinked(key: str, *, option: str | None = None,
                      text: str | None = None) -> None:
        rows.append((latest_round_id, key, None, option, text, None, 1))

    if structured:
        for ordinal, entry in enumerate(structured, start=1):
            if not isinstance(entry, dict):
                _add_unlinked(f"u:{ordinal}", text=str(entry))
                continue
            question_id = str(entry.get("question_id") or "").strip()
            text = str(entry.get("text") or "").strip() or None
            info = index.get(question_id) if question_id else None
            if info is None:
                # 未知/缺失题号：保留原答案但标 unlinked，不猜对应题。
                option = str(entry.get("option") or "").strip() or None
                _add_unlinked(f"u:{ordinal}", option=option, text=text)
                continue
            chosen = _normalize_choice(entry.get("option"), info["options"])
            recommended = info["recommended"]
            accepted = (
                None if recommended is None or chosen is None
                else (1 if chosen == recommended else 0))
            rows.append((info["round_id"], f"q:{question_id}", question_id,
                         chosen, text, accepted, 0))
        if free_text is not None and str(free_text).strip():
            _add_unlinked("u:free", text=str(free_text).strip())
    else:
        plain = str(free_text).strip() if free_text is not None else None
        if not plain and message is not None:
            plain = str(message).strip() or None
        if plain:
            _add_unlinked("u:message", text=plain)

    inserted = 0
    for round_id, key, question_id, chosen, text, accepted, unlinked in rows:
        cur = conn.execute(
            "INSERT OR IGNORE INTO clarification_answers "
            "(id, task_id, round_id, question_id, answer_key, chosen_option, "
            " free_text, source_activity_id, accepted_recommendation, "
            " unlinked, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (new_id(), task_id, round_id, question_id, key, chosen, text,
             int(source_activity_id) if source_activity_id is not None else None,
             accepted, unlinked, stamp))
        inserted += max(int(cur.rowcount or 0), 0)
    return {
        "task_id": task_id,
        "round": int(round_row["round_no"]) if round_row is not None else 0,
        "recorded": inserted,
        "unlinked": sum(1 for row in rows if row[6]),
    }


def recorded_round_count(conn: sqlite3.Connection, task_id: str) -> int:
    """Highest recorded round for a task; 0 when the task has no records."""
    row = conn.execute(
        "SELECT MAX(round_no) AS n, COUNT(*) AS c FROM clarification_rounds "
        "WHERE task_id=?", (task_id,)).fetchone()
    if row is None or int(row["c"] or 0) == 0:
        return 0
    return int(row["n"] or 0)


def _summary_counts(conn: sqlite3.Connection, task_id: str) -> dict:
    """Answered/unanswered, recommendation and unlinked counts (#349).

    ``answered`` counts distinct questions that have a linked answer in their
    own round; unlinked rows never count as answers to a question, so an
    unselected question stays unanswered. Recommendation counts use the latest
    answer per question, so re-answering the same question cannot double-count
    recommended/answered/accepted/declined or distort the acceptance rate.
    """
    row = conn.execute(
        "WITH latest AS ("
        "  SELECT a.round_id AS round_id, a.question_id AS question_id, "
        "         a.accepted_recommendation AS accepted "
        "  FROM clarification_answers a "
        "  JOIN (SELECT round_id, question_id, MAX(rowid) AS max_rowid "
        "        FROM clarification_answers "
        "        WHERE task_id=? AND unlinked=0 "
        "        GROUP BY round_id, question_id) m "
        "    ON m.max_rowid = a.rowid) "
        "SELECT "
        "(SELECT COUNT(*) FROM clarification_questions WHERE task_id=?) AS q, "
        "(SELECT COUNT(DISTINCT q.id) FROM clarification_questions q "
        " JOIN latest l ON l.round_id=q.round_id "
        " AND l.question_id=q.question_id "
        " WHERE q.task_id=?) AS answered, "
        "(SELECT COUNT(*) FROM clarification_answers "
        " WHERE task_id=? AND unlinked=1) AS unlinked, "
        "(SELECT COUNT(*) FROM clarification_questions "
        " WHERE task_id=? AND recommended IS NOT NULL) AS recommended_questions, "
        "(SELECT COUNT(*) FROM latest l "
        " JOIN clarification_questions q ON q.round_id=l.round_id "
        " AND q.question_id=l.question_id "
        " WHERE q.task_id=? AND q.recommended IS NOT NULL) AS recommendations_answered, "
        "(SELECT COUNT(*) FROM latest l "
        " JOIN clarification_questions q ON q.round_id=l.round_id "
        " AND q.question_id=l.question_id "
        " WHERE q.task_id=? AND l.accepted=1) AS recommendations_accepted, "
        "(SELECT COUNT(*) FROM latest l "
        " JOIN clarification_questions q ON q.round_id=l.round_id "
        " AND q.question_id=l.question_id "
        " WHERE q.task_id=? AND l.accepted=0) AS recommendations_declined, "
        "(SELECT COUNT(*) FROM clarification_brief_deltas "
        " WHERE task_id=?) AS brief_changes, "
        "(SELECT COUNT(*) FROM clarification_brief_deltas "
        " WHERE task_id=? AND field='assumptions') AS assumption_changes, "
        "(SELECT COUNT(*) FROM clarification_brief_deltas "
        " WHERE task_id=? AND field='risks') AS risk_changes",
        (task_id, task_id, task_id, task_id, task_id, task_id,
         task_id, task_id, task_id, task_id, task_id)).fetchone()
    questions = int(row["q"] or 0)
    answered = min(int(row["answered"] or 0), questions)
    return {
        "questions": questions,
        "answered": answered,
        "unanswered": max(questions - answered, 0),
        "unlinked": int(row["unlinked"] or 0),
        "recommended_questions": int(row["recommended_questions"] or 0),
        "recommendations_answered": int(row["recommendations_answered"] or 0),
        "recommendations_accepted": int(row["recommendations_accepted"] or 0),
        "recommendations_declined": int(row["recommendations_declined"] or 0),
        "brief_changes": int(row["brief_changes"] or 0),
        "assumption_changes": int(row["assumption_changes"] or 0),
        "risk_changes": int(row["risk_changes"] or 0),
    }


def _covered_dimensions(conn: sqlite3.Connection, task_id: str) -> list[str]:
    """Answered questions' dimensions, minus ``other`` and unanswered ones.

    只统计同一轮内已关联（``unlinked=0``）的回答；未回答的题不贡献覆盖，
    旧数据缺维度时按 ``other`` 处理。
    """
    rows = conn.execute(
        "SELECT DISTINCT q.dimension AS dimension "
        "FROM clarification_questions q "
        "JOIN clarification_answers a ON a.round_id=q.round_id "
        "AND a.question_id=q.question_id AND a.task_id=q.task_id "
        "JOIN clarification_rounds r ON r.id=q.round_id "
        "WHERE q.task_id=? AND a.unlinked=0 AND r.created_at>=? "
        "AND (NULLIF(TRIM(a.chosen_option),'') IS NOT NULL "
        "OR NULLIF(TRIM(a.free_text),'') IS NOT NULL)",
        (task_id, _cycle_started_at(conn, task_id) or "")).fetchall()
    covered = {_dimension_key(row["dimension"]) for row in rows}
    covered.discard(NON_COVERING_DIMENSION)
    return [dim for dim in CLARIFICATION_DIMENSIONS if dim in covered]


def _unclassified_question_count(conn: sqlite3.Connection,
                                 task_id: str) -> int:
    """Questions with missing/unknown/``other`` dimension (#462).

    Ledger rows are the historical source of truth; legacy brief questions
    materialized into ``clarification_question_records`` lack dimensions too.
    Rows already mirrored from the ledger (``source='ledger'``) are not counted
    twice. No dimension is ever inferred from question text.
    """
    ledger_rows = conn.execute(
        "SELECT dimension, text FROM clarification_questions WHERE task_id=?",
        (task_id,)).fetchall()
    count = sum(
        1 for row in ledger_rows
        if _dimension_key(row["dimension"]) == NON_COVERING_DIMENSION)
    ledger_texts = {
        _collapse_whitespace(row["text"]) for row in ledger_rows
        if str(row["text"] or "").strip()}
    try:
        record_rows = conn.execute(
            "SELECT dimension, text FROM clarification_question_records "
            "WHERE task_id=? AND COALESCE(source,'') <> 'ledger'",
            (task_id,)).fetchall()
    except sqlite3.OperationalError:
        record_rows = []
    for row in record_rows:
        if _dimension_key(row["dimension"]) != NON_COVERING_DIMENSION:
            continue
        text = _collapse_whitespace(row["text"])
        if text and text in ledger_texts:
            continue
        count += 1
    return count


def coverage(conn: sqlite3.Connection, task_id: str, *,
             strict: bool = False) -> dict:
    """Measurable coverage read model (#462).

    Coverage answers only "was a structured question asked and answered for
    this dimension". Any historical unclassified question makes the task
    unmeasurable: no per-dimension gap conclusions are emitted. Strict gaps use
    process wording. Confirmation independently checks positive evidence.
    """
    covered = _covered_dimensions(conn, task_id)
    unclassified = _unclassified_question_count(conn, task_id)
    measurable = unclassified == 0
    gaps: list[dict] = []
    if strict and measurable:
        gaps = [
            {"dimension": dim, "reason": "no_answered_question"}
            for dim in STRICT_COVERAGE_DIMENSIONS if dim not in covered
        ]
    return {
        "measurable": measurable,
        "covered": covered,
        "gaps": gaps,
        "unclassified_questions": unclassified,
    }


def _round_totals(conn: sqlite3.Connection, task_id: str) -> tuple[int, int]:
    """(highest round_no, recorded round rows); both 0 when there are none."""
    row = conn.execute(
        "SELECT MAX(round_no) AS n, COUNT(*) AS c FROM clarification_rounds "
        "WHERE task_id=?", (task_id,)).fetchone()
    if row is None or int(row["c"] or 0) == 0:
        return 0, 0
    return int(row["n"] or 0), int(row["c"] or 0)


def _dimension_counts(conn: sqlite3.Connection, task_id: str) -> dict[str, int]:
    """Question counts per dimension; unknown/missing -> ``other``."""
    counts = {dimension: 0 for dimension in CLARIFICATION_DIMENSIONS}
    rows = conn.execute(
        "SELECT dimension, COUNT(*) AS n FROM clarification_questions "
        "WHERE task_id=? GROUP BY dimension", (task_id,)).fetchall()
    for row in rows:
        counts[_dimension_key(row["dimension"])] += int(row["n"] or 0)
    return counts


def _brief_changes_by_round(conn: sqlite3.Connection, task_id: str) -> tuple[
        list[dict], list[str]]:
    """Distinct brief fields changed per round, plus unattached fields.

    Counts distinct field names, so changing the same field twice in one round
    is one changed field. Deltas with no round stay unattached.
    """
    rows = conn.execute(
        "SELECT d.round_id, d.field, r.round_no FROM clarification_brief_deltas d "
        "LEFT JOIN clarification_rounds r ON r.id=d.round_id "
        "WHERE d.task_id=?", (task_id,)).fetchall()
    by_round: dict[int, set[str]] = {}
    unattached: set[str] = set()
    for row in rows:
        field = str(row["field"])
        round_no = row["round_no"]
        if round_no is None:
            unattached.add(field)
        else:
            by_round.setdefault(int(round_no), set()).add(field)
    rounds = [
        {"round": round_no, "fields": sorted(fields), "count": len(fields)}
        for round_no, fields in sorted(by_round.items())
    ]
    return rounds, sorted(unattached)


def _assumptions_risks_at_confirmation(conn: sqlite3.Connection,
                                       task_id: str) -> tuple[
        int | None, int | None]:
    """Counts from the confirmed brief snapshot, never from chat text."""
    row = conn.execute(
        "SELECT brief_json FROM task_brief_versions WHERE task_id=? "
        "AND kind='confirmed' ORDER BY version DESC LIMIT 1",
        (task_id,)).fetchone()
    if row is None:
        # 历史任务可能只有 live 简报没有版本行：确认态下回退 live 快照。
        row = conn.execute(
            "SELECT intent_brief_json AS brief_json, clarification_status "
            "FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None or str(row["clarification_status"] or "none") != "confirmed":
            return None, None
    brief = jloads(row["brief_json"], {})
    if not isinstance(brief, dict):
        return None, None

    def _count(field: str) -> int:
        value = brief.get(field)
        if not isinstance(value, list):
            return 0
        return sum(1 for item in value if str(item).strip())

    return _count("assumptions"), _count("risks")


def _metrics(conn: sqlite3.Connection, task_id: str, *,
             counts: dict, rounds: int, recorded_rounds: int) -> dict:
    accepted = counts["recommendations_accepted"]
    declined = counts["recommendations_declined"]
    decided = accepted + declined
    brief_rounds, unattached = _brief_changes_by_round(conn, task_id)
    assumptions, risks = _assumptions_risks_at_confirmation(conn, task_id)
    return {
        "task_id": task_id,
        "rounds": rounds,
        "recorded_rounds": recorded_rounds,
        "questions_by_dimension": _dimension_counts(conn, task_id),
        "answered": counts["answered"],
        "unanswered": counts["unanswered"],
        "unlinked": counts["unlinked"],
        "recommended": {
            "questions": counts["recommended_questions"],
            "answered": counts["recommendations_answered"],
            "accepted": accepted,
            "declined": declined,
            # 未作答/未选推荐项不算分母：采纳率只回答「做选择时采纳了多少」。
            "acceptance_rate": (
                round(accepted / decided, 4) if decided else None),
        },
        "brief_changes_by_round": brief_rounds,
        "unattached_brief_fields": unattached,
        "assumptions_at_confirmation": assumptions,
        "risks_at_confirmation": risks,
    }


def metrics(conn: sqlite3.Connection, task_id: str) -> dict:
    """Explainable task-level clarification metrics derived from the ledger.

    Every count comes from recorded rounds/questions/answers/brief deltas or the
    confirmed brief snapshot; nothing is re-parsed from chat text. There is no
    composite score, leaderboard, or cross-role ranking.
    """
    counts = _summary_counts(conn, task_id)
    rounds, recorded_rounds = _round_totals(conn, task_id)
    return _metrics(
        conn, task_id, counts=counts, rounds=rounds,
        recorded_rounds=recorded_rounds)


def summary(conn: sqlite3.Connection, task_id: str, *,
            strict: bool = False) -> dict:
    """Lightweight read model embedded in clarification state.

    ``coverage`` is the structured measurable coverage projection (#462):
    ``measurable`` is false when historical unclassified questions exist;
    ``covered`` lists answered linked structured dimensions; strict ``gaps``
    are informational and never block confirmation. Compatibility fields
    ``covered_dimensions`` / ``coverage_warnings`` mirror the same data.
    """
    rounds, recorded_rounds = _round_totals(conn, task_id)
    counts = _summary_counts(conn, task_id)
    coverage_data = coverage(conn, task_id, strict=strict)
    warnings = [gap["dimension"] for gap in coverage_data["gaps"]]
    has_records = recorded_rounds > 0
    result = {
        "rounds": rounds,
        "recorded_rounds": recorded_rounds,
        "questions": counts["questions"],
        "has_records": has_records,
        "answered": counts["answered"],
        "unanswered": counts["unanswered"],
        "unlinked": counts["unlinked"],
        "recommended_questions": counts["recommended_questions"],
        "recommendations_answered": counts["recommendations_answered"],
        "recommendations_accepted": counts["recommendations_accepted"],
        "covered_dimensions": coverage_data["covered"],
        "coverage_warnings": warnings,
        "coverage": coverage_data,
        "recommendations_declined": counts["recommendations_declined"],
        "brief_changes": counts["brief_changes"],
        "assumption_changes": counts["assumption_changes"],
        "risk_changes": counts["risk_changes"],
    }
    result["metrics"] = _metrics(
        conn, task_id, counts=counts, rounds=rounds,
        recorded_rounds=recorded_rounds)
    return result


def _answer_row(row: sqlite3.Row) -> dict:
    accepted = row["accepted_recommendation"]
    return {
        "question_id": row["question_id"],
        "chosen_option": row["chosen_option"],
        "free_text": row["free_text"],
        "accepted_recommendation": (
            None if accepted is None else bool(accepted)),
        "unlinked": bool(row["unlinked"]),
        "source_activity_id": row["source_activity_id"],
        "created_at": row["created_at"],
    }


def _question_row(row: sqlite3.Row, answer: dict | None = None) -> dict:
    options = jloads(row["options_json"], [])
    if not isinstance(options, list):
        options = []
    blocking = row["blocking"]
    return {
        "question_id": row["question_id"],
        "ordinal": int(row["ordinal"] or 0),
        "text": row["text"],
        "dimension": row["dimension"],
        "blocking": None if blocking is None else bool(blocking),
        "options": options,
        "recommended": row["recommended"],
        "why": row["why"],
        "answer": answer,
    }


def _brief_delta_row(row: sqlite3.Row) -> dict:
    return {
        "field": row["field"],
        "change_type": row["change_type"],
        "old_value": jloads(row["old_value_json"], None),
        "new_value": jloads(row["new_value_json"], None),
        "from_version": int(row["from_version"]),
        "to_version": int(row["to_version"]),
        "created_at": row["created_at"],
    }


def read(conn: sqlite3.Connection, task_id: str, *,
         max_rounds: int | None = None, strict: bool = False) -> dict:
    """Rounds + questions + answers for one task, capped defensively.

    ``max_rounds`` optionally lowers the defensive round cap; it can never
    raise it above :data:`MAX_LEDGER_ROUNDS`.
    """
    cap = MAX_LEDGER_ROUNDS if max_rounds is None else min(
        max(int(max_rounds), 0), MAX_LEDGER_ROUNDS)
    rows = conn.execute(
        f"SELECT {_ROUND_COLUMNS} FROM clarification_rounds "
        "WHERE task_id=? ORDER BY round_no, id LIMIT ?",
        (task_id, cap + 1)).fetchall()
    truncated = len(rows) > cap
    rows = rows[:cap]
    round_ids = [row["id"] for row in rows]
    qrows_by_round: dict[str, list[sqlite3.Row]] = {
        rid: [] for rid in round_ids}
    remaining = MAX_LEDGER_QUESTIONS
    if round_ids and remaining > 0:
        marks = ",".join("?" for _ in round_ids)
        qrows = conn.execute(
            f"SELECT {_QUESTION_COLUMNS} FROM clarification_questions "
            f"WHERE round_id IN ({marks}) ORDER BY round_id, ordinal LIMIT ?",
            (*round_ids, remaining + 1)).fetchall()
        truncated = truncated or len(qrows) > remaining
        for qrow in qrows[:remaining]:
            qrows_by_round.setdefault(qrow["round_id"], []).append(qrow)
    # 每题取最近一次已关联回答；无法关联的回答按轮挂在 ``unlinked_answers``。
    latest: dict[tuple[str, str], dict] = {}
    unlinked: dict[str, list[dict]] = {rid: [] for rid in round_ids}
    if round_ids:
        marks = ",".join("?" for _ in round_ids)
        arows = conn.execute(
            f"SELECT {_ANSWER_COLUMNS} FROM clarification_answers "
            f"WHERE round_id IN ({marks}) ORDER BY rowid",
            tuple(round_ids)).fetchall()
        for arow in arows:
            answer = _answer_row(arow)
            if answer["unlinked"]:
                unlinked.setdefault(arow["round_id"], []).append(answer)
            else:
                latest[(arow["round_id"], arow["question_id"])] = answer
    # 简报字段变化按轮归组；没有当前轮次的差异保持未归属。
    brief_by_round: dict[str, list[dict]] = {rid: [] for rid in round_ids}
    unattached_brief: list[dict] = []
    drows = conn.execute(
        f"SELECT {_BRIEF_DELTA_COLUMNS} FROM clarification_brief_deltas "
        "WHERE task_id=? ORDER BY to_version, field, id LIMIT ?",
        (task_id, MAX_LEDGER_BRIEF_DELTAS + 1)).fetchall()
    truncated = truncated or len(drows) > MAX_LEDGER_BRIEF_DELTAS
    for drow in drows[:MAX_LEDGER_BRIEF_DELTAS]:
        rid = drow["round_id"]
        if rid is None:
            unattached_brief.append(_brief_delta_row(drow))
        elif rid in brief_by_round:
            brief_by_round[rid].append(_brief_delta_row(drow))
    rounds = []
    for row in rows:
        questions = [
            _question_row(
                qrow, latest.get((row["id"], qrow["question_id"])))
            for qrow in qrows_by_round.get(row["id"], [])
        ]
        rounds.append({
            "round": int(row["round_no"]),
            "run_id": row["run_id"],
            "source_activity_id": row["source_activity_id"],
            "format_valid": bool(row["format_valid"]),
            "diagnostic": row["diagnostic"],
            "created_at": row["created_at"],
            "questions": questions,
            "unlinked_answers": unlinked.get(row["id"], []),
            "brief_changes": brief_by_round.get(row["id"], []),
        })
    summary_data = summary(conn, task_id, strict=strict)
    return {
        "task_id": task_id,
        "summary": {
            **summary_data,
            "max_rounds": max_rounds,
        },
        "metrics": summary_data.get("metrics"),
        "rounds": rounds,
        "unattached_brief_changes": unattached_brief,
        "truncated": truncated,
    }
