"""Auto-heal scheduler phase domain (v1.87.3 follow-up)."""
from __future__ import annotations

import logging

logger = logging.getLogger("anvil.scheduler")


class AutohealPhases:
    def _autoheal(self, conn) -> None:
        from .. import config
        from ..services import autoheal

        if not getattr(config, "AUTO_HEAL_ENABLED", True):
            return
        report = autoheal.run(conn)
        if report.get("actions"):
            logger.info(
                "autoheal actions=%s stale_cards=%s provider_steps=%s idle_runs=%s",
                report["actions"],
                len(report["stale_cards"]["resolved"]),
                len(report["provider_steps"]["requeued"]),
                report["idle_runs"]["reaped"])
