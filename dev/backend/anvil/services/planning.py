"""Cindy / planner 的 Roster 构建与 planner run 启动。

角色可能在建任务时已由 human 绑定。Cindy 必须基于 Roster 评估角色是否足够：
- 足够 → 产出 workflow 草案；
- 不足 → 产出 role_suggestion 草案，等待 human 审批。

planner run 的 prompt 以 `[anvil:plan]` 开头；`graph/nodes.py::_prompt_for_run`
据此避免把「已有 workflow 任务上的重规划 run」误判为 REPLY_PROTOCOL。
"""
from __future__ import annotations

import json
import sqlite3

from .. import config, run_status
from ..util import ConflictError, now_iso
from . import clarification as clarification_service
from . import ledger
from . import roles as roles_service
from . import runs as runs_service
from . import runtime as runtime_service
from . import subagent_hint
from . import tasks as tasks_service

PLAN_MARKER = "[anvil:plan]"


def _assignees(conn: sqlite3.Connection, task_id: str) -> list[str]:
    return tasks_service.roster_roles(conn, task_id)


def build_roster(conn: sqlite3.Connection, task_id: str,
                 assignees: list[str] | None = None) -> list[dict]:
    """构建规划用 Roster：能力、职责、运行时、负载、写权限、工具。"""
    if assignees is None:
        assignees = _assignees(conn, task_id)
    roster: list[dict] = []
    for slug in assignees:
        role = roles_service.get(conn, slug)
        if role is None:
            roster.append({"slug": slug, "display_name": slug, "missing": True})
            continue
        definition = role.get("definition") or {}
        runtime = definition.get("runtime") or {}
        runtime_id = runtime.get("id") if isinstance(runtime, dict) else runtime
        # 未显式绑定时，执行期回退系统默认 runtime；Roster 必须展示同一口径。
        effective_runtime = runtime_id or config.DEFAULT_RUNTIME
        runtime_row = runtime_service.get(conn, effective_runtime)
        concurrency = definition.get("concurrency") or {}
        max_parallel = concurrency.get("max_parallel") if isinstance(concurrency, dict) else None
        try:
            max_parallel = int(max_parallel) if max_parallel else None
        except (TypeError, ValueError):
            max_parallel = None
        active_runs = conn.execute(
            "SELECT COUNT(*) AS n FROM runs WHERE role_slug=? AND status IN "
            f"({run_status.sql_placeholders(run_status.ACTIVE_RUN_STATUSES)})",
            (slug, *run_status.ACTIVE_RUN_STATUSES),
        ).fetchone()["n"]
        workspace = definition.get("workspace") or {}
        repos = workspace.get("repos") if isinstance(workspace, dict) else []
        tools = roles_service.get_tools(conn, slug)
        roster.append({
            "slug": slug,
            "display_name": role.get("display_name") or slug,
            "description": definition.get("description") or "",
            "capabilities": definition.get("capabilities") or {},
            "working_mode": definition.get("working_mode") or "",
            "skill_description": definition.get("skill_description") or "",
            "responsibilities": definition.get("responsibilities") or [],
            "runtime": {
                "id": effective_runtime,
                "status": (runtime_row or {}).get("status") or "unknown",
                "supports_subagents":
                    subagent_hint.supports_subagents_for_runtime(
                        conn, effective_runtime),
            },
            "max_parallel": max_parallel,
            "active_runs": active_runs,
            "repos": list(repos or []),
            "skills": list(tools.get("skills") or []),
            "mcp": list(tools.get("mcp") or []),
        })
    return roster


def _repo_label(repo) -> str:
    """角色 workspace.repos 既支持 "repo-name"，也支持 {name, access} 对象。"""
    if isinstance(repo, dict):
        name = str(repo.get("name") or repo.get("repo") or repo.get("slug") or "").strip()
        access = str(repo.get("access") or "").strip()
        if name and access:
            return f"{name}({access})"
        if name:
            return name
        return json.dumps(repo, ensure_ascii=False)
    return str(repo)


def render_roster(conn: sqlite3.Connection, task_id: str, roster: list[dict]) -> str:
    if not roster:
        return ("-（当前未绑定具体角色；规划阶段会按 Meeple 匹配现有 Role，"
                "不足时提角色建议；human 可在落板前于工作流模板页调整）")
    lines: list[str] = []
    for r in roster:
        if r.get("missing"):
            lines.append(f"- {r['slug']}（slug={r['slug']}；角色记录缺失）")
            continue
        parts: list[str] = []
        if r.get("description"):
            parts.append(f"定位：{r['description']}")
        if r.get("capabilities"):
            parts.append("能力：" + json.dumps(r["capabilities"], ensure_ascii=False))
        if r.get("responsibilities"):
            parts.append("职责：" + "、".join(str(x) for x in r["responsibilities"]))
        if r.get("runtime", {}).get("id"):
            subagent = "支持 subagent" if r["runtime"].get(
                "supports_subagents") else "不支持 subagent"
            parts.append(
                f"运行时：{r['runtime']['id']}({r['runtime'].get('status')}; "
                f"{subagent})")
        if r.get("max_parallel"):
            parts.append(f"并发上限：{r['max_parallel']}")
        parts.append(f"当前活跃 run：{r.get('active_runs', 0)}")
        if r.get("repos"):
            parts.append("写权限仓库：" + "、".join(_repo_label(x) for x in r["repos"]))
        if r.get("skills"):
            parts.append("skills：" + "、".join(r["skills"]))
        if r.get("mcp"):
            parts.append("MCP：" + "、".join(r["mcp"]))
        detail = "；".join(p for p in parts if p)
        lines.append(
            f"- {r['display_name']}（slug={r['slug']}，@提及："
            f"anvil task mention {task_id} --to {r['slug']} \"消息\"）"
            + (f"：{detail}" if detail else "")
        )
    return "\n".join(lines)


def _task_size_block(task: dict) -> str:
    """给 planner 的规模提示：帮助它判断是否需要按切片闭环组织。"""
    parts: list[str] = []
    if task.get("type"):
        parts.append(f"- type: {task['type']}")
    if task.get("tags"):
        parts.append("- tags: " + "、".join(str(x) for x in task["tags"]))
    if task.get("repo"):
        parts.append(f"- repo: {task['repo']}")
    if task.get("scope_paths"):
        parts.append("- scope_paths: " + "、".join(str(x) for x in task["scope_paths"]))
    if task.get("acceptance"):
        parts.append(f"- 验收标准数量: {len(task['acceptance'])}")
    hint = " ".join(str(x) for x in (
        task.get("title"), task.get("description"), task.get("type"),
        *(task.get("tags") or []),
    ) if x).lower()
    wide_scope = len(task.get("scope_paths") or []) >= 3
    audit_like = any(k in hint for k in (
        "审计", "安全", "渗透", "代码审查", "review", "audit", "security"))
    if wide_scope or audit_like:
        parts.append(
            "- 规模提示：scope 较宽或审计/审查类任务，必须组织为可迭代的交付 loop："
            "优先把交付 step 规划成 step-level loop（cycles = sub-issues 或任务拆分 artifact，"
            "body 必须为该任务设计：可能需要实现 + 验证 + 决策，也可能完全不同；"
            "测试在 slice 内立即完成；验证跨 sub-module 时嵌套 loop；可选集成 loop 用 "
            "depends_on 指向交付 loop）。切片必须由执行角色在运行时盘点后才确定时，用 "
            "plan_slices + loop 组织：一个 `kind=plan_slices` 生产步骤 + 一个 step-level "
            "consumer loop（`cycles: {\"from_step\": \"<生产步骤>\"}`），consumer 的 body "
            "由你按任务设计，服务端不会套用固定模板。不要由规划者预先切分。")
    return "\n".join(parts)


def _workflow_summary(wf: dict) -> str:
    """给重规划 planner 的当前 workflow 摘要（不逐条展开已生成的切片步骤）。"""
    lines = [f"- workflow id: {wf.get('id')}", f"- status: {wf.get('status')}"]
    definition = wf.get("definition") or {}
    loop = definition.get("loop")
    if isinstance(loop, dict):
        phases = []
        for phase in ("scope", "execute", "verify", "fix", "verify2", "decide"):
            spec = loop.get(phase)
            if isinstance(spec, dict):
                phases.append(f"{phase}={spec.get('role') or '-'}")
        if phases:
            lines.append("- 旧兼容顶层 loop 的实际阶段：" + "；".join(phases))
    # step-level loop：列出本任务实际声明的 body 阶段 id 与角色，而不是固定阶段名。
    for step in definition.get("steps") or definition.get("children") or []:
        if not isinstance(step, dict):
            continue
        step_loop = step.get("loop")
        if not isinstance(step_loop, dict):
            continue
        body = [b for b in (step_loop.get("body") or []) if isinstance(b, dict)]
        body_desc = " → ".join(
            f"{b.get('id')}={b.get('role') or '-'}"
            for b in body if b.get("id")) or "（未声明）"
        cycles = step_loop.get("cycles")
        if isinstance(cycles, dict) and cycles.get("from_step"):
            source = f"from_step={cycles['from_step']}"
        elif isinstance(cycles, dict) and cycles.get("artifact"):
            source = f"artifact={cycles['artifact']}"
        elif isinstance(cycles, list):
            source = f"{len(cycles)} 个显式 cycles"
        else:
            source = "-"
        lines.append(
            f"- step-level loop {step.get('id')}（kind="
            f"{step_loop.get('kind') or '-'}，cycles {source}）：body {body_desc}")
    steps = wf.get("steps") or []
    static = [s for s in steps if not s.get("slice_key")]
    for s in static[:40]:
        lines.append(
            f"- {s.get('step_id')} [{s.get('kind') or 'task'}] {s.get('title')} "
            f"→ {s.get('role_slug')} ({s.get('status')})")
    if len(static) > 40:
        lines.append(f"- 其余 {len(static) - 40} 个静态步骤省略")
    slice_steps = len(steps) - len(static)
    if slice_steps:
        lines.append(f"- 已展开切片步骤：{slice_steps} 个（按 loop 定义展开，未逐条列出）")
    lines.append(
        "- 如需调整：能用增量修订表达（增删改未来切片、patch 仍 pending 的静态步骤）时，"
        "先用 `anvil workflow revise <workflow-id> --file revision.json --preview` 判断；"
        "safe 则提交修订草案，人工批准后原地应用、不重启。"
        "只有影响 running/submitted/approved 步骤或 loop 定义本身时，才提交新的 workflow 草案"
        "（人工批准后会终止当前执行并重新开始）。")
    return "\n".join(lines)


def _brief_block(task: dict) -> str:
    """已确认任务简报 → planner prompt 的强约束块。"""
    if str(task.get("clarification_status") or "") != "confirmed":
        return ""
    brief = task.get("intent_brief")
    if not isinstance(brief, dict):
        return ""
    lines = ["以下简报已由 human 在澄清阶段确认，是本次规划的唯一意图源。"]
    if brief.get("goal"):
        lines.append(f"- 目标：{brief['goal']}")
    if brief.get("true_intent"):
        lines.append(f"- 真实意图：{brief['true_intent']}")
    for key, label in (
            ("non_goals", "非目标"), ("constraints", "约束"),
            ("acceptance", "验收标准"), ("assumptions", "假设"),
            ("open_questions", "开放问题"), ("risks", "风险")):
        values = brief.get(key) or []
        if not values:
            continue
        if key == "acceptance":
            numbered = "\n".join(
                f"  {index}. {value}" for index, value in enumerate(values, 1))
            lines.append(
                "- 验收标准（必须逐条映射到 step/loop 阶段的 acceptance，"
                "或在草案根级 deferred 写明理由；序号可直接用于 brief_refs）：\n"
                + numbered)
        else:
            lines.append(f"- {label}：" + "；".join(str(v) for v in values))
    decisions = brief.get("question_decisions") or []
    if isinstance(decisions, list) and decisions:
        lines.append(
            "- 已决定的澄清问题（human 已接受或 human 答复/编辑后收束；"
            "证据随确认快照保存）：")
        accepted = [
            item for item in decisions
            if isinstance(item, dict) and item.get("status") == "accepted"]
        resolved = [
            item for item in decisions
            if isinstance(item, dict) and item.get("status") == "resolved"]
        if accepted:
            lines.append(
                "- human 已接受的问题决定（保留为已接受风险，不得改写成 acceptance）：")
            for item in accepted:
                who = item.get("decided_by") or "human"
                when = item.get("decided_at") or "时间未记录"
                qid = item.get("id")
                suffix = f"；id={qid}" if qid else ""
                lines.append(
                    f"  - {item.get('text') or ''}（{who} 接受于 {when}{suffix}）")
        if resolved:
            lines.append("- 已并入简报的问题决定（含收束依据）：")
            for item in resolved:
                who = item.get("decided_by") or "cindy"
                when = item.get("decided_at") or "时间未记录"
                folded = item.get("folded_into")
                if isinstance(folded, (dict, list)):
                    folded_text = json.dumps(folded, ensure_ascii=False)
                else:
                    folded_text = str(folded or "")
                qid = item.get("id")
                suffix = f"；id={qid}" if qid else ""
                lines.append(
                    f"  - {item.get('text') or ''} → 已并入 {folded_text}"
                    f"（{who}，{when}{suffix}）")
    if brief.get("weight"):
        lines.append(
            f"- 流程强度（human 确认）：{brief['weight']}"
            + (f"（{brief['weight_rationale']}）" if brief.get("weight_rationale") else ""))
    if brief.get("plan_shape"):
        lines.append(
            f"- 计划形态（human 确认）：{brief['plan_shape']}"
            + (f"（{brief['plan_shape_rationale']}）"
               if brief.get("plan_shape_rationale") else ""))
    lines.append(
        "- 规则：不得重复拷问已确认内容；遵守确认的强度与计划形态；"
        "每个静态 step 写 entry/acceptance；step-level loop 对象本身写 "
        "loop.entry/loop.acceptance（整轮/cycle 级要求，1–2 条，缺失只提示不拒绝）；"
        "loop 的每个 body 阶段写 entry/acceptance（阶段/slice 级）；"
        "loop 级 acceptance 不替代 body 阶段 acceptance；"
        "简报验收必须逐条覆盖或显式 deferred，运行期切片只继承阶段准则、不回看简报；"
        "若本轮 human 消息与简报冲突，不要产草案，先 `anvil task mention --to human --need-reply` "
        "说明冲突并等待重新澄清。")
    return "\n".join(lines)


def _role_authorization_block(conn: sqlite3.Connection, task_id: str,
                               assignees: list[str]) -> str:
    """human 已批准但尚未创建/绑定的角色追加授权（planner 的持久待办）。"""
    try:
        from . import board as board_service
        approved = sorted(
            board_service.authorized_assignee_additions(conn, task_id)
            - set(assignees))
    except Exception:  # noqa: BLE001 —— 授权块失败不应阻断规划
        return ""
    if not approved:
        return ""
    existing = [slug for slug in approved if roles_service.get(conn, slug) is not None]
    missing = [slug for slug in approved if slug not in existing]
    lines = [
        "human 已批准以下角色追加授权，但角色尚未全部创建并绑定；这是本轮的硬约束：",
        "- 批准角色：" + "、".join(approved),
        "- 已存在待绑定：" + ("、".join(existing) or "无"),
        "- 不存在待创建：" + ("、".join(missing) or "无"),
        "规则：只创建批准清单中不存在的角色；把全部批准角色绑定到任务；"
        "如果当前 running workflow 不覆盖这些角色，先说明需要 workflow 修订，"
        "不要静默绑定没有步骤的参与者。已有 pending 工作流草案时不要重复提交。",
    ]
    pending = conn.execute(
        "SELECT id FROM board_drafts WHERE source_task=? AND kind='workflow' "
        "AND status='pending' ORDER BY created_at DESC LIMIT 1", (task_id,)).fetchone()
    if pending:
        lines.append(f"当前 pending 工作流草案：{pending['id']}；确认它覆盖上述角色。")
    return "\n".join(lines)


def supersede_failed_planner_runs(conn: sqlite3.Connection, task_id: str, *,
                                  reason: str = "brief_edited") -> list[str]:
    """把失败且仍待自动恢复的 planner run 标为已取代。

    确认后的简报被 human 编辑后，旧的失败 planner run 若被自动恢复，会继续按
    编辑前的简报规划。这里用现有 ``recovery_exhausted`` 标记让
    ``_recover_failed_runs`` 跳过它们；只处理 planning stage 的 failed run，
    不碰步骤 run / 澄清 run / 其他 run。
    """
    rows = conn.execute(
        "SELECT id FROM runs WHERE task_id=? AND stage='planning' "
        "AND status='failed' "
        "AND COALESCE(recovered_by,'')='' "
        "AND COALESCE(recovery_exhausted,0)=0 "
        "AND (step_id IS NULL OR step_id='')",
        (task_id,)).fetchall()
    run_ids = [str(row["id"]) for row in rows]
    for run_id in run_ids:
        runs_service.mark_recovery_exhausted(
            conn, run_id, from_statuses=("failed",))
        ledger.emit(
            conn, "run.recovery_exhausted", task_id=task_id, run_id=run_id,
            actor_type="system", actor="system",
            payload={"reason": reason})
    if run_ids:
        conn.commit()
    return run_ids


def start_planner_run(conn: sqlite3.Connection, db_path: str, orchestrator,
                      task_id: str, planner: str, assignees: list[str] | None = None,
                      extra_constraint: str = "",
                      replace_active: bool = False) -> dict:
    """启动 planner run（Cindy / 任务 planner）。

    replace_active=False：已有活跃 planner run 直接复用（首次派发幂等）。
    replace_active=True：先 abandon 旧 planner run，再新建（角色建议审批后的重规划）。
    """
    from ..graph.render import (
        ACCEPTANCE_STEP_PROTOCOL, PLANNING_PROTOCOL, REVISION_PROTOCOL,
    )

    if planner == roles_service.ONBOARDING_SLUG:
        roles_service.ensure_onboarding(conn)
    if assignees is None:
        assignees = _assignees(conn, task_id)
    task = tasks_service.get(conn, task_id) or {}
    if (str(task.get("clarification_status") or "none")
            in clarification_service.ACTIVE_STATUSES
            and clarification_service.can_clarify(conn, task_id, planner=planner)):
        raise ConflictError(
            "clarification is in progress; confirm or skip the intent brief first")

    if replace_active:
        for row in conn.execute(
            "SELECT id FROM runs WHERE task_id=? AND role_slug=? "
            f"AND status NOT IN ({run_status.sql_list(run_status.TERMINAL_RUN_STATUSES)})",
            (task_id, planner),
        ).fetchall():
            runs_service.set_status(
                conn, row["id"], "abandoned", ended_at=now_iso(),
                failure_class="superseded",
                from_statuses=run_status.ACTIVE_RUN_STATUSES)
    else:
        existing = runs_service.find_active_run(conn, task_id, planner, slice_key=None)
        if existing:
            # clarify run 不是 planner run：确认后必须放弃它并真正创建规划 run，
            # 否则会复用挂起的澄清会话，任务看起来“已确认但没有人在规划”。
            if str(existing.get("origin") or "") == "clarify":
                runs_service.set_status(
                    conn, existing["id"], "abandoned", ended_at=now_iso(),
                    failure_class="superseded",
                    from_statuses=run_status.ACTIVE_RUN_STATUSES)
            else:
                return existing

    # run 只保存最小阶段输入；简报、Roster、知识、时间线、契约由上下文装配器
    # 在每次冷唤醒时从 DB 实时读取（见 services.context_assembler）。
    prompt = (
        PLAN_MARKER + "\n"
        + PLANNING_PROTOCOL
    )
    # #293: rollout gate. The flag-off prompt must be byte-identical to before
    # the acceptance-step feature, so this block is opt-in only.
    if getattr(config, "ACCEPTANCE_STEP_ENABLED", False):
        prompt += "\n\n" + ACCEPTANCE_STEP_PROTOCOL
    prompt += "\n\n" + REVISION_PROTOCOL
    if extra_constraint.strip():
        prompt += "\n\n## 规划约束（必须遵守）\n" + extra_constraint.strip()
    # v1.81 #282: pin the confirmed brief version this planner run plans against.
    # Skipped clarification and legacy version 0 write NULL (keep live reads).
    brief_version = None
    if (str(task.get("clarification_status") or "none") == "confirmed"
            and int(task.get("intent_brief_version") or 0) >= 1):
        brief_version = int(task.get("intent_brief_version"))
    run = runs_service.create_run(
        conn, planner, task_id, prompt=prompt, stage="planning",
        brief_version=brief_version)
    if orchestrator:
        try:
            orchestrator.pump(db_path, run["id"], "wake", {})
        except Exception:  # noqa: BLE001
            pass
    return run
