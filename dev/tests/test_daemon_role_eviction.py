"""P2-3: DaemonManager role table must not grow without bound."""
from __future__ import annotations

from anvil import config
from anvil.services.daemon import DaemonManager


class FakeProc:
    def __init__(self, alive: bool = True) -> None:
        self.pid = 12345
        self.alive = alive

    def poll(self):
        return None if self.alive else 0


def _manager(tmp_path, max_roles: int | None = None) -> DaemonManager:
    kwargs = {} if max_roles is None else {"max_roles": max_roles}
    return DaemonManager(str(tmp_path / "roles.db"), enabled=False, **kwargs)


def test_role_table_is_bounded_and_evicts_lru(tmp_path):
    mgr = _manager(tmp_path, max_roles=3)

    for i in range(10):
        mgr._role(f"role-{i}")

    assert len(mgr._roles) <= 3
    assert set(mgr._roles) == {"role-7", "role-8", "role-9"}


def test_live_role_is_retained_even_over_cap(tmp_path):
    mgr = _manager(tmp_path, max_roles=2)
    live = mgr._role("live")
    live.proc = FakeProc(alive=True)

    for i in range(5):
        mgr._role(f"idle-{i}")

    assert "live" in mgr._roles
    assert len(mgr._roles) <= 2


def test_busy_or_queued_role_is_retained_even_over_cap(tmp_path):
    mgr = _manager(tmp_path, max_roles=2)
    busy = mgr._role("busy")
    busy.busy = True
    queued = mgr._role("queued")
    queued.queue = [object()]

    for i in range(5):
        mgr._role(f"idle-{i}")

    assert "busy" in mgr._roles
    assert "queued" in mgr._roles


def test_over_cap_table_is_pruned_on_later_access(tmp_path):
    mgr = _manager(tmp_path, max_roles=1)
    first = mgr._role("first")
    first.proc = FakeProc(alive=True)
    second = mgr._role("second")
    second.proc = FakeProc(alive=True)
    assert set(mgr._roles) == {"first", "second"}  # both active: cap is soft

    first.proc.alive = False  # now idle/dead, safe to reclaim
    mgr._role("second")

    assert set(mgr._roles) == {"second"}


def test_evicted_role_is_recreated_on_demand(tmp_path):
    mgr = _manager(tmp_path, max_roles=1)

    first = mgr._role("role-a")
    first.session_id = "session-a"
    mgr._role("role-b")

    assert "role-a" not in mgr._roles
    fresh = mgr._role("role-a")
    assert fresh.role == "role-a"
    assert fresh.session_id is None  # transient state is rebuilt from DB
    assert "role-a" in mgr._roles


def test_default_cap_comes_from_config(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DAEMON_ROLE_TABLE_MAX", 7)
    mgr = _manager(tmp_path)
    assert mgr.max_roles == 7
