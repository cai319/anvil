/**
 * Execution 视图选择器（#230）。
 *
 * 只消费 canonical Execution 读模型（``/workflows/{wid}/cycles`` 与
 * ``/workflows/{wid}/execution-slices``）：cycle 用 ``cycle_id`` 标识，
 * ``cycle_key`` 只是可读标签；slice 用 ``slice_id`` 标识，平铺 slice 的
 * cycle 为 null，绝不合成 cycle。
 *
 * Working Set / Evidence / Candidate 在后端 #223/#226 落地前可能缺省；
 * 这里统一归一化为带 ``available=false`` 的占位，UI 不伪造数据。
 * 本模块是纯函数，由 Vitest 直接覆盖，不依赖 React。
 */
import type {
  ExecutionCycle,
  ExecutionCyclesResponse,
  ExecutionSlice,
  ExecutionSlicesResponse,
  ExecutionSummary,
} from "./api/workflows";
import { isDoneStatus } from "./stepProgress";

export const EXEC_CYCLE_TERM = "迭代";
export const EXEC_SLICE_TERM = "块";

export type Tone = "green" | "yellow" | "red" | "gray";

export interface StatusMeta {
  label: string;
  tone: Tone;
}

/** Execution 层可能出现的状态；未知状态原样展示为灰色。 */
export const EXEC_STATUS_META: Record<string, StatusMeta> = {
  pending: { label: "待办", tone: "gray" },
  ready: { label: "就绪", tone: "yellow" },
  running: { label: "进行中", tone: "yellow" },
  submitted: { label: "待审核", tone: "yellow" },
  approved: { label: "已通过", tone: "green" },
  done: { label: "完成", tone: "green" },
  skipped: { label: "跳过", tone: "gray" },
  rejected: { label: "已驳回", tone: "red" },
  failed: { label: "失败", tone: "red" },
  blocked: { label: "阻塞", tone: "red" },
};

const ACTIVE_STATUSES = new Set(["running", "submitted", "rejected", "failed"]);

export function executionStatusMeta(status: unknown): StatusMeta {
  const key = text(status);
  return EXEC_STATUS_META[key] ?? { label: key || "未知", tone: "gray" };
}

export interface WorkingSetView {
  /** 后端已提供版本/绑定时为 true；否则显示占位。 */
  available: boolean;
  version: number | null;
  label: string;
  tone: Tone;
}

export interface EvidenceView {
  available: boolean;
  status: string | null;
  label: string;
  tone: Tone;
}

export interface CandidateView {
  available: boolean;
  ref: string | null;
  status: string | null;
  label: string;
  tone: Tone;
}

export interface SubIssueCard {
  /** Cycle 交付物（sub-issue 卡的 deliverables）。 */
  deliverables: string[];
  /** Cycle 间阻塞；没有阻塞时为空。 */
  blockers: string[];
  hasDeliverables: boolean;
  hasBlockers: boolean;
}

export interface ExecutionSliceView {
  sliceId: string;
  stepId: string | null;
  logicalStepId: string | null;
  cycleId: string | null;
  cycleKey: string | null;
  loopItemId: string | null;
  isEntrySlice: boolean;
  status: string;
  roleSlug: string | null;
  title: string | null;
  sliceKind: string | null;
  sliceIndex: number | null;
  dependsOn: string[];
  cycleBlockedBy: string[];
  workingSet: WorkingSetView;
  evidence: EvidenceView;
  candidate: CandidateView;
}

export interface ExecutionCycleView {
  cycleId: string;
  cycleKey: string | null;
  loopItemId: string | null;
  title: string | null;
  state: string;
  status: string;
  sliceCount: number;
  doneCount: number;
  entrySliceId: string | null;
  entryLogicalStepId: string | null;
  delivers: string[];
  acceptance: string[];
  entry: string[];
  blockedBy: string[];
  splitPlanId: string | null;
  workingSet: WorkingSetView;
  evidence: EvidenceView;
  candidate: CandidateView;
  subIssue: SubIssueCard;
  slices: ExecutionSliceView[];
}

export interface ExecutionLoopView {
  loopItemId: string;
  status: string;
  sliceCount: number;
  doneCount: number;
  cycleCount: number;
}

export type ExecutionPhase = "empty" | "published" | "running" | "done";

export const EXECUTION_PHASE_META: Record<ExecutionPhase, StatusMeta> = {
  empty: { label: "尚无执行实例", tone: "gray" },
  published: { label: "已发布", tone: "green" },
  running: { label: "执行中", tone: "yellow" },
  done: { label: "已完成", tone: "green" },
};

export interface ExecutionBoard {
  workflowId: string;
  cycles: ExecutionCycleView[];
  /** 平铺 Slice（cycle_id=null），不合成 Cycle。 */
  standalone: ExecutionSliceView[];
  /** 有 cycle_id 但本次响应未带出 Cycle 的 Slice（分页/竞态兜底）。 */
  unmatched: ExecutionSliceView[];
  loops: ExecutionLoopView[];
  totalCycles: number;
  totalSlices: number;
  phase: ExecutionPhase;
  phaseLabel: string;
}

function text(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function textOrNull(value: unknown): string | null {
  return text(value) || null;
}

function textList(value: unknown): string[] {
  return Array.isArray(value) ? value.map(text).filter(Boolean) : [];
}

function count(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

function countOrNull(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

/** git:<sha> / artifact:<digest> 等不可变引用只展示短摘要。 */
export function shortRef(ref: string, size = 8): string {
  if (ref.length <= size * 2) return ref;
  const [prefix, value] = ref.includes(":")
    ? [ref.slice(0, ref.indexOf(":") + 1), ref.slice(ref.indexOf(":") + 1)]
    : ["", ref];
  return `${prefix}${value.slice(0, size)}…`;
}

const EVIDENCE_LABELS: Record<string, StatusMeta> = {
  recorded: { label: "验收证据已记录", tone: "green" },
  used_for_release: { label: "证据已用于发布", tone: "green" },
  accepted_for_review: { label: "证据已受理", tone: "green" },
  submitted: { label: "证据待核验", tone: "yellow" },
  invalidated: { label: "证据已失效", tone: "red" },
  rejected: { label: "证据被驳回", tone: "red" },
};

function evidenceView(source: Record<string, unknown>): EvidenceView {
  const status = text(source.acceptance_evidence_status)
    || text(source.evidence_status);
  if (!status) {
    return {
      available: false, status: null,
      label: "暂无验收证据", tone: "gray",
    };
  }
  const meta = EVIDENCE_LABELS[status] ?? { label: status, tone: "gray" as Tone };
  return { available: true, status, label: meta.label, tone: meta.tone };
}

function candidateView(source: Record<string, unknown>): CandidateView {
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

function workingSetView(source: Record<string, unknown>): WorkingSetView {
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

function subIssueCardOf(cycle: Record<string, unknown>,
                        slices: ExecutionSliceView[]): SubIssueCard {
  const deliverables = textList(cycle.delivers);
  const blockers = textList(cycle.blocked_by);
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

function toSliceView(slice: ExecutionSlice): ExecutionSliceView {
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
    workingSet: workingSetView(slice as unknown as Record<string, unknown>),
    evidence: evidenceView(slice as unknown as Record<string, unknown>),
    candidate: candidateView(slice as unknown as Record<string, unknown>),
  };
}

function toCycleView(cycle: ExecutionCycle,
                     slices: ExecutionSliceView[]): ExecutionCycleView {
  const raw = cycle as unknown as Record<string, unknown>;
  const serverDone = countOrNull(cycle.done_count);
  const serverSliceCount = countOrNull(cycle.slice_count);
  const doneCount = serverDone
    ?? slices.filter((slice) => isDoneStatus(slice.status)).length;
  return {
    cycleId: text(cycle.cycle_id),
    cycleKey: textOrNull(cycle.cycle_key),
    loopItemId: textOrNull(cycle.loop_item_id),
    title: textOrNull(cycle.title),
    state: text(cycle.state) || "published",
    status: text(cycle.status) || "pending",
    sliceCount: serverSliceCount ?? slices.length,
    doneCount,
    entrySliceId: textOrNull(cycle.entry_slice_id),
    entryLogicalStepId: textOrNull(cycle.entry_logical_step_id),
    delivers: textList(cycle.delivers),
    acceptance: textList(cycle.acceptance),
    entry: textList(cycle.entry),
    blockedBy: textList(cycle.blocked_by),
    splitPlanId: textOrNull(cycle.split_plan_id),
    workingSet: workingSetView(raw),
    evidence: evidenceView(raw),
    candidate: candidateView(raw),
    subIssue: subIssueCardOf(raw, slices),
    slices,
  };
}

function executionSummary(data: Record<string, unknown>): ExecutionSummary | undefined {
  if (!isRecord(data.summary)) return undefined;
  return {
    done_count: count(data.summary.done_count),
    total_count: count(data.summary.total_count),
    aggregate_status: text(data.summary.aggregate_status) || "pending",
  };
}

/** 宽容解析 cycles 响应；缺字段不影响渲染。 */
export function parseExecutionCycles(payload: unknown): ExecutionCyclesResponse {
  const data = isRecord(payload) ? payload : {};
  const cycles = (Array.isArray(data.cycles) ? data.cycles : [])
    .filter(isRecord) as unknown as ExecutionCycle[];
  const loops = (Array.isArray(data.loops) ? data.loops : [])
    .filter(isRecord) as unknown as ExecutionCyclesResponse["loops"];
  return {
    workflow_id: text(data.workflow_id),
    cycles,
    loops,
    summary: executionSummary(data),
    total: count(data.total) || cycles.length,
    limit: countOrNull(data.limit),
    offset: count(data.offset),
  };
}

/** 宽容解析 execution-slices 响应。 */
export function parseExecutionSlices(payload: unknown): ExecutionSlicesResponse {
  const data = isRecord(payload) ? payload : {};
  const slices = (Array.isArray(data.slices) ? data.slices : [])
    .filter(isRecord) as unknown as ExecutionSlice[];
  return {
    workflow_id: text(data.workflow_id),
    slices,
    summary: executionSummary(data),
    total: count(data.total) || slices.length,
    limit: countOrNull(data.limit),
    offset: count(data.offset),
  };
}

function computePhase(totalCycles: number, totalSlices: number,
                      slices: ExecutionSliceView[]): ExecutionPhase {
  if (totalCycles === 0 && totalSlices === 0) return "empty";
  if (slices.some((slice) => ACTIVE_STATUSES.has(slice.status))) return "running";
  if (slices.length > 0 && slices.every((slice) => isDoneStatus(slice.status))) {
    return "done";
  }
  return "published";
}

function computePhaseFromSummary(summary: ExecutionSummary): ExecutionPhase {
  if (summary.total_count === 0) return "empty";
  if (summary.done_count >= summary.total_count) return "done";
  if (ACTIVE_STATUSES.has(summary.aggregate_status)) return "running";
  return "published";
}

/**
 * 把 cycles 响应与 execution-slices 响应装配成执行看板。
 * Cycle 分组以 ``cycle_id`` 为键；平铺 Slice 永远不进 Cycle。
 */
export function buildExecutionBoard(
  cyclesResponse: ExecutionCyclesResponse | null | undefined,
  slicesResponse: ExecutionSlicesResponse | null | undefined,
): ExecutionBoard {
  const cyclesRaw = cyclesResponse?.cycles ?? [];
  const slicesRaw = slicesResponse?.slices ?? [];
  const slices = slicesRaw.map(toSliceView);

  const byCycle = new Map<string, ExecutionSliceView[]>();
  for (const slice of slices) {
    if (!slice.cycleId) continue;
    const list = byCycle.get(slice.cycleId);
    if (list) list.push(slice);
    else byCycle.set(slice.cycleId, [slice]);
  }

  const cycles = cyclesRaw.map((cycle) => {
    const cycleId = text(cycle.cycle_id);
    return toCycleView(cycle, byCycle.get(cycleId) ?? []);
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
    sliceCount: count(loop.slice_count),
    doneCount: count(loop.done_count),
    cycleCount: count(loop.cycle_count),
  }));

  const summary = slicesResponse?.summary ?? cyclesResponse?.summary;
  const totalSlices = summary?.total_count ?? slices.length;
  const phase = summary
    ? computePhaseFromSummary(summary)
    : computePhase(cycles.length, totalSlices, slices);
  return {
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
  };
}

/** 入口 Slice 徽标：优先用 cycle 声明的 entry_slice_id，退回 Slice 标记。 */
export function isEntrySlice(cycle: ExecutionCycleView,
                             slice: ExecutionSliceView): boolean {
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
  return `${cycle.doneCount}/${cycle.sliceCount} ${EXEC_SLICE_TERM}`;
}
