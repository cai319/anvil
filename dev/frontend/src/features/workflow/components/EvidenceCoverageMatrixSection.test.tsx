// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { EvidenceCoverageMatrixSection } from "./EvidenceCoverageMatrixSection";

afterEach(() => cleanup());

const MATRIX = {
  ok: true,
  rows: [{
    acceptance: "登录可用",
    acceptance_ref: "登录可用",
    producer_slice: "S1",
    requirement_id: "E1",
    requirement_kind: "file",
    requirement_kinds: ["file"],
    requirement_description: "登录测试输出、复现命令与文件:行号",
    deliverables: ["reports/login-test.log"],
    candidate_source: {
      source: "deliverables",
      allowed_kinds: ["artifact", "manifest"],
      preferred_kind: "manifest",
      required: true,
    },
    verify_slices: ["S2"],
    verification_methods: ["独立复现并打开交付件"],
  }],
  blocking: [],
};

describe("EvidenceCoverageMatrixSection", () => {
  it("renders acceptance, requirement, candidate source and verify columns", () => {
    render(<EvidenceCoverageMatrixSection matrix={MATRIX} />);
    expect(screen.getByTestId("evidence-coverage-matrix")).toBeTruthy();
    expect(screen.getByText("登录可用")).toBeTruthy();
    expect(screen.getByText("E1")).toBeTruthy();
    expect(screen.getByText(/登录测试输出/)).toBeTruthy();
    expect(screen.getByText(/reports\/login-test\.log/)).toBeTruthy();
    expect(screen.getByText(/deliverables.*artifact\/manifest/)).toBeTruthy();
    expect(screen.getByText("S2")).toBeTruthy();
    expect(screen.getByText("独立复现并打开交付件")).toBeTruthy();
  });

  it("lists blocking issues and uncovered verify acceptance", () => {
    const matrix = {
      ok: false,
      rows: [],
      uncovered_acceptance: [{
        verify_slice: "S2",
        acceptance: "验证通过",
        requirement_ids: ["S1:E1"],
      }],
      blocking: ["[verify_acceptance_uncovered] S2 checks 验证通过"],
    };
    render(<EvidenceCoverageMatrixSection matrix={matrix} />);
    expect(screen.getByText(/未覆盖的 verify 验收/)).toBeTruthy();
    expect(screen.getByText(/S2：验证通过/)).toBeTruthy();
    expect(screen.getByText(/verify_acceptance_uncovered/)).toBeTruthy();
  });

  it("renders nothing when the matrix has no contract data", () => {
    const { container } = render(
      <EvidenceCoverageMatrixSection
        matrix={{ ok: true, rows: [], blocking: [] }}
      />,
    );
    expect(container.firstChild).toBeNull();
  });
});
