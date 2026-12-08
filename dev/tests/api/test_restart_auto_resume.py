"""Ticket #22：后端重启后的第一个调度 tick 自动恢复，且受恢复上限约束。

测试只走 scheduler 接缝（Scheduler + Orchestrator 假实现 + 临时 DB）和 run 详情 API，
断言外部可观察行为：哪些 run 被 resume、recovery_count、suspend_kind、系统通知。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from tests.conftest import API, auth_headers

pytestmark = pytest.mark.usefixtures("client")


class _RecordingOrch:
    """记录 pump 事件，不真正推进图状态（scheduler 接缝）。"""

    def __init__(self) -> None:
        self.pumped: list[tuple[str, str]] = []

    def pump(self, db_path, run_id, event, payload) -> None:
        self.pumped.append((run_id, event))


class _FlakyOrch(_RecordingOrch):
    """前 ``fail_times`` 次投递抛错，模拟瞬时 pump 失败。"""

    def __init__(self, fail_times: int = 1) -> None:
        super().__init__()
        self.remaining_failures = fail_times

    def pump(self, db_path, run_id, event, payload) -> None:
        if self.remaining_failures > 0:
            self.remaining_failures -= 1
            raise RuntimeError("transient pump failure")
        super().pump(db_path, run_id, event, payload)


def _iso_ago(seconds: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()


def _seed_task(conn, tid: str = "T1", status: str = "in_progress") -> None:
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "INSERT INTO tasks (id, title, status, scope_paths_json, acceptance_json, "
        "created_at, updated_at) VALUES (?,?,?,'[]','[]',?,?)",
        (tid, "t", status, now, now),
    )


def _seed_step_run(conn, role: str = "dev", *, task_id: str | None = "T1",
                   run_id: str = "R-STEP", step_id: str = "S1",
                   started_seconds_ago: int = 0, recovery_count: int = 0,
                   suspend_kind: str = "system_restart") -> str:
    """建 workflow + running step + suspended/system_restart run（权威绑定）。"""
    from anvil.services import runs as runs_service
    from anvil.services import workflow as workflow_service

    if task_id and conn.execute(
            "SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone() is None:
        _seed_task(conn, task_id)
    wf = workflow_service.create_workflow(
        conn, task_id, {"steps": [{"id": step_id, "title": "x", "role": role}]},
        enforce_role_coverage=False)
    run = runs_service.create_run(
        conn, role, task_id, step_id=step_id, workflow_id=wf["id"])
    started = _iso_ago(started_seconds_ago)
    conn.execute(
        "UPDATE runs SET status='suspended', suspend_kind=?, started_at=?, "
        "recovery_count=? WHERE id=?",
        (suspend_kind, started, recovery_count, run["id"]))
    conn.execute(
        "UPDATE workflow_steps SET status='running', run_id=?, started_at=? "
        "WHERE workflow_id=? AND step_id=?",
        (run["id"], started, wf["id"], step_id))
    conn.commit()
    return run["id"]


def _seed_plain_run(conn, role: str = "dev", *, task_id: str | None = None,
                    started_seconds_ago: int = 0, recovery_count: int = 0,
                    suspend_kind: str | None = "system_restart",
                    origin: str | None = None) -> str:
    from anvil.services import runs as runs_service

    run = runs_service.create_run(conn, role, task_id, origin=origin)
    started = _iso_ago(started_seconds_ago)
    conn.execute(
        "UPDATE runs SET status='suspended', suspend_kind=?, started_at=?, "
        "recovery_count=? WHERE id=?",
        (suspend_kind, started, recovery_count, run["id"]))
    conn.commit()
    return run["id"]


def _run_row(conn, run_id: str):
    return conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()


def test_first_tick_resumes_system_restart_step_and_plain_runs(app):
    """启动后一个 tick 内恢复步骤/非步骤 run，不必等 STEP_NUDGE_SECONDS。"""
    from anvil.db import open_conn
    from anvil.scheduler import Scheduler

    conn = open_conn(app.state.db_path)
    try:
        step_run = _seed_step_run(conn, role="dev", started_seconds_ago=0)
        plain_run = _seed_plain_run(
            conn, role="reply-role", task_id="T1", started_seconds_ago=0)
        # 非 system_restart 的普通挂起不属于本次启动恢复。
        idle_run = _seed_plain_run(
            conn, role="idle-role", task_id="T1", suspend_kind=None)
    finally:
        conn.close()

    orch = _RecordingOrch()
    Scheduler(app.state.db_path, orch).tick_once()

    assert (step_run, "resume") in orch.pumped
    assert (plain_run, "resume") in orch.pumped
    assert (idle_run, "resume") not in orch.pumped

    conn = open_conn(app.state.db_path)
    try:
        assert _run_row(conn, step_run)["recovery_count"] == 1
        assert _run_row(conn, plain_run)["recovery_count"] == 1
        assert _run_row(conn, idle_run)["recovery_count"] == 0
    finally:
        conn.close()


def test_first_tick_skips_waiting_human_run(app):
    """仍在等待 human 的 run 不得被自动恢复，也不消耗恢复预算。"""
    from anvil.db import open_conn
    from anvil.scheduler import Scheduler
    from anvil.services import tasks as tasks_service

    conn = open_conn(app.state.db_path)
    try:
        run_id = _seed_step_run(conn)
        tasks_service.mention(conn, "T1", "dev", "human", "请确认口径",
                              reply_required=True)
        conn.commit()
    finally:
        conn.close()

    orch = _RecordingOrch()
    Scheduler(app.state.db_path, orch).tick_once()

    assert (run_id, "resume") not in orch.pumped
    conn = open_conn(app.state.db_path)
    try:
        assert _run_row(conn, run_id)["recovery_count"] == 0
    finally:
        conn.close()


def test_first_tick_skips_run_when_role_is_busy(app):
    """角色已有活跃 run（正在执行）→ 该挂起 run 本次不恢复。"""
    from anvil.db import open_conn
    from anvil.scheduler import Scheduler
    from anvil.services import runs as runs_service

    conn = open_conn(app.state.db_path)
    try:
        suspended = _seed_plain_run(conn, started_seconds_ago=0)
        _seed_task(conn, "T-BUSY")
        busy = runs_service.create_run(conn, "dev", "T-BUSY")
        conn.execute("UPDATE runs SET status='running' WHERE id=?", (busy["id"],))
        conn.commit()
    finally:
        conn.close()

    orch = _RecordingOrch()
    Scheduler(app.state.db_path, orch).tick_once()

    assert (suspended, "resume") not in orch.pumped
    conn = open_conn(app.state.db_path)
    try:
        assert _run_row(conn, suspended)["recovery_count"] == 0
    finally:
        conn.close()


async def test_restart_recovery_cap_turns_environment_and_notifies(client, app):
    """连续重启超过上限 → environment + 系统通知，不标 failed，也不无限重启。"""
    from anvil.db import open_conn
    from anvil.scheduler import Scheduler

    conn = open_conn(app.state.db_path)
    try:
        # started_at 很久以前：若没有上限/去重，看门狗会继续反复 resume。
        run_id = _seed_step_run(conn, started_seconds_ago=3600, recovery_count=3)
    finally:
        conn.close()

    orch = _RecordingOrch()
    sched = Scheduler(app.state.db_path, orch)
    sched.tick_once()

    assert (run_id, "resume") not in orch.pumped
    conn = open_conn(app.state.db_path)
    try:
        row = _run_row(conn, run_id)
        assert row["status"] == "suspended"
        assert row["suspend_kind"] == "environment"
        assert row["failure_class"] is None
        assert row["ended_at"] is None
        assert row["recovery_count"] == 3
        comment = conn.execute(
            "SELECT payload_json FROM activities WHERE task_id='T1' "
            "AND role_slug='system' AND kind='comment' "
            "ORDER BY created_at DESC LIMIT 1").fetchone()
        assert comment is not None
        assert "system_restart_max_attempts" in comment["payload_json"]
    finally:
        conn.close()

    # run 详情 API 暴露 environment。
    resp = await client.get(f"{API}/runs/{run_id}", headers=auth_headers())
    assert resp.status_code == 200, resp.text
    assert resp.json()["suspend_kind"] == "environment"

    # 第二个 tick 不再次 resume（无无限重启循环）。
    before = list(orch.pumped)
    sched.tick_once()
    assert orch.pumped == before
    conn = open_conn(app.state.db_path)
    try:
        assert _run_row(conn, run_id)["recovery_count"] == 3
        notifications = conn.execute(
            "SELECT COUNT(*) AS n FROM activities WHERE task_id='T1' "
            "AND role_slug='system' AND kind='comment' "
            "AND payload_json LIKE '%system_restart_max_attempts%'").fetchone()["n"]
        assert notifications == 1
    finally:
        conn.close()


def test_busy_skipped_non_step_run_recovers_on_later_tick(app):
    """角色忙被跳过的非步骤 run（mention）在后续 tick 仍会被恢复。

    回归：恢复曾是「进程内一次性」的，第一个 tick 空跑后后续 tick 不再尝试。
    """
    from anvil.db import open_conn
    from anvil.scheduler import Scheduler
    from anvil.services import runs as runs_service

    conn = open_conn(app.state.db_path)
    try:
        suspended = _seed_plain_run(
            conn, role="dev", task_id="T1", started_seconds_ago=0,
            origin="mention")
        _seed_task(conn, "T-BUSY")
        busy = runs_service.create_run(conn, "dev", "T-BUSY")
        conn.execute("UPDATE runs SET status='running' WHERE id=?", (busy["id"],))
        conn.commit()
    finally:
        conn.close()

    orch = _RecordingOrch()
    sched = Scheduler(app.state.db_path, orch)
    sched.tick_once()  # 角色忙 → 本 tick 跳过

    conn = open_conn(app.state.db_path)
    try:
        assert _run_row(conn, suspended)["recovery_count"] == 0
        conn.execute("UPDATE runs SET status='completed' WHERE id=?", (busy["id"],))
        conn.commit()
    finally:
        conn.close()
    assert (suspended, "resume") not in orch.pumped

    sched.tick_once()  # 后续 tick：角色空闲 → 恢复被跳过的 run

    assert (suspended, "resume") in orch.pumped
    conn = open_conn(app.state.db_path)
    try:
        assert _run_row(conn, suspended)["recovery_count"] == 1
    finally:
        conn.close()


def test_non_step_planner_mention_reply_runs_recover(app):
    """planner / mention / reply 等非步骤 run 同样纳入重启恢复。"""
    from anvil.db import open_conn
    from anvil.scheduler import Scheduler

    conn = open_conn(app.state.db_path)
    try:
        runs = {
            origin: _seed_plain_run(
                conn, role=f"{origin}-role", task_id="T1",
                started_seconds_ago=0, origin=origin)
            for origin in ("planner", "mention", "reply")
        }
    finally:
        conn.close()

    orch = _RecordingOrch()
    Scheduler(app.state.db_path, orch).tick_once()

    for run_id in runs.values():
        assert (run_id, "resume") in orch.pumped
    conn = open_conn(app.state.db_path)
    try:
        for run_id in runs.values():
            assert _run_row(conn, run_id)["recovery_count"] == 1
    finally:
        conn.close()


def test_backoff_skipped_run_retried_on_later_tick(app):
    """退避未到的 run 本 tick 跳过，退避期满后的 tick 会再次尝试。"""
    from anvil.db import open_conn
    from anvil.scheduler import Scheduler
    from anvil.util import now_iso

    conn = open_conn(app.state.db_path)
    try:
        # recovery_count=1 → 本次是第 2 次恢复，受指数退避约束。
        run_id = _seed_plain_run(
            conn, role="dev", task_id="T1", started_seconds_ago=0,
            recovery_count=1)
    finally:
        conn.close()

    orch = _RecordingOrch()
    sched = Scheduler(app.state.db_path, orch)
    sched.tick_once()

    assert (run_id, "resume") not in orch.pumped
    conn = open_conn(app.state.db_path)
    try:
        assert _run_row(conn, run_id)["recovery_count"] == 1
        # 推进时钟：把上次尝试时间改到退避窗口之外。
        conn.execute("UPDATE runs SET started_at='2020-01-01T00:00:00+00:00' "
                     "WHERE id=?", (run_id,))
        conn.commit()
    finally:
        conn.close()

    sched.tick_once()

    assert (run_id, "resume") in orch.pumped
    conn = open_conn(app.state.db_path)
    try:
        assert _run_row(conn, run_id)["recovery_count"] == 2
        assert _run_row(conn, run_id)["suspend_kind"] == "system_restart"
    finally:
        conn.close()


def test_transient_pump_failure_counts_attempt_and_retries(app):
    """pump 失败计入恢复预算与退避；退避期满后后续 tick 继续尝试（#review-B8）。"""
    from anvil.db import open_conn
    from anvil.scheduler import Scheduler

    conn = open_conn(app.state.db_path)
    try:
        run_id = _seed_plain_run(
            conn, role="dev", task_id="T1", started_seconds_ago=0)
    finally:
        conn.close()

    orch = _FlakyOrch(fail_times=1)
    sched = Scheduler(app.state.db_path, orch)
    sched.tick_once()  # pump 抛错 → 失败尝试计入 recovery_count

    conn = open_conn(app.state.db_path)
    try:
        row = _run_row(conn, run_id)
        assert row["recovery_count"] == 1
        assert row["status"] == "suspended"
        assert row["ended_at"] is not None
        # 退避未到：本 tick 不重试（不是每 5 秒无限重试）。
        conn.execute("UPDATE runs SET ended_at=? WHERE id=?",
                     (_iso_ago(0), run_id))
        conn.commit()
    finally:
        conn.close()
    assert (run_id, "resume") not in orch.pumped

    sched.tick_once()  # 退避未到 → 跳过
    assert (run_id, "resume") not in orch.pumped

    conn = open_conn(app.state.db_path)
    try:
        # 把上次失败时间推到退避窗口之外，下一次 tick 重试并成功。
        conn.execute("UPDATE runs SET ended_at='2020-01-01T00:00:00+00:00' "
                     "WHERE id=?", (run_id,))
        conn.commit()
    finally:
        conn.close()

    sched.tick_once()
    assert (run_id, "resume") in orch.pumped
    conn = open_conn(app.state.db_path)
    try:
        assert _run_row(conn, run_id)["recovery_count"] == 2
    finally:
        conn.close()


def test_persistent_pump_failure_exhausts_to_environment(app):
    """持久 pump 失败按退避计数并最终转 environment，不再每 tick 重试（#review-B8）。"""
    from anvil.db import open_conn
    from anvil.scheduler import Scheduler

    class _AlwaysFailOrch(_RecordingOrch):
        def pump(self, db_path, run_id, event, payload) -> None:
            super().pump(db_path, run_id, event, payload)
            raise RuntimeError("persistent pump failure")

    conn = open_conn(app.state.db_path)
    try:
        run_id = _seed_plain_run(
            conn, role="dev", task_id="T1", started_seconds_ago=0)
    finally:
        conn.close()

    orch = _AlwaysFailOrch()
    sched = Scheduler(app.state.db_path, orch)
    # 测试内跳过真实退避等待（退避本身由上面的 transient 用例覆盖）。
    sched._run_recovery_backoff = lambda attempt: 0.0
    attempts = 0
    while attempts < 5:
        sched.tick_once()
        attempts += 1
        conn = open_conn(app.state.db_path)
        try:
            row = _run_row(conn, run_id)
        finally:
            conn.close()
        if row["suspend_kind"] == "environment":
            break

    conn = open_conn(app.state.db_path)
    try:
        row = _run_row(conn, run_id)
    finally:
        conn.close()
    assert row["status"] == "suspended"
    assert row["suspend_kind"] == "environment"
    assert row["recovery_exhausted"] == 1
    # 上限 3：失败尝试共 3 次，其中第 3 次直接转 environment。
    assert row["recovery_count"] == 3

    # 转 environment 后本阶段不再选中，不会每 tick 继续 pump。
    before = list(orch.pumped)
    sched.tick_once()
    assert orch.pumped == before


def test_same_role_recovers_one_run_per_tick(app):
    """每 tick 同角色只恢复一个；另一个留到后续 tick。"""
    from anvil.db import open_conn
    from anvil.scheduler import Scheduler

    conn = open_conn(app.state.db_path)
    try:
        first = _seed_plain_run(conn, role="dev", task_id="T1",
                                started_seconds_ago=10)
        second = _seed_plain_run(conn, role="dev", task_id="T1",
                                 started_seconds_ago=0)
    finally:
        conn.close()

    orch = _RecordingOrch()
    sched = Scheduler(app.state.db_path, orch)
    sched.tick_once()

    tick1 = [rid for rid, event in orch.pumped if event == "resume"]
    assert tick1 == [first]
    conn = open_conn(app.state.db_path)
    try:
        assert _run_row(conn, first)["recovery_count"] == 1
        assert _run_row(conn, second)["recovery_count"] == 0
    finally:
        conn.close()

    sched.tick_once()

    assert (second, "resume") in orch.pumped
    conn = open_conn(app.state.db_path)
    try:
        assert _run_row(conn, second)["recovery_count"] == 1
    finally:
        conn.close()


def test_max_attempts_enforced_across_ticks(app):
    """跨 tick 仍遵守上限 3：第 3 次恢复后，下一次尝试转 environment。"""
    from anvil.db import open_conn
    from anvil.scheduler import Scheduler

    conn = open_conn(app.state.db_path)
    try:
        # 已恢复 2 次；上次尝试很久以前（退避已过）。
        run_id = _seed_plain_run(
            conn, role="dev", task_id="T1", started_seconds_ago=3600,
            recovery_count=2)
    finally:
        conn.close()

    orch = _RecordingOrch()
    sched = Scheduler(app.state.db_path, orch)
    sched.tick_once()  # 第 3 次恢复

    assert (run_id, "resume") in orch.pumped
    conn = open_conn(app.state.db_path)
    try:
        assert _run_row(conn, run_id)["recovery_count"] == 3
        assert _run_row(conn, run_id)["suspend_kind"] == "system_restart"
    finally:
        conn.close()

    # 让第 3 次恢复的退避时间已过，下一次尝试必然超限。
    conn = open_conn(app.state.db_path)
    try:
        conn.execute("UPDATE runs SET started_at='2020-01-01T00:00:00+00:00' "
                     "WHERE id=?", (run_id,))
        conn.commit()
    finally:
        conn.close()
    before = list(orch.pumped)
    sched.tick_once()  # 第 4 次尝试 > 3 → environment

    assert orch.pumped == before
    conn = open_conn(app.state.db_path)
    try:
        row = _run_row(conn, run_id)
        assert row["status"] == "suspended"
        assert row["suspend_kind"] == "environment"
        assert row["recovery_exhausted"] == 1
        assert row["recovery_count"] == 3
        assert row["failure_class"] is None
    finally:
        conn.close()
