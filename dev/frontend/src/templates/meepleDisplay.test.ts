import { describe, expect, it } from "vitest";
import { meepleDisplayKey, meepleDisplayLabel } from "./meepleDisplay";

describe("meepleDisplayKey", () => {
  it("renders a legacy role key in v2 style", () => {
    expect(meepleDisplayKey("role_scope-splitter"))
      .toBe("meeple_scope_splitter");
  });

  it("keeps a v2 key unchanged", () => {
    expect(meepleDisplayKey("meeple_scope_splitter"))
      .toBe("meeple_scope_splitter");
  });
});

describe("meepleDisplayLabel", () => {
  it("prefixes an auto-generated label that equals the role slug", () => {
    expect(meepleDisplayLabel({
      key: "role_scope-splitter", label: "scope-splitter",
      role: "scope-splitter",
    })).toBe("Meeple · scope-splitter");
  });

  it("keeps a user-provided display name", () => {
    expect(meepleDisplayLabel({
      key: "role_tester", label: "测试工程师", role: "tester",
    })).toBe("测试工程师");
  });
});
