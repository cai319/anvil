"""Cindy 规划前澄清（clarify-before-plan）服务。

状态与问题生命周期由 :mod:`anvil.services.brief_session` 持有；本模块保留
既有公共入口（兼容旧调用方）以及澄清 run、历史回填与工作区简报导入。
DB 是真相源：``tasks.intent_brief_json`` + ``task_brief_versions`` +
``clarification_question_records``；任务工作区 ``.anvil/intent-brief.json|md``
只是投影。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from .. import config, run_status
from ..util import ConflictError, jdumps, jloads, new_id, now_iso
from . import (brief_session, clarification_ledger, ledger, mention_intent,
               roles as roles_service, task_workspace, tasks as tasks_service,
               weights)
from .mention_intent import MentionContext, payload_with_intent
from .brief_session import (  # noqa: F401 - compatibility surface
    ACCEPTED_OPEN_PREFIX, ACTIVE_STATUSES, BASIS_FIELDS, BLOCKING_OPEN_PREFIX,
    BRIEF_KEYS, CLARIFY_MARKER, CONFIRM_REQUIRED_LIST, CONFIRM_REQUIRED_TEXT,
    CONTENT_LIST_FIELDS, LEGACY_PLAN_SHAPES, LIST_FIELDS, PLAN_SHAPES,
    QUESTION_BLOCK_RE, QUESTION_STATUSES, ROUND_MISMATCH_EVENT, STATUSES,
    TEXT_FIELDS, BriefSession, _has_active_run, _has_execution_run,
    _has_malformed_question_block, _has_pending_draft, _is_strict_weight,
    _is_subtask, _is_thinking, _max_rounds, _mention_rows, _next_version,
    _normalize_brief, _present_plan_shape, _project_round_from_ledger,
    _question_block_questions, _record_version, _render_markdown,
    _require_human, _require_task, _resolve_planner, _rounds_any_mention,
    _task_effective_weight, _audit_round_mismatch_once, accept_open_questions,
    accept_questions, basis_hash, brief_ready, can_clarify, confirm,
    count_question_rounds, get_state, has_workflow, mark_stale,
    materialize_questions, open_question_marker, owns_transaction,
    project_brief, propose_questions, question_round_count,
    recover_after_failed_run, resolve_question, save_draft, skip,
    split_open_questions, start, sync_question_rounds, update_brief,
    validate_draft,
)

# v1.81 #282: 规划 run pin 过期统一失败类与原因。
BRIEF_CHANGED = "brief_changed"
BRIEF_EDITED_AFTER_PLANNING = "brief_edited_after_planning"
CLARIFICATION_STALE = "clarification_stale"
BRIEF_MISSING = "brief_missing"
# #353 migration/backfill: one-time startup import of pre-ledger clarification
# history, plus durable diagnostic/audit event types.
LEDGER_BACKFILL_MARKER = "schema.clarification_ledger_backfill_v1"
LEDGER_BACKFILL_SOURCE = "clarification_backfill"


class BriefExpiredError(RuntimeError):
    """规划 run 的 brief pin 与当前已确认简报不一致（不读取历史简报内容）。"""

    failure_class = BRIEF_CHANGED

    def __init__(self, reason: str):
        super().__init__(f"brief changed: {reason}")
        self.reason = reason


def _flag_on() -> bool:
    return bool(getattr(config, "CINDY_CLARIFICATION_ENABLED", True))


# ---- 规划 run brief pin 一致性守卫（v1.81 #282） --------------------------


def planner_brief_current(conn: sqlite3.Connection, run: dict) -> str | None:
    if str(run.get("stage") or "") != "planning":
        return None
    pinned = run.get("brief_version")
    if pinned is None:
        return None
    task_id = run.get("task_id")
    task = tasks_service.get(conn, task_id) if task_id else None
    if task is None:
        return BRIEF_MISSING
    status = str(task.get("clarification_status") or "none")
    if status != "confirmed":
        return CLARIFICATION_STALE if status == "stale" else BRIEF_MISSING
    if int(task.get("intent_brief_version") or 0) != int(pinned):
        return BRIEF_EDITED_AFTER_PLANNING
    return None


def require_current_brief(conn: sqlite3.Connection, run: dict) -> None:
    reason = planner_brief_current(conn, run)
    if reason is not None:
        raise BriefExpiredError(reason)


def notify_brief_changed(conn: sqlite3.Connection, run: dict, reason: str) -> None:
    task_id = run.get("task_id")
    if not task_id:
        return
    sender = roles_service.notification_sender(conn, task_id)
    message = ("任务简报在规划开始后已变更或不再有效，原规划 run 已终止，"
               "不会按旧简报继续。请查看最新简报后重新规划。")
    ledger.emit_activity(
        conn, task_id=task_id, role_slug=sender, kind="mention",
        run_id=run.get("id"),
        payload=jdumps(payload_with_intent(
            {
                "target": "human",
                "event": "run.brief_changed",
                "run_id": run.get("id"),
                "reason": reason,
                "failure_class": BRIEF_CHANGED,
                "message": message,
            },
            target="human", message=message, event="run.brief_changed")),
        now=now_iso())


def fail_run_for_brief_change(conn: sqlite3.Connection, run: dict,
                              reason: str | None = None) -> bool:
    from . import runs as runs_service

    run_id = run.get("id")
    if not run_id:
        return False
    fresh = conn.execute(
        "SELECT recovery_exhausted FROM runs WHERE id=?", (run_id,)).fetchone()
    if fresh is None or int(fresh["recovery_exhausted"] or 0):
        return False
    reason = reason or BRIEF_MISSING
    marked = runs_service.set_status(
        conn, run_id, "failed", ended_at=now_iso(),
        failure_class=BRIEF_CHANGED,
        failure_message=f"brief changed: {reason}",
        from_statuses=run_status.RESTARTABLE_RUN_STATUSES)
    if not marked:
        return False
    runs_service.mark_recovery_exhausted(
        conn, run_id, from_statuses=("failed",))
    ledger.emit(
        conn, "run.brief_changed", task_id=run.get("task_id"), run_id=run_id,
        actor_type="system", actor="scheduler",
        payload={"reason": reason, "failure_class": BRIEF_CHANGED})
    notify_brief_changed(conn, run, reason)
    conn.commit()
    return True


def _reject_blocking_open_questions(brief: dict | None) -> None:
    blocking = split_open_questions(brief)["blocking"]
    if blocking:
        raise ValueError(
            "阻塞性开放问题未解决，不能点击「确认规划」："
            + "；".join(blocking[:3])
            + ("…" if len(blocking) > 3 else ""))


# ---- 工作区简报：只读预览 + 人工确认后导入 --------------------------------

WORKSPACE_BRIEF_CANDIDATES = ("brief.json", ".anvil/intent-brief.json")
WORKSPACE_BRIEF_MAX_BYTES = 256_000


def preview_workspace_brief(conn: sqlite3.Connection, task_id: str) -> dict:
    _require_task(conn, task_id)
    workspace = task_workspace.path_for(task_id)
    for rel in WORKSPACE_BRIEF_CANDIDATES:
        path = workspace / rel
        if not path.is_file():
            continue
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        if size > WORKSPACE_BRIEF_MAX_BYTES:
            return {
                "exists": True, "path": str(path), "relative_path": rel,
                "brief": None, "error": (
                    f"工作区简报过大（{size} 字节）；请人工检查后手工粘贴导入。"),
            }
        try:
            brief = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return {
                "exists": True, "path": str(path), "relative_path": rel,
                "brief": None, "error": f"无法解析工作区简报：{exc}",
            }
        if not isinstance(brief, dict):
            return {
                "exists": True, "path": str(path), "relative_path": rel,
                "brief": None, "error": "工作区简报必须是 JSON 对象",
            }
        return {
            "exists": True, "path": str(path), "relative_path": rel,
            "brief": brief, "error": None,
        }
    return {"exists": False, "path": None, "relative_path": None,
            "brief": None, "error": None}


def import_workspace_brief(conn: sqlite3.Connection, task_id: str, *,
                           brief: dict | None = None,
                           reviewed: bool = False,
                           actor: str = "human",
                           reason: str | None = None) -> dict:
    _require_human(actor)
    if not reviewed:
        raise ValueError(
            "workspace brief import requires reviewed=true after preview")
    task = _require_task(conn, task_id)
    status = str(task.get("clarification_status") or "none")
    if status != "in_progress":
        raise ConflictError(
            f"task {task_id} clarification is {status}; start clarification before "
            "importing a workspace brief")
    preview = preview_workspace_brief(conn, task_id)
    chosen = brief if isinstance(brief, dict) else preview.get("brief")
    if not isinstance(chosen, dict):
        raise ValueError(
            preview.get("error") or "no workspace brief found to import")
    _normalize_brief(chosen, strict=False)
    state = save_draft(
        conn, task_id, chosen, actor="human",
        reason=reason or f"imported workspace {preview.get('relative_path') or 'brief'}")
    ledger.emit(
        conn, "clarification.workspace_brief_imported", task_id=task_id,
        actor_type="human", actor="human",
        payload={"path": preview.get("relative_path"),
                 "requires_confirmation": True})
    conn.commit()
    return {
        "imported": True,
        "requires_confirmation": True,
        "source": preview.get("relative_path"),
        "clarification": state,
    }


def versions(conn: sqlite3.Connection, task_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM task_brief_versions WHERE task_id=? ORDER BY version",
        (task_id,)).fetchall()
    out: list[dict] = []
    for row in rows:
        item = dict(row)
        item["brief"] = jloads(item.pop("brief_json", "{}"), {})
        out.append(item)
    return out


# ---- 门禁与 run -----------------------------------------------------------


def assert_workflow_allowed(conn: sqlite3.Connection, task_id: str) -> None:
    row = conn.execute(
        "SELECT clarification_status FROM tasks WHERE id=?", (task_id,)).fetchone()
    if row is not None and str(row["clarification_status"] or "none") in ACTIVE_STATUSES:
        raise ConflictError(
            "clarification not confirmed; confirm the intent brief or skip before "
            "creating a workflow draft")


def confirmed_brief(conn: sqlite3.Connection, task_id: str) -> dict | None:
    row = conn.execute(
        "SELECT clarification_status, intent_brief_json FROM tasks WHERE id=?",
        (task_id,)).fetchone()
    if row is None or str(row["clarification_status"] or "none") != "confirmed":
        return None
    brief = jloads(row["intent_brief_json"], None)
    return brief if isinstance(brief, dict) else None


def confirmed_brief_version(conn: sqlite3.Connection, task_id: str) -> int | None:
    row = conn.execute(
        "SELECT clarification_status, intent_brief_version FROM tasks WHERE id=?",
        (task_id,)).fetchone()
    if row is None or str(row["clarification_status"] or "none") != "confirmed":
        return None
    version = int(row["intent_brief_version"] or 0)
    return version if version >= 1 else None


def apply_confirmed_weight(conn: sqlite3.Connection, task_id: str,
                           tree: dict) -> dict:
    brief = confirmed_brief(conn, task_id)
    if not brief:
        return tree
    weight = weights.normalize(brief.get("weight"))
    if weight is None:
        return tree
    out = dict(tree)
    out["weight"] = weight
    out["weight_rationale"] = (
        "澄清阶段确认：" + (brief.get("weight_rationale") or "human 确认"))
    return out


def enforce_plan_shape(conn: sqlite3.Connection, task_id: str, tree: dict) -> None:
    brief = confirmed_brief(conn, task_id)
    if not brief:
        return
    shape = str(brief.get("plan_shape") or "auto").strip().lower()
    steps = tree.get("steps") or tree.get("children") or []
    has_step_loop = any(
        isinstance(step.get("loop"), dict)
        for step in steps if isinstance(step, dict))
    has_top_loop = isinstance(tree.get("loop"), dict)
    if shape == "auto":
        return
    if shape == "flat":
        found = []
        if has_step_loop:
            found.append("step-level loop")
        if has_top_loop:
            found.append("top-level loop")
        if found:
            raise ConflictError(
                "confirmed plan_shape=flat; flat plans allow no loop, but the "
                f"draft declares {' and '.join(found)}. Remove all loops to stay "
                "flat, or confirm plan_shape=loop/auto first")
        return
    if shape == "loop":
        if not has_step_loop:
            raise ConflictError(
                "confirmed plan_shape=loop; loop plans require at least one "
                "step-level loop (`loop` on a step). Add a step-level loop, or "
                "confirm plan_shape=flat/auto first")
        return
    if shape == "slices":
        has_plan_slices = any(
            str(step.get("kind") or "") == "plan_slices"
            for step in steps if isinstance(step, dict))
        if not (has_step_loop or (has_plan_slices and has_top_loop)):
            raise ConflictError(
                "confirmed plan_shape=slices; legacy plans require a step-level "
                "loop or a plan_slices step plus a top-level loop template")


def read_ledger(conn: sqlite3.Connection, task_id: str) -> dict:
    task = _require_task(conn, task_id)
    return clarification_ledger.read(
        conn, task_id, max_rounds=_max_rounds(),
        strict=_is_strict_weight(_task_effective_weight(task)))


# ---- #353 历史回填 ---------------------------------------------------------


def _answers_exist_for(conn: sqlite3.Connection,
                       activity_id: int) -> bool:
    return conn.execute(
        "SELECT 1 FROM clarification_answers WHERE source_activity_id=? LIMIT 1",
        (int(activity_id),)).fetchone() is not None


def _emit_backfill_diagnostic(conn: sqlite3.Connection, task_id: str,
                              activity_id: int, diagnostic: str | None) -> int:
    existing = conn.execute(
        "SELECT 1 FROM events WHERE source=? AND source_id=? LIMIT 1",
        (LEDGER_BACKFILL_SOURCE, int(activity_id))).fetchone()
    if existing is not None:
        return 0
    ledger.emit(
        conn, "clarification.backfill_diagnostic", task_id=task_id,
        actor_type="system", actor="system",
        source=LEDGER_BACKFILL_SOURCE, source_id=int(activity_id),
        payload={"source_activity_id": int(activity_id),
                 "diagnostic": diagnostic or "invalid anvil-questions block"})
    return 1


def _answer_cutoff(conn: sqlite3.Connection, task_id: str,
                   since: str) -> str | None:
    row = conn.execute(
        "SELECT ts FROM events WHERE task_id=? AND event_type IN "
        "('clarification.confirmed','clarification.skipped') AND ts>=? "
        "ORDER BY ts LIMIT 1", (task_id, since)).fetchone()
    return str(row["ts"]) if row is not None else None


def _malformed_diagnostic(message: str) -> str:
    block = mention_intent.parse_question_block(
        message, strict=False, lifecycle=True)
    return block.diagnostic or "anvil-questions block is invalid"


def backfill_ledger(conn: sqlite3.Connection) -> dict:
    stats = {"rounds": 0, "questions": 0, "answers": 0, "unlinked": 0,
             "diagnostics": 0, "projected": 0}
    if _rounds_any_mention():
        return stats
    task_rows = conn.execute(
        "SELECT DISTINCT task_id FROM activities "
        "WHERE kind='mention' AND task_id IS NOT NULL").fetchall()
    for task_row in task_rows:
        tid = str(task_row["task_id"])
        task = tasks_service.get(conn, tid)
        if task is None:
            continue
        planner = str(task.get("planner") or "cindy")
        started = conn.execute(
            "SELECT ts FROM events WHERE task_id=? "
            "AND event_type='clarification.started' ORDER BY ts DESC LIMIT 1",
            (tid,)).fetchone()
        since = str(started["ts"]) if started is not None else ""
        cutoff = _answer_cutoff(conn, tid, since)
        round_seen = clarification_ledger.recorded_round_count(conn, tid) > 0
        rows = conn.execute(
            "SELECT id, role_slug, run_id, payload_json, created_at "
            "FROM activities WHERE task_id=? AND kind='mention' "
            "AND created_at>=? ORDER BY created_at, id", (tid, since)).fetchall()
        for row in rows:
            payload = jloads(row["payload_json"], {})
            if not isinstance(payload, dict):
                continue
            message = str(payload.get("message") or "")
            target = payload.get("target")
            role = str(row["role_slug"] or "")
            activity_id = int(row["id"])
            if target == "human" and role and (
                    role == planner or roles_service.is_onboarding(conn, role)):
                block = mention_intent.parse_question_block(
                    message, strict=False, lifecycle=True)
                if block.questions:
                    created = clarification_ledger.record_round(
                        conn, tid, questions=list(block.questions),
                        run_id=row["run_id"], source_activity_id=activity_id,
                        format_valid=True, diagnostic=None,
                        created_at=row["created_at"])
                    if created["created"]:
                        stats["rounds"] += 1
                        stats["questions"] += int(created["question_count"])
                    round_seen = True
                    continue
                if _has_malformed_question_block(message):
                    stats["diagnostics"] += _emit_backfill_diagnostic(
                        conn, tid, activity_id, _malformed_diagnostic(message))
                continue
            if role != "human" or not round_seen or target != planner:
                continue
            if cutoff is not None and str(row["created_at"]) >= cutoff:
                continue
            if _answers_exist_for(conn, activity_id):
                continue
            recorded = clarification_ledger.record_answers(
                conn, tid,
                source_activity_id=activity_id,
                created_at=row["created_at"],
                **clarification_ledger.legacy_answer_payload(conn, tid, message))
            stats["answers"] += int(recorded.get("recorded") or 0)
            stats["unlinked"] += int(recorded.get("unlinked") or 0)
        if _project_round_from_ledger(conn, task) is not None:
            stats["projected"] += 1
    conn.commit()
    return stats


def backfill_ledger_once(conn: sqlite3.Connection) -> dict:
    zeros = {"rounds": 0, "questions": 0, "answers": 0, "unlinked": 0,
             "diagnostics": 0, "projected": 0}
    if _rounds_any_mention():
        return zeros
    marker = conn.execute(
        "SELECT value FROM settings WHERE key=?",
        (LEDGER_BACKFILL_MARKER,)).fetchone()
    if marker is not None:
        return zeros
    stats = backfill_ledger(conn)
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
        "updated_at=excluded.updated_at",
        (LEDGER_BACKFILL_MARKER, "1", now_iso()))
    conn.commit()
    return stats


def record_human_answers(conn: sqlite3.Connection, task_id: str, *,
                         target: str | None = None,
                         answers: list[dict] | None = None,
                         free_text: str | None = None,
                         message: str | None = None,
                         source_activity_id: int | None = None) -> dict | None:
    task = _require_task(conn, task_id)
    if str(task.get("clarification_status") or "none") != "in_progress":
        return None
    planner = str(task.get("planner") or "")
    if target is not None and planner and target != planner:
        return None
    return clarification_ledger.record_answers(
        conn, task_id, answers=answers, free_text=free_text,
        message=message, source_activity_id=source_activity_id)


def record_question_round(conn: sqlite3.Connection, task_id: str, *,
                          actor: str, message: str | None = None,
                          run_id: str | None = None,
                          source_activity_id: int | None = None) -> int:
    task = _require_task(conn, task_id)
    current = int(task.get("clarification_round") or 0)
    status = str(task.get("clarification_status") or "none")
    planner = str(task.get("planner") or "")
    if not (actor == planner or roles_service.is_onboarding(conn, actor)):
        return current
    if (status == "in_progress" and message is not None
            and not _rounds_any_mention()):
        block = mention_intent.parse_question_block(
            message, strict=False, lifecycle=True)
        if block.questions:
            clarification_ledger.record_round(
                conn, task_id,
                questions=list(block.questions),
                run_id=run_id,
                source_activity_id=source_activity_id,
                round_no=count_question_rounds(conn, task),
                format_valid=True,
                diagnostic=None)
            # New structured questions become lifecycle records in the same
            # mention transaction; materialization is idempotent.
            materialize_questions(conn, task_id)
    round_no = sync_question_rounds(conn, task)
    if round_no > current:
        ledger.emit(
            conn, "clarification.question_round", task_id=task_id,
            actor_type="role", actor=actor,
            payload={"round": round_no, "max_rounds": _max_rounds()})
    if (status == "in_progress" and message is not None
            and _has_malformed_question_block(message)):
        diagnostic = _malformed_diagnostic(message)
        if _rounds_any_mention():
            note = (
                "Cindy 的 anvil-questions 问题块格式无效（"
                f"{diagnostic}）；回滚开关下任意 mention 计轮，本轮仍计入"
                "澄清轮次。请修正为合法 JSON、每题带合法 dimension 与布尔 "
                "blocking，且包含非空 questions 列表。")
        else:
            note = (
                "Cindy 的 anvil-questions 问题块格式无效（"
                f"{diagnostic}），本轮未计入澄清轮次；请修正为合法 JSON、"
                "每题带合法 dimension 与布尔 blocking，且包含非空 questions 列表。")
        tasks_service.context_note(conn, task_id, "system", note)
    return round_no


def start_clarify_run(conn: sqlite3.Connection, db_path: str,
                      orchestrator, task_id: str, planner: str, *,
                      assignees: list[str] | None = None,
                      human_message: str | None = None,
                      replace_active: bool = True,
                      reason: str | None = None) -> dict:
    from ..graph.render import CLARIFY_PROTOCOL
    from . import planning as planning_service
    from . import runs as runs_service

    if roles_service.is_onboarding(conn, planner):
        roles_service.ensure_onboarding(conn)
    task = _require_task(conn, task_id)
    if str(task.get("clarification_status") or "none") != "in_progress":
        raise ConflictError(
            f"task {task_id} clarification is {task.get('clarification_status')}; "
            "cannot start a clarify run")

    if replace_active:
        for row in conn.execute(
            "SELECT id FROM runs WHERE task_id=? AND role_slug=? "
            f"AND status NOT IN ({run_status.sql_list(run_status.TERMINAL_RUN_STATUSES)})",
            (task_id, planner),
        ).fetchall():
            runs_service.set_status(
                conn, row["id"], "abandoned", ended_at=now_iso(),
                failure_class="superseded",
                from_statuses=run_status.ACTIVE_RUN_STATUSES)
    else:
        existing = conn.execute(
            "SELECT * FROM runs WHERE task_id=? AND role_slug=? AND origin='clarify' "
            f"AND status NOT IN ({run_status.sql_list(run_status.TERMINAL_RUN_STATUSES)}) "
            "ORDER BY started_at DESC, rowid DESC LIMIT 1",
            (task_id, planner)).fetchone()
        if existing is not None:
            return dict(existing)

    now = now_iso()
    changed = tasks_service.update_task_fields(
        conn, task_id,
        extra_where="clarification_status='in_progress'", now=now)
    if changed != 1:
        raise ConflictError("clarification state changed; retry")
    task = _require_task(conn, task_id)
    round_no = sync_question_rounds(conn, task)
    max_rounds = _max_rounds()
    must_conclude = round_no >= max_rounds
    if assignees is None:
        assignees = planning_service._assignees(conn, task_id)

    any_mention = _rounds_any_mention()
    prompt = CLARIFY_MARKER + "\n" + CLARIFY_PROTOCOL
    prompt += (
        "\n\n## 当前澄清状态\n"
        f"- 已消耗的澄清轮次：{round_no}/{max_rounds}\n"
        f"- {'下一次 mention' if any_mention else '下一批合法问题'}将记为第 "
        f"{min(round_no + 1, max_rounds)} 轮；"
        f"{'同一回合多条只计一轮' if any_mention else '普通 mention/最终确认不计轮'}\n"
        f"- 轮次统计：{'任意 mention 计轮（同一回合多条只计一轮）' if any_mention else '仅合法问题批次计轮'}\n"
        f"- must_conclude：{'true' if must_conclude else 'false'}\n")
    size_block = planning_service._task_size_block(task)
    if size_block:
        prompt += "\n\n## 任务规模信息（参考）\n" + size_block
    if human_message and str(human_message).strip():
        prompt += "\n\n## human 本轮回复\n" + str(human_message).strip()
    if must_conclude:
        prompt += (
            "\n\n## 本轮强制收束\n已达 grill 问题上限：不再开新问题。"
            "若系统注入的当前问题状态仍有阻塞性问题（blocking）："
            "不能提示 human 点击「确认规划」；写清阻塞、影响和 human 需要补齐的决定，"
            "保存草稿后结束回合。否则写最终简报并用 anvil task mention 提示 human 点击「确认规划」。\n")
    elif any_mention:
        prompt += (
            "\n\n## 本轮要求\n先更新简报草稿，再用 anvil task mention 通知 human；"
            "然后结束回合。human 的追问/修正不消耗轮次；普通轮提示「请回答这一题」，"
            "简报就绪的确认轮才提示「请点击「确认规划」」。"
            "回滚开关下任意 mention 计一轮，请把这一轮要说的合并到一条消息里。\n")
    else:
        prompt += (
            "\n\n## 本轮要求\n先更新简报草稿，再用 anvil task mention 通知 human；"
            "然后结束回合。human 的追问/修正不消耗轮次；普通轮提示「请回答这一题」，"
            "简报就绪的确认轮才提示「请点击「确认规划」」。只有附带新的 "
            "anvil-questions 问题块时才记为新一轮；点击「确认规划」不计轮。\n")
    if reason:
        prompt += f"\n## 触发原因\n{reason}\n"

    run = runs_service.create_run(
        conn, planner, task_id, prompt=prompt, origin="clarify", stage="clarify")
    ledger.emit(
        conn, "clarification.round_started", task_id=task_id, run_id=run["id"],
        actor_type="system", actor="system",
        payload={"round": round_no, "must_conclude": must_conclude,
                 "has_human_message": bool(human_message)})
    conn.commit()
    if orchestrator:
        try:
            orchestrator.pump(db_path, run["id"], "wake", {})
        except Exception:  # noqa: BLE001 —— 唤醒失败不阻断 run 创建
            pass
    return run
