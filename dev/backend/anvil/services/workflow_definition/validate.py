"""定义校验：brief 覆盖矩阵、角色覆盖、plan payload 与运行时 cycle 校验。"""
from __future__ import annotations

import sqlite3
from ...util import (
    ConflictError,
)
from ._shared import (
    _as_list, _has_step_loop, _slice_brief_refs,
)
from .loop import (
    _loop_cycle_specs, _require_loop_subagent_decisions, _validate_loop,
    expand_step_loops,
)
from .normalize import (
    _plan_steps, normalize_definition,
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
