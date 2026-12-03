import { BASE, authFetch, json, req } from "./http";
import type { RevisionImpact } from "./errors";
import type { DecisionAuthority, PacketRecommendation } from "./workflows";
import type { Lesson } from "./lessons";
import type { RoleSuggestionBlocker } from "./roles";

export interface InboxDraftMeta {
  /** mention：对应 activities.id（时间线 key = activity-<id>） */
  activity_id?: string;
  // 待创建委派请求（#37）
  request_id?: string;
  status?: string;
  parent_step_id?: string;
  step_title?: string | null;
  assignee?: string | null;
  artifact_step_id?: string | null;
  blocking_step_id?: string | null;
  lineage?: string | null;
  reason?: string | null;
  requested_by?: string | null;
  due_at?: string | null;
  // PoC 审批
  job_id?: string;
  finding_id?: string | null;
  profile?: string;
  network?: string;
  created_by?: string;
  draft_kind?: "tasks" | "workflow" | "workflow_revision" | "role_suggestion";
  workflow_revision?: {
    draft_id: string;
    base_workflow_id?: string;
    impact?: RevisionImpact;
  };
  assessment?: string;
  missing_capabilities?: string[];
  suggested_roles?: {
    slug: string; display_name?: string; description?: string;
    exists?: boolean; bound?: boolean;
  }[];
  apply_mode?: "create_bind" | "authorize";
  requested_assignees?: string[];
  already_bound?: string[];
  covered_by_running_workflow?: boolean | null;
  role_suggestion_blockers?: RoleSuggestionBlocker[];
  step_count?: number;
  tags?: string[];
  knowledge_repos?: { repo: string; reason?: string | null }[];
  binding_locked?: boolean;
  running_workflow?: boolean;
  running_workflow_id?: string | null;
  running_execution_no?: number | null;
  // gate / decision review metadata
  workflow_id?: string;
  step_id?: string;
  packet_id?: string | null;
  authority?: DecisionAuthority;
  question?: string;
  evidence_count?: number;
  waiting_seconds?: number;
  deadline_at?: string | null;
  recommendation?: PacketRecommendation;
  // slice-level decision metadata
  decision_id?: string;
  slice_id?: string;
  cycle_key?: string | null;
  loop_id?: string | null;
  group?: string;
  question_count?: number;
  task_title?: string;
  // finding board metadata
  finding_pending?: number;
  finding_confirmed?: number;
  finding_false_positive?: number;
  finding_summary?: string;
  reviewers?: string[];
  // lesson metadata
  lesson_id?: string;
  tldr?: string;
  repo?: string;
  source_role?: string | null;
  source_task?: string | null;
  lesson?: Lesson;
}

export interface InboxItem {
  id: string;
  kind: "review" | "delegation" | "delegation_request" | "mention" | "draft" | "lesson" | "proposal" | "gate" | "decision" | "action" | "finding" | "rsi_candidate" | "runtime_proposal" | "poc_job" | "slice_decision";
  title: string;
  detail: string;
  task_id: string | null;
  created_at: string;
  meta?: InboxDraftMeta;
}

export const inboxApi = {
  approveActionCard: (id: string): Promise<unknown> =>
    req("POST", `/action-cards/${id}/approve`, {}).then((r) => json(r)),
  rejectActionCard: (id: string): Promise<unknown> =>
    req("POST", `/action-cards/${id}/reject`, {}).then((r) => json(r)),
  getInbox: (): Promise<{ count: number; items: InboxItem[] }> =>
    authFetch(`${BASE}/inbox`).then((r) => json<{ count: number; items: InboxItem[] }>(r)),
};
