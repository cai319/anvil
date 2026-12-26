import { json, req } from "../../../shared/api/http";
import { callOperation } from "../../../shared/api/generatedClient";
import type { InboxKind } from "../../../generated/statusVocabulary";
import type { RevisionImpact } from "../../../shared/api/errors";
import type { DecisionAuthority, PacketRecommendation } from "../../workflow/api/workflows";
import type { Lesson } from "../../knowledge/api/lessons";
import type { RoleSuggestionBlocker } from "../../roles-runtime/api/roles";

type RecoverBody = import("../../../shared/api/generatedClient").OperationBodyOf<
  "recover_human_todo_api_v1_human_todos__todo_id__recover_post"
>;
export type RecoveryOption = RecoverBody["option"];

export interface InboxDraftMeta {
  review_id?: string;
  can_dismiss?: boolean;
  recovery_options?: RecoveryOption[];
  todo_updated_at?: string;
  todo_id?: string;
  /** mention：对应 activities.id（时间线 key = activity-<id>） */
  activity_id?: string;
  sender?: string;
  message?: string;
  event?: string | null;
  /** v1.82：这条 @human 是否需要人类回复；false = 仅通知。 */
  reply_required?: boolean;
  /** v1.82：问题块格式无效时的诊断；仍可按文字回复。 */
  invalid_question?: string;
  /** v1.82 legacy：仅通知条目标记；v1.87.7 起 /inbox 不再返回 L4 通知。 */
  notification?: boolean;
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
  quality_review_plan?: { mode: "delegated" | "specialist" | "independent" }[];
  draft_kind?: "tasks" | "workflow" | "workflow_revision" | "role_suggestion";
  workflow_revision?: {
    draft_id: string;
    base_workflow_id?: string;
    impact?: RevisionImpact;
  };
  assessment?: string;
  missing_capabilities?: string[];
  tier?: string | number;
  component_type?: string;
  component_key?: string;
  severity?: string;
  origin?: string;
  origin_role?: string | null;
  runtime_id?: string | null;
  summary?: string;
  proposed_change_md?: string;
  related_task_id?: string | null;
  related_task_title?: string | null;
  related_task_deleted?: boolean;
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
  template_mode?: boolean;
  meeple_slots?: { meeple_key: string; label?: string; description?: string }[];
  meeple_role_binding?: Record<string, string>;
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
  loop_item_id?: string | null;
  group?: string;
  question_count?: number;
  task_title?: string;
  // review / proposal 的结构化触发者信息
  roles?: string[];
  role_slug?: string;
  field?: string;
  rationale?: string | null;
  // finding board metadata (final-review summary card; v1.87.7)
  pending?: number;
  pending_gating?: number;
  gating_pending?: number;
  confirmed?: number;
  false_positive?: number;
  total?: number;
  finding_pending?: number;
  finding_confirmed?: number;
  finding_false_positive?: number;
  finding_total?: number;
  finding_summary?: string;
  final_summary?: string;
  reviewers?: string[];
  has_reviewers?: boolean;
  human_can_complete?: boolean;
  empty?: boolean;
  auto_passed?: boolean;
  legacy?: boolean;
  // lesson metadata
  lesson_id?: string;
  tldr?: string;
  repo?: string;
  source_role?: string | null;
  source_task?: string | null;
  source_task_title?: string | null;
  lesson?: Lesson;
  // lesson consolidation exception metadata
  cluster?: {
    cluster_id: string;
    submission_id?: string;
    submission_title?: string;
    repo?: string;
    reason?: string;
    score?: number;
    candidate_ids?: string[];
    supersede_ids?: string[];
    merged_fields?: Record<string, unknown>;
  };
  // blocker escalation (#307)
  failure_class?: string | null;
  blocker_fingerprint?: string;
  contributors?: { sender?: string | null; at?: string | null; reason?: string | null }[];
  /** P3: runtime quota incident carried by a provider-limit blocker card. */
  runtime_quota_incident?: {
    runtime_id?: string;
    failure_class?: string | null;
    run_id?: string | null;
    workflow_id?: string | null;
    step_id?: string | null;
    task_id?: string | null;
  };
  /** #508/#509: automatic remediation progress/status carried by a blocker card. */
  auto_remediation?: AutoRemediationMeta;
  /** #509: runtime/quota recovery availability (needs circuit/incident). */
  runtime_recovery?: RuntimeRecoveryMeta;
  /** #509: true when the card has no manual actions to advance it. */
  read_only?: boolean;
}

export interface AutoRemediationMeta {
  read_only?: boolean;
  status?: string;
  in_progress?: boolean;
  scheduled?: boolean;
  round?: number;
  strategy?: string | null;
  strategy_level?: number | null;
  next_at?: string | null;
  target_slice_ids?: string[];
  target_slice?: string | null;
  remediation_id?: string | null;
  kind?: "evidence" | "context" | "mixed" | string;
  label?: string | null;
  enabled?: boolean;
  disabled?: boolean;
}

export interface RuntimeRecoveryMeta {
  available?: boolean;
  runtime_id?: string | null;
  workflow_id?: string | null;
  step_id?: string | null;
  failure_class?: string | null;
  circuit_active?: boolean;
}

export interface InboxItem {
  id: string;
  kind: InboxKind;
  title: string;
  detail: string;
  task_id: string | null;
  /** 阻塞升级的贡献者与证据（#307）；仅 blocker 卡片使用。 */
  evidence_refs?: Record<string, unknown>[];
  history?: Record<string, unknown>[];
  /** 聚合端点补出的任务名；无关联任务或任务已删除时为 null。 */
  task_title?: string | null;
  /** 触发者展示名（角色 slug / 系统伪发送者）。 */
  actor?: string | null;
  actor_kind?: "human" | "agent" | "system" | null;
  created_at: string;
  meta?: InboxDraftMeta;
}

export const inboxApi = {
  approveActionCard: (id: string): Promise<unknown> =>
    req("POST", `/action-cards/${id}/approve`, {}).then((r) => json(r)),
  rejectActionCard: (id: string): Promise<unknown> =>
    req("POST", `/action-cards/${id}/reject`, {}).then((r) => json(r)),
  getInbox: async (opts?: { signal?: AbortSignal }): Promise<{
    count: number; notice_count: number; items: InboxItem[];
  }> => {
    const inbox = await callOperation("get_inbox_api_v1_inbox_get", {
      signal: opts?.signal,
    });
    return {
      count: inbox.count,
      notice_count: inbox.notice_count,
      items: (inbox.items ?? []) as InboxItem[],
    };
  },
  ackInboxItem: (itemId: string): Promise<unknown> =>
    req("POST", "/inbox/ack", { item_id: itemId }).then((r) => json(r)),
  recoverHumanTodo: (todoId: string, body: RecoverBody) =>
    callOperation("recover_human_todo_api_v1_human_todos__todo_id__recover_post", {
      path: { todo_id: todoId }, body,
    }),
  dismissHumanTodo: (todoId: string, note?: string): Promise<unknown> =>
    req("POST", `/human-todos/${encodeURIComponent(todoId)}/dismiss`,
      { note: note || "human_dismissed" }).then((r) => json(r)),
};
