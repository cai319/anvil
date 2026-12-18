import { describe, expect, it, vi } from "vitest";
import {
  API_OPERATIONS,
  GeneratedApiError,
  createGeneratedClient,
} from "./apiClient.generated";

function response(body: unknown, status = 200, contentType = "application/json"): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: status === 200 ? "OK" : "Error",
    headers: new Headers({ "content-type": contentType }),
    json: async () => body,
    text: async () => (typeof body === "string" ? body : JSON.stringify(body)),
    blob: async () => new Blob([JSON.stringify(body)]),
  } as unknown as Response;
}

describe("generated OpenAPI client (#485)", () => {
  it("exposes operation metadata for every generated operation", () => {
    const ids = Object.keys(API_OPERATIONS);
    expect(ids.length).toBeGreaterThan(300);
    expect(API_OPERATIONS.list_jobs_api_v1_jobs_get.method).toBe("get");
    expect(API_OPERATIONS.list_jobs_api_v1_jobs_get.path).toBe("/api/v1/jobs");
    expect(API_OPERATIONS.list_jobs_api_v1_jobs_get.idempotency).toBe("idempotent");
    expect(API_OPERATIONS.submit_job_route_api_v1_jobs_post.idempotency).toBe("keyed");
  });

  it("builds path and query parameters and parses JSON responses", async () => {
    const fetchMock = vi.fn(async () => response([{ id: "job-1" }]));
    const client = createGeneratedClient({
      baseUrl: "http://localhost:7317",
      fetch: fetchMock as unknown as typeof fetch,
    });

    const result = await client.call("list_jobs_api_v1_jobs_get", {
      query: { status: "queued", limit: 5, task_id: undefined },
      headers: { "X-Anvil-Session": "token" },
    });

    expect(result).toEqual([{ id: "job-1" }]);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("http://localhost:7317/api/v1/jobs?status=queued&limit=5");
    expect(init.method).toBe("GET");
    const headers = init.headers as Headers;
    expect(headers.get("X-Anvil-Session")).toBe("token");
  });

  it("encodes path params and JSON request bodies", async () => {
    const fetchMock = vi.fn(async () => response({ id: "job/1" }));
    const client = createGeneratedClient({
      fetch: fetchMock as unknown as typeof fetch,
    });

    await client.call("get_job_api_v1_jobs__job_id__get", {
      path: { job_id: "job/1" },
    });
    const [jobUrl, jobInit] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(jobUrl).toBe("/api/v1/jobs/job%2F1");
    expect(jobInit.body).toBeUndefined();

    fetchMock.mockClear();
    await client.call("submit_job_route_api_v1_jobs_post", {
      body: { kind: "sandbox.self_check", payload: {} },
    });
    const [postUrl, postInit] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(postUrl).toBe("/api/v1/jobs");
    expect(postInit.method).toBe("POST");
    expect((postInit.headers as Headers).get("Content-Type")).toBe("application/json");
    expect(postInit.body).toBe(JSON.stringify({ kind: "sandbox.self_check", payload: {} }));
  });

  it("throws a typed error with status and detail for non-2xx responses", async () => {
    const fetchMock = vi.fn(async () =>
      response({ detail: "task not found" }, 404, "application/json"));
    const client = createGeneratedClient({
      fetch: fetchMock as unknown as typeof fetch,
    });
    await expect(client.call("get_job_api_v1_jobs__job_id__get", {
      path: { job_id: "missing" },
    })).rejects.toMatchObject({
      name: "GeneratedApiError",
      status: 404,
      detail: { detail: "task not found" },
    });
    expect(new GeneratedApiError(404, "Not Found", "x").message).toContain("404");
  });
});
