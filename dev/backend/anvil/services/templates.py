"""可复用工作流模板：Meeple、版本、导入、校验与套用。

模板是人工维护的 definition 草案；发布后的版本不可变。模板不会直接被运行时
解析：应用时先编译成现有 workflow definition，再走 `validate_definition` /
`create_workflow`，因此不复制 workflow 引擎的 DAG/loop 规则。
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from copy import deepcopy

from .. import config
from ..util import ConflictError, jdumps, jloads, new_id, now_iso
from . import ledger
from . import roles as roles_service
from . import tasks as tasks_service
from . import workflow as workflow_service

MAX_STEPS = 100
MAX_SLOTS = 30
MAX_DEFINITION_BYTES = 256 * 1024
MAX_LAYOUT_BYTES = 64 * 1024
MAX_TEXT = 8000
SLOT_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")
TOKEN_RE = re.compile(r"\{\{slot:([A-Za-z0-9_-]+)\}\}")
MENTION_RE = re.compile(r"@([A-Za-z0-9_-]+)")
STEP_KINDS = {"task", "decision", "plan_slices"}
LOOP_PHASES = ("scope", "execute", "verify", "fix", "verify2", "decide")
LOOP_PHASE_LABELS = {
    "scope": "范围确认", "execute": "执行", "verify": "验证",
    "fix": "修复", "verify2": "复验", "decide": "决策",
}
ROLE_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
ROLE_SLUG_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
STEP_FIELDS = {
    "id", "title", "kind", "role_slot", "reviewer_slot", "depends_on",
    "instructions", "entry", "acceptance", "gate", "contract", "on_reject",
    "max_rework", "subagent_hint", "loop",
}

# #293: built-in audit/review workflow template. It is only installed while
# ACCEPTANCE_STEP_ENABLED is on; with the flag off existing deployments and
# task behaviour are byte-identical to before the rollout.
BUILTIN_AUDIT_TEMPLATE_KEY = "audit-release-acceptance"
BUILTIN_AUDIT_TEMPLATE_NAME = "审计 / 发布评审（显式验收）"
BUILTIN_AUDIT_TEMPLATE = {
    "schema_version": 2,
    "meeple_slots": [
        {"meeple_key": "meeple_auditor", "label": "审计执行者"},
        {"meeple_key": "meeple_reviewer", "label": "复核者"},
        {"meeple_key": "meeple_releaser", "label": "放行决策者"},
    ],
    "steps": [
        {"step_id": "AUDIT", "kind": "flat", "title": "执行审计",
         "meeple_slot": "meeple_auditor",
         "acceptance": ["覆盖任务范围并给出可复核证据"]},
        {"step_id": "REVIEW", "kind": "flat", "title": "复核发现",
         "meeple_slot": "meeple_reviewer", "depends_on": ["AUDIT"],
         "acceptance": ["逐条复核发现、证据与误报结论"]},
        {"step_id": "RELEASE", "kind": "decision", "title": "放行 / 打回",
         "meeple_slot": "meeple_releaser", "depends_on": ["REVIEW"],
         "on_reject": ["AUDIT"], "decision_authority": "human",
         "risk_level": "high", "reversible": True,
         "decision_question": "审计结论与风险是否可接受并放行？",
         "decision_options": [
             {"decision": "approve", "label": "放行"},
             {"decision": "reject", "label": "打回", "requires_note": True},
         ],
         "accepts_task": True},
    ],
}


def _issue(severity: str, code: str, message: str, *, node_id: str | None = None,
           slot_key: str | None = None) -> dict:
    return {
        "severity": severity, "code": code, "message": message,
        "node_id": node_id, "slot_key": slot_key,
    }


def _definition_hash(definition: dict) -> str:
    return hashlib.sha256(jdumps(definition).encode("utf-8")).hexdigest()


def _slots(definition: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}
    if definition.get("schema_version") == 2:
        for raw in definition.get("meeple_slots") or []:
            if isinstance(raw, dict) and str(raw.get("meeple_key") or ""):
                out[str(raw["meeple_key"])] = raw
        return out
    for raw in definition.get("role_slots") or []:
        if isinstance(raw, dict) and str(raw.get("key") or ""):
            out[str(raw["key"])] = raw
    return out


def _steps(definition: dict) -> list[dict]:
    return [s for s in (definition.get("steps") or []) if isinstance(s, dict)]


def used_slot_keys(definition: dict) -> set[str]:
    used: set[str] = set()
    if definition.get("schema_version") == 2:
        # Single shared scan for steps, loop bodies, verifiers and reviewers.
        from .template_v2 import used_meeple_keys
        return used_meeple_keys(definition)
    for step in _steps(definition):
        if step.get("role_slot"):
            used.add(str(step["role_slot"]))
        if step.get("reviewer_slot"):
            used.add(str(step["reviewer_slot"]))
        step_loop = step.get("loop")
        if isinstance(step_loop, dict):
            for logical in step_loop.get("body") or []:
                if isinstance(logical, dict) and logical.get("role_slot"):
                    used.add(str(logical["role_slot"]))
    loop = definition.get("loop")
    if isinstance(loop, dict):
        for phase in LOOP_PHASES:
            spec = loop.get(phase)
            if isinstance(spec, dict) and spec.get("role_slot"):
                used.add(str(spec["role_slot"]))
    for raw in definition.get("verification") or []:
        if isinstance(raw, dict) and raw.get("verifier_slot"):
            used.add(str(raw["verifier_slot"]))
    return used


def _slot_role_name(slot: dict) -> str:
    role = str(slot.get("role") or slot.get("default_role")
               or slot.get("bound_role") or "").strip()
    if role:
        return role
    key = str(slot.get("key") or slot.get("meeple_key") or "")
    if key.startswith("role_"):
        return key[5:]
    suggested = slot.get("suggested_roles") or []
    if suggested:
        return str(suggested[0])
    return key


def _slot_binding_context(definition: dict, key: str) -> list[str]:
    """Cindy 规划时需要的绑定步骤上下文：步骤、依赖、验收。"""
    steps = _steps(definition)
    by_id = {str(step.get("id")): step for step in steps}
    out: list[str] = []
    for step in steps:
        if str(step.get("role_slot") or "") != key and str(step.get("reviewer_slot") or "") != key:
            continue
        sid = str(step.get("id") or "")
        title = str(step.get("title") or sid)
        deps = [
            f"{dep} · {by_id[str(dep)].get('title') or dep}"
            for dep in (step.get("depends_on") or []) if str(dep) in by_id
        ]
        acceptance = [str(x) for x in (step.get("acceptance") or []) if str(x).strip()]
        parts = [f"{sid}「{title}」"]
        if deps:
            parts.append("依赖：" + "、".join(deps))
        if acceptance:
            parts.append(f"验收 {len(acceptance)} 条：" + "；".join(acceptance[:3])
                         + ("…" if len(acceptance) > 3 else ""))
        out.append("；".join(parts))
    loop = definition.get("loop")
    if isinstance(loop, dict):
        for phase in LOOP_PHASES:
            spec = loop.get(phase)
            if isinstance(spec, dict) and str(spec.get("role_slot") or "") == key:
                out.append(f"loop.{phase}「{spec.get('title') or LOOP_PHASE_LABELS[phase]}」")
    return out


def _text_slots(value) -> set[str]:
    found: set[str] = set()
    if isinstance(value, str):
        found.update(TOKEN_RE.findall(value))
    elif isinstance(value, list):
        for item in value:
            found.update(_text_slots(item))
    elif isinstance(value, dict):
        for item in value.values():
            found.update(_text_slots(item))
    return found


def _shape_issues(definition: dict, layout: dict | None = None) -> list[dict]:
    issues: list[dict] = []
    if not isinstance(definition, dict):
        return [_issue("error", "invalid_definition", "模板 definition 必须是对象")]
    slots_list = definition.get("role_slots")
    if not isinstance(slots_list, list):
        issues.append(_issue("error", "role_slots", "role_slots 必须是数组"))
        slots_list = []
    if len(slots_list) > MAX_SLOTS:
        issues.append(_issue("error", "too_many_slots", f"Meeple 最多 {MAX_SLOTS} 个"))
    seen_slots: set[str] = set()
    for raw in slots_list:
        if not isinstance(raw, dict):
            issues.append(_issue("error", "invalid_slot", "Meeple 必须是对象"))
            continue
        key = str(raw.get("key") or "")
        if not SLOT_KEY_RE.match(key):
            issues.append(_issue("error", "invalid_slot_key", f"非法 Meeple ID: {key!r}",
                                 slot_key=key or None))
        elif key in seen_slots:
            issues.append(_issue("error", "duplicate_slot", f"重复 Meeple: {key}", slot_key=key))
        seen_slots.add(key)
        if not str(raw.get("label") or "").strip():
            issues.append(_issue("error", "slot_label", f"Meeple {key} 缺少名称",
                                 slot_key=key))
        suggested = raw.get("suggested_roles")
        if suggested is not None and not isinstance(suggested, list):
            issues.append(_issue("error", "slot_suggested", f"Meeple {key} 的 suggested_roles 必须是数组",
                                 slot_key=key))
        description = raw.get("description")
        if description is not None and not isinstance(description, str):
            issues.append(_issue("error", "slot_description",
                                 f"Meeple {key} 的 description 必须是字符串", slot_key=key))
        role_name = raw.get("role")
        if role_name is not None:
            role_name = str(role_name)
            if not ROLE_NAME_RE.match(role_name):
                issues.append(_issue("error", "slot_role",
                                     f"Meeple {key} 的 role 名必须是 2–32 位小写英文、数字、- 或 _",
                                     slot_key=key))
            elif key != f"role_{role_name}":
                issues.append(_issue("warning", "slot_role_key_mismatch",
                                     f"Meeple {key} 的 key 与 role 名不一致，建议使用 role_{role_name}",
                                     slot_key=key))
        bound = raw.get("bound_role")
        if bound is not None:
            bound = str(bound)
            if not ROLE_SLUG_RE.match(bound):
                issues.append(_issue("error", "slot_bound_role",
                                     f"Meeple {key} 的绑定角色 slug 非法", slot_key=key))
    steps = definition.get("steps")
    if not isinstance(steps, list) or not steps:
        issues.append(_issue("error", "no_steps", "模板至少需要一个步骤"))
        steps = []
    if len(steps) > MAX_STEPS:
        issues.append(_issue("error", "too_many_steps", f"模板步骤最多 {MAX_STEPS} 个"))
    seen_ids: set[str] = set()
    for raw in steps:
        if not isinstance(raw, dict):
            issues.append(_issue("error", "invalid_step", "步骤必须是对象"))
            continue
        sid = str(raw.get("id") or "")
        if not sid:
            issues.append(_issue("error", "missing_step_id", "步骤缺少 id"))
            continue
        if sid in seen_ids:
            issues.append(_issue("error", "duplicate_step", f"重复步骤 id: {sid}", node_id=sid))
        seen_ids.add(sid)
        if str(raw.get("kind") or "task") not in STEP_KINDS:
            issues.append(_issue("error", "invalid_kind", f"步骤 {sid} 的 kind 非法", node_id=sid))
        # loop 容器步骤本身没有单一执行角色：角色由 body 内每个 Logical Step
        # 各自声明；Cindy 规划的 loop 步骤通常不写容器 role。若容器也声明了
        # role_slot，仍照常校验它是否指向已知 Meeple。
        step_loop = raw.get("loop")
        body = step_loop.get("body") if isinstance(step_loop, dict) else None
        has_body = isinstance(body, list) and len(body) > 0
        slot = str(raw.get("role_slot") or "")
        if not slot and not has_body:
            issues.append(_issue("error", "missing_role_slot", f"步骤 {sid} 缺少 role_slot", node_id=sid))
        elif slot and slot not in seen_slots:
            issues.append(_issue("error", "unknown_role_slot",
                                 f"步骤 {sid} 引用未知 Meeple {slot}", node_id=sid, slot_key=slot))
        if has_body:
            for logical in body:
                if not isinstance(logical, dict):
                    issues.append(_issue("error", "invalid_logical_step",
                                         f"步骤 {sid} 的 loop body 项必须是对象", node_id=sid))
                    continue
                lid = str(logical.get("id") or logical.get("logical_step_id") or sid)
                logical_slot = str(logical.get("role_slot") or "")
                if not logical_slot:
                    issues.append(_issue("error", "missing_role_slot",
                                         f"步骤 {lid} 缺少 role_slot", node_id=lid))
                elif logical_slot not in seen_slots:
                    issues.append(_issue("error", "unknown_role_slot",
                                         f"步骤 {lid} 引用未知 Meeple {logical_slot}",
                                         node_id=lid, slot_key=logical_slot))
                logical_reviewer = str(logical.get("reviewer_slot") or "")
                if logical_reviewer and logical_reviewer not in seen_slots:
                    issues.append(_issue("error", "unknown_reviewer_slot",
                                         f"步骤 {lid} 引用未知 reviewer Meeple {logical_reviewer}",
                                         node_id=lid, slot_key=logical_reviewer))
        reviewer = str(raw.get("reviewer_slot") or "")
        if reviewer and reviewer not in seen_slots:
            issues.append(_issue("error", "unknown_reviewer_slot",
                                 f"步骤 {sid} 引用未知 reviewer Meeple {reviewer}",
                                 node_id=sid, slot_key=reviewer))
        if raw.get("gate") and not reviewer:
            issues.append(_issue("warning", "gate_without_reviewer",
                                 f"审核门 {sid} 未设置 reviewer Meeple", node_id=sid))
        if reviewer and reviewer == slot:
            issues.append(_issue("error", "reviewer_role_conflict",
                                 f"步骤 {sid} 的审核人与执行人不能是同一个 Meeple",
                                 node_id=sid, slot_key=reviewer))
        title = str(raw.get("title") or "")
        if len(title) > 56:
            issues.append(_issue("warning", "long_title",
                                 f"步骤 {sid} 标题超过 56 字，图谱会截断", node_id=sid))
    loop = definition.get("loop")
    if loop is not None:
        if not isinstance(loop, dict):
            issues.append(_issue("error", "invalid_loop", "loop 必须是对象"))
        else:
            for phase in LOOP_PHASES:
                spec = loop.get(phase)
                if spec is None:
                    continue
                if not isinstance(spec, dict):
                    issues.append(_issue("error", "invalid_loop_phase", f"loop.{phase} 必须是对象"))
                    continue
                slot = str(spec.get("role_slot") or "")
                if not slot:
                    issues.append(_issue("error", "loop_role_slot",
                                         f"loop.{phase} 缺少 role_slot", slot_key=phase))
                elif slot not in seen_slots:
                    issues.append(_issue("error", "unknown_loop_slot",
                                         f"loop.{phase} 引用未知 Meeple {slot}",
                                         slot_key=slot))
    for raw in definition.get("verification") or []:
        if isinstance(raw, dict) and raw.get("verifier_slot"):
            slot = str(raw["verifier_slot"])
            if slot not in seen_slots:
                issues.append(_issue("error", "unknown_verifier_slot",
                                     f"验证矩阵引用未知 Meeple {slot}", slot_key=slot))
    # 静态可达性：没有根节点 / 从根不可达的步骤通常是 AI 生成或手工编辑遗漏。
    step_deps = {
        str(raw.get("id")): [str(dep) for dep in (raw.get("depends_on") or [])]
        for raw in steps if isinstance(raw, dict) and raw.get("id")
    }
    roots = [sid for sid, deps in step_deps.items() if not deps]
    if step_deps and not roots:
        issues.append(_issue("error", "no_entry",
                             "模板没有无依赖的入口步骤（可能存在环）"))
    reachable: set[str] = set()
    stack = list(roots)
    while stack:
        current = stack.pop()
        if current in reachable:
            continue
        reachable.add(current)
        for sid, deps in step_deps.items():
            if current in deps and sid not in reachable:
                stack.append(sid)
    for sid in step_deps:
        if roots and sid not in reachable:
            issues.append(_issue("error", "unreachable_step",
                                 f"步骤 {sid} 从入口不可达", node_id=sid))
    used = used_slot_keys(definition)
    for key in seen_slots - used:
        issues.append(_issue("warning", "unused_slot",
                             f"Meeple {key} 未被任何步骤或 loop 使用",
                             slot_key=key))
    if len(jdumps(definition).encode("utf-8")) > MAX_DEFINITION_BYTES:
        issues.append(_issue("error", "definition_too_large", "模板 definition 超过大小限制"))
    if layout is not None:
        if not isinstance(layout, dict):
            issues.append(_issue("error", "invalid_layout", "layout 必须是对象"))
        elif len(jdumps(layout).encode("utf-8")) > MAX_LAYOUT_BYTES:
            issues.append(_issue("error", "layout_too_large", "layout 超过大小限制"))
    for key in _text_slots(definition):
        if key not in seen_slots:
            issues.append(_issue("error", "unknown_text_slot",
                                 f"文本占位符引用未知 Meeple {key}", slot_key=key))
    return issues


def _synthetic_mapping(definition: dict) -> dict[str, str]:
    """模板校验用的 slot→role 映射。

    优先使用 Meeple 声明的默认角色（导入/图形编辑都会写入），这样 loop body
    的角色存在性校验能落到真实 role_slug 上；未声明角色的槽位才退回占位符。
    """
    mapping: dict[str, str] = {}
    for i, (key, slot) in enumerate(_slots(definition).items()):
        role = str(slot.get("role") or slot.get("bound_role") or "").strip()
        mapping[key] = role or f"__slot_{i}"
    return mapping


def _substitute(value, mapping: dict[str, str]):
    if isinstance(value, str):
        return TOKEN_RE.sub(lambda m: mapping.get(m.group(1), m.group(0)), value)
    if isinstance(value, list):
        return [_substitute(x, mapping) for x in value]
    if isinstance(value, dict):
        return {k: _substitute(v, mapping) for k, v in value.items()}
    return value


def compile_definition(definition: dict, role_mapping: dict[str, str]) -> dict:
    """把 role_slot / meeple_slot 模板编译成 workflow definition。"""
    if definition.get("schema_version") == 2:
        from .template_v2 import compile_template_v2
        return compile_template_v2(definition, role_mapping)
    slots = _slots(definition)
    used = used_slot_keys(definition)
    missing = sorted(k for k in used if not role_mapping.get(k))
    if missing:
        raise ConflictError("missing role mapping for slots: " + ", ".join(missing))
    unknown = sorted(k for k in used if k not in slots)
    if unknown:
        raise ConflictError("unknown role slots: " + ", ".join(unknown))
    out = deepcopy(definition)
    out.pop("role_slots", None)
    out.pop("schema_version", None)
    out.pop("layout", None)
    for step in out.get("steps") or []:
        if not isinstance(step, dict):
            continue
        slot = str(step.pop("role_slot", "") or "")
        if slot:
            step["role"] = role_mapping[slot]
        reviewer = str(step.pop("reviewer_slot", "") or "")
        if reviewer:
            step["reviewer"] = role_mapping[reviewer]
        step_loop = step.get("loop")
        if isinstance(step_loop, dict):
            for logical in step_loop.get("body") or []:
                if not isinstance(logical, dict):
                    continue
                logical_slot = str(logical.pop("role_slot", "") or "")
                if logical_slot:
                    logical["role"] = role_mapping[logical_slot]
    loop = out.get("loop")
    if isinstance(loop, dict):
        for phase in LOOP_PHASES:
            spec = loop.get(phase)
            if isinstance(spec, dict):
                slot = str(spec.pop("role_slot", "") or "")
                if slot:
                    spec["role"] = role_mapping[slot]
    for raw in out.get("verification") or []:
        if isinstance(raw, dict):
            slot = str(raw.pop("verifier_slot", "") or "")
            if slot:
                raw["verifier_role"] = role_mapping[slot]
    return _substitute(out, role_mapping)


def validate_template(conn: sqlite3.Connection, definition: dict,
                      layout: dict | None = None) -> list[dict]:
    if definition.get("schema_version") == 2:
        from .template_v2 import validate_template_v2
        return validate_template_v2(definition)
    issues = _shape_issues(definition, layout)
    if any(i["severity"] == "error" for i in issues):
        return issues
    compiled = compile_definition(definition, _synthetic_mapping(definition))
    # 新模板必须分离 decide/verify：忽略仅用于存量套用的放行标记，防止
    # 模板定义自带标记绕过“新模板”规则。
    from .workflow_definition import LEGACY_EQUAL_ROLE_MARKER
    compiled.pop(LEGACY_EQUAL_ROLE_MARKER, None)
    try:
        workflow_service.validate_definition(conn, compiled)
    except ConflictError as exc:
        message = str(exc)
        match = re.search(r"\bstep\s+([A-Za-z0-9_.-]+)", message)
        issues.append(_issue("error", "workflow_invalid", message,
                             node_id=match.group(1) if match else None))
    # 运行期 _dynamic_slice_steps 比 _validate_loop 多校验 verify2 的差异；
    # 模板发布前必须提前拦住，避免运行到切片阶段才失败。
    loop = definition.get("loop")
    if isinstance(loop, dict):
        def slot_of(phase: str) -> str:
            spec = loop.get(phase)
            return str(spec.get("role_slot") or "") if isinstance(spec, dict) else ""
        verify2 = slot_of("verify2")
        if verify2 and verify2 in {slot_of("execute"), slot_of("fix")}:
            issues.append(_issue(
                "error", "verify2_role_conflict",
                "loop.verify2 不能与 execute/fix 使用同一个 Meeple", slot_key=verify2))
    return issues


def _version_row(row) -> dict | None:
    if row is None:
        return None
    d = dict(row)
    d["definition"] = jloads(d.pop("definition_json", "{}"), {})
    d["origin_definition"] = jloads(d.pop("origin_definition_json", None), None)
    d["layout"] = jloads(d.pop("layout_json", "{}"), {})
    d["validation"] = jloads(d.pop("validation_json", "[]"), [])
    d["tags"] = jloads(d.pop("tags_json", "[]"), [])
    d["provenance"] = jloads(d.pop("provenance_json", "{}"), {})
    d["state"] = d.get("state") or "draft"
    return d


def _template_row(row) -> dict:
    d = dict(row)
    d["tags"] = jloads(d.pop("tags_json", "[]"), [])
    d["source_ref"] = jloads(d.pop("source_ref_json", "{}"), {})
    return d


def _template_usage(conn: sqlite3.Connection, tid: str) -> dict:
    """模板引用计数：历史 workflow + 活跃 workflow + 活跃任务规划种子。"""
    workflow_refs = conn.execute(
        "SELECT COUNT(*) AS n FROM workflows WHERE template_id=?", (tid,)
    ).fetchone()["n"]
    active_workflows = conn.execute(
        "SELECT COUNT(*) AS n FROM workflows WHERE template_id=? "
        "AND status NOT IN ('done','closed','terminated')", (tid,)
    ).fetchone()["n"]
    active_seeds = conn.execute(
        "SELECT COUNT(*) AS n FROM tasks "
        "WHERE status NOT IN ('done','closed') "
        "AND plan_seed_json IS NOT NULL "
        "AND json_valid(plan_seed_json) "
        "AND json_extract(plan_seed_json, '$.template_id')=?",
        (tid,),
    ).fetchone()["n"]
    return {
        "usage_count": workflow_refs,
        "active_workflow_count": active_workflows,
        "active_seed_count": active_seeds,
    }


def _definition_schema_version(conn: sqlite3.Connection, tid: str,
                               version: int | None) -> int | None:
    if not version:
        return None
    row = conn.execute(
        "SELECT definition_json FROM workflow_template_versions "
        "WHERE template_id=? AND version=?", (tid, version)).fetchone()
    if row is None:
        return None
    definition = jloads(row["definition_json"], {})
    value = definition.get("schema_version")
    return int(value) if isinstance(value, (int, float)) else None


def list_templates(conn: sqlite3.Connection, q: str | None = None,
                   status: str | None = None) -> list[dict]:
    where, params = [], []
    if status:
        where.append("status=?")
        params.append(status)
    if q:
        where.append("(name LIKE ? OR description LIKE ?)")
        like = f"%{q}%"
        params.extend([like, like])
    sql = "SELECT * FROM workflow_templates"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY updated_at DESC"
    out = []
    for row in conn.execute(sql, params):
        d = _template_row(row)
        dv = d.get("draft_version")
        pv = d.get("published_version")
        d["has_draft"] = bool(dv)
        d["has_published"] = bool(pv)
        schema_version = _definition_schema_version(conn, d["id"], dv)
        if schema_version is None:
            schema_version = _definition_schema_version(conn, d["id"], pv)
        d["schema_version"] = schema_version
        d["legacy"] = schema_version != 2
        d.update(_template_usage(conn, d["id"]))
        out.append(d)
    return out


def get_template(conn: sqlite3.Connection, tid: str) -> dict | None:
    row = conn.execute("SELECT * FROM workflow_templates WHERE id=?", (tid,)).fetchone()
    if not row:
        return None
    d = _template_row(row)
    d.update(_template_usage(conn, tid))
    draft = None
    if d.get("draft_version"):
        draft = _version_row(conn.execute(
            "SELECT * FROM workflow_template_versions WHERE template_id=? AND version=?",
            (tid, d["draft_version"])).fetchone())
    published = None
    if d.get("published_version"):
        published = _version_row(conn.execute(
            "SELECT * FROM workflow_template_versions WHERE template_id=? AND version=?",
            (tid, d["published_version"])).fetchone())
    d["draft"] = draft
    d["published"] = published
    # Match list_templates: a definition without schema_version is legacy v1.
    schema_version = None
    for source in (draft, published):
        if not source:
            continue
        value = (source.get("definition") or {}).get("schema_version")
        if isinstance(value, (int, float)):
            schema_version = int(value)
            break
    d["schema_version"] = schema_version
    d["legacy"] = schema_version != 2
    d["versions"] = [
        {"version": r["version"], "state": r["state"], "revision": r["revision"],
         "created_at": r["created_at"], "published_at": r["published_at"]}
        for r in conn.execute(
            "SELECT version,state,revision,created_at,published_at "
            "FROM workflow_template_versions WHERE template_id=? ORDER BY version DESC",
            (tid,))
    ]
    return d


def _blank_definition() -> dict:
    return {"schema_version": 1, "role_slots": [], "steps": []}


# 运行期子任务不属于模板定义：模板只描述步骤/循环，执行期派生的委派/派遣
# 是临时工作。导入或保存模板时一律剥离，避免把历史子任务带进模板。
_RUNTIME_TASK_KEYS = (
    "tasks", "delegations", "subtasks", "dispatches", "task_children",
    "delegation_requests",
)


def _strip_runtime_tasks(definition: dict) -> dict:
    if not isinstance(definition, dict):
        return definition
    return {key: value for key, value in definition.items()
            if key not in _RUNTIME_TASK_KEYS}


def create_template(conn: sqlite3.Connection, name: str, description: str = "",
                    definition: dict | None = None, layout: dict | None = None,
                    tags: list[str] | None = None, use_mode: str = "both",
                    created_by: str = "human", source_kind: str = "manual",
                    source_ref: dict | None = None,
                    origin_definition: dict | None = None) -> dict:
    name = str(name or "").strip()
    if not name:
        raise ConflictError("template name is required")
    definition = _strip_runtime_tasks(
        deepcopy(definition or _blank_definition()))
    layout = layout or {}
    now = now_iso()
    tid = new_id()
    version = 1
    issues = validate_template(conn, definition, layout)
    conn.execute(
        "INSERT INTO workflow_templates "
        "(id,name,description,tags_json,use_mode,status,source_kind,source_ref_json,"
        " draft_version,published_version,created_by,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (tid, name, description, jdumps(tags or []), use_mode, "active", source_kind,
         jdumps(source_ref or {}), version, None, created_by, now, now),
    )
    conn.execute(
        "INSERT INTO workflow_template_versions "
        "(template_id,version,state,name,description,tags_json,definition_json,"
        " origin_definition_json,layout_json,validation_json,definition_hash,revision,"
        " based_on_version,provenance_json,created_by,created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (tid, version, "draft", name, description, jdumps(tags or []), jdumps(definition),
         jdumps(origin_definition) if origin_definition is not None else None,
         jdumps(layout), jdumps(issues), _definition_hash(definition), 1, None,
         jdumps(source_ref or {}), created_by, now),
    )
    conn.commit()
    return get_template(conn, tid)  # type: ignore[return-value]


def ensure_builtin_templates(conn: sqlite3.Connection, *,
                             enabled: bool | None = None) -> list[dict]:
    """Install the built-in audit acceptance template when the flag is on.

    Idempotent: returns the newly created templates, or ``[]`` when the feature
    is disabled or the template already exists. Gating here (rather than at
    apply time) keeps flag-off task behaviour unchanged.
    """
    if enabled is None:
        enabled = bool(getattr(config, "ACCEPTANCE_STEP_ENABLED", False))
    if not enabled:
        return []
    existing = conn.execute(
        "SELECT id, published_version, draft_version FROM workflow_templates "
        "WHERE json_extract(source_ref_json, '$.builtin')=?",
        (BUILTIN_AUDIT_TEMPLATE_KEY,)).fetchone()
    if existing is not None:
        if existing["published_version"] is not None:
            return []
        # A previous boot created the row but publish failed (validation error or
        # crash): existence alone is not "installed". Publish the leftover draft
        # so the built-in template converges instead of staying unreachable.
        if existing["draft_version"] is None:
            leftover = conn.execute(
                "SELECT version FROM workflow_template_versions "
                "WHERE template_id=? AND state='draft' "
                "ORDER BY version DESC LIMIT 1",
                (existing["id"],)).fetchone()
            if leftover is None:
                raise ConflictError(
                    "built-in template exists but has no draft to publish")
            conn.execute(
                "UPDATE workflow_templates SET draft_version=?, updated_at=? "
                "WHERE id=?",
                (leftover["version"], now_iso(), existing["id"]))
            conn.commit()
        return [publish(conn, existing["id"],
                        change_note="修复未完成的内置审计模板安装",
                        created_by="system")]
    created = create_template(
        conn,
        name=BUILTIN_AUDIT_TEMPLATE_NAME,
        description=(
            "内置审计/发布评审模板：终止放行 decision 声明 accepts_task，"
            "人类批准即完成任务验收。仅在显式验收步骤功能开启时安装。"),
        definition=deepcopy(BUILTIN_AUDIT_TEMPLATE),
        tags=["audit", "review", "acceptance"],
        use_mode="both",
        created_by="system",
        source_kind="builtin",
        source_ref={"builtin": BUILTIN_AUDIT_TEMPLATE_KEY},
    )
    return [publish(conn, created["id"], change_note="内置审计模板（验收步骤）",
                    created_by="system")]


def _draft_version(conn: sqlite3.Connection, template: dict) -> tuple[int, dict | None]:
    if template.get("draft_version"):
        row = conn.execute(
            "SELECT * FROM workflow_template_versions WHERE template_id=? AND version=?",
            (template["id"], template["draft_version"])).fetchone()
        return int(template["draft_version"]), _version_row(row)
    maxv = conn.execute(
        "SELECT COALESCE(MAX(version),0) AS n FROM workflow_template_versions WHERE template_id=?",
        (template["id"],)).fetchone()["n"]
    version = int(maxv) + 1
    base = template.get("published_version")
    return version, None


def save_draft(conn: sqlite3.Connection, tid: str, definition: dict,
               layout: dict | None = None, name: str | None = None,
               description: str | None = None, tags: list[str] | None = None,
               use_mode: str | None = None, base_revision: int | None = None,
               created_by: str = "human") -> dict:
    template = get_template(conn, tid)
    if template is None:
        raise LookupError(tid)
    if template["status"] == "archived":
        raise ConflictError("template is archived")
    version, existing = _draft_version(conn, template)
    if base_revision is not None and existing and int(existing["revision"]) != int(base_revision):
        raise ConflictError("template revision conflict; reload before saving")
    issues = validate_template(conn, definition, layout or {})
    now = now_iso()
    new_name = str(name if name is not None else template["name"]).strip()
    if not new_name:
        raise ConflictError("template name is required")
    new_desc = description if description is not None else template["description"]
    new_tags = tags if tags is not None else template["tags"]
    new_mode = use_mode or template.get("use_mode") or "both"
    if existing is None:
        origin_definition = None
        base_version = template.get("published_version")
        if base_version:
            base_row = conn.execute(
                "SELECT origin_definition_json FROM workflow_template_versions "
                "WHERE template_id=? AND version=?", (tid, base_version)).fetchone()
            origin_definition = jloads(base_row["origin_definition_json"], None) if base_row else None
        conn.execute(
            "INSERT INTO workflow_template_versions "
            "(template_id,version,state,name,description,tags_json,definition_json,"
            " origin_definition_json,layout_json,validation_json,definition_hash,revision,"
            " based_on_version,provenance_json,created_by,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (tid, version, "draft", new_name, new_desc or "", jdumps(new_tags or []),
             jdumps(definition), jdumps(origin_definition) if origin_definition is not None else None,
             jdumps(layout or {}), jdumps(issues),
             _definition_hash(definition), 1, base_version,
             jdumps({"saved_from": "draft"}), created_by, now),
        )
    else:
        revision = int(existing["revision"]) + 1
        conn.execute(
            "UPDATE workflow_template_versions SET name=?,description=?,tags_json=?,"
            "definition_json=?,layout_json=?,validation_json=?,definition_hash=?,"
            "revision=?,published_at=NULL WHERE template_id=? AND version=?",
            (new_name, new_desc or "", jdumps(new_tags or []), jdumps(definition),
             jdumps(layout or {}), jdumps(issues), _definition_hash(definition),
             revision, tid, version),
        )
    conn.execute(
        "UPDATE workflow_templates SET name=?,description=?,tags_json=?,use_mode=?,"
        "draft_version=?,updated_at=? WHERE id=?",
        (new_name, new_desc or "", jdumps(new_tags or []), new_mode, version, now, tid),
    )
    conn.commit()
    return get_template(conn, tid)  # type: ignore[return-value]


def publish(conn: sqlite3.Connection, tid: str, change_note: str = "",
            created_by: str = "human") -> dict:
    template = get_template(conn, tid)
    if template is None:
        raise LookupError(tid)
    draft = template.get("draft")
    if not draft:
        raise ConflictError("template has no draft to publish")
    issues = validate_template(conn, draft["definition"], draft.get("layout") or {})
    errors = [i for i in issues if i["severity"] == "error"]
    if errors:
        raise ConflictError("template validation failed: " + errors[0]["message"])
    now = now_iso()
    conn.execute(
        "UPDATE workflow_template_versions SET state='published', published_at=?,"
        " validation_json=? WHERE template_id=? AND version=?",
        (now, jdumps(issues), tid, draft["version"]))
    conn.execute(
        "UPDATE workflow_templates SET published_version=?, draft_version=NULL, updated_at=? "
        "WHERE id=?", (draft["version"], now, tid))
    conn.commit()
    return get_template(conn, tid)  # type: ignore[return-value]


def archive_template(conn: sqlite3.Connection, tid: str) -> dict:
    template = get_template(conn, tid)
    if template is None:
        raise LookupError(tid)
    conn.execute("UPDATE workflow_templates SET status='archived',updated_at=? WHERE id=?",
                 (now_iso(), tid))
    conn.commit()
    return get_template(conn, tid)  # type: ignore[return-value]


def delete_template(conn: sqlite3.Connection, tid: str) -> dict:
    """永久删除模板及其全部版本。

    运行中 workflow 或未完成任务仍引用模板时阻止删除；历史 workflow/已结束任务
    的引用允许保留为悬空 provenance。
    """
    template = get_template(conn, tid)
    if template is None:
        raise LookupError(tid)
    active_workflows = int(template.get("active_workflow_count") or 0)
    active_seeds = int(template.get("active_seed_count") or 0)
    if active_workflows or active_seeds:
        raise ConflictError(
            "template is still in use: "
            f"{active_workflows} running workflow(s), "
            f"{active_seeds} active task plan seed(s); "
            "finish/clear them before deleting")
    versions_deleted = conn.execute(
        "SELECT COUNT(*) AS n FROM workflow_template_versions WHERE template_id=?",
        (tid,),
    ).fetchone()["n"]
    conn.execute("DELETE FROM workflow_template_versions WHERE template_id=?", (tid,))
    conn.execute("DELETE FROM workflow_templates WHERE id=?", (tid,))
    conn.commit()
    return {
        "id": tid,
        "name": template.get("name"),
        "source_kind": template.get("source_kind"),
        "published_version": template.get("published_version"),
        "versions_deleted": versions_deleted,
        "usage_count": template.get("usage_count") or 0,
    }


def get_version(conn: sqlite3.Connection, tid: str, version: int) -> dict | None:
    row = conn.execute(
        "SELECT * FROM workflow_template_versions WHERE template_id=? AND version=?",
        (tid, version)).fetchone()
    return _version_row(row)


def rollback_template(conn: sqlite3.Connection, tid: str, version: int,
                      created_by: str = "human") -> dict:
    template = get_template(conn, tid)
    if template is None:
        raise LookupError(tid)
    target = get_version(conn, tid, version)
    if target is None:
        raise LookupError(f"template version {version}")
    now = now_iso()
    existing_version, existing = _draft_version(conn, template)
    name = target["name"] or template["name"]
    description = target.get("description") or ""
    tags = target.get("tags") or []
    if existing is None:
        new_version = existing_version
        conn.execute(
            "INSERT INTO workflow_template_versions "
            "(template_id,version,state,name,description,tags_json,definition_json,"
            " origin_definition_json,layout_json,validation_json,definition_hash,revision,"
            " based_on_version,provenance_json,created_by,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (tid, new_version, "draft", name, description, jdumps(tags),
             jdumps(target["definition"]),
             jdumps(target.get("origin_definition")) if target.get("origin_definition") is not None else None,
             jdumps(target.get("layout") or {}), jdumps(target.get("validation") or []),
             _definition_hash(target["definition"]), 1, version,
             jdumps({"rollback_from": version}), created_by, now),
        )
    else:
        new_version = existing_version
        conn.execute(
            "UPDATE workflow_template_versions SET name=?,description=?,tags_json=?,"
            "definition_json=?,origin_definition_json=?,layout_json=?,validation_json=?,"
            "definition_hash=?,revision=?,based_on_version=?,provenance_json=?,published_at=NULL "
            "WHERE template_id=? AND version=?",
            (name, description, jdumps(tags), jdumps(target["definition"]),
             jdumps(target.get("origin_definition")) if target.get("origin_definition") is not None else None,
             jdumps(target.get("layout") or {}), jdumps(target.get("validation") or []),
             _definition_hash(target["definition"]), int(existing["revision"]) + 1, version,
             jdumps({"rollback_from": version}), tid, new_version),
        )
    conn.execute(
        "UPDATE workflow_templates SET name=?,description=?,tags_json=?,draft_version=?,"
        "updated_at=? WHERE id=?",
        (name, description, jdumps(tags), new_version, now, tid))
    conn.commit()
    return get_template(conn, tid)  # type: ignore[return-value]


def migrate_template_to_v2(conn: sqlite3.Connection, tid: str, *,
                           base_revision: int | None = None,
                           created_by: str = "human") -> dict:
    """把 v1 legacy 模板显式迁移为 v2 草稿。

    迁移是纯计算 + 一次草稿写入：先在内存中转换并校验，只有全部通过才写库。
    失败时不会触碰已存储的 v1 定义；已发布 v1 版本也保持不可变。
    """
    from .template_v2 import migrate_legacy_template

    template = get_template(conn, tid)
    if template is None:
        raise LookupError(tid)
    source = template.get("draft") or template.get("published")
    if source is None:
        raise ConflictError("template has no definition")
    definition = source.get("definition") or {}
    if definition.get("schema_version") == 2:
        raise ConflictError("template is already v2（已经是 v2 模板）")
    warnings: list[str] = []
    migrated = migrate_legacy_template(definition, warnings=warnings)
    issues = validate_template(conn, migrated, {})
    errors = [issue for issue in issues if issue["severity"] == "error"]
    if errors:
        raise ConflictError(
            "migration produced an invalid v2 template: " + errors[0]["message"])
    saved = save_draft(
        conn, tid, definition=migrated, layout={},
        name=template.get("name"), description=template.get("description"),
        tags=template.get("tags"),
        use_mode=template.get("use_mode") or "both",
        base_revision=base_revision, created_by=created_by)
    saved["migration_warnings"] = warnings
    saved["migration_issues"] = issues
    return saved


def duplicate_template(conn: sqlite3.Connection, tid: str, name: str | None = None,
                       created_by: str = "human") -> dict:
    template = get_template(conn, tid)
    if template is None:
        raise LookupError(tid)
    source = template.get("draft") or template.get("published")
    if not source:
        raise ConflictError("template has no definition")
    return create_template(
        conn, name or f"{template['name']} (副本)",
        description=template.get("description") or "",
        definition=source["definition"], layout=source.get("layout") or {},
        tags=template.get("tags") or [], use_mode=template.get("use_mode") or "both",
        created_by=created_by, source_kind="manual",
        source_ref={"duplicated_from": tid, "version": source["version"]},
    )


def _published_version(conn: sqlite3.Connection, tid: str, version: int | None = None) -> tuple[dict, dict]:
    template = get_template(conn, tid)
    if template is None:
        raise LookupError(tid)
    v = version or template.get("published_version")
    if not v:
        raise ConflictError("template has no published version")
    row = conn.execute(
        "SELECT * FROM workflow_template_versions WHERE template_id=? AND version=?",
        (tid, v)).fetchone()
    if row is None:
        raise LookupError(f"template version {v}")
    data = _version_row(row)
    if data.get("state") != "published":
        raise ConflictError("template version is not published")
    return template, data


def _role_ok(role: str) -> bool:
    return bool(role) and role != "human" and not role.startswith("__")


def _fill_bound_role_defaults(conn: sqlite3.Connection, definition: dict,
                              role_mapping: dict[str, str]) -> dict[str, str]:
    """Meeple 有预绑定角色时，映射缺失的槽位优先使用绑定角色。"""
    out = dict(role_mapping)
    for key, slot in _slots(definition).items():
        default = slot.get("default_role") or slot.get("bound_role")
        if out.get(key) or not default:
            continue
        role = str(default)
        row = roles_service.get(conn, role)
        if row and row.get("enabled", True) and not roles_service.is_onboarding(conn, role):
            out[key] = role
    return out


def _mark_legacy_equal_loop(definition: dict) -> dict:
    """存量模板编译后如果 decide==verify，打上仅服务端使用的放行标记。

    新模板在发布校验时已强制 decide≠verify；升级前发布、或以相同实际角色
    映射的存量模板继续可用，decide 步骤改走 stage 槽。标记只影响校验放行，
    不改变运行行为。
    """
    loop = definition.get("loop")
    if not isinstance(loop, dict):
        return definition

    def role(phase: str) -> str:
        spec = loop.get(phase)
        return str(spec.get("role") or "").strip() if isinstance(spec, dict) else ""

    decide, verify = role("decide"), role("verify")
    if decide and decide == verify:
        from .workflow_definition import LEGACY_EQUAL_ROLE_MARKER
        definition[LEGACY_EQUAL_ROLE_MARKER] = True
    return definition


def validate_mapping(conn: sqlite3.Connection, definition: dict,
                     role_mapping: dict[str, str],
                     task: dict | None = None,
                     *, allow_equal_decide_verify: bool = False) -> list[dict]:
    if definition.get("schema_version") == 2:
        from .template_v2 import validate_mapping_v2
        return validate_mapping_v2(conn, definition, role_mapping, task)
    issues: list[dict] = []
    slots = _slots(definition)
    used = used_slot_keys(definition)
    for key in sorted(used):
        role = role_mapping.get(key)
        if not role:
            issues.append(_issue("error", "missing_mapping",
                                 f"Meeple {key} 未映射", slot_key=key))
            continue
        if not _role_ok(role):
            issues.append(_issue("error", "invalid_role", f"Meeple {key} 的角色非法", slot_key=key))
            continue
        row = roles_service.get(conn, role)
        if row is None:
            issues.append(_issue("error", "role_missing", f"角色不存在: {role}", slot_key=key))
        elif not row.get("enabled", True):
            issues.append(_issue("error", "role_disabled", f"角色已停用: {role}", slot_key=key))
        elif roles_service.is_onboarding(conn, role):
            issues.append(_issue("error", "onboarding_role",
                                 f"onboarding 助理不能用于工作流: {role}", slot_key=key))
    try:
        compiled = compile_definition(definition, role_mapping)
        _mark_legacy_equal_loop(compiled)
        workflow_service.validate_definition(
            conn, compiled, allow_equal_decide_verify=allow_equal_decide_verify)
    except ConflictError as exc:
        issues.append(_issue("error", "workflow_invalid", str(exc)))
    if task is not None and not any(i["severity"] == "error" for i in issues):
        assignees = list(dict.fromkeys(
            [*(task.get("assignees") or []), *([task.get("assignee")] if task.get("assignee") else [])]))
        used_roles = _workflow_roles(compile_definition(definition, role_mapping))
        uncovered = [r for r in assignees if r not in used_roles]
        if uncovered:
            issues.append(_issue(
                "warning", "uncovered_assignees",
                "任务中以下角色未被模板覆盖: " + "、".join(uncovered)))
    return issues


def _workflow_roles(definition: dict) -> set[str]:
    roles: set[str] = set()
    for step in _steps(definition):
        if step.get("role"):
            roles.add(str(step["role"]))
        if step.get("reviewer"):
            roles.add(str(step["reviewer"]))
        nested = step.get("loop")
        if isinstance(nested, dict):
            for logical in nested.get("body") or []:
                if isinstance(logical, dict) and logical.get("role"):
                    roles.add(str(logical["role"]))
            for role in (nested.get("roles") or {}).values():
                if role:
                    roles.add(str(role))
    loop = definition.get("loop")
    if isinstance(loop, dict):
        for phase in LOOP_PHASES:
            spec = loop.get(phase)
            if isinstance(spec, dict) and spec.get("role"):
                roles.add(str(spec["role"]))
    return roles


def _pending_draft_count(conn: sqlite3.Connection, task_id: str) -> int:
    return int(conn.execute(
        "SELECT COUNT(*) AS n FROM board_drafts WHERE source_task=? AND status='pending' "
        "AND COALESCE(kind,'tasks') IN ('workflow','workflow_revision')",
        (task_id,)).fetchone()["n"])


def preview_apply(conn: sqlite3.Connection, task_id: str, tid: str,
                  version: int | None, role_mapping: dict[str, str]) -> dict:
    task = tasks_service.get(conn, task_id)
    if task is None:
        raise LookupError(task_id)
    template, ver = _published_version(conn, tid, version)
    role_mapping = _fill_bound_role_defaults(conn, ver["definition"], role_mapping)
    issues = validate_mapping(conn, ver["definition"], role_mapping, task)
    try:
        resolved = compile_definition(ver["definition"], role_mapping)
        _mark_legacy_equal_loop(resolved)
    except ConflictError as exc:
        resolved = None
        issues.append(_issue("error", "compile_failed", str(exc)))
    workflow = workflow_service.get_for_task(conn, task_id)
    pending = _pending_draft_count(conn, task_id)
    roster = tasks_service.roster_roles(conn, task_id)
    return {
        "template": {"id": template["id"], "name": template["name"],
                     "version": ver["version"], "use_mode": template.get("use_mode")},
        "task": {"id": task_id, "status": task.get("status"),
                 "assignees": task.get("assignees") or []},
        "issues": issues,
        "definition": resolved,
        "meeple_role_binding": role_mapping,
        "task_roles": roster,
        "uncovered_assignees": [
            r for r in roster
            if resolved and r not in _workflow_roles(resolved)
        ],
        "conflicts": {
            "running_workflow": bool(workflow and workflow.get("status") == "running"),
            "running_workflow_id": workflow.get("id") if workflow and workflow.get("status") == "running" else None,
            "running_execution_no": workflow.get("execution_no") if workflow and workflow.get("status") == "running" else None,
            "pending_drafts": pending,
            "task_terminal": task.get("status") in ("done", "closed"),
        },
    }


def _register_board_reviewers(conn: sqlite3.Connection, task_id: str,
                              definition: dict, *, actor: str) -> list[str]:
    """Register template ``board_reviewer_roles`` on an issue-board task.

    ``reviewer_meeple`` compiles to the task-level board reviewer set, not to a
    step verifier. Only issue-board tasks have a board to register onto; for
    other tasks the roles stay in the compiled definition without a side effect.
    """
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
    from . import findings as findings_service
    findings_service.add_reviewers(
        conn, task_id, roles, by=f"human:{actor}", source="template")
    return roles


def apply_to_task(conn: sqlite3.Connection, task_id: str, tid: str,
                  version: int | None, role_mapping: dict[str, str],
                  *, restart_running: bool = False,
                  restart_reason: str | None = None,
                  restart_note: str | None = None,
                  reject_pending_drafts: bool = False,
                  acknowledge_uncovered: bool = False,
                  mode: str = "direct", actor: str = "human") -> dict:
    task = tasks_service.get(conn, task_id)
    if task is None:
        raise LookupError(task_id)
    if task.get("status") in ("done", "closed"):
        raise ConflictError("task is terminal")
    template, ver = _published_version(conn, tid, version)
    role_mapping = _fill_bound_role_defaults(conn, ver["definition"], role_mapping)
    issues = validate_mapping(conn, ver["definition"], role_mapping, task)
    errors = [i for i in issues if i["severity"] == "error"]
    if errors:
        raise ConflictError("; ".join(i["message"] for i in errors))
    uncovered = [r for r in tasks_service.roster_roles(conn, task_id)
                 if r not in _workflow_roles(compile_definition(ver["definition"], role_mapping))]
    if uncovered and not acknowledge_uncovered:
        raise ConflictError("uncovered task roles: " + ", ".join(uncovered))
    workflow = workflow_service.get_for_task(conn, task_id)
    if workflow and workflow.get("status") == "running" and not restart_running:
        raise ConflictError(
            "task already has a running workflow; workflow replacement is not allowed. "
            "Confirm restart_running to terminate the current execution and restart from step 1.")
    pending = _pending_draft_count(conn, task_id)
    if pending and not reject_pending_drafts:
        raise ConflictError("task has pending workflow drafts; reject_pending_drafts required")
    if pending and reject_pending_drafts:
        now = now_iso()
        conn.execute(
            "UPDATE board_drafts SET status='rejected', decided_at=? "
            "WHERE source_task=? AND status='pending' "
            "AND COALESCE(kind,'tasks') IN ('workflow','workflow_revision')",
            (now, task_id))
    # 映射到的新角色如果尚未绑定到任务，按人类确认补绑。
    bound = tasks_service.roster_role_set(conn, task_id)
    mapped_roles = list(dict.fromkeys(
        r for r in role_mapping.values() if r and r not in bound))
    if mapped_roles:
        tasks_service.add_assignees(conn, task_id, mapped_roles)
        task = tasks_service.get(conn, task_id) or task
    resolved = compile_definition(ver["definition"], role_mapping)
    _mark_legacy_equal_loop(resolved)
    from .template_v2 import used_meeple_keys
    required_meeple = sorted(used_meeple_keys(ver["definition"]))
    resolved["meeple_role_binding"] = dict(role_mapping)
    # #251: keep the logical Meeple/Logical Step layer beside the execution
    # materialization; revision/contract reads use this instead of expanded ids.
    resolved["logical_definition"] = ver["definition"]
    if acknowledge_uncovered:
        # 明确知会覆盖缺口：标记随草案/definition 持久化，供后续审批与 plan gate
        # 识别；agent 不能在 board.create_draft 里自带该标记。
        resolved = dict(resolved)
        resolved["brief_coverage_acknowledged"] = True
    else:
        # 已确认的意图简报是本次规划的意图源；模板直接套用同样不得静默漏项。
        workflow_service.enforce_brief_coverage(conn, task_id, resolved)
    # #480: template apply must also land each brief acceptance on an
    # independent verifier_role (human acknowledgement logs the bypass).
    workflow_service.enforce_brief_verification(conn, task_id, resolved)
    resolved["template"] = {
        "id": template["id"], "version": ver["version"], "name": template["name"],
        "meeple_role_binding": role_mapping, "meeple_keys": required_meeple,
        "applied_by": actor, "applied_at": now_iso(),
    }
    # ``reviewer_meeple`` is the board reviewer layer; register it on the task
    # before create/draft validation so the issue-board coverage check sees it.
    _register_board_reviewers(conn, task_id, resolved, actor=actor)
    if mode == "draft":
        from . import board as board_service
        draft = board_service.create_draft(
            conn, goal=template["name"], tree=resolved, created_by=f"human:{actor}",
            source_task=task_id, kind="workflow")
        return {"mode": "draft", "draft": draft}
    wf = workflow_service.create_workflow(
        conn, task_id, resolved, created_by=f"human:{actor}",
        enforce_role_coverage=not acknowledge_uncovered,
        restart_running=restart_running, restart_reason=restart_reason,
        restart_note=restart_note)
    ledger.emit_activity(
        conn, task_id=task_id,
        role_slug="human",
        kind="comment",
        payload=jdumps({
            "body": f"已套用工作流模板「{template['name']}」v{ver['version']}。"
        }),
        now=now_iso())
    conn.commit()
    return {"mode": "direct", "workflow": wf}


def set_plan_seed(conn: sqlite3.Connection, task_id: str, tid: str,
                  version: int | None, created_by: str = "human") -> dict:
    task = tasks_service.get(conn, task_id)
    if task is None:
        raise LookupError(task_id)
    template, ver = _published_version(conn, tid, version)
    if template.get("use_mode") not in ("seed", "both"):
        raise ConflictError("template is not enabled as a Cindy seed")
    seed = {"template_id": tid, "version": ver["version"], "name": template["name"],
            "set_by": created_by, "set_at": now_iso()}
    tasks_service.update_task_fields(
        conn, task_id, fields={"plan_seed_json": jdumps(seed)}, now=now_iso())
    conn.commit()
    return seed


def clear_plan_seed(conn: sqlite3.Connection, task_id: str) -> None:
    if tasks_service.get(conn, task_id) is None:
        raise LookupError(task_id)
    tasks_service.update_task_fields(
        conn, task_id, fields={"plan_seed_json": None}, now=now_iso())
    conn.commit()


def _without_accepts_task(value):
    """Copy a definition without accepts_task (flag-off seed rendering)."""
    if isinstance(value, dict):
        return {key: _without_accepts_task(item)
                for key, item in value.items() if key != "accepts_task"}
    if isinstance(value, list):
        return [_without_accepts_task(item) for item in value]
    return value


def render_seed_for_prompt(conn: sqlite3.Connection, task: dict) -> str:
    seed = task.get("plan_seed") or {}
    if not seed.get("template_id"):
        return ""
    try:
        _template, ver = _published_version(
            conn, seed["template_id"], seed.get("version"))
    except (LookupError, ConflictError):
        return ""
    definition = ver["definition"]
    # #472: legacy v1 seed templates are converted to the v2 Template view for
    # the planner prompt only; the stored template stays untouched.
    if definition.get("schema_version") != 2:
        try:
            from .template_v2 import migrate_legacy_template
            definition = migrate_legacy_template(definition, warnings=[])
        except ConflictError:
            pass
    # #293: flag off keeps the marker out of the planner's template skeleton,
    # even if a pre-created template already carries it.
    if not getattr(config, "ACCEPTANCE_STEP_ENABLED", False):
        definition = _without_accepts_task(definition)
    slots = _slots(definition)
    slot_lines: list[str] = []
    for key, slot in slots.items():
        role_name = _slot_role_name(slot)
        parts = [f"  - {key}（{slot.get('label') or key}；建议角色={role_name}）"]
        bound = slot.get("default_role") or slot.get("bound_role")
        if bound:
            bound = str(bound)
            bound_row = roles_service.get(conn, bound)
            if bound_row and bound_row.get("enabled", True):
                parts.append(f"建议绑定角色：{bound}（仍须写入 meeple_role_binding）")
            else:
                parts.append(f"建议绑定角色：{bound}（当前不可用，需重新匹配）")
        if slot.get("description"):
            parts.append(f"描述：{slot['description']}")
        context = _slot_binding_context(definition, key)
        if context:
            parts.append("绑定步骤上下文：" + "；".join(context))
        if slot.get("suggested_roles"):
            parts.append("旧模板建议角色（兼容，仅参考）："
                         + "、".join(str(x) for x in slot["suggested_roles"]))
        slot_lines.append(" | ".join(parts))
    if not slot_lines:
        slot_lines = ["  -（模板没有 Meeple）"]
    lines = [
        f"- 模板：{seed.get('name') or ver.get('name')}（v{ver['version']}）",
        "- 模板是建议骨架，必须结合任务的实际 Roster、scope 与知识仓库调整；"
        "不要照抄不适合的步骤，也不要虚构角色。",
        "- Meeple 是模板中的逻辑角色，不是现成 Role。先读取 Roster 中每个角色的 "
        "description / responsibilities / capabilities，再按 Meeple 的描述、"
        "绑定步骤上下文进行能力匹配；不要只看 Meeple 中文名或旧模板的建议角色。",
        "- Meeple 契约：",
        *slot_lines,
        "- 若 Meeple 有建议角色且该角色可用，优先在 `meeple_role_binding` 中绑定它；"
        "否则按 Meeple 描述与绑定步骤上下文匹配现有角色；仍无法覆盖时提交 role_suggestion 说明缺失能力，"
        "等待 human 批准，不要虚构角色或把多个 Meeple 硬塞给同一角色。",
        "- 模板骨架（v2 Template：步骤用 meeple_slot 引用 Meeple；提交时根级写 "
        "meeple_role_binding 为每个 Meeple 绑定具体 role_slug）：",
        json.dumps(definition, ensure_ascii=False, indent=2)[:12000],
        "- 最终按 Template → Meeple → Workflow 主链路提交：保留 meeple_slots/meeple_slot，"
        "不写具体 role/role_slug/role_slots/role_mapping；根级 meeple_role_binding 必须覆盖"
        "每个 Meeple（body role_slug 只是编译后的只读投影）。",
    ]
    return "\n".join(lines)


def import_definition(conn: sqlite3.Connection, definition: dict, *,
                      source_kind: str, source_ref: dict,
                      name: str, created_by: str = "human",
                      target_schema_version: int = 1) -> dict:
    """把已落/草案 workflow definition 转成模板草稿。

    The generic import defaults to legacy v1; the draft/workflow import paths
    (``import_draft`` / ``import_workflow``) explicitly default to canonical v2
    by passing ``target_schema_version=2``. Explicit v1 remains available and
    v2 conversion failure raises instead of silently degrading to v1.
    """
    # 模板只保留 workflow 定义；来源 workflow/草案即使携带运行期子任务
    # （tasks/delegations 等），也不进入模板。
    normalized = workflow_service.normalize_definition(
        conn, _strip_runtime_tasks(deepcopy(definition)))
    # 导入会生成新模板：即使来源是存量相等模板，也必须先分离 decide/verify。
    from .workflow_definition import LEGACY_EQUAL_ROLE_MARKER
    normalized.pop(LEGACY_EQUAL_ROLE_MARKER, None)
    workflow_service.validate_definition(conn, normalized)
    if target_schema_version == 2:
        from .template_v2 import concrete_to_template_v2
        conversion_warnings: list[str] = []
        template_def = concrete_to_template_v2(
            normalized, warnings=conversion_warnings)
        result = create_template(
            conn, name=name, description="",
            definition=template_def, layout={}, tags=[],
            use_mode="both", created_by=created_by,
            source_kind=source_kind, source_ref=source_ref,
            origin_definition=template_def,
        )
        result["warnings"] = conversion_warnings
        return result
    steps = [deepcopy(s) for s in (normalized.get("steps") or normalized.get("children") or [])
             if isinstance(s, dict)]
    loop = deepcopy(normalized.get("loop")) if isinstance(normalized.get("loop"), dict) else None
    role_to_slot: dict[str, str] = {}
    slot_labels: dict[str, str] = {}
    slot_descriptions: dict[str, str] = {}
    slot_roles: dict[str, str] = {}
    slot_suggested: dict[str, list[str]] = {}
    key_to_role: dict[str, str] = {}
    warnings: list[str] = []

    def role_of(spec: dict) -> str:
        return str(spec.get("role") or spec.get("role_slug") or "").strip()

    def add_slot(role: str, _preferred: str) -> str:
        if role in role_to_slot:
            return role_to_slot[role]
        base = f"role_{re.sub(r'[^A-Za-z0-9_-]', '_', role)}"
        key = base
        n = 2
        while key in key_to_role and key_to_role[key] != role:
            key = f"{base}_{n}"
            n += 1
        key_to_role[key] = role
        role_to_slot[role] = key
        role_slug = role
        role_obj = roles_service.get(conn, role_slug)
        slot_labels[key] = str((role_obj or {}).get("display_name") or key)
        profile = (role_obj or {}).get("definition") or {}
        description = str(profile.get("description") or "").strip()
        if not description and profile.get("responsibilities"):
            description = "；".join(str(x) for x in profile["responsibilities"])
        slot_descriptions[key] = description
        slot_roles[key] = role_slug
        slot_suggested[key] = [role_slug]
        return key

    loop_slots: dict[str, str] = {}
    if loop:
        phase_specs = {p: loop.get(p) for p in LOOP_PHASES if isinstance(loop.get(p), dict)}
        execute_role = role_of(phase_specs.get("execute") or {})
        verify_role = role_of(phase_specs.get("verify") or {})
        decide_role = role_of(phase_specs.get("decide") or {})
        fix_role = role_of(phase_specs.get("fix") or {}) or execute_role
        verify2_role = role_of(phase_specs.get("verify2") or {}) or verify_role
        scope_role = role_of(phase_specs.get("scope") or {}) or decide_role
        preferred = {
            "execute": "executor",
            "verify": "verifier",
            "fix": "executor" if fix_role == execute_role else "fixer",
            "verify2": "verifier" if verify2_role == verify_role else "verifier2",
            "decide": "decider",
            "scope": "decider" if scope_role == decide_role else "scope_owner",
        }
        for phase, spec in phase_specs.items():
            role = role_of(spec)
            if role:
                loop_slots[phase] = add_slot(role, preferred.get(phase, f"role_{phase}"))
    for step in steps:
        role = role_of(step)
        if role:
            step["__role_slot"] = add_slot(role, f"role_{re.sub(r'[^A-Za-z0-9_-]', '_', role)}")
        reviewer = str(step.get("reviewer") or "").strip()
        if reviewer:
            step["__reviewer_slot"] = add_slot(reviewer, f"reviewer_{re.sub(r'[^A-Za-z0-9_-]', '_', reviewer)}")
        # loop 容器步骤本身通常没有 role；执行角色在 body 的每个 Logical Step。
        # 导入时必须保留 body 并把各自的 role 映射成 role_slot，否则模板会
        # 在发布校验时报“步骤 S2 缺少 role_slot”。
        step_loop = step.get("loop")
        body = step_loop.get("body") if isinstance(step_loop, dict) else None
        if isinstance(body, list):
            for logical in body:
                if not isinstance(logical, dict):
                    continue
                logical_role = role_of(logical)
                logical.pop("role", None)
                logical.pop("role_slug", None)
                if logical_role:
                    logical["role_slot"] = add_slot(
                        logical_role,
                        f"role_{re.sub(r'[^A-Za-z0-9_-]', '_', logical_role)}")
                logical_reviewer = str(logical.get("reviewer") or "").strip()
                logical.pop("reviewer", None)
                if logical_reviewer:
                    logical["reviewer_slot"] = add_slot(
                        logical_reviewer,
                        f"reviewer_{re.sub(r'[^A-Za-z0-9_-]', '_', logical_reviewer)}")
        # replace @mentions after all slots are known
    for raw in normalized.get("verification") or []:
        if isinstance(raw, dict) and raw.get("verifier_role"):
            add_slot(str(raw["verifier_role"]), f"verifier_{re.sub(r'[^A-Za-z0-9_-]', '_', str(raw['verifier_role']))}")

    def tokenize(value):
        if isinstance(value, str):
            def repl(m):
                key = role_to_slot.get(m.group(1))
                return f"@{{{{slot:{key}}}}}" if key else m.group(0)
            return MENTION_RE.sub(repl, value)
        if isinstance(value, list):
            return [tokenize(x) for x in value]
        if isinstance(value, dict):
            return {k: tokenize(v) for k, v in value.items()}
        return value

    out_steps = []
    for step in steps:
        clean = {k: tokenize(v) for k, v in step.items()
                 if k in STEP_FIELDS or k in ("__role_slot", "__reviewer_slot")}
        slot = clean.pop("__role_slot", None)
        reviewer_slot = clean.pop("__reviewer_slot", None)
        if slot:
            clean["role_slot"] = slot
        if reviewer_slot:
            clean["reviewer_slot"] = reviewer_slot
        for key in ("instructions", "title", "contract"):
            if isinstance(clean.get(key), str) and len(clean[key]) > MAX_TEXT:
                clean[key] = clean[key][:MAX_TEXT] + "…"
                warnings.append(f"step {clean.get('id')}: {key} 已截断")
        if clean.get("on_reject") and not isinstance(clean["on_reject"], list):
            clean["on_reject"] = []
        out_steps.append(clean)
    out_loop = None
    if loop:
        out_loop = {}
        for key, value in loop.items():
            if key in LOOP_PHASES and isinstance(value, dict):
                spec = {k: tokenize(v) for k, v in value.items()
                        if k not in ("role", "role_slug", "gate", "on_reject")}
                if key in loop_slots:
                    spec["role_slot"] = loop_slots[key]
                out_loop[key] = spec
            elif key == "from":
                out_loop[key] = value
    out_verification = []
    for raw in normalized.get("verification") or []:
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        role = str(item.pop("verifier_role", "") or "")
        if role:
            item["verifier_slot"] = role_to_slot.get(role, add_slot(role, f"verifier_{role}"))
        out_verification.append(item)
    if normalized.get("knowledge_repos"):
        warnings.append("源 workflow 的 knowledge_repos 已忽略（任务特定）")
    template_def = {
        "schema_version": 1,
        "role_slots": [
            {"key": key, "label": slot_labels.get(key, key),
             "role": slot_roles.get(key, ""),
             "description": slot_descriptions.get(key, ""),
             "suggested_roles": slot_suggested.get(key, [])}
            for key in key_to_role
        ],
        "steps": out_steps,
        "feedback_rules": tokenize(normalized.get("feedback_rules") or []),
        "verification": out_verification,
    }
    if out_loop:
        template_def["loop"] = out_loop
    result = create_template(
        conn, name=name, description="",
        definition=template_def, layout={}, tags=[],
        use_mode="both", created_by=created_by,
        source_kind=source_kind, source_ref=source_ref,
        origin_definition=template_def,
    )
    result["warnings"] = warnings
    return result


def import_workflow(conn: sqlite3.Connection, workflow_id: str,
                    name: str | None = None, created_by: str = "human",
                    target_schema_version: int = 2) -> dict:
    wf = workflow_service.get_workflow(conn, workflow_id)
    if wf is None:
        raise LookupError(workflow_id)
    task = tasks_service.get(conn, wf.get("task_id")) or {}
    return import_definition(
        conn, wf.get("definition") or {}, source_kind="import_workflow",
        source_ref={"workflow_id": workflow_id, "task_id": wf.get("task_id")},
        name=name or f"{task.get('title') or wf.get('task_id')} · 模板",
        created_by=created_by,
        target_schema_version=target_schema_version,
    )


def import_draft(conn: sqlite3.Connection, draft_id: str,
                 name: str | None = None, created_by: str = "human",
                 target_schema_version: int = 2) -> dict:
    from . import board as board_service
    draft = board_service.get_draft(conn, draft_id)
    if draft is None:
        raise LookupError(draft_id)
    if (draft.get("kind") or "tasks") != "workflow":
        raise ConflictError("draft is not a workflow draft")
    task = tasks_service.get(conn, draft.get("source_task")) if draft.get("source_task") else {}
    return import_definition(
        conn, draft.get("tree") or {}, source_kind="import_draft",
        source_ref={"draft_id": draft_id, "task_id": draft.get("source_task")},
        name=name or f"{(task or {}).get('title') or draft.get('goal') or '工作流'} · 模板",
        created_by=created_by,
        target_schema_version=target_schema_version,
    )


