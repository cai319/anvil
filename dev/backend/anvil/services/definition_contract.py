"""DefinitionContract: single owner for decision/step metadata rules.

The module owns field constants, legal value sets, structured validation,
defaults and normalization for workflow step / loop-body decision metadata.
Callers adapt the structured issues to their existing error surfaces:

- ``template_v2`` keeps its issue-list codes/messages;
- ``workflow_definition.normalize`` / ``loop`` keep their ``ConflictError``
  text and error priority;
- loop bodies additionally forbid ``gate: true``.

It also owns the single DB projection mapping normalized decision/step metadata
to ``workflow_steps`` columns, shared by workflow creation and slice-plan/loop
expansion write paths.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..util import ConflictError, jdumps

DECISION_AUTHORITIES = frozenset({"", "ai", "human", "joint"})
RISK_LEVELS = frozenset({"normal", "high", "critical"})
DECISION_OPTION_DECISIONS = frozenset({"approve", "reject", "escalate"})

# Canonical metadata owned by the contract. Keep the historical leading order so
# template output/read models remain stable, with the newer fields appended.
DECISION_META_FIELDS = (
    "decision_authority", "risk_level", "reversible", "decision_question",
    "decision_options", "escalate", "evidence_required", "scope_paths",
    "subagent_hint",
)

# Canonical metadata key -> ``workflow_steps`` DB column. Order follows the
# column order historically used by the workflow create INSERT so diff/audit
# output stays recognizable.
WORKFLOW_STEP_METADATA_FIELDS = (
    ("decision_authority", "decision_authority"),
    ("risk_level", "risk_level"),
    ("reversible", "reversible"),
    ("escalate", "escalate_json"),
    ("decision_question", "decision_question"),
    ("decision_options", "decision_options_json"),
    ("evidence_required", "evidence_required"),
    ("scope_paths", "scope_paths_json"),
    ("subagent_hint", "subagent_hint"),
    ("artifact", "artifact_json"),
)

WORKFLOW_STEP_METADATA_COLUMNS = tuple(
    column for _field, column in WORKFLOW_STEP_METADATA_FIELDS)

ACCEPTS_TASK_FIELD = "accepts_task"


@dataclass(frozen=True)
class MetadataResult:
    """Normalized metadata values plus structured validation issues."""

    values: dict[str, Any] = field(default_factory=dict)
    issues: list[dict] = field(default_factory=list)


def _issue(*, code: str, message: str, path: str, node_id: Any, field: str,
           value: Any, reason: str | None = None,
           index: int | None = None) -> dict:
    issue = {
        "severity": "error",
        "code": code,
        "message": message,
        "path": path,
        "node_id": node_id,
        "field": field,
        "value": value,
    }
    if reason is not None:
        issue["reason"] = reason
    if index is not None:
        issue["index"] = index
    return issue


def hint_flag(value: Any) -> tuple[bool, bool]:
    """Parse a subagent hint into ``(normalized_bool, valid)``.

    JSON booleans are canonical; historical internal callers also emit 0/1.
    """
    if value is None:
        return False, True
    if isinstance(value, bool):
        return value, True
    if isinstance(value, int) and value in (0, 1):
        return bool(value), True
    return False, False


def parse_hint_flag(value: Any, *, where: str) -> int:
    """Adapter helper preserving the legacy ``_hint_flag`` error surface."""
    normalized, valid = hint_flag(value)
    if not valid:
        raise ConflictError(
            f"{where}.subagent_hint must be a JSON boolean (true|false)")
    return 1 if normalized else 0


def _text_list(value: Any, *, field_name: str, label: str, path: str,
               node_id: Any, code: str, non_list_message: str,
               item_message: str) -> tuple[list[str], list[dict]]:
    issues: list[dict] = []
    if value is None:
        return [], issues
    if not isinstance(value, list):
        issues.append(_issue(
            code=code, message=non_list_message, path=path, node_id=node_id,
            field=field_name, value=value, reason="not_list"))
        return [], issues
    out: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            issues.append(_issue(
                code=code, message=item_message, path=path, node_id=node_id,
                field=field_name, value=item, reason="bad_item", index=index))
            continue
        out.append(item.strip())
    return out, issues


def check_metadata(node: Any, *, kind: str = "task",
                   in_loop_body: bool = False,
                   label: str | None = None,
                   path: str | None = None,
                   node_id: Any = None) -> MetadataResult:
    """Validate and normalize all decision/step metadata on ``node``.

    Returns canonical values (defaults applied, strings trimmed/lowered) and
    structured error issues. Never mutates ``node``.
    """
    if not isinstance(node, dict):
        node = {}
    is_decision = str(kind or "task") == "decision"
    location = path or label or "metadata"
    text_label = label or path or "step"
    issues: list[dict] = []

    # ---- gate (shared review metadata; loop bodies forbid true) -----------
    raw_gate = node.get("gate")
    if raw_gate is not None and not isinstance(raw_gate, bool):
        issues.append(_issue(
            code="invalid_gate",
            message=f"{text_label} 的 gate 必须是布尔值",
            path=location, node_id=node_id, field="gate", value=raw_gate,
            reason="not_bool"))
    gate_is_true = raw_gate is True
    if gate_is_true and in_loop_body:
        issues.append(_issue(
            code="loop_body_gate",
            message=(
                f"{text_label} 位于 loop body，不能设置 gate=true；"
                "人工审核由最终 task review 承担"),
            path=location, node_id=node_id, field="gate", value=raw_gate,
            reason="loop_body"))

    # ---- decision_authority ------------------------------------------------
    raw_authority = node.get("decision_authority")
    authority = ""
    authority_valid = True
    if raw_authority is None:
        authority = ""
    elif not isinstance(raw_authority, str):
        authority_valid = False
        issues.append(_issue(
            code="invalid_decision_authority",
            message=f"{text_label} 的 decision_authority 必须是 ai|human|joint 或留空",
            path=location, node_id=node_id, field="decision_authority",
            value=raw_authority, reason="not_string"))
        authority = ""
    else:
        authority = raw_authority.strip().lower()
        if authority not in DECISION_AUTHORITIES:
            authority_valid = False
            issues.append(_issue(
                code="invalid_decision_authority",
                message=(
                    f"{text_label} 的 decision_authority 必须是 "
                    "ai|human|joint 或留空"),
                path=location, node_id=node_id, field="decision_authority",
                value=raw_authority, reason="not_allowed"))
            authority = ""
    explicit_ai = authority_valid and authority == "ai"
    if authority_valid and is_decision and not authority:
        authority = "ai"

    # ---- risk_level --------------------------------------------------------
    raw_risk = node.get("risk_level")
    risk = "normal"
    if raw_risk is None:
        risk = "normal"
    elif not isinstance(raw_risk, str):
        issues.append(_issue(
            code="invalid_risk_level",
            message=f"{text_label} 的 risk_level 必须是 normal|high|critical",
            path=location, node_id=node_id, field="risk_level",
            value=raw_risk, reason="not_string"))
    else:
        risk = raw_risk.strip().lower()
        if risk not in RISK_LEVELS:
            issues.append(_issue(
                code="invalid_risk_level",
                message=f"{text_label} 的 risk_level 必须是 normal|high|critical",
                path=location, node_id=node_id, field="risk_level",
                value=raw_risk, reason="not_allowed"))
            risk = "normal"

    # ---- reversible / evidence_required -----------------------------------
    raw_reversible = node.get("reversible", True)
    if not isinstance(raw_reversible, bool):
        issues.append(_issue(
            code="invalid_reversible",
            message=f"{text_label} 的 reversible 必须是布尔值",
            path=location, node_id=node_id, field="reversible",
            value=raw_reversible, reason="not_bool"))
        reversible = True
    else:
        reversible = raw_reversible

    raw_evidence = node.get("evidence_required", False)
    if not isinstance(raw_evidence, bool):
        issues.append(_issue(
            code="invalid_evidence_required",
            message=f"{text_label} 的 evidence_required 必须是布尔值",
            path=location, node_id=node_id, field="evidence_required",
            value=raw_evidence, reason="not_bool"))
        evidence_required = False
    else:
        evidence_required = raw_evidence

    # ---- escalate ----------------------------------------------------------
    raw_escalate = node.get("escalate")
    escalate, escalate_issues = _text_list(
        raw_escalate, field_name="escalate", label=text_label, path=location,
        node_id=node_id, code="invalid_escalate",
        non_list_message=f"{text_label} 的 escalate 必须是数组",
        item_message=f"{text_label} 的 escalate 必须是字符串数组")
    issues.extend(escalate_issues)

    # ---- decision_options --------------------------------------------------
    raw_options = node.get("decision_options")
    options: list[dict] = []
    if raw_options is not None:
        if not isinstance(raw_options, list):
            issues.append(_issue(
                code="invalid_decision_options",
                message=f"{text_label} 的 decision_options 必须是数组",
                path=location, node_id=node_id, field="decision_options",
                value=raw_options, reason="not_list"))
        else:
            for index, option in enumerate(raw_options):
                if not isinstance(option, dict):
                    issues.append(_issue(
                        code="invalid_decision_option",
                        message=f"{text_label} 的 decision option 必须是对象",
                        path=location, node_id=node_id,
                        field="decision_options", value=option,
                        reason="not_object", index=index))
                    continue
                if str(option.get("decision") or "") not in DECISION_OPTION_DECISIONS:
                    issues.append(_issue(
                        code="invalid_decision_option",
                        message=(
                            f"{text_label} 的 decision option 必须是 "
                            "approve|reject|escalate"),
                        path=location, node_id=node_id,
                        field="decision_options", value=option.get("decision"),
                        reason="invalid_decision", index=index))
                    continue
                options.append(dict(option))

    # ---- decision_question -------------------------------------------------
    raw_question = node.get("decision_question")
    question: str | None = None
    if raw_question is None:
        question = None
    elif not isinstance(raw_question, str):
        issues.append(_issue(
            code="invalid_decision_question",
            message=f"{text_label} 的 decision_question 必须是字符串",
            path=location, node_id=node_id, field="decision_question",
            value=raw_question, reason="not_string"))
    else:
        question = raw_question.strip() or None

    # ---- scope_paths -------------------------------------------------------
    raw_scope = node.get("scope_paths")
    scope_paths, scope_issues = _text_list(
        raw_scope, field_name="scope_paths", label=text_label, path=location,
        node_id=node_id, code="invalid_scope_paths",
        non_list_message=f"{text_label} 的 scope_paths 必须是数组",
        item_message=f"{text_label} 的 scope_paths 必须是字符串数组")
    issues.extend(scope_issues)

    # ---- subagent_hint -----------------------------------------------------
    raw_hint = node.get("subagent_hint")
    hint, hint_valid = hint_flag(raw_hint)
    if not hint_valid:
        issues.append(_issue(
            code="invalid_subagent_hint",
            message=f"{text_label} 的 subagent_hint 必须是布尔值",
            path=location, node_id=node_id, field="subagent_hint",
            value=raw_hint, reason="not_bool"))

    # ---- accepts_task ------------------------------------------------------
    raw_accepts = node.get(ACCEPTS_TASK_FIELD)
    accepts = False
    if in_loop_body and raw_accepts:
        issues.append(_issue(
            code="accepts_task_loop_body",
            message=f"{text_label} 位于 loop body，不能声明 accepts_task",
            path=location, node_id=node_id, field=ACCEPTS_TASK_FIELD,
            value=raw_accepts, reason="loop_body"))
    if raw_accepts is None:
        accepts = False
    elif not isinstance(raw_accepts, bool):
        issues.append(_issue(
            code="accepts_task_boolean",
            message=f"{text_label} 的 accepts_task 必须是布尔值",
            path=location, node_id=node_id, field=ACCEPTS_TASK_FIELD,
            value=raw_accepts, reason="not_bool"))
        accepts = False
    else:
        accepts = raw_accepts
    if accepts:
        if not is_decision:
            issues.append(_issue(
                code="accepts_task_requires_decision",
                message=f"{text_label} 只有 decision 步骤才能声明 accepts_task",
                path=location, node_id=node_id, field=ACCEPTS_TASK_FIELD,
                value=raw_accepts, reason="requires_decision"))
        if authority not in ("human", "joint"):
            issues.append(_issue(
                code="accepts_task_authority",
                message=f"{text_label} 的 accepts_task 需要 human 或 joint authority",
                path=location, node_id=node_id, field=ACCEPTS_TASK_FIELD,
                value=raw_accepts, reason="requires_human_authority"))

    # ---- gate + authority interactions ------------------------------------
    if gate_is_true and explicit_ai:
        issues.append(_issue(
            code="ai_gate",
            message=f"{text_label} 是审核门，不能使用 ai authority",
            path=location, node_id=node_id, field="gate", value=raw_gate,
            reason="gate_ai"))

    # ---- decision-specific restrictions -----------------------------------
    if is_decision:
        if gate_is_true:
            issues.append(_issue(
                code="decision_gate_conflict",
                message=f"{text_label} 是 decision 步骤，不能同时是人工审核门",
                path=location, node_id=node_id, field="gate", value=raw_gate,
                reason="decision_gate"))
        if not reversible and authority == "ai":
            issues.append(_issue(
                code="ai_irreversible_decision",
                message=(
                    f"{text_label} 的 decision 不可逆，不能使用 ai authority"),
                path=location, node_id=node_id, field="reversible",
                value=raw_reversible, reason="ai_irreversible"))
        if risk == "critical" and authority == "ai":
            issues.append(_issue(
                code="ai_critical_decision",
                message=(
                    f"{text_label} 的 decision 风险为 critical，"
                    "不能使用 ai authority"),
                path=location, node_id=node_id, field="risk_level",
                value=raw_risk, reason="ai_critical"))

    values = {
        "decision_authority": authority,
        "risk_level": risk,
        "reversible": reversible,
        "decision_question": question,
        "decision_options": options,
        "escalate": escalate,
        "evidence_required": evidence_required,
        "scope_paths": scope_paths,
        "subagent_hint": hint,
    }
    return MetadataResult(values=values, issues=issues)


def validate_metadata(node: Any, *, kind: str = "task",
                      in_loop_body: bool = False,
                      label: str | None = None,
                      path: str | None = None,
                      node_id: Any = None) -> list[dict]:
    """Structured issues only (convenience adapter over :func:`check_metadata`)."""
    return check_metadata(
        node, kind=kind, in_loop_body=in_loop_body, label=label, path=path,
        node_id=node_id).issues


def normalize_metadata(node: Any, *, kind: str = "task",
                       in_loop_body: bool = False) -> dict:
    """Return canonical metadata values without raising on invalid input.

    Callers that need rejection should use :func:`check_metadata` and inspect
    issues (to keep their own error surface).
    """
    values = check_metadata(
        node, kind=kind, in_loop_body=in_loop_body).values
    return {name: values[name] for name in DECISION_META_FIELDS}


def ensure_valid_metadata(node: Any, *, kind: str = "task",
                          in_loop_body: bool = False,
                          where: str | None = None) -> dict:
    """Raise ``ConflictError`` on the first issue and return normalized values."""
    result = check_metadata(
        node, kind=kind, in_loop_body=in_loop_body,
        label=where, path=where)
    if result.issues:
        raise ConflictError(result.issues[0]["message"])
    return result.values


def _projection_flag(value: Any, *, default: bool) -> int:
    if value is None:
        return 1 if default else 0
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, int) and value in (0, 1):
        return value
    return 1 if default else 0


def _projection_list(value: Any) -> list:
    if isinstance(value, (list, tuple)):
        return list(value)
    return []


def project_workflow_step_metadata(
    metadata: dict[str, Any] | None,
    *,
    kind: str = "task",
    evidence_required: bool | int | None = None,
    subagent_hint: bool | int | None = None,
) -> dict[str, Any]:
    """Project normalized decision/step metadata to ``workflow_steps`` columns.

    ``metadata`` may be raw or normalized; missing/invalid fields fall back to
    the same contract defaults as :func:`check_metadata`. Callers that need
    rejection should validate with :func:`check_metadata` first.
    ``kind="decision"`` defaults an empty authority to ``"ai"``.
    ``evidence_required`` / ``subagent_hint`` allow callers to project their
    effective (post-policy/downgrade) values without mutating the input dict.

    Returns a dict keyed by DB column name; JSON fields are serialized with the
    project's canonical ``jdumps``.
    """
    source = metadata if isinstance(metadata, dict) else {}
    raw_authority = source.get("decision_authority")
    authority = (
        raw_authority.strip().lower() if isinstance(raw_authority, str) else "")
    if authority not in DECISION_AUTHORITIES:
        authority = ""
    if not authority and str(kind or "task") == "decision":
        authority = "ai"

    raw_risk = source.get("risk_level")
    risk = raw_risk.strip().lower() if isinstance(raw_risk, str) else ""
    if risk not in RISK_LEVELS:
        risk = "normal"

    raw_question = source.get("decision_question")
    question = (
        raw_question.strip() or None if isinstance(raw_question, str) else None)

    raw_options = source.get("decision_options")
    options = _projection_list(raw_options)

    raw_artifact = source.get("artifact")
    artifact = raw_artifact if raw_artifact else {}

    computed = {
        "decision_authority": authority,
        "risk_level": risk,
        "reversible": _projection_flag(
            source.get("reversible"), default=True),
        "escalate": jdumps(_projection_list(source.get("escalate"))),
        "decision_question": question,
        "decision_options": jdumps(options),
        "evidence_required": _projection_flag(
            source.get("evidence_required")
            if evidence_required is None else evidence_required,
            default=False),
        "scope_paths": jdumps(_projection_list(source.get("scope_paths"))),
        "subagent_hint": _projection_flag(
            source.get("subagent_hint")
            if subagent_hint is None else subagent_hint,
            default=False),
        "artifact": jdumps(artifact),
    }
    return {
        column: computed[field]
        for field, column in WORKFLOW_STEP_METADATA_FIELDS
    }
