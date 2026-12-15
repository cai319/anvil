"""Role endpoints (§10 roles 段 + SE §3)."""
from __future__ import annotations

import json
import logging
import re
import time

from fastapi import APIRouter, Depends, HTTPException, Request

from .. import services
from ..deps import Auth, get_auth, get_db, require_human
from ..schemas import RoleIn, RoleOut, RoleRuntimeStatusOut, ToolsIn
from ..services import ledger, role_space, tokens as tokens_service, utility
from ..services.mention_intent import MentionContext
from ..util import ConflictError
from . import access

from ..api_models import ContractRouter

router = ContractRouter()
logger = logging.getLogger("anvil.roles")


@router.get("/roles/{slug}/subagents")
def role_subagents(slug: str, status: str | None = None, limit: int = 100,
                   conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """角色历史运行时子代理（只读观测）；Agent 只能读自己。"""
    if access.is_agent(auth) and auth.role != slug:
        raise HTTPException(
            status_code=403, detail="cannot list another role's subagents")
    rows = services.runs.list_subagents(
        conn, role_slug=slug, status=status, limit=limit)
    if access.is_agent(auth) and not auth.task_id:
        rows = [row for row in rows
                if not row.get("task_id")
                or access.can_task_read(conn, auth, str(row["task_id"]))]
    return rows

def _validate_avatar(value: object) -> str | None:
    """头像只接受 null / initials / big-smile:<id>（规则见 services.roles）。"""
    if not services.roles.is_valid_avatar(value):
        raise HTTPException(
            status_code=422,
            detail="avatar must be null, 'initials', or 'big-smile:<id>'",
        )
    return value  # type: ignore[return-value]


def _extract_json(text: str) -> dict | None:
    """从运行时输出中取第一个完整 JSON 对象（兼容前后夹杂说明文字）。"""
    decoder = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch != "{":
            continue
        try:
            data, _ = decoder.raw_decode(text[i:])
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            return data
    return None


@router.post("/roles/auto", status_code=201, response_model=RoleOut)
def auto_create_role(body: dict, conn=Depends(get_db),
                     auth: Auth = Depends(require_human)):
    """从自然人一句描述自动生成角色（能力/定位/职责/系统提示）并创建。

    owner 2026-10-19：定义角色时可以「一句话生成」其能力与定位作为基础背景。
    """
    import uuid

    brief = str(body.get("brief") or "").strip()
    if not brief:
        raise HTTPException(status_code=422, detail="brief is required")
    avatar = _validate_avatar(body.get("avatar"))
    slug = str(body.get("slug") or "").strip()
    if not slug:
        ascii_part = re.sub(r"[^a-z0-9]+", "-", brief.lower()).strip("-")[:20]
        slug = (ascii_part or "role") + "-" + uuid.uuid4().hex[:5]
    if services.roles.get(conn, slug) is not None:
        raise HTTPException(status_code=409, detail=f"role {slug} already exists")
    prompt = (
        "根据以下对 AI 角色的简短描述，生成该角色的完整画像，只返回 JSON（不要 markdown 代码块）：\n"
        f"角色描述：{brief}\n\n"
        "JSON 字段：\n"
        '  "display_name": 简短中文名（如「后端工程师」）\n'
        '  "description": 一句人类可读的角色定位（不进提示词）\n'
        '  "working_mode": 工作模式（自主性/协作方式/关注点）\n'
        '  "skill_description": 职业技能描述\n'
        '  "capabilities": 领域能力权重对象（如 {"python":0.9,"sql":0.85}）\n'
        '  "responsibilities": 职责列表（3-5 条）\n'
        '  "system_prompt": 系统提示（角色身份与行为准则；须写出：在任务会话中主动用 '
        'anvil task comment 同步进展、用 anvil task mention @协作角色；需要人类决策时 @human；'
        '写给人类的 @human / 提交摘要要让非技术读者看懂：先写结论与需要人类做什么，'
        '给选项/推荐/下一步；涉及交付件时列出性质、内容简介与绝对路径，'
        '没有则明确写本次无具体交付件）\n'
    )
    runtime_id = str(body.get("runtime_id") or "").strip() or None
    try:
        resolved_runtime_id = utility.resolve_runtime_id(conn, runtime_id)
        text = utility.generate(conn, prompt, runtime_id=runtime_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"生成画像失败: {exc}")
    data = _extract_json(text) or {}
    definition = {
        "kind": "member",
        "description": data.get("description") or brief,
        "runtime": {"id": resolved_runtime_id},
        "workspace": {"repos": []},
        "tools": {},
        "concurrency": {"max_parallel": 2},
        "capabilities": data.get("capabilities") or {},
        "working_mode": data.get("working_mode"),
        "skill_description": data.get("skill_description"),
        "system_prompt": data.get("system_prompt") or "",
        "responsibilities": data.get("responsibilities") or [],
    }
    if avatar is not None:
        definition["avatar"] = avatar
    display_name = str(data.get("display_name") or body.get("display_name") or slug)
    try:
        return services.roles.create(conn, slug=slug, display_name=display_name,
                                     definition=definition)
    except ConflictError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.post("/roles/expand", status_code=201, response_model=RoleOut)
def expand_role(body: dict, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """Agent 自行扩展团队（Raft 风格）：创建新 agent 并继承创建者的 runtime。

    约束：仅 Agent 会话可调用；每日至多 N 个（默认 3）；总角色数上限；
    不继承/不允许设置 tools、permission_mode 以外的高权限字段。
    """
    from datetime import datetime, timedelta, timezone

    from .. import config
    from ..util import now_iso

    if not auth.role or auth.role == "human":
        raise HTTPException(status_code=403, detail="only an agent session can expand the team")
    creator = services.roles.get(conn, auth.role)
    if creator is None:
        raise HTTPException(status_code=404, detail="creator role not found")
    brief = str(body.get("brief") or "").strip()
    if not brief:
        raise HTTPException(status_code=422, detail="brief is required")

    # HITL：新建角色必须命中 human 已批准的 role_suggestion（apply_mode=authorize）。
    authorized = services.board.authorized_role_creations(conn, body.get("task_id"))
    if not authorized:
        raise HTTPException(
            status_code=403,
            detail="no approved role_suggestion authorization; run `anvil role propose` "
                   "and wait for human approval before `role expand`",
        )
    requested_slug = str(body.get("slug") or "").strip()
    if requested_slug:
        if requested_slug not in authorized:
            raise HTTPException(
                status_code=403,
                detail=f"role {requested_slug} is not in the approved role_suggestion: "
                       f"{', '.join(sorted(authorized))}",
            )
        slug = requested_slug
    else:
        candidates = [s for s in sorted(authorized)
                      if services.roles.get(conn, s) is None]
        if len(candidates) != 1:
            raise HTTPException(
                status_code=409,
                detail="specify slug; approved role_suggestion contains: "
                       + ", ".join(candidates or sorted(authorized)),
            )
        slug = candidates[0]
    if services.roles.get(conn, slug) is not None:
        raise HTTPException(status_code=409, detail=f"role {slug} already exists")

    since = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    used = conn.execute(
        "SELECT COUNT(*) AS n FROM audit WHERE role_slug=? AND action='role_expand' AND created_at>=?",
        (auth.role, since)).fetchone()["n"]
    if used >= config.AGENT_ROLE_EXPAND_DAILY:
        raise HTTPException(status_code=429, detail="daily role expansion quota exhausted")
    total = conn.execute("SELECT COUNT(*) AS n FROM roles").fetchone()["n"]
    if total >= config.MAX_ROLES:
        raise HTTPException(status_code=409, detail=f"role limit {config.MAX_ROLES} reached")

    creator_def = creator.get("definition") or {}
    creator_runtime = creator_def.get("runtime")
    if not isinstance(creator_runtime, dict):
        creator_runtime = {"id": creator_runtime or "claude-code"}
    runtime = {"id": creator_runtime.get("id") or "claude-code"}
    for k in ("permission_mode", "model"):
        if creator_runtime.get(k):
            runtime[k] = creator_runtime[k]

    prompt = (
        "你是团队里的 agent，正在扩展一个新 agent。根据下面的 brief 生成完整画像，"
        "只返回 JSON（不要 markdown 代码块）：\n"
        f"brief：{brief}\n\n"
        '字段：display_name、description、capabilities（对象）、responsibilities（3-5 条）、'
        "system_prompt（身份与行为准则；要求主动用 anvil task comment 同步进展、"
        "用 anvil task mention 协作、需要人类决策时 @human；写给人类的 @human / 提交摘要"
        "要让非技术读者看懂：先写结论与需要人类做什么，给选项/推荐/下一步；涉及交付件时"
        "列出性质、内容简介与绝对路径，没有则明确写本次无具体交付件）。"
    )
    data: dict = {}
    try:
        text = utility.generate(conn, prompt, runtime_id=runtime["id"])
        data = _extract_json(text) or {}
    except Exception:  # noqa: BLE001 —— 运行时不可用时退化为简单画像
        data = {}

    display_name = str(data.get("display_name") or brief[:20] or slug)
    definition = {
        "kind": "member",
        "created_by": f"agent:{auth.role}",
        "description": data.get("description") or brief,
        "runtime": runtime,
        "workspace": {"repos": []},
        "tools": {},
        "concurrency": {"max_parallel": 1},
        "capabilities": data.get("capabilities") or {},
        "responsibilities": data.get("responsibilities") or ["按分配的任务 brief 执行"],
        "system_prompt": data.get("system_prompt") or (
            f"你是 {display_name}，由 {auth.role} 创建。按任务 brief 执行，"
            "主动用 anvil task comment 同步进展、用 anvil task mention 协作，"
            "需要人类决策时 @human。"),
    }
    try:
        role = services.roles.create(conn, slug=slug, display_name=display_name,
                                     definition=definition)
    except ConflictError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    ledger.emit_audit(
        conn, role_slug=auth.role,
        task_id=None,
        action="role_expand",
        payload=__import__("json").dumps({"slug": slug, "brief": brief}, ensure_ascii=False),
        now=now_iso())
    task_id = body.get("task_id")
    if task_id and services.tasks.get(conn, task_id) is not None:
        services.tasks.comment(conn, task_id, auth.role,
                               f"创建了新 agent：{display_name}（{slug}）\n{brief}")
        services.tasks.mention(
            conn, task_id, auth.role, "human",
            f"我创建了新 agent {display_name}（{slug}）：{brief}",
            context=MentionContext.ROLE_CREATED)
    conn.commit()
    return role


@router.post("/roles", status_code=201, response_model=RoleOut)
def create_role(body: RoleIn, conn=Depends(get_db),
                auth: Auth = Depends(require_human)):
    definition = body.model_dump(exclude_none=True)
    definition.pop("slug", None)
    definition.pop("display_name", None)
    if definition.get("kind") == "onboarding":
        raise HTTPException(status_code=422, detail="cannot create onboarding role via API")
    definition.setdefault("kind", "member")
    avatar = _validate_avatar(body.avatar)
    if avatar is not None:
        definition["avatar"] = avatar
    try:
        return services.roles.create(conn, slug=body.slug, display_name=body.display_name,
                                     definition=definition)
    except ConflictError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


def _public_role(role: dict) -> dict:
    """Agent 可见的角色画像不含 system_prompt（避免读取他人提示词）。"""
    definition = role.get("definition")
    if isinstance(definition, dict) and "system_prompt" in definition:
        role = {**role, "definition": {
            **definition, "system_prompt": ""}}
    return role


@router.get("/roles", response_model=list[RoleOut])
def list_roles(include_deleted: bool = False, conn=Depends(get_db),
               auth: Auth = Depends(get_auth)):
    roles = services.roles.list_all(conn, include_deleted=include_deleted)
    if access.is_agent(auth):
        roles = [_public_role(role) for role in roles]
    return roles


@router.get("/roles/runtime", response_model=list[RoleRuntimeStatusOut])
def list_role_runtimes(conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """所有角色的运行时状态；任务大厅据此判断角色忙在哪张任务卡上。"""
    if access.is_agent(auth):
        # Agent 只能看到自己的运行时；人类看板才需要全量。
        return [role_runtime(str(auth.role), conn, auth)]
    return [role_runtime(role["slug"], conn, auth)
            for role in services.roles.list_all(conn)]


@router.post("/roles/onboarding/ensure", response_model=RoleOut)
def ensure_onboarding_role(conn=Depends(get_db),
                           auth: Auth = Depends(require_human)):
    """确保内置任务助理 Cindy 存在；供 anvil init/运维显式调用（幂等）。"""
    return services.roles.ensure_onboarding(conn)


@router.get("/roles/{slug}", response_model=RoleOut)
def get_role(slug: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    role = services.roles.get(conn, slug)
    if role is None:
        raise HTTPException(status_code=404, detail="role not found")
    if access.is_agent(auth) and auth.role != slug:
        role = _public_role(role)
    return role


@router.put("/roles/{slug}", response_model=RoleOut)
def update_role(slug: str, body: RoleIn, conn=Depends(get_db),
                auth: Auth = Depends(require_human)):
    role = services.roles.get(conn, slug)
    if role is None:
        raise HTTPException(status_code=404, detail="role not found")
    definition = body.model_dump(exclude_none=True)
    definition.pop("slug", None)
    definition.pop("display_name", None)
    # 头像以 roles.avatar 列为准；纯头像更新走 PUT /roles/{slug}/avatar，
    # 避免通用 PUT 写入与列不一致的 definition 值。
    definition.pop("avatar", None)
    if definition.get("kind") == "onboarding":
        raise HTTPException(status_code=422, detail="cannot convert role to onboarding via API")
    services.roles.update(conn, slug, display_name=body.display_name, definition=definition)
    return services.roles.get(conn, slug)  # type: ignore[return-value]


@router.put("/roles/{slug}/avatar", response_model=RoleOut)
def update_role_avatar(slug: str, body: dict, conn=Depends(get_db),
                       auth: Auth = Depends(require_human)):
    """角色头像独立更新：只改外观，不重存整份角色配置。"""
    role = services.roles.get(conn, slug)
    if role is None:
        raise HTTPException(status_code=404, detail="role not found")
    avatar = _validate_avatar(body.get("avatar"))
    return services.roles.update_avatar(conn, slug, avatar)


@router.put("/roles/{slug}/runtime", response_model=RoleOut)
def update_role_runtime(slug: str, body: dict, conn=Depends(get_db),
                        auth: Auth = Depends(require_human)):
    """绑定运行时并/或设置思考强度；保留 permission_mode 等其它运行时字段。"""
    role = services.roles.get(conn, slug)
    if role is None:
        raise HTTPException(status_code=404, detail="role not found")
    definition = role.get("definition") or {}
    runtime = definition.get("runtime")
    if isinstance(runtime, dict):
        runtime = dict(runtime)
    elif runtime:
        runtime = {"id": str(runtime)}
    else:
        runtime = {}
    rid = str(body.get("id") or "").strip()
    if rid:
        if services.runtime.get(conn, rid) is None:
            raise HTTPException(status_code=404, detail="runtime not found")
        runtime["id"] = rid
    elif not runtime.get("id") and body.get("effort") is None:
        raise HTTPException(status_code=422, detail="id or effort is required")
    if body.get("effort") is not None:
        effort = services.roles.normalize_effort(body.get("effort"))
        if effort is None:
            raise HTTPException(
                status_code=422,
                detail="invalid effort; expected one of "
                       + ", ".join(services.roles.EFFORT_LEVELS))
        runtime["effort"] = effort
    definition["runtime"] = runtime
    services.roles.update(conn, slug, display_name=role["display_name"], definition=definition)
    return services.roles.get(conn, slug)  # type: ignore[return-value]


@router.post("/roles/{slug}/session-reset")
def reset_role_session(slug: str, conn=Depends(get_db),
                       auth: Auth = Depends(require_human)):
    """重置角色常驻会话上下文；保留 MEMORY.md / notes。"""
    if services.roles.get(conn, slug) is None:
        raise HTTPException(status_code=404, detail="role not found")
    from ..services import daemon as daemon_service

    mgr = daemon_service.get_manager()
    if mgr and mgr.enabled:
        mgr.reset_session(slug)
    else:
        daemon_service.clear_session(conn, slug, "session reset")
    return {"slug": slug, "reset": "session"}


@router.delete("/roles/{slug}", status_code=204)
def delete_role(slug: str, conn=Depends(get_db), auth: Auth = Depends(require_human)):
    try:
        deleted = services.roles.delete(conn, slug)
    except Exception as exc:  # ConflictError
        raise HTTPException(status_code=409, detail=str(exc))
    if not deleted:
        raise HTTPException(status_code=404, detail="role not found")
    return None


@router.get("/roles/{slug}/home")
def role_home(slug: str, conn=Depends(get_db),
              auth: Auth = Depends(require_human)):
    tree = services.roles.home_tree(conn, slug)
    if tree is None:
        raise HTTPException(status_code=404, detail="role not found")
    return tree


@router.get("/roles/{slug}/home/file")
def role_home_file(slug: str, path: str, conn=Depends(get_db),
                   auth: Auth = Depends(require_human)):
    """只读展示角色 home 内文件（design §10；默认只读，编辑请用「给角色发指令」）。"""
    file = services.roles.read_home_file(conn, slug, path)
    if file is None:
        raise HTTPException(status_code=404, detail="file not found or path out of home")
    return file


@router.get("/roles/{slug}/home/history")
def role_home_history(slug: str, path: str | None = None, conn=Depends(get_db),
                      auth: Auth = Depends(require_human)):
    if services.roles.get(conn, slug) is None:
        raise HTTPException(status_code=404, detail="role not found")
    return {"slug": slug, "path": path, "commits": services.roles.home_history(conn, slug, path)}


@router.get("/roles/{slug}/versions")
def role_versions(slug: str, kind: str | None = None,
                  status: str | None = None, source: str | None = None,
                  limit: int | None = None, offset: int = 0,
                  conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    access.assert_role_self(conn, auth, slug)
    if services.roles.get(conn, slug) is None:
        raise HTTPException(status_code=404, detail="role not found")
    if limit is not None:
        return role_space.list_versions_page(
            conn, slug, kind=kind, status=status, source=source,
            limit=limit, offset=offset)
    return services.roles.list_versions(conn, slug, kind=kind)


@router.post("/roles/{slug}/rollback/{version}")
def rollback_role(slug: str, version: int, conn=Depends(get_db),
                  auth: Auth = Depends(require_human)):
    role = services.roles.rollback(conn, slug, version)
    if role is None:
        raise HTTPException(status_code=404, detail="role or version not found")
    return role


@router.post("/roles/{slug}/message")
def message_role(slug: str, body: dict, request: Request, conn=Depends(get_db),
                 auth: Auth = Depends(require_human)):
    """向角色直接发指令（design §10 唤醒源之一）：创建无任务 run 并立即派发。"""
    if services.roles.get(conn, slug) is None:
        raise HTTPException(status_code=404, detail="role not found")
    message = str(body.get("message") or "").strip()
    if not message:
        raise HTTPException(status_code=422, detail="message is required")
    run = services.runs.create_run(conn, slug, None, prompt=message)
    orch = getattr(request.app.state, "orchestrator", None)
    if orch:
        try:
            orch.pump(request.app.state.db_path, run["id"], "wake", {})
        except Exception:  # noqa: BLE001
            pass
    return run


@router.get("/roles/{slug}/metrics")
def role_metrics(slug: str, conn=Depends(get_db),
                 auth: Auth = Depends(get_auth)):
    """角色执行指标（design §10 / §6.5）：run 分布 + Token 用量 + 任务吞吐。"""
    access.assert_role_self(conn, auth, slug)
    if services.roles.get(conn, slug) is None:
        raise HTTPException(status_code=404, detail="role not found")
    runs = conn.execute(
        "SELECT status, COUNT(*) AS n FROM runs WHERE role_slug=? GROUP BY status", (slug,)
    ).fetchall()
    runs_by_status = {r["status"]: r["n"] for r in runs}
    token_usage = tokens_service.summary(conn, scope=slug)
    done = conn.execute(
        "SELECT COUNT(*) AS n FROM tasks WHERE assignee=? AND status IN ('done','closed')", (slug,)
    ).fetchone()["n"]
    total = conn.execute(
        "SELECT COUNT(*) AS n FROM tasks WHERE assignee=?", (slug,)
    ).fetchone()["n"]
    return {
        "role": slug,
        "runs": sum(runs_by_status.values()),
        "runs_by_status": runs_by_status,
        "tasks_total": total,
        "tasks_done": done,
        "input_tokens": token_usage["input_tokens"],
        "output_tokens": token_usage["output_tokens"],
        "total_tokens": token_usage["total_tokens"],
        "today_total_tokens": token_usage["today_total_tokens"],
    }


@router.get("/roles/{slug}/evaluations")
def role_evaluations(slug: str, since: str | None = None,
                     until: str | None = None, conn=Depends(get_db),
                     auth: Auth = Depends(get_auth)):
    """只读角色执行评分聚合（REE-READ-2 / REE-READ-4）。

    human 可读任意角色；角色 token 只能读自己。响应只含聚合统计，绝不返回
    逐任务人工评论。历史数据在评分开关关闭后仍可读。
    """
    access.assert_role_self(conn, auth, slug)
    if services.roles.get(conn, slug) is None:
        raise HTTPException(status_code=404, detail="role not found")
    from ..services import role_evaluation
    return role_evaluation.for_role(conn, slug, since=since, until=until)


_AGENT_REDACTED_RUNTIME_FIELDS = (
    "rss_bytes", "rss_mib", "rss_peak_bytes", "rss_budget_mib",
    "consecutive_turns", "total_turns", "max_consecutive_turns",
    "recycle_count", "last_recycle_reason", "last_recycle_at",
    "last_recycle_turns", "last_recycle_rss_bytes",
)


@router.get("/roles/{slug}/runtime", response_model=RoleRuntimeStatusOut)
def role_runtime(slug: str, conn=Depends(get_db),
                 auth: Auth = Depends(get_auth)):
    """角色当前运行时：进程忙闲、内存指标、正在处理的任务、队列、上下文槽。

    任务详情用它回答「这个角色现在是不是在忙别的任务、本任务排了几条」。
    RSS/轮次/回收遥测属于进程级人类可见面；Agent 读取自身运行时只保留
    既有上下文 token、队列深度与活跃子代理字段，其余内存遥测脱敏为 null。
    """
    access.assert_role_self(conn, auth, slug)
    if services.roles.get(conn, slug) is None and slug != services.roles.ONBOARDING_SLUG:
        raise HTTPException(status_code=404, detail="role not found")
    from ..services import daemon as daemon_service

    mgr = daemon_service.get_manager()
    if mgr is not None and getattr(mgr, "enabled", False):
        st = mgr.status(slug)
    else:
        row = conn.execute(
            "SELECT * FROM role_sessions WHERE role_slug=?", (slug,)
        ).fetchone()
        context_key = row["current_context_key"] if row else None
        ctx_task_id, ctx_slice_key = daemon_service.context_parts(context_key)
        st = {
            "alive": False, "status": "dead", "pid": None,
            "current_task_id": row["current_task_id"] if row else None,
            "current_run_id": row["current_run_id"] if row else None,
            "current_step_id": row["current_step_id"] if row else None,
            "current_slice_key": ctx_slice_key,
            "current_context_key": context_key,
            "context_task_id": ctx_task_id, "context_slice_key": ctx_slice_key,
            "context_key": context_key,
            "queue_len": 0, "queue": [], "queue_tasks": [], "queue_contexts": [],
            "context_tokens": int(row["last_context_tokens"] or 0) if row else 0,
            "session_id": (row["session_id"] or "") if row else "",
            "model_id": row["model_id"] if row else None,
            "busy_since": row["busy_since"] if row else None,
            "active_subagents": [],
        }

    # #181 contract：公开输出只暴露 cycle 字段。role_sessions.current_slice_key
    # 是没有 cycle 兄弟列的 legacy DB 列（不扩 schema），这里仅在内部映射为
    # current_cycle_key / context_cycle_key，且不再回吐 legacy 字段。
    current_cycle = st.get("current_cycle_key") or st.get("current_slice_key")
    context_cycle = st.get("context_cycle_key") or st.get("context_slice_key")
    st.pop("current_slice_key", None)
    st.pop("context_slice_key", None)
    st["current_cycle_key"] = current_cycle
    st["context_cycle_key"] = context_cycle

    def task_info(task_id):
        if not task_id:
            return None
        row = conn.execute(
            "SELECT id, title, status FROM tasks WHERE id=?", (task_id,)
        ).fetchone()
        return dict(row) if row else {"id": task_id, "title": task_id, "status": None}

    queue = st.get("queue") or []
    counts: dict[str, int] = {}
    first_index: dict[str, int] = {}
    context_counts: dict[tuple[str | None, str | None], int] = {}
    context_first: dict[tuple[str | None, str | None], int] = {}
    queue_global_count = 0
    for idx, item in enumerate(queue):
        tid = item.get("task_id")
        if tid:
            counts[tid] = counts.get(tid, 0) + 1
            first_index.setdefault(tid, idx)
            ckey = (tid, item.get("cycle_key") or item.get("slice_key"))
            context_counts[ckey] = context_counts.get(ckey, 0) + 1
            context_first.setdefault(ckey, idx)
        else:
            queue_global_count += 1
    queue_tasks = []
    for tid, n in counts.items():
        info = task_info(tid) or {"id": tid, "title": tid, "status": None}
        # 该 task 的第一条队列项之前还有多少条（其他 task/global）消息。
        queue_tasks.append({**info, "count": n, "ahead_count": first_index.get(tid, 0)})
    queue_contexts = [
        {
            "task_id": tid,
            "cycle_key": slice_key,
            "count": n,
            "ahead_count": context_first[(tid, slice_key)],
        }
        for (tid, slice_key), n in context_counts.items()
    ]

    current_run_status = None
    current_run_failure_class = None
    if st.get("current_run_id"):
        run = conn.execute(
            "SELECT status, failure_class FROM runs WHERE id=?",
            (st["current_run_id"],)).fetchone()
        if run:
            current_run_status = run["status"]
            current_run_failure_class = run["failure_class"]
    busy_scope = None
    if st.get("alive") and st.get("status") == "busy":
        busy_scope = "task" if st.get("current_task_id") else "global"

    contexts = []
    for row in conn.execute(
        "SELECT * FROM role_task_sessions WHERE role_slug=? "
        "ORDER BY COALESCE(last_active_at, updated_at) DESC", (slug,)
    ).fetchall():
        key = row["task_key"]
        stored_task_id = row["task_id"] if "task_id" in row.keys() else None
        stored_slice_key = row["slice_key"] if "slice_key" in row.keys() else None
        stored_cycle_key = row["cycle_key"] if "cycle_key" in row.keys() else None
        if stored_task_id:
            ctx_task_id, ctx_slice_key = (
                stored_task_id, stored_cycle_key or stored_slice_key)
        else:
            ctx_task_id, ctx_slice_key = daemon_service.context_parts(key)
            if ctx_task_id == daemon_service.GLOBAL_TASK_KEY:
                ctx_task_id = None
        info = task_info(ctx_task_id) if ctx_task_id else None
        slice_title = None
        if ctx_task_id and ctx_slice_key:
            step = conn.execute(
                "SELECT ws.title FROM workflow_steps ws "
                "JOIN workflows w ON w.id=ws.workflow_id "
                f"WHERE w.task_id=? AND ws.cycle_key=? "
                "LIMIT 1",
                (ctx_task_id, ctx_slice_key),
            ).fetchone()
            slice_title = step["title"] if step else None
        contexts.append({
            "context_key": key,
            "task_id": ctx_task_id,
            "cycle_key": ctx_slice_key,
            "slice_title": slice_title,
            "task_title": (info or {}).get("title", ctx_task_id or key),
            "task_status": (info or {}).get("status"),
            "has_session": bool(row["session_id"]),
            "session_id": row["session_id"],
            "context_tokens": int(row["context_tokens"] or 0),
            "last_active_at": row["last_active_at"],
            "status": row["status"],
            "cwd": row["cwd"],
            "workspace_path": row["workspace_path"],
        })
    result = {
        "role_slug": slug,
        "current_task": task_info(st.get("current_task_id")),
        "queue_tasks": queue_tasks,
        "queue_contexts": queue_contexts,
        "queue_global_count": queue_global_count,
        "current_run_status": current_run_status,
        "current_run_failure_class": current_run_failure_class,
        "busy_scope": busy_scope,
        "contexts": contexts,
        **{k: v for k, v in st.items() if k != "queue"},
    }
    if access.is_agent(auth):
        for key in _AGENT_REDACTED_RUNTIME_FIELDS:
            if key in result:
                result[key] = None
    return result


@router.get("/roles/{slug}/tools")
def role_tools(slug: str, conn=Depends(get_db),
               auth: Auth = Depends(get_auth)):
    access.assert_role_read(conn, auth, slug)
    if services.roles.get(conn, slug) is None:
        raise HTTPException(status_code=404, detail="role not found")
    return services.roles.get_tools(conn, slug)


@router.put("/roles/{slug}/tools")
def update_role_tools(slug: str, body: ToolsIn, conn=Depends(get_db),
                      auth: Auth = Depends(require_human)):
    if services.roles.get(conn, slug) is None:
        raise HTTPException(status_code=404, detail="role not found")
    tools, estimate = services.roles.update_tools(
        conn, slug, body.preset, body.allowlist, body.max_tool_tokens,
    )
    if estimate is not None:
        raise HTTPException(status_code=422, detail=estimate)
    return tools


@router.get("/roles/{slug}/effective-config")
def effective_config(slug: str, conn=Depends(get_db),
                     auth: Auth = Depends(get_auth)):
    access.assert_role_read(conn, auth, slug)
    cfg = services.roles.effective_config(conn, slug)
    if cfg is None:
        raise HTTPException(status_code=404, detail="role not found")
    return cfg


@router.get("/roles/{slug}/catalog")
def role_catalog(slug: str, conn=Depends(get_db),
                 auth: Auth = Depends(get_auth)):
    access.assert_role_read(conn, auth, slug)
    if services.roles.get(conn, slug) is None:
        raise HTTPException(status_code=404, detail="role not found")
    tools = services.roles.get_tools(conn, slug)
    return {"skills": tools.get("skills", []), "mcp": tools.get("mcp", [])}


@router.put("/roles/{slug}/catalog")
def update_role_catalog(slug: str, body: dict, conn=Depends(get_db),
                        auth: Auth = Depends(require_human)):
    if services.roles.get(conn, slug) is None:
        raise HTTPException(status_code=404, detail="role not found")
    skills = [str(s) for s in (body.get("skills") or [])]
    mcp = [str(m) for m in (body.get("mcp") or [])]
    return services.roles.update_catalog(conn, slug, skills, mcp)


@router.get("/roles/{slug}/profile")
def role_profile(slug: str, conn=Depends(get_db),
                 auth: Auth = Depends(get_auth)):
    access.assert_role_read(conn, auth, slug)
    if services.roles.get(conn, slug) is None:
        raise HTTPException(status_code=404, detail="role not found")
    return services.roles.get_profile(conn, slug)


@router.put("/roles/{slug}/profile")
def update_role_profile(slug: str, body: dict, conn=Depends(get_db),
                        auth: Auth = Depends(require_human)):
    if services.roles.get(conn, slug) is None:
        raise HTTPException(status_code=404, detail="role not found")
    system_prompt = str(body.get("system_prompt") or "")
    responsibilities = [str(r) for r in (body.get("responsibilities") or [])]
    return services.roles.update_profile(conn, slug, system_prompt, responsibilities)


@router.post("/roles/{slug}/generate")
def generate_role(slug: str, body: dict, conn=Depends(get_db),
                  auth: Auth = Depends(require_human)):
    """用角色自己的运行时（未配置时用默认运行时）生成工作模式/技能描述/职责/系统提示。"""
    role = services.roles.get(conn, slug)
    if role is None:
        raise HTTPException(status_code=404, detail="role not found")
    brief = str(body.get("brief") or "").strip()
    if not brief:
        raise HTTPException(status_code=422, detail="brief is required")
    prompt = (
        "根据以下对 AI 角色的简短描述，生成该角色的完整画像，只返回 JSON（不要 markdown 代码块）：\n"
        f"角色描述：{brief}\n\n"
        'JSON 字段：\n'
        '  "working_mode": 工作模式（一句话：自主性/协作方式/关注点）\n'
        '  "skill_description": 职业技能描述（一句话，擅长什么）\n'
        '  "responsibilities": 职责列表（3-5 条字符串）\n'
        '  "system_prompt": 系统提示（一段话：角色身份与行为准则；须明确写出该角色在团队协作时'
        '会主动在任务会话用 anvil task comment 同步思考进展、用 anvil task mention @提及'
        '需要协作的其它角色；写给人类的 @human / 提交摘要要让非技术读者看懂：先写结论与'
        '需要人类做什么，给选项/推荐/下一步；涉及交付件时列出性质、内容简介与绝对路径，'
        '没有则明确写本次无具体交付件；若该角色负责规划/设计，须先产出方案/设计，'
        '并用通俗、自包含的消息 @human 请确认（说明要批什么、推荐、确认后下一步、交付件路径），'
        '收到 human 确认后再实施）\n'
    )
    definition = role.get("definition") or {}
    runtime = definition.get("runtime")
    runtime_id = runtime.get("id") if isinstance(runtime, dict) else (str(runtime) if runtime else None)
    started = time.monotonic()
    try:
        text = utility.generate(conn, prompt, runtime_id=runtime_id)
    except Exception as exc:  # noqa: BLE001
        elapsed = time.monotonic() - started
        raise HTTPException(status_code=502, detail=f"生成画像失败（{elapsed:.1f}s）: {exc}")

    data = _extract_json(text)
    if data is None:
        elapsed = time.monotonic() - started
        snippet = (text or "")[:500]
        logger.warning(
            "role profile generation: no JSON slug=%s runtime=%s elapsed=%.1fs output=%r",
            slug, runtime_id or "default", elapsed, (text or "")[:2000],
        )
        raise HTTPException(
            status_code=502,
            detail=f"运行时未返回有效的 JSON 画像（{elapsed:.1f}s）。原始输出片段: {snippet}",
        )

    missing: list[str] = []
    if not isinstance(data.get("working_mode"), str) or not data["working_mode"].strip():
        missing.append("working_mode")
    if not isinstance(data.get("skill_description"), str) or not data["skill_description"].strip():
        missing.append("skill_description")
    if not isinstance(data.get("system_prompt"), str) or not data["system_prompt"].strip():
        missing.append("system_prompt")
    responsibilities = data.get("responsibilities")
    if not isinstance(responsibilities, list) or not any(
        isinstance(x, str) and x.strip() for x in responsibilities
    ):
        missing.append("responsibilities")

    elapsed = time.monotonic() - started
    if missing:
        snippet = (text or "")[:500]
        logger.warning(
            "role profile generation incomplete slug=%s runtime=%s elapsed=%.1fs missing=%s output=%r",
            slug, runtime_id or "default", elapsed, missing, (text or "")[:2000],
        )
        raise HTTPException(
            status_code=502,
            detail=(
                f"运行时返回的画像不完整（{elapsed:.1f}s；缺少/为空：{', '.join(missing)}）。"
                f"原始输出片段: {snippet}"
            ),
        )

    logger.info(
        "role profile generated slug=%s runtime=%s elapsed=%.1fs",
        slug, runtime_id or "default", elapsed,
    )
    return data


@router.post("/roles/{slug}/clone", status_code=201, response_model=RoleOut)
def clone_role(slug: str, conn=Depends(get_db), auth: Auth = Depends(require_human)):
    src = services.roles.get(conn, slug)
    if src is None:
        raise HTTPException(status_code=404, detail="role not found")
    from ..util import jloads
    definition = jloads(src["definition_json"], {})
    if src.get("avatar"):
        definition["avatar"] = src["avatar"]
    new_slug = f"{slug}-clone"
    return services.roles.create(conn, slug=new_slug, display_name=f"{src['display_name']} (clone)", definition=definition)


@router.post("/tools/estimate")
def estimate_tools(body: dict, conn=Depends(get_db)):
    allowlist = body.get("allowlist", [])
    return {"estimate": services.roles.estimate_tokens(allowlist)}
