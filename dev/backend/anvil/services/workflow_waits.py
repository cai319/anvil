"""Display-only facts about the current attempt of a running workflow step."""
from __future__ import annotations

from ..util import jdumps
from . import daemon, mentions, runs, workflow_common


def run_waits(conn, workflow: dict) -> dict:
    if workflow["status"] != "running":
        return {}
    owners = {s["run_id"]: (s["step_id"], s["role_slug"]) for s in workflow["steps"]
              if s["status"] == "running" and s.get("run_id")
              and not s.get("waiting_for_human")}
    if not owners:
        return {}

    # A background child can start while the parent is still running. Use
    # only current attempts, never prompts, logs or planning hints.
    rows = conn.execute(
        "SELECT r.id, r.step_id, r.role_slug, r.status, r.suspend_kind FROM runs r "
        # Summary owners include loop slices with no workflow_steps mirror.
        "WHERE r.workflow_id=? AND r.task_id=? AND r.status IN ('running','suspended') "
        "AND r.id IN (SELECT value FROM json_each(?))",
        (workflow["id"], workflow["task_id"], jdumps(list(owners)))).fetchall()
    if not rows:
        return {}
    replies = None
    manager = daemon.get_manager()
    snapshot = getattr(manager, "run_wait_snapshot", None)
    writing = getattr(manager, "delivery_in_progress", None)
    output = getattr(manager, "turn_output_at", None)
    result = {}
    for rid, step, role, status, kind in rows:
        if owners.get(rid) != (step, role) or kind == runs.SUSPEND_WAITING_HUMAN:
            continue
        active, held = snapshot(role, rid) if snapshot else (False, None)
        activity = "idle"
        if status == "running" and writing and writing(role, rid):
            # Only an owned write is evidence of delivery in progress. A
            # running row alone says nothing about receipt by the agent.
            activity = "delivery"
        elif active and (status == "running" or kind == runs.SUSPEND_IDLE):
            activity = "subagent"
        elif status == "running":
            continue
        elif kind == runs.SUSPEND_IDLE:
            child = workflow_common.child_task_wait_state(conn, workflow, step, rid)
            if child["waiting"]:
                activity = "delegation" if child["state"] == "delegation" else "return"
            else:
                # Resolve mentions at most once and only for a quiet idle turn.
                if replies is None:
                    replies = _pending_replies(conn, workflow["task_id"])
                if rid in replies:
                    activity = "reply"
                elif output and output(role, rid):
                    activity = "output"
        result[rid] = {"activity": activity, "held": held}
    return result


def _pending_replies(conn, task_id: str) -> set:
    states = mentions.OPEN_REQUEST_STATES
    return {row[0] for row in conn.execute(
        "SELECT DISTINCT a.run_id FROM mention_deliveries d "
        "JOIN activities a ON a.id=d.activity_id "
        "WHERE d.task_id=? AND a.task_id=d.task_id AND a.kind='mention' "
        "AND d.reply_required=1 AND d.role_slug<>a.role_slug "
        "AND d.role_slug NOT IN ('human','system','workflow') "
        f"AND d.state IN ({','.join('?' for _ in states)})",
        (task_id, *states))}
