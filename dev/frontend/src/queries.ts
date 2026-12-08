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
  type Task,
} from "./api/client";
import { queryFetch, queryKeys, type TaskQueryParams } from "./queryCache";

/**
 * Global lists change on task events; the TTL only bounds stale data when an
 * event is missed. It is shorter than the shortest poll interval so the poll
 * fallback can still observe changes.
 */
export const GLOBAL_LIST_MAX_AGE_MS = 15_000;
export const INBOX_MAX_AGE_MS = 10_000;
export const SYSTEM_SNAPSHOT_MAX_AGE_MS = 15_000;

export const queries = {
  roles: (opts?: { includeDeleted?: boolean }): Promise<Role[]> =>
    queryFetch(queryKeys.roles(opts), () => api.listRoles(opts), {
      maxAgeMs: GLOBAL_LIST_MAX_AGE_MS,
    }),

  tasks: (params?: TaskQueryParams): Promise<Task[]> =>
    queryFetch(queryKeys.tasks(params), () => api.listTasks(params), {
      maxAgeMs: GLOBAL_LIST_MAX_AGE_MS,
    }),

  channels: (): Promise<Channel[]> =>
    queryFetch(queryKeys.channels(), () => api.listChannels(), {
      maxAgeMs: GLOBAL_LIST_MAX_AGE_MS,
    }),

  inbox: (): Promise<{ count: number; notice_count: number; items: InboxItem[] }> =>
    queryFetch(queryKeys.inbox(), () => api.getInbox(), {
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
