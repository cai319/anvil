// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { DraftWorkflowView } from "./DraftWorkflowView";

afterEach(() => cleanup());

const draftTree = {
  schema_version: 2,
  meeple_slots: [
    { meeple_key: "meeple_lead", label: "审查负责人" },
    { meeple_key: "meeple_verifier", label: "独立复核" },
  ],
  meeple_role_binding: {
    meeple_lead: "scope-splitter",
    meeple_verifier: "vuln-verifier",
  },
  steps: [
    {
      step_id: "S1", title: "项目盘点与切片计划", kind: "split_plan",
      meeple_slot: "meeple_lead", depends_on: [],
      entry: ["简报已确认"], acceptance: ["切片计划完整"],
    },
    {
      step_id: "S2", title: "分片审查与独立复核", kind: "loop",
      meeple_slot: "meeple_verifier", depends_on: ["S1"],
      loop: {
        kind: "delivery",
        cycles: { from_step: "S1" },
        body: [
          {
            logical_step_id: "audit", title: "编码审查",
            meeple_slot: "meeple_verifier", depends_on: [],
            entry: ["拿到切片"], acceptance: ["完成审查"],
          },
          {
            logical_step_id: "verify", title: "独立复核",
            meeple_slot: "meeple_verifier", depends_on: ["audit"],
            entry: [], acceptance: [],
          },
        ],
      },
    },
    {
      step_id: "S3", title: "终审", kind: "decision",
      meeple_slot: "meeple_verifier", depends_on: ["S2"],
      entry: [], acceptance: ["确认报告"],
    },
  ],
};

describe("DraftWorkflowView graphical preview", () => {
  it("renders top-level steps as a graph instead of a checklist", () => {
    const { container } = render(<DraftWorkflowView tree={draftTree} />);
    const graph = container.querySelector(".draft-graph");
    expect(graph).not.toBeNull();
    expect(container.querySelector(".draft-step-list")).toBeNull();
    expect(screen.getByText("项目盘点与切片计划")).toBeTruthy();
    expect(screen.getByText("分片审查与独立复核")).toBeTruthy();
    expect(graph?.querySelectorAll(".draft-node")).toHaveLength(3);
    expect(graph?.querySelectorAll("svg.wf-edges > path")).toHaveLength(2);
    expect(screen.getByTestId("draft-meeple-binding").textContent).toContain("scope-splitter");
  });

  it("shows node criteria and loop body details when a graph node is clicked", () => {
    render(<DraftWorkflowView tree={draftTree} />);
    fireEvent.click(screen.getByRole("button", { name: /分片审查与独立复核/ }));
    expect(screen.getAllByText(/切片来自 S1/).length).toBeGreaterThan(0);
    expect(screen.getByText(/入口：拿到切片/)).toBeTruthy();
    expect(screen.getByText(/验收：完成审查/)).toBeTruthy();
  });
});

describe("DraftWorkflowView evidence coverage", () => {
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
