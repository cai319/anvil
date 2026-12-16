"""maintenance phase domain (#191)."""
from __future__ import annotations

import logging

from .. import config
from ..services import board as board_service
from ..services import knowledge_completion
from ..services import knowledge_harvest
from ..services import lesson_consolidation

logger = logging.getLogger("anvil.scheduler")


class MaintenancePhases:
    def _reap_revision_drafts(self, conn) -> None:
        board_service.reap_stale_revision_drafts(conn)

    def _reconcile_knowledge_completion(self, conn) -> None:
        knowledge_completion.reconcile(conn)

    def _backfill_knowledge_harvest(self, conn) -> None:
        knowledge_harvest.backfill(conn)

    def _consolidate_lessons(self, conn) -> None:
        lesson_consolidation.consolidate_pool(conn)

    def _history_retention(self, conn) -> None:
        """#452: prune expired history/orphans on its own maintenance cadence."""
        if not config.HISTORY_RETENTION_ENABLED:
            return
        from ..services import history_retention

        db_path = getattr(self, "db_path", None)
        checkpointer = getattr(
            getattr(self, "orchestrator", None), "checkpointer", None)
        graph_path = history_retention.resolve_graph_db_path(
            db_path, checkpointer=checkpointer,
            graph_db_path=getattr(self, "graph_db_path", None))
        history_retention.register_graph_db_path(db_path, graph_path)
        result = history_retention.prune(
            conn, db_path=db_path, graph_db_path=graph_path)
        changed = any(
            int(result.get(key) or 0) > 0 for key in (
                "events", "audit", "leases", "lesson_retrieval_events",
                "run_deliveries", "background_jobs",
                "checkpoints", "writes", "task_workspaces", "run_homes",
                "role_logs", "sandbox_jobs", "sandbox_instances", "backups"))
        if changed:
            logger.info(
                "history retention events=%s audit=%s leases=%s "
                "lesson_retrieval_events=%s run_deliveries=%s "
                "background_jobs=%s checkpoints=%s writes=%s "
                "workspaces=%s run_homes=%s role_logs=%s sandbox=%s/%s "
                "backups=%s",
                result.get("events"), result.get("audit"),
                result.get("leases"), result.get("lesson_retrieval_events"),
                result.get("run_deliveries"), result.get("background_jobs"),
                result.get("checkpoints"), result.get("writes"),
                result.get("task_workspaces"), result.get("run_homes"),
                result.get("role_logs"), result.get("sandbox_jobs"),
                result.get("sandbox_instances"), result.get("backups"))
