"""finalize phase domain (#191)."""
from __future__ import annotations

import logging
import sqlite3

from ..services import workflow as workflow_service

logger = logging.getLogger("anvil.scheduler")


class FinalizePhases:
    def _finalize_ready_tasks(self, conn) -> None:
        """兜底：workflow 已 done 但 task 仍在 in_progress 时重试进入最终评审。"""
        rows = conn.execute(
            "SELECT DISTINCT w.task_id FROM workflows w "
            "JOIN tasks t ON t.id=w.task_id "
            "WHERE w.status='done' AND t.status IN ('in_progress','todo') "
            "AND t.review_rejected_at IS NULL"
        ).fetchall()
        for row in rows:
            try:
                workflow_service.finalize_task_review_if_ready(
                    conn, row["task_id"])
            except Exception:  # noqa: BLE001 —— 单个 task 异常不阻断
                logger.exception(
                    "finalize ready task failed task=%s", row["task_id"])
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass

