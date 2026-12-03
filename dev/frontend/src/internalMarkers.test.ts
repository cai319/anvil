import { describe, expect, it } from "vitest";
import { stripSliceCriteria } from "./internalMarkers";

describe("stripSliceCriteria", () => {
  it("removes the internal criteria fence from visible text", () => {
    const text = "开始审查。\n\n```anvil-slice-criteria\n"
      + '{"entry":["a"],"acceptance":["b"]}\n```\n\n结论如下。';
    expect(stripSliceCriteria(text)).toBe("开始审查。\n\n\n\n结论如下。");
  });

  it("leaves normal text untouched and trims", () => {
    expect(stripSliceCriteria("  正常消息  ")).toBe("正常消息");
  });
});
