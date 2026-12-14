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
    "dispatch": "DISPATCH_PROTOCOL",
    "reply-delegation": "REPLY_DELEGATION_PROTOCOL",
    "finding-write": "FINDING_WRITE_PROTOCOL",
}

# Restored packaged templates without render constants (spec #404 review).
RESTORED_SHARED_TEMPLATES = ("subagent", "subagent-audit")

# T03：阶段协议外置到 stages/ 与 workflow/；搬迁后常量必须字节一致。
STAGE_TEMPLATES = {
    "stages/task": "PROTOCOL",
    "stages/rsi-reflect": "RSI_REFLECT_PROTOCOL",
    "stages/reply": "REPLY_PROTOCOL",
    "stages/step": "STEP_PROTOCOL",
    "stages/findings": "FINDING_PROTOCOL",
    "stages/step-finding": "STEP_FINDING_PROTOCOL",
    "stages/planning": "PLANNING_PROTOCOL",
    "stages/clarify": "CLARIFY_PROTOCOL",
    "stages/revision": "REVISION_PROTOCOL",
}

# 角色 workflow 指令（plan_confirm_execute / direct_execute）外置到 workflow/。
WORKFLOW_TEMPLATES = {
    "workflow/plan-confirm-execute": "plan_confirm_execute",
    "workflow/direct-execute": "direct_execute",
}


def test_templates_are_importlib_resources():
    """模板必须以包资源形式存在，安装后由 importlib.resources 定位。"""
    names = {entry.name for entry in resources.files("anvil.prompts").iterdir()}
    assert "loader_self_check.md" in names
    assert "shared" in names


def test_shared_templates_are_packaged():
    """共享协议片段以 Markdown 形式随包发布在 shared/ 下。"""
    shared = resources.files("anvil.prompts").joinpath("shared")
    names = {entry.name for entry in shared.iterdir()}
    assert set(f"{name}.md" for name in SHARED_TEMPLATES) <= names
    assert set(
        f"{name}.md" for name in RESTORED_SHARED_TEMPLATES) <= names


def test_restored_subagent_templates_are_readable_without_render_constants():
    from anvil.graph import render

    assert not hasattr(render, "SUBAGENT_PROTOCOL")
    assert not hasattr(render, "SUBAGENT_AUDIT_PROTOCOL")
    for name in RESTORED_SHARED_TEMPLATES:
        assert prompt_text(f"shared/{name}")


def test_shared_templates_match_render_constants():
    """共享模板原文与 render 模块常量逐字节一致（常量由加载器读取）。"""
    from anvil.graph import render

    for template, constant in SHARED_TEMPLATES.items():
        assert prompt_text(f"shared/{template}") == getattr(render, constant)


def test_stage_templates_are_packaged():
    """阶段协议与工作流指令以 Markdown 随包发布在 stages/ 与 workflow/ 下。"""
    stages = resources.files("anvil.prompts").joinpath("stages")
    stage_names = {entry.name for entry in stages.iterdir()}
    assert {
        f"{template.split('/', 1)[1]}.md" for template in STAGE_TEMPLATES
    } <= stage_names

    workflow = resources.files("anvil.prompts").joinpath("workflow")
    workflow_names = {entry.name for entry in workflow.iterdir()}
    assert {
        f"{template.split('/', 1)[1]}.md" for template in WORKFLOW_TEMPLATES
    } <= workflow_names


def test_stage_templates_are_sourced_into_render_constants():
    """每个阶段模板原文都原样出现在对应 render 常量中（字节一致，无改写）。"""
    from anvil.graph import render

    for template, constant in STAGE_TEMPLATES.items():
        text = prompt_text(template)
        assert text, template
        assert text in getattr(render, constant), template

    for template, key in WORKFLOW_TEMPLATES.items():
        assert prompt_text(template) == render.WORKFLOW_INSTRUCTION[key]


def test_single_piece_stage_templates_match_constants_exactly():
    """单段阶段协议（澄清/修订/RSI 反思）模板与常量逐字节相等。"""
    from anvil.graph import render

    assert prompt_text("stages/clarify") == render.CLARIFY_PROTOCOL
    assert prompt_text("stages/revision") == render.REVISION_PROTOCOL
    assert prompt_text("stages/rsi-reflect") == render.RSI_REFLECT_PROTOCOL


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
