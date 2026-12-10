"""reconcile phase domain (#191)."""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone

from .. import config
from ..util import now_iso

logger = logging.getLogger("anvil.scheduler")


class ReconcilePhases:
    def _mention_delivery(self, conn: sqlite3.Connection) -> None:
        """v1.84 mention outbox: wake due deliveries, retry with backoff.

        Retry budget exhaustion marks the delivery ``undeliverable`` and floats
        an L3 ops HumanTodo.  Human deliveries are left to the human inbox.
        """
        from ..services import mentions

        try:
            report = mentions.process_due(
                conn, orchestrator=self.orchestrator, db_path=self.db_path)
        except sqlite3.OperationalError:
            # Pre-migration database: the additive table is created on startup.
            return
        if report["attempted"]:
            logger.info(
                "mention delivery attempted=%s woken=%s retried=%s undeliverable=%s",
                report["attempted"], report["woken"], report["retried"],
                report["undeliverable"])

    def _cleanup_workspaces(self, conn: sqlite3.Connection) -> None:
        """每天清理一次过期 task workspace；跳过 active/busy 槽。"""
        if not config.TASK_WORKSPACE_ENABLED or not config.TASK_WORKSPACE_CLEANUP_ENABLED:
            return
        today = datetime.now(timezone.utc).date().isoformat()
        row = conn.execute(
            "SELECT value FROM settings WHERE key='workspace.cleanup_date'").fetchone()
        if row is not None and row["value"] == today:
            return
        from ..services import task_workspace
        result = task_workspace.cleanup_stale(conn)
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            ("workspace.cleanup_date", today, now_iso()),
        )
        conn.commit()
        if result.get("removed"):
            logger.info("workspace cleanup removed=%s skipped=%s",
                        len(result["removed"]), len(result["skipped"]))

    def _cleanup_sandbox(self, conn: sqlite3.Connection) -> None:
        """每天清理一次过期沙箱作业/实例目录（保留 DB 元数据与 evidence）。"""
        today = datetime.now(timezone.utc).date().isoformat()
        row = conn.execute(
            "SELECT value FROM settings WHERE key='sandbox.cleanup_date'").fetchone()
        if row is not None and row["value"] == today:
            return
        from ..services import sandbox as sandbox_service
        result = sandbox_service.cleanup_orphans(conn)
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            ("sandbox.cleanup_date", today, now_iso()),
        )
        conn.commit()
        if result.get("jobs") or result.get("instances"):
            logger.info("sandbox cleanup jobs=%s instances=%s",
                        result.get("jobs"), result.get("instances"))

    def _self_heal(self, conn) -> None:
        """H7: repair safe platform states, route risky ones to ``l3_ops``.

        Gated by ``HITL_SELF_HEAL_ENABLED`` (default off). The phase commits
        normally; ``self_heal`` never commits on its own. Safe classes are
        capped per tick; risky classes are never auto-advanced.
        """
        if not config.HITL_SELF_HEAL_ENABLED:
            return
        from ..services import reconcile as reconcile_service
        result = reconcile_service.self_heal(
            conn, limit=config.HITL_SELF_HEAL_MAX_PER_TICK)
        if result["repaired"] or result["ops_created"]:
            logger.info(
                "self-heal repaired=%s ops_created=%s capped=%s failed=%s",
                result["repaired"], result["ops_created"],
                result["capped"], result["failures"])

    def _human_todo_sync(self, conn) -> None:
        """H4: materialize HumanTodos from the authoritative predicates.

        The inbox read path no longer syncs; this phase is the single writer,
        gated by ``HUMAN_TODO_WRITE`` (a no-op shadow pass when off).
        ``HUMAN_TODO_SHADOW`` additionally compares the derived set with the
        legacy collectors so drift is visible in logs before flipping flags.
        """
        from ..services import child_handoff, human_todos

        # Repair submitted delegation handoffs that never reached a publisher
        # (e.g. rows written while the old code routed them to the human inbox).
        ensured = child_handoff.reconcile(conn)
        if ensured:
            logger.info("child handoff wakes ensured=%s", ensured)

        if config.HUMAN_TODO_SHADOW:
            shadow = human_todos.reconcile_shadow(conn)
            differences = shadow["differences"]
            counts = shadow["counts"]
            if (differences["missing_in_todos"]["count"]
                    or differences["missing_in_inbox"]["count"]
                    or counts["unmapped"]):
                logger.warning(
                    "human todo shadow drift derived=%s inbox=%s match=%s "
                    "missing_in_todos=%s missing_in_inbox=%s l3_excluded=%s "
                    "unmapped=%s samples=%s/%s",
                    shadow["derived_count"], shadow["inbox_count"],
                    shadow["match_count"],
                    differences["missing_in_todos"]["count"],
                    differences["missing_in_inbox"]["count"],
                    counts["l3_excluded"], counts["unmapped"],
                    differences["missing_in_todos"]["samples"][:5],
                    differences["missing_in_inbox"]["samples"][:5])

        if not config.HUMAN_TODO_WRITE:
            return

        report = human_todos.sync(conn)
        if report.get("created") or report.get("resolved") or report.get(
                "expired") or report.get("superseded"):
            logger.info(
                "human todo sync derived=%s created=%s updated=%s resolved=%s "
                "expired=%s superseded=%s",
                report["derived"], report["created"], report["updated"],
                report["resolved"], report["expired"], report["superseded"])

    def _hitl_sla(self, conn) -> None:
        """H11: compute overdue todos and emit one reminder per todo per day.

        Never changes todo state, never creates an L1/L2 decision. Gated by
        ``HITL_SLA_ENABLED`` (default on); a no-op when no todos exist.
        """
        if not config.HITL_SLA_ENABLED:
            return
        from ..services import hitl_metrics
        result = hitl_metrics.mark_overdue(conn)
        if result["reminders"]:
            logger.info("hitl sla overdue=%s reminders=%s by_kind=%s",
                        result["overdue"], result["reminders"],
                        result["overdue_by_kind"])

    def _reconcile(self, conn) -> None:
        """对账 phase：稳态只读（v1.70 P2-1 / #164）。

        先做只读的状态漂移检测；稳态（无漂移）时不写任何行，也不重新 pump 图。
        真实漂移默认只记录日志，由 human 通过 ``/system/reconcile/repair`` 的
        ``state_drift`` 动作显式修复。``SCHEDULER_RECONCILE_AUTO_REPAIR`` 可临时
        恢复旧版 tick 内自动修复（保留一个 release）。
        """
        from ..services import reconcile as reconcile_service

        drift = reconcile_service.detect_state_drift(conn)
        if not drift:
            return
        if not config.SCHEDULER_RECONCILE_AUTO_REPAIR:
            logger.warning(
                "reconcile detected %d state drift row(s); repair requires "
                "explicit human action (POST /system/reconcile/repair "
                "action=state_drift): %s",
                len(drift),
                ", ".join(f"{r['run_id']}:{r['kind']}" for r in drift[:10]))
            return
        # 旧路径（默认关闭）：tick 内自动修复，保留一个 release 便于回退。
        for r in drift:
            kind = r["kind"]
            if kind == reconcile_service.STATE_DRIFT_TASK_IN_REVIEW_RUN_OPEN:
                self._pump(r["run_id"], "submit")
            elif kind == reconcile_service.STATE_DRIFT_TASK_DONE_RUN_REVIEWING:
                try:
                    self.orchestrator.resume_review(
                        self.db_path, r["run_id"], True)
                except Exception:  # noqa: BLE001
                    logger.exception(
                        "scheduler resume_review failed run=%s", r["run_id"])
            elif kind == reconcile_service.STATE_DRIFT_TASK_REOPENED_RUN_REVIEWING:
                try:
                    self.orchestrator.resume_review(
                        self.db_path, r["run_id"], False)
                except Exception:  # noqa: BLE001
                    logger.exception(
                        "scheduler resume_review failed run=%s", r["run_id"])

