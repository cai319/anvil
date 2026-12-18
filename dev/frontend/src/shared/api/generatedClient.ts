/**
 * Shared runtime adapter for the generated typed API client (#485 / #488).
 *
 * - URLs, methods, path/query encoding and request/response types come from
 *   `src/api/apiClient.generated.ts` (generated from OpenAPI);
 * - authentication (`X-Anvil-Session` / role), timeout/abort and request timing
 *   reuse the shared `authFetch`;
 * - non-2xx responses become the unified `ApiError` (same envelope as `json`);
 * - successful mutations invalidate the shared query cache exactly once.
 */
import {
  API_OPERATIONS,
  GeneratedApiError,
  createGeneratedClient,
  type ApiOperationId,
  type ApiOperationMeta,
  type IdempotencyKind,
  type OperationInput,
  type OperationPathParams,
  type OperationQueryParams,
  type OperationRequestBodies,
  type OperationResponses,
} from "../../api/apiClient.generated";
import { BASE, authFetch, errorFromResponse } from "./http";
import { invalidateForMutation } from "../data/queryCache";

export { API_OPERATIONS, GeneratedApiError };
export type {
  ApiOperationId,
  ApiOperationMeta,
  IdempotencyKind,
  OperationInput,
  OperationPathParams,
  OperationQueryParams,
  OperationRequestBodies,
  OperationResponses,
};

export type OperationResponsesOf<T extends ApiOperationId> = OperationResponses[T];
export type OperationBodyOf<T extends ApiOperationId> = OperationRequestBodies[T];

function requestPath(url: string): string {
  return url.startsWith(BASE) ? url.slice(BASE.length) || "/" : url;
}

function withDefaultHeaders(response: Response): Response {
  if (response.headers && typeof response.headers.get === "function") return response;
  // Lightweight test doubles often omit Headers; generated clients inspect
  // content-type, so default to JSON while preserving the original response.
  const headers = new Headers({
    "content-type": response.status === 204 ? "" : "application/json",
  });
  return new Proxy(response, {
    get(target, prop) {
      if (prop === "headers") return headers;
      const value = Reflect.get(target, prop, target);
      return typeof value === "function" ? value.bind(target) : value;
    },
  });
}

async function generatedFetch(input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> {
  const url = typeof input === "string"
    ? input
    : input instanceof URL ? input.toString() : input.url;
  const response = await authFetch(input, init);
  if (!response.ok) {
    throw await errorFromResponse(response);
  }
  const method = String(init.method ?? "GET").toUpperCase();
  if (method !== "GET" && method !== "HEAD" && method !== "OPTIONS") {
    invalidateForMutation(method, requestPath(url));
  }
  return withDefaultHeaders(response);
}

export const generatedClient = createGeneratedClient({
  fetch: generatedFetch as typeof fetch,
});

/** Call one generated operation with typed path/query/body parameters. */
export function callOperation<T extends ApiOperationId>(
  operationId: T,
  input: OperationInput<T> = {},
): Promise<OperationResponses[T]> {
  return generatedClient.call(operationId, input);
}
