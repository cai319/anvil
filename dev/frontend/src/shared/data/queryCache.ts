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
  signal?: AbortSignal;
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

/** Query params for the canonical execution read model (`/workflows/{wid}/...`). */
export interface ExecutionQueryParams {
  cycle_id?: string;
  slice_id?: string;
  loop_item_id?: string;
  status?: string;
  limit?: number;
  offset?: number;
}

function executionParamsSuffix(params?: ExecutionQueryParams): string {
  if (!params) return "";
  const parts: string[] = [];
  for (const key of [
    "cycle_id", "slice_id", "loop_item_id", "status", "limit", "offset",
  ] as const) {
    const value = params[key];
    if (value === undefined || value === null || value === "") continue;
    parts.push(`${key}=${String(value)}`);
  }
  return parts.length ? `:${parts.join("&")}` : "";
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
  taskWorkflowDetail: (taskId: string): QueryKey => `task:${taskId}:workflow-detail`,
  taskWorkflowHistory: (taskId: string): QueryKey => `task:${taskId}:workflow-history`,
  taskLeases: (taskId: string): QueryKey => `task:${taskId}:leases`,
  taskRoleStates: (taskId: string): QueryKey => `task:${taskId}:role-states`,
  workflowDetail: (taskId: string, workflowId: string): QueryKey =>
    `task:${taskId}:workflow:${workflowId}:detail`,
  workflowContract: (taskId: string, workflowId: string): QueryKey =>
    `task:${taskId}:workflow:${workflowId}:contract`,
  workflowSlices: (taskId: string, workflowId: string): QueryKey =>
    `task:${taskId}:workflow:${workflowId}:slices`,
  workflowMetrics: (taskId: string, workflowId: string): QueryKey =>
    `task:${taskId}:workflow:${workflowId}:metrics`,
  workflowGraph: (
    taskId: string, workflowId: string, mode: string,
  ): QueryKey => `task:${taskId}:workflow:${workflowId}:graph:${mode}`,
  executionCycles: (
    taskId: string, workflowId: string, params?: ExecutionQueryParams,
  ): QueryKey =>
    `task:${taskId}:workflow:${workflowId}:cycles${executionParamsSuffix(params)}`,
  executionSlices: (
    taskId: string, workflowId: string, params?: ExecutionQueryParams,
  ): QueryKey =>
    `task:${taskId}:workflow:${workflowId}:execution-slices${executionParamsSuffix(params)}`,
  checkJobs: (taskId: string): QueryKey => `job:task:${taskId}:check`,
  pocJobs: (taskId: string, findingId: string): QueryKey =>
    `job:task:${taskId}:poc:${findingId}`,
  backgroundJob: (jobId: string): QueryKey => `job:${jobId}`,
  activeRuns: (): QueryKey => "runs:active",
  channels: (): QueryKey => "channels",
  inbox: (): QueryKey => "inbox",
  freeze: (): QueryKey => "system:freeze",
  tokens: (): QueryKey => "system:tokens",
};

/** Root keys invalidated by a reconnection: everything shared. */
const RECONNECT_ROOTS: QueryKey[] = [
  "roles", "tasks", "task", "runs", "channels", "inbox", "system", "job",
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
  const add = (...items: QueryKey[]) => {
    for (const item of items) keys.add(item);
  };
  // Task detail/timeline/runs caches plus the live role runtime.
  const taskDetailKeys: QueryKey[] = ["task", "runs", "roles:runtime"];

  if (pathname === "/tasks" || pathname.startsWith("/tasks/")) {
    // Task review/gate/clarification changes also move inbox entries.
    add("tasks", "inbox", ...taskDetailKeys);
  }
  if (pathname === "/runs" || pathname.startsWith("/runs/")) {
    add(...taskDetailKeys);
  }
  if (pathname === "/roles" || pathname.startsWith("/roles/")) {
    add("roles", "inbox");
  }
  if (pathname === "/workspaces" || pathname.startsWith("/workspaces/")) {
    add("channels");
    // Task <-> channel assignment is exposed through the task list.
    add("tasks");
  }
  if (pathname.startsWith("/board/")) {
    // Approving role suggestions can create/bind roles/tasks.
    add("tasks", "inbox", "roles", ...taskDetailKeys);
  }
  if (pathname.startsWith("/workflows/")) {
    add(...taskDetailKeys);
  }
  if (
    pathname.startsWith("/jobs")
    || pathname.startsWith("/check-jobs")
    || pathname.startsWith("/poc-jobs")
  ) {
    keys.add("job");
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

function nonEmptyString(value: unknown): string | null {
  return typeof value === "string" && value ? value : null;
}

/** Canonical task id carried by a task SSE payload; prefers `task_id` over legacy `id`. */
export function eventTaskId(payload: Record<string, unknown> | undefined): string | null {
  if (!payload) return null;
  return nonEmptyString(payload.task_id) ?? nonEmptyString(payload.id);
}

/**
 * Keys an SSE event can change. `tick` is high-frequency and must not invalidate.
 *
 * Task events carrying a `task_id` invalidate only that task's detail/workflow
 * cache (`task:<id>:*`) plus the global task lists, instead of evicting every
 * other task's cached detail. Events without an id fall back to the broad
 * `task` root for legacy publishers.
 */
export function eventInvalidations(
  topic: string,
  payload?: Record<string, unknown>,
): QueryKey[] {
  if (topic === "task") {
    const taskId = eventTaskId(payload);
    if (!taskId) {
      return ["tasks", "inbox", "task", "runs", "roles:runtime", "job"];
    }
    const keys: QueryKey[] = [
      "tasks",
      "inbox",
      `task:${taskId}`,
      "runs",
      "roles:runtime",
      `job:task:${taskId}`,
    ];
    const workflowId = nonEmptyString(payload?.workflow_id);
    if (workflowId) keys.push(`workflow:${workflowId}`);
    return keys;
  }
  if (topic === "proposal") return ["inbox"];
  if (topic === "connected") return [...RECONNECT_ROOTS];
  return [];
}

/** Check whether a key is cached and still within `maxAgeMs`. */
export interface FetchOptions {
  /** Reuse a cached value if it is at most this old. Defaults to 0 (no reuse). */
  maxAgeMs?: number;
  /** Caller cancellation; an aborted in-flight entry is never reused for new readers. */
  signal?: AbortSignal;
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
  if (running && running.epoch === startEpoch && !running.signal?.aborted) {
    stats.deduped += 1;
    return running.promise as Promise<T>;
  }

  stats.network += 1;
  const record: InflightEntry = {
    promise: Promise.resolve(),
    epoch: startEpoch,
    signal: options.signal,
  };
  record.promise = fetcher().then(
    (value) => {
      // Do not delete a newer request that replaced this one after invalidation.
      if (inflight.get(key) === record) inflight.delete(key);
      // Only cache if no invalidation/abort happened while the request was running.
      if (
        !record.signal?.aborted
        && (epochs.get(key) ?? 0) === startEpoch
      ) {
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
export function invalidateForEvent(
  topic: string,
  payload?: Record<string, unknown>,
): void {
  invalidateQuery(eventInvalidations(topic, payload));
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
