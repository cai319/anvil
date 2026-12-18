import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../../../../app/api";
import { queries } from "../../../../app/queries";
import { isAbortError } from "../../../../shared/api/requestControl";
import type { WorkflowContract } from "../../../workflow/api/workflows";
import { Icon } from "../../../../shared/ui/Icon";
import { formatDateTime } from "../../../../shared/ui/time";
import { shouldShowContractPanel, workflowContractView } from "../../../workflow/model/workflowContract";
import { createRequestScope } from "../../../../shared/data/requestScope";
import { useMutationGuard } from "../../../../shared/data/useMutationGuard";
import { classifyActionFailure } from "../../../../shared/domain/actionOutcomes";
import type { TaskDetailModel } from "../../hooks/useTaskDetailData";

/**
 * Workflow 契约视图（#229）：Meeple→Role 绑定、binding source、审批状态、
 * Roster 与角色建议门禁。这里不展示任何 cycle/slice 实例，也不替换执行看板。
 */
export function WorkflowContractPanel({ model }: { model: TaskDetailModel }) {
  const { displayWorkflow, isViewingHistory, roles, refreshWorkflow } = model;
  const wid = displayWorkflow?.id ?? "";

  const [contract, setContract] = useState<WorkflowContract | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [busy, setBusy] = useState<"approve" | "reject" | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [rejectReason, setRejectReason] = useState("");

  const roleName = useCallback((slug: string) => (
    roles.find((role) => role.slug === slug)?.display_name || slug
  ), [roles]);

  const taskId = model.id;
  const contractScope = useRef(createRequestScope());
  const mutation = useMutationGuard();
  const loadContract = useCallback(async (
    force = false,
  ): Promise<void> => {
    if (!wid) return;
    setLoading(true);
    setLoadError(null);
    const request = contractScope.current.begin();
    try {
      const next = await queries.workflowContract(taskId, wid, {
        signal: request.signal,
        maxAgeMs: force ? -1 : undefined,
      });
      if (!request.isCurrent()) return;
      setContract(next);
    } catch (error) {
      if (!request.isCurrent() || isAbortError(error)) return;
      setLoadError(String(error));
    } finally {
      if (request.isCurrent()) setLoading(false);
    }
  }, [taskId, wid]);

  useEffect(() => {
    setContract(null);
    setLoadError(null);
    setActionError(null);
    setRejectReason("");
    if (!wid || isViewingHistory) {
      contractScope.current.cancel();
      return undefined;
    }
    void loadContract();
    return () => contractScope.current.cancel();
  }, [wid, isViewingHistory, loadContract]);

  const view = useMemo(() => workflowContractView(contract), [contract]);

  const applyResult = (next: WorkflowContract): void => {
    setContract(next);
    setActionError(null);
    // 执行看板上的角色/状态投影也依赖服务端数据，审批后一起刷新。
    void refreshWorkflow();
  };

  const act = async (
    kind: "approve" | "reject",
    fn: () => Promise<WorkflowContract>,
  ): Promise<void> => {
    if (mutation.isBusy("contract")) return;
    setBusy(kind);
    setActionError(null);
    try {
      const result = await mutation.run("contract", fn);
      if (result.status === "skipped") return;
      if (result.status === "failed") {
        const failure = classifyActionFailure(result.error);
        if (failure.severity !== "silent") {
          setActionError(`${kind === "approve" ? "批准" : "驳回"}失败：${failure.message}`);
        }
        return;
      }
      applyResult(result.value);
      if (kind === "reject") setRejectReason("");
    } finally {
      setBusy(null);
    }
  };

  const approve = (): Promise<void> => act("approve", () => api.approveWorkflowRevision(wid));
  const reject = (): Promise<void> => act("reject", () => api.rejectWorkflowRevision(
    wid, rejectReason.trim() || undefined));

  // 历史执行视图只读；契约只属于当前 revision。
  if (!displayWorkflow || isViewingHistory) return null;
  // 已批准且没有待审内容的契约会与下方图谱重复，不渲染“重影”面板。
  if (!shouldShowContractPanel(view, contract !== null, loadError !== null)) return null;

  return (
    <details
      className="wf-contract"
      data-testid="workflow-contract-panel"
      open={view.status !== "approved" || view.blockers.length > 0}
    >
      <summary>
        <span className="wf-contract-summary-main">
          <span className="wf-loop-mark">
            <Icon name="file-text" size={12} /> 工作流契约
          </span>
          <span className={`status tone-${view.statusTone}`} data-testid="contract-status">
            {view.statusLabel}
          </span>
          <span className="wf-contract-summary-meta">
            revision {view.revisionNo ?? "—"} · Meeple {view.mapping.length} · Roster {view.roster.length}
          </span>
        </span>
        <span className="wf-contract-summary-tags">
          <span className="badge" title="契约层只展示 Logical Step + Role，不含 cycle/slice 实例">
            无 cycle
          </span>
          {view.blockers.length > 0 && (
            <span className="badge gate-stale" data-testid="contract-blocker-badge">
              角色建议阻塞 {view.blockers.length}
            </span>
          )}
        </span>
      </summary>

      <div className="wf-contract-body">
        {loading && <p className="muted">正在加载契约…</p>}
        {loadError && (
          <p className="error" data-testid="contract-load-error">
            契约加载失败：{loadError}
            <button className="small" onClick={() => void loadContract(true)}>重试</button>
          </p>
        )}
        {actionError && (
          <p className="error" data-testid="contract-action-error">{actionError}</p>
        )}

        {contract && (
          <>
            <div className="wf-contract-meta">
              {view.approvedBy && (
                <span className="muted">
                  批准人：{view.approvedBy === "migration"
                    ? "迁移导入（原审批人未知）"
                    : view.approvedBy}
                  {view.approvedAt ? ` · ${formatDateTime(view.approvedAt)}` : ""}
                </span>
              )}
              {view.rejectionReason && (
                <span className="muted">驳回原因：{view.rejectionReason}</span>
              )}
              {view.bindingChanged && (
                <span className="badge gate-risk">绑定已修改，待重新批准</span>
              )}
            </div>

            <section className="wf-contract-section">
              <h4>Meeple → Role 绑定</h4>
              {view.mapping.length === 0 ? (
                <p className="muted" data-testid="contract-no-mapping">
                  还没有 Meeple 绑定。绑定由 Cindy 在规划阶段决定，这里只读展示；需要调整请回到工作流定义修改并重新提交审批。
                </p>
              ) : (
                <div className="wf-contract-mapping" data-testid="contract-mapping">
                  {view.mapping.map((row) => (
                    <div key={row.meepleKey} className="wf-contract-mapping-row">
                      <span className="wf-contract-key-cell">
                        <span className="wf-contract-key mono" title={row.meepleKey}>{row.meepleKey}</span>
                        <span className="wf-contract-arrow" aria-hidden="true">→</span>
                      </span>
                      <span className="wf-contract-role-cell">
                        <span>{roleName(row.roleSlug)}</span>
                        <span className="muted mono">{row.roleSlug}</span>
                      </span>
                      <span className="wf-contract-row-tags">
                        <span className="badge">{row.sourceLabel}</span>
                        {row.changed && <span className="badge gate-risk">未批准改动</span>}
                        {!row.inRoster && (
                          <span className="badge gate-stale" title="目标角色不在任务 Roster，批准会被拒绝">
                            不在 Roster
                          </span>
                        )}
                      </span>
                    </div>
                  ))}
                </div>
              )}
              {view.mapping.length > 0 && (
                <p className="muted">
                  绑定由 Cindy 在工作流定义中调整；重新提交 revision 后，由自然人在这里批准。
                </p>
              )}
            </section>

            <section className="wf-contract-section">
              <h4>Roster <span className="muted">{view.roster.length}</span></h4>
              {view.roster.length === 0 ? (
                <p className="muted">任务还没有 Roster；先通过角色建议补齐角色。</p>
              ) : (
                <div className="wf-contract-roster">
                  {view.roster.map((slug) => (
                    <span key={slug} className="chip" title={slug}>
                      {roleName(slug)}
                    </span>
                  ))}
                </div>
              )}
            </section>

            {view.blockers.length > 0 && (
              <section className="wf-contract-section" data-testid="contract-blockers">
                <h4>角色建议阻塞</h4>
                <ul className="wf-contract-blockers">
                  {view.blockers.map((blocker) => (
                    <li key={blocker.draftId}>
                      <span className="wf-contract-key mono" title={blocker.draftId}>{blocker.draftId}</span>
                      <span className={`status ${blocker.status === "pending" ? "tone-yellow" : "tone-gray"}`}>
                        {blocker.status === "pending" ? "待人工处理" : "待落实"}
                      </span>
                      <span className="muted">{blocker.label}</span>
                    </li>
                  ))}
                </ul>
              </section>
            )}

            <section className="wf-contract-section">
              <h4>Logical Step + Role <span className="muted">（无 cycle）</span></h4>
              {view.steps.length === 0 ? (
                <p className="muted">契约里没有步骤。</p>
              ) : (
                <div className="wf-contract-steps" data-testid="contract-steps">
                  {view.steps.map((step) => (
                    <div key={step.stepId} className="wf-contract-step-group">
                      <div className="wf-contract-step">
                        <span className="wf-contract-key mono" title={step.stepId}>{step.stepId}</span>
                        <span className="wf-contract-step-title">{step.title}</span>
                        <span className="wf-contract-role-cell">
                          <span className="wf-role">{roleName(step.roleSlug)}</span>
                        </span>
                        <span className="wf-contract-step-tags">
                          <span className="badge">{step.bindingSourceLabel}</span>
                          {step.loopKey && (
                            <span className="wf-contract-loop-tag muted" title={step.loopKey}>
                              loop {step.loopKey}
                            </span>
                          )}
                        </span>
                      </div>
                      {step.logicalSteps.length > 0 && (
                        <div className="wf-contract-logical">
                          {step.logicalSteps.map((logical) => (
                            <div key={`${step.stepId}:${logical.logicalStepId}`}
                              className="wf-contract-logical-row">
                              <span className="wf-contract-key mono" title={logical.logicalStepId}>{logical.logicalStepId}</span>
                              <span className="wf-contract-logical-title">{logical.title}</span>
                              <span className="wf-contract-role-cell">
                                <span className="wf-role">{roleName(logical.roleSlug)}</span>
                              </span>
                              <span className="wf-contract-logical-tags">
                                <span className="badge">{logical.bindingSourceLabel}</span>
                              </span>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </section>

            <section className="wf-contract-actions">
              <button className="small primary" disabled={!view.canApprove || busy !== null}
                title={view.approveBlockedReason || "批准后执行只读取该 revision"}
                onClick={() => void approve()}>
                {busy === "approve" ? "批准中…" : "批准 revision"}
              </button>
              <button className="small" disabled={!view.canReject || busy !== null}
                title="驳回后需要回到工作流定义调整并重新批准"
                onClick={() => void reject()}>
                {busy === "reject" ? "驳回中…" : "驳回 revision"}
              </button>
              <input value={rejectReason} disabled={!view.canReject || busy !== null}
                placeholder="驳回原因（可选）"
                onChange={(event) => setRejectReason(event.target.value)} />
              {view.approveBlockedReason && (
                <span className="muted" data-testid="contract-approve-lock">
                  {view.approveBlockedReason}
                </span>
              )}
            </section>
          </>
        )}
      </div>
    </details>
  );
}
