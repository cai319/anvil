"""Task knowledge-repo bindings and suggestions."""
from __future__ import annotations

from fastapi import Depends, HTTPException

from ... import services
from ...deps import Auth, get_auth, get_db, require_human
from ...services import ledger, repo_catalog
from ...util import now_iso
from .. import access, events
from ._core import router


def _knowledge_repo_payload(conn, task: dict) -> dict:
    return {
        "task_id": task["id"],
        "locked": bool(task.get("knowledge_repos_locked")),
        "state": task.get("knowledge_binding_state"),
        "repos": task.get("knowledge_repos") or [],
        "scope": services.knowledge_binding.retrieval_scope(conn, task),
    }


@router.get("/{tid}/knowledge-repos")
def get_task_knowledge_repos(tid: str, conn=Depends(get_db),
                             auth: Auth = Depends(get_auth)):
    task = services.tasks.get(conn, tid)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    access.assert_task_read(conn, auth, tid)
    return _knowledge_repo_payload(conn, task)


@router.post("/{tid}/knowledge-repos/auto")
def reauto_task_knowledge_repos(tid: str, conn=Depends(get_db),
                                auth: Auth = Depends(require_human)):
    """人工重新识别：解除锁定并重跑 deterministic 匹配；保留 human/cindy 行。"""
    task = services.tasks.get(conn, tid)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    services.tasks.update_task_fields(
        conn, tid, fields={"knowledge_repos_locked": 0}, touch_updated_at=False)
    conn.commit()
    repo_catalog.invalidate_catalog()
    services.knowledge_binding.auto_bind(conn, services.tasks.get(conn, tid) or task)
    task = services.tasks.get(conn, tid)
    events.publish_task(conn, {"id": tid, "kind": "knowledge-repos"})
    return _knowledge_repo_payload(conn, task)


@router.post("/{tid}/knowledge-repos/{repo}/accept")
def accept_suggested_repo(tid: str, repo: str, conn=Depends(get_db),
                          auth: Auth = Depends(require_human)):
    task = services.tasks.get(conn, tid)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    cur = conn.execute(
        "UPDATE task_knowledge_repos SET status='applied', source='human', updated_at=? "
        "WHERE task_id=? AND repo=? AND status='suggested'",
        (now_iso(), tid, repo))
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="suggestion not found")
    ledger.emit_audit(
        conn, role_slug="human",
        task_id=tid,
        action="task.knowledge_suggestion_accept",
        payload="{}",
        now=now_iso())
    conn.commit()
    return _knowledge_repo_payload(conn, services.tasks.get(conn, tid))


@router.post("/{tid}/knowledge-repos/{repo}/dismiss")
def dismiss_suggested_repo(tid: str, repo: str, conn=Depends(get_db),
                           auth: Auth = Depends(require_human)):
    task = services.tasks.get(conn, tid)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    cur = conn.execute(
        "UPDATE task_knowledge_repos SET status='dismissed', updated_at=? "
        "WHERE task_id=? AND repo=? AND status='suggested'",
        (now_iso(), tid, repo))
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="suggestion not found")
    ledger.emit_audit(
        conn, role_slug="human",
        task_id=tid,
        action="task.knowledge_suggestion_dismiss",
        payload="{}",
        now=now_iso())
    conn.commit()
    return _knowledge_repo_payload(conn, services.tasks.get(conn, tid))
