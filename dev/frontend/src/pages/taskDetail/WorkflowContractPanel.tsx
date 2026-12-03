import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../../api/client";
import type { WorkflowContract } from "../../api/workflows";
import { Icon } from "../../components/Icon";
import { formatDateTime } from "../../time";
import {
  bindingMapFromRows,
  bindingRowsFrom,
  workflowContractView,
  type BindingRow,
} from "../../workflowContract";
import type { TaskDetailModel } from "./useTaskDetailData";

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
  const [busy, setBusy] = useState<"bind" | "approve" | "reject" | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [rows, setRows] = useState<BindingRow[]>([]);
  const [rowErrors, setRowErrors] = useState<string[]>([]);
  const [rejectReason, setRejectReason] = useState("");

  const roleName = useCallback((slug: string) => (
    roles.find((role) => role.slug === slug)?.display_name || slug
  ), [roles]);

  const loadContract = useCallback(async (): Promise<void> => {
    if (!wid) return;
    setLoading(true);
    setLoadError(null);
    try {
      setContract(await api.getWorkflowContract(wid));
    } catch (error) {
      setLoadError(String(error));
    } finally {
      setLoading(false);
    }
  }, [wid]);

  useEffect(() => {
    setContract(null);
    setLoadError(null);
    setActionError(null);
    setRowErrors([]);
    setRejectReason("");
    if (!wid || isViewingHistory) return;
    void loadContract();
  }, [wid, isViewingHistory, loadContract]);

  useEffect(() => {
    setRows(bindingRowsFrom(contract));
  }, [contract]);

  const view = useMemo(() => workflowContractView(contract), [contract]);
  const rosterSet = useMemo(() => new Set(view.roster), [view.roster]);
  const rosterRoleOptions = view.roster;

  const applyResult = (next: WorkflowContract): void => {
    setContract(next);
    setActionError(null);
    setRowErrors([]);
    // 执行看板上的角色/状态投影也依赖服务端数据，绑定或审批后一起刷新。
    void refreshWorkflow();
  };

  const saveBindings = async (): Promise<void> => {
    const parsed = bindingMapFromRows(rows);
    setRowErrors(parsed.errors);
    if (parsed.errors.length > 0) return;
    setBusy("bind");
    setActionError(null);
    try {
      applyResult(await api.bindWorkflowRoles(wid, parsed.mapping));
    } catch (error) {
      setActionError(`保存绑定失败：${String(error)}`);
    } finally {
      setBusy(null);
    }
  };

  const approve = async (): Promise<void> => {
    setBusy("approve");
    setActionError(null);
    try {
      applyResult(await api.approveWorkflowRevision(wid));
    } catch (error) {
      setActionError(`批准失败：${String(error)}`);
    } finally {
      setBusy(null);
    }
  };

  const reject = async (): Promise<void> => {
    setBusy("reject");
    setActionError(null);
    try {
      applyResult(await api.rejectWorkflowRevision(
        wid, rejectReason.trim() || undefined));
      setRejectReason("");
    } catch (error) {
      setActionError(`驳回失败：${String(error)}`);
    } finally {
      setBusy(null);
    }
  };

  // 历史执行视图只读；契约只属于当前 revision。
  if (!displayWorkflow || isViewingHistory) return null;

  const currentRows = bindingRowsFrom(contract);
  const editorDirty = rows.length !== currentRows.length
    || rows.some((row, index) => row.meepleKey !== currentRows[index]?.meepleKey
      || row.roleSlug !== currentRows[index]?.roleSlug);

  return (
    <details
      className="wf-contract"
      data-testid="workflow-contract-panel"
      open={view.status !== "approved" || view.blockers.length > 0}
    >
      <summary>
        <span className="wf-loop-mark">
          <Icon name="file-text" size={12} /> 工作流契约
        </span>
        <span className={`status tone-${view.statusTone}`} data-testid="contract-status">
          {view.statusLabel}
        </span>
        <span className="muted">
          revision {view.revisionNo ?? "—"} · Meeple {view.mapping.length} · Roster {view.roster.length}
        </span>
        <span className="badge" title="契约层只展示 Logical Step + Role，不含 cycle/slice 实例">
          无 cycle
        </span>
        {view.blockers.length > 0 && (
          <span className="badge gate-stale" data-testid="contract-blocker-badge">
            角色建议阻塞 {view.blockers.length}
          </span>
        )}
      </summary>

      <div className="wf-contract-body">
        {loading && <p className="muted">正在加载契约…</p>}
        {loadError && (
          <p className="error" data-testid="contract-load-error">
            契约加载失败：{loadError}
            <button className="small" onClick={() => void loadContract()}>重试</button>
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
                  还没有 Meeple 绑定。下面是只读的 Logical Step + Role；如需引入
                  Meeple 插槽，可在「编辑绑定」中新增。
                </p>
              ) : (
                <div className="wf-contract-mapping" data-testid="contract-mapping">
                  {view.mapping.map((row) => (
                    <div key={row.meepleKey} className="wf-contract-mapping-row">
                      <span className="mono">{row.meepleKey}</span>
                      <span className="wf-contract-arrow">→</span>
                      <span>{roleName(row.roleSlug)}</span>
                      <span className="muted mono">{row.roleSlug}</span>
                      <span className="badge">{row.sourceLabel}</span>
                      {row.changed && <span className="badge gate-risk">未批准改动</span>}
                      {!row.inRoster && (
                        <span className="badge gate-stale" title="目标角色不在任务 Roster，批准会被拒绝">
                          不在 Roster
                        </span>
                      )}
                    </div>
                  ))}
                </div>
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
                      <span className="mono">{blocker.draftId}</span>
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
                    <div key={step.stepId} className="wf-contract-step">
                      <span className="mono">{step.stepId}</span>
                      <strong>{step.title}</strong>
                      <span className="wf-role">{roleName(step.roleSlug)}</span>
                      <span className="badge">{step.bindingSourceLabel}</span>
                      {step.loopKey && <span className="muted">loop {step.loopKey}</span>}
                      {step.logicalSteps.length > 0 && (
                        <div className="wf-contract-logical">
                          {step.logicalSteps.map((logical) => (
                            <div key={`${step.stepId}:${logical.logicalStepId}`}
                              className="wf-contract-logical-row">
                              <span className="mono">{logical.logicalStepId}</span>
                              <span>{logical.title}</span>
                              <span className="wf-role">{roleName(logical.roleSlug)}</span>
                              <span className="badge">{logical.bindingSourceLabel}</span>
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
                title="驳回后需要修改绑定并重新批准"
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

            <details className="wf-contract-editor">
              <summary>
                编辑绑定
                {editorDirty && <span className="badge gate-risk">有未保存改动</span>}
              </summary>
              <div className="wf-contract-editor-body">
                {rows.map((row, index) => {
                  const inRoster = rosterSet.has(row.roleSlug);
                  return (
                    <div key={`binding-${index}`} className="wf-contract-editor-row">
                      <input value={row.meepleKey}
                        placeholder="meeple_key"
                        onChange={(event) => {
                          const next = [...rows];
                          next[index] = { ...row, meepleKey: event.target.value };
                          setRows(next);
                        }} />
                      <span className="wf-contract-arrow">→</span>
                      <select value={row.roleSlug}
                        onChange={(event) => {
                          const next = [...rows];
                          next[index] = { ...row, roleSlug: event.target.value };
                          setRows(next);
                        }}>
                        <option value="">选择角色</option>
                        {rosterRoleOptions.map((slug) => (
                          <option key={slug} value={slug}>{roleName(slug)}</option>
                        ))}
                      </select>
                      {row.roleSlug && !inRoster && (
                        <span className="badge gate-stale">不在 Roster</span>
                      )}
                    </div>
                  );
                })}
                <div className="wf-contract-editor-actions">
                  <button className="small" disabled={busy !== null}
                    onClick={() => setRows([...rows, { meepleKey: "meeple_", roleSlug: "" }])}>
                    添加绑定
                  </button>
                  <button className="small primary" disabled={busy !== null || rows.length === 0}
                    onClick={() => void saveBindings()}>
                    {busy === "bind" ? "保存中…" : "保存绑定"}
                  </button>
                  <span className="muted">
                    保存绑定会把该 revision 退回待批准；批准后执行才读取新映射。
                  </span>
                </div>
                {rosterRoleOptions.length === 0 && (
                  <p className="muted">Roster 为空，无法保存绑定；先解决角色建议。</p>
                )}
                {rowErrors.length > 0 && (
                  <ul className="split-plan-errors" data-testid="contract-binding-errors">
                    {rowErrors.map((error, index) => (
                      <li key={`${error}:${index}`}>{error}</li>
                    ))}
                  </ul>
                )}
              </div>
            </details>
          </>
        )}
      </div>
    </details>
  );
}
