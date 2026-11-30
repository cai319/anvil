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


def test_templates_are_importlib_resources():
    """模板必须以包资源形式存在，安装后由 importlib.resources 定位。"""
    names = {entry.name for entry in resources.files("anvil.prompts").iterdir()}
    assert "skeleton.md" in names


def test_prompt_text_reads_packaged_template():
    text = prompt_text("skeleton")
    assert "Anvil 提示词模板骨架" in text
    assert "{{example}}" in text


def test_prompt_text_accepts_explicit_markdown_suffix():
    assert prompt_text("skeleton.md") == prompt_text("skeleton")


def test_missing_template_raises_clear_error():
    clear_prompt_cache()
    with pytest.raises(PromptNotFound) as excinfo:
        prompt_text("no_such_template")
    message = str(excinfo.value)
    assert "no_such_template" in message


def test_render_prompt_substitutes_variables():
    rendered = render_prompt("skeleton", {"example": "替换值"})
    assert "变量替换示例：替换值" in rendered
    assert "{{example}}" not in rendered


def test_render_prompt_unknown_variable_raises():
    with pytest.raises(PromptVariableError) as excinfo:
        render_prompt("skeleton", {})
    assert "example" in str(excinfo.value)


def test_wheel_contains_every_prompt_template(tmp_path):
    """真实构建 wheel，确认 anvil/prompts/*.md 全部被打包。"""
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
        f"anvil/prompts/{path.name}" for path in PROMPTS_DIR.glob("*.md")
    }
    assert expected, "仓库里应至少有一个提示词模板"
    missing = expected - packaged
    assert not missing, f"wheel 缺少模板: {sorted(missing)}"
