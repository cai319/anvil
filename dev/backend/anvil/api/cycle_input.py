"""v1.71 #182：HTTP 请求输入拒绝 legacy ``slice_key``。

``cycle_key`` 是唯一公开的 cycle 输入。请求体或查询参数出现 ``slice_key``
时直接 422，并给出稳定的迁移提示；即使同时传了 ``cycle_key`` 也不放行。
"""
from __future__ import annotations

from fastapi import HTTPException, Request

from ..public_contract import LEGACY_CYCLE_INPUT_HINT


def reject_legacy_slice_key(payload: dict | None) -> None:
    """以 422 拒绝请求体里的 legacy ``slice_key``。"""
    if isinstance(payload, dict) and "slice_key" in payload:
        raise HTTPException(status_code=422, detail=LEGACY_CYCLE_INPUT_HINT)


def reject_legacy_slice_key_query(request: Request) -> None:
    """以 422 拒绝查询参数里的 legacy ``slice_key``。"""
    if "slice_key" in request.query_params:
        raise HTTPException(status_code=422, detail=LEGACY_CYCLE_INPUT_HINT)
