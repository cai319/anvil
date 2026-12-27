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
  controller: AbortController;
  readers: number;
}

const entries = new Map<QueryKey, CacheEntry>();
const inflight = new Map<QueryKey, InflightEntry>();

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

// Values are opaque. Colons delimit invalidation scopes and ampersands
// delimit execution filters, so neither can appear unescaped inside a value.
function part(value: string | number): string {
  return encodeURIComponent(value);
}

function filters<T extends object>(params: T, keys: readonly (keyof T)[], separator = ":") {
  const parts: string[] = [];
  for (const key of keys) {
    const value = params[key];
    if (value == null || value === "" || value === false) continue;
    const name = String(key).replace(/^(workspace|parent|after)_id$/, "$1");
    parts.push(value === true ? name : `${name}=${part(String(value))}`);
  }
  return parts.length ? ":" + parts.join(separator) : "";
}

function executionParamsSuffix(params: ExecutionQueryParams = {}) {
  return filters(params, ["cycle_id", "slice_id", "loop_item_id", "status", "limit", "offset"], "&");
}

/** Explicit key builders. Keep every shared list's key here. */
export const queryKeys = {
  roles: (opts?: { includeDeleted?: boolean }): QueryKey =>
    opts?.includeDeleted ? "roles:include_deleted" : "roles",
  roleRuntimes: (): QueryKey => "roles:runtime",
  tasks: (params: TaskQueryParams = {}): QueryKey =>
    "tasks" + filters(params, ["workspace_id", "parent_id", "status", "include_archived", "archived_only"]),
  taskPage: (params: TaskPageQueryParams = {}): QueryKey =>
    "tasks:page" + filters(params, [
      "scope", "status", "workspace_id", "parent_id", "assignee", "type", "tag",
      "include_archived", "archived_only", "limit", "cursor",
    ]),
  taskTimeline: (taskId: string, params: TaskTimelineQueryParams = {}): QueryKey =>
    `task:${part(taskId)}:timeline` + filters(params, ["limit", "cursor", "after_id"]),
  taskRuns: (taskId: string): QueryKey => `task:${part(taskId)}:runs`,
  taskWorkflowSummary: (taskId: string): QueryKey => `task:${part(taskId)}:workflow-summary`,
  taskWorkflowDetail: (taskId: string): QueryKey => `task:${part(taskId)}:workflow-detail`,
  taskWorkflowHistory: (taskId: string): QueryKey => `task:${part(taskId)}:workflow-history`,
  taskLeases: (taskId: string): QueryKey => `task:${part(taskId)}:leases`,
  taskRoleStates: (taskId: string): QueryKey => `task:${part(taskId)}:role-states`,
  workflowDetail: (taskId: string, workflowId: string): QueryKey =>
    `task:${part(taskId)}:workflow:${part(workflowId)}:detail`,
  workflowContract: (taskId: string, workflowId: string): QueryKey =>
    `task:${part(taskId)}:workflow:${part(workflowId)}:contract`,
  workflowSlices: (taskId: string, workflowId: string): QueryKey =>
    `task:${part(taskId)}:workflow:${part(workflowId)}:slices`,
  workflowMetrics: (taskId: string, workflowId: string): QueryKey =>
    `task:${part(taskId)}:workflow:${part(workflowId)}:metrics`,
  workflowGraph: (
    taskId: string, workflowId: string, mode: string,
  ): QueryKey => `task:${part(taskId)}:workflow:${part(workflowId)}:graph:${part(mode)}`,
  executionCycles: (
    taskId: string, workflowId: string, params?: ExecutionQueryParams,
  ): QueryKey =>
    `task:${part(taskId)}:workflow:${part(workflowId)}:cycles${executionParamsSuffix(params)}`,
  executionSlices: (
    taskId: string, workflowId: string, params?: ExecutionQueryParams,
  ): QueryKey =>
    `task:${part(taskId)}:workflow:${part(workflowId)}:execution-slices${executionParamsSuffix(params)}`,
  checkJobs: (taskId: string): QueryKey => `job:task:${part(taskId)}:check`,
  pocJobs: (taskId: string, findingId: string): QueryKey =>
    `job:task:${part(taskId)}:poc:${part(findingId)}`,
  backgroundJob: (jobId: string): QueryKey => `job:${part(jobId)}`,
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
  if (pathname.startsWith("/human-todos/")) {
    add("inbox");
    if (pathname.endsWith("/recover")) add("tasks", ...taskDetailKeys);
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
      `task:${part(taskId)}`,
      "runs",
      "roles:runtime",
      `job:task:${part(taskId)}`,
    ];
    const workflowId = nonEmptyString(payload?.workflow_id);
    if (workflowId) keys.push(`workflow:${part(workflowId)}`);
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

/** The cache owns the transport. Each caller can only cancel its own read. */
function subscribe<T>(entry: InflightEntry, signal?: AbortSignal): Promise<T> {
  entry.readers++;
  const response = entry.promise as Promise<T>;
  if (!signal) return response;
  return new Promise<T>((resolve, reject) => {
    const leave = () => {
      // The last reader follows the transport result, including a late value
      // from a non-cancellable adapter. Such a value may never enter the cache.
      if (--entry.readers === 0) entry.controller.abort(signal.reason);
      else reject(signal.reason);
    };
    if (signal.aborted) leave();
    else signal.addEventListener("abort", leave, { once: true });
    response.finally(() => signal.removeEventListener("abort", leave)).then(resolve, reject);
  });
}

/**
 * Get a value, reusing the cache when fresh and deduping concurrent readers.
 * A response that was invalidated while in flight is returned to its callers
 * but not cached, so the next read goes back to the network.
 */
export function queryFetch<T>(
  key: QueryKey,
  fetcher: (signal: AbortSignal) => Promise<T>,
  options: FetchOptions = {},
): Promise<T> {
  if (options.signal?.aborted) return Promise.reject(options.signal.reason);
  if (!cacheEnabled) {
    stats.network += 1;
    return fetcher(options.signal ?? new AbortController().signal);
  }
  const now = Date.now();
  const cached = entries.get(key);
  if (cached && now - cached.updatedAt <= (options.maxAgeMs ?? 0)) {
    stats.hits += 1;
    return Promise.resolve(cached.value as T);
  }

  const running = inflight.get(key);
  if (running && !running.controller.signal.aborted) {
    stats.deduped += 1;
    return subscribe<T>(running, options.signal);
  }

  stats.network += 1;
  const record: InflightEntry = {
    promise: Promise.resolve(),
    controller: new AbortController(),
    readers: 0,
  };
  record.promise = fetcher(record.controller.signal).then(
    (value) => {
      // Invalidation, reset or replacement revokes this request's right to write.
      if (inflight.get(key) !== record) return value;
      inflight.delete(key);
      if (!record.controller.signal.aborted) entries.set(key, { value, updatedAt: Date.now() });
      return value;
    },
    (error: unknown) => {
      if (inflight.get(key) === record) inflight.delete(key);
      stats.failures += 1;
      throw error;
    },
  );
  inflight.set(key, record);
  return subscribe<T>(record, options.signal);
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
  if (!roots.length) return;
  for (const cache of [entries, inflight]) {
    for (const key of cache.keys()) {
      if (roots.some(root => matchesQueryKey(root, key))) cache.delete(key);
    }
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
  stats.hits = 0;
  stats.deduped = 0;
  stats.network = 0;
  stats.failures = 0;
}
