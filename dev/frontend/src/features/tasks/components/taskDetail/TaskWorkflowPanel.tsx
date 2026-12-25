import { SubagentHint } from "../../../workflow/components/SubagentHint";
import { useState } from "react";
import { api } from "../../../../app/api";
import { queries } from "../../../../app/queries";
import { Icon } from "../../../../shared/ui/Icon";
import { WorkflowSummary } from "../../../workflow/components/WorkflowSummary";
import { WorkflowGraph } from "../../../workflow/components/WorkflowGraph";
import { formatDateTime } from "../../../../shared/ui/time";
import {
  attentionCycleInline,
  blockedPredecessorSummary,
  cycleAttentionDetail,
  cycleAttentionTitle,
  cycleBlockedSummary,
  cycleCurrentText,
  cycleDisplayMeta,
  cyclePhaseLabel,
  displayStepMeta,
  loopBlockedSummary,
  loopConcurrencyTitle,
  loopDisplayMeta,
  loopProgressText,
  loopReference,
  loopTitleText,
  remediationActive,
  reworkProgressLabel,
  stepStatusTitle,
  waitingFactTitle,
  type WorkflowViewModelLoop,
  type WorkflowViewModelSlice,
} from "../../../workflow/model/workflowViewModel";
import { CycleAttentionList } from "../../../workflow/components/CycleAttentionList";
import { RemediationBadges } from "../../../workflow/components/RemediationStatus";
import { CYCLE_TERM, LOOP_TERM, SLICE_TERM } from "../../../workflow/model/sliceModel";
import { childState } from "../ChildTaskCard";
import { delegationBlockLabel } from "../../model/delegationObservability";
import { WEIGHT_META } from "../../../workflow/components/WorkflowWeightDialog";
import { stepAuthority } from "./taskDetailHelpers";
import { isReviewableSlice } from "../../../../shared/domain/decisions";
import { isFailedSliceStatus } from "../../../../shared/domain/transitions";
import { WorkflowContractPanel } from "./WorkflowContractPanel";
import { ExecutionPanel } from "./ExecutionPanel";
import type { TaskDetailModel } from "../../hooks/useTaskDetailData";

export function TaskWorkflowPanel({ model }: { model: TaskDetailModel }) {
  const [focusedCycleKey, setFocusedCycleKey] = useState<string | null>(null);
  const task = model.task;
  if (!task) return null;
  const {
    id, busy, act, setWorkflow, displayWorkflow, workflowSummary,
    isViewingHistory, workflowHistory, viewingWorkflow, setViewingWorkflow,
    workflowLoaded, workflowError, workflowMetrics, graphDiff, taskLeases,
    workflowViewModel, executionLoading, executionError, refreshExecution,
    reserveInput, setReserveInput,
    wfView, setWfView, roles, children, runs, setReviewStep,
    setRuntimeFocus, selectTab, refreshWorkflow, refreshWorkflowAux,
    refreshWorkflowHistory, workflowHistoryError, taskLeasesError,
    workflowMetricsError, graphDiffError, workflowSlicesError,
  } = model;

  // Older summaries lack live wait facts. Never override fresh evidence
  // with a stale run list from another tab.
  const suspendedRuns = new Set(runs.filter(r => r.status === "suspended").map(r => r.id));
  const suspendedStepIds = new Set(
    (workflowViewModel?.slices ?? [])
      .filter(slice => slice.status === "running" && slice.run_id && suspendedRuns.has(slice.run_id)
        && (isViewingHistory || !workflowSummary?.run_waits))
      .map(slice => slice.step_id),
  );

  const isReviewable = (slice: WorkflowViewModelSlice): boolean => {
    const st = slice.step;
    return isReviewableSlice({
      status: slice.status,
      gate: st?.gate,
      kind: st?.kind,
      decision_authority: st?.decision_authority,
    }, isViewingHistory);
  };

  const renderStepRow = (slice: WorkflowViewModelSlice) => {
    const st = slice.step;
    const meta = displayStepMeta(slice, suspendedStepIds);
    const tone = meta.tone;
    const label = meta.label;
    const title = slice.title ?? st?.title ?? slice.step_id;
    const roleSlug = slice.role_slug ?? st?.role_slug ?? "";
    const stepChildren = children.filter((c) => c.parent_step_id === slice.step_id);
    // 门禁只看委派：派遣是非阻塞软关联，不参与父 step 收口。
    const stepDelegations = stepChildren.filter((c) => c.relation_type === "delegation");
    const stepDispatches = stepChildren.filter((c) => c.relation_type === "dispatch");
    const openDelegations = stepDelegations.filter(
      (d) => d.status !== "done" && d.status !== "closed");
    const reviewPending = openDelegations.some((d) => d.status === "in_review");
    return (
      <div key={slice.step_id} className="wf-step">
        <span className="wf-id mono">{slice.step_id}</span>
        <div className="wf-main">
          <div className="wf-title">
            {title}
            {slice.subagent_hint && <SubagentHint />}
            <span className="wf-role">{roleSlug}</span>
            {(st?.verifier_role ?? st?.reviewer) && (
              <span className="wf-role">验证：{st?.verifier_role ?? st?.reviewer}</span>
            )}
            {st?.gate && <span className="badge wf-gate">审核门</span>}
            {st?.kind === "decision" && (
              <span className={`badge wf-gate ${stepAuthority(st) === "joint" ? "is-joint" : ""}`}>
                {stepAuthority(st) === "human" ? "人工决策"
                  : stepAuthority(st) === "joint" ? "联合决策" : "AI 决策"}
              </span>
            )}
            {st?.risk_level && st.risk_level !== "normal" && (
              <span className="badge gate-stale">风险 {st.risk_level}</span>
            )}
            {slice.pending_decision_id && (
              <span className="badge wf-gate"
                title={`decision_id: ${slice.pending_decision_id}`}>
                待决策
              </span>
            )}
            {stepDelegations.length > 0 && (
              <span className="badge wf-gate" title="本步骤的委派工单">
                委派 {stepDelegations.length}
              </span>
            )}
            {stepDispatches.length > 0 && (
              <span className="badge wf-gate" title="本步骤发起的派遣任务（不阻塞）">
                派遣 {stepDispatches.length}
              </span>
            )}
            {slice.status === "running" && openDelegations.length > 0 && (
              <span className="badge wf-gate"
                title={reviewPending
                  ? "委派已提交，等待本步骤角色验收"
                  : "父步骤休眠等待委派负责人完成；完成后会自动唤醒"}>
                {reviewPending ? "待验收委派" : "等待委派"} {openDelegations.length}
              </span>
            )}
            <span className={`status tone-${tone}`}
              data-wait={meta.marker} title={stepStatusTitle(slice, suspendedStepIds)}>{label}</span>
          </div>
          {slice.remediations.length > 0 && (
            <div className="muted wf-deps wf-remediation-line">
              <RemediationBadges items={slice.remediations} />
            </div>
          )}
          {slice.waiting_for_human && slice.waiting_reason && (
            <div className="muted wf-deps">
              等待原因：{slice.waiting_reason}
              {slice.waiting_since ? ` · 自 ${slice.waiting_since}` : ""}
            </div>
          )}
          {(st?.depends_on?.length ?? 0) > 0 && (
            <div className="muted wf-deps">依赖：{st!.depends_on.join("、")}</div>
          )}
          {(st?.blocked_by ?? []).map((b) => (
            <div key={b.task_id} className="muted wf-deps wf-blocked-delegation"
              title={b.lineage || undefined}>
              {delegationBlockLabel(b)}
            </div>
          ))}
          {slice.attention_kind === "lane_queued" && slice.blocked_predecessor && (
            <div className="muted wf-deps wf-lane-queue"
              data-attention-kind="lane_queued"
              title={blockedPredecessorSummary(slice.blocked_predecessor)}>
              {blockedPredecessorSummary(slice.blocked_predecessor)}
            </div>
          )}
          {st?.contract && <div className="muted wf-deps">契约：{st.contract}</div>}
          {(slice.failure_reason ?? st?.failure_reason) && (
            <div className="muted wf-deps" data-failure-state={slice.failure_state ?? undefined}>
              失败归因：{slice.failure_reason ?? st?.failure_reason}
            </div>
          )}
          {slice.failure_state === "retrying" && slice.next_retry_at && (
            <div className="muted wf-deps">
              下次重试：{slice.next_retry_at}
            </div>
          )}
          {st?.lease_holder && (
            <div className="muted wf-deps">
              执行租约：{st.lease_holder}
              {st.lease_expires_at ? ` · 到期 ${formatDateTime(st.lease_expires_at)}` : ""}
            </div>
          )}
          {st?.summary && <div className="muted wf-step-summary">{st.summary}</div>}
          {stepChildren.length > 0 && (
            <div className="wf-delegations">
              {stepChildren.map((c) => {
                const s = childState(c);
                return (
                  <a key={`${c.relation_type}:${c.task_id}`} href={`/tasks/${c.task_id}`}
                    className="muted">
                    {c.relation_type === "dispatch" && <span className="chip">派遣</span>}
                    {c.title} <span className={`status status-${s.cls}`}>{s.label}</span>
                  </a>
                );
              })}
            </div>
          )}
        </div>
        <div className="wf-actions">
          {(slice.run_id ?? st?.run_id) && (
            <a href={`/runs/${slice.run_id ?? st!.run_id}`}>会话</a>
          )}
          {st && isReviewable(slice) && (
            <button className="small primary" onClick={() => setReviewStep(st)}>
              {st.kind === "decision" ? "人工决策" : "审查"}
            </button>
          )}
          {!isViewingHistory && st && isFailedSliceStatus(slice.status)
            && !remediationActive(slice) && (
            <button className="small" onClick={() => act(async () => {
              const w = await api.retryWorkflowStep(displayWorkflow!.id, slice.step_id);
              setWorkflow(w);
            })}>重试</button>
          )}
        </div>
      </div>
    );
  };

  const renderLoopList = (loop: WorkflowViewModelLoop) => {
    const meta = loopDisplayMeta(loop, suspendedStepIds);
    const currentCycle = loop.current_cycle;
    const blockedSummary = loopBlockedSummary(loop);
    const attentionCycles = loop.attention_cycles ?? [];
    const loopRef = loopReference(loop);
    const title = loopTitleText(loop, loopRef);
    const progressText = loopProgressText(loop);
    const allDone = loop.total_cycles > 0
      && loop.done_cycles >= loop.total_cycles;
    const currentText = attentionCycles.length > 0 || allDone
      ? (allDone && attentionCycles.length === 0 ? "全部完成" : "")
      : cycleCurrentText(currentCycle, {
        phase: loop.current_phase,
        progress: loop.current_progress,
      });
    const attentionText = attentionCycles.slice(0, 2).map((cycle) => (
      attentionCycleInline(cycle, currentCycle)
    )).join(" ｜ ");
    const focusedCycle = focusedCycleKey
      && focusedCycleKey.startsWith(`${loop.loop_item_id}::`)
      ? focusedCycleKey.slice(loop.loop_item_id.length + 2)
      : null;
    return (
      <details key={`loop-${loop.loop_item_id}`} className="wf-loop-list"
        style={loop.depth ? { marginLeft: loop.depth * 16 } : undefined}>
        <summary className="wf-loop-summary">
          <span className="wf-loop-head">
            <span className="wf-loop-mark">
              <Icon name="refresh" size={12} /> {LOOP_TERM} {loopRef}
            </span>
            <span className="wf-loop-title" title={title}>{title}</span>
            {loop.subagent_count > 0 && <SubagentHint count={loop.subagent_count} />}
            <span className={`status tone-${meta.tone}`}
              data-wait={meta.marker} title={meta.title ?? waitingFactTitle(loop) ?? blockedSummary?.tooltip}>{meta.label}</span>
            {loop.kind_label && (
              <span className="chip wf-loop-kind"
                title={`循环类型：${loop.kind_label}`}>{loop.kind_label}</span>
            )}
            <span
              className={`chip wf-loop-concurrency is-${loop.concurrency}`}
              title={loopConcurrencyTitle(loop)}
            >
              {loop.concurrency_label}
            </span>
          </span>
          <span className="wf-loop-sub">
            <span className="muted">{progressText}</span>
            {loop.pending_decision_count > 0 && (
              <span className="muted">待决策 {loop.pending_decision_count}</span>
            )}
            {loop.remediations.length > 0 && (
              <RemediationBadges items={loop.remediations} />
            )}
            {loop.rework_in_progress_count > 0 && (
              <span className="badge wf-rework"
                title={`该${LOOP_TERM}有 ${loop.rework_in_progress_count} 个返工中 ${SLICE_TERM}`}>
                {reworkProgressLabel(loop.rework_round)}
              </span>
            )}
            {blockedSummary && (
              <span className="muted wf-loop-blocked"
                data-blocked-reason={blockedSummary.primaryReason}
                title={blockedSummary.tooltip}>
                阻塞：{blockedSummary.label}
              </span>
            )}
            {attentionCycles.length > 0 ? (
              <span className="muted wf-loop-attention-summary"
                title={attentionCycles.map((cycle) => (
                  cycleAttentionTitle(cycle)
                )).join("\n")}>
                关注：{attentionText}
                {attentionCycles.length > 2
                  ? ` +${attentionCycles.length - 2}` : ""}
              </span>
            ) : currentText ? (
              <span className="muted wf-loop-focus">{currentText}</span>
            ) : null}
          </span>
        </summary>
        {attentionCycles.length > 0 && (
          <div className="wf-loop-attention">
            <span className="muted wf-attention-title">
              关注{CYCLE_TERM} {attentionCycles.length}
            </span>
            <CycleAttentionList
              cycles={attentionCycles}
              limit={3}
              selectedKey={focusedCycle}
              onSelect={(cycle) => setFocusedCycleKey(
                `${loop.loop_item_id}::${cycle.cycle_key}`,
              )}
            />
          </div>
        )}
        <div className="wf-slice-list">
          {loop.cycles.map((g, index) => {
            const cycleBlocked = cycleBlockedSummary(g);
            const cycleMeta = cycleDisplayMeta(g, suspendedStepIds);
            return (
            <details
              key={`${loop.loop_item_id}::${g.cycle_key}`}
              className="wf-slice-item"
              open={focusedCycle === g.cycle_key}
              onToggle={(event) => {
                const key = `${loop.loop_item_id}::${g.cycle_key}`;
                if (event.currentTarget.open) setFocusedCycleKey(key);
                else if (focusedCycleKey === key) setFocusedCycleKey(null);
              }}
            >
              <summary className="wf-slice-item-summary"
                title={cycleMeta.title ?? waitingFactTitle(g) ?? cycleBlocked?.tooltip}>
                <i className="wf-slice-dot" style={{ background: cycleMeta.color }} />
                <span className="wf-slice-name" title={g.title ?? g.cycle_key}>
                  {index + 1}. {g.title ?? g.cycle_key}
                </span>
                <span className="muted">
                  {g.subagent_count > 0 && <SubagentHint count={g.subagent_count} />}
                  {cycleMeta.marker && <span data-wait={cycleMeta.marker}>{cycleMeta.label} · </span>}
                  {g.done_count}/{g.slice_count} {SLICE_TERM} · {g.phase_label}
                  {g.phase
                    ? ` · 阶段 ${cyclePhaseLabel(g.phase) || g.phase}` : ""}
                  {g.pending_decision_count > 0
                    ? ` · 待决策 ${g.pending_decision_count}` : ""}
                </span>
                {cycleBlocked && (
                  <span className="muted wf-cycle-blocked"
                    data-blocked-reason={cycleBlocked.primaryReason}
                    title={cycleBlocked.tooltip}>
                    {cycleBlocked.label}
                  </span>
                )}
                {g.remediations.length > 0 && (
                  <RemediationBadges items={g.remediations} />
                )}
                {g.attention && (
                  <span className="wf-cycle-attention"
                    style={{ color: cycleMeta.color }}
                    title={cycleAttentionTitle(g)}>
                    {cycleAttentionDetail(g)}
                  </span>
                )}
              </summary>
              <div className="wf-steps">{g.slices.map(renderStepRow)}</div>
            </details>
            );
          })}
        </div>
      </details>
    );
  };

  // 摘要已到但完整详情尚未到达：工作流页按需加载详情，不能误报“还没有工作流”。
  const workflowDetailPending = Boolean(workflowSummary)
    && !displayWorkflow && !workflowError;

  return (
    <div className={`workflow-view ${wfView === "graph" ? "is-graph" : wfView === "exec" ? "is-exec" : "is-list"}`}>
      {!displayWorkflow && !workflowError
        && (!workflowLoaded || workflowDetailPending) && (
        <p className="muted">正在加载工作流…</p>
      )}
      {!displayWorkflow && workflowError && (
        <div className="wf-refresh-error">
          <p className="error">工作流加载失败：{workflowError}</p>
          <button className="small" onClick={() => void refreshWorkflow()}>重试</button>
        </div>
      )}
      {!displayWorkflow && workflowLoaded && !workflowError && !workflowSummary && (
        <p className="muted">还没有工作流。多角色任务启动后，Cindy 会生成步骤状态机并在此展示。</p>
      )}
      {displayWorkflow && workflowError && (
        <div className="wf-refresh-error">
          <p className="error">工作流刷新失败：{workflowError}（当前显示上次成功加载的数据）</p>
          <button className="small" onClick={() => void refreshWorkflow()}>重试</button>
        </div>
      )}
      {(workflowHistoryError || taskLeasesError || workflowMetricsError
        || graphDiffError || workflowSlicesError) && (
        <div className="wf-refresh-error" role="alert">
          <p className="error">
            {[
              workflowHistoryError && `执行历史加载失败：${workflowHistoryError}`,
              taskLeasesError && `租约加载失败：${taskLeasesError}`,
              workflowMetricsError && `指标加载失败：${workflowMetricsError}`,
              graphDiffError && `图谱差异加载失败：${graphDiffError}`,
              workflowSlicesError && `切片读模型加载失败：${workflowSlicesError}`,
            ].filter(Boolean).join("；")}
          </p>
          <button className="small" onClick={() => {
            void refreshWorkflow();
            void refreshWorkflowHistory();
            refreshWorkflowAux();
          }}>重试</button>
        </div>
      )}
      {displayWorkflow && workflowViewModel && (
        <>
          <WorkflowContractPanel model={model} />
          <WorkflowSummary workflow={displayWorkflow} taskStatus={task.status}
            metrics={workflowMetrics} diff={graphDiff} viewModel={workflowViewModel} />
          {!isViewingHistory && taskLeases && (
            <details className="wf-leases">
              <summary>
                路径预留 · {(taskLeases.paths || []).filter((p) => p.status === "active").length}
                <span className="muted">执行租约 {taskLeases.steps.filter((s) => s.lease_status === "active").length}</span>
              </summary>
              <div className="wf-lease-list">
                {(taskLeases.paths || []).filter((p) => p.status === "active").map((p) => (
                  <div key={p.id} className="wf-lease-row">
                    <span className="mono">{p.resource_key.split(":").slice(1).join(":")}</span>
                    <span className="muted">{p.holder || "—"}</span>
                    <span className="muted">
                      {p.expires_at ? `到期 ${formatDateTime(p.expires_at)}` : ""}
                    </span>
                    <button className="small" onClick={() => act(async () => {
                      await api.releaseTaskPaths(id,
                        [p.resource_key.split(":").slice(1).join(":")], p.holder || "human");
                      refreshWorkflow();
                    })}>释放</button>
                  </div>
                ))}
                {taskLeases.steps.filter((s) => s.lease_status === "active").map((s) => (
                  <div key={`${s.workflow_id}:${s.step_id}`} className="wf-lease-row">
                    <span className="mono">{s.step_id}</span>
                    <span className="muted">执行中 · {s.holder || "—"} · fence {s.fence_token}</span>
                    <span className="muted">
                      {s.expires_at ? `到期 ${formatDateTime(s.expires_at)}` : ""}
                    </span>
                  </div>
                ))}
                {taskLeases.paths.filter((p) => p.status === "active").length === 0
                  && taskLeases.steps.filter((s) => s.lease_status === "active").length === 0 && (
                  <span className="muted">当前没有活跃租约。</span>
                )}
                <div className="wf-lease-form">
                  <label htmlFor="wf-lease-input">预留路径</label>
                  <div className="wf-lease-form-row">
                    <input id="wf-lease-input" value={reserveInput}
                      autoComplete="off" spellCheck={false}
                      placeholder="src/a.ts, src/b.ts"
                      onChange={(e) => setReserveInput(e.target.value)} />
                    <button disabled={!reserveInput.trim()} onClick={() => act(async () => {
                      const paths = reserveInput.split(",").map((x) => x.trim()).filter(Boolean);
                      if (!paths.length) return;
                      await api.reserveTaskPaths(id, paths, "human");
                      setReserveInput("");
                      refreshWorkflow();
                    })}>预留</button>
                  </div>
                  <span className="wf-lease-hint">
                    逗号分隔多个路径；预留给当前任务，避免并发写冲突。
                  </span>
                </div>
              </div>
            </details>
          )}
          {isViewingHistory && (
            <div className="wf-history-banner">
              <span>
                正在查看第 {displayWorkflow.execution_no || 1} 次执行（只读）
              </span>
              <button className="small primary" onClick={() => setViewingWorkflow(null)}>
                回到当前执行
              </button>
            </div>
          )}
          {workflowHistory.length > 1 && (
            <details className="wf-history">
              <summary>
                执行历史 · {workflowHistory.length} 次
                <span className="muted">可查看旧执行记录，产物路径和文件指纹仅用于核对，无法恢复文件</span>
              </summary>
              <div className="wf-history-list">
                {workflowHistory.map((item) => (
                  <button key={item.id} type="button"
                    className={`wf-history-row is-${item.status} ${viewingWorkflow?.id === item.id ? "is-selected" : ""}`}
                    onClick={() => act(async () => {
                      setViewingWorkflow(await queries.workflowDetail(id, item.id));
                    })}>
                    <span className="wf-history-no">第 {item.execution_no} 次</span>
                    {(() => {
                      const waitingHuman = item.status === "running"
                        && (item.waiting_human_count ?? 0) > 0;
                      return (
                        <span
                          className={`status ${waitingHuman
                            ? "tone-yellow"
                            : `status-${item.status === "done" ? "done" : item.status === "running" ? "in_progress" : "closed"}`}`}
                          title={waitingHuman
                            ? `${item.waiting_human_count} 个步骤等待人工回复`
                            : undefined}
                        >
                          {item.status === "done" ? "已完成"
                            : waitingHuman ? "等待人工"
                              : item.status === "running" ? "执行中" : "已终止"}
                        </span>
                      );
                    })()}
                    {item.weight && (
                      <span className={`wf-weight is-${item.weight}`}>
                        {WEIGHT_META[item.weight].label}
                      </span>
                    )}
                    <span className="muted">{formatDateTime(item.created_at)}</span>
                    <span className="muted">
                      {item.approved_count || 0}/{item.step_count} 步完成
                    </span>
                    {item.metrics && (
                      <span className="muted">
                        决策 {item.metrics.decisions?.total ?? 0} · 打回 {item.metrics.decisions?.rejected ?? 0}
                      </span>
                    )}
                    {item.termination_reason && (
                      <span className="wf-history-reason">原因：{item.termination_reason}</span>
                    )}
                  </button>
                ))}
              </div>
            </details>
          )}
          <div className="role-picker" style={{ margin: "4px 0 10px" }}>
            <button className={`small ${wfView === "graph" ? "primary" : ""}`}
              onClick={() => setWfView("graph")}>图谱</button>
            <button className={`small ${wfView === "list" ? "primary" : ""}`}
              onClick={() => setWfView("list")}>列表</button>
            <button className={`small ${wfView === "exec" ? "primary" : ""}`}
              title="按 canonical cycle_id / slice_id 展示执行看板"
              onClick={() => setWfView("exec")}>执行看板</button>
          </div>
          {wfView === "exec" ? (
            <ExecutionPanel
              viewModel={workflowViewModel}
              loading={executionLoading}
              error={executionError}
              onRefresh={() => { void refreshExecution(); }}
            />
          ) : wfView === "graph" ? (
            <WorkflowGraph
              viewModel={workflowViewModel}
              roles={roles}
              childTasks={children}
              suspendedStepIds={suspendedStepIds}
              busy={busy}
              readOnly={isViewingHistory}
              onOpenReview={(step) => setReviewStep(step)}
              onRetry={(step) => act(async () => {
                setWorkflow(await api.retryWorkflowStep(displayWorkflow!.id, step.step_id));
              })}
              onOpenRoleContext={(role, sliceKey, runId, sliceId) => {
                setRuntimeFocus({ role, sliceKey, runId, sliceId });
                selectTab("runtime");
              }}
            />
          ) : (
            <div className="wf-steps">
              {workflowViewModel.list_entries.map((entry) => (
                entry.kind === "loop"
                  ? renderLoopList(entry.loop)
                  : renderStepRow(entry.slice)
              ))}
            </div>
          )}
        </>
      )}
    </div>
  );
}
