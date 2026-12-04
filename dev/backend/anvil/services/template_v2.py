"""Template v2: Meeple slots and Logical Steps (#214).

A v2 template is the logical layer only: no concrete Role, no cycle instance.
It compiles to a workflow definition by mapping each Meeple to a role slug; the
runtime cycle Split Plan is produced later by the loop producer.
"""
from __future__ import annotations

import re

from ..util import ConflictError

MEEPLE_RE = re.compile(r"^meeple_[a-z0-9_]+$")
STEP_KINDS = {"flat", "loop", "split_plan", "decision"}
LOGICAL_STEP_KINDS = {"task", "decision"}
LOOP_KINDS = {"delivery", "verification", "integration", "refactor"}
DECISION_AUTHORITIES = {"", "ai", "human", "joint"}
RISK_LEVELS = {"normal", "high", "critical"}
DECISION_OPTION_DECISIONS = {"approve", "reject", "escalate"}
REVIEWER_FIELDS = ("verifier_meeple", "reviewer_meeple")
LOOP_HEADER_DEAD_FIELDS = (
    "gate", "verifier_meeple", "reviewer_meeple", "on_reject", "max_rework",
    "decision_authority", "risk_level", "reversible", "decision_question",
    "decision_options", "escalate", "evidence_required",
)
FORBIDDEN_KEYS = {
    "role_slots", "role_slot", "role_slug", "role", "execute_role",
    "verify_role", "reviewer", "reviewer_role", "verifier_role", "verifier",
    "decision_role", "lead_role", "cycles", "cycle_key", "cycle_id",
}
# default_role is canonical on Meeple slots only; bound_role is legacy read-only.


def _issue(severity: str, code: str, message: str, *, node_id=None,
           slot_key=None) -> dict:
    return {
        "severity": severity, "code": code, "message": message,
        "node_id": node_id, "slot_key": slot_key,
    }


def _text_list(value, *, field: str, issues: list, node_id: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        issues.append(_issue("error", "invalid_list",
                             f"{node_id} 的 {field} 必须是数组", node_id=node_id))
        return []
    return [str(item) for item in value if str(item).strip()]


def _forbidden(node: dict, issues: list, *, node_id: str) -> None:
    for key in FORBIDDEN_KEYS:
        if key in node:
            issues.append(_issue(
                "error", "forbidden_v2_field",
                f"{node_id} 不得包含 {key}（v2 模板只有 Meeple/Logical Step）",
                node_id=node_id))


def _ref(node: dict, field: str) -> str:
    return str(node.get(field) or "").strip()


def _effective_reviewer(node: dict) -> str:
    """Verifier is canonical; reviewer_meeple is an alias (matches contract)."""
    return _ref(node, "verifier_meeple") or _ref(node, "reviewer_meeple")


def _ancestors(deps: dict[str, list[str]], sid: str) -> set[str]:
    found: set[str] = set()
    stack = list(deps.get(sid) or [])
    while stack:
        current = stack.pop()
        if current in found:
            continue
        found.add(current)
        stack.extend(deps.get(current) or [])
    return found


def _validate_review_refs(node: dict, issues: list, *, node_id: str,
                          slots: dict[str, dict], executor: str,
                          node_kind: str = "步骤") -> str:
    """Validate reviewer/verifier refs and return the effective Meeple key."""
    for field in REVIEWER_FIELDS:
        ref = _ref(node, field)
        if ref and ref not in slots:
            issues.append(_issue(
                "error", "unknown_meeple_ref",
                f"{node_kind} {node_id} 的 {field} 引用未知 Meeple {ref}",
                node_id=node_id if node_kind == "步骤" else None,
                slot_key=ref))
    verifier = _ref(node, "verifier_meeple")
    reviewer = _ref(node, "reviewer_meeple")
    if verifier and reviewer and verifier != reviewer:
        issues.append(_issue(
            "error", "reviewer_verifier_conflict",
            f"{node_kind} {node_id} 的 verifier_meeple 与 reviewer_meeple 必须一致",
            node_id=node_id if node_kind == "步骤" else None))
    effective = verifier or reviewer
    if effective and executor and effective == executor:
        issues.append(_issue(
            "error", "reviewer_same_as_executor",
            f"{node_kind} {node_id} 的审核人不能与执行人相同 ({executor})",
            node_id=node_id if node_kind == "步骤" else None))
    gate = node.get("gate")
    if gate is not None and not isinstance(gate, bool):
        issues.append(_issue(
            "error", "invalid_gate",
            f"{node_kind} {node_id} 的 gate 必须是布尔值",
            node_id=node_id if node_kind == "步骤" else None))
    if gate is True and not effective:
        issues.append(_issue(
            "warning", "gate_without_reviewer",
            f"{node_kind} {node_id} 是审核门但未设置 reviewer Meeple",
            node_id=node_id if node_kind == "步骤" else None))
    return effective


def _validate_decision_meta(node: dict, issues: list, *, node_id: str,
                            is_decision: bool,
                            node_kind: str = "步骤") -> None:
    """Validate decision metadata shared by template steps and logical steps."""
    label = f"{node_kind} {node_id}"
    detail = node_id if node_kind == "步骤" else None
    authority = node.get("decision_authority")
    if authority is None:
        authority = ""
    if not isinstance(authority, str) or authority.strip().lower() not in DECISION_AUTHORITIES:
        issues.append(_issue(
            "error", "invalid_decision_authority",
            f"{label} 的 decision_authority 必须是 ai|human|joint 或留空",
            node_id=detail))
        authority = ""
    else:
        authority = authority.strip().lower()

    risk = node.get("risk_level")
    if risk is None:
        risk = "normal"
    if not isinstance(risk, str) or risk.strip().lower() not in RISK_LEVELS:
        issues.append(_issue(
            "error", "invalid_risk_level",
            f"{label} 的 risk_level 必须是 normal|high|critical",
            node_id=detail))
        risk = "normal"
    else:
        risk = risk.strip().lower()

    reversible = node.get("reversible", True)
    if not isinstance(reversible, bool):
        issues.append(_issue(
            "error", "invalid_reversible",
            f"{label} 的 reversible 必须是布尔值", node_id=detail))
        reversible = True

    evidence = node.get("evidence_required", False)
    if not isinstance(evidence, bool):
        issues.append(_issue(
            "error", "invalid_evidence_required",
            f"{label} 的 evidence_required 必须是布尔值", node_id=detail))

    escalate = node.get("escalate")
    if escalate is not None and not isinstance(escalate, list):
        issues.append(_issue(
            "error", "invalid_escalate",
            f"{label} 的 escalate 必须是数组", node_id=detail))

    options = node.get("decision_options")
    if options is not None:
        if not isinstance(options, list):
            issues.append(_issue(
                "error", "invalid_decision_options",
                f"{label} 的 decision_options 必须是数组", node_id=detail))
        else:
            for option in options:
                if not isinstance(option, dict):
                    issues.append(_issue(
                        "error", "invalid_decision_option",
                        f"{label} 的 decision option 必须是对象",
                        node_id=detail))
                elif str(option.get("decision") or "") not in DECISION_OPTION_DECISIONS:
                    issues.append(_issue(
                        "error", "invalid_decision_option",
                        f"{label} 的 decision option 必须是 approve|reject|escalate",
                        node_id=detail))

    gate = node.get("gate") is True
    if gate and authority == "ai":
        issues.append(_issue(
            "error", "ai_gate",
            f"{label} 是审核门，不能使用 ai authority", node_id=detail))
    if is_decision:
        if gate:
            issues.append(_issue(
                "error", "decision_gate_conflict",
                f"{label} 是 decision 步骤，不能同时是人工审核门",
                node_id=detail))
        if not reversible and authority == "ai":
            issues.append(_issue(
                "error", "ai_irreversible_decision",
                f"{label} 的 decision 不可逆，不能使用 ai authority",
                node_id=detail))
        if risk == "critical" and authority == "ai":
            issues.append(_issue(
                "error", "ai_critical_decision",
                f"{label} 的 decision 风险为 critical，不能使用 ai authority",
                node_id=detail))


def _validate_decision_edges(node: dict, issues: list, *, node_id: str,
                             deps: dict[str, list[str]],
                             nodes: dict[str, dict],
                             node_kind: str = "步骤") -> None:
    """Decision steps require depends_on and a valid on_reject target set."""
    label = f"{node_kind} {node_id}"
    detail = node_id if node_kind == "步骤" else None
    depends = node.get("depends_on")
    if not isinstance(depends, list) or not [
            str(item).strip() for item in depends if str(item).strip()]:
        issues.append(_issue(
            "error", "missing_decision_depends_on",
            f"{label} 是 decision，必须声明 depends_on", node_id=detail))
    targets = node.get("on_reject")
    if not isinstance(targets, list) or not targets:
        issues.append(_issue(
            "error", "missing_decision_on_reject",
            f"{label} 是 decision，必须声明 on_reject", node_id=detail))
        return
    ancestors = _ancestors(deps, node_id)
    for raw_target in targets:
        target = str(raw_target).strip()
        if target not in nodes:
            issues.append(_issue(
                "error", "unknown_on_reject_target",
                f"{label} 的 on_reject 目标 {target} 不存在", node_id=detail))
        elif target == node_id:
            issues.append(_issue(
                "error", "on_reject_self",
                f"{label} 的 on_reject 不能指向自身", node_id=detail))
        elif nodes[target].get("gate"):
            issues.append(_issue(
                "error", "on_reject_gate",
                f"{label} 的 on_reject 目标 {target} 是审核门", node_id=detail))
        elif target not in ancestors:
            issues.append(_issue(
                "error", "on_reject_not_ancestor",
                f"{label} 的 on_reject 目标 {target} 不是上游", node_id=detail))

    max_rework = node.get("max_rework", 2)
    try:
        max_rework = int(max_rework)
    except (TypeError, ValueError):
        max_rework = -1
    if max_rework < 0:
        issues.append(_issue(
            "error", "invalid_decision_rework",
            f"{label} 的 max_rework 必须是非负整数", node_id=detail))


def validate_template_v2(definition: dict) -> list[dict]:
    issues: list[dict] = []
    if not isinstance(definition, dict):
        return [_issue("error", "invalid_definition", "模板 definition 必须是对象")]
    if definition.get("schema_version") != 2:
        issues.append(_issue("error", "schema_version",
                             "v2 模板必须声明 schema_version=2"))
    _forbidden(definition, issues, node_id="template")
    if "default_role" in definition or "bound_role" in definition:
        issues.append(_issue(
            "error", "forbidden_v2_field",
            "模板级不得包含 default_role/bound_role；请写在 Meeple slot 上"))

    raw_slots = definition.get("meeple_slots")
    if not isinstance(raw_slots, list) or not raw_slots:
        issues.append(_issue("error", "meeple_slots",
                             "meeple_slots 必须是非空数组"))
        raw_slots = []
    slots: dict[str, dict] = {}
    for index, raw in enumerate(raw_slots):
        if not isinstance(raw, dict):
            issues.append(_issue("error", "invalid_meeple", "Meeple 必须是对象"))
            continue
        key = str(raw.get("meeple_key") or "")
        if not MEEPLE_RE.match(key):
            issues.append(_issue("error", "invalid_meeple_key",
                                 f"Meeple key 非法: {key!r}", slot_key=key or None))
        elif key in slots:
            issues.append(_issue("error", "duplicate_meeple",
                                 f"重复 Meeple: {key}", slot_key=key))
        if not str(raw.get("label") or "").strip():
            issues.append(_issue("error", "meeple_label",
                                 f"Meeple {key} 缺少 label", slot_key=key))
        _forbidden(raw, issues, node_id=key or "meeple")
        default_role = raw.get("default_role") or raw.get("bound_role")
        if default_role is not None and not str(default_role).strip():
            issues.append(_issue("error", "invalid_default_role",
                                 f"Meeple {key} 的 default_role 不能为空",
                                 slot_key=key))
        slots[key] = raw

    steps = definition.get("steps")
    if not isinstance(steps, list) or not steps:
        issues.append(_issue("error", "no_steps", "模板至少需要一个步骤"))
        steps = []
    step_ids: set[str] = set()
    step_deps: dict[str, list[str]] = {}
    step_nodes: dict[str, dict] = {}
    for raw in steps:
        if not isinstance(raw, dict):
            continue
        sid = str(raw.get("step_id") or raw.get("id") or "")
        if not sid:
            continue
        step_nodes[sid] = raw
        step_deps[sid] = [str(dep).strip() for dep in (raw.get("depends_on") or [])
                          if str(dep).strip()]
    for raw in steps:
        if not isinstance(raw, dict):
            issues.append(_issue("error", "invalid_step", "步骤必须是对象"))
            continue
        sid = str(raw.get("step_id") or raw.get("id") or "")
        if not sid:
            issues.append(_issue("error", "missing_step_id", "步骤缺少 step_id"))
            continue
        if sid in step_ids:
            issues.append(_issue("error", "duplicate_step", f"重复步骤: {sid}",
                                 node_id=sid))
        step_ids.add(sid)
        _forbidden(raw, issues, node_id=sid)
        if "default_role" in raw or "bound_role" in raw:
            issues.append(_issue(
                "error", "forbidden_v2_field",
                f"步骤 {sid} 不得包含 default_role/bound_role；默认绑定只能写在 Meeple slot",
                node_id=sid))
        kind = str(raw.get("kind") or "flat")
        if kind not in STEP_KINDS:
            issues.append(_issue("error", "invalid_step_kind",
                                 f"步骤 {sid} 的 kind 非法: {kind}", node_id=sid))
        if kind in ("flat", "split_plan", "decision"):
            slot = str(raw.get("meeple_slot") or "")
            if not slot:
                issues.append(_issue("error", "missing_meeple_slot",
                                     f"步骤 {sid} 缺少 meeple_slot", node_id=sid))
            elif slot not in slots:
                issues.append(_issue("error", "unknown_meeple_slot",
                                     f"步骤 {sid} 引用未知 Meeple {slot}",
                                     node_id=sid, slot_key=slot))
            _validate_review_refs(raw, issues, node_id=sid, slots=slots,
                                  executor=slot)
            _validate_decision_meta(raw, issues, node_id=sid,
                                    is_decision=kind == "decision")
            _text_list(raw.get("entry"), field="entry", issues=issues, node_id=sid)
            _text_list(raw.get("acceptance"), field="acceptance", issues=issues,
                       node_id=sid)
            if kind == "decision":
                _validate_decision_edges(
                    raw, issues, node_id=sid, deps=step_deps,
                    nodes=step_nodes)
            elif raw.get("on_reject"):
                issues.append(_issue(
                    "error", "on_reject_non_decision",
                    f"步骤 {sid} 的 on_reject 只用于 decision 步骤",
                    node_id=sid))
        else:
            dead = [key for key in LOOP_HEADER_DEAD_FIELDS if key in raw]
            if dead:
                issues.append(_issue(
                    "error", "loop_step_review_fields",
                    f"步骤 {sid} 是循环步骤；审核门/审核人/决策字段请写在 Logical Step 上，"
                    f"不能写在 loop header（{', '.join(dead)}）",
                    node_id=sid))
            loop = raw.get("loop")
            if not isinstance(loop, dict):
                issues.append(_issue("error", "invalid_loop",
                                     f"步骤 {sid} 的 loop 必须是对象", node_id=sid))
                continue
            _forbidden(loop, issues, node_id=f"{sid}.loop")
            loop_key = str(loop.get("loop_key") or "")
            if not loop_key:
                issues.append(_issue("error", "missing_loop_key",
                                     f"步骤 {sid} 的 loop 缺少 loop_key", node_id=sid))
            loop_kind = str(loop.get("loop_kind") or "")
            if loop_kind not in LOOP_KINDS:
                issues.append(_issue("error", "invalid_loop_kind",
                                     f"步骤 {sid} 的 loop_kind 非法: {loop_kind}",
                                     node_id=sid))
            producer = str(raw.get("split_plan_producer_step_id") or "")
            if not producer:
                issues.append(_issue("error", "missing_split_plan_producer",
                                     f"步骤 {sid} 缺少 split_plan_producer_step_id",
                                     node_id=sid))
            elif producer not in step_ids and producer not in {
                    str(s.get("step_id") or s.get("id") or "")
                    for s in steps if isinstance(s, dict)}:
                issues.append(_issue("error", "unknown_split_plan_producer",
                                     f"步骤 {sid} 的 producer {producer} 不存在",
                                     node_id=sid))
            body = loop.get("body")
            if not isinstance(body, list) or not (2 <= len(body) <= 6):
                issues.append(_issue("error", "invalid_loop_body",
                                     f"步骤 {sid} 的 loop.body 必须是 2–6 个 Logical Step",
                                     node_id=sid))
                continue
            logical_ids: set[str] = set()
            logical_deps: dict[str, list[str]] = {}
            logical_nodes: dict[str, dict] = {}
            for logical in body:
                if not isinstance(logical, dict):
                    continue
                lid = str(logical.get("logical_step_id") or logical.get("id") or "")
                if not lid:
                    continue
                logical_ids.add(lid)
                logical_nodes[lid] = logical
                logical_deps[lid] = [
                    str(dep).strip() for dep in (logical.get("depends_on") or [])
                    if str(dep).strip()]
            seen_logical: set[str] = set()
            for logical in body:
                if not isinstance(logical, dict):
                    issues.append(_issue("error", "invalid_logical_step",
                                         f"步骤 {sid} 的 Logical Step 必须是对象",
                                         node_id=sid))
                    continue
                lid = str(logical.get("logical_step_id") or logical.get("id") or "")
                if not lid:
                    issues.append(_issue("error", "missing_logical_step_id",
                                         f"步骤 {sid} 的 Logical Step 缺少 logical_step_id",
                                         node_id=sid))
                    continue
                if lid in seen_logical:
                    issues.append(_issue("error", "duplicate_logical_step",
                                         f"步骤 {sid} 重复 Logical Step {lid}",
                                         node_id=sid))
                seen_logical.add(lid)
                _forbidden(logical, issues, node_id=f"{sid}.{lid}")
                if "default_role" in logical or "bound_role" in logical:
                    issues.append(_issue(
                        "error", "forbidden_v2_field",
                        f"Logical Step {sid}.{lid} 不得包含 default_role/bound_role",
                        node_id=sid))
                slot = str(logical.get("meeple_slot") or "")
                if not slot:
                    issues.append(_issue("error", "missing_meeple_slot",
                                         f"Logical Step {sid}.{lid} 缺少 meeple_slot",
                                         node_id=sid))
                elif slot not in slots:
                    issues.append(_issue("error", "unknown_meeple_slot",
                                         f"Logical Step {sid}.{lid} 引用未知 Meeple {slot}",
                                         node_id=sid, slot_key=slot))
                logical_kind = str(logical.get("kind") or "task")
                if logical_kind not in LOGICAL_STEP_KINDS:
                    issues.append(_issue(
                        "error", "invalid_logical_step_kind",
                        f"Logical Step {sid}.{lid} 的 kind 必须是 task|decision",
                        node_id=sid))
                _validate_review_refs(
                    logical, issues, node_id=f"{sid}.{lid}", slots=slots,
                    executor=slot, node_kind="Logical Step")
                _validate_decision_meta(
                    logical, issues, node_id=f"{sid}.{lid}",
                    is_decision=logical_kind == "decision",
                    node_kind="Logical Step")
                _text_list(logical.get("entry"), field="entry", issues=issues,
                           node_id=f"{sid}.{lid}")
                _text_list(logical.get("acceptance"), field="acceptance",
                           issues=issues, node_id=f"{sid}.{lid}")
                if logical_kind == "decision":
                    _validate_decision_edges(
                        logical, issues, node_id=lid, deps=logical_deps,
                        nodes=logical_nodes, node_kind="Logical Step")
                elif logical.get("on_reject"):
                    issues.append(_issue(
                        "error", "on_reject_non_decision",
                        f"Logical Step {sid}.{lid} 的 on_reject 只用于 decision",
                        node_id=sid))
    return issues


DECISION_META_FIELDS = (
    "decision_authority", "risk_level", "reversible", "decision_question",
    "decision_options", "escalate", "evidence_required",
)


def _decision_meta_out(node: dict) -> dict:
    return {field: node[field] for field in DECISION_META_FIELDS
            if field in node and node[field] is not None}


def _reviewer_role(node: dict, mapping: dict[str, str]) -> str | None:
    ref = _effective_reviewer(node)
    return mapping.get(ref) if ref else None


def _mapping_for(definition: dict, meeple_role_binding: dict[str, str]) -> dict[str, str]:
    used: set[str] = set()
    for step in definition.get("steps") or []:
        if not isinstance(step, dict):
            continue
        for field in ("meeple_slot", *REVIEWER_FIELDS):
            if step.get(field):
                used.add(str(step[field]))
        loop = step.get("loop")
        if isinstance(loop, dict):
            for logical in loop.get("body") or []:
                if not isinstance(logical, dict):
                    continue
                for field in ("meeple_slot", *REVIEWER_FIELDS):
                    if logical.get(field):
                        used.add(str(logical[field]))
    mapping = dict(meeple_role_binding)
    slots = {
        str(slot.get("meeple_key")): slot
        for slot in (definition.get("meeple_slots") or [])
        if isinstance(slot, dict)
    }
    for key in used:
        if mapping.get(key):
            continue
        slot = slots.get(key) or {}
        default_role = str(
            slot.get("default_role") or slot.get("bound_role") or "").strip()
        if default_role:
            mapping[key] = default_role
    missing = sorted(key for key in used if not mapping.get(key))
    if missing:
        raise ConflictError("Meeple 未映射: " + ", ".join(missing))
    return mapping


def compile_template_v2(definition: dict,
                        meeple_role_binding: dict[str, str]) -> dict:
    issues = [i for i in validate_template_v2(definition)
              if i["severity"] == "error"]
    if issues:
        raise ConflictError("; ".join(i["message"] for i in issues[:3]))
    mapping = _mapping_for(definition, meeple_role_binding)
    steps: list[dict] = []
    for raw in definition.get("steps") or []:
        sid = str(raw.get("step_id") or raw.get("id") or "")
        kind = str(raw.get("kind") or "flat")
        base = {
            "id": sid,
            "title": str(raw.get("title") or sid),
            "entry": list(raw.get("entry") or []),
            "acceptance": list(raw.get("acceptance") or []),
            "depends_on": list(raw.get("depends_on") or []),
        }
        if kind in ("flat", "split_plan", "decision"):
            base["role"] = mapping[str(raw["meeple_slot"])]
            if kind == "split_plan":
                base["kind"] = "plan_slices"
            elif kind == "decision":
                base["kind"] = "decision"
                base["on_reject"] = list(raw.get("on_reject") or [])
                base["max_rework"] = int(raw.get("max_rework", 2))
            if raw.get("gate") is True:
                base["gate"] = True
            reviewer = _reviewer_role(raw, mapping)
            if reviewer:
                base["reviewer"] = reviewer
            base.update(_decision_meta_out(raw))
            steps.append(base)
            continue
        loop = raw["loop"]
        body = []
        roles: dict[str, str] = {}
        for logical in loop.get("body") or []:
            lid = str(logical.get("logical_step_id") or logical.get("id") or "")
            role = mapping[str(logical["meeple_slot"])]
            roles[lid] = role
            logical_kind = str(logical.get("kind") or "task")
            item = {
                "id": lid,
                "title": str(logical.get("title") or lid),
                "role": role,
                "kind": logical_kind,
                "entry": list(logical.get("entry") or []),
                "acceptance": list(logical.get("acceptance") or []),
                "depends_on": list(logical.get("depends_on") or []),
                "subagent_hint": bool(logical.get("subagent_hint")),
            }
            if logical.get("gate") is True:
                item["gate"] = True
            reviewer = _reviewer_role(logical, mapping)
            if reviewer:
                item["reviewer"] = reviewer
            if logical_kind == "decision":
                item["on_reject"] = list(logical.get("on_reject") or [])
                item["max_rework"] = int(logical.get("max_rework", 2))
            item.update(_decision_meta_out(logical))
            body.append(item)
        base["loop"] = {
            "loop_key": str(loop.get("loop_key") or sid),
            "kind": str(loop.get("loop_kind") or "delivery"),
            "concurrency": "serial",
            "roles": roles,
            "cycles": {"from_step": str(raw["split_plan_producer_step_id"])},
            "body": body,
        }
        steps.append(base)
    return {"schema_version": 2, "steps": steps}


def validate_mapping_v2(conn, definition: dict, role_mapping: dict[str, str],
                        task: dict | None = None) -> list[dict]:
    from . import roles as roles_service

    issues: list[dict] = []
    for meeple_key in sorted(_used_meeple_keys(definition)):
        role = role_mapping.get(meeple_key)
        if not role:
            issues.append(_issue("error", "missing_mapping",
                                 f"Meeple {meeple_key} 未映射", slot_key=meeple_key))
            continue
        row = roles_service.get(conn, role)
        if row is None:
            issues.append(_issue("error", "role_missing",
                                 f"角色不存在: {role}", slot_key=meeple_key))
        elif not row.get("enabled", True):
            issues.append(_issue("error", "role_disabled",
                                 f"角色已停用: {role}", slot_key=meeple_key))
        elif roles_service.is_onboarding(conn, role):
            issues.append(_issue("error", "onboarding_role",
                                 f"onboarding 助理不能用于工作流: {role}",
                                 slot_key=meeple_key))
    return issues


def _used_meeple_keys(definition: dict) -> set[str]:
    used: set[str] = set()
    for step in definition.get("steps") or []:
        if not isinstance(step, dict):
            continue
        for field in ("meeple_slot", *REVIEWER_FIELDS):
            if step.get(field):
                used.add(str(step[field]))
        loop = step.get("loop")
        if isinstance(loop, dict):
            for logical in loop.get("body") or []:
                if not isinstance(logical, dict):
                    continue
                for field in ("meeple_slot", *REVIEWER_FIELDS):
                    if logical.get(field):
                        used.add(str(logical[field]))
    return used


def template_read_model(definition: dict) -> dict:
    if definition.get("schema_version") != 2:
        return {
            "schema_version": definition.get("schema_version"),
            "legacy": True,
            "meeple_slots": list(definition.get("role_slots") or []),
            "steps": list(definition.get("steps") or []),
            "has_roles": False,
            "has_cycles": False,
        }
    steps = []
    for raw in definition.get("steps") or []:
        if not isinstance(raw, dict):
            continue
        item = {
            "step_id": raw.get("step_id") or raw.get("id"),
            "kind": raw.get("kind") or "flat",
            "title": raw.get("title"),
            "meeple_slot": raw.get("meeple_slot"),
            "reviewer_meeple": raw.get("reviewer_meeple"),
            "verifier_meeple": raw.get("verifier_meeple"),
            "gate": bool(raw.get("gate")),
            "on_reject": list(raw.get("on_reject") or []),
            "max_rework": raw.get("max_rework"),
            "entry": list(raw.get("entry") or []),
            "acceptance": list(raw.get("acceptance") or []),
            "logical_steps": [],
        }
        item.update(_decision_meta_out(raw))
        loop = raw.get("loop")
        if isinstance(loop, dict):
            item["loop_key"] = loop.get("loop_key")
            item["loop_kind"] = loop.get("loop_kind")
            logical_items = []
            for logical in (loop.get("body") or []):
                if not isinstance(logical, dict):
                    continue
                logical_item = {
                    "logical_step_id": logical.get("logical_step_id")
                    or logical.get("id"),
                    "kind": logical.get("kind") or "task",
                    "title": logical.get("title"),
                    "meeple_slot": logical.get("meeple_slot"),
                    "reviewer_meeple": logical.get("reviewer_meeple"),
                    "verifier_meeple": logical.get("verifier_meeple"),
                    "gate": bool(logical.get("gate")),
                    "on_reject": list(logical.get("on_reject") or []),
                    "max_rework": logical.get("max_rework"),
                    "entry": list(logical.get("entry") or []),
                    "acceptance": list(logical.get("acceptance") or []),
                }
                logical_item.update(_decision_meta_out(logical))
                logical_items.append(logical_item)
            item["logical_steps"] = logical_items
        steps.append(item)
    return {
        "schema_version": 2,
        "meeple_slots": list(definition.get("meeple_slots") or []),
        "steps": steps,
        "has_roles": False,
        "has_cycles": False,
    }


def migrate_legacy_template(definition: dict) -> dict:
    """Best-effort v1 role_slot template -> v2 Meeple template.

    Legacy ``bound_role`` becomes a suggestion; it is not a template Role.
    Loop phases are preserved as metadata and must be redesigned as a body.
    """
    def meeple_of(key: str) -> str:
        key = str(key or "")
        return "meeple_" + key[5:] if key.startswith("role_") else (
            key if key.startswith("meeple_") else "meeple_" + key)

    slots = []
    for raw in definition.get("role_slots") or []:
        if not isinstance(raw, dict):
            continue
        key = meeple_of(raw.get("key"))
        slot = {
            "meeple_key": key,
            "label": raw.get("label") or key,
        }
        if raw.get("description"):
            slot["description"] = raw["description"]
        if raw.get("bound_role"):
            slot["default_role"] = raw["bound_role"]
            slot["suggested_roles"] = [raw["bound_role"]]
        elif raw.get("default_role"):
            slot["default_role"] = raw["default_role"]
            slot["suggested_roles"] = [raw["default_role"]]
        elif raw.get("suggested_roles"):
            slot["suggested_roles"] = list(raw["suggested_roles"])
        slots.append(slot)
    steps = []
    for raw in definition.get("steps") or []:
        if not isinstance(raw, dict):
            continue
        step = dict(raw)
        step["step_id"] = raw.get("step_id") or raw.get("id")
        if raw.get("role_slot"):
            step["meeple_slot"] = meeple_of(raw["role_slot"])
            step.pop("role_slot", None)
        if raw.get("reviewer_slot"):
            step["reviewer_meeple"] = meeple_of(raw["reviewer_slot"])
            step.pop("reviewer_slot", None)
        steps.append(step)
    return {
        "schema_version": 2,
        "meeple_slots": slots,
        "steps": steps,
        "legacy_loop": definition.get("loop"),
    }
