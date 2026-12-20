"""v1.88.0 #472: Template(Meeple) -> Workflow(Role binding) main planning chain.

Cindy's workflow draft may be a canonical v2 Workflow Template
(``meeple_slots`` + Logical Steps referencing ``meeple_slot``) plus exactly one
writable ``meeple_role_binding``. This module validates Meeple coverage and the
single mapping entry point, compiles the template into the concrete workflow
definition used by execution/approval, and carries work content forward.

Legacy concrete workflow drafts (steps with concrete ``role``) and legacy
template fields (``role_slots``/``role_mapping``) remain readable/migratable
only; writing them through the main planning chain is rejected.
"""
from __future__ import annotations

import copy

from ..util import ConflictError

LEGACY_TEMPLATE_WRITE_FIELDS = ("role_slots", "role_slot", "role_mapping")
_PROJECTION_FIELDS = (
    "role", "role_slug", "roles", "role_bindings", "role_slot",
    "execute_role", "verify_role", "reviewer", "reviewer_role",
    "verifier", "verifier_role", "decision_role", "lead_role",
)
_TEMPLATE_CORE_FIELDS = ("schema_version", "meeple_slots", "steps")


def is_template_draft(tree: dict) -> bool:
    """True when a workflow draft carries the v2 Template/Meeple layer.

    A concrete workflow definition compiled by the template studio also has a
    root ``meeple_role_binding``/``template`` block and concrete step roles; that
    is a compiled workflow draft (legacy-compatible), not a raw Template draft.
    """
    if not isinstance(tree, dict):
        return False
    if "meeple_slots" in tree or "role_slots" in tree or "role_mapping" in tree:
        return True
    for step in tree.get("steps") or tree.get("children") or []:
        if not isinstance(step, dict):
            continue
        if "meeple_slot" in step or "role_slot" in step:
            return True
        loop = step.get("loop")
        if isinstance(loop, dict):
            if any(isinstance(item, dict)
                   and ("meeple_slot" in item or "role_slot" in item)
                   for item in (loop.get("body") or [])):
                return True
    return False


def _clone(value):
    return copy.deepcopy(value)


def _projection_error(where: str, key: str) -> ConflictError:
    return ConflictError(
        f"{where} 的 {key} 是编译后的只读投影，不能作为写入口；"
        "请删除该字段，只通过 meeple_role_binding 绑定 Meeple（冲突会被拒绝）")


def _reject_legacy_and_projection(tree: dict) -> None:
    for key in LEGACY_TEMPLATE_WRITE_FIELDS:
        if key in tree:
            raise ConflictError(
                f"legacy template field {key} 仅兼容只读 (read-only); "
                "请使用 meeple_slots / meeple_slot / meeple_role_binding")
    for key in _PROJECTION_FIELDS:
        if key in tree:
            raise _projection_error("template", key)

    for slot in tree.get("meeple_slots") or []:
        if not isinstance(slot, dict):
            continue
        key = str(slot.get("meeple_key") or "meeple")
        for field in _PROJECTION_FIELDS:
            if field in slot:
                raise _projection_error(f"Meeple {key}", field)

    def check_node(node: dict, where: str) -> None:
        for field in _PROJECTION_FIELDS:
            if field in node:
                raise _projection_error(where, field)
        loop = node.get("loop")
        if isinstance(loop, dict):
            for field in _PROJECTION_FIELDS:
                if field in loop:
                    raise _projection_error(f"{where}.loop", field)
            for index, child in enumerate(loop.get("body") or []):
                if isinstance(child, dict):
                    lid = str(child.get("logical_step_id")
                              or child.get("id") or f"#{index + 1}")
                    check_node(child, f"Logical Step {where}.{lid}")

    for index, step in enumerate(tree.get("steps") or []):
        if isinstance(step, dict):
            sid = str(step.get("step_id") or step.get("id")
                      or f"#{index + 1}")
            check_node(step, f"步骤 {sid}")

    for index, cell in enumerate(tree.get("verification") or []):
        if isinstance(cell, dict):
            for key in ("role", "role_slug", "reviewer", "reviewer_role",
                        "verifier", "verifier_role"):
                if key in cell:
                    raise _projection_error(f"verification[{index}]", key)


def _declared_meeple_keys(definition: dict) -> list[str]:
    return [
        str(slot.get("meeple_key"))
        for slot in (definition.get("meeple_slots") or [])
        if isinstance(slot, dict) and str(slot.get("meeple_key") or "").strip()
    ]


def _strict_binding(conn, tree: dict, declared: list[str]) -> dict[str, str]:
    from . import roles as roles_service

    raw = tree.get("meeple_role_binding")
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ConflictError("meeple_role_binding must be an object")
    declared_set = set(declared)
    unknown = sorted(str(key) for key in raw if str(key) not in declared_set)
    if unknown:
        raise ConflictError(
            "meeple_role_binding references unknown Meeple: "
            + ", ".join(unknown))
    missing = [
        key for key in declared
        if not str(raw.get(key) or "").strip()
    ]
    if missing:
        raise ConflictError(
            "every template Meeple must be mapped in meeple_role_binding; "
            "missing: " + ", ".join(missing))
    mapping: dict[str, str] = {}
    for key in declared:
        role = str(raw.get(key) or "").strip()
        if role == "human":
            raise ConflictError(
                f"Meeple {key}: human is actor_type=human, not a role_slug")
        if role.startswith("meeple_"):
            raise ConflictError(
                f"Meeple {key}: role_slug {role!r} must not use meeple_ prefix")
        row = roles_service.get(conn, role)
        if row is None:
            raise ConflictError(
                f"Meeple {key}: role does not exist: {role}")
        if not row.get("enabled", True):
            raise ConflictError(
                f"Meeple {key}: role is disabled: {role}")
        if roles_service.is_onboarding(conn, role):
            raise ConflictError(
                f"Meeple {key}: onboarding assistant cannot execute work: {role}")
        mapping[key] = role
    return mapping


def _validate_and_compile(
    conn, tree: dict, *, source_task: str | None,
    created_by: str, require_subagent_decisions: bool,
    enforce_role_coverage: bool, record_metrics: bool = False,
    strict_text: bool = False,
) -> tuple[dict, dict]:
    from . import clarification
    from . import evidence_contract
    from . import workflow as workflow_service
    from .template_v2 import compile_template_v2, validate_template_v2

    if not isinstance(tree, dict):
        raise ConflictError("workflow draft tree must be an object")
    working = _clone(tree)
    if source_task:
        working = clarification.apply_confirmed_weight(
            conn, source_task, working)
    _reject_legacy_and_projection(working)
    working = evidence_contract.normalize_definition_contracts(
        working, template=True)

    issues = [issue for issue in validate_template_v2(working)
              if issue["severity"] == "error"]
    if issues:
        raise ConflictError("; ".join(
            issue["message"] for issue in issues[:3]))
    declared = _declared_meeple_keys(working)
    mapping = _strict_binding(conn, working, declared)
    working["meeple_role_binding"] = dict(mapping)

    if source_task:
        working = workflow_service.expand_brief_refs(
            conn, source_task, working, strict_text=strict_text)

    logical = {
        "schema_version": 2,
        "meeple_slots": _clone(working.get("meeple_slots") or []),
        "steps": _clone(working.get("steps") or []),
    }
    compiled = compile_template_v2(working, mapping)
    compiled["meeple_role_binding"] = dict(mapping)
    compiled["logical_definition"] = logical
    compiled["template"] = {
        "source": "template_draft",
        "meeple_keys": list(declared),
        "meeple_slots": _clone(working.get("meeple_slots") or []),
        "meeple_role_binding": dict(mapping),
    }

    # #501: a contract-bearing draft reports structured Evidence Contract
    # failures before generic brief gates; contract-less drafts are still
    # enforced below (after brief/structural checks) by validate_definition.
    if evidence_contract.tree_has_contract_fields(compiled):
        try:
            evidence_contract.validate_definition_contracts(
                conn, source_task, compiled, role_mapping=mapping,
                record_metrics=False)
        except ConflictError:
            if record_metrics:
                from . import planning_metrics
                planning_metrics.record_contract_validation(
                    conn, task_id=source_task, source="template_draft",
                    failed=True)
            raise

    if source_task:
        workflow_service.reject_legacy_top_level_loop(
            conn, source_task, compiled)
        clarification.enforce_plan_shape(conn, source_task, compiled)
        workflow_service.enforce_brief_coverage(conn, source_task, compiled)
        workflow_service.enforce_brief_verification(
            conn, source_task, compiled)
    evidence_contract.validate_definition_contracts(
        conn, source_task, compiled, role_mapping=mapping,
        record_metrics=record_metrics, metrics_source="template_draft")
    workflow_service.validate_definition(
        conn, compiled, task_id=source_task,
        require_subagent_decisions=require_subagent_decisions)
    if enforce_role_coverage and source_task:
        workflow_service.validate_role_coverage(
            conn, source_task, compiled)
    return working, compiled


def prepare_workflow_draft(
    conn, tree: dict, *, source_task: str | None = None,
    created_by: str = "human", require_subagent_decisions: bool = False,
    enforce_role_coverage: bool = True, record_metrics: bool = True,
) -> dict:
    """Validate a Template-layer workflow draft and return its canonical tree."""
    working, _compiled = _validate_and_compile(
        conn, tree, source_task=source_task, created_by=created_by,
        require_subagent_decisions=require_subagent_decisions,
        enforce_role_coverage=enforce_role_coverage,
        record_metrics=record_metrics, strict_text=True)
    return working


def compile_workflow_draft(
    conn, tree: dict, *, source_task: str | None = None,
    created_by: str = "human", require_subagent_decisions: bool = False,
    enforce_role_coverage: bool = True, record_metrics: bool = False,
) -> dict:
    """Validate a Template-layer workflow draft and return the compiled Workflow."""
    _working, compiled = _validate_and_compile(
        conn, tree, source_task=source_task, created_by=created_by,
        require_subagent_decisions=require_subagent_decisions,
        enforce_role_coverage=enforce_role_coverage,
        record_metrics=record_metrics)
    return compiled


def register_board_reviewers(conn, task_id: str, definition: dict, *,
                             actor: str = "human") -> list[str]:
    """Register ``reviewer_meeple``-derived board reviewers on issue-board tasks."""
    from . import findings as findings_service
    from . import tasks as tasks_service

    roles = [
        str(role).strip()
        for role in (definition.get("board_reviewer_roles") or [])
        if str(role).strip()
    ]
    if not roles:
        return []
    task = tasks_service.get(conn, task_id) or {}
    if not task.get("issue_board_enabled"):
        return []
    findings_service.add_reviewers(
        conn, task_id, roles, by=f"human:{actor}", source="template")
    return roles
