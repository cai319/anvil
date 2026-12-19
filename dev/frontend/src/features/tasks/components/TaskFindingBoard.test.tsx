// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "../../../app/api";
import { TaskFindingBoard } from "./TaskFindingBoard";

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

function okPayload() {
  return {
    items: [],
    total: 0,
    pending: 0,
    gating_pending: 0,
    counts: {},
    reviewers: [],
    board_reviewer_roles: [],
    board: { status: "in_progress", summary: "" },
  };
}

describe("TaskFindingBoard loader reliability", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("shows an explicit error instead of an empty board and retries", async () => {
    vi.spyOn(api, "listFindings").mockRejectedValueOnce(new Error("board offline"));
    vi.spyOn(api, "getFindingSchema").mockResolvedValue({ risk_types: {} } as never);
    vi.spyOn(api, "getIssueTrackerSettings").mockResolvedValue({
      configured: false, server_url: "",
    } as never);
    render(<TaskFindingBoard taskId="T1" onChanged={() => {}} />);

    expect(await screen.findByText(/board offline/)).toBeTruthy();
    expect(screen.queryByText(/问题板尚未录入 finding/)).toBeNull();

    vi.spyOn(api, "listFindings").mockResolvedValueOnce(okPayload() as never);
    fireEvent.click(screen.getByRole("button", { name: "重试" }));
    await waitFor(() => expect(screen.queryByText(/board offline/)).toBeNull());
    expect(screen.getByText("问题板")).toBeTruthy();
  });

  it("aborts the finding loader on unmount", async () => {
    const pending = deferred<never>();
    const listFindings = vi.spyOn(api, "listFindings").mockImplementation((_taskId, params) => {
      void params;
      return pending.promise;
    });
    vi.spyOn(api, "getIssueTrackerSettings").mockResolvedValue({
      configured: false, server_url: "",
    } as never);
    const { unmount } = render(<TaskFindingBoard taskId="T1" onChanged={() => {}} />);
    await waitFor(() => expect(listFindings).toHaveBeenCalled());
    const options = listFindings.mock.calls[0][1] as { signal?: AbortSignal } | undefined;
    expect(options?.signal).toBeInstanceOf(AbortSignal);
    unmount();
    expect(options?.signal?.aborted).toBe(true);
  });

  it("surfaces tracker settings load failure explicitly", async () => {
    vi.spyOn(api, "listFindings").mockResolvedValue(okPayload() as never);
    vi.spyOn(api, "getFindingSchema").mockResolvedValue({ risk_types: {} } as never);
    vi.spyOn(api, "getIssueTrackerSettings").mockRejectedValue(
      new Error("tracker down"),
    );
    render(<TaskFindingBoard taskId="T1" onChanged={() => {}} />);
    expect(await screen.findByText(/问题跟踪设置加载失败：.*tracker down/)).toBeTruthy();
  });
});
