import { BASE, authFetch, json, req } from "./http";
import type { RevisionImpact } from "./errors";
import type { RoleSuggestionBlocker, RoleSuggestionOutcome } from "./roles";
import type { Run } from "./runs";

export interface BoardDraft {
  id: string;
  goal: string;
  status: "pending" | "approved" | "rejected";
  kind?: "tasks" | "workflow" | "workflow_revision" | "role_suggestion";
  role_suggestion_blockers?: RoleSuggestionBlocker[];
  created_by: string;
  source_task: string | null;
  tree: {
    base_workflow_id?: string;
    base_execution_no?: number;
    base_updated_at?: string;
    rationale?: string;
    intent?: Record<string, unknown>;
    impact?: RevisionImpact;
    leader?: string;
    tags?: string[];
    knowledge_repos?: (string | { repo: string; reason?: string })[];
    feedback_rules?: string[];
    verification?: { cell: string; method: string; verifier_role?: string }[];
    assessment?: string;
    missing_capabilities?: string[];
    apply_mode?: "create_bind" | "authorize";
    requested_assignees?: string[];
    suggested_roles?: {
      slug: string;
      display_name?: string;
      description?: string;
      runtime?: { id?: string };
      capabilities?: Record<string, number>;
      responsibilities?: string[];
    }[];
    steps?: {
      id?: string;
      title?: string;
      role?: string;
      kind?: string;
      depends_on?: string[];
      acceptance?: string[];
      gate?: boolean;
      reviewer?: string;
      contract?: string;
      // step-level loop（schema_version=2）：审批页展示每个 cycle 的交付物/验收。
      loop?: {
        kind?: string;
        cycles?: (string | {
          key?: string;
          id?: string;
          title?: string;
          delivers?: string[];
          acceptance?: string[];
          blocked_by?: string[];
          // refactor loop 的阶段：expand → migrate → contract。
          phase?: string;
        })[];
        concurrency?: string;
      } | null;
    }[];
    loop?: Record<string, unknown>;
    children?: {
      id?: string;
      title?: string;
      type?: string;
      role?: string;
      depends_on?: string[];
      acceptance?: string[];
      scope_paths?: string[];
      tags?: string[];
      knowledge_repos?: (string | { repo: string; reason?: string })[];
    }[];
  };
  created_at: string;
}

export const boardApi = {
  rejectDraftById: (id: string, feedback?: string): Promise<unknown> =>
    req("POST", "/board/drafts/reject", { draft_id: id, feedback }).then((r) => json(r)),
  approveDraft: (draftIds: string[], options: {
    restart_running?: boolean; restart_reason?: string; restart_note?: string;
  } = {}): Promise<{
    landed: string[]; replans?: unknown[]; warnings?: string[]; runs?: Run[];
    role_suggestions?: Record<string, RoleSuggestionOutcome>;
  }> =>
    req("POST", "/board/drafts/approve", { draft_ids: draftIds, ...options })
      .then((r) => json(r)),

  // board (目标拆解)
  decompose: (goal: string, template?: string): Promise<Record<string, unknown>> =>
    req("POST", "/board/decompose", { goal, template }).then((r) => json(r)),
  listBoardTemplates: (): Promise<{ name: string; steps: string[] }[]> =>
    authFetch(`${BASE}/board/templates`).then((r) => json(r)),
  listDrafts: (sourceTask?: string): Promise<BoardDraft[]> =>
    req("GET", `/board/drafts${sourceTask ? `?source_task=${sourceTask}` : ""}`).then((r) => json<BoardDraft[]>(r)),
  approveDrafts: (ids: string[], options: {
    restart_running?: boolean; restart_reason?: string; restart_note?: string;
  } = {}): Promise<Record<string, unknown>> =>
    req("POST", "/board/drafts/approve", { draft_ids: ids, ...options }).then((r) => json(r)),
  rejectDraft: (id: string): Promise<Record<string, unknown>> =>
    req("POST", "/board/drafts/reject", { draft_id: id }).then((r) => json(r)),
  getDraft: (id: string): Promise<BoardDraft> =>
    authFetch(`${BASE}/board/drafts/${id}`).then((r) => json<BoardDraft>(r)),
  getDraftParticipants: (id: string): Promise<{
    add: string[]; missing: string[]; invalid: string[];
    roles: string[]; participants: string[];
  }> => authFetch(`${BASE}/board/drafts/${id}/participants`).then((r) => json(r)),
  updateDraft: (id: string, body: Record<string, unknown>): Promise<BoardDraft> =>
    req("PATCH", `/board/drafts/${id}`, body).then((r) => json<BoardDraft>(r)),
};
