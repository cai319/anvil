"""Task timeline, activities, diff, config snapshot and bid views."""
from __future__ import annotations

from fastapi import Depends, HTTPException, Query

from ... import services
from ...deps import Auth, get_auth, get_db
from ...schemas import TimelinePageOut
from .. import access
from ._core import router


@router.get("/{tid}/timeline", response_model=TimelinePageOut,
            response_model_exclude_unset=True)
def task_timeline(tid: str, limit: int = Query(50, ge=1, le=200),
                  cursor: str | None = None,
                  after_id: str | None = Query(
                      default=None,
                      description="incremental anchor: row key or continuation cursor (#450)"),
                  conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """任务会话时间线（游标分页/增量）：默认最近一页，可向更早加载或按 after_id 取增量。"""
    if services.tasks.get(conn, tid) is None:
        raise HTTPException(status_code=404, detail="task not found")
    access.assert_task_read(conn, auth, tid)
    try:
        return services.tasks.timeline_page(
            conn, tid, limit=limit, cursor=cursor, after_id=after_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.get("/{tid}/activities")
def task_activities(tid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """任务活动事件（评论 / @提及 / run 迁移）。"""
    if services.tasks.get(conn, tid) is None:
        raise HTTPException(status_code=404, detail="task not found")
    access.assert_task_read(conn, auth, tid)
    return services.tasks.list_activities(conn, tid)


@router.get("/{tid}/diff")
def task_diff(tid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """任务当前改动 + 越界文件（前端 diff 折叠区）。"""
    if services.tasks.get(conn, tid) is None:
        raise HTTPException(status_code=404, detail="task not found")
    access.assert_task_read(conn, auth, tid)
    try:
        return services.tasks.task_diff(conn, tid)
    except LookupError:
        raise HTTPException(status_code=404, detail="task not found")


@router.get("/{tid}/config-snapshot")
def task_config_snapshot(tid: str, conn=Depends(get_db),
                         auth: Auth = Depends(get_auth)):
    if services.tasks.get(conn, tid) is None:
        raise HTTPException(status_code=404, detail="task not found")
    access.assert_task_read(conn, auth, tid)
    payload = services.tasks.task_config_snapshot(conn, tid)
    if access.is_agent(auth):
        # 角色 system_prompt 属于角色私有配置；任务快照只保留执行所需字段。
        snapshot = payload.get("snapshot")
        if isinstance(snapshot, dict):
            for key in ("projection", "effective"):
                block = snapshot.get(key)
                if isinstance(block, dict):
                    block.pop("system_prompt", None)
    return payload


@router.get("/{tid}/bids")
def task_bids(tid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """认领出价记录（score 策略为 v2；先到先得模式下为空）。"""
    if services.tasks.get(conn, tid) is None:
        raise HTTPException(status_code=404, detail="task not found")
    access.assert_task_read(conn, auth, tid)
    return []
