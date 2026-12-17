import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import {
  coverageNotice,
  coverageWarningLabel,
  dimensionLabel,
  questionStatusLabel,
  resolveQuestionIds,
  UNMEASURABLE_COVERAGE_MESSAGE,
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
  it("returns measurable coverage gap dimensions or an empty list", () => {
    expect(visibleCoverageWarnings({
      coverage: {
        measurable: true,
        covered: ["goal"],
        gaps: [{ dimension: "risks", reason: "no_answered_question" }],
        unclassified_questions: 0,
      },
    })).toEqual(["risks"]);
    expect(visibleCoverageWarnings({
      coverage: {
        measurable: false,
        covered: [],
        gaps: [{ dimension: "risks", reason: "no_answered_question" }],
        unclassified_questions: 3,
      },
    })).toEqual([]);
    expect(visibleCoverageWarnings({ coverage_warnings: ["risks"] } as never))
      .toEqual(["risks"]);
    expect(visibleCoverageWarnings({} as never)).toEqual([]);
    expect(visibleCoverageWarnings(null)).toEqual([]);
  });
});

describe("coverageNotice", () => {
  it("reports unmeasurable history instead of per-dimension gaps", () => {
    expect(coverageNotice({
      measurable: false,
      covered: [],
      gaps: [{ dimension: "risks", reason: "no_answered_question" }],
      unclassified_questions: 3,
    })).toEqual({
      kind: "unmeasurable",
      message: UNMEASURABLE_COVERAGE_MESSAGE,
    });
    expect(UNMEASURABLE_COVERAGE_MESSAGE).toBe(
      "历史问题未标注维度，无法计算覆盖度");
  });

  it("uses process wording only for measurable gaps", () => {
    expect(coverageNotice({
      measurable: true,
      covered: ["goal"],
      gaps: [
        { dimension: "constraints", reason: "no_answered_question" },
        { dimension: "risks", reason: "no_answered_question" },
      ],
      unclassified_questions: 0,
    })).toEqual({ kind: "gaps", dimensions: ["constraints", "risks"] });
    expect(coverageNotice({
      measurable: true,
      covered: ["constraints"],
      gaps: [],
      unclassified_questions: 0,
    })).toEqual({ kind: "none" });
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
  it("renders measurable gaps with process wording, not content-missing claims", () => {
    const html = renderToStaticMarkup(createElement(
      CoverageWarningNotice, {
        coverage: {
          measurable: true,
          covered: ["goal"],
          gaps: [
            { dimension: "constraints", reason: "no_answered_question" },
            { dimension: "risks", reason: "no_answered_question" },
          ],
          unclassified_questions: 0,
        },
      }));
    expect(html).toContain("尚未就结构化问题确认：约束");
    expect(html).toContain("尚未就结构化问题确认：风险");
    expect(html).toContain("不阻塞确认");
    expect(html).not.toContain("未覆盖");
    expect(html).not.toContain("简报缺少");
  });

  it("renders unmeasurable history without per-dimension conclusions", () => {
    const html = renderToStaticMarkup(createElement(
      CoverageWarningNotice, {
        coverage: {
          measurable: false,
          covered: [],
          gaps: [{ dimension: "risks", reason: "no_answered_question" }],
          unclassified_questions: 3,
        },
      }));
    expect(html).toContain("历史问题未标注维度，无法计算覆盖度");
    expect(html).not.toContain("风险");
    expect(html).not.toContain("未覆盖");
  });

  it("renders nothing when there are no gaps or warnings", () => {
    const html = renderToStaticMarkup(createElement(
      CoverageWarningNotice, { warnings: [] }));
    expect(html).toBe("");
    const measurable = renderToStaticMarkup(createElement(
      CoverageWarningNotice, {
        coverage: {
          measurable: true,
          covered: ["constraints"],
          gaps: [],
          unclassified_questions: 0,
        },
      }));
    expect(measurable).toBe("");
  });
});
