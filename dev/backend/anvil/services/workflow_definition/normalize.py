"""定义归一化：切片展开、schema v2 应用、loop body 校验与 plan step 生成。"""
from __future__ import annotations

import sqlite3
from ...definition_schema import (
    definition_schema_version, validate_definition_shapes, validate_entry,
)
from ...util import (
    ConflictError,
)
from ...workflow_limits import UNLIMITED_REWORK
from ...workflow_payload import (
    normalize_definition_payload,
)
from ._shared import (
    _append_collab_rule, _as_list, _decide_stage, _effective_hint, _entry_list,
    _hint_flag, _merge_unique, _slice_brief_refs, _validated_verifier,
    validate_loop_body_metadata_tree,
)
from .. import definition_contract
from ._shared import (
    LOOP_HINT_PHASES, LOOP_V2_BODY_MAX, LOOP_V2_BODY_MIN, LOOP_V2_KINDS,
    LOOP_V2_MAX_CYCLES, LOOP_V2_MAX_DEPTH, LOOP_V2_MAX_EXPANDED_SLICES,
    LOOP_V2_MAX_TOP_LEVEL, REFACTOR_CYCLE_PHASES, SLICE_ID_RE,
    _LOOP_V2_DEFAULT_BODY, _LOOP_V2_DEFAULT_REWORK,
)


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
    declared_execute_steps: list[dict] = []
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
                # 交付契约：静态切片的声明挂在 execute step 上。
                "deliverables": raw_execute.get("deliverables"),
            })
            execute_ids.append(execute_id)
            declared_execute_steps.append({
                "id": execute_id,
                "deliverables": raw_execute.get("deliverables"),
            })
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
            # 切片级 brief_refs 交给独立验证与决策节点承接；这些节点是静态步骤，
            # 展开后运行期切片也能看到验收原文。
            "brief_refs": slice_refs,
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
            max_rework = int(raw_slice.get("max_rework", UNLIMITED_REWORK))
        except (TypeError, ValueError):
            raise ConflictError(f"slice {base}: invalid max_rework")
        if max_rework < UNLIMITED_REWORK:
            raise ConflictError(
                f"slice {base}: max_rework must be >= {UNLIMITED_REWORK} "
                "(-1 = unlimited)")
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
            "brief_refs": slice_refs,
            "subagent_hint": 1 if (slice_hint or _hint_flag(decide_spec.get("subagent_hint"), f"slice {base}.decide")) else 0,
        })
        slice_decide[base] = decide_id
        previous_decide = decide_id

    from ..deliverables import uncarried_declarations

    missing = uncarried_declarations(
        declared_execute_steps, steps,
        source_id=lambda step: str(step.get("id") or ""),
        compiled_id=lambda step: str(step.get("id") or ""),
    )
    if missing:
        raise ConflictError(
            "static slices lost deliverable declarations for execute step(s): "
            + ", ".join(sorted(set(missing))))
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
    """校验一个 v2 loop 的 kind/roles/body。

    每个 loop 的 body 必须由规划者为该任务显式设计；服务端不再按 kind
    套用固定的默认阶段序列。
    """
    from .. import roles as roles_service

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
    if not isinstance(body, list) or not body:
        raise ConflictError(
            f"{where}.body is required: design the loop stages for this task. "
            "Each loop is different, so the server no longer fills a default body. "
            "Give the body an explicit list of task-specific steps (any ids, roles "
            "and depends_on the task needs). For runtime slicing, add a "
            "`kind=plan_slices` producer step plus a step-level consumer loop with "
            '`cycles: {"from_step": "<producer step id>"}` and a body designed for '
            "this task.")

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
    validate_loop_body_metadata_tree(definition)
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


def _iter_loop_body_specs(steps: list) -> list[dict]:
    """递归收集所有 step-level loop body 内的步骤定义（不进入 steps 顶层）。"""
    out: list[dict] = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        loop = step.get("loop")
        if not isinstance(loop, dict):
            continue
        body = _as_list(loop.get("body"))
        out.extend(item for item in body if isinstance(item, dict))
        out.extend(_iter_loop_body_specs(body))
    return out


def validate_accepts_task_definition(definition: dict) -> None:
    """在 loop 展开前拒绝 loop body / loop 节点上的 ``accepts_task``。

    展开会重建 loop body 步骤，未在此处拦下的标记会被静默丢弃；因此必须在
    ``expand_step_loops`` 之前校验原始定义。顶层静态 decision 的 kind/authority/
    唯一性/终止性在 ``_plan_steps`` 中校验。
    """
    if not isinstance(definition, dict):
        return
    steps = definition.get("steps")
    if not isinstance(steps, list):
        steps = definition.get("children")
    steps = steps if isinstance(steps, list) else []
    for step in steps:
        if not isinstance(step, dict):
            continue
        if step.get("accepts_task") and isinstance(step.get("loop"), dict):
            sid = step.get("id") or step.get("step_id") or "?"
            raise ConflictError(
                f"step {sid}: accepts_task must be a terminal static decision step, "
                "not a loop step")
    for body_step in _iter_loop_body_specs(steps):
        if body_step.get("accepts_task"):
            sid = body_step.get("id") or body_step.get("step_id") or "?"
            raise ConflictError(
                f"step {sid}: accepts_task is not allowed inside a loop body")
    loop = definition.get("loop")
    if isinstance(loop, dict):
        for phase in ("scope", "execute", "verify", "fix", "verify2", "decide"):
            spec = loop.get(phase)
            if isinstance(spec, dict) and spec.get("accepts_task"):
                raise ConflictError(
                    f"workflow loop.{phase}: accepts_task is not allowed inside "
                    "a loop body")


def _validate_accepts_task_steps(raw: dict[str, dict], ancestors) -> None:
    """校验展开后的 ``accepts_task`` 步骤：kind/authority/唯一/非 loop/终止。"""
    accepted: list[str] = []
    for sid, step in raw.items():
        if not step.get("accepts_task"):
            continue
        if (step.get("slice_kind") in ("loop_body", "loop_header")
                or step.get("loop_id")):
            raise ConflictError(
                f"step {sid}: accepts_task is not allowed inside a loop body")
        if isinstance(step.get("loop"), dict):
            raise ConflictError(
                f"step {sid}: accepts_task must be a terminal static decision "
                "step, not a loop step")
        accepted.append(sid)
    if len(accepted) > 1:
        raise ConflictError("workflow can declare at most one accepts_task step")
    if not accepted:
        return
    sid = accepted[0]
    step = raw[sid]
    if str(step.get("kind") or "task") != "decision":
        raise ConflictError(
            f"step {sid}: accepts_task requires kind=decision")
    authority = str(step.get("decision_authority") or "").strip().lower()
    if authority not in ("human", "joint"):
        raise ConflictError(
            f"step {sid}: accepts_task requires decision_authority human or joint")
    for other in raw:
        if other == sid:
            continue
        if sid in ancestors(other):
            raise ConflictError(
                f"step {sid}: accepts_task step must be terminal; "
                f"step {other} depends on it")


def _legacy_metadata_scalar(raw, *, default: str = "") -> str:
    if isinstance(raw, str):
        return raw.strip().lower()
    return str(raw or default).strip().lower()


def _step_metadata_conflict(sid: str, issue: dict) -> ConflictError:
    """Thin adapter: DefinitionContract issue -> legacy ConflictError text."""
    code = issue["code"]
    raw = issue.get("value")
    reason = issue.get("reason")
    if code == "invalid_decision_authority":
        return ConflictError(
            f"step {sid}: invalid decision_authority "
            f"{_legacy_metadata_scalar(raw)!r}")
    if code == "invalid_gate":
        return ConflictError(f"step {sid}: gate must be a boolean")
    if code == "loop_body_gate":
        return ConflictError(
            f"step {sid}: loop body steps cannot set gate=true")
    if code == "ai_gate":
        return ConflictError(f"step {sid}: a gate cannot use ai authority")
    if code == "invalid_risk_level":
        return ConflictError(
            f"step {sid}: invalid risk_level "
            f"{_legacy_metadata_scalar(raw)!r}")
    if code == "invalid_reversible":
        return ConflictError(f"step {sid}: reversible must be a boolean")
    if code == "invalid_evidence_required":
        return ConflictError(
            f"step {sid}: evidence_required must be a boolean")
    if code == "invalid_escalate":
        if reason == "not_list":
            return ConflictError(f"step {sid}: escalate must be a list")
        return ConflictError(
            f"step {sid}: escalate must be a list of strings")
    if code == "invalid_decision_options":
        return ConflictError(
            f"step {sid}: decision_options must be a list")
    if code == "invalid_decision_option":
        if reason == "not_object":
            return ConflictError(
                f"step {sid}: each decision option must be an object")
        return ConflictError(
            f"step {sid}: option decision must be approve|reject|escalate")
    if code == "invalid_decision_question":
        return ConflictError(
            f"step {sid}: decision_question must be a string")
    if code == "invalid_scope_paths":
        if reason == "not_list":
            return ConflictError(
                f"step {sid}: scope_paths must be a list")
        return ConflictError(
            f"step {sid}: scope_paths must be a list of strings")
    if code == "invalid_subagent_hint":
        return ConflictError(
            f"step {sid}.subagent_hint must be a JSON boolean (true|false)")
    if code == "accepts_task_boolean":
        return ConflictError(
            f"step {sid}: accepts_task must be a boolean")
    if code == "accepts_task_requires_decision":
        return ConflictError(
            f"step {sid}: accepts_task requires kind=decision")
    if code == "accepts_task_authority":
        return ConflictError(
            f"step {sid}: accepts_task requires decision_authority human or joint")
    if code == "accepts_task_loop_body":
        return ConflictError(
            f"step {sid}: accepts_task is not allowed inside a loop body")
    if code == "decision_gate_conflict":
        return ConflictError(
            f"decision step {sid} cannot be a human gate")
    if code == "ai_irreversible_decision":
        return ConflictError(
            f"step {sid}: irreversible decisions cannot use ai authority")
    if code == "ai_critical_decision":
        return ConflictError(
            f"step {sid}: critical-risk decisions cannot use ai authority")
    return ConflictError(f"step {sid}: {issue['message']}")


def _plan_steps(conn: sqlite3.Connection, steps: list[dict], *,
                task_id: str | None = None,
                workflow_id: str | None = None):
    """预校验 id/依赖/环/decision 元数据，返回 raw 与落库计划。"""
    from .. import roles as roles_service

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

    _validate_accepts_task_steps(raw, ancestors)

    plan: list[tuple[str, str, str, str, int, list[str], int, dict]] = []
    for sid, s in raw.items():
        role = str(s.get("role") or s.get("role_slug") or "")
        if role and roles_service.is_onboarding(conn, role):
            raise ConflictError(f"step {sid}: onboarding assistant cannot execute workflow steps")
        reviewer = _validated_verifier(
            conn, s.get("verifier_role") or s.get("reviewer"), role,
            where=f"step {sid}")
        kind = str(s.get("kind") or "task")
        if kind not in ("task", "decision", "plan_slices"):
            raise ConflictError(f"step {sid}: invalid kind {kind!r}")
        metadata = definition_contract.check_metadata(
            s, kind=kind,
            in_loop_body=str(s.get("slice_kind") or "") in (
                "loop_body", "loop_header"),
            label=f"step {sid}", path=f"step {sid}", node_id=sid)
        if metadata.issues:
            raise _step_metadata_conflict(sid, metadata.issues[0])
        values = metadata.values
        gate = 1 if s.get("gate") else 0
        authority = values["decision_authority"]
        _entry_list(s.get("entry"), where=f"step {sid}")
        # 设计/契约步骤可声明 artifact spec（共享分支 canonical + 文件指纹）。
        from .. import artifact_gate
        try:
            artifact_spec = artifact_gate.parse_spec(
                s.get("artifact"), where=f"step {sid}")
        except artifact_gate.ArtifactSpecError as exc:
            raise ConflictError(str(exc)) from exc
        meta = {
            "decision_authority": authority,
            "risk_level": values["risk_level"],
            "reversible": 1 if values["reversible"] else 0,
            "escalate": list(values["escalate"]),
            "decision_question": values["decision_question"],
            "decision_options": list(values["decision_options"]),
            "evidence_required": 1 if values["evidence_required"] else 0,
            "scope_paths": list(values["scope_paths"]),
            "artifact": artifact_spec,
            "subagent_hint": _effective_hint(
                conn, role, values["subagent_hint"], where=f"step {sid}",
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
                max_rework = int(s.get("max_rework", UNLIMITED_REWORK))
            except (TypeError, ValueError):
                raise ConflictError(f"decision step {sid}: invalid max_rework")
            if max_rework < UNLIMITED_REWORK:
                raise ConflictError(
                    f"decision step {sid}: max_rework must be >= "
                    f"{UNLIMITED_REWORK} (-1 = unlimited)")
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
            "no decision step). Large multi-role workflows must be organized as "
            "iterative slices with a task-designed body: add a `kind=plan_slices` "
            "producer step plus a step-level consumer loop with "
            '`cycles: {"from_step": "<producer step id>"}` and a body whose stages, '
            "roles and dependencies fit this task (do not copy a fixed template), or "
            "add kind=decision steps. Static slicing via a `slices` definition is "
            "also supported.")
    return raw, plan
