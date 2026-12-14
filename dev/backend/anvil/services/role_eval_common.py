"""Shared read-only helpers for the role-evaluation policies.

Kept in one place so the executor, planner, aggregation and shadow-backfill
modules do not re-implement the same JSON loading, row casting, percentile,
mean/median and dimension-shape helpers.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Sequence


def loads(raw: Any, default):
    """Best-effort JSON decode that only returns ``default``'s type."""
    try:
        value = json.loads(raw or "")
    except (TypeError, ValueError):
        return default
    return value if isinstance(value, type(default)) else default


def rows(conn: sqlite3.Connection, sql: str, params=()) -> list[dict]:
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def percentile(sorted_values: Sequence[int], fraction: float) -> float | None:
    """Linear-interpolation percentile over an already sorted sequence."""
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    position = (len(sorted_values) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(sorted_values) - 1)
    if lower == upper:
        return float(sorted_values[lower])
    weight = position - lower
    return sorted_values[lower] + (
        sorted_values[upper] - sorted_values[lower]) * weight


def mean(values: Sequence[float]) -> float | None:
    if not values:
        return None
    return round(sum(values) / len(values), 4)


def median(values: Sequence[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) / 2.0
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    if lower == upper:
        return round(float(ordered[lower]), 4)
    weight = position - lower
    return round(
        ordered[lower] + (ordered[upper] - ordered[lower]) * weight, 4)


def dimension(name: str, weight: float, raw: float, normalized: float,
              evidence: dict) -> dict:
    """Clamp one normalized dimension and shape its contribution/evidence."""
    normalized = max(0.0, min(1.0, float(normalized)))
    return {
        "dimension": name,
        "weight": weight,
        "raw": round(float(raw), 4),
        "normalized": round(normalized, 4),
        "contribution": round(weight * normalized, 4),
        "evidence": evidence,
    }


__all__ = [
    "dimension",
    "loads",
    "mean",
    "median",
    "percentile",
    "rows",
]
