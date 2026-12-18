"""Task-level knowledge cards (thin adapters)."""
from __future__ import annotations

from fastapi import Depends, HTTPException

from ... import services
from ...deps import Auth, get_auth, get_db, require_human
from ...schemas import (
    TaskKnowledgeCreateIn, TaskKnowledgeOut, TaskKnowledgePromoteIn,
    TaskKnowledgeUpdateIn,
)
from ...services.use_cases import tasks as task_use_cases
from .. import access
from ..use_case_adapter import principal_of
from ._core import router


@router.get("/{tid}/knowledge/explain")
def explain_task_knowledge(tid: str, role: str | None = None,
                           conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    task = services.tasks.get(conn, tid)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    access.assert_task_read(conn, auth, tid)
    is_real_agent = bool(auth.role and auth.role != "human" and not auth.test_bypass)
    if is_real_agent and role and role != auth.role:
        raise HTTPException(
            status_code=403, detail="agent can only explain its own role context")
    try:
        return services.context_explain.explain_task(
            conn, tid, role=role or (auth.role if is_real_agent else None))
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")


@router.get("/{tid}/knowledge", response_model=list[TaskKnowledgeOut])
def list_task_knowledge(tid: str, include_subtasks: bool = False, deep: bool = False,
                        conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    task = services.tasks.get(conn, tid)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    access.assert_task_read(conn, auth, tid)
    try:
        return services.task_knowledge.list_for_task(
            conn, tid, include_subtasks=include_subtasks, deep=deep)
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")


@router.post("/{tid}/knowledge", status_code=201, response_model=TaskKnowledgeOut)
def create_task_knowledge(tid: str, body: TaskKnowledgeCreateIn,
                          conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    return task_use_cases.create_task_knowledge(
        conn, principal_of(auth), tid, body)


@router.post("/{tid}/knowledge/{kid}/approve")
def approve_task_knowledge(tid: str, kid: str, conn=Depends(get_db),
                           auth: Auth = Depends(require_human)):
    return task_use_cases.approve_task_knowledge(
        conn, principal_of(auth), tid, kid)


@router.patch("/{tid}/knowledge/{kid}", response_model=TaskKnowledgeOut)
def update_task_knowledge(tid: str, kid: str, body: TaskKnowledgeUpdateIn,
                          conn=Depends(get_db),
                          auth: Auth = Depends(require_human)):
    return task_use_cases.update_task_knowledge(
        conn, principal_of(auth), tid, kid, body)


@router.post("/{tid}/knowledge/{kid}/promote")
def promote_task_knowledge(tid: str, kid: str, body: TaskKnowledgePromoteIn,
                           conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    return task_use_cases.promote_task_knowledge(
        conn, principal_of(auth), tid, kid, body)


@router.delete("/{tid}/knowledge/{kid}", status_code=204)
def delete_task_knowledge(tid: str, kid: str, conn=Depends(get_db),
                          auth: Auth = Depends(require_human)):
    task_use_cases.delete_task_knowledge(conn, principal_of(auth), tid, kid)
    return None
