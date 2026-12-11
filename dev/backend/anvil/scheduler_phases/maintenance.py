"""maintenance phase domain (#191)."""
from __future__ import annotations

from ..services import board as board_service
from ..services import knowledge_completion
from ..services import knowledge_harvest
from ..services import lesson_consolidation


class MaintenancePhases:
    def _reap_revision_drafts(self, conn) -> None:
        board_service.reap_stale_revision_drafts(conn)

    def _reconcile_knowledge_completion(self, conn) -> None:
        knowledge_completion.reconcile(conn)

    def _backfill_knowledge_harvest(self, conn) -> None:
        knowledge_harvest.backfill(conn)

    def _consolidate_lessons(self, conn) -> None:
        lesson_consolidation.consolidate_pool(conn)
