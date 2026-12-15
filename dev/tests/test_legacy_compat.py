"""旧 ``waiting_for_human`` 等待的兼容（issue #30，scheduler 接缝）。

旧 workflow 的等待是「角色 + slice_key（旧 cycle）+ 最后一条 @human」的启发式。
升级后同一 cycle 的每个 ``workflow_steps`` 行都是独立 slice，旧启发式必须：

- 只作用于当前 slice（同 cycle 的兄弟 slice 不被牵连）；
- 新的 slice 级 ``decision_requests`` 优先，决策被回答/取消后旧提及不再阻塞；
- 等待锚点是未结算的 parked ``@human`` mention 本身，``run.started_at`` 轮换
  （resume/spawn/session reset）不会把未回答等待推走；human 回复或更新的
  ``@human`` 请求才会结算/推进锚点。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from anvil import config
from anvil import db as db_module
from anvil.db import connect
from anvil.scheduler import Scheduler
from anvil.services import slice_decisions
from anvil.services import tasks as tasks_service
from anvil.util import now_iso

pytest.importorskip("anvil.graph")

OLD = "2020-01-01T00:00:00+00:00"


def _old(seconds: int = 3600) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()


class _Orch:
    def __init__(self):
        self.pumped: list[tuple[str, str]] = []

    def pump(self, db_path, run_id, event, payload=None):
        self.pumped.append((run_id, event))


def _seed(conn, *, run_started: str = OLD,
          mention_step: str | None = "S1",
          mention_cycle: str | None = "A",
          mention_role: str = "dev") -> None:
    """两个 slice 同属旧 cycle A，各自 running + suspended。"""
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','t','in_progress',?,?)", (OLD, OLD))
    conn.execute(
        "INSERT INTO workflows (id,task_id,definition_json,status,created_at,updated_at) "
        "VALUES ('W1','T1','{}','running',?,?)", (OLD, OLD))
    for step_id, run_id in (("S1", "R1"), ("S2", "R2")):
        conn.execute(
            "INSERT INTO workflow_steps "
            "(workflow_id,step_id,title,role_slug,status,run_id,started_at,"
            " slice_key,cycle_key,updated_at) "
            "VALUES ('W1',?,?,'dev','running',?,?,?, ?,?)",
            (step_id, step_id, run_id, run_started, "A", "A", OLD))
        conn.execute(
            "INSERT INTO runs (id,role_slug,task_id,status,workflow_id,step_id,"
            " cycle_key,started_at) VALUES (?,?,?,?,?,?,?,?)",
            (run_id, "dev", "T1", "suspended", "W1", step_id, "A", run_started))
        conn.execute(
            "INSERT INTO activities (task_id,role_slug,run_id,kind,payload_json,"
            " created_at) VALUES ('T1','dev',?,'run','{}',?)",
            (run_id, OLD))
    if mention_step is not None or mention_cycle is not None:
        conn.execute(
            "INSERT INTO activities (task_id,role_slug,run_id,kind,payload_json,"
            " slice_key,step_id,created_at) VALUES "
            "('T1',?,'R1','mention',?,?,?,?)",
            (mention_role, '{"target": "human", "message": "请确认"}',
             mention_cycle, mention_step, _old(1800)))
    conn.commit()


def _scheduler(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STEP_NUDGE_SECONDS", 60)
    monkeypatch.setattr(config, "STEP_MAX_NUDGES", 3)
    db_path = str(tmp_path / "t.db")
    conn = connect(db_path)
    orch = _Orch()
    return conn, Scheduler(db_path, orch), orch


def test_legacy_cycle_wait_blocks_only_its_own_slice(tmp_path, monkeypatch):
    conn, sched, orch = _scheduler(tmp_path, monkeypatch)
    _seed(conn)

    sched._nudge_stalled(conn)

    # S1 的最后一条 @human 是合法旧等待：保持挂起。
    assert ("R1", "resume") not in orch.pumped
    # 同一旧 cycle 的兄弟 slice S2 不被 S1 的等待牵连。
    assert ("R2", "resume") in orch.pumped


def test_legacy_plain_mention_resolves_as_parked_notification(tmp_path, monkeypatch):
    """Legacy plain @human: a notification on read, but still parks the old run."""
    conn, _sched, _orch = _scheduler(tmp_path, monkeypatch)
    _seed(conn)

    last = tasks_service.last_mention(
        conn, "T1", "dev", slice_key="A", step_id="S1")
    assert last is not None
    assert last["payload"]["reply_required"] is False
    assert last["payload"]["park_run"] is True
    assert tasks_service.waiting_for_human(
        conn, "T1", "dev", slice_key="A", step_id="S1") is True


def test_legacy_wait_is_cleared_by_human_reply(tmp_path, monkeypatch):
    conn, sched, orch = _scheduler(tmp_path, monkeypatch)
    _seed(conn)
    conn.execute(
        "INSERT INTO activities (task_id,role_slug,run_id,kind,payload_json,"
        " slice_key,step_id,created_at) VALUES "
        "('T1','human','R1','mention',?, 'A','S1',?)",
        ('{"target": "dev", "message": "按方案 A 继续"}', _old(1200)))
    conn.commit()

    sched._nudge_stalled(conn)

    assert ("R1", "resume") in orch.pumped


def test_legacy_wait_ignores_out_of_scope_human_reply(tmp_path, monkeypatch):
    """人类活动只在当前 slice 作用域内回答提醒；兄弟 slice 不误清。"""
    conn, sched, orch = _scheduler(tmp_path, monkeypatch)
    _seed(conn)
    conn.execute(
        "INSERT INTO activities (task_id,role_slug,run_id,kind,payload_json,"
        " slice_key,step_id,created_at) VALUES "
        "('T1','human','R2','comment','{\"body\":\"别处\"}', 'A','S2',?)",
        (_old(1200),))
    conn.commit()

    sched._nudge_stalled(conn)

    assert ("R1", "resume") not in orch.pumped


def test_legacy_wait_is_cleared_by_role_mention_back(tmp_path, monkeypatch):
    """@human 之后角色又 @ 回等待角色 → 新的工作请求，不再等人工。"""
    conn, sched, orch = _scheduler(tmp_path, monkeypatch)
    _seed(conn)
    conn.execute(
        "INSERT INTO activities (task_id,role_slug,run_id,kind,payload_json,"
        " slice_key,step_id,created_at) VALUES "
        "('T1','qa','R1','mention',?, 'A','S1',?)",
        ('{"target": "dev", "message": "继续实现"}', _old(1200)))
    conn.commit()

    sched._nudge_stalled(conn)

    assert ("R1", "resume") in orch.pumped


def test_legacy_wait_survives_newer_run_started_at(tmp_path, monkeypatch):
    """等待锚点是 mention 身份/创建时间；run.started_at 轮换不推走未回答等待。"""
    conn, sched, orch = _scheduler(tmp_path, monkeypatch)
    # 新 run 从 1 小时前开始，未回答的 @human 提及（2 小时前）仍属于等待锚点。
    _seed(conn, run_started=_old(3600))
    conn.execute(
        "UPDATE activities SET created_at=? WHERE kind='mention' "
        "AND task_id='T1'", (_old(7200),))
    conn.commit()

    sched._nudge_stalled(conn)

    assert ("R1", "resume") not in orch.pumped


def test_legacy_context_columns_backfill_is_null_only(tmp_path, monkeypatch):
    """旧 per-cycle 上下文槽保留原 session；只补 NULL 查询列，不破坏数据。"""
    conn = connect(str(tmp_path / "t.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO role_task_sessions "
        "(role_slug,task_key,task_id,slice_key,slice_id,cycle_key,session_id,"
        " status,created_at,updated_at) "
        "VALUES ('dev','T1::slice::A','T1','A',NULL,NULL,'legacy-sess',"
        " 'idle',?,?)", (now, now))
    # 已是新模型的槽：不得被回填覆盖。
    conn.execute(
        "INSERT INTO role_task_sessions "
        "(role_slug,task_key,task_id,slice_key,slice_id,cycle_key,session_id,"
        " status,created_at,updated_at) "
        "VALUES ('dev','T1::slice::A.execute','T1','A.execute','A.execute',"
        " 'A','new-sess','idle',?,?)", (now, now))
    conn.commit()
    # 回到升级前状态：显式 cycle_key 未回填。
    conn.execute(
        "UPDATE role_task_sessions SET cycle_key=NULL "
        "WHERE task_key='T1::slice::A'")
    conn.execute("DELETE FROM settings WHERE key='schema.role_slice_context_v1'")
    conn.commit()

    db_module._migrate_role_slice_context_v1(conn)

    legacy = conn.execute(
        "SELECT slice_id, cycle_key, session_id FROM role_task_sessions "
        "WHERE task_key='T1::slice::A'").fetchone()
    assert tuple(legacy) == (None, "A", "legacy-sess")  # 旧槽不拆分/不删
    newer = conn.execute(
        "SELECT slice_id, cycle_key, session_id FROM role_task_sessions "
        "WHERE task_key='T1::slice::A.execute'").fetchone()
    assert tuple(newer) == ("A.execute", "A", "new-sess")


def test_stale_waiting_human_suspend_kind_is_revalidated(tmp_path, monkeypatch):
    """旧上下文已把 run 标成 waiting_human；human 答复后该分类必须失效。"""
    conn, sched, orch = _scheduler(tmp_path, monkeypatch)
    _seed(conn)
    conn.execute("UPDATE runs SET suspend_kind='waiting_human'")
    conn.execute(
        "INSERT INTO activities (task_id,role_slug,run_id,kind,payload_json,"
        " slice_key,step_id,created_at) VALUES "
        "('T1','human','R1','mention',?, 'A','S1',?)",
        ('{"target": "dev", "message": "按方案 A 继续"}', _old(1200)))
    conn.commit()

    sched._nudge_stalled(conn)

    assert ("R1", "resume") in orch.pumped


def test_legacy_rows_keep_running_after_backfill(tmp_path, monkeypatch):
    """升级前写入的 workflow_steps 行（无新列）仍按 depends_on 继续推进。"""
    db_path = str(tmp_path / "t.db")
    conn = connect(db_path)
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','t','in_progress',?,?)", (OLD, OLD))
    conn.execute(
        "INSERT INTO workflows (id,task_id,definition_json,status,created_at,updated_at) "
        "VALUES ('W1','T1','{}','running',?,?)", (OLD, OLD))
    # 旧行：只有 slice_key，没有 cycle_key/body_step_id/slice_kind。
    for step_id, role, deps in (
            ("A.scope", "dev", "[]"), ("A.execute", "qa", '["A.scope"]')):
        conn.execute(
            "INSERT INTO workflow_steps (workflow_id,step_id,title,role_slug,status,"
            " depends_on_json,slice_key,updated_at) "
            "VALUES ('W1',?,?,?,'pending',?, 'A',?)",
            (step_id, step_id, role, deps, OLD))
    conn.commit()

    sched = Scheduler(db_path, _Orch())
    sched._advance_workflows(conn)
    row = conn.execute(
        "SELECT status, run_id FROM workflow_steps WHERE step_id='A.scope'"
    ).fetchone()
    assert row["status"] == "running" and row["run_id"]
    assert conn.execute(
        "SELECT status FROM workflow_steps WHERE step_id='A.execute'"
    ).fetchone()["status"] == "pending"

    conn.execute(
        "UPDATE workflow_steps SET status='approved' WHERE step_id='A.scope'")
    conn.commit()
    sched._advance_workflows(conn)
    assert conn.execute(
        "SELECT status FROM workflow_steps WHERE step_id='A.execute'"
    ).fetchone()["status"] == "running"


def test_pending_decision_takes_precedence_and_is_slice_scoped(tmp_path, monkeypatch):
    """新路径优先：pending 决策只阻塞自己 slice；旧 cycle 提及不波及兄弟。"""
    conn, sched, orch = _scheduler(tmp_path, monkeypatch)
    _seed(conn, mention_step=None, mention_cycle=None)
    # S1 的决策提及带 decision_id；S2 没有。
    item = slice_decisions.create(
        conn, task_id="T1", workflow_id="W1", execution_no=1, slice_id="S1",
        cycle_key="A", loop_item_id=None, run_id="R1", questions=[], actor="dev")
    conn.execute(
        "INSERT INTO activities (task_id,role_slug,run_id,kind,payload_json,"
        " slice_key,step_id,created_at) VALUES "
        "('T1','dev','R1','mention',?, 'A','S1',?)",
        ('{"target": "human", "message": "请决策", "decision_id": "%s"}'
         % item["id"], _old(1800)))
    conn.commit()

    sched._nudge_stalled(conn)

    assert ("R1", "resume") not in orch.pumped   # pending 决策阻塞该 slice
    assert ("R2", "resume") in orch.pumped        # 兄弟 slice 继续

    # 决策被取消（如 slice rework）后，决策提及不再作为旧等待阻塞。
    slice_decisions.cancel_for_slice(conn, "W1", "S1")
    conn.commit()
    sched._nudge_stalled(conn)
    assert ("R1", "resume") in orch.pumped
