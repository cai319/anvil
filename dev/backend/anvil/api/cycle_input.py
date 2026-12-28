"""v1.8x #227：HTTP 请求输入只接受 canonical 执行坐标。

公共请求体/查询参数出现 legacy 名（``slice_key``、``body_step_id``、
``loop_id``、``loop_header_id``、``cycle_key``）时直接 422，并给出稳定的
迁移提示；即使同时传了 canonical 字段也不放行。DB 兼容列与只读回退不受影响。
"""
from __future__ import annotations

from fastapi import HTTPException, Request

from ..public_contract import (
    LEGACY_EXECUTION_INPUTS,
    legacy_execution_input_hint,
)


def reject_legacy_execution_inputs(payload: dict | None) -> None:
    """以 422 拒绝请求体里的 legacy 执行输入。"""
    if not isinstance(payload, dict):
        return
    for name in LEGACY_EXECUTION_INPUTS:
        if name in payload:
            raise HTTPException(
                status_code=422, detail=legacy_execution_input_hint(name))


def reject_legacy_execution_query(request: Request) -> None:
    """以 422 拒绝查询参数里的 legacy 执行输入。"""
    for name in LEGACY_EXECUTION_INPUTS:
        if name in request.query_params:
            raise HTTPException(
                status_code=422, detail=legacy_execution_input_hint(name))


# v1.71 #182 的旧函数名保留给既有调用点，行为升级为全量 legacy 拒绝。
def reject_legacy_slice_key(payload: dict | None) -> None:
    reject_legacy_execution_inputs(payload)


def reject_legacy_slice_key_query(request: Request) -> None:
    reject_legacy_execution_query(request)


def task_cycle_key(conn, task_id: str | None, cycle_id: str | None) -> str | None:
    """Resolve a public ID before using a task store that only holds labels.

    Older static workflows have just a label. Two Loops can reuse that label,
    so never select a run or append a note on an ambiguous projection.
    """
    if cycle_id is None:
        return None
    if not isinstance(cycle_id, str):
        raise HTTPException(status_code=422, detail="cycle_id must be a string")
    rows = conn.execute("""
        SELECT w.task_id, c.cycle_key FROM (
            SELECT workflow_id, cycle_key FROM cycles WHERE cycle_id=?
            UNION ALL
            SELECT workflow_id, cycle_key FROM workflow_slices WHERE cycle_id=?
        ) c LEFT JOIN workflows w ON w.id=c.workflow_id
    """, (cycle_id, cycle_id)).fetchall()
    if rows and (not task_id or any(row[0] != task_id for row in rows)):
        raise HTTPException(status_code=422, detail="invalid cycle_id for this task")
    keys = {row[1] for row in rows if row[1]}
    if rows and len(keys) != 1:
        raise HTTPException(status_code=409, detail="inconsistent cycle coordinates")
    key = keys.pop() if keys else cycle_id
    if task_id:
        scopes = conn.execute("""
            SELECT c.cycle_id FROM cycles c JOIN workflows w ON w.id=c.workflow_id
             WHERE w.task_id=? AND c.cycle_key=?
            UNION
            SELECT s.cycle_id FROM workflow_slices s JOIN workflows w ON w.id=s.workflow_id
             WHERE w.task_id=? AND s.cycle_key=? AND s.cycle_id IS NOT NULL
            LIMIT 2
        """, (task_id, key, task_id, key)).fetchall()
        if len(scopes) > 1:
            raise HTTPException(status_code=409, detail="ambiguous cycle label for this task")
    return key
