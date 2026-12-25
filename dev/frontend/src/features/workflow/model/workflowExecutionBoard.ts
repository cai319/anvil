/**
 * Workflow execution board: transforms the canonical /cycles and
 * /execution-slices read models into the shared execution view, enriched with
 * the primary ViewModel's phase/pending-decision/WaitFacts fields.
 */
import type { StatusTone } from "../../../shared/domain/roleStatus";
import type {
  ExecutionCycle,
  ExecutionCyclesResponse,
  ExecutionLoopSummary,
  ExecutionSlice,
  ExecutionSlicesResponse,
  ExecutionSummary,
} from "../api/workflows";
import { isDoneStatus } from "../../../shared/domain/stepProgress";
import { isActiveSliceStatus } from "../../../shared/domain/transitions";
import { SLICE_TERM } from "./sliceModel";
import { isRecord, numberOr, text, textList, textOrNull } from "../../../shared/domain/valueUtils";
import { aggregateWorkflowStatus, normalizeRemediations } from "./workflowDisplay";
import type {
  CandidateView,
  EvidenceView,
  ExecutionBoard,
  ExecutionCycleView,
  ExecutionLoopView,
  ExecutionPhase,
  ExecutionSliceView,
  RemediationRawFields,
  SubIssueCard,
  WorkflowExecutionInput,
  WorkflowStatusMeta,
  WorkflowViewModel,
  WorkflowViewModelCycle,
  WorkflowViewModelSlice,
  WorkingSetView,
} from "./workflowViewModelTypes";


export const EXECUTION_PHASE_META: Record<ExecutionPhase, WorkflowStatusMeta> = {
  empty: { label: "尚无执行实例", tone: "gray" },
  published: { label: "已发布", tone: "green" },
  running: { label: "执行中", tone: "yellow" },
  done: { label: "已完成", tone: "green" },
};

function countOrNull(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function pickRemediationRaw(raw: Record<string, unknown>): RemediationRawFields {
  const count = (value: unknown): number | null => countOrNull(value);
  const list = (value: unknown): string[] => textList(value);
  return {
    evidence_remediation_count: count(raw.evidence_remediation_count),
    evidence_remediation_paused: raw.evidence_remediation_paused === true,
    evidence_remediation_in_progress:
      raw.evidence_remediation_in_progress === true,
    evidence_remediation_round: count(raw.evidence_remediation_round),
    evidence_remediation_strategy: textOrNull(raw.evidence_remediation_strategy),
    evidence_remediation_next_at: textOrNull(raw.evidence_remediation_next_at),
    evidence_remediation_target_slice_ids: list(
      raw.evidence_remediation_target_slice_ids),
    context_remediation_count: count(raw.context_remediation_count),
    context_remediation_paused: raw.context_remediation_paused === true,
    context_remediation_in_progress:
      raw.context_remediation_in_progress === true,
    context_remediation_round: count(raw.context_remediation_round),
    context_remediation_strategy: textOrNull(raw.context_remediation_strategy),
    context_remediation_next_at: textOrNull(raw.context_remediation_next_at),
    context_remediation_target_slice_ids: list(
      raw.context_remediation_target_slice_ids),
  };
}

/** git:<sha> / artifact:<digest> 等不可变引用只展示短摘要。 */
export function shortRef(ref: string, size = 8): string {
  if (ref.length <= size * 2) return ref;
  const [prefix, value] = ref.includes(":")
    ? [ref.slice(0, ref.indexOf(":") + 1), ref.slice(ref.indexOf(":") + 1)]
    : ["", ref];
  return `${prefix}${value.slice(0, size)}…`;
}

const EVIDENCE_LABELS: Record<string, WorkflowStatusMeta> = {
  recorded: { label: "验收证据已记录", tone: "green" },
  used_for_release: { label: "证据已用于发布", tone: "green" },
  accepted_for_review: { label: "证据已受理", tone: "green" },
  submitted: { label: "证据待核验", tone: "yellow" },
  invalidated: { label: "证据已失效", tone: "red" },
  rejected: { label: "证据被驳回", tone: "red" },
};

function recordOf(value: unknown): Record<string, unknown> {
  return isRecord(value) ? value : {};
}

function evidenceView(value: unknown): EvidenceView {
  const source = recordOf(value);
  const status = text(source.acceptance_evidence_status)
    || text(source.evidence_status);
  if (!status) {
    return {
      available: false, status: null,
      label: "暂无验收证据", tone: "gray",
    };
  }
  const meta = EVIDENCE_LABELS[status] ?? { label: status, tone: "gray" as StatusTone };
  return { available: true, status, label: meta.label, tone: meta.tone };
}

function candidateView(value: unknown): CandidateView {
  const source = recordOf(value);
  const ref = textOrNull(source.candidate_version_ref);
  const status = textOrNull(source.candidate_status);
  if (!ref && !status) {
    return {
      available: false, ref: null, status: null,
      label: "候选版本待登记", tone: "gray",
    };
  }
  const label = ref
    ? `候选 ${shortRef(ref)}${status ? ` · ${status}` : ""}`
    : `候选 ${status}`;
  return {
    available: true, ref, status, label,
    tone: status && /reject|invalid|fail/i.test(status) ? "red" : "green",
  };
}

function workingSetView(value: unknown): WorkingSetView {
  const source = recordOf(value);
  const version = countOrNull(source.working_set_version);
  const bound = Boolean(text(source.working_set_id));
  if (version !== null && version > 0) {
    return {
      available: true, version,
      label: `Working Set v${version}`, tone: "green",
    };
  }
  if (bound) {
    return {
      available: true, version: null,
      label: "Working Set 已绑定", tone: "green",
    };
  }
  return {
    available: false, version: null,
    label: "Working Set 未发布", tone: "gray",
  };
}

function subIssueCardOf(
  cycle: unknown,
  slices: ExecutionSliceView[],
): SubIssueCard {
  const record = recordOf(cycle);
  const deliverables = textList(record.delivers);
  const blockers = textList(record.blocked_by);
  if (blockers.length === 0) {
    for (const slice of slices) {
      for (const key of slice.cycleBlockedBy) {
        if (!blockers.includes(key)) blockers.push(key);
      }
    }
  }
  return {
    deliverables,
    blockers,
    hasDeliverables: deliverables.length > 0,
    hasBlockers: blockers.length > 0,
  };
}

function toExecutionSliceView(slice: ExecutionSlice): ExecutionSliceView {
  const blockedSource = isRecord(slice.blocked) ? slice.blocked : null;
  return {
    sliceId: text(slice.slice_id),
    stepId: textOrNull(slice.step_id),
    logicalStepId: textOrNull(slice.logical_step_id),
    cycleId: textOrNull(slice.cycle_id),
    cycleKey: textOrNull(slice.cycle_key),
    loopItemId: textOrNull(slice.loop_item_id),
    isEntrySlice: slice.is_entry_slice === true,
    status: text(slice.status) || "pending",
    roleSlug: textOrNull(slice.role_slug),
    title: textOrNull(slice.title),
    sliceKind: textOrNull(slice.slice_kind),
    sliceIndex: countOrNull(slice.slice_index),
    dependsOn: textList(slice.depends_on),
    cycleBlockedBy: textList(slice.cycle_blocked_by),
    ready: slice.ready === true,
    blockedReason: textOrNull(slice.blocked_reason),
    blocked: blockedSource ? {
      state: textOrNull(blockedSource.state),
      reason: textOrNull(blockedSource.reason),
      objectId: textOrNull(blockedSource.object_id),
      detail: textOrNull(blockedSource.detail),
      evidence: isRecord(blockedSource.evidence)
        ? blockedSource.evidence : null,
    } : null,
    runId: textOrNull(slice.run_id),
    reworkInProgress: slice.rework_in_progress === true
      && (text(slice.status) || "pending") === "pending",
    reworkRound: numberOr(slice.rework_round, 0),
    lastCause: textOrNull(slice.last_cause),
    reworkCount: numberOr(slice.rework_count, 0),
    feedback: textOrNull(slice.feedback),
    everDone: slice.ever_done === true || isDoneStatus(slice.status),
    workingSet: workingSetView(slice),
    evidence: evidenceView(slice),
    candidate: candidateView(slice),
    pendingDecisionId: null,
    waitingForHuman: false,
    waitingReason: null,
    waitingSince: null,
    cyclePhase: null,
    remediations: normalizeRemediations(slice),
  };
}

function toExecutionCycleView(
  cycle: ExecutionCycle,
  slices: ExecutionSliceView[],
): ExecutionCycleView {
  const serverDone = countOrNull(cycle.done_count);
  const serverSliceCount = countOrNull(cycle.slice_count);
  const doneCount = serverDone
    ?? slices.filter((slice) => isDoneStatus(slice.status)).length;
  const reworkCount = countOrNull(cycle.rework_in_progress_count)
    ?? slices.filter((slice) => slice.reworkInProgress).length;
  const everDoneCount = countOrNull(cycle.ever_done_count)
    ?? slices.filter((slice) => slice.everDone).length;
  return {
    cycleId: text(cycle.cycle_id),
    cycleKey: textOrNull(cycle.cycle_key),
    loopItemId: textOrNull(cycle.loop_item_id),
    title: textOrNull(cycle.title),
    state: text(cycle.state) || "published",
    status: text(cycle.status) || "pending",
    sliceCount: serverSliceCount ?? slices.length,
    doneCount,
    everDoneCount,
    reworkInProgressCount: reworkCount,
    reworkRound: countOrNull(cycle.rework_round)
      ?? slices.reduce((top, slice) => Math.max(top, slice.reworkRound), 0),
    reworkInProgress: cycle.rework_in_progress === true || reworkCount > 0,
    entrySliceId: textOrNull(cycle.entry_slice_id),
    entryLogicalStepId: textOrNull(cycle.entry_logical_step_id),
    delivers: textList(cycle.delivers),
    acceptance: textList(cycle.acceptance),
    entry: textList(cycle.entry),
    blockedBy: textList(cycle.blocked_by),
    splitPlanId: textOrNull(cycle.split_plan_id),
    workingSet: workingSetView(cycle),
    evidence: evidenceView(cycle),
    candidate: candidateView(cycle),
    subIssue: subIssueCardOf(cycle, slices),
    slices,
    phase: null,
    pendingDecisionCount: 0,
    waitingForHuman: false,
    waitingReason: null,
    waitingSince: null,
    remediations: normalizeRemediations(cycle),
  };
}

function executionSummary(
  data: Record<string, unknown>,
): ExecutionSummary | undefined {
  if (!isRecord(data.summary)) return undefined;
  return {
    done_count: numberOr(data.summary.done_count, 0),
    ever_done_count: countOrNull(data.summary.ever_done_count),
    total_count: numberOr(data.summary.total_count, 0),
    rework_in_progress_count: countOrNull(data.summary.rework_in_progress_count),
    aggregate_status: text(data.summary.aggregate_status) || "pending",
  };
}

function parseExecutionCycle(raw: Record<string, unknown>): ExecutionCycle | null {
  const cycleId = text(raw.cycle_id);
  if (!cycleId) return null;
  return {
    cycle_id: cycleId,
    cycle_key: textOrNull(raw.cycle_key),
    loop_item_id: textOrNull(raw.loop_item_id),
    title: textOrNull(raw.title),
    state: text(raw.state) || "published",
    status: text(raw.status) || "pending",
    slice_count: numberOr(raw.slice_count, 0),
    done_count: numberOr(raw.done_count, 0),
    ever_done_count: countOrNull(raw.ever_done_count),
    rework_in_progress_count: countOrNull(raw.rework_in_progress_count),
    rework_round: countOrNull(raw.rework_round),
    rework_in_progress: raw.rework_in_progress === true,
    entry_slice_id: textOrNull(raw.entry_slice_id),
    entry_logical_step_id: textOrNull(raw.entry_logical_step_id),
    delivers: textList(raw.delivers),
    acceptance: textList(raw.acceptance),
    entry: textList(raw.entry),
    blocked_by: textList(raw.blocked_by),
    split_plan_id: textOrNull(raw.split_plan_id),
    working_set_id: textOrNull(raw.working_set_id),
    working_set_version: countOrNull(raw.working_set_version),
    evidence_status: textOrNull(raw.evidence_status),
    acceptance_evidence_status: textOrNull(raw.acceptance_evidence_status),
    candidate_version_ref: textOrNull(raw.candidate_version_ref),
    candidate_status: textOrNull(raw.candidate_status),
    ...pickRemediationRaw(raw),
  };
}

function parseExecutionLoop(
  raw: Record<string, unknown>,
): ExecutionLoopSummary | null {
  const loopItemId = text(raw.loop_item_id);
  if (!loopItemId) return null;
  return {
    loop_item_id: loopItemId,
    status: text(raw.status) || "pending",
    slice_count: numberOr(raw.slice_count, 0),
    done_count: numberOr(raw.done_count, 0),
    ever_done_count: countOrNull(raw.ever_done_count),
    rework_in_progress_count: countOrNull(raw.rework_in_progress_count),
    rework_round: countOrNull(raw.rework_round),
    cycle_count: numberOr(raw.cycle_count, 0),
    ...pickRemediationRaw(raw),
  };
}

function parseExecutionSlice(raw: Record<string, unknown>): ExecutionSlice | null {
  const sliceId = text(raw.slice_id);
  if (!sliceId) return null;
  return {
    slice_id: sliceId,
    step_id: textOrNull(raw.step_id),
    logical_step_id: textOrNull(raw.logical_step_id),
    cycle_id: textOrNull(raw.cycle_id),
    cycle_key: textOrNull(raw.cycle_key),
    loop_item_id: textOrNull(raw.loop_item_id),
    is_entry_slice: raw.is_entry_slice === true || raw.is_entry_slice === 1,
    status: text(raw.status) || "pending",
    role_slug: textOrNull(raw.role_slug),
    title: textOrNull(raw.title),
    slice_kind: textOrNull(raw.slice_kind),
    slice_index: countOrNull(raw.slice_index),
    depends_on: textList(raw.depends_on),
    cycle_blocked_by: textList(raw.cycle_blocked_by),
    ready: raw.ready === true,
    blocked_reason: textOrNull(raw.blocked_reason),
    blocked: isRecord(raw.blocked) ? {
      state: textOrNull(raw.blocked.state),
      reason: textOrNull(raw.blocked.reason),
      object_id: textOrNull(raw.blocked.object_id),
      detail: textOrNull(raw.blocked.detail),
      evidence: isRecord(raw.blocked.evidence) ? raw.blocked.evidence : null,
    } : null,
    run_id: textOrNull(raw.run_id),
    lease_id: textOrNull(raw.lease_id),
    recovery_count: numberOr(raw.recovery_count, 0),
    failure_reason: textOrNull(raw.failure_reason),
    next_retry_at: textOrNull(raw.next_retry_at),
    rework_in_progress: raw.rework_in_progress === true,
    rework_round: countOrNull(raw.rework_round),
    last_cause: textOrNull(raw.last_cause),
    rework_count: countOrNull(raw.rework_count),
    feedback: textOrNull(raw.feedback),
    ever_done: raw.ever_done === true,
    working_set_id: textOrNull(raw.working_set_id),
    working_set_version: countOrNull(raw.working_set_version),
    evidence_status: textOrNull(raw.evidence_status),
    acceptance_evidence_status: textOrNull(raw.acceptance_evidence_status),
    candidate_version_ref: textOrNull(raw.candidate_version_ref),
    candidate_status: textOrNull(raw.candidate_status),
    ...pickRemediationRaw(raw),
  };
}

function parseExecutionCycles(payload: unknown): ExecutionCyclesResponse {
  const data = isRecord(payload) ? payload : {};
  const cycles = (Array.isArray(data.cycles) ? data.cycles : [])
    .filter(isRecord)
    .map(parseExecutionCycle)
    .filter((item): item is ExecutionCycle => item !== null);
  const loops = (Array.isArray(data.loops) ? data.loops : [])
    .filter(isRecord)
    .map(parseExecutionLoop)
    .filter((item): item is ExecutionLoopSummary => item !== null);
  return {
    workflow_id: text(data.workflow_id),
    cycles,
    loops,
    summary: executionSummary(data),
    total: numberOr(data.total, 0) || cycles.length,
    limit: countOrNull(data.limit),
    offset: numberOr(data.offset, 0),
  };
}

function parseExecutionSlices(payload: unknown): ExecutionSlicesResponse {
  const data = isRecord(payload) ? payload : {};
  const slices = (Array.isArray(data.slices) ? data.slices : [])
    .filter(isRecord)
    .map(parseExecutionSlice)
    .filter((item): item is ExecutionSlice => item !== null);
  return {
    workflow_id: text(data.workflow_id),
    slices,
    summary: executionSummary(data),
    total: numberOr(data.total, 0) || slices.length,
    limit: countOrNull(data.limit),
    offset: numberOr(data.offset, 0),
  };
}


function computeExecutionPhase(
  totalCycles: number,
  totalSlices: number,
  slices: ExecutionSliceView[],
): ExecutionPhase {
  if (totalCycles === 0 && totalSlices === 0) return "empty";
  const aggregate = aggregateWorkflowStatus(slices.map((slice) => slice.status));
  if (slices.some((slice) => isActiveSliceStatus(slice.status))
    || isActiveSliceStatus(aggregate)) {
    return "running";
  }
  if (slices.length > 0 && slices.every((slice) => isDoneStatus(slice.status))) {
    return "done";
  }
  return "published";
}

function computeExecutionPhaseFromSummary(
  summary: ExecutionSummary,
): ExecutionPhase {
  if (summary.total_count === 0) return "empty";
  if (summary.done_count >= summary.total_count) return "done";
  if (isActiveSliceStatus(summary.aggregate_status)) return "running";
  return "published";
}

function cycleLookup(
  primary: Pick<WorkflowViewModel, "cycles" | "slices">,
) {
  const byLoopKey = new Map<string, WorkflowViewModelCycle>();
  const byKey = new Map<string, WorkflowViewModelCycle | null>();
  for (const cycle of primary.cycles) {
    byLoopKey.set(JSON.stringify([text(cycle.loop_item_id), cycle.cycle_key]), cycle);
    byKey.set(cycle.cycle_key, byKey.has(cycle.cycle_key) ? null : cycle);
  }
  const find = (
    loopItemId: string | null | undefined,
    cycleKey: string | null | undefined,
  ): WorkflowViewModelCycle | null => {
    const key = text(cycleKey);
    const owner = text(loopItemId);
    const exact = byLoopKey.get(JSON.stringify([owner, key]));
    if (exact) return exact;
    const unique = key ? byKey.get(key) : null;
    return owner && unique?.loop_item_id ? null : unique ?? null;
  };
  const sliceById = new Map<string, WorkflowViewModelSlice>();
  for (const slice of primary.slices) {
    sliceById.set(slice.step_id, slice);
    sliceById.set(slice.slice_id, slice);
  }
  return { find, sliceById };
}

function enrichExecutionBoard(
  board: ExecutionBoard,
  primary: Pick<WorkflowViewModel, "cycles" | "slices">,
): ExecutionBoard {
  const { find, sliceById } = cycleLookup(primary);
  const enrichSlice = (
    slice: ExecutionSliceView,
    fallbackCycle?: WorkflowViewModelCycle | null,
  ): ExecutionSliceView => {
    const primarySlice = sliceById.get(slice.sliceId)
      ?? (slice.stepId ? sliceById.get(slice.stepId) : undefined);
    const primaryCycle = find(slice.loopItemId, slice.cycleKey)
      ?? fallbackCycle
      ?? (primarySlice ? find(primarySlice.loop_item_id, primarySlice.cycle_key) : null);
    const waitSource = primarySlice ?? primaryCycle;
    return {
      ...slice,
      subagentHint: primarySlice?.subagent_hint,
      runWait: slice.runId && primarySlice?.run_id === slice.runId
        ? primarySlice.runWait : undefined,
      pendingDecisionId: primarySlice?.pending_decision_id ?? null,
      waitingForHuman: waitSource?.waiting_for_human ?? false,
      waitingReason: waitSource?.waiting_reason ?? null,
      waitingSince: waitSource?.waiting_since ?? null,
      cyclePhase: primaryCycle?.phase ?? null,
      reworkInProgress: primarySlice
        ? primarySlice.rework_in_progress
        : slice.reworkInProgress,
      reworkRound: primarySlice
        ? primarySlice.rework_round
        : slice.reworkRound,
      lastCause: primarySlice ? primarySlice.last_cause : slice.lastCause,
      reworkCount: primarySlice ? primarySlice.rework_count : slice.reworkCount,
      feedback: primarySlice ? primarySlice.feedback : slice.feedback,
      everDone: primarySlice ? primarySlice.ever_done : slice.everDone,
      remediations: primarySlice && primarySlice.remediations.length > 0
        ? primarySlice.remediations
        : slice.remediations,
    };
  };
  const cycles = board.cycles.map((cycle) => {
    const primaryCycle = find(cycle.loopItemId, cycle.cycleKey);
    return {
      ...cycle,
      phase: primaryCycle?.phase ?? null,
      everDoneCount: primaryCycle?.ever_done_count ?? cycle.everDoneCount,
      reworkInProgressCount: primaryCycle?.rework_in_progress_count
        ?? cycle.reworkInProgressCount,
      reworkRound: primaryCycle?.rework_round ?? cycle.reworkRound,
      reworkInProgress: primaryCycle?.rework_in_progress
        ?? cycle.reworkInProgress,
      pendingDecisionCount: primaryCycle?.pending_decision_count ?? 0,
      waitingForHuman: primaryCycle?.waiting_for_human ?? false,
      waitingReason: primaryCycle?.waiting_reason ?? null,
      waitingSince: primaryCycle?.waiting_since ?? null,
      remediations: primaryCycle && primaryCycle.remediations.length > 0
        ? primaryCycle.remediations
        : cycle.remediations,
      slices: cycle.slices.map((slice) => enrichSlice(slice, primaryCycle)),
    };
  });
  return {
    ...board,
    cycles,
    standalone: board.standalone.map((slice) => enrichSlice(slice)),
    unmatched: board.unmatched.map((slice) => enrichSlice(slice)),
  };
}

export function buildExecutionBoard(
  input: WorkflowExecutionInput | null | undefined,
  primary: Pick<WorkflowViewModel, "cycles" | "slices">,
): ExecutionBoard {
  const cyclesResponse = input?.cycles == null
    ? null : parseExecutionCycles(input.cycles);
  const slicesResponse = input?.slices == null
    ? null : parseExecutionSlices(input.slices);
  const cyclesRaw = cyclesResponse?.cycles ?? [];
  const slicesRaw = slicesResponse?.slices ?? [];
  const slices = slicesRaw.map(toExecutionSliceView);

  const byCycle = new Map<string, ExecutionSliceView[]>();
  for (const slice of slices) {
    if (!slice.cycleId) continue;
    const list = byCycle.get(slice.cycleId);
    if (list) list.push(slice);
    else byCycle.set(slice.cycleId, [slice]);
  }
  const cycles = cyclesRaw.map((cycle) => {
    const cycleId = text(cycle.cycle_id);
    return toExecutionCycleView(cycle, byCycle.get(cycleId) ?? []);
  });
  const known = new Set(cycles.map((cycle) => cycle.cycleId));
  const standalone: ExecutionSliceView[] = [];
  const unmatched: ExecutionSliceView[] = [];
  for (const slice of slices) {
    if (!slice.cycleId) standalone.push(slice);
    else if (!known.has(slice.cycleId)) unmatched.push(slice);
  }
  const loops: ExecutionLoopView[] = (cyclesResponse?.loops ?? []).map((loop) => ({
    loopItemId: text(loop.loop_item_id),
    status: text(loop.status) || "pending",
    sliceCount: numberOr(loop.slice_count, 0),
    doneCount: numberOr(loop.done_count, 0),
    everDoneCount: numberOr(loop.ever_done_count, 0),
    reworkInProgressCount: numberOr(loop.rework_in_progress_count, 0),
    reworkRound: numberOr(loop.rework_round, 0),
    cycleCount: numberOr(loop.cycle_count, 0),
    remediations: normalizeRemediations(loop),
  }));
  const summary = slicesResponse?.summary ?? cyclesResponse?.summary;
  const totalSlices = summary?.total_count ?? slices.length;
  const phase = summary
    ? computeExecutionPhaseFromSummary(summary)
    : computeExecutionPhase(cycles.length, totalSlices, slices);
  return enrichExecutionBoard({
    workflowId: text(cyclesResponse?.workflow_id)
      || text(slicesResponse?.workflow_id),
    cycles,
    standalone,
    unmatched,
    loops,
    totalCycles: cycles.length,
    totalSlices,
    phase,
    phaseLabel: EXECUTION_PHASE_META[phase].label,
  }, primary);
}

/** 入口 Slice 徽标：优先用 cycle 声明的 entry_slice_id，退回 Slice 标记。 */
export function isEntrySlice(
  cycle: ExecutionCycleView,
  slice: ExecutionSliceView,
): boolean {
  if (slice.isEntrySlice) return true;
  return Boolean(cycle.entrySliceId && cycle.entrySliceId === slice.sliceId);
}

/** 入口 Slice 的显示名：logical_step_id 优先，其次 slice_id。 */
export function entrySliceLabel(cycle: ExecutionCycleView): string {
  if (cycle.entryLogicalStepId) return cycle.entryLogicalStepId;
  if (cycle.entrySliceId) return shortRef(cycle.entrySliceId, 10);
  return "未声明";
}

/** Cycle 卡标题：cycle_key + title，身份另在 mono 中显示。 */
export function cycleCardTitle(cycle: ExecutionCycleView): string {
  const key = cycle.cycleKey || shortRef(cycle.cycleId, 10);
  return cycle.title && cycle.title !== cycle.cycleKey
    ? `${key} · ${cycle.title}`
    : key;
}

/** Slice 卡标题：logical_step_id 优先，其次 slice_id。 */
export function sliceCardTitle(slice: ExecutionSliceView): string {
  return slice.logicalStepId || slice.title || shortRef(slice.sliceId, 12);
}

export function sliceProgress(cycle: ExecutionCycleView): string {
  return `${cycle.doneCount}/${cycle.sliceCount} ${SLICE_TERM}`;
}
