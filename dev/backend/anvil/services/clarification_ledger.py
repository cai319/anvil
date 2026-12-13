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

_ROUND_COLUMNS = (
    "id, task_id, round_no, run_id, source_activity_id, format_valid, "
    "diagnostic, created_at")
_QUESTION_COLUMNS = (
    "id, round_id, question_id, ordinal, text, dimension, options_json, "
    "recommended, why, created_at")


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
             question.get("dimension"),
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


def recorded_round_count(conn: sqlite3.Connection, task_id: str) -> int:
    """Highest recorded round for a task; 0 when the task has no records."""
    row = conn.execute(
        "SELECT MAX(round_no) AS n, COUNT(*) AS c FROM clarification_rounds "
        "WHERE task_id=?", (task_id,)).fetchone()
    if row is None or int(row["c"] or 0) == 0:
        return 0
    return int(row["n"] or 0)


def summary(conn: sqlite3.Connection, task_id: str) -> dict:
    """Lightweight read model embedded in clarification state."""
    row = conn.execute(
        "SELECT MAX(round_no) AS n, COUNT(*) AS c FROM clarification_rounds "
        "WHERE task_id=?", (task_id,)).fetchone()
    questions = conn.execute(
        "SELECT COUNT(*) AS n FROM clarification_questions WHERE task_id=?",
        (task_id,)).fetchone()
    has_records = row is not None and int(row["c"] or 0) > 0
    return {
        "rounds": int(row["n"] or 0) if has_records else 0,
        "recorded_rounds": int(row["c"] or 0) if has_records else 0,
        "questions": int(questions["n"] or 0) if questions is not None else 0,
        "has_records": has_records,
    }


def _question_row(row: sqlite3.Row) -> dict:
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
    }


def read(conn: sqlite3.Connection, task_id: str, *,
         max_rounds: int | None = None) -> dict:
    """Rounds + questions for one task, capped defensively."""
    rows = conn.execute(
        f"SELECT {_ROUND_COLUMNS} FROM clarification_rounds "
        "WHERE task_id=? ORDER BY round_no, id LIMIT ?",
        (task_id, MAX_LEDGER_ROUNDS + 1)).fetchall()
    truncated = len(rows) > MAX_LEDGER_ROUNDS
    rows = rows[:MAX_LEDGER_ROUNDS]
    round_ids = [row["id"] for row in rows]
    questions: dict[str, list[dict]] = {rid: [] for rid in round_ids}
    remaining = MAX_LEDGER_QUESTIONS
    if round_ids and remaining > 0:
        marks = ",".join("?" for _ in round_ids)
        qrows = conn.execute(
            f"SELECT {_QUESTION_COLUMNS} FROM clarification_questions "
            f"WHERE round_id IN ({marks}) ORDER BY round_id, ordinal LIMIT ?",
            (*round_ids, remaining + 1)).fetchall()
        truncated = truncated or len(qrows) > remaining
        for qrow in qrows[:remaining]:
            questions.setdefault(qrow["round_id"], []).append(
                _question_row(qrow))
    rounds = []
    for row in rows:
        rounds.append({
            "round": int(row["round_no"]),
            "run_id": row["run_id"],
            "source_activity_id": row["source_activity_id"],
            "format_valid": bool(row["format_valid"]),
            "diagnostic": row["diagnostic"],
            "created_at": row["created_at"],
            "questions": questions.get(row["id"], []),
        })
    return {
        "task_id": task_id,
        "summary": {
            **summary(conn, task_id),
            "max_rounds": max_rounds,
        },
        "rounds": rounds,
        "truncated": truncated,
    }
