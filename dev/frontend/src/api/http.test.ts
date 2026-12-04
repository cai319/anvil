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

describe("auth token rejection", () => {
  beforeEach(() => {
    vi.resetModules();
    vi.stubGlobal("localStorage", memoryStorage());
    vi.stubGlobal("window", {
      fetch: vi.fn(async () => ({ status: 401 })),
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.doUnmock("./env");
  });

  it("clears the stored token and notifies subscribers on 401", async () => {
    const http = await import("./http");
    http.setSessionToken("stale-token");
    const listener = vi.fn();
    http.subscribeUnauthorized(listener);

    const response = await http.authFetch("/api/v1/tasks");
    expect(response.status).toBe(401);
    await Promise.resolve();

    expect(listener).toHaveBeenCalledTimes(1);
    expect(http.getSessionToken()).toBe("");
    expect(http.hasRejectedSession()).toBe(true);
  });

  it("replays the rejection to subscribers registered after the first 401", async () => {
    const http = await import("./http");
    http.setSessionToken("stale-token");
    await http.authFetch("/api/v1/tasks");
    await Promise.resolve();

    const late = vi.fn();
    http.subscribeUnauthorized(late);
    expect(late).toHaveBeenCalledTimes(1);

    // Saving a new token clears the rejected state for the next session.
    http.setSessionToken("fresh-token");
    expect(http.hasRejectedSession()).toBe(false);
    expect(http.getSessionToken()).toBe("fresh-token");
  });

  it("prefers a user-saved token over a build-time token", async () => {
    const http = await import("./http");
    http.setSessionToken("saved-token");
    expect(http.getSessionToken()).toBe("saved-token");
  });

  it("lets a marked user-saved token win over the build-time token", async () => {
    vi.doMock("./env", () => ({ ENV_TOKEN: "env-token" }));
    const http = await import("./http");
    http.setSessionToken("saved-token");
    expect(http.getSessionToken()).toBe("saved-token");
  });

  it("does not let an unmarked legacy token override the build-time token", async () => {
    vi.doMock("./env", () => ({ ENV_TOKEN: "env-token" }));
    // 旧版本只写 token，没有用户保存标记；它可能是过期构建注入的值。
    localStorage.setItem("anvil-session", "legacy-token");
    const http = await import("./http");
    expect(http.getSessionToken()).toBe("env-token");
  });

  it("falls back to an unmarked legacy token when no build-time token exists", async () => {
    localStorage.setItem("anvil-session", "legacy-token");
    const http = await import("./http");
    expect(http.getSessionToken()).toBe("legacy-token");
  });

  it("clears the user-saved flag together with the stored token", async () => {
    vi.doMock("./env", () => ({ ENV_TOKEN: "env-token" }));
    const http = await import("./http");
    http.setSessionToken("saved-token");
    expect(localStorage.getItem("anvil-session-user")).toBe("1");

    http.clearSessionToken();
    expect(localStorage.getItem("anvil-session")).toBeNull();
    expect(localStorage.getItem("anvil-session-user")).toBeNull();
    expect(http.getSessionToken()).toBe("env-token");
  });
});
