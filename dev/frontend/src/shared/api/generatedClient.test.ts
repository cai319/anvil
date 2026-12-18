import { afterEach, beforeEach, describe, expect, expectTypeOf, it, vi } from "vitest";
import type { components } from "../../api/schema";
import {
  callOperation,
  generatedClient,
  type OperationBodyOf,
  type OperationResponsesOf,
} from "./generatedClient";

void callOperation;

function memoryStorage() {
  const store = new Map<string, string>();
  return {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => { store.set(key, value); },
    removeItem: (key: string) => { store.delete(key); },
    clear: () => { store.clear(); },
  };
}

function jsonResponse(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: status === 200 ? "OK" : "Conflict",
    headers: new Headers({ "content-type": "application/json" }),
    json: async () => body,
    text: async () => (typeof body === "string" ? body : JSON.stringify(body)),
    blob: async () => new Blob([JSON.stringify(body)]),
  } as unknown as Response;
}

describe("shared typed generated client adapter", () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.resetModules();
    fetchMock = vi.fn(async () => jsonResponse([{ id: "T1" }]));
    vi.stubGlobal("localStorage", memoryStorage());
    vi.stubGlobal("window", { fetch: fetchMock });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("calls generated operations with the shared auth headers and query encoder", async () => {
    const http = await import("./http");
    http.setSessionToken("tok-1");
    const client = await import("./generatedClient");
    const tasks = await client.callOperation("list_tasks_api_v1_tasks_get", {
      query: { workspace_id: "W-1", include_archived: true },
    });

    expect(tasks).toEqual([{ id: "T1" }]);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/v1/tasks?workspace_id=W-1&include_archived=true");
    expect(init.method).toBe("GET");
    const headers = init.headers as Headers;
    expect(headers.get("X-Anvil-Session")).toBe("tok-1");
    expect(headers.get("X-Anvil-Role")).toBe("human");
  });

  it("encodes path params and JSON bodies through the generated client", async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ id: "T/1" }));
    const client = await import("./generatedClient");
    await client
      .callOperation("get_task_api_v1_tasks__tid__get", { path: { tid: "T/1" } })
      .catch(() => undefined);
    const [url] = fetchMock.mock.calls[0] as [string];
    expect(url).toBe("/api/v1/tasks/T%2F1");
    expectTypeOf(client.generatedClient.operations.list_tasks_api_v1_tasks_get.method)
      .toEqualTypeOf<"get">();
  }, 1000);

  it("maps non-2xx responses to the unified ApiError with extracted detail", async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse({ detail: "task moved" }, 409),
    );
    const client = await import("./generatedClient");
    const error = await client.callOperation(
      "get_task_api_v1_tasks__tid__get",
      { path: { tid: "T1" } },
    ).then(() => null, (err: unknown) => err);
    const { ApiError } = await import("./errors");
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 409, detail: "task moved" });
    expect(String((error as InstanceType<typeof ApiError>).message)).toContain("task moved");
  });

  it("invalidates shared query cache after successful mutations", async () => {
    const cache = await import("../data/queryCache");
    let reads = 0;
    await cache.queryFetch("inbox", async () => {
      reads += 1;
      return { count: 0 };
    }, { maxAgeMs: 60_000 });
    fetchMock.mockResolvedValueOnce(jsonResponse({ ok: true }));
    const client = await import("./generatedClient");
    await client.callOperation("ack_inbox_item_api_v1_inbox_ack_post", {
      body: { item_id: "i1" },
    });
    expect(reads).toBe(1);
    await cache.queryFetch("inbox", async () => {
      reads += 1;
      return { count: 1 };
    }, { maxAgeMs: 60_000 });
    expect(reads).toBe(2);
  });

  it("derives response/body helper types from the generated operations", () => {
    expectTypeOf<OperationResponsesOf<"list_tasks_api_v1_tasks_get">>()
      .toEqualTypeOf<Array<components["schemas"]["TaskOut"]>>();
    expectTypeOf<OperationBodyOf<"ack_inbox_item_api_v1_inbox_ack_post">>()
      .toEqualTypeOf<components["schemas"]["InboxAckIn"]>();
    expectTypeOf<OperationResponsesOf<"ack_inbox_item_api_v1_inbox_ack_post">>()
      .toEqualTypeOf<components["schemas"]["InboxAckOut"]>();
  });
});

describe("generatedClient singleton", () => {
  it("exposes operations metadata from the generated module", () => {
    expect(generatedClient.operations.get_inbox_api_v1_inbox_get.path)
      .toBe("/api/v1/inbox");
  });
});
