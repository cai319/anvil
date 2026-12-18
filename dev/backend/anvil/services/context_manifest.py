"""上下文清单：记录一次 CIC / 投影实际注入了哪些块（只存元数据，不存正文）。

用途：
- 回答“这条内容为什么进入任务 B 的上下文”；
- 隔离回归：任务 B 的 manifest 不应出现任务 A 的 task-scoped source id；
- 预算调优：哪些块被截断/丢弃、原因是什么。
"""
from __future__ import annotations

import sqlite3

from .. import config
from ..util import jdumps, jloads, now_iso


_ALLOWED = {
    "name", "layer", "tier", "kind", "source_id", "source_ids", "path", "scope",
    "tags", "score", "chars", "injected", "reason", "priority", "order",
    "truncated", "required", "source", "version", "digest", "delivery",
    "read_only", "address_type",
}


def _clean_block(block: dict) -> dict:
    """只保留白名单元数据；绝不写入正文/路径内容之外的敏感文本。"""
    out = {k: v for k, v in (block or {}).items() if k in _ALLOWED}
    if "source_ids" in out and not isinstance(out["source_ids"], list):
        out["source_ids"] = [str(out["source_ids"])]
    return out


def record(conn: sqlite3.Connection, *, run_id: str | None, role_slug: str,
           task_id: str | None, kind: str, budget_chars: int,
           total_chars: int, blocks: list[dict],
           omitted: list[dict] | None = None,
           slice_key: str | None = None,
           stage: str | None = None,
           overrun_chars: int = 0,
           # v1.8x #221 Context Packet manifest metadata（旧调用保持默认）。
           workflow_id: str | None = None,
           loop_item_id: str | None = None,
           cycle_id: str | None = None,
           slice_id: str | None = None,
           logical_step_id: str | None = None,
           attempt_id: str | None = None,
           address_type: str | None = None,
           context_packet: dict | None = None,
           requested_session_mode: str | None = None,
           actual_session_mode: str | None = None,
           recovery_point_verified: bool = False,
           recovery_location: str | None = None,
           candidate_version_id: str | None = None,
           missing_required: list[str] | None = None,
           delivery_status: str | None = None) -> int | None:
    if not config.CONTEXT_MANIFEST_ENABLED:
        return None
    cur = conn.execute(
        "INSERT INTO context_manifests "
        "(run_id, role_slug, task_id, cycle_key, kind, stage, "
        " budget_chars, total_chars, overrun_chars, blocks_json, omitted_json, "
        " workflow_id, loop_item_id, cycle_id, slice_id, logical_step_id, "
        " attempt_id, address_type, context_packet_json, requested_session_mode, "
        " actual_session_mode, recovery_point_verified, recovery_location, "
        " candidate_version_id, missing_required_json, delivery_status, "
        " created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, role_slug, task_id, slice_key, kind, stage,
         int(budget_chars),
         int(total_chars),
         max(0, int(overrun_chars)),
         jdumps([_clean_block(b) for b in (blocks or [])]),
         jdumps([_clean_block(b) for b in (omitted or [])]),
         workflow_id, loop_item_id, cycle_id, slice_id, logical_step_id,
         attempt_id, address_type,
         jdumps(context_packet or {}),
         requested_session_mode, actual_session_mode,
         1 if recovery_point_verified else 0, recovery_location,
         candidate_version_id,
         jdumps(list(missing_required or [])),
         delivery_status,
         now_iso()),
    )
    return int(cur.lastrowid) if cur.lastrowid is not None else None


def list_for_run(conn: sqlite3.Connection, run_id: str, *,
                 kind: str | None = None) -> list[dict]:
    sql = "SELECT * FROM context_manifests WHERE run_id=?"
    params: list = [run_id]
    if kind:
        sql += " AND kind=?"
        params.append(kind)
    sql += " ORDER BY id DESC"
    rows = conn.execute(sql, params).fetchall()
    from .context_packet import MANIFEST_SCHEMA_VERSION

    out = []
    for row in rows:
        d = dict(row)
        d["blocks"] = jloads(d.pop("blocks_json", "[]"), [])
        d["omitted"] = jloads(d.pop("omitted_json", "[]"), [])
        d["context_packet"] = jloads(d.pop("context_packet_json", "{}"), {})
        d["missing_required"] = jloads(d.pop("missing_required_json", "[]"), [])
        packet = d["context_packet"] if isinstance(d["context_packet"], dict) else {}
        # Additive convenience mirrors of manifest-only metadata for readers
        # (the public API model may expose only a subset).
        d["degrade_reason"] = packet.get("degrade_reason") or d.get("degrade_reason")
        d["trims"] = list(packet.get("trims") or [])
        d["manifest_schema_version"] = MANIFEST_SCHEMA_VERSION
        out.append(d)
    return out


