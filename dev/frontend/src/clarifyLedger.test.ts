import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import {
  coverageWarningLabel,
  dimensionLabel,
  questionStatusLabel,
  resolveQuestionIds,
  visibleCoverageWarnings,
} from "./clarifyLedger";
import { CoverageWarningNotice } from "./components/ClarificationScopeControls";

describe("coverageWarningLabel", () => {
  it("maps the fixed vocabulary and falls back to the raw value", () => {
    expect(coverageWarningLabel("constraints")).toBe("约束");
    expect(coverageWarningLabel("risks")).toBe("风险");
    expect(coverageWarningLabel("acceptance")).toBe("验收");
    expect(coverageWarningLabel("delivery_basis")).toBe("交付基础");
    expect(coverageWarningLabel("unknown")).toBe("unknown");
  });

  it("exposes dimension and question status labels", () => {
    expect(dimensionLabel("non_goals")).toBe("非目标");
    expect(questionStatusLabel("blocking")).toBe("阻塞");
    expect(questionStatusLabel("open")).toBe("待接受");
    expect(questionStatusLabel("accepted")).toBe("已接受");
    expect(questionStatusLabel(undefined, true)).toBe("阻塞");
    expect(questionStatusLabel(undefined, false)).toBe("待接受");
    expect(questionStatusLabel(undefined, undefined)).toBeNull();
  });
});

describe("visibleCoverageWarnings", () => {
  it("returns the backend warnings or an empty list", () => {
    expect(visibleCoverageWarnings({ coverage_warnings: ["risks"] } as never))
      .toEqual(["risks"]);
    expect(visibleCoverageWarnings({} as never)).toEqual([]);
    expect(visibleCoverageWarnings(null)).toEqual([]);
  });
});

describe("resolveQuestionIds", () => {
  it("falls back to qN and suffixes duplicate ids", () => {
    expect(resolveQuestionIds([
      { id: "scope" },
      { id: null },
      { id: "scope" },
      { id: "scope" },
    ])).toEqual(["scope", "q2", "scope-2", "scope-3"]);
  });
});

describe("ClarificationScopeControls", () => {
  it("renders one non-blocking warning per uncovered dimension", () => {
    const html = renderToStaticMarkup(createElement(
      CoverageWarningNotice, { warnings: ["constraints", "risks"] }));
    expect(html).toContain("未覆盖：约束");
    expect(html).toContain("未覆盖：风险");
    expect(html).toContain("不阻塞确认");
  });

  it("renders nothing when there are no coverage warnings", () => {
    const html = renderToStaticMarkup(createElement(
      CoverageWarningNotice, { warnings: [] }));
    expect(html).toBe("");
  });
});
