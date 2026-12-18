"""Task knowledge-repo bindings and suggestions (thin adapters)."""
from __future__ import annotations

from fastapi import Depends, Request

from ...deps import Auth, get_auth, get_db, require_human
from ...services.use_cases import tasks as task_use_cases
from ..use_case_adapter import principal_of, runtime_hooks
from ._core import router


@router.get("/{tid}/knowledge-repos")
def get_task_knowledge_repos(tid: str, conn=Depends(get_db),
                             auth: Auth = Depends(get_auth)):
    return task_use_cases.get_task_knowledge_repos(
        conn, principal_of(auth), tid)


@router.post("/{tid}/knowledge-repos/auto")
def reauto_task_knowledge_repos(tid: str, request: Request,
                                conn=Depends(get_db),
                                auth: Auth = Depends(require_human)):
    return task_use_cases.reauto_task_knowledge_repos(
        conn, principal_of(auth), tid,
        hooks=runtime_hooks(request, auth=auth))


@router.post("/{tid}/knowledge-repos/{repo}/accept")
def accept_suggested_repo(tid: str, repo: str, conn=Depends(get_db),
                          auth: Auth = Depends(require_human)):
    return task_use_cases.accept_suggested_repo(
        conn, principal_of(auth), tid, repo)


@router.post("/{tid}/knowledge-repos/{repo}/dismiss")
def dismiss_suggested_repo(tid: str, repo: str, conn=Depends(get_db),
                           auth: Auth = Depends(require_human)):
    return task_use_cases.dismiss_suggested_repo(
        conn, principal_of(auth), tid, repo)
