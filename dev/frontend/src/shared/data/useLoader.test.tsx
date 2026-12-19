// @vitest-environment jsdom
import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { useLoader } from "./useLoader";

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe("useLoader", () => {
  it("exposes explicit loading/loaded/error states and keeps data on failure", async () => {
    let fail = true;
    const loader = vi.fn(async () => {
      if (fail) throw new Error("network down");
      return ["row"];
    });
    const { result } = renderHook(() => useLoader(loader, [] as string[]));

    await act(async () => {
      await result.current.run();
    });
    expect(result.current.state).toMatchObject({
      loading: false,
      loaded: false,
      error: "Error: network down",
    });
    expect(result.current.state.data).toEqual([]);

    fail = false;
    await act(async () => {
      await result.current.run();
    });
    expect(result.current.state).toMatchObject({
      loading: false,
      loaded: true,
      error: null,
      data: ["row"],
    });

    fail = true;
    await act(async () => {
      await result.current.run();
    });
    // Failure is visible, previous successful data is retained, never treated as empty.
    expect(result.current.state.loaded).toBe(true);
    expect(result.current.state.error).toBe("Error: network down");
    expect(result.current.state.data).toEqual(["row"]);
  });

  it("aborts the previous request and discards its stale response", async () => {
    const first = deferred<string[]>();
    const second = deferred<string[]>();
    let calls = 0;
    const signals: AbortSignal[] = [];
    const loader = vi.fn((signal: AbortSignal) => {
      signals.push(signal);
      calls += 1;
      return calls === 1 ? first.promise : second.promise;
    });
    const { result } = renderHook(() => useLoader(loader, [] as string[]));

    let firstRun!: Promise<unknown>;
    act(() => {
      firstRun = result.current.run();
    });
    let secondRun!: Promise<unknown>;
    act(() => {
      secondRun = result.current.run();
    });
    expect(signals[0].aborted).toBe(true);
    expect(signals[1].aborted).toBe(false);

    await act(async () => {
      second.resolve(["new"]);
      await secondRun;
    });
    expect(result.current.state.data).toEqual(["new"]);

    // Late completion of the stale request must not overwrite the newer result.
    await act(async () => {
      first.resolve(["stale"]);
      await firstRun;
    });
    expect(result.current.state.data).toEqual(["new"]);
    expect(result.current.state.error).toBeNull();
  });

  it("ignores abort rejections from superseded or cancelled loaders", async () => {
    const loader = vi.fn((signal: AbortSignal) => new Promise<string[]>((_, reject) => {
      signal.addEventListener("abort", () => {
        const error = new Error("aborted");
        error.name = "AbortError";
        reject(error);
      });
    }));
    const { result } = renderHook(() => useLoader(loader, [] as string[]));
    let pending!: Promise<unknown>;
    act(() => {
      pending = result.current.run();
    });
    act(() => {
      result.current.cancel();
    });
    await act(async () => {
      await pending;
    });
    expect(result.current.state.error).toBeNull();
    expect(result.current.state.loading).toBe(false);
  });

  it("aborts the in-flight request on unmount", async () => {
    const captured: { signal: AbortSignal | null } = { signal: null };
    const pending = deferred<string[]>();
    const loader = vi.fn((signal: AbortSignal) => {
      captured.signal = signal;
      return pending.promise;
    });
    const { result, unmount } = renderHook(() => useLoader(loader, [] as string[]));
    act(() => {
      void result.current.run();
    });
    unmount();
    expect(captured.signal?.aborted).toBe(true);
  });

  it("supports silent refreshes without flashing loading", async () => {
    const loader = vi.fn(async () => ["ok"]);
    const { result } = renderHook(() => useLoader(loader, [] as string[]));
    await act(async () => {
      await result.current.run();
    });
    let pending!: Promise<unknown>;
    act(() => {
      pending = result.current.run({ silent: true });
    });
    expect(result.current.state.loading).toBe(false);
    await act(async () => {
      await pending;
    });
    expect(result.current.state.data).toEqual(["ok"]);
  });

  it("applies server-authoritative data with setData and clears errors", async () => {
    let fail = true;
    const loader = vi.fn(async () => {
      if (fail) throw new Error("boom");
      return ["loaded"];
    });
    const { result } = renderHook(() => useLoader(loader, [] as string[]));
    await act(async () => { await result.current.run(); });
    expect(result.current.state.error).toBe("Error: boom");

    act(() => { result.current.setData(["authoritative"]); });
    expect(result.current.state).toMatchObject({
      data: ["authoritative"], loaded: true, loading: false, error: null,
    });
    act(() => { result.current.setData((prev) => [...prev, "next"]); });
    expect(result.current.state.data).toEqual(["authoritative", "next"]);
    fail = false;
  });

  it("resets data, aborts pending work and clears errors", async () => {
    const pending = deferred<string[]>();
    const loader = vi.fn((signal: AbortSignal) => {
      if (signal.aborted) return Promise.reject(Object.assign(new Error("aborted"), { name: "AbortError" }));
      return pending.promise;
    });
    const { result } = renderHook(() => useLoader(loader, [] as string[]));
    act(() => {
      void result.current.run();
    });
    act(() => {
      result.current.reset(["fresh"]);
    });
    await waitFor(() => expect(result.current.state.loading).toBe(false));
    expect(result.current.state).toMatchObject({
      data: ["fresh"], loading: false, loaded: false, error: null,
    });
  });
});
