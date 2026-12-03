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
