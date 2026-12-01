"""Workflow 定义层：切片展开、DAG/loop 校验、参与者同步与创建。"""
from __future__ import annotations

import re
import sqlite3

from .. import config, run_status
from ..definition_schema import (
    definition_schema_version, entry_texts, validate_definition_shapes,
    validate_entry,
)
from ..util import ConflictError, jdumps, jloads, new_id, now_iso
from ..workflow_payload import normalize_definition_payload
from . import dossier, leases, ledger, reviews, weights
from .workflow_common import (
    _assert_current_run, _assert_delegations_done, _step_activity,
    close_step_delegations, get_workflow, logger, workflow_lifecycle_lock,
)
from .workflow_review import _finalize_if_done


def _as_list(value) -> list:
    return list(value) if isinstance(value, (list, tuple)) else []


def _hint_flag(value, where: str) -> int:
    """subagent_hint 只接受 JSON bool（内部生成步骤也允许 0/1）。"""
    if value is None:
        return 0
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, int) and value in (0, 1):
        return value
    raise ConflictError(f"{where}.subagent_hint must be a JSON boolean (true|false)")


def _role_runtime_id(conn: sqlite3.Connection, role_slug: str | None) -> str | None:
    """角色绑定的 runtime id；未绑定时回退系统默认 runtime。"""
    if role_slug:
        row = conn.execute(
            "SELECT definition_json FROM roles WHERE slug=?", (role_slug,)).fetchone()
        if row is not None:
            definition = jloads(row["definition_json"], {})
            runtime = definition.get("runtime")
            if isinstance(runtime, dict):
                runtime = runtime.get("id")
            if runtime:
                return str(runtime)
    return config.DEFAULT_RUNTIME


def _runtime_supports_subagents(conn: sqlite3.Connection,
                                role_slug: str | None) -> bool:
    """与 `graph.nodes._supports_subagents` 同口径：DB capabilities → YAML 定义。"""
    from . import runtime as runtime_service

    runtime_id = _role_runtime_id(conn, role_slug)
    if not runtime_id:
        return False
    row = runtime_service.get(conn, runtime_id) or {}
    caps = row.get("capabilities") or {}
    if isinstance(caps, str):
        caps = jloads(caps, {})
    if isinstance(caps, dict) and "supports_subagents" in caps:
        return bool(caps["supports_subagents"])
    definition = runtime_service.load_definitions().get(runtime_id) or {}
    return bool((definition.get("capabilities") or {}).get("supports_subagents"))


def _effective_hint(conn: sqlite3.Connection, role_slug: str | None, value,
                    *, where: str, task_id: str | None = None,
                    workflow_id: str | None = None) -> int:
    """能力感知的 hint：角色 runtime 不支持时一律降为 false 并审计（不拒绝草案）。"""
    requested = _hint_flag(value, where)
    if not requested:
        return 0
    if _runtime_supports_subagents(conn, role_slug):
        return 1
    runtime_id = _role_runtime_id(conn, role_slug)
    try:
        ledger.emit(
            conn, "subagent_hint.downgraded", task_id=task_id,
            workflow_id=workflow_id, actor_type="system", actor="validator",
            payload={
                "where": where, "role": role_slug or None,
                "runtime": runtime_id, "requested": True, "effective": False,
                "reason": "runtime does not support subagents",
            })
    except Exception:  # noqa: BLE001 —— 审计失败不阻断降级
        pass
    logger.info(
        "subagent_hint downgraded: %s role=%s runtime=%s", where, role_slug, runtime_id)
    return 0


def _decide_stage(decision_role: str, verify_role: str,
                  verify2_role: str | None = None) -> str | None:
    """decide 与验证角色重合时返回 stage 槽名。

    上下文隔离只避免同一会话自判，并不隔离模型错误：相同角色的两段会话
    仍是同一模型，可能犯同类错误。
    """
    role = str(decision_role or "").strip()
    if role and role in {str(verify_role or "").strip(),
                         str(verify2_role or "").strip()}:
        return "decide"
    return None


def _expand_slices(definition: dict) -> dict:
    """把 Cindy 的 slices 定义展开成每个切片的固定闭环。

    每片展开为：
      <id>.scope → <id>.execute[...] → <id>.verify → <id>.fix
      → <id>.verify2 → <id>.decide（kind=decision）

    下一片的 scope 默认依赖上一片的 decide，形成
    「切片 → 多角色闭环 → 决策 → 下一片」；把闭环结构交给服务端，
    避免模型自由发挥时退化成一条串行长链。
    """
    slices = definition.get("slices")
    if not isinstance(slices, list) or not slices:
        raise ConflictError("workflow slices must be a non-empty list")

    steps: list[dict] = []
    seen: set[str] = set()
    previous_decide: str | None = None
    slice_decide: dict[str, str] = {}
    current_slice: str | None = None

    def add(step: dict) -> str:
        sid = str(step.get("id") or "").strip()
        if not sid:
            raise ConflictError("workflow slice step missing id")
        if sid in seen:
            raise ConflictError(f"duplicate workflow step id: {sid}")
        seen.add(sid)
        if current_slice is not None:
            # 静态切片同样按 slice 隔离上下文；source_step_id 只属于运行期动态切片。
            step.setdefault("slice_key", current_slice)
        step["instructions"] = _append_collab_rule(step.get("instructions"))
        steps.append(step)
        return sid

    for index, raw_slice in enumerate(slices):
        if not isinstance(raw_slice, dict):
            raise ConflictError(f"workflow slice #{index + 1} must be an object")
        base = str(raw_slice.get("id") or f"S{index + 1}").strip()
        if not SLICE_ID_RE.match(base):
            raise ConflictError(
                f"invalid slice id {base!r}: use letters/digits/_/-, max 64 chars")
        current_slice = base
        title = str(raw_slice.get("title") or base).strip()
        execute_role = str(raw_slice.get("execute_role") or raw_slice.get("role") or "").strip()
        verify_role = str(
            raw_slice.get("verify_role") or raw_slice.get("reviewer") or "").strip()
        fix_role = str(raw_slice.get("fix_role") or execute_role).strip()
        decision_role = str(
            raw_slice.get("decision_role") or raw_slice.get("lead_role") or "").strip()
        lead_role = str(raw_slice.get("lead_role") or decision_role).strip()
        slice_hint = _hint_flag(raw_slice.get("subagent_hint"), f"slice {base}")
        scope_spec = raw_slice.get("scope") if isinstance(raw_slice.get("scope"), dict) else {}
        slice_entry = _entry_list(raw_slice.get("entry"), where=f"slice {base}")
        slice_acceptance = _merge_unique(raw_slice.get("acceptance"))
        slice_refs = _slice_brief_refs(raw_slice)

        if not execute_role:
            raise ConflictError(f"slice {base}: execute_role is required")
        if not verify_role:
            raise ConflictError(f"slice {base}: verify_role is required")
        if not decision_role:
            raise ConflictError(f"slice {base}: decision_role is required")
        if execute_role == verify_role:
            raise ConflictError(
                f"slice {base}: verify_role must differ from execute_role")
        if decision_role in (execute_role, fix_role):
            raise ConflictError(
                f"slice {base}: decision_role must differ from execute/fix role")
        if fix_role == verify_role:
            raise ConflictError(
                f"slice {base}: fix_role must differ from verify_role")

        if raw_slice.get("depends_on") is not None:
            # 允许写切片 id（如 "A"），自动映射到该切片的 decide 步骤。
            scope_deps = [slice_decide.get(str(d), str(d))
                          for d in _as_list(raw_slice.get("depends_on"))]
        else:
            scope_deps = [previous_decide] if previous_decide else []
        objective = str(raw_slice.get("objective") or "").strip()
        scope_paths = [str(p) for p in _as_list(raw_slice.get("scope_paths"))]
        scope_default = (
            f"确认切片「{title}」的范围、文件清单、风险面与验收标准。"
            + (f"切片目标：{objective}。" if objective else "")
            + (f"文件范围：{'、'.join(scope_paths)}；越界修改先 @ {decision_role} 确认。"
               if scope_paths else "")
            + "用 `anvil task comment` 在任务会话发布切片计划；"
            f"@ {execute_role} 确认范围可执行，@ {verify_role} 确认验收可验证。"
            "列出排除项与依赖，不要开始实现。"
        )
        scope_id = add({
            "id": f"{base}.scope",
            "title": str(raw_slice.get("scope_title") or f"{title} · 切片范围与验收基线"),
            "role": lead_role,
            "depends_on": scope_deps,
            "instructions": str(raw_slice.get("scope_instructions") or scope_default),
            "acceptance": _as_list(raw_slice.get("scope_acceptance")) or [
                "切片范围、文件/目录清单与排除项明确。",
                "执行角色与验证角色已确认范围可执行、可验证。",
                "验收标准可直接用于后续 verify/decide 判定。",
            ],
            "entry": _merge_unique(
                _entry_list(scope_spec.get("entry"), where=f"slice {base}.scope"),
                slice_entry),
            "brief_refs": slice_refs,
            "subagent_hint": 1 if (
                slice_hint or _hint_flag(scope_spec.get("subagent_hint"),
                                         f"slice {base}.scope")) else 0,
        })

        execute_specs = raw_slice.get("execute_steps") or raw_slice.get("tasks") or []
        if isinstance(execute_specs, dict):
            execute_specs = [execute_specs]
        if not isinstance(execute_specs, list) or not execute_specs:
            execute_specs = [{
                "title": raw_slice.get("execute_title") or f"{title} · 执行",
                "instructions": raw_slice.get("instructions") or "",
                "acceptance": raw_slice.get("acceptance") or [],
                "contract": raw_slice.get("contract") or "",
            }]
        execute_ids: list[str] = []
        previous_execute = scope_id
        for offset, raw_execute in enumerate(execute_specs):
            if not isinstance(raw_execute, dict):
                raw_execute = {"instructions": str(raw_execute)}
            slug = str(raw_execute.get("id") or (
                "execute" if offset == 0 else f"execute{offset + 1}")).strip()
            execute_id = f"{base}.{slug}"
            deps = raw_execute.get("depends_on")
            if deps is None:
                deps = [scope_id] if raw_execute.get("parallel") else [previous_execute]
            add({
                "id": execute_id,
                "title": str(raw_execute.get("title") or f"{title} · 执行 {offset + 1}"),
                "role": str(raw_execute.get("role") or execute_role).strip(),
                "depends_on": _as_list(deps),
                "instructions": str(raw_execute.get("instructions") or (
                    "按切片范围完成本步骤的产出；开始与关键节点用 `anvil task comment` "
                    "发布进展，发现问题立即 `anvil task mention` 相关角色。")),
                "acceptance": _merge_unique(
                    slice_acceptance, raw_execute.get("acceptance")),
                "entry": _entry_list(
                    raw_execute.get("entry"),
                    where=f"slice {base}.{slug}"),
                "contract": str(raw_execute.get("contract")
                                or raw_slice.get("contract") or "") or None,
                "subagent_hint": 1 if (
                    slice_hint
                    or _hint_flag(raw_execute.get("subagent_hint"),
                                  f"slice {base}.{slug}")
                    or _hint_flag(raw_slice.get("execute_hint"),
                                  f"slice {base}.execute")) else 0,
            })
            execute_ids.append(execute_id)
            previous_execute = execute_id

        verify_spec = raw_slice.get("verify") if isinstance(raw_slice.get("verify"), dict) else {}
        verify_id = f"{base}.verify"
        add({
            "id": verify_id,
            "title": str(verify_spec.get("title") or f"{title} · 独立验证"),
            "role": str(verify_spec.get("role") or verify_role).strip(),
            "depends_on": execute_ids,
            "instructions": str(verify_spec.get("instructions") or (
                "独立复核执行步骤的全部产出与证据：逐条核对验收标准，复现关键结论，"
                "标记误报、漏报与证据不足。发现问题 @ 执行角色并给出定位与证据；"
                "不要直接修改执行产出。")),
            "acceptance": _as_list(verify_spec.get("acceptance")) or [
                "逐条核对执行步骤的验收标准并给出通过/不通过结论。",
                "关键结论已独立复现，或说明无法复现的原因。",
                "发现的问题已 @ 执行角色并附定位与证据。",
            ],
            "entry": _entry_list(
                verify_spec.get("entry"), where=f"slice {base}.verify"),
            "subagent_hint": 1 if (slice_hint or _hint_flag(verify_spec.get("subagent_hint"), f"slice {base}.verify")) else 0,
        })

        fix_spec = raw_slice.get("fix") if isinstance(raw_slice.get("fix"), dict) else {}
        fix_id = f"{base}.fix"
        add({
            "id": fix_id,
            "title": str(fix_spec.get("title") or f"{title} · 修复与补证"),
            "role": str(fix_spec.get("role") or fix_role).strip(),
            "depends_on": [verify_id],
            "instructions": str(fix_spec.get("instructions") or (
                "按验证意见逐条修复、补证或标注误报；每项处置附证据与回归方式。"
                "若修改范围超出本切片，先在任务会话说明并 @ 决策角色确认。"
                "完成后 @ 验证角色复核。")),
            "acceptance": _as_list(fix_spec.get("acceptance")) or [
                "验证提出的问题逐条有处置结论（修复/补证/误报）。",
                "每项修复附回归方式或复验证据。",
                "未解决的阻塞项已 @ 决策角色并说明风险。",
            ],
            "entry": _entry_list(
                fix_spec.get("entry"), where=f"slice {base}.fix"),
            "subagent_hint": 1 if (slice_hint or _hint_flag(fix_spec.get("subagent_hint"), f"slice {base}.fix")) else 0,
        })

        verify2_spec = (raw_slice.get("verify2")
                        if isinstance(raw_slice.get("verify2"), dict) else {})
        verify2_id = f"{base}.verify2"
        add({
            "id": verify2_id,
            "title": str(verify2_spec.get("title") or f"{title} · 复验"),
            "role": str(verify2_spec.get("role") or verify_role).strip(),
            "depends_on": [fix_id],
            "instructions": str(verify2_spec.get("instructions") or (
                "针对修复/补证结果重新验证：复跑关键用例，确认原问题关闭且未引入回归。"
                "逐条给出关闭/未关闭结论与证据。")),
            "acceptance": _as_list(verify2_spec.get("acceptance")) or [
                "原验证问题逐条确认关闭或仍存在，并附证据。",
                "关键回归用例通过，未引入新问题。",
            ],
            "entry": _entry_list(
                verify2_spec.get("entry"), where=f"slice {base}.verify2"),
            "subagent_hint": 1 if (slice_hint or _hint_flag(verify2_spec.get("subagent_hint"), f"slice {base}.verify2")) else 0,
        })

        decide_spec = (raw_slice.get("decide")
                       if isinstance(raw_slice.get("decide"), dict) else {})
        try:
            max_rework = int(raw_slice.get("max_rework", 2))
        except (TypeError, ValueError):
            raise ConflictError(f"slice {base}: invalid max_rework")
        if max_rework < 0:
            raise ConflictError(f"slice {base}: max_rework must be >= 0")
        decide_id = f"{base}.decide"
        add({
            "id": decide_id,
            "kind": "decision",
            "title": str(decide_spec.get("title") or f"{title} · 切片决策"),
            "role": decision_role,
            "stage": _decide_stage(
                decision_role,
                str(verify_spec.get("role") or verify_role).strip(),
                str(verify2_spec.get("role") or verify_role).strip()),
            "depends_on": [verify2_id],
            "on_reject": [fix_id, verify2_id],
            "max_rework": max_rework,
            "instructions": str(decide_spec.get("instructions") or (
                "你是本切片的决策角色。只审阅依赖步骤的产出、证据与验收标准，"
                "不要亲自实现。逐条给出通过/不通过结论；通过时写明放行依据与剩余风险，"
                "打回时逐条列出必须修改的问题与复验要求。")),
            "acceptance": _merge_unique(
                slice_acceptance, decide_spec.get("acceptance")) or [
                "逐条核对本切片验收标准并给出结论。",
                "通过时写明放行依据与剩余风险；打回时列出可执行的返工要求。",
                "决策结论已写入任务会话，下一片据此决定是否开工。",
            ],
            "entry": _entry_list(
                decide_spec.get("entry"), where=f"slice {base}.decide"),
            "subagent_hint": 1 if (slice_hint or _hint_flag(decide_spec.get("subagent_hint"), f"slice {base}.decide")) else 0,
        })
        slice_decide[base] = decide_id
        previous_decide = decide_id

    return {**definition, "steps": steps}


def _validate_entry_shapes(tree: dict) -> None:
    """入口准则只接受字符串或字符串列表；在宽容的 payload 归一之前严格拒绝。

    payload 归一（`normalize_definition_payload`）会把常见形状收敛为 list[str]，
    这会掩盖非法输入。这里在输入侧先校验原始形状，保证错误可被修正。
    """

    def check(node, where: str) -> None:
        if not isinstance(node, dict):
            return
        if "entry" in node:
            validate_entry(node["entry"], where=f"{where}: entry")
        loop = node.get("loop")
        if isinstance(loop, dict):
            for body_step in _as_list(loop.get("body")):
                check(body_step, f"{where}.loop.body")

    for step in _as_list(tree.get("steps") or tree.get("children")):
        if isinstance(step, dict):
            check(step, f"step {step.get('id') or '?'}")
    loop = tree.get("loop")
    if isinstance(loop, dict):
        for phase in LOOP_HINT_PHASES:
            spec = loop.get(phase)
            if isinstance(spec, dict):
                check(spec, f"workflow loop.{phase}")


# ---- loop schema v2（issue #66）：kind / roles / 服务端默认 body ----------
#
# schema_version=2 的新定义里，每个 step-level loop 必须声明 kind 与 roles；
# 省略 body 时服务端按 kind 生成默认阶段序列，并写回 definition 供审批与审计。
# 没有 schema_version（或 =1）的旧定义完全保持原行为。

LOOP_V2_KINDS = ("delivery", "verification", "integration", "refactor")

# kind → 默认 body 阶段：(id, 标题, step kind, 依赖)。
_LOOP_V2_DEFAULT_BODY: dict[str, tuple[tuple[str, str, str, tuple[str, ...]], ...]] = {
    "delivery": (
        ("implement", "实现", "task", ()),
        ("verify", "验证", "task", ("implement",)),
        ("fix", "修复", "task", ("verify",)),
        ("decide", "决策", "decision", ("fix",)),
    ),
    "refactor": (
        ("implement", "实现", "task", ()),
        ("verify", "验证", "task", ("implement",)),
        ("fix", "修复", "task", ("verify",)),
        ("decide", "决策", "decision", ("fix",)),
    ),
    "verification": (
        ("verify", "验证", "task", ()),
        ("fix", "修复", "task", ("verify",)),
    ),
    "integration": (
        ("verify", "验证", "task", ()),
        ("decide", "决策", "decision", ("verify",)),
    ),
}

# 决策步骤必须能退回重做：交付/重构退回实现，集成退回验证。
_LOOP_V2_DEFAULT_REWORK = {
    "delivery": ("implement",),
    "refactor": ("implement",),
    "integration": ("verify",),
}

# 生成默认 body 时必需的角色阶段。
_LOOP_V2_REQUIRED_ROLES = {
    kind: tuple(stage[0] for stage in stages)
    for kind, stages in _LOOP_V2_DEFAULT_BODY.items()
}


def _default_loop_body(kind: str, roles: dict[str, str]) -> list[dict]:
    body: list[dict] = []
    for stage, title, step_kind, deps in _LOOP_V2_DEFAULT_BODY[kind]:
        spec: dict = {"id": stage, "title": title, "role": roles[stage]}
        if deps:
            spec["depends_on"] = list(deps)
        if step_kind == "decision":
            spec["kind"] = "decision"
            spec["on_reject"] = list(_LOOP_V2_DEFAULT_REWORK.get(kind, ()))
        body.append(spec)
    return body


REFACTOR_CYCLE_PHASES = ("expand", "migrate", "contract")


def _validate_refactor_cycles(raw, *, where: str) -> None:
    """refactor loop 必须按 expand → migrate → contract 表达。

    - 恰好一个 ``phase=expand``，且是第一个 cycle；
    - 至少一个 ``phase=migrate``；
    - 恰好一个 ``phase=contract``，且是最后一个 cycle；
    - contract 的直接/间接 ``blocked_by`` 必须覆盖全部 migrate cycle，保证
      contract 只能在所有迁移完成后开始。

    artifact 引用无法静态声明阶段，refactor 必须显式写 cycles。
    """
    if isinstance(raw, dict):
        raise ConflictError(
            f"{where}: refactor loops require explicit cycles with phase "
            "expand → migrate → contract; artifact references are not supported")
    if not isinstance(raw, list) or not raw:
        raise ConflictError(
            f"{where}: refactor loops require a non-empty explicit cycles list "
            "with phase expand → migrate → contract")
    phases: list[str] = []
    keys: list[str] = []
    for index, item in enumerate(raw):
        field = f"{where}[{index}].phase"
        if not isinstance(item, dict):
            raise ConflictError(
                f"{field} is required for refactor loops; expected "
                "expand, migrate or contract")
        phase = str(item.get("phase") or "").strip()
        if not phase:
            raise ConflictError(
                f"{field} is required for refactor loops; expected "
                "expand, migrate or contract")
        if phase not in REFACTOR_CYCLE_PHASES:
            raise ConflictError(
                f"{field} {phase!r} is invalid for refactor loops; expected "
                "expand, migrate or contract")
        key = str(item.get("key") or item.get("id") or "").strip() or f"#{index}"
        phases.append(phase)
        keys.append(key)

    expand_indexes = [i for i, phase in enumerate(phases) if phase == "expand"]
    migrate_indexes = [i for i, phase in enumerate(phases) if phase == "migrate"]
    contract_indexes = [i for i, phase in enumerate(phases) if phase == "contract"]

    if len(expand_indexes) != 1:
        raise ConflictError(
            f"{where}: refactor loops require exactly one phase=expand cycle, "
            f"found {len(expand_indexes)}")
    if expand_indexes[0] != 0:
        raise ConflictError(
            f"{where}[{expand_indexes[0]}].phase=expand must be the first cycle "
            "in a refactor loop")
    if not migrate_indexes:
        raise ConflictError(
            f"{where}: refactor loops require at least one phase=migrate cycle "
            "between expand and contract")
    if len(contract_indexes) != 1:
        raise ConflictError(
            f"{where}: refactor loops require exactly one phase=contract cycle, "
            f"found {len(contract_indexes)}")
    if contract_indexes[0] != len(raw) - 1:
        raise ConflictError(
            f"{where}[{contract_indexes[0]}].phase=contract must be the last "
            "cycle in a refactor loop")

    blockers = {
        key: [str(dep).strip() for dep in _as_list(item.get("blocked_by"))
              if str(dep).strip()]
        for key, item in zip(keys, raw)
    }
    contract_key = keys[contract_indexes[0]]
    reachable: set[str] = set()
    stack = list(blockers.get(contract_key, ()))
    while stack:
        dep = stack.pop()
        if dep in reachable:
            continue
        reachable.add(dep)
        stack.extend(blockers.get(dep, ()))
    missing = [keys[i] for i in migrate_indexes if keys[i] not in reachable]
    if missing:
        raise ConflictError(
            f"{where}: contract cycle {contract_key!r} must be blocked_by every "
            "phase=migrate cycle (directly or transitively); missing: "
            + ", ".join(missing))


def _apply_loop_v2_spec(conn: sqlite3.Connection, loop: dict, *,
                        where: str) -> dict:
    """校验一个 v2 loop 的 kind/roles，并在缺 body 时生成默认阶段序列。"""
    from . import roles as roles_service

    out = dict(loop)
    kind = str(out.get("kind") or "").strip()
    if not kind:
        raise ConflictError(
            f"{where}.kind is required; expected one of " + ", ".join(LOOP_V2_KINDS))
    if kind not in LOOP_V2_KINDS:
        raise ConflictError(
            f"{where}.kind {kind!r} is invalid; expected one of "
            + ", ".join(LOOP_V2_KINDS))

    raw_roles = out.get("roles")
    if not isinstance(raw_roles, dict) or not raw_roles:
        raise ConflictError(
            f"{where}.roles is required: map each stage to an existing role slug")
    roles: dict[str, str] = {}
    for key, value in raw_roles.items():
        role = value.strip() if isinstance(value, str) else ""
        if not role:
            raise ConflictError(f"{where}.roles.{key} must be a role slug string")
        role_row = roles_service.get(conn, role)
        if role_row is None or not role_row.get("enabled", True):
            raise ConflictError(
                f"{where}.roles.{key} references unknown or disabled role {role!r}")
        if roles_service.is_onboarding(conn, role):
            raise ConflictError(
                f"{where}.roles.{key}: onboarding assistant {role!r} "
                "cannot execute loop steps")
        roles[str(key)] = role

    if kind == "refactor":
        _validate_refactor_cycles(out.get("cycles"), where=f"{where}.cycles")

    body = out.get("body")
    if body is None:
        missing = [stage for stage in _LOOP_V2_REQUIRED_ROLES[kind]
                   if stage not in roles]
        if missing:
            raise ConflictError(
                f"{where}.roles is missing required stage(s) for {kind} loop: "
                + ", ".join(f"{where}.roles.{stage}" for stage in missing))
        body = _default_loop_body(kind, roles)
        out["body"] = body

    if isinstance(body, list):
        new_body: list = []
        changed = False
        for index, spec in enumerate(body):
            if isinstance(spec, dict) and isinstance(spec.get("loop"), dict):
                nested = _apply_loop_v2_spec(
                    conn, spec["loop"],
                    where=f"{where}.body[{index}].loop")
                if nested is not spec["loop"]:
                    spec = {**spec, "loop": nested}
                    changed = True
            new_body.append(spec)
        if changed:
            out["body"] = new_body
    return out


# ---- loop kind 放置规则（issue #74 / T17）：只对 schema_version>=2 生效 ----
#
# verification 表示「在验证步骤下按子模块再迭代」，只能嵌套在交付/验证 loop 的
# body 里；integration 表示「全部交付完成后做集成回归」，只能作为顶层 loop，
# 且必须 depends_on 一个交付 loop header，运行期才能等齐所有交付 cycle。

def _loop_kind_of(loop: dict) -> str:
    return str(loop.get("kind") or "").strip()


def _require_delivery_loop_dependency(step: dict, top_by_id: dict[str, dict], *,
                                      loop_id: str, where: str) -> None:
    deps = [str(dep).strip() for dep in _as_list(step.get("depends_on"))]
    for dep in deps:
        target = top_by_id.get(dep)
        if not isinstance(target, dict):
            continue
        target_loop = target.get("loop")
        if (isinstance(target_loop, dict)
                and _loop_kind_of(target_loop) == "delivery"):
            return
    raise ConflictError(
        f"{where}.kind 'integration' requires depends_on to reference a delivery "
        f"loop header; integration loop {loop_id!r} has depends_on={deps}. "
        "Add the delivery loop id, e.g. {\"depends_on\": [\"<delivery-loop-id>\"]}, "
        "so integration runs after all delivery cycles.")


def _validate_nested_loop_kinds(loop: dict, *, where: str,
                                parent_kind: str) -> None:
    body = loop.get("body")
    if not isinstance(body, list):
        return
    for index, spec in enumerate(body):
        if not isinstance(spec, dict):
            continue
        nested = spec.get("loop")
        if not isinstance(nested, dict):
            continue
        nested_id = str(spec.get("id") or f"body[{index}]").strip()
        nested_where = f"{where}.body[{index}].loop"
        kind = _loop_kind_of(nested)
        if kind == "integration":
            raise ConflictError(
                f"{nested_where}.kind 'integration' is only allowed as a top-level "
                f"loop; nested integration loop {nested_id!r} is not allowed. Move "
                "it to the workflow top level and depends_on the delivery loop so "
                "it runs after all delivery cycles.")
        if kind == "verification" and parent_kind not in ("delivery", "verification"):
            raise ConflictError(
                f"{nested_where}.kind 'verification' is only allowed nested inside "
                "a delivery or verification loop body; verification loop "
                f"{nested_id!r} sits under a {parent_kind or 'unknown'!r} loop "
                f"({where}). Move the verification loop under the delivery loop's "
                "verify step.")
        _validate_nested_loop_kinds(nested, where=nested_where, parent_kind=kind)


def _validate_loop_v2_placement(definition: dict) -> None:
    """校验 v2 loop kind 的放置：verification 只嵌套，integration 只顶层。"""
    steps_key = (
        "steps" if isinstance(definition.get("steps"), list)
        else "children" if isinstance(definition.get("children"), list)
        else None)
    if steps_key is None:
        return
    steps = definition[steps_key]
    top_by_id = {
        str(step.get("id") or "").strip(): step
        for step in steps if isinstance(step, dict)
    }
    for index, step in enumerate(steps):
        if not isinstance(step, dict):
            continue
        loop = step.get("loop")
        if not isinstance(loop, dict):
            continue
        loop_id = str(step.get("id") or f"{steps_key}[{index}]").strip()
        where = f"{steps_key}[{index}].loop"
        kind = _loop_kind_of(loop)
        if kind == "verification":
            raise ConflictError(
                f"{where}.kind 'verification' is only allowed nested inside a "
                "delivery or verification loop body; top-level verification loop "
                f"{loop_id!r} is not allowed. Nest it under the delivery loop's "
                "verify step instead.")
        if kind == "integration":
            _require_delivery_loop_dependency(
                step, top_by_id, loop_id=loop_id, where=where)
        _validate_nested_loop_kinds(loop, where=where, parent_kind=kind)


# 硬上限（issue #68 / T11）：只对 schema_version>=2 生效。旧定义保持既有
# 行为——body≥1、cycles 可为字符串、嵌套上限 MAX_LOOP_DEPTH=3。
LOOP_V2_MAX_TOP_LEVEL = 3
LOOP_V2_MAX_DEPTH = 2          # 顶层 loop 记为第 1 层
LOOP_V2_BODY_MIN = 2
LOOP_V2_BODY_MAX = 6
LOOP_V2_MAX_CYCLES = 50
LOOP_V2_MAX_EXPANDED_SLICES = 200


def _v2_loop_limits(loop: dict, *, loop_id: str, depth: int) -> int | None:
    """递归校验一个 v2 loop 的规模上限，返回展开后的切片数。

    cycles 引用任务拆分 artifact 时静态无法计数，返回 None（交给运行期）。
    错误信息带 loop 坐标与拆分建议，方便 Cindy 直接修正草案。
    """
    label = f"loop {loop_id}" if loop_id else "loop"
    if depth > LOOP_V2_MAX_DEPTH:
        raise ConflictError(
            f"{label}: nesting depth {depth} exceeds the schema_version>=2 limit "
            f"of {LOOP_V2_MAX_DEPTH} levels (the top-level loop counts as level 1). "
            "Flatten the plan or split it into separate workflows.")

    body = loop.get("body")
    body_steps = body if isinstance(body, list) else []
    if isinstance(body, list) and not (
            LOOP_V2_BODY_MIN <= len(body) <= LOOP_V2_BODY_MAX):
        raise ConflictError(
            f"{label}: body has {len(body)} step(s); schema_version>=2 requires "
            f"{LOOP_V2_BODY_MIN}–{LOOP_V2_BODY_MAX} body steps. Split the loop, "
            "or merge related steps into one body step.")

    raw_cycles = loop.get("cycles")
    if isinstance(raw_cycles, list):
        cycle_count: int | None = len(raw_cycles)
        if cycle_count > LOOP_V2_MAX_CYCLES:
            raise ConflictError(
                f"{label}: {cycle_count} explicit cycles exceed the "
                f"schema_version>=2 limit of {LOOP_V2_MAX_CYCLES}. Split the work "
                "into more focused loops or separate workflows.")
    else:
        cycle_count = None  # artifact 引用，运行期才展开

    per_cycle = 0
    for index, spec in enumerate(body_steps):
        nested = spec.get("loop") if isinstance(spec, dict) else None
        if isinstance(nested, dict):
            bid = str(spec.get("id") or f"body[{index}]").strip()
            nested_count = _v2_loop_limits(
                nested,
                loop_id=f"{loop_id}.{bid}" if loop_id else bid,
                depth=depth + 1)
            if nested_count is None:
                return None
            per_cycle += nested_count
        else:
            per_cycle += 1
    if cycle_count is None:
        return None
    return cycle_count * per_cycle


def _validate_loop_v2_limits(definition: dict) -> None:
    """校验 v2 定义的 loop 个数、嵌套、body、cycles 与展开切片总数上限。"""
    steps_key = (
        "steps" if isinstance(definition.get("steps"), list)
        else "children" if isinstance(definition.get("children"), list)
        else None)
    if steps_key is None:
        return
    top_loops = [
        (index, step) for index, step in enumerate(definition[steps_key])
        if isinstance(step, dict) and isinstance(step.get("loop"), dict)
    ]
    if len(top_loops) > LOOP_V2_MAX_TOP_LEVEL:
        labels = ", ".join(
            repr(str(step.get("id") or f"{steps_key}[{index}]"))
            for index, step in top_loops)
        raise ConflictError(
            f"workflow declares {len(top_loops)} top-level loops ({labels}); "
            f"schema_version>=2 allows at most {LOOP_V2_MAX_TOP_LEVEL}. Split the "
            "task into separate workflows, or fold related cycles into one loop.")

    total = 0
    for index, step in top_loops:
        loop_id = str(step.get("id") or f"{steps_key}[{index}]").strip()
        count = _v2_loop_limits(step["loop"], loop_id=loop_id, depth=1)
        if count is None:
            continue
        total += count
        if total > LOOP_V2_MAX_EXPANDED_SLICES:
            raise ConflictError(
                f"loop {loop_id!r} pushes the workflow's recursively expanded slice "
                f"count above {LOOP_V2_MAX_EXPANDED_SLICES}; schema_version>=2 allows "
                f"at most {LOOP_V2_MAX_EXPANDED_SLICES}. Split the task into smaller "
                "workflows or reduce cycles/body steps.")


def _apply_loop_v2_schema(conn: sqlite3.Connection, definition: dict) -> dict:
    """按 definition.schema_version 分流：仅 v2 处理 step-level loop。"""
    raw_version = definition.get("schema_version")
    if raw_version is None:
        return definition
    if isinstance(raw_version, bool):
        raise ConflictError(
            f"workflow definition schema_version {raw_version!r} is not supported; "
            "expected 2")
    try:
        version = int(raw_version)
    except (TypeError, ValueError):
        raise ConflictError(
            f"workflow definition schema_version {raw_version!r} is not supported; "
            "expected 2")
    if version == 1:
        return definition
    if version != 2:
        raise ConflictError(
            f"workflow definition schema_version {raw_version!r} is not supported; "
            "expected 2")

    steps_key = (
        "steps" if isinstance(definition.get("steps"), list)
        else "children" if isinstance(definition.get("children"), list)
        else None)
    if steps_key is None:
        return definition
    new_steps: list = []
    for index, step in enumerate(definition[steps_key]):
        if isinstance(step, dict) and isinstance(step.get("loop"), dict):
            step = {
                **step,
                "loop": _apply_loop_v2_spec(
                    conn, step["loop"], where=f"{steps_key}[{index}].loop"),
            }
        new_steps.append(step)
    out = dict(definition)
    out[steps_key] = new_steps
    _validate_loop_v2_placement(out)
    _validate_loop_v2_limits(out)
    return out


def normalize_definition(conn: sqlite3.Connection, definition: dict) -> dict:
    """兼容 flat steps / 静态 slices / 动态 plan_slices+loop 三种写法。

    - flat steps：小型工作流；
    - slices：切片清单已确定，服务端确定性展开（保留兼容）；
    - plan_slices + loop：Cindy 只定义工作流骨架，由运行期角色盘点项目后产出切片，
      服务端再按 loop 模板生成每片闭环（大型任务推荐）。
    """
    if not isinstance(definition, dict):
        raise ConflictError("workflow definition must be an object")
    definition = _apply_loop_v2_schema(conn, definition)
    _validate_entry_shapes(definition)
    if definition.get("slices") and definition.get("loop"):
        raise ConflictError("workflow cannot use both `slices` and `loop`")
    if definition_schema_version(definition) >= 2:
        # v2 新写入：严格形状校验（错误带字段路径）后原样返回，绝不 legacy 收敛，
        # 避免把非法形状悄悄改写成看似合法的字符串/列表。
        validate_definition_shapes(definition)
        if definition.get("slices"):
            return _expand_slices(definition)
        return definition
    if definition.get("steps") or definition.get("children"):
        return normalize_definition_payload(definition)
    if definition.get("slices"):
        return normalize_definition_payload(_expand_slices(definition))
    return normalize_definition_payload(definition)


def _has_step_loop(definition: dict) -> bool:
    """definition 是否含 step 级 loop（与顶层 plan_slices+loop 模板不同）。"""
    steps = definition.get("steps") or definition.get("children") or []
    return any(isinstance(step, dict) and isinstance(step.get("loop"), dict)
               for step in steps)


def _plan_steps(conn: sqlite3.Connection, steps: list[dict], *,
                task_id: str | None = None,
                workflow_id: str | None = None):
    """预校验 id/依赖/环/decision 元数据，返回 raw 与落库计划。"""
    from . import roles as roles_service

    raw: dict[str, dict] = {}
    for s in steps:
        sid = str(s.get("id") or s.get("step_id") or "")
        if not sid:
            raise ConflictError("workflow step missing id")
        if sid in raw:
            raise ConflictError(f"duplicate workflow step id: {sid}")
        raw[sid] = s
    for sid, s in raw.items():
        for dep in (s.get("depends_on") or []):
            if str(dep) not in raw:
                raise ConflictError(f"step {sid}: unknown dependency {dep}")
    state: dict[str, int] = {}

    def visit(sid: str, stack: list[str]) -> None:
        if state.get(sid) == 1:
            raise ConflictError("workflow dependency cycle: " + " -> ".join(stack + [sid]))
        if state.get(sid) == 2:
            return
        state[sid] = 1
        for dep in (raw[sid].get("depends_on") or []):
            visit(str(dep), stack + [sid])
        state[sid] = 2

    for sid in raw:
        visit(sid, [])

    def ancestors(sid: str) -> set[str]:
        found: set[str] = set()
        stack = [str(x) for x in (raw[sid].get("depends_on") or [])]
        while stack:
            cur = stack.pop()
            if cur in found:
                continue
            found.add(cur)
            stack.extend(str(x) for x in (raw[cur].get("depends_on") or []))
        return found

    plan: list[tuple[str, str, str, str, int, list[str], int, dict]] = []
    for sid, s in raw.items():
        role = str(s.get("role") or s.get("role_slug") or "")
        if role and roles_service.is_onboarding(conn, role):
            raise ConflictError(f"step {sid}: onboarding assistant cannot execute workflow steps")
        reviewer = str(s.get("reviewer") or "").strip() or None
        if reviewer and reviewer == role:
            raise ConflictError(
                f"step {sid}: reviewer must differ from implementer ({role})")
        kind = str(s.get("kind") or "task")
        if kind not in ("task", "decision", "plan_slices"):
            raise ConflictError(f"step {sid}: invalid kind {kind!r}")
        gate = 1 if s.get("gate") else 0
        authority = str(s.get("decision_authority") or "").strip().lower()
        if authority not in ("", "ai", "human", "joint"):
            raise ConflictError(f"step {sid}: invalid decision_authority {authority!r}")
        if gate and authority == "ai":
            raise ConflictError(f"step {sid}: a gate cannot use ai authority")
        risk_level = str(s.get("risk_level") or "normal").strip().lower()
        if risk_level not in ("normal", "high", "critical"):
            raise ConflictError(f"step {sid}: invalid risk_level {risk_level!r}")
        reversible = 1 if s.get("reversible", True) else 0
        if kind == "decision" and not reversible and authority == "ai":
            raise ConflictError(
                f"step {sid}: irreversible decisions cannot use ai authority")
        if kind == "decision" and risk_level == "critical" and authority == "ai":
            raise ConflictError(
                f"step {sid}: critical-risk decisions cannot use ai authority")
        triggers = s.get("escalate") or []
        if not isinstance(triggers, list):
            raise ConflictError(f"step {sid}: escalate must be a list")
        options = s.get("decision_options") or []
        if not isinstance(options, list):
            raise ConflictError(f"step {sid}: decision_options must be a list")
        for opt in options:
            if not isinstance(opt, dict):
                raise ConflictError(f"step {sid}: each decision option must be an object")
            if str(opt.get("decision") or "") not in ("approve", "reject", "escalate"):
                raise ConflictError(
                    f"step {sid}: option decision must be approve|reject|escalate")
        question = str(s.get("decision_question") or "").strip() or None
        scope_paths = s.get("scope_paths") or []
        if not isinstance(scope_paths, list):
            raise ConflictError(f"step {sid}: scope_paths must be a list")
        _entry_list(s.get("entry"), where=f"step {sid}")
        # 设计/契约步骤可声明 artifact spec（共享分支 canonical + 文件指纹）。
        from . import artifact_gate
        try:
            artifact_spec = artifact_gate.parse_spec(
                s.get("artifact"), where=f"step {sid}")
        except artifact_gate.ArtifactSpecError as exc:
            raise ConflictError(str(exc)) from exc
        meta = {
            "decision_authority": authority,
            "risk_level": risk_level,
            "reversible": reversible,
            "escalate": [str(x) for x in triggers],
            "decision_question": question,
            "decision_options": options,
            "evidence_required": 1 if s.get("evidence_required") else 0,
            "scope_paths": [str(x) for x in scope_paths],
            "artifact": artifact_spec,
            "subagent_hint": _effective_hint(
                conn, role, s.get("subagent_hint"), where=f"step {sid}",
                task_id=task_id, workflow_id=workflow_id),
        }
        on_reject: list[str] = []
        max_rework = 0
        if kind == "plan_slices":
            # plan_slices 允许作为可选人工门（v1.62 唯一的门禁规则放宽）：
            # 门开启后只有 plan_json 与评审包落库，人工批准后才展开切片。
            if gate and authority in ("ai", "joint"):
                raise ConflictError(
                    f"plan_slices step {sid}: a plan gate cannot use "
                    f"{authority} authority; human approval is required")
            if s.get("on_reject"):
                raise ConflictError(f"step {sid}: on_reject is only valid for decision steps")
        elif kind == "decision":
            if gate:
                raise ConflictError(f"decision step {sid} cannot be a human gate")
            if not (s.get("depends_on") or []):
                raise ConflictError(f"decision step {sid} requires depends_on")
            targets = [str(x) for x in (s.get("on_reject") or [])]
            if not targets:
                raise ConflictError(f"decision step {sid} requires on_reject")
            anc = ancestors(sid)
            for t in targets:
                if t not in raw:
                    raise ConflictError(f"step {sid}: unknown on_reject target {t}")
                if t == sid:
                    raise ConflictError(f"step {sid}: on_reject cannot target itself")
                if t not in anc:
                    raise ConflictError(
                        f"step {sid}: on_reject target {t} is not an ancestor")
                if raw[t].get("gate"):
                    raise ConflictError(
                        f"step {sid}: on_reject target {t} is a gate step")
            # 闭包：目标 + 目标到 decision 之间所有需要一起重做的下游步骤。
            reset = set(targets)
            changed = True
            while changed:
                changed = False
                for a in anc:
                    if a in reset:
                        continue
                    if any(str(d) in reset for d in (raw[a].get("depends_on") or [])):
                        reset.add(a)
                        changed = True
            on_reject = sorted(reset)
            try:
                max_rework = int(s.get("max_rework", 2))
            except (TypeError, ValueError):
                raise ConflictError(f"decision step {sid}: invalid max_rework")
            if max_rework < 0:
                raise ConflictError(f"decision step {sid}: max_rework must be >= 0")
        elif s.get("on_reject"):
            raise ConflictError(f"step {sid}: on_reject is only valid for decision steps")
        if kind == "decision" and authority == "joint" and not role:
            raise ConflictError(f"step {sid}: joint authority requires a decider role")
        plan.append((sid, role, kind, reviewer or "", gate, on_reject, max_rework, meta))

    # 大型多角色工作流必须有决策点，不能退化成一条纯串行链。
    # loop-mode step 已按 cycles × body 组织，不在该规则范围内。
    roles = {str(s.get("role") or s.get("role_slug") or "") for s in raw.values()}
    roles.discard("")
    decisions = [s for s in raw.values()
                 if str(s.get("kind") or "task") in ("decision", "plan_slices")]
    has_loop_step = any(isinstance(s.get("loop"), dict) for s in raw.values())
    if len(raw) >= 6 and len(roles) >= 2 and not decisions and not has_loop_step:
        raise ConflictError(
            f"workflow is a flat serial chain ({len(raw)} steps, {len(roles)} roles, "
            "no decision step). Large multi-role workflows must be organized as per-slice "
            "loops: <slice>.scope → <slice>.execute → <slice>.verify → <slice>.fix → "
            "<slice>.verify2 → <slice>.decide, with the next slice depending on the "
            "previous decide. Use a `plan_slices` step + `loop` template (runtime "
            "slicing), a `slices` definition (static slicing), or add kind=decision steps.")
    return raw, plan


# ---- step 级 loop 展开（issue #25） -------------------------------------
#
# loop 是 step 的规划模式，不是 workflow 级容器：一个 step 声明 body（逻辑步骤
# 序列）与 cycles 来源，创建时展开为 1 个 loop header + 每 cycle × body step 一个
# slice。header 只做聚合，不执行、不分配上下文。


def _cycle_text_list(value: Any, *, where: str) -> list[str]:
    """v2 cycle 的 delivers/acceptance：必须是非空的非空字符串列表。

    缺失、不是列表或全是空串都按字段路径拒绝，避免产出无法演示的迭代。
    """
    if not isinstance(value, list):
        raise ConflictError(
            f"{where} is required: a non-empty list of strings")
    items = [str(item).strip() for item in value]
    items = [item for item in items if item]
    if not items:
        raise ConflictError(
            f"{where} is required: a non-empty list of strings")
    return items


def _optional_text_list(value: Any) -> list[str]:
    """legacy cycle 可选的 delivers/acceptance：宽容解析，非法时回退为空。"""
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _optional_entry_list(value: Any) -> list[str]:
    """cycle 级 entry：宽容解析（字符串 / 字符串列表 / text|criterion 对象）。"""
    if value is None:
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, (list, tuple)):
        out: list[str] = []
        for item in value:
            if isinstance(item, dict):
                text = str(item.get("text") or item.get("criterion") or "").strip()
            else:
                text = str(item or "").strip()
            if text:
                out.append(text)
        return out
    return []


def _cycle_blocked_by(value: Any, *, where: str) -> list[str]:
    """解析 cycle.blocked_by：只允许非空 cycle key 字符串列表。

    引用关系（未知/自依赖/前向/环）在整组 cycles 解析完后统一校验，因此这里
    只做形状校验并带字段路径报错。
    """
    if not isinstance(value, list):
        raise ConflictError(
            f"{where} must be a list of cycle keys (earlier cycles in the "
            f"same loop), got {type(value).__name__}")
    out: list[str] = []
    for index, item in enumerate(value):
        key = item.strip() if isinstance(item, str) else ""
        if not key:
            raise ConflictError(
                f"{where}[{index}] must be a non-empty cycle key string")
        out.append(key)
    return out


def _validate_cycle_blocked_by(cycles: list[dict], *, where: str) -> None:
    """校验 cycle.blocked_by 只能引用同 loop 内更早的 cycle，且无重复/环。

    ``blocked_by`` 允许为空列表：显式“无阻塞”会覆盖隐式串行链。
    """
    index_of = {str(cycle["key"]): pos for pos, cycle in enumerate(cycles)}
    for pos, cycle in enumerate(cycles):
        blockers = cycle.get("blocked_by")
        if blockers is None:
            continue
        seen: set[str] = set()
        for dep in blockers:
            field = f"{where}[{pos}].blocked_by"
            if dep in seen:
                raise ConflictError(
                    f"{field} duplicate cycle key {dep!r}")
            seen.add(dep)
            if dep == cycle["key"]:
                raise ConflictError(
                    f"{field} references cycle {dep!r} itself; a cycle cannot "
                    "block itself")
            if dep not in index_of:
                raise ConflictError(
                    f"{field} references unknown cycle {dep!r}; blocked_by may "
                    "only name cycles in the same loop")
            if index_of[dep] >= pos:
                raise ConflictError(
                    f"{field} references cycle {dep!r}; blocked_by may only "
                    "reference an earlier cycle in the same loop")
    # 防御性环检测：即使引用顺序规则被放宽，也不能让调度依赖成环。
    state: dict[str, int] = {}

    def visit(key: str, stack: list[str]) -> None:
        if state.get(key) == 1:
            raise ConflictError(
                f"{where} blocked_by cycle: " + " -> ".join(stack + [key]))
        if state.get(key) == 2:
            return
        state[key] = 1
        for dep in cycles[index_of[key]].get("blocked_by") or []:
            visit(dep, stack + [key])
        state[key] = 2

    for cycle in cycles:
        visit(str(cycle["key"]), [])


def _loop_cycle_specs(conn: sqlite3.Connection, loop: dict, *,
                      task_id: str | None, strict: bool = False,
                      where: str = "loop.cycles") -> list[dict]:
    """解析 loop.cycles：显式列表或任务拆分 artifact 引用。

    ``strict=True``（schema_version=2）时每个 cycle 必须是对象，且带非空
    ``delivers`` 与 ``acceptance``；旧定义（无 schema_version 或 =1）继续接受
    字符串 cycles，保持只读兼容。
    """
    raw = loop.get("cycles")
    if isinstance(raw, dict):
        from_step = str(raw.get("from_step") or "").strip()
        if from_step:
            # 消费者 loop（T22）：cycles 由运行时 plan_slices 步骤产出，创建时
            # 无法静态展开，先落 loop header；生产者 plan 被接受后再展开。
            if raw.get("artifact") or raw.get("draft") or raw.get("from"):
                raise ConflictError(
                    f"{where}: from_step cannot be combined with an artifact "
                    "reference; pick one cycles source")
            return []
        ref = str(raw.get("artifact") or raw.get("draft")
                  or raw.get("from") or "").strip()
        if not ref:
            raise ConflictError(
                f'{where} artifact reference requires `artifact` '
                '(a task-split draft id or "latest")')
        return _cycles_from_artifact(conn, ref, task_id=task_id)
    if not isinstance(raw, list) or not raw:
        raise ConflictError(
            f"{where} must be a non-empty list or an artifact reference "
            '(e.g. {"artifact": "<draft_id>"} or {"artifact": "latest"})')
    cycles: list[dict] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        title: str | None = None
        delivers: list[str] = []
        acceptance: list[str] = []
        entry: list[str] = []
        blocked_by: list[str] | None = None
        if isinstance(item, dict):
            key = str(item.get("key") or item.get("id") or "").strip()
            title = str(item.get("title") or "").strip() or None
            if strict:
                delivers = _cycle_text_list(
                    item.get("delivers"),
                    where=f"{where}[{index}].delivers")
                acceptance = _cycle_text_list(
                    item.get("acceptance"),
                    where=f"{where}[{index}].acceptance")
            else:
                delivers = _optional_text_list(item.get("delivers"))
                acceptance = _optional_text_list(item.get("acceptance"))
            # T15：cycle 级迭代准则随 cycle 规格透传。
            entry = _optional_entry_list(item.get("entry"))
            # T14：blocked_by 形状与 DAG 合法性校验。
            if item.get("blocked_by") is not None:
                blocked_by = _cycle_blocked_by(
                    item.get("blocked_by"),
                    where=f"{where}[{index}].blocked_by")
        elif isinstance(item, str):
            if strict:
                raise ConflictError(
                    f"{where}[{index}] must be an object with key, delivers and "
                    "acceptance for schema_version 2; legacy string cycles are "
                    "only accepted without schema_version")
            key = item.strip()
        else:
            raise ConflictError(
                f"{where}[{index}] must be a string or object")
        if not key:
            raise ConflictError(f"{where}[{index}] is missing a cycle key")
        if not SLICE_ID_RE.match(key):
            raise ConflictError(
                f"{where}[{index}] invalid cycle key {key!r}: "
                "use letters/digits/_/-, max 64 chars")
        if key in seen:
            raise ConflictError(f"{where} duplicate cycle key {key!r}")
        seen.add(key)
        cycles.append({"key": key, "title": title,
                       "delivers": delivers, "acceptance": acceptance,
                       "entry": entry, "blocked_by": blocked_by})
    _validate_cycle_blocked_by(cycles, where=where)
    return cycles


def _cycles_from_artifact(conn: sqlite3.Connection, ref: str, *,
                          task_id: str | None) -> list[dict]:
    """从任务拆分 artifact（board draft tree）解析 cycles。

    artifact 引用可以是 draft id，或 ``latest``（该任务最新草案）。tree 的每个
    child 是一个 cycle（子 issue）。找不到或为空时给出可操作的错误。
    """
    row = None
    if task_id:
        if ref in ("latest", "task_split"):
            row = conn.execute(
                "SELECT id, tree_json FROM board_drafts WHERE source_task=? "
                "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (task_id,)).fetchone()
        else:
            row = conn.execute(
                "SELECT id, tree_json FROM board_drafts "
                "WHERE id=? AND source_task=?", (ref, task_id)).fetchone()
    if row is None:
        raise ConflictError(
            f"loop.cycles artifact {ref!r} not found for this task; pass an "
            "approved task-split draft id (or \"latest\") or an explicit cycles list")
    tree = jloads(row["tree_json"] or "{}", {})
    children = tree.get("children") if isinstance(tree, dict) else None
    cycles: list[dict] = []
    for child in children or []:
        if not isinstance(child, dict):
            continue
        key = str(child.get("id") or "").strip()
        if not key:
            continue
        if not SLICE_ID_RE.match(key):
            raise ConflictError(
                f"loop.cycles artifact {ref!r} has invalid cycle key {key!r}")
        cycles.append({"key": key,
                       "title": str(child.get("title") or "").strip() or None})
    if not cycles:
        raise ConflictError(
            f"loop.cycles artifact {ref!r} has no child cycles (empty split)")
    keys = [cycle["key"] for cycle in cycles]
    if len(keys) != len(set(keys)):
        raise ConflictError(
            f"loop.cycles artifact {ref!r} has duplicate cycle keys")
    return cycles


# 嵌套 loop 的最大层数（顶层 loop 记为第 1 层）。超过上限直接拒绝，避免
# 展开规模失控和递归栈问题。
MAX_LOOP_DEPTH = 3


def _loop_body_specs(conn: sqlite3.Connection, loop: dict,
                     loop_id: str) -> tuple[dict[str, dict], list[str]]:
    """校验 loop.body 的一层：非空、id 唯一、角色合法、依赖可解析且无环。

    body step 自身也可以声明 loop（嵌套 loop）；它的 body/角色由递归展开时
    继续校验，这一层只校验 id 与依赖关系。
    """
    from . import roles as roles_service

    body = loop.get("body")
    if not isinstance(body, list) or not body:
        raise ConflictError(
            f"loop {loop_id}: body must be a non-empty list of logical steps")
    raw: dict[str, dict] = {}
    order: list[str] = []
    for index, spec in enumerate(body):
        if not isinstance(spec, dict):
            raise ConflictError(f"loop {loop_id}: body[{index}] must be an object")
        bid = str(spec.get("id") or "").strip()
        if not bid:
            raise ConflictError(f"loop {loop_id}: body[{index}] is missing a step id")
        if not SLICE_ID_RE.match(bid):
            raise ConflictError(
                f"loop {loop_id}: body step id {bid!r} is invalid "
                "(letters/digits/_/-, max 64 chars)")
        if bid in raw:
            raise ConflictError(f"loop {loop_id}: duplicate body step id {bid!r}")
        if "loop" in spec and not isinstance(spec.get("loop"), dict):
            raise ConflictError(
                f"loop {loop_id}: body step {bid}: loop must be an object")
        if not isinstance(spec.get("loop"), dict):
            kind = str(spec.get("kind") or "task")
            if kind not in ("task", "decision"):
                raise ConflictError(
                    f"loop {loop_id}: body step {bid}: kind must be task or decision")
            role = str(spec.get("role") or spec.get("role_slug") or "").strip()
            if not role:
                raise ConflictError(
                    f"loop {loop_id}: body step {bid}: role is required")
            role_row = roles_service.get(conn, role)
            if role_row is None or not role_row.get("enabled", True):
                raise ConflictError(
                    f"loop {loop_id}: body step {bid}: role {role!r} is unknown "
                    "or disabled")
            if roles_service.is_onboarding(conn, role):
                raise ConflictError(
                    f"loop {loop_id}: body step {bid}: onboarding assistant "
                    "cannot execute steps")
        raw[bid] = spec
        order.append(bid)
    for bid in order:
        for dep in _as_list(raw[bid].get("depends_on")):
            dep = str(dep).strip()
            if dep not in raw:
                raise ConflictError(
                    f"loop {loop_id}: body step {bid}: unknown body "
                    f"dependency {dep!r}")
        for target in _as_list(raw[bid].get("on_reject")):
            target = str(target).strip()
            if target not in raw:
                raise ConflictError(
                    f"loop {loop_id}: body step {bid}: unknown on_reject "
                    f"target {target!r}")
            if isinstance(raw[target].get("loop"), dict):
                raise ConflictError(
                    f"loop {loop_id}: body step {bid}: on_reject target "
                    f"{target} cannot be a nested loop")
    state: dict[str, int] = {}

    def visit(bid: str, stack: list[str]) -> None:
        if state.get(bid) == 1:
            raise ConflictError(
                f"loop {loop_id}: body dependency cycle: "
                + " -> ".join(stack + [bid]))
        if state.get(bid) == 2:
            return
        state[bid] = 1
        for dep in _as_list(raw[bid].get("depends_on")):
            visit(str(dep).strip(), stack + [bid])
        state[bid] = 2

    for bid in order:
        visit(bid, [])
    return raw, order


def _expand_loop_node(conn: sqlite3.Connection, step: dict, *,
                      loop_id: str, parent_slice_id: str | None,
                      external_deps: list[str], depth: int,
                      task_id: str | None, strict: bool = False) -> list[dict]:
    """递归展开一个 loop-mode step 为 header + cycles × body 行。

    ``loop_id`` 是该 loop 的完整坐标：顶层 loop 就是 step id，嵌套 loop 是
    ``<外层 loop>.<cycle>.<body step>``。body step 若自己声明 loop，则在同一个
    cycle 下递归展开，``parent_slice_id`` 指向外层 loop header。

    ``strict``（schema_version=2）要求每个 cycle 显式写非空 delivers/acceptance。
    """
    loop = step.get("loop")
    if not isinstance(loop, dict):
        raise ConflictError(f"loop step {loop_id or '?'}: loop must be an object")
    if not loop_id:
        raise ConflictError("loop-mode step is missing an id")
    if depth > MAX_LOOP_DEPTH:
        raise ConflictError(
            f"loop {loop_id}: nesting depth exceeds {MAX_LOOP_DEPTH} levels; "
            "flatten the plan or split it into separate workflows")
    # 顶层 loop id 必须可单独命名；嵌套 id 是带点的完整坐标。
    if depth == 1 and not SLICE_ID_RE.match(loop_id):
        raise ConflictError(
            f"loop step id {loop_id!r} is invalid "
            "(letters/digits/_/-, max 64 chars)")
    concurrency = str(loop.get("concurrency") or "serial").strip()
    if concurrency not in ("serial", "parallel"):
        raise ConflictError(
            f"loop {loop_id}: concurrency must be serial or parallel")
    cycles = _loop_cycle_specs(
        conn, loop, task_id=task_id, strict=strict,
        where=f"loop {loop_id}.cycles")
    body, body_order = _loop_body_specs(conn, loop, loop_id)
    external_deps = [str(dep) for dep in external_deps]
    title = str(step.get("title") or loop_id)

    successors: dict[str, list[str]] = {bid: [] for bid in body_order}
    for bid in body_order:
        for dep in _as_list(body[bid].get("depends_on")):
            successors[str(dep).strip()].append(bid)
    terminals = [bid for bid in body_order if not successors[bid]]

    def coord(cycle_key: str, body_id: str) -> str:
        # 平铺 body step 的 slice 与嵌套 loop header 使用同一坐标格式。
        return f"{loop_id}.{cycle_key}.{body_id}"

    header = {
        "id": loop_id,
        "title": title,
        "role": "",
        "kind": "task",
        "depends_on": external_deps,
        "instructions": str(step.get("instructions") or ""),
        # 保留 loop 规格供审计/重展开识别；loop_expanded 保证幂等。
        "loop": loop,
        "loop_expanded": True,
        "slice_kind": "loop_header",
        "loop_id": loop_id,
        "loop_header_id": loop_id,
        # 嵌套 header 记录它在外层哪个 cycle / body step 下。
        "cycle_key": step.get("cycle_key"),
        "body_step_id": step.get("body_step_id"),
        "parent_slice_id": parent_slice_id,
        "slice_index": None,
    }
    expanded: list[dict] = [header]

    previous_cycle_key: str | None = None
    previous_terminals: list[str] = []
    terminals_by_cycle: dict[str, list[str]] = {}
    for cycle in cycles:
        ckey = cycle["key"]
        cycle_title = cycle.get("title")
        blockers = cycle.get("blocked_by")
        if blockers is not None:
            # 显式 blocked_by 覆盖隐式串行链：根 slice 等待每个阻塞 cycle 的
            # 终止 slice；空列表表示该 cycle 独立，只等 loop 外部依赖。
            cycle_root_deps = [coord(blocker, terminal)
                               for blocker in blockers
                               for terminal in terminals_by_cycle[blocker]]
        elif previous_cycle_key is None or concurrency == "parallel":
            # 未写 blocked_by 且并行/首个 cycle：根只等外部依赖。
            cycle_root_deps = list(external_deps)
        else:
            # 未写 blocked_by 的串行默认：根等待前一个声明 cycle 的终止 slice。
            cycle_root_deps = [coord(previous_cycle_key, terminal)
                               for terminal in previous_terminals]
        for index, bid in enumerate(body_order):
            spec = body[bid]
            label = str(spec.get("title") or bid)
            deps = [coord(ckey, str(dep).strip())
                    for dep in _as_list(spec.get("depends_on"))]
            if not deps:
                deps = list(cycle_root_deps)
            # 「loop · cycle · body」：cycle 段用于 UI 迭代分组标题。
            title_parts = [title, cycle_title or ckey, label]
            if isinstance(spec.get("loop"), dict):
                nested_id = coord(ckey, bid)
                nested_step = {
                    **{k: v for k, v in spec.items()
                       if k not in ("id", "title", "depends_on", "entry")},
                    "id": nested_id,
                    "title": " · ".join(title_parts),
                    "depends_on": deps,
                    "cycle_key": ckey,
                    "body_step_id": bid,
                }
                expanded.extend(_expand_loop_node(
                    conn, nested_step, loop_id=nested_id,
                    parent_slice_id=loop_id, external_deps=deps,
                    depth=depth + 1, task_id=task_id, strict=strict))
            else:
                on_reject = [coord(ckey, str(target).strip())
                             for target in _as_list(spec.get("on_reject"))]
                # T15：该 slice 所属 cycle 的迭代要求（loop 级 + cycle 级）注入指令，
                # 并把完整 cycle 规格落库；不并入 slice 的 acceptance。
                phase = _loop_step_phase(spec)
                cycle_spec = {
                    "key": ckey,
                    "title": cycle_title,
                    "delivers": list(cycle.get("delivers") or []),
                    "acceptance": list(cycle.get("acceptance") or []),
                    "entry": list(cycle.get("entry") or []),
                    "phase": phase,
                    "blocked_by": list(cycle.get("blocked_by") or []),
                }
                requirements = _cycle_requirements_block(
                    loop,
                    cycle_entry=list(cycle.get("entry") or []),
                    cycle_acceptance=list(cycle.get("acceptance") or []),
                    phase=phase)
                instructions = _inject_cycle_requirements(
                    str(spec.get("instructions") or spec.get("description") or ""),
                    requirements)
                expanded.append({
                    "id": coord(ckey, bid),
                    "title": " · ".join(title_parts),
                    "role": str(spec.get("role") or spec.get("role_slug") or ""),
                    "kind": str(spec.get("kind") or "task"),
                    "depends_on": deps,
                    "instructions": instructions,
                    "acceptance": spec.get("acceptance") or [],
                    "entry": _entry_list(
                        spec.get("entry"), where=f"loop body {bid}"),
                    "cycle_spec": cycle_spec,
                    "gate": bool(spec.get("gate")),
                    "reviewer": spec.get("reviewer"),
                    "contract": spec.get("contract"),
                    "on_reject": on_reject,
                    "max_rework": spec.get("max_rework", 2),
                    "evidence_required": spec.get("evidence_required"),
                    # 设计/契约 body step 的 artifact spec 对该 loop 的每个 cycle
                    # slice 生效；不复制会在展开时被静默丢弃（#33）。
                    "artifact": spec.get("artifact"),
                    "slice_kind": "loop_body",
                    "loop_id": loop_id,
                    "loop_header_id": loop_id,
                    "cycle_key": ckey,
                    "body_step_id": bid,
                    # 嵌套 slice 挂在所属嵌套 header 下；顶层保持 None 兼容。
                    "parent_slice_id": loop_id if depth > 1 else None,
                    "slice_index": index,
                })
        terminals_by_cycle[ckey] = terminals
        previous_cycle_key = ckey
        previous_terminals = terminals
    return expanded


# 交付 loop 启发式（issue #29）：body 逻辑步骤的语义分类只用于识别
# 「平级全局 dev/test loop」这一反模式，不限制 body 形状，也不要求固定阶段。
# 分类以 id/title/role 的常见措辞为信号；识别不了时归为 other，保持放行。
_DECIDE_HINTS = (
    "decide", "decision", "approv", "signoff", "sign-off", "gate",
    "决策", "裁定", "审批", "放行",
)
_VERIFY_HINTS = (
    "test", "verify", "verification", "check", "qa", "valid", "review",
    "audit", "inspect", "assess", "测试", "验证", "校验", "复核", "检查",
    "审查", "审计",
)
_FIX_HINTS = (
    "fix", "repair", "remediat", "rework", "修复", "返工", "补证",
)
_IMPLEMENT_HINTS = (
    "implement", "impl", "build", "dev", "code", "develop", "write",
    "deliver", "scope", "design", "create", "setup", "add", "refactor",
    "实现", "开发", "编码", "编写", "交付", "设计", "搭建", "重构",
)


def _loop_step_phase(spec: dict) -> str:
    text = " ".join(
        str(spec.get(key) or "")
        for key in ("id", "title", "role", "role_slug")
    ).lower()
    if any(hint in text for hint in _DECIDE_HINTS):
        return "decide"
    if any(hint in text for hint in _VERIFY_HINTS):
        return "verify"
    if any(hint in text for hint in _FIX_HINTS):
        return "fix"
    if any(hint in text for hint in _IMPLEMENT_HINTS):
        return "implement"
    return "other"


def _loop_cycle_signature(loop: dict) -> set[str]:
    """cycles 的粗粒度签名：显式 key 集合，或 artifact 引用。

    显式列表按 key 比较；同一 artifact 引用视为同一循环域（内容未展开前
    无法逐项比较）。用于发现两个平级 loop 是否覆盖同一批 cycle。
    """
    raw = loop.get("cycles")
    if isinstance(raw, dict):
        ref = str(raw.get("artifact") or raw.get("draft")
                  or raw.get("from") or "").strip()
        return {f"artifact:{ref}"} if ref else set()
    signature: set[str] = set()
    for item in raw or []:
        if isinstance(item, dict):
            key = item.get("key") or item.get("id")
        elif isinstance(item, str):
            key = item
        else:
            continue
        key = str(key or "").strip()
        if key:
            signature.add(key)
    return signature


def _validate_delivery_loop_planning(steps: list[dict]) -> None:
    """拒绝把同一批 cycle 的实现与验证拆成平级全局 loop。

    允许：一个交付 loop（body 内含实现 + 验证 + 决策），验证跨 sub-module 时
    在 verify step 下嵌套 loop，或交付完成后声明依赖交付 loop 的集成 loop。
    拒绝：两个顶层 loop 覆盖同一循环域，其中一个只做验证而另一个做实现——
    这会退化成「全局 dev loop + 全局 test loop」，测试不再在 slice 内完成。
    """
    loops: list[dict] = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        loop = step.get("loop")
        if not isinstance(loop, dict) or step.get("loop_expanded"):
            continue
        body = loop.get("body")
        if not isinstance(body, list) or not body:
            # 空 body/cycles 由展开校验给出更具体的错误。
            continue
        phases = [
            _loop_step_phase(spec)
            for spec in body if isinstance(spec, dict)
        ]
        if not phases:
            continue
        loops.append({
            "id": str(step.get("id") or ""),
            "cycles": _loop_cycle_signature(loop),
            "has_implement": "implement" in phases,
            "verify_only": (
                "verify" in phases
                and all(phase in ("verify", "fix", "decide") for phase in phases)
            ),
        })
    for index, first in enumerate(loops):
        for second in loops[index + 1:]:
            if not (first["cycles"] & second["cycles"]):
                continue
            split = (
                (first["has_implement"] and second["verify_only"])
                or (second["has_implement"] and first["verify_only"])
            )
            if not split:
                continue
            raise ConflictError(
                f"workflow declares sibling loops {first['id']!r} and "
                f"{second['id']!r} over the same cycles but splits implementation "
                "from verification into separate global loops. Plan one delivery "
                "loop instead: cycles = sub-issues (or a task-split artifact), with "
                "implement, verify/test, fix and decide inside each cycle body so "
                "testing happens in the same slice; nest a verification loop under "
                "the verify step when it spans sub-modules; put an optional final "
                "integration loop after delivery and declare depends_on on the "
                "delivery loop."
            )


def _is_v2_definition(definition: dict) -> bool:
    """definition 是否声明 schema_version=2（严格循环校验只对 v2 生效）。"""
    raw = definition.get("schema_version")
    if raw is None or isinstance(raw, bool):
        return False
    try:
        return int(raw) == 2
    except (TypeError, ValueError):
        return False


def _consumer_from_step(loop: dict) -> str | None:
    """loop.cycles 若是 ``{"from_step": "<plan_step>"}`` 返回生产者步骤 id。

    消费者 loop（T22）：创建时只知道生产者步骤，cycles 要等运行时盘点结果。
    """
    if not isinstance(loop, dict):
        return None
    raw = loop.get("cycles")
    if not isinstance(raw, dict):
        return None
    return str(raw.get("from_step") or "").strip() or None


def _validate_consumer_loop_refs(steps: list, *,
                                 where: str = "definition.steps") -> None:
    """校验 ``cycles.from_step``：必须指向一个 plan_slices 生产者步骤。

    - 只允许顶层 loop 消费运行时 cycles；嵌套 loop 不支持 from_step。
    - 生产者必须存在且 kind=plan_slices。展开由「生产者 plan 被接受」事件驱动，
      因此不强制消费者声明 depends_on；缺失时 header 仍会等生产者产出后展开。
    - from_step 不能与 artifact 引用同时出现，也不能自引用。
    """
    raw: dict[str, dict] = {}
    for step in steps:
        if isinstance(step, dict):
            sid = str(step.get("id") or step.get("step_id") or "").strip()
            if sid:
                raw[sid] = step

    def walk_nested(loop: dict, nested_where: str) -> None:
        body = loop.get("body")
        if not isinstance(body, list):
            return
        for index, spec in enumerate(body):
            if not isinstance(spec, dict) or not isinstance(spec.get("loop"), dict):
                continue
            if _consumer_from_step(spec["loop"]):
                raise ConflictError(
                    f"{nested_where}.body[{index}].loop.cycles.from_step is not "
                    "supported on nested loops; only a top-level loop may consume "
                    "a plan_slices step")
            walk_nested(spec["loop"],
                        f"{nested_where}.body[{index}].loop")

    for index, step in enumerate(steps):
        if not isinstance(step, dict):
            continue
        loop = step.get("loop")
        if not isinstance(loop, dict) or step.get("loop_expanded"):
            continue
        walk_nested(loop, f"{where}[{index}].loop")
        from_step = _consumer_from_step(loop)
        if not from_step:
            continue
        raw_cycles = loop.get("cycles") or {}
        if (raw_cycles.get("artifact") or raw_cycles.get("draft")
                or raw_cycles.get("from")):
            raise ConflictError(
                f"{where}[{index}].loop.cycles: from_step cannot be combined "
                "with an artifact reference; pick one cycles source")
        sid = str(step.get("id") or step.get("step_id")
                  or f"{where}[{index}]").strip()
        if from_step == sid:
            raise ConflictError(
                f"{where}[{index}].loop.cycles.from_step cannot reference its "
                "own loop step")
        producer = raw.get(from_step)
        if producer is None:
            raise ConflictError(
                f"{where}[{index}].loop.cycles.from_step {from_step!r} does not "
                "name a workflow step")
        if str(producer.get("kind") or "task") != "plan_slices":
            raise ConflictError(
                f"{where}[{index}].loop.cycles.from_step {from_step!r} must "
                "reference a plan_slices step")


def _enforce_expanded_slice_budget(definition: dict, steps: list, *,
                                   where: str = "workflow") -> int:
    """展开后统计 loop body slice 总数并强制 ≤200（issue #68/#79）。

    ``_validate_loop_v2_limits`` 无法静态计数 artifact/from_step 引用的 cycles，
    这里在真正展开出一行行 slice 后兜底，关闭 T11 的 artifact 预算缺口。
    """
    if not _is_v2_definition(definition):
        return 0
    total = sum(
        1 for step in steps
        if isinstance(step, dict) and step.get("slice_kind") == "loop_body")
    if total > LOOP_V2_MAX_EXPANDED_SLICES:
        raise ConflictError(
            f"{where}: expanding loops produces {total} slices; "
            f"schema_version>=2 allows at most {LOOP_V2_MAX_EXPANDED_SLICES}. "
            "Split the task into smaller workflows or reduce cycles/body steps.")
    return total


def expand_step_loops(conn: sqlite3.Connection, definition: dict, *,
                      task_id: str | None = None) -> dict:
    """把 definition 中的多个/嵌套 loop-mode step 展开为 header + slices。幂等。

    每个顶层 loop-mode step 独立展开；body 里的 loop 递归展开，因此一个
    workflow 可以同时有交付 loop、验证 loop 和集成 loop。展开前先校验规划
    启发式（拒绝平级全局 dev/test loop）。

    schema_version=2 的定义在展开时要求每个 cycle 写非空 delivers/acceptance；
    旧定义（无 schema_version 或 =1）保持字符串 cycles 兼容。
    """
    if not isinstance(definition, dict):
        return definition
    # `children` 是 `steps` 的兼容别名（与 _plan_steps/_apply_loop_v2_schema 同口径）；
    # 只展开 steps 会让 children 形式的 loop 定义静默不展开。
    if isinstance(definition.get("steps"), list):
        steps_key = "steps"
    elif isinstance(definition.get("children"), list):
        steps_key = "children"
    else:
        return definition
    steps = definition[steps_key]
    strict = _is_v2_definition(definition)
    _validate_consumer_loop_refs(steps, where=f"definition.{steps_key}")
    _validate_delivery_loop_planning(steps)
    pending = [
        step for step in steps
        if isinstance(step, dict) and isinstance(step.get("loop"), dict)
        and not step.get("loop_expanded")
    ]
    if not pending:
        return definition
    expanded: list[dict] = []
    for step in steps:
        if (isinstance(step, dict) and isinstance(step.get("loop"), dict)
                and not step.get("loop_expanded")):
            expanded.extend(_expand_loop_node(
                conn, step, loop_id=str(step.get("id") or "").strip(),
                parent_slice_id=None,
                external_deps=[str(dep) for dep in _as_list(step.get("depends_on"))],
                depth=1, task_id=task_id, strict=strict))
        else:
            expanded.append(step)
    out = dict(definition)
    out[steps_key] = expanded
    _enforce_expanded_slice_budget(
        definition, expanded, where=f"definition.{steps_key}")
    return out


LOOP_PHASES = ("execute", "verify", "fix", "verify2", "decide")


LOOP_HINT_PHASES = ("scope", *LOOP_PHASES)


def _require_loop_subagent_decisions(loop: dict) -> None:
    """Cindy 必须对每个写出的 loop 阶段显式决定是否注入 subagent 提示。

    提示词是软约束，首个真实审计任务里 Cindy 直接漏写了该字段，导致
    verify/fix/verify2 全部按 false 生成。这里把「决策」变成草案校验的一部分：
    可以写 false，但不能不写，避免静默退化。
    """
    missing = [
        phase for phase in LOOP_HINT_PHASES
        if isinstance(loop.get(phase), dict) and "subagent_hint" not in loop[phase]
    ]
    if missing:
        raise ConflictError(
            "workflow loop phases must explicitly set `subagent_hint` (true|false): "
            + ", ".join(f"loop.{phase}" for phase in missing)
            + ". Set true only when the phase must verify multiple independent conditions, "
              "trace source/sink across modules, or read enough surrounding code to overflow "
              "the checker context; otherwise false.")
    invalid = [
        phase for phase in LOOP_HINT_PHASES
        if isinstance(loop.get(phase), dict)
        and "subagent_hint" in loop[phase]
        and not isinstance(loop[phase]["subagent_hint"], bool)
    ]
    if invalid:
        raise ConflictError(
            "workflow loop phase subagent_hint must be a JSON boolean (true|false): "
            + ", ".join(f"loop.{phase}" for phase in invalid))


# 存量模板（升级前发布/已落库的 workflow 定义）可能让 decide 与 verify 共用角色。
# 这类定义只能由服务端在套用旧模板 / 重启旧 workflow 时放行；新的 loop 模板
# 必须显式分离角色，避免同一角色自判。放行后 decide 步骤走 stage 槽。
LEGACY_EQUAL_ROLE_MARKER = "legacy_equal_decide_verify"


def _equal_decide_verify_allowed(definition: dict,
                                 allow_equal_decide_verify: bool = False) -> bool:
    return bool(allow_equal_decide_verify
                or (isinstance(definition, dict)
                    and definition.get(LEGACY_EQUAL_ROLE_MARKER)))


def _validate_loop(conn: sqlite3.Connection, definition: dict,
                   raw: dict[str, dict], *, task_id: str | None = None,
                   workflow_id: str | None = None,
                   allow_equal_decide_verify: bool = False) -> None:
    """校验 plan_slices + loop 模板；切片由运行期角色产出，模板由 Cindy 定义。"""
    from . import roles as roles_service

    loop = definition.get("loop")
    plan_steps = [sid for sid, s in raw.items()
                  if str(s.get("kind") or "task") == "plan_slices"]
    if not loop:
        # 新模型（T21）：plan_slices 是运行时 cycles 生产者，不再要求顶层 loop。
        # 它产出的 cycles 由后续 step-level loop 通过 `cycles.from_step` 消费。
        # 旧模型（plan_slices + 顶层 loop）仍走下面的模板校验，继续可运行。
        return
    if not isinstance(loop, dict):
        raise ConflictError("workflow loop must be an object")
    for phase in LOOP_HINT_PHASES:
        spec = loop.get(phase)
        if isinstance(spec, dict):
            _entry_list(spec.get("entry"), where=f"workflow loop.{phase}")
    if len(plan_steps) != 1:
        raise ConflictError(
            "workflow must contain exactly one plan_slices step when `loop` is set")
    plan_id = plan_steps[0]
    if str(loop.get("from") or "") != plan_id:
        raise ConflictError(f"workflow loop.from must reference plan_slices step {plan_id}")

    def role_of(phase: str, default: str = "") -> str:
        spec = loop.get(phase)
        if spec is None and default:
            return default
        if not isinstance(spec, dict):
            raise ConflictError(f"workflow loop.{phase} must be an object")
        role = str(spec.get("role") or default).strip()
        if not role:
            raise ConflictError(f"workflow loop.{phase}.role is required")
        if roles_service.is_onboarding(conn, role):
            raise ConflictError(
                f"workflow loop.{phase}: onboarding assistant cannot execute steps")
        if spec.get("gate"):
            raise ConflictError(f"workflow loop.{phase} cannot be a human gate")
        if spec.get("on_reject"):
            raise ConflictError(
                f"workflow loop.{phase}: on_reject is managed by the generated decide step")
        return role

    execute_role = role_of("execute")
    verify_role = role_of("verify")
    fix_role = role_of("fix", execute_role)
    verify2_role = role_of("verify2", verify_role)
    decision_role = role_of("decide")
    if execute_role == verify_role:
        raise ConflictError("workflow loop: verify.role must differ from execute.role")
    if fix_role == verify_role:
        raise ConflictError("workflow loop: fix.role must differ from verify.role")
    if decision_role in (execute_role, fix_role):
        raise ConflictError(
            "workflow loop: decide.role must differ from execute/fix roles")
    if (decision_role == verify_role
            and not _equal_decide_verify_allowed(definition,
                                                 allow_equal_decide_verify)):
        raise ConflictError(
            "workflow loop: decide.role must differ from verify.role; "
            "the same role must not judge work it verified. "
            "Existing templates with equal roles keep running in a stage-keyed "
            "context slot, but new loop templates must separate the roles.")
    scope = loop.get("scope")
    scope_role = decision_role
    if scope is not None:
        if not isinstance(scope, dict):
            raise ConflictError("workflow loop.scope must be an object")
        scope_role = str(scope.get("role") or decision_role).strip()
        if roles_service.is_onboarding(conn, scope_role):
            raise ConflictError(
                "workflow loop.scope: onboarding assistant cannot execute steps")
        if scope.get("gate"):
            raise ConflictError("workflow loop.scope cannot be a human gate")
        if scope.get("on_reject"):
            raise ConflictError(
                "workflow loop.scope: on_reject is managed by the generated decide step")
    try:
        max_rework = int((loop.get("decide") or {}).get("max_rework", 2))
    except (TypeError, ValueError):
        raise ConflictError("workflow loop.decide.max_rework must be an integer")
    if max_rework < 0:
        raise ConflictError("workflow loop.decide.max_rework must be >= 0")
    # 能力感知：角色 runtime 不支持 subagent 时，hint 一律降为 false 并审计。
    # 这里就地改写 definition；create_workflow 随后会把它写入 definition_json，
    # 运行期切片展开读取的就是降级后的值。
    phase_roles = {
        "scope": scope_role, "execute": execute_role, "verify": verify_role,
        "fix": fix_role, "verify2": verify2_role, "decide": decision_role,
    }
    for phase in LOOP_HINT_PHASES:
        spec = loop.get(phase)
        if isinstance(spec, dict) and "subagent_hint" in spec:
            effective = _effective_hint(
                conn, phase_roles.get(phase), spec["subagent_hint"],
                where=f"workflow loop.{phase}", task_id=task_id,
                workflow_id=workflow_id)
            if not effective:
                spec["subagent_hint"] = False


SLICE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


LOOP_RESERVED_IDS = {"scope", "verify", "fix", "verify2", "decide"}


def _merge_unique(*groups) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for group in groups:
        for item in _as_list(group):
            text = str(item).strip()
            if text and text not in seen:
                seen.add(text)
                out.append(text)
    return out


ENTRY_HEADER = (
    "## 入口准则（开始前逐条确认；不满足先与相关角色确认或升级，不得带着缺失条件开工）"
)


def _entry_list(value, *, where: str) -> list[str]:
    """规范化入口准则（委托 ``definition_schema.entry_texts``，单一实现）。

    入口准则是 Cindy 在设计 workflow 时写下的前置条件；运行时只作为提示与
    自检依据，不改变调度（依赖完成等机械门仍由引擎保证）。
    """
    return entry_texts(value, where=where)


def _entry_block(entry: list[str]) -> str:
    if not entry:
        return ""
    return ENTRY_HEADER + "\n" + "\n".join(f"- {text}" for text in entry)


def _apply_entry(instructions, entry) -> str:
    """把入口准则渲染成步骤指令的前置块；幂等（已渲染则不重复）。"""
    text = str(instructions or "").strip()
    items = _entry_list(entry, where="step entry")
    if not items or ENTRY_HEADER in text:
        return text
    block = _entry_block(items)
    return block + ("\n\n" + text if text else "")


# ---- 迭代准则注入（issue #72 / T15） ---------------------------------------
#
# loop.entry/acceptance 是整轮共同要求，cycle.entry/acceptance 是该 cycle 的要求。
# 二者注入该 cycle 下每个 slice 的指令里，作为「迭代要求（cycle）」区块，并要求
# slice 结合自身阶段细化自己的准则；绝不把它们逐字复制成 slice 验收。
CYCLE_REQUIREMENTS_HEADER = "## 迭代要求（cycle）"


def _cycle_requirements_block(loop: dict, *, cycle_entry: list[str],
                              cycle_acceptance: list[str],
                              phase: str) -> str:
    loop_entry = _optional_entry_list(loop.get("entry"))
    loop_acceptance = _optional_text_list(loop.get("acceptance"))
    if not (loop_entry or loop_acceptance or cycle_entry or cycle_acceptance):
        return ""
    lines = [
        CYCLE_REQUIREMENTS_HEADER,
        "",
        "以下为所属 cycle 的整体迭代要求（loop 级与 cycle 级），对本 cycle 下每个 "
        f"slice 都成立。请结合本 slice 所处阶段（{phase or 'task'}）细化出该 slice "
        "自己的入口准则与验收标准，不要把下列要求逐字照抄为 slice 验收。",
    ]

    def section(title: str, items: list[str]) -> None:
        if not items:
            return
        lines.append("")
        lines.append(title)
        lines.extend(f"- {text}" for text in items)

    section("Loop 入口准则：", loop_entry)
    section("Loop 验收要求：", loop_acceptance)
    section("Cycle 入口准则：", cycle_entry)
    section("Cycle 验收要求：", cycle_acceptance)
    # T16：把细化结果记录成结构化 comment，供读模型/看板解析；缺失只提醒。
    lines.extend([
        "",
        "首轮请用一条 `anvil task comment` 记录本 slice 细化后的准则"
        "（系统解析后与 cycle 要求一起在看板展示；缺失只提醒，不阻断提交）：",
        "",
        "```anvil-slice-criteria",
        '{"entry":["..."],"acceptance":["..."]}',
        "```",
    ])
    return "\n".join(lines)


def _inject_cycle_requirements(instructions, block: str) -> str:
    """把迭代要求区块前置到 slice 指令；幂等。"""
    text = str(instructions or "").strip()
    if not block or CYCLE_REQUIREMENTS_HEADER in text:
        return text
    return block + ("\n\n" + text if text else "")


SLICE_COLLAB_RULE = (
    "协作路由（先判断再行动）：先查 workflow 是否已排定该产出（有则别重复建单；顺序不对 @cindy）；"
    "本 step 验收依赖的结果：自己做 / 同角色只读用 subagent / 仅评审用 mention / "
    "另一角色独立验收用委派；本 step 不依赖、切片外且需独立上下文的工作用 dispatch；"
    "都不适用就记录，不新建工作。"
)


def _append_collab_rule(text: str) -> str:
    text = str(text or "").strip()
    if SLICE_COLLAB_RULE in text:
        return text
    return (text + "\n\n" + SLICE_COLLAB_RULE) if text else SLICE_COLLAB_RULE


def _slice_context(slice: dict) -> str:
    lines = [f"切片：{slice.get('title') or slice.get('id')}（id={slice.get('id')}）"]
    if slice.get("objective"):
        lines.append(f"目标：{slice['objective']}")
    if slice.get("scope_paths"):
        lines.append("范围：" + "、".join(str(p) for p in slice["scope_paths"]))
    if slice.get("instructions"):
        lines.append("切片说明：\n" + str(slice["instructions"]))
    return "\n".join(lines)


def _loop_spec(loop: dict, phase: str) -> dict:
    spec = loop.get(phase)
    return spec if isinstance(spec, dict) else {}


def _join_instructions(spec: dict, context: str, extra: str = "") -> str:
    parts: list[str] = []
    if str(spec.get("instructions") or "").strip():
        parts.append(str(spec["instructions"]).strip())
    if extra.strip():
        parts.append(extra.strip())
    if context.strip():
        parts.append(context.strip())
    return _append_collab_rule("\n\n".join(parts))


def _dynamic_slice_steps(conn: sqlite3.Connection, plan_step_id: str, loop: dict,
                         slices: list[dict], existing_ids: set[str],
                         weight: str = "standard",
                         previous_decide: str | None = None,
                         known_slice_ids: set[str] | None = None) -> list[dict]:
    """按 loop 模板把运行期切片展开成每片小闭环。

    生成 ID：<plan_step>.<slice_id>.<phase>，便于决策步骤按切片前缀汇总。
    `previous_decide` 用于增量修订：新切片从已有最后一片的 decide 之后续接。
    """
    from . import roles as roles_service

    steps: list[dict] = []
    seen: set[str] = set(existing_ids)

    execute_default = str(_loop_spec(loop, "execute").get("role") or "").strip()
    verify_default = str(_loop_spec(loop, "verify").get("role") or "").strip()
    fix_default = str(_loop_spec(loop, "fix").get("role") or execute_default).strip()
    verify2_default = str(_loop_spec(loop, "verify2").get("role") or verify_default).strip()
    decision_default = str(_loop_spec(loop, "decide").get("role") or "").strip()
    scope_spec = _loop_spec(loop, "scope")
    scope_default = str(scope_spec.get("role") or decision_default).strip()

    def add(step: dict) -> str:
        sid = str(step.get("id") or "").strip()
        if not sid:
            raise ConflictError("generated workflow step missing id")
        if sid in seen:
            raise ConflictError(f"duplicate workflow step id: {sid}")
        if weight == "strict" and str(step.get("kind") or "task") == "task":
            step.setdefault("evidence_required", True)
        seen.add(sid)
        steps.append(step)
        return sid

    def check_role(role: str, slice_id: str, phase: str) -> str:
        role = str(role or "").strip()
        if not role:
            raise ConflictError(f"slice {slice_id}: {phase} role is required")
        if roles_service.is_onboarding(conn, role):
            raise ConflictError(
                f"slice {slice_id}: onboarding assistant cannot execute workflow steps")
        return role

    def phase_hint(spec: dict | None) -> int:
        # 只认 Cindy 的 loop 模板；运行期切片计划不得覆盖提示编排。
        return _hint_flag((spec or {}).get("subagent_hint"), "workflow loop phase")

    declared_ids = set(known_slice_ids or ())
    declared_ids.update(str(s.get("id") or "").strip()
                        for s in slices if isinstance(s, dict))
    for raw_slice in slices:
        if not isinstance(raw_slice, dict):
            raise ConflictError("each slice must be an object")
        slice_id = str(raw_slice.get("id") or "").strip()
        if not SLICE_ID_RE.match(slice_id):
            raise ConflictError(
                f"invalid slice id {slice_id!r}: use letters/digits/_/-, max 64 chars")
        title = str(raw_slice.get("title") or slice_id).strip()
        slice_acceptance = _merge_unique(raw_slice.get("acceptance"))
        slice_entry = _entry_list(raw_slice.get("entry"), where=f"slice {slice_id}")
        # enabling 切片：在 plan 审批时显式声明，必须写明它支撑的下游切片，
        # 并由检查保证「现有测试保持通过」。运行时不得追加（修订层会拒绝）。
        enabling = bool(raw_slice.get("enabling"))
        if enabling:
            enables = [str(x).strip() for x in _as_list(raw_slice.get("enables"))
                       if str(x).strip()]
            missing = [x for x in enables if x == slice_id or x not in declared_ids]
            if not enables:
                raise ConflictError(
                    f"enabling slice {slice_id}: `enables` must declare the "
                    "downstream slices it supports")
            if missing:
                raise ConflictError(
                    f"enabling slice {slice_id}: declared downstream slices do not "
                    f"exist in this plan: {', '.join(missing)}")
            slice_acceptance = _merge_unique(slice_acceptance, ["现有测试保持通过"])
        context = _slice_context(raw_slice)

        # 角色分配是 Cindy（planner）在 loop 模板中的专属职责；运行期切片计划
        # 只能决定「这一片做什么、多少轮」，不能重新分配角色或 loop 阶段。
        overrides = [
            key for key in (
                "role", "execute_role", "verify_role", "fix_role", "verify2_role",
                "decision_role", "lead_role", "reviewer",
            ) if key in raw_slice
        ]
        if overrides:
            raise ConflictError(
                f"slice {slice_id}: role fields are not allowed in a runtime slice plan "
                f"({', '.join(overrides)}); roles are fixed by Cindy's loop template. "
                "If the loop structure must change, mention Cindy to revise the workflow.")
        if "subagent_hint" in raw_slice:
            raise ConflictError(
                f"slice {slice_id}: subagent_hint is controlled by Cindy's loop template; "
                "runtime slice plans must not set it.")
        execute_role = check_role(execute_default, slice_id, "execute")
        verify_role = check_role(verify_default, slice_id, "verify")
        fix_role = check_role(fix_default or execute_role, slice_id, "fix")
        verify2_role = check_role(verify2_default or verify_role, slice_id, "verify2")
        decision_role = check_role(decision_default, slice_id, "decide")
        lead_role = check_role(scope_default or decision_role, slice_id, "scope")
        if execute_role == verify_role:
            raise ConflictError(
                f"slice {slice_id}: verify role must differ from execute role")
        if fix_role == verify_role:
            raise ConflictError(
                f"slice {slice_id}: fix role must differ from verify role")
        if verify2_role in (execute_role, fix_role):
            raise ConflictError(
                f"slice {slice_id}: verify2 role must differ from execute/fix roles")
        if decision_role in (execute_role, fix_role):
            raise ConflictError(
                f"slice {slice_id}: decision role must differ from execute/fix roles")

        first_dep = previous_decide or plan_step_id
        external_deps = [
            str(x) for x in (raw_slice.get("external_deps") or [])]
        external_added = False
        cursor = first_dep
        if scope_spec:
            scope_id = add({
                "id": f"{plan_step_id}.{slice_id}.scope",
                "title": f"{title} · {scope_spec.get('title') or '切片范围确认'}",
                "role": lead_role,
                "depends_on": _merge_unique([first_dep, *external_deps]),
                "instructions": _join_instructions(scope_spec, context),
                "acceptance": _merge_unique(scope_spec.get("acceptance")),
                "entry": _merge_unique(
                    _entry_list(scope_spec.get("entry"),
                                where=f"slice {slice_id}.scope"),
                    slice_entry),
                "source_step_id": plan_step_id,
                "slice_key": slice_id,
                "subagent_hint": phase_hint(scope_spec),
            })
            external_added = True
            cursor = scope_id

        execute_specs = raw_slice.get("execute_steps")
        if isinstance(execute_specs, dict):
            execute_specs = [execute_specs]
        if not isinstance(execute_specs, list) or not execute_specs:
            execute_specs = [{}]
        execute_ids: list[str] = []
        previous_execute = cursor
        for offset, raw_execute in enumerate(execute_specs):
            if not isinstance(raw_execute, dict):
                raw_execute = {"instructions": str(raw_execute)}
            if "subagent_hint" in raw_execute:
                raise ConflictError(
                    f"slice {slice_id}: execute step "
                    f"{raw_execute.get('id') or offset + 1} must not set subagent_hint; "
                    "it is controlled by Cindy's loop template.")
            slug = str(raw_execute.get("id") or (
                "execute" if offset == 0 else f"execute{offset + 1}")).strip()
            if slug in LOOP_RESERVED_IDS or not SLICE_ID_RE.match(slug):
                raise ConflictError(
                    f"slice {slice_id}: invalid execute step id {slug!r} "
                    f"(reserved: {sorted(LOOP_RESERVED_IDS)})")
            execute_id = f"{plan_step_id}.{slice_id}.{slug}"
            deps = raw_execute.get("depends_on")
            if deps is None:
                deps = [cursor] if raw_execute.get("parallel") else [previous_execute]
            else:
                deps = [
                    str(d) if str(d).startswith(plan_step_id + ".") or str(d) == plan_step_id
                    else f"{plan_step_id}.{slice_id}.{d}"
                    for d in _as_list(deps)
                ]
            if offset == 0 and external_deps and not external_added:
                deps = _merge_unique([*deps, *external_deps])
            execute_spec = _loop_spec(loop, "execute")
            execute_acceptance = _merge_unique(
                slice_acceptance, raw_execute.get("acceptance"),
                execute_spec.get("acceptance"))
            if not execute_acceptance:
                execute_acceptance = ["按切片范围完成产出，并在提交摘要中附证据与遗留问题"]
            if raw_execute.get("role"):
                raise ConflictError(
                    f"slice {slice_id}: execute step {slug} must not specify a role; "
                    "Cindy's loop.execute.role applies to all execute steps.")
            ex_role = execute_role
            add({
                "id": execute_id,
                "title": f"{title} · {raw_execute.get('title') or execute_spec.get('title') or '执行'}",
                "role": ex_role,
                "depends_on": _as_list(deps),
                "instructions": _join_instructions(
                    execute_spec, context, str(raw_execute.get("instructions") or "")),
                "acceptance": execute_acceptance,
                "entry": _merge_unique(
                    _entry_list(execute_spec.get("entry"),
                                where=f"slice {slice_id}.execute"),
                    _entry_list(raw_execute.get("entry"),
                                where=f"slice {slice_id}.execute"),
                    slice_entry if (not scope_spec and offset == 0) else []),
                "contract": str(raw_execute.get("contract") or raw_slice.get("contract")
                                or execute_spec.get("contract") or "") or None,
                "source_step_id": plan_step_id,
                "slice_key": slice_id,
                "subagent_hint": phase_hint(execute_spec),
            })
            execute_ids.append(execute_id)
            previous_execute = execute_id

        verify_spec = _loop_spec(loop, "verify")
        verify_id = add({
            "id": f"{plan_step_id}.{slice_id}.verify",
            "title": f"{title} · {verify_spec.get('title') or '独立验证'}",
            "role": verify_role,
            "depends_on": execute_ids,
            "instructions": _join_instructions(verify_spec, context),
            "acceptance": _merge_unique(
                verify_spec.get("acceptance"),
                [f"本切片「{title}」验收标准已逐条核对并给出结论"]),
            "entry": _entry_list(
                verify_spec.get("entry"), where=f"slice {slice_id}.verify"),
            "contract": str(verify_spec.get("contract") or "") or None,
            "source_step_id": plan_step_id,
            "slice_key": slice_id,
            "subagent_hint": phase_hint(verify_spec),
        })

        fix_id = None
        verify2_id = None
        if weight != "light":
            fix_spec = _loop_spec(loop, "fix")
            fix_id = add({
                "id": f"{plan_step_id}.{slice_id}.fix",
                "title": f"{title} · {fix_spec.get('title') or '修复与补证'}",
                "role": fix_role,
                "depends_on": [verify_id],
                "instructions": _join_instructions(fix_spec, context),
                "acceptance": _merge_unique(
                    fix_spec.get("acceptance"),
                    ["验证提出的问题逐条有处置结论（修复/补证/误报）"]),
                "entry": _entry_list(
                    fix_spec.get("entry"), where=f"slice {slice_id}.fix"),
                "contract": str(fix_spec.get("contract") or "") or None,
                "source_step_id": plan_step_id,
                "slice_key": slice_id,
                "subagent_hint": phase_hint(fix_spec),
            })

            verify2_spec = _loop_spec(loop, "verify2")
            verify2_id = add({
                "id": f"{plan_step_id}.{slice_id}.verify2",
                "title": f"{title} · {verify2_spec.get('title') or '复验'}",
                "role": verify2_role,
                "depends_on": [fix_id],
                "instructions": _join_instructions(verify2_spec, context),
                "acceptance": _merge_unique(
                    verify2_spec.get("acceptance"),
                    ["原验证问题逐条确认关闭或仍存在，并附证据"]),
                "entry": _entry_list(
                    verify2_spec.get("entry"), where=f"slice {slice_id}.verify2"),
                "contract": str(verify2_spec.get("contract") or "") or None,
                "source_step_id": plan_step_id,
                "slice_key": slice_id,
                "subagent_hint": phase_hint(verify2_spec),
            })

        decide_spec = _loop_spec(loop, "decide")
        try:
            max_rework = int(decide_spec.get("max_rework", 2))
        except (TypeError, ValueError):
            raise ConflictError(f"slice {slice_id}: invalid decide.max_rework")
        if max_rework < 0:
            raise ConflictError(f"slice {slice_id}: decide.max_rework must be >= 0")
        decide_acceptance = _merge_unique(slice_acceptance, decide_spec.get("acceptance"))
        if not decide_acceptance:
            decide_acceptance = [
                f"逐条核对本切片「{title}」的验收标准并给出结论",
                "通过时写明放行依据与剩余风险；打回时列出可执行的返工要求",
                "决策结论已写入任务会话，下一片据此决定是否开工",
            ]
        decide_id = add({
            "id": f"{plan_step_id}.{slice_id}.decide",
            "kind": "decision",
            "title": f"{title} · {decide_spec.get('title') or '切片决策'}",
            "role": decision_role,
            "stage": _decide_stage(decision_role, verify_role, verify2_role),
            "depends_on": [verify2_id or verify_id],
            "on_reject": ([fix_id, verify2_id] if verify2_id else
                          [*execute_ids, verify_id]),
            "max_rework": max_rework,
            "instructions": _join_instructions(decide_spec, context),
            "acceptance": decide_acceptance,
            "entry": _entry_list(
                decide_spec.get("entry"), where=f"slice {slice_id}.decide"),
            "source_step_id": plan_step_id,
            "slice_key": slice_id,
            "subagent_hint": phase_hint(decide_spec),
        })
        previous_decide = decide_id

    return steps


def _validate_generated_deps(generated: list[dict], known_ids: set[str]) -> None:
    """生成步骤的依赖必须存在且无环；防止角色写错 execute_steps.depends_on 后永久卡住。"""
    generated_ids = {g["id"] for g in generated}
    all_ids = set(known_ids) | generated_ids
    for step in generated:
        for dep in step.get("depends_on") or []:
            if str(dep) not in all_ids:
                raise ConflictError(
                    f"generated step {step['id']}: unknown dependency {dep}")
    state: dict[str, int] = {}
    by_id = {g["id"]: g for g in generated}

    def visit(sid: str, stack: list[str]) -> None:
        if state.get(sid) == 1:
            raise ConflictError("generated workflow dependency cycle: "
                                + " -> ".join(stack + [sid]))
        if state.get(sid) == 2:
            return
        state[sid] = 1
        for dep in (by_id.get(sid) or {}).get("depends_on") or []:
            if str(dep) in generated_ids:
                visit(str(dep), stack + [sid])
        state[sid] = 2

    for sid in generated_ids:
        visit(sid, [])


# ---- plan gate：Brief 覆盖矩阵与评审包 ------------------------------------

_PATHISH_RE = re.compile(r"[/*\\]")


def _acceptance_text(item) -> str:
    if isinstance(item, dict):
        return str(item.get("criterion") or item.get("text") or "").strip()
    return str(item or "").strip()


def _acceptance_kind(item) -> str:
    if isinstance(item, dict):
        return str(item.get("kind") or item.get("type") or "").strip().lower()
    return ""


def _norm_text(text) -> str:
    return " ".join(str(text or "").split()).strip().lower()


def _slice_acceptance_texts(raw_slice: dict) -> list[str]:
    items = list(_as_list(raw_slice.get("acceptance")))
    for execute in _as_list(raw_slice.get("execute_steps")):
        if isinstance(execute, dict):
            items.extend(_as_list(execute.get("acceptance")))
    return [text for text in (_acceptance_text(x) for x in items) if text]


def _slice_brief_refs(raw_slice: dict) -> list[str]:
    for key in ("brief_refs", "covers", "addresses", "verifies", "coverage"):
        if raw_slice.get(key) is not None:
            return [str(x).strip() for x in _as_list(raw_slice.get(key))
                    if str(x).strip()]
    return []


def _deferred_reason(entry: dict) -> tuple[str, str]:
    """返回 (brief 验收引用, deferred 理由)。"""
    ref = ""
    for key in ("acceptance", "criterion", "item", "ref", "text"):
        if entry.get(key) is not None:
            ref = str(entry.get(key)).strip()
            break
    return ref, str(entry.get("reason") or entry.get("rationale") or "").strip()


def _looks_like_path(text) -> bool:
    return bool(_PATHISH_RE.search(str(text)))


def _exit_criteria_nodes(tree: dict) -> list[dict]:
    """收集 workflow 定义里能承接简报验收的出口准则节点。

    只收真正执行并判定产出的节点：静态 task/decision 步骤、step-level loop 的
    body 步骤（递归嵌套）、顶层 loop 模板各阶段。`plan_slices` 步骤只产出切片
    计划，本身不算任务验收（其切片继承 loop 模板的出口准则）。
    """
    nodes: list[dict] = []

    def walk(step) -> None:
        if not isinstance(step, dict):
            return
        loop = step.get("loop")
        if isinstance(loop, dict):
            for body_step in _as_list(loop.get("body")):
                walk(body_step)
            return
        if str(step.get("kind") or "task") == "plan_slices":
            return
        nodes.append(step)

    for step in _as_list(tree.get("steps") or tree.get("children")):
        walk(step)
    loop = tree.get("loop")
    if isinstance(loop, dict):
        for phase in LOOP_HINT_PHASES:
            spec = loop.get(phase)
            if isinstance(spec, dict):
                nodes.append(spec)
    return nodes


def _definition_deferred(tree: dict) -> list[dict]:
    """草案根级的 deferred 声明：[{ref, reason}]。"""
    out: list[dict] = []
    for entry in _as_list(tree.get("deferred")):
        if not isinstance(entry, dict):
            continue
        ref, reason = _deferred_reason(entry)
        out.append({"ref": ref, "reason": reason})
    return out


def _refs_cover_brief(node: dict, text: str, index: int) -> bool:
    """`brief_refs` 覆盖判定：序号优先，其次原文（忽略空白/大小写）。"""
    refs = _slice_brief_refs(node)
    if str(index) in refs:
        return True
    if text in refs:
        return True
    normalized = _norm_text(text)
    return any(_norm_text(ref) == normalized for ref in refs)


def _node_covers(node: dict, text: str, index: int) -> bool:
    if _refs_cover_brief(node, text, index):
        return True
    normalized = _norm_text(text)
    for raw in _as_list(node.get("acceptance")):
        accepted = _acceptance_text(raw)
        if accepted and (accepted == text or _norm_text(accepted) == normalized):
            return True
    return False


def enforce_brief_coverage(conn: sqlite3.Connection, task_id: str, tree: dict) -> None:
    """已确认简报的验收必须在 Cindy 的 workflow 层被覆盖或显式延期。

    覆盖来源是静态步骤 / step-level loop body / 顶层 loop 阶段声明的出口准则
    （acceptance，或 brief_refs 中的序号/原文）。运行期切片继承这些准则，因此
    不需要切片回头引用简报。未覆盖项须在草案根级 `deferred` 写明理由。
    """
    from . import clarification as clarification_service

    brief = clarification_service.confirmed_brief(conn, task_id)
    if not brief:
        return
    if tree.get("brief_coverage_acknowledged") is True:
        # human 在模板直接套用/草案中明确知会覆盖缺口；草案创建层拒绝 agent
        # 自带该标记（见 board.create_draft），所以这里只信任 human 路径。
        return
    items: list[tuple[int, str]] = []
    for index, raw in enumerate(_as_list(brief.get("acceptance"))):
        text = _acceptance_text(raw)
        if text:
            items.append((index + 1, text))
    if not items:
        return
    nodes = _exit_criteria_nodes(tree)
    deferred = _definition_deferred(tree)
    uncovered: list[str] = []
    for index, text in items:
        if any(_node_covers(node, text, index) for node in nodes):
            continue
        normalized = _norm_text(text)
        match = next((entry for entry in deferred
                      if entry["ref"] in (text, str(index))
                      or _norm_text(entry["ref"]) == normalized), None)
        if match is not None:
            if not match["reason"]:
                raise ConflictError(
                    f"brief coverage: acceptance #{index} «{text}» is deferred "
                    "without a reason; state why it is out of scope")
            continue
        uncovered.append(f"#{index} {text}")
    if uncovered:
        raise ConflictError(
            "brief coverage: confirmed brief acceptance is not covered by any step or "
            "loop phase exit criteria: " + "; ".join(uncovered)
            + ". Map each item into a step/phase `acceptance` (verbatim, or by index "
              "in `brief_refs`), or declare root-level `deferred` with a reason. "
              "Runtime slices inherit their phase's exit criteria; do not push brief "
              "references into the slice plan.")


def _path_prefix(pattern: str) -> str:
    text = str(pattern).strip().rstrip("/")
    for token in ("/**", "/*", "*"):
        if text.endswith(token):
            text = text[: -len(token)]
    return text.rstrip("/")


def _paths_overlap(left: str, right: str) -> bool:
    """粗略判断两个 glob 路径是否可能覆盖同一路径。"""
    if str(left).strip() == str(right).strip():
        return True
    a, b = _path_prefix(left), _path_prefix(right)
    if not a or not b:
        return False
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def build_plan_review(conn: sqlite3.Connection, wf: dict, plan: dict) -> dict:
    """生成 plan 审批评审数据：切片表、Brief 覆盖矩阵、manual 预估、enabling 标记。

    只在 plan 人工门（gate=1）时用于阻断批准；未覆盖的 Brief 验收必须被显式
    deferred 并写明理由，non-goals 与切片 out-of-scope / scope_paths 交叉校验。
    """
    from . import clarification as clarification_service

    slices = [s for s in _as_list(plan.get("slices")) if isinstance(s, dict)]
    brief = clarification_service.confirmed_brief(conn, wf.get("task_id"))
    acceptance_items: list[dict] = []
    non_goals: list[str] = []
    if brief:
        for index, raw in enumerate(_as_list(brief.get("acceptance"))):
            text = _acceptance_text(raw)
            if text:
                acceptance_items.append({"index": index + 1, "text": text})
        non_goals = [str(x).strip() for x in _as_list(brief.get("non_goals"))
                     if str(x).strip()]

    deferred_entries = [d for d in _as_list(plan.get("deferred"))
                        if isinstance(d, dict)]
    # 兼容按切片声明延期理由的写法。
    for raw_slice in slices:
        deferred_entries.extend(
            d for d in _as_list(raw_slice.get("deferred")) if isinstance(d, dict))
    # 草案根级 deferred 同样有效：plan gate 不能把已在 workflow 层延期的简报验收
    # 重新判成未覆盖。
    deferred_entries.extend(_definition_deferred(wf.get("definition") or {}))
    coverage: list[dict] = []
    # 已确认简报的覆盖可以由 Cindy 的工作流层（静态步骤/loop 阶段）承接；
    # 运行期切片继承这些出口准则，因此不应强迫切片逐条回引简报。
    workflow_nodes = _exit_criteria_nodes(wf.get("definition") or {})
    acknowledged = bool(
        (wf.get("definition") or {}).get("brief_coverage_acknowledged"))
    for item in acceptance_items:
        text = item["text"]
        normalized = _norm_text(text)
        covering: list[str] = []
        for raw_slice in slices:
            accepted = _slice_acceptance_texts(raw_slice)
            if (_refs_cover_brief(raw_slice, text, item["index"])
                    or text in accepted
                    or normalized in {_norm_text(x) for x in accepted}):
                covering.append(str(raw_slice.get("id") or ""))
        workflow_covered = any(
            _node_covers(node, text, item["index"]) for node in workflow_nodes)
        deferred_reason = None
        deferred_valid = False
        for entry in deferred_entries:
            ref, reason = _deferred_reason(entry)
            if ref in (text, str(item["index"])) or _norm_text(ref) == normalized:
                deferred_reason = reason
                deferred_valid = bool(reason)
                break
        if covering:
            status = "covered"
            source = "slices"
        elif workflow_covered:
            status = "covered"
            source = "workflow"
        elif deferred_valid:
            status = "deferred"
            source = "deferred"
        elif acknowledged:
            status = "deferred"
            source = "acknowledged"
            deferred_reason = (
                "human acknowledged the uncovered brief acceptance when applying "
                "the template")
        else:
            status = "uncovered"
            source = None
        coverage.append({
            "acceptance": text,
            "index": item["index"],
            "status": status,
            "source": source,
            "slices": covering,
            "deferred_reason": deferred_reason,
        })

    non_goal_conflicts: list[dict] = []
    for non_goal in non_goals:
        if not _looks_like_path(non_goal):
            continue
        for raw_slice in slices:
            sid = str(raw_slice.get("id") or "")
            acknowledged = {_norm_text(x)
                            for x in _as_list(raw_slice.get("out_of_scope"))}
            if _norm_text(non_goal) in acknowledged:
                continue
            paths = [str(x) for x in _as_list(raw_slice.get("scope_paths"))]
            hits = [p for p in paths if _paths_overlap(non_goal, p)]
            if hits:
                non_goal_conflicts.append({
                    "non_goal": non_goal, "slice_id": sid, "scope_paths": hits})

    manual = total = 0
    table: list[dict] = []
    enabling: list[dict] = []
    for raw_slice in slices:
        items = list(_as_list(raw_slice.get("acceptance")))
        for execute in _as_list(raw_slice.get("execute_steps")):
            if isinstance(execute, dict):
                items.extend(_as_list(execute.get("acceptance")))
        texts = [t for t in (_acceptance_text(x) for x in items) if t]
        total += len(texts)
        manual += sum(1 for x in items if _acceptance_kind(x) == "manual")
        sid = str(raw_slice.get("id") or "")
        enables = [str(x) for x in _as_list(raw_slice.get("enables"))]
        is_enabling = bool(raw_slice.get("enabling"))
        table.append({
            "id": sid,
            "title": str(raw_slice.get("title") or sid),
            "scope_paths": [str(x) for x in _as_list(raw_slice.get("scope_paths"))],
            "out_of_scope": [str(x) for x in _as_list(raw_slice.get("out_of_scope"))],
            "acceptance": texts,
            "brief_refs": _slice_brief_refs(raw_slice),
            "enabling": is_enabling,
            "enables": enables,
            "execute_steps": len(_as_list(raw_slice.get("execute_steps"))),
        })
        if is_enabling:
            enabling.append({
                "slice_id": sid,
                "title": str(raw_slice.get("title") or sid),
                "enables": enables,
                "scope_paths": [str(x) for x in _as_list(raw_slice.get("scope_paths"))],
                "checks": ["existing_tests_green", "downstream_exists"],
            })

    ratio = (manual / total) if total else 0.0
    blocking: list[str] = []
    for entry in coverage:
        if entry["status"] == "uncovered":
            blocking.append(
                f"brief_acceptance_uncovered: {entry['acceptance']}")
    for conflict in non_goal_conflicts:
        blocking.append(
            f"non_goal_conflict: {conflict['non_goal']} "
            f"vs slice {conflict['slice_id']}")
    return {
        "brief": {
            "present": bool(brief),
            "acceptance_count": len(acceptance_items),
            "non_goals": non_goals,
        },
        "slices": table,
        "slice_table": table,
        "coverage": coverage,
        "coverage_matrix": coverage,
        "manual_estimate": {
            "total": total,
            "manual": manual,
            "ratio": round(ratio, 4),
            "threshold": 0.3,
            "exceeds_threshold": ratio > 0.3,
        },
        "enabling": enabling,
        "enabling_slices": enabling,
        "non_goal_conflicts": non_goal_conflicts,
        "blocking": blocking,
    }


def build_cycle_plan_review(conn: sqlite3.Connection, wf: dict,
                            cycles: list[dict]) -> dict:
    """新模型 plan gate：把运行时 cycles 映射为评审表。

    cycles 没有 scope_paths/execute_steps；以 key/title/acceptance 生成评审行，
    复用 Brief 覆盖与 blocking 计算。人工批准后由消费者 loop 展开。
    """
    pseudo_slices = [
        {
            "id": str(cycle.get("key") or ""),
            "title": str(cycle.get("title") or cycle.get("key") or ""),
            "acceptance": list(cycle.get("acceptance") or []),
        }
        for cycle in cycles if isinstance(cycle, dict)
    ]
    review = build_plan_review(conn, wf, {"slices": pseudo_slices})
    review["cycles"] = [dict(c) for c in cycles if isinstance(c, dict)]
    review["plan_kind"] = "cycles"
    return review


def _generated_steps_for_plan(conn: sqlite3.Connection, wf: dict, step_id: str,
                              plan: dict) -> list[dict]:
    loop = (wf.get("definition") or {}).get("loop")
    if not isinstance(loop, dict):
        raise ConflictError("workflow has no loop template")
    existing = {s["step_id"] for s in wf["steps"]}
    generated = _dynamic_slice_steps(
        conn, step_id, loop, plan["slices"], existing,
        weight=str(wf.get("weight") or "standard"))
    _validate_generated_deps(generated, existing)
    return generated


def _insert_generated_steps(conn: sqlite3.Connection, wid: str, step_id: str,
                            generated: list[dict], now: str) -> str | None:
    """落库生成的切片步骤，并把依赖 plan 步骤的下游静态步骤改挂到最后一片 decide。"""
    last_decide = None
    for raw_step in generated:
        conn.execute(
            "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
            "instructions, depends_on_json, acceptance_json, gate, reviewer, contract, "
            "kind, on_reject_json, max_rework, rework_count, source_step_id, slice_key, "
            "stage, evidence_required, subagent_hint, status, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (wid, raw_step["id"], raw_step.get("title") or raw_step["id"],
             raw_step.get("role") or "",
             _apply_entry(raw_step.get("instructions") or "", raw_step.get("entry")),
             jdumps(raw_step.get("depends_on") or []),
             jdumps(raw_step.get("acceptance") or []),
             1 if raw_step.get("gate") else 0,
             raw_step.get("reviewer"), raw_step.get("contract"),
             raw_step.get("kind") or "task",
             jdumps(raw_step.get("on_reject") or []),
             int(raw_step.get("max_rework") or 0), 0,
             raw_step.get("source_step_id"), raw_step.get("slice_key"),
             raw_step.get("stage"),
             1 if raw_step.get("evidence_required") else 0,
             1 if raw_step.get("subagent_hint") else 0,
             "pending", now),
        )
        if str(raw_step.get("kind") or "task") == "decision":
            last_decide = raw_step["id"]

    # 依赖 plan 步骤的静态下游步骤：改挂到最后一片 decide；没有切片则解除依赖。
    for row in conn.execute(
        "SELECT step_id, depends_on_json FROM workflow_steps WHERE workflow_id=? "
        "AND COALESCE(source_step_id,'')='' AND step_id<>? "
        "AND COALESCE(kind,'task')<>'external'",
        (wid, step_id),
    ).fetchall():
        deps = jloads(row["depends_on_json"], [])
        if step_id not in deps:
            continue
        if last_decide:
            new_deps = [last_decide if str(d) == step_id else d for d in deps]
        else:
            new_deps = [d for d in deps if str(d) != step_id]
        conn.execute(
            "UPDATE workflow_steps SET depends_on_json=?, updated_at=? "
            "WHERE workflow_id=? AND step_id=?",
            (jdumps(new_deps), now, wid, row["step_id"]))
    return last_decide


def _complete_plan_run(conn: sqlite3.Connection, wf: dict, step: dict,
                       step_id: str, now: str) -> None:
    if not step["run_id"]:
        return
    run_row = conn.execute(
        "SELECT status FROM runs WHERE id=?", (step["run_id"],)).fetchone()
    # CAS：只允许活跃 run 完成；并发终态（失败/放弃）不被覆盖。
    cur = conn.execute(
        "UPDATE runs SET status='completed', ended_at=? WHERE id=? AND status IN "
        f"({run_status.sql_list(run_status.ACTIVE_RUN_STATUSES)})",
        (now, step["run_id"]))
    if cur.rowcount != 1:
        return
    ledger.emit(
        conn, "run.status_changed", task_id=wf["task_id"], workflow_id=wf["id"],
        execution_no=wf.get("execution_no"), step_id=step_id,
        run_id=step["run_id"], actor_type="role", actor=step["role_slug"],
        payload={"status": "completed",
                 "prev": run_row["status"] if run_row else None},
        mirror_activity=True, activity_kind="run",
        activity_role=step["role_slug"],
    )


def expand_approved_plan(conn: sqlite3.Connection, wf: dict, step: dict,
                         now: str) -> str | None:
    """人工批准 plan 门后展开切片；调用方负责事务与步骤状态。"""
    step_id = step["step_id"]
    plan = jloads(step.get("plan_json") or "{}", {})
    cycles = plan.get("cycles")
    if isinstance(cycles, list):
        fresh = get_workflow(conn, wf["id"])
        if fresh is None:
            raise LookupError(wf["id"])
        _expand_runtime_consumer_loops(conn, fresh, step_id, cycles, now)
        conn.execute(
            "UPDATE workflow_steps SET summary=?, updated_at=? "
            "WHERE workflow_id=? AND step_id=?",
            (f"盘点产出 {len(cycles)} 个 cycles", now, wf["id"], step_id))
        return None
    slices = plan.get("slices")
    if not isinstance(slices, list):
        raise ConflictError("approved plan has no `slices` list")
    existing = conn.execute(
        "SELECT 1 FROM workflow_steps WHERE workflow_id=? AND source_step_id=? LIMIT 1",
        (wf["id"], step_id)).fetchone()
    if existing is not None:
        return None  # 幂等：已展开
    fresh = get_workflow(conn, wf["id"])
    if fresh is None:
        raise LookupError(wf["id"])
    generated = _generated_steps_for_plan(conn, fresh, step_id, plan)
    last_decide = _insert_generated_steps(conn, wf["id"], step_id, generated, now)
    titles = "、".join(str(s.get("title") or s.get("id")) for s in slices[:8])
    summary = f"切片计划：{len(slices)} 片"
    if titles:
        summary += f"（{titles}{'…' if len(slices) > 8 else ''}）"
    conn.execute(
        "UPDATE workflow_steps SET summary=?, updated_at=? "
        "WHERE workflow_id=? AND step_id=?",
        (summary, now, wf["id"], step_id))
    return last_decide


def _validate_slice_plan_payload(plan: dict) -> list:
    """legacy 模式（plan_slices + 顶层 loop）的 slices 载荷校验。"""
    slices = plan.get("slices")
    if not isinstance(slices, list):
        raise ConflictError("slice plan must contain a `slices` list")
    if len(slices) > 100:
        raise ConflictError("too many slices (max 100)")
    if not slices:
        # 空切片计划必须显式说明「确实不需要切片」，否则容易把空计划误当成完成。
        no_slices_reason = str(
            plan.get("no_slices_reason") or plan.get("rationale") or "").strip()
        if not no_slices_reason:
            raise ConflictError(
                "slice plan must contain at least one slice; if this task "
                "genuinely needs no slices, set `no_slices_reason` to explain why")
    for raw in slices:
        if isinstance(raw, dict) and "external_deps" in raw:
            raise ConflictError(
                "external_deps is controlled by external_nodes; "
                "runtime slice plans must not set it")
    return slices


def _validate_runtime_cycles(conn: sqlite3.Connection, plan: dict, *,
                             task_id: str | None) -> tuple[list[dict], str | None]:
    """生产者契约：new 模式 plan_slices 提交的 cycles。

    返回归一化后的 cycles 与可选的 ``no_cycles_reason``。cycle 形状与 step-level
    loop 的 ``cycles`` 一致（key/title/delivers/acceptance/entry/blocked_by），
    后续消费者 loop 通过 ``cycles.from_step`` 读取本步骤 ``plan_json.cycles``。
    """
    raw = plan.get("cycles")
    if not isinstance(raw, list):
        raise ConflictError(
            "plan must contain a `cycles` list: this plan_slices step has no "
            "top-level loop template, so it produces runtime cycles consumed by "
            "a step-level loop via `cycles.from_step`")
    if len(raw) > LOOP_V2_MAX_CYCLES:
        raise ConflictError(
            f"too many cycles ({len(raw)}); schema_version>=2 allows at most "
            f"{LOOP_V2_MAX_CYCLES}. Split the work into more focused loops.")
    if not raw:
        reason = str(plan.get("no_cycles_reason")
                     or plan.get("no_slices_reason") or "").strip()
        if not reason:
            raise ConflictError(
                "plan must contain at least one cycle; if there is genuinely "
                "nothing to plan, set `no_cycles_reason` to explain why")
        return [], reason
    cycles = _loop_cycle_specs(
        conn, {"cycles": raw}, task_id=task_id, strict=True,
        where="plan.cycles")
    return cycles, None


def _insert_runtime_loop_rows(conn: sqlite3.Connection, wid: str,
                              rows: list[dict], now: str) -> None:
    """把运行时展开出的 loop 行（slice + 嵌套 header）写入 workflow_steps。

    列口径与创建期 loop 展开一致，保证读模型/调度器看到相同的 slice_kind、
    cycle_key、cycle_spec_json 等字段。
    """
    for raw in rows:
        sid = str(raw.get("id") or "").strip()
        if not sid:
            raise ConflictError("runtime loop expansion produced a step without id")
        conn.execute(
            "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
            "instructions, depends_on_json, acceptance_json, gate, reviewer, contract, "
            "kind, on_reject_json, max_rework, rework_count, decision_authority, "
            "risk_level, reversible, escalate_json, decision_question, "
            "decision_options_json, evidence_required, scope_paths_json, "
            "subagent_hint, artifact_json, slice_key, stage, source_step_id, "
            "cycle_key, slice_kind, body_step_id, loop_id, loop_header_id, "
            "parent_slice_id, slice_index, cycle_spec_json, status, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (wid, sid, str(raw.get("title") or sid),
             str(raw.get("role") or ""),
             _apply_entry(str(raw.get("instructions") or ""), raw.get("entry")),
             jdumps(raw.get("depends_on") or []),
             jdumps(raw.get("acceptance") or []),
             1 if raw.get("gate") else 0,
             raw.get("reviewer") or None,
             str(raw.get("contract") or "") or None,
             str(raw.get("kind") or "task"),
             jdumps(raw.get("on_reject") or []),
             int(raw.get("max_rework") or 0), 0,
             "", "normal", 1, "[]", None, "[]",
             1 if raw.get("evidence_required") else 0,
             "[]", 0, jdumps(raw.get("artifact") or {}),
             raw.get("slice_key"), raw.get("stage"), raw.get("source_step_id"),
             raw.get("cycle_key") or raw.get("slice_key"),
             str(raw.get("slice_kind") or "loop_body"),
             raw.get("body_step_id"), raw.get("loop_id"), raw.get("loop_header_id"),
             raw.get("parent_slice_id"), raw.get("slice_index"),
             jdumps(raw.get("cycle_spec") or {}), "pending", now),
        )


def _expand_runtime_consumer_loops(conn: sqlite3.Connection, wf: dict,
                                   producer_step_id: str, cycles: list[dict],
                                   now: str) -> None:
    """生产者的 cycles 就绪后，展开引用它的 step-level loop（T22）。

    - 空盘点不能喂给消费者 loop：显式拒绝，回滚生产者 plan。
    - 超过 50 cycles 或工作流展开后 slice 总数超过 200 时拒绝。
    - 展开按消费者自己的 body/roles/kind 进行（默认 body 已在创建时补齐）。
    - 幂等：已有 loop_body 行则跳过。
    """
    definition = wf.get("definition") or {}
    steps = definition.get("steps") or definition.get("children") or []
    consumers = [
        step for step in steps
        if isinstance(step, dict)
        and _consumer_from_step(step.get("loop") or {}) == producer_step_id
    ]
    if not consumers:
        return
    if not cycles:
        loop_ids = ", ".join(
            str(step.get("id") or "?") for step in consumers)
        raise ConflictError(
            f"plan_slices step {producer_step_id} produced no cycles, so "
            f"consumer loop(s) {loop_ids} have nothing to expand; an empty "
            "inventory cannot feed a loop. Produce at least one cycle.")
    if len(cycles) > LOOP_V2_MAX_CYCLES:
        raise ConflictError(
            f"plan_slices step {producer_step_id} produced {len(cycles)} cycles; "
            f"consumer loops allow at most {LOOP_V2_MAX_CYCLES}. Split the work "
            "into more focused cycles or loops.")
    strict = _is_v2_definition(definition)
    header_by_id = {s["step_id"]: s for s in wf["steps"]}
    for step in consumers:
        loop = step.get("loop") or {}
        loop_id = str(step.get("id") or "").strip()
        if not loop_id:
            continue
        existing = conn.execute(
            "SELECT 1 FROM workflow_steps WHERE workflow_id=? AND loop_header_id=? "
            "AND slice_kind='loop_body' LIMIT 1", (wf["id"], loop_id)).fetchone()
        if existing is not None:
            continue
        header = header_by_id.get(loop_id) or {}
        external_deps = [
            str(dep) for dep in
            (header.get("depends_on") or step.get("depends_on") or [])]
        runtime_loop = {**loop, "cycles": cycles}
        expanded = _expand_loop_node(
            conn, {**step, "loop": runtime_loop}, loop_id=loop_id,
            parent_slice_id=None, external_deps=external_deps, depth=1,
            task_id=wf.get("task_id"), strict=strict)
        # 顶部 header 行创建时已存在，只插入它下面的 slice / 嵌套节点。
        new_rows = [row for row in expanded
                    if str(row.get("id") or "") != loop_id]
        existing_count = conn.execute(
            "SELECT COUNT(*) AS n FROM workflow_steps WHERE workflow_id=? "
            "AND slice_kind='loop_body'", (wf["id"],)).fetchone()["n"]
        added = sum(1 for row in new_rows
                    if str(row.get("slice_kind") or "") == "loop_body")
        total = existing_count + added
        if total > LOOP_V2_MAX_EXPANDED_SLICES:
            raise ConflictError(
                f"expanding consumer loop {loop_id!r} from plan_slices step "
                f"{producer_step_id} would produce {total} slices; "
                f"schema_version>=2 allows at most {LOOP_V2_MAX_EXPANDED_SLICES}. "
                "Split the task into smaller workflows or reduce cycles/body steps.")
        _insert_runtime_loop_rows(conn, wf["id"], new_rows, now)


def _apply_runtime_cycle_plan(conn: sqlite3.Connection, wf: dict, step: dict,
                              plan: dict, now: str) -> dict:
    """new 模式：校验并保存生产者 cycles，然后展开引用它的消费者 loop（T22）。"""
    step_id = step["step_id"]
    # 幂等：已保存过则直接返回，避免 CLI 重试覆盖。
    if step["status"] == "approved" and step.get("plan_json"):
        conn.commit()
        return get_workflow(conn, wf["id"])  # type: ignore[return-value]
    if step["status"] != "running":
        raise ConflictError(f"step {step_id} is {step['status']}, expected running")

    cycles, reason = _validate_runtime_cycles(
        conn, plan, task_id=wf.get("task_id"))
    stored: dict = {
        "schema_version": 2,
        "rationale": str(plan.get("rationale") or "").strip() or None,
        "cycles": cycles,
    }
    if reason:
        stored["no_cycles_reason"] = reason
    summary = f"盘点产出 {len(cycles)} 个 cycles"
    if not cycles:
        summary = "盘点产出 0 个 cycles（已说明原因）"
    if step.get("gate"):
        from . import reviews

        review = build_cycle_plan_review(conn, wf, cycles)
        conn.execute(
            "UPDATE workflow_steps SET status='submitted', summary=?, plan_json=?, "
            "submitted_at=?, updated_at=? WHERE workflow_id=? AND step_id=? "
            "AND status='running'",
            (summary + "（待人工批准）", jdumps(stored), now, now,
             wf["id"], step_id))
        updated = next(
            s for s in get_workflow(conn, wf["id"])["steps"]
            if s["step_id"] == step_id)
        reviews.ensure_packet(
            conn, wf, updated, created_by=step["role_slug"] or "system",
            commit=False, plan_review=review, force=True)
        _complete_plan_run(conn, wf, step, step_id, now)
        _step_activity(
            conn, wf["task_id"], step["role_slug"], step, "submitted",
            "盘点 cycles 已提交，等待人工批准后展开消费者 loop",
            extra={"cycle_keys": [c["key"] for c in cycles]})
        leases.release(conn, step.get("lease_id"), commit=False)
        conn.commit()
        return get_workflow(conn, wf["id"])  # type: ignore[return-value]

    conn.execute(
        "UPDATE workflow_steps SET status='approved', summary=?, plan_json=?, "
        "ended_at=?, updated_at=? WHERE workflow_id=? AND step_id=? "
        "AND status='running'",
        (summary, jdumps(stored), now, now, wf["id"], step_id))
    # 生产者 cycles 落库后立即展开消费者 loop；任何校验失败都回滚整次提交。
    _expand_runtime_consumer_loops(conn, wf, step_id, cycles, now)
    _complete_plan_run(conn, wf, step, step_id, now)
    _step_activity(
        conn, wf["task_id"], step["role_slug"], step, "planned", summary,
        extra={"cycle_keys": [c["key"] for c in cycles]})
    leases.release(conn, step.get("lease_id"), commit=False)
    conn.commit()
    _finalize_if_done(conn, wf["id"])
    return get_workflow(conn, wf["id"])  # type: ignore[return-value]


def apply_slice_plan(conn: sqlite3.Connection, wid: str, step_id: str,
                     role: str | None, plan: dict, run_id: str | None = None) -> dict:
    wf = get_workflow(conn, wid)
    task_id = wf["task_id"] if wf else None
    with workflow_lifecycle_lock(
            conn, task_id, required=True, wait_seconds=2.0):
        return _apply_slice_plan_locked(
            conn, wid, step_id, role, plan, run_id)


def _apply_slice_plan_locked(conn: sqlite3.Connection, wid: str, step_id: str,
                             role: str | None, plan: dict,
                             run_id: str | None = None) -> dict:
    """运行期角色提交切片计划：校验后按 loop 模板生成每片小闭环。

    切片由执行角色基于对项目的实际理解产出；Cindy 只定义工作流骨架与 loop 模板。
    生成后把依赖 plan 步骤的下游静态步骤改挂到最后一片 decide，保证「全部切片
    决策通过后才进入最终验收」。
    """
    if not isinstance(plan, dict):
        raise ConflictError("slice plan must be an object")
    now = now_iso()
    conn.execute("BEGIN IMMEDIATE")
    try:
        wf = get_workflow(conn, wid)
        if wf is None:
            raise LookupError(wid)
        step = next((s for s in wf["steps"] if s["step_id"] == step_id), None)
        if step is None:
            raise LookupError(step_id)
        _assert_current_run(step, run_id)
        _assert_delegations_done(conn, wf, step_id)
        if step["status"] == "running":
            leases.assert_step(conn, step, run_id)
        if step.get("kind") != "plan_slices":
            raise ConflictError(f"step {step_id} is not a plan_slices step")
        if role and role != "human" and role != step["role_slug"]:
            raise PermissionError(f"role {role} cannot plan step {step_id}")

        # 幂等：已经展开过则直接返回，避免 CLI 重试导致重复步骤。
        applied = conn.execute(
            "SELECT 1 FROM workflow_steps WHERE workflow_id=? AND source_step_id=? LIMIT 1",
            (wid, step_id)).fetchone()
        if applied:
            conn.commit()
            return get_workflow(conn, wid)  # type: ignore[return-value]
        # 门禁模式下计划已提交待人工批准：重复提交保持幂等，不重复建 packet。
        if step.get("gate") and step["status"] == "submitted" and step.get("plan_json"):
            conn.commit()
            return get_workflow(conn, wid)  # type: ignore[return-value]
        # workflow/修订草案待审时，禁止继续按旧 loop 展开切片；等待审批结果。
        pending = conn.execute(
            "SELECT 1 FROM board_drafts WHERE source_task=? "
            "AND kind IN ('workflow','workflow_revision') "
            "AND status='pending' LIMIT 1", (wf["task_id"],)).fetchone()
        if pending:
            raise ConflictError(
                "a workflow draft or revision is pending approval; wait for it before "
                "submitting the slice plan (loop roles are owned by the planner)")
        # 无顶层 loop = 新模型生产者：只保存运行时 cycles，消费者 loop 由 T22 展开。
        loop = (wf.get("definition") or {}).get("loop")
        if not isinstance(loop, dict):
            return _apply_runtime_cycle_plan(conn, wf, step, plan, now)
        if step["status"] != "running":
            raise ConflictError(f"step {step_id} is {step['status']}, expected running")
        slices = _validate_slice_plan_payload(plan)

        # 先校验切片结构并生成步骤（也验证 enabling 的声明的下游切片存在），
        # 但只有非门禁路径才立即落库；门禁路径要等人工批准。
        generated = _generated_steps_for_plan(conn, wf, step_id, plan)
        review = build_plan_review(conn, wf, plan)
        gated = bool(step.get("gate"))

        titles = "、".join(str(s.get("title") or s.get("id")) for s in slices[:8])
        summary = f"切片计划：{len(slices)} 片"
        if titles:
            summary += f"（{titles}{'…' if len(slices) > 8 else ''}）"

        if gated:
            # 未批准不产生任何可执行步骤：只保存 plan_json 与评审包。
            conn.execute(
                "UPDATE workflow_steps SET status='submitted', summary=?, plan_json=?, "
                "submitted_at=?, updated_at=? WHERE workflow_id=? AND step_id=? "
                "AND status='running'",
                (summary + "（待人工批准）", jdumps(plan), now, now, wid, step_id))
            updated = next(s for s in get_workflow(conn, wid)["steps"]
                           if s["step_id"] == step_id)
            reviews.ensure_packet(
                conn, wf, updated, created_by=role or "system", commit=False,
                plan_review=review, force=True)
            _complete_plan_run(conn, wf, step, step_id, now)
            _step_activity(
                conn, wf["task_id"], step["role_slug"], step, "submitted",
                "切片计划已提交，等待人工批准后展开",
                extra={"slice_ids": [str(s.get("id")) for s in slices]})
            leases.release(conn, step.get("lease_id"), commit=False)
            conn.commit()
            return get_workflow(conn, wid)  # type: ignore[return-value]

        # 非门禁 = 自动批准：没有人工审批可阻断，但 enabling 切片仍不得与
        # Brief 非目标冲突。
        if not gated:
            enabling_ids = {entry["slice_id"] for entry in review["enabling"]}
            hard = [conflict for conflict in review["non_goal_conflicts"]
                    if conflict["slice_id"] in enabling_ids]
            if hard:
                raise ConflictError(
                    "plan_gate_blocked: " + "; ".join(
                        f"non_goal_conflict: {c['non_goal']} "
                        f"vs slice {c['slice_id']}" for c in hard))

        _insert_generated_steps(conn, wid, step_id, generated, now)
        conn.execute(
            "UPDATE workflow_steps SET status='approved', summary=?, plan_json=?, "
            "ended_at=?, updated_at=? WHERE workflow_id=? AND step_id=? "
            "AND status='running'",
            (summary, jdumps(plan), now, now, wid, step_id))
        _complete_plan_run(conn, wf, step, step_id, now)
        _step_activity(
            conn, wf["task_id"], step["role_slug"], step, "planned", summary,
            extra={"slice_ids": [str(s.get("id")) for s in slices]})
        leases.release(conn, step.get("lease_id"), commit=False)
        conn.commit()
        _finalize_if_done(conn, wid)
        return get_workflow(conn, wid)  # type: ignore[return-value]
    except BaseException:
        conn.rollback()
        raise


def _phase_role(loop: dict, phase: str, default: str = "") -> str:
    spec = loop.get(phase)
    if isinstance(spec, dict):
        return str(spec.get("role") or default).strip()
    return default


def _collect_loop_roles(loop: dict, roles: set[str]) -> None:
    """收集 loop body（含嵌套 body）里可执行步骤的角色；loop-mode 子步骤递归。"""
    for body_step in loop.get("body") or []:
        if not isinstance(body_step, dict):
            continue
        nested = body_step.get("loop")
        if isinstance(nested, dict):
            _collect_loop_roles(nested, roles)
            continue
        body_role = str(body_step.get("role")
                        or body_step.get("role_slug") or "").strip()
        if body_role:
            roles.add(body_role)


def _workflow_roles(definition: dict) -> set[str]:
    """Collect every role that can take part in a workflow definition."""
    roles: set[str] = set()
    for step in definition.get("steps") or definition.get("children") or []:
        if isinstance(step, dict):
            role = str(step.get("role") or step.get("role_slug") or "").strip()
            if role:
                roles.add(role)
            # step 级 loop：body（含嵌套）的逻辑步骤角色也参与（header 本身不执行）。
            loop = step.get("loop")
            if isinstance(loop, dict):
                _collect_loop_roles(loop, roles)
    loop = definition.get("loop")
    if isinstance(loop, dict):
        execute = _phase_role(loop, "execute")
        verify = _phase_role(loop, "verify")
        decide = _phase_role(loop, "decide")
        roles.update(r for r in (
            _phase_role(loop, "scope", decide),
            execute,
            verify,
            _phase_role(loop, "fix", execute),
            _phase_role(loop, "verify2", verify),
            decide,
        ) if r)
    for raw_slice in definition.get("slices") or []:
        if not isinstance(raw_slice, dict):
            continue
        for key in ("role", "execute_role", "verify_role", "reviewer",
                    "fix_role", "decision_role", "lead_role"):
            role = str(raw_slice.get(key) or "").strip()
            if role:
                roles.add(role)
        for ex in raw_slice.get("execute_steps") or []:
            if isinstance(ex, dict):
                role = str(ex.get("role") or "").strip()
                if role:
                    roles.add(role)
    return roles


def _validate_issue_board(conn: sqlite3.Connection, task_id: str | None,
                          definition: dict) -> None:
    """问题板任务：必须有 reviewer，且 reviewer 必须出现在 workflow 中。"""
    if not task_id:
        return
    task = conn.execute(
        "SELECT issue_board_enabled FROM tasks WHERE id=?", (task_id,)
    ).fetchone()
    if task is None or not task["issue_board_enabled"]:
        return
    reviewers = [r["role_slug"] for r in conn.execute(
        "SELECT role_slug FROM task_reviewers WHERE task_id=?", (task_id,)
    ).fetchall()]
    if not reviewers:
        raise ConflictError(
            "issue board is enabled but no reviewer is bound; "
            "use `anvil task reviewers <id> --assignees <role>` first")
    roles = _workflow_roles(definition)
    missing = [r for r in reviewers if r not in roles]
    if missing:
        raise ConflictError(
            "workflow must assign every issue-board reviewer to a step or loop phase; "
            "missing: " + ", ".join(missing))


def _participant_roles(conn: sqlite3.Connection, task_id: str) -> set[str]:
    participants = {
        row["role_slug"] for row in conn.execute(
            "SELECT role_slug FROM task_assignees WHERE task_id=?", (task_id,)
        ).fetchall()
    }
    task = conn.execute("SELECT assignee FROM tasks WHERE id=?", (task_id,)).fetchone()
    if task is not None and task["assignee"]:
        participants.add(task["assignee"])
    return participants


def _definition_roles(definition: dict) -> set[str]:
    roles = set(_workflow_roles(definition))
    for node in definition.get("external_nodes") or []:
        if isinstance(node, dict):
            role = str(node.get("role") or "").strip()
            if role:
                roles.add(role)
    return roles


def definition_roles(definition: dict) -> set[str]:
    """公开只读视图：workflow definition 中声明的全部角色。"""
    return _definition_roles(definition)


def preview_participant_sync(conn: sqlite3.Connection, task_id: str,
                             definition: dict) -> dict:
    """最终审批前预览：workflow 角色 vs 任务参与者。"""
    from . import roles as roles_service

    roles = _definition_roles(definition)
    participants = _participant_roles(conn, task_id)
    invalid: list[str] = []
    for role in roles:
        row = roles_service.get(conn, role)
        if row is None or not row.get("enabled", True):
            invalid.append(role)
    return {
        "roles": sorted(roles),
        "participants": sorted(participants),
        "add": sorted(roles - participants),
        "missing": sorted(participants - roles),
        "invalid": invalid,
    }


def sync_workflow_participants(conn: sqlite3.Connection, task_id: str,
                               definition: dict) -> list[str]:
    """最终审批时同步参与者：加 workflow 角色、阻止缺 must-participate。"""
    preview = preview_participant_sync(conn, task_id, definition)
    if preview["invalid"]:
        raise ConflictError(
            "workflow references unknown or disabled roles: "
            + ", ".join(preview["invalid"]))
    if preview["missing"]:
        raise ConflictError(
            "workflow does not assign every task participant to a step/phase; "
            "missing: " + ", ".join(preview["missing"])
            + ". Add them to the workflow or remove them from the task first.")
    if not preview["add"]:
        return []
    from . import tasks as tasks_service
    tasks_service.add_assignees(conn, task_id, preview["add"])
    ledger.emit(
        conn, "workflow.participants_synced", task_id=task_id,
        actor_type="system", actor="approval",
        payload={"added": preview["add"], "roles": preview["roles"]})
    conn.commit()
    return preview["add"]


def validate_role_coverage(conn: sqlite3.Connection, task_id: str | None,
                           definition: dict) -> None:
    """切片类 workflow 必须让任务绑定的每个角色都参与。

    角色分配是 planner（Cindy）的专属职责；运行期切片计划不能新增/切换角色，
    这条校验也防止 planner 在 loop 模板里静默漏掉某个已绑定角色。
    """
    if not task_id:
        return
    _validate_issue_board(conn, task_id, definition)
    if not (definition.get("loop") or definition.get("slices")
            or _has_step_loop(definition)):
        return
    assignees = [
        row["role_slug"] for row in conn.execute(
            "SELECT role_slug FROM task_assignees WHERE task_id=? ORDER BY joined_at",
            (task_id,))
    ]
    task = conn.execute("SELECT assignee FROM tasks WHERE id=?", (task_id,)).fetchone()
    if task and task["assignee"] and task["assignee"] not in assignees:
        assignees.append(task["assignee"])
    if not assignees:
        return
    roles = _workflow_roles(definition)
    missing = [role for role in assignees if role not in roles]
    if missing:
        raise ConflictError(
            "workflow must assign every bound task role to a step or loop phase; "
            "missing: " + ", ".join(missing) + ". Add them explicitly, or remove "
            "unneeded roles from the task before planning.")


def reject_legacy_top_level_loop(conn: sqlite3.Connection, task_id: str | None,
                                 definition: dict) -> None:
    """新简报提交的工作流草案不再接受顶层 ``workflow.loop``（T21 / issue #78）。

    顶层 loop 只属于 legacy ``plan_shape=slices`` 简报的 plan_slices 模板；新简报
    （flat/loop/auto）必须用 step-level loop。没有确认简报时（模板导入、旧草案）
    无法判断新旧，保持兼容、不做拦截。

    顶层 loop 的旧 workflow 已落库，运行时读取/展开不经过本校验，继续可运行。
    """
    if not isinstance(definition, dict):
        return
    if not isinstance(definition.get("loop"), dict):
        return
    if not task_id:
        return
    from . import clarification

    brief = clarification.confirmed_brief(conn, task_id)
    if not brief:
        return
    shape = str(brief.get("plan_shape") or "auto").strip().lower()
    if shape == "slices":
        return  # legacy 只读值：旧 plan_slices + 顶层 loop 路径保留
    raise ConflictError(
        "new workflow drafts must not declare a top-level `loop`; top-level "
        "loops are legacy-only (plan_shape=slices). Use a step-level loop "
        "(`loop` on a step) whose cycles come from a plan_slices step "
        "(`cycles.from_step`).")


def validate_definition(conn: sqlite3.Connection, definition: dict, *,
                        require_subagent_decisions: bool = False,
                        task_id: str | None = None,
                        allow_equal_decide_verify: bool = False) -> None:
    """落板/草案提交前的结构校验。

    关键约束：大型多角色工作流不能是一条没有决策点的串行长链。Cindy 必须按
    「切片 → 多角色闭环 → 决策 → 下一片」组织；否则打回并给出可执行的修正要求。

    require_subagent_decisions=True 时（agent 提交的 workflow 草案），每个写出的
    loop 阶段都必须显式带 subagent_hint，禁止静默省略。
    """
    definition = normalize_definition(conn, definition)
    reject_legacy_top_level_loop(conn, task_id, definition)
    definition = expand_step_loops(conn, definition, task_id=task_id)
    steps = definition.get("steps") or definition.get("children") or []
    if not steps:
        raise ConflictError("workflow has no steps")
    if require_subagent_decisions:
        loop = definition.get("loop")
        if isinstance(loop, dict):
            _require_loop_subagent_decisions(loop)
    raw, _plan = _plan_steps(conn, steps, task_id=task_id)
    _validate_loop(conn, definition, raw, task_id=task_id,
                   allow_equal_decide_verify=allow_equal_decide_verify)


def terminate_running_workflows(conn: sqlite3.Connection, task_id: str,
                                reason: str) -> int:
    """人类强制收口时终止该 task 所有 running workflow（保留历史）。"""
    with workflow_lifecycle_lock(
            conn, task_id, required=True, wait_seconds=2.0):
        rows = conn.execute(
            "SELECT id FROM workflows WHERE task_id=? AND status='running'",
            (task_id,)).fetchall()
        now = now_iso()
        for row in rows:
            _terminate_running_workflow(conn, row["id"], reason, now)
        conn.commit()
        return len(rows)


def _terminate_running_workflow(conn: sqlite3.Connection, wid: str, reason: str,
                                now: str) -> None:
    """终止一次执行但保留其 workflow/step/run 历史。终态 workflow 不可再终止。"""
    from . import runs as runs_service
    current = conn.execute(
        "SELECT status FROM workflows WHERE id=?", (wid,)).fetchone()
    if current is None or current["status"] != "running":
        return
    for st in conn.execute(
        "SELECT run_id FROM workflow_steps WHERE workflow_id=? "
        "AND status IN ('running','submitted')", (wid,)
    ).fetchall():
        if st["run_id"]:
            try:
                # 终态不可逆：已完成/失败的 submitted gate run 不能再改 abandoned。
                runs_service.set_status(
                    conn, st["run_id"], "abandoned", ended_at=now,
                    from_statuses=("created", "projecting", "running",
                                   "suspended", "submitted", "reviewing"))
            except Exception:  # noqa: BLE001
                pass
    for lease in leases.for_workflow(conn, wid):
        if lease.get("status") == "active":
            leases.release(conn, lease["id"], commit=False)
    conn.execute(
        "UPDATE workflow_steps SET status='failed', failure_reason='terminated', "
        "ended_at=?, updated_at=? WHERE workflow_id=? AND status IN ('running','submitted')",
        (now, now, wid),
    )
    conn.execute(
        "UPDATE workflow_steps SET status='skipped', failure_reason='terminated', "
        "ended_at=?, updated_at=? WHERE workflow_id=? AND status IN ('pending','rejected')",
        (now, now, wid),
    )
    for row in conn.execute(
            "SELECT step_id FROM workflow_steps WHERE workflow_id=?", (wid,)).fetchall():
        close_step_delegations(
            conn, wid, row["step_id"], reason="execution_terminated")
    wf = conn.execute(
        "SELECT task_id, execution_no FROM workflows WHERE id=?", (wid,)).fetchone()
    conn.execute(
        "UPDATE workflows SET status='terminated', termination_reason=?, terminated_at=?, "
        "finished_at=?, updated_at=? WHERE id=? AND status='running'",
        (reason, now, now, now, wid),
    )
    if wf:
        ledger.emit(
            conn, "execution.terminated", task_id=wf["task_id"], workflow_id=wid,
            execution_no=wf["execution_no"], actor_type="human",
            payload={"reason": reason},
        )
        dossier.persist(conn, wid, commit=False)


def _clear_restarted_slice_contexts(conn: sqlite3.Connection, task_id: str) -> None:
    """新 execution 不复用上一次执行的 slice 会话；task 级上下文保留。"""
    roles = [r["role_slug"] for r in conn.execute(
        "SELECT DISTINCT role_slug FROM role_task_sessions WHERE task_id=? "
        "AND (slice_key IS NOT NULL OR task_key LIKE '%::slice::%')",
        (task_id,)).fetchall()]
    if not roles:
        return
    from . import daemon as daemon_service
    mgr = daemon_service.get_manager()
    for role in roles:
        try:
            if mgr is not None and getattr(mgr, "enabled", False):
                mgr.reset_task_slices(role, task_id)
            else:
                daemon_service.clear_slice_sessions(conn, role, task_id)
        except Exception:  # noqa: BLE001 —— 上下文清理失败不阻断新执行落板
            pass


def create_workflow(conn: sqlite3.Connection, task_id: str, definition: dict,
                    created_by: str = "agent:cindy",
                    *, enforce_role_coverage: bool = True,
                    restart_running: bool = False,
                    restart_reason: str | None = None,
                    restart_note: str | None = None,
                    draft_id: str | None = None,
                    sync_participants: bool = False,
                    allow_equal_decide_verify: bool = False) -> dict:
    with workflow_lifecycle_lock(
            conn, task_id, required=True, wait_seconds=2.0):
        return _create_workflow_locked(
            conn, task_id, definition, created_by,
            enforce_role_coverage=enforce_role_coverage,
            restart_running=restart_running,
            restart_reason=restart_reason,
            restart_note=restart_note,
            draft_id=draft_id,
            sync_participants=sync_participants,
            allow_equal_decide_verify=allow_equal_decide_verify)


def _create_workflow_locked(conn: sqlite3.Connection, task_id: str, definition: dict,
                            created_by: str = "agent:cindy",
                            *, enforce_role_coverage: bool = True,
                            restart_running: bool = False,
                            restart_reason: str | None = None,
                            restart_note: str | None = None,
                            draft_id: str | None = None,
                            sync_participants: bool = False,
                            allow_equal_decide_verify: bool = False) -> dict:
    """落板 workflow（Cindy 草案批准后调用）：创建步骤并把任务置为进行中。

    decision 步骤（kind=decision）由决策角色评审后 approve/reject；reject 时把
    on_reject 目标及其到 decision 之间的下游闭包一起重置为 pending。
    `enforce_role_coverage=False` 仅供 human 明确确认“模板未覆盖任务角色”后使用。

    运行中的 workflow 不允许被中途替换。需要换流程时，human 显式确认
    `restart_running=True`：旧执行被标记为 terminated 并保留历史，新执行从第一步重新开始。
    """
    task_row = conn.execute(
        "SELECT status, archived_at FROM tasks WHERE id=?", (task_id,)).fetchone()
    if task_row is None:
        raise LookupError(task_id)
    if task_row["status"] in ("done", "closed") or task_row["archived_at"]:
        raise ConflictError(
            "task is terminal; reopen it before creating a new workflow")

    definition = normalize_definition(conn, definition)
    definition = expand_step_loops(conn, definition, task_id=task_id)
    steps = definition.get("steps") or definition.get("children") or []
    if not steps:
        raise ConflictError("workflow has no steps")

    # 最终审批路径：workflow 角色与任务参与者双向一致。
    # 先补齐 workflow 中的现有角色，再校验 no missing（human 指定角色必须参与）。
    if sync_participants:
        sync_workflow_participants(conn, task_id, definition)
        preview = preview_participant_sync(conn, task_id, definition)
        if preview["add"] or preview["missing"]:
            raise ConflictError(
                "workflow participants are inconsistent: "
                f"add={preview['add']} missing={preview['missing']}")

    # ---- 预校验：id/依赖/环/decision 元数据 ----
    raw, plan = _plan_steps(conn, steps, task_id=task_id)
    _validate_loop(conn, definition, raw, task_id=task_id,
                   allow_equal_decide_verify=allow_equal_decide_verify)
    _validate_issue_board(conn, task_id, definition)
    if enforce_role_coverage:
        validate_role_coverage(conn, task_id, definition)

    template_block = definition.get("template") if isinstance(definition.get("template"), dict) else {}
    seed_block = definition.get("template_seed") if isinstance(definition.get("template_seed"), dict) else {}
    template_id = template_block.get("id") or seed_block.get("template_id")
    template_version = template_block.get("version") or seed_block.get("version")
    weight, weight_source, weight_reason = weights.resolve(conn, task_id, definition)
    wf_hash = weights.definition_hash(definition)
    definition_version = definition_schema_version(definition)

    wid = new_id()
    now = now_iso()
    running = conn.execute(
        "SELECT id, execution_no FROM workflows WHERE task_id=? AND status='running' "
        "ORDER BY created_at DESC, rowid DESC", (task_id,)
    ).fetchall()
    if running and not restart_running:
        raise ConflictError(
            "task already has a running workflow; workflow replacement is not allowed. "
            "Terminate the current execution and restart the task instead.")
    previous_workflow_id = None
    if running:
        previous_workflow_id = running[0]["id"]
        reason = (restart_reason or "").strip() or "人工确认终止当前执行并重新开始"
        for old in running:
            _terminate_running_workflow(conn, old["id"], reason, now)
    else:
        latest = conn.execute(
            "SELECT id FROM workflows WHERE task_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (task_id,),
        ).fetchone()
        previous_workflow_id = latest["id"] if latest else None
    execution_no = conn.execute(
        "SELECT COALESCE(MAX(execution_no), 0) + 1 AS n FROM workflows WHERE task_id=?",
        (task_id,),
    ).fetchone()["n"]
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, created_by, "
        "created_at, approved_at, updated_at, template_id, template_version, "
        "previous_workflow_id, execution_no, weight, weight_source, weight_reason, "
        "definition_hash, definition_schema_version) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (wid, task_id, jdumps(definition), "running", created_by, now, now, now,
         template_id, template_version, previous_workflow_id, execution_no,
         weight, weight_source, weight_reason, wf_hash, definition_version),
    )
    ledger.emit(
        conn, "execution.started", task_id=task_id, workflow_id=wid,
        execution_no=execution_no,
        actor_type="human" if str(created_by).startswith("human") else "role",
        actor=created_by,
        payload={"previous_workflow_id": previous_workflow_id,
                 "template_id": template_id, "template_version": template_version,
                 "weight": weight, "weight_source": weight_source,
                 "definition_hash": wf_hash},
    )
    for sid, role, kind, reviewer, gate, on_reject, max_rework, meta in plan:
        s = raw[sid]
        conn.execute(
            "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, instructions, "
            "depends_on_json, acceptance_json, gate, reviewer, contract, kind, on_reject_json, "
            "max_rework, rework_count, decision_authority, risk_level, reversible, escalate_json, "
            "decision_question, decision_options_json, evidence_required, scope_paths_json, "
            "subagent_hint, artifact_json, slice_key, stage, source_step_id, cycle_key, slice_kind, "
            "body_step_id, loop_id, loop_header_id, parent_slice_id, slice_index, "
            "cycle_spec_json, status, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (wid, sid, str(s.get("title") or sid), role,
             _apply_entry(
                 str(s.get("instructions") or s.get("description") or ""),
                 s.get("entry")),
             jdumps(s.get("depends_on") or []), jdumps(s.get("acceptance") or []),
             gate, reviewer or None, str(s.get("contract") or "") or None,
             kind, jdumps(on_reject), max_rework, 0,
             meta["decision_authority"], meta["risk_level"], meta["reversible"],
             jdumps(meta["escalate"]), meta["decision_question"],
             jdumps(meta["decision_options"]),
             1 if (meta["evidence_required"] or (weight == "strict" and kind == "task")) else 0,
             jdumps(meta["scope_paths"]), meta["subagent_hint"],
             jdumps(meta["artifact"] or {}), s.get("slice_key"),
             s.get("stage"), s.get("source_step_id"),
             s.get("cycle_key") or s.get("slice_key"),
             str(s.get("slice_kind") or "plain"),
             s.get("body_step_id"), s.get("loop_id"), s.get("loop_header_id"),
             s.get("parent_slice_id"), s.get("slice_index"),
             jdumps(s.get("cycle_spec") or {}), "pending", now),
        )
    from . import tasks as tasks_service
    if not tasks_service.transition_task(
            conn, task_id, "in_progress",
            from_statuses=("todo", "in_progress", "in_review"),
            fields={"assignee": None, "lease_expires_at": None,
                    "claimed_at": None, "review_rejected_at": None},
            now=now):
        conn.rollback()
        raise ConflictError(
            "task is no longer active; refresh before starting a workflow")
    # 在 in_review 上启动新 workflow 时，旧最终评审失效：已提交/通过的角色
    # 回到 working，让新执行的步骤能正常认领。
    conn.execute(
        "UPDATE task_role_claims SET status='working', submitted_at=NULL, updated_at=? "
        "WHERE task_id=? AND status IN ('submitted','approved')",
        (now, task_id))
    if running:
        note = (restart_note or "").strip()
        body = (
            f"已终止第 {running[0]['execution_no']} 次执行并重新开始第 {execution_no} 次执行。"
            f"原因：{(restart_reason or '').strip() or '人工确认重新执行'}。"
            "旧执行与产物保留在任务历史中。"
        )
        if note:
            body += f" 保留/沿用说明：{note}"
        ledger.emit_activity(
            conn, task_id=task_id,
            role_slug="human",
            kind="comment",
            payload=jdumps({
                "body": body,
                "event": "workflow_restarted",
                "previous_workflow_id": previous_workflow_id,
                "workflow_id": wid,
                "execution_no": execution_no,
                "reason": (restart_reason or "").strip() or "人工确认重新执行",
                "previous_execution_no": running[0]["execution_no"],
            }),
            now=now)
    if draft_id:
        cur = conn.execute(
            "UPDATE board_drafts SET status='approved', decided_at=? "
            "WHERE id=? AND status='pending'", (now, draft_id))
        if cur.rowcount != 1:
            conn.rollback()
            raise ConflictError(
                "draft state changed; refresh before approving")
    # 工作流落板执行后才创建知识收割提醒；子任务/未规划任务不创建。
    from . import knowledge_harvest  # 惰性导入，避免 services 循环
    knowledge_harvest.ensure_task_reminder_by_id(conn, task_id)
    conn.commit()
    if previous_workflow_id:
        _clear_restarted_slice_contexts(conn, task_id)
    return get_workflow(conn, wid)  # type: ignore[return-value]
