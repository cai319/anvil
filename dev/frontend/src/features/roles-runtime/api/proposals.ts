import { BASE, authFetch, json, req } from "../../../shared/api/http";
import type { Schemas } from "../../../shared/api/http";

/** 提案读模型由 OpenAPI 响应模型生成（ticket #172）。 */
export type RuntimeProposal = Schemas["RuntimeProposalOut"];

export type Proposal = Schemas["ProposalOut"];

export const proposalsApi = {
  // proposals
  listProposals: (status?: string): Promise<Proposal[]> =>
    authFetch(`${BASE}/proposals${status ? `?status=${encodeURIComponent(status)}` : ""}`).then((r) => json(r)),
  approveProposal: (id: string): Promise<Proposal> =>
    req("POST", `/proposals/${id}/approve`, {}).then((r) => json(r)),
  rejectProposal: (id: string): Promise<Proposal> =>
    req("POST", `/proposals/${id}/reject`, {}).then((r) => json(r)),

  // runtime proposals
  listRuntimeProposals: (status?: string): Promise<Schemas["RuntimeProposalsOut"]> => {
    const qs = status ? `?status=${encodeURIComponent(status)}` : "";
    return authFetch(`${BASE}/runtime-proposals${qs}`).then((r) => json(r));
  },
  getRuntimeProposal: (id: string): Promise<RuntimeProposal> =>
    authFetch(`${BASE}/runtime-proposals/${id}`).then((r) => json(r)),
  transitionRuntimeProposal: (id: string, status: string, note?: string): Promise<RuntimeProposal> =>
    req("POST", `/runtime-proposals/${id}/transition`, { status, note })
      .then((r) => json(r)),
  getRuntimeProposalMarkdown: (id: string): Promise<Schemas["RuntimeProposalMarkdownOut"]> =>
    authFetch(`${BASE}/runtime-proposals/${id}/markdown`).then((r) => json(r)),
  exportRuntimeProposal: (id: string): Promise<Schemas["RuntimeProposalExportOut"]> =>
    req("POST", `/runtime-proposals/${id}/export`, {}).then((r) => json(r)),
};
