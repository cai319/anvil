import { api, type WorkflowStep } from "../../api/client";
import { Icon } from "../../components/Icon";
import { WorkflowSummary } from "../../components/WorkflowSummary";
import { WorkflowGraph } from "../WorkflowGraph";
import { formatDateTime } from "../../time";
import {
  STATUS_META, WAITING_HUMAN_META, displayStepMeta, isDynamicStep,
  pendingHumanMentions, stepWaitingHuman, stepWaitingWake, summarizeLoops,
  type LoopSummary,
} from "../../workflowGroups";
import { CYCLE_TERM, LOOP_TERM, SLICE_TERM } from "../../sliceModel";
import { childState } from "../../components/ChildTaskCard";
import { delegationBlockLabel } from "../../delegationObservability";
import { WEIGHT_META } from "../../components/WorkflowWeightDialog";
import { stepAuthority } from "./taskDetailHelpers";
import { SplitPlanPanel } from "./SplitPlanPanel";
import { WorkflowContractPanel } from "./WorkflowContractPanel";
import { ExecutionPanel } from "./ExecutionPanel";
import type { TaskDetailModel } from "./useTaskDetailData";

export function TaskWorkflowPanel({ model }: { model: TaskDetailModel }) {
  const task = model.task;
  if (!task) return null;
  const {
    id, busy, act, setBusy, setError, workflow, setWorkflow, displayWorkflow,
    isViewingHistory, workflowHistory, viewingWorkflow, setViewingWorkflow,
    workflowLoaded, workflowError, workflowMetrics, graphDiff, taskLeases,
    workflowView, loopConcurrency, timeline,
    reserveInput, setReserveInput, dossierBusy, setDossierBusy, seedTemplates,
    seedId, setSeedId, wfView, setWfView, roles, children, runs, setReviewStep,
    setShowWeight, setRuntimeFocus, selectTab, refreshWorkflow,
  } = model;

  // 历史执行也要显示挂起状态：查看旧执行时用 viewingWorkflow 的步骤。
  const displayedSteps = isViewingHistory
    ? (viewingWorkflow?.steps ?? [])
    : (workflow?.steps ?? []);
  const suspendedStepIds = new Set(
    displayedSteps
      .filter((s) => s.status === "running" && s.run_id
        && runs.some((r) => r.id === s.run_id && r.status === "suspended"))
      .map((s) => s.step_id),
  );
  // run 已 idle 但该角色仍有未回复的 @human 时，也算等待人工。
  const pendingHumans = pendingHumanMentions(timeline ?? []);
  const waitingHumanStepIds = new Set(
    displayedSteps
      .filter((s) => {
        if (s.status !== "running") return false;
        if (s.run_id && runs.some((r) => r.id === s.run_id
          && r.status === "suspended" && r.suspend_kind === "waiting_human")) {
          return true;
        }
        const askedAt = s.role_slug ? pendingHumans.get(s.role_slug) : undefined;
        return Boolean(askedAt && askedAt >= (s.started_at ?? ""));
      })
      .map((s) => s.step_id),
  );

  const isReviewable = (st: WorkflowStep) =>
    !isViewingHistory && (
      (st.gate && st.status === "submitted")
      || (st.kind === "decision"
        && (st.status === "submitted" || st.status === "running")));

  const renderStepRow = (st: WorkflowStep) => {
    const meta = stepWaitingHuman(st, waitingHumanStepIds)
      ? WAITING_HUMAN_META
      : displayStepMeta(st, suspendedStepIds);
    const tone = meta.tone;
    const label = meta.label;
    const stepChildren = children.filter((c) => c.parent_step_id === st.step_id);
    // 门禁只看委派：派遣是非阻塞软关联，不参与父 step 收口。
    const stepDelegations = stepChildren.filter((c) => c.relation_type === "delegation");
    const stepDispatches = stepChildren.filter((c) => c.relation_type === "dispatch");
    const openDelegations = stepDelegations.filter(
      (d) => d.status !== "done" && d.status !== "closed");
    const reviewPending = openDelegations.some((d) => d.status === "in_review");
    return (
      <div key={st.step_id} className="wf-step">
        <span className="wf-id mono">{st.step_id}</span>
        <div className="wf-main">
          <div className="wf-title">
            {st.title}
            {st.subagent_hint && (
              <span className="wf-subagent-mark"
                title="该步骤允许使用运行时只读子代理（不独立验收）">
                <Icon name="network" size={12} />
              </span>
            )}
            <span className="wf-role">{st.role_slug}</span>
            {(st.verifier_role ?? st.reviewer) && (
              <span className="wf-role">验证：{st.verifier_role ?? st.reviewer}</span>
            )}
            {st.gate && <span className="badge wf-gate">审核门</span>}
            {st.kind === "decision" && (
              <span className={`badge wf-gate ${stepAuthority(st) === "joint" ? "is-joint" : ""}`}>
                {stepAuthority(st) === "human" ? "人工决策"
                  : stepAuthority(st) === "joint" ? "联合决策" : "AI 决策"}
              </span>
            )}
            {st.risk_level && st.risk_level !== "normal" && (
              <span className="badge gate-stale">风险 {st.risk_level}</span>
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
            {st.status === "running" && openDelegations.length > 0 && (
              <span className="badge wf-gate"
                title={reviewPending
                  ? "委派已提交，等待本步骤角色验收"
                  : "父步骤休眠等待委派负责人完成；完成后会自动唤醒"}>
                {reviewPending ? "待验收委派" : "等待委派"} {openDelegations.length}
              </span>
            )}
            <span className={`status tone-${tone}`}>{label}</span>
          </div>
          {st.depends_on?.length > 0 && <div className="muted wf-deps">依赖：{st.depends_on.join("、")}</div>}
          {(st.blocked_by ?? []).map((b) => (
            <div key={b.task_id} className="muted wf-deps wf-blocked-delegation"
              title={b.lineage || undefined}>
              {delegationBlockLabel(b)}
            </div>
          ))}
          {st.contract && <div className="muted wf-deps">契约：{st.contract}</div>}
          {st.failure_reason && <div className="muted wf-deps">失败归因：{st.failure_reason}</div>}
          {st.lease_holder && (
            <div className="muted wf-deps">
              执行租约：{st.lease_holder}
              {st.lease_expires_at ? ` · 到期 ${formatDateTime(st.lease_expires_at)}` : ""}
            </div>
          )}
          {st.summary && <div className="muted wf-summary">{st.summary}</div>}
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
          {st.run_id && <a href={`/runs/${st.run_id}`}>会话</a>}
          {isReviewable(st) && (
            <button className="small primary" onClick={() => setReviewStep(st)}>
              {st.kind === "decision" ? "人工决策" : "审查"}
            </button>
          )}
          {!isViewingHistory && (st.status === "failed" || st.status === "rejected") && (
            <button className="small" onClick={() => act(async () => {
              const w = await api.retryWorkflowStep(workflow!.id, st.step_id);
              setWorkflow(w);
            })}>重试</button>
          )}
        </div>
      </div>
    );
  };

  const renderLoopList = (loop: LoopSummary) => {
    const meta = stepWaitingWake(loop.currentStep, suspendedStepIds)
      ? { label: "等待唤醒", tone: "gray" as const }
      : { label: STATUS_META[loop.status].label, tone: STATUS_META[loop.status].tone };
    return (
      <details key={`loop-${loop.sourceStepId}`} className="wf-loop-list"
        style={loop.depth ? { marginLeft: loop.depth * 16 } : undefined}>
        <summary className="wf-loop-summary">
          <span className="wf-loop-mark"><Icon name="refresh" size={12} /> {LOOP_TERM}</span>
          <span className={`status tone-${meta.tone}`}>{meta.label}</span>
          {loopConcurrency.get(loop.sourceStepId) && (
            <span
              className={`chip wf-loop-concurrency is-${loopConcurrency.get(loop.sourceStepId)!.concurrency}`}
              title={loopConcurrency.get(loop.sourceStepId)!.parallel
                ? "该循环内未阻塞的 cycle 可同时推进"
                : "该循环内 cycle 按依赖串行推进"}
            >
              {loopConcurrency.get(loop.sourceStepId)!.label}
            </span>
          )}
          <span className="muted">
            {loop.totalSlices} 个{CYCLE_TERM} · {loop.totalSteps} 个{SLICE_TERM}
            · 已完成 {loop.doneSlices}/{loop.totalSlices} 个{CYCLE_TERM}
          </span>
          {loop.currentGroup && (
            <span className="muted">
              当前{CYCLE_TERM} {loop.currentGroup.title} · {loop.currentPhase}（{loop.currentProgress}）
            </span>
          )}
        </summary>
        <div className="wf-slice-list">
          {loop.groups.map((g, index) => (
            <details key={g.key} className="wf-slice-item">
              <summary className="wf-slice-item-summary">
                <i className="wf-slice-dot" style={{
                  background: stepWaitingHuman(g.active, waitingHumanStepIds)
                    ? WAITING_HUMAN_META.color
                    : stepWaitingWake(g.active, suspendedStepIds)
                      ? "var(--status-gray)" : STATUS_META[g.status].color,
                }} />
                <span className="wf-slice-name" title={g.title}>{index + 1}. {g.title}</span>
                <span className="muted">{g.done}/{g.total} {SLICE_TERM} · {g.phase}</span>
              </summary>
              <div className="wf-steps">{g.steps.map(renderStepRow)}</div>
            </details>
          ))}
        </div>
      </details>
    );
  };

  return (
    <div className={`workflow-view ${wfView === "graph" ? "is-graph" : wfView === "exec" ? "is-exec" : "is-list"}`}>
      <div className="wf-template-actions">
        {displayWorkflow && (
          <button className="small" disabled={busy}
            onClick={async () => {
              setBusy(true); setError(null);
              try {
                await api.importWorkflowTemplate("workflow", displayWorkflow.id, task.title);
                window.location.href = "/templates";
              } catch (e) { setError(String(e)); setBusy(false); }
            }}>保存为模板</button>
        )}
        {displayWorkflow && (
          <>
            <button className="small" disabled={busy}
              title="主决策在澄清阶段的简报卡；此处只影响下一次执行"
              onClick={() => setShowWeight(true)}>高级：调整流程强度</button>
            <button className="small" disabled={dossierBusy}
              onClick={async () => {
                setDossierBusy(true); setError(null);
                try {
                  const blob = await api.downloadWorkflowDossier(displayWorkflow.id, "md");
                  const url = URL.createObjectURL(blob);
                  const a = document.createElement("a");
                  a.href = url;
                  a.download = `dossier-${displayWorkflow.id.slice(0, 8)}.md`;
                  a.click();
                  URL.revokeObjectURL(url);
                } catch (e) { setError(String(e)); }
                finally { setDossierBusy(false); }
              }}>{dossierBusy ? "导出中…" : "导出执行档案"}</button>
            <a className="small button-like"
              href={`/tasks/${id}/dossier?workflow_id=${displayWorkflow.id}`}>
              查看执行档案
            </a>
          </>
        )}
        <span className="wf-template-actions-divider" />
        <span className="muted">规划种子：{task.plan_seed?.name || "无"}</span>
        <select value={seedId} onChange={(e) => setSeedId(e.target.value)} disabled={!seedTemplates.length}>
          {seedTemplates.length === 0 && <option value="">暂无可用模板</option>}
          {seedTemplates.map((item) => (
            <option key={item.id} value={item.id}>{item.name} · v{item.published_version}</option>
          ))}
        </select>
        <button className="small" disabled={busy || !seedId}
          onClick={() => act(async () => {
            const item = seedTemplates.find((t) => t.id === seedId);
            if (!item?.published_version) return;
            await api.setPlanSeed(id, item.id, item.published_version);
          })}>设为种子</button>
        {task.plan_seed && (
          <button className="small" disabled={busy}
            onClick={() => act(() => api.clearPlanSeed(id))}>清除种子</button>
        )}
      </div>
      {!displayWorkflow && !workflowLoaded && !workflowError && (
        <p className="muted">正在加载工作流…</p>
      )}
      {!displayWorkflow && workflowError && (
        <div className="wf-refresh-error">
          <p className="error">工作流加载失败：{workflowError}</p>
          <button className="small" onClick={() => void refreshWorkflow()}>重试</button>
        </div>
      )}
      {!displayWorkflow && workflowLoaded && !workflowError && (
        <p className="muted">还没有工作流。多角色任务启动后，Cindy 会生成步骤状态机并在此展示。</p>
      )}
      {displayWorkflow && workflowError && (
        <div className="wf-refresh-error">
          <p className="error">工作流刷新失败：{workflowError}（当前显示上次成功加载的数据）</p>
          <button className="small" onClick={() => void refreshWorkflow()}>重试</button>
        </div>
      )}
      {displayWorkflow && (
        <>
          <WorkflowContractPanel model={model} />
          <WorkflowSummary workflow={displayWorkflow} taskStatus={task.status}
            metrics={workflowMetrics} diff={graphDiff} view={workflowView} />
          <SplitPlanPanel model={model} />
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
                  <input value={reserveInput} onChange={(e) => setReserveInput(e.target.value)}
                    placeholder="预留路径，逗号分隔：src/a.ts, src/b.ts" />
                  <button className="small" disabled={!reserveInput.trim()} onClick={() => act(async () => {
                    const paths = reserveInput.split(",").map((x) => x.trim()).filter(Boolean);
                    if (!paths.length) return;
                    await api.reserveTaskPaths(id, paths, "human");
                    setReserveInput("");
                    refreshWorkflow();
                  })}>预留</button>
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
                <span className="muted">旧执行保留，不会被新执行覆盖</span>
              </summary>
              <div className="wf-history-list">
                {workflowHistory.map((item) => (
                  <button key={item.id} type="button"
                    className={`wf-history-row is-${item.status} ${viewingWorkflow?.id === item.id ? "is-selected" : ""}`}
                    onClick={() => act(async () => {
                      setViewingWorkflow(await api.getWorkflow(item.id));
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
            <ExecutionPanel model={model} />
          ) : wfView === "graph" ? (
            <WorkflowGraph
              workflow={displayWorkflow}
              view={workflowView}
              roles={roles}
              suspendedStepIds={suspendedStepIds}
              busy={busy}
              readOnly={isViewingHistory}
              onOpenReview={(step) => setReviewStep(step)}
              onRetry={(step) => act(async () => {
                setWorkflow(await api.retryWorkflowStep(workflow!.id, step.step_id));
              })}
              onOpenRoleContext={(role, sliceKey) => {
                setRuntimeFocus({ role, sliceKey });
                selectTab("runtime");
              }}
            />
          ) : (
            (() => {
              const loops = summarizeLoops(displayWorkflow.steps);
              const loopBySource = new Map(loops.map((l) => [l.sourceStepId, l]));
              const rendered = new Set<string>();
              const rows = displayWorkflow.steps.flatMap((st) => {
                // loop header 是聚合节点：原位渲染循环层级，不单独画成块。
                if (st.slice_kind === "loop_header") {
                  const loop = loopBySource.get(st.step_id);
                  if (loop && !rendered.has(loop.sourceStepId)) {
                    rendered.add(loop.sourceStepId);
                    return [renderLoopList(loop)];
                  }
                  return [];
                }
                if (isDynamicStep(st)) return [];
                const row = renderStepRow(st);
                const loop = loopBySource.get(st.step_id);
                if (loop && !rendered.has(loop.sourceStepId)) {
                  rendered.add(loop.sourceStepId);
                  return [row, renderLoopList(loop)];
                }
                return [row];
              });
              for (const loop of loops) {
                if (!rendered.has(loop.sourceStepId)) rows.push(renderLoopList(loop));
              }
              return <div className="wf-steps">{rows}</div>;
            })()
          )}
        </>
      )}
    </div>
  );
}
