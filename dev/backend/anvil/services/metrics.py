"""Workflow metrics and planned/actual graphs (computed, not materialized)."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

from ..util import jloads
from ..workflow_payload import normalize_step_payload


def _parse(value) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _seconds(a, b) -> float:
    start, end = _parse(a), _parse(b)
    if not start or not end:
        return 0.0
    return max(0.0, (end - start).total_seconds())


def _workflow(conn: sqlite3.Connection, wid: str) -> dict | None:
    row = conn.execute("SELECT * FROM workflows WHERE id=?", (wid,)).fetchone()
    return dict(row) if row else None


def _steps(conn: sqlite3.Connection, wid: str) -> list[dict]:
    out = []
    for row in conn.execute(
            "SELECT * FROM workflow_steps WHERE workflow_id=? ORDER BY rowid", (wid,)):
        d = dict(row)
        if str(d.get("slice_kind") or "") == "loop_header":
            continue  # 聚合节点不是 slice/步骤，不计入步骤指标
        d["depends_on"] = jloads(d.pop("depends_on_json", "[]"), [])
        d["gate"] = bool(d["gate"])
        d["kind"] = d.get("kind") or "task"
        out.append(normalize_step_payload(d, field_prefix="metrics.steps[]"))
    return out


def _depth(steps: list[dict]) -> int:
    by_id = {s["step_id"]: s for s in steps}
    memo: dict[str, int] = {}
    visiting: set[str] = set()

    def visit(sid: str) -> int:
        if sid in memo:
            return memo[sid]
        if sid in visiting:
            return 0
        visiting.add(sid)
        deps = [d for d in (by_id.get(sid, {}).get("depends_on") or []) if d in by_id]
        value = 1 + max((visit(d) for d in deps), default=0)
        visiting.discard(sid)
        memo[sid] = value
        return value

    return max((visit(s) for s in by_id), default=0)


def _union_seconds(intervals: list[tuple[datetime, datetime]]) -> float:
    if not intervals:
        return 0.0
    ordered = sorted(intervals, key=lambda x: x[0])
    merged: list[list[datetime]] = []
    for start, end in ordered:
        if end <= start:
            continue
        if not merged or start > merged[-1][1]:
            merged.append([start, end])
        else:
            merged[-1][1] = max(merged[-1][1], end)
    return sum(max(0.0, (end - start).total_seconds()) for start, end in merged)


def _human_wait_seconds(conn: sqlite3.Connection, wid: str, wf: dict,
                        window_start: str | None, window_end: str | None) -> float:
    """Union of intervals where the workflow was waiting for a human.

    Only packets that actually required a human (human/joint authority, AI
    escalation, or pending_human) are counted, so a human override of a normal
    AI decision does not inflate the wait.
    """
    start_bound, end_bound = _parse(window_start), _parse(window_end)
    if not start_bound or not end_bound:
        return 0.0
    packets = conn.execute(
        "SELECT id, step_id, status, authority, created_at, superseded_by "
        "FROM gate_packets WHERE workflow_id=? ORDER BY revision", (wid,)).fetchall()
    step_submitted = {r["step_id"]: r["submitted_at"] for r in conn.execute(
        "SELECT step_id, submitted_at FROM workflow_steps WHERE workflow_id=?",
        (wid,)).fetchall()}
    decisions = conn.execute(
        "SELECT packet_id, decider_type, decision, created_at FROM decisions "
        "WHERE workflow_id=? ORDER BY created_at, rowid", (wid,)).fetchall()
    by_packet: dict[str, list[dict]] = {}
    for d in decisions:
        by_packet.setdefault(d["packet_id"], []).append(dict(d))
    previous_packet = {p["superseded_by"]: p["id"] for p in packets
                       if p["superseded_by"]}

    def chain(packet_id: str) -> list[str]:
        ids = [packet_id]
        seen = {packet_id}
        while ids[-1] in previous_packet:
            prev_id = previous_packet[ids[-1]]
            if prev_id in seen:
                break
            ids.append(prev_id)
            seen.add(prev_id)
        return ids
    intervals: list[tuple[datetime, datetime]] = []
    for packet in packets:
        rows = by_packet.get(packet["id"], [])
        humans = [d for d in rows if d["decider_type"] == "human"]
        escalated = any(d["decision"] == "escalate" for d in rows)
        waiting = (packet["authority"] in ("human", "joint") or escalated
                   or packet["status"] == "pending_human")
        if not waiting:
            continue
        if humans:
            end = min(_parse(d["created_at"]) for d in humans)
        elif packet["status"] == "pending_human":
            end = (datetime.now(timezone.utc) if wf["status"] == "running"
                   else end_bound)
        else:
            continue
        if end is None:
            continue
        chain_decisions = [
            d for pid in chain(packet["id"]) for d in by_packet.get(pid, [])]
        handovers = [d for d in chain_decisions if d["decider_type"] != "human"
                     and d["decision"] in ("escalate", "recommend_approve")
                     and (_parse(d["created_at"]) or end) <= end]
        if handovers:
            start = min(_parse(d["created_at"]) for d in handovers)
        else:
            # Prefer the step submission time: a forced packet refresh creates a
            # new packet while the human has already been waiting.
            submitted = _parse(step_submitted.get(packet["step_id"]))
            start = submitted if submitted and submitted <= end else _parse(
                packet["created_at"])
        if start is None:
            continue
        start = max(start, start_bound)
        end = min(end, end_bound)
        if end > start:
            intervals.append((start, end))
    return _union_seconds(intervals)


def _usage(conn: sqlite3.Connection, wid: str, task_id: str) -> dict:
    def agg(where: str, params: tuple) -> dict:
        row = conn.execute(
            f"""SELECT COALESCE(SUM(input_tokens),0) AS input_tokens,
                       COALESCE(SUM(output_tokens),0) AS output_tokens,
                       COALESCE(SUM(cache_read_tokens),0) AS cache_read_tokens,
                       COALESCE(SUM(cache_creation_tokens),0) AS cache_creation_tokens,
                       COUNT(*) AS records
                  FROM token_usage WHERE {where}""", params).fetchone()
        data = dict(row) if row else {}
        data["total_tokens"] = (data.get("input_tokens", 0)
                                + data.get("output_tokens", 0)
                                + data.get("cache_read_tokens", 0)
                                + data.get("cache_creation_tokens", 0))
        return data

    workflow = agg(
        "run_id IN (SELECT run_id FROM workflow_steps "
        "WHERE workflow_id=? AND run_id IS NOT NULL)", (wid,))
    task = agg("task_id=?", (task_id,))
    return {
        **workflow,
        # Task-level totals include planner/final-review and any role run that
        # was not directly attached to a workflow step.
        "task_input_tokens": task["input_tokens"],
        "task_output_tokens": task["output_tokens"],
        "task_cache_read_tokens": task["cache_read_tokens"],
        "task_cache_creation_tokens": task["cache_creation_tokens"],
        "task_records": task["records"],
        "task_total_tokens": task["total_tokens"],
    }


def stage_slot_stats(conn: sqlite3.Connection,
                     workflow_id: str | None = None) -> dict:
    """统计 stage 上下文槽的触发次数，作为存量模板迁移依据。

    `decide_steps`：已生成、带 stage 的步骤数（模板迁移的存量面）。
    `runs`：实际进入 stage 槽的 run 数（真实触发次数）。
    `workflows`：涉及 stage 槽的 workflow 数。
    `by_role`：按角色统计的 stage run 数。
    上下文隔离只避免同一会话自判，不代表同一模型不会犯同类错误。
    """
    step_where = "COALESCE(stage,'')<>''"
    run_where = "COALESCE(stage,'')<>''"
    step_params: list = []
    run_params: list = []
    if workflow_id:
        step_where += " AND workflow_id=?"
        run_where += " AND workflow_id=?"
        step_params.append(workflow_id)
        run_params.append(workflow_id)
    step_row = conn.execute(
        f"SELECT COUNT(*) AS n, COUNT(DISTINCT workflow_id) AS w "
        f"FROM workflow_steps WHERE {step_where}", step_params).fetchone()
    run_row = conn.execute(
        f"SELECT COUNT(*) AS n FROM runs WHERE {run_where}", run_params).fetchone()
    by_role = {
        str(r["role_slug"]): int(r["n"])
        for r in conn.execute(
            f"SELECT role_slug, COUNT(*) AS n FROM runs WHERE {run_where} "
            "GROUP BY role_slug ORDER BY role_slug", run_params).fetchall()
    }
    return {
        "decide_steps": int(step_row["n"] or 0),
        "runs": int(run_row["n"] or 0),
        "workflows": int(step_row["w"] or 0),
        "by_role": by_role,
    }


def _delegation_metrics(conn: sqlite3.Connection, wf: dict,
                        steps: list[dict]) -> dict:
    """委派/产物可观测性（#37）。

    - post_approval_artifact_sync：委派的 artifact_step 已通过（产物已落盘但仍需同步）。
    - create_blocked：父 step 角色/创建窗口拒绝的创建尝试（events 账本）。
    - starvation_seconds：仍被治理闸门阻塞的委派累计等待秒数（task_starvation）。
    - request→create latency：已消费请求从登记到创建委派的耗时。
    """
    step_meta = {
        str(s["step_id"]): (s["status"], s.get("ended_at")) for s in steps
    }
    rows = conn.execute(
        "SELECT status, artifact_step_id, created_at FROM tasks "
        "WHERE parent_id=? AND type='delegation' "
        "AND (parent_workflow_id IS NULL OR parent_workflow_id=?)",
        (wf["task_id"], wf["id"])).fetchall()
    total = len(rows)

    def _created_post_approval(row) -> bool:
        status, ended_at = step_meta.get(str(row["artifact_step_id"] or ""), (None, None))
        if status not in ("approved", "skipped"):
            return False
        ended = _parse(ended_at)
        if ended is None:
            return True  # 旧数据没有 ended_at：按 artifact 已通过处理
        created = _parse(row["created_at"])
        return created is not None and created >= ended

    artifact_sync = sum(1 for r in rows if r["artifact_step_id"] and _created_post_approval(r))
    blocked = conn.execute(
        "SELECT COUNT(*) AS n FROM events "
        "WHERE event_type='delegation.create_blocked' AND workflow_id=?",
        (wf["id"],)).fetchone()["n"]
    requests = {"pending": 0, "consumed": 0, "cancelled": 0}
    starvation = 0.0
    max_starvation = 0.0
    latency_total = 0.0
    latency_max = 0.0
    latency_count = 0
    now = datetime.now(timezone.utc).isoformat()
    for r in conn.execute(
            "SELECT s.first_seen_at FROM task_starvation s "
            "JOIN tasks t ON t.id=s.task_id "
            "WHERE t.parent_id=? AND t.type='delegation' "
            "AND t.status NOT IN ('done','closed') "
            "AND (t.parent_workflow_id IS NULL OR t.parent_workflow_id=?)",
            (wf["task_id"], wf["id"])).fetchall():
        age = _seconds(r["first_seen_at"], now)
        starvation += age
        max_starvation = max(max_starvation, age)
    for r in conn.execute(
            "SELECT status, created_at, consumed_at FROM delegation_requests "
            "WHERE workflow_id=?", (wf["id"],)).fetchall():
        status = str(r["status"] or "pending")
        requests[status] = requests.get(status, 0) + 1
        if status == "consumed" and r["consumed_at"]:
            latency = _seconds(r["created_at"], r["consumed_at"])
            latency_total += latency
            latency_max = max(latency_max, latency)
            latency_count += 1
    return {
        "total": total,
        "post_approval_artifact_sync": artifact_sync,
        "create_blocked": int(blocked or 0),
        "requests": requests,
        "starvation_seconds": round(starvation, 1),
        "max_starvation_seconds": round(max_starvation, 1),
        "request_create_latency_seconds": round(latency_total, 1),
        "avg_request_create_seconds": (
            round(latency_total / latency_count, 1) if latency_count else 0.0),
        "max_request_create_seconds": round(latency_max, 1),
    }


def _task_review_counts(conn: sqlite3.Connection,
                        task_id: str | None = None) -> dict:
    """Count human task-level final reviews (approve/reject) from the audit log."""
    sql = "SELECT payload_json FROM audit WHERE action='review'"
    params: tuple = ()
    if task_id is not None:
        sql += " AND task_id=?"
        params = (task_id,)
    total = approved = rejected = 0
    for row in conn.execute(sql, params).fetchall():
        total += 1
        payload = row["payload_json"]
        try:
            data = json.loads(payload) if isinstance(payload, str) else {}
        except (TypeError, ValueError):
            data = {}
        if data.get("approve") is True:
            approved += 1
        elif data.get("approve") is False:
            rejected += 1
    return {"total": total, "approved": approved, "rejected": rejected}


def acceptance_step_metrics(conn: sqlite3.Connection) -> dict:
    """Acceptance-step rollout metrics (#293).

    Returns the share of workflows/tasks whose definition declares an
    ``accepts_task`` step and the number of task-level final reviews. Mirrors
    the dual-path exit condition: watch this share while the task-level review
    remains the fallback.
    """
    from .workflow_common import definition_accepts_task_ids

    rows = conn.execute(
        "SELECT id, task_id, definition_json FROM workflows").fetchall()
    workflow_total = len(rows)
    workflows_with = 0
    tasks: set[str] = set()
    tasks_with: set[str] = set()
    approved = 0
    for row in rows:
        task_id = str(row["task_id"] or "")
        if task_id:
            tasks.add(task_id)
        accepts = definition_accepts_task_ids(
            jloads(row["definition_json"] or "{}", {}))
        if not accepts:
            continue
        workflows_with += 1
        if task_id:
            tasks_with.add(task_id)
        placeholders = ",".join("?" for _ in accepts)
        approved += conn.execute(
            "SELECT COUNT(*) FROM workflow_steps WHERE workflow_id=? "
            f"AND step_id IN ({placeholders}) AND status='approved'",
            (row["id"], *sorted(accepts))).fetchone()[0]
    return {
        "acceptance_step": {
            "workflows_total": workflow_total,
            "workflows_with_acceptance_step": workflows_with,
            "workflow_share": (round(workflows_with / workflow_total, 4)
                               if workflow_total else 0.0),
            "tasks_total": len(tasks),
            "tasks_with_acceptance_step": len(tasks_with),
            "task_share": (round(len(tasks_with) / len(tasks), 4)
                           if tasks else 0.0),
            "acceptance_steps_approved": int(approved or 0),
        },
        "task_level_reviews": _task_review_counts(conn),
    }


def compute(conn: sqlite3.Connection, wid: str) -> dict:
    wf = _workflow(conn, wid)
    if wf is None:
        raise LookupError(wid)
    steps = _steps(conn, wid)
    counts: dict[str, int] = {}
    for s in steps:
        counts[s["status"]] = counts.get(s["status"], 0) + 1
    done = counts.get("approved", 0) + counts.get("skipped", 0)
    now = datetime.now(timezone.utc).isoformat()
    finished_at = (wf.get("finished_at") or wf.get("terminated_at")
                   or (wf.get("updated_at") if wf["status"] != "running" else None))
    end = finished_at or (now if wf["status"] == "running" else wf.get("updated_at"))

    decisions = conn.execute(
        "SELECT step_id, decider_type, decision, latency_seconds FROM decisions "
        "WHERE workflow_id=? ORDER BY created_at, rowid", (wid,)).fetchall()
    human_decisions = [d for d in decisions if d["decider_type"] == "human"]
    rejects = [d for d in decisions if d["decision"] == "reject"]
    human_wait = sum(float(d["latency_seconds"] or 0) for d in human_decisions)
    human_reviews = conn.execute(
        "SELECT COUNT(*) AS n FROM events WHERE task_id=? AND event_type='audit.review'",
        (wf["task_id"],)).fetchone()["n"]
    if human_reviews == 0:
        human_reviews = conn.execute(
            "SELECT COUNT(*) AS n FROM activities WHERE task_id=? AND kind='review'",
            (wf["task_id"],)).fetchone()["n"]

    # Legacy executions predate immutable decision rows. Count the terminal
    # outcome of decision steps so replay metrics don't show a misleading zero.
    recorded_steps = {d["step_id"] for d in decisions}
    legacy_decisions: list[str] = []
    for step in steps:
        if step["kind"] != "decision" or step["step_id"] in recorded_steps:
            continue
        reworks = int(step.get("rework_count") or 0)
        if step["status"] == "approved":
            legacy_decisions.extend(["reject"] * reworks)
            legacy_decisions.append("approve")
        elif step["status"] in ("failed", "rejected"):
            legacy_decisions.extend(["reject"] * max(1, reworks))
    legacy_rejects = len([d for d in legacy_decisions if d == "reject"])
    total_decisions = len(decisions) + len(legacy_decisions)
    total_rejects = len(rejects) + legacy_rejects

    packets = conn.execute(
        "SELECT status, created_at FROM gate_packets WHERE workflow_id=?",
        (wid,)).fetchall()
    pending_wait = sum(
        _seconds(p["created_at"], now) for p in packets
        if p["status"] == "pending_human" and wf["status"] == "running")
    evidence = conn.execute(
        "SELECT COUNT(*) AS n FROM gate_packets WHERE workflow_id=?", (wid,)).fetchone()["n"]

    step_roles = {s["role_slug"] for s in steps if s["role_slug"]}
    excluded_wait = _human_wait_seconds(
        conn, wid, wf, wf.get("created_at"), end)
    duration_seconds = _seconds(wf.get("created_at"), end)
    active_seconds = max(0.0, duration_seconds - excluded_wait)
    from .workflow_common import definition_accepts_task_ids
    accept_ids = sorted(definition_accepts_task_ids(
        jloads(wf.get("definition_json") or "{}", {})))
    step_status = {s["step_id"]: s["status"] for s in steps}
    return {
        "workflow_id": wid,
        "task_id": wf["task_id"],
        "execution_no": wf.get("execution_no") or 1,
        "status": wf["status"],
        "weight": wf.get("weight") or "standard",
        "weight_source": wf.get("weight_source") or "default",
        "created_at": wf.get("created_at"),
        "finished_at": finished_at,
        "duration_seconds": duration_seconds,
        "active_duration_seconds": active_seconds,
        "steps": {
            "total": len(steps),
            "done": done,
            "running": counts.get("running", 0),
            "submitted": counts.get("submitted", 0),
            "failed": counts.get("failed", 0),
            "max_depth": _depth(steps),
            "parallel_roles": len(step_roles),
            "generated_slices": len([s for s in steps if s.get("source_step_id")]),
            "by_status": counts,
        },
        "gates": {
            "total": len([s for s in steps if s["gate"]]),
            "pending": len([s for s in steps
                            if s["gate"] and s["status"] == "submitted"]),
        },
        "decisions": {
            "total": total_decisions,
            "recorded": len(decisions),
            "legacy": len(legacy_decisions),
            "human": len(human_decisions),
            "human_reviews": human_reviews,
            "human_interventions": len(human_decisions) + human_reviews,
            "rejected": total_rejects,
            "pending_human": len([p for p in packets if p["status"] == "pending_human"]),
            "rework_rate": round(total_rejects / total_decisions, 3)
            if total_decisions else 0.0,
        },
        "waiting": {
            # Decision latency is per decision; excluded_seconds is the union
            # of pure human-wait windows inside the workflow wall clock.
            "human_seconds": round(human_wait, 1),
            "pending_human_seconds": round(pending_wait, 1),
            "excluded_seconds": round(excluded_wait, 1),
            "active_seconds": round(active_seconds, 1),
        },
        "evidence": {"packets": evidence},
        "delegations": _delegation_metrics(conn, wf, steps),
        "stage_slot": stage_slot_stats(conn, wid),
        "tokens": _usage(conn, wid, wf["task_id"]),
        "acceptance_step": {
            "declared": bool(accept_ids),
            "step_ids": accept_ids,
            "approved": any(step_status.get(sid) == "approved"
                            for sid in accept_ids),
        },
        "task_level_reviews": _task_review_counts(
            conn, wf["task_id"])["total"],
    }


def planned_graph(conn: sqlite3.Connection, wid: str) -> dict:
    wf = _workflow(conn, wid)
    if wf is None:
        raise LookupError(wid)
    definition = jloads(wf.get("definition_json") or "{}", {})
    nodes = []
    for idx, step in enumerate(definition.get("steps") or definition.get("children") or []):
        sid = str(step.get("id") or step.get("step_id") or f"step_{idx + 1}")
        nodes.append({
            "step_id": sid,
            "title": str(step.get("title") or sid),
            "role_slug": str(step.get("role") or step.get("role_slug") or ""),
            "depends_on": [str(x) for x in (step.get("depends_on") or [])],
            "kind": str(step.get("kind") or "task"),
            "gate": bool(step.get("gate")),
            "decision_authority": str(step.get("decision_authority") or ""),
            "origin": "planned",
        })
    return {"mode": "planned", "workflow_id": wid, "nodes": nodes}


def actual_graph(conn: sqlite3.Connection, wid: str) -> dict:
    wf = _workflow(conn, wid)
    if wf is None:
        raise LookupError(wid)
    nodes = []
    for s in _steps(conn, wid):
        nodes.append({
            "step_id": s["step_id"],
            "title": s["title"],
            "role_slug": s["role_slug"],
            "depends_on": s["depends_on"],
            "kind": s["kind"],
            "gate": s["gate"],
            "decision_authority": s.get("decision_authority") or "",
            "status": s["status"],
            "run_id": s.get("run_id"),
            "cycle_key": s.get("cycle_key"),
            "source_step_id": s.get("source_step_id"),
            "rework_count": s.get("rework_count") or 0,
            "origin": "generated" if s.get("source_step_id") else "actual",
        })
    return {"mode": "actual", "workflow_id": wid, "nodes": nodes}


def graph_diff(conn: sqlite3.Connection, wid: str) -> dict:
    planned = planned_graph(conn, wid)
    actual = actual_graph(conn, wid)
    p = {n["step_id"]: n for n in planned["nodes"]}
    a = {n["step_id"]: n for n in actual["nodes"]}
    changed = []
    for sid, node in p.items():
        if sid not in a:
            continue
        current = a[sid]
        for field in ("title", "role_slug", "gate", "decision_authority"):
            if node.get(field) != current.get(field):
                changed.append({"step_id": sid, "field": field,
                                "planned": node.get(field), "actual": current.get(field)})
    return {
        "mode": "diff",
        "workflow_id": wid,
        "added": [n for sid, n in a.items() if sid not in p],
        "missing": [n for sid, n in p.items() if sid not in a],
        "changed": changed,
    }
