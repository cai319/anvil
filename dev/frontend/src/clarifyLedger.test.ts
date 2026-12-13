import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import {
  confirmBlockedByScopeAck,
  coverageWarningLabel,
  resolveQuestionIds,
  visibleCoverageWarnings,
} from "./clarifyLedger";
import {
  CoverageWarningNotice,
  ScopeImpactAck,
} from "./components/ClarificationScopeControls";

describe("coverageWarningLabel", () => {
  it("maps the fixed vocabulary and falls back to the raw value", () => {
    expect(coverageWarningLabel("constraints")).toBe("约束");
    expect(coverageWarningLabel("risks")).toBe("风险");
    expect(coverageWarningLabel("acceptance")).toBe("验收");
    expect(coverageWarningLabel("unknown")).toBe("unknown");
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

describe("confirmBlockedByScopeAck", () => {
  it("blocks only when required and not acknowledged", () => {
    expect(confirmBlockedByScopeAck(true, false)).toBe(true);
    expect(confirmBlockedByScopeAck(true, true)).toBe(false);
    expect(confirmBlockedByScopeAck(false, false)).toBe(false);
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

  it("renders the scope acknowledgment only when required", () => {
    const required = renderToStaticMarkup(createElement(ScopeImpactAck, {
      required: true, checked: false, onChange: () => undefined,
    }));
    expect(required).toContain("checkline");
    expect(required).toContain("type=\"checkbox\"");
    expect(required).toContain("假设/风险变化");

    const hidden = renderToStaticMarkup(createElement(ScopeImpactAck, {
      required: false, checked: false, onChange: () => undefined,
    }));
    expect(hidden).toBe("");
  });

  it("marks the acknowledgment checked and disabled when requested", () => {
    const html = renderToStaticMarkup(createElement(ScopeImpactAck, {
      required: true, checked: true, disabled: true,
      onChange: () => undefined,
    }));
    expect(html).toContain("checked");
    expect(html).toContain("disabled");
  });
});
