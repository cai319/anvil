import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  RefreshCoordinator,
  matchesTaskEvent,
  taskEventTaskId,
  taskEventVersion,
  type CoordinatorEvent,
} from "./refreshCoordinator";

function taskEvent(payload: Record<string, unknown>, at = "2026-01-01T00:00:00Z"): CoordinatorEvent {
  return { topic: "task", payload, at };
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-01-01T00:00:00.000Z"));
});

afterEach(() => {
  vi.useRealTimers();
});

async function flush() {
  await vi.advanceTimersByTimeAsync(0);
  for (let i = 0; i < 5; i += 1) await Promise.resolve();
  await vi.advanceTimersByTimeAsync(0);
  for (let i = 0; i < 5; i += 1) await Promise.resolve();
}

describe("task event exact matching (#450)", () => {
  it("matches canonical task_id and legacy id payloads", () => {
    expect(taskEventTaskId({ task_id: "T-1" })).toBe("T-1");
    expect(taskEventTaskId({ id: "T-2" })).toBe("T-2");
    expect(taskEventTaskId({ task_id: "T-1", id: "ignored" })).toBe("T-1");
    expect(taskEventTaskId({})).toBeNull();
    expect(taskEventVersion({ version: "v1" })).toBe("v1");
    expect(taskEventVersion({ updated_at: "2026-01-01T00:00:00+00:00" }))
      .toBe("2026-01-01T00:00:00+00:00");
  });

  it("accepts only the matching task id", () => {
    expect(matchesTaskEvent(taskEvent({ id: "T-1" }), { taskId: "T-1" })).toBe(true);
    expect(matchesTaskEvent(taskEvent({ task_id: "T-1" }), { taskId: "T-1" })).toBe(true);
    expect(matchesTaskEvent(taskEvent({ id: "T-2" }), { taskId: "T-1" })).toBe(false);
    expect(matchesTaskEvent(
      { topic: "tick", payload: { task_id: "T-1" } }, { taskId: "T-1" },
    )).toBe(false);
  });

  it("rejects stale or already-applied task versions and accepts newer ones", () => {
    const target = { taskId: "T-1", version: "2026-01-01T00:00:10+00:00" };
    expect(matchesTaskEvent(
      taskEvent({ task_id: "T-1", version: "2026-01-01T00:00:10+00:00" }), target,
    )).toBe(false);
    expect(matchesTaskEvent(
      taskEvent({ task_id: "T-1", version: "2026-01-01T00:00:09+00:00" }), target,
    )).toBe(false);
    expect(matchesTaskEvent(
      taskEvent({ task_id: "T-1", version: "2026-01-01T00:00:11+00:00" }), target,
    )).toBe(true);
    expect(matchesTaskEvent(
      taskEvent({ task_id: "T-1", version: "2026-01-01T00:00:11+00:00" }),
      { taskId: "T-1", version: 3 },
    )).toBe(false);
  });

  it("normalizes ISO timezone/format variants and backend monotonic suffixes", () => {
    const target = { taskId: "T-1", version: "2026-01-01T00:00:10Z" };
    // Same instant with +00:00 offset is equal, not newer.
    expect(matchesTaskEvent(
      taskEvent({ task_id: "T-1", version: "2026-01-01T00:00:10+00:00" }),
      target,
    )).toBe(false);
    // Backend suffix makes a same-millisecond event strictly newer even when
    // the timestamp serialization differs (Windows coarse clock).
    expect(matchesTaskEvent(
      taskEvent({ task_id: "T-1", version: "2026-01-01T00:00:10+00:00#000000000001" }),
      target,
    )).toBe(true);
    expect(matchesTaskEvent(
      taskEvent({ task_id: "T-1", version: "2026-01-01T00:00:09.999Z#000000000009" }),
      target,
    )).toBe(false);
  });

  it("supports numeric task versions and legacy version-less events", () => {
    expect(matchesTaskEvent(
      taskEvent({ task_id: "T-1", version: 5 }), { taskId: "T-1", version: 4 },
    )).toBe(true);
    expect(matchesTaskEvent(
      taskEvent({ task_id: "T-1", version: 4 }), { taskId: "T-1", version: 4 },
    )).toBe(false);
    expect(matchesTaskEvent(
      taskEvent({ task_id: "T-1", version: 4 }), { taskId: "T-1", version: "4" },
    )).toBe(false);
    // Legacy publishers without a version still refresh on exact task id.
    expect(matchesTaskEvent(
      taskEvent({ task_id: "T-1" }), { taskId: "T-1", version: 4 },
    )).toBe(true);
  });
});

describe("RefreshCoordinator coalescing and subscribers", () => {
  it("coalesces multiple matching events in one tick into one refresh", async () => {
    const coordinator = new RefreshCoordinator();
    const refresh = vi.fn(async () => {});
    coordinator.subscribe({
      refresh,
      match: (ev) => matchesTaskEvent(ev, { taskId: "T-1" }),
      minGapMs: 1_000,
      initial: false,
    });
    coordinator.notifyEvent(taskEvent({ task_id: "T-1", kind: "comment" }));
    coordinator.notifyEvent(taskEvent({ task_id: "T-1", kind: "mention" }));
    coordinator.notifyEvent({ topic: "tick", payload: {} });
    await flush();
    expect(refresh).toHaveBeenCalledTimes(1);

    // A second burst after the minimum gap runs once more, not per event.
    vi.setSystemTime(new Date("2026-01-01T00:00:02.000Z"));
    coordinator.notifyEvent(taskEvent({ task_id: "T-1", kind: "comment" }));
    coordinator.notifyEvent(taskEvent({ task_id: "T-1", kind: "comment" }));
    await flush();
    expect(refresh).toHaveBeenCalledTimes(2);
    coordinator.dispose();
  });

  it("runs multiple consumers of one task scope in a single refresh cycle", async () => {
    const coordinator = new RefreshCoordinator();
    const signals: AbortSignal[] = [];
    const a = vi.fn(async ({ signal }: { signal: AbortSignal }) => { signals.push(signal); });
    const b = vi.fn(async ({ signal }: { signal: AbortSignal }) => { signals.push(signal); });
    coordinator.subscribe({
      refresh: a,
      match: (ev) => matchesTaskEvent(ev, { taskId: "T-1" }),
      initial: false,
    });
    coordinator.subscribe({
      refresh: b,
      match: (ev) => matchesTaskEvent(ev, { taskId: "T-1" }),
      initial: false,
    });
    coordinator.notifyEvent(taskEvent({ task_id: "T-1" }));
    await flush();
    expect(a).toHaveBeenCalledTimes(1);
    expect(b).toHaveBeenCalledTimes(1);
    // One shared cycle/abort signal means one coordinated refresh tick.
    expect(signals).toHaveLength(2);
    expect(signals[0]).toBe(signals[1]);
    coordinator.dispose();
  });

  it("does not run a disabled subscriber or non-matching event", async () => {
    const coordinator = new RefreshCoordinator();
    const disabled = vi.fn(async () => {});
    const otherTask = vi.fn(async () => {});
    coordinator.subscribe({
      refresh: disabled,
      match: () => true,
      enabled: false,
      initial: false,
    });
    coordinator.subscribe({
      refresh: otherTask,
      match: (ev) => matchesTaskEvent(ev, { taskId: "T-2" }),
      initial: false,
    });
    coordinator.notifyEvent(taskEvent({ task_id: "T-1" }));
    await flush();
    expect(disabled).not.toHaveBeenCalled();
    expect(otherTask).not.toHaveBeenCalled();
    coordinator.dispose();
  });
});

describe("RefreshCoordinator visibility, polling and reconnection", () => {
  it("does not poll or refresh while hidden and pulls once on restore", async () => {
    const coordinator = new RefreshCoordinator();
    const refresh = vi.fn(async () => {});
    coordinator.subscribe({
      refresh,
      topics: ["task", "tick"],
      pollMs: 1_000,
      tickMinGapMs: 10_000,
      minGapMs: 1_000,
      initial: false,
    });
    coordinator.setVisible(false);
    coordinator.notifyEvent(taskEvent({ task_id: "T-1" }));
    coordinator.notifyEvent({ topic: "tick", payload: {} });
    await vi.advanceTimersByTimeAsync(10_000);
    expect(refresh).not.toHaveBeenCalled();

    // visibilitychange + focus both report visible; only one restore refresh.
    coordinator.setVisible(true);
    coordinator.setVisible(true);
    await flush();
    expect(refresh).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(1_000);
    await flush();
    await flush();
    expect(refresh).toHaveBeenCalledTimes(2);
    coordinator.dispose();
  });

  it("defers an initial refresh while hidden until visible once", async () => {
    const coordinator = new RefreshCoordinator();
    const refresh = vi.fn(async () => {});
    coordinator.setVisible(false);
    coordinator.subscribe({
      refresh,
      initial: true,
      pollMs: null,
    });
    await vi.advanceTimersByTimeAsync(5_000);
    expect(refresh).not.toHaveBeenCalled();
    coordinator.setVisible(true);
    coordinator.setVisible(true);
    await flush();
    expect(refresh).toHaveBeenCalledTimes(1);
    coordinator.dispose();
  });

  it("does not create polling requests for a terminal task (pollMs null, no tick)", async () => {
    const coordinator = new RefreshCoordinator();
    const refresh = vi.fn(async () => {});
    coordinator.subscribe({
      refresh,
      match: (ev) => matchesTaskEvent(ev, { taskId: "T-1" }),
      pollMs: null,
      minGapMs: 1_000,
      initial: false,
    });
    await vi.advanceTimersByTimeAsync(120_000);
    coordinator.notifyEvent({ topic: "tick", payload: {} });
    await flush();
    expect(refresh).not.toHaveBeenCalled();

    // An exact task event still补拉s for a terminal task.
    coordinator.notifyEvent(taskEvent({ task_id: "T-1", status: "done" }));
    await flush();
    expect(refresh).toHaveBeenCalledTimes(1);
    coordinator.dispose();
  });

  it("pulls once per reconnection and once more if a refresh was in flight", async () => {
    const coordinator = new RefreshCoordinator();
    let resolveFirst: () => void = () => {};
    const refresh = vi.fn(() => new Promise<void>((resolve) => {
      if (refresh.mock.calls.length === 1) resolveFirst = resolve;
      else resolve();
    }));
    coordinator.subscribe({ refresh, initial: false });
    coordinator.notifyEvent({ topic: "connected", payload: {} });
    await flush();
    expect(refresh).toHaveBeenCalledTimes(1);

    // Duplicate reconnect signals while the first pull is in flight collapse
    // into exactly one follow-up refresh.
    coordinator.notifyEvent({ topic: "connected", payload: {} });
    coordinator.notifyEvent({ topic: "connected", payload: {} });
    coordinator.notifyEvent({ topic: "connected", payload: {} });
    resolveFirst();
    await flush();
    expect(refresh).toHaveBeenCalledTimes(2);
    await flush();
    expect(refresh).toHaveBeenCalledTimes(2);
    coordinator.dispose();
  });
});

describe("RefreshCoordinator stale request abort/discard", () => {
  it("aborts an active refresh on reset and discards its late completion", async () => {
    const coordinator = new RefreshCoordinator();
    let resolveStale: () => void = () => {};
    const signals: AbortSignal[] = [];
    const refresh = vi.fn(({ signal }: { signal: AbortSignal }) => {
      signals.push(signal);
      if (signals.length === 1) {
        return new Promise<void>((resolve) => { resolveStale = resolve; });
      }
      return Promise.resolve();
    });
    coordinator.subscribe({ refresh, initial: false });
    coordinator.notifyEvent({ topic: "connected", payload: {} });
    await flush();
    expect(signals).toHaveLength(1);

    coordinator.reset();
    expect(signals[0].aborted).toBe(true);

    // A fresh cycle after reset uses a new signal and is not blocked by the
    // stale promise; its late resolution must not trigger an extra cycle.
    coordinator.notifyEvent({ topic: "connected", payload: {} });
    await flush();
    expect(signals).toHaveLength(2);
    expect(signals[1]).not.toBe(signals[0]);
    resolveStale();
    await flush();
    expect(refresh).toHaveBeenCalledTimes(2);
    coordinator.dispose();
  });

  it("aborts active work and stops scheduling after dispose", async () => {
    const coordinator = new RefreshCoordinator();
    let signal: AbortSignal | null = null;
    const refresh = vi.fn(({ signal: s }: { signal: AbortSignal }) => {
      signal = s;
      return new Promise<void>(() => {});
    });
    const unsub = coordinator.subscribe({ refresh, initial: false });
    coordinator.notifyEvent({ topic: "connected", payload: {} });
    await flush();
    expect(signal).not.toBeNull();
    expect(signal!.aborted).toBe(false);

    unsub();
    expect(signal!.aborted).toBe(true);
    coordinator.notifyEvent({ topic: "connected", payload: {} });
    await flush();
    expect(refresh).toHaveBeenCalledTimes(1);
    coordinator.dispose();
  });

  it("aborts in-flight work when the last subscriber unsubscribes", async () => {
    const coordinator = new RefreshCoordinator();
    let signal: AbortSignal | null = null;
    const refresh = vi.fn(({ signal: s }: { signal: AbortSignal }) => {
      signal = s;
      return new Promise<void>(() => {});
    });
    const unsub = coordinator.subscribe({ refresh, initial: false });
    coordinator.notifyEvent({ topic: "connected", payload: {} });
    await flush();
    unsub();
    expect(signal!.aborted).toBe(true);
  });
});
