"""Task deliverable read model and explicit CRUD."""
from __future__ import annotations

from fastapi import Depends, HTTPException
from fastapi.responses import FileResponse

from ... import services
from ...deps import Auth, get_auth, get_db
from ...schemas import DeliverableIn, DeliverablePatch
from ...services import deliverables
from .. import access
from ._core import router


@router.get("/{tid}/deliverables")
def get_task_deliverables(tid: str, conn=Depends(get_db),
                          auth: Auth = Depends(get_auth)):
    """任务交付件读模型：聚合当前执行步骤证据里的 file/artifact/url。"""
    access.assert_task_read(conn, auth, tid)
    if services.tasks.get(conn, tid) is None:
        raise HTTPException(status_code=404, detail="task not found")
    return deliverables.read_model(conn, tid)


@router.post("/{tid}/deliverables", status_code=201)
def create_task_deliverable(tid: str, body: DeliverableIn,
                            conn=Depends(get_db),
                            auth: Auth = Depends(get_auth)):
    """显式登记交付件；human 或任务参与角色可写。"""
    access.assert_task_read(conn, auth, tid)
    if services.tasks.get(conn, tid) is None:
        raise HTTPException(status_code=404, detail="task not found")
    try:
        return deliverables.create_explicit(
            conn, tid, kind=body.kind, title=body.title,
            description=body.description, ref=body.ref,
            step_id=body.step_id, finding_id=body.finding_id,
            created_by=auth.role)
    except deliverables.DeliverableConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.patch("/{tid}/deliverables/{did}")
def update_task_deliverable(tid: str, did: str, body: DeliverablePatch,
                            conn=Depends(get_db),
                            auth: Auth = Depends(get_auth)):
    """修改显式登记交付件；自动聚合条目只读，返回 404。"""
    access.assert_task_read(conn, auth, tid)
    if services.tasks.get(conn, tid) is None:
        raise HTTPException(status_code=404, detail="task not found")
    try:
        return deliverables.update_explicit(
            conn, tid, did, body.model_dump(exclude_unset=True))
    except LookupError:
        raise HTTPException(status_code=404, detail="deliverable not found")
    except deliverables.DeliverableConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.delete("/{tid}/deliverables/{did}", status_code=204)
def delete_task_deliverable(tid: str, did: str, conn=Depends(get_db),
                            auth: Auth = Depends(get_auth)):
    """删除显式登记交付件；自动聚合条目只读，返回 404。"""
    access.assert_task_read(conn, auth, tid)
    if services.tasks.get(conn, tid) is None:
        raise HTTPException(status_code=404, detail="task not found")
    try:
        deliverables.delete_explicit(conn, tid, did)
    except LookupError:
        raise HTTPException(status_code=404, detail="deliverable not found")


@router.get("/{tid}/deliverables/{did}/file")
def get_task_deliverable_file(tid: str, did: str, conn=Depends(get_db),
                              auth: Auth = Depends(get_auth)):
    """鉴权打开 file 类交付件；路径必须落在任务工作区/repo/agent 允许根内。"""
    access.assert_task_read(conn, auth, tid)
    if services.tasks.get(conn, tid) is None:
        raise HTTPException(status_code=404, detail="task not found")
    try:
        path = deliverables.resolve_file(conn, tid, did)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="deliverable file not found")
    except deliverables.DeliverablePathError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except LookupError:
        raise HTTPException(status_code=404, detail="deliverable not found")
    return FileResponse(path)
