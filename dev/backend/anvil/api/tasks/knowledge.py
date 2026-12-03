"""Task-level knowledge cards."""
from __future__ import annotations

from fastapi import Depends, HTTPException

from ... import services
from ...deps import Auth, get_auth, get_db, require_human
from ...schemas import TaskKnowledgeOut
from ...services import knowledge_quality
from ...services.tasks import ConflictError
from .. import access
from ._core import router


@router.get("/{tid}/knowledge/explain")
def explain_task_knowledge(tid: str, role: str | None = None,
                           conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """解释该任务起始上下文会带哪些知识（检索 scope/绑定/主题卡片）。"""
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
def create_task_knowledge(tid: str, body: dict, conn=Depends(get_db),
                          auth: Auth = Depends(get_auth)):
    is_real_agent = bool(auth.role and auth.role != "human" and not auth.test_bypass)
    if is_real_agent:
        access.assert_task_read(conn, auth, tid)
    participant = (not is_real_agent
                   or services.tasks.is_task_participant(conn, tid, auth.role))
    # Cindy 作为知识收割者可为非参与任务写 proposed 任务知识；不能直接写 active。
    harvester = (is_real_agent and auth.role is not None
                 and services.roles.is_onboarding(conn, auth.role))
    if not participant and not harvester:
        raise HTTPException(status_code=403, detail="agent is not a participant of this task")
    requested_status = body.get("status")
    if not participant:
        if requested_status not in (None, "proposed"):
            raise HTTPException(
                status_code=403,
                detail="knowledge harvester can only create proposed task knowledge")
        status = "proposed"
    else:
        # 显式 API 写入默认 active（任务参与角色共享，无需预审批）；
        # 自动捕获走 experience_capture，显式传 status='proposed'。
        status = str(requested_status or "active")
    try:
        return services.task_knowledge.create(
            conn, tid,
            title=str(body.get("title") or "").strip(),
            tldr=str(body.get("tldr") or "").strip(),
            kind=str(body.get("kind") or ""),
            fields=body.get("fields") or {},
            tags=body.get("tags") or [],
            source_role=auth.role,
            status=status,
        )
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")
    except services.knowledge_card.IncompleteKnowledgeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except services.tasks.ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.post("/{tid}/knowledge/{kid}/approve")
def approve_task_knowledge(tid: str, kid: str, conn=Depends(get_db),
                           auth: Auth = Depends(require_human)):
    """人工批准任务级知识草稿（proposed → active）。"""
    task = services.tasks.get(conn, tid)
    card = services.task_knowledge.get(conn, kid)
    if task is None or card is None or card.get("task_id") != tid:
        raise HTTPException(status_code=404, detail="knowledge not found")
    try:
        return services.task_knowledge.approve(
            conn, kid, actor=auth.role or "human")
    except knowledge_quality.QualityGateError as exc:
        raise HTTPException(status_code=409, detail={
            "message": str(exc), "quality": exc.quality,
        }) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.patch("/{tid}/knowledge/{kid}", response_model=TaskKnowledgeOut)
def update_task_knowledge(tid: str, kid: str, body: dict,
                          conn=Depends(get_db),
                          auth: Auth = Depends(require_human)):
    """人工补全 proposed 任务知识，用于批准或晋升前修订。"""
    task = services.tasks.get(conn, tid)
    card = services.task_knowledge.get(conn, kid)
    if task is None or card is None or card.get("task_id") != tid:
        raise HTTPException(status_code=404, detail="knowledge not found")
    try:
        return services.task_knowledge.update(
            conn, kid, title=body.get("title"), tldr=body.get("tldr"),
            fields=body.get("fields"), tags=body.get("tags"),
            review_at=body.get("review_at"),
            expected_version=body.get("expected_version"),
            actor=auth.role or "human")
    except knowledge_quality.QualityGateError as exc:
        raise HTTPException(status_code=409, detail={
            "message": str(exc), "quality": exc.quality,
        }) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="knowledge not found") from exc
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{tid}/knowledge/{kid}/promote")
def promote_task_knowledge(tid: str, kid: str, body: dict,
                           conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """任务级知识卡 → 主题知识库草稿（人工/角色都可 propose，人工批准生效）。"""
    from ...services import harvest
    card = services.task_knowledge.get(conn, kid)
    if card is None or card.get("task_id") != tid:
        raise HTTPException(status_code=404, detail="knowledge not found")
    repo = str(body.get("repo") or "").strip()
    if not repo:
        raise HTTPException(status_code=422, detail="repo is required")
    is_real_agent = bool(auth.role and auth.role != "human" and not auth.test_bypass)
    if is_real_agent:
        access.assert_task_read(conn, auth, tid)
    if is_real_agent and auth.role != card.get("source_role"):
        raise HTTPException(status_code=403, detail="agent did not author this card")
    try:
        return harvest.task_card_to_repo(
            conn, kid, repo, actor=auth.role or "human", status="proposed")
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="knowledge not found") from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.delete("/{tid}/knowledge/{kid}", status_code=204)
def delete_task_knowledge(tid: str, kid: str, conn=Depends(get_db),
                          auth: Auth = Depends(require_human)):
    if not services.task_knowledge.delete(conn, kid, task_id=tid):
        raise HTTPException(status_code=404, detail="knowledge not found")
    return None
