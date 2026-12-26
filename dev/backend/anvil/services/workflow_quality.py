"""Human-reviewed task decisions attached to a workflow draft.

Only the approved snapshot can create assignments. A scheduled review belongs
to one execution and never dispatches work before its materials exist.
"""
from __future__ import annotations

from hashlib import sha256

from ..util import ConflictError, jdumps, jloads, new_id
from . import quality_reviews as reviews

PLAN = "quality_review_plan"


def revision(draft):
    return sha256(jdumps([draft[k] for k in ("id", "goal", "tree_json")]).encode()).hexdigest()


def prepare_approval(drafts, plan, expected):
    if plan is None and expected is None and not any(
            d["kind"] == "workflow" and (d["tree"] or {}).get(PLAN) for d in drafts):
        return
    if len(drafts) != 1 or drafts[0]["kind"] != "workflow":
        raise ConflictError("请逐一评审含决策与复核安排的工作流草案")
    draft = drafts[0]
    if plan is None or not expected:
        raise ConflictError("请打开工作流提案，核对决策与复核安排后一起批准")
    if revision(draft) != expected:
        raise ConflictError("工作流提案已更新，请重新核对决策与复核安排")
    draft["tree"] = {**draft["tree"], PLAN: plan}


def validate(conn, definition):
    if PLAN not in definition:
        return
    from .workflow_definition.participants import definition_roles
    plan = definition[PLAN]
    if not isinstance(plan, list):
        raise ConflictError(f"{PLAN} 必须是数组")
    if not plan:
        return
    roles = definition_roles(definition)
    enabled = {r[0] for r in conn.execute(
        "SELECT slug FROM roles WHERE enabled=1 AND slug IN (SELECT value FROM json_each(?))",
        (jdumps(sorted(roles)),))}
    enabled.add(reviews.HUMAN)
    seen = set()
    for index, entry in enumerate(plan):
        ref = f"{PLAN}[{index}]"
        if not isinstance(entry, dict) or set(entry) - {
                "title", "scope", "mode", "owner_role", "peer_roles", "trigger", "recommendation"}:
            raise ConflictError(f"{ref} 字段无效，只能安排职责，不可预填结论、签名或权限")
        for key, limit in (("title", 180), ("scope", 2000)):
            value = entry.get(key)
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise ConflictError(f"{ref}.{key} 不能为空且最多 {limit} 字")
        suggestion = entry.get("recommendation", "")
        if not isinstance(suggestion, str) or len(suggestion) > 1000:
            raise ConflictError(f"{ref}.recommendation 请输入 1000 字以内的建议")
        key = entry["title"].strip(), entry["scope"].strip()
        if key in seen:
            raise ConflictError(f"{ref} 重复安排同一事项，请合并")
        seen.add(key)
        mode = entry.get("mode")
        if mode not in ("delegated", "specialist", "independent"):
            raise ConflictError(f"{ref}.mode 请选择 delegated、specialist 或 independent")
        if entry.get("trigger", "approval") not in ("approval", "completion"):
            raise ConflictError(f"{ref}.trigger 请选择 approval 或 completion")
        peers = entry.get("peer_roles", [])
        if not isinstance(peers, list) or (peers and mode != "independent"):
            raise ConflictError(f"{ref}.peer_roles 仅独立复核可列出候选人")
        owner = entry.get("owner_role")
        for role in [owner, *peers]:
            if not isinstance(role, str) or role not in enabled:
                raise ConflictError(f"{ref} 请使用已启用的工作流角色标识或 human，当前值 {role}")
        if owner in peers or len(set(peers)) != len(peers):
            raise ConflictError(f"{ref}.peer_roles 复核人不能是分析人，也不能重复")


def approve(conn, tid, wid, draft, definition):
    """Inside the workflow creation transaction, after participant sync."""
    plan = definition.get(PLAN, [])
    if plan != draft["tree"].get(PLAN, []):
        raise ConflictError("工作流编译改变了复核安排，请重新核对草案")
    original = jloads(draft["tree_json"], {}).get(PLAN, [])
    if original != plan:
        from .tasks._common import _audit
        _audit(conn, reviews.HUMAN, tid, "quality_review.plan_edited",
               {"draft_id": draft["id"], "workflow_id": wid, "original": original, "approved": plan})
    if not plan:
        return
    roles = {reviews.HUMAN, *reviews._roles(conn, tid)}
    for entry in plan:
        deferred = entry.get("trigger") == "completion"
        owner = entry["owner_role"]
        item = dict(entry, id=new_id(), version=0, task_id=tid,
                    created_by=(draft["created_by"] or "human").removeprefix("agent:") if original else "human",
                    peer_roles=entry.get("peer_roles", []), publisher_role=None, finding_id=None,
                    status="scheduled" if deferred else "pending", assignee=None if deferred else owner)
        reviews._validate(conn, item, roles)
        note = f"随工作流提案 {draft['id']} 批准，" + ("工作流完成后处理" if deferred else "立即处理")
        if suggestion := entry.get("recommendation", "").strip():
            note += f"。提案建议（待核实） {suggestion}"
        reviews._save(conn, item, reviews.HUMAN, "authorize", note)
        conn.execute("INSERT INTO workflow_quality_reviews(workflow_id,review_id) VALUES(?,?)",
                     (wid, item["id"]))


def finish(conn, wid, *, terminated=False):
    rows = conn.execute(
        "SELECT q.* FROM workflow_quality_reviews w JOIN quality_reviews q ON q.id=w.review_id "
        "WHERE w.workflow_id=? AND q.status NOT IN ('resolved','cancelled')", (wid,)).fetchall()
    for row in rows:
        item = reviews._decode(row)
        if terminated:
            item.update(status="cancelled", assignee=None)
            reviews._save(conn, item, "system", "cancel", "原执行已终止，取消其未结安排")
        elif item["status"] == "scheduled":
            item.update(status="pending", assignee=item["owner_role"])
            reviews._save(conn, item, "system", "activate", "工作流已完成，请核对本次交付")
