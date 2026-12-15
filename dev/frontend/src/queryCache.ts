/**
 * Shared query cache for repeated global lists (roles / tasks / channels /
 * inbox / system snapshot).
 *
 * The frontend deliberately does not depend on React Query or SWR: the app is
 * a single-page React 18 shell with a hand-rolled data layer. This module is a
 * small, dependency-free store with three guarantees:
 *
 * 1. explicit string keys (`queryKeys`) so duplicate reads across pages share;
 * 2. in-flight dedupe, so simultaneous readers (e.g. header + page) issue one
 *    network request;
 * 3. explicit invalidation by key prefix, driven by mutations and SSE events.
 *
 * It is intentionally framework-agnostic (no React import) so the key builders,
 * invalidation rules and cache semantics are testable as pure functions.
 */

export type QueryKey = string;

interface CacheEntry {
  value: unknown;
  updatedAt: number;
}

interface InflightEntry {
  promise: Promise<unknown>;
  epoch: number;
}

const entries = new Map<QueryKey, CacheEntry>();
const inflight = new Map<QueryKey, InflightEntry>();
/** Per-key invalidation generation: an in-flight response from an older epoch is dropped. */
const epochs = new Map<QueryKey, number>();

interface QueryCacheStats {
  hits: number;
  deduped: number;
  network: number;
  failures: number;
}

const stats: QueryCacheStats = { hits: 0, deduped: 0, network: 0, failures: 0 };

/**
 * v1.70 rollback flag: shared query cache on/off (default on). Disabling it
 * bypasses cache reuse and in-flight dedupe, so every read goes straight to the
 * network — the pre-v1.70 frontend behaviour. Explicit invalidation still works
 * (there are simply no entries to drop).
 */
let cacheEnabled = true;

export function setQueryCacheEnabled(enabled: boolean): void {
  cacheEnabled = Boolean(enabled);
}

export function isQueryCacheEnabled(): boolean {
  return cacheEnabled;
}

export interface TaskQueryParams {
  workspace_id?: string;
  include_archived?: boolean;
  archived_only?: boolean;
  parent_id?: string;
  status?: string;
}

export interface TaskTimelineQueryParams {
  limit?: number;
  cursor?: string | null;
  after_id?: string | null;
}

export interface TaskPageQueryParams {
  scope?: string;
  status?: string;
  workspace_id?: string;
  parent_id?: string;
  assignee?: string;
  type?: string;
  tag?: string;
  include_archived?: boolean;
  archived_only?: boolean;
  limit?: number;
  cursor?: string | null;
}

/** Explicit key builders. Keep every shared list's key here. */
export const queryKeys = {
  roles: (opts?: { includeDeleted?: boolean }): QueryKey =>
    opts?.includeDeleted ? "roles:include_deleted" : "roles",
  roleRuntimes: (): QueryKey => "roles:runtime",
  tasks: (params: TaskQueryParams = {}): QueryKey => {
    const parts = ["tasks"];
    if (params.workspace_id) parts.push(`workspace=${params.workspace_id}`);
    if (params.parent_id) parts.push(`parent=${params.parent_id}`);
    if (params.status) parts.push(`status=${params.status}`);
    if (params.include_archived) parts.push("include_archived");
    if (params.archived_only) parts.push("archived_only");
    return parts.join(":");
  },
  taskPage: (params: TaskPageQueryParams = {}): QueryKey => {
    const parts = ["tasks", "page"];
    if (params.scope) parts.push(`scope=${params.scope}`);
    if (params.status) parts.push(`status=${params.status}`);
    if (params.workspace_id) parts.push(`workspace=${params.workspace_id}`);
    if (params.parent_id) parts.push(`parent=${params.parent_id}`);
    if (params.assignee) parts.push(`assignee=${params.assignee}`);
    if (params.type) parts.push(`type=${params.type}`);
    if (params.tag) parts.push(`tag=${params.tag}`);
    if (params.include_archived) parts.push("include_archived");
    if (params.archived_only) parts.push("archived_only");
    if (params.limit != null) parts.push(`limit=${params.limit}`);
    if (params.cursor) parts.push(`cursor=${params.cursor}`);
    return parts.join(":");
  },
  taskTimeline: (taskId: string, params: TaskTimelineQueryParams = {}): QueryKey => {
    const parts = ["task", taskId, "timeline"];
    if (params.limit != null) parts.push(`limit=${params.limit}`);
    if (params.cursor) parts.push(`cursor=${params.cursor}`);
    if (params.after_id) parts.push(`after=${params.after_id}`);
    return parts.join(":");
  },
  taskRuns: (taskId: string): QueryKey => `task:${taskId}:runs`,
  taskWorkflowSummary: (taskId: string): QueryKey => `task:${taskId}:workflow-summary`,
  taskRoleStates: (taskId: string): QueryKey => `task:${taskId}:role-states`,
  activeRuns: (): QueryKey => "runs:active",
  channels: (): QueryKey => "channels",
  inbox: (): QueryKey => "inbox",
  freeze: (): QueryKey => "system:freeze",
  tokens: (): QueryKey => "system:tokens",
};

/** Root keys invalidated by a reconnection: everything shared. */
const RECONNECT_ROOTS: QueryKey[] = [
  "roles", "tasks", "task", "runs", "channels", "inbox", "system",
];

/** A prefix `tasks` matches `tasks` and `tasks:*`, but not `tasksheet` or `task`. */
export function matchesQueryKey(prefix: QueryKey, key: QueryKey): boolean {
  return key === prefix || key.startsWith(`${prefix}:`);
}

/**
 * Keys a successful mutation must invalidate. `req()` calls this centrally so
 * no mutation path can silently leave a shared list stale.
 */
export function mutationInvalidations(method: string, path: string): QueryKey[] {
  const verb = method.toUpperCase();
  if (verb === "GET" || verb === "HEAD" || verb === "OPTIONS") return [];
  const pathname = path.split("?")[0];
  const keys = new Set<QueryKey>();

  if (pathname === "/tasks" || pathname.startsWith("/tasks/")) {
    keys.add("tasks");
    // Task review/gate/clarification changes move inbox entries.
    keys.add("inbox");
    // Task detail/timeline/runs caches and live role runtime.
    keys.add("task");
    keys.add("runs");
    keys.add("roles:runtime");
  }
  if (pathname === "/runs" || pathname.startsWith("/runs/")) {
    keys.add("runs");
    keys.add("task");
    keys.add("roles:runtime");
  }
  if (pathname === "/roles" || pathname.startsWith("/roles/")) {
    keys.add("roles");
    keys.add("inbox");
  }
  if (pathname === "/workspaces" || pathname.startsWith("/workspaces/")) {
    keys.add("channels");
    // Task <-> channel assignment is exposed through the task list.
    keys.add("tasks");
  }
  if (pathname.startsWith("/board/")) {
    keys.add("tasks");
    keys.add("inbox");
    // Approving role suggestions can create/bind roles.
    keys.add("roles");
    keys.add("task");
    keys.add("runs");
    keys.add("roles:runtime");
  }
  if (pathname.startsWith("/workflows/")) {
    keys.add("task");
    keys.add("runs");
    keys.add("roles:runtime");
  }
  if (
    pathname.startsWith("/action-cards")
    || pathname.startsWith("/lessons")
    || pathname.startsWith("/proposals")
    || pathname.startsWith("/poc-jobs")
    || pathname.startsWith("/check-jobs")
    || pathname.startsWith("/runtime-proposals")
    || pathname.startsWith("/rsi/")
    || pathname === "/inbox"
    || pathname.startsWith("/inbox/")
    || pathname.startsWith("/me/inbox")
  ) {
    keys.add("inbox");
  }
  if (pathname.startsWith("/control/") || pathname.startsWith("/tokens")) {
    keys.add("system");
  }
  return [...keys];
}

/** Keys an SSE event can change. `tick` is high-frequency and must not invalidate. */
export function eventInvalidations(topic: string): QueryKey[] {
  if (topic === "task") return ["tasks", "inbox", "task", "runs", "roles:runtime"];
  if (topic === "proposal") return ["inbox"];
  if (topic === "connected") return [...RECONNECT_ROOTS];
  return [];
}

/** Check whether a key is cached and still within `maxAgeMs`. */
export interface FetchOptions {
  /** Reuse a cached value if it is at most this old. Defaults to 0 (no reuse). */
  maxAgeMs?: number;
}

/**
 * Get a value, reusing the cache when fresh and deduping concurrent readers.
 * A response that was invalidated while in flight is returned to its callers
 * but not cached, so the next read goes back to the network.
 */
export function queryFetch<T>(
  key: QueryKey,
  fetcher: () => Promise<T>,
  options: FetchOptions = {},
): Promise<T> {
  if (!cacheEnabled) {
    stats.network += 1;
    return fetcher();
  }
  const now = Date.now();
  const cached = entries.get(key);
  if (cached && now - cached.updatedAt <= (options.maxAgeMs ?? 0)) {
    stats.hits += 1;
    return Promise.resolve(cached.value as T);
  }

  const startEpoch = epochs.get(key) ?? 0;
  const running = inflight.get(key);
  // Only dedupe onto a request from the current epoch. A request that was
  // invalidated while running must not absorb readers that arrived after it.
  if (running && running.epoch === startEpoch) {
    stats.deduped += 1;
    return running.promise as Promise<T>;
  }

  stats.network += 1;
  const record: InflightEntry = { promise: Promise.resolve(), epoch: startEpoch };
  record.promise = fetcher().then(
    (value) => {
      // Do not delete a newer request that replaced this one after invalidation.
      if (inflight.get(key) === record) inflight.delete(key);
      // Only cache if no invalidation happened while the request was running.
      if ((epochs.get(key) ?? 0) === startEpoch) {
        entries.set(key, { value, updatedAt: Date.now() });
      }
      return value;
    },
    (error: unknown) => {
      if (inflight.get(key) === record) inflight.delete(key);
      stats.failures += 1;
      throw error;
    },
  );
  inflight.set(key, record);
  return record.promise as Promise<T>;
}

/** Invalidate everything a successful mutation can affect. */
export function invalidateForMutation(method: string, path: string): void {
  invalidateQuery(mutationInvalidations(method, path));
}

/** Invalidate everything an SSE event can affect. */
export function invalidateForEvent(topic: string): void {
  invalidateQuery(eventInvalidations(topic));
}

/** Drop cached values matching any of the given prefixes. */
export function invalidateQuery(keys: QueryKey | QueryKey[]): void {
  const roots = Array.isArray(keys) ? keys : [keys];
  const affected = new Set<QueryKey>([...entries.keys(), ...inflight.keys()]);
  for (const root of roots) affected.add(root);
  for (const key of affected) {
    if (!roots.some((root) => matchesQueryKey(root, key))) continue;
    entries.delete(key);
    epochs.set(key, (epochs.get(key) ?? 0) + 1);
  }
}

/** Read a cached value without touching stats or initiating a request. */
export function peekQuery<T = unknown>(key: QueryKey): T | undefined {
  return entries.get(key)?.value as T | undefined;
}

/** Test/benchmark hook: current counters since the last reset. */
export function getQueryCacheStats(): QueryCacheStats {
  return { ...stats };
}

/** Test/benchmark hook: clear all cache state and counters. */
export function resetQueryCache(): void {
  entries.clear();
  inflight.clear();
  epochs.clear();
  stats.hits = 0;
  stats.deduped = 0;
  stats.network = 0;
  stats.failures = 0;
}
