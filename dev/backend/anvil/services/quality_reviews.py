"""Task decisions. Authority, factual opinion and independent review are distinct.

An agent may propose an assignment but cannot grant itself authority. Mutations
and directed deliveries share the caller's transaction. No role gains board
write access by contributing to a decision.
"""
from __future__ import annotations

import sqlite3

from ..util import ConflictError, jdumps, jloads, new_id, now_iso
from .tasks.roster import roster_roles

HUMAN = "human"
_ACTIVE = "status NOT IN ('cancelled','proposed')"


def _linked(conn, tid, fid):
    return conn.execute(
        "SELECT * FROM quality_reviews WHERE task_id=? AND finding_id=? AND " + _ACTIVE,
        (tid, fid)).fetchone()


def publisher(conn, task_id, finding_id):
    row = _linked(conn, task_id, finding_id)
    return row["publisher_role"] if row else None


def delivery_current(conn, task_id, review_id, target, version):
    row = conn.execute(
        "SELECT 1 FROM quality_reviews WHERE task_id=? AND id=? AND version=? AND assignee=? "
        "AND status IN ('pending','reviewing')", (task_id, review_id, version, target)).fetchone()
    if row and target not in _roles(conn, task_id):
        raise PermissionError("处理人已离开任务或停用，请改派")
    return bool(row)


def invalidate(conn, task_id, finding_id, actor, note, *, action="reopen"):
    """Restart the assigned analysis, even for a dispute about unchanged content."""
    row = _linked(conn, task_id, finding_id)
    if not row:
        return False
    item = _decode(row)
    item.update(status="pending", assignee=item["owner_role"])
    _save(conn, item, actor, action, note)
    return True


def _roles(conn, tid):
    roster = roster_roles(conn, tid)
    if not roster:
        return []
    enabled = {r[0] for r in conn.execute(
        "SELECT slug FROM roles WHERE enabled=1 AND slug IN (%s)" % ",".join("?" * len(roster)), roster)}
    return [r for r in roster if r in enabled and r not in ("human", "system")]


def _task(conn, tid, write=False):
    row = conn.execute("SELECT status,planner,archived_at FROM tasks WHERE id=?", (tid,)).fetchone()
    if not row:
        raise LookupError(tid)
    if write and (row["status"] in ("done", "closed") or row["archived_at"]):
        raise ConflictError("已结束的任务不能修改决策，请先重开任务")
    return row


def _decode(row):
    return {**dict(row), "peer_roles": jloads(row["peer_roles"], [])}


def _finding(conn, item):
    if not item.get("finding_id"):
        return None
    row = conn.execute("SELECT * FROM task_findings WHERE task_id=? AND id=?",
                       (item["task_id"], item["finding_id"])).fetchone()
    if not row:
        raise ConflictError("找不到本任务中的关联问题")
    return dict(row)


def _check_publisher(conn, item, finding):
    from . import findings
    tid, role = item["task_id"], item["publisher_role"]
    if not findings.is_reviewer(conn, tid, role) or role not in _roles(conn, tid):
        raise ConflictError("提交人必须是当前任务中已启用的看板评审人")
    findings._assert_reviewer_independent(
        conn, tid, role, workflow_id=finding.get("workflow_id"), slice_id=finding.get("slice_id"))


def _excluded(conn, item):
    excluded = {item["owner_role"], item.get("publisher_role")}
    finding = _finding(conn, item)
    if finding:
        excluded.add(finding["author_role"])
    # Reassigning authorship must not erase a previous contributor.
    excluded.update(r[0] for r in conn.execute(
        "SELECT DISTINCT actor FROM quality_review_history WHERE review_id=? "
        "AND action IN ('respond','edit')", (item["id"],)))
    return excluded


def _validate(conn, item, roles):
    mode = item["mode"]
    if mode not in {"delegated", "independent", "specialist"}:
        raise ValueError("处理方式无效")
    if mode != "independent" and item["peer_roles"]:
        raise ValueError("仅独立复核可指定复核人")
    if item["owner_role"] not in roles:
        raise ConflictError("负责人必须在任务的有效角色名单内")
    if item.get("finding_id"):
        if mode == "delegated":
            raise ConflictError("管理决定不能替代问题的专业判断")
        finding = _finding(conn, item)
        if finding["status"] not in ("draft", "changes_requested"):
            raise ConflictError("请先退回已提交的问题，再登记复核要求")
        item["publisher_role"] = item.get("publisher_role") or finding["author_role"]
        _check_publisher(conn, item, finding)
        if _linked(conn, item["task_id"], item["finding_id"]):
            raise ConflictError("该问题已有处理记录，请在原记录中处理")
    elif item.get("publisher_role"):
        raise ValueError("只有关联问题需要指定提交人")
    if item["peer_roles"]:
        excluded = _excluded(conn, item)
        if any(p in excluded or p not in roles for p in item["peer_roles"]):
            raise ConflictError("复核人必须在任务名单内，且不能兼任本项的判断人、问题创建人或提交人")


def _actions(item, actor, roles, terminal=False):
    if terminal or item["status"] == "cancelled":
        return []
    status = item["status"]
    allowed = []
    if actor == HUMAN:
        if status == "proposed":
            return ["authorize", "cancel"]
        if status in ("unassigned", "reviewing", "pending"):
            allowed.append("assign")
        if item["finding_id"]:
            allowed.extend(["transfer", "withdraw"])
        elif status != "resolved":
            allowed.append("cancel")
        if status == "resolved":
            allowed.append("reopen")
    if actor in roles and actor == item["assignee"]:
        if status == "pending":
            allowed.append("respond")
        if status == "reviewing":
            allowed.extend(["endorse", "return"])
    return allowed


def _view(conn, item, actor, roles, terminal=False, history=None):
    if history is None:
        history = [dict(r) for r in conn.execute(
            "SELECT actor,action,note,at,assigned_to FROM quality_review_history "
            "WHERE review_id=? ORDER BY version", (item["id"],))]
    actions = _actions(item, actor, roles, terminal)
    if item["finding_id"] and item["status"] == "resolved":
        status = (item["finding_status"] if "finding_status" in item else _finding(conn, item)["status"])
        if status not in ("draft", "changes_requested"):
            actions = []
    return {**item, "history": history, "actions": actions}


def list_reviews(conn, tid, actor):
    task = _task(conn, tid)
    roles = _roles(conn, tid)
    history = {}
    for r in conn.execute(
            "SELECT h.review_id,h.actor,h.action,h.note,h.at,h.assigned_to "
            "FROM quality_review_history h JOIN quality_reviews q ON q.id=h.review_id "
            "WHERE q.task_id=? ORDER BY h.review_id,h.version", (tid,)):
        history.setdefault(r["review_id"], []).append(dict(r))
    terminal = bool(task["archived_at"]) or task["status"] in ("done", "closed")
    eligible = {HUMAN, *roles}
    items = [_view(conn, _decode(row), actor, eligible, terminal, history=history.get(row["id"], []))
             for row in conn.execute(
                 "SELECT q.*,f.status AS finding_status FROM quality_reviews q "
                 "LEFT JOIN task_findings f ON f.task_id=q.task_id AND f.id=q.finding_id "
                 "WHERE q.task_id=? ORDER BY q.updated_at DESC", (tid,))]
    return {"roles": roles, "items": items}


def _notify(conn, item, actor):
    from . import finding_delivery, human_todos
    target, tid, rid = item["assignee"], item["task_id"], item["id"]
    key = ("quality_review", rid, "handle")
    if item["status"] == "scheduled":
        return
    if target == HUMAN or item["status"] == "unassigned":
        human_todos.upsert(
            conn, *key, "l2_request", source="quality_review", task_id=tid,
            blocking=False, title="决策与复核 · " + item["title"], reopen=True,
            context={"sender": actor, "detail": item["scope"], "review_id": rid, "status": item["status"]},
            expected_action="在任务的决策与复核页处理或指派角色")
        return
    human_todos.resolve_key(conn, *key, by=actor)
    if target:
        finding_delivery.enqueue(
            conn, tid, actor, target,
            f"请查看任务决策与复核 {rid}（第 {item['version']} 版）。"
            f"运行 anvil quality list --task {tid} --json 核对原始要求与依据，"
            "仅用允许的动作 anvil quality act 记录本人意见。材料不明时先请求澄清，不能代签。",
            review_id=rid, version=item["version"])
    elif item["status"] == "resolved" and item["finding_id"]:
        finding = _finding(conn, item)
        if finding["status"] in ("draft", "changes_requested"):
            finding_delivery.enqueue(
                conn, tid, actor, item["publisher_role"],
                f"问题 {finding['id']} 的已指派判断已完成。请核对当前内容和依据后提交。",
                version=finding["version"], finding_id=finding["id"])


def _save(conn, item, actor, action, note):
    from .tasks._common import _audit
    old = item["version"]
    item.update(version=old + 1, updated_at=now_iso())
    params = {**item, "peer_roles": jdumps(item["peer_roles"]), "old": old}
    if old:
        result = conn.execute(
            "UPDATE quality_reviews SET status=:status,owner_role=:owner_role,peer_roles=:peer_roles,"
            "publisher_role=:publisher_role,assignee=:assignee,version=:version,updated_at=:updated_at "
            "WHERE id=:id AND task_id=:task_id AND version=:old", params)
        if not result.rowcount:
            raise ConflictError("记录已改变，请刷新后重试")
    else:
        conn.execute(
            "INSERT INTO quality_reviews(id,task_id,title,scope,mode,owner_role,peer_roles,"
            "created_by,finding_id,publisher_role,status,assignee,version,updated_at) "
            "VALUES(:id,:task_id,:title,:scope,:mode,:owner_role,:peer_roles,:created_by,"
            ":finding_id,:publisher_role,:status,:assignee,:version,:updated_at)", params)
    snapshot = _finding(conn, item) if item["finding_id"] and action != "cancel" else None
    conn.execute(
        "INSERT INTO quality_review_history(review_id,version,actor,action,note,at,assigned_to,snapshot) "
        "VALUES(?,?,?,?,?,?,?,?)", (item["id"], item["version"], actor, action, note,
                                   item["updated_at"], item["assignee"], jdumps(snapshot) if snapshot else None))
    _audit(conn, actor, item["task_id"], "quality_review." + action,
           {"review_id": item["id"], "version": item["version"], "assignee": item["assignee"],
            "publisher": item["publisher_role"], "finding_id": item["finding_id"]})
    _notify(conn, item, actor)


def create(conn, tid, actor, payload):
    with conn:
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        task = _task(conn, tid, True)
        roles = [HUMAN, *_roles(conn, tid)]
        if actor not in roles and actor != task["planner"]:
            raise PermissionError("仅任务成员可以提议")
        item = dict(payload, id=new_id(), task_id=tid, created_by=actor, version=0,
                    status="pending" if actor == HUMAN else "proposed",
                    assignee=payload["owner_role"] if actor == HUMAN else HUMAN)
        item.setdefault("publisher_role", None)
        item.setdefault("finding_id", None)
        item["peer_roles"] = list(dict.fromkeys(item.get("peer_roles") or []))
        prior = conn.execute(
            "SELECT * FROM quality_reviews WHERE task_id=:task_id AND created_by=:created_by "
            "AND title=:title AND scope=:scope AND mode=:mode AND owner_role=:owner_role "
            "AND finding_id IS :finding_id AND status NOT IN ('cancelled','resolved') "
            "AND peer_roles=:peer_roles AND (:publisher_role IS NULL OR publisher_role=:publisher_role)",
            {**item, "peer_roles": jdumps(item["peer_roles"])}).fetchone()
        if prior:
            return _view(conn, _decode(prior), actor, roles)
        _validate(conn, item, roles)
        _save(conn, item, actor, "create", item["scope"])
        return _view(conn, item, actor, roles)


def act(conn, tid, rid, actor, action, version, note, role=None):
    with conn:
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        _task(conn, tid, True)
        row = conn.execute("SELECT * FROM quality_reviews WHERE task_id=? AND id=?", (tid, rid)).fetchone()
        if not row:
            raise LookupError(rid)
        item = _decode(row)
        if version != item["version"]:
            raise ConflictError("意见或指派已更新，请查看最新版本")
        roles = [HUMAN, *_roles(conn, tid)]
        if action not in _actions(item, actor, roles):
            raise PermissionError("当前身份或状态不允许该操作")
        if not note.strip():
            raise ValueError("请填写决定、依据或退回理由")
        if action in ("assign", "transfer") and role not in roles:
            raise ConflictError("请选择有效的任务角色")
        if action == "authorize":
            _validate(conn, item, roles)
            item.update(status="pending", assignee=item["owner_role"])
        elif action == "cancel":
            item.update(status="cancelled", assignee=None)
        elif action == "withdraw":
            # Retire both together. Cancelling only the review would let an
            # unsigned draft through the ordinary submission path.
            from . import findings
            changed = conn.execute(
                "UPDATE task_findings SET status='withdrawn', version=version+1, updated_at=? "
                "WHERE task_id=? AND id=? AND status IN ('draft','changes_requested')",
                (now_iso(), tid, item["finding_id"]))
            if not changed.rowcount:
                raise ConflictError("只能撤回草稿或已退回的问题，已提交的问题请从问题板处置")
            findings._audit(conn, actor, tid, "finding.withdraw",
                            {"finding_id": item["finding_id"], "review_id": rid, "note": note.strip()})
            findings._close_board_wait_if_cleared(conn, tid, by=actor, now=now_iso())
            item.update(status="cancelled", assignee=None)
        elif action == "transfer":
            finding = _finding(conn, item)
            if finding["status"] not in ("draft", "changes_requested"):
                raise ConflictError("已提交问题需先退回再改派")
            if item["status"] == "reviewing" and role == item["assignee"]:
                raise ConflictError("请先更换独立复核人")
            item["publisher_role"] = role
            _check_publisher(conn, item, finding)
            if item["status"] == "resolved" and item["mode"] == "independent":
                item.update(status="pending", assignee=item["owner_role"])
        elif action == "assign":
            if item["status"] == "pending":
                item.update(owner_role=role, assignee=role)
            else:
                if role in _excluded(conn, item):
                    raise ConflictError("不能复核本人参与编写的结论")
                item["peer_roles"] = [role] + [p for p in item["peer_roles"] if p != role]
                item.update(status="reviewing", assignee=role)
        elif action in ("return", "reopen"):
            finding = _finding(conn, item)
            if finding and finding["status"] not in ("draft", "changes_requested"):
                raise ConflictError("已提交的问题请从问题板退回")
            item.update(status="pending", assignee=item["owner_role"])
        elif action == "respond" and item["mode"] == "independent":
            excluded = _excluded(conn, item)
            chosen = next((r for r in item["peer_roles"] if r in roles and r not in excluded), None)
            # A contested conclusion must not bounce between two agents indefinitely.
            returns = conn.execute(
                "SELECT COUNT(*) FROM quality_review_history WHERE review_id=? AND action='return' "
                "AND version>COALESCE((SELECT MAX(version) FROM quality_review_history "
                "WHERE review_id=? AND action='assign'),0)", (rid, rid)).fetchone()[0]
            if returns >= 3:
                chosen = None
            item.update(status="reviewing" if chosen else "unassigned", assignee=chosen)
        else:
            if action == "endorse" and actor in _excluded(conn, item):
                raise ConflictError("复核资格已变更，请重新指派")
            item.update(status="resolved", assignee=None)
        _save(conn, item, actor, action, note.strip())
        result = _view(conn, item, actor, roles)
    if (item["status"] in ("resolved", "cancelled") and row["status"] != "proposed"
            and not pending(conn, tid)):
        _resume_closeout(conn, tid, actor)
    return result


def _resume_closeout(conn, tid, actor):
    """Try immediately. Scheduler finalization retries a busy lifecycle lock."""
    from .workflow_common import workflow_lifecycle_lock
    from .workflow_review import finalize_task_review_if_ready
    latest = conn.execute(
        "SELECT status FROM workflows WHERE task_id=? ORDER BY execution_no DESC, rowid DESC LIMIT 1",
        (tid,)).fetchone()
    if latest and latest["status"] == "done":
        with workflow_lifecycle_lock(conn, tid, required=False) as acquired:
            if acquired:
                finalize_task_review_if_ready(conn, tid, actor=actor)


def require_resolved(conn, tid, finding, actor=None):
    """Check the reviewed content, not the lifecycle version (submit also increments it)."""
    row = _linked(conn, tid, finding["id"])
    if not row:
        return
    if actor is not None:
        if actor != row["publisher_role"]:
            raise PermissionError("仅当前指定的提交人可以提交，请先改派")
        _check_publisher(conn, row, finding)
    if row["status"] != "resolved":
        raise ConflictError("该问题的判断尚未完成，请查看任务的决策与复核")
    signed = conn.execute(
        "SELECT snapshot FROM quality_review_history WHERE review_id=? AND version=?",
        (row["id"], row["version"])).fetchone()
    snapshot = jloads(signed["snapshot"], {}) if signed else {}
    current = _finding(conn, dict(row))
    lifecycle = {"status", "updated_at", "submitted_at", "version", "decision_note",
                 "decided_at", "decided_by", "external_source", "external_id", "external_submitted_at"}
    if any(snapshot.get(k) != v for k, v in current.items() if k not in lifecycle):
        raise ConflictError("复核依据已变化，请重新核实本版内容")


def pending(conn, tid, linked_only=False):
    """Proposals cannot block a task before a human grants authority."""
    clause = " AND finding_id IS NOT NULL" if linked_only else ""
    return conn.execute(
        "SELECT id,title,assignee FROM quality_reviews WHERE task_id=? "
        "AND status IN ('pending','reviewing','unassigned')" + clause +
        " ORDER BY updated_at LIMIT 1", (tid,)).fetchone()


def validate_plan_refs(conn, task_id, definition):
    """Only explicit, already settled inputs pin a plan. Future work is not a prerequisite."""
    if not isinstance(definition, dict) or "quality_review_refs" not in definition:
        return
    refs = definition["quality_review_refs"]
    if not isinstance(refs, list):
        raise ConflictError("quality_review_refs 必须是已决定事项的 id、version 对象列表")
    seen = set()
    for index, ref in enumerate(refs):
        where = f"quality_review_refs[{index}]"
        if (not isinstance(ref, dict) or set(ref) != {"id", "version"}
                or not isinstance(ref["id"], str) or not ref["id"].strip()
                or type(ref["version"]) is not int or ref["version"] < 1):
            raise ConflictError(f"{where} 需要事项 id 和正整数 version")
        if ref["id"] in seen:
            raise ConflictError(f"{where} 重复引用同一事项")
        seen.add(ref["id"])
    if not seen:
        return
    current = {row["id"]: row for row in conn.execute(
        "SELECT id,status,version FROM quality_reviews WHERE task_id=? "
        "AND id IN (SELECT value FROM json_each(?))", (task_id, jdumps(list(seen))))}
    for index, ref in enumerate(refs):
        item = current.get(ref["id"])
        where = f"quality_review_refs[{index}]"
        if not item:
            raise ConflictError(f"{where} 不是本任务的决策记录，请核对任务和编号")
        if item["status"] != "resolved":
            raise ConflictError(f"{where} 尚无有效结论。待办不能当作已确认的规划依据")
        if item["version"] != ref["version"]:
            raise ConflictError(
                f"{where} 引用 v{ref['version']}，最新为 v{item['version']}，请核对变化后更新草案")
