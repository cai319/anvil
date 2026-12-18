"""Workflow 定义层兼容门面。

原 `services/workflow_definition.py` 已按职责拆分为子模块，本文件保留原有全部
公开与内部入口（re-export），调用方 `from .workflow_definition import ...` 无需
改动。职责划分：

- `_shared`：常量与低层 helper
- `normalize`：归一化 / 切片展开 / schema v2
- `validate`：定义校验 / brief 覆盖 / 运行时校验
- `loop`：step 级 loop 展开与校验
- `slice_plan`：plan review / 运行时 cycle 展开落板
- `create`：工作流创建与重启
- `participants`：参与者同步
"""
from __future__ import annotations

# 保持原模块对外暴露的外部符号（兼容旧调用方）。
from ... import config, run_status  # noqa: F401
from ...definition_schema import (  # noqa: F401
    definition_schema_version, entry_texts, validate_definition_shapes,
    validate_entry,
)
from ...util import (  # noqa: F401
    ConflictError, jdumps, jloads, new_id, now_iso,
)
from ...workflow_payload import normalize_definition_payload  # noqa: F401
from .. import dossier, leases, ledger, reviews, weights  # noqa: F401
from ..workflow_common import (  # noqa: F401
    _assert_current_run, _assert_delegations_done, _step_activity,
    close_step_delegations, get_workflow, logger, workflow_lifecycle_lock,
)
from ..workflow_review import _finalize_if_done  # noqa: F401

from ._shared import (  # noqa: F401
    _as_list, _hint_flag, _role_runtime_id, _runtime_supports_subagents,
    _effective_hint, _decide_stage, _has_step_loop, _is_v2_definition,
    _consumer_from_step, _merge_unique, _entry_list, _entry_block,
    _apply_entry, _append_collab_rule, _slice_brief_refs, LOOP_V2_KINDS,
    _LOOP_V2_DEFAULT_BODY, _LOOP_V2_DEFAULT_REWORK, _LOOP_V2_REQUIRED_ROLES,
    REFACTOR_CYCLE_PHASES, LOOP_V2_MAX_TOP_LEVEL, LOOP_V2_MAX_DEPTH,
    LOOP_V2_BODY_MIN, LOOP_V2_BODY_MAX, LOOP_V2_MAX_CYCLES,
    LOOP_V2_MAX_EXPANDED_SLICES, MAX_LOOP_DEPTH, _DECIDE_HINTS, _VERIFY_HINTS,
    _FIX_HINTS, _IMPLEMENT_HINTS, LOOP_PHASES, LOOP_HINT_PHASES,
    LEGACY_EQUAL_ROLE_MARKER, SLICE_ID_RE, LOOP_RESERVED_IDS, ENTRY_HEADER,
    CYCLE_REQUIREMENTS_HEADER, SLICE_COLLAB_RULE, _PATHISH_RE,
)
from .loop import (  # noqa: F401
    _cycle_text_list, _optional_text_list, _optional_entry_list,
    _cycle_blocked_by, _validate_cycle_blocked_by, _loop_cycle_specs,
    _cycles_from_artifact, _loop_body_specs, _expand_loop_node,
    _loop_step_phase, _loop_cycle_signature, _validate_delivery_loop_planning,
    _validate_consumer_loop_refs, _enforce_expanded_slice_budget,
    expand_step_loops, _require_loop_subagent_decisions,
    reject_legacy_cycle_sources,
    _equal_decide_verify_allowed, _validate_loop, _cycle_requirements_block,
    _inject_cycle_requirements,
)
from .normalize import (  # noqa: F401
    _expand_slices, _validate_entry_shapes, _default_loop_body,
    _validate_refactor_cycles, _apply_loop_v2_spec, _loop_kind_of,
    _require_delivery_loop_dependency, _validate_nested_loop_kinds,
    _validate_loop_v2_placement, _v2_loop_limits, _validate_loop_v2_limits,
    _apply_loop_v2_schema, normalize_definition, _plan_steps,
    validate_accepts_task_definition, _validate_accepts_task_steps,
)
from .participants import (  # noqa: F401
    _phase_role, _collect_loop_roles, _workflow_roles, _validate_issue_board,
    _participant_roles, _definition_roles, definition_roles,
    preview_participant_sync, sync_workflow_participants,
)
from .validate import (  # noqa: F401
    _validate_generated_deps, _acceptance_text, _acceptance_kind, _norm_text,
    _slice_acceptance_texts, _deferred_reason, _looks_like_path,
    _exit_criteria_nodes, _definition_deferred, _refs_cover_brief,
    _node_covers, enforce_brief_coverage, expand_brief_refs,
    enforce_brief_verification, _path_prefix, _paths_overlap,
    _validate_slice_plan_payload, _validate_runtime_cycles,
    validate_role_coverage, reject_legacy_top_level_loop, validate_definition,
)
from .slice_plan import (  # noqa: F401
    _slice_context, _loop_spec, _join_instructions, _dynamic_slice_steps,
    build_plan_review, build_cycle_plan_review, _generated_steps_for_plan,
    _insert_generated_steps, _complete_plan_run, expand_approved_plan,
    _insert_runtime_loop_rows, _expand_runtime_consumer_loops,
    _apply_runtime_cycle_plan, apply_slice_plan, _apply_slice_plan_locked,
)
from .create import (  # noqa: F401
    terminate_running_workflows, _terminate_running_workflow,
    pause_workflow, terminate_workflow,
    _clear_restarted_slice_contexts, create_workflow, _create_workflow_locked,
)
