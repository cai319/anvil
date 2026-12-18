"""Workflow 共享内核：状态查询、租约锁、活动/提及与委派读写。"""
from __future__ import annotations

import logging
import sqlite3
import sys
import threading
import time
from contextlib import contextmanager

from .. import config
from ..status_vocab import STEP_DONE_STATUSES as STEP_DONE, WORKFLOW_STATUSES
from ..util import ConflictError, jloads, now_iso
from ..workflow_payload import normalize_weight, normalize_workflow_payload
from . import leases, ledger, workflow_state
from .mention_intent import MentionContext

# 保持原有 logger 名称，拆分不改变日志通道。
logger = logging.getLogger("anvil.services.workflow")


def definition_accepts_task_ids(definition: dict | None) -> set[str]:
    """定义 JSON 中声明 ``accepts_task`` 的步骤 id（兼容 steps/children）。

    只允许终止静态 decision 步骤；运行时从定义读取，不落 workflow_steps 列
    （ADR-0010）。
    """
    if not isinstance(definition, dict):
        return set()
    steps = definition.get("steps")
    if not isinstance(steps, list):
        steps = definition.get("children")
    if not isinstance(steps, list):
        return set()
    out: set[str] = set()
    for step in steps:
        if not isinstance(step, dict) or not step.get("accepts_task"):
            continue
        sid = str(step.get("id") or step.get("step_id") or "").strip()
        if sid:
            out.add(sid)
    return out


def cycle_key_of(step: dict) -> str:
    """slice 所属 cycle：显式 cycle_key → 平铺步骤自成一 cycle。"""
    return str(step.get("cycle_key") or step.get("step_id") or "")


def record_slice_completion(conn: sqlite3.Connection, wf: dict, step: dict,
                            role: str) -> None:
    """slice 完成（approved/skipped）后把 cycle 进度压缩成摘要。

    必须在事务提交后调用（write_note 会提交）；失败只记日志，不影响流程。
    """
    try:
        from . import memory as memory_service
        memory_service.record_cycle_summary(
            conn, task_id=wf.get("task_id"), workflow_id=wf.get("id"),
            cycle_key=cycle_key_of(step), role=role or step.get("role_slug") or "system",
            trigger="slice-approved", loop_id=step.get("loop_id"))
    except Exception:  # noqa: BLE001 —— 摘要失败不阻断步骤推进
        logger.exception("record cycle summary failed workflow=%s step=%s",
                         wf.get("id"), step.get("step_id"))


def _assert_current_run(step: dict, run_id: str | None) -> None:
    """旧 run 在步骤重派后不能继续提交/决策；run_id 为空时保留测试/旧客户端兼容。"""
    current = str(step.get("run_id") or "")
    if run_id and current and str(run_id) != current:
        raise ConflictError(
            f"stale_run: step {step.get('step_id')} is bound to run {current}, "
            f"not {run_id}")
    if run_id and not current:
        raise ConflictError(f"stale_run: step {step.get('step_id')} has no active run")


def open_delegations(conn: sqlite3.Connection, wf: dict, step_id: str,
                     limit: int | None = None) -> list[dict]:
    """当前 step 仍未解除的委派工单（done/closed 视为已解除）。

    只检查当前 workflow/execution 的委派；旧 execution 的残留委派不阻塞新执行。
    """
    clauses = [
        "parent_id=?", "parent_step_id=?",
        "COALESCE(type,'') NOT IN ('dispatch','dispatched')",
        "status NOT IN ('done','closed')",
    ]
    params: list = [wf["task_id"], step_id]
    if wf.get("id"):
        clauses.append("(parent_workflow_id IS NULL OR parent_workflow_id=?)")
        params.append(wf["id"])
    if wf.get("execution_no") is not None:
        clauses.append("(parent_execution_no IS NULL OR parent_execution_no=?)")
        params.append(int(wf["execution_no"]))
    sql = ("SELECT id, title, status, assignee, created_at FROM tasks WHERE "
           + " AND ".join(clauses) + " ORDER BY created_at, id")
    if limit is not None:
        sql += f" LIMIT {max(1, int(limit))}"
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def child_task_wait_state(conn: sqlite3.Connection, wf: dict, step_id: str,
                          run_id: str | None = None) -> dict:
    """父 step 的显式 child-task 等待状态，供看门狗/续跑提示共用。

    state:
    - none：没有可识别的等待；
    - delegation：委派负责人在 todo/in_progress，父 step 应休眠等待；
    - delegation_review：委派已提交 in_review，等父 step 角色验收（应唤醒父 step）；
    - dispatch：派遣回切已就绪/投递中；
    - context_return：临时切片等待回切。
    """
    children = open_delegations(conn, wf, step_id)
    if children:
        review = [c for c in children if c["status"] == "in_review"]
        state = "delegation_review" if review else "delegation"
        return {"state": state, "waiting": not review,
                "review_pending": bool(review), "children": children}
    if wf.get("id"):
        row = conn.execute(
            "SELECT id, target_task_id, target_role, status FROM task_dispatches "
            "WHERE source_task_id=? AND COALESCE(source_workflow_id,'')=? "
            "AND COALESCE(source_step_id,'')=? "
            "AND status IN ('return_ready','returning') LIMIT 1",
            (wf["task_id"], wf["id"], step_id)).fetchone()
        if row is not None:
            return {"state": "dispatch", "waiting": True, "review_pending": False,
                    "children": [dict(row)]}
    if run_id:
        from . import dispatch as dispatch_service
        if dispatch_service.context_return_is_blocking(conn, run_id):
            return {"state": "context_return", "waiting": True,
                    "review_pending": False, "children": []}
    return {"state": "none", "waiting": False, "review_pending": False,
            "children": []}


def _assert_delegations_done(conn: sqlite3.Connection, wf: dict, step_id: str) -> None:
    """委派工单未完成前，父 step 不能收口。

    closed/cancelled 视为已解除（human 明确终止），不再永久阻塞父 step。
    """
    pending = open_delegations(conn, wf, step_id, limit=1)
    if pending:
        raise ConflictError(
            f"delegations not all done: {pending[0]['id']} is still open")


def reconcile_loop_headers(conn: sqlite3.Connection, wid: str,
                           now: str | None = None) -> list[str]:
    """把已全部完成 slice 的 loop header 聚合为完成。

    header 是 DAG 聚合节点，不执行、不派发；它的完成由该 loop 的直接 slice
    与直接子 loop header 聚合而来。嵌套 loop 由内向外收口，因此重复扫描到
    稳定为止。返回本轮新标记完成的 header step_id 列表。
    """
    now = now or now_iso()
    approved: list[str] = []
    while True:
        changed = False
        headers = conn.execute(
            "SELECT step_id FROM workflow_steps WHERE workflow_id=? "
            "AND slice_kind='loop_header' AND status NOT IN ('approved','skipped')",
            (wid,)).fetchall()
        for header in headers:
            slices = conn.execute(
                "SELECT status FROM workflow_steps WHERE workflow_id=? "
                "AND loop_header_id=? AND slice_kind='loop_body'",
                (wid, header["step_id"])).fetchall()
            # 嵌套 loop header 是外层 loop 的直接聚合子节点。
            children = conn.execute(
                "SELECT status FROM workflow_steps WHERE workflow_id=? "
                "AND parent_slice_id=? AND slice_kind='loop_header'",
                (wid, header["step_id"])).fetchall()
            members = [str(row["status"]) for row in (*slices, *children)]
            if not members:
                # #478: Split Plan loop Slices are canonical-only; aggregate
                # the header from workflow_slices when no legacy body rows exist.
                import hashlib
                hid = "loop_" + hashlib.sha1(
                    f"{wid}|{header['step_id']}".encode("utf-8")).hexdigest()[:20]
                try:
                    aliases = list(dict.fromkeys(
                        [hid, str(header["step_id"] or "")]))
                    marks = ",".join("?" for _ in aliases)
                    canonical = conn.execute(
                        "SELECT status FROM workflow_slices WHERE workflow_id=? "
                        "AND slice_kind='loop_slice' "
                        f"AND loop_item_id IN ({marks})", (wid, *aliases)
                    ).fetchall()
                except sqlite3.OperationalError:
                    canonical = []
                members = [str(row["status"]) for row in canonical]
            if not members:
                continue
            if all(status in STEP_DONE for status in members):
                if workflow_state.transition_step(
                        conn, wid, header["step_id"], "approved",
                        status_exclude=("approved", "skipped"),
                        fields={"ended_at": now}, now=now):
                    approved.append(header["step_id"])
                    changed = True
        if not changed:
            break
    return approved


def get_workflow(conn: sqlite3.Connection, wid: str) -> dict | None:
    r = conn.execute("SELECT * FROM workflows WHERE id=?", (wid,)).fetchone()
    if not r:
        return None
    d = dict(r)
    d["definition"] = jloads(d.get("definition_json") or "{}", {})
    # #338: expose the fixed role -> published snapshot map as a dict.
    d["role_snapshot_map"] = jloads(d.get("role_snapshot_map"), None)
    # #339: expose the explicit attribution state. Legacy rows migrated before
    # the column existed, or pre-#338 rows with no map, read as `unpinned`.
    if d.get("role_snapshot_status") is None:
        from . import role_space
        d["role_snapshot_status"] = role_space.workflow_snapshot_status(
            d["role_snapshot_map"])
    d["steps"] = _steps(conn, wid)
    from . import readiness
    verdicts = readiness.workflow_readiness(conn, wid, steps=d["steps"])
    readiness.annotate_steps(d["steps"], verdicts)
    # Flag off makes accepts_task inert everywhere: the API must not advertise
    # an acceptance step while approval still follows the old review path.
    accepts_ids = (definition_accepts_task_ids(d["definition"])
                   if getattr(config, "ACCEPTANCE_STEP_ENABLED", False)
                   else set())
    if accepts_ids:
        for step in d["steps"]:
            step["accepts_task"] = str(step.get("step_id")) in accepts_ids
    # WaitFacts (#433): human_wait owns the step and workflow wait read model.
    from . import wait_catalog
    wait_catalog.attach_wait_facts(conn, wid, d["steps"])
    d.update(wait_catalog.workflow_wait_fact(
        conn, wid, task_id=str(d.get("task_id") or "")).as_fields())
    from . import slice_state
    d.update(slice_state.progress_for(conn, wid, [
        step.get("status") for step in d["steps"]
        if str(step.get("slice_kind") or "") != "loop_header"
    ]))
    return normalize_workflow_payload(d)


def get_for_task(conn: sqlite3.Connection, task_id: str) -> dict | None:
    r = conn.execute(
        "SELECT id FROM workflows WHERE task_id=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (task_id,),
    ).fetchone()
    return get_workflow(conn, r["id"]) if r else None


# ---------------------------------------------------------------------------
# Compact workflow summary (#448)
# ---------------------------------------------------------------------------
# Task-detail polling only needs status, step summaries, progress and
# WaitFacts.  The full definition_json, expanded step payloads and execution
# read models stay on the existing detail endpoints and are loaded on demand.

_SUMMARY_WORKFLOW_COLUMNS = (
    "id, task_id, status, created_by, created_at, approved_at, updated_at, "
    "termination_reason, terminated_at, previous_workflow_id, execution_no, "
    "weight, weight_source, weight_reason, definition_hash, finished_at, "
    "template_id, template_version"
)

_SUMMARY_STEP_COLUMNS = (
    "step_id, title, role_slug, status, kind, gate, cycle_key, loop_id, "
    "body_step_id, parent_slice_id, source_step_id, slice_kind, slice_index, "
    "depends_on_json, on_reject_json, recovery_count, next_retry_at, "
    "failure_reason, decision_authority, risk_level, reviewer, subagent_hint, "
    "run_id, updated_at"
)

_SUMMARY_DECISION_AUTHORITIES = (None, "", "ai", "human", "joint")


def _summary_steps(conn: sqlite3.Connection, wid: str) -> list[dict]:
    """Compact per-step projections + WaitFacts; never touches heavy JSON columns."""
    rows = conn.execute(
        f"SELECT {_SUMMARY_STEP_COLUMNS} FROM workflow_steps "
        "WHERE workflow_id=? ORDER BY rowid", (wid,)).fetchall()
    out: list[dict] = []
    for row in rows:
        d = dict(row)
        authority = d.get("decision_authority")
        if authority not in _SUMMARY_DECISION_AUTHORITIES:
            authority = ""
        slice_index = d.get("slice_index")
        out.append({
            "workflow_id": wid,
            "step_id": d["step_id"],
            "title": d["title"],
            "role_slug": d.get("role_slug"),
            "status": d.get("status") or "pending",
            "kind": d.get("kind") or "task",
            "gate": bool(d.get("gate")),
            "slice_kind": d.get("slice_kind") or "plain",
            "cycle_key": d.get("cycle_key"),
            "loop_item_id": d.get("loop_id"),
            "logical_step_id": d.get("body_step_id"),
            "parent_slice_id": d.get("parent_slice_id"),
            "source_step_id": d.get("source_step_id"),
            "slice_index": int(slice_index) if slice_index is not None else None,
            "depends_on": jloads(d.get("depends_on_json") or "[]", []),
            "on_reject": jloads(d.get("on_reject_json") or "[]", []),
            "run_id": d.get("run_id"),
            "recovery_count": int(d.get("recovery_count") or 0),
            "next_retry_at": d.get("next_retry_at"),
            "failure_reason": d.get("failure_reason"),
            "decision_authority": authority,
            "risk_level": d.get("risk_level"),
            "verifier_role": d.get("reviewer"),
            "reviewer": d.get("reviewer"),
            "subagent_hint": bool(d.get("subagent_hint")),
            "updated_at": d.get("updated_at") or "",
        })
    # #478: Split Plan loop Slices are canonical-only; include them in the
    # polling summary so progress and readiness match the dispatch plan.
    existing_summary_ids = {str(step.get("step_id") or "") for step in out}
    import hashlib as _hashlib
    summary_header_aliases: dict[str, str] = {}
    for step in out:
        if str(step.get("slice_kind") or "") == "loop_header":
            sid = str(step.get("step_id") or "")
            if sid:
                summary_header_aliases[sid] = sid
                summary_header_aliases["loop_" + _hashlib.sha1(
                    f"{wid}|{sid}".encode("utf-8")).hexdigest()[:20]] = sid
    try:
        canonical_summary = conn.execute(
            "SELECT slice_id, logical_step_id, cycle_id, cycle_key, loop_item_id, "
            "slice_kind, slice_index, is_entry_slice, title, role_slug, status, "
            "kind, gate, decision_authority, depends_on_json, on_reject_json, "
            "run_id, recovery_count, next_retry_at, failure_reason, risk_level, "
            "reviewer, verifier_role, subagent_hint, parent_slice_id, "
            "source_step_id, updated_at FROM workflow_slices "
            "WHERE workflow_id=? AND slice_kind='loop_slice' ORDER BY rowid",
            (wid,)).fetchall()
    except sqlite3.OperationalError:
        canonical_summary = []
    for row in canonical_summary:
        d = dict(row)
        sid = str(d.get("slice_id") or "")
        if not sid or sid in existing_summary_ids:
            continue
        authority = d.get("decision_authority")
        if authority not in _SUMMARY_DECISION_AUTHORITIES:
            authority = ""
        loop_ref = str(d.get("loop_item_id") or "")
        slice_index = d.get("slice_index")
        out.append({
            "workflow_id": wid,
            "step_id": sid,
            "slice_id": sid,
            "title": d.get("title") or sid,
            "role_slug": d.get("role_slug"),
            "status": d.get("status") or "pending",
            "kind": d.get("kind") or "task",
            "gate": bool(d.get("gate")),
            "slice_kind": "loop_body",
            "cycle_key": d.get("cycle_key"),
            "loop_item_id": summary_header_aliases.get(loop_ref, loop_ref or None),
            "logical_step_id": d.get("logical_step_id"),
            "parent_slice_id": d.get("parent_slice_id"),
            "source_step_id": d.get("source_step_id"),
            "slice_index": int(slice_index) if slice_index is not None else None,
            "depends_on": jloads(d.get("depends_on_json") or "[]", []),
            "on_reject": jloads(d.get("on_reject_json") or "[]", []),
            "run_id": d.get("run_id"),
            "recovery_count": int(d.get("recovery_count") or 0),
            "next_retry_at": d.get("next_retry_at"),
            "failure_reason": d.get("failure_reason"),
            "decision_authority": authority,
            "risk_level": d.get("risk_level"),
            "verifier_role": d.get("verifier_role") or d.get("reviewer"),
            "reviewer": d.get("reviewer") or d.get("verifier_role"),
            "subagent_hint": bool(d.get("subagent_hint")),
            "updated_at": d.get("updated_at") or "",
        })
        existing_summary_ids.add(sid)
    from . import readiness
    role_busy = {
        str(step.get("role_slug") or "")
        for step in out
        if step.get("role_slug")
        and str(step.get("status") or "") in ("running", "submitted")
    }
    verdicts = readiness.evaluate(
        out, role_busy=role_busy,
        awaiting_human=readiness.awaiting_human_ids(conn, wid, out))
    readiness.annotate_steps(out, verdicts)
    from . import wait_catalog
    wait_catalog.attach_wait_facts(conn, wid, out)
    return out


def get_summary(conn: sqlite3.Connection, wid: str) -> dict | None:
    """Workflow summary for polling: no definition, no heavy step fields."""
    row = conn.execute(
        f"SELECT {_SUMMARY_WORKFLOW_COLUMNS} FROM workflows WHERE id=?",
        (wid,)).fetchone()
    if row is None:
        return None
    d = dict(row)
    status = d.get("status")
    if status not in WORKFLOW_STATUSES:
        status = "terminated"
    d["status"] = status
    d["weight"] = normalize_weight(d.get("weight"))
    try:
        d["execution_no"] = int(d.get("execution_no") or 1)
    except (TypeError, ValueError):
        d["execution_no"] = 1
    if d.get("template_version") is not None:
        try:
            d["template_version"] = int(d["template_version"])
        except (TypeError, ValueError):
            d["template_version"] = None
    for key in ("created_at", "updated_at"):
        if d.get(key) is None:
            d[key] = ""
        elif not isinstance(d[key], str):
            d[key] = str(d[key])
    steps = _summary_steps(conn, wid)
    d["steps"] = steps
    from . import wait_catalog, slice_state
    d.update(wait_catalog.workflow_wait_fact(
        conn, wid, task_id=str(d.get("task_id") or "")).as_fields())
    d.update(slice_state.progress_for(conn, wid, [
        step.get("status") for step in steps
        if str(step.get("slice_kind") or "") != "loop_header"
    ]))
    return d


def get_summary_for_task(conn: sqlite3.Connection,
                         task_id: str) -> dict | None:
    row = conn.execute(
        "SELECT id FROM workflows WHERE task_id=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (task_id,)).fetchone()
    return get_summary(conn, row["id"]) if row else None


def list_for_task(conn: sqlite3.Connection, task_id: str) -> list[dict]:
    """任务的执行历史（含已终止的旧执行），新到旧排序。"""
    rows = conn.execute(
        """SELECT w.id, w.task_id, w.status, w.created_by, w.created_at, w.updated_at,
                  w.termination_reason, w.terminated_at, w.previous_workflow_id,
                  w.execution_no, w.template_id, w.template_version,
                  w.weight, w.weight_source, w.weight_reason, w.definition_hash,
                  w.finished_at,
                  COUNT(s.step_id) AS step_count,
                  SUM(CASE WHEN s.status='approved' THEN 1 ELSE 0 END) AS approved_count,
                  COALESCE(SUM(CASE WHEN s.status='running' AND EXISTS (
                        SELECT 1 FROM runs r
                         WHERE r.id=s.run_id AND r.status='suspended'
                           AND r.suspend_kind='waiting_human'
                      ) THEN 1 ELSE 0 END), 0) AS waiting_human_count
             FROM workflows w
             LEFT JOIN workflow_steps s ON s.workflow_id = w.id
            WHERE w.task_id=?
            GROUP BY w.id
            ORDER BY w.execution_no DESC, w.created_at DESC""",
        (task_id,),
    ).fetchall()
    from . import metrics as metrics_service

    out = []
    for row in rows:
        item = dict(row)
        item["weight"] = normalize_weight(item.get("weight"))
        item["metrics"] = metrics_service.compute(conn, item["id"])
        out.append(item)
    return out


def _blocked_by_map(conn: sqlite3.Connection, wid: str) -> dict[str, list[dict]]:
    """仍阻塞各 step 的委派工单，一次性按 parent_step_id 分组（#37）。

    只取当前 workflow/execution 下的委派；done/closed 视为已解除，派遣不阻塞。
    """
    from . import delegation_lineage

    rows = conn.execute(
        """SELECT t.parent_step_id, t.id, t.title, t.status, t.assignee,
                  t.artifact_step_id, t.blocking_step_id,
                  aws.title AS artifact_step_title
             FROM tasks t
             LEFT JOIN workflow_steps aws
               ON aws.workflow_id=? AND aws.step_id=t.artifact_step_id
            WHERE t.parent_step_id IS NOT NULL
              AND t.parent_id=(SELECT task_id FROM workflows WHERE id=?)
              AND t.type='delegation'
              AND t.status NOT IN ('done','closed')
              AND (t.parent_workflow_id IS NULL OR t.parent_workflow_id=?)
            ORDER BY t.created_at, t.id""",
        (wid, wid, wid)).fetchall()
    out: dict[str, list[dict]] = {}
    for r in rows:
        d = dict(r)
        step_id = str(d.pop("parent_step_id"))
        d["task_id"] = d.pop("id")
        d["lineage"] = delegation_lineage.lineage_label(
            d.get("artifact_step_id"), d.get("blocking_step_id"))
        out.setdefault(step_id, []).append(d)
    return out


def _steps(conn: sqlite3.Connection, wid: str) -> list[dict]:
    out = []
    blocked_by = _blocked_by_map(conn, wid)
    for r in conn.execute(
            "SELECT s.*, l.holder AS lease_holder, l.expires_at AS lease_expires_at, "
            "l.fence AS lease_fence FROM workflow_steps s "
            "LEFT JOIN leases l ON l.id=s.lease_id "
            "WHERE s.workflow_id=? ORDER BY s.rowid", (wid,)):
        d = dict(r)
        d["workflow_id"] = wid
        d["depends_on"] = jloads(d.get("depends_on_json") or "[]", [])
        d["acceptance"] = jloads(d.get("acceptance_json") or "[]", [])
        d["gate"] = bool(d["gate"])
        d["kind"] = d.get("kind") or "task"
        # v1.8x canonical single-value verifier; ``reviewer`` stays legacy.
        d["verifier_role"] = d.get("reviewer")
        # #240: expose canonical execution coordinates. The DB columns keep the
        # 1.7x names for online compatibility; the public model only accepts the
        # canonical keys.
        d["loop_item_id"] = d.get("loop_id")
        d["logical_step_id"] = d.get("body_step_id")
        d["on_reject"] = jloads(d.get("on_reject_json") or "[]", [])
        d["max_rework"] = int(d.get("max_rework") or 0)
        d["rework_count"] = int(d.get("rework_count") or 0)
        d["reversible"] = bool(d.get("reversible", 1))
        d["evidence_required"] = bool(d.get("evidence_required"))
        d["evidence"] = jloads(d.get("evidence_json") or "[]", [])
        d["deliverables"] = jloads(d.get("deliverables_json") or "[]", [])
        d["decision_options"] = jloads(d.get("decision_options_json") or "[]", [])
        d["escalate"] = jloads(d.get("escalate_json") or "[]", [])
        d["scope_paths"] = jloads(d.get("scope_paths_json") or "[]", [])
        d["slice_spec"] = jloads(d.get("slice_spec_json") or "{}", {}) or None
        d["cycle_spec"] = jloads(d.get("cycle_spec_json") or "{}", {}) or None
        d["slice_lock"] = jloads(d.get("slice_lock_json") or "{}", {}) or None
        d["slice_replan"] = jloads(d.get("slice_replan_json") or "{}", {}) or None
        d["diff_stats"] = jloads(d.get("diff_stats_json") or "{}", {}) or {}
        # 设计步骤产物门禁：spec 与最近一次共享分支校验结果。
        d["artifact"] = jloads(d.get("artifact_json") or "{}", {}) or None
        d["artifact_verification"] = (
            jloads(d.get("artifact_verify_json") or "{}", {}) or None)
        d["blocked_by"] = blocked_by.get(str(d.get("step_id")), [])
        out.append(d)
    # #478: canonical loop Slices instantiated by a Split Plan are Slice-only
    # (no legacy workflow_steps projection). Expose them in the execution step
    # view so submit/decide/review/finalize operate on the same canonical SSOT.
    existing_ids = {str(step.get("step_id") or "") for step in out}
    header_aliases: dict[str, str] = {}
    import hashlib
    for step in out:
        if str(step.get("slice_kind") or "") == "loop_header":
            sid = str(step.get("step_id") or "")
            if sid:
                header_aliases[sid] = sid
                header_aliases["loop_" + hashlib.sha1(
                    f"{wid}|{sid}".encode("utf-8")).hexdigest()[:20]] = sid
    try:
        canonical_rows = conn.execute(
            "SELECT s.*, l.holder AS lease_holder, "
            "l.expires_at AS lease_expires_at, l.fence AS lease_fence "
            "FROM workflow_slices s LEFT JOIN leases l ON l.id=s.lease_id "
            "WHERE s.workflow_id=? AND s.slice_kind='loop_slice' "
            "ORDER BY s.rowid", (wid,)).fetchall()
    except sqlite3.OperationalError:
        canonical_rows = []
    if canonical_rows:
        from .dispatch_plan import _slice_to_step_payload
        for row in canonical_rows:
            data = dict(row)
            sid = str(data.get("slice_id") or "")
            if not sid or sid in existing_ids:
                continue
            step = _slice_to_step_payload(data, None)
            loop_ref = str(data.get("loop_item_id") or "")
            step["loop_id"] = header_aliases.get(loop_ref, loop_ref or None)
            step["loop_header_id"] = step["loop_id"]
            step["loop_item_id"] = step["loop_id"]
            step["slice_kind"] = "loop_body"
            step["body_step_id"] = data.get("logical_step_id")
            step["workflow_id"] = wid
            step["lease_holder"] = data.get("lease_holder")
            step["lease_expires_at"] = data.get("lease_expires_at")
            step["lease_fence"] = data.get("lease_fence")
            step["blocked_by"] = blocked_by.get(sid, [])
            out.append(step)
            existing_ids.add(sid)
    # #469: pending steps carry the single readiness verdict. This stays
    # computed from the already-loaded rows (no extra query per step); active
    # run occupancy is added by explain_dispatch / read models.
    from . import readiness
    role_busy = {
        str(step.get("role_slug") or "")
        for step in out
        if step.get("role_slug")
        and str(step.get("status") or "") in ("running", "submitted")
    }
    verdicts = readiness.evaluate(out, role_busy=role_busy)
    readiness.annotate_steps(out, verdicts)
    return out


def _step_activity(conn: sqlite3.Connection, task_id: str, role: str | None,
                   step: dict, status: str, summary: str | None = None,
                   extra: dict | None = None) -> None:
    """把步骤状态变化写入任务会话，保证进展/问题对其它角色与人类实时可见。"""
    payload = {
        # slice_id 是切片坐标（cycle_key），不是步骤 ID；两者在 loop/切片里不同。
        "slice_id": step.get("cycle_key"),
        "title": step.get("title") or step.get("step_id"),
        "status": status,
    }
    if summary:
        payload["summary"] = summary
    if extra:
        payload.update(extra)
    workflow_id = str(step.get("workflow_id") or "") or None
    execution_no = None
    if workflow_id:
        row = conn.execute(
            "SELECT execution_no FROM workflows WHERE id=?", (workflow_id,)).fetchone()
        execution_no = row["execution_no"] if row else None
    ledger.emit(
        conn, f"step.{status}", task_id=task_id, workflow_id=workflow_id,
        execution_no=execution_no, step_id=step.get("step_id"),
        slice_key=step.get("cycle_key"),
        run_id=step.get("run_id"),
        actor_type="role" if role else "system", actor=role or "workflow",
        payload=payload, mirror_activity=True, activity_kind="step",
        activity_role=role or "workflow",
    )


_ADVANCE_LOCK = threading.RLock()

# #186：task 作用域下的进程内锁注册表。key = task_id，value = {lock, refs}。
# refs 在抢锁前递增、释放后递减，归零即移除条目，避免按任务无限增长。
_TASK_LOCKS: dict[str, dict] = {}
_TASK_LOCKS_GUARD = threading.Lock()


def _lock_scope() -> str:
    """当前生命周期锁作用域：task（默认）或显式回退的 global。"""
    return config.normalize_workflow_lock_scope(
        getattr(config, "WORKFLOW_LOCK_SCOPE", "task"))


def _try_acquire_process_lock(key: str):
    """非阻塞抢进程内锁，返回用于释放的句柄；抢不到返回 None。

    global 模式返回共享的 ``_ADVANCE_LOCK``；task 模式返回该 task 的注册表
    条目（持有期间 refs > 0，条目不会被并发移除）。
    """
    if _lock_scope() == "task":
        with _TASK_LOCKS_GUARD:
            entry = _TASK_LOCKS.get(key)
            if entry is None:
                entry = {"lock": threading.RLock(), "refs": 0}
                _TASK_LOCKS[key] = entry
            entry["refs"] += 1
            lock = entry["lock"]
        if lock.acquire(blocking=False):
            return entry
        _release_task_lock(key, entry, release_lock=False)
        return None
    if _ADVANCE_LOCK.acquire(blocking=False):
        return _ADVANCE_LOCK
    return None


def _release_task_lock(key: str, entry: dict, *, release_lock: bool = True) -> None:
    if release_lock:
        entry["lock"].release()
    with _TASK_LOCKS_GUARD:
        entry["refs"] -= 1
        if entry["refs"] <= 0:
            _TASK_LOCKS.pop(key, None)


def _release_process_lock(key: str, handle) -> None:
    if handle is _ADVANCE_LOCK:
        _ADVANCE_LOCK.release()
    else:
        _release_task_lock(key, handle)


_LIFECYCLE_HELD = threading.local()


# v1.70 P1-6 / #162：临界区计时。按调用方函数分桶，记录等待（抢进程锁）、
# DB lease 获取与持锁时长，供测试/基准读取；不参与业务逻辑。
_LIFECYCLE_STATS: dict[str, dict] = {}
_LIFECYCLE_STATS_LOCK = threading.Lock()


def _held_lifecycles() -> set[str]:
    held = getattr(_LIFECYCLE_HELD, "keys", None)
    if held is None:
        held = set()
        _LIFECYCLE_HELD.keys = held
    return held


def _infer_lifecycle_operation() -> str:
    """推断当前生命周期操作的调用函数名，用于分桶计时。

    ``@contextmanager`` 会把生成器包进 contextlib，因此跳过 contextlib 帧与
    本模块的生成器帧，取第一个真实调用者。
    """
    try:
        frame = sys._getframe(1)
    except ValueError:  # pragma: no cover —— 极浅栈
        return "unknown"
    while frame is not None:
        module = frame.f_globals.get("__name__", "")
        name = frame.f_code.co_name
        if module != "contextlib" and not (
                module == __name__ and name == "workflow_lifecycle_lock"):
            return name
        frame = frame.f_back
    return "unknown"


def _record_lifecycle_lock(op: str, *, wait_ms: float, lease_ms: float,
                           held_ms: float, outcome: str) -> None:
    with _LIFECYCLE_STATS_LOCK:
        row = _LIFECYCLE_STATS.get(op)
        if row is None:
            row = {
                "count": 0, "wait_ms_total": 0.0, "wait_ms_max": 0.0,
                "lease_ms_total": 0.0, "lease_ms_max": 0.0,
                "held_ms_total": 0.0, "held_ms_max": 0.0,
                "last_wait_ms": 0.0, "last_lease_ms": 0.0, "last_held_ms": 0.0,
                "ok": 0, "skipped": 0, "timeout": 0, "reentrant": 0, "noop": 0,
            }
            _LIFECYCLE_STATS[op] = row
        row["count"] += 1
        row["wait_ms_total"] += wait_ms
        row["lease_ms_total"] += lease_ms
        row["held_ms_total"] += held_ms
        row["wait_ms_max"] = max(row["wait_ms_max"], wait_ms)
        row["lease_ms_max"] = max(row["lease_ms_max"], lease_ms)
        row["held_ms_max"] = max(row["held_ms_max"], held_ms)
        row["last_wait_ms"] = wait_ms
        row["last_lease_ms"] = lease_ms
        row["last_held_ms"] = held_ms
        row[outcome] = row.get(outcome, 0) + 1


def lifecycle_lock_metrics() -> dict[str, dict]:
    """返回 workflow 生命周期锁的累计计时快照（供测试/基准读取）。"""
    with _LIFECYCLE_STATS_LOCK:
        snapshot: dict[str, dict] = {}
        for op, row in _LIFECYCLE_STATS.items():
            count = row["count"]
            snapshot[op] = {
                **row,
                "avg_wait_ms": row["wait_ms_total"] / count if count else 0.0,
                "avg_lease_ms": row["lease_ms_total"] / count if count else 0.0,
                "avg_held_ms": row["held_ms_total"] / count if count else 0.0,
            }
        return snapshot


def reset_lifecycle_lock_metrics() -> None:
    """清空计时累计（测试与基准用；不影响锁本身）。"""
    with _LIFECYCLE_STATS_LOCK:
        _LIFECYCLE_STATS.clear()


@contextmanager
def workflow_lifecycle_lock(conn: sqlite3.Connection, task_id: str | None, *,
                            required: bool = True, wait_seconds: float = 0.0,
                            operation: str | None = None):
    """task 级 workflow 生命周期锁：进程内 RLock + 跨进程 DB lease。

    必须在 BEGIN IMMEDIATE / 任何写操作之前进入。嵌套调用（advance → finalize、
    review_step → finalize）通过线程本地集合重入，不会重复申请 DB lease。
    required=False 时抢不到锁返回 False，由调用方跳过本轮。

    ``config.WORKFLOW_LOCK_SCOPE`` 决定进程内互斥作用域：``task``（v1.71 默认）
    按 task_id 使用注册表中的 RLock，无关任务可并行；``global``（显式回退，
    保留一个 release）使用单个 ``_ADVANCE_LOCK``。两种模式下跨进程 DB lease
    都是 ``lifecycle:<task_id>``。

    临界区从抢到进程内锁起算，到释放为止；进入前的只读准备
    （如产物/slice 外部校验）由调用方在锁外完成。持锁时长会按操作分桶记录，
    超过 ``WORKFLOW_LOCK_WARN_MS`` 时写 warning。
    """
    op = operation or _infer_lifecycle_operation()
    key = str(task_id or "").strip()
    if not key:
        _record_lifecycle_lock(
            op, wait_ms=0.0, lease_ms=0.0, held_ms=0.0, outcome="noop")
        yield True
        return
    held = _held_lifecycles()
    if key in held:
        _record_lifecycle_lock(
            op, wait_ms=0.0, lease_ms=0.0, held_ms=0.0, outcome="reentrant")
        yield True
        return

    # 进程内先互斥，避免同进程线程空转 DB lease。作用域由
    # WORKFLOW_LOCK_SCOPE 决定：global 为单锁，task 为按 task_id 分桶。
    deadline = time.monotonic() + max(0.0, float(wait_seconds))
    wait_started = time.perf_counter()
    process_handle = None
    while True:
        process_handle = _try_acquire_process_lock(key)
        if process_handle is not None:
            break
        if time.monotonic() >= deadline:
            _record_lifecycle_lock(
                op, wait_ms=(time.perf_counter() - wait_started) * 1000.0,
                lease_ms=0.0, held_ms=0.0,
                outcome="timeout" if required else "skipped")
            if required:
                raise ConflictError(
                    "workflow_busy: another lifecycle operation is running")
            yield False
            return
        time.sleep(0.05)
    wait_ms = (time.perf_counter() - wait_started) * 1000.0

    lease = None
    body_started = time.perf_counter()
    lease_started = body_started
    lease_ms = 0.0
    outcome = "ok"
    try:
        while True:
            try:
                lease = leases.acquire(
                    conn, "workflow", f"lifecycle:{key}",
                    holder_type="system", holder="workflow",
                    ttl_seconds=config.WORKFLOW_LOCK_TTL_SECONDS,
                    commit=True)
                lease_ms = (time.perf_counter() - lease_started) * 1000.0
                break
            except ConflictError:
                if time.monotonic() >= deadline:
                    outcome = "timeout" if required else "skipped"
                    if required:
                        raise ConflictError(
                            "workflow_busy: another process is operating on this task")
                    yield False
                    return
                time.sleep(0.05)
        held.add(key)
        try:
            yield True
        finally:
            held.discard(key)
            try:
                if conn.in_transaction:
                    conn.rollback()
                leases.release(conn, lease["id"] if lease else None, commit=True)
            except sqlite3.Error:
                pass
    finally:
        held_ms = (time.perf_counter() - body_started) * 1000.0
        _release_process_lock(key, process_handle)
        _record_lifecycle_lock(
            op, wait_ms=wait_ms, lease_ms=lease_ms, held_ms=held_ms,
            outcome=outcome)
        threshold = float(getattr(config, "WORKFLOW_LOCK_WARN_MS", 0.0) or 0.0)
        if threshold > 0 and held_ms >= threshold:
            logger.warning(
                "workflow lifecycle lock %s held %.1fms "
                "(wait %.1fms, lease %.1fms, threshold %.1fms)",
                op, held_ms, wait_ms, lease_ms, threshold)


def _transitive_downstream(steps: list[dict], roots: set[str]) -> set[str]:
    """返回依赖 roots（传递）的步骤，不含 roots 本身。"""
    dependents: dict[str, list[str]] = {}
    for step in steps:
        for dep in step.get("depends_on") or []:
            dependents.setdefault(str(dep), []).append(step["step_id"])
    out: set[str] = set()
    stack = list(roots)
    while stack:
        cur = stack.pop()
        for nxt in dependents.get(cur, []):
            if nxt in roots or nxt in out:
                continue
            out.add(nxt)
            stack.append(nxt)
    return out


def _close_child_task_rows(conn: sqlite3.Connection, ids: list[str], now: str) -> None:
    from . import tasks as tasks_service
    from .tasks import role_eval_hooks
    for tid in ids:
        moved = tasks_service.transition_task(
            conn, tid, "closed",
            from_statuses=("todo", "in_progress", "in_review"),
            fields={"lease_expires_at": None}, now=now)
        if moved:
            # Workflow-driven child closes are terminal events too
            # (REE-COMPLETE-2). Stage the child's evaluation inside the
            # caller's transaction; the caller commits it with the closeout.
            role_eval_hooks.record(
                conn, tid,
                completion_key=role_eval_hooks.completion_key(
                    conn, tid, "delegation_close"),
                terminal_status="closed", commit=False)
        conn.execute(
            "UPDATE task_role_claims SET status='released', lease_expires_at=NULL, "
            "updated_at=? WHERE task_id=? AND status IN ('pending','working')",
            (now, tid))
        from . import runs as runs_service  # 惰性导入避免循环
        runs_service.abandon_active_runs_for_task(conn, tid, commit=False)


def close_step_delegations(conn: sqlite3.Connection, wid: str, step_id: str,
                           *, reason: str) -> list[str]:
    """step failed/execution terminated 时关闭其 open 委派，避免永久阻塞。"""
    wf = conn.execute(
        "SELECT task_id, execution_no FROM workflows WHERE id=?", (wid,)).fetchone()
    if wf is None:
        return []
    # 只关闭本次 execution 的委派；同名 step_id 在新 execution 里的子任务必须保留。
    rows = conn.execute(
        "SELECT id FROM tasks WHERE parent_id=? AND parent_step_id=? "
        "AND COALESCE(type,'') NOT IN ('dispatch','dispatched') "
        "AND status NOT IN ('done','closed') "
        "AND (parent_workflow_id IS NULL OR parent_workflow_id=?) "
        "AND (parent_execution_no IS NULL OR parent_execution_no=?)",
        (wf["task_id"], step_id, wid, wf["execution_no"])).fetchall()
    ids = [r["id"] for r in rows]
    if not ids:
        return []
    now = now_iso()
    _close_child_task_rows(conn, ids, now)
    ledger.emit(
        conn, "delegation.closed_by_workflow", task_id=wf["task_id"],
        workflow_id=wid, step_id=step_id, actor_type="system", actor="workflow",
        payload={"children": ids, "reason": reason},
        mirror_activity=True, activity_kind="comment", activity_role="workflow")
    return ids


def _mention(conn, task_id: str, target: str, message: str,
             sender: str | None = None, *,
             context: MentionContext | str | None = None,
             event: str | None = None) -> None:
    """系统通知：发送者必须是人类能 @ 回去的真实角色（planner/Cindy/assignee）。

    Callers express intent with the non-persisted ``context`` (or a persisted
    ``event``); the classifier derives the stored flags.
    """
    from . import roles as roles_service
    from . import tasks as tasks_service
    who = sender or roles_service.notification_sender(conn, task_id)
    tasks_service.mention(
        conn, task_id, who, target, message,
        context=context, event=event)
