"""问题板（Issue Board）API：reviewer 写入、human 逐条确认、任务闸门。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from .. import services
from ..deps import Auth, get_auth, get_db, require_human
from ..schemas import (
    FindingBatchIn, FindingCompleteIn, FindingDecisionIn, FindingIn, FindingOut,
    FindingPatch, FindingSchemaOut, FindingSummaryOut, ReviewersIn,
)
from ..services import findings as findings_service
from ..services.evidence import EvidenceResolutionError
from ..services.tasks import ConflictError
from . import access, events

from ..api_models import ContractRouter, FindingArtifactsOut, FindingBatchOut

router = ContractRouter()


def _publish_finding(conn, tid: str, action: str,
                     finding_id: str | None = None) -> None:
    """问题板变更实时通知：CLI/其他角色写入后，Web 列表与抽屉立即刷新。"""
    events.publish_task(conn, {
        "id": tid, "kind": "finding", "action": action,
        "finding_id": finding_id,
    })


def _conflict(exc: Exception, *, not_found: bool = False) -> HTTPException:
    if isinstance(exc, EvidenceResolutionError):
        return HTTPException(status_code=422, detail=exc.as_dict())
    if isinstance(exc, findings_service.FindingValidationError):
        return HTTPException(status_code=422, detail={
            "missing_fields": exc.missing_fields,
            "errors": exc.errors,
            "message": str(exc),
        })
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, LookupError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, ConflictError):
        if not_found and "not enabled" in str(exc):
            return HTTPException(status_code=404, detail=str(exc))
        return HTTPException(status_code=409, detail=str(exc))
    return HTTPException(status_code=400, detail=str(exc))


def _reviewer(conn, auth: Auth, tid: str) -> None:
    if not findings_service.is_reviewer(conn, tid, auth.role):
        raise HTTPException(status_code=403, detail="only task reviewers can write findings")


def _can_manage_reviewers(conn, auth: Auth, tid: str, task: dict) -> None:
    if auth.role in (None, "human"):
        return
    if services.roles.is_onboarding(conn, auth.role):
        return
    if task.get("planner") == auth.role:
        return
    raise HTTPException(
        status_code=403, detail="only the planner, onboarding assistant or human can set reviewers")


def _wake_finding_author(request: Request, conn, tid: str, author: str,
                         message: str) -> None:
    """唤醒 finding 作者；作者已被移出 reviewer 时回退到当前全部 reviewer。"""
    roles = [author] if findings_service.is_reviewer(conn, tid, author) else []
    if not roles:
        roles = findings_service.reviewer_roles(conn, tid)
    for role in roles:
        _wake_finding_reviewer(request, conn, tid, role, message)


def _wake_finding_reviewer(request: Request, conn, tid: str, role: str,
                           message: str) -> None:
    """唤醒 reviewer 处理问题板。专用 [anvil:findings] run，不落 REPLY_PROTOCOL。"""
    if not role:
        return
    orch = getattr(request.app.state, "orchestrator", None)
    # 问题板是 task 级工作：只能复用 task-level run，绝不 resume 某个 slice step run。
    active = services.runs.find_active_run(conn, tid, role, slice_key=None)
    # 只有同角色的 findings run 才值得 resume/review；旧的 mention/reply/step run
    # 不能吞掉问题板请求（真实案例：suspended 的 mention run 让 reviewer 永不被唤醒）。
    active_is_findings = bool(active) and str(
        active.get("prompt") or "").startswith("[anvil:findings]")
    if active and active_is_findings:
        status = str(active.get("status") or "")
        if status == "reviewing":
            if orch:
                try:
                    orch.resume_review(request.app.state.db_path, active["id"], False)
                except Exception:  # noqa: BLE001
                    pass
            return
        if status == "suspended":
            if orch:
                try:
                    orch.pump(request.app.state.db_path, active["id"], "resume", {})
                except Exception:  # noqa: BLE001
                    pass
            return
        if status in ("created", "projecting", "running"):
            # 正在执行/排队：不能 resume 造成同一 run 重复投递；新建 findings run 排队。
            pass
    run = services.runs.create_run(
        conn, role, tid,
        prompt=("[anvil:findings] 问题板需要复核/更新。\n"
                f"{message}\n\n"
                "请读取现有 findings，更新或新增条目，完成后执行 "
                "`anvil finding complete --task $ANVIL_TASK_ID --summary \"...\"`。\n"
                "如果检查后没有发现问题，也必须直接执行 finding complete，"
                "并在 summary 写明“未发现问题”，不要留下未完成的问题板。"))
    if orch:
        try:
            orch.pump(request.app.state.db_path, run["id"], "wake", {})
        except Exception:  # noqa: BLE001
            pass


@router.get("/tasks/{tid}/findings/schema", response_model=FindingSchemaOut)
def finding_schema(tid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    access.assert_task_read(conn, auth, tid)
    return findings_service.schema()


@router.get("/tasks/{tid}/findings/summary", response_model=FindingSummaryOut)
def finding_summary(tid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    access.assert_task_read(conn, auth, tid)
    try:
        return findings_service.board_summary(conn, tid)
    except (LookupError, ConflictError) as exc:
        raise _conflict(exc, not_found=True)


@router.post("/tasks/{tid}/findings/complete")
def complete_finding_board(tid: str, body: FindingCompleteIn,
                           conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    access.assert_task_read(conn, auth, tid)
    # Service permission is authoritative (reviewer, or safe human fallback).
    try:
        board = findings_service.complete_board(conn, tid, auth.role or "", body.summary)
    except (LookupError, ConflictError, PermissionError) as exc:
        raise _conflict(exc, not_found=True)
    _publish_finding(conn, tid, "board_complete")
    return board


@router.post("/tasks/{tid}/findings/reopen")
def reopen_finding_board(tid: str, body: FindingDecisionIn, request: Request,
                         conn=Depends(get_db), auth: Auth = Depends(require_human)):
    access.assert_task_read(conn, auth, tid)
    try:
        board = findings_service.reopen_board(conn, tid, auth.role or "human", body.note)
    except (LookupError, ConflictError) as exc:
        raise _conflict(exc, not_found=True)
    for role in findings_service.reviewer_roles(conn, tid):
        _wake_finding_reviewer(request, conn, tid, role,
                               (body.note or "").strip() or "问题板已退回，请复核 findings。")
    _publish_finding(conn, tid, "board_reopen")
    return board


@router.get("/tasks/{tid}/findings/{fid}/artifacts",
            response_model=FindingArtifactsOut)
def get_finding_artifacts(tid: str, fid: str, conn=Depends(get_db),
                          auth: Auth = Depends(get_auth)):
    """该 finding 的关联产物：显式交付件 + 名下 POC 作业 artifacts。

    只按 ``finding_id`` 精确归集，不按 step/file_path 反查，确保单一 finding
    隔离；finding 不属于该任务时返回 404。
    """
    access.assert_task_read(conn, auth, tid)
    if findings_service.get_finding(conn, fid, tid) is None:
        raise HTTPException(status_code=404, detail="finding not found")
    return services.finding_artifacts.read_model(conn, tid, fid)


@router.get("/tasks/{tid}/findings", response_model=FindingSummaryOut)
def list_findings(tid: str, status: str | None = None, severity: str | None = None,
                  risk_type: str | None = None, q: str | None = None,
                  limit: int = 500, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    access.assert_task_read(conn, auth, tid)
    try:
        items = findings_service.list_findings(
            conn, tid, status=status, severity=severity,
            risk_type=risk_type, q=q, limit=limit)
        summary = findings_service.board_summary(conn, tid)
    except (LookupError, ConflictError) as exc:
        raise _conflict(exc, not_found=True)
    return {**summary, "items": items}


@router.post("/tasks/{tid}/findings/batch/preview",
             response_model=FindingBatchOut)
def preview_finding_batch(tid: str, body: FindingBatchIn | None = None,
                          conn=Depends(get_db),
                          auth: Auth = Depends(require_human)):
    """H6 preview: counts, gating-skipped and a sample before any confirmation."""
    access.assert_task_read(conn, auth, tid)
    body = body or FindingBatchIn()
    try:
        return findings_service.batch_preview(
            conn, tid, finding_ids=body.finding_ids, severity=body.severity,
            risk_type=body.risk_type, board=body.board)
    except (LookupError, ConflictError) as exc:
        raise _conflict(exc, not_found=True)


@router.post("/tasks/{tid}/findings/batch/confirm",
             response_model=FindingBatchOut)
def confirm_finding_batch(tid: str, body: FindingBatchIn | None = None,
                          conn=Depends(get_db),
                          auth: Auth = Depends(require_human)):
    """H6 confirm: one audited batch of non-gating findings; gating stays manual."""
    access.assert_task_read(conn, auth, tid)
    body = body or FindingBatchIn()
    try:
        result = findings_service.batch_confirm(
            conn, tid, auth.role or "human", finding_ids=body.finding_ids,
            severity=body.severity, risk_type=body.risk_type,
            board=body.board, note=body.note, preview_id=body.preview_id)
    except (LookupError, ConflictError) as exc:
        raise _conflict(exc, not_found=True)
    _publish_finding(conn, tid, "batch_confirm")
    return result


def _external_error(exc: Exception) -> HTTPException:
    if isinstance(exc, services.issue_tracker.IssueTrackerTimeout):
        return HTTPException(status_code=504, detail=str(exc))
    if isinstance(exc, services.issue_tracker.IssueTrackerError):
        return HTTPException(status_code=502, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=422, detail=str(exc))
    return _conflict(exc, not_found=True)


@router.post("/tasks/{tid}/findings/external-submit")
def external_submit_findings(tid: str, body: dict | None = None,
                             conn=Depends(get_db),
                             auth: Auth = Depends(require_human)):
    """人工把问题板中可提交的 findings 批量提交到外部问题跟踪服务器。"""
    access.assert_task_read(conn, auth, tid)
    ids = (body or {}).get("finding_ids")
    if ids is not None and not isinstance(ids, list):
        raise HTTPException(status_code=422, detail="finding_ids must be a list")
    try:
        result = services.issue_tracker.export_findings(
            conn, tid, ids, actor=auth.role or "human")
    except (LookupError, PermissionError, ConflictError,
            services.issue_tracker.IssueTrackerError, ValueError) as exc:
        raise _external_error(exc)
    _publish_finding(conn, tid, "external_submit")
    return result


@router.post("/tasks/{tid}/findings/{fid}/external-submit")
def external_submit_finding(tid: str, fid: str, conn=Depends(get_db),
                            auth: Auth = Depends(require_human)):
    """人工把单条 finding 提交到外部问题跟踪服务器。"""
    access.assert_task_read(conn, auth, tid)
    try:
        services.issue_tracker.export_findings(
            conn, tid, [fid], actor=auth.role or "human")
        finding = findings_service.get_finding(conn, fid, tid)
        if finding is None:
            raise HTTPException(status_code=404, detail="finding not found")
    except (LookupError, PermissionError, ConflictError,
            services.issue_tracker.IssueTrackerError, ValueError) as exc:
        raise _external_error(exc)
    _publish_finding(conn, tid, "external_submit", fid)
    return finding


@router.post("/tasks/{tid}/findings", status_code=201, response_model=FindingOut)
def create_finding(tid: str, body: FindingIn, conn=Depends(get_db),
                   auth: Auth = Depends(get_auth)):
    access.assert_task_read(conn, auth, tid)
    _reviewer(conn, auth, tid)
    payload = body.model_dump()
    evidence = payload.pop("evidence", None)
    autofill = bool(payload.pop("evidence_autofill", False))
    try:
        finding = findings_service.create_finding(
            conn, tid, auth.role or "", payload,
            workflow_id=body.workflow_id, step_id=body.step_id,
            run_id=body.run_id, slice_id=body.slice_id, cycle_id=body.cycle_id,
            loop_item_id=body.loop_item_id,
            evidence=evidence, autofill_evidence=autofill)
    except (LookupError, ConflictError, PermissionError,
            EvidenceResolutionError) as exc:
        raise _conflict(exc, not_found=True)
    _publish_finding(conn, tid, "create", finding.get("id"))
    return finding


@router.get("/tasks/{tid}/findings/{fid}", response_model=FindingOut)
def get_finding(tid: str, fid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    access.assert_task_read(conn, auth, tid)
    finding = findings_service.get_finding(conn, fid, tid)
    if finding is None:
        raise HTTPException(status_code=404, detail="finding not found")
    return finding


@router.patch("/tasks/{tid}/findings/{fid}", response_model=FindingOut)
def update_finding(tid: str, fid: str, body: FindingPatch, conn=Depends(get_db),
                   auth: Auth = Depends(get_auth)):
    access.assert_task_read(conn, auth, tid)
    _reviewer(conn, auth, tid)
    payload = body.model_dump(exclude_unset=True)
    evidence = payload.pop("evidence", None)
    autofill = bool(payload.pop("evidence_autofill", False))
    try:
        finding = findings_service.update_finding(
            conn, tid, fid, auth.role or "", payload,
            evidence=evidence, autofill_evidence=autofill)
    except (LookupError, ConflictError, PermissionError,
            EvidenceResolutionError) as exc:
        raise _conflict(exc, not_found=True)
    _publish_finding(conn, tid, "update", fid)
    return finding


@router.post("/tasks/{tid}/findings/{fid}/submit", response_model=FindingOut)
def submit_finding(tid: str, fid: str, conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    access.assert_task_read(conn, auth, tid)
    _reviewer(conn, auth, tid)
    try:
        finding = findings_service.submit_finding(conn, tid, fid, auth.role or "")
    except (LookupError, ConflictError, PermissionError) as exc:
        raise _conflict(exc, not_found=True)
    _publish_finding(conn, tid, "submit", fid)
    return finding


@router.post("/tasks/{tid}/findings/{fid}/withdraw", response_model=FindingOut)
def withdraw_finding(tid: str, fid: str, body: FindingDecisionIn,
                     conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """作者撤回自己 submitted 且未被人处置的 finding（H2，终态）。"""
    access.assert_task_read(conn, auth, tid)
    _reviewer(conn, auth, tid)
    try:
        finding = findings_service.withdraw_finding(
            conn, tid, fid, auth.role or "", body.note)
    except (LookupError, ConflictError, PermissionError) as exc:
        raise _conflict(exc, not_found=True)
    _publish_finding(conn, tid, "withdraw", fid)
    return finding


@router.post("/tasks/{tid}/findings/{fid}/contest", response_model=FindingOut)
def contest_finding(tid: str, fid: str, body: FindingDecisionIn, request: Request,
                    conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """reviewer 对他人的 submitted finding 提出异议（H2，角色间纠错）。"""
    access.assert_task_read(conn, auth, tid)
    _reviewer(conn, auth, tid)
    try:
        finding = findings_service.contest_finding(
            conn, tid, fid, auth.role or "", body.note)
    except (LookupError, ConflictError, PermissionError) as exc:
        raise _conflict(exc, not_found=True)
    _wake_finding_author(
        request, conn, tid, finding["author_role"],
        (body.note or "").strip() or "你的 finding 被其他 reviewer 提出异议，请复核。")
    _publish_finding(conn, tid, "contest", fid)
    return finding


@router.post("/tasks/{tid}/findings/{fid}/resubmit", response_model=FindingOut)
def resubmit_finding(tid: str, fid: str, conn=Depends(get_db),
                     auth: Auth = Depends(get_auth)):
    """作者在 changes_requested 后重新提交（H2）。"""
    access.assert_task_read(conn, auth, tid)
    _reviewer(conn, auth, tid)
    try:
        finding = findings_service.resubmit_finding(
            conn, tid, fid, auth.role or "")
    except (LookupError, ConflictError, PermissionError) as exc:
        raise _conflict(exc, not_found=True)
    _publish_finding(conn, tid, "resubmit", fid)
    return finding


@router.post("/tasks/{tid}/findings/{fid}/confirm", response_model=FindingOut)
def confirm_finding(tid: str, fid: str, body: FindingDecisionIn,
                    conn=Depends(get_db), auth: Auth = Depends(require_human)):
    access.assert_task_read(conn, auth, tid)
    try:
        finding = findings_service.confirm_finding(
            conn, tid, fid, auth.role or "human", body.note)
    except (LookupError, ConflictError) as exc:
        raise _conflict(exc, not_found=True)
    _publish_finding(conn, tid, "confirm", fid)
    return finding


@router.post("/tasks/{tid}/findings/{fid}/false-positive", response_model=FindingOut)
def false_positive_finding(tid: str, fid: str, body: FindingDecisionIn,
                           conn=Depends(get_db), auth: Auth = Depends(require_human)):
    access.assert_task_read(conn, auth, tid)
    try:
        finding = findings_service.mark_false_positive(
            conn, tid, fid, auth.role or "human", body.note)
    except (LookupError, ConflictError) as exc:
        raise _conflict(exc, not_found=True)
    _publish_finding(conn, tid, "false_positive", fid)
    return finding


@router.post("/tasks/{tid}/findings/{fid}/request-changes", response_model=FindingOut)
def request_finding_changes(tid: str, fid: str, body: FindingDecisionIn, request: Request,
                            conn=Depends(get_db), auth: Auth = Depends(require_human)):
    access.assert_task_read(conn, auth, tid)
    try:
        finding = findings_service.request_changes(
            conn, tid, fid, auth.role or "human", body.note)
    except (LookupError, ConflictError) as exc:
        raise _conflict(exc, not_found=True)
    _wake_finding_author(request, conn, tid, finding["author_role"],
                         (body.note or "").strip() or "请重新评估该 finding。")
    _publish_finding(conn, tid, "request_changes", fid)
    return finding


@router.post("/tasks/{tid}/findings/{fid}/reopen", response_model=FindingOut)
def reopen_finding(tid: str, fid: str, body: FindingDecisionIn, request: Request,
                   conn=Depends(get_db), auth: Auth = Depends(require_human)):
    access.assert_task_read(conn, auth, tid)
    try:
        finding = findings_service.request_changes(
            conn, tid, fid, auth.role or "human", body.note)
    except (LookupError, ConflictError) as exc:
        raise _conflict(exc, not_found=True)
    _wake_finding_author(request, conn, tid, finding["author_role"],
                         (body.note or "").strip() or "请重新评估该 finding。")
    _publish_finding(conn, tid, "reopen", fid)
    return finding


@router.delete("/tasks/{tid}/findings/{fid}", status_code=204)
def delete_finding(tid: str, fid: str, conn=Depends(get_db),
                   auth: Auth = Depends(get_auth)):
    access.assert_task_read(conn, auth, tid)
    finding = findings_service.get_finding(conn, fid, tid)
    if finding is None:
        raise HTTPException(status_code=404, detail="finding not found")
    if auth.role not in (None, "human"):
        _reviewer(conn, auth, tid)
        if finding["status"] not in ("draft", "changes_requested"):
            raise HTTPException(
                status_code=409, detail="only draft/changes_requested findings can be deleted")
    findings_service.delete_finding(conn, tid, fid, auth.role or "human")
    _publish_finding(conn, tid, "delete", fid)
    return None


_STEP_TERMINAL = ("approved", "skipped", "failed")


def _maybe_wake_board_reviewers(request: Request, conn, tid: str,
                                task: dict, summary: dict) -> None:
    """后启用问题板后，按 workflow 所处阶段决定是否立即唤醒 reviewer。

    - 结果评审阶段（in_review/done）：立即唤醒整理问题；
    - workflow 运行中：reviewer 还有 pending/running/submitted 对应步骤时，
      交给该步骤处理（步骤协议会注入 finding 写入）；对应步骤已过或不存在时
      立即唤醒；
    - todo/closed：不触发，保持创建任务流程与人工回退/重开路径。
    """
    if not task.get("issue_board_enabled"):
        return
    if summary["board"].get("status") == "completed":
        return
    status = str(task.get("status") or "")
    if status in ("todo", "closed"):
        return
    wf = conn.execute(
        "SELECT id, status FROM workflows WHERE task_id=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (tid,)).fetchone()
    running = status == "in_progress" and wf is not None and wf["status"] == "running"
    roles = list(summary.get("reviewers") or [])
    for role in roles:
        if running:
            steps = conn.execute(
                "SELECT status FROM workflow_steps WHERE workflow_id=? AND role_slug=?",
                (wf["id"], role)).fetchall()
            if steps and any(r["status"] not in _STEP_TERMINAL for r in steps):
                continue  # 还有该角色的处理环节；等步骤自己处理 findings
        # 结果评审/已过环节/没有对应步骤：立即唤醒 reviewer。
        _wake_finding_reviewer(
            request, conn, tid, role,
            "问题板已启用，请检查任务产出并整理 findings。"
            "如果检查后没有发现问题，也请直接完成问题板并在 summary 写明。")


@router.post("/tasks/{tid}/reviewers")
def set_reviewers(tid: str, body: ReviewersIn, request: Request,
                  conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    access.assert_task_read(conn, auth, tid)
    task = services.tasks.get(conn, tid)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    _can_manage_reviewers(conn, auth, tid, task)
    source = "human" if auth.role in (None, "human") else "cindy"
    try:
        result = findings_service.add_reviewers(
            conn, tid, body.roles, by=auth.role or "human", source=source)
    except (LookupError, ConflictError) as exc:
        raise _conflict(exc, not_found=True)
    _maybe_wake_board_reviewers(request, conn, tid, task, result)
    _publish_finding(conn, tid, "reviewers")
    return result


def _late_board_planner(conn, task: dict) -> str:
    """后启用问题板的 reviewer 规划者：任务 planner，缺省/失效时回退 Cindy。"""
    planner = str(task.get("planner") or "").strip()
    role = services.roles.get(conn, planner) if planner else None
    if role is None or not role.get("enabled", True):
        planner = services.roles.ensure_onboarding(conn)["slug"]
    if task.get("planner") != planner:
        from ..util import now_iso
        services.tasks.update_task_fields(
            conn, task["id"], fields={"planner": planner}, now=now_iso())
    return planner


@router.post("/tasks/{tid}/issue-board/enable")
def enable_issue_board(tid: str, request: Request, conn=Depends(get_db),
                       auth: Auth = Depends(require_human)):
    """后启用问题板（仅 human）：打开 board，并由 planner（Cindy）选择 reviewer。

    与创建任务流程一致：human 不选 review role，Cindy 从现有角色中挑选，
    且审查者必须独立于实现者/发现问题者。允许非归档任务，包括 workflow
    运行中、in_review 与 done。已启用且已有 reviewer 时只是幂等打开。
    """
    task = services.tasks.get(conn, tid)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    if task.get("archived_at"):
        raise HTTPException(
            status_code=409, detail="archived task cannot enable the issue board")
    if task.get("issue_board_enabled") and findings_service.reviewer_roles(conn, tid):
        return findings_service.board_summary(conn, tid)

    was_enabled = bool(task.get("issue_board_enabled"))
    planner = _late_board_planner(conn, task)
    try:
        findings_service.enable_board(conn, tid, by=auth.role or "human")
        existing = services.runs.find_active_run(
            conn, tid, planner, slice_key=None)
        # 本次才开板：任何在跑的 planner 都不知道问题板，重启并带上 reviewer 约束。
        # 已开板但 reviewer 未落库：复用正在规划的 run；回复/澄清 run 不能吞掉请求。
        if existing is None:
            replace = False
        elif not was_enabled:
            replace = True
        else:
            replace = not str(existing.get("prompt") or "").startswith(
                services.planning.PLAN_MARKER)
        services.planning.start_planner_run(
            conn,
            request.app.state.db_path,
            getattr(request.app.state, "orchestrator", None),
            tid,
            planner,
            extra_constraint=(
                findings_service.LATE_BOARD_MARKER + "\n"
                + findings_service.LATE_BOARD_REVIEWER_CONSTRAINT),
            replace_active=replace,
        )
        conn.commit()
    except (LookupError, ConflictError) as exc:
        conn.rollback()
        raise _conflict(exc, not_found=True)
    except Exception:
        conn.rollback()
        raise
    _publish_finding(conn, tid, "enable")
    events.publish_task(conn, {"id": tid, "kind": "plan", "planner": planner})
    return findings_service.board_summary(conn, tid)


@router.delete("/tasks/{tid}/reviewers/{role}", status_code=200)
def remove_reviewer(tid: str, role: str, conn=Depends(get_db),
                    auth: Auth = Depends(require_human)):
    access.assert_task_read(conn, auth, tid)
    try:
        result = findings_service.remove_reviewer(
            conn, tid, role, by=auth.role or "human")
    except (LookupError, ConflictError) as exc:
        raise _conflict(exc, not_found=True)
    _publish_finding(conn, tid, "reviewers")
    return result
