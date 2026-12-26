import { BASE, authFetch, json, req } from "../../../shared/api/http";
import type { Schemas } from "../../../shared/api/http";
import type { RevisionImpact } from "../../../shared/api/errors";
import type { RoleSuggestionBlocker, RoleSuggestionOutcome } from "../../roles-runtime/api/roles";
import type { ReviewMode } from "./qualityReviews";
import type { Run } from "../../roles-runtime/api/runs";
import type { EvidenceCoverageMatrix } from "../../../shared/domain/evidenceCoverage";

/** 草案 loop 的 cycle 规格（legacy 预置或运行时读模型）。 */
export interface BoardDraftCycleSpec {
  key?: string;
  id?: string;
  title?: string;
  delivers?: string[];
  acceptance?: string[];
  entry?: string[];
  blocked_by?: string[];
  // refactor loop 的阶段：expand → migrate → contract。
  phase?: string;
}

/** 草案 loop.body 的一个 Logical Step；concrete 草案通常只有 role。 */
export interface BoardDraftLogicalStep {
  id?: string;
  logical_step_id?: string;
  step_id?: string;
  title?: string;
  kind?: string;
  role?: string;
  role_slug?: string;
  meeple_slot?: string;
  verifier_meeple?: string;
  reviewer_meeple?: string;
  instructions?: string;
  depends_on?: string[];
  entry?: string[];
  acceptance?: string[];
  gate?: boolean;
  reviewer?: string;
  subagent_hint?: boolean;
  evidence_contract?: Record<string, unknown>;
  verification_contract?: Record<string, unknown>;
}

export interface BoardDraftMeepleSlot {
  meeple_key: string;
  label?: string;
  description?: string;
}

/** Step-level loop 的迭代来源：from_step 或 artifact，运行时 Split Plan 产出。 */
export interface BoardDraftLoopCycles {
  from_step?: string;
  artifact?: string;
}

export interface DraftReviewItem {
  title: string;
  scope: string;
  mode: ReviewMode;
  owner_role: string;
  peer_roles?: string[];
  trigger?: "approval" | "completion";
  recommendation?: string;
}

interface DraftApprovalOptions {
  restart_running?: boolean;
  restart_reason?: string;
  restart_note?: string;
  expected_draft_revision?: string;
  quality_review_plan?: DraftReviewItem[];
}

export interface BoardDraft {
  draft_revision?: string;
  id: string;
  goal: string;
  status: "pending" | "approved" | "rejected";
  kind?: "tasks" | "workflow" | "workflow_revision" | "role_suggestion";
  role_suggestion_blockers?: RoleSuggestionBlocker[];
  created_by: string;
  source_task: string | null;
  template_mode?: boolean;
  meeple_role_binding?: Record<string, string>;
  meeple_slots?: BoardDraftMeepleSlot[];
  evidence_coverage_matrix?: EvidenceCoverageMatrix | null;
  tree: {
    quality_review_plan?: DraftReviewItem[];
    quality_review_refs?: { id: string; version: number }[];
    base_workflow_id?: string;
    base_execution_no?: number;
    base_updated_at?: string;
    rationale?: string;
    intent?: Record<string, unknown>;
    impact?: RevisionImpact;
    leader?: string;
    schema_version?: number;
    meeple_slots?: BoardDraftMeepleSlot[];
    meeple_role_binding?: Record<string, string>;
    tags?: string[];
    knowledge_repos?: (string | { repo: string; reason?: string })[];
    feedback_rules?: string[];
    verification?: { cell: string; method: string; verifier_role?: string; verifier_meeple?: string }[];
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
      step_id?: string;
      title?: string;
      role?: string;
      role_slug?: string;
      meeple_slot?: string;
      verifier_meeple?: string;
      reviewer_meeple?: string;
      kind?: string;
      depends_on?: string[];
      entry?: string[];
      acceptance?: string[];
      instructions?: string;
      gate?: boolean;
      reviewer?: string;
      contract?: string;
      subagent_hint?: boolean;
      evidence_contract?: Record<string, unknown>;
      verification_contract?: Record<string, unknown>;
      max_rework?: number;
      split_plan_producer_step_id?: string;
      // step-level loop（schema_version=2）：审批页展示每个 cycle 的交付物/验收，
      // 以及该任务自定义的 loop.body Logical Step 序列。
      loop?: {
        kind?: string;
        loop_kind?: string;
        loop_key?: string;
        cycles?: (string | BoardDraftCycleSpec)[] | BoardDraftLoopCycles;
        concurrency?: string;
        body?: BoardDraftLogicalStep[];
        roles?: Record<string, string>;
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
  approveDraft: (draftIds: string[], options: DraftApprovalOptions = {}): Promise<{
    landed: string[]; replans?: unknown[]; warnings?: string[]; runs?: Run[];
    role_suggestions?: Record<string, RoleSuggestionOutcome>;
  }> =>
    req("POST", "/board/drafts/approve", { draft_ids: draftIds, ...options })
      .then((r) => json(r)),

  listBoardTemplates: (): Promise<Schemas["BoardTemplateOut"][]> =>
    authFetch(`${BASE}/board/templates`).then((r) => json(r)),
  listDrafts: (sourceTask?: string, opts?: { signal?: AbortSignal }): Promise<BoardDraft[]> =>
    authFetch(`${BASE}/board/drafts${sourceTask ? `?source_task=${sourceTask}` : ""}`, {
      signal: opts?.signal,
    }).then((r) => json<BoardDraft[]>(r)),
  approveDrafts: (ids: string[], options: DraftApprovalOptions = {}): Promise<Record<string, unknown>> =>
    req("POST", "/board/drafts/approve", { draft_ids: ids, ...options }).then((r) => json(r)),
  rejectDraft: (id: string): Promise<Record<string, unknown>> =>
    req("POST", "/board/drafts/reject", { draft_id: id }).then((r) => json(r)),
  getDraft: (id: string): Promise<BoardDraft> =>
    authFetch(`${BASE}/board/drafts/${id}`).then((r) => json<BoardDraft>(r)),
  getDraftParticipants: (
    id: string, opts?: { signal?: AbortSignal },
  ): Promise<Schemas["BoardParticipantsOut"]> =>
    authFetch(`${BASE}/board/drafts/${id}/participants`, { signal: opts?.signal })
      .then((r) => json(r)),
  updateDraft: (id: string, body: Record<string, unknown>): Promise<BoardDraft> =>
    req("PATCH", `/board/drafts/${id}`, body).then((r) => json<BoardDraft>(r)),
};
