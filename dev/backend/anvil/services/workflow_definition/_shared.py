"""定义层共享常量与低层 helper：无内部子模块依赖（兼容门面 re-export）。"""
from __future__ import annotations

import re
import sqlite3
from ...definition_schema import (
    entry_texts,
)
from ...util import (
    ConflictError,
)
from .. import definition_contract, ledger
from ..subagent_hint import _role_runtime_id
from ..workflow_common import (
    logger,
)


def _as_list(value) -> list:
    return list(value) if isinstance(value, (list, tuple)) else []


def _hint_flag(value, where: str) -> int:
    """subagent_hint 只接受 JSON bool（内部生成步骤也允许 0/1）。"""
    return definition_contract.parse_hint_flag(value, where=where)


def _insert_workflow_step_row(conn: sqlite3.Connection, row: dict) -> None:
    """Insert one ``workflow_steps`` row from a column-dict.

    Lets callers merge the DefinitionContract metadata projection without
    maintaining positional INSERT column lists.
    """
    columns = list(row)
    conn.execute(
        "INSERT INTO workflow_steps ("
        + ", ".join(columns) + ") VALUES ("
        + ",".join("?" for _ in columns) + ")",
        tuple(row[column] for column in columns),
    )


# ---- loop body 审核/证据元数据 -------------------------------------------
#
# loop 展开会重建 body 步骤；展开前必须先把 decision/evidence 元数据规范化并
# 校验，否则非法值会被静默丢弃/落到默认值。校验/归一化规则唯一 owner 是
# ``services.definition_contract``；这里只做旧 ConflictError 文案适配。


def _loop_body_issue_conflict(where: str, issue: dict) -> ConflictError:
    code = issue["code"]
    raw = issue.get("value")
    reason = issue.get("reason")
    index = issue.get("index")
    if code == "invalid_gate":
        return ConflictError(f"{where}.gate must be a boolean")
    if code == "loop_body_gate":
        return ConflictError(
            f"{where}: loop body steps cannot set gate=true; human gates belong "
            "on static steps (the final task review covers human acceptance)")
    if code == "invalid_decision_authority":
        if reason == "not_string":
            return ConflictError(f"{where}.decision_authority must be a string")
        return ConflictError(
            f"{where}: invalid decision_authority {raw!r}; expected "
            "ai|human|joint")
    if code == "invalid_risk_level":
        if reason == "not_string":
            return ConflictError(
                f"{where}.risk_level must be normal|high|critical")
        return ConflictError(
            f"{where}: invalid risk_level {raw!r}; expected "
            "normal|high|critical")
    if code == "invalid_reversible":
        return ConflictError(f"{where}.reversible must be a boolean")
    if code == "invalid_evidence_required":
        return ConflictError(f"{where}.evidence_required must be a boolean")
    if code == "invalid_escalate":
        if reason == "not_list":
            return ConflictError(
                f"{where}.escalate must be a list of strings")
        return ConflictError(
            f"{where}.escalate[{index}] must be a non-empty string")
    if code == "invalid_decision_options":
        return ConflictError(f"{where}.decision_options must be a list")
    if code == "invalid_decision_option":
        if reason == "not_object":
            return ConflictError(
                f"{where}.decision_options[{index}] must be an object")
        return ConflictError(
            f"{where}.decision_options[{index}].decision must be "
            "approve|reject|escalate")
    if code == "invalid_decision_question":
        return ConflictError(f"{where}.decision_question must be a string")
    if code == "invalid_scope_paths":
        if reason == "not_list":
            return ConflictError(
                f"{where}.scope_paths must be a list of strings")
        return ConflictError(
            f"{where}.scope_paths[{index}] must be a non-empty string")
    if code == "invalid_subagent_hint":
        return ConflictError(
            f"{where}.subagent_hint must be a JSON boolean (true|false)")
    if code == "accepts_task_loop_body":
        return ConflictError(
            f"{where}: accepts_task is not allowed inside a loop body")
    if code == "accepts_task_boolean":
        return ConflictError(f"{where}.accepts_task must be a boolean")
    if code == "accepts_task_requires_decision":
        return ConflictError(
            f"{where}: accepts_task requires a decision step")
    if code == "accepts_task_authority":
        return ConflictError(
            f"{where}: accepts_task requires human or joint authority")
    if code == "ai_gate":
        return ConflictError(f"{where}: a gate cannot use ai authority")
    if code == "decision_gate_conflict":
        return ConflictError(
            f"{where}: decision step cannot be a human gate")
    if code == "ai_irreversible_decision":
        return ConflictError(
            f"{where}: irreversible decisions cannot use ai authority")
    if code == "ai_critical_decision":
        return ConflictError(
            f"{where}: critical-risk decisions cannot use ai authority")
    return ConflictError(f"{where}: {issue['message']}")


def _loop_body_metadata(spec: dict, *, where: str) -> dict:
    """校验并归一化 loop body 步骤上的 decision/evidence 元数据。

    返回可复制到展开行（以及运行时 workflow_steps 行）的稳定字段。规则唯一
    owner 是 ``definition_contract``；非法值直接 ``ConflictError``，不静默降级；
    loop body 不允许 ``gate:true``（人工门禁放在静态步骤，最终 task review
    承担 human 审核）。
    """
    if not isinstance(spec, dict):
        raise ConflictError(f"{where} must be an object")
    is_loop_node = isinstance(spec.get("loop"), dict)
    kind = str(spec.get("kind") or "task").strip()
    if not is_loop_node and kind not in ("task", "decision"):
        raise ConflictError(f"{where}: kind must be task or decision")
    result = definition_contract.check_metadata(
        spec,
        kind="task" if is_loop_node else kind,
        in_loop_body=True,
        label=where,
        path=where,
    )
    if result.issues:
        raise _loop_body_issue_conflict(where, result.issues[0])
    values = result.values
    return {
        "decision_authority": values["decision_authority"],
        "risk_level": values["risk_level"],
        "reversible": values["reversible"],
        "escalate": values["escalate"],
        "decision_question": values["decision_question"],
        "decision_options": values["decision_options"],
        "scope_paths": values["scope_paths"],
        "subagent_hint": 1 if values["subagent_hint"] else 0,
        "evidence_required": values["evidence_required"],
    }


def _validate_loop_body_tree(step: dict, *, where: str) -> None:
    """递归校验一个 step 的 loop.body（含嵌套 loop）元数据。"""
    if not isinstance(step, dict):
        return
    loop = step.get("loop")
    if not isinstance(loop, dict):
        return
    body = loop.get("body")
    if not isinstance(body, list):
        return
    for index, spec in enumerate(body):
        if not isinstance(spec, dict):
            continue
        spec_where = f"{where}.loop.body[{index}]"
        _loop_body_metadata(spec, where=spec_where)
        _validate_loop_body_tree(spec, where=spec_where)


def validate_loop_body_metadata_tree(definition: dict, *,
                                     where: str = "definition") -> None:
    """展开前校验定义中所有 loop body 的 decision/evidence 元数据。"""
    if not isinstance(definition, dict):
        return
    steps = definition.get("steps")
    if not isinstance(steps, list):
        steps = definition.get("children")
    if not isinstance(steps, list):
        return
    for index, step in enumerate(steps):
        if isinstance(step, dict):
            _validate_loop_body_tree(step, where=f"{where}.steps[{index}]")


def _validated_verifier(conn: sqlite3.Connection, verifier: object,
                        executor: str | None, *, where: str) -> str | None:
    """Verifier/reviewer must be a real, enabled, non-reserved Role.

    Duty separation is a server invariant: the verifier may not be the same
    Role as the executor, and `human`/`system`/`workflow` are actors, not
    schedulable Roles.
    """
    from .. import roles as roles_service

    slug = str(verifier or "").strip()
    if not slug:
        return None
    if slug in roles_service.RESERVED_SLUGS:
        raise ConflictError(
            f"{where}: verifier {slug} is a natural person/system actor, not a Role")
    role = roles_service.get(conn, slug)
    if role is None:
        raise ConflictError(f"{where}: verifier {slug} does not exist")
    if not role.get("enabled", True):
        raise ConflictError(f"{where}: verifier {slug} is disabled")
    if roles_service.is_onboarding(conn, slug):
        raise ConflictError(
            f"{where}: onboarding assistant cannot act as verifier")
    executor_slug = str(executor or "").strip()
    if executor_slug and slug == executor_slug:
        raise ConflictError(
            f"{where}: verifier must differ from executor ({executor_slug})")
    return slug


def _runtime_supports_subagents(conn: sqlite3.Connection,
                                role_slug: str | None) -> bool:
    """能力门唯一 owner 在 ``subagent_hint``：DB capabilities → YAML 定义。"""
    from .. import subagent_hint

    return subagent_hint.supports_subagents_for_role(conn, role_slug)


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


# ---- loop schema v2（issue #66）：kind / roles / 显式 body ----------------
#
# schema_version=2 的新定义里，每个 step-level loop 必须声明 kind、roles
# 与由规划者按任务设计的 body；服务端不再按 kind 生成默认阶段序列。
# 下列默认阶段常量仅为旧模板/兼容路径保留，规划路径不得使用。
# 没有 schema_version（或 =1）的旧定义完全保持原行为。

LOOP_V2_KINDS = ("delivery", "verification", "integration", "refactor")

# kind → 历史默认 body 阶段：(id, 标题, step kind, 依赖)。兼容保留，勿用于新规划。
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


REFACTOR_CYCLE_PHASES = ("expand", "migrate", "contract")


# 硬上限（issue #68 / T11）：只对 schema_version>=2 生效。旧定义保持既有
# 行为——body≥1、cycles 可为字符串、嵌套上限 MAX_LOOP_DEPTH=3。
LOOP_V2_MAX_TOP_LEVEL = 3
LOOP_V2_MAX_DEPTH = 2          # 顶层 loop 记为第 1 层
LOOP_V2_BODY_MIN = 2
LOOP_V2_BODY_MAX = 6
LOOP_V2_MAX_CYCLES = 50
LOOP_V2_MAX_EXPANDED_SLICES = 200


def _has_step_loop(definition: dict) -> bool:
    """definition 是否含 step 级 loop（与顶层 plan_slices+loop 模板不同）。"""
    steps = definition.get("steps") or definition.get("children") or []
    return any(isinstance(step, dict) and isinstance(step.get("loop"), dict)
               for step in steps)


# 嵌套 loop 的最大层数（顶层 loop 记为第 1 层）。超过上限直接拒绝，避免
# 展开规模失控和递归栈问题。
MAX_LOOP_DEPTH = 3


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
    "审查", "审计", "审核",
)
_FIX_HINTS = (
    "fix", "repair", "remediat", "rework", "修复", "返工", "补证",
)
_IMPLEMENT_HINTS = (
    "implement", "impl", "build", "dev", "code", "develop", "write",
    "deliver", "scope", "design", "create", "setup", "add", "refactor",
    "实现", "开发", "编码", "编写", "交付", "设计", "搭建", "重构",
)


def _phase_hints(node: dict) -> set[str]:
    """id/title/role 文本命中的语义阶段（decide/verify/fix/implement）。

    这是启发式信号：loop 反模式识别与验收落点的文本兜底共用同一套提示词，
    避免两处各写一份子串匹配。
    """
    text = " ".join(
        str(node.get(key) or "")
        for key in ("id", "title", "role", "role_slug")
    ).lower()
    hints: set[str] = set()
    if any(hint in text for hint in _DECIDE_HINTS):
        hints.add("decide")
    if any(hint in text for hint in _VERIFY_HINTS):
        hints.add("verify")
    if any(hint in text for hint in _FIX_HINTS):
        hints.add("fix")
    if any(hint in text for hint in _IMPLEMENT_HINTS):
        hints.add("implement")
    return hints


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


LOOP_PHASES = ("execute", "verify", "fix", "verify2", "decide")


LOOP_HINT_PHASES = ("scope", *LOOP_PHASES)


# 存量模板（升级前发布/已落库的 workflow 定义）可能让 decide 与 verify 共用角色。
# 这类定义只能由服务端在套用旧模板 / 重启旧 workflow 时放行；新的 loop 模板
# 必须显式分离角色，避免同一角色自判。放行后 decide 步骤走 stage 槽。
LEGACY_EQUAL_ROLE_MARKER = "legacy_equal_decide_verify"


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


# ---- plan gate：Brief 覆盖矩阵与评审包 ------------------------------------

_PATHISH_RE = re.compile(r"[/*\\]")


def _slice_brief_refs(raw_slice: dict) -> list[str]:
    for key in ("brief_refs", "covers", "addresses", "verifies", "coverage"):
        if raw_slice.get(key) is not None:
            return [str(x).strip() for x in _as_list(raw_slice.get(key))
                    if str(x).strip()]
    return []
