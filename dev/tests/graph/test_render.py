"""模板渲染 + managed-block 投影测试。"""
from __future__ import annotations

from pathlib import Path

from anvil import config
from anvil.graph.render import project_instruction, render_template


def test_render_template_substitutes_and_preserves_unknown():
    out = render_template("echo {{ task_id }} {{ missing }}", {"task_id": "T-1"})
    assert out == "echo T-1 {{ missing }}"


def test_project_instruction_creates_managed_block(tmp_path):
    target = tmp_path / "CLAUDE.md"
    project_instruction(target, "# 我是后端工程师", {"title": "加个接口", "description": "实现 /api/x"})
    text = target.read_text(encoding="utf-8")
    assert "ANVIL:BEGIN" in text
    assert "我是后端工程师" in text
    assert "加个接口" in text
    assert "anvil task submit" in text  # 协议注入


def test_project_instruction_preserves_user_content(tmp_path):
    target = tmp_path / "CLAUDE.md"
    target.write_text("用户手写内容\n<!-- ANVIL:BEGIN -->\n旧块\n<!-- ANVIL:END -->\n尾部\n", encoding="utf-8")
    project_instruction(target, "新指令", {"title": "t", "description": ""})
    text = target.read_text(encoding="utf-8")
    assert text.startswith("用户手写内容")
    assert text.rstrip().endswith("尾部")
    assert "新指令" in text
    assert "旧块" not in text


def _spy_writes(monkeypatch):
    """拦截 Path.write_text，记录实际发生的写盘调用。"""
    calls = []
    real = Path.write_text

    def spy(self, *args, **kwargs):
        calls.append(self)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", spy)
    return calls


def test_project_instruction_skips_unchanged_write(tmp_path, monkeypatch):
    """内容未变化时投影不写盘（避免投递热路径上的重复文件写入）。"""
    target = tmp_path / "CLAUDE.md"
    wrote = project_instruction(target, "同一指令", {"title": "t", "description": "d"})
    assert wrote is True
    first = target.read_text(encoding="utf-8")

    calls = _spy_writes(monkeypatch)
    again = project_instruction(target, "同一指令", {"title": "t", "description": "d"})
    assert again is False
    assert calls == []
    assert target.read_text(encoding="utf-8") == first


def test_project_instruction_writes_when_content_changes(tmp_path, monkeypatch):
    target = tmp_path / "CLAUDE.md"
    project_instruction(target, "旧指令", {"title": "t", "description": "d"})
    calls = _spy_writes(monkeypatch)
    wrote = project_instruction(target, "新指令", {"title": "t", "description": "d"})
    assert wrote is True
    assert calls == [target]
    assert "新指令" in target.read_text(encoding="utf-8")


# ---- #363: L0 stable prefix vs volatile context --------------------------

_VOLATILE = {
    "task": {"title": "任务标题 TITLEUNIQUE",
             "description": "任务正文 BODYUNIQUE"},
    "notes": ["笔记 NOTEUNIQUE"],
    "lessons": ["经验 LESSONUNIQUE"],
    "channel_knowledge": "频道知识 CHANNELUNIQUE",
    "task_knowledge": "任务知识 TASKUNIQUE",
    "topic_knowledge": "主题知识 TOPICUNIQUE",
    "snapshot": "快照 SNAPSHOTUNIQUE",
    "knowledge_repos": ["repo-a"],
}


def _stable_block(tmp_path, *, stable_only: bool, **volatile):
    target = tmp_path / "CLAUDE.md"
    project_instruction(
        target, "# 角色指令 INSTRUCTIONUNIQUE",
        volatile.pop("task", {"title": "t", "description": "d"}),
        system_prompt="## 系统提示 SYSPROMPTUNIQUE",
        responsibilities=["实现 RESPUNIQUE"],
        capabilities="能力 CAPUNIQUE",
        memory="准则 PRINCIPLEUNIQUE",
        stable_only=stable_only,
        **volatile)
    return target.read_text(encoding="utf-8")


def test_stable_projection_keeps_l0_and_drops_volatile(tmp_path):
    text = _stable_block(tmp_path, stable_only=True, **_VOLATILE)
    for stable in ("SYSPROMPTUNIQUE", "INSTRUCTIONUNIQUE", "RESPUNIQUE",
                   "CAPUNIQUE", "PRINCIPLEUNIQUE"):
        assert stable in text, stable
    for volatile in ("TITLEUNIQUE", "BODYUNIQUE", "NOTEUNIQUE",
                     "LESSONUNIQUE", "CHANNELUNIQUE", "TASKUNIQUE",
                     "TOPICUNIQUE", "SNAPSHOTUNIQUE", "repo-a"):
        assert volatile not in text, volatile
    assert "## 任务" not in text


def test_stable_projection_omits_volatile_for_no_task_aux_prompt(tmp_path):
    """无任务 aux Run：整段 run prompt 不得被抄进指令文件。"""
    target = tmp_path / "CLAUDE.md"
    aux_prompt = "RSI AUXPROMPTUNIQUE 只读反思，严格 JSON 输出。"
    project_instruction(
        target, "# 角色指令", {}, system_prompt="SYS",
        prompt=aux_prompt, stable_only=True)
    text = target.read_text(encoding="utf-8")
    assert "AUXPROMPTUNIQUE" not in text
    assert "## 任务" not in text
    assert "SYS" in text


def test_stable_projection_l0_bytes_survive_volatile_changes(tmp_path):
    """同一会话多次唤醒：易变输入变化时 L0 managed block 字节不变。"""
    target = tmp_path / "CLAUDE.md"
    common = dict(
        system_prompt="SYS", responsibilities=["实现"],
        capabilities="cap", memory="准则", stable_only=True)
    project_instruction(target, "# 指令", {"title": "任务 A", "description": "正文 A"},
                        notes=["第一次笔记"], **common)
    first = target.read_text(encoding="utf-8")
    project_instruction(target, "# 指令", {"title": "任务 A", "description": "正文 A"},
                        notes=["第二次笔记"], lessons=["新经验"],
                        task_knowledge="新任务知识", **common)
    assert target.read_text(encoding="utf-8") == first


def test_projection_stable_flag_controls_behavior(tmp_path, monkeypatch):
    """PROJECTION_STABLE_ONLY 关闭时保持旧投影，开启时冻结 L0；可随时回滚。"""
    target = tmp_path / "CLAUDE.md"

    monkeypatch.setattr(config, "PROJECTION_STABLE_ONLY", False)
    project_instruction(target, "# 指令", {"title": "任务 T", "description": "正文 B"})
    assert "正文 B" in target.read_text(encoding="utf-8")

    monkeypatch.setattr(config, "PROJECTION_STABLE_ONLY", True)
    project_instruction(target, "# 指令", {"title": "任务 T", "description": "正文 B"})
    assert "正文 B" not in target.read_text(encoding="utf-8")
