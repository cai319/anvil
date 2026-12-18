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
      if (url.includes("/role-states")) {
        return okResponse({ task_id: "T1", roles: [] });
      }
      if (url.includes("/timeline")) {
        return okResponse({ items: [], next_cursor: null, has_more: false });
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
});
