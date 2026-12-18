// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../../../app/api";
import { ApiError } from "../../../shared/api/errors";
import type { StepPacketResponse, Workflow } from "../../workflow/api/workflows";
import { GateReviewDrawer } from "./GateReviewDrawer";

function packetResponse(overrides: {
  step?: Record<string, unknown>;
  packet?: Record<string, unknown>;
  stale?: boolean;
} = {}): StepPacketResponse {
  return {
    step: {
      step_id: "s1",
      title: "安全检查",
      kind: "gate",
      gate: true,
      status: "submitted",
      depends_on: [],
      ...overrides.step,
    },
    packet: {
      id: "pkt-1",
      task_id: "T-1",
      workflow_id: "W-1",
      execution_no: 1,
      step_id: "s1",
      kind: "gate",
      revision: 2,
      status: "pending_human",
      authority: "human",
      question: "是否可以放行？",
      options: [],
      acceptance: [{
        id: "a1",
        criterion: "测试通过",
        status: "met",
        source: "engine",
        evidence_refs: ["pytest.log"],
      }],
      evidence: [{
        id: "e1",
        kind: "test",
        ref: "pytest.log",
        label: "pytest",
        fresh: true,
      }],
      upstream: [],
      risks: [],
      recommendation: {},
      created_at: "2026-12-01T00:00:00Z",
      ...overrides.packet,
    },
    decisions: [],
    can_decide: {
      human: true,
      role: false,
      authority: "human",
      stale_evidence: Boolean(overrides.stale),
    },
  } as unknown as StepPacketResponse;
}

function timeoutError(): Error {
  const error = new Error("请求超时");
  error.name = "TimeoutError";
  return error;
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function renderDrawer(props: Partial<Parameters<typeof GateReviewDrawer>[0]> = {}) {
  const onClose = vi.fn();
  const onDone = vi.fn();
  render(
    <GateReviewDrawer
      wid="W-1"
      sid="s1"
      taskId="T-1"
      onClose={onClose}
      onDone={onDone}
      {...props}
    />,
  );
  return { onClose, onDone };
}

describe("GateReviewDrawer", () => {
  beforeEach(() => {
    vi.spyOn(api, "getStepPacket").mockResolvedValue(packetResponse());
    vi.spyOn(api, "refreshStepPacket").mockResolvedValue({
      packet: packetResponse().packet!,
      decisions: [],
    });
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("loads the packet with an explicit error state and retries", async () => {
    const getStepPacket = vi.spyOn(api, "getStepPacket");
    getStepPacket.mockRejectedValueOnce(new Error("packet unavailable"));
    renderDrawer();
    expect(await screen.findByText(/packet unavailable/)).toBeTruthy();
    expect(screen.queryByText("是否可以放行？")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "重试" }));
    expect(await screen.findByText("是否可以放行？")).toBeTruthy();
    expect(getStepPacket).toHaveBeenCalledTimes(2);
  });

  it("aborts the packet loader on unmount", async () => {
    const pending = deferred<StepPacketResponse>();
    const getStepPacket = vi.spyOn(api, "getStepPacket").mockReturnValue(pending.promise);
    const { unmount } = render(<GateReviewDrawer wid="W-1" sid="s1" onClose={() => {}} onDone={() => {}} />);
    await waitFor(() => expect(getStepPacket).toHaveBeenCalled());
    const options = getStepPacket.mock.calls[0][2] as { signal?: AbortSignal } | undefined;
    expect(options?.signal).toBeInstanceOf(AbortSignal);
    unmount();
    expect(options?.signal?.aborted).toBe(true);
  });

  it("prevents duplicate approval submissions while the first is in flight", async () => {
    const pending = deferred<Workflow>();
    vi.spyOn(api, "reviewWorkflowStep").mockReturnValue(pending.promise);
    const { onDone, onClose } = renderDrawer();
    expect(await screen.findByText("是否可以放行？")).toBeTruthy();

    const approve = screen.getByRole("button", { name: "通过并放行" });
    fireEvent.click(approve);
    fireEvent.click(approve);
    expect(api.reviewWorkflowStep).toHaveBeenCalledTimes(1);
    expect((screen.getByRole("button", { name: "提交中…" }) as HTMLButtonElement).disabled)
      .toBe(true);

    await act(async () => {
      pending.resolve({ id: "W-1" } as Workflow);
    });
    await waitFor(() => expect(onDone).toHaveBeenCalledTimes(1));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("reports a timeout as an ambiguous outcome instead of a silent failure", async () => {
    vi.spyOn(api, "reviewWorkflowStep").mockRejectedValue(timeoutError());
    const { onDone } = renderDrawer();
    expect(await screen.findByText("是否可以放行？")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "通过并放行" }));
    expect(await screen.findByText(/操作超时，结果未知/)).toBeTruthy();
    expect(screen.getByText(/请刷新确认最新状态后再重试/)).toBeTruthy();
    expect(onDone).not.toHaveBeenCalled();
    expect((screen.getByRole("button", { name: "通过并放行" }) as HTMLButtonElement).disabled)
      .toBe(false);
  });

  it("reports a 409 conflict with refresh guidance", async () => {
    vi.spyOn(api, "reviewWorkflowStep").mockRejectedValue(
      new ApiError("409 Conflict: packet already decided", 409, "packet already decided"),
    );
    const { onDone } = renderDrawer();
    expect(await screen.findByText("是否可以放行？")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "通过并放行" }));
    expect(await screen.findByText(/状态冲突/)).toBeTruthy();
    expect(screen.getByText(/已刷新最新状态/)).toBeTruthy();
    expect(onDone).not.toHaveBeenCalled();
  });

  it("validates reject feedback before calling the API", async () => {
    const review = vi.spyOn(api, "reviewWorkflowStep");
    renderDrawer();
    expect(await screen.findByText("是否可以放行？")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "打回重做" }));
    expect(await screen.findByText("打回必须填写具体原因与修改要求")).toBeTruthy();
    expect(review).not.toHaveBeenCalled();
  });

  it("requires manual verdicts for decision steps and submits them", async () => {
    vi.spyOn(api, "getStepPacket").mockResolvedValue(packetResponse({
      step: { kind: "decision", gate: false, decision_authority: "human" },
      packet: {
        kind: "decision",
        authority: "human",
        acceptance: [{
          id: "m1",
          criterion: "人工核对",
          status: "unknown",
          source: "manual",
          evidence_refs: [],
        }],
      },
    }));
    const decide = vi.spyOn(api, "decideWorkflowStep").mockResolvedValue({ id: "W-1" } as Workflow);
    renderDrawer();
    expect(await screen.findByText("是否可以放行？")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "批准决策" }));
    expect(await screen.findByText(/manual 验收项必须逐项判定/)).toBeTruthy();
    expect(decide).not.toHaveBeenCalled();

    fireEvent.change(screen.getByRole("combobox"), { target: { value: "met" } });
    fireEvent.change(screen.getByPlaceholderText("证据引用（逗号分隔）"), {
      target: { value: "check.log, report.md" },
    });
    fireEvent.click(screen.getByRole("button", { name: "批准决策" }));

    await waitFor(() => expect(decide).toHaveBeenCalledTimes(1));
    expect(decide.mock.calls[0][2]).toMatchObject({
      approve: true,
      verdicts: [{ id: "m1", status: "met", evidence_refs: ["check.log", "report.md"] }],
    });
  });
});
