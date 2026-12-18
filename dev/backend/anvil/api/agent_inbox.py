"""Agent Inbox endpoints (thin adapters, #486)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ..api_models import ContractRouter
from ..deps import Auth, get_auth, get_db
from ..schemas import AgentInboxCommitIn
from ..services.use_cases import agent_inbox as agent_inbox_use_cases
from .cycle_input import reject_legacy_execution_query
from .use_case_adapter import principal_of

router = ContractRouter()


@router.get("/me/inbox")
def check_inbox(request: Request, task_id: str | None = None, limit: int = 30,
                cycle_id: str | None = None,
                slice_id: str | None = None,
                task_wide: bool = False,
                conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    reject_legacy_execution_query(request)
    return agent_inbox_use_cases.check_inbox(
        conn, principal_of(auth), task_id=task_id, limit=limit,
        cycle_id=cycle_id, slice_id=slice_id, task_wide=task_wide)


@router.post("/me/inbox/commit")
def commit_inbox(body: AgentInboxCommitIn, conn=Depends(get_db),
                 auth: Auth = Depends(get_auth)):
    return agent_inbox_use_cases.commit_inbox(
        conn, principal_of(auth), body)
