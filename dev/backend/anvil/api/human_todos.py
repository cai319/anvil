"""HumanTodo read/acknowledge endpoints (H3/H4).

The todo list is the layer-typed view of "a human needs to act". L1/L2 items
resolve only through their business action; L3 platform-ops items may be
resolved here; L4 notices are acknowledged, never "decided".
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from ..deps import Auth, get_db, require_human
from ..services import human_todos
from ..api_models import ContractRouter

router: APIRouter = ContractRouter()


def _split(value: str | None) -> list[str] | None:
    if not value:
        return None
    items = [part.strip() for part in str(value).split(",") if part.strip()]
    return items or None


@router.get("/human-todos")
def list_human_todos(kind: str | None = None, state: str | None = None,
                     task_id: str | None = None, overdue: bool = False,
                     conn=Depends(get_db),
                     auth: Auth = Depends(require_human)):
    """List human todos, defaulting to open, with kind/state/task/SLA filters."""
    try:
        todos = human_todos.list_todos(
            conn, kinds=_split(kind), states=_split(state) or ["open"],
            task_id=task_id, overdue=overdue)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    items = [todo.as_dict() for todo in todos]
    return {"count": len(items), "items": items}


@router.get("/human-todos/{todo_id}")
def get_human_todo(todo_id: str, conn=Depends(get_db),
                   auth: Auth = Depends(require_human)):
    todo = human_todos.get(conn, todo_id)
    if todo is None:
        raise HTTPException(status_code=404, detail="human todo not found")
    return todo.as_dict()


@router.post("/human-todos/{todo_id}/resolve")
def resolve_human_todo(todo_id: str, body: dict | None = None,
                       conn=Depends(get_db),
                       auth: Auth = Depends(require_human)):
    """Resolve an L3 platform-ops todo; L1/L2/L4 must use their own action."""
    todo = human_todos.get(conn, todo_id)
    if todo is None:
        raise HTTPException(status_code=404, detail="human todo not found")
    if todo.kind is human_todos.HumanTodoKind.L4_NOTICE:
        raise HTTPException(
            status_code=409,
            detail="l4_notice todos are acknowledged via /human-todos/{id}/ack")
    if todo.kind is not human_todos.HumanTodoKind.L3_OPS:
        raise HTTPException(
            status_code=409,
            detail=f"{todo.kind.value} todos resolve through their business "
            "action, not directly")
    note = str((body or {}).get("note") or "") or None
    resolved = human_todos.resolve(
        conn, todo.id, by=auth.role or "human", note=note)
    conn.commit()
    return resolved.as_dict()


@router.post("/human-todos/{todo_id}/dismiss")
def dismiss_human_todo(todo_id: str, body: dict | None = None,
                       conn=Depends(get_db),
                       auth: Auth = Depends(require_human)):
    """Dismiss an open blocker-escalation todo (L2/L3 ``blocker:escalate``).

    Other L1/L2/L4 todos still require their own business action.
    """
    from ..services import blocker_escalation

    todo = human_todos.get(conn, todo_id)
    if todo is None:
        raise HTTPException(status_code=404, detail="human todo not found")
    if (todo.source != blocker_escalation.PROVENANCE
            or todo.object_type != blocker_escalation.OBJECT_TYPE
            or todo.action != blocker_escalation.ACTION):
        raise HTTPException(
            status_code=409,
            detail="only blocker escalation todos can be dismissed")
    note = str((body or {}).get("note") or "") or "human_dismissed"
    try:
        blocker_escalation.resolve_escalation_todo(
            conn, todo.id, by=auth.role or "human", note=note)
    except LookupError as exc:
        raise HTTPException(
            status_code=404, detail="human todo not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    conn.commit()
    return human_todos.get(conn, todo.id).as_dict()


@router.post("/human-todos/{todo_id}/ack")
def ack_human_todo(todo_id: str, conn=Depends(get_db),
                   auth: Auth = Depends(require_human)):
    """Acknowledge an L4 notice (resolves it); other kinds are a 409."""
    try:
        todo = human_todos.ack(conn, todo_id, by=auth.role or "human")
    except LookupError as exc:
        raise HTTPException(
            status_code=404, detail="human todo not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    conn.commit()
    return {"ok": True, "id": todo.id, "state": todo.state.value}
