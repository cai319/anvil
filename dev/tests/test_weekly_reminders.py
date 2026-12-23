"""每日复盘 reminder：旧角色启动回填、旧周复盘迁移、删除角色清理。

同时覆盖 #365 活动门控：空闲角色跳过当次复盘、有活动照常触发、
用户自定义 prompt 不受门控、开关回滚与 lookback 可配置。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import features
from anvil.services import reminders as reminders_service
from anvil.services import roles as roles_service
from anvil.util import jloads, parse_utc

DEV = "dev"
NOW = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)


def _create_dev(conn):
    roles_service.create(conn, slug=DEV, display_name="Dev",
                         definition={"runtime": {"id": "claude-code"}})


def _make_daily_due(conn, slug: str = DEV, at: datetime = NOW) -> None:
    conn.execute(
        "UPDATE reminders SET next_fire_at=? WHERE role_slug=? AND prompt=?",
        ((at - timedelta(hours=1)).isoformat(), slug,
         roles_service.DAILY_REVIEW_PROMPT))
    conn.commit()


def _daily_runs(conn, slug: str = DEV) -> list:
    return conn.execute(
        "SELECT * FROM runs WHERE role_slug=? AND prompt=?",
        (slug, roles_service.DAILY_REVIEW_PROMPT)).fetchall()


def _runs_total(conn) -> int:
    return conn.execute("SELECT COUNT(*) AS n FROM runs").fetchone()["n"]


def _skip_audits(conn, slug: str = DEV) -> list:
    return conn.execute(
        "SELECT * FROM audit WHERE role_slug=? AND "
        "action='reminder.daily_review_skipped'", (slug,)).fetchall()


def _seed_activity(conn, source: str, at: datetime, slug: str = DEV) -> None:
    stamp = at.isoformat()
    if source == "run":
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, prompt, started_at) "
            "VALUES (?,?,?,?,?,?)",
            ("active-run", slug, "T-1", "completed", None, stamp))
    elif source == "activity":
        conn.execute(
            "INSERT INTO activities (task_id, role_slug, run_id, kind, payload_json, "
            "created_at) VALUES (NULL,?,NULL,'mention','{}',?)", (slug, stamp))
    elif source == "note":
        conn.execute(
            "INSERT INTO notes (id, role_slug, path, content, created_at) "
            "VALUES (?,?,?,?,?)", ("note-1", slug, "notes/a.md", "x", stamp))
    else:  # pragma: no cover - test authoring guard
        raise AssertionError(source)
    conn.commit()


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "agents")
    c = connect(str(tmp_path / "roles.db"))
    yield c
    c.close()


def _daily_count(conn, slug: str) -> int:
    return conn.execute(
        "SELECT COUNT(*) AS n FROM reminders WHERE role_slug=? AND kind='cron' "
        "AND prompt=?", (slug, roles_service.DAILY_REVIEW_PROMPT)).fetchone()["n"]


def test_backfill_daily_reminder_for_existing_roles(conn):
    roles_service.create(conn, slug="dev", display_name="Dev",
                         definition={"runtime": {"id": "claude-code"}})
    # 模拟旧角色：创建时还没有复盘 reminder
    conn.execute("DELETE FROM reminders WHERE role_slug='dev'")
    conn.commit()
    assert _daily_count(conn, "dev") == 0

    assert roles_service.ensure_daily_review_reminders(conn) == 1
    assert _daily_count(conn, "dev") == 1
    row = conn.execute(
        "SELECT cron_expr FROM reminders WHERE role_slug='dev'").fetchone()
    assert row["cron_expr"] == roles_service.DAILY_REVIEW_CRON
    # 幂等
    assert roles_service.ensure_daily_review_reminders(conn) == 0
    assert _daily_count(conn, "dev") == 1


def test_weekly_review_is_migrated_to_daily(conn):
    """旧周复盘（周一 09:00 + 旧文案）应升级为每天 09:00。"""
    roles_service.create(conn, slug="dev", display_name="Dev",
                         definition={"runtime": {"id": "claude-code"}})
    conn.execute(
        "UPDATE reminders SET cron_expr='0 9 * * 1', "
        "prompt=? WHERE role_slug='dev'", (roles_service._WEEKLY_REVIEW,))
    conn.commit()
    assert roles_service.ensure_daily_review_reminders(conn) == 0
    row = conn.execute(
        "SELECT cron_expr, prompt FROM reminders WHERE role_slug='dev'").fetchone()
    assert row["cron_expr"] == roles_service.DAILY_REVIEW_CRON
    assert row["prompt"] == roles_service.DAILY_REVIEW_PROMPT


def test_daily_reminder_dedupes_old_prompt_versions(conn):
    """prompt 文案演进后不能让同一角色出现两条复盘 reminder。"""
    roles_service.create(conn, slug="dev", display_name="Dev",
                         definition={"runtime": {"id": "claude-code"}})
    conn.execute(
        "INSERT INTO reminders (id, role_slug, kind, cron_expr, prompt, status, "
        "next_fire_at, created_at) VALUES (?,?,?,?,?,?,?,?)",
        ("old-daily", "dev", "cron", "0 9 * * *",
         roles_service._WEEKLY_REVIEW_WITH_ROLE, "pending",
         "2026-10-26T09:00:00+08:00", "2026-10-19T00:00:00+00:00"),
    )
    conn.commit()
    assert roles_service.ensure_daily_review_reminders(conn) == 0
    rows = conn.execute(
        "SELECT prompt FROM reminders WHERE role_slug='dev' AND kind='cron'").fetchall()
    assert len(rows) == 1
    assert rows[0]["prompt"] == roles_service.DAILY_REVIEW_PROMPT


def test_backfill_preserves_custom_schedule(conn):
    """用户把复盘改成其它时间后，启动回填不能按默认 cron 再建一条。"""
    roles_service.create(conn, slug="dev", display_name="Dev",
                         definition={"runtime": {"id": "claude-code"}})
    conn.execute(
        "UPDATE reminders SET cron_expr='0 10 * * 2' "
        "WHERE role_slug='dev' AND prompt LIKE '回顾最近%'")
    conn.commit()
    assert roles_service.ensure_daily_review_reminders(conn) == 0
    rows = conn.execute(
        "SELECT cron_expr FROM reminders WHERE role_slug='dev'").fetchall()
    assert len(rows) == 1
    assert rows[0]["cron_expr"] == "0 10 * * 2"


def test_delete_role_removes_its_reminders(conn):
    roles_service.create(conn, slug="dev", display_name="Dev",
                         definition={"runtime": {"id": "claude-code"}})
    assert _daily_count(conn, "dev") == 1
    roles_service.delete(conn, "dev")
    assert _daily_count(conn, "dev") == 0


# ---- #365 每日复盘活动门控 -------------------------------------------------


def test_daily_review_skips_idle_role_and_advances_schedule(conn):
    """lookback 内无 Run/活动/笔记：不建 Run，写跳过审计，推进下次触发。"""
    _create_dev(conn)
    _make_daily_due(conn)

    assert reminders_service.fire_due_reminders(conn, now=NOW) == 0

    assert _daily_runs(conn) == []
    row = conn.execute(
        "SELECT status, next_fire_at FROM reminders WHERE role_slug='dev'").fetchone()
    assert row["status"] == "pending"
    assert parse_utc(row["next_fire_at"]) > NOW
    audits = _skip_audits(conn)
    assert len(audits) == 1
    assert jloads(audits[0]["payload_json"], {})["reason"] == "no_activity"


@pytest.mark.parametrize("source", ["run", "activity", "note"])
def test_daily_review_fires_when_role_has_recent_activity(conn, source):
    """近期 Run、活动或笔记任一存在即照常创建复盘 Run。"""
    _create_dev(conn)
    _seed_activity(conn, source, NOW - timedelta(hours=1))
    _make_daily_due(conn)

    assert reminders_service.fire_due_reminders(conn, now=NOW) == 1

    assert len(_daily_runs(conn)) == 1
    assert _skip_audits(conn) == []


def test_one_shot_consumed_only_once_with_run_audit(conn):
    _create_dev(conn)
    row = reminders_service.create_reminder(
        conn, role_slug="dev", kind="at", fire_at=NOW.isoformat(), prompt="检查")
    assert reminders_service.fire_due_reminders(conn, now=NOW) == 1
    assert reminders_service.get_reminder(conn, row["id"]) is None
    record = conn.execute("SELECT payload_json FROM audit WHERE action='reminder'").fetchone()
    payload = jloads(record["payload_json"], {})
    assert payload["removed"] and payload["reminder_id"] == row["id"]
    assert conn.execute("SELECT 1 FROM runs WHERE id=?", (payload["run_id"],)).fetchone()
    assert reminders_service.fire_due_reminders(conn, now=NOW) == 0


@pytest.mark.parametrize("manual", [True, False])
def test_failed_reminder_audit_keeps_plan_and_rolls_back_run(conn, manual, monkeypatch):
    _create_dev(conn)
    row = reminders_service.create_reminder(
        conn, role_slug="dev", kind="at", fire_at=NOW.isoformat(), prompt="检查")
    before = _runs_total(conn)
    original = reminders_service.ledger.emit_audit

    def fail_audit(db, **kwargs):
        if kwargs["action"] == "reminder":
            raise RuntimeError("audit unavailable")
        return original(db, **kwargs)

    monkeypatch.setattr(reminders_service.ledger, "emit_audit", fail_audit)
    with pytest.raises(RuntimeError, match="audit unavailable"):
        if manual:
            reminders_service.create_reminder_run(conn, DEV, row["prompt"], reminder=row)
        else:
            reminders_service.fire_due_reminders(conn, now=NOW)
    assert reminders_service.get_reminder(conn, row["id"]) == row
    assert _runs_total(conn) == before
    assert conn.execute("SELECT count(*) FROM reminder_wakes").fetchone()[0] == 0


def test_stale_manual_trigger_cannot_consume_the_same_plan_twice(conn):
    from anvil.util import ConflictError

    _create_dev(conn)
    row = reminders_service.create_reminder(
        conn, role_slug="dev", kind="at", fire_at=NOW.isoformat(), prompt="检查")
    assert reminders_service.fire_due_reminders(conn, now=NOW) == 1
    before = _runs_total(conn)
    with pytest.raises(ConflictError, match="已触发"):
        reminders_service.create_reminder_run(conn, DEV, row["prompt"], reminder=row)
    assert _runs_total(conn) == before


def test_retire_history_only_once(conn):
    _create_dev(conn)
    row = reminders_service.create_reminder(
        conn, role_slug="dev", kind="when", when_condition="T-9", prompt="检查")
    reminders_service.update_reminder(conn, row["id"], status="fired")
    for _ in range(2):
        reminders_service.retire_fired_reminders(conn)
    assert reminders_service.get_reminder(conn, row["id"]) is None
    assert _daily_count(conn, "dev") == 1
    assert conn.execute("SELECT count(*) FROM audit WHERE action='reminder.retired'").fetchone()[0] == 1


def test_reminder_run_uses_fresh_aux_slot(conn):
    """#364: reminder/daily-review runs get their own aux:<run_id> slot."""
    _create_dev(conn)
    _seed_activity(conn, "activity", NOW - timedelta(hours=1))
    _make_daily_due(conn)

    assert reminders_service.fire_due_reminders(conn, now=NOW) == 1

    run = conn.execute(
        "SELECT * FROM runs WHERE role_slug='dev' AND prompt=?",
        (roles_service.DAILY_REVIEW_PROMPT,)).fetchone()
    assert run is not None
    assert run["completion_policy"] == "turn"
    assert run["stage"] == f"aux:{run['id']}"
    audit = conn.execute(
        "SELECT payload_json FROM audit WHERE action='context.aux_slot_allocated'"
        " AND role_slug='dev'").fetchone()
    assert audit is not None
    assert jloads(audit["payload_json"], {})["run_id"] == run["id"]


def test_prior_daily_review_run_does_not_count_as_activity(conn):
    """上一次自动复盘自身的 Run 不算活动，否则门控每天都会误触发。"""
    _create_dev(conn)
    _seed_activity(conn, "run", NOW - timedelta(hours=1))
    conn.execute("UPDATE runs SET prompt=? WHERE id='active-run'",
                 (roles_service.DAILY_REVIEW_PROMPT,))
    conn.commit()
    _seed_activity(conn, "activity", NOW - timedelta(minutes=55))
    conn.execute("UPDATE activities SET run_id='active-run' WHERE role_slug='dev'")
    conn.commit()
    before = _runs_total(conn)
    _make_daily_due(conn)

    assert reminders_service.fire_due_reminders(conn, now=NOW) == 0

    assert _runs_total(conn) == before
    assert len(_skip_audits(conn)) == 1


@pytest.mark.parametrize("prompt", ["回顾本周完成的任务与 notes，整理发布报告", "回顾最近一次验收"])
def test_review_backfill_preserves_custom_schedules(conn, prompt):
    _create_dev(conn)
    reminders_service.create_reminder(
        conn, role_slug="dev", kind="cron", cron_expr="0 8 * * 1", prompt=prompt)
    roles_service.ensure_daily_review_reminders(conn)
    assert conn.execute(
        "SELECT 1 FROM reminders WHERE role_slug='dev' AND prompt=? AND cron_expr='0 8 * * 1'",
        (prompt,)).fetchone()


def test_custom_prompt_reminder_is_not_gated(conn):
    """用户自定义 prompt 的 reminder 不受活动门控。"""
    _create_dev(conn)
    conn.execute("DELETE FROM reminders WHERE role_slug='dev'")
    conn.commit()
    reminders_service.create_reminder(
        conn, role_slug="dev", kind="cron", cron_expr="0 9 * * *",
        prompt="自定义复盘：整理本周笔记")
    conn.execute(
        "UPDATE reminders SET next_fire_at=? WHERE role_slug='dev'",
        ((NOW - timedelta(hours=1)).isoformat(),))
    conn.commit()

    assert reminders_service.fire_due_reminders(conn, now=NOW) == 1

    row = conn.execute(
        "SELECT prompt FROM runs WHERE role_slug='dev'").fetchone()
    assert row["prompt"] == "自定义复盘：整理本周笔记"
    assert _skip_audits(conn) == []


def test_activity_gate_off_restores_fixed_daily_review(conn, monkeypatch):
    """关闭门控后恢复每天固定触发，空闲角色也创建 Run。"""
    monkeypatch.setattr(config, "DAILY_REVIEW_ACTIVITY_GATE", False)
    _create_dev(conn)
    _make_daily_due(conn)

    assert reminders_service.fire_due_reminders(conn, now=NOW) == 1
    assert len(_daily_runs(conn)) == 1


def test_daily_review_disabled_creates_no_reminder(conn, monkeypatch):
    """整体开关关闭后，新角色不再自动创建复盘 reminder。"""
    monkeypatch.setattr(config, "DAILY_REVIEW_ENABLED", False)
    _create_dev(conn)

    assert _daily_count(conn, "dev") == 0
    assert roles_service.ensure_daily_review_reminders(conn) == 0


def test_daily_review_disabled_skips_firing(conn, monkeypatch):
    """整体开关关闭后，已存在的自动复盘 reminder 只推进时间、不建 Run。"""
    _create_dev(conn)
    _make_daily_due(conn)
    monkeypatch.setattr(config, "DAILY_REVIEW_ENABLED", False)

    assert reminders_service.fire_due_reminders(conn, now=NOW) == 0

    assert _daily_runs(conn) == []
    audits = _skip_audits(conn)
    assert len(audits) == 1
    assert jloads(audits[0]["payload_json"], {})["reason"] == "disabled"
    row = conn.execute(
        "SELECT next_fire_at FROM reminders WHERE role_slug='dev'").fetchone()
    assert parse_utc(row["next_fire_at"]) > NOW


@pytest.mark.parametrize("lookback_hours,expected", [(24, 1), (1, 0)])
def test_activity_lookback_is_configurable(conn, monkeypatch, lookback_hours, expected):
    """lookback 可配置：2 小时前的活动在 24h 窗口内触发，在 1h 窗口外跳过。"""
    monkeypatch.setattr(
        config, "DAILY_REVIEW_ACTIVITY_LOOKBACK_HOURS", lookback_hours)
    _create_dev(conn)
    _seed_activity(conn, "run", NOW - timedelta(hours=2))
    _make_daily_due(conn)

    assert reminders_service.fire_due_reminders(conn, now=NOW) == expected


def test_daily_review_gate_flags_default_on(conn):
    flags = {flag["key"]: flag for flag in features.list_flags(conn)}
    assert flags["daily_review_activity_gate"]["default"] is True
    assert flags["daily_review_activity_gate"]["value"] is True
    assert flags["daily_review"]["default"] is True
    assert flags["daily_review"]["value"] is True


def test_due_reminder_defers_when_runtime_capacity_is_reserved(
        conn, monkeypatch):
    """Step-less reminders share the admission gate and leave step capacity."""
    from anvil.services import governance
    from anvil.util import now_iso

    monkeypatch.setattr(config, "STEP_LESS_RESERVE_RUNTIME", 1)
    _create_dev(conn)
    governance.set_setting(conn, "max_parallel_runtime", 2)
    _seed_activity(conn, "activity", NOW - timedelta(hours=1))
    _make_daily_due(conn)
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
        "VALUES ('R-ACTIVE','dev',NULL,'running',?)", (now_iso(),))
    conn.commit()

    # One active run saturates the step-less share (cap 2 - 1 reserved slot).
    assert reminders_service.fire_due_reminders(conn, now=NOW) == 0
    assert _daily_runs(conn) == []
    row = conn.execute(
        "SELECT status, next_fire_at FROM reminders WHERE role_slug='dev' "
        "AND prompt=?", (roles_service.DAILY_REVIEW_PROMPT,)).fetchone()
    assert row["status"] == "pending"
    assert parse_utc(row["next_fire_at"]) <= NOW

    # Once the slot frees, the pending reminder fires on the next tick.
    conn.execute(
        "UPDATE runs SET status='completed', ended_at=? WHERE id='R-ACTIVE'",
        (now_iso(),))
    conn.commit()
    assert reminders_service.fire_due_reminders(conn, now=NOW) == 1
    assert len(_daily_runs(conn)) == 1
