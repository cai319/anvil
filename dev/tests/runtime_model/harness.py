"""Deterministic scenario harness for execution-core replays (#468).

Provides an isolated temporary SQLite state with:

* a controllable ``FakeClock`` installed into all loaded ``anvil`` modules;
* deterministic ids (``id-0001`` …) so two replays are byte-for-byte stable;
* a ``FakeRuntime`` registered in ``runtimes`` and fake role executor;
* a ``FakeOrchestrator`` and ``FaultInjector`` for pump/SQL/commit faults;
* helpers to build Loop/Cycle failure scenarios and replay them.

The harness never spawns real processes or touches the developer data dir.
"""
from __future__ import annotations

import sys
from pathlib import Path

from anvil import config
from anvil.db import connect
from anvil.scheduler import Scheduler
from anvil.services import invariant_audit, roles as roles_service
from anvil.services import workflow as wf_service

from .clock import FakeClock
from .fakes import FakeOrchestrator, FakeRoleExecutor, FakeRuntime, RoleAction
from .faults import FaultInjector

DEFAULT_CLOCK = "2026-01-01T00:00:00+00:00"
DEFAULT_ROLES = ("developer", "tester", "pm", "lead")
LOOP_STEP_ID = "deliver"
LOOP_CYCLES = ("C1", "C2")
LOOP_BODY = (
    {"id": "implement", "title": "实现", "role": "developer"},
    {"id": "verify", "title": "验证", "role": "tester",
     "depends_on": ["implement"]},
)


def _stub_config(monkeypatch, data: Path, db_path: Path) -> None:
    for name in ("agents", "repos", "task-workspaces", "knowledge-repos",
                 "channels", "eval", "runtime-proposals", "imports",
                 "sandbox/instances", "sandbox/jobs", "sandbox/probes",
                 "logs"):
        (data / name).mkdir(parents=True, exist_ok=True)
    for attr, value in {
        "DATA_DIR": data,
        "AGENTS_DIR": data / "agents",
        "REPOS_DIR": data / "repos",
        "TASK_WORKSPACES_DIR": data / "task-workspaces",
        "KNOWLEDGE_REPOS_DIR": data / "knowledge-repos",
        "CHANNELS_DIR": data / "channels",
        "ROLE_EVAL_DIR": data / "eval",
        "RUNTIME_PROPOSALS_DIR": data / "runtime-proposals",
        "ROLE_IMPORTS_DIR": data / "imports",
        "SANDBOX_INSTANCES_DIR": data / "sandbox" / "instances",
        "SANDBOX_JOBS_DIR": data / "sandbox" / "jobs",
        "SANDBOX_PROBES_DIR": data / "sandbox" / "probes",
        "LOG_DIR": data / "logs",
        "SQLITE_PATH": db_path,
        "GRAPH_DB_PATH": db_path.with_name(db_path.stem + "-graph.db"),
    }.items():
        monkeypatch.setattr(config, attr, value, raising=False)
    for attr, value in {
        "AUTO_DISPATCH": False,
        "AUTO_RECOVER_ENABLED": False,
        "PROVIDER_STEP_AUTO_RETRY_ENABLED": False,
        "BACKUP_ENABLED": False,
        "DISPATCH_CIRCUIT_BREAKER": False,
        "DISPATCH_TRANSIENT_BACKOFF_SECONDS": (0.0,),
        "SANDBOX_MODE": "host-unsafe",
        "SANDBOX_ENABLED": False,
        "AUTO_HEAL_ENABLED": False,
        "ROLE_SNAPSHOT_PINNING_ENABLED": False,
        "STEP_NUDGE_SECONDS": 3600.0,
        "STEP_MAX_NUDGES": 100,
        "STEP_WAKE_BUDGET": 1000,
        # #471 enforces the independent task-role transient backoff; keep the
        # execution-core harness focused on Slice-level timing.
        "DISPATCH_TRANSIENT_BACKOFF_SECONDS": (0.0,),
        "DISPATCH_TRANSIENT_CIRCUIT_THRESHOLD": 100,
    }.items():
        monkeypatch.setattr(config, attr, value, raising=False)
    monkeypatch.setenv("ANVIL_KNOWLEDGE_BINDING_MODE", "off")
    monkeypatch.setenv("ANVIL_SANDBOX", "host-unsafe")


def _import_runtime_modules() -> None:
    """Import services before installing the fake clock so they get patched."""
    modules = (
        "anvil.util",
        "anvil.services.workflow",
        "anvil.services.workflow_common",
        "anvil.services.workflow_definition.create",
        "anvil.services.workflow_definition.slice_plan",
        "anvil.services.workflow_execution",
        "anvil.services.workflow_review",
        "anvil.services.workflow_state",
        "anvil.services.leases",
        "anvil.services.runs",
        "anvil.services.tasks",
        "anvil.services.human_wait",
        "anvil.services.human_todos",
        "anvil.services.slice_decisions",
        "anvil.services.ledger",
        "anvil.services.step_recovery",
        "anvil.services.durable_recovery",
        "anvil.services.readiness",
        "anvil.services.step_failure",
        "anvil.scheduler",
        "anvil.scheduler_phases.advance",
    )
    for name in modules:
        try:
            __import__(name)
        except ImportError:
            continue


def _install_deterministic_ids(monkeypatch) -> None:
    import anvil.util as util

    original = util.new_id
    counter = {"n": 0}

    def deterministic_new_id() -> str:
        counter["n"] += 1
        return f"id-{counter['n']:04d}"

    monkeypatch.setattr(util, "new_id", deterministic_new_id)
    for name, module in list(sys.modules.items()):
        if module is None or not name.startswith(("anvil.", "anvil_cli.")):
            continue
        if getattr(module, "new_id", None) is original:
            monkeypatch.setattr(module, "new_id", deterministic_new_id)


class ScenarioHarness:
    """One isolated deterministic runtime scenario."""

    def __init__(self, tmp_path, monkeypatch, *,
                 clock_start: str = DEFAULT_CLOCK,
                 faults: FaultInjector | None = None,
                 roles: tuple[str, ...] = DEFAULT_ROLES,
                 runtime_id: str = "fake-runtime",
                 auto_recover: bool = False,
                 config_overrides: dict | None = None) -> None:
        self.root = Path(tmp_path)
        self.root.mkdir(parents=True, exist_ok=True)
        self.monkeypatch = monkeypatch
        self.data_dir = self.root / "data"
        self.db_path = self.root / "runtime-model.db"
        _stub_config(monkeypatch, self.data_dir, self.db_path)
        if auto_recover:
            monkeypatch.setattr(config, "AUTO_RECOVER_ENABLED", True)
            monkeypatch.setattr(config, "AUTO_RECOVER_BACKOFF_SECONDS", 1.0)
        for name, value in (config_overrides or {}).items():
            monkeypatch.setattr(config, name, value, raising=False)
        _import_runtime_modules()

        self.clock = FakeClock(clock_start)
        self.clock.install(monkeypatch)
        _install_deterministic_ids(monkeypatch)

        self.faults = faults or FaultInjector()
        self.runtime = FakeRuntime(runtime_id=runtime_id, clock=self.clock)
        # The real platform factory only supports Darwin/Windows; stub it with
        # the in-memory runtime so scheduler monitor/advance phases stay
        # deterministic on Linux CI as well.
        from anvil.platform import factory as platform_factory
        monkeypatch.setattr(
            platform_factory, "get_platform", lambda: (self.runtime, None))
        self.orchestrator = FakeOrchestrator(faults=self.faults)
        self.conn = connect(str(self.db_path))
        self.runtime.register(self.conn)
        for slug in roles:
            roles_service.create(
                self.conn, slug=slug, display_name=slug,
                definition={
                    "runtime": {"id": runtime_id},
                    "concurrency": {"max_parallel": 1},
                    "workspace": {"home": f"agents/{slug}/", "repos": []},
                    "tools": {},
                })
        self.conn.commit()
        self.executor = FakeRoleExecutor(harness=self)
        self.closed = False

    # -- scenario setup ---------------------------------------------------

    def create_task(self, task_id: str = "T-1", *, title: str | None = None,
                    status: str = "todo", **fields) -> str:
        now = self.clock.now_iso()
        self.conn.execute(
            "INSERT INTO tasks (id, title, status, created_at, updated_at) "
            "VALUES (?,?,?,?,?)",
            (task_id, title or f"task {task_id}", status, now, now))
        if fields:
            assignments = ", ".join(f"{key}=?" for key in fields)
            self.conn.execute(
                f"UPDATE tasks SET {assignments} WHERE id=?",
                (*fields.values(), task_id))
        self.conn.commit()
        return task_id

    def create_workflow(self, task_id: str, definition: dict, **kwargs) -> dict:
        return wf_service.create_workflow(
            self.conn, task_id, definition, **kwargs)

    # -- driving ----------------------------------------------------------

    def advance(self, workflow_id: str, *, starter=None) -> dict:
        return wf_service.advance(
            self.conn, workflow_id,
            starter=starter or self.executor._starter_for(
                self.conn, workflow_id))

    def tick(self):
        scheduler = Scheduler(
            self.db_path, self.orchestrator, daemon=None)
        scheduler._monotonic = self.clock.monotonic
        scheduler.tick_once()
        return scheduler

    def restart(self):
        """Simulate process restart: close and reopen the persisted state."""
        try:
            self.conn.close()
        except Exception:
            pass
        self.conn = connect(str(self.db_path))
        if self.closed:
            self.closed = False
        return self.conn

    def close(self) -> None:
        if self.closed:
            return
        try:
            self.conn.close()
        except Exception:
            pass
        self.closed = True


def loop_failure_definition(*, concurrency: str = "serial",
                            blocked_by: bool | None = None,
                            cycle_keys: tuple[str, ...] | None = None) -> dict:
    """Loop definition used by Loop/Cycle failure replays.

    ``blocked_by=True`` makes each cycle wait on the previous one (serial
    failure barrier); ``blocked_by=False`` explicitly removes the cycle edge
    so cycles could run independently unless the Lane barrier holds them.
    """
    keys = tuple(cycle_keys or LOOP_CYCLES)
    cycles: list[dict] = []
    for index, key in enumerate(keys):
        cycle: dict = {"key": key, "title": key}
        if blocked_by is True:
            cycle["blocked_by"] = [] if index == 0 else [keys[index - 1]]
        elif blocked_by is False or concurrency == "parallel":
            cycle["blocked_by"] = []
        cycles.append(cycle)
    return {
        "steps": [{
            "id": LOOP_STEP_ID,
            "title": "交付循环",
            "loop": {
                "concurrency": concurrency,
                "cycles": cycles,
                "body": [dict(item) for item in LOOP_BODY],
            },
        }],
    }


def replay_loop_failure(base_path, monkeypatch, *,
                        blocked_by: bool = True,
                        fail_steps: tuple[str, ...] = (),
                        clock_start: str = DEFAULT_CLOCK,
                        cycle_keys: tuple[str, ...] | None = None,
                        auto_recover: bool = False,
                        config_overrides: dict | None = None) -> dict:
    """Replay a deterministic Loop/Cycle failure scenario."""
    harness = ScenarioHarness(
        base_path, monkeypatch, clock_start=clock_start,
        auto_recover=auto_recover, config_overrides=config_overrides)
    task_id = harness.create_task("T-1")
    definition = loop_failure_definition(
        concurrency="serial" if blocked_by else "parallel",
        blocked_by=blocked_by, cycle_keys=cycle_keys)
    wf = harness.create_workflow(task_id, definition)
    workflow_id = wf["id"]
    for step_name in fail_steps:
        full_id = f"{LOOP_STEP_ID}.{step_name}"
        harness.executor.script(full_id, RoleAction(
            kind="fail", reason=f"injected failure at {step_name}",
            failure_class="agent_exit_1"))
    result = harness.executor.run_until_idle(harness.conn, workflow_id)
    steps = {
        row["step_id"]: row["status"]
        for row in harness.conn.execute(
            "SELECT step_id, status FROM workflow_steps "
            "WHERE workflow_id=? ORDER BY rowid", (workflow_id,))
    }
    workflow_row = harness.conn.execute(
        "SELECT status FROM workflows WHERE id=?", (workflow_id,)).fetchone()
    audit = invariant_audit.audit(harness.conn)
    return {
        "harness": harness,
        "task_id": task_id,
        "workflow_id": workflow_id,
        "trace": result["trace"],
        "events": result["events"],
        "steps": steps,
        "workflow_status": str(workflow_row["status"]),
        "audit": audit,
        "timestamps": [entry["at"] for entry in result["trace"]],
    }


__all__ = [
    "DEFAULT_CLOCK",
    "LOOP_STEP_ID",
    "FakeClock",
    "FakeOrchestrator",
    "FakeRoleExecutor",
    "FakeRuntime",
    "FaultInjector",
    "RoleAction",
    "ScenarioHarness",
    "loop_failure_definition",
    "replay_loop_failure",
]
