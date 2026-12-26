"""工作流创建、重启终止与 slice 上下文清理。"""
from __future__ import annotations

import copy
import sqlite3
from ...db.v18x_expand import shadow_execution_expand
from ...db.v18x_revision import (
    _binding_map, _required_meeple_keys, shadow_workflow_revision,
)
from ...definition_schema import (
    definition_schema_version,
)
from ... import request_context
from ...util import (
    ConflictError, jdumps, new_id, now_iso,
)
from ...workflow_limits import (
    REWORK_CEILING_CLAMPED_EVENT, effective_rework_limit,
)
from .. import definition_contract, dossier, leases, ledger, weights, workflow_state, workflow_quality
from ..workflow_common import (
    close_step_delegations, get_workflow, logger, workflow_lifecycle_lock,
)
from ._shared import (
    _apply_entry, _insert_workflow_step_row,
)
from .loop import (
    _validate_loop, expand_step_loops, reject_legacy_cycle_sources,
)
from .normalize import (
    _plan_steps, normalize_definition, validate_accepts_task_definition,
)
from .participants import (
    _validate_issue_board, definition_roles, preview_participant_sync,
    sync_workflow_participants,
)
from .validate import (
    validate_role_coverage,
)


def terminate_running_workflows(conn: sqlite3.Connection, task_id: str,
                                reason: str) -> int:
    """人类强制收口时终止该 task 所有 running workflow（保留历史）。"""
    with workflow_lifecycle_lock(
            conn, task_id, required=True, wait_seconds=2.0):
        rows = conn.execute(
            "SELECT id FROM workflows WHERE task_id=? AND status='running'",
            (task_id,)).fetchall()
        now = now_iso()
        for row in rows:
            _terminate_running_workflow(conn, row["id"], reason, now)
        conn.commit()
        return len(rows)


def pause_workflow(conn: sqlite3.Connection, workflow_id: str, *,
                   reason: str, actor: str = "human") -> dict:
    """Pause one workflow by suspending its executing runs.

    The workflow stays ``running`` and its persisted ``role -> snapshot`` map is
    never touched: pausing contains a critically bad release without silently
    switching in-flight versions (#340). A paused run is not auto-recoverable;
    a human must restart or terminate the workflow explicitly.
    """
    row = conn.execute(
        "SELECT task_id, status FROM workflows WHERE id=?",
        (workflow_id,)).fetchone()
    if row is None:
        raise LookupError(f"workflow not found: {workflow_id}")
    from ... import run_status
    from .. import runs as runs_service
    paused: list[str] = []
    with workflow_lifecycle_lock(
            conn, row["task_id"], required=True, wait_seconds=2.0):
        for run_row in conn.execute(
                "SELECT id FROM runs WHERE workflow_id=? AND status IN ("
                + run_status.sql_placeholders(
                    run_status.EXECUTING_RUN_STATUSES) + ")",
                (workflow_id, *run_status.EXECUTING_RUN_STATUSES)).fetchall():
            if runs_service.set_status(
                    conn, run_row["id"], "suspended", commit=False,
                    suspend_kind=runs_service.SUSPEND_WORKFLOW_PAUSED,
                    from_statuses=run_status.EXECUTING_RUN_STATUSES):
                paused.append(run_row["id"])
        ledger.emit_audit(
            conn, role_slug=None, task_id=row["task_id"],
            action="workflow.pause",
            payload={"workflow_id": workflow_id, "task_id": row["task_id"],
                     "paused_runs": paused, "reason": reason, "actor": actor})
        conn.commit()
    return {"workflow_id": workflow_id, "task_id": row["task_id"],
            "paused_runs": paused, "status": row["status"]}


def terminate_workflow(conn: sqlite3.Connection, workflow_id: str, *,
                       reason: str, actor: str = "human") -> dict:
    """Terminate one running workflow; its version map stays fixed (#340)."""
    row = conn.execute(
        "SELECT task_id, status FROM workflows WHERE id=?",
        (workflow_id,)).fetchone()
    if row is None:
        raise LookupError(f"workflow not found: {workflow_id}")
    with workflow_lifecycle_lock(
            conn, row["task_id"], required=True, wait_seconds=2.0):
        terminated = _terminate_running_workflow(
            conn, workflow_id, reason, now_iso())
        ledger.emit_audit(
            conn, role_slug=None, task_id=row["task_id"],
            action="workflow.terminate",
            payload={"workflow_id": workflow_id, "task_id": row["task_id"],
                     "terminated": bool(terminated), "reason": reason,
                     "actor": actor})
        conn.commit()
    return {"workflow_id": workflow_id, "task_id": row["task_id"],
            "terminated": bool(terminated)}


def _terminate_running_workflow(conn: sqlite3.Connection, wid: str, reason: str,
                                now: str, *, carry_reviews: bool = False) -> bool:
    """终止一次执行但保留其 workflow/step/run 历史。终态 workflow 不可再终止。

    返回 workflow 是否真正完成 running -> terminated 的状态迁移；reconcile
    repair 用它判断 changed 计数，避免对已终态的 workflow 虚增。
    """
    from .. import runs as runs_service
    current = conn.execute(
        "SELECT status FROM workflows WHERE id=?", (wid,)).fetchone()
    if current is None or current["status"] != "running":
        return False
    for st in conn.execute(
        "SELECT run_id FROM workflow_steps WHERE workflow_id=? "
        "AND status IN ('running','submitted')", (wid,)
    ).fetchall():
        if st["run_id"]:
            try:
                # 终态不可逆：已完成/失败的 submitted gate run 不能再改 abandoned。
                runs_service.set_status(
                    conn, st["run_id"], "abandoned", ended_at=now,
                    failure_class="workflow_terminated",
                    from_statuses=("created", "projecting", "running",
                                   "suspended", "submitted", "reviewing"))
            except Exception:  # noqa: BLE001
                pass
    for lease in leases.for_workflow(conn, wid):
        if lease.get("status") == "active":
            leases.release(
                conn, lease["id"], commit=False, ignore_inactive=True,
                owner=lease.get("holder") or lease.get("run_id"),
                fence=lease.get("fence"))
    workflow_state.transition_steps(
        conn, wid, "failed", from_statuses=("running", "submitted"),
        fields={"failure_reason": "terminated", "ended_at": now}, now=now)
    workflow_state.transition_steps(
        conn, wid, "skipped", from_statuses=("pending", "rejected"),
        fields={"failure_reason": "terminated", "ended_at": now}, now=now)
    from .. import rework_closure  # lazy: avoid services import cycle
    for row in conn.execute(
            "SELECT step_id FROM workflow_steps WHERE workflow_id=?", (wid,)).fetchall():
        # H9 terminate path: a pending rework decision is moot once the
        # execution is terminated.
        rework_closure.expire_step_escalation(
            conn, wid, row["step_id"], by="system",
            note="workflow_terminated", now=now)
        close_step_delegations(
            conn, wid, row["step_id"], reason="execution_terminated")
    wf = conn.execute(
        "SELECT task_id, execution_no FROM workflows WHERE id=?", (wid,)).fetchone()
    terminated = workflow_state.transition_workflow(
        conn, wid, "terminated", from_statuses=("running",),
        fields={"termination_reason": reason, "terminated_at": now,
                "finished_at": now}, now=now)
    if terminated and not carry_reviews:
        workflow_quality.finish(conn, wid, terminated=True)
    if wf:
        from .. import reviews as reviews_service
        from .. import slice_decisions
        cancelled = slice_decisions.cancel_for_workflow(conn, wid, reason=reason)
        # #290: a terminated run leaves no actionable decision behind.
        cancelled_packets = reviews_service.supersede_pending_packets(
            conn, wid, reason=reason)
        ledger.emit(
            conn, "execution.terminated", task_id=wf["task_id"], workflow_id=wid,
            execution_no=wf["execution_no"], actor_type="human",
            payload={"reason": reason, "cancelled_decisions": cancelled,
                     "cancelled_packets": cancelled_packets},
        )
        dossier.persist(conn, wid, commit=False)
    return bool(terminated)


def _clear_restarted_slice_contexts(conn: sqlite3.Connection, task_id: str) -> None:
    """新 execution 不复用上一次执行的 slice 会话；task 级上下文保留。"""
    roles = [r["role_slug"] for r in conn.execute(
        "SELECT DISTINCT role_slug FROM role_task_sessions WHERE task_id=? "
        "AND (slice_key IS NOT NULL OR task_key LIKE '%::slice::%')",
        (task_id,)).fetchall()]
    if not roles:
        return
    from .. import daemon as daemon_service
    mgr = daemon_service.get_manager()
    for role in roles:
        try:
            if mgr is not None and getattr(mgr, "enabled", False):
                mgr.reset_task_slices(role, task_id)
            else:
                daemon_service.clear_slice_sessions(conn, role, task_id)
        except Exception as exc:  # noqa: BLE001 — new execution is already committed
            logger.warning("slice_context_cleanup_failed task=%s role=%s error=%s",
                           task_id, role, type(exc).__name__)


def create_workflow(conn: sqlite3.Connection, task_id: str, definition: dict,
                    created_by: str = "agent:cindy",
                    *, approved_by: str | None = None,
                    enforce_role_coverage: bool = True,
                    restart_running: bool = False,
                    restart_reason: str | None = None,
                    restart_note: str | None = None,
                    draft_id: str | None = None,
                    reviewed_draft: dict | None = None,
                    sync_participants: bool = False,
                    allow_equal_decide_verify: bool = False,
                    enforce_evidence_contracts: bool = True,
                    evidence_coverage_matrix: dict | None = None) -> dict:
    try:
        with workflow_lifecycle_lock(
                conn, task_id, required=True, wait_seconds=2.0):
            return _create_workflow_locked(
                conn, task_id, definition, created_by,
                approved_by=approved_by,
                enforce_role_coverage=enforce_role_coverage,
                restart_running=restart_running,
                restart_reason=restart_reason,
                restart_note=restart_note,
                draft_id=draft_id, reviewed_draft=reviewed_draft,
                sync_participants=sync_participants,
                allow_equal_decide_verify=allow_equal_decide_verify,
                enforce_evidence_contracts=enforce_evidence_contracts,
                evidence_coverage_matrix=evidence_coverage_matrix)
    except ConflictError as exc:
        # The lifecycle lock rolls back on failure; persist the planning
        # contract failure metric after the lock has released.
        if "evidence contract validation failed" in str(exc):
            from .. import planning_metrics
            planning_metrics.record_contract_validation(
                conn, task_id=task_id, source="workflow_create", failed=True)
            try:
                conn.commit()
            except Exception:  # noqa: BLE001 — metric must not mask the error
                pass
        raise


def _create_workflow_locked(conn: sqlite3.Connection, task_id: str, definition: dict,
                            created_by: str = "agent:cindy",
                            *, approved_by: str | None = None,
                            enforce_role_coverage: bool = True,
                            restart_running: bool = False,
                            restart_reason: str | None = None,
                            restart_note: str | None = None,
                            draft_id: str | None = None,
                            reviewed_draft: dict | None = None,
                            sync_participants: bool = False,
                            allow_equal_decide_verify: bool = False,
                            enforce_evidence_contracts: bool = True,
                            evidence_coverage_matrix: dict | None = None
                            ) -> dict:
    """落板 workflow（Cindy 草案批准后调用）：创建步骤并把任务置为进行中。

    decision 步骤（kind=decision）由决策角色评审后 approve/reject；reject 时把
    on_reject 目标及其到 decision 之间的下游闭包一起重置为 pending。
    `enforce_role_coverage=False` 仅供 human 明确确认“模板未覆盖任务角色”后使用。

    运行中的 workflow 不允许被中途替换。需要换流程时，human 显式确认
    `restart_running=True`：旧执行被标记为 terminated 并保留历史，新执行从第一步重新开始。
    """
    task_row = conn.execute(
        "SELECT status, archived_at FROM tasks WHERE id=?", (task_id,)).fetchone()
    if task_row is None:
        raise LookupError(task_id)
    if task_row["status"] in ("done", "closed") or task_row["archived_at"]:
        raise ConflictError(
            "task is terminal; reopen it before creating a new workflow")

    # #472: a raw v2 Template (Meeple + one writable meeple_role_binding) can
    # be compiled into the workflow at the creation seam too, not only through
    # the board draft path.
    from .. import template_workflow
    from ..quality_reviews import validate_plan_refs
    validate_plan_refs(conn, task_id, definition)
    if template_workflow.is_template_draft(definition):
        try:
            definition = template_workflow.compile_workflow_draft(
                conn, definition, source_task=task_id, created_by=created_by,
                require_subagent_decisions=False,
                enforce_role_coverage=enforce_role_coverage)
        except ConflictError as exc:
            if "evidence contract validation failed" in str(exc):
                from .. import planning_metrics
                planning_metrics.record_contract_validation(
                    conn, task_id=task_id, source="workflow_create",
                    failed=True)
            raise
    if reviewed_draft is not None:
        if (approved_by != "human" or reviewed_draft["id"] != draft_id
                or reviewed_draft["source_task"] != task_id):
            raise ConflictError("复核安排与审批任务不一致")
        workflow_quality.validate(conn, definition)
    elif definition.get(workflow_quality.PLAN) and not (restart_running and created_by == "human"):
        raise ConflictError("含决策与复核安排的工作流必须通过草案评审")
    if enforce_evidence_contracts:
        from .. import clarification
        from .validate import _expand_risk_controls
        brief = clarification.confirmed_brief(conn, task_id)
        if brief and brief.get("risk_review_version") == 1:
            _expand_risk_controls(definition, brief["risks"])
    source_definition = copy.deepcopy(definition)
    reject_legacy_cycle_sources(definition)
    definition = normalize_definition(conn, definition)
    # #251: keep the logical layer before cycle/slice expansion. Template applies
    # carry the original Meeple/Logical Step definition; other definitions use
    # the normalized (still unexpanded) layer.
    logical_definition = copy.deepcopy(
        definition.get("logical_definition") or definition)
    validate_accepts_task_definition(definition)
    contract_definition = definition
    definition = expand_step_loops(conn, definition, task_id=task_id)
    steps = definition.get("steps") or definition.get("children") or []
    if not steps:
        raise ConflictError("workflow has no steps")
    # 交付契约 backstop：源定义里声明过的键必须至少有一个落库步骤携带。
    from .. import deliverables as deliverables_service
    lost = deliverables_service.lost_source_declarations(
        source_definition, steps)
    if lost:
        raise ConflictError(
            "workflow creation lost deliverable declarations: "
            + ", ".join(f"{category}:{ref}" for category, ref in lost))
    required_meeple = _required_meeple_keys(definition)
    if required_meeple:
        bindings = _binding_map(definition)
        missing = [key for key in required_meeple if not bindings.get(key)]
        if missing:
            raise ConflictError(
                "workflow has unbound Meeple: " + ", ".join(missing))

    # 最终审批路径：workflow 角色与任务参与者双向一致。
    # 先补齐 workflow 中的现有角色，再校验 no missing（human 指定角色必须参与）。
    if sync_participants:
        sync_workflow_participants(conn, task_id, definition)
        preview = preview_participant_sync(conn, task_id, definition)
        if preview["add"] or preview["missing"]:
            raise ConflictError(
                "workflow participants are inconsistent: "
                f"add={preview['add']} missing={preview['missing']}")

    # ---- 预校验：id/依赖/环/decision 元数据 ----
    raw, plan = _plan_steps(conn, steps, task_id=task_id)
    _validate_loop(conn, definition, raw, task_id=task_id,
                   allow_equal_decide_verify=allow_equal_decide_verify)
    _validate_issue_board(conn, task_id, definition)
    if enforce_role_coverage:
        validate_role_coverage(conn, task_id, definition)
    from .. import evidence_contract as _evidence_contract
    contract_analysis = None
    if enforce_evidence_contracts:
        contract_analysis = _evidence_contract.validate_definition_contracts(
            conn, task_id, contract_definition, enforce_contracts=True,
            record_metrics=True, metrics_source="workflow_create")
    if (evidence_coverage_matrix is None
            and isinstance(contract_analysis, dict)):
        evidence_coverage_matrix = contract_analysis.get("matrix")

    template_block = definition.get("template") if isinstance(definition.get("template"), dict) else {}
    seed_block = definition.get("template_seed") if isinstance(definition.get("template_seed"), dict) else {}
    template_id = template_block.get("id") or seed_block.get("template_id")
    template_version = template_block.get("version") or seed_block.get("version")
    weight, weight_source, weight_reason = weights.resolve(conn, task_id, definition)
    wf_hash = weights.definition_hash(definition)
    definition_version = definition_schema_version(definition)

    # #338: fix the routable Role set and each Role's published snapshot at
    # creation, so retries/handoffs/child tasks inherit one map instead of
    # re-reading the publish pointer. Roles declared for dynamic routing (loop
    # bodies/slices/external nodes) are included even before they are dispatched.
    from .. import role_space  # lazy: avoid services import cycle
    routable_roles = (set(definition_roles(logical_definition))
                      | set(definition_roles(definition)))
    routable_roles |= {role for (_sid, role, *_rest) in plan if role}
    snapshot_map = role_space.pin_workflow_map(conn, routable_roles)
    snapshot_status = role_space.workflow_snapshot_status(snapshot_map)

    wid = new_id()
    now = now_iso()
    running = conn.execute(
        "SELECT id, execution_no FROM workflows WHERE task_id=? AND status='running' "
        "ORDER BY created_at DESC, rowid DESC", (task_id,)
    ).fetchall()
    if running and not restart_running:
        raise ConflictError(
            "task already has a running workflow; workflow replacement is not allowed. "
            "Terminate the current execution and restart the task instead.")
    previous_workflow_id = None
    if running:
        previous_workflow_id = running[0]["id"]
        reason = (restart_reason or "").strip() or "人工确认终止当前执行并重新开始"
        for old in running:
            _terminate_running_workflow(
                conn, old["id"], reason, now,
                carry_reviews=reviewed_draft is None and created_by == "human")
    else:
        latest = conn.execute(
            "SELECT id FROM workflows WHERE task_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (task_id,),
        ).fetchone()
        previous_workflow_id = latest["id"] if latest else None
    execution_no = conn.execute(
        "SELECT COALESCE(MAX(execution_no), 0) + 1 AS n FROM workflows WHERE task_id=?",
        (task_id,),
    ).fetchone()["n"]
    trace_id = request_context.get_request_id()
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, created_by, "
        "created_at, approved_at, updated_at, template_id, template_version, "
        "previous_workflow_id, execution_no, weight, weight_source, weight_reason, "
        "definition_hash, definition_schema_version, role_snapshot_map, "
        "role_snapshot_status, request_id) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (wid, task_id, jdumps(definition), "running", created_by, now, now, now,
         template_id, template_version, previous_workflow_id, execution_no,
         weight, weight_source, weight_reason, wf_hash, definition_version,
         jdumps(snapshot_map), snapshot_status, trace_id),
    )
    ledger.emit(
        conn, "execution.started", task_id=task_id, workflow_id=wid,
        execution_no=execution_no,
        actor_type="human" if str(created_by).startswith("human") else "role",
        actor=created_by,
        payload={"previous_workflow_id": previous_workflow_id,
                 "template_id": template_id, "template_version": template_version,
                 "weight": weight, "weight_source": weight_source,
                 "definition_hash": wf_hash},
    )
    for sid, role, kind, reviewer, gate, on_reject, max_rework, meta in plan:
        s = raw[sid]
        # #371: persist the normalized effective limit. Unlimited (-1) becomes
        # the configured ceiling when one is set; finite values are unchanged.
        effective_rework = effective_rework_limit(max_rework)
        if effective_rework != max_rework:
            ledger.emit(
                conn, REWORK_CEILING_CLAMPED_EVENT, task_id=task_id,
                workflow_id=wid, step_id=sid, actor_type="system",
                actor="workflow",
                payload={"requested_max_rework": max_rework,
                         "effective_max_rework": effective_rework,
                         "source": "create"})
        step_row = {
            "workflow_id": wid,
            "step_id": sid,
            "title": str(s.get("title") or sid),
            "role_slug": role,
            "instructions": _apply_entry(
                str(s.get("instructions") or s.get("description") or ""),
                s.get("entry")),
            "depends_on_json": jdumps(s.get("depends_on") or []),
            "acceptance_json": jdumps(s.get("acceptance") or []),
            "gate": gate,
            "reviewer": reviewer or None,
            "contract": str(s.get("contract") or "") or None,
            "kind": kind,
            "on_reject_json": jdumps(on_reject),
            "max_rework": effective_rework,
            "rework_count": 0,
            **definition_contract.project_workflow_step_metadata(
                meta, kind=kind,
                evidence_required=(
                    bool(meta["evidence_required"])
                    or (weight == "strict" and kind == "task"))),
            "deliverables_json": jdumps(
                deliverables_service.normalize_declarations(
                    s.get("deliverables"))),
            "stage": s.get("stage"),
            "source_step_id": s.get("source_step_id"),
            "cycle_key": s.get("cycle_key") or s.get("slice_key") or sid,
            "slice_kind": str(s.get("slice_kind") or "plain"),
            "body_step_id": s.get("body_step_id"),
            "loop_id": s.get("loop_id"),
            "loop_header_id": s.get("loop_header_id"),
            "parent_slice_id": s.get("parent_slice_id"),
            "slice_index": s.get("slice_index"),
            "cycle_spec_json": jdumps(s.get("cycle_spec") or {}),
            "status": "pending",
            "updated_at": now,
        }
        _insert_workflow_step_row(conn, step_row)
    from .. import tasks as tasks_service
    if not tasks_service.transition_task(
            conn, task_id, "in_progress",
            from_statuses=("todo", "in_progress", "in_review"),
            fields={"assignee": None, "lease_expires_at": None,
                    "claimed_at": None, "review_rejected_at": None},
            now=now):
        conn.rollback()
        raise ConflictError(
            "task is no longer active; refresh before starting a workflow")
    # 在 in_review 上启动新 workflow 时，旧最终评审失效：已提交/通过的角色
    # 回到 working，让新执行的步骤能正常认领。
    conn.execute(
        "UPDATE task_role_claims SET status='working', submitted_at=NULL, updated_at=? "
        "WHERE task_id=? AND status IN ('submitted','approved')",
        (now, task_id))
    if running:
        note = (restart_note or "").strip()
        body = (
            f"已终止第 {running[0]['execution_no']} 次执行，旧执行记录保留在任务历史中。"
            f"第 {execution_no} 次执行从头开始，系统会尝试清理旧切片会话，也不保证继承旧切片计划。"
            "产物路径和文件指纹仅用于核对，无法恢复文件。"
            f"\n重启原因：{(restart_reason or '').strip() or '人工确认重新执行'}"
        )
        if note:
            body += f"\n用户备注（仅供参考）：{note}"
        ledger.emit_activity(
            conn, task_id=task_id,
            role_slug="human",
            kind="comment",
            payload=jdumps({
                "body": body,
                "event": "workflow_restarted",
                "previous_workflow_id": previous_workflow_id,
                "workflow_id": wid,
                "execution_no": execution_no,
                "reason": (restart_reason or "").strip() or "人工确认重新执行",
                "previous_execution_no": running[0]["execution_no"],
            }),
            now=now)
    if reviewed_draft is not None:
        cur = conn.execute(
            "UPDATE board_drafts SET tree_json=? WHERE id=? AND status='pending' "
            "AND source_task=? AND tree_json=? AND goal IS ?",
            (jdumps(reviewed_draft["tree"]), draft_id, task_id,
             reviewed_draft["tree_json"], reviewed_draft["goal"]))
        if not cur.rowcount:
            raise ConflictError("审批期间提案已变化，请重新核对后再批准")
        workflow_quality.approve(conn, task_id, wid, reviewed_draft, definition)
    elif running and created_by == "human" and restart_running:
        # An unchanged human restart carries existing assignments, never reissues them.
        conn.execute("UPDATE workflow_quality_reviews SET workflow_id=? WHERE workflow_id=?",
                     (wid, previous_workflow_id))
    if draft_id:
        cur = conn.execute(
            "UPDATE board_drafts SET status='approved', decided_at=?, "
            "evidence_coverage_matrix_json=? "
            "WHERE id=? AND status='pending'",
            (now, jdumps(evidence_coverage_matrix)
             if isinstance(evidence_coverage_matrix, dict) else None,
             draft_id))
        if cur.rowcount != 1:
            conn.rollback()
            raise ConflictError(
                "draft state changed; refresh before approving")
    # 工作流落板执行后才创建知识收割提醒；子任务/未规划任务不创建。
    from .. import knowledge_harvest  # 惰性导入，避免 services 循环
    knowledge_harvest.ensure_task_reminder_by_id(conn, task_id)
    shadow_execution_expand(conn, wid)
    # #503: flat/static Step contracts are materialized into the canonical
    # Slice execution projection (loop cycles materialize at Split Plan publish).
    from .. import evidence_contract as _evidence_contract
    from .. import workflow_state as _workflow_state
    flat_nodes = {}
    for node in (contract_definition.get("steps")
                 or contract_definition.get("children") or []):
        if isinstance(node, dict):
            sid = str(node.get("id") or node.get("step_id") or "")
            if sid and not isinstance(node.get("loop"), dict):
                flat_nodes[sid] = node
    for sid, node in raw.items():
        if not isinstance(node, dict) or isinstance(node.get("loop"), dict):
            continue
        if str(node.get("slice_kind") or "") in ("loop_body", "loop_header"):
            continue
        contract_node = flat_nodes.get(sid) or node
        projection = _evidence_contract.materialize_flat_slice_contract(
            contract_node, workflow_id=wid, slice_id=sid)
        if projection is None:
            # Static slice execute step contracts can be declared on the
            # slice-level source and carried onto the generated step; try the
            # expanded node itself when the normal lookup is a no-op.
            projection = _evidence_contract.materialize_flat_slice_contract(
                node, workflow_id=wid, slice_id=sid)
        if projection is None:
            continue
        raw_json, contract_hash = (
            _evidence_contract.dump_slice_evidence_contract(projection))
        _workflow_state.update_step_fields(
            conn, wid, sid,
            {"slice_evidence_contract_json": raw_json,
             "slice_evidence_contract_hash": contract_hash},
            now=now, touch_updated_at=False)
    shadow_workflow_revision(
        conn, wid, definition,
        template_id=template_id, template_version=template_version,
        created_by=created_by, approved_by=approved_by or created_by,
        created_at=now, approved_at=now, definition_hash=wf_hash,
        logical_definition=logical_definition,
        evidence_coverage_matrix=evidence_coverage_matrix,
    )
    conn.commit()
    if previous_workflow_id:
        _clear_restarted_slice_contexts(conn, task_id)
    return get_workflow(conn, wid)  # type: ignore[return-value]
