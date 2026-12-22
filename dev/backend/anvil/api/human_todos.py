"""HumanTodo HTTP endpoints (thin adapters; use cases own transactions)."""
from __future__ import annotations

from fastapi import APIRouter, Depends

from ..api_models import ContractRouter
from ..deps import Auth, get_db, require_human
from ..schemas import HumanTodoDismissIn, HumanTodoRecoverIn, HumanTodoResolveIn
from ..services.use_cases import hitl
from .use_case_adapter import principal_of

router: APIRouter = ContractRouter()


@router.get("/human-todos")
def list_human_todos(kind: str | None = None, state: str | None = None,
                     task_id: str | None = None, overdue: bool = False,
                     conn=Depends(get_db),
                     auth: Auth = Depends(require_human)):
    """List human todos, defaulting to open, with kind/state/task/SLA filters."""
    return hitl.list_human_todos(
        conn, principal_of(auth), kind=kind, state=state,
        task_id=task_id, overdue=overdue)


@router.get("/human-todos/{todo_id}")
def get_human_todo(todo_id: str, conn=Depends(get_db),
                   auth: Auth = Depends(require_human)):
    return hitl.get_human_todo(conn, principal_of(auth), todo_id)


@router.post("/human-todos/{todo_id}/resolve")
def resolve_human_todo(todo_id: str, body: HumanTodoResolveIn | None = None,
                       conn=Depends(get_db),
                       auth: Auth = Depends(require_human)):
    """Resolve an L3 platform-ops todo; L1/L2/L4 use their own action."""
    return hitl.resolve_human_todo(
        conn, principal_of(auth), todo_id, body)


@router.post("/human-todos/{todo_id}/recover")
def recover_human_todo(todo_id: str, body: HumanTodoRecoverIn,
                       conn=Depends(get_db),
                       auth: Auth = Depends(require_human)):
    """对仍然有效的步骤失败待办执行一次人工恢复，返回最新待办。"""
    return hitl.recover_human_todo(conn, principal_of(auth), todo_id, body)


@router.post("/human-todos/{todo_id}/dismiss")
def dismiss_human_todo(todo_id: str, body: HumanTodoDismissIn | None = None,
                       conn=Depends(get_db),
                       auth: Auth = Depends(require_human)):
    """Dismiss an open blocker-escalation todo (L2/L3 ``blocker:escalate``)."""
    return hitl.dismiss_human_todo(
        conn, principal_of(auth), todo_id, body)


@router.post("/human-todos/{todo_id}/ack")
def ack_human_todo(todo_id: str, conn=Depends(get_db),
                   auth: Auth = Depends(require_human)):
    """Acknowledge an L4 notice (resolves it); other kinds are a 409."""
    return hitl.ack_human_todo(conn, principal_of(auth), todo_id)
