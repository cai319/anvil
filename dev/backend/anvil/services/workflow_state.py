"""Canonical state writer for ``workflows`` and ``workflow_steps`` (#184).

This module is the only application-layer writer of the two workflow state
tables. Callers express intent through:

* ``transition_step`` / ``transition_steps`` / ``transition_workflow`` — status
  changes. Every transition is **status-scoped CAS**: the row only changes when
  its current status matches ``from_statuses`` (or is outside
  ``status_exclude``). Transitions that may move a row *out of* a terminal
  status (``approved``/``skipped`` for steps, ``done``/``terminated`` for
  workflows) must say so explicitly with ``allow_terminal_source=True``; that
  keeps terminal irreversibility the default and confines deliberate repair
  paths (rework / revision / reopen) to named call sites.
* Named metadata helpers (``record_step_packet``, ``record_slice_lock``,
  ``record_step_nudge`` ...) — lifecycle columns that are not ``status``.

Creation-time ``INSERT`` statements in ``workflow_definition`` /
``workflow_revision`` / ``slice_plan`` are *creation*, not transitions; they
are allowed to seed ``status`` directly and are exempt from this boundary.

``db/`` (migrations and the legacy bootstrap) is likewise exempt.
"""
from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable, Mapping, Sequence

from ..status_vocab import WORKFLOW_STATUSES, WORKFLOW_STEP_STATUSES
from ..util import now_iso
from .. import slo_metrics

TERMINAL_STEP_STATUSES: tuple[str, ...] = ("approved", "skipped")
TERMINAL_WORKFLOW_STATUSES: tuple[str, ...] = ("done", "terminated")

_COLUMN_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
_FORBIDDEN_STEP_COLUMNS = {"workflow_id", "step_id", "status"}
_FORBIDDEN_WORKFLOW_COLUMNS = {"id", "status"}


def _check_status(status: str, vocab: tuple[str, ...], kind: str) -> str:
    value = str(status)
    if value not in vocab:
        raise ValueError(f"unknown {kind} status: {status!r}")
    return value


def _check_columns(mapping: Mapping[str, object] | None, forbidden: set[str]) -> None:
    for column in mapping or {}:
        if not _COLUMN_RE.match(column):
            raise ValueError(f"invalid lifecycle column: {column!r}")
        if column in forbidden:
            raise ValueError(f"{column!r} is not a metadata column")


def _status_filter(*, vocab: tuple[str, ...], terminal: tuple[str, ...],
                   from_statuses: Iterable[str] | None,
                   status_exclude: Iterable[str] | None,
                   allow_any_status: bool,
                   allow_terminal_source: bool) -> tuple[str, list[str]]:
    """Build the status CAS predicate shared by step and workflow transitions."""
    if allow_any_status:
        if from_statuses is not None or status_exclude is not None:
            raise ValueError(
                "allow_any_status cannot be combined with from_statuses/"
                "status_exclude")
        if not allow_terminal_source:
            raise ValueError(
                "a transition that may leave a terminal status must pass "
                "allow_terminal_source=True")
        return "", []
    if (from_statuses is None) == (status_exclude is None):
        raise ValueError("provide exactly one of from_statuses or status_exclude")
    if from_statuses is not None:
        allowed = tuple(_check_status(s, vocab, "source") for s in from_statuses)
        if not allowed:
            raise ValueError("from_statuses must not be empty")
        if not allow_terminal_source and any(s in terminal for s in allowed):
            raise ValueError(
                "source statuses include a terminal status; pass "
                "allow_terminal_source=True to make the repair path explicit")
        return (" AND status IN (" + ",".join("?" * len(allowed)) + ")",
                list(allowed))
    excluded = tuple(_check_status(s, vocab, "excluded") for s in status_exclude)
    if not allow_terminal_source and any(s not in excluded for s in terminal):
        raise ValueError(
            "status_exclude leaves a terminal status reachable; pass "
            "allow_terminal_source=True to make the repair path explicit")
    return (" AND status NOT IN (" + ",".join("?" * len(excluded)) + ")",
            list(excluded))


def _assignment_sets(
    *,
    status: str | None,
    fields: Mapping[str, object] | None,
    expressions: Sequence[tuple[str, Sequence[object]]] | None,
    forbidden: set[str],
    now: str | None,
    touch_updated_at: bool,
) -> tuple[list[str], list[object]]:
    _check_columns(fields, forbidden)
    sets: list[str] = []
    values: list[object] = []
    if status is not None:
        sets.append("status=?")
        values.append(status)
    for column, value in (fields or {}).items():
        sets.append(f"{column}=?")
        values.append(value)
    for sql, params in expressions or ():
        sets.append(sql)
        values.extend(params)
    if touch_updated_at:
        sets.append("updated_at=?")
        values.append(now or now_iso())
    if not sets:  # pragma: no cover - callers always have status or touch
        raise ValueError("nothing to update")
    return sets, values


# ---------------------------------------------------------------------------
# workflow_steps
# ---------------------------------------------------------------------------

def transition_step(
    conn: sqlite3.Connection,
    workflow_id: str,
    step_id: str,
    status: str,
    *,
    from_statuses: Iterable[str] | None = None,
    status_exclude: Iterable[str] | None = None,
    allow_any_status: bool = False,
    allow_terminal_source: bool = False,
    fields: Mapping[str, object] | None = None,
    expressions: Sequence[tuple[str, Sequence[object]]] | None = None,
    now: str | None = None,
) -> bool:
    """CAS a single step status + lifecycle fields; True when one row changed."""
    target = _check_status(status, WORKFLOW_STEP_STATUSES, "step")
    clause, params = _status_filter(
        vocab=WORKFLOW_STEP_STATUSES, terminal=TERMINAL_STEP_STATUSES,
        from_statuses=from_statuses, status_exclude=status_exclude,
        allow_any_status=allow_any_status,
        allow_terminal_source=allow_terminal_source)
    sets, values = _assignment_sets(
        status=target, fields=fields, expressions=expressions,
        forbidden=_FORBIDDEN_STEP_COLUMNS, now=now, touch_updated_at=True)
    cur = conn.execute(
        f"UPDATE workflow_steps SET {', '.join(sets)} "
        f"WHERE workflow_id=? AND step_id=?{clause}",
        (*values, workflow_id, step_id, *params))
    changed = cur.rowcount == 1
    if changed:
        # v1.8x #218: flat Slice shadow follows the authoritative step row.
        from ..db.v18x_expand import sync_flat_slice
        sync_flat_slice(conn, workflow_id, step_id)
        if target in ("approved", "failed"):
            try:
                row = conn.execute(
                    "SELECT recovery_count FROM workflow_steps "
                    "WHERE workflow_id=? AND step_id=?",
                    (workflow_id, step_id)).fetchone()
                if row is not None and int(row["recovery_count"] or 0) > 0:
                    key = f"{workflow_id}:{step_id}"
                    if target == "approved":
                        slo_metrics.note_recovery_success(
                            kind="step", cause="recovered", key=key)
                    else:
                        slo_metrics.note_recovery_failed(
                            kind="step", cause="step_failed", key=key)
            except Exception:  # noqa: BLE001 —— telemetry must not break writes
                pass
    return changed


def transition_steps(
    conn: sqlite3.Connection,
    workflow_id: str,
    status: str,
    *,
    from_statuses: Iterable[str] | None = None,
    status_exclude: Iterable[str] | None = None,
    allow_any_status: bool = False,
    allow_terminal_source: bool = False,
    fields: Mapping[str, object] | None = None,
    expressions: Sequence[tuple[str, Sequence[object]]] | None = None,
    now: str | None = None,
) -> int:
    """CAS every matching step in a workflow; returns the changed row count."""
    target = _check_status(status, WORKFLOW_STEP_STATUSES, "step")
    clause, params = _status_filter(
        vocab=WORKFLOW_STEP_STATUSES, terminal=TERMINAL_STEP_STATUSES,
        from_statuses=from_statuses, status_exclude=status_exclude,
        allow_any_status=allow_any_status,
        allow_terminal_source=allow_terminal_source)
    sets, values = _assignment_sets(
        status=target, fields=fields, expressions=expressions,
        forbidden=_FORBIDDEN_STEP_COLUMNS, now=now, touch_updated_at=True)
    matched = [
        str(row[0]) for row in conn.execute(
            f"SELECT step_id FROM workflow_steps WHERE workflow_id=?{clause}",
            (workflow_id, *params))
    ]
    cur = conn.execute(
        f"UPDATE workflow_steps SET {', '.join(sets)} WHERE workflow_id=?{clause}",
        (*values, workflow_id, *params))
    if cur.rowcount:
        from ..db.v18x_expand import sync_flat_slice
        for step_id in matched:
            sync_flat_slice(conn, workflow_id, step_id)
    return cur.rowcount


def update_step_fields(
    conn: sqlite3.Connection,
    workflow_id: str,
    step_id: str,
    fields: Mapping[str, object] | None = None,
    *,
    expressions: Sequence[tuple[str, Sequence[object]]] | None = None,
    from_statuses: Iterable[str] | None = None,
    status_exclude: Iterable[str] | None = None,
    extra_where: str | None = None,
    extra_params: Sequence[object] = (),
    now: str | None = None,
    touch_updated_at: bool = True,
) -> int:
    """Write non-status lifecycle columns for one step (optional status guard)."""
    _check_columns(fields, _FORBIDDEN_STEP_COLUMNS)
    clause, params = "", []
    if from_statuses is not None or status_exclude is not None:
        clause, params = _status_filter(
            vocab=WORKFLOW_STEP_STATUSES, terminal=TERMINAL_STEP_STATUSES,
            from_statuses=from_statuses, status_exclude=status_exclude,
            allow_any_status=False, allow_terminal_source=True)
    if extra_where:
        clause += f" AND {extra_where}"
        params.extend(extra_params)
    sets, values = _assignment_sets(
        status=None, fields=fields, expressions=expressions,
        forbidden=_FORBIDDEN_STEP_COLUMNS, now=now,
        touch_updated_at=touch_updated_at)
    cur = conn.execute(
        f"UPDATE workflow_steps SET {', '.join(sets)} "
        f"WHERE workflow_id=? AND step_id=?{clause}",
        (*values, workflow_id, step_id, *params))
    if cur.rowcount:
        # v1.8x #242: Slice lifecycle mirrors every step-field write
        # (run_id/lease/fence), not just status transitions.
        from ..db.v18x_expand import sync_flat_slice
        sync_flat_slice(conn, workflow_id, step_id)
    return cur.rowcount


def update_steps_where(
    conn: sqlite3.Connection,
    workflow_id: str,
    fields: Mapping[str, object] | None = None,
    *,
    expressions: Sequence[tuple[str, Sequence[object]]] | None = None,
    extra_where: str | None = None,
    extra_params: Sequence[object] = (),
    now: str | None = None,
    touch_updated_at: bool = True,
) -> int:
    """Bulk non-status update scoped to one workflow (caller supplies extra WHERE)."""
    _check_columns(fields, _FORBIDDEN_STEP_COLUMNS)
    clause = f" AND {extra_where}" if extra_where else ""
    sets, values = _assignment_sets(
        status=None, fields=fields, expressions=expressions,
        forbidden=_FORBIDDEN_STEP_COLUMNS, now=now,
        touch_updated_at=touch_updated_at)
    cur = conn.execute(
        f"UPDATE workflow_steps SET {', '.join(sets)} "
        f"WHERE workflow_id=?{clause}",
        (*values, workflow_id, *extra_params))
    return cur.rowcount


# ---------------------------------------------------------------------------
# Named lifecycle helpers — workflow_steps
# ---------------------------------------------------------------------------

def record_step_nudge(conn: sqlite3.Connection, workflow_id: str, step_id: str,
                      *, now: str | None = None) -> int:
    """Watchdog nudge counter, written only after a wake was actually pumped."""
    stamp = now or now_iso()
    return update_step_fields(
        conn, workflow_id, step_id,
        expressions=(("nudge_count=nudge_count+1", ()),
                     ("last_nudge_at=?", (stamp,))),
        now=stamp)


def bind_step_run(conn: sqlite3.Connection, workflow_id: str, step_id: str,
                  run_id: str) -> int:
    """Bind a dispatched run to its step (run_id is a lifecycle pointer)."""
    return update_step_fields(
        conn, workflow_id, step_id, {"run_id": run_id}, touch_updated_at=False)


def record_step_packet(conn: sqlite3.Connection, workflow_id: str, step_id: str,
                       *, packet_id: str, submitted_at: str | None = None,
                       now: str | None = None) -> int:
    """Point the step at its current review packet."""
    fields: dict[str, object] = {"packet_id": packet_id}
    if submitted_at is not None:
        fields["submitted_at"] = submitted_at
    return update_step_fields(
        conn, workflow_id, step_id, fields, now=now, touch_updated_at=False)


def record_step_artifact_verification(
    conn: sqlite3.Connection, workflow_id: str, step_id: str,
    verification_json: str, *, now: str | None = None,
) -> int:
    """Persist the latest shared-branch artifact verification."""
    return update_step_fields(
        conn, workflow_id, step_id,
        {"artifact_verify_json": verification_json}, now=now)


def record_slice_lock(conn: sqlite3.Connection, workflow_id: str, step_id: str,
                      lock_json: str, *, now: str | None = None,
                      touch_updated_at: bool = True) -> int:
    return update_step_fields(
        conn, workflow_id, step_id, {"slice_lock_json": lock_json}, now=now,
        touch_updated_at=touch_updated_at)


def clear_slice_lock(conn: sqlite3.Connection, workflow_id: str,
                     step_id: str) -> int:
    return update_step_fields(
        conn, workflow_id, step_id, {"slice_lock_json": None},
        touch_updated_at=False)


def record_slice_replan(conn: sqlite3.Connection, workflow_id: str,
                        step_id: str, replan_json: str, feedback: str | None,
                        *, now: str | None = None) -> int:
    return update_step_fields(
        conn, workflow_id, step_id,
        {"slice_replan_json": replan_json, "feedback": feedback}, now=now)


def record_step_plan(conn: sqlite3.Connection, workflow_id: str, step_id: str,
                     plan_json: str, summary: str | None, *,
                     submitted_at: str | None = None,
                     now: str | None = None) -> int:
    fields: dict[str, object] = {"plan_json": plan_json}
    if summary is not None:
        fields["summary"] = summary
    if submitted_at is not None:
        fields["submitted_at"] = submitted_at
    return update_step_fields(conn, workflow_id, step_id, fields, now=now)


def clear_step_plan(conn: sqlite3.Connection, workflow_id: str,
                    step_id: str) -> int:
    """Rejected plan gate: drop the plan and packet pointer so the role can resubmit."""
    return update_step_fields(
        conn, workflow_id, step_id,
        {"plan_json": None, "packet_id": None, "submitted_at": None},
        touch_updated_at=False)


def record_step_summary(conn: sqlite3.Connection, workflow_id: str,
                        step_id: str, summary: str, *,
                        now: str | None = None) -> int:
    return update_step_fields(
        conn, workflow_id, step_id, {"summary": summary}, now=now)


def record_step_dependencies(conn: sqlite3.Connection, workflow_id: str,
                             step_id: str, depends_on_json: str, *,
                             now: str | None = None) -> int:
    return update_step_fields(
        conn, workflow_id, step_id, {"depends_on_json": depends_on_json}, now=now)


def record_step_definition_fields(conn: sqlite3.Connection, workflow_id: str,
                                  step_id: str, fields: Mapping[str, object],
                                  *, now: str | None = None) -> int:
    """Revision patch of mutable definition columns on a pending step."""
    return update_step_fields(conn, workflow_id, step_id, fields, now=now)


def reset_rework_count(conn: sqlite3.Connection, workflow_id: str,
                       step_id: str, *, extra_where: str | None = None,
                       extra_params: Sequence[object] = ()) -> int:
    return update_step_fields(
        conn, workflow_id, step_id, {"rework_count": 0},
        extra_where=extra_where, extra_params=extra_params,
        touch_updated_at=False)


def set_slice_decision_authority(conn: sqlite3.Connection, workflow_id: str,
                                 cycle_key: str, authority: str, *,
                                 now: str | None = None) -> int:
    """Set the decision authority on every decision row of a slice/cycle."""
    return update_steps_where(
        conn, workflow_id, {"decision_authority": authority},
        extra_where="cycle_key=? AND kind='decision'",
        extra_params=(cycle_key,), now=now)


# ---------------------------------------------------------------------------
# workflows
# ---------------------------------------------------------------------------

def transition_workflow(
    conn: sqlite3.Connection,
    workflow_id: str,
    status: str,
    *,
    from_statuses: Iterable[str] | None = None,
    status_exclude: Iterable[str] | None = None,
    allow_any_status: bool = False,
    allow_terminal_source: bool = False,
    fields: Mapping[str, object] | None = None,
    expressions: Sequence[tuple[str, Sequence[object]]] | None = None,
    now: str | None = None,
) -> bool:
    """CAS a workflow status + lifecycle fields; True when one row changed."""
    target = _check_status(status, WORKFLOW_STATUSES, "workflow")
    clause, params = _status_filter(
        vocab=WORKFLOW_STATUSES, terminal=TERMINAL_WORKFLOW_STATUSES,
        from_statuses=from_statuses, status_exclude=status_exclude,
        allow_any_status=allow_any_status,
        allow_terminal_source=allow_terminal_source)
    sets, values = _assignment_sets(
        status=target, fields=fields, expressions=expressions,
        forbidden=_FORBIDDEN_WORKFLOW_COLUMNS, now=now, touch_updated_at=True)
    cur = conn.execute(
        f"UPDATE workflows SET {', '.join(sets)} WHERE id=?{clause}",
        (*values, workflow_id, *params))
    return cur.rowcount == 1


def update_workflow_fields(
    conn: sqlite3.Connection,
    workflow_id: str,
    fields: Mapping[str, object] | None = None,
    *,
    expressions: Sequence[tuple[str, Sequence[object]]] | None = None,
    now: str | None = None,
    touch_updated_at: bool = True,
) -> int:
    """Write non-status workflow lifecycle columns."""
    _check_columns(fields, _FORBIDDEN_WORKFLOW_COLUMNS)
    sets, values = _assignment_sets(
        status=None, fields=fields, expressions=expressions,
        forbidden=_FORBIDDEN_WORKFLOW_COLUMNS, now=now,
        touch_updated_at=touch_updated_at)
    cur = conn.execute(
        f"UPDATE workflows SET {', '.join(sets)} WHERE id=?",
        (*values, workflow_id))
    return cur.rowcount


def touch_workflow(conn: sqlite3.Connection, workflow_id: str, *,
                   now: str | None = None) -> int:
    return update_workflow_fields(conn, workflow_id, {}, now=now)


def record_workflow_definition(conn: sqlite3.Connection, workflow_id: str,
                               definition_json: str, definition_hash: str, *,
                               now: str | None = None) -> int:
    return update_workflow_fields(
        conn, workflow_id,
        {"definition_json": definition_json,
         "definition_hash": definition_hash}, now=now)


def reopen_workflow(conn: sqlite3.Connection, workflow_id: str, *,
                    now: str | None = None) -> bool:
    """Revision reopens a finished execution: done -> running (explicit)."""
    return transition_workflow(
        conn, workflow_id, "running", from_statuses=("done",),
        allow_terminal_source=True, fields={"finished_at": None}, now=now)


__all__ = [
    "TERMINAL_STEP_STATUSES", "TERMINAL_WORKFLOW_STATUSES",
    "transition_step", "transition_steps",
    "update_step_fields", "update_steps_where",
    "record_step_nudge", "bind_step_run", "record_step_packet",
    "record_step_artifact_verification", "record_slice_lock", "clear_slice_lock",
    "record_slice_replan", "record_step_plan", "clear_step_plan",
    "record_step_summary", "record_step_dependencies",
    "record_step_definition_fields", "reset_rework_count",
    "set_slice_decision_authority",
    "transition_workflow", "update_workflow_fields", "touch_workflow",
    "record_workflow_definition", "reopen_workflow",
]
