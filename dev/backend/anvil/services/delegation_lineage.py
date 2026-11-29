"""委派血缘校验：修复哪个产物步骤、阻塞哪个步骤（#35）。

血缘语义：
- artifact_step_id：被修复/补交产物的步骤（通常已 approved）；
- blocking_step_id：等待该委派的步骤（默认就是委派创建者所在的父 step）；
- 合法性：artifact 必须是 blocking 的上游依赖，blocking 必须是父 step 自身
  或其后继步骤。这样「修复 S2 产物 → 阻塞 S3」才成立。
"""
from __future__ import annotations

import sqlite3

from ..util import ConflictError


def latest_workflow(conn: sqlite3.Connection, task_id: str) -> dict | None:
    row = conn.execute(
        "SELECT id FROM workflows WHERE task_id=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (task_id,)).fetchone()
    if row is None:
        return None
    from . import workflow_common

    return workflow_common.get_workflow(conn, row["id"])


def get_workflow(conn: sqlite3.Connection, workflow_id: str) -> dict | None:
    from . import workflow_common

    return workflow_common.get_workflow(conn, workflow_id)


def _steps_by_id(wf: dict) -> dict[str, dict]:
    return {str(s["step_id"]): s for s in (wf.get("steps") or [])}


def is_upstream(steps: list[dict], ancestor_id: str, descendant_id: str) -> bool:
    """descendant 是否（经 depends_on 传递地）依赖 ancestor。"""
    by_id = {str(s["step_id"]): s for s in steps}
    target = str(ancestor_id)
    seen: set[str] = set()
    stack = [str(descendant_id)]
    while stack:
        current = stack.pop()
        if current == target:
            return True
        if current in seen:
            continue
        seen.add(current)
        step = by_id.get(current)
        if step is None:
            continue
        stack.extend(str(d) for d in (step.get("depends_on") or []))
    return False


def validate_lineage(
    conn: sqlite3.Connection,
    *,
    task_id: str,
    parent_step_id: str,
    artifact_step_id: str | None = None,
    blocking_step_id: str | None = None,
    workflow_id: str | None = None,
    require_window: bool = False,
) -> dict:
    """校验并解析委派血缘；返回 workflow 与三个 step 行。

    缺步骤抛 LookupError（API 映射 404）；关系非法抛 ConflictError（409）。
    artifact 为空时表示旧版委派，不校验血缘，返回 blocking=None。
    """
    wf = get_workflow(conn, workflow_id) if workflow_id else latest_workflow(
        conn, task_id)
    if wf is None:
        raise LookupError(f"task {task_id} has no workflow")
    steps = wf.get("steps") or []
    by_id = _steps_by_id(wf)
    parent = by_id.get(str(parent_step_id))
    if parent is None:
        raise LookupError(
            f"parent step {parent_step_id} not found in workflow {wf['id']}")
    if require_window and parent.get("status") not in ("pending", "running"):
        raise ConflictError(
            f"parent step {parent_step_id} is {parent.get('status')}: the "
            "delegation creation window has closed")

    if blocking_step_id and not artifact_step_id:
        raise ConflictError(
            "blocking_step_id requires artifact_step_id: declare which "
            "artifact the delegation fixes")
    if not artifact_step_id:
        return {
            "workflow": wf,
            "parent_step": parent,
            "artifact_step": None,
            "blocking_step": None,
            "blocking_step_id": None,
        }

    artifact = by_id.get(str(artifact_step_id))
    if artifact is None:
        raise LookupError(
            f"artifact step {artifact_step_id} not found in workflow {wf['id']}")
    resolved_blocking = str(blocking_step_id or parent_step_id)
    blocking = by_id.get(resolved_blocking)
    if blocking is None:
        raise LookupError(
            f"blocking step {resolved_blocking} not found in workflow {wf['id']}")
    if str(artifact_step_id) == resolved_blocking:
        raise ConflictError(
            f"artifact step and blocking step must differ: "
            f"{artifact_step_id} cannot fix and block itself")
    if not is_upstream(steps, str(artifact_step_id), resolved_blocking):
        raise ConflictError(
            f"artifact step {artifact_step_id} is not upstream of blocking "
            f"step {resolved_blocking}: a delegation can only fix an artifact "
            "that the blocked step depends on")
    if resolved_blocking != str(parent_step_id) and not is_upstream(
            steps, str(parent_step_id), resolved_blocking):
        raise ConflictError(
            f"blocking step {resolved_blocking} must be the parent step "
            f"{parent_step_id} or a downstream step depending on it")
    return {
        "workflow": wf,
        "parent_step": parent,
        "artifact_step": artifact,
        "blocking_step": blocking,
        "blocking_step_id": resolved_blocking,
    }


def lineage_label(artifact_step_id, blocking_step_id) -> str | None:
    """人类可读血缘：「fixes S2 artifact → blocks S3」；标题另行暴露。"""
    if not artifact_step_id or not blocking_step_id:
        return None
    return f"fixes {artifact_step_id} artifact → blocks {blocking_step_id}"
