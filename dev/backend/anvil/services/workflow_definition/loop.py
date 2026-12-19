"""step 级 loop 展开与 loop（kind/placement/limits/subagent）校验。"""
from __future__ import annotations

import sqlite3
from ...util import (
    ConflictError, jloads,
)
from ...workflow_limits import UNLIMITED_REWORK
from ._shared import (
    _as_list, _consumer_from_step, _effective_hint, _entry_list,
    _is_v2_definition, _loop_body_metadata, _phase_hints,
    _validated_verifier, _validate_loop_body_tree,
)
from ._shared import (
    CYCLE_REQUIREMENTS_HEADER, LEGACY_EQUAL_ROLE_MARKER, LOOP_HINT_PHASES,
    LOOP_V2_MAX_EXPANDED_SLICES, MAX_LOOP_DEPTH, SLICE_ID_RE,
)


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


def _loop_body_specs(conn: sqlite3.Connection, loop: dict,
                     loop_id: str) -> tuple[dict[str, dict], list[str]]:
    """校验 loop.body 的一层：非空、id 唯一、角色合法、依赖可解析且无环。

    body step 自身也可以声明 loop（嵌套 loop）；它的 body/角色由递归展开时
    继续校验，这一层只校验 id 与依赖关系。
    """
    from .. import roles as roles_service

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
        _loop_body_metadata(
            spec, where=f"loop {loop_id}: body step {bid}")
        if isinstance(spec.get("loop"), dict):
            _validate_loop_body_tree(
                spec, where=f"loop {loop_id}: body step {bid}")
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
            _validated_verifier(
                conn, spec.get("verifier_role") or spec.get("reviewer"),
                role, where=f"loop {loop_id}: body step {bid}")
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
            # 显式 blocked_by 只声明 cycle 之间的额外阻塞；loop 自身的外部
            # 依赖（如上游 S1 切片计划）始终保留。空列表 = 无额外阻塞，
            # 不是“放弃外部依赖”。
            cycle_deps = [coord(blocker, terminal)
                          for blocker in blockers
                          for terminal in terminals_by_cycle[blocker]]
        elif previous_cycle_key is None or concurrency == "parallel":
            # 未写 blocked_by 且并行/首个 cycle：没有额外 cycle 阻塞。
            cycle_deps = []
        else:
            # 未写 blocked_by 的串行默认：根等待前一个声明 cycle 的终止 slice。
            cycle_deps = [coord(previous_cycle_key, terminal)
                          for terminal in previous_terminals]
        # 去重但保持顺序：外部依赖在前，cycle 间依赖在后。
        cycle_root_deps = list(dict.fromkeys([*external_deps, *cycle_deps]))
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
                meta = _loop_body_metadata(
                    spec, where=f"loop {loop_id}: body step {bid}")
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
                    "reviewer": spec.get("verifier_role") or spec.get("reviewer"),
                    "contract": spec.get("contract"),
                    "on_reject": on_reject,
                    "max_rework": spec.get("max_rework", UNLIMITED_REWORK),
                    "evidence_required": meta["evidence_required"],
                    # 决策/证据元数据必须随 body step 复制到每个 cycle slice；
                    # 省略会静默回落为默认值并丢失显式 human/joint 审核语义。
                    "decision_authority": meta["decision_authority"],
                    "risk_level": meta["risk_level"],
                    "reversible": meta["reversible"],
                    "escalate": meta["escalate"],
                    "decision_question": meta["decision_question"],
                    "decision_options": meta["decision_options"],
                    "scope_paths": meta["scope_paths"],
                    "subagent_hint": meta["subagent_hint"],
                    # 设计/契约 body step 的 artifact spec 对该 loop 的每个 cycle
                    # slice 生效；不复制会在展开时被静默丢弃（#33）。
                    "artifact": spec.get("artifact"),
                    # 交付契约：body step 的 delivery 声明必须复制到每个 cycle 行。
                    "deliverables": spec.get("deliverables"),
                    # #501 Evidence Contract: carry the approved logical step
                    # contract projection into each expanded cycle slice.
                    **{key: spec.get(key) for key in (
                        "evidence_contract", "verification_contract")
                       if spec.get(key) is not None},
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
    from ..deliverables import uncarried_declarations

    missing = uncarried_declarations(
        [spec for spec in body.values()
         if not isinstance(spec.get("loop"), dict)],
        [row for row in expanded
         if row.get("loop_id") == loop_id and not row.get("loop_expanded")],
        source_id=lambda row: str(row.get("id") or ""),
        compiled_id=lambda row: str(row.get("body_step_id") or ""),
    )
    if missing:
        raise ConflictError(
            f"loop {loop_id} lost deliverable declarations for body step(s): "
            + ", ".join(sorted(set(missing))))
    return expanded


def _loop_step_phase(spec: dict) -> str:
    hints = _phase_hints(spec)
    for phase in ("decide", "verify", "fix", "implement"):
        if phase in hints:
            return phase
    return "other"


def _loop_cycle_signature(loop: dict) -> set[str]:
    """cycles 的粗粒度签名：显式 key 集合，或 artifact 引用。

    显式列表按 key 比较；同一 artifact 引用视为同一循环域（内容未展开前
    无法逐项比较）。用于发现两个平级 loop 是否覆盖同一批 cycle。
    """
    raw = loop.get("cycles")
    if isinstance(raw, dict):
        from_step = str(raw.get("from_step") or "").strip()
        if from_step:
            return {f"from_step:{from_step}"}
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
    # 展开后再次校验：保证展开行本身的 decision/gate 元数据仍合法（与
    # _plan_steps / 运行时落库同一口径），防止任何展开路径绕过校验。
    for row in expanded:
        if isinstance(row, dict) and row.get("slice_kind") == "loop_body":
            _loop_body_metadata(
                row, where=f"loop body step {row.get('id') or '?'}")
    _enforce_expanded_slice_budget(
        definition, expanded, where=f"definition.{steps_key}")
    return out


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
    from .. import roles as roles_service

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
        max_rework = int((loop.get("decide") or {}).get(
            "max_rework", UNLIMITED_REWORK))
    except (TypeError, ValueError):
        raise ConflictError("workflow loop.decide.max_rework must be an integer")
    if max_rework < UNLIMITED_REWORK:
        raise ConflictError(
            "workflow loop.decide.max_rework must be >= "
            f"{UNLIMITED_REWORK} (-1 = unlimited)")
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
        "首轮请把本 slice 细化后的准则写入 JSON 文件，并用"
        " `anvil task comment ... --criteria-file <criteria.json> \"准则已记录\"`"
        " 提交（系统内部存储并在看板展示；缺失只提醒，不阻断提交）。",
        "不要把 `anvil-slice-criteria` 块、内部命令或 JSON 原样写进评论/消息正文；"
        "可见正文只写接收方需要知道的结论、进展或请求。",
    ])
    return "\n".join(lines)


def _inject_cycle_requirements(instructions, block: str) -> str:
    """把迭代要求区块前置到 slice 指令；幂等。"""
    text = str(instructions or "").strip()
    if not block or CYCLE_REQUIREMENTS_HEADER in text:
        return text
    return block + ("\n\n" + text if text else "")


def reject_legacy_cycle_sources(definition: dict, *,
                                where: str = "workflow") -> None:
    """#473: new workflows must produce Cycles via a Split Planner runtime plan.

    Only workflows created through the new Template/Meeple chain
    (``meeple_role_binding``/``template`` marker) are subject to this rule.
    Legacy concrete workflows with static/artifact Cyclet lists remain
    read-compatible; a new loop step must reference its Split Planner producer
    (`cycles.from_step`) and reject static/explicit or artifact Cycle lists.
    """
    if not isinstance(definition, dict):
        return
    is_new = bool(definition.get("meeple_role_binding")
                  or isinstance(definition.get("template"), dict))
    if not is_new:
        return
    if isinstance(definition.get("loop"), dict):
        raise ConflictError(
            f"{where}: new workflows must not declare a top-level legacy loop; "
            "use a step-level Loop Step whose cycles come from a task-specific "
            "Split Planner runtime Cycle Split Plan (cycles.from_step)")
    steps = definition.get("steps") or definition.get("children") or []
    for step in steps if isinstance(steps, list) else []:
        if not isinstance(step, dict):
            continue
        loop = step.get("loop")
        if not isinstance(loop, dict):
            continue
        sid = str(step.get("id") or step.get("step_id") or "?").strip()
        raw = loop.get("cycles")
        if isinstance(raw, dict) and str(raw.get("from_step") or "").strip():
            continue
        source = (
            "artifact" if isinstance(raw, dict)
            else "static/explicit" if isinstance(raw, list)
            else "missing")
        raise ConflictError(
            f"{where}: loop {sid!r} declares {source} cycles; new workflows must "
            "produce Cycles via a task-specific Split Planner runtime Cycle Split "
            "Plan (cycles.from_step); static/artifact Cycle lists are legacy "
            "read-only compatibility")
