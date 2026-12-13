"""Cindy 规划前澄清（clarify-before-plan）状态服务。

职责边界：
- 只处理 **首次规划阶段**：任务 status=todo、从未有过 workflow、没有执行 run、
  不是派生子任务。已有 workflow / 已执行 / 非 todo 的任务不进入澄清。
- DB 是真相源：``tasks.intent_brief_json`` + ``task_brief_versions``；
  任务工作区 ``.anvil/intent-brief.json|md`` 只是投影。
- 确认后把 flow weight 写入 ``tasks.workflow_weight``（source=human），
  沿用现有 ``weights.resolve()`` 的优先级。
- 确认/跳过/编辑简报必须由 human 直接触发；agent 只能写草稿。
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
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
MAX_ROUNDS = 10
CLARIFY_MARKER = "[anvil:clarify]"
BLOCKING_OPEN_PREFIX = "[阻塞]"
ACCEPTED_OPEN_PREFIX = "[已接受]"
# v1.81 #282: 规划 run pin 过期统一失败类与原因。
BRIEF_CHANGED = "brief_changed"
BRIEF_EDITED_AFTER_PLANNING = "brief_edited_after_planning"
CLARIFICATION_STALE = "clarification_stale"
BRIEF_MISSING = "brief_missing"
# #353 migration/backfill: one-time startup import of pre-ledger clarification
# history, plus durable diagnostic/audit event types.
LEDGER_BACKFILL_MARKER = "schema.clarification_ledger_backfill_v1"
LEDGER_BACKFILL_SOURCE = "clarification_backfill"
ROUND_MISMATCH_EVENT = "clarification.round_mismatch"


class BriefExpiredError(RuntimeError):
    """规划 run 的 brief pin 与当前已确认简报不一致（不读取历史简报内容）。"""

    failure_class = BRIEF_CHANGED

    def __init__(self, reason: str):
        super().__init__(f"brief changed: {reason}")
        self.reason = reason


QUESTION_BLOCK_RE = re.compile(
    r"```anvil-questions\s*\n?(.*?)```", re.IGNORECASE | re.DOTALL)
PLAN_SHAPES = ("flat", "loop", "auto")
# 升级前的 `slices` 只作为历史只读值：读侧映射为 `loop`，新写入一律拒绝。
LEGACY_PLAN_SHAPES = ("slices",)
LIST_FIELDS = (
    "non_goals", "constraints", "acceptance", "assumptions", "open_questions", "risks")
TEXT_FIELDS = ("goal", "true_intent", "weight_rationale", "plan_shape_rationale")
BRIEF_KEYS = set(TEXT_FIELDS) | set(LIST_FIELDS) | {
    "weight", "plan_shape", "basis_hash", "confirmed_at", "confirmed_by"}
BASIS_FIELDS = (
    "title", "description", "type", "repo", "scope_paths", "acceptance", "base_branch")
CONFIRM_REQUIRED_TEXT = ("goal", "true_intent")
CONFIRM_REQUIRED_LIST = ("acceptance",)


# ---- 触发条件 -------------------------------------------------------------


def _require_task(conn: sqlite3.Connection, task_id: str) -> dict:
    task = tasks_service.get(conn, task_id)
    if task is None:
        raise LookupError(task_id)
    return task


def _is_strict_weight(weight: object) -> bool:
    """任务的有效 weight 是否为 strict（复用既有 weight 语义）。"""
    return weights.normalize(weight) == "strict"


def _task_effective_weight(task: dict) -> object:
    brief = task.get("intent_brief")
    brief = brief if isinstance(brief, dict) else {}
    return brief.get("weight") or task.get("workflow_weight")


def _flag_on() -> bool:
    return bool(getattr(config, "CINDY_CLARIFICATION_ENABLED", True))


def has_workflow(conn: sqlite3.Connection, task_id: str) -> bool:
    """任务是否已经有 workflow（首次规划阶段已结束）。"""
    return conn.execute(
        "SELECT 1 FROM workflows WHERE task_id=? LIMIT 1", (task_id,)
    ).fetchone() is not None


# ---- 规划 run brief pin 一致性守卫（v1.81 #282） --------------------------


def planner_brief_current(conn: sqlite3.Connection, run: dict) -> str | None:
    """检查携带 pin 的 planning-stage run 是否仍与当前已确认简报一致。

    只比较 live ``clarification_status`` / ``intent_brief_version``，**从不读取
    任何历史简报正文**。返回原因字符串；None 表示无需拦截（非规划 run 或
    legacy NULL pin 保持今天的实时读取行为）。所有原因对外统一为
    ``failure_class=brief_changed``。
    """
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
    """pin 过期时抛出 ``BriefExpiredError``；调用方不得继续渲染简报。"""
    reason = planner_brief_current(conn, run)
    if reason is not None:
        raise BriefExpiredError(reason)


def notify_brief_changed(conn: sqlite3.Connection, run: dict, reason: str) -> None:
    """生成一条 @human 通知：规划 run 因简报变更/缺失被终止。"""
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
    """把过期规划 run 收口为 failed/brief_changed、耗尽恢复并通知一次。

    冷唤醒、失败自动恢复、重启恢复、session-loss 恢复共用。写
    ``recovery_exhausted=1`` 让 failed-run 自动恢复查询跳过同一 run；而
    entry 自身也先检查该标记，因此 human 至多收到一条通知。
    """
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
    """Cindy 是否正在处理：clarify run 在跑，或确认后的 planner run 在跑。

    suspended 表示已发完消息、等待 human，不算思考；failed/abandoned 也不算。
    """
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
    """是否有过执行 run；规划/澄清 run 不算。

    - 步骤/工作流 run 直接由 step_id/workflow_id 判定；
    - mention/dispatch run 也是执行；
    - 直接任务 run（origin=NULL、prompt=NULL）在结束后同样算执行；
    - planner run 的 prompt 含 ``[anvil:plan]``，clarify run 含 ``[anvil:clarify]``，
      因此不会被误判。
    """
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
    """澄清子系统是否适用于该任务（与当前澄清状态无关）。"""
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


def open_question_marker(text: Any) -> str:
    """Return blocking|accepted|legacy for one open-question string.

    Leading marker runs may contain both forms; blocking wins if either is
    present. This keeps `[已接受][阻塞]` from being mistaken as accepted.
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
    if "blocking" in markers:
        return "blocking"
    if "accepted" in markers:
        return "accepted"
    return "legacy"


def split_open_questions(brief: dict | None) -> dict[str, list[str]]:
    out = {"blocking": [], "accepted": [], "legacy": []}
    for item in (brief or {}).get("open_questions") or []:
        text = str(item)
        out[open_question_marker(text)].append(text)
    return out


def _reject_blocking_open_questions(brief: dict | None) -> None:
    blocking = split_open_questions(brief)["blocking"]
    if blocking:
        raise ValueError(
            "阻塞性开放问题未解决，不能点击「确认规划」："
            + "；".join(blocking[:3])
            + ("…" if len(blocking) > 3 else ""))


def _present_plan_shape(shape: Any) -> Any:
    """读侧展示：历史 `slices` 映射为 `loop`。"""
    value = str(shape).strip().lower() if shape is not None else None
    return "loop" if value in LEGACY_PLAN_SHAPES else shape


def brief_ready(brief: dict | None) -> bool:
    try:
        # 读侧兼容历史 `slices`，否则旧简报会被判成未就绪而无法继续规划。
        _normalize_brief(brief, strict=True, allow_legacy_shape=True)
        return True
    except ValueError:
        return False


def _require_human(actor: str) -> None:
    if str(actor) != "human":
        raise ConflictError("only human can confirm, skip, or edit the intent brief")


def _scope_ack_required_for_counts(counts: dict) -> bool:
    """#351 策略单一来源：flag 开启且假设/风险有变化才要求范围影响确认。"""
    if not bool(getattr(config, "CLARIFY_LEDGER_UI", False)):
        return False
    return (counts["assumption_changes"] + counts["risk_changes"]) > 0


def scope_ack_required(conn: sqlite3.Connection, task_id: str) -> bool:
    """#351: 澄清期间假设/风险有字段变化时，确认前必须显式接受范围影响。

    只有 ``clarify_ledger_ui`` 开启时生效；关闭时确认流程与 #351 之前完全一致。
    变化来自服务端简报字段 diff（#350），不依赖模型自报。
    """
    return _scope_ack_required_for_counts(
        clarification_ledger.summary(conn, task_id))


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
    """把简报投影到任务工作区；DB 仍是真相源。"""
    target = task_workspace.path_for(task_id) / ".anvil"
    target.mkdir(parents=True, exist_ok=True)
    json_path = target / "intent-brief.json"
    json_path.write_text(
        json.dumps(brief, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8")
    (target / "intent-brief.md").write_text(
        _render_markdown(brief), encoding="utf-8")
    return json_path


# ---- 状态读取 -------------------------------------------------------------


def get_state(conn: sqlite3.Connection, task_id: str) -> dict:
    task = _require_task(conn, task_id)
    status = str(task.get("clarification_status") or "none")
    raw_brief = task.get("intent_brief")
    if not isinstance(raw_brief, dict):
        raw_brief = None
    ready = brief_ready(raw_brief)
    brief = dict(raw_brief) if raw_brief is not None else None
    if brief is not None and "plan_shape" in brief:
        brief["plan_shape"] = _present_plan_shape(brief["plan_shape"])
    weight = (brief or {}).get("weight") or task.get("workflow_weight")
    weight_source = task.get("workflow_weight_source")
    if weight and not weight_source:
        weight_source = "cindy" if brief else None
    plan_shape = _present_plan_shape((raw_brief or {}).get("plan_shape"))
    can_edit = status in ("in_progress", "stale")
    if status == "confirmed":
        can_edit = (not _has_active_run(conn, task_id)
                    and not _has_pending_draft(conn, task_id))
    waiting_for_human = (
        status == "in_progress"
        and tasks_service.waiting_for_human(
            conn, task_id, str(task.get("planner") or "cindy")))
    has_active_run = _has_active_run(conn, task_id)
    # 澄清中途 run 失败/消失时，允许 human 用同一入口重新开始；有活跃 run 时仍拒绝。
    can_retry = (status == "in_progress" and not has_active_run
                 and can_clarify(conn, task_id))
    # 轮次是派生值：按实际 grill 问题消息校准，兼容旧版按对话次数累计的数据。
    round_no = (sync_question_rounds(conn, task) if status == "in_progress"
                else int(task.get("clarification_round") or 0))
    open_questions = split_open_questions(raw_brief)
    ledger_summary = clarification_ledger.summary(
        conn, task_id, strict=_is_strict_weight(weight))
    ledger_summary["max_rounds"] = MAX_ROUNDS
    return {
        "task_id": task_id,
        "status": status,
        "round": round_no,
        "max_rounds": MAX_ROUNDS,
        "ledger": ledger_summary,
        # #351：仅在 UI 开关开启且假设/风险变化时要求范围影响确认。
        "scope_ack_required": _scope_ack_required_for_counts(ledger_summary),
        "scope_acknowledged_at": task.get("clarification_scope_ack_at"),
        "scope_acknowledged_by": task.get("clarification_scope_ack_by"),
        "brief": brief,
        "brief_version": int(task.get("intent_brief_version") or 0),
        "ready": ready,
        "blocking_open_questions": open_questions["blocking"],
        "accepted_open_questions": open_questions["accepted"],
        "legacy_open_questions": open_questions["legacy"],
        "weight": weight,
        "weight_source": weight_source,
        "plan_shape": plan_shape,
        "stale_reason": "任务定义已变更" if status == "stale" else None,
        "waiting_for_human": waiting_for_human,
        "has_active_run": has_active_run,
        # 已发出问题并等待 human 时，即使 run 仍残留 running 也不再显示思考动画。
        "thinking": _is_thinking(conn, task, status) and not waiting_for_human,
        "can_start": status in ("none", "stale", "skipped")
        and can_clarify(conn, task_id),
        "can_retry": can_retry,
        "can_confirm": (status in ACTIVE_STATUSES and ready
                        and not open_questions["blocking"]),
        "can_skip": status in ACTIVE_STATUSES,
        "can_edit": can_edit,
    }


def recover_after_failed_run(conn: sqlite3.Connection, task_id: str, *,
                             run_id: str, reason: str | None = None) -> dict | None:
    """clarify run 失败/放弃后恢复任务可操作性。

    只在 ``clarification_status='in_progress'`` 且没有其它活跃 clarify run 时生效：
    - 没有简报 → ``none``（UI 重新给「开始澄清」入口）；
    - 已有简报 → ``stale``（保留草稿，但要求重新确认）。
    状态写入走 CAS，绝不覆盖并发确认/跳过。
    """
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


# ---- 迁移 -----------------------------------------------------------------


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
    # 失败/消失的澄清 run 不会自行复活：没有活跃 run 时允许 human 重新开始
    # （状态仍是 in_progress，否则 UI 只剩一个无法操作的「澄清中」）。
    active_run = _has_active_run(conn, task_id)
    if status not in ("none", "stale", "skipped") and not (
            status == "in_progress" and not active_run):
        raise ConflictError(f"task {task_id} clarification is {status}")
    now = now_iso()
    changed = tasks_service.update_task_fields(
        conn, task_id,
        fields={
            "clarification_status": "in_progress",
            "clarification_round": 0,
            "clarification_confirmed_at": None,
            # #351 新一轮澄清需要重新接受假设/风险范围影响。
            "clarification_scope_ack_at": None,
            "clarification_scope_ack_by": None,
        },
        extra_where="COALESCE(clarification_status,'none')=?",
        extra_params=(status,),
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
               actor: str = "cindy", reason: str | None = None) -> dict:
    task = _require_task(conn, task_id)
    if str(task.get("clarification_status") or "none") != "in_progress":
        raise ConflictError(
            f"task {task_id} clarification is {task.get('clarification_status')}; "
            "brief drafts are only accepted while in_progress")
    normalized = _normalize_brief(brief, strict=False)
    normalized["basis_hash"] = basis_hash(task)
    version = _next_version(task)
    now = now_iso()
    changed = tasks_service.update_task_fields(
        conn, task_id,
        fields={"intent_brief_json": jdumps(normalized),
                "intent_brief_version": version},
        extra_where="clarification_status='in_progress'", now=now)
    if changed != 1:
        raise ConflictError("clarification state changed; retry")
    _record_version(conn, task_id, version, "draft", normalized, actor, reason)
    # #350：服务端字段级 diff，挂到当前轮次（无轮次则保持未归属）。
    previous = task.get("intent_brief")
    clarification_ledger.record_brief_delta(
        conn, task_id,
        from_version=int(task.get("intent_brief_version") or 0),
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


def confirm(conn: sqlite3.Connection, task_id: str, *,
            brief: dict | None = None, weight: str | None = None,
            plan_shape: str | None = None,
            acknowledge_open_questions: bool = False,
            acknowledge_scope_impact: bool = False,
            actor: str = "human", reason: str | None = None) -> dict:
    _require_human(actor)
    task = _require_task(conn, task_id)
    status = str(task.get("clarification_status") or "none")
    if status not in ACTIVE_STATUSES:
        raise ConflictError(f"task {task_id} clarification is {status}; cannot confirm")
    merged: dict[str, Any] = dict(brief if brief is not None else (
        task.get("intent_brief") if isinstance(task.get("intent_brief"), dict) else {}))
    if weight is not None:
        merged["weight"] = weight
    if plan_shape is not None:
        merged["plan_shape"] = plan_shape
    for server_field in ("basis_hash", "confirmed_at", "confirmed_by"):
        merged.pop(server_field, None)
    normalized = _normalize_brief(merged, strict=True)
    _reject_blocking_open_questions(normalized)
    if normalized.get("open_questions") and not acknowledge_open_questions:
        raise ValueError(
            "open questions remain; pass acknowledge_open_questions=true to confirm")
    # #351：假设/风险在澄清期间变化时，需要显式接受范围影响；这不替代阻塞问题门。
    needs_scope_ack = scope_ack_required(conn, task_id)
    if needs_scope_ack and not acknowledge_scope_impact:
        raise ValueError(
            "澄清期间假设/风险发生变化，确认前请先勾选已查看并接受范围影响；"
            "pass acknowledge_scope_impact=true to confirm")
    now = now_iso()
    normalized["basis_hash"] = basis_hash(task)
    normalized["confirmed_at"] = now
    normalized["confirmed_by"] = "human"
    version = _next_version(task)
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
        # 幂等：同一任务重复确认/重试不得改写第一次的确认时间与确认人。
        raw_sets=[
            ("clarification_scope_ack_at=COALESCE(clarification_scope_ack_at, ?)",
             now),
            ("clarification_scope_ack_by=COALESCE(clarification_scope_ack_by, ?)",
             actor),
        ] if needs_scope_ack and acknowledge_scope_impact else None,
        extra_where="clarification_status=?", extra_params=(status,), now=now)
    if changed != 1:
        raise ConflictError("clarification state changed; retry")
    _record_version(conn, task_id, version, "confirmed", normalized, actor, reason)
    # #350：确认时 human 仍可能直接改简报；与前版本做同样字段级 diff，
    # 挂在当前轮次，避免确认时改动被静默吞掉。
    previous = task.get("intent_brief")
    clarification_ledger.record_brief_delta(
        conn, task_id,
        from_version=int(task.get("intent_brief_version") or 0),
        to_version=version,
        old_brief=previous if isinstance(previous, dict) else None,
        new_brief=normalized)
    ledger.emit(
        conn, "clarification.confirmed", task_id=task_id,
        actor_type="human", actor=actor,
        payload={"version": version, "weight": weight_value,
                 "plan_shape": normalized.get("plan_shape")})
    conn.commit()
    project_brief(conn, task_id, normalized)
    return get_state(conn, task_id)


def skip(conn: sqlite3.Connection, task_id: str, *,
         actor: str = "human", reason: str | None = None) -> dict:
    _require_human(actor)
    task = _require_task(conn, task_id)
    status = str(task.get("clarification_status") or "none")
    if status not in ACTIVE_STATUSES:
        raise ConflictError(f"task {task_id} clarification is {status}; cannot skip")
    now = now_iso()
    brief = task.get("intent_brief")
    if not isinstance(brief, dict):
        brief = {}
    open_questions = list(brief.get("open_questions") or [])
    version = _next_version(task)
    changed = tasks_service.update_task_fields(
        conn, task_id,
        fields={
            "clarification_status": "skipped",
            "intent_brief_version": version,
            "clarification_confirmed_at": now,
            "clarification_basis_hash": basis_hash(task),
        },
        extra_where="clarification_status=?", extra_params=(status,), now=now)
    if changed != 1:
        raise ConflictError("clarification state changed; retry")
    _record_version(conn, task_id, version, "skipped", brief, actor, reason)
    ledger.emit(
        conn, "clarification.skipped", task_id=task_id,
        actor_type="human", actor=actor,
        payload={"version": version, "reason": reason,
                 "open_questions": open_questions,
                 "unresolved_not_approved": bool(open_questions)})
    conn.commit()
    return get_state(conn, task_id)


def update_brief(conn: sqlite3.Connection, task_id: str, brief: dict, *,
                 actor: str = "human", reason: str | None = None) -> dict:
    """human 在确认后编辑简报；有活跃 planner run 或 pending 草案时拒绝。"""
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
    normalized = _normalize_brief(brief, strict=True)
    _reject_blocking_open_questions(normalized)
    now = now_iso()
    normalized["basis_hash"] = basis_hash(task)
    normalized["confirmed_at"] = now
    normalized["confirmed_by"] = "human"
    version = _next_version(task)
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
        extra_where="clarification_status='confirmed'", now=now)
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


# ---- 工作区简报：只读预览 + 人工确认后导入 --------------------------------

WORKSPACE_BRIEF_CANDIDATES = ("brief.json", ".anvil/intent-brief.json")
WORKSPACE_BRIEF_MAX_BYTES = 256_000


def preview_workspace_brief(conn: sqlite3.Connection, task_id: str) -> dict:
    """只读预览工作区里的 ``brief.json`` / ``.anvil/intent-brief.json``。

    绝不写入 DB。Cindy 在运行时环境失败时可能把草稿写在工作区（v1.62.1 事故现场），
    但它只能作为 human 查看后手动导入的候选，不能自动成为真相源。
    """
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
    """human 查看后导入为**草稿**；导入不等于确认。

    - 只有 human 能调用；
    - 必须 ``reviewed=True``（两步：先 preview，再带 reviewed 导入）；
    - 只用显式传入或 preview 得到的结构，不自动读取/落库；
    - 导入后仍走既有结构化确认（POST /clarification/confirm）。
    """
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
    # 先校验结构，避免把坏草稿写进版本历史。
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


def mark_stale(conn: sqlite3.Connection, task_id: str, *,
               reason: str | None = None, actor: str = "system") -> dict | None:
    """任务定义材料性变更后标记 stale；只在无 workflow 的任务上生效。"""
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
        tasks_service.mention(
            conn, task_id, "system", "human",
            f"任务定义已变更，请在任务简报卡点击「确认规划」或「直接规划」：{reason or '任务定义已变更'}",
            context=MentionContext.CLARIFICATION_STALE)
    except Exception:  # noqa: BLE001 —— 提醒失败不阻断 stale 状态
        pass
    conn.commit()
    return get_state(conn, task_id)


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
    """澄清未确认时，服务端拒绝创建 workflow / workflow_revision 草案。"""
    row = conn.execute(
        "SELECT clarification_status FROM tasks WHERE id=?", (task_id,)).fetchone()
    if row is not None and str(row["clarification_status"] or "none") in ACTIVE_STATUSES:
        raise ConflictError(
            "clarification not confirmed; confirm the intent brief or skip before "
            "creating a workflow draft")


def confirmed_brief(conn: sqlite3.Connection, task_id: str) -> dict | None:
    """读取已确认的任务简报；未确认/不存在时返回 None。"""
    row = conn.execute(
        "SELECT clarification_status, intent_brief_json FROM tasks WHERE id=?",
        (task_id,)).fetchone()
    if row is None or str(row["clarification_status"] or "none") != "confirmed":
        return None
    brief = jloads(row["intent_brief_json"], None)
    return brief if isinstance(brief, dict) else None


def confirmed_brief_version(conn: sqlite3.Connection, task_id: str) -> int | None:
    """当前已确认简报版本；无确认简报或版本 < 1 时返回 None。

    只读取 live ``clarification_status`` / ``intent_brief_version``，用于草案
    创建盖章与审批比对，不读取任何历史简报正文。
    """
    row = conn.execute(
        "SELECT clarification_status, intent_brief_version FROM tasks WHERE id=?",
        (task_id,)).fetchone()
    if row is None or str(row["clarification_status"] or "none") != "confirmed":
        return None
    version = int(row["intent_brief_version"] or 0)
    return version if version >= 1 else None


def apply_confirmed_weight(conn: sqlite3.Connection, task_id: str,
                           tree: dict) -> dict:
    """把 human 在澄清阶段确认的流程强度写进 workflow 草案。

    weight 的最终解析本来就有 human override 兜底；这里同步草案本身，
    避免审批页/草案树仍显示 Cindy 的旧建议（例如 strict）。
    """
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
    """按已确认简报的 plan_shape 校验 workflow 结构。

    - flat：禁止任何 loop（step-level 与顶层 loop 模板都算）；
    - loop：要求至少一个 step-level loop；
    - auto：不约束；
    - slices（历史只读）：豁免新规则，仍按旧路径要求 plan_slices 步骤 +
      顶层 loop 模板。
    读取的是落库原始值，因此旧简报的 slices 不会被读侧映射丢失。
    create/update/approve 三个入口都在 normalize_definition 之后调用，
    检查服务端展开后的实际结构。
    """
    brief = confirmed_brief(conn, task_id)
    if not brief:
        return
    shape = str(brief.get("plan_shape") or "auto").strip().lower()
    steps = tree.get("steps") or tree.get("children") or []
    # step 级 loop 是 loop 模式的新写法（issue #25）；顶层 loop 只属于 legacy
    # plan_slices 模板或旧结构。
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


def _question_block_questions(message: str) -> list[Any] | None:
    """解析消息里的结构化问题块；无块或没有可渲染题时返回 None。

    使用 ``mention_intent`` 的共享 lenient parser，保证轮次统计与收件箱/UI
    对「块是否合法」的理解一致：一个 questions 列表若没有任何题能渲染
    （例如缺选项），就不是合法问题批次，不计轮。
    """
    block = mention_intent.parse_question_block(message, strict=False)
    if block.status is not mention_intent.QuestionBlockStatus.RENDERABLE:
        return None
    return block.questions


def _has_malformed_question_block(message: str) -> bool:
    """消息带 anvil-questions 块，但块无效或没有任何可渲染的问题。"""
    if QUESTION_BLOCK_RE.search(message or "") is None:
        return False
    block = mention_intent.parse_question_block(message, strict=False)
    return block.status is mention_intent.QuestionBlockStatus.INVALID


def _rounds_any_mention() -> bool:
    """回滚开关：任意 mention 计轮。默认关闭，只统计问题批次。"""
    return bool(getattr(config, "CLARIFY_ROUNDS_ANY_MENTION", False))


def _mention_rows(conn: sqlite3.Connection, task: dict) -> list[Any]:
    """本轮澄清（最近一次 clarification.started 之后）planner→human 的 mention。"""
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
        out.append((row, str(payload.get("message") or "")))
    return out


def count_question_rounds(conn: sqlite3.Connection, task: dict) -> int:
    """统计 Cindy 主动推进入澄清的轮次。

    - 默认：只数带合法 ``anvil-questions`` 块的问题批次；最终确认 mention
      和普通进度 mention 不计轮。
    - ``CLARIFY_ROUNDS_ANY_MENTION`` 打开：回退旧规则，任意 planner→human
      mention 计一轮。
    两种口径都按同一回合（同 ``run_id``）去重，只计一轮。
    human 的追问与修正始终不计数。
    """
    any_mention = _rounds_any_mention()
    count = 0
    seen_turns: set[str] = set()
    for row, message in _mention_rows(conn, task):
        counts = any_mention or _question_block_questions(message) is not None
        if not counts:
            continue
        run_id = row["run_id"]
        # 同一 run 视为同一回合；旧数据/直连调用没有 run_id 时各自成一轮。
        turn = f"run:{run_id}" if run_id else f"mention:{row['id']}"
        if turn in seen_turns:
            continue
        seen_turns.add(turn)
        count += 1
    return min(count, MAX_ROUNDS)


def read_ledger(conn: sqlite3.Connection, task_id: str) -> dict:
    """Read the task's recorded rounds and questions (Clarification Ledger)."""
    task = _require_task(conn, task_id)
    return clarification_ledger.read(
        conn, task_id, max_rounds=MAX_ROUNDS,
        strict=_is_strict_weight(_task_effective_weight(task)))


def question_round_count(conn: sqlite3.Connection, task: dict) -> int:
    """权威轮次：有 ledger 记录时读记录，否则回退旧的派生算法（#348）。"""
    if _rounds_any_mention():
        # 回滚开关语义是「任意 mention 计轮」，与问题批次身份无关，
        # 此时只信任派生算法，避免 ledger 覆盖回滚行为。
        return count_question_rounds(conn, task)
    recorded = clarification_ledger.recorded_round_count(conn, task["id"])
    if recorded > 0:
        return recorded
    return count_question_rounds(conn, task)


def _audit_round_mismatch_once(conn: sqlite3.Connection, task_id: str,
                               ledger_rounds: int, derived_rounds: int) -> int:
    """Record a ledger-vs-derived mismatch once per task; the ledger wins.

    The event is durable evidence for migration debugging. It is emitted at
    most once per task so a read path that keeps recomputing the projection
    cannot spam the timeline.
    """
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
    """Make ``tasks.clarification_round`` a projection of the ledger (#353).

    Tasks without ledger records keep the derived fallback untouched. When the
    ledger is authoritative and its count differs from the old derived count,
    an audit event is written and the ledger value is stored.
    """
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


def sync_question_rounds(conn: sqlite3.Connection, task: dict) -> int:
    """把 tasks.clarification_round 校准为权威轮次（兼容旧数据/升级）。"""
    current = int(task.get("clarification_round") or 0)
    if str(task.get("clarification_status") or "none") != "in_progress":
        return current
    recorded = clarification_ledger.recorded_round_count(conn, task["id"])
    actual = question_round_count(conn, task)
    audited = 0
    if recorded > 0 and not _rounds_any_mention():
        derived = count_question_rounds(conn, task)
        if derived != recorded:
            audited = _audit_round_mismatch_once(
                conn, task["id"], recorded, derived)
    if actual != current:
        tasks_service.update_task_fields(
            conn, task["id"],
            fields={"clarification_round": actual},
            extra_where="clarification_status='in_progress'",
            touch_updated_at=False)
        conn.commit()
    elif audited:
        conn.commit()
    return actual


# ---- #353 历史回填 ---------------------------------------------------------


def _answers_exist_for(conn: sqlite3.Connection,
                       activity_id: int) -> bool:
    return conn.execute(
        "SELECT 1 FROM clarification_answers WHERE source_activity_id=? LIMIT 1",
        (int(activity_id),)).fetchone() is not None


def _emit_backfill_diagnostic(conn: sqlite3.Connection, task_id: str,
                              activity_id: int, diagnostic: str | None) -> int:
    """Record a malformed historical block without creating a round.

    ``(source, source_id)`` is unique in ``events``, so reruns do not duplicate
    the diagnostic. This is deliberately not a ``clarification_rounds`` row:
    the block did not identify a round (ADR-0004).
    """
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
    """First confirm/skip timestamp after ``since``; answers stop there."""
    row = conn.execute(
        "SELECT ts FROM events WHERE task_id=? AND event_type IN "
        "('clarification.confirmed','clarification.skipped') AND ts>=? "
        "ORDER BY ts LIMIT 1", (task_id, since)).fetchone()
    return str(row["ts"]) if row is not None else None


def _malformed_diagnostic(message: str) -> str:
    block = mention_intent.parse_question_block(message, strict=False)
    return block.diagnostic or "anvil-questions block is invalid"


def backfill_ledger(conn: sqlite3.Connection) -> dict:
    """Backfill pre-ledger clarification history into the clarification ledger.

    Idempotent and safe to rerun: rounds dedupe by ``(task, run)`` / source
    activity, questions are only written with a new round, answers skip a
    source message that already has rows (including human corrections), and a
    malformed block only writes a diagnostic event. A same-run duplicate keeps
    the earliest valid batch. The caller owns the final commit boundary — this
    function commits once at the end so a startup run is atomic.
    """
    stats = {"rounds": 0, "questions": 0, "answers": 0, "unlinked": 0,
             "diagnostics": 0, "projected": 0}
    if _rounds_any_mention():
        # Rollback switch restores the legacy "any mention counts" semantics;
        # the ledger is not authoritative in that mode.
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
                    message, strict=False)
                if block.questions:
                    created = clarification_ledger.record_round(
                        conn, tid, questions=list(block.questions),
                        run_id=row["run_id"], source_activity_id=activity_id,
                        format_valid=True,
                        diagnostic=None,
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
            # A historical answer is a human reply to the planner after a round
            # was asked and before confirmation/skip. Messages already recorded
            # by the live write path (source activity present) are left alone.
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
    """Startup entry point: run :func:`backfill_ledger` once per database.

    The settings marker keeps startup cheap; rerunning the underlying backfill
    directly is still idempotent. Rollback mode does not set the marker so the
    backfill runs if the operator later turns the legacy semantics off.
    """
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
    """记录 human 的澄清回答（#349）；澄清不在进行中时不动。

    只记录回复给任务 planner 的 mention（澄清问题由 planner 发出）；@ 其他
    角色的旁支消息不算回答。结构化回答按题关联并计算是否采纳推荐；纯文本/
    未知题号标 ``unlinked``，绝不猜对应题。未选中的题保持未回答。
    写入失败时由调用方事务回滚。
    """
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
    """mention 落库后记录问题批次并校准轮次；实际新增轮次时才写事件。

    默认只记录带合法 ``anvil-questions`` 块的问题批次：同一 run 重复投递
    幂等；块格式错误时不建轮，但仍追加一条系统提醒，避免格式问题被静默忽略。
    回滚开关 ``CLARIFY_ROUNDS_ANY_MENTION`` 打开时恢复旧口径（任意
    planner→human mention 计一轮），不再写 ledger。
    """
    task = _require_task(conn, task_id)
    current = int(task.get("clarification_round") or 0)
    status = str(task.get("clarification_status") or "none")
    # 只有任务 planner / onboarding 角色的问题批次才是权威轮次；其它角色的
    # 合法问题块（例如旁支讨论）不能建轮或抬高 must_conclude，与
    # count_question_rounds / 回填口径保持一致。
    planner = str(task.get("planner") or "")
    if not (actor == planner or roles_service.is_onboarding(conn, actor)):
        return current
    if (status == "in_progress" and message is not None
            and not _rounds_any_mention()):
        block = mention_intent.parse_question_block(message, strict=False)
        if block.questions:
            # 记录轮次与题目；派生值包含本轮，作为轮号提示以兼容升级前的
            # 旧数据（无回填时也不至于把轮号重置为 1）。
            clarification_ledger.record_round(
                conn, task_id,
                questions=list(block.questions),
                run_id=run_id,
                source_activity_id=source_activity_id,
                round_no=count_question_rounds(conn, task),
                format_valid=True,
                diagnostic=None)
    round_no = sync_question_rounds(conn, task)
    if round_no > current:
        ledger.emit(
            conn, "clarification.question_round", task_id=task_id,
            actor_type="role", actor=actor,
            payload={"round": round_no, "max_rounds": MAX_ROUNDS})
        conn.commit()
    if (status == "in_progress" and message is not None
            and _has_malformed_question_block(message)):
        if _rounds_any_mention():
            note = (
                "Cindy 的 anvil-questions 问题块格式无效；回滚开关下任意 mention "
                "计轮，本轮仍计入澄清轮次。请修正为合法 JSON 且包含非空 "
                "questions 列表。")
        else:
            note = (
                "Cindy 的 anvil-questions 问题块格式无效，本轮未计入澄清轮次；"
                "请修正为合法 JSON 且包含非空 questions 列表。")
        tasks_service.context_note(conn, task_id, "system", note)
    return round_no


def start_clarify_run(conn: sqlite3.Connection, db_path: str,
                      orchestrator, task_id: str, planner: str, *,
                      assignees: list[str] | None = None,
                      human_message: str | None = None,
                      replace_active: bool = True,
                      reason: str | None = None) -> dict:
    """启动一轮 clarify run。

    每次 human 回复都新建 run（replace_active=True abandon 旧的 suspended run），
    但 run 本身不消耗轮次；轮次按 Cindy 实际发出的 grill 问题批次派生并校准。
    第 MAX_ROUNDS 轮起 prompt 带 must_conclude。
    run 以 `[anvil:clarify]` 开头，graph/nodes 据此注入 CLARIFY_PROTOCOL。
    """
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
    must_conclude = round_no >= MAX_ROUNDS
    if assignees is None:
        assignees = planning_service._assignees(conn, task_id)

    # run 只保存最小阶段输入（轮次/人回复/收束要求）；简报草稿、Roster、知识与
    # 时间线由上下文装配器在冷唤醒时实时读取（services.context_assembler）。
    any_mention = _rounds_any_mention()
    prompt = CLARIFY_MARKER + "\n" + CLARIFY_PROTOCOL
    prompt += (
        "\n\n## 当前澄清状态\n"
        f"- 已消耗的澄清轮次：{round_no}/{MAX_ROUNDS}\n"
        f"- {'下一次 mention' if any_mention else '下一批合法问题'}将记为第 "
        f"{min(round_no + 1, MAX_ROUNDS)} 轮；"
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
            "若仍有 [阻塞] 条目：不能提示 human 点击「确认规划」；写清阻塞、影响和 human 需要补齐的决定，"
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
