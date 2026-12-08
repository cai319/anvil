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
- task: board completed + workflow done -> in_review；review approve 要求所有 finding
  已 confirmed/false_positive。
"""
from __future__ import annotations

import sqlite3

from .. import config
from ..status_vocab import FINDING_STATUSES
from ..util import ConflictError, jdumps, jloads, new_id, now_iso
from . import permissions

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
    _enforce(permissions.can(
        _permission_actor(conn, task_id, role), "finding.edit",
        _permission_target(finding), _permission_stage(conn, task_id)))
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
    sets = ", ".join(f"{key}=?" for key in fields)
    conn.execute(
        f"UPDATE task_findings SET {sets}, version=version+1, updated_at=? WHERE id=?",
        (*fields.values(), now_iso(), finding_id),
    )
    _audit(conn, role, task_id, "finding.update",
           {"finding_id": finding_id, "fields": sorted(fields)})
    conn.commit()
    return get_finding(conn, finding_id, task_id)  # type: ignore[return-value]


def submit_finding(conn: sqlite3.Connection, task_id: str, finding_id: str,
                   role: str) -> dict:
    _enabled_task(conn, task_id)
    _require_reviewer(conn, task_id, role, action="finding.submit")
    finding = get_finding(conn, finding_id, task_id)
    if finding is None:
        raise LookupError(finding_id)
    _enforce(permissions.can(
        _permission_actor(conn, task_id, role), "finding.submit",
        _permission_target(finding), _permission_stage(conn, task_id)))
    _writable_board(conn, task_id, role)
    _assert_reviewer_independent(
        conn, task_id, role, workflow_id=finding.get("workflow_id"),
        slice_id=finding.get("slice_id"))
    _validate_submit(finding)
    now = now_iso()
    conn.execute(
        "UPDATE task_findings SET status='submitted', submitted_at=?, version=version+1, "
        "decided_by=NULL, decided_at=NULL, decision_note=NULL, updated_at=? WHERE id=?",
        (now, now, finding_id),
    )
    _audit(conn, role, task_id, "finding.submit",
           {"finding_id": finding_id, "severity": finding["severity"]})
    conn.commit()
    _comment(conn, task_id, role,
             f"问题板：提交 finding「{finding['title']}」（{SEVERITIES.get(finding['severity'], finding['severity'])}）。")
    return get_finding(conn, finding_id, task_id)  # type: ignore[return-value]


def delete_finding(conn: sqlite3.Connection, task_id: str, finding_id: str,
                   by: str = "human") -> bool:
    _enabled_task(conn, task_id)
    finding = get_finding(conn, finding_id, task_id)
    if finding is None:
        raise LookupError(finding_id)
    _enforce(permissions.can(
        _permission_actor(conn, task_id, by), "finding.delete",
        _permission_target(finding), _permission_stage(conn, task_id)))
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
    conn.commit()
    return True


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
    label = "确认真实问题" if status == "confirmed" else "标记误报"
    conn.execute(
        "UPDATE task_findings SET status=?, decided_by=?, decided_at=?, decision_note=?, "
        "version=version+1, updated_at=? WHERE id=?",
        (status, decided_by, now, (note or "").strip() or None, now, finding_id),
    )
    _audit(conn, decided_by, task_id, f"finding.{status}",
           {"finding_id": finding_id, "note": note})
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
    _enforce(permissions.can(
        _permission_actor(conn, task_id, role), "finding.withdraw",
        _permission_target(finding), _permission_stage(conn, task_id)))
    if finding["status"] == "withdrawn":
        return finding
    _writable_board(conn, task_id, role)
    now = now_iso()
    conn.execute(
        "UPDATE task_findings SET status='withdrawn', version=version+1, "
        "updated_at=? WHERE id=?", (now, finding_id))
    _audit(conn, role, task_id, "finding.withdraw",
           {"finding_id": finding_id, "note": note})
    conn.commit()
    _comment(conn, task_id, role,
             f"问题板：finding「{finding['title']}」已由作者撤回。"
             + (f" 说明：{note.strip()}" if note and note.strip() else ""))
    return get_finding(conn, finding_id, task_id)  # type: ignore[return-value]


def _apply_rework(conn: sqlite3.Connection, task_id: str, finding: dict,
                  by: str | None, note: str, *, action: str,
                  message: str) -> dict:
    """Shared compound side effects for human request_changes and role contest.

    Finding state, board reopen, task fall-back to in_progress, audit and the
    author wake mention live here so both entry points stay identical.
    """
    task = _task(conn, task_id)
    if task is None:
        raise LookupError(task_id)
    if task["status"] in ("done", "closed"):
        raise ConflictError(
            "task is terminal; reopen it before requesting finding changes")
    finding_id = str(finding["id"])
    now = now_iso()
    conn.execute(
        "UPDATE task_findings SET status='changes_requested', decided_by=?, decided_at=?, "
        "decision_note=?, version=version+1, updated_at=? WHERE id=?",
        (by, now, note.strip(), now, finding_id),
    )
    conn.execute(
        "UPDATE task_finding_boards SET status='in_progress', completed_at=NULL, "
        "reopened_by=?, reopened_at=?, updated_at=? WHERE task_id=?",
        (by, now, now, task_id),
    )
    from . import tasks as tasks_service
    tasks_service.transition_task(
        conn, task_id, "in_progress",
        from_statuses=("in_review",), now=now)
    _audit(conn, by, task_id, action,
           {"finding_id": finding_id, "note": note})
    conn.commit()
    tasks_service.mention(
        conn, task_id, by or "human", str(finding["author_role"]), message)
    return get_finding(conn, finding_id, task_id)  # type: ignore[return-value]


def request_changes(conn: sqlite3.Connection, task_id: str, finding_id: str,
                    by: str, note: str | None) -> dict:
    _require_human(conn, task_id, by, "finding.request_changes")
    if not str(note or "").strip():
        raise FindingValidationError([], ["要求重新评估必须填写说明"])
    _enabled_task(conn, task_id)
    finding = get_finding(conn, finding_id, task_id)
    if finding is None:
        raise LookupError(finding_id)
    _enforce(permissions.can(
        _permission_actor(conn, task_id, by), "finding.request_changes",
        _permission_target(finding), _permission_stage(conn, task_id)))
    return _apply_rework(
        conn, task_id, finding, by, note.strip(),
        action="finding.request_changes",
        message=(
            f"问题板 finding「{finding['title']}」需要重新评估：{note.strip()}。"
            "请与其他相关角色复核后更新 finding 并重新提交。"))


def contest_finding(conn: sqlite3.Connection, task_id: str, finding_id: str,
                    role: str, note: str | None) -> dict:
    """A reviewer contests another reviewer's submitted finding (role-to-role)."""
    _enabled_task(conn, task_id)
    _require_reviewer(conn, task_id, role, action="finding.contest")
    finding = get_finding(conn, finding_id, task_id)
    if finding is None:
        raise LookupError(finding_id)
    _enforce(permissions.can(
        _permission_actor(conn, task_id, role), "finding.contest",
        _permission_target(finding), _permission_stage(conn, task_id)))
    if finding["status"] == "changes_requested" and finding.get("decided_by") == role:
        return finding  # idempotent retry by the same contesting reviewer
    if not str(note or "").strip():
        raise FindingValidationError([], ["提出异议必须填写说明"])
    return _apply_rework(
        conn, task_id, finding, role, note.strip(),
        action="finding.contest",
        message=(
            f"问题板 finding「{finding['title']}」被 {role} 提出异议：{note.strip()}。"
            "请作者复核并更新 finding 后重新提交。"))


def resubmit_finding(conn: sqlite3.Connection, task_id: str, finding_id: str,
                     role: str) -> dict:
    """Author returns a changes_requested finding to submitted."""
    _enabled_task(conn, task_id)
    _require_reviewer(conn, task_id, role, action="finding.resubmit")
    finding = get_finding(conn, finding_id, task_id)
    if finding is None:
        raise LookupError(finding_id)
    _enforce(permissions.can(
        _permission_actor(conn, task_id, role), "finding.resubmit",
        _permission_target(finding), _permission_stage(conn, task_id)))
    if finding["status"] == "submitted":
        return finding  # idempotent retry
    _writable_board(conn, task_id, role)
    _assert_reviewer_independent(
        conn, task_id, role, workflow_id=finding.get("workflow_id"),
        slice_id=finding.get("slice_id"))
    _validate_submit(finding)
    now = now_iso()
    conn.execute(
        "UPDATE task_findings SET status='submitted', submitted_at=?, "
        "version=version+1, decided_by=NULL, decided_at=NULL, decision_note=NULL, "
        "updated_at=? WHERE id=?", (now, now, finding_id))
    _audit(conn, role, task_id, "finding.resubmit",
           {"finding_id": finding_id, "severity": finding["severity"]})
    conn.commit()
    _comment(conn, task_id, role,
             f"问题板：finding「{finding['title']}」已重新提交。")
    return get_finding(conn, finding_id, task_id)  # type: ignore[return-value]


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
    conn.commit()
    for role in reviewer_roles(conn, task_id):
        tasks_service.mention(
            conn, task_id, "human", role,
            f"问题板已退回重评：{(note or '').strip() or '请复核 findings'}。")
    return ensure_board(conn, task_id)


def _only_acceptance_step_open(conn: sqlite3.Connection, workflow_id: str) -> bool:
    """#291：验收步骤是唯一未完成步骤时，允许先收口问题板。

    ``complete_board`` 原本禁止 workflow 仍在 running 时收口，避免后续 slice
    继续写 finding。验收步骤（accepts_task）必须先完成问题板才能被人工批准，
    因此对“只剩验收步骤”的 workflow 放开；开关关闭时保持旧行为。
    """
    if not getattr(config, "ACCEPTANCE_STEP_ENABLED", False):
        return False
    from .workflow_common import definition_accepts_task_ids
    row = conn.execute(
        "SELECT definition_json FROM workflows WHERE id=?", (workflow_id,)
    ).fetchone()
    if row is None:
        return False
    accepts = definition_accepts_task_ids(
        jloads(row["definition_json"] or "{}", {}))
    if not accepts:
        return False
    open_steps = conn.execute(
        "SELECT step_id FROM workflow_steps WHERE workflow_id=? "
        "AND status NOT IN ('approved','skipped')", (workflow_id,)).fetchall()
    return bool(open_steps) and all(
        str(step["step_id"]) in accepts for step in open_steps)


def complete_board(conn: sqlite3.Connection, task_id: str, role: str,
                   summary: str) -> dict:
    _enabled_task(conn, task_id)
    _require_reviewer(conn, task_id, role, action="finding_board.complete")
    summary = str(summary or "").strip()
    if not summary:
        raise FindingValidationError(["summary"], ["问题板完成说明不能为空"])
    if len(summary) > 4000:
        raise FindingValidationError([], ["问题板完成说明超过 4000 字符"])
    board = ensure_board(conn, task_id)
    if board["status"] == "completed":
        return board
    running = conn.execute(
        "SELECT id FROM workflows WHERE task_id=? AND status='running' "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (task_id,)
    ).fetchone()
    if running is not None and not _only_acceptance_step_open(conn, running["id"]):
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
           {"summary": summary})
    conn.commit()
    _comment(conn, task_id, role, f"问题板已完成：{summary}")
    from . import workflow as workflow_service
    workflow_service.finalize_task_review_if_ready(conn, task_id)
    return ensure_board(conn, task_id)


def board_summary(conn: sqlite3.Connection, task_id: str) -> dict:
    task = _enabled_task(conn, task_id)
    board = _board_row(conn, task_id)
    if board is None:
        board = ensure_board(conn, task_id)
        conn.commit()
    counts = {status: 0 for status in STATUSES}
    for r in conn.execute(
        "SELECT status, COUNT(*) AS n FROM task_findings WHERE task_id=? GROUP BY status",
        (task_id,),
    ).fetchall():
        counts[r["status"]] = int(r["n"])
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
    total = sum(n for status, n in counts.items() if status != "withdrawn")
    pending = counts["submitted"] + counts["changes_requested"] + counts["draft"]
    can_complete = (board["status"] == "in_progress"
                    and counts["draft"] == 0 and counts["changes_requested"] == 0)
    all_decided = total == 0 or (
        counts["confirmed"] + counts["false_positive"] == total)
    reviewers = reviewer_roles(conn, task_id)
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
        "pending": pending,
        "can_complete": can_complete,
        "all_decided": all_decided,
    }


def task_review_blockers(conn: sqlite3.Connection, task_id: str, *,
                         require_decided: bool) -> list[dict]:
    """Structured board/finding blockers for task readiness (read-only probe).

    ``require_decided=False`` is the "enter review" hand-off: a completed board
    is enough, submitted findings may still await a human decision.
    ``require_decided=True`` is final review/acceptance: every finding must be
    confirmed or marked false-positive. Disabled boards never block.

    Returns ``{code, message, evidence}`` dicts (possibly empty). The prose is
    the stable contract for task readiness callers.
    """
    task = conn.execute(
        "SELECT issue_board_enabled FROM tasks WHERE id=?", (task_id,)
    ).fetchone()
    if task is None or not task["issue_board_enabled"]:
        return []
    board = _board_row(conn, task_id)
    board_status = str(board["status"]) if board is not None else None
    if board_status != "completed":
        return [{
            "code": "issue_board_not_completed",
            "message": (
                "issue board is not completed; finish all findings and mark the "
                "board complete before approving the task"),
            "evidence": {"task_id": task_id, "board_status": board_status},
        }]
    if not require_decided:
        return []
    rows = conn.execute(
        "SELECT status, COUNT(*) AS n FROM task_findings WHERE task_id=? "
        "AND status NOT IN ('confirmed','false_positive','withdrawn') "
        "GROUP BY status", (task_id,),
    ).fetchall()
    pending = {r["status"]: int(r["n"]) for r in rows}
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
            "pending_count": sum(pending.values()),
        },
    }]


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


# 后启用问题板时交给 planner（Cindy）选择 reviewer 的硬约束。创建任务流程里
# Cindy 本来就在规划阶段选 reviewer；后启用沿用同一行为，只是这次只做这一步。
# 该标记用于让 run 图在 submit 后自动结单，不进入人工评审（它没有 workflow 草案）。
LATE_BOARD_MARKER = "[anvil:late-board]"
LATE_BOARD_REVIEWER_CONSTRAINT = """\
本任务由 human 在任务档案中后启用问题板。现在只做一件事：为本任务选择问题板审查角色（reviewer）并落库。

- 从任务现有参与角色与系统角色中挑选审核、审计、安全、测试类角色；不要新建角色，不要提交角色建议。
- **审查者必须独立于实现者，也必须独立于发现问题/提交 finding 的角色**；不能选负责实现或发现问题的人。
- 若任务已有 running workflow，reviewer 必须已被该 workflow 的步骤/角色覆盖；没有完全合适的角色时，选择最接近的现有审核角色，并在给 human 的说明里标注风险，不要静默留空。
- 如果现有角色里没有任何独立于实现者/发现问题者的可用审查角色，**不要强行绑定冲突角色**；用 `anvil task mention $ANVIL_TASK_ID --to human --need-reply "缺少独立审查角色：…；建议补充…"` 说明缺口并结束，等待 human 补充角色。
- 找到合适角色后执行 `anvil task reviewers $ANVIL_TASK_ID --assignees <slug>[,<slug>]` 落库，然后 `anvil task mention $ANVIL_TASK_ID --to human "已为问题板选择审查角色：…；理由：…"` 并结束。
- 不要创建或修订 workflow 草案，不要 claim/start 任何步骤，不要实现任务。
"""


def enable_board(conn: sqlite3.Connection, task_id: str,
                 *, by: str = "human") -> bool:
    """后启用问题板：只打开 board，reviewer 由 planner 选择。

    允许非归档任务（含 workflow 运行中、in_review、done）。不再由 human
    指定 reviewer；调用方在同一事务中启动 planner run，失败时 rollback，
    不会留下“已启用但没人负责选 reviewer”的状态。返回本次是否新启用。
    """
    task = conn.execute(
        "SELECT id, issue_board_enabled, archived_at FROM tasks WHERE id=?",
        (task_id,),
    ).fetchone()
    if task is None:
        raise LookupError(task_id)
    if task["archived_at"]:
        raise ConflictError("archived task cannot enable the issue board")
    if task["issue_board_enabled"]:
        return False
    from .tasks.transition import update_task_fields
    update_task_fields(
        conn, task_id,
        fields={"issue_board_enabled": 1, "plan_first": 1}, now=now_iso())
    _audit(conn, by, task_id, "finding_board.enable",
           {"roles": [], "reviewer_source": "planner"})
    return True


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
