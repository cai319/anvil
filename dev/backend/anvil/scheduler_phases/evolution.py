"""evolution phase domain (#191)."""
from __future__ import annotations

from .. import config
from .. import run_status


class EvolutionPhases:
    def _rsi_dispatch(self, conn) -> None:
        from ..services import operations
        from ..services import rsi as rsi_service
        if not rsi_service.enabled() or operations.cycles_stopped(conn):
            return
        # Only runs that actually occupy execution resources count toward the
        # RSI cap. Suspended runs (including 35 parked task sessions) must not
        # block reflection dispatch; `CONCURRENCY_RUN_STATUSES` is the same
        # semantic used by the rest of the scheduler.
        active_count = conn.execute(
            "SELECT COUNT(*) FROM runs WHERE status IN "
            f"({run_status.sql_list(run_status.CONCURRENCY_RUN_STATUSES)})").fetchone()[0]
        if int(active_count) >= int(
                getattr(config, "ROLE_RSI_MAX_GLOBAL_ACTIVE_RUNS", 2)):
            return
        roles = conn.execute(
            "SELECT slug FROM roles WHERE enabled=1 ORDER BY updated_at").fetchall()
        for row in roles:
            role = str(row["slug"])
            if not rsi_service.role_enabled(conn, role):
                continue
            active = conn.execute(
                "SELECT 1 FROM runs WHERE role_slug=? AND origin='rsi_reflect' "
                f"AND status IN ({run_status.sql_list(run_status.CONCURRENCY_RUN_STATUSES)}) "
                "LIMIT 1", (role,)).fetchone()
            if active is not None:
                continue
            busy = conn.execute(
                "SELECT 1 FROM runs WHERE role_slug=? "
                "AND COALESCE(origin,'') != 'rsi_reflect' "
                f"AND status IN ({run_status.sql_list(run_status.CONCURRENCY_RUN_STATUSES)}) "
                "LIMIT 1", (role,)).fetchone()
            if busy is not None:
                rsi_service.record_deferred(conn, role, reason="role_busy")
                continue
            decision = rsi_service.due(conn, role)
            if not decision.get("due"):
                continue
            run = rsi_service.start_reflection(
                conn, role,
                prompt_body=f"触发原因：{decision.get('reason')}；"
                            f"观测数：{decision.get('observations')}")
            if run is None:
                continue
            active_count += 1
            if int(active_count) >= int(
                    getattr(config, "ROLE_RSI_MAX_GLOBAL_ACTIVE_RUNS", 2)):
                break

    def _rsi_reap(self, conn) -> None:
        from ..services import rsi as rsi_service
        if not rsi_service.enabled():
            return
        rsi_service.reap_reflections(conn)
        # #336: retry completion observations that degraded to the audit
        # backlog instead of blocking task delivery.
        from ..services import rsi_completion_path
        rsi_completion_path.drain_backlog(conn)

    def _rsi_soak(self, conn) -> None:
        from ..services import operations
        from ..services import rsi as rsi_service
        if (not rsi_service.enabled() or operations.cycles_stopped(conn)
                or not bool(getattr(config, "ROLE_RSI_AUTO_ROLLBACK", False))):
            return
        # Watch the published execution fact (the pointer), not whichever
        # evolution row happens to be active: auto-rollback binds its target
        # when that release was published (#340).
        rows = conn.execute(
            "SELECT role_slug, version FROM role_publish_pointers").fetchall()
        for row in rows:
            rsi_service.soak_check(
                conn, str(row["role_slug"]), int(row["version"]))

    def _runtime_detect(self, conn) -> None:
        from ..services import runtime_signals
        if not bool(getattr(config, "RUNTIME_PROPOSAL_DETECTOR", False)):
            return
        runtime_signals.scan(conn)

