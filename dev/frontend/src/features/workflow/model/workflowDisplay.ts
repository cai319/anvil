/**
 * Workflow display helpers: terminology, status aggregation, display metadata
 * and WaitFacts presentation shared by the workflow views.
 */
import type { WorkflowStepStatus } from "../../../generated/statusVocabulary";
import { TONE_BG, TONE_COLOR, workflowStepTone } from "../../../shared/domain/roleStatus";
import {
  SLICE_STATUS_META,
  WORKFLOW_STATUS_META,
  workflowStatusMeta,
  type DisplayMeta,
} from "../../../shared/domain/labels";
import { aggregateSliceStatus } from "../../../shared/domain/transitions";
import { text } from "../../../shared/domain/valueUtils";
import type {
  BlockedPredecessorView,
  CycleAttentionKind,
  CyclePhase,
  LoopConcurrency,
  LoopKind,
  SliceAttentionKind,
  SliceFailureState,
  WorkflowDisplayStatusMeta,
  WorkflowStatusMeta,
  WorkflowViewModelCycle,
  WorkflowViewModelLoop,
  WorkflowViewModelPhase,
  WorkflowViewModelSlice,
} from "./workflowViewModelTypes";

export { WORKFLOW_STATUS_META, workflowStatusMeta };

const LOOP_KINDS = new Set<LoopKind>([
  "delivery", "verification", "integration", "refactor",
]);

const LOOP_KIND_LABELS: Record<LoopKind, string> = {
  delivery: "交付",
  verification: "验证",
  integration: "集成",
  refactor: "重构",
};

const CYCLE_PHASES = new Set<CyclePhase>(["expand", "migrate", "contract"]);

export function loopKindOf(value: unknown): LoopKind | null {
  const kind = text(value);
  return LOOP_KINDS.has(kind as LoopKind) ? (kind as LoopKind) : null;
}

export function loopKindLabel(kind: unknown): string {
  const value = loopKindOf(kind);
  return value ? LOOP_KIND_LABELS[value] : "";
}

export function cyclePhaseOf(value: unknown): CyclePhase | null {
  const phase = text(value);
  return CYCLE_PHASES.has(phase as CyclePhase) ? (phase as CyclePhase) : null;
}

export function concurrencyLabel(value: LoopConcurrency): string {
  return value === "parallel" ? "并行" : "串行";
}

/** loop header 是聚合节点，不是 slice/步骤；展示与计数时应排除。 */
export function isLoopHeader(
  step: { slice_kind?: string | null } | null | undefined,
): boolean {
  return step?.slice_kind === "loop_header";
}

/**
 * 唯一状态聚合器：failed > rejected > running > submitted > 全部完成 > pending。
 * 委托给 `shared/domain/transitions.ts`，与后端 ``slice_state.aggregate_status``
 * 及 ``stepProgress`` 保持一致。
 */
export function aggregateWorkflowStatus(statuses: ReadonlyArray<unknown>): string {
  return aggregateSliceStatus(
    statuses.map((status) => (status == null ? null : String(status))),
  );
}

/** Execution 视图沿用既有文案与 tone，其余复用统一状态元数据。 */
const EXECUTION_STATUS_OVERRIDES: Record<string, WorkflowStatusMeta> = {
  running: { label: "进行中", tone: "yellow" },
  approved: { label: "已通过", tone: "green" },
};

export function executionStatusBadge(status: unknown): WorkflowStatusMeta {
  return EXECUTION_STATUS_OVERRIDES[text(status)] ?? workflowStatusMeta(status);
}

function withDisplayColors(meta: DisplayMeta): WorkflowDisplayStatusMeta {
  return {
    ...meta,
    color: TONE_COLOR[meta.tone],
    bg: TONE_BG[meta.tone],
  };
}

export function workflowStatusDisplayMeta(
  status: unknown,
): WorkflowDisplayStatusMeta {
  return withDisplayColors(workflowStatusMeta(status));
}

function stepDisplayMeta(status: WorkflowStepStatus): WorkflowDisplayStatusMeta {
  const tone = SLICE_STATUS_META[status]?.tone ?? workflowStepTone(status);
  const label = SLICE_STATUS_META[status]?.label ?? workflowStatusMeta(status).label;
  return { label, tone, color: TONE_COLOR[tone], bg: TONE_BG[tone] };
}

/** 工作流步骤状态的展示元数据（图谱与列表共用）。 */
export const STATUS_META: Record<WorkflowStepStatus, WorkflowDisplayStatusMeta> = {
  // 橙=处理中，黄=等人工，红=需关注，绿=完成，灰=未开始/结束
  pending: stepDisplayMeta("pending"),
  running: stepDisplayMeta("running"),
  submitted: stepDisplayMeta("submitted"),
  approved: stepDisplayMeta("approved"),
  rejected: stepDisplayMeta("rejected"),
  failed: stepDisplayMeta("failed"),
  skipped: stepDisplayMeta("skipped"),
};

export const WAITING_WAKE_META: WorkflowDisplayStatusMeta = {
  label: "等待唤醒",
  tone: "gray",
  color: TONE_COLOR.gray,
  bg: TONE_BG.gray,
};

/** 等待 human 回复的 run 用黄色，避免和“空闲等待唤醒”混为一谈。 */
export const WAITING_HUMAN_META: WorkflowDisplayStatusMeta = {
  label: "等待人工",
  tone: "yellow",
  color: TONE_COLOR.yellow,
  bg: TONE_BG.yellow,
};

/** #496: 派生返工中展示元数据（不新增持久化状态）。 */
export const REWORK_IN_PROGRESS_META: WorkflowDisplayStatusMeta = {
  label: "返工中",
  tone: "yellow",
  color: TONE_COLOR.yellow,
  bg: TONE_BG.yellow,
};

export function reworkProgressLabel(round: unknown): string {
  const value = typeof round === "number" && Number.isFinite(round)
    ? Math.trunc(round) : 0;
  return value > 0 ? `返工中 · 第 ${value} 轮` : REWORK_IN_PROGRESS_META.label;
}

export function reworkDisplayMeta(round: unknown): WorkflowDisplayStatusMeta {
  return { ...REWORK_IN_PROGRESS_META, label: reworkProgressLabel(round) };
}

function displayMetaFor(
  label: string,
  tone: WorkflowDisplayStatusMeta["tone"],
): WorkflowDisplayStatusMeta {
  return { label, tone, color: TONE_COLOR[tone], bg: TONE_BG[tone] };
}

/** #497: centralized Chinese labels for derived Cycle/Slice attention. */
export const ATTENTION_LABELS = {
  failed: "失败 · 待恢复",
  retrying: "待重试",
  lane_queued: "Lane 排队（前驱失败）",
  rework: "返工中",
  active: "进行中",
  ready: "可执行",
} as const;

export const FAILED_ATTENTION_META: WorkflowDisplayStatusMeta =
  displayMetaFor(ATTENTION_LABELS.failed, "red");
export const LANE_QUEUED_META: WorkflowDisplayStatusMeta =
  displayMetaFor(ATTENTION_LABELS.lane_queued, "red");
export const READY_SLICE_META: WorkflowDisplayStatusMeta =
  displayMetaFor(ATTENTION_LABELS.ready, "yellow");

export function retryWaitLabel(nextRetryAt: unknown): string {
  const at = text(nextRetryAt);
  return at
    ? `${ATTENTION_LABELS.retrying}（退避至 ${at}）`
    : ATTENTION_LABELS.retrying;
}

export function retryingAttentionMeta(
  nextRetryAt: unknown,
): WorkflowDisplayStatusMeta {
  return displayMetaFor(retryWaitLabel(nextRetryAt), "yellow");
}

/** #497: parseable predecessor chain rendered as the blocking source. */
export function blockedPredecessorSummary(
  predecessor: BlockedPredecessorView | null | undefined,
): string {
  if (!predecessor) return "";
  const direct = [text(predecessor.direct_cycle_key), text(predecessor.direct_slice_id)]
    .filter(Boolean).join(" / ");
  const failed = [text(predecessor.failed_cycle_key), text(predecessor.failed_slice_id)]
    .filter(Boolean).join(" / ");
  const status = predecessor.failed_retrying ? "（待重试）" : "（失败）";
  if (direct && failed && direct !== failed) {
    return `前驱：${direct} → 失败源：${failed}${status}`;
  }
  const target = failed || direct;
  return target ? `前驱：${target}${status}` : "";
}

interface CycleAttentionLike {
  attention_kind?: CycleAttentionKind | string | null;
  failed?: boolean | null;
  retrying?: boolean | null;
  lane_queued?: boolean | null;
  rework_in_progress?: boolean | null;
  status?: string | null;
}

function cycleAttentionKindOf(
  cycle: CycleAttentionLike,
): CycleAttentionKind | null {
  if (cycle.attention_kind) {
    return cycle.attention_kind as CycleAttentionKind;
  }
  if (cycle.failed || cycle.status === "failed") return "failed";
  if (cycle.retrying) return "retrying";
  if (cycle.lane_queued) return "lane_queued";
  if (cycle.rework_in_progress) return "rework";
  return null;
}

function cycleAttentionLabelOf(
  cycle: CycleAttentionLike & {
    rework_round?: number | null;
    next_retry_at?: string | null;
    status: string;
  },
): string {
  const kind = cycleAttentionKindOf(cycle);
  if (kind === "failed") return ATTENTION_LABELS.failed;
  if (kind === "retrying") return retryWaitLabel(cycle.next_retry_at);
  if (kind === "lane_queued") return ATTENTION_LABELS.lane_queued;
  if (kind === "rework") return reworkProgressLabel(cycle.rework_round);
  if (kind === "active") return workflowStatusMeta(cycle.status).label;
  return workflowStatusMeta(cycle.status).label;
}

export function cycleAttentionLabel(
  cycle: CycleAttentionLike & {
    rework_round?: number | null;
    next_retry_at?: string | null;
    status: string;
  },
): string {
  return cycleAttentionLabelOf(cycle);
}

export function cycleAttentionMeta(
  cycle: CycleAttentionLike & {
    rework_round?: number | null;
    next_retry_at?: string | null;
    status: string;
  },
): WorkflowDisplayStatusMeta {
  const kind = cycleAttentionKindOf(cycle);
  if (kind === "failed") return FAILED_ATTENTION_META;
  if (kind === "retrying") return retryingAttentionMeta(cycle.next_retry_at);
  if (kind === "lane_queued") return LANE_QUEUED_META;
  if (kind === "rework") return reworkDisplayMeta(cycle.rework_round);
  if (kind === "active") return workflowStatusDisplayMeta(cycle.status);
  return workflowStatusDisplayMeta(cycle.status);
}

function attentionStepText(cycle: {
  attention_slice?: WorkflowViewModelSlice | null;
  active_slice?: WorkflowViewModelSlice | null;
  current_slice?: WorkflowViewModelSlice | null;
}): string {
  const slice = cycle.attention_slice ?? cycle.active_slice ?? cycle.current_slice;
  if (!slice) return "";
  return slice.step_id || slice.title || "";
}

export function cycleAttentionDetail(
  cycle: CycleAttentionLike & {
    rework_round?: number | null;
    next_retry_at?: string | null;
    status: string;
    blocked_predecessors?: ReadonlyArray<BlockedPredecessorView> | null;
    attention_slice?: WorkflowViewModelSlice | null;
    active_slice?: WorkflowViewModelSlice | null;
    current_slice?: WorkflowViewModelSlice | null;
  },
): string {
  const kind = cycleAttentionKindOf(cycle);
  const label = cycleAttentionLabelOf(cycle);
  const parts = [label];
  if (kind === "lane_queued") {
    const predecessors = cycle.blocked_predecessors ?? [];
    const first = predecessors[0]
      ?? cycle.attention_slice?.blocked_predecessor
      ?? null;
    const source = blockedPredecessorSummary(first);
    if (source) parts.push(source);
    if (predecessors.length > 1) parts.push(`等 ${predecessors.length} 项`);
  } else if (kind === "failed" || kind === "retrying" || kind === "rework"
      || kind === "active") {
    const step = attentionStepText(cycle);
    if (step) parts.push(step);
    if (kind === "failed") {
      const reason = cycle.attention_slice?.failure_reason;
      if (reason) parts.push(`原因：${reason}`);
    }
  }
  return parts.join(" · ");
}

export function cycleAttentionTitle(
  cycle: CycleAttentionLike & {
    title?: string | null;
    cycle_key: string;
    rework_round?: number | null;
    next_retry_at?: string | null;
    status: string;
    blocked_predecessors?: ReadonlyArray<BlockedPredecessorView> | null;
    attention_slice?: WorkflowViewModelSlice | null;
    active_slice?: WorkflowViewModelSlice | null;
    current_slice?: WorkflowViewModelSlice | null;
  },
): string {
  const name = cycle.title || cycle.cycle_key;
  const detail = cycleAttentionDetail(cycle);
  return name && detail ? `${name} · ${detail}` : (detail || name);
}

export function loopConcurrencyTitle(loop: {
  parallel: boolean;
  ready_cycle_count?: number | null;
  running_cycle_count?: number | null;
}): string {
  const ready = Math.max(0, Number(loop.ready_cycle_count ?? 0) || 0);
  const running = Math.max(0, Number(loop.running_cycle_count ?? 0) || 0);
  if (loop.parallel) {
    return ready + running > 0
      ? `按就绪/活跃迭代与 Lane/依赖事实可并行推进（${ready} 个就绪、${running} 个活跃）`
      : "按 Lane/依赖 DAG 事实可并行推进";
  }
  return ready + running > 0
    ? `当前 ${ready} 个就绪、${running} 个活跃迭代；按依赖与同轨道前驱顺序推进`
    : "按依赖与同轨道前驱顺序推进";
}

interface DisplayStepLike {
  step_id?: string | null;
  status?: string | null;
  waiting_for_human?: boolean | null;
  waiting_reason?: string | null;
  waiting_since?: string | null;
  rework_in_progress?: boolean | null;
  rework_round?: number | null;
  ready?: boolean | null;
  blocked_reason?: string | null;
  failure_reason?: string | null;
  next_retry_at?: string | null;
  recovery_count?: number | null;
  failure_state?: SliceFailureState | null;
  attention_kind?: SliceAttentionKind | null;
}

/** 步骤/slice 是否正在等待人工：只消费 read model 的 WaitFacts 字段。 */
export function stepWaitingHuman(
  step: { waiting_for_human?: boolean | null } | null | undefined,
): boolean {
  return Boolean(step?.waiting_for_human);
}

/** 步骤/slice 已派发但 run 处于 suspended：工作流侧也应显示“等待唤醒”。 */
export function stepWaitingWake(
  step: Pick<DisplayStepLike, "step_id" | "status"> | null | undefined,
  suspendedStepIds?: Set<string>,
): boolean {
  return Boolean(
    step && suspendedStepIds && step.status === "running"
    && step.step_id && suspendedStepIds.has(step.step_id));
}

export function displayStepMeta(
  step: DisplayStepLike | null | undefined,
  suspendedStepIds?: Set<string>,
): WorkflowDisplayStatusMeta {
  if (stepWaitingHuman(step)) {
    return WAITING_HUMAN_META;
  }
  if (stepWaitingWake(step, suspendedStepIds)) {
    return WAITING_WAKE_META;
  }
  const status = step?.status ?? "pending";
  if (status === "pending" && step?.rework_in_progress) {
    return reworkDisplayMeta(step.rework_round);
  }
  if (step?.failure_state === "failed" || status === "failed") {
    return FAILED_ATTENTION_META;
  }
  const retrying = step?.failure_state === "retrying"
    || step?.attention_kind === "retrying"
    || (status === "pending" && (
      step?.blocked_reason === "retry_backoff"
      || (Boolean(step?.failure_reason)
        && ((Number(step?.recovery_count ?? 0) > 0)
          || Boolean(step?.next_retry_at)))
    ));
  if (retrying) return retryingAttentionMeta(step?.next_retry_at);
  if (step?.attention_kind === "lane_queued") return LANE_QUEUED_META;
  if (status === "pending" && step?.ready) return READY_SLICE_META;
  return workflowStatusDisplayMeta(status);
}

/** 等待事实的 title 文案：让等待原因/起始时间在悬停时可见。 */
export function waitingFactTitle(
  wait: {
    waiting_for_human?: boolean | null;
    waiting_reason?: string | null;
    waiting_since?: string | null;
    waitingForHuman?: boolean | null;
    waitingReason?: string | null;
    waitingSince?: string | null;
  } | null | undefined,
): string | undefined {
  const active = Boolean(wait?.waiting_for_human ?? wait?.waitingForHuman);
  if (!active) return undefined;
  const reason = wait?.waiting_reason ?? wait?.waitingReason ?? null;
  const since = wait?.waiting_since ?? wait?.waitingSince ?? null;
  const parts = [WAITING_HUMAN_META.label];
  if (reason) parts.push(reason);
  if (since) parts.push(`自 ${since}`);
  return parts.join(" · ");
}

export function cycleDisplayMeta(
  cycle: Pick<WorkflowViewModelCycle,
    "status" | "active_slice" | "waiting_for_human"> & {
    rework_in_progress?: boolean | null;
    rework_in_progress_count?: number | null;
    rework_round?: number | null;
    failed?: boolean | null;
    retrying?: boolean | null;
    lane_queued?: boolean | null;
    attention_kind?: CycleAttentionKind | null;
    next_retry_at?: string | null;
    ready?: boolean | null;
  },
  suspendedStepIds?: Set<string>,
): WorkflowDisplayStatusMeta {
  const active = cycle.active_slice;
  if (cycle.waiting_for_human || stepWaitingHuman(active)) return WAITING_HUMAN_META;
  if (stepWaitingWake(active, suspendedStepIds)) return WAITING_WAKE_META;
  const kind = cycleAttentionKindOf(cycle);
  if (kind === "failed" || cycle.status === "failed") {
    return FAILED_ATTENTION_META;
  }
  if (kind === "retrying" || cycle.retrying) {
    return retryingAttentionMeta(cycle.next_retry_at ?? active?.next_retry_at);
  }
  if (kind === "lane_queued" || cycle.lane_queued) return LANE_QUEUED_META;
  if (stepWaitingHuman(active)
    || (active?.status === "pending" && active?.rework_in_progress)) {
    return reworkDisplayMeta(active?.rework_round);
  }
  if (cycle.status === "pending"
    && (cycle.rework_in_progress
      || (cycle.rework_in_progress_count ?? 0) > 0
      || active?.rework_in_progress)) {
    return reworkDisplayMeta(cycle.rework_round ?? active?.rework_round);
  }
  if (cycle.status === "pending" && cycle.ready) return READY_SLICE_META;
  return workflowStatusDisplayMeta(cycle.status);
}

export function loopDisplayMeta(
  loop: Pick<WorkflowViewModelLoop,
    "status" | "current_slice" | "waiting_for_human"> & {
    rework_in_progress_count?: number | null;
    rework_round?: number | null;
    ready_cycle_count?: number | null;
    attention_cycles?: ReadonlyArray<WorkflowViewModelCycle> | null;
  },
  suspendedStepIds?: Set<string>,
): WorkflowDisplayStatusMeta {
  const current = loop.current_slice;
  if (loop.waiting_for_human || stepWaitingHuman(current)) return WAITING_HUMAN_META;
  if (stepWaitingWake(current, suspendedStepIds)) return WAITING_WAKE_META;
  const attention = (loop.attention_cycles ?? []) as WorkflowViewModelCycle[];
  const attentionKinds = new Set(attention.map((cycle) => (
    cycleAttentionKindOf(cycle)
  )));
  if (loop.status === "failed" || attentionKinds.has("failed")) {
    return FAILED_ATTENTION_META;
  }
  if (attentionKinds.has("retrying")) {
    const retrying = attention.find((cycle) => (
      cycleAttentionKindOf(cycle) === "retrying"
    ));
    return retryingAttentionMeta(retrying?.next_retry_at);
  }
  if (attentionKinds.has("lane_queued")) return LANE_QUEUED_META;
  if (current?.status === "pending" && current?.rework_in_progress) {
    return reworkDisplayMeta(current.rework_round);
  }
  if (loop.status === "pending" && (loop.rework_in_progress_count ?? 0) > 0) {
    return reworkDisplayMeta(loop.rework_round);
  }
  if (attentionKinds.has("rework")) {
    const rework = attention.find((cycle) => (
      cycleAttentionKindOf(cycle) === "rework"
    ));
    return reworkDisplayMeta(rework?.rework_round ?? loop.rework_round);
  }
  if (loop.status === "pending" && (loop.ready_cycle_count ?? 0) > 0) {
    return READY_SLICE_META;
  }
  return workflowStatusDisplayMeta(loop.status);
}

export function phaseDisplayMeta(
  phase: Pick<WorkflowViewModelPhase, "status" | "slices">,
  suspendedStepIds?: Set<string>,
): WorkflowDisplayStatusMeta {
  if (phase.status === "running"
    && phase.slices.some((slice) => slice.waiting_for_human)) {
    return WAITING_HUMAN_META;
  }
  if (phase.status === "running"
    && phase.slices.some((slice) => stepWaitingWake(slice, suspendedStepIds))) {
    return WAITING_WAKE_META;
  }
  return workflowStatusDisplayMeta(phase.status);
}

