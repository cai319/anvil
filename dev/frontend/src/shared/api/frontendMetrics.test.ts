import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  drainFrontendChainDelta,
  peekFrontendChainStats,
  recordFrontendChainRequest,
  reportFrontendChainMetrics,
  resetFrontendChainMetrics,
} from "./frontendMetrics";
import { newRequestId, resetRequestTiming, setRequestTimingEnabled } from "./requestTiming";

describe("frontend chain metrics", () => {
  beforeEach(() => {
    resetFrontendChainMetrics();
    resetRequestTiming();
    setRequestTimingEnabled(false);
  });

  it("aggregates latency, errors, paths and request ids into a drained delta", () => {
    recordFrontendChainRequest({
      requestId: "client-req-1",
      responseRequestId: "client-req-1",
      url: "/api/v1/tasks?x=1",
      method: "get",
      status: 200,
      ok: true,
      durationMs: 12,
    });
    recordFrontendChainRequest({
      requestId: "client-req-2",
      url: "/api/v1/tasks/T1",
      method: "PATCH",
      status: 500,
      ok: false,
      durationMs: 120,
    });
    recordFrontendChainRequest({
      requestId: "bad id",
      url: "/api/v1/runs",
      method: "GET",
      status: 200,
      ok: true,
      durationMs: 40,
    });

    const stats = peekFrontendChainStats();
    expect(stats.requests).toBe(3);
    expect(stats.errors).toBe(1);
    expect(stats.errorRate).toBeCloseTo(1 / 3);
    expect(stats.p95Ms).toBeGreaterThanOrEqual(40);
    expect(stats.recentRequestIds).toEqual(["client-req-1", "client-req-2"]);

    const delta = drainFrontendChainDelta();
    expect(delta).not.toBeNull();
    expect(delta!.requests_total).toBe(3);
    expect(delta!.errors_total).toBe(1);
    expect(delta!.latencies_ms).toEqual([12, 120, 40]);
    expect(delta!.by_path["/api/v1/tasks"]).toBe(1);
    expect(delta!.by_path["/api/v1/tasks/T1"]).toBe(1);
    expect(delta!.samples.map((s) => s.request_id)).toEqual([
      "client-req-1", "client-req-2",
    ]);
    expect(delta!.samples[0].method).toBe("GET");
    expect(drainFrontendChainDelta()).toBeNull();
  });

  it("posts the delta with session header and keeps it on failure", async () => {
    recordFrontendChainRequest({
      requestId: "req-post-1",
      url: "/api/v1/tasks",
      method: "GET",
      status: 200,
      ok: true,
      durationMs: 10,
    });
    const calls: { url: string; init?: RequestInit }[] = [];
    const okFetch = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
      calls.push({ url: String(url), init });
      return { ok: true } as Response;
    });
    expect(await reportFrontendChainMetrics(okFetch as unknown as typeof fetch)).toBe(true);
    expect(calls[0].url).toBe("/api/v1/system/frontend-metrics");
    expect(calls[0].init?.method).toBe("POST");
    const headers = calls[0].init?.headers as Record<string, string>;
    expect(headers["Content-Type"]).toBe("application/json");
    expect(headers["X-Anvil-Role"]).toBe("human");
    const body = JSON.parse(String(calls[0].init?.body));
    expect(body.requests_total).toBe(1);
    expect(body.samples[0].request_id).toBe("req-post-1");

    recordFrontendChainRequest({
      requestId: "req-post-2",
      url: "/api/v1/runs",
      status: 503,
      ok: false,
      durationMs: 25,
    });
    const failingFetch = vi.fn(async () => ({ ok: false, status: 503 } as Response));
    expect(await reportFrontendChainMetrics(
      failingFetch as unknown as typeof fetch)).toBe(false);
    const retryDelta = drainFrontendChainDelta();
    expect(retryDelta).not.toBeNull();
    expect(retryDelta!.requests_total).toBe(1);
    expect(retryDelta!.errors_total).toBe(1);
    expect(retryDelta!.samples[0].request_id).toBe("req-post-2");
  });

  it("generates bounded request ids", () => {
    const a = newRequestId();
    const b = newRequestId();
    expect(a).not.toBe(b);
    expect(a).toMatch(/^[A-Za-z0-9]{12}$/);
  });
});

describe("authFetch request id chain", () => {
  it("sends X-Request-Id and records the response request id", async () => {
    vi.resetModules();
    const headers = new Headers();
    const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      const sent = new Headers(init?.headers || {});
      sent.forEach((value, key) => headers.set(key, value));
      return {
        ok: true,
        status: 200,
        headers: new Headers({ "X-Request-Id": "server-echo-1" }),
      } as Response;
    });
    vi.stubGlobal("window", { fetch: fetchMock });
    const http = await import("./http");
    const metrics = await import("./frontendMetrics");
    metrics.resetFrontendChainMetrics();
    try {
      const response = await http.authFetch("/api/v1/tasks");
      expect(response.status).toBe(200);
      await Promise.resolve();
      await Promise.resolve();
      const sentId = headers.get("X-Request-Id");
      expect(sentId).toBeTruthy();
      expect(sentId).toMatch(/^[A-Za-z0-9._:-]{1,64}$/);
      const delta = metrics.drainFrontendChainDelta();
      expect(delta).not.toBeNull();
      expect(delta!.requests_total).toBe(1);
      expect(delta!.samples[0].request_id).toBe("server-echo-1");
      expect(delta!.samples[0].path).toBe("/api/v1/tasks");
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
