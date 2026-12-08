"""finding 关联产物读模型：显式交付件 + 该 finding 的 POC 作业产物。

严格按 ``finding_id`` 归集，不做 step/file_path 模糊推导：一个 finding 只看到
自己名下的交付件与 POC artifacts。任务交付件页通过 ``deliverables.read_model``
排除这些条目。
"""
from __future__ import annotations

import sqlite3

from ..util import jloads
from . import deliverables, sandbox


def read_model(conn: sqlite3.Connection, tid: str, finding_id: str) -> dict:
    items = deliverables.explicit_entries(conn, tid, finding_id=finding_id)
    poc_jobs = sandbox.artifacts_for_finding(
        conn, task_id=tid, finding_id=finding_id)
    deliverable_count = len(items)
    poc_artifact_count = sum(len(job["artifacts"]) for job in poc_jobs)
    try:
        row = conn.execute(
            "SELECT evidence_json FROM task_findings WHERE id=? AND task_id=?",
            (finding_id, tid)).fetchone()
    except sqlite3.OperationalError:
        row = None
    evidence = jloads(row["evidence_json"] if row is not None else None, [])
    return {
        "task_id": tid,
        "finding_id": finding_id,
        "count": deliverable_count + poc_artifact_count,
        "deliverable_count": deliverable_count,
        "poc_artifact_count": poc_artifact_count,
        "deliverables": items,
        "poc_jobs": poc_jobs,
        "evidence": evidence,
    }
