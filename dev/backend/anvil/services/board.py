"""目标拆解（编排者，§2.7/§3.7）：输入目标 → 产出 draft 任务树 → 人类审阅 → 落板。

骨架版 decompose 用启发式模板产出「根任务 + 调研/实现/验证」子树；真实 LLM 拆解后续
接入编排者运行时。人类确认环节不可自动化：draft 必须 approve 才落板。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from .. import config
from ..definition_schema import definition_schema_version
from ..util import ConflictError, jdumps, jloads, new_id, now_iso
from . import interrupt_policy, workflow_quality
from . import ledger
from . import mention_intent
from .mention_intent import MentionContext

DRAFT_KINDS = {"tasks", "workflow", "workflow_revision", "role_suggestion"}

ROLE_SUGGESTION_CREATE_BIND = "create_bind"
ROLE_SUGGESTION_AUTHORIZE = "authorize"


def role_suggestion_apply_mode(tree: dict) -> str:
    """统一 role_suggestion 的两种语义；历史数据缺省按 create_bind 处理。"""
    raw = str((tree or {}).get("apply_mode") or "").strip().lower()
    if raw in ("", "create_bind", "create+bind"):
        return ROLE_SUGGESTION_CREATE_BIND
    if raw == "authorize":
        return ROLE_SUGGESTION_AUTHORIZE
    return ROLE_SUGGESTION_CREATE_BIND


def validate_role_suggestion_tree(conn: sqlite3.Connection, tree: dict) -> str:
    """校验并返回规范化后的 role_suggestion 模式。"""
    from . import roles as roles_service

    raw = str((tree or {}).get("apply_mode") or "").strip().lower()
    if raw not in ("", "create_bind", "create+bind", "authorize"):
        raise ConflictError(
            f"unsupported role_suggestion apply_mode: {raw or '<empty>'}")
    mode = role_suggestion_apply_mode(tree)
    requested = _authorized_slugs(tree)
    # 自然人不是角色：human/workflow/system 永不进入 Roster 提案。
    reserved = sorted(set(requested) & roles_service.RESERVED_SLUGS)
    if reserved:
        raise ConflictError(
            "role_suggestion cannot use reserved slug(s): "
            f"{', '.join(reserved)}; human is actor_type=human, not a role slug")
    if mode == ROLE_SUGGESTION_AUTHORIZE:
        if not requested:
            raise ConflictError("authorize role_suggestion requires requested_assignees")
        entries = {
            str(item.get("slug") or "").strip(): item
            for item in (tree.get("suggested_roles") or [])
            if isinstance(item, dict)
        }
        for slug in requested:
            if roles_service.get(conn, slug) is not None:
                continue
            entry = entries.get(slug) or {}
            if not (entry.get("display_name") or entry.get("description")
                    or entry.get("responsibilities")):
                raise ConflictError(
                    f"role {slug} does not exist; proposal needs display_name/description")
    else:
        suggested = tree.get("suggested_roles") or tree.get("roles") or []
        if not isinstance(suggested, list) or not suggested:
            raise ConflictError("role_suggestion has no suggested_roles")
    return mode

# 工作流模板库（SOP 预设，MetaGPT 思路）：每条是一串「步骤」；步骤线性依赖上一步。
# 步骤字段：title（前缀）、type、role（角色 slug）。
WORKFLOW_TEMPLATES: dict[str, list[dict]] = {
    "design-dev-test": [
        {"title": "设计", "type": "design", "role": "designer"},
        {"title": "实现", "type": "implementation", "role": "developer"},
        {"title": "测试", "type": "verification", "role": "tester"},
    ],
    "dev-test": [
        {"title": "实现", "type": "implementation", "role": "developer"},
        {"title": "测试", "type": "verification", "role": "tester"},
    ],
    "research-dev": [
        {"title": "调研", "type": "research", "role": "designer"},
        {"title": "实现", "type": "implementation", "role": "developer"},
    ],
    "fix-test": [
        {"title": "修复", "type": "bugfix", "role": "developer"},
        {"title": "测试", "type": "verification", "role": "tester"},
    ],
}


def list_templates() -> list[dict]:
    """返回工作流模板清单（供前端拆解时选择）。"""
    return [
        {"name": name, "steps": [s["title"] for s in steps]}
        for name, steps in WORKFLOW_TEMPLATES.items()
    ]


def decompose(conn: sqlite3.Connection, goal: str, workspace_id: str | None = None,
              created_by: str = "orchestrator", template: str = "design-dev-test") -> dict:
    if not goal:
        raise ValueError("goal is required")
    steps = WORKFLOW_TEMPLATES.get(template, WORKFLOW_TEMPLATES["design-dev-test"])
    ids = [new_id() for _ in steps]
    children = []
    for i, (step, sid) in enumerate(zip(steps, ids)):
        deps = [ids[i - 1]] if i > 0 else []  # 线性依赖上一步
        children.append({
            "id": sid,
            "title": f"{step['title']} — {goal}",
            "type": step["type"],
            "role": step["role"],
            "depends_on": deps,
        })
    tree = {
        "id": new_id(),
        "title": goal,
        "type": "epic",
        "acceptance": [],
        "template": template,
        "children": children,
    }
    did = new_id()
    conn.execute(
        "INSERT INTO board_drafts (id, workspace_id, goal, tree_json, status, created_by, created_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (did, workspace_id, goal, jdumps(tree), "pending", created_by, now_iso()),
    )
    conn.commit()
    return get_draft(conn, did)  # type: ignore[return-value]


def _attach_template_seed(conn: sqlite3.Connection, source_task: str | None,
                          tree: dict) -> dict:
    """把任务的规划种子附着到草案，批准后写进 workflow provenance。"""
    if not source_task:
        return tree
    try:
        seed_row = conn.execute(
            "SELECT plan_seed_json FROM tasks WHERE id=?", (source_task,)).fetchone()
        seed = jloads(seed_row["plan_seed_json"]) if seed_row else None
        if (isinstance(seed, dict) and seed.get("template_id")
                and "template_seed" not in tree):
            tree = dict(tree)
            tree["template_seed"] = seed
    except (sqlite3.Error, TypeError):
        pass
    return tree


def _prepare_legacy_workflow(conn, source_task, tree, *, record_metrics, metrics_source):
    """Shared gates for creation and edits of concrete (pre-Template) drafts."""
    from . import clarification, evidence_contract, workflow

    workflow.reject_legacy_top_level_loop(conn, source_task, tree)
    clarification.enforce_plan_shape(conn, source_task, tree)
    tree = workflow.expand_brief_refs(conn, source_task, tree)
    # Report malformed contracts first. For missing contracts preserve the
    # more actionable brief diagnostics before rejecting the draft.
    has_contracts = evidence_contract.tree_has_contract_fields(tree)
    if has_contracts:
        evidence_contract.validate_definition_contracts(
            conn, source_task, tree, record_metrics=record_metrics,
            metrics_source=metrics_source)
    workflow.enforce_brief_coverage(conn, source_task, tree)
    workflow.enforce_brief_verification(conn, source_task, tree)
    if not has_contracts:
        evidence_contract.validate_definition_contracts(
            conn, source_task, tree, record_metrics=record_metrics,
            metrics_source=metrics_source)
    return tree


def _prepare_draft(conn: sqlite3.Connection, *, kind: str, tree: dict,
                   created_by: str, source_task: str | None,
                   enforce_role_coverage: bool = True,
                   record_metrics: bool = True) -> dict:
    """Run every draft constraint without writing.

    Shared by ``create_draft`` and ``validate_draft`` so a planner can prove a
    draft will be accepted before asking a human to review it.
    """
    kind = str(kind or "tasks")
    if kind not in DRAFT_KINDS:
        raise ConflictError(f"unsupported draft kind: {kind}")
    if kind in ("workflow", "workflow_revision", "role_suggestion") and not source_task:
        raise ConflictError(f"{kind} draft requires source_task")
    if kind == "role_suggestion":
        validate_role_suggestion_tree(conn, tree)
    if (kind == "workflow" and str(created_by).startswith("agent:")
            and isinstance(tree, dict)
            and tree.get("brief_coverage_acknowledged")):
        raise ConflictError(
            "brief coverage acknowledgment is human-only; remove the marker and "
            "cover the confirmed brief acceptance, or ask a human to acknowledge it")
    if kind in ("workflow", "workflow_revision") and source_task:
        from . import clarification
        clarification.assert_workflow_allowed(conn, source_task)
    if kind == "workflow_revision":
        raise ConflictError("workflow_revision must be created via the revision endpoint")
    # A newer draft of the *same* kind supersedes the previous pending one (H5).
    # Different mutation paths (full workflow vs running-workflow revision) still
    # exclude each other so the task never has two competing change proposals.
    if kind in ("workflow", "workflow_revision") and source_task:
        other_kind = ("workflow_revision" if kind == "workflow"
                      else "workflow")
        pending = conn.execute(
            "SELECT id, kind FROM board_drafts WHERE source_task=? AND status='pending' "
            "AND kind=? LIMIT 1", (source_task, other_kind)).fetchone()
        if pending:
            raise ConflictError(
                f"a {pending['kind']} draft is already pending for this task: "
                f"{pending['id']}; resolve it before submitting another")
    from . import knowledge_binding
    # agent 草案严格校验 repo 名（防止 Cindy 编造）；人工草案允许安全的新名字。
    knowledge_binding.normalize_draft_tree(
        conn, tree, strict=not str(created_by).startswith("human"))
    if kind == "workflow":
        from . import clarification
        from . import template_workflow
        from . import workflow as workflow_service
        if (source_task
                and str(created_by).startswith("agent:")
                and not template_workflow.is_template_draft(tree)
                and clarification.confirmed_brief(conn, source_task)):
            raise ConflictError(
                "main planning drafts must use the Template/Meeple chain: "
                "submit schema_version=2 with meeple_slots, meeple_slot and "
                "meeple_role_binding; concrete workflow drafts are legacy "
                "read-only")
        if template_workflow.is_template_draft(tree):
            tree = template_workflow.prepare_workflow_draft(
                conn, tree, source_task=source_task, created_by=created_by,
                require_subagent_decisions=(
                    not str(created_by).startswith("human")),
                enforce_role_coverage=enforce_role_coverage,
                record_metrics=record_metrics)
            return _attach_template_seed(conn, source_task, tree)
        # 把 Cindy 的 slices 确定性展开成每片闭环，并在草案阶段就拦下
        # 「大型多角色但无决策点」的串行工作流，让 planner 当场修正。
        if source_task:
            tree = clarification.apply_confirmed_weight(conn, source_task, tree)
        tree = workflow_service.normalize_definition(conn, tree)
        if source_task:
            tree = _prepare_legacy_workflow(
                conn, source_task, tree, record_metrics=record_metrics,
                metrics_source=f"{kind}_draft")
        workflow_service.validate_definition(
            conn, tree, task_id=source_task,
            require_subagent_decisions=not str(created_by).startswith("human"))
        if enforce_role_coverage:
            workflow_service.validate_role_coverage(conn, source_task, tree)
        tree = _attach_template_seed(conn, source_task, tree)
    return tree


def validate_draft(conn: sqlite3.Connection, *, kind: str, tree: dict,
                   created_by: str, source_task: str | None,
                   enforce_role_coverage: bool = True) -> dict:
    """Validate a draft exactly as ``create_draft`` would, without writing.

    Besides creation constraints, report approval blockers (pending role
    suggestions) so the planner resolves them before pinging a human; otherwise
    the human's approve action would 409.
    """
    prepared = _prepare_draft(
        conn, kind=kind, tree=tree, created_by=created_by,
        source_task=source_task,
        enforce_role_coverage=enforce_role_coverage,
        record_metrics=False)
    kind = str(kind or "tasks")
    if kind in ("workflow", "workflow_revision") and source_task:
        blockers = role_suggestion_blockers(
            conn, source_task, include_unconsumed=(kind == "workflow"))
        if blockers:
            raise RoleSuggestionGateError(blockers)
    result = {
        "ok": True,
        "kind": kind,
        "definition_schema_version": (
            definition_schema_version(prepared)
            if kind == "workflow" and isinstance(prepared, dict) else None),
        "normalized_tree": prepared,
    }
    if kind == "workflow" and isinstance(prepared, dict):
        matrix = _matrix_for_tree(conn, prepared, source_task=source_task)
        if matrix is not None:
            result["evidence_coverage_matrix"] = matrix
        from . import template_v2, template_workflow
        if template_workflow.is_template_draft(prepared):
            warnings = template_v2.loop_dependency_warnings(prepared["steps"])
            if matrix is None:
                warnings.append("证据覆盖矩阵不可用，请核查后再提交。")
            if warnings:
                result["planning_warnings"] = warnings
    return result


def _pending_draft_rows(conn: sqlite3.Connection, *, source_task: str | None,
                        kind: str) -> list[sqlite3.Row]:
    """Pending drafts sharing ``(source_task, kind)``, oldest first.

    ``source_task`` NULL and ``kind`` NULL (legacy rows) compare as empty/
    ``tasks`` so a group matches the shadow read model's grouping.
    """
    return conn.execute(
        "SELECT id FROM board_drafts WHERE status='pending' "
        "AND COALESCE(source_task,'')=COALESCE(?,'') "
        "AND COALESCE(kind,'tasks')=? ORDER BY created_at, rowid",
        (source_task, kind)).fetchall()


def _resolve_draft_todo(conn: sqlite3.Connection, draft_id: str, *, by: str,
                        now: str | None = None) -> bool:
    """Resolve the open approval todo of a draft that reached a terminal state."""
    from . import human_todo_sources

    return bool(human_todo_sources.close_open(
        conn, object_type="board_draft", object_id=draft_id,
        actions=("approve",), by=by, note="draft_decided", now=now))


def _supersede_draft_todos(conn: sqlite3.Connection, draft_ids: list[str], *,
                           new_draft_id: str, now: str) -> int:
    """Supersede open ``board_draft/approve`` todos for replaced drafts.

    Missing or already closed todos are left alone; the materialized state is
    still reconciled by ``human_todos.sync`` when the write flag is on.
    """
    from . import human_todo_sources

    changed = 0
    for did in draft_ids:
        if human_todo_sources.supersede_open(
                conn, object_type="board_draft", object_id=did,
                action="approve",
                successor_key=("board_draft", new_draft_id, "approve"),
                now=now):
            changed += 1
    return changed


def _identical_pending_draft(conn: sqlite3.Connection, *, source_task: str | None,
                             kind: str, goal: str, tree_json: str) -> str | None:
    """Existing pending draft for an identical resubmission, if any.

    A retry must not create a second draft (and a second notification) just
    because the caller did not see the first response.
    """
    row = conn.execute(
        "SELECT id FROM board_drafts WHERE status='pending' "
        "AND COALESCE(source_task,'')=COALESCE(?,'') "
        "AND COALESCE(kind,'tasks')=? AND goal=? AND tree_json=? "
        "ORDER BY created_at, rowid LIMIT 1",
        (source_task, kind, goal, tree_json)).fetchone()
    return str(row["id"]) if row is not None else None


def _materialize_draft_todo(conn: sqlite3.Connection, *, draft_id: str, goal: str,
                            source_task: str | None, kind: str, now: str) -> None:
    """Create/refresh the materialized approval todo for a new pending draft.

    The producer writes immediately so the card appears before the next
    scheduler tick; ``human_todos.sync`` remains the reconciliation seam.
    """
    from . import human_todos

    fields = human_todos.draft_todo_fields(conn, draft_id)
    title = fields["title"] if fields else f"草案审批 — {goal}"
    task_id = fields["task_id"] if fields else source_task
    context = dict(fields["context"]) if fields else {
        "draft_kind": kind or "tasks"}
    human_todos.upsert(
        conn, "board_draft", draft_id, "approve", "l1_gate",
        source="board_draft",
        blocking=True, title=title, task_id=task_id,
        expected_action="批准或驳回该草案",
        context=context,
        provenance="human_todo_sync:board_draft", now=now)


def _supersede_pending_drafts(conn: sqlite3.Connection, *, source_task: str | None,
                              kind: str, new_draft_id: str,
                              now: str | None = None) -> list[str]:
    """Mark prior pending drafts of the same object/kind ``superseded``.

    Supersede is the primary path; ``reap_stale_revision_drafts`` remains the
    TTL fallback for drafts whose base object or task became terminal.
    The caller owns the transaction.
    """
    stamp = now or now_iso()
    old_ids = [str(row["id"]) for row in _pending_draft_rows(
        conn, source_task=source_task, kind=kind)]
    if not old_ids:
        return []
    for did in old_ids:
        conn.execute(
            "UPDATE board_drafts SET status='superseded', decided_at=? "
            "WHERE id=? AND status='pending'", (stamp, did))
    _supersede_draft_todos(conn, old_ids, new_draft_id=new_draft_id, now=stamp)
    return old_ids


def create_draft(conn: sqlite3.Connection, goal: str, tree: dict,
                 created_by: str = "orchestrator", workspace_id: str | None = None,
                 source_task: str | None = None, kind: str = "tasks",
                 enforce_role_coverage: bool = True) -> dict:
    """agent（planner）或人创建工作流草案（P1-0 计划先行）。

    tree 节点字段：id/title/type/role/depends_on/acceptance/scope_paths/description；
    树级 leader 与 feedback_rules 落板时并入子任务描述。
    kind: tasks | workflow | role_suggestion。
    """
    kind = str(kind or "tasks")
    tree = _prepare_draft(
        conn, kind=kind, tree=tree, created_by=created_by,
        source_task=source_task,
        enforce_role_coverage=enforce_role_coverage)
    tree_version = (
        definition_schema_version(tree)
        if kind == "workflow" and isinstance(tree, dict) else None)
    # #281: 由服务端盖章当前已确认简报版本；agent 自带的版本字段不采信。
    brief_version = None
    if kind in ("workflow", "workflow_revision") and source_task:
        from . import clarification
        brief_version = clarification.confirmed_brief_version(conn, source_task)
    existing = _identical_pending_draft(
        conn, source_task=source_task, kind=kind, goal=goal,
        tree_json=jdumps(tree))
    if existing is not None:
        return get_draft(conn, existing)  # type: ignore[return-value]
    did = new_id()
    stamp = now_iso()
    _supersede_pending_drafts(
        conn, source_task=source_task, kind=kind, new_draft_id=did, now=stamp)
    conn.execute(
        "INSERT INTO board_drafts (id, workspace_id, goal, tree_json, status, created_by, "
        "created_at, source_task, kind, tree_schema_version, brief_version) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (did, workspace_id, goal, jdumps(tree), "pending", created_by, stamp,
         source_task, kind, tree_version, brief_version),
    )
    _materialize_draft_todo(
        conn, draft_id=did, goal=goal, source_task=source_task, kind=kind,
        now=stamp)
    conn.commit()
    return get_draft(conn, did)  # type: ignore[return-value]


def _has_add_slices(intent: dict) -> bool:
    add_slices = intent.get("add_slices")
    return isinstance(add_slices, list) and bool(add_slices)


def _revision_destructive(intent: dict) -> bool:
    """True when the intent removes/updates/patches existing structure.

    A pure append may still ``requires_restart`` but remains locally replannable;
    only genuinely destructive changes are irreversibly unsafe.
    """
    return bool(
        intent.get("remove_slices")
        or intent.get("update_slices")
        or intent.get("repair_acceptance_refs")
        or intent.get("patch_steps")
        or intent.get("external_nodes")
    )


def _is_local_extension(intent: dict) -> bool:
    """True only for a pure append: no removals, updates or static patches.

    A local replan can absorb an appended slice; it cannot also carry a
    destructive or static-step change, so those stay on the draft path.
    """
    return _has_add_slices(intent) and not _revision_destructive(intent)


def _revision_scope_step(wf: dict, intent: dict) -> str | None:
    """Return the existing step anchoring the revision's slice/scope, if any.

    For an append this is the last slice's decision step (where the new slice
    attaches). For other intents, the first referenced existing step is used so
    the audit records what the revision targets.

    The ``<plan>.<slice>.decide`` naming convention is owned by the planner /
    slice builder; this helper only *reads* that projection the same way.
    """
    steps = wf.get("steps") or []
    by_id = {str(step.get("step_id") or ""): step for step in steps}

    if _has_add_slices(intent):
        plan_step = next(
            (step for step in steps if step.get("kind") == "plan_slices"), None)
        if plan_step is None:
            return None
        plan = jloads(plan_step.get("plan_json") or "{}", {})
        slices = plan.get("slices") if isinstance(plan, dict) else None
        if not isinstance(slices, list) or not slices:
            return None
        last_slice = str((slices[-1] or {}).get("id") or "")
        if not last_slice:
            return None
        anchor = [
            step for step in steps
            if step.get("source_step_id") == plan_step["step_id"]
            and str(step.get("cycle_key") or step.get("slice_key") or "")
            == last_slice
        ]
        if not anchor:
            return None
        decide_id = f"{plan_step['step_id']}.{last_slice}.decide"
        decide = next(
            (step for step in anchor if step.get("step_id") == decide_id), None)
        return str((decide or anchor[-1]).get("step_id") or "") or None

    for item in intent.get("patch_steps") or []:
        step_id = str((item or {}).get("step_id") or "")
        if step_id in by_id:
            return step_id

    for key in ("update_slices", "remove_slices"):
        for raw in intent.get(key) or []:
            slice_id = str(raw.get("id") if isinstance(raw, dict) else raw)
            if not slice_id:
                continue
            step = next(
                (item for item in steps
                 if str(item.get("cycle_key") or item.get("slice_key") or "")
                 == slice_id), None)
            if step is not None:
                return str(step.get("step_id") or "") or None
    return None


def _consult_revision_interrupt(conn: sqlite3.Connection, wf: dict, wid: str,
                                intent: dict, impact: dict) -> None:
    """Shadow-evaluate (and optionally enforce) interrupt necessity.

    Only genuinely destructive intents carry ``irreversible=True``; a pure
    append that merely needs a restart stays locally replannable. A local replan
    candidate is offered only for a pure append whose anchor step exists.
    """
    if str(impact.get("classification") or "") not in (
            "safe_loop", "safe_future", "safe_external", "requires_restart"):
        return
    step_id = _revision_scope_step(wf, intent)
    local_extension = _is_local_extension(intent)
    request = interrupt_policy.InterruptRequest(
        task_id=str(wf["task_id"]),
        producer="board.create_revision_draft",
        kind=interrupt_policy.InterruptKind.WORKFLOW_REVISION,
        requested_strength=interrupt_policy.InterruptStrength.ASK,
        workflow_id=wid,
        step_id=step_id,
        message=str(impact.get("summary") or ""),
        hints=({"irreversible": True}
               if not impact.get("safe") and _revision_destructive(intent)
               else {}),
        recovery_candidates=(
            (interrupt_policy.RecoveryAction.REPLAN,)
            if local_extension and step_id else ()),
    )
    decision = interrupt_policy.evaluate_interrupt(conn, request)
    interrupt_policy.record_interrupt_decision(conn, request, decision)
    error = interrupt_policy.local_recovery_error(
        decision, prefix="revision_local_recovery",
        suffix=f"{step_id} instead of a workflow revision draft")
    if error is not None:
        # The caller's transaction owns the audit; commit before handing
        # the role an actionable local-recovery error instead of a draft.
        conn.commit()
        raise error


def create_revision_draft(conn: sqlite3.Connection, wid: str, intent: dict,
                          rationale: str, agent: str) -> dict:
    """Cindy 对运行中 workflow 提交增量修订提案（不重启执行）。"""
    from . import roles as roles_service
    from . import tasks as tasks_service
    from . import workflow as workflow_service

    wf = workflow_service.get_workflow(conn, wid)
    if wf is None:
        raise ConflictError(f"workflow {wid} not found")
    task_id = wf["task_id"]
    from . import clarification
    clarification.assert_workflow_allowed(conn, task_id)
    # 预览和落库必须在同一把 task 生命周期锁内：否则 scheduler 可能在两步之间
    # 启动目标步骤，草案一创建就已经 stale。
    with workflow_service.workflow_lifecycle_lock(
            conn, task_id, required=True, wait_seconds=2.0):
        wf = workflow_service.get_workflow(conn, wid)
        if wf is None:
            raise ConflictError(f"workflow {wid} not found")
        reap_stale_revision_drafts(conn, task_id=task_id)
        # The same kind supersedes; a full workflow draft still excludes a
        # revision so the task never carries two competing change proposals.
        pending = conn.execute(
            "SELECT id, kind FROM board_drafts WHERE source_task=? AND status='pending' "
            "AND kind='workflow' LIMIT 1", (task_id,)).fetchone()
        if pending:
            raise ConflictError(
                f"a {pending['kind'] or 'workflow'} draft is already pending: "
                f"{pending['id']}")
        impact = workflow_service.preview_revision(conn, wid, intent)
        if not impact.get("safe"):
            _consult_revision_interrupt(conn, wf, wid, intent, impact)
            # Shadow/ASK audit stays in the caller's transaction and rolls back
            # with the escalation, exactly like the pre-policy behaviour.
            raise workflow_service.RevisionConflict(impact)
        reason = (rationale or "").strip() or "工作流增量修订"
        tree = {
            "schema_version": 1,
            "base_workflow_id": wid,
            "base_execution_no": wf.get("execution_no"),
            "base_updated_at": wf.get("updated_at"),
            "rationale": reason,
            "intent": intent,
            "impact": impact,
        }
        existing = _identical_pending_draft(
            conn, source_task=task_id, kind="workflow_revision", goal=reason,
            tree_json=jdumps(tree))
        if existing is not None:
            # Idempotent retry: same draft, same notification; no supersede.
            return get_draft(conn, existing)  # type: ignore[return-value]
        _consult_revision_interrupt(conn, wf, wid, intent, impact)
        did = new_id()
        stamp = now_iso()
        _supersede_pending_drafts(
            conn, source_task=task_id, kind="workflow_revision",
            new_draft_id=did, now=stamp)
        # #281: 服务端盖章当前已确认简报版本；无确认简报写 NULL。
        brief_version = clarification.confirmed_brief_version(conn, task_id)
        conn.execute(
            "INSERT INTO board_drafts (id, workspace_id, goal, tree_json, status, "
            "created_by, created_at, source_task, kind, brief_version) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (did, None, reason, jdumps(tree), "pending", f"agent:{agent}",
             stamp, task_id, "workflow_revision", brief_version))
        _materialize_draft_todo(
            conn, draft_id=did, goal=reason, source_task=task_id,
            kind="workflow_revision", now=stamp)
        conn.commit()
    sender = roles_service.notification_sender(conn, task_id, f"agent:{agent}")
    tasks_service.mention(
        conn, task_id, sender, "human",
        f"工作流增量修订待审批（workflow {wid}）：{impact.get('summary') or reason}。"
        "批准后原地应用，不会重启当前执行。",
        # 草案本身是收件箱待办；这条只是通知，但 planner run 继续等审批。
        context=MentionContext.DRAFT_READY)
    return get_draft(conn, did)  # type: ignore[return-value]


def reap_stale_revision_drafts(conn: sqlite3.Connection,
                               *, task_id: str | None = None) -> int:
    """清理已失效的 pending workflow_revision 草案，释放 task 的草案互斥锁。

    失效条件：base workflow 缺失/terminated、task done/closed/archived、
    workflow 已 done 且不是 external_nodes 修订、超过 TTL。
    """
    from . import tasks as tasks_service

    clauses = ["kind='workflow_revision'", "status='pending'"]
    params: list = []
    if task_id:
        clauses.append("source_task=?")
        params.append(task_id)
    rows = conn.execute(
        "SELECT id, source_task, tree_json, created_by, created_at "
        "FROM board_drafts WHERE " + " AND ".join(clauses), params).fetchall()
    now = now_iso()
    now_dt = datetime.now(timezone.utc)
    ttl_hours = float(config.REVISION_DRAFT_TTL_HOURS or 0)
    reaped = 0
    for row in rows:
        tree = jloads(row["tree_json"], {})
        if not isinstance(tree, dict):
            tree = {}
        intent = tree.get("intent") if isinstance(tree.get("intent"), dict) else {}
        wid = str(tree.get("base_workflow_id") or "")
        wf = (conn.execute(
            "SELECT status FROM workflows WHERE id=?", (wid,)).fetchone()
            if wid else None)
        task = (conn.execute(
            "SELECT status, archived_at FROM tasks WHERE id=?",
            (row["source_task"],)).fetchone() if row["source_task"] else None)
        reason = None
        if wf is None:
            reason = "base workflow missing"
        elif wf["status"] == "terminated":
            reason = "base workflow terminated"
        elif task is None or task["status"] in ("done", "closed") \
                or task["archived_at"]:
            reason = "task is terminal"
        elif wf["status"] == "done" and not intent.get("external_nodes"):
            reason = "workflow is done; normal revision cannot be applied"
        elif ttl_hours > 0:
            try:
                created = datetime.fromisoformat(str(row["created_at"]))
                if created.tzinfo is None:
                    created = created.replace(tzinfo=timezone.utc)
                if (now_dt - created).total_seconds() > ttl_hours * 3600:
                    reason = "revision draft expired"
            except (TypeError, ValueError):
                pass
        if not reason:
            continue
        cur = conn.execute(
            "UPDATE board_drafts SET status='rejected', decided_at=? "
            "WHERE id=? AND status='pending'", (now, row["id"]))
        if cur.rowcount != 1:
            continue
        reaped += 1
        _resolve_draft_todo(conn, str(row["id"]), by="system", now=now)
        creator = str(row["created_by"] or "").strip()
        if creator.startswith("agent:"):
            creator = creator[6:]
        if creator and row["source_task"]:
            try:
                tasks_service.mention(
                    conn, row["source_task"], "human", creator,
                    f"修订草案 {row['id']} 已自动失效（{reason}）；"
                    "请重新读取当前执行状态后再提交。")
            except Exception:  # noqa: BLE001 —— 通知失败不影响失效
                pass
    conn.commit()
    return reaped


def update_draft(conn: sqlite3.Connection, did: str, tree: dict,
                 goal: str | None = None, workspace_id: str | None = None,
                 by: str = "human") -> dict:
    """人工编辑 pending workflow 草案；仍然保持 pending，等待原 HITL 审批。"""
    draft = get_draft(conn, did)
    if draft is None:
        raise LookupError(did)
    if draft.get("status") != "pending":
        raise ConflictError(f"draft {did} is {draft.get('status')}, expected pending")
    if (draft.get("kind") or "tasks") != "workflow":
        raise ConflictError("only pending workflow drafts can be edited")
    source_task = draft.get("source_task")
    if not source_task:
        raise ConflictError("workflow draft missing source_task")
    from . import template_workflow
    from . import workflow as workflow_service
    # Legacy graph editors only send the fields they understand. Explicit []
    # removes the arrangements. Omission must not silently drop them.
    original = draft.get("tree") or {}
    for field in (workflow_quality.PLAN, "quality_review_refs"):
        if field in original and field not in tree:
            tree = {**tree, field: original[field]}
    if str(by).startswith("agent:") and tree.get("brief_coverage_acknowledged"):
        raise ConflictError(
            "brief coverage acknowledgment is human-only; remove the marker")
    if (template_workflow.is_template_draft(draft.get("tree") or {})
            and not template_workflow.is_template_draft(tree)):
        raise ConflictError(
            "this pending draft uses the Template/Meeple layer; "
            "keep schema_version=2 with meeple_slots and meeple_role_binding")
    if (str(draft.get("created_by") or "").startswith("agent:")
            and not template_workflow.is_template_draft(tree)):
        from . import clarification as clarification_service
        if clarification_service.confirmed_brief(conn, source_task):
            raise ConflictError(
                "main planning drafts must use the Template/Meeple chain: "
                "keep schema_version=2 with meeple_slots, meeple_slot and "
                "meeple_role_binding; concrete workflow drafts are legacy "
                "read-only")
    if template_workflow.is_template_draft(tree):
        tree = template_workflow.prepare_workflow_draft(
            conn, tree, source_task=source_task, created_by=by,
            require_subagent_decisions=(
                str(draft.get("created_by") or "").startswith("agent:")),
            enforce_role_coverage=True, record_metrics=True)
    else:
        tree = workflow_service.normalize_definition(conn, tree)
        tree = _prepare_legacy_workflow(
            conn, source_task, tree, record_metrics=True,
            metrics_source="workflow_draft_update")
        workflow_service.validate_definition(conn, tree, task_id=source_task)
        workflow_service.validate_role_coverage(conn, source_task, tree)
    cur = conn.execute(
        "UPDATE board_drafts SET goal=COALESCE(?, goal), workspace_id=COALESCE(?, workspace_id), "
        "tree_json=?, tree_schema_version=? WHERE id=? AND status='pending' AND tree_json=?",
        (goal, workspace_id, jdumps(tree), definition_schema_version(tree), did, draft["tree_json"]),
    )
    if not cur.rowcount:
        raise ConflictError("草案已更新或已处置，请刷新后再编辑")
    _materialize_draft_todo(conn, draft_id=did, goal=goal or draft["goal"],
                            source_task=source_task, kind="workflow", now=now_iso())
    ledger.emit_activity(
        conn, task_id=source_task,
        role_slug=by,
        kind="comment",
        payload=jdumps({"body": "人工在模板工作台更新了工作流草案，等待审批。"}),
        now=now_iso())
    conn.commit()
    return get_draft(conn, did)  # type: ignore[return-value]


def _matrix_for_tree(conn: sqlite3.Connection | None, tree: dict,
                     *, source_task: str | None = None) -> dict | None:
    """Best-effort Evidence Coverage Matrix for draft approval display (#501)."""
    if not isinstance(tree, dict):
        return None
    from . import evidence_contract, template_workflow
    template = template_workflow.is_template_draft(tree)
    mapping = (tree.get("meeple_role_binding")
               if isinstance(tree.get("meeple_role_binding"), dict) else None)
    try:
        return evidence_contract.matrix_for_definition(
            conn, source_task, tree, template=template,
            role_mapping=mapping)
    except Exception:  # noqa: BLE001——读模型降级不阻断草案读取
        return None


def _decorate_draft(d: dict, conn: sqlite3.Connection | None = None) -> dict:
    """Expose read-only Template/Meeple fields for template-layer drafts."""
    from . import template_workflow
    tree = d.get("tree") or {}
    if template_workflow.is_template_draft(tree):
        d["template_mode"] = True
        d["meeple_role_binding"] = dict(tree.get("meeple_role_binding") or {})
        d["meeple_slots"] = [
            dict(slot) for slot in (tree.get("meeple_slots") or [])
            if isinstance(slot, dict)
        ]
    if (d.get("kind") or "tasks") == "workflow" and isinstance(tree, dict):
        d["draft_revision"] = workflow_quality.revision(d)
        persisted = jloads(
            d.get("evidence_coverage_matrix_json"), None)
        if isinstance(persisted, dict):
            d["evidence_coverage_matrix"] = persisted
        else:
            matrix = _matrix_for_tree(
                conn, tree, source_task=d.get("source_task"))
            if matrix is not None:
                d["evidence_coverage_matrix"] = matrix
    return d


def _load_draft(conn: sqlite3.Connection, did: str) -> dict | None:
    r = conn.execute("SELECT * FROM board_drafts WHERE id=?", (did,)).fetchone()
    if not r:
        return None
    d = dict(r)
    d["tree"] = jloads(d.get("tree_json"), {})  # 保留 tree_json（契约），另附解析后 tree
    return d


def get_draft(conn: sqlite3.Connection, did: str) -> dict | None:
    draft = _load_draft(conn, did)
    return _decorate_draft(draft, conn) if draft else None


def list_drafts(conn: sqlite3.Connection, workspace_id: str | None = None,
                source_task: str | None = None) -> list[dict]:
    q = "SELECT * FROM board_drafts"
    clauses, params = [], []
    if workspace_id:
        clauses.append("workspace_id=?")
        params.append(workspace_id)
    if source_task:
        clauses.append("source_task=?")
        params.append(source_task)
    if clauses:
        q += " WHERE " + " AND ".join(clauses)
    q += " ORDER BY created_at DESC"
    out = []
    for r in conn.execute(q, params):
        d = dict(r)
        d["tree"] = jloads(d.get("tree_json"), {})
        _decorate_draft(d, conn)
        kind = d.get("kind") or "tasks"
        if kind in ("workflow", "workflow_revision") and d.get("source_task"):
            d["role_suggestion_blockers"] = role_suggestion_blockers(
                conn, d["source_task"],
                include_unconsumed=(kind == "workflow"))
        out.append(d)
    return out


def _authorized_slugs(tree: dict) -> list[str]:
    raw = tree.get("requested_assignees")
    if not isinstance(raw, list):
        raw = tree.get("suggested_roles") or []
    out: list[str] = []
    for item in raw:
        slug = str(item.get("slug") or "").strip() if isinstance(item, dict) else str(item).strip()
        if slug:
            out.append(slug)
    return list(dict.fromkeys(out))


def authorized_assignee_additions(conn: sqlite3.Connection, task_id: str) -> set[str]:
    """返回 human 已批准、但由 planner 自行创建/绑定的角色白名单。"""
    out: set[str] = set()
    rows = conn.execute(
        "SELECT tree_json FROM board_drafts WHERE source_task=? "
        "AND kind='role_suggestion' AND status='approved'", (task_id,)).fetchall()
    for row in rows:
        tree = jloads(row["tree_json"], {})
        if role_suggestion_apply_mode(tree) == ROLE_SUGGESTION_AUTHORIZE:
            out.update(_authorized_slugs(tree))
    return out


def authorized_role_creations(conn: sqlite3.Connection,
                              task_id: str | None = None) -> set[str]:
    """human 已批准、允许 planner 创建的新角色 slug 白名单。

    `role_suggestion` 的 authorize 模式只授权“先提案、批准后创建”；直接调用
    `/roles/expand` 必须命中这里，否则就是绕过 HITL 新建角色。
    """
    clauses = ["kind='role_suggestion'", "status='approved'"]
    params: list = []
    if task_id:
        clauses.append("source_task=?")
        params.append(task_id)
    rows = conn.execute(
        f"SELECT tree_json FROM board_drafts WHERE {' AND '.join(clauses)}", params
    ).fetchall()
    out: set[str] = set()
    for row in rows:
        tree = jloads(row["tree_json"], {})
        if role_suggestion_apply_mode(tree) == ROLE_SUGGESTION_AUTHORIZE:
            out.update(_authorized_slugs(tree))
    return out


def running_workflow_roles(conn: sqlite3.Connection,
                           task_id: str) -> tuple[str | None, set[str]]:
    """返回 (running workflow id, definition roles)；没有运行中 workflow 时 id=None。"""
    row = conn.execute(
        "SELECT id, definition_json FROM workflows WHERE task_id=? AND status='running' "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (task_id,)).fetchone()
    if row is None:
        return None, set()
    from . import workflow as workflow_service
    definition = jloads(row["definition_json"], {})
    return row["id"], set(workflow_service.definition_roles(definition))


class RoleSuggestionGateError(ConflictError):
    """工作流审批被未解决的角色建议阻塞。"""

    def __init__(self, blockers: list[dict]):
        ids = "、".join(str(b.get("draft_id") or "?") for b in blockers)
        super().__init__(f"workflow approval blocked by role suggestions: {ids}")
        self.impact = {"role_suggestion_blockers": blockers}


def role_suggestion_blockers(conn: sqlite3.Connection, task_id: str, *,
                             include_unconsumed: bool = True) -> list[dict]:
    """返回阻止工作流批准的角色建议。

    pending 的角色建议无论角色是否已绑定都必须先由 human 批准/驳回；
    approved + authorize 的建议还要求角色已创建且已绑定到任务。
    """
    from . import roles as roles_service

    rows = conn.execute(
        "SELECT id, status, created_at, tree_json FROM board_drafts "
        "WHERE source_task=? AND kind='role_suggestion' "
        "AND status IN ('pending','approved') ORDER BY created_at, id",
        (task_id,),
    ).fetchall()
    if not rows:
        return []
    task = conn.execute(
        "SELECT planner FROM tasks WHERE id=?", (task_id,)).fetchone()
    planner = task["planner"] if task else None
    from . import tasks as tasks_service
    bound = tasks_service.roster_role_set(conn, task_id)
    blockers: list[dict] = []
    for row in rows:
        tree = jloads(row["tree_json"], {})
        mode = role_suggestion_apply_mode(tree)
        requested = _authorized_slugs(tree)
        if not requested:
            continue
        missing = [slug for slug in requested
                   if roles_service.get(conn, slug) is None]
        unbound = [slug for slug in requested if slug not in bound]
        base = {
            "draft_id": row["id"],
            "status": row["status"],
            "apply_mode": mode,
            "requested_assignees": requested,
            "missing_roles": missing,
            "unbound_roles": unbound,
            "planner": planner,
            "created_at": row["created_at"],
        }
        if row["status"] == "pending":
            blockers.append({
                **base,
                "reason": "pending_role_suggestion",
            })
        elif include_unconsumed and mode == ROLE_SUGGESTION_AUTHORIZE:
            if missing or unbound:
                blockers.append({
                    **base,
                    "reason": "authorization_not_consumed",
                })
    return blockers


def propose_assignee_additions(conn: sqlite3.Connection, task_id: str, agent: str,
                               roles: list[str], reason: str | None = None) -> dict:
    """任务已有 Roster 时的角色追加提案：复用 role_suggestion，等待 human 审批。

    批准只授权 planner 自行创建/绑定，不替 planner 创建角色（apply_mode=authorize）。
    同一任务已有 pending 提案时合并角色并提示 human，避免重复草案。
    """
    from . import roles as roles_service
    from . import tasks as tasks_service

    requested = list(dict.fromkeys(str(r).strip() for r in roles if str(r).strip()))
    entries = []
    for slug in requested:
        role = roles_service.get(conn, slug) or {}
        entries.append({"slug": slug,
                        "display_name": role.get("display_name") or slug,
                        "reason": reason or "planner 请求追加任务角色"})
    reason = reason or f"追加任务角色：{', '.join(requested)}"

    pending = None
    for row in conn.execute(
        "SELECT id, tree_json FROM board_drafts WHERE source_task=? "
        "AND kind='role_suggestion' AND status='pending' ORDER BY created_at DESC",
        (task_id,)
    ).fetchall():
        tree = jloads(row["tree_json"], {})
        if role_suggestion_apply_mode(tree) == ROLE_SUGGESTION_AUTHORIZE:
            pending = (row["id"], tree)
            break

    if pending:
        draft_id, tree = pending
        merged = list(dict.fromkeys([*_authorized_slugs(tree), *requested]))
        prior = {str(x.get("slug") or "").strip(): x
                 for x in (tree.get("suggested_roles") or []) if isinstance(x, dict)}
        merged_entries = []
        for slug in merged:
            role = roles_service.get(conn, slug) or {}
            entry = {**(prior.get(slug) or {}),
                     **next((e for e in entries if e["slug"] == slug), {})}
            entry["slug"] = slug
            entry["display_name"] = (role.get("display_name")
                                     or entry.get("display_name") or slug)
            entry["reason"] = (entry.get("reason") or reason
                               or "planner 请求追加任务角色")
            merged_entries.append(entry)
        tree = {**tree, "apply_mode": "authorize", "rationale": reason,
                "requested_assignees": merged, "suggested_roles": merged_entries}
        conn.execute("UPDATE board_drafts SET tree_json=? WHERE id=?",
                     (jdumps(tree), draft_id))
        revised = True
    else:
        tree = {"apply_mode": "authorize", "rationale": reason,
                "requested_assignees": requested, "suggested_roles": entries}
        draft = create_draft(conn, goal=reason, tree=tree,
                             created_by=f"agent:{agent}", source_task=task_id,
                             kind="role_suggestion")
        draft_id = draft["id"]
        revised = False

    sender = roles_service.notification_sender(conn, task_id, f"agent:{agent}")
    task_row = conn.execute("SELECT title FROM tasks WHERE id=?", (task_id,)).fetchone()
    task_title = (task_row["title"] if task_row else "") or "当前任务"
    names = "、".join(str(e.get("display_name") or e["slug"]) for e in entries)
    reason_text = (reason or "").strip()
    if not reason_text or reason_text.startswith("追加任务角色："):
        reason_text = "现有角色无法覆盖该任务所需能力"
    tasks_service.mention(
        conn, task_id, sender, "human",
        f"任务「{task_title}」的角色追加提案{'已更新' if revised else '已提交'}：{names}。"
        f"原因：{reason_text}。请在任务页的草案中批准或驳回；"
        "批准只授权 planner 后续绑定这些角色，不会立即开始执行。",
        # 草案本身是收件箱待办；这条只是通知，planner run 继续等审批。
        context=MentionContext.DRAFT_READY)
    return get_draft(conn, draft_id)  # type: ignore[return-value]


def _approve_assignee_authorization(conn: sqlite3.Connection, draft: dict,
                                    task: dict, tree: dict
                                    ) -> tuple[dict | None, str | None, dict]:
    """批准「角色追加授权」：已有角色由 planner 绑定，缺失角色由 planner 创建。

    批准本身仍不创建/不绑定角色，但会返回结构化 outcome，供 API 立即唤醒
    planner；在工作流审批门禁中，只有 requested_assignees 全部创建并绑定后
    才能继续批准工作流。
    """
    from . import roles as roles_service
    from . import tasks as tasks_service

    requested = _authorized_slugs(tree)
    if not requested:
        raise ConflictError("role addition proposal has no requested roles")
    entries = {str(item.get("slug") or "").strip(): item
               for item in (tree.get("suggested_roles") or [])
               if isinstance(item, dict)}
    for slug in requested:
        role = roles_service.get(conn, slug)
        if role is None:
            # 允许“先提案、批准后再创建”：提案必须带足够的角色画像供 human 审阅。
            entry = entries.get(slug) or {}
            if not (entry.get("display_name") or entry.get("description")
                    or entry.get("responsibilities")):
                raise ConflictError(
                    f"role {slug} does not exist; proposal needs display_name/description")
            continue
        if not role.get("enabled", True):
            raise ConflictError(f"role {slug} is disabled")

    now = now_iso()
    summary = "、".join(requested)
    cur = conn.execute(
        "UPDATE board_drafts SET status='approved', decided_at=? "
        "WHERE id=? AND status='pending'", (now, draft["id"]))
    if cur.rowcount != 1:
        raise ConflictError(
            f"draft {draft['id']} state changed; refresh before approving")
    task_id = task["id"]
    ledger.emit_activity(
        conn, task_id=task_id,
        role_slug="human",
        kind="comment",
        payload=jdumps({"body": f"已批准角色追加：{summary}。由 planner 创建/绑定。"}),
        now=now)
    creator = str(draft.get("created_by") or "").strip()
    if creator.startswith("agent:"):
        creator = creator[6:]
    target = creator or str(task.get("planner") or "")
    if target:
        tasks_service.mention(
            conn, task_id, "human", target,
            f"角色追加提案已批准：{summary}。如需创建角色，执行 "
            f"`anvil role expand --slug <已批准 slug>`（必须是 {summary} 之一），再 "
            f"`anvil task assign {task_id} --assignees {','.join(requested)}`。")

    bound = tasks_service.roster_role_set(conn, task_id)
    already_bound = [slug for slug in requested if slug in bound]
    missing = [slug for slug in requested if roles_service.get(conn, slug) is None]
    needs_planner = [slug for slug in requested if slug not in bound]
    already_satisfied = not missing and not needs_planner
    outcome = {
        "draft_id": draft["id"],
        "task_id": task_id,
        "apply_mode": ROLE_SUGGESTION_AUTHORIZE,
        "action": "authorized",
        "authorized": requested,
        "created": [],
        "bound": [],
        "already_bound": already_bound,
        "needs_creation": missing,
        "needs_planner": needs_planner,
        "already_satisfied": already_satisfied,
        "planner": target,
        "wake": "not_needed" if already_satisfied else "pending",
        "warning": None if already_satisfied else (
            f"authorization approved; planner must create/bind: {summary}"),
    }
    return None, outcome["warning"], outcome

def _approve_role_suggestion(conn: sqlite3.Connection, draft: dict,
                             by: str) -> tuple[dict | None, str | None, dict]:
    from .. import config
    from . import roles as roles_service
    from . import tasks as tasks_service
    from . import utility as utility_service

    task_id = draft.get("source_task")
    task = tasks_service.get(conn, task_id) if task_id else None
    if task is None:
        raise ConflictError("role_suggestion source_task not found")

    tree = draft.get("tree") or {}
    if role_suggestion_apply_mode(tree) == ROLE_SUGGESTION_AUTHORIZE:
        return _approve_assignee_authorization(conn, draft, task, tree)
    suggested = tree.get("suggested_roles") or tree.get("roles") or []
    if not isinstance(suggested, list) or not suggested:
        raise ConflictError("role_suggestion has no suggested_roles")
    if len(suggested) > 10:
        raise ConflictError("too many suggested roles (max 10)")

    existing_slugs: list[str] = []
    to_create: list[tuple[str, str, dict]] = []
    seen: set[str] = set()
    for item in suggested:
        if not isinstance(item, dict):
            raise ConflictError("suggested role must be an object")
        slug = roles_service.validate_slug(str(item.get("slug") or ""))
        display = str(item.get("display_name") or "").strip()
        if not display:
            raise ConflictError(f"role {slug}: display_name required")
        if slug == roles_service.ONBOARDING_SLUG or item.get("kind") == "onboarding":
            raise ConflictError(f"role {slug}: onboarding assistant cannot be suggested")
        if slug in seen:
            continue
        seen.add(slug)
        if roles_service.get(conn, slug) is not None:
            existing_slugs.append(slug)
            continue
        requested_runtime = item.get("runtime")
        if isinstance(requested_runtime, dict):
            requested_runtime = requested_runtime.get("id")
        requested_runtime = str(requested_runtime or "").strip() or None
        try:
            runtime_id = utility_service.resolve_runtime_id(conn, requested_runtime)
        except Exception as exc:  # noqa: BLE001
            raise ConflictError(f"role {slug}: {exc}") from exc
        definition = {
            k: item[k] for k in (
                "description", "workspace", "tools", "concurrency", "capabilities",
                "working_mode", "skill_description", "responsibilities", "system_prompt",
            ) if item.get(k) is not None
        }
        definition["kind"] = "member"
        definition["runtime"] = {"id": runtime_id}
        definition.setdefault("workspace", {"repos": []})
        definition.setdefault("tools", {})
        definition.setdefault("concurrency", {"max_parallel": 2})
        to_create.append((slug, display, definition))

    bind = list(dict.fromkeys(existing_slugs + [s for s, _, _ in to_create]))
    running_id, running_roles = running_workflow_roles(conn, task_id)
    uncovered = [slug for slug in bind if slug not in running_roles]
    if running_id and uncovered:
        raise ConflictError(
            f"task has a running workflow ({running_id}) that does not assign roles: "
            f"{', '.join(uncovered)}. Submit a workflow revision that includes them "
            "and get it approved before binding these roles.")

    current_roles = conn.execute("SELECT COUNT(*) AS n FROM roles").fetchone()["n"]
    if current_roles + len(to_create) > config.MAX_ROLES:
        raise ConflictError(
            f"role limit {config.MAX_ROLES} would be exceeded "
            f"({current_roles} + {len(to_create)})")

    prior_bound = tasks_service.roster_role_set(conn, task_id)
    created: list[str] = []
    try:
        for slug, display, definition in to_create:
            roles_service.create(conn, slug=slug, display_name=display, definition=definition)
            created.append(slug)
    except Exception as exc:  # noqa: BLE001
        roles_service.rollback_created(conn, created)
        raise ConflictError(f"failed to create suggested roles: {exc}") from exc

    try:
        tasks_service.add_assignees(conn, task_id, bind)
    except Exception as exc:  # noqa: BLE001
        roles_service.rollback_created(conn, created)
        raise ConflictError(f"failed to bind suggested roles: {exc}") from exc

    now = now_iso()
    summary = "、".join(bind)
    ledger.emit_activity(
        conn, task_id=task_id,
        role_slug="human",
        kind="comment",
        payload=jdumps({"body": f"已批准角色建议，创建/绑定：{summary}。"}),
        now=now)
    cur = conn.execute(
        "UPDATE board_drafts SET status='approved', decided_at=? "
        "WHERE id=? AND status='pending'", (now, draft["id"]))
    if cur.rowcount != 1:
        raise ConflictError(
            f"draft {draft['id']} state changed; refresh before approving")
    # Binding is complete. Only a matching planning run can require continuation.
    # Check after the entire approval batch has landed.
    warning = None if to_create else f"all suggested roles already exist; bound only: {summary}"
    outcome = {
        "draft_id": draft["id"],
        "task_id": task_id,
        "apply_mode": ROLE_SUGGESTION_CREATE_BIND,
        "action": "created_and_bound" if created else "bound_existing",
        "created": created,
        "bound": bind,
        "already_bound": [slug for slug in bind if slug in prior_bound],
        "needs_creation": [],
        "needs_planner": [],
        "already_satisfied": True,
        "planner": task.get("planner"),
        "wake": "not_needed",
        "warning": warning,
    }
    return None, warning, outcome


ROLE_APPROVAL_WAKE = "planner.role_approval:"


def role_approval_target(conn, task_id: str, planner: str, draft_id: str) -> dict | None:
    """An approval may continue its author's initial plan, never start a new one."""
    if not planner or planner == "human":
        return None
    rows = conn.execute("""
        SELECT r.*, d.tree_json AS suggestion FROM board_drafts d
        JOIN tasks t ON t.id=d.source_task
        JOIN runs r ON r.task_id=t.id AND r.role_slug=t.planner
        JOIN roles p ON p.slug=t.planner
        WHERE d.id=? AND d.kind='role_suggestion' AND d.status='approved'
          AND t.id=? AND t.planner=? AND d.created_by='agent:' || t.planner
          AND t.archived_at IS NULL AND t.status IN ('todo','in_progress')
          AND p.enabled=1 AND t.clarification_status NOT IN ('in_progress','stale')
          AND r.stage='planning' AND r.started_at<=d.created_at
          AND r.workflow_id IS NULL AND r.step_id IS NULL AND r.cycle_key IS NULL
          AND (r.brief_version IS NULL OR
               (t.clarification_status='confirmed' AND r.brief_version=t.intent_brief_version))
          AND (r.status IN ('running','projecting')
               OR (r.status='suspended' AND r.suspend_kind='idle'))
          AND NOT EXISTS (SELECT 1 FROM runs newer WHERE newer.task_id=t.id
                          AND newer.role_slug=t.planner AND newer.stage='planning'
                          AND newer.started_at>r.started_at)
          AND NOT EXISTS (SELECT 1 FROM workflows WHERE task_id=t.id)
          AND NOT EXISTS (SELECT 1 FROM board_drafts b WHERE b.source_task=t.id
                          AND b.kind IN ('workflow','workflow_revision') AND b.status='pending')
        LIMIT 2""", (draft_id, task_id, planner)).fetchall()
    if len(rows) != 1 or role_suggestion_blockers(conn, task_id):
        return None
    run = dict(rows[0])
    requested = _authorized_slugs(jloads(run.pop("suggestion"), {}))
    assigned = {row[0] for row in conn.execute(
        "SELECT a.role_slug FROM task_assignees a JOIN roles p ON p.slug=a.role_slug "
        "WHERE a.task_id=? AND p.enabled=1", (task_id,))}
    if not requested or not assigned.issuperset(requested):
        return None
    return run


def _queue_role_continuations(conn, outcomes: dict) -> None:
    from . import wake

    for did, outcome in outcomes.items():
        if not outcome["already_satisfied"]:
            continue  # authorize still needs the planner to create or bind roles.
        task_id, planner = outcome["task_id"], outcome.get("planner")
        run = role_approval_target(conn, task_id, planner, did)
        if not run:
            continue
        wake.enqueue(
            conn, task_id=task_id, role_slug=planner,
            reason=ROLE_APPROVAL_WAKE + run["id"], idempotency_key=ROLE_APPROVAL_WAKE + did,
            note="人工已批准角色建议，角色已绑定。重新读取当前简报、任务参与者和待审草案。"
                 "请继续规划并提交工作流草案供人工审批，不重复创建角色或草案，不直接执行。")
        outcome.update(wake="pending", run_id=run["id"])


def approve(conn: sqlite3.Connection, draft_ids: list[str], by: str = "human",
            *, restart_running: bool = False, restart_reason: str | None = None,
            restart_note: str | None = None,
            quality_review_plan: list[dict] | None = None,
            expected_draft_revision: str | None = None) -> dict:
    # #479: draft approval is a protected L1 human-only gate. The API/use-case
    # layer already requires a human principal; keep the service seam closed too.
    if str(by or "human") != "human":
        raise PermissionError("only a human can approve board drafts")
    landed: list[str] = []
    replans: list[dict] = []
    warnings: list[str] = []
    participants_added: dict[str, list[str]] = {}
    role_suggestions: dict[str, dict] = {}
    template_bindings: dict[str, dict] = {}
    # 批量审批先 preflight：任一 draft 已失效就整批拒绝，避免部分落地后
    # 后面的 draft 再报 409。
    drafts: list[dict] = []
    for did in draft_ids:
        draft = _load_draft(conn, did)
        if draft is None or draft["status"] != "pending":
            raise ConflictError(
                f"draft {did} is missing or not pending; refresh before approving")
        kind = draft.get("kind") or "tasks"
        # #281: 审批前比对草案盖章的简报版本；NULL 版本（legacy/模板）保持现状。
        if kind in ("workflow", "workflow_revision") and draft.get("source_task"):
            recorded = draft.get("brief_version")
            if recorded is not None:
                from . import clarification as clarification_service
                current = clarification_service.confirmed_brief_version(
                    conn, draft["source_task"])
                if current is None or int(current) != int(recorded):
                    raise ConflictError(
                        f"brief changed after this draft was created: draft {did} "
                        f"recorded brief version {int(recorded)}, current version is "
                        f"{current if current is not None else 'unconfirmed'}; "
                        "regenerate the draft against the current brief before approval")
        drafts.append(draft)
    workflow_quality.prepare_approval(drafts, quality_review_plan, expected_draft_revision)
    # 角色建议必须先于工作流审批解决。preflight 在任何写入前拦截，
    # 防止 workflow 先执行、角色建议后批准变成无声 no-op。
    for draft in drafts:
        kind = draft.get("kind") or "tasks"
        if kind not in ("workflow", "workflow_revision"):
            continue
        task_id = draft.get("source_task")
        if not task_id:
            continue
        blockers = role_suggestion_blockers(
            conn, task_id, include_unconsumed=(kind == "workflow"))
        if blockers:
            raise RoleSuggestionGateError(blockers)
    for draft in drafts:
        did = draft["id"]
        kind = draft.get("kind") or "tasks"
        if kind == "workflow_revision":
            from . import roles as roles_service
            from . import tasks as tasks_service
            from . import workflow as workflow_service
            tree = draft.get("tree") or {}
            wid = str(tree.get("base_workflow_id") or "")
            if not wid:
                raise ConflictError("workflow_revision missing base_workflow_id")
            blockers = role_suggestion_blockers(
                conn, draft.get("source_task"), include_unconsumed=False)
            if blockers:
                raise RoleSuggestionGateError(blockers)
            # apply_revision 自己执行 BEGIN IMMEDIATE；同一批里前面的 tasks/workflow
            # 草案可能已在本连接留下未提交 DML。先提交，避免嵌套事务直接抛
            # OperationalError（批量批准时前者已落库，失败不会静默丢失）。
            conn.commit()
            workflow_service.apply_revision(
                conn, wid, tree.get("intent") or {}, actor=by, draft_id=draft["id"])
            creator = str(draft.get("created_by") or "").strip()
            if creator.startswith("agent:"):
                creator = creator[6:]
            if creator:
                tasks_service.mention(
                    conn, draft.get("source_task"), "human", creator,
                    "工作流增量修订已批准并原地应用，当前执行继续，无需重启。")
            landed.append(did)
            continue
        if kind == "workflow":
            if not draft.get("source_task"):
                raise ConflictError("workflow draft missing source_task")
            from . import tasks as tasks_service
            task = tasks_service.get(conn, draft["source_task"])
            if task is None:
                raise ConflictError("workflow draft task not found")
            if task.get("status") in ("done", "closed") or task.get("archived_at"):
                raise ConflictError(
                    "task is terminal; reopen it before approving a workflow")
            running = conn.execute(
                "SELECT id FROM workflows WHERE task_id=? AND status='running' "
                "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (draft["source_task"],),
            ).fetchone()
            if running and not restart_running:
                raise ConflictError(
                    "task already has a running workflow; workflow replacement is not allowed. "
                    "Confirm restart_running to terminate the current execution and restart.")
            from . import template_workflow
            template_layer = template_workflow.is_template_draft(
                draft.get("tree") or {})
            if template_layer:
                try:
                    approval_tree = template_workflow.compile_workflow_draft(
                        conn, draft["tree"], source_task=draft["source_task"],
                        created_by=draft.get("created_by") or by,
                        require_subagent_decisions=(
                            str(draft.get("created_by") or "").startswith("agent:")),
                        enforce_role_coverage=True)
                except ConflictError as exc:
                    if "evidence contract validation failed" in str(exc):
                        from . import planning_metrics
                        planning_metrics.record_contract_validation(
                            conn, task_id=draft["source_task"],
                            source="approval", failed=True)
                    raise
                template_bindings[did] = {
                    "meeple_role_binding": dict(
                        approval_tree.get("meeple_role_binding") or {}),
                    "meeple_slots": list(
                        (approval_tree.get("template") or {}).get("meeple_slots")
                        or []),
                }
            else:
                approval_tree = draft["tree"]
            # 审批是最后一道门：重新校验已确认 plan_shape，防止创建后人工改坏结构。
            from . import clarification as clarification_service
            clarification_service.enforce_plan_shape(
                conn, draft["source_task"], approval_tree)
            workflow_quality.validate(conn, approval_tree)
            blockers = role_suggestion_blockers(
                conn, draft["source_task"], include_unconsumed=True)
            if blockers:
                raise RoleSuggestionGateError(blockers)
            from . import knowledge_binding
            from . import workflow as workflow_service
            # 创建草案时校验过显式 hint，审批是另一条入口；旧草案/人工编辑过的
            # tree 可能已缺少该字段，必须在生成 workflow 前再校验一次。
            if str(draft.get("created_by") or "").startswith("agent:"):
                try:
                    workflow_service.validate_definition(
                        conn, approval_tree, task_id=draft.get("source_task"),
                        require_subagent_decisions=True)
                except ConflictError as exc:
                    raise ConflictError(
                        f"workflow draft {did} 不能批准：{exc}。"
                        "请驳回草案让作者重新提交，或在草案里补全各 loop 阶段的 "
                        "subagent_hint: true/false。") from exc
            # 审批是最后一道门：确认草案的出口准则仍覆盖已确认简报（人工可编辑草案）。
            # 放在任何副作用之前，避免门禁失败时留下半套绑定。
            approval_tree = workflow_service.expand_brief_refs(
                conn, draft["source_task"], approval_tree)
            # #501: contracts must be valid at the final human approval gate;
            # the approved definition/hash snapshot includes them. Contract-
            # bearing drafts surface contract errors first; contract-less
            # drafts are still rejected after existing brief gates.
            from . import evidence_contract as evidence_contract_service
            analysis = None
            if evidence_contract_service.tree_has_contract_fields(approval_tree):
                try:
                    analysis = evidence_contract_service.validate_for_approval(
                        conn, draft["source_task"], approval_tree)
                except ConflictError:
                    from . import planning_metrics
                    planning_metrics.record_contract_validation(
                        conn, task_id=draft["source_task"], source="approval",
                        failed=True)
                    raise
            workflow_service.enforce_brief_coverage(
                conn, draft["source_task"], approval_tree)
            workflow_service.enforce_brief_verification(
                conn, draft["source_task"], approval_tree)
            if analysis is None:
                analysis = evidence_contract_service.validate_for_approval(
                    conn, draft["source_task"], approval_tree,
                    record_metrics=True)
            else:
                # Brief gates may reject the draft before a successful metric.
                from . import planning_metrics
                planning_metrics.record_contract_validation(
                    conn, task_id=draft["source_task"], source="approval",
                    failed=False)
            # Explicit legacy replay may opt out of structured validation.
            approval_matrix = (
                analysis["matrix"] if analysis is not None
                else evidence_contract_service.matrix_for_definition(
                    conn, draft["source_task"], approval_tree))
            if template_layer:
                template_workflow.register_board_reviewers(
                    conn, draft["source_task"], approval_tree, actor=by)
            try:
                knowledge_binding.apply_cindy_draft(
                    conn, draft["source_task"], approval_tree)
            except Exception as exc:  # noqa: BLE001 —— 绑定失败不阻断审批
                warnings.append(f"{did}: knowledge repos not applied ({exc})")
            # 最终审批 = 参与者与 workflow 角色一致的确认点：workflow 中出现但尚未
            # 绑定的现有角色自动加入任务参与者；human 指定但未安排的角色会阻止审批。
            added = workflow_service.sync_workflow_participants(
                conn, draft["source_task"], approval_tree)
            if added:
                participants_added[did] = added
            # create_workflow 会申请 task 生命周期 lease（需要 commit），先提交本批
            # 已有的 DML，避免被锁内部提交带出意外的半状态。
            conn.commit()
            created_wf = workflow_service.create_workflow(
                conn, draft["source_task"], approval_tree,
                created_by=draft["created_by"],
                approved_by=by,
                restart_running=restart_running, restart_reason=restart_reason,
                restart_note=restart_note, draft_id=did, sync_participants=True,
                reviewed_draft=draft,
                evidence_coverage_matrix=approval_matrix)
            if template_layer and created_wf:
                template_bindings[did]["workflow_id"] = created_wf.get("id")
            n = len((approval_tree or {}).get("steps") or []) or 1
            action = "终止旧执行并重新开始" if running else "开始执行"
            ledger.emit_activity(
                conn, task_id=draft["source_task"],
                role_slug="human",
                kind="comment",
                payload=jdumps({"body": f"已批准工作流（{n} 个步骤），{action}。"}),
                now=now_iso())
            landed.append(did)
            continue
        if kind == "role_suggestion":
            replan, warning, outcome = _approve_role_suggestion(conn, draft, by)
            landed.append(did)
            role_suggestions[did] = outcome
            if replan:
                replans.append(replan)
            if warning:
                warnings.append(warning)
            continue
        if kind != "tasks":
            raise ConflictError(f"unsupported draft kind: {kind}")
        # 兼容旧 tasks 草案：子任务落在其父任务之下
        root = draft.get("tree") or {}
        _land_tree(conn, root, parent_id=draft.get("source_task"),
                   workspace_id=draft.get("workspace_id"), defaults=root)
        if draft.get("source_task"):
            from . import tasks as tasks_service
            tasks_service.transition_task(
                conn, draft["source_task"], "in_progress",
                from_statuses=("todo",), now=now_iso())
            n = len((draft.get("tree") or {}).get("children") or []) or 1
            ledger.emit_activity(
                conn, task_id=draft["source_task"],
                role_slug="human",
                kind="comment",
                payload=jdumps({"body": f"已批准工作流草案（{n} 个子任务），子任务已落板并按依赖自动执行。"}),
                now=now_iso())
        cur = conn.execute(
            "UPDATE board_drafts SET status='approved', decided_at=? "
            "WHERE id=? AND status='pending'", (now_iso(), did))
        if cur.rowcount != 1:
            raise ConflictError(
                f"draft {did} state changed; refresh before approving")
        landed.append(did)
    _queue_role_continuations(conn, role_suggestions)
    decision_stamp = now_iso()
    for did in dict.fromkeys(landed):
        _resolve_draft_todo(conn, did, by=by, now=decision_stamp)
    conn.commit()
    try:
        from . import repo_catalog
        repo_catalog.invalidate_catalog()
    except Exception:  # noqa: BLE001
        pass
    return {"landed": landed, "replans": replans, "warnings": warnings,
            "participants_added": participants_added,
            "role_suggestions": role_suggestions,
            "template_bindings": template_bindings}


def reject(conn: sqlite3.Connection, draft_id: str, by: str = "human",
           feedback: str | None = None) -> dict:
    # #479: draft rejection is the same L1 human-only gate as approval.
    if str(by or "human") != "human":
        raise PermissionError("only a human can reject board drafts")
    draft = get_draft(conn, draft_id)
    if draft is None:
        raise LookupError(draft_id)
    if draft["status"] != "pending":
        raise ConflictError(f"draft {draft_id} is {draft['status']}, expected pending")
    now = now_iso()
    cur = conn.execute(
        "UPDATE board_drafts SET status='rejected', decided_at=? "
        "WHERE id=? AND status='pending'", (now, draft_id))
    if cur.rowcount != 1:
        raise ConflictError(f"draft {draft_id} state changed; refresh before rejecting")
    replan = None
    blocked = None
    if draft.get("kind") == "role_suggestion" and draft.get("source_task"):
        from . import roles as roles_service
        from . import tasks as tasks_service

        task_id = draft["source_task"]
        task = tasks_service.get(conn, task_id)
        if task is None:
            blocked = "task_missing"
        else:
            assignees = task.get("assignees") or []
            if not assignees:
                blocked = "no_roles"
                sender = roles_service.notification_sender(
                    conn, task_id, draft.get("created_by"))
                message = (
                    "角色建议已被拒绝，但任务当前没有可用角色；"
                    "请先创建/绑定至少一个角色后重新派发。")
                ledger.emit_activity(
                    conn, task_id=task_id,
                    role_slug=sender,
                    kind="mention",
                    payload=jdumps(mention_intent.payload_with_intent(
                        {
                            "target": "human",
                            "message": message,
                            "event": "role_suggestion_rejected",
                        },
                        target="human", message=message,
                        event="role_suggestion_rejected")),
                    now=now)
        if feedback:
            ledger.emit_activity(
                conn, task_id=task_id,
                role_slug="human",
                kind="comment",
                payload=jdumps({"body": f"角色建议被驳回：{feedback}"}),
                now=now)
        tree = draft.get("tree") or {}
        if role_suggestion_apply_mode(tree) == ROLE_SUGGESTION_AUTHORIZE:
            creator = str(draft.get("created_by") or "").strip()
            if creator.startswith("agent:"):
                creator = creator[6:]
            target = creator or str((task or {}).get("planner") or "")
            if target:
                tasks_service.mention(
                    conn, task_id, "human", target,
                    f"角色追加提案被驳回：{feedback or '请调整后重新提交'}。"
                    "修改后重新提交提案（role propose 或 task assign）即可。")
    if draft.get("kind") in ("workflow", "workflow_revision") and draft.get("source_task"):
        from . import tasks as tasks_service

        task_id = draft["source_task"]
        label = ("工作流修订" if draft.get("kind") == "workflow_revision"
                 else "工作流草案")
        creator = str(draft.get("created_by") or "").strip()
        if creator.startswith("agent:"):
            creator = creator[6:]
        if feedback:
            ledger.emit_activity(
                conn, task_id=task_id,
                role_slug="human",
                kind="comment",
                payload=jdumps({"body": f"{label}被驳回：{feedback}"}),
                now=now)
        if creator:
            tasks_service.mention(
                conn, task_id, "human", creator,
                f"{label}被驳回：{feedback or '请根据当前执行状态重新评估'}。"
                "请读取最新 workflow 后重新提交增量修订或完整草案。")
    _resolve_draft_todo(conn, draft_id, by=by, now=now)
    conn.commit()
    return {"draft": get_draft(conn, draft_id), "replan": replan, "blocked": blocked}


def _land_tree(conn: sqlite3.Connection, node: dict, parent_id: str | None,
               workspace_id: str | None, feedback_rules: list[str] | None = None,
               defaults: dict | None = None) -> None:
    from . import knowledge as knowledge_service
    from . import knowledge_binding

    now = now_iso()
    defaults = defaults if defaults is not None else node
    if feedback_rules is None:
        feedback_rules = node.get("feedback_rules") or []
    parent = conn.execute(
        "SELECT tags_json, repo, base_branch FROM tasks WHERE id=?",
        (parent_id,)).fetchone() if parent_id else None
    parent_tags = jloads(parent["tags_json"], []) if parent else []
    parent_repo = parent["repo"] if parent else None
    parent_base = parent["base_branch"] if parent else None
    children = node.get("children") or []
    # 有 children 的节点是容器（epic），只落地 children（流水线步骤）；叶子节点落地自身。
    for child in (children if children else [node]):
        tid = child.get("id") or new_id()
        desc = child.get("description") or ""
        if feedback_rules:
            desc = (desc + "\n\n" if desc else "") + "反馈路径：\n" + "\n".join(f"- {r}" for r in feedback_rules)
        raw_tags = child["tags"] if "tags" in child else defaults.get("tags")
        if raw_tags is None:
            raw_tags = parent_tags
        tags = knowledge_service.normalize_tags(raw_tags or [])
        repo = child.get("repo") or defaults.get("repo") or parent_repo
        base_branch = child.get("base_branch") or defaults.get("base_branch") or parent_base
        conn.execute(
            "INSERT INTO tasks (id, title, type, status, parent_id, workspace_id, description, "
            "scope_paths_json, acceptance_json, tags_json, repo, base_branch, created_by, "
            "created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (tid, child.get("title", ""), child.get("type"), "todo", parent_id, workspace_id,
             desc or None, jdumps(child.get("scope_paths") or []), jdumps(child.get("acceptance") or []),
             jdumps(tags), repo, base_branch, "orchestrator", now, now),
        )
        for dep in child.get("depends_on", []):
            conn.execute("INSERT OR IGNORE INTO task_deps (task_id, depends_on) VALUES (?,?)", (tid, dep))
        if child.get("role"):
            conn.execute(
                "INSERT OR IGNORE INTO task_assignees (task_id, role_slug, joined_at) VALUES (?,?,?)",
                (tid, child["role"], now),
            )
        from . import task_workspace
        ws = task_workspace.ensure(
            conn, tid, source_repo=repo, base_branch=base_branch,
            create_dir=False, commit=False)
        try:
            if "knowledge_repos" in child or "knowledge_repos" in defaults:
                selection = child["knowledge_repos"] if "knowledge_repos" in child else defaults.get("knowledge_repos")
                knowledge_binding.apply_cindy_draft(conn, tid, {
                    "tags": tags,
                    "knowledge_repos": selection or [],
                }, commit=False)
            else:
                knowledge_binding.auto_bind(conn, {
                    "id": tid, "title": child.get("title", ""), "description": desc,
                    "tags": tags, "repo": repo, "source_repo": repo,
                    "workspace_id": workspace_id, "parent_id": parent_id,
                    "workspace_path": ws.get("path") or "",
                }, commit=False)
        except Exception:  # noqa: BLE001 —— 绑定失败不能阻断落板
            pass
        child_defaults = dict(defaults)
        for key in ("tags", "knowledge_repos", "repo", "base_branch"):
            if key in child:
                child_defaults[key] = child[key]
        for grandchild in child.get("children", []):
            _land_tree(conn, grandchild, parent_id=tid, workspace_id=workspace_id,
                       feedback_rules=feedback_rules, defaults=child_defaults)
