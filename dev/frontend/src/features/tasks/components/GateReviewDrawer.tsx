import type { Workflow } from "../../../app/api";
import { taskDeliverablesHref } from "../../../shared/domain/taskTab";
import { Icon } from "../../../shared/ui/Icon";
import { useModalA11y } from "../../../shared/ui/useModalA11y";
import {
  decisionAuthorityLabel,
  decisionLabel,
} from "../../../shared/domain/decisions";
import { useGateReviewPacket } from "../hooks/useGateReviewPacket";
import {
  GateAcceptanceSection,
  GateArtifactSection,
  GateDecisionHistorySection,
  GateEvidenceSection,
  GatePlanReviewSection,
  GateRisksSection,
  GateUpstreamSection,
} from "./gateReview/GateReviewPacketSections";

/**
 * Human review drawer for a gate or a decision packet.
 *
 * Data loading, validation and mutation outcomes live in
 * `useGateReviewPacket` and shared domain rules; this component only renders
 * the packet and collects human input.
 */
export function GateReviewDrawer({
  wid,
  sid,
  taskId,
  onClose,
  onDone,
}: {
  wid: string;
  sid: string;
  /** 已知任务时在抽屉内提供交付件深链；缺省则不渲染。 */
  taskId?: string | null;
  onClose: () => void;
  onDone: (workflow: Workflow) => void;
}) {
  const dialogRef = useModalA11y<HTMLDivElement>(true, onClose);
  const model = useGateReviewPacket({ wid, sid, taskId, onClose, onDone });
  const { data, step, packet, decisions, error, loadError } = model;

  return (
    <div className="modal-overlay gate-drawer-overlay"
      onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div ref={dialogRef} className="modal gate-drawer modal-flex" role="dialog"
        aria-modal="true" aria-label={`审查 ${sid}`} tabIndex={-1}>
        <div className="modal-head">
          <div className="gate-drawer-title">
            <span className="page-kicker">REVIEW PACKET</span>
            <h2>{model.isDecision ? model.decisionTitle : "步骤审核"} · {step?.title || sid}</h2>
            <span className="muted mono">{sid}</span>
          </div>
          <button className="modal-close" onClick={onClose} aria-label="关闭">
            <Icon name="x" size={14} />
          </button>
        </div>

        {error && <p className="error gate-drawer-error">{error}</p>}
        {loadError && (
          <div className="error gate-drawer-error">
            <p>{loadError}</p>
            <button className="small" onClick={model.retryLoad}>重试</button>
          </div>
        )}
        {model.loading && <p className="muted">正在读取审查材料…</p>}

        {data && !packet && (
          <div className="gate-drawer-empty">
            <p className="muted">该步骤还没有待审 packet。只有已提交的审核门或运行中的决策步骤可以审查。</p>
            <div className="modal-actions">
              <button onClick={onClose}>关闭</button>
            </div>
          </div>
        )}

        {packet && step && (
          <>
            <div className="gate-drawer-scroll">
              <div className="gate-question">
                <div className="gate-badges">
                  <span className={`gate-authority is-${model.authority}`}>
                    {decisionAuthorityLabel(model.authority)}
                  </span>
                  <span className="badge">第 {packet.revision} 版</span>
                  <span className={`badge ${packet.status === "pending_human" ? "badge-in_review" : packet.status === "pending_ai" ? "badge-in_progress" : "badge-todo"}`}>
                    {packet.status === "pending_human" ? "等待人工" : packet.status === "pending_ai" ? "等待 AI" : "已决策"}
                  </span>
                  {model.stale && (
                    <span className="badge gate-stale" title="TTL 只约束本步骤自己的证据；上游证据不计入">
                      本步骤证据过期
                    </span>
                  )}
                  {taskId && (
                    <a className="small" href={taskDeliverablesHref(taskId)}>查看交付件</a>
                  )}
                </div>
                <h3>{packet.question}</h3>
                {model.acceptanceCopy && (
                  <p className="gate-acceptance-notice" role="note">
                    {model.acceptanceCopy}
                  </p>
                )}
                {packet.recommendation?.decision && (
                  <p className="gate-recommendation">
                    AI 建议：{decisionLabel(packet.recommendation.decision)}
                    {packet.recommendation.feedback ? ` · ${packet.recommendation.feedback}` : ""}
                    {packet.recommendation.escalated ? " · 已升级" : ""}
                  </p>
                )}
              </div>

              {model.artifact && <GateArtifactSection bundle={model.artifact} />}
              <GateEvidenceSection
                evidence={packet.evidence}
                evidenceRequired={step.evidence_required}
              />
              <GateAcceptanceSection
                acceptance={packet.acceptance}
                isDecision={model.isDecision}
                manualVerdicts={model.manualVerdicts}
                onVerdictChange={model.updateManualVerdict}
              />
              {model.planReview && <GatePlanReviewSection planReview={model.planReview} />}
              <GateUpstreamSection upstream={packet.upstream} />
              <GateRisksSection risks={packet.risks} />
              <GateDecisionHistorySection
                decisions={decisions}
                decisionLabel={decisionLabel}
              />
            </div>

            <div className="gate-drawer-actions">
              <label className="gate-field">
                <span>
                  决策说明
                  {model.isDecision && model.authority === "ai"
                    ? "（打回或人工覆盖 AI 时必填）" : "（打回时必填）"}
                </span>
                <textarea rows={3} value={model.feedback}
                  placeholder={model.isDecision ? "写明批准依据；打回时列出必须修改的问题" : "写明通过依据；打回时列出修改要求"}
                  onChange={(e) => model.setFeedback(e.target.value)} />
              </label>

              {model.isDecision && model.authority === "ai" && (
                <label className="gate-field">
                  <span>覆盖理由（人工覆盖 AI 决策时必填）</span>
                  <input value={model.overrideReason}
                    onChange={(e) => model.setOverrideReason(e.target.value)}
                    placeholder="为什么人类判断与 AI 不同" />
                </label>
              )}

              {model.stale && (
                <>
                  <label className="gate-check-line">
                    <input type="checkbox" checked={model.acknowledgeStale}
                      onChange={(e) => model.setAcknowledgeStale(e.target.checked)} />
                    我已确认本步骤证据过期，仍按当前材料决策
                  </label>
                  <p className="muted">
                    推荐先补齐本步骤的新鲜证据（decide/escalate --evidence-file）或勾选确认接受；刷新证据只重建证据包，不能复活上游的旧证据。
                  </p>
                </>
              )}

              {model.reworkChoices.length > 0 && (
                <details className="gate-rework">
                  <summary>打回返工范围 · {model.reworkTargets.length} 步</summary>
                  <div className="gate-rework-list">
                    {model.reworkChoices.map((target) => (
                      <label key={target} className="gate-check-line">
                        <input type="checkbox"
                          checked={model.reworkTargets.includes(target)}
                          disabled={model.isDecision ? false : target === step.step_id}
                          onChange={(e) => model.setReworkTargets((prev) =>
                            e.target.checked
                              ? [...new Set([...prev, target])]
                              : prev.filter((x) => x !== target))} />
                        <span className="mono">{target}</span>
                        {target === step.step_id ? "（当前审核步骤，总是重做）" : ""}
                      </label>
                    ))}
                  </div>
                </details>
              )}

              <div className="gate-actions-row">
                <button className="small" disabled={model.busy}
                  onClick={() => { void model.refreshPacket(); }}>
                  {model.refreshBusy ? "刷新中…" : "刷新证据"}
                </button>
                <span className="gate-actions-spacer" />
                <button className="small danger" disabled={model.busy}
                  onClick={() => { void model.submit(false); }}>
                  打回重做
                </button>
                <button className="primary" disabled={model.busy}
                  onClick={() => { void model.submit(true); }}>
                  {model.submitBusy
                    ? "提交中…"
                    : model.isDecision ? model.decisionApproveLabel : "通过并放行"}
                </button>
              </div>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
