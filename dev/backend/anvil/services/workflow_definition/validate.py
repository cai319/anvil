"""定义校验：brief 覆盖矩阵、角色覆盖、plan payload 与运行时 cycle 校验。"""
from __future__ import annotations

import copy
import sqlite3
from ...util import (
    ConflictError,
)
from ._shared import (
    _as_list, _merge_unique, _phase_hints, _slice_brief_refs,
)
from .loop import (
    _loop_cycle_specs, _require_loop_subagent_decisions, _validate_loop,
    expand_step_loops, reject_legacy_cycle_sources,
)
from .normalize import (
    _plan_steps, normalize_definition, validate_accepts_task_definition,
)
from .participants import (
    _validate_issue_board, _workflow_roles,
)
from ._shared import (
    LOOP_HINT_PHASES, LOOP_V2_MAX_CYCLES, _PATHISH_RE,
)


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
    from .. import clarification as clarification_service

    brief = clarification_service.confirmed_brief(conn, task_id)
    if not brief:
        return
    if tree.get("brief_coverage_acknowledged") is True:
        # human 在模板直接套用/草案中明确知会覆盖缺口；草案创建层拒绝 agent
        # 自带该标记（见 board.create_draft），所以这里只信任 human 路径。
        return
    items = brief_acceptance_items(brief)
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


# ---- D11 验收落点：brief_refs 展开与 verify/decide 判定 -------------------
#
# 简报覆盖（enforce_brief_coverage）只要求某个出口准则节点声明了验收；
# D11 进一步要求任务级验收落在一个可机械识别的验证或决策节点上。模型可以只写
# ``brief_refs`` 序号，服务端在归一化时展开成验收原文，运行期切片因此拿到文字。

_LEGACY_VERIFY_PHASES = ("verify", "verify2", "decide")

# 「由最终人工评审承担」不是延期理由：deferred 只表示本工作流确实不做。
_DEFERRED_BOILERPLATE = (
    "最终人工评审", "人工评审承担", "由人工评审", "人工复核承担",
    "final human review", "human review undertakes", "manual review undertakes",
    "final review undertakes",
)


def brief_acceptance_items(brief: dict | None) -> list[tuple[int, str]]:
    items: list[tuple[int, str]] = []
    for index, raw in enumerate(_as_list((brief or {}).get("acceptance"))):
        text = _acceptance_text(raw)
        if text:
            items.append((index + 1, text))
    return items


def brief_evidence_gaps(brief: dict | None, tree: dict, matrix: dict) -> list[str]:
    """Match each non-deferred obligation to a checked requirement."""
    linked = {_norm_text(row.get("acceptance")) for row in matrix.get("rows", [])
              if row.get("covered_by_verify")}
    deferred = {_norm_text(item["ref"]) for item in _definition_deferred(tree)
                if item["reason"] and _deferred_is_specific(item["reason"])}
    covered = linked | deferred
    return [
        f"简报验收 #{index}「{text}」缺少独立验证证据，请在生产要求和验证契约的 acceptance_refs 同时引用验收原文。"
        for index, text in brief_acceptance_items(brief)
        if _norm_text(text) not in covered and str(index) not in deferred
    ]


def _resolve_brief_ref(ref, items: list[tuple[int, str]]) -> str | None:
    """把 brief_refs 的一项解析为验收原文；序号越界直接拒绝。"""
    value = str(ref or "").strip()
    if not value:
        return None
    if value.isdigit():
        # Empty historical entries are filtered, but later criteria retain
        # their original numbers. Do not index into the compacted list.
        try:
            number = int(value)
        except ValueError:
            raise ConflictError("brief_refs index is not a valid decimal number") from None
        for position, text in items:
            if position == number:
                return text
        raise ConflictError(
            f"brief_refs index {number} is out of range or empty in the confirmed brief")
    normalized = _norm_text(value)
    for _, text in items:
        if _norm_text(text) == normalized:
            return text
    return None


def _expand_node_brief_refs(node: dict, items: list[tuple[int, str]], *,
                            strict_text: bool) -> None:
    refs = _slice_brief_refs(node)
    if not refs:
        return
    resolved = []
    for ref in refs:
        text = _resolve_brief_ref(ref, items)
        if text:
            resolved.append(text)
        elif strict_text and node.get("brief_refs") is not None:
            sid = node.get("logical_step_id") or node.get("step_id") or node.get("id")
            raise ConflictError(
                f"{sid or 'step'} brief_refs 引用 {ref!r} 不在已确认简报中，"
                "请使用验收原文或对应的有效序号")
    if resolved:
        node["acceptance"] = _merge_unique(node.get("acceptance"), resolved)


def _tree_has_brief_refs(tree: dict) -> bool:
    def node_has(node) -> bool:
        if not isinstance(node, dict):
            return False
        if _slice_brief_refs(node):
            return True
        loop = node.get("loop")
        if isinstance(loop, dict):
            if _slice_brief_refs(loop):
                return True
            if any(node_has(child) for child in _as_list(loop.get("body"))):
                return True
        return False

    for step in _as_list(tree.get("steps") or tree.get("children")):
        if node_has(step):
            return True
    loop = tree.get("loop")
    if isinstance(loop, dict):
        if _slice_brief_refs(loop):
            return True
        for phase in LOOP_HINT_PHASES:
            if node_has(loop.get(phase)):
                return True
    return False


def _expand_risk_controls(tree: dict, risks: list[str]) -> None:
    """Bind each confirmed risk to an executable step, including loop bodies."""
    pending = set(range(1, len(risks) + 1))
    for node in _exit_criteria_nodes(tree):
        controls = node.get("risk_controls", [])
        if not isinstance(controls, list):
            raise ConflictError("risk_controls must be a list")
        for control in controls:
            ref = control.get("risk_ref") if isinstance(control, dict) else None
            if type(ref) is not int or not 1 <= ref <= len(risks):
                raise ConflictError(f"risk_controls.risk_ref {ref!r} out of range (1..{len(risks)})")
            for key in ("trigger", "action", "residual"):
                value = control.get(key)
                if not isinstance(value, str) or not value.strip():
                    raise ConflictError(f"risk_controls R{ref} requires {key}")
            line = (f"[R{ref}] {risks[ref-1]} · 触发条件 {control['trigger'].strip()} "
                    f"· 处置 {control['action'].strip()} · 剩余风险 {control['residual'].strip()}")
            instructions = str(node.get("instructions") or "")
            if line not in instructions:
                node["instructions"] = (instructions + "\n" + line).strip()
            pending.discard(ref)
    if pending:
        raise ConflictError(
            "strict 简报风险尚未落实到执行步骤 " + "、".join(f"R{i}" for i in sorted(pending))
            + "。在相关步骤 risk_controls 中填写 risk_ref、trigger、action、residual")


def expand_brief_refs(conn: sqlite3.Connection, task_id: str | None,
                      tree: dict, *, brief: dict | None = None,
                      strict_text: bool = False) -> dict:
    """把节点 ``brief_refs`` 序号展开为当前已确认简报的验收原文。

    展开在覆盖/D11 检查之前执行并就地写回树（调用方落库），去重后追加到该节点
    ``acceptance``。静态步骤、step-level loop 头与 body、旧顶层 loop 阶段都处理；
    序号越界或任务没有已确认简报时拒绝，绝不静默跳过。
    """
    if not isinstance(tree, dict):
        return tree
    if brief is None:
        from .. import clarification as clarification_service
        brief = (clarification_service.confirmed_brief(conn, task_id)
                 if task_id else None)
    if not brief:
        if _tree_has_brief_refs(tree):
            raise ConflictError(
                "brief_refs cannot be resolved: the task has no confirmed brief")
        return tree
    if brief.get("risk_review_version") == 1:
        _expand_risk_controls(tree, brief["risks"])
    items = brief_acceptance_items(brief)
    if not items:
        if _tree_has_brief_refs(tree):
            raise ConflictError(
                "brief_refs cannot be resolved: the confirmed brief has no acceptance")
        return tree

    def walk(step) -> None:
        if not isinstance(step, dict):
            return
        _expand_node_brief_refs(step, items, strict_text=strict_text)
        loop = step.get("loop")
        if isinstance(loop, dict):
            _expand_node_brief_refs(loop, items, strict_text=strict_text)
            for child in _as_list(loop.get("body")):
                walk(child)

    for step in _as_list(tree.get("steps") or tree.get("children")):
        walk(step)
    loop = tree.get("loop")
    if isinstance(loop, dict):
        for phase in LOOP_HINT_PHASES:
            spec = loop.get(phase)
            if isinstance(spec, dict):
                _expand_node_brief_refs(spec, items, strict_text=strict_text)
    return tree


def _node_role(node: dict) -> str:
    return str(node.get("role") or node.get("role_slug") or "").strip()


def _node_verifier_role(node: dict) -> str:
    """Canonical/legacy verifier declaration on a step.

    ``verifier_role`` is the canonical workflow-layer name; ``reviewer`` and
    ``verifier`` remain accepted aliases on concrete definitions. Template v2
    drafts compile ``verifier_meeple`` into ``reviewer``.
    """
    for key in ("verifier_role", "reviewer", "verifier"):
        value = str(node.get(key) or "").strip()
        if value:
            return value
    return ""


def _is_structural_verifier(node: dict) -> bool:
    """结构信号：decision kind；gate 且有 reviewer；显式 verifier_role。"""
    if str(node.get("kind") or "task") == "decision":
        return True
    if _node_verifier_role(node):
        return True
    return bool(node.get("gate") and str(node.get("reviewer") or "").strip())


def _is_static_slice_verifier(node: dict) -> bool:
    """Expanded legacy static-slice verify/decision rows carry ``slice_key``.

    ``_expand_slices`` already enforces ``verify_role != execute_role`` and
    ``decision_role != execute/fix``; the node's own role is its verifier role.
    """
    sid = str(node.get("id") or "")
    if not node.get("slice_key"):
        return False
    return (sid.endswith(".verify") or sid.endswith(".verify2")
            or sid.endswith(".decide"))


def _legacy_loop_verifier_role(node: dict, label: str, tree: dict) -> str:
    if not label.startswith("loop."):
        return ""
    loop = tree.get("loop")
    if not isinstance(loop, dict):
        return ""
    execute = loop.get("execute")
    execute_role = ""
    if isinstance(execute, dict):
        execute_role = str(execute.get("role") or execute.get("role_slug")
                           or "").strip()
    role = _node_role(node)
    if role and role != execute_role:
        return role
    return ""


def _slice_executor_roles(node: dict, by_id: dict) -> set[str]:
    """Executor roles of the same legacy static slice (execute/fix rows)."""
    slice_key = str(node.get("slice_key") or "")
    if not slice_key:
        return set()
    roles: set[str] = set()
    for other in by_id.values():
        if str(other.get("slice_key") or "") != slice_key:
            continue
        sid = str(other.get("id") or "")
        rel = sid[len(slice_key):].lstrip(".") if sid.startswith(slice_key) else sid
        if rel.startswith("execute") or rel == "fix":
            role = _node_role(other)
            if role:
                roles.add(role)
    return roles


def _dependency_implementer_roles(node: dict, by_id: dict) -> set[str]:
    """Roles of upstream dependency nodes that are not themselves verifiers."""
    roles: set[str] = set()
    seen: set[str] = set()
    stack = [str(dep) for dep in _as_list(node.get("depends_on"))]
    while stack:
        sid = stack.pop()
        if sid in seen:
            continue
        seen.add(sid)
        dep = by_id.get(sid)
        if dep is None:
            continue
        if not _is_structural_verifier(dep) and not _is_static_slice_verifier(dep):
            role = _node_role(dep)
            if role:
                roles.add(role)
        stack.extend(str(x) for x in _as_list(dep.get("depends_on")))
    return roles


def _verifier_problem(node: dict, label: str, tree: dict,
                      by_id: dict) -> str | None:
    """Return why ``node`` is not an independent AI verifier (None = ok)."""
    from .. import roles as roles_service

    node_role = _node_role(node)
    verifier = _node_verifier_role(node)
    legacy = _legacy_loop_verifier_role(node, label, tree)
    is_static = _is_static_slice_verifier(node)
    if not verifier:
        if legacy:
            verifier = legacy
        elif is_static:
            verifier = node_role
            if not verifier:
                return "missing independent verifier_role (no verifier role)"
            executors = _slice_executor_roles(node, by_id)
            if verifier in executors:
                return (f"verifier_role {verifier!r} equals the slice executor "
                        "role")
        else:
            return (
                "missing independent verifier_role; declare `verifier_role` "
                "(template: `verifier_meeple`) different from the executor")
    if not verifier:
        return "missing independent verifier_role"
    if (node_role and verifier == node_role
            and not is_static and not legacy):
        return (f"verifier_role {verifier!r} equals the step executor role "
                f"{node_role!r}")
    if verifier in roles_service.RESERVED_SLUGS:
        return (f"verifier_role {verifier!r} is a natural person/system actor, "
                "not an independent AI Role")
    if (not is_static and not legacy
            and verifier in _dependency_implementer_roles(node, by_id)):
        return (f"verifier_role {verifier!r} is an executor role of an upstream "
                "implementation step")
    return None


def _node_lands_acceptance(node: dict, label: str, tree: dict,
                           by_id: dict) -> tuple[bool, str | None]:
    """Whether a covering node is a valid independent verification landing."""
    explicit = bool(_node_verifier_role(node))
    legacy = bool(_legacy_loop_verifier_role(node, label, tree))
    static = _is_static_slice_verifier(node)
    structural = _is_structural_verifier(node)
    try:
        signal = _text_hint_signal(node)
    except ConflictError:
        if explicit or legacy or static:
            signal = None
        else:
            raise
    if not (explicit or legacy or static or structural
            or signal in ("verify", "decide")):
        return False, "not a verification or decision node"
    problem = _verifier_problem(node, label, tree, by_id)
    if problem is not None:
        return False, problem
    if not explicit and not legacy and not static:
        disallowed = _text_candidate_disallowed(node, by_id)
        if disallowed:
            return False, disallowed
    return True, None


def _text_hint_signal(node: dict) -> str | None:
    """id/title/role 文本提示：只作兜底；实现+验证/决策同时命中视为歧义。"""
    hints = _phase_hints(node)
    implement = "implement" in hints
    verify = "verify" in hints
    decide = "decide" in hints
    if implement and (verify or decide):
        node_id = str(node.get("id") or "").strip()
        title = str(node.get("title") or "").strip()
        label = " / ".join(part for part in (node_id, title) if part) or "?"
        raise ConflictError(
            f"brief verification: node «{label}» text is ambiguous — it matches "
            "both implement and verify/decision hints. Rename it to state one role "
            "(for example, a separate implementation step and verification step).")
    if decide:
        return "decide"
    if verify:
        return "verify"
    return None


def _verification_candidates(tree: dict) -> tuple[list[tuple[dict, bool, str]], dict]:
    """收集可承接任务级验收的节点：(node, structural, label)。

    只收静态步骤（含循环后的最终 verify/decision）与旧顶层 loop 的
    verify/verify2/decide 阶段。step-level loop 头、loop body 与 plan_slices
    只承接本轮/本片要求，不参与任务级验收落点。
    """
    candidates: list[tuple[dict, bool, str]] = []
    by_id: dict[str, dict] = {}
    for step in _as_list(tree.get("steps") or tree.get("children")):
        if not isinstance(step, dict):
            continue
        sid = str(step.get("id") or "")
        if sid:
            by_id[sid] = step
        if isinstance(step.get("loop"), dict):
            continue
        if str(step.get("kind") or "task") == "plan_slices":
            continue
        label = sid or str(step.get("title") or "?")
        candidates.append((step, _is_structural_verifier(step), label))
    loop = tree.get("loop")
    if isinstance(loop, dict):
        for phase in _LEGACY_VERIFY_PHASES:
            spec = loop.get(phase)
            if isinstance(spec, dict):
                candidates.append((spec, True, f"loop.{phase}"))
    return candidates, by_id


def _dependency_roles(node: dict, by_id: dict) -> set[str]:
    roles: set[str] = set()
    for dep in _as_list(node.get("depends_on")):
        dep_node = by_id.get(str(dep))
        if dep_node is not None:
            role = _node_role(dep_node)
            if role:
                roles.add(role)
    return roles


def _text_candidate_disallowed(node: dict, by_id: dict) -> str | None:
    """文本候选的必要条件：角色存在且不同于所有依赖节点角色。

    角色不同本身不产生候选；只有已经通过文本提示识别为验证节点的候选才检查。
    返回错误原因（None 表示通过）。
    """
    role = _node_role(node)
    if not role:
        return "it has no role, so role separation cannot be established"
    dep_roles = _dependency_roles(node, by_id)
    if role in dep_roles:
        return (f"its role {role!r} is the same as a dependency role; role "
                "separation is required for text-hint verification candidates")
    return None


def _deferred_is_specific(reason: str) -> bool:
    normalized = _norm_text(reason)
    return not any(marker in normalized for marker in _DEFERRED_BOILERPLATE)


def _deferred_match(deferred: list[dict], index: int, text: str) -> dict | None:
    normalized = _norm_text(text)
    return next((entry for entry in deferred
                 if entry["ref"] in (text, str(index))
                 or _norm_text(entry["ref"]) == normalized), None)


def _landing_failures(items: list[tuple[int, str]], tree: dict, *,
                      strict: bool = True) -> list[str]:
    """返回未落地的验收（可读字符串）；歧义文本节点在严格模式下抛错。

    每条任务级验收必须落在一个带独立 ``verifier_role``（≠执行者）的验证/
    决策步骤上；只声明在实现步骤、缺少 verifier_role、或 verifier 与执行者
    相同都算未落地。
    """
    candidates, by_id = _verification_candidates(tree)
    failures: list[str] = []
    for index, text in items:
        covering = [
            (node, structural, label)
            for node, structural, label in candidates
            if _node_covers(node, text, index)
        ]
        landed = False
        reasons: list[str] = []
        for node, _structural, label in covering:
            try:
                ok, problem = _node_lands_acceptance(
                    node, label, tree, by_id)
            except ConflictError:
                if strict:
                    raise
                continue
            if ok:
                landed = True
                break
            if problem:
                reasons.append(f"{label}: {problem}")
        if landed:
            continue
        if reasons:
            detail = " (" + "; ".join(dict.fromkeys(reasons)) + ")"
        elif covering:
            detail = " (declared by a node that is not an independent verifier)"
        else:
            detail = " (no step declares this acceptance)"
        failures.append(f"#{index} {text}{detail}")
    return failures


def _has_any_verification_candidate(tree: dict) -> bool:
    candidates, by_id = _verification_candidates(tree)
    for node, structural, label in candidates:
        if structural:
            return True
        try:
            signal = _text_hint_signal(node)
        except ConflictError:
            continue
        if signal and _text_candidate_disallowed(node, by_id) is None:
            return True
    return False


def _has_independent_ai_verifier(tree: dict) -> bool:
    """True when the workflow declares at least one independent AI verifier."""
    candidates, by_id = _verification_candidates(tree)
    for node, _structural, label in candidates:
        structural = _is_structural_verifier(node)
        static = _is_static_slice_verifier(node)
        if not (structural or static):
            try:
                signal = _text_hint_signal(node)
            except ConflictError:
                continue
            if signal not in ("verify", "decide"):
                continue
        if _verifier_problem(node, label, tree, by_id) is not None:
            continue
        explicit = bool(_node_verifier_role(node))
        legacy = bool(_legacy_loop_verifier_role(node, label, tree))
        if not (explicit or legacy or static):
            if _text_candidate_disallowed(node, by_id):
                continue
        return True
    return False


def enforce_brief_verification(conn: sqlite3.Connection, task_id: str | None,
                               tree: dict) -> None:
    """已确认简报的每条验收必须落在可机械识别的 verify/decide 节点上（D11）。

    与 ``enforce_brief_coverage`` 的匹配语义独立：覆盖回答「有没有节点声明」，
    这里回答「节点是不是验证/决策、是不是任务级落点」。`deferred` 仍可豁免，
    但只接受具体的范围/依赖理由；human 的覆盖知会标记可绕过并写 ledger。
    """
    if not isinstance(tree, dict) or not task_id:
        return
    from .. import clarification as clarification_service
    brief = clarification_service.confirmed_brief(conn, task_id)
    try:
        row = conn.execute(
            "SELECT workflow_weight FROM tasks WHERE id=?",
            (task_id,)).fetchone()
    except sqlite3.OperationalError:
        row = None
    task_weight = str(
        (row["workflow_weight"] if row is not None else "") or ""
    ).strip().lower()
    weight = task_weight or str(
        tree.get("weight") or (brief or {}).get("weight") or "").strip().lower()
    def _require_standard_verifier() -> None:
        if weight not in ("standard", "strict"):
            return
        if _has_independent_ai_verifier(tree):
            return
        raise ConflictError(
            f"{weight} workflow requires independent AI verifier coverage: add "
            "a verification/decision step with `verifier_role` (or legacy "
            "`reviewer` / template `verifier_meeple`) different from its "
            "executor role before validation")

    if not brief:
        _require_standard_verifier()
        return
    items = brief_acceptance_items(brief)
    if not items:
        _require_standard_verifier()
        return
    # 调用方通常在覆盖检查前已展开；这里保证直接调用 revision/审批路径也成立。
    expand_brief_refs(conn, task_id, tree, brief=brief)
    deferred = _definition_deferred(tree)
    acknowledged = tree.get("brief_coverage_acknowledged") is True
    if acknowledged:
        uncovered = _landing_failures(items, tree, strict=False)
        if uncovered:
            from .. import ledger
            ledger.emit(
                conn, "brief.verification_bypassed", task_id=task_id,
                actor_type="human", actor="human",
                payload={"check": "brief.verification", "uncovered": uncovered})
        return

    uncovered: list[str] = []
    for index, text in items:
        failures = _landing_failures([(index, text)], tree)
        if not failures:
            continue
        entry = _deferred_match(deferred, index, text)
        if entry is not None:
            if not entry["reason"]:
                raise ConflictError(
                    f"brief verification: acceptance #{index} «{text}» is deferred "
                    "without a reason; state why it is genuinely out of scope")
            if not _deferred_is_specific(entry["reason"]):
                raise ConflictError(
                    f"brief verification: acceptance #{index} «{text}» is deferred "
                    "with «最终人工评审承担»-style boilerplate. Deferred means the "
                    "workflow genuinely does not do the item; give a specific scope "
                    "or dependency reason")
            continue
        uncovered.append(failures[0])
    if not uncovered:
        _require_standard_verifier()
        return
    strength = " (standard/strict requires an independent AI verifier)" if weight in (
        "standard", "strict") else ""
    message = (
        "brief verification: confirmed brief acceptance is not landed on a "
        "step with an independent verifier_role" + strength + ": "
        + "; ".join(uncovered)
        + ". Each task-level acceptance must appear in the acceptance of a static "
          "verification/decision step that declares `verifier_role` (or legacy "
          "`reviewer`, template `verifier_meeple`) different from its executor role; "
          "`kind=decision`, `gate` with a `reviewer`, and legacy loop "
          "`verify`/`verify2`/`decide` phases are recognized structurally. Loop-level "
          "acceptance and loop body nodes may carry only cycle/slice requirements, "
          "not task-level acceptance. A root-level `deferred` entry is exempt only "
          "with a specific scope reason.")
    if not _has_any_verification_candidate(tree):
        message += (
            " This flat/light workflow has no verification node: add a static "
            "`kind=decision` step with an independent verifier_role, or a static "
            "`gate` step with a `reviewer`.")
    raise ConflictError(message)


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
    # Preserve the Split Plan fields the consumer loop needs (materials and
    # Logical Step order/metadata). ``_loop_cycle_specs`` only normalizes the
    # legacy cycle identity fields; dropping the rest silently orphaned the
    # runtime plan from canonical persistence (#495 follow-up).
    by_key = {
        str(item.get("key") or item.get("cycle_key") or item.get("id") or "").strip(): item
        for item in raw if isinstance(item, dict)
    }
    for cycle in cycles:
        source = by_key.get(str(cycle.get("key") or ""))
        if source is None:
            continue
        for field in ("materials", "slice_order", "logical_steps",
                      "entry_logical_step_id", "role_overrides"):
            if field in source and source.get(field) is not None:
                cycle[field] = copy.deepcopy(source[field])
    return cycles, None


def validate_role_coverage(conn: sqlite3.Connection, task_id: str | None,
                           definition: dict) -> None:
    """切片类 workflow 必须让任务绑定的每个角色都参与。

    角色分配是 planner（Cindy）的专属职责；运行期切片计划不能新增/切换角色，
    这条校验也防止 planner 在 loop 模板里静默漏掉某个已绑定角色。
    """
    if not task_id:
        return
    _validate_issue_board(conn, task_id, definition)
    from .. import tasks as tasks_service
    assignees = tasks_service.roster_roles(conn, task_id)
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
    from .. import clarification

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
    from .. import template_workflow
    from ..quality_reviews import validate_plan_refs
    validate_plan_refs(conn, task_id, definition)
    if template_workflow.is_template_draft(definition):
        template_workflow.compile_workflow_draft(
            conn, definition, source_task=task_id, created_by="system",
            require_subagent_decisions=require_subagent_decisions,
            enforce_role_coverage=False)
        return
    from .. import workflow_quality
    workflow_quality.validate(conn, definition)
    reject_legacy_cycle_sources(definition)
    definition = normalize_definition(conn, definition)
    validate_accepts_task_definition(definition)
    reject_legacy_top_level_loop(conn, task_id, definition)
    # Validate structural/loop rules first; the Evidence Contract check on the
    # unexpanded (logical step / static slice) layer runs last so existing
    # actionable errors keep priority.
    contract_definition = definition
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
    from .. import evidence_contract
    evidence_contract.validate_definition_contracts(
        conn, task_id, contract_definition)
