import type {
  Role,
  RoleRuntimeStatus,
  RunSummary,
  Task,
  TaskDispatch,
  TaskRoleState,
  WorkflowHeaderInput,
} from "../../../app/api";
import { roleStatusFromServer, taskRoleState } from "../../../shared/domain/roleStatus";
import { CYCLE_TERM } from "../../workflow/model/sliceModel";
import type { TaskRoleLive } from "./taskDetailModels";

export interface TaskRoleLiveInput {
  task: Task;
  slug: string;
  runtime: RoleRuntimeStatus | undefined;
  workflow: WorkflowHeaderInput | null;
  relatedTaskIds: string[];
  runs: readonly RunSummary[];
  dispatches: readonly TaskDispatch[];
  roleStates: Record<string, TaskRoleState>;
  roles: readonly Role[];
}

/**
 * Project one role's live state for the task side panel.
 *
 * Pure projection over runtime, runs, claims, role states and related task ids;
 * the task-detail controller only supplies current data.
 */
export function buildTaskRoleLive(input: TaskRoleLiveInput): TaskRoleLive {
  const {
    task, slug, runtime: rt, workflow: workflowHeader, relatedTaskIds,
    runs, dispatches, roleStates, roles,
  } = input;
  const ctxList = (rt?.contexts ?? []).filter((c) => c.task_id === task.id);
  const ctxHere = ctxList.find(
    (c) => c.context_key && rt?.context_key && c.context_key === rt.context_key,
  ) ?? ctxList.find(
    (c) => (c.cycle_key ?? null) === (rt?.context_cycle_key ?? null),
  ) ?? ctxList[0];
  const wfSlice = ctxList.length
    ? (ctxHere?.cycle_key ?? rt?.context_cycle_key ?? null)
    : undefined;
  // 优先展示角色此刻真正执行的 run；排队/尚未投递的新 run 只有启动头。
  const currentRun = rt?.current_run_id && rt.current_task_id === task.id
    ? runs.find((run) => run.id === rt.current_run_id)
    : undefined;
  const latestRun = currentRun
    ?? runs
      .filter((run) => run.role_slug === slug
        && (ctxList.length === 0
          || (run.cycle_key ?? null) === (wfSlice ?? null)))
      .sort((a, b) => String(b.started_at ?? "").localeCompare(String(a.started_at ?? "")))[0]
    ?? runs
      .filter((run) => run.role_slug === slug)
      .sort((a, b) => String(b.started_at ?? "").localeCompare(String(a.started_at ?? "")))[0];
  const returnPending = dispatches.some(
    (dispatch) => dispatch.target_role === slug
      && (dispatch.status === "return_ready" || dispatch.status === "returning"));
  const serverState = roleStates[slug];
  let state = serverState
    ? roleStatusFromServer({
      ...serverState,
      currentStepId: rt?.current_step_id,
    })
    : taskRoleState({
      task,
      role: slug,
      runtime: rt,
      workflow: workflowHeader,
      relatedTaskIds,
      sliceKey: wfSlice,
      runStatus: latestRun?.status ?? null,
      returnPending,
    });
  if (!rt) {
    state = {
      ...state, key: "loading", label: "加载中", tone: "gray",
      detail: "状态加载中…", title: "加载中 · 状态加载中…",
    };
  } else if (rt.switching && (state.workingHere || state.queued > 0)) {
    state = {
      ...state, key: "switching", label: "切换上下文", tone: "orange",
      detail: "正在切换到本任务…", title: "切换上下文 · 正在切换到本任务…",
    };
  }
  const display = roles.find((role) => role.slug === slug)?.display_name ?? slug;
  let detail = state.detail;
  // Show the role's real working cycle/step, never a stale focus/context slot.
  const workingCycle = state.workingCycleKey
    ?? serverState?.working_cycle_key
    ?? serverState?.current_cycle_key
    ?? rt?.current_cycle_key
    ?? null;
  const workingStep = state.workingStepId
    ?? serverState?.working_step_id
    ?? rt?.current_step_id
    ?? null;
  if (state.key === "working" || state.key === "busy_other_cycle") {
    if (workingCycle && !detail.includes(`${CYCLE_TERM} ${workingCycle}`)) {
      detail += ` · ${CYCLE_TERM} ${workingCycle}`;
    }
    if (workingStep && !detail.includes(`步骤 ${workingStep}`)) {
      detail += ` · 步骤 ${workingStep}`;
    }
  } else if (state.key === "queued" && state.queued > 0) {
    detail += ` · 本任务/子任务待处理 ${state.queued} 条`;
  }
  return {
    slug,
    rt,
    claim: (task.role_claims ?? []).find((claim) => claim.role_slug === slug),
    state,
    queued: state.queued,
    detail,
    title: `${display}：${state.title}`,
  };
}
