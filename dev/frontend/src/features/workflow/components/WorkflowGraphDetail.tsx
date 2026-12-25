import { Fragment, type Ref } from "react";
import type { WorkflowStep } from "../../../app/api";
import { Icon } from "../../../shared/ui/Icon";
import { formatDateTime } from "../../../shared/ui/time";
import {
  decisionAuthorityShortLabel,
  resolveDecisionAuthority,
} from "../../../shared/domain/decisions";
import { isFailedSliceStatus } from "../../../shared/domain/transitions";
import {
  blockedPredecessorSummary, blockedReasonPresentation, cycleAttentionDetail,
  cycleAttentionTitle, cycleBlockedSummary, cycleDisplayMeta, cyclePhaseLabel,
  displayStepMeta, loopReference, loopTitleText, phaseDisplayMeta,
  remediationActive, reworkProgressLabel,
  stepStatusTitle, waitingFactTitle,
  type WorkflowDisplayStatusMeta,
  type WorkflowViewModelCycle,
  type WorkflowViewModelLoop,
  type WorkflowViewModelPhase,
  type WorkflowViewModelSlice,
} from "../model/workflowViewModel";
import { CYCLE_TERM, LOOP_TERM, SLICE_TERM } from "../model/sliceModel";
import { CycleAttentionList } from "./CycleAttentionList";
import { RemediationBadges } from "./RemediationStatus";

export interface WorkflowGraphDetailProps {
  detailRef: Ref<HTMLDivElement>;
  selectedLoop: WorkflowViewModelLoop | null;
  activeCycle: WorkflowViewModelCycle | null;
  activePhases: WorkflowViewModelPhase[];
  activeSlice: WorkflowViewModelSlice | null;
  activeStep: WorkflowStep | null;
  activeGroupMeta: WorkflowDisplayStatusMeta;
  selectedSlice: WorkflowViewModelSlice | null;
  selectedStep: WorkflowStep | null;
  selectedSliceMeta: WorkflowDisplayStatusMeta | null;
  suspendedStepIds?: Set<string>;
  busy: boolean;
  readOnly: boolean;
  roleName: (slug: string) => string;
  setSelectedSliceKey: (key: string | null) => void;
  onOpenReview: (step: WorkflowStep) => void;
  onRetry: (step: WorkflowStep) => void;
  onOpenRoleContext?: (
    role: string, sliceKey: string | null, runId?: string | null, sliceId?: string | null,
  ) => void;
}

/** Selected loop/step detail panel for the workflow graph. */
export function WorkflowGraphDetail({
  detailRef, selectedLoop, activeCycle, activePhases, activeSlice, activeStep,
  activeGroupMeta, selectedSlice, selectedStep, selectedSliceMeta,
  suspendedStepIds, busy, readOnly, roleName, setSelectedSliceKey,
  onOpenReview, onRetry, onOpenRoleContext,
}: WorkflowGraphDetailProps) {
  const selectedBlocked = selectedSlice?.blocked_reason
    ? blockedReasonPresentation(selectedSlice.blocked_reason, selectedSlice.blocked, {
      predecessor: selectedSlice.blocked_predecessor,
      nextRetryAt: selectedSlice.next_retry_at,
    })
    : null;
  const activeBlocked = activeCycle ? cycleBlockedSummary(activeCycle) : null;
  return (
    <div ref={detailRef} className="wf-detail-anchor">
      {selectedLoop && activeCycle && (
        <div className="wf-detail card">
          <div className="wf-detail-head">
            <strong>
              <Icon name="refresh" size={12} /> {LOOP_TERM}
              {selectedLoop.kind_label ? ` · ${selectedLoop.kind_label}` : ""}
              {" · "}{loopReference(selectedLoop)}
              {" · "}{loopTitleText(selectedLoop, loopReference(selectedLoop))}
            </strong>
            <span className="wf-detail-cycle">
              第 {selectedLoop.cycles.findIndex((c) => c.cycle_key === activeCycle.cycle_key) + 1}/{selectedLoop.total_cycles} 个{CYCLE_TERM}
              {" · "}{activeCycle.title ?? activeCycle.cycle_key}
            </span>
            <span className="muted">
              本{CYCLE_TERM} {activeCycle.done_count}/{activeCycle.slice_count} {SLICE_TERM}
            </span>
            <span className="status" style={activeGroupMeta.marker ? undefined : { color: activeGroupMeta.color }}
              data-wait={activeGroupMeta.marker} title={activeGroupMeta.title ?? waitingFactTitle(activeCycle)
                ?? (activeCycle.attention ? cycleAttentionTitle(activeCycle) : undefined)
                ?? activeBlocked?.tooltip}>
              {activeGroupMeta.label}
            </span>
            {activeCycle.phase && (
              <span className="badge wf-gate">
                阶段 {cyclePhaseLabel(activeCycle.phase) || activeCycle.phase}
              </span>
            )}
            {activeCycle.pending_decision_count > 0 && (
              <span className="badge wf-gate">
                待决策 {activeCycle.pending_decision_count}
              </span>
            )}
            {activeCycle.rework_in_progress_count > 0 && (
              <span className="badge wf-rework"
                title={`该${CYCLE_TERM}有 ${activeCycle.rework_in_progress_count} 个返工中 ${SLICE_TERM}`}>
                {reworkProgressLabel(activeCycle.rework_round)}
              </span>
            )}
            {activeCycle.remediations.length > 0 && (
              <RemediationBadges items={activeCycle.remediations} />
            )}
          </div>
          {(selectedLoop.attention_cycles?.length ?? 0) > 0 && (
            <div className="wf-detail-attention">
              <div className="wf-attention-head">
                <span className="wf-attention-title">
                  关注{CYCLE_TERM} {selectedLoop.attention_cycles.length}
                </span>
              </div>
              <CycleAttentionList
                cycles={selectedLoop.attention_cycles}
                limit={3}
                selectedKey={activeCycle.cycle_key}
                onSelect={(cycle) => setSelectedSliceKey(cycle.cycle_key)}
              />
            </div>
          )}
          {activeCycle.attention && (
            <div className="muted wf-cycle-attention-detail"
              title={cycleAttentionTitle(activeCycle)}>
              {cycleAttentionDetail(activeCycle)}
            </div>
          )}
          {activeBlocked && (
            <div className="muted wf-cycle-blocked"
              data-blocked-reason={activeBlocked.primaryReason}
              title={activeBlocked.tooltip}>
              {activeBlocked.label}
            </div>
          )}
          <div className="muted">
            整体进度：{selectedLoop.done_cycles}/{selectedLoop.total_cycles} 个{CYCLE_TERM}，
            {" "}{selectedLoop.done_steps}/{selectedLoop.total_steps} 个{SLICE_TERM}
            {selectedLoop.ever_done_count > selectedLoop.done_steps
              ? ` · 历史已执行 ${selectedLoop.ever_done_count}/${selectedLoop.total_steps}`
              : ""}
          </div>
          {selectedLoop.current_cycle
            && selectedLoop.current_cycle.cycle_key !== activeCycle.cycle_key && (
            <button className="small"
              onClick={() => setSelectedSliceKey(selectedLoop.current_cycle!.cycle_key)}>
              回到当前{CYCLE_TERM}：{selectedLoop.current_cycle.title ?? selectedLoop.current_cycle.cycle_key}
            </button>
          )}

          {/* 单一循环流程：scope -> execute -> verify -> fix -> verify2 -> decide */}
          <div className="wf-loop-flow">
            {activePhases.map((phase, i) => {
              const meta = phaseDisplayMeta(phase, suspendedStepIds);
              const isCurrent = Boolean(activeSlice
                && phase.slices.some((s) => s.step_id === activeSlice.step_id));
              return (
                <Fragment key={phase.key}>
                  {i > 0 && <span className="wf-flow-arrow"><Icon name="chevron-right" size={12} /></span>}
                  <div
                    className={`wf-flow-phase ${isCurrent ? "active" : ""}`}
                    style={{ borderColor: meta.color, background: meta.bg }}
                    title={phase.slices.map((s) => s.title ?? s.step_id).join(" / ")}
                  >
                    <div className="wf-flow-phase-head">
                      <span className="wf-flow-phase-label">
                        {phase.label}
                        {phase.subagent_count > 0 && (
                          <span className="wf-subagent-mark"
                            title="该阶段允许使用运行时只读子代理（不独立验收）">
                            <Icon name="network" size={12} />
                          </span>
                        )}
                      </span>
                      <span className="wf-flow-phase-count">{phase.done}/{phase.total}</span>
                    </div>
                    <div className="wf-flow-phase-role">{roleName(phase.role_slug)}</div>
                    {phase.total > 1 && <div className="wf-flow-phase-sub">{phase.total} {SLICE_TERM}</div>}
                    {meta.marker
                      ? <span data-wait={meta.marker} title={meta.title}>{meta.label}</span>
                      : isCurrent && <span className="wf-flow-current">当前</span>}
                  </div>
                </Fragment>
              );
            })}
          </div>

          {activeSlice ? (
            <div className="muted wf-loop-current-step">
              当前步骤：{activeSlice.step_id} · {activeSlice.title ?? activeStep?.title ?? activeSlice.step_id}
              {" "}· {roleName(activeSlice.role_slug ?? activeStep?.role_slug ?? "")}
              {(activeSlice.run_id ?? activeStep?.run_id) && (
                <> · <a href={`/runs/${activeSlice.run_id ?? activeStep!.run_id}`}>查看会话</a></>
              )}
            </div>
          ) : activeCycle.current_slice ? (
            <div className="muted wf-loop-current-step">
              下一步骤：{activeCycle.current_slice.step_id} · {activeCycle.current_slice.title ?? activeCycle.current_slice.step_id}
              {" "}· {roleName(activeCycle.current_slice.role_slug ?? "")}
            </div>
          ) : null}
          {onOpenRoleContext
            && (activeSlice?.role_slug || activeStep?.role_slug || activeCycle.role_slug) && (
            <button className="small"
              onClick={() => onOpenRoleContext(
                activeSlice?.role_slug || activeStep?.role_slug || activeCycle.role_slug,
                activeCycle.cycle_key,
                activeSlice ? activeSlice.run_id : activeStep ? activeStep.run_id : activeCycle.current_slice?.run_id,
                activeSlice?.slice_id ?? activeStep?.step_id ?? activeCycle.current_slice?.slice_id,
              )}>查看角色上下文</button>
          )}
          {!readOnly && activeStep
            && isFailedSliceStatus(activeSlice?.status)
            && !remediationActive(activeSlice) && (
            <button className="small" disabled={busy}
              onClick={() => onRetry(activeStep)}>重试当前步骤</button>
          )}

          <details open className="wf-slice-steps">
            <summary>本{CYCLE_TERM}的{SLICE_TERM}（{activeCycle.done_count}/{activeCycle.slice_count}）</summary>
            <div className="wf-slice-step-list">
              {activeCycle.slices.map((slice) => {
                const meta = displayStepMeta(slice, suspendedStepIds);
                const s = slice.step;
                const title = slice.title ?? s?.title ?? slice.step_id;
                const roleSlug = slice.role_slug ?? s?.role_slug ?? "";
                const runId = slice.run_id ?? s?.run_id;
                return (
                  <div
                    key={slice.step_id}
                    className={`wf-slice-step ${slice.step_id === activeSlice?.step_id ? "active" : ""}`}
                  >
                    <i className="wf-slice-dot" style={{ background: meta.color }} />
                    <span className="mono wf-slice-step-id">{slice.step_id}</span>
                    <span className="wf-slice-step-title" title={title}>
                      {title}
                      {slice.subagent_hint && (
                        <span className="wf-subagent-mark"
                          title="该步骤允许使用运行时只读子代理（不独立验收）">
                          <Icon name="network" size={12} />
                        </span>
                      )}
                    </span>
                    <span className="muted wf-slice-step-role">{roleName(roleSlug)}</span>
                    <span data-wait={meta.marker} style={meta.marker ? undefined : { color: meta.color }}
                      title={stepStatusTitle(slice, suspendedStepIds)}>{meta.label}</span>
                    {slice.remediations.length > 0 && (
                      <RemediationBadges items={slice.remediations} />
                    )}
                    {slice.attention_kind === "lane_queued"
                      && slice.blocked_predecessor && (
                      <span className="muted wf-slice-source"
                        title={blockedPredecessorSummary(slice.blocked_predecessor)}>
                        {blockedPredecessorSummary(slice.blocked_predecessor)}
                      </span>
                    )}
                    {slice.failure_state === "retrying" && slice.next_retry_at && (
                      <span className="muted wf-slice-source">
                        下次重试：{slice.next_retry_at}
                      </span>
                    )}
                    {runId && <a href={`/runs/${runId}`}>会话</a>}
                  </div>
                );
              })}
            </div>
          </details>

          <details className="wf-slice-details">
            <summary>切换{CYCLE_TERM}（{selectedLoop.total_cycles}）</summary>
            <div className="wf-slice-list">
              {selectedLoop.cycles.map((cycle, idx) => {
                const blocked = cycleBlockedSummary(cycle);
                const cycleMeta = cycleDisplayMeta(cycle, suspendedStepIds);
                return (
                <div
                  key={`${selectedLoop.loop_item_id}::${cycle.cycle_key}`}
                  className={`wf-slice-row ${cycle.cycle_key === activeCycle.cycle_key ? "active" : ""}`}
                >
                  <button
                    type="button"
                    className="wf-slice-row-btn"
                    onClick={() => setSelectedSliceKey(cycle.cycle_key)}
                  >
                    <i className="wf-slice-dot" style={{
                      background: cycleMeta.color,
                    }} />
                    <span className="wf-slice-name" title={cycle.title ?? cycle.cycle_key}>
                      {idx + 1}. {cycle.title ?? cycle.cycle_key}
                    </span>
                    <span className="muted">{cycle.done_count}/{cycle.slice_count} {SLICE_TERM}</span>
                    <span className="muted">{cycle.phase_label}</span>
                    {cycleMeta.marker && <span data-wait={cycleMeta.marker}
                      title={cycleMeta.title}>{cycleMeta.label}</span>}
                    {cycle.phase && (
                      <span className="muted">
                        阶段 {cyclePhaseLabel(cycle.phase) || cycle.phase}
                      </span>
                    )}
                    {blocked && (
                      <span className="muted wf-cycle-blocked"
                        data-blocked-reason={blocked.primaryReason}
                        title={blocked.tooltip}>
                        {blocked.label}
                      </span>
                    )}
                    {cycle.attention && (
                      <span className="wf-cycle-attention"
                        style={{ color: cycleMeta.color }}
                        title={cycleAttentionTitle(cycle)}>
                        {cycleAttentionDetail(cycle)}
                      </span>
                    )}
                    {cycle.pending_decision_count > 0 && (
                      <span className="muted">待决策 {cycle.pending_decision_count}</span>
                    )}
                  </button>
                  {onOpenRoleContext
                    && (cycle.current_slice?.role_slug || cycle.role_slug) && (
                    <button
                      type="button"
                      className="small wf-slice-context"
                      title={`查看该${CYCLE_TERM}对应角色执行上下文`}
                      onClick={() => onOpenRoleContext(
                        cycle.current_slice?.role_slug || cycle.role_slug,
                        cycle.cycle_key,
                        (cycle.current_slice ?? cycle.active_slice)?.run_id,
                        (cycle.current_slice ?? cycle.active_slice)?.slice_id,
                      )}
                    >上下文</button>
                  )}
                </div>
                );
              })}
            </div>
          </details>

          <div className="wf-loop-phases">
            决策打回时 fix/verify2 重做，通过后进入下一{CYCLE_TERM}。
          </div>
        </div>
      )}

      {selectedStep && (
        <div className="wf-detail wf-step-detail card">
          <div className="wf-detail-head wf-step-head">
            <span className="wf-step-id mono">{selectedStep.step_id}</span>
            <strong className="wf-step-title">{selectedStep.title}</strong>
            <span className="wf-step-role">{roleName(selectedStep.role_slug)}</span>
            <span className="status" style={selectedSliceMeta?.marker ? undefined : { color: selectedSliceMeta?.color }}
              data-wait={selectedSliceMeta?.marker} title={stepStatusTitle(selectedSlice, suspendedStepIds)}>
              {selectedSliceMeta?.label}
            </span>
          </div>

          <div className="wf-step-facts">
            {selectedSlice && selectedSlice.remediations.length > 0 && (
              <div className="wf-step-fact is-wide">
                <span className="wf-step-label">自动修复</span>
                <RemediationBadges items={selectedSlice.remediations} />
              </div>
            )}
            {selectedSlice?.waiting_for_human && selectedSlice.waiting_reason && (
              <div className="wf-step-fact is-wide">
                <span className="wf-step-label">等待人工</span>
                <p>
                  {selectedSlice.waiting_reason}
                  {selectedSlice.waiting_since ? ` · 自 ${selectedSlice.waiting_since}` : ""}
                </p>
              </div>
            )}
            {selectedSlice?.pending_decision_id && (
              <div className="wf-step-fact">
                <span className="wf-step-label">待决策</span>
                <strong className="mono">{selectedSlice.pending_decision_id}</strong>
              </div>
            )}
            {selectedBlocked && (
              <div className="wf-step-fact is-wide">
                <span className="wf-step-label">阻塞原因</span>
                <p data-blocked-reason={selectedBlocked.reason}
                  title={selectedBlocked.tooltip}>
                  {selectedBlocked.label}
                  {selectedBlocked.objectId
                    ? ` · ${selectedBlocked.objectLabel}：${selectedBlocked.objectId}` : ""}
                  {selectedBlocked.detail ? ` · ${selectedBlocked.detail}` : ""}
                </p>
                {selectedSlice?.blocked_predecessor && (
                  <p className="muted">
                    {blockedPredecessorSummary(selectedSlice.blocked_predecessor)}
                  </p>
                )}
              </div>
            )}
            {(selectedStep.verifier_role ?? selectedStep.reviewer) && (
              <div className="wf-step-fact">
                <span className="wf-step-label">验证者</span>
                <strong>{selectedStep.verifier_role ?? selectedStep.reviewer}</strong>
                <small>执行与复核由不同角色完成</small>
              </div>
            )}
            {selectedStep.lease_holder && (
              <div className="wf-step-fact">
                <span className="wf-step-label">执行租约</span>
                <strong>{selectedStep.lease_holder}</strong>
                <small>
                  {selectedStep.lease_expires_at
                    ? `到期 ${formatDateTime(selectedStep.lease_expires_at)}` : ""}
                  {selectedStep.lease_expires_at && selectedStep.lease_fence ? " · " : ""}
                  {selectedStep.lease_fence ? `fence ${selectedStep.lease_fence}` : ""}
                </small>
              </div>
            )}
            {selectedStep.depends_on.length > 0 && (
              <div className="wf-step-fact">
                <span className="wf-step-label">依赖</span>
                <span className="wf-step-chips">
                  {selectedStep.depends_on.map((dep) => (
                    <span className="wf-step-chip mono" key={dep}>{dep}</span>
                  ))}
                </span>
              </div>
            )}
            {selectedStep.evidence_required
              || (selectedStep.evidence?.length ?? 0) > 0 ? (
              <div className="wf-step-fact">
                <span className="wf-step-label">已提交证据</span>
                <strong>
                  {selectedStep.evidence?.length ?? 0} 条
                  {selectedStep.evidence?.some((e) => !e.fresh) ? " · 含过期" : ""}
                </strong>
                {(selectedStep.evidence?.length ?? 0) === 0 && (
                  <small>尚未提交</small>
                )}
              </div>
            ) : null}
            {selectedStep.kind === "decision"
              && selectedStep.on_reject && selectedStep.on_reject.length > 0 && (
              <div className="wf-step-fact">
                <span className="wf-step-label">打回目标</span>
                <span className="wf-step-chips">
                  {selectedStep.on_reject.map((step) => (
                    <span className="wf-step-chip mono" key={step}>{step}</span>
                  ))}
                </span>
              </div>
            )}
            {selectedStep.feedback && (
              <div className="wf-step-fact is-wide">
                <span className="wf-step-label">最近决策 / 评审反馈</span>
                <p>{selectedStep.feedback}</p>
              </div>
            )}
            {selectedStep.failure_reason && (
              <div className="wf-step-fact is-wide is-danger">
                <span className="wf-step-label">失败归因</span>
                <p>{selectedStep.failure_reason}</p>
              </div>
            )}
          </div>

          {selectedStep.kind === "plan_slices" && (
            <p className="wf-step-note">
              {LOOP_TERM}计划步骤：由该角色盘点项目并产出{CYCLE_TERM}；服务端按 loop 模板为每个{CYCLE_TERM}生成
              {"execute -> verify -> fix -> verify2 -> decide 闭环，每行是一个"}{SLICE_TERM}{"。"}
            </p>
          )}
          {selectedStep.kind === "decision" && (
            <p className="wf-step-note">
              决策步骤（{decisionAuthorityShortLabel(resolveDecisionAuthority(selectedStep))}）：通过后解锁下一{CYCLE_TERM}；打回 fix/verify2 重做
              {typeof selectedStep.rework_count === "number"
                ? (selectedStep.max_rework != null && selectedStep.max_rework < 0
                  ? `（已重做 ${selectedStep.rework_count} 次，不限次数）`
                  : `（已重做 ${selectedStep.rework_count}/${selectedStep.max_rework ?? 0}）`)
                : ""}
            </p>
          )}
          {selectedStep.evidence_required && (
            <p className="wf-step-note">证据要求：提交时必须附可核验证据。</p>
          )}

          {selectedStep.contract && (
            <section className="wf-step-section">
              <h4>契约</h4>
              <p className="wf-step-contract">{selectedStep.contract}</p>
            </section>
          )}

          {selectedStep.instructions && (
            <details className="wf-step-section wf-step-disclosure" open>
              <summary><h4>执行说明</h4></summary>
              <div className="wf-step-prose">{selectedStep.instructions}</div>
            </details>
          )}

          {selectedStep.acceptance.length > 0 && (
            <section className="wf-step-section">
              <h4>验收</h4>
              <ul className="wf-step-acceptance">
                {selectedStep.acceptance.map((item, i) => (
                  <li key={i}>{item}</li>
                ))}
              </ul>
            </section>
          )}

          {selectedStep.summary && (
            <details className="wf-step-section wf-step-disclosure">
              <summary>
                <h4>提交摘要</h4>
                <span className="muted">{selectedStep.summary.length} 字</span>
              </summary>
              <div className="wf-step-prose">{selectedStep.summary}</div>
            </details>
          )}

          <div className="wf-actions">
            {onOpenRoleContext && (
              <button className="small"
                onClick={() => onOpenRoleContext(
                  selectedStep.role_slug,
                  selectedStep.cycle_key ?? null,
                  selectedStep.run_id ?? null,
                  selectedSlice?.slice_id ?? selectedStep.step_id)}>查看角色上下文</button>
            )}
            {selectedStep.run_id && <a href={`/runs/${selectedStep.run_id}`}>查看会话</a>}
            {!readOnly && (selectedStep.gate && selectedStep.status === "submitted"
              || selectedStep.kind === "decision"
              && (selectedStep.status === "submitted" || selectedStep.status === "running")) && (
              <button className="small primary" disabled={busy}
                onClick={() => onOpenReview(selectedStep)}>
                {selectedStep.kind === "decision" ? "查看决策材料" : "审查证据"}
              </button>
            )}
            {!readOnly && isFailedSliceStatus(selectedStep.status)
              && !remediationActive(selectedSlice) && (
              <button className="small" disabled={busy} onClick={() => onRetry(selectedStep)}>重试</button>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
