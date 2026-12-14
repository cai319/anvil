"""#403: each router module serves exactly one concept."""
from __future__ import annotations

from anvil.api import context_fit, planning_feedback


def _paths(router) -> set[str]:
    return {route.path for route in router.routes}


def test_metrics_and_replay_live_in_the_context_fit_router():
    assert _paths(context_fit.router) == {
        "/context-fit/metrics", "/context-fit/replay/{run_id}"}


def test_planning_feedback_router_only_serves_feedback():
    assert _paths(planning_feedback.router) == {
        "/tasks/{task_id}/planning-feedback",
        "/planning-feedback/{anomaly_id}/status",
    }
