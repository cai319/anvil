"""dispatch phase domain (#191)."""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timedelta, timezone

from ..services import dispatch as dispatch_service

logger = logging.getLogger("anvil.scheduler")


class DispatchPhases:
    def _resolve_dispatch_returns(self, conn) -> None:
        dispatch_service.resolve_dispatch_returns(
            conn, lambda rid, ev: self._pump(rid, ev))

    def _resolve_context_returns(self, conn) -> None:
        dispatch_service.resolve_context_returns(
            conn, lambda rid, ev: self._pump(rid, ev))

    def _retry_dispatch_notifications(self, conn) -> None:
        """补投派遣完成通知：target task done 但 result_notified_at 仍为空。"""
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat()
        rows = conn.execute(
            "SELECT d.* FROM task_dispatches d JOIN tasks t ON t.id=d.target_task_id "
            "WHERE d.result_notified_at IS NULL AND t.status='done' "
            "AND COALESCE(d.updated_at, d.created_at) < ? "
            "ORDER BY COALESCE(d.updated_at, d.created_at) LIMIT 20",
            (cutoff,)).fetchall()
        for row in rows:
            try:
                dispatch_service.retry_completed_notification(conn, dict(row))
                conn.commit()
            except Exception:  # noqa: BLE001 —— 单条通知失败下次重试
                logger.exception("dispatch notification retry failed id=%s", row["id"])
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass

