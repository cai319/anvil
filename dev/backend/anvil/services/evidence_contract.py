"""Planning-time Slice Evidence Contract (#501).

Single owner for structured evidence requirements, candidate policies and
verification contracts declared in Template/Workflow drafts:

- canonical field extraction (``evidence_contract`` / ``verification_contract``
  plus legacy-friendly aliases);
- draft-time hard validation (requirements, acceptance coverage, candidate
  source, independent verifier, no approval bypass fields);
- Evidence Coverage Matrix for plan review and draft approval.

The contract lives in the workflow definition and therefore in the definition
hash / approved revision snapshot. Historical definitions without contracts stay
readable: validation and matrix building only enforce contract rules when the
tree actually declares contract fields.
"""
from __future__ import annotations

import copy
import json
import re
import sqlite3
from typing import Any

from ..util import ConflictError

CONTRACT_VERSION = 1

EVIDENCE_KINDS = ("file", "artifact", "job", "url", "deliverable")
CANDIDATE_KINDS = ("git", "artifact", "manifest")
CANDIDATE_SOURCES = (
    "explicit", "git", "deliverables", "artifacts", "evidence",
    "findings_report",
)
READ_ONLY_SOURCES = ("deliverables", "artifacts", "evidence", "findings_report")

REQUIREMENT_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")

_PLACEHOLDER_TEXTS = frozenset({
    "", "-", "--", "...", "…", "n/a", "na", "none", "null", "tbd", "todo",
    "placeholder", "evidence", "proof", "证据", "相关证据", "相关", "同上",
    "略", "待补充", "待定", "待补充证据", "证据要求", "see above",
    "same as above", "as above", "无", "test", "报告",
})

_FORBIDDEN_CONTRACT_KEYS = frozenset({
    "auto_approve", "auto_approve_human", "auto_pass", "auto_pass_review",
    "auto_accept", "skip_human", "skip_human_review", "skip_review",
    "bypass_review", "bypass_acceptance", "waive_acceptance",
    "ignore_acceptance", "human_gate_bypass",
})

_DEFERRED_BOILERPLATE = (
    "最终人工评审", "人工评审承担", "由人工评审", "人工复核承担",
    "final human review", "human review undertakes", "manual review undertakes",
    "final review undertakes",
)

_READ_ONLY_MARKERS = (
    "read-only", "readonly", "read only", "只读", "audit", "审计",
)

_VERIFY_HINTS = ("verify", "verification", "验证", "复验", "核查", "核对")


def _norm_text(value: Any) -> str:
    return " ".join(str(value or "").split()).strip().lower()


def _acceptance_text(item: Any) -> str:
    if isinstance(item, dict):
        return str(item.get("criterion") or item.get("text") or "").strip()
    return str(item or "").strip()


def _acceptance_texts(node: dict) -> list[str]:
    items = node.get("acceptance") if isinstance(node, dict) else None
    if isinstance(items, str):
        items = [items]
    if not isinstance(items, list):
        return []
    return [text for text in (_acceptance_text(item) for item in items) if text]


def _is_placeholder(text: Any, *, min_len: int = 4) -> bool:
    raw = str(text or "").strip()
    normalized = _norm_text(raw)
    if not normalized or normalized in _PLACEHOLDER_TEXTS:
        return True
    if len(re.sub(r"\s+", "", normalized)) < min_len:
        return True
    return False


def _requirement_deliverables(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, (str, dict)):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        if isinstance(item, str):
            text = item.strip()
        elif isinstance(item, dict):
            text = str(
                item.get("ref") or item.get("path") or item.get("name") or ""
            ).strip()
        else:
            text = ""
        if text and not _is_placeholder(text, min_len=1):
            out.append(text)
    return out


def _step_deliverables(node: dict) -> list[str]:
    raw = node.get("deliverables") if isinstance(node, dict) else None
    if raw is None:
        return []
    if isinstance(raw, (str, dict)):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        if isinstance(item, str):
            text = item.strip()
        elif isinstance(item, dict):
            text = str(
                item.get("ref") or item.get("path") or item.get("name") or ""
            ).strip()
        else:
            text = ""
        if text and not _is_placeholder(text, min_len=1):
            out.append(text)
    return out


def canonical_contract_fields(node: dict) -> dict:
    """Return canonical contract fields present on ``node`` (deep copy).

    Canonical keys are ``evidence_contract`` and ``verification_contract``.
    Authoring aliases ``evidence_requirements`` and top-level ``candidate_policy``
    are folded into ``evidence_contract``.
    """
    if not isinstance(node, dict):
        return {}
    out: dict[str, Any] = {}
    raw_ec = node.get("evidence_contract")
    ec_dict = dict(raw_ec) if isinstance(raw_ec, dict) else None
    reqs = None
    if ec_dict is not None and "requirements" in ec_dict:
        reqs = ec_dict.get("requirements")
    if reqs is None and "evidence_requirements" in node:
        reqs = node.get("evidence_requirements")
    cand = None
    if ec_dict is not None and "candidate_policy" in ec_dict:
        cand = ec_dict.get("candidate_policy")
    if cand is None and "candidate_policy" in node:
        cand = node.get("candidate_policy")
    if ec_dict is not None or reqs is not None or cand is not None:
        merged: dict[str, Any] = dict(ec_dict or {})
        if reqs is not None:
            merged["requirements"] = reqs
        if cand is not None:
            merged["candidate_policy"] = cand
        out["evidence_contract"] = copy.deepcopy(merged)
    if node.get("verification_contract") is not None:
        out["verification_contract"] = copy.deepcopy(
            node.get("verification_contract"))
    return out


def _node_has_contract_fields(node: dict) -> bool:
    if not isinstance(node, dict):
        return False
    return any(key in node and node.get(key) is not None for key in (
        "evidence_contract", "evidence_requirements", "candidate_policy",
        "verification_contract",
    ))


def tree_has_contract_fields(definition: dict) -> bool:
    """Whether a draft/definition declares any evidence/verification contract."""
    if not isinstance(definition, dict):
        return False
    if any(definition.get(key) is not None for key in (
            "evidence_contract", "verification_contract")):
        return True

    def walk(node: Any) -> bool:
        if not isinstance(node, dict):
            return False
        if _node_has_contract_fields(node):
            return True
        loop = node.get("loop")
        if isinstance(loop, dict):
            for child in loop.get("body") or []:
                if walk(child):
                    return True
        for key in ("steps", "children", "slices"):
            items = node.get(key)
            if isinstance(items, list):
                for item in items:
                    if walk(item):
                        return True
        return False

    return walk(definition)


def normalize_definition_contracts(definition: dict, *,
                                   template: bool = False,
                                   role_mapping: dict | None = None) -> dict:
    """Canonicalize authored contract fields in a definition copy.

    Concrete nodes derive ``verification_contract.verifier_role`` from the
    step verifier/role when omitted so the stored definition and definition
    hash carry the full contract. Template nodes keep Meeple refs until compile.
    """
    if not isinstance(definition, dict):
        return definition

    def clean(node: dict) -> None:
        fields = canonical_contract_fields(node)
        if not fields:
            return
        if "evidence_contract" in fields:
            ec = fields["evidence_contract"]
            if isinstance(ec, dict):
                ec.setdefault("contract_version", CONTRACT_VERSION)
            node["evidence_contract"] = ec
        if "verification_contract" in fields:
            vc = fields["verification_contract"]
            if isinstance(vc, dict):
                vc.setdefault("contract_version", CONTRACT_VERSION)
                if not template and not str(vc.get("verifier_role") or "").strip():
                    # Derive only from an explicit verifier declaration; an
                    # implicit verifier uses the verify slice's own role.
                    for key in ("verifier_role", "reviewer", "verifier"):
                        explicit = str(node.get(key) or "").strip()
                        if explicit:
                            vc["verifier_role"] = explicit
                            break
                if template and not str(vc.get("verifier_meeple") or "").strip():
                    meeple = str(node.get("verifier_meeple") or "").strip()
                    if meeple:
                        vc["verifier_meeple"] = meeple
            node["verification_contract"] = vc
        node.pop("evidence_requirements", None)
        if "candidate_policy" in node and isinstance(
                fields.get("evidence_contract"), dict):
            node.pop("candidate_policy", None)

    def walk(items: Any) -> None:
        if not isinstance(items, list):
            return
        for node in items:
            if not isinstance(node, dict):
                continue
            clean(node)
            loop = node.get("loop")
            if isinstance(loop, dict):
                walk(loop.get("body"))

    out = copy.deepcopy(definition)
    walk(out.get("steps"))
    walk(out.get("children"))
    walk(out.get("slices"))
    return out


def _node_explicit_verifier(node: dict, role_mapping: dict) -> str | None:
    vc = canonical_contract_fields(node).get("verification_contract")
    if isinstance(vc, dict):
        for key in ("verifier_role", "verifier_meeple"):
            value = str(vc.get(key) or "").strip()
            if value:
                return role_mapping.get(value, value)
    for key in ("verifier_role", "reviewer", "verifier", "verifier_meeple"):
        value = str(node.get(key) or "").strip()
        if value:
            return role_mapping.get(value, value)
    return None


def _contract_shape_issue(code: str, message: str, path: str) -> dict:
    return {"code": code, "message": message, "path": path}


def _scan_forbidden_keys(value: Any, *, path: str, issues: list[dict]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            name = str(key)
            if name in _FORBIDDEN_CONTRACT_KEYS and item not in (
                    None, False, "", [], {}):
                issues.append(_contract_shape_issue(
                    "contract_bypass_field",
                    f"{path}.{name} is forbidden: workflows must not declare "
                    "automatic human-gate approval or acceptance bypass fields",
                    f"{path}.{name}"))
            _scan_forbidden_keys(item, path=f"{path}.{name}", issues=issues)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _scan_forbidden_keys(item, path=f"{path}[{index}]", issues=issues)


def _parse_kinds(raw: dict, *, path: str, issues: list[dict]) -> list[str]:
    values: list[Any] = []
    if "kinds" in raw and raw.get("kinds") is not None:
        value = raw.get("kinds")
        if isinstance(value, list):
            values.extend(value)
        elif isinstance(value, str):
            values.append(value)
        else:
            issues.append(_contract_shape_issue(
                "invalid_requirement_kind",
                f"{path}.kinds must be a string or a list of evidence kinds "
                f"({', '.join(EVIDENCE_KINDS)})",
                f"{path}.kinds"))
    if "kind" in raw and raw.get("kind") is not None:
        value = raw.get("kind")
        if isinstance(value, list):
            values.extend(value)
        elif isinstance(value, str):
            values.append(value)
        else:
            issues.append(_contract_shape_issue(
                "invalid_requirement_kind",
                f"{path}.kind must be one of {', '.join(EVIDENCE_KINDS)}",
                f"{path}.kind"))
    kinds: list[str] = []
    for value in values:
        kind = str(value or "").strip().lower()
        if kind not in EVIDENCE_KINDS:
            issues.append(_contract_shape_issue(
                "invalid_requirement_kind",
                f"{path}.kind {value!r} is not an allowed evidence kind; "
                f"use one of {', '.join(EVIDENCE_KINDS)}",
                f"{path}.kind"))
            continue
        if kind not in kinds:
            kinds.append(kind)
    if not kinds:
        issues.append(_contract_shape_issue(
            "missing_requirement_kind",
            f"{path}.kind is required; declare the allowed evidence form "
            f"({', '.join(EVIDENCE_KINDS)})",
            f"{path}.kind"))
    return kinds


def _parse_acceptance_refs(raw: Any, *, path: str, issues: list[dict]) -> list[Any]:
    if raw is None:
        issues.append(_contract_shape_issue(
            "missing_acceptance_refs",
            f"{path}.acceptance_refs is required: list the acceptance item(s) "
            "this evidence supports (index or exact acceptance text)",
            f"{path}.acceptance_refs"))
        return []
    if isinstance(raw, (str, int)) and not isinstance(raw, bool):
        raw = [raw]
    if not isinstance(raw, list):
        issues.append(_contract_shape_issue(
            "invalid_acceptance_refs",
            f"{path}.acceptance_refs must be a list of acceptance texts or "
            "1-based indexes",
            f"{path}.acceptance_refs"))
        return []
    refs: list[Any] = []
    for index, item in enumerate(raw):
        if isinstance(item, bool) or not isinstance(item, (str, int)):
            issues.append(_contract_shape_issue(
                "invalid_acceptance_ref",
                f"{path}.acceptance_refs[{index}] must be a non-empty string "
                "or 1-based index",
                f"{path}.acceptance_refs[{index}]"))
            continue
        text = str(item).strip()
        if not text:
            issues.append(_contract_shape_issue(
                "invalid_acceptance_ref",
                f"{path}.acceptance_refs[{index}] must not be empty",
                f"{path}.acceptance_refs[{index}]"))
            continue
        refs.append(item if isinstance(item, int) else text)
    if not refs:
        issues.append(_contract_shape_issue(
            "missing_acceptance_refs",
            f"{path}.acceptance_refs must be non-empty: map the evidence to "
            "at least one acceptance item",
            f"{path}.acceptance_refs"))
    return refs


def _parse_evidence_refs(raw: Any, *, path: str, issues: list[dict]) -> list[dict]:
    if raw is None:
        issues.append(_contract_shape_issue(
            "missing_required_evidence_refs",
            f"{path}.required_evidence_refs is required: list the upstream "
            "evidence requirements this verify checks, e.g. "
            '[{"step_id": "S1", "requirement_id": "E1"}]',
            f"{path}.required_evidence_refs"))
        return []
    if isinstance(raw, (str, dict)):
        raw = [raw]
    if not isinstance(raw, list):
        issues.append(_contract_shape_issue(
            "invalid_required_evidence_refs",
            f"{path}.required_evidence_refs must be a list of "
            '{step_id, requirement_id} references',
            f"{path}.required_evidence_refs"))
        return []
    refs: list[dict] = []
    for index, item in enumerate(raw):
        item_path = f"{path}.required_evidence_refs[{index}]"
        step_id = ""
        requirement_id = ""
        if isinstance(item, dict):
            step_id = str(
                item.get("step_id") or item.get("slice_id")
                or item.get("logical_step_id") or item.get("source")
                or item.get("from") or ""
            ).strip()
            requirement_id = str(
                item.get("requirement_id") or item.get("requirement")
                or item.get("id") or ""
            ).strip()
        elif isinstance(item, str):
            text = item.strip()
            for sep in (":", "#"):
                if sep in text:
                    step_id, requirement_id = (
                        part.strip() for part in text.split(sep, 1))
                    break
            else:
                requirement_id = text
        else:
            issues.append(_contract_shape_issue(
                "invalid_required_evidence_ref",
                f"{item_path} must be an object with step_id and "
                "requirement_id, or a string 'step_id:requirement_id'",
                item_path))
            continue
        if not step_id:
            issues.append(_contract_shape_issue(
                "invalid_required_evidence_ref",
                f"{item_path} is missing the upstream source step_id",
                item_path))
            continue
        if not requirement_id:
            issues.append(_contract_shape_issue(
                "invalid_required_evidence_ref",
                f"{item_path} is missing requirement_id",
                item_path))
            continue
        refs.append({
            "step_id": step_id,
            "requirement_id": requirement_id,
            "raw": item,
        })
    if not refs:
        issues.append(_contract_shape_issue(
            "missing_required_evidence_refs",
            f"{path}.required_evidence_refs must be non-empty",
            f"{path}.required_evidence_refs"))
    return refs


def parse_node_contract(node: dict, *, label: str,
                        template: bool = False) -> dict:
    """Parse and structurally validate contract fields on one node.

    Returns normalized data plus local shape issues (no topology checks).
    """
    issues: list[dict] = []
    fields = canonical_contract_fields(node)
    if not fields:
        return {
            "has_evidence": False, "has_verification": False,
            "requirements": [], "candidate_policy": None,
            "candidate_policy_present": False, "verification": None,
            "step_deliverables": _step_deliverables(node), "issues": issues,
        }

    _scan_forbidden_keys(node, path=label, issues=issues)

    has_evidence = "evidence_contract" in fields
    has_verification = "verification_contract" in fields
    requirements: list[dict] = []
    candidate_policy: dict | None = None
    candidate_policy_present = False

    if has_evidence:
        ec = fields.get("evidence_contract")
        if not isinstance(ec, dict):
            issues.append(_contract_shape_issue(
                "invalid_evidence_contract",
                f"{label}.evidence_contract must be an object with "
                "`requirements` and `candidate_policy`",
                f"{label}.evidence_contract"))
        else:
            raw_reqs = ec.get("requirements")
            if raw_reqs is None:
                issues.append(_contract_shape_issue(
                    "missing_evidence_requirements",
                    f"{label}.evidence_contract.requirements is required: "
                    "declare concrete evidence requirements (id, kind, "
                    "description, acceptance_refs, deliverables)",
                    f"{label}.evidence_contract.requirements"))
            elif not isinstance(raw_reqs, list) or not raw_reqs:
                issues.append(_contract_shape_issue(
                    "empty_evidence_requirements",
                    f"{label}.evidence_contract.requirements must be a "
                    "non-empty list of evidence requirement objects",
                    f"{label}.evidence_contract.requirements"))
            else:
                seen_ids: set[str] = set()
                for index, raw in enumerate(raw_reqs):
                    rid = (str(raw.get("id") or "").strip()
                           if isinstance(raw, dict) else "")
                    req_path = (
                        f"{label}.evidence_contract.requirements[{rid or index}]")
                    if not isinstance(raw, dict):
                        issues.append(_contract_shape_issue(
                            "invalid_evidence_requirement",
                            f"{req_path} must be an object",
                            req_path))
                        continue
                    req = _parse_requirement(
                        raw, path=req_path, seen_ids=seen_ids, issues=issues)
                    if req is not None:
                        requirements.append(req)
            if "candidate_policy" in ec and ec.get("candidate_policy") is not None:
                candidate_policy_present = True
                candidate_policy = _parse_candidate_policy(
                    ec.get("candidate_policy"),
                    path=f"{label}.evidence_contract.candidate_policy",
                    issues=issues)
            if "contract_version" in ec and ec.get("contract_version") is not None:
                raw_version = ec.get("contract_version")
                if isinstance(raw_version, bool) or not isinstance(raw_version, int):
                    issues.append(_contract_shape_issue(
                        "invalid_contract_version",
                        f"{label}.evidence_contract.contract_version must be "
                        "an integer",
                        f"{label}.evidence_contract.contract_version"))

    verification = None
    if has_verification:
        vc = fields.get("verification_contract")
        if not isinstance(vc, dict):
            issues.append(_contract_shape_issue(
                "invalid_verification_contract",
                f"{label}.verification_contract must be an object with "
                "required_evidence_refs, acceptance_refs and method",
                f"{label}.verification_contract"))
        else:
            if template:
                for key in ("verifier_role", "role", "role_slug"):
                    if str(vc.get(key) or "").strip():
                        issues.append(_contract_shape_issue(
                            "forbidden_v2_field",
                            f"{label}.verification_contract.{key} is a "
                            "compiled read-only projection; in Template v2 use "
                            "`verifier_meeple` (or step `verifier_meeple`)",
                            f"{label}.verification_contract.{key}"))
            v_path = f"{label}.verification_contract"
            refs = _parse_evidence_refs(
                vc.get("required_evidence_refs"), path=v_path, issues=issues)
            method = str(vc.get("method") or "").strip()
            if _is_placeholder(method, min_len=2):
                issues.append(_contract_shape_issue(
                    "missing_verification_method",
                    f"{v_path}.method must describe how the verifier checks "
                    "the requirements (e.g. 独立复现 / 打开交付件 / 运行命令 / "
                    "静态核对)",
                    f"{v_path}.method"))
            acceptance_present = "acceptance_refs" in vc and vc.get(
                "acceptance_refs") is not None
            acceptance_refs: list[Any] = []
            if acceptance_present:
                raw_acceptance = vc.get("acceptance_refs")
                if not isinstance(raw_acceptance, list) or not raw_acceptance:
                    issues.append(_contract_shape_issue(
                        "invalid_verification_acceptance_refs",
                        f"{v_path}.acceptance_refs must be a non-empty list "
                        "of acceptance texts/indexes when declared",
                        f"{v_path}.acceptance_refs"))
                else:
                    for index, item in enumerate(raw_acceptance):
                        if isinstance(item, bool) or not isinstance(
                                item, (str, int)) or not str(item).strip():
                            issues.append(_contract_shape_issue(
                                "invalid_verification_acceptance_ref",
                                f"{v_path}.acceptance_refs[{index}] must be "
                                "a non-empty acceptance text or 1-based index",
                                f"{v_path}.acceptance_refs[{index}]"))
                            continue
                        acceptance_refs.append(
                            item if isinstance(item, int) else str(item).strip())
            verifier_meeple = None
            verifier_role = None
            if template:
                verifier_meeple = str(vc.get("verifier_meeple") or "").strip() or None
            else:
                verifier_role = str(vc.get("verifier_role") or "").strip() or None
            verification = {
                "raw": vc,
                "required_evidence_refs": refs,
                "acceptance_refs": acceptance_refs,
                "acceptance_refs_present": acceptance_present,
                "method": method,
                "verifier_role": verifier_role,
                "verifier_meeple": verifier_meeple,
            }

    return {
        "has_evidence": has_evidence,
        "has_verification": has_verification,
        "requirements": requirements,
        "candidate_policy": candidate_policy,
        "candidate_policy_present": candidate_policy_present,
        "verification": verification,
        "step_deliverables": _step_deliverables(node),
        "issues": issues,
    }


def _parse_requirement(raw: dict, *, path: str, seen_ids: set[str],
                       issues: list[dict]) -> dict | None:
    req_id = str(raw.get("id") or "").strip()
    if not req_id:
        issues.append(_contract_shape_issue(
            "missing_requirement_id",
            f"{path}.id is required: give the evidence requirement a stable "
            "id (e.g. E1) so verify and submit can reference it",
            f"{path}.id"))
    elif not REQUIREMENT_ID_RE.match(req_id):
        issues.append(_contract_shape_issue(
            "invalid_requirement_id",
            f"{path}.id {req_id!r} is invalid: use a stable id like E1 "
            "(letters/digits/._-, starting with a letter)",
            f"{path}.id"))
    elif req_id in seen_ids:
        issues.append(_contract_shape_issue(
            "duplicate_requirement_id",
            f"{path}.id {req_id!r} is duplicated in the same slice",
            f"{path}.id"))
    if req_id:
        seen_ids.add(req_id)

    kinds = _parse_kinds(raw, path=path, issues=issues)

    description = str(raw.get("description") or "").strip()
    if _is_placeholder(description, min_len=4):
        issues.append(_contract_shape_issue(
            "placeholder_requirement_description",
            f"{path}.description must state the minimum required content "
            "(facts/conclusions/reproduction basis/file:line); empty or "
            "generic placeholders like '相关证据' are rejected",
            f"{path}.description"))

    acceptance_refs = _parse_acceptance_refs(
        raw.get("acceptance_refs"), path=path, issues=issues)

    deliverables_raw = raw.get("deliverables")
    deliverables = _requirement_deliverables(deliverables_raw)
    if deliverables_raw is not None:
        if isinstance(deliverables_raw, (str, dict)):
            deliverables_raw_list = [deliverables_raw]
        elif isinstance(deliverables_raw, list):
            deliverables_raw_list = deliverables_raw
        else:
            deliverables_raw_list = None
        if deliverables_raw_list is None:
            issues.append(_contract_shape_issue(
                "invalid_requirement_deliverables",
                f"{path}.deliverables must be a list of deliverable paths/names",
                f"{path}.deliverables"))
        elif not deliverables:
            issues.append(_contract_shape_issue(
                "invalid_requirement_deliverables",
                f"{path}.deliverables contains no concrete deliverable path",
                f"{path}.deliverables"))
    return {
        "id": req_id,
        "kinds": kinds,
        "description": description,
        "acceptance_refs": acceptance_refs,
        "deliverables": deliverables,
        "raw": raw,
    }


def _parse_candidate_policy(raw: Any, *, path: str,
                            issues: list[dict]) -> dict | None:
    if not isinstance(raw, dict):
        issues.append(_contract_shape_issue(
            "invalid_candidate_policy",
            f"{path} must be an object with allowed_kinds and source",
            path))
        return None
    required = raw.get("required", True)
    if not isinstance(required, bool):
        issues.append(_contract_shape_issue(
            "invalid_candidate_policy_required",
            f"{path}.required must be a boolean",
            f"{path}.required"))
        required = True

    raw_allowed = raw.get("allowed_kinds")
    if raw_allowed is None:
        raw_allowed = []
    if isinstance(raw_allowed, str):
        raw_allowed = [raw_allowed]
    allowed_kinds: list[str] = []
    if not isinstance(raw_allowed, list):
        issues.append(_contract_shape_issue(
            "invalid_candidate_allowed_kinds",
            f"{path}.allowed_kinds must be a list containing git/artifact/manifest",
            f"{path}.allowed_kinds"))
    else:
        for index, item in enumerate(raw_allowed):
            kind = str(item or "").strip().lower()
            if kind not in CANDIDATE_KINDS:
                issues.append(_contract_shape_issue(
                    "invalid_candidate_allowed_kind",
                    f"{path}.allowed_kinds[{index}] {item!r} is invalid; "
                    f"use {', '.join(CANDIDATE_KINDS)}",
                    f"{path}.allowed_kinds[{index}]"))
                continue
            if kind not in allowed_kinds:
                allowed_kinds.append(kind)
    if not allowed_kinds:
        issues.append(_contract_shape_issue(
            "missing_candidate_allowed_kinds",
            f"{path}.allowed_kinds must declare at least one immutable "
            f"candidate kind ({', '.join(CANDIDATE_KINDS)})",
            f"{path}.allowed_kinds"))

    preferred = raw.get("preferred_kind")
    preferred_kind = None
    if preferred is not None:
        text = str(preferred).strip().lower()
        if text not in CANDIDATE_KINDS:
            issues.append(_contract_shape_issue(
                "invalid_candidate_preferred_kind",
                f"{path}.preferred_kind {preferred!r} is invalid; use "
                f"{', '.join(CANDIDATE_KINDS)}",
                f"{path}.preferred_kind"))
        else:
            preferred_kind = text
            if allowed_kinds and text not in allowed_kinds:
                issues.append(_contract_shape_issue(
                    "candidate_preferred_not_allowed",
                    f"{path}.preferred_kind {text!r} must be listed in "
                    "allowed_kinds",
                    f"{path}.preferred_kind"))

    source = str(raw.get("source") or "").strip().lower()
    if not source:
        issues.append(_contract_shape_issue(
            "missing_candidate_source",
            f"{path}.source is required: declare a static candidate source "
            f"({', '.join(CANDIDATE_SOURCES)}); read-only audit tasks use "
            "deliverables/findings_report report files so artifact:/manifest: "
            "can be derived",
            f"{path}.source"))
    elif source not in CANDIDATE_SOURCES:
        issues.append(_contract_shape_issue(
            "invalid_candidate_source",
            f"{path}.source {source!r} is invalid; use one of "
            f"{', '.join(CANDIDATE_SOURCES)}",
            f"{path}.source"))

    return {
        "required": required,
        "allowed_kinds": allowed_kinds,
        "preferred_kind": preferred_kind,
        "source": source or None,
        "raw": raw,
    }


def contract_shape_issues(node: dict, *, label: str,
                          template: bool = False) -> list[dict]:
    """Shape-only contract issues for template/definition validators."""
    return parse_node_contract(node, label=label, template=template)["issues"]


# ---- node graph -----------------------------------------------------------


def _list(value: Any) -> list:
    return list(value) if isinstance(value, (list, tuple)) else []


def _looks_like_loop_header(raw: dict) -> bool:
    loop = raw.get("loop")
    if not isinstance(loop, dict):
        return False
    if "body" in loop or "cycles" in loop or "loop_key" in loop or _list(
            loop.get("body")):
        return True
    return False


def _looks_like_verifier_node(node: dict) -> bool:
    raw = node.get("raw") or {}
    if str(raw.get("kind") or "task") == "decision":
        return False
    if str(raw.get("kind") or "task") == "plan_slices":
        return False
    node_id = str(node.get("local_id") or "").lower()
    if node_id.endswith(".verify") or node_id.endswith(".verify2"):
        return True
    text = " ".join(str(raw.get(key) or "") for key in (
        "id", "step_id", "logical_step_id", "title", "role", "role_slug",
        "meeple_slot",
    )).lower()
    return any(hint in text for hint in _VERIFY_HINTS)


def _resolve_role(node: dict, *, template: bool, role_mapping: dict) -> str:
    raw = node["raw"]
    if template:
        slot = str(raw.get("meeple_slot") or "").strip()
        return str(role_mapping.get(slot, slot) or "").strip()
    role = str(raw.get("role") or raw.get("role_slug") or "").strip()
    if role:
        return role
    slot = str(raw.get("meeple_slot") or "").strip()
    return str(role_mapping.get(slot, slot) or "").strip()


def _explicit_verifier(node: dict, *, template: bool,
                       role_mapping: dict) -> tuple[str | None, str | None]:
    raw = node["raw"]
    vc = node["contract"].get("verification")
    if template:
        meeple = ""
        if isinstance(vc, dict):
            meeple = str(vc.get("verifier_meeple") or "").strip()
        if not meeple:
            meeple = str(raw.get("verifier_meeple") or "").strip()
        if not meeple and isinstance(vc, dict):
            # Explicit role slug in a template draft is rejected by shape
            # validation, but still resolve it for matrix display.
            role = str(vc.get("verifier_role") or "").strip()
            if role:
                return role, "contract"
        if meeple:
            return str(role_mapping.get(meeple, meeple) or "").strip(), (
                "contract" if isinstance(vc, dict) and vc.get("verifier_meeple")
                else "node")
        return None, None
    if isinstance(vc, dict):
        role = str(vc.get("verifier_role") or "").strip()
        if role:
            return role, "contract"
    for key in ("verifier_role", "reviewer", "verifier"):
        role = str(raw.get(key) or "").strip()
        if role:
            return role, "node"
    if isinstance(vc, dict):
        meeple = str(vc.get("verifier_meeple") or "").strip()
        if meeple:
            return str(role_mapping.get(meeple, meeple) or "").strip(), "contract"
    return None, None


def _collect_nodes(tree: dict, *, template: bool,
                   role_mapping: dict) -> list[dict]:
    """Flatten top-level steps and loop body Logical Steps into node dicts."""
    nodes: list[dict] = []
    if not isinstance(tree, dict):
        return nodes

    def add_node(raw: dict, *, sid: str, prefix: str, scope: str,
                 parent_loop: str | None, header_deps: list[str],
                 is_loop_body: bool) -> None:
        qualified = f"{prefix}.{sid}" if prefix else sid
        node = {
            "raw": raw,
            "local_id": sid,
            "qualified_id": qualified,
            "prefix": prefix,
            "scope": scope,
            "parent_loop": parent_loop,
            "header_deps": list(header_deps),
            "is_loop_body": is_loop_body,
            "raw_depends": [str(dep).strip() for dep in
                            _list(raw.get("depends_on")) if str(dep).strip()],
            "acceptance": _acceptance_texts(raw),
            "kind": str(raw.get("kind") or "task"),
            "synthetic_scope": bool(
                raw.get("slice_key")
                and str(sid).endswith(".scope")),
        }
        node["role"] = _resolve_role(node, template=template,
                                     role_mapping=role_mapping)
        nodes.append(node)

    def walk(steps: Any, *, prefix: str, scope: str,
             parent_loop: str | None, external_deps: list[str]) -> None:
        if not isinstance(steps, list):
            return
        for raw in steps:
            if not isinstance(raw, dict):
                continue
            sid = str(
                raw.get("step_id") or raw.get("logical_step_id")
                or raw.get("id") or ""
            ).strip()
            if not sid:
                continue
            if _looks_like_loop_header(raw):
                loop = raw.get("loop") or {}
                loop_prefix = f"{prefix}.{sid}" if prefix else sid
                header_deps = [str(dep).strip() for dep in
                               _list(raw.get("depends_on")) if str(dep).strip()]
                walk(loop.get("body"), prefix=loop_prefix, scope=loop_prefix,
                     parent_loop=loop_prefix, external_deps=header_deps)
                continue
            add_node(raw, sid=sid, prefix=prefix, scope=scope,
                     parent_loop=parent_loop, header_deps=external_deps,
                     is_loop_body=bool(parent_loop))

    walk(tree.get("steps") or tree.get("children"), prefix="", scope="root",
         parent_loop=None, external_deps=[])
    return nodes


def _resolve_dependencies(nodes: list[dict]) -> None:
    by_qualified = {n["qualified_id"]: n for n in nodes}
    by_local_global: dict[str, list[dict]] = {}
    by_parent_local: dict[tuple[str | None, str], list[dict]] = {}
    by_slice_key: dict[str, list[dict]] = {}
    for node in nodes:
        by_local_global.setdefault(node["local_id"], []).append(node)
        by_parent_local.setdefault(
            (node["parent_loop"], node["local_id"]), []).append(node)
        slice_key = str(node["raw"].get("slice_key") or "").strip()
        if slice_key:
            by_slice_key.setdefault(slice_key, []).append(node)

    def lookup(token: str, node: dict) -> list[dict]:
        token = str(token or "").strip()
        if not token:
            return []
        if token in by_qualified:
            return [by_qualified[token]]
        sibling = by_parent_local.get((node["parent_loop"], token))
        if sibling:
            return sibling
        if node["parent_loop"]:
            # qualified sibling reference (e.g. loop_id.logical_id)
            sibling_q = f"{node['parent_loop']}.{token}"
            if sibling_q in by_qualified:
                return [by_qualified[sibling_q]]
        local = by_local_global.get(token)
        if local and len(local) == 1:
            return local
        if local:
            # prefer top-level/root-scope record for an unqualified id
            root_matches = [n for n in local if n["parent_loop"] is None]
            if root_matches:
                return root_matches
            return local
        if token in by_slice_key:
            return by_slice_key[token]
        return []

    for node in nodes:
        resolved: list[str] = []
        for dep in node["raw_depends"]:
            for target in lookup(dep, node):
                if target["qualified_id"] != node["qualified_id"]:
                    resolved.append(target["qualified_id"])
        if node["is_loop_body"] and not resolved:
            for dep in node["header_deps"]:
                for target in lookup(dep, node):
                    if target["qualified_id"] != node["qualified_id"]:
                        resolved.append(target["qualified_id"])
        node["deps"] = list(dict.fromkeys(resolved))
        node["lookup"] = lookup


def _ancestors(node: dict, by_qualified: dict[str, dict]) -> set[str]:
    found: set[str] = set()
    stack = list(node.get("deps") or [])
    while stack:
        current = stack.pop()
        if current in found:
            continue
        found.add(current)
        target = by_qualified.get(current)
        if target is not None:
            stack.extend(target.get("deps") or [])
    return found


# ---- semantic validation --------------------------------------------------


def _resolve_ref_tokens(refs: list, *, own_acceptance: list[str],
                        known_norms: set[str],
                        brief_acceptance: list[str]) -> tuple[set[str], list[str]]:
    tokens: set[str] = set()
    raw_refs: list[str] = []
    for ref in refs:
        raw = str(ref).strip()
        if not raw:
            continue
        raw_refs.append(raw)
        if raw.isdigit():
            index = int(raw)
            resolved = False
            if 1 <= index <= len(own_acceptance):
                tokens.add(_norm_text(own_acceptance[index - 1]))
                resolved = True
            elif 1 <= index <= len(brief_acceptance):
                tokens.add(_norm_text(brief_acceptance[index - 1]))
                resolved = True
            if not resolved:
                tokens.add(_norm_text(raw))
        else:
            tokens.add(_norm_text(raw))
            if _norm_text(raw) in known_norms:
                tokens.add(_norm_text(raw))
    tokens.discard("")
    return tokens, raw_refs


def _valid_acceptance_ref(ref: Any, *, own_acceptance: list[str],
                          known_norms: set[str],
                          brief_acceptance: list[str]) -> bool:
    raw = str(ref).strip()
    if not raw:
        return False
    if raw.isdigit():
        index = int(raw)
        if 1 <= index <= len(own_acceptance):
            return True
        if 1 <= index <= len(brief_acceptance):
            return True
    return _norm_text(raw) in known_norms or _norm_text(raw) in {
        _norm_text(text) for text in own_acceptance
    }


def _display_acceptance(ref: Any, *, own_acceptance: list[str],
                        known_display: dict[str, str],
                        brief_acceptance: list[str]) -> str:
    raw = str(ref).strip()
    if raw.isdigit():
        index = int(raw)
        if 1 <= index <= len(own_acceptance):
            return own_acceptance[index - 1]
        if 1 <= index <= len(brief_acceptance):
            return brief_acceptance[index - 1]
    normalized = _norm_text(raw)
    if normalized in known_display:
        return known_display[normalized]
    return raw


def _deferred_matches(entries: list[dict], *, raw: str,
                      tokens: set[str]) -> bool:
    raw_norm = _norm_text(raw)
    for entry in entries:
        ref = _norm_text(entry.get("ref"))
        reason = str(entry.get("reason") or "").strip()
        if not reason:
            continue
        if any(marker in _norm_text(reason)
               for marker in _DEFERRED_BOILERPLATE):
            continue
        if ref and (ref == raw_norm or ref in tokens):
            return True
    return False


def _deferred_entries(*sources: dict) -> list[dict]:
    out: list[dict] = []
    for source in sources:
        if not isinstance(source, dict):
            continue
        raw = source.get("deferred")
        if not isinstance(raw, list):
            continue
        for entry in raw:
            if not isinstance(item := entry, dict):
                continue
            ref = ""
            for key in ("acceptance", "criterion", "item", "ref", "text"):
                if item.get(key) is not None:
                    ref = str(item.get(key)).strip()
                    break
            reason = str(
                item.get("reason") or item.get("rationale") or "").strip()
            out.append({"ref": ref, "reason": reason})
    return out


def _is_read_only_audit(*, task: dict | None, tree: dict, brief: dict | None) -> bool:
    parts: list[str] = []
    if isinstance(task, dict):
        parts.extend(str(task.get(key) or "") for key in (
            "title", "description", "type"))
        tags = task.get("tags")
        if isinstance(tags, (list, tuple)):
            parts.extend(str(tag) for tag in tags)
    if isinstance(tree, dict):
        for key in ("title", "description", "name"):
            parts.append(str(tree.get(key) or ""))
        tags = tree.get("tags")
        if isinstance(tags, (list, tuple)):
            parts.extend(str(tag) for tag in tags)
    if isinstance(brief, dict):
        for key in ("goal", "true_intent", "title"):
            parts.append(str(brief.get(key) or ""))
    text = " ".join(parts).lower()
    return any(marker in text for marker in _READ_ONLY_MARKERS)


def _brief_acceptance_texts(brief: dict | None) -> list[str]:
    if not isinstance(brief, dict):
        return []
    raw = brief.get("acceptance")
    if not isinstance(raw, list):
        return []
    return [text for text in (_acceptance_text(item) for item in raw) if text]


def _issue(code: str, message: str, path: str, *, node: str | None = None,
           fix: str | None = None) -> dict:
    issue = {"code": code, "message": message, "path": path}
    if node:
        issue["node"] = node
    if fix:
        issue["fix"] = fix
    return issue


def format_issues(issues: list[dict]) -> str:
    lines = []
    for issue in issues:
        text = f"[{issue.get('code')}] {issue.get('message')}"
        fix = issue.get("fix")
        if fix:
            text += f" (fix: {fix})"
        lines.append(text)
    return "evidence contract validation failed: " + "; ".join(lines)


def analyze_tree(tree: dict, *, template: bool = False,
                 role_mapping: dict | None = None,
                 brief: dict | None = None,
                 task: dict | None = None,
                 enforce_contracts: bool = True) -> dict:
    """Validate contracts and build the Evidence Coverage Matrix."""
    role_mapping = dict(role_mapping or {})
    if template and not role_mapping and isinstance(tree, dict):
        binding = tree.get("meeple_role_binding")
        if isinstance(binding, dict):
            role_mapping = dict(binding)
    nodes = _collect_nodes(tree, template=template, role_mapping=role_mapping)
    _resolve_dependencies(nodes)
    by_qualified = {n["qualified_id"]: n for n in nodes}

    brief_acceptance = _brief_acceptance_texts(brief)
    known_display: dict[str, str] = {}
    for text in brief_acceptance:
        known_display.setdefault(_norm_text(text), text)
    for node in nodes:
        for text in node["acceptance"]:
            known_display.setdefault(_norm_text(text), text)
    known_norms = set(known_display)
    read_only = _is_read_only_audit(task=task, tree=tree, brief=brief)

    issues: list[dict] = []
    seen_issue_keys: set[tuple] = set()

    def add_issue(issue: dict) -> None:
        key = (issue.get("code"), issue.get("path"), issue.get("message"))
        if key in seen_issue_keys:
            return
        seen_issue_keys.add(key)
        issues.append(issue)

    contract_mode = (
        tree_has_contract_fields(tree)
        or any(_node_has_contract_fields(n["raw"]) for n in nodes))
    for node in nodes:
        label = node["qualified_id"]
        node["contract"] = parse_node_contract(
            node["raw"], label=label, template=template)
        node["contract_mode"] = contract_mode
        for issue in node["contract"]["issues"]:
            add_issue({**issue, "node": label})
        node["explicit_verifier"], node["explicit_verifier_source"] = (
            _explicit_verifier(node, template=template,
                               role_mapping=role_mapping))

    # Requirement acceptance refs semantics (V4) + coverage tokens.
    for node in nodes:
        contract = node["contract"]
        node["req_by_id"] = {req["id"]: req for req in contract["requirements"]}
        for req in contract["requirements"]:
            valid = True
            for ref in req["acceptance_refs"]:
                if not _valid_acceptance_ref(
                        ref, own_acceptance=node["acceptance"],
                        known_norms=known_norms,
                        brief_acceptance=brief_acceptance):
                    valid = False
                    add_issue(_issue(
                        "invalid_requirement_acceptance_ref",
                        f"{node['qualified_id']} requirement {req['id']} "
                        f"acceptance_refs entry {ref!r} does not resolve to an "
                        "acceptance item in this workflow or the confirmed brief",
                        f"{node['qualified_id']}.evidence_contract."
                        f"requirements[{req['id']}].acceptance_refs",
                        node=node["qualified_id"],
                        fix="reference an acceptance index from this step, an "
                            "acceptance text, or a confirmed brief item"))
            tokens, raw_refs = _resolve_ref_tokens(
                req["acceptance_refs"], own_acceptance=node["acceptance"],
                known_norms=known_norms, brief_acceptance=brief_acceptance)
            req["_tokens"] = tokens
            req["_raw_refs"] = raw_refs
            req["_acceptance_valid"] = valid

    # Identify explicit and implicit verification nodes.
    verify_nodes: list[dict] = []
    for node in nodes:
        contract = node["contract"]
        explicit = contract["has_verification"]
        if explicit:
            verify_nodes.append(node)
            node["verify"] = True
        elif ((enforce_contracts or contract_mode)
              and (_looks_like_verifier_node(node)
                   or (contract_mode and node.get("explicit_verifier")))
              and not contract["has_evidence"]
              and not _is_synthetic_verify2(node)):
            node["verify"] = True
            add_issue(_issue(
                "missing_verification_contract",
                f"{node['qualified_id']} looks like a verify/verifier slice "
                "but does not declare verification_contract; add "
                "required_evidence_refs, acceptance_refs, method and an "
                "independent verifier",
                f"{node['qualified_id']}.verification_contract",
                node=node["qualified_id"],
                fix="e.g. {\"required_evidence_refs\": [{\"step_id\": \"<producer>\", "
                    "\"requirement_id\": \"E1\"}], \"acceptance_refs\": [\"<acceptance>\"], "
                    "\"method\": \"独立复现/打开交付件\"}"))
        else:
            node["verify"] = False

    verify_infos: list[dict] = []
    referenced_by_verify: dict[str, dict[str, set[str]]] = {}
    uncovered_acceptance: list[dict] = []

    for node in verify_nodes:
        contract = node["contract"]
        info = contract.get("verification")
        label = node["qualified_id"]
        if not isinstance(info, dict):
            # Shape error already reported.
            continue
        ancestors = _ancestors(node, by_qualified)
        ancestor_nodes = [
            by_qualified[q] for q in ancestors if q in by_qualified]
        producer_candidates = [
            a for a in ancestor_nodes
            if not a.get("verify")
            and a["kind"] not in ("decision", "plan_slices", "split_plan")
            and not a.get("synthetic_scope")
            and not _looks_like_verifier_node_without_contract(a, contract_mode)
        ]

        refs_for_this: dict[str, set[str]] = {}
        resolved_extractions: list[dict] = []
        for ref in info.get("required_evidence_refs") or []:
            step_token = ref["step_id"]
            req_id = ref["requirement_id"]
            candidates = _lookup_source(node, step_token)
            if not candidates:
                add_issue(_issue(
                    "verify_unknown_evidence_source",
                    f"verify {label} required_evidence_refs source "
                    f"{step_token!r} does not match any step/logical step; "
                    f"known upstream producers: "
                    f"{', '.join(a['qualified_id'] for a in producer_candidates) or '<none>'}",
                    f"{label}.verification_contract.required_evidence_refs",
                    node=label,
                    fix="use {\"step_id\": \"<upstream step or logical_step_id>\", "
                        "\"requirement_id\": \"E1\"}"))
                continue
            matched = False
            for candidate in candidates:
                qid = candidate["qualified_id"]
                if qid == label or qid not in ancestors:
                    add_issue(_issue(
                        "verify_evidence_ref_not_upstream",
                        f"verify {label} references {step_token}/{req_id} "
                        f"which is not an upstream producer (candidate "
                        f"{qid})",
                        f"{label}.verification_contract.required_evidence_refs",
                        node=label))
                    continue
                if candidate["kind"] in (
                        "decision", "plan_slices", "split_plan") or candidate.get(
                        "synthetic_scope"):
                    add_issue(_issue(
                        "verify_evidence_ref_not_producer",
                        f"verify {label} references {qid} which is not a "
                        "producer slice with agent evidence",
                        f"{label}.verification_contract.required_evidence_refs",
                        node=label))
                    continue
                if not candidate["contract"]["has_evidence"]:
                    add_issue(_issue(
                        "verify_upstream_missing_evidence_requirement",
                        f"verify {label} upstream producer {qid} does not "
                        "declare any evidence requirement; add "
                        "evidence_contract.requirements with a stable id, "
                        "kind, concrete description and acceptance_refs",
                        f"{qid}.evidence_contract",
                        node=label,
                        fix="declare evidence_contract.requirements (e.g. "
                            "E1 kind=file description='...' acceptance_refs=['1'])"))
                    continue
                req = candidate.get("req_by_id", {}).get(req_id)
                if req is None:
                    add_issue(_issue(
                        "verify_unknown_evidence_requirement",
                        f"verify {label} references requirement {req_id!r} "
                        f"which does not exist on upstream producer {qid}; "
                        f"declared requirements: "
                        f"{', '.join(candidate.get('req_by_id', {}).keys()) or '<none>'}",
                        f"{label}.verification_contract.required_evidence_refs",
                        node=label))
                    continue
                refs_for_this.setdefault(qid, set()).add(req_id)
                resolved_extractions.append({
                    "step_id": qid, "requirement_id": req_id})
                matched = True
            if not matched and candidates:
                # Errors were recorded per candidate above.
                pass

        referenced_by_verify[label] = refs_for_this

        # V1: every direct/transitive upstream producer must declare at least
        # one requirement referenced by this verify.
        if not producer_candidates:
            add_issue(_issue(
                "verify_upstream_missing_evidence_requirement",
                f"verify {label} has no upstream producer with an evidence "
                "requirement; declare an upstream producer step with "
                "evidence_contract.requirements",
                f"{label}.verification_contract",
                node=label))
        for producer in producer_candidates:
            pq = producer["qualified_id"]
            p_reqs = producer["contract"]["requirements"]
            if not producer["contract"]["has_evidence"] or not p_reqs:
                add_issue(_issue(
                    "verify_upstream_missing_evidence_requirement",
                    f"verify {label} upstream producer {pq} has no evidence "
                    "requirement; declare evidence_contract.requirements with "
                    "concrete id/kind/description/acceptance_refs/deliverables",
                    f"{pq}.evidence_contract",
                    node=label,
                    fix="add evidence_contract.requirements to the producer "
                        "slice and reference it in "
                        "verification_contract.required_evidence_refs"))
                continue
            referenced_ids = refs_for_this.get(pq, set())
            if not referenced_ids:
                add_issue(_issue(
                    "verify_upstream_missing_evidence_requirement",
                    f"verify {label} does not reference any evidence "
                    f"requirement of upstream producer {pq} "
                    f"(declared: {', '.join(r['id'] for r in p_reqs)}); "
                    "add it to verification_contract.required_evidence_refs",
                    f"{label}.verification_contract.required_evidence_refs",
                    node=label,
                    fix="e.g. {\"step_id\": \"" + pq + "\", "
                        "\"requirement_id\": \"" + p_reqs[0]["id"] + "\"}"))

        # V5: verifier independence.
        verifier_role = node.get("explicit_verifier")
        explicit_source = node.get("explicit_verifier_source")
        upstream_roles = {
            p["role"] for p in producer_candidates if p.get("role")}
        if verifier_role:
            if explicit_source == "contract" and verifier_role == node["role"]:
                add_issue(_issue(
                    "verifier_not_independent",
                    f"verify {label} verifier_role {verifier_role!r} equals "
                    "the step executor role; verifier must differ from the "
                    "executor role",
                    f"{label}.verification_contract.verifier_role",
                    node=label))
            if verifier_role in upstream_roles:
                add_issue(_issue(
                    "verifier_not_independent",
                    f"verify {label} verifier role {verifier_role!r} is also "
                    "an upstream producer/executor role "
                    f"({', '.join(sorted(upstream_roles))}); verifier must "
                    "differ from executor/upstream producer roles",
                    f"{label}.verification_contract.verifier_role",
                    node=label))
            if _is_reserved_role(verifier_role):
                add_issue(_issue(
                    "verifier_not_independent",
                    f"verify {label} verifier role {verifier_role!r} is a "
                    "natural-person/system actor, not an independent AI role",
                    f"{label}.verification_contract.verifier_role",
                    node=label))
            if explicit_source == "node" and verifier_role == node["role"]:
                add_issue(_issue(
                    "verifier_not_independent",
                    f"verify {label} verifier role {verifier_role!r} equals "
                    "the step executor role; verifier must differ from executor",
                    f"{label}.verifier_role",
                    node=label))
        else:
            verifier_role = node["role"]
            if not verifier_role:
                add_issue(_issue(
                    "verifier_not_independent",
                    f"verify {label} has no verifier role; set an independent "
                    "verifier_meeple/verifier_role",
                    f"{label}.verification_contract",
                    node=label))
            elif verifier_role in upstream_roles:
                add_issue(_issue(
                    "verifier_not_independent",
                    f"verify {label} role {verifier_role!r} is also an "
                    "upstream producer/executor role "
                    f"({', '.join(sorted(upstream_roles))}); verifier must "
                    "differ from executor/upstream producer roles",
                    f"{label}.role",
                    node=label))
            elif _is_reserved_role(verifier_role):
                add_issue(_issue(
                    "verifier_not_independent",
                    f"verify {label} role {verifier_role!r} is a "
                    "natural-person/system actor, not an independent AI role",
                    f"{label}.role",
                    node=label))

        # V2: acceptance coverage.
        referenced_reqs: list[tuple[dict, dict]] = []
        for producer in producer_candidates:
            pq = producer["qualified_id"]
            for req_id in sorted(refs_for_this.get(pq, set())):
                req = producer.get("req_by_id", {}).get(req_id)
                if req is not None:
                    referenced_reqs.append((producer, req))
        covered_tokens: set[str] = set()
        for _producer, req in referenced_reqs:
            covered_tokens |= req.get("_tokens", set())

        deferred = _deferred_entries(tree, node["raw"])
        checked: list[tuple[str, str, Any]] = []
        if info.get("acceptance_refs_present"):
            for ref in info.get("acceptance_refs") or []:
                display = _display_acceptance(
                    ref, own_acceptance=node["acceptance"],
                    known_display=known_display,
                    brief_acceptance=brief_acceptance)
                checked.append((str(ref), display, ref))
        else:
            raw_acceptance = node["raw"].get("acceptance")
            if isinstance(raw_acceptance, list):
                for item in raw_acceptance:
                    display = _acceptance_text(item)
                    if display:
                        checked.append((display, display, item))
        if not checked:
            add_issue(_issue(
                "verify_acceptance_missing",
                f"verify {label} declares no acceptance item to check; add "
                "acceptance and verification_contract.acceptance_refs",
                f"{label}.verification_contract.acceptance_refs",
                node=label))
        for raw_ref, display, original in checked:
            if isinstance(original, dict) and str(
                    original.get("kind") or "").strip().lower() == "manual":
                continue
            tokens, _raw = _resolve_ref_tokens(
                [raw_ref], own_acceptance=node["acceptance"],
                known_norms=known_norms,
                brief_acceptance=brief_acceptance)
            tokens.add(_norm_text(display))
            if _deferred_matches(deferred, raw=raw_ref, tokens=tokens):
                continue
            if tokens & covered_tokens:
                continue
            uncovered_acceptance.append({
                "verify_slice": label,
                "acceptance": display,
                "requirement_ids": [
                    f"{p['qualified_id']}:{r['id']}"
                    for p, r in referenced_reqs],
            })
            add_issue(_issue(
                "verify_acceptance_uncovered",
                f"verify {label} checks acceptance «{display}» but no upstream "
                "evidence requirement covers it; map it in an upstream "
                "requirement acceptance_refs (or mark it manual/deferred with "
                "a specific reason)",
                f"{label}.verification_contract.acceptance_refs",
                node=label,
                fix="set the producer requirement acceptance_refs to include "
                    "this acceptance text/index, or list it in root deferred "
                    "with a concrete reason"))

        # Validate verify acceptance_refs resolve to known items.
        if info.get("acceptance_refs_present"):
            for ref in info.get("acceptance_refs") or []:
                if not _valid_acceptance_ref(
                        ref, own_acceptance=node["acceptance"],
                        known_norms=known_norms,
                        brief_acceptance=brief_acceptance):
                    # Allow raw refs matching a producer requirement ref.
                    raw_norm = _norm_text(ref)
                    allowed_raw = any(
                        raw_norm in {_norm_text(x) for x in r.get("_raw_refs", [])}
                        for _p, r in referenced_reqs)
                    if not allowed_raw:
                        add_issue(_issue(
                            "invalid_verification_acceptance_ref",
                            f"verify {label} acceptance_refs entry {ref!r} "
                            "does not resolve to a known acceptance item",
                            f"{label}.verification_contract.acceptance_refs",
                            node=label))

        node["verification_info"] = {
            "verifier_role": verifier_role,
            "method": info.get("method"),
            "required_evidence_refs": info.get("required_evidence_refs") or [],
            "refs_resolved": resolved_extractions,
            "acceptance_refs": info.get("acceptance_refs") or [],
            "producer_candidates": [p["qualified_id"] for p in producer_candidates],
        }
        verify_infos.append({
            "verify_slice": label,
            "verifier_role": verifier_role,
            "method": info.get("method"),
            "acceptance_refs": info.get("acceptance_refs") or [],
            "required_evidence_refs": resolved_extractions,
            "producer_slices": [p["qualified_id"] for p in producer_candidates],
        })

    # V3 / candidate policy validation.
    consumed_by: dict[str, list[str]] = {}
    for verify_label, refs in referenced_by_verify.items():
        for producer_qid, req_ids in refs.items():
            consumed_by.setdefault(producer_qid, []).extend(
                [verify_label] * max(1, len(req_ids)))
    consumed_by = {
        qid: list(dict.fromkeys(verifies))
        for qid, verifies in consumed_by.items()
    }

    for node in nodes:
        contract = node["contract"]
        if not contract["has_evidence"] and not contract["has_verification"]:
            continue
        label = node["qualified_id"]
        if node.get("verify"):
            continue
        if not contract["has_evidence"]:
            continue
        reqs = contract.get("requirements") or []
        all_deliverables: list[str] = []
        for req in reqs:
            all_deliverables.extend(req.get("deliverables") or [])
        for path in contract.get("step_deliverables") or []:
            if path not in all_deliverables:
                all_deliverables.append(path)
        verifies = consumed_by.get(label, [])
        policy = contract.get("candidate_policy")
        policy_present = contract.get("candidate_policy_present")
        policy_path = f"{label}.evidence_contract.candidate_policy"
        if policy is None and not policy_present:
            if verifies:
                add_issue(_issue(
                    "verify_consumer_missing_candidate_source",
                    f"slice {label} is consumed by verify "
                    f"{', '.join(verifies)} but declares no candidate_policy; "
                    "declare allowed_kinds (git/artifact/manifest) and a static "
                    "source so an immutable candidate can be derived",
                    policy_path,
                    node=label,
                    fix="e.g. candidate_policy: {\"required\": true, "
                        "\"allowed_kinds\": [\"artifact\", \"manifest\"], "
                        "\"source\": \"deliverables\"} with deliverables "
                        "declared on the step/requirement"))
            elif read_only:
                add_issue(_issue(
                    "read_only_audit_missing_candidate_source",
                    f"read-only audit slice {label} must declare a "
                    "candidate_policy whose source is declared report "
                    "deliverables so artifact:/manifest: can be derived",
                    policy_path,
                    node=label,
                    fix="declare deliverables (e.g. reports/audit.md) and "
                        "candidate_policy source='findings_report' or "
                        "'deliverables' with allowed_kinds "
                        "['artifact','manifest']"))
            continue
        if policy is None:
            continue
        source = policy.get("source")
        allowed = policy.get("allowed_kinds") or []
        if verifies and policy.get("required") is False:
            add_issue(_issue(
                "candidate_policy_not_required",
                f"slice {label} candidate_policy.required must be true when "
                f"consumed by verify {', '.join(verifies)}",
                f"{policy_path}.required",
                node=label))
        if source:
            if source == "git" and "git" not in allowed:
                add_issue(_issue(
                    "candidate_source_unsupported",
                    f"slice {label} candidate_policy.source='git' requires "
                    "'git' in allowed_kinds",
                    f"{policy_path}.allowed_kinds",
                    node=label))
            elif source in ("deliverables", "artifacts"):
                if not all_deliverables:
                    add_issue(_issue(
                        "verify_consumer_missing_candidate_source",
                        f"slice {label} candidate_policy.source={source!r} "
                        "requires declared deliverables (requirement or step "
                        "deliverables with concrete paths) so the candidate "
                        "can be derived as artifact:/manifest:",
                        f"{policy_path}.source",
                        node=label,
                        fix="add deliverables like reports/audit.md to the "
                            "requirements or step"))
                elif not (set(allowed) & {"artifact", "manifest"}):
                    add_issue(_issue(
                        "candidate_source_unsupported",
                        f"slice {label} candidate_policy.source={source!r} "
                        "must allow 'artifact' or 'manifest' in allowed_kinds",
                        f"{policy_path}.allowed_kinds",
                        node=label))
            elif source == "findings_report":
                if not all_deliverables:
                    add_issue(_issue(
                        "verify_consumer_missing_candidate_source",
                        f"read-only audit slice {label} candidate_policy.source"
                        "='findings_report' requires declared report "
                        "deliverables (e.g. reports/audit.md) so a real "
                        "manifest:<sha256> candidate can be derived; empty "
                        "vague evidence requirements are rejected",
                        f"{policy_path}.source",
                        node=label,
                        fix="declare requirement/step deliverables such as "
                            "reports/audit.md"))
                elif not (set(allowed) & {"artifact", "manifest"}):
                    add_issue(_issue(
                        "candidate_source_unsupported",
                        f"slice {label} candidate_policy.source='findings_report'"
                        " must allow 'artifact' or 'manifest' in allowed_kinds",
                        f"{policy_path}.allowed_kinds",
                        node=label))
            elif source == "evidence":
                if read_only and not all_deliverables:
                    add_issue(_issue(
                        "read_only_audit_missing_candidate_source",
                        f"read-only audit slice {label} cannot rely only on "
                        "generic evidence requirements; declare report "
                        "deliverables so artifact:/manifest: can be derived",
                        f"{policy_path}.source",
                        node=label))
            elif source == "explicit":
                if read_only:
                    add_issue(_issue(
                        "read_only_audit_missing_candidate_source",
                        f"read-only audit slice {label} must declare report/"
                        "deliverable deliverables and derive an immutable "
                        "artifact:/manifest: candidate instead of relying on "
                        "an explicit candidate reference only",
                        f"{policy_path}.source",
                        node=label))
        if read_only:
            if source in ("deliverables", "artifacts", "findings_report",
                          "evidence") and not all_deliverables:
                add_issue(_issue(
                    "read_only_audit_missing_deliverables",
                    f"read-only audit slice {label} must declare concrete "
                    "report/deliverable paths (requirement or step "
                    "deliverables) for candidate derivation",
                    policy_path,
                    node=label))
            if source and not (set(allowed) & {"artifact", "manifest"}):
                add_issue(_issue(
                    "read_only_audit_missing_candidate_source",
                    f"read-only audit slice {label} must allow artifact or "
                    "manifest candidate kinds so report deliverables can be "
                    "hashed into artifact:/manifest:",
                    f"{policy_path}.allowed_kinds",
                    node=label))
        node["candidate_policy_norm"] = policy
        node["all_deliverables"] = all_deliverables
        node["consumed_by"] = verifies

    matrix = _build_matrix(
        nodes, verify_infos, uncovered_acceptance,
        issues=issues, known_display=known_display,
        brief_acceptance=brief_acceptance)
    return {"nodes": nodes, "issues": issues, "matrix": matrix,
            "read_only_audit": read_only, "contract_mode": contract_mode}


def _is_synthetic_verify2(node: dict) -> bool:
    """Generated static-slice verify2 rows are optional re-verification phases."""
    raw = node.get("raw") or {}
    return bool(raw.get("slice_key")
                and str(node.get("local_id") or "").endswith(".verify2"))


def _looks_like_verifier_node_without_contract(node: dict,
                                                contract_mode: bool) -> bool:
    # Implicit verify-like ancestors are verification stages, not producers.
    if not contract_mode:
        return False
    contract = node.get("contract") or {}
    if contract.get("has_verification") or contract.get("has_evidence"):
        return False
    return _looks_like_verifier_node(node)


def _is_reserved_role(role: str) -> bool:
    value = str(role or "").strip().lower()
    if value in ("human", "system", "workflow", "orchestrator", "board"):
        return True
    try:
        from . import roles as roles_service
        return value in {str(r).lower() for r in roles_service.RESERVED_SLUGS}
    except Exception:  # noqa: BLE001
        return False


def _lookup_source(node: dict, token: str) -> list[dict]:
    lookup = node.get("lookup")
    if lookup is None:
        return []
    candidates = lookup(token, node)
    if len(candidates) > 1:
        preferred = [
            item for item in candidates
            if (item.get("contract") or {}).get("has_evidence")]
        if preferred:
            return preferred
    return candidates


def _build_matrix(nodes: list[dict], verify_infos: list[dict],
                  uncovered: list[dict], *, issues: list[dict],
                  known_display: dict[str, str],
                  brief_acceptance: list[str]) -> dict:
    verify_refs: dict[tuple[str, str], list[dict]] = {}
    for info in verify_infos:
        for ref in info.get("required_evidence_refs") or []:
            verify_refs.setdefault(
                (ref["step_id"], ref["requirement_id"]), []).append(info)

    rows: list[dict] = []
    for node in nodes:
        contract = node["contract"]
        if not contract.get("has_evidence"):
            continue
        label = node["qualified_id"]
        policy = node.get("candidate_policy_norm") or contract.get(
            "candidate_policy")
        candidate_source = None
        if isinstance(policy, dict):
            candidate_source = {
                "source": policy.get("source"),
                "allowed_kinds": list(policy.get("allowed_kinds") or []),
                "preferred_kind": policy.get("preferred_kind"),
                "required": policy.get("required"),
            }
        for req in contract.get("requirements") or []:
            verifies = verify_refs.get((label, req["id"]), [])
            verify_slices = [v["verify_slice"] for v in verifies]
            methods = list(dict.fromkeys(
                str(v.get("method") or "") for v in verifies
                if str(v.get("method") or "").strip()))
            refs = req.get("acceptance_refs") or []
            if not refs:
                refs = [""]
            for ref in refs:
                display = _display_acceptance(
                    ref, own_acceptance=node["acceptance"],
                    known_display=known_display,
                    brief_acceptance=brief_acceptance)
                rows.append({
                    "acceptance": display,
                    "acceptance_ref": str(ref),
                    "producer_slice": label,
                    "producer_logical_step": node["local_id"],
                    "producer_title": str(node["raw"].get("title") or label),
                    "requirement_id": req["id"],
                    "requirement_kind": (req.get("kinds") or [""])[0],
                    "requirement_kinds": list(req.get("kinds") or []),
                    "requirement_description": req.get("description"),
                    "deliverables": (
                        list(req.get("deliverables") or [])
                        or list(contract.get("step_deliverables") or [])),
                    "candidate_source": candidate_source,
                    "verify_slices": verify_slices,
                    "verification_methods": methods,
                    "verifier_roles": list(dict.fromkeys(
                        str(v.get("verifier_role") or "") for v in verifies
                        if str(v.get("verifier_role") or "").strip())),
                    "covered_by_verify": bool(verify_slices),
                })
    return {
        "ok": not issues,
        "rows": rows,
        "verifications": verify_infos,
        "uncovered_acceptance": uncovered,
        "blocking": [format_issue_message(i) for i in issues],
        "issues": issues,
    }


def format_issue_message(issue: dict) -> str:
    text = f"[{issue.get('code')}] {issue.get('message')}"
    fix = issue.get("fix")
    if fix:
        text += f" (fix: {fix})"
    return text


# ---- public entrypoints ---------------------------------------------------


def _task_context(conn: sqlite3.Connection | None,
                  task_id: str | None) -> dict | None:
    if conn is None or not task_id:
        return None
    try:
        row = conn.execute(
            "SELECT title, description, type, tags_json FROM tasks WHERE id=?",
            (str(task_id),)).fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    task = {
        "title": row["title"],
        "description": row["description"],
        "type": row["type"],
    }
    try:
        tags = json.loads(row["tags_json"] or "[]")
        if isinstance(tags, list):
            task["tags"] = tags
    except (TypeError, ValueError):
        pass
    return task


def _confirmed_brief(conn: sqlite3.Connection | None,
                     task_id: str | None) -> dict | None:
    if conn is None or not task_id:
        return None
    try:
        from . import clarification as clarification_service
        return clarification_service.confirmed_brief(conn, str(task_id))
    except Exception:  # noqa: BLE001——矩阵/校验降级到步骤验收，不阻断读取
        return None


def validate_definition_contracts(conn: sqlite3.Connection | None,
                                  task_id: str | None, definition: dict, *,
                                  template: bool = False,
                                  role_mapping: dict | None = None,
                                  brief: dict | None = None,
                                  task: dict | None = None,
                                  enforce_contracts: bool = True) -> dict | None:
    """Hard-fail new draft/definition validation; legacy callers opt out.

    New planning drafts, approvals and new workflow creation enforce structured
    evidence/verification contracts by default (a contract-less draft is
    rejected). Historical replay/restart callers pass ``enforce_contracts=False``.
    """
    if not enforce_contracts and not tree_has_contract_fields(definition):
        return None
    analysis = analyze_tree(
        definition, template=template, role_mapping=role_mapping,
        brief=brief if brief is not None else _confirmed_brief(conn, task_id),
        task=task if task is not None else _task_context(conn, task_id),
        enforce_contracts=enforce_contracts)
    if analysis["issues"]:
        raise ConflictError(format_issues(analysis["issues"]))
    return analysis


def build_coverage_matrix(tree: dict, *, template: bool = False,
                          role_mapping: dict | None = None,
                          brief: dict | None = None,
                          task: dict | None = None,
                          enforce_contracts: bool = True) -> dict:
    """Build the Evidence Coverage Matrix for a draft/definition tree."""
    if not isinstance(tree, dict):
        return {"ok": True, "rows": [], "verifications": [],
                "uncovered_acceptance": [], "blocking": [], "issues": []}
    analysis = analyze_tree(
        tree, template=template, role_mapping=role_mapping,
        brief=brief, task=task, enforce_contracts=enforce_contracts)
    return analysis["matrix"]


def matrix_for_definition(conn: sqlite3.Connection | None,
                          task_id: str | None, definition: dict, *,
                          template: bool = False,
                          role_mapping: dict | None = None,
                          brief: dict | None = None,
                          enforce_contracts: bool = True) -> dict:
    return build_coverage_matrix(
        definition, template=template, role_mapping=role_mapping,
        brief=brief if brief is not None else _confirmed_brief(conn, task_id),
        task=_task_context(conn, task_id),
        enforce_contracts=enforce_contracts)


def validate_for_approval(conn: sqlite3.Connection | None,
                          task_id: str | None, tree: dict, *,
                          template: bool = False,
                          role_mapping: dict | None = None) -> dict | None:
    """Re-validate contracts at the final human approval gate."""
    if template and not role_mapping and isinstance(tree, dict):
        binding = tree.get("meeple_role_binding")
        if isinstance(binding, dict):
            role_mapping = dict(binding)
    return validate_definition_contracts(
        conn, task_id, tree, template=template, role_mapping=role_mapping,
        enforce_contracts=True)


def requirement_ids_for_step(step: dict) -> list[str]:
    """Stable requirement ids declared on a step/Logical Step."""
    contract = canonical_contract_fields(step).get("evidence_contract")
    if not isinstance(contract, dict):
        return []
    raw = contract.get("requirements")
    if not isinstance(raw, list):
        return []
    return [
        str(item.get("id")).strip()
        for item in raw if isinstance(item, dict) and str(item.get("id") or "").strip()
    ]
