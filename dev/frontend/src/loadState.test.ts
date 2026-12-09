import { describe, expect, it } from "vitest";
import { loadPhase } from "./loadState";

describe("loadPhase", () => {
  it("is loading until the first successful load completes", () => {
    expect(loadPhase({ loaded: false, error: null, count: 0 })).toBe("loading");
    // 加载中即使暂时没有任何条目也不能显示空态。
    expect(loadPhase({ loaded: false, error: null, count: 3 })).toBe("loading");
  });

  it("is error when the first load fails", () => {
    expect(loadPhase({ loaded: false, error: "boom", count: 0 })).toBe("error");
  });

  it("is empty only after a successful load returns nothing", () => {
    expect(loadPhase({ loaded: true, error: null, count: 0 })).toBe("empty");
  });

  it("is ready when loaded data exists", () => {
    expect(loadPhase({ loaded: true, error: null, count: 2 })).toBe("ready");
  });

  it("keeps showing loaded data when a later refresh fails", () => {
    expect(loadPhase({ loaded: true, error: "refresh failed", count: 0 })).toBe("empty");
    expect(loadPhase({ loaded: true, error: "refresh failed", count: 2 })).toBe("ready");
  });
});
