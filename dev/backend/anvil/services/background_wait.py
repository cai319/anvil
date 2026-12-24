"""Bounded wait for native background work on one live runtime process.

The daemon feeds structured events under the role lock. Watchdog reads only
the published snapshot, never the observation table or the process stream.
"""
from __future__ import annotations

from dataclasses import dataclass
from time import monotonic

from .. import config

# Allow quiet work beyond the default 15-minute idle recycle window.
QUIET_SECONDS = 30 * 60


@dataclass
class _Agent:
    started: float
    progress: float
    task_id: str = ""
    confirmed: bool = True


class BackgroundWait:
    def __init__(self) -> None:
        self._agents: dict[str, _Agent] = {}
        self._snapshot: tuple[str | None, int, float] = (None, 0, 0.0)

    def owner(self, generation: int) -> str | None:
        run_id, epoch, deadline = self._snapshot
        return run_id if epoch == generation and monotonic() < deadline else None

    def bind(self, run_id: str | None, generation: int) -> None:
        if (run_id, generation) != self._snapshot[:2]:
            self._agents.clear()
            self._snapshot = (run_id, generation, 0.0)

    def pending(self, run_id: str, generation: int) -> set[str]:
        """Role lock required. Observation only, never read from the database."""
        if self.owner(generation) != run_id:
            return set()
        now = monotonic()
        return {k for k, a in self._agents.items() if a.confirmed and self._deadline(a) > now}

    def observe(self, run_id: str | None, generation: int,
                event: dict) -> tuple[str, str] | None:
        # The delivery queue clears current_run_id on idle. Only accept
        # progress/terminal events for existing work after the main turn.
        if not run_id:
            if event.get("type") != "system" or event.get("subtype") not in (
                    "task_progress", "task_notification"):
                return
            run_id = self.owner(generation)
            if not run_id:
                return
        self.bind(run_id, generation)
        now = monotonic()
        for key, agent in list(self._agents.items()):
            if self._deadline(agent) <= now:
                del self._agents[key]

        finished = None
        kind = event.get("type")
        if kind == "system":
            finished = self._task_event(event, now)
        elif not event.get("parent_tool_use_id"):
            if kind == "result" and event.get("is_error"):
                self._agents.clear()
            elif kind in ("assistant", "user"):
                self._tool_event(event, now)

        deadline = max((self._deadline(a) for a in self._agents.values() if a.confirmed),
                       default=0.0)
        self._snapshot = (run_id, generation, deadline)
        return (run_id, finished) if finished else None

    @staticmethod
    def _deadline(agent: _Agent) -> float:
        return min(agent.progress + QUIET_SECONDS,
                   agent.started + config.DELEGATION_WAIT_SECONDS)

    def _task_event(self, event: dict, now: float) -> str | None:
        task = str(event.get("task_id") or "")
        key = str(event.get("tool_use_id") or "")
        if not key and task:
            key = next((k for k, a in self._agents.items() if a.task_id == task), task)
        if not key:
            return
        subtype = event.get("subtype")
        if subtype == "task_started" and event.get("task_type") == "local_agent":
            self._agents.setdefault(key, _Agent(now, now, task))
        agent = self._agents.get(key)
        if not agent or (task and agent.task_id and task != agent.task_id):
            return
        if subtype == "task_notification" and event.get("status") in (
                "completed", "failed", "stopped", "cancelled", "canceled"):
            self._agents.pop(key)
            return key
        elif subtype in ("task_started", "task_progress"):
            agent.confirmed = True
            agent.task_id = task or agent.task_id
            if subtype == "task_progress":
                agent.progress = now

    def _tool_event(self, event: dict, now: float) -> None:
        msg = event.get("message")
        blocks = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(blocks, list):
            return
        result = event.get("tool_use_result")
        if not isinstance(result, dict):
            result = {}
        for block in blocks:
            if not isinstance(block, dict):
                continue
            if event["type"] == "assistant" and block.get("type") == "tool_use":
                key = str(block.get("id") or "")
                args = block.get("input")
                if (key and block.get("name") in ("Task", "Agent")
                        and isinstance(args, dict) and args.get("run_in_background") is True):
                    self._agents.setdefault(key, _Agent(now, now, confirmed=False))
            elif event["type"] == "user" and block.get("type") == "tool_result":
                key = str(block.get("tool_use_id") or "")
                agent = self._agents.get(key)
                if not agent:
                    continue
                if block.get("is_error") or result.get("status") in (
                        "completed", "failed", "stopped"):
                    self._agents.pop(key)
                    continue
                agent.confirmed = True
                if result.get("status") == "async_launched" and not agent.task_id:
                    agent.task_id = str(result.get("agentId") or "")
                    # task_started can arrive first with just a native id.
                    # Fold that temporary entry into the original tool call.
                    native = self._agents.get(agent.task_id)
                    if native and native is not agent and native.task_id == agent.task_id:
                        agent.started = min(agent.started, native.started)
                        agent.progress = max(agent.progress, native.progress)
                        del self._agents[agent.task_id]
