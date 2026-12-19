"""Fake runtime, orchestrator, clocked orchestrator and role executor (#468)."""
from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace

from anvil.services import runs as runs_service
from anvil.services import workflow as wf_service

from .faults import FaultInjector


class FakeRuntime:
    """In-memory process manager matching the platform runtime seam.

    ``register(conn)`` materialises a ready runtime's row; spawning probes and
    termination are recorded and deterministic (no OS process is created).
    """

    def __init__(self, runtime_id: str = "fake-runtime", *, clock=None,
                 executable_path: str = "/bin/true") -> None:
        self.runtime_id = runtime_id
        self.executable_path = executable_path
        self.clock = clock
        self.spawned: list[dict] = []
        self.probes: list[str] = []
        self.terminated: list[str] = []
        self._next_pid = 1001
        self._sessions: dict[str, dict] = {}

    def register(self, conn) -> None:
        conn.execute(
            "INSERT OR REPLACE INTO runtimes (id, display_name, executable_path, "
            "detected_version, status, capabilities, enabled) "
            "VALUES (?,?,?,?,?,?,1)",
            (self.runtime_id, f"Fake Runtime {self.runtime_id}",
             self.executable_path, "0.0.0", "ready", "{}"))
        conn.commit()

    def spawn(self, executable: str, args: list[str], cwd: str,
              env: dict[str, str], stdout=None, stderr=None):
        pid = self._next_pid
        self._next_pid += 1
        session_id = f"fake-session-{pid}"
        self._sessions[session_id] = {
            "pid": pid, "alive": True, "exit_code": 0}
        self.spawned.append({
            "executable": executable, "args": list(args), "cwd": cwd,
            "env": dict(env), "pid": pid, "native_session_id": session_id,
        })
        return SimpleNamespace(pid=pid, native_session_id=session_id)

    def probe(self, native_session_id: str):
        self.probes.append(native_session_id)
        state = self._sessions.get(
            native_session_id, {"pid": 0, "alive": False, "exit_code": None})
        return SimpleNamespace(
            alive=bool(state["alive"]), pid=int(state["pid"]),
            exit_code=None if state["alive"] else state.get("exit_code"))

    def terminate(self, native_session_id: str) -> None:
        self.terminated.append(native_session_id)
        state = self._sessions.get(native_session_id)
        if state is not None:
            state["alive"] = False
            state["exit_code"] = 0

    def exit_session(self, native_session_id: str, code: int = 0) -> None:
        state = self._sessions.get(native_session_id)
        if state is not None:
            state["alive"] = False
            state["exit_code"] = int(code)


class FakeOrchestrator:
    """Records LangGraph pump/resume calls without starting processes."""

    def __init__(self, *, faults: FaultInjector | None = None) -> None:
        self.faults = faults
        self.pumps: list[tuple[str, str, dict]] = []
        self.resume_calls: list[tuple[str, bool]] = []

    def pump(self, db_path: str, run_id: str, event: str,
             payload: dict | None = None) -> None:
        if self.faults is not None:
            self.faults.checkpoint("pump")
        self.pumps.append((str(run_id), str(event), dict(payload or {})))

    def resume_review(self, db_path: str, run_id: str, approve: bool) -> bool:
        self.resume_calls.append((str(run_id), bool(approve)))
        return False


@dataclass(frozen=True)
class RoleAction:
    """One scripted role outcome for a started step."""

    kind: str = "submit"  # submit | fail | hold | plan | decide_approve | decide_reject
    summary: str = "completed"
    reason: str = "simulated failure"
    category: str = "agent_error"
    failure_class: str | None = "agent_exit_1"
    plan: dict | None = None
    feedback: str = ""


@dataclass
class FakeRoleExecutor:
    """Deterministic role executor bound to a ScenarioHarness.

    ``script(step_or_role_key, action)`` maps a step id, step-id suffix (e.g.
    ``C1.implement``), ``role:<slug>`` or ``*`` to an action. The starter
    creates deterministic work run rows (``run-0001`` …) and persisted ids are
    stable across replays of the same scenario.
    """

    harness: object
    scripts: dict = field(default_factory=dict)
    sequences: dict = field(default_factory=dict)
    default_action: RoleAction = field(default_factory=RoleAction)
    trace: list[dict] = field(default_factory=list)
    action_events: list[dict] = field(default_factory=list)
    _run_by_step: dict = field(default_factory=dict)
    _run_seq: int = 0
    _last_started: list[str] = field(default_factory=list)
    _sequence_index: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.harness is None:
            raise ValueError("FakeRoleExecutor requires a harness")

    def script(self, key: str, action: RoleAction | str) -> "FakeRoleExecutor":
        if isinstance(action, str):
            action = RoleAction(kind=action)
        self.scripts[str(key)] = action
        return self

    def script_sequence(self, key: str,
                        actions) -> "FakeRoleExecutor":
        """Script successive actions for a key (last action repeats)."""
        resolved = [
            RoleAction(kind=action) if isinstance(action, str) else action
            for action in actions
        ]
        if not resolved:
            raise ValueError("script_sequence requires at least one action")
        self.sequences[str(key)] = resolved
        self._sequence_index.pop(str(key), None)
        return self

    def _sequence_for(self, key: str) -> RoleAction | None:
        actions = self.sequences.get(key)
        if not actions:
            return None
        index = self._sequence_index.get(key, 0)
        action = actions[min(index, len(actions) - 1)]
        self._sequence_index[key] = index + 1
        return action

    def action_for(self, step: dict) -> RoleAction:
        step_id = str(step.get("step_id") or "")
        role = str(step.get("role_slug") or "")
        if step_id in self.sequences:
            action = self._sequence_for(step_id)
            assert action is not None
            return action
        if step_id in self.scripts:
            return self.scripts[step_id]
        candidates = []
        for key in set(self.scripts) | set(self.sequences):
            if key.startswith("role:") or key == "*":
                continue
            if step_id.endswith("." + key):
                candidates.append(key)
        if candidates:
            candidates.sort(key=len, reverse=True)
            best = candidates[0]
            if best in self.sequences:
                action = self._sequence_for(best)
                assert action is not None
                return action
            return self.scripts[best]
        role_key = f"role:{role}"
        if role_key in self.sequences:
            action = self._sequence_for(role_key)
            assert action is not None
            return action
        if role_key in self.scripts:
            return self.scripts[role_key]
        if "*" in self.sequences:
            action = self._sequence_for("*")
            assert action is not None
            return action
        if "*" in self.scripts:
            return self.scripts["*"]
        return self.default_action

    def run_id_for(self, workflow_id: str, step_id: str) -> str | None:
        return self._run_by_step.get((str(workflow_id), str(step_id)))

    def _new_run_id(self, conn, workflow_id: str, task_id: str,
                    role: str, step: dict) -> str:
        self._run_seq += 1
        run_id = f"run-{self._run_seq:04d}"
        now = self.harness.clock.now_iso()
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, workflow_id, step_id, "
            "cycle_key, stage, status, origin, started_at) "
            "VALUES (?,?,?,?,?,?,?,'created','step',?)",
            (run_id, role, task_id, workflow_id, step["step_id"],
             step.get("cycle_key"), step.get("stage"), now))
        self._run_by_step[(str(workflow_id), str(step["step_id"]))] = run_id
        return run_id

    def _starter_for(self, conn, workflow_id: str):
        def starter(role, task_id, prompt, step):
            run_id = self._new_run_id(
                conn, workflow_id, task_id, role, step)
            self.trace.append({
                "at": self.harness.clock.now_iso(),
                "event": "started",
                "workflow_id": str(workflow_id),
                "step_id": str(step["step_id"]),
                "role": str(role),
                "run_id": run_id,
                "cycle_key": step.get("cycle_key"),
            })
            return {"id": run_id}

        return starter

    def start(self, conn, workflow_id: str) -> list[str]:
        """One ``workflow.advance`` call with deterministic run creation."""
        result = wf_service.advance(
            conn, workflow_id, starter=self._starter_for(conn, workflow_id))
        started = list(result.get("started") or [])
        self._last_started = started
        return started

    def _record(self, event: str, step: dict, run_id: str | None,
                action: RoleAction, *, status: str | None = None) -> dict:
        entry = {
            "at": self.harness.clock.now_iso(),
            "event": event,
            "workflow_id": str(step["workflow_id"]),
            "step_id": str(step["step_id"]),
            "role": str(step.get("role_slug") or ""),
            "run_id": run_id,
            "action": action.kind,
            "status": status,
        }
        self.trace.append(entry)
        self.action_events.append(entry)
        return entry

    def apply_started(self, conn, workflow_id: str,
                      started: list[str]) -> list[dict]:
        events: list[dict] = []
        for step_id in started:
            row = conn.execute(
                "SELECT * FROM workflow_steps WHERE workflow_id=? AND step_id=?",
                (workflow_id, step_id)).fetchone()
            if row is None:
                continue
            step = dict(row)
            role = str(step.get("role_slug") or "")
            run_id = self.run_id_for(workflow_id, step_id)
            action = self.action_for(step)
            if run_id:
                runs_service.set_status(
                    conn, run_id, "running", from_statuses=("created",))
            event_name = action.kind
            if action.kind == "hold":
                event_name = "held"
            elif action.kind == "submit":
                if step.get("kind") == "plan_slices":
                    wf_service.apply_slice_plan(
                        conn, workflow_id, step_id, role,
                        action.plan or {"cycles": []}, run_id=run_id)
                    event_name = "planned"
                elif step.get("kind") == "decision":
                    wf_service.decide_step(
                        conn, workflow_id, step_id, role, True,
                        feedback=action.feedback or None, run_id=run_id)
                    event_name = "decided"
                else:
                    from anvil.services import task_workspace
                    task_row = conn.execute(
                        "SELECT task_id FROM workflows WHERE id=?",
                        (workflow_id,)).fetchone()
                    evidence_ref = ".anvil/evidence.md"
                    evidence_root = task_workspace.path_for(
                        str(task_row["task_id"]) if task_row else "task")
                    evidence_file = evidence_root / evidence_ref
                    evidence_file.parent.mkdir(parents=True, exist_ok=True)
                    evidence_file.write_text("evidence", encoding="utf-8")
                    wf_service.submit_step(
                        conn, workflow_id, step_id, role, action.summary,
                        run_id=run_id,
                        evidence=[{"kind": "file", "ref": evidence_ref}])
                    event_name = "submitted"
            elif action.kind == "plan":
                wf_service.apply_slice_plan(
                    conn, workflow_id, step_id, role,
                    action.plan or {"cycles": []}, run_id=run_id)
                event_name = "planned"
            elif action.kind == "decide_approve":
                wf_service.decide_step(
                    conn, workflow_id, step_id, role, True,
                    feedback=action.feedback or None, run_id=run_id)
                event_name = "decided"
            elif action.kind == "decide_reject":
                wf_service.decide_step(
                    conn, workflow_id, step_id, role, False,
                    feedback=action.feedback or action.reason, run_id=run_id)
                event_name = "rejected"
            elif action.kind == "fail":
                wf_service.fail_step(
                    conn, workflow_id, step_id, action.reason,
                    action.category,
                    failure_class=action.failure_class or "agent_exit_1")
                event_name = "failed"
            else:
                raise ValueError(f"unknown role action kind: {action.kind!r}")
            after = conn.execute(
                "SELECT status FROM workflow_steps WHERE workflow_id=? "
                "AND step_id=?", (workflow_id, step_id)).fetchone()
            events.append(self._record(
                event_name, step, run_id, action,
                status=str(after["status"]) if after is not None else None))
        return events

    def run_until_idle(self, conn, workflow_id: str, *,
                       max_steps: int = 50) -> dict:
        """Advance + execute scripted actions until no step starts or a hold."""
        processed = 0
        call_events: list[dict] = []
        while processed < max_steps:
            started = self.start(conn, workflow_id)
            if not started:
                break
            events = self.apply_started(conn, workflow_id, started)
            call_events.extend(events)
            processed += len(started)
            if any(event["event"] == "held" for event in events):
                break
        return {
            "events": call_events,
            "trace": list(self.trace),
            "processed": processed,
        }
