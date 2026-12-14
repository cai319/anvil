import { useEffect, useMemo, useState } from "react";
import {
  api,
  type DecisionRecord,
  type StepPacketResponse,
  type Workflow,
} from "../api/client";
import { formatDateTime } from "../time";
import { taskDeliverablesHref } from "../taskTab";
import {
  acceptanceNotice,
  decisionApproveLabel,
  decisionCardTitle,
} from "../acceptanceStep";
import { Icon } from "./Icon";
import { useModalA11y } from "./useModalA11y";

/**
 * Human review drawer for a gate or a decision packet.
 *
 * The packet is the unit of review: question, options, acceptance criteria,
 * evidence, upstream conclusions, risks, AI recommendation and decision history.
 * A reject requires a written reason; a human override of an AI decision
 * requires an explicit override reason.
 */

const AUTHORITY_LABEL: Record<string, string> = {
  ai: "AI 决策",
  human: "人工决策",
  joint: "联合决策",
};

const DECISION_LABEL: Record<string, string> = {
  approve: "通过",
  reject: "打回",
  escalate: "升级人工",
  recommend_approve: "建议通过",
  recommend_reject: "建议打回",
};

const EVIDENCE_KIND_LABEL: Record<string, string> = {
  file: "文件",
  test: "测试",
  command: "命令",
  artifact: "产物",
  url: "链接",
  note: "说明",
  summary: "摘要",
};

const VERDICT_LABEL: Record<string, string> = {
  met: "通过",
  unmet: "未通过",
  "n.a.": "不适用",
  unknown: "未判定",
};

const VERDICT_MARK: Record<string, string> = {
  met: "✓",
  unmet: "✗",
  "n.a.": "—",
  unknown: "?",
};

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
  const [data, setData] = useState<StepPacketResponse | null>(null);
  const [feedback, setFeedback] = useState("");
  const [overrideReason, setOverrideReason] = useState("");
  const [acknowledgeStale, setAcknowledgeStale] = useState(false);
  const [reworkTargets, setReworkTargets] = useState<string[]>([]);
  const [manualVerdicts, setManualVerdicts] = useState<
    Record<string, { status: string; evidence_refs: string }>
  >({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = async () => {
    setError(null);
    try {
      setData(await api.getStepPacket(wid, sid));
    } catch (e) {
      setError(String(e));
    }
  };

  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [wid, sid]);

  const step = data?.step ?? null;
  const packet = data?.packet ?? null;
  const decisions = data?.decisions ?? [];
  const authority = packet?.authority ?? step?.decision_authority ?? (step?.gate ? "human" : "ai");
  const stale = Boolean(data?.can_decide.stale_evidence);
  const isDecision = step?.kind === "decision";
  // #292: an accepts_task step is the task sign-off; say so on the card.
  const acceptanceCopy = acceptanceNotice(step);
  const manualItems = useMemo(
    () => (packet?.acceptance ?? []).filter(
      (a) => a.source === "manual" && a.id),
    [packet]);
  const planReview = packet?.plan_review && (packet.plan_review.slices?.length ?? 0) > 0
    ? packet.plan_review
    : null;
  // 设计/契约步骤的共享分支产物（branch canonical + 文件指纹）。
  const artifactSpec = packet?.artifact?.spec ?? null;
  const artifactVerification = packet?.artifact?.verification ?? null;
  const reworkChoices = useMemo(() => {
    if (!step || isDecision) return step?.on_reject ?? [];
    return [...new Set([step.step_id, ...(step.depends_on ?? [])])];
  }, [step, isDecision]);

  useEffect(() => {
    const next: Record<string, { status: string; evidence_refs: string }> = {};
    for (const item of manualItems) {
      next[item.id!] = {
        status: item.status === "unknown" ? "" : item.status,
        evidence_refs: (item.evidence_refs ?? []).join(", "),
      };
    }
    setManualVerdicts(next);
  }, [manualItems]);

  useEffect(() => {
    // Rejecting always resets the current step; decision steps default to the
    // full on_reject closure so the human can narrow it deliberately.
    if (step) {
      setReworkTargets([step.step_id, ...(isDecision ? step.on_reject ?? [] : [])]);
    }
  }, [step, isDecision]);

  const submit = async (approve: boolean) => {
    if (!step) return;
    if (!approve && !feedback.trim()) {
      setError("打回必须填写具体原因与修改要求");
      return;
    }
    if (approve && isDecision && authority === "ai" && !overrideReason.trim()) {
      setError("人工覆盖 AI 决策时必须填写覆盖理由");
      return;
    }
    if (approve && stale && !acknowledgeStale) {
      setError("本步骤证据已过期：请附新鲜证据（decide/escalate）或勾选确认接受");
      return;
    }
    if (isDecision && manualItems.some((item) => !manualVerdicts[item.id!]?.status)) {
      setError("manual 验收项必须逐项判定后才能通过（met / unmet / n.a.）");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const verdicts = isDecision
        ? manualItems
          .filter((item) => manualVerdicts[item.id!]?.status)
          .map((item) => {
            const value = manualVerdicts[item.id!];
            return {
              id: item.id!,
              status: value.status,
              evidence_refs: value.evidence_refs
                .split(",").map((ref) => ref.trim()).filter(Boolean),
            };
          })
        : undefined;
      const body = {
        approve,
        feedback: feedback.trim() || undefined,
        packet_id: packet?.id,
        rework_targets: approve ? undefined : reworkTargets,
        override_reason: overrideReason.trim() || undefined,
        acknowledge_stale: acknowledgeStale,
        verdicts,
      };
      const wf = isDecision
        ? await api.decideWorkflowStep(wid, sid, body)
        : await api.reviewWorkflowStep(
          wid, sid, approve, body.feedback,
          {
            rework_targets: body.rework_targets,
            packet_id: body.packet_id,
            override_reason: body.override_reason,
            acknowledge_stale: body.acknowledge_stale,
          });
      onDone(wf);
      onClose();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const refreshPacket = async () => {
    setBusy(true);
    setError(null);
    try {
      const out = await api.refreshStepPacket(wid, sid);
      setData((prev) => prev
        ? { ...prev, packet: out.packet, decisions: out.decisions }
        : prev);
      setAcknowledgeStale(false);
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="modal-overlay gate-drawer-overlay"
      onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div ref={dialogRef} className="modal gate-drawer modal-flex" role="dialog"
        aria-modal="true" aria-label={`审查 ${sid}`} tabIndex={-1}>
        <div className="modal-head">
          <div className="gate-drawer-title">
            <span className="page-kicker">REVIEW PACKET</span>
            <h2>{isDecision ? decisionCardTitle(step) : "步骤审核"} · {step?.title || sid}</h2>
            <span className="muted mono">{sid}</span>
          </div>
          <button className="modal-close" onClick={onClose} aria-label="关闭">
            <Icon name="x" size={14} />
          </button>
        </div>

        {error && <p className="error gate-drawer-error">{error}</p>}
        {!data && !error && <p className="muted">正在读取审查材料…</p>}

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
                  <span className={`gate-authority is-${authority}`}>
                    {AUTHORITY_LABEL[authority] || authority}
                  </span>
                  <span className="badge">第 {packet.revision} 版</span>
                  <span className={`badge ${packet.status === "pending_human" ? "badge-in_review" : packet.status === "pending_ai" ? "badge-in_progress" : "badge-todo"}`}>
                    {packet.status === "pending_human" ? "等待人工" : packet.status === "pending_ai" ? "等待 AI" : "已决策"}
                  </span>
                  {stale && (
                    <span className="badge gate-stale" title="TTL 只约束本步骤自己的证据；上游证据不计入">
                      本步骤证据过期
                    </span>
                  )}
                  {taskId && (
                    <a className="small" href={taskDeliverablesHref(taskId)}>查看交付件</a>
                  )}
                </div>
                <h3>{packet.question}</h3>
                {acceptanceCopy && (
                  <p className="gate-acceptance-notice" role="note">
                    {acceptanceCopy}
                  </p>
                )}
                {packet.recommendation?.decision && (
                  <p className="gate-recommendation">
                    AI 建议：{DECISION_LABEL[packet.recommendation.decision] || packet.recommendation.decision}
                    {packet.recommendation.feedback ? ` · ${packet.recommendation.feedback}` : ""}
                    {packet.recommendation.escalated ? " · 已升级" : ""}
                  </p>
                )}
              </div>

              {artifactSpec && (
                <section className="gate-section">
                  <h4>
                    产物落盘（共享分支 canonical）
                    <span className={`badge ${artifactVerification?.ok ? "badge-done" : "gate-stale"}`}>
                      {artifactVerification?.ok ? "指纹匹配" : "未匹配"}
                    </span>
                  </h4>
                  <div className="gate-upstream">
                    <span className="muted">分支</span>
                    <span className="mono">{artifactSpec.branch}</span>
                    <span className="muted">commit</span>
                    <span className="mono">
                      {artifactVerification?.commit || artifactSpec.commit || "—"}
                    </span>
                    {artifactVerification?.expected_commit && (
                      <>
                        <span className="muted">期望 commit</span>
                        <span className="mono">{artifactVerification.expected_commit}</span>
                      </>
                    )}
                  </div>
                  {artifactSpec.files.length > 0 && (
                    <table className="gate-plan-table">
                      <thead>
                        <tr>
                          <th>required file</th>
                          <th>期望 sha256</th>
                          <th>实际 sha256</th>
                          <th>状态</th>
                        </tr>
                      </thead>
                      <tbody>
                        {artifactSpec.files.map((file) => {
                          const checked = artifactVerification?.files?.find(
                            (f) => f.path === file.path);
                          return (
                            <tr key={file.path}>
                              <td className="mono">{file.path}</td>
                              <td className="mono muted" title={file.sha256}>
                                {file.sha256.slice(0, 12)}…
                              </td>
                              <td className="mono muted"
                                title={checked?.actual_sha256 ?? ""}>
                                {checked?.actual_sha256
                                  ? `${checked.actual_sha256.slice(0, 12)}…`
                                  : "缺失"}
                              </td>
                              <td>
                                {checked?.ok
                                  ? <span className="badge badge-done">匹配</span>
                                  : <span className="badge gate-stale">不匹配</span>}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  )}
                  {(artifactVerification?.errors?.length ?? 0) > 0 && (
                    <div className="gate-tags">
                      {artifactVerification!.errors.map((err) => (
                        <span key={err} className="badge gate-risk">{err}</span>
                      ))}
                    </div>
                  )}
                </section>
              )}

              <section className="gate-section">
                <h4>证据 <span className="muted">{packet.evidence.length}</span></h4>
                {packet.evidence.length === 0 && (
                  <p className="muted">未提交可核验证据。{step.evidence_required ? "本步骤要求证据。" : ""}</p>
                )}
                <div className="gate-evidence-list">
                  {packet.evidence.map((e) => (
                    <div key={e.id} className={`gate-evidence ${e.fresh ? "" : "is-stale"}`}>
                      <span className="gate-evidence-kind">{EVIDENCE_KIND_LABEL[e.kind] || e.kind}</span>
                      <div className="gate-evidence-main">
                        <span className="gate-evidence-ref mono" title={e.ref}>{e.ref}</span>
                        {e.label && e.label !== e.ref && <span className="muted">{e.label}</span>}
                      </div>
                      <span className={`badge ${e.fresh ? "badge-done" : "gate-stale"}`}>
                        {e.fresh ? "fresh" : "stale"}
                      </span>
                      {e.captured_at && (
                        <span className="muted gate-evidence-time">{formatDateTime(e.captured_at)}</span>
                      )}
                      {e.digest && (
                        <span className="muted mono gate-evidence-digest" title={e.digest}>
                          {e.digest.slice(0, 12)}…
                        </span>
                      )}
                    </div>
                  ))}
                </div>
              </section>

              <section className="gate-section">
                <h4>逐项验收判定</h4>
                {packet.acceptance.length === 0 && <p className="muted">未定义验收标准。</p>}
                <ul className="gate-acceptance">
                  {packet.acceptance.map((a, i) => (
                    <li key={`${a.id ?? a.criterion}-${i}`}>
                      <span className={`gate-check is-${a.status}`}>
                        {VERDICT_MARK[a.status] ?? "?"}
                      </span>
                      <span>{a.criterion}</span>
                      <span className="muted">
                        {VERDICT_LABEL[a.status] ?? a.status}
                        {a.source ? ` · ${a.source === "manual" ? "manual" : "engine"}` : ""}
                      </span>
                      {a.evidence_refs.length > 0 && (
                        <span className="muted">证据 {a.evidence_refs.join("、")}</span>
                      )}
                      {isDecision && a.source === "manual" && a.id && (
                        <span className="gate-manual-verdict">
                          <select
                            value={manualVerdicts[a.id]?.status ?? ""}
                            onChange={(e) => setManualVerdicts((prev) => ({
                              ...prev,
                              [a.id!]: {
                                status: e.target.value,
                                evidence_refs: prev[a.id!]?.evidence_refs ?? "",
                              },
                            }))}>
                            <option value="">请选择</option>
                            <option value="met">通过</option>
                            <option value="unmet">未通过</option>
                            <option value="n.a.">不适用</option>
                          </select>
                          <input
                            placeholder="证据引用（逗号分隔）"
                            value={manualVerdicts[a.id]?.evidence_refs ?? ""}
                            onChange={(e) => setManualVerdicts((prev) => ({
                              ...prev,
                              [a.id!]: {
                                status: prev[a.id!]?.status ?? "",
                                evidence_refs: e.target.value,
                              },
                            }))} />
                        </span>
                      )}
                    </li>
                  ))}
                </ul>
              </section>

              {planReview && (
                <>
                  <section className="gate-section">
                    <h4>切片表 <span className="muted">{planReview.slices.length}</span></h4>
                    <table className="gate-plan-table">
                      <thead>
                        <tr>
                          <th>切片</th><th>范围</th><th>验收</th><th>标记</th>
                        </tr>
                      </thead>
                      <tbody>
                        {planReview.slices.map((slice) => (
                          <tr key={slice.id}>
                            <td>
                              <span className="mono">{slice.id}</span>
                              <span>{slice.title}</span>
                            </td>
                            <td className="muted">
                              {slice.scope_paths.length > 0
                                ? slice.scope_paths.join("、") : "—"}
                            </td>
                            <td className="muted">{slice.acceptance.join("、") || "—"}</td>
                            <td>
                              {slice.enabling && (
                                <span className="badge gate-risk">enabling</span>
                              )}
                              {slice.enabling && (
                                <span className="muted"> → {slice.enables.join("、")}</span>
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </section>

                  <section className="gate-section">
                    <h4>Brief 覆盖矩阵 <span className="muted">{planReview.coverage.length}</span></h4>
                    {planReview.coverage.length === 0 && (
                      <p className="muted">未确认 Brief 或没有验收条目。</p>
                    )}
                    <ul className="gate-plan-coverage">
                      {planReview.coverage.map((row) => (
                        <li key={`${row.index}-${row.acceptance}`}>
                          <span className={`gate-plan-status is-${row.status}`}>
                            {row.status === "covered" ? "覆盖" : row.status === "deferred" ? "延期" : "未覆盖"}
                          </span>
                          <span>{row.acceptance}</span>
                          <span className="muted">
                            {row.status === "covered"
                              ? row.source === "workflow"
                                ? "工作流阶段出口准则"
                                : row.slices.length
                                  ? `切片 ${row.slices.join("、")}`
                                  : "已覆盖"
                              : row.status === "deferred"
                                ? `理由：${row.deferred_reason || "未填写"}`
                                : "无切片覆盖"}
                          </span>
                        </li>
                      ))}
                    </ul>
                    {planReview.non_goal_conflicts.length > 0 && (
                      <div className="gate-plan-blocking">
                        非目标冲突：
                        {planReview.non_goal_conflicts.map((conflict) => (
                          <div key={`${conflict.non_goal}-${conflict.slice_id}`}>
                            {conflict.non_goal} ↔ {conflict.slice_id}（
                            {conflict.scope_paths.join("、")}）
                          </div>
                        ))}
                      </div>
                    )}
                    {planReview.blocking.length > 0 && (
                      <div className="gate-tags">
                        {planReview.blocking.map((item) => (
                          <span key={item} className="badge gate-risk">{item}</span>
                        ))}
                      </div>
                    )}
                  </section>

                  <section className="gate-section">
                    <h4>manual 预估与 enabling</h4>
                    <p className="muted">
                      manual {planReview.manual_estimate.manual}/
                      {planReview.manual_estimate.total}
                      （{(planReview.manual_estimate.ratio * 100).toFixed(0)}%，阈值 {(planReview.manual_estimate.threshold * 100).toFixed(0)}%）
                      {planReview.manual_estimate.exceeds_threshold ? " · 超过阈值" : ""}
                    </p>
                    {planReview.enabling.length === 0 ? (
                      <p className="muted">没有 enabling 切片。</p>
                    ) : (
                      <div className="gate-tags">
                        {planReview.enabling.map((entry) => (
                          <span key={entry.slice_id} className="badge">
                            {entry.slice_id} → {entry.enables.join("、")} ·
                            {entry.checks.join("/")}
                          </span>
                        ))}
                      </div>
                    )}
                  </section>
                </>
              )}

              {packet.upstream.length > 0 && (
                <section className="gate-section">
                  <h4>上游结论</h4>
                  {packet.upstream.map((u) => (
                    <div key={u.step_id} className="gate-upstream">
                      <span className="mono">{u.step_id}</span>
                      <strong>{u.title || u.step_id}</strong>
                      <span className="muted">{u.decision}</span>
                      {u.summary && <p className="muted">{u.summary}</p>}
                    </div>
                  ))}
                </section>
              )}

              {packet.risks.length > 0 && (
                <section className="gate-section">
                  <h4>风险与升级触发</h4>
                  <div className="gate-tags">
                    {packet.risks.map((r) => <span key={r} className="badge gate-risk">{r}</span>)}
                  </div>
                </section>
              )}

              <section className="gate-section">
                <h4>决策记录 <span className="muted">{decisions.length}</span></h4>
                {decisions.length === 0 && <p className="muted">暂无历史决策。</p>}
                <div className="gate-decision-list">
                  {decisions.map((d: DecisionRecord) => (
                    <div key={d.id} className="gate-decision">
                      <span className={`badge ${d.decision === "reject" ? "badge-in_review" : "badge-done"}`}>
                        {DECISION_LABEL[d.decision] || d.decision}
                      </span>
                      <span className="muted">{d.decider_type === "human" ? "自然人" : d.decider}</span>
                      <span className="muted">{formatDateTime(d.created_at)}</span>
                      {d.feedback && <span className="gate-decision-feedback">{d.feedback}</span>}
                      {d.rework_targets.length > 0 && (
                        <span className="muted">返工：{d.rework_targets.join("、")}</span>
                      )}
                    </div>
                  ))}
                </div>
              </section>
            </div>

            <div className="gate-drawer-actions">
              <label className="gate-field">
                <span>
                  决策说明
                  {isDecision && authority === "ai" ? "（打回或人工覆盖 AI 时必填）" : "（打回时必填）"}
                </span>
                <textarea rows={3} value={feedback}
                  placeholder={isDecision ? "写明批准依据；打回时列出必须修改的问题" : "写明通过依据；打回时列出修改要求"}
                  onChange={(e) => setFeedback(e.target.value)} />
              </label>

              {isDecision && authority === "ai" && (
                <label className="gate-field">
                  <span>覆盖理由（人工覆盖 AI 决策时必填）</span>
                  <input value={overrideReason} onChange={(e) => setOverrideReason(e.target.value)}
                    placeholder="为什么人类判断与 AI 不同" />
                </label>
              )}

              {stale && (
                <>
                  <label className="gate-check-line">
                    <input type="checkbox" checked={acknowledgeStale}
                      onChange={(e) => setAcknowledgeStale(e.target.checked)} />
                    我已确认本步骤证据过期，仍按当前材料决策
                  </label>
                  <p className="muted">
                    推荐先补齐本步骤的新鲜证据（decide/escalate --evidence-file）或勾选确认接受；
                    刷新证据只重建证据包，不能复活上游的旧证据。
                  </p>
                </>
              )}

              {reworkChoices.length > 0 && (
                <details className="gate-rework">
                  <summary>打回返工范围 · {reworkTargets.length} 步</summary>
                  <div className="gate-rework-list">
                    {reworkChoices.map((target) => (
                      <label key={target} className="gate-check-line">
                        <input type="checkbox"
                          checked={reworkTargets.includes(target)}
                          disabled={isDecision ? false : target === step.step_id}
                          onChange={(e) => setReworkTargets((prev) =>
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
                <button className="small" disabled={busy} onClick={refreshPacket}>刷新证据</button>
                <span className="gate-actions-spacer" />
                <button className="small danger" disabled={busy} onClick={() => submit(false)}>
                  打回重做
                </button>
                <button className="primary" disabled={busy} onClick={() => submit(true)}>
                  {busy ? "提交中…" : isDecision ? decisionApproveLabel(step) : "通过并放行"}
                </button>
              </div>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
