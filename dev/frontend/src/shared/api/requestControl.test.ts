import { afterEach, describe, expect, it, vi } from "vitest";

import {
  DEFAULT_REQUEST_TIMEOUT_MS,
  createRequestSignal,
  isAbortError,
  shouldClearSession,
} from "./requestControl";

describe("shouldClearSession", () => {
  it("only clears the stored token on 401", () => {
    expect(shouldClearSession(401)).toBe(true);
    expect(shouldClearSession(403)).toBe(false);
    expect(shouldClearSession(404)).toBe(false);
    expect(shouldClearSession(500)).toBe(false);
  });
});

describe("isAbortError", () => {
  it("recognizes AbortError-shaped values", () => {
    expect(isAbortError(new DOMException("aborted", "AbortError"))).toBe(true);
    expect(isAbortError({ name: "AbortError" })).toBe(true);
  });

  it("rejects other values", () => {
    expect(isAbortError(new Error("boom"))).toBe(false);
    expect(isAbortError(null)).toBe(false);
    expect(isAbortError("AbortError")).toBe(false);
  });
});

describe("createRequestSignal", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("aborts with a TimeoutError once the timeout elapses", () => {
    vi.useFakeTimers();
    const { signal, timedOut, cleanup } = createRequestSignal(undefined, 1_000);

    expect(signal.aborted).toBe(false);
    vi.advanceTimersByTime(999);
    expect(signal.aborted).toBe(false);

    vi.advanceTimersByTime(1);
    expect(signal.aborted).toBe(true);
    expect(timedOut()).toBe(true);
    expect((signal.reason as DOMException).name).toBe("TimeoutError");
    cleanup();
  });

  it("propagates an external abort and forwards its reason", () => {
    const external = new AbortController();
    const { signal, cleanup } = createRequestSignal(external.signal, 10_000);

    const reason = new Error("user cancelled");
    external.abort(reason);

    expect(signal.aborted).toBe(true);
    expect(signal.reason).toBe(reason);
    cleanup();
  });

  it("does not arm a timer when cleanup runs first", () => {
    vi.useFakeTimers();
    const { signal, cleanup } = createRequestSignal(undefined, DEFAULT_REQUEST_TIMEOUT_MS);
    cleanup();
    vi.advanceTimersByTime(DEFAULT_REQUEST_TIMEOUT_MS * 2);
    expect(signal.aborted).toBe(false);
  });
});
