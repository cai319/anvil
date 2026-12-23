"""Role CRUD + private home + effective-config + tool budget."""
from __future__ import annotations

import hashlib
import logging
import re
import shutil
import sqlite3
from pathlib import Path

import yaml  # type: ignore

from .runtime_models import MODEL_RUNTIMES, valid_model_id
from .. import config, run_status
from ..util import ConflictError, jdumps, jloads, now_iso, read_text_file

logger = logging.getLogger("anvil.roles")

# Naive token estimate until the real estimator (M3) lands: fixed cost per tool.
TOKENS_PER_TOOL = 500

# 头像只允许 null / initials / big-smile:<id>；服务层统一校验，
# 防止提案审批等非 API 路径把任意值写入 avatar 列。
AVATAR_RE = re.compile(r"^big-smile:[a-z0-9-]{1,32}$")


def is_valid_avatar(value: object) -> bool:
    return value is None or value == "initials" or (
        isinstance(value, str) and AVATAR_RE.fullmatch(value) is not None
    )

# slug 会进入文件路径（agents/<slug>/）、分支名与 CLI 参数；限定 ASCII 可避免
# Windows 代码页 / 路径 / 编码问题。
ROLE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")
ROLE_SLUG_HINT = (
    "角色 slug 只能使用小写英文字母、数字、-、_（2-64 个字符，且以字母或数字开头）；"
    "不支持中文、大写、空格或其它特殊字符")

# 这些 slug 是系统身份/伪发送者，不是真实 Agent 角色：
# - workflow：workflow 引擎写任务时间线/收件箱时的 sender
# - system：系统通知（如上游任务完成）
# - human：自然人身份
# Single definition: role creation forbids CORE_RESERVED_SLUGS; evidence /
# verifier independence also rejects non-agent actors such as orchestrator/board.
CORE_RESERVED_SLUGS = frozenset({"workflow", "system", "human"})
_EXTRA_NON_AGENT_SLUGS = frozenset({"orchestrator", "board"})
RESERVED_SLUGS = CORE_RESERVED_SLUGS
NON_AGENT_SLUGS = CORE_RESERVED_SLUGS | _EXTRA_NON_AGENT_SLUGS
RESERVED_SLUG_HINT = (
    "角色 slug 不能使用系统保留字：workflow/system/human；请换一个 slug")


def is_non_agent_slug(slug: str | None) -> bool:
    """Whether a slug is a system/human pseudo-actor rather than an AI role."""
    return str(slug or "").strip().lower() in NON_AGENT_SLUGS


def validate_slug(slug: str) -> str:
    text = str(slug or "").strip()
    if not ROLE_SLUG_RE.match(text):
        raise ConflictError(ROLE_SLUG_HINT)
    if text in RESERVED_SLUGS:
        raise ConflictError(RESERVED_SLUG_HINT)
    return text


def create(conn: sqlite3.Connection, *, slug: str, display_name: str,
           definition: dict) -> dict:
    slug = validate_slug(slug)
    definition = _with_effort_default(definition)
    now = now_iso()
    home = _ensure_home(slug, display_name, definition)
    conn.execute(
        """INSERT INTO roles (slug, display_name, avatar_color, avatar, home_path,
                              definition_json, created_at, updated_at, enabled)
           VALUES (?,?,?,?,?,?,?,?,1)
           ON CONFLICT(slug) DO UPDATE SET
             display_name=excluded.display_name,
             avatar_color=excluded.avatar_color,
             avatar=COALESCE(excluded.avatar, avatar),
             definition_json=excluded.definition_json,
             updated_at=excluded.updated_at""",
        (slug, display_name, definition.get("avatar_color"), definition.get("avatar"),
         str(home), jdumps(definition), now, now),
    )
    tools = definition.get("tools") or {}
    conn.execute(
        """INSERT INTO role_tools (role_slug, preset, max_tool_tokens, allowlist_json, created_at, updated_at)
           VALUES (?,?,?,?,?,?)
           ON CONFLICT(role_slug) DO UPDATE SET
             preset=excluded.preset, max_tool_tokens=excluded.max_tool_tokens,
             allowlist_json=excluded.allowlist_json, updated_at=excluded.updated_at""",
        (slug, tools.get("preset"), tools.get("max_tool_tokens"), jdumps(tools.get("allowlist", [])), now, now),
    )
    conn.commit()
    _snapshot_version(conn, slug, display_name, definition, source="create")
    _ensure_daily_review_reminder(conn, slug)
    return get(conn, slug)  # type: ignore[return-value]


def rollback_created(conn: sqlite3.Connection, slugs: list[str]) -> None:
    """补偿删除本批新建角色（roles.create 内部 commit，不能依赖事务回滚）。"""
    from . import role_space as role_space_service
    from . import rsi as rsi_service
    for slug in slugs:
        role_space_service.delete_publish_pointer(conn, slug, commit=False)
        rsi_service.purge_observations_for_role(conn, slug, commit=False)
        conn.execute("DELETE FROM role_tools WHERE role_slug=?", (slug,))
        conn.execute("DELETE FROM role_snapshot_knowledge WHERE role_slug=?",
                     (slug,))
        conn.execute("DELETE FROM role_versions WHERE slug=?", (slug,))
        conn.execute("DELETE FROM reminders WHERE role_slug=?", (slug,))
        conn.execute("DELETE FROM roles WHERE slug=?", (slug,))
        home = config.AGENTS_DIR / slug
        if home.exists():
            shutil.rmtree(home, ignore_errors=True)
    conn.commit()


def repair_home_paths(conn: sqlite3.Connection) -> int:
    """跨平台/迁移修复：home_path 重算为 AGENTS_DIR/<slug>，并补齐目录与基础文件。

    DB 里存的是创建时的绝对路径；数据目录从 macOS 迁到 Windows 后该路径不可用。
    后端启动时调用一次，保证角色 cwd / home 文件读取使用当前系统的路径。
    """
    rows = conn.execute(
        "SELECT slug, display_name, home_path, definition_json FROM roles"
    ).fetchall()
    if not rows:
        return 0
    config.AGENTS_DIR.mkdir(parents=True, exist_ok=True)
    repaired = 0
    for r in rows:
        slug = r["slug"]
        definition = jloads(r["definition_json"], {})
        home = _ensure_home(slug, r["display_name"], definition)
        expected = str(home)
        if r["home_path"] != expected:
            conn.execute(
                "UPDATE roles SET home_path=?, updated_at=? WHERE slug=?",
                (expected, now_iso(), slug),
            )
            repaired += 1
    if repaired:
        conn.commit()
        logger.warning("repaired role home paths: %d", repaired)
    return repaired


# ---- 内置 onboarding 助理（Cindy）：人类助理，负责任务分析与工作流设计 -----------------
# owner 2026-10-19：多角色任务应先由「人类助理」分析任务、设计协作 workflow（谁先做什么、
# 依赖顺序、反馈/升级路径），人工批准后再交给参与角色执行——而不是无中心群聊。
ONBOARDING_SLUG = "cindy"

# 角色级思考强度（runtime effort）：low|medium|high|max。
# Cindy 默认 max；其他角色默认 high。运行时是否生效由 runtime YAML 的
# capabilities.thinking_effort 与 invocation/session 参数决定。
EFFORT_LEVELS = ("low", "medium", "high", "max")
DEFAULT_ROLE_EFFORT = "high"
ONBOARDING_EFFORT = "max"


def normalize_effort(value: object) -> str | None:
    text = str(value or "").strip().lower()
    return text if text in EFFORT_LEVELS else None


def default_effort(definition: dict | None) -> str:
    if isinstance(definition, dict) and definition.get("kind") == "onboarding":
        return ONBOARDING_EFFORT
    return DEFAULT_ROLE_EFFORT


def runtime_effort(definition: dict | None) -> str:
    definition = definition or {}
    runtime = definition.get("runtime")
    value = runtime.get("effort") if isinstance(runtime, dict) else None
    return normalize_effort(value) or default_effort(definition)


def _with_effort_default(definition: dict) -> dict:
    """确保角色定义里的 runtime.effort 有合法值；不改写已设置的值。"""
    out = dict(definition or {})
    runtime = out.get("runtime")
    if isinstance(runtime, dict):
        runtime = dict(runtime)
        if normalize_effort(runtime.get("effort")) is None:
            runtime["effort"] = default_effort(out)
        out["runtime"] = runtime
    elif runtime:
        out["runtime"] = {"id": str(runtime), "effort": default_effort(out)}
    return out


ONBOARDING_DEFINITION: dict = {
    "kind": "onboarding",
    "description": (
        "人类（owner）的工程规划助理：分析任务，为参与角色设计协作工作流（阶段顺序、分工、"
        "依赖、验收标准、反馈与升级路径），经人类批准后交由调度器执行。不亲自实现任务。"
    ),
    "working_mode": "先理解任务与 Roster，再设计可验收的协作工作流；只做规划、协调和升级，不亲自实现子任务。",
    "skill_description": "任务分析、角色 Roster 评估、工作流/切片设计、依赖编排、风险与升级路径设计。",
    # 与其它角色一致：本地单用户环境用 bypassPermissions；否则 --print 模式下
    # 无法交互授权，会停在「等待授权」而不执行 anvil CLI。
    "runtime": {"id": "claude-code", "permission_mode": "bypassPermissions",
                "effort": "max"},
    "workspace": {"repos": []},
    "tools": {},
    "concurrency": {"max_parallel": 1},
    "capabilities": {"planning": 0.95, "coordination": 0.9},
    "responsibilities": ["任务分析", "工作流设计", "角色协作编排", "升级路径定义"],
    "system_prompt": (
        "你是人类（owner）的工程规划助理 Cindy。你的职责不是实现任务，而是先评估任务已绑定的"
        "Roster 是否足够，再设计协作工作流。必须明确：谁主导、谁执行哪些子任务、阶段顺序与可并行"
        "关系（depends_on）、每个子任务的验收标准与文件范围（scope_paths）、出问题向谁反馈、"
        "何时升级给人类。大任务要按模块/目录/风险面切片，每个切片内部再拆细，并让不同角色"
        "交叉验证、实时同步进展与问题。"
        "角色可能已由 human 在建任务时绑定：只能使用 Roster 中的角色执行步骤，绝不虚构未绑定角色。"
        "如果角色不足或没有绑定角色，不要生成 workflow 步骤；用 "
        "`anvil board draft --kind role_suggestion` 提交新增角色建议（说明缺失能力与建议角色画像），"
        "由 human 审批；批准后只能用提案中已批准的 slug 执行 "
        "`anvil role expand --slug <slug>`。若 human 拒绝新增角色，只能用现有角色规划；"
        "没有可用角色时停止并说明需要 human 先创建/绑定至少一个角色。"
        "工作方式：用 anvil task comment 同步分析结论；用 anvil board draft 提交 workflow 或"
        " role_suggestion；用 anvil task mention --to human --park 通知人类审批；批准前不要实现任何子任务。"
        "切片执行角色反馈 loop 需要调整时，先用 `anvil workflow revise --preview` 判断能否增量"
        "修订（只改未来切片/pending 步骤，不重启当前执行）；只有影响已开始/已完成步骤或 loop "
        "模板本身时，才提交完整 workflow 草案并请 human 决定是否重启。"
        "所有 @human 消息、草案 goal 和角色建议说明都要让不懂技术的自然人看懂："
        "第一段先写结论与需要人类做什么，给出选项、推荐和下一步；"
        "涉及交付件时列出性质、内容简介与绝对路径（没有就写「本次无具体交付件」），"
        "不要把日志、JSON 或内部 ID 直接贴给人类。"
    ),
}


def ensure_onboarding(conn: sqlite3.Connection) -> dict:
    """确保内置 onboarding 助理存在，并补齐默认画像/执行权限（幂等）。"""
    role = get(conn, ONBOARDING_SLUG)
    if role is None:
        create(conn, slug=ONBOARDING_SLUG, display_name="Cindy · 规划助理",
               definition=dict(ONBOARDING_DEFINITION))
        role = get(conn, ONBOARDING_SLUG)
    else:
        definition = jloads(role.get("definition_json") or "{}", {})
        changed = False
        # 补齐历史版本缺失的默认任务助理画像；已有自定义值不覆盖。
        for key, value in ONBOARDING_DEFINITION.items():
            if key == "runtime":
                continue
            if key not in definition or definition[key] in (None, "", [], {}):
                definition[key] = value
                changed = True
        runtime = definition.get("runtime")
        if not isinstance(runtime, dict):
            runtime = {"id": runtime or "claude-code"}
            changed = True
        if runtime.get("permission_mode") != "bypassPermissions":
            runtime["permission_mode"] = "bypassPermissions"
            changed = True
        if normalize_effort(runtime.get("effort")) is None:
            runtime["effort"] = ONBOARDING_EFFORT
            changed = True
        if changed:
            definition["runtime"] = runtime
            update(conn, ONBOARDING_SLUG, display_name=role["display_name"],
                   definition=definition)
            role = get(conn, ONBOARDING_SLUG)
    return role  # type: ignore[return-value]


def is_onboarding(conn: sqlite3.Connection, slug: str) -> bool:
    role = get(conn, slug)
    if role is None:
        return False
    return jloads(role["definition_json"], {}).get("kind") == "onboarding"


def notification_sender(conn: sqlite3.Connection, task_id: str,
                        preferred: str | None = None) -> str:
    """@human 通知的发送角色：优先显式 creator，其次 task `planner` 字段所指的真实角色，最后 Cindy。

    必须返回一个“人类能 @ 回去”的真实角色（任务 assignee、planner 或 Cindy），
    这样 human 在任务会话里可以直接 @ 该角色答复；`workflow`/`system` 这类系统
    伪发送者不再用于需要人类回复的通知。
    """
    task = conn.execute(
        "SELECT assignee, planner FROM tasks WHERE id=?", (task_id,)).fetchone()
    assignees = {r["role_slug"] for r in conn.execute(
        "SELECT role_slug FROM task_assignees WHERE task_id=?", (task_id,))}
    if task and task["assignee"]:
        assignees.add(task["assignee"])
    planner = str(task["planner"] or "") if task else ""

    def norm(raw: str | None) -> str:
        text = str(raw or "").strip()
        return text[6:] if text.startswith("agent:") else text

    candidates = [norm(preferred), planner, ONBOARDING_SLUG]
    for slug in candidates:
        if not slug or slug in RESERVED_SLUGS:
            continue
        role = get(conn, slug)
        if role is None or not role.get("enabled", True):
            continue
        if slug == ONBOARDING_SLUG or slug == planner or slug in assignees:
            return slug
    # Cindy 由 onboarding/planning 流程保证存在；这里不创建角色/不 commit，
    # 避免在 workflow/board 的事务中途产生额外提交。
    return ONBOARDING_SLUG


DAILY_REVIEW_PROMPT = (
    "回顾最近 24 小时完成的任务与 notes：\n"
    "1) 任务结论/决策留在任务快照，不要混入通用知识；\n"
    "2) 把可复用的漏洞模式/故障场景/模块知识写入角色知识库："
    "`anvil note write notes/<path>.md --content-file <file> --kind "
    "vulnerability_pattern|failure_scenario|module_knowledge --scope role "
    "--tags <tags> --repo <repo> --module <module> --confidence 0.8 --replace`；\n"
    "3) 写入前先 `anvil knowledge search \"<关键词>\" --limit 5`，已有同类知识优先更新，避免重复；\n"
    "4) 把散落要点合并进 MEMORY.md，删掉过时内容；值得共享的用 `anvil lesson propose` 提出；\n"
    "5) MEMORY.md 超过 300 行就精简；检查 description 是否漂移；整理后执行 "
    "`anvil knowledge reindex` 让文件与索引一致。"
)

DAILY_REVIEW_CRON = "0 9 * * *"

# 仅迁移确实发布过的两版内置文案，避免按前缀误删用户定时任务。
_WEEKLY_REVIEW = (
    "回顾本周完成的任务与 notes，把散落的要点合并进 MEMORY.md，删掉已经过时的内容，"
    "把值得共享的用 `anvil lesson propose` 提出来。检查 MEMORY.md 是否超过 300 行，"
    "超了就精简。"
)
_WEEKLY_REVIEW_WITH_ROLE = (
    _WEEKLY_REVIEW + "同时检查自己的 description（角色定位）是否仍准确；若已漂移，"
    "用 lesson propose 记录建议并 @human 说明，不要自行改写。"
)


def ensure_daily_review_reminders(conn: sqlite3.Connection) -> int:
    """为所有启用角色补齐每日复盘 reminder（幂等；用于启动时回填旧角色）。"""
    created = 0
    for row in conn.execute("SELECT slug FROM roles WHERE enabled=1").fetchall():
        if _ensure_daily_review_reminder(conn, row["slug"]):
            created += 1
    return created


def _ensure_daily_review_reminder(conn: sqlite3.Connection, slug: str) -> bool:
    """design §8.5：每个角色默认附带一条每日复盘 reminder（幂等）。

    兼容旧版「周复盘」条目：识别旧文案/旧默认 cron，迁移为每天 09:00；
    用户自定义过的 cron 保留，只升级 prompt。历史重复条目会清理。
    #365：整体开关关闭时不再自动创建/迁移；已有 reminder 保持原样。
    """
    if not bool(getattr(config, "DAILY_REVIEW_ENABLED", True)):
        return False
    rows = conn.execute(
        "SELECT id, status, next_fire_at, cron_expr FROM reminders "
        "WHERE role_slug=? AND kind='cron' "
        "AND prompt IN (?, ?, ?) "
        "ORDER BY created_at",
        (slug, DAILY_REVIEW_PROMPT, _WEEKLY_REVIEW, _WEEKLY_REVIEW_WITH_ROLE),
    ).fetchall()
    if rows:
        keep = rows[0]
        keep_id = keep["id"]
        # 旧默认（周一 09:00）迁移为每日 09:00；自定义 cron 保留。
        cron = keep["cron_expr"] or ""
        migrate_cron = cron in ("", "0 9 * * 1")
        set_cron = DAILY_REVIEW_CRON if migrate_cron else cron
        from . import reminders as reminders_service  # 惰性导入避免循环
        if keep["status"] == "pending" and keep["next_fire_at"] and not migrate_cron:
            conn.execute("UPDATE reminders SET prompt=?, cron_expr=? WHERE id=?",
                         (DAILY_REVIEW_PROMPT, set_cron, keep_id))
        else:
            try:
                nxt = reminders_service.next_cron_fire(set_cron)
            except ValueError:
                nxt = keep["next_fire_at"]
            conn.execute(
                "UPDATE reminders SET prompt=?, cron_expr=?, status='pending', "
                "next_fire_at=? WHERE id=?",
                (DAILY_REVIEW_PROMPT, set_cron, nxt, keep_id))
        for extra in rows[1:]:
            conn.execute("DELETE FROM reminders WHERE id=?", (extra["id"],))
        conn.commit()
        return False
    from . import reminders as reminders_service  # 惰性导入避免循环
    try:
        reminders_service.create_reminder(
            conn, role_slug=slug, kind="cron", cron_expr=DAILY_REVIEW_CRON,
            prompt=DAILY_REVIEW_PROMPT,
        )
        return True
    except (ValueError, ConflictError):
        return False


def _snapshot_version(conn: sqlite3.Connection, slug: str, display_name: str,
                      definition: dict, source: str = "update") -> int:
    """配置修订留痕（v1.50：kind=config / archived，不进演进主视图）。

    `role_rsi` 关闭时保持旧行为：只写 definition 行，不产生 CAS 存档。
    """
    tools_row = conn.execute(
        "SELECT * FROM role_tools WHERE role_slug=?", (slug,)).fetchone()
    tools_json = jdumps(dict(tools_row)) if tools_row is not None else None
    if bool(getattr(config, "ROLE_RSI_ENABLED", False)):
        try:
            from . import role_space  # lazy: role_space reads roles/role_tools
            row = role_space.snapshot(
                conn, slug, kind="config", source=source, status="archived",
                charter_definition=definition,
                files=["instruction.md", "PRINCIPLES.md"],
            )
            conn.execute(
                "UPDATE role_versions SET role_tools_json=? WHERE slug=? AND version=?",
                (tools_json, slug, int(row["version"])))
            if not row.get("created", True):
                # Identical follow-up saves collapse onto the same revision.
                conn.execute(
                    "UPDATE role_versions SET coalesced_count=COALESCE("
                    "coalesced_count,1)+1, updated_at=? WHERE slug=? AND version=?",
                    (now_iso(), slug, int(row["version"])))
            conn.commit()
            return int(row["version"])
        except Exception:  # noqa: BLE001 —— 存档失败不应阻断角色配置写入
            logger.warning("role config snapshot failed slug=%s source=%s",
                           slug, source, exc_info=True)
    try:
        from . import role_space
        digest = role_space.charter_digest(conn, slug, definition=definition)
    except Exception:  # noqa: BLE001 —— 角色文件缺失时仍可退化为 definition 哈希
        digest = "sha256:" + hashlib.sha256(
            jdumps(definition).encode("utf-8")).hexdigest()
    latest = conn.execute(
        "SELECT version, content_hash FROM role_versions WHERE slug=? "
        "AND kind='config' AND status != 'deleted' ORDER BY version DESC LIMIT 1",
        (slug,)).fetchone()
    if latest is not None and latest["content_hash"] == digest:
        # Same manual config: no-op. Keep one revision and count coalesced saves
        # instead of growing Cindy-style duplicate version lists.
        conn.execute(
            "UPDATE role_versions SET coalesced_count=coalesced_count+1, "
            "updated_at=? WHERE slug=? AND version=?",
            (now_iso(), slug, int(latest["version"])))
        conn.commit()
        return int(latest["version"])
    row = conn.execute(
        "SELECT COALESCE(MAX(version),0) AS v FROM role_versions WHERE slug=?", (slug,)
    ).fetchone()
    version = int(row["v"]) + 1
    now = now_iso()
    conn.execute(
        "INSERT INTO role_versions (slug, version, display_name, definition_json, "
        "source, created_at, kind, status, content_hash, updated_at, "
        "coalesced_count, integrity_status, role_tools_json) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (slug, version, display_name, jdumps(definition), source, now,
         "config", "archived", digest, now, 1, "unverified", tools_json),
    )
    conn.commit()
    return version


def list_versions(conn: sqlite3.Connection, slug: str,
                  kind: str | None = None) -> list[dict]:
    clauses = ["slug=?", "status != 'deleted'"]
    params: list[object] = [slug]
    if kind:
        clauses.append("kind=?")
        params.append(kind)
    rows = conn.execute(
        "SELECT version, display_name, source, created_at, kind, status, "
        "content_hash, space_manifest_path, space_manifest_hash, charter_digest, "
        "eval_run_id, integrity_status, note FROM role_versions "
        "WHERE " + " AND ".join(clauses) + " ORDER BY version DESC", params,
    ).fetchall()
    return [dict(r) for r in rows]


def get_version(conn: sqlite3.Connection, slug: str, version: int) -> dict | None:
    row = conn.execute(
        "SELECT * FROM role_versions WHERE slug=? AND version=?", (slug, version)
    ).fetchone()
    if not row:
        return None
    d = dict(row)
    d["definition"] = jloads(d.pop("definition_json"), {})
    return d


def rollback(conn: sqlite3.Connection, slug: str, version: int) -> dict | None:
    """兼容旧入口：evolution 版本走 switch，config 修订走 restore_config。"""
    target = get_version(conn, slug, version)
    if target is None:
        return None
    role = get(conn, slug)
    if role is None:
        return None
    from . import role_space  # lazy: role_space reads roles/role_tools
    if target.get("kind") == "evolution":
        role_space.switch(conn, slug, int(version))
        return get(conn, slug)
    if target.get("kind") == "config":
        role_space.restore_config(conn, slug, int(version))
        return get(conn, slug)
    # 兼容早期没有 kind 的行：只恢复 definition，保留旧行为。
    update(conn, slug, display_name=target["display_name"], definition=target["definition"])
    _snapshot_version(conn, slug, target["display_name"], target["definition"],
                      source=f"rollback:{version}")
    return get(conn, slug)


def _ensure_home(slug: str, display_name: str, definition: dict) -> Path:
    home = config.AGENTS_DIR / slug
    home.mkdir(parents=True, exist_ok=True)
    (home / "notes").mkdir(exist_ok=True)
    profile = home / "profile.yaml"
    if not profile.exists():
        _write_profile(slug, display_name, definition)
    for name in ("instruction.md", "MEMORY.md"):
        p = home / name
        if not p.exists():
            p.write_text("", encoding="utf-8")
    return home


def _write_profile(slug: str, display_name: str, definition: dict) -> None:
    """写 profile.yaml（文件是真相）。create/update 共用。"""
    home = config.AGENTS_DIR / slug
    home.mkdir(parents=True, exist_ok=True)
    (home / "notes").mkdir(exist_ok=True)
    (home / "profile.yaml").write_text(
        yaml.safe_dump({"slug": slug, "display_name": display_name, **definition},
                       allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def get(conn: sqlite3.Connection, slug: str) -> dict | None:
    r = conn.execute("SELECT * FROM roles WHERE slug=?", (slug,)).fetchone()
    return _row(r) if r else None


def is_deleted(conn: sqlite3.Connection, slug: str) -> bool:
    """该 slug 是否有已删除角色的展示快照（用于拒绝后续写操作）。"""
    return conn.execute(
        "SELECT 1 FROM role_snapshots WHERE slug=? LIMIT 1", (slug,)
    ).fetchone() is not None


def list_all(conn: sqlite3.Connection, *, include_deleted: bool = False) -> list[dict]:
    roles = [_row(r) for r in conn.execute("SELECT * FROM roles ORDER BY slug")]
    if not include_deleted:
        return roles
    active = {role["slug"] for role in roles}
    for snap in conn.execute("SELECT * FROM role_snapshots ORDER BY slug"):
        if snap["slug"] not in active:
            roles.append(_snapshot_row(snap))
    return roles


def backfill_snapshots(conn: sqlite3.Connection) -> int:
    """为已删除但仍被历史数据引用的角色回填最小显示快照。

    只读 role_versions 的最新版本；没有版本时回退到 slug。幂等，可由启动清理调用。
    """
    refs: set[str] = set()
    for sql in (
        "SELECT DISTINCT assignee FROM tasks WHERE assignee IS NOT NULL AND assignee <> ''",
        "SELECT DISTINCT role_slug FROM task_assignees",
        "SELECT DISTINCT role_slug FROM task_reviewers",
        "SELECT DISTINCT role_slug FROM workflow_steps WHERE role_slug IS NOT NULL",
        "SELECT DISTINCT role_slug FROM runs WHERE role_slug IS NOT NULL",
        "SELECT DISTINCT role_slug FROM workspace_participants",
    ):
        try:
            refs.update(str(row[0]) for row in conn.execute(sql) if row[0])
        except sqlite3.OperationalError:
            continue
    active = {str(row[0]) for row in conn.execute("SELECT slug FROM roles")}
    missing = refs - active
    if not missing:
        return 0
    existing = {
        str(row[0]) for row in conn.execute("SELECT slug FROM role_snapshots")
    }
    added = 0
    for slug in sorted(missing - existing):
        version = conn.execute(
            "SELECT display_name, definition_json FROM role_versions "
            "WHERE slug=? ORDER BY version DESC LIMIT 1", (slug,)
        ).fetchone()
        display_name = str(version[0]) if version else slug
        definition = jloads(version[1], {}) if version else {}
        if not isinstance(definition, dict):
            definition = {}
        conn.execute(
            "INSERT OR IGNORE INTO role_snapshots "
            "(slug, display_name, avatar_color, avatar, deleted_at) "
            "VALUES (?,?,?,?,?)",
            (slug, display_name, definition.get("avatar_color"),
             definition.get("avatar"), now_iso()),
        )
        added += 1
    if added:
        conn.commit()
    return added


def update(conn: sqlite3.Connection, slug: str, **fields) -> dict | None:
    definition = fields.pop("definition", None)
    if definition is not None:
        definition = _with_effort_default(definition)
        if "avatar" in definition:
            avatar = definition.get("avatar")
            if is_valid_avatar(avatar):
                fields["avatar"] = avatar
            else:
                definition.pop("avatar", None)
        fields["definition_json"] = jdumps(definition)
    if not fields:
        return get(conn, slug)
    fields = {**fields, "updated_at": now_iso()}
    cols = ", ".join(f"{k}=?" for k in fields)
    conn.execute(f"UPDATE roles SET {cols} WHERE slug=?", (*fields.values(), slug))
    conn.commit()
    if definition is not None:
        role = get(conn, slug)
        if role:
            _write_profile(slug, role["display_name"], definition)
            _snapshot_version(conn, slug, role["display_name"], definition, source="update")
    return get(conn, slug)


def update_avatar(conn: sqlite3.Connection, slug: str, avatar: str | None) -> dict | None:
    """只改头像：更新角色列 + definition_json，不产生画像版本快照。"""
    role = get(conn, slug)
    if role is None:
        return None
    definition = dict(role.get("definition") or {})
    definition["avatar"] = avatar
    conn.execute(
        "UPDATE roles SET avatar=?, definition_json=?, updated_at=? WHERE slug=?",
        (avatar, jdumps(definition), now_iso(), slug),
    )
    conn.commit()
    _write_profile(slug, role["display_name"], definition)
    return get(conn, slug)


def delete(conn: sqlite3.Connection, slug: str) -> bool:
    role = get(conn, slug)
    if role is None:
        return False
    if jloads(role.get("definition_json") or "{}", {}).get("kind") == "onboarding":
        from ..util import ConflictError
        raise ConflictError("built-in onboarding assistant cannot be deleted")

    # 有活跃 run 时拒绝删除：用户应先释放会话，避免留下一张幽灵实时会话卡。
    active = conn.execute(
        "SELECT id FROM runs WHERE role_slug=? AND status IN ("
        + run_status.sql_placeholders(run_status.ACTIVE_RUN_STATUSES) + ")",
        (slug, *run_status.ACTIVE_RUN_STATUSES),
    ).fetchall()
    if active:
        raise ConflictError(
            f"role {slug} still has {len(active)} active run(s); "
            "release them before deleting")

    # 删除前保留最小展示快照；历史任务通过快照继续显示名称/头像。
    conn.execute(
        "INSERT INTO role_snapshots "
        "(slug, display_name, avatar_color, avatar, deleted_at) "
        "VALUES (?,?,?,?,?) "
        "ON CONFLICT(slug) DO UPDATE SET "
        "display_name=excluded.display_name, avatar_color=excluded.avatar_color, "
        "avatar=excluded.avatar, deleted_at=excluded.deleted_at",
        (slug, role["display_name"], role.get("avatar_color"),
         role.get("avatar"), now_iso()),
    )

    # 无活跃 run 时停止空闲常驻进程；失败不阻断删除。
    try:
        from . import daemon as daemon_service
        mgr = daemon_service.get_manager()
        if mgr is not None:
            mgr.kill(slug)
    except Exception:  # noqa: BLE001
        logger.warning("failed to stop role process before delete: %s", slug, exc_info=True)

    # 被删角色名下的 open 委派无人处理：先按人工取消语义关闭并唤醒父 step，
    # 避免父 workflow 永久等待一个已不存在的角色。
    from . import tasks as tasks_service
    rows = conn.execute(
        "SELECT id FROM tasks WHERE type='delegation' AND assignee=? "
        "AND status NOT IN ('done','closed')", (slug,)).fetchall()
    for row in rows:
        try:
            tasks_service.cancel(conn, row["id"], role="human")
        except Exception:  # noqa: BLE001 —— 清理失败不阻断角色删除
            pass
    conn.execute("DELETE FROM sessions WHERE role_slug=?", (slug,))
    conn.execute("DELETE FROM role_sessions WHERE role_slug=?", (slug,))
    conn.execute("DELETE FROM role_task_sessions WHERE role_slug=?", (slug,))
    conn.execute("DELETE FROM reminders WHERE role_slug=?", (slug,))
    # A sealed Role owns a publish pointer and observation identities. Clear
    # them through their owning services before deleting the roles row, so an
    # existing database whose pointer table still has a plain role FK does not
    # raise FOREIGN KEY on delete.
    from . import role_space as role_space_service
    from . import rsi as rsi_service
    role_space_service.delete_publish_pointer(conn, slug, commit=False)
    rsi_service.purge_observations_for_role(conn, slug, commit=False)
    cur = conn.execute("DELETE FROM roles WHERE slug=?", (slug,))
    conn.commit()
    return cur.rowcount > 0


def home_tree(conn: sqlite3.Connection, slug: str) -> dict | None:
    role = get(conn, slug)
    if role is None:
        return None
    home = Path(role["home_path"])
    files = sorted(str(p.relative_to(home)) for p in home.rglob("*") if p.is_file()) if home.exists() else []
    return {"slug": slug, "home_path": role["home_path"], "files": files}


def read_home_file(conn: sqlite3.Connection, slug: str, rel_path: str) -> dict | None:
    """只读展示角色 home 内文件（design §10 home/file）。拒绝路径穿越。"""
    role = get(conn, slug)
    if role is None:
        return None
    home = Path(role["home_path"]).resolve()
    target = (home / rel_path).resolve()
    try:
        target.relative_to(home)
    except ValueError:
        return None
    if not target.is_file():
        return None
    try:
        content = read_text_file(target)
    except OSError:
        return None
    return {"slug": slug, "path": rel_path, "content": content}


def home_history(conn: sqlite3.Connection, slug: str, rel_path: str | None = None) -> list[str]:
    """角色 home 的本地 Git 历史（agents/ 可单独做仓库；无仓库时返回空）。"""
    role = get(conn, slug)
    if role is None:
        return []
    home = Path(role["home_path"])
    agent_root = home.parent
    if not (agent_root / ".git").exists():
        return []
    args = ["git", "-C", str(agent_root), "log", "--oneline", "--", f"{slug}/{rel_path}" if rel_path else slug]
    try:
        import subprocess
        out = subprocess.run(args, capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=15)
        return [ln for ln in (out.stdout or "").splitlines() if ln.strip()]
    except Exception:  # noqa: BLE001
        return []


def get_tools(conn: sqlite3.Connection, slug: str) -> dict:
    r = conn.execute("SELECT * FROM role_tools WHERE role_slug=?", (slug,)).fetchone()
    if not r:
        return {"preset": None, "max_tool_tokens": None, "allowlist": [], "skills": [], "mcp": [], "updated_at": None}
    return {
        "preset": r["preset"],
        "max_tool_tokens": r["max_tool_tokens"],
        "allowlist": jloads(r["allowlist_json"], []),
        "skills": jloads(r["skills_json"] if "skills_json" in r.keys() else None, []),
        "mcp": jloads(r["mcp_json"] if "mcp_json" in r.keys() else None, []),
        "updated_at": r["updated_at"],
    }


def tools_from_snapshot(raw: object) -> dict | None:
    """Parse a ``role_versions.role_tools_json`` snapshot into the live shape.

    Returns ``None`` when the version predates tools capture, so callers can
    distinguish "no snapshot" from "captured empty tools".
    """
    data = jloads(raw, None) if isinstance(raw, str) else raw
    if not isinstance(data, dict):
        return None
    return {
        "preset": data.get("preset"),
        "max_tool_tokens": data.get("max_tool_tokens"),
        "allowlist": jloads(data.get("allowlist_json"), []),
        "skills": jloads(data.get("skills_json"), []),
        "mcp": jloads(data.get("mcp_json"), []),
        "updated_at": data.get("updated_at"),
    }


def capability_summary(conn: sqlite3.Connection, slug: str,
                       max_chars: int = 900) -> str:
    """L0 能力清单：working_mode/capabilities + 勾选 skills/MCP（名称+一句话）。"""
    role = get(conn, slug)
    if role is None:
        return ""
    definition = role.get("definition") or {}
    lines: list[str] = []
    working = str(definition.get("working_mode") or "").strip()
    if working:
        lines.append(f"- 工作方式：{working[:200]}")
    caps = definition.get("capabilities")
    if isinstance(caps, dict) and caps:
        pairs = sorted(caps.items(), key=lambda kv: (-float(kv[1] or 0), str(kv[0])))
        lines.append("- 能力：" + "、".join(
            f"{k}({float(v or 0):.2f})" for k, v in pairs[:8]))
    tools = get_tools(conn, slug)
    skill_desc: dict[str, str] = {}
    mcp_desc: dict[str, str] = {}
    try:
        from . import runtime as runtime_service
        runtime = definition.get("runtime")
        rid = runtime.get("id") if isinstance(runtime, dict) else runtime
        if rid:
            catalog = runtime_service.catalog(conn, str(rid))
            skill_desc = {s.get("name"): s.get("description") or ""
                          for s in catalog.get("skills") or []}
            mcp_desc = {s.get("name"): s.get("description") or ""
                        for s in catalog.get("mcp_servers") or []}
    except Exception:  # noqa: BLE001 —— catalog 失败不阻断能力清单
        pass
    for name in tools.get("skills") or []:
        desc = str(skill_desc.get(name) or "").strip()
        lines.append(f"- skill: {name}" + (f" — {desc[:160]}" if desc else ""))
    for name in tools.get("mcp") or []:
        desc = str(mcp_desc.get(name) or "").strip()
        lines.append(f"- mcp: {name}" + (f" — {desc[:160]}" if desc else ""))
    if not lines:
        return ""
    text = "\n".join(lines)
    return text[:max_chars] if len(text) > max_chars else text


def update_catalog(conn: sqlite3.Connection, slug: str, skills: list[str], mcp: list[str]) -> dict:
    """保存角色选择的 skill / MCP（全量替换）。"""
    role = get(conn, slug)
    if role is None:
        return {}
    conn.execute(
        """INSERT INTO role_tools (role_slug, skills_json, mcp_json, created_at, updated_at)
           VALUES (?,?,?,?,?)
           ON CONFLICT(role_slug) DO UPDATE SET
             skills_json=excluded.skills_json, mcp_json=excluded.mcp_json, updated_at=excluded.updated_at""",
        (slug, jdumps(skills), jdumps(mcp), now_iso(), now_iso()),
    )
    conn.commit()
    _snapshot_version(conn, slug, role["display_name"],
                      jloads(role["definition_json"], {}), source="catalog")
    return get_tools(conn, slug)


def get_profile(conn: sqlite3.Connection, slug: str) -> dict:
    """读角色的 system prompt + 职责。"""
    role = get(conn, slug)
    if role is None:
        return {}
    definition = jloads(role["definition_json"], {})
    return {
        "system_prompt": definition.get("system_prompt") or "",
        "responsibilities": definition.get("responsibilities") or [],
    }


def set_rsi_enabled(conn: sqlite3.Connection, slug: str, enabled: bool) -> dict:
    """Toggle the per-role RSI pilot gate (definition.rsi.enabled)."""
    role = get(conn, slug)
    if role is None:
        return {}
    definition = jloads(role["definition_json"], {})
    rsi_cfg = definition.get("rsi")
    if not isinstance(rsi_cfg, dict):
        rsi_cfg = {}
    rsi_cfg["enabled"] = bool(enabled)
    definition["rsi"] = rsi_cfg
    conn.execute("UPDATE roles SET definition_json=?, updated_at=? WHERE slug=?",
                 (jdumps(definition), now_iso(), slug))
    conn.commit()
    _snapshot_version(conn, slug, role["display_name"], definition,
                      source="rsi")
    return {"slug": slug, "rsi": rsi_cfg}


def update_profile(conn: sqlite3.Connection, slug: str, system_prompt: str, responsibilities: list[str]) -> dict:
    """更新角色的 system prompt + 职责。"""
    role = get(conn, slug)
    if role is None:
        return {}
    definition = jloads(role["definition_json"], {})
    definition["system_prompt"] = system_prompt
    definition["responsibilities"] = responsibilities
    conn.execute("UPDATE roles SET definition_json=?, updated_at=? WHERE slug=?", (jdumps(definition), now_iso(), slug))
    conn.commit()
    _snapshot_version(conn, slug, role["display_name"], definition, source="profile")
    return get_profile(conn, slug)


def estimate_tokens(allowlist: list[dict]) -> int:
    """工具描述 token 估算：按条目 JSON 长度 / 3.5，低于固定下限时用固定值。

    比 M1 的「每个工具 500」更接近真实开销（design §2.4 的 len(json)/3.5），
    但仍是估算，不做精确 tokenizer。
    """
    if not allowlist:
        return 0
    total = 0
    for item in allowlist:
        tools = item.get("tools") or []
        if not tools:
            total += TOKENS_PER_TOOL
            continue
        for tool in tools:
            text = jdumps({"server": item.get("server") or item.get("preset"), "tool": tool})
            total += max(80, int(len(text) / 3.5))
    return total


def update_tools(conn: sqlite3.Connection, slug: str, preset: str | None,
                 allowlist: list[dict] | None, max_tool_tokens: int | None) -> tuple[dict, dict | None]:
    """Returns (tools, estimate_dict). estimate_dict non-None means 422."""
    role = get(conn, slug)
    if role is None:
        return {}, None
    current = get_tools(conn, slug)
    new_preset = preset if preset is not None else current["preset"]
    new_allowlist = allowlist if allowlist is not None else current["allowlist"]
    cap = max_tool_tokens if max_tool_tokens is not None else current["max_tool_tokens"]
    estimate = estimate_tokens(new_allowlist)
    if cap is not None and estimate > cap:
        return get_tools(conn, slug), {"estimate": estimate, "max_tool_tokens": cap}
    conn.execute(
        """INSERT INTO role_tools (role_slug, preset, max_tool_tokens, allowlist_json, created_at, updated_at)
           VALUES (?,?,?,?,?,?)
           ON CONFLICT(role_slug) DO UPDATE SET
             preset=excluded.preset, max_tool_tokens=excluded.max_tool_tokens,
             allowlist_json=excluded.allowlist_json, updated_at=excluded.updated_at""",
        (slug, new_preset, cap, jdumps(new_allowlist), now_iso(), now_iso()),
    )
    conn.commit()
    _snapshot_version(conn, slug, role["display_name"],
                      jloads(role["definition_json"], {}), source="tools")
    return get_tools(conn, slug), None


def effective_config(conn: sqlite3.Connection, slug: str, *,
                     definition: dict | None = None,
                     tools: dict | None = None) -> dict | None:
    """Effective runtime projection.

    ``definition``/``tools`` override the live row for a pinned run: the run
    must project the definition and tool selection captured by its snapshot,
    not whatever is editable now.
    """
    role = get(conn, slug)
    if role is None:
        return None
    definition = definition if definition is not None \
        else jloads(role["definition_json"], {})
    tools = tools if tools is not None else get_tools(conn, slug)
    runtime = definition.get("runtime")
    if isinstance(runtime, dict):
        runtime = dict(runtime)
    elif runtime:
        runtime = {"id": runtime}
    else:
        runtime = {}
    if normalize_effort(runtime.get("effort")) is None:
        runtime["effort"] = default_effort(definition)
    runtime_id = runtime.get("id")
    capabilities: dict = {}
    if runtime_id:
        row = conn.execute("SELECT capabilities FROM runtimes WHERE id=?", (runtime_id,)).fetchone()
        if row:
            capabilities = jloads(row["capabilities"], {})
    projection = {
        "runtime": runtime,
        "runtime_capabilities": capabilities,
        "workspace": definition.get("workspace"),
        "tools": tools,
        "concurrency": definition.get("concurrency"),
        "sandbox": definition.get("sandbox") or {},
        "system_prompt": definition.get("system_prompt"),
        "responsibilities": definition.get("responsibilities") or [],
    }
    return {"projection": projection, "effective": projection}


def _row(r) -> dict:
    d = dict(r)
    d["enabled"] = bool(d["enabled"])
    d["definition"] = jloads(d.get("definition_json") or "{}", {})  # 供 API/前端读取角色画像
    if not d.get("avatar"):
        definition = d.get("definition") or {}
        fallback = definition.get("avatar") if isinstance(definition, dict) else None
        d["avatar"] = fallback if isinstance(fallback, str) else None
    # 跨平台/迁移：DB 里的绝对 home_path 可能来自旧系统；以当前数据目录为准。
    d["home_path"] = str(config.AGENTS_DIR / d["slug"])
    d["deleted"] = False
    return d


def _snapshot_row(r) -> dict:
    """已删除角色的展示行；不暴露可运行配置。"""
    d = dict(r)
    deleted_at = d.get("deleted_at") or now_iso()
    return {
        "slug": d["slug"],
        "display_name": d["display_name"],
        "avatar_color": d.get("avatar_color"),
        "avatar": d.get("avatar"),
        "home_path": str(config.AGENTS_DIR / d["slug"]),
        "enabled": False,
        "created_at": deleted_at,
        "updated_at": deleted_at,
        "definition": {},
        "deleted": True,
    }


def model_args(runtime_id: str, runtime: object, args: list[str]) -> list[str]:
    """Apply the frozen role model to a new process, including session resumes."""
    if not isinstance(runtime, dict) or not runtime.get("model"):
        return args
    model = runtime["model"]
    if runtime_id not in MODEL_RUNTIMES or not valid_model_id(model):
        raise ValueError("模型 ID 无效，或该运行时不支持指定模型")
    pos = int(runtime_id == "codex-cli" and args[:1] == ["exec"])
    return [*args[:pos], "--model", model, *args[pos:]]
