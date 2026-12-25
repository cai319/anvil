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

    # Select only current suspended attempts. Do not load prompts, logs or
    # historical attempts, and never infer activity from a role or a hint.
    rows = conn.execute(
        "SELECT r.id, r.step_id, r.role_slug, r.suspend_kind FROM runs r "
        # Summary owners include loop slices with no workflow_steps mirror.
        "WHERE r.workflow_id=? AND r.task_id=? AND r.status='suspended' "
        "AND r.id IN (SELECT value FROM json_each(?))",
        (workflow["id"], workflow["task_id"], jdumps(list(owners)))).fetchall()
    if not rows:
        return {}
    states = mentions.OPEN_REQUEST_STATES
    replies = {row[0] for row in conn.execute(
        "SELECT DISTINCT a.run_id FROM mention_deliveries d "
        "JOIN activities a ON a.id=d.activity_id "
        "WHERE d.task_id=? AND a.task_id=d.task_id AND a.kind='mention' "
        "AND d.reply_required=1 AND d.role_slug<>a.role_slug "
        "AND d.role_slug NOT IN ('human','system','workflow') "
        f"AND d.state IN ({','.join('?' for _ in states)})",
        (workflow["task_id"], *states))}
    snapshot = getattr(daemon.get_manager(), "run_wait_snapshot", None)
    result = {}
    for row in rows:
        rid, step, role, kind = row
        if owners.get(rid) != (step, role) or kind == runs.SUSPEND_WAITING_HUMAN:
            continue
        active, held = snapshot(role, rid) if snapshot else (False, None)
        activity = "idle"
        if kind == runs.SUSPEND_IDLE:
            if active:
                activity = "subagent"
            else:
                child = workflow_common.child_task_wait_state(conn, workflow, step, rid)
                if child["waiting"]:
                    activity = "delegation" if child["state"] == "delegation" else "return"
                elif rid in replies:
                    activity = "reply"
        result[rid] = {"activity": activity, "held": held}
    return result
