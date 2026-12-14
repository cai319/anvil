"""Acceptance baseline (#411): stream reader tolerates non-object message.

#372 fixed two helpers (``_attachment_chars`` and ``SubagentTrackerMixin``).
The #411 audit found the same non-dict assumption still crashed the actual
reader loop in ``runtime_errors.runtime_env_error_from_event`` and
``RuntimeProcessMixin._format_event`` / the assistant branch. These tests pin
the whole ``_reader_loop`` path without spawning a real CLI.
"""
from __future__ import annotations

import json

from anvil import config
from anvil.db import connect


class _FakeProc:
    pid = 1
    stdin = None

    def __init__(self, lines: list[bytes]) -> None:
        self.stdout = iter(lines)
        self.terminated = False

    def poll(self):
        return 0

    def wait(self, timeout=None):
        return 0

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.terminated = True


def _event(payload: dict) -> bytes:
    return json.dumps(payload).encode("utf-8")


def test_runtime_env_error_tolerates_non_dict_message():
    from anvil.services import runtime_errors

    assert runtime_errors.runtime_env_error_from_event(
        {"type": "user", "message": "plain text"}) is None
    assert runtime_errors.runtime_env_error_from_event(
        {"type": "user", "message": {"content": "text"}}) is None


def test_format_event_tolerates_non_dict_message():
    from anvil.services.runtime_process import RuntimeProcessMixin

    assert RuntimeProcessMixin._format_event(
        {"type": "user", "message": "plain text"}) is None
    assert RuntimeProcessMixin._format_event(
        {"type": "assistant", "message": "plain text"}) is None
    assert RuntimeProcessMixin._format_event(
        {"type": "user", "message": {"content": "text"}}) is None


def test_reader_loop_tolerates_non_dict_stream_messages(tmp_path, monkeypatch):
    from anvil.services.daemon import DaemonManager

    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    db_path = str(tmp_path / "reader.db")
    conn = connect(db_path)
    conn.close()
    mgr = DaemonManager(db_path, enabled=False)
    exits: list[tuple] = []
    mgr.on_exit = lambda role, code, run_id, failure_class=None, failure_message=None: (
        exits.append((role, code, run_id, failure_class, failure_message)))

    role = mgr._role("dev")
    proc = _FakeProc([
        _event({"type": "user", "message": "plain text"}),
        _event({"type": "user", "message": {"content": "text"}}),
        _event({"type": "assistant", "message": "plain text"}),
        _event({"type": "assistant", "message": {
            "model": "m-after",
            "content": [{"type": "text", "text": "ok"}],
        }}),
        # A valid event after the malformed ones proves the reader kept going.
        _event({"type": "system", "subtype": "init",
                "session_id": "sid-after", "model": "m-after"}),
    ])
    role.proc = proc
    role.spawned_with_resume = False
    role.current_run_id = None
    role.current_task_id = None

    mgr._reader_loop(role)

    assert role.session_id == "sid-after"
    assert role.model_id == "m-after"
    assert proc.terminated is False
    log_path = config.AGENTS_DIR / "dev" / "logs" / "role-session.log"
    log_text = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
    assert "reader crashed" not in log_text
