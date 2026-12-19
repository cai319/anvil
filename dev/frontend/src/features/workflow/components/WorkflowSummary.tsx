import { memo } from "react";
import type {
  Workflow, WorkflowGraphResponse, WorkflowMetrics,
} from "../../../app/api";
import type { TaskStatus, WorkflowStepStatus } from "../../../generated/statusVocabulary";
import {
  STATUS_META,
  blockedSummaryOfSlices,
  loopConcurrencyEntries,
  missingCriteriaSlices,
  sliceCriteriaRows,
  WAITING_HUMAN_META,
  waitingFactTitle,
  type WorkflowViewModel,
} from "../model/workflowViewModel";
import { CYCLE_TERM, LOOP_TERM, SLICE_TERM } from "../model/sliceModel";
import { CycleAttentionList } from "./CycleAttentionList";
import { RemediationBadges } from "./RemediationStatus";
import { workflowStatusLabel } from "../../../shared/domain/statusPresentation";
import { formatDuration } from "../../../shared/ui/time";
import { Icon } from "../../../shared/ui/Icon";
import { WEIGHT_META } from "./WorkflowWeightDialog";
import { delegationMetricItems } from "../../tasks/model/delegationObservability";

function WorkflowSummaryImpl({ workflow, taskStatus, metrics, diff, viewModel }: {
  workflow: Workflow;
  taskStatus: TaskStatus;
  metrics: WorkflowMetrics | null;
  diff: WorkflowGraphResponse | null;
  viewModel: WorkflowViewModel;
}) {
  // 进度与状态计数只消费唯一 WorkflowViewModel；loop header 已排除。
  const total = viewModel.total_count;
  const done = viewModel.done_count;
  const everDone = viewModel.ever_done_count;
  // Monotonic progress bar: historical ever-done never regresses on rework.
  const percent = total ? Math.round((everDone / total) * 100) : 0;
  const stateLabel = workflowStatusLabel(workflow.status, taskStatus);
  const loopConcurrency = loopConcurrencyEntries(viewModel);
  const parallelLoops = loopConcurrency.filter((entry) => entry.parallel);
  const counts = (Object.keys(STATUS_META) as WorkflowStepStatus[])
    .map((status) => ({
      status,
      count: viewModel.status_counts[status] ?? 0,
    }))
    .filter(({ status, count }) => count > 0 && status !== "approved");
  const feedbackRules = workflow.definition?.feedback_rules ?? [];
  const verification = workflow.definition?.verification ?? [];
  // T16：slice 细化准则与 cycle 要求一起在看板展示；缺失仅提醒、不阻断。
  const criteriaRows = sliceCriteriaRows(viewModel);
  const missingCriteria = missingCriteriaSlices(viewModel);
  const blockedSummary = blockedSummaryOfSlices(viewModel.slices);

  return (
    <div className={`wf-summary is-${workflow.status}`}>
      <div className="wf-summary-main">
        <span className="wf-summary-state">{stateLabel}</span>
        {workflow.pending_revision && (
          <span className="chip" title={workflow.pending_revision.impact?.summary || "待审批的增量修订"}>
            待审修订
          </span>
        )}
        {workflow.weight && (
          <span className={`wf-weight is-${workflow.weight}`}
            title={workflow.weight_reason || WEIGHT_META[workflow.weight].hint}>
            {WEIGHT_META[workflow.weight].label}
            <small>{workflow.weight_source === "human" ? "人工" : ""}</small>
          </span>
        )}
        {loopConcurrency.length > 0 && (
          <span className="chip wf-summary-loops"
            title="并发按活跃/就绪迭代与 Lane/依赖事实派生，不采用遗留 concurrency 字段">
            {LOOP_TERM} {loopConcurrency.length}
            {parallelLoops.length > 0 && ` · 并行 ${parallelLoops.length}`}
          </span>
        )}
        {missingCriteria.length > 0 && (
          <span className="chip wf-summary-criteria-missing"
            title="这些 slice 尚未用 anvil-slice-criteria 记录细化准则；仅提醒，不阻断提交">
            准则缺失 {missingCriteria.length}
          </span>
        )}
        {viewModel.pending_decision_count > 0 && (
          <span className="chip wf-summary-decisions"
            title="当前 pending 的人工决策数量">
            待决策 {viewModel.pending_decision_count}
          </span>
        )}
        {viewModel.rework_in_progress_count > 0 && (
          <span className="chip wf-summary-rework"
            title="当前处于返工中的 Slice 数量（待重新执行）">
            返工中 {viewModel.rework_in_progress_count}
          </span>
        )}
        {viewModel.remediations.length > 0 && (
          <RemediationBadges items={viewModel.remediations}
            className="wf-summary-remediation" />
        )}
        {blockedSummary && (
          <span className="chip wf-summary-blocked"
            data-blocked-reason={blockedSummary.primaryReason}
            title={blockedSummary.tooltip}>
            阻塞 {blockedSummary.count} · {blockedSummary.label}
          </span>
        )}
        {viewModel.waiting_for_human && (
          <span className="chip wf-summary-waiting"
            title={waitingFactTitle(viewModel)}>
            {WAITING_HUMAN_META.label}
          </span>
        )}
        {(viewModel.attention_cycles?.length ?? 0) > 0 && (
          <div className="wf-summary-attention">
            <div className="wf-attention-head">
              <span className="wf-attention-title">
                关注{CYCLE_TERM} {viewModel.attention_cycles.length}
              </span>
              <span className="muted wf-attention-counts">
                失败 {viewModel.failed_cycle_count ?? 0}
                {" · "}待重试 {viewModel.retrying_cycle_count ?? 0}
                {" · "}Lane 排队 {viewModel.lane_queued_cycle_count ?? 0}
              </span>
            </div>
            <CycleAttentionList cycles={viewModel.attention_cycles} />
          </div>
        )}
        <div className="wf-summary-progress"
          title={`当前完成 ${done}/${total} · 历史已执行 ${everDone}/${total}（返工重置不回退）`}>
          <span className="wf-summary-bar"><i style={{ width: `${percent}%` }} /></span>
          <span className="wf-summary-count">
            当前完成 <strong>{done}</strong> / {total} 步 · 历史已执行 <strong>{everDone}</strong> / {total} 步
          </span>
        </div>
        <div className="wf-summary-pills">
          {counts.map(({ status, count }) => (
            <span key={status} className="wf-summary-pill" style={{ color: STATUS_META[status].color }}>
              <i style={{ background: STATUS_META[status].color }} />
              {STATUS_META[status].label} {count}
            </span>
          ))}
        </div>
      </div>
      {metrics && (
        <div className="wf-metrics">
          <span title="最大依赖深度">深度 {metrics.steps.max_depth}</span>
          <span title="workflow 创建到完成/终止">耗时 {formatDuration(metrics.duration_seconds)}</span>
          <span title="扣除纯等待人工介入的时间">
            有效 {formatDuration(metrics.active_duration_seconds
              ?? Math.max(0, metrics.duration_seconds
                - (metrics.waiting.excluded_seconds ?? 0)))}
          </span>
          <span title="人工审核门">审核门 {metrics.gates.total}（待 {metrics.gates.pending}）</span>
          <span title="决策与返工">决策 {metrics.decisions.total} · 打回 {metrics.decisions.rejected}</span>
          <span title="没有角色在推进、纯等待人工审核的时长（区间去重）">
            人工等待 {formatDuration(metrics.waiting.excluded_seconds
              ?? (metrics.waiting.human_seconds + metrics.waiting.pending_human_seconds))}
          </span>
          <span title="仅 workflow 步骤关联 run 的 Token 总量（输入 + 输出 + 缓存读取 + 缓存写入）">
            Token {(metrics.tokens.total_tokens
              ?? (metrics.tokens.input_tokens ?? 0) + (metrics.tokens.output_tokens ?? 0)
            ).toLocaleString("en-US")}
          </span>
          {metrics.steps.generated_slices > 0 && (
            <span>{SLICE_TERM} {metrics.steps.generated_slices} 个</span>
          )}
          {delegationMetricItems(metrics.delegations ?? {}).map((m) => (
            <span key={m.key} title={m.title}>{m.label} {m.value}</span>
          ))}
          {diff && (
            <details className="wf-diff">
              <summary>
                计划 vs 实际：新增 {(diff.added?.length ?? 0)} · 变更 {(diff.changed?.length ?? 0)}
              </summary>
              <div className="wf-diff-list">
                {(diff.added ?? []).length === 0 && <span className="muted">没有计划外节点。</span>}
                {(diff.added ?? []).map((n) => (
                  <span key={n.step_id} className="wf-diff-item">
                    + <span className="mono">{n.step_id}</span> {n.title}
                    {n.source_step_id ? `（由 ${n.source_step_id} 展开）` : ""}
                  </span>
                ))}
                {(diff.changed ?? []).map((c, i) => (
                  <span key={`${c.step_id}-${c.field}-${i}`} className="wf-diff-item">
                    ~ <span className="mono">{c.step_id}</span> {c.field}：
                    {String(c.planned)} → {String(c.actual)}
                  </span>
                ))}
              </div>
            </details>
          )}
        </div>
      )}
      {(feedbackRules.length > 0 || verification.length > 0) && (
        <details className="wf-summary-rules">
          <summary>
            <Icon className="wf-summary-chevron" name="chevron-right" size={12} />
            规则与验证
            <span className="muted">反馈 {feedbackRules.length} · 验证 {verification.length}</span>
          </summary>
          <div className="wf-summary-rules-body">
            {feedbackRules.length > 0 && (
              <p className="muted">反馈路径：{feedbackRules.join("；")}</p>
            )}
            {verification.length > 0 && (
              <div className="wf-matrix">
                <span className="muted">验证矩阵：</span>
                {verification.map((v, i) => (
                  <span key={i} className="wf-matrix-cell">
                    <strong>{v.cell}</strong> · {v.method}
                    {v.verifier_role ? ` · ${v.verifier_role}` : ""}
                  </span>
                ))}
              </div>
            )}
          </div>
        </details>
      )}
      {criteriaRows.length > 0 && (
        <details className="wf-summary-criteria">
          <summary>
            <Icon className="wf-summary-chevron" name="chevron-right" size={12} />
            迭代准则与 slice 细化
            <span className="muted">缺失 {missingCriteria.length}</span>
          </summary>
          <div className="wf-criteria-list">
            {criteriaRows.map((row) => (
              <div key={`${row.cycle_key}:${row.slice_step_id}`} className="wf-criteria-row">
                <div className="muted">
                  {row.cycle_title || row.cycle_key || "未分组"} · {row.slice_step_id}
                  {row.slice_title ? ` ${row.slice_title}` : ""}
                  {row.slice_role ? ` · ${row.slice_role}` : ""}
                </div>
                {row.cycle_entry.length > 0 && (
                  <div className="muted">Cycle 入口：{row.cycle_entry.join("；")}</div>
                )}
                {row.cycle_acceptance.length > 0 && (
                  <div className="muted">Cycle 验收：{row.cycle_acceptance.join("；")}</div>
                )}
                {row.criteria?.present ? (
                  <>
                    {row.criteria.entry.length > 0 && (
                      <div>入口：{row.criteria.entry.join("；")}</div>
                    )}
                    {row.criteria.acceptance.length > 0 && (
                      <div>验收：{row.criteria.acceptance.join("；")}</div>
                    )}
                  </>
                ) : (
                  <div className="muted">{row.criteria?.warning || "（无准则记录）"}</div>
                )}
              </div>
            ))}
          </div>
        </details>
      )}
    </div>
  );
}

/** Memo the summary band: metrics/viewModel are stable until workflow data changes. */
export const WorkflowSummary = memo(WorkflowSummaryImpl);
