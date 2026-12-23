"""运行时功能开关 API（人类在「工具」页控制）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import config_registry
from ..deps import Auth, get_auth, get_db, require_human
from ..services import features

from ..api_models import ContractRouter

router = ContractRouter()


class FlagUpdate(BaseModel):
    value: bool


@router.get("")
def list_feature_flags(conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    return {"flags": features.list_flags(conn)}


def _flag_not_found(key: str) -> HTTPException:
    """Removed switches explain their migration; unknown keys list the owner."""
    migration = config_registry.REMOVED_FEATURE_KEYS.get(key)
    if migration:
        return HTTPException(status_code=410, detail={
            "error": "feature_flag_removed",
            "key": key,
            "message": migration,
        })
    known = ", ".join(sorted(
        entry.flag_key for entry in config_registry.feature_entries()
        if entry.flag_key))
    return HTTPException(
        status_code=404,
        detail=f"feature flag {key!r} not found; registered flags: {known}")


class FlagGroupUpdate(FlagUpdate):
    keys: list[str] = Field(min_length=1, max_length=64)


@router.put("")
def update_feature_group(body: FlagGroupUpdate, conn=Depends(get_db),
                         auth: Auth = Depends(require_human)):
    try:
        features.set_flags(conn, body.keys, body.value, actor=auth.role or "human")
    except LookupError as exc:
        raise _flag_not_found(str(exc.args[0])) from exc
    return {"flags": features.list_flags(conn)}


@router.put("/{key}")
def update_feature_flag(key: str, body: FlagUpdate,
                        conn=Depends(get_db),
                        auth: Auth = Depends(require_human)):
    try:
        return features.set_flag(
            conn, key, body.value, actor=auth.role or "human")
    except LookupError as exc:
        raise _flag_not_found(key) from exc


@router.delete("/{key}")
def reset_feature_flag(key: str, conn=Depends(get_db),
                       auth: Auth = Depends(require_human)):
    try:
        return features.reset_flag(conn, key, actor=auth.role or "human")
    except LookupError as exc:
        raise _flag_not_found(key) from exc
