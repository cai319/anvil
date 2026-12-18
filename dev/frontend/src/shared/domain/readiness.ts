/**
 * Derived slice readiness (#467 C4 / C5 / #488).
 *
 * Persisted slices only store a minimal lifecycle status. Whether a pending
 * slice is dispatchable is always derived by this single pure function into
 * `Ready` or `Blocked(reason)`; the result is never written to the database.
 * The vocabulary and reason order match the backend readiness contract.
 */
import type { BlockedReason } from "./vocabulary";
import { isDoneSliceStatus, isFailedSliceStatus } from "./transitions";

export interface ReadinessDependency {
  id?: string | null;
  status?: string | null;
}

export interface LaneBarrierFact {
  sliceId?: string | null;
  status?: string | null;
}

export interface CycleGateFact {
  cycleKey?: string | null;
  satisfied?: boolean | null;
}

export interface ReadinessFacts {
  dependencies?: readonly ReadinessDependency[];
  /** Earlier slice in the same Loop×LogicalStep lane (cross-Cycle sequence). */
  laneBarrier?: LaneBarrierFact | null;
  /** Cycle-level blocked_by gate (cross-Cycle dependency). */
  cycleGate?: CycleGateFact | null;
  /** Persisted retry backoff deadline (ISO string). */
  nextRetryAt?: string | null;
  awaitingHuman?: boolean;
  roleBusy?: boolean;
  runtimeBusy?: boolean;
  budgetExhausted?: boolean;
}

export interface Ready {
  state: "ready";
  reason: null;
  blockingId: null;
  detail: null;
}

export interface Blocked {
  state: "blocked";
  reason: BlockedReason;
  blockingId: string | null;
  detail: string;
}

/** Non-pending slices are already active/terminal, not schedulable. */
export interface Inactive {
  state: "inactive";
  reason: null;
  status: string;
  blockingId: null;
  detail: null;
}

export type SliceReadiness = Ready | Blocked | Inactive;

export const READY: Ready = {
  state: "ready",
  reason: null,
  blockingId: null,
  detail: null,
};

function blocked(
  reason: BlockedReason,
  detail: string,
  blockingId: string | null = null,
): Blocked {
  return { state: "blocked", reason, blockingId, detail };
}

function retryDeadline(nextRetryAt: string | null | undefined): number | null {
  if (!nextRetryAt) return null;
  const parsed = Date.parse(nextRetryAt);
  return Number.isNaN(parsed) ? null : parsed;
}

/**
 * Derive readiness for one slice. `status` is the persisted `workflow_slices`
 * status; only `pending` can be ready/blocked.
 */
export function deriveReadiness(
  status: string,
  facts: ReadinessFacts = {},
  nowMs: number = Date.now(),
): SliceReadiness {
  if (status !== "pending") {
    return {
      state: "inactive",
      reason: null,
      status,
      blockingId: null,
      detail: null,
    };
  }

  const dependencies = facts.dependencies ?? [];
  const failedDep = dependencies.find((dep) => isFailedSliceStatus(dep.status));
  if (failedDep) {
    const id = failedDep.id ?? null;
    return blocked(
      "failed_dependency",
      id ? `依赖 ${id} 失败` : "上游依赖失败",
      id,
    );
  }
  const unmetDep = dependencies.find((dep) => !isDoneSliceStatus(dep.status));
  if (unmetDep) {
    const id = unmetDep.id ?? null;
    return blocked(
      "dependency",
      id ? `等待依赖 ${id}` : "等待上游依赖",
      id,
    );
  }

  const lane = facts.laneBarrier;
  if (lane && !isDoneSliceStatus(lane.status)) {
    const id = lane.sliceId ?? null;
    return blocked(
      "lane_barrier",
      id ? `同轨道前序 Slice ${id} 尚未完成（${lane.status ?? "pending"}）` : "同轨道前序 Slice 尚未完成",
      id,
    );
  }

  const gate = facts.cycleGate;
  if (gate && gate.satisfied === false) {
    const key = gate.cycleKey ?? null;
    return blocked(
      "cycle_gate",
      key ? `迭代 ${key} 门禁未满足` : "迭代门禁未满足",
      key,
    );
  }

  const retryAt = retryDeadline(facts.nextRetryAt);
  if (retryAt !== null && retryAt > nowMs) {
    return blocked(
      "retry_backoff",
      `退避至 ${new Date(retryAt).toISOString()}`,
    );
  }

  if (facts.awaitingHuman) {
    return blocked("awaiting_human", "等待人工处理");
  }
  if (facts.roleBusy) {
    return blocked("role_busy", "角色正忙（容量已满）");
  }
  if (facts.runtimeBusy) {
    return blocked("runtime_busy", "运行时正忙（容量已满）");
  }
  if (facts.budgetExhausted) {
    return blocked("budget", "预算已耗尽");
  }
  return READY;
}

export function isReadyReadiness(result: SliceReadiness): result is Ready {
  return result.state === "ready";
}

export function isBlockedReadiness(result: SliceReadiness): result is Blocked {
  return result.state === "blocked";
}
