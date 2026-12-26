/**
 * Workflow display helpers: terminology, status aggregation, display metadata
 * and WaitFacts presentation shared by the workflow views.
 */
import { runWaitPresentation, type RunWait } from "../../../shared/domain/runWait";
import type { WorkflowStepStatus } from "../../../generated/statusVocabulary";
import { TONE_BG, TONE_COLOR, workflowStepTone } from "../../../shared/domain/roleStatus";
import {
  SLICE_STATUS_META,
  WORKFLOW_STATUS_META,
  blockedReasonMeta,
  workflowStatusMeta,
  type DisplayMeta,
} from "../../../shared/domain/labels";
import type { BlockedReason } from "../../../shared/domain/vocabulary";
import { aggregateSliceStatus } from "../../../shared/domain/transitions";
import { isRecord, text, textOrNull, textList } from "../../../shared/domain/valueUtils";
import { CYCLE_TERM, LOOP_TERM, SLICE_TERM } from "./sliceModel";
import type {
  BlockedPredecessorView,
  CycleAttentionKind,
  CyclePhase,
  LoopConcurrency,
  LoopKind,
  RemediationCarrier,
  RemediationKind,
  RemediationRawFields,
  RemediationStatus,
  RemediationView,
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

/** #508: automatic remediation state is visually/semantically separate from rework. */
const REMEDIATION_KIND_NOUN: Record<RemediationKind, string> = {
  evidence: "证据",
  context: "上下文",
};

const REMEDIATION_KINDS: RemediationKind[] = ["evidence", "context"];

function nonNegativeInt(value: unknown): number {
  const parsed = typeof value === "number"
    ? value
    : (typeof value === "string" && value.trim() ? Number(value) : 0);
  return Number.isFinite(parsed) ? Math.max(0, Math.trunc(parsed)) : 0;
}

function remediationField(
  raw: RemediationRawFields | null | undefined,
  kind: RemediationKind,
  suffix: string,
): unknown {
  const key = `${kind}_remediation_${suffix}` as keyof RemediationRawFields;
  return raw ? raw[key] : undefined;
}

export function remediationStrategyLabel(strategy: unknown): string {
  const name = text(strategy);
  if (!name) return "";
  const suffix = name.endsWith("_backoff")
    ? "_backoff"
    : name.endsWith("_expanded")
      ? "_expanded"
      : "";
  const root = suffix ? name.slice(0, -suffix.length) : name;
  const level = suffix === "_backoff" ? "L3" : suffix === "_expanded" ? "L2" : "L1";
  const action = suffix === "_backoff"
    ? "退避自动重试"
    : suffix === "_expanded"
      ? "扩大上游范围"
      : root.startsWith("context")
        ? "上下文补齐"
        : root.startsWith("mixed")
          ? "证据与上下文补齐"
          : "目标 Slice 重试";
  return `${level} ${action}`;
}

function buildRemediationView(
  kind: RemediationKind,
  fields: {
    count: number;
    paused: boolean;
    in_progress: boolean;
    round: number;
    strategy: string | null;
    next_at: string | null;
    target_slice_ids: string[];
  },
): RemediationView | null {
  const { count, in_progress: inProgress } = fields;
  const nextAt = textOrNull(fields.next_at);
  if (!inProgress && !nextAt && count <= 0) return null;
  const strategy = textOrNull(fields.strategy);
  const targets = fields.target_slice_ids.filter(Boolean);
  const round = fields.round;
  const status: RemediationStatus = inProgress
    ? (nextAt ? "scheduled" : "in_progress")
    : (fields.paused || nextAt ? "paused" : "completed");
  const effectiveRound = Math.max(1, round || (count > 0 ? count : 1));
  const noun = REMEDIATION_KIND_NOUN[kind];
  const label = status === "in_progress"
    ? `自动补齐${noun}中（第 ${effectiveRound} 轮）`
    : status === "scheduled"
      ? "已安排自动重试"
      : status === "paused"
        ? "自动重试已暂停"
        : "自动补齐已完成";
  const parts: string[] = [];
  if (status === "scheduled" || status === "paused") {
    parts.push(`第 ${effectiveRound} 轮`);
  } else if (status === "completed") {
    parts.push(count > 0 ? `共 ${count} 轮` : "已完成");
  }
  const strategyLabel = remediationStrategyLabel(strategy);
  if (strategy && strategyLabel) {
    parts.push(`策略：${strategyLabel}（${strategy}）`);
  }
  if (nextAt) {
    parts.push(status === "paused"
      ? `原计划重试：${nextAt}`
      : `下次重试：${nextAt}`);
  }
  if (targets.length > 0) {
    parts.push(`目标 Slice：${targets.join("、")}`);
  }
  const detail = parts.join(" · ");
  return {
    kind,
    status,
    in_progress: inProgress,
    count,
    round,
    strategy,
    next_at: nextAt,
    target_slice_ids: targets,
    label,
    detail,
    title: detail ? `${label} · ${detail}` : label,
  };
}

/** #508: normalize the #506 remediation read-model fields for display. */
export function normalizeRemediations(
  raw: RemediationRawFields | null | undefined,
): RemediationView[] {
  if (!raw) return [];
  const out: RemediationView[] = [];
  for (const kind of REMEDIATION_KINDS) {
    const view = buildRemediationView(kind, {
      count: nonNegativeInt(remediationField(raw, kind, "count")),
      paused: remediationField(raw, kind, "paused") === true,
      in_progress:
        remediationField(raw, kind, "in_progress") === true,
      round: nonNegativeInt(remediationField(raw, kind, "round")),
      strategy: textOrNull(remediationField(raw, kind, "strategy")),
      next_at: textOrNull(remediationField(raw, kind, "next_at")),
      target_slice_ids: textList(
        remediationField(raw, kind, "target_slice_ids")),
    });
    if (view) out.push(view);
  }
  return out;
}

const REMEDIATION_RAW_KEYS: ReadonlyArray<keyof RemediationRawFields> = [
  "evidence_remediation_count",
  "evidence_remediation_paused",
  "evidence_remediation_in_progress",
  "evidence_remediation_round",
  "evidence_remediation_strategy",
  "evidence_remediation_next_at",
  "evidence_remediation_target_slice_ids",
  "context_remediation_count",
  "context_remediation_paused",
  "context_remediation_in_progress",
  "context_remediation_round",
  "context_remediation_strategy",
  "context_remediation_next_at",
  "context_remediation_target_slice_ids",
];

export function hasRemediationFields(raw: unknown): boolean {
  if (!isRecord(raw)) return false;
  return REMEDIATION_RAW_KEYS.some((key) => key in raw);
}

/**
 * Legacy fallback when authoritative parent totals are absent: max count/round,
 * any in-progress, earliest next retry schedule and union of target slices.
 */
export function aggregateRemediations(
  children: ReadonlyArray<Partial<RemediationCarrier> | null | undefined>,
): RemediationView[] {
  const members = children.filter((item): item is Partial<RemediationCarrier> =>
    Boolean(item));
  const out: RemediationView[] = [];
  for (const kind of REMEDIATION_KINDS) {
    const views = members
      .map((item) => (kind === "evidence"
        ? item.evidence_remediation : item.context_remediation))
      .filter((item): item is RemediationView => Boolean(item));
    if (views.length === 0) continue;
    const count = views.reduce((top, item) => Math.max(top, item.count), 0);
    const round = views.reduce((top, item) => Math.max(top, item.round), 0);
    const inProgress = views.some((item) => item.in_progress);
    const active = views.filter((item) => item.in_progress);
    const strategy = active.find((item) => item.strategy)?.strategy
      ?? views.find((item) => item.in_progress && item.strategy)?.strategy
      ?? views.find((item) => item.strategy)?.strategy
      ?? null;
    const waits = views
      .filter((item) => item.status !== "completed")
      .map((item) => item.next_at)
      .filter((item): item is string => Boolean(item))
      .sort();
    const targets: string[] = [];
    for (const item of views) {
      for (const sid of item.target_slice_ids) {
        if (sid && !targets.includes(sid)) targets.push(sid);
      }
    }
    const view = buildRemediationView(kind, {
      count,
      paused: views.some((v) => v.status === "paused"),
      in_progress: inProgress,
      round,
      strategy,
      next_at: waits[0] ?? null,
      target_slice_ids: targets,
    });
    if (view) out.push(view);
  }
  return out;
}

export function remediationCarrierOf(
  views: ReadonlyArray<RemediationView>,
): RemediationCarrier {
  return {
    evidence_remediation:
      views.find((view) => view.kind === "evidence") ?? null,
    context_remediation:
      views.find((view) => view.kind === "context") ?? null,
    remediations: [...views],
  };
}

/** #508: active auto-remediation states should not surface manual repair buttons. */
export function remediationActive(
  item: Partial<RemediationCarrier> | null | undefined,
): boolean {
  return (item?.remediations ?? []).some((view) => (
    view.status === "in_progress" || view.status === "scheduled"
  ));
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

/** #499: centralized object labels for every derived Blocked(reason). */
export const BLOCKED_REASON_OBJECT_LABELS: Record<string, string> = {
  dependency: "依赖",
  failed_dependency: "前驱",
  lane_barrier: "前驱",
  cycle_gate: "门禁",
  retry_backoff: "退避",
  awaiting_human: "对象",
  role_busy: "角色",
  runtime_busy: "角色",
  budget: "对象",
};

export interface BlockedInfoLike {
  state?: string | null;
  reason?: string | null;
  objectId?: string | null;
  object_id?: string | null;
  detail?: string | null;
  evidence?: Record<string, unknown> | null;
}

export interface BlockedReasonPresentation extends WorkflowDisplayStatusMeta {
  reason: string;
  label: string;
  meta: WorkflowDisplayStatusMeta;
  objectId: string | null;
  objectLabel: string | null;
  detail: string | null;
  tooltip: string;
}

export interface BlockedReasonPresentationOptions {
  predecessor?: BlockedPredecessorView | null;
  nextRetryAt?: string | null;
}

/** #499: single mapping from Blocked(reason) + object/detail to label/tooltip. */
export function blockedReasonPresentation(
  reason: unknown,
  blocked?: BlockedInfoLike | null,
  options?: BlockedReasonPresentationOptions | null,
): BlockedReasonPresentation | null {
  const key = text(reason);
  if (!key) return null;
  const meta = blockedReasonMeta(key as BlockedReason);
  const evidence = isRecord(blocked?.evidence) ? blocked?.evidence ?? {} : {};
  const objectId = textOrNull(blocked?.objectId)
    ?? textOrNull(blocked?.object_id)
    ?? textOrNull(evidence.role);
  const objectLabel = BLOCKED_REASON_OBJECT_LABELS[key] ?? "对象";
  const detail = textOrNull(blocked?.detail);
  const detailRetry = key === "retry_backoff" && detail
    ? /next_retry_at=(\S+)/.exec(detail)?.[1] ?? null
    : null;
  const nextRetryAt = textOrNull(options?.nextRetryAt)
    ?? textOrNull(evidence.next_retry_at)
    ?? textOrNull(detailRetry);
  const parts = [meta.label];
  if (objectId) parts.push(`${objectLabel}：${objectId}`);
  if (detail) parts.push(detail);
  const predecessorSummary = blockedPredecessorSummary(options?.predecessor);
  if (predecessorSummary) parts.push(predecessorSummary);
  if (key === "retry_backoff" && nextRetryAt
    && !parts.some((part) => part.includes(nextRetryAt))) {
    parts.push(`下次重试：${nextRetryAt}`);
  }
  const displayMeta = withDisplayColors(meta);
  return {
    ...displayMeta,
    reason: key,
    label: meta.label,
    meta: displayMeta,
    objectId,
    objectLabel: objectId ? objectLabel : null,
    detail,
    tooltip: parts.join(" · "),
  };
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
  rework_round?: number | null;
  next_retry_at?: string | null;
}

type AttentionCycle = CycleAttentionLike & { status: string };

interface CycleAttentionSpec {
  label: (cycle: AttentionCycle) => string;
  meta: (cycle: AttentionCycle) => WorkflowDisplayStatusMeta;
}

/** #497/#499: single meta table for every CycleAttentionKind (label + meta). */
const CYCLE_ATTENTION_META: Record<CycleAttentionKind, CycleAttentionSpec> = {
  failed: {
    label: () => ATTENTION_LABELS.failed,
    meta: () => FAILED_ATTENTION_META,
  },
  retrying: {
    label: (cycle) => retryWaitLabel(cycle.next_retry_at),
    meta: (cycle) => retryingAttentionMeta(cycle.next_retry_at),
  },
  lane_queued: {
    label: () => ATTENTION_LABELS.lane_queued,
    meta: () => LANE_QUEUED_META,
  },
  rework: {
    label: (cycle) => reworkProgressLabel(cycle.rework_round),
    meta: (cycle) => reworkDisplayMeta(cycle.rework_round),
  },
  active: {
    label: (cycle) => workflowStatusMeta(cycle.status).label,
    meta: (cycle) => workflowStatusDisplayMeta(cycle.status),
  },
};

function cycleAttentionKindOf(
  cycle: CycleAttentionLike,
): CycleAttentionKind | null {
  if (cycle.attention_kind && cycle.attention_kind in CYCLE_ATTENTION_META) {
    return cycle.attention_kind as CycleAttentionKind;
  }
  if (cycle.failed || cycle.status === "failed") return "failed";
  if (cycle.retrying) return "retrying";
  if (cycle.lane_queued) return "lane_queued";
  if (cycle.rework_in_progress) return "rework";
  return null;
}

interface CycleAttentionPresentation {
  kind: CycleAttentionKind | null;
  label: string;
  meta: WorkflowDisplayStatusMeta;
}

function cycleAttentionPresentationOf(
  cycle: AttentionCycle,
): CycleAttentionPresentation {
  const kind = cycleAttentionKindOf(cycle);
  if (!kind) {
    return {
      kind: null,
      label: workflowStatusMeta(cycle.status).label,
      meta: workflowStatusDisplayMeta(cycle.status),
    };
  }
  const spec = CYCLE_ATTENTION_META[kind];
  return { kind, label: spec.label(cycle), meta: spec.meta(cycle) };
}

function cycleAttentionLabelOf(cycle: AttentionCycle): string {
  return cycleAttentionPresentationOf(cycle).label;
}

export function cycleAttentionLabel(cycle: AttentionCycle): string {
  return cycleAttentionLabelOf(cycle);
}

export function cycleAttentionMeta(
  cycle: AttentionCycle,
): WorkflowDisplayStatusMeta {
  return cycleAttentionPresentationOf(cycle).meta;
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
  const { kind, label } = cycleAttentionPresentationOf(cycle);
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

const CYCLE_PHASE_LABELS: Record<CyclePhase, string> = {
  expand: "扩展",
  migrate: "迁移",
  contract: "收敛",
};

export function cyclePhaseLabel(value: unknown): string {
  const phase = cyclePhaseOf(value);
  return phase ? CYCLE_PHASE_LABELS[phase] : "";
}

export function loopTitleText(
  loop: { title?: string | null },
  fallbackId?: string | null,
): string {
  const title = text(loop.title);
  if (title) return title;
  const id = text(fallbackId);
  return id ? `${LOOP_TERM} ${id}` : LOOP_TERM;
}

export function loopProgressText(loop: {
  done_cycles: number;
  total_cycles: number;
  done_steps: number;
  total_steps: number;
}): string {
  return `${CYCLE_TERM} ${loop.done_cycles}/${loop.total_cycles}`
    + ` · ${SLICE_TERM} ${loop.done_steps}/${loop.total_steps}`;
}

export function cycleCurrentText(
  cycle: WorkflowViewModelCycle | null | undefined,
  fallback: { phase: string; progress: string },
): string {
  if (!cycle) return "全部完成";
  const name = text(cycle.title) || text(cycle.cycle_key);
  const phase = text(cycle.phase_label) || text(fallback.phase);
  const progress = text(fallback.progress);
  const refactorPhase = cyclePhaseLabel(cycle.phase);
  const parts = [name];
  if (phase) parts.push(progress ? `${phase}（${progress}）` : phase);
  else if (progress) parts.push(progress);
  if (refactorPhase && refactorPhase !== phase) parts.push(`阶段 ${refactorPhase}`);
  return parts.join(" · ");
}

export function attentionCycleInline(
  cycle: WorkflowViewModelCycle,
  current: WorkflowViewModelCycle | null | undefined,
): string {
  const name = text(cycle.title) || text(cycle.cycle_key);
  const label = cycleAttentionLabel(cycle);
  const base = name && label ? `${name} · ${label}` : (name || label);
  if (current && cycle.cycle_key === current.cycle_key
      && cycle.attention_kind === "active" && cycle.phase_label) {
    const refactor = cyclePhaseLabel(cycle.phase);
    return `${base} · ${cycle.phase_label} ${cycle.done_count}/${cycle.slice_count}`
      + (refactor ? ` · 阶段 ${refactor}` : "");
  }
  return base;
}

export function cycleRefactorPhaseText(
  cycle: { phase?: CyclePhase | null } | null | undefined,
): string {
  const label = cyclePhaseLabel(cycle?.phase);
  return label ? `阶段 ${label}` : "";
}

interface DisplayStepLike {
  runWait?: RunWait;
  step_id?: string | null;
  status?: string | null;
  waiting_for_human?: boolean | null;
  waiting_reason?: string | null;
  waiting_since?: string | null;
  rework_in_progress?: boolean | null;
  rework_round?: number | null;
  ready?: boolean | null;
  blocked_reason?: string | null;
  blocked?: BlockedInfoLike | null;
  blocked_predecessor?: BlockedPredecessorView | null;
  failure_reason?: string | null;
  next_retry_at?: string | null;
  recovery_count?: number | null;
  failure_state?: SliceFailureState | null;
  attention_kind?: SliceAttentionKind | null;
}

function blockedPresentationForStep(
  step: DisplayStepLike | null | undefined,
): BlockedReasonPresentation | null {
  if (!step?.blocked_reason) return null;
  return blockedReasonPresentation(step.blocked_reason, step.blocked, {
    predecessor: step.blocked_predecessor ?? null,
    nextRetryAt: nextRetryAtOfStep(step),
  });
}

function nextRetryAtOfStep(step: DisplayStepLike | null | undefined): string | null {
  const direct = textOrNull(step?.next_retry_at);
  if (direct) return direct;
  const evidence = isRecord(step?.blocked?.evidence)
    ? step?.blocked?.evidence ?? {} : {};
  const fromEvidence = textOrNull(evidence.next_retry_at);
  if (fromEvidence) return fromEvidence;
  const detail = textOrNull(step?.blocked?.detail);
  return detail ? textOrNull(/next_retry_at=(\S+)/.exec(detail)?.[1]) : null;
}

/** #499: centralized tooltip for a Slice status (blocking object/detail first). */
export function stepStatusTitle(
  step: DisplayStepLike | null | undefined,
  suspendedStepIds?: Set<string>,
): string | undefined {
  if (!step) return undefined;
  const status = step.status ?? "pending";
  const meta = displayStepMeta(step, suspendedStepIds);
  if (meta.title) return meta.title;
  const waiting = waitingFactTitle(step);
  const parts: string[] = [];
  if (waiting) parts.push(waiting);
  if (status === "pending" && step.rework_in_progress) {
    parts.push(reworkProgressLabel(step.rework_round));
  }
  if (status === "pending" && step.blocked_reason) {
    const blocked = blockedPresentationForStep(step);
    if (blocked) {
      const displayTooltip = blocked.tooltip.startsWith(blocked.label)
        ? `${meta.label}${blocked.tooltip.slice(blocked.label.length)}`
        : blocked.tooltip;
      parts.push(displayTooltip);
    } else {
      parts.push(meta.label);
    }
    return parts.join(" · ");
  }
  if (meta.label === FAILED_ATTENTION_META.label
    || meta.label.startsWith(ATTENTION_LABELS.retrying)
    || meta.label === LANE_QUEUED_META.label) {
    parts.push(meta.label);
    if (step.failure_reason) parts.push(`原因：${step.failure_reason}`);
    if (step.next_retry_at && !meta.label.includes(step.next_retry_at)) {
      parts.push(`下次重试：${step.next_retry_at}`);
    }
    const predecessor = blockedPredecessorSummary(step.blocked_predecessor);
    if (predecessor) parts.push(predecessor);
    return parts.length ? parts.join(" · ") : undefined;
  }
  return parts.length ? parts.join(" · ") : undefined;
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

function waitMeta(step: DisplayStepLike | null | undefined, ids?: Set<string>) {
  if (step?.status !== "running") return;
  if (!step.runWait) return stepWaitingWake(step, ids) ? WAITING_WAKE_META : undefined;
  const meta = runWaitPresentation(step.runWait);
  return { ...meta, color: TONE_COLOR[meta.tone], bg: TONE_BG[meta.tone] };
}

// A sleeping sibling cannot turn an active parallel group gray.
export function groupWait(
  slices: readonly Pick<DisplayStepLike, "step_id" | "status" | "runWait">[] | null | undefined,
  current?: DisplayStepLike | null, ids?: Set<string>,
): WorkflowDisplayStatusMeta | undefined {
  const running = slices?.filter(s => s.status === "running") ?? [];
  if (!running.length) return waitMeta(current, ids);
  const waits = running.map(s => waitMeta(s, ids));
  const active = waits.find(w => w?.marker === "subagent")
    ?? waits.find(w => w?.marker === "delivery");
  if (active) return active;
  if (waits.some(w => !w)) return;
  return waits.find(w => w?.marker === "held")
    ?? waits.find(w => w?.marker && w.marker !== "idle") ?? waits[0];
}

export function displayStepMeta(
  step: DisplayStepLike | null | undefined,
  suspendedStepIds?: Set<string>,
): WorkflowDisplayStatusMeta {
  const status = step?.status ?? "pending";
  if (status === "pending" && step?.rework_in_progress) {
    return reworkDisplayMeta(step.rework_round);
  }
  if (status === "pending" && step?.ready) {
    return READY_SLICE_META;
  }
  if (status === "pending" && step?.blocked_reason) {
    if (step.attention_kind === "lane_queued") return LANE_QUEUED_META;
    const retryingBlocked = step.blocked_reason === "retry_backoff"
      || step.failure_state === "retrying"
      || step.attention_kind === "retrying";
    if (retryingBlocked) return retryingAttentionMeta(nextRetryAtOfStep(step));
    const blocked = blockedPresentationForStep(step);
    if (blocked) return blocked.meta;
  }
  if (stepWaitingHuman(step)) {
    return WAITING_HUMAN_META;
  }
  if (step?.failure_state === "failed" || status === "failed") {
    return FAILED_ATTENTION_META;
  }
  const retrying = step?.failure_state === "retrying"
    || step?.attention_kind === "retrying"
    || (status === "pending" && (
      Boolean(step?.failure_reason)
        && ((Number(step?.recovery_count ?? 0) > 0)
          || Boolean(step?.next_retry_at))
    ));
  if (retrying) return retryingAttentionMeta(step?.next_retry_at);
  if (step?.attention_kind === "lane_queued") return LANE_QUEUED_META;
  return waitMeta(step, suspendedStepIds) ?? workflowStatusDisplayMeta(status);
}

interface BlockedSliceLike extends DisplayStepLike {
  slice_id?: string | null;
}

export interface BlockedReasonSummary {
  labels: string[];
  label: string;
  tooltip: string;
  presentations: BlockedReasonPresentation[];
  count: number;
  primary: BlockedReasonPresentation;
  primaryReason: string;
}

function blockedDisplayMetaOfStep(
  step: DisplayStepLike,
): WorkflowDisplayStatusMeta {
  if (step.attention_kind === "lane_queued") return LANE_QUEUED_META;
  const retryingBlocked = step.blocked_reason === "retry_backoff"
    || step.failure_state === "retrying"
    || step.attention_kind === "retrying";
  if (retryingBlocked) return retryingAttentionMeta(nextRetryAtOfStep(step));
  return blockedPresentationForStep(step)?.meta
    ?? workflowStatusDisplayMeta(step.status ?? "pending");
}

function blockedEntryOfSlice(
  slice: BlockedSliceLike | null | undefined,
): BlockedReasonPresentation | null {
  if (!slice || (slice.status ?? "pending") !== "pending"
    || !slice.blocked_reason) {
    return null;
  }
  const base = blockedPresentationForStep(slice);
  if (!base) return null;
  // A blocked rework slice is still blocked for a real reason (role_busy,
  // lane_barrier, ...): the summary label must surface that reason, not the
  // derived 返工中 badge that would otherwise win displayStepMeta().
  const display = blockedDisplayMetaOfStep(slice);
  const baseTooltip = base.tooltip.startsWith(base.label)
    ? `${display.label}${base.tooltip.slice(base.label.length)}`
    : `${display.label} · ${base.tooltip}`;
  const reworkNote = slice.rework_in_progress
    ? reworkProgressLabel(slice.rework_round)
    : "";
  const tooltip = reworkNote && !baseTooltip.includes(reworkNote)
    ? `${baseTooltip} · ${reworkNote}`
    : baseTooltip;
  return {
    ...base,
    label: display.label,
    tone: display.tone,
    color: display.color,
    bg: display.bg,
    meta: display,
    tooltip,
  };
}

export function blockedSummaryOfSlices(
  slices: ReadonlyArray<BlockedSliceLike> | null | undefined,
): BlockedReasonSummary | null {
  const entries = (slices ?? [])
    .map((slice) => blockedEntryOfSlice(slice))
    .filter((entry): entry is BlockedReasonPresentation => entry !== null);
  if (entries.length === 0) return null;
  const labels = [...new Set(entries.map((entry) => entry.label))];
  const tooltips = [...new Set(entries.map((entry) => entry.tooltip))];
  const primary = entries[0];
  return {
    labels,
    label: labels.join("、"),
    tooltip: tooltips.join("\n"),
    presentations: entries,
    count: entries.length,
    primary,
    primaryReason: primary.reason,
  };
}

/** #499: cycle summary blocked chips/tooltip derived from its Slice facts. */
export function cycleBlockedSummary(
  cycle: { slices?: ReadonlyArray<BlockedSliceLike> | null } | null | undefined,
): BlockedReasonSummary | null {
  return blockedSummaryOfSlices(cycle?.slices ?? []);
}

/** #499: loop summary blocked chips/tooltip derived from its Slice facts. */
export function loopBlockedSummary(
  loop: { slices?: ReadonlyArray<BlockedSliceLike> | null } | null | undefined,
): BlockedReasonSummary | null {
  return blockedSummaryOfSlices(loop?.slices ?? []);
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
    slices?: ReadonlyArray<BlockedSliceLike> | null;
  },
  suspendedStepIds?: Set<string>,
): WorkflowDisplayStatusMeta {
  const active = cycle.active_slice;
  if (cycle.waiting_for_human || stepWaitingHuman(active)) return WAITING_HUMAN_META;
  const attention = cycleAttentionPresentationOf({
    ...cycle,
    status: cycle.status,
    next_retry_at: cycle.next_retry_at ?? active?.next_retry_at,
    rework_round: cycle.rework_round ?? active?.rework_round,
  });
  if (attention.kind === "failed" || cycle.status === "failed") {
    return attention.kind ? attention.meta : FAILED_ATTENTION_META;
  }
  if (attention.kind === "retrying" || cycle.retrying) {
    return attention.kind === "retrying"
      ? attention.meta
      : retryingAttentionMeta(cycle.next_retry_at ?? active?.next_retry_at);
  }
  if (cycle.status === "running") {
    const wait = groupWait(cycle.slices, active, suspendedStepIds);
    if (wait) return wait;
  }
  if (attention.kind === "lane_queued" || cycle.lane_queued) {
    return LANE_QUEUED_META;
  }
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
  if (cycle.status === "pending") {
    const blocked = cycleBlockedSummary(cycle);
    if (blocked) return blocked.primary.meta;
  }
  return workflowStatusDisplayMeta(cycle.status);
}

export function loopDisplayMeta(
  loop: Pick<WorkflowViewModelLoop,
    "status" | "current_slice" | "waiting_for_human"> & {
    rework_in_progress_count?: number | null;
    rework_round?: number | null;
    ready_cycle_count?: number | null;
    attention_cycles?: ReadonlyArray<WorkflowViewModelCycle> | null;
    slices?: ReadonlyArray<BlockedSliceLike> | null;
  },
  suspendedStepIds?: Set<string>,
): WorkflowDisplayStatusMeta {
  const current = loop.current_slice;
  if (loop.waiting_for_human || stepWaitingHuman(current)) return WAITING_HUMAN_META;
  const attention = (loop.attention_cycles ?? []) as WorkflowViewModelCycle[];
  const presentations = attention.map((cycle) => ({
    cycle,
    presentation: cycleAttentionPresentationOf({
      ...cycle,
      status: cycle.status,
      rework_round: cycle.rework_round ?? loop.rework_round,
    }),
  }));
  const byKind = (kind: CycleAttentionKind) => (
    presentations.find((entry) => entry.presentation.kind === kind)
  );
  if (loop.status === "failed" || byKind("failed")) {
    return byKind("failed")?.presentation.meta ?? FAILED_ATTENTION_META;
  }
  if (byKind("retrying")) {
    return byKind("retrying")!.presentation.meta;
  }
  if (loop.status === "running") {
    const wait = groupWait(loop.slices, current, suspendedStepIds);
    if (wait) return wait;
  }
  if (byKind("lane_queued")) {
    return byKind("lane_queued")!.presentation.meta;
  }
  if (current?.status === "pending" && current?.rework_in_progress) {
    return reworkDisplayMeta(current.rework_round);
  }
  if (loop.status === "pending" && (loop.rework_in_progress_count ?? 0) > 0) {
    return reworkDisplayMeta(loop.rework_round);
  }
  if (byKind("rework")) {
    return byKind("rework")!.presentation.meta;
  }
  if (loop.status === "pending" && (loop.ready_cycle_count ?? 0) > 0) {
    return READY_SLICE_META;
  }
  if (loop.status === "pending") {
    const blocked = loopBlockedSummary(loop);
    if (blocked) return blocked.primary.meta;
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
  if (phase.status === "running") {
    const wait = groupWait(phase.slices, null, suspendedStepIds);
    if (wait) return wait;
  }
  return workflowStatusDisplayMeta(phase.status);
}

