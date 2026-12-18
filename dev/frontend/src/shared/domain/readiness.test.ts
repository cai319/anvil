import { describe, expect, it } from "vitest";
import {
  READY,
  deriveReadiness,
  isBlockedReadiness,
  isReadyReadiness,
  type ReadinessFacts,
} from "./readiness";

const NOW = Date.parse("2026-01-01T12:00:00Z");

function pending(facts: ReadinessFacts = {}, now = NOW) {
  return deriveReadiness("pending", facts, now);
}

/**
 * #467 C4: ready/Blocked(reason) is derived by one pure function and never
 * persisted. These tests pin the reason order, ids, and retry clock.
 */
describe("deriveReadiness for pending slices", () => {
  it("is ready with no blocking facts", () => {
    expect(pending()).toEqual(READY);
    expect(isReadyReadiness(pending())).toBe(true);
    expect(isBlockedReadiness(pending())).toBe(false);
  });

  it("reports failed_dependency with the blocking dependency id", () => {
    const result = pending({
      dependencies: [
        { id: "dep-ok", status: "approved" },
        { id: "dep-bad", status: "failed" },
      ],
    });
    expect(result).toMatchObject({
      state: "blocked",
      reason: "failed_dependency",
      blockingId: "dep-bad",
    });
    expect(isBlockedReadiness(result)).toBe(true);
  });

  it("treats rejected dependency as failed_dependency and pending one as dependency", () => {
    expect(pending({ dependencies: [{ id: "d", status: "rejected" }] }))
      .toMatchObject({ state: "blocked", reason: "failed_dependency", blockingId: "d" });
    expect(pending({ dependencies: [{ id: "d", status: "pending" }] }))
      .toMatchObject({ state: "blocked", reason: "dependency", blockingId: "d" });
    expect(pending({ dependencies: [{ id: "d", status: "skipped" }] }))
      .toEqual(READY);
  });

  it("reports lane_barrier for an earlier slice in the same lane", () => {
    expect(pending({ laneBarrier: { sliceId: "sl_prev", status: "failed" } }))
      .toMatchObject({ state: "blocked", reason: "lane_barrier", blockingId: "sl_prev" });
    expect(pending({ laneBarrier: { sliceId: "sl_prev", status: "running" } }))
      .toMatchObject({ state: "blocked", reason: "lane_barrier", blockingId: "sl_prev" });
    expect(pending({ laneBarrier: { sliceId: "sl_prev", status: "approved" } }))
      .toEqual(READY);
  });

  it("reports cycle_gate when a blocked_by cycle is unsatisfied", () => {
    expect(pending({ cycleGate: { cycleKey: "c1", satisfied: false } }))
      .toMatchObject({ state: "blocked", reason: "cycle_gate", blockingId: "c1" });
    expect(pending({ cycleGate: { cycleKey: "c1", satisfied: true } }))
      .toEqual(READY);
  });

  it("reports retry_backoff until the retry clock arrives", () => {
    const future = new Date(NOW + 30_000).toISOString();
    const past = new Date(NOW - 1_000).toISOString();
    expect(pending({ nextRetryAt: future }))
      .toMatchObject({ state: "blocked", reason: "retry_backoff" });
    expect(pending({ nextRetryAt: future }, NOW + 30_000)).toEqual(READY);
    expect(pending({ nextRetryAt: past })).toEqual(READY);
    expect(pending({ nextRetryAt: "not-a-date" })).toEqual(READY);
  });

  it("reports human/role/runtime/budget blocks", () => {
    expect(pending({ awaitingHuman: true }))
      .toMatchObject({ state: "blocked", reason: "awaiting_human" });
    expect(pending({ roleBusy: true }))
      .toMatchObject({ state: "blocked", reason: "role_busy" });
    expect(pending({ runtimeBusy: true }))
      .toMatchObject({ state: "blocked", reason: "runtime_busy" });
    expect(pending({ budgetExhausted: true }))
      .toMatchObject({ state: "blocked", reason: "budget" });
  });

  it("applies a deterministic priority when several facts block", () => {
    const all: ReadinessFacts = {
      dependencies: [{ id: "d1", status: "failed" }],
      laneBarrier: { sliceId: "lane", status: "failed" },
      cycleGate: { cycleKey: "c1", satisfied: false },
      nextRetryAt: new Date(NOW + 10_000).toISOString(),
      awaitingHuman: true,
      roleBusy: true,
      runtimeBusy: true,
      budgetExhausted: true,
    };
    expect(pending(all)).toMatchObject({ reason: "failed_dependency" });
    expect(pending({ ...all, dependencies: [{ id: "d1", status: "pending" }] }))
      .toMatchObject({ reason: "dependency" });
    expect(pending({ ...all, dependencies: [] }))
      .toMatchObject({ reason: "lane_barrier" });
    expect(pending({ ...all, dependencies: [], laneBarrier: null }))
      .toMatchObject({ reason: "cycle_gate" });
    expect(pending({ ...all, dependencies: [], laneBarrier: null, cycleGate: null }))
      .toMatchObject({ reason: "retry_backoff" });
    expect(pending({
      ...all, dependencies: [], laneBarrier: null, cycleGate: null,
      nextRetryAt: null,
    })).toMatchObject({ reason: "awaiting_human" });
    expect(pending({ roleBusy: true, runtimeBusy: true, budgetExhausted: true }))
      .toMatchObject({ reason: "role_busy" });
    expect(pending({ runtimeBusy: true, budgetExhausted: true }))
      .toMatchObject({ reason: "runtime_busy" });
    expect(pending({ budgetExhausted: true })).toMatchObject({ reason: "budget" });
  });

  it("is inactive for non-pending persisted slice statuses", () => {
    for (const status of ["running", "submitted", "approved", "skipped", "failed", "rejected"]) {
      const result = deriveReadiness(status, { roleBusy: true }, NOW);
      expect(result).toMatchObject({ state: "inactive", reason: null, status });
    }
  });
});
