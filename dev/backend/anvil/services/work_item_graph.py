"""Service facade over the explicit Work Item Graph edge store (#476).

The deterministic derivation/materialization lives in ``anvil.db.v18x_edges``
so the bootstrap/expansion layer can materialize edges without importing
services. This module is the public service seam used by readiness, planning
and tests; it re-exports the edge vocabulary and operations.
"""
from __future__ import annotations

import sqlite3

from ..db import v18x_edges
from ..db.v18x_edges import (
    EDGE_CYCLE_BLOCKED_BY, EDGE_DEPENDENCY, EDGE_FAILURE_POLICY, EDGE_KINDS,
    EDGE_LANE_SEQUENCE, EDGE_REWORK, build_edges, load_edges, load_graph,
)


def materialize_edges(conn: sqlite3.Connection, workflow_id: str) -> dict:
    """Replace one workflow's explicit edge set deterministically (idempotent)."""
    return v18x_edges.materialize_edges(conn, workflow_id)


__all__ = [
    "EDGE_CYCLE_BLOCKED_BY", "EDGE_DEPENDENCY", "EDGE_FAILURE_POLICY",
    "EDGE_KINDS", "EDGE_LANE_SEQUENCE", "EDGE_REWORK", "build_edges",
    "load_edges", "load_graph", "materialize_edges",
]
