"""v1.8x execution expand: explicit Work Item Graph edges (#476).

The scheduler/readiness graph must not infer ordering from JSON metadata or
naming conventions. Publishing a Split Plan (and expanding static legacy
Loops) compiles the execution structure into explicit rows here:

``dependency``        a prerequisite Slice -> dependent Slice (intra-Cycle
                      Logical Step dependencies and the Loop's external
                      creator dependency)
``lane_sequence``     same Loop + same Logical Step across Cycles, in Cycle
                      order (the Lane pipeline / failure barrier)
``cycle_blocked_by``  every member of a blocking Cycle -> every member of the
                      blocked Cycle
``rework``            rejecting Slice -> rework target Slice in the same
                      Cycle (from ``on_reject``)
``failure_policy``    per-Slice self edge carrying its bounded failure/rework
                      policy so recovery does not guess defaults

Edges are derived deterministically from canonical Slices + Cycles and replaced
as one workflow set, so repeated expansion never duplicates them.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3

from ..util import now_iso

EDGE_DEPENDENCY = "dependency"
EDGE_LANE_SEQUENCE = "lane_sequence"
EDGE_CYCLE_BLOCKED_BY = "cycle_blocked_by"
EDGE_REWORK = "rework"
EDGE_FAILURE_POLICY = "failure_policy"

EDGE_KINDS: tuple[str, ...] = (
    EDGE_DEPENDENCY,
    EDGE_LANE_SEQUENCE,
    EDGE_CYCLE_BLOCKED_BY,
    EDGE_REWORK,
    EDGE_FAILURE_POLICY,
)

_EDGE_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS work_item_edges (
        edge_id TEXT PRIMARY KEY,
        workflow_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        source_id TEXT NOT NULL,
        target_id TEXT NOT NULL,
        source_kind TEXT NOT NULL DEFAULT 'slice',
        target_kind TEXT NOT NULL DEFAULT 'slice',
        source_cycle_id TEXT,
        target_cycle_id TEXT,
        loop_item_id TEXT,
        cycle_id TEXT,
        logical_step_id TEXT,
        policy_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL,
        UNIQUE(workflow_id, kind, source_id, target_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_work_item_edges_workflow "
    "ON work_item_edges(workflow_id, kind)",
    "CREATE INDEX IF NOT EXISTS idx_work_item_edges_target "
    "ON work_item_edges(workflow_id, target_id)",
    "CREATE INDEX IF NOT EXISTS idx_work_item_edges_source "
    "ON work_item_edges(workflow_id, source_id)",
)


def ensure_edge_expand(conn: sqlite3.Connection) -> None:
    """Create/expand the additive explicit graph-edge table."""
    for statement in _EDGE_SCHEMA:
        conn.execute(statement)


def _hid(prefix: str, *parts: object) -> str:
    raw = "|".join(str(part or "") for part in parts)
    return prefix + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _as_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            value = json.loads(text)
        except (TypeError, ValueError):
            return [text]
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item or "").strip()]
    return []


def _int(value: object, default: int = 2) -> int:
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _policy_json(value: object) -> str:
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return "{}"
        return json.dumps(parsed, ensure_ascii=False, sort_keys=True)
    return json.dumps(value or {}, ensure_ascii=False, sort_keys=True)


def _load_slices(conn: sqlite3.Connection, workflow_id: str) -> list[dict]:
    try:
        rows = conn.execute(
            "SELECT slice_id, step_id, logical_step_id, cycle_id, cycle_key, "
            "loop_item_id, slice_kind, slice_index, is_entry_slice, "
            "depends_on_json, cycle_blocked_by_json, on_reject_json, "
            "max_rework, rework_count, recovery_count, status, role_slug, "
            "kind, decision_authority "
            "FROM workflow_slices WHERE workflow_id=? ORDER BY rowid",
            (workflow_id,)).fetchall()
    except sqlite3.OperationalError:
        return []
    return [dict(row) for row in rows]


def _cycle_order(conn: sqlite3.Connection, workflow_id: str
                 ) -> tuple[list[dict], dict[str, int],
                            dict[str, list[str]]]:
    """Cycles in declaration/insertion order plus rank maps."""
    try:
        rows = [dict(row) for row in conn.execute(
            "SELECT cycle_id, cycle_key, loop_item_id FROM cycles "
            "WHERE workflow_id=? ORDER BY rowid", (workflow_id,)).fetchall()]
    except sqlite3.OperationalError:
        rows = []
    global_rank: dict[str, int] = {}
    by_loop: dict[str, list[str]] = {}
    for index, row in enumerate(rows):
        cid = str(row.get("cycle_id") or "")
        if not cid:
            continue
        global_rank.setdefault(cid, index)
        loop_item = str(row.get("loop_item_id") or "")
        if loop_item:
            bucket = by_loop.setdefault(loop_item, [])
            if cid not in bucket:
                bucket.append(cid)
    return rows, global_rank, by_loop


def _loop_node_aliases(conn: sqlite3.Connection, workflow_id: str
                       ) -> dict[str, str]:
    """Public loop step ids -> canonical ``loop_item_id``."""
    aliases: dict[str, str] = {}
    try:
        rows = conn.execute(
            "SELECT step_id, loop_item_id FROM workflow_nodes "
            "WHERE workflow_id=? AND node_kind='loop_step'",
            (workflow_id,)).fetchall()
    except sqlite3.OperationalError:
        rows = []
    for row in rows:
        data = dict(row)
        step_id = str(data.get("step_id") or "").strip()
        loop_item_id = str(data.get("loop_item_id") or "").strip()
        if step_id and loop_item_id:
            aliases[step_id] = loop_item_id
            aliases.setdefault(loop_item_id, loop_item_id)
    return aliases


def _edge_row(workflow_id: str, kind: str, source_id: str, target_id: str,
              *, source_kind: str = "slice", target_kind: str = "slice",
              source_cycle_id: str | None = None,
              target_cycle_id: str | None = None,
              loop_item_id: str | None = None,
              cycle_id: str | None = None,
              logical_step_id: str | None = None,
              policy: dict | None = None) -> dict:
    return {
        "edge_id": _hid("edge_", workflow_id, kind, source_id, target_id),
        "workflow_id": workflow_id,
        "kind": kind,
        "source_id": str(source_id),
        "target_id": str(target_id),
        "source_kind": source_kind,
        "target_kind": target_kind,
        "source_cycle_id": source_cycle_id,
        "target_cycle_id": target_cycle_id,
        "loop_item_id": loop_item_id,
        "cycle_id": cycle_id if cycle_id is not None else target_cycle_id,
        "logical_step_id": logical_step_id,
        "policy_json": _policy_json(policy),
    }


def build_edges(conn: sqlite3.Connection, workflow_id: str) -> list[dict]:
    """Derive the deterministic explicit edge set for one workflow."""
    slices = _load_slices(conn, workflow_id)
    if not slices:
        return []
    by_id = {str(row["slice_id"]): row for row in slices}
    by_cycle: dict[str, list[dict]] = {}
    by_loop: dict[str, list[dict]] = {}
    for row in slices:
        cid = str(row.get("cycle_id") or "")
        if cid:
            by_cycle.setdefault(cid, []).append(row)
        loop_item = str(row.get("loop_item_id") or "")
        if loop_item:
            by_loop.setdefault(loop_item, []).append(row)

    _cycle_rows, global_rank, loop_cycles = _cycle_order(conn, workflow_id)
    loop_aliases = _loop_node_aliases(conn, workflow_id)
    slice_order = {str(row["slice_id"]): index
                   for index, row in enumerate(slices)}

    edges: dict[tuple[str, str, str], dict] = {}

    def add(kind: str, source_id: str, target_id: str, **kwargs) -> None:
        if not source_id or not target_id:
            return
        key = (kind, str(source_id), str(target_id))
        if key in edges:
            return
        edges[key] = _edge_row(
            workflow_id, kind, source_id, target_id, **kwargs)

    def resolve_dependency_ref(ref: str) -> tuple[list[str], str, dict]:
        """Resolve a definition dependency to canonical Slice ids."""
        if ref in by_id:
            return [ref], "slice", {"origin": "depends_on"}
        loop_item = loop_aliases.get(ref)
        if loop_item and by_loop.get(loop_item):
            return ([str(row["slice_id"]) for row in by_loop[loop_item]],
                    "slice", {"origin": "loop_gate",
                              "loop_item_id": loop_item})
        if by_loop.get(ref):
            return ([str(row["slice_id"]) for row in by_loop[ref]],
                    "slice", {"origin": "loop_gate", "loop_item_id": ref})
        # Some legacy loop rows carried the loop id in ``step_id`` instead of
        # the canonical logical coordinate.
        members = [str(row["slice_id"]) for row in slices
                   if str(row.get("step_id") or "") == ref]
        if members:
            return members, "slice", {"origin": "step_projection"}
        return [ref], "external", {"origin": "depends_on", "missing": True}

    # 1) Explicit dependencies (Logical Step deps + Loop external gate).
    for row in slices:
        target = str(row["slice_id"])
        for ref in _as_list(row.get("depends_on_json")):
            if ref == target:
                continue
            sources, source_kind, policy = resolve_dependency_ref(ref)
            for source in sources:
                if source == target:
                    continue
                add(EDGE_DEPENDENCY, source, target,
                    source_kind=source_kind,
                    source_cycle_id=(by_id.get(source) or {}).get("cycle_id"),
                    target_cycle_id=row.get("cycle_id"),
                    loop_item_id=row.get("loop_item_id"),
                    cycle_id=row.get("cycle_id"),
                    logical_step_id=row.get("logical_step_id"),
                    policy=policy)

    # 2) Same Loop + Logical Step across Cycles => explicit Lane sequence.
    lane_groups: dict[tuple[str, str], dict[str, dict]] = {}
    for row in slices:
        if str(row.get("slice_kind") or "") != "loop_slice":
            continue
        loop_item = str(row.get("loop_item_id") or "")
        logical = str(row.get("logical_step_id") or "")
        cid = str(row.get("cycle_id") or "")
        if not (loop_item and logical and cid):
            continue
        lane_groups.setdefault((loop_item, logical), {}).setdefault(cid, row)
    for (loop_item, logical), by_cycle_members in lane_groups.items():
        loop_rank = {cid: index for index, cid in
                     enumerate(loop_cycles.get(loop_item, []))}

        def _rank(cid: str) -> tuple[int, int]:
            if cid in loop_rank:
                return (0, loop_rank[cid])
            if cid in global_rank:
                return (1, global_rank[cid])
            row = by_cycle_members[cid]
            return (2, slice_order.get(str(row["slice_id"]), 0))

        ordered = sorted(by_cycle_members.items(), key=lambda item: _rank(
            item[0]))
        for previous, current in zip(ordered, ordered[1:]):
            prev_row, cur_row = previous[1], current[1]
            add(EDGE_LANE_SEQUENCE,
                str(prev_row["slice_id"]), str(cur_row["slice_id"]),
                source_cycle_id=prev_row.get("cycle_id"),
                target_cycle_id=cur_row.get("cycle_id"),
                loop_item_id=loop_item,
                cycle_id=cur_row.get("cycle_id"),
                logical_step_id=logical,
                policy={"loop_item_id": loop_item,
                        "logical_step_id": logical,
                        "source_cycle_id": prev_row.get("cycle_id"),
                        "target_cycle_id": cur_row.get("cycle_id")})

    # 3) Cycle gates: every member of a blocking Cycle gates every member of
    #    the blocked Cycle.
    for row in slices:
        target = str(row["slice_id"])
        for blocker_cycle_id in _as_list(row.get("cycle_blocked_by_json")):
            blocker_members = by_cycle.get(blocker_cycle_id) or []
            if not blocker_members:
                continue
            for member in blocker_members:
                source = str(member["slice_id"])
                if source == target:
                    continue
                add(EDGE_CYCLE_BLOCKED_BY, source, target,
                    source_cycle_id=blocker_cycle_id,
                    target_cycle_id=row.get("cycle_id"),
                    loop_item_id=row.get("loop_item_id"),
                    cycle_id=row.get("cycle_id"),
                    logical_step_id=row.get("logical_step_id"),
                    policy={"blocker_cycle_id": blocker_cycle_id,
                            "blocked_cycle_id": row.get("cycle_id")})

    # 4) Rework targets (on_reject) within the same Cycle.
    for row in slices:
        source = str(row["slice_id"])
        targets = _as_list(row.get("on_reject_json"))
        if not targets:
            continue
        cycle_id = row.get("cycle_id")
        same_cycle = [
            candidate for candidate in slices
            if candidate.get("cycle_id") == cycle_id
            and str(candidate["slice_id"]) != source
        ]
        max_rework = _int(row.get("max_rework"))
        rework_count = _int(row.get("rework_count"), 0)
        matched_any = False
        for target_ref in targets:
            matched = [
                candidate for candidate in same_cycle
                if target_ref in (
                    str(candidate["slice_id"]),
                    str(candidate.get("logical_step_id") or ""),
                    str(candidate.get("step_id") or ""),
                )
            ]
            for candidate in matched:
                matched_any = True
                add(EDGE_REWORK, source, str(candidate["slice_id"]),
                    source_cycle_id=cycle_id,
                    target_cycle_id=candidate.get("cycle_id"),
                    loop_item_id=row.get("loop_item_id"),
                    cycle_id=cycle_id,
                    logical_step_id=row.get("logical_step_id"),
                    policy={"on_reject": targets,
                            "max_rework": max_rework,
                            "rework_count": rework_count,
                            "target": target_ref})
        if not matched_any and cycle_id:
            # Keep the declared rework policy visible even if the target is
            # not a same-Cycle Slice (e.g. legacy cross-step routing).
            for target_ref in targets:
                add(EDGE_REWORK, source, target_ref,
                    target_kind="external",
                    source_cycle_id=cycle_id,
                    loop_item_id=row.get("loop_item_id"),
                    cycle_id=cycle_id,
                    logical_step_id=row.get("logical_step_id"),
                    policy={"on_reject": targets,
                            "max_rework": max_rework,
                            "rework_count": rework_count,
                            "target": target_ref,
                            "missing": True})

    # 5) Bounded failure/rework policy per Slice (self edge).
    for row in slices:
        sid = str(row["slice_id"])
        on_reject = _as_list(row.get("on_reject_json"))
        add(EDGE_FAILURE_POLICY, sid, sid,
            source_cycle_id=row.get("cycle_id"),
            target_cycle_id=row.get("cycle_id"),
            loop_item_id=row.get("loop_item_id"),
            cycle_id=row.get("cycle_id"),
            logical_step_id=row.get("logical_step_id"),
            policy={
                "kind": str(row.get("kind") or "task"),
                "slice_kind": str(row.get("slice_kind") or "flat"),
                "max_rework": _int(row.get("max_rework")),
                "rework_count": _int(row.get("rework_count"), 0),
                "recovery_count": _int(row.get("recovery_count"), 0),
                "on_reject": on_reject,
                "lane_barrier": str(row.get("slice_kind") or "") == "loop_slice",
                "recovery": "unified_durable_recovery",
                "cold_session_on_retry": True,
                "skip_failure_closure": True,
            })

    return list(edges.values())


def materialize_edges(conn: sqlite3.Connection, workflow_id: str) -> dict:
    """Replace one workflow's explicit edge set deterministically (idempotent).

    Callers own the transaction so a failed publish rolls edges back together
    with Cycles/Slices.
    """
    ensure_edge_expand(conn)
    edges = build_edges(conn, workflow_id)
    conn.execute(
        "DELETE FROM work_item_edges WHERE workflow_id=?", (workflow_id,))
    now = now_iso()
    counts = {kind: 0 for kind in EDGE_KINDS}
    columns = (
        "edge_id", "workflow_id", "kind", "source_id", "target_id",
        "source_kind", "target_kind", "source_cycle_id", "target_cycle_id",
        "loop_item_id", "cycle_id", "logical_step_id", "policy_json",
        "created_at",
    )
    for edge in edges:
        conn.execute(
            "INSERT OR IGNORE INTO work_item_edges ("
            + ", ".join(columns) + ") VALUES ("
            + ",".join("?" for _ in columns) + ")",
            tuple([edge[col] for col in columns[:-1]] + [now]))
        counts[str(edge["kind"])] = counts.get(str(edge["kind"]), 0) + 1
    return {"workflow_id": workflow_id, "total": len(edges),
            "counts": counts}


def load_edges(conn: sqlite3.Connection, workflow_id: str, *,
               kind: str | None = None) -> list[dict]:
    """Read explicit graph edges in deterministic insertion/id order."""
    clauses = ["workflow_id=?"]
    params: list = [workflow_id]
    if kind is not None:
        clauses.append("kind=?")
        params.append(kind)
    sql = ("SELECT edge_id, workflow_id, kind, source_id, target_id, "
           "source_kind, target_kind, source_cycle_id, target_cycle_id, "
           "loop_item_id, cycle_id, logical_step_id, policy_json, created_at "
           "FROM work_item_edges WHERE " + " AND ".join(clauses)
           + " ORDER BY kind, source_id, target_id")
    try:
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError:
        return []
    out: list[dict] = []
    for row in rows:
        item = dict(row)
        try:
            item["policy"] = json.loads(item.get("policy_json") or "{}")
        except (TypeError, ValueError):
            item["policy"] = {}
        out.append(item)
    return out


def load_graph(conn: sqlite3.Connection, workflow_id: str) -> dict:
    """Explicit edge views consumed by readiness/scheduling seams."""
    edges = load_edges(conn, workflow_id)
    dependencies: dict[str, list[str]] = {}
    lane_predecessors: dict[str, str] = {}
    cycle_blocked_by: dict[str, list[str]] = {}
    for edge in edges:
        kind = str(edge["kind"])
        source = str(edge["source_id"])
        target = str(edge["target_id"])
        if kind == EDGE_DEPENDENCY:
            dependencies.setdefault(target, [])
            if source not in dependencies[target]:
                dependencies[target].append(source)
        elif kind == EDGE_LANE_SEQUENCE:
            lane_predecessors.setdefault(target, source)
        elif kind == EDGE_CYCLE_BLOCKED_BY:
            policy = edge.get("policy") or {}
            blocker = str(policy.get("blocker_cycle_id")
                          or edge.get("source_cycle_id") or "")
            if blocker:
                bucket = cycle_blocked_by.setdefault(target, [])
                if blocker not in bucket:
                    bucket.append(blocker)
    return {
        "available": bool(edges),
        "edges": edges,
        "dependencies": dependencies,
        "lane_predecessors": lane_predecessors,
        "cycle_blocked_by": cycle_blocked_by,
    }


__all__ = [
    "EDGE_CYCLE_BLOCKED_BY", "EDGE_DEPENDENCY", "EDGE_FAILURE_POLICY",
    "EDGE_KINDS", "EDGE_LANE_SEQUENCE", "EDGE_REWORK", "build_edges",
    "ensure_edge_expand", "load_edges", "load_graph", "materialize_edges",
]
