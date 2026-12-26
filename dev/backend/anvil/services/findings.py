"""任务问题板（Issue Board）：安全 findings、审核者、人工确认与任务闸门。

数据模型：
- `task_finding_boards`：每任务一行，in_progress / completed；
- `task_findings`：reviewer 通过 CLI 写入的结构化安全 finding；
- `task_reviewers`：允许填写 finding 并完成问题板的角色。

状态：
- finding: draft -> submitted -> confirmed / false_positive / changes_requested；
  changes_requested -> submitted（reviewer 补证/修改后重交）；
  submitted -> withdrawn（作者在 human 处置前撤回；终态，不计入门禁统计）；
- board: in_progress -> completed；human request-changes/reopen -> in_progress；
  reviewer 完成流程不变；无 reviewer 的非空板在全部 finding 已决后允许 human
  安全结单；空板（排除 withdrawn）+ 无 reviewer 在终审自动放行；
- task: board 就绪（completed 或空板自动放行）+ workflow done -> in_review；
  H6/5B final review 仅被未决 gating findings 阻断（low/info 不阻断，可在
  最终阶段批量确认/已阅），全部 findings 仍在最终汇总/问题板视图呈现。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3

from .. import config
from ..status_vocab import FINDING_STATUSES
from ..util import ConflictError, jdumps, jloads, new_id, now_iso
from . import permissions, quality_reviews

RISK_TYPES: dict[str, str] = {
    "injection": "注入",
    "authn_authz": "认证/越权",
    "info_disclosure": "信息泄露",
    "ssrf": "SSRF",
    "path_traversal": "路径穿越",
    "deserialization": "反序列化",
    "race_condition": "竞态/并发",
    "memory_safety": "内存安全",
    "logic_flaw": "逻辑缺陷",
    "crypto": "密码学",
    "supply_chain": "供应链",
    "dos": "拒绝服务",
    "config": "配置安全",
    "other": "其他",
}
SEVERITIES: dict[str, str] = {
    "critical": "严重",
    "high": "高",
    "medium": "中",
    "low": "低",
    "info": "提示",
}
FIX_PRIORITIES: dict[str, str] = {
    "P0": "P0 · 立即修复",
    "P1": "P1 · 高优先",
    "P2": "P2 · 计划修复",
    "P3": "P3 · 低优先",
}
POC_STATUSES: dict[str, str] = {
    "provided": "已提供 PoC",
    "not_verified": "未验证（需说明原因）",
    "not_applicable": "不适用（需说明原因）",
}

FIELD_SPECS: dict[str, dict] = {
    "title": {"label": "问题标题", "max": 200, "required": True},
    "risk_type": {"label": "风险类型", "enum": RISK_TYPES, "required": True},
    "severity": {"label": "严重等级", "enum": SEVERITIES, "required": True},
    "module": {"label": "问题所在模块", "max": 500, "required": True},
    "function_name": {"label": "问题函数", "max": 500, "required": True},
    "file_path": {"label": "文件", "max": 1000, "required": True},
    "line_numbers": {"label": "行号", "max": 200, "required": True},
    "preconditions": {"label": "触发前置条件", "max": 20000, "required": True},
    "reasoning_chain": {"label": "推理链（CoT）", "max": 30000, "required": True},
    "risk_description": {"label": "问题风险描述", "max": 20000, "required": True},
    "attack_path": {"label": "攻击路径（数据流分析）", "max": 30000, "required": True},
    "trigger_point": {"label": "触发点", "max": 10000, "required": True},
    "poc_status": {"label": "PoC 状态", "enum": POC_STATUSES, "required": True},
    "poc": {"label": "技术证明（PoC）/ 豁免原因", "max": 40000, "required": True},
    "fix_priority": {"label": "修复优先级", "enum": FIX_PRIORITIES, "required": True},
    "fix_suggestion": {"label": "修复建议", "max": 20000, "required": True},
    "confidence": {"label": "问题最终置信度", "int": True, "required": True},
}
FIELD_ORDER = tuple(FIELD_SPECS)
REQUIRED_FIELDS = tuple(k for k, v in FIELD_SPECS.items() if v.get("required"))
# Single source shared with generated frontend vocabulary and OpenAPI.
STATUSES = FINDING_STATUSES

# --- H6 disposition gating (spec §14) -------------------------------------
# A finding gates final review/acceptance when it can affect the real
# deliverable, not merely because it is still ``submitted``.
GATING_SEVERITIES = frozenset({"critical", "high"})
NON_GATING_SEVERITIES = frozenset({"low", "info"})
# Risk types that keep a medium finding gating even without a core-deliverable
# link. Keep this list deliberately small: everything else is batch-coverable.
CRITICAL_RISK_TYPES = frozenset({
    "injection", "authn_authz", "deserialization", "path_traversal", "ssrf",
    "memory_safety", "race_condition", "crypto", "supply_chain",
    "info_disclosure",
})
PENDING_FINDING_STATUSES = ("draft", "submitted", "changes_requested")
BATCH_SAMPLE_LIMIT = 5
_BATCH_CHUNK = 500


def _core_linked(finding: dict | None) -> bool:
    """Whether the finding is linked to a core deliverable (ADR-0012).

    Explicit ``task_deliverables`` entries are core by definition; the flag is
    attached by :func:`gating_pending` / :func:`_classify_batch`.
    """
    finding = finding or {}
    return bool(
        finding.get("core_linked")
        or finding.get("linked_core_deliverable")
        or finding.get("core_deliverable"))


def gates_task(finding: dict | None, task: dict | None = None) -> bool:
    """Disposition-aware gating formula: severity × core link × risk type.

    - critical/high always gate, linked or not;
    - medium gates only when linked to a core deliverable or a critical risk;
    - low/info never gate;
    - an unclassified (empty/unknown) severity stays gating as a safe default.

    ``task`` is accepted for the shared seam signature; the formula itself is
    task-independent.
    """
    severity = str((finding or {}).get("severity") or "").strip().lower()
    risk_type = str((finding or {}).get("risk_type") or "").strip().lower()
    if severity in GATING_SEVERITIES:
        return True
    if severity in NON_GATING_SEVERITIES:
        return False
    if severity == "medium":
        return _core_linked(finding) or risk_type in CRITICAL_RISK_TYPES
    return True


def _chunks(items: list, size: int = _BATCH_CHUNK):
    for start in range(0, len(items), size):
        yield items[start:start + size]


def _core_linked_finding_ids(conn: sqlite3.Connection,
                             task_ids: list[str]) -> set[str]:
    ids = list(dict.fromkeys(str(t) for t in task_ids if t))
    linked: set[str] = set()
    for chunk in _chunks(ids):
        marks = ",".join("?" for _ in chunk)
        try:
            rows = conn.execute(
                "SELECT DISTINCT finding_id FROM task_deliverables "
                f"WHERE task_id IN ({marks}) AND finding_id IS NOT NULL",
                chunk).fetchall()
        except sqlite3.OperationalError:
            return linked
        linked.update(str(row["finding_id"]) for row in rows)
    return linked


def gating_pending_batch(
        conn: sqlite3.Connection, task_ids: list[str] | tuple[str, ...],
        *, statuses: tuple[str, ...] = PENDING_FINDING_STATUSES,
) -> dict[str, list[dict]]:
    """Gating findings per task, excluding non-gating, withdrawn and decided.

    The gating formula is evaluated once in :func:`gates_task`; this helper only
    gathers candidate rows and core-link flags with a bounded number of queries.
    """
    ids = list(dict.fromkeys(str(t) for t in task_ids if t))
    out: dict[str, list[dict]] = {tid: [] for tid in ids}
    selected = tuple(str(s) for s in statuses)
    if not ids or not selected:
        return out
    linked = _core_linked_finding_ids(conn, ids)
    status_marks = ",".join("?" for _ in selected)
    for chunk in _chunks(ids):
        marks = ",".join("?" for _ in chunk)
        rows = conn.execute(
            "SELECT * FROM task_findings "
            f"WHERE task_id IN ({marks}) AND status IN ({status_marks}) "
            "AND status NOT IN ('withdrawn','confirmed','false_positive') "
            "ORDER BY updated_at DESC, id DESC",
            (*chunk, *selected)).fetchall()
        for row in rows:
            item = _row(row)
            if item is None:
                continue
            item["core_linked"] = str(row["id"]) in linked
            item["gating"] = gates_task(item)
            if item["gating"]:
                out.setdefault(str(row["task_id"]), []).append(item)
    return out


def gating_pending(
        conn: sqlite3.Connection, task_id: str,
        *, statuses: tuple[str, ...] = PENDING_FINDING_STATUSES) -> list[dict]:
    """Only the findings that actually block final review/acceptance."""
    return gating_pending_batch(
        conn, [task_id], statuses=statuses).get(str(task_id), [])


def gating_blockers(conn: sqlite3.Connection, task_id: str,
                    *, statuses: tuple[str, ...] = PENDING_FINDING_STATUSES
                    ) -> dict:
    """Pending gating findings grouped for the readiness blocker payload."""
    items = gating_pending(conn, task_id, statuses=statuses)
    by_status: dict[str, int] = {}
    for item in items:
        status = str(item.get("status") or "")
        by_status[status] = by_status.get(status, 0) + 1
    return {
        "pending": by_status,
        "pending_count": len(items),
        "finding_ids": [str(item["id"]) for item in items],
        "findings": items,
    }


class FindingValidationError(ConflictError):
    """字段缺失/非法；API 映射为 422 并返回 missing_fields。"""

    def __init__(self, missing_fields: list[str], errors: list[str] | None = None):
        self.missing_fields = list(missing_fields)
        self.errors = list(errors or [])
        msg = "; ".join(self.errors) or (
            "missing fields: " + ", ".join(self.missing_fields))
        super().__init__(msg)


def schema() -> dict:
    """字段/枚举/中文标签，供前端表单与 CLI template 使用。"""
    return {
        "fields": [
            {"key": key, **spec,
             "label": spec.get("label", key),
             **({"enum_labels": spec["enum"]} if "enum" in spec else {})}
            for key, spec in FIELD_SPECS.items()
        ],
        "risk_types": RISK_TYPES,
        "severities": SEVERITIES,
        "fix_priorities": FIX_PRIORITIES,
        "poc_statuses": POC_STATUSES,
        "statuses": STATUSES,
        "required": list(REQUIRED_FIELDS),
    }


def _row(row) -> dict | None:
    return _decorate(dict(row)) if row is not None else None


def _decorate(item: dict) -> dict:
    """Expose the stable ``finding_id`` alias and legacy slice fallback (#232).

    ``finding_id`` is the canonical identity of the row (alias of ``id``);
    artifacts and deliverables link by it. ``slice_id`` supersedes ``step_id``
    for new reads, but legacy rows created before #232 keep only ``step_id``.
    """
    item["finding_id"] = item.get("id")
    if item.get("slice_id") is None:
        item["slice_id"] = item.get("step_id")
    item.setdefault("cycle_id", None)
    item.setdefault("loop_item_id", None)
    item["evidence"] = jloads(item.pop("evidence_json", None) or "[]", [])
    return item


def _slice_coordinates(conn: sqlite3.Connection, workflow_id: str | None,
                       slice_id: str | None) -> dict:
    """Project cycle/loop coordinates from the execution shadow table.

    Only unambiguous ``(workflow_id, slice_id)`` matches are used; flat or
    unresolved rows keep NULL cycle/loop (never guessed).
    """
    coords = {"slice_id": slice_id, "cycle_id": None, "loop_item_id": None}
    if not workflow_id or not slice_id:
        return coords
    try:
        row = conn.execute(
            "SELECT slice_id, cycle_id, loop_item_id FROM workflow_slices "
            "WHERE workflow_id=? AND slice_id=? LIMIT 1",
            (workflow_id, slice_id)).fetchone()
    except sqlite3.OperationalError:
        row = None
    if row is not None:
        coords["slice_id"] = row["slice_id"] or slice_id
        coords["cycle_id"] = row["cycle_id"]
        coords["loop_item_id"] = row["loop_item_id"]
    return coords


def verification_for(conn: sqlite3.Connection,
                     finding_ids: list[str]) -> dict[str, dict]:
    """由成功的 PoC 作业派生 finding 验证状态；不改手工 poc_status。"""
    ids = [str(f) for f in finding_ids if f]
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    try:
        rows = conn.execute(
            "SELECT finding_id, id, status, created_at, finished_at "
            f"FROM sandbox_jobs WHERE finding_id IN ({marks}) "
            "ORDER BY created_at DESC, id DESC", ids).fetchall()
    except sqlite3.OperationalError:
        return {}
    grouped: dict[str, list] = {}
    for row in rows:
        grouped.setdefault(str(row["finding_id"]), []).append(row)
    out: dict[str, dict] = {}
    for fid, jobs in grouped.items():
        statuses = {job["status"] for job in jobs}
        if "succeeded" in statuses:
            status = "verified"
        elif statuses & {"queued", "waiting_approval", "running"}:
            status = "pending"
        elif "blocked" in statuses:
            status = "blocked"
        elif statuses & {"failed", "canceled", "rejected"}:
            status = "failed"
        else:
            status = "none"
        latest = jobs[0]
        out[fid] = {
            "status": status,
            "job_id": latest["id"],
            "updated_at": latest["finished_at"] or latest["created_at"],
        }
    return out


def _task(conn: sqlite3.Connection, task_id: str):
    return conn.execute(
        "SELECT id, title, status, issue_board_enabled, assignee, planner "
        "FROM tasks WHERE id=?", (task_id,)
    ).fetchone()


def _enabled_task(conn: sqlite3.Connection, task_id: str):
    task = _task(conn, task_id)
    if task is None:
        raise LookupError(task_id)
    if not task["issue_board_enabled"]:
        raise ConflictError("issue board is not enabled for this task")
    return task


def _text(conn, key: str, value) -> str:
    spec = FIELD_SPECS[key]
    text = str(value or "").strip()
    limit = int(spec.get("max") or 0)
    if limit and len(text) > limit:
        raise FindingValidationError(
            [], [f"{spec['label']} 超过 {limit} 字符"])
    return text


def _validate_partial(payload: dict) -> dict:
    out: dict = {}
    errors: list[str] = []
    for key in FIELD_ORDER:
        if key not in payload or payload[key] is None:
            continue
        spec = FIELD_SPECS[key]
        if spec.get("int"):
            try:
                value = int(payload[key])
            except (TypeError, ValueError):
                errors.append(f"{spec['label']} 必须是 0–100 的整数")
                continue
            if value < 0 or value > 100:
                errors.append(f"{spec['label']} 必须在 0–100 之间")
                continue
            out[key] = value
            continue
        text = _text(None, key, payload[key])
        enum = spec.get("enum")
        if enum is not None and text and text not in enum:
            errors.append(f"{spec['label']} 非法：{text}")
            continue
        out[key] = text
    if "title" in out and not out["title"]:
        errors.append("问题标题不能为空")
    if errors:
        raise FindingValidationError([], errors)
    return out


def _validate_submit(row: dict) -> None:
    def _missing(key: str) -> bool:
        value = row.get(key)
        if key == "confidence":
            return value is None  # 0 是合法置信度，不能当作空值
        return not str(value or "").strip()

    missing = [key for key in REQUIRED_FIELDS if _missing(key)]
    errors: list[str] = []
    for key in ("risk_type", "severity", "fix_priority", "poc_status"):
        spec = FIELD_SPECS[key]
        value = str(row.get(key) or "").strip()
        if value and value not in spec["enum"]:
            errors.append(f"{spec['label']} 非法：{value}")
    try:
        confidence = int(row.get("confidence"))
    except (TypeError, ValueError):
        confidence = -1
    if confidence < 0 or confidence > 100:
        errors.append("问题最终置信度必须在 0–100 之间")
    if str(row.get("poc_status") or "") in ("not_verified", "not_applicable") \
            and not str(row.get("poc") or "").strip():
        errors.append("PoC 豁免时必须说明未验证/不适用的原因")
    if missing or errors:
        raise FindingValidationError(missing, errors)


def is_reviewer(conn: sqlite3.Connection, task_id: str, role: str | None) -> bool:
    if not role:
        return False
    return conn.execute(
        "SELECT 1 FROM task_reviewers WHERE task_id=? AND role_slug=? LIMIT 1",
        (task_id, role),
    ).fetchone() is not None


def _is_task_member(conn: sqlite3.Connection, task_id: str,
                    role: str | None) -> bool:
    if not role:
        return False
    if conn.execute(
            "SELECT 1 FROM task_assignees WHERE task_id=? AND role_slug=? LIMIT 1",
            (task_id, role)).fetchone() is not None:
        return True
    return conn.execute(
        "SELECT 1 FROM tasks WHERE id=? AND assignee=? LIMIT 1",
        (task_id, role)).fetchone() is not None


def _permission_actor(conn: sqlite3.Connection, task_id: str,
                      role: str | None, *,
                      owns_step: bool = False) -> permissions.Actor:
    """Project the DB actor facts into the pure permission seam."""
    slug = str(role or "").strip()
    if slug in ("", "human"):
        return permissions.Actor(kind="human", role="human")
    if slug == "system":
        return permissions.Actor(kind="system", role="system")
    return permissions.Actor(
        kind="role", role=slug,
        is_reviewer=is_reviewer(conn, task_id, slug),
        is_assignee=_is_task_member(conn, task_id, slug),
        owns_step=owns_step,
    )


def _permission_stage(conn: sqlite3.Connection,
                      task_id: str) -> permissions.Stage:
    task = _task(conn, task_id)
    return permissions.Stage(
        task_id=task_id,
        task_status=str(task["status"]) if task is not None else None)


def _permission_target(finding: dict) -> permissions.Target:
    return permissions.Target(
        type="finding", id=finding.get("id"), state=finding.get("status"),
        author_role=finding.get("author_role"),
        decided_by=finding.get("decided_by"),
        decided_at=finding.get("decided_at"),
        task_id=finding.get("task_id"))


def _enforce(decision: permissions.PermissionDecision) -> None:
    """Compatibility wrapper: policy decision -> H2 HTTP semantics."""
    if decision.allowed:
        return
    if decision.kind == permissions.CONFLICT:
        raise ConflictError(decision.reason)
    raise PermissionError(decision.reason)


def _require_reviewer(conn: sqlite3.Connection, task_id: str,
                      role: str | None, *,
                      action: str = "finding.create") -> None:
    _enforce(permissions.can(
        _permission_actor(conn, task_id, role), action,
        permissions.Target(type="finding"),
        _permission_stage(conn, task_id)))


def _require_human(conn: sqlite3.Connection, task_id: str,
                   actor: str | None, action: str) -> None:
    """Human-only boundary expressed through the same policy table."""
    _enforce(permissions.can(
        _permission_actor(conn, task_id, actor), action,
        permissions.Target(type="finding"),
        _permission_stage(conn, task_id)))


def reviewer_roles(conn: sqlite3.Connection, task_id: str) -> list[str]:
    return [r["role_slug"] for r in conn.execute(
        "SELECT role_slug FROM task_reviewers WHERE task_id=? ORDER BY added_at, role_slug",
        (task_id,),
    ).fetchall()]


def _board_row(conn: sqlite3.Connection, task_id: str) -> dict | None:
    return _row(conn.execute(
        "SELECT * FROM task_finding_boards WHERE task_id=?", (task_id,)
    ).fetchone())


def board_status(conn: sqlite3.Connection, task_id: str) -> str | None:
    row = _board_row(conn, task_id)
    return str(row["status"]) if row is not None else None


def _status_counts(conn: sqlite3.Connection, task_id: str) -> dict[str, int]:
    counts = {status: 0 for status in STATUSES}
    for row in conn.execute(
            "SELECT status, COUNT(*) AS n FROM task_findings WHERE task_id=? "
            "GROUP BY status", (task_id,)).fetchall():
        if row["status"] in counts:
            counts[str(row["status"])] = int(row["n"])
    return counts


def _board_progress(conn: sqlite3.Connection, task_id: str, *,
                    board: dict | None = None) -> dict:
    """Board facts projected from :mod:`services.board_facts` (single owner).

    Predicates (auto-pass, human-safe completion, pending/total/empty facts)
    are never re-derived here; this adapter only keeps the legacy dict shape
    and the display-only status counts/board row for the findings API.
    """
    from . import board_facts

    if board is None:
        board = _board_row(conn, task_id)
    counts = _status_counts(conn, task_id)
    fact = next(iter(board_facts.derive_facts(conn, task_ids=[task_id])), None)
    if fact is None:  # defensively no task row: report no derived capability
        return {
            "board": board,
            "board_status": str(board["status"]) if board is not None else None,
            "counts": counts,
            "total": 0,
            "pending": 0,
            "reviewers": [],
            "has_reviewers": False,
            "empty": True,
            "auto_passed": False,
            "human_can_complete": False,
        }
    return {
        "board": board,
        "board_status": fact.board_status,
        "counts": counts,
        "total": fact.total_active,
        "pending": fact.pending_findings,
        "reviewers": list(fact.reviewers),
        "has_reviewers": fact.has_reviewers,
        "empty": fact.empty,
        "auto_passed": fact.auto_passed,
        "human_can_complete": fact.human_can_complete,
    }


def ensure_board(conn: sqlite3.Connection, task_id: str) -> dict:
    now = now_iso()
    conn.execute(
        "INSERT OR IGNORE INTO task_finding_boards "
        "(task_id, status, summary, created_at, updated_at) VALUES (?,?,?,?,?)",
        (task_id, "in_progress", None, now, now),
    )
    return _board_row(conn, task_id) or {
        "task_id": task_id, "status": "in_progress", "summary": None,
        "created_at": now, "updated_at": now,
    }


def _writable_board(conn: sqlite3.Connection, task_id: str, role: str) -> dict:
    """允许 reviewer 继续写入；流程未完成时自动纠正“过早 complete”。

    loop/切片工作流中，reviewer 可能在第一片就执行了 finding complete。
    只要任务还没进入最终评审（in_review）或终态，后续切片写入 finding 时应
    自动把问题板重新打开，而不是让整个工作流失败。
    """
    board = ensure_board(conn, task_id)
    if board["status"] != "completed":
        return board
    task = _task(conn, task_id)
    if task is None or task["status"] not in ("todo", "in_progress"):
        raise ConflictError("issue board is completed; reopen it before adding findings")
    now = now_iso()
    conn.execute(
        "UPDATE task_finding_boards SET status='in_progress', completed_at=NULL, "
        "reopened_by=?, reopened_at=?, updated_at=? WHERE task_id=?",
        (role, now, now, task_id),
    )
    _audit(conn, role, task_id, "finding_board.auto_reopen",
           {"reason": "finding write after premature completion"})
    conn.commit()
    _comment(conn, task_id, role,
             "问题板在流程未完成时被提前标记完成；写入新 finding 前已自动重新打开。")
    return ensure_board(conn, task_id)


def get_finding(conn: sqlite3.Connection, finding_id: str,
                task_id: str | None = None) -> dict | None:
    row = conn.execute(
        "SELECT * FROM task_findings WHERE id=?", (finding_id,)
    ).fetchone()
    if row is None:
        return None
    if task_id is not None and row["task_id"] != task_id:
        return None
    item = _row(row)
    if item is not None:
        item["verification"] = verification_for(
            conn, [finding_id]).get(finding_id, {"status": "none"})
    return item


def list_findings(conn: sqlite3.Connection, task_id: str, *,
                  status: str | None = None, severity: str | None = None,
                  risk_type: str | None = None, q: str | None = None,
                  limit: int = 500) -> list[dict]:
    _enabled_task(conn, task_id)
    clauses = ["task_id=?"]
    params: list = [task_id]
    if status:
        clauses.append("status=?")
        params.append(status)
    if severity:
        clauses.append("severity=?")
        params.append(severity)
    if risk_type:
        clauses.append("risk_type=?")
        params.append(risk_type)
    if q and str(q).strip():
        like = f"%{str(q).strip()}%"
        clauses.append("(title LIKE ? OR module LIKE ? OR function_name LIKE ? "
                       "OR file_path LIKE ? OR risk_description LIKE ?)")
        params.extend([like] * 5)
    params.append(max(1, min(1000, int(limit or 500))))
    rows = conn.execute(
        f"SELECT * FROM task_findings WHERE {' AND '.join(clauses)} "
        "ORDER BY updated_at DESC, id DESC LIMIT ?", params
    ).fetchall()
    items = [_row(r) for r in rows]
    marks = verification_for(conn, [str(i["id"]) for i in items if i])
    for item in items:
        if item is not None:
            item["verification"] = marks.get(
                str(item["id"]), {"status": "none"})
    return items


def _infer_run_context(conn: sqlite3.Connection, task_id: str,
                       role: str) -> tuple[str | None, str | None, str | None]:
    row = conn.execute(
        "SELECT id, workflow_id, step_id FROM runs WHERE task_id=? AND role_slug=? "
        "ORDER BY started_at DESC LIMIT 1", (task_id, role)
    ).fetchone()
    if row is None:
        return None, None, None
    return row["workflow_id"], row["step_id"], row["id"]


def _finding_evidence(conn: sqlite3.Connection, task_id: str, *,
                      run_id: str | None, step_id: str | None,
                      evidence, autofill_evidence: bool) -> list[dict] | None:
    """Validate explicit refs or derive candidates through the H1 seam.

    Returns ``None`` when the caller did not ask to touch evidence, so an edit
    preserves the existing attachment unchanged.
    """
    from . import evidence as evidence_service

    if evidence is not None:
        resolved = evidence_service.resolve(
            conn, evidence, task_id=task_id, run_id=run_id)
        return resolved.as_entries()
    if autofill_evidence:
        candidates = evidence_service.autofill(
            conn, task_id=task_id, step_id=step_id, run_id=run_id)
        resolved = evidence_service.resolve_best_effort(
            conn, candidates, task_id=task_id, run_id=run_id)
        return resolved.as_entries()
    return None


def create_finding(conn: sqlite3.Connection, task_id: str, role: str,
                   payload: dict, *, workflow_id: str | None = None,
                   step_id: str | None = None, run_id: str | None = None,
                   slice_id: str | None = None, cycle_id: str | None = None,
                   loop_item_id: str | None = None,
                   evidence=None, autofill_evidence: bool = False) -> dict:
    _enabled_task(conn, task_id)
    _require_reviewer(conn, task_id, role)
    _writable_board(conn, task_id, role)
    fields = _validate_partial(payload)
    if not fields.get("title"):
        raise FindingValidationError(["title"], ["问题标题不能为空"])
    ctx_wf, ctx_step, ctx_run = _infer_run_context(conn, task_id, role)
    wid = workflow_id or ctx_wf
    legacy_step = step_id or ctx_step
    canonical_slice = slice_id or legacy_step
    coords = _slice_coordinates(conn, wid, canonical_slice)
    _assert_reviewer_independent(
        conn, task_id, role, workflow_id=wid, slice_id=coords["slice_id"])
    resolved_evidence = _finding_evidence(
        conn, task_id, run_id=run_id or ctx_run, step_id=legacy_step,
        evidence=evidence, autofill_evidence=autofill_evidence)
    fid = new_id()
    now = now_iso()
    values = {
        "id": fid, "task_id": task_id, "author_role": role,
        "workflow_id": wid,
        "step_id": legacy_step,
        "slice_id": coords["slice_id"],
        "cycle_id": cycle_id or coords["cycle_id"],
        "loop_item_id": loop_item_id or coords["loop_item_id"],
        "run_id": run_id or ctx_run,
        "status": "draft", "version": 1,
        "created_at": now, "updated_at": now,
        "evidence_json": jdumps(resolved_evidence or []),
    }
    values.update({key: fields.get(key, 0 if key == "confidence" else "")
                   for key in FIELD_ORDER})
    cols = ", ".join(values)
    conn.execute(
        f"INSERT INTO task_findings ({cols}) VALUES ({','.join('?' for _ in values)})",
        tuple(values.values()),
    )
    _audit(conn, role, task_id, "finding.create", {"finding_id": fid, "title": fields["title"]})
    conn.commit()
    return get_finding(conn, fid)  # type: ignore[return-value]


def update_finding(conn: sqlite3.Connection, task_id: str, finding_id: str,
                   role: str, payload: dict, *,
                   evidence=None, autofill_evidence: bool = False) -> dict:
    _enabled_task(conn, task_id)
    _require_reviewer(conn, task_id, role, action="finding.edit")
    finding = get_finding(conn, finding_id, task_id)
    if finding is None:
        raise LookupError(finding_id)
    assigned = quality_reviews.publisher(conn, task_id, finding_id)
    if assigned and assigned != role:
        raise PermissionError("仅当前指定的提交人可以修改受审内容")
    _enforce(permissions.can(
        _permission_actor(conn, task_id, role), "finding.edit",
        _permission_target(dict(finding, author_role=assigned or finding["author_role"])), _permission_stage(conn, task_id)))
    _writable_board(conn, task_id, role)
    fields = _validate_partial(payload)
    # Execution coordinates are not finding form fields; accept them as an
    # explicit patch. ``step_id`` also backfills ``slice_id`` for legacy clients.
    for key in ("slice_id", "cycle_id", "loop_item_id"):
        if key in payload:
            fields[key] = payload[key]
    if "step_id" in payload and "slice_id" not in payload:
        fields["slice_id"] = payload["step_id"]
    resolved_evidence = _finding_evidence(
        conn, task_id, run_id=finding.get("run_id"),
        step_id=finding.get("step_id"), evidence=evidence,
        autofill_evidence=autofill_evidence)
    if resolved_evidence is not None:
        fields["evidence_json"] = jdumps(resolved_evidence)
    if not fields:
        return finding
    _assert_reviewer_independent(
        conn, task_id, role, workflow_id=finding.get("workflow_id"),
        slice_id=fields.get("slice_id") or finding.get("slice_id"))
    if all(value == (jdumps(finding["evidence"]) if key == "evidence_json" else finding.get(key))
           for key, value in fields.items()):
        return finding
    with conn:
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        if assigned != quality_reviews.publisher(conn, task_id, finding_id):
            raise ConflictError("提交责任已变更，请刷新")
        if assigned and finding["status"] == "submitted":
            fields["status"] = "changes_requested"
        sets = ", ".join(f"{key}=?" for key in fields)
        cur = conn.execute(
            f"UPDATE task_findings SET {sets}, version=version+1, updated_at=? "
            "WHERE id=? AND task_id=? AND version=?",
            (*fields.values(), now_iso(), finding_id, task_id, finding["version"]))
        if cur.rowcount != 1:
            raise ConflictError("问题已变化，请刷新后再修改")
        if assigned:
            quality_reviews.invalidate(conn, task_id, finding_id, role,
                                       "问题内容已修改，请核实新版本", action="edit")
        _audit(conn, role, task_id, "finding.update",
               {"finding_id": finding_id, "fields": sorted(fields)})
    return get_finding(conn, finding_id, task_id)


def submit_finding(conn: sqlite3.Connection, task_id: str, finding_id: str,
                   role: str) -> dict:
    return _submit(conn, task_id, finding_id, role, retry=False)


def resubmit_finding(conn: sqlite3.Connection, task_id: str, finding_id: str,
                     role: str) -> dict:
    return _submit(conn, task_id, finding_id, role, retry=True)


def _submit(conn, task_id, finding_id, role, *, retry):
    with conn:
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        _enabled_task(conn, task_id)
        finding = get_finding(conn, finding_id, task_id)
        if finding is None:
            raise LookupError(finding_id)
        rework = retry or finding["status"] == "changes_requested"
        action = "finding.resubmit" if rework else "finding.submit"
        _require_reviewer(conn, task_id, role, action=action)
        assigned = quality_reviews.publisher(conn, task_id, finding_id)
        _enforce(permissions.can(
            _permission_actor(conn, task_id, role), action,
            _permission_target(dict(finding, author_role=assigned or finding["author_role"])),
            _permission_stage(conn, task_id)))
        if retry and finding["status"] == "submitted":
            return finding
        _assert_reviewer_independent(
            conn, task_id, role, workflow_id=finding.get("workflow_id"),
            slice_id=finding.get("slice_id"))
        _validate_submit(finding)
        _writable_board(conn, task_id, role)
        quality_reviews.require_resolved(conn, task_id, finding, role)
        now = now_iso()
        cur = conn.execute(
            "UPDATE task_findings SET status='submitted', submitted_at=?, version=version+1, "
            "decided_by=NULL, decided_at=NULL, decision_note=NULL, updated_at=? "
            "WHERE id=? AND task_id=? AND version=?",
            (now, now, finding_id, task_id, finding["version"]))
        if cur.rowcount != 1:
            raise ConflictError("问题已变化，请刷新后再提交")
        _audit(conn, role, task_id, action,
               {"finding_id": finding_id, "severity": finding["severity"],
                "version": finding["version"] + 1})
    verb = "已重新提交" if rework else "提交"
    _comment(conn, task_id, role,
             f"问题板：{verb} finding「{finding['title']}」（{SEVERITIES.get(finding['severity'], finding['severity'])}）。")
    return get_finding(conn, finding_id, task_id)


def delete_finding(conn: sqlite3.Connection, task_id: str, finding_id: str,
                   by: str = "human") -> bool:
    _enabled_task(conn, task_id)
    finding = get_finding(conn, finding_id, task_id)
    if finding is None:
        raise LookupError(finding_id)
    _enforce(permissions.can(
        _permission_actor(conn, task_id, by), "finding.delete",
        _permission_target(finding), _permission_stage(conn, task_id)))
    if quality_reviews.publisher(conn, task_id, finding_id):
        raise ConflictError("已关联复核记录，请保留问题并通过退回或撤回来处置")
    # 交付件只解绑、不删除：删除 finding 后它们回到任务交付件页。
    try:
        conn.execute(
            "UPDATE task_deliverables SET finding_id=NULL, updated_at=? "
            "WHERE task_id=? AND finding_id=?", (now_iso(), task_id, finding_id))
    except sqlite3.OperationalError:
        pass
    conn.execute("DELETE FROM task_findings WHERE id=?", (finding_id,))
    _audit(conn, by, task_id, "finding.delete",
           {"finding_id": finding_id, "title": finding["title"]})
    _close_board_wait_if_cleared(conn, task_id, by=by, now=now_iso())
    conn.commit()
    return True


def _close_board_wait_if_cleared(conn: sqlite3.Connection, task_id: str, *,
                                  by: str | None = None,
                                  note: str = "finding_board_decided",
                                  now: str | None = None) -> bool:
    """Close the board wait card once the Wait Catalog no longer derives it."""
    from . import human_todo_sources, wait_catalog

    if wait_catalog.entries_for_source(
            conn, "finding_board", task_ids=[task_id]):
        return False
    return bool(human_todo_sources.close_open(
        conn, object_type="finding_board", object_id=task_id,
        actions=("confirm_board",), by=by or "human", note=note, now=now))


def _decide(conn: sqlite3.Connection, task_id: str, finding_id: str,
            decided_by: str, status: str, note: str | None) -> dict:
    action = ("finding.confirm" if status == "confirmed"
              else "finding.false_positive")
    _require_human(conn, task_id, decided_by, action)
    _enabled_task(conn, task_id)
    finding = get_finding(conn, finding_id, task_id)
    if finding is None:
        raise LookupError(finding_id)
    _enforce(permissions.can(
        _permission_actor(conn, task_id, decided_by), action,
        _permission_target(finding), _permission_stage(conn, task_id)))
    now = now_iso()
    if status == "confirmed":
        quality_reviews.require_resolved(conn, task_id, finding)
    label = "确认真实问题" if status == "confirmed" else "标记误报"
    changed = conn.execute(
        "UPDATE task_findings SET status=?, decided_by=?, decided_at=?, decision_note=?, "
        "version=version+1, updated_at=? WHERE id=? AND version=? AND status='submitted'",
        (status, decided_by, now, (note or "").strip() or None, now, finding_id, finding["version"]),
    )
    if not changed.rowcount:
        conn.rollback()
        raise ConflictError("内容已更新，请重新核对后再裁定")
    _audit(conn, decided_by, task_id, f"finding.{status}",
           {"finding_id": finding_id, "note": note})
    _close_board_wait_if_cleared(conn, task_id, by=decided_by, now=now)
    conn.commit()
    _comment(conn, task_id, decided_by,
             f"问题板：finding「{finding['title']}」{label}。"
             + (f" 说明：{note.strip()}" if note and note.strip() else ""))
    return get_finding(conn, finding_id, task_id)  # type: ignore[return-value]


def confirm_finding(conn: sqlite3.Connection, task_id: str, finding_id: str,
                    by: str, note: str | None = None) -> dict:
    return _decide(conn, task_id, finding_id, by, "confirmed", note)


def mark_false_positive(conn: sqlite3.Connection, task_id: str, finding_id: str,
                        by: str, note: str | None = None) -> dict:
    return _decide(conn, task_id, finding_id, by, "false_positive", note)


def withdraw_finding(conn: sqlite3.Connection, task_id: str, finding_id: str,
                     role: str, note: str | None = None) -> dict:
    """Author retracts a submitted finding before any human disposition.

    Terminal: withdrawn findings stay readable but are excluded from board
    totals, gating, S7 and final review. Repeating the call is a no-op.
    """
    _enabled_task(conn, task_id)
    finding = get_finding(conn, finding_id, task_id)
    if finding is None:
        raise LookupError(finding_id)
    assigned = quality_reviews.publisher(conn, task_id, finding_id)
    _enforce(permissions.can(
        _permission_actor(conn, task_id, role), "finding.withdraw",
        _permission_target(dict(finding, author_role=assigned or finding["author_role"])),
        _permission_stage(conn, task_id)))
    if finding["status"] == "withdrawn":
        return finding
    _writable_board(conn, task_id, role)
    now = now_iso()
    conn.execute(
        "UPDATE task_findings SET status='withdrawn', version=version+1, "
        "updated_at=? WHERE id=?", (now, finding_id))
    _audit(conn, role, task_id, "finding.withdraw",
           {"finding_id": finding_id, "note": note})
    _close_board_wait_if_cleared(conn, task_id, by=role, now=now)
    conn.commit()
    _comment(conn, task_id, role,
             f"问题板：finding「{finding['title']}」已由提交人撤回。"
             + (f" 说明：{note.strip()}" if note and note.strip() else ""))
    return get_finding(conn, finding_id, task_id)  # type: ignore[return-value]


def _apply_rework(conn: sqlite3.Connection, task_id: str, finding_id: str,
                  by: str, note: str | None, *, action: str) -> dict:
    """Commit one rework transition and its one version-bound outbox request."""
    from . import finding_delivery, tasks as tasks_service

    contest = action == "finding.contest"
    reason = (note or "").strip()
    with conn:
        # Serialize retries before reading the disposition and recipient.
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        task = _enabled_task(conn, task_id)
        if contest:
            _require_reviewer(conn, task_id, by, action=action)
        else:
            _require_human(conn, task_id, by, action)
        if task["status"] in ("done", "closed"):
            raise ConflictError(
                "task is terminal; reopen it before requesting finding changes")
        finding = get_finding(conn, finding_id, task_id)
        if finding is None:
            raise LookupError(finding_id)
        if (finding["status"] == "changes_requested"
                and finding.get("decided_by") == by):
            if finding.get("decision_note") == reason:
                return finding
            raise ConflictError("已有待处理的退回意见，请核对原意见后再操作")
        _enforce(permissions.can(
            _permission_actor(conn, task_id, by), action,
            _permission_target(finding), _permission_stage(conn, task_id)))
        if contest and quality_reviews.publisher(conn, task_id, finding_id) == by:
            raise ConflictError("提交人不能质疑自己提交的问题")
        if not reason:
            raise FindingValidationError(
                [], ["提出异议必须填写说明" if contest else "要求重新评估必须填写说明"])
        now = now_iso()
        conn.execute(
            "UPDATE task_findings SET status='changes_requested', decided_by=?, decided_at=?, "
            "decision_note=?, version=version+1, updated_at=? WHERE id=? AND task_id=?",
            (by, now, reason, now, finding_id, task_id))
        conn.execute(
            "UPDATE task_finding_boards SET status='in_progress', completed_at=NULL, "
            "reopened_by=?, reopened_at=?, updated_at=? WHERE task_id=?",
            (by, now, now, task_id))
        tasks_service.transition_task(
            conn, task_id, "in_progress", from_statuses=("in_review",), now=now)
        _audit(conn, by, task_id, action,
               {"finding_id": finding_id, "note": reason})
        _close_board_wait_if_cleared(conn, task_id, by=by, now=now)
        if not quality_reviews.invalidate(conn, task_id, finding_id, by, reason):
            finding_delivery.enqueue(
                conn, task_id, by, finding["author_role"],
                f"问题板 {finding_id}「{finding['title']}」已退回。{reason}\n"
                "请核对本次意见，按职责补充材料并重提该条目。"
                "工作流运行中不要完成整板。",
                finding_id=finding_id, version=finding["version"] + 1)
    return get_finding(conn, finding_id, task_id)  # type: ignore[return-value]


def request_changes(conn: sqlite3.Connection, task_id: str, finding_id: str,
                    by: str, note: str | None) -> dict:
    return _apply_rework(conn, task_id, finding_id, by, note,
                         action="finding.request_changes")


def contest_finding(conn: sqlite3.Connection, task_id: str, finding_id: str,
                    role: str, note: str | None) -> dict:
    return _apply_rework(conn, task_id, finding_id, role, note,
                         action="finding.contest")


def reopen_board(conn: sqlite3.Connection, task_id: str, by: str,
                 note: str | None) -> dict:
    _enabled_task(conn, task_id)
    task = _task(conn, task_id)
    if task["status"] in ("done", "closed"):
        raise ConflictError("task is terminal; reopen it before reopening the issue board")
    board = ensure_board(conn, task_id)
    if board["status"] == "in_progress":
        return board
    now = now_iso()
    conn.execute(
        "UPDATE task_finding_boards SET status='in_progress', completed_at=NULL, "
        "reopened_by=?, reopened_at=?, summary=COALESCE(summary, ?), updated_at=? "
        "WHERE task_id=?",
        (by, now, (note or "").strip() or None, now, task_id),
    )
    from . import tasks as tasks_service
    tasks_service.transition_task(
        conn, task_id, "in_progress",
        from_statuses=("in_review",), now=now)
    _audit(conn, by, task_id, "finding_board.reopen", {"note": note})
    _close_board_wait_if_cleared(conn, task_id, by=by, now=now)
    conn.commit()
    for role in reviewer_roles(conn, task_id):
        tasks_service.mention(
            conn, task_id, "human", role,
            f"问题板已退回重评：{(note or '').strip() or '请复核 findings'}。")
    return ensure_board(conn, task_id)


def complete_board(conn: sqlite3.Connection, task_id: str, role: str,
                   summary: str) -> dict:
    """Complete the issue board; reviewer flow unchanged, safe human fallback.

    A bound reviewer completes the board with a summary (submitted findings may
    still await human decisions). A human may complete only when no reviewer is
    bound and every finding is already decided (no draft/submitted/
    changes_requested) — otherwise the reviewer remains responsible.
    """
    _enabled_task(conn, task_id)
    _enforce(permissions.can(
        _permission_actor(conn, task_id, role), "finding_board.complete",
        permissions.Target(type="finding_board",
                           state=board_status(conn, task_id)),
        _permission_stage(conn, task_id)))
    summary = str(summary or "").strip()
    if not summary:
        raise FindingValidationError(["summary"], ["问题板完成说明不能为空"])
    if len(summary) > 4000:
        raise FindingValidationError([], ["问题板完成说明超过 4000 字符"])
    board = ensure_board(conn, task_id)
    reviewers = reviewer_roles(conn, task_id)
    human_actor = str(role or "").strip() in ("", "human")
    # Authorization is checked before the idempotent completed-board return so
    # a human cannot bypass reviewer binding on an already-completed board.
    if human_actor and reviewers:
        raise PermissionError(
            "only task reviewers can complete the issue board while "
            "reviewers are bound")
    if quality_reviews.pending(conn, task_id, linked_only=True):
        raise ConflictError("仍有问题等待核实，请查看决策与复核")
    if board["status"] == "completed":
        return board
    if human_actor:
        pending_all = conn.execute(
            "SELECT COUNT(*) AS n FROM task_findings WHERE task_id=? "
            "AND status IN ('draft','submitted','changes_requested')",
            (task_id,)).fetchone()["n"]
        if pending_all:
            raise ConflictError(
                f"{pending_all} finding(s) are still draft/submitted/"
                "changes_requested; decide all findings before a human "
                "completes the issue board")
    running = conn.execute(
        "SELECT id FROM workflows WHERE task_id=? AND status='running' "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (task_id,)
    ).fetchone()
    if running is not None:
        raise ConflictError(
            "workflow is still running; keep recording findings and complete the issue "
            "board only after all slices/steps finish")
    pending = conn.execute(
        "SELECT COUNT(*) AS n FROM task_findings WHERE task_id=? "
        "AND status IN ('draft','changes_requested')", (task_id,)
    ).fetchone()["n"]
    if pending:
        raise ConflictError(
            f"{pending} finding(s) still draft/changes_requested; finish editing before completing the board")
    now = now_iso()
    conn.execute(
        "UPDATE task_finding_boards SET status='completed', summary=?, completed_by=?, "
        "completed_at=?, reopened_by=NULL, reopened_at=NULL, updated_at=? WHERE task_id=?",
        (summary, role, now, now, task_id),
    )
    _audit(conn, role, task_id, "finding_board.complete",
           {"summary": summary, "by_human": human_actor,
            "reviewers": reviewers})
    _close_board_wait_if_cleared(conn, task_id, by=role, now=now)
    conn.commit()
    _comment(conn, task_id, role,
             f"问题板已由人工完成：{summary}" if human_actor
             else f"问题板已完成：{summary}")
    from . import workflow as workflow_service
    workflow_service.finalize_task_review_if_ready(conn, task_id)
    return ensure_board(conn, task_id)


def board_summary(conn: sqlite3.Connection, task_id: str) -> dict:
    """Board/finding summary for the board view and final-review hand-off.

    H6/5B: every non-withdrawn finding is shown/aggregated, but only gating
    pending findings block final review. Additive fields expose what the
    frontend needs: gating counts, empty/auto-pass, human completion and
    ``review_ready``.
    """
    task = _enabled_task(conn, task_id)
    board = _board_row(conn, task_id)
    if board is None:
        board = ensure_board(conn, task_id)
        conn.commit()
    progress = _board_progress(conn, task_id, board=board)
    counts = progress["counts"]
    severity = {s: 0 for s in SEVERITIES}
    for r in conn.execute(
        "SELECT severity, COUNT(*) AS n FROM task_findings WHERE task_id=? "
        "AND status NOT IN ('false_positive','withdrawn') GROUP BY severity",
        (task_id,),
    ).fetchall():
        if r["severity"] in severity:
            severity[r["severity"]] = int(r["n"])
    # ``withdrawn`` is historical only: keep it in ``counts`` for display but
    # exclude it from the active board total and every gating predicate.
    total = progress["total"]
    pending = progress["pending"]
    # ``can_complete`` is the deprecated legacy alias of the BoardFacts-owned
    # ``human_can_complete`` predicate; it must never disagree with it.
    can_complete = bool(progress["human_can_complete"])
    all_decided = total == 0 or (
        counts["confirmed"] + counts["false_positive"] == total)
    gating = gating_blockers(conn, task_id)
    reviewers = progress["reviewers"]
    return {
        "task_id": task_id,
        "task_status": task["status"],
        "board": board,
        "reviewers": reviewers,
        # v1.8x canonical set view; ``reviewers`` stays legacy.
        "board_reviewer_roles": list(reviewers),
        "counts": counts,
        "severity_counts": severity,
        "total": total,
        "all_total": total,
        "pending": pending,
        "gating_pending": gating["pending_count"],
        "pending_gating": gating["pending_count"],
        "gating_pending_by_status": dict(gating["pending"]),
        "gating_pending_ids": list(gating["finding_ids"]),
        "can_complete": can_complete,
        "all_decided": all_decided,
        "empty": progress["empty"],
        "has_reviewers": progress["has_reviewers"],
        "auto_passed": progress["auto_passed"],
        "human_can_complete": progress["human_can_complete"],
        "review_ready": not task_review_blockers(
            conn, task_id, require_decided=True),
        "final_summary": str(board.get("summary") or ""),
    }


def task_review_blockers(conn: sqlite3.Connection, task_id: str, *,
                         require_decided: bool) -> list[dict]:
    """Structured board/finding blockers for task readiness (read-only probe).

    ``require_decided=False`` is the "enter review" hand-off: a completed board
    is enough, submitted findings may still await a human decision.
    ``require_decided=True`` is final review/acceptance: only gating findings
    must be decided; non-gating low/info findings never block. Disabled boards
    never block.

    v1.87.7 auto-pass: an enabled board with 0 active findings (withdrawn
    excluded) and no bound reviewer passes in both phases without an explicit
    reviewer completion or human confirmation card. Missing board rows are
    treated as an empty/in-progress board and never deadlock.

    Returns ``{code, message, evidence}`` dicts (possibly empty). The prose is
    the stable contract for task readiness callers.
    """
    task = conn.execute(
        "SELECT issue_board_enabled FROM tasks WHERE id=?", (task_id,)
    ).fetchone()
    if task is None or not task["issue_board_enabled"]:
        return []
    progress = _board_progress(conn, task_id)
    if progress["auto_passed"]:
        return []
    if progress["board_status"] != "completed":
        has_reviewers = progress["has_reviewers"]
        message = (
            "issue board is not completed; finish all findings and mark the "
            "board complete before approving the task"
            if has_reviewers else
            "issue board is not completed; no reviewer is bound, so a human "
            "can complete it after all findings are decided")
        return [{
            "code": "issue_board_not_completed",
            "message": message,
            "evidence": {
                "task_id": task_id,
                "board_status": progress["board_status"],
                "has_reviewers": has_reviewers,
                "human_can_complete": progress["human_can_complete"],
                "empty": progress["empty"],
            },
        }]
    if not require_decided:
        return []
    # H6/5B: only gating findings block final review. Non-gating low/info
    # findings may be batch/board-confirmed later without delaying the
    # critical path.
    gating = gating_blockers(conn, task_id)
    pending = gating["pending"]
    if not pending:
        return []
    detail = "、".join(f"{k}={v}" for k, v in sorted(pending.items()))
    return [{
        "code": "findings_not_decided",
        "message": (
            f"issue board still has unconfirmed findings ({detail}); "
            "confirm or mark them false-positive before approving the task"),
        "evidence": {
            "task_id": task_id,
            "pending": pending,
            "pending_count": gating["pending_count"],
            "finding_ids": gating["finding_ids"],
        },
    }]


# --- H6 batch confirmation ------------------------------------------------


def _batch_filters(*, finding_ids, severity, risk_type, board) -> dict:
    return {
        "finding_ids": list(finding_ids) if finding_ids is not None else None,
        "severity": severity,
        "risk_type": risk_type,
        "board": bool(board),
    }


def _batch_rows(conn: sqlite3.Connection, task_id: str, *,
                finding_ids: list[str] | None, severity: str | None,
                risk_type: str | None, board: bool) -> list[sqlite3.Row]:
    if finding_ids is not None:
        requested = list(dict.fromkeys(
            str(fid) for fid in finding_ids if str(fid).strip()))
        if not requested:
            return []
        found: dict[str, sqlite3.Row] = {}
        for chunk in _chunks(requested):
            marks = ",".join("?" for _ in chunk)
            for row in conn.execute(
                    "SELECT * FROM task_findings WHERE task_id=? "
                    f"AND id IN ({marks})", (task_id, *chunk)).fetchall():
                found[str(row["id"])] = row
        missing = [fid for fid in requested if fid not in found]
        if missing:
            raise LookupError(missing[0])
        return [found[fid] for fid in requested]

    clauses = ["task_id=?", "status='submitted'"]
    params: list = [task_id]
    # Board scope covers every still-submitted finding; explicit severity/risk
    # filters narrow a batch selection instead.
    if not board:
        if severity:
            clauses.append("severity=?")
            params.append(str(severity))
        if risk_type:
            clauses.append("risk_type=?")
            params.append(str(risk_type))
    return conn.execute(
        f"SELECT * FROM task_findings WHERE {' AND '.join(clauses)} "
        "ORDER BY updated_at DESC, id DESC", params).fetchall()


def _classify_batch(conn: sqlite3.Connection, task_id: str, rows,
                    ) -> tuple[list[dict], list[str], list[dict]]:
    linked = _core_linked_finding_ids(conn, [task_id])
    eligible: list[dict] = []
    gating: list[str] = []
    skipped: list[dict] = []
    for row in rows:
        item = _row(row)
        if item is None:
            continue
        fid = str(item["id"])
        item["core_linked"] = fid in linked
        item["gating"] = gates_task(item)
        status = str(item.get("status") or "")
        if status == "withdrawn":
            skipped.append({"finding_id": fid, "reason": "withdrawn"})
        elif status in ("confirmed", "false_positive"):
            skipped.append({"finding_id": fid, "reason": "already_decided"})
        elif status != "submitted":
            skipped.append({"finding_id": fid, "reason": f"status:{status}"})
        elif item["gating"]:
            gating.append(fid)
            skipped.append({"finding_id": fid, "reason": "gating"})
        else:
            eligible.append(item)
    return eligible, gating, skipped


def _batch_sample(items: list[dict]) -> list[dict]:
    return [{
        "finding_id": str(item["id"]),
        "title": str(item.get("title") or ""),
        "severity": str(item.get("severity") or ""),
        "risk_type": str(item.get("risk_type") or ""),
    } for item in items[:BATCH_SAMPLE_LIMIT]]


def _batch_payload(conn: sqlite3.Connection, task_id: str, *,
                   finding_ids, severity, risk_type, board: bool) -> dict:
    rows = _batch_rows(
        conn, task_id, finding_ids=finding_ids, severity=severity,
        risk_type=risk_type, board=board)
    eligible, gating, skipped = _classify_batch(conn, task_id, rows)
    if finding_ids is None:
        # Filter/board scope always reports every gating submitted finding so
        # the human sees what still needs an individual decision, even when the
        # filter itself selected only low/info rows.
        gating = [str(item["id"]) for item in gating_pending(
            conn, task_id, statuses=("submitted",))]
    return {
        "eligible": eligible,
        "gating_skipped": gating,
        "skipped": skipped,
        "filters": _batch_filters(
            finding_ids=finding_ids, severity=severity,
            risk_type=risk_type, board=board),
        "scope": "board" if board and finding_ids is None else "selection",
    }


def _preview_id(task_id: str, scope: str, filters: dict,
                eligible_ids: list[str]) -> str:
    """Stable proof of the exact batch the human reviewed."""
    canonical = json.dumps({
        "task_id": str(task_id),
        "scope": scope,
        "filters": filters,
        "finding_ids": sorted(str(fid) for fid in eligible_ids),
        "count": len(eligible_ids),
    }, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return "preview_" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


def batch_preview(conn: sqlite3.Connection, task_id: str, *,
                  finding_ids: list[str] | None = None,
                  severity: str | None = None,
                  risk_type: str | None = None,
                  board: bool = False,
                  sample_limit: int = BATCH_SAMPLE_LIMIT) -> dict:
    """Preview a batch confirmation without changing any finding."""
    _enabled_task(conn, task_id)
    payload = _batch_payload(
        conn, task_id, finding_ids=finding_ids, severity=severity,
        risk_type=risk_type, board=board)
    eligible = payload["eligible"]
    eligible_ids = [str(item["id"]) for item in eligible]
    return {
        "task_id": task_id,
        "mode": "preview",
        "scope": payload["scope"],
        "batch_id": None,
        "preview_id": _preview_id(
            task_id, payload["scope"], payload["filters"],
            [f"{item['id']}:{item['version']}" for item in eligible]),
        "count": len(eligible),
        "confirmed": 0,
        "finding_ids": eligible_ids,
        "gating_skipped": payload["gating_skipped"],
        "skipped": payload["skipped"],
        "sample": _batch_sample(eligible[:max(1, int(sample_limit or 1))]),
        "filters": payload["filters"],
    }


def batch_confirm(conn: sqlite3.Connection, task_id: str, by: str, *,
                  finding_ids: list[str] | None = None,
                  severity: str | None = None,
                  risk_type: str | None = None,
                  board: bool = False,
                  note: str | None = None,
                  preview_id: str | None = None) -> dict:
    """Confirm every eligible non-gating finding in one audited batch.

    Gating findings must be confirmed individually. With explicit IDs a gating
    selection is rejected; with filters/board scope gating findings are reported
    as ``gating_skipped`` and left untouched. The caller must prove it confirmed
    the preview the human saw: ``preview_id`` is recomputed from the current
    scope/filters/eligible set and a missing or stale proof is a 409. Idempotent:
    a retry that resolves nothing writes no second audit row.
    """
    _require_human(conn, task_id, by, "finding.confirm")
    _enabled_task(conn, task_id)
    explicit = finding_ids is not None
    payload = _batch_payload(
        conn, task_id, finding_ids=finding_ids, severity=severity,
        risk_type=risk_type, board=board)
    expected_preview = _preview_id(
        task_id, payload["scope"], payload["filters"],
        [f"{item['id']}:{item['version']}" for item in payload["eligible"]])
    if not preview_id:
        raise ConflictError(
            "preview_required: preview the batch before confirming it")
    if str(preview_id) != expected_preview:
        raise ConflictError(
            "preview_stale: findings changed since the preview; preview again")
    gating = payload["gating_skipped"]
    if explicit and gating:
        raise ConflictError(
            "gating findings require individual confirmation: "
            + ", ".join(gating))
    eligible = payload["eligible"]
    resolved: list[str] = []
    batch_id: str | None = None
    now = now_iso()
    if eligible:
        for item in eligible:
            quality_reviews.require_resolved(conn, task_id, item)
        batch_id = f"batch_{new_id()}"
        for item in eligible:
            fid = str(item["id"])
            cur = conn.execute(
                "UPDATE task_findings SET status='confirmed', decided_by=?, "
                "decided_at=?, decision_note=?, version=version+1, updated_at=? "
                "WHERE id=? AND task_id=? AND status='submitted' AND version=?",
                (by, now, (note or "").strip() or None, now, fid, task_id, item["version"]))
            if not cur.rowcount:
                conn.rollback()
                raise ConflictError("preview_stale: refresh the batch before confirming")
            resolved.append(fid)
        if resolved:
            _audit(conn, by, task_id, "finding.batch_confirm", {
                "batch_id": batch_id,
                "finding_ids": resolved,
                "count": len(resolved),
                "scope": payload["scope"],
                "filters": payload["filters"],
                "note": (note or "").strip() or None,
            })
            _close_board_wait_if_cleared(conn, task_id, by=by, now=now)
            conn.commit()
            _comment(
                conn, task_id, by,
                f"问题板：批量确认 {len(resolved)} 条非阻塞 finding。"
                + (f" 说明：{note.strip()}" if note and note.strip() else ""))
        else:
            batch_id = None
    return {
        "task_id": task_id,
        "mode": "confirm",
        "scope": payload["scope"],
        "batch_id": batch_id,
        "preview_id": expected_preview,
        "count": len(resolved),
        "confirmed": len(resolved),
        "finding_ids": resolved,
        "gating_skipped": gating,
        "skipped": payload["skipped"],
        "sample": _batch_sample(eligible),
        "filters": payload["filters"],
    }


def _implementer_roles(conn: sqlite3.Connection,
                       task_id: str) -> set[str]:
    """Roles that actually implement the task; board reviewers must differ.

    Workflow verify/decision stages and roles used as verifiers are excluded.
    The historical claim assignee is treated as an implementer when present.
    """
    from . import roles as roles_service

    task = conn.execute(
        "SELECT assignee FROM tasks WHERE id=?", (task_id,)).fetchone()
    implementers = {
        str(task["assignee"])
    } if task is not None and task["assignee"] else set()
    wf = conn.execute(
        "SELECT id FROM workflows WHERE task_id=? ORDER BY "
        "CASE WHEN status='running' THEN 0 ELSE 1 END, created_at DESC, rowid DESC "
        "LIMIT 1", (task_id,)).fetchone()
    if wf is None:
        return implementers - roles_service.RESERVED_SLUGS
    try:
        rows = conn.execute(
            "SELECT role_slug, stage, kind, reviewer, title FROM workflow_steps "
            "WHERE workflow_id=? AND COALESCE(role_slug,'')<>''",
            (wf["id"],)).fetchall()
    except sqlite3.Error:
        return implementers - roles_service.RESERVED_SLUGS
    from .workflow_definition._shared import _DECIDE_HINTS, _VERIFY_HINTS
    verifier_roles = {str(row["reviewer"]) for row in rows if row["reviewer"]}
    for row in rows:
        role = str(row["role_slug"] or "")
        if not role or role in roles_service.RESERVED_SLUGS:
            continue
        if str(row["kind"] or "task") == "decision":
            continue
        stage = str(row["stage"] or "")
        if stage in ("verify", "verify2", "decide"):
            continue
        # v1.7x flat steps have no stage; use the same title/role hints as the
        # planner to keep review steps out of the implementer set.
        text = f"{role} {row['title'] or ''}".lower()
        if any(hint in text for hint in (*_VERIFY_HINTS, *_DECIDE_HINTS)):
            continue
        if role in verifier_roles:
            # Same Role appears as verifier elsewhere: not purely an implementer.
            continue
        implementers.add(role)
    return implementers - roles_service.RESERVED_SLUGS


def _assert_reviewer_independent(conn: sqlite3.Connection, task_id: str,
                                 role: str, workflow_id: str | None = None,
                                 slice_id: str | None = None) -> None:
    if role in _implementer_roles(conn, task_id):
        raise ConflictError(
            f"reviewer {role} is an implementer of this task; board reviewers "
            "must be independent from the implementer")
    if workflow_id and slice_id:
        try:
            row = conn.execute(
                "SELECT role_slug FROM workflow_slices WHERE workflow_id=? "
                "AND slice_id=?", (workflow_id, slice_id)).fetchone()
        except sqlite3.Error:
            row = None
        if row is not None and str(row["role_slug"] or "") == role:
            raise ConflictError(
                f"reviewer {role} implemented slice {slice_id}; a finding "
                "author cannot review their own implementation")


def _validated_reviewer_roles(conn: sqlite3.Connection, task_id: str,
                              roles: list[str]) -> list[str]:
    """校验 reviewer 角色（存在/启用/非 onboarding，且被运行中 workflow 覆盖）。"""
    from . import roles as roles_service
    from . import workflow as workflow_service
    clean = list(dict.fromkeys(str(r).strip() for r in roles if str(r).strip()))
    if not clean:
        raise FindingValidationError(["roles"], ["至少指定一个 reviewer 角色"])
    for slug in clean:
        if slug in roles_service.RESERVED_SLUGS:
            raise ConflictError(
                f"{slug} is a natural person/system actor, not a review role")
        role = roles_service.get(conn, slug)
        if role is None:
            raise ConflictError(f"role {slug} does not exist")
        if not role.get("enabled", True):
            raise ConflictError(f"role {slug} is disabled")
        if roles_service.is_onboarding(conn, slug):
            raise ConflictError(f"role {slug} is the onboarding assistant and cannot review tasks")
    implementers = _implementer_roles(conn, task_id)
    overlapping = [slug for slug in clean if slug in implementers]
    if overlapping:
        raise ConflictError(
            "board reviewer(s) must be independent from the implementer: "
            + ", ".join(overlapping))
    running = conn.execute(
        "SELECT id FROM workflows WHERE task_id=? AND status='running' "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (task_id,)
    ).fetchone()
    if running is not None:
        wf = workflow_service.get_workflow(conn, running["id"])
        definition = (wf or {}).get("definition") or {}
        allowed = workflow_service._workflow_roles(definition)
        allowed.update(str(s["role_slug"]) for s in (wf or {}).get("steps") or []
                       if s.get("role_slug"))
        missing = [r for r in clean if r not in allowed]
        if missing:
            raise ConflictError(
                "running workflow must cover reviewer(s): " + ", ".join(missing)
                + "; revise/replan the workflow first")
    return clean


def _write_reviewers(conn: sqlite3.Connection, task_id: str, clean: list[str],
                     *, by: str, source: str, commit: bool = True) -> None:
    from . import tasks as tasks_service
    # add_assignees 内部会 commit；调用方若需要与其它写入同事务，可传 commit=False，
    # 把最后的 reviewers/flag 变更留到调用方统一提交。
    tasks_service.add_assignees(conn, task_id, clean)
    now = now_iso()
    for slug in clean:
        conn.execute(
            "INSERT OR IGNORE INTO task_reviewers (task_id, role_slug, source, added_at) "
            "VALUES (?,?,?,?)", (task_id, slug, source, now))
    _audit(conn, by, task_id, "finding_board.reviewers_add",
           {"roles": clean, "source": source})
    if commit:
        conn.commit()


def add_reviewers(conn: sqlite3.Connection, task_id: str, roles: list[str],
                  *, by: str = "human", source: str = "human") -> dict:
    _enabled_task(conn, task_id)
    clean = _validated_reviewer_roles(conn, task_id, roles)
    _write_reviewers(conn, task_id, clean, by=by, source=source)
    return board_summary(conn, task_id)


def remove_reviewer(conn: sqlite3.Connection, task_id: str, role: str,
                    *, by: str = "human") -> dict:
    _enabled_task(conn, task_id)
    roles = reviewer_roles(conn, task_id)
    if role not in roles:
        raise LookupError(role)
    if len(roles) <= 1:
        raise ConflictError("cannot remove the last reviewer while the issue board is enabled")
    conn.execute("DELETE FROM task_reviewers WHERE task_id=? AND role_slug=?",
                 (task_id, role))
    _audit(conn, by, task_id, "finding_board.reviewers_remove", {"role": role})
    conn.commit()
    return board_summary(conn, task_id)


def _audit(conn: sqlite3.Connection, role: str | None, task_id: str,
           action: str, payload: dict | None = None) -> None:
    from . import tasks as tasks_service
    tasks_service._audit(conn, role, task_id, action, payload or {})


def _comment(conn: sqlite3.Connection, task_id: str, role: str, body: str) -> None:
    from . import tasks as tasks_service
    tasks_service.comment(conn, task_id, role, body)
