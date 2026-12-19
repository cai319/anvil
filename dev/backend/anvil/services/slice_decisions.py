"""Slice 级人工决策请求（issue #27）。

领域术语见 GLOSSARY：一个 slice 就是一行 ``workflow_steps``（step_id）。
角色在自己的 slice run 里用 ``anvil task mention --to human --decision`` 发起
决策请求；API 从 run/step 填坐标，本模块负责严格校验 ``anvil-questions``、
落库并维护「一个 slice 同时最多一条 pending」的不变量。

本 ticket 只做创建 + 读取：答复路由、阻塞与收件箱由 #28 接入。
"""
from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from ..util import jdumps, new_id, now_iso

QUESTION_BLOCK_RE = re.compile(
    r"```anvil-questions\s*\n?(.*?)```", re.IGNORECASE | re.DOTALL)

STATES = ("pending", "answered", "superseded", "cancelled")
MIN_QUESTIONS, MAX_QUESTIONS = 1, 3
MIN_OPTIONS, MAX_OPTIONS = 2, 4


class InvalidQuestions(ValueError):
    """``anvil-questions`` 块存在但不符合契约。"""


def extract_question_block(message: str) -> list[Any]:
    """解析并严格校验消息里的 ``anvil-questions`` 块。

    无块返回 ``[]``（通用回复卡）；有块但不合法抛 :class:`InvalidQuestions`。
    """
    match = QUESTION_BLOCK_RE.search(message or "")
    if match is None:
        return []
    try:
        payload = json.loads(match.group(1).strip())
    except (TypeError, ValueError) as exc:
        raise InvalidQuestions("anvil-questions block is not valid JSON") from exc
    questions = payload.get("questions") if isinstance(payload, dict) else None
    if not isinstance(questions, list):
        raise InvalidQuestions("anvil-questions must contain a questions list")
    return validate_questions(questions)


def validate_questions(questions: list[Any]) -> list[dict]:
    """1–3 题；每题 2–4 个唯一选项；recommend 必须是选项 key。"""
    if not MIN_QUESTIONS <= len(questions) <= MAX_QUESTIONS:
        raise InvalidQuestions(
            f"expected {MIN_QUESTIONS}-{MAX_QUESTIONS} questions, got {len(questions)}")
    normalized: list[dict] = []
    for index, question in enumerate(questions):
        if not isinstance(question, dict):
            raise InvalidQuestions(f"question {index + 1} must be an object")
        text = str(question.get("text") or "").strip()
        if not text:
            raise InvalidQuestions(f"question {index + 1} is missing text")
        options = question.get("options")
        if not isinstance(options, list) or not MIN_OPTIONS <= len(options) <= MAX_OPTIONS:
            raise InvalidQuestions(
                f"question {index + 1} must have {MIN_OPTIONS}-{MAX_OPTIONS} options")
        keys: list[str] = []
        normalized_options: list[dict] = []
        for option in options:
            if not isinstance(option, dict):
                raise InvalidQuestions(f"question {index + 1} has a malformed option")
            key = str(option.get("key") or "").strip()
            label = str(option.get("text") or "").strip()
            if not key or not label:
                raise InvalidQuestions(
                    f"question {index + 1} option needs key and text")
            if key in keys:
                raise InvalidQuestions(
                    f"question {index + 1} has duplicate option key {key!r}")
            keys.append(key)
            normalized_options.append({"key": key, "text": label})
        recommend = str(question.get("recommend") or "").strip()
        if not recommend:
            raise InvalidQuestions(
                f"question {index + 1} is missing recommend")
        if recommend not in keys:
            raise InvalidQuestions(
                f"question {index + 1} recommend {recommend!r} is not an option key")
        normalized.append({
            "id": str(question.get("id") or f"q{index + 1}"),
            "text": text,
            "options": normalized_options,
            "recommend": recommend,
            "why": str(question.get("why") or "").strip(),
        })
    return normalized


def create(conn: sqlite3.Connection, *, task_id: str, workflow_id: str,
           execution_no: int, slice_id: str, cycle_key: str | None,
           loop_item_id: str | None, run_id: str | None,
           parent_slice_id: str | None = None,
           questions: list[dict], actor: str) -> dict:
    """新建一条 pending 决策，并把同 slice 的旧 pending 置为 superseded。"""
    rid = new_id()
    now = now_iso()
    # 并发创建时，部分唯一索引可能先被另一个事务占用；重试一轮即可把它 supersede。
    for attempt in range(3):
        try:
            old_ids = [str(row["id"]) for row in conn.execute(
                "SELECT id FROM decision_requests WHERE workflow_id=? "
                "AND slice_id=? AND state='pending'",
                (workflow_id, slice_id)).fetchall()]
            conn.execute(
                "UPDATE decision_requests SET state='superseded', superseded_by=? "
                "WHERE workflow_id=? AND slice_id=? AND state='pending'",
                (rid, workflow_id, slice_id))
            conn.execute(
                "INSERT INTO decision_requests (id, task_id, workflow_id, execution_no, "
                "slice_id, parent_slice_id, cycle_key, loop_id, run_id, questions_json, "
                "state, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (rid, task_id, workflow_id, int(execution_no or 1), slice_id,
                 parent_slice_id, cycle_key, loop_item_id, run_id,
                 jdumps(questions), "pending", now))
            from . import human_todo_sources
            for old_id in old_ids:
                human_todo_sources.supersede_open(
                    conn, object_type="decision_request", object_id=old_id,
                    action="answer",
                    successor_key=("decision_request", rid, "answer"),
                    by=actor or "system", now=now)
            conn.commit()
            return get(conn, rid)  # type: ignore[return-value]
        except sqlite3.IntegrityError as exc:  # 并发下仍应只有一个 pending
            conn.rollback()
            if attempt == 2:
                raise InvalidQuestions(
                    "a pending decision already exists for this slice") from exc
    raise AssertionError("unreachable")


_SELECT = (
    "SELECT d.*, s.role_slug AS role_slug, s.title AS slice_title, "
    "s.loop_item_id AS step_loop_item_id, "
    "COALESCE(c.cycle_key, s.cycle_key) AS step_cycle_key "
    "FROM decision_requests d "
    "LEFT JOIN workflow_slices s ON s.workflow_id=d.workflow_id "
    "AND s.slice_id=d.slice_id "
    "LEFT JOIN cycles c ON c.cycle_id=s.cycle_id "
)


def _payload(row: sqlite3.Row) -> dict:
    d = dict(row)
    try:
        questions = json.loads(d.pop("questions_json") or "[]")
    except ValueError:
        questions = []
    raw_answer = d.pop("answer_json", None)
    try:
        answer = json.loads(raw_answer) if raw_answer else None
    except ValueError:
        answer = None
    # decision 行缺 cycle_key 时取所属 canonical Slice/Cycle 的 cycle_key。
    step_cycle_key = d.pop("step_cycle_key", None)
    cycle_key = d.get("cycle_key") or step_cycle_key
    step_loop_item_id = d.pop("step_loop_item_id", None)
    return {
        "id": d["id"],
        "task_id": d["task_id"],
        "workflow_id": d["workflow_id"],
        "execution_no": int(d["execution_no"] or 1),
        "slice_id": d["slice_id"],
        "role_slug": d.get("role_slug"),
        "slice_title": d.get("slice_title"),
        "parent_slice_id": d.get("parent_slice_id"),
        "cycle_key": cycle_key,
        "loop_item_id": step_loop_item_id,
        "run_id": d.get("run_id"),
        "questions": questions,
        "state": d["state"],
        "answer": answer,
        "answered_by": d.get("answered_by"),
        "created_at": d["created_at"],
        "answered_at": d.get("answered_at"),
        "superseded_by": d.get("superseded_by"),
    }


def get(conn: sqlite3.Connection, decision_id: str) -> dict | None:
    row = conn.execute(
        _SELECT + "WHERE d.id=?", (decision_id,)).fetchone()
    return _payload(row) if row is not None else None


def list_for_task(conn: sqlite3.Connection, task_id: str,
                  state: str | None = None) -> list[dict]:
    """按创建时间倒序列出该任务的决策（可选 state 过滤）。"""
    if state:
        rows = conn.execute(
            _SELECT + "WHERE d.task_id=? AND d.state=? "
            "ORDER BY d.created_at DESC, d.rowid DESC", (task_id, state)).fetchall()
    else:
        rows = conn.execute(
            _SELECT + "WHERE d.task_id=? "
            "ORDER BY d.created_at DESC, d.rowid DESC", (task_id,)).fetchall()
    return [_payload(row) for row in rows]


def list_pending(conn: sqlite3.Connection, *, active_only: bool = True) -> list[dict]:
    """所有 pending 决策（收件箱用），默认只含活跃任务。"""
    sql = (_SELECT
           + "JOIN tasks t ON t.id=d.task_id "
           + "WHERE d.state='pending' ")
    if active_only:
        sql += ("AND t.status NOT IN ('done','closed') "
                "AND t.archived_at IS NULL ")
    sql += "ORDER BY d.created_at DESC, d.rowid DESC"
    return [_payload(row) for row in conn.execute(sql).fetchall()]


def pending_for_workflow(conn: sqlite3.Connection, workflow_id: str) -> dict[str, str]:
    """``slice_id -> decision_id`` 的 pending 映射（读模型用）。"""
    rows = conn.execute(
        "SELECT id, slice_id FROM decision_requests "
        "WHERE workflow_id=? AND state='pending'", (workflow_id,)).fetchall()
    return {str(row["slice_id"]): str(row["id"]) for row in rows}


def pending_facts_for_workflow(conn: sqlite3.Connection,
                               workflow_id: str) -> list[dict]:
    """Pending decisions with their stable creation anchor (WaitFacts)."""
    rows = conn.execute(
        "SELECT id, slice_id, created_at FROM decision_requests "
        "WHERE workflow_id=? AND state='pending' "
        "ORDER BY created_at, rowid", (workflow_id,)).fetchall()
    return [dict(row) for row in rows]


def pending_for_slice(conn: sqlite3.Connection, workflow_id: str | None,
                      slice_id: str | None) -> dict | None:
    """该 slice 当前的 pending 决策；没有则 None。调度/提交据此阻塞。"""
    if not workflow_id or not slice_id:
        return None
    row = conn.execute(
        _SELECT + "WHERE d.workflow_id=? AND d.slice_id=? AND d.state='pending' "
        "ORDER BY d.created_at DESC, d.rowid DESC LIMIT 1",
        (workflow_id, slice_id)).fetchone()
    return _payload(row) if row is not None else None


def pending_for_run(conn: sqlite3.Connection, run: dict | None) -> dict | None:
    """run 绑定的 slice 是否有 pending 决策（run 需带 workflow_id/step_id）。"""
    if not run:
        return None
    return pending_for_slice(
        conn, run.get("workflow_id"), run.get("step_id"))


def blocked_for_slice(conn: sqlite3.Connection, workflow_id: str | None,
                      slice_id: str | None) -> str | None:
    """若该 slice 有 pending 决策，返回阻塞说明；否则 None。"""
    pending = pending_for_slice(conn, workflow_id, slice_id)
    if pending is None:
        return None
    return (
        f"pending_decision: slice {slice_id} is waiting for human answer "
        f"(decision {pending['id']}); submit/decide is blocked until answered")


def pending_for_role(conn: sqlite3.Connection, task_id: str,
                     role: str) -> list[dict]:
    """该任务中 role 负责的 slice 的 pending 决策（创建时间倒序）。"""
    rows = conn.execute(
        _SELECT + "WHERE d.task_id=? AND d.state='pending' AND s.role_slug=? "
        "ORDER BY d.created_at DESC, d.rowid DESC", (task_id, role)).fetchall()
    return [_payload(row) for row in rows]


def answer(conn: sqlite3.Connection, decision_id: str, *,
           answered_by: str = "human", answer_data: Any = None,
           evidence: list | None = None, run_id: str | None = None) -> dict:
    """把 pending 决策标为 answered，记录答复人/时间/答复内容。

    可选 ``evidence`` 引用经证据 seam 校验后附加到答复 JSON（additive）。
    只允许 pending → answered；其它状态抛 :class:`InvalidQuestions`（沿用同一
    契约错误类型，由 API 映射为 400/409）。证据解析失败时保留 pending 状态。
    """
    item = get(conn, decision_id)
    if item is None:
        raise LookupError(decision_id)
    if item["state"] != "pending":
        raise InvalidQuestions(
            f"decision {decision_id} is {item['state']}, not pending")
    now = now_iso()
    payload = answer_data if answer_data is not None else {"text": ""}
    if evidence is not None:
        from . import evidence as evidence_service

        effective_run = run_id or item.get("run_id")
        try:
            resolved = evidence_service.resolve(
                conn, evidence, task_id=item["task_id"],
                run_id=effective_run)
        except evidence_service.EvidenceResolutionError:
            # H1 parity: an answer that cannot strictly resolve its supplied
            # refs may still be backed by artifacts the agent already produced.
            # Only surface the structured 422 when autofill finds nothing.
            candidates = evidence_service.autofill(
                conn, task_id=item["task_id"], run_id=effective_run)
            resolved = evidence_service.resolve_best_effort(
                conn, candidates, task_id=item["task_id"],
                run_id=effective_run)
            if not resolved.ok:
                raise
        entries = resolved.as_entries()
        if entries:
            if isinstance(payload, dict):
                payload = {**payload, "evidence": entries}
            else:
                payload = {"answer": payload, "evidence": entries}
    cur = conn.execute(
        "UPDATE decision_requests SET state='answered', answer_json=?, "
        "answered_by=?, answered_at=? WHERE id=? AND state='pending'",
        (jdumps(payload), answered_by, now, decision_id))
    if cur.rowcount != 1:
        raise InvalidQuestions(f"decision {decision_id} is no longer pending")
    # Close the inbox card in the same transaction instead of waiting for the
    # next sync tick (S6 close contract).
    from . import human_todo_sources
    human_todo_sources.close(
        conn, "slice_decision", object_id=decision_id, action="answer",
        by=answered_by, note="decision_answered")
    conn.commit()
    return get(conn, decision_id)  # type: ignore[return-value]


def _cancel_pending(conn: sqlite3.Connection, where: str, params: tuple,
                    reason: str) -> int:
    from . import human_todo_sources

    ids = [str(row["id"]) for row in conn.execute(
        f"SELECT id FROM decision_requests WHERE state='pending' AND {where}",
        params).fetchall()]
    cur = conn.execute(
        f"UPDATE decision_requests SET state='cancelled' "
        f"WHERE state='pending' AND {where}", params)
    for decision_id in ids:
        human_todo_sources.close_open(
            conn, object_type="decision_request", object_id=decision_id,
            actions=("answer",), by="system", note=reason)
    return cur.rowcount or 0


def cancel_for_slice(conn: sqlite3.Connection, workflow_id: str,
                     slice_id: str, *, reason: str = "slice_closed") -> int:
    """slice rework/close/archive 时取消其 pending 决策。"""
    return _cancel_pending(
        conn, "workflow_id=? AND slice_id=?", (workflow_id, slice_id), reason)


def cancel_for_task(conn: sqlite3.Connection, task_id: str, *,
                    reason: str = "task_closed") -> int:
    """任务 close/archive 时取消其所有 pending 决策。"""
    return _cancel_pending(conn, "task_id=?", (task_id,), reason)


def cancel_for_workflow(conn: sqlite3.Connection, workflow_id: str, *,
                        reason: str = "workflow_terminated") -> int:
    """Workflow 终止/重启时取消该执行的 pending 决策,防止旧问题滞留。"""
    return _cancel_pending(conn, "workflow_id=?", (workflow_id,), reason)
