"""Template v2: Meeple slots and Logical Steps (#214).

A v2 template is the logical layer only: no concrete Role, no cycle instance.
It compiles to a workflow definition by mapping each Meeple to a role slug; the
runtime cycle Split Plan is produced later by the loop producer.
"""
from __future__ import annotations

import re

from ..util import ConflictError
from ..workflow_limits import UNLIMITED_REWORK
from . import definition_contract, evidence_contract
from .definition_contract import (
    DECISION_AUTHORITIES, DECISION_META_FIELDS, DECISION_OPTION_DECISIONS,
    RISK_LEVELS,
)

MEEPLE_RE = re.compile(r"^meeple_[a-z0-9_]+$")
STEP_KINDS = {"flat", "loop", "split_plan", "decision"}
LOGICAL_STEP_KINDS = {"task", "decision"}
LOOP_KINDS = {"delivery", "verification", "integration", "refactor"}
# verifier_meeple is the step verifier (compiled to workflow_steps.reviewer /
# verifier_role). reviewer_meeple is the task-level board reviewer (compiled to
# task_reviewers / board_reviewer_roles). They are deliberately distinct.
VERIFIER_FIELD = "verifier_meeple"
REVIEWER_FIELD = "reviewer_meeple"
REVIEWER_FIELDS = (VERIFIER_FIELD, REVIEWER_FIELD)
LOOP_HEADER_FORBIDDEN_FIELDS = (
    "gate", "verifier_meeple", "reviewer_meeple", "on_reject", "max_rework",
    "decision_authority", "risk_level", "reversible", "decision_question",
    "decision_options", "escalate", "evidence_required",
    "evidence_contract", "verification_contract", "evidence_requirements",
    "candidate_policy",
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


def _legacy_cycles_issue(node: dict, issues: list, *, where: str,
                         node_id: str) -> None:
    """#473: new plans cannot carry static/explicit or artifact Cycles."""
    if "cycles" not in node:
        return
    raw = node.get("cycles")
    source = "artifact" if isinstance(raw, dict) else "static/explicit list"
    issues.append(_issue(
        "error", "legacy_cycles_source",
        f"{where} 不得声明静态/显式或 artifact cycles（{source} 仅 legacy "
        "只读兼容）；新计划必须由 Split Planner 运行时产出 Cycle Split Plan，"
        "改用 split_plan_producer_step_id / cycles.from_step",
        node_id=node_id))


def _field_text(node: dict, field: str) -> str:
    return str(node.get(field) or "").strip()


def _step_verifier_ref(node: dict) -> str:
    """The step verifier Meeple (maps to workflow_steps.reviewer)."""
    return _field_text(node, VERIFIER_FIELD)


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


def loop_dependency_warnings(steps: list[dict]) -> list[str]:
    """Flag ambiguous plan-only edges without serializing legitimate branches."""
    consumers: dict[str, list[str]] = {}
    deps = {}
    for step in steps:
        sid = str(step.get("step_id") or step.get("id") or "")
        deps[sid] = [str(dep).strip() for dep in step.get("depends_on") or []]
        if step.get("kind") == "loop":
            producer = str(step.get("split_plan_producer_step_id") or "")
            consumers.setdefault(producer, []).append(sid)
    warnings = []
    for step in steps:
        if step.get("kind") == "loop":
            continue
        sid = str(step.get("step_id") or step.get("id") or "")
        loops = [lid for dep in deps[sid] for lid in consumers.get(dep, [])]
        if not loops:
            continue
        ancestors = _ancestors(deps, sid)
        missing = [lid for lid in loops if lid not in ancestors]
        if missing:
            warnings.append(
                f"步骤 {sid} 依赖切片计划，但没有等待交付 Loop {', '.join(missing)}。"
                "若需汇总交付结果，请在 depends_on 中加入对应 Loop ID。仅需计划时可保留。")
    return warnings


def _validate_review_refs(node: dict, issues: list, *, node_id: str,
                          slots: dict[str, dict], executor: str,
                          node_kind: str = "步骤") -> str:
    """Validate verifier/board-reviewer refs and return the verifier key.

    ``verifier_meeple`` is the step verifier; ``reviewer_meeple`` is the board
    reviewer. They need not match (GLOSSARY keeps them distinct).
    """
    refs = {field: _field_text(node, field) for field in REVIEWER_FIELDS}
    for field, ref in refs.items():
        if ref and ref not in slots:
            issues.append(_issue(
                "error", "unknown_meeple_ref",
                f"{node_kind} {node_id} 的 {field} 引用未知 Meeple {ref}",
                node_id=node_id if node_kind == "步骤" else None,
                slot_key=ref))
    if executor and executor in refs.values():
        field = next(name for name, ref in refs.items() if ref == executor)
        issues.append(_issue(
            "error", "reviewer_same_as_executor",
            f"{node_kind} {node_id} 的 {field} 不能与执行人相同 ({executor})",
            node_id=node_id if node_kind == "步骤" else None))
    gate = node.get("gate")
    verifier = refs[VERIFIER_FIELD]
    if gate is True and not verifier:
        issues.append(_issue(
            "warning", "gate_without_reviewer",
            f"{node_kind} {node_id} 是审核门但未设置 verifier Meeple",
            node_id=node_id if node_kind == "步骤" else None))
    return verifier


def _decision_meta_issues(node: dict, issues: list, *, node_id: str,
                          is_decision: bool,
                          node_kind: str = "步骤",
                          in_loop_body: bool = False,
                          loop_owner_id: str | None = None) -> None:
    """Thin adapter: DefinitionContract issues -> template_v2 issue dicts."""
    detail = node_id if node_kind == "步骤" else None
    result = definition_contract.check_metadata(
        node,
        kind="decision" if is_decision else "task",
        in_loop_body=in_loop_body,
        label=f"{node_kind} {node_id}",
        path=f"{node_kind} {node_id}",
        node_id=detail,
        restrict_default_ai=False,
    )
    for item in result.issues:
        issue_node_id = item.get("node_id")
        if (node_kind != "步骤"
                and item["code"] in ("loop_body_gate", "accepts_task_removed")):
            issue_node_id = loop_owner_id
        issues.append(_issue(
            item["severity"], item["code"], item["message"],
            node_id=issue_node_id))


def _contract_issues(node: dict, issues: list, *, node_id: str,
                     slots: dict[str, dict] | None = None) -> None:
    """Adapter: EvidenceContract shape issues -> template_v2 issue dicts."""
    if not node.get("deliverables") and not evidence_contract.tree_has_contract_fields(node):
        return
    label = f"步骤 {node_id}"
    for item in evidence_contract.contract_shape_issues(
            node, label=label, template=True):
        issues.append(_issue(
            "error", item.get("code") or "invalid_contract",
            item.get("message") or f"{label} 的 evidence contract 非法",
            node_id=node_id))
    vc = evidence_contract.canonical_contract_fields(node).get(
        "verification_contract")
    if isinstance(vc, dict) and slots is not None:
        meeple = str(vc.get("verifier_meeple") or "").strip()
        if meeple and meeple not in slots:
            issues.append(_issue(
                "error", "unknown_meeple_ref",
                f"步骤 {node_id} 的 verification_contract.verifier_meeple "
                f"引用未知 Meeple {meeple}",
                node_id=node_id, slot_key=meeple))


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

    max_rework = node.get("max_rework", UNLIMITED_REWORK)
    try:
        max_rework = int(max_rework)
    except (TypeError, ValueError):
        max_rework = UNLIMITED_REWORK - 1
    if max_rework < UNLIMITED_REWORK:
        issues.append(_issue(
            "error", "invalid_decision_rework",
            f"{label} 的 max_rework 必须是 ≥ {UNLIMITED_REWORK} 的整数"
            "（-1 表示不限）", node_id=detail))


def validate_template_v2(definition: dict) -> list[dict]:
    issues: list[dict] = []
    if not isinstance(definition, dict):
        return [_issue("error", "invalid_definition", "模板 definition 必须是对象")]
    if definition.get("schema_version") != 2:
        issues.append(_issue("error", "schema_version",
                             "v2 模板必须声明 schema_version=2"))
    _legacy_cycles_issue(definition, issues, where="template",
                         node_id="template")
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
        _legacy_cycles_issue(raw, issues, where=f"步骤 {sid}", node_id=sid)
        _forbidden(raw, issues, node_id=sid)
        if "default_role" in raw or "bound_role" in raw:
            issues.append(_issue(
                "error", "forbidden_v2_field",
                f"步骤 {sid} 不得包含 default_role/bound_role；默认绑定只能写在 Meeple slot",
                node_id=sid))
        kind = str(raw.get("kind") or "flat")
        if "aggregate_loop_ids" in raw:
            # An explicit summary must wait for every named delivery, including
            # transitively. Never add edges to ordinary plan-only readers.
            targets = raw["aggregate_loop_ids"]
            if (kind not in ("flat", "decision") or not isinstance(targets, list)
                    or not targets or any(not isinstance(t, str) or
                        step_nodes.get(t, {}).get("kind") != "loop" for t in targets)
                    or len(set(targets)) != len(targets)):
                issues.append(_issue(
                    "error", "invalid_aggregate_loops",
                    f"步骤 {sid} 的 aggregate_loop_ids 必须在普通或决策步骤上列出不重复的 Loop ID",
                    node_id=sid))
            else:
                missing = set(targets) - _ancestors(step_deps, sid)
                if missing:
                    issues.append(_issue(
                        "error", "missing_aggregate_dependency",
                        f"步骤 {sid} 汇总前必须通过 depends_on 等待 Loop {', '.join(sorted(missing))}",
                        node_id=sid))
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
            _decision_meta_issues(raw, issues, node_id=sid,
                                  is_decision=kind == "decision")
            _contract_issues(raw, issues, node_id=sid, slots=slots)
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
            dead = [key for key in LOOP_HEADER_FORBIDDEN_FIELDS if key in raw]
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
            _legacy_cycles_issue(
                loop, issues, where=f"步骤 {sid} 的 loop",
                node_id=f"{sid}.loop")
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
            else:
                producer_step = next((
                    s for s in steps if isinstance(s, dict)
                    and str(s.get("step_id") or s.get("id") or "") == producer
                ), None)
                if producer_step is None:
                    issues.append(_issue(
                        "error", "unknown_split_plan_producer",
                        f"步骤 {sid} 的 producer {producer} 不存在",
                        node_id=sid))
                elif str(producer_step.get("kind") or "flat") != "split_plan":
                    issues.append(_issue(
                        "error", "invalid_split_plan_producer",
                        f"步骤 {sid} 的 split_plan_producer_step_id "
                        f"{producer!r} 必须是 kind=split_plan 的 Split Planner 步骤",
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
                _decision_meta_issues(
                    logical, issues, node_id=f"{sid}.{lid}",
                    is_decision=logical_kind == "decision",
                    node_kind="Logical Step", in_loop_body=True,
                    loop_owner_id=sid)
                _contract_issues(logical, issues, node_id=f"{sid}.{lid}",
                                 slots=slots)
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


def _copy_read_contract_fields(target: dict, raw: dict) -> None:
    fields = evidence_contract.canonical_contract_fields(raw)
    for key in ("evidence_contract", "verification_contract"):
        if key in fields:
            target[key] = _clone_json(fields[key])


def _copy_template_contract_fields(node: dict, raw: dict,
                                   mapper: "_MeepleMapper", *,
                                   where: str, node_role: str) -> None:
    """Carry evidence/verification contracts into a v2 Template node."""
    fields = evidence_contract.canonical_contract_fields(raw)
    if "evidence_contract" in fields:
        node["evidence_contract"] = _clone_json(fields["evidence_contract"])
    if "verification_contract" in fields:
        vc = _clone_json(fields["verification_contract"])
        if isinstance(vc, dict):
            legacy_role = str(vc.pop("verifier_role", "") or "").strip()
            vc.pop("verifier_meeple", None)
            if legacy_role and not node.get("verifier_meeple") and legacy_role != node_role:
                node["verifier_meeple"] = mapper.key_for(
                    legacy_role, where=f"{where} 的 verification verifier")
        node["verification_contract"] = vc


def _decision_meta_out(node: dict) -> dict:
    return {field: node[field] for field in DECISION_META_FIELDS
            if field in node and node[field] is not None}


def _compiled_decision_meta(node: dict, *, kind: str,
                            in_loop_body: bool = False) -> dict:
    return definition_contract.normalize_metadata(
        node, kind="decision" if kind == "decision" else "task",
        in_loop_body=in_loop_body, restrict_default_ai=False)


def _iter_meeple_refs(definition: dict):
    """Yield ``(field, meeple_key)`` for steps and loop-body Logical Steps."""
    for step in definition.get("steps") or []:
        if not isinstance(step, dict):
            continue
        for field in ("meeple_slot", *REVIEWER_FIELDS):
            ref = _field_text(step, field)
            if ref:
                yield field, ref
        loop = step.get("loop")
        if isinstance(loop, dict):
            for logical in loop.get("body") or []:
                if not isinstance(logical, dict):
                    continue
                for field in ("meeple_slot", *REVIEWER_FIELDS):
                    ref = _field_text(logical, field)
                    if ref:
                        yield field, ref


def used_meeple_keys(definition: dict) -> set[str]:
    """Every Meeple referenced by a step, loop body, verifier or reviewer."""
    return {ref for _field, ref in _iter_meeple_refs(definition)}


def _used_board_reviewer_keys(definition: dict) -> list[str]:
    """Board reviewer Meeple keys in declaration order (deduplicated)."""
    return list(dict.fromkeys(
        ref for field, ref in _iter_meeple_refs(definition)
        if field == REVIEWER_FIELD))


def _verifier_role(node: dict, mapping: dict[str, str]) -> str | None:
    ref = _step_verifier_ref(node)
    return mapping.get(ref) if ref else None


def _board_reviewer_roles(definition: dict,
                          mapping: dict[str, str]) -> list[str]:
    return list(dict.fromkeys(
        mapping[key] for key in _used_board_reviewer_keys(definition)
        if mapping.get(key)))


def _mapping_for(definition: dict, meeple_role_binding: dict[str, str]) -> dict[str, str]:
    used = used_meeple_keys(definition)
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


# Root fields a v2 Template may carry into the compiled Workflow definition.
_WORKFLOW_ROOT_FIELDS = (
    "tags", "knowledge_repos", "feedback_rules", "verification",
    "weight", "weight_rationale", "deferred", "template_seed",
    "brief_coverage_acknowledged", "name", "description",
)


def declared_meeple_keys(definition: dict) -> list[str]:
    """Every declared Meeple slot key, in declaration order."""
    return [
        str(slot.get("meeple_key"))
        for slot in (definition.get("meeple_slots") or [])
        if isinstance(slot, dict) and str(slot.get("meeple_key") or "").strip()
    ]


def _copy_work_node_fields(target: dict, raw: dict, *,
                           allow_deliverables: bool = True,
                           mapping: dict[str, str] | None = None,
                           role: str | None = None) -> None:
    """Carry template work content into the compiled concrete node."""
    instructions = raw.get("instructions")
    if isinstance(instructions, str) and instructions.strip():
        target["instructions"] = instructions
    contract = raw.get("contract")
    if isinstance(contract, str) and contract.strip():
        target["contract"] = contract
    for field in ("scope_paths", "brief_refs", "risk_controls", "deferred", "artifact"):
        if raw.get(field) is not None:
            target[field] = _clone_json(raw[field])
    if allow_deliverables and raw.get("deliverables") is not None:
        target["deliverables"] = _clone_json(raw["deliverables"])
    contract_fields = evidence_contract.canonical_contract_fields(raw)
    if "evidence_contract" in contract_fields:
        ec = contract_fields["evidence_contract"]
        if isinstance(ec, dict):
            ec.setdefault("contract_version",
                          evidence_contract.CONTRACT_VERSION)
        target["evidence_contract"] = ec
    if "verification_contract" in contract_fields:
        vc = contract_fields["verification_contract"]
        if isinstance(vc, dict):
            vc.setdefault("contract_version",
                          evidence_contract.CONTRACT_VERSION)
            meeple = str(vc.get("verifier_meeple")
                         or raw.get("verifier_meeple") or "").strip()
            if not str(vc.get("verifier_role") or "").strip() and meeple:
                bound = (mapping or {}).get(meeple)
                if bound:
                    vc["verifier_role"] = bound
            vc.pop("verifier_meeple", None)
        target["verification_contract"] = vc


def _clone_json(value):
    import copy

    return copy.deepcopy(value)


def _compile_verification(value, mapping: dict[str, str]):
    if not isinstance(value, list):
        return _clone_json(value)
    out = []
    for raw in value:
        if not isinstance(raw, dict):
            out.append(_clone_json(raw))
            continue
        cell = _clone_json(raw)
        meeple = str(cell.pop("verifier_meeple", "") or "").strip()
        if meeple:
            role = mapping.get(meeple)
            if role:
                cell["verifier_role"] = role
            else:
                cell["verifier_role"] = None
        out.append(cell)
    return out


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
            _copy_work_node_fields(base, raw, mapping=mapping,
                                   role=base["role"])
            if kind == "split_plan":
                base["kind"] = "plan_slices"
            elif kind == "decision":
                base["kind"] = "decision"
                base["on_reject"] = list(raw.get("on_reject") or [])
                base["max_rework"] = int(raw.get("max_rework", UNLIMITED_REWORK))
            if raw.get("gate") is True:
                base["gate"] = True
            if "subagent_hint" in raw:
                base["subagent_hint"] = bool(raw.get("subagent_hint"))
            verifier = _verifier_role(raw, mapping)
            if verifier:
                # Concrete workflow_steps store the step verifier in `reviewer`;
                # GLOSSARY's canonical workflow-layer name is `verifier_role`.
                # Keep the existing stored field name for compatibility.
                base["reviewer"] = verifier
            base.update(_compiled_decision_meta(raw, kind=kind))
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
            _copy_work_node_fields(item, logical, mapping=mapping,
                                   role=role)
            if logical.get("gate") is True:
                item["gate"] = True
            verifier = _verifier_role(logical, mapping)
            if verifier:
                item["reviewer"] = verifier
            if logical_kind == "decision":
                item["on_reject"] = list(logical.get("on_reject") or [])
                item["max_rework"] = int(logical.get("max_rework", UNLIMITED_REWORK))
            item.update(_compiled_decision_meta(
                logical, kind=logical_kind, in_loop_body=True))
            body.append(item)
        if isinstance(raw.get("instructions"), str) and raw["instructions"].strip():
            base["instructions"] = raw["instructions"]
        if raw.get("brief_refs") is not None:
            base["brief_refs"] = _clone_json(raw["brief_refs"])
        base["loop"] = {
            "loop_key": str(loop.get("loop_key") or sid),
            "kind": str(loop.get("loop_kind") or "delivery"),
            "concurrency": "serial",
            "roles": roles,
            "cycles": {"from_step": str(raw["split_plan_producer_step_id"])},
            "body": body,
        }
        steps.append(base)
    compiled = {
        "schema_version": 2,
        "steps": steps,
        # Task-level board reviewers are derived from reviewer_meeple and are
        # not step verifiers. apply_to_task registers them on the task board.
        "board_reviewer_roles": _board_reviewer_roles(definition, mapping),
        "meeple_role_binding": dict(mapping),
    }
    if "quality_review_plan" in definition:
        compiled["quality_review_plan"] = _clone_json(definition["quality_review_plan"])
    if "quality_review_refs" in definition:
        compiled["quality_review_refs"] = _clone_json(definition["quality_review_refs"])
    for field in _WORKFLOW_ROOT_FIELDS:
        if field not in definition or definition[field] is None:
            continue
        if field == "verification":
            compiled[field] = _compile_verification(definition[field], mapping)
        else:
            compiled[field] = _clone_json(definition[field])
    return compiled


def validate_mapping_v2(conn, definition: dict, role_mapping: dict[str, str],
                        task: dict | None = None) -> list[dict]:
    from . import roles as roles_service

    issues: list[dict] = []
    declared = declared_meeple_keys(definition)
    used = used_meeple_keys(definition)
    required = sorted(set(declared) | used) if declared else sorted(used)
    declared_set = set(declared)
    if declared_set:
        for key in sorted(str(key) for key in role_mapping):
            if key not in declared_set:
                issues.append(_issue(
                    "error", "unknown_mapping",
                    f"未知 Meeple 映射: {key}", slot_key=key))
    for meeple_key in required:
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
        _copy_read_contract_fields(item, raw)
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
                _copy_read_contract_fields(logical_item, logical)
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


_LEGACY_STEP_KINDS = {
    "task": "flat",
    "flat": "flat",
    "split_plan": "split_plan",
    "plan_slices": "split_plan",
    "decision": "decision",
}
# Top-level v1 loop phases, in execution order. Used by both the legacy
# migration and the concrete-workflow conversion.
_LEGACY_PHASES = ("scope", "execute", "verify", "fix", "verify2", "decide")


def _legacy_meeple_key(key) -> str:
    key = str(key or "").strip()
    if not key:
        return ""
    if key.startswith("role_"):
        return "meeple_" + key[len("role_"):]
    if key.startswith("meeple_"):
        return key
    return "meeple_" + key


def _convert_legacy_loop_body(
    loop: dict,
    *,
    resolve_slot,
    warnings: list[str],
    decision_reject: str,
    apply_review=None,
) -> list[dict]:
    """Shared v1 six-phase loop -> v2 Logical Steps converter.

    ``resolve_slot(spec, phase, where)`` returns the Meeple key for a phase.
    ``decision_reject`` picks the default decision rework target: ``"first"``
    (legacy migration) or ``"prior"`` (concrete conversion).
    """
    body: list[dict] = []
    prior: str | None = None
    first_logical: str | None = None
    for phase in _LEGACY_PHASES:
        spec = loop.get(phase)
        if not isinstance(spec, dict):
            continue
        where = f"顶层 legacy loop.{phase}"
        logical_kind = "decision" if phase == "decide" else "task"
        node: dict = {
            "logical_step_id": phase,
            "kind": logical_kind,
            "title": _conv_text(spec.get("title"), where=f"{where} 的 title")
            or phase,
            "meeple_slot": resolve_slot(spec, phase, where),
            "entry": _conv_list(spec.get("entry"), where=f"{where} 的 entry"),
            "acceptance": _conv_list(
                spec.get("acceptance"), where=f"{where} 的 acceptance"),
            "depends_on": [prior] if prior else [],
        }
        instructions = _conv_text(
            spec.get("instructions"), where=f"{where} 的 instructions")
        if instructions:
            node["instructions"] = instructions
        if "subagent_hint" in spec:
            node["subagent_hint"] = bool(spec.get("subagent_hint"))
        if apply_review is not None:
            apply_review(node, spec, where)
        _copy_decision_meta(node, spec, kind=logical_kind)
        if logical_kind == "decision":
            if spec.get("on_reject"):
                node["on_reject"] = _conv_list(
                    spec.get("on_reject"), where=f"{where} 的 on_reject")
            elif decision_reject == "first":
                if not first_logical:
                    raise ConflictError(
                        f"{where} 没有可打回的上游阶段；"
                        "无法生成 v2 decision Logical Step")
                node["on_reject"] = [first_logical]
                warnings.append(
                    f"{where} 未声明打回目标，已默认打回 {first_logical}；请确认")
            else:
                if not prior:
                    raise ConflictError(
                        f"{where} 缺少可打回的上游阶段")
                node["on_reject"] = [prior]
                warnings.append(
                    f"{where} 未声明打回目标，已默认打回上游 {prior}")
            raw_max_rework = spec.get("max_rework")
            if raw_max_rework is None:
                raw_max_rework = UNLIMITED_REWORK
            try:
                node["max_rework"] = int(raw_max_rework)
            except (TypeError, ValueError):
                raise ConflictError(
                    f"{where} 的 max_rework 必须是整数") from None
        body.append(node)
        prior = phase
        first_logical = first_logical or phase
    return body


def migrate_legacy_template(definition: dict, *,
                            warnings: list[str] | None = None) -> dict:
    """Best-effort v1 role_slot template -> v2 Meeple template.

    Legacy ``bound_role`` becomes a ``default_role`` suggestion; it is not a
    template Role. The top-level six-phase legacy loop is converted into a v2
    loop step whose ``body`` holds the Logical Steps, and ``plan_slices``
    becomes ``split_plan`` (the loop producer). Anything v2 cannot represent is
    reported through ``warnings`` instead of being silently dropped.

    The source definition is never mutated, so a failed migration cannot damage
    the stored v1 template.
    """
    warn = warnings if warnings is not None else []
    if not isinstance(definition, dict):
        raise ConflictError("模板 definition 必须是对象")
    if definition.get("schema_version") == 2:
        raise ConflictError("template is already v2（已经是 v2 模板）")

    slots: list[dict] = []
    slots_by_key: dict[str, dict] = {}

    def add_slot(key: str, label: str, raw: dict | None = None) -> str:
        if not key or not MEEPLE_RE.match(key):
            raise ConflictError(f"无法把 legacy Meeple {key!r} 转换为 v2 meeple_key")
        if key in slots_by_key:
            return key
        slot: dict = {"meeple_key": key, "label": label or key}
        raw = raw or {}
        if raw.get("description"):
            slot["description"] = str(raw["description"])
        default_role = raw.get("bound_role") or raw.get("default_role")
        if default_role:
            default_role = str(default_role).strip()
            slot["default_role"] = default_role
            slot["suggested_roles"] = [default_role]
            warn.append(
                f"Meeple {key} 的 legacy 默认角色 {default_role} 已迁移为 "
                "default_role 建议；最终绑定仍需工作流层 meeple_role_binding 确认")
        elif raw.get("suggested_roles"):
            slot["suggested_roles"] = [str(item) for item in raw["suggested_roles"]
                                       if str(item).strip()]
        slots_by_key[key] = slot
        slots.append(slot)
        return key

    for raw in definition.get("role_slots") or []:
        if not isinstance(raw, dict):
            continue
        old_key = str(raw.get("key") or "").strip()
        key = _legacy_meeple_key(old_key)
        if key in slots_by_key:
            raise ConflictError(
                f"legacy Meeple key {old_key!r} 迁移后与已有 {key} 冲突")
        add_slot(key, str(raw.get("label") or old_key or key), raw)

    def slot_for(ref, *, where: str) -> str:
        key = _legacy_meeple_key(ref)
        if not key:
            raise ConflictError(f"{where} 缺少 role_slot，无法迁移到 v2")
        if key not in slots_by_key:
            add_slot(key, key)
            warn.append(
                f"{where} 引用的 {key} 未在 role_slots 声明，已补一个空 Meeple；"
                "请确认 label 与默认角色")
        return key

    raw_steps = definition.get("steps") or []
    if not isinstance(raw_steps, list):
        raise ConflictError("template steps 必须是数组")
    steps: list[dict] = []
    step_ids: set[str] = set()
    prior_id: str | None = None
    for index, raw in enumerate(raw_steps):
        if not isinstance(raw, dict):
            raise ConflictError(f"步骤 steps[{index}] 必须是对象")
        sid = str(raw.get("step_id") or raw.get("id") or "").strip()
        if not sid:
            raise ConflictError("步骤缺少 id/step_id，无法迁移到 v2")
        if sid in step_ids:
            raise ConflictError(f"重复步骤 id {sid!r}，无法迁移到 v2")
        raw_kind = str(raw.get("kind") or "task").strip()
        if raw_kind not in _LEGACY_STEP_KINDS:
            raise ConflictError(
                f"步骤 {sid} 的 kind {raw_kind!r} 无法迁移到 v2 模板")
        kind = _LEGACY_STEP_KINDS[raw_kind]
        node: dict = {
            "step_id": sid,
            "kind": kind,
            "title": str(raw.get("title") or sid),
            "meeple_slot": slot_for(raw.get("role_slot"), where=f"步骤 {sid}"),
            "entry": _conv_list(raw.get("entry"), where=f"步骤 {sid} 的 entry"),
            "acceptance": _conv_list(raw.get("acceptance"),
                                     where=f"步骤 {sid} 的 acceptance"),
            "depends_on": _conv_list(raw.get("depends_on"),
                                     where=f"步骤 {sid} 的 depends_on"),
        }
        instructions = _conv_text(raw.get("instructions"),
                                  where=f"步骤 {sid} 的 instructions")
        if instructions:
            node["instructions"] = instructions
        if "subagent_hint" in raw:
            node["subagent_hint"] = bool(raw.get("subagent_hint"))
        if raw.get("gate") is True:
            node["gate"] = True
        reviewer = raw.get("verifier_slot") or raw.get("reviewer_slot")
        if reviewer:
            node["verifier_meeple"] = slot_for(
                reviewer, where=f"步骤 {sid} 的 reviewer")
        _copy_decision_meta(node, raw, kind=kind)
        if kind == "decision":
            _ensure_decision_edges(
                node, raw, prior_id=prior_id, warnings=warn,
                where=f"步骤 {sid}")
        if raw.get("contract"):
            warn.append(
                f"步骤 {sid} 的 legacy contract 未写入 v2 模板（v2 不承载该字段）")
        steps.append(node)
        step_ids.add(sid)
        prior_id = sid

    legacy_loop = definition.get("loop")
    if legacy_loop is not None:
        if not isinstance(legacy_loop, dict):
            raise ConflictError("legacy loop 必须是对象")
        producer = str(legacy_loop.get("from") or "").strip()
        if not producer:
            plans = [step["step_id"] for step in steps
                     if step.get("kind") == "split_plan"]
            if len(plans) == 1:
                producer = plans[0]
                warn.append(
                    f"legacy loop 未声明 from，已默认使用切片计划步骤 {producer}")
            else:
                raise ConflictError(
                    "顶层 legacy loop 缺少 from（plan_slices 生产者步骤），"
                    "无法确定 v2 split_plan_producer_step_id")
        if producer not in step_ids:
            raise ConflictError(
                f"顶层 legacy loop.from {producer!r} 不存在，无法迁移到 v2 模板")
        body = _convert_legacy_loop_body(
            legacy_loop,
            resolve_slot=lambda spec, _phase, where: slot_for(
                spec.get("role_slot") or spec.get("role"), where=where),
            warnings=warn,
            decision_reject="first",
        )
        if not (2 <= len(body) <= 6):
            raise ConflictError(
                f"顶层 legacy loop 只能提供 {len(body)} 个阶段；"
                "v2 模板的 loop.body 需要 2–6 个 Logical Step")
        loop_id = "LOOP"
        suffix = 2
        while loop_id in step_ids:
            loop_id = f"LOOP{suffix}"
            suffix += 1
        step_ids.add(loop_id)
        steps.append({
            "step_id": loop_id,
            "kind": "loop",
            "title": str(legacy_loop.get("title") or "交付循环"),
            "depends_on": [producer],
            "split_plan_producer_step_id": producer,
            "loop": {
                "loop_key": f"L{loop_id}",
                "loop_kind": "delivery",
                "body": body,
            },
        })
        warn.append(
            "已把顶层 legacy 六阶段 loop 转换为 v2 loop step；"
            "请确认 Logical Step 顺序、Meeple 与 decision 打回目标")

    if definition.get("feedback_rules"):
        warn.append(
            "源 v1 模板的 feedback_rules 未写入 v2 模板（模板层不承载反馈规则）")
    if definition.get("verification"):
        warn.append(
            "源 v1 模板的 verification 验证矩阵未写入 v2 模板（任务特定）")
    return {
        "schema_version": 2,
        "meeple_slots": slots,
        "steps": steps,
    }


# ---- #274: canonical concrete workflow tree -> v2 template -----------------
#
# The conversion is a one-way copy into a v2 template. Pending workflow drafts
# stay read-only: nothing here writes back to the concrete tree. Anything that
# cannot be represented in v2 (artifact cycles, literal cycle lists, nested
# loops) fails loudly instead of silently degrading to v1.

_CONCRETE_STEP_KINDS = {
    "task": "flat",
    "flat": "flat",
    "split_plan": "split_plan",
    "plan_slices": "split_plan",
    "decision": "decision",
}


class _MeepleMapper:
    """Stable Role -> Meeple slot mapping; one slot per concrete role."""

    def __init__(self) -> None:
        self.role_to_key: dict[str, str] = {}
        self.key_to_role: dict[str, str] = {}
        self.slots: list[dict] = []

    def key_for(self, role: str, *, where: str) -> str:
        role = str(role or "").strip()
        if not role:
            raise ConflictError(f"{where} 缺少 role，无法转换为 Meeple")
        existing = self.role_to_key.get(role)
        if existing:
            return existing
        slug = re.sub(r"[^a-z0-9]+", "_", role.strip().lower()).strip("_") or "role"
        if slug.startswith("meeple_"):
            slug = slug[len("meeple_"):]
        base = f"meeple_{slug}"
        key = base
        suffix = 2
        while key in self.key_to_role and self.key_to_role[key] != role:
            key = f"{base}_{suffix}"
            suffix += 1
        self.key_to_role[key] = role
        self.role_to_key[role] = key
        self.slots.append({
            "meeple_key": key,
            "label": role,
            "default_role": role,
        })
        return key


def _conv_text(value, *, where: str) -> str:
    if value is None:
        return ""
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        return str(value).strip()
    raise ConflictError(f"{where} 必须是字符串")


def _conv_list(value, *, where: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    raise ConflictError(f"{where} 必须是字符串数组")


def _conv_role(spec) -> str:
    if not isinstance(spec, dict):
        return ""
    return str(spec.get("role") or spec.get("role_slug") or "").strip()


def _conv_review_role(spec) -> str:
    for field in ("verifier", "reviewer", "verifier_role", "reviewer_role"):
        value = spec.get(field)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _copy_decision_meta(node: dict, raw: dict, *, kind: str = "task") -> None:
    values = _compiled_decision_meta(raw, kind=kind)
    for field in DECISION_META_FIELDS:
        if field in raw and raw[field] is not None:
            node[field] = values[field]


def _apply_review(node: dict, raw: dict, mapper: _MeepleMapper, *,
                  where: str) -> None:
    if "gate" in raw and raw.get("gate") is not None:
        node["gate"] = bool(raw.get("gate"))
    reviewer = _conv_review_role(raw)
    if reviewer:
        node["verifier_meeple"] = mapper.key_for(
            reviewer, where=f"{where} 的 reviewer/verifier")


def _ensure_decision_edges(node: dict, raw: dict, *,
                           prior_id: str | None, warnings: list[str],
                           where: str) -> None:
    """v2 decision steps require depends_on + on_reject.

    Concrete decisions (notably the current pending draft's S5) may omit both.
    Fill them from the linear predecessor so the decision kind survives
    conversion; report it instead of silently dropping the decision.
    """
    if raw.get("on_reject") is not None:
        node["on_reject"] = _conv_list(raw.get("on_reject"),
                                       where=f"{where} 的 on_reject")
    if raw.get("max_rework") is not None:
        try:
            node["max_rework"] = int(raw.get("max_rework"))
        except (TypeError, ValueError):
            raise ConflictError(f"{where} 的 max_rework 必须是整数") from None
    depends = node.get("depends_on") or []
    if not depends:
        if not prior_id:
            raise ConflictError(
                f"{where} 是 decision，但既没有 depends_on 也没有上游步骤可补")
        depends = [prior_id]
        node["depends_on"] = depends
        warnings.append(
            f"{where} 是 decision 但缺少 depends_on，已默认依赖上一步 {prior_id}")
    if not (node.get("on_reject") or []):
        target = str(depends[0]).strip()
        if not target:
            raise ConflictError(f"{where} 是 decision，但缺少可用的 on_reject 目标")
        node["on_reject"] = [target]
        warnings.append(
            f"{where} 是 decision 但缺少 on_reject，已默认打回上游 {target}")
    node.setdefault("max_rework", UNLIMITED_REWORK)


def _convert_logical(raw: dict, mapper: _MeepleMapper, warnings: list[str], *,
                     step_id: str, prior_id: str | None) -> dict:
    if isinstance(raw.get("loop"), dict):
        raise ConflictError(
            f"步骤 {step_id} 的 Logical Step 含嵌套 loop；v2 模板不支持嵌套 loop")
    lid = _conv_text(raw.get("logical_step_id") or raw.get("id"),
                     where=f"步骤 {step_id} 的 Logical Step id")
    if not lid:
        raise ConflictError(f"步骤 {step_id} 的 Logical Step 缺少 id")
    kind = _conv_text(raw.get("kind") or "task",
                      where=f"Logical Step {step_id}.{lid} 的 kind")
    if kind not in LOGICAL_STEP_KINDS:
        raise ConflictError(
            f"Logical Step {step_id}.{lid} 的 kind {kind!r} 必须是 task|decision")
    where = f"Logical Step {step_id}.{lid}"
    node: dict = {
        "logical_step_id": lid,
        "kind": kind,
        "title": _conv_text(raw.get("title"), where=f"{where} 的 title") or lid,
        "meeple_slot": mapper.key_for(_conv_role(raw), where=where),
        "entry": _conv_list(raw.get("entry"), where=f"{where} 的 entry"),
        "acceptance": _conv_list(raw.get("acceptance"),
                                 where=f"{where} 的 acceptance"),
        "depends_on": _conv_list(raw.get("depends_on"),
                                 where=f"{where} 的 depends_on"),
    }
    instructions = _conv_text(raw.get("instructions"),
                              where=f"{where} 的 instructions")
    if instructions:
        node["instructions"] = instructions
    if "subagent_hint" in raw:
        node["subagent_hint"] = bool(raw.get("subagent_hint"))
    _apply_review(node, raw, mapper, where=where)
    _copy_decision_meta(node, raw, kind=kind)
    _copy_template_contract_fields(
        node, raw, mapper, where=where,
        node_role=str(raw.get("role") or raw.get("role_slug") or "").strip())
    if kind == "decision":
        _ensure_decision_edges(
            node, raw, prior_id=prior_id, warnings=warnings, where=where)
    return node


def _producer_from_cycles(cycles, *, step_id: str) -> str:
    if isinstance(cycles, dict):
        from_step = _conv_text(cycles.get("from_step"),
                               where=f"步骤 {step_id} 的 cycles.from_step")
        if from_step:
            if cycles.get("artifact") or cycles.get("draft") or cycles.get("from"):
                raise ConflictError(
                    f"步骤 {step_id} 的 loop.cycles 同时声明了 from_step 与 "
                    "artifact 来源；请只保留一个 cycles 来源")
            return from_step
        artifact = _conv_text(
            cycles.get("artifact") or cycles.get("draft") or cycles.get("from"),
            where=f"步骤 {step_id} 的 cycles 来源")
        if artifact:
            raise ConflictError(
                f"步骤 {step_id} 的 loop.cycles 使用 artifact 引用 {artifact!r}；"
                "artifact 切片需运行时展开，无法静态转换为 v2 模板。"
                "请先确定切片，或改用 cycles: {from_step: <plan_slices 步骤 id>}。")
        raise ConflictError(
            f"步骤 {step_id} 的 loop.cycles 未指定来源；"
            "v2 模板需要 cycles: {from_step: <plan_slices 步骤 id>}")
    if isinstance(cycles, list):
        raise ConflictError(
            f"步骤 {step_id} 的 loop.cycles 是预置 cycle 列表；v2 模板不预生成 "
            "cycle 实例，请改用 cycles: {from_step: <plan_slices 步骤 id>}。")
    raise ConflictError(
        f"步骤 {step_id} 缺少 loop.cycles；v2 模板需要 "
        "cycles: {from_step: <plan_slices 步骤 id>}")


def _convert_loop_step(raw: dict, sid: str, loop: dict,
                       mapper: _MeepleMapper, warnings: list[str]) -> dict:
    body = loop.get("body")
    if not isinstance(body, list):
        raise ConflictError(f"步骤 {sid} 的 loop.body 必须是数组")
    if not (2 <= len(body) <= 6):
        raise ConflictError(
            f"步骤 {sid} 的 loop.body 有 {len(body)} 个 Logical Step；"
            "v2 模板要求 2–6 个")
    producer = _producer_from_cycles(loop.get("cycles"), step_id=sid)
    loop_kind = _conv_text(loop.get("loop_kind") or loop.get("kind") or "delivery",
                           where=f"步骤 {sid} 的 loop.kind")
    if loop_kind not in LOOP_KINDS:
        raise ConflictError(
            f"步骤 {sid} 的 loop.kind {loop_kind!r} 非法；"
            "必须是 " + ", ".join(sorted(LOOP_KINDS)))
    logical_steps: list[dict] = []
    prior: str | None = None
    for index, item in enumerate(body):
        if not isinstance(item, dict):
            raise ConflictError(f"步骤 {sid} 的 loop.body[{index}] 必须是对象")
        logical = _convert_logical(
            item, mapper, warnings, step_id=sid, prior_id=prior)
        logical_steps.append(logical)
        prior = logical["logical_step_id"]
    title = _conv_text(raw.get("title"), where=f"步骤 {sid} 的 title") or sid
    node: dict = {
        "step_id": sid,
        "kind": "loop",
        "title": title,
        "entry": _conv_list(raw.get("entry"), where=f"步骤 {sid} 的 entry"),
        "acceptance": _conv_list(raw.get("acceptance"),
                                 where=f"步骤 {sid} 的 acceptance"),
        "depends_on": _conv_list(raw.get("depends_on"),
                                 where=f"步骤 {sid} 的 depends_on"),
        "split_plan_producer_step_id": producer,
        "loop": {
            "loop_key": f"L{sid}",
            "loop_kind": loop_kind,
            "body": logical_steps,
        },
    }
    instructions = _conv_text(raw.get("instructions"),
                              where=f"步骤 {sid} 的 instructions")
    if instructions:
        node["instructions"] = instructions
    return node


def _convert_step(raw: dict, mapper: _MeepleMapper, warnings: list[str], *,
                  prior_id: str | None) -> dict:
    sid = _conv_text(raw.get("id") or raw.get("step_id"),
                     where="concrete workflow step id")
    if not sid:
        raise ConflictError("concrete workflow step 缺少 id")
    if isinstance(raw.get("loop"), dict):
        return _convert_loop_step(raw, sid, raw["loop"], mapper, warnings)
    raw_kind = _conv_text(raw.get("kind") or "task",
                          where=f"步骤 {sid} 的 kind")
    if raw_kind not in _CONCRETE_STEP_KINDS:
        raise ConflictError(
            f"步骤 {sid} 的 kind {raw_kind!r} 无法转换为 v2 模板")
    kind = _CONCRETE_STEP_KINDS[raw_kind]
    node: dict = {
        "step_id": sid,
        "kind": kind,
        "title": _conv_text(raw.get("title"), where=f"步骤 {sid} 的 title") or sid,
        "meeple_slot": mapper.key_for(_conv_role(raw), where=f"步骤 {sid}"),
        "entry": _conv_list(raw.get("entry"), where=f"步骤 {sid} 的 entry"),
        "acceptance": _conv_list(raw.get("acceptance"),
                                 where=f"步骤 {sid} 的 acceptance"),
        "depends_on": _conv_list(raw.get("depends_on"),
                                 where=f"步骤 {sid} 的 depends_on"),
    }
    instructions = _conv_text(raw.get("instructions"),
                              where=f"步骤 {sid} 的 instructions")
    if instructions:
        node["instructions"] = instructions
    if "subagent_hint" in raw:
        node["subagent_hint"] = bool(raw.get("subagent_hint"))
    _apply_review(node, raw, mapper, where=f"步骤 {sid}")
    _copy_decision_meta(node, raw, kind=kind)
    _copy_template_contract_fields(
        node, raw, mapper, where=f"步骤 {sid}",
        node_role=str(raw.get("role") or raw.get("role_slug") or "").strip())
    if kind == "decision":
        _ensure_decision_edges(
            node, raw, prior_id=prior_id, warnings=warnings,
            where=f"步骤 {sid}")
    return node


def _convert_legacy_loop(loop: dict, mapper: _MeepleMapper,
                         warnings: list[str], ids: set[str]) -> dict:
    producer = _conv_text(loop.get("from"),
                          where="顶层 legacy loop.from")
    if not producer:
        raise ConflictError(
            "顶层 legacy loop 缺少 from（plan_slices 生产者步骤）；"
            "无法确定 v2 的 split_plan_producer_step_id")
    base = "LOOP"
    sid = base
    suffix = 2
    while sid in ids:
        sid = f"{base}{suffix}"
        suffix += 1
    ids.add(sid)
    phase_roles = {
        phase: _conv_role(loop.get(phase))
        for phase in _LEGACY_PHASES
    }
    fallback = {
        "scope": phase_roles["scope"] or phase_roles["decide"],
        "execute": phase_roles["execute"],
        "verify": phase_roles["verify"],
        "fix": phase_roles["fix"] or phase_roles["execute"],
        "verify2": phase_roles["verify2"] or phase_roles["verify"],
        "decide": phase_roles["decide"],
    }
    def resolve_slot(spec, phase: str, where: str) -> str:
        role = _conv_role(spec) or fallback[phase]
        if not role:
            raise ConflictError(f"{where} 缺少 role")
        return mapper.key_for(role, where=where)

    body = _convert_legacy_loop_body(
        loop,
        resolve_slot=resolve_slot,
        warnings=warnings,
        decision_reject="prior",
        apply_review=lambda node, spec, where: _apply_review(
            node, spec, mapper, where=where),
    )
    if not (2 <= len(body) <= 6):
        raise ConflictError(
            f"顶层 legacy loop 只能提供 {len(body)} 个阶段；"
            "v2 模板的 loop.body 需要 2–6 个 Logical Step")
    warnings.append(
        "已把顶层 legacy 六阶段 loop 转换为 v2 loop step；"
        "请确认 body 顺序与角色，再在 v2 工作台调整。")
    return {
        "step_id": sid,
        "kind": "loop",
        "title": _conv_text(loop.get("title"), where="顶层 legacy loop.title")
        or "交付循环",
        "depends_on": [producer],
        "split_plan_producer_step_id": producer,
        "loop": {
            "loop_key": f"L{sid}",
            "loop_kind": "delivery",
            "body": body,
        },
    }


def _contains_legacy_accepts_task(value) -> bool:
    if isinstance(value, dict):
        if value.get("accepts_task") is not None:
            return True
        return any(_contains_legacy_accepts_task(item)
                   for item in value.values())
    if isinstance(value, list):
        return any(_contains_legacy_accepts_task(item) for item in value)
    return False


def concrete_to_template_v2(definition: dict, *,
                            warnings: list[str] | None = None) -> dict:
    """Convert a concrete workflow tree into a canonical v2 template.

    Preserves step-level ``loop.body`` Logical Steps, ``cycles.from_step`` as
    the split-plan producer, Role -> stable Meeple slots (with ``default_role``),
    entry/acceptance/depends_on, gate/reviewer and decision metadata.

    Raises :class:`ConflictError` for shapes v2 cannot represent (artifact or
    literal cycles, nested loops, missing roles). It never falls back to v1.
    """
    if not isinstance(definition, dict):
        raise ConflictError("workflow definition 必须是对象")
    if _contains_legacy_accepts_task(definition):
        raise ConflictError(
            "accepts_task has been removed; use an independent verifier_role "
            "and human final review")
    warn = warnings if warnings is not None else []
    raw_steps = definition.get("steps")
    if not isinstance(raw_steps, list):
        raw_steps = (definition.get("children")
                     if isinstance(definition.get("children"), list) else [])
    mapper = _MeepleMapper()
    steps: list[dict] = []
    ids = {
        _conv_text(raw.get("id") or raw.get("step_id"),
                   where="concrete workflow step id")
        for raw in raw_steps if isinstance(raw, dict)
    }
    ids.discard("")
    prior: str | None = None
    for index, raw in enumerate(raw_steps):
        if not isinstance(raw, dict):
            raise ConflictError(f"concrete workflow steps[{index}] 必须是对象")
        step = _convert_step(raw, mapper, warn, prior_id=prior)
        steps.append(step)
        prior = step["step_id"]
    legacy_loop = definition.get("loop")
    if isinstance(legacy_loop, dict):
        steps.append(_convert_legacy_loop(legacy_loop, mapper, warn, ids))
    if not steps:
        raise ConflictError("concrete workflow 没有可转换的步骤")
    for step in steps:
        producer = str(step.get("split_plan_producer_step_id") or "").strip()
        if producer and producer not in ids:
            raise ConflictError(
                f"步骤 {step['step_id']} 的 split_plan producer {producer!r} "
                "不存在；请先转换/保留对应的 plan_slices 步骤")
    for field in ("verification", "feedback_rules", "knowledge_repos"):
        if definition.get(field):
            warn.append(f"源 workflow 的 {field} 未写入 v2 模板（任务特定或不属于模板层）")
    return {
        "schema_version": 2,
        "meeple_slots": mapper.slots,
        "steps": steps,
    }
