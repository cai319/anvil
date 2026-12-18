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
  type Role,
  type RoleRuntimeStatus,
  type Task,
} from "./api";
import type { TaskListPage, TaskListPageParams } from "../features/tasks/api/tasks";
import type { TimelinePage, RunSummary } from "../features/roles-runtime/api/runs";
import type { WorkflowSummary } from "../features/workflow/api/workflows";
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

export const queries = {
  roles: (opts?: { includeDeleted?: boolean; signal?: AbortSignal }): Promise<Role[]> =>
    queryFetch(queryKeys.roles(opts), () => api.listRoles(opts), {
      maxAgeMs: GLOBAL_LIST_MAX_AGE_MS,
    }),

  roleRuntimes: (opts?: { signal?: AbortSignal }): Promise<RoleRuntimeStatus[]> =>
    queryFetch(queryKeys.roleRuntimes(), () => api.listRoleRuntimes(opts), {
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
      { maxAgeMs: TASK_RESOURCE_MAX_AGE_MS },
    ),

  taskRuns: (taskId: string, opts?: { signal?: AbortSignal }): Promise<RunSummary[]> =>
    queryFetch(queryKeys.taskRuns(taskId), () => api.listTaskRuns(taskId, opts), {
      maxAgeMs: TASK_RESOURCE_MAX_AGE_MS,
    }),

  taskWorkflowSummary: (
    taskId: string, opts?: { signal?: AbortSignal },
  ): Promise<WorkflowSummary> =>
    queryFetch(
      queryKeys.taskWorkflowSummary(taskId),
      () => api.getTaskWorkflowSummary(taskId, opts),
      { maxAgeMs: TASK_RESOURCE_MAX_AGE_MS },
    ),

  taskRoleStates: (
    taskId: string, opts?: { signal?: AbortSignal },
  ): Promise<{ task_id: string; roles: TaskRoleState[] }> =>
    queryFetch(
      queryKeys.taskRoleStates(taskId),
      () => api.getTaskRoleStates(taskId, opts),
      { maxAgeMs: TASK_RESOURCE_MAX_AGE_MS },
    ),

  channels: (): Promise<Channel[]> =>
    queryFetch(queryKeys.channels(), () => api.listChannels(), {
      maxAgeMs: GLOBAL_LIST_MAX_AGE_MS,
    }),

  inbox: (opts?: { signal?: AbortSignal }): Promise<{
    count: number; notice_count: number; items: InboxItem[];
  }> =>
    queryFetch(queryKeys.inbox(), () => api.getInbox(opts), {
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
};
