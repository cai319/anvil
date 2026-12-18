import { beforeEach, describe, expect, it } from "vitest";

import {
  getRequestStats,
  markFirstLoadReady,
  markFirstLoadStarted,
  recordRequest,
  resetRequestTiming,
  setRequestTimingEnabled,
} from "./requestTiming";

describe("requestTiming", () => {
  beforeEach(() => {
    resetRequestTiming();
    setRequestTimingEnabled(true);
  });

  it("counts requests by normalized path and method", () => {
    recordRequest({
      url: "http://localhost:7317/api/v1/tasks?include_archived=1",
      method: "GET",
      startedAt: 100,
      endedAt: 140,
      status: 200,
      ok: true,
    });
    recordRequest({
      url: "/api/v1/tasks/T-1",
      method: "PATCH",
      startedAt: 150,
      endedAt: 180,
      status: 200,
      ok: true,
    });
    recordRequest({
      url: "/api/v1/tasks",
      method: "GET",
      startedAt: 200,
      endedAt: 260,
      status: 500,
      ok: false,
    });

    const stats = getRequestStats();
    expect(stats.total).toBe(3);
    expect(stats.byPath["/api/v1/tasks"]).toBe(2);
    expect(stats.byPath["/api/v1/tasks/T-1"]).toBe(1);
    expect(stats.byMethod.GET).toBe(2);
    expect(stats.byMethod.PATCH).toBe(1);
    expect(stats.lastRequestMs).toBe(60);
    expect(stats.errorCount).toBe(1);
  });

  it("measures first-load time between explicit marks", () => {
    markFirstLoadStarted(100);
    markFirstLoadReady(175);

    const stats = getRequestStats();
    expect(stats.firstLoadMs).toBe(75);
    expect(stats.firstLoadStartedAt).toBe(100);
    expect(stats.firstLoadReadyAt).toBe(175);
  });

  it("ignores records while disabled and supports reset on read", () => {
    setRequestTimingEnabled(false);
    recordRequest({
      url: "/api/v1/runs",
      method: "GET",
      startedAt: 1,
      endedAt: 2,
    });
    expect(getRequestStats().total).toBe(0);

    setRequestTimingEnabled(true);
    recordRequest({
      url: "/api/v1/runs",
      method: "GET",
      startedAt: 1,
      endedAt: 2,
    });
    expect(getRequestStats({ reset: true }).total).toBe(1);
    expect(getRequestStats().total).toBe(0);
  });
});
