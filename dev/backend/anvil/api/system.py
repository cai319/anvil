"""System-level read-only diagnostics and authorized repairs (#43)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from .. import db, diagnostics, perf_metrics, slo_metrics
from ..definition_schema import DEFINITION_SCHEMA_V2
from ..deps import Auth, get_auth, get_db, require_human
from ..schemas import (
    DiagnosticLevel, DiagnosticSource, DiagnosticsOut,
    FrontendChainMetricsIn,
    FrontendChainReportOut,
    InvariantAuditOut,
    ReconcileRepairOut,
    ReconcileReportOut,
    SystemMetaOut,
    SystemMetricsOut,
)
from ..services import invariant_audit, reconcile
from ..version import API_VERSION, EVENT_SCHEMA_VERSION, VERSION

from ..api_models import ContractRouter

router = ContractRouter()
REPAIR_ACTIONS = (
    "expired_tokens", "stale_runs", "stale_workflows", "legacy_context_slots",
    "state_drift")


def _conversion_status(current: int | None) -> tuple[bool, str]:
    """v1.8x #227: a v4 (or older) database still needs v4 -> v5 conversion."""
    if current is not None and current >= db.TARGET_SCHEMA_VERSION:
        return False, db.V18X_CONVERSION_UP_TO_DATE
    return True, db.V18X_CONVERSION_STATUS


def _migration_probe(conn) -> dict:
    """#475: read-only registry state for the compatibility probe."""
    try:
        report = db.migration_report(conn)
    except Exception:  # noqa: BLE001 —— probe must not break /system/meta
        return {
            "state": "unknown", "schema_version": db.SCHEMA_VERSION,
            "current_version": db.schema_version(conn),
            "target_version": db.TARGET_SCHEMA_VERSION,
            "conversion_required": False,
            "conversion_status": "unknown",
            "applied": [], "pending": [], "failed": [],
        }
    return {
        "state": report["state"],
        "schema_version": report["schema_version"],
        "current_version": report["current_version"],
        "target_version": report["target_version"],
        "conversion_required": report["conversion_required"],
        "conversion_status": report["conversion_status"],
        "applied": report["applied"],
        "pending": report["pending"],
        "failed": report["failed"],
    }


@router.get("/system/meta", response_model=SystemMetaOut)
def get_meta(conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    """Read-only compatibility probe: schema/definition/API/event versions."""
    current = db.schema_version(conn)
    conversion_required, conversion_status = _conversion_status(current)
    migration = _migration_probe(conn)
    return {
        "schema_version": db.SCHEMA_VERSION,
        "database_schema_version": current,
        "target_schema_version": db.TARGET_SCHEMA_VERSION,
        "definition_schema_version": DEFINITION_SCHEMA_V2,
        "api_version": API_VERSION,
        "event_schema_version": EVENT_SCHEMA_VERSION,
        "build_version": VERSION,
        "conversion_required": conversion_required,
        "conversion_status": conversion_status,
        "migration_state": migration["state"],
        "migration": migration,
    }


@router.get("/system/metrics", response_model=SystemMetricsOut)
def get_metrics(request: Request, conn=Depends(get_db),
                auth: Auth = Depends(require_human)):
    """Human-visible process/database performance readings (#446/#455).

    Exposes RSS, SQLite connection pool state (limit/open/active/idle/waiters),
    request concurrency, scheduler last-tick timings/counts, SSE subscriber and
    backpressure counters, role delivery queue depth/retries, and main/graph
    database + WAL sizes. The additive ``slo`` section (#491) exposes
    scheduler phase failures/durations, recovery success rate/MTTR, retry/
    backoff, lease, human-wait, Context Packet, workflow/queue histograms,
    frontend chain metrics, thresholds and alerts. Agent tokens are rejected
    (403): these process-level readings are not task-scoped. The handler reads
    the in-process snapshot, file metadata and read-only DB aggregates for the
    persisted SLO sections on the request connection.
    """
    state = request.app.state
    from ..services import work_queue as work_queue_service

    try:
        work_queue_stats = work_queue_service.stats_all(conn)
    except Exception:  # noqa: BLE001 —— diagnostics must not break metrics
        work_queue_stats = {}
    return perf_metrics.snapshot(
        db_path=getattr(state, "db_path", None),
        graph_db_path=getattr(state, "graph_db_path", None),
        conn=conn, work_queue=work_queue_stats)


@router.get("/system/diagnostics", response_model=DiagnosticsOut)
def get_diagnostics(minimum: DiagnosticLevel = "WARNING",
                    source: DiagnosticSource | None = None,
                    q: str = Query("", max_length=128),
                    limit: int = Query(200, ge=1, le=500),
                    auth: Auth = Depends(require_human)):
    """Recent structured operational events in this process, newest first."""
    return diagnostics.snapshot(minimum, source, q, limit)


@router.post("/system/frontend-metrics", response_model=FrontendChainReportOut)
def post_frontend_metrics(body: FrontendChainMetricsIn,
                          request: Request,
                          auth: Auth = Depends(require_human)):
    """Ingest a frontend request-chain batch for ``/system/metrics`` (#491).

    Human-only like the rest of the system metrics surface; bounded by the
    typed request model (max 1000 latency samples / 100 samples per batch).
    """
    diagnostics.ingest(body.diagnostics)
    return slo_metrics.note_frontend_chain(body.model_dump(exclude={"diagnostics"}))


@router.get("/system/invariants", response_model=InvariantAuditOut)
def get_invariants(
    workflow_id: str | None = Query(
        default=None, description="filter to one workflow id"),
    task_id: str | None = Query(
        default=None, description="filter to one task id"),
    conn=Depends(get_db), auth: Auth = Depends(require_human),
):
    """Read-only execution invariant audit (#468).

    Reports violating Slice/Cycle/Loop/HumanTodo objects and reasons without
    writing business state. Global across tasks, so it shares the human-only
    visibility boundary with ``GET /system/reconcile``.
    """
    return invariant_audit.audit(
        conn, workflow_id=workflow_id, task_id=task_id)


@router.get("/system/reconcile", response_model=ReconcileReportOut)
def get_reconcile(conn=Depends(get_db), auth: Auth = Depends(require_human)):
    """Read-only runtime reconciliation report (doctor/status page).

    报告聚合了全库跨任务的 run/task/role/过期 token 信息，无法按单个任务再
    安全脱敏，因此只对 human 开放（P0-6）；agent token 越权读取返回 403。
    """
    return reconcile.report(conn)


@router.post("/system/reconcile/repair", response_model=ReconcileRepairOut)
def repair_reconcile(body: dict, request: Request, conn=Depends(get_db),
                     auth: Auth = Depends(require_human)):
    """Human-authorized repair of one reconciliation category; writes audit.

    ``state_drift`` 修复需要推进生命周期图，因此使用 app 的 orchestrator；
    该动作仍只对 human 开放，scheduler tick 不会自动调用。
    """
    action = str(body.get("action") or "").strip()
    if action not in REPAIR_ACTIONS:
        raise HTTPException(
            status_code=422,
            detail=f"unknown reconcile action {action!r}; choose one of "
                   f"{', '.join(REPAIR_ACTIONS)}")
    confirm_run_ids = body.get("confirm_run_ids") or []
    if not isinstance(confirm_run_ids, list) or not all(
            isinstance(run_id, str) for run_id in confirm_run_ids):
        raise HTTPException(
            status_code=422,
            detail="confirm_run_ids must be a list of run ids")
    confirm_workflow_ids = body.get("confirm_workflow_ids") or []
    if not isinstance(confirm_workflow_ids, list) or not all(
            isinstance(wid, str) for wid in confirm_workflow_ids):
        raise HTTPException(
            status_code=422,
            detail="confirm_workflow_ids must be a list of workflow ids")
    # 报告时快照：客户端可回传 GET /system/reconcile 的结果，修复按该快照里的
    # 状态集合做 CAS，并逐行重读跳过报告后已变化的行（P0 对账语义）。
    snapshot = body.get("snapshot")
    if snapshot is not None and not isinstance(snapshot, dict):
        raise HTTPException(
            status_code=422,
            detail="snapshot must be the JSON object returned by "
                   "GET /system/reconcile")
    if (action == "state_drift"
            and getattr(request.app.state, "orchestrator", None) is None):
        raise HTTPException(
            status_code=503,
            detail="state_drift repair requires the lifecycle orchestrator")
    return reconcile.repair(
        conn, action, actor=auth.role or "human",
        confirm_run_ids=confirm_run_ids,
        confirm_workflow_ids=confirm_workflow_ids, snapshot=snapshot,
        orchestrator=getattr(request.app.state, "orchestrator", None),
        db_path=getattr(request.app.state, "db_path", None))
