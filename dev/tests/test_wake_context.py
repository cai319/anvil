"""冷唤醒上下文去重：投影与上下文包共享计算，知识命中批量写。

外部行为（公开接缝）：
- ``WakeMemo`` 在**同一次唤醒**里让投影（``context_for_task``）与上下文包
  （``build_wake_packet``）复用原则、能力、知识渲染与共享经验；
- 复用不改变任何被装配的文本（包逐字节一致、投影字段一致）；
- 知识/经验命中合并为单条 ``UPDATE ... WHERE id IN (...)``，提交延后到唤醒末尾。
"""
from __future__ import annotations

import json

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import (
    context_assembler,
    knowledge,
    memory,
    repo_knowledge,
    roles as roles_service,
    task_knowledge,
    tasks as tasks_service,
    wake_context,
    workspace_knowledge,
)
from anvil.util import now_iso

pytest.importorskip("anvil.graph")


BRIEF = {
    "goal": "让审计员能快速定位 JWT 算法缺陷",
    "true_intent": "降低误报并给出可复现 PoC",
    "acceptance": ["覆盖 alg=none", "给出复现脚本"],
    "constraints": ["只读，不改生产代码"],
    "plan_shape": "linear",
    "weight": "standard",
}


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "agents")
    agent_home = tmp_path / "agents" / "dev"
    agent_home.mkdir(parents=True)
    (agent_home / "PRINCIPLES.md").write_text(
        "PRINCIPLEUNIQUE 始终先验证再提交。\n", encoding="utf-8")
    c = connect(str(tmp_path / "wake.db"))
    roles_service.create(c, slug="dev", display_name="Dev", definition={
        "runtime": {"id": "claude-code"},
        "capabilities": {"python": 0.9},
        "responsibilities": ["实现"],
        "concurrency": {"max_parallel": 2},
        "workspace": {"repos": ["repo-a"]},
    })
    yield c
    c.close()


def _task(conn):
    task = tasks_service.create(
        conn, title="JWT 审计", description="检查 JWT 实现", repo="openssl",
        tags=["jwt"], acceptance=["覆盖 alg=none", "给出复现脚本"],
        assignees=["dev"])
    conn.execute(
        "UPDATE tasks SET clarification_status='confirmed', intent_brief_json=? "
        "WHERE id=?", (json.dumps(BRIEF, ensure_ascii=False), task["id"]))
    conn.commit()
    memory.write_note(
        conn, "dev", f"knowledge/{task['id']}/snapshot.md",
        "SNAPSHOTUNIQUE jwt strict 口径", kind="task_snapshot",
        scope="task", task_id=task["id"])
    memory.write_note(
        conn, "dev", "vulns/jwt.md", "ROLEUNIQUE jwt pattern",
        kind="vulnerability_pattern", scope="role", tags=["jwt"])
    tasks_service.comment(conn, task["id"], "pm", "TIMELINEUNIQUE 请先覆盖 alg=none")
    return tasks_service.get(conn, task["id"])


def _insert_notes(conn, ids) -> None:
    now = now_iso()
    for note_id in ids:
        conn.execute(
            "INSERT INTO notes (id, role_slug, path, content, created_at, kind, "
            "scope, updated_at, status) VALUES (?,?,?,?,?,?,?,?,?)",
            (note_id, "dev", f"notes/{note_id}.md", "hit note", now, "note",
             "role", now, "active"))
    conn.commit()


class _RecordingConn:
    """只记录 **API 级** execute 调用（SQLite 触发器内部的语句不计入）。"""

    def __init__(self, conn):
        self.conn = conn
        self.executes: list[tuple[str, list]] = []

    def execute(self, sql, params=()):
        self.executes.append((sql, list(params)))
        return self.conn.execute(sql, params)

    def commit(self):
        self.conn.commit()

    @property
    def in_transaction(self):
        return self.conn.in_transaction


def test_record_hits_batches_single_update_and_defers_commit(conn):
    _insert_notes(conn, ["N1", "N2", "N3"])
    rec = _RecordingConn(conn)
    recorded = knowledge.record_hits(
        rec, ["N1", "N2", "N2", "N3"], commit=False)
    assert recorded == 3
    # 延迟提交：函数返回后底层事务仍打开。
    assert conn.in_transaction is True
    assert len(rec.executes) == 1
    sql, params = rec.executes[0]
    assert sql.lstrip().upper().startswith("UPDATE NOTES")
    assert "IN (" in sql
    assert params[1:] == ["N1", "N2", "N3"]
    conn.commit()
    assert conn.in_transaction is False
    rows = conn.execute(
        "SELECT hit_count FROM notes WHERE id IN ('N1','N2','N3')").fetchall()
    assert [r["hit_count"] for r in rows] == [1, 1, 1]


def test_record_lesson_hits_batches_single_update_and_defers_commit(conn):
    now = now_iso()
    conn.execute(
        "INSERT INTO lessons (id, content, title, tldr, fields_json, tags_json, "
        "source_task, source_role, repo, status, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        ("L1", "lesson", "title", "tldr", "{}", "[]", None, None, "shared",
         "approved", now))
    conn.commit()
    rec = _RecordingConn(conn)
    recorded = memory.record_lesson_hits(rec, ["L1", "L1"], commit=False)
    assert recorded == 1
    assert conn.in_transaction is True
    assert len(rec.executes) == 1
    sql, params = rec.executes[0]
    assert sql.lstrip().upper().startswith("UPDATE LESSONS")
    assert "IN (" in sql
    conn.commit()
    row = conn.execute("SELECT hit_count FROM lessons WHERE id='L1'").fetchone()
    assert row["hit_count"] == 1


def test_channel_key_normalizes_default_mode_but_not_explicit_modes():
    """投影的完整 task 与包的部分 task 仅在语义等价时共用频道知识结果。"""
    partial = {"id": "T1", "repo": "openssl", "workspace_id": "W1"}
    full_default = {**partial, "knowledge_mode": "auto"}
    assert (wake_context.channel_key(partial, 1200)
            == wake_context.channel_key(full_default, 1200))
    # 非默认检索模式会产生不同结果，绝不能复用。
    assert (wake_context.channel_key({"id": "T1", "knowledge_mode": "bound"}, 1200)
            != wake_context.channel_key({"id": "T1"}, 1200))


def test_wake_memo_reuses_identical_search(conn, monkeypatch):
    _task(conn)
    calls: list[int] = []
    real = knowledge.search_knowledge

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(knowledge, "search_knowledge", counting)
    memo = wake_context.WakeMemo()
    kwargs = dict(
        task_id=None, scope="role", limit=5, snippet_chars=300,
        repo_scope="bound_or_shared", repos=None, min_score=0.0,
        allow_empty=True)
    first = wake_context.search(conn, memo, "dev", "", **kwargs)
    second = wake_context.search(conn, memo, "dev", "", **kwargs)
    assert first is second
    assert len(calls) == 1


def test_projection_and_packet_share_one_computation_per_wake(conn, monkeypatch):
    task = _task(conn)
    counts = {"principles": 0, "channel": 0, "task_knowledge": 0,
              "topic": 0, "lessons": 0, "capabilities": 0}

    real_read = memory.read_text_file

    def read_count(path, *args, **kwargs):
        if str(path).endswith("PRINCIPLES.md"):
            counts["principles"] += 1
        return real_read(path, *args, **kwargs)

    monkeypatch.setattr(memory, "read_text_file", read_count)

    from anvil.services import lesson_retrieval

    contributions = [
        ("channel", workspace_knowledge, "render_for_task"),
        ("task_knowledge", task_knowledge, "render_for_task"),
        ("topic", repo_knowledge, "render_for_task"),
        ("lessons", lesson_retrieval, "retrieve"),
        ("capabilities", roles_service, "capability_summary"),
    ]
    for label, module, attr in contributions:
        real_fn = getattr(module, attr)

        def wrapper(*args, _real=real_fn, _label=label, **kwargs):
            counts[_label] += 1
            return _real(*args, **kwargs)

        monkeypatch.setattr(module, attr, wrapper)

    memo = wake_context.WakeMemo()
    memory.context_for_task(conn, "dev", task, memo=memo)
    context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"],
        stage="planning", memo=memo)
    memo.flush(conn)

    # 一次唤醒（投影 + 投递）每个共享计算只执行一次。
    assert counts == {
        "principles": 1, "channel": 1, "task_knowledge": 1,
        "topic": 1, "lessons": 1, "capabilities": 1,
    }


def test_wake_memo_preserves_projection_and_packet_content(conn):
    task = _task(conn)
    plain_ctx = memory.context_for_task(conn, "dev", task)
    plain_packet = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"],
        stage="planning").render()

    memo = wake_context.WakeMemo()
    memo_ctx = memory.context_for_task(conn, "dev", task, memo=memo)
    memo_packet = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"],
        stage="planning", memo=memo).render()
    memo.flush(conn)

    # 去重只影响计算次数与写次数，不改变装配内容。
    assert memo_ctx == plain_ctx
    assert memo_packet == plain_packet
    assert "PRINCIPLEUNIQUE" in memo_packet
    assert memo_packet.count("PRINCIPLEUNIQUE") == 1


def test_wake_memo_flush_records_union_of_hits_once(conn, monkeypatch):
    task = _task(conn)
    calls: list[tuple[list[str], bool]] = []
    real_hits = knowledge.record_hits

    def spy(conn_, ids, *, commit=True):
        calls.append((list(ids), commit))
        return real_hits(conn_, ids, commit=commit)

    monkeypatch.setattr(knowledge, "record_hits", spy)

    memo = wake_context.WakeMemo()
    memory.context_for_task(conn, "dev", task, memo=memo)
    context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"],
        stage="planning", memo=memo)
    # 装配期间不写回（延后到 flush）。
    assert calls == []
    memo.flush(conn)

    assert len(calls) == 1
    ids, commit = calls[0]
    assert commit is False  # flush 内部让调用方（flush）统一提交
    assert len(ids) == len(set(ids))  # 投影与包重叠的命中已去重
    role_note = conn.execute(
        "SELECT id FROM notes WHERE path='vulns/jwt.md'").fetchone()["id"]
    assert role_note in ids
    row = conn.execute(
        "SELECT hit_count FROM notes WHERE id=?", (role_note,)).fetchone()
    # 投影与包都命中同一张卡：去重后只 +1。
    assert row["hit_count"] == 1
