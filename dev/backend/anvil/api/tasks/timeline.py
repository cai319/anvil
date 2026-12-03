"""Task timeline, activities, diff, config snapshot and bid views."""
from __future__ import annotations

from fastapi import Depends, HTTPException

from ... import services
from ...deps import Auth, get_auth, get_db
from ...schemas import TimelineEventOut
from .. import access
from ._core import router


@router.get("/{tid}/timeline", response_model=list[TimelineEventOut])
def task_timeline(tid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """任务会话时间线：多角色交互流（认领/提交/评审/评论/运行生命周期）。"""
    if services.tasks.get(conn, tid) is None:
        raise HTTPException(status_code=404, detail="task not found")
    access.assert_task_read(conn, auth, tid)
    return services.tasks.timeline(conn, tid)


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
