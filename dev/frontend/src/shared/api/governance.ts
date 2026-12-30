import { BASE, authFetch, json, req } from "./http";
import type { Schemas } from "./http";
import { isRecord, numberOr, text } from "../domain/valueUtils";

export type SystemMetrics = Schemas["SystemMetricsOut"];

export const governanceApi = {
  // governance
  getReconcile: (): Promise<Schemas["ReconcileReportOut"]> =>
    authFetch(`${BASE}/system/reconcile`).then((r) => json(r)),
  /** Human-only process/DB performance snapshot (#446). */
  getSystemMetrics: (): Promise<SystemMetrics> =>
    authFetch(`${BASE}/system/metrics`).then((r) => json(r)),
  repairReconcile: (action: string): Promise<Schemas["ReconcileRepairOut"]> =>
    req("POST", "/system/reconcile/repair", { action }).then((r) => json(r)),
  getFreeze: (): Promise<{ frozen: boolean }> => authFetch(`${BASE}/control/freeze`).then((r) => json(r)),
  freezeAll: (): Promise<{ frozen: boolean }> => req("POST", "/control/freeze-all").then((r) => json(r)),
  resumeAll: (): Promise<{ frozen: boolean }> => req("POST", "/control/resume-all").then((r) => json(r)),
  /** P3: resume a runtime quota circuit, optionally retrying the failed step. */
  resumeRuntimeCircuit: (
    runtimeId: string,
    body?: { reason?: string; retry?: { workflow_id: string; step_id: string } },
  ): Promise<Record<string, unknown>> =>
    req("POST", `/control/runtime-circuits/${encodeURIComponent(runtimeId)}/resume`,
      body ?? {}).then((r) => json(r)),
  getTokens: (): Promise<{
    input_tokens: number; output_tokens: number; total_tokens: number;
    today_total_tokens: number;
    reset_at?: string | null;
    by_role: { role: string; input_tokens: number; output_tokens: number; total_tokens: number }[];
    by_day: { day: string; input_tokens: number; output_tokens: number; total_tokens: number }[];
  }> => authFetch(`${BASE}/tokens`).then((r) => json(r)),
  resetTokens: (): Promise<{ reset_at: string; previous_reset_at: string | null }> =>
    req("POST", "/tokens/reset").then((r) => json(r)),
  getBudget: (): Promise<{
    role: string | null;
    input_tokens: number; output_tokens: number; total_tokens: number;
    today_total_tokens: number;
    max_parallel_system?: number;
    max_parallel_runtime?: number;
    communication_reserve?: number;
    daily_token_budget?: number | null;
  }> => authFetch(`${BASE}/budget`).then((r) => json(r)),
  listAudit: (opts?: { limit?: number; role?: string; action?: string }): Promise<unknown[]> => {
    const q = new URLSearchParams();
    if (opts?.limit) q.set("limit", String(opts.limit));
    if (opts?.role) q.set("role", opts.role);
    if (opts?.action) q.set("action", opts.action);
    const qs = q.toString();
    return authFetch(`${BASE}/audit${qs ? `?${qs}` : ""}`).then((r) => json(r));
  },
  listTaskAudit: (taskId: string): Promise<unknown[]> =>
    authFetch(`${BASE}/audit?task_id=${taskId}`).then((r) => json(r)),
  updateBudget: (body: Record<string, unknown>): Promise<Record<string, unknown>> =>
    req("PUT", "/budget", body).then((r) => json(r)),
  getHitlMetrics: (opts?: {
    now?: string; since?: string; until?: string; task_id?: string;
  }): Promise<Schemas["HitlMetricsOut"]> => {
    const q = new URLSearchParams();
    if (opts?.now) q.set("now", opts.now);
    if (opts?.since) q.set("since", opts.since);
    if (opts?.until) q.set("until", opts.until);
    if (opts?.task_id) q.set("task_id", opts.task_id);
    const qs = q.toString();
    return authFetch(`${BASE}/hitl/metrics${qs ? `?${qs}` : ""}`).then((r) => json(r));
  },
};

export interface HitlSnapshot {
  open: {
    total: number;
    blocking: number;
    by_kind: Record<string, number>;
  };
  duplicate: { rate: number; extra_open: number };
  transfer: { rate: number; l3_ops: number; human_actions: number };
  autonomy: { rate: number; resolved: number; autonomous: number };
  orphan: { rate: number; open: number };
  noise: { rate: number; l4_open_notices: number; l4_in_main: number };
  sla: {
    rate: number;
    due: number;
    overdue: number;
    overdue_by_kind: Record<string, number>;
  };
}

export interface NoiseProducer {
  producer: string;
  count: number;
  open: number;
  resolved: number;
}

export interface HitlOps {
  id: string;
  object_type: string;
  object_id: string;
  action: string;
  title?: string;
  task_id?: string | null;
  created_at?: string | null;
}

export interface HitlMetrics {
  metrics: HitlSnapshot;
  noise: { total: number; by_producer: NoiseProducer[] };
  l3_ops: HitlOps[];
}

function recordOf(value: unknown): Record<string, unknown> {
  return isRecord(value) ? value : {};
}

function recordList(value: unknown): Record<string, unknown>[] {
  return Array.isArray(value) ? value.filter(isRecord) : [];
}

function countMap(value: unknown): Record<string, number> {
  const out: Record<string, number> = {};
  for (const [key, raw] of Object.entries(recordOf(value))) {
    out[key] = numberOr(raw, 0);
  }
  return out;
}

/**
 * Narrow the generated `HitlMetricsOut` open payload into the structured
 * dashboard model. Missing/malformed fields fall back to zeros so a partial
 * response never throws or renders blank.
 */
export function parseHitlMetrics(raw: Schemas["HitlMetricsOut"]): HitlMetrics {
  const metrics = recordOf(raw.metrics);
  const open = recordOf(metrics.open);
  const duplicate = recordOf(metrics.duplicate);
  const transfer = recordOf(metrics.transfer);
  const autonomy = recordOf(metrics.autonomy);
  const orphan = recordOf(metrics.orphan);
  const noiseSnapshot = recordOf(metrics.noise);
  const sla = recordOf(metrics.sla);
  const noise = recordOf(raw.noise);
  const producers = recordList(noise.by_producer).map((item) => ({
    producer: text(item.producer) || "unknown",
    count: numberOr(item.count, 0),
    open: numberOr(item.open, 0),
    resolved: numberOr(item.resolved, 0),
  }));
  const l3Ops = recordList(raw.l3_ops).map((item) => ({
    id: text(item.id),
    object_type: text(item.object_type),
    object_id: text(item.object_id),
    action: text(item.action),
    title: text(item.title) || undefined,
    task_id: typeof item.task_id === "string" ? item.task_id : null,
    created_at: typeof item.created_at === "string" ? item.created_at : null,
  }));
  return {
    metrics: {
      open: {
        total: numberOr(open.total, 0),
        blocking: numberOr(open.blocking, 0),
        by_kind: countMap(open.by_kind),
      },
      duplicate: {
        rate: numberOr(duplicate.rate, 0),
        extra_open: numberOr(duplicate.extra_open, 0),
      },
      transfer: {
        rate: numberOr(transfer.rate, 0),
        l3_ops: numberOr(transfer.l3_ops, 0),
        human_actions: numberOr(transfer.human_actions, 0),
      },
      autonomy: {
        rate: numberOr(autonomy.rate, 0),
        resolved: numberOr(autonomy.resolved, 0),
        autonomous: numberOr(autonomy.autonomous, 0),
      },
      orphan: {
        rate: numberOr(orphan.rate, 0),
        open: numberOr(orphan.open, 0),
      },
      noise: {
        rate: numberOr(noiseSnapshot.rate, 0),
        l4_open_notices: numberOr(noiseSnapshot.l4_open_notices, 0),
        l4_in_main: numberOr(noiseSnapshot.l4_in_main, 0),
      },
      sla: {
        rate: numberOr(sla.rate, 0),
        due: numberOr(sla.due, 0),
        overdue: numberOr(sla.overdue, 0),
        overdue_by_kind: countMap(sla.overdue_by_kind),
      },
    },
    noise: {
      total: numberOr(noise.total, 0),
      by_producer: producers,
    },
    l3_ops: l3Ops,
  };
}
