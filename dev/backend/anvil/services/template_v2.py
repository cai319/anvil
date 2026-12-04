"""Template v2: Meeple slots and Logical Steps (#214).

A v2 template is the logical layer only: no concrete Role, no cycle instance.
It compiles to a workflow definition by mapping each Meeple to a role slug; the
runtime cycle Split Plan is produced later by the loop producer.
"""
from __future__ import annotations

import re

from ..util import ConflictError

MEEPLE_RE = re.compile(r"^meeple_[a-z0-9_]+$")
STEP_KINDS = {"flat", "loop", "split_plan"}
LOOP_KINDS = {"delivery", "verification", "integration", "refactor"}
FORBIDDEN_KEYS = {
    "role_slots", "role_slot", "role_slug", "role", "execute_role",
    "verify_role", "reviewer_role", "decision_role", "lead_role",
    "cycles", "cycle_key", "cycle_id",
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
        if kind in ("flat", "split_plan"):
            slot = str(raw.get("meeple_slot") or "")
            if not slot:
                issues.append(_issue("error", "missing_meeple_slot",
                                     f"步骤 {sid} 缺少 meeple_slot", node_id=sid))
            elif slot not in slots:
                issues.append(_issue("error", "unknown_meeple_slot",
                                     f"步骤 {sid} 引用未知 Meeple {slot}",
                                     node_id=sid, slot_key=slot))
            for field in ("verifier_meeple", "reviewer_meeple"):
                ref = str(raw.get(field) or "")
                if ref and ref not in slots:
                    issues.append(_issue("error", "unknown_meeple_ref",
                                         f"步骤 {sid} 的 {field} 引用未知 Meeple {ref}",
                                         node_id=sid, slot_key=ref))
            _text_list(raw.get("entry"), field="entry", issues=issues, node_id=sid)
            _text_list(raw.get("acceptance"), field="acceptance", issues=issues,
                       node_id=sid)
        else:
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
                if lid in logical_ids:
                    issues.append(_issue("error", "duplicate_logical_step",
                                         f"步骤 {sid} 重复 Logical Step {lid}",
                                         node_id=sid))
                logical_ids.add(lid)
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
                _text_list(logical.get("entry"), field="entry", issues=issues,
                           node_id=f"{sid}.{lid}")
                _text_list(logical.get("acceptance"), field="acceptance",
                           issues=issues, node_id=f"{sid}.{lid}")
    return issues


def _mapping_for(definition: dict, meeple_role_binding: dict[str, str]) -> dict[str, str]:
    used: set[str] = set()
    for step in definition.get("steps") or []:
        if not isinstance(step, dict):
            continue
        for field in ("meeple_slot", "verifier_meeple", "reviewer_meeple"):
            if step.get(field):
                used.add(str(step[field]))
        loop = step.get("loop")
        if isinstance(loop, dict):
            for logical in loop.get("body") or []:
                if isinstance(logical, dict) and logical.get("meeple_slot"):
                    used.add(str(logical["meeple_slot"]))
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
        if kind in ("flat", "split_plan"):
            base["role"] = mapping[str(raw["meeple_slot"])]
            if kind == "split_plan":
                base["kind"] = "plan_slices"
            steps.append(base)
            continue
        loop = raw["loop"]
        body = []
        roles: dict[str, str] = {}
        for logical in loop.get("body") or []:
            lid = str(logical.get("logical_step_id") or logical.get("id") or "")
            role = mapping[str(logical["meeple_slot"])]
            roles[lid] = role
            body.append({
                "id": lid,
                "title": str(logical.get("title") or lid),
                "role": role,
                "entry": list(logical.get("entry") or []),
                "acceptance": list(logical.get("acceptance") or []),
                "depends_on": list(logical.get("depends_on") or []),
                "subagent_hint": bool(logical.get("subagent_hint")),
            })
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
        for field in ("meeple_slot", "verifier_meeple", "reviewer_meeple"):
            if step.get(field):
                used.add(str(step[field]))
        loop = step.get("loop")
        if isinstance(loop, dict):
            for logical in loop.get("body") or []:
                if isinstance(logical, dict) and logical.get("meeple_slot"):
                    used.add(str(logical["meeple_slot"]))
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
            "entry": list(raw.get("entry") or []),
            "acceptance": list(raw.get("acceptance") or []),
            "logical_steps": [],
        }
        loop = raw.get("loop")
        if isinstance(loop, dict):
            item["loop_key"] = loop.get("loop_key")
            item["loop_kind"] = loop.get("loop_kind")
            item["logical_steps"] = [
                {
                    "logical_step_id": logical.get("logical_step_id")
                    or logical.get("id"),
                    "title": logical.get("title"),
                    "meeple_slot": logical.get("meeple_slot"),
                    "entry": list(logical.get("entry") or []),
                    "acceptance": list(logical.get("acceptance") or []),
                }
                for logical in (loop.get("body") or [])
                if isinstance(logical, dict)
            ]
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
