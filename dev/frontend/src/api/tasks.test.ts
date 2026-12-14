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

describe("mentionTask request shape", () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.resetModules();
    fetchMock = vi.fn(async () => okResponse());
    vi.stubGlobal("localStorage", memoryStorage());
    vi.stubGlobal("window", { fetch: fetchMock });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("sends one mentions request for multiple recipients", async () => {
    const { tasksApi } = await import("./tasks");

    await tasksApi.mentionTask("T-1", ["qa", "dev"], "请会签");

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/v1/tasks/T-1/mention");
    expect(JSON.parse(String(init.body))).toEqual({
      mentions: ["qa", "dev"],
      message: "请会签",
    });
  });

  it("keeps the legacy target field for a single recipient", async () => {
    const { tasksApi } = await import("./tasks");

    await tasksApi.mentionTask("T-2", "qa", "请处理");

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(JSON.parse(String(init.body))).toEqual({
      target: "qa",
      message: "请处理",
    });
  });

  it("accepts a one-element array without switching to the mentions field", async () => {
    const { tasksApi } = await import("./tasks");

    await tasksApi.mentionTask("T-3", ["qa"], "请处理");

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(JSON.parse(String(init.body))).toEqual({
      target: "qa",
      message: "请处理",
    });
  });

  it("sends structured answers and free text for clarify replies", async () => {
    const { tasksApi } = await import("./tasks");

    await tasksApi.mentionTask("T-4", "cindy", "回答 cindy 的问题", undefined, {
      answers: [{ question_id: "scope", option: "A" }],
      free_text: "补充：多租户",
    });

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/v1/tasks/T-4/mention");
    expect(JSON.parse(String(init.body))).toEqual({
      target: "cindy",
      message: "回答 cindy 的问题",
      answers: [{ question_id: "scope", option: "A" }],
      free_text: "补充：多租户",
    });
  });

  it("sends the reply request id so exactly one request is settled", async () => {
    const { tasksApi } = await import("./tasks");

    await tasksApi.mentionTask("T-6", "pm", "选 A", undefined, {
      request_id: "req-123",
    });

    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(JSON.parse(String(init.body))).toEqual({
      target: "pm",
      message: "选 A",
      request_id: "req-123",
    });
  });

  it("keeps structured answers when multiple recipients are addressed", async () => {
    const { tasksApi } = await import("./tasks");

    await tasksApi.mentionTask("T-5", ["cindy", "qa"], "回答并会签", undefined, {
      answers: [{ question_id: "scope", option: "B" }],
      free_text: "补充：先拆范围",
    });

    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(JSON.parse(String(init.body))).toEqual({
      mentions: ["cindy", "qa"],
      message: "回答并会签",
      answers: [{ question_id: "scope", option: "B" }],
      free_text: "补充：先拆范围",
    });
  });
});

describe("task evaluations read request shape", () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.resetModules();
    fetchMock = vi.fn(async () => okResponse({
      task_id: "T-EVAL", enabled: false, count: 0, evaluations: [],
    }));
    vi.stubGlobal("localStorage", memoryStorage());
    vi.stubGlobal("window", { fetch: fetchMock });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("reads the read-only evaluations endpoint without a body", async () => {
    const { tasksApi } = await import("./tasks");

    const data = await tasksApi.getTaskEvaluations("T-EVAL");

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit | undefined];
    expect(url).toBe("/api/v1/tasks/T-EVAL/evaluations");
    expect(init?.method ?? "GET").toBe("GET");
    expect(data.evaluations).toEqual([]);
  });
});

describe("delegation closeout request shape", () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.resetModules();
    fetchMock = vi.fn(async () => okResponse());
    vi.stubGlobal("localStorage", memoryStorage());
    vi.stubGlobal("window", { fetch: fetchMock });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("posts withdraw with an optional reason", async () => {
    const { tasksApi } = await import("./tasks");

    await tasksApi.withdrawDelegation("D-1", "输出已被覆盖");

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/v1/tasks/D-1/delegation/withdraw");
    expect(init.method).toBe("POST");
    expect(JSON.parse(String(init.body))).toEqual({ reason: "输出已被覆盖" });
  });

  it("posts accept-covered without a reason", async () => {
    const { tasksApi } = await import("./tasks");

    await tasksApi.acceptCoveredDelegation("D-2");

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/v1/tasks/D-2/delegation/accept-covered");
    expect(JSON.parse(String(init.body))).toEqual({});
  });
});
