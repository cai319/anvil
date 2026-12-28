"""Bounded wait for native background work on one live runtime process.

The daemon feeds structured events under the role lock. Watchdog reads only
the published snapshot, never the observation table or the process stream.
"""
from __future__ import annotations

from dataclasses import dataclass
from time import monotonic

from .. import config, diagnostics
from ..util import now_iso

# Allow quiet work beyond the default 15-minute idle recycle window.
QUIET_SECONDS = 30 * 60


@dataclass
class _Agent:
    started: float
    progress: float
    task_id: str = ""
    confirmed: bool = True
    total_tokens: int = 0
    tool_uses: int = 0

    def advance(self, usage: object, now: float) -> None:
        # Descriptions and repeated heartbeats are not progress evidence.
        if not isinstance(usage, dict):
            return
        for key in ("total_tokens", "tool_uses"):
            value = usage.get(key)
            if type(value) is int and value > getattr(self, key):
                setattr(self, key, value)
                self.progress = now


class BackgroundWait:
    def __init__(self) -> None:
        self._agents: dict[str, _Agent] = {}
        self._snapshot: tuple[str | None, int, float, str] = (None, 0, 0.0, "")
        self._unflagged_calls: set[str] = set()
        self._reported = None

    def owner(self, generation: int) -> str | None:
        run_id, epoch, deadline, _ = self._snapshot
        return run_id if epoch == generation and monotonic() < deadline else None

    def watchdog_state(self, run_id: str, generation: int) -> str:
        owner, epoch, deadline, expiry = self._snapshot
        if owner != run_id or not expiry:
            return "unconfirmed"
        if epoch != generation:
            return "process_replaced"
        return "waiting" if monotonic() < deadline else expiry

    def report(self, role: str, run_id: str, state: str) -> None:
        # Called only by the watchdog. Avoid a log record on every tick.
        key = (run_id, state)
        if self._reported != key:
            self._reported = key
            if state != "unconfirmed":
                diagnostics.record("DEBUG" if state == "waiting" else "WARNING",
                                   "runtime", "background_wait", role=role,
                                   run_id=run_id, reason=state)

    def bind(self, run_id: str | None, generation: int) -> None:
        if (run_id, generation) != self._snapshot[:2]:
            self._agents.clear()
            self._unflagged_calls.clear()
            self._snapshot = (run_id, generation, 0.0, "")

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
            # A late receipt is still useful after protection expires.
            # Never transfer ownership to a different process or run.
            run_id, epoch, _, _ = self._snapshot
            if not run_id or epoch != generation:
                return
        self.bind(run_id, generation)
        now = monotonic()
        finished = None
        kind = event.get("type")
        if kind == "system":
            finished = self._task_event(event, now)
        elif not event.get("parent_tool_use_id"):
            if kind == "result":
                self._unflagged_calls.clear()
                if event.get("is_error"):
                    self._agents.clear()
            elif kind in ("assistant", "user"):
                self._tool_event(event, now)

        last = max((a for a in self._agents.values() if a.confirmed),
                   key=self._deadline, default=None)
        expiry = ""
        deadline = 0.0
        if last:
            deadline = self._deadline(last)
            expiry = ("absolute_timeout" if deadline == last.started + config.DELEGATION_WAIT_SECONDS
                      else "quiet_timeout")
        self._snapshot = (run_id, generation, deadline, expiry)
        if finished:
            ok = event.get("status") == "completed"
            diagnostics.record("DEBUG" if ok else "WARNING", "runtime", "background_result",
                               run_id=run_id, state=event.get("status"), operation=finished)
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
            self._unflagged_calls.discard(key)
            return key
        elif subtype in ("task_started", "task_progress") and now < self._deadline(agent):
            agent.confirmed = True
            agent.task_id = task or agent.task_id
            if subtype == "task_progress":
                agent.advance(event.get("usage"), now)

    def _tool_event(self, event: dict, now: float) -> None:
        msg = event.get("message")
        blocks = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(blocks, list):
            return
        result = event.get("tool_use_result")
        if not isinstance(result, dict):
            result = {}
        # A message-level receipt cannot identify one of several tool results.
        single_receipt = result.get("status") == "async_launched" and sum(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in blocks
        ) == 1
        for block in blocks:
            if not isinstance(block, dict):
                continue
            if event["type"] == "assistant" and block.get("type") == "tool_use":
                key = str(block.get("id") or "")
                args = block.get("input")
                if key and block.get("name") in ("Task", "Agent"):
                    if isinstance(args, dict) and args.get("run_in_background") is True:
                        self._agents.setdefault(key, _Agent(now, now, confirmed=False))
                    else:
                        # Some runtimes report async launch only in the receipt.
                        # A foreground call alone never extends a wait.
                        self._unflagged_calls.add(key)
            elif event["type"] == "user" and block.get("type") == "tool_result":
                key = str(block.get("tool_use_id") or "")
                if key in self._unflagged_calls:
                    self._unflagged_calls.remove(key)
                    if single_receipt:
                        self._agents.setdefault(key, _Agent(now, now))
                agent = self._agents.get(key)
                if not agent:
                    continue
                if event.get("is_error") or block.get("is_error") or result.get("status") in (
                        "completed", "failed", "stopped", "cancelled", "canceled"):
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
                        agent.total_tokens = max(agent.total_tokens, native.total_tokens)
                        agent.tool_uses = max(agent.tool_uses, native.tool_uses)
                        del self._agents[agent.task_id]


class TurnOutput:
    """One delivery's observed output, not proof of acceptance or current activity.

    Written under the role lock. Readers use only the immutable snapshot. Never
    keep paths, file contents or command text, and ignore unpaired tool results.
    """

    def __init__(self) -> None:
        self._owner = (None, 0)
        self._pending: set[str] = set()
        self._snapshot = None

    def begin(self, run_id: str | None, generation: int) -> None:
        self._snapshot = None
        self._owner = (run_id, generation)
        self._pending.clear()

    def at(self, run_id: str, generation: int) -> str | None:
        receipt = self._snapshot
        return receipt[2] if receipt and receipt[:2] == (run_id, generation) else None

    def observe(self, run_id: str | None, generation: int, event: dict,
                finished: tuple[str, str] | None) -> None:
        if finished and event.get("status") == "completed":
            if self._owner == (finished[0], generation):
                self._snapshot = (*self._owner, now_iso())
            return
        if not run_id or self._owner != (run_id, generation) or event.get("parent_tool_use_id"):
            return
        kind = event.get("type")
        if kind == "result":
            self._pending.clear()
            if event.get("is_error"):
                self._snapshot = None
            return
        message = event.get("message")
        blocks = message.get("content") if isinstance(message, dict) else None
        if not isinstance(blocks, list):
            return
        for block in blocks:
            if not isinstance(block, dict):
                continue
            if (kind == "assistant" and block.get("type") == "tool_use"
                    and block.get("name") in ("Write", "Edit", "MultiEdit")):
                key = block.get("id")
                if isinstance(key, str) and key and len(self._pending) < 128:
                    self._pending.add(key)
            elif kind == "user" and block.get("type") == "tool_result":
                key = block.get("tool_use_id")
                if isinstance(key, str) and key in self._pending:
                    self._pending.remove(key)
                    if not block.get("is_error") and not event.get("is_error"):
                        self._snapshot = (*self._owner, now_iso())
