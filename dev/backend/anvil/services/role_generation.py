"""Role profile generation shared by the sync API and background jobs (#453)."""
from __future__ import annotations

import logging
import sqlite3
import time

from . import roles as roles_service
from . import utility

logger = logging.getLogger("anvil.roles")


class RoleGenerationError(RuntimeError):
    """Generation failure carrying the HTTP status/detail used by the API."""

    def __init__(self, detail: str, *, status_code: int = 502) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


_PROMPT_TEMPLATE = (
    "根据以下对 AI 角色的简短描述，生成该角色的完整画像，只返回 JSON（不要 markdown 代码块）：\n"
    "角色描述：{brief}\n\n"
    "JSON 字段：\n"
    '  "working_mode": 工作模式（一句话：自主性/协作方式/关注点）\n'
    '  "skill_description": 职业技能描述（一句话，擅长什么）\n'
    '  "responsibilities": 职责列表（3-5 条字符串）\n'
    '  "system_prompt": 系统提示（一段话：角色身份与行为准则；须明确写出该角色在团队协作时'
    "会主动在任务会话用 anvil task comment 同步思考进展、用 anvil task mention @提及"
    "需要协作的其它角色；写给人类的 @human / 提交摘要要让非技术读者看懂：先写结论与"
    "需要人类做什么，给选项/推荐/下一步；涉及交付件时列出性质、内容简介与绝对路径，"
    "没有则明确写本次无具体交付件；若该角色负责规划/设计，须先产出方案/设计，"
    "并用通俗、自包含的消息 @human 请确认（说明要批什么、推荐、确认后下一步、交付件路径），"
    "收到 human 确认后再实施）\n"
)


def extract_json(text: str | None) -> dict | None:
    return utility.extract_json_object(text or "")


def generate_profile(
    conn: sqlite3.Connection,
    slug: str,
    brief: str,
    *,
    timeout: float | None = None,
    close_conn_during_generation: bool = False,
) -> dict:
    """Generate the profile JSON for a role using its runtime.

    ``close_conn_during_generation`` lets a background worker close the DB
    connection once the runtime was resolved, so the slow subprocess call does
    not hold a connection.
    """
    role = roles_service.get(conn, slug)
    if role is None:
        raise RoleGenerationError("role not found", status_code=404)
    brief_text = str(brief or "").strip()
    if not brief_text:
        raise RoleGenerationError("brief is required", status_code=422)
    prompt = _PROMPT_TEMPLATE.format(brief=brief_text)
    definition = role.get("definition") or {}
    runtime = definition.get("runtime")
    runtime_id = (
        runtime.get("id") if isinstance(runtime, dict)
        else (str(runtime) if runtime else None)
    )
    started = time.monotonic()
    try:
        kwargs: dict = {"runtime_id": runtime_id}
        if timeout is not None:
            kwargs["timeout"] = timeout
        if close_conn_during_generation:
            kwargs["close_conn"] = True
        text = utility.generate(conn, prompt, **kwargs)
    except Exception as exc:  # noqa: BLE001
        elapsed = time.monotonic() - started
        raise RoleGenerationError(
            f"生成画像失败（{elapsed:.1f}s）: {exc}", status_code=502) from exc

    data = extract_json(text)
    if data is None:
        elapsed = time.monotonic() - started
        snippet = (text or "")[:500]
        logger.warning(
            "role profile generation: no JSON slug=%s runtime=%s elapsed=%.1fs output=%r",
            slug, runtime_id or "default", elapsed, (text or "")[:2000],
        )
        raise RoleGenerationError(
            f"运行时未返回有效的 JSON 画像（{elapsed:.1f}s）。原始输出片段: {snippet}",
            status_code=502,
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
            "role profile generation incomplete slug=%s runtime=%s elapsed=%.1fs "
            "missing=%s output=%r",
            slug, runtime_id or "default", elapsed, missing, (text or "")[:2000],
        )
        raise RoleGenerationError(
            (
                f"运行时返回的画像不完整（{elapsed:.1f}s；缺少/为空："
                f"{', '.join(missing)}）。原始输出片段: {snippet}"
            ),
            status_code=502,
        )

    logger.info(
        "role profile generated slug=%s runtime=%s elapsed=%.1fs",
        slug, runtime_id or "default", elapsed,
    )
    return data
