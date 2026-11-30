"""提示词模板加载器：随包 Markdown 模板可读、可渲染、错误明确，并随 wheel 发布。"""
from __future__ import annotations

import shutil
import subprocess
import sys
import zipfile
from importlib import resources
from pathlib import Path

import pytest

from anvil.prompts import (
    PromptNotFound,
    PromptVariableError,
    clear_prompt_cache,
    prompt_text,
    render_prompt,
)

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
PROMPTS_DIR = BACKEND_DIR / "anvil" / "prompts"

# T02：从 Python 常量外置到 shared/ 的共享协议片段 -> render 常量名。
SHARED_TEMPLATES = {
    "attachment-budget": "ATTACHMENT_BUDGET",
    "deliverable-manifest": "DELIVERABLE_MANIFEST",
    "human-communication": "HUMAN_COMMUNICATION_PROTOCOL",
    "collaboration": "COLLABORATION_PROTOCOL",
    "delegation": "DELEGATION_PROTOCOL",
    "subagent": "SUBAGENT_PROTOCOL",
    "subagent-audit": "SUBAGENT_AUDIT_PROTOCOL",
    "dispatch": "DISPATCH_PROTOCOL",
    "reply-delegation": "REPLY_DELEGATION_PROTOCOL",
    "finding-write": "FINDING_WRITE_PROTOCOL",
}


def test_templates_are_importlib_resources():
    """模板必须以包资源形式存在，安装后由 importlib.resources 定位。"""
    names = {entry.name for entry in resources.files("anvil.prompts").iterdir()}
    assert "loader_self_check.md" in names
    assert "shared" in names


def test_shared_templates_are_packaged():
    """十个共享协议片段以 Markdown 形式随包发布在 shared/ 下。"""
    shared = resources.files("anvil.prompts").joinpath("shared")
    names = {entry.name for entry in shared.iterdir()}
    assert set(f"{name}.md" for name in SHARED_TEMPLATES) <= names


def test_shared_templates_match_render_constants():
    """共享模板原文与 render 模块常量逐字节一致（常量由加载器读取）。"""
    from anvil.graph import render

    for template, constant in SHARED_TEMPLATES.items():
        assert prompt_text(f"shared/{template}") == getattr(render, constant)


def test_prompt_text_reads_packaged_template():
    text = prompt_text("loader_self_check")
    assert "Anvil 提示词模板加载器自检" in text
    assert "{{example}}" in text


def test_prompt_text_accepts_explicit_markdown_suffix():
    assert prompt_text("loader_self_check.md") == prompt_text("loader_self_check")


def test_prompt_text_reads_nested_shared_template():
    text = prompt_text("shared/attachment-budget")
    assert text.startswith("## 请求体/附件预算")


def test_missing_template_raises_clear_error():
    clear_prompt_cache()
    with pytest.raises(PromptNotFound) as excinfo:
        prompt_text("no_such_template")
    message = str(excinfo.value)
    assert "no_such_template" in message


def test_render_prompt_substitutes_variables():
    rendered = render_prompt("loader_self_check", {"example": "替换值"})
    assert "变量替换示例：替换值" in rendered
    assert "{{example}}" not in rendered


def test_render_prompt_unknown_variable_raises():
    with pytest.raises(PromptVariableError) as excinfo:
        render_prompt("loader_self_check", {})
    assert "example" in str(excinfo.value)


def test_shared_templates_render_without_variables():
    """共享协议无变量：空上下文渲染后字节不变。"""
    from anvil.graph import render

    for template, constant in SHARED_TEMPLATES.items():
        assert render_prompt(f"shared/{template}", {}) == getattr(render, constant)


def test_wheel_contains_every_prompt_template(tmp_path):
    """真实构建 wheel，确认 anvil/prompts 下全部 .md（含 shared/）被打包。"""
    source = tmp_path / "backend"
    shutil.copytree(
        BACKEND_DIR,
        source,
        ignore=shutil.ignore_patterns("__pycache__", "*.egg-info", "build", "dist"),
    )
    wheelhouse = tmp_path / "wheelhouse"
    wheelhouse.mkdir()
    subprocess.run(
        [sys.executable, "-m", "pip", "wheel", "--no-deps",
         "--no-build-isolation", "-w", str(wheelhouse), str(source)],
        check=True,
        capture_output=True,
        text=True,
        cwd=str(tmp_path),
    )
    wheels = list(wheelhouse.glob("anvil-*.whl"))
    assert len(wheels) == 1, wheels

    with zipfile.ZipFile(wheels[0]) as archive:
        packaged = set(archive.namelist())

    expected = {
        f"anvil/prompts/{path.relative_to(PROMPTS_DIR).as_posix()}"
        for path in PROMPTS_DIR.rglob("*.md")
    }
    assert expected, "仓库里应至少有一个提示词模板"
    missing = expected - packaged
    assert not missing, f"wheel 缺少模板: {sorted(missing)}"
