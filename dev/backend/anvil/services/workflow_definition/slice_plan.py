"""切片计划：plan review、运行时 cycle 展开与落板。"""
from __future__ import annotations

import sqlite3
from ... import run_status
from ...db.v18x_expand import shadow_execution_expand
from ...util import (
    ConflictError, jdumps, jloads, now_iso,
)
from ...workflow_limits import UNLIMITED_REWORK
from .. import definition_contract, leases, reviews, workflow_state
from ..workflow_common import (
    _assert_current_run, _assert_delegations_done, _step_activity,
    get_workflow, workflow_lifecycle_lock,
)
from ..workflow_review import (
    _finalize_if_done,
)
from ._shared import (
    _append_collab_rule, _apply_entry, _as_list, _consumer_from_step,
    _decide_stage, _effective_hint, _entry_list, _hint_flag,
    _insert_workflow_step_row, _is_v2_definition, _merge_unique,
    _loop_body_metadata, _slice_brief_refs, _validated_verifier,
)
from .loop import (
    _expand_loop_node,
)
from .validate import (
    _acceptance_kind, _acceptance_text, _deferred_reason, _definition_deferred,
    _exit_criteria_nodes, _looks_like_path, _node_covers, _norm_text,
    _paths_overlap, _refs_cover_brief, _slice_acceptance_texts,
    _validate_generated_deps, _validate_runtime_cycles,
    _validate_slice_plan_payload,
)
from ._shared import (
    LOOP_RESERVED_IDS, LOOP_V2_MAX_CYCLES, LOOP_V2_MAX_EXPANDED_SLICES,
    SLICE_ID_RE,
)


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
    from .. import roles as roles_service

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
            max_rework = int(decide_spec.get("max_rework", UNLIMITED_REWORK))
        except (TypeError, ValueError):
            raise ConflictError(f"slice {slice_id}: invalid decide.max_rework")
        if max_rework < UNLIMITED_REWORK:
            raise ConflictError(
                f"slice {slice_id}: decide.max_rework must be >= "
                f"{UNLIMITED_REWORK} (-1 = unlimited)")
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


def build_plan_review(conn: sqlite3.Connection, wf: dict, plan: dict) -> dict:
    """生成 plan 审批评审数据：切片表、Brief 覆盖矩阵、manual 预估、enabling 标记。

    只在 plan 人工门（gate=1）时用于阻断批准；未覆盖的 Brief 验收必须被显式
    deferred 并写明理由，non-goals 与切片 out-of-scope / scope_paths 交叉校验。
    """
    from .. import clarification as clarification_service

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
    # #501: Evidence Coverage Matrix (acceptance -> producer slice ->
    # requirement -> candidate source -> verify slice/method) with blocking.
    from .. import evidence_contract
    definition_for_review = wf.get("definition") or {}
    evidence_matrix = evidence_contract.matrix_for_definition(
        conn, wf.get("task_id"), definition_for_review, brief=brief,
        enforce_contracts=evidence_contract.tree_has_contract_fields(
            definition_for_review))
    for item in evidence_matrix.get("blocking") or []:
        if item not in blocking:
            blocking.append(item)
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
        "evidence_coverage_matrix": evidence_matrix,
        "evidence_coverage": evidence_matrix.get("rows") or [],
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
        kind = str(raw_step.get("kind") or "task")
        # Generated steps historically projected with contract defaults and
        # never raised metadata validation errors; normalize only.
        metadata_values = definition_contract.normalize_metadata(
            raw_step, kind=kind)
        reviewer = _validated_verifier(
            conn, raw_step.get("verifier_role") or raw_step.get("reviewer"),
            raw_step.get("role"),
            where=f"generated step {raw_step.get('id') or '?'}")
        step_row = {
            "workflow_id": wid,
            "step_id": raw_step["id"],
            "title": raw_step.get("title") or raw_step["id"],
            "role_slug": raw_step.get("role") or "",
            "instructions": _apply_entry(
                raw_step.get("instructions") or "", raw_step.get("entry")),
            "depends_on_json": jdumps(raw_step.get("depends_on") or []),
            "acceptance_json": jdumps(raw_step.get("acceptance") or []),
            "gate": 1 if raw_step.get("gate") else 0,
            "reviewer": reviewer,
            "contract": raw_step.get("contract"),
            "kind": kind,
            "on_reject_json": jdumps(raw_step.get("on_reject") or []),
            "max_rework": int(raw_step.get("max_rework") or 0),
            "rework_count": 0,
            **definition_contract.project_workflow_step_metadata(
                {**metadata_values, "artifact": raw_step.get("artifact")},
                kind=kind),
            "deliverables_json": jdumps(raw_step.get("deliverables") or []),
            "source_step_id": raw_step.get("source_step_id"),
            "cycle_key": (raw_step.get("cycle_key")
                          or raw_step.get("slice_key") or raw_step["id"]),
            "stage": raw_step.get("stage"),
            "status": "pending",
            "updated_at": now,
        }
        _insert_workflow_step_row(conn, step_row)
        if kind == "decision":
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
        workflow_state.record_step_dependencies(
            conn, wid, row["step_id"], jdumps(new_deps), now=now)
    # v1.8x #242: keep the canonical execution tables in sync as runtime
    # slices are added; reads no longer fall back to workflow_steps.
    shadow_execution_expand(conn, wid)
    return last_decide


def _complete_plan_run(conn: sqlite3.Connection, wf: dict, step: dict,
                       step_id: str, now: str) -> None:
    if not step["run_id"]:
        return
    from .. import runs as runs_service  # 惰性导入避免循环
    # CAS：只允许活跃 run 完成；并发终态（失败/放弃）不被覆盖。
    runs_service.set_status(
        conn, step["run_id"], "completed", ended_at=now,
        from_statuses=run_status.ACTIVE_RUN_STATUSES, commit=False)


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
        _expand_runtime_consumer_loops(
            conn, fresh, step_id, cycles, now,
            rationale=plan.get("rationale"))
        workflow_state.record_step_summary(
            conn, wf["id"], step_id, f"盘点产出 {len(cycles)} 个 cycles", now=now)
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
    workflow_state.record_step_summary(
        conn, wf["id"], step_id, summary, now=now)
    return last_decide


def _insert_runtime_loop_rows(conn: sqlite3.Connection, wid: str,
                              rows: list[dict], now: str,
                              task_id: str | None = None) -> None:
    """把运行时展开出的 loop 行（slice + 嵌套 header）写入 workflow_steps。

    列口径与创建期 loop 展开一致，保证读模型/调度器看到相同的 slice_kind、
    cycle_key、cycle_spec_json 等字段。loop body 的 decision/evidence 元数据
    从展开行读取（不再硬编码空默认值）。
    """
    for raw in rows:
        sid = str(raw.get("id") or "").strip()
        if not sid:
            raise ConflictError("runtime loop expansion produced a step without id")
        reviewer = _validated_verifier(
            conn, raw.get("verifier_role") or raw.get("reviewer"),
            raw.get("role"),
            where=f"runtime loop step {sid}")
        meta = _loop_body_metadata(
            raw, where=f"runtime loop step {sid}")
        hint = _effective_hint(
            conn, raw.get("role"), meta["subagent_hint"],
            where=f"runtime loop step {sid}", task_id=task_id,
            workflow_id=wid)
        step_row = {
            "workflow_id": wid,
            "step_id": sid,
            "title": str(raw.get("title") or sid),
            "role_slug": str(raw.get("role") or ""),
            "instructions": _apply_entry(
                str(raw.get("instructions") or ""), raw.get("entry")),
            "depends_on_json": jdumps(raw.get("depends_on") or []),
            "acceptance_json": jdumps(raw.get("acceptance") or []),
            "gate": 1 if raw.get("gate") else 0,
            "reviewer": reviewer,
            "contract": str(raw.get("contract") or "") or None,
            "kind": str(raw.get("kind") or "task"),
            "on_reject_json": jdumps(raw.get("on_reject") or []),
            "max_rework": int(raw.get("max_rework") or 0),
            "rework_count": 0,
            **definition_contract.project_workflow_step_metadata(
                {**meta, "artifact": raw.get("artifact")},
                kind=str(raw.get("kind") or "task"),
                subagent_hint=hint),
            "stage": raw.get("stage"),
            "source_step_id": raw.get("source_step_id"),
            "cycle_key": raw.get("cycle_key") or raw.get("slice_key") or sid,
            "slice_kind": str(raw.get("slice_kind") or "loop_body"),
            "body_step_id": raw.get("body_step_id"),
            "loop_id": raw.get("loop_id"),
            "loop_header_id": raw.get("loop_header_id"),
            "parent_slice_id": raw.get("parent_slice_id"),
            "slice_index": raw.get("slice_index"),
            "cycle_spec_json": jdumps(raw.get("cycle_spec") or {}),
            "deliverables_json": jdumps(raw.get("deliverables") or []),
            "status": "pending",
            "updated_at": now,
        }
        _insert_workflow_step_row(conn, step_row)
    # v1.8x #242: runtime consumer loops become canonical Slices immediately.
    shadow_execution_expand(conn, wid)


def _runtime_consumers(definition: dict, producer_step_id: str) -> list[dict]:
    steps = definition.get("steps") or definition.get("children") or []
    return [
        step for step in steps
        if isinstance(step, dict)
        and _consumer_from_step(step.get("loop") or {}) == producer_step_id
    ]


def _expand_runtime_consumer_loops(conn: sqlite3.Connection, wf: dict,
                                   producer_step_id: str, cycles: list[dict],
                                   now: str, *,
                                   rationale: str | None = None) -> None:
    """生产者的 cycles 就绪后，展开引用它的 step-level loop（T22）。

    - 空盘点不能喂给消费者 loop：显式拒绝，回滚生产者 plan。
    - 超过 50 cycles 或工作流展开后 slice 总数超过 200 时拒绝。
    - 展开按消费者自己声明的 body/roles/kind 进行（body 必须由规划者为该任务设计）。
    - 幂等：已有 loop_body 行则跳过。
    """
    definition = wf.get("definition") or {}
    consumers = _runtime_consumers(definition, producer_step_id)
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
            from .. import cycle_split_plan
            cycle_split_plan.persist_runtime_split_plan(
                conn, wf["id"], loop_id, producer_step_id, cycles,
                rationale=rationale, created_by="role", now=now)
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
        _insert_runtime_loop_rows(conn, wf["id"], new_rows, now,
                                  task_id=wf.get("task_id"))
        # Persist the canonical Split Plan/material/loop rows against the
        # expanded Cycles so loop_first_slice context packets can resolve it.
        from .. import cycle_split_plan
        cycle_split_plan.persist_runtime_split_plan(
            conn, wf["id"], loop_id, producer_step_id, cycles,
            rationale=rationale, created_by="role", now=now)


def _apply_runtime_cycle_plan(conn: sqlite3.Connection, wf: dict, step: dict,
                              plan: dict, now: str) -> dict:
    """new 模式：校验并保存生产者 cycles，然后展开引用它的消费者 loop（T22）。"""
    step_id = step["step_id"]
    # 幂等：已保存过则直接返回，避免 CLI 重试覆盖。
    if step["status"] == "approved" and step.get("plan_json"):
        # Repair runs written before canonical Split Plan persistence existed.
        from .. import cycle_split_plan
        cycle_split_plan.repair_runtime_split_plans(conn, wf["id"])
        conn.commit()
        return get_workflow(conn, wf["id"])  # type: ignore[return-value]
    if step["status"] != "running":
        raise ConflictError(f"step {step_id} is {step['status']}, expected running")

    cycles, reason = _validate_runtime_cycles(
        conn, plan, task_id=wf.get("task_id"))
    from .. import cycle_split_plan, evidence_contract
    definition = wf.get("definition") or {}
    for consumer in _runtime_consumers(definition, step_id):
        if evidence_contract.tree_has_contract_fields(consumer):
            cycle_split_plan.validate_runtime_materials(
                definition, consumer["id"], cycles)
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
        from .. import reviews

        review = build_cycle_plan_review(conn, wf, cycles)
        workflow_state.transition_step(
            conn, wf["id"], step_id, "submitted", from_statuses=("running",),
            fields={"summary": summary + "（待人工批准）",
                    "plan_json": jdumps(stored), "submitted_at": now}, now=now)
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
        leases.release(
            conn, step.get("lease_id"), commit=False,
            owner=step.get("role_slug") or None,
            fence=step.get("fence_token"),
            run_id=step.get("run_id") or None)
        conn.commit()
        return get_workflow(conn, wf["id"])  # type: ignore[return-value]

    workflow_state.transition_step(
        conn, wf["id"], step_id, "approved", from_statuses=("running",),
        fields={"summary": summary, "plan_json": jdumps(stored), "ended_at": now},
        now=now)
    # 生产者 cycles 落库后立即展开消费者 loop；任何校验失败都回滚整次提交。
    _expand_runtime_consumer_loops(
        conn, wf, step_id, cycles, now, rationale=stored.get("rationale"))
    _complete_plan_run(conn, wf, step, step_id, now)
    _step_activity(
        conn, wf["task_id"], step["role_slug"], step, "planned", summary,
        extra={"cycle_keys": [c["key"] for c in cycles]})
    leases.release(
        conn, step.get("lease_id"), commit=False,
        owner=step.get("role_slug") or None,
        fence=step.get("fence_token"),
        run_id=step.get("run_id") or None)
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
            workflow_state.transition_step(
                conn, wid, step_id, "submitted", from_statuses=("running",),
                fields={"summary": summary + "（待人工批准）",
                        "plan_json": jdumps(plan), "submitted_at": now}, now=now)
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
            leases.release(
                conn, step.get("lease_id"), commit=False,
                owner=step.get("role_slug") or None,
                fence=step.get("fence_token"),
                run_id=step.get("run_id") or None)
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
        workflow_state.transition_step(
            conn, wid, step_id, "approved", from_statuses=("running",),
            fields={"summary": summary, "plan_json": jdumps(plan), "ended_at": now},
            now=now)
        _complete_plan_run(conn, wf, step, step_id, now)
        _step_activity(
            conn, wf["task_id"], step["role_slug"], step, "planned", summary,
            extra={"slice_ids": [str(s.get("id")) for s in slices]})
        leases.release(
            conn, step.get("lease_id"), commit=False,
            owner=step.get("role_slug") or None,
            fence=step.get("fence_token"),
            run_id=step.get("run_id") or None)
        conn.commit()
        _finalize_if_done(conn, wid)
        return get_workflow(conn, wid)  # type: ignore[return-value]
    except BaseException:
        conn.rollback()
        raise
