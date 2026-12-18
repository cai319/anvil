/**
 * Shared request resilience primitives: a unified timeout and a 401 predicate.
 *
 * Every `/api/v1` request goes through `authFetch`, which combines a caller
 * supplied AbortSignal with a default timeout so a hung request can never wedge
 * a page forever. The helpers are kept pure so they can be unit tested without
 * a DOM or a real network stack.
 */

/**
 * Default ceiling for a single request before it is aborted.
 *
 * Generous enough for local AI-generation endpoints, but still bounded so a
 * hung request can never wedge a page forever.
 */
export const DEFAULT_REQUEST_TIMEOUT_MS = 60_000;

/** A 401 means the stored human token is no longer valid. */
export function shouldClearSession(status: number): boolean {
  return status === 401;
}

/** Whether an error came from an aborted request (timeout or caller cancel). */
export function isAbortError(err: unknown): boolean {
  if (!err || typeof err !== "object") return false;
  return (err as { name?: unknown }).name === "AbortError";
}

/**
 * Whether a failure is a request timeout (including 408/504 responses).
 *
 * `createRequestSignal` aborts with a `TimeoutError` DOMException, so hung
 * requests surface as `TimeoutError`; gateways may surface the same condition
 * as 408/504 `ApiError`. Timeouts are ambiguous: the mutation may have landed.
 */
export function isTimeoutError(err: unknown): boolean {
  if (!err || typeof err !== "object") return false;
  const record = err as {
    name?: unknown;
    message?: unknown;
    reason?: unknown;
    status?: unknown;
  };
  if (record.name === "TimeoutError") return true;
  if (record.status === 408 || record.status === 504) return true;
  if (record.name === "AbortError") {
    const reason = record.reason as { name?: unknown } | undefined;
    if (reason?.name === "TimeoutError") return true;
    return typeof record.message === "string" && /超时|timeout/i.test(record.message);
  }
  return false;
}

export interface RequestSignal {
  signal: AbortSignal;
  cleanup: () => void;
  /** True once the timeout (not the caller) aborted the request. */
  timedOut: () => boolean;
}

/**
 * Combine an optional caller signal with a timeout into one signal. The caller
 * retains the original reason on cancel; the timeout uses a `TimeoutError`.
 */
export function createRequestSignal(
  external: AbortSignal | null | undefined,
  timeoutMs: number = DEFAULT_REQUEST_TIMEOUT_MS,
): RequestSignal {
  const controller = new AbortController();
  let timedOut = false;
  let timer: ReturnType<typeof setTimeout> | null = null;

  const abortFromExternal = () => {
    controller.abort(external?.reason);
  };

  if (external) {
    if (external.aborted) abortFromExternal();
    else external.addEventListener("abort", abortFromExternal, { once: true });
  }

  if (timeoutMs > 0 && !controller.signal.aborted) {
    timer = setTimeout(() => {
      timedOut = true;
      if (typeof DOMException !== "undefined") {
        controller.abort(new DOMException("请求超时", "TimeoutError"));
      } else {
        controller.abort();
      }
    }, timeoutMs);
  }

  const cleanup = () => {
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    external?.removeEventListener("abort", abortFromExternal);
  };

  return { signal: controller.signal, cleanup, timedOut: () => timedOut };
}
