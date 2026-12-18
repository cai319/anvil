import { describe, expect, it } from "vitest";

import {
  DEFAULT_BOUNDARY_MESSAGE,
  boundaryErrorMessage,
  shouldResetBoundary,
} from "./errorBoundaryModel";

describe("boundaryErrorMessage", () => {
  it("uses the Error message when available", () => {
    expect(boundaryErrorMessage(new Error("组件炸了"))).toBe("组件炸了");
  });

  it("falls back for empty and unknown values", () => {
    expect(boundaryErrorMessage(new Error("   "))).toBe(DEFAULT_BOUNDARY_MESSAGE);
    expect(boundaryErrorMessage(undefined)).toBe(DEFAULT_BOUNDARY_MESSAGE);
    expect(boundaryErrorMessage({})).toBe(DEFAULT_BOUNDARY_MESSAGE);
  });

  it("accepts plain strings", () => {
    expect(boundaryErrorMessage("raw failure")).toBe("raw failure");
  });
});

describe("shouldResetBoundary", () => {
  it("resets only when the key changes", () => {
    expect(shouldResetBoundary("task:1", "task:2")).toBe(true);
    expect(shouldResetBoundary("task:1", "task:1")).toBe(false);
  });
});
