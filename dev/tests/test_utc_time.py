"""UTC 时间助手：naive（legacy）与 aware 输入统一按 UTC 处理（T29/#86）。

调度、收件箱等待时长、备份命名都走 ``anvil.util`` 的同一套 UTC 助手：
- legacy naive 值不能抛 ``TypeError``；
- naive 值必须按 UTC 解释，产生真实等待时长，而不是被吞成 0。
"""
from __future__ import annotations

from tests.inbox_support import collect_inbox

from datetime import datetime, timedelta, timezone

import pytest

from anvil.db import connect
from anvil.services import inbox
from anvil.services import workflow as wf_service
from anvil.util import now_iso, now_utc, parse_utc, seconds_since


def test_parse_utc_treats_naive_as_utc():
    parsed = parse_utc("2020-01-01T00:00:00")
    assert parsed == datetime(2020, 1, 1, tzinfo=timezone.utc)
    assert parsed.tzinfo is not None


def test_parse_utc_converts_aware_to_utc():
    parsed = parse_utc("2020-01-01T08:00:00+08:00")
    assert parsed == datetime(2020, 1, 1, tzinfo=timezone.utc)


def test_parse_utc_accepts_z_suffix():
    assert parse_utc("2020-01-01T00:00:00Z") == datetime(
        2020, 1, 1, tzinfo=timezone.utc)


def test_parse_utc_returns_none_for_invalid_or_empty():
    assert parse_utc(None) is None
    assert parse_utc("") is None
    assert parse_utc("not-a-date") is None


def test_seconds_since_naive_does_not_raise_and_counts():
    now = datetime(2020, 1, 1, 0, 10, tzinfo=timezone.utc)
    assert seconds_since("2020-01-01T00:00:00", now=now) == 600.0


def test_seconds_since_aware_matches_naive():
    now = datetime(2020, 1, 1, 0, 10, tzinfo=timezone.utc)
    naive = seconds_since("2020-01-01T00:00:00", now=now)
    aware = seconds_since("2020-01-01T08:00:00+08:00", now=now)
    assert naive == aware == 600.0


def test_seconds_since_invalid_returns_none():
    assert seconds_since("bad", now=now_utc()) is None
    assert seconds_since(None) is None


def _seed_task(conn) -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','t','todo',?,?)", (now, now))
    from anvil.services import roles as roles_service
    for slug in ("qa", "lead"):
        roles_service.create(conn, slug=slug, display_name=slug, definition={})
    conn.commit()


def _naive_minutes_ago(minutes: int) -> str:
    moment = now_utc() - timedelta(minutes=minutes)
    return moment.replace(tzinfo=None).isoformat()


def test_inbox_gate_waiting_seconds_handles_naive_timestamp(tmp_path):
    """legacy naive created_at 不能抛错，也不能被静默算成 0 等待。"""
    conn = connect(str(tmp_path / "gate.db"))
    _seed_task(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "设计评审", "role": "dev", "gate": True,
         "reviewer": "qa", "acceptance": ["覆盖接口契约"]}]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})
    wf_service.submit_step(conn, wf["id"], "S1", "dev", "设计完成")
    conn.execute("UPDATE gate_packets SET created_at=?", (_naive_minutes_ago(5),))
    conn.commit()

    gates = [i for i in collect_inbox(conn)["items"] if i["kind"] == "gate"]
    assert len(gates) == 1
    assert gates[0]["meta"]["waiting_seconds"] >= 300


def test_inbox_decision_waiting_seconds_handles_naive_timestamp(tmp_path):
    conn = connect(str(tmp_path / "decision.db"))
    _seed_task(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "D1", "title": "发布验收", "role": "lead", "kind": "decision",
         "depends_on": ["S1"], "on_reject": ["S1"]}]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})
    wf_service.submit_step(conn, wf["id"], "S1", "dev", "完成")
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r2"})
    wf_service.escalate_step(conn, wf["id"], "D1", "lead", "需人工确认")
    conn.execute("UPDATE gate_packets SET created_at=?", (_naive_minutes_ago(7),))
    conn.commit()

    decisions = [i for i in collect_inbox(conn)["items"] if i["kind"] == "decision"]
    assert len(decisions) == 1
    assert decisions[0]["meta"]["waiting_seconds"] >= 420


# ---------------------------------------------------------------------------
# 调度器：挂起步骤的 nudge 等待时长对 legacy naive 值也要正确
# ---------------------------------------------------------------------------
_OLD = "2020-01-01T00:00:00+00:00"


class _Orch:
    def __init__(self) -> None:
        self.pumped: list[tuple] = []

    def pump(self, db_path, run_id, event, payload=None):
        self.pumped.append((run_id, event, payload or {}))

    def resume_review(self, db_path, run_id, approve):
        return False


def _seed_suspended(env, task_id: str, *, last_nudge_at: str | None) -> None:
    from anvil.db import open_conn

    conn = open_conn(env["db_path"])
    conn.execute(
        "INSERT INTO tasks (id, title, status, scope_paths_json, acceptance_json, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
        (task_id, "t", "in_progress", "[]", "[]", _OLD, _OLD))
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, created_at, updated_at) "
        "VALUES ('W-W',?,'{}','running',?,?)", (task_id, _OLD, _OLD))
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, status, "
        "run_id, started_at, updated_at, last_nudge_at) "
        "VALUES ('W-W','S1','x','dev','running','R-W',?,?,?)",
        (_OLD, _OLD, last_nudge_at))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at, timeout_seconds) "
        "VALUES ('R-W','dev',?,'suspended',?,3600)", (task_id, _OLD))
    conn.execute(
        "INSERT INTO activities (task_id, role_slug, run_id, kind, payload_json, created_at) "
        "VALUES (?,'dev','R-W','run','{\"status\":\"suspended\"}',?)", (task_id, _OLD))
    conn.commit()
    conn.close()


def _scheduler_env(tmp_path, monkeypatch):
    from anvil import config
    from anvil.services import reminders
    from tests.graph.conftest import make_env

    env = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(reminders, "fire_due_reminders", lambda conn: 0)
    monkeypatch.setattr(config, "STEP_NUDGE_SECONDS", 60)
    return env


def test_scheduler_recent_naive_last_nudge_does_not_renudge(tmp_path, monkeypatch):
    """naive last_nudge_at 刚发生 → 视为刚 nudge 过，不应再次唤醒。"""
    pytest.importorskip("anvil.graph")
    from anvil.scheduler import Scheduler

    env = _scheduler_env(tmp_path, monkeypatch)
    naive_now = now_utc().replace(tzinfo=None).isoformat()
    _seed_suspended(env, "T-NAIVE-RECENT", last_nudge_at=naive_now)

    orch = _Orch()
    Scheduler(env["db_path"], orch).tick_once()
    assert ("R-W", "resume", {}) not in orch.pumped


def test_scheduler_old_naive_last_nudge_still_nudges(tmp_path, monkeypatch):
    """naive 的旧 last_nudge_at 按 UTC 解析，超阈值后照常唤醒。"""
    pytest.importorskip("anvil.graph")
    from anvil.scheduler import Scheduler

    env = _scheduler_env(tmp_path, monkeypatch)
    naive_old = (now_utc() - timedelta(hours=2)).replace(tzinfo=None).isoformat()
    _seed_suspended(env, "T-NAIVE-OLD", last_nudge_at=naive_old)

    orch = _Orch()
    Scheduler(env["db_path"], orch).tick_once()
    assert ("R-W", "resume", {}) in orch.pumped


# ---------------------------------------------------------------------------
# 备份命名：日期取自同一个 UTC 时钟
# ---------------------------------------------------------------------------
def test_daily_backup_name_uses_utc_date(tmp_path, monkeypatch):
    from anvil import config
    from anvil import scheduler as scheduler_mod
    from anvil.scheduler import Scheduler

    db_path = tmp_path / "anvil.db"
    connect(str(db_path)).close()
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "BACKUP_ENABLED", True)
    monkeypatch.setattr(config, "BACKUP_KEEP_DAYS", 100000)  # 防止清理删掉刚建的备份
    fixed = datetime(2030, 1, 2, 23, 30, tzinfo=timezone.utc)
    monkeypatch.setattr(scheduler_mod, "now_utc", lambda: fixed)

    Scheduler(str(db_path), object())._backup_daily()

    assert (tmp_path / "backups" / "anvil-20300102.db").exists()


# ---------------------------------------------------------------------------
# 提醒唤醒记录保留期：cutoff 与 created_at 使用同一 UTC 规范格式
# ---------------------------------------------------------------------------
_FIXED_UTC = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
_SEVEN_DAYS = timedelta(days=7)


def _seed_wake(conn, run_id: str, created_at: str) -> None:
    conn.execute(
        "INSERT INTO reminder_wakes (run_id, role_slug, was_alive, created_at) "
        "VALUES (?,?,?,?)",
        (run_id, "dev", 0, created_at),
    )
    conn.commit()


def _wake_ids(conn) -> set[str]:
    return {r["run_id"] for r in conn.execute("SELECT run_id FROM reminder_wakes")}


@pytest.mark.parametrize(
    "offset",
    [timedelta(hours=8), timedelta(hours=-8)],
    ids=["utc+8", "utc-8"],
)
def test_reminder_wake_retention_uses_utc_cutoff(tmp_path, offset):
    """同一时刻在 UTC+8 / UTC-8 下截断结果一致：7 天整保留，早 1 小时删除。

    写入走 now_iso()（UTC ``+00:00``）；若 cutoff 用本地偏移字符串比较，
    正时区会按字符串日期提前一天删掉 7 天整的记录，负时区则会多留 8 小时。
    """
    from anvil.services import reminders as reminders_service

    conn = connect(str(tmp_path / "wake.db"))
    _seed_wake(conn, "boundary-7d", (_FIXED_UTC - _SEVEN_DAYS).isoformat())
    _seed_wake(conn, "newer", (
        _FIXED_UTC - _SEVEN_DAYS + timedelta(seconds=1)).isoformat())
    _seed_wake(conn, "older-by-1h", (
        _FIXED_UTC - _SEVEN_DAYS - timedelta(hours=1)).isoformat())

    reminders_service.fire_due_reminders(
        conn, now=_FIXED_UTC.astimezone(timezone(offset)))

    assert _wake_ids(conn) == {"boundary-7d", "newer"}


def test_reminder_wake_retention_ignores_local_offset_of_now(tmp_path):
    """同一即时时刻用不同本地偏移传入，保留结果必须相同。"""
    from anvil.services import reminders as reminders_service

    def remaining(tz: timezone) -> set[str]:
        conn = connect(str(tmp_path / f"wake-{tz.utcoffset(None)}.db"))
        _seed_wake(conn, "boundary-7d", (_FIXED_UTC - _SEVEN_DAYS).isoformat())
        _seed_wake(conn, "older-by-1h", (
            _FIXED_UTC - _SEVEN_DAYS - timedelta(hours=1)).isoformat())
        reminders_service.fire_due_reminders(conn, now=_FIXED_UTC.astimezone(tz))
        return _wake_ids(conn)

    assert remaining(timezone(timedelta(hours=8))) == remaining(
        timezone(timedelta(hours=-8))) == {"boundary-7d"}
