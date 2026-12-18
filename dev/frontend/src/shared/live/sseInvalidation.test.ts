import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { invalidateForAnvilEvent } from "./sse";
import { RefreshCoordinator, matchesTaskEvent } from "./refreshCoordinator";
import {
  getQueryCacheStats,
  peekQuery,
  queryFetch,
  resetQueryCache,
  setQueryCacheEnabled,
} from "../data/queryCache";

beforeEach(() => {
  setQueryCacheEnabled(true);
  resetQueryCache();
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-01-01T00:00:00.000Z"));
});

afterEach(() => {
  vi.useRealTimers();
  resetQueryCache();
});

async function warm(key: string, value: unknown) {
  await queryFetch(key, async () => value, { maxAgeMs: 60_000 });
}

async function flush() {
  await vi.advanceTimersByTimeAsync(0);
  for (let i = 0; i < 5; i += 1) await Promise.resolve();
  await vi.advanceTimersByTimeAsync(0);
}

describe("scoped SSE cache invalidation (#490)", () => {
  it("evicts only the task named by a task event plus its jobs", async () => {
    await warm("task:T1:timeline", ["t1"]);
    await warm("task:T1:workflow:W1:cycles", { cycles: [] });
    await warm("job:task:T1:check", []);
    await warm("task:T2:timeline", ["t2"]);
    await warm("job:task:T2:poc:F2", []);

    invalidateForAnvilEvent({
      topic: "task",
      payload: { task_id: "T1", workflow_id: "W1", kind: "step" },
    });

    expect(peekQuery("task:T1:timeline")).toBeUndefined();
    expect(peekQuery("task:T1:workflow:W1:cycles")).toBeUndefined();
    expect(peekQuery("job:task:T1:check")).toBeUndefined();
    // Another task's detail and job caches survive the event.
    expect(peekQuery("task:T2:timeline")).toEqual(["t2"]);
    expect(peekQuery("job:task:T2:poc:F2")).toEqual([]);
  });

  it("supports legacy task events carrying only id", async () => {
    await warm("task:T9:runs", []);
    invalidateForAnvilEvent({ topic: "task", payload: { id: "T9" } });
    expect(peekQuery("task:T9:runs")).toBeUndefined();
  });

  it("still evicts all shared roots on reconnect", async () => {
    await warm("task:T1:timeline", []);
    await warm("task:T2:timeline", []);
    await warm("roles", []);
    await warm("job:J1", { id: "J1" });

    invalidateForAnvilEvent({ topic: "connected", payload: {} });

    expect(peekQuery("task:T1:timeline")).toBeUndefined();
    expect(peekQuery("task:T2:timeline")).toBeUndefined();
    expect(peekQuery("roles")).toBeUndefined();
    expect(peekQuery("job:J1")).toBeUndefined();
  });
});

describe("SSE reconnect and out-of-order delivery", () => {
  it("pulls once after reconnect and rejects stale or duplicate task versions", async () => {
    const coordinator = new RefreshCoordinator();
    let version: string = "2026-01-01T00:00:10Z";
    const refresh = vi.fn(async () => {});
    coordinator.subscribe({
      refresh,
      match: (ev) => matchesTaskEvent(ev, { taskId: "T1", version }),
      minGapMs: 1_000,
      initial: false,
    });

    // Newer event triggers one cycle; its completion advances the task version.
    coordinator.notifyEvent({
      topic: "task",
      payload: { task_id: "T1", version: "2026-01-01T00:00:12Z" },
    });
    await flush();
    expect(refresh).toHaveBeenCalledTimes(1);
    version = "2026-01-01T00:00:12Z";

    // Out-of-order delayed older event and duplicate event are both ignored.
    coordinator.notifyEvent({
      topic: "task",
      payload: { task_id: "T1", version: "2026-01-01T00:00:11Z" },
    });
    coordinator.notifyEvent({
      topic: "task",
      payload: { task_id: "T1", version: "2026-01-01T00:00:12Z" },
    });
    await flush();
    expect(refresh).toHaveBeenCalledTimes(1);

    // A strictly newer event still refreshes, and reconnect collapses into one pull.
    coordinator.notifyEvent({
      topic: "task",
      payload: { task_id: "T1", version: "2026-01-01T00:00:13Z" },
    });
    await vi.advanceTimersByTimeAsync(1_000);
    await flush();
    expect(refresh).toHaveBeenCalledTimes(2);

    coordinator.notifyEvent({ topic: "connected", payload: {} });
    coordinator.notifyEvent({ topic: "connected", payload: {} });
    await flush();
    expect(refresh).toHaveBeenCalledTimes(3);

    // Events for another task never trigger this task's subscriber.
    coordinator.notifyEvent({
      topic: "task",
      payload: { task_id: "T2", version: "2026-01-01T00:00:20Z" },
    });
    await flush();
    expect(refresh).toHaveBeenCalledTimes(3);
    coordinator.dispose();
  });

  it("does not overwrite a refreshed cache with an older in-flight response", async () => {
    let resolveOld: (value: string[]) => void = () => {};
    const oldRequest = new Promise<string[]>((resolve) => { resolveOld = resolve; });
    const stale = queryFetch("task:T1:timeline", () => oldRequest, { maxAgeMs: 60_000 });

    // A newer SSE event evicts the old cache epoch; a fresh read starts.
    invalidateForAnvilEvent({ topic: "task", payload: { task_id: "T1" } });
    const fresh = await queryFetch(
      "task:T1:timeline", async () => ["fresh"], { maxAgeMs: 60_000 },
    );
    expect(fresh).toEqual(["fresh"]);

    resolveOld(["stale"]);
    expect(await stale).toEqual(["stale"]);
    // The late response is discarded and the newer value remains cached.
    expect(peekQuery("task:T1:timeline")).toEqual(["fresh"]);
    await queryFetch("task:T1:timeline", async () => ["unexpected"], { maxAgeMs: 60_000 });
    expect(getQueryCacheStats().network).toBe(2);
  });
});
