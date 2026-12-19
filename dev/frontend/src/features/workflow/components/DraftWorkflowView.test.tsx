// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { DraftWorkflowView } from "./DraftWorkflowView";

afterEach(() => cleanup());

describe("DraftWorkflowView", () => {
  it("shows the Evidence Coverage Matrix in the draft approval view", () => {
    const tree = {
      schema_version: 2,
      meeple_slots: [{ meeple_key: "meeple_impl", label: "实现者" }],
      meeple_role_binding: { meeple_impl: "dev" },
      steps: [{
        step_id: "S1", kind: "flat", title: "实现", meeple_slot: "meeple_impl",
        acceptance: ["登录可用"],
      }],
    };
    render(
      <DraftWorkflowView
        tree={tree}
        matrix={{
          ok: true,
          rows: [{
            acceptance: "登录可用",
            producer_slice: "S1",
            requirement_id: "E1",
            requirement_kind: "file",
            requirement_description: "登录测试输出、复现命令与文件:行号",
            deliverables: ["reports/login-test.log"],
            candidate_source: {
              source: "deliverables",
              allowed_kinds: ["artifact", "manifest"],
              preferred_kind: "manifest",
            },
            verify_slices: ["S2"],
            verification_methods: ["独立复现"],
          }],
          blocking: [],
        }}
      />,
    );
    expect(screen.getByTestId("evidence-coverage-matrix")).toBeTruthy();
    expect(screen.getByText("E1")).toBeTruthy();
    expect(screen.getByText("S2")).toBeTruthy();
  });
});
