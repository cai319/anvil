import { BASE, authFetch, json, req } from "./http";
import type { Schemas } from "./http";

export const governanceApi = {
  // governance
  getReconcile: (): Promise<Schemas["ReconcileReportOut"]> =>
    authFetch(`${BASE}/system/reconcile`).then((r) => json(r)),
  repairReconcile: (action: string): Promise<Schemas["ReconcileRepairOut"]> =>
    req("POST", "/system/reconcile/repair", { action }).then((r) => json(r)),
  getFreeze: (): Promise<{ frozen: boolean }> => authFetch(`${BASE}/control/freeze`).then((r) => json(r)),
  freezeAll: (): Promise<{ frozen: boolean }> => req("POST", "/control/freeze-all").then((r) => json(r)),
  resumeAll: (): Promise<{ frozen: boolean }> => req("POST", "/control/resume-all").then((r) => json(r)),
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
};
