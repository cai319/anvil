"""Decisions shared by the watchdog and recovery paths of a physical step.

Ownership stays with the bound run. Missing support for native background
events is distinct from an actual failed probe of a known native process.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from .. import config
from . import attempt_cleanup, step_wake_budget


class Action(Enum):
    WAIT = "wait"
    RECHECK = "recheck"
    REVIEW = "review"
    CONTINUE = "continue"


@dataclass
class ProbeWindow:
    """Bound only observation failures; an ordinary idle turn has no pending job."""

    unknown_since: dict[str, float] = field(default_factory=dict)

    def inspect(self, daemon, role: str, run_id: str, now: float) -> Action:
        state = "unconfirmed"
        if daemon is not None and getattr(daemon, "enabled", False):
            probe = getattr(daemon, "background_wait_state", None)
            try:
                if callable(probe):
                    state = probe(role, run_id)
                if not isinstance(state, str) or not callable(probe):
                    legacy = getattr(daemon, "waiting_for_background_agents", None)
                    if callable(legacy) and legacy(role, run_id) is True:
                        state = "waiting"
            except OSError:
                state = "probe_unknown"
        if state == "probe_unknown":
            first = self.unknown_since.setdefault(run_id, now)
            # Give the process two more idle intervals to become observable.
            if now - first < max(30.0, 2 * config.STEP_IDLE_NUDGE_SECONDS):
                return Action.RECHECK
            return Action.REVIEW
        self.unknown_since.pop(run_id, None)
        return Action.WAIT if state == "waiting" else Action.CONTINUE

    def retain(self, rows) -> None:
        if self.unknown_since:
            live = {row["run_id"] for row in rows}
            for run_id in self.unknown_since.keys() - live:
                del self.unknown_since[run_id]


def wake_failure(*, nudges: int, recoveries: int, exempt: bool,
                 run_failure: str | None, provider: str | None, output: bool) -> str | None:
    """Select one outcome before writing a wake intent. Output cannot lift the cap."""
    if (config.STEP_WAKE_BUDGET_ENFORCE and not exempt
            and step_wake_budget.nudge_exhausted(nudges, recoveries)):
        return provider or step_wake_budget.FAILURE_CLASS
    if nudges < config.STEP_MAX_NUDGES:
        return None
    if (output and not run_failure and config.STEP_MAX_NUDGES > 0
            and config.STEP_WAKE_BUDGET_ENFORCE and config.STEP_WAKE_BUDGET > 0
            and not step_wake_budget.nudge_exhausted(nudges, 0)):
        return None
    return provider or "step_stalled"


def recovery_hint(reason: str) -> str:
    if reason not in {step_wake_budget.FAILURE_CLASS, "step_stalled",
                      "wake_delivery_exhausted", attempt_cleanup.UNCONFIRMED,
                      "network_outage", "platform_timeout", "lease_expired"}:
        return ""
    return (
        "\n## 恢复检查\n"
        "先确认旧执行已停止写入，复核当前任务、步骤与输入版本对应的检查点、"
        "已有交付物和证据清单。仅续做缺失部分。若成果完整，按当前验收条件重新验证，"
        "用本次运行提交证据。不得以旧回帖或文件存在代替验收。\n")


COMPLETION_REASON = "native_background_completed"


def completion_key(run_id: str) -> str:
    return f"{COMPLETION_REASON}:{run_id}"


def completion_pending(conn, row, daemon, now) -> bool:
    """One successor notification, not a watchdog nudge or a submission.

    A successful native child completion is a real external event. Queue a
    single continuation for the authorized successor, even at the nudge cap.
    Query queued intent after daemon restart, when the volatile receipt is gone.
    """
    from ..util import parse_utc
    from . import wake

    if not row["recovery_count"] or row["run_suspend_kind"] != "idle":
        return False
    rid = row["run_id"]
    key = completion_key(rid)
    existing = conn.execute(
        "SELECT status,updated_at FROM wake_requests WHERE idempotency_key=?",
        (key,)).fetchone()
    if existing:
        if existing["status"] in ("pending", "processing"):
            return True
        # Do not race the receiver between wake completion and turn delivery.
        stamp = parse_utc(existing["updated_at"])
        return bool(existing["status"] == "done" and stamp
                    and 0 <= (now - stamp).total_seconds() < config.STEP_IDLE_NUDGE_SECONDS)
    receipt = getattr(daemon, "background_completion_at", None)
    if not callable(receipt) or not getattr(daemon, "enabled", False):
        return False
    value = receipt(row["role_slug"], rid)
    stamp = parse_utc(value) if isinstance(value, str) else None
    baseline = parse_utc(row["last_nudge_at"] or row["started_at"])
    if not (stamp and baseline and baseline < stamp <= now):
        return False
    request = wake.enqueue(
        conn, task_id=row["task_id"], role_slug=row["role_slug"],
        workflow_id=row["workflow_id"], step_id=row["step_id"],
        reason=COMPLETION_REASON, idempotency_key=key,
        note="后台子任务已返回。请复核当前步骤的产物与证据，只补齐缺失项并按验收要求提交。")
    conn.commit()
    return request is not None
