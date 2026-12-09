"""Task deliverable read model and explicit CRUD."""
from __future__ import annotations

import os

from fastapi import Depends, HTTPException
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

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


@router.get("/{tid}/deliverables/completeness")
def get_deliverable_completeness(tid: str, conn=Depends(get_db),
                                 auth: Auth = Depends(get_auth)):
    """Release gate read model: required categories, covered refs, missing/stale."""
    access.assert_task_read(conn, auth, tid)
    if services.tasks.get(conn, tid) is None:
        raise HTTPException(status_code=404, detail="task not found")
    return deliverables.completeness(conn, tid)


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
            created_by=auth.role,
            deliverable_category=body.deliverable_category)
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


@router.get("/{tid}/deliverables/{did}/entries")
def list_deliverable_entries(tid: str, did: str, limit: int = 500,
                             conn=Depends(get_db),
                             auth: Auth = Depends(get_auth)):
    """Directory index for an artifact deliverable (read-only, bounded)."""
    access.assert_task_read(conn, auth, tid)
    try:
        return deliverables.list_entries(conn, tid, did, limit=limit)
    except LookupError:
        raise HTTPException(status_code=404, detail="deliverable not found")
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="directory not found")
    except deliverables.DeliverablePathError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/{tid}/deliverables/{did}/archive")
def download_deliverable_archive(tid: str, did: str, conn=Depends(get_db),
                                 auth: Auth = Depends(get_auth)):
    """Download an artifact directory as a zip; root-validated and temp-deleted."""
    access.assert_task_read(conn, auth, tid)
    try:
        path, name = deliverables.archive_directory(conn, tid, did)
    except LookupError:
        raise HTTPException(status_code=404, detail="deliverable not found")
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="directory not found")
    except deliverables.DeliverablePathError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return FileResponse(
        path, media_type="application/zip", filename=name,
        background=BackgroundTask(os.unlink, path))
