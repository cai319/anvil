"""v1.8x #222: one visibility projection for every context path.

``visibility = task | cycle | slice | private`` (spec §4.8):

- ``task``    visible to any role working in the same task;
- ``cycle``   *not a credential*. Only explicitly authorized materials / structured
              records cross a Slice boundary inside a Cycle; sibling raw messages,
              sessions and whole directories never do (Appendix J finding 45);
- ``slice``   visible only inside the owning Slice (the default);
- ``private`` visible only to the owning role.

The same rules apply to CIC, timeline, inbox, subagent observations and runtime
file reads. This module is the single source for the vocabulary and the SQL/Python
predicates so the five paths cannot drift apart.
"""
from __future__ import annotations

import fnmatch
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .. import config
from ..util import jloads

VISIBILITY_TASK = "task"
VISIBILITY_CYCLE = "cycle"
VISIBILITY_SLICE = "slice"
VISIBILITY_PRIVATE = "private"
VISIBILITIES = (
    VISIBILITY_TASK, VISIBILITY_CYCLE, VISIBILITY_SLICE, VISIBILITY_PRIVATE,
)

# Structured record kinds that may cross a Slice boundary within a Cycle when
# their visibility is ``cycle``. Raw conversation kinds (comment/mention) are
# deliberately absent: they need an explicit authorization flag in the payload.
AUTHORIZED_CYCLE_KINDS = frozenset({
    "material", "cycle_material", "record", "decision", "working_set", "step",
})


def normalize(value, *, default: str = VISIBILITY_SLICE) -> str:
    text = str(value or "").strip().lower()
    return text if text in VISIBILITIES else default


def default_activity_visibility(*, step_id: str | None = None,
                                cycle_key: str | None = None,
                                slice_key: str | None = None) -> str:
    """Derive the default visibility for a newly emitted activity.

    Slice identity wins; a cycle-scoped row is ``cycle``; everything else is
    task-wide. This mirrors the historical backfill in ``db.v18x_visibility``.
    """
    if str(step_id or "").strip():
        return VISIBILITY_SLICE
    if str(cycle_key or slice_key or "").strip():
        return VISIBILITY_CYCLE
    return VISIBILITY_TASK


@dataclass(frozen=True)
class ViewerScope:
    """The address doing the reading."""

    task_id: str | None = None
    role_slug: str | None = None
    workflow_id: str | None = None
    cycle_id: str | None = None
    cycle_key: str | None = None
    slice_id: str | None = None

    def as_dict(self) -> dict:
        return {
            "task_id": self.task_id,
            "role_slug": self.role_slug,
            "workflow_id": self.workflow_id,
            "cycle_id": self.cycle_id,
            "cycle_key": self.cycle_key,
            "slice_id": self.slice_id,
        }


def viewer_for_run(conn: sqlite3.Connection, run: dict | None) -> ViewerScope:
    """Build a viewer scope from a run row (or ``{}`` for a task-level view)."""
    run = run or {}
    task_id = run.get("task_id")
    workflow_id = run.get("workflow_id")
    slice_id = str(run.get("step_id") or "").strip() or None
    cycle_key = str(run.get("cycle_key") or "").strip() or None
    cycle_id = run.get("cycle_id")
    if cycle_id is None and slice_id:
        try:
            row = conn.execute(
                "SELECT cycle_id FROM workflow_slices WHERE slice_id=? "
                "ORDER BY created_at DESC LIMIT 1", (slice_id,)).fetchone()
            cycle_id = row["cycle_id"] if row is not None else None
        except sqlite3.OperationalError:
            cycle_id = None
    return ViewerScope(
        task_id=task_id, role_slug=run.get("role_slug"),
        workflow_id=workflow_id, cycle_id=cycle_id, cycle_key=cycle_key,
        slice_id=slice_id)


def _payload_is_authorized(payload, kind: str | None) -> bool:
    if kind in AUTHORIZED_CYCLE_KINDS:
        return True
    if isinstance(payload, dict):
        return bool(payload.get("authorized") or payload.get("cycle_shared"))
    return False


def can_see(viewer: ViewerScope, *, visibility, kind: str | None = None,
            task_id: str | None = None, slice_id: str | None = None,
            cycle_key: str | None = None, role_slug: str | None = None,
            payload=None) -> bool:
    """Pure authorization check for one record against one viewer."""
    vis = normalize(visibility)
    if vis == VISIBILITY_TASK:
        return bool(viewer.task_id) and viewer.task_id == task_id
    if vis == VISIBILITY_PRIVATE:
        return bool(viewer.role_slug) and viewer.role_slug == role_slug
    if vis == VISIBILITY_SLICE:
        return bool(viewer.slice_id) and viewer.slice_id == slice_id
    if vis == VISIBILITY_CYCLE:
        if not (viewer.cycle_key and cycle_key
                and viewer.cycle_key == cycle_key):
            return False
        return _payload_is_authorized(payload, kind)
    return False


def activity_where(viewer: ViewerScope, *,
                   alias: str = "") -> tuple[str, list]:
    """SQL predicate (and params) for one viewer over ``activities``.

    Returns ``("0=1", [])`` when the viewer has no address (no task): callers
    must not fall back to an unfiltered read.
    """
    if not viewer.task_id:
        return "0=1", []
    p = f"{alias}." if alias else ""
    clauses: list[str] = []
    params: list = []

    clauses.append(f"({p}visibility='task' AND {p}task_id=?)")
    params.append(viewer.task_id)

    if viewer.role_slug:
        clauses.append(f"({p}visibility='private' AND {p}task_id=? "
                       f"AND {p}role_slug=?)")
        params.extend([viewer.task_id, viewer.role_slug])

    if viewer.slice_id:
        clauses.append(f"({p}visibility='slice' AND {p}task_id=? "
                       f"AND {p}step_id=?)")
        params.extend([viewer.task_id, viewer.slice_id])

    if viewer.cycle_key:
        kinds = sorted(AUTHORIZED_CYCLE_KINDS)
        placeholders = ",".join("?" for _ in kinds)
        clauses.append(
            f"({p}visibility='cycle' AND {p}task_id=? AND {p}cycle_key=? AND ("
            f"{p}kind IN ({placeholders}) "
            f"OR COALESCE(json_extract({p}payload_json,'$.authorized'),0)=1 "
            f"OR COALESCE(json_extract({p}payload_json,'$.cycle_shared'),0)=1))")
        params.append(viewer.task_id)
        params.append(viewer.cycle_key)
        params.extend(kinds)

    return "(" + " OR ".join(clauses) + ")", params


# ---- runtime file access ---------------------------------------------------


def _norm_path(path: str | Path) -> Path:
    return Path(path).expanduser().resolve()


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _matches_scope(path: Path, root: Path, patterns: list[str]) -> bool:
    if not patterns:
        return True  # no declared Slice scope -> inherit the task boundary
    try:
        rel = path.relative_to(root).as_posix()
    except ValueError:
        rel = path.as_posix()
    return any(fnmatch.fnmatch(rel, str(pat)) for pat in patterns if pat)


def _slice_scope_patterns(conn: sqlite3.Connection,
                          viewer: ViewerScope) -> list[str]:
    if not viewer.slice_id or not viewer.workflow_id:
        return []
    row = conn.execute(
        "SELECT scope_paths_json FROM workflow_steps "
        "WHERE workflow_id=? AND step_id=?", (viewer.workflow_id, viewer.slice_id)
    ).fetchone()
    return [str(x) for x in jloads(row["scope_paths_json"], [])] if row else []


def _authorized_material_paths(conn: sqlite3.Connection,
                               viewer: ViewerScope) -> list[Path]:
    if not viewer.cycle_id and not viewer.cycle_key:
        return []
    if viewer.cycle_id:
        rows = conn.execute(
            "SELECT archived_path FROM cycle_materials WHERE cycle_id=? "
            "AND archived_path IS NOT NULL", (viewer.cycle_id,)).fetchall()
    else:
        rows = conn.execute(
            "SELECT m.archived_path FROM cycle_materials m "
            "JOIN cycles c ON c.cycle_id=m.cycle_id "
            "WHERE c.cycle_key=? AND m.archived_path IS NOT NULL",
            (viewer.cycle_key,)).fetchall()
    return [_norm_path(r["archived_path"]) for r in rows if r["archived_path"]]


def authorize_file_read(conn: sqlite3.Connection, viewer: ViewerScope,
                        path: str | Path) -> dict:
    """Authorize a runtime file read for ``viewer``.

    Returns ``{allowed, visibility, reason, path}``. Never raises on bad input;
    an unauthorized path is a clean ``allowed=False`` with a machine reason.
    """
    try:
        target = _norm_path(path)
    except (OSError, ValueError):
        return {"allowed": False, "visibility": None, "reason": "invalid_path",
                "path": str(path)}

    # 1) Explicitly authorized Cycle materials cross Slice boundaries.
    for material in _authorized_material_paths(conn, viewer):
        if target == material or _inside(target, material if material.is_dir()
                                           else material.parent):
            return {"allowed": True, "visibility": VISIBILITY_CYCLE,
                    "reason": "authorized_material", "path": str(target)}

    # 2) Role home is private to that role.
    role_home = _norm_path(config.AGENTS_DIR / str(viewer.role_slug or ""))
    if viewer.role_slug and _inside(target, role_home):
        return {"allowed": True, "visibility": VISIBILITY_PRIVATE,
                "reason": "role_home", "path": str(target)}

    # 3) Task workspace: slice scope narrows the boundary when a Slice is set.
    if viewer.task_id:
        task_root = _norm_path(config.task_workspaces_root() / viewer.task_id)
        # Accept both the raw id segment and the hashed path segment.
        try:
            from . import task_workspace
            task_root = _norm_path(task_workspace.path_for(viewer.task_id))
        except Exception:  # noqa: BLE001 —— fall back to the raw segment
            pass
        if _inside(target, task_root):
            if viewer.slice_id:
                patterns = _slice_scope_patterns(conn, viewer)
                if _matches_scope(target, task_root, patterns):
                    return {"allowed": True, "visibility": VISIBILITY_SLICE,
                            "reason": "slice_scope", "path": str(target)}
                return {"allowed": False, "visibility": VISIBILITY_SLICE,
                        "reason": "outside_slice_scope", "path": str(target)}
            return {"allowed": True, "visibility": VISIBILITY_TASK,
                    "reason": "task_workspace", "path": str(target)}

    return {"allowed": False, "visibility": None, "reason": "outside_authorized_roots",
            "path": str(target)}


def subagent_output_reusable(visibility=None) -> bool:
    """Raw subagent output is never reusable by a later Slice (spec §4.8).

    Only the Working Set may carry a distilled summary/evidence; the raw
    transcript is Slice-private and is not a context source.
    """
    return False


__all__ = [
    "AUTHORIZED_CYCLE_KINDS",
    "VISIBILITIES",
    "VISIBILITY_CYCLE",
    "VISIBILITY_PRIVATE",
    "VISIBILITY_SLICE",
    "VISIBILITY_TASK",
    "ViewerScope",
    "activity_where",
    "authorize_file_read",
    "can_see",
    "default_activity_visibility",
    "normalize",
    "subagent_output_reusable",
    "viewer_for_run",
]
