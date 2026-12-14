"""Planning-time subagent hint (#372, spec §4.8).

Cindy marks a workflow step with ``subagent_hint``; the hint is delivered with
the wake context, not baked into the projected instruction file. It grants a
*read-only* investigation option for runtimes that declare
``supports_subagents``. The block never carries raw sibling or subagent
output, and a runtime without the capability gets no hint (the caller may
record an audit).
"""
from __future__ import annotations

import sqlite3

from ..util import jloads


def step_hinted(conn: sqlite3.Connection, *, workflow_id: str | None,
                step_id: str | None) -> bool:
    """Whether the addressed workflow step is marked with ``subagent_hint``."""
    if not step_id:
        return False
    if workflow_id:
        row = conn.execute(
            "SELECT subagent_hint FROM workflow_steps "
            "WHERE workflow_id=? AND step_id=?",
            (workflow_id, step_id)).fetchone()
        if row is not None:
            return bool(row["subagent_hint"])
    row = conn.execute(
        "SELECT subagent_hint FROM workflow_steps WHERE step_id=? "
        "ORDER BY updated_at DESC LIMIT 1", (step_id,)).fetchone()
    return bool(row and row["subagent_hint"])


def _effective(conn: sqlite3.Connection, run: dict) -> dict:
    from . import roles as roles_service

    digest = run.get("profile_snapshot")
    if digest:
        row = conn.execute(
            "SELECT payload_json FROM config_snapshots WHERE digest=?",
            (digest,)).fetchone()
        if row is not None:
            payload = jloads(row["payload_json"], {})
            if isinstance(payload, dict):
                return payload
    return roles_service.effective_config(conn, run["role_slug"]) or {}


def _runtime_id(effective: dict) -> str | None:
    runtime = (effective.get("projection") or {}).get("runtime")
    if isinstance(runtime, dict):
        return runtime.get("id")
    return runtime or None


def supports_subagents(conn: sqlite3.Connection, run: dict) -> bool:
    """Whether the run's runtime declares native subagent support.

    Prefers the run's pinned effective config so a runtime capability change
    cannot silently flip the hint; falls back to the runtime row and then the
    packaged YAML definition.
    """
    try:
        from . import runtime as runtime_service

        effective = _effective(conn, run)
        caps = (effective.get("projection") or {}).get("runtime_capabilities")
        if isinstance(caps, dict) and "supports_subagents" in caps:
            return bool(caps["supports_subagents"])
        runtime_id = _runtime_id(effective)
        if runtime_id:
            row = runtime_service.get(conn, runtime_id) or {}
            db_caps = row.get("capabilities") or {}
            if isinstance(db_caps, str):
                db_caps = jloads(db_caps, {})
            if isinstance(db_caps, dict) and "supports_subagents" in db_caps:
                return bool(db_caps["supports_subagents"])
        from .. import config

        runtime_id = runtime_id or config.DEFAULT_RUNTIME
        definition = runtime_service.load_definitions().get(runtime_id) or {}
        return bool((definition.get("capabilities") or {}).get(
            "supports_subagents"))
    except Exception:  # noqa: BLE001 — capability lookup failure means "no"
        return False


def enabled(conn: sqlite3.Connection, run: dict | None) -> bool:
    """The hint applies only to a hinted step on a capable runtime."""
    if not run:
        return False
    return (step_hinted(conn, workflow_id=run.get("workflow_id"),
                        step_id=run.get("step_id"))
            and supports_subagents(conn, run))


def render_block() -> str:
    """Read-only Subagent Hint block; never carries raw subagent output."""
    return "\n".join([
        "## 子代理调查提示（只读）",
        "- 本步骤允许运行时启动子代理做只读调查（检索、取证、审计）。",
        "- 只能使用委派任务与本次地址允许的物料；不得读取兄弟 Slice 历史或整目录。",
        "- 子代理产出只以摘要/证据进入 Working Set；后续 Slice 不复用原始输出。",
    ])
