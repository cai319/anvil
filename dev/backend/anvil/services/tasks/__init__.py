"""Task service package (#190).

The service is split by responsibility into ``create`` / ``transition`` /
``query`` / ``timeline`` modules. This ``__init__`` keeps the previous import
surface working unchanged: ``from anvil.services import tasks`` and
``anvil.services.tasks.<name>`` resolve exactly as before.

``transition_task`` in ``transition.py`` remains the single writer of
``tasks.status``; no other module in this package writes that column.
"""
from __future__ import annotations

from ...util import ConflictError
from ._common import (
    DENIED_PREFIXES,
    LEASE_SECONDS,
    NON_TERMINAL_TASK_STATUSES,
    TERMINAL_TASK_STATUSES,
    _audit,
    _collect_changed_paths,
    _denied,
    _git_lines,
    _ignore_patterns,
    _in_scope,
    _init_role_claims,
    _is_anvil_managed,
    _validate_task_repo,
)
from .create import (
    _assert_assignable,
    _executing_claimed_roles,
    add_assignees,
    assign_roles,
    audit_create,
    create,
)
from .query import (
    _attach_dispatch_status,
    _attach_workspaces,
    _role_claim,
    _role_claims,
    _row,
    _with_deps,
    add_dep,
    get,
    is_task_participant,
    is_team_task,
    list_all,
    list_delegations,
    list_page,
    planning_conflict,
    task_config_snapshot,
    task_diff,
    update,
)
from .roster import roster_role_set, roster_roles
from .status_summary import status_summaries

from .timeline import (
    _activity_after_sql,
    _mention_scope_sql,
    _timeline_row,
    comment,
    context_note,
    edit_mention,
    has_mention_after,
    last_mention,
    last_mention_index,
    list_activities,
    mention,
    notify_downstream,
    pending_human_mention,
    timeline,
    timeline_events,
    timeline_page,
    waiting_for_human,
    waiting_human_mention_coords,
    withdraw_mention,
)
from .execution_gate import assert_claimable as _assert_claimable
from .transition import (
    _active_run_for_role,
    _assert_can_reopen,
    _assert_can_terminate,
    _assert_not_terminal,
    _assert_submittable,
    _complete_runs,
    _current_workflow_id,
    _executing_roles,
    _notify_delegator,
    _notify_task_rework,
    _parent_step_target,
    _reconcile_after_release,
    _release_or_defer_claims,
    _require_delegation,
    _submit_locked,
    _team_all_submitted,
    _wake_parent_after_delegation,
    accept_covered_delegation,
    accept_delegation,
    archive,
    archive_completed,
    cancel,
    claim,
    close_after_workflow_termination,
    complete_task_side_effects,
    delete,
    heartbeat,
    process_release_requests,
    reject_delegation,
    reopen,
    review,
    run_pending_role_evaluations,
    submit,
    transition_task,
    unarchive,
    unclaim,
    update_task_fields,
    withdraw_delegation,
)
