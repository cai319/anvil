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

describe("clarification resolve request shape", () => {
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

  it("posts question_id and folded_into to the structured resolve endpoint", async () => {
    const { tasksApi } = await import("./tasks");

    await tasksApi.resolveClarificationQuestion(
      "T-RES", "q1", { field: "acceptance", index: 0 }, "写入验收");

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/v1/tasks/T-RES/clarification/questions/resolve");
    expect(init.method).toBe("POST");
    expect(JSON.parse(String(init.body))).toEqual({
      question_id: "q1",
      folded_into: { field: "acceptance", index: 0 },
      reason: "写入验收",
    });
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

describe("task timeline pagination request shape", () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.resetModules();
    fetchMock = vi.fn(async () => okResponse({
      items: [], next_cursor: null, has_more: false,
    }));
    vi.stubGlobal("localStorage", memoryStorage());
    vi.stubGlobal("window", { fetch: fetchMock });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("requests the latest page with limit and no cursor by default", async () => {
    const { tasksApi } = await import("./tasks");

    await tasksApi.getTaskTimeline("T-1", { limit: 50 });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url] = fetchMock.mock.calls[0] as [string];
    expect(url).toBe("/api/v1/tasks/T-1/timeline?limit=50");
  });

  it("passes the opaque cursor to load an older page", async () => {
    const { tasksApi } = await import("./tasks");

    await tasksApi.getTaskTimeline("T-1", { limit: 50, cursor: "abc_123" });

    const [url] = fetchMock.mock.calls[0] as [string];
    expect(url).toBe("/api/v1/tasks/T-1/timeline?limit=50&cursor=abc_123");
  });

  it("requests an incremental delta with after_id", async () => {
    const { tasksApi } = await import("./tasks");

    await tasksApi.getTaskTimeline("T-1", { limit: 50, after_id: "activity-9" });

    const [url] = fetchMock.mock.calls[0] as [string];
    expect(url).toBe("/api/v1/tasks/T-1/timeline?limit=50&after_id=activity-9");
  });

  it("forwards an abort signal so stale timeline reads can be cancelled", async () => {
    const { tasksApi } = await import("./tasks");
    const controller = new AbortController();
    const pending = tasksApi.getTaskTimeline(
      "T-1", { limit: 50, signal: controller.signal },
    );
    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(init.signal).toBeTruthy();
    controller.abort();
    expect((init.signal as AbortSignal).aborted).toBe(true);
    await pending;
  });

  it("stops an abandoned replay before fetching the next page", async () => {
    const { tasksApi } = await import("./tasks");
    const controller = new AbortController();
    fetchMock.mockImplementationOnce(async () => {
      controller.abort();
      return okResponse({ items: [{ key: "activity-2" }], next_cursor: "older", has_more: true });
    });
    await expect(tasksApi.getAllTaskTimeline("T-1", 1, controller.signal))
      .rejects.toMatchObject({ name: "AbortError" });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][1].signal.aborted).toBe(true);
  });

  it.each([null, "same"])("rejects broken replay cursor %s instead of returning a partial history", async (next_cursor) => {
    const { tasksApi } = await import("./tasks");
    fetchMock.mockResolvedValue(okResponse({ items: [{ key: "activity-2" }], next_cursor, has_more: true }));
    await expect(tasksApi.getAllTaskTimeline("T-1")).rejects.toThrow("游标");
    expect(fetchMock).toHaveBeenCalledTimes(next_cursor ? 2 : 1);
  });

  it("does not silently truncate histories longer than 1000 pages", async () => {
    const { tasksApi } = await import("./tasks");
    let remaining = 1001;
    fetchMock.mockImplementation(async () => {
      const key = "activity-" + remaining--;
      return okResponse({ items: [{ key }], next_cursor: remaining ? key : null, has_more: !!remaining });
    });
    const events = await tasksApi.getAllTaskTimeline("T-1", 1);
    expect(events).toHaveLength(1001);
    expect(events[0].key).toBe("activity-1");
  });

  it("walks cursor pages in chronological order for full-history consumers", async () => {
    const item = (key: string, ts: string) => ({
      key, ts, kind: "comment", role: "dev", task_id: "T-1", run_id: null,
      seq: null, workflow_id: null, step_id: null, cycle_key: null,
      execution_no: null, thread_id: null, reply_to: null, payload: {},
    });
    fetchMock = vi.fn(async (url: string) => {
      if (url.includes("cursor=c1")) {
        return okResponse({
          items: [item("activity-1", "t1"), item("activity-2", "t2")],
          next_cursor: null, has_more: false,
        });
      }
      return okResponse({
        items: [item("activity-3", "t3"), item("activity-4", "t4")],
        next_cursor: "c1", has_more: true,
      });
    });
    vi.stubGlobal("window", { fetch: fetchMock });
    const { tasksApi } = await import("./tasks");

    const events = await tasksApi.getAllTaskTimeline("T-1", 2);

    expect(events.map((e) => e.key)).toEqual([
      "activity-1", "activity-2", "activity-3", "activity-4",
    ]);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});

describe("run list summary request shape", () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.resetModules();
    fetchMock = vi.fn(async () => okResponse([]));
    vi.stubGlobal("localStorage", memoryStorage());
    vi.stubGlobal("window", { fetch: fetchMock });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("keeps task run list on /runs?task_id= (compact summaries)", async () => {
    const { tasksApi } = await import("./tasks");

    await tasksApi.listTaskRuns("T/1");

    const [url] = fetchMock.mock.calls[0] as [string];
    expect(url).toBe("/api/v1/runs?task_id=T%2F1");
  });
});

describe("task list page request shape (#449)", () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.resetModules();
    fetchMock = vi.fn(async () => okResponse({
      items: [], next_cursor: null, has_more: false, total: 0,
    }));
    vi.stubGlobal("localStorage", memoryStorage());
    vi.stubGlobal("window", { fetch: fetchMock });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("requests the active compact window by default", async () => {
    const { tasksApi } = await import("./tasks");

    await tasksApi.listTasksPage({ scope: "active", limit: 50 });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url] = fetchMock.mock.calls[0] as [string];
    expect(url).toBe("/api/v1/tasks/page?scope=active&limit=50");
  });

  it("sends history/archive scope, cursor and workspace filters", async () => {
    const { tasksApi } = await import("./tasks");

    await tasksApi.listTasksPage({
      scope: "history",
      workspace_id: "W-1",
      limit: 25,
      cursor: "abc_123",
    });

    const [url] = fetchMock.mock.calls[0] as [string];
    expect(url).toBe(
      "/api/v1/tasks/page?scope=history&workspace_id=W-1&limit=25&cursor=abc_123",
    );
  });

  it("keeps legacy listTasks on /tasks for old callers", async () => {
    const { tasksApi } = await import("./tasks");

    await tasksApi.listTasks({ workspace_id: "W-1" });

    const [url] = fetchMock.mock.calls[0] as [string];
    expect(url).toBe("/api/v1/tasks?workspace_id=W-1");
  });
});


describe("task delete async cleanup handle", () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.resetModules();
    fetchMock = vi.fn(async () => ({
      ok: true,
      status: 202,
      statusText: "Accepted",
      json: async () => ({
        id: "job_cleanup", job_id: "job_cleanup", task_id: "T-1",
        deleted: true, kind: "task.delete_cleanup", status: "queued",
        status_url: "/api/v1/jobs/job_cleanup",
      }),
      text: async () => "{}",
    }) as unknown as Response);
    vi.stubGlobal("localStorage", memoryStorage());
    vi.stubGlobal("window", { fetch: fetchMock });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("requests async delete and returns the cleanup job handle", async () => {
    const { tasksApi } = await import("./tasks");

    const job = await tasksApi.deleteTask("T-1", true);

    expect(job.id).toBe("job_cleanup");
    expect(job.kind).toBe("task.delete_cleanup");
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/v1/tasks/T-1?async=true&force=true");
    expect(init.method).toBe("DELETE");
  });
});

describe("clarification brief session API shapes", () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.resetModules();
    fetchMock = vi.fn(async () => okResponse({ task_id: "T-1", status: "in_progress" }));
    vi.stubGlobal("localStorage", memoryStorage());
    vi.stubGlobal("window", { fetch: fetchMock });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("accepts all open questions or explicit question ids via the backend command", async () => {
    const { tasksApi } = await import("./tasks");
    await tasksApi.acceptClarificationQuestions("T-1");
    let [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/v1/tasks/T-1/clarification/questions/accept");
    expect(init.method).toBe("POST");
    expect(JSON.parse(String(init.body))).toEqual({});

    await tasksApi.acceptClarificationQuestions("T-1", ["q-1", "q-2"]);
    [url, init] = fetchMock.mock.calls[1] as [string, RequestInit];
    expect(url).toBe("/api/v1/tasks/T-1/clarification/questions/accept");
    expect(JSON.parse(String(init.body))).toEqual({
      question_ids: ["q-1", "q-2"],
    });
  });

  it("sends explicit empty ids and expected_version on accept; None stays omitted", async () => {
    const { tasksApi } = await import("./tasks");
    await tasksApi.acceptClarificationQuestions("T-1", [], { expected_version: 7 });
    let [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/v1/tasks/T-1/clarification/questions/accept");
    expect(JSON.parse(String(init.body))).toEqual({
      question_ids: [],
      expected_version: 7,
    });

    await tasksApi.acceptClarificationQuestions("T-1", undefined, { expected_version: 7 });
    [url, init] = fetchMock.mock.calls[1] as [string, RequestInit];
    expect(JSON.parse(String(init.body))).toEqual({ expected_version: 7 });
  });

  it("sends expected_version on draft, edit and skip commands", async () => {
    const { tasksApi } = await import("./tasks");
    await tasksApi.saveClarificationDraft("T-1", { goal: "g" }, { expected_version: 3 });
    let [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(JSON.parse(String(init.body))).toEqual({
      brief: { goal: "g" },
      expected_version: 3,
    });

    await tasksApi.updateClarificationBrief(
      "T-1", { goal: "g" }, undefined, { expected_version: 5 });
    [, init] = fetchMock.mock.calls[1] as [string, RequestInit];
    expect(JSON.parse(String(init.body))).toEqual({
      brief: { goal: "g" },
      expected_version: 5,
    });

    await tasksApi.skipClarification("T-1", undefined, { expected_version: 6 });
    [, init] = fetchMock.mock.calls[2] as [string, RequestInit];
    expect(JSON.parse(String(init.body))).toEqual({ expected_version: 6 });
  });

  it("confirms with structured accept intent instead of the legacy ack flag", async () => {
    const { tasksApi } = await import("./tasks");
    await tasksApi.confirmClarification("T-1", {
      accept_open: true,
      accept_open_question_ids: ["q-1"],
      weight: "standard",
      plan_shape: "auto",
    });
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/v1/tasks/T-1/clarification/confirm");
    const body = JSON.parse(String(init.body));
    expect(body).toEqual({
      accept_open: true,
      accept_open_question_ids: ["q-1"],
      weight: "standard",
      plan_shape: "auto",
    });
    expect(body).not.toHaveProperty("acknowledge_open_questions");
  });
});

describe("reviewTask feedback request shape", () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.resetModules();
    fetchMock = vi.fn(async () => okResponse({ id: "T-1", status: "in_progress" }));
    vi.stubGlobal("localStorage", memoryStorage());
    vi.stubGlobal("window", { fetch: fetchMock });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("passes rejection feedback through to the review endpoint", async () => {
    const { tasksApi } = await import("./tasks");

    await tasksApi.reviewTask("T-1", false, { feedback: "证据不足，请补复现" });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/v1/tasks/T-1/review");
    expect(JSON.parse(String(init.body))).toEqual({
      approve: false,
      feedback: "证据不足，请补复现",
    });
  });

  it("passes explicit physical slice targets through on rejection", async () => {
    const { tasksApi } = await import("./tasks");

    await tasksApi.reviewTask("T-2", false, {
      feedback: "返工验证步骤",
      target_slice_id: "deliver.c1.test",
    });

    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(JSON.parse(String(init.body))).toEqual({
      approve: false,
      feedback: "返工验证步骤",
      target_slice_id: "deliver.c1.test",
    });
  });

  it("keeps approval payload minimal", async () => {
    const { tasksApi } = await import("./tasks");

    await tasksApi.reviewTask("T-3", true);

    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(JSON.parse(String(init.body))).toEqual({ approve: true });
  });

  it("does not silently drop an explicit empty feedback field", async () => {
    const { tasksApi } = await import("./tasks");

    await tasksApi.reviewTask("T-4", false, { feedback: "" });

    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(JSON.parse(String(init.body))).toEqual({
      approve: false,
      feedback: "",
    });
  });
});
