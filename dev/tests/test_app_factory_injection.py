"""应用工厂注入与并发模型（#173）。

验证 `create_app` 可以把 graph/scheduler/daemon 等替换成 fake，且默认生产接线不变；
测试无需再依赖进程级 daemon manager 才能控制并发组件。
"""
from __future__ import annotations

import pytest

from anvil import config
from anvil.graph.orchestrator import Orchestrator
from anvil.main import create_app
from anvil.scheduler import Scheduler
from anvil.services import daemon as daemon_service

from tests.graph.conftest import make_env

pytest.importorskip("anvil.graph")


@pytest.fixture(autouse=True)
def _restore_daemon_manager():
    """create_app 会绑定进程级 manager；本文件的 fake 不泄漏给后续用例。"""
    original = daemon_service.get_manager()
    yield
    daemon_service.bind_manager(original)


class _FakeScheduler:
    def __init__(self) -> None:
        self.started = 0
        self.stopped = 0

    def start(self) -> None:
        self.started += 1

    def stop(self) -> None:
        self.stopped += 1


class _FakeWorker:
    def __init__(self, name: str = "worker") -> None:
        self.name = name
        self.started = 0
        self.stopped = 0

    def start(self) -> None:
        self.started += 1

    def stop(self) -> None:
        self.stopped += 1


class _FakeDaemon:
    enabled = True

    def __init__(self) -> None:
        self.shutdown_calls = 0
        self.on_exit = None
        self.on_context_overflow = None
        self.on_project = None
        self.on_render = None

    def shutdown(self) -> None:
        self.shutdown_calls += 1


def _db_url(tmp_path) -> str:
    return f"sqlite+aiosqlite:///{tmp_path}/test.db"


def test_create_app_uses_injected_components(tmp_path):
    """注入的 graph/scheduler/daemon/worker 必须原样挂到 app.state 并生效。"""
    graph = object()
    checkpointer = object()
    orchestrator = object()
    scheduler = _FakeScheduler()
    daemon = _FakeDaemon()
    eval_worker = _FakeWorker("eval")
    sandbox_worker = _FakeWorker("sandbox")

    app = create_app(
        {"db_url": _db_url(tmp_path), "test_auth": True},
        graph=graph,
        checkpointer=checkpointer,
        orchestrator=orchestrator,
        scheduler=scheduler,
        daemon=daemon,
        eval_worker=eval_worker,
        sandbox_job_worker=sandbox_worker,
    )

    assert app.state.graph is graph
    assert app.state.checkpointer is checkpointer
    assert app.state.orchestrator is orchestrator
    assert app.state.scheduler is scheduler
    assert app.state.daemon is daemon
    assert app.state.eval_worker is eval_worker
    assert app.state.sandbox_job_worker is sandbox_worker
    assert app.state.scheduler_enabled is True
    # 注入的 daemon 成为当前应用的 manager，API/服务层不再需要测试去改全局。
    assert daemon_service.get_manager() is daemon


def test_create_app_default_wiring_unchanged(tmp_path):
    """不注入时保持生产默认接线：测试模式不启调度线程与真实 worker。

    v1.88.0 enables the RSI loop by default, so the eval worker is created in
    test mode too (the scheduler thread stays off).
    """
    app = create_app({"db_url": _db_url(tmp_path), "test_auth": True})

    assert app.state.scheduler is None
    assert app.state.scheduler_enabled is False
    assert app.state.eval_worker is not None
    assert app.state.sandbox_job_worker is None
    assert isinstance(app.state.orchestrator, Orchestrator)
    assert isinstance(app.state.daemon, daemon_service.DaemonManager)
    assert app.state.daemon.enabled is False


def test_explicit_none_injection_disables_optional_components(tmp_path):
    """显式传入 None 表示禁用，不会被默认接线重新创建。"""
    app = create_app(
        {"db_url": _db_url(tmp_path), "test_auth": True},
        scheduler=None,
        daemon=None,
        eval_worker=None,
        sandbox_job_worker=None,
    )

    assert app.state.scheduler is None
    assert app.state.daemon is None
    assert app.state.eval_worker is None
    assert app.state.sandbox_job_worker is None


async def test_lifespan_start_stop_order_with_injected_components(tmp_path, monkeypatch):
    """启动/停机顺序与生产一致，并驱动注入的 fake 而非真实线程。"""
    order: list[str] = []

    class _Sched(_FakeScheduler):
        def start(self):
            order.append("scheduler.start")

        def stop(self):
            order.append("scheduler.stop")

    class _Worker(_FakeWorker):
        def start(self):
            order.append(f"{self.name}.start")

        def stop(self):
            order.append(f"{self.name}.stop")

    class _Daemon(_FakeDaemon):
        def shutdown(self):
            order.append("daemon.shutdown")

    monkeypatch.setattr("anvil.main.runs_service.heal_stale_runs",
                        lambda conn: order.append("runs.heal_stale_runs"))
    monkeypatch.setattr("anvil.main.runs_service.suspend_active",
                        lambda conn: order.append("runs.suspend_active"))
    monkeypatch.setattr("anvil.main.sandbox_service.start_supervisor",
                        lambda: order.append("sandbox.start_supervisor"))
    monkeypatch.setattr("anvil.main.sandbox_service.stop_supervisor",
                        lambda: order.append("sandbox.stop_supervisor"))
    monkeypatch.setattr("anvil.main.sandbox_service.reconcile_jobs_startup",
                        lambda conn: None)
    monkeypatch.setattr("anvil.main.shutdown_service.begin_shutdown",
                        lambda: order.append("shutdown.begin"))

    app = create_app(
        {"db_url": _db_url(tmp_path), "test_auth": True},
        scheduler=_Sched(),
        daemon=_Daemon(),
        eval_worker=_Worker("eval"),
        sandbox_job_worker=_Worker("sandbox"),
    )

    async with app.router.lifespan_context(app):
        pass

    assert order == [
        "runs.heal_stale_runs",
        "scheduler.start",
        "sandbox.start_supervisor",
        "sandbox.start",
        "eval.start",
        "shutdown.begin",
        "eval.stop",
        "sandbox.stop",
        "sandbox.stop_supervisor",
        "scheduler.stop",
        "daemon.shutdown",
        "runs.suspend_active",
    ]


def test_injected_daemon_receives_persistent_callbacks(tmp_path, monkeypatch):
    """常驻模式下回调必须挂在注入的 daemon 上（不依赖全局 manager）。"""
    monkeypatch.setattr(config, "PERSISTENT_RUNTIME", "1")
    daemon = _FakeDaemon()

    create_app({"db_url": _db_url(tmp_path), "test_auth": True}, daemon=daemon)

    assert callable(daemon.on_exit)
    assert callable(daemon.on_context_overflow)
    assert callable(daemon.on_project)
    assert callable(daemon.on_render)


def test_scheduler_uses_injected_daemon_not_global(tmp_path, monkeypatch):
    """调度器构造时可注入 daemon；不应再经全局 get_manager 才能观察角色忙态。"""
    from tests.test_waiting_states import _Mgr, _Orch, _no_reminders, _seed_busy_role

    env = make_env(tmp_path, monkeypatch)
    _no_reminders(monkeypatch)
    busy_since = _seed_busy_role(env, "T-INJECT-DAEMON")
    mgr = _Mgr(busy_since, task_id="T-INJECT-DAEMON")

    def _fail():
        raise AssertionError("scheduler must not fall back to daemon_service.get_manager()")

    monkeypatch.setattr(daemon_service, "get_manager", _fail)

    orch = _Orch()
    Scheduler(env["db_path"], orch, daemon=mgr).tick_once()

    assert orch.pumped == []
    assert mgr.reset_calls == []
