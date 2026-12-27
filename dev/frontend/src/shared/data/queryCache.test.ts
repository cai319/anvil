import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  eventInvalidations,
  getQueryCacheStats,
  invalidateForEvent,
  invalidateQuery,
  isQueryCacheEnabled,
  matchesQueryKey,
  mutationInvalidations,
  peekQuery,
  queryFetch,
  queryKeys,
  resetQueryCache,
  setQueryCacheEnabled,
} from "./queryCache";

beforeEach(() => {
  setQueryCacheEnabled(true);
  resetQueryCache();
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-01-01T00:00:00.000Z"));
});

afterEach(() => {
  vi.useRealTimers();
  setQueryCacheEnabled(true);
  resetQueryCache();
});

describe("shared query cache rollback flag", () => {
  it("defaults to enabled", () => {
    expect(isQueryCacheEnabled()).toBe(true);
  });

  it("bypasses cache reuse and in-flight dedupe when disabled", async () => {
    setQueryCacheEnabled(false);
    const fetcher = vi.fn(async () => ["v"]);
    const first = queryFetch("tasks", fetcher, { maxAgeMs: 60_000 });
    const second = queryFetch("tasks", fetcher, { maxAgeMs: 60_000 });
    expect(await first).toEqual(["v"]);
    expect(await second).toEqual(["v"]);
    // No dedupe: two concurrent readers each issue a request.
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(peekQuery("tasks")).toBeUndefined();

    await queryFetch("tasks", fetcher, { maxAgeMs: 60_000 });
    // No reuse: the third read still hits the network.
    expect(fetcher).toHaveBeenCalledTimes(3);
    expect(getQueryCacheStats()).toMatchObject({ network: 3, hits: 0, deduped: 0 });
  });

  it("reuses the cache again after re-enabling", async () => {
    setQueryCacheEnabled(false);
    const fetcher = vi.fn(async () => ["v"]);
    await queryFetch("tasks", fetcher);
    expect(peekQuery("tasks")).toBeUndefined();

    setQueryCacheEnabled(true);
    await queryFetch("tasks", fetcher);
    expect(peekQuery("tasks")).toEqual(["v"]);
    await queryFetch("tasks", fetcher);
    expect(fetcher).toHaveBeenCalledTimes(2);
  });
});

describe("queryKeys", () => {
  it("builds explicit, stable keys for the shared global lists", () => {
    expect(queryKeys.roles()).toBe("roles");
    expect(queryKeys.roles({ includeDeleted: true })).toBe("roles:include_deleted");
    expect(queryKeys.channels()).toBe("channels");
    expect(queryKeys.inbox()).toBe("inbox");
    expect(queryKeys.freeze()).toBe("system:freeze");
    expect(queryKeys.tokens()).toBe("system:tokens");
  });

  it("keeps task list variants in separate keys", () => {
    expect(queryKeys.tasks()).toBe("tasks");
    expect(queryKeys.tasks({ include_archived: true })).toBe("tasks:include_archived");
    expect(queryKeys.tasks({ workspace_id: "ws_1", include_archived: true }))
      .toBe("tasks:workspace=ws_1:include_archived");
    expect(queryKeys.tasks({ status: "done" })).toBe("tasks:status=done");
    expect(queryKeys.tasks({ workspace_id: "ws_1" }))
      .not.toBe(queryKeys.tasks({ workspace_id: "ws_2" }));
  });

  it("builds shared keys for role runtime, task detail and paginated lists (#450)", () => {
    expect(queryKeys.roleRuntimes()).toBe("roles:runtime");
    expect(queryKeys.taskTimeline("T1")).toBe("task:T1:timeline");
    expect(queryKeys.taskTimeline("T1", { after_id: "activity-5" }))
      .toBe("task:T1:timeline:after=activity-5");
    expect(queryKeys.taskRuns("T1")).toBe("task:T1:runs");
    expect(queryKeys.taskWorkflowSummary("T1")).toBe("task:T1:workflow-summary");
    expect(queryKeys.taskRoleStates("T1")).toBe("task:T1:role-states");
    expect(queryKeys.activeRuns()).toBe("runs:active");
    expect(queryKeys.taskPage({ scope: "active", limit: 50 }))
      .toBe("tasks:page:scope=active:limit=50");
    expect(queryKeys.taskPage({ scope: "history", limit: 50, cursor: "c1" }))
      .toBe("tasks:page:scope=history:limit=50:cursor=c1");
  });

  it("scopes workflow detail/slices/execution and job keys under the task prefix (#490)", () => {
    expect(queryKeys.taskWorkflowDetail("T1")).toBe("task:T1:workflow-detail");
    expect(queryKeys.taskWorkflowHistory("T1")).toBe("task:T1:workflow-history");
    expect(queryKeys.taskLeases("T1")).toBe("task:T1:leases");
    expect(queryKeys.workflowDetail("T1", "W1")).toBe("task:T1:workflow:W1:detail");
    expect(queryKeys.workflowContract("T1", "W1"))
      .toBe("task:T1:workflow:W1:contract");
    expect(queryKeys.workflowSlices("T1", "W1")).toBe("task:T1:workflow:W1:slices");
    expect(queryKeys.workflowMetrics("T1", "W1")).toBe("task:T1:workflow:W1:metrics");
    expect(queryKeys.workflowGraph("T1", "W1", "diff"))
      .toBe("task:T1:workflow:W1:graph:diff");
    expect(queryKeys.executionCycles("T1", "W1"))
      .toBe("task:T1:workflow:W1:cycles");
    expect(queryKeys.executionCycles("T1", "W1", { limit: 50, offset: 0 }))
      .toBe("task:T1:workflow:W1:cycles:limit=50&offset=0");
    expect(queryKeys.executionSlices("T1", "W1"))
      .toBe("task:T1:workflow:W1:execution-slices");
    expect(queryKeys.checkJobs("T1")).toBe("job:task:T1:check");
    expect(queryKeys.pocJobs("T1", "F1")).toBe("job:task:T1:poc:F1");
    expect(queryKeys.backgroundJob("J1")).toBe("job:J1");
  });
});

describe("matchesQueryKey", () => {
  it("matches a key exactly and its children by prefix", () => {
    expect(matchesQueryKey("tasks", "tasks")).toBe(true);
    expect(matchesQueryKey("tasks", "tasks:workspace=ws_1")).toBe(true);
    expect(matchesQueryKey("roles", "roles:include_deleted")).toBe(true);
  });

  it("does not match sibling prefixes", () => {
    expect(matchesQueryKey("tasks", "tasksheet")).toBe(false);
    expect(matchesQueryKey("task", "tasks")).toBe(false);
    expect(matchesQueryKey("system", "system:freeze")).toBe(true);
  });
});

describe("mutationInvalidations", () => {
  it("never invalidates on reads", () => {
    expect(mutationInvalidations("GET", "/tasks")).toEqual([]);
    expect(mutationInvalidations("HEAD", "/roles")).toEqual([]);
    expect(mutationInvalidations("OPTIONS", "/workspaces")).toEqual([]);
  });

  it("invalidates the task list and inbox after task mutations", () => {
    expect(mutationInvalidations("POST", "/tasks")).toEqual(
      expect.arrayContaining(["tasks", "inbox"]),
    );
    expect(mutationInvalidations("POST", "/tasks/t1/submit")).toEqual(
      expect.arrayContaining(["tasks", "inbox"]),
    );
  });

  it("invalidates roles and channels after their mutations", () => {
    expect(mutationInvalidations("POST", "/roles")).toEqual(
      expect.arrayContaining(["roles", "inbox"]),
    );
    expect(mutationInvalidations("DELETE", "/roles/cindy")).toEqual(
      expect.arrayContaining(["roles"]),
    );
    expect(mutationInvalidations("POST", "/workspaces")).toEqual(
      expect.arrayContaining(["channels", "tasks"]),
    );
  });

  it("invalidates inbox immediately after acknowledging a notification", () => {
    expect(mutationInvalidations("POST", "/inbox/ack")).toEqual(["inbox"]);
  });

  it("invalidates shared role runtime and task-detail caches on task writes (#450)", () => {
    expect(mutationInvalidations("POST", "/tasks/t1/comment")).toEqual(
      expect.arrayContaining(["tasks", "inbox", "task", "roles:runtime", "runs"]),
    );
    expect(mutationInvalidations("POST", "/runs/r1/restart")).toEqual(
      expect.arrayContaining(["runs", "task", "roles:runtime"]),
    );
    // Role writes keep invalidating the shared /roles/runtime query via the roles prefix.
    expect(mutationInvalidations("PUT", "/roles/dev/runtime")).toEqual(
      expect.arrayContaining(["roles"]),
    );
  });

  it("invalidates inbox after board/draft/lesson actions", () => {
    expect(mutationInvalidations("POST", "/board/drafts/approve")).toEqual(
      expect.arrayContaining(["inbox", "tasks"]),
    );
    expect(mutationInvalidations("POST", "/lessons/pending")).toEqual(
      expect.arrayContaining(["inbox"]),
    );
  });

  it("invalidates the shared system snapshot after control mutations", () => {
    expect(mutationInvalidations("POST", "/control/freeze-all")).toEqual(
      expect.arrayContaining(["system"]),
    );
    expect(mutationInvalidations("POST", "/tokens/reset")).toEqual(
      expect.arrayContaining(["system"]),
    );
  });

  it("invalidates job caches after job mutations (#490)", () => {
    expect(mutationInvalidations("POST", "/check-jobs/j1/approve"))
      .toContain("job");
    expect(mutationInvalidations("POST", "/poc-jobs/j1/cancel"))
      .toContain("job");
    expect(mutationInvalidations("POST", "/jobs/j1/retry")).toContain("job");
  });

  it("ignores query strings when matching", () => {
    expect(mutationInvalidations("PATCH", "/tasks/t1?force=true")).toEqual(
      expect.arrayContaining(["tasks"]),
    );
  });

  it("never reads a mutation cascade twice", () => {
    for (const path of [
      "/tasks/t1/comment", "/runs/r1/restart", "/board/drafts/approve",
      "/workflows/w1/steps/S1/review",
    ]) {
      const keys = mutationInvalidations("POST", path);
      expect(new Set(keys).size).toBe(keys.length);
    }
  });
});

describe("eventInvalidations", () => {
  it("maps SSE topics to the keys they can change", () => {
    expect(eventInvalidations("task")).toEqual(expect.arrayContaining(["tasks", "inbox"]));
    expect(eventInvalidations("task")).toEqual(
      expect.arrayContaining(["task", "roles:runtime", "runs"]),
    );
    expect(eventInvalidations("proposal")).toEqual(["inbox"]);
  });

  it("keeps task-detail keys separate from the global task-list prefix", () => {
    expect(matchesQueryKey("tasks", "task:T1:timeline")).toBe(false);
    expect(matchesQueryKey("task", "task:T1:timeline")).toBe(true);
    expect(matchesQueryKey("roles", "roles:runtime")).toBe(true);
  });

  it("does not let a pre-reset response overwrite a new session", async () => {
    let finish!: (value: string) => void;
    const stale = queryFetch("roles", () => new Promise<string>(resolve => { finish = resolve; }));
    resetQueryCache();
    await queryFetch("roles", async () => "new");
    finish("old");
    await stale;
    expect(peekQuery("roles")).toBe("new");
  });

  it("preserves cached and in-flight results across ticks", async () => {
    expect(eventInvalidations("tick")).toEqual([]);
    await queryFetch("tasks", async () => ["cached"]);
    const pending = queryFetch("inbox", async () => ["new"]);
    invalidateForEvent("tick");
    expect(peekQuery("tasks")).toEqual(["cached"]);
    await pending;
    expect(peekQuery("inbox")).toEqual(["new"]);
  });

  it("forces a full refresh after a reconnection", () => {
    expect(eventInvalidations("connected")).toEqual(
      expect.arrayContaining(["roles", "tasks", "channels", "inbox", "system", "job"]),
    );
  });

  it("ignores unknown topics", () => {
    expect(eventInvalidations("sandbox")).toEqual([]);
  });

  it("scopes task SSE invalidation to the event's task and workflow (#490)", () => {
    const scoped = eventInvalidations("task", { task_id: "T1", workflow_id: "W1" });
    expect(scoped).toEqual(expect.arrayContaining([
      "tasks", "inbox", "task:T1", "runs", "roles:runtime",
      "job:task:T1", "workflow:W1",
    ]));
    // The broad `task` root would evict every other task's detail cache.
    expect(scoped).not.toContain("task");
    expect(scoped).not.toContain("task:T2");
    // Legacy task events only carrying `id` are scoped to the same id.
    expect(eventInvalidations("task", { id: "T2" }))
      .toEqual(expect.arrayContaining(["task:T2"]));
  });

  it("falls back to broad task invalidation when the event lacks a task id", () => {
    expect(eventInvalidations("task", {})).toEqual(
      expect.arrayContaining(["task", "tasks", "inbox"]),
    );
  });
});

describe("queryFetch", () => {
  it("serves repeated reads from cache within the max age", async () => {
    const fetcher = vi.fn(async () => ["a"]);
    expect(await queryFetch("list", fetcher, { maxAgeMs: 1_000 })).toEqual(["a"]);
    vi.setSystemTime(new Date("2026-01-01T00:00:00.500Z"));
    expect(await queryFetch("list", fetcher, { maxAgeMs: 1_000 })).toEqual(["a"]);
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(getQueryCacheStats().hits).toBe(1);
  });

  it("refetches once the cached value is older than max age", async () => {
    const fetcher = vi.fn()
      .mockResolvedValueOnce(["old"])
      .mockResolvedValueOnce(["new"]);
    await queryFetch("list", fetcher, { maxAgeMs: 1_000 });
    vi.setSystemTime(new Date("2026-01-01T00:00:02.000Z"));
    expect(await queryFetch("list", fetcher, { maxAgeMs: 1_000 })).toEqual(["new"]);
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it("dedupes concurrent reads for the same key", async () => {
    const fetcher = vi.fn(async () => ["shared"]);
    const [a, b, c] = await Promise.all([
      queryFetch("list", fetcher),
      queryFetch("list", fetcher),
      queryFetch("list", fetcher),
    ]);
    expect([a, b, c]).toEqual([["shared"], ["shared"], ["shared"]]);
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(getQueryCacheStats().deduped).toBe(2);
  });

  it("collapses seven page mounts of the roles list into one request", async () => {
    const fetcher = vi.fn(async () => ["cindy"]);
    // Baseline: seven pages (Knowledge/Channels/Inbox/Roles/Reminders/
    // Templates/TaskReplay) each read the same global role list.
    for (let page = 0; page < 7; page += 1) {
      await queryFetch(queryKeys.roles(), fetcher, { maxAgeMs: 15_000 });
    }
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(getQueryCacheStats().network).toBe(1);
  });

  it("does not dedupe different keys", async () => {
    const fetcher = vi.fn(async (key: string) => [key]);
    await Promise.all([
      queryFetch("tasks", () => fetcher("tasks")),
      queryFetch("roles", () => fetcher("roles")),
    ]);
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it("forces the next read to hit the network after invalidation", async () => {
    const fetcher = vi.fn()
      .mockResolvedValueOnce(["before"])
      .mockResolvedValueOnce(["after"]);
    await queryFetch("tasks", fetcher, { maxAgeMs: 60_000 });
    invalidateQuery("tasks");
    expect(await queryFetch("tasks", fetcher, { maxAgeMs: 60_000 })).toEqual(["after"]);
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it("invalidates child keys when a parent prefix is invalidated", async () => {
    const tasks = vi.fn(async () => ["all"]);
    const scoped = vi.fn(async () => ["scoped"]);
    await queryFetch(queryKeys.tasks(), tasks, { maxAgeMs: 60_000 });
    await queryFetch(queryKeys.tasks({ workspace_id: "ws_1" }), scoped, { maxAgeMs: 60_000 });
    invalidateQuery("tasks");
    await queryFetch(queryKeys.tasks(), tasks, { maxAgeMs: 60_000 });
    await queryFetch(queryKeys.tasks({ workspace_id: "ws_1" }), scoped, { maxAgeMs: 60_000 });
    expect(tasks).toHaveBeenCalledTimes(2);
    expect(scoped).toHaveBeenCalledTimes(2);
  });

  it("drops an in-flight response that was invalidated while running", async () => {
    let resolveSlow: (value: string[]) => void = () => {};
    const slow = new Promise<string[]>((resolve) => { resolveSlow = resolve; });
    const pending = queryFetch("tasks", () => slow, { maxAgeMs: 60_000 });

    invalidateQuery("tasks");
    resolveSlow(["stale"]);
    expect(await pending).toEqual(["stale"]);
    // The stale response must not be cached: the next read issues a new request.
    expect(peekQuery("tasks")).toBeUndefined();
    const fresh = vi.fn(async () => ["fresh"]);
    expect(await queryFetch("tasks", fresh, { maxAgeMs: 60_000 })).toEqual(["fresh"]);
    expect(fresh).toHaveBeenCalledTimes(1);
  });

  it("starts a fresh request for readers that arrive after invalidation of an in-flight read", async () => {
    let resolveOld: (value: string[]) => void = () => {};
    const oldRequest = new Promise<string[]>((resolve) => { resolveOld = resolve; });
    const stale = queryFetch("tasks", () => oldRequest, { maxAgeMs: 60_000 });

    invalidateQuery("tasks");
    const fresh = vi.fn(async () => ["fresh"]);
    const next = queryFetch("tasks", fresh, { maxAgeMs: 60_000 });
    expect(fresh).toHaveBeenCalledTimes(1);

    resolveOld(["stale"]);
    expect(await stale).toEqual(["stale"]);
    expect(await next).toEqual(["fresh"]);
    expect(peekQuery("tasks")).toEqual(["fresh"]);
  });

  it("does not cache failed requests", async () => {
    const fetcher = vi.fn()
      .mockRejectedValueOnce(new Error("boom"))
      .mockResolvedValueOnce(["ok"]);
    await expect(queryFetch("tasks", fetcher)).rejects.toThrow("boom");
    expect(await queryFetch("tasks", fetcher)).toEqual(["ok"]);
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(getQueryCacheStats().failures).toBe(1);
  });
});

describe("queryFetch abort handling (#490)", () => {
  it("keeps a signal-free reader alive and rejects a pre-cancelled read without fetching", async () => {
    const owner = new AbortController();
    const fetcher = vi.fn(async (signal: AbortSignal) => {
      await Promise.resolve();
      signal.throwIfAborted();
      return "ok";
    });
    const first = queryFetch("list", fetcher, { signal: owner.signal });
    const shared = queryFetch("list", fetcher);
    owner.abort();
    await expect(first).rejects.toMatchObject({ name: "AbortError" });
    await expect(shared).resolves.toBe("ok");
    await expect(queryFetch("other", fetcher, { signal: owner.signal }))
      .rejects.toMatchObject({ name: "AbortError" });
    expect(fetcher).toHaveBeenCalledTimes(1);
  });

  it("does not write a late shared result through a session reset", async () => {
    const oldSession = new AbortController();
    let finish!: (value: string) => void;
    const old = new Promise<string>(resolve => { finish = resolve; });
    const first = queryFetch("inbox", () => old, { signal: oldSession.signal });
    const shared = queryFetch("inbox", async () => "unused");
    resetQueryCache();
    const current = await queryFetch("inbox", async () => "new");
    oldSession.abort();
    finish("old");
    await expect(first).rejects.toMatchObject({ name: "AbortError" });
    await expect(shared).resolves.toBe("old");
    expect(current).toBe("new");
    expect(peekQuery("inbox")).toBe("new");
  });

  it("does not dedupe new readers onto an aborted in-flight request", async () => {
    const controller = new AbortController();
    let resolveOld: (value: string[]) => void = () => {};
    const oldRequest = new Promise<string[]>((resolve) => { resolveOld = resolve; });
    const oldFetch = vi.fn(() => oldRequest);
    const stale = queryFetch("list", oldFetch, {
      maxAgeMs: 60_000, signal: controller.signal,
    });

    controller.abort();
    const freshFetch = vi.fn(async () => ["fresh"]);
    const fresh = await queryFetch("list", freshFetch, { maxAgeMs: 60_000 });
    expect(fresh).toEqual(["fresh"]);
    expect(freshFetch).toHaveBeenCalledTimes(1);

    // The aborted request resolving late must not overwrite the fresh value.
    resolveOld(["stale"]);
    expect(await stale).toEqual(["stale"]);
    expect(peekQuery("list")).toEqual(["fresh"]);
    expect(getQueryCacheStats().network).toBe(2);
  });

  it("still serves cache hits after a caller signal aborts", async () => {
    const controller = new AbortController();
    const fetcher = vi.fn(async () => ["cached"]);
    expect(await queryFetch("list", fetcher, {
      maxAgeMs: 60_000, signal: controller.signal,
    })).toEqual(["cached"]);
    controller.abort();
    expect(await queryFetch("list", fetcher, { maxAgeMs: 60_000 })).toEqual(["cached"]);
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
});

it("isolates query values that contain key delimiters while deduplicating exact requests", async () => {
  const single = queryKeys.taskPage({ tag: "review:limit=50" });
  const paged = queryKeys.taskPage({ tag: "review", limit: 50 });
  const requests = [single, paged, paged].map(key => queryFetch(key, async () => key));
  expect(new Set(await Promise.all(requests)).size).toBe(2);
  expect(getQueryCacheStats().network).toBe(2);
  expect(queryKeys.executionSlices("T", "W", { cycle_id: "C&slice_id=S" }))
    .not.toBe(queryKeys.executionSlices("T", "W", { cycle_id: "C", slice_id: "S" }));
  expect(queryKeys.taskTimeline("T", { cursor: "old:after=new" }))
    .not.toBe(queryKeys.taskTimeline("T", { cursor: "old", after_id: "new" }));
});

it("invalidates only the owning task even when another id shares its colon prefix", async () => {
  const first = queryKeys.taskRuns("op");
  const second = queryKeys.taskRuns("op:two");
  await Promise.all([first, second].map(key => queryFetch(key, async () => key)));
  invalidateForEvent("task", { task_id: "op" });
  expect(peekQuery(second)).toBe(second);
  invalidateForEvent("task", { task_id: "op:two" });
  expect(peekQuery(second)).toBeUndefined();
});
