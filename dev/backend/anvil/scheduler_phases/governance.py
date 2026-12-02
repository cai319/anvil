"""governance phase domain (#191)."""
from __future__ import annotations

from ..services import governance


class GovernancePhases:
    def _governance_tick(self, conn) -> None:
        governance.tick(conn, dispatch=True, plans_only=True)
