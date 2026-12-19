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

describe("workflow summary request shape", () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.resetModules();
    fetchMock = vi.fn(async () => okResponse({ id: "W1", steps: [] }));
    vi.stubGlobal("localStorage", memoryStorage());
    vi.stubGlobal("window", { fetch: fetchMock });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("polls the compact task workflow summary endpoint", async () => {
    const { workflowsApi } = await import("./workflows");

    const data = await workflowsApi.getTaskWorkflowSummary("T/1");

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit | undefined];
    expect(url).toBe("/api/v1/tasks/T%2F1/workflow/summary");
    expect(init?.method ?? "GET").toBe("GET");
    expect(data.id).toBe("W1");
  });

  it("fetches a specific workflow summary on demand", async () => {
    const { workflowsApi } = await import("./workflows");

    await workflowsApi.getWorkflowSummary("W/2");

    const [url] = fetchMock.mock.calls[0] as [string];
    expect(url).toBe("/api/v1/workflows/W%2F2/summary");
  });
});
