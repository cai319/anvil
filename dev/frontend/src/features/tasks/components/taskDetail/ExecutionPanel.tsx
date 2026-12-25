import { SubagentHint } from "../../../workflow/components/SubagentHint";
import { runWaitPresentation } from "../../../../shared/domain/runWait";
import { memo } from "react";
import { Icon } from "../../../../shared/ui/Icon";
import {
  EXECUTION_PHASE_META,
  WAITING_HUMAN_META,
  blockedReasonPresentation,
  cyclePhaseLabel,
  executionStatusBadge,
  cycleCardTitle,
  entrySliceLabel,
  isEntrySlice,
  reworkProgressLabel,
  shortRef,
  sliceCardTitle,
  sliceProgress,
  waitingFactTitle,
  type ExecutionCycleView,
  type ExecutionSliceView,
  type WorkflowViewModel,
} from "../../../workflow/model/workflowViewModel";
import { RemediationBadges } from "../../../workflow/components/RemediationStatus";

function IdChip({ label, value }: { label: string; value: string }) {
  return (
    <span className="exec-id mono" title={value}>
      {label}: {shortRef(value, 14)}
    </span>
  );
}

function StatusChip({ slice }: { slice: ExecutionSliceView }) {
  if (slice.runWait && slice.status === "running" && !slice.waitingForHuman) {
    const wait = runWaitPresentation(slice.runWait);
    return <span className={`status tone-${wait.tone}`} data-wait={wait.marker}
      title={wait.title}>{wait.label}</span>;
  }
  const meta = executionStatusBadge(slice.status);
  return <span className={`status tone-${meta.tone}`}>{meta.label}</span>;
}

function WaitBadge({ wait }: {
  wait: Pick<ExecutionCycleView,
    "waitingForHuman" | "waitingReason" | "waitingSince">;
}) {
  if (!wait.waitingForHuman) return null;
  return (
    <span className="status tone-yellow" title={waitingFactTitle(wait)}>
      {WAITING_HUMAN_META.label}
    </span>
  );
}

function OptionChips({ slice }: { slice: ExecutionSliceView }) {
  const { workingSet, evidence, candidate } = slice;
  if (!workingSet.available && !evidence.available && !candidate.available) {
    return null;
  }
  return (
    <div className="exec-slice-options">
      {workingSet.available && (
        <span className="badge exec-ws is-available">{workingSet.label}</span>
      )}
      {evidence.available && (
        <span className={`badge exec-evidence tone-${evidence.tone}`}>
          {evidence.label}
        </span>
      )}
      {candidate.available && (
        <span className={`badge exec-candidate tone-${candidate.tone}`}>
          {candidate.label}
        </span>
      )}
    </div>
  );
}

const SliceRow = memo(function SliceRow(
  { slice, entry }: { slice: ExecutionSliceView; entry: boolean },
) {
  const blocked = slice.blockedReason
    ? blockedReasonPresentation(slice.blockedReason, slice.blocked)
    : null;
  return (
    <li className="exec-slice" data-testid="exec-slice"
      data-slice-id={slice.sliceId}>
      <div className="exec-slice-head">
        <span className="exec-slice-name mono">{sliceCardTitle(slice)}</span>
        {entry && <span className="badge exec-entry-badge">入口 Slice</span>}
        {slice.subagentHint && <SubagentHint />}
        <StatusChip slice={slice} />
        {slice.reworkInProgress && (
          <span className="badge wf-rework"
            title={`rework_round: ${slice.reworkRound} · last_cause: ${slice.lastCause ?? "-"}`}>
            {reworkProgressLabel(slice.reworkRound)}
          </span>
        )}
        {slice.remediations.length > 0 && (
          <RemediationBadges items={slice.remediations} />
        )}
        {slice.ready && slice.status === "pending" && (
          <span className="badge exec-ready" title="readiness: ready">
            可执行
          </span>
        )}
        {blocked && slice.blockedReason && (
          <span
            className="badge exec-blocked"
            title={blocked.tooltip}
            data-blocked-reason={slice.blockedReason}
          >
            阻塞 {blocked.label}
          </span>
        )}
        <WaitBadge wait={slice} />
        {slice.pendingDecisionId && (
          <span className="badge wf-gate" title={`decision_id: ${slice.pendingDecisionId}`}>
            待决策
          </span>
        )}
        {slice.roleSlug && <span className="muted exec-role">{slice.roleSlug}</span>}
      </div>
      <div className="exec-slice-ids">
        <IdChip label="slice_id" value={slice.sliceId} />
        {slice.logicalStepId && (
          <IdChip label="logical_step_id" value={slice.logicalStepId} />
        )}
        {slice.loopItemId && <IdChip label="loop_item_id" value={slice.loopItemId} />}
        {slice.cyclePhase && (
          <span className="muted exec-slice-phase">
            阶段 {cyclePhaseLabel(slice.cyclePhase) || slice.cyclePhase}
          </span>
        )}
      </div>
      {slice.dependsOn.length > 0 && (
        <div className="muted exec-deps">
          依赖 Slice：{slice.dependsOn.map((id) => shortRef(id, 10)).join("、")}
        </div>
      )}
      {slice.cycleBlockedBy.length > 0 && (
        <div className="muted exec-deps">
          阻塞：{slice.cycleBlockedBy.join("、")}
        </div>
      )}
      <OptionChips slice={slice} />
    </li>
  );
});

const CycleCard = memo(function CycleCard(
  { cycle }: { cycle: ExecutionCycleView },
) {
  const meta = executionStatusBadge(cycle.status);
  const entryId = cycle.entrySliceId;
  return (
    <article className="exec-cycle-card" data-testid="exec-cycle-card"
      data-cycle-id={cycle.cycleId}>
      <header className="exec-cycle-head">
        <span className="exec-cycle-key mono" title={cycle.cycleId}>
          {cycleCardTitle(cycle)}
        </span>
        <IdChip label="cycle_id" value={cycle.cycleId} />
        <span className={`status tone-${meta.tone}`}>{meta.label}</span>
        {cycle.reworkInProgressCount > 0 && (
          <span className="badge wf-rework">
            {reworkProgressLabel(cycle.reworkRound)}
          </span>
        )}
        {cycle.remediations.length > 0 && (
          <RemediationBadges items={cycle.remediations} />
        )}
        <WaitBadge wait={cycle} />
        <span className="muted exec-progress">{sliceProgress(cycle)}</span>
        {cycle.phase && (
          <span className="badge exec-cycle-phase">
            阶段 {cyclePhaseLabel(cycle.phase) || cycle.phase}
          </span>
        )}
        {cycle.pendingDecisionCount > 0 && (
          <span className="badge wf-gate">
            待决策 {cycle.pendingDecisionCount}
          </span>
        )}
      </header>

      <div className="exec-cycle-badges">
        <span className="badge exec-entry-badge"
          title={entryId ? `entry_slice_id: ${entryId}` : "未声明入口 Slice"}>
          <Icon name="play" size={12} /> 入口 {entrySliceLabel(cycle)}
        </span>
        <span className={`badge exec-ws ${cycle.workingSet.available ? "is-available" : ""}`}>
          {cycle.workingSet.label}
        </span>
        <span className={`badge exec-evidence tone-${cycle.evidence.tone}`}>
          {cycle.evidence.label}
        </span>
        <span className={`badge exec-candidate tone-${cycle.candidate.tone}`}>
          {cycle.candidate.label}
        </span>
      </div>

      {/* sub-issue 卡：每个 Cycle 展示交付物与阻塞，不含任何兄弟会话内容。 */}
      <div className="exec-subissue">
        <section>
          <h5>交付物</h5>
          {cycle.subIssue.hasDeliverables ? (
            <ul>
              {cycle.subIssue.deliverables.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          ) : <p className="muted">未登记交付物</p>}
        </section>
        <section>
          <h5>阻塞</h5>
          {cycle.subIssue.hasBlockers ? (
            <div className="exec-blockers">
              {cycle.subIssue.blockers.map((item) => (
                <span key={item} className="badge gate-stale">{item}</span>
              ))}
            </div>
          ) : <p className="muted">无</p>}
        </section>
      </div>

      <ul className="exec-slice-list">
        {cycle.slices.map((slice) => (
          <SliceRow key={slice.sliceId} slice={slice}
            entry={isEntrySlice(cycle, slice)} />
        ))}
        {cycle.slices.length === 0 && (
          <li className="muted exec-slice-empty">尚未展开 Slice。</li>
        )}
      </ul>
    </article>
  );
});

function FlatSlices({ title, slices, note }: {
  title: string;
  slices: ExecutionSliceView[];
  note?: string;
}) {
  if (slices.length === 0) return null;
  return (
    <section className="exec-flat">
      <h4>{title} <span className="muted">{slices.length}</span></h4>
      {note && <p className="muted exec-note">{note}</p>}
      <ul className="exec-slice-list">
        {slices.map((slice) => (
          <SliceRow key={slice.sliceId} slice={slice}
            entry={slice.isEntrySlice} />
        ))}
      </ul>
    </section>
  );
}

/**
 * Execution 视图（#230）：canonical cycle 分组与 Slice 卡。
 *
 * 只渲染传入的唯一 WorkflowViewModel 的 execution 段；显示入口 Slice 徽标、
 * Working Set 版本、Evidence/Candidate 状态（后端未落地时占位），以及
 * 每个 Cycle 的 deliverables/blockers。绝不渲染兄弟 Slice 的原始会话。
 */
export function ExecutionPanel({
  viewModel,
  loading,
  error,
  onRefresh,
}: {
  viewModel: WorkflowViewModel;
  loading: boolean;
  error: string | null;
  onRefresh: () => void;
}) {
  const board = viewModel.execution;
  if (!viewModel.workflow_id && !board.workflowId) return null;
  const empty = board.phase === "empty";
  const loaded = Boolean(board.workflowId);
  const hasRows = board.cycles.length > 0 || board.standalone.length > 0
    || board.unmatched.length > 0;

  return (
    <div className="exec-board" data-testid="execution-board"
      data-phase={board.phase}>
      <header className="exec-board-head">
        <div className="exec-board-title">
          <span className="exec-kicker">EXECUTION</span>
          <h3>执行看板</h3>
        </div>
        <span className={`status tone-${EXECUTION_PHASE_META[board.phase].tone}`}>
          {EXECUTION_PHASE_META[board.phase].label}
        </span>
        <span className="muted exec-counts">
          {board.totalCycles} 个迭代 · {board.totalSlices} 块
        </span>
        <button className="small" disabled={loading} onClick={onRefresh}>
          {loading ? "刷新中…" : "刷新"}
        </button>
      </header>
      <p className="muted exec-note">
        使用 canonical cycle_id / slice_id；cycle_key 仅为可读标签。Working Set、Evidence 与 Candidate 由后端读模型提供，未就绪时显示占位。此处不展示兄弟 Slice 的原始会话。
      </p>

      {loading && empty && !hasRows && (
        <p className="muted">正在加载执行读模型…</p>
      )}
      {error && (
        <div className="wf-refresh-error">
          <p className="error">执行读模型加载失败：{error}</p>
          <button className="small" onClick={onRefresh}>重试</button>
        </div>
      )}

      {!error && !loading && empty && loaded && (
        <div className="exec-empty" data-testid="execution-empty">
          <Icon name="network" size={26} />
          <p>还没有执行实例。</p>
          <span className="muted">
            Cycle Split Plan 发布后，这里会按迭代展示 Slice、入口徽标与证据状态。
          </span>
        </div>
      )}

      {!error && hasRows && (
        <>
          {board.cycles.length > 0 && (
            <div className="exec-cycle-list">
              {board.cycles.map((cycle) => (
                <CycleCard key={cycle.cycleId} cycle={cycle} />
              ))}
            </div>
          )}
          <FlatSlices title="平铺 Slice（无 Cycle）" slices={board.standalone} />
          <FlatSlices title="未归组 Slice" slices={board.unmatched}
            note="这些 Slice 带有 cycle_id，但本次响应未返回对应 Cycle（分页或竞态兜底）。" />
        </>
      )}
    </div>
  );
}
