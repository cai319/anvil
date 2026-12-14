"""#374：JIT 知识检索 + L0–L3 记忆分层。

公开接缝：
- ``memory_tiers.apply_tiers``：纯函数，对 ``_context_blocks`` 产出的原始块做
  分层与预算裁剪（CIC / Context Packet / context_packet 共用）；
- ``DaemonManager._build_cic`` + ``context_manifests``：验证装配后的 manifest
  记录 tier / source / char 数。

约定：
- L0 常驻合同，永不裁剪；
- L1 每次唤醒工作集总量 ≤2K token；
- L2 每个知识源只保留 top-3 条、每条 ≤300 token，并带检索命令指针；
- L3 归档只给指针，绝不批量注入；
- 零相关命中时只保留知识索引与检索命令，不产生空标题。
"""
from __future__ import annotations

import json

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import memory_tiers
from anvil.services import memory
from anvil.services.daemon import DaemonManager
from anvil.util import now_iso

pytest.importorskip("anvil.graph")


# ---- 纯策略接缝 -----------------------------------------------------------


def test_l0_blocks_are_always_on_and_never_trimmed():
    huge = "合同" * 5000
    blocks = [
        {"name": "capabilities", "text": "## 可用能力\n" + huge, "priority": 6},
        {"name": "current_task", "text": "## 当前任务\n" + huge, "priority": 5},
        {"name": "role_principles", "text": "## 角色准则\n" + huge, "priority": 8},
    ]
    out = memory_tiers.apply_tiers(blocks, enabled=True)
    assert [b["tier"] for b in out] == ["L0", "L0", "L0"]
    assert all(b["text"] == src["text"] for b, src in zip(out, blocks))


def test_l1_working_set_respects_two_k_token_budget():
    blocks = [
        {"name": "unread_inbox", "text": "## 未读消息\n" + "未读" * 3000,
         "priority": 25},
        {"name": "task_snapshot", "text": "## 最近知识快照\n" + "快照" * 3000,
         "priority": 20},
    ]
    out = memory_tiers.apply_tiers(blocks, enabled=True)
    l1 = [b for b in out if b["tier"] == "L1"]
    assert l1, "working set must not be empty"
    assert sum(memory_tiers.estimate_tokens(b["text"]) for b in l1) <= 2000
    # 未读是最先要保留的工作集内容。
    assert any("未读消息" in b["text"] for b in l1)


def test_l1_top_three_notes_and_item_token_budget():
    body = "\n".join(f"- NOTE{i} " + "笔记" * 800 for i in range(6))
    blocks = [{
        "name": "related_knowledge", "priority": 40,
        "text": "## 相关记忆（按任务检索）\n" + body,
    }]
    out = memory_tiers.apply_tiers(blocks, enabled=True)
    text = out[0]["text"]
    assert out[0]["tier"] == "L1"
    assert "NOTE0" in text and "NOTE2" in text
    assert "NOTE3" not in text
    for line in text.splitlines():
        if line.startswith("- NOTE"):
            assert memory_tiers.estimate_tokens(line) <= 300


def test_l2_keeps_top_three_items_each_within_300_tokens():
    body = "\n".join(f"- CARD{i} " + "知识" * 1000 for i in range(5))
    blocks = [{
        "name": "topic_knowledge", "priority": 35,
        "text": "## 主题知识库（已批准）\n" + body,
    }]
    out = memory_tiers.apply_tiers(blocks, enabled=True)
    text = out[0]["text"]
    assert out[0]["tier"] == "L2"
    assert "CARD0" in text and "CARD2" in text
    assert "CARD3" not in text
    cards = [line for line in text.splitlines() if line.startswith("- CARD")]
    assert len(cards) == 3
    for line in cards:
        assert memory_tiers.estimate_tokens(line) <= 300
    # L2 必须带路径/命令指针。
    assert "anvil knowledge search" in text


def test_channel_knowledge_guidance_line_is_preamble():
    """The label legend is not a card; three real cards must still fit."""
    guidance = "- 标记为「约束（必须遵守）」的条目必须执行；「参考」条目仅作提示。"
    cards = "\n".join(f"- [参考] CARD{i}：第 {i} 条频道知识" for i in range(1, 5))
    blocks = [{
        "name": "channel_knowledge",
        "text": "## 频道知识（已批准）\n" + guidance + "\n" + cards,
    }]
    out = memory_tiers.apply_tiers(blocks, enabled=True)
    text = out[0]["text"]
    assert guidance in text
    for index in (1, 2, 3):
        assert f"CARD{index}" in text
    assert "CARD4" not in text  # the top-3 cap still holds


def test_shared_lessons_skip_oversized_cards_instead_of_clipping():
    """``render_card`` promises counterexamples in full; oversized cards skip."""
    oversized = "- BIGLESSON 大卡片\n  适用：JWT\n  反例：" + "很长" * 800
    small = "- SMALLLESSON 小卡片\n  适用：JWT\n  做法：先验证算法白名单"
    blocks = [{
        "name": "shared_lessons",
        "text": "## 共享经验（已批准）\n" + oversized + "\n" + small,
    }]
    out = memory_tiers.apply_tiers(blocks, enabled=True)
    text = out[0]["text"]
    assert "SMALLLESSON" in text
    assert "BIGLESSON" not in text
    assert "…" not in text  # a card is skipped whole, never clipped mid-text
    assert "共享经验" in text


def test_recent_messages_tail_keeps_the_newest_items():
    """``recent_messages`` is oldest-to-newest and marked ``truncate: tail``."""
    body = "\n".join(f"- MSG{i}" for i in range(1, 7))
    blocks = [{
        "name": "recent_messages", "truncate": "tail",
        "text": "## 最近 25 条消息\n" + body,
    }]
    out = memory_tiers.apply_tiers(blocks, enabled=True)
    text = out[0]["text"]
    assert "MSG4" in text and "MSG5" in text and "MSG6" in text
    assert "MSG1" not in text and "MSG2" not in text and "MSG3" not in text
    assert "anvil inbox check" in text


def test_l3_archival_is_pointer_only():
    body = "\n".join(f"- ACTIONSECRET{i} 原始日志" for i in range(20))
    blocks = [{
        "name": "recent_actions", "priority": 80,
        "text": "## 最近动作\n" + body,
    }]
    out = memory_tiers.apply_tiers(blocks, enabled=True)
    text = out[0]["text"]
    assert out[0]["tier"] == "L3"
    assert "ACTIONSSECRET" not in text and "ACTIONSSECRET0" not in text
    assert "SECRET" not in text
    # 只保留指针，不含批量正文。
    assert len(text) < 200


def test_zero_hits_emit_only_knowledge_index_and_search_command():
    blocks = [
        {"name": "related_knowledge", "priority": 40,
         "text": "## 相关记忆（按任务检索）"},
        {"name": "shared_lessons", "priority": 60,
         "text": "## 共享经验（已批准）"},
        {"name": "knowledge_index", "priority": 70,
         "text": ("## 知识库索引（按需检索）\n"
                  "- 角色知识库：1 条（笔记 1）\n"
                  '- 检索：`anvil knowledge search "<关键词>" --task '
                  "$ANVIL_TASK_ID --limit 5`")},
    ]
    out = memory_tiers.apply_tiers(blocks, enabled=True)
    names = [b["name"] for b in out]
    assert names == ["knowledge_index"]
    assert "## 相关记忆" not in out[0]["text"]
    assert "## 共享经验" not in out[0]["text"]
    assert "anvil knowledge search" in out[0]["text"]


def test_flag_off_returns_blocks_unchanged(monkeypatch):
    monkeypatch.setattr(config, "JIT_MEMORY_TIERS", False)
    blocks = [{"name": "recent_actions", "text": "## 最近动作\n- 原文",
               "layer": "L1", "priority": 80}]
    out = memory_tiers.apply_tiers(blocks)
    assert out == blocks
    assert "tier" not in out[0]


# ---- 装配接缝 -------------------------------------------------------------


@pytest.fixture
def conn(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "agents" / "dev").mkdir(parents=True)
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    monkeypatch.setattr(config, "JIT_MEMORY_TIERS", True)
    c = connect(str(tmp_path / "t.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,tags_json,repo,created_at,updated_at) "
        "VALUES ('T1','JWT 审计','in_progress','[\"jwt\"]','openssl',?,?)",
        (now, now))
    c.commit()
    yield c
    c.close()


def _write_knowledge(conn):
    memory.write_note(
        conn, "dev", "knowledge/T1/snapshot.md",
        "SNAPSHOTUNIQUE jwt strict 口径\n" + "快照" * 2500,
        kind="task_snapshot", scope="task", task_id="T1", repo="openssl")
    memory.write_note(
        conn, "dev", "vulns/jwt.md", "NOTESUNIQUE jwt algorithm confusion",
        kind="vulnerability_pattern", scope="role", tags=["jwt"], repo="openssl")
    fields = {
        "use_when": "JWT 算法校验任务", "expected_effect": "避免算法混淆",
        "evidence": "任务记录", "observation": "未校验算法白名单",
        "lesson": "先验证算法白名单", "applicability": "JWT 校验",
        "counterexamples": "暂无",
    }
    conn.execute(
        "INSERT INTO lessons (id, content, title, tldr, fields_json, tags_json, "
        "source_task, repo, status, lifecycle, created_at, approved_at) "
        "VALUES ('L1','LESSONUNIQUE 先验证算法白名单','先验证算法白名单',"
        "'LESSONUNIQUE',?,'[\"jwt\"]','T1','openssl','approved','active',?,?)",
        (json.dumps(fields, ensure_ascii=False), now_iso(), now_iso()))
    conn.commit()


def test_build_context_blocks_are_tiered_and_l1_budgeted(conn):
    from anvil.services import context_engine

    _write_knowledge(conn)
    blocks = context_engine.build_context_blocks(conn, "dev", "T1")

    assert blocks, "context blocks expected"
    assert all(b.get("tier") in memory_tiers.TIERS for b in blocks)
    assert all(b.get("layer") == b.get("tier") for b in blocks)
    l1 = [b for b in blocks if b["tier"] == "L1"]
    assert sum(memory_tiers.estimate_tokens(b["text"]) for b in l1) <= 2000
    for block in blocks:
        if block["tier"] == "L2" and block["name"] != "knowledge_index":
            items = [ln for ln in block["text"].splitlines()
                     if ln.startswith("- ")]
            assert len(items) <= 4  # top-3 + 指针行
            for item in items:
                assert memory_tiers.estimate_tokens(item) <= 300


def test_cic_manifest_records_tier_source_and_chars(conn):
    from anvil.services import context_manifest

    _write_knowledge(conn)
    mgr = DaemonManager(str(conn.execute("PRAGMA database_list").fetchone()["file"]),
                        enabled=False)
    text = mgr._build_cic(conn, "dev", "T1", run_id="r-tier")
    assert "SNAPSHOTUNIQUE" in text

    row = context_manifest.list_for_run(conn, "r-tier")[0]
    assert row["kind"] == "cic"
    assert row["blocks"]
    for block in row["blocks"]:
        assert block["tier"] in memory_tiers.TIERS
        assert block["layer"] == block["tier"]
        assert isinstance(block["chars"], int)


def test_cic_zero_hit_emits_index_and_search_command_only(conn):
    # 任务 JWT；唯一角色笔记与查询完全无关 → 零相关命中。
    memory.write_note(
        conn, "dev", "notes/pasta.md", "PASTAUNIQUECONTENT cooking noodles",
        kind="note", scope="role", tags=["cooking"], repo="shared")
    conn.commit()

    mgr = DaemonManager(str(conn.execute("PRAGMA database_list").fetchone()["file"]),
                        enabled=False)
    text = mgr._build_cic(conn, "dev", "T1")
    assert "## 知识库索引" in text
    assert "anvil knowledge search" in text
    assert "## 相关记忆" not in text
    assert "PASTAUNIQUECONTENT" not in text


def test_packet_manifest_records_tier_source_and_chars(conn):
    from anvil.services import context_assembler

    _write_knowledge(conn)
    packet = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id="T1", stage="planning")
    assert packet.manifest_blocks, "tiered packet must expose block metadata"
    packet_id = context_assembler.record_packet(conn, packet)
    row = conn.execute(
        "SELECT blocks_json FROM context_manifests WHERE id=?",
        (packet_id,)).fetchone()
    blocks = json.loads(row["blocks_json"])
    tiered = [b for b in blocks if b.get("tier")]
    assert tiered
    assert {b["tier"] for b in tiered} <= set(memory_tiers.TIERS)
    assert all(isinstance(b.get("chars"), int) for b in tiered)
    assert any(b.get("source_ids") for b in tiered)


def test_flag_off_packet_manifest_has_no_tier_metadata(conn, monkeypatch):
    from anvil.services import context_assembler

    monkeypatch.setattr(config, "JIT_MEMORY_TIERS", False)
    packet = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id="T1", stage="planning")
    assert packet.manifest_blocks == ()


def test_flag_off_cic_keeps_legacy_layers(conn, monkeypatch):
    from anvil.services import context_engine

    monkeypatch.setattr(config, "JIT_MEMORY_TIERS", False)
    memory.write_note(
        conn, "dev", "notes/pasta.md", "PASTAUNIQUECONTENT cooking noodles",
        kind="note", scope="role", tags=["cooking"], repo="shared")
    conn.commit()
    blocks = context_engine.build_context_blocks(conn, "dev", "T1")
    # 回滚路径：块上没有 tier 字段，旧 layer 值原样保留。
    assert all("tier" not in b for b in blocks)
    layers = {b.get("layer") for b in blocks}
    assert layers & {"L1", "L2", "L3", "L5"}
