"""Inbox 端点（信息架构重构）：人的「待我处理」统一入口。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from .. import services
from ..deps import Auth, require_human, get_db

from ..api_models import ContractRouter

router = ContractRouter()


@router.get("/inbox")
def get_inbox(conn=Depends(get_db),
              auth: Auth = Depends(require_human)):
    """聚合人机决策点与仅通知消息。

    ``count`` 只统计需要人类动作的条目；仅通知条目在 ``items`` 中
    ``kind="notification"``，计入 ``notice_count``，可手动「已阅」。
    操作复用现有端点；仅通知的已阅走 ``POST /inbox/ack``。
    """
    return services.inbox.collect(conn)


@router.post("/inbox/ack")
def ack_inbox_item(body: dict,
                   conn=Depends(get_db),
                   auth: Auth = Depends(require_human)):
    """人工确认一条仅通知条目已阅（不唤醒任何角色）。"""
    item_id = str(body.get("item_id") or "").strip()
    todo_id = str(body.get("todo_id") or "").strip() or None
    if not item_id and not todo_id:
        raise HTTPException(
            status_code=400,
            detail="only notification items can be acknowledged")
    try:
        services.inbox.acknowledge(
            conn, item_id, auth.role or "human", todo_id=todo_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "item_id": todo_id or item_id}
