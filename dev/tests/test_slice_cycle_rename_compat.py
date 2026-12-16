"""slice_key → cycle_key expand + contract（issue #98 T41 / #103 T46 / #180）.

Expand 阶段补 cycle_key 列、回填与读取回退；Contract 阶段（v1.71 #180）让
应用写路径只写 cycle_key，legacy 列保留只读一个 release、不删列。这里从
公开边界验证：

1. 旧库/旧行可读——缺 cycle_key 的行在迁移后被回填；
2. 新行只写 cycle_key——legacy 兼容列为空，读路径仍兼容旧行；
3. 公开契约——响应模型与 API 输出只有 cycle_key，没有 slice_key；
4. 启动哨兵——仍缺 cycle_key 的旧行会被告警；
5. 写路径守卫——应用代码不再出现 legacy cycle 列的双写语句。
"""
from __future__ import annotations

import ast
import logging
import re
from datetime import datetime, timedelta, timezone

import pytest

from anvil import db
from anvil.db import connect
from anvil.services import context_manifest
from anvil.services import ledger
from anvil.util import now_iso
from tests.conftest import human_headers

TARGET_COLUMNS = {
    # table: (source column, compatible cycle column)
    "runs": ("slice_key", "cycle_key"),
    "activities": ("slice_key", "cycle_key"),
    "notes": ("slice_key", "cycle_key"),
    "context_manifests": ("slice_key", "cycle_key"),
    "role_inbox_cursors": ("slice_key", "cycle_key"),
    "run_subagents": ("slice_key", "cycle_key"),
    "tasks": ("source_slice_key", "source_cycle_key"),
    "task_dispatches": ("source_slice_key", "source_cycle_key"),
    # 既有 expand 由更早的迁移负责，这里确认回填仍然成立。
    "workflow_steps": ("slice_key", "cycle_key"),
    "role_task_sessions": ("slice_key", "cycle_key"),
}


def _columns(conn, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _insert_legacy_rows(conn) -> None:
    """模拟升级前只有 slice_key、没有 cycle_key 的旧行。"""
    conn.execute(
        "INSERT INTO tasks (id, title, created_at, updated_at, source_slice_key) "
        "VALUES ('T-legacy','legacy','2026-01-01','2026-01-01','cycle-a')")
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, slice_key) "
        "VALUES ('R-legacy','dev','T-legacy','cycle-a')")
    conn.execute(
        "INSERT INTO activities (task_id, kind, created_at, slice_key) "
        "VALUES ('T-legacy','comment','2026-01-01','cycle-a')")
    conn.execute(
        "INSERT INTO notes (id, role_slug, path, content, created_at, slice_key) "
        "VALUES ('N-legacy','dev','notes/a.md','body','2026-01-01','cycle-a')")
    conn.execute(
        "INSERT INTO context_manifests "
        "(run_id, role_slug, task_id, kind, budget_chars, total_chars, created_at, slice_key) "
        "VALUES ('R-legacy','dev','T-legacy','cic',100,10,'2026-01-01','cycle-a')")
    conn.execute(
        "INSERT INTO role_inbox_cursors "
        "(role_slug, task_id, slice_key, last_activity_id, updated_at) "
        "VALUES ('dev','T-legacy','cycle-a',0,'2026-01-01')")
    conn.execute(
        "INSERT INTO run_subagents "
        "(id, run_id, role_slug, tool_use_id, started_at, updated_at, slice_key) "
        "VALUES ('S-legacy','R-legacy','dev','tool-1','2026-01-01','2026-01-01','cycle-a')")
    conn.execute(
        "INSERT INTO task_dispatches "
        "(id, source_task_id, target_task_id, reason_code, reason_json, "
        " created_at, updated_at, source_slice_key) "
        "VALUES ('D-legacy','T-legacy','T-child','manual','{}','2026-01-01','2026-01-01','cycle-a')")
    conn.commit()


def test_expand_adds_compatible_cycle_columns(tmp_path):
    conn = connect(str(tmp_path / "expand.db"))
    try:
        for table, (_source, cycle_col) in TARGET_COLUMNS.items():
            assert cycle_col in _columns(conn, table), f"{table} missing {cycle_col}"
    finally:
        conn.close()


def test_backfill_makes_legacy_rows_readable(tmp_path):
    conn = connect(str(tmp_path / "backfill.db"))
    try:
        _insert_legacy_rows(conn)
        counts = db.backfill_slice_cycle_keys(conn)

        assert counts["runs"] >= 1
        assert counts["tasks"] >= 1
        assert counts["task_dispatches"] >= 1
        assert conn.execute(
            "SELECT cycle_key FROM runs WHERE id='R-legacy'").fetchone()[0] == "cycle-a"
        assert conn.execute(
            "SELECT cycle_key FROM activities WHERE task_id='T-legacy'").fetchone()[0] == "cycle-a"
        assert conn.execute(
            "SELECT cycle_key FROM notes WHERE id='N-legacy'").fetchone()[0] == "cycle-a"
        assert conn.execute(
            "SELECT cycle_key FROM context_manifests WHERE run_id='R-legacy'").fetchone()[0] == "cycle-a"
        assert conn.execute(
            "SELECT cycle_key FROM role_inbox_cursors "
            "WHERE role_slug='dev' AND slice_key='cycle-a'").fetchone()[0] == "cycle-a"
        assert conn.execute(
            "SELECT cycle_key FROM run_subagents WHERE id='S-legacy'").fetchone()[0] == "cycle-a"
        assert conn.execute(
            "SELECT source_cycle_key FROM tasks WHERE id='T-legacy'").fetchone()[0] == "cycle-a"
        assert conn.execute(
            "SELECT source_cycle_key FROM task_dispatches WHERE id='D-legacy'"
        ).fetchone()[0] == "cycle-a"

        # 回填是幂等的：再次执行不改变结果。
        assert db.backfill_slice_cycle_keys(conn) == {}
    finally:
        conn.close()


def test_backfill_fills_run_subagents_from_parent_run(tmp_path):
    """旧 subagent 行没有 slice_key 时，从父 run 的 cycle_key 回填。"""
    conn = connect(str(tmp_path / "subagents.db"))
    try:
        conn.execute(
            "INSERT INTO runs (id, role_slug, slice_key, cycle_key) "
            "VALUES ('R1','dev','cycle-b','cycle-b')")
        conn.execute(
            "INSERT INTO run_subagents "
            "(id, run_id, role_slug, tool_use_id, started_at, updated_at) "
            "VALUES ('S1','R1','dev','tool-1','2026-01-01','2026-01-01')")
        conn.commit()

        db.backfill_slice_cycle_keys(conn)
        assert conn.execute(
            "SELECT cycle_key FROM run_subagents WHERE id='S1'").fetchone()[0] == "cycle-b"
    finally:
        conn.close()


def test_backfilled_snapshot_services_read_via_cycle_key(tmp_path):
    """升级回填后的旧库：任务/run/workflow/活动/派发/角色上下文都按 cycle_key 读取。"""
    from anvil.services import dispatch
    from anvil.services import runs as runs_service
    from anvil.services import tasks as tasks_service
    from anvil.services import workflow as workflow_service

    path = str(tmp_path / "backfilled.db")
    conn = connect(path)
    try:
        now = now_iso()
        # 模拟升级前只有 legacy 列的行；重连时迁移会幂等回填 cycle_key。
        conn.execute(
            "INSERT INTO tasks (id, title, created_at, updated_at, source_slice_key) "
            "VALUES ('T-old','old',?,?,'cycle-old')", (now, now))
        conn.execute(
            "INSERT INTO workflows (id, task_id, definition_json, created_at, updated_at) "
            "VALUES ('W-old','T-old','{}',?,?)", (now, now))
        conn.execute(
            "INSERT INTO workflow_steps "
            "(workflow_id, step_id, title, role_slug, slice_key, updated_at) "
            "VALUES ('W-old','S-old','slice','dev','cycle-old',?)", (now,))
        conn.execute(
            "INSERT INTO runs "
            "(id, role_slug, task_id, status, slice_key, step_id, workflow_id, started_at) "
            "VALUES ('R-old','dev','T-old','suspended','cycle-old','S-old','W-old',?)",
            (now,))
        conn.execute(
            "INSERT INTO activities (task_id, kind, created_at, slice_key) "
            "VALUES ('T-old','comment',?,'cycle-old')", (now,))
        conn.execute(
            "INSERT INTO task_dispatches "
            "(id, source_task_id, target_task_id, reason_code, reason_json, "
            " created_at, updated_at, source_slice_key) "
            "VALUES ('D-old','T-old','T-child','manual','{}',?,?,'cycle-old')",
            (now, now))
        conn.execute(
            "INSERT INTO role_sessions "
            "(role_slug, session_id, status, current_task_id, current_context_key, "
            " current_slice_key, updated_at) "
            "VALUES ('dev','sid','idle','T-old','T-old::slice::S-old','S-old',?)",
            (now,))
        conn.commit()
    finally:
        conn.close()

    conn = connect(path)  # 再次初始化触发幂等回填
    try:
        assert db.missing_cycle_key_counts(conn) == {}

        task = tasks_service.get(conn, "T-old")
        assert task is not None and task["source_cycle_key"] == "cycle-old"

        run = runs_service.get_run(conn, "R-old")
        assert run is not None and run["cycle_key"] == "cycle-old"

        timeline = tasks_service.timeline(conn, "T-old")
        assert timeline and timeline[0]["cycle_key"] == "cycle-old"

        wf = workflow_service.get_workflow(conn, "W-old")
        assert wf is not None
        assert wf["steps"][0]["cycle_key"] == "cycle-old"

        dispatches = dispatch.list_dispatches(conn, "T-old")
        assert dispatches and dispatches[0]["source_cycle_key"] == "cycle-old"
        # 角色上下文：role_sessions.current_slice_key 无 cycle 兄弟列（legacy
        # 例外），公共 current_cycle_key 由它内部映射（见角色运行时 API 测试）。
        role_row = conn.execute(
            "SELECT current_slice_key FROM role_sessions WHERE role_slug='dev'"
        ).fetchone()
        assert role_row["current_slice_key"] == "S-old"
    finally:
        conn.close()


def _cycle_value(conn, table: str, target: str, where: str, params=()):
    return conn.execute(
        f"SELECT {target} FROM {table} WHERE {where}", params).fetchone()[0]


def _legacy_value(conn, table: str, target: str, where: str, params=()):
    value = _cycle_value(conn, table, target, where, params)
    return value


def test_service_writes_are_cycle_only(tmp_path):
    """新行经服务写路径只落 cycle_key；legacy 兼容列为空（#180 停止双写）。"""
    from anvil import config  # noqa: F401 —— autouse fixture 已把目录指向 tmp
    from anvil.services import agent_inbox, dispatch, memory
    from anvil.services import runs as runs_service
    from anvil.services import tasks as tasks_service
    from anvil.util import now_iso

    conn = connect(str(tmp_path / "dual.db"))
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO roles (slug, display_name, home_path, created_at, updated_at) "
            "VALUES ('dev','Dev','/tmp/dev',?,?), ('qa','QA','/tmp/qa',?,?)",
            (now, now, now, now))
        task = tasks_service.create(
            conn, id="T1", title="t", assignee="dev", assignees=["dev", "qa"])
        conn.commit()

        run = runs_service.create_run(conn, "dev", task["id"], slice_key="cycle-a")
        assert run["cycle_key"] == "cycle-a"
        assert _legacy_value(
            conn, "runs", "slice_key", "id=?", (run["id"],)) in (None, "")

        activity_id = ledger.emit_activity(
            conn, kind="comment", task_id=task["id"],
            role_slug="dev", slice_key="cycle-a")
        conn.commit()
        assert _cycle_value(
            conn, "activities", "cycle_key", "id=?", (activity_id,)) == "cycle-a"
        assert _legacy_value(
            conn, "activities", "slice_key", "id=?", (activity_id,)) in (None, "")

        note = memory.write_note(conn, "dev", "notes/dual.md", "body",
                                 task_id=task["id"], slice_key="cycle-a")
        assert _cycle_value(
            conn, "notes", "cycle_key", "id=?", (note["id"],)) == "cycle-a"
        assert _legacy_value(
            conn, "notes", "slice_key", "id=?", (note["id"],)) in (None, "")

        context_manifest.record(
            conn, run_id=run["id"], role_slug="dev", task_id=task["id"],
            kind="cic", budget_chars=100, total_chars=10, blocks=[],
            slice_key="cycle-a")
        assert _cycle_value(
            conn, "context_manifests", "cycle_key", "run_id=?", (run["id"],)) == "cycle-a"
        assert _legacy_value(
            conn, "context_manifests", "slice_key", "run_id=?",
            (run["id"],)) in (None, "")

        agent_inbox.commit(conn, "dev", task["id"], 1, cycle_key="cycle-a")
        # #240: active cursor writes land in canonical context_inbox_cursors
        # and no longer dual-write role_inbox_cursors.
        assert _cycle_value(
            conn, "context_inbox_cursors", "cycle_key",
            "role_slug='dev' AND task_id=? AND scope='cycle'",
            (task["id"],)) == "cycle-a"
        assert conn.execute(
            "SELECT COUNT(*) FROM role_inbox_cursors WHERE role_slug='dev' "
            "AND task_id=?", (task["id"],)).fetchone()[0] == 0

        out = dispatch.create_dispatch(
            conn, source_task_id=task["id"], target_role="qa", message="help",
            requester="human", source_slice_key="cycle-a", source_step_id="s1")
        assert out["dispatch"]["source_cycle_key"] == "cycle-a"
        assert out["dispatch"]["source_slice_key"] in (None, "")
        assert _cycle_value(
            conn, "tasks", "source_cycle_key", "id=?",
            (out["dispatch"]["target_task_id"],)) == "cycle-a"
        assert _legacy_value(
            conn, "tasks", "source_slice_key", "id=?",
            (out["dispatch"]["target_task_id"],)) in (None, "")
        assert _cycle_value(
            conn, "task_dispatches", "source_cycle_key", "id=?",
            (out["dispatch"]["id"],)) == "cycle-a"
        assert _legacy_value(
            conn, "task_dispatches", "source_slice_key", "id=?",
            (out["dispatch"]["id"],)) in (None, "")
    finally:
        conn.close()


def test_subagent_write_is_cycle_only(tmp_path):
    """运行时 subagent 观测写入只记录 cycle_key。"""
    from anvil.services.daemon import DaemonManager

    db_path = str(tmp_path / "subagent-dual.db")
    conn = connect(db_path)
    try:
        conn.execute(
            "INSERT INTO runs (id, role_slug, slice_key, cycle_key) "
            "VALUES ('R1','dev','cycle-a','cycle-a')")
        conn.commit()
    finally:
        conn.close()

    mgr = DaemonManager(db_path, enabled=False)
    role = mgr._role("dev")
    mgr._persist_subagent(
        role, "R1", None,
        {"tool_use_id": "tool-1", "tool_name": "Task", "status": "running"})

    conn = connect(db_path)
    try:
        row = conn.execute(
            "SELECT slice_key, cycle_key FROM run_subagents WHERE run_id='R1'").fetchone()
        assert row["slice_key"] in (None, "")
        assert row["cycle_key"] == "cycle-a"
    finally:
        conn.close()


def test_workflow_step_writes_are_cycle_only(tmp_path):
    """workflow 落板只写 cycle_key；legacy slice_key 列为空。"""
    from anvil.services import tasks as tasks_service
    from anvil.services import workflow_definition as wf_service

    conn = connect(str(tmp_path / "workflow-step.db"))
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO roles (slug, display_name, home_path, created_at, updated_at) "
            "VALUES ('dev','Dev','/tmp/dev',?,?)", (now, now))
        tasks_service.create(
            conn, id="T-WF", title="wf", assignee="dev", assignees=["dev"])
        conn.commit()

        wf = wf_service.create_workflow(
            conn, "T-WF",
            {"steps": [{"id": "S1", "title": "实现", "role": "dev"}]})

        row = conn.execute(
            "SELECT slice_key, cycle_key FROM workflow_steps "
            "WHERE workflow_id=? AND step_id='S1'", (wf["id"],)).fetchone()
        assert row is not None
        assert row["slice_key"] in (None, "")
        assert row["cycle_key"] == "S1"
    finally:
        conn.close()


# --- 守卫：应用写路径不得再写 legacy cycle 兼容列 -------------------------

_LEGACY_WRITE_TARGETS = {
    "runs": "slice_key",
    "activities": "slice_key",
    "notes": "slice_key",
    "context_manifests": "slice_key",
    "role_inbox_cursors": "slice_key",
    "run_subagents": "slice_key",
    "tasks": "source_slice_key",
    "task_dispatches": "source_slice_key",
    "workflow_steps": "slice_key",
}

# 迁移负责回填/加列，queries 是只读检测与回填助手；其余应用代码不得双写。
_GUARD_EXEMPT = {"db/migrations.py", "db/queries.py"}


def _resolve_sql(node, consts: dict[str, str]) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts = []
        for part in node.values:
            if isinstance(part, ast.Constant):
                parts.append(str(part.value))
            elif isinstance(part, ast.FormattedValue) and isinstance(part.value, ast.Name):
                parts.append(consts.get(part.value.id, ""))
        return "".join(parts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _resolve_sql(node.left, consts) + _resolve_sql(node.right, consts)
    if isinstance(node, ast.Name):
        return consts.get(node.id, "")
    return ""


def _legacy_write_violations(root) -> list[str]:
    violations: list[str] = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if rel in _GUARD_EXEMPT:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        consts: dict[str, str] = {}
        for node in ast.walk(tree):
            if (isinstance(node, ast.Assign) and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name)
                    and isinstance(node.value, ast.Constant)
                    and isinstance(node.value.value, str)):
                consts[node.targets[0].id] = node.value.value
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            func = node.func
            if not (isinstance(func, ast.Attribute)
                    and func.attr in ("execute", "executemany")):
                continue
            sql = _resolve_sql(node.args[0], consts)
            if not sql:
                continue
            for m in re.finditer(
                    r"INSERT\s+(?:OR\s+\w+\s+)?INTO\s+([A-Za-z_]+)\s*\(([^)]*)\)",
                    sql, re.IGNORECASE | re.DOTALL):
                table, columns = m.group(1).lower(), m.group(2)
                legacy = _LEGACY_WRITE_TARGETS.get(table)
                if legacy and re.search(rf"\b{legacy}\b", columns):
                    violations.append(
                        f"{rel}: INSERT INTO {table} writes legacy {legacy}")
                if legacy and re.search(rf"\b{legacy}\s*=", sql):
                    violations.append(
                        f"{rel}: INSERT INTO {table} upsert writes legacy {legacy}")
            for m in re.finditer(
                    r"UPDATE\s+([A-Za-z_]+)\s+SET\s+(.*?)(?:\bWHERE\b|$)",
                    sql, re.IGNORECASE | re.DOTALL):
                table, sets = m.group(1).lower(), m.group(2)
                legacy = _LEGACY_WRITE_TARGETS.get(table)
                if legacy and re.search(rf"\b{legacy}\s*=", sets):
                    violations.append(
                        f"{rel}: UPDATE {table} SET writes legacy {legacy}")
    return violations


def test_application_writes_do_not_touch_legacy_cycle_columns():
    """应用代码（迁移/只读助手除外）只写 cycle_key，不再双写 legacy 列。"""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "backend" / "anvil"
    assert _legacy_write_violations(root) == []


# --- 守卫：应用读路径不得再回退 legacy cycle 兼容列（#181） ----------------

_READ_GUARD_EXEMPT = {"db/migrations.py"}

# 显式的读回退：prefer 助手，或 cycle_key 与 legacy slice_key 的 COALESCE。
# ``NULLIF(cycle_key,'')`` 单独使用是空值归一，不是 legacy 回退，允许。
_READ_FALLBACK_PATTERNS = (
    re.compile(r"prefer_cycle_key"),
    re.compile(r"prefer_cycle_sql"),
    re.compile(
        r"COALESCE\s*\(\s*NULLIF\s*\(\s*(?:\w+\.)?(?:source_)?cycle_key\s*,"
        r"\s*''\s*\)\s*,\s*(?:\w+\.)?(?:source_)?slice_key", re.IGNORECASE),
    re.compile(
        r"COALESCE\s*\(\s*(?:\w+\.)?(?:source_)?cycle_key\s*,"
        r"\s*(?:\w+\.)?(?:source_)?slice_key", re.IGNORECASE),
)


def _read_fallback_violations(root) -> list[str]:
    violations: list[str] = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if rel in _READ_GUARD_EXEMPT:
            continue
        text = path.read_text(encoding="utf-8")
        for pattern in _READ_FALLBACK_PATTERNS:
            for match in pattern.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                violations.append(f"{rel}:{line}: {match.group(0)}")
    return violations


def test_application_reads_do_not_fall_back_to_legacy_cycle_columns():
    """应用层（迁移除外）只读 cycle_key，不存在 prefer/COALESCE 回退分支。"""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "backend" / "anvil"
    assert _read_fallback_violations(root) == []


def test_db_no_longer_exports_prefer_helpers():
    assert not hasattr(db, "prefer_cycle_key")
    assert not hasattr(db, "prefer_cycle_sql")


# --- 守卫：输入边界不接受 legacy slice_key（#182） --------------------------

_INPUT_GUARD_EXEMPT = {"api/cycle_input.py"}

# 请求处理不得再读取/回退 legacy cycle 输入；拒绝逻辑集中在 cycle_input.py。
_INPUT_READ_PATTERNS = (
    re.compile(r"""(?:body|payload)\.get\(\s*["']slice_key["']"""),
    re.compile(r"""(?:body|payload)\[\s*["']slice_key["']\s*\]"""),
    re.compile(r"""query_params(?:\.get\(\s*|\[\s*)["']slice_key["']"""),
)


def _input_read_violations(root) -> list[str]:
    violations: list[str] = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if rel in _INPUT_GUARD_EXEMPT:
            continue
        text = path.read_text(encoding="utf-8")
        for pattern in _INPUT_READ_PATTERNS:
            for match in pattern.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                violations.append(f"{rel}:{line}: {match.group(0)}")
    return violations


def test_request_handlers_do_not_read_legacy_slice_key_input():
    """应用代码不再从请求体/查询参数读取或回退 legacy slice_key。"""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "backend" / "anvil"
    assert _input_read_violations(root) == []


def test_note_write_model_declares_only_canonical_inputs():
    """边界模型不再声明 legacy 执行输入；legacy 输入由校验器显式拒绝。"""
    from anvil import schemas

    props = schemas.NoteWriteIn.model_json_schema()["properties"]
    assert "cycle_id" in props
    for legacy in ("cycle_key", "slice_key", "body_step_id", "loop_id",
                   "loop_header_id"):
        assert legacy not in props


def test_public_contract_strips_legacy_without_promoting():
    """公开边界只删除 legacy 字段，不再从旧字段合成 cycle_key。"""
    from anvil.public_contract import strip_deprecated_cycle_fields

    assert strip_deprecated_cycle_fields({"slice_key": "old"}) == {}
    assert strip_deprecated_cycle_fields(
        {"source_slice_key": "old"}) == {}
    assert strip_deprecated_cycle_fields(
        {"cycle_key": "new", "slice_key": "old"}) == {"cycle_key": "new"}
    assert strip_deprecated_cycle_fields(
        {"source_cycle_key": "new", "source_slice_key": "old"}
    ) == {"source_cycle_key": "new"}


def test_api_schemas_expose_only_cycle_key():
    """Contract（T46）：公开响应模型只暴露 cycle_key，旧字段消失。"""
    from anvil import schemas

    for model, removed, kept in (
        (schemas.RunOut, "slice_key", "cycle_key"),
        (schemas.WorkflowStepOut, "slice_key", "cycle_key"),
        (schemas.WorkflowGraphNodeOut, "slice_key", "cycle_key"),
        (schemas.SubagentRecordOut, "slice_key", "cycle_key"),
        (schemas.ContextManifestOut, "slice_key", "cycle_key"),
        (schemas.TimelineEventOut, "slice_key", "cycle_key"),
        (schemas.TaskOut, "source_slice_key", "source_cycle_key"),
        (schemas.TaskDispatchOut, "source_slice_key", "source_cycle_key"),
    ):
        props = model.model_json_schema()["properties"]
        assert kept in props, f"{model.__name__} missing {kept}"
        assert removed not in props, (
            f"{model.__name__}.{removed} must not be in the public contract")


async def test_api_responses_expose_only_cycle_key(client, app):
    from anvil.db import open_conn
    from anvil.services import context_manifest
    from anvil.services import tasks as tasks_service
    from anvil.util import now_iso

    # v1.8x #227：请求只接受 cycle_id；响应只暴露 cycle_key 标签。
    created = await client.post(
        "/api/v1/runs",
        json={"role_slug": "qa-role", "cycle_id": "cycle-api"},
        headers=human_headers(),
    )
    assert created.status_code == 201, created.text
    run = created.json()
    assert run["cycle_key"] == "cycle-api"
    assert "slice_key" not in run

    conn = open_conn(app.state.db_path)
    try:
        now = now_iso()
        from anvil.services import roles as roles_service
        roles_service.create(conn, slug="qa-role", display_name="qa", definition={})
        task = tasks_service.create(
            conn, id="T-API", title="api", assignee="qa-role")
        conn.execute(
            "UPDATE tasks SET source_slice_key='cycle-api', "
            "source_cycle_key='cycle-api' WHERE id=?", (task["id"],))
        ledger.emit_activity(
            conn, kind="comment", task_id=task["id"], role_slug="qa-role",
            slice_key="cycle-api")
        context_manifest.record(
            conn, run_id=run["id"], role_slug="qa-role", task_id=task["id"],
            kind="cic", budget_chars=100, total_chars=10, blocks=[],
            slice_key="cycle-api")
        conn.execute(
            "INSERT INTO run_subagents "
            "(id, run_id, role_slug, tool_use_id, started_at, updated_at, "
            " slice_key, cycle_key) "
            "VALUES ('S-API',?,'qa-role','tool-1',?,?,'cycle-api','cycle-api')",
            (run["id"], now, now))
        conn.commit()
    finally:
        conn.close()

    task_resp = await client.get(
        f"/api/v1/tasks/{task['id']}", headers=human_headers())
    assert task_resp.status_code == 200, task_resp.text
    task_json = task_resp.json()
    assert task_json["source_cycle_key"] == "cycle-api"
    assert "source_slice_key" not in task_json

    timeline = await client.get(
        f"/api/v1/tasks/{task['id']}/timeline", headers=human_headers())
    assert timeline.status_code == 200, timeline.text
    assert timeline.json()["items"][0]["cycle_key"] == "cycle-api"
    assert "slice_key" not in timeline.json()["items"][0]

    manifest = await client.get(
        f"/api/v1/runs/{run['id']}/context-manifest", headers=human_headers())
    assert manifest.status_code == 200, manifest.text
    assert manifest.json()[0]["cycle_key"] == "cycle-api"
    assert "slice_key" not in manifest.json()[0]

    subagents = await client.get(
        f"/api/v1/runs/{run['id']}/subagents", headers=human_headers())
    assert subagents.status_code == 200, subagents.text
    assert subagents.json()[0]["cycle_key"] == "cycle-api"
    assert "slice_key" not in subagents.json()[0]


# --- T44 migrate batch 3：tasks / dispatch / delegation lineage / subagents ---
# Migrate 阶段把读取点切到 cycle_key（source_cycle_key），slice_key 只作回退；
# 写入继续双列，公开契约保持不变直到 T46。

def _seed_roles(conn, *slugs: str) -> None:
    from anvil.util import now_iso

    now = now_iso()
    for slug in slugs:
        conn.execute(
            "INSERT INTO roles (slug, display_name, home_path, created_at, updated_at) "
            "VALUES (?,?,?,?,?)", (slug, slug, f"/tmp/{slug}", now, now))
    conn.commit()


def _dispatch_env(conn, *, task_id: str = "T-D") -> dict:
    from anvil.services import tasks as tasks_service

    _seed_roles(conn, "dev", "qa")
    return tasks_service.create(
        conn, id=task_id, title="来源", assignee="dev", assignees=["dev", "qa"])


def test_dispatch_writes_cycle_only(tmp_path):
    """派遣来源只写 source_cycle_key，legacy 兼容列为空。"""
    from anvil.services import dispatch

    conn = connect(str(tmp_path / "dispatch-cycle.db"))
    try:
        task = _dispatch_env(conn)
        out = dispatch.create_dispatch(
            conn, source_task_id=task["id"], target_role="qa", message="help",
            requester="human", source_cycle_key="cycle-z", source_step_id="s1")
        d = out["dispatch"]
        assert d["source_cycle_key"] == "cycle-z"
        assert d["source_slice_key"] in (None, "")
        assert out["task"]["source_cycle_key"] == "cycle-z"
        assert out["task"]["source_slice_key"] in (None, "")
        assert conn.execute(
            "SELECT source_cycle_key FROM task_dispatches WHERE id=?",
            (d["id"],)).fetchone()[0] == "cycle-z"
        assert conn.execute(
            "SELECT source_slice_key FROM task_dispatches WHERE id=?",
            (d["id"],)).fetchone()[0] in (None, "")
        assert conn.execute(
            "SELECT source_slice_key FROM tasks WHERE id=?",
            (d["target_task_id"],)).fetchone()[0] in (None, "")

        again = dispatch.create_dispatch(
            conn, source_task_id=task["id"], target_role="qa", message="help",
            requester="human", source_cycle_key="cycle-z", source_step_id="s1")
        assert again["reused"] is True
        assert again["dispatch"]["id"] == d["id"]
    finally:
        conn.close()


def test_dispatch_prefers_cycle_key_over_slice_key(tmp_path):
    from anvil.services import dispatch

    conn = connect(str(tmp_path / "dispatch-prefer.db"))
    try:
        task = _dispatch_env(conn)
        out = dispatch.create_dispatch(
            conn, source_task_id=task["id"], target_role="qa", message="help",
            requester="human", source_slice_key="slice-old",
            source_cycle_key="cycle-new")
        d = out["dispatch"]
        assert d["source_cycle_key"] == "cycle-new"
        assert d["source_slice_key"] in (None, "")
    finally:
        conn.close()


def test_dispatch_reads_backfilled_cycle_key_rows(tmp_path):
    """升级回填后旧行读 cycle_key：幂等复用仍命中。"""
    from anvil.services import dispatch

    conn = connect(str(tmp_path / "dispatch-legacy.db"))
    try:
        task = _dispatch_env(conn)
        first = dispatch.create_dispatch(
            conn, source_task_id=task["id"], target_role="qa", message="help",
            requester="human", source_slice_key="legacy-c", source_step_id="s1")
        target_id = first["dispatch"]["target_task_id"]
        # 模拟回填后的旧行：legacy 列保留，cycle 列已有值。
        conn.execute(
            "UPDATE task_dispatches SET source_cycle_key=?, source_slice_key=? "
            "WHERE id=?", ("legacy-c", "legacy-c", first["dispatch"]["id"]))
        conn.execute(
            "UPDATE tasks SET source_cycle_key=?, source_slice_key=? WHERE id=?",
            ("legacy-c", "legacy-c", target_id))
        conn.commit()

        rows = dispatch.list_dispatches(conn, task["id"])
        assert rows[0]["source_cycle_key"] == "legacy-c"

        again = dispatch.create_dispatch(
            conn, source_task_id=task["id"], target_role="qa", message="help",
            requester="human", source_cycle_key="legacy-c", source_step_id="s1")
        assert again["reused"] is True
        assert again["dispatch"]["id"] == first["dispatch"]["id"]
        assert again["dispatch"]["source_cycle_key"] == "legacy-c"
    finally:
        conn.close()


def test_list_delegations_reads_cycle_key(tmp_path):
    """委派工单读取 source_cycle_key（升级回填后旧行也有该值）。"""
    from anvil.services import tasks as tasks_service

    conn = connect(str(tmp_path / "delegations.db"))
    try:
        _seed_roles(conn, "dev", "qa")
        tasks_service.create(conn, id="P-DEL", title="父", assignee="dev")
        tasks_service.create(
            conn, id="D-OLD", title="旧委派", type="delegation",
            parent_id="P-DEL", parent_step_id="s1", assignee="qa",
            created_by="agent:dev")
        tasks_service.create(
            conn, id="D-NEW", title="新委派", type="delegation",
            parent_id="P-DEL", parent_step_id="s1", assignee="qa",
            created_by="agent:dev")
        conn.execute(
            "UPDATE tasks SET source_slice_key='legacy-c', "
            "source_cycle_key='legacy-c' WHERE id='D-OLD'")
        conn.execute(
            "UPDATE tasks SET source_slice_key='slice-old', "
            "source_cycle_key='cycle-new' WHERE id='D-NEW'")
        conn.commit()

        rows = {r["id"]: r for r in tasks_service.list_delegations(conn, "P-DEL")}
        assert rows["D-OLD"]["source_cycle_key"] == "legacy-c"
        assert rows["D-NEW"]["source_cycle_key"] == "cycle-new"
    finally:
        conn.close()


def test_cic_dispatch_lineage_prefers_cycle_key(tmp_path):
    """CIC 的派遣血缘按 cycle_key 归属；旧 slice_key 不再命中。"""
    from anvil.services import dispatch
    from anvil.services.context_engine import build_context_blocks

    conn = connect(str(tmp_path / "dispatch-cic.db"))
    try:
        task = _dispatch_env(conn)
        dispatch.create_dispatch(
            conn, source_task_id=task["id"], target_role="qa", message="help",
            requester="human", source_slice_key="slice-old",
            source_cycle_key="cycle-new", source_step_id="s1")

        def names(cycle: str) -> list:
            return [b.get("name") for b in build_context_blocks(
                conn, "dev", task["id"], slice_key=cycle)]

        assert "dispatches" in names("cycle-new")
        assert "dispatches" not in names("slice-old")
    finally:
        conn.close()


def test_startup_warning_reports_missing_cycle_key(tmp_path, caplog):
    conn = connect(str(tmp_path / "warn.db"))
    try:
        _insert_legacy_rows(conn)

        with caplog.at_level(logging.WARNING, logger="anvil.db"):
            counts = db.warn_missing_cycle_keys(conn)

        assert counts["runs"] == 1
        assert counts["task_dispatches"] == 1
        assert "cycle_key" in caplog.text
        assert "runs" in caplog.text
    finally:
        conn.close()


# --- T43 migrate batch 2：scheduler / ledger / decisions / context ---

def _seed_workflow(conn, *, wf_id="W1", task_id="T1", step_id="S1",
                   slice_key=None, cycle_key=None, kind="task", role="dev"):
    """最小 workflow + step 行；slice_key/cycle_key 可故意不一致，验证读取优先级。"""
    now = now_iso()
    conn.execute(
        "INSERT OR IGNORE INTO tasks (id, title, created_at, updated_at) "
        "VALUES (?, 't', ?, ?)", (task_id, now, now))
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, created_at, updated_at) "
        "VALUES (?, ?, '{}', ?, ?)", (wf_id, task_id, now, now))
    conn.execute(
        "INSERT INTO workflow_steps "
        "(workflow_id, step_id, title, role_slug, slice_key, cycle_key, kind, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (wf_id, step_id, "slice", role, slice_key, cycle_key, kind, now))
    conn.commit()


class _FailedExecution:
    status = "failed"
    evidence = {}
    job_id = "J1"


def test_check_ledger_evidence_prefers_cycle_key(tmp_path):
    """验收证据归属：step 行 cycle_key 与 slice_key 不一致时按 cycle_key 记账。"""
    from anvil.services import check_ledger

    conn = connect(str(tmp_path / "ledger-cycle.db"))
    try:
        _seed_workflow(conn, step_id="c1.scope",
                       slice_key="legacy-cycle", cycle_key="cycle-new")
        job = {"id": "J1", "task_id": "T1",
               "spec_json": '{"lock_ref": {"workflow_id": "W1", "step_id": "c1.scope"}}'}
        check_ledger.record_check_run(conn, job, _FailedExecution())
        rows = check_ledger.rows(conn, workflow_id="W1", record_type="run")
        assert rows and rows[0]["slice_key"] == "cycle-new"
    finally:
        conn.close()


def test_check_ledger_evidence_reads_cycle_key_only(tmp_path):
    """证据归属只读 step 的 cycle_key；legacy slice_key 不再参与读取。"""
    from anvil.services import check_ledger

    conn = connect(str(tmp_path / "ledger-legacy.db"))
    try:
        _seed_workflow(conn, step_id="c1.scope", cycle_key="legacy-cycle")
        job = {"id": "J1", "task_id": "T1",
               "spec_json": '{"lock_ref": {"workflow_id": "W1", "step_id": "c1.scope"}}'}
        check_ledger.record_check_run(conn, job, _FailedExecution())
        rows = check_ledger.rows(conn, workflow_id="W1", record_type="run")
        assert rows and rows[0]["slice_key"] == "legacy-cycle"
    finally:
        conn.close()


def test_slice_decision_reads_cycle_key_from_canonical_slice(tmp_path):
    """人工决策：decision 行没写 cycle_key 时从 canonical Slice/Cycle 读取。"""
    from anvil.services import slice_decisions

    conn = connect(str(tmp_path / "decision-cycle.db"))
    try:
        _seed_workflow(conn, step_id="S1",
                       slice_key="legacy-cycle", cycle_key="cycle-new")
        now = now_iso()
        # canonical v1.8x rows; the legacy workflow_steps cycle_key is ignored.
        conn.execute(
            "INSERT INTO cycles (cycle_id, workflow_id, loop_item_id, cycle_key, "
            " title, split_plan_id, created_at) "
            "VALUES ('C1','W1','L1','cycle-new','t','P1',?)", (now,))
        conn.execute(
            "INSERT INTO workflow_slices (id, workflow_id, slice_id, step_id, "
            " cycle_id, slice_kind, title, role_slug, role_binding_source, "
            " created_at, updated_at) "
            "VALUES ('WS1','W1','S1','S1','C1','flat','slice','dev',"
            " 'workflow',?,?)", (now, now))
        conn.execute(
            "INSERT INTO decision_requests "
            "(id, task_id, workflow_id, execution_no, slice_id, cycle_key, "
            " questions_json, state, created_at) "
            "VALUES ('D1','T1','W1',1,'S1',NULL,'[]','pending',?)", (now,))
        conn.commit()

        got = slice_decisions.get(conn, "D1")
        assert got is not None
        assert got["cycle_key"] == "cycle-new"
        # 阻塞仍按 slice (step_id) 生效，范围不因 cycle 回退而变化。
        assert slice_decisions.pending_for_slice(conn, "W1", "S1")["id"] == "D1"
        assert slice_decisions.pending_for_slice(conn, "W1", "other") is None
    finally:
        conn.close()


def test_slice_decision_prefers_row_cycle_key_over_step(tmp_path):
    """decision 行自己的 cycle_key 优先于 step 推导值。"""
    from anvil.services import slice_decisions

    conn = connect(str(tmp_path / "decision-own.db"))
    try:
        _seed_workflow(conn, step_id="S1",
                       slice_key="legacy-cycle", cycle_key="step-cycle")
        conn.execute(
            "INSERT INTO decision_requests "
            "(id, task_id, workflow_id, execution_no, slice_id, cycle_key, "
            " questions_json, state, created_at) "
            "VALUES ('D1','T1','W1',1,'S1','own-cycle','[]','pending',?)", (now_iso(),))
        conn.commit()
        assert slice_decisions.get(conn, "D1")["cycle_key"] == "own-cycle"
    finally:
        conn.close()


def test_context_timeline_reads_cycle_key_only(tmp_path):
    """上下文时间线按 cycle_key 过滤活动；legacy slice_key 不参与作用域。"""
    from anvil.services.daemon import DaemonManager

    db_path = str(tmp_path / "context-cycle.db")
    conn = connect(db_path)
    try:
        _seed_workflow(conn, step_id="S1")
        conn.execute(
            "INSERT INTO activities (task_id, kind, created_at, slice_key, cycle_key) "
            "VALUES ('T1','comment',?,'legacy-cycle','cycle-new')", (now_iso(),))
        conn.execute(
            "INSERT INTO activities (task_id, kind, created_at, slice_key, cycle_key) "
            "VALUES ('T1','comment',?,'only-legacy','only-legacy')", (now_iso(),))
        conn.commit()

        mgr = DaemonManager(db_path, enabled=False)
        # 两个活动都进入 task-wide 作用域；按 cycle_key 精确过滤各得其一。
        assert mgr._slot_seen_activity(conn, "dev", "T1", "cycle-new") >= 1
        assert mgr._slot_seen_activity(conn, "dev", "T1", "only-legacy") >= 1
    finally:
        conn.close()


def test_scheduler_recovery_prefers_cycle_key(tmp_path):
    """调度自动恢复：run 同时有两个键时，新 run 沿用 cycle_key。"""
    from anvil.scheduler import Scheduler

    db_path = str(tmp_path / "scheduler-cycle.db")
    conn = connect(db_path)
    try:
        now = now_iso()
        # 早于自动恢复退避窗口，但仍落在 RUN_AUTO_RECOVER_MAX_AGE_SECONDS 内。
        old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        conn.execute(
            "INSERT INTO tasks (id, title, status, created_at, updated_at) "
            "VALUES ('T1', 't', 'in_progress', ?, ?)", (now, now))
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, slice_key, cycle_key, "
            " started_at, ended_at) "
            "VALUES ('R-old','dev','T1','failed','legacy-cycle','cycle-new',?,?)",
            (old, old))
        conn.commit()

        Scheduler(db_path, orchestrator=None)._recover_failed_runs(conn)

        row = conn.execute(
            "SELECT slice_key, cycle_key FROM runs WHERE recovery_of_run_id='R-old'"
        ).fetchone()
        assert row is not None
        assert row["cycle_key"] == "cycle-new"
        assert row["slice_key"] in (None, "")
    finally:
        conn.close()


def test_startup_invokes_cycle_key_sentinel(tmp_path, monkeypatch):
    """启动流程（connect → init_schema）必须执行「缺 cycle_key」哨兵。"""
    calls: list[int] = []

    def spy(conn):
        calls.append(1)
        return {}

    monkeypatch.setattr(db.queries, "warn_missing_cycle_keys", spy)
    conn = connect(str(tmp_path / "startup.db"))
    conn.close()
    assert calls == [1]
