/**
 * Shared, cached reads for global lists.
 *
 * Pages should call these instead of `api.listRoles()` / `api.listTasks()` /
 * `api.listChannels()` / `api.getInbox()` so that:
 * - concurrent readers (header + page, inbox badge + inbox) dedupe to one call;
 * - consecutive page mounts within the max age reuse the same value;
 * - mutations (central `req()` invalidation) and SSE events force a refresh.
 */
import {
  api,
  type Channel,
  type InboxItem,
  type PocJob,
  type Role,
  type RoleRuntimeStatus,
  type Task,
  type TaskLeases,
  type Workflow,
  type WorkflowContract,
  type WorkflowGraphResponse,
  type WorkflowHistoryItem,
  type WorkflowMetrics,
  type WorkflowSlices,
  type WorkflowSummary,
} from "./api";
import { jobsApi, type BackgroundJob } from "../shared/api/jobs";
import type { TaskListPage, TaskListPageParams } from "../features/tasks/api/tasks";
import type { TimelinePage, RunSummary } from "../features/roles-runtime/api/runs";
import type {
  ExecutionCyclesResponse, ExecutionQuery, ExecutionSlicesResponse,
} from "../features/workflow/api/workflows";
import type { TaskRoleState } from "../features/tasks/api/tasks";
import {
  queryFetch,
  queryKeys,
  type TaskQueryParams,
  type TaskTimelineQueryParams,
} from "../shared/data/queryCache";

/**
 * Global lists change on task events; the TTL only bounds stale data when an
 * event is missed. It is shorter than the shortest poll interval so the poll
 * fallback can still observe changes.
 */
export const GLOBAL_LIST_MAX_AGE_MS = 15_000;
export const INBOX_MAX_AGE_MS = 10_000;
export const SYSTEM_SNAPSHOT_MAX_AGE_MS = 15_000;
/** Shared `/roles/runtime` cache across task detail, role sessions and lobby (#450). */
export const ROLE_RUNTIME_MAX_AGE_MS = 5_000;
/** Task-detail resources are deduped within one refresh tick (#450). */
export const TASK_RESOURCE_MAX_AGE_MS = 1_000;
export const ACTIVE_RUNS_MAX_AGE_MS = 5_000;
export const TASK_PAGE_MAX_AGE_MS = 5_000;
/**
 * Workflow detail/slices/execution resources are coalesced within one refresh
 * tick and cached briefly; polling reaches them only when the compact summary
 * fingerprint changes (#448/#490).
 */
export const WORKFLOW_RESOURCE_MAX_AGE_MS = 1_000;

export interface QueryReadOptions {
  signal?: AbortSignal;
  maxAgeMs?: number;
}

function readOptions(opts: QueryReadOptions | undefined, fallback: number) {
  return { maxAgeMs: opts?.maxAgeMs ?? fallback, signal: opts?.signal };
}

export const queries = {
  roles: (opts?: { includeDeleted?: boolean; signal?: AbortSignal }): Promise<Role[]> =>
    queryFetch(queryKeys.roles(opts), () => api.listRoles(opts), {
      signal: opts?.signal,
      maxAgeMs: GLOBAL_LIST_MAX_AGE_MS,
    }),

  roleRuntimes: (opts?: { signal?: AbortSignal }): Promise<RoleRuntimeStatus[]> =>
    queryFetch(queryKeys.roleRuntimes(), () => api.listRoleRuntimes(opts), {
      signal: opts?.signal,
      maxAgeMs: ROLE_RUNTIME_MAX_AGE_MS,
    }),

  tasks: (params?: TaskQueryParams): Promise<Task[]> =>
    queryFetch(queryKeys.tasks(params), () => api.listTasks(params), {
      maxAgeMs: GLOBAL_LIST_MAX_AGE_MS,
    }),

  tasksPage: (params: TaskListPageParams = {}): Promise<TaskListPage> =>
    queryFetch(queryKeys.taskPage(params), () => api.listTasksPage(params), {
      maxAgeMs: TASK_PAGE_MAX_AGE_MS,
    }),

  activeRuns: (): Promise<RunSummary[]> =>
    queryFetch(queryKeys.activeRuns(), () => api.listActiveRuns(), {
      maxAgeMs: ACTIVE_RUNS_MAX_AGE_MS,
    }),

  taskTimeline: (
    taskId: string,
    params: TaskTimelineQueryParams & { signal?: AbortSignal } = {},
  ): Promise<TimelinePage> =>
    queryFetch(
      queryKeys.taskTimeline(taskId, {
        limit: params.limit,
        cursor: params.cursor,
        after_id: params.after_id,
      }),
      () => api.getTaskTimeline(taskId, params),
      { maxAgeMs: TASK_RESOURCE_MAX_AGE_MS, signal: params.signal },
    ),

  taskRuns: (taskId: string, opts?: { signal?: AbortSignal }): Promise<RunSummary[]> =>
    queryFetch(queryKeys.taskRuns(taskId), () => api.listTaskRuns(taskId, opts), {
      maxAgeMs: TASK_RESOURCE_MAX_AGE_MS, signal: opts?.signal,
    }),

  taskWorkflowSummary: (
    taskId: string, opts?: { signal?: AbortSignal },
  ): Promise<WorkflowSummary> =>
    queryFetch(
      queryKeys.taskWorkflowSummary(taskId),
      () => api.getTaskWorkflowSummary(taskId, opts),
      { maxAgeMs: TASK_RESOURCE_MAX_AGE_MS, signal: opts?.signal },
    ),

  taskRoleStates: (
    taskId: string, opts?: { signal?: AbortSignal },
  ): Promise<{ task_id: string; roles: TaskRoleState[] }> =>
    queryFetch(
      queryKeys.taskRoleStates(taskId),
      () => api.getTaskRoleStates(taskId, opts),
      { maxAgeMs: TASK_RESOURCE_MAX_AGE_MS, signal: opts?.signal },
    ),

  channels: (): Promise<Channel[]> =>
    queryFetch(queryKeys.channels(), () => api.listChannels(), {
      maxAgeMs: GLOBAL_LIST_MAX_AGE_MS,
    }),

  inbox: (opts?: { signal?: AbortSignal }): Promise<{
    count: number; notice_count: number; items: InboxItem[];
  }> =>
    queryFetch(queryKeys.inbox(), () => api.getInbox(opts), {
      signal: opts?.signal,
      maxAgeMs: INBOX_MAX_AGE_MS,
    }),

  freeze: (): Promise<{ frozen: boolean }> =>
    queryFetch(queryKeys.freeze(), () => api.getFreeze(), {
      maxAgeMs: SYSTEM_SNAPSHOT_MAX_AGE_MS,
    }),

  tokens: (): ReturnType<typeof api.getTokens> =>
    queryFetch(queryKeys.tokens(), () => api.getTokens(), {
      maxAgeMs: SYSTEM_SNAPSHOT_MAX_AGE_MS,
    }),

  taskWorkflowDetail: (
    taskId: string, opts?: QueryReadOptions,
  ): Promise<Workflow> =>
    queryFetch(
      queryKeys.taskWorkflowDetail(taskId),
      () => api.getTaskWorkflow(taskId, { signal: opts?.signal }),
      readOptions(opts, WORKFLOW_RESOURCE_MAX_AGE_MS),
    ),

  taskWorkflowHistory: (
    taskId: string, opts?: QueryReadOptions,
  ): Promise<WorkflowHistoryItem[]> =>
    queryFetch(
      queryKeys.taskWorkflowHistory(taskId),
      () => api.listTaskWorkflows(taskId, { signal: opts?.signal }),
      readOptions(opts, WORKFLOW_RESOURCE_MAX_AGE_MS),
    ),

  taskLeases: (
    taskId: string, opts?: QueryReadOptions,
  ): Promise<TaskLeases> =>
    queryFetch(
      queryKeys.taskLeases(taskId),
      () => api.listTaskLeases(taskId, { signal: opts?.signal }),
      readOptions(opts, WORKFLOW_RESOURCE_MAX_AGE_MS),
    ),

  workflowDetail: (
    taskId: string, wid: string, opts?: QueryReadOptions,
  ): Promise<Workflow> =>
    queryFetch(
      queryKeys.workflowDetail(taskId, wid),
      () => api.getWorkflow(wid, { signal: opts?.signal }),
      readOptions(opts, WORKFLOW_RESOURCE_MAX_AGE_MS),
    ),

  workflowContract: (
    taskId: string, wid: string, opts?: QueryReadOptions,
  ): Promise<WorkflowContract> =>
    queryFetch(
      queryKeys.workflowContract(taskId, wid),
      () => api.getWorkflowContract(wid, { signal: opts?.signal }),
      readOptions(opts, WORKFLOW_RESOURCE_MAX_AGE_MS),
    ),

  workflowSlices: (
    taskId: string, wid: string, opts?: QueryReadOptions,
  ): Promise<WorkflowSlices> =>
    queryFetch(
      queryKeys.workflowSlices(taskId, wid),
      () => api.getWorkflowSlices(wid, { signal: opts?.signal }),
      readOptions(opts, WORKFLOW_RESOURCE_MAX_AGE_MS),
    ),

  workflowMetrics: (
    taskId: string, wid: string, opts?: QueryReadOptions,
  ): Promise<WorkflowMetrics> =>
    queryFetch(
      queryKeys.workflowMetrics(taskId, wid),
      () => api.getWorkflowMetrics(wid, { signal: opts?.signal }),
      readOptions(opts, WORKFLOW_RESOURCE_MAX_AGE_MS),
    ),

  workflowGraph: (
    taskId: string, wid: string, mode: "planned" | "actual" | "diff",
    opts?: QueryReadOptions,
  ): Promise<WorkflowGraphResponse> =>
    queryFetch(
      queryKeys.workflowGraph(taskId, wid, mode),
      () => api.getWorkflowGraph(wid, mode, { signal: opts?.signal }),
      readOptions(opts, WORKFLOW_RESOURCE_MAX_AGE_MS),
    ),

  executionCycles: (
    taskId: string, wid: string, params?: ExecutionQuery, opts?: QueryReadOptions,
  ): Promise<ExecutionCyclesResponse> =>
    queryFetch(
      queryKeys.executionCycles(taskId, wid, params),
      () => api.getExecutionCycles(wid, params, { signal: opts?.signal }),
      readOptions(opts, WORKFLOW_RESOURCE_MAX_AGE_MS),
    ),

  executionSlices: (
    taskId: string, wid: string, params?: ExecutionQuery, opts?: QueryReadOptions,
  ): Promise<ExecutionSlicesResponse> =>
    queryFetch(
      queryKeys.executionSlices(taskId, wid, params),
      () => api.getExecutionSlices(wid, params, { signal: opts?.signal }),
      readOptions(opts, WORKFLOW_RESOURCE_MAX_AGE_MS),
    ),

  checkJobs: (taskId: string, opts?: QueryReadOptions): Promise<PocJob[]> =>
    queryFetch(
      queryKeys.checkJobs(taskId),
      () => api.listCheckJobs({ task_id: taskId }, { signal: opts?.signal }),
      readOptions(opts, 0),
    ),

  pocJobs: (
    taskId: string, findingId: string, opts?: QueryReadOptions,
  ): Promise<PocJob[]> =>
    queryFetch(
      queryKeys.pocJobs(taskId, findingId),
      () => api.listPocJobs(
        { task_id: taskId, finding_id: findingId }, { signal: opts?.signal },
      ),
      readOptions(opts, 0),
    ),

  backgroundJob: (
    jobId: string, opts?: QueryReadOptions,
  ): Promise<BackgroundJob> =>
    queryFetch(
      queryKeys.backgroundJob(jobId),
      () => jobsApi.getJob(jobId, { signal: opts?.signal }),
      readOptions(opts, 0),
    ),
};
