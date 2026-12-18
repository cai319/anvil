"""Shared task router instances and thin adapter helpers."""
from __future__ import annotations

from fastapi import APIRouter

from ... import services
from ...api_models import ContractRouter
from ...deps import Auth
from .. import access

router = ContractRouter()
# 请求消费端点挂在 /api/v1 下，父 step 角色只需请求 id 即可一条命令创建委派。
delegation_request_router = APIRouter()


def _assert_session_task(conn, auth: Auth, tid: str) -> None:
    """运行级会话只能操作自己绑定/参与的任务。"""
    access.assert_task_read(conn, auth, tid)


def _strip_leading_mentions(conn, message: str, targets) -> str:
    """Strip a leading run of @mentions matching any recipient."""
    names = [str(target) for target in targets if target]
    if not names:
        return message
    return services.mentions.strip_leading_mentions(conn, message, names)


def _strip_leading_mention(conn, message: str, target: str) -> str:
    """Single-target compatibility wrapper around the multi-recipient helper."""
    return _strip_leading_mentions(conn, message, [target])
