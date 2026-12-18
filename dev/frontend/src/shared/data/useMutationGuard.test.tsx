// @vitest-environment jsdom
import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { useMutationGuard } from "./useMutationGuard";

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((res) => { resolve = res; });
  return { promise, resolve };
}

describe("useMutationGuard", () => {
  it("prevents duplicate submissions before React re-renders", async () => {
    const pending = deferred<string>();
    const work = vi.fn(() => pending.promise);
    const { result } = renderHook(() => useMutationGuard());

    let first!: Promise<{ status: string }>;
    let second!: Promise<{ status: string }>;
    act(() => {
      first = result.current.run("review:T1", work);
      second = result.current.run("review:T1", work);
    });
    expect(work).toHaveBeenCalledTimes(1);
    expect(result.current.isBusy("review:T1")).toBe(true);
    expect(result.current.busy).toBe(true);

    await act(async () => {
      pending.resolve("done");
      await Promise.all([first, second]);
    });
    expect(await second).toEqual({ status: "skipped", key: "review:T1" });
    expect(await first).toEqual({ status: "ran", key: "review:T1", value: "done" });
    expect(result.current.busy).toBe(false);
    expect(result.current.isBusy("review:T1")).toBe(false);
  });

  it("releases the key even when the mutation rejects", async () => {
    const work = vi.fn(async () => { throw new Error("nope"); });
    const { result } = renderHook(() => useMutationGuard());
    let outcome!: { status: string; error?: unknown };
    await act(async () => {
      outcome = await result.current.run("reject:T1", work);
    });
    expect(outcome.status).toBe("failed");
    expect(result.current.isBusy("reject:T1")).toBe(false);
    expect(result.current.busy).toBe(false);
  });

  it("keeps unrelated keys independent and reports the active key", async () => {
    const a = deferred<void>();
    const { result } = renderHook(() => useMutationGuard());
    let runA!: Promise<unknown>;
    await act(async () => {
      runA = result.current.run("a", () => a.promise);
      await result.current.run("b", async () => {});
    });
    expect(result.current.isBusy("a")).toBe(true);
    expect(result.current.isBusy("b")).toBe(false);
    expect(result.current.activeKeys).toEqual(["a"]);
    await act(async () => {
      a.resolve();
      await runA;
    });
    expect(result.current.activeKeys).toEqual([]);
  });
});
