"""Service facade over the explicit Work Item Graph edge store (#476).

The deterministic derivation/materialization lives in ``anvil.db.v18x_edges``
so the bootstrap/expansion layer can materialize edges without importing
services. This module is the public service seam used by readiness, planning
and tests; it re-exports the edge vocabulary and operations.
"""
from __future__ import annotations

import sqlite3
from collections import deque

from ..db import v18x_edges
from ..db.v18x_edges import (
    EDGE_CYCLE_BLOCKED_BY, EDGE_DEPENDENCY, EDGE_FAILURE_POLICY, EDGE_KINDS,
    EDGE_LANE_SEQUENCE, EDGE_REWORK, build_edges, load_edges, load_graph,
)


def failure_evidence(start: str, edges: dict[str, list[str]],
                     failures: set[str]) -> dict | None:
    """All failed ancestors and the first shortest path to the lowest ID.

    Callers own failure policy and edge order. Keep only parent pointers until
    we know which path the user will see. Never count the start as an ancestor.
    """
    if not failures:
        return None
    queue = deque([start])
    parent = {start: start}
    found = []
    while queue and len(found) < len(failures):
        node = queue.popleft()
        for dep in edges.get(node, ()):
            if dep in parent:
                continue
            parent[dep] = node
            if dep in failures:
                found.append(dep)
            queue.append(dep)
    if not found:
        return None
    found.sort()
    path = [found[0]]
    while path[-1] != start:
        path.append(parent[path[-1]])
    path.reverse()
    return {"failed_dependencies": found, "dependency_path": path}


def materialize_edges(conn: sqlite3.Connection, workflow_id: str) -> dict:
    """Replace one workflow's explicit edge set deterministically (idempotent)."""
    return v18x_edges.materialize_edges(conn, workflow_id)


__all__ = [
    "EDGE_CYCLE_BLOCKED_BY", "EDGE_DEPENDENCY", "EDGE_FAILURE_POLICY",
    "EDGE_KINDS", "EDGE_LANE_SEQUENCE", "EDGE_REWORK", "build_edges",
    "load_edges", "load_graph", "materialize_edges", "failure_evidence",
]
