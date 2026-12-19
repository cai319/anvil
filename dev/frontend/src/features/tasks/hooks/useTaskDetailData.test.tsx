// @vitest-environment jsdom
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, type Task, type WorkflowSummary } from "../../../app/api";
import { queries } from "../../../app/queries";
import { ApiError } from "../../../shared/api/errors";
import { resetQueryCache } from "../../../shared/data/queryCache";
import type {
  ClarificationState, FindingSummary, TaskDeliverables, TaskLeases, Workflow,
  WorkflowGraphResponse, WorkflowHistoryItem, WorkflowSlices,
} from "../../../app/api";
import { useTaskDetailChatTab } from "./useTaskDetailChatTab";
import { useTaskDetailData } from "./useTaskDetailData";

function task(overrides: Record<string, unknown> = {}): Task {
  return {
    id: "T1",
    title: "任务一",
    description: "描述",
    status: "in_progress",
    planner: "cindy",
    assignees: ["dev"],
    role_claims: [],
    acceptance: [],
    scope_paths: [],
    tags: [],
    issue_board_enabled: true,
    updated_at: "2026-12-01T00:00:00Z",
    ...overrides,
  } as unknown as Task;
}

function workflowSummary(): WorkflowSummary {
  return {
    id: "W1",
    task_id: "T1",
    status: "running",
    execution_no: 1,
    steps: [],
    updated_at: "2026-12-01T00:00:00Z",
  } as unknown as WorkflowSummary;
}

function workflow(): Workflow {
  return {
    id: "W1",
    task_id: "T1",
    status: "running",
    steps: [],
    updated_at: "2026-12-01T00:00:00Z",
  } as unknown as Workflow;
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

function stubHappyPath() {
  vi.spyOn(queries, "roles").mockResolvedValue([]);
  vi.spyOn(queries, "roleRuntimes").mockResolvedValue([]);
  vi.spyOn(queries, "taskTimeline").mockResolvedValue({
    items: [], has_more: false, next_cursor: null,
  } as never);
  vi.spyOn(queries, "taskRuns").mockResolvedValue([]);
  vi.spyOn(queries, "taskWorkflowSummary").mockResolvedValue(workflowSummary());
  vi.spyOn(queries, "taskRoleStates").mockResolvedValue({ task_id: "T1", roles: [] });
  vi.spyOn(api, "getTask").mockResolvedValue(task());
  vi.spyOn(api, "getClarification").mockResolvedValue({
    task_id: "T1", status: "none",
  } as unknown as ClarificationState);
  vi.spyOn(api, "listTaskDecisions").mockResolvedValue([]);
  vi.spyOn(api, "listDrafts").mockResolvedValue([]);
  vi.spyOn(api, "getTaskWorkflow").mockResolvedValue(workflow());
  vi.spyOn(api, "listTaskWorkflows").mockResolvedValue([] as WorkflowHistoryItem[]);
  vi.spyOn(api, "listTaskLeases").mockResolvedValue({
    paths: [], steps: [],
  } as unknown as TaskLeases);
  vi.spyOn(api, "getTaskDeliverables").mockResolvedValue({
    items: [], count: 0, core_count: 0,
  } as unknown as TaskDeliverables);
  vi.spyOn(api, "listTaskChildrenUnified").mockResolvedValue({
    items: [],
  } as never);
  vi.spyOn(api, "getFindingSummary").mockResolvedValue({
    total: 0, pending: 0, gating_pending: 0,
  } as unknown as FindingSummary);
  vi.spyOn(api, "getWorkflowMetrics").mockResolvedValue({} as never);
  vi.spyOn(api, "getWorkflowGraph").mockResolvedValue({
    added: [], changed: [],
  } as unknown as WorkflowGraphResponse);
  vi.spyOn(api, "getWorkflowSlices").mockResolvedValue({
    workflow_id: "W1", loops: [], cycles: [], slices: [],
  } as unknown as WorkflowSlices);
  vi.spyOn(api, "getExecutionCycles").mockResolvedValue({ cycles: [] } as never);
  vi.spyOn(api, "getExecutionSlices").mockResolvedValue({ slices: [] } as never);
}

describe("useTaskDetailData controller", () => {
  beforeEach(() => {
    window.history.replaceState({}, "", "/tasks/T1");
    stubHappyPath();
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("continues forward after a burst without losing previously loaded history", async () => {
    const page = (n: number, cursor: string | null) => ({
      items: [{ key: "activity-" + n, ts: "t" }], next_cursor: cursor, has_more: !!cursor,
    } as Awaited<ReturnType<typeof api.getTaskTimeline>>);
    const timeline = vi.mocked(queries.taskTimeline)
      .mockResolvedValueOnce(page(2, "older"))
      .mockResolvedValueOnce(page(3, "forward-3"))
      .mockResolvedValueOnce(page(4, "forward-4"))
      .mockResolvedValueOnce(page(5, null));
    vi.spyOn(api, "getTaskTimeline").mockResolvedValueOnce(page(1, null));
    const { result } = renderHook(() => useTaskDetailChatTab({ id: "T1", task: task(), roles: [] }));
    await act(() => result.current.refreshChat());
    await act(() => result.current.loadEarlierTimeline());
    await act(() => result.current.refreshChat());
    expect(timeline).toHaveBeenCalledTimes(3);
    await act(() => result.current.refreshChat());
    expect(timeline.mock.calls.map(([, opts]) => opts?.after_id))
      .toEqual([undefined, "activity-2", "forward-3", "forward-4"]);
    expect(result.current.timeline.map(e => e.key)).toEqual(
      [1, 2, 3, 4, 5].map(n => "activity-" + n));
    expect(result.current.timelineHasMore).toBe(false);
    const events = result.current.timeline;
    await act(() => result.current.refreshChat());
    expect(result.current.timeline).toBe(events);
  });

  it("loads the task shell and chat-tab data through the refresh plan", async () => {
    const { result } = renderHook(() => useTaskDetailData("T1"));
    await waitFor(() => expect(result.current.task?.id).toBe("T1"));
    await waitFor(() => expect(result.current.rolesError).toBeNull());

    expect(api.getTask).toHaveBeenCalledWith("T1", expect.objectContaining({
      signal: expect.any(AbortSignal),
    }));
    expect(queries.taskTimeline).toHaveBeenCalled();
    expect(api.getClarification).toHaveBeenCalled();
    expect(api.listTaskDecisions).toHaveBeenCalled();
    expect(api.listDrafts).toHaveBeenCalled();
    expect(api.getTaskDeliverables).toHaveBeenCalled();
    expect(api.listTaskChildrenUnified).toHaveBeenCalled();
    expect(queries.taskWorkflowSummary).toHaveBeenCalled();
    expect(result.current.tab).toBe("chat");
    expect(result.current.error).toBeNull();
  });

  it("keeps explicit per-loader errors instead of collapsing failures to empty", async () => {
    vi.spyOn(queries, "taskTimeline").mockRejectedValue(new Error("timeline down"));
    vi.spyOn(api, "getClarification").mockRejectedValue(new Error("clarify down"));
    vi.spyOn(api, "listTaskDecisions").mockRejectedValue(new Error("decisions down"));
    vi.spyOn(api, "listDrafts").mockRejectedValue(new Error("drafts down"));
    vi.spyOn(queries, "taskRuns").mockRejectedValue(new Error("runs down"));
    vi.spyOn(api, "getTaskDeliverables").mockRejectedValue(new Error("deliverables down"));
    vi.spyOn(api, "listTaskChildrenUnified").mockRejectedValue(new Error("children down"));
    vi.spyOn(api, "listTaskDelegations").mockRejectedValue(new Error("legacy del down"));
    vi.spyOn(api, "listDispatches").mockRejectedValue(new Error("legacy dispatch down"));
    vi.spyOn(api, "getFindingSummary").mockRejectedValue(new Error("findings down"));
    vi.spyOn(queries, "taskRoleStates").mockRejectedValue(new Error("role states down"));
    vi.spyOn(queries, "taskWorkflowSummary").mockRejectedValue(new Error("summary down"));

    const { result } = renderHook(() => useTaskDetailData("T1"));
    await waitFor(() => expect(result.current.task?.id).toBe("T1"));
    await waitFor(() => expect(result.current.timelineError).toBeTruthy());
    await waitFor(() => expect(result.current.deliverablesError).toBeTruthy());

    expect(result.current.timelineError).toContain("timeline down");
    expect(result.current.clarificationError).toContain("clarify down");
    expect(result.current.decisionsError).toContain("decisions down");
    expect(result.current.draftsError).toContain("drafts down");
    expect(result.current.runsError).toContain("runs down");
    expect(result.current.deliverablesError).toContain("deliverables down");
    expect(result.current.deliverablesLoaded).toBe(false);
    expect(result.current.childrenError).toContain("children down");
    expect(result.current.findingSummaryError).toContain("findings down");
    expect(result.current.roleStatesError).toContain("role states down");
    expect(result.current.workflowError).toContain("summary down");
    // Failed loaders never substitute empty successful data.
    expect(result.current.workflowSummary).toBeNull();
    expect(result.current.findingSummary).toBeNull();
  });

  it("aborts task loading on unmount", async () => {
    const pending = deferred<Task>();
    const getTask = vi.spyOn(api, "getTask").mockImplementation((_id, opts) => {
      pending.promise.catch(() => {});
      void opts;
      return pending.promise;
    });
    const { unmount } = renderHook(() => useTaskDetailData("T1"));
    await waitFor(() => expect(getTask).toHaveBeenCalled());
    const signal = (getTask.mock.calls[0][1] as { signal?: AbortSignal }).signal;
    expect(signal).toBeInstanceOf(AbortSignal);
    unmount();
    expect(signal?.aborted).toBe(true);
  });

  it("aborts the superseded loader and ignores its stale response", async () => {
    const first = deferred<ClarificationState>();
    const second = deferred<ClarificationState>();
    let call = 0;
    const signals: AbortSignal[] = [];
    vi.spyOn(api, "getClarification").mockImplementation((_id, opts) => {
      const signal = opts?.signal as AbortSignal;
      signals.push(signal);
      call += 1;
      return call === 1 ? first.promise : second.promise;
    });
    const { result } = renderHook(() => useTaskDetailData("T1"));
    await waitFor(() => expect(call).toBe(1));

    let refreshPromise!: Promise<unknown>;
    act(() => {
      refreshPromise = result.current.refresh();
    });
    await waitFor(() => expect(call).toBe(2));
    expect(signals[0].aborted).toBe(true);
    expect(signals[1].aborted).toBe(false);

    await act(async () => {
      second.resolve({ task_id: "T1", status: "confirmed" } as unknown as ClarificationState);
      await refreshPromise;
    });
    await waitFor(() => expect(result.current.clarification?.status).toBe("confirmed"));

    await act(async () => {
      first.resolve({ task_id: "T1", status: "stale" } as unknown as ClarificationState);
    });
    expect(result.current.clarification?.status).toBe("confirmed");
  });

  it("prevents duplicate task actions while the first mutation is in flight", async () => {
    const { result } = renderHook(() => useTaskDetailData("T1"));
    await waitFor(() => expect(result.current.task?.id).toBe("T1"));

    const pending = deferred<void>();
    const work = vi.fn(() => pending.promise);
    let first!: Promise<void>;
    let second!: Promise<void>;
    act(() => {
      first = result.current.act(work);
      second = result.current.act(work);
    });
    expect(work).toHaveBeenCalledTimes(1);
    expect(result.current.busy).toBe(true);

    await act(async () => {
      pending.resolve();
      await Promise.all([first, second]);
    });
    await waitFor(() => expect(result.current.busy).toBe(false));
  });

  it("surfaces mutation timeout and conflict outcomes explicitly", async () => {
    const { result } = renderHook(() => useTaskDetailData("T1"));
    await waitFor(() => expect(result.current.task?.id).toBe("T1"));

    await act(async () => {
      await result.current.act(() => Promise.reject(timeoutError()));
    });
    expect(result.current.revisionNotice).toContain("操作超时，结果未知");

    await act(async () => {
      await result.current.act(() => Promise.reject(
        new ApiError("409 Conflict: stale", 409, {
          impact: { classification: "stale", summary: "changed", safe: false },
        }),
      ));
    });
    expect(result.current.revisionNotice).toContain("重新预览");

    await act(async () => {
      await result.current.act(() => Promise.reject(
        new ApiError("409 Conflict: already done", 409, "already done"),
      ));
    });
    expect(result.current.revisionNotice).toContain("状态冲突");
    expect(result.current.error).toBeNull();
  });

  it("switching tabs refreshes the new tab plan and updates the URL", async () => {
    const { result } = renderHook(() => useTaskDetailData("T1"));
    await waitFor(() => expect(result.current.task?.id).toBe("T1"));
    await waitFor(() => expect(result.current.task).toBeTruthy());

    const deliverableCalls = (api.getTaskDeliverables as ReturnType<typeof vi.fn>).mock.calls.length;
    act(() => {
      result.current.selectTab("workflow");
    });
    expect(result.current.tab).toBe("workflow");
    expect(window.location.search).toContain("tab=workflow");

    await waitFor(() => expect(result.current.displayWorkflow?.id).toBe("W1"));
    expect(api.getTaskWorkflow).toHaveBeenCalled();
    const afterCalls = (api.getTaskDeliverables as ReturnType<typeof vi.fn>).mock.calls.length;
    expect(afterCalls).toBe(deliverableCalls);
  });
});

describe("workflow remediation auto-refresh (#508)", () => {
  beforeEach(() => {
    resetQueryCache();
    window.history.replaceState({}, "", "/tasks/T1?tab=workflow");
    stubHappyPath();
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("reloads workflow slices and updates the view model when remediation state changes", async () => {
    const slicesSpy = vi.spyOn(api, "getWorkflowSlices");
    const { result } = renderHook(() => useTaskDetailData("T1"));
    await waitFor(() => expect(result.current.displayWorkflow?.id).toBe("W1"));
    await waitFor(() => expect(slicesSpy).toHaveBeenCalled());
    const callsBefore = slicesSpy.mock.calls.length;

    const updatedSummary = {
      ...workflowSummary(),
      evidence_remediation_count: 2,
      evidence_remediation_in_progress: true,
      evidence_remediation_round: 2,
      evidence_remediation_strategy: "evidence_remediation",
      evidence_remediation_next_at: null,
      evidence_remediation_target_slice_ids: ["S1"],
      context_remediation_count: 0,
      context_remediation_in_progress: false,
      context_remediation_round: 0,
      context_remediation_strategy: null,
      context_remediation_next_at: null,
      context_remediation_target_slice_ids: [],
    } as unknown as WorkflowSummary;
    vi.mocked(queries.taskWorkflowSummary).mockResolvedValue(updatedSummary);
    vi.mocked(api.getWorkflowSlices).mockResolvedValue({
      workflow_id: "W1",
      task_id: "T1",
      loops: [],
      cycles: [],
      slices: [{
        step_id: "S1",
        slice_id: "S1",
        status: "failed",
        evidence_remediation_count: 2,
        evidence_remediation_in_progress: true,
        evidence_remediation_round: 2,
        evidence_remediation_strategy: "evidence_remediation",
        evidence_remediation_next_at: null,
        evidence_remediation_target_slice_ids: ["S1"],
      }],
    } as unknown as WorkflowSlices);

    resetQueryCache();
    await act(async () => {
      await result.current.refresh();
    });
    await waitFor(() => expect(slicesSpy.mock.calls.length).toBeGreaterThan(callsBefore));
    await waitFor(() => expect(
      result.current.workflowViewModel?.evidence_remediation?.label,
    ).toBe("自动补齐证据中（第 2 轮）"));
  });
});

describe("chat deep link highlight pagination", () => {
  beforeEach(() => {
    resetQueryCache();
    window.history.replaceState(
      {}, "", "/tasks/T1?tab=chat&highlight=activity-3");
    stubHappyPath();
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("keeps the highlight while loading older pages until the target appears", async () => {
    const calls: Array<Record<string, unknown>> = [];
    vi.spyOn(queries, "taskTimeline").mockImplementation(async (_id, opts) => {
      const options = (opts ?? {}) as Record<string, unknown>;
      calls.push(options);
      return {
        items: [
          {
            key: "activity-4", ts: "2026-01-01T00:00:04+00:00",
            kind: "comment", role: "human", payload: { body: "newer 1" },
          },
          {
            key: "activity-5", ts: "2026-01-01T00:00:05+00:00",
            kind: "comment", role: "human", payload: { body: "newer 2" },
          },
        ],
        has_more: true, next_cursor: "cursor-2",
      } as never;
    });
    vi.spyOn(api, "getTaskTimeline").mockImplementation(async (_id, opts) => {
      const options = (opts ?? {}) as Record<string, unknown>;
      calls.push(options);
      if (options.cursor === "cursor-2") {
        return {
          items: [{
            key: "activity-3", ts: "2026-01-01T00:00:03+00:00",
            kind: "comment", role: "human", payload: { body: "target" },
          }],
          has_more: false, next_cursor: null,
        } as never;
      }
      return { items: [], has_more: false, next_cursor: null } as never;
    });

    const { result } = renderHook(() => useTaskDetailData("T1"));
    await waitFor(() => expect(
      result.current.timeline.some((ev) => ev.key === "activity-3"),
    ).toBe(true));

    expect(result.current.highlightKey).toBe("activity-3");
    expect(calls.some((call) => call.cursor === "cursor-2")).toBe(true);
    expect(window.location.search).toContain("highlight=activity-3");
  });
});
