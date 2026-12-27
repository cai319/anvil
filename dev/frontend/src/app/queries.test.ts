import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

function memoryStorage() {
  const store = new Map<string, string>();
  return {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => { store.set(key, value); },
    removeItem: (key: string) => { store.delete(key); },
    clear: () => { store.clear(); },
  };
}

function okResponse(body: unknown = {}): Response {
  return {
    ok: true,
    status: 200,
    statusText: "OK",
    json: async () => body,
    text: async () => JSON.stringify(body),
  } as unknown as Response;
}

const RUNTIMES = [
  { role_slug: "dev", status: "idle" },
  { role_slug: "qa", status: "busy" },
];

describe("shared query cache across consumers (#450)", () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.resetModules();
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-01-01T00:00:00.000Z"));
    fetchMock = vi.fn(async (url: string) => {
      if (url.includes("/roles/runtime")) return okResponse(RUNTIMES);
      if (url.includes("/runs?active=true")) return okResponse([]);
      if (url.includes("/tasks/page")) {
        return okResponse({ items: [], next_cursor: null, has_more: false, total: 0 });
      }
      if (url.includes("/runs?task_id=")) return okResponse([]);
      if (url.includes("/workflow/summary")) {
        return okResponse({ id: "W1", task_id: "T1", status: "running", steps: [] });
      }
      if (url.includes("/workflow")) {
        return okResponse({ id: "W1", task_id: "T1", status: "running", steps: [] });
      }
      if (url.includes("/workflows")) return okResponse([]);
      if (url.includes("/leases")) {
        return okResponse({ task_id: "T1", leases: [] });
      }
      if (url.includes("/slices") && url.includes("/workflows/W1/")) {
        return okResponse({ loops: [], cycles: [], slices: [] });
      }
      if (url.includes("/metrics")) {
        return okResponse({ steps: { total: 0, done: 0 } });
      }
      if (url.includes("/graph?mode=")) return okResponse({ nodes: [] });
      if (url.includes("/cycles")) {
        return okResponse({
          workflow_id: "W1", cycles: [], loops: [],
          total: 0, limit: null, offset: 0,
        });
      }
      if (url.includes("/execution-slices")) {
        return okResponse({
          workflow_id: "W1", slices: [],
          total: 0, limit: null, offset: 0,
        });
      }
      if (url.includes("/role-states")) {
        return okResponse({ task_id: "T1", roles: [] });
      }
      if (url.includes("/timeline")) {
        return okResponse({ items: [], next_cursor: null, has_more: false });
      }
      if (url.includes("/check-jobs")) return okResponse([]);
      if (url.includes("/poc-jobs")) return okResponse([]);
      if (url.includes("/jobs/")) {
        return okResponse({ id: "J1", kind: "task.delete_cleanup", status: "running" });
      }
      return okResponse({});
    });
    vi.stubGlobal("localStorage", memoryStorage());
    vi.stubGlobal("window", { fetch: fetchMock });
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("dedupes concurrent /roles/runtime reads from task detail and lobby consumers", async () => {
    const { queries } = await import("./queries");
    const { getQueryCacheStats } = await import("../shared/data/queryCache");

    const [taskDetail, lobby] = await Promise.all([
      queries.roleRuntimes(),
      queries.roleRuntimes(),
    ]);
    expect(taskDetail).toEqual(RUNTIMES);
    expect(lobby).toEqual(RUNTIMES);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(getQueryCacheStats()).toMatchObject({ network: 1, deduped: 1 });

    // A second read inside the same tick reuses the shared cache value.
    await queries.roleRuntimes();
    expect(fetchMock).toHaveBeenCalledTimes(1);

    const { getQueryCacheStats: statsAfter } = await import("../shared/data/queryCache");
    expect(statsAfter().hits).toBe(1);
  });

  it("invalidates the shared role runtime cache on task SSE events", async () => {
    const { queries } = await import("./queries");
    const { invalidateForEvent } = await import("../shared/data/queryCache");

    await queries.roleRuntimes();
    await queries.roleRuntimes();
    expect(fetchMock).toHaveBeenCalledTimes(1);

    invalidateForEvent("task");
    await queries.roleRuntimes();
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("dedupes task detail resources and invalidates them on task events", async () => {
    const { queries } = await import("./queries");
    const { invalidateForEvent } = await import("../shared/data/queryCache");

    const timelineUrl = "/api/v1/tasks/T1/timeline?limit=50&after_id=activity-1";
    const [a, b] = await Promise.all([
      queries.taskTimeline("T1", { limit: 50, after_id: "activity-1" }),
      queries.taskTimeline("T1", { limit: 50, after_id: "activity-1" }),
    ]);
    expect(a).toEqual({ items: [], next_cursor: null, has_more: false });
    expect(b).toEqual(a);
    expect(fetchMock.mock.calls.filter(([u]) => u === timelineUrl)).toHaveLength(1);

    await Promise.all([
      queries.taskRuns("T1"),
      queries.taskRuns("T1"),
      queries.taskWorkflowSummary("T1"),
      queries.taskWorkflowSummary("T1"),
      queries.taskRoleStates("T1"),
      queries.taskRoleStates("T1"),
    ]);
    expect(fetchMock.mock.calls.filter(([u]) => String(u).includes("/runs?task_id=T1"))).toHaveLength(1);
    expect(fetchMock.mock.calls.filter(([u]) => String(u).includes("/workflow/summary"))).toHaveLength(1);
    expect(fetchMock.mock.calls.filter(([u]) => String(u).includes("/role-states"))).toHaveLength(1);

    invalidateForEvent("task");
    await queries.taskTimeline("T1", { limit: 50, after_id: "activity-1" });
    expect(fetchMock.mock.calls.filter(([u]) => u === timelineUrl)).toHaveLength(2);

    // A different incremental anchor is a different cache key.
    await queries.taskTimeline("T1", { limit: 50, after_id: "activity-2" });
    expect(fetchMock.mock.calls.filter(([u]) =>
      u === "/api/v1/tasks/T1/timeline?limit=50&after_id=activity-2")).toHaveLength(1);
  });

  it("shares lobby active-runs and task-page reads across consumers", async () => {
    const { queries } = await import("./queries");
    const { invalidateForEvent } = await import("../shared/data/queryCache");

    await Promise.all([queries.activeRuns(), queries.activeRuns()]);
    expect(fetchMock.mock.calls.filter(([u]) => String(u).includes("/runs?active=true"))).toHaveLength(1);

    const params = { scope: "active" as const, limit: 50 };
    await Promise.all([queries.tasksPage(params), queries.tasksPage(params)]);
    expect(fetchMock.mock.calls.filter(([u]) => String(u).includes("/tasks/page"))).toHaveLength(1);

    invalidateForEvent("task");
    await queries.tasksPage(params);
    await queries.activeRuns();
    expect(fetchMock.mock.calls.filter(([u]) => String(u).includes("/tasks/page"))).toHaveLength(2);
    expect(fetchMock.mock.calls.filter(([u]) => String(u).includes("/runs?active=true"))).toHaveLength(2);
  });

  it("bypasses the shared cache when the rollback flag disables it", async () => {
    const { queries } = await import("./queries");
    const { setQueryCacheEnabled } = await import("../shared/data/queryCache");
    setQueryCacheEnabled(false);
    await queries.roleRuntimes();
    await queries.roleRuntimes();
    expect(fetchMock.mock.calls.filter(([u]) => String(u).includes("/roles/runtime"))).toHaveLength(2);
  });

  it("coalesces and caches workflow detail/slices/execution resources under the task scope (#490)", async () => {
    const { queries } = await import("./queries");
    const { getQueryCacheStats } = await import("../shared/data/queryCache");

    await Promise.all([
      queries.taskWorkflowDetail("T1"),
      queries.taskWorkflowDetail("T1"),
      queries.taskWorkflowHistory("T1"),
      queries.taskWorkflowHistory("T1"),
      queries.taskLeases("T1"),
      queries.taskLeases("T1"),
      queries.workflowSlices("T1", "W1"),
      queries.workflowSlices("T1", "W1"),
      queries.workflowMetrics("T1", "W1"),
      queries.workflowMetrics("T1", "W1"),
      queries.workflowGraph("T1", "W1", "diff"),
      queries.workflowGraph("T1", "W1", "diff"),
      queries.executionCycles("T1", "W1"),
      queries.executionCycles("T1", "W1"),
      queries.executionSlices("T1", "W1"),
      queries.executionSlices("T1", "W1"),
    ]);

    const count = (needle: string) => fetchMock.mock.calls
      .filter(([u]) => String(u).includes(needle)).length;
    expect(count("/tasks/T1/workflow?")).toBe(0);
    expect(fetchMock.mock.calls.filter(([u]) => /\/tasks\/T1\/workflow$/.test(String(u)))).toHaveLength(1);
    expect(fetchMock.mock.calls.filter(([u]) => /\/tasks\/T1\/workflows$/.test(String(u)))).toHaveLength(1);
    expect(fetchMock.mock.calls.filter(([u]) => /\/tasks\/T1\/leases$/.test(String(u)))).toHaveLength(1);
    expect(count("/workflows/W1/slices")).toBe(1);
    expect(count("/workflows/W1/metrics")).toBe(1);
    expect(count("/workflows/W1/graph?mode=diff")).toBe(1);
    expect(count("/workflows/W1/cycles")).toBe(1);
    expect(count("/workflows/W1/execution-slices")).toBe(1);

    // A repeat read inside the cache window reuses the value without a request.
    const before = fetchMock.mock.calls.length;
    await queries.taskWorkflowDetail("T1");
    await queries.workflowSlices("T1", "W1");
    await queries.executionCycles("T1", "W1");
    expect(fetchMock.mock.calls.length).toBe(before);
    expect(getQueryCacheStats().network).toBe(8);

    // Different execution query params get their own key instead of clobbering.
    await queries.executionCycles("T1", "W1", { limit: 50 });
    await queries.executionCycles("T1", "W1", { limit: 50 });
    expect(count("/workflows/W1/cycles?limit=50")).toBe(1);
  });

  it("scopes workflow cache eviction to the task named by an SSE task event (#490)", async () => {
    const { queries } = await import("./queries");
    const { invalidateForEvent } = await import("../shared/data/queryCache");

    await queries.taskWorkflowDetail("T1");
    await queries.taskWorkflowDetail("T2");
    expect(fetchMock.mock.calls.filter(([u]) => /\/tasks\/T[12]\/workflow$/.test(String(u)))).toHaveLength(2);

    invalidateForEvent("task", { task_id: "T1" });
    await queries.taskWorkflowDetail("T1");
    await queries.taskWorkflowDetail("T2");
    expect(fetchMock.mock.calls.filter(([u]) => /\/tasks\/T1\/workflow$/.test(String(u)))).toHaveLength(2);
    expect(fetchMock.mock.calls.filter(([u]) => /\/tasks\/T2\/workflow$/.test(String(u)))).toHaveLength(1);
  });

  it("dedupes and invalidates job panel reads without evicting other tasks (#490)", async () => {
    const { queries } = await import("./queries");
    const { invalidateForMutation } = await import("../shared/data/queryCache");

    await Promise.all([queries.checkJobs("T1"), queries.checkJobs("T1")]);
    await Promise.all([queries.pocJobs("T1", "F1"), queries.pocJobs("T1", "F1")]);
    await Promise.all([queries.backgroundJob("J1"), queries.backgroundJob("J1")]);
    expect(fetchMock.mock.calls.filter(([u]) => String(u).includes("/check-jobs?task_id=T1"))).toHaveLength(1);
    expect(fetchMock.mock.calls.filter(([u]) => String(u).includes("/poc-jobs?"))).toHaveLength(1);
    expect(fetchMock.mock.calls.filter(([u]) => String(u).includes("/jobs/J1"))).toHaveLength(1);

    invalidateForMutation("POST", "/check-jobs/j1/approve");
    await queries.checkJobs("T1");
    expect(fetchMock.mock.calls.filter(([u]) => String(u).includes("/check-jobs?task_id=T1"))).toHaveLength(2);
  });

  it("keeps the first-screen shared query budget bounded (#490)", async () => {
    const { queries } = await import("./queries");
    const load = () => Promise.all([
      queries.tasksPage({ scope: "active", limit: 50 }),
      queries.roles(),
      queries.activeRuns(),
      queries.channels(),
      queries.roleRuntimes(),
      queries.freeze(),
      queries.tokens(),
    ]);
    // Two consumers mounting the same first screen coalesce to 7 requests.
    await Promise.all([load(), load()]);
    expect(fetchMock.mock.calls.length).toBe(7);
    // Re-mount inside the cache window issues no additional requests.
    await load();
    expect(fetchMock.mock.calls.length).toBe(7);
  });

  it.each([0, 1])("cancels subscriber %i without cancelling its peer", async index => {
    const { queries } = await import("./queries");
    let finish!: (value: Response) => void;
    const response = new Promise<Response>(resolve => { finish = resolve; });
    fetchMock.mockImplementation((_url: string, init: RequestInit) => {
      const signal = init.signal!;
      return Promise.race([response, new Promise<Response>((_, reject) => {
        signal.addEventListener("abort", () => reject(signal.reason), { once: true });
      })]);
    });
    const readers = [new AbortController(), new AbortController()];
    const results = readers.map(reader => queries.roleRuntimes({ signal: reader.signal }));
    const completed = Promise.allSettled(results);
    readers[index].abort();
    const abortedWhileShared = fetchMock.mock.calls[0][1].signal.aborted;
    finish(okResponse(RUNTIMES));
    const statuses = await completed;
    expect(abortedWhileShared).toBe(false);
    expect(statuses[index]).toMatchObject({ status: "rejected", reason: { name: "AbortError" } });
    expect(statuses[1-index]).toEqual({ status: "fulfilled", value: RUNTIMES });
    expect(await queries.roleRuntimes()).toEqual(RUNTIMES);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("only aborts the underlying request after the final reader leaves", async () => {
    const { queries } = await import("./queries");
    fetchMock.mockImplementation((_url: string, init: RequestInit) =>
      new Promise((_, reject) => init.signal!.addEventListener("abort", () => reject(init.signal!.reason))));
    const a = new AbortController();
    const b = new AbortController();
    const completed = Promise.allSettled([a, b].map(({ signal }) => queries.taskWorkflowDetail("T1", { signal })));
    const underlying = fetchMock.mock.calls[0][1].signal;
    a.abort();
    const abortedWhileShared = underlying.aborted;
    b.abort();
    expect((await completed).map(r => r.status)).toEqual(["rejected", "rejected"]);
    expect(abortedWhileShared).toBe(false);
    expect(underlying.aborted).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("does not attach a remounted inbox to the previous aborted request", async () => {
    const { queries } = await import("./queries");
    const { api } = await import("./api");
    const response = { count: 0, notice_count: 0, items: [] };
    let finish!: (v: typeof response) => void;
    const stale = new Promise<typeof response>(resolve => { finish = resolve; });
    const read = vi.spyOn(api, "getInbox").mockReturnValueOnce(stale).mockResolvedValue(response);
    const first = new AbortController();
    const pending = queries.inbox({ signal: first.signal });
    first.abort();
    const next = queries.inbox({ signal: new AbortController().signal });
    finish({ ...response, count: 3 });
    await pending;
    expect((await next).count).toBe(0);
    expect(read).toHaveBeenCalledTimes(2);
    read.mockRestore();
  });

  it("forwards coordinator abort signals to in-flight workflow reads (#490)", async () => {
    const { queries } = await import("./queries");
    const { isAbortError } = await import("../shared/api/requestControl");
    fetchMock.mockImplementation((_url: string, init?: RequestInit) => new Promise((_, reject) => {
      init?.signal?.addEventListener("abort", () => {
        reject(new DOMException("aborted", "AbortError"));
      });
    }));
    const controller = new AbortController();
    const pending = queries.taskWorkflowDetail("T1", { signal: controller.signal });
    // Let authFetch attach its combined signal before aborting.
    await Promise.resolve();
    await Promise.resolve();
    controller.abort();
    const error = await pending.catch((err) => err);
    expect(isAbortError(error)).toBe(true);
  });

  it("keeps the workflow initial-view request count inside the budget (#490)", async () => {
    const { queries } = await import("./queries");
    const { invalidateForEvent } = await import("../shared/data/queryCache");
    const { shouldLoadWorkflowDetail, workflowSummaryFingerprint }
      = await import("../features/tasks/model/taskWorkflowRefresh");

    const loadWorkflowView = async () => {
      const summary = await queries.taskWorkflowSummary("T1");
      await Promise.all([
        queries.taskWorkflowDetail("T1"),
        queries.taskWorkflowHistory("T1"),
        queries.taskLeases("T1"),
        queries.workflowMetrics("T1", summary.id),
        queries.workflowGraph("T1", summary.id, "diff"),
        queries.workflowSlices("T1", summary.id),
        queries.executionCycles("T1", summary.id),
        queries.executionSlices("T1", summary.id),
      ]);
      return summary;
    };

    const summary = await loadWorkflowView();
    // 1 summary + 8 full-view requests; concurrent duplicates coalesce.
    expect(fetchMock.mock.calls.length).toBe(9);

    // A repeated poll whose summary fingerprint is unchanged refetches only
    // the compact summary — never the full detail/slices/execution payloads.
    await queries.taskWorkflowSummary("T1");
    expect(fetchMock.mock.calls.length).toBe(9);
    expect(shouldLoadWorkflowDetail({
      summary,
      loadedFingerprint: workflowSummaryFingerprint(summary),
      tab: "workflow",
    })).toBe(false);

    // After an SSE task event the affected task refreshes, staying within the
    // same per-refresh budget again.
    invalidateForEvent("task", { task_id: "T1" });
    await loadWorkflowView();
    expect(fetchMock.mock.calls.length).toBe(18);
  });
});
