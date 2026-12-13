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

import sqlite3

from ..util import jdumps, jloads, new_id, now_iso

# 防御上限：v1 全量返回，超出截断并标注。
MAX_LEDGER_ROUNDS = 50
MAX_LEDGER_QUESTIONS = 200

#: 固定维度词表（#352）。未知/缺省一律落到 ``other``。
DIMENSIONS = (
    "goal", "true_intent", "non_goals", "constraints", "acceptance",
    "assumptions", "risks", "delivery_basis", "other",
)
#: ``other`` 表示没有可归因的方面，不计入覆盖度。
NON_COVERING_DIMENSION = "other"
#: strict 任务必须覆盖的维度；缺失只警告，不阻塞确认。
STRICT_COVERAGE_DIMENSIONS = ("constraints", "risks", "acceptance")
_DIMENSION_SET = frozenset(DIMENSIONS)


def normalize_dimension(value: object) -> str:
    """把问题声明的维度收敛到固定词表；未知/空值落到 ``other``。"""
    text = str(value or "").strip().lower()
    return text if text in _DIMENSION_SET else NON_COVERING_DIMENSION


_ROUND_COLUMNS = (
    "id, task_id, round_no, run_id, source_activity_id, format_valid, "
    "diagnostic, created_at")
_QUESTION_COLUMNS = (
    "id, round_id, question_id, ordinal, text, dimension, options_json, "
    "recommended, why, created_at")
_ANSWER_COLUMNS = (
    "id, task_id, round_id, question_id, chosen_option, free_text, "
    "source_activity_id, accepted_recommendation, unlinked, created_at")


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
                 diagnostic: str | None = None) -> dict:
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

    resolved_no = _next_round_no(conn, task_id, round_no)
    round_id = new_id()
    created_at = now_iso()
    conn.execute(
        "INSERT INTO clarification_rounds "
        "(id, task_id, round_no, run_id, source_activity_id, format_valid, "
        " diagnostic, created_at) VALUES (?,?,?,?,?,?,?,?)",
        (round_id, task_id, resolved_no,
         str(run_id) if run_id else None,
         int(source_activity_id) if source_activity_id is not None else None,
         1 if format_valid else 0, diagnostic, created_at))

    used: set[str] = set()
    for ordinal, question in enumerate(questions or [], start=1):
        question_id = _question_identity(question, ordinal, used)
        conn.execute(
            "INSERT INTO clarification_questions "
            "(id, round_id, task_id, question_id, ordinal, text, dimension, "
            " options_json, recommended, why, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (new_id(), round_id, task_id, question_id, ordinal,
             str(question.get("text") or ""),
             normalize_dimension(question.get("dimension")),
             jdumps(question.get("options") or []),
             question.get("recommend"),
             question.get("why"),
             created_at))
    return {
        "id": round_id,
        "round": resolved_no,
        "created": True,
        "question_count": len(questions or []),
    }


def _latest_round(conn: sqlite3.Connection, task_id: str) -> sqlite3.Row | None:
    return conn.execute(
        f"SELECT {_ROUND_COLUMNS} FROM clarification_rounds "
        "WHERE task_id=? ORDER BY round_no DESC, id DESC LIMIT 1",
        (task_id,)).fetchone()


def _question_meta(conn: sqlite3.Connection, round_id: str) -> dict[str, dict]:
    rows = conn.execute(
        "SELECT question_id, recommended, options_json "
        "FROM clarification_questions WHERE round_id=?", (round_id,)).fetchall()
    meta: dict[str, dict] = {}
    for row in rows:
        options = jloads(row["options_json"], [])
        keys = {str(opt.get("key")) for opt in options
                if isinstance(opt, dict) and opt.get("key") is not None}
        meta[str(row["question_id"])] = {
            "recommended": row["recommended"],
            "options": keys,
        }
    return meta


def _normalize_choice(raw: object, options: set[str]) -> str | None:
    choice = str(raw).strip() if raw is not None else ""
    if not choice:
        return None
    # 未知选项不当作选择：宁可留空，也不猜测，避免伪造“采纳推荐”。
    if options and choice not in options:
        return None
    return choice


def record_answers(conn: sqlite3.Connection, task_id: str, *,
                   answers: list[dict] | None = None,
                   free_text: str | None = None,
                   message: str | None = None,
                   source_activity_id: int | None = None) -> dict:
    """Record a human answer batch against the latest round; idempotent.

    ``answers`` entries carry ``question_id`` + optional ``option`` (chosen key)
    and optional ``text``. An entry whose ``question_id`` is missing from the
    latest round is stored as ``unlinked`` — never guessed onto another
    question. A round-level ``free_text`` supplement is also ``unlinked``.

    With no structured answers (legacy plain-text reply), ``message`` is stored
    as one unlinked answer so old answers remain readable but unattributed.

    The caller owns the transaction; this function never commits. Duplicate
    delivery of the same source message does not add rows.
    """
    round_row = _latest_round(conn, task_id)
    # 没有题目批次时，任何回复都不是「对某题的回答」：不记录，避免产生
    # 无法归属、也不会出现在读接口明细里的孤儿 unlinked 行。
    if round_row is None:
        return {"task_id": task_id, "round": 0, "recorded": 0, "unlinked": 0}
    structured = answers or []
    round_id = round_row["id"]
    meta = _question_meta(conn, round_id) if round_id else {}
    created_at = now_iso()

    rows: list[tuple[str, str | None, str | None, str | None,
                     int | None, int]] = []

    def _add_unlinked(key: str, *, option: str | None = None,
                      text: str | None = None) -> None:
        rows.append((key, None, option, text, None, 1))

    if structured:
        for ordinal, entry in enumerate(structured, start=1):
            if not isinstance(entry, dict):
                _add_unlinked(f"u:{ordinal}", text=str(entry))
                continue
            question_id = str(entry.get("question_id") or "").strip()
            text = str(entry.get("text") or "").strip() or None
            info = meta.get(question_id) if question_id else None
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
            rows.append((f"q:{question_id}", question_id, chosen, text,
                         accepted, 0))
        if free_text is not None and str(free_text).strip():
            _add_unlinked("u:free", text=str(free_text).strip())
    else:
        plain = str(free_text).strip() if free_text is not None else None
        if not plain and message is not None:
            plain = str(message).strip() or None
        if plain:
            _add_unlinked("u:message", text=plain)

    inserted = 0
    for key, question_id, chosen, text, accepted, unlinked in rows:
        cur = conn.execute(
            "INSERT OR IGNORE INTO clarification_answers "
            "(id, task_id, round_id, question_id, answer_key, chosen_option, "
            " free_text, source_activity_id, accepted_recommendation, "
            " unlinked, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (new_id(), task_id, round_id, question_id, key, chosen, text,
             int(source_activity_id) if source_activity_id is not None else None,
             accepted, unlinked, created_at))
        inserted += max(int(cur.rowcount or 0), 0)
    return {
        "task_id": task_id,
        "round": int(round_row["round_no"]) if round_row is not None else 0,
        "recorded": inserted,
        "unlinked": sum(1 for row in rows if row[5]),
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
    unselected question stays unanswered.
    """
    row = conn.execute(
        "SELECT "
        "(SELECT COUNT(*) FROM clarification_questions WHERE task_id=?) AS q, "
        "(SELECT COUNT(DISTINCT q.id) FROM clarification_questions q "
        " JOIN clarification_answers a ON a.unlinked=0 "
        " AND a.round_id=q.round_id AND a.question_id=q.question_id "
        " WHERE q.task_id=?) AS answered, "
        "(SELECT COUNT(*) FROM clarification_answers "
        " WHERE task_id=? AND unlinked=1) AS unlinked, "
        "(SELECT COUNT(*) FROM clarification_questions "
        " WHERE task_id=? AND recommended IS NOT NULL) AS recommended_questions, "
        "(SELECT COUNT(*) FROM clarification_answers a "
        " JOIN clarification_questions q ON q.round_id=a.round_id "
        " AND q.question_id=a.question_id "
        " WHERE a.task_id=? AND a.unlinked=0 "
        " AND q.recommended IS NOT NULL) AS recommendations_answered, "
        "(SELECT COUNT(*) FROM clarification_answers a "
        " JOIN clarification_questions q ON q.round_id=a.round_id "
        " AND q.question_id=a.question_id "
        " WHERE a.task_id=? AND a.unlinked=0 "
        " AND a.accepted_recommendation=1) AS recommendations_accepted",
        (task_id, task_id, task_id, task_id, task_id, task_id)).fetchone()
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
        "AND a.question_id=q.question_id "
        "WHERE q.task_id=? AND a.unlinked=0", (task_id,)).fetchall()
    covered = {normalize_dimension(row["dimension"]) for row in rows}
    covered.discard(NON_COVERING_DIMENSION)
    return [dim for dim in DIMENSIONS if dim in covered]


def summary(conn: sqlite3.Connection, task_id: str, *,
            strict: bool = False) -> dict:
    """Lightweight read model embedded in clarification state.

    ``covered_dimensions`` exposes the answered-dimension set for every task.
    ``coverage_warnings`` is non-empty only for strict tasks and lists each
    required dimension (constraints/risks/acceptance) with no answer covering
    it; it is informational and never blocks confirmation.
    """
    row = conn.execute(
        "SELECT MAX(round_no) AS n, COUNT(*) AS c FROM clarification_rounds "
        "WHERE task_id=?", (task_id,)).fetchone()
    counts = _summary_counts(conn, task_id)
    covered = _covered_dimensions(conn, task_id)
    warnings = [] if not strict else [
        dim for dim in STRICT_COVERAGE_DIMENSIONS if dim not in covered
    ]
    has_records = row is not None and int(row["c"] or 0) > 0
    return {
        "rounds": int(row["n"] or 0) if has_records else 0,
        "recorded_rounds": int(row["c"] or 0) if has_records else 0,
        "questions": counts["questions"],
        "has_records": has_records,
        "answered": counts["answered"],
        "unanswered": counts["unanswered"],
        "unlinked": counts["unlinked"],
        "recommended_questions": counts["recommended_questions"],
        "recommendations_answered": counts["recommendations_answered"],
        "recommendations_accepted": counts["recommendations_accepted"],
        "covered_dimensions": covered,
        "coverage_warnings": warnings,
    }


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
    return {
        "question_id": row["question_id"],
        "ordinal": int(row["ordinal"] or 0),
        "text": row["text"],
        "dimension": row["dimension"],
        "options": options,
        "recommended": row["recommended"],
        "why": row["why"],
        "answer": answer,
    }


def read(conn: sqlite3.Connection, task_id: str, *,
         max_rounds: int | None = None, strict: bool = False) -> dict:
    """Rounds + questions + answers for one task, capped defensively."""
    rows = conn.execute(
        f"SELECT {_ROUND_COLUMNS} FROM clarification_rounds "
        "WHERE task_id=? ORDER BY round_no, id LIMIT ?",
        (task_id, MAX_LEDGER_ROUNDS + 1)).fetchall()
    truncated = len(rows) > MAX_LEDGER_ROUNDS
    rows = rows[:MAX_LEDGER_ROUNDS]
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
        })
    return {
        "task_id": task_id,
        "summary": {
            **summary(conn, task_id, strict=strict),
            "max_rounds": max_rounds,
        },
        "rounds": rounds,
        "truncated": truncated,
    }
