import type { Schemas } from "../api/http";

type Task = Required<Schemas["TaskOut"]>;
type RoleRuntimeStatus = Required<Schemas["RoleRuntimeStatusOut"]>;
import type { RunStatus, TaskRoleState, WorkflowStepStatus } from "../../generated/statusVocabulary";
import { isDoneStatus } from "./stepProgress";

/** 五色语义：橙=处理中，黄=等人工，红=需关注，绿=空闲/成功，灰=未开始/未参与/已结束。 */
export type StatusTone = "orange" | "yellow" | "red" | "green" | "gray";

/**
 * tone → 颜色变量的唯一来源。
 * 组件、图谱和徽标只消费这里，不再各自维护色表；具体色值由 tokens.css 定义。
 */
export const TONE_COLOR: Record<StatusTone, string> = {
  orange: "var(--tone-orange)",
  yellow: "var(--tone-yellow)",
  red: "var(--tone-red)",
  green: "var(--tone-green)",
  gray: "var(--tone-gray)",
};

export const TONE_BG: Record<StatusTone, string> = {
  orange: "var(--tone-orange-bg)",
  yellow: "var(--tone-yellow-bg)",
  red: "var(--tone-red-bg)",
  green: "var(--tone-green-bg)",
  gray: "var(--tone-gray-bg)",
};

export interface RoleStatus {
  marker?: string;
  key: string;
  label: string;
  tone: StatusTone;
  detail: string;
  title: string;
  queued: number;
  workingHere: boolean;
  busyElsewhere: boolean;
  busyOtherCycle?: boolean;
  workingCycleKey?: string | null;
  workingStepId?: string | null;
}

type RoleStatusBase = Pick<
  RoleStatus,
  "queued" | "workingHere" | "busyElsewhere"
> & Partial<Pick<RoleStatus, "busyOtherCycle" | "workingCycleKey" | "workingStepId">>;

interface WorkflowRoleStep {
  step_id?: string | null;
  role_slug?: string | null;
  status?: string | null;
  cycle_key?: string | null;
  recovery_count?: number | null;
  next_retry_at?: string | null;
  failure_reason?: string | null;
}

interface WorkflowRoleInput {
  status: string;
  steps: ReadonlyArray<WorkflowRoleStep>;
}

interface WorkflowRoleSignal {
  hasSteps: boolean;
  failed: boolean;
  rejected: boolean;
  retryWait: boolean;
  running: boolean;
  submitted: boolean;
  pending: boolean;
  allDone: boolean;
  /** 决策步骤返工耗尽：步骤是 failed，但等的是人工决定，不是 agent 失败。 */
  needsHuman: boolean;
}

function workflowRoleSignal(
  workflow: WorkflowRoleInput | null | undefined,
  role: string,
  sliceKey?: string | null,
  sliceId?: string | null,
): WorkflowRoleSignal {
  const steps = (workflow?.steps ?? []).filter((s) => s.role_slug === role
    && (sliceId === undefined || s.step_id === sliceId)
    && (sliceKey === undefined
      || (s.cycle_key ?? null) === (sliceKey ?? null)));
  return {
    hasSteps: steps.length > 0,
    failed: steps.some((s) => s.status === "failed"),
    rejected: steps.some((s) => s.status === "rejected"),
    retryWait: steps.some((s) => s.status === "pending"
      && ((s.recovery_count ?? 0) > 0 || Boolean(s.next_retry_at))),
    running: steps.some((s) => s.status === "running"),
    submitted: steps.some((s) => s.status === "submitted"),
    pending: steps.some((s) => s.status === "pending"),
    needsHuman: steps.some((s) => s.status === "failed"
      && s.failure_reason === "rework_exhausted"),
    allDone: steps.length > 0
      && steps.every((s) => isDoneStatus(s.status)),
  };
}

type TaskRoleTaskRef = Pick<Task, "id" | "status"> & {
  role_claims?: Task["role_claims"] | null;
};

interface TaskRoleStateInput {
  task: TaskRoleTaskRef;
  role: string;
  runtime?: RoleRuntimeStatus;
  workflow?: WorkflowRoleInput | null;
  /** 当前任务 + 它的委派/派遣子任务；排队和上下文按这个集合归属。 */
  relatedTaskIds?: string[];
  sliceKey?: string | null;
  /** Focused Cycle: only work matching this cycle is `working`. */
  focusCycleKey?: string | null;
  /** Focused Slice identity (step id); wins over cycle when evidence exists. */
  focusSliceId?: string | null;
  runStatus?: RunStatus | null;
  returnPending?: boolean;
}

function runtimeAddress(
  runtime: RoleRuntimeStatus | undefined,
  workflow: WorkflowRoleInput | null | undefined,
): { cycle: string | null; sliceId: string | null; stepId: string | null } {
  const stepId = runtime?.current_step_id ?? null;
  const step = stepId
    ? (workflow?.steps ?? []).find((s) => s.step_id === stepId)
    : undefined;
  const cycle = runtime?.current_cycle_key
    ?? runtime?.context_cycle_key
    ?? step?.cycle_key
    ?? null;
  return { cycle: cycle ?? null, sliceId: stepId, stepId };
}

function taskQueueCount(runtime: RoleRuntimeStatus | undefined, related: Set<string>): number {
  const byTask = runtime?.queue_tasks?.filter((q) => related.has(q.id)) ?? [];
  if (byTask.length > 0) {
    return byTask.reduce((sum, q) => sum + Math.max(0, q.count || 0), 0);
  }
  return (runtime?.queue_contexts ?? [])
    .filter((q) => q.task_id && related.has(q.task_id))
    .reduce((sum, q) => sum + Math.max(0, q.count || 0), 0);
}

/**
 * 任务内角色状态：回答“角色是否投入当前任务/切片/子任务”。
 * claim/task 状态只作为无运行时信息时的兜底，不能让 released 覆盖正在执行。
 */
export function taskRoleState(input: TaskRoleStateInput): RoleStatus {
  const {
    task, role, runtime, workflow, sliceKey, runStatus, returnPending = false,
    focusCycleKey, focusSliceId,
  } = input;
  const related = new Set([task.id, ...(input.relatedTaskIds ?? [])]);
  const claim = task.role_claims?.find((c) => c.role_slug === role);
  const wf = workflowRoleSignal(workflow, role, sliceKey, focusSliceId);

  const busy = Boolean(runtime?.alive && runtime.status === "busy");
  const busyTaskId = runtime?.current_task_id ?? null;
  const busySameTask = Boolean(busy && busyTaskId && related.has(busyTaskId));
  const contextHere = Boolean(
    runtime?.alive && runtime.context_task_id && related.has(runtime.context_task_id)
      && wf.running,
  );
  const address = runtimeAddress(runtime, workflow);
  const focusActive = focusCycleKey !== undefined || focusSliceId !== undefined;
  let matchesFocus = true;
  if (focusActive) {
    if (focusSliceId !== undefined && focusSliceId !== null) {
      const hasSliceEvidence = Boolean(address.sliceId || address.stepId);
      if (hasSliceEvidence) {
        matchesFocus = focusSliceId === address.sliceId
          || focusSliceId === address.stepId;
      } else if (focusCycleKey === undefined) {
        matchesFocus = false;
      } else {
        matchesFocus = (address.cycle ?? null) === (focusCycleKey ?? null);
      }
    } else {
      matchesFocus = (address.cycle ?? null) === (focusCycleKey ?? null);
    }
  }
  const workingHere = Boolean((busySameTask || contextHere) && matchesFocus);
  const busyOtherCycle = Boolean(focusActive && busySameTask && !matchesFocus);
  const busyElsewhere = Boolean(busy && busyTaskId && !related.has(busyTaskId));
  const queued = taskQueueCount(runtime, related);
  const activeOnTask = busySameTask || contextHere;
  const workingCycleKey = activeOnTask ? address.cycle : null;
  const workingStepId = activeOnTask ? address.stepId : null;
  const hasContext = Boolean(
    runtime?.contexts?.some((c) => c.task_id && related.has(c.task_id) && c.has_session),
  );

  const taskClosed = task.status === "closed" || workflow?.status === "terminated";
  const taskDone = task.status === "done";
  const taskInReview = task.status === "in_review";
  const runFailed = runStatus === "failed";
  const runWaiting = runStatus === "submitted" || runStatus === "reviewing";
  const failed = runFailed || wf.failed || wf.rejected;
  const waitingHuman = taskInReview || runWaiting || wf.submitted;
  const allDone = taskDone || claim?.status === "approved" || wf.allDone;
  const released = claim?.status === "released";
  const pending = claim?.status === "pending"
    || (wf.hasSteps && !wf.running && !wf.submitted && !failureSignal(wf) && !wf.allDone);

  const base: RoleStatusBase = {
    queued,
    workingHere,
    busyElsewhere,
    busyOtherCycle,
    workingCycleKey,
    workingStepId,
  };

  let key: TaskRoleState;
  if (workingHere) key = "working";
  else if (busyOtherCycle) key = "busy_other_cycle";
  else if (taskClosed) key = "closed";
  else if (taskDone) key = "done";
  else if (wf.needsHuman) key = "waiting_human";
  else if (failed) key = wf.rejected && !wf.failed ? "rework" : "failed";
  else if (queued > 0) key = "queued";
  else if (wf.retryWait) key = "retry";
  else if (waitingHuman) key = "waiting_human";
  else if (allDone) key = "done";
  else if (busyElsewhere && queued === 0) key = "not_involved";
  else if (released) key = "released";
  else if (returnPending) key = "return_pending";
  else if (hasContext && !busyElsewhere) key = "idle";
  else if (pending) key = "todo";
  else key = "not_involved";

  return statusByKey(key, base, {
    queued,
    currentStepId: workingStepId,
    busyElsewhere,
    workingCycleKey,
    workingStepId,
  });
}

function failureSignal(wf: WorkflowRoleSignal): boolean {
  return wf.failed || wf.rejected;
}

function make(
  key: string,
  label: string,
  tone: StatusTone,
  detail: string,
  base: RoleStatusBase,
): RoleStatus {
  return {
    key, label, tone, detail,
    title: `${label} · ${detail}`,
    ...base,
  };
}

/** 生成词表之外的纯前端过渡态（加载/切换/离线）。 */
type LocalRoleStateKey = "loading" | "switching" | "suspended" | "offline";
type RoleStatusKey = TaskRoleState | LocalRoleStateKey;

/** 状态 key → 展示文案；服务端推导与前端 fallback 共用。 */
function statusWithAddress(
  prefix: string,
  cycleKey?: string | null,
  stepId?: string | null,
): string {
  const parts = [prefix];
  if (cycleKey) parts.push(`迭代 ${cycleKey}`);
  if (stepId) parts.push(`步骤 ${stepId}`);
  return parts.join(" · ");
}

function statusByKey(
  key: RoleStatusKey,
  base: RoleStatusBase,
  opts: {
    queued?: number;
    currentStepId?: string | null;
    busyElsewhere?: boolean;
    workingCycleKey?: string | null;
    workingStepId?: string | null;
  } = {},
): RoleStatus {
  const queued = opts.queued ?? base.queued;
  const cycleKey = opts.workingCycleKey ?? base.workingCycleKey ?? null;
  const stepId = opts.workingStepId ?? base.workingStepId ?? opts.currentStepId ?? null;
  switch (key) {
    case "working":
      return make("working", "进行中", "orange",
        statusWithAddress("正在本任务工作", cycleKey, stepId), base);
    case "busy_other_cycle":
      return make("busy_other_cycle", "在其它迭代执行", "orange",
        statusWithAddress("在其它迭代执行", cycleKey, stepId), base);
    case "closed":
      return make("closed", "已终止", "gray", "任务已终止", base);
    case "done":
      return make("done", "完成", "green", "本任务工作已完成", base);
    case "rework":
      return make("rework", "返工", "red", "本任务步骤被驳回，等待返工", base);
    case "failed":
      return make("failed", "失败", "red", "本任务 run/步骤失败，需要处理", base);
    case "queued":
      return make("queued", "排队中", "red",
        `本任务有待处理队列 ${queued} 条；包括 @、委派、指派、派遣和回复`, base);
    case "retry":
      return make("retry", "等待重试", "red", "本任务步骤等待自动恢复重试", base);
    case "waiting_human":
      return make("waiting_human", "等待人工", "yellow", "等待人工评审/确认", base);
    case "released":
      return make("released", "已释放", "gray", "已释放任务认领", base);
    case "return_pending":
      return make("return_pending", "等待回切", "orange", "等待派遣任务回切原迭代", base);
    case "idle":
      return make("idle", "空闲", "green", "空闲 · 本任务上下文已保留", base);
    case "todo":
      return make("todo", "待办", "gray", "待办 · 尚未开始", base);
    case "loading":
      return make("loading", "加载中", "gray", "状态加载中…", base);
    case "switching":
      return make("switching", "切换上下文", "orange", "正在切换到本任务…", base);
    case "not_involved":
      return make("not_involved", "未参与", "gray",
        opts.busyElsewhere
          ? "正在其他任务工作；本任务没有排队"
          : "本任务没有该角色的活跃上下文",
        base);
    default:
      return make(key, key, "gray", "状态未知", base);
  }
}

interface ServerRoleStateInput {
  state: TaskRoleState;
  queued: number;
  working_here: boolean;
  busy_elsewhere: boolean;
  busy_other_cycle?: boolean;
  working_cycle_key?: string | null;
  current_cycle_key?: string | null;
  working_step_id?: string | null;
  currentStepId?: string | null;
}

interface RoleLiveStateFields {
  key?: string | null;
  workingCycleKey?: string | null;
  workingStepId?: string | null;
}

interface RoleLiveServerStateFields {
  working_cycle_key?: string | null;
  current_cycle_key?: string | null;
  working_step_id?: string | null;
}

interface RoleLiveRuntimeFields {
  current_cycle_key?: string | null;
  current_step_id?: string | null;
}

/**
 * Resolve the real working Cycle/Step for a role live row.
 * Server state wins over stale runtime context slots; both task-detail and
 * RoleSessions consume this single projection.
 */
export function roleLiveIdentity(input: {
  state: RoleLiveStateFields;
  serverState?: RoleLiveServerStateFields | null;
  runtime?: RoleLiveRuntimeFields | null;
}): { workingCycle: string | null; workingStep: string | null } {
  return {
    workingCycle: input.state.workingCycleKey
      ?? input.serverState?.working_cycle_key
      ?? input.serverState?.current_cycle_key
      ?? input.runtime?.current_cycle_key
      ?? null,
    workingStep: input.state.workingStepId
      ?? input.serverState?.working_step_id
      ?? input.runtime?.current_step_id
      ?? null,
  };
}

/** Append the live Cycle/Step identity to a working/busy-other-cycle detail. */
export function roleLiveDetail(input: {
  detail: string;
  state: RoleLiveStateFields;
  serverState?: RoleLiveServerStateFields | null;
  runtime?: RoleLiveRuntimeFields | null;
  cycleTerm?: string;
}): string {
  const { detail, state, cycleTerm = "迭代" } = input;
  let out = detail;
  if (state.key !== "working" && state.key !== "busy_other_cycle") {
    return out;
  }
  const { workingCycle, workingStep } = roleLiveIdentity(input);
  if (workingCycle && !out.includes(`${cycleTerm} ${workingCycle}`)) {
    out += ` · ${cycleTerm} ${workingCycle}`;
  }
  if (workingStep && !out.includes(`步骤 ${workingStep}`)) {
    out += ` · 步骤 ${workingStep}`;
  }
  return out;
}

/** 服务端 role-state 的展示映射：只做 label/tone/detail，不重新推导状态。 */
export function roleStatusFromServer(input: ServerRoleStateInput): RoleStatus {
  const cycleKey = input.working_cycle_key ?? input.current_cycle_key ?? null;
  const stepId = input.working_step_id ?? input.currentStepId ?? null;
  return statusByKey(
    input.state,
    {
      queued: input.queued,
      workingHere: input.working_here,
      busyElsewhere: input.busy_elsewhere,
      busyOtherCycle: input.busy_other_cycle ?? input.state === "busy_other_cycle",
      workingCycleKey: cycleKey,
      workingStepId: stepId,
    },
    {
      queued: input.queued,
      currentStepId: stepId,
      busyElsewhere: input.busy_elsewhere,
      workingCycleKey: cycleKey,
      workingStepId: stepId,
    },
  );
}

interface GlobalRoleStateInput {
  runtime?: RoleRuntimeStatus;
  latestRunStatus?: RunStatus | null;
}

/** 全局角色状态：回答“角色整体上现在是否在工作”。 */
export function globalRoleState(input: GlobalRoleStateInput): RoleStatus {
  const { runtime, latestRunStatus } = input;
  const busy = Boolean(runtime?.alive && runtime.status === "busy");
  const queue = Math.max(0, runtime?.queue_len ?? 0);
  const failed = latestRunStatus === "failed";
  const waitingHuman = latestRunStatus === "submitted" || latestRunStatus === "reviewing";
  const runActive = latestRunStatus === "created" || latestRunStatus === "projecting"
    || latestRunStatus === "running";
  const hasContext = Boolean(runtime?.contexts?.some((c) => c.has_session));
  const base = { queued: queue, workingHere: busy, busyElsewhere: false };

  // runtime 尚未加载时，用当前 run 作为过渡证据，避免活跃会话先闪成灰色。
  if (!runtime && runActive) {
    return make("working", "进行中", "orange", "正在处理当前会话", base);
  }
  if (busy) {
    const task = runtime?.current_task?.title ?? runtime?.current_task_id;
    return make("working", "进行中", "orange",
      task ? `正在处理「${task}」` : "正在处理系统任务", base);
  }
  if (runtime?.switching) {
    return make("switching", "切换上下文", "orange", "正在切换任务上下文", base);
  }
  if (failed) {
    return make("failed", "失败", "red", "最近一次 run 失败", base);
  }
  if (queue > 0) {
    return make("queued", "排队中", "red",
      `有 ${queue} 条待处理队列；包括 @、委派、指派、派遣和回复`, base);
  }
  if (waitingHuman) {
    return make("waiting_human", "等待人工", "yellow", "等待人工评审/确认", base);
  }
  if (runtime?.alive) {
    return make("idle", "空闲", "green", "空闲 · 可安排任务", base);
  }
  if (hasContext) {
    return make("suspended", "等待唤醒", "gray", "进程已退出，上下文仍保留", base);
  }
  return make("offline", "未运行", "gray", "进程已退出且无上下文", base);
}

/** workflow step 的 tone；供 slice 圆点/节点和兼容旧状态类使用。 */
export function workflowStepTone(status: WorkflowStepStatus): StatusTone {
  switch (status) {
    case "running": return "orange";
    case "submitted": return "yellow";
    case "approved": return "green";
    case "rejected":
    case "failed": return "red";
    default: return "gray";
  }
}

/** 兼容旧组件传入的状态字符串；新代码直接用 tone。 */
export function legacyStatusTone(status?: string | null): StatusTone | undefined {
  if (!status) return undefined;
  if (status === "orange" || status === "yellow" || status === "red"
      || status === "green" || status === "gray") {
    return status;
  }
  switch (status) {
    case "working":
    case "running":
    case "projecting":
    case "in_progress":
      return "orange";
    case "submitted":
    case "in_review":
    case "reviewing":
      return "yellow";
    case "queued":
    case "busy":
    case "failed":
    case "error":
    case "rejected":
      return "red";
    case "approved":
    case "completed":
    case "done":
    case "idle":
      return "green";
    case "pending":
    case "released":
    case "closed":
    case "abandoned":
    case "suspended":
      return "gray";
    default:
      return "gray";
  }
}
