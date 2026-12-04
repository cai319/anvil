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
});
