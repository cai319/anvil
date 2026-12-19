import { describe, expect, it } from "vitest";
import type {
  ExecutionCycle,
  ExecutionSlice,
} from "../api/workflows";
import {
  buildWorkflowViewModel,
  cycleCardTitle,
  entrySliceLabel,
  executionStatusBadge,
  isEntrySlice,
  shortRef,
  sliceCardTitle,
  sliceProgress,
  type ExecutionBoard,
} from "./workflowViewModel";

function cycle(overrides: Partial<ExecutionCycle> = {}): ExecutionCycle {
  return {
    cycle_id: "cyc_1",
    cycle_key: "C1",
    loop_item_id: "L1",
    title: "认证",
    state: "published",
    status: "pending",
    slice_count: 2,
    done_count: 0,
    entry_slice_id: "sl_impl",
    entry_logical_step_id: "impl",
    delivers: [],
    acceptance: [],
    entry: [],
    blocked_by: [],
    ...overrides,
  };
}

function slice(overrides: Partial<ExecutionSlice> = {}): ExecutionSlice {
  return {
    slice_id: "sl_impl",
    step_id: "L1",
    logical_step_id: "impl",
    cycle_id: "cyc_1",
    cycle_key: "C1",
    loop_item_id: "L1",
    is_entry_slice: false,
    status: "pending",
    role_slug: "developer",
    title: "实现",
    slice_kind: "loop_slice",
    slice_index: 0,
    depends_on: [],
    cycle_blocked_by: [],
    ...overrides,
  };
}

function board(
  cycles: ExecutionCycle[],
  slices: ExecutionSlice[],
  extra?: {
    cyclesPayload?: unknown;
    slicesPayload?: unknown;
  },
): ExecutionBoard {
  return buildWorkflowViewModel(null, null, {
    cycles: extra?.cyclesPayload ?? {
      workflow_id: "W1", cycles, loops: [], total: cycles.length,
    },
    slices: extra?.slicesPayload ?? {
      workflow_id: "W1", slices, total: slices.length,
    },
  }).execution;
}

describe("execution view model parsing", () => {
  it("tolerates partial/legacy payloads", () => {
    const view = board([], [], {
      cyclesPayload: {},
      slicesPayload: { slices: [null, "bad", { slice_id: "S1" }] },
    });
    expect(view.cycles).toEqual([]);
    expect(view.loops).toEqual([]);
    expect(view.totalCycles).toBe(0);
    expect(view.standalone.map((row) => row.sliceId)).toEqual(["S1"]);
  });

  it("shortens immutable refs", () => {
    expect(shortRef("git:0123456789abcdef")).toBe("git:01234567…");
    expect(shortRef("short")).toBe("short");
  });

  it("keeps execution status copy while sharing one status vocabulary", () => {
    expect(executionStatusBadge("approved")).toEqual({
      label: "已通过", tone: "green",
    });
    expect(executionStatusBadge("running")).toEqual({
      label: "进行中", tone: "yellow",
    });
  });
});

describe("empty / published / running states", () => {
  it("is empty when neither cycles nor slices exist", () => {
    const view = board([], []);
    expect(view.phase).toBe("empty");
    expect(view.phaseLabel).toBe("尚无执行实例");
    expect(view.totalCycles).toBe(0);
    expect(view.totalSlices).toBe(0);
  });

  it("is published when cycles exist but nothing is active", () => {
    const view = board([cycle()], [slice(), slice({
      slice_id: "sl_verify", logical_step_id: "verify", slice_index: 1,
    })]);
    expect(view.phase).toBe("published");
    expect(view.phaseLabel).toBe("已发布");
    expect(view.cycles[0].cycleId).toBe("cyc_1");
  });

  it("is running when any slice is active", () => {
    const view = board([cycle()], [
      slice({ status: "approved" }),
      slice({ slice_id: "sl_verify", status: "running" }),
    ]);
    expect(view.phase).toBe("running");
    expect(view.phaseLabel).toBe("执行中");
  });

  it("is done when every slice is finished", () => {
    const view = board([cycle()], [
      slice({ status: "approved" }),
      slice({ slice_id: "sl_verify", status: "skipped" }),
    ]);
    expect(view.phase).toBe("done");
  });

  it("does not treat the legacy done token as a slice status", () => {
    const view = board([cycle()], [
      slice({ status: "approved" }),
      slice({ slice_id: "sl_verify", status: "done" }),
    ]);
    expect(view.phase).not.toBe("done");
  });

  it("uses the server summary for phase and totals", () => {
    const view = board([], [], {
      cyclesPayload: null,
      slicesPayload: {
        workflow_id: "W1",
        slices: [],
        summary: { done_count: 2, total_count: 2, aggregate_status: "approved" },
        total: 0,
        limit: null,
        offset: 0,
      },
    });
    expect(view.phase).toBe("done");
    expect(view.totalSlices).toBe(2);
  });
});

describe("canonical cycle/slice grouping", () => {
  it("groups slices by cycle_id and keeps cycle_key as a label", () => {
    const view = board(
      [cycle({ cycle_id: "cyc_a", cycle_key: "A" }),
        cycle({ cycle_id: "cyc_b", cycle_key: "B" })],
      [slice({ cycle_id: "cyc_a", slice_id: "sl_1" }),
        slice({ cycle_id: "cyc_b", slice_id: "sl_2" })],
    );
    expect(view.cycles.map((c) => c.cycleId)).toEqual(["cyc_a", "cyc_b"]);
    expect(view.cycles.map((c) => c.cycleKey)).toEqual(["A", "B"]);
    expect(view.cycles[0].slices.map((s) => s.sliceId)).toEqual(["sl_1"]);
    expect(view.cycles[1].slices.map((s) => s.sliceId)).toEqual(["sl_2"]);
  });

  it("never synthesizes a cycle for a flat slice", () => {
    const view = board([], [slice({
      slice_id: "S1", cycle_id: null, cycle_key: null, logical_step_id: null,
    })]);
    expect(view.cycles).toEqual([]);
    expect(view.standalone.map((s) => s.sliceId)).toEqual(["S1"]);
    expect(view.phase).toBe("published");
  });

  it("keeps slices with an unknown cycle_id out of the cycle groups", () => {
    const view = board([cycle({ cycle_id: "cyc_a" })],
      [slice({ cycle_id: "cyc_missing", slice_id: "sl_x" })]);
    expect(view.cycles[0].slices).toEqual([]);
    expect(view.unmatched.map((s) => s.sliceId)).toEqual(["sl_x"]);
  });

  it("marks the entry slice and labels it", () => {
    const view = board([cycle()], [
      slice({ is_entry_slice: true }),
      slice({ slice_id: "sl_verify", logical_step_id: "verify" }),
    ]);
    const [entry, other] = view.cycles[0].slices;
    expect(isEntrySlice(view.cycles[0], entry)).toBe(true);
    expect(isEntrySlice(view.cycles[0], other)).toBe(false);
    expect(entrySliceLabel(view.cycles[0])).toBe("impl");
    expect(sliceProgress(view.cycles[0])).toBe("0/2 块");
  });

  it("maps card titles from canonical fields", () => {
    const view = board([cycle()], [slice()]);
    expect(cycleCardTitle(view.cycles[0])).toBe("C1 · 认证");
    expect(sliceCardTitle(view.cycles[0].slices[0])).toBe("impl");
  });
});

describe("Working Set / Evidence / Candidate placeholders", () => {
  it("shows placeholders when the backend has not landed them yet", () => {
    const view = board([cycle()], [slice()]);
    expect(view.cycles[0].workingSet.available).toBe(false);
    expect(view.cycles[0].workingSet.label).toBe("Working Set 未发布");
    expect(view.cycles[0].evidence.available).toBe(false);
    expect(view.cycles[0].evidence.label).toBe("暂无验收证据");
    expect(view.cycles[0].candidate.available).toBe(false);
    expect(view.cycles[0].candidate.label).toBe("候选版本待登记");
  });

  it("surfaces version, evidence and candidate when available", () => {
    const view = board([cycle({
      working_set_version: 3,
      acceptance_evidence_status: "recorded",
      candidate_version_ref: "git:0123456789abcdef",
    })], [slice()]);
    const [group] = view.cycles;
    expect(group.workingSet).toMatchObject({
      available: true, version: 3, label: "Working Set v3", tone: "green",
    });
    expect(group.evidence).toMatchObject({
      available: true, label: "验收证据已记录", tone: "green",
    });
    expect(group.candidate.available).toBe(true);
    expect(group.candidate.ref).toBe("git:0123456789abcdef");
  });

  it("marks invalidated evidence as red", () => {
    const view = board([cycle({ acceptance_evidence_status: "invalidated" })], []);
    expect(view.cycles[0].evidence.tone).toBe("red");
  });
});

describe("sub-issue card deliverables and blockers", () => {
  it("exposes cycle deliverables and blockers", () => {
    const view = board([cycle({
      delivers: ["登录接口", "鉴权中间件"],
      blocked_by: ["C0"],
    })], [slice()]);
    expect(view.cycles[0].subIssue).toMatchObject({
      deliverables: ["登录接口", "鉴权中间件"],
      blockers: ["C0"],
      hasDeliverables: true,
      hasBlockers: true,
    });
  });

  it("falls back to slice cycle blockers and flags empty deliverables", () => {
    const view = board([cycle()], [slice({ cycle_blocked_by: ["C0"] })]);
    expect(view.cycles[0].subIssue.deliverables).toEqual([]);
    expect(view.cycles[0].subIssue.hasDeliverables).toBe(false);
    expect(view.cycles[0].subIssue.blockers).toEqual(["C0"]);
  });
});

describe("execution board shares slices read-model fields", () => {
  it("carries cycle phase, pending decision counts and waiting facts enriches into execution cards", () => {
    const view = buildWorkflowViewModel({
      workflow_id: "W1",
      task_id: "T1",
      loops: [{
        loop_item_id: "L1", kind: "refactor", cycles: ["C1"],
        concurrency: "serial",
      }],
      cycles: [{
        cycle_key: "C1", title: "认证", loop_item_id: "L1",
        pending_decision_count: 2, phase: "expand",
        waiting_for_human: true, waiting_reason: "decision_pending",
        waiting_since: "2026-12-15T01:00:00Z",
      }],
      slices: [{
        step_id: "sl_impl", slice_id: "sl_impl", title: "实现",
        cycle_key: "C1", loop_item_id: "L1", logical_step_id: "impl",
        slice_kind: "loop_body", status: "running",
        pending_decision_id: "dec-1",
        waiting_for_human: true, waiting_reason: "decision_pending",
        waiting_since: "2026-12-15T01:00:00Z",
      }],
    }, { id: "W1", task_id: "T1", steps: [] }, {
      cycles: {
        workflow_id: "W1",
        cycles: [cycle({ cycle_key: "C1", loop_item_id: "L1" })],
        loops: [],
        total: 1,
      },
      slices: {
        workflow_id: "W1",
        slices: [slice({ slice_id: "sl_impl", step_id: "sl_impl", cycle_key: "C1" })],
        total: 1,
      },
    });

    expect(view.execution.cycles[0]).toMatchObject({
      cycleKey: "C1",
      phase: "expand",
      pendingDecisionCount: 2,
      waitingForHuman: true,
      waitingReason: "decision_pending",
      waitingSince: "2026-12-15T01:00:00Z",
    });
    expect(view.execution.cycles[0].slices[0]).toMatchObject({
      sliceId: "sl_impl",
      pendingDecisionId: "dec-1",
      waitingForHuman: true,
      waitingReason: "decision_pending",
      waitingSince: "2026-12-15T01:00:00Z",
      cyclePhase: "expand",
    });
  });

  it("still builds an empty execution board when execution inputs are absent", () => {
    const view = buildWorkflowViewModel({ slices: [] }, { id: "W1" });
    expect(view.execution.phase).toBe("empty");
    expect(view.execution.cycles).toEqual([]);
  });
});

describe("canonical Slice lifecycle and readiness (#474)", () => {
  it("exposes derived ready/blocked reason and lifecycle fields", () => {
    const view = board([], [slice({
      slice_id: "S2",
      step_id: "S2",
      logical_step_id: null,
      cycle_id: null,
      cycle_key: null,
      loop_item_id: null,
      slice_kind: "flat",
      status: "pending",
      ready: false,
      blocked_reason: "dependency",
      blocked: {
        state: "blocked", reason: "dependency",
        object_id: "S1", detail: "dependency=S1:pending",
      },
      run_id: null,
    })]);
    const row = view.standalone[0];
    expect(row.sliceId).toBe("S2");
    expect(row.status).toBe("pending");
    expect(row.ready).toBe(false);
    expect(row.blockedReason).toBe("dependency");
    expect(row.blocked).toMatchObject({
      reason: "dependency", objectId: "S1",
    });
    expect(row.runId).toBeNull();
  });
});
