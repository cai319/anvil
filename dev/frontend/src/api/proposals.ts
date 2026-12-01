import { BASE, authFetch, json, req } from "./http";

export interface RuntimeProposal {
  id: string;
  component_type: string;
  component_key: string;
  runtime_id?: string | null;
  title: string;
  severity: string;
  status: string;
  origin?: string | null;
  origin_role?: string | null;
  summary: string;
  root_cause_hypothesis?: string | null;
  proposed_change_md?: string | null;
  verification_md?: string | null;
  risk_md?: string | null;
  evidence_count: number;
  markdown_path?: string | null;
  export_path?: string | null;
  decision_note?: string | null;
  decided_by?: string | null;
  decided_at?: string | null;
  applied_ref?: string | null;
  verified_at?: string | null;
  created_at: string;
  updated_at: string;
  evidence?: Record<string, unknown>;
}

export interface Proposal {
  id: string;
  role_slug: string;
  field: string;
  proposed: unknown;
  rationale: string | null;
  risk: string | null;
  status: "pending" | "approved" | "rejected";
  created_at: string;
  decided_at: string | null;
}

export const proposalsApi = {
  // proposals
  listProposals: (status?: string): Promise<Proposal[]> =>
    authFetch(`${BASE}/proposals${status ? `?status=${encodeURIComponent(status)}` : ""}`).then((r) => json(r)),
  approveProposal: (id: string): Promise<Proposal> =>
    req("POST", `/proposals/${id}/approve`, {}).then((r) => json(r)),
  rejectProposal: (id: string): Promise<Proposal> =>
    req("POST", `/proposals/${id}/reject`, {}).then((r) => json(r)),

  // runtime proposals
  listRuntimeProposals: (status?: string): Promise<{ items: RuntimeProposal[] }> => {
    const qs = status ? `?status=${encodeURIComponent(status)}` : "";
    return authFetch(`${BASE}/runtime-proposals${qs}`).then((r) => json(r));
  },
  getRuntimeProposal: (id: string): Promise<RuntimeProposal> =>
    authFetch(`${BASE}/runtime-proposals/${id}`).then((r) => json(r)),
  transitionRuntimeProposal: (id: string, status: string, note?: string): Promise<RuntimeProposal> =>
    req("POST", `/runtime-proposals/${id}/transition`, { status, note })
      .then((r) => json(r)),
  getRuntimeProposalMarkdown: (id: string): Promise<{ id: string; content: string }> =>
    authFetch(`${BASE}/runtime-proposals/${id}/markdown`).then((r) => json(r)),
  exportRuntimeProposal: (id: string): Promise<{ id: string; path: string }> =>
    req("POST", `/runtime-proposals/${id}/export`, {}).then((r) => json(r)),
};
