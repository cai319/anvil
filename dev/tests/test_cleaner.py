"""P3 Cleaner：MEMORY.md 超限 → 每天最多一次自修剪提醒（零 token 检查）。"""
from __future__ import annotations

import json

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import governance
from anvil.util import now_iso

pytest.importorskip("anvil.graph")


def test_cleaner_creates_one_reminder_per_day(tmp_path, monkeypatch):
    agents = tmp_path / "agents" / "dev"
    agents.mkdir(parents=True)
    (agents / "MEMORY.md").write_text("x" * 20000, encoding="utf-8")
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "agents")
    monkeypatch.setattr(config, "CLEANER_ENABLED", True)
    monkeypatch.setattr(config, "CLEANER_MAX_BYTES", 12000)
    conn = connect(str(tmp_path / "t.db"))
    now = now_iso()
    conn.execute("INSERT INTO roles (slug, display_name, home_path, definition_json, created_at, updated_at) "
                 "VALUES ('dev','Dev',?, '{}', ?, ?)", (str(agents), now, now))
    conn.commit()

    # 一次性计划在同一轮触发并移除。用运行和对应审计验证每日去重。
    for expected in (1, 0):
        assert governance.tick(conn, dispatch=False)["reminders_fired"] == expected
        assert not conn.execute("SELECT 1 FROM reminders WHERE role_slug='dev'").fetchone()
        runs = conn.execute("SELECT id, prompt FROM runs WHERE role_slug='dev'").fetchall()
        assert len(runs) == 1
        assert "MEMORY.md" in runs[0]["prompt"]
        audits = conn.execute(
            "SELECT payload_json FROM events WHERE event_type='audit.reminder'").fetchall()
        assert len(audits) == 1
        payload = json.loads(audits[0]["payload_json"])
        assert payload["run_id"] == runs[0]["id"]
        assert payload["removed"] is True
        assert payload["source"] == "scheduled"
    conn.close()
