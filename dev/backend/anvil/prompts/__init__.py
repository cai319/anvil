"""随包发布的提示词模板加载器。

模板是 ``anvil/prompts`` 下的 Markdown 文件，用 ``importlib.resources``
读取，确保 wheel 安装后仍可定位。模板支持 ``{{变量}}`` 占位符。
"""
from __future__ import annotations

import re
from importlib import resources
from pathlib import PurePosixPath
from typing import Any, Mapping

_PACKAGE = "anvil.prompts"
_SUFFIX = ".md"
# {{变量}}，允许花括号内有空白；变量名支持字母/数字/下划线。
_VARIABLE = re.compile(r"\{\{\s*([A-Za-z_]\w*)\s*\}\}")

_cache: dict[str, str] = {}


class PromptNotFound(FileNotFoundError):
    """请求的提示词模板不存在。"""


class PromptVariableError(ValueError):
    """模板渲染时缺少必需变量。"""


def _resource_path(name: str) -> PurePosixPath:
    candidate = name.strip()
    if candidate and not candidate.endswith(_SUFFIX):
        candidate += _SUFFIX
    path = PurePosixPath(candidate)
    if (
        not candidate
        or path.is_absolute()
        or "\\" in candidate
        or any(part in ("", ".", "..") for part in path.parts)
    ):
        raise PromptNotFound(f"非法的提示词模板名称：{name!r}")
    return path


def prompt_text(name: str) -> str:
    """返回模板原文（带缓存）。

    ``name`` 可以省略 ``.md`` 后缀。模板缺失时抛 :class:`PromptNotFound`。
    """
    path = _resource_path(name)
    key = path.as_posix()
    cached = _cache.get(key)
    if cached is not None:
        return cached

    resource = resources.files(_PACKAGE)
    for part in path.parts:
        resource = resource.joinpath(part)
    try:
        text = resource.read_text(encoding="utf-8")
    except OSError as exc:
        raise PromptNotFound(
            f"提示词模板不存在：{key}（包 {_PACKAGE}）"
        ) from exc

    _cache[key] = text
    return text


def render_prompt(name: str, ctx: Mapping[str, Any]) -> str:
    """渲染模板中的 ``{{变量}}``；未知/缺失变量抛 :class:`PromptVariableError`。"""
    text = prompt_text(name)

    def substitute(match: re.Match[str]) -> str:
        variable = match.group(1)
        try:
            value = ctx[variable]
        except KeyError as exc:
            raise PromptVariableError(
                f"提示词模板 {name!r} 缺少变量：{variable}"
            ) from exc
        return str(value)

    return _VARIABLE.sub(substitute, text)


def clear_prompt_cache() -> None:
    """清空模板缓存，便于测试或模板热更新后重新读取。"""
    _cache.clear()


__all__ = [
    "PromptNotFound",
    "PromptVariableError",
    "prompt_text",
    "render_prompt",
    "clear_prompt_cache",
]
