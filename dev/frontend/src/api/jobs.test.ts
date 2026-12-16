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

function response(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: status === 202 ? "Accepted" : "OK",
    json: async () => body,
    text: async () => JSON.stringify(body),
  } as unknown as Response;
}

describe("background jobs API helper", () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.resetModules();
    vi.stubGlobal("localStorage", memoryStorage());
    fetchMock = vi.fn();
    vi.stubGlobal("window", { fetch: fetchMock });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("polls until the job succeeds and returns its result", async () => {
    fetchMock
      .mockResolvedValueOnce(response({ id: "j1", kind: "role.generate", status: "running" }))
      .mockResolvedValueOnce(response({
        id: "j1", kind: "role.generate", status: "succeeded", result: { ok: true },
      }));
    const { jobsApi } = await import("./jobs");

    const result = await jobsApi.completeJob<{ ok: boolean }>("j1");

    expect(result).toEqual({ ok: true });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    const [url] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/v1/jobs/j1");
  });

  it("reports in-progress and terminal states while waiting", async () => {
    fetchMock
      .mockResolvedValueOnce(response({ id: "j5", kind: "task.delete_cleanup", status: "queued" }))
      .mockResolvedValueOnce(response({ id: "j5", kind: "task.delete_cleanup", status: "running" }))
      .mockResolvedValueOnce(response({ id: "j5", kind: "task.delete_cleanup", status: "failed", error: "boom" }));
    const { jobsApi, isTerminalJobStatus } = await import("./jobs");
    const updates: string[] = [];

    const done = await jobsApi.waitForJob("j5", {
      intervalMs: 10,
      onUpdate: (job) => updates.push(String(job.status)),
    });

    expect(done.status).toBe("failed");
    expect(updates).toEqual(["queued", "running", "failed"]);
    expect(isTerminalJobStatus("queued")).toBe(false);
    expect(isTerminalJobStatus("running")).toBe(false);
    for (const status of ["succeeded", "failed", "timed_out", "canceled"]) {
      expect(isTerminalJobStatus(status)).toBe(true);
    }
  });

  it("surfaces failed job errors", async () => {
    fetchMock.mockResolvedValueOnce(response({
      id: "j2", kind: "role.generate", status: "failed", error: "runtime exploded",
    }));
    const { jobsApi } = await import("./jobs");

    await expect(jobsApi.completeJob("j2")).rejects.toThrow("runtime exploded");
  });

  it("resolves a 202 async response through the job result", async () => {
    fetchMock
      .mockResolvedValueOnce(response({ id: "j3", kind: "sandbox.self_check", status: "queued" }, 202))
      .mockResolvedValueOnce(response({
        id: "j3", kind: "sandbox.self_check", status: "succeeded",
        result: { ok: true, checks: {}, warnings: [] },
      }));
    const { jobsApi } = await import("./jobs");

    const result = await jobsApi.resolveAsyncResponse<{ ok: boolean }>(
      response({ id: "j3", kind: "sandbox.self_check", status: "queued" }, 202),
    );
    expect(result.ok).toBe(true);
  });

  it("retries failed jobs through POST /jobs/{id}/retry", async () => {
    fetchMock.mockResolvedValueOnce(response({
      id: "j4", kind: "role.generate", status: "queued",
    }));
    const { jobsApi } = await import("./jobs");

    await jobsApi.retryJob("j4");
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/v1/jobs/j4/retry");
    expect(init.method).toBe("POST");
  });
});
