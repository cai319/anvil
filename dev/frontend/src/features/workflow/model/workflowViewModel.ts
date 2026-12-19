/**
 * WorkflowViewModel — 工作流前端唯一视图模型（issue #426 / #436）。
 *
 * 主数据源是 ``GET /workflows/{wid}/slices`` 只读模型（loops / cycles /
 * slices + WaitFacts 等待字段）；只有在 slices 不可用或为空时，才在模块
 * 内部回退 legacy ``workflow.steps`` 分组。展示层不各自做 fallback。
 *
 * 状态聚合只在这里发生：slice / cycle / loop / workflow 状态都经过同一个
 * ``aggregateWorkflowStatus``，并附带统一的 ``status_meta`` 展示元数据。
 * 纯函数，不依赖 React，也不修改入参。
 *
 * 实现拆分：类型在 ``workflowViewModelTypes``，展示/状态辅助在
 * ``workflowDisplay``，执行看板在 ``workflowExecutionBoard``；本模块保留
 * 视图模型构建与 legacy fallback，并 re-export 全部公共接口。
 */
import type { Workflow, WorkflowStep } from "../../../app/api";
import type { WorkflowSlices } from "../api/workflows";
import { isDoneStatus } from "../../../shared/domain/stepProgress";
import { isActiveSliceStatus } from "../../../shared/domain/transitions";
import {
  isRecord,
  numberOr,
  text,
  textList,
  textOrNull,
} from "../../../shared/domain/valueUtils";
import {
  aggregateRemediations,
  aggregateWorkflowStatus,
  concurrencyLabel,
  cyclePhaseOf,
  hasRemediationFields,
  isLoopHeader,
  loopKindLabel,
  loopKindOf,
  normalizeRemediations,
  remediationCarrierOf,
  workflowStatusMeta,
} from "./workflowDisplay";
import { buildExecutionBoard } from "./workflowExecutionBoard";
import type {
  BlockedPredecessorView,
  CycleAttentionKind,
  LoopConcurrency,
  SliceAttentionKind,
  SliceCriteriaView,
  SliceFailureState,
  WorkflowExecutionInput,
  WorkflowFallbackInput,
  WorkflowSliceKind,
  WorkflowSlicesCycleInput,
  WorkflowSlicesLoopInput,
  WorkflowSlicesModelInput,
  WorkflowSlicesSliceInput,
  WorkflowStatusMeta,
  WorkflowStepInput,
  WorkflowViewModel,
  WorkflowViewModelCycle,
  WorkflowViewModelListEntry,
  WorkflowViewModelLoop,
  WorkflowViewModelPhase,
  WorkflowViewModelSlice,
  WorkflowViewModelWait,
} from "./workflowViewModelTypes";

function criteriaOf(value: unknown): SliceCriteriaView | null {
  if (!isRecord(value)) return null;
  return {
    present: value.present === true,
    entry: textList(value.entry),
    acceptance: textList(value.acceptance),
    invalid: value.invalid === true,
    warning: textOrNull(value.warning),
  };
}

function normalizeWait(raw: {
  waiting_for_human?: unknown;
  waiting_reason?: unknown;
  waiting_since?: unknown;
} | null | undefined): WorkflowViewModelWait {
  return {
    waiting_for_human: raw?.waiting_for_human === true,
    waiting_reason: textOrNull(raw?.waiting_reason),
    waiting_since: textOrNull(raw?.waiting_since),
  };
}

/**
 * cycle/loop/workflow 的等待事实：优先使用读模型显式字段；字段缺失时
 * 从子 slice 派生第一个等待事实（保持输入顺序，结果确定）。
 */
function mergeWait(
  items: ReadonlyArray<WorkflowViewModelWait>,
  explicit?: {
    waiting_for_human?: unknown;
    waiting_reason?: unknown;
    waiting_since?: unknown;
  } | null,
): WorkflowViewModelWait {
  const firstWaiting = items.find((item) => item.waiting_for_human);
  const hasExplicitFlag = typeof explicit?.waiting_for_human === "boolean";
  return {
    waiting_for_human: hasExplicitFlag
      ? explicit?.waiting_for_human === true
      : Boolean(firstWaiting),
    waiting_reason: textOrNull(explicit?.waiting_reason)
      ?? firstWaiting?.waiting_reason ?? null,
    waiting_since: textOrNull(explicit?.waiting_since)
      ?? firstWaiting?.waiting_since ?? null,
  };
}

function sliceKindOf(
  slice: { slice_kind?: string | null; loop_id?: string | null },
): WorkflowSliceKind {
  const kind = text(slice.slice_kind);
  if (kind === "loop_header") return "loop_header";
  // A loop coordinate is authoritative even on legacy rows that persisted a
  // stale/plain slice_kind; never flatten loop members into standalone steps.
  if (kind === "loop_body" || kind === "loop_slice" || text(slice.loop_id)) {
    return "loop_body";
  }
  if (kind === "plain") return "plain";
  return "plain";
}

/** Legacy slice/step ids are `<loopId>.<cycleKey>.<logical>`; canonical
 * hashed ids (`sl_...`) carry no readable loop prefix. */
function legacyLoopPrefix(stepId: string): string | null {
  const dot = stepId.indexOf(".");
  if (dot <= 0) return null;
  const prefix = stepId.slice(0, dot);
  if (/^(sl_|wfs_|cyc_|sp_|loop_|node_)/.test(prefix)) return null;
  return prefix;
}

function countDone(items: ReadonlyArray<{ status?: unknown }>): number {
  return items.filter((item) => isDoneStatus(item.status)).length;
}

function maxReworkRound(
  items: ReadonlyArray<{ rework_round?: number | null }>,
): number {
  return items.reduce(
    (top, item) => Math.max(top, numberOr(item.rework_round, 0)), 0);
}

function countEverDone(items: ReadonlyArray<{ ever_done?: boolean | null }>): number {
  return items.filter((item) => item.ever_done === true).length;
}

function countReworkInProgress(
  items: ReadonlyArray<{ rework_in_progress?: boolean | null }>,
): number {
  return items.filter((item) => item.rework_in_progress === true).length;
}

function pendingDecisionCount(
  items: ReadonlyArray<Pick<WorkflowViewModelSlice, "pending_decision_id">>,
): number {
  return items.filter((item) => Boolean(item.pending_decision_id)).length;
}

const SLICE_FAILURE_STATES = new Set<SliceFailureState>(["failed", "retrying"]);
const SLICE_ATTENTION_KINDS = new Set<SliceAttentionKind>([
  "failed", "retrying", "lane_queued",
]);
const CYCLE_ATTENTION_ORDER: CycleAttentionKind[] = [
  "failed", "retrying", "lane_queued", "rework", "active",
];
const CYCLE_ATTENTION_KINDS = new Set<CycleAttentionKind>(
  CYCLE_ATTENTION_ORDER);
const CYCLE_ATTENTION_RANK: Record<CycleAttentionKind, number> = {
  failed: 0, retrying: 1, lane_queued: 2, rework: 3, active: 4,
};

function normalizeBlockedPredecessor(
  raw: unknown,
): BlockedPredecessorView | null {
  if (!isRecord(raw)) return null;
  const sliceId = text(raw.slice_id);
  if (!sliceId) return null;
  return {
    slice_id: sliceId,
    logical_step_id: textOrNull(raw.logical_step_id),
    reason: text(raw.reason),
    direct_slice_id: textOrNull(raw.direct_slice_id),
    direct_cycle_key: textOrNull(raw.direct_cycle_key),
    direct_logical_step_id: textOrNull(raw.direct_logical_step_id),
    direct_status: textOrNull(raw.direct_status),
    failed_slice_id: textOrNull(raw.failed_slice_id),
    failed_cycle_key: textOrNull(raw.failed_cycle_key),
    failed_logical_step_id: textOrNull(raw.failed_logical_step_id),
    failed_status: textOrNull(raw.failed_status),
    failed_failure_reason: textOrNull(raw.failed_failure_reason),
    failed_next_retry_at: textOrNull(raw.failed_next_retry_at),
    failed_retrying: raw.failed_retrying === true,
  };
}

function normalizeBlockedPredecessors(
  raw: unknown,
): BlockedPredecessorView[] {
  if (!Array.isArray(raw)) return [];
  const seen = new Set<string>();
  const out: BlockedPredecessorView[] = [];
  for (const item of raw) {
    const normalized = normalizeBlockedPredecessor(item);
    if (!normalized) continue;
    const key = [
      normalized.slice_id, normalized.reason,
      normalized.direct_slice_id, normalized.failed_slice_id,
    ].join("|");
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(normalized);
  }
  return out;
}

function sliceFailureStateOf(
  raw: {
    failure_state?: string | null;
    status?: string | null;
    blocked_reason?: string | null;
    failure_reason?: string | null;
    next_retry_at?: string | null;
    recovery_count?: number | null;
  },
  status: string,
): SliceFailureState | null {
  const explicit = text(raw.failure_state);
  if (SLICE_FAILURE_STATES.has(explicit as SliceFailureState)) {
    return explicit as SliceFailureState;
  }
  if (status === "failed" || status === "rejected") return "failed";
  if (status === "pending" && (
    text(raw.blocked_reason) === "retry_backoff"
    || (textOrNull(raw.failure_reason)
      && (numberOr(raw.recovery_count, 0) > 0
        || Boolean(textOrNull(raw.next_retry_at))))
  )) {
    return "retrying";
  }
  return null;
}

function sliceAttentionKindOf(
  raw: { attention_kind?: string | null },
  failureState: SliceFailureState | null,
  predecessor: BlockedPredecessorView | null,
): SliceAttentionKind | null {
  const explicit = text(raw.attention_kind);
  if (SLICE_ATTENTION_KINDS.has(explicit as SliceAttentionKind)) {
    return explicit as SliceAttentionKind;
  }
  if (failureState === "failed") return "failed";
  if (failureState === "retrying") return "retrying";
  if (predecessor) return "lane_queued";
  return null;
}

function isAttentionCycle(cycle: WorkflowViewModelCycle): boolean {
  return cycle.attention === true;
}

function sortAttentionCycles(
  cycles: ReadonlyArray<WorkflowViewModelCycle>,
): WorkflowViewModelCycle[] {
  return cycles
    .map((cycle, index) => ({ cycle, index }))
    .filter(({ cycle }) => isAttentionCycle(cycle))
    .sort((left, right) => {
      const leftKind = left.cycle.attention_kind;
      const rightKind = right.cycle.attention_kind;
      const leftRank = leftKind ? CYCLE_ATTENTION_RANK[leftKind] : 99;
      const rightRank = rightKind ? CYCLE_ATTENTION_RANK[rightKind] : 99;
      return leftRank - rightRank || left.index - right.index;
    })
    .map(({ cycle }) => cycle);
}

function earliestRetryAt(
  slices: ReadonlyArray<Pick<WorkflowViewModelSlice, "next_retry_at">>,
): string | null {
  const values = slices
    .map((slice) => textOrNull(slice.next_retry_at))
    .filter((value): value is string => Boolean(value))
    .sort();
  return values[0] ?? null;
}

function uniquePredecessors(
  lists: ReadonlyArray<ReadonlyArray<BlockedPredecessorView>>,
): BlockedPredecessorView[] {
  const seen = new Set<string>();
  const out: BlockedPredecessorView[] = [];
  for (const list of lists) {
    for (const item of list) {
      const key = [
        item.slice_id, item.reason, item.direct_slice_id, item.failed_slice_id,
      ].join("|");
      if (seen.has(key)) continue;
      seen.add(key);
      out.push(item);
    }
  }
  return out;
}

function sliceStatusMeta(status: string): WorkflowStatusMeta {
  return workflowStatusMeta(status);
}

function withStatus(
  status: string,
): { status: string; status_meta: WorkflowStatusMeta } {
  return { status, status_meta: sliceStatusMeta(status) };
}

function toSliceFromSlicesInput(
  raw: WorkflowSlicesSliceInput,
  rawStep: WorkflowStep | null,
): WorkflowViewModelSlice {
  const stepId = text(raw.step_id) || text(raw.slice_id);
  const rawKind = text(raw.slice_kind);
  let loopId = textOrNull(
    raw.loop_item_id ?? raw.loop_id
    ?? rawStep?.source_step_id
    ?? rawStep?.loop_item_id ?? null,
  );
  if (!loopId && (rawKind === "loop_body" || rawKind === "loop_slice")) {
    loopId = legacyLoopPrefix(text(raw.slice_id) || stepId);
  }
  const status = text(raw.status) || "pending";
  const sliceKind = sliceKindOf({ slice_kind: raw.slice_kind, loop_id: loopId });
  const everDone = typeof raw.ever_done === "boolean"
    ? raw.ever_done || isDoneStatus(status)
    : isDoneStatus(status);
  const failureState = sliceFailureStateOf(raw, status);
  const blockedPredecessor = normalizeBlockedPredecessor(
    raw.blocked_predecessor);
  const attentionKind = sliceAttentionKindOf(
    raw, failureState, blockedPredecessor);
  return {
    slice_id: text(raw.slice_id) || stepId,
    step_id: stepId,
    title: textOrNull(raw.title),
    role_slug: textOrNull(raw.role_slug),
    cycle_key: text(raw.cycle_key) || stepId,
    loop_id: loopId,
    body_step_id: textOrNull(raw.logical_step_id ?? raw.body_step_id),
    slice_kind: sliceKind,
    slice_index: numberOr(raw.slice_index, 0),
    ...withStatus(status),
    pending_decision_id: textOrNull(raw.pending_decision_id),
    criteria: criteriaOf(raw.criteria),
    run_id: textOrNull(raw.run_id ?? rawStep?.run_id),
    ready: raw.ready === true,
    blocked_reason: textOrNull(raw.blocked_reason),
    blocked: isRecord(raw.blocked) ? {
      state: textOrNull(raw.blocked.state),
      reason: textOrNull(raw.blocked.reason),
      objectId: textOrNull(raw.blocked.object_id),
      detail: textOrNull(raw.blocked.detail),
      evidence: isRecord(raw.blocked.evidence) ? raw.blocked.evidence : null,
    } : null,
    // Never infer rework from historical feedback / rework_count.
    rework_in_progress: status === "pending" && raw.rework_in_progress === true,
    rework_round: numberOr(raw.rework_round, 0),
    last_cause: textOrNull(raw.last_cause),
    rework_count: numberOr(raw.rework_count, 0),
    feedback: textOrNull(raw.feedback),
    ever_done: everDone,
    failure_reason: textOrNull(raw.failure_reason),
    next_retry_at: textOrNull(raw.next_retry_at),
    recovery_count: numberOr(raw.recovery_count, 0),
    failure_state: failureState,
    attention_kind: attentionKind,
    blocked_predecessor: blockedPredecessor,
    subagent_hint: Boolean(raw.subagent_hint ?? rawStep?.subagent_hint),
    step: rawStep,
    ...remediationCarrierOf(normalizeRemediations(raw)),
    ...normalizeWait({
      waiting_for_human: raw.waiting_for_human ?? rawStep?.waiting_for_human,
      waiting_reason: raw.waiting_reason ?? rawStep?.waiting_reason,
      waiting_since: raw.waiting_since ?? rawStep?.waiting_since,
    }),
  };
}

const KNOWN_PHASE_KEYS = new Set([
  "scope", "execute", "verify", "fix", "verify2", "decide",
]);

const PHASE_ORDER: { key: string; label: string }[] = [
  { key: "scope", label: "范围确认" },
  { key: "execute", label: "执行" },
  { key: "verify", label: "验证" },
  { key: "fix", label: "修复" },
  { key: "verify2", label: "复验" },
  { key: "decide", label: "决策" },
];

const STEP_PHASE_LABELS: Record<string, string> = {
  scope: "范围确认",
  execute: "执行",
  verify: "验证",
  fix: "修复",
  verify2: "复验",
  decide: "决策",
};

function isOpaqueId(value: string): boolean {
  return /^(sl_|wfs_|cyc_|sp_|loop_|node_)/.test(value);
}

function logicalStepOf(slice: WorkflowViewModelSlice): string {
  const body = text(slice.body_step_id);
  if (!body || isOpaqueId(body)) return "";
  // The read model falls back to the full step/slice id when old rows lost
  // their logical_step_id; in that case the legacy suffix remains readable.
  if (body.includes(".")
    && (body === slice.step_id || body === slice.slice_id)) return "";
  return body;
}

function stepSuffix(slice: WorkflowViewModelSlice): string {
  const suffix = slice.step_id.split(".").pop() || "";
  return suffix && !isOpaqueId(suffix) ? suffix : "";
}

function phaseKeySource(slice: WorkflowViewModelSlice): string {
  return logicalStepOf(slice) || stepSuffix(slice);
}

function slicePhaseLabel(slice: WorkflowViewModelSlice): string {
  const key = phaseKeySource(slice);
  if (!key) return "执行";
  return STEP_PHASE_LABELS[key] ?? key;
}

function phaseKeyOfSlice(slice: WorkflowViewModelSlice): string {
  const key = phaseKeySource(slice);
  if (key && KNOWN_PHASE_KEYS.has(key)) return key;
  if (key) return `custom:${key}`;
  return "execute";
}

function buildPhases(
  slices: WorkflowViewModelSlice[],
): WorkflowViewModelPhase[] {
  const buckets = new Map<string, WorkflowViewModelSlice[]>();
  const customOrder: string[] = [];
  for (const slice of slices) {
    const key = phaseKeyOfSlice(slice);
    const list = buckets.get(key);
    if (list) list.push(slice);
    else {
      buckets.set(key, [slice]);
      if (key.startsWith("custom:")) customOrder.push(key);
    }
  }
  const labels = new Map<string, string>(
    PHASE_ORDER.map(({ key, label }) => [key, label]),
  );
  for (const key of customOrder) {
    labels.set(key, key.slice("custom:".length));
  }
  // step-level loop 的 body 自定义顺序优先；旧形状保持 scope → execute → … → decide。
  const keys: { key: string; label: string }[] = customOrder.length > 0
    ? [...new Set(slices.map(phaseKeyOfSlice))].map((key) => ({
        key,
        label: labels.get(key) ?? key,
      }))
    : PHASE_ORDER;
  return keys.flatMap(({ key, label }) => {
    const phaseSlices = buckets.get(key);
    if (!phaseSlices || phaseSlices.length === 0) return [];
    const status = aggregateWorkflowStatus(
      phaseSlices.map((slice) => slice.status),
    );
    return [{
      key,
      label,
      slices: phaseSlices,
      ...withStatus(status),
      done: countDone(phaseSlices),
      total: phaseSlices.length,
      subagent_count: phaseSlices.filter((slice) => slice.subagent_hint).length,
      role_slug: phaseSlices[0].role_slug || "",
    }];
  });
}

function activeSliceOf(
  slices: WorkflowViewModelSlice[],
): WorkflowViewModelSlice | null {
  return slices.find((slice) => isActiveSliceStatus(slice.status)) ?? null;
}

function currentSliceOf(
  slices: WorkflowViewModelSlice[],
): WorkflowViewModelSlice | null {
  return activeSliceOf(slices)
    ?? slices.find((slice) => slice.status === "pending")
    ?? null;
}

function attentionSliceOf(
  slices: WorkflowViewModelSlice[],
  kind: CycleAttentionKind | null,
  active: WorkflowViewModelSlice | null,
  current: WorkflowViewModelSlice | null,
): WorkflowViewModelSlice | null {
  const order: CycleAttentionKind[] = kind
    ? [kind, ...CYCLE_ATTENTION_ORDER.filter((item) => item !== kind)]
    : CYCLE_ATTENTION_ORDER;
  for (const candidate of order) {
    if (candidate === "failed") {
      const found = slices.find((slice) => (
        slice.failure_state === "failed"
        || slice.status === "failed" || slice.status === "rejected"
      ));
      if (found) return found;
    } else if (candidate === "retrying") {
      const found = slices.find((slice) => (
        slice.failure_state === "retrying"
        || slice.attention_kind === "retrying"
      ));
      if (found) return found;
    } else if (candidate === "lane_queued") {
      const found = slices.find((slice) => (
        slice.attention_kind === "lane_queued"
        || Boolean(slice.blocked_predecessor)
      ));
      if (found) return found;
    } else if (candidate === "rework") {
      const found = slices.find((slice) => slice.rework_in_progress);
      if (found) return found;
    } else if (candidate === "active") {
      const found = slices.find((slice) => (
        slice.status === "running" || slice.status === "submitted"
      ));
      if (found) return found;
    }
  }
  return active ?? current;
}

function finalizeCycle(
  base: Omit<WorkflowViewModelCycle,
    "active_slice" | "current_slice" | "attention_slice" | "phase_label"
    | "role_slug" | "subagent_count" | "phases">,
): WorkflowViewModelCycle {
  const active = activeSliceOf(base.slices);
  const current = currentSliceOf(base.slices);
  return {
    ...base,
    active_slice: active,
    current_slice: current,
    attention_slice: attentionSliceOf(
      base.slices, base.attention_kind, active, current),
    phase_label: current ? slicePhaseLabel(current) : "完成",
    role_slug: current?.role_slug || "",
    subagent_count: base.slices.filter((slice) => slice.subagent_hint).length,
    phases: buildPhases(base.slices),
  };
}

function currentCycleOf(
  cycles: WorkflowViewModelCycle[],
): WorkflowViewModelCycle | null {
  const attention = sortAttentionCycles(cycles);
  if (attention.length > 0) return attention[0];
  return cycles.find((cycle) => (
    cycle.status === "running" || cycle.status === "rejected"
  ))
    ?? cycles.find((cycle) => cycle.status !== "approved")
    ?? cycles[cycles.length - 1]
    ?? null;
}

function finalizeLoop(
  base: Omit<WorkflowViewModelLoop,
    "current_cycle" | "current_slice" | "current_phase" | "current_progress"
    | "total_cycles" | "done_cycles" | "total_steps" | "done_steps"
    | "subagent_count" | "graph_deps"
    | "attention_cycles" | "attention_cycle_keys" | "active_cycle_keys"
    | "attention_cycle_count" | "active_cycle_count"
    | "failed_cycle_keys" | "retrying_cycle_keys" | "lane_queued_cycle_keys"
    | "rework_cycle_keys" | "running_cycle_keys" | "ready_cycle_keys"
    | "failed_cycle_count" | "retrying_cycle_count"
    | "lane_queued_cycle_count" | "rework_cycle_count"
    | "running_cycle_count" | "ready_cycle_count" | "ready_slice_count"
    | "parallel_capable" | "blocked_predecessors">,
  graphDeps: string[] = [],
): WorkflowViewModelLoop {
  const attentionCycles = sortAttentionCycles(base.cycles);
  const keysOf = (
    predicate: (cycle: WorkflowViewModelCycle) => boolean,
  ): string[] => base.cycles.filter(predicate).map((cycle) => cycle.cycle_key);
  const failedKeys = keysOf((cycle) => (
    cycle.attention_kind === "failed" || cycle.failed
  ));
  const retryingKeys = keysOf((cycle) => (
    cycle.attention_kind === "retrying" || cycle.retrying
  ));
  const laneKeys = keysOf((cycle) => (
    cycle.attention_kind === "lane_queued" || cycle.lane_queued
  ));
  const reworkKeys = keysOf((cycle) => (
    cycle.rework_in_progress || cycle.attention_kind === "rework"
  ));
  const runningKeys = keysOf((cycle) => (
    cycle.active || cycle.status === "running" || cycle.status === "submitted"
  ));
  const readyKeys = keysOf((cycle) => cycle.ready
    || cycle.ready_slice_count > 0);
  const attentionKeys = attentionCycles.map((cycle) => cycle.cycle_key);
  const currentCycle = attentionCycles[0] ?? currentCycleOf(base.cycles);
  return {
    ...base,
    attention_cycles: attentionCycles,
    attention_cycle_keys: attentionKeys,
    active_cycle_keys: [...attentionKeys],
    attention_cycle_count: attentionKeys.length,
    active_cycle_count: attentionKeys.length,
    failed_cycle_keys: failedKeys,
    retrying_cycle_keys: retryingKeys,
    lane_queued_cycle_keys: laneKeys,
    rework_cycle_keys: reworkKeys,
    running_cycle_keys: runningKeys,
    ready_cycle_keys: readyKeys,
    failed_cycle_count: failedKeys.length,
    retrying_cycle_count: retryingKeys.length,
    lane_queued_cycle_count: laneKeys.length,
    rework_cycle_count: reworkKeys.length,
    running_cycle_count: runningKeys.length,
    ready_cycle_count: readyKeys.length,
    ready_slice_count: base.slices.filter((slice) => (
      slice.status === "pending" && slice.ready
    )).length,
    parallel_capable: base.parallel,
    blocked_predecessors: uniquePredecessors(
      base.cycles.map((cycle) => cycle.blocked_predecessors ?? []),
    ),
    current_cycle: currentCycle,
    current_slice: currentCycle?.current_slice ?? null,
    current_phase: currentCycle?.phase_label ?? "完成",
    current_progress: currentCycle
      ? `${currentCycle.done_count}/${currentCycle.slice_count}`
      : "0/0",
    total_cycles: base.cycles.length,
    done_cycles: base.cycles.filter((cycle) => cycle.status === "approved").length,
    total_steps: base.slices.length,
    done_steps: countDone(base.slices),
    subagent_count: base.slices.filter((slice) => slice.subagent_hint).length,
    graph_deps: graphDeps,
  };
}

function rawWorkflowSteps(
  workflow: WorkflowFallbackInput | null | undefined,
): WorkflowStep[] {
  const raw = Array.isArray(workflow?.steps) ? workflow.steps : [];
  return raw.filter(
    (step): step is WorkflowStep & WorkflowStepInput =>
      isRecord(step) && typeof step.step_id === "string",
  );
}

function rawStepIndex(steps: WorkflowStep[]): Map<string, WorkflowStep> {
  const byId = new Map<string, WorkflowStep>();
  for (const step of steps) byId.set(step.step_id, step);
  return byId;
}

function rawLoopHeaderTitle(
  steps: Array<WorkflowStep & WorkflowStepInput>,
  loopId: string,
): string | null {
  const id = text(loopId);
  if (!id) return null;
  const header = steps.find((step) => (
    step.slice_kind === "loop_header"
    && (text(step.step_id) === id
      || text(step.loop_item_id ?? step.loop_id) === id
      || text(step.cycle_key) === id)
  ));
  return header ? textOrNull(header.title) : null;
}

export function loopReference(loop: { loop_id?: string | null }): string {
  return text(loop.loop_id);
}

function isDynamicRawStep(step: WorkflowStep): boolean {
  return Boolean(step.source_step_id) || step.slice_kind === "loop_body";
}

function computeLoopGraphDeps(
  loop: WorkflowViewModelLoop,
  rawSteps: WorkflowStep[],
): string[] {
  if (rawSteps.length === 0) return [];
  const byId = rawStepIndex(rawSteps);
  const visualId = (stepId: string): string => {
    const step = byId.get(stepId);
    if (!step) return `step:${stepId}`;
    if (step.loop_item_id) return `loop:${step.loop_item_id}`;
    return isDynamicRawStep(step) ? `loop:${step.source_step_id}` : `step:${step.step_id}`;
  };
  const selfId = `loop:${loop.loop_id}`;
  const deps = new Set<string>();
  const sourceVisual = visualId(loop.loop_id);
  if (sourceVisual && sourceVisual !== selfId) deps.add(sourceVisual);
  for (const dep of byId.get(loop.loop_id)?.depends_on ?? []) {
    const target = visualId(dep);
    if (target !== selfId) deps.add(target);
  }
  if (loop.parent_loop_id) deps.add(`loop:${loop.parent_loop_id}`);
  for (const step of rawSteps) {
    if (step.source_step_id !== loop.loop_id) continue;
    for (const depId of step.depends_on ?? []) {
      if (byId.get(depId)?.kind === "external") deps.add(`step:${depId}`);
    }
  }
  return [...deps];
}

function buildListEntries(
  loops: WorkflowViewModelLoop[],
  slices: WorkflowViewModelSlice[],
  standalone: WorkflowViewModelSlice[],
  rawSteps: WorkflowStep[],
): WorkflowViewModelListEntry[] {
  const sliceById = new Map(slices.map((slice) => [slice.step_id, slice]));
  const loopById = new Map(loops.map((loop) => [loop.loop_id, loop]));
  const entries: WorkflowViewModelListEntry[] = [];
  const renderedLoops = new Set<string>();
  const renderedSlices = new Set<string>();
  const emitLoop = (id: string) => {
    const loop = loopById.get(id);
    if (!loop || renderedLoops.has(id)) return;
    renderedLoops.add(id);
    entries.push({ kind: "loop", loop });
  };
  const emitStandalone = () => {
    for (const slice of standalone) {
      if (slice.slice_kind === "loop_header") continue;
      if (renderedSlices.has(slice.step_id)) continue;
      renderedSlices.add(slice.step_id);
      entries.push({ kind: "step", slice });
    }
  };
  if (rawSteps.length === 0) {
    emitStandalone();
    for (const loop of loops) emitLoop(loop.loop_id);
    return entries;
  }
  for (const raw of rawSteps) {
    if (raw.slice_kind === "loop_header") {
      emitLoop(text(raw.loop_item_id) || raw.step_id);
      continue;
    }
    if (isDynamicRawStep(raw)) continue;
    const slice = sliceById.get(raw.step_id);
    if (slice && slice.slice_kind !== "loop_header") {
      renderedSlices.add(slice.step_id);
      entries.push({ kind: "step", slice });
    }
    emitLoop(raw.step_id);
  }
  for (const loop of loops) emitLoop(loop.loop_id);
  emitStandalone();
  return entries;
}

function statusCountsOf(
  slices: WorkflowViewModelSlice[],
): Record<string, number> {
  const counts: Record<string, number> = {};
  for (const slice of slices) {
    if (slice.slice_kind === "loop_header") continue;
    counts[slice.status] = (counts[slice.status] ?? 0) + 1;
  }
  return counts;
}

type ViewModelPrimaryBase = Omit<WorkflowViewModel,
  "slices" | "status_counts" | "list_entries" | "execution"
  | "attention_cycles" | "attention_cycle_keys" | "attention_cycle_count"
  | "active_cycle_count" | "failed_cycle_count" | "retrying_cycle_count"
  | "lane_queued_cycle_count" | "rework_cycle_count" | "running_cycle_count"
  | "ready_cycle_count" | "parallel_capable">;

function assembleViewModel(
  base: ViewModelPrimaryBase,
  slices: WorkflowViewModelSlice[],
  rawSteps: WorkflowStep[],
): Omit<WorkflowViewModel, "execution"> {
  const loops = base.loops.map((loop) => ({
    ...loop,
    graph_deps: computeLoopGraphDeps(loop, rawSteps),
  }));
  const attentionCycles = sortAttentionCycles(base.cycles);
  const attentionKeys = attentionCycles.map((cycle) => cycle.cycle_key);
  const countCycles = (
    predicate: (cycle: WorkflowViewModelCycle) => boolean,
  ) => base.cycles.filter(predicate).length;
  const runningKeys = base.cycles.filter((cycle) => (
    cycle.active || cycle.status === "running" || cycle.status === "submitted"
  )).map((cycle) => cycle.cycle_key);
  const readyKeys = base.cycles.filter((cycle) => (
    cycle.ready || cycle.ready_slice_count > 0
  )).map((cycle) => cycle.cycle_key);
  const parallelCapable = loops.some((loop) => loop.parallel_capable)
    || new Set([...runningKeys, ...readyKeys]).size >= 2;
  return {
    ...base,
    loops,
    slices,
    attention_cycles: attentionCycles,
    attention_cycle_keys: attentionKeys,
    attention_cycle_count: attentionKeys.length,
    active_cycle_count: attentionKeys.length,
    failed_cycle_count: countCycles((cycle) => (
      cycle.attention_kind === "failed" || cycle.failed
    )),
    retrying_cycle_count: countCycles((cycle) => (
      cycle.attention_kind === "retrying" || cycle.retrying
    )),
    lane_queued_cycle_count: countCycles((cycle) => (
      cycle.attention_kind === "lane_queued" || cycle.lane_queued
    )),
    rework_cycle_count: countCycles((cycle) => (
      cycle.rework_in_progress || cycle.attention_kind === "rework"
    )),
    running_cycle_count: runningKeys.length,
    ready_cycle_count: readyKeys.length,
    parallel_capable: parallelCapable,
    status_counts: statusCountsOf(slices),
    list_entries: buildListEntries(loops, slices, base.standalone, rawSteps),
  };
}

function cycleIdentity(loopId: string | null | undefined, cycleKey: string): string {
  return `${text(loopId)}::${cycleKey}`;
}

function toCycleFromSlicesInput(
  raw: WorkflowSlicesCycleInput,
  cycleSlices: WorkflowViewModelSlice[],
): WorkflowViewModelCycle {
  const status = text(raw.status)
    || aggregateWorkflowStatus(cycleSlices.map((slice) => slice.status));
  const loopId = textOrNull(raw.loop_item_id ?? raw.loop_id);
  const reworkCount = numberOr(
    raw.rework_in_progress_count, countReworkInProgress(cycleSlices));
  const reworkRound = numberOr(raw.rework_round, maxReworkRound(cycleSlices));
  const reworkInProgress = reworkCount > 0
    || raw.rework_in_progress === true
    || cycleSlices.some((slice) => slice.rework_in_progress);

  const failedSlices = cycleSlices.filter((slice) => (
    slice.failure_state === "failed"
    || slice.status === "failed" || slice.status === "rejected"
  ));
  const retryingSlices = cycleSlices.filter((slice) => (
    slice.failure_state === "retrying"
    || slice.attention_kind === "retrying"
  ));
  const laneQueuedSlices = cycleSlices.filter((slice) => (
    slice.attention_kind === "lane_queued"
    || Boolean(slice.blocked_predecessor)
  ));
  const activeSlices = cycleSlices.filter((slice) => (
    slice.status === "running" || slice.status === "submitted"
  ));
  const readySlices = cycleSlices.filter((slice) => (
    slice.status === "pending" && slice.ready
  ));

  const failed = raw.failed === true || failedSlices.length > 0;
  const retrying = raw.retrying === true || retryingSlices.length > 0;
  const laneQueued = raw.lane_queued === true || laneQueuedSlices.length > 0;
  const active = raw.active === true || activeSlices.length > 0;

  const derivedStates: CycleAttentionKind[] = [];
  if (failed) derivedStates.push("failed");
  if (retrying) derivedStates.push("retrying");
  if (laneQueued) derivedStates.push("lane_queued");
  if (reworkInProgress) derivedStates.push("rework");
  if (active) derivedStates.push("active");
  const rawStates = (Array.isArray(raw.attention_states) ? raw.attention_states : [])
    .map((value) => text(value))
    .filter((value): value is CycleAttentionKind => (
      CYCLE_ATTENTION_KINDS.has(value as CycleAttentionKind)
    ));
  const attentionStates = rawStates.length > 0 ? rawStates : derivedStates;
  const explicitKind = text(raw.attention_kind);
  const attentionKind: CycleAttentionKind | null =
    CYCLE_ATTENTION_KINDS.has(explicitKind as CycleAttentionKind)
      ? explicitKind as CycleAttentionKind
      : (attentionStates[0] ?? null);
  const attention = raw.attention === true || attentionKind !== null;

  const rawPredecessors = normalizeBlockedPredecessors(raw.blocked_predecessors);
  const predecessors = rawPredecessors.length > 0
    ? rawPredecessors
    : uniquePredecessors([laneQueuedSlices
      .map((slice) => slice.blocked_predecessor)
      .filter((item): item is BlockedPredecessorView => Boolean(item))]);
  const rawRetry = textOrNull(raw.next_retry_at);
  const readySliceCount = numberOr(raw.ready_slice_count, readySlices.length);
  const ready = raw.ready === true || readySliceCount > 0;
  const remediations = hasRemediationFields(raw)
    ? normalizeRemediations(raw)
    : aggregateRemediations(cycleSlices);

  return finalizeCycle({
    cycle_key: text(raw.cycle_key),
    title: textOrNull(raw.title),
    loop_id: loopId,
    ...withStatus(status),
    slice_count: numberOr(raw.slice_count, cycleSlices.length),
    done_count: numberOr(raw.done_count, countDone(cycleSlices)),
    ever_done_count: numberOr(
      raw.ever_done_count, countEverDone(cycleSlices)),
    rework_in_progress_count: reworkCount,
    rework_round: reworkRound,
    rework_in_progress: reworkInProgress,
    pending_decision_count: numberOr(
      raw.pending_decision_count,
      pendingDecisionCount(cycleSlices),
    ),
    active,
    attention,
    attention_kind: attentionKind,
    attention_states: attentionStates,
    failed,
    retrying,
    lane_queued: laneQueued,
    failed_slice_count: numberOr(
      raw.failed_slice_count, failedSlices.length),
    retrying_slice_count: numberOr(
      raw.retrying_slice_count, retryingSlices.length),
    lane_queued_slice_count: numberOr(
      raw.lane_queued_slice_count, laneQueuedSlices.length),
    active_slice_count: numberOr(
      raw.active_slice_count, activeSlices.length),
    ready_slice_count: readySliceCount,
    ready,
    failed_slice_ids: Array.isArray(raw.failed_slice_ids)
      ? textList(raw.failed_slice_ids)
      : failedSlices.map((slice) => slice.step_id),
    retrying_slice_ids: Array.isArray(raw.retrying_slice_ids)
      ? textList(raw.retrying_slice_ids)
      : retryingSlices.map((slice) => slice.step_id),
    lane_queued_slice_ids: Array.isArray(raw.lane_queued_slice_ids)
      ? textList(raw.lane_queued_slice_ids)
      : laneQueuedSlices.map((slice) => slice.step_id),
    active_slice_ids: Array.isArray(raw.active_slice_ids)
      ? textList(raw.active_slice_ids)
      : activeSlices.map((slice) => slice.step_id),
    next_retry_at: rawRetry ?? earliestRetryAt(retryingSlices),
    blocked_predecessors: predecessors,
    phase: cyclePhaseOf(raw.phase),
    delivers: textList(raw.delivers),
    acceptance: textList(raw.acceptance),
    entry: textList(raw.entry),
    blocked_by: textList(raw.blocked_by),
    slices: cycleSlices,
    ...remediationCarrierOf(remediations),
    ...mergeWait(cycleSlices, raw),
  });
}

function toLoopFromSlicesInput(
  raw: WorkflowSlicesLoopInput,
  loopSlices: WorkflowViewModelSlice[],
  loopCycles: WorkflowViewModelCycle[],
  fallbackTitle: string | null = null,
): WorkflowViewModelLoop {
  const loopId = text(raw.loop_item_id ?? raw.loop_id);
  const status = text(raw.status)
    || aggregateWorkflowStatus(loopSlices.map((slice) => slice.status));
  const rawConcurrency: LoopConcurrency =
    text(raw.concurrency) === "parallel" ? "parallel" : "serial";
  const readyCycleIdentities = new Set(
    loopSlices
      .filter((slice) => slice.status === "pending" && slice.ready)
      .map((slice) => cycleIdentity(slice.loop_id, slice.cycle_key)),
  );
  const runningCycleIdentities = new Set(
    loopSlices
      .filter((slice) => (
        slice.status === "running" || slice.status === "submitted"
      ))
      .map((slice) => cycleIdentity(slice.loop_id, slice.cycle_key)),
  );
  const liveCycleCount = new Set([
    ...readyCycleIdentities, ...runningCycleIdentities,
  ]).size;
  const explicitParallel = typeof raw.parallel_capable === "boolean"
    ? raw.parallel_capable : null;
  const parallel = explicitParallel === true || liveCycleCount >= 2
    || (explicitParallel === null && rawConcurrency === "parallel");
  const concurrency: LoopConcurrency = parallel ? "parallel" : "serial";
  const kind = loopKindOf(raw.kind);
  const remediations = hasRemediationFields(raw)
    ? normalizeRemediations(raw)
    : aggregateRemediations(loopSlices);
  return finalizeLoop({
    loop_id: loopId,
    title: textOrNull(raw.title) ?? textOrNull(fallbackTitle),
    kind,
    kind_label: loopKindLabel(kind),
    parent_loop_id: textOrNull(
      raw.parent_loop_item_id ?? raw.parent_loop_id,
    ),
    depth: numberOr(raw.depth, 0),
    ...withStatus(status),
    body: textList(raw.body),
    concurrency,
    concurrency_label: concurrencyLabel(concurrency),
    parallel,
    slice_count: numberOr(raw.slice_count, loopSlices.length),
    done_count: numberOr(raw.done_count, countDone(loopSlices)),
    ever_done_count: numberOr(
      raw.ever_done_count, countEverDone(loopSlices)),
    rework_in_progress_count: numberOr(
      raw.rework_in_progress_count, countReworkInProgress(loopSlices)),
    rework_round: numberOr(raw.rework_round, maxReworkRound(loopSlices)),
    pending_decision_count: numberOr(
      raw.pending_decision_count,
      pendingDecisionCount(loopSlices),
    ),
    cycles: loopCycles,
    slices: loopSlices,
    ...remediationCarrierOf(remediations),
    ...mergeWait(loopSlices, raw),
  });
}

function viewModelFromSlices(
  input: WorkflowSlicesModelInput,
  workflow: WorkflowFallbackInput | null | undefined,
): Omit<WorkflowViewModel, "execution"> {
  const rawSteps = rawWorkflowSteps(workflow);
  const rawById = rawStepIndex(rawSteps);
  const slices = (Array.isArray(input.slices) ? input.slices : [])
    .filter((slice) => Boolean(slice) && typeof slice === "object")
    .map((raw) => {
      const stepId = text(raw.step_id) || text(raw.slice_id);
      return toSliceFromSlicesInput(
        raw,
        rawById.get(stepId) ?? rawById.get(text(raw.slice_id)) ?? null,
      );
    });

  // Defensive: never render loop_body slices as standalone serial steps when
  // both backend loop coordinates and legacy prefixes are unavailable.
  for (const slice of slices) {
    if (!slice.loop_id && slice.slice_kind === "loop_body") {
      slice.loop_id = legacyLoopPrefix(slice.step_id) || "__orphan_loop__";
    }
  }

  const slicesByCycle = new Map<string, WorkflowViewModelSlice[]>();
  for (const slice of slices) {
    const key = cycleIdentity(slice.loop_id, slice.cycle_key);
    const list = slicesByCycle.get(key);
    if (list) list.push(slice);
    else slicesByCycle.set(key, [slice]);
  }

  const cycles = (Array.isArray(input.cycles) ? input.cycles : [])
    .filter((cycle) => Boolean(cycle) && typeof cycle === "object")
    .map((cycle) => {
      const cycleKey = text(cycle.cycle_key);
      let loopId = textOrNull(cycle.loop_item_id ?? cycle.loop_id);
      if (!loopId) {
        // Legacy runtime plan_slices cycles carry no loop coordinate; recover
        // it from the slices grouped under this cycle_key when unambiguous.
        const owners = Array.from(new Set(
          slices.filter((slice) => slice.cycle_key === cycleKey && slice.loop_id)
            .map((slice) => slice.loop_id as string),
        ));
        if (owners.length === 1) loopId = owners[0];
      }
      const cycleSlices = slicesByCycle.get(cycleIdentity(loopId, cycleKey)) ?? [];
      return toCycleFromSlicesInput(cycle, cycleSlices);
    });

  const declaredLoops = (Array.isArray(input.loops) ? input.loops : [])
    .filter((loop) => Boolean(loop) && typeof loop === "object");
  const loops = declaredLoops.map((loop) => {
    const loopId = text(loop.loop_item_id ?? loop.loop_id);
    const loopCycleKeys = textList(loop.cycles);
    const loopCycles = cycles.filter((cycle) => (
      cycle.loop_id
        ? cycle.loop_id === loopId
        : loopCycleKeys.includes(cycle.cycle_key)
    ));
    const loopSlices = slices.filter((slice) => slice.loop_id === loopId);
    return toLoopFromSlicesInput(
      loop, loopSlices, loopCycles,
      rawLoopHeaderTitle(rawSteps, loopId),
    );
  });
  // Legacy/migrated payloads can carry loop coordinates on slices without a
  // matching loops[] entry. Synthesize the loop so its slices stay nested in
  // both the graph and list views instead of disappearing/flattening.
  const declaredLoopIds = new Set(loops.map((loop) => loop.loop_id));
  const derivedLoopIds: string[] = [];
  for (const slice of slices) {
    if (slice.loop_id && !declaredLoopIds.has(slice.loop_id)
        && !derivedLoopIds.includes(slice.loop_id)) {
      derivedLoopIds.push(slice.loop_id);
    }
  }
  for (const loopId of derivedLoopIds) {
    const loopSlices = slices.filter((slice) => slice.loop_id === loopId);
    const loopCycleKeys = Array.from(new Set(loopSlices.map((s) => s.cycle_key)));
    const loopCycles = cycles.filter((cycle) => (
      cycle.loop_id === loopId || loopCycleKeys.includes(cycle.cycle_key)
    ));
    loops.push(toLoopFromSlicesInput(
      { loop_item_id: loopId } as WorkflowSlicesLoopInput,
      loopSlices,
      loopCycles,
      rawLoopHeaderTitle(rawSteps, loopId),
    ));
  }

  const executableSlices = slices.filter(
    (slice) => slice.slice_kind !== "loop_header",
  );
  const status = text(input.aggregate_status)
    || aggregateWorkflowStatus(executableSlices.map((slice) => slice.status));

  return assembleViewModel({
    workflow_id: text(input.workflow_id) || text(workflow?.id),
    task_id: text(input.task_id) || text(workflow?.task_id),
    source: "slices",
    ...withStatus(status),
    done_count: numberOr(input.done_count, countDone(executableSlices)),
    ever_done_count: numberOr(
      input.ever_done_count, countEverDone(executableSlices)),
    total_count: numberOr(input.total_count, executableSlices.length),
    rework_in_progress_count: numberOr(
      input.rework_in_progress_count, countReworkInProgress(slices)),
    pending_decision_count: numberOr(
      input.pending_decision_count,
      pendingDecisionCount(slices),
    ),
    loops,
    cycles,
    standalone: slices.filter(
      (slice) => !slice.loop_id && slice.slice_kind !== "loop_header",
    ),
    ...remediationCarrierOf(hasRemediationFields(input)
      ? normalizeRemediations(input)
      : aggregateRemediations(slices)),
    ...mergeWait(slices, input),
  }, slices, rawSteps);
}

function isDynamicStep(step: WorkflowStepInput): boolean {
  if (step.slice_kind === "loop_header") return false;
  return Boolean(step.source_step_id)
    || step.slice_kind === "loop_body"
    || Boolean(textOrNull(step.loop_item_id ?? step.loop_id));
}

function loopKeyOf(step: WorkflowStepInput): string {
  const explicit = text(step.source_step_id) || text(step.loop_item_id)
    || text(step.loop_id);
  if (explicit) return explicit;
  if (step.slice_kind === "loop_body" || step.slice_kind === "loop_slice") {
    return legacyLoopPrefix(text(step.step_id)) || "__orphan_loop__";
  }
  return "";
}

function lastSegment(stepId: string): string {
  const parts = stepId.split(".");
  return parts[parts.length - 1] || stepId;
}

function toStepSlice(step: WorkflowStepInput): WorkflowViewModelSlice {
  const stepId = text(step.step_id);
  const loopId = textOrNull(loopKeyOf(step));
  const status = text(step.status) || "pending";
  const sliceKind = sliceKindOf({ slice_kind: step.slice_kind, loop_id: loopId });
  const failureState = sliceFailureStateOf(step, status);
  const blockedPredecessor = normalizeBlockedPredecessor(
    step.blocked_predecessor);
  const attentionKind = sliceAttentionKindOf(
    step, failureState, blockedPredecessor);
  return {
    slice_id: stepId,
    step_id: stepId,
    title: textOrNull(step.title),
    role_slug: textOrNull(step.role_slug),
    cycle_key: text(step.cycle_key) || stepId,
    loop_id: loopId,
    body_step_id: textOrNull(step.logical_step_id ?? step.body_step_id),
    slice_kind: sliceKind,
    slice_index: numberOr(step.slice_index, 0),
    ...withStatus(status),
    pending_decision_id: textOrNull(step.pending_decision_id),
    criteria: criteriaOf(step.criteria),
    run_id: textOrNull(step.run_id),
    ready: step.ready === true,
    blocked_reason: textOrNull(step.blocked_reason),
    blocked: isRecord(step.blocked) ? {
      state: textOrNull(step.blocked.state),
      reason: textOrNull(step.blocked.reason),
      objectId: textOrNull(step.blocked.object_id ?? step.blocked.objectId),
      detail: textOrNull(step.blocked.detail),
      evidence: isRecord(step.blocked.evidence) ? step.blocked.evidence : null,
    } : null,
    rework_in_progress: false,
    rework_round: 0,
    last_cause: null,
    rework_count: numberOr(step.rework_count, 0),
    feedback: textOrNull(step.feedback),
    ever_done: isDoneStatus(status),
    failure_reason: textOrNull(step.failure_reason),
    next_retry_at: textOrNull(step.next_retry_at),
    recovery_count: numberOr(step.recovery_count, 0),
    failure_state: failureState,
    attention_kind: attentionKind,
    blocked_predecessor: blockedPredecessor,
    subagent_hint: Boolean(step.subagent_hint),
    // Legacy fallback steps are full WorkflowStep objects from the API; only the
    // legacy row aliases differ, so the structural cast is confined here.
    step: step as WorkflowStep,
    ...remediationCarrierOf(normalizeRemediations(step)),
    ...normalizeWait(step),
  };
}

function legacyCycleTitle(
  first: WorkflowStepInput,
  cycleKey: string,
): string | null {
  const titleParts = (text(first.title) || "").split(" · ");
  const title = (first.slice_kind === "loop_body"
    ? (titleParts[1] || cycleKey)
    : titleParts[0]) || cycleKey || text(first.step_id);
  return textOrNull(title);
}

function toFallbackCycle(
  groupKey: string,
  cycleKey: string,
  steps: WorkflowStepInput[],
): WorkflowViewModelCycle {
  const cycleSlices = steps.map(toStepSlice);
  const status = aggregateWorkflowStatus(
    cycleSlices.map((slice) => slice.status),
  );
  const reworkCount = countReworkInProgress(cycleSlices);
  const failedSlices = cycleSlices.filter((slice) => (
    slice.failure_state === "failed"
    || slice.status === "failed" || slice.status === "rejected"
  ));
  const retryingSlices = cycleSlices.filter((slice) => (
    slice.failure_state === "retrying"
    || slice.attention_kind === "retrying"
  ));
  const laneSlices = cycleSlices.filter((slice) => (
    slice.attention_kind === "lane_queued"
    || Boolean(slice.blocked_predecessor)
  ));
  const activeSlices = cycleSlices.filter((slice) => (
    slice.status === "running" || slice.status === "submitted"
  ));
  const readySlices = cycleSlices.filter((slice) => (
    slice.status === "pending" && slice.ready
  ));
  const failed = failedSlices.length > 0;
  const retrying = retryingSlices.length > 0;
  const laneQueued = laneSlices.length > 0;
  const active = activeSlices.length > 0;
  const reworkInProgress = reworkCount > 0;
  const attentionStates: CycleAttentionKind[] = [];
  if (failed) attentionStates.push("failed");
  if (retrying) attentionStates.push("retrying");
  if (laneQueued) attentionStates.push("lane_queued");
  if (reworkInProgress) attentionStates.push("rework");
  if (active) attentionStates.push("active");
  const attentionKind = attentionStates[0] ?? null;
  return finalizeCycle({
    cycle_key: cycleKey || groupKey,
    title: legacyCycleTitle(steps[0], cycleKey),
    loop_id: null,
    ...withStatus(status),
    slice_count: cycleSlices.length,
    done_count: countDone(cycleSlices),
    ever_done_count: countEverDone(cycleSlices),
    rework_in_progress_count: reworkCount,
    rework_round: maxReworkRound(cycleSlices),
    rework_in_progress: reworkInProgress,
    pending_decision_count: pendingDecisionCount(cycleSlices),
    active,
    attention: attentionKind !== null,
    attention_kind: attentionKind,
    attention_states: attentionStates,
    failed,
    retrying,
    lane_queued: laneQueued,
    failed_slice_count: failedSlices.length,
    retrying_slice_count: retryingSlices.length,
    lane_queued_slice_count: laneSlices.length,
    active_slice_count: activeSlices.length,
    ready_slice_count: readySlices.length,
    ready: readySlices.length > 0,
    failed_slice_ids: failedSlices.map((slice) => slice.step_id),
    retrying_slice_ids: retryingSlices.map((slice) => slice.step_id),
    lane_queued_slice_ids: laneSlices.map((slice) => slice.step_id),
    active_slice_ids: activeSlices.map((slice) => slice.step_id),
    next_retry_at: earliestRetryAt(retryingSlices),
    blocked_predecessors: uniquePredecessors([laneSlices
      .map((slice) => slice.blocked_predecessor)
      .filter((item): item is BlockedPredecessorView => Boolean(item))]),
    phase: null,
    delivers: [],
    acceptance: [],
    entry: [],
    blocked_by: [],
    slices: cycleSlices,
    ...remediationCarrierOf(aggregateRemediations(cycleSlices)),
    ...mergeWait(cycleSlices),
  });
}

function viewModelFromSteps(
  workflow: WorkflowFallbackInput | null | undefined,
): Omit<WorkflowViewModel, "execution"> {
  const rawSteps = rawWorkflowSteps(workflow);
  const steps: WorkflowStepInput[] = rawSteps;

  const loopOrder: string[] = [];
  const loopSteps = new Map<string, WorkflowStepInput[]>();
  for (const step of steps) {
    if (!isDynamicStep(step)) continue;
    const loopId = loopKeyOf(step);
    const list = loopSteps.get(loopId);
    if (list) list.push(step);
    else {
      loopSteps.set(loopId, [step]);
      loopOrder.push(loopId);
    }
  }

  const headerById = new Map<string, WorkflowStepInput>();
  for (const step of steps) {
    if (step.slice_kind === "loop_header") headerById.set(step.step_id, step);
  }
  const knownLoops = new Set(loopOrder);
  const parentOf = new Map<string, string | null>();
  for (const loopId of loopOrder) {
    const parent = headerById.get(loopId)?.parent_slice_id ?? null;
    parentOf.set(loopId, parent && knownLoops.has(parent) ? parent : null);
  }
  const depthOf = (loopId: string): number => {
    let depth = 0;
    let cursor = parentOf.get(loopId) ?? null;
    const seen = new Set<string>();
    while (cursor && !seen.has(cursor)) {
      seen.add(cursor);
      depth += 1;
      cursor = parentOf.get(cursor) ?? null;
    }
    return depth;
  };

  const loops = loopOrder
    .map((loopId) => {
      const sourceSteps = loopSteps.get(loopId) ?? [];
      const cycleOrder: string[] = [];
      const byCycle = new Map<string, WorkflowStepInput[]>();
      for (const step of sourceSteps) {
        const cycleKey = text(step.cycle_key) || text(step.step_id);
        const list = byCycle.get(cycleKey);
        if (list) list.push(step);
        else {
          byCycle.set(cycleKey, [step]);
          cycleOrder.push(cycleKey);
        }
      }
      const cycles = cycleOrder.map((cycleKey) => {
        const cycle = toFallbackCycle(
          `${loopId}::${cycleKey}`,
          cycleKey,
          byCycle.get(cycleKey) ?? [],
        );
        return { ...cycle, loop_id: loopId };
      });
      const loopSlices = cycles.flatMap((cycle) => cycle.slices);
      const body: string[] = [];
      for (const slice of loopSlices) {
        const bodyStep = slice.body_step_id || lastSegment(slice.step_id);
        if (bodyStep && !body.includes(bodyStep)) body.push(bodyStep);
      }
      const status = aggregateWorkflowStatus(
        loopSlices.map((slice) => slice.status),
      );
      const parent = parentOf.get(loopId) ?? null;
      return finalizeLoop({
        loop_id: loopId,
        title: textOrNull(headerById.get(loopId)?.title),
        kind: null,
        kind_label: "",
        parent_loop_id: parent,
        depth: depthOf(loopId),
        ...withStatus(status),
        body,
        concurrency: "serial" as const,
        concurrency_label: concurrencyLabel("serial"),
        parallel: false,
        slice_count: loopSlices.length,
        done_count: countDone(loopSlices),
        ever_done_count: countEverDone(loopSlices),
        rework_in_progress_count: countReworkInProgress(loopSlices),
        rework_round: maxReworkRound(loopSlices),
        pending_decision_count: pendingDecisionCount(loopSlices),
        cycles,
        slices: loopSlices,
        ...remediationCarrierOf(aggregateRemediations(loopSlices)),
        ...mergeWait(loopSlices),
      });
    })
    .sort((a, b) => a.depth - b.depth);

  const standalone = steps
    .filter((step) => !isDynamicStep(step) && !isLoopHeader(step))
    .map(toStepSlice);

  const cycles = loops.flatMap((loop) => loop.cycles);
  const allSlices = loops.flatMap((loop) => loop.slices).concat(standalone);
  const status = text(workflow?.aggregate_status)
    || aggregateWorkflowStatus(allSlices.map((slice) => slice.status));

  return assembleViewModel({
    workflow_id: text(workflow?.id),
    task_id: text(workflow?.task_id),
    source: "steps",
    ...withStatus(status),
    done_count: numberOr(workflow?.done_count, countDone(allSlices)),
    ever_done_count: numberOr(
      workflow?.ever_done_count, countEverDone(allSlices)),
    total_count: numberOr(workflow?.total_count, allSlices.length),
    rework_in_progress_count: countReworkInProgress(allSlices),
    pending_decision_count: pendingDecisionCount(allSlices),
    loops,
    cycles,
    standalone,
    ...remediationCarrierOf(hasRemediationFields(workflow)
      ? normalizeRemediations(workflow)
      : aggregateRemediations(allSlices)),
    ...mergeWait(allSlices, workflow),
  }, allSlices, rawSteps);
}

export interface LoopConcurrencyEntry {
  loop_id: string;
  concurrency: LoopConcurrency;
  label: string;
  parallel: boolean;
}

/** 工作流页用：逐 loop 暴露后端声明的并发方式（并行 cycle 可同时推进）。 */
export function loopConcurrencyEntries(
  view: Pick<WorkflowViewModel, "loops">,
): LoopConcurrencyEntry[] {
  return view.loops.map((loop) => ({
    loop_id: loop.loop_id,
    concurrency: loop.concurrency,
    label: loop.concurrency_label,
    parallel: loop.parallel,
  }));
}

/** 看板用：把每个 slice 的细化准则与所属 cycle 要求并排成一行。 */
export interface SliceCriteriaRow {
  cycle_key: string;
  cycle_title: string | null;
  cycle_entry: string[];
  cycle_acceptance: string[];
  slice_step_id: string;
  slice_title: string | null;
  slice_role: string | null;
  criteria: SliceCriteriaView | null;
}

export function sliceCriteriaRows(
  view: Pick<WorkflowViewModel, "loops" | "standalone">,
): SliceCriteriaRow[] {
  const rows: SliceCriteriaRow[] = [];
  for (const loop of view.loops) {
    for (const cycle of loop.cycles) {
      for (const slice of cycle.slices) {
        rows.push({
          cycle_key: cycle.cycle_key,
          cycle_title: cycle.title,
          cycle_entry: cycle.entry ?? [],
          cycle_acceptance: cycle.acceptance ?? [],
          slice_step_id: slice.step_id,
          slice_title: slice.title,
          slice_role: slice.role_slug,
          criteria: slice.criteria,
        });
      }
    }
  }
  for (const slice of view.standalone) {
    rows.push({
      cycle_key: "",
      cycle_title: null,
      cycle_entry: [],
      cycle_acceptance: [],
      slice_step_id: slice.step_id,
      slice_title: slice.title,
      slice_role: slice.role_slug,
      criteria: slice.criteria,
    });
  }
  return rows;
}

/** 缺失或格式非法的准则记录：只用于提醒，不阻止任何操作。 */
export function missingCriteriaSlices(
  view: Pick<WorkflowViewModel, "loops" | "standalone">,
): SliceCriteriaRow[] {
  return sliceCriteriaRows(view).filter(
    (row) => row.criteria !== null && !row.criteria.present,
  );
}

/**
 * 构建唯一 WorkflowViewModel。
 *
 * - slices read model 有任意 loop/cycle/slice 时以它为唯一数据源；
 * - 否则在模块内部回退 legacy `workflow.steps`；
 * - 缺失字段全部归一化为稳定默认值（false/null/0/空数组）。
 */
export function buildWorkflowViewModel(
  slicesResponse: WorkflowSlicesModelInput | WorkflowSlices | null | undefined,
  workflow: WorkflowFallbackInput | Workflow | null | undefined,
  execution?: WorkflowExecutionInput | null,
): WorkflowViewModel {
  const hasSlicesModel = Boolean(
    slicesResponse
    && ((slicesResponse.slices?.length ?? 0) > 0
      || (slicesResponse.loops?.length ?? 0) > 0
      || (slicesResponse.cycles?.length ?? 0) > 0),
  );
  const primary = hasSlicesModel
    ? viewModelFromSlices(
        slicesResponse as WorkflowSlicesModelInput,
        workflow as WorkflowFallbackInput | null | undefined,
      )
    : viewModelFromSteps(
        workflow as WorkflowFallbackInput | null | undefined,
      );
  return {
    ...primary,
    execution: buildExecutionBoard(execution, primary),
  };
}

// ---------------------------------------------------------------------------


// Public re-exports keep the original `workflowViewModel` import surface.
export * from "./workflowDisplay";
export * from "./workflowExecutionBoard";


// Public re-exports keep the original `workflowViewModel` import surface.
export * from "./workflowViewModelTypes";
export * from "./workflowDisplay";
export * from "./workflowExecutionBoard";
