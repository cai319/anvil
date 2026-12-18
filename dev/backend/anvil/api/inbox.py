"""Inbox endpoints (thin adapters; use cases own permissions + transactions)."""
from __future__ import annotations

from fastapi import APIRouter, Depends

from ..api_models import ContractRouter
from ..deps import Auth, get_db, require_human
from ..schemas import InboxAckIn
from ..services.use_cases import hitl
from .use_case_adapter import principal_of

router = ContractRouter()


@router.get("/inbox")
def get_inbox(conn=Depends(get_db),
              auth: Auth = Depends(require_human)):
    """聚合人类决策点（L1/L2）；L4 仅通知不进入收件箱。"""
    return hitl.get_inbox(conn, principal_of(auth))


@router.post("/inbox/ack")
def ack_inbox_item(body: InboxAckIn,
                   conn=Depends(get_db),
                   auth: Auth = Depends(require_human)):
    """人工确认一条仅通知条目已阅（不唤醒任何角色）。"""
    return hitl.ack_inbox_item(conn, principal_of(auth), body)
